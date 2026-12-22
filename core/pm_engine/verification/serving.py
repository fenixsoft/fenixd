"""core.pm_engine.verification.serving — serving 工作树供给/实例管理/端口（refactor-verification-module D2）。

从 VerificationPipeline 摘出的 serving 工作树供给（_ensure_serving_worktree）、
静态/命令服务启动、实例登记/驱逐、应用可达性探测、端口探测、日志尾部读取
场景 URL 端口改写、verify round 追踪。纯结构搬移，零行为变化。

本模块 MUST NOT `import _legacy`（D2b 规则 1：门面依赖以显式 `pipeline` 参数注入）。
"""

import hashlib
import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from core.config import strict_bool
from core.platform import api as pal
from core.proc_utils import hold_free_port
from core.serving_registry import ServingRegistry, pid_alive
from core.verify_contract import (
    CommandVerifyServer,
    StaticVerifyServer,
    entry_preflight_error,
    provision_worktree_node_modules,
    resolve_deps_mode,
)

# 探针通过后的静置秒数与 legacy 兜底自启探活轮询（随 serving 组迁移）
POST_READY_SETTLE_SECONDS = 10
LEGACY_START_PROBE_ATTEMPTS = 30
LEGACY_START_PROBE_INTERVAL_SECONDS = 1

# 端口前向边界（单一份正则，收集/内存改写/持久化改写共用）：``:port`` 后随
# 路径/查询/片段/引号或串尾。各处自写一份会漂移——场景 URL 带 #fragment 或
# 引号边界时收集判定命中而改写不生效，重探持续失败走兜底路径。
_PORT_BOUNDARY = r"(?=[/\?#\"']|$)"

# code-review 53099fb34716：可达性探测仅认本机 origin——场景 URL 指向外部
# 站点时跳过判定并留痕（外链不可达≠应用不可达，不得触发 commands.start
# 自愈与端口改写）。本机归并 127.0.0.1/localhost/::1/0.0.0.0（urlparse 对
# IPv6 字面量去方括号归一为 ::1）。
_LOCAL_PROBE_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "0.0.0.0"})

# code-review ae02d9ad242e：主树 static 共享实例的缓存哨兵键。``_contract_
# static_servers`` 同一 dict 混用两种键空间（spec 名键与共享哨兵键），旧哨兵
# "main" 与合法 spec 名冲突：名为 main 的 spec 以 worktree/command 形态运行
# 时会覆写共享静态实例条目（后续 static+main 供给读出 dict 炸穿阶段 2.5），
# spec 终局 ``_evict_spec_serving`` 也会误驱逐共享实例。改用含 ``\0`` 的保留
# 形态——spec 名落 spec/changes 目录名，文件名不可能含 ``\0``，哨兵不可达。
_SHARED_MAIN_STATIC_KEY = "\0shared-main-static"


def _spec_name_path_error(spec_name: str):
    """spec 名路径分量校验：合法返回 None，非法返回人类可读原因。

    code-review 2c579adb670f：spec 名直接内插 serving worktree 目录名与
    boot.log 文件名，含路径分隔符或 ``..`` 分量的名字会把 ``git worktree
    add``/``open`` 引到 verify-serving 之外或嵌套出子目录。上游 state_machine.
    add_spec 无字符集约束（evolution/code-review 立项路径有 kebab-case 门，
    但 spec/changes 目录名等旁路无），故在拼点前按分量拒绝——不做 slug
    改写（改写目录命名会破坏既有 worktree 与缓存条目的复用确定性）。

    反斜杠显式拒绝（code-review 09cbecd85d6c）：POSIX 下 ``os.altsep`` 为
    None，含 ``\\`` 的名字不命中既有分隔符分支，却是 arbiter 失败签名
    ``::`` 转义（arbiter_failure_signature）的注入载体——spec 名含字面
    ``\\:\\:`` 时与含 ``::`` 的 spec 产出逐字节相同的签名键。反斜杠本就
    非正常 spec 名字符（存量 spec 目录零命中），在守卫单点按路径不安全
    一并拒绝，保住签名键形态不迁移（台账/配额/dead-man 存量落盘键兼容）。
    """
    if (
        not spec_name
        or spec_name in (".", "..")
        or "\x00" in spec_name
        or os.sep in spec_name
        or (os.altsep and os.altsep in spec_name)
        or "\\" in spec_name
        or ".." in Path(spec_name).parts
    ):
        return (
            f"spec 名含路径分隔符、反斜杠、NUL 或 '..' 分量，"
            f"拒绝拼入 serving 路径: {spec_name!r}"
        )
    return None


def _supply_signature(pipeline, contract) -> str:
    """provision+prepare 供给语义签名（serving worktree 复用门比对用）。

    code-review ebf3fd368921：worktree 层复用门原只比对 head/mode/wt_path
    存活，HEAD 未变而 verify.yaml 契约内容被改动（落位后、git 提交前自证
    重验窗口）时 provision+prepare 整体跳过、产物仍按旧契约语义复用。签名
    覆盖 provision 实际消费的 deps_mode、prepare 步骤（run/cwd）与
    serve_root/serve_cmd，任一变更判不匹配触发重建（旧条目缺键同口径）。

    有意豁免（code-review 5da260ef2704，非疏漏）：serve.port 与
    ready.timeout 不入签名——serve.port 仅在无 {port} 命令形态下作 legacy
    邻近扫描基准（发现侧另有进程归属扫描兜底，见 _serve_command_in_worktree
    /_main 的 legacy_hint 消费点），ready.timeout 仅 spawn 首次等待时消费，
    复用路径的 ready 探针经 _finalize_static 以新契约重跑（probe_ready）。
    两项变更按旧实例复用均无实际错误，故不改判重建；签名口径仅声明覆盖
    provision/prepare 消费面，勿误读为覆盖全部 serve 语义。
    """
    deps_mode = resolve_deps_mode(
        contract, pipeline._context.config_reader("verify.deps_mode", "")
    )
    payload = repr(
        [
            deps_mode,
            [(step.run, step.cwd) for step in contract.prepare],
            contract.serve.root,
            contract.serve.cmd or "",
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _ensure_serving_worktree(pipeline, spec_name: str, contract, mode: str):
    """serving worktree 供给（static/command 两型共享）。

    HEAD 未变且目录存活且供给语义签名一致时复用；否则停掉旧实例、重建
    worktree、provision 依赖（deps_mode）并执行契约 prepare（构建产物）。

    code-review ebf3fd368921：复用门补比对供给语义签名（_supply_signature）
    ——HEAD 未变而 verify.yaml prepare/serve 段被改动（落位后、git 提交前
    自证重验窗口）时判不匹配触发重建，不按旧契约产物复用。

    Returns:
        (wt_path, head, err, created)：wt_path=None 时 err 为人类可读原因；
        created 标记本轮是否新建 worktree（False=复用旧条目同一目录），
        供调用方失败早退分支清理孤儿目录（code-review e3d99b7b7862）。
        server 生命周期（启动/复用/停止）由调用方按 mode 管理。
    """
    # code-review 2c579adb670f：spec 名先过路径分量校验再拼目录名（下方
    # f"{spec_name}-{time.time_ns()}"），不合法走既有 (None, None, err)
    # 失败路径，不把 worktree add 引到 verify-serving 之外
    unsafe = _spec_name_path_error(spec_name)
    if unsafe:
        pipeline._context.logger.warning("pm_engine", unsafe)
        return None, None, unsafe, False
    serve_root = Path(pipeline._context.project_root) / ".fenix" / "verify-serving"
    # code-review 214ffd2f4934：mkdir 的 OSError（磁盘满/父目录权限/只读 fs）
    # 不再炸穿验证主流程，走既有 (None, None, err) 失败路径——与下方
    # rev-parse/worktree add/provision 各失败点同口径
    try:
        serve_root.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return None, None, f"serving 目录创建失败: {e}", False
    cache = pipeline.__dict__.setdefault("_contract_static_servers", {})
    # D9：经包命名空间延迟解析，使 patch("core.pm_engine.verification.run_prepare_steps") 生效
    import core.pm_engine.verification as _facade

    # code-review 205c8b9f37ed：校验 rev-parse returncode 并捕获 subprocess 异常，
    # 失败时走既有 (None, None, err) 失败路径（原先 git 失败时 head 静默为空串，
    # 缓存每轮落空全量重建；超时/OSError 则炸穿被兜成「新验证流程失败」）
    try:
        head_res = subprocess.run(
            ["git", "-C", str(pipeline._context.project_root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            # code-review 935de9d9e921：固化解码口径（对齐 knowledge_audit/
            # pipeline 仓库惯例）——text=True 缺省按 locale strict 解码，
            # git 输出混入非 UTF-8 字节时 UnicodeDecodeError（ValueError
            # 子类）不在下方 (OSError, SubprocessError) 捕获清单内，会炸穿
            # 失败早退路径
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError) as e:
        return None, None, f"获取验证 worktree HEAD 失败: {e}", False
    if head_res.returncode != 0:
        return None, None, (
            "获取验证 worktree HEAD 失败: "
            f"{(head_res.stderr or head_res.stdout).strip()[-200:]}"
        ), False
    head = head_res.stdout.strip()
    old = cache.get(spec_name)
    # code-review cd109376b90a：异形条目（外部改写 servers.json/半写残留）缺
    # wt_path 键时复用门以 .get 防御短路——落到下方清退分支，不 KeyError 炸穿
    # 供给主流程
    # code-review ebf3fd368921：复用门补比对供给语义签名——HEAD 未变窗口内
    # verify.yaml prepare/serve 段被改动（落位后、git 提交前自证重验）时不得
    # 按旧契约产物放行，判不匹配落到下方清退+重建路径重跑 provision+prepare
    # （旧条目缺键视为不匹配，对齐 45cdbe96ea1e 容错口径）
    # code-review item fcd8e3fab913：签名计算纳入 try 收口——_supply_signature
    # 内部经 config_reader 晚绑定转发读 verify.deps_mode，可抛 AttributeError
    # 等非转换类异常（judge_gate._budget_conserve_state item 9ec1ee10ecc1
    # 同因放宽先例）。裸调在本函数唯一 try 之外的复用门炸穿，会沿
    # _serve_*_in_worktree → _ensure_app_reachable（调用方无 try）放大为整轮
    # 验证回滚，绕过「供给失败 → 失败返回 → 廉价重派」契约。按本函数既有
    # (None, None, err, False) 失败路径收口（与上方 rev-parse 失败分支同口径：
    # 此时 cache 未动，旧缓存条目原样保留，交由下轮复用门自愈）。
    try:
        sig = _supply_signature(pipeline, contract)
    except Exception as e:  # noqa: BLE001 — 非转换类异常按供给失败收口，不炸穿可达性门禁
        return None, None, f"供给语义签名计算失败: {e}", False
    if (
        old is not None
        and old.get("head") == head
        and old.get("mode") == mode
        and old.get("contract_sig") == sig
        and old.get("wt_path")
        and Path(old["wt_path"]).is_dir()
    ):
        return old["wt_path"], head, None, False
    if old is not None:
        # verify-process-lifecycle D6：command 型旧实例 HEAD 变更前先移除登记
        old_server = old.get("server")
        if isinstance(old_server, CommandVerifyServer):
            pipeline._unregister_serving_instance(spec_name, old_server)
        try:
            # code-review cd109376b90a：条目缺 server 键时判空跳过（对齐
            # _evict_spec_serving 防御形态），不 AttributeError 炸穿供给
            if old_server is not None:
                old_server.stop()
        except Exception as e:
            # fix-deferred-findings 健壮性：stop() 失败不再静默吞掉，补日志
            # （对齐 _evict_spec_serving 样板；不调换 unregister 顺序）
            pipeline._context.logger.warning(
                "pm_engine",
                f"停止旧 serving 实例 '{spec_name}' 失败（不影响重建）: {e}",
            )
        # command-主树条目（_serve_command_in_main）只有 server/mode 两键：
        # 无 wt_path 时跳过 worktree 清理（对齐 _evict_spec_serving 防御形态）
        old_wt = old.get("wt_path")
        if old_wt:
            pipeline._remove_serving_worktree(old_wt)
        # code-review e96dc4a61601：清退完成即驱逐缓存条目——后续 worktree
        # add/provision/prepare 任一失败早退时，缓存不再滞留指向已 stop 实例
        # 与已删目录的死条目（StaticVerifyServer 无 ok 门，
        # _current_instance_base_url 会把已停止实例当现存实例返回）
        cache.pop(spec_name, None)
    # code-review 340873fcc988：后缀用纳秒时间戳——秒级后缀在「上轮 worktree
    # 清理失败目录残留 + 本轮同秒重建」时与新路径撞名，git worktree add 因
    # 路径已存在直接失败（本轮以难懂的「worktree 创建失败」告终，下一轮才
    # 因时间戳变化自愈）
    # code-review 78057677e669/f7d8c757c7e8：目录命名契约 {spec}-{时间戳后缀}
    # （≥10 位数字：秒级 10 位 / 纳秒 19 位均合法）。回收侧
    # serving_reclaim.parse_spec_from_worktree_name 以 \d{10,} 解析同一契约
    # （解析函数不反向共享，避免 serving_reclaim → serving 依赖）——后缀
    # 形态变更须两侧联动，否则回收对新增命名整段空转（fail-safe 保留）。
    wt = serve_root / f"{spec_name}-{time.time_ns()}"
    # code-review a02f05cbf835：与上方 rev-parse 同口径兜底——git 缺失/权限/
    # 60s 超时抛出的 OSError/subprocess.SubprocessError 不再炸穿验证主流程，
    # 走既有 (None, None, err) 失败路径（对齐 _remove_serving_worktree 口径）
    try:
        r = subprocess.run(
            [
                "git",
                "-C",
                str(pipeline._context.project_root),
                "worktree",
                "add",
                "--detach",
                str(wt),
                "HEAD",
            ],
            capture_output=True,
            text=True,
            # code-review 935de9d9e921：固化解码口径（对齐 knowledge_audit/
            # pipeline 仓库惯例）——text=True 缺省按 locale strict 解码，
            # 非 UTF-8 字节的 UnicodeDecodeError 不在下方异常捕获清单内，
            # 会炸穿失败早退路径
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as e:
        return None, None, f"验证 worktree 创建失败: {e}", False
    if r.returncode != 0:
        return None, None, (
            "验证 worktree 创建失败: " f"{(r.stderr or r.stdout).strip()[-200:]}"
        ), False
    # code-review 7470b5d89795：provision 抛异常（网络/npm 故障）时清理刚建的
    # worktree 再走既有失败路径，避免 .fenix/verify-serving/ 累积孤儿目录
    try:
        provision_worktree_node_modules(
            wt,
            pipeline._context.project_root,
            sorted({(s.cwd or ".") for s in contract.prepare}),
            mode=resolve_deps_mode(contract, pipeline._context.config_reader("verify.deps_mode", "")),
            logger=pipeline._context.logger,
        )
    except Exception as e:
        pipeline._remove_serving_worktree(wt)
        return None, None, f"验证 worktree 依赖供给失败: {e}", False
    err = _facade.run_prepare_steps(contract, wt)
    if err:
        pipeline._remove_serving_worktree(wt)
        return None, None, f"验证契约 prepare 失败（worktree 内）: {err}", False
    return str(wt), head, None, True


def _serve_static_in_main(pipeline, spec_name, contract, scenarios_path) -> tuple:
    """方案 1（默认）：主树构建 + 主树起服务。同 root 复用已启动实例。

    code-review a6337eba0acb：本路径只写共享键 ``_SHARED_MAIN_STATIC_KEY``、
    从不清 spec 键条目——上一轮以 worktree 作用域运行遗留的 spec 键条目
    （server/wt_path）会滞留：旧实例不 stop、旧 serving worktree 不清理，且
    ``_current_instance_base_url`` 对 spec 键优先，滞留旧实例的 base_url
    会被当作本轮实例供给引擎（与本轮新主树实例 split-brain）。供给前先按
    单一 ``_evict_spec_serving`` 清退样板驱逐 spec 键旧条目（幂等，无旧
    条目安全空转；共享键 ``_SHARED_MAIN_STATIC_KEY`` 不受影响）。
    """
    root_dir = Path(pipeline._context.project_root) / contract.serve.root
    if not root_dir.is_dir():
        return False, False, f"验证契约 serve.root 不存在: {contract.serve.root}"
    pipeline._evict_spec_serving(spec_name)
    cache = pipeline.__dict__.setdefault("_contract_static_servers", {})
    # code-review eebbe4ee6341：共享实例的查-建-存与 stop+重建为无锁序列时，
    # 并发验证轮（同一 pipeline 实例可并发跑不同 spec，pipeline/scenario_gate
    # 既有口径）在冷启动窗口同时读到 None 会各自构造 StaticVerifyServer、后写
    # 覆盖先写——先建实例的服务线程与监听 socket 失去引用且无 stop 路径；
    # root 变化重建分支同样可能停掉另一 spec 正在使用的共享实例。以实例级锁
    # 串行化该临界区（_finalize_static 探针/静置在锁外，不串行化整轮验证）。
    _lock = pipeline.__dict__.setdefault(
        "_shared_main_static_lock", threading.Lock()
    )
    with _lock:
        srv = cache.get(_SHARED_MAIN_STATIC_KEY)
        if (
            srv is None
            or srv.root != root_dir.resolve()
            # code-review 44136ea7d6c0：静态服务线程存活门（对齐 worktree 侧
            # 3d75f84caf3c 同款，getattr 容缺属性）——ThreadingHTTPServer 服务
            # 线程意外退出后不再把死实例逐轮复用（否则 _finalize_static 探针
            # 每轮打已死 base_url 判失败，且无任何分支重建，static+main 作用域
            # 的验证轮持续 env 失败直至 daemon 重启）；门不过时 stop 旧实例并
            # 重建，与 worktree 静态路径对齐
            or not getattr(srv, "alive", False)
        ):
            if srv is not None:
                # code-review 1f6c032a0802：存活门不过恰在「旧实例线程意外死亡」
                # 的异常态触发，stop() 失败（socket 关闭等）不得炸穿 static+main
                # 作用域的整条供给路径——对齐同文件其余 stop 调用点 try/except +
                # warning 样板，把可自愈的死实例重建照常走完
                try:
                    srv.stop()
                except Exception as stop_err:
                    pipeline._context.logger.warning(
                        "pm_engine",
                        f"停止旧静态服务实例 'main' 失败（不影响重建）: {stop_err}",
                    )
            # code-review 46f18dea34ee：构造抛 OSError（端口连续 EADDRINUSE、
            # bind 权限异常等）时收口为 (False, False, err) 失败返回——与
            # command 侧端口分配失败（36ef6311efcc）同口径走可达性 fail-fast/
            # infra-retry 廉价重派通道，不炸穿阶段 2.5
            try:
                srv = StaticVerifyServer(root_dir)
            except OSError as e:
                pipeline._context.logger.warning(
                    "pm_engine", f"静态服务实例构造失败（主树）: {e}"
                )
                return False, False, f"静态实例启动失败: {e}"
            cache[_SHARED_MAIN_STATIC_KEY] = srv
    return pipeline._finalize_static(srv, contract, scenarios_path, "主树")


def _serve_static_in_worktree(pipeline, spec_name, contract, scenarios_path) -> tuple:
    """方案 2：专用 serving worktree 内构建 + 起静态服务（隔离主树运行实例）。

    worktree 每次 HEAD 变化时重建（分离 HEAD、自管理生命周期，位于
    .fenix/verify-serving/，gitignore 排除）；HEAD 未变时复用已启动实例
    与产物（replan 循环不重复构建）。
    """
    wt, head, err, created = pipeline._ensure_serving_worktree(
        spec_name, contract, mode="static"
    )
    if wt is None:
        return False, False, err
    cache = pipeline.__dict__.setdefault("_contract_static_servers", {})
    old = cache.get(spec_name)
    if (
        old is not None
        and old.get("mode") == "static"
        and old.get("head") == head
        # code-review 45cdbe96ea1e：HEAD 未变而 verify.yaml serve 段被改动
        # （落位后、git 提交前的自证重验窗口）时不得复用旧契约实例——对齐
        # 主树侧 _serve_static_in_main 的 srv.root 比对：复用门前比对写侧
        # 补存的 serve.root；旧条目缺键 .get 判不匹配触发重建（既有容错口径）
        and old.get("serve_root") == contract.serve.root
        and isinstance(old.get("server"), StaticVerifyServer)
        # code-review 3d75f84caf3c：静态服务线程存活门（对齐 command 侧
        # old["server"].ok 门）——线程意外退出后不再把死实例逐轮复用；
        # 门不过时仅重建静态服务实例，worktree 目录与产物复用不动
        and old["server"].alive
        # code-review b7aa1db41ee6：与 _ensure_serving_worktree 同款目录存活
        # 校验——HEAD 未变而 worktree 被外部清掉时，旧实例服务根目录已不存在
        # （复用即场景整批 404），落到下方重建分支改用刚重建的 worktree
        # code-review c4fe5e459fed：缺 wt_path 键的异形条目以 .get 真值短路
        # （与 _ensure_serving_worktree 复用门同款；Path(None) 会 TypeError，
        # 须先短路），落到下方重建分支覆写缓存，不 KeyError 炸穿供给主流程
        and old.get("wt_path")
        and Path(old["wt_path"]).is_dir()
    ):
        return pipeline._finalize_static(
            old["server"], contract, scenarios_path, "验证 worktree（复用）"
        )
    root_dir = Path(wt) / contract.serve.root
    if not root_dir.is_dir():
        # code-review 2931d3ff2963：created 门控删除（对齐 command 侧
        # e3d99b7b7862 纪律）——复用态不动：旧缓存条目仍引用同一目录，
        # 无条件删会令旧 StaticVerifyServer 线程对着已删目录应答 404、残留
        # 死条目；留待复用门 is_dir 失败走既有重建自愈路径。
        if created:
            pipeline._remove_serving_worktree(wt)
        return False, False, f"验证契约 serve.root 不存在: {contract.serve.root}"
    if old is not None:
        # code-review b53dc36cb6cc：覆写缓存前对旧静态实例补 stop 收尾（对齐
        # command 侧 73a34755ac94/930961aee7ee 同款）——旧实例的守护线程与
        # 已 bind 的 ThreadingHTTPServer 监听 socket 仅由 stop 关闭，直接
        # 覆写缓存会令旧端口被永久占用、线程滞留至 daemon 退出
        old_server = old.get("server")
        try:
            # isinstance 守卫：缓存 dict 与 command 侧共用（_contract_static_
            # servers），serve.kind 两轮间翻转时旧条目可能是命令实例，其收尾
            # 由 command 侧自身负责，不在此误停
            if isinstance(old_server, StaticVerifyServer):
                old_server.stop()
        except Exception as stop_err:
            pipeline._context.logger.warning(
                "pm_engine",
                f"停止旧静态服务实例 '{spec_name}' 失败（不影响重建）: {stop_err}",
            )
    # code-review 46f18dea34ee：构造抛 OSError（端口连续 EADDRINUSE、
    # bind 权限异常等）时收口为 (False, False, err) 失败返回——与
    # command 侧端口分配失败（36ef6311efcc）同口径走可达性 fail-fast/
    # infra-retry 廉价重派通道，不炸穿阶段 2.5
    try:
        srv = StaticVerifyServer(root_dir)
    except OSError as e:
        pipeline._context.logger.warning(
            "pm_engine", f"静态服务实例构造失败 '{spec_name}': {e}"
        )
        # code-review 10894ed107e8：补齐与上方 serve.root 缺失分支
        # （2931d3ff2963）及 command 路径四失败分支（e3d99b7b7862/
        # 8e1342b22228）同口径的收尾——本轮新建 serving worktree 随构造
        # 失败清理，不再等 serving_reclaim 600s 周期兜底回收；复用态不动
        # （created=True 时 _ensure_serving_worktree 已 pop 旧条目、本分支
        # 无可驱逐项；created=False 时旧条目仍引用同一目录，pop 会令下一
        # 轮重建失去 old_wt 清理锚点致目录滞留，交由 alive 复用门自愈重建）
        if created:
            pipeline._remove_serving_worktree(wt)
        return False, False, f"静态实例启动失败: {e}"
    # serve_root 补存供复用门比对 verify.yaml serve 段改动
    # （code-review 45cdbe96ea1e；旧条目缺键视为不匹配触发重建）；
    # contract_sig 补存供 _ensure_serving_worktree 复用门比对契约内容改动
    # （code-review ebf3fd368921）
    cache[spec_name] = {
        "server": srv,
        "wt_path": wt,
        "head": head,
        "mode": "static",
        "serve_root": contract.serve.root,
        "contract_sig": _supply_signature(pipeline, contract),
    }
    return pipeline._finalize_static(
        cache[spec_name]["server"], contract, scenarios_path, "验证 worktree"
    )


def _retire_cached_instance(pipeline, spec_name, old, cache, *, on_fail_note, evict):
    """旧命令实例清退样板单一实现（_serve_command_in_worktree 五分支共享）。

    code-review 7be7de6a1e72：Popen 异常/启动即死/重启三分支逐字重复的
    「unregister → 判空 stop → 捕异常 warning → 按需驱逐缓存」序列收敛到
    本助手，后续修补单点同步。on_fail_note 参数化日志尾注（「失败返回」/
    「重启」文案逐字保留）；evict=False 为重启分支既有口径——旧条目随即
    被新实例条目覆写，不重复 pop（73a34755ac94）。
    code-review 61a0640ad4b7：端口分配失败/入口预检失败两早失败分支补齐
    同口径收尾，本函数五条失败分支清退口径不再漂移。code-review
    f7001bc72d4c：四条失败分支 evict 改 created——复用态（created=False）
    保留条目作下轮 old_wt 清理锚点（对齐 static 路径 10894ed107e8 口径），
    不再驱逐致下轮缓存 miss 另建 worktree、旧目录滞留到 serving_reclaim
    600s 周期兜底；新建态（created=True）旧条目已被 _ensure_serving_worktree
    清退驱逐（old 恒为 None、收尾调用不可达），维持原 evict=True 语义。
    code-review 7f9ab73f07e0：原实现误写 evict=not created，真值表与本段
    声明及 static 侧 10894ed107e8 口径相反——四条失败分支仅在复用态
    （created=False）可达，not created 恰好驱逐应保留的锚点条目，拨正为
    evict=created。
    """
    old_server = old.get("server")
    if isinstance(old_server, CommandVerifyServer):
        pipeline._unregister_serving_instance(spec_name, old_server)
    try:
        # code-review cd109376b90a：条目缺 server 键时判空跳过（对齐
        # _evict_spec_serving 防御形态），不 AttributeError 炸穿
        if old_server is not None:
            old_server.stop()
    except Exception as stop_err:
        pipeline._context.logger.warning(
            "pm_engine",
            f"停止旧 serving 实例 '{spec_name}' 失败（不影响{on_fail_note}）: {stop_err}",
        )
    # code-review 5761d716adce：清退完成即驱逐缓存条目（对齐
    # _ensure_serving_worktree e96dc4a61601 口径），缓存不再滞留
    # 指向已 stop 旧实例的死条目
    if evict:
        cache.pop(spec_name, None)


# [fenix-ignore:d22cbb0313a4] 与 _serve_command_in_main 已实质分叉（本侧 HEAD 缓存复用门+created worktree 生命周期+失败分支手工 unregister+stop；main 侧永不复用、失败分支无收尾、仅成功路径走 _evict_spec_serving），参数化须先裁决清退语义属行为变更，serving 为全部验证 run 关键路径，最小改动纪律下风险大于收益。
def _serve_command_in_worktree(pipeline, spec_name, contract, scenarios_path) -> tuple:
    """命令型被测实例的 worktree 隔离（serve.kind=command + static_scope=worktree）。

    full-stack 验证的解法：serving worktree 内 prepare 构建产物，再以
    worktree 为 cwd 启动 serve.cmd——后端 API 与前端产物同为本次 HEAD 的
    真实形态（static 模式无 API，交付物端点被迫 mock＝假阴性放大器）。
    端口注入（与 static 模式「框架分配、实例消费」同范式）：启动前分配
    空闲端口，经 {port} 占位符替换 + FENIX_VERIFY_PORT 环境变量双通道
    注入——实例永不与既有实例（主树常驻实例等）争抢端口；未消费注入的
    存量契约由 CommandVerifyServer 进程归属/邻近扫描兜底发现。HEAD 未变
    时复用已启动实例。

    与 ``_serve_command_in_main`` 约 90 行同构（legacy 参数解析/入口预检/
    Popen spawn/boot.log/就绪收尾近乎逐行重复），结构性差异仅 cwd 与
    worktree 生命周期——两侧改动须同步另一侧（code-review dbe41e3fd97b）。
    """
    wt, head, err, created = pipeline._ensure_serving_worktree(
        spec_name, contract, mode="command"
    )
    if wt is None:
        return False, False, err
    cache = pipeline.__dict__.setdefault("_contract_static_servers", {})
    old = cache.get(spec_name)
    if (
        old is not None
        and old.get("mode") == "command"
        and old.get("head") == head
        # code-review 45cdbe96ea1e：HEAD 未变而 verify.yaml serve.cmd 被改动
        # 时不得复用旧命令实例（与 static 门 serve_root 比对同口径，值补存
        # 于写侧；旧条目缺键 .get 判不匹配触发重启分支）
        and old.get("serve_cmd") == (contract.serve.cmd or "")
        and isinstance(old.get("server"), CommandVerifyServer)
        and old["server"].ok
        # code-review b7aa1db41ee6：同 _serve_static_in_worktree——目录消失
        # 不复用，落到下方重启分支复用刚重建的 worktree
        # code-review c4fe5e459fed：缺 wt_path 键的异形条目以 .get 真值短路
        # （与 _ensure_serving_worktree 复用门同款；Path(None) 会 TypeError，
        # 须先短路），落到下方重启分支覆写缓存，不 KeyError 炸穿供给主流程
        and old.get("wt_path")
        and Path(old["wt_path"]).is_dir()
    ):
        return pipeline._finalize_static(
            old["server"], contract, scenarios_path, "命令 worktree（复用）"
        )
    # 端口占位（code-review item eb7fb0c8d239）：find_free_port 探测即释放，
    # 探测与 Popen 之间存在 TOCTOU 窗口（legacy 邻近快照/入口预检可达数秒），
    # 端口被并发进程抢占会致实例启动失败。hold_free_port 占住端口直到下方
    # Popen 前一刻才释放（任意 shell 命令无法经 fd 移交继承绑定，空窗收敛
    # 到 close→spawn 一瞬；与 _serve_command_in_main 同构，两侧改动须同步）。
    # code-review 36ef6311efcc：端口分配失败（_bind_retry 3 次 bind 仍
    # OSError：fd/临时端口耗尽等）走既有 (False, False, err) 失败路径，
    # 由调用方可达性 fail-fast 升级通道兜底，不炸穿阶段 2.5。
    try:
        _port_holder = hold_free_port()
    except OSError as e:
        # code-review 7993d3636f8f：与预检失败/spawn 异常/启动即死分支同口径
        # ——本轮新建的 serving worktree 随端口分配失败清理（复用态不动），
        # 不再等 serving_reclaim 600s 周期兜底回收
        if created:
            pipeline._remove_serving_worktree(wt)
        # code-review 61a0640ad4b7：补齐与 spawn 异常/启动即死分支同口径的
        # 旧实例收尾——能带 old 走到本分支即上方复用门未判过，判死旧实例的
        # servers.json 登记移除与 boot.log 句柄关闭不拖延到 serving_reclaim
        # 600s 周期兜底，否则每轮重走「复用门判死→重建→同因失败」滞留
        if old is not None:
            _retire_cached_instance(
                pipeline, spec_name, old, cache, on_fail_note="失败返回", evict=created
            )
        return False, False, f"验证端口分配失败: {e}"
    port = _port_holder.getsockname()[1]
    # legacy 兜底参数：邻近扫描基准（serve.port 或 cmd 内端口数字）与
    # 启动前监听快照（跳过既有实例端口）。cmd 引用 {port} 后两者皆不需要
    # （code-review 43f462839c68：以 {port} 引用为门跳过 legacy 解析与 pre
    # 快照——注入成功的正常路径不消费这组参数，不再白付 51 端口并发探测；
    # 实例无视注入端口自绑时仍有进程归属发现兜底），仅存量无 {port} 命令
    # 才做邻近扫描准备。
    orig_cmd = contract.serve.cmd or ""
    m = re.search(r"(?:--port|-p)\s+(\d+)", orig_cmd)
    legacy_hint = (
        None
        if "{port}" in orig_cmd
        else contract.serve.port or (int(m.group(1)) if m else None)
    )
    # 入口存在性预检（design D1）：{port} 替换前的原 cmd 检查（{port} 不在
    # 路径段）；入口文件不存在 → fail-fast，不 spawn、不跑场景，场景执行数=0。
    preflight_err = entry_preflight_error(orig_cmd, Path(wt))
    if preflight_err:
        # code-review 717cebb27a1d：预检失败早退同样确定性释放占位 socket
        # （对齐正常路径 Popen 前显式 close，不依赖引用计数回收）；
        # f94a245435cc：close 前移到信号落盘/worktree 清理之前——任一后续
        # 调用抛异常时占位 fd 不落 GC 兜底
        try:
            _port_holder.close()
        except OSError:
            pass
        pipeline._write_verify_contract_missing(
            spec_name,
            f"{preflight_err}（入口存在性预检失败，spawn 前 fail-fast）",
            f"serve.cmd 原文={orig_cmd!r}; cwd={wt}",
            recommended_action=(
                "Administrator 修正 .fenix/verify.yaml serve.cmd 入口路径："
                "按错误信息中「候选」提示修正，或确认构建产物已生成后重验"
            ),
        )
        # code-review e3d99b7b7862：本轮新建的 serving worktree 随预检失败
        # 清理（对齐 provision/prepare 失败即清理纪律，code-review
        # 7470b5d89795）；复用态不动——旧缓存条目仍引用同一目录
        if created:
            pipeline._remove_serving_worktree(wt)
        # code-review 61a0640ad4b7：与 spawn 异常/启动即死分支同口径——预检
        # 失败早退同样收尾复用门判死的旧实例（登记移除与 boot.log 句柄关闭
        # 即时完成，不拖延到 serving_reclaim 600s 周期兜底）；evict=created
        # （f7001bc72d4c/7f9ab73f07e0）：复用态保留条目作 old_wt 清理锚点、
        # 新建态旧条目已被 _ensure_serving_worktree 清退驱逐
        if old is not None:
            _retire_cached_instance(
                pipeline, spec_name, old, cache, on_fail_note="失败返回", evict=created
            )
        return False, False, preflight_err
    # code-review 6cea9255ff17：pre 快照剔除口径与发现侧 _probe 对齐（窗口
    # + http_error_ok 探针构造已单源收敛到 _legacy_probe_window_snapshot，
    # 76ad7387b00e：ec542abf1f9c 上界修复当年须三处逐一落地即漂移实证）
    # code-review 02e2fb679352：快照计算移到入口预检通过之后——预检失败早退
    # 分支不消费快照，失败路径不再白付 51 端口并发探测开销；仍在占位 socket
    # close 之前取值，成功路径值内容与移动前等价（{port} 注入形态下
    # legacy_hint=None 直接空集）
    pre = _legacy_probe_window_snapshot(legacy_hint)
    cmd_str = orig_cmd.replace("{port}", str(port))
    env = {**os.environ, "FENIX_VERIFY_PORT": str(port)}
    # Popen 前一刻释放占位 socket（code-review item eb7fb0c8d239）：
    # 端口分配与子进程绑定之间的竞态窗口收敛到 close→spawn 一瞬
    try:
        _port_holder.close()
    except OSError:
        pass
    # design D3：worktree 路径同样落盘 boot.log（非 DEVNULL 吞掉），
    # 启动即死错误证据经 CommandVerifyServer 句柄关闭前可读。
    boot_log = pipeline._open_boot_log(spec_name)
    try:
        proc = pal.spawn_detached(
            cmd_str,
            shell=True,
            cwd=str(wt),
            stdout=boot_log,
            stderr=boot_log,
            new_session=True,
            env=env,
        )
    except Exception as e:
        boot_log.close()
        # code-review 8e1342b22228：补齐与预检失败/启动即死两分支同口径的
        # 收尾——本轮新建 serving worktree 随 spawn 异常清理（复用态不动），
        # 不再等 serving_reclaim 600s 周期兜底；重启分支的旧实例 unregister
        # + stop 不因 spawn 异常延后（stop 对已死进程安全）
        if created:
            pipeline._remove_serving_worktree(wt)
        if old is not None:
            _retire_cached_instance(
                pipeline, spec_name, old, cache, on_fail_note="失败返回", evict=created
            )
        return False, False, f"验证命令实例启动失败: {e}"
    srv = CommandVerifyServer(
        proc,
        port,
        timeout=contract.ready.timeout or 60,
        legacy_hint=legacy_hint,
        legacy_pre=pre,
        boot_log=boot_log,
    )
    if not srv.ok:
        # 启动即死：boot.log 尾部附入失败描述（Cannot find module 等）
        boot_tail = pipeline._read_boot_log_tail(spec_name, boot_log)
        srv.stop()
        # code-review e3d99b7b7862：本轮新建的 serving worktree 随启动即死
        # 清理（复用态不动）；boot.log 句柄已由 srv.stop() 关闭，仅目录本体
        # 滞留——不再等 serving_reclaim 600s 周期兜底回收
        if created:
            pipeline._remove_serving_worktree(wt)
        if old is not None:
            # code-review 930961aee7ee：补齐与 Popen 异常分支（8e1342b22228）/
            # 重启分支（73a34755ac94）同口径的旧实例收尾——能带 old 走到本
            # 分支即上方复用门未满足（如实例中途死亡 ok=False、worktree 被
            # 外部清掉），旧实例的 servers.json 登记移除与 boot.log 句柄关闭
            # 不拖延到 serving_reclaim 600s 周期兜底（stop 对已死进程安全）
            _retire_cached_instance(
                pipeline, spec_name, old, cache, on_fail_note="失败返回", evict=created
            )
        return (
            False,
            False,
            ((srv.failure_note or "验证命令实例未就绪（注入端口未被消费）") + boot_tail),
        )
    if old is not None:
        # code-review 73a34755ac94：重启分支（复用门不满足，如实例中途死亡
        # ok=False）覆盖缓存前对旧 server 补一次 unregister + stop——与
        # _ensure_serving_worktree 重建路径 / _evict_spec_serving 同口径，
        # 半死实例的进程组清理不拖延到 serving_registry 周期清扫、boot.log
        # 句柄不靠 GC 兜底（stop 对已死进程安全）。
        _retire_cached_instance(
            pipeline, spec_name, old, cache, on_fail_note="重启", evict=False
        )
    # serve_cmd 补存供复用门比对 verify.yaml serve 段改动
    # （code-review 45cdbe96ea1e；旧条目缺键视为不匹配触发重启）；
    # contract_sig 补存供 _ensure_serving_worktree 复用门比对契约内容改动
    # （code-review ebf3fd368921）
    cache[spec_name] = {
        "server": srv,
        "wt_path": wt,
        "head": head,
        "mode": "command",
        "serve_cmd": orig_cmd,
        "contract_sig": _supply_signature(pipeline, contract),
    }
    # verify-process-lifecycle D6：command 型实例创建时登记
    # （pid/port/spec/worktree），终局/周期清扫按 liveness 收割。
    pipeline._register_serving_instance(spec_name, srv, wt_path=wt)
    return pipeline._finalize_static(srv, contract, scenarios_path, "命令 worktree")


# [fenix-ignore:d22cbb0313a4] 与 _serve_command_in_worktree 已实质分叉（本侧永不复用缓存、失败分支无 old 收尾、覆写前走 _evict_spec_serving 单一样板；worktree 侧手工 unregister+stop+worktree 生命周期），参数化须先裁决清退语义属行为变更，serving 为全部验证 run 关键路径，最小改动纪律下风险大于收益。
def _serve_command_in_main(pipeline, spec_name, contract, scenarios_path) -> tuple:
    """命令型被测实例的主树路径（serve.kind=command + static_scope=main）。

    与 ``_serve_command_in_worktree`` 同构，仅 cwd 换为主树项目根（主树
    prepare 已在其上游完成构建）：``{port}`` 替换 + FENIX_VERIFY_PORT
    注入、CommandVerifyServer 三段式端口发现、serving 实例登记、
    ``_finalize_static``（BASE_URL 全量改写 + 就绪探针）收尾。

    **不复用缓存、每验证新建实例**：worktree 版的 HEAD 缓存复用依赖
    「HEAD 未变 ⇒ 产物未变」这一 worktree 专属不变量，主树工作区状态比
    HEAD 变化更频繁（未提交改动 + prepare 重建产物），照搬会测得旧产物、
    违 BASE_URL 新鲜性铁律。但仍以 ``spec_name`` 为键写入
    ``_contract_static_servers``（server/mode 元数据），供
    ``_evict_spec_serving`` 终局回收——禁用键 ``_SHARED_MAIN_STATIC_KEY``
    （该键为 static 主树共享实例哨兵、多 spec 共享、终局豁免）。
    code-review a6337eba0acb：
    覆写条目前先经 ``_evict_spec_serving`` 清退上一轮旧条目（unregister →
    stop → worktree 清理，对作用域翻转遗留的 worktree 形态条目同样兼容），
    同 spec 连轮不再滞留旧实例与其 servers.json 登记。

    与 ``_serve_command_in_worktree`` 约 90 行同构——两侧改动须同步另一侧
    （清退口径已分叉：本侧走 ``_evict_spec_serving`` 单一样板，worktree 侧
    手工 unregister + stop；code-review dbe41e3fd97b）。
    """
    cache = pipeline.__dict__.setdefault("_contract_static_servers", {})
    # 端口占位（code-review item eb7fb0c8d239）：find_free_port 探测即释放，
    # 探测与 Popen 之间存在 TOCTOU 窗口（legacy 邻近快照/入口预检可达数秒），
    # 端口被并发进程抢占会致实例启动失败。hold_free_port 占住端口直到下方
    # Popen 前一刻才释放（任意 shell 命令无法经 fd 移交继承绑定，空窗收敛
    # 到 close→spawn 一瞬；与 _serve_command_in_worktree 同构，两侧改动须同步）。
    # code-review 36ef6311efcc：端口分配失败（_bind_retry 3 次 bind 仍
    # OSError：fd/临时端口耗尽等）走既有 (False, False, err) 失败路径，
    # 由调用方可达性 fail-fast 升级通道兜底，不炸穿阶段 2.5。
    try:
        _port_holder = hold_free_port()
    except OSError as e:
        return False, False, f"验证端口分配失败: {e}"
    port = _port_holder.getsockname()[1]
    # legacy 兜底参数：邻近扫描基准（serve.port 或 cmd 内端口数字）与
    # 启动前监听快照（跳过既有实例端口）。cmd 引用 {port} 后两者皆不需要
    # （code-review 43f462839c68：以 {port} 引用为门跳过 legacy 解析与 pre
    # 快照——注入成功的正常路径不消费这组参数，不再白付 51 端口并发探测；
    # 实例无视注入端口自绑时仍有进程归属发现兜底），仅存量无 {port} 命令
    # 才做邻近扫描准备。
    orig_cmd = contract.serve.cmd or ""
    m = re.search(r"(?:--port|-p)\s+(\d+)", orig_cmd)
    legacy_hint = (
        None
        if "{port}" in orig_cmd
        else contract.serve.port or (int(m.group(1)) if m else None)
    )
    # 入口存在性预检（design D1）：{port} 替换前的原 cmd 检查（{port} 不在
    # 路径段）；入口文件不存在 → fail-fast，不 spawn、不跑场景，场景执行数=0。
    preflight_err = entry_preflight_error(orig_cmd, pipeline._context.project_root)
    if preflight_err:
        # code-review 717cebb27a1d：预检失败早退同样确定性释放占位 socket
        # （对齐正常路径 Popen 前显式 close，不依赖引用计数回收）；
        # f94a245435cc：close 前移到信号落盘之前——写信号盘 IO 故障抛异常
        # 时占位 fd 不落 GC 兜底
        try:
            _port_holder.close()
        except OSError:
            pass
        pipeline._write_verify_contract_missing(
            spec_name,
            f"{preflight_err}（入口存在性预检失败，spawn 前 fail-fast）",
            f"serve.cmd 原文={orig_cmd!r}; cwd={pipeline._context.project_root}",
            recommended_action=(
                "Administrator 修正 .fenix/verify.yaml serve.cmd 入口路径："
                "按错误信息中「候选」提示修正，或确认构建产物已生成后重验"
            ),
        )
        return False, False, preflight_err
    # code-review 6cea9255ff17：pre 快照剔除口径与发现侧 _probe 对齐（窗口
    # + http_error_ok 探针构造已单源收敛到 _legacy_probe_window_snapshot，
    # 76ad7387b00e：ec542abf1f9c 上界修复当年须三处逐一落地即漂移实证）
    # code-review 02e2fb679352：快照计算移到入口预检通过之后——预检失败早退
    # 分支不消费快照，失败路径不再白付 51 端口并发探测开销；仍在占位 socket
    # close 之前取值，成功路径值内容与移动前等价（{port} 注入形态下
    # legacy_hint=None 直接空集）
    pre = _legacy_probe_window_snapshot(legacy_hint)
    cmd_str = orig_cmd.replace("{port}", str(port))
    env = {**os.environ, "FENIX_VERIFY_PORT": str(port)}
    # Popen 前一刻释放占位 socket（code-review item eb7fb0c8d239）：
    # 端口分配与子进程绑定之间的竞态窗口收敛到 close→spawn 一瞬
    try:
        _port_holder.close()
    except OSError:
        pass
    # design D3：主树路径同样落盘 boot.log（非 DEVNULL 吞掉），
    # 启动即死错误证据经 CommandVerifyServer 句柄关闭前可读。
    boot_log = pipeline._open_boot_log(spec_name)
    try:
        proc = pal.spawn_detached(
            cmd_str,
            shell=True,
            cwd=str(pipeline._context.project_root),
            stdout=boot_log,
            stderr=boot_log,
            new_session=True,
            env=env,
        )
    except Exception as e:
        boot_log.close()
        return False, False, f"验证命令实例启动失败: {e}"
    srv = CommandVerifyServer(
        proc,
        port,
        timeout=contract.ready.timeout or 60,
        legacy_hint=legacy_hint,
        legacy_pre=pre,
        boot_log=boot_log,
    )
    if not srv.ok:
        # 启动即死：boot.log 尾部附入失败描述（Cannot find module 等）
        boot_tail = pipeline._read_boot_log_tail(spec_name, boot_log)
        srv.stop()
        return (
            False,
            False,
            ((srv.failure_note or "验证命令实例未就绪（注入端口未被消费）") + boot_tail),
        )
    # code-review a6337eba0acb：覆写条目前先按单一清退样板驱逐旧条目——
    # 上一轮可能以 static_scope=worktree 运行（旧条目含 server/wt_path 与
    # servers.json 登记），直接覆写会让旧实例不 stop、登记不 unregister、
    # 旧 serving worktree 不 _remove_serving_worktree（旧 pid 登记永久
    # 残留到 daemon 周期清扫）。_evict_spec_serving 幂等（无旧条目安全
    # 空转），对缺 wt_path 的 command-主树旧条目同型兼容；主树 static
    # 共享键 _SHARED_MAIN_STATIC_KEY 不受影响。
    pipeline._evict_spec_serving(spec_name)
    cache[spec_name] = {
        "server": srv,
        "mode": "command",
    }
    # verify-process-lifecycle D6：command 型实例创建时登记
    # （pid/port/spec），终局/周期清扫按 liveness 收割。
    pipeline._register_serving_instance(spec_name, srv)
    return pipeline._finalize_static(srv, contract, scenarios_path, "命令主树")


def _serve_repair_branch_instance(pipeline, spec_name: str, wt_path: str,
                                  tip: str, contract, scenarios_path) -> tuple:
    """fastlane 受理重验：在修复 worktree 内构建被测实例并注册 serving 条目
    （evo-fix-fastlane-reverify-repair-visibility 1.1）。

    与 ``_serve_static_in_worktree`` / ``_serve_command_in_worktree`` 的结构性
    差异：worktree 不新建（调用方传入已受理修复的 worktree，基线=分支 tip），
    无 HEAD 缓存复用门（条目随重验终态由受理段整体拆除，生命周期窗口仅
    一次重验）；prepare/serve 语义与既有路径同源。

    Returns:
        (ok, user_blocked, note)：ok=False 时 note 为人类可读原因（受理段
        据此留痕并放空转对账兜底），不炸穿 fastlane 承接主链。

    条目带 ``fastlane_repair`` 印记：``_execute_stage2`` 执行根决策据此收编
    修复 worktree 并登记空转对账印记；``_evict_spec_serving`` 拆除形态与
    既有条目一致（stop server；worktree 由受理段经 worktree 清理通道回收，
    本函数不动 worktree 本体）。
    """
    ctx = pipeline._context
    wt = Path(wt_path)
    serve = contract.serve
    scenarios_path = Path(scenarios_path)
    # ── 依赖供给 + prepare（产物不在 git，修复 worktree 内重跑契约 prepare；
    # 与 serving/snapshot 同一 provision+prepare 路径）──
    prepare_steps = getattr(contract, "prepare", None)
    if prepare_steps:
        try:
            provision_worktree_node_modules(
                wt,
                ctx.project_root,
                sorted({(s.cwd or ".") for s in prepare_steps}),
                mode=resolve_deps_mode(
                    contract, ctx.config_reader("verify.deps_mode", "")
                ),
                logger=ctx.logger,
            )
        except Exception as e:  # noqa: BLE001 — 供给失败按 note 返回（不炸穿承接）
            return False, False, f"修复分支实例依赖供给失败: {type(e).__name__}: {e}"
        import core.pm_engine.verification as _facade

        err = _facade.run_prepare_steps(contract, wt)
        if err:
            return False, False, f"修复分支实例契约 prepare 失败: {err}"
    if not (serve and (serve.kind == "static" or (serve.kind == "command" and serve.cmd))):
        # 无 serve 契约（纯 cli 集）：不建实例，执行根由快照基线（1.4）承接。
        # 返回 ok=True 但不注册条目——调用方仅消费 ok/note 做 serving_note
        # 留痕与日志（fastlane._ensure_repair_branch_serving）；登记状态由
        # 缓存条目 fastlane_repair 印记承载（本分支不产生条目即无登记），
        # 空转对账按 exec_root_saw_repair 判定。
        return True, False, "修复分支无 serve 契约（纯 cli 形态，快照基线承接）"
    if serve.kind == "static":
        root_dir = wt / serve.root
        if not root_dir.is_dir():
            return False, False, f"修复分支 serve.root 不存在: {root_dir}"
        try:
            srv = StaticVerifyServer(root_dir)
        except OSError as e:
            return False, False, f"修复分支静态实例启动失败: {e}"
        cache = pipeline.__dict__.setdefault("_contract_static_servers", {})
        # code-review b272092b3f78：覆写前清退上一验证轮遗留的 spec 键旧条目
        # （worktree static/command 或 main command 形态）——否则旧 server
        # 线程/进程与 servers.json 登记失去引用，本函数失败分支的
        # _retire_cached_instance 只清退新写条目。复用 _retire_cached_instance
        # 既有通道（对齐重启分支 73a34755ac94 口径；不调 _evict_spec_serving
        # ——其对带 wt_path 条目一律强删 serving worktree，旧条目目录清退归
        # serving_reclaim 周期兜底），evict=True 后随即写入修复分支条目。
        old = cache.get(spec_name)
        if old is not None:
            _retire_cached_instance(
                pipeline, spec_name, old, cache, on_fail_note="重建", evict=True
            )
        cache[spec_name] = {
            "server": srv,
            "wt_path": str(wt),
            "head": tip or "",
            "mode": "static",
            "serve_root": serve.root,
            "fastlane_repair": True,
        }
        ok, _ub, note = pipeline._finalize_static(
            srv, contract, scenarios_path, "fastlane 修复分支"
        )
        if not ok:
            # 探针失败/origin 改写失败：实例即拆（stop + 缓存条目驱逐），受理段
            # 按失败 note 放空转对账兜底，不持半死实例进重验。清退走
            # _retire_cached_instance 而非 _evict_spec_serving（code-review
            # 25bd047502a9）：后者对带 wt_path 条目一律 _remove_serving_worktree
            # 强删，本条目 wt_path 正是调用方传入的受理修复 worktree——本体回收
            # 归受理段清理通道（docstring 口径），与同函数预检/启动失败等
            # 不动 worktree 的失败分支对齐。
            _retire_cached_instance(
                pipeline, spec_name, cache[spec_name], cache,
                on_fail_note="失败返回", evict=True,
            )
            return False, False, note
        return True, False, note
    # ── command 型：与 _serve_command_in_worktree 同构（端口注入 + 预检 +
    # spawn + CommandVerifyServer 三段式发现），无缓存复用门（见 docstring）。
    # code-review 824097883a0a：cache/old 读取上移到失败分支之前（对齐
    # _serve_command_in_worktree 61a0640ad4b7 样板形态）——下方端口分配
    # 失败/预检失败/spawn 异常/启动即死四条失败分支据此对上一验证轮遗留
    # 的旧条目补收尾（登记移除与进程 stop 即时完成，不拖延到
    # serving_registry 周期清扫；受理段 _teardown_repair_reverify 的
    # _evict_spec_serving 兜底只在重验终态生效，重验窗口内不动旧实例）。
    # evict=False 沿样板失败分支可达场景语义（created=False 保留条目作旧
    # serving worktree 下轮清理锚点，f7001bc72d4c/10894ed107e8 口径；本
    # 函数无 _ensure_serving_worktree 新建态、无上游驱逐，样板 evict=
    # created 在可达场景恒为 False），不驱逐致下轮缓存 miss 另建 worktree、
    # 旧目录滞留 serving_reclaim 周期兜底；回落 main 域 serving 覆写点与
    # 受理段终态拆除均按缓存条目回收该锚点。成功覆写点既有 retire
    # （b272092b3f78）复用同一引用，不再重复读取。
    cache = pipeline.__dict__.setdefault("_contract_static_servers", {})
    old = cache.get(spec_name)
    try:
        _port_holder = hold_free_port()
    except OSError as e:
        # 旧条目收尾（口径见上 824097883a0a，同 _serve_command_in_worktree
        # 61a0640ad4b7 端口分配失败分支）
        if old is not None:
            _retire_cached_instance(
                pipeline, spec_name, old, cache, on_fail_note="失败返回", evict=False
            )
        return False, False, f"修复分支实例端口分配失败: {e}"
    port = _port_holder.getsockname()[1]
    orig_cmd = serve.cmd or ""
    m = re.search(r"(?:--port|-p)\s+(\d+)", orig_cmd)
    legacy_hint = (
        None
        if "{port}" in orig_cmd
        else serve.port or (int(m.group(1)) if m else None)
    )
    preflight_err = entry_preflight_error(orig_cmd, wt)
    if preflight_err:
        try:
            _port_holder.close()
        except OSError:
            pass
        # 旧条目收尾（口径见上 824097883a0a，同 _serve_command_in_worktree
        # 61a0640ad4b7 入口预检失败分支）
        if old is not None:
            _retire_cached_instance(
                pipeline, spec_name, old, cache, on_fail_note="失败返回", evict=False
            )
        return False, False, preflight_err
    pre = _legacy_probe_window_snapshot(legacy_hint)
    cmd_str = orig_cmd.replace("{port}", str(port))
    env = {**os.environ, "FENIX_VERIFY_PORT": str(port)}
    try:
        _port_holder.close()
    except OSError:
        pass
    boot_log = pipeline._open_boot_log(spec_name)
    try:
        proc = pal.spawn_detached(
            cmd_str,
            shell=True,
            cwd=str(wt),
            stdout=boot_log,
            stderr=boot_log,
            new_session=True,
            env=env,
        )
    except Exception as e:  # noqa: BLE001 — spawn 失败按 note 返回
        boot_log.close()
        # 旧条目收尾（口径见上 824097883a0a，同 _serve_command_in_worktree
        # 8e1342b22228 spawn 异常分支）
        if old is not None:
            _retire_cached_instance(
                pipeline, spec_name, old, cache, on_fail_note="失败返回", evict=False
            )
        return False, False, f"修复分支命令实例启动失败: {e}"
    srv = CommandVerifyServer(
        proc,
        port,
        timeout=contract.ready.timeout or 60,
        legacy_hint=legacy_hint,
        legacy_pre=pre,
        boot_log=boot_log,
    )
    if not srv.ok:
        boot_tail = pipeline._read_boot_log_tail(spec_name, boot_log)
        srv.stop()
        # 旧条目收尾（口径见上 824097883a0a，同 _serve_command_in_worktree
        # 930961aee7ee 启动即死分支）
        if old is not None:
            _retire_cached_instance(
                pipeline, spec_name, old, cache, on_fail_note="失败返回", evict=False
            )
        return (
            False,
            False,
            ((srv.failure_note or "修复分支命令实例未就绪") + boot_tail),
        )
    # code-review b272092b3f78：同 static 写点——覆写前清退上一验证轮遗留的
    # spec 键旧条目（unregister + stop 既有通道），不拖延到
    # serving_registry 周期清扫；evict=True 后随即写入修复分支条目。
    # （cache/old 引用见上方 824097883a0a 上移读取点，失败分支未走到的
    # 成功路径上二者与原地重读等价）
    if old is not None:
        _retire_cached_instance(
            pipeline, spec_name, old, cache, on_fail_note="重启", evict=True
        )
    cache[spec_name] = {
        "server": srv,
        "wt_path": str(wt),
        "head": tip or "",
        "mode": "command",
        "serve_cmd": orig_cmd,
        "fastlane_repair": True,
    }
    pipeline._register_serving_instance(spec_name, srv, wt_path=str(wt))
    ok, _ub, note = pipeline._finalize_static(
        srv, contract, scenarios_path, "fastlane 修复分支"
    )
    if not ok:
        # 同 static 失败分支口径（code-review 25bd047502a9）：清退只 stop
        # 实例 + 驱逐缓存条目，不动受理修复 worktree 本体（归受理段清理
        # 通道）——_evict_spec_serving 会经 _remove_serving_worktree 强删。
        _retire_cached_instance(
            pipeline, spec_name, cache[spec_name], cache,
            on_fail_note="失败返回", evict=True,
        )
        return False, False, note
    return True, False, note


def _finalize_static(pipeline, srv, contract, scenarios_path, scope_label) -> tuple:
    """BASE_URL 注入 + 就绪探针：static 两类 scope 的共同收尾。

    探针通过后静置 ``POST_READY_SETTLE_SECONDS`` 再放行开跑场景：探针
    语义只保证「探针路径此刻可达」，冷实例的后端收尾/前端首帧渲染仍有
    长尾（add-spec-hooks 第 1 轮 4 个 web 场景白屏 env 事故——探针通过
    与场景开跑同一秒）。与 browser 首帧渲染等待、探针鉴别力自检同层，
    白屏防复发第三道纵深。用户指令 2026-09-06。静置按「探针通过」一刀切，
    不分实例冷热：HEAD 未变的复用分支（worktree static/command）与主树
    共享实例的连轮复用同样汇入本函数并静置——warm 实例每轮白付 10s 属
    有意纵深，不按 created/复用标记跳过（code-review 349e84a1184e）。
    """
    # D9：经包命名空间延迟解析，使 patch("core.pm_engine.verification.rewrite_scenarios_origin") 生效
    import core.pm_engine.verification as _facade

    # 防御式取 logger：既有测试以 `VerificationPipeline.__new__` 裸构造（不设
    # _pm/_context，D10「测试零修改」契约），getattr 缺省兜 None——真实链路
    # （有 _pm）仍能拿到 logger 供 rewrite_scenarios_origin 记 WARNING。
    _ctx = getattr(pipeline, "_context", None)
    _logger = getattr(_ctx, "logger", None)
    n = _facade.rewrite_scenarios_origin(scenarios_path, srv.base_url, _logger)
    # -1 = 已解析出候选目标但写盘失败（BASE_URL 铁律未落盘，WARNING 已由
    # rewrite_scenarios_origin 记录）——note 与「本无需改写」(0) 可判别，
    # 不再同值混淆（code-review item 90ca963ad6e7）；n == -1 时下方
    # fail-closed 早退拒绝放行（code-review ad0ee010a131），不放仍持旧
    # origin 的场景集进引擎执行。
    rewrite_note = (
        f"场景 origin 改写 {n} 处"
        if n >= 0
        else "场景 origin 改写写盘失败（BASE_URL 未落盘）"
    )
    if n == -1:
        # code-review ad0ee010a131：写盘失败＝场景文件仍指向旧 origin，探针
        # 打的是新实例地址，探针通过证明不了场景可正确寻址——放行只会让整
        # 批场景按未改写旧 URL 执行伪失败并烧掉整轮（走全价升级通道）。按
        # fail-closed 早退，交阶段 2.5 既有可达性 fail-fast 通道（infra-
        # retry 车道 0 场景廉价重派，下一轮重验时改写重试；返回形态对齐
        # 下方探针失败分支）。
        return (
            False,
            False,
            f"验证契约 static[{scope_label}]: 被测实例 {srv.base_url}"
            f"（{rewrite_note}）— 场景 origin 未落盘，拒绝放行待下轮改写重试",
        )
    ok, probe_note = _facade.probe_ready(srv.base_url, contract.ready)
    if not ok:
        note = (
            f"验证契约 static[{scope_label}]: 被测实例 {srv.base_url}"
            f"（{rewrite_note}）— {probe_note}"
        )
        return (False, False, note)
    # D9：POST_READY_SETTLE_SECONDS 经门面解析（测试 patch 包级常量生效）
    settled = _facade.POST_READY_SETTLE_SECONDS
    time.sleep(settled)
    note = (
        f"验证契约 static[{scope_label}]: 被测实例 {srv.base_url}"
        f"（{rewrite_note}，探针通过后静置 "
        f"{settled}s）— {probe_note}"
    )
    return (True, False, note)


def _remove_serving_worktree(pipeline, wt_path) -> None:
    # best-effort 清理不向上抛：调用点（_ensure_serving_worktree /
    # _evict_spec_serving）均在各自 try 块之外，git worktree remove
    # 超时（进程占用/NFS 挂起）或 OSError 炸穿会把清理失败变成验证
    # 主流程异常——对齐本文件其余 subprocess 写点的异常兜底与
    # _evict_spec_serving 的非阻塞语义
    try:
        r = subprocess.run(
            [
                "git",
                "-C",
                str(pipeline._context.project_root),
                "worktree",
                "remove",
                "--force",
                str(wt_path),
            ],
            capture_output=True,
            text=True,
            # code-review 935de9d9e921：固化解码口径（对齐 knowledge_audit/
            # pipeline 仓库惯例）——text=True 缺省按 locale strict 解码，
            # 非 UTF-8 字节的 UnicodeDecodeError 不在下方 (OSError,
            # SubprocessError) 捕获清单内，会击穿「best-effort 清理不向上
            # 抛」承诺（下方 prune 同口径）
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        # code-review 40d00d0ca687：非零返回码（目录被进程占用/权限等）不抛
        # 异常但目录滞留，只能靠 serving_reclaim 600s 周期兜底回收——不留痕
        # 则排障时无法从日志区分「未清理」与「已清理」（对齐本文件其余
        # subprocess 写点的失败留痕口径；重试/rmtree 降级归 serving_reclaim）
        if r.returncode != 0:
            pipeline._context.logger.warning(
                "pm_engine",
                f"serving worktree 清理失败 '{wt_path}'（非阻塞，rc={r.returncode}）: "
                f"{(r.stderr or r.stdout).strip()[-200:]}",
            )
        prune = subprocess.run(
            ["git", "-C", str(pipeline._context.project_root), "worktree", "prune"],
            capture_output=True,
            text=True,
            # code-review 935de9d9e921：固化解码口径（对齐 knowledge_audit/
            # pipeline 仓库惯例）——同上方 remove 写点，防 UnicodeDecodeError
            # 击穿「best-effort 清理不向上抛」承诺
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        if prune.returncode != 0:
            pipeline._context.logger.warning(
                "pm_engine",
                f"serving worktree prune 失败 '{wt_path}'（非阻塞，rc={prune.returncode}）: "
                f"{(prune.stderr or prune.stdout).strip()[-200:]}",
            )
    except (OSError, subprocess.SubprocessError) as e:
        pipeline._context.logger.warning(
            "pm_engine", f"serving worktree 清理失败 '{wt_path}'（非阻塞）: {e}"
        )


# ── 被测实例登记制（verify-process-lifecycle D6）─────────────────
# serve.kind=command 与 _ensure_app_reachable 兜底 spawn 的实例创建时
# 向 .fenix/verify-serving/servers.json 登记（pid/port/spec/worktree），
# 停止时移除；spec 终局与 daemon 周期清扫按 /proc liveness 收割。


def _register_serving_instance(
    pipeline, spec_name: str, server, wt_path=None, hint_port=None
) -> None:
    """command 型实例创建时登记。幂等：同 (pid,spec) 已登记则跳过。"""
    try:
        port = getattr(server, "port", None) or hint_port or 0
        ServingRegistry(pipeline._context.project_root, pipeline._context.logger).register(
            server.pid, port, spec_name, wt_path or ""
        )
    except Exception as e:
        pipeline._context.logger.warning(
            "pm_engine", f"serving 实例登记失败 '{spec_name}'（非阻塞）: {e}"
        )


def _unregister_serving_instance(pipeline, spec_name: str, server) -> None:
    """command 型实例停止时移除登记。幂等：无匹配条目安全空转。"""
    try:
        ServingRegistry(pipeline._context.project_root, pipeline._context.logger).remove(
            server.pid, spec_name
        )
    except Exception as e:
        pipeline._context.logger.warning(
            "pm_engine", f"serving 实例登记移除失败 '{spec_name}'（非阻塞）: {e}"
        )


def _evict_spec_serving(pipeline, spec_name: str) -> None:
    """spec 终局（done/verified）后回收其被测实例并驱逐缓存。

    command 型：stop 进程 + 移除 servers.json 登记 + 移除 serving worktree；
    static 型：stop 实例。幂等：无缓存条目/无登记时安全空转。
    主树 static 共享实例（哨兵键 ``_SHARED_MAIN_STATIC_KEY``）不在此列
    （多 spec 共享，保留；code-review ae02d9ad242e：哨兵含 ``\0``，合法
    spec 名不可达，spec 名恰为 main 时 pop("main") 也不再命中共享条目）。
    """
    cache = pipeline.__dict__.get("_contract_static_servers", {})
    old = cache.pop(spec_name, None)
    if old is None:
        return
    server = old.get("server")
    try:
        if server is not None and hasattr(server, "pid"):
            # 登记过的实例同步移除登记——缓存条目含两类：CommandVerifyServer
            # （worktree command 与主树 command 两型，创建时经
            # _register_serving_instance 登记）与 StaticVerifyServer
            # （worktree static，无 pid 属性、创建时不登记），故 unregister
            # 以 hasattr(server, "pid") 区分；兜底 spawn 的裸 Popen 只进
            # ServingRegistry 不进本缓存，其回收由周期 sweep 按 liveness
            # 收割（code-review 3e6d4b449ab8、62187b87a79c）
            pipeline._unregister_serving_instance(spec_name, server)
        if server is not None:
            # code-review 07bce05c191b：去掉 ok 门——CommandVerifyServer 的
            # boot.log 句柄唯一关闭点是 stop()，ok=False 跳过会泄漏 fd；
            # stop 自身对已死进程安全（killpg 已捕 ProcessLookupError），
            # 与 _ensure_serving_worktree 的无条件清理口径对齐
            server.stop()
    except Exception as e:
        pipeline._context.logger.warning(
            "pm_engine", f"spec 终局实例回收失败 '{spec_name}'（非阻塞）: {e}"
        )
    wt = old.get("wt_path")
    if wt:
        pipeline._remove_serving_worktree(wt)


def _current_instance_base_url(pipeline, spec_name: str) -> str:
    """本轮被测实例的 base_url（契约统一供给，引擎分发给各 Runner）。

    取代旧「从候选场景 navigate 步骤文本正则考古 base_url」的回退逻辑
    （该逻辑在场景失联时会漏判）：serve 流程已确定实例地址，直接取。

    优先级：
      1. ``_contract_static_servers`` 缓存中的 server.base_url
         （契约 static/command 两型：worktree 作用域键=spec_name、
         主树 static 共享实例键=哨兵 ``_SHARED_MAIN_STATIC_KEY``）；
      2. 无契约兜底 spawn（commands.start）时查 serving 登记；
      3. 均无 → 空串（引擎/web runner 落回 navigate 考古，api runner
         无实例形态探针保守健康）。
    """
    cache = pipeline.__dict__.get("_contract_static_servers", {})
    for key in (spec_name, _SHARED_MAIN_STATIC_KEY):
        entry = cache.get(key)
        if entry is None:
            continue
        srv = entry.get("server") if isinstance(entry, dict) else entry
        if srv is not None and getattr(srv, "base_url", ""):
            # verify-process-lifecycle D6 配套：缓存实例可能已被
            # serving_registry 周期清扫收割（spec 轮间回 implementing 时
            # 「无在飞 spec」即杀进程）——对已死实例不得当作现存可达
            # 实例返回，否则契约轻量自证/探针探死端口永久失败，
            # 环境死循环（fix-dashboard-fault-isolation 实证）。
            # StaticVerifyServer 无 ok 属性（线程驻留），getattr 默认
            # True；code-review 599267a0d3ae：存活门改双属性口径——补
            # alive 门（对齐 StaticVerifyServer.alive 线程存活门
            # 3d75f84caf3c 与 _serve_static_in_main/_worktree 复用门同款），
            # 服务线程意外退出的死实例地址不再被当作现存实例分发；无该
            # 属性的老形态 getattr 默认 True 保持放行；
            # CommandVerifyServer.ok 含进程 liveness。
            if not (getattr(srv, "ok", True) and getattr(srv, "alive", True)):
                continue
            return srv.base_url
    # 兜底 spawn（commands.start，无契约）：serving 登记里的端口。
    # code-review a2acf612103e：登记按追加序落盘（entries() 最老在前），
    # 实例死亡后重 spawn 的场景下同 spec 会同时存在旧死条目与新活条目，
    # 命中首个（最老）匹配会把整轮请求打向死端口——按 /proc 存活过滤
    # （复用 serving_registry.pid_alive，pid 非法/非正按死亡剔除，口径同
    # sweep），多匹配时取 registered_at 最新；与上方缓存路径的死亡实例
    # 守卫（ok 门）同口径。
    try:
        reg = ServingRegistry(pipeline._context.project_root, pipeline._context.logger).entries()
        candidates = [
            e
            for e in reg or []
            if isinstance(e, dict)
            and e.get("spec") == spec_name
            and e.get("port")
            and isinstance(e.get("pid"), int)
            and e["pid"] > 0
            and pid_alive(e["pid"])
        ]
        if candidates:
            # code-review 08352ada6688：registered_at 防御同上方逐字段过滤
            # ——servers.json 外部可改写，字符串型时间戳与 int 数值比较会在
            # max 内抛 TypeError，被下方裸 except 吞掉后 base_url 静默返回
            # 空串（api/web runner 集体退回 navigate 考古）；非数值形态按
            # 0（最老）参与比较。
            newest = max(
                candidates,
                key=lambda e: e["registered_at"]
                if isinstance(e.get("registered_at"), (int, float))
                else 0,
            )
            return f"http://127.0.0.1:{newest['port']}"
    except Exception:
        pass
    return ""


# ── serving dist 新鲜度探针（fix-verdict-env-exemption-admin-handshake 2.1/2.2）──
# add-session-composer 2026-09-25 事故：verify prepare 的 build 在 serving
# worktree 侧跑，刷不到主树常驻被测实例——merge-back 重建是唯一刷新点且
# 失败仅 logger.error，主树 dist 陈旧无人现场重建，空态文案类断言整轮伪
# env 失败被裁决豁免放行。探针把「产物新鲜」变成开跑前置条件，重建动作
# 自 merge-back 单点扩散到 serving 层（design D3：构建契约与 merge-back
# 同源，不在 serving 层硬编码 npm run build）。


def _dist_probe_scenario_sid(sc) -> str:
    """场景元素 → sid（TestScenario 对象 / dict 双形态归一，防御性兜底空串）。"""
    if isinstance(sc, dict):
        return str(sc.get("scenario_id") or sc.get("id") or "")
    to_dict = getattr(sc, "to_dict", None)
    if callable(to_dict):
        try:
            d = to_dict()
            if isinstance(d, dict):
                return str(d.get("scenario_id") or d.get("id") or "")
        except Exception:  # noqa: BLE001
            pass
    return str(getattr(sc, "scenario_id", "") or getattr(sc, "id", "") or "")


def _probe_dist_freshness(pipeline, spec_name: str) -> str:
    """verify run 前 dist 新鲜度探针（serving-dist-freshness-probe）。

    比对口径（design D3）：dashboard static src 树最新 mtime vs served dist
    入口产物（``dist/index.html``）mtime——src 较新即判滞后。不做内容哈希
    （全树哈希开销大且 vite 产物 hash 文件名会误报）。探针在验证场景开跑前
    执行一次（每次 run 至多一次），场景间不重复。

    直通形态（零动作零副作用，恒返回空串）：
      - 被测实例为 worktree 自建形态（``_contract_static_servers`` 缓存条目
        带 wt_path：prepare 已在本 worktree 构建，产物天然新鲜）；
      - 无被测实例登记（纯 cli 轮 / serving 未建立）；
      - dashboard static src 树不存在（被测项目非 dashboard 形态，探针无对象）；
      - 配置显式关闭（``verify.dist_probe: false``，缺省开启）：被测项目与
        Fenix Harness 同布局（存在 dashboard static src 与 dist/index.html）但并非
        dashboard 形态的「同布局异项目」，可关掉这条 Fenix Harness 自验证专用防线
        （code-review cd7359e31c0e）；
      - served dist 入口产物不存在（从未构建，交既有 prepare 流程兜底，
        不在本探针制造新失败模式）；
      - dist 新鲜（构建时间不早于 src 最新内容时间）。

    Returns:
        空串 = 探针通过（新鲜或直通），可以开跑场景；
        非空 = 探针判滞后且自动重建失败的错误现场（构建失败尾部日志）——
        调用方 MUST NOT 以陈旧 dist 静默开跑，按环境性失联语义处置。
    """
    from core.worktree_manager import DASHBOARD_STATIC_ROOT
    from core.worktree_manager.dist_conflicts import run_dist_build

    # ── 被测实例形态判定：worktree 自建形态直通 ──
    # 缓存形态：worktree 条目为 dict 且带 wt_path；主树 static 共享实例
    # （哨兵键 _SHARED_MAIN_STATIC_KEY）缓存的是 server 对象本身；主树
    # command 实例为 dict 无 wt_path。取本轮实例与 _current_instance_base_url
    # 同优先级（spec 优先，回落哨兵键）。
    cache = pipeline.__dict__.get("_contract_static_servers", {})
    entry = cache.get(spec_name)
    if not isinstance(entry, dict):
        entry = cache.get(_SHARED_MAIN_STATIC_KEY)
    if isinstance(entry, dict) and entry.get("wt_path"):
        return ""  # worktree 自建：本轮产物即 prepare 构建，探针天然新鲜

    # code-review cd7359e31c0e：启用开关（缺省开启，Fenix Harness 自验证不受影响）
    # ——探针按被测项目根拼接 DASHBOARD_STATIC_ROOT（Fenix Harness 自身布局常量）
    # 判新鲜度，被测项目若恰好同布局（存在 core/dashboard/static/src 与
    # dist/index.html 的非 dashboard 项目），会在开跑前被误判滞后并触发
    # run_dist_build 重建。config 通道与本模块派发处 verify.static_scope /
    # verify.deps_mode 同范式：verify.dist_probe=false 显式关闭。
    if not strict_bool(
        pipeline._context.config_reader("verify.dist_probe", True), True
    ):
        return ""  # 显式关闭：同布局异项目不受 Fenix Harness 自验证防线约束

    project_root = Path(pipeline._context.project_root)
    src_root = project_root / DASHBOARD_STATIC_ROOT / "src"
    if not src_root.is_dir():
        return ""  # dashboard static src 不存在：非该形态，探针无对象
    dist_entry = project_root / DASHBOARD_STATIC_ROOT / "dist" / "index.html"
    if not dist_entry.exists():
        return ""  # served dist 从未构建：交既有 prepare 流程兜底

    # rglob 枚举与 stat 之间存在文件系统竞态（并发构建清理、编辑器临时文件
    # 消失、权限变化）：单文件 stat 失败跳过该文件；rglob 本身是惰性生成器，
    # 枚举期间子目录被并发删除/权限收紧触发的 os.scandir OSError 会在迭代
    # 处上抛——枚举迭代整体纳入容错，枚举失败亦直通。探针恒直通或判滞后，
    # 不向上抛 OSError、不制造新失败模式（code-review item 77b966f9c240）。
    src_mtimes: list = []
    try:
        for p in src_root.rglob("*"):
            if not p.is_file():
                continue
            try:
                src_mtimes.append(p.stat().st_mtime)
            except OSError:
                continue
    except OSError as exc:
        pipeline._context.logger.warning(
            "pm_engine",
            f"dist 新鲜度探针枚举 src 树失败 '{spec_name}'（{exc}）— "
            "按「src 树无可 stat 文件」直通处理",
        )
        return ""  # src 树枚举失败（竞态清空/权限抖动）：直通
    if not src_mtimes:
        return ""  # src 树无可 stat 文件（竞态清空）：直通
    src_latest = max(src_mtimes)
    # 未来时间戳钳制（code-review item 5af07fbde7a7）：src 树含 mtime 晚于
    # 当前时间的文件（时钟偏移/跨机拷贝保留时间戳/外部 touch）时，重建后的
    # dist mtime 恒小于该 src mtime，「判滞后」永不翻案——每轮验证重复触发
    # 一次全量构建（数十秒量级）且无任何自愈或告警指明是时间戳异常。src
    # 最新 mtime 超前当前时间 >60s 视为时间戳异常按直通处理并 WARNING 留痕，
    # 提示排障方向是文件时间戳而非产物陈旧。
    future_skew_s = src_latest - time.time()
    if future_skew_s > 60:
        pipeline._context.logger.warning(
            "pm_engine",
            f"dist 新鲜度探针检出未来时间戳 src 文件 '{spec_name}'"
            f"（src 最新 mtime 超前当前时间 {future_skew_s:.0f}s）— "
            "按直通处理，请核对被测项目文件时间戳/系统时钟",
        )
        return ""
    try:
        dist_mtime = dist_entry.stat().st_mtime
    except OSError:
        return ""  # mtime 不可读：不制造新失败模式，直通
    if dist_mtime >= src_latest:
        return ""  # dist 新鲜：零动作直通（无重建、无额外副作用）

    # ── 滞后：先自动重建再开跑（构建契约与 merge-back 同源）──
    pipeline._context.logger.warning(
        "pm_engine",
        f"dist 新鲜度探针判滞后 '{spec_name}'（src 最新 mtime {src_latest:.0f} "
        f"> dist/index.html mtime {dist_mtime:.0f}）— 自动重建 dist 后开跑",
    )
    error_detail: list = []
    if run_dist_build(
        project_root, DASHBOARD_STATIC_ROOT, pipeline._context.logger,
        error_detail=error_detail,
    ):
        pipeline._context.logger.info(
            "pm_engine",
            f"dist 自动重建成功 '{spec_name}' — served dist 已含最新 src，开跑场景",
        )
        return ""
    detail = (error_detail[-1] if error_detail else "").strip() or "构建失败（无尾部日志）"
    err = f"dist 新鲜度探针判滞后且自动重建失败，拒绝以陈旧 dist 静默开跑：{detail}"
    pipeline._context.logger.error("pm_engine", f"dist 重建失败 '{spec_name}': {err}")
    return err


def _dist_probe_block_report(pipeline, spec_name: str, scenarios, probe_err: str) -> dict:
    """探针重建失败的环境性失联报告（重建失败 MUST NOT 静默开跑）。

    合成全批 blocked-env 报告（每场景 ``env_probe_detail`` 携带构建失败
    尾部日志，与引擎 env 门探针失联轮同形态），交既有阶段 2.6
    ``_handle_env_blocked_inconclusive`` 处置——该轮按 blocked-env/inconclusive
    路径回 implemented 重验（重验轮探针先行，重建成功即真实复跑），穷尽后
    走既有 B7 升级通道呼叫 admin，供豁免握手与 admin 升级链消费。
    """
    from core.verdict_check import save_report

    blocked = [
        {
            "scenario_id": sid or f"scenario-{i + 1}",
            "status": "blocked-env",
            "env_blocked": True,
            "env_probe_detail": probe_err,
        }
        for i, sid in enumerate(_dist_probe_scenario_sid(sc) for sc in scenarios)
    ]
    report = {
        "spec": spec_name,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "summary": {
            "total": len(blocked),
            "passed": 0,
            "warnings": len(blocked),
            "failed": 0,
            "errors": 0,
            "blocked_env": len(blocked),
        },
        "scenarios": blocked,
        "dist_probe": {"stale": True, "error": probe_err},
    }
    try:
        save_report(pipeline._context.project_root, spec_name, report)
    except Exception as e:
        pipeline._context.logger.warning(
            "pm_engine",
            f"dist 探针阻断报告写盘失败 '{spec_name}'（不影响本轮处置）: "
            f"{type(e).__name__}: {e}",
        )
    return report


def _collect_scenario_entry_urls(pipeline, data) -> tuple:
    """收集场景实例入口 URL（web navigate / api http_request、sse_connect），
    并按本机 origin 分桶。

    code-review fbc1dbb2c634：自 _ensure_app_reachable 机械搬移的场景 URL
    收集段，收集逻辑零改动。code-review 53099fb34716：urls 原先仅按 http
    前缀过滤、未按被测实例 origin 过滤——场景集混入指向外部站点的导航/
    请求步骤时，外链不可达会被误判「应用不可达」，进入 commands.start 自
    愈启动与端口改写分支（契约路径 origin 改写统一到实例 origin，风险集
    中在无契约 legacy 形态）。故收集后按本机 origin 归并过滤：外链目标跳
    过可达性判定并留痕，仅本机目标参与探测与端口改写。

    Returns:
        (probe_urls, external_urls)：probe_urls 仅含本机 origin 的绝对 URL
        （参与可达性探测与端口改写）；external_urls 为外链 origin 目标
        （跳过判定，仅留痕）。
    """
    from urllib.parse import urlparse

    urls: list[str] = []
    for sc in (data if isinstance(data, list) else []):
        if not isinstance(sc, dict):
            continue
        for step in sc.get("steps", []) or []:
            if not isinstance(step, dict):
                continue
            action = step.get("action")
            if action == "navigate":
                # navigate 目标 URL 存于 value（见 scenarios.TestStep）：191 个场景
                # 全部用 value 携带链接，target/url 为空。旧代码读 url/target 导致
                # urls 恒空，_ensure_app_reachable 恒判可达，可达性门禁永不触发。
                u = str(step.get("value") or step.get("url") or step.get("target") or "")
            elif action in ("http_request", "sse_connect"):
                # api 场景打同一实例（BASE_URL 铁律扩展：URL origin 全量改写），
                # 入口 URL 同样参与可达性探测
                u = str(step.get("url") or "")
            else:
                continue
            # code-review 1b58822fd4c0：仅认 http/https 绝对 URL（与下方
            # urlparse hostname 归一口径对齐），"httpx" 等以 http 开头的
            # 非 URL 文本不再误入 urls→external_urls 触发误导性外链告警
            if u.startswith(("http://", "https://")) and u not in urls:
                urls.append(u)

    probe_urls: list[str] = []
    external_urls: list[str] = []
    for u in urls:
        # urlparse 对 IPv6 字面量去方括号归一（http://[::1]:x/ → ::1），
        # 与 _LOCAL_PROBE_HOSTS 同一口径
        try:
            hostname = (urlparse(u).hostname or "").lower()
        except ValueError:
            # code-review bc018033bd35：畸形 IPv6 字面量（如 http://[::1）令
            # urlparse 抛 ValueError，http 前缀过滤拦不住，无兜底会从可达性
            # 门禁外溢到阶段2 调用点，绕过「不可达→自愈/升级」通道。对齐
            # _probe_url 全异常兜底口径：不可解析 URL 无法断定本机 origin，
            # 按外链同款归入 external_urls 跳过判定（经下方外链 WARNING 留痕
            # 且原文可见；不落空集静默分支，serve 必要性判定照走）。
            external_urls.append(u)
            continue
        if hostname in _LOCAL_PROBE_HOSTS:
            probe_urls.append(u)
        else:
            external_urls.append(u)
    if external_urls:
        pipeline._context.logger.warning(
            "pm_engine",
            f"场景含 {len(external_urls)} 个非本机 origin URL"
            f"（{'、'.join(external_urls)}），跳过可达性判定"
            "（外链不可达不判应用不可达、不触发自愈/端口改写）",
        )
    return probe_urls, external_urls


def _probe_url(u: str, timeout: float = 2.0, http_error_ok: bool = False) -> bool:
    """单 URL 可达性探针（原 _ensure_app_reachable 内嵌 _probe，原样上提）。"""
    try:
        req = urllib.request.Request(
            u, method="GET", headers={"User-Agent": "fenix-verify-probe"}
        )
        with urllib.request.urlopen(req, timeout=timeout):
            return True
    except urllib.error.HTTPError:
        # 4xx/5xx 同样说明该端口已有 HTTP 服务在应答：根路径 404 的
        # API-only 应用不应被判不可达（连接拒绝/超时仍为阴性）
        return http_error_ok
    except Exception:
        return False


def _probe_urls_responding(urls) -> bool:
    """并发探测一组 URL 是否全部应答（code-review 008dd10afffc 单点收敛）。

    _ensure_app_reachable 首轮探活与 _legacy_selfheal_start 探活环原本各自
    内联 ThreadPoolExecutor(max_workers=16) + all(pool.map(...)) 同款骨架，
    收敛到本助手后 max_workers 与 http_error_ok 口径单点维护（对齐端口维度
    _probe_ports_responding 先例）。每个 URL 探测结果独立（_probe_url 无共享
    状态），并发仅缩短墙钟，判定语义与原串行 all(...) 一致：全部 URL 应答
    才算可达；空集 all() 恒真（两个调用点均先把空 urls 分流，不依赖此语义）。
    """
    from concurrent.futures import ThreadPoolExecutor

    # 口径同 _probe_ports_responding：入口归一为 list，不隐式依赖传入对象
    # 的可重复迭代性（pool.map 调用时即耗尽传入对象建 futures）。
    urls = list(urls)

    with ThreadPoolExecutor(max_workers=16) as pool:
        return all(pool.map(lambda u: _probe_url(u, http_error_ok=True), urls))


def _prepare_in_main_tree(pipeline, contract):
    """主树契约 prepare 共同序列（纯 cli 分支/契约主树分支单一出处）。

    code-review 3c10d632f410：「ensure_main_tree_deps 依赖供给 → run_prepare_
    steps 主树构建 → 失败收口」序列收敛到本助手，verify-prepare.lock 锁语义
    注释留单一出处。成功返回 None；失败返回 f"验证契约 prepare 失败: {err}"
    （调用方按 (False, False, note) 既有形态失败早退）。
    """
    # D9：经包命名空间延迟解析，使 patch(
    #   "core.pm_engine.verification.ensure_main_tree_deps") /
    #   "core.pm_engine.verification.run_prepare_steps" 生效
    import core.pm_engine.verification as _facade

    # code-review item fcd8e3fab913：deps_mode 解析纳入 try 收口——config_reader
    # 系 context 晚绑定转发，可抛 AttributeError 等非转换类异常（judge_gate
    # ._budget_conserve_state item 9ec1ee10ecc1 同因放宽先例），裸调会沿
    # _ensure_app_reachable（pipeline 阶段 2.5 调用方无 try）放大为整轮验证
    # 回滚；按本助手既有失败返回形态收口，调用方走可达性 fail-fast /
    # infra-retry 廉价重派通道。
    try:
        _facade.ensure_main_tree_deps(
            pipeline._context.project_root,
            sorted({(s.cwd or ".") for s in contract.prepare}),
            mode=resolve_deps_mode(
                contract, pipeline._context.config_reader("verify.deps_mode", "")
            ),
            logger=pipeline._context.logger,
        )
    except Exception as e:  # noqa: BLE001 — 非转换类异常按 prepare 失败收口
        return f"验证契约 prepare 失败: {e}"
    # 主树 prepare 并发护栏（evo-add-verify-dispatch-single-flight 2.2）：
    # 本路径 project_root=主检出，run_prepare_steps 内按主检出判定自动
    # 持 .fenix/verify-prepare.lock 主机锁串行——两路验证并发 clean/构建
    # 互擦产物（neutralize-pack 事故）由此拦截；worktree 路径（:152）
    # 天然 run 级隔离不加锁。
    err = _facade.run_prepare_steps(contract, pipeline._context.project_root)
    if err:
        return f"验证契约 prepare 失败: {err}"
    return None


def _ensure_app_reachable(pipeline, spec_name: str) -> tuple:
    """验证前确保应用可达：自动启动 commands.start、处理端口冲突。

    最终用户验证为必选项：场景执行前先保证应用可被浏览器访问；
    若不可达则自动启动服务（commands.start），端口冲突时换端口重试
    （改写场景 URL）。仅在「需用户参与（如收验证码/登录）」或
    「判定无法解决」时才返回不可达，由上层判定而非静默通过。

    Returns:
        (reachable, user_blocked, note)
        - reachable: 自愈后应用是否可达
        - user_blocked: 是否为需用户参与而无法自动验证（预留判定位）
        - note: 人类可读说明（供错误展示）
    """
    # D9：经包命名空间延迟解析，使 patch(
    #   "core.pm_engine.verification.load_verify_contract") /
    #   "core.pm_engine.verification.ensure_main_tree_deps" /
    #   "core.pm_engine.verification.run_prepare_steps" 生效
    import core.pm_engine.verification as _facade

    # code-review dcc9f87cb991：verify-progress 下场景路径改走净化单源
    # （report_gate.verify_progress_dir 经 safe_component，与写侧及
    # scenario_gate 读侧恒同源）——原手拼点 spec_name 原始内插，病理
    # spec 名（state_machine.add_spec 无字符集约束）时读侧落到未净化
    # 目录：exists() 判 False 后可达性门禁整体静默放行，契约 serve 不
    # 建立、场景端口/origin 改写作用于错误路径。延迟导入同
    # scenario_gate._run_scenario_static_check 先例（避免模块加载期
    # 环导入）；project_root 契约标 Path，全仓调用点同口径。
    from core.pm_engine.verification.report_gate import verify_progress_dir

    scenarios_path = verify_progress_dir(pipeline, spec_name) / "test_scenarios.json"
    if not scenarios_path.exists():
        return True, False, ""
    try:
        data = json.loads(scenarios_path.read_text(encoding="utf-8"))
    except Exception as e:
        # code-review 82db4da2af52：解析失败与下方根非数组同属「场景集损坏」
        # 形态，同级 WARNING 留痕（附异常类型摘要）后再按既有放行语义返回，
        # 不静默放行断排障线索。
        pipeline._context.logger.warning(
            "pm_engine",
            f"验证场景文件解析失败（场景集损坏），可达性门禁跳过: "
            f"{scenarios_path} ({type(e).__name__}: {e})",
        )
        return True, False, ""
    # code-review bbf71fc97695：根非数组＝场景集损坏——直接迭代会产出字符串
    # 键、全被 isinstance 过滤，kinds 恒空而提前判可达（serve/ready 门禁整段
    # 跳过）。正常链路里上层 load_scenarios 已先拒非数组并退回 plan，此处为
    # 纵深防御：留痕后按既有放行形态返回，不静默按空 kinds 放行。
    if not isinstance(data, list):
        pipeline._context.logger.warning(
            "pm_engine",
            f"验证场景文件根非数组（场景集损坏），可达性门禁跳过: {scenarios_path}",
        )
        return True, False, ""

    # ── fastlane 受理重验短路（evo-fix-fastlane-reverify-repair-visibility 1.1）──
    # 本轮受理上下文在册（受理段在 code-fix run 成功后写入：本轮存在已受理
    # 修复＝台账 status=fixed 事实随上下文携带）时，本函数既有契约 serving
    # 路径（_serve_static_in_worktree 等）基线恒为主树 HEAD，MUST NOT 对修
    # 复实例轮再跑——否则复用门按 head 失配清退修复实例并重建主树实例，
    # 执行根含修复的前置供给被同一轮自愈动作拆除（结构性回到本 SPEC 要修
    # 的盲区）。短路放行门两态：
    # - 修复实例在位（``_contract_static_servers`` 带 fastlane_repair 印记且
    #   server 存活——供给段已完成就绪探活）：短路放行；
    # - 纯 cli 场景集（无实例形态，快照基线 1.4 承接修复可见性）：短路放行，
    #   省去既有纯 cli 分支的主树 prepare（快照内 prepare 照跑）。
    # 其余形态（供给失败条目被拆 / worktree 失活）：不短路——落回既有契约
    # 路径重建主树实例，1.3 空转对账在失败面兜底对账。
    _rr_cache = getattr(pipeline, "__dict__", {}).get("_fastlane_repair_context", {})
    _rr_ctx = _rr_cache.get(spec_name) if isinstance(_rr_cache, dict) else None
    if (
        isinstance(_rr_ctx, dict)
        and _rr_ctx.get("wt_path")
        and Path(_rr_ctx["wt_path"]).is_dir()
    ):
        _rr_servers = pipeline.__dict__.get("_contract_static_servers", {})
        _rr_entry = (
            _rr_servers.get(spec_name) if isinstance(_rr_servers, dict) else None
        )
        _rr_srv = _rr_entry.get("server") if isinstance(_rr_entry, dict) else None
        _rr_live = (
            isinstance(_rr_entry, dict)
            and _rr_entry.get("fastlane_repair")
            and _rr_srv is not None
            and getattr(_rr_srv, "ok", True)
            and getattr(_rr_srv, "alive", True)
        )
        _rr_kinds = {
            str(sc.get("kind") or "web") for sc in data if isinstance(sc, dict)
        }
        _rr_pure_cli = bool(_rr_kinds) and _rr_kinds <= {"cli"}
        if _rr_live or _rr_pure_cli:
            pipeline._context.logger.info(
                "pm_engine",
                f"fastlane 受理重验 '{spec_name}'：修复分支实例已就位"
                f"（wt={_rr_ctx['wt_path']}，执行根含修复），可达性门禁短路放行",
            )
            return True, False, "fastlane 受理重验：修复分支实例已就位（执行根含修复）"

    # ── 契约形态按场景集反推（verify-runner-engine D4：serve/ready 必要性
    # 由场景集 kind 组成决定，零新增字段）──
    # 纯 cli 场景集：serve/ready 全省（不回退 commands.start——无人消费的
    # 实例不拉起）；契约 prepare 仍执行（构建/命令可用性是唯一环境门）。
    # 含 web/api 场景：serve（或 commands.start 兜底）必须有效，缺失时
    # 下方报明确错误打回 plan。
    # code-review item f0e832d5437d：缺省改 or 兜底（与 scenario_gate 同型
    # 同步）——键缺失/显式 null/空串一律缺省 web，不再生成 "None"/"" 幻影
    # kind 把纯 cli 场景集误路由进 web/api 可达性门与 commands.start 自愈分支。
    kinds = {str(sc.get("kind") or "web") for sc in data if isinstance(sc, dict)}
    if kinds and kinds <= {"cli"}:
        contract = _facade.load_verify_contract(
            pipeline._context.project_root, pipeline._context.logger
        )
        if contract is not None and contract.prepare:
            # 纯 cli 无实例形态：不建 serving worktree，prepare 在主树执行
            # （add-main-tree-deps-provision：主树 prepare 前按 prepare cwd
            # 集合预装依赖，防 add-ssh-foundation 事故 exit 127 复发；本 SPEC
            # 入口预检在其后的 spawn 点——顺序：供给 → prepare → 预检 → spawn。）
            note = _prepare_in_main_tree(pipeline, contract)
            if note:
                return False, False, note
        return True, False, "纯 cli 场景集，跳过 serve/ready（无实例形态）"
    if not kinds:
        # code-review 8eb65feb9eb6：根是数组但条目全非 dict（如字符串数组）
        # 与上方根非数组同属「场景集损坏」形态——isinstance 过滤后 kinds
        # 恒空落到本分支，原先无任何日志静默放行，排障时无法区分「损坏放
        # 行」与「正常放行」。仅非空数组判损坏（空数组 [] 是零场景形态，
        # 维持静默），同级 WARNING 留痕后按既有放行语义返回。
        if data:
            pipeline._context.logger.warning(
                "pm_engine",
                f"验证场景条目全非对象（场景集损坏），可达性门禁跳过: "
                f"{scenarios_path}",
            )
        return True, False, ""

    # 收集场景实例入口 URL（web navigate / api http_request、sse_connect），
    # 并按本机 origin 分桶（code-review 53099fb34716：外链 origin 跳过可达
    # 性判定并留痕，不参与探测与端口改写）
    urls, external_urls = _collect_scenario_entry_urls(pipeline, data)

    # ── 声明式验证契约（.fenix/verify.yaml，字段语义见 verify_contract.py）──
    # 场景必须打「被测实现 fresh 构建出的可运行形态」。契约存在时：prepare
    # 重建产物 → static 无条件新鲜服务 + 场景 origin 全量改写（下方「已可达
    # 即跳过」捷径对构建型应用＝陈旧产物陷阱，契约 static 模式禁用）→ ready
    # 探针放行。契约缺失时维持 commands.start 旧行为（存量项目零迁移）。
    contract = _facade.load_verify_contract(
        pipeline._context.project_root, pipeline._context.logger
    )
    if contract is not None:
        serve = contract.serve
        # code-review item fcd8e3fab913：static_scope 读取纳入 try 收口——
        # config_reader 晚绑定转发可抛 AttributeError 等非转换类异常
        # （judge_gate._budget_conserve_state item 9ec1ee10ecc1 同因放宽
        # 先例），裸调沿阶段 2.5 调用方（pipeline 无 try）放大为整轮验证
        # 回滚；按本函数既有 (False, False, note) 失败路径收口 → 可达性
        # fail-fast / infra-retry 廉价重派通道。
        try:
            scope = (
                str(
                    pipeline._context.config_reader("verify.static_scope", "main")
                    or "main"
                )
                .strip()
                .lower()
            )
        except Exception as e:  # noqa: BLE001 — 非转换类异常按可达性失败收口
            return False, False, f"验证作用域配置读取失败: {e}"
        wt_scope = scope == "worktree"
        # 主树 prepare 仅在实例落于主树时需要——worktree 作用域在
        # serving worktree 内构建（共享助手），主树构建纯属双倍等待
        # （add-main-tree-deps-provision 锚点：该案在此主树 prepare 前做
        # 依赖供给，本 SPEC 预检在其后 spawn 前——供给 → prepare → 预检
        # → spawn。）
        if contract.prepare and not wt_scope:
            # add-main-tree-deps-provision：主树 prepare 前按 prepare cwd
            # 集合预装依赖（本 SPEC 预检在其后 spawn 前——供给 → prepare
            # → 预检 → spawn）
            note = _prepare_in_main_tree(pipeline, contract)
            if note:
                return False, False, note
        if serve and serve.kind == "static":
            if wt_scope:
                return pipeline._serve_static_in_worktree(spec_name, contract, scenarios_path)
            return pipeline._serve_static_in_main(spec_name, contract, scenarios_path)
        if serve and serve.kind == "command" and serve.cmd:
            if wt_scope:
                return pipeline._serve_command_in_worktree(spec_name, contract, scenarios_path)
            # command + main：主树项目根为 cwd 的契约实例路径（D2），
            # 不再穿透 legacy（start_cmd_override/serve_port_hint 仅供
            # legacy 链消费，此处已无浆可流）。
            return pipeline._serve_command_in_main(spec_name, contract, scenarios_path)

    # code-review 9105bbfb5bc7：urls 为空时下方 all() 恒真（vacuous true），
    # 可达性门禁与 commands.start 自启会被整体跳过——场景集含 web/api（纯
    # cli 已在上方 return）但步骤无 http 绝对 URL 时显式留痕，不静默放行。
    # code-review 53099fb34716：空集分两态——一个 http 绝对 URL 都没有时
    # 维持既有 vacuous 放行与上方留痕；仅外链被跳过时不得经空集恒真放行
    # （外链不参与可达性判定，但 serve/commands.start 必要性判定仍须照走，
    # 落到下方自愈判定分支）。
    if not urls:
        if not external_urls:
            pipeline._context.logger.warning(
                "pm_engine",
                f"场景 kind 集={','.join(sorted(kinds))} 但未收集到 http 绝对 URL，"
                "可达性探测跳过（空集合 all() 恒真）：请检查场景 navigate/"
                "http_request 步骤是否携带绝对地址，或补 .fenix/verify.yaml serve 契约",
            )
            return True, False, ""
    # 1) 直接探测：已可达则无需自愈（4xx/5xx 同样视为服务在应答——urls 均
    #    经收集助手按本机 origin 过滤，语义与探活环/恢复路径统一，见
    #    _probe_url 注释；外链 origin 已被跳过，不再逐一探测）
    # code-review c73b80e3ad97：首轮探活并发化（对齐 _legacy_selfheal_start
    # 27a294e05a24 同款，按 URL 维度 map）——原串行逐 URL _probe_url（默认
    # timeout 2.0s）遇防火墙丢包/挂起端口时每 URL 独吃 2s，N 个 URL 单轮最坏
    # 2N 秒阻塞验证主流程；并发后墙钟收敛到单探针 timeout。每个 URL 探测
    # 结果独立（_probe_url 无共享状态），并发仅缩短墙钟，判定语义与原串行
    # all(...) 一致（全部 URL 应答才算可达）。
    else:
        # code-review 008dd10afffc：并发骨架收敛到 _probe_urls_responding
        # 单点（与 _legacy_selfheal_start 探活环共用同一份 max_workers/
        # http_error_ok 口径）
        if _probe_urls_responding(urls):
            return True, False, ""

    # 2) 自愈：无契约路径（契约 command 分支已在上方 return），
    # 直接回退 commands.start（旧行为）——整段拆为模块级助手
    # _legacy_selfheal_start（code-review fbc1dbb2c634，判定顺序与
    # 日志文案/端口改写逻辑零改动）
    return _legacy_selfheal_start(
        pipeline, spec_name, kinds, urls, scenarios_path, contract
    )


def _legacy_selfheal_start(
    pipeline, spec_name: str, kinds, urls, scenarios_path, contract
) -> tuple:
    """无契约 legacy 形态的 commands.start 自愈启动（spawn+探活+端口改写）。

    code-review fbc1dbb2c634：自 _ensure_app_reachable 机械搬移的自愈段
    （无 start_cmd → verify_contract_missing 信号派发；有 → {port} 注入/
    入口预检/spawn/探活/外来端口改写/邻近端口扫描改写），判定顺序、日志
    文案、端口改写逻辑零改动；kinds/urls/scenarios_path/contract 为原函数
    跨段复用的局部变量，改经参数传入（urls 已由 _collect_scenario_entry_urls
    按本机 origin 过滤，外链目标不参与探活与端口改写）。

    code-review c23edf798863：邻近扫描补 spawn 前 pre 快照剔除（对齐契约
    路径 6cea9255ff17 同款口径，517-524/700-707 先例）——fbc1dbb2c634 的
    零改动纪律在此点解除：无快照时窗口内既有响应服务（如紧邻的 dashboard
    端口）会被邻近扫描当作本轮新出现的监听命中、reg.register 锁定并经
    _rewrite_scenario_port 持久改写冻结场景 URL，跨轮延续污染。

    Returns:
        (reachable, user_blocked, note)，语义同 _ensure_app_reachable。
    """
    # code-review b1b17ca7e1b2：占位哨兵复用 scenario_static_check 命名常量，
    # 不再双写裸字面量（该模块仅依赖 .path_safety 无环，函数内局部 import
    # 同本文件 rewrite 场景 1844/1847 行先例；口径同 planner 侧
    # start_fallback_valid 预检）
    from core.verify_engine.scenario_static_check import START_FALLBACK_PLACEHOLDER

    start_cmd = str(pipeline._context.config_reader("commands.start", "") or "").strip()
    if not start_cmd or start_cmd in (START_FALLBACK_PLACEHOLDER,):
        kind_label = "、".join(sorted(kinds))
        # 契约缺失/损坏：产生 verify_contract_missing 信号派发 Administrator 起草
        # （设计 D1：确定性死局不等 4 次失败计数与升级冷却）
        note = (
            f"场景集含 {kind_label} 场景但无 serve 配置"
            f"（.fenix/verify.yaml serve 段或 config commands.start 兜底）"
            f"——已派发 Administrator 起草验证契约"
        )
        # 检测是否为契约解析失败（文件存在但 YAML 解析失败）
        # code-review 8471dd3626a0：Path() 归一与 _ensure_serving_worktree 同口径
        contract_path = Path(pipeline._context.project_root) / ".fenix" / "verify.yaml"
        parse_error = False
        if contract_path.is_file() and contract is None:
            # 文件存在但 load_verify_contract 返回 None = 解析失败
            parse_error = True
        # code-review 3f06a4894b5b：信号写入收敛到共用助手
        # pipeline._write_verify_contract_missing（契约相关 fail-fast 统一出口，
        # 失败由助手内部记 error），parse_error 等差异并入 evidence 字符串
        pipeline._write_verify_contract_missing(
            spec_name,
            note,
            (
                f"项目根={pipeline._context.project_root}; "
                f"场景kind集={','.join(sorted(kinds))}; "
                f"parse_error={'是' if parse_error else '否'}"
            ),
            recommended_action=(
                "Administrator 起草 .fenix/verify.yaml 验证契约："
                "检查项目构建命令、静态目录、服务启动方式；"
                "草稿写临时路径 → bin/fenix_verify_contract.py 自证 → "
                "全通才落位 → git 提交 → spec 复位 ready 触发重验证"
            ),
        )
        return False, False, note

    # 端口注入（与 worktree 路径同机制）：cmd 引用 {port} 时分配空闲
    # 端口替换并导出 FENIX_VERIFY_PORT——主树兜底自启同样不撞既有实例。
    # 无契约路径无 serve.port 提示，base_port 仅来自 {port} 注入或
    # cmd 内 --port|-p 数字（commands.start 形态）。
    base_port = None
    injected_port = None
    _port_holder = None
    # 入口存在性预检见原文（code-review 77e9753fae9c）：保留替换前的原 cmd，
    # {port} 替换只作用于 spawn 用的 start_cmd（与契约 spawn 路径同口径）
    orig_start_cmd = start_cmd
    if "{port}" in start_cmd:
        # 端口占位（code-review item eb7fb0c8d239）：find_free_port 探测即
        # 释放，预检到 Popen 之间存在 TOCTOU 窗口。hold_free_port 占住端口
        # 直到下方 Popen 前一刻才释放（任意 shell 命令无法经 fd 移交继承
        # 绑定，空窗收敛到 close→spawn 一瞬）。
        # code-review 36ef6311efcc：分配失败（_bind_retry 3 次 bind 仍
        # OSError）走 (False, False, err) 失败路径交调用方升级通道兜底；
        # _port_holder 已在上方置 None，早退分支的 close 守卫不受影响。
        try:
            _port_holder = hold_free_port()
        except OSError as e:
            return False, False, f"验证端口分配失败: {e}"
        injected_port = _port_holder.getsockname()[1]
        start_cmd = start_cmd.replace("{port}", str(injected_port))
        base_port = injected_port
    else:
        pm = re.search(r"(?:--port|-p)\s+(\d+)", start_cmd)
        if pm:
            base_port = int(pm.group(1))
    # code-review e50ef3822d93：入口告警按探测依据收敛——urls 非空才是
    # 「探测确认不可达」；urls 为空（仅外链场景集，本机 URL 已被
    # 53099fb34716 过滤）没有任何本机探测依据，不得宣称「不可达」
    if urls:
        pipeline._context.logger.warning(
            "pm_engine",
            f"验证目标应用不可达，自动启动服务: {start_cmd}",
        )
    else:
        pipeline._context.logger.warning(
            "pm_engine",
            f"场景集无本机入口 URL（仅外链），按兜底执行 commands.start: {start_cmd}",
        )

    # 入口存在性预检（design D1）：{port} 替换前的原 cmd 检查（与契约
    # spawn 路径同口径——{port} 不在路径段）；主树兜底自启同样在 spawn
    # 前校验入口存在性——serve.cmd 入口指向不存在文件时 fail-fast（场景
    # 执行数=0，确定性错误不等探活超时浪费 30s）；commands.start 等非脚本
    # 型运行时形态由解析器返回 None 放行（零误杀）。
    preflight_err = entry_preflight_error(orig_start_cmd, pipeline._context.project_root)
    if preflight_err:
        # code-review 717cebb27a1d：预检失败早退同样确定性释放占位 socket
        # （对齐正常路径 Popen 前显式 close；本路径仅 {port} 注入时持有）；
        # f94a245435cc：close 前移到信号落盘之前——写信号盘 IO 故障抛异常
        # 时占位 fd 不落 GC 兜底
        if _port_holder is not None:
            try:
                _port_holder.close()
            except OSError:
                pass
        pipeline._write_verify_contract_missing(
            spec_name,
            f"{preflight_err}（入口存在性预检失败，spawn 前 fail-fast）",
            (
                f"start_cmd 原文={orig_start_cmd!r}; cwd={pipeline._context.project_root}; "
                f"来源=config commands.start 兜底"
            ),
            recommended_action=(
                "Administrator 修正入口路径：按错误信息中「候选」提示修正 "
                ".fenix/verify.yaml serve.cmd（或 commands.start），确认构建"
                "产物已生成后重验"
            ),
        )
        # code-review c8a27355ed68：升级统一收敛到调用方单点（pipeline 可达性
        # fail-fast 短路处的 _escalate_env_blocked，infra_retry 车道决议）——
        # 本分支内层全价升级会与调用方同轮双升级（首轮即写 blocked+呼叫
        # admin，击穿 infra-retry 廉价重派车道），且同轮双计
        # _verify_infra_rounds（infra_classify 两分支共用唯一入账点，
        # 调用方 MUST NOT 二次调用）。与 _serve_command_in_worktree/_main
        # 预检分支「仅写 verify_contract_missing、升级交调用方」口径对齐。
        return False, False, preflight_err

    # code-review c23edf798863：邻近扫描 pre 快照（对齐契约路径 6cea9255ff17
    # 同款）——spawn 前对 base_port..base_port+50 做一次响应快照（构造已单源
    # 收敛到 _legacy_probe_window_snapshot，4xx/5xx 亦算应答）。缺快照时窗口内
    # 既有监听服务会被下方邻近扫描当作「本轮新出现的监听」命中，reg.register
    # 锁到无关服务且 _rewrite_scenario_port 把端口持久改写进冻结场景集，污染
    # 跨轮延续
    # code-review 6079c08c1dec：快照范围含 base_port 本身——下方外来端口改写
    # 分支据此剔除 spawn 前已在场的响应者（{port} 注入形态下 base_port 此刻
    # 仍被 hold_free_port 占住，探针连上无应答超时判阴性，注入路径不受影响）
    # code-review 02e2fb679352：快照计算移到入口预检通过之后——预检失败早退
    # 分支不消费快照，失败路径不再白付窗口探测开销（{port} 注入形态下
    # base_port 被 hold_free_port 占住、探针必超时约 2s）；仍在占位 socket
    # close 与 spawn 之前取值，成功路径值内容与移动前等价
    pre = _legacy_probe_window_snapshot(base_port)

    # 启动一次（后台、脱离会话、stdout/stderr 落盘 boot.log）；
    # 随后等待可达或扫描邻近端口。启动即死错误（Cannot find module 等）
    # 从 DEVNULL 吞掉改为落盘（design D3），探活失败时尾部附入告警。
    boot_log = pipeline._open_boot_log(spec_name)
    env = {**os.environ}
    if injected_port:
        env["FENIX_VERIFY_PORT"] = str(injected_port)
    else:
        # code-review 89bdb7bfa843：非注入路径显式摘除父进程可能残留的
        # FENIX_VERIFY_PORT（与契约路径 _serve_command_in_worktree/_main
        # 恒注入的语义对称）——否则守护进程自身环境残留该值时会漏传给
        # 未请求注入的被测应用
        env.pop("FENIX_VERIFY_PORT", None)
    if _port_holder is not None:
        # Popen 前一刻释放占位 socket（code-review item eb7fb0c8d239）：
        # 端口分配与子进程绑定之间的竞态窗口收敛到 close→spawn 一瞬
        try:
            _port_holder.close()
        except OSError:
            pass
    try:
        proc = pal.spawn_detached(
            start_cmd,
            shell=True,
            cwd=str(pipeline._context.project_root),
            stdout=boot_log,
            stderr=boot_log,
            new_session=True,
            env=env,
        )
    except Exception as e:
        boot_log.close()
        return False, False, f"启动验证目标应用失败: {e}"
    # verify-process-lifecycle D6：兜底 spawn 同登记纳入管理
    # （pid/spec/worktree 空、端口先按 hint；若服务实际监听在邻近端口，
    # 由下方端口上探分支按探测结果修正登记，code-review ce8aa74526a7）
    pipeline._register_serving_instance(spec_name, proc, hint_port=base_port)

    # code-review e50ef3822d93：urls 为空（仅外链场景集——本机 URL 被
    # 53099fb34716 过滤后零剩余才路由进本助手，见 _ensure_app_reachable
    # 空集两态分流）时下方探活环 all(...) 空集首轮恒真：sleep 1s 后即宣称
    # 「已自动启动应用服务」，本地可达性零确认，且会穿透进无意义的邻近
    # 端口改写分支。显式分流：跳过探活与端口改写，返回可判别的中性 note
    # （区分「已 spawn」与「已确认可达」）
    if not urls:
        boot_log.close()
        return True, False, "已执行 commands.start，场景集无本机入口 URL，跳过可达性确认"

    # code-review 27a294e05a24：探活环并发化（对齐 _probe_ports_responding
    # 15745b057144 同款，按 URL 维度 map）——原串行逐 URL _probe_url（默认
    # timeout 2.0s）连接拒绝虽即时失败，但被防火墙丢包/挂起的端口每 URL
    # 独吃 2s：N 个 URL 时单轮最坏 1+2N 秒、30 轮最坏远超名义 30s 占住验证
    # 主流程；并发后单轮最坏墙钟收敛到 1+单探针 timeout。每个 URL 探测结果
    # 独立（_probe_url 无共享状态），并发仅缩短墙钟，判定语义与原串行
    # all(...) 一致（全部 URL 应答才算可达）。
    # code-review 008dd10afffc：并发骨架收敛到 _probe_urls_responding 单点
    # （与 _ensure_app_reachable 首轮探活共用同一份 max_workers/
    # http_error_ok 口径；原「pool 提到环外只建一次」随之取消——线程按
    # 提交惰性创建，逐轮构造成本相对 1s 探测间隔可忽略）。
    for _ in range(LEGACY_START_PROBE_ATTEMPTS):
        time.sleep(LEGACY_START_PROBE_INTERVAL_SECONDS)
        if _probe_urls_responding(urls):
            boot_log.close()
            return True, False, "已自动启动应用服务"

    # 场景 URL 端口 ≠ commands.start 端口（场景声明端口与框架分配端口不一致，
    # 如 3000 vs 8787）：应用已在 base_port 可达时，错的是场景端口而非应用——
    # 改写场景端口为实际端口后重探。原逻辑只改写 base_port 的出现处
    # （base_port → 扫描到的邻近端口），对「场景写了别的端口」完全无能为力，
    # 导致应用明明已启动却被判不可达、spec 永久卡死在 testing
    # （fix-fix-improve-verify-adjudication）。
    # code-review 6079c08c1dec：base_port 响应者须为本轮 spawn 后新出现的
    # 监听才可信——spawn 前已在场（pre 快照命中）的响应者可能是无关 HTTP
    # 服务（本轮实例 bind 失败即死，裸探针不核验响应者归属），
    # 照旧改写会把场景端口经 _rewrite_scenario_port 持久锁到无关服务上
    # 且无回滚（a736820044fb）。剔除后跳过改写，落入下方既有最终失败分支
    # （与邻近扫描 c23edf798863 同款剔除口径）
    if (
        base_port
        and base_port not in pre
        and _probe_url(f"http://127.0.0.1:{base_port}/", http_error_ok=True)
    ):
        foreign_ports = {
            m.group(1)
            for u in urls
            for m in [re.search(r":(\d+)" + _PORT_BOUNDARY, u)]
            if m and int(m.group(1)) != base_port
        }
        if foreign_ports:
            urls_new = []
            for u in urls:
                v = u
                for p in foreign_ports:
                    v = re.sub(r":%s" % p + _PORT_BOUNDARY, f":{base_port}", v)
                urls_new.append(v)
            # 复核探针与同函数其余探活点语义统一：4xx/5xx 同样证明 HTTP
            # 服务在应答（API-only 应用根路径 404/405 不判不可达）
            # code-review a736820044fb：先复核后改写（对齐下方邻近扫描块
            # 「探针全部通过后才改写」纪律）——改写经 atomic_write_text
            # 持久落盘且无回滚，复核失败时残留的「外来端口→base_port」改写
            # 会让场景文件从此指向不被服务的端口、影响后续轮次。
            # code-review 097294e18f0d：复核探针并发化（经 _probe_urls_responding
            # 单点，http_error_ok=True 口径与 max_workers 单源，对齐首轮探活/
            # 探活环既有墙钟纪律；判定语义与串行 all(...) 一致）
            if _probe_urls_responding(urls_new):
                # code-review c0637b767434：改写成败向上反馈——持久化失败时
                # 内存探针虽通过，场景文件仍指向旧端口（下一轮复现同一
                # 「不可达→改写」循环），成功文案降级为可判别的警告性 note
                # （reachable 判定不变）
                persisted = [
                    pipeline._rewrite_scenario_port(scenarios_path, int(p), base_port)
                    for p in sorted(foreign_ports, key=int)
                ]
                boot_log.close()
                mismatch = (
                    f"场景声明端口 {sorted(foreign_ports, key=int)} "
                    f"与框架分配端口 {base_port} 不符"
                )
                if all(persisted):
                    return (True, False, f"{mismatch}，已改写场景端口并确认可达")
                return (
                    True,
                    False,
                    (
                        f"{mismatch}，内存探针通过但场景端口持久化失败"
                        "——场景文件仍指向旧端口，下一轮将复现同一改写循环"
                    ),
                )

    # 端口自动递增场景（如 --port 被占用时服务上探到邻近端口）：
    # 扫描 base_port 附近的端口，命中则改写场景 URL 并确认可达。
    # code-review 15745b057144：并发探测（复用 _probe_ports_responding，对齐
    # 契约路径）——原串行逐端口 _probe（timeout 2.0s）全部不响应时最坏
    # 50×2s≈100s 阻塞主流程；先并发取响应端口集合再升序复核，命中语义与
    # 串行版一致（首个复核通过的响应端口）。
    if base_port:
        # 探测口径与 _probe_url(http_error_ok=True) 一致：4xx/5xx 同样证明
        # HTTP 服务在应答（API-only 应用根路径 404 不判不响应）
        # c23edf798863：剔除 spawn 前 pre 快照——快照内已响应的既有服务不是
        # 本轮新出现的监听，不进改写候选（对齐契约路径 legacy_pre 同款剔除）
        ports = sorted(
            _probe_ports_responding(
                # code-review ec542abf1f9c：窗口上界 min(end, 65536) 收敛到
                # 合法端口域，越界端口不再依赖探针异常兜底判阴性
                range(base_port + 1, min(base_port + 51, 65536)),
                probe=lambda p: _probe_url(f"http://127.0.0.1:{p}/", http_error_ok=True),
            )
            - pre
        )
        # code-review a47149aff352：改写源端口集并入场景声明的异端口——上方
        # 外来端口改写分支被「base_port 本身可探活且不在 pre」门控（漂移场景
        # 下 base_port 已被冲突服务占住或在 pre 快照内，分支整体跳过），本
        # 分支原只改写 base_port 的出现处：场景 navigate 声明的 authority
        # 端口既非 base_port 也不在扫描窗口（如 3000 vs 8787）时，改写后
        # URL 的 authority 仍是死端口，_probe_urls_responding 对每个候选
        # 端口恒为假，循环耗尽后按「应用仍不可达」终局失败——应用实际可达
        # 却无法自愈。收集口径对齐上方外来端口分支（re.search +
        # _PORT_BOUNDARY 取 authority 端口），剔除 base_port（由下方
        # base_port→port 改写单独覆盖）与 pre 快照命中者（spawn 前已在场的
        # 响应者可能是无关服务，对齐 c23edf798863/6079c08c1dec 剔除纪律，
        # 不把场景端口锁到无关监听上）
        rewrite_ports = {base_port} | {
            int(m.group(1))
            for u in urls
            for m in [re.search(r":(\d+)" + _PORT_BOUNDARY, u)]
            if m and int(m.group(1)) != base_port and int(m.group(1)) not in pre
        }
        rewrite_sources = sorted(rewrite_ports)
        for port in ports:
            urls_new = []
            for u in urls:
                v = u
                for p in rewrite_sources:
                    v = re.sub(r":%d" % p + _PORT_BOUNDARY, f":{port}", v)
                urls_new.append(v)
            # code-review 097294e18f0d：复核探针并发化（同上，经
            # _probe_urls_responding 单点）——否则每个候选端口对全量 URL
            # 串行重探，最坏 |ports|×|urls|×2s 卡在可达性自愈尾部
            if _probe_urls_responding(urls_new):
                # code-review ce8aa74526a7：登记端口按探测结果修正——上方
                # 以 hint_port=base_port 登记，实际监听端口是 port；不修正
                # 的话 _current_instance_base_url（无契约形态）按登记端口
                # 拼 base_url 分发给 runner，请求打向已无服务监听的
                # base_port，与改写后的场景 URL 形成两套不一致的实例地址。
                # 先 remove 再 register（同 (pid,spec) 幂等跳过，直接
                # register 不会改端口）；spec 在飞期 sweep 不会收割，两次
                # 持锁间隙丢登记仅损失收割效率，不制造新失败。
                try:
                    reg = ServingRegistry(
                        pipeline._context.project_root, pipeline._context.logger
                    )
                    reg.remove(proc.pid, spec_name)
                    reg.register(proc.pid, port, spec_name, "")
                except Exception as e:
                    pipeline._context.logger.warning(
                        "pm_engine", f"serving 登记端口修正失败 '{spec_name}'（非阻塞）: {e}"
                    )
                # code-review c0637b767434：持久化失败时成功文案降级为可判别
                # 的警告性 note（reachable 判定不变）
                # 改写集已扩到场景声明的异端口，逐源端口持久化（某源端口在
                # 场景文件无出现处时 _rewrite_scenario_port 空改写亦判 True，
                # 不误报持久化失败；对齐上方外来端口分支的聚合口径）
                persisted = [
                    pipeline._rewrite_scenario_port(scenarios_path, p, port)
                    for p in rewrite_sources
                ]
                boot_log.close()
                note = f"已自动启动应用服务（端口冲突，改用 {port}）"
                if all(persisted):
                    return True, False, note
                return (
                    True,
                    False,
                    (
                        f"{note}——但场景端口持久化失败，"
                        f"场景文件仍指向 {rewrite_sources}，下一轮将复现同一改写循环"
                    ),
                )

    # 探活最终失败：boot.log 尾部（≤2KB）附入错误串，启动即死错误
    # （Cannot find module 等）对 admin 直接可读（design D3）
    boot_tail = pipeline._read_boot_log_tail(spec_name, boot_log)
    boot_log.close()
    return (
        False,
        False,
        (
            "应用仍不可达：已自动执行 commands.start 并扫描邻近端口，"
            "仍无法连接（可能需人工启动/换端口，或属需用户参与的验证场景）" + boot_tail
        ),
    )


def _open_boot_log(pipeline, spec_name: str):
    """打开 .fenix/verify-serving/<spec>-boot.log（覆盖写句柄，design D3）。

    兜底/命令型 spawn 的 stdout/stderr 落盘于此（替代 DEVNULL 吞掉），
    启动即死错误（Cannot find module 等）对 admin 可读。启动前 truncate
    控制单轮大小（验证实例生命周期短，分钟级，接受无界增长）。
    """
    log_dir = Path(pipeline._context.project_root) / ".fenix" / "verify-serving"
    # code-review 2c579adb670f：与 _ensure_serving_worktree 同一助手——
    # 非法 spec 名按既有 OSError 兜底口径回退写 os.devnull（保持可 close
    # 的文件对象语义），不把 open 引到 verify-serving 之外
    unsafe = _spec_name_path_error(spec_name)
    if unsafe:
        pipeline._context.logger.warning(
            "pm_engine", f"{unsafe}（boot.log 回退写 os.devnull）"
        )
        return open(os.devnull, "wb")
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        return open(log_dir / f"{spec_name}-boot.log", "wb")
    except OSError as e:
        # 打开 boot.log 失败时回退写 os.devnull，保持可 close 的文件对象语义
        # （subprocess.DEVNULL 是 int 哨兵值，调用方 boot_log.close() 会
        # AttributeError 炸穿降级路径）
        pipeline._context.logger.warning("pm_engine", f"boot.log 打开失败（回退写 os.devnull）: {e}")
        return open(os.devnull, "wb")


def _read_boot_log_tail(pipeline, spec_name: str, handle) -> str:
    """读 boot.log 尾部 ≤2KB 附入探活失败错误串（design D3）。

    尽力而为读取（best-effort 取证）：stdout=boot_log 形态下子进程经
    继承 fd 直写文件，输出不经父进程文件对象的用户态缓冲，flush 不
    改变子进程侧缓冲——子进程自身缓冲未刷时尾部可能缺最后几行。
    读失败/空文件返回空串（不因取证自身异常改动错误判定）。
    """
    try:
        handle.flush()
    except Exception:
        pass
    # code-review a11989a8edbf：与写侧 _open_boot_log 同款 spec 名路径分量
    # 守卫（2c579adb670f）——非法 spec 名会使 stat/open 引到 verify-serving
    # 之外，读侧按「读失败返回空串」既有口径静默返回。
    if _spec_name_path_error(spec_name) is not None:
        return ""
    try:
        log_path = (
            Path(pipeline._context.project_root)
            / ".fenix"
            / "verify-serving"
            / f"{spec_name}-boot.log"
        )
        # 只取尾部 ≤2KB：先 stat 定位再 seek 读取，不把整份 boot.log 读进
        # 内存（崩溃循环重启等失控子进程可把文件写到 GB 级）；尾部不足时
        # 从头读（seek 0）
        size = log_path.stat().st_size
        with log_path.open("rb") as f:
            f.seek(max(0, size - 2048))
            data = f.read(2048)
        if not data.strip():
            return ""
        tail = data.decode("utf-8", errors="replace").rstrip()
        return f"\n── boot.log 尾部（≤2KB）──\n{tail}"
    except Exception:
        return ""


def _rewrite_scenario_port(pipeline, scenarios_path: Path, old_port: int, new_port: int):
    """端口冲突换端口后，重写 test_scenarios.json 中**导航目标**的 URL 端口。

    2026-09-17 同类缺口修复（承 92228d33 的 origin 毒化事故）：旧实现与
    ``rewrite_scenarios_origin`` 同型——对 test_scenarios.json **整份文本**跑
    端口正则，会落进 CSS 属性选择器（``input[placeholder='http://127.0.0.1:55187']``）、
    注入数据（``seed.value``）、断言 ``expected`` 等字段，把「选择器字面量／
    测试数据」当「导航目标」改写。与 origin 路径共用
    ``_rewrite_scenario_target_values`` 骨架，只动作于 ``navigate`` /
    ``http_request`` / ``sse_connect`` 步骤的目标字段（见 verify_contract 的
    ``_ORIGIN_TARGET_FIELDS``）。

    与 origin 改写不同，端口替换 MUST NOT 要求 ``http(s)://`` 前缀：项目可能
    显式声明 ``http://localhost:3000`` 等地址，端口形态才是本函数的判定依据；
    正则自身以 ``:port`` + 边界锚定，裸域名与非 URL 文本不会被误改。

    Returns:
        bool：改写是否落盘——True 含「无待改写目标/非列表场景文件（无需
        落盘）」与原子写成功；JSON 解析/原子写异常为 False（WARNING 已记，
        异常不向上抛）。调用方据此把成功文案降级为可判别的警告性 note
        （code-review c0637b767434：改写未落盘时内存探针虽通过，场景文件
        仍指向旧端口，下一轮会复现同一「不可达→改写」循环）。
    """
    from core.verify_contract import rewrite_scenario_target_values
    # code-review 22e59d9a5ffb：原子写复用 scenario_gate 助手（失败时清理
    # 残留 .tmp 再上抛，与 fastlane 同一收敛点），不再手写 tmp+replace
    from core.pm_engine.verification.scenario_gate import atomic_write_text

    port_re = re.compile(r":%d" % old_port + _PORT_BOUNDARY)

    def _rewrite_value(value: str) -> tuple[str, int]:
        return port_re.subn(f":{new_port}", value)

    try:
        raw = json.loads(scenarios_path.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            return True
        rewritten, n = rewrite_scenario_target_values(
            raw, requires_http_scheme=False, rewrite_value=_rewrite_value
        )
        if not n:
            return True
        # 原子写（tmp+replace 收敛到 scenario_gate.atomic_write_text）：裸写
        # 中途 SIGKILL 会留下截断 JSON，下一轮加载误判 corrupt 触发人工裁决停摆；
        # 失败时助手清理残留 .tmp 再上抛，验证进度目录不再留孤儿 .tmp
        atomic_write_text(
            scenarios_path, json.dumps(rewritten, ensure_ascii=False, indent=2)
        )
        pipeline._context.logger.info("pm_engine", f"已重写验证场景端口 {old_port} → {new_port}")
        return True
    except Exception as e:
        pipeline._context.logger.warning("pm_engine", f"重写验证场景端口失败: {e}")
        return False


def _serving_port_for_spec(pipeline, spec_name: str):
    """本轮 serving 端口（从契约 base_url 解析）；无实例形态返回 None。"""
    base_url = pipeline._current_instance_base_url(spec_name)
    if not base_url:
        return None
    try:
        from urllib.parse import urlparse

        return urlparse(base_url).port
    except Exception:
        return None


def _current_verify_round(pipeline, spec_name: str) -> int:
    """推导本轮验证轮次：``_verify_fail_rounds + 1``（首轮=1）。"""
    # code-review bece95ed0c7a：对齐同包 _safe_read_entry 口径——冻结必经读点
    # 裸调 read_one 会在 STATE 瞬态 IO/解析异常时上抛被外层守卫放大为整轮
    # 验证回滚；读失败按空条目降级（轮次回退 1）并 WARNING 留痕。
    try:
        entry = pipeline._context.state_machine.read_one(spec_name) or {}
    except Exception as e:  # noqa: BLE001 — STATE 读失败按空条目降级，不炸穿冻结与验证主链
        pipeline._context.logger.warning(
            "pm_engine",
            f"serving 车道读 STATE 失败（按空条目降级，轮次回退 1）'{spec_name}' "
            f"(_current_verify_round 冻结轮次读取): {type(e).__name__}: {e}",
        )
        entry = {}
    try:
        fail_rounds = int(entry.get("_verify_fail_rounds", 0) or 0)
    except (TypeError, ValueError):
        fail_rounds = 0
    return fail_rounds + 1


def _port_responds(port: int) -> bool:
    # code-review ad34edd299b7：探测骨架单源收敛到 _probe_url（对齐
    # _probe_ports_responding/_legacy_probe_window_snapshot 复用先例）。
    # 口径不变：timeout=1.0、HTTPError 亦判阴性（http_error_ok=False），
    # 探针口径调整自此单点生效。
    return _probe_url(f"http://127.0.0.1:{port}/", timeout=1.0, http_error_ok=False)


def _probe_ports_responding(ports, probe=None) -> set:
    """并发探测一组端口，返回响应端口集合（fix-deferred-findings 性能修复）。

    legacy 邻近扫描（range(legacy_hint, legacy_hint+51)）原为串行 urlopen
    探测（每端口 timeout=1.0，最坏 2×51s 量级），改造为 ThreadPoolExecutor
    并发后总耗时收敛到单端口探测上限。每个端口探测结果独立（_port_responds
    无共享状态），并发仅缩短墙钟时间，返回集合与原串行探测逐元素一致。
    probe 可注入替代判定（code-review 15745b057144：兜底邻近扫描复用本函数
    并保持 _probe_url(http_error_ok=True) 的 4xx/5xx 亦算应答口径）。

    与 core/verify_contract.py 的同名辅助（validate_contract command 分支
    legacy_pre 存量快照用）为有意双实现（code-review 6397532d2e54）：后者
    已声明不跨模块 import 复用——本模块已模块级反向 import verify_contract，
    互引会成环。两侧同口径 ThreadPoolExecutor max_workers=16、每端口 HTTP
    探测 timeout=1.0；任一侧调整并发度/超时/探针应答口径时须同步另一侧，
    否则契约校验与生产 serving 的 legacy_pre 快照语义静默漂移。
    """
    from concurrent.futures import ThreadPoolExecutor

    # code-review 3efbae4631cf：入口归一为 list——pool.map 调用时即耗尽传入
    # 可迭代对象建 futures，zip 再迭代同一对象时，生成器/一次性迭代器会恒空、
    # 本函数静默返回空集；归一后不再隐式依赖可重复迭代性。
    ports = list(ports)

    if probe is None:
        probe = _port_responds

    with ThreadPoolExecutor(max_workers=16) as pool:
        return {p for p, ok in zip(ports, pool.map(probe, ports)) if ok}


def _legacy_probe_window_snapshot(base_port) -> set:
    """legacy 邻近扫描 pre 快照单源构造（契约两侧 + 兜底自启三处共用）。

    code-review 76ad7387b00e：窗口 base_port..base_port+50（上界 min(…,
    65536) 收敛到合法端口域，ec542abf1f9c）+ _probe_url(http_error_ok=True)
    探针口径（6cea9255ff17：4xx/5xx 同样证明 HTTP 监听在场，默认
    _port_responds 会把窗口内既有 4xx-only 服务判出快照，邻近扫描反将其当
    「本轮新出现的监听」命中）原在 _serve_command_in_worktree /
    _serve_command_in_main / _legacy_selfheal_start 三处逐字拷贝；上界修复
    当年须三处逐一落地即为漂移实证，收敛后任一口径调整单点生效，兜底自启
    与契约路径的邻近扫描行为不再分叉。仅收敛纯探测构造段，不触碰契约路径
    函数整体的 [fenix-ignore:d22cbb0313a4] 豁免（清退语义裁决仍属行为变更）。
    """
    return (
        _probe_ports_responding(
            range(base_port, min(base_port + 51, 65536)),
            probe=lambda p: _probe_url(f"http://127.0.0.1:{p}/", http_error_ok=True),
        )
        if base_port
        else set()
    )
