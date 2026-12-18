"""agents/code-fix.md（自动修复者提示词）契约测试。

锚点只取与措辞无关的稳定 token：占位符、反引号标识符、路径、JSON 键、
status / skip_reason 枚举值、提交信息、机器可读输出行、章节主题词。覆盖角色、
术语、输入、知识纪律、定向重试轮、取证、串行路径、并行处置（派发 / 等待 /
落盘 / 失败兜底）、输出契约、忽略标记、提交与验证、边界、输出纪律各段。
提示词重排结构或改写措辞时，本测试应不修改即通过；只有契约本身变化（字段、
枚举、占位符、阈值、提交信息、输出行、注入段标题）才需要改这里。

运行：python -m pytest tests/test_agent_prompt_contract_code_fix.py
"""

import json
import re
import shutil
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

ROOT = Path(__file__).resolve().parent.parent
PROMPT_PATH = ROOT / "agents" / "code-fix.md"

# 框架会填充的占位符（core/agent_runner/prompt_builder.py::_build_code_fix_prompt）
KNOWN_PLACEHOLDERS = {"{items}", "{out_path}", "{worktree}", "{wave_cap}"}

# 输出契约 JSON 模板的定位标记与逐字锁定副本（围栏内容 dedent 后逐字相等）
RESULT_BLOCK_MARKER = '"skip_reason"'
RESULT_TEMPLATE_CANONICAL = textwrap.dedent("""\
{
  "item_id": "与清单中 item_id 一致",
  "status": "fixed 或 skipped",
  "skip_reason": "skipped 时的拒绝原因，fixed 时省略",
  "reason": "可选：解释文本（如 (no_marker) 尾注、与失败用例的对应关系说明），fixed/skipped 均可携带",
  "file": "修复的文件相对路径"
}
""")
RESULT_ROW_KEYS = ("item_id", "status", "skip_reason", "reason", "file")

# 枚举（与 core/code_fix.py 的 IGNORE_ELIGIBLE_SKIP_REASONS / SKIPPED_KEEP_OPEN_REASONS 同源）
IGNORE_SKIP_REASONS = ("false_positive", "not_worth_fixing")
KEEP_OPEN_SKIP_REASONS = ("unfixable", "needs_human")

# 机器可读字面量（框架读侧按前缀 / 整行解析，逐字锁定）
COMMIT_SUBJECT = "fix: 修复 code-review 台账条目（code-fix batch）"
ITEMS_LINE = "items: <item_id1>, <item_id2>, ..."
SALVAGE_PREFIX = "orchestrator-salvage:"
FINAL_LINE = "N items handled (fixed X / skipped Y) -> {out_path}"
MARKER_FORMAT = "[fenix-ignore:<item_id>] <一句话理由>"

# 框架运行时注入的段落标题：code-fix 走独立构建路径
# （prompt_builder._build_code_fix_prompt），只追加「非交互契约」与条件注入的
# 「上一轮回归失败用例（重试轮注入）」；实现车道的效率 / 取证 / 长任务三段
# 不注入 code-fix（_EFFICIENCY_LANES 不含本车道），文中不得按名引用它们。
INJECTED_HEADING_ALWAYS = "非交互契约（non-interactive contract）"
INJECTED_HEADING_RETRY = "上一轮回归失败用例（重试轮注入）"
INJECTED_HEADINGS_ABSENT = (
    "长任务前台等待",
    "工具调用效率",
    "取证深度上限与输出裁剪",
    "任务进度契约",
    "结果文件硬门",
)
# 按名引用的注入段（去括注后的短名）
INJECTED_REFS = ("非交互契约", "上一轮回归失败用例（重试轮注入）")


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


def _heading_name(name: str) -> str:
    """去掉标题里的括注：验证（一次，提交后）→ 验证。"""
    return re.sub(r"（[^）]*）", "", name).strip()


def _local_anchor_names(text: str) -> set:
    """本文内可被「X」指向的名字：二/三级标题，或段首加粗小标题。"""
    names = set()
    for m in re.finditer(r"(?m)^#{2,3}\s+(.+?)\s*$", text):
        names.add(m.group(1).strip())
        names.add(_heading_name(m.group(1)))
    for m in re.finditer(r"(?m)^\*\*(.+?)\*\*", text):
        names.add(m.group(1).strip())
        names.add(_heading_name(m.group(1)))
    return names


class _AnchorCase(unittest.TestCase):
    ANCHORS: tuple = ()

    def test_anchors_present(self):
        text = _load()
        for anchor in self.ANCHORS:
            self.assertIn(anchor, text, f"{self.__class__.__name__} 缺锚点: {anchor}")


class TestRole(_AnchorCase):
    """角色：自动修复者，在隔离 worktree 内修复，框架回归通过才合回。"""

    ANCHORS = (
        "Code-Fix Agent",
        "自动修复者",
        "{worktree}",
        "全量回归",
        "合回主树",
    )

    def test_role_declared_in_opening(self):
        opening = "\n".join(_load().splitlines()[:3])
        self.assertIn("你是", opening, "角色声明应出现在开头三行内")

    def test_no_unknown_snake_case_placeholder(self):
        """模板不得引入框架未填充的 {snake_case} 占位符（渲染残留告警源）。"""
        found = set(re.findall(r"\{[a-z_][a-z0-9_]*\}", _load()))
        self.assertEqual(found, KNOWN_PLACEHOLDERS,
                         f"占位符集合变化: 多出 {sorted(found - KNOWN_PLACEHOLDERS)}，"
                         f"缺少 {sorted(KNOWN_PLACEHOLDERS - found)}")


class TestGlossaryTerms(_AnchorCase):
    """术语：组、波次、唯一写者、串行 / 并行四个贯穿全文的概念。"""

    ANCHORS = (
        "唯一写者",
        "波次",
        "串行",
        "并行",
        "文件组",
    )


class TestKnowledgeDiscipline(_AnchorCase):
    """知识纪律：index-first 下钻，未命中不全量读，无目录静默跳过。"""

    ANCHORS = (
        "spec/knowledge/index.md",
        "spec/knowledge/domains/<域>/_domain.md",
        "spec/knowledge/",
        "token 纪律",
        "静默跳过",
    )


class TestInputs(_AnchorCase):
    """输入：条目 JSON 八字段白名单与产物绝对路径。"""

    ANCHORS = (
        "{items}",
        "{out_path}",
        "`item_id`",
        "`file`",
        "`line`",
        "`severity`",
        "`category`",
        "`title`",
        "`description`",
        "`suggestion`",
        "相对 worktree 根",
        "绝对路径",
    )


class TestTargetedRetryRound(_AnchorCase):
    """定向重试轮：只修失败用例相关问题；修测试标 fix_scope；冲突标 needs_human。"""

    ANCHORS = (
        INJECTED_HEADING_RETRY,
        "nodeid",
        '"fix_scope": "test"',
        "`skipped: needs_human`",
        "`reason`",
    )


class TestWorkflowAndEvidence(_AnchorCase):
    """工作流程：按 file 分组，串行 / 并行判定，一组一次取齐证据，最小改动。"""

    ANCHORS = (
        "`file` 分组",
        "组数 ≥2",
        "总条目 >2",
        "同一条消息",
        "最小改动",
    )


class TestSerialPath(_AnchorCase):
    """串行路径：逐组处理，每组结果行合并为一次 append 写入并 flush。"""

    ANCHORS = (
        "串行路径",
        "append",
        "flush",
    )


class TestParallelDispatch(_AnchorCase):
    """并行处置：组数 ≥2 且总条目 >2 必并行；并发上限分档；429 降档；同步派发。"""

    ANCHORS = (
        "并行处置",
        "{wave_cap}",
        "组数 ≤4",
        "5–8 组",
        "≥9 组",
        "8 为硬上限",
        "429 记忆降档",
        "`1302`",
        "`rate_limit`",
        "≥60",
        "≥180",
        "run_in_background: false",
        "补派",
        "Task 子代理",
    )


class TestParallelCollectAndPersist(_AnchorCase):
    """等待与收集 / 落盘 / 失败兜底：headless 回合结束即终止、唯一写者、三级兜底。"""

    ANCHORS = (
        "回合结束 = run 终止",
        "不允许以「等待完成通知」",
        "不允许自行写 `{out_path}`",
        "不允许自行验证",
        "不允许自行提交",
        "逐字下发",
        "亲自串行重做",
        "重试一次",
        "`skipped: unfixable`",
    )


class TestOutputContract(_AnchorCase):
    """输出契约：每行一条 JSON，status 两态，skip_reason 四枚举。"""

    ANCHORS = (
        "## 输出契约",
        "`fixed`",
        "`skipped`",
        "`skip_reason`",
        "`false_positive`",
        "`not_worth_fixing`",
        "`unfixable`",
        "`needs_human`",
        "`ignored`",
        "3 轮",
    )


class TestIgnoreMarker(_AnchorCase):
    """忽略标记：[fenix-ignore:<item_id>] 理由，问题行上一行，语言注释语法。"""

    ANCHORS = (
        "fenix-ignore",
        f"`{MARKER_FORMAT}`",
        "`[fenix-ignore:*]`",
        "上一行",
        "`//`",
        "(no_marker)",
    )


class TestCommitAndVerification(_AnchorCase):
    """提交与验证：先 commit 再验证、提交前定向校验、收尾一次定向验证。"""

    ANCHORS = (
        "先 commit 再验证",
        "逐条修复即 commit",
        "验证不阻塞 commit",
        "收尾工作区干净",
        "`git status --porcelain`",
        SALVAGE_PREFIX,
        "no_effective_fix",
        "用项目自带的测试运行器直接跑一次（秒级）",
        "`<name>.test.<ext>`",
        "测试对应物",
        "类型检查",
        "定向测试",
        "构建产物或依赖目录缺失",
        "全量回归套件",
        "无论退出码",
    )


class TestWriteHygiene(_AnchorCase):
    """写入卫生（narrow-review-fix-loop）：三条规则与量化补充声明。"""

    ANCHORS = (
        "## 写入卫生",
        "不允许顺手重构清单外代码」的量化补充",
        "默认不新增注释或 docstring 行",
        "`[fenix-ignore:<item_id>]`",
        "不得引用任何 `item_id`",
        "`code-review item <id>`",
        "`item <12 位十六进制>`",
        "既有注记不顺手清理",
        "不超过 30 行",
        "`reason`",
    )

    def test_hygiene_before_commit_section(self):
        """段位置约束：位于「提交与边界」之前。"""
        text = _load()
        self.assertLess(
            text.index("## 写入卫生"),
            text.index("## 提交与边界"),
            "写入卫生段应在提交与边界之前",
        )


class TestBoundaries(_AnchorCase):
    """边界：提交信息、items: 清单、四条边界（清单外 / 框架文件 / git 操作 / 虚报 fixed）。"""

    ANCHORS = (
        f"`{COMMIT_SUBJECT}`",
        f"`{ITEMS_LINE}`",
        "`.fenix/`",
        "`items.jsonl`",
        "`STATE.md`",
        "merge-back",
        "push",
        "cherry-pick",
    )


class TestOutputDiscipline(_AnchorCase):
    """输出纪律：结论先行、最小证据、收工一行统计。"""

    ANCHORS = (
        "## 输出纪律",
        f"`{FINAL_LINE}`",
    )


class TestResultJsonTemplate(unittest.TestCase):
    """输出契约 JSON 模板：逐字锁定、可解析、键齐全。"""

    def setUp(self):
        self.text = _load()
        self.block = _block_containing(self.text, RESULT_BLOCK_MARKER)

    def test_template_is_verbatim(self):
        self.assertEqual(self.block, RESULT_TEMPLATE_CANONICAL.rstrip("\n"),
                         "输出契约 JSON 模板被改动（围栏内容必须逐字保留）")

    def test_template_is_parseable(self):
        data = json.loads(self.block)
        self.assertIsInstance(data, dict)

    def test_row_keys(self):
        data = json.loads(self.block)
        for key in RESULT_ROW_KEYS:
            self.assertIn(key, data, f"结果行模板缺键: {key}")
        self.assertEqual(data["status"], "fixed 或 skipped")

    def test_machine_readable_literals_unique_line(self):
        """提交信息与收工统计行各以独立反引号字面量出现一次。"""
        self.assertEqual(self.text.count(f"`{COMMIT_SUBJECT}`"), 1)
        self.assertEqual(self.text.count(f"`{FINAL_LINE}`"), 1)
        self.assertEqual(self.text.count(f"`{ITEMS_LINE}`"), 1)


class TestFences(unittest.TestCase):
    """围栏配对：开闭数量相等，JSON 块恰一个。"""

    def test_fences_paired(self):
        fence_lines = [ln for ln in _load().splitlines()
                       if re.match(r"^\s*```", ln)]
        self.assertEqual(len(fence_lines) % 2, 0, "围栏开闭不成对")
        self.assertGreaterEqual(len(fence_lines), 2)

    def test_exactly_one_json_block(self):
        self.assertEqual(len(_json_blocks(_load())), 1, "应恰有一个 JSON 模板块")


def _build_prompt(detail: dict) -> str:
    """构建真实 code-fix 提示词（参考 test_agent_prompt_contract_fast_track）。"""
    from test_agent_runner import make_runner

    tmp = Path(tempfile.mkdtemp(prefix="cf-contract-"))
    try:
        proot = tmp / "proj"
        (proot / ".fenix").mkdir(parents=True)
        return make_runner(proot)._prompt_builder._build_prompt(
            "cf-contract-run-1", "code-fix", detail)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _items(n: int) -> list:
    return [
        {"item_id": f"i{k}", "file": f"pkg{k}/mod.py", "line": 1,
         "severity": "major", "category": "correctness",
         "title": "t", "description": "d", "suggestion": "s"}
        for k in range(n)
    ]


class TestInjectedSections(unittest.TestCase):
    """注入段：code-fix 只被注入「非交互契约」（及重试轮的失败用例段）；
    文中按名引用的注入段必须在构建产物中真实存在，不得引用未注入段。"""

    @classmethod
    def setUpClass(cls):
        cls.text = _load()
        cls.normal = _build_prompt({"items": _items(3), "worktree": "/tmp/wt"})
        cls.retry = _build_prompt({"items": _items(3), "worktree": "/tmp/wt",
                                   "failure_summary": "- tests/x.py::test_y: boom"})

    def _headings(self, prompt: str) -> set:
        return {
            _heading_name(m.group(1))
            for m in re.finditer(r"(?m)^##\s+(.+?)\s*$", prompt)
        }

    def test_noninteractive_contract_injected(self):
        self.assertIn(INJECTED_HEADING_ALWAYS, self.normal)

    def test_retry_section_only_in_retry_round(self):
        # 模板正文会按名提到该段，所以只比对 ## 标题行（去括注），不比子串
        name = _heading_name(INJECTED_HEADING_RETRY)
        self.assertNotIn(name, self._headings(self.normal))
        self.assertIn(name, self._headings(self.retry))

    def test_efficiency_sections_not_injected_for_code_fix(self):
        for heading in INJECTED_HEADINGS_ABSENT:
            self.assertNotIn(heading, self._headings(self.normal), heading)
            self.assertNotIn(heading, self._headings(self.retry), heading)
            # 未注入的段落不得被按名引用（折叠引用必须可解析）
            self.assertNotIn(f"「{_heading_name(heading)}」", self.text,
                             f"code-fix 未注入「{heading}」，不得按名引用")

    def test_injected_references_resolve(self):
        """文中出现的注入段引用必须出现在对应的构建产物里。"""
        for ref in INJECTED_REFS:
            if f"「{ref}」" not in self.text:
                continue
            built = self.retry if ref == INJECTED_HEADING_RETRY else self.normal
            self.assertIn(_heading_name(ref), self._headings(built),
                          f"按名引用的注入段「{ref}」不在 code-fix 构建产物中")

    def test_placeholders_filled_in_built_prompt(self):
        for token in KNOWN_PLACEHOLDERS:
            self.assertNotIn(token, self.normal)
        self.assertIn("并发上限 4", self.normal, "3 个文件组 → 分档下限 4")


class TestSectionReferences(unittest.TestCase):
    """「X」指向必须可解析：本文标题或段首加粗小标题、注入段标题。
    只把带指向词的「X」当作章节引用：见 / 按 / 上方 / 下方「X」、段「X」、
    「X」段 / 一节 / 节。含反引号的代码短语（如「无 `.test` 对应物」）不算。"""

    REF = re.compile(
        r"(?:见|按|上方|下方|注入段|段)「([^」]+)」|「([^」]+)」(?:段|一节|节)"
    )

    def test_references_resolve(self):
        text = _load()
        local = _local_anchor_names(text)
        retry = "「" + INJECTED_HEADING_RETRY + "」" in text
        built = _build_prompt({"items": _items(3), "worktree": "/tmp/wt",
                               "failure_summary": "- x"} if retry
                              else {"items": _items(3), "worktree": "/tmp/wt"})
        injected = {
            _heading_name(m.group(1))
            for m in re.finditer(r"(?m)^##\s+(.+?)\s*$", built)
        }
        unresolved = []
        for a, b in self.REF.findall(text):
            name = (a or b).strip()
            if "`" in name:
                continue
            if name not in local and _heading_name(name) not in injected:
                unresolved.append(name)
        self.assertEqual(sorted(set(unresolved)), [], f"无法解析的「X」指向: {unresolved}")


class TestStyleRegression(unittest.TestCase):
    """措辞纪律回归：标签 / 破折号 / 事故编号不得回流。"""

    FORBIDDEN = ("——", "MUST", "（强制）", "铁律", "硬约束",
                 "CRITICAL", "IMPORTANT", "MANDATORY")
    SPEC_TAG = re.compile(r"(?<![a-z-])(?:add|fix|evo)-[a-z0-9]+(?:-[a-z0-9]+)+")
    DATE = re.compile(r"20\d\d-\d\d-\d\d")

    def test_forbidden_tokens_absent(self):
        text = _load()
        for token in self.FORBIDDEN:
            self.assertNotIn(token, text, f"禁用 token 回流: {token}")

    def test_no_spec_names_or_dates(self):
        text = _load()
        self.assertEqual(self.SPEC_TAG.findall(text), [], "SPEC 名标签回流")
        self.assertEqual(self.DATE.findall(text), [], "事故日期回流")

    def test_no_line_initial_emphasis_labels(self):
        for line in _load().splitlines():
            self.assertNotRegex(line.strip(), r"^(CRITICAL|IMPORTANT|MANDATORY)\b",
                                f"行首强调标签: {line[:40]}")

    def test_headings_carry_no_labels(self):
        for line in _load().splitlines():
            if line.startswith("#"):
                for bad in ("CRITICAL", "IMPORTANT", "MANDATORY", "（强制）"):
                    self.assertNotIn(bad, line, f"标题含标签: {line}")


if __name__ == "__main__":
    unittest.main()
