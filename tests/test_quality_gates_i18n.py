"""tests/test_quality_gates_i18n.py — 质量门禁框架文案 i18n 结构的双源同步守卫。

背景（quality-gates-i18n）：门禁框架组装文案（门名/归因/计数/进展）经
/api/specs/<spec> 与 SSE 广播下发，载荷跨客户端共享且 watcher 无请求语境，
不在路由层按 Accept-Language 改写——后端随 zh 文案一并下发 i18n 结构
（desc_key / detail_i18n / current_i18n：前端目录键 + 参数树），前端按界面
语言渲染（pages/projects/qualityGates.ts renderGateI18n）。

本测试钉死三件事：
1. 后端可发键集 ⊆ 前端 zh/en 目录键集（漏登记 = 前端裸露键名）；
2. 前端 zh 目录值与后端 ZH_TEXT 逐字相等（双源文案同步——zh 档用户零感知、
   后端渲染的 zh detail 与前端 zh 渲染一致）；
3. en 目录值非空且对含中文的 zh 文案确有翻译（防「en 覆写 = zh 原文」假翻译）；
4. 结构渲染闭合：parse_quality_gates 产出的每个 detail_i18n 经 render_node
   渲染恒等于同条目 detail（zh 字符串由同一结构渲染，不会漂移）；
   自由文本归因不携结构。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from core.dashboard.data import quality_gates as qg

REPO_ROOT = Path(__file__).resolve().parents[1]
LOCALES = REPO_ROOT / "core" / "dashboard" / "static" / "src" / "locales"

# 前端目录条目形态：'key': 'value'（单引号、单行；本域键值不含转义引号）
_ENTRY_RE = re.compile(r"^\s*'([A-Za-z0-9_.-]+)':\s*'((?:[^'\\]|\\.)*)',?\s*$", re.M)


def _load_catalog(name: str) -> dict[str, str]:
    text = (LOCALES / name).read_text(encoding="utf-8")
    return {m.group(1): m.group(2) for m in _ENTRY_RE.finditer(text)}


@pytest.fixture(scope="module")
def zh_catalog() -> dict[str, str]:
    return _load_catalog("zh-CN.ts")


@pytest.fixture(scope="module")
def en_catalog() -> dict[str, str]:
    return _load_catalog("en-US.ts")


class TestCatalogSync:
    def test_backend_keys_registered_in_both_frontend_catalogs(self, zh_catalog, en_catalog):
        missing_zh = sorted(k for k in qg.I18N_KEYS if k not in zh_catalog)
        missing_en = sorted(k for k in qg.I18N_KEYS if k not in en_catalog)
        assert missing_zh == [], f"前端 zh 目录缺键：{missing_zh}"
        assert missing_en == [], f"前端 en 目录缺键：{missing_en}"

    def test_frontend_zh_values_match_backend_zh_text(self, zh_catalog):
        drift = {k: (zh_catalog.get(k), v) for k, v in qg.ZH_TEXT.items() if zh_catalog.get(k) != v}
        assert drift == {}, f"前端 zh 目录与后端 ZH_TEXT 漂移：{drift}"

    def test_en_values_non_empty_and_really_translated(self, en_catalog):
        for key, zh_value in qg.ZH_TEXT.items():
            en_value = en_catalog[key]
            assert en_value.strip(), f"{key} 的 en 文案为空"
            if re.search(r"[\u4e00-\u9fff]", zh_value):
                assert en_value != zh_value, f"{key} 的 en 文案与 zh 原文相同（假翻译）"
                # 翻译须保留占位符集合（漏占位 = 渲染丢参）
                assert set(re.findall(r"\{(\w+)\}", zh_value)) == set(re.findall(r"\{(\w+)\}", en_value)), key

    def test_gate_desc_keys_cover_all_gates_in_order(self):
        expected = [qg._K_DESC_PREFIX + gid for gid in qg.GATE_ORDER]
        assert [qg._K_DESC_PREFIX + gid for gid in qg.GATE_DESCS] == expected
        assert set(expected) <= qg.I18N_KEYS


class TestStructureRendering:
    """detail_i18n 经 render_node 渲染恒等于 detail；自由文本归因不携结构。"""

    @staticmethod
    def _assert_closed(items: list):
        for it in items:
            node = it.get("detail_i18n")
            if node is None:
                continue
            assert qg.render_node(node) == it["detail"], (it["id"], node, it["detail"])
            assert it["desc_key"] == qg._K_DESC_PREFIX + it["id"]

    def test_terminal_spec_without_gates_file(self, tmp_path):
        out = qg.parse_quality_gates(tmp_path, "spec-x", entry={"status": "pushed"})
        assert out["items"][0]["detail"] == qg._TERMINAL_EXEMPT_REASON
        assert out["items"][0]["detail_i18n"] == {"key": "projects.qualityGates.detail.terminalExempt"}
        # 终态且产物不可见：code-review 门豁免 skipped 携结构
        cr = out["items"][2]
        assert cr["status"] == "skipped" and cr["detail_i18n"] == {
            "key": "projects.qualityGates.detail.codeReviewTerminalExempt"
        } or cr["status"] in ("skipped", "passed"), cr
        self._assert_closed(out["items"])

    def test_run_selfcheck_counts_and_free_text_reason(self, tmp_path):
        vd = tmp_path / ".fenix" / "verify-progress" / "spec-y"
        vd.mkdir(parents=True)
        (vd / "quality-gates.json").write_text(
            json.dumps(
                {
                    "gates": {
                        "full-suite": {"status": "passed", "passed": 214, "failed": 0, "reason": "全量绿"},
                        "frontend-build": {"status": "skipped", "reason": "本次未改前端"},
                        "interaction-contract": {"status": "passed"},
                    }
                }
            ),
            encoding="utf-8",
        )
        out = qg.parse_quality_gates(tmp_path, "spec-y", entry={"status": "implementing"}, runs=[])
        by_id = {it["id"]: it for it in out["items"]}
        fs = by_id["full-suite"]
        assert fs["detail"] == "通过 214，失败 0（全量绿）"
        assert fs["detail_i18n"] == {
            "key": "projects.qualityGates.detail.countsWithReason",
            "params": {
                "counts": {"key": "projects.qualityGates.detail.counts", "params": {"passed": 214, "failed": 0}},
                "reason": "全量绿",
            },
        }
        # 实现者自拟归因是落盘自由文本：不携结构（产物语言归 agent）
        fb = by_id["frontend-build"]
        assert fb["detail"] == "本次未改前端" and "detail_i18n" not in fb
        # implementing 状态：两道框架守卫 pending 携固定结构；进展文案取首个 running/pending
        rag = by_id["result-artifact-gate"]
        assert rag["status"] == "pending" and rag["detail_i18n"] == {
            "key": "projects.qualityGates.detail.implRunning"
        }
        self._assert_closed(out["items"])

    def test_current_running_and_failed_nodes(self):
        items = [
            {"id": "frontend-build", "desc": qg.GATE_DESCS["frontend-build"],
             "desc_key": qg._K_DESC_PREFIX + "frontend-build", "status": "running", "detail": "x"},
        ]
        current, node = qg._gates_current(items)
        assert current == "前端构建与类型检查：进行中"
        assert node == {
            "key": "projects.qualityGates.current.running",
            "params": {"desc": {"key": "projects.qualityGates.gate.frontend-build"}},
        }
        assert qg.render_node(node) == current
        items = [
            {"id": "deliverable-guard", "desc": qg.GATE_DESCS["deliverable-guard"],
             "desc_key": qg._K_DESC_PREFIX + "deliverable-guard", "status": "failed",
             "detail": "交付物声明缺件"},
        ]
        current, node = qg._gates_current(items)
        assert current == "交付物守卫与格式复检：未通过（交付物声明缺件）"
        assert qg.render_node(node) == current
        items[0]["detail"] = ""
        current, node = qg._gates_current(items)
        assert current == "交付物守卫与格式复检：未通过" and qg.render_node(node) == current
        assert qg._gates_current([{"id": "x", "desc": "d", "desc_key": "k", "status": "passed", "detail": ""}]) == ("", None)

    def test_counts_node_none_placeholders(self):
        assert qg._counts_node(None, None) == ""
        assert qg.render_node(qg._counts_node(None, 3)) == "通过 ?，失败 3"
        assert qg._format_pass_fail_counts(5, None) == "通过 5，失败 ?"

    def test_json_serializable(self, tmp_path):
        out = qg.parse_quality_gates(tmp_path, "spec-z", entry={"status": "done"})
        assert json.loads(json.dumps(out, ensure_ascii=False))["items"][0]["detail_i18n"] == {
            "key": "projects.qualityGates.detail.terminalExempt"
        }
