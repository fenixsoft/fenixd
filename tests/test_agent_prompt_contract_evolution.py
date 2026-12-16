"""agents/evolution.md（自进化复核 Agent）提示词契约测试。

此前没有任何测试锁定该文件内容（仅 test_prompt_placeholder_scan 以模板名
路由 WARNING），判定为保护不足。本测试读原文，锚点一律选与措辞无关的稳定
token：占位符、JSON / bash 脚本里的关键标识、字段名、枚举值、数字阈值、
章节主题词。提示词重排结构或改写措辞时，本测试必须不修改即通过；只有契约
本身变化（字段、枚举、占位符、脚本、阈值）才允许改这里。

运行：python -m pytest tests/test_agent_prompt_contract_evolution.py
"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

PROMPT_PATH = REPO_ROOT / "agents" / "evolution.md"

# 框架实际填充的占位符（core/agent_runner/prompt_builder.py::_build_evolution_prompt）
KNOWN_PLACEHOLDERS = frozenset({
    "{todo_sections}", "{pending_entries}", "{out_path}", "{run_id}",
})

# (说明, 必须出现的 token)。与措辞无关：占位符 / 标识符 / 字段名 / 阈值 / 主题词。
ANCHORS = (
    # 输入占位符
    ("就绪项目清单与 todo.md 内容", "{todo_sections}"),
    ("待分析条目清单", "{pending_entries}"),
    ("契约产物路径", "{out_path}"),
    ("框架注入的 run 标识", "{run_id}"),
    # 条目判定对象（```json 契约块）字段与枚举
    ("条目四字段：影响", '"impact"'),
    ("条目四字段：证据", '"evidence"'),
    ("条目四字段：调查评估", '"analysis"'),
    ("条目四字段：建议", '"suggestion"'),
    ("判定对象键", '"verdict"'),
    ("问题是否成立", '"problem_exists"'),
    ("建议是否合理", '"suggestion_sound"'),
    ("是否值得立项", '"worth_spec"'),
    ("结论依据", '"rationale"'),
    ("分析报告字段", '"analysis_md"'),
    ("SPEC 草案字段", '"proposal_md"'),
    ("SPEC 草案字段：spec", '"spec_md"'),
    ("SPEC 草案字段：design", '"design_md"'),
    ("SPEC 草案字段：tasks", '"tasks_md"'),
    ("能力名", '"capability"'),
    ("中文标题字段", '"title_cn"'),
    ("小节三值枚举", "浪费 | 失误 | 可改进"),
    ("判定三值枚举", "yes | no | partial"),
    # analysis_md 固定结构的五个标签 + 原始条目回显
    ("analysis_md 首段", "**简介**："),
    ("analysis_md 问题源", "**问题源**："),
    ("analysis_md 核查依据", "**核查依据**："),
    ("analysis_md 与存量 SPEC 的关系", "**与存量 SPEC 的关系**："),
    ("analysis_md 未核实", "**未核实**："),
    ("analysis_md 原始条目回显标题", "### 原始条目："),
    ("原始条目字段：影响", "- 影响："),
    ("原始条目字段：证据", "- 证据："),
    ("原始条目字段：调查评估", "- 调查评估："),
    ("原始条目字段：建议", "- 建议："),
    # 数字阈值
    ("中文标题长度", "5-25 字"),
    ("简介长度上限", "≤150 字"),
    ("复发门槛", "2 次"),
    ("归档查重命令", "ls spec/archive/ | tail -30"),
    ("在途查重命令", "ls spec/changes/"),
    ("后台子代理默认等待上限", "600 秒"),
    # 立项门槛与查重
    ("立项闸门拦截后的状态", "analyzed"),
    ("草稿作废状态", "draft_failed"),
    ("同主题在途的 rationale 注记", "同主题 <spec 名> 在途，先观察其效果"),
    ("框架层问题的写法", "在处置 `<spec 名>` 时暴露"),
    ("无既有 SPEC 时的写法", "无既有 SPEC 覆盖"),
    # SPEC 文本格式
    ("kebab-case 正则", "^[a-z0-9][a-z0-9-]*$"),
    ("SPEC 名前缀约束", "evo- 前缀"),
    ("Docs Impact 段", "## Docs Impact"),
    ("Docs Impact 字段：文档", "impacted_docs:"),
    ("Docs Impact 字段：知识页", "knowledge_pages:"),
    ("Docs Impact 字段：无影响理由", "no_impact: <非空理由>"),
    ("Docs Impact 骨架出处", "schemas/spec-driven/templates/proposal.md"),
    ("Deliverables 段", "## Deliverables"),
    ("Deliverables kind 枚举", "new|modify|delete|reference"),
    ("任务分组标题形态", "## <编号>. <标题>"),
    ("任务行形态", "- [ ] <组号>.<序号> <任务>"),
    ("验证链产物：场景集", "test_scenarios.json"),
    ("验证链产物：持久化场景集", "scenarios.json"),
    ("验证链产物：验证报告", "report.json"),
    ("验证链产物：进度目录", ".fenix/verify-progress/<spec>/"),
    ("验证链产物：规划评审结果", "planner-judge"),
    ("落盘 .spec.yaml", ".spec.yaml"),
    # 执行模式
    ("子代理工具", "Task"),
    ("逐条复核", "逐条复核"),
    ("串行降级", "串行降级"),
    ("串行降级标记值", "no-task-tool"),
    ("无法核实标注", "未核实"),
    # 分片 / 并入 / 自检
    ("分片目录", "{out_path}.parts/"),
    ("自检通过标记", "SPEC_OK"),
    ("落盘同源 lint 模块", "core/deliverables.py"),
    ("收尾校验命令", "python3 -m json.tool {out_path} > /dev/null && echo OK"),
    ("分片清理命令", "rm -rf {out_path}.parts"),
    ("契约顶层键：items", '"items"'),
    ("契约顶层键：degraded", '"degraded"'),
    ("契约顶层键：run_id", '"run_id"'),
    ("章节主题：查重", "查重"),
    ("章节主题：分片", "分片"),
    ("章节主题：并入", "并入"),
    ("章节主题：自检", "自检"),
)

# 不得再出现的措辞（统一格式与语言风格的硬性要求）
FORBIDDEN = (
    ("破折号", "——"),
    ("英文强度词", "MUST"),
    ("强制括注", "（强制）"),
    ("SPEC 名标签", r"\b(?:add|evo|fix|move)-[a-z][a-z0-9-]*"),
)
# 行首不得出现的强调标签
LINE_START_LABEL_RE = re.compile(r"(?m)^\s*(?:[-*]\s*)?(CRITICAL|IMPORTANT|MANDATORY)\b")

# 与措辞无关的关键脚本行（bash 围栏内，逐字在场）
SCRIPT_LINES = (
    "python3 - <<'PY'",
    'sys.path.insert(0, ".fenix")',
    "from core.deliverables import lint_declared, lint_tasks_parseable",
    'sorted(glob.glob("{out_path}.parts/*.json"))',
    "lint_declared(d, root) + lint_tasks_parseable(d, root)",
    '"SPEC_OK"',
    'out = "{out_path}"',
    'parts = sorted(glob.glob(out + ".parts/*.json"))',
    'json.dump({"run_id": "<RUN_ID>", "degraded": <DEGRADED>, "items": items},',
    "ensure_ascii=False, indent=2",
    'print("merged", len(items), "items ->", out)',
)


def _text() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


def _lines() -> list:
    return _text().splitlines()


def _fences(text: str) -> list:
    """按 CommonMark 语义扫描围栏：返回 [(行号, 开/闭, 标记长度, 信息串)]。

    四反引号围栏内的三反引号行是内容，不是围栏；同字符且不短于开栏标记、
    且不带信息串的行才闭栏。
    """
    out = []
    lines = text.splitlines()
    open_len = 0
    for lineno, line in enumerate(lines, start=1):
        m = re.match(r"^(`{3,})(.*)$", line)
        if not m:
            continue
        run, info = m.group(1), m.group(2).strip()
        if open_len == 0:
            out.append((lineno, "open", len(run), info))
            open_len = len(run)
        elif len(run) >= open_len and not info:
            out.append((lineno, "close", len(run), info))
            open_len = 0
    return out


def _bash_blocks(text: str) -> list:
    return re.findall(r"```bash\n(.*?)\n```", text, flags=re.S)


def _heredoc_body(block: str) -> str:
    m = re.search(r"<<'PY'\n(.*?)\nPY\n?", block, flags=re.S)
    assert m, "bash 块缺 python3 - <<'PY' … PY 体"
    body = m.group(1)
    body = body.replace("{out_path}", "/tmp/evo-out/out-run-1.json")
    body = body.replace("<RUN_ID>", "run-1").replace("<DEGRADED>", "null")
    return body


class TestAnchors(unittest.TestCase):
    def test_anchor_count_is_sufficient(self):
        """锚点总数 ≥ 20 是保护下限。"""
        self.assertGreaterEqual(len(ANCHORS), 20)

    def test_all_anchor_tokens_present(self):
        text = _text()
        missing = [label for label, token in ANCHORS if token not in text]
        self.assertEqual(missing, [], f"evolution.md 缺少锚点：{missing}")

    def test_single_h1_and_role_line(self):
        """有且仅有一个一级标题；正文首句声明角色（复核者、非实现者）。"""
        lines = _lines()
        h1 = [ln for ln in lines if ln.startswith("# ")]
        self.assertEqual(len(h1), 1, f"须恰有一个 H1：{h1}")
        self.assertEqual(lines[0], h1[0], "H1 须是文件首行")
        self.assertRegex(_text(), r"(?m)^你是.*复核者")

    def test_placeholders_known_and_present(self):
        """占位符集合与框架填充键一致，不得引入未填充的 {snake_case} 占位符。"""
        text = _text()
        found = set(re.findall(r"\{[a-z_][a-z0-9_]*\}", text))
        self.assertEqual(found, KNOWN_PLACEHOLDERS,
                         f"占位符集合漂移：多出 {sorted(found - KNOWN_PLACEHOLDERS)}，"
                         f"缺少 {sorted(KNOWN_PLACEHOLDERS - found)}")
        for ph in ("{todo_sections}", "{pending_entries}"):
            self.assertGreaterEqual(text.count(ph), 1, f"{ph} 缺失")

    def test_no_forbidden_wording(self):
        """不得再出现破折号、MUST、强制括注、SPEC 名标签、行首强调标签。"""
        text = _text()
        for label, pat in FORBIDDEN:
            m = re.search(pat, text)
            self.assertIsNone(m, f"仍含{label}：{m.group(0) if m else pat!r}")
        m = LINE_START_LABEL_RE.search(text)
        self.assertIsNone(m, f"行首强调标签回流：{m.group(0) if m else ''}")

    def test_no_forbidden_tokens_in_headings(self):
        """标题不含 SPEC 名标签、MUST、强制括注、破折号。"""
        for ln in _lines():
            if ln.startswith("#"):
                for label, pat in FORBIDDEN:
                    self.assertNotRegex(ln, pat, f"标题含{label}：{ln}")


class TestFences(unittest.TestCase):
    def test_all_fences_paired(self):
        """每个围栏开闭成对：四反引号围栏、三反引号围栏（含嵌套）均不悬空。"""
        fences = _fences(_text())
        self.assertEqual(len(fences) % 2, 0, f"围栏行数为奇数（有未闭合围栏）：{fences}")
        for (l1, k1, n1, _), (l2, k2, n2, _) in zip(fences[0::2], fences[1::2]):
            self.assertEqual((k1, k2), ("open", "close"), f"围栏配对错位：{l1} / {l2}")
            self.assertEqual(n1, n2, f"围栏标记长度不一致：{l1}({n1}) / {l2}({n2})")

    def test_four_backtick_fences_wrap_nested_yaml(self):
        """两个 ````markdown 围栏（analysis_md 模板、tasks_md 骨架）各包住一个 ``` 子围栏。"""
        text = _text()
        fences = _fences(text)
        quad = [(l, k) for l, k, n, _ in fences if n == 4]
        self.assertEqual([k for _, k in quad], ["open", "close", "open", "close"],
                         f"四反引号围栏须恰有两对且配对：{quad}")
        # 嵌套关系：tasks_md 骨架内的 ```yaml 子围栏位于第二对四反引号围栏之间，
        # 且自身成对（CommonMark：四反引号围栏内的三反引号行是内容）
        lines = _lines()
        yaml_open = [i for i, ln in enumerate(lines, start=1) if ln.startswith("```yaml")]
        self.assertEqual(len(yaml_open), 1, f"须恰有一个 ```yaml 子围栏：{yaml_open}")
        self.assertTrue(quad[2][0] < yaml_open[0] < quad[3][0],
                        "```yaml 子围栏须嵌套在第二个 ````markdown 围栏内")
        inner = lines[yaml_open[0]:quad[3][0] - 1]
        self.assertEqual(inner.count("```"), 1, "```yaml 子围栏须在四反引号围栏内闭合")

    def test_expected_top_level_blocks(self):
        """顶层 ``` 块恰为：json 契约、json 产物结构、bash 自检、bash 并入。"""
        text = _text()
        fences = _fences(text)
        quad_close = [l for l, k, n, _ in fences if k == "close" and n == 4]
        tops = []
        in_quad = False
        for l, k, n, info in fences:
            if n == 4:
                in_quad = k == "open"
                continue
            if not in_quad and k == "open":
                tops.append(info)
        self.assertEqual(tops, ["json", "json", "bash", "bash"], f"顶层围栏块：{tops}")
        self.assertEqual(len(quad_close), 2)

    def test_analysis_md_template_shape(self):
        """````markdown 模板以 **简介**： 打头、### 原始条目： 殿后，五标签顺序固定。"""
        text = _text()
        blocks = re.findall(r"````markdown\n(.*?)\n````", text, flags=re.S)
        self.assertEqual(len(blocks), 2, "须恰有两个 ````markdown 块")
        tpl = blocks[0]
        self.assertTrue(tpl.startswith("**简介**："), "analysis_md 模板须以 **简介**： 开头")
        labels = ["**简介**：", "**问题源**：", "**核查依据**：",
                  "**与存量 SPEC 的关系**：", "**未核实**：", "### 原始条目："]
        pos = [tpl.index(x) for x in labels]
        self.assertEqual(pos, sorted(pos), f"analysis_md 标签顺序错乱：{labels}")
        self.assertNotIn("\n# ", tpl, "analysis_md 模板不得含一级标题")

    def test_tasks_md_skeleton_shape(self):
        """tasks_md 骨架：首个 ## Deliverables + fenced yaml 两行条目 + 编号分组任务行。"""
        text = _text()
        blocks = re.findall(r"````markdown\n(.*?)\n````", text, flags=re.S)
        skel = blocks[1]
        self.assertTrue(skel.startswith("## Deliverables"), "骨架须以 ## Deliverables 开头")
        self.assertIn("```yaml\n- path: core/xxx/yyy.py\n  kind: modify\n"
                      "- path: tests/test_xxx.py\n  kind: new\n```", skel)
        self.assertRegex(skel, r"(?m)^## 1\. ")
        self.assertRegex(skel, r"(?m)^## 2\. ")
        self.assertIn("- [ ] 1.1 ", skel)
        self.assertIn("- [ ] 2.1 ", skel)


class TestScripts(unittest.TestCase):
    def test_key_script_lines_present(self):
        text = _text()
        for line in SCRIPT_LINES:
            self.assertIn(line, text, f"关键脚本行缺失：{line}")

    def test_bash_scripts_are_valid_python(self):
        """两段 bash 围栏的 heredoc 体在占位符替换后可编译（顶格、无缩进损伤）。"""
        blocks = _bash_blocks(_text())
        self.assertEqual(len(blocks), 2, "须恰有两个 ```bash 脚本块")
        for block in blocks:
            body = _heredoc_body(block)
            self.assertFalse(body.startswith((" ", "\t")),
                             "脚本首行须顶格（整体缩进会致 IndentationError）")
            compile(body, "<evolution-script>", "exec")

    def test_self_check_and_merge_semantics(self):
        """自检脚本扫全部分片并对 tasks_md 跑两项 lint、末行打印 SPEC_OK/SPEC_BAD；
        并入脚本按 sorted(glob) 合并并写三键契约。两脚本按内容识别，不锁先后顺序。"""
        blocks = _bash_blocks(_text())
        lint = [b for b in blocks if "lint_declared" in b]
        merge = [b for b in blocks if "json.dump" in b]
        self.assertEqual(len(lint), 1, "须恰有一个自检脚本")
        self.assertEqual(len(merge), 1, "须恰有一个并入脚本")
        lint, merge = lint[0], merge[0]
        self.assertIn('print("SPEC_BAD " + str(len(bad)) if bad else "SPEC_OK")', lint)
        self.assertIn('str(t).strip()', lint)
        self.assertIn('"tasks.md"', lint)
        self.assertIn('with open(out, "w", encoding="utf-8") as f:', merge)

    def test_final_contract_shape(self):
        """产物结构块：run_id 占位符照抄、degraded 二态、items 为条目判定对象列表。"""
        text = _text()
        blocks = re.findall(r"```json\n(.*?)\n```", text, flags=re.S)
        self.assertEqual(len(blocks), 2, "须恰有两个 ```json 块（条目判定、产物结构）")
        final = blocks[1]
        self.assertIn('"run_id": "{run_id}"', final)
        self.assertIn('"no-task-tool"', final)
        self.assertIn('"items"', final)
        self.assertIn("<RUN_ID>", text)
        self.assertIn("<DEGRADED>", text)

    def test_item_contract_shape(self):
        """条目判定块：worth_spec 真则 spec 必填、否则 null 的两态在 JSON 文本中可辨。"""
        item = re.findall(r"```json\n(.*?)\n```", _text(), flags=re.S)[0]
        self.assertIn('"worth_spec": true 或 false', item)
        self.assertIn('"spec": null 或 {', item)
        for key in ("id", "project", "date_section", "section", "title", "impact",
                    "evidence", "analysis", "suggestion", "verdict", "rationale",
                    "analysis_md", "spec", "name", "capability", "title_cn",
                    "proposal_md", "spec_md", "design_md", "tasks_md"):
            self.assertIn(f'"{key}":', item, f"条目判定块缺键 {key}")


class TestSectionReferences(unittest.TestCase):
    def test_cross_reference_targets_exist(self):
        """「…」形交叉引用指向的节名须真实存在为标题。"""
        text = _text()
        headings = {m.group(1).strip() for m in re.finditer(r"(?m)^#{2,3}\s+(.+)$", text)}
        refs = set(re.findall(r"「([^」]{2,20})」", text))
        # 仅校验明确以「见」引导的引用
        see_refs = set(re.findall(r"见「([^」]+)」", text)) | set(
            re.findall(r"与「([^」]+)」", text))
        for ref in see_refs:
            self.assertTrue(
                any(ref == h or ref in h for h in headings),
                f"交叉引用「{ref}」无对应标题；现有标题：{sorted(headings)}")

    def test_step_numbering_contiguous(self):
        """每个标题节内的有序列表步骤编号从 1 起连续，不得跳号（步骤互引的可信前提）。"""
        sections = re.split(r"(?m)^#{1,6}\s.*$", _text())
        for sec in sections:
            nums = [int(m.group(1)) for m in re.finditer(r"(?m)^(\d+)\. ", sec)]
            if nums:
                self.assertEqual(nums, list(range(1, len(nums) + 1)),
                                 f"步骤编号不连续：{nums}")


if __name__ == "__main__":
    unittest.main()
