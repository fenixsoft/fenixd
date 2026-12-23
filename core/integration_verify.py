"""core/integration_verify.py — 集成验证车道核心（add-integration-verify 1.1/1.3/2.1）。

SPEC 生命周期内的真实工位集成验证：立项声明读取、机械验证通过后的追加轮、
done SPEC 的一次性触发轮、每轮独占 playgroup 容器（用后即毁）、agent 车道
逐场景执行与留痕、探测承接与缺席降级。

解耦边界（design D7，延续 tests/test_core_playgroup_decoupling_guard.py 白名单
机制）：本模块是 core/ 树内**唯一**允许持有 ``-m playgroup`` CLI 子进程字面量
的非 dashboard 文件（集成验证车道本体）；playgroup 缺席时全部操作折叠为轮次
infra 失败落账（原因=工位未安装），MUST NOT 抛未捕获异常、MUST NOT 影响无关
车道。本模块被守卫测试白名单收编（tests/test_integration_verify.py
TestIntegrationVerifyDecouplingGuard）。

轮次台账（design D1）：``.fenix/iv/<spec>/<轮次>.json``，与 ``.fenix/runs/``
平级不混用。轮次是独立台账实体，不写入 STATE.md；done SPEC 的追加轮
MUST NOT 触碰 SPEC 状态。

轮次记录形状::

    {
      "spec": str, "round": int,
      "trigger": "立项声明" | "done追加" | "用户重发",
      "flavor": "windows" | "windows-ssh" | "linux-ssh" | "android",
      "status": "queued" | "running" | "passed" | "failed" | "stopped",
      "requested_at": iso8601 UTC | None,   # 触发信号受理时刻（自动衔接轮为 None）
      "phase_at": {"creating": iso8601, "agent": iso8601},  # 阶段进入时刻：agent − creating 即轮次启动耗时
      "endpoint": str,           # 实际容器端点名（create 后回填）
      "expected_endpoint": str,  # 期望端点名 iv-<spec>-<round>（CLI 不支持
                                 # 自定义 id 时以台账映射为准并标注）
      "endpoint_mapped": bool,   # True = 实际端点与期望名不一致（映射兜底）
      "gate": bool,              # SPEC 处于 integrating 时的活跃轮为 gate 轮
      "scenarios": [{"id"/"name": str, ...}],
      "scenario_source": "spec声明" | "交付物冒烟清单",
      "started_at": iso8601 UTC, "finished_at": iso8601|None,
      "duration_seconds": float|None,
      "progress": {"done": int, "total": int},
      "verdicts": [{"scenario": int, "name": str, "status": "pass|fail|skip",
                    "note": str, "ts": iso8601}],
      "verdict_received_at": {"<场景序号>": iso8601},  # 车道首次见到该场景判词的
                             # 时刻（agent 自填的 ts 不可信：round 28 实证偏差
                             # 25 分钟）；只增不改，终态轮不再写
      "summary": str,
      "failure_kind": "infra"|"scenario"|"agent"|None,
      "reason": str,             # infra 失败原因 / 终止操作者等
      "operator": str|None,      # stopped 轮的操作者（user/timeout）
    }

实时进度（design D4）：agent 会话逐场景向 ``.fenix/iv/<spec>/round-<n>.progress.jsonl``
追加判词行，``merged_round_view`` 读侧实时合并——进度回写不依赖轮终态，
GUI 轮询即可观察。
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from core.config import ConfigLoader
from core.fs_utils import atomic_write_text
from core.platform import api as pal
from core.proc_utils import kill_process_group

# 模块级日志通道（code-review item f828ec1f0c88）：save_round 等模块级台账
# 写失败经裸 ``getLogger("fenixd.integration_verify")`` 记 WARNING 留排查痕迹
# （fs_utils/proc_utils 等模块级通道同款；daemon 内经传播语义落项目
# fenix-harness.log，多项目归属局限见 core/logger.py 注释）。车道级日志仍走注入
# logger（IntegrationVerifyLane._log）。
_logger = logging.getLogger("fenixd.integration_verify")

# ── 常量 ────────────────────────────────────────────────────────────────

# 轮次台账根（相对项目根；与 .fenix/runs 平级不混用，design D1）
IV_DIRNAME = "iv"

# 轮次状态：queued（并发排队瞬态）→ running → passed | failed | stopped
ROUND_QUEUED = "queued"
ROUND_RUNNING = "running"
ROUND_PASSED = "passed"
ROUND_FAILED = "failed"
ROUND_STOPPED = "stopped"
ROUND_TERMINAL_STATUSES = (ROUND_PASSED, ROUND_FAILED, ROUND_STOPPED)

# 判词行合法 status 变体归一表（code-review item 882ccf57203d）：agent 常把
# 判词状态写成 passed/failed 及大小写变体（同仓 fast_track_result.
# SCENARIO_STATUSES 特意收录 pass/passed、fail/failed 双词表并注明这是
# agent 常见输出形态，verdict_check._FAST_TRACK_SCENARIO_STATUSES 同款容错）。
# 归一后参与 fail 判定与台账落账；归一后仍无有效判词一律判失败（fail-closed），
# 见 adopt_verdicts。
VERDICT_STATUS_ALIASES = {
    "pass": "pass", "passed": "pass",
    "fail": "fail", "failed": "fail",
    "skip": "skip",
}

# 触发来源（design D1 / spec「轮次状态与生命周期」）
TRIGGER_DECLARED = "立项声明"
TRIGGER_DONE_APPEND = "done追加"
TRIGGER_USER_RESEND = "用户重发"

# 探测超时（design D5：5s 窗口；超时按未安装语义，不重试风暴）
# describe 深探测对每个不可达端点 tcp_probe 各 3s（endpoint.py:313），
# physical+img-verify 同时不可达 ≈ 6s+；round 18 实证 5s 必超时误判
# "工位未安装"（dashboard 面已同批抬到 30s，此处为车道自己的预算）。
PROBE_TIMEOUT_SECONDS = 30.0
# 容器 create/destroy 子进程超时。轮次工位 = playgroup CLI 的 create 段：
# 金盘校验 → 跨进程串行锁等待（PLAYGROUP_CREATE_LOCK_TIMEOUT 缺省 900s）→ IO
# 压力预检（PLAYGROUP_IO_PRESSURE_WAIT 缺省 60s）→ overlay 准备 → compose up
# （预算 2400s）→ SSH 直引导等待（IV_ROUND_SSH_WAIT_SECONDS）。超时必须覆盖
# 这条最坏等待链之和（900+60+2400+600=3960），否则仍在排队/引导中的 create
# 会被误杀成 infra 失败。常态下 create → SSH 就绪约 20s（金盘 overlay 直引导；
# 早期「镜像内置盘播种进匿名卷」形态曾达 8–14 分钟）。
CONTAINER_CREATE_TIMEOUT_SECONDS = 4200.0
# create 子进程自管超时循环的单次 communicate 窗口（item 32b1185b2731）：
# 短窗轮询到点即可按进程组收割，窗口取值不影响总预算与输出完整性
# （communicate 超时重试不丢已产出字节）
CREATE_TIMEOUT_POLL_SECONDS = 5.0
# 收割整组后等管道写端关闭、排空回收的收尾窗口（组已死，EOF 应立返；
# 纯兜底上限，防逃逸出进程组的怪异孙进程把收尾拖死）
CREATE_REAP_DRAIN_SECONDS = 30.0
# 销毁预算须覆盖 compose stop_grace_period(30s)+Windows 容器 QEMU 停止+compose 收尾；
# 60s 会把 grace 内的正常停止误判为超时，容器存活（round 6 实证）
CONTAINER_DESTROY_TIMEOUT_SECONDS = 300.0
# create --wait-timeout 传参（轮次工位 = 只读 qcow2 金盘的 overlay 直引导，
# 实测 create → SSH 就绪约 20s；CLI 缺省 1800 面向常规工位首次装机）
IV_ROUND_SSH_WAIT_SECONDS = 600
# 轮次工位运行时基座镜像缺省：系统盘由 playgroup 金盘提供（CLI 为每轮建 qcow2
# overlay 并 bind mount 到 /storage，不再把镜像内置盘播种进匿名卷），镜像只需
# 提供 dockur/QEMU——缺省 dockurr/windows:latest（与常规工位 compose 缺省同
# 镜像；compose/iv-round.yml pull_policy=never 只取本地）。可经配置
# iv.base_image 覆盖。
# 历史：曾用烘焙镜像 playgroup-windows:<tag>（70GB，内置 32GiB 盘）作基座，
# 每轮 create 需整盘播种 8–14 分钟；slim 烘焙镜像 playgroup-windows-slim:
# 4d533f555890 于 2026-12-06 切入后同日回退——烘焙快照缺 dockur 已装机标记
# windows.boot 被判未装完（进全新装机模式），叠加当晚泄漏 overlay 挂载致
# create 病态；该镜像本体已在迁 NVMe 前清理中删除。slim 现以金盘形态接入
# （fenixd-playgroup `make gold` / `playgroup gold`，制作时规范化标记）。
DEFAULT_IV_BASE_IMAGE = "dockurr/windows:latest"

# 并发上限缺省（design D4：iv.max_parallel 默认 2，防多容器内存叠加失控）
DEFAULT_MAX_PARALLEL = 2
# 单轮 agent 会话墙钟超时缺省（超时轮置 stopped 并销毁容器；design D4
# 「超时监督对齐既有 agent 超时治理」——收割经 harness one_shot 两段式
# SIGTERM→SIGKILL 进程组清场，与 judge/蒸馏等一次性车道同源）
DEFAULT_ROUND_TIMEOUT_SECONDS = 7200.0
# 单场景失败重试上限（spec「场景失败即轮次失败候选」：重试上限后判 fail）
SCENARIO_RETRY_LIMIT = 2

# 轮次开始横幅（工位桌面的说明窗口，见 show_round_banner）的子进程预算：横幅脚本
# 只打印几行文字，run-visible 的一轮投递 + 计划任务 + 轮询约 5 秒
BANNER_TIMEOUT_SECONDS = 90.0

# fenixd-playgroup 仓检出位置（CLI 运行 cwd；只读+生命周期消费既有契约，
# MUST NOT 修改对方仓任何文件——沿 playgroup 数据面同款纪律）
DEFAULT_PLAYGROUP_REPO_DIR = "/root/fenixd-playgroup"

# playgroup 家目录（registry.json / logs/<endpoint>.jsonl）
PLAYGROUP_HOME_NAME = ".fenix-playgroup"

# 期望端点名前缀（孤儿收敛判定锚：registry 中 iv- 前缀且无活跃轮对应 → 销毁）
IV_ENDPOINT_PREFIX = "iv-"

# ── 工位形态（add-iv-workstation-flavors D1）────────────────────────────
# 形态名集合单源（playgroup create --flavor 取值；CLI 消费单点在本模块，
# 守住解耦白名单）。轮次形态来源优先级：触发信号显式形态 > 配置 iv.flavor
# > windows；自动追加轮不经信号通道，只取配置。
IV_FLAVORS = ("windows", "windows-ssh", "linux-ssh", "android")
IV_DEFAULT_FLAVOR = "windows"
# 形态 → describe.capabilities 能力键（windows 恒可用，无对应能力键）
IV_FLAVOR_CAPABILITY = {
    "windows-ssh": "windows_ssh",
    "linux-ssh": "linux_ssh",
    "android": "android",
}
# capabilities 新增能力键全集：任一键**存在**即视为新版 CLI（值可为 false，
# 判据是键存在而非为真——旧版 playgroup 零行为变化，design D2）
IV_CAPABILITY_KEYS = ("windows_ssh", "linux_ssh", "android", "terminal")

# 轮次时间戳格式（日志层 UTC aware 写入契约：aware isoformat，与
# admin_store 既有写侧口径一致；读侧 timelib.parse_ts 兼容）
from datetime import datetime, timezone  # noqa: E402 — 常量段之后的既有依赖


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ── 路径与声明 ──────────────────────────────────────────────────────────


def iv_dir(project_root, spec: str) -> Path:
    """轮次台账目录 ``<project_root>/.fenix/iv/<spec>``。"""
    return Path(project_root) / ".fenix" / IV_DIRNAME / str(spec)


def _round_path(project_root, spec: str, round_no: int) -> Path:
    return iv_dir(project_root, spec) / f"{int(round_no)}.json"


def _progress_path(project_root, spec: str, round_no: int) -> Path:
    return iv_dir(project_root, spec) / f"round-{int(round_no)}.progress.jsonl"


def _spec_name_safe(spec: str) -> str:
    """SPEC 名 → 端点名安全段（非法字符折叠为 '-'；防路径分隔符注入 CLI）。"""
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "-", str(spec or "").strip())
    cleaned = cleaned.strip("-.") or "spec"
    return cleaned[:80]


def expected_endpoint(spec: str, round_no: int) -> str:
    """期望容器端点名（design D3：``iv-<spec>-<轮次>`` 形态）。"""
    return f"{IV_ENDPOINT_PREFIX}{_spec_name_safe(spec)}-{int(round_no)}"


# ── 形态取值归一与能力门控（add-iv-workstation-flavors D1/D2）──────────


def normalize_iv_flavor(value) -> str:
    """形态值归一：合法值原样返回；缺失/空 → windows；非法值 → windows 并留痕。

    显式 trigger 参数不走本函数（非法值由路由 400 拒绝）；本函数服务于
    配置 ``iv.flavor`` 与信号中的形态值（spec：非法值回退 windows 并留痕，
    MUST NOT 落 infra 失败）。
    """
    if value is None:
        return IV_DEFAULT_FLAVOR
    text = str(value).strip()
    if not text:
        return IV_DEFAULT_FLAVOR
    if text in IV_FLAVORS:
        return text
    _logger.warning(
        "集成验证形态值非法 '%s'，已回退 %s（配置/信号形态归一）",
        text, IV_DEFAULT_FLAVOR,
    )
    return IV_DEFAULT_FLAVOR


def is_valid_iv_flavor(value) -> bool:
    """显式 trigger 形态合法性判定（路由层 400 判据）。"""
    return isinstance(value, str) and value in IV_FLAVORS


def _signal_flavor(value) -> "str | None":
    """触发信号显式形态：缺失/空白 → None；非法 → 留痕后 None（回配置）。"""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text in IV_FLAVORS:
        return text
    _logger.warning(
        "集成验证触发信号携带非法形态 '%s'，已回退配置缺省（信号形态归一）", text)
    return None


def resolve_round_flavor(signal_flavor=None, config_flavor=None) -> str:
    """轮次形态解析：信号显式形态 > 配置 ``iv.flavor`` > windows。

    自动追加轮不传 signal_flavor（不经信号通道），只取配置。
    """
    return _signal_flavor(signal_flavor) or normalize_iv_flavor(config_flavor)


def flavor_available(flavor, capabilities) -> bool:
    """形态就绪判定：windows 恒可用；其余要求 capabilities 对应键为真。"""
    if flavor == IV_DEFAULT_FLAVOR:
        return True
    key = IV_FLAVOR_CAPABILITY.get(str(flavor or ""))
    return bool(key) and isinstance(capabilities, dict) and capabilities.get(key) is True


def has_new_capability_keys(capabilities) -> bool:
    """是否新版 CLI：capabilities 出现任一新增能力键（键存在即可，值可为 false）。"""
    return isinstance(capabilities, dict) and any(k in capabilities for k in IV_CAPABILITY_KEYS)


def read_spec_declaration(project_root, spec: str) -> "dict | None":
    """读 SPEC 目录 ``.spec.yaml``（活跃侧）；缺失/解析失败/非映射 → None。"""
    yaml_path = Path(project_root) / "spec" / "changes" / str(spec) / ".spec.yaml"
    try:
        import yaml

        data = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — 缺失/解析失败统一按未声明
        return None
    return data if isinstance(data, dict) else None


def spec_declares_integration_verify(project_root, spec: str) -> bool:
    """立项声明判定：``.spec.yaml`` ``integration_verify`` 严格为 True。

    声明值经提升预检 lint 校验（promotion._lint_integration_verify）后落盘
    的合法值只有布尔；读侧仍以 ``is True`` 严格判定——字符串 "true"/数字 1
    等非法值不触发集成验证车道（校验与读侧双保险，spec「非法声明值提升
    预检报错」）。
    """
    data = read_spec_declaration(project_root, spec)
    if not data:
        return False
    return data.get("integration_verify") is True


def validate_declaration_value(value) -> str:
    """声明值合法性校验（提升预检用）；合法返回空串，非法返回错误描述。

    仅接受布尔（True/False）；缺失返回空串（未声明 = 合法，行为零变化）。
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return ""
    return (
        f"integration_verify 声明值非法（{value!r}）：仅接受布尔 true/false；"
        "处方：把该行改为 `integration_verify: true` 或删除该行，"
        "保存后由 30 分钟周期扫描自动重试晋升"
    )


# ── 轮次台账 CRUD ───────────────────────────────────────────────────────


def read_rounds(project_root, spec: str) -> list:
    """读 SPEC 全部轮次记录（按轮次号升序）；目录缺失/损坏条目 fail-open。

    单条损坏（非 JSON/顶层非 dict/缺 round 键）跳过不中断——台账是纯增量
    文件，单文件损坏 MUST NOT 让时间轴与 API 整体不可用（spec「台账损坏
    容错」）。
    """
    d = iv_dir(project_root, spec)
    try:
        files = sorted(d.glob("*.json"))
    except OSError:
        return []
    rounds: list = []
    for p in files:
        # 台账文件名收敛为 <轮次号>.json 纯数字形态（_round_path 单一写点，
        # item 76928c71a244）：agent 会话产物 round-<n>.result.json（agent
        # 自由书写的 JSON，契约不禁止额外键）同样命中 *.json glob，不能只靠
        # 「记录恰含 int round 键」做形状判别——产物一旦带整型 round 键即混入
        # 轮次时间轴（抬高 next_round_number、running 态还会经 active_rounds
        # 触发每 SPEC 轮互斥）。非纯数字文件名一律非台账，直接跳过。
        if not p.stem.isdigit():
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            continue
        if not isinstance(data, dict) or not isinstance(data.get("round"), int):
            continue
        rounds.append(data)
    rounds.sort(key=lambda r: r["round"])
    return rounds


def read_round(project_root, spec: str, round_no: int) -> "dict | None":
    """读单轮记录；缺失/损坏 → None。"""
    try:
        raw = _round_path(project_root, spec, round_no).read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def next_round_number(project_root, spec: str) -> int:
    """下一轮次号 = 现有最大轮次号 + 1（空台账从 1 起）。"""
    rounds = read_rounds(project_root, spec)
    return (max((r["round"] for r in rounds), default=0)) + 1


def create_round(
    project_root, spec: str, trigger: str, gate: bool, scenarios: list,
    scenario_source: str, requested_at: "str | None" = None,
    flavor: str = IV_DEFAULT_FLAVOR,
) -> dict:
    """创建轮次记录（status=queued，排队/执行由车道推进）并原子落盘。

    ``requested_at``：触发信号的受理时刻（dashboard trigger.json 的
    requested_at；声明 SPEC 的自动衔接轮不经信号通道，为 None）。
    ``flavor``：本轮工位形态（spec「每轮独占容器编排」；旧台账缺字段按
    windows 读）。
    """
    round_no = next_round_number(project_root, spec)
    record = {
        "spec": str(spec),
        "round": round_no,
        "trigger": str(trigger or TRIGGER_DONE_APPEND),
        "status": ROUND_QUEUED,
        "flavor": normalize_iv_flavor(flavor),
        "phase": "queued",
        "phase_at": {},
        "requested_at": requested_at or None,
        "endpoint": "",
        "expected_endpoint": expected_endpoint(spec, round_no),
        "endpoint_mapped": False,
        "gate": bool(gate),
        "scenarios": list(scenarios or []),
        "scenario_source": str(scenario_source or ""),
        "started_at": _now_iso(),
        "finished_at": None,
        "duration_seconds": None,
        "progress": {"done": 0, "total": len(scenarios or [])},
        "verdicts": [],
        "verdict_received_at": {},
        "summary": "",
        "failure_kind": None,
        "reason": "",
        "operator": None,
    }
    save_round(project_root, spec, record)
    return record


def save_round(project_root, spec: str, record: dict) -> bool:
    """轮次记录原子落盘（mkstemp + os.replace，经 fs_utils.atomic_write_text）。"""
    try:
        d = iv_dir(project_root, spec)
        d.mkdir(parents=True, exist_ok=True)
        atomic_write_text(
            _round_path(project_root, spec, record.get("round")),
            json.dumps(record, ensure_ascii=False, indent=2),
        )
        return True
    except OSError as e:
        # 失败留痕不静默（item f828ec1f0c88）：磁盘满/权限故障时判词采纳、
        # 阶段推进、终态落账都可能在此静默丢失（轮次台账停在 running 而容器
        # 已销毁，无任何排查痕迹），与模块其余路径「失败留痕不静默」的防御
        # 风格不符——记 WARNING（含 spec/round 与异常摘要）后维持 False 返回。
        _logger.warning(
            "轮次台账落盘失败 '%s' #%s: %s: %s（本次写丢失，台账可能停留在旧值）",
            spec, record.get("round"), type(e).__name__, e,
        )
        return False


def update_round(project_root, spec: str, round_no: int, updates: dict) -> "dict | None":
    """读-改-写单轮记录（整记录原子替换）；条目缺失返回 None。

    并发面：同轮记录的写者有车道执行线程自身与停止路径，读-改-写全程持
    _FINISH_LOCK（item 691fbd1bffb3）：无锁 RMW 时停止看门狗的 finish_round
    可落在 read_round 与 save_round 之间的窗口，本函数会以读到的陈旧
    status=running 连同新 verdicts 一并写回，把已落终态的轮复活为 running，
    随后 finish_round 读到非终态即照常落账并二次触发终态回调——正是
    item 47580db78388 读后复核要消除的形态。持同一把锁后读到的 status
    恒为当前值：已终态轮的 verdicts/summary 补写按终态原样保留
    （finish_round 读后复核仍拒绝二次落账），终态互斥前提（写者不携带
    陈旧 status）恢复成立；车道内锁只护 _procs/_threads 簿记，不串行化
    本函数；跨进程读者（API/时间轴）经原子替换读到完整旧值或完整新值。
    """
    with _FINISH_LOCK:
        record = read_round(project_root, spec, round_no)
        if record is None:
            return None
        record.update(updates)
        save_round(project_root, spec, record)
        return record


# 终态落账互斥（code-review item 47580db78388）：停止路径 _do_stop（看门狗
# 线程）与执行线程收尾（_do_execute 采纳/会话失败、_execute 异常兜底）的
# 「检查非终态 → 落终态 → _fire_terminal」check-then-act 序列全程不在车道
# 锁内（车道内锁只护 _procs/_threads 簿记），轮次收尾窗口（容器销毁可达
# 数百秒、判词采纳与落账耗数秒）用户终止时两线程可同时通过非终态检查，
# 后落者覆写先落终态并二次触发终态回调（gate 轮台账 stopped 与 SPEC 已按
# passed 完成 integrating→done 结算分叉）。finish_round 持本锁读后复核：
# 已终态记录拒绝覆写并返回 None，调用方判空跳过 _fire_terminal——每轮
# 终态落账与终态回调恰好一次。
_FINISH_LOCK = threading.Lock()


def _mark_phase(project_root, spec: str, round_no: int, phase: str,
                updates: "dict | None" = None) -> None:
    """记阶段进入时刻（``phase_at[phase] = now``）并合并写入 ``updates``。

    台账自此直接给出轮次启动耗时（``phase_at.agent − phase_at.creating``），
    不必再从 playgroup 操作日志反推 create 完成时刻。读-改-写与 update_round
    同持 ``_FINISH_LOCK``（防陈旧 status 复活已终态轮，见该函数注释）。
    """
    with _FINISH_LOCK:
        record = read_round(project_root, spec, round_no)
        if record is None:
            return
        phases = dict(record.get("phase_at") or {})
        phases[phase] = _now_iso()
        record.update(updates or {})
        record["phase"] = phase
        record["phase_at"] = phases
        save_round(project_root, spec, record)


def finish_round(
    project_root, spec: str, round_no: int, status: str,
    failure_kind: "str | None" = None, reason: str = "", operator: "str | None" = None,
) -> "dict | None":
    """轮次落终态：置 status/finished_at/duration_seconds 与失败归因。

    容器销毁由调用方（车道执行体）在落终态前完成——本函数只管台账。
    已终态记录拒绝覆写并返回 None（读后复核持 _FINISH_LOCK，item
    47580db78388）：先落者胜出并独占终态回调，后到者（如停止看门狗对
    执行线程采纳收尾窗口的终止）不得以 stopped 覆写 passed/failed。
    """
    with _FINISH_LOCK:
        record = read_round(project_root, spec, round_no)
        if record is None:
            return None
        if record.get("status") in ROUND_TERMINAL_STATUSES:
            return None
        started = record.get("started_at") or ""
        duration = None
        from core.timelib import parse_ts

        start_ts = parse_ts(started)
        if start_ts is not None:
            duration = max(0.0, (time.time() - start_ts.timestamp()))
        record.update({
            "status": status,
            "finished_at": _now_iso(),
            "duration_seconds": duration,
            "failure_kind": failure_kind,
            "reason": str(reason or ""),
            "operator": operator,
        })
        # 终态轮以台账判词为准回填 progress（实时面 progress.jsonl 可能滞后）
        verdicts = record.get("verdicts") or []
        record["progress"] = {
            "done": len(verdicts),
            "total": len(record.get("scenarios") or []),
        }
        save_round(project_root, spec, record)
        return record


def read_progress_lines(project_root, spec: str, round_no: int) -> list:
    """读轮次实时判词流（round-<n>.progress.jsonl）；坏行跳过不中断。

    agent 会话逐场景追加的判词行（进度实时回写通道，design D4）；文件
    缺失（轮刚建/会话尚未产出）返回空列表。
    """
    try:
        raw = _progress_path(project_root, spec, round_no).read_text(encoding="utf-8")
    except OSError:
        return []
    out: list = []
    # 按 \n 硬分割而非 splitlines()：写侧 json.dumps 不转义 U+2028 等分隔符，splitlines() 会把含该字符的判词行裂半丢弃
    for line in raw.split("\n"):
        stripped = line.strip()
        if not stripped:
            continue
        try:
            item = json.loads(stripped)
        except (ValueError, RecursionError):
            continue
        if isinstance(item, dict):
            out.append(item)
    return out


def append_progress_lines(project_root, spec: str, round_no: int, items: list) -> bool:
    """追加判词行到实时判词流（agent 会话逐场景回写通道；测试注入同用）。

    追加模式写（O_APPEND 语义），坏行由读侧跳过；目录不存在自动创建。
    """
    try:
        d = iv_dir(project_root, spec)
        d.mkdir(parents=True, exist_ok=True)
        payload = "".join(
            json.dumps(item, ensure_ascii=False) + "\n"
            for item in items
            if isinstance(item, dict)
        )
        with _progress_path(project_root, spec, round_no).open("a", encoding="utf-8") as f:
            f.write(payload)
        return True
    except OSError:
        return False


def merged_round_view(project_root, spec: str, round_no: int) -> "dict | None":
    """轮次记录 + 实时判词流合并视图（API/时间轴读取单点）。

    实时面（progress.jsonl）非空时以流内判词覆盖台账 verdicts 并重算
    progress.done——运行中轮的进度不依赖终态回写；终态轮台账 verdicts
    已在 finish 时采纳流内容，两侧一致。判词状态经 _verdict_status 变体
    归一（item 726bb534df71），与 adopt_verdicts 的台账口径一致。
    """
    record = read_round(project_root, spec, round_no)
    if record is None:
        return None
    # phase 缺省回填（旧台账无 phase 字段）：running 视为 agent（场景执行），
    # 其余按 status 对应初值——前端 phase 文案不因旧数据空转
    record.setdefault("phase", "agent" if record.get("status") == ROUND_RUNNING else "queued")
    # 轮次会话 run 记录的句柄：时间轴轮次视图/弹窗据此复用「查看运行记录」控件
    if record.get("round"):
        record["run_id"] = round_run_id(str(record.get("spec") or ""), int(record["round"]))
        record["run_harness"] = "claude"
    live = read_progress_lines(project_root, spec, round_no)
    if live:
        # 判词状态变体归一（item 726bb534df71）：passed/failed 等变体统一为
        # pass/fail 规范值后再计 done 并落视图，与 adopt_verdicts 台账口径
        # 对齐——原样透传时 agent 写成 passed 的行不计入进度，GUI 轮询看到的
        # done 长期小于实际完成数；非法判词行同 adopt_verdicts 丢弃不参与
        # 统计。同场景多条判词行（失败重试）按序号去重取末条（item
        # 2fb3f1171875，口径同 adopt_verdicts）：按行计数会把重试场景计成
        # 多次、done 超过 total
        latest: dict = {}
        unkeyed: list = []
        for v in live:
            norm = _verdict_status(v)
            if norm is None:
                continue
            out = dict(v)
            out["status"] = norm
            key = _receipt_key(v)
            if key is None:
                unkeyed.append(out)
            else:
                latest[key] = out
        verdicts = list(latest.values()) + unkeyed
        record["verdicts"] = verdicts
        total = len(record.get("scenarios") or [])
        record["progress"] = {
            "done": sum(1 for v in verdicts if v.get("status") in ("pass", "fail", "skip")),
            "total": total,
        }
    return record


def active_rounds(project_root, spec: "str | None" = None) -> list:
    """全部活跃（queued/running）轮次记录；spec=None 时扫全项目。"""
    base = Path(project_root) / ".fenix" / IV_DIRNAME
    # 信号目录不是 SPEC（item 76928c71a244）：.fenix/iv/requests/ 的
    # stop.json/trigger.json 在顶层枚举里排除，不进入逐 spec 台账扫描
    specs = [str(spec)] if spec else [
        p.name for p in _safe_iterdir(base) if p.name != REQUESTS_DIRNAME
    ]
    out: list = []
    for s in specs:
        for r in read_rounds(project_root, s):
            if r.get("status") in (ROUND_QUEUED, ROUND_RUNNING):
                out.append(r)
    return out


def _safe_iterdir(base: Path) -> list:
    try:
        return [p for p in base.iterdir() if p.is_dir()]
    except OSError:
        return []


def reconcile_interrupted_rounds(project_root, destroy_fn=None) -> list:
    """daemon 启动/接管收敛：遗留 queued/running 轮置 stopped + 其容器销毁。

    崩溃重启后执行线程已消失，遗留「运行中」轮无人推进也无人销毁容器；
    本函数把它们置 stopped（reason=daemon 重启中断，非失败判词——立项声明
    SPEC 停留 integrating 经重发恢复，design D1），并只销毁被收敛轮自身
    登记的 endpoint。registry 级 ``iv-`` 孤儿端点不在本函数范围——
    sweep_orphan_endpoints 巡检未接线生产链路（仅测试引用），终态销毁
    确认失败等残留的孤儿容器需人工处置。``destroy_fn`` 测试注入口。
    返回被置 stopped 的轮次列表。
    """
    stopped: list = []
    for r in active_rounds(project_root):
        spec = str(r.get("spec") or "")
        round_no = int(r.get("round") or 0)
        if not spec or round_no <= 0:
            continue
        endpoint = str(r.get("endpoint") or "")
        if endpoint and destroy_fn is not None:
            try:
                destroy_fn(endpoint)
            except Exception:  # noqa: BLE001 — 销毁失败不阻断收敛
                pass
        update_round(project_root, spec, round_no, {
            "status": ROUND_STOPPED,
            "finished_at": _now_iso(),
            "reason": "daemon 重启中断",
            "operator": "system",
        })
        stopped.append(r)
    return stopped


# ── 探测与容器编排（仅经 playgroup CLI，design D3/D5）──────────────────


def _playgroup_home(home=None) -> Path:
    if home is not None:
        return Path(home)
    return Path.home() / PLAYGROUP_HOME_NAME


def _cli_run(args: list, repo_dir=None, timeout: float = PROBE_TIMEOUT_SECONDS) -> "dict | None":
    """跑 ``python3 -m playgroup <args> --json``，stdout JSON dict 或 None。

    一切失败（playgroup 仓不存在/子进程超时/非零退出/stdout 非 JSON）统一
    None——缺席语义，调用方不区分原因、不重试（design D7）。
    """
    cwd = str(repo_dir) if repo_dir is not None else DEFAULT_PLAYGROUP_REPO_DIR
    try:
        proc = subprocess.run(
            [sys.executable, "-m", "playgroup", *args, "--json"],
            cwd=cwd, capture_output=True, timeout=timeout, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    try:
        data = json.loads(proc.stdout.decode("utf-8", errors="replace"))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def read_registry(home=None) -> "dict | None":
    """探测双面之一：registry.json 存在且可解析 → dict，否则 None。"""
    p = _playgroup_home(home) / "registry.json"
    try:
        raw = p.read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def describe_workstation(repo_dir=None) -> "dict | None":
    """探测双面之二：``playgroup describe --shallow --json``（30s 窗口）；失败 → None。

    ``--shallow`` 只读 registry、不做活性探测：车道只消费 ``installed`` 与端点
    id（probe_workstation / list_endpoints），不消费逐端点 health——深探测对每个
    不可达端点各等一次 TCP 超时（round 28 实测每次触发白付 ~8s，create/destroy
    前后的端点映射还要再付）。
    """
    return _cli_run(["describe", "--shallow"], repo_dir=repo_dir,
                    timeout=PROBE_TIMEOUT_SECONDS)


def probe_workstation(home=None, repo_dir=None) -> dict:
    """双面探测承接（原面板语义，integration-verify 能力重声明）：两面同
    时命中才视为可用。返回::

        {"installed": bool, "endpoints": [{"id","kind","health","viewer"}...],
         "capabilities": dict|None}

    ``capabilities`` 为 ``describe --json`` 原样透传（形态能力门控判据：
    ``windows_ssh`` / ``linux_ssh`` / ``android`` / ``terminal``），缺失为
    ``None``——车道建轮与 trigger 受理共用同一次探测，不二次 describe。

    registry 缺失/不可解析、describe 失败/超时/``installed:false`` 一律
    「未安装」语义（不区分原因、不重试、不告警——design D7）。探测链任何
    意外异常（注入桩上抛等）折叠为未安装语义，不上抛。
    """
    try:
        registry = read_registry(home)
        if registry is None:
            return {"installed": False, "endpoints": [], "capabilities": None}
        describe = describe_workstation(repo_dir=repo_dir)
        if not describe or describe.get("installed") is not True:
            return {"installed": False, "endpoints": [], "capabilities": None}
        endpoints = []
        for ep in describe.get("endpoints") or []:
            if isinstance(ep, dict) and ep.get("id"):
                endpoints.append({
                    "id": str(ep.get("id")),
                    "kind": str(ep.get("kind") or ""),
                    "health": str(ep.get("health") or "unknown"),
                    "viewer": bool(ep.get("viewer")),
                })
        # capabilities：describe --json 原样透传（形态能力门控判据），
        # 缺失为 None（旧版 playgroup 等价于仅 windows 可用，design D2）
        capabilities = describe.get("capabilities")
        if not isinstance(capabilities, dict):
            capabilities = None
        return {"installed": True, "endpoints": endpoints,
                "capabilities": capabilities}
    except Exception:  # noqa: BLE001 — 探测面故障一律未安装语义
        return {"installed": False, "endpoints": [], "capabilities": None}


def list_endpoints(repo_dir=None) -> "list | None":
    """registry 登记的端点 id 列表（孤儿收敛判定源）；探测失败 → None。

    None（探测未命中：registry 缺失/describe 失败/超时）与 []（registry
    可读且确不含端点）必须可区分（item c4eb57b69c14）：探测失败折叠为
    空列表会让消费方把「端点不在空集」误当移除成功——destroy_container
    的移除确认依赖此区分，探测失败返回未知态而非销毁成功。
    """
    probe = probe_workstation(repo_dir=repo_dir)
    if not probe.get("installed"):
        return None
    return [ep["id"] for ep in probe.get("endpoints") or []]


# create→差集映射段串行锁（code-review item d646a6d38a2f）：CLI 不支持
# 项目模式下端点名即 compose 项目名（--name/--project 同名传入），端点
# 不会歧义；但 before/after 差集观测段仍可能把「并发轮刚建」的端点计入
# 差集——iv.max_parallel 允许两轮同时 create，两轮的差集窗口交叠时各自
# 把对方刚出现的端点计入差集并取到同一名（sorted[0]），端点错标且轮终态
# 销毁互删。整个观测段（before 快照→create→after 快照→映射）在同一把
# 进程内锁下串行：只锁快照不锁 create 会重开窗口（并发轮可在本轮 create
# 期间建端点）。锁覆盖慢速 create（至多 CONTAINER_CREATE_TIMEOUT_SECONDS）
# 属有意代价：并发轮的 create 排队串行，agent 会话执行段不受影响，多轮
# 仍并行。跨进程并发 create（多项目 daemon 同机共享同一 playgroup
# registry）不在本进程内锁覆盖内，属车道外既有共享面，不在本条目修复范围。
_CREATE_MAPPING_LOCK = threading.Lock()


def _alloc_free_port() -> int:
    """向内核申请一个当前空闲的 TCP 端口（bind 127.0.0.1:0 后立即释放）。

    分配与 compose 实际绑定之间存在 TOCTOU 窗口：端口被并发抢占时
    compose up 会绑定失败 → create 非零退出 → 轮次 infra 失败落账
    （fail-loud，不静默重试换端口）。
    """
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _compose_project_name(endpoint: str) -> str:
    """端点名 → compose 项目名（docker 项目名约束折叠兜底；端点名本就是
    ``iv-<spec>-<n>`` 安全形态，正常路径原样直通）。"""
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "-", str(endpoint or "").strip())
    cleaned = cleaned.strip("-_").lower() or "iv-round"
    return cleaned[:64]


def _cli_run_locked_safe(argv, *, cwd, timeout, caller) -> "subprocess.CompletedProcess":
    """playgroup CLI 调用的进程组安全 run 单点（item 2dcd2c494ecd）。

    ``subprocess.run(timeout=...)`` 超时只 kill 直接子进程后原地再
    ``communicate()`` 等管道 EOF——本 CLI 家族内部派生的孙进程（docker
    compose 等）继承 stdout/stderr 管道写端，直接子进程死后仍持写端，第二次
    communicate 无限阻塞（create 段 item 32b1185b2731 同款实证；调用方悬挂
    在 _CREATE_MAPPING_LOCK 内时锁永不释放，建轮车道整体瘫痪）。本助手与
    create 段同款收口：``pal.spawn_detached(new_session=True)`` 让 CLI 整棵
    进程树独立成组（POSIX 面守卫 tests/test_platform_guard.py 的 pal 单源
    收敛点）+ 自管超时循环（短窗轮询不丢已产出字节）+ 预算到点按进程组收割
    （kill_process_group 单点清场纪律：SIGTERM→宽限→SIGKILL 整组）+ 限时
    排空（组已死 EOF 应立返，CREATE_REAP_DRAIN_SECONDS 兜底防逃逸出组的怪异
    孙进程把收尾拖死；收割后仍读不到 EOF 按超时败返，句柄交 GC——与 create
    段容忍口径一致）。

    run() 其余语义逐项保持：capture_output 字节面、非零退出不抛、超时抛
    ``subprocess.TimeoutExpired``、spawn 失败抛 OSError——调用方既有 except
    分支零改动。
    """
    proc = pal.spawn_detached(
        argv, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    deadline = time.monotonic() + timeout
    stdout = stderr = b""
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            kill_process_group(proc, caller=caller)
            try:
                stdout, stderr = proc.communicate(
                    timeout=CREATE_REAP_DRAIN_SECONDS)
            except subprocess.TimeoutExpired:
                pass  # 组已收割仍读不到 EOF：限时放行，句柄随函数返回交 GC
            raise subprocess.TimeoutExpired(argv, timeout)
        try:
            stdout, stderr = proc.communicate(
                timeout=min(remaining, CREATE_TIMEOUT_POLL_SECONDS))
            break
        except subprocess.TimeoutExpired:
            continue  # 到点重试不丢已产出字节；预算未尽继续等
    return subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr)


def _destroy_project_quiet(project: str, repo_dir=None) -> bool:
    """create 失败后的项目收尸（``destroy --project``；失败静默——轮次本身
    已判 infra 失败，残留容器无自动兜底：孤儿巡检 sweep_orphan_endpoints
    未接线生产链路，需人工处置）。

    被三处 create 失败路径调用（spawn 失败/超时两处位于 _CREATE_MAPPING_LOCK
    临界区内），收尸自身必须进程组安全——destroy 经 compose down 同样会派生
    持管道写端的孙进程，裸 run 超时收尸阻塞即复现锁永不释放的瘫痪形态
    （item 2dcd2c494ecd），故走 _cli_run_locked_safe。
    """
    try:
        proc = _cli_run_locked_safe(
            [sys.executable, "-m", "playgroup", "destroy", project,
             "--project", project],
            cwd=str(repo_dir) if repo_dir is not None else DEFAULT_PLAYGROUP_REPO_DIR,
            timeout=CONTAINER_DESTROY_TIMEOUT_SECONDS,
            caller="integration_verify._destroy_project_quiet",
        )
        return proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def create_container(
    spec: str, round_no: int, repo_dir=None,
    timeout: float = CONTAINER_CREATE_TIMEOUT_SECONDS,
    base_image: "str | None" = None,
    flavor: "str | None" = None,
    flavor_supported: bool = False,
) -> "tuple[str | None, str]":
    """发起轮容器：``playgroup create --name <期望名> --project <项目>``。

    轮次工位走 CLI 项目模式（compose/iv-round.yml + 独立 compose 项目）：
    每轮独立容器/端口（内核分配空闲端口）/容器名，与常规工位（win11 等）
    完全隔离，多轮并行互不复用端口。CLI 不支持 ``--project`` 的旧版本会
    非零退出 → 轮次 infra 失败落账——有意不做「无隔离降级创建」：共享
    compose 项目下第二轮会重建常规工位容器，属事故而非降级。

    形态参数（add-iv-workstation-flavors D3，表驱动端口分配）：
    - ``windows``：SSH / viewer / RDP 三端口；旧版 playgroup（
      ``flavor_supported=False``）调用序列与变更前逐字节一致（不含
      ``--flavor``）；
    - ``windows-ssh`` / ``linux-ssh``：仅 ``--ssh-port``；
    - ``android``：``--adb-port`` + ``--viewer-port``；
    - 新版 CLI（capabilities 出现任一新增键，``flavor_supported=True``）
      显式传 ``--flavor <形态>``；非 windows 形态总是传 ``--flavor``
      （车道在调用前已按能力门控，未就绪形态不会到达这里）。

    Returns:
        (endpoint, error)：error 非空即失败（endpoint=None）。create 失败
        （非零退出/超时）后对 compose 项目收尸，不留无主容器。
    """
    want = expected_endpoint(spec, round_no)
    project = _compose_project_name(want)
    round_flavor = normalize_iv_flavor(flavor)
    if round_flavor == "windows":
        ssh_port, viewer_port, rdp_port = (_alloc_free_port() for _ in range(3))
        port_args = [
            "--ssh-port", str(ssh_port), "--viewer-port", str(viewer_port),
            "--rdp-port", str(rdp_port),
        ]
    elif round_flavor in ("windows-ssh", "linux-ssh"):
        port_args = ["--ssh-port", str(_alloc_free_port())]
    else:  # android：adb 端口 + viewer 端口
        port_args = ["--adb-port", str(_alloc_free_port()),
                     "--viewer-port", str(_alloc_free_port())]
    argv = [
        sys.executable, "-m", "playgroup", "create",
        "--name", want, "--project", project,
        *port_args,
        "--wait-timeout", str(IV_ROUND_SSH_WAIT_SECONDS),
    ]
    if flavor_supported or round_flavor != IV_DEFAULT_FLAVOR:
        argv += ["--flavor", round_flavor]
    if base_image:
        argv += ["--base-image", str(base_image)]
    with _CREATE_MAPPING_LOCK:
        # before 快照必须区分「探测失败」与「确无端点」（list_endpoints 的
        # None/[] 契约，item c4eb57b69c14）：探测失败折叠成空集时，after−before
        # 差集会把 registry 全部既有端点（常规工位、历史残留 iv-* 端点）当成
        # 新建端点、sorted[0] 错标给本轮，轮终态 _destroy_quiet 随后销毁的是
        # 他人端点（code-review item 06efc866c659）。失败重试一次，仍失败则
        # before 置 None 放弃差集映射——create 成功后以期望名落账走下方
        # 「描述面滞后」分支，不对未知快照做差集归属。
        before = list_endpoints(repo_dir=repo_dir)
        if before is None:
            before = list_endpoints(repo_dir=repo_dir)
        before_set = set(before) if before is not None else None
        cwd = str(repo_dir) if repo_dir is not None else DEFAULT_PLAYGROUP_REPO_DIR
        try:
            # pal.spawn_detached（new_session 独立进程组，POSIX 面守卫
            # tests/test_platform_guard.py 的 pal 单源收敛点）+ 自管超时循环
            # （item 32b1185b2731）：
            # subprocess.run 的超时处理在杀掉直接子进程后还要再 communicate()
            # 等管道关闭——CLI 内部派生的孙进程（docker compose 等）继承了
            # stdout/stderr 管道写端，直接子进程死后仍持写端，第二次
            # communicate 无限阻塞；本线程悬挂在 _CREATE_MAPPING_LOCK 内、锁
            # 永不释放，此后所有轮次的 create 排队卡死，建轮车道整体瘫痪。
            # start_new_session 让 CLI 整棵进程树独立成组，超时到点按进程组
            # 收割（proc_utils 单点清场纪律：SIGTERM→宽限→SIGKILL 整组），
            # 组内管道写端关闭后排空立返。run() 其余语义（capture_output、
            # 非零退出不抛）逐项保持。
            proc = pal.spawn_detached(
                argv, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
        except OSError as e:
            _destroy_project_quiet(project, repo_dir=repo_dir)
            return None, f"playgroup create 失败: {type(e).__name__}"
        deadline = time.monotonic() + timeout
        stdout = stderr = b""
        timed_out = False
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                kill_process_group(
                    proc, caller="integration_verify.create_container")
                try:
                    stdout, stderr = proc.communicate(
                        timeout=CREATE_REAP_DRAIN_SECONDS)
                except subprocess.TimeoutExpired:
                    pass  # 组已收割仍读不到 EOF：按超时败落账，句柄随函数返回交 GC
                timed_out = True
                break
            try:
                stdout, stderr = proc.communicate(
                    timeout=min(remaining, CREATE_TIMEOUT_POLL_SECONDS))
                break
            except subprocess.TimeoutExpired:
                continue  # 到点重试不丢已产出字节；预算未尽继续等
        if timed_out:
            _destroy_project_quiet(project, repo_dir=repo_dir)
            return None, "playgroup create 失败: TimeoutExpired"
        if proc.returncode != 0:
            tail = (stderr or stdout or b"").decode("utf-8", errors="replace").strip()[-300:]
            _destroy_project_quiet(project, repo_dir=repo_dir)
            return None, f"playgroup create 非零退出: {tail or '无输出'}"
        after = set(list_endpoints(repo_dir=repo_dir) or [])
        if want in after:
            return want, ""
        created = sorted(after - before_set) if before_set is not None else []
        if created:
            return created[0], ""  # 台账映射兜底：实际端点 ≠ 期望名
        # create 成功但端点未现（描述面滞后等，含 before 快照探测失败放弃
        # 差集映射）：不阻塞轮次——以期望名落账，后续 exec/drive 由 agent
        # 会话按 describe 实况处理
        return want, ""


def destroy_container(
    endpoint: str, repo_dir=None, timeout: float = CONTAINER_DESTROY_TIMEOUT_SECONDS,
) -> "tuple[bool, str]":
    """终态销毁：``playgroup destroy <endpoint>`` + registry 移除确认。

    轮次工位（``iv-`` 前缀）附 ``--project`` 走项目模式下线——共享 compose
    项目的无差别 ``down`` 会连带停掉常规工位容器，必须按项目隔离。
    移除确认区分「registry 确不含端点」与「探测失败」（item c4eb57b69c14）：
    后者返回 (False, 未知态)——destroy 刚操作完大容器时 describe 面瞬时
    抖动并不罕见，不把空端点列表当作移除成功的证据。
    """
    endpoint = str(endpoint or "")
    if not endpoint:
        return False, "endpoint 为空"
    cwd = str(repo_dir) if repo_dir is not None else DEFAULT_PLAYGROUP_REPO_DIR
    argv = [sys.executable, "-m", "playgroup", "destroy", endpoint]
    if endpoint.startswith(IV_ENDPOINT_PREFIX):
        argv += ["--project", _compose_project_name(endpoint)]
    try:
        # 进程组安全 run（item 2dcd2c494ecd）：不在 _CREATE_MAPPING_LOCK 内，
        # 但裸 run 超时阻塞同样悬挂执行线程（轮次永不落终态），同款收敛
        proc = _cli_run_locked_safe(
            argv, cwd=cwd, timeout=timeout,
            caller="integration_verify.destroy_container",
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"playgroup destroy 失败: {type(e).__name__}"
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or b"").decode("utf-8", errors="replace").strip()[-300:]
        return False, f"playgroup destroy 非零退出: {tail or '无输出'}"
    remaining = list_endpoints(repo_dir=repo_dir)
    if remaining is None:
        # 探测失败 ≠ registry 已不含端点：返回未知态（不判销毁成功），由
        # 调用方 _destroy_quiet 记 warning、孤儿巡检不计入已收敛
        return False, "销毁后移除确认探测失败（registry 状态未知，销毁结果未证实）"
    if endpoint in set(remaining):
        return False, "销毁后端点仍在 registry（移除确认失败）"
    return True, ""


def sweep_orphan_endpoints(project_root, repo_dir=None, destroy_fn=None) -> list:
    """孤儿端点巡检收敛（design D3）：registry ``iv-`` 前缀且无活跃轮对应
    → 销毁。playgroup 未安装时不做任何销毁（防空转误判）。

    现状注记：本函数未接线 daemon 周期/启动链路（仅测试引用），孤儿清理
    目前依赖人工调用。
    """
    probe = probe_workstation(repo_dir=repo_dir)
    if not probe.get("installed"):
        return []
    active_endpoints = {
        str(r.get("endpoint") or "")
        for r in active_rounds(project_root)
        if r.get("endpoint")
    }
    destroy = destroy_fn or (lambda ep: destroy_container(ep, repo_dir=repo_dir)[0])
    swept: list = []
    for ep in probe.get("endpoints") or []:
        eid = str(ep.get("id") or "")
        if not eid.startswith(IV_ENDPOINT_PREFIX) or eid in active_endpoints:
            continue
        try:
            if destroy(eid):
                swept.append(eid)
        except Exception:  # noqa: BLE001 — 单端点销毁失败不阻断巡检
            continue
    return swept


# ── 集成场景清单提取（design D4）───────────────────────────────────────

_SECTION_RE = re.compile(r"^#{1,6}\s*(.*集成场景.*)$", re.M)


def extract_integration_scenarios(project_root, spec: str) -> "tuple[list, str]":
    """集成场景清单提取：SPEC tasks/design 内「集成场景」声明优先；缺省
    回退交付物冒烟清单（tasks.md Deliverables yaml 路径）并注明来源
    （spec「agent 车道场景执行与留痕」）。

    Returns:
        (scenarios, source)：scenarios 为 [{"id": "1", "name": str}]；
        source ∈ {"spec声明", "交付物冒烟清单", "缺省冒烟"}。
    """
    spec_dir = Path(project_root) / "spec" / "changes" / str(spec)
    for doc in ("tasks.md", "design.md"):
        try:
            text = (spec_dir / doc).read_text(encoding="utf-8")
        except OSError:
            continue
        m = _SECTION_RE.search(text)
        if not m:
            continue
        # 取节头到下一个同级/更高级标题之间的列表项（终点标题按节头级别
        # 过滤：更深级子标题不截断——子标题后的条目同为节内声明，任意
        # 级别截断会静默丢弃其后的场景条目）
        level = len(m.group(0)) - len(m.group(0).lstrip("#"))
        rest = text[m.end():]
        next_head = re.search(r"^#{1,%d}\s+" % level, rest, re.M)
        body = rest[: next_head.start()] if next_head else rest
        items = []
        for line in body.splitlines():
            s = line.strip()
            if s.startswith("- ") or s.startswith("* "):
                name = s[2:].strip()
                if name:
                    items.append({"id": str(len(items) + 1), "name": name[:200]})
        if items:
            return items, "spec声明"
    # 缺省回退：tasks.md Deliverables yaml 声明的路径（冒烟清单）
    deliverables: list = []
    try:
        tasks_text = (spec_dir / "tasks.md").read_text(encoding="utf-8")
        m = re.search(r"##\s*Deliverables\s*\n+```yaml\n(.*?)```", tasks_text, re.S)
        if m:
            import yaml as _yaml

            data = _yaml.safe_load(m.group(1))
            for item in data if isinstance(data, list) else []:
                if isinstance(item, dict) and item.get("path"):
                    deliverables.append({"id": str(len(deliverables) + 1), "name": f"交付物冒烟: {item['path']}"})
    except Exception:  # noqa: BLE001 — 回退清单提取失败不阻断建轮
        deliverables = []
    if deliverables:
        return deliverables, "交付物冒烟清单"
    return [], "缺省冒烟"


# ── 轮次执行体（agent 会话，design D4）─────────────────────────────────

# agent 会话结果契约文件名（round-<n>.result.json，会话 cwd=项目根）
_RESULT_FILENAME = "round-{n}.result.json"


_BANNER_SCRIPT_NAME = "banner.ps1"


def _banner_text(spec: str, round_no: int) -> str:
    """横幅脚本文案（PowerShell 单引号字符串：内嵌单引号写成两个）。"""
    name = str(spec).replace("'", "''")
    return (
        "Write-Host '=================================================='\n"
        f"Write-Host ' fenix 集成验证 round {int(round_no)} 已开始'\n"
        f"Write-Host ' SPEC: {name}'\n"
        "Write-Host '--------------------------------------------------'\n"
        "Write-Host ' agent 正在加载规范、探测工位、安装运行时与投递交付物，'\n"
        "Write-Host ' 这些步骤不在桌面上显示（约 1-2 分钟）。'\n"
        "Write-Host ' 随后的工位侧步骤会在新窗口里执行，窗口保留到轮次结束。'\n"
        "Write-Host '=================================================='\n"
    )


def show_round_banner(endpoint: str, spec: str, round_no: int, repo_dir=None) -> bool:
    """在工位桌面留一个「集成验证 round N 已开始」的说明窗口（纯观测面）。

    观察者（dashboard 内嵌 VNC）进入桌面后，agent 加载规范、探测工位、投递的头
    一两分钟里桌面上没有任何窗口（round 37/38 实证）——正是「进入桌面后完全看不
    到任何操作」的那一段。经 ``playgroup run-visible --keep`` 留一个说明窗口，窗口
    保留到工位销毁（工位一次性）。零硬依赖：命令缺失（旧版 playgroup）或任何失败
    只返回 False，不影响轮次执行。

    Returns:
        是否确认窗口已拉起（CLI 退出码 0）。
    """
    import tempfile

    try:
        with tempfile.TemporaryDirectory(prefix="iv-banner-") as workdir:
            script = Path(workdir) / _BANNER_SCRIPT_NAME
            script.write_text(_banner_text(spec, round_no), encoding="utf-8")
            # 进程组安全 run（item 2dcd2c494ecd）：run-visible 亦属本 CLI
            # 家族，裸 run 超时阻塞会悬挂调用线程；纯观测面失败静默返回 False
            proc = _cli_run_locked_safe(
                [sys.executable, "-m", "playgroup", "run-visible", str(endpoint),
                 "--script", str(script), "--keep", "--linger", "0", "--timeout", "60"],
                cwd=str(repo_dir) if repo_dir is not None else DEFAULT_PLAYGROUP_REPO_DIR,
                timeout=BANNER_TIMEOUT_SECONDS,
                caller="integration_verify.show_round_banner",
            )
            return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _workstation_guidance(endpoint: str, flavor: str) -> "tuple[str, str]":
    """按轮次形态返回 (intro 头句, 「## 工位」指引段)。

    ``windows`` 段与变更前逐字节一致（既有 prompt 契约测试钉死）；其余
    形态只注入当前形态所需段落（提示词层效率治理），并写明不可用命令与
    替代路径，避免 agent 盲试（spec「agent 车道场景执行与留痕」）。
    """
    if flavor == IV_DEFAULT_FLAVOR:
        intro = "本轮在一个独占的 Windows 工位容器上"
        section = f"""## 工位
- 端点：{endpoint}（裸 Windows：无 Python/git）。只对 health:healthy 的端点执行操作；工位不可用时如实记录，不伪造结果。
- 操作规范：动手前先加载 fenix-playgroup skill（CLI 用法与已知坑）。CLI 在 /root/fenixd-playgroup 下执行：
  - 运行命令：`python3 -m playgroup exec {endpoint} -- <命令>`（文本通道；`--timeout N` 必须放在端点名之前，长任务显式调大 `--timeout N`）
  - 桌面结构化通道：`python3 -m playgroup drive {endpoint} -- <操作>`
  - 投递文件：`python3 -m playgroup push {endpoint} --local <宿主文件> --remote C:/<路径>`（带 sha256 校验）。仓库内容先在宿主 `git archive` 成 tar 再 push；工位侧的解压写进脚本经 run-visible 执行。
  - Python 运行时：`python3 -m playgroup kit install {endpoint} --visible`（幂等；首次约 10 秒，已装则约 1 秒；安装过程显示在桌面可见窗口里），之后用 `C:/playgroup/py/python.exe`（已含 pytest、pytest-timeout、PyYAML）。
  - 桌面可见执行：`python3 -m playgroup run-visible {endpoint} --script <宿主 .ps1> --keep`——在工位桌面弹出窗口运行脚本，并同步返回输出与退出码。观察者在 VNC 上只看得到这些窗口（探测、push 等后台操作不显示）：工位侧的每个实质步骤（仓库包解压、冒烟脚本、测试运行）都写成脚本经它执行；`--keep` 让窗口留到轮次结束（工位用后即毁，留着没有代价）。纯探测与只读检查用 exec。
  - 上述命令不存在时（playgroup 版本较旧）：脚本改经 exec 同步执行；投递与运行时退回最小替代路径（宿主临时 HTTP 服务 + 工位 Invoke-WebRequest 拉取；宿主侧下载 Python embeddable 与 wheels 后投递离线安装），并在判词 note 中留痕所用替代路径。
- 纪律：drive 默认 --text-only（无障碍树），仅场景明确要求视觉帧时加 --allow-visual（截图落 .history/）；探测/只读操作优先；单次调用默认 120s。
- 新命令可用时 MUST NOT：
  - 自建 HTTP 服务投递文件、经 exec 内联传文件内容、从公网下载运行时（push 与 kit 已覆盖）。
- 任何情况下 MUST NOT：
  - 用 `Start-Process` 拉窗口——SSH 里起的进程在 Session 0，VNC 桌面上不可见，且 SSH 会话结束即被杀；可见窗口只用 run-visible（旧版 playgroup 上不可得，不要尝试）；
  - `-Wait`、后台轮询或无上限等待——单步必须在 `--timeout` 内同步返回；确实更长的步骤显式调大 `--timeout N`，调大后仍超时才判失败并记录原因。"""
        return intro, section
    if flavor == "windows-ssh":
        intro = "本轮在一个独占的 Windows SSH 工位容器上"
        section = f"""## 工位
- 端点：{endpoint}（Windows SSH 纯命令工位：无桌面、无 VNC 画面、无 Python/git）。只对 health:healthy 的端点执行操作；工位不可用时如实记录，不伪造结果。
- 操作规范：动手前先加载 fenix-playgroup skill（CLI 用法与已知坑）。CLI 在 /root/fenixd-playgroup 下执行：
  - 运行命令：`python3 -m playgroup exec {endpoint} -- <命令>`（PowerShell 文本通道；`--timeout N` 必须放在端点名之前，长任务显式调大 `--timeout N`）
  - 投递文件：`python3 -m playgroup push {endpoint} --local <宿主文件> --remote C:/<路径>`（带 sha256 校验）
  - 不可用命令：本形态无桌面，`drive` / `run-visible` / `--allow-visual` 均不可用，桌面类场景（无障碍树、可视窗口、截图）MUST NOT 盲试——按实际不可执行如实判 fail 或 skip 并记录原因。
  - 没有桌面可见通道时，脚本经 exec 同步执行；运行时缺失时以 push 投递可执行产物并在判词 note 中留痕替代路径。
- 任何情况下 MUST NOT：
  - 尝试 `drive` / `run-visible` / `Start-Process`（本形态无桌面会话）；
  - `-Wait`、后台轮询或无上限等待——单步必须在 `--timeout` 内同步返回；确实更长的步骤显式调大 `--timeout N`，调大后仍超时才判失败并记录原因。"""
        return intro, section
    if flavor == "linux-ssh":
        intro = "本轮在一个独占的 Linux SSH 工位容器上"
        section = f"""## 工位
- 端点：{endpoint}（Linux SSH 纯命令工位：工作目录 /workspace，镜像自带 python3；无桌面）。只对 health:healthy 的端点执行操作；工位不可用时如实记录，不伪造结果。
- 操作规范：动手前先加载 fenix-playgroup skill（CLI 用法与已知坑）。CLI 在 /root/fenixd-playgroup 下执行：
  - 运行命令：`python3 -m playgroup exec {endpoint} -- <命令>`（bash 文本通道；`--timeout N` 必须放在端点名之前，长任务显式调大 `--timeout N`）
  - 投递文件：`python3 -m playgroup push {endpoint} --local <宿主文件> --remote /workspace/<路径>`（带 sha256 校验）
  - Python 运行时：镜像自带 python3，`python3 -m playgroup kit install {endpoint} --visible` 走快速路径（幂等）。
  - 不可用命令：本形态无桌面，`drive` / `run-visible` / `--allow-visual` 均不可用，桌面类场景 MUST NOT 盲试——按实际不可执行如实判 fail 或 skip 并记录原因。
- 任何情况下 MUST NOT：
  - 尝试 `drive` / `run-visible` / `Start-Process`（本形态无桌面会话）；
  - `-Wait`、后台轮询或无上限等待——单步必须在 `--timeout` 内同步返回；确实更长的步骤显式调大 `--timeout N`，调大后仍超时才判失败并记录原因。"""
        return intro, section
    # android
    intro = "本轮在一个独占的 Android 工位容器上"
    section = f"""## 工位
- 端点：{endpoint}（Android/redroid 工位：无桌面 VNC 驱动通道）。只对 health:healthy 的端点执行操作；工位不可用时如实记录，不伪造结果。
- 操作规范：动手前先加载 fenix-playgroup skill（CLI 用法与已知坑）。CLI 在 /root/fenixd-playgroup 下执行：
  - 运行命令：`python3 -m playgroup exec {endpoint} -- <命令>`（经 adb shell；`--timeout N` 必须放在端点名之前，长任务显式调大 `--timeout N`）
  - Android 子命令：`python3 -m playgroup adb {endpoint} -- <子命令>`——安装 APK（`install`）、输入（`input tap/swipe/text`）、UI 树（`uiautomator dump`）等经此透传。
  - 投递文件：`python3 -m playgroup push {endpoint} --local <宿主文件> --remote /data/local/tmp/<路径>`（带 sha256 校验）
  - 不可用命令：本形态无桌面、无 `drive` / `run-visible` / `kit`；桌面结构化操作改用 `adb` 子命令（`input` / `uiautomator`）完成，MUST NOT 盲试 drive/run-visible。
- 任何情况下 MUST NOT：
  - 尝试 `drive` / `run-visible` / `kit install`（本形态不支持）；
  - `-Wait`、后台轮询或无上限等待——单步必须在 `--timeout` 内同步返回；确实更长的步骤显式调大 `--timeout N`，调大后仍超时才判失败并记录原因。"""
    return intro, section


def build_round_prompt(record: dict, project_root, endpoint: str) -> str:
    """构造轮次 agent 会话提示词：工位指引 + 场景清单 + 判词回写契约。

    工位指引对齐 skills/fenix-playgroup 的 CLI 消费面（exec/drive 纪律：
    默认 --text-only、--allow-visual 显式放行、dump-dir 留痕、单次 120s
    缺省超时）；场景逐项产出 pass/fail 判词并追加实时判词流，收尾写
    result.json。

    2026-12-11 修订（round 28/34 实证：冒烟轮 agent 阶段 25–40 分钟，真正的
    验证内容不足 1 分钟）——投递、运行时、可见执行各走一条产品化命令，
    并把三类已实证的陷阱写成禁止条款：

    - 文件投递与 Python 运行时走 push / kit：此前 agent 每轮自建宿主 HTTP
      服务、从公网下载 embed 与 wheels，并在引号与依赖缺失上反复试错。
    - 桌面可见执行只走 run-visible：旧配方的 `exec … Start-Process` 经
      Windows OpenSSH（服务，Session 0）起的进程不在交互桌面（Session 1）
      上，VNC 观察者看不到，且 SSH 会话结束即被杀（探针工位实测）；agent
      为绕开它发明的 `-NoExit` + `-Wait` 每步等满超时、后台轮询死等已被
      杀死的进程（round 34 仅死等就 21 分钟）。
    - 车道对 playgroup 新命令保持零硬依赖：命令不存在时提示词要求退回
      exec 同步执行并如实留痕，旧版 playgroup 上轮次仍可完成。
    """
    spec = record.get("spec")
    n = record.get("round")
    flavor = normalize_iv_flavor(record.get("flavor"))
    scenarios = record.get("scenarios") or []
    lines = [f"- {s.get('name')}" for s in scenarios]
    progress_path = _progress_path(project_root, spec, n)
    result_path = iv_dir(project_root, spec) / _RESULT_FILENAME.format(n=n)
    intro, workstation = _workstation_guidance(endpoint, flavor)
    return f"""你是集成验证执行 agent。{intro}逐项执行集成场景并留痕。

{workstation}

## 集成场景清单（按序逐项执行；单场景失败重试至多 {SCENARIO_RETRY_LIMIT} 次，仍失败即判 fail 并记录失败原因）
{chr(10).join(lines) if lines else "- （本轮无声明场景：对 SPEC 交付物做冒烟验证）"}

## 判词回写契约（MUST 遵守）
1. 每完成一个场景（无论 pass/fail），立即向 {progress_path} 追加一行 JSON：
   {{"scenario": <序号>, "name": "<场景名>", "status": "pass|fail|skip", "note": "<判词摘要/失败原因>", "ts": "<UTC ISO8601>"}}
   `ts` 取实际时钟（`date -u +%Y-%m-%dT%H:%M:%SZ`），不要估算。
2. 全部场景完成后，向 {result_path} 写入 JSON：
   {{"status": "passed|failed", "summary": "<轮次总结>", "scenarios": [{{"scenario": <序号>, "status": "pass|fail|skip", "note": "..."}}]}}
   存在任一 fail 判词 → status 必须为 failed。
3. 不修改工位容器之外的任何系统状态；操作留痕由 playgroup JSONL 自动记录。
"""


def _parse_round_result(project_root, spec: str, round_no: int) -> "dict | None":
    """读会话 result.json（缺失/损坏/非法 status → None）。"""
    p = iv_dir(project_root, spec) / _RESULT_FILENAME.format(n=round_no)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or data.get("status") not in ("passed", "failed"):
        return None
    return data


def _verdict_status(item) -> "str | None":
    """判词行归一化 status（大小写/passed/failed 变体入合法集，item
    882ccf57203d，双词表口径同 fast_track_result.SCENARIO_STATUSES 前例）；
    非法/缺失 → None（该行不参与采纳）。"""
    if not isinstance(item, dict):
        return None
    return VERDICT_STATUS_ALIASES.get(str(item.get("status") or "").strip().lower())


def adopt_verdicts(project_root, spec: str, round_no: int) -> "tuple[str, list]":
    """采纳判词：实时流（权威）+ result.json 融合为轮次 verdicts 与结论。

    判词行 status 经变体归一后落账（台账只存 pass/fail/skip 规范值）。

    Returns:
        (status, verdicts)：status ∈ passed/failed；流与 result.json 同时
        存在时以流为准（逐场景实时判词），result.json 仅补 summary。
        归一后仍无有效判词一律判 failed（fail-closed，item 882ccf57203d）：
        全无效判词行（变体以外乱写）不得经 has_fail=False 判成假阳性
        passed 放行 gate 轮。
    """
    live = read_progress_lines(project_root, spec, round_no)
    result = _parse_round_result(project_root, spec, round_no)
    # 同场景多条判词行（失败重试）按场景序号去重取末条（code-review item
    # 2fb3f1171875，去重键与 record_verdict_receipts 的同场景多行预期同用
    # _receipt_key 口径）：提示词契约允许单场景失败重试 SCENARIO_RETRY_LIMIT
    # 次、仍失败才判 fail——先 fail 重试后 pass 的中间判词不得经 has_fail
    # 判成轮次失败。dict 保持场景首次出现顺序、末条覆盖先条；无序号行不去
    # 重、保持流出现顺序尾随（采纳兜底不受去重影响）。
    latest: dict = {}
    unkeyed: list = []
    for v in live:
        norm = _verdict_status(v)
        if norm is not None:
            out = dict(v)
            out["status"] = norm
            key = _receipt_key(v)
            if key is None:
                unkeyed.append(out)
            else:
                latest[key] = out
    verdicts = list(latest.values()) + unkeyed
    if not verdicts and result:
        for v in (result.get("scenarios") or []):
            norm = _verdict_status(v)
            if norm is not None:
                out = dict(v)
                out["status"] = norm
                verdicts.append(out)
    if not verdicts:
        return ROUND_FAILED, verdicts
    has_fail = any(v.get("status") == "fail" for v in verdicts)
    status = ROUND_FAILED if has_fail else ROUND_PASSED
    return status, verdicts


# ── 轮次会话的 run 记录（运行记录控件复用面）────────────────────────────
#
# 轮次 agent 会话的事件流以标准 run 记录落盘（run_id = iv-<spec>-<round>），时间轴
# 轮次节点把 run_id 下发给前端，「查看运行记录」控件零改动复用。单源在
# core.iv_agent_stream；此处再导出供时间轴数据层与测试按车道模块取用。


def round_run_id(spec: str, round_no: int) -> str:
    """轮次会话的 run_id：``iv-<spec>-<round>``。"""
    from core.iv_agent_stream import round_run_id as _impl

    return _impl(spec, round_no)


def round_run_path(project_root, spec: str, round_no: int):
    """轮次会话事件流文件路径（不在 .fenix/runs 顶层，见 iv_agent_stream 模块说明）。"""
    from core.iv_agent_stream import round_run_path as _impl

    return _impl(project_root, spec, round_no)


# ── 判词接收时刻（verdict_received_at）─────────────────────────────────

# 看门狗轮询间隔：接收时刻是观测字段，5s 粒度足够还原逐场景耗时
RECEIPT_POLL_SECONDS = 5.0


def _receipt_key(item: dict) -> "str | None":
    """判词行 → 接收时刻键（场景序号的十进制字符串）；序号缺失/非整数 → None。

    与台账判词 ``scenario`` 字段同型（int）；只接受可无损转整数的形态
    （"2"、2.0），bool 不算序号；2.5 这类截断后会产生错误键的一律拒绝——
    否则一条畸形判词行会抢占场景 2 的首次见到时刻（只增不改，之后无法纠正）。
    """
    raw = item.get("scenario")
    if isinstance(raw, bool):
        return None
    if isinstance(raw, float) and not raw.is_integer():
        return None
    if isinstance(raw, str) and not raw.strip().isdigit():
        return None
    try:
        return str(int(raw))
    except (TypeError, ValueError, OverflowError):
        return None


def record_verdict_receipts(
    project_root, spec: str, round_no: int, now: "str | None" = None,
) -> dict:
    """把实时判词流里尚无接收时刻的场景记入台账（首次见到即记，只增不改）。

    同一场景多条判词行（重试）以首次为准；非法判词行（归一后无合法状态）
    与无序号行不计。终态轮不再写（已落账的轮次补写会与终态快照分叉）。
    返回台账当前的 ``verdict_received_at``。
    """
    pending: list = []
    for v in read_progress_lines(project_root, spec, round_no):
        if _verdict_status(v) is None:
            continue
        key = _receipt_key(v)
        if key is not None and key not in pending:
            pending.append(key)
    with _FINISH_LOCK:
        record = read_round(project_root, spec, round_no)
        if record is None:
            return {}
        got = dict(record.get("verdict_received_at") or {})
        if record.get("status") in ROUND_TERMINAL_STATUSES or not pending:
            return got
        stamp = now or _now_iso()
        for key in pending:
            got.setdefault(key, stamp)
        record["verdict_received_at"] = got
        save_round(project_root, spec, record)
        return got


class VerdictReceiptWatcher(threading.Thread):
    """会话期间轮询实时判词流并打接收时刻戳（守护线程，轮终态即退）。

    agent 会话是阻塞调用（run_one_shot），逐场景判词的到达时刻只有在会话
    返回前持续观察实时流才能拿到。纯观测字段：任何异常只让看门狗退出，
    不影响轮次执行。读侧口径：戳记精度约为 ``POLL_SECONDS``；看门狗中途
    退出后到达的判词由收尾补扫以会话结束时刻打戳（偏晚，只作上界），故
    退出须经 ``on_error`` 上报一次，不留静默降级。
    """

    POLL_SECONDS = RECEIPT_POLL_SECONDS

    def __init__(self, project_root, spec: str, round_no: int, on_error=None):
        super().__init__(name=f"iv-receipt-{spec}-{round_no}", daemon=True)
        self._project_root = project_root
        self._spec = str(spec)
        self._round_no = int(round_no)
        # 命名避开 Thread._stop（threading 内部方法，join 路径会调用）
        self._stop_evt = threading.Event()
        self._on_error = on_error

    def stop(self) -> None:
        self._stop_evt.set()

    def run(self) -> None:
        while not self._stop_evt.wait(self.POLL_SECONDS):
            try:
                record = read_round(self._project_root, self._spec, self._round_no)
                if record is None or record.get("status") in ROUND_TERMINAL_STATUSES:
                    return
                record_verdict_receipts(self._project_root, self._spec, self._round_no)
            except Exception as e:  # noqa: BLE001 — 观测字段故障不外溢到车道
                if self._on_error is not None:
                    try:
                        self._on_error(
                            f"判词接收时刻看门狗退出 '{self._spec}' #{self._round_no}："
                            f"{type(e).__name__}: {e}（其后判词由收尾补扫以会话结束时刻打戳）")
                    except Exception:  # noqa: BLE001 — 上报通道故障同样不外溢
                        pass
                return


# ── 车道管理器（daemon 侧单例）─────────────────────────────────────────

# 终态回调（design D1 状态机流转经回调注入，车道不 import pm_engine）：
# fn(project_root, spec, record) 在轮终态落账后由执行线程调用
_TERMINAL_HOOK = None
_HOOK_LOCK = threading.Lock()

# daemon 侧单例（Fenix Harness 装配时 set_lane；pm_engine/信号消费经 get_lane 取用）
_LANE = None
_LANE_LOCK = threading.Lock()


def set_terminal_hook(fn) -> None:
    """注册轮终态回调（幂等覆盖；None 注销）。线程安全。"""
    global _TERMINAL_HOOK
    with _HOOK_LOCK:
        _TERMINAL_HOOK = fn


def get_terminal_hook():
    with _HOOK_LOCK:
        return _TERMINAL_HOOK


def set_lane(lane) -> None:
    """登记 daemon 侧车道单例（幂等覆盖；None 注销）。"""
    global _LANE
    with _LANE_LOCK:
        _LANE = lane


def get_lane():
    with _LANE_LOCK:
        return _LANE


# ── 文件信号（dashboard → daemon 触发通道，沿 cancel_run_request 惯例）──
# dashboard 进程与 daemon 可能不同进程：触发/终止经原子写信号文件，daemon
# 主循环 1s 粒度拾取消费（信号先读后删；损坏即删防卡死）。

REQUESTS_DIRNAME = "requests"
TRIGGER_REQUEST_FILENAME = "trigger.json"
STOP_REQUEST_FILENAME = "stop.json"


def _requests_dir(project_root) -> Path:
    return Path(project_root) / ".fenix" / IV_DIRNAME / REQUESTS_DIRNAME


def _place_request_signal(path: Path, payload: dict) -> bool:
    """单槽信号原子「检查+占位+换入」；已有未消费信号（占位失败）→ False。

    TOCTOU 修复（code-review item 81d1a7f3a73c，对齐 signals.py
    request_admin_invoke 先例 item 546945dbaffb）：先 exists() 再
    atomic_write_text 的两步之间无原子占位——并发双写方都通过检查后各自
    os.replace 覆盖同一路径，后写者覆盖先写者，先返回 True 的请求被静默
    丢弃。改为 O_CREAT|O_EXCL 占位创建做原子「检查+占位」，占位失败即
    False；内容随后经 atomic_write_text（mkstemp+os.replace）换入。空占位
    窗口对消费侧无害：_consume_signal 先 rename 后解析，空占位走损坏清理
    分支照样 unlink，换入的完整内容下一扫描周期（1s 粒度）拾取，请求不丢。
    占位成功后的换入失败按 inode 复核尽力清理自家占位后原样上抛（防零
    字节占位顶住单槽一个扫描周期），对齐 signals.py 占位清理契约。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return False
    placeholder_ino = None
    try:
        # 经 fd 留存自家占位 inode（对齐 signals.py）：若走 close 后的
        # path.stat()，占位已被消费侧 rename 走、他人 O_EXCL 重建时会记下
        # 他人 inode，清理比对照样误删。
        placeholder_ino = os.fstat(fd).st_ino
        os.close(fd)
        atomic_write_text(path, json.dumps(payload, ensure_ascii=False))
        return True
    except Exception:
        # fstat/close/换入失败：按 inode 复核尽力 unlink 自家占位（避免
        # 误删他人请求/占位），最后原样上抛。
        if placeholder_ino is not None:
            try:
                if path.stat().st_ino == placeholder_ino:
                    path.unlink()
            except OSError:
                pass
        raise


def write_trigger_request(
    project_root, spec: str, source: str = "dashboard",
    flavor: "str | None" = None,
) -> bool:
    """写入集成验证触发信号（done SPEC 追加轮）；已有未消费信号 → False。

    ``flavor``：本轮显式工位形态；受理路径总会传入归一后的形态（缺省取
    配置/ windows）。缺省 None 时不写该字段（旧调用方行为不变）。
    """
    payload = {
        "spec": str(spec),
        "source": str(source),
        "requested_at": _now_iso(),
    }
    if flavor is not None:
        payload["flavor"] = normalize_iv_flavor(flavor)
    return _place_request_signal(
        _requests_dir(project_root) / TRIGGER_REQUEST_FILENAME,
        payload,
    )


def write_stop_request(project_root, spec: str, round_no: int, operator: str = "user") -> bool:
    """写入轮次终止信号；已有未消费信号 → False。"""
    return _place_request_signal(
        _requests_dir(project_root) / STOP_REQUEST_FILENAME,
        {
            "spec": str(spec),
            "round": int(round_no),
            "operator": str(operator),
            "requested_at": _now_iso(),
        },
    )


def _consume_signal(path: Path) -> "dict | None":
    """原子消费信号文件：rename 占位后解析；损坏/缺失返回 None（已消费）。"""
    try:
        consumed = path.rename(path.with_name(f".{path.name}.consuming"))
    except OSError:
        return None
    try:
        data = json.loads(consumed.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError, RecursionError):
        return None
    finally:
        try:
            consumed.unlink()
        except OSError:
            pass


class IntegrationVerifyLane:
    """集成验证车道：并发排队（iv.max_parallel）、轮执行线程、终止语义。

    全部 playgroup 依赖经 probe_fn / cli 注入缝收敛（测试以 fake 注入，
    无 playgroup 环境全绿）；probe_fn 缺省用本模块双面探测。
    """

    def __init__(
        self, project_root, config: "dict | None" = None, logger=None,
        probe_fn=None, create_fn=None, destroy_fn=None, spawn_fn=None,
        repo_dir=None,
    ):
        self.project_root = Path(project_root)
        self.config = config or {}
        self.logger = logger
        self._probe_fn = probe_fn or probe_workstation
        self.base_image = None  # __init__ 尾部经配置解析（_str_config 就绪后）
        # 本轮形态与「capabilities 是否含任一新增键」在建轮时确定，经此
        # 簿记传给 create 闭包（避免 create 段二次 describe；add-iv-workstation-
        # flavors D3）。排队轮在 create 前一直保留。
        self._round_create_ctx: dict = {}
        if create_fn is not None:
            self._create_fn = create_fn
        else:
            def _default_create(spec, round_no):
                ctx = self._round_create_ctx.get((str(spec), int(round_no))) or {}
                return create_container(
                    spec, round_no, repo_dir=self._repo_dir,
                    base_image=self.base_image,
                    flavor=ctx.get("flavor"),
                    flavor_supported=bool(ctx.get("flavor_supported")))

            self._create_fn = _default_create
        if destroy_fn is not None:
            self._destroy_fn = destroy_fn
        else:
            self._destroy_fn = (
                lambda endpoint: destroy_container(
                    endpoint, repo_dir=self._repo_dir))
        self._spawn_fn = spawn_fn  # 测试注入口（缺省 run_one_shot）
        self._repo_dir = repo_dir
        self.max_parallel = self._int_config("iv.max_parallel", DEFAULT_MAX_PARALLEL)
        self.round_timeout = self._float_config("iv.round_timeout", DEFAULT_ROUND_TIMEOUT_SECONDS)
        self.base_image = str(self._raw_config(
            "iv.base_image", DEFAULT_IV_BASE_IMAGE) or DEFAULT_IV_BASE_IMAGE)
        self._lock = threading.RLock()  # 可重入：active_count 在持锁段内复用
        # 簿记键一律 (spec, round_no)：跨 SPEC 轮次号各自从小到大（round 26/27
        # 实证同号轮互覆 → active_count 少计、finally 误摘他人条目）
        self._pending: list = []  # [(spec, round_no)]，FIFO 排队
        self._threads: dict = {}  # (spec, round_no) -> Thread
        self._procs: dict = {}  # (spec, round_no) -> Popen（on_spawn 登记，终止收割锚）
        self._stop_requested: set = set()
        self._prune_inflight = threading.Lock()  # prune 在飞去重：非阻塞获锁失败即在飞

    # ── 配置读取（点号键经 ConfigLoader 导航；扁平键直读兼容——配置形态
    # 双通道：真实 config.yaml 是嵌套 dict，测试/程序化注入可为扁平字面键；
    # 非法值回退缺省）──────────────────────────────────────────────────

    def _raw_config(self, key: str, default):
        if isinstance(self.config, dict) and key in self.config:
            return self.config[key]
        return ConfigLoader.get(self.config, key, default)

    def _int_config(self, key: str, default: int) -> int:
        try:
            raw = self._raw_config(key, default)
            # bool 短路（code-review bcb10d00629a）：bool 是 int 子类，
            # int(True)=1 会通过 >0 守卫以 1 生效；加载层对 iv.* 无专项校验，
            # 此处兜住直改 config.yaml 写布尔值的旁路（与 event_bus
            # ._normalize_poll_interval 口径对齐）。
            if isinstance(raw, bool):
                return default
            val = int(raw)
            return val if val > 0 else default
        except (TypeError, ValueError, OverflowError):
            # OverflowError：YAML ``.inf`` 解析为 float inf，int(inf) 抛
            # OverflowError 而非 ValueError（与 event_bus._normalize_poll_interval
            # 等归一口径对齐）。
            return default

    def _float_config(self, key: str, default: float) -> float:
        try:
            raw = self._raw_config(key, default)
            # bool 短路（code-review bcb10d00629a）：float(True)=1.0 会通过
            # isfinite/正数守卫以 1 秒生效（每轮会话即刻超时），同 _int_config。
            if isinstance(raw, bool):
                return default
            val = float(raw)
            # isfinite 拒非有限值：inf>0 恒真，不拒则 iv.round_timeout: .inf
            # 会把 SpawnRequest/run_one_shot 的墙钟超时静默解除（回缺省）。
            return val if math.isfinite(val) and val > 0 else default
        except (TypeError, ValueError, OverflowError):
            # OverflowError：巨型整数（如 400 位数字，YAML 合法 int）超出
            # float 表示范围，float() 抛 OverflowError 而非 ValueError
            # （与 _int_config 及 hook_engine._log_timeout_capped 口径对齐）。
            return default

    def _log(self, level: str, msg: str) -> None:
        if self.logger is not None:
            logger = self.logger
            if not callable(logger) and not hasattr(logger, level):
                return  # 注入形状不符（缺该级别方法）→ 静默，不让日志毁车道
            if callable(logger):
                logger("integration-verify", f"[{level}] {msg}")
            else:
                getattr(logger, level)("integration-verify", msg)

    # ── 发起与排队 ───────────────────────────────────────────────────

    def active_count(self) -> int:
        with self._lock:
            live = 0
            for n, t in self._threads.items():
                if t.is_alive():
                    live += 1
            return live

    def start_round(self, spec: str, trigger: str,
                    requested_at: "str | None" = None,
                    flavor: "str | None" = None) -> dict:
        """发起一轮（台账创建 + 排队/执行）。缺工位 → 轮次 infra 失败落账。

        ``flavor``：触发信号携带的显式形态（手动触发轮）；自动追加轮传
        None，只取配置 ``iv.flavor``（缺省 windows，design D1）。

        Returns:
            {"ok": bool, "round": int|None, "queued": bool, "reason": str}
        """
        probe = self._safe_probe()
        # 孤儿自动销毁（2026-12-06 用户指令）：触发轮即后台清扫一次——
        # 长驻 daemon 两次重启之间也会积累中断链残留（未注册容器/孤儿卷），
        # 只靠 startup_reconcile 覆盖不到。best-effort 不阻断本流程。
        self._prune_orphans_async()
        scenarios, source = extract_integration_scenarios(self.project_root, spec)
        gate = self._spec_is_integrating(spec)
        # 形态解析（信号显式 > 配置 > windows）与新版 CLI 判据（capabilities
        # 是否含任一新增键）在本次探测结果上一次性确定，传给 create 闭包。
        capabilities = probe.get("capabilities")
        round_flavor = resolve_round_flavor(
            flavor, self._raw_config("iv.flavor", IV_DEFAULT_FLAVOR))
        flavor_supported = has_new_capability_keys(capabilities)
        # 每 SPEC 轮互斥（design D4 轮次串行）：同 SPEC 已有 queued/running 轮时
        # 拒绝新触发（round 26/27 实证：节点上屏延迟期用户连点两次 → 双轮并行
        # 双容器）。跨 SPEC 并行不受影响（全局并发仍由 max_parallel 约束）。
        # 先于下方降级分支执行：在途时一律拒绝，降级建轮不得绕过互斥。
        busy = active_rounds(self.project_root, spec)
        if busy:
            b = busy[0]
            bno = int(b.get("round") or 0)
            self._log("info",
                      f"集成验证轮拒绝 '{spec}'（轮 #{bno} {b.get('status')} 在途，"
                      "每 SPEC 轮互斥）")
            return {"ok": False, "round": None, "queued": False,
                    "reason": (f"已有进行中的轮次（#{bno} {b.get('status')}）"
                               "——等待其终态或先终止")}
        if not probe.get("installed"):
            # 缺席降级（design D7）：轮次 infra 失败落账，不创建容器、不崩
            record = create_round(self.project_root, spec, trigger, gate, scenarios, source,
                                  requested_at=requested_at, flavor=round_flavor)
            record = update_round(self.project_root, spec, record["round"], {
                "status": ROUND_FAILED,
                "finished_at": _now_iso(),
                "failure_kind": "infra",
                "reason": "工位未安装",
            }) or record
            self._log("warning", f"集成验证轮 infra 失败 '{spec}' #{record['round']}: 工位未安装")
            self._fire_terminal(record)
            return {"ok": False, "round": record["round"], "queued": False,
                    "reason": "工位未安装"}
        # 形态就绪门控（add-iv-workstation-flavors D2）：capabilities 未把该
        # 形态键上报为真（自动轮配置了未就绪形态）→ infra 失败落账（原因=
        # 工位形态未就绪），不建容器、不重试。手动触发轮的未就绪在路由层已
        # 以 200 + flavor_unavailable 拦截；信号消费端仍复核（探测可能随时间
        # 变化），同一语义兜底。
        if not flavor_available(round_flavor, capabilities):
            record = create_round(self.project_root, spec, trigger, gate, scenarios, source,
                                  requested_at=requested_at, flavor=round_flavor)
            record = update_round(self.project_root, spec, record["round"], {
                "status": ROUND_FAILED,
                "finished_at": _now_iso(),
                "failure_kind": "infra",
                "reason": "工位形态未就绪",
            }) or record
            self._log(
                "warning",
                f"集成验证轮 infra 失败 '{spec}' #{record['round']}: "
                f"工位形态未就绪（{round_flavor}）",
            )
            self._fire_terminal(record)
            return {"ok": False, "round": record["round"], "queued": False,
                    "reason": f"工位形态未就绪（{round_flavor}）"}
        # busy 复核与落账同持 _lock：check-then-create 原子化，并发发起链不再各自通过产生同 SPEC 双轮
        with self._lock:
            if active_rounds(self.project_root, spec):
                self._log("info",
                          f"集成验证轮拒绝 '{spec}'（并发复核在途轮，每 SPEC 轮互斥）")
                return {"ok": False, "round": None, "queued": False,
                        "reason": "已有进行中的轮次——等待其终态或先终止"}
            record = create_round(self.project_root, spec, trigger, gate, scenarios, source,
                                  requested_at=requested_at, flavor=round_flavor)
        round_no = record["round"]
        self._round_create_ctx[(str(spec), int(round_no))] = {
            "flavor": round_flavor,
            "flavor_supported": flavor_supported,
        }
        with self._lock:
            if self.active_count() >= self.max_parallel:
                self._pending.append((spec, round_no))
                queued = True
            else:
                queued = False
        if not queued:
            self._launch(spec, round_no)
        else:
            self._log("info", f"集成验证轮排队 '{spec}' #{round_no}（并发已达上限 {self.max_parallel}）")
        return {"ok": True, "round": round_no, "queued": queued, "reason": ""}

    def _safe_probe(self) -> dict:
        try:
            return self._probe_fn() or {
                "installed": False, "endpoints": [], "capabilities": None}
        except Exception:  # noqa: BLE001 — 探测面故障一律未安装语义
            return {"installed": False, "endpoints": [], "capabilities": None}

    def _spec_is_integrating(self, spec: str) -> bool:
        from core.state_machine import SpecStatus

        try:
            sm = self._state_machine()
            entry = sm.read_one(spec) if sm else None
            return bool(entry and entry.get("status") == SpecStatus.INTEGRATING)
        except Exception:  # noqa: BLE001 — 状态读取失败按非 gate 轮处理
            return False

    def _state_machine(self):
        sm = getattr(self, "_sm", None)
        return sm

    def set_state_machine(self, sm) -> None:
        self._sm = sm

    # ── 执行线程 ─────────────────────────────────────────────────────

    def _launch(self, spec: str, round_no: int) -> None:
        # phase=creating（用户指令 m02998）：时间轴节点在此阶段即显示创建进度
        # 而非空转（金盘 overlay 形态下 create → SSH 就绪约 20s；早期「镜像内置盘
        # 播种进匿名卷」形态曾达 5-15 分钟）
        _mark_phase(self.project_root, spec, round_no, "creating",
                    {"status": ROUND_RUNNING})
        t = threading.Thread(
            target=self._execute, args=(spec, round_no),
            name=f"iv-{spec}-{round_no}", daemon=True,
        )
        with self._lock:
            self._threads[(spec, round_no)] = t
        t.start()

    def _execute(self, spec: str, round_no: int) -> None:
        try:
            self._do_execute(spec, round_no)
        except Exception as e:  # noqa: BLE001 — 执行体任何异常折叠为轮次失败
            self._log("error", f"集成验证轮执行异常 '{spec}' #{round_no}: {type(e).__name__}: {e}")
            # 异常路径与其余收尾路径同纪律：落终态前按台账 endpoint 就地销毁已建容器（空 = 尚未建容器）
            endpoint = str((read_round(self.project_root, spec, round_no) or {}).get("endpoint") or "")
            if endpoint:
                self._destroy_quiet(endpoint)
            record = finish_round(self.project_root, spec, round_no, ROUND_FAILED,
                                  failure_kind="agent", reason=f"执行异常: {type(e).__name__}")
            if record:
                self._fire_terminal(record)
        finally:
            # 线程簿记清理（终态轮的执行线程已消亡，摘除条目让 active_count
            # 即时准确；排队排水在摘除后进行，槽位判定不受滞留条目影响）
            with self._lock:
                self._threads.pop((spec, round_no), None)
                self._procs.pop((spec, round_no), None)
                # 形态创建上下文（create 已消费或本轮失败）：同点收口防无界增长
                self._round_create_ctx.pop((str(spec), int(round_no)), None)
                # 终止旗标与簿记同点收口（item 122afb6360f9）：会话恰在看门狗
                # 落账前正常收尾时走成功采纳路径（destroy→adopt→finish_round），
                # 该路径不经 _do_stop、无旗标清理，旗标会永久滞留
                # _stop_requested（每次「终止恰逢完成」竞态泄漏一条，集合无界
                # 缓慢增长）。轮已终态旗标即死，discard 幂等，此处兜底覆盖
                # _do_execute 全部返回路径。
                self._stop_requested.discard((spec, round_no))
            self._drain_pending()

    def _do_execute(self, spec: str, round_no: int) -> None:
        record = read_round(self.project_root, spec, round_no)
        if record is None:
            return
        if (spec, round_no) in self._stop_requested:
            self._do_stop(spec, round_no, operator="user")
            return
        # 1. 容器编排（design D3）：create + 端点映射
        endpoint, err = self._create_fn(spec, round_no)
        if err or not endpoint:
            record = finish_round(self.project_root, spec, round_no, ROUND_FAILED,
                                  failure_kind="infra", reason=err or "容器创建失败")
            if record:
                self._fire_terminal(record)
            return
        # 终止竞态守卫（create 段，item b117841705eb）：create 可达数十分钟
        # （冷机镜像层解包），看门狗可在此期间完成 stopped 落账——彼时台账
        # endpoint 尚未回填，_do_stop 读到空端点无从销毁尚未存在的容器。
        # create 返回后先复核台账终态：已终态则就地销毁刚建容器并退出，
        # 不回填 endpoint/phase（防把已终态轮覆写为 agent 阶段）、不 spawn
        # 会话（防会话对已终止轮空跑数小时）。
        current = read_round(self.project_root, spec, round_no)
        if current is None or current.get("status") in ROUND_TERMINAL_STATUSES:
            self._destroy_quiet(endpoint)
            with self._lock:
                self._threads.pop((spec, round_no), None)
                self._stop_requested.discard((spec, round_no))
            return
        mapped = endpoint != record.get("expected_endpoint")
        _mark_phase(self.project_root, spec, round_no, "agent", {
            "endpoint": endpoint, "endpoint_mapped": mapped,
        })
        # 观察者进入桌面即见「轮次在跑」：工位桌面留说明窗口。纯观测面——旧版
        # playgroup 无 run-visible 或任何失败都不影响轮次，只留一条 debug
        if not show_round_banner(endpoint, spec, round_no, repo_dir=self._repo_dir):
            self._log("debug", f"轮次开始横幅未显示 '{spec}' #{round_no}"
                                "（playgroup run-visible 不可用或已失败）")
        # 2. agent 会话执行（one_shot 两段式超时清场；超时轮置 stopped）
        prompt = build_round_prompt({**record, "endpoint": endpoint}, self.project_root, endpoint)
        # 判词接收时刻看门狗：会话期间持续给实时判词流打戳；会话返回后补扫
        # 一次，覆盖「返回前一刻才写入」（轮询间隔内来不及看到）的判词。
        # 构造与启动同样在保护圈内：观测面故障（如 can't start new thread）
        # 不得让轮次误判为 agent 会话失败（那会跳过会话并泄漏容器）
        receipt_watch = None
        try:
            receipt_watch = VerdictReceiptWatcher(
                self.project_root, spec, round_no,
                on_error=lambda msg: self._log("warning", msg))
            receipt_watch.start()
        except Exception as e:  # noqa: BLE001 — 观测面故障不外溢到轮次
            self._log("warning",
                      f"判词接收时刻看门狗启动失败 '{spec}' #{round_no}："
                      f"{type(e).__name__}: {e}")
            receipt_watch = None
        try:
            outcome = self._spawn_agent(prompt, spec, round_no)
        finally:
            if receipt_watch is not None:
                receipt_watch.stop()
                receipt_watch.join(timeout=RECEIPT_POLL_SECONDS + 5)
            try:
                record_verdict_receipts(self.project_root, spec, round_no)
            except Exception:  # noqa: BLE001 — 观测字段故障不外溢到车道
                pass
        # 终止竞态守卫：会话返回前轮已被看门狗置终态（用户终止）时，stopped
        # 判词不得被采纳路径的 passed/failed 覆写。容器销毁不能依赖终止路径
        # ——_do_stop 读台账时 endpoint 可能尚未回填（create 段竞态），空端点
        # 无从销毁（item b117841705eb）：该返回路径就地兜底销毁，防孤儿容器
        # 残留（_destroy_quiet 幂等且异常全吞，终止路径已销毁时至多重复一次）
        current = read_round(self.project_root, spec, round_no)
        if current is None or current.get("status") in ROUND_TERMINAL_STATUSES:
            self._destroy_quiet(endpoint)
            with self._lock:
                self._threads.pop((spec, round_no), None)
                self._stop_requested.discard((spec, round_no))
            return
        if outcome == "timeout":
            self._do_stop(spec, round_no, operator="timeout", destroy_endpoint=endpoint)
            return
        if outcome == "error":
            with self._lock:
                stop_pending = (spec, round_no) in self._stop_requested
            if stop_pending:
                # 终止已请求而看门狗尚未落账：会话是被终止收割的（SIGTERM →
                # exit 143、零判词），终态由 _do_stop 落 stopped，不得记成
                # 「agent 会话调用失败」（round 31/32 实证：被杀会话先于 3s
                # 看门狗返回，抢先落 failed）。与看门狗并发调用 _do_stop 无害：
                # 收割与销毁幂等，finish_round 终态互斥先落者胜出。
                self._do_stop(spec, round_no, operator="user", destroy_endpoint=endpoint)
                return
            self._destroy_quiet(endpoint)
            rec = finish_round(self.project_root, spec, round_no, ROUND_FAILED,
                               failure_kind="agent", reason="agent 会话调用失败")
            if rec:
                self._fire_terminal(rec)
            return
        # 3. 采纳判词并落终态
        self._destroy_quiet(endpoint)
        status, verdicts = adopt_verdicts(self.project_root, spec, round_no)
        result = _parse_round_result(self.project_root, spec, round_no)
        summary = str((result or {}).get("summary") or "")
        reason = ""
        failure_kind = None
        if status == ROUND_FAILED:
            failed = [v for v in verdicts if v.get("status") == "fail"]
            if failed and failed[0].get("note"):
                reason = failed[0]["note"]
                failure_kind = "scenario"
            elif not verdicts:
                # fail-closed 无有效判词（item 882ccf57203d）：产物在但归一后
                # 无任何合法判词行——agent 产出归因，非场景失败
                reason = "无有效判词（判词流与结果均不含合法场景状态）"
                failure_kind = "agent"
            else:
                reason = "存在失败场景"
                failure_kind = "scenario"
        update_round(self.project_root, spec, round_no, {"verdicts": verdicts, "summary": summary})
        rec = finish_round(self.project_root, spec, round_no, status,
                           failure_kind=failure_kind, reason=reason)
        if rec:
            self._fire_terminal(rec)

    def _spawn_agent(self, prompt: str, spec: str, round_no: int) -> str:
        """spawn agent 会话；返回 "ok" | "timeout" | "error"。

        缺省走 harness one_shot（claude adapter、stdin prompt、两段式超时
        清场）；spawn_fn 注入形态（测试）返回 OneShotResult 兼容对象。
        """
        if self._spawn_fn is not None:
            return self._spawn_fn(prompt, self.round_timeout)
        # import 一律置于 try 之外：符号在 except 子句中引用，若在 try 内
        # 导入失败，except 求值时名字未绑定，会把真实 ImportError 掩埋成
        # UnboundLocalError（round 4 实证）。OneShotCommunicateError 定义于
        # one_shot 模块（包 __init__ 未再导出）
        from core.agent_runner.harness import ENV_MODE_CLEAN, ClaudeAdapter
        from core.agent_runner.harness.one_shot import (
            OneShotCommunicateError,
            run_one_shot,
        )
        from core.agent_runner.harness.protocol import SpawnRequest
        from core.iv_agent_stream import (
            RunRecordWriter,
            round_run_id,
            round_run_path,
            tee_popen_factory,
        )
        adapter = ClaudeAdapter()

        # agent 过程（2026-12-14 用户指令「显示思考过程……用『查看运行记录』控件」）：
        # 会话改走 harness 事件流（stream-json），CLI 原样输出的 canon 事件逐行落到
        # 轮次目录下的标准 run 记录（run_id = iv-<spec>-<round>），dashboard 的
        # 「查看运行记录」控件与其 SSE 增量订阅零改动复用。不增加 agent 的任何
        # 工具调用；采集故障不外溢到轮次。
        record = RunRecordWriter(round_run_path(self.project_root, spec, round_no),
                                 prompt=prompt)

        try:
            outcome = run_one_shot(
                adapter,
                SpawnRequest(
                    prompt=prompt,
                    cwd=str(self.project_root),
                    output_format="stream-json",
                    permission_mode="bypassPermissions",
                    env_mode=ENV_MODE_CLEAN,
                    project_root=str(self.project_root),
                    timeout=self.round_timeout,
                ),
                timeout=self.round_timeout,
                # 适配器交给替身：事件落盘前经 normalize_event 过滤（与普通 run 同一
                # 口径，滤掉 system/thinking_tokens 遥测——否则遥测会把运行记录控件
                # 的尾窗占满，见 iv_agent_stream.RunRecordWriter.ingest_line）
                popen=tee_popen_factory(record, adapter),
                # 进程句柄登记（on_spawn 锚，architecture autodraft 先例同
                # 款）：用户终止/超时路径经 _do_stop 对会话进程组收割
                on_spawn=lambda proc: self._register_proc(spec, round_no, proc),
            )
        except OneShotCommunicateError as e:
            record.finish("error", error=f"agent 会话通信失败: {e.original}")
            self._log("error", f"集成验证轮 agent 通信失败 '{spec}' #{round_no}: {e.original}")
            return "error"
        except Exception as e:  # noqa: BLE001 — CLI 不存在等 spawn 失败
            record.finish("error", error=f"agent 会话调用失败: {type(e).__name__}: {e}")
            self._log("error", f"集成验证轮 agent 调用失败 '{spec}' #{round_no}: {type(e).__name__}: {e}")
            return "error"
        if outcome.timed_out:
            record.finish("interrupted", reason="agent 会话超时，已终止")
            return "timeout"
        if outcome.returncode != 0:
            self._log("warning", (
                f"集成验证轮 agent 非零退出 '{spec}' #{round_no} "
                f"(exit={outcome.returncode}) stderr 摘要: "
                f"{(outcome.stderr or '').strip()[-300:]}"
            ))
        # 产物守卫（非零/零退出统一口径）：会话既未追加实时判词也未写
        # result.json → 未执行任何场景（非零退出=部分完成即失败；零退出=
        # 提示词被误解/提前自认完成），按会话失败处理。有产物则交采纳路径
        # 按产物判定；判词行全为非法状态时由 adopt_verdicts 归一后仍无有效
        # 判词一律 fail-closed 判失败（item 882ccf57203d），不在此重复校验
        live = read_progress_lines(self.project_root, spec, round_no)
        if not live and _parse_round_result(self.project_root, spec, round_no) is None:
            if outcome.returncode != 0:
                record.finish(
                    "error",
                    error=(f"agent 会话以退出码 {outcome.returncode} 结束，"
                           "且未留下任何场景判词，按会话失败处理"))
            else:
                record.finish("error", error="会话未留下任何场景判词，按会话失败处理")
            self._log("warning", (
                f"集成验证轮 agent 零判词零结果 '{spec}' #{round_no} "
                f"(exit={outcome.returncode})：无任何场景执行留痕，按会话失败处理"
            ))
            return "error"
        if outcome.returncode != 0:
            # 非零退出但产物已留（item 4adc647429d1）：run 流不在此提前封
            # error 终态——否则采纳路径可判 passed 而运行记录末行已是
            # error，轮次台账与「查看运行记录」两个观测面结论相反；且后续
            # finish 会因 _closed 静默 no-op（写序依赖）。与零退出有产物
            # 路径同口径：不封笔，仅留一条非终态说明行明示差异，终态交
            # 采纳路径按产物判定后由轮次台账统一收口
            record.ingest_line(
                f"agent 会话以退出码 {outcome.returncode} 结束，"
                "但已留下场景产物，交采纳路径按产物判定")
        return "ok"

    def _destroy_quiet(self, endpoint: str) -> None:
        try:
            ok, err = self._destroy_fn(endpoint)
            if not ok:
                self._log("warning", f"容器销毁确认失败 '{endpoint}': {err}")
        except Exception as e:  # noqa: BLE001 — 销毁失败不阻断终态落账
            self._log("warning", f"容器销毁异常 '{endpoint}': {type(e).__name__}: {e}")

    # ── 终止语义（spec「用户终止活跃轮」）────────────────────────────

    def _register_proc(self, spec: str, round_no: int, proc) -> None:
        """登记会话进程句柄（run_one_shot on_spawn 锚）：终止路径收割依据。

        停止请求与 spawn 存在竞态（容器 create 可达数分钟，旗标早于会话
        就绪；看门狗 3s 收割时句柄尚未登记会空手而归）——登记后自查旗标，
        已请求停止则就地收割会话并直接走终止落账（执行线程返回后被既有
        终态守卫拦截，不会以 error 判词覆写 stopped）。
        """
        with self._lock:
            self._procs[(spec, round_no)] = proc
            stop_requested = (spec, round_no) in self._stop_requested
        if stop_requested:
            self._reap_agent_proc(spec, round_no, proc)
            self._do_stop(spec, round_no, operator="user")

    def _reap_agent_proc(self, spec: str, round_no: int, proc) -> None:
        """会话进程组两段式收割：SIGTERM→宽限→SIGKILL 补刀（清场纪律收口
        于 core.proc_utils 单点，regression 车道同款）。会话已自行退出或
        句柄已被并发路径收割时幂等静默。"""
        with self._lock:
            if self._procs.pop((spec, round_no), None) is not proc:
                return  # 并发收割已摘除：不重复击杀
        if proc.poll() is not None:
            return
        kill_process_group(
            proc, sigkill_only_if_group_alive=True,
            caller="integration_verify._reap_agent_proc",
        )
        try:
            # 收尸窗口（SIGKILL 补刀后留收尾；regression 同款）
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass

    def stop_round(self, spec: str, round_no: int, operator: str = "user") -> dict:
        """终止活跃轮：置 stopped + 收割会话进程组 + 销毁容器。非活跃轮幂等拒绝。

        Returns:
            {"ok": bool, "reason": str}
        """
        record = read_round(self.project_root, spec, round_no)
        if record is None:
            return {"ok": False, "reason": f"轮次不存在: {spec} #{round_no}"}
        if record.get("status") in ROUND_TERMINAL_STATUSES:
            return {"ok": False, "reason": "轮次已终态"}
        # 排队轮：直接出队并置 stopped（会话未启动，无容器可销毁）
        with self._lock:
            if (spec, round_no) in self._pending:
                self._pending.remove((spec, round_no))
                pending = True
            else:
                pending = False
                self._stop_requested.add((spec, round_no))
        if pending:
            rec = finish_round(self.project_root, spec, round_no, ROUND_STOPPED,
                               reason="用户终止（排队中）", operator=operator)
            if rec:
                self._fire_terminal(rec)
            return {"ok": True, "reason": ""}
        # 执行中轮：置停止旗标并起看门狗——3s 内轮未自行收敛则收割会话
        # 进程组（on_spawn 登记句柄，两段式清场）+ 销毁容器 + 置 stopped；
        # 旗标早于会话就绪的竞态由 _register_proc 就地收割兜底
        threading.Thread(target=self._stop_watchdog, args=(spec, round_no),
                         name=f"iv-stop-{spec}-{round_no}", daemon=True).start()
        return {"ok": True, "reason": ""}

    def _stop_watchdog(self, spec: str, round_no: int) -> None:
        """终止看门狗：轮未在 3s 内自行收敛则直接走 stopped 落账。"""
        for _ in range(6):
            record = read_round(self.project_root, spec, round_no)
            if record is None or record.get("status") in ROUND_TERMINAL_STATUSES:
                # 轮已自行终态：旗标随终态失效，就地清理（item 122afb6360f9）。
                # 覆盖 stop_round 落旗标晚于执行线程 finally discard 的窄竞态
                # （stop_round 读到非终态台账 → 执行线程落终态并清理 → 旗标
                # 才落集合），单靠 finally 收口关不掉这条时序。
                with self._lock:
                    self._stop_requested.discard((spec, round_no))
                return
            time.sleep(0.5)
        self._do_stop(spec, round_no, operator="user")

    def _do_stop(self, spec: str, round_no: int, operator: str,
                 destroy_endpoint: "str | None" = None) -> None:
        record = read_round(self.project_root, spec, round_no)
        if record is None or record.get("status") in ROUND_TERMINAL_STATUSES:
            return
        # 会话进程组收割（先杀会话再销容器）：句柄未登记（未 spawn/
        # spawn_fn 注入形态/已自行退出）时幂等跳过
        proc = self._procs.get((spec, round_no))
        if proc is not None:
            self._reap_agent_proc(spec, round_no, proc)
        endpoint = destroy_endpoint or str(record.get("endpoint") or "")
        if endpoint:
            self._destroy_quiet(endpoint)
        with self._lock:
            self._threads.pop((spec, round_no), None)
            self._stop_requested.discard((spec, round_no))
        rec = finish_round(self.project_root, spec, round_no, ROUND_STOPPED,
                           reason="用户终止" if operator == "user" else "超时终止",
                           operator=operator)
        if rec:
            self._fire_terminal(rec)

    # ── 排队排水（daemon 主循环 tick 或执行线程 finally 调用）─────────

    def _drain_pending(self) -> None:
        with self._lock:
            if not self._pending or self.active_count() >= self.max_parallel:
                return
            entry = self._pending.pop(0)
        p_spec, p_round = entry
        # 落排水前复核台账仍在活跃态（被终止/损坏则跳过）
        rec = read_round(self.project_root, p_spec, p_round)
        if rec is not None and rec.get("status") in (ROUND_QUEUED, ROUND_RUNNING):
            self._launch(p_spec, p_round)
            return
        # 记录已不在活跃态（被终止/损坏）：跳过继续排水
        self._drain_pending()

    def tick(self) -> None:
        """周期 tick：排队排水（daemon 主循环低频挂载）。"""
        self._drain_pending()

    # ── 信号消费（daemon 主循环 1s 粒度挂载）──────────────────────────

    def consume_pending_requests(self) -> None:
        """拾取并消费 trigger/stop 信号文件（每轮至多各一件，幂等）。

        - trigger：SPEC 须在 STATE.md 且处于 done/pushed（done 追加语义）；
          其余状态丢弃留痕（声明 SPEC 的自动轮不经此通道）。
        - stop：轮须存在且未终态；stop_round 自带幂等拒绝。
        损坏信号已按已消费删除（_consume_signal），不阻断后续信号。
        """
        req_dir = _requests_dir(self.project_root)
        trigger_path = req_dir / TRIGGER_REQUEST_FILENAME
        if trigger_path.exists():
            payload = _consume_signal(trigger_path)
            if payload is None:
                self._log("warning", "集成验证触发信号损坏，已丢弃")
            else:
                self._handle_trigger_signal(payload)
        stop_path = req_dir / STOP_REQUEST_FILENAME
        if stop_path.exists():
            payload = _consume_signal(stop_path)
            if payload is None:
                self._log("warning", "集成验证终止信号损坏，已丢弃")
            else:
                self._handle_stop_signal(payload)

    def _handle_trigger_signal(self, payload: dict) -> None:
        spec = str(payload.get("spec") or "")
        if not spec:
            self._log("warning", "集成验证触发信号缺 spec，已丢弃")
            return
        sm = self._state_machine()
        entry = sm.read_one(spec) if sm else None
        status = entry.get("status") if isinstance(entry, dict) else None
        # 受理域：done/pushed（追加轮，非 gate）+ integrating（用户重发，gate 轮
        # ——立项声明 SPEC 停留 integrating 时弹窗重新发起新一轮，design D1）。
        # 其余状态丢弃留痕（声明 SPEC 的自动轮经 verified divert，不经此通道）。
        if status in ("done", "pushed"):
            trigger = TRIGGER_DONE_APPEND
        elif status == "integrating":
            trigger = TRIGGER_USER_RESEND
        else:
            self._log(
                "warning",
                f"集成验证触发信号拒绝 '{spec}'（状态 {status or '不可判'} 非 "
                "done/pushed/integrating），已丢弃",
            )
            return
        self._log("info", f"集成验证触发信号受理 '{spec}'（{trigger}）")
        try:
            self.start_round(
                spec, trigger, requested_at=payload.get("requested_at"),
                flavor=payload.get("flavor"))
        except Exception as e:  # noqa: BLE001 — 发起失败不阻断信号循环
            self._log("error", f"集成验证触发轮发起异常 '{spec}': {type(e).__name__}: {e}")

    def _handle_stop_signal(self, payload: dict) -> None:
        spec = str(payload.get("spec") or "")
        try:
            round_no = int(payload.get("round") or 0)
        except (TypeError, ValueError):
            round_no = 0
        if not spec or round_no <= 0:
            self._log("warning", "集成验证终止信号缺 spec/round，已丢弃")
            return
        operator = str(payload.get("operator") or "user")
        self._log("info", f"集成验证终止信号受理 '{spec}' #{round_no}（{operator}）")
        try:
            self.stop_round(spec, round_no, operator=operator)
        except Exception as e:  # noqa: BLE001 — 终止失败不阻断信号循环
            self._log("error", f"集成验证轮终止异常 '{spec}' #{round_no}: {type(e).__name__}: {e}")

    def startup_reconcile(self) -> None:
        """启动收敛：遗留活跃轮置 stopped + 其登记 endpoint 销毁（幂等，可重入）。"""
        reconcile_interrupted_rounds(
            self.project_root,
            destroy_fn=lambda ep: self._destroy_fn(ep)[0],
        )
        self._prune_orphans_async()

    # ── 终态回调 ─────────────────────────────────────────────────────

    def _prune_orphans_async(self) -> None:
        """后台触发 playgroup prune：清扫 iv-* 残留容器/匿名卷/registry 残条。

        孤儿来源：被杀 create 链遗留的未注册容器、daemon 重启中断轮的半途
        资源（reconcile 只销毁台账登记 endpoint，覆盖不到 create 中途）、
        compose down 失败半途的 32GB 级播种卷（down -v 修复前的存量实测
        39 卷 ≈570G）、轮次 overlay 存储目录（CLI 被杀于「overlay 已建、
        容器未建」窗口等残留，prune 按龄兜底清除）。best-effort：CLI 失败
        仅告警不阻断车道；--max-age
        3600s 护栏防误杀新建轮的秒龄容器。

        在飞去重：已有 prune 线程未收尾时直接返回（触发路径连点不叠线程，
        每个在飞线程至多 600s 子进程超时）。
        """
        if not self._prune_inflight.acquire(blocking=False):
            return  # 在飞：上一轮 prune 尚未收尾
        repo = self._repo_dir or DEFAULT_PLAYGROUP_REPO_DIR

        def _run() -> None:
            try:
                try:
                    # 进程组安全 run（item 2dcd2c494ecd）：后台线程悬挂会让
                    # _prune_inflight 永不放行、后续 prune 与收尾静默失效
                    proc = _cli_run_locked_safe(
                        [sys.executable, "-m", "playgroup", "prune",
                         "--max-age", "3600"],
                        cwd=str(repo), timeout=600.0,
                        caller="integration_verify._prune_orphans_async",
                    )
                except (OSError, subprocess.TimeoutExpired) as e:
                    self._log("warning",
                              f"playgroup prune 失败（忽略）: {type(e).__name__}: {e}")
                    return
                tail = (proc.stdout or b"").decode(
                    "utf-8", errors="replace").strip()[-200:]
                level = "info" if proc.returncode == 0 else "warning"
                self._log(level, f"playgroup prune rc={proc.returncode}: {tail}")
            finally:
                self._prune_inflight.release()  # 收尾放行下一次 prune

        try:
            threading.Thread(target=_run, daemon=True, name="iv-prune").start()
        except BaseException:
            self._prune_inflight.release()  # 线程未起成也放行下一次 prune
            raise

    def _fire_terminal(self, record: dict) -> None:
        hook = get_terminal_hook()
        if hook is None:
            return
        try:
            hook(self.project_root, str(record.get("spec") or ""), record)
        except Exception as e:  # noqa: BLE001 — 回调异常不阻断车道
            self._log("error", f"集成验证轮终态回调异常 '{record.get('spec')}': {type(e).__name__}: {e}")
