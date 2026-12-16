"""agents/administrator.md（管理员 Agent）提示词契约测试。

锚点只取与措辞无关的稳定 token：占位符、反引号标识符、路径、JSON 键、
choice_id / signal_type 枚举值、命令行、章节主题关键词。覆盖角色、术语、
知识纪律、困境信号输入、工作流程、可做与禁止、验证契约起草、regression 段、
构建产物路径起草、Dashboard 运维、裁决选项消费契约、处置链上下文契约、
复发散件根治、处置记录模板、边界各段。两处围栏块（summary 的 Markdown
模板、处置记录 JSON 模板）逐字锁定并做配对 / 可解析校验；「知识纪律」样板
与 agents/planner-plan.md 同名节逐字一致。提示词重排结构或改写措辞时，本
测试应不修改即通过；只有契约本身变化（字段、枚举、占位符、命令、模板）
才需要改这里。

运行：python -m pytest tests/test_agent_prompt_contract_administrator.py
"""

import json
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

PROMPT_PATH = Path(__file__).resolve().parent.parent / "agents" / "administrator.md"
PLANNER_PLAN_PATH = Path(__file__).resolve().parent.parent / "agents" / "planner-plan.md"

# 框架会填充的占位符（core/agent_runner/prompt_builder.py::_fill_placeholders
# 的 administrator 分支：八个信号 / 路径键 + 处置链拍板面子集键）
KNOWN_PLACEHOLDERS = {
    "{sig_type}", "{sig_spec}", "{severity}", "{description}", "{evidence}",
    "{recommendation}", "{disp_path}", "{dash_script}", "{chain_choices}",
}
# 困境信号六行的固定渲染形态（tests/test_agent_prompt_files.py 同款锁定）
SIGNAL_LINES = (
    "- 类型: {sig_type}",
    "- spec: {sig_spec}",
    "- 严重度: {severity}",
    "- 描述: {description}",
    "- 证据: {evidence}",
    "- 建议处置: {recommendation}",
)
# 处置记录 result 枚举（管理员侧取值；core/agent_runner/maintenance_runs.py
# 的 ADMIN_DISPOSITION_RESULTS 另含框架自写的 failed，不由管理员产出）
RESULT_ENUM = ("resolved", "partially-resolved", "escalated")
# 处置记录 JSON 模板键（core/agent_runner/result_gate.py::AdminDisposition
# 与 maintenance_runs.run_administrator 的解析键，顺序即模板顺序）
DISPOSITION_KEYS = (
    "spec", "problem", "actions_taken", "result", "summary", "escalate",
    "recommended_action", "choice_id", "suggested_choice", "choice_payload",
    "handoff", "handoff_reason", "status_after",
)
# summary 的五个二级标题（顺序固定，缺一不可）
SUMMARY_HEADINGS = (
    "## 问题描述", "## 诊断结论", "## 处置时间线",
    "## 最终结果", "## 对人类的建议",
)
# summary 的 Markdown 模板，围栏内逐字锁定
EXPECTED_SUMMARY_MD = """## 问题描述
先【引用困境报错原文】（关键错误行，保留 spec/run/时间戳等可定位信息，长报错截取关键部分），再一两句话交代现象：哪个 spec、卡在什么状态、影响面。

## 诊断结论
**一句话定性（是/非产品缺陷、根因类别）。** 随后展开：问题是什么、为什么发生、关键证据是什么。

## 处置时间线
1. 动作一（含证据/留痕位置）；2. 动作二；……（按实际顺序编号，每步可核查，禁止遗漏破坏性动作）
   **破坏性动作必须项**：凡破坏性动作（删除/覆盖/状态重置/进程重启/宿主系统级变更，内核模块、dkms、系统包、设备节点等），对应条目**必须**写明**备份目录与回滚计划**（原版本位置+版本+还原步骤）；未先备份即动手属处置违规，须在记录中如实注明并补留痕。

## 最终结果
- spec 状态变化（如 blocked → pushed）
- 验证/测试结果（N/N 通过）
- 留痕位置（commit 号、备份目录等；破坏性动作的备份目录与回滚计划为必填项，不得仅作示例性提及）

## 对人类的建议
无需介入时写明结论与系统性观察；需介入时给出具体可执行的操作。"""
# 处置记录 JSON 模板，围栏内逐字锁定（true/false 为布尔取值说明）
EXPECTED_DISPOSITION_JSON = """  {
    "spec": "{sig_spec}",
    "problem": "与问题描述一致的一句话概括",
    "actions_taken": ["动作1", "动作2"],
    "result": "resolved | partially-resolved | escalated",
    "summary": "按上述模板的 Markdown 叙述全文",
    "escalate": true/false,
    "recommended_action": "若升级，给出人类应做的操作",
    "choice_id": "裁决选项 id（可选键，见「裁决选项消费契约」；escalate=true 时省略）",
    "suggested_choice": "注册表未覆盖时建议新增的选项 id 及 id/label/action 语义描述（可选键）",
    "choice_payload": "载荷型选项的动作载荷（可选键，JSON 字符串；revise_scenario_reverify 必填，完整场景集 {\\"scenarios\\": [...], \\"reason\\": \\"...\\", \\"fixture_files\\": [...]}，经执行器白名单成对写回，**不允许**直接手改场景/夹具文件，见「裁决选项消费契约」规则 5）",
    "handoff": "arbiter（可选键，仅链上派发且判定超范围时写，见「处置链上下文契约」规则 2）",
    "handoff_reason": "转单理由一句话（可选键，与 handoff 成对出现）",
    "status_after": "处置成功且 spec 冻结时的显式解冻目标状态（可选键，链上派发必填，状态机合法值）"
  }"""
# 链上人类拍板专属选项（core/dashboard/data/adjudication_choices.py
# ::ADMIN_CHAIN_EXCLUDED_CHOICE_IDS）
HUMAN_EXCLUSIVE_CHOICE_IDS = (
    "abandon", "force_advance", "freeze_stop_loss", "grant_env_exemption",
    "raise_budget", "revise_reproposal", "skip_review_gate",
    "disable_regression_lane", "waive_regression_missing",
)
# 裁决选项消费契约点名的信号类型示例
CHOICE_SIGNAL_TYPES = (
    "impl_budget_exhausted", "judge_rerun_cap", "verify_fail_escalation",
    "redispatch_loop_detected", "spec-review-rejected", "spec-review-incomplete",
    "token_budget", "build_artifact_paths_missing", "maintree_stray_wip_stale",
)
# 前序清理掉的标签 / 破折号不得回流
FORBIDDEN_TOKENS = (
    "——", "MUST", "（强制）", "铁律", "硬约束", "CRITICAL", "MANDATORY",
    "IMPORTANT",
)
HEADING_LABEL = re.compile(r"（强制）|MUST|铁律|硬约束|CRITICAL|MANDATORY|IMPORTANT")
PLACEHOLDER_RE = re.compile(r"\{[a-z_][a-z0-9_]*\}")


def _load() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


def _fenced_blocks(text: str) -> list:
    """按行扫描围栏，返回各围栏块内容（不含围栏行本身）。"""
    blocks, buf, open_ = [], [], False
    for ln in text.splitlines():
        if ln.strip().startswith("```"):
            if open_:
                blocks.append("\n".join(buf))
                buf = []
            open_ = not open_
            continue
        if open_:
            buf.append(ln)
    return blocks


def _fence_line_count(text: str) -> int:
    return sum(1 for ln in text.splitlines() if ln.strip().startswith("```"))


def _outside_fence_lines(text: str) -> str:
    """去掉围栏块后的正文（标题 / 规则条目统计不受模板内嵌行干扰）。"""
    out, open_ = [], False
    for ln in text.splitlines():
        if ln.strip().startswith("```"):
            open_ = not open_
            continue
        if not open_:
            out.append(ln)
    return "\n".join(out)


def _headings(text: str) -> list:
    """围栏外的标题行（## / ###），含标题层级与文本。"""
    out, open_ = [], False
    for ln in text.splitlines():
        if ln.strip().startswith("```"):
            open_ = not open_
            continue
        if open_:
            continue
        m = re.match(r"^(#{2,3}) (.+)$", ln)
        if m:
            out.append(m.group(2).strip())
    return out


def _section(text: str, title: str) -> str:
    """截取某个二级标题节（起于标题行，止于下一个二级标题）。"""
    body = _outside_fence_lines(text)
    start = body.index(f"## {title}")
    nxt = body.find("\n## ", start + 1)
    return body[start:nxt if nxt != -1 else len(body)]


def _numbered_item(section_text: str, n: int) -> str:
    """取节内第 n 条编号条目（「n. 」起首的行）；缺省报 AssertionError。"""
    for ln in section_text.splitlines():
        if re.match(rf"^{n}\. ", ln):
            return ln
    raise AssertionError(f"节内缺第 {n} 条编号条目")


class _AnchorCase(unittest.TestCase):
    ANCHORS: tuple = ()

    def test_anchors_present(self):
        text = _load()
        for anchor in self.ANCHORS:
            self.assertIn(anchor, text, f"{self.__class__.__name__} 缺锚点: {anchor}")


class TestRole(_AnchorCase):
    """角色：管理员，运维角色，处置 Agent 无法自行脱困的困境。"""

    ANCHORS = (
        "Fenix Administrator Agent",   # 角色名
        "运维角色",
        "{disp_path}",                 # 处置记录写入路径
    )

    def test_first_line_declares_role(self):
        first = _load().splitlines()[0]
        self.assertTrue(first.startswith("你是 "), "首行应以角色声明开头")

    def test_placeholder_set_matches_framework(self):
        """占位符集合与框架填充键一致：无未知键、无缺键（渲染残留告警源）。"""
        found = set(PLACEHOLDER_RE.findall(_load()))
        self.assertEqual(found, KNOWN_PLACEHOLDERS,
                         f"占位符集合漂移: 多出 {sorted(found - KNOWN_PLACEHOLDERS)} "
                         f"缺少 {sorted(KNOWN_PLACEHOLDERS - found)}")


class TestTerms(_AnchorCase):
    """术语：处置 / 处置记录 / 裁决选项 / 处置链 / 转单 / 散件 / 主树。"""

    ANCHORS = (
        "处置记录",
        "裁决选项",
        "处置链",
        "转单",
        "散件",
        "主树",
    )


class TestKnowledgeDiscipline(_AnchorCase):
    """知识纪律：index-first，命中下钻，未命中不全量读，无目录静默跳过。"""

    ANCHORS = (
        "spec/knowledge/index.md",
        "spec/knowledge/domains/<域>/_domain.md",
        "spec/knowledge/",
        "缩短定位链",
        "域知识",
    )

    def test_shared_boilerplate_identical_to_planner_plan(self):
        """共用样板（引导句 + 三条规则）与 planner-plan.md 同名节逐字一致。"""
        pat = re.compile(
            r"## 知识纪律\n\n(接任务后、动手前.*?无额外动作）。)", re.S)

        def boiler(path: Path) -> str:
            m = pat.search(path.read_text(encoding="utf-8"))
            self.assertIsNotNone(m, f"{path.name} 缺「知识纪律」共用样板")
            return m.group(1)

        self.assertEqual(boiler(PROMPT_PATH), boiler(PLANNER_PLAN_PATH),
                         "「知识纪律」共用样板与 planner-plan.md 不一致")


class TestSignalInputs(_AnchorCase):
    """输入：困境信号六行 + 处置链拍板面子集。"""

    ANCHORS = SIGNAL_LINES + ("{chain_choices}", "`chain_choices`")


class TestWorkflow(_AnchorCase):
    """工作流程：只读诊断 → 处置 → 处置记录落盘（初步记录 + 最终记录）。"""

    ANCHORS = (
        "先只读诊断",
        ".fenix/STATE.md",
        "转录",
    )

    def test_disp_path_referenced_for_both_records(self):
        """{disp_path} 至少出现 3 次：术语 / 初步记录 / 最终记录指引。"""
        self.assertGreaterEqual(_load().count("{disp_path}"), 3,
                                "{disp_path} 槽位不足（初步记录 + 最终记录指引）")


class TestPermissions(_AnchorCase):
    """可做：重启请求、git 清理、修改框架代码、发起 SPEC、修复 spec 状态、
    修正验证基础设施、起草验证契约与产物路径配置。"""

    ANCHORS = (
        ".fenix/restart_request",
        "supervisor",
        "spec/changes/",
        "test_scenarios.json",
        "verify_contract_missing",
        ".fenix/verify.yaml",
        "build_artifact_paths_missing",
        ".fenix/config.yaml",
        "has_build_artifacts",
        "build_artifact_paths",
    )


class TestBoundaries(_AnchorCase):
    """边界：只处置不开发、不手改 spec 状态、不写告警文件、无法处置即升级。"""

    ANCHORS = (
        "不实现 SPEC",
        ".fenix/admin_alerts.json",
        "recommended_action",
        "verify_env_blocked",
        "verify_env_inconclusive",
        "StateMachine",
    )


class TestVerifyContractDrafting(_AnchorCase):
    """验证契约起草：临时路径、自证脚本、三段全通、有效契约判定。"""

    ANCHORS = (
        "/tmp/fenix-verify-draft-",
        "load_verify_contract",
        "bin/fenix_verify_contract.py",
        "core/verify_contract.py",
        "[fenix] admin: 起草验证契约",
        "prepare",
        "serve",
        "ready",
        "static",
        "command",
        "escalate=true",
    )


class TestRegressionSection(_AnchorCase):
    """regression 段：JUnit XML 产出、cmd/output、超时缺省、仅补段信号。"""

    ANCHORS = (
        "regression",
        "--junit-xml=.fenix/regression/junit.xml",
        "output: .fenix/regression/junit.xml",
        "jest-junit",
        "timeout_seconds",
        "1800",
        "junit",
        "surefire",
        "verify_regression_missing",
        "使用 AI 生成",
    )


class TestArtifactPathsDrafting(_AnchorCase):
    """构建产物路径起草：探测脚本、同口径校验、路径形态、显式无产物标志。"""

    ANCHORS = (
        "bin/fenix_detect_artifacts.py",
        "validate_build_artifact_paths",
        "[fenix] admin: 起草构建产物路径配置",
        "release-*.zip",
        "dist/",
        "core/dashboard/static/dist/",
        "worktree:",
        "has_build_artifacts: false",
    )


class TestDashboardOps(_AnchorCase):
    """Dashboard 运维：脚本入口、端口、探活、tmux 常驻、注册 / 列表 / 停止。"""

    ANCHORS = (
        "{dash_script}",
        "8787",
        "/api/projects",
        "tmux new-session -d -s fenix-dashboard",
        "env -u CLAUDE_PID",
        "--serve",
        "--add-project",
        "--list-projects",
        "tmux kill-session -t fenix-dashboard",
    )


class TestAdjudicationChoices(_AnchorCase):
    """裁决选项消费契约：注册表权威源、choice_id、载荷路径。"""

    ANCHORS = (
        "ADJUDICATION_CHOICES",
        "core/dashboard/data/adjudication_choices.py",
        "choice_id",
        "force_advance",
        "suggested_choice",
        "abandon",
        "revise_scenario_reverify",
        "choice_payload",
        "_scenarios_full.json",
        "fixture_files",
    ) + CHOICE_SIGNAL_TYPES

    def test_section_heading_exact(self):
        self.assertIn("裁决选项消费契约", _headings(_load()),
                      "须有二级标题「裁决选项消费契约」（模板交叉引用按名指向）")

    def test_payload_rule_is_numbered_five(self):
        """载荷路径规则为该节第 5 条（处置记录模板按「规则 5」引用）。"""
        line = _numbered_item(_section(_load(), "裁决选项消费契约"), 5)
        self.assertIn('"choice_id": "revise_scenario_reverify"', line)


class TestChainContext(_AnchorCase):
    """处置链上下文契约：链上拍板面子集、超范围转单、显式解冻状态。"""

    ANCHORS = (
        "handoff_reason",
        '"handoff": "arbiter"',
        "status_after",
        "Arbiter",
        "admin_monitor",
    ) + HUMAN_EXCLUSIVE_CHOICE_IDS

    def test_section_heading_exact(self):
        self.assertIn("处置链上下文契约", _headings(_load()),
                      "须有二级标题「处置链上下文契约」（模板交叉引用按名指向）")

    def test_handoff_rule_is_numbered_two(self):
        """超范围转单规则为该节第 2 条（处置记录模板按「规则 2」引用）。"""
        line = _numbered_item(_section(_load(), "处置链上下文契约"), 2)
        self.assertIn('"handoff": "arbiter"', line)

    def test_every_human_exclusive_choice_named_in_chain_section(self):
        """人类拍板专属选项在链上拍板面规则里逐个点名（与注册表排除集一致）。"""
        sec = _section(_load(), "处置链上下文契约")
        for cid in HUMAN_EXCLUSIVE_CHOICE_IDS:
            self.assertIn(f"`{cid}`", sec, f"处置链节缺人类专属选项: {cid}")


class TestRecurringStray(_AnchorCase):
    """复发散件根治：untrack_stray_wip（出库 + ignore + 独立提交）。"""

    ANCHORS = (
        "untrack_stray_wip",
        "git rm --cached",
        ".gitignore",
    )


class TestDispositionRecord(unittest.TestCase):
    """处置记录：两处模板（summary Markdown 模板 + JSON 模板）围栏配对、
    逐字锁定、JSON 可解析、交叉引用可解析。"""

    def setUp(self):
        self.text = _load()
        self.fenced = "\n".join(_fenced_blocks(self.text))

    def test_fences_paired(self):
        """围栏行成对（每个开栏都有闭栏），且两处模板都在围栏内。"""
        n = _fence_line_count(self.text)
        self.assertGreaterEqual(n, 2)
        self.assertEqual(n % 2, 0, "围栏行数为奇数（有未闭合围栏）")
        self.assertIn("## 问题描述", self.fenced, "summary Markdown 模板须在围栏内")
        self.assertIn('"status_after"', self.fenced, "处置记录 JSON 模板须在围栏内")

    def test_summary_markdown_template_verbatim(self):
        m = re.search(r"^## 问题描述\n.*?具体可执行的操作。$", self.fenced, re.S | re.M)
        self.assertIsNotNone(m, "围栏内缺 summary Markdown 模板")
        self.assertEqual(m.group(0), EXPECTED_SUMMARY_MD, "summary Markdown 模板被改动")
        pos = [m.group(0).index(h) for h in SUMMARY_HEADINGS]
        self.assertEqual(pos, sorted(pos), "summary 五个二级标题顺序固定")

    def test_disposition_json_template_verbatim_and_parsable(self):
        m = re.search(r'^  \{\n    "spec": "\{sig_spec\}",\n.*?\n  \}$',
                      self.fenced, re.S | re.M)
        self.assertIsNotNone(m, "围栏内缺处置记录 JSON 模板")
        raw = m.group(0)
        self.assertEqual(raw, EXPECTED_DISPOSITION_JSON, "处置记录 JSON 模板被改动")
        # 模板唯一的非 JSON 记法是布尔占位 true/false（escalate 的取值说明）
        self.assertEqual(raw.count("true/false"), 1)
        data = json.loads(raw.replace("true/false", "false"))
        self.assertEqual(tuple(data.keys()), DISPOSITION_KEYS, "处置记录模板键集合 / 顺序漂移")
        self.assertEqual(data["spec"], "{sig_spec}")
        self.assertEqual(data["result"], " | ".join(RESULT_ENUM))
        self.assertTrue(data["handoff"].startswith("arbiter"))
        self.assertIn("revise_scenario_reverify", data["choice_payload"])

    def test_template_cross_references_resolve(self):
        """「见「X」规则 N」指向的节与编号条目必须存在。"""
        heads = _headings(self.text)
        for name, n in re.findall(r"见「([^」]+)」规则 (\d+)", self.text):
            self.assertIn(name, heads, f"交叉引用的节不存在: {name}")
            _numbered_item(_section(self.text, name), int(n))
        for name in re.findall(r"见「([^」]+)」", self.text):
            self.assertIn(name, heads, f"交叉引用的节不存在: {name}")


class TestStyleRegression(unittest.TestCase):
    """措辞纪律回归：前序清理掉的标签 / 破折号不得回流，标题不含标签。"""

    def test_forbidden_tokens_absent(self):
        text = _load()
        for token in FORBIDDEN_TOKENS:
            self.assertNotIn(token, text, f"禁用 token 回流: {token}")

    def test_headings_carry_no_label(self):
        for h in _headings(_load()):
            self.assertIsNone(HEADING_LABEL.search(h), f"标题含标签: {h}")


if __name__ == "__main__":
    unittest.main()
