"""agents/fast-track.md（快车道 Agent）提示词契约测试。

锚点只取与措辞无关的稳定 token：占位符、反引号标识符、路径、JSON 键、
status / verdict / classification 枚举值、章节主题关键词。覆盖角色、
PHASE 1-4、结果文件 JSON 模板、场景集格式、场景 ID 契约、交互契约、
收工守卫、工作目录各段。提示词重排结构或改写措辞时，本测试应不修改
即通过；只有契约本身变化（字段、枚举、占位符、示例路径、阈值、注入段
标题）才需要改这里。

运行：python -m pytest tests/test_agent_prompt_contract_fast_track.py
"""

import json
import re
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

ROOT = Path(__file__).resolve().parent.parent
PROMPT_PATH = ROOT / "agents" / "fast-track.md"

# 框架会填充的占位符（core/agent_runner/prompt_builder.py::_fill_placeholders）
KNOWN_PLACEHOLDERS = {"{spec_name}", "{spec_dir}", "{scenarios_path}", "{progress_path}"}

# 结果文件 .fenix-run-result.json 顶层键
RESULT_TOP_KEYS = ("status", "spec", "mode", "summary", "completed_tasks",
                   "implementation", "verification")
# verification 段的键
VERIFICATION_KEYS = ("scenarios", "verdict", "bugs")
# verification.scenarios[] 条目键
SCENARIO_ENTRY_KEYS = ("scenario_id", "kind", "description", "status",
                       "assertion_results", "screenshots", "evidence",
                       "classification")
# verification.bugs[] 条目键
BUG_ENTRY_KEYS = ("severity", "scenario_ids", "description", "root_cause")
# 场景集（test_scenarios.json）元素键
SCENARIO_SET_KEYS = ("id", "description", "steps", "assertions")

# 枚举（与 core/fast_track_result.py、core/verdict_check.py 的合法值同源）
TOP_STATUS_ENUM = ("success", "partial", "error")
SCENARIO_STATUS_ENUM = ("pass", "fail", "error", "warning", "exempt")
VERDICT_ENUM = ("verified", "bug-found")
CLASSIFICATION_ENUM = ("product-bug", "test-defect", "flaky", "env")
SEVERITY_ENUM = ("critical", "major", "minor")
KIND_ENUM = ("web", "cli", "api")

# 结果文件 JSON 模板块的定位标记与逐字锁定副本（围栏内容 dedent 后逐字相等）
RESULT_BLOCK_MARKER = '"verification"'
RESULT_TEMPLATE_CANONICAL = textwrap.dedent("""\
{
  "status": "success",
  "spec": "{spec_name}",
  "mode": "fast-track",
  "summary": "<简要总结>",
  "completed_tasks": ["1.1", "2.3"],
  "implementation": {"deliverables": ["<交付物相对路径>"]},
  "verification": {
    "scenarios": [
      {
        "scenario_id": "s1",
        "kind": "web | cli | api",
        "description": "场景描述",
        "status": "pass|fail|error|warning|exempt",
        "assertion_results": [{"type": "step", "pass": true, "message": ""}],
        "screenshots": ["/绝对路径/证据截图.png"],
        "evidence": {"failed_assertions": [...]},
        "classification": "product-bug|test-defect|flaky|env"
      }
    ],
    "verdict": "verified|bug-found",
    "bugs": [{"severity": "critical|major|minor", "scenario_ids": [...], "description": "...", "root_cause": "..."}]
  }
}
""")
SCENARIO_SET_BLOCK_MARKER = '"kebab-case-unique-id"'
SCENARIO_SET_TEMPLATE_CANONICAL = textwrap.dedent("""\
[
  {
    "id": "kebab-case-unique-id",
    "description": "<描述>",
    "steps": [
      {"action": "navigate", "value": "https://..."},
      {"action": "click", "target": "[data-testid='add-btn']", "description": "点击添加按钮"}
    ],
    "assertions": [
      {"type": "element_visible", "selector": ".result-item", "label": "新增项可见"},
      {"type": "no_console_error"}
    ]
  }
]
""")

# 模板中以「X」引用的、由框架运行时注入的段落标题（提示词末尾，见 prompt_builder）
INJECTED_HEADINGS_REQUIRED = (
    "任务进度契约",
    "结果文件硬门",
    "场景断言/操作必填字段",
    "非交互契约",
    "工具调用效率",
    "取证深度上限与输出裁剪",
    "长任务前台等待",
)


def _load() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


def _fenced_blocks(text: str) -> list:
    """返回 (info, body) 列表；兼容 ``` / ```json / ``` json 三种开围栏。"""
    blocks = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        m = re.match(r"^\s*```\s*(\w*)\s*$", lines[i])
        if m:
            info = m.group(1)
            body = []
            j = i + 1
            while j < len(lines) and not re.match(r"^\s*```\s*$", lines[j]):
                body.append(lines[j])
                j += 1
            if j >= len(lines):
                break  # 未闭合：由 test_fences_paired 报告
            blocks.append((info, textwrap.dedent("\n".join(body))))
            i = j + 1
        else:
            i += 1
    return blocks


def _json_blocks(text: str) -> list:
    return [body for info, body in _fenced_blocks(text) if info.lower() == "json"]


def _block_containing(text: str, marker: str) -> str:
    for body in _json_blocks(text):
        if marker in body:
            return body
    raise AssertionError(f"缺少含 {marker!r} 的 ```json 模板块")


def _parse_template(body: str):
    """模板里的 [...] 是占位记号，替换成空数组后应能被 json.loads 解析。"""
    return json.loads(body.replace("[...]", "[]"))


def _heading_name(name: str) -> str:
    """去掉标题里的括注：结果文件硬门（实现者收工契约）→ 结果文件硬门。"""
    return re.sub(r"（[^）]*）", "", name).strip()


class _AnchorCase(unittest.TestCase):
    ANCHORS: tuple = ()

    def test_anchors_present(self):
        text = _load()
        for anchor in self.ANCHORS:
            self.assertIn(anchor, text, f"{self.__class__.__name__} 缺锚点: {anchor}")


class TestRole(_AnchorCase):
    """角色：单 run 内实现并验证 SPEC，不改 .fenix/STATE.md。"""

    ANCHORS = (
        "Fenix Fast-Track Agent",   # 角色名
        "{spec_dir}",               # 被实现与验证的 SPEC 目录
        ".fenix/STATE.md",          # 只读边界
        "worktree",                 # 同一 worktree 内完成
    )

    def test_first_line_declares_role(self):
        first = _load().splitlines()[0]
        self.assertTrue(first.startswith("你是 "), "首行应以角色声明开头")

    def test_no_unknown_snake_case_placeholder(self):
        """模板不得引入框架未填充的 {snake_case} 占位符（渲染残留告警源）。"""
        found = set(re.findall(r"\{[a-z_][a-z0-9_]*\}", _load()))
        self.assertEqual(found, KNOWN_PLACEHOLDERS,
                         f"占位符集合变化: 多出 {sorted(found - KNOWN_PLACEHOLDERS)}，"
                         f"缺少 {sorted(KNOWN_PLACEHOLDERS - found)}")


class TestPhase1Implement(_AnchorCase):
    """PHASE 1：读 SPEC、逐任务实现、测试修复、逐任务提交、勾选。"""

    ANCHORS = (
        "PHASE 1",
        "{spec_dir}/proposal.md",
        "{spec_dir}/design.md",
        "{spec_dir}/specs/",         # 规格目录（通配符写法不计）
        "{spec_dir}/tasks.md",
        "`- [ ]`",                    # 未勾选任务标记
        "`- [x]`",                    # 已勾选任务标记
        "[fenix] {spec_name}:",       # 提交信息格式
        "stub",                       # 不得留桩
        "3 轮",                       # 每任务修复轮数上限
    )


class TestPhase2DesignScenarios(_AnchorCase):
    """PHASE 2：写场景集与进度文件初值。"""

    ANCHORS = (
        "PHASE 2",
        "{scenarios_path}",
        "{progress_path}",
        '"total"', '"done"', '"current"',   # 进度文件三键
        '"场景设计"',                        # 进度文件初值
        "{id, description, steps, assertions, ...}",  # 场景集元素字段
    )

    def test_progress_initial_value(self):
        self.assertIn('{"total": N, "done": 0, "current": "场景设计"}', _load())


class TestPhase3ExecuteScenarios(_AnchorCase):
    """PHASE 3：真实环境执行、证据形态、不读图片、DOM 断言。"""

    ANCHORS = (
        "PHASE 3",
        "playwright-cli",
        "serve",                     # web/api 场景需先 serve
        "代码分析",                  # 仅靠代码分析 = 失败
        "DOM snapshot",              # 断言依据
        "截图",                      # web 证据形态
        "命令输出",                  # CLI 证据形态
        "HTTP 响应体",               # API 证据形态
        "无截图属合法形态",          # CLI/API 无截图不扣证据
    )


class TestPhase4Verdict(_AnchorCase):
    """PHASE 4：未通过场景分类与证据、裁决、修复、预算用尽出口。"""

    ANCHORS = (
        "PHASE 4",
        "product-bug", "test-defect", "flaky", "env",   # 分类枚举
        "verified", "bug-found",                          # 裁决枚举
        "failed_assertions", "first_failed_step",         # 结构化证据字段
        "verification.verdict",                           # 预算用尽时的出口字段
        "full",                                           # 升级目标模式
        "同一上下文",                                     # 原地修复
    )

    def test_phase_headings_in_order(self):
        text = _load()
        positions = [text.index(f"PHASE {n}") for n in (1, 2, 3, 4)]
        self.assertEqual(positions, sorted(positions), "PHASE 1-4 标题应按顺序出现")


class TestResultFile(_AnchorCase):
    """结果文件：worktree 根目录 .fenix-run-result.json，顶层 status 三态。"""

    ANCHORS = (
        ".fenix-run-result.json",
        "`completed_tasks`",         # success 时的进度载体
        "`unfinished`",              # partial 时的进度载体
        '"success"', '"partial"', '"error"',   # 顶层 status 三态
        "verify-progress",
    )


class TestResultJsonTemplate(unittest.TestCase):
    """结果文件 JSON 模板：逐字锁定、可解析、键与枚举齐全。"""

    def setUp(self):
        self.text = _load()
        self.block = _block_containing(self.text, RESULT_BLOCK_MARKER)

    def test_template_is_verbatim(self):
        self.assertEqual(self.block, RESULT_TEMPLATE_CANONICAL.rstrip("\n"),
                         "结果文件 JSON 模板被改动（围栏内容必须逐字保留）")

    def test_template_is_parseable(self):
        data = _parse_template(self.block)
        self.assertIsInstance(data, dict)

    def test_top_level_keys(self):
        data = _parse_template(self.block)
        for key in RESULT_TOP_KEYS:
            self.assertIn(key, data, f"结果文件模板缺顶层键: {key}")
        self.assertEqual(data["mode"], "fast-track")
        self.assertEqual(data["status"], TOP_STATUS_ENUM[0])

    def test_verification_keys(self):
        verification = _parse_template(self.block)["verification"]
        for key in VERIFICATION_KEYS:
            self.assertIn(key, verification, f"verification 段缺键: {key}")
        self.assertEqual(verification["verdict"], "|".join(VERDICT_ENUM))

    def test_scenario_entry_keys_and_enums(self):
        entry = _parse_template(self.block)["verification"]["scenarios"][0]
        for key in SCENARIO_ENTRY_KEYS:
            self.assertIn(key, entry, f"场景条目缺键: {key}")
        self.assertEqual(entry["kind"], " | ".join(KIND_ENUM))
        self.assertEqual(entry["status"], "|".join(SCENARIO_STATUS_ENUM))
        self.assertEqual(entry["classification"], "|".join(CLASSIFICATION_ENUM))
        self.assertIn("failed_assertions", entry["evidence"])
        self.assertEqual(entry["assertion_results"][0]["type"], "step")

    def test_bug_entry_keys_and_severity_enum(self):
        bug = _parse_template(self.block)["verification"]["bugs"][0]
        for key in BUG_ENTRY_KEYS:
            self.assertIn(key, bug, f"bugs 条目缺键: {key}")
        self.assertEqual(bug["severity"], "|".join(SEVERITY_ENUM))

    def test_spec_name_placeholder_in_template(self):
        self.assertIn('"spec": "{spec_name}"', self.block)

    def test_screenshots_absolute_path_example(self):
        self.assertIn('"/绝对路径/证据截图.png"', self.block)


class TestScenarioSetSchema(_AnchorCase):
    """场景集格式：注入段承载字段枚举、kind 可声明、禁止 mock 被测端点。"""

    ANCHORS = (
        "场景断言/操作必填字段",          # 注入段名（schema 单源）
        "core/verify_engine/scenarios.py",  # 词表权威源
        '"kind"',
        "mock_api",
        "/api/overview",                # 允许 mock 的辅助接口示例
        "agents/planner-plan.md",       # 三种 kind 的写法出处
    )

    def test_scenario_set_template_is_verbatim(self):
        block = _block_containing(_load(), SCENARIO_SET_BLOCK_MARKER)
        self.assertEqual(block, SCENARIO_SET_TEMPLATE_CANONICAL.rstrip("\n"),
                         "场景集 JSON 模板被改动（围栏内容必须逐字保留）")

    def test_scenario_set_template_is_parseable(self):
        data = json.loads(_block_containing(_load(), SCENARIO_SET_BLOCK_MARKER))
        self.assertIsInstance(data, list)
        entry = data[0]
        for key in SCENARIO_SET_KEYS:
            self.assertIn(key, entry, f"场景集元素缺键: {key}")
        self.assertEqual(entry["steps"][0]["action"], "navigate")
        self.assertEqual(entry["steps"][1]["action"], "click")
        self.assertEqual(entry["assertions"][0]["type"], "element_visible")
        self.assertEqual(entry["assertions"][1]["type"], "no_console_error")
        self.assertIn("data-testid", entry["steps"][1]["target"])


class TestFences(unittest.TestCase):
    """围栏配对：开闭数量相等，JSON 块恰两个。"""

    def test_fences_paired(self):
        fence_lines = [ln for ln in _load().splitlines()
                       if re.match(r"^\s*```", ln)]
        self.assertEqual(len(fence_lines) % 2, 0, "围栏开闭不成对")
        self.assertGreaterEqual(len(fence_lines), 4)

    def test_exactly_two_json_blocks(self):
        self.assertEqual(len(_json_blocks(_load())), 2, "应恰有两个 JSON 模板块")


class TestScenarioIdContract(_AnchorCase):
    """场景 ID 契约：设计集 ⊆ 执行集，逐字一致，缺失打回重派。"""

    ANCHORS = (
        "场景 ID 契约",
        "scenario_id",
        "{scenarios_path}",
        "逐字一致",
        "超集",           # 执行集允许是设计集的超集
        "打回重派",       # 缺失 id 的归宿
    )


class TestInteractionContract(_AnchorCase):
    """交互契约：可交互元素须有 SPEC 定义或声明纯展示，否则登记 findings。"""

    ANCHORS = (
        "pending-interaction",   # findings 条目类型
        '"findings"',
        '"element"', '"current"', '"suggestion"',   # 条目三要素
        "纯展示",
        "待裁决交互",
    )

    def test_findings_example_shape(self):
        self.assertIn(
            '"findings": [{"type": "pending-interaction", "element": "<元素标识>",'
            ' "current": "<现状>", "suggestion": "<建议行为>"}]',
            _load(),
        )


class TestWrapupGuards(_AnchorCase):
    """收工守卫：零变更、交付物、修复预算。"""

    ANCHORS = (
        "Edit",                    # 编辑类工具调用
        "Write",
        "分支",                    # 交付物须存在于分支
        "交付物",
        "agents.impl_run_budget",  # 修复预算配置键
        "full",                    # 预算用尽后的升级目标
    )


class TestWorkdir(_AnchorCase):
    """工作目录：worktree 内相对路径；主树 verify-progress 为已授权例外（fast-track 读侧只认主树）。"""

    ANCHORS = (
        "主树的 `.fenix/verify-progress/` 对 fast-track 已授权可写",  # 例外目录（主树，读侧只认此处）
        "写到 worktree 的同名目录会让进度不可见",
        "写保护 hook 拦截",
        "/root/fenix-harness/",           # 主树绝对路径示例
        "相对路径",
        "主树",
    )

    def test_no_unqualified_legacy_phrasing(self):
        legacy = "验证进度目录 `.fenix/verify-progress/`（框架已显式授权）"
        self.assertNotIn(legacy, _load())


class TestSectionReferences(unittest.TestCase):
    """「X」指向必须可解析：本文标题、注入段标题，或所引文件的真实标题。"""

    @classmethod
    def setUpClass(cls):
        cls.text = _load()
        cls.local_headings = {
            _heading_name(m.group(1))
            for m in re.finditer(r"(?m)^#{2,3}\s+(.+?)\s*$", cls.text)
        }
        cls.injected_headings = cls._collect_injected_headings()

    @staticmethod
    def _collect_injected_headings() -> set:
        """构建后的 fast-track 提示词里，模板之外的 ## 标题（即注入段）。"""
        import shutil
        from test_agent_runner import make_runner

        tmp = Path(tempfile.mkdtemp(prefix="ft-contract-"))
        try:
            proot = tmp / "proj"
            spec_dir = proot / "spec" / "changes" / "demo"
            spec_dir.mkdir(parents=True)
            (spec_dir / "tasks.md").write_text("# Tasks\n\n- [ ] 1.1 do it\n",
                                              encoding="utf-8")
            prompt = make_runner(proot)._prompt_builder._build_prompt("demo", "fast-track")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        return {
            _heading_name(m.group(1))
            for m in re.finditer(r"(?m)^##\s+(.+?)\s*$", prompt)
        }

    # 只把带指向词的「X」当作章节引用：见「X」/ 段「X」/ 以「X」为准 /「X」段 /
    #「X」一节。「报告缺失」「纯展示、不可交互」这类普通引号短语不在此列。
    EXTERNAL_REF = re.compile(r"`([\w./-]+\.md)`「([^」]+)」")
    INTERNAL_REF = re.compile(
        r"(?:见|注入段|段)「([^」]+)」|以「([^」]+)」为准|「([^」]+)」(?:段|一节|节)"
    )

    def test_external_section_references_resolve(self):
        """`path.md`「X」：X 必须是该文件的二级/三级标题（去掉括注后比较）。"""
        for path, name in self.EXTERNAL_REF.findall(self.text):
            with self.subTest(ref=f"{path}「{name}」"):
                target = ROOT / path
                self.assertTrue(target.is_file(), f"被引用文件不存在: {path}")
                headings = {
                    _heading_name(m.group(1))
                    for m in re.finditer(r"(?m)^#{2,3}\s+(.+?)\s*$",
                                         target.read_text(encoding="utf-8"))
                }
                self.assertIn(name, headings, f"{path} 中不存在标题「{name}」")

    def test_internal_references_resolve(self):
        """本文内的「X」指向：必须是本文标题或注入段标题。"""
        external = {name for _, name in self.EXTERNAL_REF.findall(self.text)}
        names = {a or b or c for a, b, c in self.INTERNAL_REF.findall(self.text)}
        unresolved = [
            n for n in names
            if n not in external
            and n not in self.local_headings
            and n not in self.injected_headings
        ]
        self.assertEqual(unresolved, [], f"无法解析的「X」指向: {unresolved}")

    def test_required_injected_sections_are_referenced(self):
        """共享注入段只引用不复述：文件中必须按标题点名引用。"""
        for heading in INJECTED_HEADINGS_REQUIRED:
            self.assertIn(f"「{heading}」", self.text,
                          f"缺少对注入段「{heading}」的引用")

    def test_referenced_injected_headings_exist_in_built_prompt(self):
        for heading in INJECTED_HEADINGS_REQUIRED:
            self.assertIn(heading, self.injected_headings,
                          f"构建后的提示词缺少注入段「{heading}」（builder 标题已变？）")


class TestStyleRegression(unittest.TestCase):
    """措辞纪律回归：前序清理掉的标签 / 破折号不得回流。"""

    FORBIDDEN = ("——", "MUST", "（强制）", "铁律", "硬约束",
                 "CRITICAL", "IMPORTANT", "MANDATORY")

    def test_forbidden_tokens_absent(self):
        text = _load()
        for token in self.FORBIDDEN:
            self.assertNotIn(token, text, f"禁用 token 回流: {token}")

    def test_no_line_initial_emphasis_labels(self):
        for line in _load().splitlines():
            self.assertNotRegex(line.strip(), r"^(CRITICAL|IMPORTANT|MANDATORY)\b",
                                f"行首强调标签: {line[:40]}")

    def test_headings_carry_no_labels(self):
        for line in _load().splitlines():
            if line.startswith("#"):
                self.assertNotIn("CRITICAL", line)
                self.assertNotIn("（强制）", line)


if __name__ == "__main__":
    unittest.main()
