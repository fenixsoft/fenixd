"""core.dashboard.data.tasks — 任务解析与进度叠加（tasks 组）。

refactor-dashboard-data-module D3 分组：本模块承载 tasks 职责域。
tasks.md 解析、run 记录实时叠加、implementer worktree 查找。
兼容别名块 _parse_run_task_done/_find_impl_run_file 一并迁移。
"""

import logging
import re
import time
from pathlib import Path

# 跨层引用（D4：叶子→中层/中枢；run_task_track 为仅依赖标准库的中性底层
# 模块，顶层 import 不成环）
from core.run_task_track import find_impl_run_file, parse_run_task_done
# 该行导入同时即本模块对外的同名再导出，其余位置不重复 import。

# debug 级可观测出口（同组 artifacts/project_files/command_center 同款 std
# logging 命名口径；本模块此前无 logger）
logger = logging.getLogger("fenixd.dashboard.data.tasks")


def find_implementer_worktree(project_root, spec_name):
    """Find the newest implementer worktree for a SPEC, or None."""
    wt_dir = Path(project_root) / ".claude" / "worktrees"
    # is_dir() 仅吞 ENOENT/ENOTDIR 等存在性 errno，EACCES/EIO 会直接上抛
    # OSError——本函数对 iterdir/逐项 is_dir/stat 均有 OSError 兜底，唯独
    # 入口探测裸奔；探测失败沿 task_progress → 摘要组装链穿透成 500。按
    # get_runs 同款容错口径（item 7872b23e2dcb）探测失败按无候选返回 None。
    # （code-review item 262aee561fc2）
    try:
        if not wt_dir.is_dir():
            return None
    except OSError:
        return None
    prefix = f"impl-{spec_name}-"
    candidates = []
    try:
        wt_entries = list(wt_dir.iterdir())
    except OSError:
        # 遍历失败（权限不足/目录并发删除等）按无候选处理，不放大为
        # parse_tasks → 摘要组装 → HTTP 链路 500（与 spec_docs.resolve_spec_dir
        # 对 iterdir 的 OSError 兜底同口径）
        wt_entries = []
    for d in wt_entries:
        try:
            is_dir = d.is_dir()
        except OSError:
            # 单项探测失败（EACCES/EIO 等，pathlib 只吞 ENOENT/ENOTDIR 一类，
            # 其余 OSError 会重抛）按无候选处理：与上方 iterdir 兜底同口径，
            # 不放大为 parse_tasks → 摘要组装 → HTTP 链路 500
            continue
        if is_dir and d.name.startswith(prefix):
            # 归属精确化（与 worktree_manager.queries.find_implementer_worktree
            # 同口径）：前缀后的余段 MUST 为纯数字时间戳（创建端恒为
            # int(time.time())）。spec 名互为前缀（如 login vs login-page）时，
            # 他 spec 的 impl-login-page-<ts> 裸 startswith 会误入选并按 mtime
            # 参与排序，恰好含同名 spec 目录时读错 tasks.md——非纯数字余段
            # 直接排除。
            # code-review item 38c8eea7b1f8：裸 str.isdigit 对全角数字、
            # 阿拉伯-印度数字等 Unicode 数字也返回 True，非 ASCII 时间戳目录
            # 会误入选并按 mtime 参与排序；创建端恒为 ASCII 的
            # int(time.time())，用 isascii+isdigit 精确对齐该契约。
            ts_suffix = d.name[len(prefix):]
            if not (ts_suffix.isascii() and ts_suffix.isdigit()):
                continue
            try:
                candidates.append((d.stat().st_mtime, d))
            except OSError:
                pass
    if not candidates:
        return None
    # 元组排序（code-review item abb29fdbedc6）：mtime 相等（同一秒批量创建
    # 的 worktree）时平局由第二键 PurePath 全序（路径字符串字典序）决出，
    # 即同时刻多 worktree 时「最新」取路径字典序最大者——这是刻意的确定性
    # 取舍而非创建顺序，注释固化该隐式行为。
    candidates.sort(reverse=True)
    return candidates[0][1]


# ── 实时任务完成状态叠加（run 记录 → tasks.md） ───────────────────
#
# 背景：implementer Agent 用 Claude 会话内 TaskCreate/TaskUpdate 工具实时汇报
# 任务完成（见 .fenix/runs/impl-<spec>-*.jsonl 的 assistant tool_use），从不编辑
# tasks.md，导致 Dashboard 任务进度永远 0/N。这里从最新 impl run 产物解析实时
# 完成状态，叠加到 tasks.md 快照上（逐任务并集），使 Dashboard 实时反映进度。
#
# fix-impl-tasks-completion-gate D3：parse_run_task_done 与 find_impl_run_file
# 的解析核心已下沉到中性模块 core/run_task_track.py（供 runner 产物硬门与
# engine 门禁共用，避免 dashboard 消费层被 agent_runner 反向 import）；此处
# 保留同名再导出：公开名经顶部 import 直接可用（引擎侧 pm_engine/engine.py
# 的任务回写与缺口比对即消费 core.dashboard.data 门面再导出），下划线别名
# _parse_run_task_done/_find_impl_run_file 供历史调用点（本模块 parse_tasks
# 叠加路径、tests 旧引用）零改动仍可用。

# 向后兼容别名：旧调用点（tests / 历史引用）仍可用下划线前缀名。
_parse_run_task_done = parse_run_task_done
_find_impl_run_file = find_impl_run_file


# 实时叠加生效的生命周期状态（含实现完成后的验证期）。ready/drafted 不叠加，
# 避免重试过渡期旧 run 的完成数误导。
_LIVE_OVERLAY_STATUSES = {"implementing", "implemented", "testing", "bug-found"}


def _should_overlay(spec_status: str, has_uncompleted: bool) -> bool:
    """是否需要用 run 记录实时完成状态叠加 tasks.md 快照。"""
    if spec_status in _LIVE_OVERLAY_STATUSES:
        return True
    # done/pushed：仅当 tasks.md 仍有未勾选任务时叠加（覆盖实现者从不勾 tasks.md 的现状）
    return spec_status in ("done", "pushed") and has_uncompleted


def _tasks_md_path(project_root, spec_name):
    """tasks.md 快照路径单点：活跃目录优先、主树 ``spec/changes`` 回退。

    parse_tasks 与 tasks_note 的「resolve_spec_dir + 回退构造」此前逐字重复
    （code-review item f28e312ebd20），收敛于此。仅收敛主树/归档路径构造；
    implementing 的 worktree 优先读取逻辑留在 parse_tasks（其与 tasks_note
    存在性预检只看主树路径的口径差是 tasks_note docstring 声明的良性差异，
    不在此统一）。
    """
    # 跨组引用经门面延迟解析（D4：叶子组引用中层 spec_docs 的 resolve_spec_dir）
    import core.dashboard.data as _facade

    spec_dir = _facade.resolve_spec_dir(project_root, spec_name)
    return (spec_dir or Path(project_root) / "spec" / "changes" / spec_name) / "tasks.md"


def parse_tasks(project_root, spec_name, spec_status: str = "", *, live: bool = True, files=None) -> list:
    """解析 tasks.md 为分组任务结构：[{title, tasks:[{id,desc,done}], done, total}]。

    For implementing SPECs, reads from the active implementer worktree first.
    live=True 时按 _should_overlay 叠加最新 impl run 的实时完成状态（并集）。
    files: 预扫描 run 文件集（fix-dashboard-read-path-performance D2），透传
        给叠加用 find_impl_run_file，避免每 spec 重新 glob runs 目录。
    """
    # 跨组引用经门面延迟解析（D4：叶子组引用中层 spec_docs 的 resolve_spec_dir）
    import core.dashboard.data as _facade

    # 防穿越（code-review item 91ba50839948）：下方 spec_dir 为空时的回退分支
    # 会把原始未校验名拼进路径，使 _SPEC_NAME_RE 白名单在这条消费链上失效
    # （含 ``../`` 片段的名字可落成目录外 tasks.md 读取）——非法名直接返回空
    # 结果，与 resolve_spec_dir/get_spec_doc 的防穿越口径对齐
    if _facade.validated_spec_name(spec_name) is None:
        return []
    # 活跃优先、归档回退（fix-archived-spec-doc-readback D3）；归档 SPEC 的
    # tasks.md 从归档目录读取，详情页任务卡片不再空白
    tasks_path = _tasks_md_path(project_root, spec_name)
    if spec_status == "implementing":
        wt = find_implementer_worktree(project_root, spec_name)
        if wt:
            wt_tasks = wt / "spec" / "changes" / spec_name / "tasks.md"
            try:
                wt_has_tasks = wt_tasks.exists()
            except OSError:
                # 存在性探测失败（EACCES/EIO 等挂载抖动，非 ENOENT 的 OSError
                # 会被 pathlib 重抛）按「worktree 内无 tasks.md」降级回主树
                # 路径，与 find_implementer_worktree 的 OSError 兜底同口径
                wt_has_tasks = False
            if wt_has_tasks:
                tasks_path = wt_tasks
    # 存在性探测同上方 wt_tasks.exists() 的 OSError 兜底口径：EACCES/EIO
    # 等非 ENOENT 的 OSError 会被 pathlib 重抛，按「文件缺失」降级返回空
    # （code-review item 262aee561fc2）
    try:
        if not tasks_path.exists():
            return []
    except OSError:
        return []
    groups = []
    current_group = None
    orphans = []  # 首个分组标题之前的任务行（item 327405f6183c）
    saw_header = False
    try:
        for line in tasks_path.read_text(encoding="utf-8").split("\n"):
            # 分组标题（点号可选双历史格式：`## 1. 标题` / `## 1 标题`）。
            # 分组正则与 core/deliverables.py 的 _TASKS_GROUP_RE 字面同步
            # （task-track D1）；任务行正则两侧语义刻意不同——本文件是带
            # id/desc 捕获的严格版，deliverables 的 _TASKS_ITEM_RE 是仅按
            # checkbox 前缀计数的宽松版，勿互相同步。bin/fenix_process.py
            # 已改为经 _render_tasks 消费本门面解析结果（detail.tasks），
            # 不再持有自有 parse_tasks。
            m = re.match(r"^##\s+\d+\.?\s+(.+)$", line)
            if m:
                saw_header = True
                current_group = {"title": m.group(1).strip(), "tasks": [], "done": 0, "total": 0}
                groups.append(current_group)
                continue
            m = re.match(r"^- \[(x| )\] (\d+\.\d+) (.+)$", line)
            if m:
                is_done = m.group(1) == "x"
                entry = {
                    "done": is_done,
                    "id": m.group(2),
                    "desc": m.group(3).strip(),
                }
                if current_group is None:
                    orphans.append(entry)
                    continue
                current_group["tasks"].append(entry)
                if is_done:
                    current_group["done"] += 1
                current_group["total"] += 1
    except (OSError, UnicodeDecodeError):
        pass
    if saw_header and orphans:
        # code-review item 327405f6183c：首个分组标题之前的任务行此前被静默
        # 丢弃（既不计数也不报错，total/done 失真且无提示）——归入合成分组
        # 恢复真实计数。仅当文件确有真实分组标题时启用：完全无分组的
        # tasks.md 属格式畸形态，维持「未解析出任务」告警契约
        # （tests/test_task_track.py TestCliWarning/TestDashboardTasksNote）。
        # 合成分组 title 不带数字编号，与 `## <n>. <标题>` 真实分组的编号
        # 命名空间无冲突；放置在列表首位与原文任务行出现次序一致。
        groups.insert(
            0,
            {
                "title": "未分组",
                "tasks": orphans,
                "done": sum(1 for t in orphans if t["done"]),
                "total": len(orphans),
            },
        )
    if not groups:
        return groups
    # 实时叠加：最新 impl run 的 TaskUpdate 完成状态与 tasks.md 勾选取并集。
    # 主路径按 tasks.md id 精确对齐；subject 无 id（未来 harness 变体）时回退扁平下标。
    if live and _should_overlay(
        spec_status, any(not t["done"] for g in groups for t in g["tasks"])
    ):
        run_file = _find_impl_run_file(project_root, spec_name, files=files)
        if run_file is not None:
            rd = _parse_run_task_done(run_file)
            overlaid = False
            if rd["done_ids"]:
                by_id = {t["id"]: t for g in groups for t in g["tasks"]}
                for tid in rd["done_ids"]:
                    t = by_id.get(tid)
                    if t is not None:
                        t["done"] = True
                        overlaid = True
                if not overlaid:
                    # code-review item 37bea4f1edab：run 记录 subject 内嵌 id 与
                    # tasks.md 实际编号漂移（tasks.md 中途重排/改编号）时，
                    # done_ids 无一命中 by_id，叠加静默放弃、实时完成状态少报
                    # 且无线索可查。不回退 flat 分支属有意设计（精确 id 优先、
                    # 不混用扁平兜底），此处仅按 flat 分支越界下标同款口径补
                    # debug 出口使漂移可诊断，叠加语义不变。
                    logger.debug(
                        "run done_ids 无一命中 tasks.md id，叠加放弃"
                        "（spec=%s，done_ids=%s，实际 id 集=%s）",
                        spec_name, sorted(rd["done_ids"]), sorted(by_id),
                    )
            elif rd["flat_done"]:
                flat = [t for g in groups for t in g["tasks"]]
                bound = min(rd["created_count"], len(flat))
                out_of_range = 0
                for i in rd["flat_done"]:
                    if 0 <= i < bound:
                        flat[i]["done"] = True
                        overlaid = True
                    else:
                        out_of_range += 1
                if out_of_range:
                    # code-review item d3fda84f17a3：run 记录 created_count/
                    # 下标与 tasks.md 实际任务数漂移（实现者中途增删任务）时，
                    # 越界下标被 bound 静默跳过、实时完成状态可能少报——计数
                    # 后 debug 出口可观测；bound 叠加语义不变，仅加可观测性。
                    logger.debug(
                        "run 下标超出 tasks.md 任务数 %d 条"
                        "（spec=%s，created_count=%s，实际任务数=%d）",
                        out_of_range, spec_name,
                        rd["created_count"], len(flat),
                    )
            if overlaid:
                # 重算分组计数（前端分组头依赖 g.done / g.total）
                for g in groups:
                    g["done"] = sum(1 for t in g["tasks"] if t["done"])
                    g["total"] = len(g["tasks"])
    return groups


def task_progress(project_root, spec_name, spec_status: str = "", files=None):
    """返回 (done, total)，无任务时为 (0, 0)。files 透传 parse_tasks（预扫描 run 文件集）。"""
    groups = parse_tasks(project_root, spec_name, spec_status, files=files)
    done = sum(g["done"] for g in groups)
    total = sum(g["total"] for g in groups)
    return done, total


def tasks_note(project_root, spec_name, spec_status: str = "", groups=None):
    """tasks.md 空解析显式提示（task-track R3）。

    tasks.md 存在但 ``parse_tasks`` 返回空列表 → 返回提示文本（前端据此在
    任务清单 Card 显示 warning 空态，与「无 tasks.md 文件」的 secondary
    空态可区分）；否则返回 ``None``。与 ``tasks`` 字段共用同一次解析语义。
    注意：worktree 优先仅发生在下方委托 ``parse_tasks`` 的解析路径（groups
    缺省时）；本函数的存在性预检只看主树路径——implementing 且 tasks.md
    仅存在于 worktree 时按「无 tasks.md」返回 None（不提示，属良性）。
    groups: 调用侧已解析的 ``parse_tasks`` 结果，与 ``tasks`` 字段共享同一份
        解析（详情请求对 tasks.md 只做一遍 IO，code-review item 6d2eca146f3c）；
        缺省时保持旧行为自行解析。
    """
    # 跨组引用经门面延迟解析（D4）
    import core.dashboard.data as _facade

    # 防穿越（code-review item 91ba50839948）：与 parse_tasks 同口径，非法名
    # 不经回退分支拼路径，直接返回 None（「无 tasks.md」语义）
    if _facade.validated_spec_name(spec_name) is None:
        return None
    tasks_path = _tasks_md_path(project_root, spec_name)
    # 存在性探测同 parse_tasks 的 OSError 兜底口径：EACCES/EIO 等非 ENOENT
    # 的 OSError 会被 pathlib 重抛，按「无 tasks.md」降级返回 None
    # （code-review item 262aee561fc2）
    try:
        if not tasks_path.exists():
            return None
    except OSError:
        return None
    if groups is None:
        groups = parse_tasks(project_root, spec_name, spec_status)
    if groups:
        return None
    return "tasks.md 存在但未解析出任务分组（分组格式不匹配或文件为空）"


def run_task_progress(project_root, spec_name, files=None) -> dict:
    """最新 impl run 的 harness 任务完成度（run-progress-observability D3）。

    从最新 impl run 产物用 parse_run_task_done 解析：done = TaskUpdate completed
    的 taskId 去重数（flat_done），total = created_count，current = 进行中任务
    id 列表（in_progress 且未 completed，run-progress-current；run 已终态时
    恒空——终态 run 没有「进行中」，残留状态不得外显）。**不依赖 TaskCreate
    subject 是否内嵌 tasks.md 编号**——这正是它作为 tasks.md 快照失效时兜底
    展示的资本。无 run / 解析失败为 {"done": 0, "total": 0, "current": []}。
    files: 预扫描 run 文件集（fix-dashboard-read-path-performance D2），透传
        给 find_impl_run_file，避免每 spec 重新 glob runs 目录。
    """
    run_file = find_impl_run_file(project_root, spec_name, files=files)
    if run_file is None:
        return {"done": 0, "total": 0, "current": []}
    rd = parse_run_task_done(run_file)
    # run-progress-current 终态闸门：终态 run（result/interrupted/cancelled/error）
    # 没有「进行中」任务。current 是实时线索，仅对仍在产事件的 run 有意义；
    # 被杀/清扫补写终态的 run 残留 in_progress 状态不得外显（pushed spec 显示
    # 「进行中 1.2」事故：清扫追加终态行抬高 mtime 使 find_impl_run_file 选中
    # 僵尸文件，残留 in_progress 外显到已推送 SPEC）。
    current = list(rd.get("in_progress_ids") or [])
    # 跨组引用（runs 组的 classify_run/read_run_lines）经门面解析（D4）。
    # read_run_lines 是 runs 组公开访问面（runs.py read_run_lines = _read_run_lines
    # 单源绑定），不跨组消费下划线私有名（code-review item 09c363a0b1b9）
    import core.dashboard.data as _facade
    # 公开名 RUN_STALE_SECONDS（runs.py，code-review item b569f5bb4a32），
    # 与 core.code_review 同一消费口径，不跨组消费下划线私有名
    from core.dashboard.data.runs import RUN_STALE_SECONDS

    if current and _facade.classify_run(_facade.read_run_lines(run_file, max_lines=3)) not in (
        "running",
        "empty",
    ):
        current = []
    # 停更陈旧闸门（code-review item 9cc3c59e043a）：被杀且无终态补写的 run 末行
    # 恒为 running，classify_run 识别不了；补写终态场景被上面的终态闸门覆盖，
    # 这里对齐 run_activity 的 active 判据——mtime 停更超 RUN_STALE_SECONDS 同样
    # 置空，僵尸 run 残留 in_progress 不得外显（stat 失败按不活跃 fail-closed，
    # 与 run_activity 的 OSError 兜底同口径）。
    if current:
        try:
            mtime = run_file.stat().st_mtime
        except OSError:
            mtime = None
        if mtime is None or max(0, int(time.time() - mtime)) > RUN_STALE_SECONDS:
            current = []
    return {
        "done": len(rd.get("flat_done") or set()),
        "total": int(rd.get("created_count") or 0),
        "current": current,
    }
