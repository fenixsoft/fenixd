# -*- coding: utf-8 -*-
"""自更新救援 agent（2026-11-30 客户端停摆事件的兜底通道）。

机械编排的死亡面无法被它自己收口（swap 败时 dashboard 已停、编排被树杀
时无人收尾、status 卡 running 时通道楔死）——本模块把「继续完成这次更新」
交给一个全权运维 agent（dsh headless，danger-full-access）：

- 注入自包含修复任务书（取证 → 停游离服务树（.fenix/stop 旗标通道）→
  父目录 cwd 直调编排入口完成换装 → 删旗标自动拉起 → 起 dashboard →
  desktop-rebind → 清理 → 终验），全部口径来自 2026-11-30 客户端实测
  修复报告（fenixd-update-stall-repair-20261130.md）。
- 触发面两处：①编排 failed 收口点（swap 败且 dashboard 已停的场景，
  编排进程此刻仍存活可派生）；②dashboard 常驻扫描线程（编排被杀/status
  卡死、以及 dashboard 被 NSSM 重启后的补扫）。
- 状态守卫防风暴：update/rescue-state.json 记最近派生时间与次数——
  MIN_INTERVAL（默认 6h）内不重复派生、每自然日最多 MAX_PER_DAY 次
  （按自然日分桶，跨日重置当日桶；非 24h 滚动窗口）、
  apply 成功即清零计数。
- dsh CLI 缺失时降级：任务书仍落盘（rescue-task-*.md），日志留痕，不抛错。

门禁总口径：update.enabled 关闭（用户关掉自动检查开关）时整体不派生；
phase=failed 但本地已是远端版本（用户手工解过）、框架为源码形态
（form=source，制品换装结构性不适用）、或 failed_stage 不属机械死亡
白名单（RESCUE_FAILED_STAGES——本地零改动失败重派全权 agent 无益）
时不再派生。
"""
from __future__ import annotations

import json
import logging
import os
import shlex
import shutil
import time
from pathlib import Path
from typing import Optional

from core.fs_utils import atomic_write_text
from core.platform import api as pal
from core.self_update import (
    FORM_SOURCE,
    UPDATE_DIR,
    UpdateLock,
    latest_activity_ts,
    load_update_config,
    read_status,
)
from core.timelib import now_utc

logger = logging.getLogger("fenixd.self_update_rescue")

# 派生频控与判定阈值
RESCUE_MIN_INTERVAL_S = 6 * 3600      # 同一轮事故不重复派生
RESCUE_MAX_PER_DAY = 3                # 每自然日硬顶（跨日重置当日桶，非 24h 滚动窗口）
RESCUE_STALL_S = 3600                 # running/queued 停滞判定（1h 无推进）
# failed 收口派生白名单（code-review 30219811b439）：仅机械死亡阶段（swap/
# start/verify-after 失败、未知异常）本地安装可能已实质改动，全权救援 agent
# 才有活可干；preflight（在飞 run 门拒绝）、download/verify/staging/stop 等
# 本地零改动失败只保留 failed 状态——重派只会重演同一失败，preflight 在飞
# run 场景救援停树还会打断在飞验证 run
RESCUE_FAILED_STAGES = frozenset(
    {"swap", "start", "verify-after", "unexpected"})
RESCUE_SCAN_INTERVAL_S = 900          # dashboard 常驻扫描周期（15min）
RESCUE_ENV_DISABLE = "FENIX_RESCUE_DISABLE"  # 测试/受控环境总开关

RESCUE_STATE_NAME = "rescue-state.json"
RESCUE_LOCK_NAME = "rescue.lock"   # 判定→派生→记账段跨进程互斥（UpdateLock 同款 O_EXCL）
RESCUE_LOCK_STALE_S = 600          # 段内无长等待；陈锁=持锁进程已死（编排失败收口点/扫描线程双触发面）
RESCUE_TASK_KEEP = 10              # rescue-task-*.md 保留上限（降级路径每扫描周期落一份，防线性累积）
RESCUE_DISABLE_REASON = "skipped"


# ── 判定 ─────────────────────────────────────────────────────────────

def _read_updates_seg(st: Optional[dict]) -> dict:
    """updates 段双形态兼容判读（单源：_update_pending/build_rescue_task）。

    status.json 实际由 update_status/_merge_status 以扁平顶层键
    （framework/plugins/apply）写入，无任何写方产出嵌套 updates 段——
    嵌套键存在且为 dict 时优先（防御写方未来收拢），updates 键整体缺失
    （扁平形态常态）则回退顶层段。判读口径同 self_update.refresh_live_
    versions（v0.2.21 修复的同款 fixture-shape 失配）。非 dict 快照返回
    {}。
    """
    if not isinstance(st, dict):
        return {}
    nested = st.get("updates")
    return nested if isinstance(nested, dict) else st


def _update_pending(st: dict) -> bool:
    """快照口径「还有更新未落」：框架本地≠远端，或插件边可更新。

    updates 段经 _read_updates_seg 双形态兼容判读，fw/pl 按扁平段判定；
    快照整体缺失（非 dict）宁可信有更新（漏救代价 > 误派，误派另有
    频控+跨进程锁兜底）。
    """
    if not isinstance(st, dict):
        return True  # 快照缺失宁可信有更新
    updates = _read_updates_seg(st)
    fw = updates.get("framework")
    if isinstance(fw, dict) and fw.get("remote_version") \
            and fw.get("local_version") \
            and fw["local_version"] != fw["remote_version"]:
        return True
    if isinstance(fw, dict) and not fw.get("local_version"):
        return True  # 本地版本不可判定（老安装）→ 视为待更新
    pl = updates.get("plugins")
    if isinstance(pl, dict) and pl.get("update_available"):
        return True
    return False


def needs_rescue(st) -> Optional[dict]:
    """status 快照 → 是否需要救援（返回原因 dict / None）。

    failed 分支按 failed_stage 白名单收窄（RESCUE_FAILED_STAGES）：仅
    机械死亡阶段派生全权 agent；本地零改动失败（preflight/download/
    verify/staging/stop 等）只保留 failed 状态。
    """
    if not isinstance(st, dict):
        return None
    apply_seg = st.get("apply")
    if not isinstance(apply_seg, dict):
        return None
    phase = apply_seg.get("phase")
    if phase == "failed":
        # 源码形态（检查快照 framework.form=source，写侧 _check_framework）
        # 下制品换装结构性不适用（apply preflight 即硬失败，重派全权救援
        # agent 只会重演同一失败，频控只能节流无法终局终止）：视为「无事
        # 可做」不派生并留痕（code-review e4eac33f1c29）。判定取检查快照
        # 而非现场 read_framework_version——swap 败且回滚失败（本通道的
        # 核心救援面）时框架根正缺 VERSION，现场读会被 OSError 误判成
        # source 恰好漏救；快照无 form 字段的老安装保持原「视为待更新」
        # 口径不变。
        fw = _read_updates_seg(st).get("framework")
        if isinstance(fw, dict) and fw.get("form") == FORM_SOURCE:
            logger.info("rescue skipped: framework form=source "
                        "(artifact swap not applicable)")
            return None
        if not _update_pending(st):
            return None  # 已是最新（用户手工解过）→ 无事可做
        stage = apply_seg.get("failed_stage") or ""
        if stage not in RESCUE_FAILED_STAGES:
            # 本地零改动失败（preflight/download/verify/staging/stop 等）：
            # 重派全权救援 agent 无活可干，preflight 在飞 run 门被拒的场景
            # 救援停树还会打断在飞验证 run——只保留 failed 状态不派生
            # （code-review 30219811b439）
            logger.info("rescue skipped: failed_stage=%r not in mechanical-"
                        "death whitelist", stage)
            return None
        return {"reason": "apply-failed",
                "phase": phase,
                "failed_stage": stage,
                "error": str(apply_seg.get("error") or "")[:300]}
    if phase in ("queued", "running"):
        ts = latest_activity_ts(apply_seg)
        if ts is None:
            return None
        if time.time() - ts > RESCUE_STALL_S:
            return {"reason": f"apply-stalled ({phase}, >{RESCUE_STALL_S}s 无推进)",
                    "phase": phase,
                    "failed_stage": "",
                    "error": ""}
    return None


def _failed_gates_veto(st) -> bool:
    """reason_hint 路径复算 needs_rescue 内两道结构门（form=source 豁免
    与 failed_stage 白名单）。

    门禁总口径（模块 docstring）对一切触发面成立：快照 apply 呈 failed
    且框架为源码形态（制品换装结构性不适用）或 failed_stage 不属机械
    死亡白名单（本地零改动失败重派无益）时不派生——reason_hint 只替代
    needs_rescue 的「是否需要救援」判定，不豁免结构门（code-review
    3fe28b312e69）。判定口径与 needs_rescue failed 分支逐句同源；非
    failed 快照（running 停滞等）两门不适用，快照不可判读（非 dict）时
    沿用 reason_hint 调用方判断不拦。"""
    if not isinstance(st, dict):
        return False
    apply_seg = st.get("apply")
    if not isinstance(apply_seg, dict) or apply_seg.get("phase") != "failed":
        return False
    fw = _read_updates_seg(st).get("framework")
    if isinstance(fw, dict) and fw.get("form") == FORM_SOURCE:
        return True
    return (apply_seg.get("failed_stage") or "") not in RESCUE_FAILED_STAGES


# ── 状态守卫 ─────────────────────────────────────────────────────────

def _state_path(update_dir: Path) -> Path:
    return Path(update_dir) / RESCUE_STATE_NAME


def load_rescue_state(update_dir: Path) -> dict:
    try:
        raw = json.loads(_state_path(update_dir).read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def save_rescue_state(update_dir: Path, state: dict) -> None:
    # 原子写收口（fs_utils mkstemp + os.replace，code-review 9861967a256e）：
    # 进程中途被杀不留半截 JSON——半截态会让下次 load 解析失败清零
    # attempts/last_rescue_ts，RESCUE_MIN_INTERVAL_S/RESCUE_MAX_PER_DAY 频控随之失效
    try:
        atomic_write_text(_state_path(update_dir),
                          json.dumps(state, ensure_ascii=False, indent=1))
    except OSError:
        logger.warning("rescue state save failed", exc_info=True)


def note_apply_success(update_dir: Path = UPDATE_DIR) -> None:
    """apply 成功 → 清零计数（救援任务确实完成了它的活）。"""
    state = load_rescue_state(update_dir)
    if state.get("attempts"):
        state["attempts"] = 0
        state["cleared_at"] = now_utc().isoformat()
        save_rescue_state(update_dir, state)


def should_run_rescue(update_dir: Path, now: Optional[float] = None) -> Optional[str]:
    """频控守卫：返回放行原因 None=可跑；str=跳过原因。"""
    state = load_rescue_state(update_dir)
    now = now if now is not None else time.time()
    last = state.get("last_rescue_ts")
    if isinstance(last, (int, float)) and now - last < RESCUE_MIN_INTERVAL_S:
        return f"recent rescue {int(now - last)}s ago (<{RESCUE_MIN_INTERVAL_S}s)"
    # 每自然日上限计数：按自然日粗分桶，跨日即重置当日桶
    # （非 24h 滚动窗口——最坏跨午夜前后合计可放行 2×上限次）
    day = time.strftime("%Y%m%d", time.localtime(now))
    attempts_day = state.get("attempts_day")
    attempts = state.get("attempts", 0)
    if attempts_day == day and isinstance(attempts, int) \
            and attempts >= RESCUE_MAX_PER_DAY:
        return f"daily cap reached ({RESCUE_MAX_PER_DAY})"
    return None


def record_rescue(update_dir: Path, now: Optional[float] = None) -> None:
    state = load_rescue_state(update_dir)
    now = now if now is not None else time.time()
    day = time.strftime("%Y%m%d", time.localtime(now))
    attempts_day = state.get("attempts_day")
    attempts = state.get("attempts", 0)
    if attempts_day != day or not isinstance(attempts, int):
        attempts = 0
    state.update({
        "last_rescue_ts": now,
        "last_rescue_at": now_utc().isoformat(),
        "attempts": attempts + 1,
        "attempts_day": day,
    })
    save_rescue_state(update_dir, state)


# ── 任务书 ───────────────────────────────────────────────────────────

def build_rescue_task(root: Path, reason: dict, st: Optional[dict]) -> str:
    """自包含修复任务书（口径=2026-11-30 客户端实测修复报告）。"""
    root_s = str(Path(root))
    parent_s = str(Path(root).parent)
    # updates 段经 _read_updates_seg 双形态兼容判读（同 _update_pending
    # 单源口径，code-review 78adbdb9df9b 的逐层 isinstance 防御由 helper
    # 内的 isinstance 校验承担）：status.json 为扁平结构（无嵌套 updates
    # 段），直取 st["updates"] 会在扁平快照上落空 → 本地/远端版本恒「未知」
    fw = _read_updates_seg(st).get("framework")
    if not isinstance(fw, dict):
        fw = {}
    local = fw.get("local_version") or "未知"
    remote = fw.get("remote_version") or "未知（可执行 check 获取）"
    failed_stage = reason.get("failed_stage") or "未知"
    err = reason.get("error") or ""
    # 承载与排查段按平台分支（code-review b2b02ba21d68）：Windows=NSSM/
    # Get-CimInstance/UAC 口径，POSIX=systemd unit/journalctl/sudo 口径
    # （unit 命名、stop 旗标退出码不拉回与 systemctl stop --no-block 语义
    # 同 core/systemd_hosting 事实）。派生面本身跨平台（spawn_rescue_agent
    # 含 POSIX launcher 分支），任务书不得写死单一平台口径误导破坏性操作。
    if pal.IS_WINDOWS:
        manual_note = "唯一需要人工的是 UAC 提权弹窗（会自动弹出，请提示在场的用户批准）"
        ledger = "%USERPROFILE%\\.fenix\\update\\status.json"
        hosting_facts = (
            "- 本机为 Windows，dashboard 与各项目 daemon 由 NSSM 服务承载"
            "（LocalSystem）：\n"
            "  fenix-dashboard（dashboard 后端）+ fenix-harness-<项目>-<hash>"
            "（每项目一个）。\n"
            "- 陷阱：项目可能未注册进 dashboard registry（编排盲区）——僵尸服务树是\n"
            "  旧根目录被占用（rename WinError 32）的常见元凶。")
        forensics = (
            "1. **取证**：读 status.json apply 段确认卡点；"
            "`Get-CimInstance Win32_Process`\n"
            "   列 python 进程树；对照各项目 "
            "`<root>\\.fenix\\supervisor_runtime.json` /\n"
            "   daemon_runtime.json 的 pid 找出占根的游离树（含 registry 外项目）。")
        stop_tree = (
            "2. **停游离树（无提权通道）**：对每个占根项目写 "
            "`<root>\\.fenix\\stop` 旗标\n"
            "   → supervisor 会 TERM 其 daemon 并退出、NSSM 重启循环里"
            "见旗标即不再拉起\n"
            "   → 轮询确认相关 python/nssm 进程全部退出（约 1 分钟）。")
        # 路径引号/转义（code-review 949a3dae269c）：Windows 常见带空格框架
        # 根（C:\Users\John Doe\...）无引号即 cd 错目录、python -c 收错参数；
        # root 经 argv[1] 传入（双引号包裹）替代拼进 r'' 字面量——路径含
        # 单引号时后者直接语法错误
        cd_cmd = f'cd /d "{parent_s}"'
        root_arg = f'"{root_s}"'
        cli_apply = "python bin\\fenix_update.py apply"
        relaunch = (
            "5. **自动拉起各 daemon**：删除第 2 步写的全部 .fenix\\stop 旗标 → NSSM 重启\n"
            "   循环里的 supervisor 自动拉起新 daemon"
            "（daemon_runtime.json 出现新 pid）。")
        restart_dashboard = (
            "6. **恢复 dashboard 服务**：`nssm start fenix-dashboard`（需要提权时用\n"
            "   `Start-Process -FilePath C:\\tools\\nssm\\nssm.exe -ArgumentList "
            "'start','fenix-dashboard' -Verb RunAs -Wait`，\n"
            "   会弹 UAC，请用户批准）→ 验证 http://127.0.0.1:8787 返回 HTTP 200。")
        curl_cli = "curl.exe"
        final_check = (
            "9. **终验**：`python bin\\fenix_update.py check` 框架与插件均「已是最新」；\n"
            "   daemon 与 dashboard 服务均 RUNNING。")
        result_path = "%USERPROFILE%\\.fenix\\update\\rescue-result.md"
        obstacle_example = "如 UAC 长时间无人批准"
    else:
        manual_note = ("systemctl/journalctl 操作可能需要 root 权限"
                       "（无权限时加 sudo，不要挂起等待交互输入）")
        ledger = "~/.fenix/update/status.json"
        hosting_facts = (
            "- 本机为 POSIX（Linux/macOS），dashboard 与各项目 daemon 由"
            " systemd unit 承载：\n"
            "  fenix-dashboard.service（dashboard 后端）+ fenix-harness-<项目名>.service"
            "（每项目一条，\n"
            "  Restart=on-failure 异常退出自动拉回）。\n"
            "- 陷阱：项目可能未注册进 dashboard registry（编排盲区）——僵尸服务树是\n"
            "  旧根目录被占用（rename 失败）的常见元凶。")
        forensics = (
            "1. **取证**：读 status.json apply 段确认卡点；"
            "`ps -ef --forest`（或 `pstree -ap <pid>`）\n"
            "   列 python 进程树；`journalctl -u fenix-dashboard.service -n 200` "
            "看最近日志；\n"
            "   对照各项目 `<root>/.fenix/supervisor_runtime.json` /\n"
            "   daemon_runtime.json 的 pid 找出占根的游离树（含 registry 外项目）。")
        stop_tree = (
            "2. **停游离树**：对每个占根项目写 `<root>/.fenix/stop` 旗标"
            " → supervisor 会\n"
            "   TERM 其 daemon 并退出（旗标退出码 0 在 Restart=on-failure 下"
            "不被拉回）\n"
            "   → 轮询确认相关 python 进程全部退出（约 1 分钟）；unit 仍 active 的可\n"
            "   `systemctl stop fenix-harness-<项目名>.service --no-block` 补停。")
        cd_cmd = f"cd {shlex.quote(parent_s)}"
        root_arg = shlex.quote(root_s)
        cli_apply = "python3 bin/fenix_update.py apply"
        relaunch = (
            "5. **自动拉起各 daemon**：删除第 2 步写的全部 .fenix/stop 旗标 → 逐项目\n"
            "   `systemctl start fenix-harness-<项目名>.service` 拉起（旗标退出后 unit 已"
            " inactive\n"
            "   不会自拉）→ 确认 daemon_runtime.json 出现新 pid。")
        restart_dashboard = (
            "6. **恢复 dashboard 服务**：`systemctl start fenix-dashboard.service`"
            "（需要\n"
            "   root 时加 sudo；看日志用 `journalctl -u fenix-dashboard.service`）\n"
            "   → 验证 http://127.0.0.1:8787 返回 HTTP 200。")
        curl_cli = "curl"
        final_check = (
            "9. **终验**：`python3 bin/fenix_update.py check` 框架与插件均「已是最新」；\n"
            "   daemon 与 dashboard unit 均 active（`systemctl is-active` 逐条确认）。")
        result_path = "~/.fenix/update/rescue-result.md"
        obstacle_example = "如 sudo 长时间无法获得授权"
    return f"""你是 Fenix Harness 框架的自动更新救援 agent，已被授予完整权限（danger-full-access）。
一次机械自动更新出现故障（reason={reason.get('reason')}，failed_stage={failed_stage}），
请全权接管并完成这次更新。不要询问，直接执行；{manual_note}。

## 已知事实
- 框架根: {root_s}
- 本地版本: {local}　远端版本: {remote}
- 失败阶段/错误: {failed_stage} {err}
- 状态台账: {ledger}（apply 段=编排状态；audits.jsonl=历史）
{hosting_facts}

## 修复步骤（按序，逐步验证）
{forensics}
{stop_tree}
3. **判断换装是否已发生**：读框架根 VERSION。若已等于远端版本 → 跳到第 5 步；
   否则继续。
4. **完成换装（绕开 cwd 自锁）**：工作目录必须是框架根的父目录（{parent_s}），
   直调编排入口：
   ```
   {cd_cmd}
   python -c "import sys; root=sys.argv[1]; sys.path.insert(0, root); from core.self_update_apply import main; raise SystemExit(main(['--framework-root', root, '--source', 'rescue']))" {root_arg}
   ```
   成功判据：EXIT=0，status.json apply.phase=success、VERSION=远端版本。
   （本机框架 ≥v0.2.7 时 `{cli_apply}` 亦可。）
{relaunch}
{restart_dashboard}
7. **desktop profile 断链修复**（若检查发现 link 悬空或版本落后）：
   `{curl_cli} -s -X POST http://127.0.0.1:8787/api/update/desktop-rebind`；
   返回 500 但可能已成功——复测应回 noop/success。
8. **清理**：删除框架根父目录下的 fenix-harness-update-staging-*、plugins-staging-*
   空目录与已无任何 profile 引用的孤儿 dsh-plugins-旧版本目录
   （.old-* 回滚副本一律保留）。
{final_check}

## 收尾（必须）
把结果摘要（做了什么/终态/遗留）写入 {result_path}，
然后用一段话总结收尾。遇到无法跨越的障碍（{obstacle_example}），如实写入
结果文件并停止，不要反复重试同一动作。
"""


# ── 派生 ─────────────────────────────────────────────────────────────

def _resolve_dsh() -> Optional[list]:
    """dsh CLI 命令行（Windows npm shim 需经 cmd /c）。"""
    dsh = shutil.which("dsh")
    if not dsh:
        return None
    if pal.IS_WINDOWS:
        return ["cmd", "/c", dsh]
    return [dsh]


# launcher 公共骨架单源（code-review 957f5673a653）：两平台仅 Popen 收尾
# kwargs 不同（差异段见 _rescue_launcher_code），env 变量名与句柄重定向等
# 其余部分不再两处复制，漏改即平台行为漂移。
_LAUNCHER_SKELETON = (
    "import os, subprocess, sys; "
    "cwd = os.environ.pop('FENIX_RESCUE_CWD', None); "
    "task = os.environ.pop('FENIX_RESCUE_TASK', ''); "
    "log = os.environ.pop('FENIX_RESCUE_LOG', ''); "
    "fin = open(task, 'rb') if task else subprocess.DEVNULL; "
    "fout = open(log, 'ab') if log else subprocess.DEVNULL; "
    "subprocess.Popen(sys.argv[1:], cwd=cwd, env=os.environ, stdin=fin, "
    "stdout=fout, stderr=subprocess.STDOUT, ")


def _rescue_launcher_code() -> str:
    """dsh 救援 launcher 全文 = 公共骨架 + 平台差异段。

    Windows：stdin/stdout 重定向句柄须 close_fds=False 传给子进程；
    BREAKAWAY 使 dsh 脱离 launcher 的 job（KILL_ON_JOB_CLOSE 不可达）。
    POSIX：start_new_session 脱会话（同 spawn_apply 断树纪律）。
    """
    popen_tail = ("close_fds=False, creationflags=0x00000008 | 0x00000200 "
                  "| 0x08000000 | 0x01000000" if pal.IS_WINDOWS
                  else "start_new_session=True")
    return _LAUNCHER_SKELETON + popen_tail + "); os._exit(0)"


def _prune_rescue_task_files(update_dir: Path,
                             keep: int = RESCUE_TASK_KEEP) -> None:
    """rescue-task-*.md 按数量保留上限清理（code-review 991d91618c80）：
    降级路径（dsh 缺失未派成）曾每扫描周期落一份时间戳命名的任务书且无
    清理面，update 目录线性累积。文件名 %Y%m%d-%H%M%S 字典序=时间序，
    保留最新 keep 份；尽力而为不抛（清理失败不拦派生主链路）。
    """
    try:
        tasks = sorted(update_dir.glob("rescue-task-*.md"))
    except OSError:
        return
    for stale in tasks[:max(0, len(tasks) - keep)]:
        try:
            stale.unlink()
        except OSError:
            pass


def spawn_rescue_agent(root: Path, reason: dict, st: Optional[dict],
                       update_dir: Path = UPDATE_DIR) -> dict:
    """写任务书 → 经断树 launcher 全权派生 dsh headless 救援 agent。

    返回 {"ok": True, "task_path", "log_path", "pid"?} 或
    {"ok": False, "error", "task_path"?}。launcher 形态与 spawn_apply
    同源（DETACHED|NEW_GROUP|NO_WINDOW|BREAKAWAY_FROM_JOB）——救援进程
    必须能熬过触发方（dashboard/编排）的退出与 NSSM 树杀。
    """
    root = Path(root)
    update_dir = Path(update_dir)
    update_dir.mkdir(parents=True, exist_ok=True)
    ts = time.strftime("%Y%m%d-%H%M%S")
    task_path = update_dir / f"rescue-task-{ts}.md"
    log_path = update_dir / f"rescue-{ts}.log"
    task_text = build_rescue_task(root, reason, st)
    try:
        # 原子写收口（同 save_rescue_state 口径，fs_utils mkstemp +
        # os.replace）：编排/dashboard 进程在写入中途被杀（正是本模块兜底
        # 的树杀场景）不留半截任务书——半截文件经 launcher 以 stdin 喂给
        # 全权救援 agent 即截断的修复步骤指令
        atomic_write_text(task_path, task_text)
    except OSError as e:
        return {"ok": False, "error": f"任务书写入失败: {e}"}
    _prune_rescue_task_files(update_dir)

    cmd = _resolve_dsh()
    if cmd is None:
        logger.warning("dsh CLI not found; rescue task written to %s", task_path)
        return {"ok": False, "error": "dsh CLI 未安装，任务书已落盘可人工执行",
                "task_path": str(task_path)}
    cmd = [*cmd, "headless", "--permission-mode", "danger-full-access",
           "--approval-policy", "never", "-"]

    env = dict(os.environ)
    env["FENIX_RESCUE_CWD"] = str(root.parent)
    env["FENIX_RESCUE_TASK"] = str(task_path)
    env["FENIX_RESCUE_LOG"] = str(log_path)
    launcher_cmd = [sys_executable(), "-c", _rescue_launcher_code(), *cmd]
    try:
        proc = pal.spawn_detached(launcher_cmd, cwd=str(root.parent), env=env)
    except Exception as e:  # noqa: BLE001 — 派生失败不抛，降级留任务书
        return {"ok": False, "error": f"救援 agent 拉起失败: {e}",
                "task_path": str(task_path)}
    logger.warning("rescue agent spawned (pid=%s, task=%s, log=%s, reason=%s)",
                   getattr(proc, "pid", None), task_path, log_path,
                   reason.get("reason"))
    return {"ok": True, "task_path": str(task_path), "log_path": str(log_path),
            "pid": getattr(proc, "pid", None)}


def sys_executable() -> str:
    import sys
    return sys.executable or "python"


def maybe_spawn_rescue(*, framework_root=None, status_path=None,
                       update_dir: Path = UPDATE_DIR,
                       reason_hint: Optional[dict] = None) -> Optional[dict]:
    """总门禁 + 派生（编排收口点与 dashboard 扫描线程共用）。

    返回派生结果 dict；None=未派生（无故障/已禁用/总开关/内部兜底）。
    注意：频控命中与跨进程锁被他方持有时返回非 None 的
    {"skipped": <原因>} 字典而非 None——调用方判定「未派生」不能只看
    is None，须同时识别 skipped 键。reason_hint 只替代 needs_rescue 的
    「是否需要救援」判定，form=source 豁免与 failed_stage 白名单两道
    结构门仍按快照复算（_failed_gates_veto，门禁总口径单源不随触发面
    分叉）。永不抛。
    """
    try:
        if os.environ.get(RESCUE_ENV_DISABLE):
            return None
        root = Path(framework_root) if framework_root else _default_root()
        update_dir = Path(update_dir)
        try:
            cfg = load_update_config()
            if not cfg.enabled:
                return None  # 用户关掉自动检查 → 救援（自动面）一并停
        except Exception:  # noqa: BLE001 — 配置损坏不拦救援（默认启用）
            pass
        st = read_status(Path(status_path) if status_path else None)
        reason = reason_hint or needs_rescue(st)
        if reason is None:
            return None
        if _failed_gates_veto(st):
            # 门禁总口径单源（code-review 3fe28b312e69）：reason_hint 不豁免
            # needs_rescue 内两道结构门——快照呈 failed 且 form=source /
            # failed_stage 出机械死亡白名单时同样不派生（reason=None 路径
            # 已在 needs_rescue failed 分支内判定，此处只兜 hint 分叉面）
            logger.info("rescue skipped: failed-phase structural gates "
                        "(form=source / stage whitelist)")
            return None
        # 判定→派生→记账段跨进程互斥（UpdateLock 同款 O_EXCL + 陈锁清扫，
        # code-review 9861967a256e）：编排 failed 收口点与 dashboard 扫描
        # 线程分属两进程，threading 锁不够——双方都读到旧状态会各自放行，
        # 双 danger-full-access 救援 agent 同时接管同一框架互相停起服务。
        # 抢不到锁=他方正在派生，本轮放弃（他方记频控后下轮自然跳过）。
        lock = UpdateLock(update_dir / RESCUE_LOCK_NAME, RESCUE_LOCK_STALE_S)
        if not lock.acquire():
            logger.info("rescue skipped: another trigger holds %s",
                        RESCUE_LOCK_NAME)
            return {RESCUE_DISABLE_REASON:
                    f"rescue lock held by another trigger ({RESCUE_LOCK_NAME})"}
        try:
            skip = should_run_rescue(update_dir)
            if skip:
                logger.info("rescue skipped: %s", skip)
                return {RESCUE_DISABLE_REASON: skip}
            result = spawn_rescue_agent(root, reason, st, update_dir)
            if result.get("ok") or result.get("task_path"):
                # 降级路径（dsh 缺失/拉起失败：任务书已落盘未派成）也记
                # 频控（code-review 991d91618c80）：否则 failed 持续期间
                # 每 15 分钟扫描都重落一份任务书并刷屏 warning
                record_rescue(update_dir)
            return result
        finally:
            lock.release()
    except Exception:  # noqa: BLE001 — 兜底通道自身的失败只留日志
        logger.warning("rescue spawn pipeline failed", exc_info=True)
        return None


def _default_root() -> Path:
    return Path(__file__).resolve().parents[1]


# ── dashboard 常驻扫描线程 ───────────────────────────────────────────

def start_rescue_watchdog(update_dir: Path = UPDATE_DIR) -> None:
    """dashboard 启动时拉起：周期扫描 status 是否需要救援（覆盖编排被
    杀/status 卡死/dashboard 被 NSSM 重启后的补扫）。线程化，永不中断
    dashboard。"""
    import threading

    def _loop() -> None:
        # 首扫延迟：给 NSSM 拉起面留稳定窗，避免与编排正常起跑窗口重叠
        time.sleep(60)
        while True:
            try:
                maybe_spawn_rescue(update_dir=update_dir)
            except Exception:  # noqa: BLE001 — 扫描线程永不退出
                logger.warning("rescue scan failed", exc_info=True)
            time.sleep(RESCUE_SCAN_INTERVAL_S)

    t = threading.Thread(target=_loop, name="update-rescue-watchdog",
                         daemon=True)
    t.start()
    logger.info("update rescue watchdog started (interval=%ss)",
                RESCUE_SCAN_INTERVAL_S)
