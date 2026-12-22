"""mergeback.py — G4 merge-back 主链（refactor-giant-classes D1/D5）。

原为 WorktreeManager 的 12 个方法（含 208 行 `_merge_back_from_branch_locked`），
原样搬移为 mixin（方法体零改动）。含 lazy import：
- `WorktreeManager`（引用类级属性 `_rehearsal_*`，方法体内延迟导入防循环）
- `core.agent_runner.run_files.run_spec_part`（占用者识别的 run_id→spec 解析，
  add-mergeback-wip-active-coordination 1.1，方法体内延迟导入防装载环）

D3 patch 缝隙：`MergeConflictInfo` 从 types 模块导入（包命名空间 re-export）。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import stat
import subprocess
import threading
import time
import traceback

from pathlib import Path
from typing import Optional

from core.timelib import now_local  # noqa: E402
from core.wip_checkpoint import collapse_wip_commits  # noqa: E402
from core.worktree_manager.types import MergeConflictInfo, WipOccupantInfo
from core.worktree_manager.constants import WIP_GATE_STASH_PREFIX  # noqa: E402
from core.worktree_manager.shape import branch_shape_is_verifier  # noqa: E402
# porcelain 渲染解析单源（code-review item 5a95e5fdb8a7）：解析规则收敛在
# queries.parse_worktree_porcelain，本模块采集点只保留自己的投影。
from core.worktree_manager.queries import parse_worktree_porcelain  # noqa: E402
# quotePath 反转义唯一实现在 core.git_text（本模块原持有一份独立实现，已收敛
# 委托，code-review 3e99a584fdf5）；别名沿用旧名，调用点零改动。
from core.git_text import unquote_git_path as _unquote_git_path  # noqa: E402


def _git_output_items(
    project_root, args: list, *, nul: bool = False, strip: bool = True,
) -> "list[str] | None":
    """mergeback git 采集单源 helper（code-review item 198a795d56e6）。

    ``git -C <project_root> <args>`` 文本输出 → 非空条目清单；命令失败
    （returncode != 0）、超时（TimeoutExpired）或 OSError 返回 ``None``。
    此前 detect_spec_amended_inflight / _detect_wip_overlap /
    _branch_changed_files / _backup_untracked_spec_files 四处采集点各自持有一
    份同型 subprocess 构造（显式 UTF-8 + errors=replace + timeout=30 +
    quotePath 反转义），仅筛选条件不同——任何一处补 locale 固化或路径防护都
    须同步改多处（漂移实例：D3b checkout 的 pathspec 缺 :(literal)，item
    c27d00b7a648）。现收敛于此，后续口径调整只改本函数。

    - ``nul=False``（缺省）：按行拆分、strip 后经 _unquote_git_path 反转义
      （--format=%h 等标量行式输出口径；反转义对无引号普通行幂等
      零开销——哈希行、裸 ASCII 路径照原样返回）。
    - ``nul=False, strip=False``：按行拆分、**不 strip**、仍反转义（路径
      清单口径，item 69cbfd28dd62）：git 对含首/尾空格的文件名不加引号
      原样输出（空格非可引号字符），strip 会截掉文件名自身的首尾空白致
      路径清单失真——对齐 stash_guard._list_dirty_tracked_files 的
      「路径段不 strip」纪律（item 05aba0f5f726）；--name-only 等路径清单
      采集点 MUST 用本形态，与主树侧脏清单（不 strip）求交口径才一致。
    - ``nul=True``：按 NUL 拆分、不 strip 不反转义（``-z`` 输出不经
      quotePath 转义，再反转义反会破坏字面量，见 _check_spec_dir_inflight
      的 -z 注释）。

    重构硬要求（行为零变化）：rev_range 构造、pathspec 形态与筛选条件仍由
    各调用点自持，本 helper 只内聚采集口径，不改变任何判定结果。
    """
    try:
        res = subprocess.run(
            ["git", "-C", str(project_root), *args],
            capture_output=True,
            text=True,
            # 显式 UTF-8（item 3903036ee5c2 / 6f235c189552 先例收口）：text=True
            # 缺省按 locale strict 解码，非 ASCII 路径/译文坏字节抛
            # UnicodeDecodeError（ValueError 子类），不在下方 except 范围内，
            # 会穿出 merge-back 闸门段。
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if res.returncode != 0:
        return None
    if nul:
        return [f for f in res.stdout.split("\0") if f]
    if strip:
        return [
            _unquote_git_path(ln.strip())
            for ln in res.stdout.splitlines()
            if ln.strip()
        ]
    # 路径清单形态：行不 strip（保留文件名自身首尾空白），仅滤空行；
    # 反转义仍须做（非 -z 输出走 quotePath 转义）。
    return [
        _unquote_git_path(ln)
        for ln in res.stdout.splitlines()
        if ln
    ]


def detect_spec_amended_inflight(project_root, branch: str, spec: str) -> list:
    """spec/changes/<spec>/ 已提交在飞修订检测（evo-inflight-spec-amendment-watch 1.1）。

    以 ``git merge-base <主树HEAD> <branch>`` 求实现分支与主树的分叉点，再以
    ``git log <merge-base>..<主树HEAD> -- spec/changes/<spec>/`` 判定主树侧
    是否出现该 spec 目录的新已提交修订（框架外提交者直接改主树的形态）。
    命中即返回修订提交短哈希列表（时间正序）；未命中/分支不存在/命令失败或
    超时一律返回空列表（静默跳过，零副作用——调用方不得据此改变 merge 决策）。

    纯只读探测：不触碰工作区、不写任何状态。模块级函数供 merge-back 主链与
    admin_monitor 周期扫描两个入口共用同一判定（本 SPEC 两入口同条件）。
    """
    if not project_root or not branch or not spec:
        return []
    rel = f"spec/changes/{spec}"
    # 采集口径单源 _git_output_items（item 198a795d56e6：显式 UTF-8/超时/
    # 反转义内聚在 helper，命令失败/超时统一返回 None）。
    # refs/heads 显式限定（code-review item d40c21c3ece3）：DWIM 解析 refs/tags
    # 先于 refs/heads，同名 tag 遮蔽时分叉点会作用到 tag 指向的错误引用；
    # 分支不可解时命令失败 → 静默跳过（既有「缺分支不报错」口径不变）。
    mb = _git_output_items(
        project_root, ["merge-base", "HEAD", f"refs/heads/{branch}"]
    )
    # merge-base 失败（分支不存在/已清理/仓库异常）→ 静默跳过（关键约束：
    # 检测依赖实现分支存活，缺分支不报错、不告警）。
    if not mb:
        return []
    merge_base = mb[0]
    log_lines = _git_output_items(
        project_root,
        [
            "log",
            "--format=%h",
            f"{merge_base}..HEAD",
            "--",
            # :(literal) 钉死字面量匹配（item 3aa4104dbb44，与
            # _backup_untracked_spec_files / queries.file_exists_on_branch
            # 同口径）：裸 pathspec 会被 git 按 fnmatch 通配展开，spec 名含
            # */?/[ 等元字符时匹配超出该 spec 目录、在飞修订误报。
            f":(literal){rel}",
        ],
    )
    if log_lines is None:
        return []
    # git log 按时间倒序输出（新→旧）；倒转为时间正序，便于人工按序追修订。
    commits = list(log_lines)
    commits.reverse()
    return commits


def spec_amendment_fingerprint(spec: str, commits: list) -> str:
    """在飞修订告警指纹 = sha1(spec + 排序后提交集) 前 12 位（2.1 去重单源）。

    同一 spec 的修订集合未变 → 同指纹（不逐扫描周期重复告警）；主树又落了
    新修订 → 提交集变化 → 新指纹（允许再次成条提醒相撞风险升级）。
    merge-back 侧在途去重与 admin_monitor 周期去重共用本函数（勿二次漂移）。
    """
    raw = f"{spec or ''}\x00{','.join(sorted(set(commits or [])))}"
    return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()[:12]


# ── 验证执行在飞互斥（evo-scenario-exec-tree-isolation 2.1）───────────────
# 进程内注册表：验证管线在「主树执行轮」执行窗前后 mark/clear，merge-back
# 启动前有界等待。快照/serving worktree 轮主树不被读取，不登记——执行树
# 隔离（1.1，pipeline 侧）与互斥（本节）互补：隔离消灭冲突窗口，互斥只
# 兜底回退主树轮（快照不可行/配置关闭）。
# 模块级单例（同 daemon 进程）：验证管线（VerificationPipeline）与
# merge-back（WorktreeManager）不共享宿主对象，属性注入无交汇点；键 =
# abspath(project_root) + "::" + spec_name（多项目同进程防串扰）。
_MAIN_TREE_VERIFY_INFLIGHT: dict = {}
# 注册表并发保护（code-review item f3ba83e015a7）：验证管线线程 mark/clear 与
# 合回线程 snapshot 并发访问活字典，快照推导式迭代 items() 撞上另一线程的
# 插入/删除会抛 RuntimeError: dictionary changed size during iteration 并直接
# 穿出 merge_back_from_branch（调用点未捕获，一次竞态被呈现为合回失败）——
# 三处读写统一经本锁串行。
_MAIN_TREE_VERIFY_INFLIGHT_LOCK = threading.Lock()

# 验证执行根决策的日志边沿标记对：pipeline 阶段2 执行窗入口/finally 落笔，
# 本模块兜底探测消费——常量单一出处（pipeline 侧 import），防措辞漂移使
# 边沿配对静默失效。启动边沿仅认 main-tree 轮（快照/serving 轮不阻塞合回）。
VERIFY_EXEC_START_MARKER = "[阶段2] 执行根:"
VERIFY_EXEC_DONE_MARKER = "[阶段2] 执行根收尾:"
VERIFY_EXEC_MAIN_TREE_KIND = "main-tree"

# 日志边沿兜底的新鲜度窗：超窗的悬挂启动边沿（daemon 中断残留等）不再判在飞。
VERIFY_INFLIGHT_LOG_FRESHNESS_SECONDS = 30 * 60
# 有界等待缺省预算与轮询间隔（超时放行告警留痕，防死锁——design 风险段）。
VERIFY_INFLIGHT_WAIT_DEFAULT_SECONDS = 90
VERIFY_INFLIGHT_POLL_SECONDS = 2.0
# 日志尾窗读取量上限（fenix-harness.log 单文件 10MB 轮转；判最新边沿只需尾部）。
VERIFY_INFLIGHT_LOG_TAIL_BYTES = 256 * 1024


def _verify_inflight_key(project_root, spec_name: str) -> str:
    root = os.path.abspath(str(project_root)) if project_root else ""
    return f"{root}::{spec_name or ''}"


def mark_verification_inflight(project_root, spec_name: str, exec_root: str = VERIFY_EXEC_MAIN_TREE_KIND) -> None:
    """登记一轮验证执行在主树在飞（pipeline 阶段2 执行窗入口调用）。

    同 spec 覆盖式更新：上一轮登记残留（异常路径漏 clear）以最新启动时刻
    为准，不会因陈旧条目把空闲误判为在飞——收尾 finally 必清（见
    clear_verification_inflight），覆盖只是纵深防御。
    """
    if not spec_name:
        return
    with _MAIN_TREE_VERIFY_INFLIGHT_LOCK:
        _MAIN_TREE_VERIFY_INFLIGHT[_verify_inflight_key(project_root, spec_name)] = {
            "spec": spec_name,
            "exec_root": exec_root,
            "pid": os.getpid(),
            "started_epoch": time.time(),
        }


def clear_verification_inflight(project_root, spec_name: str) -> None:
    """清退在飞登记（pipeline 阶段2 执行窗 finally 调用；幂等）。"""
    if spec_name:
        with _MAIN_TREE_VERIFY_INFLIGHT_LOCK:
            _MAIN_TREE_VERIFY_INFLIGHT.pop(_verify_inflight_key(project_root, spec_name), None)


def verification_inflight_snapshot(project_root=None) -> dict:
    """在飞登记只读快照（project_root 给定时只取该项目的条目）。"""
    with _MAIN_TREE_VERIFY_INFLIGHT_LOCK:
        if project_root is None:
            return dict(_MAIN_TREE_VERIFY_INFLIGHT)
        prefix = f"{os.path.abspath(str(project_root))}::"
        return {
            k: dict(v)
            for k, v in _MAIN_TREE_VERIFY_INFLIGHT.items()
            if k.startswith(prefix)
        }


def _extract_log_timestamp(line: str) -> Optional[float]:
    """fenix-harness.log 结构化行的 timestamp（ISO8601 UTC Z）→ epoch；不可解析 None。"""
    try:
        from core.timelib import parse_ts  # 延迟导入：本模块其余路径零 datetime 依赖

        rec = json.loads(line)
        ts = rec.get("timestamp")
        if isinstance(ts, str):
            # 收拢 timelib 唯一解析入口：Z/±HH:MM/±HHMM/naive 形态兼容与
            # 3.10 小数秒归一由内核承接（naive→本地与原裸 .timestamp() 同解读）。
            dt = parse_ts(ts)
            if dt is not None:
                return dt.timestamp()
    except Exception:
        return None
    return None


def detect_verification_inflight_log_edge(project_root, now_ts=None) -> Optional[dict]:
    """日志边沿兜底探测（进程内注册表为空时的第二信号源，2.1）。

    读 ``<project_root>/.fenix/logs/fenix-harness.log`` 尾窗，比对两个边沿的最新
    位置：最新「执行根启动（main-tree 轮）」晚于最新「执行根收尾」且在
    新鲜度窗内 → 判在飞（返回含证据行摘要的 dict）；收尾更新、无边沿、
    超窗或读不到日志 → None。纯只读，任何 IO/解析异常 fail-open 返回
    None（互斥是兜底层，探测故障不得阻塞合回主链）。多 spec 并发轮下
    边沿判读是近似（启动/收尾可能交错），有界等待+超时放行兜住误差。
    """
    try:
        log_file = Path(project_root) / ".fenix" / "logs" / "fenix-harness.log"
        if not log_file.is_file():
            return None
        size = log_file.stat().st_size
        with log_file.open("rb") as f:
            if size > VERIFY_INFLIGHT_LOG_TAIL_BYTES:
                f.seek(size - VERIFY_INFLIGHT_LOG_TAIL_BYTES)
            tail = f.read().decode("utf-8", "replace")
        lines = [ln for ln in tail.splitlines() if ln.strip()]
        # 倒序扫：首个命中即最新边沿；main-tree 启动边沿与任意收尾边沿
        # 各记一处，比较先后（倒序序号小 = 更新）。
        start_idx = done_idx = None
        start_line = ""
        for i, ln in enumerate(reversed(lines)):
            if start_idx is None and (
                VERIFY_EXEC_START_MARKER in ln and f"{VERIFY_EXEC_MAIN_TREE_KIND} " in ln
            ):
                start_idx, start_line = i, ln
            if done_idx is None and VERIFY_EXEC_DONE_MARKER in ln:
                done_idx = i
            if start_idx is not None and done_idx is not None:
                break
        if start_idx is None or (done_idx is not None and done_idx < start_idx):
            return None
        started_ts = _extract_log_timestamp(start_line)
        if started_ts is None:
            started_ts = log_file.stat().st_mtime  # 无时间戳退化按文件新鲜度
        now = now_ts if now_ts is not None else time.time()
        if now - started_ts > VERIFY_INFLIGHT_LOG_FRESHNESS_SECONDS:
            return None
        return {
            "source": "log-edge",
            "edge_line": start_line[-300:],
            "age_seconds": round(now - started_ts, 1),
        }
    except Exception:
        return None


def _backup_entry_kind(p: Path) -> str:
    """备份条目 lstat 分类（code-review item 809e4a07c496）：'file'/'dir'/'special'。

    os.lstat 不跟随末级符号链接：普通文件走既有字节比对/回移路径；目录是
    保持仓库相对路径时 mkdir 出来的结构骨架，忽略；其余非常规条目（悬空或
    有效符号链接、FIFO、socket、设备等）一律按「保留备份、交人工」处置——
    is_file() 跟随链接的旧口径会把悬空链接与 FIFO 漏成「既不入 failed 也不入
    inconsistent」，最终随 shutil.rmtree 被静默销毁，违背备份「不丢数据」契约。
    """
    try:
        st = os.lstat(str(p))
    except OSError:
        return "special"
    if stat.S_ISREG(st.st_mode):
        return "file"
    if stat.S_ISDIR(st.st_mode):
        return "dir"
    return "special"


class G4MergebackMixin:
    """G4 merge-back 主链（design D1 表 A G4）。"""


    def get_branch_name(self, wt_path: Path) -> Optional[str]:
        """Return the branch name for an active worktree, or None if unknown."""
        return self._wt_branches.get(str(wt_path))

    def _reset_stash_state(self) -> None:
        """stash 状态重置到「本轮无 stash 活动」确定态（单源，勿内联漂移）。

        merge-back 的每一条返回路径（含空分支名 / Unknown worktree 等入口
        早退）返回前都必须经过本方法：消费方 queue/rollback 每次 merge 返回
        后无条件读取 last_stash_pop_conflicts / last_stash_entry_fate，早退
        不重置会把上一轮 merge-back 的真实值误读为本轮活动
        （code-review item c752ef77c3fa）。调用方 MUST 持 _main_tree_lock——
        与 guard 段的写入串行，防并发 merge-back 的入口重置清掉在飞轮次
        刚写入的真实值。
        """
        self.last_stash_pop_conflicts = []
        self.last_stash_entry_fate = {"kept": True, "sha": ""}

    def _verify_inflight_wait_budget(self) -> float:
        """验证在飞等待预算（秒）：构造注入 ``_mergeback_verify_wait_seconds``
        覆盖（与 _mergeback_wip_overlap_policy 同款属性注入口径）；脏值/缺省
        回退 VERIFY_INFLIGHT_WAIT_DEFAULT_SECONDS。负值/NaN/inf 等非有限值
        同回退（code-review item 7272eaa6b416）——inf 会让
        defer_until_verification_idle 的 ``elapsed >= budget`` 永不成立，
        等待循环只要判定在飞就每 poll 秒续睡、无限期挂起 merge-back；预算
        缺省方向宁有界勿失控（防死锁是本能力的底线语义）。
        """
        raw = getattr(self, "_mergeback_verify_wait_seconds", None)
        if isinstance(raw, bool) or raw is None:
            return VERIFY_INFLIGHT_WAIT_DEFAULT_SECONDS
        try:
            val = float(raw)
        except (TypeError, ValueError):
            return VERIFY_INFLIGHT_WAIT_DEFAULT_SECONDS
        if not math.isfinite(val) or val < 0:  # NaN / inf / 负值回退缺省
            return VERIFY_INFLIGHT_WAIT_DEFAULT_SECONDS
        return val

    def defer_until_verification_idle(self, poll_seconds: float = None) -> dict:
        """merge-back 启动前的验证在飞有界等待（evo-scenario-exec-tree-isolation 2.1）。

        进程内注册表优先（pipeline 主树执行轮 mark/clear，键含 project_root；
        条目按 started_epoch 套用与日志边兜底同一新鲜度窗
        VERIFY_INFLIGHT_LOG_FRESHNESS_SECONDS，超窗残留判陈旧不判在飞）；
        注册表为空时每轮以日志边沿兜底探测（跨进程/残留边沿形态）。在飞则
        锁外轮询等待至收尾或预算耗尽——**超时放行**：返回 timeout，调用方
        告警留痕后照常推进（design：有界等待+超时放行告警，防死锁；执行树
        隔离快照是主防线，本互斥只兜底回退主树轮）。等待全程零写零副作用，
        不改变 WIP 重叠 precheck 既有语义。

        Returns:
            {"waited": 实际等待秒, "outcome": "idle"|"timeout",
             "source": "registry"|"log-edge"|""（判定在飞的信号源）}
        """
        budget = self._verify_inflight_wait_budget()
        if poll_seconds is None:
            poll = VERIFY_INFLIGHT_POLL_SECONDS
        else:
            try:
                poll = max(0.01, float(poll_seconds))
            except (TypeError, ValueError):
                poll = VERIFY_INFLIGHT_POLL_SECONDS
        start = time.monotonic()
        source = ""
        while True:
            entries = verification_inflight_snapshot(self.project_root)
            # registry 条目新鲜度兜底（code-review item ff8e50f0f8b4）：与日志
            # 边兜底同窗（VERIFY_INFLIGHT_LOG_FRESHNESS_SECONDS）按
            # started_epoch 判龄，超窗视为陈旧不判在飞——异常路径漏 clear 的
            # 残留条目进程一生不死（快照按 project_root 过滤不分 spec，实际
            # 阻塞同项目全部 spec），该 spec 后续每次 merge-back 都会恒等满
            # 预算并逐次 WARNING 超时放行，无自愈出口。只判不清：本方法契约
            # 「等待全程零写零副作用」，清退仍归 clear_verification_inflight
            # （幂等）；started_epoch 缺失/非数值的条目按新鲜处理（保留互斥
            # 保守方向，行为零变化）。
            fresh_entries = {}
            for key, val in entries.items():
                # 仅 main-tree 轮阻塞合回（code-review item 9fb6056eaeb5）：
                # 与日志边沿兜底路径（detect_verification_inflight_log_edge
                # 只认 main-tree 启动边沿）同源口径——条目的 exec_root 显式
                # 非 main-tree（快照/serving worktree 轮）不判在飞，防
                # pipeline 侧未来对非 main-tree 轮也 mark（字段本为此设计）
                # 时把合回无谓阻塞满预算并逐次告警；字段缺失按新鲜保守处理
                # （保留互斥方向，现行 pipeline 仅 mark main-tree 轮，行为
                # 零变化）。
                exec_root_kind = val.get("exec_root")
                if exec_root_kind and exec_root_kind != VERIFY_EXEC_MAIN_TREE_KIND:
                    continue
                try:
                    age = time.time() - float(val.get("started_epoch"))
                except (TypeError, ValueError):
                    age = 0.0
                if age <= VERIFY_INFLIGHT_LOG_FRESHNESS_SECONDS:
                    fresh_entries[key] = val
            entries = fresh_entries
            if entries:
                source = source or "registry"
            else:
                edge = detect_verification_inflight_log_edge(self.project_root)
                if edge is None:
                    return {
                        "waited": round(time.monotonic() - start, 2),
                        "outcome": "idle",
                        "source": source,
                    }
                source = source or "log-edge"
            elapsed = time.monotonic() - start
            if elapsed >= budget:
                return {
                    "waited": round(elapsed, 2),
                    "outcome": "timeout",
                    "source": source,
                }
            time.sleep(min(poll, max(0.0, budget - elapsed)))

    def _defer_and_trace_verification_idle(self) -> dict:
        """defer_until_verification_idle 的留痕包装：超时放行落 WARNING 告警。

        logger 容缺（state_machine 降级路径可传 logger=None，与既有
        self.logger 调用点同风险面；此处独立容缺不放大）。
        """
        info = self.defer_until_verification_idle()
        if info.get("outcome") == "timeout":
            logger = getattr(self, "logger", None)
            if logger is not None:
                logger.warning(
                    "worktree_manager",
                    f"merge-back 验证互斥等待超时放行: waited={info.get('waited')}s "
                    f"source={info.get('source', '')} — 验证执行仍在飞，按 design "
                    f"超时放行推进（执行树隔离快照为主防线，并发窗口由稳态复跑兜底）",
                )
        return info

    def merge_back(self, wt_path: Path) -> MergeConflictInfo:
        """Merge the worktree's branch into the main tree (project_root HEAD).

        Uses `git merge --no-ff` to preserve history. Idempotent: if the branch
        is already an ancestor of HEAD, skips and reports success.

        Returns: ``MergeConflictInfo``（兼容 ``(bool, str)`` 解包）。
        """
        wt_str = str(wt_path)
        branch = self._wt_branches.get(wt_str)
        if not branch:
            # Unknown worktree 早退同样不残留上一轮 stash 状态（契约见
            # _reset_stash_state）；锁内重置与 guard 段写入串行。
            with self._main_tree_lock:
                self._reset_stash_state()
            return MergeConflictInfo(False, f"Unknown worktree (no branch recorded): {wt_path}")
        return self.merge_back_from_branch(branch)

    def merge_back_from_branch(
        self, branch: str, merge_retry_count: int = 0, merge_retry_first_at=None,
    ) -> MergeConflictInfo:
        """Merge a worktree branch into the main tree (project_root HEAD).

        与 merge_back(wt_path) 等价，但直接接受分支名。用于 worktree 已被清理、
        但分支仍保留的场景（implementer 成功路径）。

        ``merge_retry_count``/``merge_retry_first_at``（
        evo-daemon-errors-selfheal-exemption 2.1）：合回重试计数上下文，由
        merge-only 重试侧（queue.py ``_retry_merge_back_only``）从条目顺延记账
        （``_merge_retry_count``/``_merge_retry_first_at``）传入——记账由首阻
        拦截现场返回值链路承载，在场（count≥1）即本次为重试尝试。仅消费于 WIP
        重叠闸门 escalate 拦截出口的日志分级（重试序号>0 的重复拦截降级聚合
        INFO，首条拦截保持 ERROR 首阻取证）；缺省 0/None = 首阻现场，主路径/
        fast-track/repair 车道调用形态逐字节不变。

        主树干净由 guard 原子保证（fix-autostash-orphans）：锁内 stash→merge→pop
        同步段完成。不再依赖「派发前 stash + 成功路径才 pop」的长窗口配对——
        那种配对在任何失败/重派/异常/daemon 重启路径下都会把用户未提交改动
        滞留在 stash 栈（曾致 7 次改动"消失"事故）。段内 pop 弹到的必是刚 push
        的条目（锁串行 + LIFO），历史滞留条目由周期巡检兜底回收。

        预演闸（add-merge-tree-rehearsal D1）：真合并（stash/merge/abort 序列）
        之前先以 ``git merge-tree --write-tree`` 只读预演。语义冲突在主树零污染
        点被拦截——不 stash、不 merge、不 abort，直接返回带 ``rehearsed=True``
        标记的结构化冲突分类，调度层据此直通 repair 通道（spec 保持 in-flight、
        不经 fp 记账）；零冲突与纯产物/ignored-DU 冲突放行现行流程逐字节不变。

        Returns: ``MergeConflictInfo``——兼容 ``(bool, str)`` 解包
        （``success, err = merge_back_from_branch(...)``），额外携带冲突路径
        清单与语义冲突分类（add-merge-back-repair-lane D1，供调度层决定是否
        进入 repair 通道）。
        """
        if not branch:
            # 空分支名早退同样不残留上一轮 stash 状态（契约见 _reset_stash_state）；
            # 锁内重置与 guard 段写入串行。
            with self._main_tree_lock:
                self._reset_stash_state()
            return MergeConflictInfo(False, "Empty branch name")

        # ── 验证执行在飞互斥（evo-scenario-exec-tree-isolation 2.1）──────
        # merge 启动前探测验证执行在主树在飞：在飞则有界等待/推迟（锁外
        # 轮询，不持 _main_tree_lock 等待——验证执行从不取该锁，锁内等待
        # 会无谓串行化其他合回）；预算耗尽放行并 WARNING 告警留痕（design：
        # 超时放行防死锁）。本探测在全部闸门之前、纯等待零写零副作用，
        # 不改变 WIP 重叠 precheck 既有语义。
        self._defer_and_trace_verification_idle()

        with self._main_tree_lock:
            # stash 状态重置放在所有早退闸门之前：rehearsed / wip_gate_blocked /
            # spec_dir_inflight 任一早退后属性都处于「本轮无 stash 活动」确定态，
            # 不残留上一轮 merge-back 的值（消费方 queue/rollback 每次 merge 返回
            # 后无条件读取；成功路径随后由 guard 段写入真实值，先重置后赋值）。
            self._reset_stash_state()
            # ── 已提交在飞修订检测（evo-inflight-spec-amendment-watch 1.1/1.2）──
            # design 原定插点在 _check_spec_dir_inflight 之后，但 amended_inflight
            # 须搭预演闸的早退返回值抵达 repair 车道（1.3 根因透传：相撞场景里
            # merge_info 就是 rehearsed 标记），而预演闸是第一道闸、命中即返回——
            # 检测纯只读（git merge-base / git log，零写零副作用），前移到闸门
            # 序列头部不改变任何闸门的判定结果，故固化于此。命中只发告警 + 附带
            # 情报：返回值布尔与 has_semantic_conflict 语义不变、不经熔断记账
            # （1.2），相撞的确定性结局不变——仍由预演检出并按既有 rehearsed
            # 链路转 repair。
            amended_inflight = self._detect_spec_amended_inflight(branch)
            if amended_inflight:
                self._report_spec_amendment_inflight(branch, amended_inflight)
            # 预演闸（add-merge-tree-rehearsal D1/D2）：guard 锁内、stash 之前只读
            # 预演。语义冲突 → 直接返回 rehearsed 标记（主树零污染，调度层直通
            # repair）；None = 放行（零冲突或产物/ignored-DU 冲突）→ 走现行流程。
            rehearsed_info = self._rehearse_merge_from_branch(branch)
            if rehearsed_info is not None:
                # 修订列表搭 rehearsed 早退值下行：调度层 _direct_rehearsed_to_repair
                # 据此透传进 repair 派发上下文与 prompt（根因免考古）。
                rehearsed_info.amended_inflight = amended_inflight
                return rehearsed_info

            # WIP 重叠闸门（evo-merge-back-wip-overlap-gate D1/D2；缺省处置已由
            # add-pipeline-throughput-governance D2/merge-back-precheck 从 auto
            # 收纳改为升级拦截，策略解析与变更依据见 _wip_gate_policy）：预演闸
            # 放行后、stash 之前，把「主树脏 tracked ∩ 分支改动」（已排除
            # spec/changes，见 _detect_wip_overlap）升级为执行级前置处置：
            #   * 无重叠 / 检测命令失败 → 放行现行 autostash→merge→pop 路径
            #     （逐字节不变；闸门自身异常 MUST 退化为不阻塞、不新增 stash）；
            #   * 有重叠 + 缺省（escalate）或显式 block 策略 → 拦截：不发起
            #     merge（不 stash、不 merge、不 pop，主树零污染），返回携带
            #     wip_gate_blocked=True 的可区分失败，dispatch 层据此旁路熔断
            #     记账、直发人工升级告警（含交集清单与两侧来源），spec 保持
            #     可重试状态（不冻结、不销毁分支与产物）；
            #   * 有重叠 + 显式 worktree.mergeback_wip_overlap_policy=auto →
            #     保留收纳语义（读侧兼容）：重叠改动随 ensure_clean_tree 的
            #     stash 卷走（闸门专用前缀 WIP_GATE_STASH_PREFIX），merge 成功
            #     后恢复；pop 冲突时保留条目 + 记录去向（last_stash_entry_fate）
            #     + 逐文件找回命令；
            #   * worktree.merge_precheck_bypass=true 逃生门（2.3）→ 跳过预检
            #     直接 merge（紧急推送用，冲突按既有失败路径处理）。
            gate_blocked, wip_overlap = self._wip_overlap_gate(
                branch,
                merge_retry_count=merge_retry_count,
                merge_retry_first_at=merge_retry_first_at,
            )
            if gate_blocked is not None:
                # code-review 11b87f4f6b3e：早退值同样搭在飞修订情报下行——
                # 与 rehearsed/最终返回两出口同口径，调度层在任何失败形态上
                # 都可读 amended_inflight（不影响布尔与语义冲突判定）。
                gate_blocked.amended_inflight = amended_inflight
                return gate_blocked

            # ── spec 目录在飞编辑卫检查（evo-merge-back-spec-dir-inflight-guard D1）──
            # 闸门顺序（task 0.1 固化）：_rehearse_merge_from_branch →
            # _wip_overlap_gate → 本卫检查 → ensure_clean_tree。预演闸与本卫检查
            # 为主树零污染早退；_wip_overlap_gate 的 D3b 段会把产物重叠对齐 HEAD
            # （写主树——丢弃的只是可由 src 重建的产物投影，见其方法注释），顺序
            # 不改变各自判定结果，但 MUST 固化以防把「需 repair 的
            # 冲突」误报为「等待提交」。复用 _spec_from_branch（queries.py:43）从
            # 分支名解析 spec；解析失败（非 fenix/<spec>-<ts> 形态）→ 返回 None
            # 放行（fail-open，MUST NOT 退化为对 spec/changes/ 全目录检测）。
            inflight_info = self._check_spec_dir_inflight(branch)
            if inflight_info is not None:
                # 留痕补记（code-review item a4946a98680a，与 escalate 拦截路径
                # e9a558db29e6 同款）：本卫检查排在 _wip_overlap_gate 之后，命中
                # 早退时本轮 D3b 产物对齐可能已写主树（本地未提交产物改动已被
                # 丢弃）而 merge 并未发生——人工排查「早退后产物为何变了」须有
                # 线索可循。
                if self._wip_gate_aligned_artifacts:
                    self.logger.warning(
                        "worktree_manager",
                        f"spec 目录在飞早退前，WIP 重叠闸门已按 D3b 把 "
                        f"{len(self._wip_gate_aligned_artifacts)} 个产物重叠文件对齐 "
                        f"HEAD（本地未提交产物改动已丢弃，merge 未发生；顺延解除后"
                        f"由 src 重建找回）：{self._wip_gate_aligned_artifacts}",
                    )
                # code-review 11b87f4f6b3e：早退值同样搭在飞修订情报下行
                # （与 rehearsed/最终返回两出口同口径）。
                inflight_info.amended_inflight = amended_inflight
                return inflight_info

            # code-review 190f7508efd4：ensure_clean_tree 纳入 try 覆盖——stash
            # 条目已写入后抛异常时不再裸穿（WARNING 留痕去向，条目交由
            # reclaim_stale_autostash 周期兜底回收），调用方仍按原异常形态处理。
            stashed = False
            try:
                stashed = self.ensure_clean_tree(
                    prefix=WIP_GATE_STASH_PREFIX if wip_overlap else None
                )
                info = self._merge_back_from_branch_locked(branch)
                info.wip_overlap = wip_overlap
                # 修订列表搭最终结果下行（成功/真失败均携带）：dispatch 层在
                # rehearsed 直通 repair 之外也可读该字段做观测，不改变判定。
                info.amended_inflight = amended_inflight
                return info
            except Exception as exc:
                if stashed:
                    # code-review 569c79a176de：去向文案按入栈前缀分流——
                    # reclaim_stale_autostash 只认栈顶含 AUTOSTASH_MSG_PREFIX
                    # 的条目（stash_guard._reclaim_stale_autostash_locked），
                    # WIP_GATE_STASH_PREFIX 按 constants 约定刻意不含该子串
                    # （防 60s 巡检抢走待人工处置条目），对其宣称「兜底回收」
                    # 会误导排障方向（误以为等巡检即可找回）。
                    # code-review c412fc773452：本 except 以 raise 传播后
                    # finally 仍会执行 restore_after_merge（无条件钉顶 pop，
                    # 不按前缀过滤，见 stash_guard.restore_after_merge）——
                    # 恢复成功时刚 push 的条目已 pop 回工作区、stash list
                    # 不再有它，下方去向指引仅在「恢复失败」形态成立；文案
                    # 显式注明该前提，防人工按 stash list 找回一个已不存在
                    # 的条目。
                    if wip_overlap:
                        fate_hint = (
                            f"stash 条目带闸门前缀 '{WIP_GATE_STASH_PREFIX}'，"
                            f"按前缀隔离设计不会被 reclaim_stale_autostash 回收；"
                            f"若随后 finally 恢复成功则条目已 pop 回工作区"
                            f"（stash list 不再有它），仅恢复失败（pop 冲突/"
                            f"保留）时才须人工 git stash pop/apply 找回"
                            f"（git stash list 按该前缀定位条目；pop 冲突"
                            f"去向见 last_stash_entry_fate）"
                        )
                    else:
                        fate_hint = (
                            "若随后 finally 恢复成功则条目已随 restore pop 回"
                            "工作区（stash list 不再有它），仅恢复失败（pop "
                            "非冲突失败/pin 失败等保留形态）时条目滞留栈顶，"
                            "交由 reclaim_stale_autostash 兜底回收"
                        )
                    self.logger.warning(
                        "worktree_manager",
                        f"merge-back '{branch}' 异常退出且 clean-tree stash 已入栈"
                        f"（本轮 merge 未判定完成，{fate_hint}）: {exc}",
                    )
                raise
            finally:
                if stashed:
                    # code-review cc5cfeab61a0：restore_after_merge 的异常/异形
                    # 返回不得顶替 try 已判定的返回值——merge 可能已成功落地，
                    # 被 finally 异常顶替会让调用方把成功当失败清理 worktree、
                    # 主树与台账状态分叉（_merge_back_from_branch_locked 成功
                    # 路径注释同款禁令）。
                    try:
                        _restored = self.restore_after_merge()
                        conflict_files = (
                            _restored[1]
                            if isinstance(_restored, tuple) and len(_restored) >= 2
                            else None
                        )
                    except Exception as restore_err:
                        self.logger.warning(
                            "worktree_manager",
                            f"merge-back 后恢复工作区失败（不改写本轮 merge 结果）"
                            f"'{branch}': {restore_err}",
                        )
                        conflict_files = None
                    if conflict_files:
                        self.last_stash_pop_conflicts = list(conflict_files)

    def _wip_gate_policy(self) -> str:
        """merge-back 前 WIP 重叠闸门策略（evo-merge-back-wip-overlap-gate D1，
        add-pipeline-throughput-governance D2 策略变更）。

        **缺省升级拦截（escalate）**——本方法的有意策略变更
        （add-pipeline-throughput-governance D2/merge-back-precheck）：交集
        非空的缺省处置从 auto stash 收纳（静默放行）改为升级人工拦截。变更
        依据：全历史 done→pushed 均值 41m（P50 仅 14s）几乎全由「尝试
        merge→冲突→autostash→回滚→重试」失败循环贡献（138 次 git 冲突告警），
        auto 收纳后的 pop 冲突是该循环的上游放大器——把可预判的重叠前置拦截，
        换取无效 merge 轮次归零。已知 trade-off：不同 hunk 本可自动合并的重叠
        也会被拦（设计 Risks「预检误拦」条目），由逃生门
        ``worktree.merge_precheck_bypass`` 与「告警附交集清单供人工秒判」兜底。

        读侧兼容：显式 ``worktree.mergeback_wip_overlap_policy=auto`` 的项目
        维持旧收纳语义不变；显式 ``block`` 并入升级出口（escalate 与 block 同
        为「不发起 merge、人工处置」，返回同构 ``wip_gate_blocked=True``，
        消费端 dispatch 层旁路熔断记账、直发人工告警的既有语义复用）。
        读取/解析异常回退 escalate——缺省方向宁紧勿松（本能力的目的正是把
        静默放行改为显式升级，故障回退 auto 会把闸门失效藏回静默路径）。
        """
        policy = getattr(self, "_mergeback_wip_overlap_policy", None)
        if isinstance(policy, bool):
            return "escalate" if policy else "auto"
        text = str(policy).strip().lower() if policy is not None else ""
        if text in ("auto", "0", "false", "no", "off"):
            return "auto"
        # 缺省（None）/ block / 未知值 → 升级拦截（block 语义并入升级出口）
        return "escalate"

    def _merge_precheck_bypass_enabled(self) -> bool:
        """merge_precheck_bypass 逃生门（add-pipeline-throughput-governance 2.3）。

        true 时跳过 WIP 重叠预检直接 merge（紧急推送用）：预检、产物对齐与
        重叠收纳均不执行，冲突时按既有 merge 失败路径处理（与未引入预检能力
        前一致）。配置经构造参数注入（缺省 False，即 ``worktree.
        merge_precheck_bypass``）；读取异常一律 False——逃生门故障 fail-open
        回预检，MUST NOT 把配置事故放大为静默跳过治理。
        """
        bypass = getattr(self, "_merge_precheck_bypass", False)
        if isinstance(bypass, bool):
            return bypass
        return str(bypass).strip().lower() in ("1", "true", "yes", "on")

    def _check_spec_dir_inflight(self, branch: str):
        """spec/changes/<spec>/ 在飞未提交编辑检测（evo-merge-back-spec-dir-inflight-guard D1）。

        在 ``_main_tree_lock`` 内、``_wip_overlap_gate`` 之后、
        ``ensure_clean_tree`` 之前调用。对 ``spec/changes/<spec>/`` 整个目录
        （含 ``specs/**``、proposal/design/tasks）执行 ``git status --porcelain
        -z -- <rel>`` 检测未提交改动（含 untracked）。

        Returns:
            - ``MergeConflictInfo``（``spec_dir_inflight=True``，``success=False``）
              命中时——调用方直接返回，不进入 merge、不 stash、不触碰主树；
            - ``None``——spec 目录干净（放行），或解析失败（fail-open），或命令
              失败/超时（保守放行）。

        spec 名解析复用 ``_spec_from_branch``（queries.py:43）；解析失败
        （返回 None/非 str）→ 返回 None（fail-open，MUST NOT 退化为对整个
        ``spec/changes/`` 的检测，D1 精度要求）。
        """
        spec = self._spec_from_branch(branch)
        if not spec or not isinstance(spec, str):
            return None
        rel = f"spec/changes/{spec}"
        try:
            res = subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.project_root),
                    "status",
                    "--porcelain",
                    "-z",
                    "--",
                    # :(literal) 钉死字面量匹配（item 3aa4104dbb44，与
                    # _backup_untracked_spec_files / queries.file_exists_on_branch
                    # 同口径）：裸 pathspec 的 glob 通配在 spec 名含 */?/[ 等
                    # 元字符时会误收其他路径，merge-back 被误顺延。
                    f":(literal){rel}",
                ],
                capture_output=True,
                text=True,
                # 显式 UTF-8（item 6f235c189552，对齐 _worktree_name_branch_pairs
                # 先例）：非 ASCII 路径坏字节抛 UnicodeDecodeError（ValueError
                # 子类）逃逸下方 except、穿出 merge_back_from_branch 闸门段。
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
        except (subprocess.TimeoutExpired, OSError):
            return None
        if res.returncode != 0:
            return None
        # NUL 流解析（item 411c1a4cf8a8）：此前文本形态按 " -> " 拆 rename 的
        # old/new，路径自身含 " -> "（如文件名 a -> b.md）时拆分错位、dirty
        # 清单与下方文案里「哪个文件在飞」的路径失真。-z 口径下 rename/copy
        # 条目为 ``XY new\0old\0`` 两字段（X∈R/C 后跟无前缀的原路径裸字段），
        # 按 NUL 切分即无歧义；且 -z 不做 quotePath 引号转义、无需再过
        # _unquote_git_path（与 _backup_untracked_spec_files 的 ls-files -z
        # 先例同口径——对 -z 路径再 unquote 反会破坏字面量以引号起止的路径）。
        # `XY ` 状态前缀仍仅保留供展示；rename 两条路径都进 dirty 清单、不再
        # 以 "old -> new" 合体形态误导人工按提示处置（item 9e3bbf431c34 语义
        # 不变）。
        dirty: list = []
        fields = res.stdout.split("\0")
        i = 0
        while i < len(fields):
            entry = fields[i]
            i += 1
            if not entry:
                continue
            prefix = entry[:3]
            if entry[0] in "RC" and i < len(fields):
                # rename/copy 条目：紧随的 NUL 字段是原路径（无 XY 前缀）
                origin = fields[i]
                i += 1
                dirty.append(f"{prefix}{origin}")
                dirty.append(f"{prefix}{entry[3:]}")
            else:
                dirty.append(f"{prefix}{entry[3:]}")
        if not dirty:
            return None
        self.logger.warning(
            "worktree_manager",
            f"spec 目录在飞编辑检测到 {rel}/ 存在 {len(dirty)} 个未提交改动文件"
            f"（含 untracked）：{dirty[:5]}{'…' if len(dirty) > 5 else ''}"
            f" — merge-back 顺延等待提交（spec_dir_inflight）",
        )
        return MergeConflictInfo(
            False,
            f"spec 目录在飞编辑：{rel}/ 有 {len(dirty)} 个未提交改动"
            f"（{dirty[0]}{'…' if len(dirty) > 1 else ''}）"
            f" — merge-back 顺延等待提交动作解除"
            f"（提交，或先 git add -A {rel} 纳入 untracked 再 "
            f"git commit -m \"spec: {spec}\" 后重试）",
            spec_dir_inflight=True,
        )

    def _detect_spec_amended_inflight(self, branch: str) -> list:
        """spec/changes/<spec>/ 已提交在飞修订检测（evo-inflight-spec-amendment-watch 1.1）。

        检测主树相对 merge-base 的新已提交修订（``git merge-base`` 求分叉点 +
        ``git log <merge-base>..HEAD -- spec/changes/<spec>/``），返回修订提交
        短哈希列表。spec 名经 ``_spec_from_branch`` 从分支名解析；解析失败（非
        ``fenix/<spec>-<ts>`` 形态）→ 空列表放行（fail-open，与
        _check_spec_dir_inflight 同口径，MUST NOT 退化为对 spec/changes/ 全目录
        检测）。分支不存在/命令失败由模块级
        ``detect_spec_amended_inflight`` 静默跳过（返回空列表，不报错）。
        """
        spec = self._spec_from_branch(branch)
        if not spec or not isinstance(spec, str):
            return []
        return detect_spec_amended_inflight(self.project_root, branch, spec)

    def _report_spec_amendment_inflight(self, branch: str, commits: list) -> None:
        """在飞修订命中告警直发（1.1）：spec_amendment_inflight 信号写 admin store。

        告警含修订提交短哈希列表与相撞预警——把发现时刻从 merge 时刻提前到
        修订落地后的本次 merge-back 尝试。结局不变：相撞仍由预演检出并按既有
        rehearsed 链路转 repair，本信号只做早期反馈与根因留痕。

        节流（1.1 在途去重）：同 spec 同指纹（spec+修订提交集合，
        ``spec_amendment_fingerprint``）的未消费信号已在途时跳过重复写入——
        merge-back 会被周期复查车道反复触发（merge-only 重试 120s 节拍），
        不去重会逐轮轰炸；主树又落新修订 → 提交集变化 → 新指纹照常写入。
        escalated 检查对齐 _maybe_signal_build_artifact_paths_missing 同源口径
        （SIGNAL 记录恒 handled=False，摄取侧改写的是 escalated，漏检会让首条
        信号被拾取后永远占住在途位）。

        写入异常仅记 warning 不抛穿（信号通道故障不影响 merge-back 判定）。
        """
        spec = self._spec_from_branch(branch)
        fp = spec_amendment_fingerprint(spec or "", commits)
        try:
            from core.admin_store import AdminStore, SIGNAL

            store = AdminStore(self.project_root, self.logger)
            for r in store.read_all():
                # 去重键结构化优先（code-review item 5646952c3447）：新记录以独立
                # fingerprint 字段等值比较，指纹不再嵌在 evidence prose 里充当去重
                # 键（evidence 文案调整或他处出现同形「指纹=」子串时子串口径会静默
                # 漏判/误判）；存量历史在途记录无该字段，回退既有子串口径防漏判
                # 重复轰炸。
                if r.get("fingerprint"):
                    fp_hit = r.get("fingerprint") == fp
                else:
                    fp_hit = f"指纹={fp}" in (r.get("evidence") or "")
                if (
                    r.get("kind") == SIGNAL
                    and r.get("signal_type") == "spec_amendment_inflight"
                    and not r.get("handled")
                    and not r.get("escalated")
                    and r.get("spec") == spec
                    and fp_hit
                ):
                    return
            short = ", ".join(commits)
            written = store.append(
                {
                    "kind": SIGNAL,
                    "signal_type": "spec_amendment_inflight",
                    "spec": spec or "",
                    # 结构化去重键（code-review item 5646952c3447）：读取端按字段
                    # 等值比较；evidence 内的「指纹=」prose 仅为人工排障留痕，
                    # 不再承担去重职责。
                    "fingerprint": fp,
                    "severity": "major",
                    "description": (
                        f"SPEC '{spec}' 实现分支在飞期间，主树 spec/changes/{spec}/ "
                        f"出现 {len(commits)} 个新已提交修订（{short}）——与分支 "
                        f"'{branch}' 对同一 spec 目录的改动存在 merge-back 相撞风险"
                        f"（现行三道闸门只覆盖未提交改动）。结局不变：相撞仍由预演"
                        f"检出并按 rehearsed 链路转 repair。"
                    ),
                    "evidence": (
                        f"项目名={self.project_root.name}; spec={spec}; "
                        f"branch={branch}; amended_commits={commits}; 指纹={fp}"
                    ),
                    # 与 admin_monitor.SIGNAL_RECOMMENDATION["spec_amendment_inflight"]
                    # 同文（直写 store 的记录不经 _make_signal，表值不会自动注入；
                    # 文案变更两处同步——见该表条目注释）。
                    "recommended_action": (
                        "等实现收尾后在分支上补齐同一修订（merge main 或手工同步到"
                        "分支），或等 merge-back 相撞后经 repair 车道把 main 合入分支"
                        "（上下文自带修订提交列表根因）；勿在主树侧继续叠加修订加剧分叉"
                    ),
                }
            )
            if written is None:
                self.logger.warning(
                    "worktree_manager",
                    f"spec_amendment_inflight 告警未落盘 (spec={spec}, "
                    f"project={self.project_root.name}）——admin store 下限保护拒写",
                )
            else:
                self.logger.warning(
                    "worktree_manager",
                    f"spec_amendment_inflight 告警已写入 (spec={spec}, "
                    f"project={self.project_root.name}）——主树在飞修订 "
                    f"{commits}，相撞预警（根因透传 repair 车道）",
                )
        except Exception as e:
            self.logger.warning(
                "worktree_manager",
                f"spec_amendment_inflight 信号写入失败"
                f"（不影响 merge-back 判定）: {e}",
            )

    def _wip_overlap_gate(
        self, branch: str, merge_retry_count: int = 0, merge_retry_first_at=None,
    ) -> tuple:
        """merge-back 前 WIP 重叠闸门（evo-merge-back-wip-overlap-gate D1/D2，
        evo-merge-back-wip-artifact-scope D3b）。

        ``merge_retry_count``/``merge_retry_first_at``（
        evo-daemon-errors-selfheal-exemption 2.1）：重试计数上下文透传，仅供
        escalate 拦截出口的日志分级（重试序号>0 降级聚合 INFO）；缺省形态
        （主路径/单测直调）行为不变。

        在 ``_main_tree_lock`` 内、``ensure_clean_tree`` 之前调用。返回
        ``(blocked, overlap)``：

        - ``blocked``：非 None 时即调用方需直接返回的 ``MergeConflictInfo``
          （``wip_gate_blocked=True``，主树未被 stash/merge/pop 触碰）；
          None = 放行（无重叠 / 收纳策略 / 检测命令失败）。
        - ``overlap``：**语义**重叠文件清单（已排除 ``spec/changes/**`` 和配置
          产物），供调用方决定收纳 stash 前缀与挂到成功/失败返回值
          （``info.wip_overlap``）。产物重叠在此方法内已按 D3b 对齐 HEAD（
          ``git checkout HEAD -- <p>``），不再进入重叠集合。

        **D3b 核心动机**：`ensure_clean_tree()`（``merge_back_from_branch`` 主链
        内、本闸门放行之后）**无条件**对全树 tracked 脏改动执行 stash；产物的未提交改动**不需要
        保护**（产物是 src 的投影，merge 后由构建重建），把它纳入重叠集合只会
        制造必然的 pop 冲突与误报 major 告警。因此在 `ensure_clean_tree` 之前，
        把重叠集合中判定为产物的子集对齐 HEAD（使其变干净、不进 stash、pop 无
        产物冲突）——从源头消除「产物 → stash → pop 冲突 → 误报 major 告警」链路。
        """
        # 本轮 D3b 已对齐 HEAD 的产物清单（code-review item a4946a98680a）：重置
        # （__init__ 已显式初始化，item 106be2cef569——早退路径读取本属性不再
        # 依赖本方法先于 _check_spec_dir_inflight 执行）、产物对齐完成后再赋
        # 真实值，不残留上一轮 merge-back 的值；调用方在后续 spec 目录在飞卫
        # 检查早退时据此补记「对齐已写主树、merge 未发生」的留痕（escalate
        # 拦截文案在本方法内直读局部 aligned_ok，早退路径只能经实例属性传递）。
        self._wip_gate_aligned_artifacts = []
        # 产物配置未裁决兜底信号（fix-artifact-paths-hardcoded-default D3）：
        # MUST 置于「无重叠早退」之前——主树干净是常态，若在早退之后判定，最
        # 常见形态永不触发起草，配置缺口被静默掩盖（本 SPEC 要消灭的「默认值
        # 掩盖配置缺口」问题的复刻）。信号不改闸门判定，只呼叫 Administrator 起草。
        self._maybe_signal_build_artifact_paths_missing(branch)
        # merge_precheck_bypass 逃生门（add-pipeline-throughput-governance 2.3）：
        # 显式豁免预检（紧急推送用）——放行现行 autostash→merge→pop 路径，
        # 与未引入预检能力前一致；冲突时按既有失败路径处理。
        if self._merge_precheck_bypass_enabled():
            self.logger.warning(
                "worktree_manager",
                "merge_precheck_bypass=true：跳过 WIP 重叠预检直接 merge"
                "（冲突时按既有失败路径处理）",
            )
            return None, []
        overlap = self._detect_wip_overlap(branch)
        if not overlap:
            return None, []

        # ── D3b：按实例判定器切分产物 / 语义重叠 ──────────────────────────
        artifact_overlap = self._artifacts.paths_in(overlap)
        semantic_overlap = self._artifacts.non_artifacts_in(overlap)

        # 产物重叠逐路径对齐 HEAD（与 _resolve_build_artifact_conflicts 的
        # 「产物无条件对齐 HEAD」同语义：产物是 src 投影，merge 后由构建重建）。
        # 只作用于重叠子集——主树独有、分支未触碰的产物改动 MUST NOT 被对齐
        # （仍走既有 stash/pop 往返），若一并丢弃等于把「用户本地刚构建、分支
        # 根本没碰」的产物静默抹掉，属净回归。
        # aligned_ok 预置空表（code-review item e9a558db29e6）：下方 escalate
        # 拦截文案须可见「产物重叠已对齐 HEAD」的事实，无产物重叠时也不得名未定义。
        aligned_ok: list = []
        if artifact_overlap:
            # aligned_fail 仅本分支内消费（批量失败逐路径回落处 append、下方
            # WARNING 并入 semantic_overlap），分支内声明即可；aligned_ok 外层
            # 已预置空表（item e9a558db29e6，escalate 分支读取），此处不得重复
            # 置空——item 80efcf0d5d84：紧邻重复初始化属死赋值。
            aligned_fail: list = []
            # 先单次批量对齐（checkout 支持多条 pathspec 原子完成）：路径多时
            # 逐路径起子进程会线性放大 _main_tree_lock 持锁时长；批量失败再
            # 逐路径回落，保留 per-path aligned_ok/aligned_fail 区分能力。
            try:
                batch = subprocess.run(
                    [
                        "git", "-C", str(self.project_root),
                        "checkout", "HEAD", "--",
                        # :(literal) 钉死字面量匹配（item c27d00b7a648，与
                        # _backup_untracked_spec_files 的 ls-files 采集点同口径）：
                        # 裸 pathspec 会被 git 按 fnmatch 通配展开，产物路径含
                        # glob 元字符（如 [param]、*.snap、?）时会把所有匹配路径
                        # 的工作区未提交改动一并恢复为 HEAD——对不在重叠集合内的
                        # 无关文件是不可逆数据丢失。
                        *[f":(literal){p}" for p in artifact_overlap],
                    ],
                    capture_output=True,
                    text=True,
                    # 显式 UTF-8（item 6f235c189552，对齐 _worktree_name_branch_pairs
                    # 先例）：非 ASCII 路径坏字节抛 UnicodeDecodeError（ValueError
                    # 子类）逃逸下方 except、穿出 merge_back_from_branch 闸门段。
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                )
            except (subprocess.TimeoutExpired, OSError):
                batch = None
            if batch is not None and batch.returncode == 0:
                aligned_ok = list(artifact_overlap)
            else:
                for p in artifact_overlap:
                    try:
                        result = subprocess.run(
                            [
                                "git", "-C", str(self.project_root),
                                "checkout", "HEAD", "--",
                                # :(literal) 同批量对齐口径（item c27d00b7a648）
                                f":(literal){p}",
                            ],
                            capture_output=True,
                            text=True,
                            # 同批量对齐口径（item 6f235c189552）：显式 UTF-8
                            # 免坏字节 UnicodeDecodeError 逃逸 except。
                            encoding="utf-8",
                            errors="replace",
                            timeout=30,
                        )
                        if result.returncode == 0:
                            aligned_ok.append(p)
                        else:
                            aligned_fail.append(p)
                    except (subprocess.TimeoutExpired, OSError):
                        aligned_fail.append(p)

            if aligned_ok:
                self.logger.info(
                    "worktree_manager",
                    f"WIP overlap D3b: aligned {len(aligned_ok)} artifact(s) to "
                    f"HEAD before stash — {aligned_ok}",
                )
            # 本轮已对齐清单同步到实例属性（item a4946a98680a）：escalate 拦截
            # 文案在本方法内直读局部 aligned_ok；后续 spec 目录在飞卫检查早退
            # 在调用方，只能经属性取得本清单补记留痕。
            self._wip_gate_aligned_artifacts = list(aligned_ok)
            # 对齐失败的路径**逐路径**回落：并入 semantic_overlap——即退回
            # 现行行为（照旧 stash、照旧可能 pop 冲突与告警）。
            # **fail-safe 方向 = 与现行行为一致**：MUST NOT 因对齐失败而阻塞
            # merge-back、MUST NOT 跳过 stash、MUST NOT 改宽判定。
            if aligned_fail:
                self.logger.warning(
                    "worktree_manager",
                    f"WIP overlap D3b: {len(aligned_fail)} artifact(s) failed to "
                    f"align to HEAD — falling back to semantic overlap: {aligned_fail}",
                )
                semantic_overlap = sorted(semantic_overlap + aligned_fail)

        # 对齐后返回语义集合（纯产物重叠不再阻塞 merge-back）
        if not semantic_overlap:
            return None, []
        overlap = semantic_overlap  # 语义重叠（产物已干净或回落为语义）
        # 升级拦截出口（add-pipeline-throughput-governance D2/merge-back-precheck）：
        # 缺省（escalate）与显式 block（并入升级出口）一致——不发起 merge、
        # 主树零污染，返回 wip_gate_blocked=True 由 dispatch 层直发人工升级
        # 告警（含交集清单与两侧来源：主树 WIP 未提交 × 分支已提交改动）、
        # spec 保持可重试状态（不冻结、不销毁分支与产物）。
        if self._wip_gate_policy() == "escalate":
            error = (
                f"Merge-back blocked by WIP overlap precheck (policy=escalate): "
                f"{len(overlap)} main-tree tracked file(s) with uncommitted changes "
                f"overlap branch '{branch}' changes: {overlap}. "
                f"处置：提交（git add/commit）或 stash（git stash push）主树这些"
                f"改动后重新放行该 spec（spec 保持可重试）——git stash list 查条目"
                f"去向、git show <sha>:<file> 按文件找回；紧急情况可配置 "
                f"worktree.merge_precheck_bypass=true 豁免预检"
            )
            if aligned_ok:
                # e9a558db29e6：D3b 产物对齐发生在闸门判定之前，escalate 拦截
                # 路径上用户本地未提交构建产物已被对齐丢弃（符合「产物是可再生
                # 投影」设计，但「零污染」承诺字面上不含此步）——文案补记该
                # 事实，人工排查「拦截后产物为何变了」有线索可循。
                error += (
                    f" 注：另有 {len(aligned_ok)} 个产物重叠文件在闸门判定前已"
                    f"按 D3b 对齐 HEAD（本地未提交构建产物已丢弃，merge 后由 "
                    f"src 重建）：{aligned_ok}"
                )
            # 源头聚合（evo-daemon-errors-selfheal-exemption 2.1）：同一合回
            # 的重试窗口内重复拦截降级聚合——首条拦截（重试记账缺省 0/缺字段
            # =首阻现场）保持 ERROR 作首阻取证面（_merge_retry_first_at 记账
            # 由拦截现场返回值链路承载，不依赖日志行）；重试序号>0 的重复拦截
            # 改聚合 INFO 行（含 retry 序号与距首阻间隔），不重复落 ERROR 行——
            # 从源头消除 daemon_errors 同指纹复现计数（豁免注册表之外的纵深
            # 防御）。「Merge-back blocked」文案全仓唯一消费者即本 logger 调用
            # 本身（无下游解析），降级无破坏面；聚合行保留完整 error 文本
            # （含 overlap 清单与处置指引），grep 原前缀仍可检索全部拦截现场。
            # 重试记账容错（code-review item f8eb19ed58f5，与 queue.
            # _parse_defer_accounting 同口径）：STATE 条目被外部编辑/污染成非
            # 数值脏值时 ValueError/TypeError 不得穿出闸门——本调用点位于
            # merge_back_from_branch 包住 ensure_clean_tree/_merge_back_from_
            # branch_locked 的 try 之外，异常穿出会把确定性 WIP 拦截降级成调用
            # 方通用 merge 重试异常（结构化失败语义与重试降噪失效）。脏值回退
            # 0/None（gap 留空）不改变闸门判定：字段仅消费于日志分级。
            try:
                retry_n = int(merge_retry_count or 0)
            except (TypeError, ValueError):
                retry_n = 0
            if retry_n > 0:
                gap_txt = ""
                if merge_retry_first_at is not None:
                    try:
                        gap_s = max(0, int(time.time() - float(merge_retry_first_at)))
                        gap_txt = f"，距首阻 {gap_s}s"
                    except (TypeError, ValueError):
                        pass
                self.logger.info(
                    "worktree_manager",
                    f"[merge-back 重试拦截聚合 retry={retry_n}{gap_txt}] "
                    f"{error}",
                )
            else:
                self.logger.error("worktree_manager", error)
            return (
                MergeConflictInfo(False, error, wip_overlap=overlap, wip_gate_blocked=True),
                overlap,
            )
        # 显式 auto（读侧兼容保留）：重叠改动随 ensure_clean_tree 的 stash 卷走（闸门专用前缀，
        # 与 reclaim_stale_autostash 只认的 AUTOSTASH_MSG_PREFIX 隔离），merge
        # 成功后恢复；pop 冲突保留条目 + 去向可见。
        self.logger.warning(
            "worktree_manager",
            f"WIP overlap gate (policy=auto, explicit): {len(overlap)} main-tree "
            f"tracked file(s) overlapped with branch '{branch}' changes — will be "
            f"stashed with gate prefix and restored after merge: {overlap}",
        )
        return None, overlap

    def _maybe_signal_build_artifact_paths_missing(self, branch: str) -> None:
        """产物配置未裁决时的起草兜底信号（fix-artifact-paths-hardcoded-default D3）。

        仅在「需要区分产物与语义内容」的 merge-back WIP 重叠闸门咽喉触发，投喂
        Administrator 起草产物配置（`worktree.has_build_artifacts` +
        `build_artifact_paths`）。触发条件 = 判定「未裁决」（has 缺省，或 true 配
        空路径）；已裁决（false / 路径非空）不写。信号不改闸门判定，只呼叫起草。

        全链路复用 `verify_contract_missing` 模式：`AdminStore.append` 写
        kind=SIGNAL（severity=major），`admin_monitor` 摄取唤起 Administrator；
        信号带 `spec` 字段（`_spec_from_branch` 推导，merge-back 链路既有 helper），
        evidence 另附「项目名=<name>」作冗余证据（摄取侧对无 spec 形态仍支持从
        evidence 解析项目名）。在途去重（D3）：同项目同 signal_type 的未消费信号
        已存在时跳过重复写入。写入异常记 warning 不抛穿（信号通道故障不影响
        merge-back 判定）。
        """
        try:
            if not self._artifacts.is_config_unresolved():
                return
            from core.admin_store import AdminStore, SIGNAL, evidence_project

            project_name = self.project_root.name
            spec = self._spec_from_branch(branch)
            evidence = f"项目名={project_name}"
            if branch:
                evidence += f"; branch={branch}"
            store = AdminStore(self.project_root, self.logger)

            # 「项目名=」字段解析单源：core.admin_store.evidence_project
            # （原本地嵌套副本已收敛，settings_routes / code_fix 同款）。

            # 在途去重（同 settings_routes._api_verify_yaml_autodraft_post 收紧后
            # 的 inflight 判定口径：kind==SIGNAL、未 handled、未被巡检拾取
            # （not escalated）、evidence 项目名全等）。项目名 MUST 按字段解析后
            # 全等比较，不得裸子串包含：同机项目名互为前缀（fenix 与 Fenix Harness）时
            # `项目名=fenix` 会命中 `项目名=Fenix Harness; …` 而误判在途、漏写起草信号。
            # escalated 检查（code-review item ff064d68996f 同源口径）：生产上
            # `handled=True` 只对 kind=ESCALATION 写入，SIGNAL 记录恒
            # handled=False，admin_monitor 摄取时改写的是 escalated——漏掉该
            # 检查会让首条信号被巡检拾取后（escalated=True）永远占住在途位，
            # 配置仍未裁决时后续 merge-back 不再写信号，起草失败即静默脱管。
            inflight = [
                r
                for r in store.read_all()
                if r.get("kind") == SIGNAL
                and r.get("signal_type") == "build_artifact_paths_missing"
                and not r.get("handled")
                and not r.get("escalated")
                and evidence_project(r.get("evidence")) == project_name
            ]
            if inflight:
                return
            # add-human-adjudication-choices 2.7：配置裁决类发射点快照 choices
            # （open_config/declare_no_artifacts）。kind=SIGNAL 记录不进前端
            # 告警区（unhandled 仅含 ESCALATION），choices 由 Administrator
            # 处置契约 / alert-resolve 端点消费。局部导入避免模块级环依赖。
            from core.dashboard.data.adjudication_choices import choices_for

            signal_entry = {
                "kind": SIGNAL,
                "signal_type": "build_artifact_paths_missing",
                "choices": list(choices_for("build_artifact_paths_missing")),
                "spec": spec or "",
                "severity": "major",
                "description": (
                    f"项目 {project_name} 未声明构建产物配置"
                    f"（worktree.has_build_artifacts / build_artifact_paths "
                    f"未裁决）——merge-back WIP 重叠闸门无法区分产物与语义内容，"
                    f"产物会被当语义内容处理。请探测并填写产物路径；确无产物时"
                    f"写 has_build_artifacts=false 结案。"
                ),
                "evidence": evidence,
                "recommended_action": (
                    "Administrator 起草 .fenix/config.yaml 的产物路径配置："
                    "bin/fenix_detect_artifacts.py 探测候选路径（输入源："
                    "package.json scripts / pyproject.toml / 目录结构 / "
                    "project.type）；路径合法性经 validate_build_artifact_paths "
                    "同口径校验；确无产物写 has_build_artifacts=false 结案，"
                    "不得用「路径留空」冒充已裁决"
                ),
            }
            # consolidate-alerts-to-ops-page 1.3：叙事生成链退役——旁路发射点
            # 零后台叙事派发，告警机械文案落盘语义不变。
            rec = store.append(signal_entry)
            if rec is not None:
                self.logger.warning(
                    "worktree_manager",
                    f"build_artifact_paths_missing 信号已写入 "
                    f"(spec={spec or '?'}, project={project_name}) — "
                    f"呼叫 Administrator 起草产物路径配置",
                )
            else:
                # append 拒写返回 None 即记录未落盘（对照 _report_spec_
                # amendment_inflight 口径）：起草信号实际丢失，不得宣称已写入。
                self.logger.warning(
                    "worktree_manager",
                    f"build_artifact_paths_missing 信号未落盘 "
                    f"(spec={spec or '?'}, project={project_name}"
                    f"）——admin store 下限保护拒写",
                )
        except Exception as e:
            self.logger.warning(
                "worktree_manager",
                f"build_artifact_paths_missing 信号写入失败"
                f"（不影响 merge-back 判定）: {e}",
            )

    def _detect_wip_overlap(self, branch: str) -> list:
        """merge-back 前 WIP 重叠预检（fix-mergeback-stashpop-silent-loss D3）。

        计算主树脏 tracked 文件与 ``merge-base..branch`` 分支改动文件的交集。
        非空 → 记 WARNING（含重叠清单），返回清单供挂到 MergeConflictInfo；
        空/命令失败 → 返回空列表、零行为变化。只读不阻断：不 stash、不改状态。

        **闸门作用域（evo-merge-back-wip-overlap-gate D2）**：重叠集合排除
        ``spec/changes/**``——该前缀被 ``ensure_clean_tree`` 的 autostash 显式
        ``:(exclude)spec/changes`` 排除（收纳对它无效：stash 卷不走、merge 仍可
        能被拒绝），却可在主树长期脏（纳入闸门会让几乎每次 merge-back 被阻塞）；
        其「主树脏 + 分支同改」由既有提交通道 ``ensure_spec_committed`` /
        ``_commit_softened_declaration`` 收口，MUST NOT 为它引入新的 stash/阻塞
        语义。

        **产物排除（evo-merge-back-wip-artifact-scope D3b）**：本方法**保持只读、
        语义不变**——产物路径（配置声明的产物前缀/通配）仍在返回的重叠集合中
        交付，由调用方 ``_wip_overlap_gate`` 另行切分处置。产物的排除与
        ``spec/changes/**`` 排除**语义不同、MUST NOT 合并**：前者是「可再生的
        投影」（merge 后由构建重建），后者是「框架运行必需、有独立提交通道」。
        且产物侧无 autostash 对偶排除（``:(exclude)`` 不覆盖产物），产物仍会被
        autostash 卷走，故产物必须在 stash **之前**对齐 HEAD（见 ``_wip_overlap_gate``
        的 D3b 段）。

        Returns: 排序后的重叠文件路径列表（无重叠为空列表）。
        """
        try:
            # _list_dirty_tracked_files 已逐路径 _unquote_git_path 反转义，与下方
            # branch_files 的单次反转义同口径；此处不做二次反转义——该函数对名为
            # "foo" 这类首尾带引号的字面文件名非幂等，二次调用会剥掉真实引号
            dirty = self._list_dirty_tracked_files()
            if not dirty:
                return []
            # 采集口径单源 _git_output_items（item 198a795d56e6：merge-base
            # 两点式 + --name-only 行清单的编码/超时/反转义内聚在 helper；
            # 失败/超时返回 None，本函数处于 merge_back_from_branch 闸门段）。
            # refs/heads 显式限定（code-review item d40c21c3ece3）：DWIM 解析
            # refs/tags 先于 refs/heads，同名 tag 遮蔽时 merge-base/diff 会作用
            # 到 tag 指向的错误引用（重叠集合按错误树求交）；裸名不可解时命令
            # 失败 → 返回空列表放行（对齐 _branch_changed_files 收紧口径）。
            mb = _git_output_items(
                self.project_root,
                ["merge-base", "HEAD", f"refs/heads/{branch}"],
            )
            if not mb:
                return []
            diff = _git_output_items(
                self.project_root,
                ["diff", "--name-only", mb[0], f"refs/heads/{branch}"],
                # 路径清单不 strip（item 69cbfd28dd62）：上方 dirty 来自
                # _list_dirty_tracked_files（路径段不 strip），分支侧同口径
                # 对齐后求交，含首尾空格文件名才可能命中重叠。
                strip=False,
            )
            if diff is None:
                return []
            branch_files = set(diff)
            overlap = sorted(set(dirty) & branch_files)
            # 闸门作用域（evo-merge-back-wip-overlap-gate D2）：排除 spec/changes/**
            # ——见上方 docstring，纳入闸门会分别导致「收纳无效」与「几乎每次
            # merge-back 阻塞」。该前缀的「主树脏 + 分支同改」走既有提交通道。
            overlap = [
                p
                for p in overlap
                if not (p == "spec/changes" or p.startswith("spec/changes/"))
            ]
            if overlap:
                self.logger.warning(
                    "worktree_manager",
                    f"WIP overlap precheck before merge-back of '{branch}': "
                    f"{len(overlap)} dirty tracked file(s) also changed on branch "
                    f"— {overlap} (overlap detected, gate policy decides)",
                )
            return overlap
        except (subprocess.TimeoutExpired, OSError):
            return []

    # ── 占用者识别（add-mergeback-wip-active-coordination 1.1/D1）──────────

    # 在飞实现车道 run 前缀（design D1：implementer/code-fix run 的分支与交付物
    # 改动集）。planner/verifier/admin 等非实现车道不参与识别。
    _INFLIGHT_LANE_RUN_PREFIXES = ("impl-", "code-fix-")

    # run_id → 载体 worktree 的 spec 名桥接：code-fix 车道 run_id 无 spec 段
    # （``code-fix-<epoch>``，见 _unique_code_fix_run_id），其载体 worktree 由
    # ``wm.create(spec_name="code-review-fix", agent_type="code-fix")`` 固定名
    # 建树（code_fix.py 批 worker）——按前缀桥接到该固定 spec 名才能对上
    # ``git worktree list`` 的命名口径。
    _LANE_RUN_SPEC_BRIDGE = {"code-fix-": "code-review-fix"}

    def identify_wip_occupant(self, overlap_files, running_run_ids=()) -> WipOccupantInfo:
        """WIP overlap 占用者识别（add-mergeback-wip-active-coordination 1.1/D1）。

        overlap 文件集 × 在飞实现车道分支改动集求交：
        - 在飞 run 列表（调用方从 agent_runner 注册表取，本方法不依赖
          agent_runner 实例——只吃 run_id 列表，防装载环）按前缀过滤出实现
          车道（implementer/code-fix），经 ``run_spec_part`` 推导 spec；
        - worktree 注册表以 ``git worktree list --porcelain`` 为真相（不信任
          ``_active_worktrees``/``_wt_branches`` 内存表，daemon 重启即失），
          按 spec 精确匹配出各车道分支；
        - 每个分支跑 ``git diff --name-only HEAD...<分支>``（与
          ``_detect_wip_overlap`` 的 merge-base 口径等价的三点式：只取分支侧
          改动，排除主树 HEAD 前移带来的主树侧噪音）求改动文件集，与 overlap
          求交。

        命中 → ``WipOccupantInfo(holder=True)``（holders 列 run/spec/分支/命中
        文件）；零命中（含无在飞车道、diff 失败按空集处理的保守方向）→
        ``holder=False``（无主陈旧 WIP）。识别 MUST 纯机械（worktree 注册表、
        在飞 run 列表、git diff），MUST NOT 使用 LLM 推导路径名。

        主树直改形态（车道归因零命中）追加只读「主树活交互会话」探测
        （evo-add-maintree-interactive-session-attribution 1.1，见
        ``_maintree_session_holders``）：命中返回会话归因形态
        （``source=WipOccupantInfo.SOURCE_MAINTREE_SESSION``，holders 带
        ``kind=interactive-session`` 与会话线索）；探测零命中/源缺失仍按
        无主走宽限升级（fail-open，行为与现状一致）。识别全程只读，无主树
        写入。

        已知盲区（随 WipOccupantInfo.BLIND_SPOT_NOTE 留痕）：车道数据源只
        覆盖 worktree 分支型在飞车道；主树直改形态由会话探测补充，探测
        零命中/源缺失时仍按无主走宽限升级。

        只读不写：不触碰主树、不改任何闸门判定——识别结果仅供 defer 消费方
        决定订阅/升级。
        """
        overlap = sorted({str(p) for p in (overlap_files or []) if p})
        if not overlap:
            # 无 overlap 时零识别开销（spec：无 overlap 零变化）
            return WipOccupantInfo(False, [], [], source="worktree-branch-diff")
        overlap_set = set(overlap)

        # 1) 在飞实现车道 → spec 集合（纯机械：run_id 前缀过滤 + spec 段解析）
        lane_specs: dict = {}  # spec -> [run_id, ...]
        for rid in running_run_ids or []:
            rid = str(rid or "")
            if not rid.startswith(self._INFLIGHT_LANE_RUN_PREFIXES):
                continue
            specs = self._lane_run_specs(rid)
            for spec in specs:
                lane_specs.setdefault(spec, [])
                if rid not in lane_specs[spec]:
                    lane_specs[spec].append(rid)

        # 2) worktree 注册表真相 → (目录名, 路径, 分支) 候选
        pairs = self._worktree_name_branch_pairs() if lane_specs else []

        # 3) 逐车道分支求交
        holders: list = []
        # branch -> 改动文件集（同轮识别内按分支记忆化）：结果与分支一一对应，
        # spec×worktree 笛卡尔积复用同一份，少 spawn 重复的 git diff 子进程
        # （code-review item f2ae13cc8f25）。
        branch_files_cache: dict = {}
        for spec, run_ids in lane_specs.items():
            for wt_name, wt_path, branch in pairs:
                if not self._wt_name_matches_spec(wt_name, spec):
                    continue
                # 排除 verifier 载体（item 1edc92d923f2）：_wt_name_matches_spec
                # 对同 spec 的 verify-<spec>-<ts> 载体同样命中，verifier 分支
                # 改动集会被记成实现车道持有证据——与上方
                # _INFLIGHT_LANE_RUN_PREFIXES 注释承诺（planner/verifier/admin
                # 等非实现车道不参与识别）对齐。tri-state 只摘 is True，
                # repair-/judge- 等不可辨载体的历史口径不变。
                if branch_shape_is_verifier(branch, wt_name, spec_hint=spec) is True:
                    continue
                if branch not in branch_files_cache:
                    branch_files_cache[branch] = self._branch_changed_files(branch)
                branch_files = branch_files_cache[branch]
                hits = sorted(overlap_set & branch_files)
                if hits:
                    holders.append(
                        {
                            "run_ids": sorted(run_ids),
                            "spec": spec,
                            "branch": branch,
                            "worktree": str(wt_path),
                            "files": hits,
                        }
                    )
        if holders:
            return WipOccupantInfo(True, holders, overlap)

        # 4) 车道归因零命中 → 主树活交互会话只读探测（1.1，fail-open 回无主）
        session_holders = self._maintree_session_holders(overlap)
        if session_holders:
            return WipOccupantInfo(
                True, session_holders, overlap,
                source=WipOccupantInfo.SOURCE_MAINTREE_SESSION,
            )
        return WipOccupantInfo(False, [], overlap)

    def _lane_run_specs(self, run_id: str) -> list:
        """run_id → 候选 spec 名列表（机械解析 + 固定名桥接）。"""
        specs: list = []
        try:
            # lazy import 防装载环（agent_runner 包装载链重；本模块被
            # worktree_manager 包内其他 mixin 经 dal 装配引用）。
            from core.agent_runner.run_files import run_spec_part

            spec = run_spec_part(run_id)
            if spec:
                specs.append(spec)
        except Exception:  # noqa: BLE001 — 解析失败退桥接/空，不抛穿识别
            pass
        for prefix, bridged in self._LANE_RUN_SPEC_BRIDGE.items():
            if run_id.startswith(prefix) and bridged not in specs:
                specs.append(bridged)
        return specs

    def _worktree_name_branch_pairs(self) -> list:
        """``git worktree list --porcelain`` → [(目录名, 路径, 分支), ...]。

        porcelain 渲染解析统一走 queries.parse_worktree_porcelain
        （code-review item 5a95e5fdb8a7 单源化；`worktree <path>` 开段、
        `branch refs/heads/<b>` 剥前缀属段；detached 无 branch 行不计——
        本方法投影时滤除）。命令失败/超时返回空表 → 识别按「零命中=无主」
        走（升级仅为告警，误判影响有界，MUST NOT 为覆盖盲区引入主树写探测）。
        """
        try:
            # -c core.quotePath=false（code-review item 86475b8c092e）：非 ASCII
            # 项目目录保持原样输出，否则 porcelain 的 C 转义引号形会让
            # Path(current_path).name 与 spec 匹配失配、WIP 占用者漏判。与
            # dist_conflicts 等包内采集点同口径。
            res = subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.project_root),
                    "-c",
                    "core.quotePath=false",
                    "worktree",
                    "list",
                    "--porcelain",
                ],
                capture_output=True,
                text=True,
                # 显式 UTF-8：core.quotePath=false 输出原样非 ASCII 路径，
                # text=True 缺省按 locale strict 解码，坏字节目录名抛
                # UnicodeDecodeError（ValueError 子类，逃逸下方 except；
                # 对齐 repair_site.py 同款惯例）
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
        except (subprocess.TimeoutExpired, OSError):
            return []
        if res.returncode != 0:
            return []
        # porcelain 渲染解析统一走 queries.parse_worktree_porcelain（code-review
        # item 5a95e5fdb8a7 单源化；worktree 行开段、branch 行剥 refs/heads/、
        # _unquote_git_path 兜底残余引号形——da2b5dbddd85 双保险口径已随解析
        # 规则一并收敛进 helper）。本方法只保留自己的投影：(目录名, 路径, 分支)
        # 三元组，detached（branch=None）不计。
        pairs: list = []
        for listed_path, listed_branch in parse_worktree_porcelain(res.stdout):
            if listed_branch:
                pairs.append((Path(listed_path).name, listed_path, listed_branch))
        return pairs

    def _branch_changed_files(self, branch: str) -> set:
        """分支相对主树 HEAD 的改动文件集（D1 机械数据源）。

        ``git diff --name-only HEAD...<branch>``（merge-base 三点式，与
        ``_detect_wip_overlap`` 的 merge-base+两点式等价）；与该函数同口径
        反转义 quotePath 转义形。命令失败/超时返回空集（该车道按零命中处理，
        保守方向 = 宁可按无主宽限升级告警，不可误标在飞持有者跳过升级）。
        """
        # 采集口径单源 _git_output_items（item 198a795d56e6：三点式 diff 的
        # 编码/超时/反转义内聚在 helper；失败/超时返回 None 按空集处理，
        # 保守方向不变 = 宁可按无主宽限升级告警）。
        # refs/heads 显式限定（code-review item ec768810aff1）：裸短名被同名 tag
        # 遮蔽时三点式 diff 作用到 tag 指向的错误内容（对齐包内收紧口径）。
        lines = _git_output_items(
            self.project_root,
            ["diff", "--name-only", f"HEAD...refs/heads/{branch}"],
            # 路径清单不 strip（item 69cbfd28dd62）：与 _detect_wip_overlap
            # 的主树侧脏清单（不 strip）求交口径对齐，占用者识别不漏判。
            strip=False,
        )
        if lines is None:
            return set()
        return set(lines)

    # ── 主树活交互会话只读探测（evo-add-maintree-interactive-session-attribution 1.1）──

    # 候选②：最近提交人启发的时间窗（小时）。窗口内存在与项目配置身份一致的
    # 提交且其触碰路径与散件相交 → 该工作流（活交互会话）大概率仍持有主树散件。
    _SESSION_COMMIT_WINDOW_HOURS = 24.0
    # 候选②：主源探测 ``git log`` 的提交数上限（code-review item
    # 9128aa74e497）。24h 窗口内 daemon 自动化直提交（daily self-review /
    # knowledge 审计 / todo 回写 / spec 入库等）高频发生，读取与传输发生在
    # 解析循环的 ``[fenix]`` 前缀过滤之前——上限让单次探测的最坏读取量有界，
    # 不再依赖 30s timeout 兜底才止血。截断语义与既有超时兜底同向 fail-open：
    # 窗口内提交超限时只看最新该条数，更早的候选命中被放弃 → 散件按无主走
    # 既有宽限升级，方向保守（宁按无主升级、不误吞散件），不新增误报。
    _SESSION_COMMIT_LOG_MAX = 500
    # 候选②：框架自动化直提交的主题前缀（code-review item 403f4df06d3e）。
    # daemon 的 daily self-review / evolution 标记回写 / knowledge 审计 /
    # todo 回写 / spec 入库 / hook / merge implementer 合并等自动化直提交
    # （含 wip checkpoint 合并后改写的 ``fenix(wip):`` → ``[fenix]`` 形，
    # 见 core/wip_checkpoint.py）与人共用同一 git 身份，且每日/高频发生——
    # 身份+近窗+路径交三重判据无法区分人与框架，过滤该前缀后只剩真人/交互
    # 会话提交参与归因（真人提交主题不带该前缀，不会误杀）。
    _FENIX_AUTOMATION_COMMIT_PREFIX = "[fenix]"
    # 候选③：交互会话 transcript 的 mtime 活跃窗（秒）——仍在被写入才算「活」。
    _SESSION_TRANSCRIPT_ACTIVE_SECONDS = 30 * 60
    # 候选③：单个 transcript 尾部扫描上限（字节）——只为散件路径提及相关性，
    # 不整读（transcript 可达 MB 级）。
    _SESSION_TRANSCRIPT_TAIL_BYTES = 256 * 1024
    # 候选③：至多检查的活跃 transcript 份数（按 mtime 新→旧取前 K）。
    _SESSION_TRANSCRIPT_MAX_SCAN = 5

    def _maintree_session_holders(self, overlap_files) -> list:
        """主树活交互会话只读探测（design 决策 1 的实现取舍）。

        在飞车道分支归因零命中后调用，尝试把主树直改散件归因到活交互会话：
        - 候选② git 最近提交人启发（主源）：项目配置身份（``git config``
          user.name/user.email）在近窗（24h）内有提交，且散件路径与其最近
          提交触碰集相交——身份 + 时间窗 + 路径交三重判据；
        - 候选③ 交互会话 transcript 活跃信号（辅源，②零命中时兜底）：
          ``~/.claude/projects/<主树路径 munge>`` 下 mtime 在活跃窗内的
          transcript 尾部出现散件路径提及——活跃窗 + 工作范围交叠判据。
        （候选①框架会话注册表/锁文件：本框架无交互会话注册机制，无可读
        句柄，按 design「若存在可读句柄」的取舍条件缺席。）

        任一源构成命中 MUST 含散件×会话的相关性信号（路径交/路径提及）——
        仅「存在活跃交互会话」MUST NOT 单独构成归因命中，否则真实滞留散件
        会被活跃会话吞掉。全程只读（git config/log、transcript 文件读），
        零命中/源缺失/任何异常返回 []（fail-open 回无主现状）；不触碰主树
        工作区/索引（对齐 :952「MUST NOT 为覆盖盲区引入主树写探测」）。
        """
        try:
            return self._maintree_session_holders_impl(
                sorted({str(p) for p in (overlap_files or []) if p})
            )
        except Exception:  # noqa: BLE001 — 探测是纯增量情报，任何异常 fail-open 回无主
            return []

    def _maintree_session_holders_impl(self, overlap: list) -> list:
        root = Path(self.project_root)
        overlap_set = set(overlap)
        if not overlap_set:
            return []
        hit = self._session_hit_recent_commit(root, overlap_set)
        if hit is None:
            hit = self._session_hit_transcript(root, overlap_set)
        return [hit] if hit is not None else []

    def _maintree_git_out(self, *args: str) -> "str | None":
        """主树只读 git 读取（config/log 等查询命令）；失败/超时返回 None。"""
        try:
            res = subprocess.run(
                ["git", "-C", str(self.project_root), *args],
                capture_output=True,
                text=True,
                # 显式 UTF-8（item edcc8c256b5b，对齐 _worktree_name_branch_pairs
                # 先例）：config user.name/log --name-only（quotePath 关闭）输出
                # 原样非 ASCII，text=True 缺省按 locale strict 解码，坏字节抛
                # UnicodeDecodeError（ValueError 子类）逃逸下方 except、被
                # _maintree_session_holders 外层吞掉致候选②主源整体失效。
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
        except (subprocess.TimeoutExpired, OSError):
            return None
        if res.returncode != 0:
            return None
        return res.stdout

    def _session_hit_recent_commit(self, root: Path, overlap_set: set) -> "dict | None":
        """候选②：git 最近提交人启发（身份一致 + 近窗提交 + 路径交）。

        返回会话归因 holders 条目 dict；零命中/源缺失（身份未配置、git 不可
        用；窗口内提交超 ``_SESSION_COMMIT_LOG_MAX`` 时按该条数截断、被截部分
        同向放弃）返回 None。纯机械：仅按 ``[fenix]`` 主题前缀排除框架自动化直提交
        （item 403f4df06d3e，防自动化提交冒充活交互会话吞散件）、不解析其余
        提交信息语义、不用 LLM 推导。
        """
        # 项目配置身份（候选②前置：两侧都未配置 → 无判据，源缺失放弃）
        name = (self._maintree_git_out("config", "--get", "user.name") or "").strip()
        email = (self._maintree_git_out("config", "--get", "user.email") or "").strip()
        if not name and not email:
            return None
        since = time.strftime(
            "%Y-%m-%dT%H:%M:%SZ",
            time.gmtime(time.time() - self._SESSION_COMMIT_WINDOW_HOURS * 3600),
        )
        # \x1e 分隔提交记录、\x1f 分隔头字段（author/committer 身份 + subject），
        # 头行后逐行文件名（--name-only，无 -M 不展开 rename 对）；quotePath
        # 关闭 + 反转义，与 _worktree_name_branch_pairs/_branch_changed_files
        # 同口径。
        out = self._maintree_git_out(
            "-c", "core.quotePath=false",
            "log",
            f"--since={since}",
            # -n 上限（item 9128aa74e497）：高频自动化直提交仓库的窗口内读取
            # 量有界；超限截断与超时兜底同向 fail-open 回无主（见
            # _SESSION_COMMIT_LOG_MAX 注释）。不叠加 ``--grep=[fenix]
            # --invert-grep`` 预过滤：``--grep`` 默认按整条提交消息做正则匹配
            # （``[fenix]`` 无 -F 会被当字符类），与解析循环「subject 行起始
            # 字面前缀」口径不一致，git 侧预过滤会误杀正文提及该词的真人提交。
            "-n", str(self._SESSION_COMMIT_LOG_MAX),
            "--pretty=format:%x1e%H%x1f%an%x1f%ae%x1f%cn%x1f%ce%x1f%s",
            "--name-only",
        )
        if not out:
            return None
        touched: set = set()
        matched = 0
        last_commit = ""
        for rec in out.split("\x1e"):
            lines = rec.splitlines()
            while lines and not lines[0].strip():
                lines.pop(0)
            if not lines:
                continue
            head = lines[0].split("\x1f")
            if len(head) < 6:
                continue
            sha, an, ae, cn, ce, subject = head[:6]
            if subject.startswith(self._FENIX_AUTOMATION_COMMIT_PREFIX):
                # 框架自动化直提交排除（code-review item 403f4df06d3e）：身份
                # 判据无法区分人与 daemon 自动化提交（共用同一 git 身份），散件
                # 路径恰与自动化提交触碰集（spec/knowledge、.fenix 等）相交会
                # 被误归因为活交互会话、holder=True 免于无主宽限升级——正是
                # :1194 声明 MUST NOT 的「活跃会话吞掉滞留散件」形态。先滤后
                # 判只会减少误归因（宁缺勿滥方向），不影响真人会话归因。
                continue
            # 路径清单不 strip（code-review item 97323e447155，对齐
            # _git_output_items strip=False 口径）：仅滤空行直用原文——strip 会
            # 截掉文件名自身的首尾空白，使该类散件路径与 overlap 求交恒失配，
            # 会话归因对该类路径确定性失效。
            files = {
                _unquote_git_path(ln)
                for ln in lines[1:]
                if ln
            }
            if not (
                self._identity_matches(an, ae, name, email)
                or self._identity_matches(cn, ce, name, email)
            ):
                continue
            matched += 1
            touched |= files
            if not last_commit:
                last_commit = f"{sha[:8]} {subject}"
        hits = sorted(overlap_set & touched)
        if not matched or not hits:
            # 身份匹配的近窗提交缺席，或散件与其触碰集零交——任一不满足都不
            # 构成命中（仅「近期有提交」MUST NOT 单独吞掉无主散件）。
            return None
        identity = f"{name} <{email}>" if name and email else (name or email)
        return {
            "run_ids": [],
            "spec": "",
            "branch": "",
            "worktree": str(root),
            "files": hits,
            "kind": "interactive-session",
            "session": {
                "identity": identity,
                "signals": ["recent-commit-path-intersection"],
                "recent_commits": matched,
                "window_hours": self._SESSION_COMMIT_WINDOW_HOURS,
                "last_commit": last_commit,
            },
        }

    @staticmethod
    def _identity_matches(got_name: str, got_email: str, want_name: str, want_email: str) -> bool:
        """提交人身份与项目配置身份一致（name/email 任一字段相等即算）。"""
        if want_name and got_name and got_name.strip() == want_name:
            return True
        if want_email and got_email and got_email.strip() == want_email:
            return True
        return False

    def _session_hit_transcript(self, root: Path, overlap_set: set) -> "dict | None":
        """候选③：交互会话 transcript 活跃信号（活跃窗 + 路径提及）。

        transcript 目录按 Claude Code 惯例（``~/.claude/projects/<主树路径
        munge>``，munge=``/``与``.``均替换为``-``）；目录不存在/无活跃
        transcript/尾部无
        散件路径提及均返回 None（源缺失或相关性不足，fail-open 回无主）。
        """
        home = Path.home()
        # [fenix-ignore:027b2c5e317f] munge 规则已实测核对：~/.claude/projects/ 真实目录名（如 -root-fenixd--claude-worktrees-<name>，146 个目录零字面点号）确认 / 与 . 均替换为 -，现有推导正确
        munged = str(root).replace("/", "-").replace(".", "-")
        tdir = home / ".claude" / "projects" / munged
        if not tdir.is_dir():
            return None
        now = time.time()
        active: list = []
        for p in tdir.glob("*.jsonl"):
            try:
                mtime = p.stat().st_mtime
            except OSError:
                continue
            if now - mtime <= self._SESSION_TRANSCRIPT_ACTIVE_SECONDS:
                active.append((mtime, p))
        if not active:
            return None
        active.sort(key=lambda t: t[0], reverse=True)
        for _mtime, p in active[: self._SESSION_TRANSCRIPT_MAX_SCAN]:
            tail = self._read_text_tail(p, self._SESSION_TRANSCRIPT_TAIL_BYTES)
            if not tail:
                continue
            # 双口径匹配（item 2709f79df0ba）：jsonl transcript 内字符串按 JSON
            # 编码，含中文/非 ASCII 的路径在文件里以 \uXXXX 转义字节序出现，与
            # 仓库相对路径的字面形不相等，单字面匹配对非 ASCII 路径恒漏判
            # （fail-open 回无主的覆盖盲区）。字面形之外并检其 JSON 转义形补齐
            # 覆盖；纯 ASCII 路径两形态相同，转义形并检为恒 False 的冗余、无副作用。
            mentions = sorted(
                q
                for q in overlap_set
                if q in tail or json.dumps(q, ensure_ascii=True)[1:-1] in tail
            )
            if mentions:
                return {
                    "run_ids": [],
                    "spec": "",
                    "branch": "",
                    "worktree": str(root),
                    "files": mentions,
                    "kind": "interactive-session",
                    "session": {
                        "identity": "",
                        "signals": ["transcript-active+path-mention"],
                        "transcript": str(p),
                        "active_within_seconds": self._SESSION_TRANSCRIPT_ACTIVE_SECONDS,
                    },
                }
        return None

    @staticmethod
    def _read_text_tail(path: Path, limit: int) -> str:
        """读文件尾部 ≤limit 字节并按 UTF-8 宽松解码（只为路径提及扫描）。"""
        try:
            with open(path, "rb") as f:
                f.seek(0, os.SEEK_END)
                size = f.tell()
                f.seek(max(0, size - limit))
                return f.read(limit).decode("utf-8", errors="replace")
        except OSError:
            return ""

    def _merge_tree_supported(self) -> bool:
        """``git merge-tree --write-tree`` 可用性一次性探测（进程内缓存）。

        以 ``HEAD HEAD`` 自合并试探（merge-tree 只读、不触索引与工作区）：git
        ≥ 2.38 接受 ``--write-tree`` 时退出码 0 且 stdout 首行为 tree oid；旧
        版不认识该选项，任何 locale 下都非 0 且无 oid 形态输出。按「退出码 +
        oid 形态」判定而非比对 ``unknown option`` 英文错误串——parse-options
        的报错文案可翻译，本地化 git（如 zh_CN 装了 translation）下旧版报错不
        含该串，按串判定会误判为支持并被类级缓存固化进程一生。探测结果类级缓
        存（多实例共享、进程一生只探一次），不支持时记一次性 WARNING（不刷屏），
        预演闸永久跳过。仅「拿到确定性结论」（支持 / 旧版确定性不支持）才固化
        缓存：探测异常（fork 失败、内存压力、被 timeout 打断等瞬时
        OSError/SubprocessError）不置探测完成位——本次按不支持保守回退现行
        行为，下次合回重试探测，避免瞬时故障把预演闸固化进程一生
        （item 29f26aec8c2d）。同口径（item 6740fc6400f4）：探测命令完成但
        失败时先以 ``rev-parse --verify HEAD`` 复核仓库健康——unborn HEAD、
        refs 损坏等仓库态故障与健康复核瞬时失败同样不固化缓存、下次合回
        重试，防异常仓库把同进程健康项目的预演闸一并永久跳过。
        """
        from core.worktree_manager import WorktreeManager  # lazy import to avoid cycle
        if not WorktreeManager._rehearsal_probe_done:
            try:
                res = subprocess.run(
                    [
                        "git",
                        "-C",
                        str(self.project_root),
                        "merge-tree",
                        "--write-tree",
                        "HEAD",
                        "HEAD",
                    ],
                    capture_output=True,
                    text=True,
                    # 显式 UTF-8（item ae288f9adc53，对齐同文件 6f235c189552 采集
                    # 点惯例）：text=True 缺省按 locale strict 解码，git 输出含
                    # 非 ASCII 时抛 UnicodeDecodeError（ValueError 子类），不在
                    # 下方 except (SubprocessError, OSError) 元组内，且本方法在
                    # _rehearse_merge_from_branch 的 try 之外调用，异常会穿出
                    # merge-back 主链。
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                    # 固化 C locale（item 7c9098abfdb3，与 _merge_once 同口径）：
                    # 本探测按「退出码 + oid 形态」判定本不受信息行翻译影响，
                    # 一并收口，消除与 _rehearse_merge_from_branch 的 locale
                    # 口径漂移歧义。
                    env={**os.environ, "LC_ALL": "C"},
                )
                # 支持的实证：退出码 0 且 stdout 首行为 40/64 位 hex tree oid
                # （--write-tree 的成功输出形态）；旧版/本地化报错文案均落不进
                # 该形态，跨 locale 稳定。
                oid_lines = res.stdout.strip().splitlines()
                tree_oid = oid_lines[0] if oid_lines else ""
                WorktreeManager._rehearsal_supported = (
                    res.returncode == 0
                    and len(tree_oid) in (40, 64)
                    and all(c in "0123456789abcdef" for c in tree_oid)
                )
            except (subprocess.SubprocessError, OSError) as probe_err:
                # 瞬时探测失败≠git 版本不支持（item 29f26aec8c2d）：fork 失败、
                # 内存压力、探测被 timeout 打断等瞬时故障若与「旧版不支持」同等
                # 固化缓存，预演闸会在进程余生永久跳过，语义冲突只能等真合并撞上
                # 才被发现、需重启 daemon 才能恢复。本次按不支持保守回退现行行为
                # （失败方向不变），但不置 _rehearsal_probe_done——下次合回重试
                # 探测；WARNING 与确定性不支持的「一次性」口径不同，按次记录以
                # 暴露探测链路异常。
                WorktreeManager._rehearsal_supported = False
                self.logger.warning(
                    "worktree_manager",
                    f"git merge-tree 支持性探测失败（瞬时异常：{probe_err}）— "
                    "本次预演闸跳过、行为回退现行，下次合回重试探测",
                )
            else:
                # 探测完成但失败时先区分「仓库态故障」与「版本能力缺失」再固化
                # （code-review item 6740fc6400f4）：unborn HEAD 空仓库、refs
                # 损坏等仓库态异常同样表现为退出码非 0 且 stdout 无 oid，与
                # 「git < 2.38」不可区分——若直接固化探测完成位，类级缓存会
                # 把同进程其他健康项目的预演闸一并永久跳过（直到 daemon 重启
                # 才恢复）。以 `rev-parse --verify HEAD` 复核仓库健康：仓库不
                # 健康、或健康复核自身瞬时失败 → 按瞬时失败处理（本次回退现行
                # 行为、不置探测完成位、下次合回重试；WARNING 按次留痕，与
                # 上方瞬时异常分支同口径）；仓库健康 → 失败可归因到版本能力
                # （git < 2.38），按确定性结论固化并记一次性 WARNING（不刷屏，
                # 口径不变）。
                try:
                    health = subprocess.run(
                        [
                            "git",
                            "-C",
                            str(self.project_root),
                            "rev-parse",
                            "--verify",
                            "HEAD",
                        ],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=30,
                        env={**os.environ, "LC_ALL": "C"},
                    )
                    repo_healthy = health.returncode == 0
                except (subprocess.SubprocessError, OSError):
                    # 健康复核自身瞬时失败：无法把 merge-tree 失败归因到版本
                    # 能力，一律按瞬时失败处理（不固化，宁多探一次不多固化）。
                    repo_healthy = False
                if not repo_healthy:
                    WorktreeManager._rehearsal_supported = False
                    self.logger.warning(
                        "worktree_manager",
                        "git merge-tree 支持性探测失败（仓库态异常：HEAD 不可解"
                        "析或健康复核瞬时失败）— 本次预演闸跳过、行为回退现行，"
                        "下次合回重试探测",
                    )
                else:
                    # 仓库健康的确定性结论（支持 / git < 2.38 确定性不支持）
                    # 才固化类级缓存。
                    WorktreeManager._rehearsal_probe_done = True
                    if not WorktreeManager._rehearsal_supported:
                        self.logger.warning(
                            "worktree_manager",
                            "git merge-tree --write-tree 不可用（需 git ≥ 2.38）— "
                            "merge 预演闸跳过，行为回退现行",
                        )
        return WorktreeManager._rehearsal_supported

    def _rehearse_merge_from_branch(self, branch: str) -> Optional[MergeConflictInfo]:
        """真合并前只读预演（add-merge-tree-rehearsal D1/D2/D4）。

        在 ``_main_tree_lock`` 内、stash 之前调用。以 ``git merge-tree --write-tree
        --name-only HEAD <branch>`` 预演分支并入主树的结果：

        - 返回 ``None``：放行——零冲突，或预演检出冲突全部为构建产物/被 .gitignore
          忽略的 DU 运行时草稿（这两类在现行真合并里由既有产物/ignored 自愈收口，
          行为不变）；
        - 返回 ``MergeConflictInfo``（``rehearsed=True``）：预演检出语义冲突，主树
          未被 stash/merge/abort 触碰，调度层据此直通 repair 通道。

        git 不支持 merge-tree、或预演命令失败/超时时同样返回 ``None``（保守：
        宁可行现行行为，不因预演故障误拦合并）。预演自身不修改主树与分支的任何
        状态（merge-tree 只读、不触索引与工作区）。
        """
        if not self._merge_tree_supported():
            return None
        try:
            res = subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.project_root),
                    "merge-tree",
                    "--write-tree",
                    "--name-only",
                    "HEAD",
                    # refs/heads 显式限定（code-review item d40c21c3ece3）：DWIM
                    # 解析 refs/tags 先于 refs/heads，实现分支被同名 tag 遮蔽时
                    # 预演会对 tag 指向的错误提交求冲突集；裸名不可解时命令失败
                    # → 按既有失败降级返回 None 放行现行流程（对齐 merge-base
                    # 幂等判定与 _branch_changed_files 的同族收紧口径）。
                    f"refs/heads/{branch}",
                ],
                capture_output=True,
                text=True,
                # 显式 UTF-8（item 6f235c189552，对齐 _worktree_name_branch_pairs
                # 先例）：冲突路径非 ASCII 时 text=True 缺省按 locale strict 解码，
                # 坏字节抛 UnicodeDecodeError（ValueError 子类）逃逸下方 except、
                # 穿出 merge_back_from_branch 闸门段。
                encoding="utf-8",
                errors="replace",
                timeout=60,
                # 固化 C locale（item 7c9098abfdb3，与 _merge_once 同口径）：
                # _parse_merge_tree_conflict_paths 对输出形态（首行 oid、空行
                # 终止、CONFLICT 前缀终止）依赖英文 marker，本地化 git 翻译
                # 信息行时冲突路径清单会吸入信息行或漏判终止。
                env={**os.environ, "LC_ALL": "C"},
            )
        except (subprocess.TimeoutExpired, OSError):
            return None
        if res.returncode == 0:
            # 零冲突：放行现行真合并流程（逐字节不变）
            return None
        conflict_paths = self._parse_merge_tree_conflict_paths(res.stdout)
        if not conflict_paths:
            return None
        # 分类复用产物路径判定器实例（evo-merge-back-wip-artifact-scope D3）：
        # 非产物路径全部为被忽略的 DU 运行时草稿时才放行，其余视为语义冲突
        # 直通 repair。
        non_artifact = self._artifacts.non_artifacts_in(conflict_paths)
        if not non_artifact:
            return None
        # 单条批量 check-ignore（item 2bde1727f26c，对齐 _backup_untracked_spec_files
        # 批量口径）：不在 _main_tree_lock 内逐冲突路径起子进程、线性放大主树
        # 全局合并锁持锁时长。布尔语义不变（全部命中被忽略子集才放行）。
        if self._rehearsed_paths_all_ignored_du(non_artifact):
            return None
        # 语义冲突：主树零污染直通 repair。冲突清单只保留语义路径（与 abort 后
        # 分类一致——产物路径由框架自愈负责，不污染 repair agent 的冲突上下文）。
        self.logger.info(
            "worktree_manager",
            f"Merge rehearsal detected semantic conflicts for branch '{branch}': "
            f"{len(non_artifact)} path(s) {non_artifact} (total {len(conflict_paths)})"
            f" — direct to repair lane, main tree untouched",
        )
        return MergeConflictInfo(
            False,
            f"Semantic merge conflicts detected by pre-merge rehearsal "
            f"({len(non_artifact)} path(s))",
            conflict_paths=non_artifact,
            self_heal_applicable=False,
            has_semantic_conflict=True,
            rehearsed=True,
        )

    def _parse_merge_tree_conflict_paths(self, stdout: str) -> list:
        """解析 ``merge-tree --write-tree --name-only`` 输出中的冲突路径清单。

        冲突时输出结构：首行为结果 tree oid，其后冲突路径每行一个，空行后为
        信息行（Auto-merging / CONFLICT ...）。rename 双胞胎的 base 旧路径与
        两侧新路径都会列出——与 ``_collect_conflict_paths``（git status --porcelain
        的 rename ``old -> new`` 双胞胎两侧都计入）口径一致。
        """
        paths: list = []
        for line in stdout.splitlines()[1:]:
            if not line.strip():
                break
            if line.startswith("CONFLICT"):
                break
            # 与同文件其余 git 文本输出解析（_detect_wip_overlap /
            # _backup_untracked_spec_files）同口径反转义 quotePath 转义形：
            # 非 ASCII 冲突路径残留带引号八进制转义形时，_artifacts.is_artifact
            # 与 _rehearsed_paths_all_ignored_du（check-ignore）拿到的是转义字面量，
            # 判定必然失真，被忽略草稿会被误判为语义冲突直通 repair。
            # 行不 strip（item 2545635b91fa，对齐 _git_output_items strip=False
            # 与 _collect_unmerged_paths 的「路径清单不 strip」纪律）：空格非可
            # 引号字符，git 对含首/尾空格的文件名原样输出，strip 会截掉文件名
            # 自身的首尾空白致路径失配，产物判定与 check-ignore pathspec 均不
            # 命中，产物冲突/被忽略草稿被误分类为语义冲突直通 repair。
            paths.append(_unquote_git_path(line))
        return [p for p in paths if p]

    def _rehearsed_paths_all_ignored_du(self, paths: list) -> bool:
        """预演分类（批量）：非产物冲突路径是否全部为「被 .gitignore 忽略的
        运行时草稿」。

        与 abort 后 ``_resolve_ignored_modify_delete_conflicts``（仅处理 DU——
        主树删除、分支修改）口径衔接：合法的可忽略形态是主树侧**已提交删除**
        （DU），此时该路径不在 HEAD 索引中。

        批量口径（item 2bde1727f26c，对齐 _backup_untracked_spec_files）：本
        分类在 _rehearse_merge_from_branch 持 _main_tree_lock 期间执行，逐路径
        起子进程的数量随冲突路径线性增长会无谓拉长主树全局合并锁持锁时长，
        收敛为单条 ``check-ignore -z --stdin``（NUL 分隔免路径歧义、-z 免
        core.quotePath 转义；不带 -q 以便按输出回填命中子集）。

        tracked 复核（code-review item ca06c56b595b）：``git check-ignore`` 只
        对照忽略规则、不查索引——被跟踪却命中 .gitignore 规则的路径若在预演中
        产生冲突（如 UU：主树修改 × 分支修改），单看 check-ignore 会被误判为
        「被忽略 DU 草稿」而放行。故对 check-ignore 全命中子集再以单条
        ``ls-files -z -- :(literal)...``（与 _backup_untracked_spec_files 同款
        批量采集，复用 item 198a795d56e6 helper）复核索引：仅「check-ignore
        命中 **且** 不在索引」才视为可忽略草稿；仍 tracked 的路径判为语义冲突
        直通——真合并中 ``_resolve_ignored_modify_delete_conflicts`` 仅接受 DU
        状态码，同样不适用（多耗一轮 merge、归因链路变长，但不再误放行）。
        任一命令失败/超时保守返回 False（与旧单路径版命令失败语义一致）。
        """
        if not paths:
            return True
        try:
            chk = subprocess.run(
                ["git", "-C", str(self.project_root), "check-ignore", "-z", "--stdin"],
                input="\0".join(paths),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
        except (subprocess.TimeoutExpired, OSError):
            return False
        if chk.returncode not in (0, 1):
            return False
        ignored = {ln for ln in chk.stdout.split("\0") if ln}
        if not all(p in ignored for p in paths):
            return False
        # tracked 复核（item ca06c56b595b）：check-ignore 不查索引，被跟踪却
        # 命中忽略规则的路径不能放行。ls-files 失败按无法判定保守返回 False。
        tracked = _git_output_items(
            self.project_root,
            ["ls-files", "-z", "--"] + [f":(literal){p}" for p in paths],
            nul=True,
        )
        if tracked is None:
            return False
        return not set(tracked).intersection(paths)

    def rehearsal_conflict_paths(self, branch: str) -> list:
        """救回路径的冲突文件集查询（evo-add-codefix-mergeback-conflict-salvage 1.2）。

        复用 ``_rehearse_merge_from_branch`` 的 git merge-tree 只读预演，返回
        该分支并入主树的语义冲突路径清单（构建产物/被忽略 DU 草稿已过滤——与
        ``rehearsed=True`` 返回值携带的 ``conflict_paths`` 同一口径）；零冲突
        或预演不可用（git 不支持 merge-tree / 预演失败/超时）返回空清单。

        供 code-fix 编排的合回冲突救回（组粒度回收）判定「提交是否触碰冲突
        文件」；调用方拿到空清单时 MUST 保守放弃回收（无法判定可回收性时不
        做无据归属）。与真合并同持 ``_main_tree_lock``：只读不写，复用既有
        锁语义、不新增锁（与并行 evo 合回自然串行，不争锁死等）。
        """
        with self._main_tree_lock:
            info = self._rehearse_merge_from_branch(branch)
        if info is None:
            return []
        return list(getattr(info, "conflict_paths", []) or [])

    def _merge_back_from_branch_locked(self, branch: str) -> MergeConflictInfo:
        """merge_back_from_branch 的实现体，调用方必须已持有 _main_tree_lock。

        Returns: ``MergeConflictInfo``——兼容 ``(bool, str)`` 解包，额外携带
        冲突路径清单与语义冲突分类（add-merge-back-repair-lane D1，供调度层
        决定是否进入 repair 通道）。
        """
        backup = None  # TimeoutExpired 早于备份创建时 except 分支的兜底初值
        try:
            # Idempotency check: is branch already an ancestor of HEAD?
            ancestor = subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.project_root),
                    "merge-base",
                    "--is-ancestor",
                    # refs/heads 显式限定（code-review item ec768810aff1）：DWIM
                    # 解析 refs/tags 先于 refs/heads，实现分支被同名 tag 遮蔽时
                    # 幂等判定会对 tag 对象求祖先关系，可能误返回 0 走 already
                    # merged 早退（交付未合回却被记成功）。对齐 queries.
                    # branch_exists/branch_tip 的同族收紧口径。
                    f"refs/heads/{branch}",
                    "HEAD",
                ],
                capture_output=True,
                text=True,
                # 显式 UTF-8（item 8b72d5824f19，对齐 _maintree_git_out 先例）：
                # text=True 缺省按 locale strict 解码，输出含非 ASCII 时抛
                # UnicodeDecodeError 落入末尾通用 except，解码错误顶替真实归因。
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            if ancestor.returncode == 0:
                self.logger.info(
                    "worktree_manager",
                    f"Branch '{branch}' already merged — skipping merge-back",
                )
                return MergeConflictInfo(True, "already merged")

            # WIP 塌缩（add-impl-wip-checkpoint D4）：merge-back 前把分支上的
            # ``fenix(wip):`` 前缀提交塌缩为单提交——主树历史零 WIP 污染。
            # 无 WIP 提交时零动作（常规成功路径逐字节现行行为）；失败仅
            # WARNING 降级，merge-back 以未塌缩分支继续（D6）。塌缩是分支
            # 引用级 soft-reset 语义操作，文件内容逐字节不变。
            collapse_wip_commits(self.project_root, branch, self.logger)

            # merge 前按 implementer 分支新增路径，把主树中冲突的 untracked 文件移开
            # （Layer 2 兜底，fix-merge-untracked-guard 泛化）：即使 spec 未被
            # ensure_spec_committed 提交、或产物路径有污染，也不让 merge 因 untracked 冲突死锁。
            backup = self._backup_untracked_spec_files(branch)
            head_proc = subprocess.run(
                ["git", "-C", str(self.project_root), "rev-parse", "HEAD"],
                capture_output=True,
                text=True,
                # 显式 UTF-8（item 8b72d5824f19，同上口径收口）。
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            head_before = head_proc.stdout.strip()
            if head_proc.returncode != 0:
                # 命令失败（index.lock 争用、git 瞬时不可用等）与「空输出」不可
                # 混同：head_before 为空会使 _post_merge_finalize 的
                # ``if head_before:`` 静默跳过 _purge_ignored_brought_in——该
                # purge 承担防「ignored 草稿随分支带回→主树再度变脏→撞车循环
                # 重启」的职责，跳过必须在日志可循（对齐 stash_guard.py
                # a14b215ba4d4 同款职责失败留痕口径）。rev-parse 失败时
                # old_head 基线缺失，purge 的 ``{old_head}..HEAD`` 枚举本就无从
                # 成立，跳过属正确降级，此处只补留痕。
                self.logger.warning(
                    "worktree_manager",
                    f"Purge ignored brought-in skipped: pre-merge HEAD "
                    f"baseline unavailable (rev-parse failed: "
                    f"{(head_proc.stderr or head_proc.stdout).strip()})",
                )

            # Merge with --no-ff to preserve worktree history
            # 三处（merge 本体 + 两处自愈重试）逐字相同的命令构造收拢为单一局部
            # 实现（code-review item 06b1faf04c61）：--no-ff + -m 文案 + C locale
            # env + timeout 一处维护，后续调 merge 参数不再需三处同步改、杜绝
            # 口径漂移。调用点的日志、错误分支与返回值语义不变。
            def _merge_once(merge_branch: str):
                return subprocess.run(
                    [
                        "git",
                        "-C",
                        str(self.project_root),
                        "merge",
                        "--no-ff",
                        # refs/heads 显式限定（code-review item ec768810aff1）：裸
                        # 短名会被同名 tag 遮蔽，merge 作用到 tag 指向的错误内容；
                        # 对齐包内 queries 已收紧口径。-m 文案仍记短分支名，主树
                        # 提交历史零变化。
                        f"refs/heads/{merge_branch}",
                        "-m",
                        f"[fenix] merge implementer branch {merge_branch}",
                    ],
                    capture_output=True,
                    text=True,
                    # 显式 UTF-8（item dc465c9ff921，对齐同文件 8b72d5824f19 采集
                    # 点惯例）：text=True 缺省按 locale strict 解码，merge 输出
                    # 含非 ASCII 路径/译文时抛 UnicodeDecodeError（ValueError
                    # 子类），被外层兜底 except 按「merge 执行失败」处置，真实
                    # 冲突归因被解码异常顶替、_parse_merge_blockers 拿不到冲突
                    # 输出导致三级自愈失联。
                    encoding="utf-8",
                    errors="replace",
                    timeout=120,
                    # 固化 C locale（同 queries.create_worktree_on_branch 先例）：DRY
                    # 拒绝的 "would be overwritten by merge" 是 git 可翻译串（unpack-
                    # trees），本地化下 _parse_merge_blockers 的英文 marker 落空，两个
                    # merge 前自愈永不触发。C locale 无翻译目录，报错恒为英文。
                    env={**os.environ, "LC_ALL": "C"},
                )

            result = _merge_once(branch)
            if result.returncode != 0:
                error = (
                    result.stderr.strip()
                    or result.stdout.strip()
                    or f"exit code {result.returncode}"
                )
                # DRY 自愈（fix-merge-dirty-ignored-draft）：主树被 ignore 的 tracked
                # 运行时草稿带未提交修改、而 merge 需写该路径时，git 直接拒绝且不进入
                # 冲突态（_resolve_ignored_modify_delete_conflicts 覆盖不到）。移出后重试。
                blockers = self._parse_merge_blockers(error)
                if blockers:
                    # 组合自愈（code-review item 96a746895319）：两级入口对整个
                    # blocker 集合都是全有全无判定（untrack 要求全部路径被 ignore、
                    # identical 要求全部路径与分支内容字节级一致），混合 blocker
                    # （ignored 运行时草稿 + 与分支内容相同的 tracked 文件）会互相
                    # 否定、逐路径本可自动解死的合回被推入冲突失败路径。先整批尝试
                    # （纯同因集合保持既有单提交行为）；两级都判 False 时按路径维度
                    # 拆分，以单路径清单复用各入口既有逐路径语义（依次 untrack→
                    # discard-identical），全部处置成功才重试 merge；整批自愈成功
                    # 但重试仍失败时重析新 error 再评估第二级，不再因 elif 短路让
                    # 第二级自愈同轮失联。
                    healed = False
                    if self._untrack_ignored_local_changes(blockers):
                        healed = True
                    elif self._discard_identical_local_changes(blockers, branch):
                        healed = True
                    else:
                        unresolved = []
                        for path in blockers:
                            if self._untrack_ignored_local_changes([path]):
                                continue
                            if not self._discard_identical_local_changes([path], branch):
                                unresolved.append(path)
                        healed = not unresolved
                    if healed:
                        result = _merge_once(branch)
                        if result.returncode != 0:
                            error = (
                                result.stderr.strip()
                                or result.stdout.strip()
                                or f"exit code {result.returncode}"
                            )
                            blockers = self._parse_merge_blockers(error)
                            if blockers and self._discard_identical_local_changes(
                                blockers, branch
                            ):
                                result = _merge_once(branch)
            if result.returncode == 0:
                # merge 已落地（HEAD 前移、内容已进主树，code-review item
                # 9518e4be1085）：以下辅助步骤只做清理/重建，任何抛错仅
                # warning 降级——不得落入文件末尾通用 except 被误报成合回冲突
                # （否则调用方按冲突清理 worktree，主树与台账状态从此分叉）。
                self._post_merge_finalize(backup, head_before, "主成功路径")
                self.logger.info(
                    "worktree_manager",
                    f"Merged branch '{branch}' into main tree",
                )
                return MergeConflictInfo(True, "")

            error = (
                result.stderr.strip() or result.stdout.strip() or f"exit code {result.returncode}"
            )
            self.logger.error(
                "worktree_manager",
                f"Merge failed for branch '{branch}': {error}",
            )
            # 构建产物冲突自愈（add-v3-spec-quick-switch / add-project-description
            # 事故治理）：实现分支各自重建 dist，内容哈希文件名跨分支必然
            # rename/delete 打架——这不是语义冲突。全部冲突路径位于构建产物目录时，
            # dist 整目录对齐实现分支版本（含本 spec 功能构建）并完成 merge；
            # dist 与合并后 src 的最终一致性由后续"merge 后从 src 重建"刷新。
            # 先于 ignored-DU 自愈跑：其判定为只读收集、解决精确（含产物 DU），
            # 而 ignored 自愈会先 rm --cached 改变冲突态、校验失败时 abort 整个
            # merge——若它先行，产物 DU 场景轮不到本自愈（add-dashboard-
            # incremental-data 目录重命名事故根因之二）。
            if self._resolve_build_artifact_conflicts():
                # 自愈返回 True 即 merge 已提交（code-review item 40eb004b263b）：
                # 辅助步骤与主成功路径同口径（_post_merge_finalize 单一实现）。
                self._post_merge_finalize(backup, head_before, "build-artifact 自愈后")
                self.logger.info(
                    "worktree_manager",
                    f"Merge conflict self-healed (build artifacts aligned to "
                    f"HEAD, rebuilt from merged src afterwards) for branch "
                    f"'{branch}'",
                )
                return MergeConflictInfo(
                    True,
                    "",
                    self_heal_applicable=True,
                    self_heal_succeeded=True,
                )
            # merge 冲突自愈（fix-merge-modify-delete-ignored）：modify/delete 冲突
            # 且全部冲突路径都是 .gitignore 忽略的运行时草稿时，采纳主树侧的删除。
            # 场景：run-result 类草稿在移出版本控制前派生的旧分支上被改动，与主树的
            # 删除相撞——被忽略的草稿不是交付物，不应让 merge-back 死锁。
            healed, heal_aborted_midway = (
                self._resolve_ignored_modify_delete_conflicts()
            )
            if healed:
                # 自愈返回 True 即 merge 已提交（code-review item 40eb004b263b）：
                # 辅助步骤与主成功路径同口径（_post_merge_finalize 单一实现）。
                self._post_merge_finalize(backup, head_before, "ignored-DU 自愈后")
                self.logger.info(
                    "worktree_manager",
                    f"Merge conflict self-healed (modify/delete on ignored files) "
                    f"for branch '{branch}'",
                )
                return MergeConflictInfo(
                    True,
                    "",
                    self_heal_applicable=True,
                    self_heal_succeeded=True,
                )
            # ── 语义冲突分类收集（add-merge-back-repair-lane D1）────────────
            # 两级自愈均不适用（冲突含非产物语义文件）时，在 abort **之前**采集
            # unmerged 冲突路径清单，并判定是否仍含语义冲突。返回的
            # MergeConflictInfo 携带结构化分类，供调度层决定是否进入 repair 通道；
            # 主树 abort 后保持干净（merge --abort 本身幂等，重复 abort 无害）。
            if heal_aborted_midway:
                # 自愈失败出口已就地 merge --abort（code-review item
                # 636abf350e2b）：挂起合并态连同 unmerged 冲突路径清单已随
                # abort 清除，此刻采集只能得到空集——跳过采集，结构化分类
                # 置空并在 error 文案注明，让下游可区分归因（命中形态恰是
                # 「真实交付物 DU 冲突」这类最需转 repair 车道的语义冲突，
                # 不能静默呈现为「无冲突信息」）。下方 merge --abort 兜底
                # 仍执行：自愈侧 abort 是 best-effort，万一残留半合并态由此
                # 清掉（幂等，重复 abort 无害）。
                conflict_paths = []
                self.logger.warning(
                    "worktree_manager",
                    f"Ignored-DU self-heal aborted in place for branch "
                    f"'{branch}' — unmerged conflict paths were cleared with "
                    f"the abort, conflict classification unavailable",
                )
                error += (
                    "; ignored-DU self-heal aborted in place: unmerged "
                    "conflict paths were cleared with the abort, conflict "
                    "classification unavailable"
                )
            else:
                conflict_paths = self._collect_conflict_paths()
            self_heal_applicable = bool(conflict_paths) and all(
                self._artifacts.is_artifact(p) for p in conflict_paths
            )
            has_semantic_conflict = any(
                not self._artifacts.is_artifact(p) for p in conflict_paths
            )
            if conflict_paths:
                self.logger.warning(
                    "worktree_manager",
                    f"Merge conflict not self-healable for branch '{branch}': "
                    f"{len(conflict_paths)} path(s), "
                    f"semantic={has_semantic_conflict} — collecting for repair decision",
                )
            # Abort the merge so main tree is left clean for retry
            abort = subprocess.run(
                ["git", "-C", str(self.project_root), "merge", "--abort"],
                capture_output=True,
                text=True,
                # 显式 UTF-8（item 8b72d5824f19，同上口径收口）：abort 的 stderr
                # 仅透传进 error 文案，解码失败会吞掉真实 abort 失败原因。
                # 不固化 LC_ALL=C：abort 输出不参与英文 marker 解析，仅日志透传。
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            # abort 自身失败可见性（code-review item 7480e064baab）：abort 非 0
            # （索引锁残留、非常规冲突态）时主树仍带 unmerged 条目，后续
            # restore_after_merge 的 stash pop 会随之失败——warning 记录并把
            # 「主树可能仍处冲突态」写进 error 文案，让下游告警能区分归因。
            if abort.returncode != 0:
                abort_err = abort.stderr.strip() or f"exit code {abort.returncode}"
                # 「无合并可 abort」≠「冲突残留」（code-review item 1e6e188c3891）：
                # merge 以 DRY 拒绝等方式失败时主树从未进入冲突态（无 MERGE_HEAD），
                # abort 恒非 0（There is no merge to abort）——此时归因「conflicted
                # state」是失真诊断。仅经 status --porcelain 复查确有 unmerged 条目
                # 才保留该归因；无残留只附中性说明。复查失败不可证伪 → 保守沿用
                # 原归因。
                status = subprocess.run(
                    ["git", "-C", str(self.project_root), "status", "--porcelain"],
                    capture_output=True,
                    text=True,
                    # 显式 UTF-8（item 8b72d5824f19）：quotePath=false 且冲突路径
                    # 含非 ASCII 时 porcelain 原样输出非 ASCII 字节，text=True
                    # 缺省按 locale strict 解码抛 UnicodeDecodeError（ValueError），
                    # 被末尾通用 except 捕获后调用方看到的是解码错误而非真实
                    # merge/abort 归因。
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                )
                # porcelain v1 的 unmerged XY 码全集（DD/AU/UD/UA/DU/AA/UU）
                unmerged_codes = {"DD", "AU", "UD", "UA", "DU", "AA", "UU"}
                if status.returncode == 0:
                    still_conflicted = any(
                        ln[:2] in unmerged_codes for ln in status.stdout.splitlines()
                    )
                else:
                    still_conflicted = True
                if still_conflicted:
                    self.logger.warning(
                        "worktree_manager",
                        f"merge --abort failed for branch '{branch}': {abort_err} — "
                        f"main tree may still be in a conflicted state",
                    )
                    error = (
                        f"{error}; merge --abort failed ({abort_err}): "
                        f"main tree may still be in a conflicted state"
                    )
                else:
                    self.logger.warning(
                        "worktree_manager",
                        f"merge --abort failed for branch '{branch}': {abort_err} — "
                        f"no merge in progress, main tree not in a conflicted state",
                    )
                    error = (
                        f"{error}; merge --abort failed ({abort_err}): "
                        f"no merge in progress, main tree not in a conflicted state"
                    )
            # 恢复被移开的 untracked 文件（不丢数据，供下一轮重试）
            # 回移失败不掩盖冲突归因（与 TimeoutExpired 分支/末尾通用 except
            # 分支同口径）：_restore_backup 逐文件只捕 OSError，备份目录无读
            # 权限或被并发删除时 rglob 迭代抛 OSError 会穿出，把携带
            # conflict_paths/self_heal_applicable 的结构化归因顶替成裸异常。
            try:
                self._restore_backup(backup)
            except Exception as restore_err:  # noqa: BLE001 — 回移失败不掩盖冲突归因
                self.logger.warning(
                    "worktree_manager",
                    f"merge-back 冲突失败后回移备份失败，用户文件滞留备份目录"
                    f"待人工处理：backup='{backup}'：{restore_err}",
                )
            return MergeConflictInfo(
                False,
                error,
                conflict_paths=conflict_paths,
                self_heal_applicable=self_heal_applicable,
                has_semantic_conflict=has_semantic_conflict,
            )

        except subprocess.TimeoutExpired as e:
            # 超时收口（code-review item 80e2f0795662，与既有失败路径对齐）：
            # merge 子进程被杀后索引/工作区可能停在半合并（unmerged）态——不
            # abort 会让后续 restore_after_merge 的 stash pop 失败或告警失真；
            # 已移开的 untracked 备份也不归还，会在 .fenix/merge-backup 下无限
            # 期残留。abort 幂等（无合并进行时静默失败），自身异常不再外抛。
            abort_err = ""
            try:
                abort = subprocess.run(
                    ["git", "-C", str(self.project_root), "merge", "--abort"],
                    capture_output=True,
                    text=True,
                    # 显式 UTF-8（item 8b72d5824f19，同上口径收口）：解码失败会
                    # 吞掉收口分支里真实 abort/超时的失败原因。
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                )
                if abort.returncode != 0:
                    abort_err = (
                        abort.stderr.strip() or f"exit code {abort.returncode}"
                    )
            except Exception:  # noqa: BLE001 — abort 失败不掩盖原始超时错误
                abort_err = "merge --abort itself raised"
            if abort_err:
                # abort 失败可见性（code-review item 7480e064baab）：主树可能
                # 仍处半合并态，记录并追加进 error 文案让下游告警能区分归因。
                self.logger.warning(
                    "worktree_manager",
                    f"merge --abort failed after merge timeout: {abort_err} — "
                    f"main tree may still be in a conflicted state",
                )
            if backup is not None:
                # 回移失败不掩盖原始超时归因（code-review item 53854b7ae021，与
                # 末尾通用 except 分支同口径）：超时失败路径与其余失败路径一致
                # 收敛为 MergeConflictInfo，滞留备份目录仅 WARNING 留痕交人工。
                try:
                    self._restore_backup(backup)
                except Exception as restore_err:  # noqa: BLE001 — 回移失败不掩盖超时归因
                    self.logger.warning(
                        "worktree_manager",
                        f"merge-back 超时后回移备份失败，用户文件滞留备份目录"
                        f"待人工处理：backup='{backup}'：{restore_err}",
                    )
            # 错误文案反映真正超时的命令与时限（code-review item 50597755297c）：
            # try 块内 merge-base/rev-parse/备份采集等子命令各带 timeout=30，只有
            # merge 本体是 120——硬编码 "git merge ... 120s" 会把前置阶段超时误
            # 归因给 merge 步骤，误导排障方向。
            cmd = e.cmd if isinstance(e.cmd, str) else " ".join(e.cmd or ["git"])
            timeout_error = f"git command timed out after {e.timeout}s: {cmd}"
            if abort_err:
                timeout_error += (
                    f"; merge --abort failed ({abort_err}): "
                    f"main tree may still be in a conflicted state"
                )
            return MergeConflictInfo(False, timeout_error)
        except Exception as e:
            # 兜底可见性（code-review item afad828153e2）：本方法其余失败路径
            # （merge 失败、abort 失败、超时）都落日志，唯独这里原样静默——进入
            # 该兜底意味着 try 块内非 subprocess 的意外异常（如
            # _rebuild_dist_after_merge、_drop_backup 抛错），事后只能靠 str(e)
            # 盲猜。返回前记录 branch 与堆栈，与其余失败路径可观测性口径一致。
            self.logger.error(
                "worktree_manager",
                f"Unexpected error during merge-back of branch '{branch}': "
                f"{e}\n{traceback.format_exc()}",
            )
            # 意外异常收口（code-review item def58bf1aa16，与 TimeoutExpired 分支
            # 对齐）：异常可能落在 _backup_untracked_spec_files 已把主树 untracked
            # 文件移入备份目录之后，甚至 merge 已进冲突态之后——只记日志会让用户
            # 文件无限期滞留备份目录且无位置提示、主树残留半合并态。abort 幂等
            # （无合并进行时静默失败），收口失败均不掩盖原始异常。
            abort_err = ""
            try:
                abort = subprocess.run(
                    ["git", "-C", str(self.project_root), "merge", "--abort"],
                    capture_output=True,
                    text=True,
                    # 显式 UTF-8（item 8b72d5824f19，同上口径收口）：解码失败会
                    # 吞掉收口分支里真实 abort/超时的失败原因。
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                )
                if abort.returncode != 0:
                    abort_err = (
                        abort.stderr.strip() or f"exit code {abort.returncode}"
                    )
            except Exception:  # noqa: BLE001 — abort 失败不掩盖原始异常
                abort_err = "merge --abort itself raised"
            if abort_err:
                self.logger.warning(
                    "worktree_manager",
                    f"merge --abort failed after unexpected merge-back error: "
                    f"{abort_err} — main tree may still be in a conflicted state",
                )
            if backup is not None:
                try:
                    self._restore_backup(backup)
                except Exception as restore_err:  # noqa: BLE001 — 回移失败不掩盖原始异常
                    self.logger.warning(
                        "worktree_manager",
                        f"merge-back 意外异常后回移备份失败，用户文件滞留备份目录"
                        f"待人工处理：backup='{backup}'：{restore_err}",
                    )
            return MergeConflictInfo(False, str(e))

    def _post_merge_finalize(self, backup, head_before: str, heal_label: str) -> None:
        """merge 成功后的统一收尾（code-review item 499c99da7d6a）。

        ``_merge_back_from_branch_locked`` 三条成功出口（主成功路径 /
        build-artifact 自愈后 / ignored-DU 自愈后）共用单一实现，防三份副本
        增删收尾步骤时漂移。序列：``_drop_backup`` → 条件性
        ``_purge_ignored_brought_in`` → ``_rebuild_dist_after_merge``。

        任一步失败仅 WARNING 降级——不得外抛被调用方误报成合回冲突（否则
        调用方按冲突清理 worktree，主树与台账状态从此分叉，同主成功路径
        注释口径）。``heal_label`` 区分日志归因（哪条成功出口）。
        """
        try:
            self._drop_backup(backup)
        except Exception as e:  # noqa: BLE001 — 清理失败不否定已落地的 merge
            self.logger.warning(
                "worktree_manager",
                f"merge-back 后备份清理意外失败（保留备份供人工裁决）：{e}",
            )
        # merge 成功后把随分支带回 tracked 的 ignored 草稿移出（防撞车循环重启）
        if head_before:
            try:
                self._purge_ignored_brought_in(head_before)
            except Exception as e:  # noqa: BLE001 — 清理失败不否定已落地的 merge
                self.logger.warning(
                    "worktree_manager",
                    f"merge-back 后 ignored 草稿清理意外失败（忽略继续）：{e}",
                )
        # dist 冲突根治 B：触碰 static src 的 merge 从合并后 src 重建 dist
        try:
            self._rebuild_dist_after_merge()
        except Exception as e:  # noqa: BLE001 — 重建失败不否定已落地的 merge
            self.logger.warning(
                "worktree_manager",
                f"merge-back 后 dist 重建意外失败（{heal_label}，忽略继续）：{e}",
            )

    def _backup_untracked_spec_files(self, branch: str):
        """merge 前把与 implementer 分支新增路径冲突的主树 untracked 文件移到 .fenix/merge-backup/ 备份。

        泛化原 spec/changes 限定逻辑（fix-merge-untracked-guard）：

        1. `git diff --name-only --no-renames --diff-filter=A HEAD...<branch>` 取分支**新增**文件路径集合
           —— untracked 冲突只会发生在新增路径上（修改既有 tracked 文件不与 untracked 冲突）。
        2. 对主树存在同名路径的新增路径，批量判定是否 untracked：单条
           `git ls-files -z -- <全部候选路径>`（`:(literal)` 禁 glob、`-z` 免
           quotePath 转义）取 tracked 集合，不在集合中的即视为 untracked
           （不在子进程循环里逐路径起进程，避免在 _main_tree_lock 内线性
           放大主树全局合并锁的持锁时长）。
        3. 将命中的文件移入 `.fenix/merge-backup/<epoch秒>/`（保持仓库相对路径结构）。

        检测范围不限于 spec/changes/，覆盖任意产物路径（如 core/dashboard/static/v2/）。
        集合为空、或交集为空时返回 None 且不创建备份目录（零开销跳过）；候选
        文件在过滤与移动之间全部消失、或全部移开失败（零移入）时同样返回
        None（code-review item 1ca7a00c3ca7——返回值恒为「实际承载了备份文件
        的目录路径」，消费方无需再靠 is_dir 兜底不存在的路径）。

        返回备份目录路径（无实际移入文件时返回 None）。merge 成功后调用 _drop_backup
        决定备份去留；merge 失败调用 _restore_backup 移回（不丢数据）。
        """
        # 采集口径单源 _git_output_items（item 198a795d56e6：--diff-filter=A
        # 三点式 diff 的编码/超时/反转义内聚在 helper）。helper 对 OSError 与
        # TimeoutExpired 同待降级（code-review item af581068b80d）：备份探测
        # 不可用（git 二进制缺失等）不上抛到调用方大 try 被当成整次 merge-back
        # 失败，与文件内其余 git 探测调用容错口径统一——返回 None 即该降级。
        # --no-renames（item 950ba4b64df1）：porcelain git diff 缺省开启 rename
        # 检测，分支以纯 rename 引入的新路径记 R 而非 A，被 --diff-filter=A
        # 排除——主树恰有与 rename 目标同名的 untracked 文件时不会被移入备份，
        # merge 以 untracked working tree files would be overwritten 恒败
        # （merge 未进冲突态、conflict_paths 为空、无结构化归因）。关闭 rename
        # 检测把 R 拆回 A+D 两侧，--diff-filter=A 只取拆分后的 A 侧（即 rename
        # 目标路径），使 rename 目标进入新增集合被备份守卫覆盖。
        added = _git_output_items(
            self.project_root,
            [
                "diff",
                "--name-only",
                "--no-renames",
                "--diff-filter=A",
                # refs/heads 显式限定（code-review item ec768810aff1）：裸短名被
                # 同名 tag 遮蔽时 diff 作用到 tag 指向的错误内容。
                f"HEAD...refs/heads/{branch}",
            ],
            # 路径清单不 strip（item 69cbfd28dd62）：后续 (root/rel).exists()
            # 与 shutil.move 都按真实路径消费，strip 会截掉文件名自身首尾
            # 空白致备份守卫对这类新增路径恒 miss。
            strip=False,
        )
        if not added:
            return None

        # 主树中存在该路径、且未被 index 跟踪（untracked）才纳入备份。
        # 批量口径（code-review item d307bc3bd39e）：主树存在性是纯文件系统
        # 操作，先行过滤；tracked 判定收敛为单条 git ls-files 子进程——
        # 本函数在 merge_back_from_branch 持有 _main_tree_lock 期间执行，
        # 逐路径 --error-unmatch 的子进程数量随新增路径线性增长会无谓拉长
        # 主树全局合并锁持锁时长。（:(literal) 禁 pathspec 的 glob 通配、
        # -z 免 core.quotePath 转义，与 code_review 全仓清单同口径。）
        # 存在性判定用 lexists（code-review item 809e4a07c496，对齐 stray_wip
        # 的链接口径）：悬空符号链接 exists() 为 False 不会进备份，而 git merge
        # 以 lstat 视其为 untracked 文件拒绝合并（untracked working tree files
        # would be overwritten），_parse_merge_blockers 的两级自愈（untrack /
        # identical 比对）也处置不了悬空链接——合回会被反复卡住。
        existing = [
            rel for rel in added
            if os.path.lexists(self.project_root / rel)
        ]
        if not existing:
            return None
        # 同款采集单源（item 198a795d56e6）：-z NUL 口径经 nul=True 走同一
        # helper（不 strip 不反转义，与原逐字节解析一致；失败降级同上方口径）。
        ls = _git_output_items(
            self.project_root,
            ["ls-files", "-z", "--"] + [f":(literal){rel}" for rel in existing],
            nul=True,
        )
        if ls is None:
            return None
        tracked = set(ls)
        rels = [rel for rel in existing if rel not in tracked]

        if not rels:
            return None

        backup_root = self.project_root / ".fenix" / "merge-backup"
        base_name = str(int(time.time()))
        backup = backup_root / base_name
        # 同名冲突处理（code-review item e27367b20119）：_main_tree_lock 只串
        # 行化本进程，跨进程（dashboard 手工 merge-back 与 daemon）撞同一秒时
        # 目录同名静默复用，shutil.move 到已存在 dst 会覆盖抹掉既有备份内容
        # ——目标已存在时追加微秒后缀，极端情况仍冲突再用递增序号兜底
        # （对齐 spec_archive.soft_delete_spec 的同名冲突处理）。
        if backup.exists():
            ms = now_local().strftime("%f")  # SPEC-B 批④收拢（微秒唯一性后缀）
            backup = backup_root / f"{base_name}-{ms}"
            n = 1
            while backup.exists():
                backup = backup_root / f"{base_name}-{ms}-{n}"
                n += 1
        # 实际移入计数（code-review item 1ca7a00c3ca7）：候选文件可能在过滤与
        # 移动之间全部消失（src.exists() 为假被 continue）——此时备份目录从未
        # mkdir、从未承载文件，返回路径会与「备份目录路径」语义不符、只能靠
        # 下游 _drop_backup/_restore_backup 的 is_dir 兜底。统计成功移入数，
        # 零移入返回 None（与 docstring「无冲突文件时返回 None」对齐）。
        moved = 0
        for rel in rels:
            src = self.project_root / rel
            dst = backup / rel
            # 与上方过滤同口径 lexists（code-review item 809e4a07c496）：过滤与
            # 移动之间失效成悬空的符号链接 exists() 为假会被误判消失而跳过，
            # merge 仍被该 untracked 链接拒绝。os.rename 移动链接本身，悬空可移。
            if not os.path.lexists(src):
                continue
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(dst))
                moved += 1
            except OSError as e:
                # 移开失败留痕（code-review item de36430769eb）：该文件未入备份
                # 清单，merge 随后大概率在别处因 untracked 冲突失败——失败不计入
                # moved，仅对齐 _restore_backup 的失败必 WARNING 口径。
                self.logger.warning(
                    "worktree_manager",
                    f"merge-back 备份移开失败：rel='{rel}' → '{dst}'：{e}",
                )
                continue
        if not moved:
            # 零移入返回 None（item 1ca7a00c3ca7）：下游 _drop_backup /
            # _restore_backup 对 None 均已早退（消费侧无需新增防护）。全部移开
            # 失败的极端情形可能已为首个失败条目 mkdir 出空目录，残留无害——
            # 同名冲突后缀机制兼容已存在目录，且此处不 rmtree（防误删跨进程
            # 同秒复用同名目录的另一进程备份）。
            return None
        return backup

    def _drop_backup(self, backup) -> None:
        """merge 成功后按字节一致性决定备份去留（fix-merge-untracked-guard D3）。

        - 备份中每个文件与主树工作区同路径文件字节级一致 → 删除备份目录（现状语义）
        - 存在不一致文件 → 保留备份目录不删，写 logger.warning 列出不一致路径与备份位置，
          防止主树上的有价值改动被分支版本静默覆盖后丢失

        孤儿空父目录一并清理。
        """
        if backup is None:
            return
        if not backup.is_dir():
            return

        # 字节级比对：读文件 bytes 相等即可，无需 git 命令。按固定块循环比对，
        # 避免把整文件读进内存（备份对象可能是未忽略的构建产物，可达数十 MB）
        # 而拉长 _main_tree_lock 持锁时长（code-review item 624c8d0952f4）。
        chunk_size = 1024 * 1024
        inconsistent = []
        # 非常规条目（code-review item 809e4a07c496）：按 lstat 分类不跟随末级
        # 链接——is_file() 口径会把悬空符号链接/FIFO 漏成 continue，最终随
        # rmtree 静默销毁；此处一律计入 specials 保留备份交人工。
        specials = []
        for p in list(backup.rglob("*")):
            kind = _backup_entry_kind(p)
            if kind == "dir":
                continue
            rel = p.relative_to(backup)
            if kind != "file":
                specials.append(str(rel))
                continue
            head_file = self.project_root / rel
            try:
                if not head_file.exists():
                    inconsistent.append(str(rel))
                    continue
                with open(p, "rb") as src_f, open(head_file, "rb") as head_f:
                    while True:
                        src_blk = src_f.read(chunk_size)
                        head_blk = head_f.read(chunk_size)
                        if src_blk != head_blk:
                            inconsistent.append(str(rel))
                            break
                        if not src_blk:  # 两块相等且同时读到 EOF → 完全一致
                            break
            except OSError:
                # 读取失败：保守视为不一致，保留备份由人工裁决
                inconsistent.append(str(rel))

        if inconsistent or specials:
            self.logger.warning(
                "worktree_manager",
                f"merge-back 后主树副本与合入版本字节级不一致（或存在非常规条目），"
                f"保留备份不删除：backup='{backup}'，不一致路径={inconsistent}，"
                f"非常规条目（符号链接/FIFO 等，交人工）={specials}",
            )
            return  # 保留备份目录，供人工决策

        # rmtree 失败留痕（code-review item e14cfc3cc0bc）：权限/占用/只读挂载
        # 等导致删除失败（可能只删了一半）时保留备份并 WARNING 留痕（写明
        # backup 路径）供人工裁决，不与父目录清理同 try 静默吞掉；仅空父目录
        # 清理（rmdir 非空抛 OSError）属预期忽略形态。
        try:
            shutil.rmtree(str(backup))
        except OSError as e:
            self.logger.warning(
                "worktree_manager",
                f"merge-back 备份目录删除失败，保留备份供人工裁决："
                f"backup='{backup}'：{e}",
            )
            return
        try:
            parent = backup.parent
            if parent.exists():
                parent.rmdir()  # 空父目录一并清理；非空时抛 OSError 忽略
        except OSError:
            pass

    @staticmethod
    def _same_file_bytes(a: Path, b: Path) -> bool:
        """两文件字节级一致判定（分块比对口径同 _drop_backup，不整读进内存）。

        OSError（任一侧打开/读取失败）保守返回 False——调用方据此走「保留
        原文件」方向，绝不因比对失败升级成静默覆盖。
        """
        chunk_size = 1024 * 1024
        try:
            with open(a, "rb") as fa, open(b, "rb") as fb:
                while True:
                    blk_a = fa.read(chunk_size)
                    blk_b = fb.read(chunk_size)
                    if blk_a != blk_b:
                        return False
                    if not blk_a:  # 两块相等且同时读到 EOF → 完全一致
                        return True
        except OSError:
            return False

    def _restore_backup(self, backup) -> None:
        """merge 失败后把备份文件移回原位，并移除空备份目录（不丢数据，供下一轮重试）。

        目标路径已存在文件时不静默覆盖（item 4c900e01063e）：字节一致才按原
        语义 move（覆盖即无损）；不一致则把既有文件改名保留后再回移并 WARNING
        留痕，使「不丢数据」契约在目标文件一侧同样成立。

        非常规备份条目（悬空/有效符号链接、FIFO 等，item 809e4a07c496）不回移，
        保留在备份目录交人工，绝不随末尾 rmtree 静默销毁。
        """
        if backup is None or not backup.is_dir():
            return
        failed: list = []
        # 非常规条目（code-review item 809e4a07c496）：按 lstat 分类不跟随末级
        # 链接，不回移、一律保留在备份目录交人工——is_file() 旧口径会将其跳成
        # 「既不入 failed 也不入 inconsistent」，末尾 failed 为空即 rmtree 静默
        # 销毁，违背「不丢数据」契约。
        unhandled: list = []
        # 先物化清单再逐条移回（code-review item b041c7bd18a0）：边遍历
        # rglob 边 shutil.move 会把条目从正被 readdir 的目录里移走，内核对
        # 「读目录期间删除条目」语义未定义（ext4 htree 下可漏报后续条目），
        # 漏掉的文件既未移回也不入 failed、末尾 failed 为空即 rmtree——
        # merge 失败场景下该备份是用户未提交文件的唯一副本，会被静默销毁。
        # 与 _drop_backup 的 list(backup.rglob("*")) 预物化同口径。
        entries = list(backup.rglob("*"))
        for p in entries:
            kind = _backup_entry_kind(p)
            if kind == "dir":
                continue
            rel = p.relative_to(backup)
            if kind != "file":
                unhandled.append(str(rel))
                continue
            dst = self.project_root / rel
            try:
                # 目标被同名目录占据时不移回（item 92995b5aa138）：备份窗口内
                # 原路径被替换成目录（merge 半程重建、人工误建等）时，POSIX 下
                # shutil.move 会命中「目标为目录则移入目录内」语义，备份文件
                # 静默落进 <原路径>/<文件名> 且零留痕，残余核对因文件已离开备份
                # 目录误判全部移回、末尾 rmtree 销毁备份。按单条移回失败同型
                # 处置：唯一副本仍留在备份目录，保留交人工。
                if dst.is_dir():
                    failed.append(str(rel))
                    continue
                # 目标已存在文件不静默覆盖（item 4c900e01063e）：备份与回移
                # 窗口内原路径重新出现文件（merge 半程已写入、人工/其他进程
                # 重建）时，shutil.move 在 POSIX 下会 os.rename 静默替换、零
                # 留痕。字节一致 → 覆盖即无损，按原语义 move；不一致 → 原文件
                # 改名保留（命名与碰撞兜底对齐 _backup_untracked_spec_files
                # 的同名冲突处理）后再回移，WARNING 留痕被保留路径。比对或
                # 保留失败 → 按单条移回失败处置（唯一副本仍在备份目录，目录
                # 保留交人工），不升级成覆盖。
                if dst.is_file() and not self._same_file_bytes(dst, p):
                    ts = now_local().strftime("%Y%m%dT%H%M%S-%f")
                    keep = dst.with_name(f"{dst.name}.pre-restore-{ts}")
                    n = 1
                    while keep.exists():
                        keep = dst.with_name(f"{dst.name}.pre-restore-{ts}-{n}")
                        n += 1
                    os.replace(str(dst), str(keep))
                    self.logger.warning(
                        "worktree_manager",
                        f"merge-back 失败回移备份：目标已存在且内容与备份不一致，"
                        f"原文件改名保留防覆盖：kept='{keep}'，回移目标='{dst}'",
                    )
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(p), str(dst))
            except OSError:
                failed.append(str(rel))
                continue
        # 残余核对第二防线（item b041c7bd18a0）：回移结束后重扫备份目录，
        # 仍存在的文件（物化清单中 move 失败/遍历窗口内遗漏的条目）按既有
        # failed 处置保留目录交人工，确保唯一副本绝不被 rmtree 静默销毁。
        for p in backup.rglob("*"):
            # 残余核对只认普通文件（非常规条目已入 unhandled 保留在原地，不重复
            # 计数；lstat 口径防悬空链接 is_file() 漏报——item 809e4a07c496）
            if _backup_entry_kind(p) == "file":
                residual = str(p.relative_to(backup))
                if residual not in failed:
                    failed.append(residual)
        if failed or unhandled:
            # 单条移回失败时该文件的唯一副本仍在备份里——保留目录交人工裁决
            # （对齐 _drop_backup 的保守语义），不得 rmtree 一并销毁；非常规
            # 条目本就不回移，同保留交人工。
            self.logger.warning(
                "worktree_manager",
                f"merge-back 失败回移备份：{len(failed)} 个文件移回原位失败，"
                f"{len(unhandled)} 个非常规条目不回移，保留备份目录不删除："
                f"backup='{backup}'，未移回路径={failed}，非常规条目={unhandled}",
            )
            return
        # 全部移回成功才清空并移除备份目录（含残留空父目录）。
        # rmtree 失败留痕（code-review item e14cfc3cc0bc，对齐 _drop_backup）：
        # 删除失败（可能只删了一半）时保留备份并 WARNING 留痕；仅空父目录清理
        # 属预期忽略形态。
        try:
            shutil.rmtree(str(backup))
        except OSError as e:
            self.logger.warning(
                "worktree_manager",
                f"merge-back 备份目录删除失败，保留备份供人工裁决："
                f"backup='{backup}'：{e}",
            )
            return
        try:
            parent = backup.parent
            if parent.exists():
                parent.rmdir()  # 空父目录一并清理；非空时抛 OSError 忽略
        except OSError:
            pass
