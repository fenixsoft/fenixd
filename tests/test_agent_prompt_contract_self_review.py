"""agents/self-review.md（每日自省 Agent）提示词契约测试。

锚点只取与措辞无关的稳定 token：占位符、反引号标识符、路径、JSON 键、
字段名、数字阈值、章节主题词。覆盖角色、术语、知识纪律、输入、任务分类、
条目质量标准、调查与归因规则、中途信号、闭环判定、输出、禁止事项各段。
文末无围栏 JSON 输出模板逐字锁定并解析校验键集合。提示词重排结构或改写
措辞时，本测试应不修改即通过；只有契约本身变化（字段、占位符、阈值、
示例路径）才需要改这里。

运行：python -m pytest tests/test_agent_prompt_contract_self_review.py
"""

import json
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

PROMPT_PATH = Path(__file__).resolve().parent.parent / "agents" / "self-review.md"

# 框架会填充的占位符（core/agent_runner/prompt_builder.py::_build_self_review_prompt）
KNOWN_PLACEHOLDERS = {
    "{review_date}", "{daily_summary}", "{todo_md_content}",
    "{todo_entries}", "{out_path}",
}
# 回顾 JSON 顶层键（core/agent_runner/maintenance_runs.py::_read_self_review_out）
TOP_KEYS = {"date", "waste", "mistakes", "improvements", "resolved", "summary"}
# 三类条目数组的元素键（core/todo_format.py::FIELD_LABELS + title）
ENTRY_KEYS = {"title", "impact", "evidence", "analysis", "suggestion"}
# resolved 元素键（maintenance_runs.py run_self_review 归一化）
RESOLVED_KEYS = {"id", "reason"}
# 文末无围栏 JSON 输出模板，逐字锁定（含缩进）
EXPECTED_JSON_BLOCK = """{
  "date": "{review_date}",
  "waste": [{"title": "短标题", "impact": "量化的影响", "evidence": "具体证据", "analysis": "只读核查+评估：已核实事实→根因→与存量工作（SPEC）关系→结论", "suggestion": "建议动作"}],
  "mistakes": [{"title": "短标题", "impact": "...", "evidence": "...", "analysis": "...", "suggestion": "..."}],
  "improvements": [{"title": "短标题", "impact": "...", "evidence": "...", "analysis": "...", "suggestion": "..."}],
  "resolved": [{"id": "日期#小节#序号", "reason": "判定依据（可核实证据）"}],
  "summary": "一句话总结近24小时整体表现"
}"""

# 规范性语句里的固定标签 / 字面量（产出物须原样写出，读侧或渲染侧按字面消费）
FIXED_LABELS = (
    "未核实",             # 核实不了时的标注
    "未定、多假说并存",   # 证据不足以裁决时的根因写法
    "（新增）", "（恶化）",  # 重述既有条目时的标注
    "影响：", "证据：", "建议：",  # todo_format.FIELD_LABELS 渲染标签
    "日期#小节#序号",     # 既有条目 id 形态
    "UTF-8",              # 输出文件编码
)

# 中途信号相关（core/self_review.py 第六节渲染与 _RESCUE_TRACE_PATTERNS）
MIDFLIGHT_TOKENS = (
    "中途信号（含成功 run）",
    "离群",
    "turns", "cost_usd", "duration_seconds",
    "×3",
    "stall", "max_gap",
    "provider switched", "in-place retry", "gave up",
    "fenix-harness.log",
)

# 只读调查可用的命令与路径
READONLY_TOKENS = (
    "`git log`", "`git show`",
    "spec/changes/", "spec/archive/",
    "run_metrics",
    "admin",
)

# 禁止事项里的具体命令 / 路径
FORBIDDEN_OPS = (
    "rm", "shutil.rmtree", "os.remove/unlink", "git clean", "find -delete",
    "basetemp",
    ".fenix/STATE.md", "tasks.md", "spec/changes/",
    "implementer", "verifier", "planner",
    ".fenix/todo.md",
)


def _load() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


def _unfenced_json_block(text: str) -> str:
    """提取无围栏 JSON 模板：列首 `{` 行到列首 `}` 行（含两端）。"""
    lines = text.splitlines()
    starts = [i for i, ln in enumerate(lines) if ln == "{"]
    assert starts, "缺列首 `{` 行（无围栏 JSON 模板）"
    start = starts[-1]
    end = next(i for i in range(start, len(lines)) if lines[i] == "}")
    return "\n".join(lines[start:end + 1])


class _AnchorCase(unittest.TestCase):
    ANCHORS: tuple = ()

    def test_anchors_present(self):
        text = _load()
        for anchor in self.ANCHORS:
            self.assertIn(anchor, text, f"{self.__class__.__name__} 缺锚点: {anchor}")


class TestRole(_AnchorCase):
    """角色：每日自省，从近 24 小时数据识别三类条目，唯一产物是回顾 JSON。"""

    ANCHORS = (
        "Fenix Daily Self-Review Agent",
        "每日自省",
        "{out_path}",
        "近 24 小时",
        "浪费", "失误", "可改进",
    )

    def test_first_line_declares_role(self):
        first = _load().splitlines()[0]
        self.assertTrue(first.startswith("你是 "), "首行应以角色声明开头")

    def test_only_known_placeholders(self):
        """模板不得引入框架未填充的 {snake_case} 占位符（渲染残留告警源）。

        self-review 走独立构建路径，值表只含五个占位符；主路径的
        {harness_notes} 在本路径不填充，模板也不得引用。
        """
        found = set(re.findall(r"\{[a-z_][a-z0-9_]*\}", _load()))
        self.assertEqual(found, KNOWN_PLACEHOLDERS,
                         f"占位符集合漂移: 多出 {sorted(found - KNOWN_PLACEHOLDERS)} "
                         f"缺少 {sorted(KNOWN_PLACEHOLDERS - found)}")


class TestKnowledgeDiscipline(_AnchorCase):
    """知识纪律：index-first，命中下钻，未命中不全量读，无目录静默跳过。"""

    ANCHORS = (
        "spec/knowledge/index.md",
        "spec/knowledge/domains/<域>/_domain.md",
        "spec/knowledge/",
    )

    def test_lane_tweak_present(self):
        """车道微调：起草前对账既有能力，已蒸馏规则不算新发现。"""
        text = _load()
        self.assertRegex(text, r"既有能力")
        self.assertRegex(text, r"不算新发现")


class TestInputs(_AnchorCase):
    """输入：回顾日期 / 数据摘要 / todo 上下文 / 近 3 日既有条目四段注入。"""

    ANCHORS = (
        "{review_date}", "{daily_summary}", "{todo_md_content}", "{todo_entries}",
        ".fenix/todo.md",
        "read_todo=true",
        "闭环判定",
    )

    def test_each_placeholder_on_own_line(self):
        """四个动态段占位符各独占一行，框架整段替换。"""
        lines = _load().splitlines()
        for ph in ("{review_date}", "{daily_summary}", "{todo_md_content}", "{todo_entries}"):
            self.assertIn(ph, lines, f"占位符 {ph} 应独占一行")


class TestCategories(_AnchorCase):
    """任务与分类：浪费 / 失误 / 可改进三类定义。"""

    ANCHORS = (
        "waste", "mistakes", "improvements",
        "秒挂风暴", "重复 run", "空转等待", "plan 丢弃",
        "配置失误", "状态误置", "超时",
        "系统性改进点", "SPEC",
    )


class TestEntryQuality(_AnchorCase):
    """条目质量标准：影响 / 证据 / 建议动作 / 术语即写即释 / 可起草性 / 短标题。"""

    ANCHORS = (
        "复发敞口",                 # 无已发生损失时的量化口径
        "第一句",                   # 影响字段首句规则
        "run_id", "告警 id",
        "这是什么",                 # 裸 ID 前缀要求
        "orphaned_state",           # 术语即写即释示例
        "8742ae7357f9",             # 告警 id 前缀示例
        "未参与该时段工作的新 agent",  # 可起草性标准
        "连续 ≥3 次秒挂进入冷却",   # 可起草性示例
        "title",
        "30 字",                    # 短标题长度上限
        "对象 + 发生了什么 + 后果",
        "Exit 143/-9",              # 斜杠缩写反例
        "impact", "evidence", "suggestion", "analysis",  # 条目四字段名
        "发生了什么 + 多严重",
    )


class TestInvestigationRules(_AnchorCase):
    """调查与归因规则：核实 / 评估 / 归因证据边界 / 时序回源 / 组织顺序。"""

    ANCHORS = (
        "`git log`", "`git show`",
        "fallback_full=true", "total=0",
        "一次性失误", "系统性缺口",
        "互补", "重复", "已覆盖",
        "commit hash",
        "原始汇总行", "run_metrics", "档案重算",
        "整晚总量", "单车道分量",
        "转引", "重新回源",
        "已核实事实", "根因", "结论",
        "3-6 句",
    )

    def test_numbered_steps_contiguous_and_titles_bold(self):
        """「含调查评估」清单编号自 1 起连续，两条纪律条款以粗体条款头在场。"""
        lines = _load().splitlines()
        start = next(i for i, ln in enumerate(lines) if "含调查评估" in ln)
        seg = []
        for ln in lines[start + 1:]:
            if ln.startswith(("- ", "### ", "## ")):
                break
            seg.append(ln)
        numbers = [int(m.group(1)) for m in re.finditer(r"(?m)^\s+(\d+)\. ", "\n".join(seg))]
        self.assertEqual(numbers, list(range(1, len(numbers) + 1)), f"编号不连续: {numbers}")
        self.assertGreaterEqual(len(numbers), 5, "调查清单至少五步")
        for title in ("归因证据边界", "时序聚合断言回源", "组织顺序"):
            self.assertIn(title, "\n".join(seg), f"缺条款标题: {title}")


class TestMidflightSignals(_AnchorCase):
    """中途信号的用法：第六节三类来源，只作证据不产生告警。"""

    ANCHORS = (
        "第 6 节",
        "runs 统计",
        "waste / improvements",
        ">60s",
        "告警",
        "不产生告警",
    )


class TestClosedLoop(_AnchorCase):
    """闭环判定：依据可核实，拿不准不判定，已修正写入 resolved。"""

    ANCHORS = (
        "是否已经被修正",
        "commit hash", "spec 名", "告警 id",
        "`resolved`",
        "id + reason",
    )


class TestOutputBlock(unittest.TestCase):
    """输出：{out_path} JSON，无围栏模板逐字一致且可解析，键集合符合读侧。"""

    def test_json_block_verbatim(self):
        self.assertEqual(_unfenced_json_block(_load()), EXPECTED_JSON_BLOCK)

    def test_json_block_parses_with_expected_keys(self):
        data = json.loads(_unfenced_json_block(_load()))
        self.assertEqual(set(data), TOP_KEYS)
        for field in ("waste", "mistakes", "improvements"):
            self.assertIsInstance(data[field], list)
            self.assertTrue(data[field], f"{field} 示例应含条目")
            for item in data[field]:
                self.assertEqual(set(item), ENTRY_KEYS)
        self.assertEqual(set(data["resolved"][0]), RESOLVED_KEYS)
        self.assertEqual(data["date"], "{review_date}")
        self.assertIsInstance(data["summary"], str)

    def test_out_path_and_encoding(self):
        text = _load()
        self.assertIn("UTF-8", text)
        self.assertIn("resolved", text)
        self.assertIn("summary", text)


class TestProhibitions(_AnchorCase):
    """禁止事项：不建 SPEC、不派 agent、不改源码、不删文件、复跑测试允许。"""

    ANCHORS = FORBIDDEN_OPS


class TestFixedLabels(_AnchorCase):
    """固定标签与字面量：读侧或渲染侧按字面消费，不得改写。"""

    ANCHORS = FIXED_LABELS + MIDFLIGHT_TOKENS + READONLY_TOKENS


class TestPointerReferences(unittest.TestCase):
    """「见「X」」式指向必须命中真实标题（重排后指向不许失效）。"""

    def test_see_references_resolve_to_headings(self):
        text = _load()
        headings = [ln.lstrip("#").strip() for ln in text.splitlines() if ln.startswith("#")]
        for ref in re.findall(r"见「([^」]+)」", text):
            self.assertTrue(any(ref in h for h in headings), f"指向「{ref}」没有对应标题")


class TestStyleRegression(unittest.TestCase):
    """措辞纪律回归：前序清理掉的标签 / 破折号 / spec 代号不得回流。"""

    FORBIDDEN = ("——", "MUST", "（强制）", "CRITICAL", "IMPORTANT", "MANDATORY")
    SPEC_TAG = re.compile(r"\b(?:add|fix|evo|impl|split)-[a-z0-9]+-[a-z0-9][a-z0-9-]+")

    def test_forbidden_tokens_absent(self):
        text = _load()
        for token in self.FORBIDDEN:
            self.assertNotIn(token, text, f"禁用 token 回流: {token}")

    def test_spec_codenames_absent(self):
        m = self.SPEC_TAG.search(_load())
        self.assertIsNone(m, f"spec 代号回流: {m.group(0) if m else ''}")

    def test_no_line_start_severity_tags(self):
        for ln in _load().splitlines():
            self.assertNotRegex(ln.lstrip(), r"^(?:CRITICAL|IMPORTANT|MANDATORY)\b[:：]",
                                f"行首严重度标签回流: {ln[:40]}")


if __name__ == "__main__":
    unittest.main()
