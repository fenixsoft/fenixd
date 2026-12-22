"""tests/test_command_center_aggregation.py — 指挥中心聚合层表驱动单测。

覆盖 add-command-center specs/command-center-aggregation 全部 Scenario：

- 任务 1.3：四指标混合派生（含出窗归档不计、跨源去重）、分母零 null、
  花名册卡 + 未登记 lane「其他」分区、working/idle 状态、edges 两次请求恒等；
- 任务 2.5：五列归组 + running 附加 + 项目筛选回显、台账排序 + trigger=null、
  收件箱只含未决带快照条目且 choices 与快照逐字段一致 + 排序；
- 任务 2.4：五端点注册（server_fx 起真实 DashboardHandler）与错误契约。

聚合入口签名沿用 aggregate_*(registry_projects, project=None) 注入模式，
``now`` 关键字参数冻结当前时刻（2026-10-25T12:00:00Z）使归档日期前缀
``2026-10-24`` 落窗（fixture 产物 mtime 同步用 os.utime 钉进窗口）。
"""

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from conftest import _TestServer  # noqa: E402

from core.dashboard.data import command_center as cc  # noqa: E402
from core.dashboard.registry import Registry  # noqa: E402

# ── 冻结时刻（7×24h UTC 滚动窗锚点）：2026-10-25T12:00:00Z ────────────────
NOW = int(datetime(2026, 10, 25, 12, 0, 0, tzinfo=timezone.utc).timestamp())
WIN_START = NOW - 7 * 86400  # 2026-10-18T12:00Z
T_CREATED = "2026-03-01T00:00:00+00:00"

BASE_USAGE = {
    "input_tokens": 1_000_000,
    "output_tokens": 0,
    "cache_read_input_tokens": 0,
    "cache_creation_input_tokens": 0,
}

# ── fixture 构造助手 ──────────────────────────────────────────────────────


def _iso(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()


@pytest.fixture(autouse=True)
def _isolated_user_config(tmp_path, monkeypatch):
    """用户级配置隔离：read_effective_config/计价不受宿主 ~/.fenix 污染。"""
    user_dir = tmp_path / "user-config"
    user_dir.mkdir()
    monkeypatch.setattr("core.config.USER_CONFIG_DIR", user_dir)
    import core.dashboard.data as dd

    monkeypatch.setattr(dd, "USER_CONFIG_PATH", user_dir / "config.yaml")


def make_proj(tmp_path: Path, name: str, specs: dict | None = None) -> Path:
    """最小可聚合项目：logs/runs 目录 + 活跃 spec 目录 + STATE 条目。"""
    proot = tmp_path / name
    (proot / ".fenix" / "logs").mkdir(parents=True)
    (proot / ".fenix" / "runs").mkdir(parents=True)
    for spec in (specs or {}):
        (proot / "spec" / "changes" / spec).mkdir(parents=True, exist_ok=True)
    body = "# Fenix Project State\n\n## Specs\n"
    for spec, status in (specs or {}).items():
        body += (
            f"\n### {spec}\n- status: {status}\n- priority: 1\n"
            f"- created: {T_CREATED}\n- updated: {T_CREATED}\n"
        )
    (proot / ".fenix" / "STATE.md").write_text(body, encoding="utf-8")
    return proot


def write_run_file(proot: Path, stem: str, events: list, mtime_epoch: int | None) -> Path:
    """写 run 产物；mtime_epoch 非空时用 os.utime 钉 mtime（窗口 mtime 粗筛
    入窗的前提）。在飞 run 传 None 保留真实新 mtime——stale 兜底
    （_RUN_STALE_SECONDS=1800）按**真实墙钟**判停更，钉在冻结时间线上的
    mtime 会被判 stale 而失去在飞语义。"""
    path = proot / ".fenix" / "runs" / f"{stem}.jsonl"
    path.write_text(
        "\n".join(json.dumps(e, ensure_ascii=False) for e in events) + "\n",
        encoding="utf-8",
    )
    if mtime_epoch is not None:
        os.utime(path, (mtime_epoch, mtime_epoch))
    return path


def priced_run(
    proot: Path,
    stem: str,
    outcome: str,
    start_epoch: int,
    usage: dict | None = BASE_USAGE,
) -> Path:
    """写一条带 provider_marker + result.usage 的 run（成本口径 1.0/条）。"""
    events = [
        {"type": "start", "message": "start", "timestamp": _iso(start_epoch)},
        {"type": "provider_marker", "model": "m-1", "provider": "prov-a"},
    ]
    if outcome == "done":
        events.append({"type": "result", "result": "ok", "usage": usage})
    elif outcome == "error":
        events.append({"type": "error", "error": "boom"})
    else:  # 在飞（progress 非终态 → classify_run 判 running）
        events.append({"type": "progress"})
        # 在飞产物 mtime 必须新鲜（见 write_run_file docstring）
        return write_run_file(proot, stem, events, mtime_epoch=None)
    return write_run_file(proot, stem, events, mtime_epoch=start_epoch + 60)


def enable_billing(proot: Path) -> None:
    """写项目级 config.yaml：prov-a 计价卡片（input 1.0/M → 1M tokens=$1.0）。"""
    (proot / ".fenix" / "config.yaml").write_text(
        "llm:\n"
        "  providers:\n"
        "    - name: prov-a\n"
        "      baseurl: https://prov-a.invalid/v1\n"
        "      apikey: k-test\n"
        "      model: m-1\n"
        "      billing:\n"
        "        enabled: true\n"
        "        prices:\n"
        "          - model: m-1\n"
        "            input_per_million: 1.0\n"
        "            output_per_million: 1.0\n"
        "            cache_read_per_million: 0.0\n"
        "            cache_creation_per_million: 0.0\n",
        encoding="utf-8",
    )


def write_alerts(proot: Path, records: list) -> None:
    (proot / ".fenix" / "admin_alerts.json").write_text(
        json.dumps(records, ensure_ascii=False), encoding="utf-8"
    )


def projects_of(*proots: Path) -> list:
    return [
        {"name": p.name, "path": str(p), "exists": True} for p in proots
    ]


def write_state(proot: Path, specs: dict) -> None:
    """重写 STATE.md：specs 为 {name: (status, created_iso)}（created 传 None
    表示条目缺 created 键——脏值/缺失规则用）。"""
    body = "# Fenix Project State\n\n## Specs\n"
    for spec, (status, created) in specs.items():
        body += f"\n### {spec}\n- status: {status}\n- priority: 1\n"
        if created is not None:
            body += f"- created: {created}\n"
        body += f"- updated: {created or T_CREATED}\n"
    (proot / ".fenix" / "STATE.md").write_text(body, encoding="utf-8")


def write_archive_state(proot: Path, specs: dict) -> None:
    """写归档清单 STATE.archive.md（specs 为 {name: created_iso}）。"""
    body = "# Fenix Archive State\n\n## Specs\n"
    for spec, created in specs.items():
        body += (
            f"\n### {spec}\n- status: pushed\n- priority: 1\n"
            f"- created: {created}\n- updated: {created}\n"
        )
    (proot / ".fenix" / "STATE.archive.md").write_text(body, encoding="utf-8")


def write_verify_report(
    proot: Path,
    spec: str,
    summary: dict,
    ts_iso: str,
    mtime_epoch: int | None = None,
) -> Path:
    """写终态验证轮产物 ``<spec>/report.json``（verify_engine._save_report
    形态）；mtime_epoch 非空时 os.utime 钉 mtime（today/7d 窗 14 日粗筛
    入窗前提，与 write_run_file 同动机）。"""
    d = proot / ".fenix" / "verify-progress" / spec
    d.mkdir(parents=True, exist_ok=True)
    path = d / "report.json"
    path.write_text(
        json.dumps(
            {"spec": spec, "timestamp": ts_iso, "summary": summary},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    if mtime_epoch is not None:
        os.utime(path, (mtime_epoch, mtime_epoch))
    return path


def write_verify_progress(
    proot: Path, spec: str, total: int, done: int, mtime_epoch: int | None
) -> Path:
    """写进度摘要 ``<spec>.json``（verify_engine._write_progress 形态）；
    mtime_epoch 非空时钉 mtime——在飞新鲜窗（15 分钟）按文件 mtime 判定，
    真实 mtime 相对冻结 now 的偏移不可控（与 write_run_file 在飞语义同动机）。"""
    path = proot / ".fenix" / "verify-progress" / f"{spec}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"total": total, "done": done, "current": "执行中"}, ensure_ascii=False),
        encoding="utf-8",
    )
    if mtime_epoch is not None:
        os.utime(path, (mtime_epoch, mtime_epoch))
    return path


# ── KPI 四指标（任务 1.3 Scenario 1/2） ───────────────────────────────────


class TestKpiAggregation:
    def test_kpi_mixed_derivation(self, tmp_path):
        """四指标在混合 fixture 上正确派生（出窗归档不计、跨源去重、网关配置态）。"""
        proot = make_proj(tmp_path, "proj-a", specs={"y": "pushed"})
        (proot / "spec" / "archive" / "2026-10-24-x").mkdir(parents=True)
        (proot / "spec" / "archive" / "2026-09-01-old").mkdir(parents=True)
        enable_billing(proot)
        # 8 done（计价 1.25/条，result.usage 为成本口径唯一来源）+ 2 error
        # （error 无 result.usage → 不计价不贡献）→ 成本合计 10.0
        done_usage = {
            "input_tokens": 1_250_000, "output_tokens": 0,
            "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0,
        }
        for i in range(8):
            priced_run(proot, f"impl-alpha-{WIN_START + 3600 + i}", "done",
                       WIN_START + 3600 + i, usage=done_usage)
        for i in range(2):
            priced_run(proot, f"impl-alpha-{WIN_START + 5000 + i}", "error",
                       WIN_START + 5000 + i, usage=None)
        write_alerts(
            proot,
            [
                {  # 人工处置（窗内 handled_at）→ 计数
                    "id": "e1", "kind": "escalation", "severity": "major",
                    "created": _iso(NOW - 200), "handled": True,
                    "handled_at": _iso(NOW - 100),
                },
                {
                    "id": "e2", "kind": "escalation", "severity": "minor",
                    "created": _iso(NOW - 300), "handled": True,
                    "handled_at": _iso(NOW - 150),
                },
                {  # auto-self-heal 收口 SIGNAL → get_resolved_alerts 口径内、
                    # kind 剔除后不计人工介入
                    "id": "s1", "kind": "signal", "severity": "minor",
                    "created": _iso(NOW - 300), "handled": True,
                    "handled_by": "auto-self-heal", "handled_at": _iso(NOW - 100),
                },
                {  # 出窗人工处置 → 不计
                    "id": "e3", "kind": "escalation", "severity": "minor",
                    "created": _iso(NOW - 40 * 86400), "handled": True,
                    "handled_at": _iso(NOW - 40 * 86400),
                },
            ],
        )

        data = cc.aggregate_kpi(projects_of(proot), now=NOW)
        assert data["project"] is None
        assert data["projects"] == ["proj-a"]
        # 归档 1（2026-10-24-x；2026-09-01-old 出窗不计）+ pushed 1（y），
        # 跨两源按 SPEC 名去重后无重名
        assert data["delivered_specs_7d"] == 2
        assert data["run_success_rate_7d"] == 0.8  # 8 done / (8+2)
        assert data["human_intervention_rate_7d"] == 0.2  # 2 / 10 终态
        assert data["cost_per_spec_7d"] == pytest.approx(10.0 / 2)
        # 网关为配置态派生（fixture 计价卡片四要素齐备）；全程零网络探测
        assert data["gateway_health"] == {"configured": True, "providers": 1}

    def test_kpi_zero_denominators_null(self, tmp_path):
        """窗内无终态 run（空项目）：三比率 null、delivered=0。"""
        proot = make_proj(tmp_path, "proj-empty", specs={})
        data = cc.aggregate_kpi(projects_of(proot), now=NOW)
        assert data["delivered_specs_7d"] == 0
        assert data["human_intervention_rate_7d"] is None
        assert data["run_success_rate_7d"] is None
        assert data["cost_per_spec_7d"] is None

    def test_kpi_project_scoped(self, tmp_path):
        """project 筛选只聚合同名项目，projects 回显全集。"""
        pa = make_proj(tmp_path, "proj-a", specs={})
        pb = make_proj(tmp_path, "proj-b", specs={})
        enable_billing(pa)
        priced_run(pa, "impl-alpha-1", "done", WIN_START + 100)
        data = cc.aggregate_kpi(projects_of(pa, pb), project="proj-a", now=NOW)
        assert data["project"] == "proj-a"
        assert data["projects"] == ["proj-a", "proj-b"]
        assert data["run_success_rate_7d"] == 1.0


# ── 组织网格（任务 1.3 Scenario 3/4） ─────────────────────────────────────


class TestOrgAggregation:
    def build_observed(self, tmp_path):
        """implementer 观测：今日 2 run、7d 成功率 0.75、成本 1.2、14 日活动
        非全零、有在飞 run；另有花名册外 lane（verify- 前缀 → verifier）。"""
        proot = make_proj(tmp_path, "proj-b", specs={"demo": "implementing"})
        enable_billing(proot)
        # 今日（UTC 日界 00:00Z 后）：1 done（计价 1.2）+ 1 在飞
        priced_run(proot, f"impl-demo-{NOW - 3600}", "done", NOW - 3600, usage={
            "input_tokens": 1_200_000, "output_tokens": 0,
            "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0,
        })
        priced_run(proot, f"impl-demo-{NOW - 600}", "progress", NOW - 600, usage=None)
        # 昨日（仍在 7 日窗内）：2 done + 1 error → 7 日终态 4、成功 3（0.75）
        priced_run(proot, f"impl-demo-{NOW - 90000}", "done", NOW - 90000, usage=None)
        priced_run(proot, f"impl-demo-{NOW - 91800}", "done", NOW - 91800, usage=None)
        priced_run(proot, f"impl-demo-{NOW - 93600}", "error", NOW - 93600, usage=None)
        # verifier（2026-10-28 重划后为交付线编制内 lane）
        priced_run(proot, f"verify-demo-{NOW - 4000}", "done", NOW - 4000, usage=None)
        # 观测 lane 归并（LANE_ALIASES）：dispute-judge→judge、repair→code-fix
        priced_run(proot, f"dispute-judge-demo-{NOW - 3000}", "done", NOW - 3000, usage=None)
        priced_run(proot, f"repair-demo-{NOW - 2500}", "done", NOW - 2500, usage=None)
        # 花名册外观测 lane（未知前缀 → 泛型 "agent"，落「其他」分区）
        priced_run(proot, f"mystery-demo-{NOW - 3500}", "done", NOW - 3500, usage=None)
        return proot

    def card_of(self, data, lane):
        hit = [c for z in data["zones"] for c in z["cards"] if c["lane"] == lane]
        assert len(hit) == 1, f"lane card missing: {lane}"
        return hit[0]

    def zone_of(self, data, zone):
        hit = [z for z in data["zones"] if z["zone"] == zone]
        assert len(hit) == 1, f"zone missing: {zone}"
        return hit[0]

    def test_roster_cards_merge_with_observed(self, tmp_path):
        """花名册卡与观测数据合并：零 run 车道出卡、working/idle、未登记 lane 落「其他」。"""
        proot = self.build_observed(tmp_path)
        data = cc.aggregate_org(projects_of(proot), now=NOW)
        # 全部花名册车道出卡（编制内岗位可见）
        all_lanes = [c["lane"] for z in data["zones"] for c in z["cards"]]
        for lanes in cc.ROSTER.values():
            for lane in lanes:
                assert lane in all_lanes
        # planner 零 run：idle、计数为 0
        planner = self.card_of(data, "planner")
        assert planner["status"] == "idle"
        assert planner["runs"] == 0
        assert planner["success_rate"] is None  # 今日 0 需求 → denom 0 → 「—」
        assert planner["cost"] == 0.0  # 固定 $0.00（真实零显示，非「—」）
        assert planner["activity_14d"] == [0] * 14
        assert planner["attributable"] is None
        assert planner["zone"] == "需求线"
        # implementer 卡与观测一致
        impl = self.card_of(data, "implementer")
        assert impl["status"] == "working"
        assert impl["zone"] == "交付线"
        # 默认窗口 today：今日 2 run（1 done + 1 在飞）→ 成功率 1.0
        assert impl["runs"] == 2
        assert impl["success_rate"] == 1.0
        assert impl["cost"] == pytest.approx(1.2)
        assert len(impl["activity_14d"]) == 14
        assert any(impl["activity_14d"])  # 14 日活动非全零
        assert impl["last_activity_ts"]
        # 在飞 run 归属：最近在飞（impl-demo-5）→ {project, spec}
        assert impl["attributable"] == {"project": "proj-b", "spec": "demo"}
        # 在飞归属列表（2026-10-29 多 spec 并行）：今日在飞 1 条，带 run_id
        assert impl["attributables"] == [
            {"project": "proj-b", "spec": "demo", "run_id": f"impl-demo-{NOW - 600}"}
        ]
        # 观测 lane 归并：dispute-judge 计入 judge、repair 计入 code-fix
        assert self.card_of(data, "judge")["runs"] == 1
        assert self.card_of(data, "code-fix")["runs"] == 1
        # verifier（2026-10-28 重划后编制内）落「交付线」
        assert self.card_of(data, "verifier")["zone"] == "交付线"
        assert self.card_of(data, "planner-plan")["zone"] == "设计线"
        assert self.card_of(data, "evolution")["zone"] == "运营线"
        assert self.card_of(data, "self-review")["zone"] == "质量线"
        # 花名册外观测 lane（泛型 agent）落「其他」分区
        other = self.zone_of(data, "其他")
        assert [c["lane"] for c in other["cards"]] == ["agent"]
        # 分区固定序：花名册五区在前，「其他」殿后
        assert [z["zone"] for z in data["zones"]] == [
            "需求线", "设计线", "交付线", "质量线", "运营线", "其他",
        ]
        # 产品团队汇总卡（2026-10-28 追加）：今日 run = implementer 2 +
        # verifier 1 + agent 1；成本仅 implementer 计价 1.2；需求数量随窗——
        # demo 创建于 2026-03-01（T_CREATED），不在今日窗
        assert data["summary"]["spec_count"] == 0
        assert data["summary"]["runs_total"] == 6
        assert data["summary"]["cost_total"] == pytest.approx(1.2)
        # 运行时长（秒）：无 run_metrics 指标的 fixture 走 mtime 回退——终态
        # run 产物 mtime=started+60 → 各 60s（在飞 run 走真实墙钟，只设下界）
        assert data["summary"]["duration_total"] >= 300.0
        assert data["window"] == "today"

    def test_attributables_multi_spec_order_and_dedup(self, tmp_path):
        """在飞归属列表（2026-10-29 多 spec 并行滚动显示）：started 降序、
        同 (project, spec) 去重取最新（重试场景）、spec/started/run_id 缺失
        剔除；attributable 兼容字段取最新一条且形态不变（无 run_id 键）。"""
        proot = make_proj(tmp_path, "proj-m")
        # 同 spec 两条在飞（瞬态重试场景）：取最新一条
        priced_run(proot, f"impl-alpha-{NOW - 900}", "progress", NOW - 900, usage=None)
        priced_run(proot, f"impl-alpha-{NOW - 100}", "progress", NOW - 100, usage=None)
        # 另一 spec 在飞（更晚 start，应排最前）
        priced_run(proot, f"impl-beta-{NOW - 50}", "progress", NOW - 50, usage=None)
        data = cc.aggregate_org(projects_of(proot), now=NOW)
        impl = self.card_of(data, "implementer")
        assert [a["spec"] for a in impl["attributables"]] == ["beta", "alpha"]
        assert impl["attributables"][0]["run_id"] == f"impl-beta-{NOW - 50}"
        assert impl["attributables"][1]["run_id"] == f"impl-alpha-{NOW - 100}"
        assert impl["attributable"] == {"project": "proj-m", "spec": "beta"}

    def test_org_windows(self, tmp_path):
        """时间窗（2026-10-28）：7d 窗并入昨日终态；all=未归档全部（不限
        时间、剔除已归档 SPEC 名下 run）；需求数量随窗（按 created）；
        14 日 sparkline 恒为 14 日口径不随窗变。"""
        proot = self.build_observed(tmp_path)
        # 归档 SPEC 清单 + 其名下一条 run（all 窗应剔除）
        (proot / ".fenix" / "STATE.archive.md").write_text(
            "# Fenix Archive State\n\n## Specs\n"
            "\n### arch-demo\n- status: pushed\n- priority: 1\n"
            f"- created: {T_CREATED}\n- updated: {T_CREATED}\n",
            encoding="utf-8",
        )
        priced_run(proot, f"impl-arch-demo-{NOW - 5000}", "done", NOW - 5000, usage=None)
        kw = dict(now=NOW)
        d7 = cc.aggregate_org(projects_of(proot), window="7d", **kw)
        impl7 = self.card_of(d7, "implementer")
        # 7d：今日 2 + 昨日 3 → 5 run、成功率 3/4（昨日 1 error 计入）
        assert impl7["runs"] == 5
        assert impl7["success_rate"] == 0.75
        assert impl7["cost"] == pytest.approx(1.2)
        assert d7["summary"]["runs_total"] == 9  # impl 5 + verifier 1 + agent 1 + 归并 2
        assert d7["summary"]["spec_count"] == 0  # demo 创建于 3 月，不在 7 日窗
        assert self.card_of(d7, "planner")["runs"] == 0  # planner 派生=窗口内需求数
        assert d7["window"] == "7d"
        dall = cc.aggregate_org(projects_of(proot), window="all", **kw)
        # all=未归档全部：arch-demo（归档 SPEC）名下 run 被剔除 → impl 仍 5；
        # 需求数量计全量活跃 SPEC（demo 1 个，arch-demo 已归档不计）
        assert self.card_of(dall, "implementer")["runs"] == 5
        # planner 派生：全量窗 1 个活跃需求 → 1 次「需求规划」，成功率固定
        # 100%、成本固定 $0
        planner_all = self.card_of(dall, "planner")
        assert planner_all["runs"] == 1
        assert planner_all["success_rate"] == 1.0
        assert planner_all["cost"] == 0.0
        assert dall["summary"]["runs_total"] == 10  # 上行 9 + planner 派生 1
        # 时长合计为数值（全量窗 ≥ 7d 窗口径）
        assert dall["summary"]["duration_total"] >= d7["summary"]["duration_total"]
        assert dall["summary"]["spec_count"] == 1
        assert dall["window"] == "all"
        # sparkline 不随窗变（两个窗口下同一 14 日口径）
        assert (
            self.card_of(d7, "implementer")["activity_14d"]
            == self.card_of(dall, "implementer")["activity_14d"]
        )

    def test_edges_static_constant(self, tmp_path):
        """任意两次请求 edges 完全一致且等于模块常量（4 条边）。"""
        proot = make_proj(tmp_path, "proj-b", specs={})
        first = cc.aggregate_org(projects_of(proot), now=NOW)
        second = cc.aggregate_org(projects_of(proot), now=NOW)
        assert first["edges"] == second["edges"]
        assert first["edges"] == [dict(e) for e in cc.EDGES]
        assert len(first["edges"]) == 4
        # 响应副本改写不污染常量（冻结结构）
        first["edges"][0]["from"] = "tampered"
        assert cc.EDGES[0]["from"] == "planner"


# ── verify-progress 折入（add-command-center-verify-stats 任务 2.1） ───────


class TestVerifyProgressAggregation:
    """verifier 车道卡折入 verify-progress 读侧聚合：终态轮/在飞/归档防御/
    窗口口径（新版三段验证流水线不产 verify- run 文件，验证活动只能从
    .fenix/verify-progress/ 聚合）。"""

    def card_of(self, data, lane):
        hit = [c for z in data["zones"] for c in z["cards"] if c["lane"] == lane]
        assert len(hit) == 1, f"lane card missing: {lane}"
        return hit[0]

    def test_terminal_round_folds_into_verifier_card(self, tmp_path):
        """①终态轮折入：runs 计 SPEC 数、errors 轮级执行口径（场景 failed
        不进分母）、活动桶/last_activity_ts、其他车道卡不受影响（与无
        verify 产物的同 run 基线项目逐字节等价）。"""
        ts = _iso(NOW - 7200)  # 今日 10:00Z
        summary_a = {"total": 10, "passed": 8, "warnings": 0, "failed": 2, "errors": 0}
        summary_e = {"total": 5, "passed": 2, "warnings": 1, "failed": 1, "errors": 2}

        def build_runs(proot):
            # 今日 3 个 implementer run（2 done + 1 在飞）
            priced_run(proot, f"impl-a-{NOW - 3600}", "done", NOW - 3600, usage=None)
            priced_run(proot, f"impl-a-{NOW - 3500}", "done", NOW - 3500, usage=None)
            priced_run(proot, f"impl-a-{NOW - 3400}", "progress", NOW - 3400, usage=None)

        proot = make_proj(tmp_path, "proj-v", specs={"spec-a": "verifying"})
        build_runs(proot)
        write_verify_report(proot, "spec-a", summary_a, ts, mtime_epoch=NOW - 7200)
        write_verify_report(proot, "spec-e", summary_e, ts, mtime_epoch=NOW - 7100)
        data = cc.aggregate_org(projects_of(proot), now=NOW)
        ver = self.card_of(data, "verifier")
        # runs 计「窗内有终态产物的 SPEC 数」（2 个 SPEC 各计 1，不数轮次）
        assert ver["runs"] == 2
        # 轮级执行口径：spec-a errors==0 计 done、spec-e errors>0 计 error
        # 均进分母；spec-a 场景级 failed=2 不进分母（denom=2 非 4）
        assert ver["success_rate"] == 0.5
        # 无在飞：idle、归属空
        assert ver["status"] == "idle"
        assert ver["attributables"] == []
        assert ver["attributable"] is None
        # 活动桶（今日=index 13）+1 与 SPEC 数一致；last_activity_ts=终态 timestamp
        assert ver["activity_14d"][13] == 2
        assert ver["last_activity_ts"] == ts
        assert ver["cost"] is None  # verify 折入不计成本（无 run 产物）
        # 其他车道卡不受影响：implementer 卡与「仅同款 run 产物」基线逐字段
        # 等价（项目名差异归一——归属条目携带 project 名）
        proot0 = make_proj(tmp_path, "proj-v0", specs={"spec-a": "verifying"})
        build_runs(proot0)
        baseline = cc.aggregate_org(projects_of(proot0), now=NOW)
        impl_v = self.card_of(data, "implementer")
        impl_0 = self.card_of(baseline, "implementer")
        impl_v["attributable"]["project"] = impl_0["attributable"]["project"] = "p"
        for a, a0 in zip(impl_v["attributables"], impl_0["attributables"]):
            a["project"] = a0["project"] = "p"
        assert impl_v == impl_0
        # 汇总卡 runs_total 折入 verify（3 run + 2 verify）
        assert data["summary"]["runs_total"] == baseline["summary"]["runs_total"] + 2

    def test_inflight_progress_working_and_freshness(self, tmp_path):
        """②在飞：进度 done<total 且 mtime 新鲜 → verifier working + 空
        run_id 归属、runs 不计；mtime 过 15 分钟新鲜窗回落 idle；done==total
        不判在飞；零 run 产物项目早退不短路（终态轮照常折入）。"""
        proot = make_proj(tmp_path, "proj-vi", specs={"spec-b": "verifying"})
        write_verify_progress(proot, "spec-b", total=14, done=3, mtime_epoch=NOW - 120)
        data = cc.aggregate_org(projects_of(proot), now=NOW)
        ver = self.card_of(data, "verifier")
        assert ver["status"] == "working"
        # 在飞不计 runs/分母/活动桶（终态产物才计）
        assert ver["runs"] == 0
        assert ver["success_rate"] is None
        assert ver["activity_14d"] == [0] * 14
        assert ver["last_activity_ts"] is None
        # 空 run_id 归属条目（在飞验证无 run 文件，前端显名不可点）
        assert ver["attributables"] == [
            {"project": "proj-vi", "spec": "spec-b", "run_id": ""}
        ]
        assert ver["attributable"] == {"project": "proj-vi", "spec": "spec-b"}
        # 过 15 分钟新鲜窗：同状态回落 idle、归属清空
        write_verify_progress(proot, "spec-b", total=14, done=3, mtime_epoch=NOW - 16 * 60)
        ver = self.card_of(cc.aggregate_org(projects_of(proot), now=NOW), "verifier")
        assert ver["status"] == "idle"
        assert ver["attributables"] == []
        # done == total（终态覆盖）不判在飞
        write_verify_progress(proot, "spec-b", total=14, done=14, mtime_epoch=NOW - 60)
        ver = self.card_of(cc.aggregate_org(projects_of(proot), now=NOW), "verifier")
        assert ver["status"] == "idle"
        # 早退不短路对照：本项目 runs 目录恒空（make_proj 零 run 产物），
        # aggregate_org 的 `if not rows: continue` 早退未短路 verify 折入——
        # 终态轮照常进 runs
        write_verify_report(
            proot, "spec-c",
            {"total": 3, "passed": 3, "warnings": 0, "failed": 0, "errors": 0},
            _iso(NOW - 3600), mtime_epoch=NOW - 3600,
        )
        ver = self.card_of(cc.aggregate_org(projects_of(proot), now=NOW), "verifier")
        assert ver["runs"] == 1
        assert ver["success_rate"] == 1.0

    def test_archived_and_dirty_defense(self, tmp_path):
        """③归档剔除与防御（window=all）：archived SPEC 的终态轮与在飞均
        不计、脏 JSON/缺 timestamp/缺 summary 跳过、顶层杂项 .yml 忽略、
        不抛异常。"""
        proot = make_proj(tmp_path, "proj-vd")
        write_archive_state(proot, {"arch-spec": T_CREATED})
        ts = _iso(NOW - 7200)
        summary = {"total": 6, "passed": 6, "warnings": 0, "failed": 0, "errors": 0}
        # 已归档 SPEC：终态轮 + 新鲜在飞均剔除
        write_verify_report(proot, "arch-spec", summary, ts, mtime_epoch=NOW - 7200)
        write_verify_progress(proot, "arch-spec", total=9, done=1, mtime_epoch=NOW - 60)
        # 脏 JSON report
        d = proot / ".fenix" / "verify-progress" / "spec-c"
        d.mkdir(parents=True)
        (d / "report.json").write_text("{broken", encoding="utf-8")
        # 缺 timestamp 的 report（脏形态防御）
        d = proot / ".fenix" / "verify-progress" / "spec-nots"
        d.mkdir(parents=True)
        (d / "report.json").write_text(json.dumps({"spec": "spec-nots", "summary": summary}))
        # 缺 summary 的 report
        d = proot / ".fenix" / "verify-progress" / "spec-nosum"
        d.mkdir(parents=True)
        (d / "report.json").write_text(
            json.dumps({"spec": "spec-nosum", "timestamp": ts})
        )
        # 脏进度摘要 + 顶层杂项
        vp = proot / ".fenix" / "verify-progress"
        (vp / "spec-dirty.json").write_text("not json", encoding="utf-8")
        (vp / "activities-all.yml").write_text("junk", encoding="utf-8")
        # 唯一合法：spec-d
        write_verify_report(proot, "spec-d", summary, ts, mtime_epoch=NOW - 7200)
        data = cc.aggregate_org(projects_of(proot), window="all", now=NOW)
        ver = self.card_of(data, "verifier")
        assert ver["runs"] == 1  # 仅 spec-d（归档剔除 + 脏跳过 + 杂项忽略）
        assert ver["success_rate"] == 1.0
        assert ver["status"] == "idle"  # 归档 SPEC 的在飞不判 working
        assert ver["attributables"] == []

    def test_window_semantics(self, tmp_path):
        """④窗口口径：today 窗外 timestamp 不进 runs/分母，但 activity 桶/
        last_activity_ts 与 run 语义一致（14 日口径不随窗收窄）。"""
        proot = make_proj(tmp_path, "proj-vw")
        ts = _iso(NOW - 3 * 86400)  # 3 天前（today 窗外、14 日桶内）
        write_verify_report(
            proot, "spec-old",
            {"total": 5, "passed": 5, "warnings": 0, "failed": 0, "errors": 0},
            ts, mtime_epoch=NOW - 3 * 86400,
        )
        ver = self.card_of(
            cc.aggregate_org(projects_of(proot), window="today", now=NOW), "verifier"
        )
        assert ver["runs"] == 0
        assert ver["success_rate"] is None  # 分母 0 → 「—」
        assert ver["activity_14d"][13 - 3] == 1
        assert ver["last_activity_ts"] == ts
        ver_all = self.card_of(
            cc.aggregate_org(projects_of(proot), window="all", now=NOW), "verifier"
        )
        assert ver_all["runs"] == 1
        assert ver_all["success_rate"] == 1.0


# ── org 需求数量名单（add-command-center-spec-view 任务 1.1/1.2） ─────────


class TestOrgSpecsList:
    """org summary.specs 名单：与 spec_count 同窗同循环派生、created 降序、
    既有键零变动。"""

    def test_window_filter_and_created_desc(self, tmp_path):
        """窗过滤与 created 降序：窗外 SPEC、已归档 SPEC 不入名单。"""
        proot = make_proj(tmp_path, "fenix-harness")
        write_state(proot, {
            "s-3": ("implementing", _iso(NOW - 3 * 86400)),
            "s-1": ("drafted", _iso(NOW - 86400)),
            "s-2": ("implementing", _iso(NOW - 2 * 86400)),
            "s-old": ("implementing", _iso(NOW - 30 * 86400)),  # 窗外
        })
        # 窗内创建后归档的 SPEC：入归档清单（活跃 STATE 不含）→ 不入名单
        write_archive_state(proot, {"arch-win": _iso(NOW - 86400)})
        data = cc.aggregate_org(projects_of(proot), now=NOW, window="7d")
        summary = data["summary"]
        assert summary["spec_count"] == 3
        assert summary["specs"] == [
            {"project": "fenix-harness", "spec": "s-1"},  # created 新→旧
            {"project": "fenix-harness", "spec": "s-2"},
            {"project": "fenix-harness", "spec": "s-3"},
        ]

    def test_created_missing_bottom_in_all_window(self, tmp_path):
        """created 缺失/脏值：仅全量窗计入（与 spec_count 同规则）且垫底。"""
        proot = make_proj(tmp_path, "fenix-harness")
        write_state(proot, {
            "s-a": ("implementing", _iso(NOW - 3 * 86400)),
            "s-b": ("drafted", _iso(NOW - 86400)),
            "s-nc": ("implementing", None),  # 缺 created 键
        })
        d7 = cc.aggregate_org(projects_of(proot), now=NOW, window="7d")
        # created 缺失不计入 7d 窗（与 spec_count 同口径）
        assert d7["summary"]["spec_count"] == 2
        assert [s["spec"] for s in d7["summary"]["specs"]] == ["s-b", "s-a"]
        dall = cc.aggregate_org(projects_of(proot), now=NOW, window="all")
        assert dall["summary"]["spec_count"] == 3
        # created 新→旧，缺失垫底
        assert [s["spec"] for s in dall["summary"]["specs"]] == [
            "s-b", "s-a", "s-nc",
        ]

    def test_all_projects_cross_project_same_name(self, tmp_path):
        """全部项目视图跨项目同名双条目（project 维度随条目下发）。"""
        pa = make_proj(tmp_path, "proj-a")
        pb = make_proj(tmp_path, "proj-b")
        write_state(pa, {"fix-x": ("implementing", _iso(NOW - 86400))})
        write_state(pb, {"fix-x": ("implementing", _iso(NOW - 2 * 86400))})
        data = cc.aggregate_org(projects_of(pa, pb), now=NOW, window="7d")
        assert data["summary"]["spec_count"] == 2
        assert data["summary"]["specs"] == [
            {"project": "proj-a", "spec": "fix-x"},
            {"project": "proj-b", "spec": "fix-x"},
        ]

    def test_org_existing_keys_unchanged(self, tmp_path):
        """org 既有响应键与改动前等价：顶层/summary/卡片键集冻结，仅新增
        summary.specs；既有键值语义不变。"""
        proot = make_proj(tmp_path, "proj-a", specs={"d": "implementing"})
        data = cc.aggregate_org(projects_of(proot), now=NOW)
        assert set(data.keys()) == {
            "project", "projects", "window", "summary", "zones", "edges",
        }
        summary = data["summary"]
        assert set(summary.keys()) == {
            "spec_count", "specs", "runs_total", "duration_total", "cost_total",
        }
        assert isinstance(summary["spec_count"], int)
        assert isinstance(summary["runs_total"], int)
        assert isinstance(summary["duration_total"], float)
        assert summary["cost_total"] == 0.0  # planner 派生 $0（既有口径不变）
        assert summary["specs"] == []  # d 创建于 3 月，不在今日窗
        card = [c for z in data["zones"] for c in z["cards"]][0]
        assert set(card.keys()) == {
            "lane", "zone", "status", "runs", "success_rate", "cost",
            "activity_14d", "last_activity_ts", "attributable", "attributables",
        }
        assert len(data["edges"]) == 4


# ── spec 视图轮次聚合（add-command-center-spec-view 任务 2.1/2.3） ────────


class TestSpecRunsAggregation:
    """spec-runs 五 Scenario：全史定序窗内出列、花名册全量出列与别名归并、
    归档剔除与损坏行跳过、（端点错误契约见 TestCommandCenterEndpoints）。"""

    def lane_of(self, data, lane):
        hit = [l for l in data["lanes"] if l["lane"] == lane]
        assert len(hit) == 1, f"lane missing: {lane}"
        return hit[0]

    def test_full_history_seq_and_window_out(self, tmp_path):
        """全史定序窗内出列：judge（dispute-judge 归并）对 x 全史 5 轮、
        today 窗仅第 5 轮落窗 → rounds 恰 1 条 {seq: 5}（非「第1轮」）。"""
        proot = make_proj(tmp_path, "proj-a")
        times = [
            NOW - 4 * 86400, NOW - 3 * 86400, NOW - 2 * 86400,
            NOW - 90000, NOW - 600,
        ]
        for t in times:
            priced_run(proot, f"dispute-judge-x-{t}", "done", t, usage=None)
        data = cc.aggregate_spec_runs(projects_of(proot), "proj-a", "x", now=NOW)
        assert data["project"] == "proj-a"
        assert data["spec"] == "x"
        assert data["window"] == "today"
        judge = self.lane_of(data, "judge")
        assert len(judge["rounds"]) == 1
        r = judge["rounds"][0]
        assert r["seq"] == 5
        assert r["run_id"] == f"dispute-judge-x-{NOW - 600}"
        assert r["started_ts"] == _iso(NOW - 600)
        assert r["inflight"] is False
        # 7d 窗：5 轮全落窗 → 顶行第 5 轮、底行第 1 轮（started 降序）
        d7 = cc.aggregate_spec_runs(
            projects_of(proot), "proj-a", "x", now=NOW, window="7d"
        )
        rounds7 = self.lane_of(d7, "judge")["rounds"]
        assert [r["seq"] for r in rounds7] == [5, 4, 3, 2, 1]
        assert rounds7[0]["run_id"] == f"dispute-judge-x-{NOW - 600}"
        assert rounds7[-1]["run_id"] == f"dispute-judge-x-{NOW - 4 * 86400}"
        # all 窗 = 全史，与 7d 同集
        dall = cc.aggregate_spec_runs(
            projects_of(proot), "proj-a", "x", now=NOW, window="all"
        )
        assert [r["seq"] for r in self.lane_of(dall, "judge")["rounds"]] == [
            5, 4, 3, 2, 1,
        ]

    def test_roster_full_output_and_alias_merge(self, tmp_path):
        """花名册全量出列：零 run 车道 rounds 空数组、ROSTER 序；观测 run
        按 LANE_ALIASES 归并（dispute-judge→judge、repair→code-fix）。"""
        proot = make_proj(tmp_path, "proj-a")
        priced_run(proot, f"dispute-judge-y-{NOW - 3000}", "done", NOW - 3000, usage=None)
        priced_run(proot, f"repair-y-{NOW - 2000}", "done", NOW - 2000, usage=None)
        data = cc.aggregate_spec_runs(projects_of(proot), "proj-a", "y", now=NOW)
        roster = [lane for lanes in cc.ROSTER.values() for lane in lanes]
        got = [l["lane"] for l in data["lanes"]]
        assert got[: len(roster)] == roster
        assert got[len(roster):] == []  # 无花名册外观测 lane
        # zone 标注既有分区
        assert self.lane_of(data, "judge")["zone"] == "质量线"
        assert self.lane_of(data, "code-fix")["zone"] == "交付线"
        assert self.lane_of(data, "planner")["zone"] == "需求线"
        # 别名归并：dispute-judge 计入 judge、repair 计入 code-fix
        assert [r["run_id"] for r in self.lane_of(data, "judge")["rounds"]] == [
            f"dispute-judge-y-{NOW - 3000}",
        ]
        assert [r["run_id"] for r in self.lane_of(data, "code-fix")["rounds"]] == [
            f"repair-y-{NOW - 2000}",
        ]
        # 零 run 车道空列表（花名册全量出列）
        assert self.lane_of(data, "planner")["rounds"] == []

    def test_inflight_round_listed(self, tmp_path):
        """在飞轮次照常入列且 inflight=true（读侧 IN_FLIGHT_STATUSES 判定）。"""
        proot = make_proj(tmp_path, "proj-a")
        priced_run(proot, f"impl-z-{NOW - 600}", "progress", NOW - 600, usage=None)
        data = cc.aggregate_spec_runs(projects_of(proot), "proj-a", "z", now=NOW)
        rounds = self.lane_of(data, "implementer")["rounds"]
        assert len(rounds) == 1
        assert rounds[0]["seq"] == 1
        assert rounds[0]["inflight"] is True
        assert rounds[0]["run_id"] == f"impl-z-{NOW - 600}"

    def test_archived_removed_and_corrupt_started_skipped(
        self, tmp_path, monkeypatch
    ):
        """归档剔除与损坏行跳过：已归档 SPEC 名下 run 不出现在任何车道；
        started 解析失败行跳过且不占 seq（其余轮 seq 连续）。"""
        proot = make_proj(tmp_path, "proj-a")
        write_archive_state(proot, {"arch-q": T_CREATED})
        priced_run(proot, f"impl-arch-q-{NOW - 5000}", "done", NOW - 5000, usage=None)
        t1, t2 = NOW - 8000, NOW - 3000
        priced_run(proot, f"impl-y-{t1}", "done", t1, usage=None)
        priced_run(proot, f"impl-y-{t2}", "done", t2, usage=None)
        # 读侧注入一条 started 脏值行（get_runs 元数据 started 恒为合法 ISO，
        # 该形态仅来自读层演进代差/手改产物，防御分支以最小注入验证）
        import core.dashboard.data as dd

        real_get_runs = dd.get_runs

        def _with_dirty_row(proot_, spec_name=None, **kw):
            rows = real_get_runs(proot_, spec_name, **kw)
            if spec_name == "y" and rows:
                rows.append(dict(rows[0], run_id="impl-y-dirty", started="not-a-ts"))
            return rows

        monkeypatch.setattr(dd, "get_runs", _with_dirty_row)
        # 归档剔除：查询已归档 SPEC 名（window=all）→ 零轮次
        darch = cc.aggregate_spec_runs(
            projects_of(proot), "proj-a", "arch-q", now=NOW, window="all"
        )
        assert all(l["rounds"] == [] for l in darch["lanes"])
        # 损坏行跳过不占 seq：其余轮 seq 连续 1..2，started 降序
        dy = cc.aggregate_spec_runs(
            projects_of(proot), "proj-a", "y", now=NOW, window="all"
        )
        rounds = self.lane_of(dy, "implementer")["rounds"]
        assert [r["seq"] for r in rounds] == [2, 1]
        assert [r["run_id"] for r in rounds] == [f"impl-y-{t2}", f"impl-y-{t1}"]
        assert not any(
            r["run_id"] == "impl-y-dirty"
            for l in dy["lanes"]
            for r in l["rounds"]
        )

    def test_unknown_project_missing_params_contract(self, tmp_path):
        """数据层防御：project 收窄不到项目（路由契约已挡未知项目）时
        轮次为空、lanes 仍花名册全量出列（不炸、不回落跨项目聚合）。"""
        proot = make_proj(tmp_path, "proj-a")
        priced_run(proot, f"impl-y-{NOW - 600}", "done", NOW - 600, usage=None)
        data = cc.aggregate_spec_runs(
            projects_of(proot), "no-such", "y", now=NOW
        )
        assert all(l["rounds"] == [] for l in data["lanes"])
        assert len(data["lanes"]) == len(
            [lane for lanes in cc.ROSTER.values() for lane in lanes]
        )


# ── 观测 lane 归并（add-arbiter-quality-display 任务 1.2）：arbiter→judge ──


class TestArbiterMergeAggregation:
    """arbiter 归并质量裁决（LANE_ALIASES 新增 arbiter→judge）：org 网格
    judge 卡计数/在飞归属并入、「其他」分区不再单独出卡；spec 视图轮次同
    口径归并出列。"""

    def card_of(self, data, lane):
        hit = [c for z in data["zones"] for c in z["cards"] if c["lane"] == lane]
        assert len(hit) == 1, f"lane card missing: {lane}"
        return hit[0]

    def test_org_arbiter_merges_into_judge_card(self, tmp_path):
        """含 arbiter run 观测：zones 无 lane=arbiter 卡、「其他」无 arbiter；
        judge 卡 runs 计入 arbiter run。"""
        proot = make_proj(tmp_path, "proj-arb", specs={"demo": "implementing"})
        # 窗内 1 条 done arbiter run
        priced_run(proot, f"arbiter-demo-{NOW - 3000}", "done", NOW - 3000, usage=None)
        data = cc.aggregate_org(projects_of(proot), now=NOW)
        # 无 lane=arbiter 卡（全 zones 扫描）
        all_lanes = [c["lane"] for z in data["zones"] for c in z["cards"]]
        assert "arbiter" not in all_lanes
        # 「其他」分区无 arbiter 卡（本 fixture 花名册外零观测 → 分区可整体缺省）
        other = [z for z in data["zones"] if z["zone"] == "其他"]
        if other:
            assert all(c["lane"] != "arbiter" for c in other[0]["cards"])
        # judge 卡（质量线）runs 计入 arbiter run
        judge = self.card_of(data, "judge")
        assert judge["runs"] == 1
        assert judge["zone"] == "质量线"

    def test_org_arbiter_inflight_attributable_to_judge(self, tmp_path):
        """arbiter run 在飞：judge 卡 status=working、attributables 含该 run
        的 {project, spec, run_id}；arbiter 无独立卡片。"""
        proot = make_proj(tmp_path, "proj-arb2", specs={"live": "implementing"})
        priced_run(
            proot, f"arbiter-live-{NOW - 500}", "progress", NOW - 500, usage=None
        )
        data = cc.aggregate_org(projects_of(proot), now=NOW)
        judge = self.card_of(data, "judge")
        assert judge["status"] == "working"
        assert judge["attributables"] == [
            {"project": "proj-arb2", "spec": "live", "run_id": f"arbiter-live-{NOW - 500}"}
        ]
        assert "arbiter" not in [
            c["lane"] for z in data["zones"] for c in z["cards"]
        ]

    def test_spec_runs_arbiter_round_under_judge_lane(self, tmp_path):
        """spec-runs 轮次同口径归并：arbiter run 以 judge 车道出列，不出现
        名为 arbiter 的 lane 条目。"""
        proot = make_proj(tmp_path, "proj-arb3", specs={"x": "implementing"})
        priced_run(proot, f"arbiter-x-{NOW - 4000}", "done", NOW - 4000, usage=None)
        priced_run(proot, f"impl-x-{NOW - 5000}", "done", NOW - 5000, usage=None)
        data = cc.aggregate_spec_runs(projects_of(proot), "proj-arb3", "x", now=NOW)
        lane_names = [l["lane"] for l in data["lanes"]]
        assert "arbiter" not in lane_names
        judge = [l for l in data["lanes"] if l["lane"] == "judge"][0]
        assert [r["run_id"] for r in judge["rounds"]] == [f"arbiter-x-{NOW - 4000}"]
        assert judge["zone"] == "质量线"


# ── 交付流水线（任务 2.5） ────────────────────────────────────────────────


class TestPipelineAggregation:
    def build(self, tmp_path):
        pa = make_proj(tmp_path, "proj-a", specs={
            "d1": "drafted", "i1": "implementing", "i2": "blocked", "i3": "implementing",
        })
        pb = make_proj(tmp_path, "proj-b", specs={"t1": "testing", "p1": "pushed"})
        # i1 有在飞 run（impl- 前缀 + 10 位 epoch 后缀 → run_spec_part=i1）
        priced_run(pa, f"impl-i1-{NOW - 300}", "progress", NOW - 300, usage=None)
        return pa, pb

    def col(self, data, key):
        hit = [c for c in data["columns"] if c["key"] == key]
        assert len(hit) == 1
        return hit[0]

    def test_five_columns_running_and_blocked(self, tmp_path):
        pa, pb = self.build(tmp_path)
        data = cc.aggregate_pipeline(projects_of(pa, pb))
        assert [c["key"] for c in data["columns"]] == [
            "drafted", "ready", "implementing", "verifying", "pushed",
        ]
        counts = {c["key"]: len(c["cards"]) for c in data["columns"]}
        assert counts == {"drafted": 1, "ready": 0, "implementing": 3,
                          "verifying": 1, "pushed": 1}
        impl_cards = {c["spec"]: c for c in self.col(data, "implementing")["cards"]}
        # 在飞卡附 running（lane + 开始时间）
        assert impl_cards["i1"]["running"]["lane"] == "implementer"
        assert impl_cards["i1"]["running"]["started_at"] == _iso(NOW - 300)
        # blocked 卡保留原生 status（侧挂归在制列）
        assert impl_cards["i2"]["status"] == "blocked"
        assert "running" not in impl_cards["i2"]
        assert impl_cards["i3"]["status"] == "implementing"
        # 每卡携带 project + 原生 status
        pushed = self.col(data, "pushed")["cards"]
        assert pushed == [{"project": "proj-b", "spec": "p1", "status": "pushed"}]

    def test_pipeline_project_filter_echo(self, tmp_path):
        pa, pb = self.build(tmp_path)
        data = cc.aggregate_pipeline(projects_of(pa, pb), project="proj-a")
        specs = [c["spec"] for c in data["columns"] for c2 in [c] for c in c2["cards"]]
        assert set(specs) == {"d1", "i1", "i2", "i3"}
        assert data["project"] == "proj-a"
        # projects 回显仍为全集（筛选下拉数据源）
        assert data["projects"] == ["proj-a", "proj-b"]


# ── 执行台账（任务 2.5） ──────────────────────────────────────────────────


class TestLedgerAggregation:
    def test_rows_ordering_and_null_trigger(self, tmp_path):
        pa = make_proj(tmp_path, "proj-a", specs={"s": "implementing"})
        pb = make_proj(tmp_path, "proj-b", specs={"s": "implementing"})
        enable_billing(pa)
        T1, T2, T3, T4 = NOW - 4000, NOW - 3000, NOW - 1000, NOW - 2000
        priced_run(pa, f"impl-s-{T1}", "done", T1)   # T1
        priced_run(pa, f"impl-s-{T2}", "done", T2)   # T2（计价 1.0）
        priced_run(pa, f"impl-s-{T3}", "error", T3)  # T3（error 无 usage 不计价）
        priced_run(pb, f"impl-s-{T4}", "done", T4)   # T4（T1<T4<T3，项目未计价）
        data = cc.aggregate_ledger(projects_of(pa, pb))
        rows = data["rows"]
        assert len(rows) == 4
        # 跨项目按开始时间倒序：T3、T4、T2、T1
        assert [(r["project"], r["started_at"]) for r in rows] == [
            ("proj-a", _iso(T3)), ("proj-b", _iso(T4)),
            ("proj-a", _iso(T2)), ("proj-a", _iso(T1)),
        ]
        for r in rows:
            assert set(r) == {
                "project", "spec", "lane", "outcome", "duration",
                "tokens", "cost", "started_at", "trigger",
            }
            assert r["lane"] == "implementer"
            assert r["outcome"] in ("done", "error")
            # trigger 既有数据缺口：null 不硬造
            assert r["trigger"] is None
        # 计价 run 行带成本/tokens（既有成本口径）；error 行与未计价项目行为 None
        assert rows[0]["cost"] is None  # T3 = error run，无 result.usage
        assert rows[2]["cost"] == pytest.approx(1.0)  # T2 = done + 计价
        assert rows[2]["tokens"] == 1_000_000
        assert rows[1]["cost"] is None  # proj-b 未配计价卡片

    def test_rows_cap_50(self, tmp_path):
        pa = make_proj(tmp_path, "proj-a", specs={"s": "implementing"})
        for i in range(55):
            priced_run(pa, f"impl-s-{i}", "done", NOW - 6000 + i, usage=None)
        data = cc.aggregate_ledger(projects_of(pa))
        assert len(data["rows"]) == 50
        starts = [r["started_at"] for r in data["rows"]]
        assert starts == sorted(starts, reverse=True)
        # 倒序截断保留最近 50 条（最早的 5 条出榜）
        assert data["rows"][0]["started_at"] == _iso(NOW - 6000 + 54)


# ── 裁决收件箱（任务 2.5） ────────────────────────────────────────────────

_CHOICES_A1 = [
    {"id": "retry", "label": "重试", "desc": "重跑验证", "action": "reset_verification"},
    {"id": "abandon", "label": "撤销丢弃", "desc": "软删除归档",
     "action": "abandon", "destructive": True},
    {"id": "ack", "label": "确认观察", "desc": "留痕关闭", "action": "ack_self_heal"},
]
_CHOICES_A2 = [
    {"id": "force_advance", "label": "接受现状推进", "desc": "豁免推进",
     "action": "force_advance"},
]


class TestInboxAggregation:
    def build(self, tmp_path):
        pa = make_proj(tmp_path, "proj-a", specs={"x": "blocked"})
        pb = make_proj(tmp_path, "proj-b", specs={"y": "implementing"})
        write_alerts(pa, [
            {  # 高严重度带 3 选项快照的未决告警
                "id": "al-1", "kind": "escalation", "severity": "critical",
                "created": _iso(NOW - 500), "spec": "x", "run_id": "impl-x-1",
                "signal_type": "sig-a", "handled": False, "choices": _CHOICES_A1,
            },
            {  # 已终态告警 → 不进收件箱
                "id": "al-3", "kind": "escalation", "severity": "critical",
                "created": _iso(NOW - 400), "spec": "x", "handled": True,
                "handled_at": _iso(NOW - 300), "choices": _CHOICES_A1,
            },
            {  # 无 choices 快照的知情类告警 → 不进收件箱
                "id": "al-4", "kind": "signal", "severity": "minor",
                "created": _iso(NOW - 200), "handled": False,
            },
        ])
        write_alerts(pb, [
            {  # 低严重度带选项快照的未决告警
                "id": "al-2", "kind": "escalation", "severity": "major",
                "created": _iso(NOW - 100), "spec": "y",
                "signal_type": "sig-b", "handled": False, "choices": _CHOICES_A2,
            },
        ])
        return pa, pb

    def test_pending_cards_sorted_and_snapshot_exact(self, tmp_path):
        pa, pb = self.build(tmp_path)
        data = cc.aggregate_inbox(projects_of(pa, pb))
        cards = data["cards"]
        # 仅含前两条（未终态且带 choices 快照）；高严重度在前
        assert [c["id"] for c in cards] == ["al-1", "al-2"]
        assert cards[0]["severity"] == "critical"
        # choices 与告警记录内快照逐字段一致（只读快照，不回读注册表）
        assert cards[0]["choices"] == _CHOICES_A1
        assert cards[1]["choices"] == _CHOICES_A2
        # 溯源字段齐全
        assert cards[0]["project"] == "proj-a"
        assert cards[0]["spec"] == "x"
        assert cards[0]["signal_type"] == "sig-a"
        assert cards[0]["created_at"] == _iso(NOW - 500)
        # 纯装配：响应不携带任何执行动作端点引用
        for c in cards:
            assert not any("endpoint" in k or "action_url" in k for k in c)
        # projects 回显全集
        assert data["projects"] == ["proj-a", "proj-b"]

    def test_inbox_project_filter(self, tmp_path):
        pa, pb = self.build(tmp_path)
        data = cc.aggregate_inbox(projects_of(pa, pb), project="proj-b")
        assert [c["id"] for c in data["cards"]] == ["al-2"]
        assert data["project"] == "proj-b"


# ── 端点注册（任务 2.4：真实 DashboardHTTPServer 分派链） ─────────────────


@pytest.fixture()
def cc_server_fx(tmp_path):
    proot = make_proj(tmp_path, "proj-a", specs={"d1": "drafted", "i1": "implementing"})
    enable_billing(proot)
    priced_run(proot, f"impl-i1-{NOW - 300}", "progress", NOW - 300, usage=None)
    cfg = tmp_path / "dashboard.yaml"
    reg = Registry(config_path=cfg)
    reg.save(
        {
            "port": 8787,
            "projects": [{"name": "proj-a", "path": str(proot)}],
            "scan_dirs": [str(tmp_path / "scan-empty")],
        }
    )
    srv = _TestServer(
        reg, Path(__file__).resolve().parents[1] / "core" / "dashboard" / "static"
    )
    yield proot, srv
    srv.stop()


class TestCommandCenterEndpoints:
    def test_five_endpoints_registered(self, cc_server_fx):
        proot, srv = cc_server_fx
        for path in (
            "/api/command-center/kpi",
            "/api/command-center/org",
            "/api/command-center/pipeline",
            "/api/command-center/ledger",
            "/api/command-center/inbox",
        ):
            status, data = srv.get(path)
            assert status == 200, path
            assert "error" not in data, (path, data)
            assert data["projects"] == ["proj-a"]

    def test_endpoint_shapes(self, cc_server_fx):
        _, srv = cc_server_fx
        _, kpi = srv.get("/api/command-center/kpi")
        assert set(kpi) >= {
            "delivered_specs_7d", "human_intervention_rate_7d",
            "run_success_rate_7d", "cost_per_spec_7d", "gateway_health",
        }
        _, org = srv.get("/api/command-center/org")
        assert len(org["edges"]) == 4
        _, pipeline = srv.get("/api/command-center/pipeline")
        assert len(pipeline["columns"]) == 5
        _, ledger = srv.get("/api/command-center/ledger")
        assert ledger["rows"][0]["trigger"] is None
        _, inbox = srv.get("/api/command-center/inbox")
        assert inbox["cards"] == []

    def test_endpoint_project_filter_and_unknown_compat(self, cc_server_fx):
        _, srv = cc_server_fx
        status, data = srv.get("/api/command-center/pipeline?project=proj-a")
        assert status == 200
        assert data["project"] == "proj-a"
        assert data["projects"] == ["proj-a"]
        # 未知项目维持 200 + {"error": ...}（与 collab-graph 同族兼容契约）
        for path in (
            "/api/command-center/kpi",
            "/api/command-center/org",
            "/api/command-center/pipeline",
            "/api/command-center/ledger",
            "/api/command-center/inbox",
        ):
            status, data = srv.get(f"{path}?project=no-such")
            assert status == 200, path
            assert "error" in data, path

    def test_aggregate_methods_are_readonly(self, cc_server_fx):
        """五端点只读、无副作用：重复调用结果一致。"""
        proot, srv = cc_server_fx
        priced_run(proot, f"impl-i1-{NOW - 100}", "done", NOW - 100)
        for path in (
            "/api/command-center/kpi",
            "/api/command-center/org",
            "/api/command-center/spec-runs?project=proj-a&spec=i1",
            "/api/command-center/pipeline",
            "/api/command-center/ledger",
            "/api/command-center/inbox",
        ):
            _, first = srv.get(path)
            _, second = srv.get(path)
            assert first == second, path

    # ── spec-runs 端点（add-command-center-spec-view 任务 2.2/2.3） ──────

    def test_spec_runs_endpoint_registered_and_shape(self, cc_server_fx):
        """端点注册 + 响应形态：{project, spec, window, lanes}，lanes 花名册
        全量出列；window 非法值回落 today。"""
        _, srv = cc_server_fx
        status, data = srv.get("/api/command-center/spec-runs?project=proj-a&spec=i1")
        assert status == 200
        assert "error" not in data
        assert data["project"] == "proj-a"
        assert data["spec"] == "i1"
        assert data["window"] == "today"
        lanes = [l["lane"] for l in data["lanes"]]
        roster = [lane for lanes in cc.ROSTER.values() for lane in lanes]
        assert lanes[: len(roster)] == roster
        assert set(data.keys()) == {"project", "spec", "window", "lanes"}
        # 轮次条目形态 {seq, run_id, started_ts, inflight}
        for l in data["lanes"]:
            for r in l["rounds"]:
                assert set(r.keys()) == {"seq", "run_id", "started_ts", "inflight"}
        # window 非法值防御性回落 today（与 org 同规则）
        status, data = srv.get(
            "/api/command-center/spec-runs?project=proj-a&spec=i1&window=bogus"
        )
        assert status == 200
        assert data["window"] == "today"

    def test_spec_runs_unknown_project_error_contract(self, cc_server_fx):
        """未知项目：200 + {"error": "project not found", ...}（同族契约）。"""
        _, srv = cc_server_fx
        status, data = srv.get(
            "/api/command-center/spec-runs?project=no-such&spec=i1"
        )
        assert status == 200
        assert data["error"] == "project not found"
        assert data["project"] == "no-such"

    def test_spec_runs_missing_required_params_error_contract(self, cc_server_fx):
        """必填参数缺失/空值：200 + error 字典（与未知项目同族契约），
        MUST NOT 回落为跨项目聚合（响应不携带 lanes）。"""
        _, srv = cc_server_fx
        for q in (
            "/api/command-center/spec-runs",
            "/api/command-center/spec-runs?spec=i1",
            "/api/command-center/spec-runs?project=proj-a",
            "/api/command-center/spec-runs?project=&spec=i1",
            "/api/command-center/spec-runs?project=proj-a&spec=",
            "/api/command-center/spec-runs?project=proj-a&spec=&window=all",
        ):
            status, data = srv.get(q)
            assert status == 200, q
            assert "error" in data, q
            assert "lanes" not in data, q


# ── add-distill-run-artifacts 3.3：蒸馏车道花名册收编出卡 ─────────────────


class TestDistillerLaneAggregation:
    """knowledge-distiller 进 ROSTER 运营线后经既有 aggregate_org 出卡：

    - done 终态蒸馏产物 → 运营线出卡（lane/zone/runs/success_rate 正确）；
    - 零 run → 编制内出空卡（runs=0、working=false）；
    - 无 usage 产物 → 成本/tokens 按 None 透传不伪显 0；
    - 「今日/7 日/全量」三窗口口径一致。
    """

    def card_of(self, data, lane):
        hit = [c for z in data["zones"] for c in z["cards"] if c["lane"] == lane]
        assert len(hit) == 1, f"lane card missing: {lane}"
        return hit[0]

    @staticmethod
    def distill_run(proot: Path, stem: str, outcome: str, start_epoch: int) -> Path:
        """写一条蒸馏合成产物（started 开始行 + 终态行；无 usage 数据）。"""
        events = [
            {
                "type": "started",
                "archived": ["2026-10-25-demo"],
                "timestamp": _iso(start_epoch),
            },
        ]
        if outcome == "done":
            events.append({"type": "result", "result": "ok"})
        else:
            events.append({"type": "error", "error": "gateway rejected model"})
        return write_run_file(proot, stem, events, mtime_epoch=start_epoch + 60)

    def test_done_run_card_in_ops_zone(self, tmp_path):
        proot = make_proj(tmp_path, "proj-d", specs={})
        self.distill_run(
            proot,
            f"knowledge-distiller-2026-10-25-demo-{NOW - 3600}",
            "done",
            NOW - 3600,
        )
        data = cc.aggregate_org(projects_of(proot), now=NOW)
        card = self.card_of(data, "knowledge-distiller")
        assert card["zone"] == "运营线"
        assert card["runs"] == 1
        assert card["success_rate"] == 1.0  # 1 done / (1 done + 0 error)
        assert card["status"] == "idle"  # 终态产物无在飞
        assert card["activity_14d"][13] == 1  # 今日落桶（index 13 = 今天）
        # 分区固定序不因扩员变化（运营线在需求/设计/交付/质量之后）
        assert [z["zone"] for z in data["zones"]][-1] == "运营线" or data["zones"][-1][
            "zone"
        ] == "运营线"

    def test_zero_run_roster_card(self, tmp_path):
        """零 run 编制内出卡：runs=0、working=false、成功率/成本缺失。"""
        proot = make_proj(tmp_path, "proj-d0", specs={})
        data = cc.aggregate_org(projects_of(proot), now=NOW)
        card = self.card_of(data, "knowledge-distiller")
        assert card["runs"] == 0
        assert card["status"] == "idle"
        assert card["success_rate"] is None
        assert card["cost"] is None
        assert card["activity_14d"] == [0] * 14

    def test_no_usage_cost_missing_not_zero(self, tmp_path):
        """无 usage 产物（裸 stdout 形态）：成本按 None 透传显示缺失，不伪显 0。"""
        proot = make_proj(tmp_path, "proj-dc", specs={})
        enable_billing(proot)  # 计价表在场：缺失读数走产物尾窗 → 无 usage → None
        self.distill_run(
            proot,
            f"knowledge-distiller-2026-10-25-demo-{NOW - 3600}",
            "done",
            NOW - 3600,
        )
        data = cc.aggregate_org(projects_of(proot), now=NOW)
        card = self.card_of(data, "knowledge-distiller")
        assert card["cost"] is None
        # 汇总合计不含蒸馏 run 成本：仅 planner 派生固定 $0（既有语义），
        # 蒸馏无 usage 不贡献；蒸馏卡自身按 None 透传不伪显 0
        assert data["summary"]["cost_total"] == pytest.approx(0.0)

    def test_error_run_counts_in_success_denom(self, tmp_path):
        proot = make_proj(tmp_path, "proj-de", specs={})
        self.distill_run(
            proot,
            f"knowledge-distiller-2026-10-25-demo-{NOW - 3600}",
            "error",
            NOW - 3600,
        )
        data = cc.aggregate_org(projects_of(proot), now=NOW)
        card = self.card_of(data, "knowledge-distiller")
        assert card["runs"] == 1
        assert card["success_rate"] == 0.0  # 0 done / (0 done + 1 error)

    def test_three_windows_consistent(self, tmp_path):
        """「今日/7 日/全量」三窗口口径一致：今日 1 ⊆ 7 日 2 ⊆ 全量 2。"""
        proot = make_proj(tmp_path, "proj-dw", specs={})
        self.distill_run(
            proot,
            f"knowledge-distiller-2026-10-25-demo-{NOW - 3600}",
            "done",
            NOW - 3600,
        )
        # 昨日（7 日窗内、今日窗外）
        self.distill_run(
            proot,
            f"knowledge-distiller-2026-10-24-demo-{NOW - 90000}",
            "done",
            NOW - 90000,
        )
        d_today = cc.aggregate_org(projects_of(proot), now=NOW)
        d_7d = cc.aggregate_org(projects_of(proot), now=NOW, window="7d")
        d_all = cc.aggregate_org(projects_of(proot), now=NOW, window="all")
        assert self.card_of(d_today, "knowledge-distiller")["runs"] == 1
        assert self.card_of(d_7d, "knowledge-distiller")["runs"] == 2
        assert self.card_of(d_all, "knowledge-distiller")["runs"] == 2
        # 三窗口均落运营线出卡
        for d in (d_today, d_7d, d_all):
            assert self.card_of(d, "knowledge-distiller")["zone"] == "运营线"

    # ── fix-distill-observation-gaps 1.2：归档清单剔除豁免蒸馏车道 ────────

    def test_archived_spec_distill_exempt_original_name(self, tmp_path):
        """已归档 SPEC 原始名形态（push 触发时代）蒸馏 done 产物豁免剔除：

        run_id 中段直出派发名 → run_spec_part 剥段结果与 STATE.archive.md
        清单键全等（豁免前该形态在全部窗口被剔除——本次修复的缺陷本体）；
        豁免后运营线蒸馏卡 runs=1、成功率含分母、last_activity 更新。
        """
        from core.agent_runner.run_files import run_spec_part

        proot = make_proj(tmp_path, "proj-dar", specs={})
        write_archive_state(proot, {"demo": T_CREATED})
        stem = f"knowledge-distiller-demo-{NOW - 3600}"
        # 前置锚点：剥段结果与清单键全等（剔除条件确实命中该形态）
        assert run_spec_part(stem) == "demo"
        self.distill_run(proot, stem, "done", NOW - 3600)
        for win in ("today", "7d", "all"):
            data = cc.aggregate_org(projects_of(proot), now=NOW, window=win)
            card = self.card_of(data, "knowledge-distiller")
            assert card["runs"] == 1, win
            assert card["success_rate"] == 1.0, win  # 成功率分母含该 run
        card = self.card_of(
            cc.aggregate_org(projects_of(proot), now=NOW, window="all"),
            "knowledge-distiller",
        )
        assert card["last_activity_ts"] == _iso(NOW - 3600)
        assert card["status"] == "idle"  # 终态产物无在飞

    def test_archived_spec_distill_exempt_date_prefixed_name(self, tmp_path):
        """带日期前缀归档目录名形态（归档触发时代）蒸馏 done 产物同样计数——
        豁免按 raw lane 判定、与 spec 段名形态无关（形态无关性锚点，与
        tests/test_run_spec_prefixed_attribution.py::test_aggregate_org_archive_filter_not_hit
        同口径互证）。"""
        proot = make_proj(tmp_path, "proj-dap", specs={})
        write_archive_state(proot, {"demo": T_CREATED})
        self.distill_run(
            proot,
            f"knowledge-distiller-2026-10-25-demo-{NOW - 3600}",
            "done",
            NOW - 3600,
        )
        data = cc.aggregate_org(projects_of(proot), now=NOW, window="all")
        card = self.card_of(data, "knowledge-distiller")
        assert card["runs"] == 1
        assert card["zone"] == "运营线"

    def test_archived_spec_non_distill_lanes_still_removed(self, tmp_path):
        """非蒸馏 lane 不回归：已归档 SPEC 名下 impl- 产物与 LANE_ALIASES
        归一 lane（dispute-judge→judge）产物仍被全窗剔除，「其他」分区不收
        归档名 run（豁免不得重排序改变 lane 收集时机）。"""
        proot = make_proj(tmp_path, "proj-dnx", specs={})
        write_archive_state(proot, {"arch-q": T_CREATED})
        priced_run(proot, f"impl-arch-q-{NOW - 3600}", "done", NOW - 3600, usage=None)
        priced_run(
            proot,
            f"dispute-judge-arch-q-{NOW - 3600}",
            "done",
            NOW - 3600,
            usage=None,
        )
        data = cc.aggregate_org(projects_of(proot), now=NOW, window="all")
        assert self.card_of(data, "implementer")["runs"] == 0
        assert self.card_of(data, "judge")["runs"] == 0  # dispute-judge 归并卡
        # 「其他」分区零计数（归档名 run 不进任何 lane 统计）
        other_cards = [
            c for z in data["zones"] if z["zone"] == cc.OTHER_ZONE for c in z["cards"]
        ]
        assert other_cards == []
