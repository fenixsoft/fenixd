"""
admin_store.py — Administrator 告警/处置记录持久化（.fenix/admin_alerts.json）。

统一存三类记录（append-only JSON 数组，同文件）：
  - kind="signal"      监视器检测到的困境信号（审计 + 节流依据）
  - kind="escalation"  需人工介入的升级告警（未处理时 Dashboard 横幅展示）
  - kind="disposition" Administrator 完成的一次处置记录
  - kind="info"        纯留痕信息（evo-reduce-stale-code-selfheal-noise）：
                       自愈健康路径的 stale_code 留痕，无处理生命周期、
                       不进人工队列，仅 latest_signal 窗口去重可见

并发安全：daemon 监视线程与 Dashboard server 是独立进程，所有读改写
都在 fcntl.flock 排他锁内进行（锁文件与数据文件同路径 + .lock）。
"""

import hashlib
import json
import logging
import os
import re
import stat
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from .alert_lifecycle import AUTO_RESOLVE_BY, AUTO_SELF_HEAL_BY
from core.fs_utils import fsync_parent_dir as _fsync_parent_dir_impl, flock_exclusive, flock_release
from core.timelib import parse_ts

# 裸 stdlib 日志通道（adjudication_narrative 先例，consolidate-alerts-to-ops-page
# 1.4 迁入侧车 IO 时随迁）：daemon Logger 往 "fenixd" 根日志器挂 handler，
# fenixd.* 子日志器记录随之落入 daemon 日志文件——侧车 IO 失败留痕不依赖
# AdminStore 实例 logger 的注入与否。
_module_logger = logging.getLogger("fenixd.admin_store")


# 记录种类
SIGNAL = "signal"
ESCALATION = "escalation"
DISPOSITION = "disposition"

# evo-add-admin-orphan-disposition-effect-check 1.3：孤儿处置收敛补记记录的
# 独立来源标记（disposition 记录 source 字段值）。补记一律 append 新记录，
# 不就地改写既有 pending/终态记录；「组内已存在该标记记录即跳过」是收敛
# 幂等判据（与 mark_signal_handled 的已处理幂等双保险）。单点常量防漂移。
ORPHAN_BACKFILL_SOURCE = "orphan-backfill"
# evo-reduce-stale-code-selfheal-noise 2.1：info 级留痕 kind。无处理生命周期
# （mark_handled/unhandled/pending_escalations 仍仅锚定 ESCALATION，口径不变），
# 仅参与 latest_signal 窗口去重（见白名单）。
INFO = "info"

# evo-add-host-change-governance 2.2：宿主系统级变更「回滚义务」告警
# signal_type。单点常量防漂移（runner 终态派发 / 消费面 / 测试断言共引）。
HOST_CHANGE_ROLLBACK_SIGNAL_TYPE = "host_change_rollback_obligation"

# add-provider-validation-alert-governance 4.1：告警根因标签封闭枚举（design
# D5）。信号产生方入账时标注 cause；与既有 signal_type/severity 正交——同
# signal_type 可因归因不同携带不同根因。读侧对 cause 缺席/非法的记录容错为
# unknown（DEFAULT_ALERT_CAUSE），不臆造枚举值。
ALERT_CAUSES = (
    "model-chain",
    "harness-cli",
    "init-stray",
    "contract",
    "daemon-error",
    "unknown",
)
DEFAULT_ALERT_CAUSE = "unknown"

# add-provider-validation-alert-governance 4.2：supersede 批量失效终态旁路的
# handled_by 值（不动既有 resolved/acknowledged/auto-resolve/auto-self-heal
# 语义）。判定单源：读侧（resolved 视图 / 前端徽标 / 撤销入口）以本常量判
# superseded 态，禁止字面量散布。
SUPERSEDED_BY = "superseded"

# evo-add-stray-wip-claim-reconcile 2.2：指纹入库认领自动核销的 handled_by
# 值（不动既有 resolved/acknowledged/auto-resolve/auto-self-heal/superseded
# 语义）。判定单源：写回入口 auto_resolve_claim 按本常量署名；读侧复发
# 计数检索（stray_wip._prior_stray_rounds）以本常量跳过自动核销记录——
# 自动核销非人工处置轮，不得计入「已 N 度处置」复发口径。禁止字面量散布。
CLAIM_RESOLVE_BY = "auto-resolve-claim"

# evo-stray-wip-escalation-claim-closeout 1.2：认领复查命中后同族升级条目
# 「降级注写」的 close_cause 署名值（先例 6aec6b094174 的 close_cause 审计
# 分族再扩一支：随处置收口 closed-by-disposition / 链上收口 closed-by-chain /
# 条件族自动闭环（无 close_cause）之外，本值标记「标的物已消解、降级待人工
# 确认」形态——handled 保持 False，不是收口终态，人工确认后才闭环）。判定
# 单源：写回入口 demote_escalations_for_claim 按本常量署名，读侧审计按本
# 常量区分认领降级与上述三类。禁止字面量散布。
DEGRADED_BY_CLAIM = "degraded-by-claim"

# add-spec-softdelete-alert-linkage 1.1：SPEC 软删除联动关闭关联告警的
# handled_by 值（不动既有 resolved/acknowledged/auto-resolve/auto-self-heal/
# superseded/auto-resolve-claim 语义）。判定单源：写回入口
# close_alerts_for_deleted_spec 按本常量署名；审计按本取值区分「删除事件
# 驱动联动」与条件族自动闭环（auto-resolve）及人工处置。禁止字面量散布。
SPEC_SOFT_DELETED_BY = "spec-softdeleted"

# 记录数上限（2026-09-01 用户决策）：任何写回时自动裁剪，只保留最近 150 条。
# 消费方（latest_signal 冷却去重、auto_resolve 按 id 闭环）均只依赖近期记录，
# 裁掉最旧历史不影响语义。
MAX_RECORDS = 150

# dispute 裁决审计（DisputeAuditStore）记录数上限：单条含 verdicts 全文与
# diff，体积远大于告警记录，故上限取同类量级但放宽到 500 条；超限裁掉最旧
# 历史（judge 裁决为低频事件，豁免匹配只关心在册凭据的存在性，裁剪后仍
# 保留足够近期的可回滚凭据）。
MAX_AUDIT_RECORDS = 500

# 归档（add-alerts-archive-and-overview-cache 1.1）：活跃文件裁剪时被移出的
# 最旧记录逐行追加写入归档旁路文件（JSONL，每行一条完整 JSON 记录），不再
# 直接丢弃——处置记录是唯一的运维审计载体，滚动出局后仍需可追溯。归档自身
# 设滚动上限（独立于活跃上限），耗尽后最旧历史按序永久淘汰。
ARCHIVE_NAME = "admin_alerts_archive.jsonl"
MAX_ARCHIVE_RECORDS = 2000

# 降噪分级（2026-09-01 用户决策）：只有 critical/major 默认进人工待处理
# 队列；warning/minor 写入即自动标记已处理（仍留历史记录，不弹横幅）。
HUMAN_SEVERITIES = ("critical", "major")

# code-review item 6aec6b094174：随处置收口告警的 close_cause 字段值（单点
# 常量防漂移）。close_escalations_for_run 的关闭成因是「admin run 落最终
# disposition」，与 auto_resolve 的「解除条件命中」触发条件完全不同，但
# handled_by 同署 AUTO_RESOLVE_BY；审计侧按 close_cause 过滤即可区分两类
# 闭环，不再依赖 resolve_note 自然语言注记。无 close_cause 的 auto-resolve
# 记录即经典条件族自动闭环（字段缺省语义）。
CLOSED_BY_DISPOSITION = "closed-by-disposition"

# add-escalation-chain-admin-arbiter 4.1：处置链闭环自动收口的 close_cause
# 字段值。链上任一级（Admin/Arbiter）成功闭环时，本签名此前升到人工队列的
# 在队上升件随之自动收口（零人工感知闭环的收尾半边）。与随处置收口
# （CLOSED_BY_DISPOSITION）、条件族自动闭环（无 close_cause）三分审计。
CLOSED_BY_CHAIN = "closed-by-chain"

# evo-alert-disposition-closure-linkage 2.1（R7）：既有滞留 disposition 幂等
# 对账的 close_cause 字段值——按 admin_run_id 分组，组内存在 resolved/
# partially-resolved 终态兄弟时滞留记录被收口。与随处置收口
# （CLOSED_BY_DISPOSITION，run 收尾联动触发）区分：本值标记「对账补齐」
# 形态（历史 run 无收尾触发面，由周期巡检回溯）。审计按本值区分两类
# disposition 闭环。禁止字面量散布。
CLOSED_BY_SIBLING_RECONCILE = "closed-by-sibling-reconcile"

# evo-alert-disposition-closure-linkage 2.2（R4）：aging 升级器终态预检的
# close_cause 字段值——主体 spec 已终态，跳过升级并静默闭合 aging 派生的
# 未处理 DISPOSITION 痕迹（源 escalation/signal 不动）。审计按本值区分
# 「主体终态驱动的痕迹闭合」与上述三类。禁止字面量散布。
CLOSED_BY_TERMINAL_SPEC = "closed-by-terminal-spec"

# evo-alert-disposition-closure-linkage 2.3（R5）：SPEC 归档（archive 通道）
# 联动关闭关联告警的 handled_by 值，与软删除通道 SPEC_SOFT_DELETED_BY
# 区分——审计按本取值区分「归档事件驱动联动」与「软删除事件驱动联动」，
# 归档通道 MUST NOT 复用「已软删除」文案。判定单源：archive 通道写回入口
# （spec_archive._close_linked_alerts channel="archive" /
# bin/fenix_archive.py::archive_change）按本常量署名。禁止字面量散布。
SPEC_ARCHIVED_BY = "spec-archived"

# evo-alert-disposition-closure-linkage 1.1：disposition-aging 子集判别常量
# （actor=aging-watch 且 action_taken 以 aging-escalated: 开头的 DISPOSITION
# 记录，写点 core/admin_auto_exec.py::_maybe_aging_escalate）。admin_store
# 为叶子模块，常量单源落本模块、admin_auto_exec 反向引入防字面量漂移；
# mark_handled 的 disposition 放宽面与 aging 痕迹闭合定位共用下方判定。
AGING_ACTOR = "aging-watch"
AGING_ESCALATED_ACTION_PREFIX = "aging-escalated:"


def is_aging_disposition(rec) -> bool:
    """disposition-aging 子集判定（mark_handled 放宽面与 aging 痕闭合共用）。

    仅 actor=AGING_ACTOR 且 action_taken 以 AGING_ESCALATED_ACTION_PREFIX
    开头的 kind=DISPOSITION 记录命中；其余 disposition 记录（人工处置留痕
    本体与 admin 终态记录）不命中，维持只读。非 dict / 脏形态按不命中处理
    （与 close_escalations_by_chain 的 chain 脏形态防御同向）。
    """
    if not isinstance(rec, dict):
        return False
    if rec.get("kind") != DISPOSITION:
        return False
    return (
        str(rec.get("actor") or "") == AGING_ACTOR
        and str(rec.get("action_taken") or "").startswith(
            AGING_ESCALATED_ACTION_PREFIX
        )
    )


# ── 叙事侧车 IO（upgrade-narrative-to-investigation 3.2/3.3/3.4；
# consolidate-alerts-to-ops-page 1.4 自 adjudication_narrative 语义逐字迁入
# ——调查叙事生成链已退役，侧车只承载历史侧车报告与 arbiter 车道写入的
# 调查报告：读侧按 alert_id 合并渲染、告警清理级联删除，写入口仅存 arbiter
# 原位写入）────────────────────────────────────────────────

# 侧车目录（项目根相对）：admin_alerts.json 记录本体不可变，侧车同构同目录，
# 读侧按 alert_id 合并无差别消费
SIDECAR_DIRNAME = "admin_alerts_narrative"


def _safe_alert_id(alert_id: Any) -> str:
    """alert_id 收窄为安全文件名成分（uuid4().hex[:12] 恒通过，防御人工拼装）。

    归一化确实发生字符剔除/截断时追加原始 id 的短哈希后缀（item
    0e156812c1c7）：不同人工拼装 id（含 / 或 : 等）归一化后可能碰撞同一
    文件名，os.replace 后写覆盖先写丢叙事，哈希后缀区分开。生产 uuid
    路径恒无剔除/截断，文件名保持原样零变化。
    """
    raw = str(alert_id or "")
    aid = re.sub(r"[^A-Za-z0-9_-]", "", raw)[:64]
    if aid and aid != raw:
        digest = hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()[:8]
        aid = f"{aid[:55]}-{digest}"
    return aid


def _sidecar_dir(project_root: Any) -> Path:
    return Path(project_root) / ".fenix" / SIDECAR_DIRNAME


def write_narrative_sidecar(
    project_root: Any, alert_id: str, text: str, model: Optional[str]
) -> bool:
    """原子写一条叙事侧车 ``<dir>/<alert_id>.json``。

    结构 ``{"alert_id", "text", "model", "at"}``（at 为 UTC ISO，与 AdminStore
    ``created`` 同口径）；mkstemp + os.replace 原子落位（并发读者要么看到
    旧态要么看到完整新态，无半截 JSON）。目录不存在即建；arbiter 车道把
    调查报告写入 narrative 槽位时经此落盘（model="arbiter"）。写失败
    WARNING 留痕返回 False，绝不抛出（告警本体已落盘，不受影响）。
    """
    aid = _safe_alert_id(alert_id)
    if not aid:
        return False
    try:
        d = _sidecar_dir(project_root)
        d.mkdir(parents=True, exist_ok=True)
        # 崩溃窗口残留清理（item 925284c4f2ae）：mkstemp 与 os.replace 之间
        # 进程被 SIGKILL 时 .narrative-*.tmp 永久残留于侧车目录。写入方（低频
        # 路径）顺手清理超龄（>1 天）残留，不越界到读侧 load_narrative_sidecars；
        # 清理自身失败不影响本次写入。
        try:
            now_ts = time.time()
            for stale in d.glob(".narrative-*.tmp"):
                try:
                    if now_ts - stale.stat().st_mtime > 86400:
                        stale.unlink()
                except OSError:
                    pass
        except Exception:
            pass
        payload = {
            # payload 存原始 alert_id（读侧按记录原始 id 合并查表），文件名仍用归一化 aid
            "alert_id": alert_id,
            "text": text,
            "model": model,
            "at": datetime.now(timezone.utc).isoformat(),
        }
        fd, tmp = tempfile.mkstemp(dir=d, prefix=".narrative-", suffix=".tmp")
        f = None
        try:
            f = os.fdopen(fd, "w", encoding="utf-8")
            with f:
                json.dump(payload, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, d / f"{aid}.json")
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        finally:
            # fdopen 自身抛错时 with 未绑定文件、裸 fd 无人关闭——daemon 长
            # 生命周期内描述符泄漏，兜底 os.close（对齐 item cbb57806fbfd 口径，
            # item bad97ae2edc3）。
            if f is None:
                try:
                    os.close(fd)
                except OSError:
                    pass
        try:
            dfd = os.open(d, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except OSError:
            pass
        return True
    # docstring「绝不抛出」契约（item 5b6c8a68e631）：除 OSError 外，函数体
    # 还有裸抛点——Path(project_root) 对 None/非路径抛 TypeError、嵌入空字节
    # 与 json.dump 非 ASCII 孤代理（ensure_ascii=False 直写 utf-8）抛
    # ValueError/UnicodeEncodeError——一并纳入口径。
    except (TypeError, ValueError, OSError) as e:
        _module_logger.warning("叙事侧车写入失败（alert=%s）: %s", aid, e)
        return False


def load_narrative_sidecars(project_root: Any) -> Dict[str, dict]:
    """读目录下全部叙事侧车，返回 ``{alert_id: payload}``（读侧合并用）。

    损坏侧车跳过（fail-open，不阻断告警列表渲染）；目录缺失返回 {}。
    """
    try:
        d = _sidecar_dir(project_root)
        entries = sorted(d.glob("*.json"))
    # Path(project_root) 对 None/非路径抛 TypeError（item dc4b7c1b3208）：与
    # 写侧 except (TypeError, ValueError, OSError) 口径对齐，读侧 fail-open
    # 返回空，不阻断告警列表渲染。
    except (TypeError, ValueError, OSError):
        return {}
    out: Dict[str, dict] = {}
    for p in entries:
        try:
            data = json.loads(p.read_text(encoding="utf-8", errors="replace"))
            if isinstance(data, dict) and data.get("alert_id"):
                out[str(data["alert_id"])] = data
        except Exception:
            continue  # 损坏/半截侧车跳过
    return out


def delete_narrative_sidecars(project_root: Any, alert_ids: Any) -> int:
    """级联删除告警对应的叙事侧车（清理路径用）。

    逐个 unlink：不存在的 id 静默跳过；单文件删除失败记入 WARNING 汇总、
    继续其余——删除失败不阻断清理主流程（残留侧车渲染按 alert_id 匹配
    不到即忽略，无害）。返回成功删除数。
    """
    if not alert_ids:
        return 0
    # 入口固化一次（code-review item df08d9ca5f54）：失败汇总的总数统计与
    # 循环共用同一列表——调用方传生成器/迭代器时，耗尽后再 list() 恒为空，
    # WARNING 文案会误报「N/0」。
    ids = list(alert_ids)
    try:
        d = _sidecar_dir(project_root)
    except Exception:
        return 0
    deleted = 0
    errors: list = []
    for aid in ids:
        name = _safe_alert_id(aid)
        if not name:
            continue
        try:
            (d / f"{name}.json").unlink()
            deleted += 1
        except FileNotFoundError:
            continue
        except OSError as e:
            errors.append(f"{name}: {e}")
        except Exception as e:  # 防御：路径被目录占位等病态形态
            errors.append(f"{name}: {e}")
    if errors:
        _module_logger.warning(
            "叙事侧车级联删除部分失败（%d/%d）：%s",
            len(errors),
            len(ids),
            "; ".join(errors[:5]),
        )
    return deleted


def severity_needs_human(severity: str) -> bool:
    return (severity or "").lower() in HUMAN_SEVERITIES


def evidence_project(evidence: str) -> str:
    """从 evidence 串（``项目名=<name>; ...``）按字段解析项目名，全等比较用。

    「项目名=」字段解析的唯一实现（原 mergeback.py / code_fix.py /
    settings_routes 各持的 `_evidence_project` 副本已收敛至此）。evidence 的
    生产点格式不一（dashboard 侧可能只有裸 ``项目名=<name>`` 无尾随分隔符），
    不能靠带分隔符的子串匹配；项目名互为前缀时（``web`` 与 ``webapp``）
    也不得互撞（code-review item 29958284895a）。
    """
    for seg in (evidence or "").split(";"):
        seg = seg.strip()
        if seg.startswith("项目名="):
            return seg[len("项目名="):].strip()
    return ""


def stray_claim_fingerprint_files(rec: dict) -> list:
    """maintree_stray_wip_stale 条目的指纹文件集提取（2.3 存量回填单源）。

    结构化字段 ``fingerprint_files``（1.1 起 maintree_stray_wip_stale 新
    条目携带）优先；无结构化字段的存量条目按 evidence「文件清单(N):」段
    回提取——复用既有段级解析单源 ``parse_stray_wip_manifest``（与
    stray_wip._evidence_file_manifest 写侧成对、_prior_stray_rounds 同款
    复用），禁新写路径正则双处解析。两者皆不可得返回空列表，调用方按
    「回提取失败保守跳过」处置（design D2：不核销的代价是继续悬置，
    误核销的代价是吞掉真问题，保守侧正确）。非法形态的结构化字段（非
    列表/元素非字符串）按无结构化字段处理，回落 evidence 回提取。
    """
    files = (rec or {}).get("fingerprint_files")
    if isinstance(files, (list, tuple)):
        out: list = []
        for p in files:
            s = str(p or "").strip()
            if s and s not in out:
                out.append(s)
        if out:
            return out
    from core.dashboard.data.admin_actions import parse_stray_wip_manifest

    return list(parse_stray_wip_manifest((rec or {}).get("evidence")))


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _fsync_parent_dir(path: Path) -> None:
    """rename 原子替换后刷父目录项，保证替换结果掉电不回退（尽力而为）。

    实现收口 ``core.fs_utils.fsync_parent_dir`` 单点（item 671399f09114，
    语义说明随实现上移）；私有名保留给本模块内部调用点与
    signals/state_machine/admin_monitor/serving_registry 的既有 import，
    行为随单点本体。
    """
    _fsync_parent_dir_impl(path)


# code-review item dda0ab4ba29c：跨模块（core.verdict_check 等）复用统一走
# 公开名，模块边界不依赖下划线私有符号（verdict_check 对 extract_step_number
# 公开别名的自述纪律同款）。私有名保留给既有调用点（本模块内部调用与
# serving_registry/signals/state_machine/admin_monitor 的既有 import）。
# 公开名经薄委托随 fs_utils 单点本体（item 671399f09114），签名与行为
# 与本体一致。
fsync_parent_dir = _fsync_parent_dir


def _apply_target_mode(tmp_path: Path, target: Path) -> None:
    """rename 前校正临时文件权限位（code-review item 2e535ed632c6）。

    mkstemp 恒以 0600 建文件，直接 rename 会把目标文件权限重置为 0600，
    既不继承原文件权限也不遵循 umask 默认——当前 daemon 与 Dashboard 同
    用户运行无实际影响，但未来若以不同用户身份部署只读读取侧（如只读
    监控账号）文件将不可读。目标已存在时复制其权限位；首次创建时取
    0644（不读 os.umask：读取需临时改写，线程不安全）。失败静默保持
    0600 现状，绝不让权限校正阻断数据写回主流程。
    """
    try:
        if target.exists():
            os.chmod(str(tmp_path), stat.S_IMODE(os.stat(str(target)).st_mode))
        else:
            # [fenix-ignore:39c5a5d1d2b4] docstring 已记载 0644 为未来只读监控账号部署预留下的有意权衡（单用户运行无实际暴露面），收紧需 umask 启动期缓存（跨文件）或 0640 改权限语义与部署预案，风险大于收益
            os.chmod(str(tmp_path), 0o644)
    except OSError:
        pass


def _rotate_jsonl_locked(path: Path, keep: int, tmp_prefix: str) -> None:
    """JSONL 滚动裁剪的唯一实现（调用方须已持有该文件的排他锁）。

    记录数超 ``keep`` 时保留末尾 ``keep`` 行：整文件读入 → 过滤空行 →
    mkstemp 临时文件重写 + rename 原子替换 + 父目录 fsync，中途崩溃不丢
    既有记录。裁剪幂等：未超限零写动作。读取/写失败（OSError/非法
    UTF-8）按无文件处理，静默返回不抛出。

    AdminStore._trim_archive_unlocked（归档旁路文件）与
    DisputeAuditStore._trim_unlocked（dispute 审计）共用，仅路径/上限/
    临时文件前缀不同（code-review item 3edc4ceba2af：单点实现防复制
    粘贴漂移）。超限重写完成后顺手清扫本前缀超龄（>1 天）崩溃残留
    临时文件（item c0b5e2f613c7，清扫失败不阻断）。
    """
    try:
        # 按 \n 硬分割而非 splitlines()（后者按 U+2028 等行分隔符把单条记录裂成半行）
        lines = path.read_text(encoding="utf-8").split("\n")
    except (OSError, UnicodeDecodeError):
        return
    lines = [ln.strip() for ln in lines if ln.strip()]
    if len(lines) <= keep:
        return
    tmp_path = None
    fd = -1
    f = None
    try:
        fd, tmp_str = tempfile.mkstemp(
            prefix=tmp_prefix,
            suffix=".tmp",
            dir=str(path.parent),
        )
        tmp_path = Path(tmp_str)
        f = os.fdopen(fd, "w", encoding="utf-8")
        with f:
            # 不写 lines[-keep:]：keep=0 时 -0 即 0，切片取全表与「保留末尾
            # keep 行」相反；len(lines)-keep 在 keep=0 时得空列表（清空），
            # keep>0 时与 lines[-keep:] 逐字一致（item 7376da192776）
            for ln in lines[len(lines) - keep:]:
                f.write(ln + "\n")
            f.flush()
            os.fsync(f.fileno())
        _apply_target_mode(tmp_path, path)
        os.replace(str(tmp_path), str(path))
        _fsync_parent_dir(path)
    except OSError:
        # 写失败与读路径同款兜底：按无文件处理静默返回（与 docstring
        # 承诺一致）。两个调用方都把裁剪放在各自软失败边界之外——活跃
        # 文件已写回成功后才裁剪，上抛会把已持久化的操作伪装成失败
        return
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        # fdopen 自身抛错时 with 未绑定文件、裸 fd 无人关闭——daemon 长
        # 生命周期内描述符泄漏，兜底 os.close（对齐 write_narrative_sidecar
        # 既有口径，item e4eb436f8dc6）；mkstemp 未取得 fd 前失败为 -1 不动作。
        if f is None and fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        # 崩溃残留清扫（item c0b5e2f613c7）：仅超限重写时到达（低频入口），
        # 顺手清本前缀超龄残留临时文件——归档裁剪与 dispute 审计裁剪两
        # 调用方的前缀残留同点覆盖
        _sweep_stale_tmp_files(path.parent, tmp_prefix)


def _sweep_stale_tmp_files(directory: Path, prefix: str) -> None:
    """清扫同前缀超龄（>1 天）的崩溃残留原子写临时文件（item c0b5e2f613c7）。

    mkstemp + os.replace 的 finally 兜底在进程被强杀/掉电时不执行，以
    .admin_alerts / .admin_alerts_archive / .dispute_audits 为前缀的临时
    文件随 daemon 重启累积（重启即强杀子进程语义）。沿
    write_narrative_sidecar 先例（item 925284c4f2ae）：写入方低频入口顺手
    清扫超龄残留。清扫自身任何失败静默吞掉，绝不阻断调用方主流程
    （残留文件各读端只按精确路径读，无功能危害，仅磁盘卫生）。
    """
    try:
        now_ts = time.time()
        for stale in directory.glob(f"{prefix}*.tmp"):
            try:
                if now_ts - stale.stat().st_mtime > 86400:
                    stale.unlink()
            except OSError:
                pass
    except Exception:
        pass


def _read_jsonl_locked(path: Path) -> list:
    """逐行解析 JSONL 全部记录（调用方须已持有该文件的排他锁）。

    存储原序返回（最新在末尾，不做排序——排序语义归调用方）。容错：空行
    跳过、损坏行（JSONDecodeError/RecursionError）跳过、非 dict 行跳过；调用方负责
    exists 预检与 OSError/UnicodeDecodeError 兜底（与各自的读路径一致）。

    AdminStore.read_archive 与 DisputeAuditStore.read_all 共用的解析循环
    （code-review item 3edc4ceba2af）。
    """
    out: list = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except (json.JSONDecodeError, RecursionError):
                continue
            if isinstance(d, dict):
                out.append(d)
    return out


class _WriteRefusalTLS(threading.local):
    """拒写原因的线程本地槽（code-review item 6dfd5ad8b7a8）。

    拒写原因经共享实例属性传递时存在并发读窗口：_mutate 返回、锁已释放
    之后调用方才读取该属性，ThreadingHTTPServer 每请求一线程的并发形态下，
    后继线程的 _mutate 入口复位会把别的线程刚置入的原因串抹掉，拒写被
    误判为「在途已存在」。改线程本地后置位/复位（_mutate 锁内）与读取
    （调用方锁外）同线程不交错；每个新线程首次访问时本子类 ``__init__``
    自动初始化该线程的槽，无跨线程残留与泄漏。
    """

    def __init__(self):
        self.refusal = None


class AdminStore:
    """读写 .fenix/admin_alerts.json 的存储层。

    线程/进程安全：追加与标记已处理均在 flock 排他锁内完成读-改-写；
    写入用临时文件 + rename 保证原子性，崩溃不损坏既有记录。
    """

    def __init__(self, project_root, logger=None):
        self.project_root = Path(project_root)
        self.alerts_path = self.project_root / ".fenix" / "admin_alerts.json"
        self.archive_path = self.project_root / ".fenix" / ARCHIVE_NAME
        self._lockfile = Path(str(self.alerts_path) + ".lock")
        self._thread_lock = threading.Lock()  # 进程内互斥（跨线程）
        self._logger = logger
        # 最近一次 _mutate 的拒写原因（None=未拒写；见 _mutate docstring）。
        # 拒写与「skip_unchanged 无变更」在 refuse_returns_none=True 调用方
        # 眼里同为返回 None（code-review item be0d21670e4d），本属性让
        # 调用方不破坏既有签名即可区分两种语义。存储为线程本地（item
        # 6dfd5ad8b7a8）：经下方 property 读写，调用方在 _mutate 返回、
        # 锁释放后读到的必是本线程自己那次调用的结果。
        self._refusal_tls = _WriteRefusalTLS()

    @property
    def last_write_refusal(self):
        """最近一次 _mutate 的拒写原因（线程本地；None=未拒写）。

        并发读窗口修复（code-review item 6dfd5ad8b7a8）：读写均限定在本
        线程——_mutate 锁内的复位/置位写的是本线程槽，调用方在返回后
        读取的也是本线程槽，不再被并发线程的后继 _mutate 复位抹掉。
        """
        return self._refusal_tls.refusal

    @last_write_refusal.setter
    def last_write_refusal(self, value):
        self._refusal_tls.refusal = value

    # ── 内部：加锁读/写 ───────────────────────────────────────────

    def _lock(self):
        self._lockfile.parent.mkdir(parents=True, exist_ok=True)
        return open(self._lockfile, "w")

    def _read_unlocked(self, path: Path, *, for_write: bool = False) -> "tuple[list, bool]":
        """读取告警记录；返回 ``(records, corrupt)``。

        ``for_write=True``：调用方是 ``_mutate`` 写回路径（脏元素告警分级
        依据，见下方 dropped 分支）；默认 False 为纯读路径。

        ``corrupt=True`` 表示「本次读取因解析失败走了损坏处理路径」——损坏
        文件已改名 ``.corrupt-<ts>`` 留底取证、返回空集合（fix-robustness-edge-
        cases 2.1）。留底改名后的 ``[]`` 与「文件本不存在 / 合法空数组」在
        返回值上不可区分，故下限保护（``_mutate``）必须凭本信号的显式语义
        判定，不得按实现默认推断（design D2：否则二选一皆错——恒不触发则
        静默清库仍在，恒触发则拦掉损坏后的合法恢复写入）。正常空文件/合法
        空数组路径恒 ``corrupt=False``，不得被下限保护误拦。

        exists 预检通过后文件被并发删除（``read_text`` 抛 ``FileNotFoundError``）
        与「文件本不存在」同语义：不留底、``corrupt=False``，本次写回照常
        放行（code-review item d857f48fb533）。
        """
        if not path.exists():
            return [], False
        try:
            text = path.read_text(encoding="utf-8")
            if not text.strip():
                # 正常空文件（0 字节/纯空白）与「合法空数组」同语义：非损坏，
                # 恒 corrupt=False（不留底、本次写回放行）。json.loads("") 会抛
                # JSONDecodeError，不在此短路会被误判为损坏留底、拒掉当次写回
                # （code-review item 2d386f296ace）。
                return [], False
            data = json.loads(text)
        except FileNotFoundError:
            # exists 预检通过后、读取前被并发删除（良性竞态，code-review item
            # d857f48fb533）：非损坏、无留底，语义等同上方「文件本不存在」
            # 预检缺失路径——corrupt=False 放行本次写回，不误入留底路径打出
            # 指向不存在 .corrupt-* 文件的失实日志（须列于 OSError 之前，
            # FileNotFoundError 是其子类）
            return [], False
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, RecursionError):
            # 非法 UTF-8 字节（磁盘损坏/外部工具误写）抛 UnicodeDecodeError
            # （ValueError 子类，上两类均不覆盖）——同走留底取证路径
            return [], self._quarantine_corrupt(path)
        if not isinstance(data, list):
            # 非数组内容同样无法解读（读-改-写会以空为底抹掉全部历史）——
            # 与非法 JSON 同视为损坏，一并留底
            return [], self._quarantine_corrupt(path)
        # code-review item 621b146a6d50：元素级脏数据留痕。合法 JSON 数组内的
        # 非 dict 元素（外部工具/人工误写）此处被过滤丢弃、下一次 _mutate
        # 写回即永久清除——与整文件损坏的「留底+拒写」fail-closed 口径对齐，
        # 记日志让运维可感知有记录被吃掉；元素级脏数据无法定位属主，
        # 整文件留底会连带冻结全部合法记录的写回（corrupt 分支拒写），故不
        # 沿用 _quarantine_corrupt 路径，仅记日志。
        # 级别按调用路径分级（item 55e5b14dc335）：纯读路径不写回，脏元素会
        # 一直留在文件里，AdminMonitor 轮询/dashboard 列表等高频读方每次读取
        # 都重复触发同一条告警形成持续噪音，降级为 debug；仅 _mutate 写回
        # 路径（for_write=True）保留 WARNING——写回确会永久清除脏元素，属
        # 一次性事件，值得 WARNING 级留痕。
        dropped = [(i, type(e).__name__) for i, e in enumerate(data) if not isinstance(e, dict)]
        if dropped:
            preview = ", ".join(f"#{i}:{t}" for i, t in dropped[:10])
            detail = (
                f"告警数组含 {len(dropped)} 个非 dict 元素已被丢弃"
                f"（下次写回将永久清除；序号/类型: {preview}"
                f"{' …' if len(dropped) > 10 else ''}）"
            )
            if self._logger is not None:
                if for_write:
                    self._logger.warning("admin_store", detail)
                else:
                    self._logger.debug("admin_store", detail)
            elif for_write:
                # logger 未注入时回退裸 stdlib 通道，脏元素丢弃在任何构造
                # 形态下留痕可感知（code-review item 24bcb0dda76d；先例
                # write_narrative_sidecar 失败留痕）
                _module_logger.warning("%s: %s", self.alerts_path, detail)
            else:
                _module_logger.debug("%s: %s", self.alerts_path, detail)
        recs = [e for e in data if isinstance(e, dict)]
        # 存量（修复前落盘）dict/list evidence 读侧归一为字符串，一次读即自愈
        # （回归 fix-alert-evidence-render-crash）：写入口修复只能挡住新写入，
        # 已在 admin_alerts.json 里的结构化 evidence 仍会让 Dashboard API
        # 下发对象、前端白屏，读侧统一归一保证消费端恒拿 str 或 None。
        for e in recs:
            ev = e.get("evidence")
            if ev is not None and not isinstance(ev, str):
                e["evidence"] = json.dumps(ev, ensure_ascii=False)
        return recs, False

    def _quarantine_corrupt(self, path: Path) -> bool:
        """把损坏的告警文件改名 ``<name>.corrupt-<ts>`` 留底；恒返回 True，表示损坏语义成立（后续写回受下限保护拒绝）。

        读损坏的取证保留：改名后返回空集合，且不覆盖损坏证据（后续写回受
        ``_mutate`` 下限保护拒绝）。改名失败（OSError，权限/硬件异常）仍返回
        True——损坏语义不变，写回同样被拒（fail-closed：宁可告警暂时写不进，
        不可静默清掉全部历史），需人工介入修复。
        """
        # 纳秒级时间戳：秒级后缀下同秒二次留底会被 rename 静默覆盖、丢失取证
        dest = path.with_name(f"{path.name}.corrupt-{time.time_ns()}")
        try:
            if path.exists():
                path.rename(dest)
            if self._logger is not None:
                self._logger.warning(
                    "admin_store",
                    f"告警文件读取失败，已留底改名 {dest}（本次返回空集合；"
                    "写回受下限保护，不覆盖损坏证据）",
                )
        except OSError:
            if self._logger is not None:
                self._logger.warning(
                    "admin_store",
                    f"告警文件损坏留底改名失败 {path}（写回仍将被拒，需人工介入）",
                )
        return True

    def _read_locked(self) -> list:
        # 读路径加锁口径与 read_archive / DisputeAuditStore.read_all 统一：
        # _thread_lock（同进程跨线程串行）+ flock（跨进程互斥，每次经
        # _lock() 新开 fd，同进程跨 fd 亦互斥）双锁，不留单 flock 特例
        with self._thread_lock:
            with self._lock() as lf:
                flock_exclusive(lf)
                try:
                    records, _corrupt = self._read_unlocked(self.alerts_path)
                    return records
                finally:
                    flock_release(lf)

    def _write_unlocked(self, records: list):
        """原子写（临时文件 + rename），调用方须已持有文件排他锁。"""
        self.alerts_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path_str = tempfile.mkstemp(
            prefix=".admin_alerts.",
            suffix=".tmp",
            dir=str(self.alerts_path.parent),
        )
        tmp_path = Path(tmp_path_str)
        f = None
        try:
            f = os.fdopen(fd, "w", encoding="utf-8")
            with f:
                json.dump(records, f, ensure_ascii=False, indent=2)
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            _apply_target_mode(tmp_path, self.alerts_path)
            os.replace(str(tmp_path), str(self.alerts_path))
            _fsync_parent_dir(self.alerts_path)
        finally:
            # fdopen 自身抛错时 with 未绑定文件、裸 fd 无人关闭——daemon 长
            # 生命周期内描述符泄漏，兜底 os.close（对齐 write_narrative_sidecar
            # 既有口径，item e4eb436f8dc6）。
            if f is None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    def _mutate(self, fn, skip_unchanged: bool = False, refuse_returns_none: bool = False):
        """在单次排他锁内完成读-改-写，返回 fn(records) 的结果。

        跨进程并发（监视线程 append 与 Dashboard mark_handled）若分别在两次
        锁获取中读改写会互相覆盖丢失记录，因此必须一次性持锁完成。
        skip_unchanged=True 时（add-alert-auto-resolve D1）：fn 返回假值
        （无任何变更）则跳过写回，文件 mtime 保持不变。

        写回前自动裁剪到最近 MAX_RECORDS 条（新记录在数组末尾，删头部最旧的）。

        写回下限保护（fix-robustness-edge-cases 2.2）：当本次读取因损坏走了
        留底路径（``_read_unlocked`` 的 corrupt 信号为真）时拒绝写回——否则
        读-改-写会以空数组为底，把损坏文件里的全部既有历史静默抹掉。该保护
        仅凭 corrupt 信号触发：文件不存在/合法空数组路径恒放行，留底改名后
        的下一次 mutate 读到的是缺失文件（干净空集合、corrupt=False），
        恢复写入不被拦（scenario「损坏后恢复写入」）。

        refuse_returns_none=True（code-review item 2570ca391771）：拒写时返回
        None 而非 fn 结果——fn 已在内存生效但记录未落盘，调用方（append /
        append_if_absent / merge_signal）据此把返回按未落地处理，不再把拒写
        伪装成成功（merge_signal 把 None 转译为 (None, False) 元组）。
        默认 False：其余调用方（mark_* 的布尔/计数返回值）行为保持不变。

        拒写原因留痕（code-review item be0d21670e4d）：每次调用入口把
        ``self.last_write_refusal`` 复位为 None，corrupt 拒写分支置为原因串
        ——``skip_unchanged`` 无变更与 corrupt 拒写在 refuse_returns_none=True
        调用方眼里同为 None，调用方读该属性即可区分「在途已存在/无变更」与
        「记录未落盘的拒写」两种语义。每次调用先复位，属性只反映本线程
        最近一次 _mutate；仅诊断用途，不参与任何既有返回值/控制流。

        该属性存储为线程本地（item 6dfd5ad8b7a8）：调用方是在 _mutate
        返回、锁已释放之后才读取，共享实例属性会被并发线程的后继 _mutate
        入口复位抹掉，把拒写误判为在途；线程本地后置位/复位/读取同线程
        不交错，「None=在途 / 非空=拒写」区分在 ThreadingHTTPServer 并发下
        成立。

        跨模块批量改写 MUST 走公开入口 ``update_records``（item
        afc7d7f69279）：本方法属内部实现，签名/参数随时可能内部重构，
        不对跨模块消费者提供稳定承诺。
        """
        with self._thread_lock:
            # 复位与 corrupt 分支的置位均落在本线程的 TLS 槽（item
            # 6dfd5ad8b7a8，前身 item f05f83ca6b6d 只保证锁内不交错）：
            # 调用方在 _mutate 返回、锁释放后才读取，共享实例属性会被并发
            # 线程的后继 _mutate 复位抹掉，破坏 append_if_absent 依赖的
            # 「None=在途 / 非空=拒写」区分；线程本地后互不影响
            self.last_write_refusal = None
            with self._lock() as lf:
                flock_exclusive(lf)
                try:
                    records, corrupt = self._read_unlocked(self.alerts_path, for_write=True)
                    result = fn(records)
                    if skip_unchanged and not result:
                        return result
                    if corrupt:
                        # [fenix-ignore:4c8e1dfdd3f6] mark 族 mutate 全部带 skip_unchanged=True 且 corrupt 读取恒返回空记录，fn 对空记录必返假值并提前 return，本分支对 mark 族不可达，其 False/0 返回值已是如实的「未落盘」信号，不存在假成功
                        # 旧记录整体不可读（已留底取证）：拒绝本次写回
                        # 拒写原因留痕（item be0d21670e4d）：让调用方把本分支
                        # 的 None 与 skip_unchanged 无变更的 None 区分开
                        self.last_write_refusal = "告警文件损坏留底后拒绝写回"
                        if self._logger is not None:
                            self._logger.error(
                                "admin_store",
                                "告警文件损坏留底后拒绝写回（历史不覆盖，"
                                "待人工介入；留底后新告警恢复写入不被拦）",
                            )
                        return None if refuse_returns_none else result
                    trimmed = None
                    if len(records) > MAX_RECORDS:
                        trimmed = records[:-MAX_RECORDS]
                        del records[:-MAX_RECORDS]
                    # 先写回活跃文件、成功后再归档被裁记录（7d9acdee863a）：
                    # 旧顺序先归档后写回，写回失败（如磁盘满 fsync 抛
                    # OSError）上抛时归档已落盘、被裁记录仍留在活跃文件，
                    # 下次 mutate 成功会再次裁剪并归档同一批，归档 JSONL
                    # 出现重复条目；调整后写回失败时归档尚未执行，重试
                    # 不再产生重复归档行
                    self._write_unlocked(records)
                    if trimmed:
                        # 叙事侧车级联删除（upgrade-narrative-to-investigation
                        # 3.4）：被裁告警的补叙侧车同步清理防孤儿堆积，与归档
                        # 同属「写回成功后的级联步骤」——若排在写回前，写回
                        # 失败（如磁盘满 fsync 抛 OSError）时被裁记录仍留在
                        # 活跃文件而侧车已被物理删除不可恢复（6d6ec697e95d）；
                        # 删除失败仅 WARNING 不阻断清理主流程（残留侧车渲染
                        # 按 alert_id 匹配不到即忽略，无害）
                        self._cleanup_narrative_sidecars(trimmed)
                        # 归档与裁剪同锁完成（spec：裁剪与归档之间不得丢
                        # 记录，trimmed 批次在内存持有到归档完成）；归档
                        # 失败仅记日志（D2 软失败）：活跃已正确，仅该批
                        # 归档缺账，不阻断已完成的写回
                        self._archive_unlocked(trimmed)
                    return result
                finally:
                    flock_release(lf)

    # ── 叙事侧车级联清理（upgrade-narrative-to-investigation 3.4）──────

    def _cleanup_narrative_sidecars(self, trimmed: list) -> None:
        """被裁告警的叙事侧车级联删除（.fenix/admin_alerts_narrative/<id>.json）。

        D2 软失败：删除失败仅 WARNING 留痕、绝不抛出——清理主流程（活跃文件
        写回 + 归档）永不被侧车清扫拖挂；残留侧车渲染按 alert_id 匹配不到
        即忽略，仅占磁盘无害。delete_narrative_sidecars 为本模块函数
        （consolidate-alerts-to-ops-page 1.4 自 adjudication_narrative 迁入）。
        """
        try:
            ids = [r.get("id") for r in trimmed if isinstance(r, dict) and r.get("id")]
            if ids:
                delete_narrative_sidecars(self.project_root, ids)
        except Exception as e:
            if self._logger is not None:
                try:
                    self._logger.warning(
                        "admin_store",
                        f"叙事侧车级联删除失败（不阻断清理主流程）: {e}",
                    )
                except Exception:
                    pass

    # ── 归档（add-alerts-archive-and-overview-cache 1.1/1.2）──────

    def _archive_unlocked(self, trimmed: list):
        """被裁记录归档（调用方须已持有文件排他锁，与裁剪同锁防丢记录）。

        D1：JSONL 逐行追加（O(1)，无需读改写整文件——150 条池高频裁剪下
        数组格式每次归档都要全文件重写会放大 IO）；写入顺序即裁剪顺序即
        时间正序。D2 软失败：归档是审计增强不是主数据，写失败（磁盘满/
        权限/路径被目录占位）只记日志不抛出，活跃文件写回主路径永不被
        归档拖挂。追加成功后在同锁内执行归档自身滚动裁剪（上限独立于
        活跃上限，防归档无界增长）。
        """
        if not trimmed:
            return
        try:
            self.archive_path.parent.mkdir(parents=True, exist_ok=True)
            # code-review item 41edb3cbe5f0：追加前锁内探测首建；确为首建时
            # 文件 fsync 后同刷父目录项（与 _write_unlocked 持久化纪律对齐）
            # ——新建文件的目录项不随文件 fd fsync 持久化，掉电归档文件
            # 可能整体消失。非首建追加不付目录 fsync 代价。
            first_create = not self.archive_path.exists()
            with self.archive_path.open("a", encoding="utf-8") as f:
                for rec in trimmed:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())
            if first_create:
                _fsync_parent_dir(self.archive_path)
        except OSError as exc:
            if self._logger is not None:
                self._logger.warning(
                    "admin_store",
                    f"归档写入失败（不阻塞活跃写回）: {type(exc).__name__}: {exc}",
                )
            return
        self._trim_archive_unlocked()
        # 崩溃残留清扫（item c0b5e2f613c7）：归档是低频入口（仅裁剪批发生
        # 时到达），顺手清活跃告警文件 .admin_alerts.*.tmp 超龄残留；归档/
        # 审计自身前缀残留由 _rotate_jsonl_locked 末尾清扫覆盖
        _sweep_stale_tmp_files(self.alerts_path.parent, ".admin_alerts.")

    def _trim_archive_unlocked(self) -> None:
        """归档自身滚动裁剪（调用方须已持有排他锁）：记录数超
        MAX_ARCHIVE_RECORDS 时保留末尾 N 行。实现收敛到模块级
        _rotate_jsonl_locked（与 DisputeAuditStore._trim_unlocked 共用，
        code-review item 3edc4ceba2af）。读取/写失败按无归档处理（不抛出）。"""
        _rotate_jsonl_locked(
            self.archive_path, MAX_ARCHIVE_RECORDS, ".admin_alerts_archive."
        )

    def read_archive(self) -> list:
        """读取归档文件全部记录（存储原序：时间正序，最新在末尾）。

        供归档只读出口（dashboard 数据层 get_archived_activities）使用，
        不与活跃文件合并、不进任何缺省读路径。与写回一致在排他锁内读取
        （滚动裁剪经 rename 整文件替换，无锁并发读最坏读到整文件，容错
        跳过非 JSON 行兜底）；损坏行跳过、缺失/不可读返回空列表。
        """
        if not self.archive_path.exists():
            return []
        out: list = []
        try:
            with self._thread_lock:
                with self._lock() as lf:
                    flock_exclusive(lf)
                    try:
                        out = _read_jsonl_locked(self.archive_path)
                    finally:
                        flock_release(lf)
        except (OSError, UnicodeDecodeError):
            return []
        return out

    # ── 公开 API ─────────────────────────────────────────────────

    def update_records(self, fn):
        """公开批量改写入口：单次排他锁内 读-改-写（fn(records) 原地修改）。

        为「一次锁内跨多条记录批量改写」的跨模块消费者提供公开 API
        （code-review item afc7d7f69279：escalation_chain.migrate_legacy_pending
        原直调私有 _mutate，绕开公开封装，AdminStore 内部重构会静默破坏
        存量迁移）。fn 返回假值仍照常写回（skip_unchanged=False），正常
        写回返回 fn(records) 的结果；corrupt 拒写时返回 None（调用方按未
        落盘处理，可读 last_write_refusal 辨因——item 2b5f3ceb9ba4：显式
        传 refuse_returns_none=True 兑现本契约，拒写不再伪装成 fn 结果）。
        单条/单字段改写请走 append/mark_*/close_* 专用入口。
        """
        return self._mutate(fn, refuse_returns_none=True)

    @staticmethod
    def _normalize_entry(entry: dict) -> dict:
        """补齐 id/created/handled 等默认字段（append / merge_signal 共用）。"""
        rec = dict(entry)
        rec.setdefault("id", uuid.uuid4().hex[:12])
        rec.setdefault("created", _utcnow_iso())
        rec.setdefault("handled", False)
        rec.setdefault("handled_at", None)
        rec.setdefault("severity", "major")
        rec.setdefault("signal_type", None)
        rec.setdefault("spec", None)
        rec.setdefault("description", "")
        rec.setdefault("evidence", None)
        rec.setdefault("action_taken", None)
        rec.setdefault("result", None)
        rec.setdefault("recommended_action", None)
        # evidence 契约恒为字符串（回归 fix-alert-evidence-render-crash）：
        # 写入口把 dict/list 结构化 evidence 序列化为 JSON 串，读侧（Dashboard
        # API / prompt 注入 / 冷却去重）拿到的 evidence 恒为 str 或 None，避免
        # 前端直接渲染对象白屏。字符串原样保留，缺省 None 不序列化为 "null"。
        evidence = rec.get("evidence")
        if evidence is not None and not isinstance(evidence, str):
            rec["evidence"] = json.dumps(evidence, ensure_ascii=False)
        # add-human-adjudication-choices 1.3：告警可选 choices 字段（裁决选项集
        # 快照，写告警时自注册表取）。append/merge_signal 原样透传；非法形态
        # （非列表 / 元素非 dict）归一为 None——读取路径按无选项处理，不抛异常。
        # 去重（merge_signal）只比对 (spec, signal_type, status_hash)，choices
        # 不参与状态变化判定，不会因新字段误判合并；无该字段的存量记录按无
        # 选项兼容读取。
        if "choices" in rec:
            ch = rec.get("choices")
            if not (isinstance(ch, list) and all(isinstance(c, dict) for c in ch)):
                rec["choices"] = None
        # add-provider-validation-alert-governance 4.1：根因标签归一——产生方
        # 入账标注；缺席透传为缺省（读侧容错 unknown）、枚举外脏值归 None（与
        # choices 同款「非法形态归一」，不臆造枚举值）。append/merge_signal
        # 原样落盘；存量无 cause 字段记录由启动首轮回填（backfill_causes）。
        if "cause" in rec and rec.get("cause") is not None:
            if rec.get("cause") not in ALERT_CAUSES:
                rec["cause"] = None
        return rec

    def append(self, entry: dict) -> "dict | None":
        """追加一条记录，补齐 id/created/handled 等默认字段，返回落地后的记录。

        记录顺序：新记录追加到数组末尾（最近在后）。读侧按倒序返回。
        文件损坏留底被下限保护拒写时返回 None——记录未落盘，其 id 不构成
        mark_handled/mark_escalated 的有效锚点，调用方可按未落地处理
        （code-review item 2570ca391771）。
        """
        rec = self._normalize_entry(entry)

        def fn(records: list) -> bool:
            records.append(rec)
            return True

        written = self._mutate(fn, refuse_returns_none=True)
        return rec if written else None

    def append_if_absent(self, entry: dict, is_inflight) -> "dict | None":
        """单次排他锁内完成「在途查重 → 追加」（code-review item 0d7c2ef12e33）。

        旧模式 read_all() 查重后 append() 是 check-then-act：两次独立锁获取
        不原子，ThreadingHTTPServer 并发同参 POST 可都观测到空在飞集并各自
        append，产生重复信号（每个重复消耗一次 Administrator run）。
        ``is_inflight(record)`` 以已读取的记录逐条判定是否在途；无在途才写入。
        返回落地的记录；存在在途（未写）或文件损坏留底被下限保护拒写
        （记录未落盘，item 2570ca391771）时返回 None。
        两种 None 语义经 ``self.last_write_refusal`` 区分（None=在途已存在，
        非空=拒写原因，item be0d21670e4d）。属性线程本地（item
        6dfd5ad8b7a8）：返回后立即读取即得本次调用的拒写状态，不受并发
        _mutate 复位影响。
        """
        rec = self._normalize_entry(entry)

        def fn(records: list) -> bool:
            if any(is_inflight(r) for r in records):
                return False
            records.append(rec)
            return True

        written = self._mutate(fn, skip_unchanged=True, refuse_returns_none=True)
        return rec if written else None

    def append_admin_final(self, signal: dict, disp, error_note: str = "") -> bool:
        """Administrator 处置 final DISPOSITION 记录落账单点（fix-escalation-
        chain-ledger-closure 1.1，design D1）。

        admin_monitor 直接路径（``_worker``）与处置链路径（``_run_admin_phase``）
        共用同一落账助手，字段形状一处定义（防族孪漂移）；disp duck-typed 读
        取（getattr 缺省兜底——不 import agent_runner，admin_store 不反向依赖
        agent_runner，避免环）。字段形状对齐直接路径 _worker final append 全
        字段：signal_type / spec / severity / description（disp.problem，空则
        回落信号描述）/ action_taken / result / recommended_action / summary /
        admin_run_id / escalate / error / failure_evidence / choice_id /
        suggested_choice / choice_payload。

        ``error_note`` 并入 error 字段（非空时以「；」拼接 disp.error 之后）——
        直接路径把 choice 执行失败原因并入 final 记录（fix-global-signal-
        choice-execution 2.2 既有口径）。

        append 失败（异常 / 损坏留底拒写返回 None）返回 False 并 WARN 留痕
        （含 run_id），调用方不阻断——pending 保持由孤儿看护既有语义兜底
        （宁多告警不静默）。落账成功返回 True。
        """
        base_error = str(getattr(disp, "error", "") or "")
        if error_note:
            error = (f"{base_error}；" if base_error else "") + str(error_note)
        else:
            error = base_error
        failure_evidence = getattr(disp, "failure_evidence", None)
        rec = {
            "kind": DISPOSITION,
            "signal_type": signal.get("signal_type"),
            "spec": signal.get("spec") or getattr(disp, "spec", None),
            # code-review item 5241be9219c1：signal 缺键/显式 None（或空串）
            # 回落文档缺省 major——键已存在的 None 会绕过 _normalize_entry
            # 的 setdefault，处置记录 severity 不得落无效空级别（与
            # SIGNAL_SEVERITY.get(type, "major") 的未知值缺省惯例同向）
            "severity": signal.get("severity") or "major",
            # code-review item a260855a3677：与上方 severity 同款 `or ""` 归一
            # ——signal 缺 description 键/显式 None 时键已存在，_normalize_
            # entry 的 setdefault 不生效，落 None 绕过空串缺省契约；处置记录
            # description 恒为字符串（同函数 action_taken/result/recommended_
            # action/summary/error 均已带 or "" 归一，无需另改）。
            "description": (
                getattr(disp, "problem", "") or signal.get("description") or ""
            ),
            "action_taken": getattr(disp, "actions_taken", "") or "",
            "result": getattr(disp, "result", "") or "",
            "recommended_action": (
                (
                    getattr(disp, "recommended_action", "")
                    or signal.get("recommended_action")
                    or ""
                )
                if (getattr(disp, "result", "") or "") == "failed"
                else getattr(disp, "recommended_action", "") or ""
            ),
            "summary": getattr(disp, "summary", "") or "",
            "admin_run_id": str(getattr(disp, "run_id", "") or ""),
            "escalate": bool(getattr(disp, "escalate", False)),
            "error": error,
            # orphaned-state-probe-calibration 1.5：非零退出的可定位失败证据
            # 随 final 记录留痕；无证据时省略（类型守卫防替身注入非 dict 值，
            # 与 _worker 既有口径一致）。
            "failure_evidence": (
                failure_evidence
                if isinstance(failure_evidence, dict) and failure_evidence
                else None
            ),
            # add-human-adjudication-choices 4.2 / fix-admin-choice-payload-
            # and-scenario-pairing 2.1：结构化裁决字段与载荷随 final 记录透传
            # 落盘（空值写 None 保持记录形状稳定，前端按无裁决处理）。
            "choice_id": getattr(disp, "choice_id", "") or None,
            "suggested_choice": getattr(disp, "suggested_choice", "") or None,
            "choice_payload": getattr(disp, "choice_payload", "") or None,
        }
        run_id = rec["admin_run_id"]
        try:
            written = self.append(rec)
        except Exception as e:
            if self._logger is not None:
                self._logger.warning(
                    "admin_store",
                    f"final 处置记录落账失败（run {run_id}）: "
                    f"{type(e).__name__}: {e}——pending 由孤儿看护兜底",
                    {"run_id": run_id, "spec": rec["spec"]},
                )
            return False
        if written is None:
            if self._logger is not None:
                self._logger.warning(
                    "admin_store",
                    f"final 处置记录落账被拒（run {run_id}）: "
                    f"{self.last_write_refusal}——pending 由孤儿看护兜底",
                    {"run_id": run_id, "spec": rec["spec"]},
                )
            return False
        return True

    def merge_signal(self, entry: dict, status_hash: str):
        """沉淀式写入 per-spec 检测信号（admin-signal-consolidation D1）。

        同一 (spec, signal_type, status_hash) 视为「状态未变」：不新增记录、
        仅刷新 last_seen（合并），返回既有记录与 (record, is_new=False)；
        状态变化 / 首见时创建新记录并携带 status_hash / last_seen，
        返回 (record, is_new=True)。

        文件损坏留底被下限保护拒写时返回 (None, False)——记录未落盘
        （code-review item 27c156cb5272），不把内存记录伪装成新沉淀成功，
        调用方须按未落地处理（record is None 即判别依据）。

        ONLY 作用于 kind=signal 的 per-spec 检测记录：
          - 「写入即待唤起」型记录（STORED_SIGNAL_TYPES 由 pm_engine 直接
            append 写入、按 id 摄取 mark_escalated）不参与合并——其 id 是
            mark_escalated 的锚点，被合并/替换会触发该记录被反复摄取；
            且此类记录无 status_hash 字段，天然不会命中合并。
          - kind=escalation / disposition 记录永不参与合并（id 是
            mark_handled / auto_resolve 的闭环锚点，跨事件合并破坏语义）。

        合并仅改写 last_seen：不动 id / created（即 first_seen）/ handled；
        escalated 只允许单调升级（False→True，与 mark_escalated 同方向）——
        节流分支沉淀不会把已唤起过的记录回退为「未唤起」，唤起分支的合并
        会把仅节流沉淀过的记录升级为「已唤起」，绝不在 True→False 方向改写。

        已闭环（handled=True）的同键记录仍是合法合并目标（有意语义，
        item 88ad6b9369d3）：闭环是该沉淀记录的终局判定，同键（同
        status_hash）复发仅刷新其 last_seen，不重开未处理态、不另建新
        记录——状态真正变化（status_hash 变）时自然新建记录承接复发，
        复发可见性由新记录承载；该口径避免人工/自动闭环后被同一状态
        持续重开形成告警重放。

        不修改 append 的全局语义：既有消费方（pm_engine / dashboard UI /
        verify_report 等直接 append 写入）行为完全不变。
        """
        rec = self._normalize_entry(entry)
        rec["status_hash"] = status_hash
        rec.setdefault("last_seen", rec["created"])

        def mutate(records):
            spec = rec.get("spec")
            signal_type = rec.get("signal_type")
            # 倒序找（最新在后，合并目标为最近一条同 hash 记录）
            for existing in reversed(records):
                if existing.get("kind") != SIGNAL:
                    continue
                if existing.get("spec") != spec:
                    continue
                if existing.get("signal_type") != signal_type:
                    continue
                if existing.get("status_hash") != status_hash:
                    continue
                # 状态未变：仅刷 last_seen（first_seen=created 语义保留）
                existing["last_seen"] = _utcnow_iso()
                if rec.get("escalated") and not existing.get("escalated"):
                    existing["escalated"] = True  # 单调升级，绝不回退
                return existing, False
            records.append(rec)
            return rec, True

        written = self._mutate(mutate, refuse_returns_none=True)
        if written is None:
            # 拒写（文件损坏留底）：记录未落盘，返回可判别的 (None, False)
            # 而非把内存元组原样穿透伪装成新沉淀成功（item 27c156cb5272）
            return None, False
        return written

    def read_records(self) -> list:
        """读取全部记录（按存储原序：新记录在数组末尾，不排序）。

        供消费方全量扫描（按 key 幂等去重等与顺序无关的判定）使用，
        避免外部直调内部 ``_read_locked``；损坏/缺失返回空列表。每次
        调用重新解析文件，返回独立列表，与内部状态无共享引用。需要
        「最新的在前」排序视图请用 :meth:`read_all`。
        """
        return self._read_locked()

    def read_all(self) -> list:
        """读取全部记录（最新的在前）。损坏/缺失返回空列表。"""
        records = self._read_locked()
        # str(...) or ""：对 "created" 非字符串脏形态（null/数字等，人工修补/
        # 外部写入）设防，避免 str 与 int 等混排抛 TypeError 打挂全部读路径，
        # 与 latest_resolved_disposition 同口径
        records.sort(key=lambda e: str(e.get("created") or ""), reverse=True)
        return records

    def unhandled(self) -> list:
        """未处理的升级告警（kind=escalation 且未 handled），最新的在前。"""
        return [e for e in self.read_all() if e.get("kind") == ESCALATION and not e.get("handled")]

    def mark_handled(self, alert_id: str) -> bool:
        """将某条告警标记为已处理。返回是否找到并更新。

        匹配面（evo-alert-disposition-closure-linkage 1.1 放宽）：kind=
        ESCALATION（既有人工告警闭环锚点，语义不变），或 disposition-aging
        子集（is_aging_disposition：actor=aging-watch 且 action_taken 以
        aging-escalated: 开头的 DISPOSITION 记录）——dashboard alert-resolve
        端点对 aging 可见性留痕由此获得清账出口（其余 disposition 记录维持
        只读，仅可经处置收尾联动 / 滞留对账 / 指纹收编按链路收口）。既有
        调用方（self_review/token_budget/escalation_chain/family）传的都是
        自身新建 ESCALATION 的 id，id 唯一不会串门，语义无回归。
        """

        def mutate(records):
            changed = False
            for rec in records:
                if rec.get("id") != alert_id:
                    continue
                if rec.get("kind") != ESCALATION and not is_aging_disposition(rec):
                    continue
                if not rec.get("handled"):
                    rec["handled"] = True
                    rec["handled_at"] = _utcnow_iso()
                    changed = True
            return changed

        return self._mutate(mutate, skip_unchanged=True)

    def mark_signal_handled(self, alert_id: str, action_taken=None, result=None,
                            handled: bool = True) -> bool:
        """将某条 kind=SIGNAL 记录标记已处理（add-human-adjudication-choices 4.1）。

        ``mark_handled`` 仅匹配 ESCALATION（既有人工告警闭环锚点，语义不可
        放宽），而配置裁决类信号（build_artifact_paths_missing）写 kind=SIGNAL
        记录——alert-resolve 端点对其经本方法直接更新 handled 族字段。缺省
        调用（不传 action_taken/result）仅改写 handled/handled_at（与
        mark_handled 同集，不伪造 handled_by），已处理条目幂等返回 False；
        留痕字段（action_taken/result）非 None 时已处理条目仍会改写留痕
        并返回 True（见下方 fix-global-signal-choice-execution 2.3 段），
        重复执行返回 True 不代表「未命中任何记录」。

        fix-global-signal-choice-execution 2.3：留痕与闭环解耦——
        - ``action_taken`` / ``result`` 非 None 时一并写入告警记录（choice
          执行的动作名与成败终态留痕；此前恒为 null）；
        - ``handled=False`` 只留痕不置 handled/handled_at（choice 执行失败
          路径专用：信号保留待重审，MUST NOT 闭环）；
        - 缺省调用（仅 alert_id）行为与历史完全一致：置 handled=true，已处理
          条目幂等返回 False（既有调用点不传参零行为变化）。
        """

        def mutate(records):
            changed = False
            for rec in records:
                if rec.get("id") == alert_id and rec.get("kind") == SIGNAL:
                    if handled and not rec.get("handled"):
                        rec["handled"] = True
                        rec["handled_at"] = _utcnow_iso()
                        changed = True
                    if action_taken is not None:
                        rec["action_taken"] = action_taken
                        changed = True
                    if result is not None:
                        rec["result"] = result
                        changed = True
            return changed

        return self._mutate(mutate, skip_unchanged=True)

    # ── Arbiter 零噪音分层（add-arbiter-lane 4.3）───────────────────────

    def arbiter_resolve(self, alert_id: str, *, summary: str, evidence_ref: str,
                        run_id: str = "") -> bool:
        """Arbiter 自主处置成功：原告警原位终态化（resolved_by=arbiter）。

        只改写既有 ESCALATION 条目的闭环字段（handled/handled_at/handled_by/
        resolved_by/action_taken/arbiter），MUST NOT 新增告警条目、不进 pending
        （零噪音：处置成功对用户不可感知，design「自主处置零用户可感知告警」）。
        条目本就 handled 时幂等返回 False（同 mark_handled 口径）。
        """

        def mutate(records):
            changed = False
            for rec in records:
                if rec.get("id") == alert_id and rec.get("kind") == ESCALATION:
                    if not rec.get("handled"):
                        rec["handled"] = True
                        rec["handled_at"] = _utcnow_iso()
                        rec["handled_by"] = "arbiter"
                        rec["resolved_by"] = "arbiter"
                        rec["action_taken"] = str(summary or "")[:2000]
                        rec["arbiter_evidence"] = str(evidence_ref or "")[:2000]
                        if run_id:
                            rec["arbiter_run_id"] = str(run_id)
                        changed = True
            return changed

        return self._mutate(mutate, skip_unchanged=True)

    def arbiter_upgrade(self, alert_id: str, *, summary: str,
                        recommended_action: str, run_id: str = "",
                        reason: str = "") -> bool:
        """Arbiter 升级：裁决包同 alert_id 原位静默更新 + 推 pending。

        只改写既有条目（MUST NOT 新增告警条目）：调查报告摘要/推荐动作/
        arbiter 元数据注入原条目，handled 翻回 False 使条目进入 pending 人工
        队列（原 minor 级 mark_handled 的知情闭环被升级推翻——升级语义压过
        知情语义）；handled_at 与 handled_by 一并清理，上一轮闭环署名
        （auto-resolve / arbiter 等）不残留。调查报告全文在 narrative 槽位 sidecar（write_narrative_sidecar
        model="arbiter"），本方法只落摘要与指针，防告警存储被全文撑爆。
        """

        def mutate(records):
            changed = False
            for rec in records:
                if rec.get("id") == alert_id and rec.get("kind") == ESCALATION:
                    rec["handled"] = False
                    rec.pop("handled_at", None)
                    # 重开分支同步清闭环署名（与 handled_at 同口径）：此前经
                    # auto-resolve / arbiter 等闭环过的条目不带旧 handled_by
                    # 残留，按 handled_by 审计的消费面不误读为已闭环
                    # （item 722c25bce3d4）
                    rec.pop("handled_by", None)
                    rec["arbiter_upgrade"] = {
                        "summary": str(summary or "")[:2000],
                        "recommended_action": str(recommended_action or "")[:2000],
                        "reason": str(reason or "")[:500],
                        "run_id": str(run_id or ""),
                        "upgraded_at": _utcnow_iso(),
                        "resolved_by": "arbiter",
                    }
                    if str(recommended_action or "").strip():
                        rec["recommended_action"] = str(recommended_action)[:2000]
                    changed = True
            return changed

        return self._mutate(mutate, skip_unchanged=True)

    def mark_escalated(self, alert_id: str) -> bool:
        """将某条信号标记为已唤起 Administrator（escalated=True）。

        供「写入即待唤起」型信号（family_explosion：pm_engine 直接落库、由
        AdminMonitor 摄取唤起）去重使用：同记录只唤起一次。
        返回是否找到并更新。
        """

        def mutate(records):
            changed = False
            for rec in records:
                # 仅锚定 kind=SIGNAL，与 mark_handled（ESCALATION）/
                # mark_signal_handled（SIGNAL）同族判据对齐，避免把 escalation
                # 等非 signal 记录误标 escalated 并触发无谓写回
                if rec.get("id") == alert_id and rec.get("kind") == SIGNAL:
                    if not rec.get("escalated"):
                        rec["escalated"] = True
                        changed = True
            return changed

        return self._mutate(mutate, skip_unchanged=True)

    def mark_all_handled(self) -> int:
        """将所有未处理升级告警标记为已处理。返回处理数量。"""

        def mutate(records):
            changed = 0
            for rec in records:
                if rec.get("kind") == ESCALATION and not rec.get("handled"):
                    rec["handled"] = True
                    rec["handled_at"] = _utcnow_iso()
                    changed += 1
            return changed

        return self._mutate(mutate, skip_unchanged=True)

    @staticmethod
    def _build_resolve_notes(resolutions: list) -> dict:
        """构建 id -> resolve_note 映射（auto_resolve 族写回路径共用单点实现）。

        id 脏形态防御（34b34c9f4a4b）：非 str id（人工修补/外部误写）作
        字典键或成员探测会抛 TypeError: unhashable type——notes 构建失败或
        整批读-改-写原子回滚，自动收口整轮失效、在队条目持续滞留 pending。
        与 close_escalations_by_chain 的 chain 脏形态防御（7f00ca0baf37）
        同款 isinstance 口径：非 str 脏值按不可匹配处理，脏形态记录跳过
        自动收口而非打挂整批。

        code-review item 7137914ac84e：auto_resolve / auto_self_heal /
        auto_resolve_claim 三处收敛至此防复制粘贴漂移。
        """
        notes = {}
        for r in resolutions or []:
            rid = r.get("id") if isinstance(r.get("id"), str) else None
            if rid:
                notes[rid] = r.get("resolve_note") or ""
        return notes

    def auto_resolve(self, resolutions: list) -> int:
        """批量自动闭环升级告警（add-alert-auto-resolve D3/D6）。

        resolutions 为 alert_lifecycle.find_resolvable 的输出：
        [{'id', 'spec', 'resolve_note'}]。仅改写 handled 族字段：
          handled=True、handled_by="auto-resolve"、handled_at=解除时刻、
          resolve_note=解除依据。不触碰其余字段，不伪造人工处理记录。

        evo-add-signal-subject-terminal-close 2.2：kind 门放宽到
        escalation+signal——spec 附着条件族的 kind=signal 记录（blocked_stuck
        等）随主体终态收口经同一写回路径落账，handled_by 沿用既有
        AUTO_RESOLVE_BY；收口注记由判定端随 resolve_note 传入（含主体终态/
        解除时刻），本端只透传不另造内容。

        MUST 跳过 handled=True 条目（人工记录不可覆盖）；单次排他锁内完成
        读-改-写（复用既有原子写与 .lock）；无可闭环条目时零写回（mtime 不变）。
        返回实际闭环数量。
        """
        notes = self._build_resolve_notes(resolutions)
        if not notes:
            return 0

        def mutate(records):
            changed = 0
            resolved_at = _utcnow_iso()
            for rec in records:
                rid = rec.get("id") if isinstance(rec.get("id"), str) else None
                if rid not in notes:
                    continue
                if rec.get("kind") not in (ESCALATION, SIGNAL):
                    continue  # disposition 等其余 kind 不经本路径写回
                if rec.get("handled"):
                    continue  # 人工/既有处理记录不可覆盖
                rec["handled"] = True
                rec["handled_by"] = AUTO_RESOLVE_BY
                rec["handled_at"] = resolved_at
                rec["resolve_note"] = notes[rid]
                changed += 1
            return changed

        return self._mutate(mutate, skip_unchanged=True)

    def auto_self_heal(self, resolutions: list) -> int:
        """批量自愈收口瞬态告警（add-alert-self-heal-marking design D3）。

        resolutions 为 alert_lifecycle.find_self_healable 的输出：
        [{'id', 'spec', 'resolve_note'}]。与既有 auto_resolve 并列的独立
        写回路径（不复用不改其语义），扩张点仅一处：可关闭 kind ∈
        {escalation, signal} 的未 handled 条目。仅改写 handled 族字段：
          handled=True、handled_by="auto-self-heal"、handled_at=收口时刻、
          resolve_note=安静证据（「已自愈：」前缀）。

        MUST 跳过 handled=True 条目（人工记录不可覆盖）；MUST NOT 触碰
        disposition 记录本体（result/status 逐位不变——AdminMonitor 生效核查
        的 fail-closed「不补记 resolved」契约完整保留，自愈收口的只是人工
        待处理队列里的人脸条目）；单次排他锁内完成读-改-写（复用既有原子
        写与 .lock）；无可自愈条目时零写回（mtime 不变）。返回实际收口数量。
        """
        notes = self._build_resolve_notes(resolutions)
        if not notes:
            return 0

        def mutate(records):
            changed = 0
            healed_at = _utcnow_iso()
            for rec in records:
                rid = rec.get("id") if isinstance(rec.get("id"), str) else None
                if rid not in notes:
                    continue
                if rec.get("kind") not in (ESCALATION, SIGNAL):
                    continue  # disposition 记录本体不可触碰
                if rec.get("handled"):
                    continue  # 人工/既有处理记录不可覆盖
                rec["handled"] = True
                rec["handled_by"] = AUTO_SELF_HEAL_BY
                rec["handled_at"] = healed_at
                rec["resolve_note"] = notes[rid]
                changed += 1
            return changed

        return self._mutate(mutate, skip_unchanged=True)

    def close_escalations_for_run(self, admin_run_id: str, resolve_note: str) -> int:
        """关闭某 admin run 名下的全部未处理升级告警（随最终处置闭环）。

        典型场景：AdminMonitor 孤儿看护在处置进行中误判 pending 超时（升级
        escalation 带同 admin_run_id），随后 run 正常完成落最终 disposition——
        误报 escalation 若无人关闭，dashboard 处置卡片永久显示「需人工决策」
        与 result=resolved 矛盾，且 unhandled_for 节流会压制该 spec 后续同型
        告警。仅改写 handled 族字段并附 close_cause 成因标记（6aec6b094174：
        handled_by 沿用 AUTO_RESOLVE_BY 与 auto_resolve 同署，审计按
        close_cause=CLOSED_BY_DISPOSITION 区分「随处置收口」与「解除条件
        命中」两类闭环，不依赖 resolve_note 文本）；已处理条目不可覆盖。
        返回关闭数量。
        """
        if not admin_run_id:
            return 0

        def mutate(records):
            changed = 0
            closed_at = _utcnow_iso()
            for rec in records:
                if (
                    rec.get("kind") == ESCALATION
                    and not rec.get("handled")
                    and rec.get("admin_run_id") == admin_run_id
                ):
                    rec["handled"] = True
                    rec["handled_by"] = AUTO_RESOLVE_BY
                    rec["handled_at"] = closed_at
                    rec["resolve_note"] = resolve_note
                    # 显式成因标记（6aec6b094174）：handled_by 与 auto_resolve
                    # 同署，审计按本字段区分随处置收口与条件族自动闭环
                    rec["close_cause"] = CLOSED_BY_DISPOSITION
                    changed += 1
            return changed

        return self._mutate(mutate, skip_unchanged=True)

    def close_dispositions_for_run(self, admin_run_id: str, resolve_note: str) -> int:
        """关闭某 admin run 名下的全部未处理 disposition 记录（随最终处置闭环）。

        evo-alert-disposition-closure-linkage 1.1（R2，镜像
        close_escalations_for_run 的匹配与 close_cause 审计写法）：处置收尾
        result 为 resolved/partially-resolved 时由 AdminMonitor 在
        append_admin_final 之后调用，同 admin_run_id 组的 pending 处置中标记
        与终态处置记录一并收口——终态 resolved 记录在册而同组 pending 占位
        仍挂未处理队列的矛盾形态不再依赖人工逐条清账。仅改写 handled 族字段
        并附 close_cause=CLOSED_BY_DISPOSITION 成因标记（handled_by 沿用
        AUTO_RESOLVE_BY 与 auto_resolve 同署，审计按 close_cause 区分闭环族）；
        已处理条目不可覆盖。

        匹配口径 = kind=DISPOSITION 且 admin_run_id 精确相等；无 admin_run_id
        的记录（aging 升级痕迹等）不纳入本路径（归终态预检 close_aging_
        disposition_traces / 指纹收编 auto_resolve_claim 面），入参
        admin_run_id 为空返回 0。返回关闭数量。
        """
        if not admin_run_id:
            return 0

        def mutate(records):
            changed = 0
            closed_at = _utcnow_iso()
            for rec in records:
                if (
                    rec.get("kind") == DISPOSITION
                    and not rec.get("handled")
                    and rec.get("admin_run_id") == admin_run_id
                ):
                    rec["handled"] = True
                    rec["handled_by"] = AUTO_RESOLVE_BY
                    rec["handled_at"] = closed_at
                    rec["resolve_note"] = resolve_note
                    # 显式成因标记：审计按本字段区分随处置收口与条件族自动闭环
                    rec["close_cause"] = CLOSED_BY_DISPOSITION
                    changed += 1
            return changed

        return self._mutate(mutate, skip_unchanged=True)

    def close_dispositions_with_resolved_siblings(self) -> int:
        """既有滞留 disposition 幂等对账（evo-alert-disposition-closure-linkage
        2.1，R7）。

        close_dispositions_for_run 只在 run 收尾时触发，对已完成的历史 run
        不回溯——「组内终态已 resolved、记录仍挂未处理」的存量滞留链由本
        对账补齐。按 admin_run_id 分组（无 admin_run_id 的记录不参与，归
        aging 痕迹面 close_aging_disposition_traces），组内存在 result ∈
        (resolved, partially-resolved) 的终态记录时，关闭该组全部未 handled
        的 disposition（pending 中标记与终态记录本体一并纳入）；组内终态仅
        failed/escalated（人工仍需知情）、或无终态兄弟的在飞组逐位保留。

        幂等：只改 handled 族字段、已 handled 条目逐位不动，挂 AdminMonitor
        巡检每轮重跑零写回（mtime 不变）。写 close_cause=
        CLOSED_BY_SIBLING_RECONCILE 与 resolve_note 注记（handled_by 沿用
        AUTO_RESOLVE_BY 同署惯例）。返回关闭数量。
        """
        resolved_results = ("resolved", "partially-resolved")

        def mutate(records):
            # 第一遍：按组判定应收口 id 集（组级判据，组内 resolved 终态
            # 兄弟在册才收口；failed/escalated-only 组与在飞组整组保留）。
            groups: dict = {}
            for rec in records:
                if rec.get("kind") != DISPOSITION:
                    continue
                rid = rec.get("admin_run_id")
                if not isinstance(rid, str) or not rid:
                    continue  # 无 admin_run_id（aging 痕等）不参与对账
                groups.setdefault(rid, []).append(rec)
            close_ids = set()
            for members in groups.values():
                if not any(m.get("result") in resolved_results for m in members):
                    continue
                for m in members:
                    mid = m.get("id")
                    if isinstance(mid, str) and mid and not m.get("handled"):
                        close_ids.add(mid)
            if not close_ids:
                return 0
            # 第二遍：统一收口（同一次 _mutate 内，无跨读竞态）。id 脏形态
            # 守卫（a828ac03886b）：非 str id（人工修补/外部误写）对 set 成员
            # 探测会抛 TypeError: unhashable type 打挂整批读-改-写，与
            # auto_resolve 族 isinstance 口径一致——脏形态记录按不可匹配跳过。
            changed = 0
            closed_at = _utcnow_iso()
            for rec in records:
                rid = rec.get("id") if isinstance(rec.get("id"), str) else None
                if (
                    rec.get("kind") == DISPOSITION
                    and not rec.get("handled")
                    and rid in close_ids
                ):
                    rec["handled"] = True
                    rec["handled_by"] = AUTO_RESOLVE_BY
                    rec["handled_at"] = closed_at
                    rec["resolve_note"] = (
                        "滞留对账: 同 run 组存在 resolved/partially-resolved "
                        "终态兄弟记录，按 admin_run_id 幂等收口"
                    )
                    rec["close_cause"] = CLOSED_BY_SIBLING_RECONCILE
                    changed += 1
            return changed

        return self._mutate(mutate, skip_unchanged=True)

    def close_aging_disposition_traces(self, alert_id: str, resolve_note: str) -> int:
        """静默闭合某源告警名下 aging 派生的未处理 DISPOSITION 痕迹（R4/2.2）。

        主体 spec 已终态时升级器跳过升级，其此前留下的 aging 可见性痕迹
        失去存活依据——由本方法按 alert_id=源告警 id + is_aging_disposition
        （actor=aging-watch 且 action_taken 以 aging-escalated: 开头）双条件
        定位闭合，写 resolve_note 与 close_cause=CLOSED_BY_TERMINAL_SPEC
        留痕（handled_by 沿用 AUTO_RESOLVE_BY 同署惯例）。MUST NOT 触碰源
        escalation/signal——源告警是否仍需人工判断不由主体终态单独决定；
        其余 disposition 记录（人工处置留痕本体等）不在匹配面内。已 handled
        条目不可覆盖，重复调用幂等零写回。返回闭合数量。
        """
        if not alert_id:
            return 0

        def mutate(records):
            changed = 0
            closed_at = _utcnow_iso()
            for rec in records:
                if rec.get("alert_id") != alert_id:
                    continue
                if rec.get("handled") or not is_aging_disposition(rec):
                    continue
                rec["handled"] = True
                rec["handled_by"] = AUTO_RESOLVE_BY
                rec["handled_at"] = closed_at
                rec["resolve_note"] = resolve_note
                rec["close_cause"] = CLOSED_BY_TERMINAL_SPEC
                changed += 1
            return changed

        return self._mutate(mutate, skip_unchanged=True)

    def close_escalations_by_chain(self, signature: str, resolve_note: str) -> int:
        """收口某链签名名下的全部未处理上升件（处置链闭环自动收口）。

        add-escalation-chain-admin-arbiter 4.1：链上任一级后续成功闭环时，
        本签名此前升到人工队列的在队上升件随之自动收口。匹配口径 = 记录
        ``chain.signature`` 关联键（链终点写入，add-escalation-chain-admin-
        arbiter 1.3）——精确对账本链处置史，不按 spec/signal_type 宽匹配
        （避免误收口同 spec 其他信号族的人工件）。close_cause=CLOSED_BY_CHAIN
        与随处置收口（CLOSED_BY_DISPOSITION）、条件族自动闭环（无
        close_cause）三分审计。已处理条目不可覆盖。返回关闭数量。
        """
        if not signature:
            return 0

        def mutate(records):
            changed = 0
            closed_at = _utcnow_iso()
            for rec in records:
                # chain 脏形态防御（7f00ca0baf37）：非 dict 真值（人工修补/
                # 外部误写）原取值抛 AttributeError，整批读-改-写原子回滚致
                # 同签名全部在队上升件收口失败滞留；与 host_change_paths/
                # choices 同款 isinstance 口径，脏形态按无链痕处理不匹配。
                chain = rec.get("chain")
                sig = str(chain.get("signature") or "") if isinstance(chain, dict) else ""
                if (
                    rec.get("kind") == ESCALATION
                    and not rec.get("handled")
                    and sig == signature
                ):
                    rec["handled"] = True
                    rec["handled_by"] = AUTO_RESOLVE_BY
                    rec["handled_at"] = closed_at
                    rec["resolve_note"] = resolve_note
                    # 显式成因标记：审计按本字段区分链上收口与随处置收口
                    rec["close_cause"] = CLOSED_BY_CHAIN
                    changed += 1
            return changed

        return self._mutate(mutate, skip_unchanged=True)

    def close_alerts_for_deleted_spec(self, spec: str, resolve_note: str,
                                      handled_by: str = SPEC_SOFT_DELETED_BY) -> int:
        """SPEC 软删除联动关闭该 spec 名下的全部未处理告警。

        add-spec-softdelete-alert-linkage 1.1：软删除成功即联动关闭
        admin_alerts.json 中 ``spec`` 字段等于该 spec 名的全部未处理告警
        （kind=escalation 与 kind=signal 同治）——主体消失后这些告警失去
        可处置性（其推荐的 abandon 此后只会 found=False）。与 auto_resolve
        并列的独立写回路径（不复用不改其语义），仅改写 handled 族字段：
          handled=True、handled_by=handled_by 参数（缺省 SPEC_SOFT_DELETED_
          BY）、handled_at=联动时刻、resolve_note=删除事实与归档去向注记
        （由调用方按删除形态传入：目录迁移形态含归档目录名，目录缺失仅清
        状态形态如实注记无目录）。

        evo-alert-disposition-closure-linkage 2.3（R5）：``handled_by`` 参数
        供 SPEC 归档通道（archive_spec / bin/fenix_archive.py）以
        SPEC_ARCHIVED_BY 署名复用同一关闭谓词——关闭面与匹配口径完全一致，
        仅署名与注记区分「归档事件驱动」与「软删除事件驱动」，审计不得把
        归档误读为已软删除。缺省值保持软删除通道既有语义零变化。

        匹配口径 = ``spec`` 字段精确匹配（不解析 description 自然语言）；
        ``spec`` 为空/``global`` 的全局条目经 ``is_global_spec`` 单源谓词跳过
        （fix-global-signal-choice-execution 同款判定，无具体 spec 可联动）。
        MUST 跳过 handled=True 条目（人工历史与既有自动闭环记录逐位不动）；
        MUST NOT 触碰 disposition 记录本体、MUST NOT 新增告警条目；单次排他
        锁内完成读-改-写（复用既有原子写与 .lock）；零命中零写回（mtime
        不变）。返回实际关闭数量。
        """
        # 延迟导入防环：core/admin_store 是叶子，is_global_spec 判定单源在
        # dashboard 层 choices 注册表（fix-global-signal-choice-execution 1.2）；
        # 调用时刻两模块均已加载完毕，无 import 期环。
        from core.dashboard.data.adjudication_choices import is_global_spec

        if is_global_spec(spec):
            return 0

        def mutate(records):
            changed = 0
            closed_at = _utcnow_iso()
            for rec in records:
                if (
                    rec.get("kind") in (ESCALATION, SIGNAL)
                    and not rec.get("handled")
                    and rec.get("spec") == spec
                ):
                    rec["handled"] = True
                    rec["handled_by"] = handled_by
                    rec["handled_at"] = closed_at
                    rec["resolve_note"] = resolve_note
                    changed += 1
            return changed

        return self._mutate(mutate, skip_unchanged=True)

    def latest_signal(
        self,
        spec: Optional[str],
        signal_type: str,
        within_minutes: float,
        severity: Optional[str] = None,
    ) -> Optional[dict]:
        """返回最近一条匹配（spec, signal_type）的记录，供节流判断。

        within_minutes 内存在 → 返回该记录；否则返回 None。
        severity 非空时仅匹配同 severity 记录（code-review 0f93a03ce73c）：
        同 signal_type 内混布多级记录时（如 stale_code 同族含 info 留痕与
        warning 升级），低危记录不得遮蔽高危事件的窗口去重——升级类调用方
        传自身 severity，良性留痕不参与命中判定。缺省 None 保持既有全量
        匹配语义，既有调用点不受影响。
        spec 为 None 时仅匹配 spec=None 的 daemon 级记录（per-spec 记录
        一律跳过，避免污染 daemon 级冷却窗口）。

        窗口锚点 = max(created, last_seen)（admin-signal-consolidation D1）：
        状态沉淀后 created 停在首次触发、同状态续报只刷 last_seen——若仍按
        created 判定窗口，一旦超过 cooldown 便不再命中、节流失效、每轮巡检
        重新唤起 Administrator（比现状更烧钱）。无 last_seen 的历史记录
        （本特性前写入）仍按 created 判定。该 API 有 4 处外部调用点
        （dispatch_stalled / instant_fail_storm / transient_break_storm /
        verify 告警），其窗口语义不变：escalation/disposition 记录不带
        last_seen，仍按 created 判定。
        """
        if within_minutes <= 0:
            return None
        now = time.time()
        cutoff = now - within_minutes * 60
        best = None
        for rec in self.read_all():
            if rec.get("signal_type") != signal_type:
                continue
            if severity is not None and rec.get("severity") != severity:
                continue
            if rec.get("kind") not in (SIGNAL, ESCALATION, DISPOSITION, INFO):
                # 四种 kind 已是 admin_alerts.json 全部在册记录（见模块 docstring），
                # 此过滤对正常记录恒放行；保留仅作前瞻性防御，拦截人工修补/
                # 外部工具写入的未知或缺失 kind（code-review c78e3230828e）。
                # evo-reduce-stale-code-selfheal-noise 2.1：INFO 加入白名单——
                # 否则 info 级 stale_code 留痕对 latest_signal 不可见，60 分钟
                # 窗口去重对 info 级整体失效，高频提交下每次 daemon 轮换重启
                # 都重复成条，降噪目标落空。
                continue
            rec_spec = rec.get("spec")
            if spec is not None and rec_spec != spec:
                continue
            if spec is None and rec_spec is not None:
                continue
            # SPEC-B 批③：解析收拢 parse_ts（唯一入口，失败 None 同路 continue）。
            # 存量 created 恒为 aware（_utcnow_iso）；naive 防御分支按唯一策略
            # （本地）解读，原显式 naive→UTC 退役。
            created = parse_ts(rec.get("created") or "")
            if created is None:
                continue
            anchor = created
            last_seen_str = rec.get("last_seen")
            if last_seen_str:
                last_seen = parse_ts(str(last_seen_str))
                if last_seen is not None:
                    anchor = max(created, last_seen)  # 防御：异常数据下取更大者
                # last_seen 不可解析时回退 created（与原 except-pass 同路）
            if anchor.timestamp() < cutoff:
                continue
            if best is None or anchor > best["_anchor"]:
                rec["_anchor"] = anchor
                best = rec
        if best is not None:
            best.pop("_anchor", None)
        return best

    def latest_resolved_disposition(
        self,
        spec: str,
        signal_type: str,
    ) -> Optional[dict]:
        """返回（spec, signal_type）最近一条「成功处置」记录或 None。

        stuck-signal-hygiene D3：仅匹配 kind=DISPOSITION 且 result∈
        {resolved, partially-resolved}——处置成功（根因已修复）后，同信号
        在静默窗口内不复发。

        不复用 latest_signal（fix-latest-resolved-disposition-scope）：后者
        匹配 kind∈{SIGNAL, ESCALATION, DISPOSITION} 且不按 result 过滤，会把
        failed/pending disposition 误当成功处置；且其窗口语义（created 停在
        首次触发）用于静默期会把首见时间误当处置时刻，静默窗口大幅错位。
        本查询返回最近一条匹配记录的**原始 created**（处置时刻 = 记录写入时），
        不计算 last_seen——处置记录不带 last_seen（merge_signal 不作用于
        disposition），created 即处置时刻。

        Args:
            spec: spec 名（必须有值；处置记录恒带 spec，不做 daemon 级匹配）
            signal_type: 信号类型（如 stuck）

        Returns: 匹配记录 dict（含 created，供静默窗口计算）；无匹配返回 None。
        """
        best = None
        for rec in self.read_all():
            if rec.get("kind") != DISPOSITION:
                continue
            if rec.get("signal_type") != signal_type:
                continue
            if rec.get("spec") != spec:
                continue
            if rec.get("result") not in ("resolved", "partially-resolved"):
                continue
            # str(...) 归一与 read_all 同口径：created 非字符串脏形态不抛 TypeError
            if best is None or str(rec.get("created") or "") > str(
                best.get("created") or ""
            ):
                best = rec
        return best

    def unhandled_for(self, spec: Optional[str], signal_type: str) -> Optional[dict]:
        """返回（spec, signal_type）对应的未处理升级告警（若有）。

        Administrator 无法处置升级为人类告警后，同信号不再重复唤起。

        仅匹配 kind=ESCALATION——不匹配 kind=signal（kind=signal 记录的
        未处理判定见 unhandled_signal_for）。
        """
        for rec in self.read_all():
            if rec.get("kind") != ESCALATION or rec.get("handled"):
                continue
            if rec.get("signal_type") != signal_type:
                continue
            rec_spec = rec.get("spec")
            if spec is None and rec_spec is not None:
                continue
            if spec is not None and rec_spec != spec:
                continue
            return rec
        return None

    def unhandled_signal_for(self, spec: Optional[str], signal_type: str) -> Optional[dict]:
        """返回（spec, signal_type）对应的未处理信号记录（若有），供孤儿处置重派判定。

        admin-disposition-reschedule：匹配 kind=SIGNAL ∧ 非 handled ∧
        signal_type 相等 ∧ spec 严格相等 ∧ escalated 为真——返回最新一条
        命中（read_all 已按 created 倒序）。未找到返回 None。

        与 unhandled_for 同结构，但作用于 kind=signal 记录：
        - unhandled_for 匹配 kind=ESCALATION（人工告警去重）
        - unhandled_signal_for 匹配 kind=SIGNAL ∧ escalated=true（底层信号回溯）

        escalated=true 口径：仅在实际唤起 Administrator 时（节流通过）才以
        escalated=true 落信号记录，节流分支落 escalated=False。以 escalated=true
        匹配可避免为「从未唤起过的节流沉淀记录」发起重派。

        spec 严格相等：实测现有信号记录 spec 全部非 None（spec=None 只出现在
        kind=escalation），不做宽松匹配。
        """
        for rec in self.read_all():
            if rec.get("kind") != SIGNAL:
                continue
            if rec.get("handled"):
                continue
            if not rec.get("escalated"):
                continue
            if rec.get("signal_type") != signal_type:
                continue
            rec_spec = rec.get("spec")
            if spec is None and rec_spec is not None:
                continue
            if spec is not None and rec_spec != spec:
                continue
            return rec
        return None

    # ── add-provider-validation-alert-governance 4.x：根因标签 / supersede ──

    def has_unhandled_fingerprint(self, signal_type: str, fingerprint: str) -> bool:
        """存在同 (signal_type, fingerprint) 的未处理 signal 记录。

        加载路径 provider 引用校验告警的「指纹（角色+坏名集合）」一次性去重
        判据（task 1.2，design Risks）：查账本而非进程内存——持久化跟随告警
        账本，daemon 重启不重发；修复后指纹消失由 auto_resolve_by_type_
        fingerprint 复位。fingerprint 缺失（None）的记录不参与匹配。
        查询参数硬拒：fingerprint 非真值（None/空串）直接返回 False
        （item 1e701a5a704e，与 close_escalations_for_run 对空 admin_run_id
        的硬拒同款）——否则指纹字段缺失的记录会精确相等命中，与上文承诺
        相反；现网唯一调用方（config 加载路径）恒传拼接出的非空指纹。
        """
        if not fingerprint:
            return False
        for rec in self.read_records():
            if rec.get("kind") != SIGNAL or rec.get("handled"):
                continue
            if rec.get("signal_type") != signal_type:
                continue
            if rec.get("fingerprint") != fingerprint:
                continue
            return True
        return False

    def auto_resolve_by_type_fingerprint(
        self, signal_type: str, active_fps: set, resolve_note: str
    ) -> int:
        """指纹消失自动复位：未处理同类型 signal 记录指纹不在活跃集 → auto-resolve。

        加载路径校验告警的复位半边（task 1.2）：当前校验报告的活跃指纹集外
        的未处理记录批量收口（handled_by=AUTO_RESOLVE_BY，与条件族自动闭环
        同署），单事务一次读改写；零命中时 skip_unchanged 跳过写回（mtime
        不变）。fingerprint 缺失（None/空串）的记录不参与复位（item
        a9220a69da9e，与 has_unhandled_fingerprint 查询侧「缺失指纹不参与
        匹配」同口径——缺失指纹非本机制发射形态，发射方恒写 role:names
        形态指纹，照缺失处理即不误收口）。返回复位条数。
        """

        def mutate(records: list) -> int:
            n = 0
            for rec in records:
                if rec.get("kind") != SIGNAL or rec.get("handled"):
                    continue
                if rec.get("signal_type") != signal_type:
                    continue
                fp = rec.get("fingerprint")
                if not fp or not isinstance(fp, str):
                    continue  # 缺失/非 str 脏指纹不参与复位（查询侧同口径，
                    # 同 _build_resolve_notes 34b34c9f4a4b isinstance 守卫家族）
                if fp in active_fps:
                    continue
                rec["handled"] = True
                rec["handled_at"] = _utcnow_iso()
                rec["handled_by"] = AUTO_RESOLVE_BY
                rec["resolve_note"] = resolve_note
                n += 1
            return n

        return int(self._mutate(mutate, skip_unchanged=True) or 0)

    def auto_resolve_claim(self, signal_type: str, resolutions: list) -> int:
        """指纹入库认领自动核销（evo-add-stray-wip-claim-reconcile 2.2）。

        maintree_stray_wip_stale 族升级条目的消费端核销：人工以提交认领
        主树直改形态（指纹文件集全部被基线后提交覆盖且工作区该集合
        clean）后，由 stray_wip 周期盘点探测命中并经本路径写回。白名单
        形态照 auto_resolve_by_type_fingerprint 单族先例：调用方显式传入
        本族 signal_type，方法只核销 kind=SIGNAL、signal_type 全等、未
        handled 的记录——姊妹 info 信号一律不可经本路径写回。

        evo-alert-disposition-closure-linkage 1.3（R3）：kind 门对批内
        kind=DISPOSITION 的条目放宽——指纹收编入库时，与命中链关联的
        aging 派生未处理 disposition 条目随批收口或注记。放宽面仅限调用方
        （stray_wip._claim_reconcile_locked）显式传入的本批 id（aging 痕
        经 alert_id→同族 escalation→「指纹=」token 关联到已命中 signal 后
        才并入 resolutions，非关联条目不入批）；handled 条目仍不可覆盖。
        未经关联链校验的 disposition 条目不入批即不受影响，非 aging 子集
        的 disposition 留痕本体仍无差别只读。

        resolutions: [{'id', 'resolve_note'}]（id 为条目锚点；resolve_note
        由判定端随条目传入，含认领覆盖提交 SHA 与转向话术「人工已以提交
        认领主树直改形态，请确认是否仍需建立 worktree 车道」——消费端
        核销与人工后续裁决分离；disposition 条目的注记含覆盖提交 SHA 与
        人工追认位）。仅改写 handled 族字段（handled=True、
        handled_by=CLAIM_RESOLVE_BY、handled_at、resolve_note），不触碰
        其余字段，不伪造人工处理记录；MUST 跳过 handled=True 条目（与
        auto_resolve 同款「人工/既有处理记录不可覆盖」）；单次排他锁内
        读-改-写，无可核销条目零写回（mtime 不变）。返回实际核销条数。
        """
        notes = self._build_resolve_notes(resolutions)
        if not notes:
            return 0

        def mutate(records: list) -> int:
            n = 0
            resolved_at = _utcnow_iso()
            for rec in records:
                rid = rec.get("id") if isinstance(rec.get("id"), str) else None
                if rid not in notes:
                    continue
                kind = rec.get("kind")
                if rec.get("handled"):
                    continue  # 人工/既有处理记录不可覆盖
                if kind == SIGNAL:
                    if rec.get("signal_type") != signal_type:
                        continue  # 白名单单族：非本族 signal 不可经本路径写回
                elif kind == DISPOSITION:
                    pass  # 1.3 放宽面：批内 aging 痕随指纹收编收口（见 docstring）
                else:
                    continue  # 其余 kind 维持排除（escalation 走 demote 面）
                rec["handled"] = True
                rec["handled_at"] = resolved_at
                rec["handled_by"] = CLAIM_RESOLVE_BY
                rec["resolve_note"] = notes[rid]
                n += 1
            return n

        return int(self._mutate(mutate, skip_unchanged=True) or 0)

    def demote_escalations_for_claim(self, signal_type: str, demotions: list) -> int:
        """认领复查命中的同族升级条目降级注写（evo-stray-wip-escalation-
        claim-closeout 1.2）。

        maintree_stray_wip_stale 族升级（escalation）条目的第二消费端出口：
        既有写回面对升级族结构性缺位——auto_resolve_claim 只核销 kind=SIGNAL、
        close_escalations_for_run/by_chain 只认处置 run 终态与链签名，认领
        （人工以提交收编指纹文件集）命中的升级条目因此永无自动出口、跨日
        悬挂。本方法旁置于 auto_resolve_claim（白名单单族形态同款：调用方
        显式传入本族 signal_type，只改写 kind=ESCALATION、signal_type 全等、
        未 handled 的记录——disposition 留痕与姊妹 info 信号一律不可经本
        路径写回）。

        「已解待确认」语义（design：升级条目可能承载需人工知晓的 critical
        历史，框架不代决收口）——三写一保持：
          - severity 降为 info（告警条目 severity 为纯字符串，机械改写）：
            退出人工待处理队列（HUMAN_SEVERITIES 只收 critical/major），
            记录保留可审计；
          - close_cause=DEGRADED_BY_CLAIM 署名（审计按本值区分认领降级与
            既有三类闭环成因）；
          - resolve_note=「标的物已消解」注记，佐证 commit hash 由判定端
            （stray_wip._claim_reconcile_locked）随条目传入；
          - handled 保持 False：待人工确认后走既有 mark_handled 闭环，
            确认前该条目仍占 unhandled_for 去重位（同族后续升级受压制的
            「已解待确认」自然延伸，design 边界明示非缺陷）。

        demotions: [{'id', 'resolve_note'}]（id 为条目锚点，形态同
        auto_resolve_claim 的 resolutions）。幂等：复查每轮重跑，重复命中
        时注记覆盖自身降级结果无副作用（severity 已 info 再写同值）。已
        handled 条目不可覆盖（人工/既有处理记录不可覆盖同款纪律）；单次
        排他锁内读-改-写，无命中条目零写回（mtime 不变）。返回实际降级
        条数。
        """
        notes = self._build_resolve_notes(demotions)
        if not notes:
            return 0

        def mutate(records: list) -> int:
            n = 0
            for rec in records:
                rid = rec.get("id") if isinstance(rec.get("id"), str) else None
                if rid not in notes:
                    continue
                if rec.get("kind") != ESCALATION or rec.get("handled"):
                    continue  # 已处理条目不可覆盖；白名单只扩 escalation 一族
                if rec.get("signal_type") != signal_type:
                    continue  # 白名单单族：非本族记录不可经本路径写回
                rec["severity"] = "info"
                rec["close_cause"] = DEGRADED_BY_CLAIM
                rec["resolve_note"] = notes[rid]
                n += 1
            return n

        return int(self._mutate(mutate, skip_unchanged=True) or 0)

    def has_unhandled_signal(self, spec: Optional[str], signal_type: str) -> bool:
        """存在 (spec, signal_type) 的未处理 signal 记录（escalated 不限）。

        实现期契约预检一次性去重判据（task 3.1，design D4「去重键
        signal_type:spec、持久化随告警账本、重启不重发」）：info 级提示只发
        一次——记录在账（未处理）期间同 spec 不再成条；记录被处置后才允许
        再次提示。spec 严格相等（含 None==None 的 daemon 级形态）。
        """
        for rec in self.read_records():
            if rec.get("kind") != SIGNAL or rec.get("handled"):
                continue
            if rec.get("signal_type") != signal_type:
                continue
            if rec.get("spec") != spec:
                continue
            return True
        return False

    def supersede_by_cause(self, cause: str, note: str) -> int:
        """同根因未处理告警单事务批量标记 superseded（task 4.2，design D5）。

        作用面：kind ∈ {signal, escalation}、未 handled、cause 显式等于给定
        根因的记录，一次性置 handled=True / handled_by=superseded / handled_at
        / resolve_note=触发观测点注记——单次 _mutate（一把排他锁内读改写全
        量），批量失效原子；零命中时跳过写回（mtime 不变）。未处理计数与
        升级链引用随 handled=True 自然扣除（pending 集合只收未 handled）。
        返回失效条数。

        unknown 根因硬拒（返回 0）：cause 缺席/无法回填的记录归因不明，
        参与自动失效会把误归因放大成批量误失效（task 4.4「unknown 根因不参
        与自动失效」防呆，观测点终判据互斥保护之外的兜底）。
        """
        if cause == DEFAULT_ALERT_CAUSE or not cause:
            return 0

        def mutate(records: list) -> int:
            n = 0
            for rec in records:
                if rec.get("kind") not in (SIGNAL, ESCALATION):
                    continue
                if rec.get("handled"):
                    continue
                if rec.get("cause") != cause:
                    continue
                rec["handled"] = True
                rec["handled_at"] = _utcnow_iso()
                rec["handled_by"] = SUPERSEDED_BY
                rec["resolve_note"] = note
                n += 1
            return n

        return int(self._mutate(mutate, skip_unchanged=True) or 0)

    def revert_supersede(self, alert_id: str) -> bool:
        """人工撤销 superseded 标记，恢复未处理态（task 4.3 撤销入口）。

        仅对 handled_by=superseded 的记录生效（其余终态路径——resolved/
        acknowledged/auto-resolve/auto-self-heal——MUST NOT 经本入口回退）；
        恢复 handled=False 并清 handled_* 字段，resolve_note 改写为撤销注记
        （原失效注记已被撤销动作废止）。记录不存在或非 superseded 态返回
        False。误失效的人工纠错面（design Risks：误触发可人工恢复未处理）。
        """

        def mutate(records: list) -> bool:
            for rec in records:
                if rec.get("id") != alert_id:
                    continue
                if rec.get("handled_by") != SUPERSEDED_BY:
                    return False
                rec["handled"] = False
                rec["handled_at"] = None
                rec["handled_by"] = None
                rec["resolve_note"] = "失效标记已人工撤销（恢复未处理）"
                return True
            return False

        return bool(self._mutate(mutate, skip_unchanged=True))

    def backfill_causes(self, mapping: dict) -> int:
        """存量账本 cause 回填（task 4.6，design Migration Plan）。

        daemon 启动首轮一次性调用：对未处理且无 cause 字段的告警记录按
        signal_type→cause 高置信封闭映射回填推断，resolve_note 注
        「存量回填：」前缀（已有注记前缀追加，无注记新写「存量回填：根因
        推断 <cause>（signal_type=<st>）」，对齐 alert-lifecycle 既有存量
        回填机制形态）；映射外的保持 unknown（不写 cause）、不参与 supersede。
        已 handled 记录不动（人工处置历史不旁路改写）。返回回填条数。

        作用面与 auto_resolve / supersede_by_cause 同口径：仅 kind ∈
        {signal, escalation} 的未处理告警条目（item 4f351747ac25）——
        disposition 处置台账等其余 kind 不回填（append-only 审计载体不被
        「存量回填：」迁移注记污染，启动日志回填计数口径不失真）。
        """
        if not isinstance(mapping, dict):
            return 0

        def mutate(records: list) -> int:
            n = 0
            for rec in records:
                if rec.get("kind") not in (SIGNAL, ESCALATION):
                    continue  # 处置台账等非告警记录不回填
                if rec.get("handled"):
                    continue
                if rec.get("cause"):
                    continue
                # signal_type 脏形态防御（code-review 37e8a871aae7）：非 str
                # 真值（人工修补/外部误写）作映射键抛 TypeError: unhashable
                # type，整轮 mutate 原子回滚致一条 cause 都回填不了、启动
                # 首轮一次性回填每轮巡检重复尝试；与 _build_resolve_notes/
                # close_escalations_by_chain 同款 isinstance 口径，脏形态
                # 记录跳过而非拖垮整批回填。
                signal_type = rec.get("signal_type")
                if not isinstance(signal_type, str):
                    continue
                cause = mapping.get(signal_type)
                if not cause:
                    continue
                rec["cause"] = cause
                note = f"存量回填：根因推断 {cause}（signal_type={signal_type}）"
                existing = rec.get("resolve_note")
                rec["resolve_note"] = f"存量回填：{existing}" if existing else note
                n += 1
            return n

        return int(self._mutate(mutate, skip_unchanged=True) or 0)

    # ── evo-add-admin-orphan-disposition-effect-check 1.3 ─────────

    def has_disposition_backfill(
        self, admin_run_id: str, records: Optional[list] = None
    ) -> bool:
        """某处置组（admin_run_id）内是否已存在补记记录（幂等判据）。

        仅匹配 kind=DISPOSITION ∧ admin_run_id 相等 ∧
        source == ORPHAN_BACKFILL_SOURCE。补记记录携带同组 admin_run_id
        （审计可溯），非 pending 形态不改变 _merge_admin_runs 的 final 归并
        语义（组本已 final）；本探测供孤儿收敛分支「已补记即跳过」用。

        ``records``（可选，code-review item c743b21ac4c7）：调用方已持有的
        全量记录快照（如 _recover_orphaned_dispositions 轮首 read_all()），
        传入则免逐 final 组重复全文件读取解析（存在性判定与排序无关，
        read_records/read_all 同源同形）；缺省照旧自读，既有调用方不受影响。
        """
        if not admin_run_id:
            return False
        for rec in (records if records is not None else self.read_records()):
            if rec.get("kind") != DISPOSITION:
                continue
            if rec.get("admin_run_id") != admin_run_id:
                continue
            if rec.get("source") == ORPHAN_BACKFILL_SOURCE:
                return True
        return False

    def append_orphan_backfill(
        self,
        admin_run_id: str,
        signal_type: str,
        spec: Optional[str],
        actions_taken: str,
        description: str,
        evidence: Optional[str] = None,
    ) -> "dict | None":
        """追加一条孤儿处置收敛补记（result=resolved，source 标记落痕）。

        append-only：新增独立记录，绝不就地改写既有 pending/终态记录
        （DISPOSITION 记录本无就地 mutator，补记走 append 与
        _close_signal_preprobed 留痕先例同型）。记录携带同组 admin_run_id
        （审计可溯）——组已 final，追加非 pending 记录不改变归并结果，
        不会把任何在飞组误判提前终结。文件损坏留底被下限保护拒写时返回
        None（记录未落盘，调用方按未补记处理，不把内存记录当成功）。
        """
        return self.append(
            {
                "kind": DISPOSITION,
                "status": "resolved",
                "signal_type": signal_type,
                "spec": spec,
                "admin_run_id": admin_run_id,
                "result": "resolved",
                "source": ORPHAN_BACKFILL_SOURCE,
                # 动作文本落规范键 action_taken（item ab8ae209399b）：与
                # _normalize_entry / append_admin_final / mark_signal_handled /
                # arbiter_resolve 单源对齐；此前落复数 actions_taken（沿 Disp
                # 属性拼写）造成存储层同族记录双拼写并存，单键读端各漏一族
                "action_taken": actions_taken,
                "description": description,
                "evidence": evidence,
            }
        )

    # ── evo-add-host-change-governance 2.2 ────────────────────────

    def dispatch_host_change_rollback_alert(
        self,
        spec: Optional[str],
        host_changes,
        run_id: Optional[str] = None,
    ) -> "dict | None":
        """宿主系统级变更「回滚义务」告警派发（evo-add-host-change-governance 2.2）。

        run 终态为失败且宿主变更登记非空时由 runner 终态记录点调用——本方法
        是存储层，不自行感知 run 终态；只告警、不执行任何回滚动作（自动
        rmmod/depmod 在共享宿主上属越权高危：run 前基线不可靠判定、EBUSY
        误伤并发 run、回滚自身失败无兜底），回滚执行由维护者/admin 人工裁决。

        - kind=ESCALATION、severity=major：进人工待处理队列（HUMAN_SEVERITIES），
          复用既有告警生命周期（mark_handled / unhandled_for / 横幅展示）。
        - 去重键 = spec + 变更对象路径：append_if_absent 单锁内查重——同 spec
          同 signal_type 的未处理记录已覆盖任一同名对象路径时不重复派发；
          出现新对象路径（或既有告警已处理闭环）才落新条。
        - host_changes 元素形态宽松容忍：非 dict / 无对象路径的元素跳过
          （登记文件是 agent 侧手写产物，形态缺陷降级为告警内容缩水，不抛错
          ——告警通道故障不得放大为 runner 终态路径的新失败面）。

        返回落地的记录；登记为空/全部元素无效、在途去重命中、文件损坏留底
        被拒写时返回 None——调用方按未落地处理，不把内存记录当成功。
        """
        if not isinstance(host_changes, list):
            return None
        changes = []
        for ch in host_changes:
            if not isinstance(ch, dict):
                continue
            obj_path = str(ch.get("object_path") or ch.get("path") or "").strip()
            if not obj_path:
                continue
            changes.append({
                "object_path": obj_path,
                "version": str(ch.get("version") or "") or None,
                "backup": str(ch.get("backup") or ch.get("backup_location") or "") or None,
                "rollback": str(ch.get("rollback") or ch.get("rollback_guide") or "") or None,
            })
        if not changes:
            return None
        paths = [c["object_path"] for c in changes]
        path_set = set(paths)
        listing = "; ".join(
            c["object_path"]
            + (f"（原版本 {c['version']}）" if c["version"] else "")
            + (f" 备份:{c['backup']}" if c["backup"] else "")
            for c in changes
        )
        rollback_text = "；".join(
            c["rollback"] for c in changes if c["rollback"]
        ) or "登记未附回滚指引——按对象路径核对原版本（备份）后人工还原"
        entry = {
            "kind": ESCALATION,
            "signal_type": HOST_CHANGE_ROLLBACK_SIGNAL_TYPE,
            "spec": spec,
            "severity": "major",
            "description": (
                f"spec '{spec}' 的 run（{run_id or 'run 未知'}）终态失败，"
                f"但宿主变更登记仍有 {len(changes)} 项在位：{listing}。"
                f"回滚义务不随 run 终态丢失，须人工裁决是否回滚。"
            ),
            "evidence": (
                f"spec={spec}; run_id={run_id or 'unknown'}; "
                f"host_change_count={len(changes)}; paths={','.join(paths)}"
            ),
            "recommended_action": f"按备份与指引回滚宿主变更：{rollback_text}",
            # 去重身份的机器可读载体（is_inflight 依据；也供消费面直接取清单）
            "host_change_paths": paths,
        }

        def _rec_paths(r) -> set:
            # host_change_paths 元素级脏形态防御（code-review
            # b2f2832cb085）：仅判 list 不够——元素为 dict/list 等不可哈希
            # 脏值时 set() 抛 TypeError: unhashable type，经 append_if_absent
            # 锁内穿透致回滚义务告警静默漏发；非 str 元素按不可匹配处理
            # 跳过，与 _build_resolve_notes/close_escalations_by_chain
            # 同款 isinstance 口径。
            rp = r.get("host_change_paths")
            return (
                {x for x in rp if isinstance(x, str) and x}
                if isinstance(rp, list)
                else set()
            )

        return self.append_if_absent(
            entry,
            is_inflight=lambda r: (
                r.get("kind") == ESCALATION
                and r.get("signal_type") == HOST_CHANGE_ROLLBACK_SIGNAL_TYPE
                and r.get("spec") == spec
                and not r.get("handled")
                and bool(path_set & _rec_paths(r))
            ),
        )

    # ── admin-dispatch-failure-escalation D2 ──────────────────────

    def close_dispatch_failure_alerts(self, spec: str, resolve_note: str) -> int:
        """关闭某 spec 名下未处理的派发失败升级告警。

        admin-dispatch-failure-escalation D2：dispatch 成功（run_administrator
        正常返回）时调用——仅关闭「派发失败」产生的记录（带 next_retry_at
        字段的 kind=escalation 未处理记录，含 admin_dispatch_programming_error
        与原类型两条分流路径）；其他升级记录（人工处置中/其他原因，不带
        next_retry_at）不受影响。resolve_note 恒为「后续派发成功」。
        已处理条目不可覆盖（人工记录不可覆盖）。返回关闭数量。
        """
        if not spec:
            return 0

        def mutate(records):
            changed = 0
            resolved_at = _utcnow_iso()
            for rec in records:
                if rec.get("kind") != ESCALATION or rec.get("handled"):
                    continue
                if rec.get("spec") != spec:
                    continue
                if not rec.get("next_retry_at"):
                    continue  # 非派发失败记录不关
                rec["handled"] = True
                rec["handled_by"] = AUTO_RESOLVE_BY
                rec["handled_at"] = resolved_at
                rec["resolve_note"] = resolve_note
                changed += 1
            return changed

        return self._mutate(mutate, skip_unchanged=True)

    def bump_dispatch_retry(self, alert_id: str, max_retries: int = 1) -> bool:
        """派发重试仍失败 → 既有升级记录 retry_count 递增（上限 max_retries）。

        admin-dispatch-failure-escalation D2：重试不追加新记录，只 bump
        既有记录的 retry_count，达到上限后 _retry_due_dispatch_failures
        不再选中该记录。返回是否实际递增（id 不匹配、非 escalation 或
        已达上限时返回 False）；未发生递增不写回，避免无变更刷新 mtime。
        """

        def mutate(records):
            changed = False
            for rec in records:
                if rec.get("id") != alert_id:
                    continue
                if rec.get("kind") != ESCALATION:
                    continue
                cur = 0
                try:
                    cur = int(rec.get("retry_count") or 0)
                except (TypeError, ValueError):
                    cur = 0
                if cur >= max_retries:
                    continue  # 已达上限：不改动，避免无变更写回
                rec["retry_count"] = min(cur + 1, max_retries)
                changed = True
            return changed

        return self._mutate(mutate, skip_unchanged=True)


class DisputeAuditStore:
    """dispute 裁决审计（add-deliverable-declaration-triage D6 / 4.5）。

    独立 jsonl 文件 ``.fenix/dispute_audits.jsonl``（逐行 JSON，append-only），
    与 admin_alerts.json 分开——judge **自动裁决**不可与人工告警混流。复用
    AdminStore 的 flock 持久化模式（同进程线程锁 + 跨进程文件排他锁）。

    记录字段（design D6）：``spec``、``trigger_run_id``（实现 run）、
    ``judge_run_id``（dispute-judge run）、``verdicts``（裁决 JSON 全文）、
    ``diff``（声明段修正前后），``created``（UTC 时间戳）。人工可复核、
    可回滚（回滚 = 恢复声明段原文 + 触发重派）。
    """

    def __init__(self, project_root, logger=None):
        self.project_root = Path(project_root)
        self.audit_path = self.project_root / ".fenix" / "dispute_audits.jsonl"
        self._lockfile = Path(str(self.audit_path) + ".lock")
        self._thread_lock = threading.Lock()
        self._logger = logger

    def _acquire_lock(self):
        """取跨进程排他锁的 fd（与 AdminStore._lock 同型，单点收敛）。

        只负责 open 锁文件；目录创建由调用方在各自语境下处理（append
        直接创建、失败上抛，read_all 依赖数据文件已存在）。
        """
        return self._lockfile.open("w", encoding="utf-8")

    def append(self, entry: dict) -> dict:
        """追加一条审计记录（排他锁内 append + flush + fsync）。入口字段就地补齐，返回落册记录。"""
        # kind/created 为审计默认值，不接受入口覆盖：created 须反映实际落盘
        # 时刻（复用内存 dict 转写携带旧时间戳不得穿透审计语义）
        rec = dict(entry or {})
        rec["kind"] = "dispute-audit"
        rec["created"] = _utcnow_iso()
        # 与 AdminStore._lock 同型：exist_ok 已覆盖目录已存在竞态，创建失败
        # 直接上抛（后续取锁/写失败本就无降级）
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        with self._thread_lock:
            with self._acquire_lock() as lf:
                flock_exclusive(lf)
                try:
                    # code-review item 41edb3cbe5f0：追加前探测首建；确为
                    # 首建时文件 fsync 后同刷父目录项（与 _write_unlocked
                    # 持久化纪律对齐）——dispute 审计承担回滚凭据职责，
                    # 掉电丢失首建文件代价高于归档。非首建追加不付目录
                    # fsync 代价。
                    first_create = not self.audit_path.exists()
                    with self.audit_path.open("a", encoding="utf-8") as f:
                        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                        f.flush()
                        # 与 AdminStore._write_unlocked 对齐：落盘后才返回，
                        # 崩溃时最近一条审计记录不因页缓存未刷而丢失
                        os.fsync(f.fileno())
                    if first_create:
                        _fsync_parent_dir(self.audit_path)
                    self._trim_unlocked()
                finally:
                    flock_release(lf)
        return rec

    def _trim_unlocked(self) -> None:
        """写回前裁剪到最近 MAX_AUDIT_RECORDS 条（调用方须已持有排他锁）。

        jsonl 是追加写，无法像 AdminStore 在内存数组里删头，超限时整文件
        读入、保留末尾 N 行（含刚追加的最新一条），中途崩溃不丢既有审计。
        实现收敛到模块级 _rotate_jsonl_locked（与 AdminStore.
        _trim_archive_unlocked 共用，code-review item 3edc4ceba2af）。
        """
        _rotate_jsonl_locked(self.audit_path, MAX_AUDIT_RECORDS, ".dispute_audits.")

    def read_all(self) -> list:
        """读取全部审计记录（最新的在前）。损坏/缺失返回空列表。

        与 append 一致在 _thread_lock + flock 排他锁内读取：单条记录
        （verdicts 全文 + diff）可能超出单次 write 原子性，无锁并发读会
        观察到半行 JSON 而被 JSONDecodeError 静默跳过。
        """
        if not self.audit_path.exists():
            return []
        out: list = []
        try:
            with self._thread_lock:
                with self._acquire_lock() as lf:
                    flock_exclusive(lf)
                    try:
                        out = _read_jsonl_locked(self.audit_path)
                    finally:
                        flock_release(lf)
        except (OSError, UnicodeDecodeError):
            return []
        # str(...) or ""：对 "created" 非字符串脏形态（null/数字等）设防，
        # 避免 None/int 与 str 混排抛 TypeError
        out.sort(key=lambda e: str(e.get("created") or ""), reverse=True)
        return out
