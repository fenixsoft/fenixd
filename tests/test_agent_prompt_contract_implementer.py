"""agents/implementer.md（实现者 Agent）提示词契约测试。

锚点只取与措辞无关的稳定 token：占位符、反引号标识符、路径、JSON 键、
status 枚举值、阈值、章节主题关键词。覆盖角色、工作流程、知识纪律、任务勾选
纪律、结果文件、环境阻塞止损、修复轮探针义务、UI 原型绑定、交互契约、宿主
变更、工作目录、后台任务各段。提示词重排结构或改写措辞时，本测试应不修改
即通过；只有契约本身变化（字段、枚举、占位符、示例路径、阈值、注入段标题）
才需要改这里。

与既有测试的分工：tests/test_agent_prompt_files.py 锁定勾选纪律与
verify-progress 消歧的整句措辞，tests/test_impl_env_blocker_stop_loss.py 锁定
止损四要素措辞，tests/test_fenix_prototype.py 锁定 UI 原型绑定契约措辞，
tests/test_prompt_harness_notes.py 逐字节锁定 {harness_notes} 所在句。本文件
补齐其余章节的锚点覆盖、禁用 token 不回流、围栏配对与「见「X」」引用可解析。

运行：python3 -m pytest tests/test_agent_prompt_contract_implementer.py
"""

import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

ROOT = Path(__file__).resolve().parent.parent
PROMPT_PATH = ROOT / "agents" / "implementer.md"

# 框架会填充的占位符（core/agent_runner/prompt_builder.py::_fill_placeholders，
# implementer 车道只装配这三个键，其余键不预填）。
KNOWN_PLACEHOLDERS = {"{spec_name}", "{spec_dir}", "{harness_notes}"}

# harness 注入位所在句（tests/test_prompt_harness_notes.py 逐字节锁定填充后原句）。
HARNESS_NOTES_SENTENCE = "在非交互派发（{harness_notes}）下不产生唤醒"

# 结果文件 .fenix-run-result.json 顶层 status 枚举（runner._IMPL_RESULT_STATUSES 同源）。
TOP_STATUS_ENUM = ("success", "partial", "error")

# findings 条目类型白名单（prompt_builder.IMPL_FINDINGS_TYPE_WHITELIST 同源）。
FINDINGS_TYPE_ENUM = ("acceptance-deviation", "pending-interaction", "deliverable-dispute")

# 修复轮探针标注字段（repair_claim_gate.REPAIR_PROBE_FIELD 与三个键同源）。
REPAIR_PROBE_KEYS = ("scenario_id", "fingerprint", "matches_dispatch")

# 宿主变更登记元素字段（result_gate.HOST_CHANGE_FIELDS 同源的中文描述键）。
HOST_CHANGE_KEYS = ("host_changes.json", "`host_changes`")

# 勾选纪律 findings 条目形状（与 prompt_builder.acceptance_deviation_discipline_section
# 渲染的单源字符串逐字一致）。
DEVIATION_ENTRY = ('{"type": "acceptance-deviation", "task": "<任务id>", '
                   '"literal": "<未满足的字面验收>", "substitute": "<实际替代方式>", '
                   '"evidence": "<替代证据路径>"}')
PENDING_INTERACTION_ENTRY = ('"findings": [{"type": "pending-interaction", '
                             '"element": "<元素标识>", "current": "<现状>", '
                             '"suggestion": "<建议行为>"}]')
DELIVERABLE_DISPUTE_ENTRY = ('{"type": "deliverable-dispute", "element": "<路径>", '
                             '"current": "守卫判其为必需交付物", '
                             '"suggestion": "<应归 reference 的依据>"}')
REPAIR_PROBE_ENTRY = ('{"repair_probe": {"scenario_id": "<被修场景id>", '
                      '"fingerprint": "<探针失败签名摘要>", '
                      '"matches_dispatch": <探针签名与派单指纹是否一致>}}')


def _load() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


def _heading_name(name: str) -> str:
    """去掉标题里的括注：结果文件硬门（实现者收工契约）→ 结果文件硬门。"""
    return re.sub(r"（[^）]*）", "", name).strip()


def _local_headings(text: str) -> set:
    return {
        _heading_name(m.group(1))
        for m in re.finditer(r"(?m)^#{2,3}\s+(.+?)\s*$", text)
    }


def _heading_lines(text: str) -> list:
    """返回文本中全部 ## 标题行（去尾空白），用于按出现次数区分模板与注入段。"""
    return [m.group(0).strip() for m in re.finditer(r"(?m)^##\s+.+?\s*$", text)]


def _collect_injected_headings() -> tuple:
    """构建后的 implementer 提示词里的注入段标题。

    返回 (仅注入段, 全部)。模板自身的 ## 标题行会原样出现在构建后的提示词里，
    按标题行出现次数做差（构建后 - 模板）才能把「模板与注入段同名」识别为注入段。
    """
    import shutil
    from collections import Counter

    from test_agent_runner import make_runner

    tmp = Path(tempfile.mkdtemp(prefix="impl-contract-"))
    try:
        proot = tmp / "proj"
        spec_dir = proot / "spec" / "changes" / "demo"
        spec_dir.mkdir(parents=True)
        (spec_dir / "tasks.md").write_text("# Tasks\n\n- [ ] 1.1 do it\n",
                                          encoding="utf-8")
        prompt = make_runner(proot)._prompt_builder._build_prompt("demo", "implementer")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    built = Counter(_heading_lines(prompt))
    template = Counter(_heading_lines(_load()))
    injected_only = built - template
    all_names = {_heading_name(line.lstrip("#").strip()) for line in built}
    injected_names = {_heading_name(line.lstrip("#").strip()) for line in injected_only}
    return injected_names, all_names


class _AnchorCase(unittest.TestCase):
    ANCHORS: tuple = ()

    def test_anchors_present(self):
        text = _load()
        for anchor in self.ANCHORS:
            self.assertIn(anchor, text, f"{self.__class__.__name__} 缺锚点: {anchor}")


class TestRole(_AnchorCase):
    """角色：在 worktree 内实现 SPEC 并申报结果，不改 .fenix/STATE.md。"""

    ANCHORS = (
        "Fenix Implementer Agent",   # 角色名
        "{spec_dir}",                # 被实现的 SPEC 目录
        "{spec_name}",               # 提交信息与结果文件里的 SPEC 名
        ".fenix/STATE.md",           # 只读边界
        "worktree",                  # 实现落点
        ".fenix-run-result.json",    # 申报载体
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

    def test_harness_notes_exactly_once_in_sentence(self):
        """{harness_notes} 恰出现一次，且仍在被逐字节锁定的那句里。"""
        text = _load()
        self.assertEqual(text.count("{harness_notes}"), 1)
        self.assertIn(HARNESS_NOTES_SENTENCE, text)


class TestWorkflow(_AnchorCase):
    """工作流程：读 SPEC、逐任务实现、测试、提交、勾选。"""

    ANCHORS = (
        "{spec_dir}/proposal.md",
        "{spec_dir}/design.md",
        "{spec_dir}/specs/",          # 规格目录（通配符写法不计）
        "{spec_dir}/tasks.md",
        "- [ ]",                      # 未勾选任务标记
        "- [x]",                      # 已勾选任务标记
        "stub",                       # 不得写桩
        "[fenix] {spec_name}:",       # 提交信息格式
        "bin/run_full_suite.py --timeout 3600",   # 全量回归有界入口
        "pytest tests/ -q",                        # 全量回归命令
        "--baseline",                 # 存量/引入归类
        ".gitignore",                 # 运行时落盘路径的忽略覆盖
        "git status",                 # 提交前自查
    )


class TestKnowledgeDiscipline(_AnchorCase):
    """知识纪律：index-first，命中才下钻，缺席静默跳过。"""

    ANCHORS = (
        "spec/knowledge/index.md",
        "spec/knowledge/domains/<域>/_domain.md",
        "静默跳过",
    )


class TestCheckDiscipline(_AnchorCase):
    """任务勾选纪律：字面验收未满足不勾选，替代验收三件事，unattainable 诚实退出。"""

    ANCHORS = (
        "以 X 替代验收",
        "acceptance-deviation",
        "不允许勾选",
        '"task"', '"literal"', '"substitute"', '"evidence"',
        "unattainable",
        "`findings`",
        "`unfinished`",
        "`completed_tasks`",
        "merge-back",                 # 任务行注解随合并留存
        "partial",
    )

    def test_deviation_entry_shape(self):
        self.assertIn(DEVIATION_ENTRY, _load())

    def test_literal_acceptance_not_met_cannot_check(self):
        self.assertRegex(_load(), r"字面验收[^。\n]{0,12}\*\*不允许\*\*勾选")


class TestResultFile(_AnchorCase):
    """结果文件：worktree 根 .fenix-run-result.json，status 三态与三种形状。"""

    ANCHORS = (
        '"status": "success", "spec": "{spec_name}"',
        '"status": "partial", "spec": "{spec_name}"',
        '"status": "error", "spec": "{spec_name}", "error": "<错误描述>"',
        '"summary"',
        '"completed_tasks"',
        '"unfinished"',
        "3 次",                        # 同一错误 3 次修不好转 error
    )

    def test_status_enum_complete(self):
        text = _load()
        for status in TOP_STATUS_ENUM:
            self.assertIn(f'"{status}"', text, f"结果文件缺 status 枚举 {status}")

    def test_partial_registers_unfinished(self):
        self.assertRegex(_load(), r'"status": "partial".{0,80}"unfinished"')


class TestStopLoss(_AnchorCase):
    """环境阻塞止损：连续 ≥3 次按尝试计数冻结，fallback 优先，无 fallback 转 partial。"""

    ANCHORS = (
        "环境阻塞止损",
        "≥3 次失败尝试",
        "按**尝试次数**计数",
        "不按错误签名",
        "fallback 条款",
        "有 fallback 先走 fallback",
        "继续完成其余任务",
        "内核级/镜像级不可逆改造",
        "救单个验证场景",
        "幂等的环境预置不受此限",
        "verify.yaml",                # 环境缺口的正规出口
    )


class TestHostChanges(_AnchorCase):
    """宿主变更：先备份后变更，即时登记 host_changes.json，收尾汇总与回滚指引。"""

    ANCHORS = (
        "host_changes.json",
        "`host_changes`",
        "modinfo",
        "dpkg -l",
        "回滚指引",
        "用户态",
    )


class TestRepairProbe(_AnchorCase):
    """修复轮探针义务：针对加载了修复的产物，verification.repair_probe 三键。"""

    ANCHORS = (
        "repair_probe",
        "scenario_id",
        "fingerprint",
        "matches_dispatch",
        "`verification`",
        "缺探针标注",                  # 框架拒收文案
        "失败指纹未变化",              # 框架拒收文案
        "派单",
    )

    def test_repair_probe_entry_shape(self):
        self.assertIn(REPAIR_PROBE_ENTRY, _load())

    def test_repair_probe_keys_in_entry(self):
        for key in REPAIR_PROBE_KEYS:
            self.assertIn(f'"{key}"', _load(), f"repair_probe 缺键 {key}")


class TestUiPrototype(_AnchorCase):
    """UI 原型绑定：SPEC 声明原型为 UI 真相源时以原型为准，冲突升级裁决。"""

    ANCHORS = (
        "specs/<spec>/prototype/",
        "data-proto-id",
        "Scenario 声明",
        "界面以 prototype/ 为准",
        "无约束力",
    )


class TestInteractionContract(_AnchorCase):
    """交互契约：可交互元素须有 SPEC 定义或声明纯展示，否则登记 findings。"""

    ANCHORS = (
        "交互契约",
        "pending-interaction",
        "deliverable-dispute",
        "纯展示",
        "待裁决交互",
        '"element"', '"current"', '"suggestion"',
    )

    def test_pending_interaction_entry_shape(self):
        self.assertIn(PENDING_INTERACTION_ENTRY, _load())

    def test_deliverable_dispute_entry_shape(self):
        self.assertIn(DELIVERABLE_DISPUTE_ENTRY, _load())

    def test_findings_type_enum_complete(self):
        text = _load()
        for ftype in FINDINGS_TYPE_ENUM:
            self.assertIn(ftype, text, f"findings 缺类型枚举 {ftype}")


class TestWorkdir(_AnchorCase):
    """工作目录：worktree 内相对路径；主树不可写；verify-progress 限 worktree 内。"""

    ANCHORS = (
        "**worktree 内**的 `.fenix/verify-progress/`",   # 例外目录（锁定整句）
        "不是主树的同名目录",
        "产物硬门判为「报告缺失」",
        "/root/fenixd/",             # 主树绝对路径示例
        "相对路径",
        ".fenix/verify-progress/",
    )

    def test_no_unqualified_legacy_phrasing(self):
        legacy = "验证进度目录 `.fenix/verify-progress/`（框架已显式授权）"
        self.assertNotIn(legacy, _load())


class TestBackgroundTasks(_AnchorCase):
    """后台任务：非交互派发无唤醒、完成通知不送达、后台启动等于启动即忘。"""

    ANCHORS = (
        "ScheduleWakeup",
        HARNESS_NOTES_SENTENCE,
        "启动即忘",
        "600s",                      # 工具上限
    )


class TestSectionOrder(unittest.TestCase):
    """结构顺序：止损块在正文中段（修复轮探针义务之前），不在文末孤段。"""

    # 探针义务节的独有标记（repair_probe 字段名在结果文件字段表里也会出现，
    # 不能用它定位节位置）。
    PROBE_SECTION_MARK = "缺探针标注"

    def test_stop_loss_before_repair_probe(self):
        text = _load()
        self.assertLess(text.index("≥3 次失败尝试"), text.index(self.PROBE_SECTION_MARK))

    def test_stop_loss_not_at_tail(self):
        """止损块之后仍有其它二级章节（非文末孤段）。"""
        text = _load()
        tail = text[text.index("≥3 次失败尝试"):]
        self.assertRegex(tail, r"(?m)^##\s")


class TestFences(unittest.TestCase):
    """围栏配对：开闭数量相等。"""

    def test_fences_paired(self):
        fence_lines = [ln for ln in _load().splitlines()
                       if re.match(r"^\s*```", ln)]
        self.assertEqual(len(fence_lines) % 2, 0, "围栏开闭不成对")


class TestSectionReferences(unittest.TestCase):
    """「X」指向必须可解析：本文标题、注入段标题，或所引文件的真实标题。"""

    @classmethod
    def setUpClass(cls):
        cls.text = _load()
        cls.local_headings = _local_headings(cls.text)
        cls.injected_only, cls.injected_headings = _collect_injected_headings()

    # 只把带指向词的「X」当作章节引用：见「X」/ 段「X」/ 以「X」为准 /「X」段 /
    #「X」一节，以及「A」「B」…「Z」等 这类连续并列的段名清单。
    # 「报告缺失」「纯展示、不可交互」这类普通引号短语不在此列。
    EXTERNAL_REF = re.compile(r"`([\w./-]+\.md)`「([^」]+)」")
    INTERNAL_REF = re.compile(
        r"(?:见|注入段|段)「([^」]+)」|以「([^」]+)」为准|「([^」]+)」(?:段|一节|节)"
        r"|「([^」]+)」(?=「|等)"
    )

    def test_external_section_references_resolve(self):
        """`path.md`「X」：X 必须是该文件的二级/三级标题（去掉括注后比较）。"""
        for path, name in self.EXTERNAL_REF.findall(self.text):
            with self.subTest(ref=f"{path}「{name}」"):
                target = ROOT / path
                self.assertTrue(target.is_file(), f"被引用文件不存在: {path}")
                headings = _local_headings(target.read_text(encoding="utf-8"))
                self.assertIn(name, headings, f"{path} 中不存在标题「{name}」")

    def test_internal_references_resolve(self):
        """本文内的「X」指向：必须是本文标题或注入段标题。"""
        external = {name for _, name in self.EXTERNAL_REF.findall(self.text)}
        names = {a or b or c or d for a, b, c, d in self.INTERNAL_REF.findall(self.text)}
        unresolved = [
            n for n in names
            if n not in external
            and n not in self.local_headings
            and n not in self.injected_headings
        ]
        self.assertEqual(unresolved, [], f"无法解析的「X」指向: {unresolved}")

    def test_injected_headings_collected(self):
        """注入段采集有效：构建后的 implementer 提示词至少含任务进度契约与结果文件硬门。"""
        for heading in ("任务进度契约", "结果文件硬门"):
            self.assertIn(heading, self.injected_only,
                          f"构建后的提示词缺少注入段「{heading}」（builder 标题已变？）")

    def test_template_headings_do_not_collide_with_injected(self):
        """模板自有的 ## 标题不得与注入段同名，保证「见注入的「X」段」指向唯一。"""
        collide = sorted(self.local_headings & self.injected_only)
        self.assertEqual(collide, [], f"模板标题与注入段同名，引用指向不唯一: {collide}")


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
                self.assertNotIn("IMPORTANT", line)
                self.assertNotIn("（强制）", line)


if __name__ == "__main__":
    unittest.main()
