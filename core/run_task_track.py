r"""run_task_track.py — tasks.md 数字任务解析与 run 产物任务跟踪（中性模块）。

fix-impl-tasks-completion-gate D2/D3：把「tasks.md 数字任务勾选状态解析」
与「run 产物 TaskCreate/TaskUpdate 记录解析」（原 core/dashboard/data.py 的
parse_run_task_done）下沉到本中性模块，供三处共用：
- core/pm_engine/engine.py::_task_completion_blocker（verified→done 门禁）；
- core/agent_runner/runner.py 产物硬门（implementer/fast-track 完成度判据）；
- core/dashboard/data.py（dashboard 读侧，原处保留再导出，既有调用点零改动）。

口径（D2）：逐行匹配 ``^- \[(x| )\] (\d+\.\d+[a-z]?)``，x 记已勾选，
空格记未勾选；tasks.md 缺失或不含数字任务 → 视为「无缺口概念」，判据通过。
禁止在本文件之外再造第二套正则——两套正则一旦漂移，会产出「硬门放行、
门禁拦截」或反之的矛盾结论。

任务 id 语法为 ``<组号>.<任务号>[可选小写字母后缀]``（如 ``1.1``、``1.2b``、
``4.6b``）。字母后缀用于在既有编号后原地插入补充任务而不重排后续编号——
planner 实质会产出该形态（本仓 5 个在飞 spec 中 4 个含字母后缀 id），
只认 ``x.y`` 会把合法任务判为「非数字 id」，使实现者如实上报被硬门拒绝
（2026-09-15 事故：一轮完整成功的重构交付被误拦 + 误标 provider-transient）。
"""

import fnmatch
import glob
import json
import logging
import re
from pathlib import Path

# 读侧降级留痕通道（item 4d8604c531c0）：命名对齐本仓 fenixd.<module> 惯例
# （regression/fs_utils/agent_runner.run_files 同款），经 core/logger.py 的
# Fenix Harness 根日志器出结构化通道。
_logger = logging.getLogger("fenixd.run_task_track")

# 任务 id 语法单一片段（code-review item d5eb2d18e472）：三个正则
# （_TASK_CHECKBOX_RE / _TASK_ID_RE / _TASK_ID_FULL_RE）全部经 f-string
# 复用此处，语法扩展（多字母后缀、组号位数等）只有这一处改动点——
# 「禁止两套正则漂移」在本文件内由构造保证，不再只靠注释约定。
# 字母后缀（[a-z]?）为任务 id 合法形态，见模块 docstring。尾部 lookahead
# 是 id 右边界（item 1ca13787fcb4）：match/search 不锚右端，无边界时多字母
# 后缀行（1.2bc）与子编号行（1.2.3）会被截断成合法 id（1.2b / 1.2），与
# 真实任务撞号污染完成度门。lookahead 零宽不消费字符，fullmatch 语义不变，
# 同源复用处（deliverables / pm_engine）既有合法行不受影响。
_TASK_ID_PATTERN = r"\d+\.\d+[a-z]?(?![0-9a-z.])"

# tasks.md 数字任务勾选行的单一正则（D2）。engine._task_completion_blocker
# 既内联逻辑与本模块共用此映射，禁止两套实现。
_TASK_CHECKBOX_RE = re.compile(rf"^- \[(x| )\] ({_TASK_ID_PATTERN})")

# run 产物中 TaskCreate subject 内嵌 tasks.md id 的提取正则
# （自 core/dashboard/data.py 随 parse_run_task_done 一并下沉；与勾选行正则
# 同步接受字母后缀，参数 id 覆盖率比对依赖两处口径一致）。
_TASK_ID_RE = re.compile(rf"Task\s+#?\s*({_TASK_ID_PATTERN})")

# 任务 id 的**整体**形态（用于「某字符串是不是合法任务 id」的判定点：
# 产物硬门的 completed_tasks/unfinished 合法性、回写行的 id 提取、task-gap
# 文案的缺口 id 反解）。与 _TASK_CHECKBOX_RE / _TASK_ID_RE 同源同语法——
# 三处口径必须一致，否则「解析得出、判定判非法」的互斥结论会再次出现
# （2026-09-15 事故形态：勾选行正则截断出 "1.2"，整体判定又拒绝 "1.2b"）。
_TASK_ID_FULL_RE = re.compile(_TASK_ID_PATTERN)


def is_task_id(value) -> bool:
    """value 是否为合法 tasks.md 任务 id（``x.y`` 或 ``x.y<小写字母>``）。

    非字符串（None/数字等）恒 False。判定口径与 parse_tasks_md 同源。
    """
    return isinstance(value, str) and _TASK_ID_FULL_RE.fullmatch(value) is not None


def parse_unattainable(data: dict) -> tuple[set, list]:
    """解析结果文件顶层 ``unattainable`` 申报（诚实退出机制，2026-09-16）。

    ``unattainable`` 是结果文件（``.fenix-run-result.json``）顶层可选数组，
    实现者用它申报「已完成全部可做工作、但某任务客观上无法由 agent 完成」
    （如 7.3 人工运维门控：需用户亲手 touch 重启文件，agent 执行会自杀式
    SIGTERM 杀本 run）。语义与 ``findings`` 不同——``findings`` 是「待裁决
    争议」，本字段是**机械可读的豁免清单**，供三处消费（同一口径，禁止第二套
    判定）：

    1. 产物硬门（``result_gate._check_impl_result_artifact``）：从「未勾硬
       缺口」与 TaskUpdate 覆盖义务里扣除；partial 申报一致性判据里计入
       「已申报集合」（否则申报了 unattainable 的任务会被算成未申报缺口）；
    2. **收敛路径**（``dispatch._honest_exit_gap`` / ``engine._partial_attribution``
       / ``engine._task_completion_blocker``，共用 ``gap_from_result``）：partial
       收工且缺口全部 ⊆ 申报 → 不判失败重派，按成功收口（人工无法代做的任务重派
       N 轮只会重复同一终局，2026-09-16 fix-dashboard-read-path-performance
       实测烧穿预算）。缺口口径 MUST 取结果文件（``unfinished`` 或
       ``completed_tasks`` 反推），MUST NOT 读主树 tasks.md 勾选——主树 ``[x]``
       只在成功/merge-back 路径回写，partial 收敛走不到该路径，读它会把已完成
       任务也算成缺口形成读侧自锁（fix-robustness-edge-cases 事故 2026-09-17）；
    3. verified→done 门禁（``engine._task_completion_blocker``）：缺口全部已
       申报 → 放行到 done 并写人工待办告警。

    每项形如 ``{"task": "7.3", "reason": "<为何无法完成>", "evidence": "<依据>"}``。

    Returns:
        (ids, invalid)：``ids`` 为合法任务 id 集合（去重，忽略非法项）；
        ``invalid`` 为非法项（非 dict / task 非合法 id / 缺 reason）——调用方
        MUST 对非空 ``invalid`` 判失败（防伪造豁免绕过缺口判据）。
    """
    # 入口归一（code-review item b518f17b76c9）：truthy 非 dict（结果文件根
    # 被外部写坏为字符串/数组后原样透传）不得 AttributeError——公开解析层
    # 不假设上游已守卫，非 dict 一律按「无申报」处置，对齐本仓读侧
    # isinstance 防御口径。
    if not isinstance(data, dict):
        data = {}
    raw = data.get("unattainable")
    if raw is None:
        return set(), []
    if not isinstance(raw, list):
        return set(), [raw]
    ids: set = set()
    invalid: list = []
    for item in raw:
        if not isinstance(item, dict):
            invalid.append(item)
            continue
        tid = item.get("task")
        reason = item.get("reason")
        if not is_task_id(tid) or not (isinstance(reason, str) and reason.strip()):
            invalid.append(item)
            continue
        ids.add(tid)
    return ids, invalid


# parse_run_task_done 的 memo 缓存：run 文件 O_APPEND 只增，mtime/size 不变即命中。
# 上限 64 项，超出整体清空，防止 append-only 文件每次追加换键导致无界增长。
#
# 键正确性前提（code-review item e8ab91a96045）：(path, mtime_ns, size) 依赖
# 产物文件 append-only——追加必改 size，天然换键。若未来出现「等长覆写」产物
# 文件的写入路径（size 不变且 mtime 粒度粗于写入间隔：部分文件系统 mtime 粒度
# 1 秒，且 noatime/relatime 挂载选项会影响时间戳行为），同键会读到陈旧解析
# 结果，届时需在写入端主动失效缓存或入键加内容指纹；当前生产写入路径均为
# O_APPEND 只增，维持现状。
_RUN_TASK_CACHE: dict = {}


def _spec_name_path_error(spec_name):
    """spec 名路径分量校验：合法返回 None，非法返回人类可读原因。

    code-review item fbac6439c318：tasks_md_path 把 spec_name 直接内插
    ``spec/changes/<spec>/tasks.md``，含 ``..`` 分量或路径分隔符的名字会让
    parse_tasks_md 读到 tasks.md 之外的任意文件并按 ``^- [x] <id>`` 行解析，
    伪造勾选状态污染 verified→done 门禁判据。上游 spec 名无字符集约束
    （serving.py code-review 2c579adb670f 已认定 spec/changes 目录名等旁路
    可产生此类名字）。
    判定单点复用 serving._spec_name_path_error（code-review item 0e3983704ef9，
    对齐 verdict_evidence._spec_dir_component 先例）：serving 不反向依赖本模块，
    函数内延迟导入无环——「会成环」只对模块级 import 成立（engine 经
    pm_engine/__init__ 模块级 import 本文件），运行期调用点延迟导入时各模块
    均已加载完毕。消除第三份同名拷贝，路径校验规则演化只改 serving 一处，
    不再产生「serving 拒绝、本模块放行」的口径分裂。
    """
    from core.pm_engine.verification.serving import (
        _spec_name_path_error as _serving_spec_name_path_error,
    )

    return _serving_spec_name_path_error(spec_name)


def tasks_md_path(project_root, spec_name) -> Path:
    """tasks.md 规格内路径单点：``<root>/spec/changes/<spec>/tasks.md``。

    判据读取（``parse_tasks_md``）与失败文案里的路径显示都从这里取，禁止
    各自手拼同一相对路径——否则路径变更时判据正确跟随、文案仍指向旧位置，
    失败归因失真（code-review item 52e0dac160b4）。
    """
    return Path(project_root) / "spec" / "changes" / spec_name / "tasks.md"


def parse_tasks_md(project_root, spec_name) -> tuple[list, set]:
    r"""解析 tasks.md 数字任务的勾选状态（D2 单一实现点，中性模块）。

    逐行匹配 ``^- \[(x| )\] (\d+\.\d+[a-z]?)``：``[x]`` 记已勾选，``[ ]`` 记未勾选。

    Returns:
        (all_ids, checked_ids)：
        - all_ids: 按文档顺序的全部数字任务 id（形如 "1.1"、"1.2b"）；
        - checked_ids: 已勾选（``- [x]``）的 id 集合。
    文件缺失/不可读/不含任何数字任务 → ([]， set())——「无缺口概念」，
    调用方判据通过（与既有 _task_completion_blocker 语义一致）。其中文件
    缺失（FileNotFoundError）静默降级；其余读取失败（EIO/EACCES/非 UTF-8
    坏档等）返回同一空结果但记 WARNING 留痕（item 4d8604c531c0）——放行
    语义不变，但坏档与「真无数字任务」事后可审计区分。
    """
    # code-review item fbac6439c318：spec 名先过路径分量校验再拼路径读文件，
    # 非法名按「无缺口概念」降级返回空（与下方「文件缺失」同形态），不把
    # 读取引向 tasks.md 之外的任意文件。
    if _spec_name_path_error(spec_name) is not None:
        return [], set()
    tasks_path = tasks_md_path(project_root, spec_name)
    all_ids: list = []
    checked_ids: set = set()
    try:
        # 不做 exists() 预探测：其只吞 ENOENT/ENOTDIR，EIO/EACCES 会上抛穿透门禁；
        # 直接 read_text，全部异常按「无缺口概念」降级——放行是既有刻意取舍
        # （避免 EIO 上抛穿透门禁），不翻案。分支区分（item 4d8604c531c0）：
        # 文件缺失（FileNotFoundError，含 fast-track 后补 tasks.md 的合法形态）
        # 维持静默；其余 OSError/UnicodeDecodeError 返回同一空结果但记 WARNING
        # ——否则坏档 tasks.md 与「真无数字任务」不可区分，完成度门静默放行
        # 且事后无从审计，与同仓读侧「损坏归一 + warning 留痕」惯例
        # （regression._read_json_file、read_result）不一致。
        for line in tasks_path.read_text(encoding="utf-8").split("\n"):
            m = _TASK_CHECKBOX_RE.match(line)
            if m:
                tid = m.group(2)
                all_ids.append(tid)
                if m.group(1) == "x":
                    checked_ids.add(tid)
    except FileNotFoundError:
        return [], set()
    except (OSError, UnicodeDecodeError, ValueError) as e:
        # FileNotFoundError 是 OSError 子类，except 子句序保证缺失路径不落此；
        # ValueError 为纵深防御兜底（保留不删，code-review item 8589b62ab6f7
        # 拨正归因）：本函数在拼路径/读文件前已先行调 _spec_name_path_error
        # 单点校验（serving 现行实现显式拒绝 NUL/分隔符/'..' 分量，非 None
        # 即提前返回空结果），故「含 NUL 的 spec 名令 read_text 抛 ValueError
        # （embedded null byte，当年 item 10823fe2d23e 立项依据）」的场景
        # 当前不可达——本分支现仅兜校验前置形态或未来校验漂移，按同一
        # 「无缺口概念」降级留痕，不从产物硬门逸出。
        # 消息带 spec 名与路径 + 异常类型摘要（lazy %s，对齐 run_files 惯例）。
        _logger.warning(
            "parse_tasks_md: spec %s 的 tasks.md（%s）读取失败"
            "（%s: %s），按「无缺口概念」降级放行（留痕供审计）",
            spec_name, tasks_path, type(e).__name__, e,
        )
        return [], set()
    return all_ids, checked_ids


def gap_from_result(data, project_root, spec_name) -> list[str]:
    """partial 收工的**真实缺口 id 清单**（诚实退出三处消费的统一口径）。

    fix-robustness-edge-cases 事故（2026-09-17）：诚实退出的三处消费
    （``dispatch._honest_exit_gap`` / ``engine._partial_attribution`` /
    ``engine._task_completion_blocker``）在缺少 ``unfinished`` 时一律回退
    **主树** ``tasks.md`` 的勾选状态。但主树的 ``[x]`` 由
    ``_sync_task_progress`` 在成功 / merge-back 路径回写，而 partial 收敛恰
    恰走不到那条路径——于是「未收敛 → 主树全未勾 → 缺口含全部已完成任务 →
    永远收敛不了」构成读侧自锁，同一轮如实申报的 unattainable 缺口被算成
    「已完成 14 项也未完成」，spec 每轮重派烧 ~$18 且第一轮成果整支丢弃。

    优先级（与产物硬门口径同源，禁止再读主树勾选）：
    1. ``unfinished`` 非空列表 → 直接采信合法条目（实现者显式申报的未完成；
       非法条目经 ``is_task_id`` 剔除留痕，item 0173b820156b）；
    2. 否则以 ``completed_tasks`` 反推：``全部数字任务 id − completed_tasks``
       ——``completed_tasks`` 由产物硬门 ``_check_partial_consistency`` 强制与
       **worktree** ``tasks.md`` 勾选逐条一致，故与结果门同源、不受主树回写
       状态影响；
    3. 两者皆缺（非 partial / 畸形结果）→ 空列表（调用方按既有 fail-closed
       语义处置，不在此处臆造缺口）。

    Returns:
        缺口 id 清单（文档顺序）；无缺口或无法判定 → 空列表。
    """
    # 入口归一（code-review item b518f17b76c9）：truthy 非 dict 不得
    # AttributeError——公开解析层不假设上游已守卫，非 dict 按「无缺口概念」
    # 空列表处置，对齐 parse_unattainable 入口与本仓读侧 isinstance 防御口径。
    if not isinstance(data, dict):
        data = {}
    unfinished = data.get("unfinished")
    if isinstance(unfinished, list) and unfinished:
        # code-review item 727f910f1344：去重保序，与下方 completed_tasks 反推
        # 分支（item a13b782d263d）同口径——结果文件 unfinished 含重复 id 时
        # 缺口清单不得带重复条目进日志/人工待办告警。
        # code-review item 0173b820156b：以 is_task_id 过滤非法条目（非字符串
        # /非 ``x.y`` 形态）再透传，与 completed_tasks 反推分支防御口径对称
        # （all_ids 来自 parse_tasks_md 正则、天然只含合法 id）——impl 车道
        # 结果文件虽经产物硬门 _invalid_task_ids 校验，但绕门车道或门后篡改
        # 形态会把垃圾 id 带进人工待办告警与门禁文案，此处不再单点依赖上游
        # 硬门。非法条目剔除并 WARNING 留痕；全非法 → 空列表（调用方按既有
        # fail-closed 语义处置，不在此处臆造缺口）。
        valid = [t for t in unfinished if is_task_id(t)]
        if len(valid) != len(unfinished):
            _logger.warning(
                "gap_from_result: unfinished 含 %d 个非法任务 id 条目"
                "（非字符串或非 ``x.y``/``x.y<小写字母>`` 形态），已剔除留痕",
                len(unfinished) - len(valid),
            )
        return list(dict.fromkeys(valid))
    completed = data.get("completed_tasks")
    if isinstance(completed, list):
        # code-review item 9afc80c852c8：all_ids 取自主树 tasks.md——三处消费点
        # （engine._partial_attribution / engine._task_completion_blocker /
        # rollback._honest_exit_gap）均传主树 project_root（既有语义），中性模块
        # 不解析 worktree：门禁时点 worktree 可能已被 merge-back/清理移除，
        # 改源会在缺 worktree 时把缺口塌缩成空、令既有收敛翻成 fail-closed
        # 拦截。前提：实现者不在 worktree tasks.md 增补编号任务——若增补且
        # 未完成，completed_tasks（与 worktree 勾选对齐）与主树 all_ids 均不含
        # 它，缺口口径即漏掉该项。
        all_ids, _checked = parse_tasks_md(project_root, spec_name)
        done = {str(t) for t in completed}
        # code-review item a13b782d263d：去重保序——同一 id 被 tasks.md 重复
        # 罗列（如正文与验证修复段各列一次）时，缺口清单不得含重复条目。
        return list(dict.fromkeys(t for t in all_ids if t not in done))
    return []


def honest_exit_convergence_gap(data, project_root, spec_name) -> list[str]:
    """诚实退出收敛判定**单点实现**（fix-redispatch-loop-governance D1/D2b/D4）。

    收敛成立 ⟺ ``impl_status == "partial"``（调用方判定）且
    ``缺口 := gap_from_result(...)`` 非空 且 缺口每一项都 ∈ ``unattainable`` 申报
    且 ``parse_unattainable`` 无非法项（D2b fail-closed——非法申报不得部分采信，
    否则「只卡第一次」降级放行后存在洗白窗口）。

    Returns:
        收敛成立 → 缺口 id 清单（供日志/留痕/人工待办告警）；不收敛 → 空列表。
        调用方 MUST 以「返回非空」为收敛成立判据，与结果文件是否声明 partial
        正交（partial 状态由调用方在调用本函数前判定）。

    fix-robustness-edge-cases 事故（2026-09-17）：缺口口径 MUST 取结果文件
    （``gap_from_result``：``unfinished`` 优先，否则 ``全部任务 − completed_tasks``），
    MUST NOT 回退主树 tasks.md 勾选——主树 ``[x]`` 只在成功/merge-back 路径回写，
    partial 收敛走不到该路径，读它会把已完成任务也算成缺口形成读侧自锁。

    消费点（同一判据，禁止第二套推导）：
    - ``dispatch.rollback._honest_exit_gap``（full/fast-track 两车道共用）；
    - ``engine._task_completion_blocker``（verified→done 门禁诚实退出分支）；
    - ``agent_runner`` 成果继承 keep 判定（partial 且**不**收敛 → 保留 worktree）。
    """
    unattainable_ids, invalid = parse_unattainable(data or {})
    if invalid:
        return []  # D2b：非法申报 fail-closed，不收敛
    if not unattainable_ids:
        return []  # 无申报 → 不收敛（缺口中每一项都须有申报覆盖）
    gap = gap_from_result(data or {}, project_root, spec_name)
    if not gap:
        # 缺口为空而 status=partial 属申报不自洽（产物硬门 _check_partial_consistency
        # 会拦）；此处不重复判定，但 MUST NOT 把「无缺口」当收敛放过。
        return []
    if all(t in unattainable_ids for t in gap):
        return list(gap)
    return []


def declared_unattainable(result) -> list[str]:
    """结果文件 ``unattainable`` 申报的**合法条目**清单（单源薄封装）。

    内部复用既有 ``parse_unattainable``（禁止第二解析点）：申报缺失/为空 →
    空列表；含**任一**非法条目 → 整体返回空列表（fail-closed，与
    ``honest_exit_convergence_gap`` 的 D2b 口径一致——非法申报不得部分采信，
    不告警、不豁免、不注记）。

    消费点（fix-success-unattainable-alert-gap D1/D2，同一 helper 禁第二套）：
    - 车道成功收口申报告警（``dispatch/fast_track.py`` / ``dispatch/queue.py``）：
      success 收工 + 申报非空 → 写 ``impl_unattainable_tasks`` 告警（感知通道
      与顶层 status 解耦，堵死 success+unattainable 静默丢申报形态）；
    - verified→done 门禁申报注记（``engine._task_completion_blocker``）：
      gap ∩ 申报非空 → error 尾部追加「其中 N 项已申报不可达」。

    Returns:
        合法任务 id 清单（去重排序，文档顺序无关——消费方只做集合判定与计数）。
    """
    ids, invalid = parse_unattainable(result)
    if invalid:
        return []
    return sorted(ids)


def _collect_impl_runs(project_root, spec_name, files=None) -> list[tuple[float, Path]]:
    """impl-<spec>-*.jsonl 运行产物的收集单点（item f69bd0bb4fbf）。

    find_impl_run_file 与 parse_run_task_done_cumulative 共用：目录 glob（或
    files 预扫描集过滤）+ 精确归属守卫 + mtime 收集 + OSError 容错只此一处，
    目录布局或归属规则变化（如新增 archive 子目录语义）只改这里。
    files: 调用方预扫描文件集（dashboard 侧 _runs_by_spec_sigs 分组结果）；
        提供时按同名 glob 语义（fnmatch ``impl-<spec>-*.jsonl``、仅活跃目录）
        从中过滤，避免每 spec 重新 glob 整个 runs 目录（fix-dashboard-read-path-
        performance D2：摘要读路径目录 glob 次数为常数）。缺省 None 走 glob。

    Returns:
        [(mtime, Path), ...]；runs 目录缺失或探测失败 → 空列表。条目顺序
        不作保证，排序由调用方按需进行。
    """
    runs_dir = Path(project_root) / ".fenix" / "runs"
    # code-review item 134abf8eb822：spec 名无字符集约束（spec/changes 目录名
    # 等旁路可产生含 glob 元字符的名字），直接内插会让 * ? [ ] 被当元字符解释、
    # 真实产物匹配不到 → 判据静默降级。构造 pattern 前先 glob.escape（3.4+，
    # 将 * ? [ 包裹为方括号字面量）：对下方 Path.glob 与 fnmatch.fnmatch 两个
    # 消费方同语义，且对不含元字符的常规名恒等、零行为变化。
    pattern = f"impl-{glob.escape(spec_name)}-*.jsonl"
    candidates: list = []
    try:
        # is_dir() 探测也纳入守卫：其只吞 ENOENT/ENOTDIR，EIO/EBUSY 会上抛，
        # 探测失败与目录缺失同义（返回空列表）。
        if not runs_dir.is_dir():
            return []
        if files is None:
            for p in runs_dir.glob(pattern):
                try:
                    candidates.append((p.stat().st_mtime, p))
                except OSError:
                    pass
        else:
            for p in files:
                if p.parent.name == "archive":
                    continue  # 只认活跃目录（与 glob 路径一致）
                if not fnmatch.fnmatch(p.name, pattern):
                    continue
                try:
                    candidates.append((p.stat().st_mtime, p))
                except OSError:
                    pass
    except OSError:
        return []
    # 精确归属守卫（范式见 recovery.py）：spec 名互为前缀（fix-x vs fix-x-y）
    # 时 fnmatch/glob 命中不得直接认定——fix-x 不得取到 fix-x-y 的最新产物。
    # 函数内 import（与 recovery.py 同款）：run_task_track 被 agent_runner
    # 初始化路径（result_gate）反向引用，模块级 import 会造成循环导入。
    from core.agent_runner.run_files import run_spec_part
    return [(m, p) for m, p in candidates if run_spec_part(p.stem) == spec_name]


def find_impl_run_file(project_root, spec_name, files=None) -> Path | None:
    """最新一次 impl-<spec>-*.jsonl 运行产物，或 None。

    运行中 STATE.md 的 implementer_run 字段为空，不能用它定位；
    按 mtime 取最新与 worktree 选择（find_implementer_worktree）一致。
    收集/归属过滤下沉 _collect_impl_runs 单点（与 parse_run_task_done_cumulative
    共用，item f69bd0bb4fbf）；files 预扫描集语义见其 docstring。
    """
    candidates = _collect_impl_runs(project_root, spec_name, files)
    if not candidates:
        return None
    candidates.sort(reverse=True)
    return candidates[0][1]


def _copy_run_task_done(result: dict) -> dict:
    """外返拷贝：缓存原件（含各 set/list 字段）不出内部，消费方改写不回污缓存。

    code-review item 0409481a4a86：parse_run_task_done 命中 memo 缓存时若
    原样返回同一 dict/set/list 引用，任一消费方原地改写（``done_ids.add()``
    等）会在 mtime/size 不变期间持续污染后续所有读取且无任何报错。int 等
    不可变字段直接共享，可变容器逐字段复制。
    """
    return {
        k: (set(v) if isinstance(v, set) else list(v) if isinstance(v, list) else v)
        for k, v in result.items()
    }


def parse_run_task_done(run_file: Path) -> dict:
    """解析 impl run 产物的 harness 任务完成状态（容错：任何损坏都不抛异常）。

    该函数为 dashboard 实时叠加与 pm_engine 写侧回写共用的解析核心，
    避免两套正则漂移。详见 _parse_run_task_done 历史语义说明。

    返回值为独立拷贝（缓存原件不外泄），消费方可安全原地改写而不污染缓存
    （item 0409481a4a86）。

    TaskCreate 的 input.subject 内嵌 tasks.md id（如 "Task 1.1: ..."）；
    TaskUpdate 的 taskId 为 1 基创建序（tool_result 形如 "Task #1 created ..."）。

    Returns:
        {"done_ids": set[str],   # 已完成且已创建的 tasks.md id（如 {"1.1","2.3"}）
         "created_count": int,    # TaskCreate 次数（flat 回退对齐上限）
         "flat_done": set[int],   # 已完成任务的创建序下标（0-based，flat 回退用）
         "in_progress_ids": list[str]}  # 进行中任务 id（run-progress-current）：
                    # 最近一次 TaskUpdate 仍为 in_progress 且未 completed；
                    # subject 无编号时回退 "#创建序"
    """
    try:
        st = run_file.stat()
        # 缓存键前提：产物 append-only（等长覆写会同键陈旧命中），
        # 见 _RUN_TASK_CACHE 处注释（item e8ab91a96045）。
        key = (str(run_file), st.st_mtime_ns, st.st_size)
    except OSError:
        return {"done_ids": set(), "created_count": 0, "flat_done": set(), "in_progress_ids": []}
    cached = _RUN_TASK_CACHE.get(key)
    if cached is not None:
        return _copy_run_task_done(cached)

    # Task 事件解析循环收敛到 _scan_task_create_update 单点（含 last_update_status），
    # 禁止在此再造第二套循环。其 OSError 容错返回空三元组 → 空结果继续（与原
    # 「读失败返回空 dict」语义一致，仅多缓存一次空结果；键含 mtime/size，
    # run 文件后续追加自然换键重解析）。
    created_ordered, completed_idx, last_update_status = _scan_task_create_update(run_file)

    created_count = len(created_ordered)
    done_ids = set()
    for idx in completed_idx:
        if 0 <= idx < created_count and created_ordered[idx]:
            done_ids.add(created_ordered[idx])
    flat_done = {i for i in completed_idx if 0 <= i < created_count}

    # 进行中任务（run-progress-current）：最近一次 TaskUpdate 仍为 in_progress
    # 且未 completed 的创建序下标 → 展示用 id（subject 无编号时回退 "#创建序"）
    in_progress_idx = {
        idx
        for idx, s in last_update_status.items()
        if s == "in_progress" and 0 <= idx < created_count
    } - completed_idx
    in_progress_ids = [
        created_ordered[idx] if created_ordered[idx] else f"#{idx + 1}"
        for idx in sorted(in_progress_idx)
    ]

    result = {
        "done_ids": done_ids,
        "created_count": created_count,
        "flat_done": flat_done,
        "in_progress_ids": in_progress_ids,
    }
    if len(_RUN_TASK_CACHE) > 64:
        _RUN_TASK_CACHE.clear()
    _RUN_TASK_CACHE[key] = result
    return _copy_run_task_done(result)


# impl run 文件名中的派发 epoch（同一 dispatch 链的 a1/a2/a3、-rN 重试共享）。
# 例：impl-<spec>-1789476918-a1-r1.jsonl → "1789476918"。
_RUN_EPOCH_RE = re.compile(r"-(\d+)-a\d+(?:-r\d+)?\.jsonl$")


def _run_epoch(run_file: Path) -> str:
    """从 impl run 文件名提取派发 epoch（族键）；无 -aN 形态时以整名兜底。"""
    m = _RUN_EPOCH_RE.search(run_file.name)
    return m.group(1) if m else run_file.name


def _scan_run_events(run_file: Path) -> tuple[list, set, dict, str | None, bool]:
    """单遍扫描 run 产物：Task 记账 + init ``session_id`` + 异常终态标记。

    解析循环单点实现（原 _scan_task_create_update 的循环收口于此并扩展两路
    结论）：一次文件 IO 同时产出 TaskCreate/TaskUpdate 记账、首个 init 事件的
    ``session_id`` 与 ``type=="error"`` 终态行标记，供 parse_run_task_done /
    parse_run_task_done_cumulative 及下方三个扫描器投影消费——
    parse_run_task_done_cumulative 此前对同一文件先后调 _run_session_id /
    _scan_task_create_update / _run_ended_abnormally 三次全量重读（run 产物
    只增，大 spec 家族文件可达数 MB，result_gate 每轮实现收工都要跑一遍）。
    禁止再造第二套循环（理由见 _scan_task_create_update）。

    Returns:
        (created_ordered, completed_idx, last_update_status, session_id,
         ended_abnormally)：
        - created_ordered: 按出现序的 tasks.md id（subject 无编号记 None）；
        - completed_idx: TaskUpdate ``status=completed`` 的 ``taskId - 1`` 集合；
        - last_update_status: ``taskId - 1`` → 最近一次 TaskUpdate status；
        - session_id: 首个 init 事件的 ``session_id``（首个 init 即定格：无值/
          缺失 → None、不再看后续 init；无 init 事件 → None）；
        - ended_abnormally: 任一行 ``type=="error"`` 即 True（先做 ``"error"``
          字面子串快筛再解析——type 值为 "error" 时行内必有该字面，快筛不漏）。
    OSError → ([], set(), {}, None, False)（空五元组；容错：任何损坏都不抛异常）。
    """
    created_ordered: list = []
    completed_idx: set = set()
    last_update_status: dict = {}  # taskId-1 → 最近一次 TaskUpdate status
    session_id: str | None = None
    init_seen = False
    ended_abnormally = False
    try:
        with run_file.open("r", encoding="utf-8", errors="replace") as f:
            for raw in f:
                # error 终态快筛（原 _run_ended_abnormally）：先查子串再解析
                may_error = '"error"' in raw
                line = raw.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except (json.JSONDecodeError, RecursionError):
                    # RecursionError 同族防线（对齐 maintenance_ledger
                    # _parse_lines_to_entries 双捕口径）：深嵌套损坏行的
                    # json.loads 抛 RecursionError（RuntimeError 系、非
                    # JSONDecodeError 子类），漏捕会沿 poll/产物硬门上穿，
                    # 违背本函数「任何损坏都不抛异常」契约。
                    continue
                if not isinstance(entry, dict):
                    continue
                etype = entry.get("type")
                if may_error and etype == "error":
                    ended_abnormally = True
                if etype == "system" and entry.get("subtype") == "init" and not init_seen:
                    init_seen = True  # 首个 init 定格（空/缺失 session_id → None）
                    sid = entry.get("session_id")
                    session_id = str(sid) if sid else None
                if etype != "assistant":
                    continue
                msg = entry.get("message")
                content = msg.get("content") if isinstance(msg, dict) else None
                if not isinstance(content, list):
                    continue
                for c in content:
                    if not isinstance(c, dict) or c.get("type") != "tool_use":
                        continue
                    if c.get("name") == "TaskCreate":
                        inp = c.get("input")
                        # input 非 dict（真值字符串/数字等损坏行）视为无 input，
                        # 与同函数 message/content 的 isinstance 守卫口径一致，
                        # 仍按序占位 append None（保 taskId 索引对齐）。
                        subject = inp.get("subject") if isinstance(inp, dict) else None
                        m = _TASK_ID_RE.search(str(subject or ""))
                        created_ordered.append(m.group(1) if m else None)
                    elif c.get("name") == "TaskUpdate":
                        inp = c.get("input")
                        if not isinstance(inp, dict):
                            continue  # 非 dict 视为无 input，跳过该 tool_use
                        try:
                            n = int(str(inp.get("taskId")))  # 兼容 str/int
                        except (TypeError, ValueError):
                            continue
                        status = inp.get("status")
                        if status:
                            last_update_status[n - 1] = str(status)
                        if status == "completed":
                            completed_idx.add(n - 1)
    except OSError:
        return [], set(), {}, None, False
    return created_ordered, completed_idx, last_update_status, session_id, ended_abnormally


def _scan_task_create_update(run_file: Path) -> tuple[list, set, dict]:
    """扫描单 run 产物的 TaskCreate/TaskUpdate 调用（解析循环单点实现）。

    parse_run_task_done 与 parse_run_task_done_cumulative 均消费本扫描结果，
    禁止再造第二套循环——两套解析一旦漂移（TaskUpdate 输入形态、status 取值
    变化只改一侧），会产出矛盾结论（同模块 docstring 的正则收口理由）。

    Returns:
        (created_ordered, completed_idx, last_update_status)：
        - created_ordered: 按出现序的 tasks.md id（subject 无编号记 None）；
        - completed_idx: TaskUpdate ``status=completed`` 的 ``taskId - 1`` 集合；
        - last_update_status: ``taskId - 1`` → 最近一次 TaskUpdate status。
    OSError → 空三元组（容错：任何损坏都不抛异常）。

    循环实体已收口于 _scan_run_events（含 init session_id / error 终态两路
    扩展结论），本函数返回其 Task 记账投影（签名与语义不变）。
    """
    return _scan_run_events(run_file)[:3]


def parse_run_task_done_cumulative(project_root, spec_name) -> dict:
    """跨轮累积 impl run 的 Task 跟踪状态（D4 交叉核对的正确数据源）。

    修复 2026-09-15 事故：原门只读 mtime 最新**单个** run 的 ``done_ids``，在
    「已完工 worktree 复用做修复轮」时必然误拦——修复轮只改文档、不调
    TaskCreate，``done_ids`` 为空，而门要求覆盖**全部**已勾选任务。

    2026-09-16 事故再修（本函数分族键与义务来源）：

    1. **按 ``session_id`` 分族**（非派发 epoch）：Task 工具的 ``taskId`` 是
       **会话级**计数——``--resume`` 续做共享同一 session、taskId 连续；而
       daemon 因超时/瞬断/跨 provider **新建会话**重派时 session 变化、taskId
       复位。同一 epoch 家族内可有多个 session（实测 a1=fa4d5106 /
       a1-r1=a8e7fbde / a1-r2=327244a4…），若把家族的 create 首尾拼接成一条
       全局序，后一 session 的 ``taskId-1`` 会被前一 session 的 create 顶偏，
       造成映射错位（a1-r1 的 2 个 create 把 a1-r2 的 15 个 create 后移 →
       a1-r2 真实完成的 4.7/4.8 被误映射为 4.5/4.6）。分族内维护累积创建序，
       ``TaskUpdate`` 的 ``taskId`` 作族内索引；跨族取 ``done_ids`` 并集。
       无 ``session_id``（无 init 事件）时按 epoch 分组、族内逐文件裁决：
       「重派新会话（taskId 计数复位，上条事故形态）」与「--resume 续做
       （同会话计数连续、跨文件共享全局序）」在无 init 时字节同构，唯一
       可观察区分信号是 ``completed_idx`` 能否全部被本文件自身 create 序
       解释——全部可解释 → 新建会话，逐文件独立解释（跨文件拼接会把本
       会话 ``taskId-1`` 顶偏到前一文件的 create，恰好复现索引错位）；
       存在越界 idx → 独立解释只能静默丢弃（误判已勾任务未完成），唯一
       自洽解读是续做，并入该 epoch 的累积创建序解释（判据实现见 epoch
       分组循环注记）。
    2. **``tracked_ids`` 只收正常收尾 run 的创建**：被超时/信号杀死的 run
       （``type=="error"`` 终态）Task 记账被截断，「建了 Task 未 TaskUpdate」
       不是漏做证据。此类 run 的 ``TaskCreate`` MUST NOT 产生完成度义务，
       否则该任务永久无法满足（agent 无从知道要补 TaskUpdate，重试再多轮也
       被同一门拒回）。完成记录（``done_ids``）仍取全部 run——已 completed 是
       正向证据；只对「缺失」这一负向结论要求来源可信。

    Returns:
        {"done_ids": set[str],      # 各族中「已创建且已 completed」的 id 并集
         "tracked_ids": set[str],   # 正常收尾 run 中「出现过 TaskCreate」的 id 并集
         "created_count": int}      # 单族最大 TaskCreate 次数（展示用）
    """
    empty = {"done_ids": set(), "tracked_ids": set(), "created_count": 0}
    # 收集单点复用（item f69bd0bb4fbf）：glob + 精确归属守卫 + mtime 收集 +
    # OSError 容错全部下沉 _collect_impl_runs，与 find_impl_run_file 共用；
    # 目录缺失/探测失败/无命中均得空列表 → 按「无 runs 目录」返回 empty。
    files = _collect_impl_runs(project_root, spec_name)
    if not files:
        return empty
    files.sort()

    # 分族键：session_id 优先（taskId 计数器归属会话），无 init 事件回退
    # epoch 分组（族内独立/续做逐文件裁决见 epoch 循环注记与 docstring）。
    # 每文件单遍 _scan_run_events 同时产出分族键、Task 记账与异常终态标记并
    # 缓存到 scans 供族内消费——此前分族/族内两趟对同一文件先后调
    # _run_session_id / _scan_task_create_update / _run_ended_abnormally
    # 三次全量重读（读放大，见 _scan_run_events docstring）。
    families: dict = {}
    scans: dict = {}
    epoch_no_sid: dict = {}
    for _mt, p in files:
        creates, completed_idx, _last_status, sid, ended_abnormally = _scan_run_events(p)
        scans[p] = (creates, completed_idx, ended_abnormally)
        if sid is not None:
            families.setdefault(sid, []).append(p)
        else:
            # 无 init 事件回退 epoch 分组（族内独立/续做逐文件裁决见下方
            # epoch 循环注记与 docstring 第 1 条）。
            epoch_no_sid.setdefault(_run_epoch(p), []).append(p)

    all_done: set = set()
    all_tracked: set = set()
    max_created = 0
    for _key, fam_files in families.items():
        created_ordered: list = []
        for p in fam_files:
            creates, completed_idx, ended_abnormally = scans[p]
            created_ordered.extend(creates)  # 该 run 创建并入族内全局序
            for idx in completed_idx:  # taskId 即族内全局序下标
                if 0 <= idx < len(created_ordered) and created_ordered[idx]:
                    all_done.add(created_ordered[idx])
            # 义务来源：仅正常收尾 run 的创建计入 tracked（异常终止 run 的
            # 记账被截断，不产生完成度义务）。
            if not ended_abnormally:
                for cid in creates:
                    if cid:
                        all_tracked.add(cid)
        max_created = max(max_created, len(created_ordered))

    # 无 init 产物的 epoch 族裁决：无 init 即无从证实跨文件同会话，而
    # 「重派新会话（taskId 计数复位，2026-09-16 事故形态）」与「--resume
    # 续做（同会话计数连续，跨 a1/a2 全局序）」字节同构，唯一可观察区分
    # 信号是 completed_idx 能否全部被本文件自身 create 序解释——全部可
    # 解释 → 新建会话，逐文件独立解释（跨文件拼接会把本会话 taskId-1 顶
    # 偏到前一文件的 create，复现 docstring 自述的索引错位）；存在越界
    # idx → 独立解释只能静默丢弃（误判已勾任务未完成），唯一自洽解读是
    # 续做，并入该 epoch 的累积创建序解释。
    for _epoch, ps in epoch_no_sid.items():
        accumulated: list = []  # 该 epoch 无 init 文件的累积创建序（续做解释用）
        for p in ps:
            creates, completed_idx, ended_abnormally = scans[p]
            accumulated.extend(creates)  # 独立/续做两形态均并入累积序（后续文件可能续做引用）
            standalone = all(0 <= idx < len(creates) for idx in completed_idx)
            order = creates if standalone else accumulated
            for idx in completed_idx:  # taskId 即所选序的 1 起始下标
                if 0 <= idx < len(order) and order[idx]:
                    all_done.add(order[idx])
            if not ended_abnormally:
                for cid in creates:
                    if cid:
                        all_tracked.add(cid)
            max_created = max(max_created, len(order))
    return {"done_ids": all_done, "tracked_ids": all_tracked, "created_count": max_created}


class TaskCompletionWatcher:
    """impl run 轮询路径的「run 内任务完成」增量观测器
    （evo-add-impl-env-blocker-stop-loss 2.1）。

    供 runner 轮询环维护「自最近一次 run 内任务完成起的轮数」：每轮
    ``poll()`` 一次，只读上次位点之后**新追加的字节**（run 产物 O_APPEND
    只增，单轮 IO = O(新增字节)），不重扫全文件——每轮全量重扫在 600 轮
    run 上是 O(N²) IO，观测面自身不得成为轮询开销放大器（design D3）。

    完成语义与 ``_scan_run_events`` 的 TaskUpdate 记账同源（禁止第二套
    口径）：assistant 事件 content 内 ``tool_use`` 名为 ``TaskUpdate`` 且
    ``input.status == "completed"`` 记该 ``taskId - 1`` 完成；按去重集合计
    ``completed_count``——同一任务重复 completed 不增长计数，也就不会把
    轮询环侧的停滞锚点反复重置（重复勾完成不是新进展）。

    任何 IO/解析损坏都容错返回当前计数，不抛异常——观测面故障不得影响
    轮询环与 run 终态。
    """

    def __init__(self, run_file):
        self._path = Path(run_file)
        self._offset = 0        # 已消费到的文件字节位点
        self._pending = b""     # 末行不完整字节的持有缓冲（换行符为界）
        self._completed_idx: set = set()

    @property
    def completed_count(self) -> int:
        """当前观测到的已完成任务数（taskId 去重）。"""
        return len(self._completed_idx)

    def poll(self) -> int:
        """增量消费 run 流新追加字节，返回当前 ``completed_count``。"""
        try:
            size = self._path.stat().st_size
        except OSError:
            return self.completed_count
        if size < self._offset:
            # 文件被截断/替换（run 产物只增，正常不发生）——整体复位重扫，
            # 防位点超前导致永久读不到新字节。
            self._offset = 0
            self._pending = b""
            self._completed_idx = set()
        if size == self._offset:
            return self.completed_count
        try:
            with self._path.open("rb") as f:
                f.seek(self._offset)
                chunk = f.read(size - self._offset)
                self._offset += len(chunk)
        except OSError:
            return self.completed_count
        if not chunk:
            return self.completed_count
        self._pending += chunk
        if b"\n" not in self._pending:
            return self.completed_count
        *lines, self._pending = self._pending.split(b"\n")
        for raw in lines:
            self._consume_line(raw)
        return self.completed_count

    def _consume_line(self, raw: bytes) -> None:
        """解析一条完整事件行，登记 TaskUpdate completed（容错不抛）。"""
        line = raw.strip()
        # 子串快筛（对齐 _scan_run_events 的 may_error 快筛惯例）：绝大多数
        # 转录行不含该字面，免 JSON 解析直接跳过。
        if not line or b"TaskUpdate" not in line:
            return
        try:
            entry = json.loads(line)
        except (json.JSONDecodeError, RecursionError):
            # RecursionError 同族防线（对齐 maintenance_ledger
            # _parse_lines_to_entries 双捕口径）：深嵌套损坏行的 json.loads
            # 抛 RecursionError（RuntimeError 系、非 JSONDecodeError 子类），
            # 漏捕违背本方法「容错不抛」契约。
            return
        if not isinstance(entry, dict) or entry.get("type") != "assistant":
            return
        msg = entry.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, list):
            return
        for c in content:
            if not isinstance(c, dict) or c.get("type") != "tool_use":
                continue
            if c.get("name") != "TaskUpdate":
                continue
            inp = c.get("input")
            if not isinstance(inp, dict):
                continue  # input 非 dict 视为无 input（对齐 _scan_run_events 守卫口径）
            if inp.get("status") != "completed":
                continue
            try:
                n = int(str(inp.get("taskId")))  # 兼容 str/int
            except (TypeError, ValueError):
                continue
            if n < 1:
                # 畸形 taskId（<=0 → 负下标）不入集合：本观测面无生产端
                # created_count 边界过滤兜底，负下标会直接虚增 completed_count。
                continue
            self._completed_idx.add(n - 1)


def read_init_tools(run_file) -> list | None:
    """读 run 产物 init 事件的 tools 数组（fix-impl-tasks-completion-gate D4 能力探测）。

    runner 产物硬门（TaskUpdate 交叉核对的条件化判定）与 prompt_builder（契约段
    条件生成）共用此中性实现——工具可用性由网关/环境决定、跨 run 稳定
    （141/141 runner 派发 run 实测无 TaskCreate），读历史 run 即可判定路由能力。

    Returns:
        tools 列表（可为空）；run 文件缺失 / 不可读 / 无 init 事件 /
        tools 非数组 → None（按「工具不可用」处理，fail-open）。
    """
    if run_file is None:
        return None
    try:
        with Path(run_file).open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except (json.JSONDecodeError, RecursionError):
                    # RecursionError 同族防线（对齐 maintenance_ledger
                    # _parse_lines_to_entries 双捕口径）：深嵌套损坏行的
                    # json.loads 抛 RecursionError（RuntimeError 系、非
                    # JSONDecodeError 子类），漏捕违背 fail-open 契约。
                    continue
                if (
                    isinstance(entry, dict)
                    and entry.get("type") == "system"
                    and entry.get("subtype") == "init"
                ):
                    tools = entry.get("tools")
                    if isinstance(tools, list):
                        return tools
                    return None
    except OSError:
        return None
    return None
