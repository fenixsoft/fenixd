"""self_update_apply.py — 框架与 dsh-plugins 更新应用编排（分离进程）。

add-auto-update SPEC 应用侧（design D4 核心决策）：更新应用 MUST NOT 由
daemon 或 dashboard 进程内执行——三段式「停 daemon」会杀死编排者自身。
触发方（dashboard API / CLI ``bin/fenix_update.py apply``）经 ``spawn_apply``
拉起一个**平台化分离的短命编排进程**（POSIX setsid / Windows DETACHED_
PROCESS 均由 PAL ``pal.spawn_detached`` 单点承载），编排进程独立完成
下载→校验→staging→停服务→换装→起服务→状态落盘，进度/结果全程写
``~/.fenix/update/status.json``，UI 轮询读。

换装语义（design D5）：停**全部服务化进程**（N 个项目 daemon unit 经 PAL
D 组 start/stop/is_running 项目根单源 + dashboard unit）→ 旧根 rename 为
``<原名>.old-<ts>`` → staging 就位为框架根（**路径不变**——既有项目骨架
链接全部继续有效）→ 按 stop 逆序起。任一步失败回滚；成功后仅保留一代
回滚副本。在飞 run 预检不过 → 拒绝换装。

插件更新（design D6）与框架更新相互独立：单边失败不阻断另一边。

平台纪律：零直接平台分支（``pal.IS_WINDOWS``/PAL D 组承载）；目录 rename
目标恒不存在（Windows 替换写纪律的合法形态）；原子写收口 fs_utils。
"""

import argparse
import hashlib
import json
import logging
import os
import re
import socket
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from core.fs_utils import atomic_write_text
from core.platform import api as pal
from core import self_update  # noqa: F401 — _build_opener 经模块属性调用（monkeypatch 缝）
from core.self_update import (
    APPLY_LOCK_PATH,
    APPLY_LOCK_STALE_S,
    APPLY_PHASE_FAILED,
    APPLY_PHASE_QUEUED,
    APPLY_PHASE_RUNNING,
    APPLY_PHASE_SUCCESS,
    AUDITS_PATH,
    FORM_ARTIFACT,
    FORM_SOURCE,
    PLUGINS_REPO,
    QUERY_TIMEOUT_S,
    STATUS_PATH,
    UPDATE_DIR,
    UpdateConfig,
    UpdateLock,
    append_audit,
    detect_plugins_state,
    download_channel_urls,
    fetch_latest_release,
    latest_activity_ts,
    load_update_config,
    mark_apply_phase,
    read_framework_version,
    read_status,
)

logger = logging.getLogger("fenixd.self_update_apply")

# 三段式停服务后的排水等待上界（秒）：supervisor 排水典型秒级，120s 覆盖
# 既有 stop 双轨的 ≤30s 轮询预算裕量；超时未停记入结果仍继续（rename 若因
# 占用失败自然走回滚路径——Windows 占用失败是确定性失败，不是静默损坏）。
STOP_DRAIN_TIMEOUT_S = 120.0
STOP_POLL_INTERVAL_S = 2.0

# 单次下载尝试的墙钟硬上限（秒）：urlopen 的 300s 是 socket 空闲超时——
# 不断流只慢速滴流的传输永不触发（2026-11-28 客户端实证的挂死形态）。
# 600s 内 13.5MB 制品需平均 ≥22KB/s，低于该速率判死传输切进重试机制。
DOWNLOAD_WALL_DEADLINE_S = 600.0

# 在飞 run 判定的空闲上界（秒）：runs/*.jsonl 非归档且 mtime 在 6h 内判在飞。
# daemon 每 300s 把终态 run 移入 archive/（runs retention），6h 无写入的
# 非归档 run 记录只能是崩溃残留（误锁更新的死锁防线）；活跃 run 持续写
# 事件流，6h 静默的「活跃」run 不存在。
RUN_INFLIGHT_MAX_IDLE_S = 6 * 3600

# dsh CLI 单次调用超时（秒）：plugin remove/add 是本地 profile 文件操作，
# 120s 覆盖 pnpm workspace 依赖树改写。
DSH_CLI_TIMEOUT_S = 120.0

# 制品完整性断言清单（逐字对齐 scripts/package.sh 既有清单——运行期硬读面，
# 缺一即半残制品，2.2 任务口径「缺一即失败进回滚」）
INTEGRITY_REQUIRED = (
    "fenix-init",
    "fenixd.py",
    "install.sh",
    "install.ps1",
    "README.md",
    "VERSION",
    ".fenix/config.template.yaml",
    ".fenix/config.user.template.yaml",
    "bin/fenixd_supervisor.py",
    "bin/dsh_acceptance.py",
    "bin/fenix_dashboard.py",
    "bin/fenix_spec.py",
    "agents/implementer.md",
    "agents/verifier.md",
    "templates/gitignore-fenix.txt",
    "templates/STATE.md",
    "templates/PROJECT_LOG.md",
    "skills/fenix-new/SKILL.md",
    "core/dashboard/static/dist/index.html",
    "dsh-bundle/dist/index.js",
    "dsh-bundle/dist/session-tidy-helper.mjs",
    "schemas/spec-driven/schema.yaml",
    "schemas/spec-driven/templates/tasks.md",
    "vendor/floorplan/SKILL.md",
    "vendor/floorplan/scripts/scan.mjs",
    "vendor/floorplan/scripts/build.mjs",
    "vendor/floorplan/scripts/lib/common.mjs",
)

class ApplyError(Exception):
    """编排失败（阶段名随异常携带，供状态落盘定位失败阶段）。"""

    def __init__(self, stage: str, message: str):
        super().__init__(message)
        self.stage = stage


# ── 2.1 分离编排进程入口 ───────────────────────────────────────────────


def spawn_apply(
    *,
    framework_root=None,
    source: str = "dashboard",
    status_path=None,
    apply_lock_path=None,
) -> dict:
    """触发方入口：占锁 → 状态记 queued → 拉起分离编排进程 → 立即返回受理。

    Returns: ``{"ok": True, "pid": <编排进程 pid>}``（Windows 断树形态经
    毫秒即退的中间 launcher 拉起，真编排 pid 不经此通道透出——恒 None）或
    ``{"ok": False, "conflict": True, "error": <可读原因>}``（apply.lock
    被占 / 编排已在进行中——调用方映射 409）。

    互斥时序（design D5 风险面「多项目 daemon 并发触发竞态」）：触发方持
    apply.lock 完成「queued 状态写入」后再释放——queued 落盘先于响应返回，
    并发第二触发者在锁竞争或 phase 判读上必然落 409；编排进程启动后自取
    该锁（陈锁清扫兜底触发方崩溃残留）。
    """
    root = Path(framework_root) if framework_root else _default_framework_root()
    spath = Path(status_path) if status_path else STATUS_PATH
    lpath = Path(apply_lock_path) if apply_lock_path else APPLY_LOCK_PATH
    lock = UpdateLock(lpath, APPLY_LOCK_STALE_S)
    if not lock.acquire():
        return {"ok": False, "conflict": True,
                "error": "已有更新编排进行中（apply.lock 被占）"}
    try:
        st = read_status(spath) or {}
        apply_seg = st.get("apply") or {}
        phase = apply_seg.get("phase")
        if phase in (APPLY_PHASE_QUEUED, APPLY_PHASE_RUNNING):
            # 孤儿豁免（queued/running 双形态，宽限口径 APPLY_LOCK_STALE_S
            # 同源——锁面与状态面同一时刻窗一起解楔）：
            # - queued：编排进程可能在 mark RUNNING 前即死（解释器缺失/导入
            #   失败），phase 永久停留 queued；
            # - running：编排进程可能在收尾 mark 前被硬杀（Windows ≤v0.2.2
            #   编排随 dashboard 停服联动 KILL_ON_JOB_CLOSE＝2026-11-28 客户端
            #   实证：新版已落盘而 status 永久停留 running，无豁免会永久
            #   拒绝重触发、更新通道楔死）。
            orphaned = (
                (phase == APPLY_PHASE_QUEUED and _queued_orphaned(apply_seg))
                or (phase == APPLY_PHASE_RUNNING
                    and apply_running_orphaned(apply_seg))
            )
            if not orphaned:
                return {"ok": False, "conflict": True,
                        "error": f"更新编排已在进行中（phase={phase}）"}
        mark_apply_phase(
            APPLY_PHASE_QUEUED,
            {"trigger": source, "queued_at": _utcnow_iso()},
            status_path=spath,
        )
    finally:
        lock.release()
    cmd = [sys.executable, "-m", "core.self_update_apply",
           "--framework-root", str(root), "--source", source]
    try:
        # cwd=str(root.parent)：编排进程绝不能以框架根为 CWD——Windows 禁止
        # 重命名任何存活进程的 CWD 所在目录，编排自身留在旧根里会让 swap 的
        # 旧根 rename 必败（2026-11-28 dockur/windows 容器实证：stop 成功后
        # swap 150ms 内 failed，编排退出后手动 rename 即成功；Linux 无此限制
        # 故从未暴露）。
        # `-m core.self_update_apply` 靠 CWD 找 core 包——cwd 离开框架根后
        # 必须用 PYTHONPATH 显式补包路径（v0.2.7 初版修复漏掉这半边，编排
        # 进程启动即 ImportError，实测于同容器：pid 秒死、phase 恒 queued）。
        # keep_job_after_parent=True：Windows 触发方（CLI 受理即退 / dashboard
        # 重启）句柄表销毁不再联动 KILL_ON_JOB_CLOSE 秒杀编排进程——job 句柄
        # 随编排进程自持（2026-11-28 客户端实证阻断级 bug 修复；linux 侧该
        # 形参按签名对齐忽略，setsid 子进程本就独立于触发方）。
        env = dict(os.environ)
        existing_pp = env.get("PYTHONPATH")
        env["PYTHONPATH"] = str(root) + (
            os.pathsep + existing_pp if existing_pp else "")
        # Windows 断树层（v0.2.13）：dashboard 以 NSSM 服务承载时，编排进程
        # 是 dashboard 的子进程；编排跑完 stop 段就要 stop dashboard 自身——
        # NSSM 的树杀按 PID 树遍历把编排连带杀死（AppKillProcessTree=0 实测
        # 未防住，dockur/windows 容器两轮复现：staging ok 后编排秒死、无
        # stop 记录、status 永久停留 running）。解法=中间进程断树：先 spawn
        # 一个立即退出的中间 python，由它以 DETACHED_PROCESS|NEW_PROCESS_GROUP
        # 直起真编排——编排 PPID 指向已死 PID，服务管理器树杀遍历不到；编排
        # 不进任何 job，KILL_ON_JOB_CLOSE 通道同样不可达。CLI/脚本触发无此
        # 风险，统一断树无副作用（中间进程毫秒级即退）。cwd/env 经
        # FENIX_APPLY_CWD/PYTHONPATH 传递（-c 模式 sys.argv[1:] 即编排 cmd）。
        # 返回契约是「编排进程 pid」：Windows 断树形态下 proc 是毫秒即退的
        # 中间 launcher，其 pid 立即失效（按 pid 排障查进程必扑空）——置 None
        # 不透出误导值；真·编排 pid 由编排进程启动后自写 status 承载。
        orchestrator_pid = None
        if pal.IS_WINDOWS:
            # CREATE_BREAKAWAY_FROM_JOB (0x01000000)：编排必须脱离中间进程
            # 的 job——spawn_detached 建的 job 带 KILL_ON_JOB_CLOSE，编排经
            # Popen 继承进该 job 后，中间进程毫秒级退出关闭最后一个 job
            # 句柄会连带终止编排（v0.2.13 断树层引入的新死亡通道，容器实证：
            # staging ok 后编排无声消失、无 traceback、NSSM 树杀事件里只有
            # dashboard 主进程自己）。job 侧已放行
            # JOB_OBJECT_LIMIT_BREAKAWAY_OK（core/platform/win32.py）。
            launcher_code = (
                "import os, subprocess, sys; "
                "cwd = os.environ.pop('FENIX_APPLY_CWD', None); "
                "subprocess.Popen(sys.argv[1:], cwd=cwd, env=os.environ, "
                "creationflags=0x00000008 | 0x00000200 | 0x08000000 "
                "| 0x01000000, "
                "close_fds=True); os._exit(0)")
            env["FENIX_APPLY_CWD"] = str(root.parent)
            launcher_cmd = [sys.executable, "-c", launcher_code, *cmd]
            proc = pal.spawn_detached(launcher_cmd, cwd=str(root.parent),
                                      env=env)
        else:
            proc = pal.spawn_detached(cmd, cwd=str(root.parent), env=env,
                                      keep_job_after_parent=True)
            orchestrator_pid = getattr(proc, "pid", None)
    except Exception as e:  # noqa: BLE001 — spawn 失败回滚 queued 占位
        mark_apply_phase(
            APPLY_PHASE_FAILED,
            {"trigger": source, "error": f"编排进程拉起失败: {e}"},
            status_path=spath,
        )
        return {"ok": False, "conflict": False, "error": f"编排进程拉起失败: {e}"}
    return {"ok": True, "pid": orchestrator_pid}


def _default_framework_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _utcnow_iso() -> str:
    from core.timelib import now_utc, to_storage

    return to_storage(now_utc())


def _queued_orphaned(apply_seg: dict) -> bool:
    """queued 形态孤儿判定：queued_at 超龄（APPLY_LOCK_STALE_S 同源宽限）。

    编排进程可能在 mark RUNNING 前即死（解释器缺失/导入失败），phase 永久
    停留 queued 楔死更新通道；宽限口径与 UpdateLock 陈锁清扫一致——锁面与
    状态面在同一时刻窗内一起解楔。queued_at 缺失/不可解析维持「不孤儿」
    （宁拒不误清）。
    """
    from core.timelib import now_utc, parse_ts

    ts = parse_ts(apply_seg.get("queued_at") or "")
    if ts is None:
        return False
    return (now_utc() - ts).total_seconds() > APPLY_LOCK_STALE_S


def apply_running_orphaned(apply_seg: dict) -> bool:
    """running 形态孤儿判定：最后活动时间超龄（APPLY_LOCK_STALE_S 同源宽限）。

    编排进程可能在收尾 mark 前被硬杀（Windows ≤v0.2.2 编排随 dashboard 停服
    联动 KILL_ON_JOB_CLOSE 秒杀＝2026-11-28 客户端实证：新版已落盘而 status
    永久停留 running），与 queued 不同此前的实现无豁免会永久拒绝重触发。
    最后活动时间取 ``started_at`` 与 ``stages[-1].ts`` 的较大者（阶段推进即
    落盘；下载中段无 stage 推进，但下载墙钟上界远小于宽限，不会误判存活
    编排）。全部缺失/不可解析维持「不孤儿」（宁拒不误清）。
    口径单源于 ``core.self_update.latest_activity_ts``（code-review
    8cd289c74ee8）——rescue 停滞判定与本判定共用同一实现。
    """
    from core.timelib import now_utc

    latest = latest_activity_ts(apply_seg)
    if latest is None:
        return False
    return now_utc().timestamp() - latest > APPLY_LOCK_STALE_S


# ── 编排上下文与注入缝 ─────────────────────────────────────────────────


@dataclass
class ApplyContext:
    """编排上下文：路径配置 + 测试注入缝（stop/start/registry/dsh 全可注入）。"""

    framework_root: Path
    source: str = "manual"
    update_dir: Path = UPDATE_DIR
    profiles_dir: Optional[Path] = None  # None → resolve_dsh_home()/profiles
    target: Optional[str] = None  # 读侧语义目标 tag（apply 换装恒取远端 latest，stable-only）
    status_path: Optional[Path] = None
    audits_path: Optional[Path] = None
    apply_lock_path: Optional[Path] = None
    config: Optional[UpdateConfig] = None
    # 注入缝（缺省 None = 走真实实现）
    http_get: Optional[Callable] = None
    download_impl: Optional[Callable] = None  # (url, dest_path) -> None
    project_roots_fn: Optional[Callable] = None  # () -> list[Path]
    stop_units_fn: Optional[Callable] = None  # (daemon_roots, dashboard) -> dict
    start_units_fn: Optional[Callable] = None  # (daemon_roots, dashboard) -> dict
    dsh_runner: Optional[Callable] = None  # (argv) -> (rc, stdout, stderr)
    drain_poll_fn: Optional[Callable] = None  # (daemon_roots) -> list[仍活跃]
    # 服务化目标注入缝（测试三段式不触真实 systemd；缺省走 collect_hosted_targets）
    injected_daemon_roots: Optional[list] = None
    injected_dashboard: Optional[bool] = None
    stages: list = field(default_factory=list)
    # 运行期状态（rollback_swap 记录回滚结果，终态统一写点消费）
    rollback_info: Optional[dict] = None
    recovered_staging: Optional[Path] = None
    # 本轮 swap_in_place 真实 rename 出的回滚副本（②成功后登记；③失败自回滚
    # 成功即消费清空）。编排面回滚对象 MUST 绑定该字段而非按目录名取最新
    # .old-*——cleanup_old_generations 恒保留一代上轮副本，误选会静默降级
    # （code-review d88bbf6b8b80）。
    last_swap_old_dir: Optional[Path] = None

    def resolved_status_path(self) -> Path:
        return self.status_path or (self.update_dir / "status.json")

    def resolved_audits_path(self) -> Path:
        return self.audits_path or (self.update_dir / "audits.jsonl")

    def resolved_apply_lock_path(self) -> Path:
        return self.apply_lock_path or (self.update_dir / "apply.lock")

    def record_stage(self, stage: str, ok: bool, detail: str = "") -> None:
        """阶段推进即落盘 status.apply.stages（每步完成即更新，design D5）。"""
        self.stages.append({"stage": stage, "ok": ok, "detail": detail,
                            "ts": _utcnow_iso()})
        # mark_apply_phase→update_status 对 apply 段做整段替换：不透传编排
        # 启动时写入的 started_at/recovery，首个阶段落盘即抹掉两者
        # （code-review 2007a9020909）——读旧 apply 段把两者原样带回传，
        # 不动 _merge_status 的段级合并语义（其余调用方不受影响）
        prev = (read_status(self.resolved_status_path()) or {}).get("apply") or {}
        seg = {"trigger": self.source, "stages": list(self.stages)}
        for key in ("started_at", "recovery"):
            if prev.get(key) is not None:
                seg[key] = prev[key]
        mark_apply_phase(
            APPLY_PHASE_RUNNING,
            seg,
            status_path=self.resolved_status_path(),
        )


# ── 2.3 在飞 run 预检与项目枚举 ────────────────────────────────────────


def registered_project_roots(framework_root=None) -> list:
    """编排面项目枚举：dashboard registry 显式注册项目 + 框架根自身。

    registry 读失败降级为「仅框架根」——预检宁漏报不误伤（漏报的代价是
    少停一个 unit，rename 失败走回滚路径；误报的代价是拒绝合法更新）。
    """
    root = Path(framework_root) if framework_root else _default_framework_root()
    roots = [root]
    try:
        from core.dashboard.registry import Registry

        for p in Registry().list_projects():
            path = p.get("path") if isinstance(p, dict) else None
            if not path:
                continue
            rp = Path(path)
            if rp.exists() and rp not in roots:
                roots.append(rp)
    except Exception as e:  # noqa: BLE001 — registry 不可用降级
        logger.debug("apply: registry 项目枚举失败（降级仅框架根）: %s", e)
    return roots


def find_inflight_runs(project_roots, *, max_idle_s: float = RUN_INFLIGHT_MAX_IDLE_S,
                       now_ts: Optional[float] = None) -> list:
    """在飞 run 判定（2.3）：各项目 ``.fenix/runs/*.jsonl`` 非归档记录。

    以活跃 run **记录**判读（任务口径：勿依赖 dashboard active_runs 计数——
    历史实测该计数不可信）；mtime 超过 max_idle_s 的记录视为崩溃残留不算
    在飞。Returns: ``[{"project": Path, "run": Path, "idle_s": float}]``。
    """
    moment = now_ts if now_ts is not None else time.time()
    inflight = []
    for proot in project_roots:
        runs_dir = Path(proot) / ".fenix" / "runs"
        try:
            entries = list(runs_dir.glob("*.jsonl"))
        except OSError:
            continue
        for run_file in entries:
            # dsh 取证旁路 dump（<run_id>.dsh-events.jsonl）非 run 产物：事件
            # 词表无终态类型，runs retention 要等 mtime 停更超 30 分钟判 stale
            # 才移入 archive——不过滤会把已完结 dsh run 结束后数十分钟内误判
            # 在飞、apply 预检据此拒绝换装。排除口径与 liveness 模块的
            # _is_dsh_events_dump / run_files.archive_spec_runs / dashboard
            # 读侧同款（code-review 712f442fbeea）
            if run_file.stem.endswith(".dsh-events"):
                continue
            try:
                idle = moment - run_file.stat().st_mtime
            except OSError:
                continue
            if 0 <= idle <= max_idle_s:
                inflight.append({"project": Path(proot), "run": run_file,
                                 "idle_s": round(idle, 1)})
    return inflight


# ── 2.2 下载 / 校验 / staging ─────────────────────────────────────────


class UpdateProgressWriter:
    """下载进度落盘（PROGRESS_PATH；读侧仅 apply 进行中透出，2026-11-28）。

    独立小文件而非并入 status.json：下载循环 chunk 级高频覆写与编排面的
    status.lock 读合并写互不相干；全部写面吞 OSError——进度条缺席只是
    降级，绝不影响下载与校验主链（spec 硬门在此之外的 sha256）。
    """

    _MIN_INTERVAL_S = 0.4  # chunk 级 update 的落盘节流（墙钟，单调时钟）

    def __init__(self, path: Path):
        self._path = Path(path)
        self._asset = ""
        self._attempt = 1
        self._last_emit = 0.0

    def _emit(self, payload: dict) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            payload["asset"] = payload.get("asset") or self._asset
            payload["updated_at"] = _utcnow_iso()
            if "attempt" not in payload:
                payload["attempt"] = self._attempt
            fd, tmp = tempfile.mkstemp(
                dir=str(self._path.parent), prefix=".progress-")
            try:
                # fdopen 失败路径显式接管裸 fd（与 fs_utils.atomic_write_text
                # 的 f is None 兜底同款范式）：with 的 close 只在 fdopen 成功
                # 后才生效，fdopen 自身抛错时裸 fd 无人关闭
                f = None
                try:
                    f = os.fdopen(fd, "w", encoding="utf-8")
                    with f:
                        json.dump(payload, f, ensure_ascii=False)
                        f.flush()
                        os.fsync(f.fileno())
                finally:
                    if f is None:
                        try:
                            os.close(fd)
                        except OSError:
                            pass
                os.replace(tmp, self._path)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
        except OSError:
            pass

    @staticmethod
    def _pct(done: int, total) -> Optional[float]:
        if not total:
            return None
        return round(min(done / total, 1.0) * 100.0, 1)

    def start(self, asset: str, total, attempt: int = 1) -> None:
        self._asset = asset
        self._attempt = attempt
        self._last_emit = time.monotonic()
        self._emit({"stage": "download", "downloaded": 0,
                    "total": total, "percent": self._pct(0, total),
                    "attempt": attempt})

    def update(self, done: int, total, force: bool = False) -> None:
        now = time.monotonic()
        if not force and done != total and now - self._last_emit < self._MIN_INTERVAL_S:
            return  # 终点字节不受节流（校验窗口内 UI 读到的是完成态而非起点）
        self._last_emit = now
        self._emit({"stage": "download", "downloaded": done,
                    "total": total, "percent": self._pct(done, total)})

    def verify(self, asset: str) -> None:
        self._asset = asset
        self._emit({"stage": "verify", "downloaded": None,
                    "total": None, "percent": None})

    def finish(self) -> None:
        """终态清理（编排收口/下一次下载起点）：进度文件缺席 = 无进度条。"""
        try:
            self._path.unlink()
        except OSError:
            pass


def _progress_writer(ctx: "ApplyContext") -> UpdateProgressWriter:
    """编排上下文绑定的进度写面（路径单点：ctx.update_dir/progress.json）。"""
    return UpdateProgressWriter(Path(ctx.update_dir) / "progress.json")


def _download_file(url: str, dest: Path,
                   download_impl: Optional[Callable] = None,
                   progress: Optional[UpdateProgressWriter] = None,
                   proxy: str = "") -> Path:
    """下载制品到 dest（流式落盘；注入缝供测试假资产）。

    网络面故障（读停滞超时/连接重置/响应截断等）自动重试：GitHub 制品
    CDN（release-assets.githubusercontent.com）在部分网络下长连接易中途
    停滞——单次下载失败率高，换新连接重试通常即可通过。重试穷尽后按
    ApplyError("download") 收口（编排面据 stage 判定零改动与回滚语义，
    裸 socket 异常上穿会被记成 unexpected 阶段，2026-11-28 实证）。

    progress 非 None 时按 attempt 重置起点写下载进度（Content-Length
    缺失 → total/percent 为 null，UI 退化为字节数文本）。

    ``proxy`` 非空时经 ``core.self_update._build_opener`` 专用 opener 发起
    （add-update-proxy，opener 构造单源 design D1）；为空走默认 opener，
    环境变量语义不变。``download_impl`` 注入缝优先（注入时 proxy 不参与）。
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    if download_impl is not None:
        download_impl(url, dest)
        return dest
    import http.client
    import time
    import urllib.error
    import urllib.request

    attempts = 3
    retry_delays = (2.0, 5.0)
    last_err: Optional[Exception] = None
    for attempt in range(attempts):
        wall_deadline = time.monotonic() + DOWNLOAD_WALL_DEADLINE_S
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "fenix-harness-self-update"})
            with self_update._build_opener(proxy).open(
                    req, timeout=max(QUERY_TIMEOUT_S, 300)) as resp, \
                    open(dest, "wb") as f:
                # Content-Length 无条件读取（尺寸断言是普适防线，不止 UI 进度）；
                # 测试假响应可无 headers（getattr 防御，total=None 跳过断言）。
                resp_headers = getattr(resp, "headers", None)
                raw_len = resp_headers.get("Content-Length") if resp_headers else None
                try:
                    total = int(raw_len) if raw_len else None
                except (TypeError, ValueError):
                    total = None
                if progress is not None:
                    progress.start(dest.name, total, attempt=attempt + 1)
                done = 0
                while True:
                    chunk = resp.read(1024 * 256)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    if progress is not None:
                        progress.update(done, total)
                    if time.monotonic() > wall_deadline:
                        # 慢速滴流防线：socket 空闲超时对不断流的慢传输永不
                        # 触发，墙钟硬上限把死传输切进重试机制。
                        raise socket.timeout(
                            f"下载墙钟超限（>{DOWNLOAD_WALL_DEADLINE_S:.0f}s，"
                            f"已收 {done} 字节）"
                        )
                if progress is not None:
                    progress.update(done, total, force=True)  # EOF 终态必写
                if total is not None and done != total:
                    # 尺寸断言前置：连接「干净」提前截断不抛异常（EOF 静默
                    # 短读），不等 sha256 即判截断进重试（12:47 客户端故障
                    # 形态：13.5MB 只到手部分字节，哈希不符才拦截）。
                    raise http.client.IncompleteRead(bytes(done), total)
            return dest
        except (urllib.error.URLError, http.client.HTTPException,
                socket.timeout, OSError) as e:
            # socket.timeout ⊂ OSError（3.10+ 为 TimeoutError 别名），显式列出
            # 仅表意；HTTPException 族（IncompleteRead 等）非 OSError 需单列。
            last_err = e
            try:
                if dest.exists():
                    dest.unlink()
            except OSError:
                pass
            if attempt + 1 < attempts:
                time.sleep(retry_delays[min(attempt, len(retry_delays) - 1)])
    raise ApplyError(
        "download",
        f"制品下载失败（重试 {attempts - 1} 次后仍超时/中断）: {last_err}"
        "——可配置 update.mirror 走镜像或检查 update.proxy 后重试",
    )


def _sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _parse_sha256sum(text: str) -> dict:
    """sha256sum 输出解析：``{filename: hash}``（package.sh 双行形态单点）。"""
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) == 2 and len(parts[0]) == 64:
            name = parts[1].strip().lstrip("*")
            out[name] = parts[0].lower()
    return out


def _fetch_expected_sha256(
    release,  # ReleaseInfo
    asset_name: str,
    *,
    mirror: str = "",
    http_get: Optional[Callable] = None,
    proxy: str = "",
) -> str:
    """取制品期望 sha256：``<包名>.sha256`` 双行取对应行，``<资产名>.sha256`` 兜底。

    package.sh 实际产物为 ``fenix-harness-<v>.sha256`` 单文件双行（同时含 tar.gz
    与 zip 两行）；找不到包名级文件时按资产级 ``<asset>.sha256`` 兜底探测
    （任务 2.2 口径）。``proxy`` 非空时经代理取校验文件（add-update-proxy）；
    ``http_get`` 注入缝优先（注入时 proxy 不参与）。
    """
    if http_get is not None:
        getter = http_get
    else:
        def getter(url, headers=None, timeout_s=30.0):
            return _http_get_bytes(url, headers, timeout_s, proxy=proxy)
    pkg_name = asset_name
    for suffix in (".tar.gz", ".zip"):
        if asset_name.endswith(suffix):
            pkg_name = asset_name[: -len(suffix)]
            break
    candidates = [f"{pkg_name}.sha256", f"{asset_name}.sha256"]
    for cand_name in candidates:
        url = release.assets.get(cand_name)
        if not url:
            continue
        # 双通道候选（镜像优先直连兜底）逐一尝试：单通道网络失败/非 200
        # 换下一通道，通道穷尽才落到下一候选文件。
        for chan_url in download_channel_urls(url, mirror):
            try:
                status, body = getter(chan_url)
            except Exception:  # noqa: BLE001 — 单通道网络失败换下一通道
                continue
            if status != 200 or not body:
                continue
            mapping = _parse_sha256sum(body.decode("utf-8", errors="replace"))
            if asset_name in mapping:
                return mapping[asset_name]
            # 单资产文件形态：文件内容可能是裸 hash 或 hash+文件名
            if len(mapping) == 1:
                return next(iter(mapping.values()))
            lines = body.decode("utf-8", errors="replace").strip().splitlines()
            if not lines:
                # 空白体候选不可用：换下一候选；全部候选均不可得由循环末尾统一
                # 按 ApplyError("verify") 收口（不以上穿 IndexError 形态逃逸）
                continue
            token = lines[0].split()[0].strip().lower()
            if len(token) == 64:
                return token
    raise ApplyError("verify", f"制品校验文件缺失：{candidates} 均不可得")


def _http_get_bytes(url: str, headers: Optional[dict] = None,
                    timeout_s: float = 30.0,
                    proxy: str = "") -> "tuple[int, bytes]":
    import urllib.error
    import urllib.request

    req = urllib.request.Request(url, headers={"User-Agent": "fenix-harness-self-update",
                                               **(headers or {})})
    try:
        with self_update._build_opener(proxy).open(req, timeout=timeout_s) as resp:
            return int(resp.status), resp.read()
    except urllib.error.HTTPError as e:
        try:
            body = e.read()
        except Exception:  # noqa: BLE001
            body = b""
        return int(e.code), body


def download_and_verify(
    release,  # ReleaseInfo
    asset_name: str,
    dest_dir: Path,
    *,
    mirror: str = "",
    http_get: Optional[Callable] = None,
    download_impl: Optional[Callable] = None,
    progress: Optional[UpdateProgressWriter] = None,
    proxy: str = "",
) -> Path:
    """下载资产 + sha256 强校验（失败即中止，本地安装零改动，spec 硬门）。

    下载走双通道候选（download_channel_urls：配置镜像在前、官方直连兜底；
    显式官方则仅直连），每通道独立享受 _download_file 的 3 次连接重试——
    任一通道成功即继续；全败收口 ApplyError("download")。
    ``proxy`` 非空时制品与 sha256 下载均经该代理发起（add-update-proxy）；
    ``download_impl``/``http_get`` 注入缝优先（注入时 proxy 不参与）。
    """
    url = release.assets.get(asset_name)
    if not url:
        raise ApplyError("download", f"release 资产缺失: {asset_name}")
    dest = Path(dest_dir) / asset_name
    channels = download_channel_urls(url, mirror)
    last_err: Optional[Exception] = None
    for chan_url in channels:
        try:
            _download_file(chan_url, dest,
                           download_impl=download_impl, progress=progress,
                           proxy=proxy)
            break
        except Exception as e:  # noqa: BLE001 — 单通道失败换下一通道
            last_err = e
            try:
                if dest.exists():
                    dest.unlink()
            except OSError:
                pass
    else:
        raise ApplyError(
            "download",
            f"制品下载失败（镜像与官方直连双通道均不可达，末次错误: {last_err}）"
            "——可配置 update.mirror 更换镜像或检查 update.proxy 后重试",
        )
    try:
        if progress is not None:
            progress.verify(asset_name)
        expected = _fetch_expected_sha256(
            release, asset_name, mirror=mirror, http_get=http_get, proxy=proxy,
        )
    except ApplyError:
        raise
    except Exception as e:  # noqa: BLE001 — 网络面裸异常归位 verify 阶段
        raise ApplyError("verify", f"sha256 资产下载失败: {e}") from e
    actual = _sha256_of(dest)
    if actual.lower() != expected.lower():
        try:
            dest.unlink()
        except OSError:
            pass
        raise ApplyError(
            "verify",
            f"sha256 校验失败（{asset_name}）：期望 {expected}，实际 {actual}"
            "——下载制品已删除，本地安装未改动",
        )
    if progress is not None:
        progress.finish()
    return dest


def _safe_archive_members(names) -> bool:
    """归档成员路径安全校验：拒绝绝对路径、Windows 盘符形态与 ``..`` 穿越
    （对抗性制品防线）。

    盘符形态（``C:/x`` / ``C:\\x`` / ``C:x`` 驱动器相对）必须显式拒绝：
    Windows ntpath.join 对盘符右元整体丢弃左前缀（staging 前缀失效 → 越出
    staging 任意写文件）；py3.10/3.11 无 filter 参数走裸 extractall 时本
    函数即唯一屏障（框架 apply 恒取 tar.gz 资产，Windows 编排同走 tar 分支）。
    """
    for name in names:
        # NUL 去除（tar 成员名可携带尾随 NUL）后按反斜杠归一切分（ntpath
        # 对两种分隔符同义；前导反斜杠归一后即绝对路径形态）
        clean = str(name).replace("\x00", "").replace("\\", "/")
        if clean.startswith("/"):
            return False
        parts = clean.split("/")
        if ".." in parts:
            return False
        # 首段盘符模式（含 ``C:x`` 驱动器相对——ntpath.join 同样丢前缀落回
        # 该盘符 cwd）；中段盘符不构成 join 逃逸（保持相对，不误伤合法名）
        if re.match(r"^[A-Za-z]:", parts[0]):
            return False
    return True


def extract_to_staging(archive: Path, staging_base: Path) -> Path:
    """解压制品到 staging，返回内容根目录（tar/zip 顶层单目录）。

    目录 rename 的同盘原子性依赖 staging 与框架根同级（design D5）——
    staging_base 调用方保证为框架根 parent 下的
    ``fenix-harness-update-staging-<ts>``。
    """
    staging_base = Path(staging_base)
    staging_base.mkdir(parents=True, exist_ok=True)
    name = str(archive)
    if name.endswith(".tar.gz") or name.endswith(".tgz"):
        with tarfile.open(archive, "r:gz") as tf:
            members = tf.getmembers()
            if not _safe_archive_members(m.name for m in members):
                raise ApplyError("staging", "制品归档含不安全路径（绝对路径/..），拒绝解压")
            # 链接成员拒绝：symlink/hardlink 的 linkname 可指向 staging 外，
            # 先释放外部链接再借后续成员穿链写出是实际生效的对抗面（期望
            # sha256 与制品同走 mirror，镜像被替换时校验链整体失效，此防线
            # 即唯一屏障）；显式 data filter 为第二道（py3.10/3.11 无该参数）
            links = [m.name for m in members if m.issym() or m.islnk()]
            if links:
                raise ApplyError(
                    "staging",
                    f"制品归档含链接成员（{links[:3]}…），拒绝解压"
                    if len(links) > 3 else
                    f"制品归档含链接成员（{links}），拒绝解压",
                )
            # 特殊文件成员（chr/blk/fifo）拒绝：py<3.12 TypeError 回退裸
            # extractall 时 tarfile 会为这类成员调 mknod（root 下可成功落盘
            # 设备节点/FIFO）——先行显式拒绝使「data filter 为第二道」的
            # 前提在 3.10/3.11 上同样成立（code-review a15d70255160）
            specials = [m.name for m in members if m.isdev()]
            if specials:
                raise ApplyError(
                    "staging",
                    f"制品归档含特殊文件成员（{specials[:3]}…），拒绝解压"
                    if len(specials) > 3 else
                    f"制品归档含特殊文件成员（{specials}），拒绝解压",
                )
            try:
                tf.extractall(staging_base, filter="data")
            except TypeError:  # py3.10/3.11 无 filter 参数（链接成员已先行拒绝）
                tf.extractall(staging_base)
    elif name.endswith(".zip"):
        with zipfile.ZipFile(archive) as zf:
            if not _safe_archive_members(zf.namelist()):
                raise ApplyError("staging", "制品归档含不安全路径（绝对路径/..），拒绝解压")
            zf.extractall(staging_base)
    else:
        raise ApplyError("staging", f"不支持的制品形态: {archive.name}")
    entries = [p for p in staging_base.iterdir() if p.is_dir()]
    if len(entries) != 1:
        raise ApplyError("staging",
                         f"制品顶层目录形态异常（期望单目录，得 {len(entries)} 个）")
    return entries[0]


def assert_integrity(content_root: Path) -> None:
    """制品完整性断言：package.sh 清单逐项硬读面在位（缺一即失败）。"""
    root = Path(content_root)
    missing = [req for req in INTEGRITY_REQUIRED if not (root / req).exists()]
    if missing:
        raise ApplyError(
            "staging",
            f"staging 完整性断言拦截（{len(missing)} 项缺失）：{missing[:5]}…"
            if len(missing) > 5 else
            f"staging 完整性断言拦截（{len(missing)} 项缺失）：{missing}",
        )


# ── 2.4 三段式换装（宿主操作真实实现）────────────────────────────────


def collect_hosted_targets(project_roots) -> "tuple[list, bool]":
    """枚举当前活跃的服务化进程：项目 daemon 根列表 + dashboard 承载在位否。

    Linux systemd 承载经 pal D 组 is_running（unit_active 单源）；dashboard
    双承载判定：systemd unit（systemctl_available + unit_installed +
    unit_active）或 Windows NSSM/sc 服务 ``fenix-dashboard``（用户自建
    NSSM 服务的实证场景，2026-11-28——其工作目录即旧框架根，不纳入停起
    集会让换装 rename 撞句柄锁确定性失败）。全部判定失败降级为「未服务
    化」（跳过停步并在结果注明，spec 口径）。
    """
    daemon_roots = []
    for proot in project_roots:
        try:
            if pal.is_running(proot):
                daemon_roots.append(Path(proot))
        except Exception:  # noqa: BLE001 — 未服务化/无 systemd：跳过该根
            continue
    dashboard_hosted = False
    try:
        from core.systemd_hosting import (
            DASHBOARD_UNIT,
            systemctl_available,
            unit_active,
            unit_installed,
        )

        dashboard_hosted = (
            systemctl_available()
            and unit_installed(DASHBOARD_UNIT)
            and unit_active(DASHBOARD_UNIT)
        )
    except Exception:  # noqa: BLE001
        dashboard_hosted = False
    if not dashboard_hosted:
        # systemd 未命中（典型：Windows）→ NSSM/sc 服务探测兜底。
        try:
            from core.systemd_hosting import (
                windows_service_active,
                windows_service_installed,
            )

            dashboard_hosted = (
                windows_service_installed() and windows_service_active()
            )
        except Exception:  # noqa: BLE001
            dashboard_hosted = False
    return daemon_roots, bool(dashboard_hosted)


def _default_stop_units(daemon_roots, dashboard_hosted) -> dict:
    """停全部服务化进程：项目 daemon 经 pal.stop（双平台单源）+ dashboard 承载。

    dashboard 按平台分派：Windows NSSM/sc 服务（sc stop）或 systemd unit
    （stop_unit_no_block）——pal.IS_WINDOWS 是平台分支唯一合法替身。
    """
    errors = []
    for proot in daemon_roots:
        try:
            pal.stop(proot)
        except Exception as e:  # noqa: BLE001
            errors.append(f"stop {proot.name}: {e}")
    if dashboard_hosted:
        try:
            if pal.IS_WINDOWS:
                from core.systemd_hosting import (
                    windows_service_stop,
                    windows_service_wait_stopped,
                )

                windows_service_stop()
                # sc stop 异步：STOP_PENDING 期间应用进程仍在退出中，CWD/
                # 句柄未释放——旧根 rename 需要进程级排空（dockur/windows
                # 容器实证 stop ok 后 170ms 即 rename，WinError 32 必败）。
                if not windows_service_wait_stopped():
                    errors.append("stop dashboard: 停机确认超时（30s 未见 STOPPED）")
            else:
                from core.systemd_hosting import DASHBOARD_UNIT, stop_unit_no_block

                stop_unit_no_block(DASHBOARD_UNIT)
        except Exception as e:  # noqa: BLE001
            errors.append(f"stop dashboard: {e}")
    # 收编 registry 盲区（2026-11-30 客户端停摆事件）：NSSM fenix-harness-* 项目
    # 服务可能未注册进 dashboard registry（编排 daemon 枚举失明），其僵尸
    # 服务树锁旧框架根 → swap rename WinError 32 必败。Windows 停面把全部
    # RUNNING 的 fenix-harness-* 服务一并停掉（myproj 案例的治本半边）。
    if pal.IS_WINDOWS:
        try:
            from core.systemd_hosting import (
                windows_list_services,
                windows_service_stop as _svc_stop,
            )

            for name, state in windows_list_services("fenix-harness").items():
                if state != "RUNNING":
                    continue
                try:
                    _svc_stop(name)
                except Exception as e:  # noqa: BLE001
                    errors.append(f"stop service {name}: {e}")
        except Exception as e:  # noqa: BLE001 — 枚举失败退回既有行为
            errors.append(f"stop fenix-harness-* services: {e}")
    return {"errors": errors}


def _default_start_units(daemon_roots, dashboard_hosted) -> dict:
    """按 stop 逆序起全部 unit：dashboard 先、项目 daemon 后（pal.start 单源）。"""
    errors = []
    if dashboard_hosted:
        try:
            if pal.IS_WINDOWS:
                from core.systemd_hosting import windows_service_start

                windows_service_start()
            else:
                from core.systemd_hosting import DASHBOARD_UNIT, start_unit_no_block

                start_unit_no_block(DASHBOARD_UNIT)
        except Exception as e:  # noqa: BLE001
            errors.append(f"start dashboard: {e}")
    for proot in daemon_roots:
        try:
            pal.start(proot)
        except Exception as e:  # noqa: BLE001
            errors.append(f"start {proot.name}: {e}")
    # 起面收编（与停面对称）：停面可能停掉了 registry 盲区里的 fenix-harness-*
    # NSSM 服务——把 STOPPED 状态的 fenix-harness-* 服务全部拉起（枚举取
    # state= all，本就 RUNNING 的不在集合内；1056 已运行竞态容错）。
    if pal.IS_WINDOWS:
        try:
            from core.systemd_hosting import (
                SystemdHostingError,
                windows_list_services,
                windows_service_start as _svc_start,
            )

            for name, state in windows_list_services("fenix-harness").items():
                if state != "STOPPED":
                    continue
                try:
                    _svc_start(name)
                except SystemdHostingError as e:
                    if "1056" not in str(e):  # 服务已在运行 → 竞态无害
                        errors.append(f"start service {name}: {e}")
                except Exception as e:  # noqa: BLE001
                    errors.append(f"start service {name}: {e}")
        except Exception as e:  # noqa: BLE001 — 枚举失败退回既有行为
            errors.append(f"start fenix-harness-* services: {e}")
    return {"errors": errors}


def _default_drain_poll(daemon_roots) -> list:
    """轮询排水：超时仍未活跃停止的 daemon 根列表（bounded，STOP_DRAIN_TIMEOUT_S）。"""
    deadline = time.monotonic() + STOP_DRAIN_TIMEOUT_S
    while time.monotonic() < deadline:
        still = []
        for proot in daemon_roots:
            try:
                if pal.is_running(proot):
                    still.append(proot)
            except Exception:  # noqa: BLE001
                continue
        if not still:
            return []
        time.sleep(STOP_POLL_INTERVAL_S)
    still = []
    for proot in daemon_roots:
        try:
            if pal.is_running(proot):
                still.append(proot)
        except Exception:  # noqa: BLE001
            continue
    return still


def _dashboard_unit_stopped() -> bool:
    """Linux dashboard unit 停机复核：is-active 非活跃即视为已停。

    unit_active 状态不可判时保守上抛（fail-closed）——此处按「未确认停机」
    处置（继续排水轮询至预算耗尽），不让复核异常静默放行 rename。
    """
    try:
        from core.systemd_hosting import DASHBOARD_UNIT, unit_active

        return not unit_active(DASHBOARD_UNIT)
    except Exception:  # noqa: BLE001 — 复核不可用视同未确认，交排水超时收口
        return False


def swap_in_place(
    ctx: ApplyContext,
    staging_content: Path,
) -> dict:
    """三段式换装：停全部服务化进程 → 旧根 rename → staging 就位 → 逆序起。

    任一步失败抛 ApplyError（stage 标明失败阶段）——回滚由调用方
    ``rollback_swap`` 执行。目录 rename 目标恒不存在（Windows 替换写纪律
    唯一合法形态：摘除到唯一临时名 / 摘出旧根后空位就位）。
    """
    root = ctx.framework_root
    parent = root.parent
    ts = time.strftime("%Y%m%d-%H%M%S")
    old_dir = parent / f"{root.name}.old-{ts}"
    daemon_roots = getattr(ctx, "_daemon_roots", None)
    if daemon_roots is None:
        daemon_roots = list(ctx.injected_daemon_roots or [])
    dashboard_hosted = getattr(ctx, "_dashboard_hosted", None)
    if dashboard_hosted is None:
        dashboard_hosted = bool(ctx.injected_dashboard)

    # ① 停全部服务化进程（未服务化场景跳过停步并在结果注明）
    if ctx.stop_units_fn is not None:
        stop_result = ctx.stop_units_fn(daemon_roots, dashboard_hosted)
    else:
        stop_result = _default_stop_units(daemon_roots, dashboard_hosted)
    if not daemon_roots and not dashboard_hosted:
        stop_result["note"] = "未服务化场景（无活跃 unit）：跳过停步"
    still = None
    if ctx.drain_poll_fn is not None:
        still = ctx.drain_poll_fn(daemon_roots)
    else:
        still = _default_drain_poll(daemon_roots)
        # Linux dashboard unit 停机复核（code-review 5ac8711102da）：stop 段
        # stop_unit_no_block 即刻返回不等待（systemd_hosting 的「等待由调用方
        # 轮询承担」约定），而 Linux rename 不受存活进程阻挡——dashboard 排水
        # 慢于 daemon 时旧进程滞留 .old-<ts> 继续跑旧代码，start 段对活跃
        # unit 是 no-op 不会迁回新根（Windows 侧已由 stop 段 windows_service_
        # wait_stopped 显式确认，两平台对称）。在既有排水预算内轮询复核，
        # 超时报 errors 走下方失败上抛 + 尽力恢复重启（对活跃 unit 幂等）。
        if dashboard_hosted and not pal.IS_WINDOWS:
            deadline = time.monotonic() + STOP_DRAIN_TIMEOUT_S
            while not _dashboard_unit_stopped() and time.monotonic() < deadline:
                time.sleep(STOP_POLL_INTERVAL_S)
            if not _dashboard_unit_stopped():
                stop_result.setdefault("errors", []).append(
                    "stop dashboard: 停机确认超时（排水窗内 unit 仍活跃）")
    if still:
        stop_result["still_running"] = [str(p) for p in still]
    if stop_result.get("errors") or stop_result.get("still_running"):
        # stop 失败时旧根尚未 rename（本轮无回滚对象；编排面回滚阶段清单
        # 亦不含 stop，已停 unit 的恢复只靠此处）——先按 stop 逆序尽力重启
        # 再上抛（still_running 形态对仍在运行的 unit 重启为幂等 no-op；
        # 重启失败原因并入失败上抛，不阻断失败收口）
        try:
            if ctx.start_units_fn is not None:
                rescue = ctx.start_units_fn(daemon_roots, dashboard_hosted)
            else:
                rescue = _default_start_units(daemon_roots, dashboard_hosted)
            rescue_errors = rescue.get("errors") or []
        except Exception as e:  # noqa: BLE001 — 尽力而为，不影响失败上抛
            rescue_errors = [str(e)]
        for err in rescue_errors:
            stop_result.setdefault("errors", []).append(f"恢复重启失败: {err}")
        raise ApplyError(
            "stop",
            f"停服务失败（已尽力重启已停 unit）：errors={stop_result.get('errors')} "
            f"still_running={stop_result.get('still_running')}",
        )
    ctx.record_stage("stop", True, json.dumps(
        {"daemons": [str(p) for p in daemon_roots],
         "dashboard": dashboard_hosted,
         "note": stop_result.get("note", "")}, ensure_ascii=False))

    # ② 旧根 rename 为回滚副本（同盘 rename 原子；目标必不存在）。
    # 重试兜底：服务停机确认到进程完全退出存在竞态窗口（杀进程收尾、
    # 防病毒扫描等瞬时持有），0s/2s/4s 三次重试吸收短时占用。
    last_err: Optional[OSError] = None
    for delay in (0.0, 2.0, 4.0):
        if delay:
            time.sleep(delay)
        try:
            os.rename(root, old_dir)
            last_err = None
            break
        except OSError as e:
            last_err = e
    if last_err is not None:
        # rename 重试穷尽：此刻各 daemon/dashboard 已停（stop 段已成功收口）、
        # last_swap_old_dir 尚未绑定（编排面回滚分支因无回滚对象跳过）——
        # 比照上方 stop 失败路径对已停 unit 尽力重启再上抛，避免零改动失败
        # 形态叠加全服务停机（code-review 542f92d7b2e2；重启失败并入失败
        # 消息留痕，不阻断失败收口）
        try:
            if ctx.start_units_fn is not None:
                rescue = ctx.start_units_fn(daemon_roots, dashboard_hosted)
            else:
                rescue = _default_start_units(daemon_roots, dashboard_hosted)
            rescue_errors = rescue.get("errors") or []
        except Exception as e:  # noqa: BLE001 — 尽力而为，不影响失败上抛
            rescue_errors = [str(e)]
        detail = f"旧根 rename 失败（占用未排净，重试 2 次仍失败）: {last_err}"
        if rescue_errors:
            detail += f"；已停 unit 尽力重启失败: {rescue_errors}"
        raise ApplyError("swap", detail) from last_err
    ctx.last_swap_old_dir = old_dir
    ctx.record_stage("swap", True, f"旧根已保留为 {old_dir.name}")

    # ③ staging 就位为框架根（路径不变——既有项目骨架链接全部继续有效）
    try:
        os.rename(staging_content, root)
    except OSError as e:
        # ③ 失败：root 缺失、old 在位 → 即刻回滚再上抛
        try:
            os.rename(old_dir, root)
            # 自回滚已消费本轮副本：清空绑定，编排面不再对其触发回滚
            ctx.last_swap_old_dir = None
        except OSError as re:
            raise ApplyError(
                "swap",
                f"staging 就位失败（{e}）且回滚失败（{re}）——框架根缺失，"
                f"请人工恢复 {old_dir}",
            ) from re
        # 自回滚成功绑定已清空（编排面回滚分支跳过）：比照②失败路径尽力重启已停 unit 再上抛
        try:
            if ctx.start_units_fn is not None:
                rescue = ctx.start_units_fn(daemon_roots, dashboard_hosted)
            else:
                rescue = _default_start_units(daemon_roots, dashboard_hosted)
            rescue_errors = rescue.get("errors") or []
        except Exception as ex:  # noqa: BLE001 — 尽力而为，不影响失败上抛
            rescue_errors = [str(ex)]
        detail = f"staging 就位失败（已回滚）: {e}"
        if rescue_errors:
            detail += f"；已停 unit 尽力重启失败: {rescue_errors}"
        raise ApplyError("swap", detail) from e
    ctx.record_stage("swap", True, f"staging 已就位为 {root}")

    # ④ 起 daemon（stop 逆序）
    if ctx.start_units_fn is not None:
        start_result = ctx.start_units_fn(daemon_roots, dashboard_hosted)
    else:
        start_result = _default_start_units(daemon_roots, dashboard_hosted)
    if start_result.get("errors"):
        raise ApplyError(
            "start",
            f"起服务失败（换装已就位，服务未恢复）：errors={start_result['errors']}",
        )
    ctx.record_stage("start", True, "全部 unit 已按 stop 逆序拉起")
    return {"old_dir": old_dir, "stop": stop_result}


def rollback_swap(
    ctx: ApplyContext,
    old_dir: Path,
    failed_stage: str,
    error: str,
) -> dict:
    """失败回滚：停运行中的新代码进程 → 回滚副本恢复为框架根 → 起 daemon。

    swap 已就位且 start 阶段已跑过再失败（start 部分失败/verify-after）
    时，目标 unit 可能正运行新代码——摘除新根前先停服务：Linux 上不停则
    摘除后进程 CWD 悬空、运行中的仍是新代码（服务面与回滚后代码根漂移）；
    Windows 上 rename 存活进程 CWD 所在目录必败（触发面注释自证形态），
    摘除确定性失败、框架根滞留半新态。停的只是 swap 前枚举的活跃集合
    （daemon_roots/dashboard_hosted，未服务化为空不停步），末尾 start 段
    统一从回滚后的框架根重新拉起。

    回滚结果记入 ``ctx.rollback_info``，终态由 run_apply_orchestration 的
    统一写点落盘（避免双写点覆盖回滚字段——单写点纪律）。回滚自身失败
    （框架根缺失/半新态）抛 ApplyError，状态收口仍由统一写点完成。
    """
    root = ctx.framework_root
    ts = time.strftime("%Y%m%d-%H%M%S")
    # 归属校验（code-review d88bbf6b8b80）：传入 old_dir 与本轮换装绑定副本
    # 不一致时拒绝回滚——防「上一代 .old 恢复为框架根」的静默降级与当前版本
    # 被摘除后遭 recover_interrupted 清理。未绑定（本轮无换装）保持宽松语义，
    # 由调用方（编排面）自行把门。
    bound = getattr(ctx, "last_swap_old_dir", None)
    if bound is not None and Path(old_dir) != Path(bound):
        raise ApplyError(
            "rollback",
            f"回滚对象校验失败：{old_dir} 不属本轮换装（本轮绑定 {bound}），"
            "拒绝回滚防代际误降级，请人工核对目录状态",
        )
    restored = False
    stopped_running = False
    stop_errors = []
    still_running = []
    daemon_roots = getattr(ctx, "_daemon_roots", None)
    if daemon_roots is None:
        daemon_roots = list(ctx.injected_daemon_roots or [])
    dashboard_hosted = getattr(ctx, "_dashboard_hosted", None)
    if dashboard_hosted is None:
        dashboard_hosted = bool(ctx.injected_dashboard)
    if Path(old_dir).exists():
        if root.exists():
            # 新根已在位（start 部分失败/verify-after 失败形态）：目标 unit
            # 可能已被 start 阶段拉起、正运行新代码——摘除前先停服务（理由
            # 见 docstring）。只停 swap 前枚举的活跃集合（collect_hosted_
            # targets 口径，避免重启本来就没在跑的 unit），未服务化场景为
            # 空集不停步；停不净的残余由摘除 rename 兜底暴露。
            if daemon_roots or dashboard_hosted:
                try:
                    if ctx.stop_units_fn is not None:
                        rb_stop = ctx.stop_units_fn(daemon_roots,
                                                    dashboard_hosted)
                    else:
                        rb_stop = _default_stop_units(daemon_roots,
                                                      dashboard_hosted)
                    stop_errors = rb_stop.get("errors") or []
                except Exception as e:  # noqa: BLE001 — 尽力而为，摘除仍尝试
                    stop_errors.append(str(e))
                if ctx.drain_poll_fn is not None:
                    still = ctx.drain_poll_fn(daemon_roots)
                else:
                    still = _default_drain_poll(daemon_roots)
                still_running = [str(p) for p in still]
                stopped_running = True
            # 先摘除到唯一失败暂存名
            failed_dir = root.parent / f"{root.name}.update-failed-{ts}"
            try:
                os.rename(root, failed_dir)
            except OSError as e:
                raise ApplyError(
                    "rollback",
                    f"回滚前置摘除失败（{e}）——框架根为半新态，"
                    f"回滚副本在 {old_dir}",
                ) from e
        try:
            os.rename(old_dir, root)
            restored = True
        except OSError as e:
            raise ApplyError(
                "rollback",
                f"回滚副本恢复失败（{e}）——框架根缺失，回滚副本在 {old_dir}",
            ) from e
    # 起 daemon（尽力而为；失败原因并入回滚结果）——上面停掉的 unit 由
    # 此处从回滚后的框架根重新加载（stop 集合 = daemon_roots 本身，不会
    # 误启 swap 前就没在跑的 unit）
    start_errors = []
    try:
        if ctx.start_units_fn is not None:
            result = ctx.start_units_fn(daemon_roots, dashboard_hosted)
        else:
            result = _default_start_units(daemon_roots, dashboard_hosted)
        start_errors = result.get("errors") or []
    except Exception as e:  # noqa: BLE001
        start_errors.append(str(e))
    ctx.rollback_info = {
        "rollback": True,
        "rollback_restored": restored,
        # 本轮回滚的触发归因（code-review 93963e55020f）：failed_stage/error
        # 由调用方传入（ApplyError 的 stage/消息或 "unexpected"），兑现签名
        # 承诺——仅依赖 rollback_info 的回滚审计不再缺触发阶段与错误面
        "rollback_triggered_by": failed_stage,
        "rollback_trigger_error": error,
        # 是否发生了「带运行进程的摘除」（先停服务再摘除的重启型回滚），
        # 编排面/状态面可据此区分；停步与排水异常一并在册
        "rollback_restarted": stopped_running,
        "rollback_stop_errors": stop_errors,
        "rollback_still_running": still_running,
        "rollback_start_errors": start_errors,
    }
    return ctx.rollback_info


# ── 2.5 幂等恢复与代际清理 ────────────────────────────────────────────


def recover_interrupted(ctx: ApplyContext) -> str:
    """编排启动时检测残留 staging/``.old-*``，按记录续走或回滚（幂等恢复）。

    Returns: 人读处置摘要（无残留返回 ""）。
    """
    root = ctx.framework_root
    parent = root.parent
    notes = []
    # 残留 .old + 根缺失 = 换装中途断（②完成、③前断）→ 回滚恢复
    olds = sorted(parent.glob(f"{root.name}.old-*"))
    if olds and not root.exists():
        newest = olds[-1]
        try:
            os.rename(newest, root)
            notes.append(f"幂等恢复：回滚副本 {newest.name} 已恢复为框架根")
            for stale in olds[:-1]:
                _rmtree(stale)
        except OSError as e:
            raise ApplyError(
                "recover",
                f"幂等恢复失败：{e}（回滚副本 {newest} 须人工恢复）",
            ) from e
    # 残留 .update-failed-*（回滚前置摘除后进程死）→ 摘除态即弃置，直接清理
    for stale in sorted(parent.glob(f"{root.name}.update-failed-*")):
        _rmtree(stale)
        notes.append(f"幂等恢复：失败暂存目录 {stale.name} 已清理")
    # 残留 staging：完整性可用则本轮直接接管（续走），否则清理重下
    for stale in sorted(parent.glob("fenix-harness-update-staging-*")):
        if not stale.is_dir():
            # 非目录残留（外部写手/异常产物落成文件）：iterdir 会抛
            # NotADirectoryError（不在捕获面，异常直抵 main 顶层按崩溃 FAILED
            # 收口并跳过后续恢复步骤）——按「不完整」径走清理并记 note，
            # 与同函数 .old-* / .update-failed-* 残留防御口径对齐
            # （_rmtree 对文件被 ignore_errors 静默吞掉，须显式 unlink）
            try:
                stale.unlink()
                notes.append(
                    f"幂等恢复：残留 staging {stale.name} 非目录，已清理")
            except OSError:
                notes.append(
                    f"幂等恢复：残留 staging {stale.name} 非目录且清理失败，保留")
            continue
        content_roots = [p for p in stale.iterdir() if p.is_dir()] if stale.exists() else []
        usable = len(content_roots) == 1
        if usable:
            try:
                assert_integrity(content_roots[0])
            except ApplyError:
                usable = False
        if usable:
            ctx.recovered_staging = content_roots[0]
            notes.append(f"幂等恢复：接管残留 staging {stale.name}（完整性通过）")
        else:
            _rmtree(stale)
            notes.append(f"幂等恢复：残留 staging {stale.name} 不完整，已清理")
    # 成功换装后的代际清理不在此处（成功路径末尾执行）；此处只把「根在位 +
    # 多代 .old」收缩为一代，防止无限代际堆积
    if root.exists():
        olds = sorted(parent.glob(f"{root.name}.old-*"))
        for stale in olds[:-1]:
            _rmtree(stale)
    return "；".join(notes)


def cleanup_old_generations(ctx: ApplyContext, keep: Path) -> str:
    """成功换装后仅保留一代回滚副本（keep=本次换装产生的 .old-<ts>）。"""
    parent = ctx.framework_root.parent
    removed = []
    for stale in sorted(parent.glob(f"{ctx.framework_root.name}.old-*")):
        if Path(stale) == Path(keep):
            continue
        _rmtree(stale)
        removed.append(stale.name)
    return "、".join(removed)


def _rmtree(path: Path) -> None:
    import shutil

    shutil.rmtree(path, ignore_errors=True)


# ── 2.6 dsh-plugins 更新编排 ──────────────────────────────────────────


def _profile_fenix_links(profile_dir: Path, old_plugins_root: Path,
                         framework_root: Path) -> dict:
    """解析单 profile 的 fenix 插件 link 依赖，三类分拣。

    Returns: ``{"rebind": [(pkg, dirname, root_form)], "framework_internal": [pkg],
    "foreign": 0}``——rebind=link 指向旧插件目录（参与重注册）；
    framework_internal=link 目标位于框架根内（随框架换装一并就位，检出
    不参与独立插件更新，design D6 边界）；foreign=非 fenix 插件（零触碰）。
    root_form=link 指向版本根本身（dsh-plugins-<tag>）而非其下插件子目录
    （与 rebind_desktop_profile 的双形态处理同口径，code-review 7df46d9bfa21）。
    """
    from core.self_update import plugins_version_from_dirname

    pkg_path = profile_dir / "package.json"
    try:
        payload = json.loads(pkg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {"rebind": [], "framework_internal": [], "foreign": 0}
    deps = payload.get("dependencies") if isinstance(payload, dict) else None
    if not isinstance(deps, dict):
        return {"rebind": [], "framework_internal": [], "foreign": 0}
    old_root = Path(old_plugins_root).resolve()
    fw_root = Path(framework_root).resolve()
    result = {"rebind": [], "framework_internal": [], "foreign": 0}
    for pkg, ref in deps.items():
        if not (isinstance(ref, str) and ref.startswith("link:")):
            continue
        target = ref[len("link:"):]
        if not target:
            continue
        try:
            target_path = Path(target)
            if not target_path.is_absolute():
                # link: 相对形态按 package.json 所在 profile 目录为基准解析
                # （npm/pnpm link: 协议允许相对路径；按编排进程 cwd 解析会把
                # 相对目标误分拣 foreign 零触碰，旧版本根 _rmtree 后 link 断链
                # ——code-review 924e3dc11194）
                target_path = profile_dir / target_path
            resolved = target_path.resolve()
        except (OSError, RuntimeError, ValueError):
            resolved = Path(target)
        if _is_under(resolved, fw_root):
            result["framework_internal"].append(pkg)
        elif _is_under(resolved, old_root):
            result["rebind"].append(
                (pkg, resolved.name,
                 bool(plugins_version_from_dirname(resolved.name))))
        else:
            result["foreign"] += 1
    return result


def _is_under(path: Path, ancestor: Path) -> bool:
    """path 是否位于 ancestor 之下（含相等；双方已 resolve）。"""
    try:
        path.relative_to(ancestor)
        return True
    except ValueError:
        return False


def _plugins_in_root(root) -> "dict[str, str]":
    """版本根内插件集合：顶层含 ``package.json`` 的目录 → {包名: 目录名}。

    与 release.yml Package 步、should_release.sh、gen_plugin_docs.py 同口径
    （add-auto-register-new-plugins D1）：插件身份 = package.json 的 ``name``，
    link 路径用目录名。根目录不存在/不可读 → 空集。
    """
    out: "dict[str, str]" = {}
    try:
        children = sorted(p for p in Path(root).iterdir() if p.is_dir())
    except OSError:
        return out
    for pdir in children:
        try:
            payload = json.loads(
                (pdir / "package.json").read_text(encoding="utf-8"))
            name = payload.get("name") if isinstance(payload, dict) else None
        except (OSError, ValueError, UnicodeDecodeError):
            continue
        if isinstance(name, str) and name:
            out[name] = pdir.name
    return out


def _new_plugins_for_profile(new_root, old_root) -> "dict[str, str] | None":
    """「新发布」差集：新版本根有、该 profile 旧版本根没有的插件。

    旧根目录不存在 → ``None``（无法判定新旧，调用方跳过并注明，D2「旧根
    缺失不猜」）；旧根在盘但差集为空 → 空集（无新插件可注册）。
    """
    old = Path(old_root)
    try:
        if not old.is_dir():
            return None
    except OSError:
        return None
    new_set = _plugins_in_root(new_root)
    old_set = _plugins_in_root(old_root)
    return {name: dirname for name, dirname in new_set.items()
            if name not in old_set}


def _plugin_declares_bundle(plugin_dir) -> bool:
    """插件 package.json 是否声明 ``dsh.bundle``（bundle 型判定，D3 装载分流）。

    bundle 型由 ``dsh plugin add`` 自动维护依赖与 ``dsh.profile.bundles`` 数组；
    plain 型 add 后还须确保 profile ``cordis.patch.yml`` 顶层 ``- insert:``
    条目在场（add 不会写）。package.json 不可读按 plain 处理（宁可多写一条
    insert，不让插件静默不装载）。
    """
    try:
        payload = json.loads(
            (Path(plugin_dir) / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return False
    return isinstance(payload, dict) and bool(payload.get("dsh.bundle"))


def _ensure_cordis_insert_entries(pdir, plugin_names) -> None:
    """确保 profile ``cordis.patch.yml`` 顶层 ``- insert:`` 含给定插件条目。

    容器键形态（dsh 手册 install-dsh-plugins.md §5；裸 ``- id:/name:`` 无
    容器键会被宿主静默跳过，check_dsh_web.py 容器内实证同款）：

        - insert:
            - id: <name>
              name: <name>

    按 id 幂等去重：已在任何 ``- insert:`` 容器内的 id 不重复追加；文件缺失
    则新建（含说明头注）。只追加缺失项、原文件其余内容逐字保留（YAML 文本
    级操作，不整体重排——profile patch 可能含用户手工条目）。写失败抛 OSError
    由调用方记 failed（不静默）。
    """
    patch_path = Path(pdir) / "cordis.patch.yml"
    try:
        text = patch_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        text = ""
    header = (
        "# fenix 编排：新发布 plain 型插件装载条目（dsh plugin add 只装依赖，\n"
        "# 无 dsh.bundle 的插件加载须经本文件顶层 - insert: 容器条目）\n"
    )
    lines = text.splitlines(keepends=True) if text else []
    # 已在场的 id：扫顶层 ``- insert:`` 容器内的 ``- id:`` / ``id:`` 行。
    # 文本级扫描（不引 YAML 依赖）：容器行形态固定为「- insert:」，其下
    # 缩进的 ``- id: <name>`` / ``id: <name>`` 行即条目。
    present: "set[str]" = set()
    in_insert = False
    insert_indent = -1
    for ln in lines:
        stripped = ln.strip()
        if stripped.startswith("- insert:") and stripped.rstrip().endswith(":"):
            in_insert = True
            insert_indent = len(ln) - len(ln.lstrip())
            continue
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(ln) - len(ln.lstrip())
        if in_insert and indent <= insert_indent:
            in_insert = False  # 回到顶层：容器结束
            continue
        if in_insert:
            m = re.match(r"-?\s*id:\s*(\S+)\s*$", stripped)
            if m:
                present.add(m.group(1))
    missing = [n for n in plugin_names if n not in present]
    if not missing:
        return
    if not text:
        lines = [header]
    elif not text.endswith("\n"):
        lines[-1] = lines[-1] + "\n"
    block = ["- insert:\n"]
    for n in missing:
        block.append(f"    - id: {n}\n")
        block.append(f"      name: {n}\n")
    atomic_write_text(patch_path, "".join(lines) + "".join(block))


def _fallback_baseline_root(new_root) -> "Path | None":
    """差集基线回落根（D3 中断恢复第二道门）：新根同级、版本号**小于**新根
    的最新 ``dsh-plugins-<tag>`` 目录。

    已重绑 profile（当前根 == 新根）按 D1 差集恒为空——基线回落到盘上更旧
    的最新版本根才能判定「哪些插件相对旧根是新发布」。恢复形态旧根必在盘
    （新插件步排在旧根清理之前）；盘上无更旧根 → ``None``（按旧根缺失口径
    跳过注明，不猜）。
    """
    from core.self_update import (
        _version_core_segments,
        plugins_version_from_dirname,
    )

    new_root = Path(new_root)
    new_tag = plugins_version_from_dirname(new_root.name) or ""
    new_key = _version_core_segments(new_tag)
    best: "Path | None" = None
    best_key = None
    try:
        candidates = [
            p for p in new_root.parent.iterdir()
            if p.is_dir() and p != new_root
            and plugins_version_from_dirname(p.name)]
    except OSError:
        return None
    for p in candidates:
        tag = plugins_version_from_dirname(p.name) or ""
        key = _version_core_segments(tag)
        if key < new_key and (best_key is None or key > best_key):
            best, best_key = p, key
    return best


def _dsh_profile_bundles(payload: dict) -> list:
    """desktop package.json 的 ``dsh``→``profile``→``bundles`` 数组（验证修复
    第 1 轮 BUG-01：宿主三份 profile 实测均为嵌套形态，字面量扁平键
    ``"dsh.profile"`` 桌面版读不到、bundle 型新插件重启后不装载）。

    缺失层级按嵌套形态就地补建后返回数组本体（可变引用，调用方直接追加即
    落在 payload 内）；既有 ``bundles`` 非 list 时重建为空列表。幂等去重
    （按名不重复追加）由调用方负责。
    """
    dsh = payload.get("dsh")
    if not isinstance(dsh, dict):
        dsh = {}
        payload["dsh"] = dsh
    prof = dsh.get("profile")
    if not isinstance(prof, dict):
        prof = {}
        dsh["profile"] = prof
    bundles = prof.get("bundles")
    if not isinstance(bundles, list):
        bundles = []
        prof["bundles"] = bundles
    return bundles


def _download_and_place_plugin_root(ctx: "ApplyContext", release,
                                    new_parent: Path, expected_new_root: Path,
                                    fw_root: Path, profiles_dir: Path) -> Path:
    """下载 → sha256 校验 → 解压 staging → 就位为新版本根（update_plugins
    内联段的函数化提取：skip 门扩门放行且新根已在盘时整段可跳过，直接复用
    盘上新根注册，add-auto-register-new-plugins D3）。

    Returns: ``downloads_dir``（成功路径由调用方收尾清理）；
    解压/就位失败 raise ApplyError。
    """
    downloads_dir = Path(ctx.update_dir) / "downloads" / f"plugins-{time.strftime('%Y%m%d-%H%M%S')}"
    zip_path = download_and_verify(
        release, f"dsh-plugins-{release.tag_name}.zip", downloads_dir,
        mirror=(ctx.config.mirror if ctx.config else ""),
        proxy=(ctx.config.proxy if ctx.config else ""),
        http_get=ctx.http_get,
        download_impl=ctx.download_impl, progress=_progress_writer(ctx),
    )
    # 解压目标 = 旧插件目录同级（MUST NOT 落在框架根内——design D6 边界）；
    # old_plugins_root 已是版本根的父目录（含 dsh-plugins-<tag> 子目录）
    if _is_under(new_parent.resolve(), fw_root):
        raise ApplyError(
            "plugins",
            "插件新目录解压目标位于框架根内（违反 design D6 边界），插件更新中止",
        )
    try:
        new_root = extract_to_staging(
            zip_path,
            new_parent / f"plugins-staging-{time.strftime('%Y%m%d-%H%M%S')}")
        if new_root != expected_new_root:
            stale_sidecar = None
            if expected_new_root.exists():
                # 幂等：上次编排可能已在「就位完成、重注册失败」处中断——同名
                # 同 tag 新目录已残留在盘，直接 rename 会因目标已存在确定性
                # 失败。但逐 profile lagging 语义下残根可能已被部分 profile 的
                # 清单 link 或 node_modules 实物链引用：先 _rmtree 会把在用
                # profile 的链接目标整目录删除，就位 rename 失败即插件链接
                # 永久悬空、重启插件全失效——与下方旧根清理特意跳过
                # old_root == expected_new_root 的口径自相矛盾
                # （code-review 3cd725c16c17）。被引用时改为 rename 让位再就位：
                # 就位成功后回收让位目录，就位失败原样归还放弃本轮，消除先删
                # 后置的悬空窗口；无引用（profiles 仍链旧根的原幂等形态）才走
                # _rmtree（新内容经 sha256 强校验）。
                if _expected_root_in_use(expected_new_root, profiles_dir,
                                         ctx.framework_root):
                    stale_sidecar = new_parent / (
                        f"plugins-stale-{time.strftime('%Y%m%d-%H%M%S')}")
                    try:
                        os.rename(expected_new_root, stale_sidecar)
                    except OSError as e:
                        raise ApplyError(
                            "plugins",
                            f"插件残根让位失败（保留原目录，放弃本轮就位）: {e}",
                        ) from e
                else:
                    _rmtree(expected_new_root)
            try:
                os.rename(new_root, expected_new_root)
            except OSError as e:
                if stale_sidecar is not None:
                    # 就位失败：让位目录原样归还在用链接的目标位——归还成功
                    # 即链接恢复有效；归还失败则 expected_new_root 保持缺失
                    # （残根以 plugins-stale-* 形态滞留，不在 staging 清理
                    # glob 内，等下轮重下或人工处置），在用插件链接此刻悬空，
                    # 且本路径 raise 后不再走末尾 _dangling_plugin_links
                    # 巡检——记 WARNING 并并入错误面（plugins_error →
                    # status.detail）
                    try:
                        os.rename(stale_sidecar, expected_new_root)
                    except OSError as restore_err:
                        logger.warning(
                            "apply: 插件残根归还失败（%s 未归位 %s），"
                            "在用插件链接悬空待人工处置: %s",
                            stale_sidecar, expected_new_root, restore_err)
                        raise ApplyError(
                            "plugins",
                            f"插件新目录就位失败: {e}；残根归还亦失败，"
                            f"在用插件链接悬空待人工处置（{stale_sidecar.name}"
                            f" 未归位）",
                        ) from e
                raise ApplyError("plugins", f"插件新目录就位失败: {e}") from e
            if stale_sidecar is not None:
                _rmtree(stale_sidecar)
            # 外壳收口（code-review 7d0108d69efa，与框架边 fenix-harness-update-
            # staging-* 收口对称）：extract_to_staging 返回的内容根已 rename
            # 走，plugins-staging-<ts> 外壳滞留为空目录——仅异常分支与救援
            # 任务书人工步骤有清理面，成功路径逐轮线性累积。前缀防御：异常
            # 形态下外壳名不带此前缀即跳过，绝不误删 new_parent 本体。
            staging_shell = new_root.parent
            if staging_shell.name.startswith("plugins-staging-"):
                _rmtree(staging_shell)
    except Exception:
        # 解压/就位失败：plugins-staging-* 残留先回收再上抛（半截 staging 不在
        # recover_interrupted 接管名单内、无自愈，反复失败线性累积占盘——
        # code-review c3cb1f048bd8；本轮 downloads 暂存由编排失败收口统一回收）
        for stale in sorted(new_parent.glob("plugins-staging-*")):
            _rmtree(stale)
        raise
    return downloads_dir


def verify_plugin_exports(plugin_dir: Path) -> list:
    """逐插件核验 ``exports`` 指向文件存在；缺失路径清单返回（空=通过）。"""
    pkg_path = Path(plugin_dir) / "package.json"
    try:
        payload = json.loads(pkg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return ["package.json 不可读"]
    exports = payload.get("exports") if isinstance(payload, dict) else None
    if exports is None:
        return []
    missing = []
    base = Path(plugin_dir)

    def _walk(node):
        if isinstance(node, str):
            if node.startswith("./"):
                node = node[2:]
            if node and not node.startswith("*") and "." in node.split("/")[-1]:
                if not (base / node).exists():
                    missing.append(node)
        elif isinstance(node, dict):
            for v in node.values():
                _walk(v)
        elif isinstance(node, list):
            for v in node:
                _walk(v)

    _walk(exports)
    return missing


def _is_link_entry(child: Path) -> bool:
    """node_modules 条目是否为链接（junction / symlink 两态，跨平台）。"""
    try:
        st = os.lstat(str(child))
    except OSError:
        return False
    if getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return True
    return os.path.islink(str(child))


def _physical_plugin_roots(profiles_dir: Path) -> "dict[Path, set[str]]":
    """扫描各 profile node_modules 的**实物**链接指向（清理判定的盲区补层）。

    package.json link（清单）与 node_modules 指向（实物）可能脱节——上一轮
    pnpm install 未跑成时清单已前移而实物仍指旧根（2026-11-30 客户端
    v0.1.5 被清 → 12 链接悬空 → 桌面版重启全插件失效）。返回
    ``{实物指向的版本根: 引用它的 profile 名集合}``。
    """
    from core.self_update import plugins_version_from_dirname

    refs: "dict[Path, set[str]]" = {}
    try:
        profile_dirs = [p for p in Path(profiles_dir).iterdir() if p.is_dir()]
    except OSError:
        return refs
    for prof in profile_dirs:
        nm = prof / "node_modules"
        if not nm.is_dir():
            continue
        try:
            children = list(nm.iterdir())
        except OSError:
            continue
        for child in children:
            if not _is_link_entry(child):
                continue
            try:
                resolved = Path(os.path.realpath(str(child)))
            except OSError:
                continue
            if plugins_version_from_dirname(resolved.name):
                root = resolved
            elif plugins_version_from_dirname(resolved.parent.name):
                root = resolved.parent
            else:
                continue
            refs.setdefault(root, set()).add(prof.name)
    return refs


def _dangling_plugin_links(profiles_dir: Path) -> "list[str]":
    """收集指向不存在目标的插件链接（桌面版重启即无法加载的定时炸弹）。"""
    try:
        profile_dirs = [p for p in Path(profiles_dir).iterdir() if p.is_dir()]
    except OSError:
        return []
    out: "list[str]" = []
    for prof in profile_dirs:
        nm = prof / "node_modules"
        if not nm.is_dir():
            continue
        try:
            children = list(nm.iterdir())
        except OSError:
            continue
        for child in children:
            if not _is_link_entry(child):
                continue
            try:
                resolved = Path(os.path.realpath(str(child)))
            except OSError:
                resolved = Path(str(child))
            if not resolved.exists():
                out.append(f"{prof.name}/{child.name} → {resolved}")
    return out


def _expected_root_in_use(expected_root: Path, profiles_dir: Path,
                          framework_root: Path) -> bool:
    """探测同名同 tag 残根是否仍被任一 profile 引用（清单 link + 实物链两层）。

    逐 profile lagging 语义（caa37309d40a）下，expected_new_root 残根可能已被
    部分 profile 引用（上轮重注册 A 成功/B 失败后本轮重下同 tag）：先
    _rmtree 会把在用 profile 的链接目标整目录删除，就位 rename 失败（如
    Windows 目录被桌面版占用）即插件链接永久悬空（code-review 3cd725c16c17）。
    清单与实物两层都查——清单前移实物滞后（pnpm install 未跑成）或反向脱节
    都可能单独在场上出现（同 _physical_plugin_roots 的双层动机）。清单层复用
    _profile_fenix_links：以残根为 old_plugins_root 入参，指向残根之下的
    link 归入 rebind 桶、非空即被引用。
    """
    expected = Path(expected_root).resolve()
    try:
        profile_dirs = [p for p in Path(profiles_dir).iterdir() if p.is_dir()]
    except OSError:
        profile_dirs = []
    for prof in profile_dirs:
        if _profile_fenix_links(prof, expected, framework_root)["rebind"]:
            return True
    for root in _physical_plugin_roots(profiles_dir):
        if _is_under(Path(root), expected):
            return True
    return False


def update_plugins(ctx: ApplyContext) -> dict:
    """插件更新分支（2.6）：zip 校验 → 同级新目录 → 逐 profile 重注册 → exports 验证。

    与框架分支相互独立：本函数抛 ApplyError 只标记插件边失败，不阻断框架
    更新结果。无插件安装态（无 profiles/无 dsh-plugins-* link）→ 跳过并注明。
    目标版本恒取远端 latest（stable-only 语义，不读检查快照）。
    """
    profiles_dir = ctx.profiles_dir
    if profiles_dir is None:
        from core.dsh_session_tidy import resolve_dsh_home

        profiles_dir = resolve_dsh_home() / "profiles"
    profiles_dir = Path(profiles_dir)
    state = detect_plugins_state(profiles_dir=profiles_dir)
    if not state.get("version"):
        return {"status": "skipped",
                "detail": "未发现 dsh-plugins 插件安装态，跳过插件更新"}

    # 各 profile 的旧**版本根**（dsh-plugins-<tag> 目录）：plugin_root 可能是
    # 插件包目录（父为版本根）或版本根本身，按目录名形态归一
    from core.self_update import plugins_version_from_dirname

    old_version_roots = {}
    for name, info in (state.get("profiles") or {}).items():
        if not info.get("plugin_root"):
            continue
        p = Path(info["plugin_root"])
        if plugins_version_from_dirname(p.name):
            old_version_roots[name] = p
        else:
            old_version_roots[name] = p.parent
    if not old_version_roots:
        return {"status": "skipped", "detail": "profiles 无可解析插件根，跳过"}

    fw_root = Path(ctx.framework_root).resolve()
    parents = {root.parent for root in old_version_roots.values()}
    if len(parents) != 1:
        # 多 profile 指向不同父目录：保守取其一（单 profile 为常态；异常形态
        # 以首个 profile 的父目录为基线，其余 profile 的重注册按各自 old root 判定）
        first = next(iter(old_version_roots.values()))
        old_plugins_root = first.parent
    else:
        old_plugins_root = next(iter(parents))
    if _is_under(Path(old_plugins_root).resolve(), fw_root):
        return {
            "status": "skipped",
            "detail": (
                "插件目录位于框架根内（源码/工作树形态安装），不参与独立插件更新"
                "——随框架换装一并就位"
            ),
        }

    release = fetch_latest_release(
        PLUGINS_REPO, http_get=ctx.http_get,
        proxy=(ctx.config.proxy if ctx.config else ""))
    # 远端不新于本地即跳过（与框架边 is_newer 硬门同构）：同版重装会对在用
    # 插件根做删后重建（expected_new_root 已在盘时先 _rmtree 再 rename），
    # 正常触发只是整轮无意义的下载+全量 remove/add 重注册 churn，而 rmtree
    # 与 rename 间隙编排进程被杀会让插件根永久删除、profiles link 悬空且
    # plugins-staging-* 不在 recover_interrupted 接管名单内（无自愈）——
    # code-review 111c76f5474f
    local_version = state.get("version")
    # 跳过判定逐 profile 收紧（code-review caa37309d40a）：state["version"]
    # 是全部 profile 版本的 max——某轮重注册 A 成功/B 失败后（errors 累计
    # 统一上抛、旧根清理整体跳过），A 的 package.json 已链新 tag，下一轮
    # max 已等于远端，整体 max 判定会让插件边永久跳过、B 滞留旧版本根
    # （悬空风险存续，直到远端再前进才可能被补上）。任一已解析 profile
    # 落后即继续插件边；无滞后则整边跳过的语义不变（防同版重装对在用
    # 插件根的删后重建 churn，code-review 111c76f5474f 动机保持）。
    lagging = {
        name
        for name, info in (state.get("profiles") or {}).items()
        if info.get("version") and is_newer(release.tag_name, info["version"])
    }
    expected_new_root = Path(old_plugins_root) / f"dsh-plugins-{release.tag_name}"
    # 新发布插件自动注册开关（add-auto-register-new-plugins D6；缺省开）
    auto_register = bool(
        ctx.config.plugins_auto_register_new if ctx.config is not None else True)
    # 参与面枚举提前（skip 门扩展与注册步共用）：含 ≥1 个指向
    # dsh-plugins-<tag> 版本根的 fenix link 的非 desktop profile——
    # old_version_roots 由 detect_plugins_state 扫描产生，有值即含 fenix link。
    try:
        profile_entries = sorted(
            p for p in profiles_dir.iterdir() if p.is_dir())
    except OSError:
        profile_entries = []

    def _missing_new_plugins_for(pname: str, pdir: Path) -> "dict[str, str] | None":
        """该 profile 缺失的新发布插件（D3 差集基线回落口径）。

        基线 = profile 当前指向的版本根；该根 == 新根（已重绑/恢复形态）时
        回落盘上版本号更小的最新版本根；回落不可得（盘上无更旧根）返回
        ``None``（按旧根缺失口径跳过注明，不猜）。差集再剔除已在 profile
        依赖中的包——「缺」指尚未注册的，上轮 add 成功的本轮零 churn。
        """
        cur = old_version_roots.get(pname)
        baseline = cur
        if baseline is None or baseline == Path(expected_new_root):
            baseline = _fallback_baseline_root(expected_new_root)
        if baseline is None:
            return None
        diff = _new_plugins_for_profile(expected_new_root, baseline)
        if not diff:
            return diff
        try:
            _payload = json.loads(
                (pdir / "package.json").read_text(encoding="utf-8"))
            have = set(_payload.get("dependencies") or {})
        except (OSError, ValueError, UnicodeDecodeError):
            have = set()
        return {n: d for n, d in diff.items() if n not in have}

    def _desktop_rebind_pending() -> bool:
        """desktop 依赖已指 dsh-plugins 版本根而 node_modules 实际指向失配。"""
        from core.self_update import plugins_version_from_dirname

        pdir = profiles_dir / "desktop"
        try:
            deps = json.loads(
                (pdir / "package.json").read_text(encoding="utf-8")
            ).get("dependencies")
            if not isinstance(deps, dict):
                return False
        except (OSError, ValueError, UnicodeDecodeError, AttributeError):
            return False
        for pkg, ref in deps.items():
            if not (isinstance(ref, str) and ref.startswith("link:")):
                continue
            try:
                target = Path(ref[len("link:"):])
                resolved = (target if target.is_absolute()
                            else pdir / target).resolve()
            except (OSError, RuntimeError, ValueError):
                continue
            if not (plugins_version_from_dirname(resolved.name)
                    or plugins_version_from_dirname(resolved.parent.name)):
                continue
            if not _junction_points_at(pdir, pkg, resolved):
                return True
        return False

    desktop_detected = _desktop_rebind_pending()
    reuse_root = False
    if not lagging:
        # 整边 skip 门扩展（D3 第一道门）：无滞后**且**无 profile 缺新插件
        # （差集基线根在盘）方可整边跳过——否则「重注册后、新插件注册前
        # 中断」的恢复形态（全部 profile 已不落后）会整边被 skip，缺的新
        # 插件永远补不上。
        missing_any = False
        baseline_missing: "list[str]" = []  # 差集基线不可判（旧根缺失）的 profile
        for _p in profile_entries:
            if _p.name == "desktop" or _p.name not in old_version_roots:
                continue
            _m = _missing_new_plugins_for(_p.name, _p)
            if _m is None:
                # 基线回落不可得（profile 已指新根且盘上无更旧根）：不阻塞
                # 整边跳过（同版重装 churn 防护不变），但 detail 须注明不猜
                # （D2/D3；验证修复第 1 轮 BUG-02——原文案把基线缺失折叠为
                # 通用「已不新于远端」，可观测性缺口）
                baseline_missing.append(_p.name)
            elif _m:
                missing_any = True
        if not missing_any and not desktop_detected:
            detail = (f"本地 dsh-plugins {local_version} 已不新于远端 "
                      f"{release.tag_name}，跳过插件更新")
            if auto_register and baseline_missing:
                detail += "；" + "；".join(
                    f"{name}：旧版本根缺失，无法判定新发布插件"
                    for name in baseline_missing)
            return {"status": "skipped", "detail": detail}
        # 扩门放行且新根已在盘（上轮 sha256 已验并就位）：跳过下载/就位，
        # 直接复用盘上新根注册——同版重装会对在用插件根做删后重建（churn +
        # rmtree/rename 间隙编排被杀即插件根永久删除、无自愈，
        # code-review 111c76f5474f 防护动机在本路径同样成立）。
        reuse_root = expected_new_root.exists()
    # 解压目标 = 旧插件目录同级（MUST NOT 落在框架根内——design D6 边界）；
    # old_plugins_root 已是版本根的父目录（含 dsh-plugins-<tag> 子目录）
    new_parent = Path(old_plugins_root)
    if _is_under(new_parent.resolve(), fw_root):
        raise ApplyError(
            "plugins",
            "插件新目录解压目标位于框架根内（违反 design D6 边界），插件更新中止",
        )
    downloads_dir = None
    if not reuse_root:
        downloads_dir = _download_and_place_plugin_root(
            ctx, release, new_parent, expected_new_root, fw_root, profiles_dir)

    # 逐 profile 重注册
    rebind_detail = []
    errors = []
    rebound_profiles: "set[str]" = set()  # 成功重注册的 profile（清理保留判定）
    try:
        profile_entries = sorted(p for p in profiles_dir.iterdir() if p.is_dir())
    except OSError:
        profile_entries = []
    for pdir in profile_entries:
        pname = pdir.name
        profile_old_root = old_version_roots.get(pname, old_plugins_root)
        links = _profile_fenix_links(pdir, profile_old_root, ctx.framework_root)
        if pname == "desktop":
            if links["rebind"]:
                desktop_detected = True
            continue  # desktop profile 不自动改写（design D6）
        if pname not in lagging:
            # 已不落后（上轮重注册已成功）的 profile 不做 remove/add churn
            rebind_detail.append(
                f"{pname}: 已不落后于远端 {release.tag_name}，跳过重注册")
            continue
        if links["framework_internal"]:
            rebind_detail.append(
                f"{pname}: {len(links['framework_internal'])} 个插件 link 指向框架根内"
                "（随框架换装，跳过重注册）"
            )
        for pkg, dirname, root_form in links["rebind"]:
            # root_form（link 指向版本根本身）的重注册目标就是新版本根，
            # 与 rebind_desktop_profile 双形态处理对齐——按子目录拼接会推出
            # 新根内不存在的 dsh-plugins-<旧tag> 路径，恒报缺插件
            # （code-review 7df46d9bfa21）
            new_target = expected_new_root if root_form else expected_new_root / dirname
            if not new_target.exists():
                errors.append(f"{pname}/{pkg}: 新目录缺插件 {dirname}")
                continue
            rc, out, err = _run_dsh(ctx, ["plugin", "--profile", pname, "remove", pkg])
            if rc != 0 and "not found" not in (out + err).lower():
                errors.append(f"{pname}: remove {pkg} 失败: {(err or out).strip()}")
                continue
            rc, out, err = _run_dsh(
                ctx, ["plugin", "--profile", pname, "add", f"link:{new_target}"])
            if rc != 0:
                errors.append(f"{pname}: add {pkg} 失败: {(err or out).strip()}")
                continue
            missing = verify_plugin_exports(new_target)
            if missing:
                errors.append(f"{pname}/{pkg}: exports 指向缺失 {missing}")
            else:
                rebind_detail.append(f"{pname}/{pkg} → {new_target}")
                rebound_profiles.add(pname)
    desktop_rebind: "dict | None" = None
    if desktop_detected:
        # 自动挂接（2026-11-30 用户裁决：desktop 不应让用户手工来做）——
        # 原 design D6「编排永不改写 desktop profile」的指引降级路径废除，
        # 改为编排内自动 rebind；失败不阻断编排（独立 try/except），
        # 下次更新自动重试。挂接成功/已最新即视同已重注册（旧根清理判定放行）。
        try:
            desktop_rebind = rebind_desktop_profile(profiles_dir=profiles_dir)
        except Exception as e:  # noqa: BLE001 — 失败留痕不阻断
            desktop_rebind = {"status": "failed", "detail": str(e)}
        status = desktop_rebind.get("status")
        if status in ("success", "noop"):
            rebound_profiles.add("desktop")
            rebind_detail.append(
                f"desktop profile 自动挂接：{desktop_rebind.get('detail') or status}")
        elif status == "absent":
            rebind_detail.append("desktop profile 形态缺失，跳过自动挂接")
        else:
            rebind_detail.append(
                f"desktop profile 自动挂接未成功（{desktop_rebind.get('detail') or 'unknown'}），"
                "下次更新自动重试")
    if errors:
        raise ApplyError("plugins", "插件重注册失败：" + "；".join(errors[:5]))

    # ── 新发布插件自动注册（add-auto-register-new-plugins D3/D4/D8）──────
    # 位置：逐 profile 重注册与 desktop 挂接之后、旧根清理之前——旧根尚在
    # 才能做差集（D2）；排在清理前也保证新插件注册失败时不会因旧根已被删
    # 而让用户两头落空。附加项语义（D4）：任何失败只记录不抛——不阻断更新、
    # 不触发回滚、不影响既有 rebind_detail / errors 语义。执行面单循环逐个
    # ``dsh plugin add``，MUST 串行（install.md 勘误 C5：并发 add 对 profile
    # package.json 读-加-写回互相覆盖丢条目，D8）。
    new_registered: "list[dict]" = []
    new_failed: "list[dict]" = []
    new_detail: "list[str]" = []
    if auto_register:
        for pdir in profile_entries:
            pname = pdir.name
            # desktop 由 rebind_desktop_profile 按装配三件套补条目（D5，
            # ``dsh plugin`` CLI 对 desktop 硬性拒绝）；无 fenix link 的
            # profile 零触碰（D3）。
            if pname == "desktop" or pname not in old_version_roots:
                continue
            try:
                missing = _missing_new_plugins_for(pname, pdir)
                if missing is None:
                    new_detail.append(
                        f"{pname}：旧版本根缺失，无法判定新发布插件")
                    continue
                if not missing:
                    continue  # 无新发布插件（或已全部在 profile 依赖中）
                # missing 已剔除已在依赖中的包（闭包口径）：旧根有但用户从未
                # 注册的不在差集内（不扩权），上轮 add 成功的零 churn（D3 幂等）
                for name in sorted(missing):
                    target = expected_new_root / missing[name]
                    if not target.exists():
                        new_failed.append({
                            "profile": pname, "plugin": name,
                            "error": f"新版本根缺插件目录 {missing[name]}"})
                        continue
                    rc, out, err = _run_dsh(
                        ctx, ["plugin", "--profile", pname, "add",
                              f"link:{target}"])
                    if rc != 0:
                        new_failed.append({
                            "profile": pname, "plugin": name,
                            "error": (err or out).strip()[:300]
                            or f"dsh add 退出码 {rc}"})
                        continue
                    if not _plugin_declares_bundle(target):
                        # plain 型（插件 package.json 未声明 dsh.bundle）：
                        # add 只自动维护依赖与 bundles 数组，不写 patch 层
                        # ——必须确保 cordis.patch.yml 顶层 - insert: 条目
                        # 在场（容器键形态、按 id 去重），否则插件重启后
                        # 不装载（D3 装载面分流；bundle 型 add 即装载完整）
                        try:
                            _ensure_cordis_insert_entries(pdir, [name])
                        except OSError as e:
                            new_failed.append({
                                "profile": pname, "plugin": name,
                                "error": f"依赖已装但 cordis.patch.yml "
                                         f"写入失败: {e}"})
                            continue
                    miss_exports = verify_plugin_exports(target)
                    if miss_exports:
                        # add 已成功（profile 已含该插件）仍记 failed——
                        # 由用户决定保留或移除，结果里说清楚（D4）
                        new_failed.append({
                            "profile": pname, "plugin": name,
                            "error": f"exports 指向缺失 {miss_exports}"})
                        continue
                    new_registered.append({
                        "profile": pname, "plugin": name,
                        "target": str(target).replace(chr(92), "/")})
            except Exception as e:  # noqa: BLE001 — 附加项：失败留痕不阻断
                new_failed.append({
                    "profile": pname, "plugin": "",
                    "error": f"新插件注册步异常: {e}"})
        for item in new_registered:
            new_detail.append(
                f"新发布插件已注册：{item['profile']}/{item['plugin']}"
                f" → {item['target']}")
        for item in new_failed:
            label = (f"{item['profile']}/{item['plugin']}"
                     if item.get("plugin") else item["profile"])
            new_detail.append(f"新发布插件注册失败：{label}：{item['error']}")
        if new_registered:
            new_detail.append(
                "需重启 dsh web / 完全退出桌面版（含托盘）后加载新插件")

    # 清理旧版本根目录（新目录已就位且重注册完成；新根本体不动）。
    # 保留判定（2026-11-29 用户实测：desktop-only 客户端旧根被删、desktop
    # link 全部悬空——design D6 不改写 desktop profile，但删其引用目标同样
    # 违反边界）：仅当引用某旧根的全部 profile 均已重注册成功才清理；
    # desktop 等未重注册 profile 的引用根一律保留。
    # 实物保护（2026-11-30 客户端悬空事故的防御纵深）：即便清单判定放行，
    # 只要仍有 profile 的 node_modules 物理指向该根（清单/实物脱节形态），
    # 一律保留——删掉桌面版正在通过实链使用的目录等于复刻悬空事故。
    physical_refs = _physical_plugin_roots(profiles_dir)
    root_owners: "dict[Path, set]" = {}
    for pname, old_root in old_version_roots.items():
        root_owners.setdefault(Path(old_root), set()).add(pname)
    for old_root, owners in root_owners.items():
        if old_root == Path(expected_new_root):
            continue
        pending = owners - rebound_profiles
        if pending:
            rebind_detail.append(
                f"旧插件版本目录 {old_root.name} 保留"
                f"（仍被 {', '.join(sorted(pending))} 引用，挂接后由用户清理）")
            continue
        phys = physical_refs.get(old_root)
        if phys:
            rebind_detail.append(
                f"旧插件版本目录 {old_root.name} 保留"
                f"（{'、'.join(sorted(phys))} profile 的 node_modules 仍物理指向"
                "该根，链接重建后自动清理）")
            continue
        try:
            _rmtree(old_root)
            rebind_detail.append(f"旧插件版本目录 {old_root.name} 已清理")
        except OSError:
            rebind_detail.append(
                f"旧插件版本目录 {old_root.name} 清理失败（保留，不影响新目录生效）")
    if downloads_dir is not None and downloads_dir.exists():
        _rmtree(downloads_dir)
    seg = {"status": "success", "detail": "；".join(rebind_detail + new_detail),
           "version": release.tag_name}
    if desktop_rebind is not None:
        seg["desktop_rebind"] = desktop_rebind
    if auto_register:
        # 结果段（D7）：仅注册步执行时写入；配置关闭时不写该键（detail
        # 同样不含新插件条目——new_detail 仅在 auto_register 分支内追加）
        seg["new_plugins"] = {"registered": new_registered,
                              "failed": new_failed}
    # 悬空巡检（报告建议②：不可达即显式告警，不让问题静默潜伏到重启）
    dangling = _dangling_plugin_links(profiles_dir)
    if dangling:
        seg["dangling_links"] = dangling[:20]
        seg["detail"] = (seg["detail"] +
                         f"；警告：仍有 {len(dangling)} 条插件链接悬空"
                         "（桌面版重启将无法加载这些插件），请排查挂接/pnpm")
    return seg


def rebind_desktop_profile(profiles_dir=None, pnpm_runner=None) -> dict:
    """desktop profile 挂接（§12.4 半步的程序化等价；v0.2.25 起编排自动调用）。

    原设计（D6）为用户显式触发的手动半步；2026-11-30 用户裁决「desktop 不应
    让用户手工来做」后，编排插件边在非 desktop profile 重注册完成后自动调用
    本函数（失败不阻断，下次更新自动重试）。本函数仍只重写指向
    ``dsh-plugins-<tag>`` 版本根的 link（非 fenix 插件零触碰）；旧根本体不动
    （桌面版可能仍加载其中代码，清理交由下一轮编排的保留判定或用户手动）。

    Returns: ``{"status": "success"|"noop"|"absent"|"failed", "detail", ...}``
    """
    from core.self_update import (
        _version_core_segments,
        plugins_version_from_dirname,
    )

    if profiles_dir is None:
        from core.dsh_session_tidy import resolve_dsh_home

        profiles_dir = resolve_dsh_home() / "profiles"
    pdir = Path(profiles_dir) / "desktop"
    pkg_path = pdir / "package.json"
    try:
        payload = json.loads(pkg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {"status": "absent",
                "detail": "未发现 desktop profile（无 package.json）"}
    deps = payload.get("dependencies") if isinstance(payload, dict) else None
    if not isinstance(deps, dict):
        return {"status": "absent",
                "detail": "desktop profile package.json 无 dependencies 段"}

    # 逐 link 归类：目标（或其父）目录名符合 dsh-plugins-<tag> 即 fenix 插件
    matched = []  # (pkg, old_root, dirname, root_form)
    for pkg, ref in deps.items():
        if not (isinstance(ref, str) and ref.startswith("link:")):
            continue
        target = ref[len("link:"):]
        if not target:
            continue
        try:
            target_path = Path(target)
            if not target_path.is_absolute():
                target_path = pdir / target_path
            resolved = target_path.resolve()
        except (OSError, RuntimeError, ValueError):
            resolved = Path(target)
        if plugins_version_from_dirname(resolved.name):
            matched.append((pkg, resolved, resolved.name, True))
        elif plugins_version_from_dirname(resolved.parent.name):
            matched.append((pkg, resolved.parent, resolved.name, False))
    if not matched:
        return {"status": "absent",
                "detail": "desktop profile 无指向 dsh-plugins 版本根的插件 link"}

    # 新版本根 = 旧根同级 dsh-plugins-* 目录中版本最高者（编排已就位，
    # 无需网络）；悬空旧根（已被清理）不参与 parent 推导的用 matched 根
    parents = {root.parent for _, root, _, _ in matched if root.parent.is_dir()}
    candidates = []
    for parent in parents:
        try:
            candidates.extend(
                p for p in parent.iterdir()
                if p.is_dir() and plugins_version_from_dirname(p.name))
        except OSError:
            continue
    if not candidates:
        return {"status": "failed",
                "detail": ("未发现已就位的新版本根——请先在更新页执行一次"
                           "「一键更新」下载就位 dsh-plugins 新目录")}
    new_root = max(candidates, key=lambda p: _version_core_segments(
        plugins_version_from_dirname(p.name) or ""))

    rewritten = []
    stale_pairs = []  # deps 已正确但 node_modules 指向失配（随重建走）
    already = 0
    errors = []
    for pkg, old_root, dirname, root_form in matched:
        new_target = new_root if root_form else new_root / dirname
        if old_root == new_root:
            already += 1
            # deps 已指向最新根 ≠ node_modules 已重建（上一轮 pnpm 失败残留
            # 形态）：失配的一并纳入重建清单，否则旧根清理后 link 悬空
            tgt = new_root if root_form else new_root / dirname
            if not _junction_points_at(pdir, pkg, tgt):
                stale_pairs.append((pkg, tgt))
            continue
        if not new_target.exists():
            errors.append(f"{pkg}: 新根缺插件目录 {new_target.name}/{dirname}")
            continue
        deps[pkg] = "link:" + str(new_target.resolve()).replace("\\", "/")
        rewritten.append((pkg, new_target))
    # ── 新发布插件补条目（add-auto-register-new-plugins D5）──────────────
    # 重建链接前按同一差集口径（_new_plugins_for_profile）判定缺失的新发布
    # 插件，补进 desktop 装配三件套：bundle 型（新根内该插件 package.json
    # 声明 dsh.bundle）追加 dependencies link 与 dsh.profile.bundles 数组
    # 条目；plain 型追加 dependencies link 与 cordis.patch.yml 顶层
    # - insert: 条目（{id, name} 容器键形态；bundle 型禁入 insert——桌面版
    # 重复 insert 有双重装载风险）。已在依赖/bundles/insert 中的条目零重复
    # （幂等）；新插件条目纳入既有 pnpm 重建清单（junction 生成）。
    desktop_added: "list[tuple[str, Path]]" = []
    bundles_to_append: "list[str]" = []
    plain_to_insert: "list[str]" = []
    if matched:
        baseline = matched[0][1]  # desktop 当前指向的版本根
        if baseline == new_root:
            # 已指向最新根（上轮挂接完成、补条目前的中断形态）：回落盘上
            # 更旧最新根做差集；盘上无更旧根 → 跳过追加不报错
            baseline = _fallback_baseline_root(new_root)
        missing = None
        if baseline is not None and Path(baseline).is_dir():
            missing = _new_plugins_for_profile(new_root, baseline)
        if missing:
            for name in sorted(missing):
                if name in deps:
                    continue  # 已在依赖中（含 matched 既有插件）——幂等
                target = new_root / missing[name]
                if not target.exists():
                    continue  # 新根缺目录：跳过（附加项失败软化，下次重试）
                deps[name] = "link:" + str(target.resolve()).replace("\\", "/")
                desktop_added.append((name, target))
                if _plugin_declares_bundle(target):
                    bundles_to_append.append(name)
                else:
                    plain_to_insert.append(name)
    if desktop_added and already == len(matched):
        # desktop 已全指向最新根：不走下方普通分支的统一写盘，补条目在此落盘
        payload["dependencies"] = deps
        if bundles_to_append:
            # 嵌套 dsh→profile→bundles（宿主实测形态；验证修复第 1 轮 BUG-01）
            _bundles = _dsh_profile_bundles(payload)
            for _nm in bundles_to_append:
                if _nm not in _bundles:
                    _bundles.append(_nm)
        atomic_write_text(
            pkg_path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    if plain_to_insert:
        try:
            _ensure_cordis_insert_entries(pdir, plain_to_insert)
        except OSError:
            pass  # patch 层写失败软化：依赖已装，下次更新重试补条目

    if already == len(matched):
        # package.json 已指向最新根 ≠ node_modules 指向已重建：上一轮
        # pnpm 失败留下的「link 已改写、junction 仍指旧根」状态（2026-11-30
        # 客户端实测）若按 noop 放行旧根清理会把桌面版 link 打悬空——
        # 失配清单已由上方循环收集进 stale_pairs（此时 matched 每项均走
        # already 分支，判定与元素形态一致），直接复用不重复遍历。
        stale = stale_pairs + desktop_added
        if not stale:
            return {"status": "noop",
                    "detail": f"desktop profile 已指向最新版本根 {new_root.name}",
                    "version": plugins_version_from_dirname(new_root.name)}
        rc, out, err = _install_desktop_links(pdir, stale, pnpm_runner)
        if rc != 0:
            return {"status": "failed",
                    "detail": ("node_modules 指向失配且重建失败"
                               "（可重试挂接）: " + (err or out).strip()[:300])}
        parts = []
        if desktop_added:
            parts.append("新插件装配条目已补：" + "、".join(
                n for n, _ in desktop_added))
        if stale_pairs:
            parts.append(f"node_modules 指向已重建（{len(stale_pairs)} 个）")
        return {"status": "success",
                "detail": "；".join(parts) +
                          "（desktop profile 需完全退出桌面版含托盘后重启加载）",
                "version": plugins_version_from_dirname(new_root.name)}
    if not rewritten:
        return {"status": "failed",
                "detail": "无可挂接条目：" + "；".join(errors[:3])}

    payload["dependencies"] = deps
    if bundles_to_append:
        # bundle 型新插件追加 dsh→profile→bundles 数组条目（按名去重；
        # 嵌套形态同宿主实测——验证修复第 1 轮 BUG-01）
        _bundles = _dsh_profile_bundles(payload)
        for _nm in bundles_to_append:
            if _nm not in _bundles:
                _bundles.append(_nm)
    # 原子写收口（mkstemp + os.replace，code-review item f1f492e94afc）：
    # 进程被杀/磁盘满/断电不留半截 package.json（desktop profile 损坏则
    # detect_plugins_state 与桌面版读取全部失败）
    atomic_write_text(
        pkg_path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")

    # pnpm install 重建 junction（§4 分流第 2 步）；执行面含三级兜底
    # （PATH → 常用安装落点探测 → junction 手工重建）——制品路径客户端
    # 可能没有 pnpm，编排服务环境亦可能缺用户级 PATH（2026-11-30 客户端
    # 实测双因叠加）。
    rc, out, err = _install_desktop_links(
        pdir, rewritten + desktop_added + stale_pairs, pnpm_runner)
    if rc != 0:
        return {"status": "failed",
                "detail": ("package.json link 已改写，pnpm install 失败"
                           "（可重试挂接）: " + (err or out).strip()[:300])}

    missing_all = []
    for pkg, new_target in rewritten + desktop_added:
        missing = verify_plugin_exports(new_target)
        if missing:
            missing_all.append(f"{pkg}: exports 指向缺失 {missing}")
    if missing_all:
        return {"status": "failed",
                "detail": "挂接完成但导出校验失败：" + "；".join(missing_all[:3])}
    detail = "；".join(
        f"{pkg} → {str(target).replace(chr(92), '/')}"
        for pkg, target in rewritten)
    if errors:
        # 部分条目挂接失败不得按 success 收口（code-review 97c53b07a1dc）：
        # 否则 update_plugins 把 desktop 计入 rebound_profiles，旧根清理判定
        # pending 为空而放行——未被改写的依赖仍指旧根，旧根删除即悬空。
        # 按 failed 收口后 desktop 不计入重注册面，旧版本根按保留判定保留，
        # 失败不阻断编排、下次更新自动重试。
        return {"status": "failed",
                "version": plugins_version_from_dirname(new_root.name),
                "detail": detail + "；部分条目挂接失败：" + "；".join(errors[:3]),
                "errors": errors}
    return {"status": "success",
            "version": plugins_version_from_dirname(new_root.name),
            "detail": detail + (
                "（desktop profile 需完全退出桌面版含托盘后重启加载）"),
            "errors": errors}


# PATH 之外 pnpm 的常见安装落点（编排常以 dashboard 服务环境运行，其
# PATH 缺用户级条目——2026-11-30 客户端 desktop 挂接实测败于 pnpm 不在
# 服务进程 PATH）：独立安装器默认落点 + npm 全局 + nodejs 目录。
_PNPM_FALLBACK_CANDIDATES = (
    ("LOCALAPPDATA", "pnpm", "pnpm.exe"),
    ("APPDATA", "npm", "pnpm.cmd"),
    ("ProgramFiles", "nodejs", "pnpm.cmd"),
)


def _find_pnpm() -> "tuple[str | None, list[str]]":
    """定位 pnpm：先 PATH，再探测常用安装落点。返回 (路径|None, 已探测清单)。"""
    probed = ["PATH"]
    exe = shutil.which("pnpm")
    if exe:
        return exe, probed
    for env_key, *parts in _PNPM_FALLBACK_CANDIDATES:
        base = os.environ.get(env_key)
        if not base:
            continue
        cand = os.path.join(base, *parts)
        probed.append(cand)
        if os.path.isfile(cand):
            return cand, probed
    return None, probed


def _run_pnpm_default(args: list, cwd: str) -> "tuple[int, str, str]":
    """pnpm CLI 调用（Windows .cmd 须经 cmd /c；超时同 dsh CLI 口径）。"""
    exe, probed = _find_pnpm()
    if not exe:
        return 1, "", ("pnpm 未找到（已探测: " + "；".join(probed) + "）"
                       "——桌面版环境应自带")
    argv = ["cmd", "/c", exe, *args] if exe.lower().endswith(
        (".cmd", ".bat")) else [exe, *args]
    try:
        proc = subprocess.run(argv, capture_output=True, text=True,
                              timeout=DSH_CLI_TIMEOUT_S, cwd=cwd, check=False)
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, "", str(e)


def _remove_reparse_link(link: Path) -> None:
    """删除 junction/symlink 链接本体（不触目标内容）。

    不存在 → no-op；存在但非链接（真实目录/文件）→ OSError 拒绝。
    """
    try:
        st = os.lstat(str(link))
    except OSError:
        return
    reparse_attr = bool(getattr(st, "st_file_attributes", 0)
                        & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    if reparse_attr:
        # Windows junction（目录 reparse 点）：rmdir 只删链接本体
        os.rmdir(str(link))
    elif os.path.islink(str(link)):
        # symlink（含 symlink-to-dir，posix 与 Windows symlink）：unlink
        os.unlink(str(link))
    else:
        raise OSError(f"非链接条目，拒绝改动: {link}")


def _rebuild_link_junctions(pdir: Path, rewritten) -> "str | None":
    """pnpm 缺席兜底：按 link 重写清单重建 node_modules 指向。

    pnpm install 对 link: 依赖的实际效果即重建该指向（Windows junction /
    posix symlink）；重建后 exports 由 verify_plugin_exports 收口。
    全部成功返回 None，否则首个错误串。
    """
    for pkg, new_target in rewritten:
        link = pdir / "node_modules" / pkg
        try:
            _remove_reparse_link(link)
            link.parent.mkdir(parents=True, exist_ok=True)
            if pal.IS_WINDOWS:
                proc = subprocess.run(
                    ["cmd", "/c", "mklink", "/J", str(link), str(new_target)],
                    capture_output=True, text=True, check=False)
                if proc.returncode != 0:
                    return (f"{pkg}: mklink 失败 "
                            f"{(proc.stderr or proc.stdout).strip()[:200]}")
            else:
                os.symlink(str(new_target), str(link))
        except OSError as e:
            return f"{pkg}: {e}"
    return None


def _install_desktop_links(pdir: Path, pairs, pnpm_runner) -> "tuple[int, str, str]":
    """desktop profile 的 link 重建执行面：注入 runner 优先，否则 pnpm →
    探测落点 → junction 手工重建三级兜底（pnpm 对 link: 依赖的实际效果即
    重建该指向；重建后 exports 由 verify_plugin_exports 收口）。"""
    if pnpm_runner is not None:
        return pnpm_runner(["install"], cwd=str(pdir))
    rc, out, err = _run_pnpm_default(["install"], cwd=str(pdir))
    if rc != 0 and "pnpm 未找到" in (err or ""):
        j_err = _rebuild_link_junctions(pdir, pairs)
        if j_err is None:
            return 0, "junction-fallback", ""
        return rc, out, f"{err}；junction 兜底失败: {j_err}"
    return rc, out, err


def _junction_points_at(pdir: Path, pkg: str, expected: Path) -> bool:
    """node_modules/<pkg> 是否已指向 expected（缺失/dangling=False）。"""
    link = pdir / "node_modules" / pkg
    try:
        cur = Path(os.path.realpath(str(link)))
    except OSError:
        return False
    return cur == Path(os.path.realpath(str(expected)))


def _run_dsh(ctx: ApplyContext, args: list) -> "tuple[int, str, str]":
    """dsh CLI 调用（注入缝供测试；插件注册属进程外 CLI，无 daemon 纠缠）。"""
    if ctx.dsh_runner is not None:
        return ctx.dsh_runner(args)
    dsh = shutil.which("dsh")
    if not dsh:
        return 1, "", "dsh 未找到（不在 PATH）"
    # Windows npm shim（.cmd 入口）须 cmd /c：CreateProcess 不解析 PATHEXT
    # （同 _resolve_dsh/_run_pnpm_default 先例）
    argv = ["cmd", "/c", dsh, *args] if dsh.lower().endswith(
        (".cmd", ".bat")) else [dsh, *args]
    try:
        proc = subprocess.run(
            argv, capture_output=True, text=True,
            timeout=DSH_CLI_TIMEOUT_S, check=False,
        )
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, "", str(e)


# ── 框架更新编排（2.2–2.5 串装）──────────────────────────────────────


def apply_framework(ctx: ApplyContext) -> dict:
    """框架更新编排全链：预检 → 下载校验 → staging → 三段式换装 → 清理。

    preflight 的「目标不新于本地」按幂等跳过收口（返回 status=skipped，
    非失败——2026-11-30 用户裁决）；源码形态/在飞 run 仍为硬失败。
    """
    local = read_framework_version(ctx.framework_root)
    if local.form == FORM_SOURCE:
        raise ApplyError(
            "preflight",
            "框架为源码形态（无 VERSION 文件），不参与制品更新（请 git pull）",
        )
    # 在飞 run 预检（2.3）：存在在飞 run 拒绝执行（半自动确认后仍过此门）；
    # 预检先于任何网络交互（无网也可被在飞 run 快速拒绝）
    roots = (ctx.project_roots_fn or
             (lambda: registered_project_roots(ctx.framework_root)))()
    inflight = find_inflight_runs(roots)
    if inflight:
        sample = inflight[0]
        raise ApplyError(
            "preflight",
            f"存在在飞 run（{len(inflight)} 条，如 {sample['project'].name}:"
            f"{sample['run'].name}），拒绝换装——请等待在飞 run 完成后重试",
        )

    # 目标版本恒取远端 latest（stable-only 语义：检查后远端前进以更新后的
    # latest 为准；ctx.target/检查状态 remote_version 仅供读侧语义，不参与
    # 换装版本判定——原「解析链恒被 latest 覆盖」的死分支已收口为单一写法，
    # 行为不变）
    from core.self_update import FRAMEWORK_REPO

    release = fetch_latest_release(
        FRAMEWORK_REPO, http_get=ctx.http_get,
        proxy=(ctx.config.proxy if ctx.config else ""))
    target = release.tag_name
    if not is_newer(target, local.version):
        # 幂等跳过（2026-11-30 用户裁决）：目标已在本地 → 按「跳过换装」
        # 收口而非失败。插件边先行，可能已在本轮完成实质更新（v0.1.7→
        # v0.1.8）；框架已最新时把整轮打成 failed（红色失败卡+无关闭钮）
        # 曾恒驻更新页。源码形态/在飞 run 两类 preflight 仍是硬失败。
        # 接管的残留 staging 在此收口（code-review aa7e7c864dda）：本早退
        # 先于 recovered_staging 消费点，外壳不经成功路径/fw_error 分支任一
        # 清理通道——框架根经其他途径推进后 recover_interrupted 每轮按完整
        # 性重复接管并注记，制品量级外壳滞留占盘。前缀防御与成功路径同款；
        # _rmtree ignore_errors 吞错，清理失败不阻断 skipped 收口。
        if ctx.recovered_staging is not None:
            staging_shell = ctx.recovered_staging.parent
            if staging_shell.name.startswith("fenix-harness-update-staging-"):
                _rmtree(staging_shell)
        return {"status": "skipped", "version": local.version,
                "detail": f"目标版本 {target} 已在本地（{local.version}），"
                          "跳过换装"}
    asset = f"fenix-harness-{target}.tar.gz"
    if asset not in release.assets:
        raise ApplyError("download", f"release 缺 tar.gz 资产: {asset}")

    # staging：残留接管（幂等恢复）或新建
    staging_dir = ctx.recovered_staging
    downloads_dir = None
    if staging_dir is not None:
        # 接管前核对残留 staging 的 VERSION 与本轮 target 一致：可能是上一轮
        # （当时 latest 较旧）的残留，错版换装要到 verify-after 才被拦截并
        # 触发整轮回滚（白走一次停起服务）——不一致按「不完整」清理重下
        try:
            staged = (staging_dir / "VERSION").read_text(
                encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            # 坏编码同按 staged 空串走「清理重下」——半残制品 VERSION 含非
            # UTF-8 字节时 UnicodeDecodeError（ValueError 族）非 OSError 子类，
            # 捕面与同仓 read_framework_version（core/self_update.py）对齐
            staged = ""
        if staged != target:
            _rmtree(staging_dir.parent)
            ctx.recovered_staging = None
            staging_dir = None
    if staging_dir is None:
        ts = time.strftime("%Y%m%d-%H%M%S")
        staging_base = ctx.framework_root.parent / f"fenix-harness-update-staging-{ts}"
        downloads_dir = Path(ctx.update_dir) / "downloads" / ts
        archive = download_and_verify(
            release, asset, downloads_dir,
            mirror=(ctx.config.mirror if ctx.config else ""),
            proxy=(ctx.config.proxy if ctx.config else ""),
            http_get=ctx.http_get, download_impl=ctx.download_impl,
            progress=_progress_writer(ctx),
        )
        staging_dir = extract_to_staging(archive, staging_base)
    assert_integrity(staging_dir)
    ctx.record_stage("staging", True, f"staging 完整性断言通过: {staging_dir.name}")

    # 服务化目标枚举（停步前的真实枚举；注入缝供测试三段式不触真实 systemd）
    if ctx.injected_daemon_roots is not None or ctx.injected_dashboard is not None:
        ctx._daemon_roots = list(ctx.injected_daemon_roots or [])
        ctx._dashboard_hosted = bool(ctx.injected_dashboard)
    else:
        ctx._daemon_roots, ctx._dashboard_hosted = collect_hosted_targets(roots)
    # 未服务化场景在 swap_in_place 的 stop 阶段注明

    # 停步前二次预检：下载+校验窗口内新派发的 run 不在起始预检覆盖内
    late_inflight = find_inflight_runs(roots)
    if late_inflight:
        sample = late_inflight[0]
        raise ApplyError(
            "preflight",
            f"换装停步前复核发现新起在飞 run（{len(late_inflight)} 条，如 "
            f"{sample['project'].name}:{sample['run'].name}），拒绝换装"
            "——请等待在飞 run 完成后重试",
        )

    swap_result = swap_in_place(ctx, staging_dir)
    old_dir = swap_result["old_dir"]

    # 换装成功：VERSION 读回断言（spec：更新后 VERSION 读回为目标 tag）
    vpath = Path(ctx.framework_root) / "VERSION"
    try:
        got = vpath.read_text(encoding="utf-8").strip()
    except OSError:
        got = ""
    if got != target:
        raise ApplyError(
            "verify-after",
            f"换装后 VERSION 读回 {got!r} ≠ 目标 {target!r}（制品错位？）",
        )

    removed = cleanup_old_generations(ctx, old_dir)
    ctx.record_stage("cleanup", True,
                     f"保留一代回滚副本 {old_dir.name}" +
                     (f"，清理旧代 {removed}" if removed else ""))
    # 下载暂存清理（校验与解压均已完成，归档不再有消费方）
    if downloads_dir is not None:
        _rmtree(downloads_dir)
    # staging 外壳一并解散（code-review d6c787eb4a57）：swap ③ 把内容根
    # rename 为框架根后外壳 fenix-harness-update-staging-<ts> 滞留为空目录，下一轮
    # recover_interrupted 会按「残留 staging 不完整，已清理」误注记——接管
    # 残留路径的外壳（recovered_staging.parent）同理在此收口。前缀防御防
    # 异常注入路径误删（接管/新建两来源外壳名均带此前缀）。
    staging_shell = staging_dir.parent
    if staging_shell.name.startswith("fenix-harness-update-staging-"):
        _rmtree(staging_shell)
    return {"status": "success", "version": target, "old_dir": str(old_dir),
            "stages": list(ctx.stages)}


def is_newer(remote: str, local: str) -> bool:
    from core.self_update import compare_versions

    return compare_versions(remote, local) > 0


# ── 编排主入口（分离进程 main）────────────────────────────────────────


def run_apply_orchestration(ctx: ApplyContext) -> dict:
    """编排主链（分离进程内执行）：锁 → 幂等恢复 → 插件边 → 框架边 → 终态落盘。

    框架与插件相互独立（design D6）：单边失败不阻断另一边；两侧均失败以
    failed 收口并留存双侧原因。插件边先行（2026-11-30 用户反馈）：框架换装
    要停起服务，插件边在停机窗口前跑完，一次重启覆盖两侧。
    """
    lpath = ctx.resolved_apply_lock_path()
    lock = UpdateLock(lpath, APPLY_LOCK_STALE_S)
    if not lock.acquire():
        # 锁被占属「本次未起跑」而非「编排失败」（knowledge auto-update 互斥
        # 口径：并发第二触发者是 409 未起跑语义）：共享 status.apply 段属在飞
        # 编排，整段覆写 FAILED 会丢弃其 stages/started_at 并长时间假失败
        # 驻留（下载段无 stage 推进可达小时级）——spawn_apply 的 phase 判读
        # 还会据 failed 放行新触发、新编排再撞锁，形成误导循环。只记日志即
        # 退出，不改写共享状态面。
        logger.warning(
            "apply.lock 被占（他方编排进行中），本次编排未起跑即退出")
        return {"status": "failed", "error": "apply.lock 被占"}
    try:
        # 配置单次解析（分离进程 CLI 装配不注入 config → 此处读用户级配置）：
        # mirror 缺省通道（键缺失 → UPDATE_MIRROR_DEFAULT）由此落到 ctx.config，
        # 下载面双通道候选由其驱动——缺省镜像不能依赖调用方装配。
        if ctx.config is None:
            ctx.config = load_update_config()
        recovery_note = recover_interrupted(ctx)
        _progress_writer(ctx).finish()  # 崩溃残留的上一轮进度文件不跨轮存活
        mark_apply_phase(
            APPLY_PHASE_RUNNING,
            {"trigger": ctx.source, "started_at": _utcnow_iso(),
             "recovery": recovery_note, "stages": []},
            status_path=ctx.resolved_status_path(),
        )

        fw_result = None
        fw_error = None
        plugins_result = None
        plugins_error = None
        # 插件边先行（2026-11-30 用户实测反馈：先更新 dsh-plugins 再更新
        # 框架——框架换装要停起服务）：插件边无服务面（下载 + link 重写 +
        # pnpm install），放在停机窗口之前跑完，一次重启同时覆盖两侧；两边
        # 仍相互独立（design D6）：插件边失败不阻断框架边，框架边失败回滚也
        # 不回卷已就位的插件根。
        try:
            plugins_result = update_plugins(ctx)
        except ApplyError as e:
            plugins_error = f"[{e.stage}] {e}"
        except Exception as e:  # noqa: BLE001
            plugins_error = f"[unexpected] {e}"
        try:
            fw_result = apply_framework(ctx)
        except ApplyError as e:
            fw_error = f"[{e.stage}] {e}"
            # 换装阶段（swap/start/verify-after）失败必须回滚，且回滚对象
            # MUST 绑定本轮 swap_in_place 真实 rename 出的副本（ctx.last_swap_
            # old_dir）：cleanup_old_generations 恒保留一代上轮 .old 副本，按
            # 目录名取「最新 .old-*」会把上一代旧版本当回滚对象——当前版本根
            # 被摘成 .update-failed-*、上一代旧版恢复为框架根（静默降级），
            # 随后 recover_interrupted 无条件清理 .update-failed-* 将当前版本
            # 永久删除（code-review d88bbf6b8b80）。stop 失败时旧根尚未
            # rename、不存在本轮回滚对象（已停 unit 的恢复由 swap_in_place
            # 内部 rescue 重启承载），不在回滚阶段清单；preflight/下载/staging
            # 断言阶段本地安装零改动（spec 硬门），无回滚对象（staging 断言
            # 失败仅清理 staging）。
            round_old_dir = ctx.last_swap_old_dir
            if e.stage in ("swap", "start", "verify-after") and round_old_dir:
                try:
                    rollback_swap(ctx, round_old_dir, e.stage, str(e))
                except ApplyError as rb_err:
                    # 回滚自身失败并入统一写点（docstring 承诺「状态收口仍由
                    # 统一写点完成」——异常上穿 except 块会跳过 mark_apply_
                    # phase/append_audit，ctx.rollback_info 一并丢失）
                    fw_error = f"{fw_error}；回滚失败: [{rb_err.stage}] {rb_err}"
        except Exception as e:  # noqa: BLE001 — 编排面未知异常按 failed 收口
            fw_error = f"[unexpected] {e}"
            # 旧根已摘除（②成功绑定 last_swap_old_dir）后的非 ApplyError 异常
            # （record_stage 落盘链 OSError 等）同样使框架根滞留缺失、服务全
            # 停——绑定副本在场即尝试回滚（rollback_swap 归属校验防代际误选；
            # ③自回滚成功已清空绑定则自然跳过），回滚失败并入统一收口
            round_old_dir = ctx.last_swap_old_dir
            if round_old_dir:
                try:
                    rollback_swap(ctx, round_old_dir, "unexpected", str(e))
                except Exception as rb_err:  # noqa: BLE001 — 同并入统一写点
                    rb_stage = getattr(rb_err, "stage", "rollback")
                    fw_error = f"{fw_error}；回滚失败: [{rb_stage}] {rb_err}"
        if fw_error:
            # 框架边失败：残留 staging 清理（换装失败/断言失败场景；换装中途
            # 失败时内容已 rename 走或仍完整，回滚成功后残留 staging 无消费方）
            for stale in sorted(ctx.framework_root.parent.glob(
                    "fenix-harness-update-staging-*")):
                _rmtree(stale)
        # 终态统一回收 update/downloads 下载暂存（本轮 + 崩溃残留轮；成功与
        # 失败路径都执行——code-review 79a0e3f76b01：原仅挂失败分支，编排
        # 进程下载中途被硬杀（SIGKILL/断电）留下半截归档目录后，下一次编排
        # 成功收口则残留目录再无任何清理通道，崩溃与成功反复交替按次数线性
        # 累积占盘；两侧成功路径各自只删本轮 downloads_dir，接管不到前序崩溃
        # 轮。此时两侧编排已收口、本轮 downloads_dir 均已各自回收，盘面上仅
        # 剩崩溃残留轮；apply.lock 串行化编排，不存在并发消费方
        # （code-review c3cb1f048bd8 动机保持））
        downloads_root = Path(ctx.update_dir) / "downloads"
        if downloads_root.is_dir():
            for stale in sorted(downloads_root.iterdir()):
                _rmtree(stale)

        finished = _utcnow_iso()
        stages = list(ctx.stages)
        if fw_error and plugins_error:
            updates = {
                "trigger": ctx.source, "stages": stages,
                "error": f"框架边: {fw_error}；插件边: {plugins_error}",
                "framework_error": fw_error, "plugins_error": plugins_error,
                "failed_stage": _stage_of(fw_error),
                "framework": "failed",
            }
            if ctx.rollback_info:
                updates.update(ctx.rollback_info)
            updates["finished_at"] = finished
            _progress_writer(ctx).finish()
            mark_apply_phase(APPLY_PHASE_FAILED, updates,
                             status_path=ctx.resolved_status_path())
            result = {"status": "failed", "framework_error": fw_error,
                      "plugins_error": plugins_error}
        else:
            phase = APPLY_PHASE_SUCCESS if fw_result else APPLY_PHASE_FAILED
            updates = {
                "trigger": ctx.source, "stages": stages,
            }
            if fw_result:
                updates.update({
                    "version": fw_result.get("version"),
                    "old_dir": fw_result.get("old_dir"),
                    # 换装执行=success；目标已在本地=skipped（幂等跳过，
                    # 2026-11-30 用户裁决：插件边有更新即整轮成功）
                    "framework": fw_result.get("status", "success"),
                })
            else:
                updates.update({"error": fw_error, "framework": "failed",
                                "failed_stage": _stage_of(fw_error)})
            if ctx.rollback_info:
                updates.update(ctx.rollback_info)
            if plugins_result:
                updates["plugins"] = plugins_result
            else:
                updates["plugins_error"] = plugins_error
            updates["finished_at"] = finished
            _progress_writer(ctx).finish()
            mark_apply_phase(phase, updates,
                             status_path=ctx.resolved_status_path())
            result = {"status": "success" if fw_result else "failed",
                      "framework": fw_result, "plugins": plugins_result,
                      "framework_error": fw_error, "plugins_error": plugins_error}
        append_audit({
            "kind": "apply", "source": ctx.source, "ts": finished,
            "result": result.get("status"),
            "framework_error": fw_error, "plugins_error": plugins_error,
            "stages": [s.get("stage") for s in stages],
        }, ctx.resolved_audits_path())
        # 救援兜底（2026-11-30 客户端停摆事件）：failed 收口面（swap 败且
        # dashboard 已停的场景，编排进程此刻仍活着）派全权运维 agent 接管
        # 完成这次更新——门禁/频控/守卫在 maybe_spawn_rescue 内；成功面清零
        # 救援计数。任何异常不得影响编排收口。
        try:
            from core.self_update_rescue import maybe_spawn_rescue, note_apply_success

            if result.get("status") == "success":
                note_apply_success(update_dir=ctx.update_dir)
            else:
                maybe_spawn_rescue(
                    framework_root=ctx.framework_root,
                    status_path=ctx.resolved_status_path(),
                    update_dir=ctx.update_dir)
        except Exception:  # noqa: BLE001 — 兜底通道永不影响编排收口
            logger.warning("update rescue hook failed", exc_info=True)
        return result
    finally:
        lock.release()


def _stage_of(error: str) -> str:
    if error.startswith("[") and "]" in error:
        return error[1:error.index("]")]
    return "unknown"


def build_context_from_args(args) -> ApplyContext:
    """CLI 参数 → ApplyContext（分离进程入口装配）。"""
    return ApplyContext(
        framework_root=Path(args.framework_root).resolve(),
        source=args.source,
    )


def main(argv: Optional[list] = None) -> int:
    """分离编排进程入口（``python -m core.self_update_apply``）。"""
    parser = argparse.ArgumentParser(description="Fenix Harness 更新应用编排（分离进程）")
    parser.add_argument("--framework-root", required=True)
    parser.add_argument("--source", default="manual")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    ctx = build_context_from_args(args)
    try:
        result = run_apply_orchestration(ctx)
    except Exception as e:  # noqa: BLE001 — 分离进程顶层兜底：状态必须收口
        logger.exception("apply orchestration crashed")
        try:
            mark_apply_phase(
                APPLY_PHASE_FAILED,
                {"trigger": ctx.source, "error": f"编排进程崩溃: {e}",
                 "finished_at": _utcnow_iso()},
                status_path=ctx.resolved_status_path(),
            )
        except Exception:  # noqa: BLE001
            pass
        return 1
    return 0 if result.get("status") == "success" else 1


if __name__ == "__main__":
    sys.exit(main())
