"""core/pm_engine/escalation_chain.py — 升级信号处置链派发器
（add-escalation-chain-admin-arbiter）。

把「升级边默认直达人工」反转为「默认走自动化处置链」：升级边信号
（freeze_for_human 全族与 _send_human_escalation_alert 全部调用点）默认入链，
链序固定 **Admin（受限环境运维）→ Arbiter（全局拍板）→ 人工**；链内任一级
处置成功即闭环（信号收口 + spec 显式解冻），人工队列零痕迹；仅链终点
（Arbiter 失败/配额耗尽/黑名单/降级态）产生人工告警。

用户定调（2026-11-05，fenix-desktop token-usage-monitor-panel 首例实战后）：
**告警、阻塞到人类之前，一定要先经过 Arbiter 的处理**——Admin 不介入
（冻结预检/空壳击杀让位）时该件改道 Arbiter 冻结鉴定接单，不得 deferred
静默等人工。冻结态恰是 Admin（受限运维）不可动作、Arbiter（显式解冻
许可+全局视野）可鉴定处置的状态。保留的人工直达例外仅四类（均为人工
拉杆或防自环，非「arbiter 不管」）：arbiter.enabled=false 关闭态、dead-man
永久单次、chain.blacklist kill switch、admin_monitor 孤儿看护第三通道。

设计真相源：spec/changes/add-escalation-chain-admin-arbiter/design.md
（决策 1 链派发器独立成模块——事件驱动直派，不走 admin_monitor 5 分钟
巡检；决策 2 配额状态独立 state 文件；决策 5 上升件=链终点专属落盘路径）。

模块职责：
- 链入口判定（防自环）：只收框架/runner 侧产生的信号；链成员的处置输出
  永远是链内转单边（Admin 超范围→Arbiter、处置失败→下一级），MUST NOT
  作为新信号重新入链（生产注入点只有 family._send_human_escalation_alert
  咽喉与 freeze_for_human 咽喉，链内转单走进程内直调，不经咽喉）。
- 双咽喉改道：state_machine.freeze_for_human 咽喉经 ``arbiter.install_freeze_hook``
  注册的回调链头优先派发（链不可用回落既有 Arbiter 直派）；family 咽喉在
  告警落盘**之前**调 :meth:`EscalationChain.submit_entry`——链接单时零
  admin_alerts 落盘、零 pending、零推送。
- 黑名单 kill switch：``chain.blacklist`` 配置内的信号绕过全链直达人工
  队列（写入即按降级态降噪分级标记 handled 的既有语义保留）。初始空集。
- 链级失能 fail-open：``arbiter.enabled=false`` 或链装配缺席（runner/
  state_machine 未注入等配置性缺失）时整体退回现状行为（升级边直达人工
  队列 + narrative 补叙），一次性 WARN 留痕（每进程一次，不逐件刷屏）；
  配置修复后自动恢复入链（无需人工干预）。
- 双车道配额：Admin 尝试配额与 Arbiter 复现配额（2 次/签名缺省），状态
  持久化在 ``.fenix/escalation_chain_state.json``（决策 2——计数是状态不是
  台账事实）；复位窗 7 天无复现清零、spec 状态迁移清零；dead-man/停机类
  签名维持永久单次（例外不复位）。
- 签名单源：spec 归属非空复用 ``arbiter_failure_signature``；spec=null 信号
  签名含主体键（从信号 payload 提取：蒸馏欠账归档名/triage 场景集指纹等），
  提取不到退化类型级并在台账标注粒度。
- 兜底看护（design 决策 1）：链在办件登记进状态文件 ``in_flight`` 区，
  admin_monitor 周期巡检经 :meth:`EscalationChain.reap_stale_inflight` 消费
  （pending 超时升级语义不变——链派发的 admin run 沿用 run_administrator
  的 pending disposition 落盘，daemon 重启后的孤儿接管与既有路径同一套）。
"""

from __future__ import annotations

import json
import queue
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.fs_utils import atomic_write_text
from core.state_machine import FREEZE_ERROR_PREFIX, FROZEN_FIELD, SpecStatus
from core.timelib import parse_ts

# 日志组件名（logger.warning(component, message) 口径）
COMPONENT = "pm_engine.escalation_chain"

# 配额状态文件（.fenix/escalation_chain_state.json，gitignored 运行时文件；
# 决策 2：主树运行时写入仅 daemon 做，实现分支只交付读写层）
CHAIN_STATE_FILENAME = "escalation_chain_state.json"
# 状态文件 schema 版本（结构变更时递增；读侧按版本兼容）
CHAIN_STATE_VERSION = 1
# 存量迁移版本哨兵（task 4.2：升版即重跑一次迁移）
CHAIN_MIGRATION_VERSION = 1

# 单飞队列深度上限（对齐 arbiter lane 形态；满队列显式报错不吞 conflict）
CHAIN_QUEUE_MAX = 8

# 链在办件看护：in_flight 条目超时（秒）——超过即视为 chain worker 死亡残留，
# 巡检消费时清除并告警（pending disposition 记录的孤儿接管由 admin_monitor
# 既有 _recover_orphaned_dispositions 承接，语义不变）
CHAIN_INFLIGHT_STALE_S = 6 * 3600

# signatures 条目总量上限（code-review item d034d9684ef4）：链状态文件按
# 「小文件全量重读改写」模型设计（类 docstring），而写侧 record_recurrence/
# count_admin_attempt 等对每个出现过的签名 setdefault 建条目、复位窗只清零
# 计数不删条目，条目随签名种数只增不减，每次链事件全量序列化成本线性上涨。
# 上限淘汰与 in_flight 分相截断（mark_in_flight 32/16）同款有界化纪律：超限
# 按 last_seen 最旧优先淘汰（收口在 _mutate 单点咽喉，覆盖全部写路径），
# 当次变更的签名豁免、被淘汰条目 warning 留痕。
CHAIN_SIGNATURES_MAX = 256

# dead-man 永久单次的台账 kind（例外不复位——spec「dead-man/停机类签名维持
# 永久单次、不适用复位」）
DEADMAN_LEDGER_KINDS = frozenset({"dead-man"})

# spec=null 主体键提取的 payload 键优先级（spec「从信号 payload 提取，如蒸馏
# 欠账归档名、triage 场景集指纹」）。首个非空字符串命中即主体键；全脱靶退化
# 类型级（granularity=type，台账标注）。
_SUBJECT_KEY_PRIORITY = (
    "subject",
    "subject_key",
    "fingerprint",
    "archive",
    "archive_name",
    "scenario_set",
    "scenario_fingerprint",
    "topic",
    "signal_id",
)

# 主体键缺失时的类型级占位（签名退化为 <signal>::_type_level_）
_TYPE_LEVEL_SUBJECT = "_type_level_"


def _frozen_state(entry: dict) -> bool:
    """spec entry 冻结态判定——对齐 engine.PMEngine._frozen_state 单源双判据。

    frozen 结构化标记 OR legacy 文本契约（status=blocked 且 error 以
    FREEZE_ERROR_PREFIX 开头）。code-review item a2a461c051d1：本模块
    _spec_frozen/_close_chain_success 此前只查 frozen 结构化键，字段化之前
    冻结且至今未解冻的存量 spec（仅 blocked+冻结 error）会被判未冻结——
    冻结预检漏判放行即被 frozen-terminated 秒杀成空壳 run；处置闭环也不进
    解冻分支。isinstance(err, str) 归一防非串 truthy error 抛 AttributeError
    （engine 同款防御口径）。
    """
    if not isinstance(entry, dict):
        return False
    if entry.get(FROZEN_FIELD) is True:
        return True
    err = entry.get("error")
    return (
        entry.get("status") == SpecStatus.BLOCKED
        and isinstance(err, str)
        and err.startswith(FREEZE_ERROR_PREFIX)
    )


def chain_state_path(project_root) -> Path:
    """配额状态文件路径（.fenix/escalation_chain_state.json）。"""
    return Path(project_root) / ".fenix" / CHAIN_STATE_FILENAME


def load_chain_state(project_root, logger=None) -> dict:
    """读全量链状态（fail-open：缺失/损坏/版本不识别一律回空骨架）。

    条目级 fail-open（item 1c2cbd4d6a91）：signatures 条目内计数字段
    （admin_attempts/arbiter_rulings）一并归一——非数字脏值置 0（logger
    非空时 WARNING 留痕，缺省 None 静默归一）。此前只归一顶层与条目容器
    形态，人工编辑/部分损坏写入的非数字脏值会让读侧 admin_attempts()/
    arbiter_rulings() 与写侧 _inc 的 int() 每次抛 ValueError——读路径逃出
    _run_admin_phase、写路径逃出 _mutate，均被 worker 兜底为 chain-error，
    该签名配额复位/重派/终点上升全链失效；对齐 spec_review 409 行
    _review_attempts 的 (TypeError, ValueError) 收口防御。
    """
    path = chain_state_path(project_root)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    # RecursionError：深嵌套（数千层）的合法字节序列使 json.loads 递归越栈
    # 抛出，既非 ValueError 子类也非 OSError（item 2393ddc374d4）。不兜住会
    # 击破本函数「缺失/损坏一律回空骨架」的 fail-open 契约——worker 链路被
    # 兜成 chain-error（该链件配额复位/重派/终点上升全链失效），snapshot /
    # reap_stale_inflight / chain_traces 等调用面无兜底，异常中断当轮巡检/
    # 看板请求。同族读侧 recovery.py _load_recovery_watch 与 infra_breaker.py
    # _load_state 均已兜住并注明同款逃逸路径（code-review item 1bafd4df72f0）。
    except (OSError, ValueError, RecursionError):
        return _empty_state()
    if not isinstance(raw, dict) or raw.get("version") != CHAIN_STATE_VERSION:
        return _empty_state()
    state = _empty_state()
    sigs = raw.get("signatures")
    if isinstance(sigs, dict):
        entries: Dict[str, dict] = {}
        for k, v in sigs.items():
            # 条目级损坏不静默（code-review item 5b1d29cf9207，对齐同族读侧
            # recovery.py _load_recovery_watch b54edc068ab7）：非 dict 条目
            # 此前被静默 continue——该签名配额条目无痕清掉、配额静默归零重新
            # 起算，且与下方计数字段脏值「降级 + WARNING 留痕」口径不一致。
            # 这里逐条记 WARNING（含键名、类型与原值摘要）后再丢弃。
            if not isinstance(v, dict):
                if logger is not None:
                    preview = repr(v)
                    if len(preview) > 200:
                        preview = preview[:200] + "...<truncated>"
                    try:
                        logger.warning(
                            COMPONENT,
                            f"链状态 signatures 条目 {k!r} 值非 dict"
                            f"（type={type(v).__name__}），已丢弃该条目"
                            f"（原值: {preview}）",
                        )
                    except Exception:
                        pass
                continue
            ent = dict(v)
            # 救回指纹归一（add-arbiter-blacklist-disposition 6.2，条目级
            # fail-open 同构）：非字符串脏值置空——防抖读侧 rescue_fingerprint
            # 与写侧 record_rescue_fingerprint 均按 str 消费，脏值置空使防抖
            # 视为「无指纹」（放行重派），不炸穿读路径。
            raw_fp = ent.get("last_rescue_fingerprint")
            if raw_fp is not None and not isinstance(raw_fp, str):
                ent["last_rescue_fingerprint"] = ""
                if logger is not None:
                    try:
                        logger.warning(
                            COMPONENT,
                            f"链状态条目救回指纹非字符串（置空降级）: "
                            f"sig={k} raw={raw_fp!r}",
                        )
                    except Exception:
                        pass
            for key in ("admin_attempts", "arbiter_rulings"):
                raw_val = ent.get(key)
                # bool 显式拒绝（code-review item 8f2dd33f781f）：bool 是
                # int 子类，仅 isinstance(raw_val, int) 判定会放行
                # admin_attempts=true 等布尔脏值——既不置 0 也无 WARNING
                # 留痕，读侧 int(True or 0) 折成 1、写侧在此基础上递增，
                # 本函数「非数字脏值置 0 降级」的条目级 fail-open 契约对
                # 布尔形态失效。对齐同仓库 rollback.py
                # _normalized_positive_float_value、budget.py 等归一助手
                # 显式拒布尔的既有口径。
                if isinstance(raw_val, bool):
                    ent[key] = 0
                    if logger is not None:
                        try:
                            logger.warning(
                                COMPONENT,
                                f"链状态条目计数字段布尔脏值（置 0 降级，兑现"
                                f"条目级 fail-open）: sig={k} field={key} "
                                f"raw={raw_val!r}",
                            )
                        except Exception:
                            pass
                    continue
                if raw_val is None or isinstance(raw_val, int):
                    continue
                try:
                    ent[key] = int(raw_val or 0)
                except (TypeError, ValueError):
                    ent[key] = 0
                    if logger is not None:
                        try:
                            logger.warning(
                                COMPONENT,
                                f"链状态条目计数字段非数字（置 0 降级，兑现"
                                f"条目级 fail-open）: sig={k} field={key} "
                                f"raw={raw_val!r}",
                            )
                        except Exception:
                            pass
            entries[str(k)] = ent
        state["signatures"] = entries
    meta = raw.get("meta")
    if isinstance(meta, dict):
        state["meta"] = dict(meta)
    inflight = raw.get("in_flight")
    if isinstance(inflight, list):
        # 条目级损坏不静默（code-review item 5b1d29cf9207，对齐同族读侧
        # recovery.py _load_recovery_watch b54edc068ab7）：非 dict 条目此前被
        # 列表推导静默过滤——该件的重派锚点（item_signal 快照）无痕消失、
        # 永不被看护重派且无日志可查。这里逐条记 WARNING（含下标、类型与
        # 原值摘要）后再丢弃，丢弃行为不变。
        for idx, x in enumerate(inflight):
            if isinstance(x, dict):
                continue
            if logger is not None:
                preview = repr(x)
                if len(preview) > 200:
                    preview = preview[:200] + "...<truncated>"
                try:
                    logger.warning(
                        COMPONENT,
                        f"链状态 in_flight 条目 #{idx} 值非 dict"
                        f"（type={type(x).__name__}），已丢弃该条目"
                        f"（原值: {preview}）",
                    )
                except Exception:
                    pass
        state["in_flight"] = [dict(x) for x in inflight if isinstance(x, dict)]
    return state


def _empty_state() -> dict:
    return {
        "version": CHAIN_STATE_VERSION,
        "signatures": {},   # sig -> {admin_attempts, arbiter_rulings, last_seen, last_spec_status}
        "meta": {},         # {migration_version, migrated_at, ...}
        "in_flight": [],    # [{chain_id, signature, spec, phase, started_at}]
    }


def save_chain_state(project_root, state: dict, logger=None) -> bool:
    """原子写链状态（mkstemp + os.replace；写失败 False 由调用方降级）。

    原子写样板收编至 core.fs_utils.atomic_write_text 单源（item
    41ae9fe2b0f9，对齐 verdict_evidence._write_json_atomic 先例）：mkstemp
    唯一临时名 + fsync + os.replace + 尽力而为父目录 fsync 一处维护；
    apply_mode=False 保持旧手写版 mkstemp 0600 直落盘口径（本状态文件框架
    自写自读，行为等价不放宽权限）。json.dumps 的 TypeError/ValueError 在
    委托前抛出、写盘失败抛 OSError，异常面与旧实现一致。

    版本防护（item fc1263e8a299）：写盘前重读磁盘文件的 version——文件存在
    且 version 不被当前代码识别（≠ CHAIN_STATE_VERSION，如结构升级后回滚
    运行的旧 daemon）时拒绝覆写并 WARNING 留痕（logger 非空时；缺省 None
    静默拒绝），保留磁盘原文件，不把新版本状态整体清零。load 侧「版本不
    识别回空骨架」的 fail-open 语义不变（条目级兼容矩阵不受牵动），仅堵住
    降级态下配额计数与 in_flight 重派锚点被后续 save 静默抹盘的口子。
    """
    path = chain_state_path(project_root)
    try:
        try:
            disk_version = json.loads(
                path.read_text(encoding="utf-8")
            ).get("version")
        # RecursionError：深嵌套（数千层）的合法字节序列使 json.loads 递归越栈
        # 抛出，既非 ValueError 子类也非 OSError（与 load_chain_state 读侧
        # :157 同款逃逸路径，item 2393ddc374d4；item c10cb0a48032）。不兜住会
        # 穿透本函数「写失败 False 由调用方降级」契约与 _mutate，链 worker
        # 被兜成 chain-error。降级方向与 load 侧一致：视作损坏=无版本可护，
        # 照常写。
        except (OSError, ValueError, AttributeError, RecursionError):
            disk_version = None  # 缺失/损坏/非 JSON 对象：无版本可护，照常写
        if disk_version is not None and disk_version != CHAIN_STATE_VERSION:
            if logger is not None:
                try:
                    logger.warning(
                        COMPONENT,
                        f"链状态文件版本不被当前代码识别，拒绝覆写（保留磁盘"
                        f"原文件，防降级态把新版本配额/重派锚点静默清零）: "
                        f"disk_version={disk_version!r} "
                        f"expected={CHAIN_STATE_VERSION} path={path}",
                    )
                except Exception:
                    pass
            return False
        payload = dict(state)
        payload["version"] = CHAIN_STATE_VERSION
        payload["updated_at"] = _utcnow_iso()
        atomic_write_text(
            path, json.dumps(payload, ensure_ascii=False), apply_mode=False
        )
        return True
    except (OSError, TypeError, ValueError):
        # 写失败降级契约（item ccd832f8f21d）：不只 OSError——json.dump 遇
        # 不可序列化值抛 TypeError（循环引用抛 ValueError）同样归一为返回
        # False 走调用方既有降级路径（与 spec_review._load_snapshot_or_none
        # 的读取失败收口元组同族口径）。此前 deferred 留痕的 trigger/payload
        # 快照混入非 JSON 类型时异常穿透 _mutate 中断链件处理，违背本函数
        # 「写失败 False 由调用方降级」的 docstring 契约。
        return False


def subject_key_from_payload(payload: Optional[dict]) -> tuple:
    """spec=null 信号的主体键提取（返回 (subject, granularity)）。

    按 _SUBJECT_KEY_PRIORITY 从 payload 提取首个非空字符串值；提取不到
    退化类型级（granularity="type"）——调用方须在台账标注粒度（spec 硬约束）。
    """
    if isinstance(payload, dict):
        for key in _SUBJECT_KEY_PRIORITY:
            val = payload.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()[:120], "subject"
            # 结构化指纹类值（dict 带 name/id）取其可读标识
            if isinstance(val, dict):
                inner = val.get("name") or val.get("id") or val.get("fingerprint")
                if isinstance(inner, str) and inner.strip():
                    return inner.strip()[:120], "subject"
    return _TYPE_LEVEL_SUBJECT, "type"


def chain_signature(spec: str, signal_type: str, payload: Optional[dict] = None) -> tuple:
    """链签名（dedup/配额键单源）：返回 (signature, granularity)。

    spec 归属非空：复用 ``arbiter_failure_signature``（``<spec>::<signal>``，
    双咽喉同签名 dedup 语义不变）；spec=null 信号：``<signal>::<主体键>``，
    主体键提取不到退化类型级（granularity="type"——台账标注用）。
    """
    from core.pm_engine.arbiter import arbiter_failure_signature

    sig_type = (signal_type or "unknown").strip()
    # 判真与签名同源用 strip 后值：同一 spec 以带/不带首尾空白两形态到达时
    # 生成同一签名，dedup 与双车道配额不被空白差异稀释（a4723a1eb3e6）。
    spec_norm = (spec or "").strip()
    if spec_norm and spec_norm != "global":
        return arbiter_failure_signature(spec_norm, sig_type), "spec"
    subject, granularity = subject_key_from_payload(payload)
    if granularity == "type":
        return arbiter_failure_signature("global", sig_type), "type"
    return arbiter_failure_signature(f"null:{subject}", sig_type), "subject"


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# in_flight 条目 phase 合法值（fix-escalation-chain-watchdog-yield-gaps 1.2：
# 新增 "deferred" 让行留痕形态；读侧对缺 phase 条目按 "admin" 兼容——防御性
# 保留历史残留混合形态）
_ENTRY_PHASES = ("admin", "arbiter", "deferred")


def entry_phase(entry: dict) -> str:
    """in_flight 条目 phase 归一（读侧兼容单源）。

    缺 phase / 非法值的历史条目按 "admin" 相待（与现行 mark_in_flight 的
    admin/arbiter 二值形态向后兼容）；"deferred" 让行条目原样返回。
    """
    phase = str((entry or {}).get("phase") or "").strip().lower()
    return phase if phase in _ENTRY_PHASES else "admin"


def _days_since(ts_iso: str, now: Optional[datetime] = None) -> Optional[float]:
    """距 ts_iso 的天数（解析收拢 timelib.parse_ts 单入口；非法/空值 None）。"""
    then = parse_ts(str(ts_iso))
    if then is None:
        return None
    if then.tzinfo is None:
        # naive 按本地时区归一（timelib naive=本地唯一解读策略，与
        # recovery._parse_event_timestamp / spec_integrity.entry_age_minutes
        # 同口径；推翻本函数旧的 naive→UTC 解读——code-review 77a40ab64c17）
        then = then.astimezone()
    now = now or datetime.now(timezone.utc)
    return (now - then).total_seconds() / 86400.0


# dead-man 签名索引缓存（item 3d7a0694eb87）：_deadmanned 逐链件全量加载
# arbiter ledger 并线性比对 signature，链事件（chain-escalated/chain-closed/
# chain-error 等）本身也持续追加同一台账，无归档/裁剪下每件处理成本随台账
# 规模线性上涨（链 worker 单飞串行，拖慢所有后续升级信号处置时延）。首个
# 链件加载时构建 signature→命中索引，按台账文件 mtime 失效（dead-man 记录
# 只增不删，索引语义与逐条扫描一致）；读失败按空索引降级（= 非 dead-man
# 放行，fail-open 口径不变），且本次不落缓存（6f95ec557b7b 同构收口
# arbiter._ledger_sigs：瞬时读失败的空索引不得以有效 stamp 入缓存，否则
# dead-man 永久例外判定在台账下次追加前读到空集）。按项目分桶（item
# 9344bae97425）：桶键为台账路径，多项目共存时各自命中各自桶——此前的
# 全局单份 stamp 不分项目，多项目调用方交替查询时每次必失配全量重读重建。
# 桶形态：ledger path → (stamp, index)；stamp=(path, mtime_ns, size)。
_DEADMAN_INDEX_CACHE: Dict[str, tuple] = {}
_DEADMAN_INDEX_LOCK = threading.Lock()


def _deadman_signature_index(project_root) -> Dict[str, bool]:
    """dead-man 台账索引（signature→True；mtime 失效，O(1) 查询）。"""
    try:
        from core.pm_engine.arbiter import arbiter_ledger_path, load_arbiter_ledger

        path = arbiter_ledger_path(project_root)
        try:
            st = path.stat()
            # 失效键对齐 arbiter._ledger_sigs 既有口径：(mtime_ns, size) 双键
            stamp = (str(path), st.st_mtime_ns, st.st_size)
        except OSError:
            stamp = (str(path), -1, -1)  # 台账不存在：空索引（fail-open 一致）
        with _DEADMAN_INDEX_LOCK:
            cached = _DEADMAN_INDEX_CACHE.get(str(path))
            if cached is not None and cached[0] == stamp:
                return cached[1]
            try:
                records = load_arbiter_ledger(project_root, strict=True)
            except (OSError, ValueError):
                # 瞬时读失败（6f95ec557b7b，同构收口 arbiter._ledger_sigs）：
                # 本次按 fail-open 空索引放行但不落缓存（桶内 stamp 保持旧
                # 值不命中，后续调用继续直读直到读盘恢复/台账下次追加）——
                # 空索引若以有效 stamp 入缓存，dead-man 永久例外在下次写前
                # 短暂失效、已停机签名可获得额外自主派发。
                return {}
            index: Dict[str, bool] = {}
            for rec in records:
                if rec.get("kind") in DEADMAN_LEDGER_KINDS:
                    index[str(rec.get("signature") or "")] = True
            _DEADMAN_INDEX_CACHE[str(path)] = (stamp, index)
            return index
    except Exception:
        return {}


def _bound_signatures(sigs: dict, protect_sig: str = "") -> List[str]:
    """signatures 条目总量有界化（超 CHAIN_SIGNATURES_MAX 淘汰，返回被淘汰 sig）。

    与 mark_in_flight 的 in_flight 分相截断（32/16）同款有界化纪律：硬上限
    截断而非无限累积。淘汰序 last_seen 最旧优先（计龄收拢 _days_since 单入口；
    last_seen 缺失/不可解析视为最旧先行淘汰，与 stale_in_flight「不可证实→
    入选清理」的读侧口径同向）。``protect_sig``（当次变更的签名）永不淘汰
    ——防写侧 setdefault 刚建/刚更新的目标条目被同拍截断立即抹除。
    """
    if len(sigs) <= CHAIN_SIGNATURES_MAX:
        return []

    def _age(kv):
        idle = _days_since(str(kv[1].get("last_seen") or ""))
        return idle if idle is not None else float("inf")

    ranked = sorted(
        (kv for kv in sigs.items() if kv[0] != protect_sig),
        key=_age,
        reverse=True,
    )
    evicted = [kv[0] for kv in ranked[: len(sigs) - CHAIN_SIGNATURES_MAX]]
    for k in evicted:
        sigs.pop(k, None)
    return evicted


class ChainQuotaStore:
    """双车道配额状态读写层（task 1.4；.fenix/escalation_chain_state.json）。

    计数是状态不是台账事实（决策 2）——不入 arbiter ledger；跨重启有效。
    每次变更全量重读改写（状态文件小，且触发频率=升级边信号频率，低频）；
    锁内串行化本进程并发写者。

    锁口径（item 2236e4a16395）：``_lock`` 是类级共享锁——模块自身存在临时
    构造独立实例执行 _mutate 的路径（mark_migration_done 迁移哨兵），实例级
    锁各持一把时与链自身 store 的并发读改写之间无互斥，全量 load→mutate→
    save 交错会互相覆盖（迁移哨兵被旧状态回写、并发计数增量被抹）。所有
    实例共享同一把线程锁，_mutate 既有用法不变。
    """

    _PROC_LOCK = threading.Lock()

    def __init__(self, project_root, logger=None):
        self.project_root = Path(project_root)
        self.logger = logger
        self._lock = ChainQuotaStore._PROC_LOCK

    # ── 配置读取（热更新：每次判定即时解析）─────────────────────────

    def quota_config(self) -> dict:
        # import 置于 try 外（item 12035016f936）：except 的触发面是
        # resolve_config/get_chain_config 异常而非 import 失败，兜底分支
        # 才能直接引用 CHAIN_*_DEFAULT 单源常量
        from core.config import ConfigLoader

        try:
            raw = ConfigLoader.resolve_config(self.project_root)
            return ConfigLoader.get_chain_config(raw)
        except Exception:
            # 兜底直接引用单源常量（现值 arbiter_rulings=3，2026-11-03
            # 用户定调 2→3），消除与运行时 `or N` 兜底的手工双份真相
            return {
                "admin_attempts": ConfigLoader.CHAIN_ADMIN_ATTEMPTS_DEFAULT,
                "arbiter_rulings": ConfigLoader.CHAIN_ARBITER_RULINGS_DEFAULT,
                "reset_window_days": ConfigLoader.CHAIN_RESET_WINDOW_DAYS_DEFAULT,
                # 共享类属性可变列表，浅拷贝防调用方就地改写污染单源
                "blacklist": list(ConfigLoader.CHAIN_BLACKLIST_DEFAULT),
            }

    # ── 基础读写 ────────────────────────────────────────────────────

    def _log_warning(self, message: str):
        log = self.logger
        if log is None:
            return
        try:
            log.warning(COMPONENT, message)
        except Exception:
            pass

    def _mutate(self, fn, sig: str = ""):
        """锁内 读→改→写（fn(state) 原地修改；写失败不抛由调用方降级）。

        写失败留痕（item 6f06b2b6efcd）：save_chain_state 返回 False 时输出
        带 sig 的 warning——此前写失败对调用方完全不可见，磁盘满/权限异常
        持续存在时配额实际未持久化，Admin/Arbiter 每次复现都从 0 重计派发，
        超配额重复派发语义静默失效。
        """
        with self._lock:
            state = load_chain_state(self.project_root, self.logger)
            result = fn(state)
            # signatures 条目有界化（item d034d9684ef4）：本方法是全部写路径
            # （setdefault 建条目）的单点咽喉，在此截断与 mark_in_flight 对
            # in_flight 的上限截断形态对齐——复位窗只清零计数不删条目，
            # 无界累积会让每次链事件的全量重读改写成本随签名种数线性上涨。
            evicted = _bound_signatures(state["signatures"], protect_sig=sig)
            if not save_chain_state(self.project_root, state, self.logger):
                self._log_warning(
                    "处置链配额状态写盘失败（本次变更仅内存生效未持久化，"
                    "配额计数可能重复消耗）: "
                    + (f"sig={sig}" if sig else "sig=（无签名上下文）")
                )
            for ev_sig in evicted:
                self._log_warning(
                    "处置链签名条目超上限淘汰（last_seen 最旧优先，被淘汰签名"
                    "配额计数一并清除、下次复现按首见重计）: sig=" + ev_sig
                )
            return result

    def mutate(self, fn, sig: str = ""):
        """公开变更入口（code-review item 66f8dada3762）：类外调用点
        （EscalationChain.reap_stale_inflight 超时批量清除、mark_migration_done
        迁移哨兵）经此走锁内读改写，不再越类直调受保护成员 _mutate——
        后续 _mutate 改名或加前置校验时由接口签名约束发现。行为与 _mutate
        完全一致（写失败留痕、透传 fn 返回值），_mutate 本体不动。
        """
        return self._mutate(fn, sig=sig)

    def entry(self, sig: str) -> dict:
        state = load_chain_state(self.project_root, self.logger)
        return dict(state["signatures"].get(sig) or {})

    def admin_attempts(self, sig: str) -> int:
        return int(self.entry(sig).get("admin_attempts") or 0)

    def arbiter_rulings(self, sig: str) -> int:
        return int(self.entry(sig).get("arbiter_rulings") or 0)

    # ── 计数与复位 ──────────────────────────────────────────────────

    def count_admin_attempt(self, sig: str) -> int:
        """Admin 失败尝试计一次（run 崩溃/超时/终态失败；超范围转单不计）。"""
        def _inc(state):
            ent = state["signatures"].setdefault(
                sig, {"admin_attempts": 0, "arbiter_rulings": 0}
            )
            ent["admin_attempts"] = int(ent.get("admin_attempts") or 0) + 1
            ent["last_seen"] = _utcnow_iso()
            return ent["admin_attempts"]

        return self._mutate(_inc, sig=sig) or 0

    def count_arbiter_ruling(self, sig: str) -> int:
        """Arbiter 拍板计一次（处置成功落账；复现配额判定消费）。"""
        def _inc(state):
            ent = state["signatures"].setdefault(
                sig, {"admin_attempts": 0, "arbiter_rulings": 0}
            )
            ent["arbiter_rulings"] = int(ent.get("arbiter_rulings") or 0) + 1
            ent["last_seen"] = _utcnow_iso()
            return ent["arbiter_rulings"]

        return self._mutate(_inc, sig=sig) or 0

    def observe_spec_status(self, sig: str, spec_status: str) -> bool:
        """状态迁移复位（spec「或该 spec 状态发生迁移清零」）。

        记录 last_spec_status；与上次观测值不同（且双方非空）→ 配额清零并
        返回 True。首见只落基线不复位（避免首轮触发误清）。
        救回指纹随清零一并清（add-arbiter-blacklist-disposition 6.2）：
        状态迁移=外部处置介入过，重新给自动救回机会——防抖不跨迁移存续。
        """
        def _obs(state):
            ent = state["signatures"].setdefault(
                sig, {"admin_attempts": 0, "arbiter_rulings": 0}
            )
            prev = str(ent.get("last_spec_status") or "")
            cur = str(spec_status or "")
            ent["last_spec_status"] = cur
            if prev and cur and prev != cur:
                ent["admin_attempts"] = 0
                ent["arbiter_rulings"] = 0
                ent["last_rescue_fingerprint"] = ""
                ent["reset_cause"] = "spec-transition"
                ent["reset_at"] = _utcnow_iso()
                return True
            return False

        return bool(self._mutate(_obs, sig=sig))

    def apply_window_reset(self, sig: str, window_days: int) -> bool:
        """复位窗清零（签名连续 window_days 天无复现 → 配额清零）。"""
        def _reset(state):
            ent = state["signatures"].get(sig)
            if not isinstance(ent, dict):
                return False
            last = str(ent.get("last_seen") or "")
            if not last:
                return False
            idle = _days_since(last)
            if idle is not None and idle >= float(window_days) and (
                int(ent.get("admin_attempts") or 0) > 0
                or int(ent.get("arbiter_rulings") or 0) > 0
            ):
                ent["admin_attempts"] = 0
                ent["arbiter_rulings"] = 0
                ent["last_rescue_fingerprint"] = ""
                ent["reset_cause"] = "window"
                ent["reset_at"] = _utcnow_iso()
                return True
            return False

        return bool(self._mutate(_reset, sig=sig))

    def record_rescue_fingerprint(self, sig: str, fingerprint: str) -> None:
        """救回指纹登记（add-arbiter-blacklist-disposition 6.2）。

        Arbiter 相非闭环终态（escalated/dead-man/重试耗尽）时记录本次失败
        面指纹（last_rescue_fingerprint）——同签名同指纹后续触发被防抖拦
        截不重派（resolved 闭环不记录：处置后同根因复发的升级由车道 D6
        _dispositioned 语义承接，防抖不与其重复圈地）。
        """
        def _rec(state):
            ent = state["signatures"].setdefault(
                sig, {"admin_attempts": 0, "arbiter_rulings": 0}
            )
            ent["last_rescue_fingerprint"] = str(fingerprint or "")
            ent["last_seen"] = _utcnow_iso()

        self._mutate(_rec, sig=sig)

    def rescue_fingerprint(self, sig: str) -> str:
        """读上次救回指纹（缺省空串；脏值由 load_chain_state 归一置空）。"""
        return str(self.entry(sig).get("last_rescue_fingerprint") or "")

    def record_recurrence(self, sig: str) -> None:
        """复现登记：刷新 last_seen（复位窗计时锚点）。

        命名避开 ``touch``——全仓方法名 seam 索引会把 pathlib ``.touch()``
        0 参调用误判为 arity 违例（test_callsite_arity_guard 自伤）。
        """
        def _touch(state):
            ent = state["signatures"].setdefault(
                sig, {"admin_attempts": 0, "arbiter_rulings": 0}
            )
            ent["last_seen"] = _utcnow_iso()

        self._mutate(_touch, sig=sig)

    def snapshot(self) -> dict:
        """只读快照（dashboard 配额水位消费）：sig → 计数条目。"""
        state = load_chain_state(self.project_root, self.logger)
        return {k: dict(v) for k, v in state["signatures"].items()}

    # ── 链在办件登记（design 决策 1：admin_monitor 兜底看护对象）────

    def mark_in_flight(self, chain_id: str, sig: str, spec: str, phase: str):
        dropped: List[dict] = []

        def _add(state):
            nonlocal dropped
            state["in_flight"] = [
                x for x in state["in_flight"] if x.get("chain_id") != chain_id
            ]
            state["in_flight"].append(
                {
                    "chain_id": chain_id,
                    "signature": sig,
                    "spec": spec,
                    "phase": phase,
                    "started_at": _utcnow_iso(),
                }
            )
            # 在办登记有界（防 worker 崩溃残留无界累积）。截断分层保护
            # （item 7d27d30d28e1）：deferred 让行条目跨链件长期驻留（等
            # 被让行 run 终态后由看护重派，锚点 item_signal 快照不可丢），
            # 不计入在办截断配额、单独上限——混入同一配额会被新在办登记
            # 挤出，重派锚点静默丢失、该件不再被看护重派。被截除条目
            # warning 留痕。
            live = [x for x in state["in_flight"] if entry_phase(x) != "deferred"]
            deferred = [
                x for x in state["in_flight"] if entry_phase(x) == "deferred"
            ]
            if len(live) > 32:
                dropped.extend(live[:-32])
                del live[:-32]
            if len(deferred) > 16:
                dropped.extend(deferred[:-16])
                del deferred[:-16]
            state["in_flight"] = live + deferred

        self._mutate(_add, sig=sig)
        for x in dropped:
            self._log_warning(
                f"处置链在办登记截断丢弃（超出分相保留上限，被截件的 "
                f"重派锚点丢失、不再被看护重派）: chain_id={x.get('chain_id')} "
                f"phase={x.get('phase')} spec={x.get('spec')}"
            )

    def clear_in_flight(self, chain_id: str):
        def _drop(state):
            state["in_flight"] = [
                x for x in state["in_flight"] if x.get("chain_id") != chain_id
            ]

        self._mutate(_drop)

    def defer_in_flight(
        self, chain_id: str, sig: str, spec: str,
        yield_to: str = "", item_signal: Optional[dict] = None,
    ) -> bool:
        """在办登记改写为 deferred 让行留痕（fix-escalation-chain-watchdog-yield-gaps 1.2）。

        让行路径从「整条清除」改为「改写 phase」：phase→"deferred"，附被让行
        对象标识 ``yield_to``（同 spec 在飞 admin run 的 run_id）与让行时间戳
        ``deferred_at``。``item_signal`` 快照链件信号详情，供看护扫描重派时
        还原 submit_entry 入参（MUST NOT 作为新信号重新计签——重派沿用留痕
        原签名）。条目不存在（已被并发清除）返回 False 无副作用。

        用户定调 2026-11-05 冻结预检改道 Arbiter 后，deferred 收窄为互斥让行
        专用形态（新空 ``yield_to`` 条目不再产出）；看护扫描保留空 yield_to
        分支仅消化存量 legacy 条目。读侧兼容：缺 yield_to/deferred_at 的既有
        条目按 admin/arbiter 相待（entry_phase 单源归一）；deferred 条目纳入
        既有 stale_in_flight 超时 reap（按 started_at 一视同仁，不因 phase
        特判放行）。
        """
        def _defer(state):
            for x in state["in_flight"]:
                if x.get("chain_id") == chain_id:
                    x["phase"] = "deferred"
                    x["yield_to"] = str(yield_to or "")
                    x["deferred_at"] = _utcnow_iso()
                    if item_signal:
                        x["item_signal"] = dict(item_signal)
                    return True
            return False

        return bool(self._mutate(_defer, sig=sig))

    def deferred_in_flight(self) -> list:
        """deferred 让行条目（看护扫描重派消费；只读投影）。"""
        state = load_chain_state(self.project_root, self.logger)
        return [
            dict(x) for x in state["in_flight"]
            if entry_phase(x) == "deferred"
        ]

    def stale_in_flight(self, stale_s: float = CHAIN_INFLIGHT_STALE_S) -> list:
        """超时在办件（巡检消费：admin_monitor 看护对象扩展全链在办件）。

        started_at 缺失/不可解析的条目恒入选（item a5cceb2972e1 读侧口径：
        ``idle=None`` 视为残留）。本函数是只读判定且**双重消费语义**——
        看板 blocked_phase 的残留排除集（summary.py 与本判定同源，「缺
        started_at/不可解析视为残留一并排除」）与 snapshot(0.0) 全量投影
        共用本入选结果，故「不可证实在办→入选」的口径不可在此放宽：放宽
        会让看板把残留条目误标为 repairing 在办。脏时间戳的保守保留
        （不物理清除、防 deferred 让行重派锚点丢失）下沉到唯一物理清除点
        reap_stale_inflight 单点收口，与本判定解耦。
        """
        state = load_chain_state(self.project_root, self.logger)
        out = []
        for item in state["in_flight"]:
            idle = _days_since(str(item.get("started_at") or ""))
            if idle is None or idle * 86400.0 >= stale_s:
                out.append(item)
        return out


# ── 迁移哨兵（task 4.2）─────────────────────────────────────────────────

def migration_done(project_root, logger=None) -> bool:
    state = load_chain_state(project_root, logger)
    raw = state["meta"].get("migration_version")
    try:
        return int(raw or 0) >= CHAIN_MIGRATION_VERSION
    except (TypeError, ValueError):
        # 脏 meta 防御（load_chain_state 对 meta 区整体透传不归一；人工编辑/
        # 部分损坏写入的非数字 migration_version 如 "v1" 使裸 int() 抛穿，
        # item ccfe32e20ee5）：调用点 migrate_legacy_pending 在 try 块之前读
        # 哨兵，异常直接穿出到 engine 装配层被误记为「处置链装配失败」——
        # 链实际已装配且 runner/state_machine 注入完成，日志归因失真，且
        # 迁移永不落哨兵、每次启动重试同一失败且无痕。按未迁移回退 0 使其
        # 走既有重跑迁移路径（重跑成功即由 mark_migration_done 覆写坏值
        # 为 CHAIN_MIGRATION_VERSION，自愈），WARNING 留痕原值。
        if logger is not None:
            logger.warning(
                COMPONENT,
                f"链迁移哨兵字段损坏（migration_version 非数字，按未迁移"
                f"回退 0，下轮启动重跑迁移）: {raw!r}",
            )
        return False


def mark_migration_done(project_root, summary: dict, logger=None) -> None:
    """落迁移完成哨兵。

    logger 透传 store（item aff88e76773d）：迁移主体已执行但哨兵写盘失败
    时，_mutate 的失败留痕依赖 logger——缺省 None 会完全静默，与
    migrate_legacy_pending docstring「迁移失败不落哨兵、下轮启动重试」的
    可观测语义不符（下轮静默重跑且 closed/kept 统计失真，无日志可查）。
    """
    def _mark(state):
        state["meta"]["migration_version"] = CHAIN_MIGRATION_VERSION
        state["meta"]["migrated_at"] = _utcnow_iso()
        state["meta"]["migration_summary"] = summary

    quota = ChainQuotaStore(project_root, logger)
    quota.mutate(_mark)


# ── 链级派发器 ──────────────────────────────────────────────────────────

class EscalationChain:
    """处置链单例（每项目一个）：入口判定 / dedup / 单飞队列 / 双车道配额。

    生命周期：family 咽喉/引擎装配惰性建（:func:`get_chain`）；runner 与
    state_machine 注入对齐 ArbiterLane（:meth:`set_runner`/:meth:`set_state_
    machine`，engine.py 装配点接线）；worker 线程懒启动（daemon 线程）。
    测试经 :func:`set_chain`/:func:`reset_chain` 操纵单例。
    """

    def __init__(self, project_root, logger=None):
        self.project_root = Path(project_root)
        self.logger = logger
        self._lock = threading.RLock()
        self._queue: "queue.Queue[dict]" = queue.Queue(maxsize=CHAIN_QUEUE_MAX)
        self._worker: Optional[threading.Thread] = None
        # 在飞/排队签名（双咽喉 dedup：同签名只派发一次）
        self._active: set = set()
        # 回滚待丢弃登记（item f60fb2744c07）：worker 启动失败的零副作用回滚
        # 不直取 queue.Queue 内部 mutex/deque 摘件，改按对象身份登记，worker
        # 取件时命中丢弃并由 finally 配平 task_done。dict 形态维持
        # id(item)→item 强引用，防对象回收后 id 复用误命中。
        self._pending_discard: Dict[int, dict] = {}
        self._pending_discard_lock = threading.Lock()
        # 链级失能一次性 WARN 哨兵（每进程一次；恢复入链后复位于下次失能前
        # 不再刷屏——重新失能的 WARN 由下一次进程生命周期承载）
        self._disabled_warned = False
        # 依赖注入（engine.py 装配点）
        self._runner_ref = None
        self._state_machine_ref = None
        self._pm_ref = None
        self._quota = ChainQuotaStore(project_root, logger)

    # ── 装配注入 ────────────────────────────────────────────────────

    def set_runner(self, runner):
        self._runner_ref = runner

    def set_state_machine(self, sm):
        self._state_machine_ref = sm

    def _resolve_runner(self):
        runner = getattr(self, "_runner_ref", None)
        if runner is not None:
            return runner
        # 引擎装配缺席时惰性借道 arbiter lane 单例（同进程装配先后无关）
        try:
            from core.pm_engine.arbiter import get_lane

            lane = get_lane()
            return lane._resolve_runner() if lane is not None else None
        except Exception:
            return None

    def _resolve_state_machine(self):
        sm = getattr(self, "_state_machine_ref", None)
        if sm is not None:
            return sm
        try:
            from core.pm_engine.arbiter import get_lane

            lane = get_lane()
            return lane._resolve_state_machine() if lane is not None else None
        except Exception:
            return None

    # ── 配置与可用性判定 ────────────────────────────────────────────

    def config(self) -> dict:
        return self._quota.quota_config()

    def blacklisted(self, signal_type: str) -> bool:
        """黑名单 kill switch 判定（名单内信号绕过全链直达人工队列）。"""
        sig = (signal_type or "").strip()
        return sig in set(self.config().get("blacklist") or [])

    def chain_active(self) -> bool:
        """链级可用判定（fail-open 闸门）。

        可用 = arbiter.enabled（链总开关，关闭态零侵扰）∧ 车道装配完备
        （runner + state_machine——spawn 失能/装配缺失属配置性问题，非单件
        失败）。不可用时调用方整体退回现状行为（直达人工 + narrative）。
        """
        try:
            from core.pm_engine.arbiter import get_lane

            lane = get_lane(self.project_root, self.logger)
            if lane is None or not lane.enabled:
                return False
        except Exception:
            return False
        return self._resolve_runner() is not None and (
            self._resolve_state_machine() is not None
        )

    def _warn_disabled_once(self, reason: str):
        if self._disabled_warned:
            return
        self._disabled_warned = True
        self._log(
            "warning",
            f"处置链级失能（一次性 WARN，fail-open 直达人工）: {reason}",
        )

    def _log(self, level: str, message: str, context: Optional[dict] = None):
        log = getattr(self, "logger", None)
        if log is None:
            return
        try:
            getattr(log, level)(COMPONENT, message, context or None)
        except TypeError:
            getattr(log, level)(COMPONENT, message)
        except Exception:
            pass

    # ── 触发面入口（双咽喉共用）─────────────────────────────────────

    def submit_entry(
        self,
        *,
        spec: str,
        signal_type: str,
        severity: str = "major",
        description: str = "",
        evidence: str = "",
        recommended_action: str = "",
        trigger: Optional[dict] = None,
        payload: Optional[dict] = None,
        source: str = "",
    ) -> str:
        """链头派发入口（family 咽喉在告警落盘前调用）。返回处置字：

        - ``"queued"``：已入链单飞队列（调用方 MUST NOT 落人工告警——链内
          成功零人工感知，终点失败由链回调写入上升件）；
        - ``"deduped"``：同签名已在飞/排队（同上，不落盘）；
        - ``"blacklisted"``：kill switch 命中（调用方走既有落盘路径）；
        - ``"disabled"``：链级失能/关闭（调用方走既有落盘路径，一次性 WARN
          已留痕）。

        排队登记失败（队列满）抛 RuntimeError——调用方回落既有路径，MUST
        NOT 报假成功。
        """
        if self.blacklisted(signal_type):
            self._log("info", f"黑名单信号绕过处置链直达人工: {signal_type}")
            return "blacklisted"
        if not self.chain_active():
            self._warn_disabled_once(
                "arbiter.enabled=false 或链装配缺席（runner/state_machine 缺失）"
            )
            return "disabled"
        sig, granularity = chain_signature(spec, signal_type, payload)
        # 跨驱动 dedup 读侧（item e51e0132ab56）：对侧 lane 的在飞签名在锁外
        # 读取（读侧说明见 _lane_active_signatures）。冻结咽喉在链失能窗/
        # 队列满回落 lane 直派（lane._active 登记）、告警咽喉随后的同签名
        # 触发赶上下链翻正入链的混合切换窗内，双咽喉各走一套在飞记账
        # （lane._active 与 chain._active 互不可见），不交叉核验会双驱动各
        # 跑一次 _run_investigation（双倍调查预算、台账双记、拍板配额双计）。
        lane_active = _lane_active_signatures()
        # worker 先行（item 2a4ecd1f9641）：_ensure_worker 的失败点必须先于
        # 「入队 + 登记 _active」临界区。旧形态把启动放在登记发布之后、失败
        # 再回滚——发布与回滚之间并发同签名触发会命中 _active 判 deduped
        # （family._send_human_escalation_alert 按契约零落盘零推送直接返回），
        # 回滚随后把本件登记待丢弃由 worker 取件丢弃，两次调用既无链内处置
        # 也无人工告警，升级信号被静默吞掉。失败点前移后启动失败直接抛错，
        # 此刻件未入队、签名未登记，「抛错即零副作用」（item b167017a0687）
        # 由构造成立、无需回滚；登记一经发布必有存活消费者，deduped 判定
        # 不再有误导窗口（f60fb2744c07 的公开语义回滚机械与 befd222bedd6 的
        # worker 取件丢弃分支保留作防御，本路径不再产生登记件）。worker 已
        # 存活时本调用直接复用（幂等）；启动失败沿 family 非 RuntimeError
        # except 分支回落既有落盘路径（item 86a673123955）。
        self._ensure_worker()
        with self._lock:
            if sig in self._active:
                self._log("info", f"处置链 dedup（同签名在飞/排队）: sig={sig}")
                return "deduped"
            if sig in lane_active:
                # 同签名 lane 直派在飞：按 deduped 退回——调用方（冻结/告警
                # 咽喉回调）按「已入链」零落盘直接返回、不回落直派；实际
                # 处置由在飞的 lane 直派承担（item e51e0132ab56 跨驱动单源）
                self._log(
                    "info", f"处置链 dedup（同签名 lane 直派在飞）: sig={sig}"
                )
                return "deduped"
            item = {
                "spec": str(spec or ""),
                "signal_type": str(signal_type or ""),
                "severity": str(severity or "major"),
                "description": str(description or ""),
                "evidence": str(evidence or ""),
                "recommended_action": str(recommended_action or ""),
                "trigger": dict(trigger or {}),
                "payload": dict(payload or {}),
                "signature": sig,
                "granularity": granularity,
                "source": source,
                "enqueued_at": _utcnow_iso(),
            }
            try:
                self._queue.put_nowait(item)
            except queue.Full:
                raise RuntimeError(
                    f"处置链单飞队列已满（maxsize={CHAIN_QUEUE_MAX}），"
                    f"触发登记失败 spec={spec} signal={signal_type}"
                )
            self._active.add(sig)
        self._log(
            "info",
            f"升级信号入处置链（链头 Admin）: sig={sig} granularity={granularity} "
            f"source={source}",
        )
        return "queued"

    # ── worker（链单飞串行消费）─────────────────────────────────────

    def _ensure_worker(self):
        with self._lock:
            if self._worker is not None and self._worker.is_alive():
                return
            self._worker = threading.Thread(
                target=self._worker_loop,
                daemon=True,
                name="escalation-chain-worker",
            )
            self._worker.start()

    def _worker_loop(self):
        while True:
            try:
                item = self._queue.get()
            except Exception:  # pragma: no cover - 病态
                continue
            # 预置 None（item befd222bedd6）：回滚登记件（f60fb2744c07）取件
            # 命中时下方 finally 凭该标记跳过签名释放。
            discard_registered = None
            try:
                # 回滚登记件（item f60fb2744c07）：worker 启动失败路径按对象
                # 身份登记的待丢弃件，取件命中即原样跳过——不派发、不走
                # chain-error 收尾（该件未生成 chain_id，无在办台账可收），
                # task_done 配平与签名释放由下方 finally 统一承载。
                with self._pending_discard_lock:
                    discard_registered = self._pending_discard.pop(id(item), None)
                if discard_registered is not None:
                    self._log(
                        "info",
                        "处置链回滚件按登记丢弃（worker 启动失败回滚，零副作用）"
                        f": sig={item.get('signature')} spec={item.get('spec')}",
                    )
                    continue
                self._process(item)
            except Exception as e:
                # 单件处理崩溃不杀 worker；签名释放允许后续触发重新入链
                self._log("error", f"处置链处理异常（继续下一件）: {e}")
                # 异常收尾（item c6684059ea29）：mark_in_flight 已登记的
                # 在办条目不再滞留至 6h reap，并补 chain-error 台账事件
                # 留痕——否则派发抛错后信号既无人工告警也无台账痕迹，
                # 人工完全无感知。chain_id 未生成（极早期崩溃）则无从
                # 清理，仅留上方 error 日志。成功路径的 clear_in_flight
                # 与 deferred 留痕不受影响（只在异常分支收尾）。
                chain_id = str(item.get("chain_id") or "")
                if chain_id:
                    try:
                        self._quota.clear_in_flight(chain_id)
                    except Exception:
                        pass
                    self._write_chain_event(
                        item,
                        kind="chain-error",
                        action_or_upgrade=(
                            f"链件处理异常中断（worker 兜底收尾）: {e}"
                        ),
                    )
            finally:
                # 签名释放仅限本件确曾登记 _active（item befd222bedd6）：回滚
                # 登记件在 submit_entry 回滚路径已先行 discard 签名，此后同
                # 签名新触发可正常入队并登记 _active（旧件仍留队列）；本件
                # 被取件丢弃时再无条件 discard 会把仍在队列/在飞的新件登记
                # 提前抹掉——第三个同签名触发不再命中 dedup，同签名重复派发。
                if discard_registered is None:
                    with self._lock:
                        self._active.discard(str(item.get("signature") or ""))
                try:
                    self._queue.task_done()
                except Exception:
                    pass

    # ── 主流程：配额闸门 → Admin → Arbiter → 终点 ───────────────────

    def _process(self, item: dict):
        spec = str(item.get("spec") or "")
        sig = str(item.get("signature") or "")
        # uuid 短后缀防亚毫秒连写碰撞（同毫秒多链/多台账事件同 id 互覆）
        chain_id = f"chain-{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}"
        item["chain_id"] = chain_id
        quota_cfg = self.config()
        # `or` 兜底与 quota_config except 分支同引单源常量（item
        # 12035016f936，不再手工同步字面量）
        from core.config import ConfigLoader

        window_days = int(
            quota_cfg.get("reset_window_days")
            or ConfigLoader.CHAIN_RESET_WINDOW_DAYS_DEFAULT
        )

        # 复现登记与配额复位（复位窗 / spec 状态迁移清零；dead-man 例外不复位）。
        # 窗复位 MUST 先于 touch：touch 把 last_seen 刷到当下，先 touch 后复位
        # 则 idle 恒 ≈0，静默满窗清零永不触发（复位窗死代码）。
        self._quota.apply_window_reset(sig, window_days)
        self._quota.record_recurrence(sig)
        sm = self._resolve_state_machine()
        if sm is not None and spec and spec != "global":
            try:
                status = str((sm.read_one(spec) or {}).get("status") or "")
                if status:
                    self._quota.observe_spec_status(sig, status)
            except Exception:
                pass

        # dead-man 永久例外：曾死人开关停机的签名不再入链，直接上升人工
        if self._deadmanned(sig):
            self._log("warning", f"dead-man 签名触发（永久单次例外）: sig={sig}")
            self._endpoint_escalate(
                item,
                reason="dead-man 永久单次例外（此前同签名已停机，不再自主处置）",
                endpoint_kind="dead-man-permanent",
            )
            return

        # 早期介入路由直达 Arbiter 级（add-arbiter-blacklist-disposition
        # 6.2 skip_admin）：verify_repeat_failure 信号跳过 Admin 相——Admin
        # 受限运维面对「连续同签名验证失败」无可执行处置面（非冻结态改场景/
        # 复位计数皆越权），派发即空转烧配额。0 尝试 0 消耗直达 Arbiter 相
        # （在办登记不在此提前持有：下方 Arbiter 配额闸门/救回防抖两终点
        # 出口不派发即 return，提前 mark 会在出口滞留至 6h reap 并被误报为
        # worker 死亡残留——item 275468671674。统一在下方 Arbiter 相真正
        # 派发前 mark（phase 记 arbiter，如实反映接单车道），与非
        # skip_admin 路径闸门期不持登记的既有形态一致）。
        if str(item.get("signal_type") or "") == "verify_repeat_failure":
            item["skip_admin"] = True
            admin_trail: List[dict] = []
            phase = "skip-admin"
        else:
            self._quota.mark_in_flight(chain_id, sig, spec, "admin")
            admin_trail, phase = self._run_admin_phase(item, quota_cfg)
            if phase == "deferred":
                # 互斥让行留痕（fix-escalation-chain-watchdog-yield-gaps 1.2）：
                # yield_to=被让行 admin run——deferred 形态改写附信号详情快照；
                # 看护巡检扫描重派（被让行 run 终态后自动回喂，不阻塞人工）。
                # 用户定调 2026-11-05 后冻结件不再走此出口（改道 Arbiter 相，
                # frozen-arbiter 直落下方 Arbiter 级）。
                yield_to = str(item.pop("defer_yield_to", "") or "")
                deferred_ok = self._quota.defer_in_flight(
                    chain_id, sig, spec,
                    yield_to=yield_to,
                    item_signal=self._deferred_signal_snapshot(item),
                )
                if deferred_ok:
                    self._log(
                        "info",
                        f"处置链互斥让行留痕（deferred，等被让行 run 终态回喂）: "
                        f"sig={sig} yield_to={yield_to}",
                    )
                else:
                    # 在办条目已被并发清除（defer_in_flight=False 无副作用）：
                    # deferred 留痕未落盘，warning 如实告警外补台账事件留痕
                    # （item 085b92f77058，对齐 worker 异常收尾 chain-error 先例
                    # item c6684059ea29 与 infra-failed deferred 留痕范式）——
                    # 否则该件在人工队列、arbiter 台账、in_flight 重派锚点三处
                    # 均无痕迹，升级信号永久丢失不可回放。不上升人工：并发清除
                    # 可能正是合法收口消费（如 admin_monitor 信号闭环），盲目
                    # _endpoint_escalate 会复制误报。
                    self._log(
                        "warning",
                        f"处置链互斥让行留痕未落盘（在办条目已被并发清除，"
                        f"重派锚点缺失）: sig={sig} yield_to={yield_to}",
                    )
                    self._write_chain_event(
                        item,
                        kind="chain-deferred-lost",
                        action_or_upgrade=(
                            "互斥让行留痕未落盘（defer_in_flight=False，在办"
                            "条目已被并发清除）：deferred 重派锚点缺失，本链"
                            "内无后续处置——依赖既有触发面复报/回扫重扫回喂"
                            f"（yield_to={yield_to}）"
                        ),
                    )
                return
            self._quota.clear_in_flight(chain_id)
            if phase == "closed":
                return  # Admin 处置成功闭环（side-effects 已在 _run_admin_phase 落）
        if phase == "frozen-arbiter":
            # 冻结改道（用户定调 2026-11-05「告警、阻塞到人类之前一定要先
            # 经过 arbiter 的处理」）：Admin 冻结态不可动作（零派发零配额），
            # Arbiter 冻结鉴定接单——直落下方 Arbiter 级（配额闸门/失败双轨/
            # 终点上升语义全部共用）。转单理由经 {handoff_reason} 注入 arbiter
            # 调查 prompt，告以其鉴定面与许可边界。
            item.setdefault(
                "admin_handoff_reason",
                "frozen 预检让位：Admin 车道冻结态不派发（0 尝试 0 消耗），"
                "Arbiter 冻结鉴定接单——machine 冻结（_frozen_source=machine）"
                "且属白名单自愈面（坏产物/计数冻结等）可显式 status 解冻恢复"
                "可运行；human 冻结（_frozen_source=human）或白名单外不得自动"
                "解冻，产出裁决包上升人工",
            )

        # Arbiter 级配额闸门（复现配额耗尽 → 强制上升人工，task 3.3）
        rulings = self._quota.arbiter_rulings(sig)
        # 兜底引用单源常量（现值 3，2026-11-03 用户定调 2→3；原 2 属漂移
        # 残留——arbiter.py _arbiter_rulings_quota 亦同源）
        arb_quota = int(
            quota_cfg.get("arbiter_rulings")
            or ConfigLoader.CHAIN_ARBITER_RULINGS_DEFAULT
        )
        if rulings >= arb_quota:
            self._log(
                "warning",
                f"Arbiter 复现配额耗尽（{rulings}/{arb_quota}）强制上升人工: sig={sig}",
            )
            self._write_chain_event(
                item,
                kind="chain-recurrence",
                action_or_upgrade=(
                    f"复现配额耗尽（已拍板 {rulings}/{arb_quota}），第 "
                    f"{rulings + 1} 次复现强制上升人工（granularity="
                    f"{item.get('granularity')}）"
                ),
            )
            self._endpoint_escalate(
                item,
                reason=(
                    f"Arbiter 复现配额耗尽（拍板 {rulings}/{arb_quota} 后第 "
                    f"{rulings + 1} 次复现）"
                ),
                endpoint_kind="quota-exhausted",
                admin_trail=admin_trail,
            )
            return

        # 救回防抖（add-arbiter-blacklist-disposition 6.2）：同指纹不重派
        # ——Arbiter 已对该签名同失败面救回/裁决过（last_rescue_fingerprint
        # 相同）→ 不再自动重派（重复救回无效面=烧配额烧人工），按既有上升
        # 路径直达人工 + 台账防抖命中留痕；指纹变化=失败面变化，重获派发
        # 资格（按新指纹计；配额键未变沿用既有 arbiter_rulings 计数）。复位
        # 窗/spec 状态迁移清零沿用（两清零点显式清指纹，防抖不跨复位存续）。
        # 载荷无指纹（直派回落/历史件）防抖不命中——防抖只在链路内生效。
        item_fp = str((item.get("payload") or {}).get("fingerprint") or "")
        if item_fp:
            try:
                last_fp = self._quota.rescue_fingerprint(sig)
            except Exception:
                last_fp = ""  # 读故障 fail-open（放行重派，人工兜底在终点）
            if last_fp and item_fp == last_fp:
                self._log(
                    "warning",
                    f"救回防抖命中（同指纹不重派）: sig={sig} "
                    f"fingerprint={item_fp[:16]}",
                )
                self._write_chain_event(
                    item,
                    kind="chain-rescue-dedup",
                    action_or_upgrade=(
                        f"救回防抖命中：同指纹失败面已救回/裁决过"
                        f"（fingerprint={item_fp[:16]}），不重派 Arbiter，"
                        f"直达人工"
                    ),
                )
                self._endpoint_escalate(
                    item,
                    reason=(
                        f"救回防抖命中：同指纹失败面（{item_fp[:16]}）此前已"
                        f"救回/裁决过，不重派 Arbiter（重复自动处置无效面）"
                    ),
                    endpoint_kind="rescue-dedup",
                    admin_trail=admin_trail,
                )
                return

        self._quota.mark_in_flight(chain_id, sig, spec, "arbiter")
        outcome = self._run_arbiter_phase(item, admin_trail, quota_cfg)
        self._quota.clear_in_flight(chain_id)
        if item_fp and outcome not in ("closed", "infra-failed"):
            # 非 closed 终态（escalated/dead-man/重试耗尽）登记救回指纹
            # （6.2）：该失败面已被 Arbiter 裁决过，同指纹复发防抖拦截至
            # 人工。infra-failed 不记（车道环境故障，失败面未获裁决）。
            try:
                self._quota.record_rescue_fingerprint(sig, item_fp)
            except Exception as e:
                self._log(
                    "warning",
                    f"救回指纹登记失败（fail-open，防抖下次失效）: sig={sig} {e}",
                )
        if outcome == "closed":
            return
        if outcome == "infra-failed":
            # infra 终态（harden-arbiter-lane-resilience 2.1）：车道环境不可用
            # （0 rounds/环境指纹秒挂，或派发前置探针拦截）——不循环重派、
            # 不上升链终点、不升级人工：dead-man/上升语义都只对真实判断
            # 失败有效，环境故障烧配额烧人工只会复制 2026-11-09 四签名秒挂
            # 8h 全量人工事故。deferred 让行范式留痕（chain 事件落台账，
            # 时间轴/处置链视图可查）——信号闭环靠既有触发面复报/回扫候选
            # 重扫自然回喂，探针复位后下次触发恢复自主处置。
            self._write_chain_event(
                item,
                kind="chain-infra-deferred",
                action_or_upgrade=(
                    "Arbiter 车道基础设施故障（infra-failed）：环境不可用，"
                    "不循环重派、不上升链终点、不升级人工——deferred 让行"
                    "范式留痕，等前置探针复位后由触发面复报/回扫重扫回喂"
                    f"（run={item.get('arbiter_run_id') or ''}，失败原因: "
                    f"{str(item.get('endpoint_reason') or '')[:300]}）"
                ),
            )
            self._log(
                "warning",
                "Arbiter 车道 infra 失败链让行（不上升不重派，等探针复位回喂）"
                f": sig={sig}",
            )
            return
        # escalated / dead-man / failed-retries-exhausted → 链终点上升
        self._endpoint_escalate(
            item,
            reason=str(item.get("endpoint_reason") or "Arbiter 处置失败"),
            endpoint_kind=str(item.get("endpoint_kind") or "arbiter-escalated"),
            admin_trail=admin_trail,
        )

    # ── Admin 级（task 2.1/2.2/2.3）─────────────────────────────────

    def _run_admin_phase(self, item: dict, quota_cfg: dict) -> tuple:
        """链头 Admin 处置。返回 (admin_trail, phase)：

        - phase="closed"：处置成功，链闭环（side-effects 已落）；
        - phase="handoff"：超范围转单（不计失败），带尝试痕；
        - phase="exhausted"：尝试配额耗尽，转单 Arbiter，带尝试痕；
        - phase="deferred"：让行留痕出口（fix-escalation-chain-watchdog-yield-gaps
          1.2）——同 spec 在飞 admin run 互斥守卫命中（item["defer_yield_to"]
          携带被让行 run_id），本件让行不派发不计配额，等被让行 run 终态后由
          看护扫描自动重派；
        - phase="frozen-arbiter"：冻结改道出口（用户定调 2026-11-05「告警、
          阻塞到人类之前一定要先经过 arbiter」）——spec 冻结预检（1.3）或
          frozen-terminated 空壳击杀（1.4）命中，Admin 车道冻结态不可动作
          （不派发不计配额），链 worker 直达 Arbiter 相冻结鉴定接单。
        """
        spec = str(item.get("spec") or "")
        sig = str(item.get("signature") or "")
        # `or` 兜底同引单源常量（item 12035016f936）
        from core.config import ConfigLoader

        admin_quota = int(
            quota_cfg.get("admin_attempts")
            or ConfigLoader.CHAIN_ADMIN_ATTEMPTS_DEFAULT
        )
        trail: List[dict] = []
        attempts = self._quota.admin_attempts(sig)
        while attempts < admin_quota:
            runner = self._resolve_runner()
            if runner is None:
                self._log("warning", "处置链 Admin 派发不可用（runner 缺席），转单 Arbiter")
                # 台账留痕与配额耗尽出口同形态（code-review item
                # d8e00a407076）：本出口同为「Admin 相转单 Arbiter」的结构性
                # 迁移，不落 chain-handoff 会令处置链视图联查单源缺此次转单
                # 痕（事后取证只能靠滚动日志）。文案如实区分门检后缺席与
                # 配额耗尽，run_id 置空串（无实际 run 可联查）。
                self._write_chain_event(
                    item,
                    kind="chain-handoff",
                    action_or_upgrade=(
                        "处置链 Admin 派发不可用（runner 门检后缺席转单），"
                        "转单 Arbiter"
                    ),
                    extra={"run_id": ""},
                )
                return trail, "exhausted"
            # frozen 预检（fix-escalation-chain-watchdog-yield-gaps 1.3；用户定调
            # 2026-11-05 改道）：spec 冻结时派发即被 frozen-terminated 秒杀烧配额
            # （首例竞态实证——冻结落盘早于链头 spawn ~100ms）。派发前预检：frozen
            # 不派发不计配额。原语义转 deferred 等人工解冻（fenix-desktop
            # token-usage-monitor-panel 首例实战暴露：admin 不介入 arbiter 也不管，
            # 链内零痕迹静默等人工），改道 Arbiter 相——冻结态恰是 Admin（受限
            # 运维）不可动作、Arbiter（显式解冻许可+全局视野）可鉴定处置的状态。
            if self._spec_frozen(spec):
                return trail, "frozen-arbiter"
            # 在飞互斥守卫复用（task 1.2）：同 spec 已有在飞 admin run 不双派，
            # 让行并留痕（yield_to=被让行对象标识，看护扫描重派消费）
            active_run = self._active_admin_run_id(spec)
            if active_run:
                item["defer_yield_to"] = active_run
                return trail, "deferred"
            disp = self._dispatch_admin(item)
            # 链侧 final 落账（fix-escalation-chain-ledger-closure 1.3，design
            # D2）：run_administrator 一返回即闭合 pending——先落账、后分支判定
            # （handoff / 越界复核 / 成功闭环 / 失败计点一次覆盖，不留出口遗漏
            # 面）。时序不变式：final 落账先于链 closed 事件——daemon 在两事件
            # 间被杀时台账已闭合（pending 不孤儿），链 in_flight 残留由既有
            # reap 清理。与直接路径共用 AdminStore.append_admin_final 落账单点
            # （design D1，字段形状一处定义）；append 失败助手内 WARN 留痕返回
            # False，不阻断分支判定（pending 保持由孤儿看护既有语义兜底）。
            try:
                from core.admin_store import AdminStore

                AdminStore(self.project_root, self.logger).append_admin_final(
                    {
                        "signal_type": item.get("signal_type"),
                        "spec": item.get("spec") or "global",
                        "severity": item.get("severity") or "major",
                        "description": item.get("description") or "",
                        "recommended_action": item.get("recommended_action") or "",
                    },
                    disp,
                )
            except Exception as e:
                self._log(
                    "warning",
                    f"链侧 final 落账装配失败（fail-open，pending 由看护兜底）: {e}",
                )
            record = {
                "run_id": disp.run_id,
                "result": disp.result,
                "success": bool(disp.success),
                "error": str(disp.error or "")[:400],
                "escalate": bool(disp.escalate),
            }
            choice_id = str(getattr(disp, "choice_id", "") or "").strip()
            if choice_id:
                record["choice_id"] = choice_id[:120]
            handoff = str(getattr(disp, "handoff", "") or "").strip().lower()
            if handoff:
                record["handoff"] = handoff
                record["handoff_reason"] = str(
                    getattr(disp, "handoff_reason", "") or ""
                )[:400]
            trail.append(record)
            if handoff == "arbiter":
                # 超范围转单不计失败（task 2.1）——配额计数不变
                self._log(
                    "info",
                    f"Admin 超范围转单 Arbiter（不计失败）: sig={sig} "
                    f"reason={str(getattr(disp, 'handoff_reason', '') or '')[:120]}",
                )
                self._write_chain_event(
                    item,
                    kind="chain-handoff",
                    action_or_upgrade=(
                        f"Admin 超范围转单 Arbiter（handoff_reason="
                        f"{str(getattr(disp, 'handoff_reason', '') or '')[:200]}），"
                        f"Admin 尝试 {attempts}/{admin_quota} 不计失败"
                    ),
                    extra={
                        "handoff_reason": str(getattr(disp, "handoff_reason", "") or ""),
                        # fix-escalation-chain-ledger-closure 3.2：admin 相事件
                        # run_id 落实际 admin run id（现恒空、run id 只在文案
                        # 里）——孤儿看护按 run_id 精确联查的对账前提；arbiter
                        # 相事件取 arbiter_run_id 语义不变。
                        "run_id": str(disp.run_id or ""),
                    },
                )
                item["admin_handoff_reason"] = str(
                    getattr(disp, "handoff_reason", "") or ""
                )
                return trail, "handoff"
            # 越界 choice 复核（task 2.4 防线：prompt 注入白名单之外的产出
            # 拦截）——预算/豁免类人类拍板面 choice 视同超范围转单，不计
            # 失败（与 handoff:arbiter 同口径）。白名单读取失败 fail-open
            # （None=跳过复核，不因注册表故障拦死链上处置）。
            if choice_id:
                allow = self._admin_choice_allowlist(
                    str(item.get("signal_type") or "")
                )
                if allow is not None and choice_id not in allow[0]:
                    # evo-register-warning-stale-triage-bucket 1.2：越界归因
                    # 区分两种空集根因——信号未注册裁决桶（注册缺口，缺桶
                    # 曾使信号在链上全量空转转单）与已注册信号的人类拍板面
                    # 专属越界（权限边界）。文案仅归因修正，拒绝语义不变
                    # （两种形态均不执行、转单 Arbiter、不计失败）。
                    if allow[1]:
                        reason = f"choice 越界（人类拍板面专属）: {choice_id}"
                    else:
                        reason = f"信号未注册裁决桶: {choice_id}"
                    self._log(
                        "info",
                        f"Admin 产出越界 choice 转单 Arbiter（不计失败）: "
                        f"sig={sig} {reason}",
                    )
                    self._write_chain_event(
                        item,
                        kind="chain-handoff",
                        action_or_upgrade=(
                            f"Admin 产出越界 choice（{choice_id}），转单 "
                            f"Arbiter（Admin 尝试 {attempts}/{admin_quota} 不计失败）"
                        ),
                        extra={
                            "handoff_reason": reason[:400],
                            "run_id": str(disp.run_id or ""),
                        },
                    )
                    item["admin_handoff_reason"] = reason
                    return trail, "handoff"
            if disp.success and disp.result in ("resolved", "partially-resolved") and not disp.escalate:
                # 链成功路径 choice 执行（fix-escalation-chain-ledger-closure
                # 2.2，design D3）：越界白名单复核保持先行（上方），closed 出口
                # 在 _close_chain_success 前执行注册表 choice——与人工
                # alert-resolve、直接路径同一执行机器（模块级单源，不复制分
                # 支逻辑）。escalate / handoff 出口不执行 choice（转单/上升
                # 语义，修复责任随件流转）。
                choice_error = self._execute_chain_choice(item, disp)
                if choice_error:
                    # fail-closed（与直接路径同款）：不写 chain-closed、不按
                    # 成功闭环处理——执行错误注入链事件留痕 + 计一次失败，
                    # 该件按链既有失败语义处理（配额未尽回环重派，耗尽转单
                    # Arbiter/上升）。逐动作审计记录已由执行机器落账。
                    attempts = self._quota.count_admin_attempt(sig)
                    self._write_chain_event(
                        item,
                        kind="chain-choice-failed",
                        action_or_upgrade=(
                            f"Admin 处置 choice 执行失败，不伪造闭环: "
                            f"{choice_error[:300]}（Admin 尝试 "
                            f"{attempts}/{admin_quota}）"
                        ),
                        extra={"run_id": str(disp.run_id or "")},
                    )
                    self._log(
                        "warning",
                        f"Admin 处置 choice 执行失败（fail-closed 不伪造闭环）: "
                        f"sig={sig} run={disp.run_id} error={choice_error[:160]}",
                    )
                    continue
                closed = self._close_chain_success(item, disp)
                self._log(
                    "info",
                    f"Admin 处置成功链闭环: sig={sig} run={disp.run_id} "
                    f"unfrozen={closed.get('unfrozen')}",
                )
                return trail, "closed"
            # frozen-terminated 空壳豁免（fix-escalation-chain-watchdog-yield-gaps
            # 1.4）：0 API 轮次 + 终态 frozen-terminated 双条件 → 派发即被 spec
            # 冻结终止的空壳（冻结×派发竞态），视为未尝试不计失败——配额计数
            # 不变，该件按 frozen-arbiter 改道处理（与预检同出口，用户定调
            # 2026-11-05：冻结件由 Arbiter 冻结鉴定接单）。跑过轮次后被冻结
            # 击杀的文件含 assistant 事件 → 不命中仍计失败（防误伤真实失败）。
            if self._frozen_killed_empty_shell(str(disp.run_id or "")):
                self._log(
                    "warning",
                    f"Admin run frozen-terminated 空壳击杀（0 轮，不计失败）: "
                    f"sig={sig} run={disp.run_id}——转 Arbiter 冻结鉴定",
                )
                return trail, "frozen-arbiter"
            # 失败计一次（run 崩溃/超时/终态失败）
            attempts = self._quota.count_admin_attempt(sig)
            self._log(
                "warning",
                f"Admin 处置失败（{attempts}/{admin_quota}）: sig={sig} "
                f"run={disp.run_id} error={str(disp.error or '')[:160]}",
            )
        self._write_chain_event(
            item,
            kind="chain-handoff",
            action_or_upgrade=(
                f"Admin 尝试配额耗尽（{attempts}/{admin_quota}），转单 Arbiter"
                f"（附尝试痕 {len(trail)} 条 run 记录）"
            ),
            extra={"run_id": str(trail[-1]["run_id"] or "") if trail else ""},
        )
        return trail, "exhausted"

    def _execute_chain_choice(self, item: dict, disp) -> str:
        """链 closed 出口的注册表 choice 执行（fix-escalation-chain-ledger-
        closure 2.2，design D3）。返回执行错误文案（""=成功或未尝试，放行闭环）。

        - choice_id 空 → 未尝试（""，无 choice 的处置直接闭环——既有主路径）；
        - 执行器返回 None（无关联 spec 的未尝试形态，与直接路径同款语义）
          → ""，不拦闭环；
        - 执行成功（ok=True）→ 逐动作 DISPOSITION 审计记录落账（signal_rec
          为 None——链件无 store 信号记录，跳过提前收口回写）→ ""；
        - 执行失败/执行器主动跳过（载荷缺失、全局信号 spec_scoped 等
          not-ok 形态）→ 错误文案，调用方 fail-closed（不写 chain-closed、
          计一次失败）。

        执行机器经 ``core.admin_choice_exec`` 模块级单源（与人工
        alert-resolve、admin_monitor 直接路径三处同源，不复制分支逻辑）；
        装配异常（import/store 故障）按执行失败上报——fail-closed 方向，
        不静默放行伪造闭环。
        """
        choice_id = str(getattr(disp, "choice_id", "") or "").strip()
        if not choice_id:
            return ""
        try:
            from core.admin_choice_exec import (
                execute_choice_for_disposition,
                persist_choice_step_records,
            )
            from core.admin_store import AdminStore

            chain_signal = {
                "signal_type": item.get("signal_type"),
                "spec": item.get("spec") or "global",
                "severity": item.get("severity") or "major",
                "description": item.get("description") or "",
            }
            outcome = execute_choice_for_disposition(
                self.project_root, chain_signal, disp, self.logger
            )
            if outcome is None:
                return ""
            persist_choice_step_records(
                AdminStore(self.project_root, self.logger),
                chain_signal,
                None,  # 链件无关联信号记录：跳过提前收口回写
                disp,
                outcome,
                self.logger,
            )
            if outcome.get("ok"):
                self._log(
                    "info",
                    f"链上 choice 执行成功: choice_id={choice_id} "
                    f"spec={item.get('spec') or 'global'} run={disp.run_id}",
                )
                return ""
            return str(outcome.get("error") or "执行失败")
        except Exception as e:
            return f"choice 执行机器异常: {e}"

    def _run_file_has_terminal(self, run_id: str) -> bool:
        """run 产物末行终态判定（链侧只读；文件缺失/读失败按 False）。

        委托 liveness ``_file_tail_is_terminal`` 末行终态原语（与
        admin_monitor._run_file_has_terminal_state 同一底层单源，不复制解析）；
        顶层缺席回退 archive（runs 保留规则归档形态）。
        """
        if not run_id:
            return False
        runs_dir = self.project_root / ".fenix" / "runs"
        path = runs_dir / f"{run_id}.jsonl"
        if not path.is_file():
            path = runs_dir / "archive" / f"{run_id}.jsonl"
        if not path.is_file():
            return False
        try:
            from core.agent_runner.liveness import _file_tail_is_terminal

            return bool(_file_tail_is_terminal(path))
        except Exception:
            return False

    def _active_admin_run_id(self, spec: str) -> str:
        """同 spec **活** admin run 的 run_id（互斥守卫单源归并，fail-open ""）。

        复用 admin_monitor ``_merge_admin_runs`` 单一归并实现（某 admin_run_id
        组 has_pending 且无终结兄弟记录才算在飞——不复制第二份在飞判定）；
        返回首个在飞 run_id 供 deferred 留痕（yield_to=被让行对象标识，看护
        扫描重派据其终态判定回喂时机）。

        run 文件已终态的 pending 组是「已死未终结」残留（链路径派发的 run 不
        落 final 记录，死后 pending 由孤儿看护收尾）——不占互斥面（让行对象
        语义=SPEC 场景「manual-intervention 等非链成员通道**在飞**件」）：
        不排除则链头第二次尝试会被自己前次死 run 的 pending 永久拦住（自证
        在飞死锁，配额 2 次语义与看护重派回喂双双失效）。无在飞/判定异常
        （fail-open 放行）/spec 空（daemon 级无互斥面）返回 ""。
        """
        if not spec or spec == "global":
            return ""
        try:
            from core.admin_monitor import _merge_admin_runs
            from core.admin_store import AdminStore

            store = AdminStore(self.project_root, self.logger)
            by_run = _merge_admin_runs(store.read_all(), spec=spec)
            for rid, info in by_run.items():
                if not (info["has_pending"] and not info["final"]):
                    continue
                if self._run_file_has_terminal(str(rid)):
                    continue  # 已死未终结残留：不占互斥面
                return str(rid)
            return ""
        except Exception as e:
            self._log("warning", f"Admin 在飞互斥判定异常（按无在飞放行）: {e}")
            return ""

    def _spec_frozen(self, spec: str) -> bool:
        """spec 冻结态判定（fix-escalation-chain-watchdog-yield-gaps 1.3）。

        走既有 ``_resolve_state_machine`` 通路（与 _process observe_spec_status /
        _close_chain_success 同源），按模块级 ``_frozen_state`` 双判据判定
        （frozen 结构化键 OR legacy 文本契约，对齐 engine._frozen_state 单源——
        item a2a461c051d1 前只查 frozen 键，legacy 冻结存量被判未冻结漏判放行）。
        fail-open False（状态机缺席/读取异常按未冻结放行——链可用性优先，
        误放行由 1.4 空壳豁免兜底）。
        """
        if not spec or spec == "global":
            return False
        sm = self._resolve_state_machine()
        if sm is None:
            return False
        try:
            entry = (sm.read_all() or {}).get(spec) or {}
            return _frozen_state(entry)
        except Exception:
            return False

    def _frozen_killed_empty_shell(self, run_id: str) -> bool:
        """frozen-terminated 空壳击杀判定（fix-escalation-chain-watchdog-yield-gaps 1.4）。

        双条件：① run 文件全文零 assistant 事件（0 API 轮次）；② 末行终态
        事件 type=frozen-terminated（冻结终止专属终态，add-freeze-stop-inflight-
        agents 落盘口径）。命中 = 派发即被 spec 冻结终止的空壳（竞态烧配额
        首例形态）。遇首个 assistant 事件提前返回 False（跑过轮次后被冻结
        击杀仍计失败——防误伤）；读失败/文件缺失 → False（保守计失败，宁多
        计不漏计）。
        """
        if not run_id:
            return False
        runs_dir = self.project_root / ".fenix" / "runs"
        path = runs_dir / f"{run_id}.jsonl"
        if not path.is_file():
            path = runs_dir / "archive" / f"{run_id}.jsonl"
        if not path.is_file():
            return False
        last = None
        try:
            with path.open("r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        entry = json.loads(line)
                    # RecursionError：深嵌套（数千层）合法字节序列使 json.loads
                    # 递归越栈，口径对齐本文件 load_chain_state 读侧（item
                    # 2393ddc374d4）——穿透会中断收尾，违背上方 docstring
                    # 「读失败/损坏 → False（宁多计不漏计）」契约。
                    except (json.JSONDecodeError, RecursionError):
                        continue
                    if not isinstance(entry, dict):
                        continue
                    if entry.get("type") == "assistant":
                        return False  # 有 API 轮次：不豁免
                    last = entry
        except OSError:
            return False
        return isinstance(last, dict) and last.get("type") == "frozen-terminated"

    def _deferred_signal_snapshot(self, item: dict) -> dict:
        """deferred 留痕的信号详情快照（重派时还原 submit_entry 入参）。

        签名与粒度一并快照——重派是链内转单边的恢复动作（防自环不变），
        MUST NOT 作为新信号重新计签；submit_entry 按同输入重算签名，与留痕
        原签名一致（同 spec/signal_type/payload → 同签名，dedup 语义成立）。
        """
        return {
            "spec": str(item.get("spec") or ""),
            "signal_type": str(item.get("signal_type") or ""),
            "severity": str(item.get("severity") or "major"),
            "description": str(item.get("description") or ""),
            "evidence": str(item.get("evidence") or ""),
            "recommended_action": str(item.get("recommended_action") or ""),
            "trigger": dict(item.get("trigger") or {}),
            "payload": dict(item.get("payload") or {}),
            "source": str(item.get("source") or ""),
            "signature": str(item.get("signature") or ""),
            "granularity": str(item.get("granularity") or ""),
        }

    def deferred_in_flight(self) -> list:
        """deferred 让行条目投影（代理 quota 单源；monitor 扫描重派消费）。"""
        return self._quota.deferred_in_flight()

    def clear_in_flight(self, chain_id: str) -> None:
        """在办登记清除（代理 quota 单源；monitor 信号收口清理消费）。"""
        self._quota.clear_in_flight(chain_id)

    def resubmit_deferred(self, entry: dict) -> str:
        """deferred 条目重派（看护扫描消费；fix-escalation-chain-watchdog-yield-gaps 2.3）。

        走 :meth:`submit_entry` 既有单飞/互斥守卫（MUST NOT 绕过——重派风暴
        由同签名 dedup 天然限流）；重派件重新经历链头全流程（配额复位/预检/
        互斥守卫），防自环规则不变：恢复动作不作为新信号重新计签。返回
        submit_entry 处置字；``"queued"/"deduped"`` 时清除该 deferred 条目
        （deduped=同签名已在飞/排队，留痕冗余）；blacklisted/disabled/队列满
        异常保留条目待下轮重试。旧形态条目（无信号快照，daemon 滚动窗口混合
        形态）无法还原入参：按收口清理（防永久滞留，信号复发自会重新入链）。
        """
        snap = dict(entry.get("item_signal") or {})
        if not snap or not str(snap.get("signal_type") or ""):
            self._quota.clear_in_flight(str(entry.get("chain_id") or ""))
            return "stale-cleared"
        try:
            disposition = self.submit_entry(
                spec=str(snap.get("spec") or ""),
                signal_type=str(snap.get("signal_type") or ""),
                severity=str(snap.get("severity") or "major"),
                description=str(snap.get("description") or ""),
                evidence=str(snap.get("evidence") or ""),
                recommended_action=str(snap.get("recommended_action") or ""),
                trigger=dict(snap.get("trigger") or {}),
                payload=dict(snap.get("payload") or {}),
                source=f"chain-deferred-resume:{snap.get('source') or ''}",
            )
        except RuntimeError as e:
            # 队列满：留条目待下轮重试（不吞 conflict——日志留痕）
            self._log("warning", f"deferred 重派登记失败（队列满，留痕待下轮）: {e}")
            return "queue-full"
        if disposition in ("queued", "deduped"):
            self._quota.clear_in_flight(str(entry.get("chain_id") or ""))
        return disposition

    def chain_traces(self, sig: str) -> dict:
        """链痕只读聚合（fix-escalation-chain-watchdog-yield-gaps 1.1；design D1）。

        看护抑制与重派判定共用查询口：输入签名，输出三态——

        - ``in_flight``：in_flight 区同签名在办条目（phase=admin/arbiter，
          deferred 不算在办——它是「等唤醒」态，另列 deferred）；
        - ``deferred``：同签名 deferred 让行条目列表；
        - ``arbiter_active``：arbiter 单飞队列同签名在飞（经 lane.snapshot()
          既有注册只读访问，不新建注册表）。

        链状态文件缺失/损坏按零命中降级（load_chain_state fail-open，对齐
        看护既有链缺席口径）；arbiter 车道读取异常按 False 降级。
        """
        state = load_chain_state(self.project_root, self.logger)
        in_flight = False
        deferred: List[dict] = []
        for x in state["in_flight"]:
            if str(x.get("signature") or "") != sig:
                continue
            if entry_phase(x) == "deferred":
                deferred.append(dict(x))
            else:
                in_flight = True
        arbiter_active = False
        try:
            from core.pm_engine.arbiter import get_lane

            lane = get_lane(self.project_root, self.logger)
            if lane is not None:
                arbiter_active = sig in set(
                    lane.snapshot().get("active_signatures") or []
                )
        except Exception:
            arbiter_active = False
        return {
            "in_flight": in_flight,
            "deferred": deferred,
            "arbiter_active": arbiter_active,
        }

    def chain_events_for_run(self, run_id: str) -> List[dict]:
        """按 admin run id 联查链事件（fix-escalation-chain-ledger-closure 3.3，
        design D5 只读聚合查询口）。

        孤儿看护 chain-closed 对账兜底的联查入口：输入 admin run id，输出该
        run 关联的 admin 相链事件列表（kind∈{chain-closed, chain-handoff} 且
        ``run_id`` 字段等于该 run id——3.2 写侧结构化字段单源）。monitor 不直
        读台账内部结构（数据属主封装，对齐 chain_traces 决策）；arbiter 相
        事件（run_id=arbiter run）与本查询无关，不命中。

        台账缺失/损坏/查询异常一律按零命中返回（fail-open——对齐链痕抑制
        既有降级口径，宁多告警不漏告警：兜底查询故障不能让孤儿升级静默）。
        """
        if not run_id:
            return []
        try:
            from core.pm_engine.arbiter import load_arbiter_ledger

            rid = str(run_id)
            return [
                rec
                for rec in load_arbiter_ledger(self.project_root)
                if str(rec.get("kind") or "") in ("chain-closed", "chain-handoff")
                and str(rec.get("run_id") or "") == rid
            ]
        except Exception as e:
            self._log("warning", f"链事件按 run 联查异常（按零命中放行）: {e}")
            return []

    def _admin_choice_allowlist(self, signal_type: str):
        """链上 Admin 拍板面白名单（task 2.4 单源；失败返回 None 跳过复核）。

        evo-register-warning-stale-triage-bucket 1.2：返回 (id 集, 是否已注册)
        二元组——「signal_type 未注册裁决桶」与「已注册但选项被人类专属排除
        集全部过滤」都产生空集，但根因不同：前者是注册缺口（缺桶信号本就无
        合法拍板面），后者是权限边界。越界归因文案据此区分（调用点），
        拒绝与放行语义不变：两种空集下 choice_id 一律越界转单，不因归因
        修正而放行。"""
        try:
            from core.dashboard.data.adjudication_choices import (
                choices_for_admin_chain, is_adjudicable,
            )

            return (
                {
                    str(choice.get("id") or "")
                    for choice in choices_for_admin_chain(signal_type)
                },
                is_adjudicable(signal_type),
            )
        except Exception as e:
            self._log("warning", f"链上 Admin 拍板面白名单读取失败（跳过复核）: {e}")
            return None

    def _dispatch_admin(self, item: dict):
        """派发一次 Administrator 处置 run（同步；产物经 AdminDisposition）。"""
        from core.agent_runner.maintenance_runs import run_administrator

        runner = self._resolve_runner()
        # 拍板面读取与 _admin_choice_allowlist 同款 try/except fail-open 口径
        # （item e443c1914069）：dashboard 模块加载故障不使派发路径抛异常被
        # worker 兜底成 chain-error——按空拍板面继续派发（choices_for_admin_chain
        # 对未注册信号本就返回空元组，prompt_builder 对空拍板面按「处置面不受限」
        # 分支渲染），同一模块在同一文件内失败语义一致。
        try:
            from core.dashboard.data.adjudication_choices import (
                choices_for_admin_chain,
            )

            chain_choices = choices_for_admin_chain(
                str(item.get("signal_type") or "")
            )
        except Exception as e:
            self._log(
                "warning",
                f"链上 Admin 拍板面读取失败（按空拍板面继续派发）: {e}",
            )
            chain_choices = ()

        admin_signal = {
            "signal_type": item.get("signal_type"),
            "spec": item.get("spec") or "global",
            "severity": item.get("severity") or "major",
            "description": item.get("description") or "",
            "evidence": item.get("evidence") or "",
            "recommended_action": item.get("recommended_action") or "",
            # 链上上下文（prompt_builder 注入消费）：链标识 + 环境运维拍板面
            # choices 子集（task 2.4——预算/豁免类不在 Admin 拍板面）
            "chain_id": item.get("chain_id") or "",
            "chain_level": "admin",
            "chain_choices": chain_choices,
        }
        return run_administrator(runner, admin_signal)

    def _close_chain_success(self, item: dict, disp) -> dict:
        """链内一级处置成功的闭环 side-effects（task 2.3）：

        - 显式 status 解冻（disp.status_after 合法且 spec 冻结时；
          拒绝 parse 兜底——缺显式 status 留冻结待人工，与 Arbiter 同型纪律）；
        - 收口在队上升件（task 4.1：链上任一级后续成功闭环时自动收口）；
        - 链事件台账留痕。
        """
        spec = str(item.get("spec") or "")
        side: Dict[str, Any] = {"unfrozen": False, "closed_escalations": 0}
        status_after = str(getattr(disp, "status_after", "") or "").strip()
        sm = self._resolve_state_machine()
        if sm is not None and spec and spec != "global":
            try:
                from core.state_machine import SpecStatus

                entry = (sm.read_all() or {}).get(spec) or {}
                # _frozen_state 双判据（item a2a461c051d1）：legacy 文本冻结件
                # 处置成功同进解冻分支，不再保守留冻结待人工。
                if _frozen_state(entry):
                    if status_after and status_after in SpecStatus.ALL:
                        side["unfrozen"] = bool(sm.unfreeze_spec(spec, status=status_after))
                        side["unfreeze_status"] = status_after if side["unfrozen"] else None
                    else:
                        side["unfreeze_error"] = (
                            "处置记录未给合法显式 status（拒绝 parse 兜底，留冻结待人工）"
                        )
                        self._log(
                            "warning",
                            f"Admin 处置成功但缺显式 status_after，留冻结待人工: {spec}",
                        )
            except Exception as e:
                side["unfreeze_error"] = f"解冻执行异常: {e}"
                self._log("error", f"Admin 处置解冻异常 spec={spec}: {e}")
        # evo-env-fix-reverify-linkage 1.1：环境阻塞族处置闭环接续复位。
        # 三重前提（design ①）：信号属自动复位集合（env 阻塞族 + blocked_stuck，
        # 单源 admin_monitor.DISPOSITION_AUTO_RESET_SIGNAL_TYPES）∧ spec 具体
        # 且处于 blocked ∧ 处置结果已修复语义（closed 出口前置已保证，此处
        # 兜底）。frozen spec 的既有解冻语义已在上方完成（unfreeze 路径不叠
        # 加复位——目标态由处置显式 status_after 决定，既有行为不变）；本段
        # 只接续「处置成功闭环后 blocked 悬置无组件迁移」缺口，在飞互斥命中
        # 时登记待重评标记（1.2 同款通道）交巡检消费，闭环本身不受阻。
        if not side.get("unfrozen") and getattr(disp, "result", None) in (
            "resolved", "partially-resolved",
        ):
            try:
                side["env_reverify"] = self._reverify_after_env_fix_close(
                    item, disp
                )
            except Exception as e:
                side["env_reverify_error"] = str(e)[:300]
                self._log(
                    "warning",
                    f"链上闭环接续复位异常（闭环不受阻）: "
                    f"sig={item.get('signature')} {e}",
                )
        # 收口在队上升件（本签名此前升级到人工队列的件随链成功自动闭环）
        side["closed_escalations"] = self._close_escalations_for_signature(item)
        env_side = side.get("env_reverify")
        env_note = ""
        if isinstance(env_side, dict):
            if env_side.get("migrated"):
                env_note = f"，接续复位→{env_side['migrated']}（重验派发）"
            elif env_side.get("deferred"):
                env_note = "，复位待重评已登记（处置在飞互斥，巡检消费）"
        self._write_chain_event(
            item,
            kind="chain-closed",
            action_or_upgrade=(
                f"Admin 处置成功链闭环（run={disp.run_id}，result={disp.result}）"
                + (f"，解冻→{side['unfreeze_status']}" if side.get("unfrozen") else "")
                + env_note
                + (f"，收口上升件 {side['closed_escalations']} 条" if side["closed_escalations"] else "")
            ),
            extra={
                "status_after": status_after,
                # fix-escalation-chain-ledger-closure 3.2：admin 相 chain-closed
                # 事件 run_id 落实际 admin run id（看护 chain-closed 对账兜底
                # 3.3 的联查前提）。
                "run_id": str(disp.run_id or ""),
            },
        )
        return side

    def _reverify_after_env_fix_close(self, item: dict, disp) -> dict:
        """环境阻塞族处置链闭环接续复位（evo-env-fix-reverify-linkage 1.1）。

        与 admin_monitor 处置收尾直通道等价：branch 已合并 →
        transition_gate(testing) + 清 error + verifier 入队；否则 → ready
        重实现。迁移执行体单源 ``admin_monitor.execute_env_blocked_reset``
        （禁复制第二份迁移分支）。在飞互斥命中时登记待重评标记（1.2 同款
        通道），互斥解除后的下一巡检周期由 admin_monitor 巡检消费完成迁移。
        复位落地后写回执句柄（2.1 chain-closed 写点）交巡检核验。

        返回 side 字典：``migrated``（迁移目标态）/ ``deferred``（互斥留待
        重评）/ ``skipped``（前提不成立及原因）三态互斥。
        """
        side: Dict[str, Any] = {}
        # 懒导入（admin_monitor 与本模块双向既有懒引用先例 :1500，无环）。
        from core.admin_monitor import (
            DISPOSITION_AUTO_RESET_SIGNAL_TYPES,
            _spec_has_active_admin_run,
            execute_env_blocked_reset,
            record_env_fix_receipt,
            register_env_fix_reverify_recheck,
        )
        from core.admin_store import AdminStore

        signal_type = str(item.get("signal_type") or "")
        if signal_type not in DISPOSITION_AUTO_RESET_SIGNAL_TYPES:
            side["skipped"] = "信号不属环境阻塞自动复位集合"
            return side
        spec = str(item.get("spec") or "")
        if not spec or spec == "global":
            side["skipped"] = "无具体 spec"
            return side
        sm = self._resolve_state_machine()
        if sm is None or not hasattr(sm, "read_one"):
            side["skipped"] = "状态机不可用"
            return side
        entry = sm.read_one(spec)
        if not isinstance(entry, dict) or entry.get("status") != "blocked":
            side["skipped"] = "spec 不处于 blocked（既有行为不变）"
            return side
        from core.pm_engine.verification.branch_guard import (
            resolve_env_blocked_reset_path,
        )

        reset_path = resolve_env_blocked_reset_path(entry, self.project_root)
        if reset_path is None:
            side["skipped"] = "复位路径不可判（人工冻结等守卫）"
            return side
        # 在飞互斥（fix-recovery-path-blockers D2 同款口径）：同 spec 任意
        # signal_type 在飞/待派发 admin 处置时，本复位与之互相踩踏——登记
        # 待重评标记交下一巡检周期消费（1.2），本闭环不迁移不写额外状态。
        if _spec_has_active_admin_run(
            AdminStore(self.project_root, self.logger), spec
        ):
            register_env_fix_reverify_recheck(
                self.project_root, spec,
                signal_type=signal_type, source="chain-closed",
                run_id=str(getattr(disp, "run_id", "") or ""),
                logger=self.logger,
            )
            side["deferred"] = "处置在飞互斥（待重评标记已登记，巡检消费）"
            return side
        summary = execute_env_blocked_reset(
            spec, reset_path, spec_entry=entry, sm=sm,
            pm_engine=self._resolve_pm(), project_root=self.project_root,
            logger=self.logger,
        )
        side["migrated"] = reset_path
        side["summary"] = summary
        # 回执句柄（2.1 chain-closed 写点）：预期终态 + 预期 run 类型 +
        # 判定窗，由 admin_monitor 巡检核验落地；写入失败不阻塞闭环结果。
        try:
            record_env_fix_receipt(
                self.project_root, spec,
                expected_status=(
                    "testing" if reset_path == "testing" else "ready"
                ),
                expected_run_type=(
                    "verify" if reset_path == "testing" else "impl"
                ),
                run_id=str(getattr(disp, "run_id", "") or ""),
                signal_type=signal_type, source="chain-closed",
            )
        except Exception as e:
            self._log("warning", f"链上复位回执句柄写入失败: {e}")
        self._log(
            "info",
            f"链上闭环接续复位: spec={spec} → {reset_path}（{summary}；"
            f"sig={item.get('signature')}）",
        )
        return side

    def _close_escalations_for_signature(self, item: dict) -> int:
        try:
            from core.admin_store import AdminStore

            store = AdminStore(self.project_root, self.logger)
            return store.close_escalations_by_chain(
                signature=str(item.get("signature") or ""),
                resolve_note="处置链闭环自动收口",
            )
        except Exception as e:
            self._log("warning", f"上升件链上收口失败（fail-open）: {e}")
            return 0

    # ── Arbiter 级（task 3.x：复用车道调查机器，链同步驱动）─────────

    def _run_arbiter_phase(self, item: dict, admin_trail: List[dict], quota_cfg: dict) -> str:
        """链第二级 Arbiter。返回终态：closed / 其余（上升）。

        失败双轨（task 3.4）：车道自判失败/run 崩溃沿既有死人开关骨架重试
        （连败达 max_consecutive_failures 转 dead-man），链在 failed 期间
        循环重派（bounded by 车道内部计数），终点（escalated/dead-man/
        重试耗尽）交回链终点上升。
        """
        from core.pm_engine.arbiter import get_lane

        lane = get_lane(self.project_root, self.logger)
        if lane is None:
            item["endpoint_reason"] = "Arbiter 车道不可用（未装配）"
            item["endpoint_kind"] = "arbiter-unavailable"
            return "escalated"
        trigger = dict(item)
        trigger["admin_trail"] = admin_trail
        trigger["admin_handoff_reason"] = str(item.get("admin_handoff_reason") or "")
        trigger["source"] = f"chain-handoff:{item.get('source') or ''}"
        # 链台账回链收集器（item aa9e4cb73801）：契约要求链传入
        # _chain_ledger_ids 列表（arbiter.process_chain_handoff docstring），
        # _write_ledger 只在键已存在且为 list 时 append、不自行建键——链侧
        # 不初始化则回填恒缺席，链终点上升件的 arbiter_ledger_ids 关联键
        # 确定性为空（人工无法从上升件直达每段调查台账）。
        trigger.setdefault("_chain_ledger_ids", [])
        # 连败上限读取守卫（item abebded37c0c，对齐 quota_config →
        # get_chain_config 的 _normalize_int_value 正整数归一口径）：
        # try int() 失败回退单源缺省常量并 WARNING 留痕——非数字脏值不再沿
        # _process 上抛被 worker 兜底为 chain-error（该件既不重派也不走
        # _endpoint_escalate 人工终点上升，升级信号仅剩台账痕迹）；显式 0
        # 不作为合法配置，0/负值同按非法配置回退缺省（原 `or 2` 的 falsy
        # 兜底会静默把显式 0 吞成缺省，此处把该语义显式化并留痕）。
        from core.config import ConfigLoader

        raw_max_fail = lane.config().get("max_consecutive_failures")
        try:
            max_fail = int(raw_max_fail)
        except (TypeError, ValueError):
            max_fail = 0
        if max_fail <= 0:
            self._log(
                "warning",
                f"arbiter.max_consecutive_failures 配置非法（须正整数，显式 0 "
                f"不作为合法配置），回退缺省 "
                f"{ConfigLoader.ARBITER_MAX_CONSECUTIVE_FAILURES_DEFAULT}: "
                f"{raw_max_fail!r}",
            )
            max_fail = ConfigLoader.ARBITER_MAX_CONSECUTIVE_FAILURES_DEFAULT
        outcome = "failed"
        for _ in range(max(1, max_fail)):
            try:
                outcome = lane.process_chain_handoff(trigger)
            except Exception as e:
                self._log("error", f"Arbiter 级处理异常: {e}")
                outcome = "failed"
            if outcome != "failed":
                break
        if outcome == "resolved":
            # Arbiter 拍板成功：闭环 + 收口上升件
            # run 关联键回填（item ccbfaaae29fe）：resolved 分支提前 return，
            # 不经过下方非 resolved 落回路径的 arbiter_run_id 回填，chain-closed
            # 台账事件的 run_id（_write_chain_event 取 item.arbiter_run_id）
            # 会恒为空串、按 run 联查缺关联键——写事件前与落回路径同口径回填。
            item["arbiter_run_id"] = str(trigger.get("_chain_run_id") or "")
            side_unfrozen = bool(trigger.get("_chain_unfrozen"))
            closed = self._close_escalations_for_signature(item)
            self._write_chain_event(
                item,
                kind="chain-closed",
                action_or_upgrade=(
                    f"Arbiter 拍板成功链闭环（run={trigger.get('_chain_run_id')}）"
                    + ("，冻结态显式解冻后闭环" if side_unfrozen else "")
                    + (f"，收口上升件 {closed} 条" if closed else "")
                ),
            )
            self._log("info", f"Arbiter 拍板链闭环: sig={item.get('signature')}")
            return "closed"
        # 兜底链次级消费 _chain_failure_reason（item 010badd65f04）：infra-failed
        # 两路径（派发前置探针拦截 / _on_infra_failed）只回填该工作字段、不写
        # _chain_endpoint_reason，此前在此退化成通用文案，chain-infra-deferred
        # 让行留痕的「失败原因」丢失真实拦截/故障信息。escalated/dead-man 路径
        # _chain_endpoint_reason 恒先命中，语义不变。
        item["endpoint_reason"] = str(
            trigger.get("_chain_endpoint_reason")
            or trigger.get("_chain_failure_reason")
            or "Arbiter 处置失败"
        )
        item["endpoint_kind"] = str(
            trigger.get("_chain_endpoint_kind")
            or ("arbiter-dead-man" if outcome == "dead-man" else "arbiter-escalated")
        )
        item["arbiter_ledger_ids"] = list(trigger.get("_chain_ledger_ids") or [])
        item["arbiter_run_id"] = str(trigger.get("_chain_run_id") or "")
        return outcome

    # ── 链终点上升件（task 1.3：唯一人工落盘路径）───────────────────

    def _endpoint_escalate(
        self,
        item: dict,
        *,
        reason: str,
        endpoint_kind: str,
        admin_trail: Optional[List[dict]] = None,
    ):
        """链终点：经 family 咽喉写入上升件（附全链痕迹，防自环不再入链）；
        pm 门面缺席时降级直写 AdminStore（:meth:`_fallback_write_escalation`）。"""
        chain_context = {
            "chain_id": item.get("chain_id") or "",
            "signature": item.get("signature") or "",
            "granularity": item.get("granularity") or "",
            "endpoint_kind": endpoint_kind,
            "endpoint_reason": reason[:500],
            "admin_attempts_used": self._quota.admin_attempts(
                str(item.get("signature") or "")
            ),
            "arbiter_rulings": self._quota.arbiter_rulings(
                str(item.get("signature") or "")
            ),
            "admin_trail": list(admin_trail or []),
            "handoff_reason": str(item.get("admin_handoff_reason") or "")[:400],
            "arbiter_run_id": str(item.get("arbiter_run_id") or ""),
            "arbiter_ledger_ids": list(item.get("arbiter_ledger_ids") or []),
        }
        pm = self._resolve_pm()
        if pm is None:
            # 降级兜底（code-review item 7fad88606255）：pm 门面缺席（engine.py
            # 装配块异常降级跳过 get_chain(pm=self) 注入，或链件经 arbiter
            # freeze hook / admin_monitor resubmit 等不传 pm 的 get_chain 入口
            # 入链）时 _send_human_escalation_alert 通道不可达——仅记滚动日志
            # 即丢弃等于上升件蒸发（人工队列与链状态文件双双零留痕）。降级
            # 直写 AdminStore 上升件（附全链痕迹），写入失败再落台账事件留痕。
            self._log(
                "error",
                f"链终点上升件 pm 门面缺席（降级直写 AdminStore）: "
                f"sig={item.get('signature')} reason={reason}",
            )
            self._fallback_write_escalation(
                item, chain_context, reason=reason, endpoint_kind=endpoint_kind
            )
            return
        try:
            landed = pm._send_human_escalation_alert(
                str(item.get("spec") or ""),
                str(item.get("signal_type") or ""),
                str(item.get("severity") or "major"),
                str(item.get("description") or ""),
                str(item.get("evidence") or ""),
                str(item.get("recommended_action") or ""),
                trigger=item.get("trigger") or None,
                chain_context=chain_context,
            )
        except Exception as e:
            # 台账留痕纪律（对齐 _fallback_write_escalation）：链终点写入失败
            # 不停留在滚动日志——落 chain-escalated 台账事件注明未落人工队列
            self._log("error", f"链终点上升件写入异常: {e}")
            self._write_chain_event(
                item,
                kind="chain-escalated",
                action_or_upgrade=(
                    f"链终点上升件写入异常（family 咽喉，未落人工队列）: "
                    f"{reason[:300]}"
                ),
                extra={"endpoint_kind": endpoint_kind, "error": str(e)[:400]},
            )
            return
        if landed:
            self._write_chain_event(
                item,
                kind="chain-escalated",
                action_or_upgrade=f"链终点上升人工（{endpoint_kind}）: {reason[:300]}",
                extra={"chain_id": chain_context["chain_id"]},
            )
            return
        # store 拒写（family 咽喉 append 返回 None，code-review item
        # 1666ff7c7329）：人工队列实际零落盘——台账 MUST NOT 报「已上升人工」
        # 假成功，对齐 _fallback_write_escalation 与上方 except 分支的
        # 「未落人工队列」既有措辞
        self._log("error", "链终点上升件写入失败（store 拒写，未落人工队列）")
        self._write_chain_event(
            item,
            kind="chain-escalated",
            action_or_upgrade=(
                f"链终点上升件写入失败（family 咽喉 store 拒写，未落人工队列）: "
                f"{reason[:300]}"
            ),
            extra={
                "endpoint_kind": endpoint_kind,
                "chain_id": chain_context["chain_id"],
            },
        )

    def _fallback_write_escalation(
        self, item: dict, chain_context: dict, *, reason: str, endpoint_kind: str
    ) -> bool:
        """pm 门面缺席的上升件降级直写（code-review item 7fad88606255）。

        落盘形态对齐 family._send_human_escalation_alert 写入分支（kind/
        trigger/chain 全链关联键/choices 快照/降噪分级 handled）；缺省面：
        narrative 补叙与 arbiter 改道判定依赖 pm 门面与链面，降级态不可达，
        且本件已是链终点（防自环——MUST NOT 再入链）。append 拒写或异常时
        落 chain-escalated 台账事件留痕（叙事文本注明未落人工队列），链终点
        失败不停留在滚动日志。返回 True=上升件已落人工队列。
        """
        try:
            from core.admin_store import (
                ESCALATION,
                AdminStore,
                severity_needs_human,
            )
            from core.alert_lifecycle import build_trigger

            signal_type = str(item.get("signal_type") or "")
            severity = str(item.get("severity") or "major")
            spec = str(item.get("spec") or "")
            trigger = item.get("trigger") or build_trigger(signal_type, spec)
            entry = {
                "kind": ESCALATION,
                "signal_type": signal_type,
                "spec": spec,
                "severity": severity,
                "description": str(item.get("description") or ""),
                "evidence": str(item.get("evidence") or ""),
                "recommended_action": str(item.get("recommended_action") or ""),
                # 全链痕迹（上升件必附）：Admin 尝试痕、Arbiter 台账回链、
                # 链 run_id 关联键、配额水位与终点归因——人工读件即可还原
                # 全链处置史；chain.signature 关联键同时是链闭环自动收口的
                # 联查前提。
                "chain": dict(chain_context),
            }
            if trigger:
                entry["trigger"] = trigger
            try:
                from core.dashboard.data.adjudication_choices import choices_for

                choices = choices_for(signal_type)
                if choices:
                    entry["choices"] = list(choices)
            except Exception as e:
                self._log(
                    "warning",
                    f"上升件 choices 快照失败（降级直写缺 choices 落盘）: {e}",
                )
            store = AdminStore(self.project_root, self.logger)
            rec = store.append(entry)
            if rec is None:
                # store 拒写（损坏留底下限保护，item 2570ca391771 契约）：
                # 记录未落盘，落台账事件留痕后按失败返回
                self._log(
                    "error",
                    "链终点上升件降级直写失败（store 拒写，未落人工队列）",
                )
                self._write_chain_event(
                    item,
                    kind="chain-escalated",
                    action_or_upgrade=(
                        f"链终点上升件降级直写失败（pm 门面缺席 ∧ store 拒写，"
                        f"未落人工队列）: {reason[:300]}"
                    ),
                    extra={"endpoint_kind": endpoint_kind},
                )
                return False
            if not severity_needs_human(severity):
                # 降噪分级同型：warning/minor 写入即 handled，不进待处理队列
                try:
                    store.mark_handled(rec["id"])
                except Exception as e:
                    self._log(
                        "warning",
                        f"降噪 handled 标记写入失败（告警已落盘）: {rec['id']}: {e}",
                    )
            self._write_chain_event(
                item,
                kind="chain-escalated",
                action_or_upgrade=(
                    f"链终点上升人工（{endpoint_kind}，pm 门面缺席降级直写）: "
                    f"{reason[:300]}"
                ),
                extra={"chain_id": chain_context["chain_id"]},
            )
            self._log(
                "warning",
                f"链终点上升件已降级直写人工队列（pm 门面缺席）: "
                f"sig={item.get('signature')} id={rec['id']}",
            )
            return True
        except Exception as e:
            self._log("error", f"链终点上升件降级直写异常（台账留痕）: {e}")
            self._write_chain_event(
                item,
                kind="chain-escalated",
                action_or_upgrade=(
                    f"链终点上升件降级直写异常（pm 门面缺席，未落人工队列）: "
                    f"{reason[:300]}"
                ),
                extra={"endpoint_kind": endpoint_kind, "error": str(e)[:400]},
            )
            return False

    def _resolve_pm(self):
        """pm 门面回引（链终点上升件经 family 咽喉落盘；咽喉调用点惰性补）。"""
        return self._pm_ref

    def set_pm(self, pm):
        self._pm_ref = pm

    # ── 判定助手 ────────────────────────────────────────────────────

    def _deadmanned(self, sig: str) -> bool:
        """dead-man 永久例外判定（台账 kind=dead-man 单源，跨重启有效）。

        经 signature 索引缓存查询（item 3d7a0694eb87：首链件加载构建 dict，
        台账 mtime 失效）——不再逐链件全量线性扫描台账；读失败/台账缺席
        按空索引放行（= 非 dead-man），fail-open 口径不变。
        """
        return bool(_deadman_signature_index(self.project_root).get(sig))

    def _write_chain_event(
        self, item: dict, *, kind: str, action_or_upgrade: str, extra: Optional[dict] = None
    ):
        """链事件落 arbiter 台账（时间轴/处置链视图联查单源；五段齐全）。"""
        try:
            from core.pm_engine.arbiter import arbiter_ledger_path

            entry = {
                "id": f"chain-ev-{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}",
                "created": _utcnow_iso(),
                "kind": kind,
                "spec": item.get("spec"),
                "signal_type": item.get("signal_type"),
                "signature": item.get("signature"),
                "chain_id": item.get("chain_id") or "",
                "run_id": item.get("arbiter_run_id") or "",
                # 五段结构（对齐 LEDGER_SEGMENT_KEYS；链事件以触发现场补位）
                "scene_snapshot": str(item.get("description") or "")[:4000]
                or f"链事件现场（source={item.get('source')}）",
                "forensic_timeline": [
                    {
                        "at": item.get("enqueued_at"),
                        "event": f"信号入链（source={item.get('source')}）",
                    },
                    {"at": _utcnow_iso(), "event": kind},
                ],
                "root_cause": (
                    f"granularity={item.get('granularity')}；"
                    f"signature={item.get('signature')}"
                ),
                "action_or_upgrade": action_or_upgrade[:4000],
                "evidence_refs": [str(item.get("evidence"))] if item.get("evidence") else [],
                "budget": {},
                "failure_reason": "",
            }
            if extra:
                entry.update(extra)
            path = arbiter_ledger_path(self.project_root)
            path.parent.mkdir(parents=True, exist_ok=True)
            from core.agent_runner.run_files import append_run_line

            append_run_line(path, entry)
        except Exception as e:
            self._log("warning", f"链事件台账写入失败（fail-open）: {e}")

    # ── 兜底看护消费点（admin_monitor 周期巡检调用）─────────────────

    def reap_stale_inflight(self) -> int:
        """清除超时在办登记（chain worker 死亡残留；返回清除条数）。

        看护语义（design 决策 1）：pending 超时升级由既有 admin_monitor
        孤儿接管路径承载（链派发的 admin run 沿用 pending disposition 落盘），
        本方法只回收状态文件内的登记残留并告警留痕。
        """
        stale = self._quota.stale_in_flight()
        if not stale:
            return 0

        # item a5cceb2972e1：时间字段全部不可解析的条目只作残留呈报
        # （看板排除集消费 stale_in_flight 的入选结果），不做物理清除——
        # 直接清除会让 deferred 让行条目的重派锚点丢失、该件不再被看护
        # 重派，且触发「被截件的警告」误报。started_at 脏值时以
        # ``deferred_at`` 兜底计龄（让行时刻晚于 started_at，按它判超时
        # 更保守）；两者都不可解析才保守保留并 WARNING 留痕，待状态文件
        # 修复后恢复正常超时语义。
        droppable = []
        for item in stale:
            started_idle = _days_since(str(item.get("started_at") or ""))
            if started_idle is None:
                # started_at 脏值：以 deferred_at 兜底计龄并补一次阈值判定
                # （item a43821b270ae）。stale_in_flight 对 started_at 不可解析
                # 的条目恒选入 stale 集合（读侧「不可证实在办→入选」，与看板
                # 排除集共用入选结果），本物理清除点若不重新判阈值，deferred
                # 让行发生未达 CHAIN_INFLIGHT_STALE_S 的条目也会被立即清除
                # ——重派锚点（item_signal 快照）过早丢弃、该件不再被看护
                # 重派，且触发超时清除 warning 误报。未达阈值与双方均不可
                # 解析一样保守保留，到龄后由下一轮巡检再清。started_at 可
                # 解析分支无此缺口：stale_in_flight 已按 started_at 计龄
                # >= stale_s 入选，本处重算同值，天然满足阈值。
                deferred_idle = _days_since(str(item.get("deferred_at") or ""))
                if deferred_idle is None:
                    self._log(
                        "warning",
                        "处置链在办条目 started_at/deferred_at 均缺失或不可解析"
                        f"（保守保留不按超时清理）: chain_id={item.get('chain_id')} "
                        f"phase={entry_phase(item)} spec={item.get('spec')}",
                    )
                elif deferred_idle * 86400.0 < CHAIN_INFLIGHT_STALE_S:
                    self._log(
                        "warning",
                        "处置链在办条目 started_at 不可解析，deferred_at 兜底计龄"
                        f"未达超时阈值（保守保留，到龄后下一轮巡检再清）: "
                        f"chain_id={item.get('chain_id')} "
                        f"phase={entry_phase(item)} spec={item.get('spec')}",
                    )
                else:
                    droppable.append(item)
            else:
                droppable.append(item)
        if not droppable:
            return 0

        def _drop(state):
            stale_ids = {str(x.get("chain_id") or "") for x in droppable}
            state["in_flight"] = [
                x for x in state["in_flight"]
                if str(x.get("chain_id") or "") not in stale_ids
            ]

        self._quota.mutate(_drop)
        for item in droppable:
            self._log(
                "warning",
                f"处置链在办件超时清除（chain_id={item.get('chain_id')} "
                f"phase={item.get('phase')} spec={item.get('spec')}）——"
                "底层 pending 处置记录走既有孤儿接管",
            )
        return len(droppable)

    # ── 存量迁移（task 4.2）─────────────────────────────────────────

    def migrate_legacy_pending(self) -> dict:
        """存量 pending escalation 一次性迁移（版本哨兵防重跑）。

        能判定「底层已闭环」（同签名 spec 已终态）的旧 pending 告警自动收口
        （close_cause=migrated），其余保留人工队列；MUST NOT 回填入链。
        哨兵落链状态文件 meta 区（本模块 migration_done/mark_migration_done
        单源），迁移失败不落哨兵、下轮启动重试。
        """
        if migration_done(self.project_root, self.logger):
            return {"status": "already-migrated"}
        try:
            from core.admin_store import AdminStore, ESCALATION
            # 终态词表单源 = core.state_machine.SPEC_TERMINAL_STATUSES_ADMIN
            # （item a296319e8844：与 admin_monitor._SPEC_TERMINAL_STATUSES
            # 同引。迁移哨兵已落则本面不重跑，词表漂移不可自愈，必须同源）
            from core.state_machine import SPEC_TERMINAL_STATUSES_ADMIN

            sm = self._resolve_state_machine()
            specs = (sm.read_all() or {}) if sm is not None else {}
            terminal = SPEC_TERMINAL_STATUSES_ADMIN
            store = AdminStore(self.project_root, self.logger)
            records = store.read_all()
            closed = 0
            kept = 0

            def _close(records_mut):
                nonlocal closed, kept
                changed = False
                for rec in records_mut:
                    if not isinstance(rec, dict) or rec.get("kind") != ESCALATION:
                        continue
                    if rec.get("handled"):
                        continue
                    if rec.get("chain"):
                        continue  # 链上升件不属存量迁移面
                    spec = str(rec.get("spec") or "")
                    entry = specs.get(spec) or {}
                    if str(entry.get("status") or "") in terminal:
                        rec["handled"] = True
                        rec["handled_at"] = _utcnow_iso()
                        rec["handled_by"] = "chain-migration"
                        rec["close_cause"] = "migrated"
                        rec["resolve_note"] = (
                            "存量迁移：底层 spec 已终态（"
                            f"{entry.get('status')}），旧 pending 告警自动收口"
                        )
                        closed += 1
                        changed = True
                    else:
                        kept += 1
                return changed

            store.update_records(_close)
            mark_migration_done(
                self.project_root, {"closed": closed, "kept": kept},
                logger=self.logger,
            )
            self._log(
                "info",
                f"存量迁移完成（版本哨兵 {CHAIN_MIGRATION_VERSION}）：收口 {closed} 条、"
                f"保留人工队列 {kept} 条，不回填入链",
            )
            return {"status": "ok", "closed": closed, "kept": kept}
        except Exception as e:
            self._log("warning", f"存量迁移执行失败（哨兵未落，下轮启动重试）: {e}")
            return {"status": "failed", "error": str(e)}

    # ── 只读快照（dashboard 处置链视图消费）─────────────────────────

    def snapshot(self) -> dict:
        with self._lock:
            queue_depth = self._queue.qsize()
            active_signatures = sorted(self._active)
        # in_flight 投影的磁盘读（stale_in_flight → load_chain_state）有意
        # 置于锁外（code-review item 15f0cd7ef6f6）：持 RLock 期间读盘会让
        # dashboard 轮询快照与 submit_entry 入链 dedup/入队关键区互斥串行、
        # 入链时延被快照磁盘 I/O 放大。只读看板面允许 in_flight 与锁内
        # qsize/active_signatures 存在原子性豁口。
        # 在办口径与 chain_traces 单源一致（code-review item
        # 27d52681f057）：deferred 让行条目是「等唤醒」态不算在办。
        # stale_in_flight 只按 started_at 超时判定不辨 phase（0.0
        # 阈值下返回全部条目），deferred 件会混入本键——按
        # entry_phase 归一谓词过滤，防止消费方把等唤醒件误标为
        # 链在办件（两只读投影对「在办」口径漂移）。
        return {
            "queue_depth": queue_depth,
            "active_signatures": active_signatures,
            "in_flight": [
                x
                for x in self._quota.stale_in_flight(0.0)
                if entry_phase(x) != "deferred"
            ],
        }


# ── 模块级单例与装配 ─────────────────────────────────────────────────────

_CHAIN: Optional[EscalationChain] = None
_CHAIN_LOCK = threading.Lock()


def peek_chain_signatures(project_root) -> set:
    """读取既有链单例的在飞/排队签名快照（item e51e0132ab56 跨驱动 dedup 读侧）。

    只读 ``_CHAIN``、MUST NOT 触发 get_chain 的懒创建（lane 侧 dedup 的读侧
    检查零装配副作用）；单例缺席或归属项目不符按空集——多项目交错下单例
    可能是别项目的链，按 get_chain 的归属警示同款核实，不匹配不读。读失败
    fail-open 空集：dedup 是防双派的收窄，读不到不改变既有派发语义。
    """
    with _CHAIN_LOCK:
        chain = _CHAIN
    if chain is None or chain.project_root != Path(project_root):
        return set()
    try:
        return set(chain._active)
    except Exception:
        return set()


def _lane_active_signatures() -> set:
    """读取 ArbiterLane 在飞签名集（跨驱动 dedup 读侧；读失败按空集 fail-open）。

    get_lane 只读既有 lane 不创建；lane._active 取快照不取 lane._lock——
    lane 侧存在持 lane._lock 的临界区（submit_trigger/process_chain_handoff），
    持链锁再取 lane 锁会与「lane 侧持 lane 锁后经 peek 读链单例」形成锁序
    倒置面；集合快照读不持锁是 GIL 原子判定，dedup 提示语义容忍瞬间陈旧。
    """
    try:
        from core.pm_engine.arbiter import get_lane

        lane = get_lane()
    except Exception:
        return set()
    if lane is None:
        return set()
    try:
        return set(getattr(lane, "_active", None) or ())
    except Exception:
        return set()


def get_chain(project_root=None, logger=None, pm=None) -> Optional[EscalationChain]:
    """取链单例（未装配时惰性建；project_root 缺失返回 None）。

    警示（item 0665a25939d6）：``project_root=None`` 分支无锁直接返回当前
    单例且不校验其归属项目——多项目调用方交错或测试污染单例时可能拿到
    **非当前项目**的链，调用方 MUST 传显式 project_root 或自行核实归属。
    project_root 变化时单例按判等重建（下方 WARNING 留痕）：旧链经
    set_runner/set_state_machine/set_pm 注入的装配全部丢弃，重建后到装配点
    （engine.py）重新接线前 _resolve_runner/_resolve_state_machine 惰性借道
    arbiter lane，可能指向另一项目的 lane。保守取单例方案（per-project
    字典注册表侵入面大，不采）。
    """
    global _CHAIN
    if project_root is None:
        return _CHAIN
    with _CHAIN_LOCK:
        if _CHAIN is None:
            _CHAIN = EscalationChain(project_root, logger)
        elif _CHAIN.project_root != Path(project_root):
            # 留痕（item 0665a25939d6）：daemon 单项目常态不触发；多项目交错/
            # 测试污染单例时显式留痕旧注入被丢弃，不静默。留痕级别用 debug
            # 而非 warning——链单例装配挂在 PMEngine 构造/装配点上，重建日志
            # 经调用方 logger 发出，warning 会溢入与链无关的「零 WARNING」
            # 契约断言面（回归实证：test_push_closeout 非 git 静默跳过、
            # tasksmd relint fail-open 均被上一轮的 warning 击穿）；debug
            # 保留留痕可观测性，且不破契约。
            old_root = _CHAIN.project_root
            _CHAIN = EscalationChain(project_root, logger)
            _CHAIN._log(
                "debug",
                f"处置链单例 project_root 变化重建（旧链 runner/state_machine/"
                f"pm 注入全部丢弃，须装配点重新接线）: old={old_root} "
                f"new={Path(project_root)}",
            )
        elif logger is not None and _CHAIN.logger is None:
            # 配额存储 logger 同源回填（item 6d774d6b57b1）：_quota 持有的是
            # 构造参数 logger（实例字段，构造时赋定），链级晚绑定只回填
            # _CHAIN.logger 不同步它的话，_mutate 写盘失败告警与状态文件脏值
            # 归一告警经 _log_warning（logger 为 None 直接 return）全部静默
            # ——配额重复消耗与脏数据降级不可见。
            _CHAIN.logger = logger
            _CHAIN._quota.logger = logger
        if pm is not None and _CHAIN._resolve_pm() is None:
            _CHAIN.set_pm(pm)
        return _CHAIN


def set_chain(chain: Optional[EscalationChain]) -> None:
    """测试注入口：直接替换单例（None 清空）。"""
    global _CHAIN
    with _CHAIN_LOCK:
        _CHAIN = chain


def reset_chain() -> None:
    set_chain(None)
