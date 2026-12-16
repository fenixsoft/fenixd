"""core.pm_engine.verification.branch_guard — 分支门 / 交付物门（refactor-verification-module D2）。

从 VerificationPipeline 摘出的分支门禁（分支提交数、零变更哨兵）、交付物门
（交付物缺失）、tasks.md 重新 lint（分支/worktree）、争议交付物、replan 错误
提取与残留断言、env 阻塞复位路径解析。纯结构搬移，零行为变化。

本模块 MUST NOT `import _legacy`（D2b 规则 1：门面依赖以显式 `pipeline` 参数注入）。
"""

import json
import re
import subprocess
from pathlib import Path

from core.git_base_branch import resolve_base_branch
from core.state_machine import FREEZE_ERROR_PREFIX, FROZEN_FIELD
from core.verify_engine.path_safety import safe_component

# git 子进程统一超时（rev-list/status/show 等本地只读查询共用单一来源，
# 异常/超时由各调用方按既有 fail-open/fail-safe 语义自行回退）。
GIT_SUBPROCESS_TIMEOUT_SECONDS = 15

# git 合并判定超时（subprocess timeout；异常/超时按「未合并」fail-safe 回退
# ready 通道——宁可多重实现不可错误直达 testing）。与上方通用
# GIT_SUBPROCESS_TIMEOUT_SECONDS 相互独立：合并判定有独立调参需求
# （误判代价不对称——误判「未合并」只多一轮重实现，误判「已合并」则
# 跳过验证前置），不随通用口径联动调整。
ENV_BLOCK_MERGE_CHECK_TIMEOUT_SECONDS = 10


def resolve_env_blocked_reset_path(spec: dict, project_root) -> str | None:
    """env 阻塞复位路径判定（D1 守卫链）。

    Args:
        spec: STATE.md spec entry（须含 status/error/frozen/branch）。
        project_root: 主树 project_root——git 合并判定统一在此执行
            （subprocess cwd，与验证引擎其他 git 操作同侧）。

    Returns:
        "testing": branch 非空且 merge commit 已在主树历史（实现分支已合并）——
            可走 BLOCKED→TESTING 重验直通道（transition_gate）。
        "ready":   branch 为空（实现阶段熔断）或 branch 未合并——走既有
            BLOCKED→READY 重实现通道（transition）。
        None:      spec 非 blocked，或人工冻结（frozen=True / error 以冻结前缀
            开头），或无法判定——调用方不应触发任何复位转换。
    """
    if not isinstance(spec, dict) or spec.get("status") != "blocked":
        return None
    # 人工冻结：frozen 结构化标记或 error 文本契约（FREEZE_ERROR_PREFIX）任一
    # 命中即视为人工冻结，不走自动复位（人工处置是唯一出路）。
    if spec.get(FROZEN_FIELD):
        return None
    error = str(spec.get("error") or "")
    if error.startswith(FREEZE_ERROR_PREFIX):
        return None
    branch = spec.get("branch")
    if not branch:
        return "ready"
    if _branch_merged_into_tree(branch, project_root):
        return "testing"
    return "ready"


def _branch_merged_into_tree(branch: str, project_root) -> bool:
    """branch 的 merge commit 是否存在于主树历史（git merge-base --is-ancestor）。

    统一在主树 project_root 执行（design D4：worktree 布局差异不影响判定）；
    subprocess 异常（git 不可用/仓库异常/超时）一律按「未合并」fail-safe 处理——
    宁可回退 ready 全量重实现，不可错误直达 testing 造成验证前置缺失。
    """
    try:
        root = Path(project_root)
        branch = str(branch)
        # 引用名形态校验（code-review item 870d1209f969）：branch 取自人工可编辑
        # STATE.md，以 "-" 开头的值作为独立 argv 会被 git 按选项解析（如 "--help"
        # 以 0 退出被误判「已合并」），令 BLOCKED→TESTING 直通道跳过重实现前置；
        # 与文件内既有异常 fail-safe 同口径，非法形态一律按「未合并」返回 False。
        if branch.startswith("-"):
            return False
        result = subprocess.run(
            ["git", "merge-base", "--is-ancestor", branch, "HEAD"],
            cwd=str(root),
            capture_output=True,
            timeout=ENV_BLOCK_MERGE_CHECK_TIMEOUT_SECONDS,
        )
        return result.returncode == 0
    except Exception:
        return False


def _implementation_branch_has_commits(pipeline, result) -> bool:
    """实现分支相对基线分支是否已有提交（`git rev-list --count <基线>..<branch>` > 0）。

    Conservative fail-open：``result.branch`` 为空或 rev-list 失败/超时一律
    返回 False（→ 调用方走重派，不吞风险）。供 fast-track 死亡路径分流
    （dispatch._run_fast_track_flow）与 ``_implementer_zero_change`` 共用。
    """
    count = _branch_commit_count(pipeline, result)
    return count is not None and count > 0


def _branch_commit_count(pipeline, result) -> int | None:
    """实现分支相对基线分支的提交数（`git rev-list --count <基线>..<branch>`）。

    单一来源（fix-fasttrack-resultfile-missing-redispatch D1）：供
    ``_implementation_branch_has_commits`` 与 ``_implementer_zero_change``
    共用。基线经共享解析器 ``core.git_base_branch.resolve_base_branch``
    单源解析（evo-fix-resume-base-branch-portability 6.1，替换旧
    ``baselines = ["main"]`` 候选循环 + origin/HEAD 回落探测两连击）：
    origin/HEAD → 本地 main → 本地 master → 回退 "main"。main 主干仓库
    解析结果同为 main、rev-list 逐字节同参（零漂移）；master 主干无 remote
    仓库由恒 None（fail-open 漏报空转）变为正确计数。``result.branch`` 为
    空或 rev-list 失败/超时返回 None（调用方各自按 conservative fail-open
    处置，不吞风险；解析器吞异常回退常量、不抛错，失败方向由 rev-list
    自身维持——分支不存在时同样非零退出 → 仍返回 None）。
    """
    branch = getattr(result, "branch", None)
    if not branch:
        return None
    # 引用名形态校验（code-review item 12bdd5196c3e）：branch 取自 run 结果/
    # 人工可编辑 STATE.md，以 "-" 开头的值拼进 rev 形态 f"{base}..{branch}" 后
    # 整体不以 '-' 开头，git 会按未知 revision 非零退出走下方既有 fail-open
    # 返回 None（方向安全），但同文件 _branch_merged_into_tree
    # （item 870d1209f969）与 _tasks_md_relint_from_branch（item d0c32d7685ef）
    # 双落点均对该形态显式拒绝，本落点此前静默无留痕。比照
    # _tasks_md_relint_from_branch 口径补校验：命中时 WARNING 留痕并按既有
    # fail-open 契约返回 None，保持同文件三种 git 判定口径同步。
    if str(branch).startswith("-"):
        pipeline._context.logger.warning(
            "pm_engine",
            f"分支提交数查询跳过（branch 非法形态，前导 '-'）：{branch!r}",
        )
        return None
    root = str(pipeline._context.project_root)
    # 先解析后 rev-list 一次（无 remote 的 master 主干仓库直接命中，省去
    # 旧实现「main 失败 → 探 origin/HEAD 再试」的第二次探测子进程）。
    base = resolve_base_branch(root, timeout=GIT_SUBPROCESS_TIMEOUT_SECONDS)
    try:
        r = subprocess.run(
            ["git", "rev-list", "--count", f"{base}..{branch}"],
            capture_output=True,
            text=True,
            # 显式 UTF-8（与 _tasks_md_relint_from_branch、
            # worktree_manager/queries.py 既有修复同口径）：text=True 缺省按
            # locale 解码，非 UTF-8 locale 下非 ASCII 输出抛 UnicodeDecodeError。
            encoding="utf-8",
            errors="replace",
            timeout=GIT_SUBPROCESS_TIMEOUT_SECONDS,
            cwd=root,
        )
        if r.returncode != 0:
            return None
        # int 解析纳入 try（docstring fail-open 契约）：returncode==0 但 stdout
        # 混入非数字内容（如 git 被包装脚本注入告警行）时 int() 抛 ValueError，
        # 同样按失败方向返回 None，不沿调用链抛穿。
        return int(r.stdout.strip() or "0")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def _implementer_zero_change(pipeline, spec_name: str, result) -> bool:
    """实现器零变更成功判定：分支零新提交 且 全程零编辑类工具调用
    （Edit/Write/MultiEdit/NotebookEdit）且 worktree 无未提交改动。

    分支缺失（result.branch 为空）不判定（保持既有行为，向后兼容）。
    worktree 未提交改动补查（19a447af3bfc）：Bash 重定向/heredoc 等写
    通道落盘不产生 tool_use 记录，仅凭工具名判定会把真实改动误判空转、
    触发重派（未提交改动随后随 worktree 复位丢失）；存在未提交改动即按
    非零变更返回 False，杜绝误重派。该项的失败降级分两条路径：
    git status 非零退出 → 按非零变更保守处理（不重派）；无 worktree/
    子进程异常 → 按跳过处理，维持既有「仅按工具名判定」语义（不吞空转
    侦测能力）。
    """
    branch = getattr(result, "branch", None)
    if not branch:
        return False
    count = _branch_commit_count(pipeline, result)
    if count is None:
        return False  # rev-list 失败/超时 → fail-open 不判零变更（既有语义）
    if count > 0:
        return False  # 有新提交 → 正常成功
    # 分支零提交，再看运行产物中是否有编辑类工具调用
    # run_id 净化（code-review item d115cd7daf24）：run_id 源自 run 结果文件
    # 而非框架常量，含分隔符或 ``..`` 成分经 f-string 拼接会牵出 runs 目录；
    # 与仓库 verify-progress 拼接点统一经 safe_component 口径（legacy.py
    # report 保全、escalation 目录成分同源）。净化为非法形态留痕（INFO 级）
    # 后按既有「无 run 流」路径处理（文件不存在 → 下方 OSError 兜底按
    # 非零变更保守返回，行为不变）。
    raw_run_id = str(result.run_id or "")
    safe_run_id = safe_component(raw_run_id)
    if safe_run_id != raw_run_id:
        pipeline._context.logger.info(
            "pm_engine",
            f"零变更哨 run_id 非法形态已净化（按无 run 流处理）："
            f"{raw_run_id!r} -> {safe_run_id!r}",
        )
    run_file = pipeline._context.project_root / ".fenix" / "runs" / f"{safe_run_id}.jsonl"
    try:
        # 显式 UTF-8 + errors=replace（与本文件上方 rev-list、git status
        # 两处同口径）：run 流末行半写在多字节字符中间时，严格解码在迭代
        # 即抛 UnicodeDecodeError（ValueError 族、非 OSError 子类），不被
        # 下方 except OSError 捕获，破坏零变更哨 fail-open 契约。
        with run_file.open(encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    d = json.loads(line)
                except (json.JSONDecodeError, RecursionError):
                    continue
                if not isinstance(d, dict):
                    continue
                if d.get("type") != "assistant":
                    continue
                # message 为非 dict 载荷（JSON 字符串/数字/列表等）时不调 .get，
                # 防 AttributeError 逸出零变更判定的 fail-open 口径。
                msg = d.get("message")
                content = msg.get("content") if isinstance(msg, dict) else None
                # content 为非列表载荷（JSON 数字/字符串等标量）时不迭代，
                # 防 TypeError 逸出零变更判定的 fail-open 口径（与上方 msg
                # 防御同构）；非列表按无编辑工具调用处理。
                if not isinstance(content, list):
                    continue
                for c in content:
                    if (
                        isinstance(c, dict)
                        and c.get("type") == "tool_use"
                        and c.get("name") in ("Edit", "Write", "MultiEdit", "NotebookEdit")
                    ):
                        return False
    except OSError:
        return False
    # 零提交 + 零编辑类工具调用后补查 worktree 未提交改动（19a447af3bfc）：
    # Bash 重定向/heredoc 等写通道落盘的改动无 tool_use 记录，仅凭工具名
    # 会把真实改动误判空转触发重派（未提交改动随后随 worktree 复位丢失）。
    # 存在未提交改动 → 非零变更（return False）；查询失败（无 worktree/子进程
    # 异常）跳过本检查，维持既有「仅按工具名判定」语义。
    # worktree 路径查询经 pipeline._pm 门面回引——context 的 agent_runner
    # 车道仅包装 _execute_agent，未承载 worktree_manager，故此处为车道外的
    # 显式豁免，MUST NOT 从 _context 取；worktree_manager 接线变化时须与
    # _deliverable_gate_missing 的门面回引豁免双处同步。
    try:
        worktree = pipeline._pm.agent_runner.worktree_manager.find_worktree_path(branch)
        if worktree:
            r = subprocess.run(
                ["git", "-C", str(worktree), "status", "--porcelain"],
                capture_output=True,
                text=True,
                # 显式 UTF-8（与 _tasks_md_relint_from_branch 同口径）：防
                # 非 UTF-8 locale 下非 ASCII 输出抛 UnicodeDecodeError。
                encoding="utf-8",
                errors="replace",
                timeout=GIT_SUBPROCESS_TIMEOUT_SECONDS,
            )
            if r.returncode != 0:
                return False
            if r.stdout.strip():
                return False
    except Exception:
        pass
    return True


def _deliverable_gate_missing(pipeline, spec_name: str, result) -> list:
    """交付物守卫：返回 SPEC 声明与实现分支现实的差异条目清单。

    纯文件存在性检查（add-implementer-deliverable-gate D3）：从 SPEC
    声明提取路径，逐一在 ``result.branch`` 的 HEAD 提交中校验 blob 存在。
    校验基准为实现分支（worktree 已清理，仅分支留存）。

    声明来源（add-declaration-relocation-protocol D1）：统一解析入口
    ``resolve_effective_declaration`` 的分层结果（分支/worktree 版本优先、
    主树回退）——MUST NOT 硬编码读主树 ``project_root/spec/changes/<spec>/
    tasks.md``（后者是实现方与验收方错层的根因：上游重构致规划期声明路径
    失效时，主树声明陈旧且永不满足，重派复用同分支原地打转）。

    结构化返回（add-deliverable-delete-kind D3 + 收缩防护 D3 产出）：返回类型
    为 ``list[dict]``，每项 ``{"path": str, "kind": str,
    "violation": "missing"|"undeleted"|"removed"}``。``violation`` 语义由
    ``kind`` 决定——``new``/``modify``：分支 HEAD 无该 blob → ``missing``；
    ``delete``：分支 HEAD 仍有该 blob → ``undeleted``（反判）；``removed``
    为收缩防护产出（基线路径在生效声明中被无声剔除，见
    ``check_declaration_shrinkage``，与缺件同源入裁决流水线）。kind 来自
    声明段条目；正则回退路径无 kind 概念，统一按 non-delete 语义（缺失即
    ``missing``）。

    Returns:
        差异条目列表；空列表表示放行（含无路径 SPEC 跳过场景）。
    """
    from core.deliverables import (
        check_declaration_shrinkage,
        extract_paths_typed,
        load_declaration_baseline,
        relocation_credential_target,
        resolve_effective_declaration,
    )

    project_root = pipeline._context.project_root
    branch = getattr(result, "branch", None)
    # 统一解析入口：worktree 内文件 > git show <branch> > 主树（D1）。
    # worktree 路径：实现 run 收口时通常已清理，仅 fast-track 保留；有则传入
    # （worktree 内是「在测的那份」的最高优先位）。worktree_manager 查询失败
    # 静默跳过（fail-safe，回退分支/主树读取）。
    worktree_path = None
    if branch:
        # worktree 查询经 pipeline._pm 门面回引——context 的 agent_runner
        # 车道仅包装 _execute_agent，未承载 worktree_manager，故此处为车道外
        # 的显式豁免，MUST NOT 从 _context 取；worktree_manager 接线变化时须
        # 与 _implementer_zero_change 的门面回引豁免双处同步（同函数
        # _exists_on_branch 的 file_exists_on_branch 同属本豁免）。
        try:
            worktree_path = pipeline._pm.agent_runner.worktree_manager.find_worktree_path(branch)
        except Exception:
            worktree_path = None
    # 异常包裹（code-review item 5789df8a5e2e）：比照同函数
    # load_declaration_baseline 的包裹口径——上游解析契约漂移抛错时异常不得
    # 冲出守卫（部分调用点如 dispatch/fast_track 零变更哨外层无 try 兜底），
    # WARNING 留痕后按既有「声明解析失败→保守放行」语义返回 []。
    try:
        resolved = resolve_effective_declaration(
            spec_name,
            branch=branch,
            worktree_path=worktree_path,
            project_root=project_root,
        )
    except Exception as e:
        pipeline._context.logger.warning(
            "pm_engine",
            f"交付物守卫声明解析失败 '{spec_name}'"
            f"（疑似上游契约漂移，保守放行）: {e}",
        )
        return []
    # .get 访问（code-review item 2037be0ba28e）：resolve_effective_declaration
    # 契约漂移（键改名/缺键）时直接下标会让 KeyError 从守卫冲出，不走守卫既有
    # 的保守放行路径——比照同契约消费方 estimate_spec_scale 的 .get 口径，按键
    # 成员缺失检测（source 取值 None 属合法返回，不能按值判缺），缺键显式记
    # 「疑似上游契约漂移」并保守放行（返回 []）。
    drift_keys = [
        k
        for k in ("deliverables", "references", "source", "entries")
        if k not in resolved
    ]
    if drift_keys:
        pipeline._context.logger.warning(
            "pm_engine",
            f"交付物守卫声明解析结果缺键 {drift_keys}"
            f"（spec '{spec_name}'，疑似上游契约漂移，保守放行）",
        )
        return []
    typed = {
        "deliverables": resolved.get("deliverables"),
        "references": resolved.get("references"),
    }
    # 值形态归一（code-review item 494a5643c206）：缺键已由上方 drift_keys
    # 防御，值漂移（None/非列表）未归一——二者非同空时不触发下方
    # extract_paths_typed 回退，declared/references 直接参与迭代会让
    # TypeError 冲出守卫、破坏守卫「任何异常保守放行/留痕」口径。比照
    # entries 的条目形状防御同构处理：非列表按空表处理并记「疑似上游
    # 契约漂移」留痕；归一后二者同空自然走既有回退/无路径跳过路径，
    # 不单独放行。
    for _field in ("deliverables", "references"):
        if not isinstance(typed[_field], list):
            pipeline._context.logger.warning(
                "pm_engine",
                f"交付物守卫声明解析结果 '{_field}' 非列表"
                f"（spec '{spec_name}'，疑似上游契约漂移，按空表处理）",
            )
            typed[_field] = []
    decl_source = resolved.get("source")
    entries = resolved.get("entries")
    # 值形态归一（code-review item f0dc513f6280）：与上方 deliverables/
    # references 同构——None 已由消费点 `entries or []` 兜住，真值标量
    # （int/bool 等）兜不住，直接参与下方 kind 映射迭代与
    # check_declaration_shrinkage 透传会让 TypeError 冲出守卫、破坏守卫
    # 「任何异常保守放行/留痕」口径。非列表按空表处理并记「疑似上游契约
    # 漂移」留痕（与 494a5643c206 同口径）。
    if not isinstance(entries, list):
        pipeline._context.logger.warning(
            "pm_engine",
            "交付物守卫声明解析结果 'entries' 非列表"
            f"（spec '{spec_name}'，疑似上游契约漂移，按空表处理）",
        )
        entries = []
    # 无声明段（含两处均不可用）：回退 extract_paths_typed（向后兼容存量 spec）。
    # 回退读取目标 = 生效声明所在目录（worktree 内优先；分支版本无落盘位置时
    # 回读主树目录，与解析回退语义一致）。
    # [fenix-ignore:c1f4a9ed2b5c] 上游 resolve_effective_declaration 把「空声明段/无有效条目」一律归一为无声明（entries 为 None 即三层回退），不存在可区分的「声明段存在但为空」形态，此处回退即设计语义。
    if not typed["deliverables"] and not typed["references"]:
        # spec_name 形态净化（code-review item d88f553fa290）：非法名（含路径
        # 分隔符/纯点成分等）在上游 resolve_effective_declaration 已被拒收为
        # 「无声明段」空结果（source/spec_dir 均 None），该空结果落到本回退
        # 分支时 spec_dir 为 None，裸 spec_name 会被重新拼进
        # project_root/spec/changes/<name>——上游消除的拼接越界面在回退点
        # 复活，extract_paths_typed 会越界读取任意目录的声明文档。比照同文件
        # _relint_spec_name_ok 的 safe_component 口径（同 _implementer_zero_change
        # 对 run_id 的净化），净化后不等 → WARNING 留痕并按「无路径 SPEC
        # 跳过守卫」既有 fail-open 语义返回 []。
        raw_spec_name = str(spec_name)
        safe_spec_name = safe_component(raw_spec_name)
        if safe_spec_name != raw_spec_name:
            pipeline._context.logger.warning(
                "pm_engine",
                f"交付物守卫跳过（spec_name 非法形态已净化）："
                f"{raw_spec_name!r} -> {safe_spec_name!r}",
            )
            return []
        fallback_dir = resolved.get("spec_dir") or (
            project_root / "spec" / "changes" / spec_name
        )
        # 异常包裹（code-review item 5789df8a5e2e）：回退提取同为声明解析面，
        # 比照同函数 load_declaration_baseline 口径——失败 WARNING 留痕后按
        # 既有「无路径 SPEC 跳过守卫」fail-open 语义返回 []。
        try:
            typed = extract_paths_typed(fallback_dir)
        except Exception as e:
            pipeline._context.logger.warning(
                "pm_engine",
                f"交付物守卫声明解析失败 '{spec_name}'"
                f"（extract_paths_typed 回退异常，保守放行）: {e}",
            )
            return []
        decl_source = "extracted"
    # 元素形态归一（code-review item afa1903eff78）：上方 494a5643c206 仅做
    # 容器级 isinstance(list) 归一，元素本身未归一——typed 提取器/正则回退
    # 契约漂移产出非 str 路径元素时，_exists_on_branch 的 try 兜底只兜得住
    # 查询点：non-delete 分支按 not None 判 missing 后，violations.sort
    # （str/非 str 混排）与 missing_refs 的 ', '.join 会抛 TypeError 冲出
    # 守卫，破坏「任何异常保守放行/留痕」口径。比照 entries 条目级防御与
    # 494a5643c206 的「漂移即过滤 + WARNING 留痕」同款风格：过滤非 str
    # 元素并回写 typed，保证收缩防护通道（check_declaration_shrinkage）
    # 收到同口径归一结果；归一点放在 resolved 与 extract_paths_typed 回退
    # 两路汇合之后，单点覆盖双来源。str 元素原样通过，正常路径行为不变。
    for _field in ("deliverables", "references"):
        _paths = typed[_field]
        _bad = [p for p in _paths if not isinstance(p, str)]
        if _bad:
            pipeline._context.logger.warning(
                "pm_engine",
                f"交付物守卫声明解析结果 '{_field}' 含非 str 路径元素 {_bad!r}"
                f"（spec '{spec_name}'，疑似上游契约漂移，过滤后继续）",
            )
            typed[_field] = [p for p in _paths if isinstance(p, str)]
    declared = typed["deliverables"]
    references = typed["references"]
    # 基线预载（code-review item c10970892c96）：原「无路径 SPEC 跳过守卫」
    # 早退位于基线加载与 check_declaration_shrinkage 之前——三层声明解析同时
    # 得空（声明段被整体清空，或解析异常走 extract_paths_typed 回退后仍为空）
    # 时，即使派发时落盘的基线快照存在且含条目，removed 收缩违规连同「本轮未
    # 做收缩判定」降级审计留痕一并被静默跳过；全量删条目正是收缩防护要拦的
    # 「删条目绕门」极形，解析抖动窗口内该 bypass 无任何痕迹可循。收窄为
    # 「无路径**且**基线缺失/条目为空才跳过」：declared/references 均空但基线
    # 含条目 → 不早退，继续走下方收缩判定（生效条目为空 → 基线条目全量为
    # removed 候选，由分支满足性与豁免条款收口）。基线在此预载并供下方加载点
    # 复用（仅 None 时补读），「有路径」既有路径的加载时机与降级留痕口径不变，
    # 无重复读盘。
    baseline = None
    if not declared and not references:
        try:
            baseline = load_declaration_baseline(spec_name, project_root)
        except Exception as e:
            pipeline._context.logger.warning(
                "pm_engine",
                f"基线快照读取异常 '{spec_name}'（收缩防护降级保守）: {e}",
            )
            baseline = None
        # 判别口径与 check_declaration_shrinkage 自身的基线有效性校验同构
        # （entries 须为非空 list）：条目为空的基线本就判不出 removed，按
        # 「无可用基线」归入既有向后兼容跳过。
        _base_entries = (
            baseline.get("entries") if isinstance(baseline, dict) else None
        )
        if not isinstance(_base_entries, list) or not _base_entries:
            # 无路径 SPEC 且基线缺失/条目为空：跳过守卫，行为退化到守卫上线
            # 前（向后兼容——无可用基线即无从判定收缩）。
            return []
        # 无路径但基线含条目：生效声明与派发时基线不符（疑似声明段被整体清空
        # 或解析异常回退为空），WARNING 留痕后不跳过守卫——缺失校验循环对空
        # 清单自然为空操作，收缩判定按全量剔除候选继续。
        pipeline._context.logger.warning(
            "pm_engine",
            f"交付物守卫：生效声明为零路径但基线快照含 {len(_base_entries)} 条"
            f"条目（spec '{spec_name}'，疑似声明段被整体清空/解析异常，"
            f"继续收缩判定）",
        )
    # kind 映射：声明段条目提供 path→kind（供反判 delete / 收缩判定）；
    # 正则回退无 kind 概念，全部按 non-delete 语义（缺失即 missing）。
    kind_by_path: dict = {}
    if decl_source != "extracted":
        for e in entries or []:
            # 条目形状防御（与 _disputed_deliverables/_implementer_zero_change
            # 的载荷防御同口径）：非 dict 或缺 path 跳过；kind 缺省按 "new"，
            # 与下方 kind_by_path.get(p, "new") 的回退语义一致，防 KeyError
            # 逸出守卫。
            if not isinstance(e, dict) or not e.get("path"):
                continue
            kind_by_path[e["path"]] = e.get("kind", "new")
    if not branch:
        # 无分支无法校验存活交付物：保守放行（与既有零变更哨共用缺失判定），
        # 交由零变更哨/merge 流程兜底
        return []

    def _exists_on_branch(path: str) -> bool | None:
        # 字面路径校验（.fenix 前缀归一化已退役，见本方法 docstring）
        # 属性缺失/查询异常返回 None（无法判定，code-review item
        # a6e415ce889a）：统一回退 False 对 new/modify 缺失判定是保守方向
        # （误报 missing 可入裁决流水线），但对 delete 反判（undeleted）会把
        # 查询失败当作「已删除」静默漏掉——硬闸在该路径 fail-open，与
        # 「保守回退」语义不符。三态化（True/False/None）后失败方向由调用方
        # 按 kind 决定：delete 类 None 跳过 undeleted 反判并 WARNING 留痕，
        # new/modify 类 None 沿用既有 False 的保守方向（报 missing）。
        # try/except 本身仍防桩 pm / 接线变化时 AttributeError 从守卫抛穿
        # （code-review item 2d18a722b42c）；WARNING 留痕供接线回归排查。
        try:
            wm = pipeline._pm.agent_runner.worktree_manager
            return wm.file_exists_on_branch(branch, path)
        except Exception as e:
            pipeline._context.logger.warning(
                "pm_engine",
                f"交付物守卫分支存在性查询失败 '{spec_name}'"
                f"（{branch}:{path}，无法判定，由调用方按 kind 决定失败方向）: {e}",
            )
            return None

    # 交付物（硬校验）：按 kind 区分违规类别——
    #   new/modify 缺失 → missing（既有一致行为）；
    #   delete 仍存在 → undeleted（反判，D3 结构化返回）；
    #   delete 查询失败（None）→ 跳过 undeleted 反判 + WARNING 留痕
    #   （a6e415ce889a：无法判定不静默核销、也不误伤）；new/modify 的
    #   None 沿用既有 False 语义按缺失保守处理。
    violations: list = []
    for p in declared:
        kind = kind_by_path.get(p, "new")
        if kind == "delete":
            exists = _exists_on_branch(p)
            if exists is True:
                violations.append({"path": p, "kind": "delete", "violation": "undeleted"})
            elif exists is None:
                pipeline._context.logger.warning(
                    "pm_engine",
                    f"交付物守卫 delete 反判无法判定 '{spec_name}'"
                    f"（{branch}:{p}，查询失败，跳过 undeleted 判定留痕）",
                )
        else:
            if not _exists_on_branch(p):
                violations.append({"path": p, "kind": kind, "violation": "missing"})

    # 收缩防护（D3，add-declaration-relocation-protocol）：以派发时落盘的可信
    # 基线快照为参照，基线路径在生效声明中被无声剔除（删条目/改 kind 绕门）→
    # removed 违规，与缺件同源进入裁决流水线（2.6，MUST NOT 被排除/静默放行/
    # 无界重派）。基线不可用（未落盘/读取失败）→ 保守降级不产出违规 + 审计留痕
    # 「本轮未做收缩判定」（2.4）。
    if baseline is None:
        # 无路径收窄路径（item c10970892c96）已在上方预载基线（非 None 才能穿
        # 透到此处）；「有路径」既有路径在此首次加载，时机与异常降级口径不变。
        try:
            baseline = load_declaration_baseline(spec_name, project_root)
        except Exception as e:
            pipeline._context.logger.warning(
                "pm_engine",
                f"基线快照读取异常 '{spec_name}'（收缩防护降级保守）: {e}",
            )
            baseline = None
    if baseline is None:
        pipeline._context.logger.warning(
            "pm_engine",
            f"本轮未做收缩判定 '{spec_name}'（基线快照缺失/不可用，"
            f"保守不误伤正常轮次）",
        )
    else:
        # 异常包裹（code-review item 5789df8a5e2e）：比照同函数
        # load_declaration_baseline 的包裹口径——收缩判定上游契约漂移抛错时
        # 异常不得冲出守卫，WARNING 留痕后按「基线不可用」既有降级语义处置
        # （removed_items 置空，本轮不产出违规、不误伤正常轮次）。
        try:
            removed_items = check_declaration_shrinkage(
                baseline,
                typed,
                entries or [],
                branch,
                project_root,
            )
        except Exception as e:
            pipeline._context.logger.warning(
                "pm_engine",
                f"收缩防护判定异常 '{spec_name}'"
                f"（按基线不可用降级保守，本轮不产出违规）: {e}",
            )
            removed_items = []
        # 元素形态归一（code-review item 5a5e3c60187e）：上方 try 只拦
        # check_declaration_shrinkage 的抛错，返回元素本身非 dict 或缺 path
        # 键的契约漂移不被拦截——并入 violations 后凭据核销（v["path"] 下标，
        # 查询异常留痕 f-string 亦引用）与 violations.sort(key=v["path"]) 会
        # KeyError/TypeError 冲出守卫，与本函数对 entries/typed 的元素级
        # 防御口径（afa1903eff78 等）不一致。比照同款「漂移即过滤 + WARNING
        # 留痕」：过滤非 dict 或缺 path 的条目后再并入，正常元素原样通过，
        # 凭据核销与 sort 行为不变。
        _bad_removed = [
            v for v in removed_items
            if not isinstance(v, dict) or not v.get("path")
        ]
        if _bad_removed:
            pipeline._context.logger.warning(
                "pm_engine",
                f"收缩防护判定结果含形态漂移条目 {_bad_removed!r}"
                f"（spec '{spec_name}'，疑似上游契约漂移，过滤后继续）",
            )
            removed_items = [
                v for v in removed_items
                if isinstance(v, dict) and v.get("path")
            ]
        if removed_items:
            pipeline._context.logger.warning(
                "pm_engine",
                f"收缩防护判定 '{spec_name}': {len(removed_items)} 条基线路径被"
                f"无声剔除（removed）——走裁决流水线，不得静默放行",
            )
        # 合并入结构化返回（2.5）：removed 与 missing 同源供下游按 kind 分化
        violations.extend(removed_items)

    # 凭据核销（fix-relocation-writeback-layer D4，Task 4.2/4.3）：仅对
    # ``violation == "missing"`` 条目判定——旧路径在 dispute 审计流已有
    # typo/重定位凭据（``relocation_credential_target`` 返回替代路径）**且替代
    # 路径在实现分支 HEAD 真实存在** → 视为已核销，不加入违规清单。该路径不
    # 依赖本轮 judge 是否再跑：上一轮落册的凭据在下一轮未 merge-back 时仍生效
    # ——正是「重派但无从改」死循环（add-code-review-auto-fix 31h 事故）的解药。
    # 作用域守卫：``undeleted``/``removed`` MUST NOT 被本条吞掉（其豁免仍走既有
    # ``check_declaration_shrinkage`` 通道）。防空洞核销：替代路径为空或不在
    # 分支 HEAD → 不核销，走既有缺件处置。
    redeemed_violations: list = []
    kept_violations: list = []
    for v in violations:
        if v.get("violation") != "missing":
            kept_violations.append(v)
            continue
        try:
            cred_target = relocation_credential_target(project_root, v["path"])
        except Exception as e:
            pipeline._context.logger.warning(
                "pm_engine",
                f"凭据核销查询异常 '{spec_name}'（{v['path']}，保守不核销）: {e}",
            )
            cred_target = None
        if cred_target and _exists_on_branch(cred_target):
            redeemed_violations.append((v["path"], cred_target))
            continue
        kept_violations.append(v)
    for old_path, target in redeemed_violations:
        pipeline._context.logger.info(
            "pm_engine",
            f"缺件凭据核销 '{spec_name}': {old_path} → {target}"
            f"（来源=dispute 凭据，替代路径在分支 {branch} HEAD 存在）"
            f"—视为已收敛，不报 missing",
            context={"spec": spec_name, "branch": branch,
                     "old_path": old_path, "new_path": target},
        )
    violations = kept_violations

    violations.sort(key=lambda v: v["path"])

    # 引用（软校验，D4）：缺失仅审计留痕——引用错误不该阻断实现
    missing_refs = [p for p in references if not _exists_on_branch(p)]
    if missing_refs:
        # component 用 "deliverable-reference-missing" 而非全模块统一的
        # "pm_engine"：刻意的可过滤标签（事件语义）——tests/
        # test_deliverable_gate.py 按该组件名过滤断言，勿按模块约定统一。
        pipeline._context.logger.warning(
            "deliverable-reference-missing",
            f"引用类路径在实现分支中不存在（仅审计留痕，不阻断）："
            f"{spec_name} -> {', '.join(missing_refs)}",
            context={
                "spec": spec_name,
                "branch": branch,
                "source": decl_source,
                "missing_references": missing_refs,
            },
        )
    return violations


def _relint_spec_name_ok(pipeline, spec_name: str) -> bool:
    """tasks.md relint 的 spec_name 形态净化（branch/worktree 两落点共用）。

    spec_name 取自人工可编辑的 STATE.md，拼进 rev 形态
    （"<branch>:spec/changes/<spec_name>/tasks.md"）或文件路径时，含分隔符
    或 ``..`` 的值可读越预期目录。与本文件 _implementer_zero_change 对
    run_id 的净化同口径（code-review item ed9055c3633e）：经 safe_component
    净化后不等 → WARNING 留痕并返回 False，调用方按文件不存在走既有
    fail-open 返回 []。
    """
    raw_spec_name = str(spec_name)
    safe_spec_name = safe_component(raw_spec_name)
    if safe_spec_name != raw_spec_name:
        pipeline._context.logger.warning(
            "pm_engine",
            f"tasks.md relint 跳过（spec_name 非法形态已净化）："
            f"{raw_spec_name!r} -> {safe_spec_name!r}",
        )
        return False
    return True


def _relint_tasks_text(pipeline, spec_name: str, text: str) -> list:
    """tasks.md 文本复检（branch/worktree 两落点共用的车道判定 + lint）。

    执行车道按 .spec.yaml mode 判定（full/fast-track；缺失保守按 full），
    与晋升 lint 同源同口径（add-task-artifact-ownership-gate D3）。
    """
    from core.deliverables import lint_tasks_text
    from core.spec_mode import read_spec_mode

    lane = read_spec_mode(pipeline._context.project_root, spec_name)
    return lint_tasks_text(text, lane)


def _tasks_md_relint_from_branch(pipeline, spec_name: str, branch) -> list:
    """full 车道 tasks.md 收口复检：读实现分支 HEAD 版本并判定违规。

    基准 = 分支上的 tasks.md（merge 前主树版本 = 立项旧版本，读分支才反映
    中途编辑）。``git show`` 非零退出（路径不存在）→ fail-open 返回 ``[]``，
    与 lint「文件不存在不拦」语义一致（task-track relint fail-open）。
    """
    if not branch:
        return []
    # 引用名形态校验（code-review item d0c32d7685ef）：branch 取自人工可编辑
    # STATE.md，以 "-" 开头的值拼进 rev 形态（"<branch>:spec/changes/..."）
    # 会被 git 按选项解析并报错，落入既有 fail-open 返回 []（relint 静默跳过）。
    # 比照本文件 _branch_merged_into_tree（item 870d1209f969）既有守卫口径，
    # 拼接前直接拒绝该形态并 WARNING 留痕，保持同文件双落点口径同步。
    if str(branch).startswith("-"):
        pipeline._context.logger.warning(
            "pm_engine",
            f"tasks.md relint 跳过（branch 非法形态，前导 '-'）：{branch!r}",
        )
        return []
    # spec_name 形态净化见 _relint_spec_name_ok（branch/worktree 两落点共用）。
    if not _relint_spec_name_ok(pipeline, spec_name):
        return []
    try:
        proc = subprocess.run(
            [
                "git",
                "-C",
                str(pipeline._context.project_root),
                "show",
                f"{branch}:spec/changes/{spec_name}/tasks.md",
            ],
            capture_output=True,
            text=True,
            # 显式 UTF-8（与 worktree_manager/queries.py file_exists_on_branch
            # 既有修复同口径）：text=True 缺省按 locale 解码，非 UTF-8 locale
            # 下 tasks.md 的非 ASCII 输出抛 UnicodeDecodeError（ValueError
            # 子类），不被下方 (TimeoutExpired, OSError) 守卫捕获，沿调用链
            # 抛穿破坏本函数 fail-open 返回 [] 契约。
            encoding="utf-8",
            errors="replace",
            timeout=GIT_SUBPROCESS_TIMEOUT_SECONDS,
        )
    except (subprocess.TimeoutExpired, OSError) as e:
        pipeline._context.logger.warning(
            "pm_engine",
            f"tasks.md relint git show 失败（fail-open）'{spec_name}': {e}",
        )
        return []
    if proc.returncode != 0:
        # 路径不存在 → fail-open（fast-track 前置 spec 允许后补）
        return []
    # lint 调用兜底（code-review item d113ed51d449，与 _tasks_md_relint_from_worktree
    # 的 c40509e733eb 口径对称）：_relint_tasks_text 内含函数内 import
    # （core.deliverables / core.spec_mode）与实现层缺陷抛面，裸 return 会沿
    # 调用链外溢破坏本函数 fail-open 返回 [] 契约。与 git show 读取失败分开
    # 留痕，保持两类失败可区分。
    try:
        return _relint_tasks_text(pipeline, spec_name, proc.stdout)
    except Exception as e:
        pipeline._context.logger.warning(
            "pm_engine",
            f"tasks.md relint 复检失败（fail-open）'{spec_name}': {e}",
        )
        return []


def _tasks_md_relint_from_worktree(pipeline, spec_name: str, worktree_path) -> list:
    """fast-track 车道 tasks.md 收口复检：读 worktree 内版本并判定违规。

    path 不存在 → fail-open 返回 ``[]``（同晋升 lint「文件不存在不拦」语义）。
    任何异常 → WARNING + fail-open，不阻塞成功收口。
    """
    if worktree_path is None:
        return []
    # spec_name 形态净化见 _relint_spec_name_ok（branch/worktree 两落点共用）。
    if not _relint_spec_name_ok(pipeline, spec_name):
        return []
    try:
        tasks_file = Path(worktree_path) / "spec" / "changes" / spec_name / "tasks.md"
        if not tasks_file.exists():
            return []
        # 显式 errors=replace（code-review item b97993682b49，与本文件
        # rev-list/git show/run 流读取三处既有口径一致）：严格解码在非 UTF-8
        # tasks.md 上抛 UnicodeDecodeError，会被下方宽 except 兜成「无违规 []」
        # 放行，与 branch 侧同一内容真实 lint 出违规项的判定分叉。
        text = tasks_file.read_text(encoding="utf-8", errors="replace")
    except Exception as e:
        pipeline._context.logger.warning(
            "pm_engine",
            f"tasks.md relint 读取失败（fail-open）'{spec_name}': {e}",
        )
        return []
    # lint 调用兜底（code-review item c40509e733eb）：docstring 的「任何异常
    # → WARNING + fail-open」契约要求覆盖到复检全程——_relint_tasks_text 内
    # 含函数内 import（core.deliverables / core.spec_mode）与实现层缺陷抛面，
    # 裸 return 会沿调用链外溢破坏契约。与读取失败分开留痕，保持两类失败
    # 可区分。
    try:
        return _relint_tasks_text(pipeline, spec_name, text)
    except Exception as e:
        pipeline._context.logger.warning(
            "pm_engine",
            f"tasks.md relint 复检失败（fail-open）'{spec_name}': {e}",
        )
        return []


def _disputed_deliverables(pipeline, impl_result, missing) -> list:
    """实现 run 对缺件提出的 deliverable-dispute 异议与缺件清单求交。

    交互契约的 findings 通道（add-interaction-contract 泛化）：实现 run 认为
    某缺件路径实为运行时写入目标/既有引用而非本仓库交付物时，在
    ``.fenix-run-result.json`` findings 登记 ``deliverable-dispute`` 条目。
    守卫拒绝前先对账：命中异议的缺件**不得**自动重派（负反馈死循环会烧钱），
    由调用方转人工/裁决。

    element 与缺件路径按字面匹配（``normalize_check_path`` 已退役为
    恒等映射）。返回值为 dispute 命中路径列表（``list[str]``），供调用方
    按路径拼接 error 话术，不因 kind 区分。

    Args:
        impl_result: 实现 run 结果 dict（含 findings）。
        missing: 守卫返回的差异条目列表（``list[dict]``，每项含
            ``path``/``kind``/``violation``）。

    Returns:
        命中异议的缺件路径子集（保序）。
    """
    if not impl_result or not missing:
        return []
    if not isinstance(impl_result, dict):
        # 顶层载荷形状防御（code-review item 0a450f05ea00，与本函数内
        # findings/missing 元素级 isinstance 防御同口径）：调用方契约漂移
        # 传入非 dict truthy 载荷（如 list）时 .get("findings") 抛
        # AttributeError 会从守卫冲出、不走保守放行路径。按「无异议」返回
        # 空列表并 WARNING 留痕（保守方向：异议缺失只会让缺件走既有裁决
        # 通道，不会误放行）。
        pipeline._context.logger.warning(
            "pm_engine",
            f"_disputed_deliverables: impl_result 非 dict"
            f"（{type(impl_result).__name__}），按无异议保守返回",
        )
        return []

    findings = impl_result.get("findings") or []
    if not isinstance(findings, list):
        # findings 容器形状防御（code-review item 8af6751332fe，对齐
        # spec_review.py consume_review_result 与 fastlane.disputed_findings
        # 对同源字段的两处先例）：findings 由 LLM 产出（.fenix-run-result.json
        # 不可信输入），非 list 的 truthy 标量（如数字/布尔）会让下方 for
        # 迭代抛 TypeError 从守卫冲出，绕过本函数其余路径刻意维持的「任何
        # 异常按无异议保守返回」口径。WARNING 留痕后按无异议返回空列表
        # （保守方向：异议缺失只会让缺件走既有裁决通道，不会误放行）。
        pipeline._context.logger.warning(
            "pm_engine",
            f"_disputed_deliverables: findings 非 list"
            f"（{type(findings).__name__}），按无异议保守返回",
        )
        return []
    disputed: list = []
    for f in findings:
        if not isinstance(f, dict) or f.get("type") != "deliverable-dispute":
            continue
        el = str(f.get("element") or "").strip()
        if not el:
            continue
        for m in missing:
            # missing 现在是 list[dict]，按路径匹配（D5：dispute 按路径匹配，
            # 不因 kind 失效）
            m_path = m.get("path") if isinstance(m, dict) else str(m)
            if m_path == el and m_path not in disputed:
                disputed.append(m_path)
    return disputed


def _extract_replan_error_items(env_error: str) -> list[str]:
    """抽取场景验收错误文本中的逐条错误清单（消费硬门比对基准，D5）。

    场景文件验收错误文本（load_scenarios ValueError）形如：
        "场景文件包含 N 个错误:\n  - 场景'a'步骤0: ...\n  - ..."
    逐条抽取 "- " 前缀行作为错误项；无该形态（单条错误/其它来源）时
    退化为整段文本单条目，与既有「一字不差」比对语义同源。

    Returns:
        错误条目列表；env_error 为空返回空表。
    """
    if not env_error:
        return []
    items: list[str] = []
    for line in (env_error or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("- "):
            items.append(stripped[2:].strip())
    if items:
        return items
    # 回退单条目前先 strip 判空（code-review item fe5a88f6995a）：纯空白
    # 错误文本 truthy 通过上方空串门，直接回退会产出空字符串条目参与下游
    # 「未消费」超集比对——strip 后为空按空清单返回（下游空清单不作判定）。
    fallback = env_error.strip()
    return [fallback] if fallback else []


def _replan_errors_unconsumed(prev_items: list, cur_items: list) -> bool:
    """消费硬门判定：本轮错误清单是否为上轮相同或超集（D5）。

    上轮错误逐条在本轮全部复现（相同或超集）→ True（planner 未消费反馈）；
    错误实质性消除（数量减少或主体变化）→ False。空清单不作判定（False）。
    """
    if not prev_items:
        return False
    return set(prev_items) <= set(cur_items)
