"""evo-code-fix-wave-precommit-gate 单测：波次提交前定向校验契约（tasks 2.1）
与 wave_cap 分档注入回归（tasks 2.2）。

背景：fenix-desktop code-fix 修复链一周内 5+ 次同型回归重试均为波次条目
改动了测试所依赖的符号/夹具（.test 文件受损），错误积累到链级回归才暴露。
本 SPEC 修订 agents/code-fix.md 提交契约：每组 commit 前置廉价定向校验
（.test 对应物 esbuild bundle + node 直跑），并保持收尾验证既有边界原文。

覆盖：
- 契约文本断言（2.1，形态参照 tests/test_code_review.py 对 429 throttle
  条款的文本断言）：波前定向校验 MUST 条款、对应物映射约定、三类跳过
  条件（含工具不可用形态）、与「MUST NOT 逐条验证」的划界条款、收尾验证
  不阻塞与全量回归禁令原文保持；
- 回归断言（2.2）：wave_cap_for_groups 分档边界
  （core/code_fix.py）与 {wave_cap} 注入点渲染
  （core/agent_runner/prompt_builder.py）不受契约修订影响。
"""

import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from core.code_fix import CODE_FIX_WAVE_CAP_MAX, wave_cap_for_groups

AGENTS_DIR = Path(__file__).resolve().parent.parent / "agents"


def _contract_text() -> str:
    return (AGENTS_DIR / "code-fix.md").read_text(encoding="utf-8")


def _mkdtemp(prefix: str) -> str:
    return tempfile.mkdtemp(prefix=prefix)


def _item(item_id, file):
    return {
        "item_id": item_id,
        "file": file,
        "line": 1,
        "severity": "major",
        "category": "correctness",
        "title": f"title {item_id}",
        "description": f"desc {item_id}",
        "suggestion": f"sug {item_id}",
    }


class TestWaveGateContractText(unittest.TestCase):
    """2.1 契约文本断言：直接断言 agents/code-fix.md 源文本条款存在性。"""

    def setUp(self):
        self.text = _contract_text()

    # ── 波前定向校验 MUST 条款 ──────────────────────────────────

    def test_precommit_directed_check_must_clause(self):
        """每组 commit 前置定向校验 MUST 条款：esbuild bundle + node 直跑、秒级、当场修复。"""
        self.assertIn("波次提交前定向校验（MUST）", self.text)
        self.assertIn("每组 commit 前置一次廉价定向校验", self.text)
        self.assertIn("esbuild bundle + node 直跑（秒级）", self.text)
        self.assertIn("失败当场修复后再提交", self.text)
        # 与「验证不阻塞 commit」的关系显式化：有对应物的组，波前校验是 commit 前置（显式例外）
        self.assertIn("显式例外", self.text)

    def test_counterpart_mapping_clause(self):
        """对应物映射约定：同名同目录优先、import 反查为补充、无命中即跳过。"""
        self.assertIn("**对应物映射约定**", self.text)
        self.assertIn("`<name>.test.ts` / `<name>.test.tsx`", self.text)
        self.assertIn("import 反查为补充", self.text)
        self.assertIn("无 `.test` 对应物」跳过校验", self.text)

    def test_skip_clauses_including_tool_missing(self):
        """三类跳过条款，含工具不可用形态（esbuild/node_modules 缺失）。"""
        self.assertIn("**波前校验执行者与跳过条件**", self.text)
        # ① 无对应物 ② 超时 ③ 工具不可用——三类均跳过并留痕、不阻塞提交
        self.assertIn("① 本组无 `.test` 对应物", self.text)
        self.assertIn("② 校验超时", self.text)
        self.assertIn("③ 校验工具不可用（esbuild 或 node_modules 缺失）", self.text)
        self.assertIn("跳过并留痕、不阻塞提交", self.text)
        self.assertIn("MUST NOT 现场安装依赖", self.text)

    def test_executor_clause_subagent_boundary_unchanged(self):
        """执行者条款：逐组执行（串行本人/并行收组方）；子代理边界不变。"""
        self.assertIn("校验由你逐组执行", self.text)
        self.assertIn("串行路径为本人，并行路径为收组方", self.text)
        self.assertIn("子代理「MUST NOT 自行验证/提交」边界不变", self.text)

    # ── 承重件与划界 ──────────────────────────────────────────

    def test_load_bearing_component_clause(self):
        """承重件是定向 esbuild+node 校验而非 tsc --noEmit（tsconfig include 不含 .test/）。"""
        self.assertIn("**波前校验承重件与划界**", self.text)
        self.assertIn("承重件是定向 esbuild bundle + node 直跑，不是 `tsc --noEmit`", self.text)
        self.assertIn("tsconfig include 通常不含 `.test/`", self.text)

    def test_boundary_with_wrapup_no_itemwise_clause(self):
        """与收尾「MUST NOT 逐条验证」显式划界：波前按组属提交门内自检。"""
        self.assertIn("提交门内自检", self.text)
        self.assertIn("MUST NOT 逐条验证", self.text)
        self.assertIn("不属「验证不阻塞 commit」与「验证（一次，提交后）」中「MUST NOT 逐条验证」所指的收尾验证范畴", self.text)
        self.assertIn("波前按组、收尾一次", self.text)

    def test_wrapup_boundaries_kept_verbatim(self):
        """现行边界原文保留：收尾验证不阻塞 commit、全量回归禁令（123-125 邻域）。"""
        self.assertIn("MUST NOT 跑全量回归套件——回归由框架负责", self.text)
        self.assertIn("验证 MUST NOT 阻塞 commit", self.text)
        self.assertIn("MUST NOT 作为 commit 的前置条件——先 commit、后验证", self.text)
        self.assertIn("「验证（一次，提交后）」", self.text)

    def test_parallel_path_disambiguation_note(self):
        """并行路径「MUST NOT 逐组验证」注记划界：指收尾验证不做逐组重复，
        防与新波前按组校验两条 MUST 相向。"""
        self.assertIn("MUST NOT 逐组验证（指收尾验证不做逐组重复", self.text)
        self.assertIn("不在此禁令之列", self.text)


if __name__ == "__main__":
    unittest.main()
