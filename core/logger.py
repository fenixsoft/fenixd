"""
logger.py — Structured logging for Fenix Harness.

Provides JSON-format structured logging with rotation support.
Writes to .fenix/logs/fenix-harness.log.
"""

import json
import logging
import os
import sys
import threading
from pathlib import Path
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler

# doRollover 的跨进程轮转锁原语（item 04b47753a443：单源口径对齐仓库其余
# 消费点 verify_scenarios/admin_store/regression，从 core.fs_utils 导入；
# 收敛提交 4958898f4 换用两原语时漏了本导入，首次轮转即 NameError 且
# finally 里 flock_release 二次 NameError 使 fd 泄漏、日志写入持续失败）
from core.fs_utils import flock_exclusive, flock_release


# 单事件序列化体积上限（字节；improve-spec-topology-pipeline-view 1.3）：
# daemon 日志首行曾出现 6.6MB 巨型行（admin_monitor 信号把 51054 个 untracked
# entry 全文嵌入 context），读侧锚定窗口被巨型行整体占据、锚点后事件全部丢失。
# 写侧在序列化出口整体封顶：超限事件 context 替换为占位摘要后重新序列化
# （message/level/timestamp/component 原样保留），防止单条 context 再次撑爆
# 日志窗口。常量可调（测试按需放宽/收紧）。
LOG_EVENT_MAX_BYTES = 256 * 1024

# 超限摘要 context_keys 的键名条数上限（item 7ff296e25617）：数十万键的
# context 若不封顶，占位摘要自身仍超限，而折半循环截不到 context_keys，
# 最终退化为尾部硬截（读侧 json.loads 必失败的非合法 JSON 行）；封顶保证
# 「结构化摘要优先」对任意键集合可达，截断时附 context_keys_truncated 计数。
_CONTEXT_KEYS_MAX = 100


def _json_len(line: str) -> int:
    """序列化产物的 UTF-8 字节长（编码防御与 format 出口同口径，replace 不抛）。"""
    return len(line.encode("utf-8", "replace"))


class JsonFormatter(logging.Formatter):
    """Format log records as JSON lines."""

    # 键名脱敏黑名单（item 35e958d94e67）：本类是全部结构化日志的单点序列化
    # 出口，context 原样落盘并随轮转（maxBytes=10MB/backupCount=5）明文最多
    # 留存 6 份；仓库其他出口均各自脱敏，日志通道此前无兜底。按键名黑名单
    # 遮蔽敏感值，遮蔽口径对齐 api_runner 的「<已脱敏:N 字符>」；子串匹配
    # 覆盖 access_token/client_secret 等常见变体，键名小写并剥掉 - 与 _ 后
    # 按无分隔符形态匹配（item c9434285c95c：原先仅把 - 归一为 _，匹配不到
    # apiKey/apikey/privatekey 等无分隔符变体，敏感值明文落盘）。
    # 数值豁免：int/float（含 bool）值不遮蔽——键名含 token 的数值几乎恒为
    # 用量计数/度量（input_tokens、cache_read_input_tokens 等 run_metrics
    # 观测契约字段，tests/test_run_metrics_persistence.py 钉死原样落盘），
    # 秘密值实践中恒为字符串；字符串与容器仍整值遮蔽。
    _SENSITIVE_KEY_MARKERS = (
        "token", "secret", "password", "passwd", "authorization",
        "apikey", "credential", "privatekey",
        # item 23e3a4210730：补凭据型键变体——session（session_id 等）、
        # cookie（口径对齐 api_runner 证据脱敏 _EVIDENCE_REDACT_HEADERS 的
        # set-cookie 遮蔽）、auth（auth_header/api-auth 等；归一化子串匹配
        # 下 authorization 已被覆盖，仓库核实无 author 类日志键名、无误命中
        # 实况）、private（private_key 等变体，privatekey 的超集）。有意不收
        # signature：仓库内 signature/failure_signature 均为错误去重指纹
        # （非凭据），遮蔽会破坏跨日指纹对账的可观测性。
        "session", "cookie", "auth", "private",
    )

    @classmethod
    def _is_sensitive_key(cls, key) -> bool:
        if not isinstance(key, str):
            return False
        normalized = key.lower().replace("-", "").replace("_", "")
        return any(marker in normalized for marker in cls._SENSITIVE_KEY_MARKERS)

    @classmethod
    def _redact_context(cls, value):
        """递归遮蔽 context 中键名命中敏感名单的值；无命中时逐字节不变。

        递归覆盖嵌套 dict 与 list/tuple（tuple 转为 list，二者 JSON 序列化
        产物同为数组、逐字节不变），保证嵌套结构内的敏感值同样被遮蔽；
        键名原样保留（非法键交由 skipkeys 在序列化出口处理）。
        """
        if isinstance(value, dict):
            return {
                k: (
                    f"<已脱敏:{len(str(v))} 字符>"
                    if cls._is_sensitive_key(k)
                    and not isinstance(v, (int, float))
                    else cls._redact_context(v)
                )
                for k, v in value.items()
            }
        if isinstance(value, (list, tuple)):
            return [cls._redact_context(v) for v in value]
        return value

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            # 保持 Z 后缀格式不变（utcnow 的非弃用等价写法），展示层与既有 grep 依赖该格式
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "level": record.levelname,
            "component": getattr(record, "component", "unknown"),
            "message": record.getMessage(),
        }
        # Include extra context if available（写入前递归遮蔽敏感键值，
        # item 35e958d94e67：日志通道自身的兜底脱敏，不依赖调用方自查）
        if hasattr(record, "context") and record.context:
            try:
                entry["context"] = self._redact_context(record.context)
            except RecursionError:
                # 深嵌套 context 使递归遮蔽自身爆栈（item 5c76b805b28e，与下方
                # 序列化出口同一失效面）：_redact_context 先于 json.dumps 执行，
                # 纯 Python 递归比 C 编码器更早触限，不防则出口防御到不了。
                # 改落占位摘要——orig_bytes/context_bytes 口径同样不可得
                # （序列化原始 context 正是爆栈点），仅留截断形态。
                entry["context"] = {"truncated": "recursion-limit"}
        # 500 兜底等调用方以 logger.exception 约定「详情（含堆栈）留服务端日志」，
        # 缺此字段 traceback 会被静默丢弃（code-review item c175ecdbbeed）
        if record.exc_info:
            entry["exc_info"] = self.formatException(record.exc_info)
        # default=str 兜底不可序列化的 context 值（datetime/Path 等）：
        # 否则 json.dumps 抛 TypeError，整条记录被 emit→handleError 吞掉只剩
        # stderr 提示，结构化日志静默丢失。注意 default 只对「值」生效、对
        # dict 键不生效（item 101ff2deb3dd）：带非 str/int/float/bool/None
        # 键（如 tuple 键）的 context 同样在出口抛 TypeError，skipkeys=True
        # 使非法键被丢弃而非炸掉整条记录
        try:
            line = json.dumps(entry, ensure_ascii=False, default=str, skipkeys=True)
        except RecursionError:
            # 深嵌套 context 触发 json.dumps 递归爆栈（item 5c76b805b28e）：
            # RecursionError 非 ValueError 子类（RuntimeError 系，写侧同族先例
            # core.verify_engine.api_runner 的 dumps/loads 双捕），default=str/
            # skipkeys 只防 TypeError 面、防不住——Handler.emit 的 except
            # Exception 收口后整条记录只剩 stderr 提示，结构化日志静默丢失。
            # 命中时与 LOG_EVENT_MAX_BYTES 超限防御同款把 context 替换为占位
            # 摘要后重序列化（entry 其余字段均为 str，浅层必不复爆），保证
            # 任意输入下记录可落盘。
            entry["context"] = {"truncated": "recursion-limit"}
            line = json.dumps(entry, ensure_ascii=False, default=str, skipkeys=True)
        # 单事件体积上限（improve-spec-topology-pipeline-view 1.3）：不超限
        # 路径逐字节不变（快照测试钉死），超限才进入截断防御。
        if _json_len(line) > LOG_EVENT_MAX_BYTES:
            line = self._cap_event(entry, line)
        # 孤立代理字符清洗（item 98cd82225213）：os.fsdecode 出的非法文件名等
        # 输入混入孤立代理时 json.dumps(ensure_ascii=False) 原样保留，_json_len
        # 以 replace 口径度量通过，但 handler 以 encoding='utf-8' 写盘会抛
        # UnicodeEncodeError，整条记录被 emit→handleError 吞掉、结构化日志静默
        # 丢失。超限兜底路径（_cap_event 尾部硬截）已有同口径解码清洗先例，这里
        # 在 format 唯一出口拉齐口径，保证任意输入可写盘；合法输入经 replace
        # 往返逐字节不变，不触碰快照钉死的不超限路径。
        return line.encode("utf-8", "replace").decode("utf-8")

    @staticmethod
    def _cap_event(entry: dict, line: str) -> str:
        """超限事件截断防御：保证落盘单行 ≤ LOG_EVENT_MAX_BYTES（任意输入可达）。

        line 为 format 出口已序列化的同一 entry 行（item 6716341f4878：复用
        入参避免巨型事件二次全量序列化，序列化口径单点）。
        ① context 替换为占位摘要（truncated/orig_bytes/context_bytes/
        context_keys，键名条数封顶附 context_keys_truncated）后重新序列化
        ——orig_bytes 是整条原始事件行的字节数
        （含 message/exc_info/component 等全部字段），context_bytes 才是被
        截断的 context 本体字节数（item 63cd41a35f0f：膨胀归因读后者，勿把
        message 本体超限误计入 context 膨胀）——message/level/timestamp/
        component 原样保留（specs daemon-log-event-governance「message 本体
        不因 context 截断而丢失」）；
        ② 替换后仍超限（message/exc_info/component 单体超限，或占位摘要
        context_keys 键名单体超限）：对超限字段尾部截断并附带顶层 truncated
        留痕，保证「落盘单行 ≤ 上限」在任意输入下可达。
        """
        total = _json_len(line)
        if "context" in entry:
            orig_ctx = entry["context"]
            # skipkeys 与 format 出口同口径（item 101ff2deb3dd）：context_bytes
            # 口径仍需序列化原始 context，缺键防御会在超限防御路径上抛 TypeError
            orig_keys = list(orig_ctx.keys()) if isinstance(orig_ctx, dict) else []
            try:
                context_bytes = _json_len(
                    json.dumps(orig_ctx, ensure_ascii=False, default=str, skipkeys=True)
                )
            except RecursionError:
                # 嵌套深度恰在递归上限擦线区的 context 可在 format 首次序列化
                # 通过、进入本函数后因更深数层的调用栈重序列化即爆栈（item
                # 18bcf6d5a13a）：不防则 RecursionError 穿出 format→
                # Handler.emit→handleError，整条记录被吞只剩 stderr 提示，违背
                # format 出口「任意输入下记录可落盘」不变量。与 format 内
                # RecursionError 兜底同款占位（orig_bytes/context_bytes 口径
                # 同样不可得）后走既有降级序列化路径。
                entry["context"] = {"truncated": "recursion-limit"}
            else:
                entry["context"] = {
                    "truncated": True,
                    # 口径注记（item 63cd41a35f0f）：orig_bytes=整条原始事件行
                    # 字节数（含 message/exc_info 等，非仅 context）；context 本体
                    # 体积另记 context_bytes，膨胀归因（定位哪个组件写出巨型
                    # context）按 context_bytes 口径读
                    "orig_bytes": total,
                    "context_bytes": context_bytes,
                    # 键名条数封顶（item 7ff296e25617，上限见 _CONTEXT_KEYS_MAX 注）
                    "context_keys": orig_keys[:_CONTEXT_KEYS_MAX],
                }
                if len(orig_keys) > _CONTEXT_KEYS_MAX:
                    entry["context"]["context_keys_truncated"] = (
                        len(orig_keys) - _CONTEXT_KEYS_MAX
                    )
            line = json.dumps(entry, ensure_ascii=False, default=str, skipkeys=True)
            if _json_len(line) <= LOG_EVENT_MAX_BYTES:
                return line
        # 仍超限：message/exc_info/component 单体超限，尾部截断（保留头部）。
        # 逐次折半保证终止（1 字符残段直接清空）；顶层 truncated 留痕标记截断
        # 形态。截断序 exc_info→message→component（item ddf1c7c5443a：
        # component 是调用方传入的组件名串，entry 常驻字段，此前单体超限时
        # 折半循环截不动会直接落入尾部硬截）。
        entry["truncated"] = True
        for _ in range(256):
            line = json.dumps(entry, ensure_ascii=False, default=str, skipkeys=True)
            if _json_len(line) <= LOG_EVENT_MAX_BYTES:
                return line
            for field in ("exc_info", "message", "component"):
                val = entry.get(field)
                if isinstance(val, str) and val:
                    # 先截 exc_info（堆栈可再生）后截 message（本体优先保留
                    # 头部），最后 component（读侧归因字段）
                    entry[field] = val[: len(val) // 2] if len(val) > 1 else ""
                    break
            else:
                # 字段截无可截仍超限：占位摘要内 context_keys 键名单条长度
                # 不封顶（_CONTEXT_KEYS_MAX 只封条数，item ddf1c7c5443a），
                # 对键名同步折半，普通超大字符串字段不再落入硬截。
                ctx = entry.get("context")
                keys = ctx.get("context_keys") if isinstance(ctx, dict) else None
                if not isinstance(keys, list):
                    break
                for i, key in enumerate(keys):
                    if isinstance(key, str) and key:
                        keys[i] = key[: len(key) // 2] if len(key) > 1 else ""
                        break
                else:
                    break
        # 理论兜底（折半序已覆盖 exc_info/message/component 与 context_keys
        # 键名，仍超限仅剩 default=str 折叠出超大非字符串表示时可达，如
        # context_keys 内非字符串键的折叠表示）：硬截序列化产物尾部。截断行
        # 不再保证合法 JSON——读侧逐行 json.loads 失败跳过，不令日志读取
        # 链路失败。
        return line.encode("utf-8", "replace")[:LOG_EVENT_MAX_BYTES].decode("utf-8", "ignore")


# [fenix-ignore:67e03043bc36] 误报：实测（strace，本类+JsonFormatter 落 120–180KB 大行）emit 整行为单次 write 系统调用原子落盘——TextIOWrapper 将单次 write(str) 的全部字节合并为一次 BufferedWriter.write，regular file 大写路径单调用直写而非分发多次 raw write，O_APPEND 下内核串行化；两进程并发 1100 条大行逐行 json.loads 0 撕裂，「无轮转时常规交错」不成立，不修
class FlockRotatingFileHandler(RotatingFileHandler):
    """
    跨进程安全的 RotatingFileHandler。

    daemon、dashboard、CLI 等多个进程各自构造 Logger 并共写同一
    `.fenix/logs/fenix-harness.log`，而标准 RotatingFileHandler 只保证单进程安全：
    一进程轮转改名后，另一进程仍持旧 fd 把日志写进已改名的备份文件，且并发
    rollover 会互相覆盖备份。本子类用伴随锁文件 `<日志>.lock` 的 flock
    串行化各进程的轮转窗口，并在持锁后做 (st_dev, st_ino) 陈旧检测，
    发现基底文件已被其他进程轮转时仅重新打开新基底文件，不再重复 rename。

    已知残留窗口（code-review item 15ae410d5d35）：伴随 flock 只包住
    doRollover，emit 路径（handle 内的 shouldRollover 判定与 stream.write）
    不持锁。本进程在 shouldRollover 判定「未过期」之后、写入之前，若另一
    进程恰好完成一轮轮转改名，本条记录会追加进已被改名的备份文件而非新
    基底；下一条记录的 _path_is_stale 检测会重开新基底，故损失限于每次
    轮转至多一条错位记录（不丢，仅落错文件）。彻底消除需在 emit 前后同样
    持 flock，代价是所有日志写跨进程串行，与该单条错位的收益不成比例，
    故接受现状并在此明示。
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # 伴随锁文件：与日志同目录，仅用于跨进程互斥，本身无内容
        self._lock_filename = self.baseFilename + ".lock"
        # 单槽序列化缓存的槽位（item 6fa27e4c5fdf），语义见下方 format
        self._fmt_slot = None

    def format(self, record):
        """同一条 record 在一次 emit 窗口内的第二次 format 复用缓存结果
        （item 6fa27e4c5fdf）。

        stdlib 链路对每条记录经 Handler.format 走两遍重出口
        JsonFormatter.format（递归脱敏 + 全量 json.dumps，超限事件另至多
        256 轮折半重序列化）：RotatingFileHandler.shouldRollover 取候选行
        长一次，StreamHandler.emit 落盘再一次，第二遍纯属基类实现细节、
        纯浪费。故在 handler 层覆写 Handler.format 做单槽缓存，单点拦截
        两个调用点——不覆写 shouldRollover/emit，基类 regular-file 守卫
        （bpo-45401）、delay 开流、seek/tell 长度比较、terminator 拼接与
        RecursionError/handleError 异常路径全部原样保留，不复制 stdlib
        内部实现（无版本漂移面）。线程安全：槽的 set/clear 都发生在
        Handler.handle 持 self.lock（RLock，可重入）的窗口内（emit→
        shouldRollover→StreamHandler.emit 全程持锁），同一 handler 的并发
        emit 天然串行；槽以强引用持住 record，`slot[0] is record` 恒指
        同一活对象、不受 id 复用影响——首跑写入，同 record 二跑命中并
        清槽，其余情形（maxBytes=0 不经 shouldRollover 取长、异常中断、
        win32 降级 emit 等锁外直调）身份不匹配即重算并换槽，最坏退化为
        现状的双遍序列化，绝不返回他条记录的旧文；super().format 抛错
        时不写槽，异常沿既有 emit→handleError 路径原样传播。
        """
        slot = self._fmt_slot
        if slot is not None and slot[0] is record:
            self._fmt_slot = None
            return slot[1]
        line = super().format(record)
        self._fmt_slot = (record, line)
        return line

    @staticmethod
    def _inode_tuple(st) -> tuple:
        return (st.st_dev, st.st_ino)

    def _path_is_stale(self) -> bool:
        """
        陈旧检测：基底文件路径当前指向的 inode 与本进程持有 fd 的 inode
        不一致，说明其他进程已轮转改名（或文件被外部删除），本进程的流
        已经过期。stream 为 None 时保持既有语义，交由调用方处理。
        """
        if self.stream is None:
            return False
        try:
            path_stat = os.stat(self.baseFilename)
        except OSError:
            # 权限/IO 等其他 OSError 与缺失同视为陈旧，交由 doRollover 重开
            return True
        try:
            fd_stat = os.fstat(self.stream.fileno())
        except (OSError, ValueError):
            # fd 已失效或流已关闭，同样视为陈旧
            return True
        return self._inode_tuple(path_stat) != self._inode_tuple(fd_stat)

    def shouldRollover(self, record) -> bool:
        if super().shouldRollover(record):
            return True
        # 其他进程轮转后本进程仍持旧 fd 会把日志写进已改名文件，陈旧即视为需轮转
        # [fenix-ignore:6d3b591495d7] 仅放行记录（_log 已先判级）各多两次 stat，节流需引入共享状态、复杂度与收益不成比例，保持现状
        return self._path_is_stale()

    def doRollover(self):
        # 取跨进程排他锁，串行化轮转窗口；进程退出后 flock 随 fd 自动释放
        # [fenix-ignore:68f9518f845d] 锁文件常驻仅是目录卫生问题，close 时清理存在多进程竞态、收益有限，保持现状
        lock_fd = os.open(self._lock_filename, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            flock_exclusive(lock_fd)
            if self._path_is_stale():
                # 基底文件已被其他进程轮转改名：只关闭旧流并重新打开新基底
                # 文件，不再 rename，避免覆盖他人的备份序列
                if self.stream:
                    self.stream.close()
                    self.stream = None
                self.stream = self._open()
                return
            super().doRollover()
        finally:
            # 嵌套 finally：flock_release 契约为失败原样上抛（core/fs_utils），
            # 顺序收尾会在 LOCK_UN 抛 OSError 时跳过 close，裸 fd 无 file 对象
            # 回收路径，daemon 长期运行下每次轮转泄漏一个且可能仍持锁；
            # 与 knowledge_backfill 各锁收尾的嵌套 finally 纪律同口径
            try:
                flock_release(lock_fd)
            finally:
                os.close(lock_fd)


class Logger:
    """
    Structured logger for Fenix Harness components.

    Usage:
        logger = Logger(Path(".fenix/logs"), "INFO")
        logger.info("agent_runner", "Starting agent", {"spec": "add-login"})
    """

    def __init__(self, log_dir: Path, level: str = "INFO"):
        self.log_dir = Path(log_dir)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._handler = None
        # 实例自身级别：级别判定只读本实例状态。多项目同进程下全局 "fenixd"
        # 日志器被各项目实例先后 setLevel，其级别是 last-wins 的共享状态。
        # getattr 未命中（配置级别拼写错误，如 "INF0"/"verbose"）时本 logger
        # 尚未就绪、不能走日志通道，先向 stderr 打一行警告再按 INFO 宽容回退，
        # 避免配置静默失效（code-review item c0dc5282e062）。构造期一次性
        # 告警，重复构造重复警告可接受，无需去重。
        # 非 str 级别（如沿用 stdlib 数值习惯的 20、布尔）同样走下面的 stderr
        # 告警 + INFO 宽容回退，不在 level.upper() 上 AttributeError 炸掉构造
        # （code-review item b0340a81d79d）；显式 null 经 ConfigLoader.get 已
        # 回缺省 "INFO"，不进本分支。
        _resolved_level = None
        if isinstance(level, str):
            _resolved_level = getattr(logging, level.upper(), None)
        # 级别常量均为 int；getattr 命中 logging 模块的非级别属性（如
        # BASIC_FORMAT 是格式模板字符串）时同样视为解析失败，否则
        # setLevel(该字符串) 会 ValueError 炸掉构造（code-review item
        # 2781d8672820），统一走下面的 stderr 告警 + INFO 回退
        if not isinstance(_resolved_level, int):
            print(
                f"Fenix Harness: unknown logging level {level!r}, falling back to INFO",
                file=sys.stderr,
            )
            _resolved_level = logging.INFO
        self._level = _resolved_level

        # 全局 "fenixd" 根日志器仅承载 fenixd.* 裸 getLogger 的传播记录；
        # 本实例的结构化写入不经它分发（见 _log）。
        self._python_logger = logging.getLogger("fenixd")
        self._python_logger.setLevel(self._level)
        # 仅摘除旧实例挂在全局日志器上的 handler，不 close（code-review item
        # 3617b2ee430b）：多项目同进程下 project_state_logger 按项目根缓存
        # Logger 实例（state_machine.py），N 个实例并存且各自经 _log 直写本
        # 项目的 fenix-harness.log；在此 close 会关掉前一项目实例仍持有的流，其后续
        # 日志静默丢失。handler 生命周期归各自实例的 close() 管理。
        for h in list(self._python_logger.handlers):
            self._python_logger.removeHandler(h)
        # 已知局限（code-review item 9ed664019b2d）：摘除之后全局日志器只剩
        # 最后构造实例的 handler，裸 logging.getLogger("fenixd.*") 子日志器
        # （core 下 30 余处，如 archive_commit.py）自身无 handler，按传播语义
        # 其记录会上溯串写进最后构造项目的 fenix-harness.log，生效级别也随最后实例
        # 的 _level 漂移。进程内没有可靠的「当前项目」上下文可供按项目路由，
        # 保留多实例 handler 又会向所有项目扇出串写，故维持 last-wins 并在此
        # 明示：core 代码需要落盘日志时统一走 Logger 实例，勿依赖裸
        # getLogger("fenixd.*") 通道（其输出项目归属不确定）。

        # File handler with rotation（FlockRotatingFileHandler：多进程共写安全的轮转）
        log_file = self.log_dir / "fenix-harness.log"
        self._handler = FlockRotatingFileHandler(
            str(log_file),
            maxBytes=10 * 1024 * 1024,  # 10 MB
            backupCount=5,
            encoding="utf-8",
        )
        self._handler.setFormatter(JsonFormatter())
        self._python_logger.addHandler(self._handler)

    def _log(self, level: int, component: str, message: str, context: dict = None,
             exc_info=None):
        """Thread-safe log entry. exc_info 非 None 时经 JsonFormatter 落盘堆栈。"""
        # 级别判定（fix-robustness-edge-cases 3.3）：先判级再构造 record，
        # level 低于日志器级别时直接跳过。判本实例的 self._level 而非全局
        # logger 的 isEnabledFor——多项目同进程下各 Logger 依次构造并重绑
        # 全局 "fenixd" 日志器，其级别是 last-wins 的，读它会串级别。
        if level < self._level:
            return
        # close() 后 _handler 被置 None：daemon 关停序列里（atexit 钩子、异常
        # 兜底、后台线程收尾）close 之后仍可能有日志调用，这里降级为无害
        # no-op，避免 AttributeError 掩盖原始错误甚至打断关停路径。判空放在
        # self._lock 内与 close() 的置 None 互斥（code-review item
        # 87f191448088），锁内所见即所写，不再有判空与使用之间被并发
        # close() 的窗口。
        with self._lock:
            handler = self._handler
            if handler is None:
                return
            record = logging.LogRecord(
                name="fenixd",
                level=level,
                pathname="",
                lineno=0,
                msg=message,
                args=(),
                exc_info=exc_info,
            )
            record.component = component
            record.context = context
            # 直接经本实例 handler 落盘（handler.handle 自带锁与陈旧轮转
            # 处理）：全局 "fenixd" 日志器是单例，多项目同进程下
            # project_state_logger 各建 Logger 后其 handler 是最后构造项目
            # 的，经 self._python_logger.handle(record) 分发会把记录写进
            # 别的项目的 fenix-harness.log。
            handler.handle(record)
            # Flush to disk for testability and crash safety
            handler.flush()

    def close(self):
        """Close the log handler, flushing any buffered data."""
        # 与 _log 共用 self._lock：flush/close/置 None 与 _log 的锁内判空
        # 互斥，关停窗口内并发日志调用不会写向已 close 的流（code-review
        # item 87f191448088）。
        with self._lock:
            if self._handler:
                self._handler.flush()
                self._handler.close()
                self._python_logger.removeHandler(self._handler)
                self._handler = None

    def debug(self, component: str, message: str, context: dict = None):
        self._log(logging.DEBUG, component, message, context)

    def info(self, component: str, message: str, context: dict = None):
        self._log(logging.INFO, component, message, context)

    def warning(self, component: str, message: str, context: dict = None):
        self._log(logging.WARNING, component, message, context)

    def error(self, component: str, message: str, context: dict = None):
        self._log(logging.ERROR, component, message, context)

    def exception(self, component: str, message: str, context: dict = None):
        # 在 except 块内调用：取当前异常堆栈传入 LogRecord，JsonFormatter 的
        # exc_info 字段经实例通道真正生效（item df6de36313c9——core 代码统一
        # 走 Logger 实例落盘，traceback 不得依赖手工拼进 message）。
        # except 块外 sys.exc_info() 返回 (None, None, None)，三元组为真值会让
        # JsonFormatter 落盘一段「NoneType: None」伪堆栈（item 129ba2b71356），
        # 无异常时归一为 None。
        exc = sys.exc_info()
        self._log(logging.ERROR, component, message, context,
                  exc_info=exc if exc[0] is not None else None)
