"""family.py — FamilyGovernor：fix 家族治理（谱系解析/家族门/waiver/sibling 修复互斥/族谱爆炸信号/bug-found 打回与人工升级）（refactor-core-packages 阶段 4）。

无状态组件：SPEC 状态全部经门面回引 self._pm.state_machine 落在
STATE.md（design D3 规则 3），本组件不持有实例状态。

"""

from typing import Any, Optional
import json
import os
import re
import sys
import tempfile

# ── 原地打回升级阈值（inplace-bug-repair D2）────────────────────
# _verify_fail_rounds 达到此值时冻结为 blocked，停止自动修复，等待人工裁决。
# 模块常量，不进 config（避免触发「配置项必须带 Dashboard 界面」约束）。
MAX_VERIFY_FAIL_ROUNDS = 3

# 早期介入路由发射阈值（add-arbiter-blacklist-disposition 6.1）：连续达到
# 此轮数即直发 verify_repeat_failure 给 Arbiter 早期调查（与上方冻结闸门
# 错位一轮——第 2 轮早期介入、第 3 轮冻结兜底）。单源在
# verification/escalation.py（本处 re-export 供路由判定消费，防两侧字面量
# 漂移）。
from core.pm_engine.verification.escalation import (  # noqa: E402
    VERIFY_REPEAT_FAILURE_MIN_ROUNDS,
)

# 升级冻结顺延计数 STATE 字段（evo-add-freeze-inflight-repair-mutex）：
# 单源在 state_machine（与 FROZEN_FIELD 同源，fastlane VERIFIED_RESET_FIELDS
# 清零集同引本常量，防三处字面量漂移）。state_machine 不反向依赖 pm_engine，
# 模块级向下单向引用无环（同 fastlane 导入块注释口径）。
from core.state_machine import (  # noqa: E402
    ESCALATION_FREEZE_DEFERRED_ROUNDS_FIELD,
    FROZEN_FIELD,
)

# 升级冻结在飞修复顺延上限（evo-add-freeze-inflight-repair-mutex 1.2）：
# 连续顺延达到该扫描周期数后照常落地冻结（error 注明「在飞修复等待超限」），
# 防在飞 run 异常长挂导致升级闸门永不落地。模块常量，不进 config（同
# MAX_VERIFY_FAIL_ROUNDS 的「配置项必须带 Dashboard 界面」约束规避）。
ESCALATION_FREEZE_DEFER_MAX_ROUNDS = 2

# fastlane code-fix run 流文件 stem 归属解析（evo-add-freeze-inflight-repair-
# mutex code-fix 车道流新鲜度探针专用）。run_id 形态单源 verification/
# fastlane.py（dispatch_minor_defect_fastlane / dispatch_pre_freeze_fastlane
# 两派发点）：code-fix-fastlane-<spec>-<6hex>-<unix秒> 与
# code-fix-prefreeze-<spec>-<6hex>-<unix秒>（attempt/瞬态重试后缀 -a<n>/-r<n>
# 由 strip_run_id_suffixes 先行剥除）。run_spec_part 对 code-fix- 前缀剥出的
# 中段含 fastlane/prefreeze 车道 token 与 6hex 随机段、全等归属不可用——
# 本正则锚定车道 token 后剥尾部随机+时间戳段取真实 spec 段。已知限制与
# run_spec_part 的时间戳剥离同级：spec 名恰以 -<6hex> 结尾时误剥（spec 名
# 合词表 [A-Za-z0-9._-] 内该形态极罕见）。
_CODEFIX_RUN_STEM_RE = re.compile(
    r"^code-fix-(?:fastlane|prefreeze)-(?P<spec>.+)-[0-9a-f]{6}-\d{9,}$"
)


def _escalate_freeze_prewrite_fresh(fresh_entry) -> bool:
    """升级冻结写锁内纯读守卫（freeze_for_human precheck_locked 回调，
    evo-add-freeze-inflight-repair-mutex）：_prewrite_guard 三查的漂移两查
    在写临界区内复查。

    升级闸门冻结分支在 _prewrite_guard 与冻结写之间插入了在飞修复探测
    I/O（pgrep 兜底扫描最坏 30s 预算），「复查 → 冻结写」间隔被重新拉开
    ——探测窗口内并发冻结/外部推进仍可能被盲写拉回 blocked+frozen
    （code-review item 8755e13792fc 同型窗口），以既有 precheck_locked
    机制原子化闭合（recover_interrupted 超限冻结同款先例）。

    回调契约（state_machine.freeze_for_human）：MUST 只做纯读判定、锁内不落
    日志不取锁不做文件 I/O——故为 _prewrite_guard 漂移两查的语义复制而非
    调用复用（后者持锁内 read_one 文件 I/O 与落日志违反持锁窗口约定）；
    三查单源纪律不受影响（判定词表仍引 _PREWRITE_RECALLABLE_STATUSES 与
    FROZEN_FIELD 单源常量，漂移面收敛在常量引用上）。

    返回 False = 放弃本冻结写（不落盘、不发告警，freeze_for_human 返回
    False 并 WARNING 留痕）。
    """
    if not isinstance(fresh_entry, dict):
        return False
    if fresh_entry.get(FROZEN_FIELD):
        return False
    return fresh_entry.get("status") in _PREWRITE_RECALLABLE_STATUSES


# fix SPEC 的「终态」状态集：_resolve_fix_spec_name 的递归派生判定与
# _same_root_siblings 的家族宽度/兄弟互斥筛选共用（code-review item
# 757e05f354fd：两处各写字面量后口径漂移——verified 的同根兄弟既被宽度门
# 计为活跃成员（已收敛家族仍可能被 family_explosion 误拦）、又被继续加前缀
# 派生新子代，对同一状态给出相反的在飞判断），抽公共常量防再分叉。
_FIX_SPEC_TERMINAL = ("done", "verified", "pushed")

# fix SPEC 的「在途或终态」状态集：模板写入守卫与幂等重置守卫共用（防两处
# 逐字重复后新增状态漏改导致行为分叉）。与上述状态集的包含关系：本集合 ⊇
# _FIX_SPEC_TERMINAL ∪ 进行中集（testing/implementing），另含
# implemented/blocked——同样不重写模板、不重置。
_FIX_SPEC_IN_FLIGHT_OR_TERMINAL = (
    "implementing",
    "testing",
    "implemented",
    "verified",
    "done",
    "pushed",
    "blocked",
)

# bug-found 写前复查的「可打回」状态词表：守卫一抑制写、inplace 打回首查/
# 二次复查与升级闸门冻结复查四处三查共用（code-review item 00a00a7b1b3d：
# 四处各写字面量后，新增可打回状态或调整判据须多处扫齐——由 _prewrite_guard
# 单点消费本常量，词表与三查判据单源防再分叉）。
_PREWRITE_RECALLABLE_STATUSES = ("bug-found", "implemented", "implementing")

# _sibling_has_live_agent pgrep 兜底的整轮扫描预算（秒）（code-review item
# cd2a154a088a）：worktree 残留目录积压时逐目录 pgrep 的最坏耗时随目录数
# 线性放大（N×10s），而该探测在 _sibling_repair_active 的派发判定主链上——
# monotonic deadline 形态与 fs_utils/serving_registry 同款。
_SIBLING_PGREP_SWEEP_BUDGET_S = 30.0


# ── 处置链让位判定（add-arbiter-lane 5.1 → add-escalation-chain-
# admin-arbiter 1.3 反转；consolidate-alerts-to-ops-page 1.1 自
# adjudication_narrative.narrative_yielded_to_arbiter 语义逐字迁入——判定
# 与叙事无关，仅历史落在叙事模块，模块退役后链头派发判定在此存续）──────


def _ctx_get(ctx: Any, name: str, default: Any = None) -> Any:
    """宿主侧上下文取值：映射键与属性两种形态统一（pm 门面 / 显式 dict）。"""
    if isinstance(ctx, dict):
        return ctx.get(name, default)
    return getattr(ctx, name, default)


def yielded_to_arbiter(signal_type: str, ctx: Any = None) -> bool:
    """升级告警是否让位自动化处置（链头派发判定，链反转后口径）。

    原语义（白名单命中让位）已反转为**链头派发判定**：处置链可用
    （arbiter.enabled ∧ 链装配完备——runner/state_machine 注入齐备）且信号
    非黑名单 → True。升级边信号默认走自动化处置链，人工路径只在降级态
    （链失能/黑名单命中/链队列满回落）接手——判定为 False 时调用方零后台
    派发（consolidate-alerts-to-ops-page 1.2 起调查叙事不再生成，告警仅以
    机械文案落盘），对降级态告警即「无自动化、无后台增强」。

    让位 = 三条件同时成立：
    1. 链级可用（:meth:`EscalationChain.chain_active`——总开关与装配判定
       单源；关闭时判定 False）；
    2. signal 不在黑名单（``chain.blacklist`` kill switch——名单内信号留
       给人类，不走自动化）；
    3. project_root 可解析（病态上下文按不让位降级）。

    本函数只做判定零副作用；调用方（pm_engine._send_human_escalation_alert）
    据此决定是否 ArbiterLane.submit_for_alert（队列满回落时的兜底直派，
    报告经 narrative 槽位原位写入）。判定异常按不让位降级（fail-open）。
    """
    try:
        from core.pm_engine.escalation_chain import get_chain

        project_root = _ctx_get(ctx, "project_root")
        if project_root is None:
            return False
        chain = get_chain(project_root, _ctx_get(ctx, "logger"))
        if chain is None:
            return False
        if chain.blacklisted(signal_type):
            return False
        return bool(chain.chain_active())
    except Exception:
        # 判定异常按不让位降级（fail-open；不让位 = 零后台派发）
        return False


class FamilyGovernor:
    """fix 家族治理组件（门面 PMEngine 的组合组件）。"""

    def __init__(self, pm):
        self._pm = pm  # 门面回引（design D3 规则 3：组件 → 门面 单向）

    def _resolve_fix_spec_name(self, spec_name: str):
        """确定本轮 bug 应使用的 fix SPEC 名称。

        规则：
        - fix-{spec} 不存在，或处于可重置状态（drafted/ready/implemented/bug-found）
          → 返回该名称（复用）
        - fix-{spec} 已终态完成（done/verified/pushed）
          → 递归加 fix- 前缀（fix-fix-{spec}、fix-fix-fix-{spec}...），生成新一轮修复
        - fix-{spec} 处于进行中（testing/implementing）
          → 返回 None（重复派发竞态，跳过）
        - 其余任意状态（含 blocked 等）同样复用名称，由调用方幂等守卫决定是否重置
        """
        candidate = f"fix-{spec_name}"
        while True:
            existing = self._pm.state_machine.read_one(candidate)
            if existing is None:
                return candidate
            # STATE 坏条目防御（code-review item 48e4948b4a9c，与
            # _same_root_siblings / _has_non_terminal_child_fix 的
            # 18a70e5931b4 同款范式同步）：read_one 返回非 dict 脏值时无法判
            # 状态，按不可复用处理——WARNING 留痕后返回 None 跳过本轮派生，
            # 不让 .get 抛 AttributeError 中断 bug-found 主链，也不在状态未知
            # 时盲目复用派生（缺口留待条目修复后的周期重评）。
            if not isinstance(existing, dict):
                self._pm.logger.warning(
                    "pm_engine",
                    f"fix SPEC '{candidate}' 的 STATE 条目非 dict（脏值），"
                    "无法判状态——跳过本轮派生，待条目修复后周期重评",
                )
                return None
            status = existing.get("status", "")
            if status in ("testing", "implementing"):
                # 已有进行中的 fix SPEC，视为重复派发，跳过
                return None
            if status in _FIX_SPEC_TERMINAL:
                # 上一轮修复已终态完成，本轮是新 bug，递归加前缀
                candidate = f"fix-{candidate}"
                continue
            # 可重置状态（drafted/ready/implemented/bug-found），复用
            return candidate

    def _repair_claim_fingerprint_section(self, parent_spec_name: str) -> str:
        """derive 模式 fix SPEC proposal 的派单指纹段（随单附指纹，1.1）。

        读父 SPEC STATE 派单指纹 envelope，输出「指纹基线 + 申报探针义务」段；
        无基线（首轮修复/legacy 链）返回空串＝零注入（探针义务仅在附有
        派单指纹时生效，implementer.md 生效条件同款）；读取异常 fail-open
        返回空串（不阻断 fix SPEC 派生）。
        """
        try:
            from core.pm_engine.verification.repair_claim_gate import (
                envelope_fps,
                fingerprint_brief,
                load_dispatch_fingerprint,
            )

            _fps = envelope_fps(
                load_dispatch_fingerprint(
                    self._pm.state_machine, parent_spec_name
                )
            )
            if not _fps:
                return ""
            fp_brief = fingerprint_brief(_fps)
        except Exception as e:  # noqa: BLE001 — 指纹读取失败不阻断派生
            self._pm.logger.warning(
                "pm_engine",
                f"fix SPEC 派单指纹段读取失败 '{parent_spec_name}'"
                f"（以无基线呈现，不阻断）: {type(e).__name__}: {e}",
            )
            return ""
        return (
            f"## 派单失败指纹与申报探针义务（judge-repair-claim-gate）\n\n"
            f"- 派单失败指纹（受理比对基线）：{fp_brief}\n"
            f"- 收尾申报前 MUST 对被修场景做最小真机探针（针对修复后产物——"
            f"重建/重载后实例或构建，不得对未加载修复的旧实例取证），并按 "
            f"`.fenix-run-result.json` `verification.repair_probe` 字段"
            f"（scenario_id/fingerprint/matches_dispatch）附探针签名与上述"
            f"指纹的一致性标注；探针复现派单指纹不得申报成功（受理指纹门将"
            f"按「失败指纹未变化/缺探针标注」拒收）\n\n"
        )

    def _ensure_fix_spec_files(self, fix_spec_name: str, parent_spec_name: str):
        """为自动生成的 fix SPEC 写入 proposal.md 与 tasks.md。

        fix SPEC 由验证引擎发现 bug 后自动创建，仅写入 STATE.md 是不够的——
        implementer Agent 依赖磁盘上的 proposal.md/tasks.md 才能执行，
        缺失会导致 SPEC 卡在 implementing 状态。此处生成最小可执行的 SPEC 文档。

        返回 bool（code-review item e99a4d0606a0）：True=模板已就绪；
        False=目录创建或模板写盘失败——调用方据此跳过 add_spec/_enqueue
        （不带病派发：缺模板的 spec 派给 implementer 必被 format 打回，
        白烧一轮 run），失败留痕 STATE 待下轮重评。
        """
        spec_dir = self._pm.project_root / "spec" / "changes" / fix_spec_name
        # 目录创建纳入「写盘失败不抛穿」（与下方模板写入同口径）：磁盘满/
        # 权限/非法路径的 OSError 不得穿透 _do_legacy_fix_spec_bug_found。
        try:
            spec_dir.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            self._pm.logger.warning(
                "pm_engine",
                f"fix SPEC 目录创建失败 '{fix_spec_name}'（本轮跳过派发待下轮重评）: {e}",
            )
            return False

        # 派单指纹段（随单附指纹，1.1）：仅在有基线时注入（含段标题），
        # 无基线零注入（legacy 链模板零变化）
        _fp_section = self._repair_claim_fingerprint_section(parent_spec_name)
        # Docs Impact 静态声明块（docs-impact-declaration D8）：程序化生成
        # 通道不经 schemas/ 模板，截止常量落值后若无处置，每个 fix-{parent}
        # SPEC 都会被晋升 docs-impact 门拦下陷入晋升重试循环——生成端补块
        # 一次到位，不做名称前缀豁免（泛前缀扩大绕门面）。no_impact 静态
        # 理由单源 core.deliverables.DOCS_IMPACT_NO_IMPACT_REASON（code_
        # review 通道同文案，延迟导入防循环导入）。
        from core.deliverables import DOCS_IMPACT_NO_IMPACT_REASON

        proposal = (
            f"# Proposal: 修复 {parent_spec_name} 验证发现的缺陷\n\n"
            f"## Why\n\n"
            f"`{parent_spec_name}` 的验证报告发现产品缺陷，导致验证未通过。"
            f"详见 `spec/changes/{parent_spec_name}/verification-report.md` 的「真实产品 Bug」部分。\n\n"
            f"## What Changes\n\n"
            f"第一步必须复核失败场景的有效性（fix-fake-failure-first）："
            f"验证场景自身可能存在断言缺陷（如英文状态字面量 vs 产品中文渲染、"
            f"不存在的选择器、错误的前置数据），伪失败修复应改场景文件而非产品代码。"
            f"复核确认为真实产品 Bug 后，先阅读父 SPEC 的 `verification-report.md`，"
            f"定位每个真实产品 Bug 的根因并修复。\n\n"
            f"{_fp_section}"
            f"## Impact\n\n"
            f"- **代码**：按复核结论修复场景缺陷或真实产品缺陷\n"
            f"- **行为**：修复后，父 SPEC 验证报告中失败的场景应转为通过\n\n"
            f"## Docs Impact\n\n"
            f"```yaml\n"
            f"impacted_docs: []\n"
            f"knowledge_pages: []\n"
            f"no_impact: {DOCS_IMPACT_NO_IMPACT_REASON}\n"
            f"```\n"
        )
        # 收尾任务按仓库形态适配：`npm run build` 与 `scripts/package.sh` 是
        # 早期浏览器扩展项目的收尾流程，对无 package.json 的项目（如纯 Python）
        # 不可执行——仅前端形态写具体命令，其余项目改为中性表述（单测步保留）。
        if (self._pm.project_root / "package.json").is_file():
            closing_tasks = (
                f"## 3. 验证与打包\n\n"
                f"- [ ] 3.1 运行 `npm run build`（tsc + vite build）确认编译与构建通过\n"
                f"- [ ] 3.2 按项目既有测试入口运行单元测试，确认无回归\n"
                f"- [ ] 3.3 执行 `bash scripts/package.sh` 生成最新扩展包\n"
            )
        else:
            closing_tasks = (
                f"## 3. 验证与构建\n\n"
                f"- [ ] 3.1 按项目既有构建/打包流程执行收尾（如有）；无则跳过\n"
                f"- [ ] 3.2 按项目既有测试入口运行单元测试，确认无回归\n"
            )
        tasks = (
            f"# Tasks: 修复 {parent_spec_name} 验证发现的缺陷\n\n"
            f"## 1. 复核失败场景有效性（先于一切修复）\n\n"
            f"- [ ] 1.1 逐条核对 `spec/changes/{parent_spec_name}/verification-report.md` "
            f"中失败场景的期望断言（状态字面量/选择器/前置数据）与产品实际行为/DOM 是否相符；"
            f"断言与产品不符属场景缺陷——修场景文件，不改产品代码；"
            f"确属产品行为不符才进入第 2 步\n\n"
            f"## 2. 修复真实产品缺陷（仅当复核确认为真 Bug）\n\n"
            f"- [ ] 2.1 按 `verification-report.md` 的「真实产品 Bug」定位根因并修复；"
            f"场景缺陷则直接修正场景文件\n\n"
            f"{closing_tasks}"
        )

        # 原子写（tempfile + fsync + os.replace，对齐 _inject_verify_fix_task
        # 同款手法——tasks.md 是任务完成度门禁（_task_completion_blocker 经
        # parse_tasks_md 读取）的关键输入，proposal.md 承载修复动机与边界，
        # 中途崩溃/磁盘满不得留截断文件；临时文件建在 spec_dir 同目录保证
        # os.replace 原子性）
        # 写盘失败不抛穿（code-fix 313e34f89f8c，与 _inject_verify_fix_task 同
        # 口径）：磁盘满/权限等 OSError 若裸抛会穿透 _do_legacy_fix_spec_bug_found
        # 中断本轮状态重置与 _enqueue 主链——WARNING 留痕后返回 False，调用方
        # 据此跳过本轮派发（code-review item e99a4d0606a0），不抛穿语义不变。
        try:
            for filename, content in (("proposal.md", proposal), ("tasks.md", tasks)):
                fd, tmp_name = tempfile.mkstemp(
                    prefix=f".{fix_spec_name}.{filename}.",
                    suffix=".tmp",
                    dir=str(spec_dir),
                )
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as f:
                        f.write(content)
                        f.flush()
                        os.fsync(f.fileno())
                    os.replace(tmp_name, str(spec_dir / filename))
                finally:
                    if os.path.exists(tmp_name):
                        try:
                            os.unlink(tmp_name)
                        except OSError:
                            pass
        except OSError as e:
            self._pm.logger.warning(
                "pm_engine",
                f"fix SPEC 模板文件写入失败 '{fix_spec_name}'（本轮跳过派发待下轮重评）: {e}",
            )
            return False
        self._pm.logger.info("pm_engine", f"Ensured fix SPEC files: {fix_spec_name}")
        return True

    @staticmethod
    def _fix_prefix_depth(name: str) -> int:
        """深度：规范名中连续 `fix-` 前缀层数（name 为子 SPEC 名）。

        fix-x → 1；fix-fix-fix-x → 3。非 fix 名 → 0。
        """
        depth = 0
        s = name
        while s.startswith("fix-"):
            depth += 1
            s = s[len("fix-") :]
        return depth

    @staticmethod
    def _fix_strip_all(name: str) -> str:
        """剥除全部连续 `fix-` 前缀，得到家族根名（fix-fix-x → x）。"""
        return (
            name[4 * FamilyGovernor._fix_prefix_depth(name) :] if name.startswith("fix-") else name
        )

    def _family_width(self, child_name: str) -> int:
        """宽度：同根（剥除全部 fix- 前缀后同名）且未完成（非 _FIX_SPEC_TERMINAL 终态）的 fix 子代数量。

        口径依据 STATE 全量 read_all（design D4：不受 ready 清空字段保留策略影响，
        对历史存在的四层命名按现值评估，不追溯惩罚已 done/pushed 祖先）。
        筛选口径复用 _same_root_siblings（code-review item 7a545a2237b1）：
        「同根 + 非终态 + 坏条目防御」只保留一份实现，防宽度门与
        兄弟互斥判定两处口径漂移分叉。
        """
        return len(self._same_root_siblings(child_name))

    @staticmethod
    def _waiver_flag_set(value) -> bool:
        """豁免位字段值的真值判定（豁免位消费原语的锁内判真口径）。"""
        raw = str(value or "").strip().lower()
        return raw in ("true", "1", "yes")

    def _consume_family_waiver(self, spec_name: str) -> bool:
        """消费豁免位：若存在则复位为 False，返回原值。

        「读值 → 判真 → 复位 → 带出原值」收进 state_machine 同一把
        ``.STATE.md.lock`` 临界区（code-review item f7a110bfe0b1）：原先
        「read_one 锁外读值 + update_spec 锁外复位」分持两次锁，
        同父 SPEC 的两个并发 bug-found 处置可都读到 True 并各自放行一个
        子 SPEC（豁免位双花）。改经 ``_mutate_locked`` 锁内回调完成单点
        CAS（bump_counters 同型）：判真与复位基于锁内最新条目，后到方
        读到的是先到方复位后的值、不再二次放行；复位写复用
        ``_apply_updates_entry``（updated 刷新等写语义单点维护，对齐
        admin_actions 的锁内展开范式），落盘后锁外照常留痕
        （``_log_update_applied`` 的「写入必留痕」约定）。
        """
        sm = self._pm.state_machine
        applied: dict = {}

        def _mutate(specs):
            entry = specs.get(spec_name)
            # 非法条目按未持有处置，不写不改不落盘。
            if not isinstance(entry, dict):
                return False, False
            if not self._waiver_flag_set(entry.get("_family_waiver")):
                return False, False
            found = sm._apply_updates_entry(
                specs, spec_name, {"_family_waiver": False}, applied
            )
            return found, found

        consumed = sm._mutate_locked(_mutate)
        if consumed:
            sm._log_update_applied(spec_name, applied)
        return consumed

    def _restore_family_waiver(self, spec_name: str) -> bool:
        """回补豁免位（``_consume_family_waiver`` 的镜像 CAS），返回是否写入。

        「读值 → 判假 → 置真」与消费侧同收 state_machine ``.STATE.md.lock``
        临界区（code-review item ec0c0f2bf16f）：门拦截放行后若模板落盘失败
        提前 return，已消费的豁免位未兑现即被白烧，下轮同 spec 进门仍需人工
        再放行——此处按消费同款 ``_mutate_locked`` 锁内 CAS 复原，保证
        「豁免消耗」与「豁免兑现（fix spec 文件真正落地）」对齐。

        仅当前为假时置真（消费侧 ``_waiver_flag_set`` 判真的镜像）：豁免位已
        被人工重新授予（真值）时不覆盖不重复放行；条目非 dict 脏值或已消失
        （``_apply_updates_entry`` 返回 False）时不动不落盘。窗口内若被并发
        消费方消费并兑现（假值且其创建已成功），本处回补会多出一枚额度——
        该窗口仅覆盖单次模板写盘 I/O，与「放行轮失败不白烧豁免」的修复目标
        权衡后属可接受残差。写复用 ``_apply_updates_entry``（updated 刷新等
        写语义单点维护），落盘后锁外 ``_log_update_applied`` 留痕（「写入必
        留痕」约定，与消费侧一致）。
        """
        sm = self._pm.state_machine
        applied: dict = {}

        def _mutate(specs):
            entry = specs.get(spec_name)
            # 非法条目按不持有处置，不写不改不落盘。
            if not isinstance(entry, dict):
                return False, False
            if self._waiver_flag_set(entry.get("_family_waiver")):
                return False, False
            found = sm._apply_updates_entry(
                specs, spec_name, {"_family_waiver": True}, applied
            )
            return found, found

        restored = sm._mutate_locked(_mutate)
        if restored:
            sm._log_update_applied(spec_name, applied)
        return restored

    def _restore_waiver_if_consumed(
        self, spec_name: str, waiver_consumed: bool, reason_label: str
    ) -> None:
        """门拦截放行轮零派生提前出口的豁免回补单点（code-review item
        0b2936a56ebe：收编 _do_legacy_fix_spec_bug_found 各提前 return
        出口逐字重复的回补块）。

        ``waiver_consumed`` 为假（本轮未被门拦截、未消费豁免位）时直接
        返回，不写不落盘；为真时按 ``_restore_family_waiver`` 同款锁内
        CAS 回补并 WARNING 留痕：回补生效为「豁免回补：<spec> <reason>
        ——已消费豁免位已复原，下轮重评免再放行」；未生效（豁免位已被
        并发改写——已重新持有或条目不可写）为「豁免回补未生效…不复原」。
        各出口仅 reason_label 语境标签不同，判空、CAS 调用与两分支文案
        骨架单点维护，「豁免消耗」与「豁免兑现」对齐不变式不再随出口
        数量漂移。
        """
        if not waiver_consumed:
            return
        if self._restore_family_waiver(spec_name):
            self._pm.logger.warning(
                "pm_engine",
                f"family_explosion 豁免回补：'{spec_name}' {reason_label}"
                "——已消费豁免位已复原，下轮重评免再放行",
            )
        else:
            self._pm.logger.warning(
                "pm_engine",
                f"family_explosion 豁免回补未生效：'{spec_name}' "
                "豁免位已被并发改写（已重新持有或条目不可写），不复原",
            )

    def _prewrite_guard(
        self,
        spec_name: str,
        giveup_label: str,
        compete_label: str,
        action: str,
        allowed_statuses: tuple = _PREWRITE_RECALLABLE_STATUSES,
        round_label: str = "写盘前复查",
    ) -> tuple:
        """写前复查三查单点（code-review item 00a00a7b1b3d：收编守卫一抑制
        写、inplace 打回首查、升级闸门冻结复查与打回二次复查四处逐字重复的
        「read_one 判非 dict → 判冻结（_frozen_state 双判据单源）→ 判
        status ∈ 可打回词表否则让位」复查骨架，与 _restore_waiver_if_consumed
        同款收编纪律）。

        返回 (ok, latest)：ok=False 时三查已失败，本助手已按各点 label/action
        落 WARNING（非 dict/冻结）或 INFO（状态漂移）留痕，调用方直接 return
        让位；ok=True 时 latest 为复查刚取回的快照，调用方可继续消费（如打回
        run 锚点剥除判定读二次复查快照）。

        allowed_statuses 缺省即可打回词表单源 _PREWRITE_RECALLABLE_STATUSES。
        legacy fix 重置复查（drafted/ready/bug-found 词表 + 每个出口的豁免
        回补副作用）与新建分支父 SPEC 冻结复查（双 SPEC 形态）差异过大，不
        收编本助手，保留各自成段。
        """
        latest = self._pm.state_machine.read_one(spec_name) or {}
        # STATE 坏条目防御（code-review item 5ec56d4389d8，_resolve_fix_spec_name
        # 131-137 行同款范式）：read_one 返回非 dict 脏值时无法判冻结/状态
        # ——WARNING 留痕后放弃本轮写，不让 .get 抛 AttributeError 中断
        # bug-found 主链，待条目修复后周期重评。
        if not isinstance(latest, dict):
            self._pm.logger.warning(
                "pm_engine",
                f"{giveup_label}：'{spec_name}' {round_label}读得 STATE 条目"
                f"非 dict（脏值）——{action}，待条目修复后周期重评",
            )
            return False, latest
        # 冻结判定收编 engine.PMEngine._frozen_state 双判据单源（code-review
        # item b5b47749ecf9）：此前只查 FROZEN_FIELD 结构化标记，漏判 legacy
        # 文本冻结件（status=blocked 且 error 以 FREEZE_ERROR_PREFIX 开头）
        # ——字段化之前冻结且至今未解冻的存量 spec 被判未冻结，三查放行。
        # 经 self._pm 复用引擎静态助手（recovery/event_bus 同款消费先例），
        # 与 escalation_chain._frozen_state（item a2a461c051d1）双判据同口径。
        if self._pm._frozen_state(latest):
            self._pm.logger.warning(
                "pm_engine",
                f"{giveup_label}：'{spec_name}' {round_label}发现已冻结——"
                f"{action}，冻结现场保留待人工解冻",
            )
            return False, latest
        if latest.get("status") not in allowed_statuses:
            self._pm.logger.info(
                "pm_engine",
                f"{compete_label}：'{spec_name}' 状态已为 "
                f"'{latest.get('status')}'，让位于外部进度——{action}"
                "（缺口留待后续周期重评）",
            )
            return False, latest
        return True, latest

    def _family_gate_blocked(self, child_name: str) -> bool:
        """越界判定：候选子 SPEC 的深度/宽度是否超过 pm.family 上限。

        深度 > max_depth（默认 3）或 宽度 >= max_width（默认 2，新成员将越界）
        时返回 True。enabled 语义由 config 承载：未配置即采用默认值。
        """
        max_depth_raw = self._pm._get_config("pm.family.max_depth")
        max_width_raw = self._pm._get_config("pm.family.max_width")
        # 非法配置值回退默认并 WARNING 留痕（code-review item 4b349f62101e）：
        # 族谱门是 bug-found 主链路，配置写坏不得中断处置；裸 int() 会把
        # 布尔 True 静默截成 1、小数 2.5 截成 2，配置写坏为 true 时门限被
        # 收紧到 1 且无痕拦截正常派生，故统一经类型守卫归一（bool 显式
        # 排除、非整值拒绝回退缺省，对齐 config._normalize_transient_seconds
        # 的裁决口径）。
        max_depth = self._family_gate_int(max_depth_raw, 3, "pm.family.max_depth")
        max_width = self._family_gate_int(max_width_raw, 2, "pm.family.max_width")
        depth = self._fix_prefix_depth(child_name)
        if depth > max_depth:
            return True
        width = self._family_width(child_name)
        return width >= max_width

    def _family_gate_int(self, raw, default: int, key: str) -> int:
        """族谱门整型配置归一：bool/非整值拒绝回退缺省，回退时 WARNING 留痕。

        裸 ``int()`` 会把布尔 True 静默截成 1、小数 2.5 截成 2（code-review
        item 4b349f62101e）——配置写坏为 ``true`` 时 max_depth/max_width 被
        收紧到 1，族谱门对正常派生直接拦截且无任何留痕。归一口径对齐
        config._normalize_transient_seconds / get_max_same_cause_redispatches
        的既有裁决：bool 显式排除（bool 是 int 子类）、整值浮点（``3.0``）
        按整数接受、非整值（含小数与非数字字符串）回退缺省并告警；
        非有限浮点（YAML ``.nan``/``.inf``）同样回退（code-review item
        bd02b5155058）——``int()`` 对其抛 ValueError/OverflowError；
        None 视为未配置沿用缺省、不留痕。

        正整数下限守卫（code-review item 0ca7cebd251a）：整值 ``< 1``（负数
        或 0）同样回退缺省并告警——负/零上限会让 ``_family_gate_blocked``
        的越界比较对一切 fix 派生恒判拦截（depth 恒 > max_depth、sibling 计数
        恒 >= max_width），自动修复派生链整体停摆且配置侧无痕；与
        get_run_infra_breaker_config 的 ``threshold < 1`` 回退缺省口径看齐。

        巨大 int 拦截（code-review item b981d1dee4d1）：YAML 任意精度大整数
        （如 10**400）或等值数字字符串穿透类型守卫与 ``< 1`` 比较后原样
        返回，max_depth/max_width 被抬到不可达、``_family_gate_blocked`` 对
        一切派生恒判放行，族谱收敛保护静默失效且无留痕——补
        ``abs(val) > sys.float_info.max`` 拦截回退缺省，与
        infra_breaker.threshold / _is_valid_state_number 的巨大 int 裁决
        （code-review item 8c2855513307）对齐。
        """
        if raw is None:
            return default
        normalized = default
        ok = False
        if not isinstance(raw, bool):
            if isinstance(raw, int):
                normalized, ok = raw, True
            elif isinstance(raw, float):
                # 小数拒绝——int() 截断会静默收紧门限（同 item 4b349f62101e）。
                # 非有限浮点（YAML .nan/.inf）在 int() 处抛 ValueError/
                # OverflowError 且不被任何捕获覆盖、穿透族谱门中断
                # bug-found 主链（item bd02b5155058），故先以 is_integer()
                # 短路取整——该谓词对非有限值恒 False（文档口径 finite
                # with integral value），脏值落 WARNING 回退缺省，同构
                # infra_breaker cooldown_minutes 的 isfinite 裁决。
                ok = raw.is_integer()
                if ok:
                    normalized = int(raw)
            else:
                try:
                    normalized, ok = int(str(raw).strip()), True
                except (TypeError, ValueError):
                    pass
        if ok:
            # 巨大 int（YAML 任意精度或等值数字字符串）穿透类型与下限守卫后
            # 原样返回，上限被抬到不可达、族谱门对一切派生恒判放行（code-review
            # item b981d1dee4d1），按 infra_breaker.threshold 的同款裁决以
            # abs(val) > sys.float_info.max 拦截回退缺省，与非法值同口径留痕。
            if abs(normalized) > sys.float_info.max:
                self._pm.logger.warning(
                    "pm_engine",
                    f"配置 {key} 非法（巨大整数会使上限不可达，族谱收敛保护失效）"
                    f": {raw!r}，回退缺省 {default}",
                )
                return default
            if normalized < 1:
                self._pm.logger.warning(
                    "pm_engine",
                    f"配置 {key} 非法（应为正整数，负数/0 会拦截全部 fix 派生）"
                    f": {raw!r}，回退缺省 {default}",
                )
                return default
            return normalized
        self._pm.logger.warning(
            "pm_engine",
            f"配置 {key} 非法（应为整数，布尔/小数/非数字均不合法）"
            f": {raw!r}，回退缺省 {default}",
        )
        return default

    @staticmethod
    def _is_fix_spec(name: str) -> bool:
        """判定 name 是否为 fix SPEC（连续 `fix-` 前缀命名）。"""
        return isinstance(name, str) and name.startswith("fix-")

    @staticmethod
    def _same_root(name_a: str, name_b: str) -> bool:
        """同根判定：剥除全部连续 `fix-` 前缀后同名（design D1 去重依据）。

        fix-fix-x 与 fix-x、fix-x 与 fix-x 同根；fix-x 与 fix-y、fix-x 与 y 不同根。
        """
        if not (FamilyGovernor._is_fix_spec(name_a) and FamilyGovernor._is_fix_spec(name_b)):
            return False
        return FamilyGovernor._fix_strip_all(name_a) == FamilyGovernor._fix_strip_all(name_b)

    def _same_root_siblings(self, spec_name: str) -> list:
        """返回 spec_name 的同根非终态兄弟列表（排除自身，design 守卫一/三）。

        口径：同根（剥除全部 fix- 前缀后同名）+ 非终态（终态集
        _FIX_SPEC_TERMINAL，与 _resolve_fix_spec_name 的派生判定同源——
        verified 兄弟已被加前缀继续派生、属已收敛成员，不再计入家族宽度，
        code-review item 757e05f354fd）。
        含自身处于进行中的兄弟亦计入——守卫关心的是「同根是否已有非终态修复活动」。
        """
        if not self._is_fix_spec(spec_name):
            return []
        root = self._fix_strip_all(spec_name)
        specs = self._pm.state_machine.read_all() or {}
        siblings = []
        for name, entry in specs.items():
            if not isinstance(name, str) or not self._is_fix_spec(name):
                continue
            if self._fix_strip_all(name) != root:
                continue
            if name == spec_name:
                continue
            # STATE 坏条目防御（code-review item 18a70e5931b4）：非 dict 条目
            # 直接跳过，不让 .get 抛 AttributeError 中断 bug-found 主链。
            if not isinstance(entry, dict):
                continue
            status = (entry or {}).get("status", "")
            if status in _FIX_SPEC_TERMINAL:
                continue
            siblings.append(name)
        return siblings

    def _sibling_repair_active(
        self, spec_name: str, my_enqueued_at: Optional[float] = None
    ) -> str:
        """判定同根兄弟是否存在 actionable 修复活动，返回承载方 spec 名或空串（design D3）。

        actionable 定义（design D3）：兄弟 status ∈ {implementing, ready(其队列含实现器条目)}
        或存在活跃 impl/verify agent（worktree 进程存活探测复用孤儿白名单逻辑）。
        仅 ready 无队列条目不计为 actionable（防僵死 ready 永久阻塞）。

        my_enqueued_at：派发方（守卫三调用点）自身条目的入队时刻，用于先到先得
        裁决（design D2「先到先得，后到抑制」）。批量入队现场（full_scan 一次排入
        同根双 ready）若不做此裁决，兄弟双方都会把对方判为 actionable 而互相抑制
        ——双方永远无法派发（2026-08-28 实证队列死锁）。规则：仅当兄弟的实现器
        条目入队不晚于我时，才由兄弟承载；兄弟更新则我来承载。同刻入队（相等
        边界）先到先得失效——双方互判对方承载即双双抑制，改由 spec_name 字典序
        稳定次序裁决：字典序小者承载、大者自我抑制（code-review item
        fa1186427415），对同一对条目两方裁决互补。
        my_enqueued_at 为 None（非派发路径调用）保持原判，全部计 actionable。
        """
        probed_dead: set = set()
        for sib in self._same_root_siblings(spec_name):
            sib_spec = self._pm.state_machine.read_one(sib) or {}
            # STATE 坏条目防御（code-review item 805ef2576e49，同
            # _same_root_siblings / _classify_fail_history 口径）：非 dict 脏
            # 条目状态未知，不计 actionable 并留 WARNING 留痕，继续考察其余
            # 兄弟——不让 .get 抛 AttributeError 穿出中断本轮派发扫描（同根
            # 互斥判定与先到先得裁决一并失效）。
            if not isinstance(sib_spec, dict):
                self._pm.logger.warning(
                    "pm_engine",
                    f"同根兄弟 '{sib}' 的 STATE 条目非 dict（脏值），状态未知"
                    "不计 actionable——跳过该兄弟继续考察其余兄弟",
                )
                continue
            status = sib_spec.get("status", "")
            if status == "implementing":
                # 孤儿在途复核（code-review item 49753428690c，与下方 ready
                # 分支的活性复核口径对齐）：implementing 兄弟进程已死的孤儿
                # 在途若仅凭状态无条件判 actionable，同根兄弟修复会被无限期
                # 抑制直至孤儿治理链另行收口。不存活则不计 actionable 并留
                # info 留痕，继续考察其余兄弟（记入 probed_dead 防兜底循环
                # 重复探测，与 ready 分支同款）。
                if self._pm._sibling_has_live_agent(sib):
                    return sib
                self._pm.logger.info(
                    "pm_engine",
                    f"implementing 兄弟 '{sib}' 探测无存活 agent 进程，"
                    "不计 actionable（孤儿在途不再抑制同根兄弟修复）",
                )
                probed_dead.add(sib)
                continue
            if status == "ready":
                # 仅当队列含该兄弟的实现车道条目时才视为 actionable。匹配实现
                # 车道集合 (implementer, fast-track)（code-review item
                # 17dd655b3031）：fast-track spec 的在队条目 agent_type 为
                # "fast-track"（见 inplace 打回与 legacy 派生分支按
                # read_spec_mode 选道的 _enqueue 通道字面量），只认 implementer
                # 会让同根 fast-track fix 兄弟对互斥判定失明。
                with self._pm._queue_lock:
                    # 队列条目布局锚定（code-review item c5a20c48876d）：写侧
                    # 单点是 core/pm_engine/dispatch/queue.py 的 _enqueue/
                    # _enqueue_front —— `entry = (priority, spec_name,
                    # agent_type, time.time())`（_enqueue docstring 同口径）。
                    # 本判定点按下标消费：e[1]=spec_name、e[2]=agent_type、
                    # e[3]=enqueued_at。写侧增删字段或改 namedtuple 时此处须
                    # 同步，否则先到先得裁决静默失配（匹配不到条目→误判 not
                    # actionable，时间比较取错字段）。
                    sib_entry = next(
                        (
                            e
                            for e in self._pm._run_queue
                            if e[1] == sib and e[2] in ("implementer", "fast-track")
                        ),
                        None,
                    )
                if sib_entry is not None:
                    if my_enqueued_at is None:
                        return sib
                    if sib_entry[3] < my_enqueued_at:
                        return sib
                    if sib_entry[3] > my_enqueued_at:
                        # 兄弟条目晚于我入队：先到先得，由我承载，不计 actionable
                        continue
                    # 同刻入队（full_scan 同轮两次 _enqueue 取到同一时刻）：
                    # 先到先得在相等边界失效，双方互判对方「不晚于我」即由
                    # 对方承载、双双回滚成互斥死锁（code-review item
                    # fa1186427415）——相等边界改由 spec_name 字典序稳定次序
                    # 裁决：字典序小者判对方承载（自我抑制）、大者判自己
                    # 承载，同一对条目两方裁决互补，同根修复链不停摆。
                    if sib < spec_name:
                        return sib
                    continue
                # ready 但无队列条目：进一步探测活跃 worktree/agent 进程
                # 经门面回引：测试在门面实例上 patch 的补丁缝保持有效
                if self._pm._sibling_has_live_agent(sib):
                    return sib
                # 已探测且判不存活：记入集合，兜底循环跳过免重复探测
                probed_dead.add(sib)
        # 兜底：直接探测自身/兄弟是否仍有存活 agent 进程（覆盖非 ready 但卡死
        # 的边缘态）。第一轮已探测且判定不存活的兄弟不再重复探测（每次探测
        # 遍历 worktrees 目录并对每个匹配目录各起一个 timeout=10 的 pgrep
        # 子进程，重复探测使互斥判定的进程表扫描开销翻倍，code-review item
        # 69f0a027b493）。
        for sib in self._same_root_siblings(spec_name):
            if sib in probed_dead:
                continue
            if self._pm._sibling_has_live_agent(sib):
                return sib
        return ""

    def _sibling_has_live_agent(self, spec_name: str) -> bool:
        """探测 spec 是否仍有存活的 agent 子进程（worktree 存活探测，复用孤儿白名单逻辑）。

        - worktree_manager.has_active_worktree 优先（内存活动集合，最可靠）；
        - 否则用 agent_runner.has_live_attempt（姊妹变更落地接口）兜底；
        - 二者皆不可得时回退 pgrep 探测进程表（与 event_bus._ready_has_live_child 同口径）。
        """
        try:
            wm = getattr(self._pm.agent_runner, "worktree_manager", None)
            if wm is not None and hasattr(wm, "has_active_worktree"):
                # is True 严格判定（对齐 spec_integrity._spec_has_active_worktree
                # 与 recovery._transition_defer_due 同接口探针口径）：夹具替身
                # MagicMock 的 bool 恒真，裸真值判定会把替身误判为「进程存活」，
                # 使 sibling 互斥/豁免判定在夹具中整体失效；生产实现
                # （worktree_manager.lifecycle）恒返回真实 bool，行为无差。
                if wm.has_active_worktree(spec_name) is True:
                    return True
        except Exception:
            pass
        try:
            ar = self._pm.agent_runner
            if hasattr(ar, "has_live_attempt"):
                # is True 严格判定（对齐上方 has_active_worktree 同函数内
                # 既有夹具免疫口径）：夹具替身 MagicMock 的 bool 恒真，裸
                # 真值判定会把替身误判为「进程存活」——升级冻结在飞互斥
                # 探测（evo-add-freeze-inflight-repair-mutex）复用本梯后，
                # 裸真值会让 MagicMock agent_runner 夹具（test_inplace_bug_
                # repair 等真实驱动冻结分支的既有测试）全部误判在飞、冻结
                # 被顺延永不落地。生产实现（liveness.has_live_attempt）恒
                # 返回真实 bool，行为无差。
                if ar.has_live_attempt(spec_name) is True:
                    return True
        except Exception:
            pass
        # 回退：pgrep 探测 worktrees 目录下的 claude 进程（与 event_bus 同语义）
        try:
            import subprocess as _sp

            # 根目录经 worktree_manager.base_dir 取（与 fenixd.py 初始化同源读
            # worktree.base_dir），避免改配后写死 .claude/worktrees 使 is_dir()
            # 恒假、探测静默落空；属性链缺失时回退缺省目录
            wm = getattr(getattr(self._pm, "agent_runner", None), "worktree_manager", None)
            wt_root = getattr(wm, "base_dir", None) or (
                self._pm.project_root / ".claude" / "worktrees"
            )
            if not wt_root.is_dir():
                return False
            # 精确前缀归属守卫（对齐 queries.find_implementer_worktree 范式）：
            # 子串匹配会把同根后代 fix-fix-x 的 worktree 误记到 fix-x 头上
            from core.worktree_manager.queries import G8QueryMixin

            # 整轮扫描预算（code-review item cd2a154a088a）：worktree 残留
            # 目录积压时逐目录 pgrep 最坏耗时随目录数线性放大（N×10s），而
            # 本探测位于 _sibling_repair_active 的派发判定主链上——monotonic
            # deadline 封顶扫描对 bug-found 扫描轮的拖慢。
            import time as _time

            sweep_deadline = _time.monotonic() + _SIBLING_PGREP_SWEEP_BUDGET_S
            for d in wt_root.iterdir():
                if not d.is_dir():
                    continue
                # 载体圈定（impl/verify，与本函数既有探测范围一致）后按权威
                # 范式精确归属：剥载体前缀与末段纯数字时间戳后与 spec 名全等
                # （分隔符边界锚定，禁止子串包含）。裸 startswith 在 spec 名
                # 互为连字符边界前缀时过配——impl-fix-a-b-<ts> 会被误记到
                # fix-a 头上，其活进程使 sibling 互斥/孤儿修复判定被他人活动
                # 持续压制（code-review item 689b4271a5b8）
                if not (
                    d.name.startswith("impl-") or d.name.startswith("verify-")
                ):
                    continue
                if G8QueryMixin._spec_from_worktree_name(d.name) != spec_name:
                    continue
                # 预算闸门放在归属过滤之后：目录枚举与名字过滤近零成本，
                # 预算只为 pgrep 消耗。超预算按保守方向判活（code-review
                # item cd2a154a088a）——False 方向会把「活兄弟」误判为
                # 「无兄弟」，放行同根双派发（正确性事故，调用方
                # _sibling_repair_active 对 False 的消费是放行本方出车）；
                # True 方向只让本轮派发暂时让位，下轮 bug-found 重评自愈
                # （外部清理周期收缩目录后预算不再触顶，孤儿在途不抑制
                # 兄弟的正常语义不受影响）。WARNING 留痕与 pgrep 超时分支
                # 同一口径，使探测受限与「确无存活进程」在日志上可区分。
                if _time.monotonic() >= sweep_deadline:
                    self._pm.logger.warning(
                        "pm_engine",
                        f"pgrep 兜底扫描超出整轮预算 "
                        f"（{_SIBLING_PGREP_SWEEP_BUDGET_S:.0f}s），spec "
                        f"'{spec_name}' 的归属 worktree '{d.name}' 未探测"
                        "——保守判活待下轮重评，防同根双派发",
                    )
                    return True
                # 尾部锚定（对齐 worktree_manager.locks._worktree_has_live_process
                # 的锚定纪律）：裸子串在兄弟 worktree 目录名互为前缀时过配——
                # impl-x-<ts10> 的 pattern 会命中 impl-x-<ts11> 的进程，
                # 其活进程持续把本 spec 判存活，压制孤儿修复/重派判定。
                # 模式同时锚定本项目 worktree 根路径前缀（code-review item
                # 9b0111574174）：裸 `worktrees/<名>` 片段会命中同机其他项目
                # 同名 worktree 的存活进程，sibling 互斥被无关项目活动压制
                try:
                    r = _sp.run(
                        [
                            "pgrep",
                            "-f",
                            (
                                f"{re.escape(str(wt_root))}/"
                                f"{re.escape(d.name)}([/[:space:]\"']|$)"
                            ),
                        ],
                        capture_output=True,
                        text=True,
                        timeout=10,
                    )
                except _sp.TimeoutExpired:
                    # 单目录探测超时不中止整轮扫描（code-review item
                    # 275217853b61）：超时冒泡到最外层 except 会把前序目录的
                    # 卡顿放大成「兄弟判不存活」的 fail-open——同根多于一个
                    # worktree 时，后续目录的存活进程完全不参与判定
                    self._pm.logger.warning(
                        "pm_engine",
                        f"pgrep 探测超时（10s），跳过 worktree 目录 "
                        f"'{d.name}' 继续扫描",
                    )
                    continue
                except Exception as exc:
                    # 单目录探测其余异常同款隔离（code-review item
                    # 0487342dbb43，与上方 TimeoutExpired 分支同一口径）：
                    # pgrep 二进制缺失（FileNotFoundError）、进程表权限异常等
                    # 单目录错误若冒泡到最外层 except，同样把整轮扫描放大成
                    # 「兄弟判不存活」的 fail-open——前序目录已确认的存活进程
                    # 完全不参与判定；仅 iterdir 等整轮级失败才落外层 fail-open
                    self._pm.logger.warning(
                        "pm_engine",
                        f"pgrep 探测异常，跳过 worktree 目录 "
                        f"'{d.name}' 继续扫描: {exc}",
                    )
                    continue
                if r.returncode == 0 and r.stdout.strip():
                    return True
        except Exception as exc:
            # 兜底探测基础设施故障（G8QueryMixin 导入失败、iterdir/pgrep 缺失
            # 等）保持 fail-open，但留痕后再判不存活（code-review item
            # 731df9c78edb）：与上方 pgrep 超时分支同一留痕口径，避免探测失败
            # 与「确无存活进程」在日志上不可区分、事后排障无线索
            self._pm.logger.warning(
                "pm_engine",
                f"pgrep 兜底探测异常，spec '{spec_name}' 按不存活处理：{exc}",
            )
            return False
        return False

    def _codefix_stream_recent(self, spec_name: str) -> bool:
        """code-fix 车道（fastlane run）流新鲜度在飞判据（evo-add-freeze-
        inflight-repair-mutex）。

        agent_runner.has_live_attempt 的六前缀流判据（impl/verify/spec-review/
        repair/planner-judge/dispute-judge）不含 code-fix- 前缀——fastlane run
        流 ``code-fix-<spec>-…jsonl`` 不在其覆盖面，本探针按同构判据补收尾：
        流 mtime 新鲜（回退窗口同源 LIVE_ATTEMPT_FALLBACK_STREAM_WINDOW_
        SECONDS）且**末行非终态**才判在飞——mtime 新鲜只证明「近期有写活动」，
        末行终态证明「run 已明确终结」，两条件取 AND 排除刚收口 run 在新鲜
        窗口内的误判（RUN_TERMINAL_EVENT_TYPES 终态行同源判定）。

        glob 命中后经 _CODEFIX_RUN_STEM_RE 全等归属守卫（spec 名互为前缀/
        后缀不过配）。探测异常 fail-open 判不在飞并 WARNING 留痕——升级冻结
        闸门可达性优先（永不落地冻结比晚落地一个周期更重；模糊态保守判活由
        worktree 判活梯主探针承担，流探针仅是补面）。
        """
        import glob as _glob
        import time as _time

        try:
            from core.agent_runner.liveness import (
                LIVE_ATTEMPT_FALLBACK_STREAM_WINDOW_SECONDS,
                _file_tail_is_terminal,
            )
            from core.agent_runner.run_files import strip_run_id_suffixes

            runs_dir = self._pm.project_root / ".fenix" / "runs"
            if not runs_dir.is_dir():
                return False
            cutoff = _time.time() - LIVE_ATTEMPT_FALLBACK_STREAM_WINDOW_SECONDS
            # 车道 token 夹在 code-fix- 与 spec 段之间（run_id 形态单源 =
            # fastlane 两派发点），按两形态分别 glob；命中后再经
            # _CODEFIX_RUN_STEM_RE 全等归属守卫（未知扩展形态不匹配即跳过）。
            for lane_token in ("fastlane", "prefreeze"):
                pattern = (
                    f"code-fix-{lane_token}-{_glob.escape(spec_name)}-*.jsonl"
                )
                try:
                    paths = list(runs_dir.glob(pattern))
                except OSError as e:
                    self._pm.logger.debug(
                        "pm_engine",
                        f"code-fix 流新鲜度 glob 失败（lane={lane_token}，"
                        f"spec '{spec_name}'）: {e}",
                    )
                    continue
                for p in paths:
                    stem = strip_run_id_suffixes(p.stem)
                    m = _CODEFIX_RUN_STEM_RE.match(stem)
                    if not m or m.group("spec") != spec_name:
                        continue
                    try:
                        if (
                            p.stat().st_mtime >= cutoff
                            and not _file_tail_is_terminal(p)
                        ):
                            return True
                    except OSError:
                        continue
        except Exception as exc:  # noqa: BLE001 — 探测失败不穿透冻结闸门主链
            self._pm.logger.warning(
                "pm_engine",
                f"code-fix 流新鲜度探测异常，spec '{spec_name}' 按不在飞处理"
                f"（worktree 判活梯为主探针）: {exc}",
            )
        return False

    def _inflight_repair_run_active(self, spec_name: str) -> tuple:
        """升级冻结落地前的双车道在飞修复 run 探测（evo-add-freeze-inflight-
        repair-mutex 1.1）。

        - 车道一（impl）：bug-found 打回链 impl run。复用 _sibling_has_live_
          agent 三级判活梯（worktree_manager.has_active_worktree 内存锁 →
          agent_runner.has_live_attempt pgrep/流新鲜度 → pgrep worktree 兜底
          扫描），内部对模糊态保守判活（pgrep 单目录超时/整轮预算触顶 → True）。
        - 车道二（code-fix）：fastlane run。锁键 ``{spec}:code-fix`` 与
          worktree ``impl-<spec>-<ts>`` 命名族（非 verifier 前缀恒 impl）均被
          同一判活梯覆盖；其 run 流 ``code-fix-<spec>-….jsonl`` 不在
          has_live_attempt 六前缀流判据内，补 _codefix_stream_recent 收尾。

        判活一律以活子进程树/worktree 活跃为准，MUST NOT 以 active_runs 计数
        为准（daemon 实测计数不可信，proposal 2026-12-03/2026-10-29 两起跨日
        事故实证）。探测结构性异常 fail-open 判不在飞并 WARNING 留痕（闸门
        可达性优先：夹具/接线残缺等非生产形态不得楔死冻结闸门；生产在飞态
        的保守判活由判活梯内部承担）。

        Returns: (inflight, lane_hint)。lane_hint 供顺延留痕归因：
        "worktree"（判活梯命中）/ "code-fix-stream"（流新鲜度命中）/ ""。
        """
        try:
            if self._sibling_has_live_agent(spec_name):
                return True, "worktree"
        except Exception as exc:  # noqa: BLE001 — 探测异常不穿透冻结闸门主链
            self._pm.logger.warning(
                "pm_engine",
                f"在飞修复探测（worktree 判活梯）异常，spec '{spec_name}' "
                f"按不在飞处理（闸门可达性优先）: {exc}",
            )
            return False, ""
        if self._codefix_stream_recent(spec_name):
            return True, "code-fix-stream"
        return False, ""

    def _has_non_terminal_child_fix(self, spec_name: str) -> str:
        """判定 spec 是否已存在同根非终态子 fix（守卫一/二共用，design D4 子终态解封）。

        返回承载修复的子 fix 名；无则空串。子 fix 指更深一层的 fix- 前缀 SPEC
        （fix-{spec} 自身或 fix-fix-{spec} 等），非终态 = 非 _FIX_SPEC_TERMINAL
        （done/verified/pushed，与 _resolve_fix_spec_name 的派生判定同源）。
        """
        child = f"fix-{spec_name}"
        specs = self._pm.state_machine.read_all() or {}
        # 逐层检查更深前缀的子 fix 是否存在且非终态
        candidate = child
        best = ""
        while True:
            entry = specs.get(candidate)
            if entry is None:
                # 该层不存在：若已有更深层终态子，仍可承载；否则停止
                if best:
                    break
                # 递归尝试更深一层（fix-fix-{spec}）
                deeper = f"fix-{candidate}"
                if deeper in specs:
                    candidate = deeper
                    continue
                break
            if not isinstance(entry, dict):
                # STATE 坏条目防御（code-review item 18a70e5931b4）：非 dict 条目
                # 无法判终态，按非终态子 fix 处理（不允许再派生、不抛
                # AttributeError 中断 bug-found 主链）；此处为 while 下探循环，
                # 不能 bare continue（候选未变会死循环），沿用非终态分支的下探逻辑。
                best = candidate
                deeper = f"fix-{candidate}"
                if deeper in specs:
                    candidate = deeper
                    continue
                break
            status = (entry or {}).get("status", "")
            if status in _FIX_SPEC_TERMINAL:
                # 该层终态：不承载，但允许检查更深一层是否仍在飞
                deeper = f"fix-{candidate}"
                if deeper in specs:
                    candidate = deeper
                    continue
                break
            # 非终态：作为承载方；但仍继续检查是否有更深在飞（取最深非终态）
            best = candidate
            deeper = f"fix-{candidate}"
            if deeper in specs:
                candidate = deeper
                continue
            break
        return best

    def _signal_family_explosion(self, parent_name: str, child_name: str, detail: str):
        """越界派生请求转 family_explosion 困境信号（severity=major）写入 admin store。

        不改父 SPEC 状态、不产生 bug-found 处理副作用（design D4）。信号进入既有
        admin_monitor 唤起链（Administrator 处置 → 可对父 SPEC 放行一次）。
        """
        from core.admin_store import AdminStore, SIGNAL

        try:
            store = AdminStore(self._pm.project_root, self._pm.logger)
            rec = store.append(
                {
                    "kind": SIGNAL,
                    "signal_type": "family_explosion",
                    "spec": parent_name,
                    "severity": "major",
                    "description": (
                        f"fix 族谱爆炸：'{parent_name}' 派生 {child_name} 被"
                        f"深度/宽度上限拦截（{detail}），自动创建已中止"
                    ),
                    "evidence": f"candidate={child_name}; {detail}",
                    "recommended_action": (
                        "人工检修根因环境；若确认放行一次，对该父 SPEC "
                        "设置 _family_waiver=true（下轮允许再创建一个子 SPEC）"
                    ),
                }
            )
            # code-review item 17c3e99da9b7：文件损坏留底被下限保护拒写时
            # append 返回 None（core/admin_store.py append 契约，item
            # 2570ca391771：记录未落盘，按未落地处理）——Administrator 唤起链
            # 实际收不到该信号，不得仍记「已写入」误导排查（与同文件
            # _send_human_escalation_alert 判空口径一致，item ae509e1816f3）。
            if rec is None:
                self._pm.logger.warning(
                    "pm_engine",
                    f"family_explosion 信号未落盘（store 拒写，按未落地处理）: "
                    f"'{parent_name}' → {child_name} 自动创建中止（{detail}）",
                )
            else:
                self._pm.logger.error(
                    "pm_engine",
                    f"fix 族谱收敛拦截: '{parent_name}' → {child_name} 自动创建中止（{detail}）"
                    f"，已写入 family_explosion 信号",
                )
        except Exception as e:
            self._pm.logger.error(
                "pm_engine",
                f"family_explosion 信号写入 admin store 失败: {e}",
            )

    # ── 失败历史分类与证据（fix-verdict-retry-misattribution D6）─────────
    @staticmethod
    def _classify_fail_history(history: list) -> list:
        """为失败历史每轮标注分型与相邻轮 failed_scenarios diff。

        - repeat：该轮 failed_scenarios 与上一轮完全相同（无进展信号）；
        - 否则按 cause_type：evidence-invalid / real-bugs；
        - 侧车缺失（history 为空）→ 全轮标注 unknown。
        """
        if not history:
            return []
        out = []
        prev_set = None
        for r in history:
            # 坏条目防御（code-review item 48e4948b4a9c，同 _same_root_siblings
            # 口径）：侧车 JSON 数组混入非 dict 条目时跳过，不让 .get 抛
            # AttributeError 中断升级闸门冻结分型（此时 _verify_fail_rounds 已
            # 递增，中断会使本轮冻结/打回全部落空）。
            if not isinstance(r, dict):
                continue
            # failed_scenarios 形状守卫（code-review item 343eb2072423，仿
            # _read_prev_impl_conclusions 的 findings 形状守卫 29af31a59dfa
            # 非 list 按空清单降级口径）：字段为非 list 真值（侧车 JSON 混入
            # 数字/映射等）时下方 for 迭代抛 TypeError 中断升级闸门冻结分型
            # （此时 _verify_fail_rounds 已递增，恰为上方坏条目防御声称要防
            # 的失效形态），字符串真值则被静默拆成单字符集合、使相邻轮
            # diff/repeat 判定建立在假场景集上——非 list 一律按空清单降级。
            raw_scenarios = r.get("failed_scenarios")
            if not isinstance(raw_scenarios, list):
                raw_scenarios = []
            scenarios = [str(s) for s in raw_scenarios]
            cur_set = set(scenarios)
            ftype = r.get("cause_type") or "unknown"
            if prev_set is not None and cur_set == prev_set:
                ftype = "repeat"
            if ftype not in ("evidence-invalid", "real-bugs", "repeat"):
                ftype = "unknown"
            if prev_set is None:
                diff = {"added": sorted(cur_set), "removed": [], "persisted": []}
            else:
                diff = {
                    "added": sorted(cur_set - prev_set),
                    "removed": sorted(prev_set - cur_set),
                    "persisted": sorted(cur_set & prev_set),
                }
            out.append(
                {
                    "round": r.get("round"),
                    "type": ftype,
                    "cause_type": r.get("cause_type"),
                    "scenarios": sorted(cur_set),
                    "diff_vs_prev": diff,
                }
            )
            prev_set = cur_set
        return out

    @staticmethod
    def _format_fail_history_evidence(classified: list, fail_rounds: int) -> str:
        """格式化升级闸门告警 evidence：分型摘要 + 相邻轮 diff 明细。"""
        if not classified:
            return (
                f"failure_profile=unknown（fail_history 缺失或首轮即触发冻结，"
                f"侧车无足够数据）; fail_rounds={fail_rounds}"
            )
        parts = [f"fail_rounds={fail_rounds}"]
        type_summary = [f"round{c.get('round')}:{c.get('type')}" for c in classified]
        parts.append(f"failure_profile={'; '.join(type_summary)}")
        for c in classified:
            d = c["diff_vs_prev"]
            round_num = c.get("round")
            parts.append(
                f"diff[round{round_num}]: "
                f"added={d['added']} removed={d['removed']} "
                f"persisted={d['persisted']}"
            )
        repeats = [c for c in classified if c.get("type") == "repeat"]
        if repeats:
            rounds = [c.get("round") for c in repeats]
            parts.append(
                f"repeat_rounds={rounds}"
                f"（与上一轮失败场景集完全相同，相邻轮 diff 为空——"
                f"可能属「根因已修复但闸门仍冻结」的误置情形，建议人工核对）"
            )
        return "; ".join(parts)

    # ── 升级告警根因注入（evo-fix-fastlane-items-dispatch 2.2）────────────

    def _collect_root_cause_lines(self, spec_name: str, limit: int = 5) -> list:
        """收集验证裁决产物的行级根因摘要行（recommended_action 注入用）。

        读取面与分流判据同源（fastlane.load_judge_bugs：verifier/judge 结果
        文件 bugs[]，spec 戳 + status=bug-found 门），逐条「file:line [场景]
        根因」行形态输出；产物不可读/无根因返回空清单（调用方按无根因
        文案兜底）。截断防长文撑爆告警面板（每行 160 字、至多 limit 条）。
        """
        try:
            from core.pm_engine.verification.fastlane import (
                load_judge_bugs,
                parse_line_level,
            )

            bugs = load_judge_bugs(self._pm._verification, spec_name)
        except Exception as e:  # noqa: BLE001 — 根因读取失败不阻断冻结主链
            self._pm.logger.warning(
                "pm_engine",
                f"升级告警根因读取失败 '{spec_name}'（按无根因兜底）: {e!r}",
            )
            return []
        lines: list = []
        for bug in bugs:
            if len(lines) >= limit:
                break
            if not isinstance(bug, dict):
                continue
            rc = str(bug.get("root_cause") or "").strip()
            if not rc:
                continue
            file, line_no = parse_line_level(bug.get("location"))
            if not line_no:
                file, line_no = parse_line_level(rc)
            loc = f"{file}:{line_no} " if file and line_no else ""
            ids = bug.get("scenario_ids")
            sid_text = ""
            if isinstance(ids, list) and ids:
                sid_text = "[" + ",".join(str(i) for i in ids[:3]) + "] "
            lines.append(f"{loc}{sid_text}{rc[:160]}")
        return lines

    def _build_freeze_recommended_action(self, spec_name: str) -> str:
        """组装冻结升级 recommended_action：既有文案 + 行级根因 + 裁决指引。

        升级告警根因注入（evo-fix-fastlane-items-dispatch 2.2）：recommended_
        action MUST 含验证报告行级根因摘要与「修复重验/豁免」裁决指引，降低
        人工核对成本。既有结构化裁决 choices（continue_auto_fix /
        manual_fixed_reverify / force_advance / abandon，adjudication_choices.py
        由告警通道携带）不受影响——本文案只增强文字指引面。
        """
        lines: list = [
            "检查验证报告定位根因，人工调整 SPEC 状态后重跑验证；"
            "人工重置计数器即重新获得自动修复机会。",
        ]
        root_causes = self._collect_root_cause_lines(spec_name)
        if root_causes:
            lines.append("行级根因（验证裁决产物）：")
            lines.extend(f"- {rc}" for rc in root_causes)
        else:
            lines.append(
                "行级根因：验证裁决产物不可读或未含根因，"
                "请直接查阅 verification-report.md。"
            )
        lines.append(
            "裁决指引：按行级根因人工修复后重跑验证（manual_fixed_reverify）；"
            "确认非缺陷可豁免/推进（force_advance）；需放弃本 SPEC 走 abandon；"
            "维持自动修复走 continue_auto_fix。"
        )
        return "\n".join(lines)

    def _do_spec_bug_found(self, spec_name: str, failure_class: str = "product", run_id: str = ""):
        """实际执行 bug-found 处理逻辑。

        分流依据（add-bug-repair-mode-config D2）：`admin.bug_repair_mode` 有效值
        取代 SPEC 名称前缀（`_is_fix_spec` 分流退役）。每次 bug-found 事件实时读取
        配置（经 get_admin_config 同源路径，不做实例级缓存）——与配置热更新（30s
        mtime）语义对齐，切换模式后下一次事件即按新值生效。
        - inplace（含未配置缺省）：对任何 SPEC（含 fix-* 名字）原地打回重修；
        - derive：派生 fix-* 子 SPEC（守卫一、族谱收敛 governor、_resolve_fix_spec_name
          逐级命名、done→父重验闭环全部保留生效）。

        evo-infra-failure-budget-exempt R3：``failure_class`` 三态归因——
        仅 product（unknown 按 product 保守处置）累加 ``_verify_fail_rounds``；
        infra 轮**不进本分支**（防御性守卫，正常由归因入口改走
        ``_record_infra_failure`` 记账，不递增闸门计数、不冻结、不派生 fix）。
        """
        # spec 名路径安全筛查（code-review item 3965b45995f1，与 arbiter 回扫
        # _backlog_candidates 的同款守卫范式对齐）：下游各写点把 spec_name 直接
        # 内插路径——_ensure_fix_spec_files 的 spec/changes/<名> mkdir/os.replace、
        # _inject_verify_fix_task 的 tasks.md 读写、_read_prev_impl_conclusions
        # 的 verify-progress 快照目录，派生 fix-<名> 亦继承该名——上游
        # state_machine.add_spec 无字符集约束，含 ../ 分量或路径分隔符的名字可把
        # mkdir/os.replace 引出 project_root 任意写（模板文本含 LLM 可影响内容，
        # 构成实际写原语）。拼点前按分量拒绝（serving._spec_name_path_error 同
        # 口径，不做 slug 改写），WARNING 后放弃本轮 bug-found 处理（打回/派生/
        # 注入一并跳过，缺口留待后续周期重评）。
        from core.pm_engine.verification.serving import _spec_name_path_error

        unsafe_reason = _spec_name_path_error(spec_name)
        if unsafe_reason:
            self._pm.logger.warning(
                "pm_engine",
                f"bug-found 处理跳过路径不安全 spec={spec_name!r}: {unsafe_reason}",
            )
            return

        # ── infra 防御性守卫（evo-infra-failure-budget-exempt R3）──
        # 调用方应在统一归因入口（enrich_failure_class 判定处）拦截 infra：
        # 记 _verify_infra_rounds + 预算退款 + 台账 failure_class=infra，
        # 不调用本函数。此处兜底：即使误入也绝不递增 _verify_fail_rounds
        # （infra 轮与 product 轮同计会虚增冻结计数，验收「闸门不累加」落空）。
        if failure_class == "infra":
            self._pm.logger.warning(
                "pm_engine",
                f"infra 归因误入 bug-found 分支 '{spec_name}' — 抑制闸门递增"
                f"（本分支仅 product/unknown 类）",
            )
            return

        from core.config import ConfigLoader

        mode = ConfigLoader.get_admin_config(self._pm.config).get("bug_repair_mode", "inplace")

        if mode == "derive":
            # ── derive 模式：派生 fix-* 子 SPEC（可配置保留的 legacy 派生闭环）──
            # 守卫一（fix-repair-lane-dedup）：fix spec 已有非终态子 fix 时抑制 reset
            carrier = self._has_non_terminal_child_fix(spec_name)
            if carrier:
                self._pm.logger.info(
                    "pm_engine",
                    f"守卫一：'{spec_name}' 为 fix spec 且已有非终态子 fix "
                    f"'{carrier}' 承载修复——抑制 reset，保持 bug-found",
                )
                # 写前复查（code-review item 36c3cfda94ff，对齐下方 inplace 打回
                # 与 legacy fix 重置 7d53e9eacf26 / 22fd9285d92b 的写前复查先例）：
                # 守卫一裁定到此写之间隔着 _has_non_terminal_child_fix 的族谱扫
                # 描 I/O，窗口内并发冻结时 frozen 条目的 update_spec 只剥 status
                # 键——error 覆写照常生效，会把内嵌「原状态 X」的冻结 error 覆写
                # 为抑制文案，此后人工解冻经 parse_orig_status 解析不到原状态将
                # 回退 ready，破坏冻结恢复语义。发现冻结即放弃本次 error 写（冻
                # 结现场保留待人工解冻）；状态已漂移出 bug-found 处置语境
                # （bug-found/implemented，implementing=上轮已重置的滞后重放，
                # 幂等放行，与 inplace 打回口径一致）同样让位于外部进度。
                # 写前复查三查收编 _prewrite_guard 单点（code-review item
                # 00a00a7b1b3d），本守卫点仅保留放弃文案。
                guard_ok, _ = self._prewrite_guard(
                    spec_name,
                    giveup_label="守卫一放弃 error 写",
                    compete_label="守卫一竞争后到者",
                    action="放弃抑制文案写",
                )
                if not guard_ok:
                    return
                try:
                    self._pm.state_machine.update_spec(
                        spec_name,
                        {
                            "error": f"修复由子 fix '{carrier}' 承载，抑制重实现重置",
                        },
                    )
                except Exception as werr:
                    # 抑制文案写失败不穿透主链（code-review item 6555c2015933，
                    # 对齐下方重置写 67f72b4464c1 收口）：WARNING 留痕后放行，
                    # 缺口由周期重评兜底，异常不上抛中断本轮 bug-found 处理。
                    self._pm.logger.warning(
                        "pm_engine",
                        f"守卫一抑制文案写失败 '{spec_name}'（非阻断）: "
                        f"{type(werr).__name__}: {werr}",
                    )
                return
            # 派生闭环（守卫一 + 族谱 governor + _resolve_fix_spec_name 在函数内生效）
            self._do_legacy_fix_spec_bug_found(spec_name)
            return

        # ── inplace 模式（含未配置缺省）：原地打回（inplace-bug-repair D1-D3）──
        # 对任何 SPEC 生效，包括名称带 fix- 前缀的 SPEC（名称前缀分流已退役）。
        entry = self._pm.state_machine.read_one(spec_name) or {}
        # STATE 坏条目防御（code-review item 5ec56d4389d8，与
        # _resolve_fix_spec_name 48e4948b4a9c 的 131-137 行同款范式）：read_one
        # 返回非 dict 脏值时无法判冻结/状态——WARNING 留痕后跳过本轮处置，
        # 待条目修复后周期重评，不让 .get 抛 AttributeError 中断 bug-found
        # 主链（此时计数递增与失败侧车尚未发生，放弃路径零残留）。
        if not isinstance(entry, dict):
            self._pm.logger.warning(
                "pm_engine",
                f"原地打回读得 '{spec_name}' 的 STATE 条目非 dict（脏值）——"
                "跳过本轮 bug-found 处置，待条目修复后周期重评",
            )
            return
        # judge-rerun-stability R1：judge 重跑 hard cap 触发（_judge_cap_frozen）
        # 时 _verify_fail_rounds 一并冻结——不再递增（spec 已 blocked 等待人工，
        # 计数器保持冻结值，防止解冻后从旧值继续误累积）。
        if entry.get("_judge_cap_frozen"):
            self._pm.logger.warning(
                "pm_engine",
                f"judge hard cap 冻结期间 '{spec_name}' 的 _verify_fail_rounds "
                f"冻结递增（保持 {entry.get('_verify_fail_rounds', 0)}）",
            )
            return
        # 写前复查（冻结：code-review item 7d53e9eacf26；状态漂移：code-review
        # item d931057e6b0d。仿 dispatch/rollback
        # ._rollback_frozen_recheck/_rollback_write_guarded 与 engine 收敛拦截
        # f9e6461bbd96 / 门禁拦截 49044ee6e490「竞争后到者让位」收口）：本复查
        # 与打回写之间隔着 bump_counters 与 _append_fail_history 的文件 I/O
        # （递增/侧车后移到复查之后——code-review item 6cc743d3b07f，放弃路径
        # 不留计数与侧车残留；窗口比 transition 路径更宽）。窗口内并发冻结时
        # frozen 条目的
        # update_spec 只剥 status 键——error 覆盖与 implementer_run/tester_run
        # 锚点清除照常生效，破坏冻结恢复语义；窗口内 spec 被外部推进（人工把
        # bug-found 推进 done 等终态，或并发验证收工转 verified）时，盲写会把
        # 合法状态拉回 implementing。发现冻结即放弃打回（下方 tasks.md 修复段
        # 注入与重派一并跳过），冻结现场保留待人工解冻；状态漂移出可打回态
        # （bug-found/implemented，implementing=上轮已重置的滞后重放，幂等放行）
        # 同样放弃打回，bug-found 事件留待后续周期重评兜底。
        # 写前复查三查收编 _prewrite_guard 单点（code-review item
        # 00a00a7b1b3d），本打回点仅保留放弃文案。
        inplace_ok, _ = self._prewrite_guard(
            spec_name,
            giveup_label="原地打回放弃",
            compete_label="原地打回竞争后到者",
            action="放弃 implementing 重置写与重派",
        )
        if not inplace_ok:
            return

        # ── 冻结前定向修复分流（evo-fix-fastlane-items-dispatch 2.1/2.3）────
        # 升级闸门冻结预算递增前，对「失败场景数 ≤3 且 judge 根因行级定位」
        # 且本失败事件未经 minor-defect fastlane 承接派发处置的 product-bug
        # 形态，先派一轮 fastlane 定向修复（code-fix items 转单）+ 子集重验：
        # 收敛即本事件就地收口（不递增 _verify_fail_rounds，verified 收口按
        # VERIFIED_RESET_FIELDS 清零计数）；仍失败沿既有路径继续——下方
        # bump_counters 单点递增语义不变（唯一写点），分流失败不经
        # _bump_fail_streak 记车道 streak（分流不属 minor-defect 承接车道，
        # 见 fastlane.dispatch_pre_freeze_fastlane 记账纪律注释）。
        # 路由互斥（2.3，守卫注释）：与既有 minor-defect 承接互斥由
        # dispatch_pre_freeze_fastlane 内承接互斥守卫落地（承接失败回落记录
        # + 同 failed_id 即不重复派发，同一失败事件只走一条路由）。与在途
        # fix-verify-loop-convergence 的打回闸门互斥：该 SPEC 现为孤儿在途
        # （STATE 无条目不派发，MERGE-NOTES.md 硬依赖），落地后其打回闸门
        # 与本分流同处 bug-found 路由面——其打回闸门命中的失败事件 MUST NOT
        # 再进入本分流（避免双触发/双记账），届时须在同一路由判定点登记其
        # 打回事件标记并复用 dispatch_pre_freeze_fastlane 的互斥守卫扩展。
        try:
            from core.pm_engine.verification.fastlane import (
                dispatch_pre_freeze_fastlane,
            )

            _diversion = dispatch_pre_freeze_fastlane(
                self._pm._verification, spec_name
            )
        except Exception as e:
            # 分流判定/派发异常 ≠ 真实修复失败：fail-open 回既有闸门路径
            # （对齐 pipeline bug-found fastlane 判定异常回落先例），WARNING
            # 留痕；冻结预算递增/冻结/打回语义与引入前完全一致。
            self._pm.logger.warning(
                "pm_engine",
                f"冻结前分流判定/派发异常 '{spec_name}'（回落既有闸门路径）: "
                f"{e!r}",
            )
            _diversion = None
        if _diversion and _diversion.get("converged"):
            # 分流修复 + 子集重验收敛：本失败事件已收口（_apply_verified 与
            # 整轮同一门禁链），不计入冻结预算——对齐「放弃路径不留计数与
            # 侧车残留」纪律（code-review item 6cc743d3b07f）：递增与失败
            # 历史侧车都在分流收敛 return 之后的既有路径，本分支零记账。
            self._pm.logger.info(
                "pm_engine",
                f"冻结前分流收敛 '{spec_name}'：定向修复通过子集重验，"
                f"跳过本轮冻结预算递增（{_diversion.get('reason')}）",
            )
            return

        # 计数递增走锁内原子原语（code-fix dd37a2be6ef6）：原先「read_one 读 →
        # 算 +1 → 并进下方 update_spec 写回」读与写分处两段，与并发写者（admin
        # infra 回拨等）在同一 spec 上时间重叠时，读旧值写回会吞掉对方刚加的
        # 增量。本处是 bug-found 轮 ``_verify_fail_rounds`` 的单一写点
        # （code-review item 96cd9f5a32d2：fastlane 失败记账已收敛到本回落
        # 路径，fastlane._bump_fail_streak 只递增车道私有 FASTLANE_STREAK_
        # FIELD、不再对同字段预记，防 inplace 同轮双计提前触发 MAX_VERIFY_
        # FAIL_ROUNDS 冻结闸门）。改按 bump_counters 写后最新值判阈值；下方
        # 冻结/打回写不再并入该字段。
        # 递增移到第一次写前复查（上方冻结/状态漂移双查）通过之后（code-review
        # item 6cc743d3b07f）：该次复查的放弃路径在递增前 return，不留已递增
        # 计数与本轮 fail_history 条目，与 _judge_cap_frozen 分支「冻结期间
        # 计数不累积」语义对齐。口径澄清（code-review item 6cbc86c86808）：
        # 下方写前二次复查（6d600eb52e86）的放弃路径（并发冻结/状态漂移）发生
        # 在递增与侧车追加之后，按有意取舍保留已递增计数与本轮 fail_history
        # 条目——至多一轮预算偏差（解冻或外部推进后可能提前一轮触发升级闸门），
        # 不做锁内回写：向并发冻结条目再写计数破坏冻结恢复语义；bump_counters
        # 的 CAS 仅是重试前基线复核（防同一增量双计），无按期望值回退的前置
        # 校验，delta=-1 会落在并发写者（admin infra 回拨等）改写后的新基线上；
        # fail_history 侧车亦无弹出原语（仅 append/clear）——回写风险高于一轮
        # 偏差。MAX 上限判定仍紧跟递增、按写后最新值判，判序不变。
        try:
            fail_rounds = self._pm.state_machine.bump_counters(
                spec_name, {"_verify_fail_rounds": 1}
            ).get("_verify_fail_rounds", 0)
        except Exception as werr:
            # 计数递增失败不穿透主链（对齐 adjudication._redispatch_with_retry
            # 同型非阻断口径，code-review item 67f72b4464c1）：WARNING 留痕后
            # 按未达阈值放行（本轮按 0 计），计数缺口由 bug-found recovery
            # 周期重评兜底。
            fail_rounds = 0
            self._pm.logger.warning(
                "pm_engine",
                f"失败轮计数递增失败 '{spec_name}'（非阻断，本轮按 0 计）: "
                f"{type(werr).__name__}: {werr}",
            )

        # ── 失败历史侧车（fix-verdict-retry-misattribution D6 + R3）──
        # 本轮 bug-found 采纳 = 真缺陷失败轮（cause_type=real-bugs），记入侧车供
        # 升级闸门分型与轮间 diff。写盘失败静默降级（分型 unknown，不阻断闸门）。
        # failure_class=product（或 unknown）随 R3 回拨参考台账记入。
        self._pm._append_fail_history(
            spec_name,
            "real-bugs",
            self._pm._failed_scenario_ids(spec_name),
            failure_class=failure_class,
            run_id=run_id,
        )

        # ── 早期介入路由（add-arbiter-blacklist-disposition 6.1）───────
        # 连续 ≥2 轮同失败签名 → 直发 verify_repeat_failure 给 Arbiter
        # 早期调查（不等第 3 轮预算耗尽冻结闸门）。发射 fail-open：异常/
        # 失能/dedup 一律只留日志，打回与冻结闸门主流程零影响（下方既有
        # 冻结→链升级路径逐字节一致——本调用点在其判定之前）。
        if fail_rounds >= VERIFY_REPEAT_FAILURE_MIN_ROUNDS:
            try:
                from core.pm_engine.verification.escalation import (
                    maybe_emit_verify_repeat_failure,
                )

                _emit = maybe_emit_verify_repeat_failure(
                    self._pm._verification,
                    spec_name,
                    fail_rounds,
                    self._pm._failed_scenario_ids(spec_name),
                )
                if _emit == "queued":
                    self._pm.logger.info(
                        "pm_engine",
                        f"早期介入路由已发射 '{spec_name}'（第 {fail_rounds} 轮"
                        f"同签名失败 → Arbiter 早期调查）",
                    )
            except Exception as e:  # noqa: BLE001 — 发射故障不阻断打回主流程
                self._pm.logger.warning(
                    "pm_engine",
                    f"早期介入路由发射失败 '{spec_name}'（不阻断打回主流程）: {e!r}",
                )

        if fail_rounds >= MAX_VERIFY_FAIL_ROUNDS:
            # ── 升级闸门：冻结转人工（freeze_for_human 单一入口）──
            # code-fix 0eda9bae5886：原先裸 update_spec 置 blocked，error 文案
            # 既无 frozen 结构化标记也无 FREEZE_ERROR_PREFIX，blocked_stuck
            # 看门狗的三选一豁免（frozen 字段 / 'frozen:' 前缀 / '用户指令'
            # 子串）全不命中——闸门声称「等待人工裁决」却会被自动派 admin
            # run。改走 freeze_for_human：frozen 与人工升级告警成对落盘，
            # 豁免真正生效。_verify_fail_rounds 已由上方 bump_counters 原子
            # 递增并落盘，不再并入本次写（避免覆盖并发写者的增量）。
            history = self._pm._read_fail_history(spec_name)
            classified = self._classify_fail_history(history)
            # recommended_action 注入验证报告行级根因与裁决指引（evo-fix-
            # fastlane-items-dispatch 2.2），降低人工核对成本；既有结构化
            # 裁决 choices（continue_auto_fix/manual_fixed_reverify/
            # force_advance/abandon，adjudication_choices.py）由告警通道照常
            # 携带，不受本文案影响。
            _recommended_action = self._build_freeze_recommended_action(spec_name)
            # 写前复查（code-review item 8755e13792fc，与下方修复写分支二次
            # 复查同款口径）：本复查与冻结写之间隔着 bump_counters、_append_
            # fail_history、_read_fail_history 与 _build_freeze_recommended_
            # action（读 judge 产物）的文件 I/O，窗口内并发冻结/外部推进
            # （并发验证收工转 verified、人工推进终态）仍可能被盲写拉回
            # blocked+frozen——收敛成果被冻结现场覆盖，人工还要按「连续失败
            # 第 N 轮」的误导文案去解冻。此处重读一次：发现已冻结或状态漂移
            # 出可闸门态即放弃冻结（冻结现场保留待人工解冻 / 让位于外部进度，
            # 缺口留待后续周期重评），把复查与冻结写的间隔收敛到无文件 I/O。
            # 已递增计数与本轮 fail_history 条目按上方既有取舍保留，不做锁内
            # 回写。
            # 写前复查三查收编 _prewrite_guard 单点（code-review item
            # 00a00a7b1b3d），本闸门点仅保留放弃文案。
            escalate_ok, _ = self._prewrite_guard(
                spec_name,
                giveup_label="升级闸门冻结放弃",
                compete_label="升级闸门冻结竞争后到者",
                action="放弃冻结写与升级告警",
            )
            if not escalate_ok:
                return
            # ── 升级冻结前在飞修复互斥检查（evo-add-freeze-inflight-repair-
            # mutex 1.1/1.2）：_prewrite_guard 三查之后、写 frozen 之前（SPEC
            # 位置约束）。impl 车道（bug-found 打回链 impl run）与 code-fix
            # 车道（fastlane run）任一在飞即本扫描周期顺延落地——冻结落地即
            # 经 frozen-terminated 终态链路击杀在飞子进程（2026-12-03
            # expand-help-docs-coverage-ux / 2026-10-29 fenix-prototype 两起
            # 跨日事故根因），顺延把落地让位到在飞修复 run 终态之后；连续
            # 顺延达上限照常落地（防在飞 run 异常长挂使闸门永不落地）。
            inflight, inflight_lane = self._inflight_repair_run_active(spec_name)
            defer_note = ""
            if inflight:
                try:
                    deferred = self._pm.state_machine.bump_counters(
                        spec_name,
                        {ESCALATION_FREEZE_DEFERRED_ROUNDS_FIELD: 1},
                    ).get(ESCALATION_FREEZE_DEFERRED_ROUNDS_FIELD, 0)
                except Exception as derr:
                    # 顺延计数递增失败不穿透冻结闸门（对齐上方 bump_counters
                    # 同型非阻断口径）：WARNING 留痕后本轮按顺延处置（保护
                    # 在飞修复 run 优先——误顺延至多让冻结晚一个周期落地，
                    # 误落地即击杀在飞修复 run）；计数缺口由下一周期重判兜底。
                    deferred = 1
                    self._pm.logger.warning(
                        "pm_engine",
                        f"顺延计数递增失败 '{spec_name}'（非阻断，本轮按顺延"
                        f"处置）: {type(derr).__name__}: {derr}",
                    )
                if deferred < ESCALATION_FREEZE_DEFER_MAX_ROUNDS:
                    # 顺延：本扫描周期不落地冻结，在飞子进程不被击杀。spec 级
                    # 顺延计数已随 bump_counters +1 落盘（dashboard/STATE 可
                    # 观测，1.3），留痕待下周期重判；在飞 run 到达终态（失败/
                    # 超时/成功）后下一周期恢复照常判定。
                    self._pm.logger.warning(
                        "pm_engine",
                        f"升级冻结顺延：'{spec_name}' 检测到在飞修复 run"
                        f"（车道 {inflight_lane}，活子进程树/worktree 判活），"
                        f"本扫描周期不落地冻结、在飞 run 不被击杀，等待终态"
                        f"（连续顺延第 {deferred} 轮/上限 "
                        f"{ESCALATION_FREEZE_DEFER_MAX_ROUNDS}）",
                    )
                    return
                # 连续顺延达上限：照常落地冻结，error 追加「在飞修复等待超限
                # （顺延 N 轮）」（1.2 超限兜底）。落地随冻结写原子清零顺延
                # 计数（下方 extra_updates），「连续」语义不留跨 episode 残留。
                defer_note = (
                    f"在飞修复等待超限（顺延 {deferred} 轮，车道 "
                    f"{inflight_lane}）。"
                )
                self._pm.logger.warning(
                    "pm_engine",
                    f"升级冻结顺延超限：'{spec_name}' 在飞修复 run（车道 "
                    f"{inflight_lane}）连续顺延达 {deferred} 轮仍未终态，"
                    f"本周期照常落地冻结（error 注明等待超限）",
                )
            try:
                frozen_ok = self._pm.state_machine.freeze_for_human(
                    spec_name,
                    error=(
                        f"升级闸门连续失败第 {fail_rounds} 轮，已冻结等待人工裁决。"
                        + defer_note
                        + f"详见 `spec/changes/{spec_name}/verification-report.md`"
                    ),
                    signal_type="verify_fail_escalation",
                    severity="major",
                    description=(
                        f"'{spec_name}' 升级闸门连续失败第 {fail_rounds} 轮，"
                        "已冻结等待人工裁决"
                        + (
                            f"；{defer_note.rstrip('。')}"
                            if defer_note
                            else ""
                        )
                    ),
                    evidence=(
                        f"spec={spec_name}; "
                        + self._format_fail_history_evidence(classified, fail_rounds)
                        + f"; report=spec/changes/{spec_name}/verification-report.md"
                    ),
                    recommended_action=_recommended_action,
                    alert_callback=self._send_human_escalation_alert,
                    # 冻结落地随同一原子写复位顺延计数（正常落地=清残留；
                    # 超限落地=收口「连续」链），防跨 episode 残留污染后续
                    # 连续判定（与 VERIFIED_RESET_FIELDS 唯一归零点并存幂等）。
                    extra_updates={ESCALATION_FREEZE_DEFERRED_ROUNDS_FIELD: 0},
                    # 写前复查与冻结写的间隔被在飞探测 I/O 重新拉开（pgrep
                    # 兜底扫描最坏 30s 预算）——以锁内守卫回调原子化（复用
                    # freeze_for_human 既有 precheck_locked 机制：「复查 →
                    # 冻结写」同一写临界区完成）。回调是三查漂移两查的纯读
                    # 复查（脏值/已冻结/状态迁出可闸门态），不调用
                    # _prewrite_guard：后者持锁内做 read_one 文件 I/O 与落
                    # 日志，违反持锁窗口不含 I/O 约束（state_machine 契约）。
                    precheck_locked=_escalate_freeze_prewrite_fresh,
                )
            except Exception as werr:
                # 冻结写失败不穿透升级闸门（code-review item 67f72b4464c1，
                # 对齐文件内 _inject_verify_fix_task 非阻断口径）：WARNING 留痕
                # 后按未冻结放行（提前 return）——冻结未落地时不清 fail_history
                # （失败证据保留供下轮闸门分型），缺口由 bug-found recovery
                # 周期重评兜底。
                self._pm.logger.warning(
                    "pm_engine",
                    f"升级闸门冻结写失败 '{spec_name}'（非阻断，冻结未落地，"
                    f"fail_history 保留待重评）: {type(werr).__name__}: {werr}",
                )
                return
            if not frozen_ok:
                # 锁内守卫拒绝（探测窗口内并发冻结/状态漂移落盘）：冻结未
                # 落盘、人工告警未发（state_machine 已 WARNING 留痕），让位
                # 于外部进度——fail_history 保留待重评（对齐上方写失败分支
                # 口径，不清侧车）。
                return
            self._pm.logger.error(
                "pm_engine",
                f"升级闸门：'{spec_name}' 升级闸门连续失败第 {fail_rounds} 轮，"
                f"冻结为 blocked，等待人工裁决"
                + (f"（{defer_note.rstrip('。')}）" if defer_note else ""),
            )
            # 失败历史已被本次告警消费，清空侧车避免陈旧记录污染下一链条
            self._pm._clear_fail_history(spec_name)
            return

        # ── 正常打回：重置 implementing + 注入修复任务 ──
        # 计数已由上方 bump_counters 原子递增并落盘，此处不再并入 update_spec
        # （避免覆盖并发写者——如 admin infra 回拨——的增量）。
        repair_fields = {
            "status": "implementing",
            "error": (f"验证失败（原地打回第 {fail_rounds} 轮），重修中"),
        }
        # 写前二次复查（code-review item 6d600eb52e86，与上方写前复查同款双查
        # 口径）：复查与本次写之间隔着 bump_counters、_append_fail_history 与
        # 升级闸门 freeze_for_human 的文件 I/O，窗口内并发冻结/外部推进仍可能
        # 盲写——此处重读一次，把复查与写的间隔收敛到无文件 I/O。
        # 写前二次复查三查收编 _prewrite_guard 单点（code-review item
        # 00a00a7b1b3d），本打回点仅保留放弃文案；latest 快照继续供下方
        # run 锚点剥除判定消费。
        inplace_ok, latest = self._prewrite_guard(
            spec_name,
            giveup_label="原地打回放弃",
            compete_label="原地打回竞争后到者",
            action="放弃 implementing 重置写与重派",
            round_label="写盘前二次复查",
        )
        if not inplace_ok:
            return
        # 对齐下方 legacy 派生分支与 escalation / dispatch/rollback 的重置语义：
        # 打回重置状态时剥除上一轮遗留的 run 锚点，防新轮误挂旧 run
        # （code-review item 12142fc5cbaa）。剥除判定读上方二次复查刚取回的
        # latest 快照而非 :1095 入口处 entry 快照（code-review item
        # 81bc62817df9）：入口快照到本写点之间隔着 dispatch_pre_freeze_fastlane
        # /bump_counters/_append_fail_history 等长 I/O，窗口内并发新轮可推进
        # status 并挂上新的 implementer_run/tester_run——陈旧快照判出的剥除会
        # 误清新锚点；改读 latest 使剥除依据与写点间隔收敛到无中间 I/O
        # （缺键→None 语义与原 entry 快照判定严格等价，剥离动作仍只写入本次
        # 要写回的 repair_fields，不动 STATE 已挂字段本身）。
        if latest.get("implementer_run") is not None:
            repair_fields["implementer_run"] = None
        if latest.get("tester_run") is not None:
            repair_fields["tester_run"] = None
        try:
            self._pm.state_machine.update_spec(spec_name, repair_fields)
        except Exception as werr:
            # 打回状态写失败不穿透主链（code-review item 67f72b4464c1）：
            # WARNING 留痕后放行（提前 return，不发重派——打回未生效时入队
            # 会以错状态出车），缺口由 bug-found recovery 周期重评兜底。
            self._pm.logger.warning(
                "pm_engine",
                f"原地打回状态写失败 '{spec_name}'（非阻断，本轮不发重派）: "
                f"{type(werr).__name__}: {werr}",
            )
            return
        self._pm.logger.warning(
            "pm_engine",
            f"原地打回第 {fail_rounds} 轮：'{spec_name}' 验证失败，"
            f"重置为 implementing 并注入修复任务",
        )
        # 注入 tasks.md「验证修复」段。注入失败不抛穿（对齐下方 _append_project_log
        # 的非阻断口径）：上方 update_spec 已把状态重置为 implementing，with_file_lock
        # 开伴生锁文件抛 OSError 等异常若向上抛穿，会跳过下方 _enqueue 重派，形成
        # 「已重置未重派」缺口、本轮修复调度丢失——WARNING 留痕后继续重派。
        try:
            self._inject_verify_fix_task(spec_name, fail_rounds)
        except Exception as e:
            self._pm.logger.warning(
                "pm_engine",
                f"验证修复段注入失败 '{spec_name}'"
                f"（非阻断，打回已生效，继续重派）: {type(e).__name__}: {e}",
            )
        # PROJECT_LOG 可丢、主链不可断（b21d8f2d8247 同口径）：此时打回已
        # 生效、修复段已注入，写盘失败不得中断下方重派 _enqueue
        try:
            self._pm._append_project_log(
                f"🐛 Bug found in **{spec_name}** → 原地打回第 {fail_rounds} 轮"
            )
        except Exception as e:
            self._pm.logger.warning(
                "pm_engine",
                f"原地打回项目日志失败 '{spec_name}'（非阻断，打回已生效）: {e}",
            )
        # 重派通道按 spec 实现模式选择（与 repair_lane._fallback_after_repair、
        # engine 实现态恢复同口径）：fast-track spec 打回后仍回 fast-track
        # 重派，不硬派 implementer（读侧异常回退 implementer）
        channel = self._repair_channel(spec_name)
        self._pm._enqueue(spec_name, channel)

    def _repair_channel(self, spec_name: str) -> str:
        """重派通道按 spec 实现模式选择（单点收编，code-review item
        bba8eba64da8）：fast-track spec 打回/派生后仍回 fast-track 重派，
        不硬派 implementer；读侧异常回退 implementer。此前该选道块在
        inplace 打回与 legacy 派生两处逐字重复（仅入参不同），新增车道
        字面量须两处扫齐，收编单点防漂移。
        """
        try:
            from core.spec_mode import read_spec_mode

            return (
                "fast-track"
                if read_spec_mode(self._pm.project_root, spec_name) == "fast-track"
                else "implementer"
            )
        except Exception:
            return "implementer"

    def _do_legacy_fix_spec_bug_found(self, spec_name: str):
        """存量 fix-* SPEC 的 legacy 闭环（design D4：自然终态耗尽）。

        保留原有派生逻辑，直至所有存量 fix 链收敛。
        """
        parent_entry = self._pm.state_machine.read_one(spec_name)
        # STATE 坏条目防御（code-review item 5ec56d4389d8，131-137 行同款范式）：
        # read_one 返回非 dict 脏值时无法读 priority 也不判状态——WARNING 留痕
        # 后跳过本轮 legacy 派生（状态未知时不盲目派生），待条目修复后周期
        # 重评，不让 .get 抛 AttributeError 中断 bug-found 主链。
        if not isinstance(parent_entry, dict):
            self._pm.logger.warning(
                "pm_engine",
                f"legacy 派生读得父 SPEC '{spec_name}' 的 STATE 条目非 dict"
                "（脏值）——跳过本轮派生，待条目修复后周期重评",
            )
            return
        raw_prio = parent_entry.get("priority", 5)
        # STATE 坏值容错（code-review item f0514aca33fe）：priority 被人工/外部
        # 改写为 None/非数值时下方 +1 会抛 TypeError 中断 bug-found 主链——
        # 对齐 dispatch/queue._get_spec_priority 的容错口径，非法值回退 5。
        # bool 显式排除（code-review item 5fad69785324，对齐 _family_gate_int
        # 的归一口径）：bool 是 int 子类，误写 true 会被当作 1 参与子 fix
        # 优先级计算（parent_prio+1=2），回退缺省 5。所有非法值（bool/float/
        # str/None）统一 WARNING 留痕（code-review item 637491225c56，对齐
        # _family_gate_int 的归一口径）：priority 被外部改写为非法值后子 fix
        # 优先级从 parent+1 变为固定 5，无留痕则事后排障无线索。
        if isinstance(raw_prio, int) and not isinstance(raw_prio, bool):
            parent_prio = raw_prio
        else:
            self._pm.logger.warning(
                "pm_engine",
                f"STATE priority 非法（应为整数，布尔/小数/非数字均不合法）: "
                f"{raw_prio!r}，回退缺省 5",
            )
            parent_prio = 5

        # 确定本轮 bug 应使用的 fix SPEC 名称
        fix_spec_name = self._resolve_fix_spec_name(spec_name)
        if fix_spec_name is None:
            self._pm.logger.info(
                "pm_engine",
                f"Legacy fix SPEC for '{spec_name}' already in progress — "
                f"skipping duplicate bug-found handling",
            )
            return

        # ── fix 族谱收敛治理（design D4 legacy）──
        # 本轮是否已消费人工豁免位（code-review item ec0c0f2bf16f）：消费点
        # 不能后移到模板落盘成功之后——那样须把「判真」与「消费」拆成两步，
        # 会重新打开 f7a110bfe0b1 已收口的豁免双花窗口（两个并发 bug-found
        # 处置可都探得 True 并各自放行）；闭合它又要求持 .STATE.md.lock 跨
        # _ensure_fix_spec_files 文件 I/O，违背 _mutate_locked「持锁窗口不含
        # I/O」纪律。故维持「先消费后落盘」次序，消费结果带出，零派生的提前
        # 出口（落盘失败/脏条目跳派/状态未知跳派/幂等守卫命中）按
        # _restore_family_waiver 的同款锁内 CAS 回补（见下方各出口分支，
        # code-review item 950f5278ac57）。
        waiver_consumed = False
        if self._pm.state_machine.read_one(fix_spec_name) is None:
            if self._family_gate_blocked(fix_spec_name):
                if self._consume_family_waiver(spec_name):
                    waiver_consumed = True
                    self._pm.logger.warning(
                        "pm_engine",
                        f"family_explosion 人工放行：'{spec_name}' 本轮豁免一次，"
                        f"继续创建 {fix_spec_name}",
                    )
                else:
                    detail = (
                        f"深度={self._fix_prefix_depth(fix_spec_name)}, "
                        f"宽度={self._family_width(fix_spec_name)}"
                    )
                    self._signal_family_explosion(spec_name, fix_spec_name, detail)
                    return
            # 未拦截（本就可创建）不消费豁免位（code-fix 33388af2a264）：waiver
            # 是管理员为后续将被深度/宽度拦截的派生预留的一次性放行额度，在
            # 不需要豁免的平凡创建上白白吃掉，真正被拦的那轮反而无豁免可用。

        existing_fix = self._pm.state_machine.read_one(fix_spec_name)
        # STATE 坏条目防御（code-review item a103a65d2dc2，与
        # _resolve_fix_spec_name 的 48e4948b4a9c / _same_root_siblings 的
        # 18a70e5931b4 / _sibling_repair_active 的 805ef2576e49 同款范式）：
        # read_one 返回非 dict 脏值时无法判状态，WARNING 留痕后提前 return
        # 跳过本轮派生——不让 .get 抛 AttributeError 中断 bug-found 主链，
        # 也不在状态未知时盲目复用/重置（下方 guard_status 等
        # existing_fix 字段读取一并由此覆盖），缺口留待条目修复后的周期重评。
        if existing_fix is not None and not isinstance(existing_fix, dict):
            self._pm.logger.warning(
                "pm_engine",
                f"fix SPEC '{fix_spec_name}' 的 STATE 条目非 dict（脏值），"
                "无法判状态——跳过本轮派生，待条目修复后周期重评",
            )
            # 豁免回补（code-review item 950f5278ac57）：门拦截放行轮的豁免位
            # 已在上方消费，本出口零派生（放行未兑现）——按模板落盘失败分支
            # 同款锁内 CAS 回补，保持「豁免消耗」与「豁免兑现」对齐不变式，
            # 下轮同 spec 进门免再人工放行。
            self._restore_waiver_if_consumed(
                spec_name, waiver_consumed, "脏条目跳派轮放行未兑现"
            )
            return
        guard_status = (existing_fix or {}).get("status", "")
        # 条目存在但 status 缺失/为空（code-review item 2b2325f20fb4）：状态
        # 未知时与上方非 dict 脏条目同款范式、与下方最终重置守卫「取不到
        # status 即让位拒绝写」同口径保守处理——若按「不在在途集」放行空白
        # 模板覆写，会把人工细化过的 proposal.md/tasks.md（已勾选进度与修复
        # 结论）清掉，而随后的重置守卫又拒绝重置，形成「文档被清、调度未
        # 发生」残局。WARNING 留痕后提前 return，待条目修复后周期重评。
        if existing_fix is not None and not guard_status:
            self._pm.logger.warning(
                "pm_engine",
                f"fix SPEC '{fix_spec_name}' 的 STATE 条目 status 缺失/为空"
                "（状态未知）——跳过本轮模板覆写与派生，待条目修复后周期重评",
            )
            # 豁免回补（code-review item 950f5278ac57）：与下方各提前出口
            # 同款锁内 CAS，保持「豁免消耗」与「豁免兑现」对齐不变式。
            self._restore_waiver_if_consumed(
                spec_name, waiver_consumed, "状态未知跳派轮放行未兑现"
            )
            return
        # 模板写入守卫（与下方幂等守卫对齐）：仅当 fix SPEC 不存在或状态属
        # 待重置集时写入模板文件；implementing/implemented 等在途状态的
        # tasks.md 已含勾选进度与修复结论、proposal.md 可能经人工细化，
        # 重写空白模板会丢失这些内容。
        if (
            existing_fix is None
            or guard_status not in _FIX_SPEC_IN_FLIGHT_OR_TERMINAL
        ):
            if not self._ensure_fix_spec_files(fix_spec_name, spec_name):
                # 模板落盘失败不带病派发（code-review item e99a4d0606a0，与
                # spec-review format 打回先例对应）：缺失 proposal.md/tasks.md
                # 的 spec 派给 implementer 必被 format 打回，白烧一轮 run 后
                # 再回 bug-found。此处跳过 add_spec/重置与 _enqueue，提前
                # return（不落尾部「scheduling」项目日志误导审计）；失败经
                # STATE error 留痕供后续周期重评（fix SPEC 尚不存在时无 STATE
                # 条目可挂，仅日志留痕，不预建条目——下轮 bug-found 从头重评）。
                # error 写前冻结复查（域纪律 858-865 同款）：冻结条目的
                # update_spec 只剥 status 键、error 覆写照常生效，会破坏冻结
                # 现场——发现冻结即让位不写。
                self._pm.logger.warning(
                    "pm_engine",
                    f"fix SPEC '{fix_spec_name}' 模板落盘失败——跳过本轮 "
                    "add_spec/重置与入队，待下轮 bug-found 重评",
                )
                if existing_fix is not None:
                    from core.state_machine import FROZEN_FIELD

                    latest_fix = self._pm.state_machine.read_one(fix_spec_name) or {}
                    if not latest_fix.get(FROZEN_FIELD):
                        try:
                            self._pm.state_machine.update_spec(
                                fix_spec_name,
                                {"error": "fix SPEC 模板落盘失败待下轮重试"},
                            )
                        except Exception as werr:
                            # error 留痕写失败不穿透派生链（code-review item
                            # 6555c2015933，对齐下方重置写 67f72b4464c1 收口）：
                            # WARNING 留痕后继续——紧随其后的豁免回补
                            # _restore_waiver_if_consumed 必须照常执行，门拦截
                            # 放行额度不因留痕写失败白烧。
                            self._pm.logger.warning(
                                "pm_engine",
                                f"fix SPEC '{fix_spec_name}' 模板落盘失败的 "
                                f"STATE error 留痕写失败（非阻断）: "
                                f"{type(werr).__name__}: {werr}",
                            )
                # 豁免回补（code-review item ec0c0f2bf16f）：门拦截放行轮的
                # 豁免位已在上方消费，此处提前 return 意味着放行未兑现（fix
                # spec 文件未落地）——按 _consume_family_waiver 同款锁内 CAS
                # 范式回补（_restore_family_waiver），保证「豁免消耗」与
                # 「豁免兑现」对齐，下轮同 spec 进门免再人工放行。回补是消费
                # 的镜像 CAS：仅当前为假时置回 True，窗口内已被人工重新授予
                # （真值）时不覆盖；未被消费的平凡失败轮不回补、仅留痕。
                self._restore_waiver_if_consumed(
                    spec_name, waiver_consumed, "模板落盘失败、本轮放行未兑现"
                )
                if not waiver_consumed:
                    self._pm.logger.info(
                        "pm_engine",
                        f"fix SPEC '{fix_spec_name}' 模板落盘失败（本轮未消耗 "
                        "family_explosion 豁免位，无需回补）",
                    )
                return

        # 重派通道按 spec 实现模式选择（code-review item f8ec6766731f，与上方
        # inplace 打回路径、repair_lane._fallback_after_repair 同口径）：fast-track
        # spec 派生的 fix SPEC 仍走 fast-track 重派，不硬派 implementer（读侧
        # 异常回退 implementer）。原先硬编码 implementer 入队与 _on_spec_ready
        # 内的模式感知入队按 (spec, agent_type) 去重键互不吸收，fast-track
        # fix spec 会双落 fast-track + implementer 两条条目，后者放行后以
        # implementer 车道错派单 run 全包 spec。
        channel = self._repair_channel(fix_spec_name)

        if existing_fix:
            if guard_status in _FIX_SPEC_IN_FLIGHT_OR_TERMINAL:
                self._pm.logger.info(
                    "pm_engine",
                    f"Fix SPEC '{fix_spec_name}' 处于 '{guard_status}' "
                    f"— bug-found 重发幂等守卫：跳过重置，保留状态与 run 字段",
                )
                # 本轮未派生任何调度（不重置、不入队、不新建），与下方冻结/
                # 状态漂移放弃路径同款提前 return 收口：不得落到方法尾部
                # 无条件项目日志，否则「scheduling legacy」所述调度行为实际
                # 未发生，PROJECT_LOG 审计者会被误导（code-review item
                # 33581b8263a3）。
                # 豁免回补（code-review item 950f5278ac57）：门拦截放行轮的
                # 豁免位已消费，而条目系窗口内并发出现且已在途/终态，本轮
                # 零派生（放行未兑现）——按模板落盘失败分支同款锁内 CAS
                # 回补，放行额度不白烧。
                self._restore_waiver_if_consumed(
                    spec_name, waiver_consumed, "幂等守卫跳过轮放行未兑现"
                )
                return
            else:
                self._pm.logger.info(
                    "pm_engine",
                    f"Fix SPEC '{fix_spec_name}' already exists "
                    f"(status={guard_status}) — resetting to ready",
                )
                reset_fields = {
                    "status": "ready",
                    "error": f"Re-triggered from bug found in {spec_name}",
                }
                # 写前复查（code-review item 7d53e9eacf26 冻结 + 22fd9285d92b
                # 状态，与上方 inplace 打回、dispatch/rollback
                # ._rollback_frozen_recheck 及 engine 同源草案收敛拦截的双查
                # 口径同款收口）：existing_fix 快照到此写之间隔着
                # _ensure_fix_spec_files 等文件 I/O，窗口内 fix SPEC 被并发
                # 冻结时 frozen 条目的 update_spec 只剥 status 键——error
                # 覆盖与 run 锚点清除照常生效；窗口内被并发路径重置并被队列
                # 消费转入 implementing/testing（worktree 锁在飞）时，盲写会
                # 把合法进度覆写回 ready 并清空 run 锚点。同一快照先核冻结
                # （发现冻结即放弃重置，_on_spec_ready 与重派一并跳过，冻结
                # 现场保留待人工解冻）再核 status：仅仍处可重置态
                # （drafted/ready/bug-found）才写，状态已漂移即让位于外部
                # 进度，bug-found 事件留待后续周期重评兜底。
                latest_fix = self._pm.state_machine.read_one(fix_spec_name) or {}
                # 冻结判定收编 engine._frozen_state 双判据单源（code-review
                # item b5b47749ecf9）：只查 FROZEN_FIELD 结构化标记漏判 legacy
                # 文本冻结件，判定口径与全仓单源（engine/escalation_chain 的
                # frozen 字段 OR blocked+FREEZE_ERROR_PREFIX 双判据）不一致。
                if self._pm._frozen_state(latest_fix):
                    self._pm.logger.warning(
                        "pm_engine",
                        f"legacy fix 重置放弃：'{fix_spec_name}' 写盘前复查发现"
                        "已冻结——放弃 ready 重置写与重派，冻结现场保留待人工解冻",
                    )
                    # 豁免回补（code-review item 2455a75d7d43）：与上方各提前
                    # 出口同款锁内 CAS，保持「豁免消耗」与「豁免兑现」对齐。
                    self._restore_waiver_if_consumed(
                        spec_name, waiver_consumed, "fix spec 冻结放弃轮放行未兑现"
                    )
                    return
                # 父 SPEC 冻结复查（code-review item 3dfbfbcd22b2，与下方新建
                # 分支 9724e43eef43 的派生前复查同口径，使冻结让位纪律在 derive
                # 主链全覆盖）：滞后 bug-found 事件落在已人工冻结的父 SPEC 上
                # 时，仅查 fix 子 SPEC 自身会照常 ready 重置并入队、派发器照
                # 常对子 fix 出车——人工冻结的「停止自动修复」语义在重置分支
                # 失效。发现冻结即放弃重置写与重派（提前 return，不落尾部
                # 「scheduling」项目日志误导审计），冻结现场保留待人工解冻，
                # bug-found 事件留待解冻后周期重评。
                latest_parent = self._pm.state_machine.read_one(spec_name) or {}
                # 冻结判定收编 engine._frozen_state 双判据单源（code-review
                # item b5b47749ecf9）：此前只查 FROZEN_FIELD 结构化标记，字段化
                # 之前冻结且至今未解冻的存量父 SPEC（仅 blocked+冻结 error）被
                # 判未冻结——滞后 bug-found 事件仍会 ready 重置 fix 子 SPEC 并
                # 入队（本分支后续无父 status 复查兜底），绕过人工冻结。双判据
                # 与 escalation_chain._frozen_state（item a2a461c051d1）同口径。
                if self._pm._frozen_state(latest_parent):
                    self._pm.logger.warning(
                        "pm_engine",
                        f"legacy fix 重置放弃：父 SPEC '{spec_name}' 写盘前复查"
                        "发现已冻结——放弃 fix 子 SPEC ready 重置写与重派，"
                        "冻结现场保留待人工解冻",
                    )
                    # 豁免回补（code-review item 2455a75d7d43）：与上方各提前
                    # 出口同款锁内 CAS，保持「豁免消耗」与「豁免兑现」对齐。
                    self._restore_waiver_if_consumed(
                        spec_name, waiver_consumed, "父 SPEC 冻结放弃轮放行未兑现"
                    )
                    return
                latest_status = latest_fix.get("status")
                if latest_status not in ("drafted", "ready", "bug-found"):
                    self._pm.logger.info(
                        "pm_engine",
                        f"legacy fix 重置竞争后到者：'{fix_spec_name}' 状态已为 "
                        f"'{latest_status}'，让位于外部进度——放弃 ready 重置写"
                        "与重派（缺口留待后续周期重评）",
                    )
                    # 豁免回补（code-review item 2455a75d7d43）：与上方各提前
                    # 出口同款锁内 CAS，保持「豁免消耗」与「豁免兑现」对齐。
                    self._restore_waiver_if_consumed(
                        spec_name, waiver_consumed, "状态漂移放弃轮放行未兑现"
                    )
                    return
                # 对齐 escalation.py / dispatch/rollback.py 的重置语义：status
                # 复位 ready 时剥除上一轮遗留的 run 锚点，防新轮误挂旧 run。
                # 剥除判定读上方写前复查刚取回的 latest_fix 快照而非入口处
                # existing_fix 快照（code-review item 71eb198c1dbd，与原地打回
                # 链 81bc62817df9 同款收口）：入口快照到本写点之间隔着
                # _ensure_fix_spec_files 模板写盘等长 I/O，陈旧快照判出的剥除
                # 会误清窗口内并发新轮挂上的新锚点，漏判则让新锚点在 ready 重置
                # 后残留悬空；改读 latest_fix 使剥除依据与写点间隔收敛（缺键→
                # None 语义与原 existing_fix 快照判定严格等价，剥离动作仍只写
                # 入本次要写回的 reset_fields，不动 STATE 已挂字段本身）。
                if latest_fix.get("implementer_run") is not None:
                    reset_fields["implementer_run"] = None
                if latest_fix.get("tester_run") is not None:
                    reset_fields["tester_run"] = None
                try:
                    self._pm.state_machine.update_spec(fix_spec_name, reset_fields)
                except Exception as werr:
                    # 重置写失败不穿透派生链（code-review item 67f72b4464c1）：
                    # WARNING 留痕后放行（提前 return，不入队、不落尾部
                    # scheduling 项目日志——重置未生效不得误导审计），豁免按
                    # 放行未兑现回补（与上方各提前出口同款），缺口由周期重评兜底。
                    self._pm.logger.warning(
                        "pm_engine",
                        f"legacy fix 重置写失败 '{fix_spec_name}'（非阻断，本轮"
                        f"不入队）: {type(werr).__name__}: {werr}",
                    )
                    self._restore_waiver_if_consumed(
                        spec_name, waiver_consumed, "重置写失败轮放行未兑现"
                    )
                    return
                self._pm._on_spec_ready(fix_spec_name)
                # 入队收敛（code-review item 5e687a6085a1）：仅在实际发生重置/
                # 新建的分支入队——幂等守卫跳过重置的 spec（implemented/blocked
                # 等在途或终态）不在 _queue_entry_ready 的 implementer 放行口径
                # （ready/implementing）内，无条件入队只会留下每轮扫描被跳过却
                # 不淘汰的永久滞留条目，还违背守卫「不动该 spec」的裁定。
                self._pm._enqueue(fix_spec_name, channel)
        else:
            # 写前冻结复查（code-review item 9724e43eef43，对齐上方 legacy fix
            # 重置 1294-1301 与守卫一 858-865 的写前冻结复查同款口径，使冻结
            # 让位纪律在 derive 主链全覆盖）：滞后 bug-found 事件（implementing
            # =滞后重放形态，STATE 条目注释自证）落在已人工冻结的父 SPEC 上
            # 时，盲派仍会自动新建 fix 子 SPEC 并入队——人工冻结的「停止自动
            # 修复」语义在该分支失效。发现冻结即放弃派生与入队（提前 return，
            # 不落尾部「scheduling」项目日志误导审计），冻结现场保留待人工
            # 解冻，bug-found 事件留待解冻后周期重评。
            latest_parent = self._pm.state_machine.read_one(spec_name) or {}
            # 冻结判定收编 engine._frozen_state 双判据单源（code-review item
            # b5b47749ecf9，同上方重置分支父 SPEC 复查口径）：只查 FROZEN_FIELD
            # 结构化标记漏判 legacy 文本冻结件（status=blocked 且 error 以
            # FREEZE_ERROR_PREFIX 开头）——存量冻结父 SPEC 的滞后 bug-found
            # 事件仍会新建 fix 子 SPEC 并入队、派发器对子 SPEC 正常放行，
            # 绕过人工冻结的「停止自动修复」语义。
            if self._pm._frozen_state(latest_parent):
                self._pm.logger.warning(
                    "pm_engine",
                    f"legacy 派生放弃：'{spec_name}' 写盘前复查发现已冻结"
                    "——放弃 fix 子 SPEC 新建与入队，冻结现场保留待人工解冻",
                )
                # 豁免回补（code-review item 2455a75d7d43）：新建分支是门拦截
                # 放行轮的常态路径（fix spec 尚不存在时才评估门拦截），冻结
                # 窗口内命中即豁免已消费、fix spec 未创建——与上方各提前出口
                # 同款锁内 CAS 回补，保持「豁免消耗」与「豁免兑现」对齐。
                self._restore_waiver_if_consumed(
                    spec_name, waiver_consumed, "父 SPEC 冻结放弃轮放行未兑现"
                )
                return
            try:
                self._pm.state_machine.add_spec(
                    fix_spec_name,
                    {
                        "status": "ready",
                        "priority": min(parent_prio + 1, 10),
                        "branch": None,
                        "error": f"Auto-created from bug found in {spec_name}",
                    },
                )
            except Exception as werr:
                # 新建写失败不穿透派生链（code-review item 67f72b4464c1）：
                # WARNING 留痕后放行（提前 return，不入队、不落尾部 scheduling
                # 项目日志——派生未生效不得误导审计），豁免按放行未兑现回补
                # （与上方各提前出口同款），缺口由周期重评兜底。
                self._pm.logger.warning(
                    "pm_engine",
                    f"legacy fix 新建写失败 '{fix_spec_name}'（非阻断，本轮"
                    f"不入队）: {type(werr).__name__}: {werr}",
                )
                self._restore_waiver_if_consumed(
                    spec_name, waiver_consumed, "新建写失败轮放行未兑现"
                )
                return
            self._pm.logger.info("pm_engine", f"Created fix SPEC: {fix_spec_name}")
            # 新建分支入队（同上，code-review item 5e687a6085a1）
            self._pm._enqueue(fix_spec_name, channel)

        # PROJECT_LOG 可丢、主链不可断（b21d8f2d8247 同口径）：写盘失败不得
        # 抛穿 bug-found 处理链
        try:
            self._pm._append_project_log(
                f"🐛 Bug found in **{spec_name}** → scheduling legacy **{fix_spec_name}**"
            )
        except Exception as e:
            self._pm.logger.warning(
                "pm_engine",
                f"legacy 派生项目日志失败 '{spec_name}'（非阻断，派生已生效）: {e}",
            )

    def _read_prev_impl_conclusions(self, spec_name: str) -> str:
        """读取上一轮 implementer 的收工结论，作为修复段的「上轮实现结论」小节。

        背景（fast-track 复盘，2026-09-02）：verify-repair 每轮的 implementer
        都要花 30+ 分钟从源码重新推导上轮已查明的结论（验证测的是哪个 dist、
        失败是场景缺陷还是产品 bug 等）——根目录 result 的 summary 是唯一载体，
        却从未传给下一轮。无记忆传递的重派是重复烧钱的固定根因
        （fix-startup-double-dispatch 处置：38% 纯重复）。

        主树 .fenix/.fenix-run-result.json 是跨 spec 共享文件：spec 字段不匹配
        （并发派发的其它 spec 的结果）时不注入，防跨 spec 污染。命中时同时
        持久化 per-spec 副本到 .fenix/verify-progress/<spec>/prev-impl-result.json
        （根文件会被后续 run 覆盖，副本供人工与后续轮次回溯）。
        """
        result_path = self._pm.project_root / ".fenix" / ".fenix-run-result.json"
        try:
            data = json.loads(result_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        if isinstance(data, dict) and data.get("spec") == spec_name:
            try:
                snap_dir = (
                    self._pm.project_root / ".fenix" / "verify-progress" / spec_name
                )
                snap_dir.mkdir(parents=True, exist_ok=True)
                # 原子写（tempfile + fsync + os.replace，落实 engine.py:1908
                # 注释声称的「同款手法」——prev-impl-result.json 供人工与后续轮次
                # 回溯，进程中断不得留截断 JSON）
                fd, tmp_name = tempfile.mkstemp(
                    prefix=".prev-impl-result.",
                    suffix=".tmp",
                    dir=str(snap_dir),
                )
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as f:
                        f.write(json.dumps(data, ensure_ascii=False, indent=2))
                        f.flush()
                        os.fsync(f.fileno())
                    os.replace(tmp_name, str(snap_dir / "prev-impl-result.json"))
                finally:
                    if os.path.exists(tmp_name):
                        try:
                            os.unlink(tmp_name)
                        except OSError:
                            pass
            except OSError:
                pass
        else:
            # 根文件缺失/被并发 spec 覆盖时回退读 per-spec 副本（code-review
            # item 1c6e6ec4620d）：副本的写入条件即根文件 spec 匹配本 spec
            # （stamp 已等于本 spec），回读无跨 spec 污染；副本已是持久化
            # 快照，回读时不再重写。
            snap_path = (
                self._pm.project_root / ".fenix" / "verify-progress"
                / spec_name / "prev-impl-result.json"
            )
            try:
                data = json.loads(snap_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return ""
            if not isinstance(data, dict) or data.get("spec") != spec_name:
                return ""
        summary = str(data.get("summary") or "").strip()[:800]
        findings = data.get("findings") or []
        # findings 形状守卫（code-review item 29af31a59dfa）：根文件跨 spec/
        # 跨车道共享，findings 为非 list 真值（dict/int 等）时下方 findings[:5]
        # 抛 TypeError 穿透 _inject_verify_fix_task 打断 bug-found 打回主链
        # （此时状态已重置 implementing、修复段未注入、重派未入队）——非 list
        # 按空清单降级，与 _same_root_siblings 的 STATE 坏条目防御
        # （item 18a70e5931b4）及 runs._parse_run_metric_stream 非 dict 行
        # 降级口径同族对齐。
        if not isinstance(findings, list):
            findings = []
        if not summary and not findings:
            return ""
        lines = ["", "### 上轮实现结论（自动携带，来自上一轮 implementer 收工结论）", ""]
        if summary:
            lines += [summary, ""]
        if findings:
            lines.append("上轮登记的 findings：")
            for f in findings[:5]:
                # 单条截断（code-review item bd0667a83f8d，与 summary[:800]、
                # arbiter 根因行 [:160] 的截断口径拉齐）：agent 产出的超长
                # finding 整行注入会随「## 验证修复」段每轮重写持续膨胀，
                # 撑大任务完成度门禁的解析输入；非 dict 条目走 str 同样截断。
                if isinstance(f, dict):
                    body = (
                        f"{f.get('type', '?')}: {f.get('element', '')}"
                        f" — {f.get('suggestion') or f.get('current', '')}"
                    )
                else:
                    body = str(f)
                lines.append(f"- {body[:200]}" + ("…" if len(body) > 200 else ""))
            lines.append("")
        return "\n".join(lines)

    @staticmethod
    def _sanitize_injected_text(text: str) -> str:
        """净化拼入「## 验证修复」段的自由文本（code-review item 0d8df4cc0e33）。

        上轮实现结论是 agent 自由文本，可能含行首「## 」或 ``` / ~~~ 围栏行，
        而段界探测按「围栏外首个行首二级标题」截断替换区间、按 stripped 后的
        围栏标记开合过滤——不净化则行首「## 」会让下轮段界提前落在结论内部
        （旧段剩余任务清单残留并逐轮堆积）、未闭合围栏让段界永不命中（end 停在
        文件尾，替换区间吞掉该段之后全部文件内容）。危险行统一加「> 」引用前缀
        使其失去行首锚（strip 后也不再以围栏标记开头），内容保留可读；判定谓词
        与段界探测逐字对齐（原始行「## 」前缀、stripped 后 ``` / ~~~ 前缀）。
        """
        if not text:
            return text
        safe_lines = []
        for line in text.splitlines(keepends=True):
            stripped = line.strip()
            if (
                line.startswith("## ")
                or stripped.startswith("```")
                or stripped.startswith("~~~")
            ):
                line = "> " + line
            safe_lines.append(line)
        return "".join(safe_lines)

    def _inject_verify_fix_task(self, spec_name: str, fail_rounds: int):
        """在父 SPEC 的 tasks.md 末尾追加/更新「## 验证修复」任务段。

        - 首次失败：追加新段
        - 后续失败：更新段内轮数注记
        MUST NOT 改写既有任务与勾选状态（design D3）。
        """
        tasks_path = self._pm.project_root / "spec" / "changes" / spec_name / "tasks.md"
        if not tasks_path.exists():
            self._pm.logger.warning(
                "pm_engine",
                f"tasks.md 不存在，跳过验证修复段注入：{spec_name}",
            )
            return

        # 读-改-写整段收进 fs_utils.with_file_lock（code-review item
        # da9c7fe7143f，与 todo.md 写方 arbiter._note_gap_todo 同款锁原语）：
        # 此前从 read_text 到 os.replace 横跨读产物、段界扫描、文本重构多步
        # I/O 且全程不持锁，与 engine._sync_task_progress（mkstemp+replace
        # 全文件回写勾选进度）并发时整文件快照互相覆盖——勾选进度或验证修复
        # 段丢失，_task_completion_blocker 会把丢失判为永久缺口阻断
        # verified→done。锁文件为 tasks.md 同目录伴生 ``.tasks.md.lock``
        # （``.<name>.lock`` 布局由 with_file_lock 单点维护），引擎侧
        # _sync_task_progress 的同锁收口对齐后即共用同一把锁；锁内不得再取
        # 同一把锁（with_file_lock 契约），_read_prev_impl_conclusions 的
        # verify-progress 快照侧车写点不在同一锁文件上，无自阻塞风险。
        from core.fs_utils import with_file_lock  # noqa: PLC0415 —— 与 todo.md 写方共用同一锁原语

        injected = False
        m = None

        def _do() -> None:
            nonlocal injected, m

            try:
                text = tasks_path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as e:
                self._pm.logger.warning(
                    "pm_engine",
                    f"tasks.md 读取失败，跳过验证修复段注入：{spec_name}: {e}",
                )
                return

            report_path = f"spec/changes/{spec_name}/verification-report.md"
            # fix-fake-failure-first：第一步强制复核失败场景有效性——验证场景自身
            # 的断言缺陷（英文状态字面量 vs 产品中文渲染、不存在选择器等）曾被当作
            # 产品 Bug 触发整条修复链（3 轮实现 5.24h 修一个不存在的 bug）。
            # prev 是 agent 自由文本，拼入段前先净化（行首「## 」/围栏标记加引用
            # 前缀），防下方段界扫描被注入文本内部的伪段界/未闭合围栏带偏
            # （code-review item 0d8df4cc0e33）。
            prev = self._sanitize_injected_text(self._read_prev_impl_conclusions(spec_name))
            # 随单附指纹（evo-add-repair-claim-fingerprint-gate 1.1）：读 STATE
            # 派单指纹注入修复段（实现者申报自检与受理门双向对表）；仅在有
            # 基线时注入义务两行，无基线零注入（既有修复段版式零变化）。
            # 指纹读取失败不阻断注入（_repair_claim_fingerprint_section 同款
            # fail-open）：import/读取异常以无基线呈现（零注入义务两行），
            # 不得抛穿 _do 中断验证修复段写入与下方 _enqueue 重派主链。
            _fp_detail = {}
            try:
                from core.pm_engine.verification.repair_claim_gate import (
                    dispatch_fingerprint_detail,
                )

                _fp_detail = dispatch_fingerprint_detail(
                    self._pm.state_machine, spec_name
                )
            except Exception as e:  # noqa: BLE001 — 指纹读取失败不阻断注入
                self._pm.logger.warning(
                    "pm_engine",
                    f"验证修复段派单指纹读取失败 '{spec_name}'"
                    f"（以无基线呈现，不阻断）: {type(e).__name__}: {e}",
                )
            _fp_lines = ""
            if _fp_detail.get("repair_fingerprint"):
                _fp_lines = (
                    f"- 派单失败指纹（受理比对基线）："
                    f"{_fp_detail['repair_fingerprint_brief']}\n"
                    f"- 修复申报探针义务（judge-repair-claim-gate）：product 修复申报前"
                    f"MUST 对被修场景做最小真机探针（针对修复后产物——重建/重载后实例"
                    f"或构建，不得对未加载修复的旧实例取证），并按 .fenix-run-result.json "
                    f"`verification.repair_probe` 字段（scenario_id/fingerprint/"
                    f"matches_dispatch）附探针签名与上述派单指纹的一致性标注；"
                    f"探针复现派单指纹不得申报成功（受理指纹门将拒收）\n"
                )
            section = (
                f"\n\n## 验证修复（原地打回第 {fail_rounds} 轮）\n"
                f"{prev}"
                f"\n- [ ] 先复核失败有效性：逐条核对 `{report_path}` 中失败场景的期望断言"
                f"（状态字面量/选择器/前置数据）与产品实际行为是否相符——"
                f"断言与产品不符属场景缺陷，修场景文件；确属产品行为不符才修产品代码\n"
                f"- [ ] 按复核结论修复：场景缺陷改场景文件，真实产品 Bug 改产品代码\n"
                f"- [ ] 修复后重跑验证确认通过\n"
                f"{_fp_lines}"
            )

            # 段界起点围栏感知（code-review item ba8419bf22ef）：与下方终点扫描
            # 口径对齐——tasks.md 代码围栏示例内可能出现行首「## 验证修复」行，
            # 裸 search 会让起点落入围栏内部，替换区间从围栏中段拼接破坏围栏
            # 结构与后续版式。逐行跟踪 ``` / ~~~ 围栏开合（判定谓词与终点扫描
            # 逐字对齐），仅取围栏外的首个命中。
            m = None
            m_start = 0
            m_end = 0
            fence_char = ""
            fence_len = 0
            offset = 0
            for line in text.splitlines(keepends=True):
                body = line.strip()
                if fence_char:
                    # 闭栏：同字符、长度不小于开栏的裸标记行（不得带 info 串）
                    if body and set(body) == {fence_char} and len(body) >= fence_len:
                        fence_char = ""
                elif body.startswith("```") or body.startswith("~~~"):
                    fence_char = body[0]
                    fence_len = len(body) - len(body.lstrip(body[0]))
                elif line.startswith("## "):
                    lm = self._pm._VERIFY_FIX_SECTION_RE.match(line)
                    if lm:
                        m = lm
                        m_start = offset
                        m_end = offset + lm.end()
                        break
                offset += len(line)
            if m:
                # 已有验证修复段：替换为新轮数版本
                # 找到段的起始位置（含前一个 \n\n），到段尾
                start = m_start
                # 向前找到段落分隔
                while start > 0 and text[start - 1] == "\n":
                    start -= 1
                # 向后找到下一个二级标题或文件末尾。MUST NOT 排除「验」字（item
                # 255393413ec3）：本段内部不含二级标题，「## 验收标准」等以「验」
                # 开头的后续标题也是合法段界——排除会把整段误并入替换区间删掉。
                after = text[m_end:]
                # 段界探测围栏感知（code-review item cb421886ef72）：tasks.md 可能
                # 贴含行首「## 」的代码围栏示例，裸搜 "\n## " 会在围栏内提前截断
                # 替换区间丢内容——逐行跟踪 ``` / ~~~ 围栏开合，仅在围栏外匹配
                # 首个二级标题（保持原「下一个二级标题」命中语义）。
                end = len(text)
                # 行首相对位置从 0 累计，命中时绝对下标 = 切片原点 m_end + 相对
                # 累计值（code-review item 3e3b67e58122）：end 供 text[end:] 按
                # 绝对下标切片，若漏加 m_end（此前误初始化为 m.end()，等于只把
                # 标题行内的匹配相对终点计入），算出的 end 比下一个二级标题的
                # 真实绝对位置少 m_end——text[end:] 落进旧段体内部，旧段尾部
                # （含旧轮任务行）残留在新段与后续标题之间，会被
                # _task_completion_blocker 判为永久缺口阻断 verified→done。
                offset = 0
                fence_char = ""
                fence_len = 0
                for line in after.splitlines(keepends=True):
                    body = line.strip()
                    if fence_char:
                        # 闭栏：同字符、长度不小于开栏的裸标记行（不得带 info 串）
                        if body and set(body) == {fence_char} and len(body) >= fence_len:
                            fence_char = ""
                    elif body.startswith("```") or body.startswith("~~~"):
                        fence_char = body[0]
                        fence_len = len(body) - len(body.lstrip(body[0]))
                    elif line.startswith("## "):
                        end = m_end + offset
                        break
                    offset += len(line)
                # 行首锚保持（item a25d95843de3）：start 已回退吃掉段前全部换行、
                # section.strip() 又剥掉新段自带的前导换行，直接拼接会把「## 验证修复」
                # 标题粘在上一行行尾，下一轮 ^## 验证修复 MULTILINE 失配走追加分支、
                # 修复段重复堆积。此处补回段落分隔（与追加分支 \n\n 形态一致）；
                # start==0（段落在文件头）时不补，避免文件首出现多余空行。
                sep = "\n\n" if start > 0 else ""
                # 段尾同样回补空行分隔（code-review item ecc1436a1615）：end 落在
                # 下一个二级标题行首，原区间内标题前的空行被一并吞掉，段尾只补
                # 单 \n 会让修复段与后续标题贴合成单换行相接、tasks.md 版式逐轮
                # 退化——与段前 sep 的 \n\n 形态对称。end 抵文件末尾（段后无
                # 后续标题）时不补，避免文件尾堆积空行。
                sep_tail = "\n\n" if end < len(text) else "\n"
                new_text = text[:start] + sep + section.strip() + sep_tail + text[end:]
            else:
                # 无现有段：追加到末尾
                new_text = text.rstrip("\n") + section

            # 原子写（tempfile + fsync + os.replace，对齐 engine._sync_task_progress
            # 同款手法——tasks.md 是任务完成度门禁（_task_completion_blocker 经
            # parse_tasks_md 读取）的关键输入，中途崩溃/磁盘满不得留截断文件）
            try:
                fd, tmp_name = tempfile.mkstemp(
                    prefix=f".tasks.{spec_name}.",
                    suffix=".tmp",
                    dir=str(tasks_path.parent),
                )
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as f:
                        f.write(new_text)
                        f.flush()
                        os.fsync(f.fileno())
                    os.replace(tmp_name, str(tasks_path))
                finally:
                    if os.path.exists(tmp_name):
                        try:
                            os.unlink(tmp_name)
                        except OSError:
                            pass
            except OSError as e:
                self._pm.logger.warning(
                    "pm_engine",
                    f"验证修复段写入 tasks.md 失败：{spec_name}: {e}",
                )
                return
            injected = True

        with_file_lock(tasks_path, _do)
        if injected:
            self._pm.logger.info(
                "pm_engine",
                f"验证修复段已{'更新' if m else '注入'}：{spec_name}（原地打回第 {fail_rounds} 轮）",
            )

    def _send_human_escalation_alert(
        self,
        spec_name: str,
        signal_type: str,
        severity: str,
        description: str,
        evidence: str,
        recommended_action: str,
        trigger: Optional[dict] = None,
        facts: Optional[dict] = None,
        chain_context: Optional[dict] = None,
    ) -> bool:
        """发送 human-escalation-alerts 告警（escalation 种类）写入 admin store。

        add-alert-auto-resolve D2：条目附带结构化触发条件（trigger 字段，含
        type/spec/condition），供闭环判定直接消费、无需解析自然语言 description。
        trigger 缺省时按 signal_type 从闭环枚举推导（接入点集中在此一处）；
        未接入枚举的 signal_type 不写 trigger、永不自动闭环（保守默认）。
        facts 为可选结构化增强参数位（发射点内存中独有、事后难重建的信息如
        judge 派发台账）——consolidate-alerts-to-ops-page 1.2 叙事生成链退役
        后仅作链头派发 payload 主体键载体（见下），不参与 trigger/choices
        既有落盘形态。主体级签名接线（code-review item 552832619d22）：
        spec=null（global）信号入链时 facts 兼作链 payload 主体键载体——
        链签名按 escalation_chain._SUBJECT_KEY_PRIORITY 词表从中提取主体
        键（如蒸馏欠账归档名/triage 场景集指纹），未供给时按契约退化类型级。

        降噪分级（2026-09-01 用户决策）：仅 critical/major 进人工待处理队列；
        warning/minor 写入即标记 handled，只留历史记录不弹横幅。

        add-escalation-chain-admin-arbiter 1.3 咽喉改道：升级边信号默认入
        处置链（Admin→Arbiter→人工）而非直接落人工队列——链接单（queued/
        deduped）时**零落盘零推送**直接返回，人工队列只收链终点上升件。
        链级失能（arbiter.enabled=false/装配缺席）或黑名单命中时退回既有
        落盘路径（降噪分级原样保留——「降级态保留原降噪」）。chain_context
        非空 = 本调用来自链终点（EscalationChain._endpoint_escalate）：防自
        环不再入链，直接落盘并把全链痕迹（Admin 尝试痕/台账回链/链 run_id
        关联键）并入条目 ``chain`` 字段；落库后不再回派 Arbiter 车道
        （escalation-endpoint-loop-suppression 1.1 直派段自环守卫）。

        返回值契约（code-review item 1666ff7c7329）：True=告警本体已落盘
        （store.append 成功）；False=未落人工队列（store 拒写、信号已入处置
        链零落盘、或写入异常被外层兜底吞掉）。既有调用方均不消费该返回值
        （行为不变）；链终点调用方（EscalationChain._endpoint_escalate）据此
        区分台账措辞——False 时 MUST NOT 报「已上升人工」假成功。
        """
        from core.admin_store import AdminStore, ESCALATION, severity_needs_human
        from core.alert_lifecycle import build_trigger

        # 落盘事实锚点（item 1666ff7c7329）：append 成功即置 True——后续
        # 降噪标记/直派段异常不改写已落盘事实，出口按 landed 如实回传
        landed = False
        try:
            # ── 链头派发（在告警落盘之前：链接单即零人工痕迹）────────────
            if chain_context is None:
                try:
                    from core.pm_engine.escalation_chain import get_chain

                    chain = get_chain(
                        self._pm.project_root, self._pm.logger, pm=self._pm
                    )
                except Exception as e:
                    self._pm.logger.warning(
                        "pm_engine", f"处置链派发判定异常（回落既有落盘路径）: {e}"
                    )
                    chain = None
                if chain is not None:
                    # 主体键 payload 组装（code-review item 552832619d22）：
                    # spec=null 信号的链签名按契约含主体键（escalation-chain
                    # 知识页「同一个问题」语义），但本咽喉此前恒不传 payload
                    # ——global 信号恒退化类型级，主体级签名/配额在生产入口
                    # 不可达。spec 绑定信号走 spec 级签名、payload 不参与，
                    # 故仅 global 信号组装：既有结构化增强参数 facts 即发射
                    # 点的结构化素材参数位，透传为 payload 后发射点按
                    # _SUBJECT_KEY_PRIORITY 词表供给主体键即获主体级签名；
                    # 未供给时按契约退化类型级（当前发射点均不传 facts，
                    # payload=None，入链调用形态与既有逐字节一致）。
                    chain_payload: Optional[dict] = None
                    if (
                        not str(spec_name or "").strip()
                        or str(spec_name) == "global"
                    ) and isinstance(facts, dict) and facts:
                        chain_payload = dict(facts)
                    try:
                        disposition = chain.submit_entry(
                            spec=str(spec_name or "global"),
                            signal_type=str(signal_type or ""),
                            severity=str(severity or "major"),
                            description=str(description or ""),
                            evidence=str(evidence or ""),
                            recommended_action=str(recommended_action or ""),
                            trigger=trigger,
                            payload=chain_payload,
                            source="escalation-alert",
                        )
                    except RuntimeError as e:
                        # 队列满显式报错（MUST NOT 报假成功）：回落既有落盘
                        # 路径——告警本体落盘 + 让位判定照常
                        self._pm.logger.warning(
                            "pm_engine",
                            f"处置链触发登记失败（回落既有落盘路径）: {e}",
                        )
                    except Exception as e:
                        # 非 RuntimeError 异常（链签名即时 import 失败、
                        # _ensure_worker 回滚 re-raise 等，item 86a673123955）：
                        # 与 get_chain 装配异常同款 fallback——WARNING 留痕后
                        # 继续既有落盘路径；否则异常穿到函数尾部外层兜底被
                        # 误记为「Failed to send escalation alert」，升级告警
                        # 零落盘零 pending，仅剩一条滚动 error 日志
                        self._pm.logger.warning(
                            "pm_engine",
                            f"处置链入链异常（回落既有落盘路径）: {e}",
                        )
                    else:
                        if disposition in ("queued", "deduped"):
                            self._pm.logger.warning(
                                "pm_engine",
                                f"升级信号已入处置链（链内自动化处置，零人工落盘）: "
                                f"{signal_type} for '{spec_name}'（disposition={disposition}）",
                            )
                            # 零人工落盘——按返回值契约如实回 False
                            return False
                        # blacklisted/disabled：落既有路径（降噪分级/让位
                        # 判定按降级语义原样生效）
            store = AdminStore(self._pm.project_root, self._pm.logger)
            if trigger is None:
                trigger = build_trigger(signal_type, spec_name)
            entry = {
                "kind": ESCALATION,
                "signal_type": signal_type,
                "spec": spec_name,
                "severity": severity,
                "description": description,
                "evidence": evidence,
                "recommended_action": recommended_action,
            }
            if trigger:
                entry["trigger"] = trigger
            # 链终点上升件的全链痕迹（add-escalation-chain-admin-arbiter 1.3/
            # 4.1 关联键）：Admin 尝试痕（逐 run 的 run_id/result/error/
            # handoff）、Arbiter 台账回链（ledger ids）、链 run_id 关联键、
            # 配额水位与终点归因——人工读上升件即可还原全链处置史。链未
            # 经过（降级态直落）时无该字段，条目形态与合入前一致。
            if chain_context:
                entry["chain"] = dict(chain_context)
            # add-human-adjudication-choices 2.1-2.5：桶 2 发射点接线（D1「发射点
            # 只引用注册表」+ D2「写告警时快照」）——按 signal_type 从裁决选项
            # 注册表取 choices 并入告警记录。本单点是全部 ESCALATION 告警的
            # 共同写入口（预算耗尽/升级闸门/评审两族/judge 重跑上限/同因重派
            # 熔断/恢复期 human_alert_callback 均汇聚于此），注册表未覆盖的
            # 信号（桶 0 知情/自愈类等）返回空集、不写该字段——MUST NOT 携带。
            try:
                from core.dashboard.data.adjudication_choices import choices_for

                choices = choices_for(signal_type)
                if choices:
                    entry["choices"] = list(choices)
            except Exception as e:
                # choices 快照失败不丢告警本体（code-review item d0d0b681ced4，
                # 对齐 escalation_chain._fallback_write_escalation 同款导入的
                # fail-open 收口）：dashboard 模块加载故障时 WARNING 留痕后
                # 不带 choices 字段继续 store.append 落盘告警本体——链失能/
                # 黑名单/队列满回落等降级态的升级告警对人工不零落盘，链终点
                # 件也不会被 _endpoint_escalate 按 landed=False 误标拒写。
                self._pm.logger.warning(
                    "pm_engine",
                    f"告警 choices 快照失败（缺 choices 字段落盘告警本体）: {e}",
                )
            # consolidate-alerts-to-ops-page 1.2：叙事生成链退役——告警以
            # 机械文案落盘后零后台派发（不再调度任何调查叙事生成；历史侧车
            # 与 arbiter 报告由读侧合并渲染保留）。facts 仅作链头派发 payload
            # 主体键载体（见上方链头派发段），与叙事无涉。
            rec = store.append(entry)
            # code-review item ae509e1816f3：文件损坏留底被下限保护拒写时
            # append 返回 None（core/admin_store.py append 契约，item
            # 2570ca391771：记录未落盘，按未落地处理）——未判空即取 rec["id"]
            # 会抛 TypeError 被外层误记为「Failed to send escalation alert」，
            # 掩盖 store 拒写真实根因（同款写法见 token_budget item
            # 3e202131bd3a）。
            # 留痕后直接 return（code-review item aa232bac32c6）：仅 warning
            # 后继续下走时，链终点日志与 arbiter 直派仍会内插 rec['id'] 抛
            # TypeError，异常落入下方直派段兜底 except 的日志 f-string 又引用
            # rec['id'] 二次抛错，最终被外层兜底误记为发送失败且尾部人可读
            # 汇总被跳过——告警未落盘即不应再走 arbiter 直派与链终点日志。
            if rec is None:
                self._pm.logger.warning(
                    "pm_engine",
                    f"human-escalation-alert 未落盘（store 拒写，按未落地处理）: "
                    f"{signal_type} for '{spec_name}'",
                )
                return False
            else:
                # 告警本体已 append 落盘——后续降噪标记/直派段异常不改写该事实
                landed = True
                if not severity_needs_human(severity):
                    # code-review item 17b8a2696bc8：降噪 handled 标记独立
                    # 隔离——告警本体已 append 成功落盘，mark_handled 失败
                    # （磁盘满/store 文件锁抖动等）若落外层兜底会被误记为
                    # 「Failed to send escalation alert」误导排障方向，且
                    # 按降噪分级（见上方 docstring）本不进人工队列的
                    # warning/minor 条目因缺 handled 标记滞留待处理列表。
                    # 失败仅 WARNING，不与同分支后续 arbiter 直派共用兜底。
                    try:
                        store.mark_handled(rec["id"])
                    except Exception as e:
                        self._pm.logger.warning(
                            "pm_engine",
                            f"降噪 handled 标记写入失败（告警已落盘、"
                            f"降噪标记未写，条目将滞留待处理列表）: "
                            f"{rec['id']}: {e}",
                        )
                # add-arbiter-lane 1.2/5.1 → add-escalation-chain-admin-arbiter
                # 1.3：让位判定方向反转——`yielded_to_arbiter`（本模块 1.1 迁
                # 入，原居 adjudication_narrative.narrative_yielded_to_arbiter
                # ——consolidate-alerts-to-ops-page 随叙事生成链退役迁移，判定
                # 与叙事无关）从「白名单命中让位」改为「非黑名单即链头派发判
                # 定」（链可用 ∧ 非黑名单）。能走到此处的告警必是降级件（链
                # 失能/黑名单/链队列满回落）：链失能与黑名单判定为 False；
                # 链队列满回落时判定为 True，既有 Arbiter 直派作为兜底车道
                # （告警落地后有 alert_id，裁决包/终态化才可原位挂靠）。
                arbiter_lane = None
                try:
                    if yielded_to_arbiter(signal_type, self._pm):
                        from core.pm_engine.arbiter import get_lane

                        arbiter_lane = get_lane(
                            self._pm.project_root, self._pm.logger
                        )
                except Exception as e:
                    self._pm.logger.warning(
                        "pm_engine",
                        f"arbiter 改道判定异常（零后台派发，告警机械字段可裁决）: {e}",
                    )
                # code-review item 46d53e1e5748：直派段独立隔离——走到此处
                # 告警本体 rec 已 append 落盘成功，本段任何失败若冒泡到函数
                # 尾部外层兜底，会被误记为「Failed to send escalation alert」
                # 误导排障方向（排查者会去找落盘失败根因）。失败仅 WARNING
                # 注明告警已落盘，不与告警落盘共用外层兜底文案。
                # consolidate-alerts-to-ops-page 1.2：叙事补叙派发退役——判定
                # 异常/不让位/直派失败一律零后台派发（调查叙事不再生成）。
                dispatched = None
                try:
                    if chain_context:
                        # escalation-endpoint-loop-suppression 1.1：链终点守卫
                        # ——能携 chain_context 走到此处必是链终点上升件
                        # （EscalationChain._endpoint_escalate 调本咽喉），再
                        # 直派 Arbiter 即同证据自环回派（裁决结论原样再调查，
                        # arbiter_rulings 配额成为唯一停止机制）。链终点件语义
                        # 回归「给人类的裁决包」，消费归属人工裁决面
                        # （admin_alerts），零后台补叙、零再提交；链队列满
                        # 回落兜底件（chain_context=None）不受影响照常直派。
                        self._pm.logger.info(
                            "pm_engine",
                            f"链终点件抑制 arbiter 回派（自环守卫，停留人工裁决面）: "
                            f"sig={chain_context.get('signature') or ''} "
                            f"alert={rec['id']} "
                            f"endpoint={chain_context.get('endpoint_kind') or ''}",
                        )
                    elif arbiter_lane is not None:
                        try:
                            dispatched = arbiter_lane.submit_for_alert(
                                self._pm, entry, rec["id"]
                            )
                        except RuntimeError as e:
                            # 排队登记失败显式报错（MUST NOT 报假成功）——
                            # 告警本体已落盘不受影响，零后台派发
                            self._pm.logger.warning(
                                "pm_engine",
                                f"arbiter 触发登记失败（告警已落盘、零后台派发）: {e}",
                            )
                except Exception as e:
                    self._pm.logger.warning(
                        "pm_engine",
                        f"arbiter 直派失败（告警已落盘 "
                        f"id={rec['id']}，告警本体不受影响）: {e}",
                    )
                self._pm.logger.warning(
                    "pm_engine",
                    f"human-escalation-alert: {signal_type} for '{spec_name}'"
                    + (
                        f"（arbiter: {dispatched}）"
                        if dispatched not in (None, "disabled", "excluded")
                        else ""
                    ),
                )
        except Exception as e:
            self._pm.logger.error(
                "pm_engine",
                f"Failed to send escalation alert for '{spec_name}': {e}",
            )
        return landed
