"""agents/code-review.md（代码审查 Agent）提示词契约测试。

锚点只取与措辞无关的稳定 token：占位符、路径、反引号标识符、枚举值、
机器可读标记、章节主题词。覆盖角色、输入、工具面纪律、逐文件审查、分批与
批次计划、分片落盘纪律、429 处置、等待与收集、审查维度、严重度、输出
契约 JSON 模板、title 与语言契约、fenix-ignore、vendored、UI 原型对照、
关键约束、输出纪律、收尾各段。提示词重排结构或改写措辞时，本测试应不
修改即通过；只有契约本身变化（字段、枚举、占位符、路径、标记、阈值）
才需要改这里。

运行：python -m pytest tests/test_agent_prompt_contract_code_review.py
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
PROMPT_PATH = ROOT / "agents" / "code-review.md"

# 框架会填充的占位符（core/agent_runner/prompt_builder.py::_build_code_review_prompt）
KNOWN_PLACEHOLDERS = {
    "{run_id}", "{manifest}", "{total_files}", "{review_window}",
    "{repo_concurrency}", "{out_path}", "{recent_titles_path}",
    # 续审接管条件段（add-review-early-exit-takeover）：detail 未携带接管
    # 计划路径时整段剥除（prompt_builder
    # _strip_code_review_takeover_section），填充后 prompt 无该占位符残留。
    "{takeover_plan_path}",
}

# 结果行 JSON 模板的定位标记与逐字锁定副本（围栏内容 dedent 后逐字相等）
RESULT_BLOCK_MARKER = '"findings"'
RESULT_TEMPLATE_CANONICAL = textwrap.dedent("""\
{
  "file": "审查的文件路径（与 manifest 一致）",
  "findings": [
    {
      "line": 行号（可定位时填写，否则省略或 1）,
      "severity": "critical | major | minor | info",
      "category": "correctness | robustness | security | maintainability | consistency",
      "title": "问题标题（独立成句，见下方 title / 语言契约）",
      "description": "问题描述：为什么会出问题、影响什么",
      "suggestion": "修复建议（具体、可执行）",
      "evidence": "证据：文件:行号、可疑代码片段或行为描述"
    }
  ]
}
""")

RUN_ID = "code-review-1790210000"

# 既有测试（test_code_review.py / test_code_review_429_throttle.py）钉死的
# 哨兵字面量：提示词中不得出现（出现即回潮）。
SENTINELS_ABSENT = (
    "out-<run_id>",
    "去掉 `out-` 前缀",
    "--concurrency",
    "<run_id>",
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


def _heading_name(name: str) -> str:
    """去掉标题里的括注：UI 原型对照契约（条件式）→ UI 原型对照契约。"""
    return re.sub(r"（[^）]*）", "", name).strip()


def _build_prompt(detail: dict) -> str:
    """用真实 PromptBuilder 构建 code-review 提示词（独立构建路径）。"""
    from core.agent_runner.prompt_builder import PromptBuilder

    tmp = Path(tempfile.mkdtemp(prefix="cr-contract-"))
    try:
        pm = type("P", (), {"project_root": tmp, "config": {}})()
        return PromptBuilder(pm)._build_code_review_prompt(RUN_ID, detail)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _build_production_like_prompt() -> str:
    """按 run_code_review 的真实 detail 形态构建（含 checkpoint_flag_path）。"""
    return _build_prompt({
        "manifest": ["core/a.py"],
        "review_window": "（全仓）",
        "out_path": f".fenix/code-review/out-{RUN_ID}.jsonl",
        "repo_concurrency": 2,
        "checkpoint_flag_path": "/tmp/x/.fenix/runs/flag",
    })


class _AnchorCase(unittest.TestCase):
    ANCHORS: tuple = ()

    def test_anchors_present(self):
        text = _load()
        for anchor in self.ANCHORS:
            self.assertIn(anchor, text, f"{self.__class__.__name__} 缺锚点: {anchor}")


class TestRole(_AnchorCase):
    """角色：只读审查者，逐文件审查 manifest，只写本 run 自己的产物。"""

    ANCHORS = (
        "你是",                 # 角色声明
        "manifest",             # 审查对象清单
        "{out_path}",           # 主产物
        "STATE.md",             # 只读边界
        "spec/changes/",        # 不得建条目
    )


class TestInputs(_AnchorCase):
    """输入：审查窗口、manifest、文件数；manifest 只含产品代码。"""

    ANCHORS = (
        "{review_window}",
        "{manifest}",
        "{total_files}",
        "thirdparty",
        "third_party",
        "vendor",
        "上游同步",             # vendored 缺陷的承接方
    )


class TestToolface(_AnchorCase):
    """工具面纪律：基础工具直调、精确名探测、TOOLFACE-MISSING 终止标记。"""

    ANCHORS = (
        "ToolSearch",
        "`Bash`",
        "`Read`",
        "`Write`",
        "`Edit`",
        "`Grep`",
        "`Glob`",
        "No matches",
        "select: <精确工具名>",
        "TOOLFACE-MISSING: <",
    )

    def test_toolface_marker_kept_inline_as_code(self):
        self.assertIn("`TOOLFACE-MISSING: <缺失的工具名列表>`", _load())


class TestPerFileReview(_AnchorCase):
    """逐文件审查：亲自通读、按维度检查、不调用 ocr、不等外部扫描。"""

    ANCHORS = (
        "审查维度",
        "`ocr`",
        "bin/ocr_review.py",
    )


class TestBatchingAndPlan(_AnchorCase):
    """分批与并行：批次计划先声明、形态、并行上限、收尾对账口径。"""

    ANCHORS = (
        "plan-{run_id}.json",
        ".fenix/code-review/",
        '"batch": "b<N>"',
        '"files"',
        "out-{run_id}-b<N>.jsonl",
        "计划缺批",
        "无计划可对账",
        "{repo_concurrency}",
        "rename",               # 原子写入方式
    )

    def test_concurrency_cap_clause(self):
        """并行上限条款的渲染形态（既有测试钉死 **必须** ≤ `N`）。"""
        self.assertIn("**必须** ≤ `{repo_concurrency}`", _load())


class TestShardDiscipline(_AnchorCase):
    """分片落盘纪律：子代理直写分片、run_id 由框架注入、空 findings 行也落。"""

    ANCHORS = (
        "{run_id}",
        "flush",
        "findings",
    )


class Test429Handling(_AnchorCase):
    """429 处置：识别签名、串行派发、退避等待、止损停派不自审、完成行标记。"""

    ANCHORS = (
        "429",
        "`1302`",
        "`rate_limit`",
        "串行派发",
        "≥60",
        "≥180",
        "240",
        "60 秒内",              # 快速死亡窗口
        "连续 3",               # 止损线
        "[review_429_storm=true; failed_shards=<n>]",
        "不允许**由编排者自审剩余文件",   # 止损 = 停派不自审
        "等待并收齐仍在运行的分片",       # 止损先收齐已派出分片
        "剩余批次由框架按计划缺批接管续审",  # 缺批交给框架续审
    )

    def test_stop_loss_no_self_review_boundary(self):
        """止损后等待与收集期不自审：等待期间自审指令限定止损触发前。"""
        text = _load()
        # 旧止损措辞不得回流
        self.assertNotIn("转为自己逐文件审查", text)
        # 429 处置段内含止损后不自审的边界句
        section = text.split("### 429 处置", 1)[1].split("### ", 1)[0]
        self.assertIn("止损触发后等待与收集**不允许**再自审剩余文件", section)
        self.assertIn("剩余批次由框架按计划缺批接管续审", section)
        # 等待与收集条款不再无条件指示继续自审：自审限定止损触发前
        wait_section = text.split("### 等待与收集", 1)[1].split("## ", 1)[0]
        self.assertIn("止损触发前，轮询期间继续自审未派发文件", wait_section)
        self.assertIn("止损触发后（见「429 处置」）**不允许**再自审剩余文件",
                      wait_section)


class TestTakeoverHandover(_AnchorCase):
    """续审接管（条件式）：框架预写计划、直接派发、同步子代理、轮询全覆盖。"""

    ANCHORS = (
        "### 续审接管（条件式）",
        "{takeover_plan_path}",
        "run_in_background: false",
        "不允许",
        "轮询",
        "连续早退",
    )

    def test_no_rewrite_clause(self):
        """接管计划不得重写 / 追加 / 合并（4.5 锚点「不允许重写」）。"""
        section = _load().split("### 续审接管（条件式）", 1)[1].split(
            "### 落盘纪律", 1)[0]
        self.assertIn("不允许", section)
        self.assertIn("重写", section)
        self.assertIn("追加", section)
        self.assertIn("合并", section)
        self.assertIn("run_in_background: false", section)

    def test_section_between_batching_and_shard_discipline(self):
        """段位置约束：位于「分批与并行」之后、「落盘纪律」之前。"""
        text = _load()
        self.assertLess(
            text.index("### 分批与并行"),
            text.index("### 续审接管（条件式）"),
            "续审接管段应在分批与并行之后",
        )
        self.assertLess(
            text.index("### 续审接管（条件式）"),
            text.index("### 落盘纪律"),
            "续审接管段应在落盘纪律之前",
        )

    def test_conditional_rendering(self):
        """条件渲染：无接管不渲染（剥除后与无该段形态一致）、有接管渲染条款。"""
        prompt_plain = _build_prompt({
            "manifest": ["core/a.py"],
            "review_window": "（全仓）",
            "out_path": f".fenix/code-review/out-{RUN_ID}.jsonl",
        })
        self.assertNotIn("### 续审接管（条件式）", prompt_plain)
        self.assertNotIn("{takeover_plan_path}", prompt_plain)
        prompt_takeover = _build_prompt({
            "manifest": ["core/a.py"],
            "review_window": "（全仓）",
            "out_path": f".fenix/code-review/out-{RUN_ID}.jsonl",
            "takeover_plan_path": f".fenix/code-review/plan-{RUN_ID}.json",
        })
        self.assertIn("### 续审接管（条件式）", prompt_takeover)
        self.assertIn(f".fenix/code-review/plan-{RUN_ID}.json", prompt_takeover)
        self.assertIn("run_in_background: false", prompt_takeover)
        self.assertNotIn("{takeover_plan_path}", prompt_takeover)


class TestWaitingAndCollection(_AnchorCase):
    """等待与收集：非交互模式下不得以等通知收工，派发后轮询分片。"""

    ANCHORS = (
        "Async agent launched",
        "`claude -p`",
        "轮询",
        "out-{run_id}-b<N>.jsonl",
    )


class TestReviewDimensions(_AnchorCase):
    """审查维度五类（与 JSON 模板 category 枚举同源）。"""

    ANCHORS = ("correctness", "robustness", "security", "maintainability", "consistency")

    def test_dimension_list_has_five_items(self):
        text = _load()
        start = text.index("correctness")
        window = text[max(0, start - 400): start + 400]
        found = [d for d in self.ANCHORS if d in window]
        self.assertEqual(found, list(self.ANCHORS), "五类审查维度应集中出现且顺序稳定")


class TestSeverity(_AnchorCase):
    """严重度四级（与 JSON 模板 severity 枚举同源）。"""

    ANCHORS = ("`critical`", "`major`", "`minor`", "`info`")


class TestFindingAdmission(_AnchorCase):
    """发现准入（narrow-review-fix-loop）：上报口径与台账准入门同规则。"""

    ANCHORS = (
        "## 发现准入",
        "最终裁决",
        "覆盖上文「审查维度」与「严重度」的报告口径",
        "按 `correctness` 上报",
        "防御性检查是否冗余",
        "同值常量是否收敛",
        "结构是否便于维护",
        "照常落空 `findings` 行",
    )

    def test_major_evidence_obligation(self):
        """major 举证义务（narrow-review-fix-loop 首夜复盘：14 major vs 基线 1–5）。"""
        text = _load()
        section = text.split("## 发现准入", 1)[1].split("## 输出契约", 1)[0]
        for anchor in (
            "### major 的举证义务",
            "真实的调用方或输入来源",
            "IO 抖动 / 瞬时异常",
            "不允许为了通过准入把 `minor` 标成 `major`",
        ):
            self.assertIn(anchor, section, f"major 举证义务段缺锚点: {anchor}")
        # 举证义务段位于准入条目之后、已报标题对照之前
        self.assertLess(section.index("### major 的举证义务"), section.index("### 已报标题对照"))

    def test_admission_rule_tokens(self):
        """准入谓词的四条形态在段内齐备：major+、minor∧类别、info 废除。"""
        text = _load()
        section = text.split("## 发现准入", 1)[1].split("## 输出契约", 1)[0]
        self.assertIn("`critical` 或 `major`", section)
        self.assertIn("`minor` 且 `category` 为 `correctness` 或 `security`", section)
        self.assertIn("`info` 不上报", section)
        # 报告口径覆盖声明与其余条款不变的声明成对出现
        self.assertIn("其余条款不变", section)

    def test_admission_between_severity_and_output(self):
        """段位置约束：位于「严重度」之后、「输出契约」之前。"""
        text = _load()
        self.assertLess(
            text.index("## 严重度"),
            text.index("## 发现准入"),
            "发现准入段应在严重度之后",
        )
        self.assertLess(
            text.index("## 发现准入"),
            text.index("## 输出契约"),
            "发现准入段应在输出契约之前",
        )


class TestRecentTitles(_AnchorCase):
    """已报标题对照（narrow-review-fix-loop）：对照文件路径与上报前查证义务。"""

    ANCHORS = (
        "### 已报标题对照",
        "{recent_titles_path}",
        "近 30 天",
        "换措辞也算同一问题",
        "换措辞重报视为未上报",
        "内联进子代理 prompt",
    )


class TestOutputTemplate(unittest.TestCase):
    """结果行 JSON 模板：逐字锁定、可解析、键齐全；干净文件也落一行。"""

    def setUp(self):
        self.text = _load()
        self.block = next(
            (body for body in _json_blocks(self.text) if RESULT_BLOCK_MARKER in body),
            None,
        )
        self.assertIsNotNone(self.block, "缺少含 \"findings\" 的 ```json 模板块")

    def test_template_is_verbatim(self):
        self.assertEqual(self.block, RESULT_TEMPLATE_CANONICAL.rstrip("\n"),
                         "结果行 JSON 模板被改动（围栏内容必须逐字保留）")

    def test_template_is_parseable(self):
        """模板里的 line 值是说明文字，替换成数字后应能被 json.loads 解析。"""
        body = re.sub(r'"line":\s*[^,\n]+,', '"line": 1,', self.block)
        data = json.loads(body)
        self.assertIsInstance(data, dict)
        self.assertEqual(list(data), ["file", "findings"])
        finding = data["findings"][0]
        for key in ("line", "severity", "category", "title", "description",
                    "suggestion", "evidence"):
            self.assertIn(key, finding, f"结果行模板缺键: {key}")

    def test_enums_in_template(self):
        self.assertIn('"severity": "critical | major | minor | info"', self.block)
        self.assertIn(
            '"category": "correctness | robustness | security | maintainability | consistency"',
            self.block)

    def test_clean_file_line(self):
        self.assertIn('{"file": "...", "findings": []}', _load())

    def test_append_mechanics(self):
        text = _load()
        self.assertIn("json.dumps(", text)
        self.assertIn('"\\n"', text)
        self.assertIn("flush", text)


class TestTitleAndLanguage(_AnchorCase):
    """title 契约与语言契约：独立成句、60 字以内、三字段随项目 locale、凭证放 evidence。"""

    ANCHORS = (
        "`title`",
        "`description`",
        "`suggestion`",
        "`evidence`",
        "60 字",
        "项目 locale",
        "保持原样",
        "产物语言",
    )


class TestFenixIgnore(_AnchorCase):
    """忽略标记：上报前复核，理由失效才上报并注明。"""

    ANCHORS = (
        "[fenix-ignore:<item_id>]",
        "原标记理由已失效",
        "紧邻",
    )


class TestVendored(_AnchorCase):
    """vendored 第二道防线：判明后 findings 置空，不产出缺陷条目。"""

    ANCHORS = (
        "保持上游同步",
        "vendored",
        "第二道",               # 忽略标记之外的第二道防线
    )


class TestUiPrototype(_AnchorCase):
    """UI 原型对照契约（条件式）：与 test_fenix_prototype.py 的钉死项同源。"""

    ANCHORS = (
        "## UI 原型对照契约（条件式）",
        "开关条件",
        "specs/<spec>/prototype/",
        "对照原型检查",
        "data-proto-id",
        "需升级项",
        "零影响",
        "Scenario 声明",
        "界面以 prototype/ 为准",
        "视觉参照、无约束力",
    )


class TestHardConstraints(_AnchorCase):
    """关键约束：只读、逐文件落盘、manifest 全覆盖、诚实标注、无污染。"""

    ANCHORS = (
        "未核实",
        "系统提示词",
        "STATE.md",
        "spec/changes/",
        "repo-code-review-gate",
    )


class TestOutputDiscipline(_AnchorCase):
    """输出纪律：结论先行、最小证据、工具调用承载工作。"""

    ANCHORS = (
        "文件:行号",
        "manifest",
    )


class TestCompletion(_AnchorCase):
    """收尾：只报统计行，不粘贴 JSON 正文；429 标记追加在该行末。"""

    ANCHORS = ("N files reviewed -> {out_path}", "[review_429_storm=true; failed_shards=<n>]")


class TestStructure(unittest.TestCase):
    """结构：围栏配对、恰一个 JSON 块、占位符集合精确、哨兵不回流。"""

    def test_fences_paired(self):
        fence_lines = [ln for ln in _load().splitlines() if re.match(r"^\s*```", ln)]
        self.assertEqual(len(fence_lines) % 2, 0, "围栏开闭不成对")
        self.assertGreaterEqual(len(fence_lines), 2)

    def test_exactly_one_json_block(self):
        self.assertEqual(len(_json_blocks(_load())), 1, "应恰有一个 JSON 模板块")

    def test_known_placeholders_exact(self):
        found = set(re.findall(r"\{[a-z_][a-z0-9_]*\}", _load()))
        self.assertEqual(found, KNOWN_PLACEHOLDERS,
                         f"占位符集合变化: 多出 {sorted(found - KNOWN_PLACEHOLDERS)}，"
                         f"缺少 {sorted(KNOWN_PLACEHOLDERS - found)}")

    def test_sentinels_absent(self):
        text = _load()
        for token in SENTINELS_ABSENT:
            self.assertNotIn(token, text, f"哨兵字面量回流: {token}")


class TestSectionReferences(unittest.TestCase):
    """「X」指向必须可解析：本文标题、加粗段首名，或框架注入段标题。"""

    @classmethod
    def setUpClass(cls):
        cls.text = _load()
        cls.local_names = {
            _heading_name(m.group(1))
            for m in re.finditer(r"(?m)^#{2,4}\s+(.+?)\s*$", cls.text)
        } | {
            _heading_name(m.group(1))
            for m in re.finditer(r"(?m)^\s*(?:- |\d+\. )?\*\*([^*\n]+?)\*\*", cls.text)
        }
        prompt = _build_production_like_prompt()
        template_headings = {
            _heading_name(m.group(1))
            for m in re.finditer(r"(?m)^##\s+(.+?)\s*$", cls.text)
        }
        cls.injected_names = {
            _heading_name(m.group(1))
            for m in re.finditer(r"(?m)^##\s+(.+?)\s*$", prompt)
        } - template_headings

    # 只把带指向词的「X」当作章节引用：见/按/参见「X」、「X」段/节/条款、
    # 以「X」为准。「未核实」「保持上游同步」「主产物 + 全部分片」这类普通
    # 引号短语不在此列。
    REF = re.compile(
        r"(?:见|按|参见)(?:下方|上文|下文)?「([^」]+)」"
        r"|以「([^」]+)」为准"
        r"|「([^」]+)」(?:段|一节|节|条款)"
    )

    def test_internal_references_resolve(self):
        names = {a or b or c for a, b, c in self.REF.findall(self.text)}
        unresolved = [
            n for n in names
            if n not in self.local_names and n not in self.injected_names
        ]
        self.assertEqual(unresolved, [], f"无法解析的「X」指向: {unresolved}")


class TestBuiltPrompt(unittest.TestCase):
    """真实构建：占位符渲染、分片路径、并行上限、注入段在场。"""

    def test_production_like_prompt(self):
        prompt = _build_production_like_prompt()
        self.assertIn(f"out-{RUN_ID}-b<N>.jsonl", prompt)   # run_id 已注入，批次号 N 由 agent 自选
        self.assertIn(f"plan-{RUN_ID}.json", prompt)
        self.assertIn(f"out-{RUN_ID}.jsonl", prompt)
        self.assertIn("**必须** ≤ `2`", prompt)              # 并行上限渲染
        self.assertIn("[review_429_storm=true; failed_shards=<n>]", prompt)
        self.assertIn("TOOLFACE-MISSING: <", prompt)
        for token in ("{run_id}", "<run_id>", "{repo_concurrency}", "{out_path}",
                      "{manifest}", "{total_files}", "{review_window}",
                      "{recent_titles_path}", "{takeover_plan_path}"):
            self.assertNotIn(token, prompt, f"渲染残留占位符: {token}")
        # 续审接管条件段（add-review-early-exit-takeover）：无接管 detail
        # 不渲染该段（生产形态 detail 不携带 takeover_plan_path）
        self.assertNotIn("### 续审接管（条件式）", prompt)
        # 已报标题对照（narrow-review-fix-loop）：detail 缺省时回退本 run
        # 缺省路径，占位符恒被填充
        self.assertIn(f"recent-titles-{RUN_ID}.json", prompt)
        # 框架注入段（独立构建路径就地追加）：非交互契约恒注入；重启排水
        # 批边界自检段按 checkpoint_flag_path 注入（run_code_review 恒携带）
        self.assertIn("## 非交互契约", prompt)
        self.assertIn("## 重启排水批边界自检", prompt)

    def test_minimal_detail_prompt(self):
        prompt = _build_prompt({
            "manifest": ["core/a.py"],
            "review_window": "（全仓）",
            "out_path": "/tmp/x.jsonl",
        })
        self.assertIn("**必须** ≤ `2`", prompt)              # 缺省并发 2
        self.assertIn("## 非交互契约", prompt)
        self.assertNotIn("## 重启排水批边界自检", prompt)


class TestWordingDiscipline(unittest.TestCase):
    """措辞纪律：前序清理掉的标签/破折号不得回流；黑话与事故叙事不得回流。"""

    FORBIDDEN = ("——", "MUST", "（强制）", "铁律", "硬约束",
                 "CRITICAL", "IMPORTANT", "MANDATORY")
    # 内部黑话（本次重写消除）：读端/写端/产物硬门/ingest/三消费侧/在飞/
    # 波内/扇出/秒死/风暴实锤/止血/假阴性放大器/实证/捞回
    JARGON = ("读侧", "写端", "产物硬门", "ingest", "三消费侧", "在飞", "波内",
              "扇出", "秒死", "风暴实锤", "止血", "假阴性放大器", "实证", "捞回")
    SPEC_TAG = re.compile(r"\b(?:add|fix|evo)-[a-z0-9]+(?:-[a-z0-9]+)+\b")
    INCIDENT_DATE = re.compile(r"\b20\d\d-\d\d-\d\d\b")

    def test_forbidden_tokens_absent(self):
        text = _load()
        for token in self.FORBIDDEN:
            self.assertNotIn(token, text, f"禁用 token 回流: {token}")

    def test_no_spec_name_tags(self):
        tags = sorted(set(m.group(0) for m in self.SPEC_TAG.finditer(_load())))
        self.assertEqual(tags, [], f"spec 名标签回流: {tags}")

    def test_no_line_initial_emphasis_labels(self):
        for line in _load().splitlines():
            self.assertNotRegex(line.strip(), r"^(CRITICAL|IMPORTANT|MANDATORY)\b",
                                f"行首强调标签: {line[:40]}")

    def test_headings_carry_no_labels_or_emphasis(self):
        for line in _load().splitlines():
            if line.startswith("#"):
                self.assertNotIn("**", line, f"标题含强调标记: {line}")
                self.assertNotIn("违反", line, f"标题含违规标签: {line}")

    def test_no_internal_jargon(self):
        text = _load()
        hits = [w for w in self.JARGON if w in text]
        self.assertEqual(hits, [], f"内部黑话回流: {hits}")

    def test_no_incident_narratives(self):
        text = _load()
        self.assertNotIn("事故", text, "事故叙事回流（教训应压成一句白话理由）")
        dates = sorted(set(self.INCIDENT_DATE.findall(text)))
        self.assertEqual(dates, [], f"事故日期引用回流: {dates}")


if __name__ == "__main__":
    unittest.main()
