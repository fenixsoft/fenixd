"""serving_reclaim.py — .fenix/verify-serving/ 目录与 boot.log 的生命周期回收。

reclaim_verify_serving D1/D2/D3/D5：

对 `.fenix/verify-serving/` 下每个 `<spec>-<ts>` 目录判定是否「无主」，
保留判据（spec 存活/登记/活进程/宽限期/在飞）全部满足 fail-safe
（异常时返回「保留」），回收动作通过
`git worktree remove --force` + `git worktree prune` 完成，幂等且
不触碰 `servers.json` / `contract_selfcheck.json` 等状态文件。

触发点（design D4）：
- daemon 启动 reconcile（use_in_flight=False）
- 600s 周期 orphan_clean 节拍（use_in_flight=True）

由 fenixd._reclaim_verify_serving_tree 调度，不依赖 VerificationPipeline 实例。
"""

import logging
import os
import re
import shutil
import time
from collections.abc import Callable
from pathlib import Path

import subprocess

from core.serving_registry import ServingRegistry
from core.platform import api as pal

RECLAIM_GRACE_SECONDS = 600

_STATE_FILE_NAMES = frozenset({
    "servers.json",
    "servers.json.lock",
    "contract_selfcheck.json",
})


# ── 保留判据 helper ──────────────────────────────────────────────────────────


def parse_spec_from_worktree_name(name: str, project_root: Path | None = None):
    """从目录名解析 spec 名：{spec}-{时间戳后缀}。

    末段须至少 10 位数字——秒级纪元 10 位、纳秒纪元 19 位均合法。
    code-review 78057677e669：serving.py 以 time.time_ns() 生成 19 位后缀，
    原「恰好 10 位」全等解析对现行命名恒返回 None——目录回收把全部现行
    命名判「无法归属」fail-safe 保留（reclaimed 恒空），boot.log 侧
    is_spec_registered_in_servers / has_live_process_for_spec 两道防误删
    保护随之静默失效。无法解析返回 None。
    spec 名自身可含连字符与数字后缀（如 evo-merge-back-wip-overlap-gate-575976）。
    code-review item 9dd64b9e14c9：spec 名自身以 ≥10 位数字结尾（如
    sync-2026112801）时，贪婪 .+ 会把数字尾段当时间戳、截尾出假 spec 名，
    三个判据随之对错误名字符串判定。注入 project_root 时先做反向校验：
    目录全名直接命中现存 spec 条目（复用 is_spec_alive 的 spec/changes
    全等 + spec/archive 剥日期前缀全等口径）即按整名归属、不截尾；未命中
    落回原正则口径。is_spec_alive 的异常 fail-safe True 只把边界名推向
    「按整名归属」，下游判据对整名复判仍落保留方向（多留证据而非误删）；
    project_root 缺省 None 保持单参调用兼容（落原正则口径）。
    """
    if project_root is not None and is_spec_alive(name, project_root):
        return name
    match = re.fullmatch(r"(.+)-(\d{10,})", name)
    if match is None:
        return None
    spec = match.group(1)
    if not spec:
        return None
    return spec


def is_spec_alive(spec: str, project_root: Path) -> bool:
    """判据 1：spec 存活于 spec/changes/ 或 spec/archive/<日期>-<spec>。

    archive 目录名形如 YYYY-MM-DD-<spec>（归档写点统一为
    f"{date.today().isoformat()}-{spec_name}"），按「剥离日期前缀后整段
    == spec」全等匹配。无法判定时返回 True（fail-safe）。
    """
    try:
        changes_dir = project_root / "spec" / "changes"
        if (changes_dir / spec).is_dir():
            return True
        archive_dir = project_root / "spec" / "archive"
        if archive_dir.is_dir():
            for entry in archive_dir.iterdir():
                if not entry.is_dir():
                    continue
                # 日期前缀剥离后整段全等（code-review 3178096202d1：原
                # endswith("-"+spec) 在 spec 名互为后缀组件时误命中——归档
                # 2026-01-01-add-spec-hooks 以 "-hooks" 结尾使已死 spec "hooks"
                # 被误判存活，其无主 serving worktree 与 boot.log 每轮被本判据
                # 保留，回收永不发生）；非日期前缀形态不归属本判据，失败方向
                # 仍是保守保留
                m = re.fullmatch(r"\d{4}-\d{2}-\d{2}-(.+)", entry.name)
                if m is not None and m.group(1) == spec:
                    return True
        return False
    except Exception:
        return True


def is_registered_in_servers(wt_path: Path, project_root: Path) -> bool:
    """判据 2：目录绝对路径在 servers.json 登记的 worktree 字段中。

    两侧均 Path.resolve() 后全等匹配。worktree 为空串的登记项不参与匹配
    （serving_registry.register 未传 wt_path 时写空串）。
    无法判定时返回 True（fail-safe）。

    code-review item 776f6803d7fb：entries() 对锁获取 OSError 与登记文件
    读取/解析失败统一降级空表（登记制「读失败不制造新失败」纪律），读取
    失败会被伪装成「未登记」，本判据声明的 fail-safe 永远不触发——改走
    entries_strict()（可抛错孪生），失败原样上穿由下方 except 落 True。
    """
    try:
        resolved = wt_path.resolve()
        for entry in ServingRegistry(project_root, logger=None).entries_strict():
            registered_path = entry.get("worktree", "")
            if not registered_path:
                continue
            if Path(registered_path).resolve() == resolved:
                return True
        return False
    except Exception:
        return True


def has_live_process(wt_path: Path) -> bool:
    """判据 3：进程表存在 argv 或 cwd 指向该目录的存活进程。

    扫描 /proc/[pid]/cmdline 与 /proc/[pid]/cwd。
    无法判定时返回 True（fail-safe）。

    add-platform-abstraction 4.1：枚举经 pal.proc_pids（OSError → fail-safe
    True，同原 procfs 目录不可用口径）；逐 pid 的 cmdline/cwd 经
    pal.read_cmdline_raw / pal.readlink_cwd（None ＝ 原单进程读取失败口径，
    跳过该信号继续余项；空串 ＝ 僵尸态，pal.readlink_cwd 契约声明按
    「无法核实」处置——realpath("") 会锚到回收进程自身 cwd 构成身份误锚，
    同跳过口径）。argv/cwd 判据与 realpath 归一、os.sep 前缀口径逐字保留。
    code-review item dda0eb06b576：单 pid 处理异常按「无法判定」返回 True
    （fail-safe，对齐 is_spec_alive / is_registered_in_servers 同文件先例）。
    """
    try:
        target = str(wt_path.resolve())
        pids = pal.proc_pids()
    except Exception:
        return True
    for pid_name in pids:
        try:
            pid = int(pid_name)
            raw = pal.read_cmdline_raw(pid)
            if raw is not None:
                cmdline = raw.decode("utf-8", "replace")
                if any(
                    arg == target or arg.startswith(target + os.sep)
                    for arg in cmdline.split("\0")
                ):
                    return True
            # code-review item dda0eb06b576：判空收紧为「非 None 且非空串」
            # （if cwd_link）——pal.readlink_cwd 契约：僵尸态 readlink 成功但
            # 目标为空串时原样返回，realpath("") 会锚到回收进程自身 cwd 构成
            # 身份误锚，空串与 None 同按「无法核实」跳过该信号继续余项
            cwd_link = pal.readlink_cwd(pid)
            if cwd_link:
                cwd_real = os.path.realpath(cwd_link)
                if cwd_real == target or cwd_real.startswith(target + os.sep):
                    return True
        except Exception:
            # 单 pid 处理异常按「无法判定」保留（fail-safe，对齐同文件
            # is_spec_alive / is_registered_in_servers 先例）
            return True
    return False


def is_within_grace_period(wt_path: Path) -> bool:
    """判据 4：目录 mtime 在宽限期内（RECLAIM_GRACE_SECONDS = 600）。

    无法判定时返回 True（fail-safe）。
    """
    try:
        mtime = wt_path.stat().st_mtime
        return (time.time() - mtime) < RECLAIM_GRACE_SECONDS
    except Exception:
        return True


def _pid_alive(pid) -> bool:
    """/proc/<pid> 存在性直查（最小私有助手，供空 worktree 登记项的
    存活复核使用；本文件 has_live_process 是全 /proc argv/cwd 扫描，
    无法按登记 pid 定点探测）。

    异常（pid 非数值/探测出错）一律返回 True（fail-safe 保留方向）。
    pid 复用会让已亡实例被无关新进程「顶活」——本助手只作保留判据，
    失败方向是多保留一份证据日志而非误删，可接受。
    """
    # 4.1：存在性经 pal.proc_dir_mtime 单点（同 os.stat(2) 口径）。非数值
    # pid 仍按「异常 → True」fail-safe；非正 pid 走 False（原 Path.exists
    # 对 /proc/<非正> 恒 False，非异常路径），正数读不到 → False。
    try:
        pid_int = int(pid)
        return pid_int > 0 and pal.proc_dir_mtime(pid_int) is not None
    except Exception:
        return True


def is_spec_registered_in_servers(spec: str, project_root: Path) -> bool:
    """判据 2（spec 前缀匹配，boot.log 维度）：servers.json 存在 worktree
    目录名解析为该 spec 的登记项。

    boot.log 无对应目录可做路径全等匹配（is_registered_in_servers），
    退而按登记 worktree 名 {spec}-{时间戳后缀}（≥10 位数字，与
    parse_spec_from_worktree_name 同一契约）解析出 spec 后比对。
    worktree 为空串的登记项（主树 command 实例，_serve_command_in_main
    登记时不传 wt_path）按登记 spec 全等 + pid 存活复核命中保留
    （code-review 9430b0ca76a2：原样跳过使判据 2 对该形态恒不命中，
    spec 已归档且 boot.log 静默超宽限期时仍存活实例的证据日志会被
    unlink——fd 继续写已删 inode，证据不可再读）。
    无法判定时返回 True（fail-safe）。

    code-review item 776f6803d7fb：同 is_registered_in_servers，读取走
    entries_strict() 可抛错通道（entries() 的降级空表会把读取/解析失败
    伪装成「未登记」，fail-safe 形同虚设），失败上穿由下方 except 落 True。
    """
    try:
        for entry in ServingRegistry(project_root, logger=None).entries_strict():
            registered_path = entry.get("worktree", "")
            if not registered_path:
                # 空串 worktree 形态：spec 全等且登记 pid 仍存活 → 命中保留
                # （_pid_alive 异常/复用均落在保留方向，见其 docstring）
                if entry.get("spec") == spec and _pid_alive(entry.get("pid")):
                    return True
                continue
            if (
                parse_spec_from_worktree_name(
                    Path(registered_path).name, project_root
                )
                == spec
            ):
                return True
        return False
    except Exception:
        return True


def has_live_process_for_spec(spec: str, project_root: Path) -> bool:
    """判据 3（spec 前缀匹配，boot.log 维度）：存在 argv/cwd 指向该 spec
    serving worktree 的活进程（孤儿进程仍在写 boot.log 的场景）。

    serve_root 下目录名解析为该 spec 的目录逐个复用 has_live_process。
    无法判定时返回 True（fail-safe）。
    """
    try:
        serve_root = Path(project_root) / ".fenix" / "verify-serving"
        if not serve_root.is_dir():
            return False
        for entry in serve_root.iterdir():
            if not entry.is_dir():
                continue
            if (
                parse_spec_from_worktree_name(entry.name, project_root) == spec
                and has_live_process(entry)
            ):
                return True
        return False
    except Exception:
        return True


def _should_keep_scoped(
    spec_name: str | None,
    project_root: Path,
    grace_target: Path,
    keep_registered: Callable[[], bool],
    keep_live_process: Callable[[], bool],
    is_spec_in_flight=None,
) -> bool:
    """保留判据聚合（参数化变体）：判据顺序与 fail-safe 语义的单一来源。

    登记在册/活进程两判据的匹配维度由调用方注入（零参谓词，自带 fail-safe、
    无法判定时返回 True）：目录回收按路径全等（is_registered_in_servers /
    has_live_process），boot.log 回收按 spec 解析（is_spec_registered_in_servers
    / has_live_process_for_spec）。spec 存活/宽限期/在飞判据两维共用，避免判据
    链在目录与 boot.log 两处手工内联漂移。
    """
    # 判据 1：spec 存活
    if spec_name is not None and is_spec_alive(spec_name, project_root):
        return True
    # 判据 2：登记在册
    if keep_registered():
        return True
    # 判据 3：活进程
    if keep_live_process():
        return True
    # 判据 4：宽限期内
    if is_within_grace_period(grace_target):
        return True
    # 判据 5：spec 验证在飞（可选；无法判定时 fail-safe 保留）
    if is_spec_in_flight is not None and spec_name is not None:
        try:
            if is_spec_in_flight(spec_name):
                return True
        except Exception:
            return True
    return False


def _should_keep(
    spec_name: str | None,
    wt_path: Path,
    project_root: Path,
    is_spec_in_flight=None,
) -> bool:
    """保留判据聚合：满足任一即保留（is_spec_in_flight 命中亦保留）。

    目录维度（路径全等匹配），注入维度判定后委托 _should_keep_scoped。
    """
    return _should_keep_scoped(
        spec_name,
        project_root,
        wt_path,
        keep_registered=lambda: is_registered_in_servers(wt_path, project_root),
        keep_live_process=lambda: has_live_process(wt_path),
        is_spec_in_flight=is_spec_in_flight,
    )


# ── 回收执行 ─────────────────────────────────────────────────────────────────


def _remove_serving_worktree(project_root: Path, wt_path: Path, logger=None) -> None:
    """git worktree remove --force + git worktree prune（幂等）。

    logger: 可选 fenix 风格日志记录器（(component, message) 接口）。注入时
    两条收尾 prune 告警与其余回收日志走同一通道（同一轮回收的观测记录不拆
    sink）；缺省 None 回落 std logging（保持独立调用兼容）。

    git 非零返回（权限/文件被占用/路径非注册 worktree 等）时：先
    `git worktree prune` 清理失效登记再重试一次 remove——覆盖 git worktree
    add 中途失败遗留的普通目录、.git 文件损坏/缺失目录等非注册形态的残留；
    仍失败且调用方已过五连保留判据（确无主）时降级为对目录本体的受控删除
    （shutil.rmtree），避免残留永久滞留且每周期重复告警。全部手段均失败才抛
    RuntimeError（含 stderr 留痕），由调用方记 WARNING 且不计入 reclaimed，
    避免目录删除失败仍被记为回收成功。删除动作已成功时，收尾 prune 的失败
    仅记 WARNING 照常返回（只影响 git 登记簿清理，不影响回收结果）。
    """

    def _git_remove():
        return subprocess.run(
            [
                "git",
                "-C",
                str(project_root),
                "worktree",
                "remove",
                "--force",
                str(wt_path),
            ],
            capture_output=True,
            text=True,
            # code-review item dbe9a23549a6：固化解码口径（对齐
            # serving.py._remove_serving_worktree 同款写点）——text=True
            # 缺省按 locale strict 解码，git 输出（含怪异文件名的 worktree
            # 路径报错）混入非 UTF-8 字节时抛 UnicodeDecodeError（ValueError
            # 子类），不在下方 except (OSError, SubprocessError) 捕获清单内，
            # 击穿「异常面归一（调用方只见 RuntimeError）」契约（下方两次
            # prune 同口径）
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )

    try:
        remove = _git_remove()
        if remove.returncode != 0:
            subprocess.run(
                ["git", "-C", str(project_root), "worktree", "prune"],
                capture_output=True,
                text=True,
                # code-review item dbe9a23549a6：同 _git_remove 固化解码口径
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
            remove = _git_remove()
    except (OSError, subprocess.SubprocessError) as exc:
        # 异常面归一（code-review item d9eee63197c5）：git 缺失（OSError）与
        # remove/prune 超时（TimeoutExpired）同样按「全部手段均失败才抛
        # RuntimeError」的文档契约折算（附上下文），调用方只见 RuntimeError、
        # 不必细分 subprocess 异常族。
        raise RuntimeError(
            f"git worktree remove --force {wt_path} 基础设施失败: {exc}"
        ) from exc
    if remove.returncode != 0:
        try:
            shutil.rmtree(wt_path)
        except Exception as rmtree_err:
            raise RuntimeError(
                f"git worktree remove --force {wt_path} 失败 "
                f"(rc={remove.returncode}): "
                f"{(remove.stderr or remove.stdout).strip()}；"
                f"prune 后重试仍失败，降级 rmtree 也失败: {rmtree_err}"
            ) from rmtree_err
    # 目录本体已删除成功，收尾 prune 只影响 git 登记簿清理：失败（非零返回码
    # 或异常）降级为 WARNING 照常返回，保证调用方 reclaimed 记账与实际删除
    # 结果一致（code-review be503d93b86f）。
    try:
        prune = subprocess.run(
            ["git", "-C", str(project_root), "worktree", "prune"],
            capture_output=True,
            text=True,
            # code-review item dbe9a23549a6：同 _git_remove 固化解码口径
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
    except Exception as prune_err:
        msg_tpl = (
            "serving_reclaim: 目录 %s 已删除但收尾 git worktree prune 异常"
            "（仅影响登记簿清理，不影响回收结果）: %s"
        )
        msg_args = (wt_path, prune_err)
        if logger is not None:
            logger.warning("serving_reclaim", msg_tpl % msg_args)
        else:
            logging.getLogger("fenixd.serving_reclaim").warning(msg_tpl, *msg_args)
        return
    if prune.returncode != 0:
        msg_tpl = (
            "serving_reclaim: 目录 %s 已删除但收尾 git worktree prune 失败 "
            "(rc=%s)（仅影响登记簿清理，不影响回收结果）: %s"
        )
        msg_args = (
            wt_path,
            prune.returncode,
            (prune.stderr or prune.stdout).strip(),
        )
        if logger is not None:
            logger.warning("serving_reclaim", msg_tpl % msg_args)
        else:
            logging.getLogger("fenixd.serving_reclaim").warning(msg_tpl, *msg_args)


def _is_boot_log_target(name: str) -> bool:
    """判断文件名是否为可解析的 <spec>-boot.log（不含时间戳后缀）。"""
    if not name.endswith("-boot.log"):
        return False
    spec = name[: -len("-boot.log")]
    return bool(spec)


def _boot_log_spec(name: str) -> str:
    """从 <spec>-boot.log 剥离后缀得到 spec 名（boot.log 不含时间戳）。"""
    return name[: -len("-boot.log")]


def _is_state_file(name: str) -> bool:
    """判断文件名是否为必须保留的顶层状态文件。"""
    return name in _STATE_FILE_NAMES


# ── 公开入口 ─────────────────────────────────────────────────────────────────


def reclaim_verify_serving(
    project_root,
    logger=None,
    is_spec_in_flight=None,
    reclaim_enabled: bool = True,
) -> dict:
    """serving worktree 与 boot.log 无主回收。

    Args:
        project_root: 项目根目录。
        logger: 可选日志记录器（须有 .info/.warning 方法）。
        is_spec_in_flight: callable(spec_name) -> bool，判定 spec 是否在飞
            （验证活跃）。为 None 时所有 spec 视为非在飞。
        reclaim_enabled: verify.serving_reclaim.enabled 开关值。
            False 时早退（MUST NOT 调 git、MUST NOT 删除任何文件）。

    Returns:
        {"reclaimed": [...], "kept": [...], "boot_logs_reclaimed": [...],
         "reclaim_failed": [...]}

    kept 为「本轮未回收」观测集合（有意保留 + 回收失败，完备范围收敛
    为「目录 + boot.log 候选」全集，code-review item e490a90e14e4：顶层
    状态文件按保留约定直接跳过、不进任何观测集合）；reclaim_failed 是
    其中回收动作失败条目的机读子集视图，消费方按 kept - reclaim_failed
    即可区分有意保留与回收缺口。
    """
    if not reclaim_enabled:
        if logger:
            logger.info("serving_reclaim", "verify.serving_reclaim.enabled=false，跳过目录回收")
        return {"reclaimed": [], "kept": [], "boot_logs_reclaimed": [], "reclaim_failed": []}

    project_root = Path(project_root)
    serve_root = project_root / ".fenix" / "verify-serving"
    # code-review item 688e89051e99：入口 is_dir() 探测与两段 iterdir 守卫
    # （09e508392d05）同口径纳入 OSError 捕获——pathlib 的 is_dir 只吞
    # ENOENT/ENOTDIR 等存在性 errno，EACCES/EIO 等其余 OSError 会从本函数
    # 直接上抛、击穿本轮 fail-safe 全保留契约（调用方 catch-all 兜底后本轮
    # 无从记账）。异常时记 WARNING 并按「全部保留」早退返回。
    try:
        serve_root_is_dir = serve_root.is_dir()
    except OSError as e:
        if logger:
            logger.warning(
                "serving_reclaim",
                f"verify-serving 目录探测失败（fail-safe 全部保留，本轮零回收）: {e}",
            )
        return {"reclaimed": [], "kept": [], "boot_logs_reclaimed": [], "reclaim_failed": []}
    if not serve_root_is_dir:
        return {"reclaimed": [], "kept": [], "boot_logs_reclaimed": [], "reclaim_failed": []}

    reclaimed = []
    kept = []
    boot_logs_reclaimed = []
    reclaim_failed = []

    # ── 目录回收 ──
    # code-review item 09e508392d05：入口 is_dir() 与扫描之间存在并发删除
    # 窗口（仓库有外部周期清理先例），iterdir 抛 FileNotFoundError 会击穿
    # 本文件 fail-safe 契约（各判据 helper 异常一律落「保留」方向，见
    # is_spec_alive 等先例）；boot.log 段扫描距入口更可隔整个目录段回收
    # （单条目 git 超时 30s+），窗口为分钟级。两段扫描各自包 OSError，
    # 失败记 WARNING 并按「全部保留」早退返回，不中断本轮已记账结果。
    try:
        dir_entries = sorted(serve_root.iterdir())
    except OSError as e:
        if logger:
            logger.warning(
                "serving_reclaim",
                f"verify-serving 目录扫描失败（fail-safe 全部保留，本轮零回收）: {e}",
            )
        return {
            "reclaimed": reclaimed,
            "kept": kept,
            "boot_logs_reclaimed": boot_logs_reclaimed,
            "reclaim_failed": reclaim_failed,
        }
    for entry in dir_entries:
        # code-review item 77850f58b01a：逐条目 is_dir() 探测与 iterdir 守卫
        # 同口径纳入 OSError 捕获——pathlib 的 is_dir 只吞 ENOENT/ENOTDIR 等
        # 存在性 errno，单条目权限收紧（EACCES）/挂载抖动（EIO）会上抛中断
        # 整轮回收（调用方 catch-all 只记 error，余项零记账）。无法判定条目
        # 类型时按「无法判定归属」fail-safe 保留并继续余项，与
        # parse_spec_from_worktree_name 返回 None 的处置对齐。
        try:
            entry_is_dir = entry.is_dir()
        except OSError:
            kept.append(entry.name)
            continue
        if not entry_is_dir:
            continue
        spec_name = parse_spec_from_worktree_name(entry.name, project_root)
        if spec_name is None:
            # 目录名不符合 {spec}-{时间戳后缀} 约定：无法判定归属，fail-safe 保留
            kept.append(entry.name)
            continue
        if _should_keep(spec_name, entry, project_root, is_spec_in_flight):
            kept.append(entry.name)
            continue
        # 无主 → 回收
        try:
            _remove_serving_worktree(project_root, entry, logger)
            reclaimed.append(entry.name)
            if logger:
                logger.info(
                    "serving_reclaim",
                    f"回收无主 serving worktree: {entry.name}",
                )
        except Exception as e:
            # code-review item 42deb4eb7182：回收失败目录计入 kept 留痕
            # （与无法判定归属 fail-safe 保留同口径，同属「本轮未回收」观测
            # 集合），保证返回值对 serve_root 目录全集完备，消费方按返回值
            # 对账时不必翻日志才发现回收缺口
            kept.append(entry.name)
            # code-review item be1892305a73：失败条目同步落入 reclaim_failed
            # 机读视图，消费方按 kept - reclaim_failed 区分有意保留与回收失败
            reclaim_failed.append(entry.name)
            if logger:
                logger.warning(
                    "serving_reclaim",
                    f"回收 serving worktree 失败（继续）: {entry.name}: {e}",
                )

    # ── boot.log 回收 ──
    try:
        file_entries = sorted(serve_root.iterdir())
    except OSError as e:
        # code-review item 09e508392d05：目录段收尾后目录被并发删除时同按
        # fail-safe 早退——目录段已完成的回收/保留记账照常返回，余项不可
        # 枚举即全按保留处置（本轮零删除方向），下轮 600s 周期重试。
        if logger:
            logger.warning(
                "serving_reclaim",
                f"boot.log 扫描失败（fail-safe 保留余项，目录段结果照常返回）: {e}",
            )
        return {
            "reclaimed": reclaimed,
            "kept": kept,
            "boot_logs_reclaimed": boot_logs_reclaimed,
            "reclaim_failed": reclaim_failed,
        }
    for file_entry in file_entries:
        # code-review item 77850f58b01a：与目录维度同口径，逐条目 is_file()
        # 探测纳入 OSError 捕获；无法判定条目类型按 fail-safe 保留方向记账
        # 并继续余项（若实为目录，目录段已按其全集记账，多记一次 kept 属
        # 保守方向的观测冗余，不产生删除风险）。
        try:
            entry_is_file = file_entry.is_file()
        except OSError:
            kept.append(file_entry.name)
            continue
        if not entry_is_file:
            continue
        name = file_entry.name
        # 顶层状态文件一律保留（不进任何观测集合：kept 完备范围为
        # 「目录 + boot.log 候选」，与 docstring 口径一致）
        if _is_state_file(name):
            continue
        # 无法解析为 <spec>-boot.log → 保留（杂散文件计入 kept 留痕观测）
        if not _is_boot_log_target(name):
            kept.append(name)
            continue
        log_spec = _boot_log_spec(name)
        # 与目录回收同一保留口径（判据链复用 _should_keep_scoped，fail-safe）：
        # spec 存活/登记在册/活进程/宽限期内/在飞任一命中即保留，防 spec 已消失
        # 但实例仍存活或登记在册时误删正在写入的证据日志。匹配维度为 spec 解析
        # （is_spec_registered_in_servers / has_live_process_for_spec），以零参
        # 谓词注入。
        if _should_keep_scoped(
            log_spec,
            project_root,
            file_entry,
            keep_registered=lambda: is_spec_registered_in_servers(log_spec, project_root),
            keep_live_process=lambda: has_live_process_for_spec(log_spec, project_root),
            is_spec_in_flight=is_spec_in_flight,
        ):
            # 判据命中保留：同样计入 kept 留痕（与目录维度口径对齐）
            kept.append(name)
            continue
        # 无主 → 删除
        try:
            file_entry.unlink()
            boot_logs_reclaimed.append(name)
            if logger:
                logger.info("serving_reclaim", f"回收无主 boot.log: {name}")
        except Exception as e:
            # code-review item f1092ccd9c85：回收失败文件计入 kept 留痕
            # （与目录维度回收失败留痕同口径，同属「本轮未回收」观测集合），
            # 保证返回值对 boot.log 全集完备，消费方按返回值对账时不必翻日志。
            kept.append(name)
            # code-review item be1892305a73：同目录维度，同步落入 reclaim_failed
            reclaim_failed.append(name)
            if logger:
                logger.warning(
                    "serving_reclaim",
                    f"回收 boot.log 失败（继续）: {name}: {e}",
                )

    # ── 观测性日志 ──
    if logger:
        logger.info(
            "serving_reclaim",
            f"serving 回收完成：reclaimed={len(reclaimed)}，"
            f"kept={len(kept)}，boot_logs_reclaimed={len(boot_logs_reclaimed)}",
        )

    return {
        "reclaimed": reclaimed,
        "kept": kept,
        "boot_logs_reclaimed": boot_logs_reclaimed,
        "reclaim_failed": reclaim_failed,
    }
