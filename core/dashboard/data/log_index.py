"""core.dashboard.data.log_index — Fenix Harness 日志块偏移索引（log_index 组）。

refactor-dashboard-data-module D3 分组：本模块承载日志索引/事件记录职责域。
dashboard-log-offset-index D5：尾部读取窗口 + 块偏移二分定位。
"""

import json
import os
import re
import tempfile
import time
from bisect import bisect_right
from datetime import datetime, timezone, timedelta
from pathlib import Path

from core.logger import LOG_EVENT_MAX_BYTES

# ── Fenix Harness 日志块偏移索引（dashboard-log-offset-index D5） ─────

# 每 64KB 一块；查询窗口只读尾部 ≤1MB（16 块），不再全量扫描日志文件。
LOG_INDEX_BLOCK = 64 * 1024
LOG_INDEX_TAIL_WINDOW = 1 * 1024 * 1024
# created 锚定读取窗口上限（与尾窗同量级）：锚点/文件头到文件尾跨度超上限时
# 只读上限处并以 .truncated 标注截断，单请求内存不随日志体积无界增长。
LOG_INDEX_ANCHOR_WINDOW = 1 * 1024 * 1024
# 锚定窗口超长行跳过阈值（字节；improve-spec-topology-pipeline-view 1.5）：
# 窗口读取遇长度超过它的行（实测样本：admin_monitor 信号单行 6.6MB）以 seek
# 越过该行字节区间继续读后续行——超长行内容不读入内存，单请求读取字节数有
# 界（阈值常量 + 窗口上限双重约束）。写侧已加 LOG_EVENT_MAX_BYTES 封顶，
# 存量巨型行只求读侧跳过（设计 D2：扩大窗口上限会让内存无界化，否决）。
# 与写侧封顶同源对齐（code-review item f729fb381a87）：直接 import 写侧常量
# 而非复刻数值——写侧合法落盘的最大事件行可达 LOG_EVENT_MAX_BYTES，原 128KB
# 阈值低于该封顶，128–256KB 的合法事件行（封顶前巨型错误转储被截断后的典型
# 体量）在尾窗/锚定窗口/get_recent_events 全部读路径被静默判弃且无丢弃标注；
# 阈值抬到与封顶一致后该区间读侧可见，存量巨型行（远超封顶，如 admin_monitor
# 单行 6.6MB）仍被跳过，单请求内存峰值仍以「阈值 + 单块」为界。
# 锚定窗口 _first_ts 的无行界探测分支同以该阈值判分（code-review item
# b9f6202162bd）：首行超 64KB 采样窗时先续读找行界，行长 ≤ 阈值按合法封顶行
# 整行精确探测时间戳，> 阈值才按存量巨型行越行探测，不以采样窗误判封顶行。
LOG_LINE_SKIP_THRESHOLD = LOG_EVENT_MAX_BYTES
# 进程内重建计数（测试断言用：追加热更新 0 次重建、损坏容错恰好 1 次）。
_LOG_INDEX_REBUILDS = {"count": 0}


def _log_index_path(proot: Path, log_name: str = "fenix-harness.log") -> Path:
    """日志块偏移索引路径：.fenix/logs/.idx/<log_name>.offsets.json。

    按日志文件名派生（get_recent_events 会命中多个 fenix-harness*.log），
    避免多文件共用同一份索引导致 size/offsets 互相覆盖串用。
    """
    return proot / ".fenix" / "logs" / ".idx" / f"{log_name}.offsets.json"


def _next_line_start(f, start: int, size: int) -> int:
    """从 start 起按 64KB 分段向后读，返回首个换行之后的下一行首偏移。

    供块边界采样落进超长行（单行 > 64KB 采样窗）时定位真实行首；
    EOF 仍无换行（超长行直达文件尾）返回 -1。
    """
    pos = start
    while pos < size:
        f.seek(pos)
        chunk = f.read(LOG_INDEX_BLOCK)
        if not chunk:
            break
        nl = chunk.find(b"\n")
        if nl != -1:
            return pos + nl + 1
        pos += LOG_INDEX_BLOCK
    return -1


def _boundary_at_line_start(f, boundary: int) -> bool:
    """判采样边界是否恰为行首（boundary==0，或前一字节为换行）。

    对齐 _update_log_block_index 接缝特判的判法：某行恰好结束于块边界整数倍时
    boundary 即下一行行首，常规采样 chunk 首字节就是该行内容，find 命中的是它
    自己的换行，boundary+nl+1 会指到再下一行——该行本身没进索引（读窗锚定该
    块时丢一条完整行）。供 _build_log_block_index 与 _update_log_block_index
    共用，避免两处判法漂移。
    """
    if boundary == 0:
        return True
    f.seek(boundary - 1)
    return f.read(1) == b"\n"


def _sample_block_boundary(
    f,
    boundary: int,
    size: int,
    offsets: list,
    pending_start: int,
    old_size: "int | None" = None,
) -> int:
    """对单个块边界采样，把应入索引的偏移 append 进 offsets，返回新 pending_start。

    _build_log_block_index 与 _update_log_block_index 共用的采样主循环体（原为
    两份仅靠注释人工同步的拷贝，单侧改动即判法漂移）：pending_start 续读缓存
    命中（boundary 落进已定位的超长行）时直接复用其下一行首且缓存保持不重置；
    采样窗内无换行 → 单行超过 64KB，续读取真实行首，EOF 仍无换行 → 沿用前一
    偏移；boundary 恰为行首时直接以 boundary 入索引，避免把该行整条踢出索引。
    old_size 非 None（_update 热更新路径）时额外特判接缝块 boundary == old_size：
    回扫一字节确认行首后才直接入索引——新增首块起点恰为旧 size（JSONL 行边界）
    时直接指到 boundary，避免 seek-forward 把新增首行整行跳过；上一轮写入若因
    进程中断留下无换行半行，old_size 落在行中而非行首，沿用常规 seek-forward
    路径定位真实行首。
    """
    if pending_start != -1 and boundary < pending_start:
        # 巨型行跨越多个 64KB 块时同一 pending_start 被连续采样命中，与 offsets[-1]
        # 去重后跳过重复入索引（与下方 old_size 接缝分支判法对齐）。
        if not offsets or offsets[-1] != pending_start:
            offsets.append(pending_start)
        return pending_start
    pending_start = -1
    if old_size is not None and boundary == old_size:
        if _boundary_at_line_start(f, boundary):
            # old_size==0 的空日志退化索引 offsets=[0] 增长后 boundary=0 命中此处，
            # 该偏移已在首项，重复 append 产生 [0,0] 冗余项（单调校验 a<=b 放行、
            # 读窗 bi=0/1 等值，仅索引膨胀）——与 offsets[-1] 去重后跳过。
            if not offsets or offsets[-1] != boundary:
                offsets.append(boundary)
            return pending_start
    f.seek(boundary)
    chunk = f.read(LOG_INDEX_BLOCK)
    nl = chunk.find(b"\n")
    if nl == -1:
        # 采样窗内无换行 → 单行超过 64KB（如整段错误转储），boundary 落在大行
        # 中间。不可把行中偏移当行首入索引（违背「块内首行偏移」不变量：读窗
        # 首行为残缺 JSON 被静默丢弃、_first_ts 探测失败退化全文件读），续读取
        # 真实行首；EOF 仍无换行（超长行直达文件尾、无后续行首）→ 沿用前一
        # 偏移，读窗自行首覆盖至 EOF。
        next_start = _next_line_start(f, boundary + LOG_INDEX_BLOCK, size)
        if next_start != -1:
            offsets.append(next_start)
            return next_start
        offsets.append(offsets[-1])
        return pending_start
    # boundary 恰为行首（上一行换行是前一字节）时，nl 命中的是这一行自己的
    # 换行，boundary+nl+1 指到再下一行——该行被整条踢出索引，读窗锚定该块
    # 即丢一条完整行；判行首后直接以 boundary 入索引（判法见
    # _boundary_at_line_start）。
    if _boundary_at_line_start(f, boundary):
        offsets.append(boundary)
    else:
        offsets.append(boundary + nl + 1)
    return pending_start


def _build_log_block_index(log_path: Path, size: int) -> "dict | None":
    """全量扫描日志一次，构建 {size, offsets}；构建失败返回 None。

    offsets[i] = 第 i 个 64KB 块内首行字节偏移；读取窗口定位到块 i 后从该偏移
    起读即可获得完整行（落在块边界中间的行被包含进下一块起点）。单行超过
    64KB 采样窗（超长行跨块）时，该行覆盖的各块统一指向行后的下一行首，
    不把行中偏移当行首入索引。
    """
    offsets = [0]
    # 超长行续读缓存：-1 表示当前不在超长行内；采样判法统一走
    # _sample_block_boundary（与 _update_log_block_index 共用同一份主循环体）。
    pending_start = -1
    try:
        with log_path.open("rb") as f:
            nblocks = size // LOG_INDEX_BLOCK
            for i in range(1, nblocks + 1):
                boundary = i * LOG_INDEX_BLOCK
                if boundary >= size:
                    break
                pending_start = _sample_block_boundary(
                    f, boundary, size, offsets, pending_start
                )
    except OSError:
        # 不可返回 {size: size, offsets: [0]} 的不一致索引：一旦被 _load_log_index
        # 落盘复用，size 持平的后续查询在 _read_log_tail_window 被钳位到块 0 退化成
        # 全文件读；文件继续增长时 _update_log_block_index 从 [0] 起追加新块，列表
        # 位置与块号错位，钳位起点跳到靠后块、1MB 尾窗静默缩窄。返回 None 让调用方
        # 本次以退化索引全量读兜底但不落盘，下次调用重新全量重建。
        return None
    # 末块采样可能落进文件最后一行且换行恰为文件末字节 → offsets[-1] == size（越
    # 界，非行首）。不可钳到 size-1：那指向行尾 \n 本身而非行首，_first_ts 只读到
    # 空行必解析失败，二分探测退化为 _read(0) 全文件读取。改为弹出末条：尾部区域
    # 由前一偏移读至 EOF 自然覆盖（末行起点本就不在末块采样范围内）。while 而
    # 非 if：超长行续读复用可在换行为文件末字节时落多条 == size 的尾随项。
    while len(offsets) > 1 and offsets[-1] >= size:
        offsets.pop()
    return {"size": size, "offsets": offsets}


def _write_log_index(proot: Path, idx: dict, log_name: str = "fenix-harness.log"):
    """索引落盘（.idx/ + 原子 rename），失败静默（查询不阻断）。"""
    idx_path = _log_index_path(proot, log_name)
    try:
        idx_path.parent.mkdir(parents=True, exist_ok=True)
        # 唯一临时名（mkstemp，同 config_admin 原子写回先例）：dashboard 为多线程
        # HTTP 服务，并发查询同一日志会同时落盘索引；固定 .tmp 名下两路写入交错
        # 会把半个 JSON 经 os.replace 换成正式索引，下次读取触发校验失败全量重建，
        # 打破「追加热更新 0 次重建」热路径。
        fd, tmp_name = tempfile.mkstemp(
            dir=str(idx_path.parent), prefix=f".{log_name}.offsets.", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(json.dumps(idx, ensure_ascii=False))
                # replace 前 flush+fsync（对齐 config_admin 原子写惯例，
                # code-review item d67bb2df8b7e）：掉电时半截 JSON 不被换入
                # 正式索引。索引属可再生缓存（校验失败走全量重建自愈），
                # fsync 只是每次落盘的廉价元数据开销，仍以不换入半截数据为先。
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_name, str(idx_path))
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    except OSError:
        pass


def _update_log_block_index(log_path: Path, size: int, idx: dict) -> dict:
    """追加热更新：仅补扫 size 增长的新块，不重建旧块。返回新索引。

    日志只增（O_APPEND / RotatingFileHandler 追加），旧块偏移保持不变；
    size 缩小（轮转/截断）时整体重建。
    """
    old_size = idx.get("size", 0)
    if size < old_size:
        fresh = _build_log_block_index(log_path, size)
        if fresh is None:
            # 构建失败保留旧索引：size 已大于实际文件，下次调用仍会走整体重建
            return idx
        _LOG_INDEX_REBUILDS["count"] += 1
        return fresh
    if size <= old_size:
        return idx
    offsets = list(idx.get("offsets", [0]))
    old_blocks = old_size // LOG_INDEX_BLOCK
    pending_start = -1  # 超长行续读缓存（同 _build_log_block_index，共用采样体）
    try:
        with log_path.open("rb") as f:
            nblocks = size // LOG_INDEX_BLOCK
            for i in range(old_blocks, nblocks + 1):
                boundary = i * LOG_INDEX_BLOCK
                if boundary >= size:
                    break
                if boundary < old_size:
                    continue  # 旧块已覆盖
                pending_start = _sample_block_boundary(
                    f, boundary, size, offsets, pending_start, old_size
                )
    except OSError:
        return idx
    # 同 _build_log_block_index：末条采样可能越过 EOF（boundary+nl+1 == size，非
    # 行首），弹出保住「块首行偏移」不变量，否则 _first_ts 探测必失败回退全文件读取。
    # while 而非 if：超长行续读复用可在换行为文件末字节时落多条 == size 的尾随项。
    while len(offsets) > 1 and offsets[-1] >= size:
        offsets.pop()
    return {"size": size, "offsets": offsets}


def _is_valid_log_index(data: object) -> bool:
    """校验落盘索引结构：size 为非 bool 的非负 int、offsets 非空、元素为不超过
    size 的非负 int 且单调不减、长度不越过「块数 + 1」上界。

    仅查容器类型会放行「结构合法的损坏索引」（手工改动/部分写入恰逢 size 一致），
    错位偏移使读窗错位、事件静默丢失且不触发重建自愈；不满足按损坏处理，
    由调用方走重建分支（code-review item fc3f9b53c8e4）。

    size 排除 bool（isinstance(True, int) 为真，否则 {"size": true} 可通过校验，
    热更新拿它当 old_size 参与块号算术）；元素补 o <= size 上界（合法索引各项
    均 ≤ size，越界项使 _read_log_tail_window seek 到 EOF 静默读空）。长度只查
    上界 len(offsets) <= size//LOG_INDEX_BLOCK + 1（每个采样边界至多入一条 +
    首偏移 0，_build/_update 两路皆然，超出即列表位置与块号错位的损坏）；
    不查下界：超长行续读偏移 == size 的尾随项会被逐一弹出（两路构建末尾的
    while pop），合法索引可远短于块数（如单行贯穿尾部各块的整段错误转储），
    按「≥ 块数」校验会对合法索引永久误判损坏、每次查询退化全量重建。
    """
    if not isinstance(data, dict):
        return False
    size = data.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        return False
    offsets = data.get("offsets")
    if not isinstance(offsets, list) or not offsets:
        return False
    if any(
        not isinstance(o, int) or isinstance(o, bool) or o < 0 or o > size
        for o in offsets
    ):
        return False
    if len(offsets) > size // LOG_INDEX_BLOCK + 1:
        return False
    return all(a <= b for a, b in zip(offsets, offsets[1:]))


def _load_log_index(proot: Path, log_path: Path) -> dict:
    """读取/重建日志块偏移索引，返回 {"size", "offsets"}。

    缺失、结构损坏（offsets 元素/单调性不合法）或日志文件 size 不匹配（轮转/
    截断）→ 重建一次（≤1 次全量扫描）并继续；匹配则热更新（追加场景 0 次重建）。
    """
    try:
        size = log_path.stat().st_size
    except OSError:
        return {"size": 0, "offsets": [0]}
    idx_path = _log_index_path(proot, log_path.name)
    idx = None
    try:
        if idx_path.exists():
            data = json.loads(idx_path.read_text(encoding="utf-8"))
            if _is_valid_log_index(data):
                idx = data
    except (OSError, json.JSONDecodeError, RecursionError, UnicodeDecodeError):
        idx = None
    if idx is None or idx.get("size", 0) > size:
        # 索引缺失 / 损坏 / 日志被截断（size 缩小）→ 重建一次
        _LOG_INDEX_REBUILDS["count"] += 1
        idx = _build_log_block_index(log_path, size)
        if idx is None:
            # 构建失败：本次以单块退化索引全量读兜底，但不落盘持久化，
            # 让下次调用重新全量重建（避免不一致索引被长期复用）
            return {"size": size, "offsets": [0]}
        _write_log_index(proot, idx, log_path.name)
        return idx
    # size 相等 → 直接返回；size 增长（append-only）→ 热更新补扫，不重建
    fresh = _update_log_block_index(log_path, size, idx)
    if fresh.get("size") != idx.get("size") or fresh is not idx:
        _write_log_index(proot, fresh, log_path.name)
    return fresh


def _read_log_tail_window(proot: Path, log_path: Path, max_bytes=LOG_INDEX_TAIL_WINDOW) -> bytes:
    """读日志尾部窗口（≤ max_bytes，对齐到块边界保证完整行）。"""
    idx = _load_log_index(proot, log_path)
    size = idx.get("size", 0)
    if size == 0:
        return b""
    offsets = idx.get("offsets", [0]) or [0]
    target = max(0, size - max_bytes)
    # 超长行跨块时 _sample_block_boundary 对被覆盖块复用同一 pending_start 且经
    # offsets[-1] 去重，每条巨型行只在 offsets 落一项，长度可远短于块数
    # （_is_valid_log_index 不设长度下界即为此形态）——块号不可当列表下标：块号
    # > len-1 时被钳到末项，窗口起点跳到文件尾附近，尾窗自 max_bytes 静默缩窄，
    # cutoff 内较早事件丢失。改按值二分取 ≤ target 的最大偏移（offsets 单调不减
    # 由校验器与两路构建保证）：常规索引与块号下标取值一致（行首落块中时取到更
    # 早行首，窗口覆盖只增不减）；短表形态退化到巨型行前的行首，起点到文件尾
    # 跨度恢复 ≥ max_bytes（多读出的前缀巨型行由 _read_lines_bounded 按阈值判弃）。
    bi = bisect_right(offsets, target) - 1
    start = offsets[bi] if bi >= 0 else 0
    start = max(0, min(start, size))
    try:
        with log_path.open("rb") as f:
            # 超长行防御（code-review item bf7d7fd49c7f）：超长行直达文件尾（无
            # 换行）时 _sample_block_boundary 以 offsets.append(offsets[-1]) 落
            # 重复项，start 指向巨型行之前的行首，f.read(size - start) 会把整条
            # 存量巨型行一次读入内存（写侧 LOG_EVENT_MAX_BYTES 只封顶新增行）；
            # 改走锚定路径同款 _read_lines_bounded，超长行内容按阈值判弃、
            # 读取 I/O 恰为窗口一遍，常规日志读出内容与整读逐字节一致。
            return _read_lines_bounded(f, start, size)
    except OSError:
        return b""


def _iter_tail_log_entries(proot: Path, lf: Path, cutoff: str = "") -> list:
    """从日志尾部窗口逐行解析 JSON 条目（跳过非 JSON/空行）。"""
    raw = _read_log_tail_window(proot, lf)
    out = []
    for line in raw.decode("utf-8", errors="replace").split("\n"):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        # 超深嵌套（远小于跳行阈值的字节内上千层）合法 JSON 行抛 RecursionError（非 JSONDecodeError 子类），不捕会冲出逐行循环。
        except (json.JSONDecodeError, RecursionError):
            continue
        if not isinstance(entry, dict):
            continue
        # timestamp 非字符串（手改日志/异常写入方/损坏行恰为合法 JSON）时与 str
        # 比较会抛 TypeError 穿透 get_recent_events 的异常捕获成端点 500；非 str
        # 按无时间戳处理（同缺失 timestamp 一致被 cutoff 过滤）。
        # str 形态先过 _norm_utc_iso（+00:00 → Z）再与 cutoff（已归一，见
        # get_recent_events）对称比较：存量旧行 +00:00 形态的 '+'(0x2B) <
        # 'Z'(0x5A)，不归一会把同刻附近的旧行误判早于 cutoff 漏掉。
        ts = entry.get("timestamp")
        if cutoff and (not isinstance(ts, str) or _norm_utc_iso(ts) < cutoff):
            continue
        out.append(entry)
    return out


def _norm_utc_iso(ts: str) -> str:
    """时间戳归一为 ...Z 形态（+00:00 → Z），供同格式字典序比较。

    日志时间戳统一 UTC 以 "...Z" 落盘（core/logger.py），STATE.md 的 created 是
    "...+00:00" 形态；同构 ISO 字符串字典序即时间序（微秒位数差异的偏差远小于
    块粒度，不影响定位）。
    """
    return ts.replace("+00:00", "Z")


class _LogWindow(bytes):
    """带截断标注的日志窗口 bytes（_read_log_window_from 返回形态）。

    内容语义与普通 bytes 完全一致（decode/切片/相等比较不受影响，未截断路径
    返回值与无上限时期逐字节相等，既有调用方零改动兼容）；truncated=True
    表示窗口被 LOG_INDEX_ANCHOR_WINDOW 截断，上限外的日志内容不在返回值中。
    """

    truncated: bool

    def __new__(cls, data: bytes, truncated: bool = False) -> "_LogWindow":
        self = super().__new__(cls, data)
        self.truncated = truncated
        return self


def _skip_leading_giant_lines(f, start: int, size: int) -> int:
    """窗口起点落在超长行上时向后跳过连续超长行，返回新窗口起点。

    锚定窗口被超长行整体占据时（实测样本：首行 6.6MB 巨型行，1MB 窗口全部
    落在其内部），跳过该行后窗口才能覆盖其后可解析事件——超长行本身无信息
    价值（写侧已封顶，存量巨型行只求跳过，设计 D2）。起点为常规行（长度
    ≤ LOG_LINE_SKIP_THRESHOLD）时原样返回，常规日志窗口行为不变。
    """
    pos = start
    while pos < size:
        f.seek(pos)
        scanned = 0
        found_nl = False
        while True:
            read_len = min(LOG_INDEX_BLOCK, size - (pos + scanned))
            chunk = f.read(read_len) if read_len > 0 else b""
            if not chunk:
                break  # EOF：行直达文件尾
            nl = chunk.find(b"\n")
            if nl != -1:
                scanned += nl  # scanned = 行长（\n 前字节数）
                found_nl = True
                break
            scanned += len(chunk)
            # > 而非 >=（与 _read_lines_bounded 中部「行长度 > 阈值判弃」同口径，
            # code-review item 4eaae688eae1）：写侧封顶语义为「落盘单行 ≤
            # LOG_EVENT_MAX_BYTES」，行长恰等于阈值的合法事件行可达；>= 会在
            # 未见行界时把 \n 落在下一字节的该行提前误判为超长丢弃。
            if scanned > LOG_LINE_SKIP_THRESHOLD:
                break
        giant = scanned > LOG_LINE_SKIP_THRESHOLD
        if not giant:
            return pos
        # 是否越过行界（found_nl）只决定推进方式，不参与超长判定
        if found_nl:
            pos = pos + scanned + 1  # 超长行行尾 \n 的下一行首（连续超长行继续跳）
        else:
            # 阈值内无行界且未达 EOF：从已扫位置续读定位超长行尾
            nxt = _next_line_start(f, pos + scanned, size)
            if nxt == -1:
                return size  # 超长行直达 EOF：窗口退化为空
            pos = nxt
    return pos


def _read_lines_bounded(f, start: int, end: int) -> bytes:
    """顺序单遍读取 [start, end)，超长行按阈值判弃（improve-spec-topology-pipeline-view 1.5）。

    行长度 > LOG_LINE_SKIP_THRESHOLD 的行（存量巨型行，如 admin_monitor 单行
    6.6MB）内容不进入返回值——行前缀缓冲超过阈值即判超长并丢弃，仅继续顺序
    探测行界越过该行字节区间；常规行照常读入。读取 I/O 恰为窗口字节数一遍
    （不逐行回退重探测，尾窗高频路径的读取总量有界），单请求内存峰值以
    「阈值 + 单块」为界，不出现一次性读入超长行全文的内存峰值（code-review
    item bf7d7fd49c7f）。窗口末端截在行中间的残行语义与整读实现一致（由
    调用方逐行 json.loads 失败跳过）。
    """
    parts: list = []
    f.seek(start)
    pos = start
    buf = b""      # 当前行已读前缀（未遇行界期间累积，≤ 阈值 + 单块）
    giant = False  # 当前行已判超长：内容已弃，仅继续探测行界
    while pos < end:
        chunk = f.read(min(LOG_INDEX_BLOCK, end - pos))
        if not chunk:
            break
        pos += len(chunk)
        if giant:
            nl = chunk.find(b"\n")
            if nl != -1:
                giant = False
                buf = chunk[nl + 1:]
            continue
        nl = chunk.find(b"\n")
        if nl != -1:
            if len(buf) + nl <= LOG_LINE_SKIP_THRESHOLD:
                parts.append(buf + chunk[:nl] + b"\n")  # 含行尾 \n，保持逐行切分形态
            buf = chunk[nl + 1:]
        else:
            buf += chunk
            if len(buf) > LOG_LINE_SKIP_THRESHOLD:
                giant = True
                buf = b""
    if buf and len(buf) <= LOG_LINE_SKIP_THRESHOLD:
        parts.append(buf)  # 末端残行（窗口截在行中间的 ≤ 阈值残段）
    return b"".join(parts)


def _read_log_window_from(proot: Path, log_path: Path, start_ts: str) -> bytes:
    """从时间戳 start_ts 对应位置读取窗口（块偏移索引二分定位起点）。

    spec 时间轴的读取窗口：尾部 1MB 尾窗对跨窗口存活的长周期 spec 会静默截断
    早期事件（fenix-harness.log 无轮转持续增长后，早于尾窗的派发/报错/重派全部丢失）。
    改为按 spec created 锚定：日志 append-only 且时间戳单调，二分最后一个
    首行时间戳 < start_ts 的块，从该块读至窗口上限处（锚点前的残留行由调用方
    spec 名过滤兜底，属无害冗余）。start_ts 为空 → 从文件头读取（正确性优先，
    仅低频 REST 详情页触达）；块首行探测失败 → 保守回退从文件头读取。

    窗口上限 LOG_INDEX_ANCHOR_WINDOW（与尾窗同量级）：无上限时单请求内存随
    日志体积无界增长，锚点/文件头到文件尾跨度超上限只读上限处（保留锚点侧
    早期事件），超出部分按截断语义丢弃并以返回值 .truncated 标注（未截断为
    False）；上限外截在行中间的残行由调用方逐行 json.loads 失败跳过，与
    _read_log_tail_window 的尾窗截断同口径。
    """
    idx = _load_log_index(proot, log_path)
    size = idx.get("size", 0)
    offsets = idx.get("offsets", [0]) or [0]
    if size == 0:
        return _LogWindow(b"")

    def _read(start: int) -> "_LogWindow":
        # 窗口上限：起点到文件尾跨度无界时只读上限处，单请求内存不随日志体积
        # 线性放大；是否截断经 .truncated 携带给调用方。行切分经
        # _read_lines_bounded：超长行以 seek 越过（不整读入内存）；起点被超长
        # 行占据时先经 _skip_leading_giant_lines 跳过（否则 1MB 窗口整体落在
        # 巨型行内部，锚点后事件全部丢失）。常规日志两道防御均不触发，起点/
        # 终点/截断标记与整读实现逐字节一致。
        try:
            with log_path.open("rb") as f:
                start = _skip_leading_giant_lines(f, start, size)
                end = min(size, start + LOG_INDEX_ANCHOR_WINDOW)
                return _LogWindow(_read_lines_bounded(f, start, end), truncated=end < size)
        except OSError:
            return _LogWindow(b"")

    if not start_ts:
        return _read(0)
    target = _norm_utc_iso(start_ts)

    def _first_ts(offset: int) -> "str | None":
        try:
            with log_path.open("rb") as f:
                f.seek(offset)
                chunk = f.read(LOG_INDEX_BLOCK)
                if chunk.find(b"\n") == -1:
                    # 首行超 64KB 采样窗，按 LOG_LINE_SKIP_THRESHOLD（=写侧封顶）
                    # 判分而非径直判巨型行（code-review item b9f6202162bd：合法
                    # 128–256KB 封顶行——封顶前巨型错误转储截断后的典型体量、
                    # 读侧 _read_lines_bounded 已整行保留——曾被当作巨型行越过，
                    # 探测到的是下一行的时间戳，锚点精度无谓降为块级）：
                    # (a) 行长 ≤ 阈值（合法封顶行）：续读取行界后自行首整行读入
                    #     （内存上界「阈值 + 单块」，与读侧保留口径一致），精确
                    #     探测本行时间戳；
                    # (b) 行长 > 阈值（存量巨型行，实测样本首行 6.6MB）：整块
                    #     解析必失败 → 越过该行、从下一行界（向后扫描到的首个
                    #     \n）之后探测（同 _next_line_start 续读法），替代整体
                    #     放弃回退文件头——否则锚点后可解析事件全部丢失（实测
                    #     transitions=0 事故）。巨型行直达 EOF（无行界）→ None，
                    #     沿用保守回退。
                    next_start = _next_line_start(f, offset, size)
                    if next_start == -1:
                        return None
                    if next_start - 1 - offset <= LOG_LINE_SKIP_THRESHOLD:
                        f.seek(offset)
                        chunk = f.read(next_start - offset)
                    else:
                        f.seek(next_start)
                        chunk = f.read(LOG_INDEX_BLOCK)
            line = chunk.split(b"\n", 1)[0].decode("utf-8", errors="replace")
            return _norm_utc_iso(json.loads(line).get("timestamp", "")) or None
        except (OSError, json.JSONDecodeError, ValueError, UnicodeDecodeError, AttributeError, RecursionError):
            return None

    ts0 = _first_ts(offsets[0])
    if ts0 is None or ts0 >= target:
        return _read(0)
    lo, hi = 0, len(offsets) - 1
    # 不变量：块 lo 的首行 ts < target；收敛到满足条件的最大块
    while lo < hi:
        mid = (lo + hi + 1) // 2
        ts_mid = _first_ts(offsets[mid])
        if ts_mid is None:
            return _read(0)
        if ts_mid < target:
            lo = mid
        else:
            hi = mid - 1
    return _read(offsets[lo])


# 公开访问面（code-review item 2546f200e430）：timeline.py 跨组引用改用公开名
# （不跨组消费下划线私有名），与 _read_log_window_from 同一函数对象单源绑定。
read_log_window_from = _read_log_window_from


def get_recent_events(project_root, minutes=10, limit=30) -> list:
    """读取最近 N 分钟的 Fenix Harness 结构化日志事件。

    dashboard-log-offset-index D5：只读日志尾部 ≤1MB 窗口（块偏移索引定位），
    不再全量扫描日志文件；窗口外（早于尾部 1MB）的事件按截断语义不追溯。
    """
    logs_dir = Path(project_root) / ".fenix" / "logs"
    # is_dir() 仅吞 ENOENT/ENOTDIR 等存在性 errno，EACCES/EIO（权限收紧、挂载
    # 抖动）会直接上抛 OSError——裸探测失败沿本函数穿透致活动页事件端点 500，
    # 违背 server.py「数据源损坏以字段标记返回，不 500」契约。按 evolution_items
    # ._probe_is_dir 同款容错口径：探测失败按空目录落空态返回 []。
    # （code-review item 9fde9916c324）
    try:
        if not logs_dir.is_dir():
            return []
    except OSError:
        return []
    # 轮转备份名是 fenix-harness.log.1/.2（FlockRotatingFileHandler 标准命名，不以
    # .log 结尾），fenix-harness*.log 匹配不到，轮转后近期事件会静默丢失；改用
    # fenix-harness.log* 并排除伴随锁文件 fenix-harness.log.lock（core/logger.py，无日志内容）。
    # [fenix-ignore:ed928389e158] 倒序字典序下 fenix-harness.log（前缀）恒末位、fenix-harness.log.1（=最新备份，序号越大越旧）恒倒数第二，backupCount 升两位数时 [-2:] 选取不变（实测 N=10/12 仍 [.1, 当前]），不存在「漏读最新备份」。
    log_files = sorted(
        (p for p in logs_dir.glob("fenix-harness.log*") if not p.name.endswith(".lock")),
        reverse=True,
    )
    # cutoff 归一为 ...Z 形态再与日志时间戳（统一 ...Z 落盘）做字典序比较
    cutoff = _norm_utc_iso(
        (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
    )
    events = []
    # reverse 字典序下当前文件 fenix-harness.log 恒排最后（备份名是其前缀延长），
    # 取末 2 个 = 最近一个轮转备份 + 当前文件，且当前文件最后处理，
    # events[-limit:] 优先保留当前文件的新事件。
    for lf in log_files[-2:]:
        try:
            events.extend(_iter_tail_log_entries(proot=Path(project_root), lf=lf, cutoff=cutoff))
        except (OSError, UnicodeDecodeError):
            continue
    if limit <= 0:
        # limit=0 语义为「不返回事件」；events[-0:] 会退化为 events[0:] 返回全量
        return []
    return events[-limit:]


def _project_event_len(entry: dict) -> int:
    """序列化产物的 UTF-8 字节长（与 core/logger.py _json_len 同口径，replace 不抛）。"""
    return len(
        json.dumps(entry, ensure_ascii=False, default=str).encode("utf-8", "replace")
    )


def _cap_project_event(entry: dict, orig_bytes: int) -> dict:
    """超限项目事件截断防御：保证序列化单行 ≤ LOG_EVENT_MAX_BYTES（原位修改并返回）。

    与 core/logger.py JsonFormatter._cap_event 同构、封顶值同源（code-review
    item f729fb381a87；不跨组消费其私有实现）：① context 替换为占位摘要
    （truncated/orig_bytes/context_keys），message 等其余字段原样保留；② 替换
    后仍超限（message/component 等字符串字段单体超限）逐次折半尾部截断并附
    顶层 truncated 留痕，折半终止性与 256 轮上界同 core/logger.py；③ 折半尽
    仍超限（context 含超长键名致占位摘要自身超限等病态输入可达）丢弃 context，
    该形态下单行回归固定小尺寸，封顶在任意输入下可达。截断恒以 json.dumps
    产物落盘，保持合法 JSON 可解析（读侧逐行解析不受影响）。
    """
    if "context" in entry:
        orig_ctx = entry["context"]
        entry["context"] = {
            "truncated": True,
            "orig_bytes": orig_bytes,
            "context_keys": list(orig_ctx.keys()) if isinstance(orig_ctx, dict) else [],
        }
        if _project_event_len(entry) <= LOG_EVENT_MAX_BYTES:
            return entry
    entry["truncated"] = True
    for _ in range(256):
        if _project_event_len(entry) <= LOG_EVENT_MAX_BYTES:
            return entry
        for field in ("message", "component", "level"):
            val = entry.get(field)
            if isinstance(val, str) and val:
                entry[field] = val[: len(val) // 2] if len(val) > 1 else ""
                break
        else:
            break
    # 折半尽仍超限：仅 context 占位摘要自身超限（超长键名清单）可达，丢弃之。
    entry["context"] = {"truncated": True}
    return entry


def record_project_event(
    project_root, component: str, message: str, level: str = "INFO", context: dict | None = None
) -> None:
    """向项目事件日志追加一条结构化 JSON 事件（dashboard 操作的活动记录）。

    与 daemon 的 Logger（core/logger.py) 同构：JSON 行写入 `.fenix/logs/fenix-harness.log`，
    供 `get_recent_events`（活动页）读取展示。服务器进程与 daemon 进程分开部署，
    无法共享 Logger 实例，故按同一文件格式直接追加；daemon 与 dashboard 文件句柄
    O_APPEND 追加互不覆盖（RotatingFileHandler 轮转时按文件名匹配新文件）。
    写日志失败（目录不可写等）静默忽略——活动事件属可观测性增强，不阻断业务操作。

    Args:
        project_root: 项目根目录
        component: 事件组件名（如 dashboard / Fenix Harness）
        message: 事件内容（含 from/to 等归档动作描述）
        level: 日志级别（INFO 默认）
        context: 附加结构化上下文（可选，落为 JSON context 字段）
    """
    logs_dir = Path(project_root) / ".fenix" / "logs"
    try:
        logs_dir.mkdir(parents=True, exist_ok=True)
        entry = {
            # 全库时间戳统一 ``...Z`` 后缀（code-review item 7dc23d5ac2a6）：
            # isoformat() 自带 +00:00，再拼 "Z" 是非法 ISO-8601（+00:00Z），
            # 与 daemon（core/logger.py 的 .replace 同款写法）混排同秒内字典序
            # 错序、前端 Invalid Date。
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "level": level,
            "component": component,
            "message": message,
        }
        if context:
            entry["context"] = context
        line = json.dumps(entry, ensure_ascii=False, default=str)
        total = len(line.encode("utf-8", "replace"))
        if total > LOG_EVENT_MAX_BYTES:
            # 写侧同源封顶（code-review item f729fb381a87）：dashboard 侧事件
            # 此前无任何长度封顶，超大 message/context 落盘行超出读侧
            # LOG_LINE_SKIP_THRESHOLD 后在尾窗/锚定窗口全部读路径静默不可见。
            # 截断防御与 core/logger.py JsonFormatter._cap_event 同构（封顶值
            # 同源、不跨组消费其私有实现），产物保持合法 JSON 可解析；不超限
            # 路径逐字节不变。
            line = json.dumps(
                _cap_project_event(entry, total), ensure_ascii=False, default=str
            )
        # [fenix-ignore:3a4ea2594eec] 误报：单次 f.write(str) 经 TextIOWrapper+BufferedWriter 合并为一次 write() 系统调用整行落盘，超缓冲走直写路径不拆分，O_APPEND 下内核串行化——同 core/logger.py:161 strace 实测先例（两进程并发 1100 条 120–180KB 大行逐行解析 0 撕裂），「O_APPEND 追加互不覆盖」表述成立，不修
        with (logs_dir / "fenix-harness.log").open("a", encoding="utf-8") as f:
            # default=str 兜底：context 含 Path/datetime 等不可序列化对象时
            # 序列化为字符串而非抛 TypeError 穿透（写日志失败静默降级的承诺）
            f.write(line + "\n")
    # ValueError 族覆盖 UnicodeEncodeError：context/message 含 lone surrogate 时
    # ensure_ascii=False 产物在 utf-8 落盘编码阶段抛的是编码错误而非 OSError；
    # TypeError 覆盖序列化形态错误：default=str 只兜不可序列化的值、兜不住键，
    # context 携带非 str/int 键（如 tuple 键）时 json.dumps 抛 TypeError，
    # str() 自身抛 TypeError 同样在此收口——静默降级承诺要求可观测性
    # 写入绝不阻断业务操作。
    except (OSError, ValueError, TypeError):
        pass
