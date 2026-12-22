"""core/code_review.py — 周期性代码审查车道：台账、指纹、状态机、窗口、manifest、SPEC 生成。

与每日自省同周期运行（design D3 同源口径），审查窗口内开发 SPEC 的代码
质量，问题沉淀为独立台账 ``.fenix/code-review/items.jsonl``，供项目页
「代码审查」分面展示与消费。

本模块为纯逻辑层，被 daemon（派发/收尾 ingest/核销）与 dashboard
（读取/状态流转/生成 SPEC）两侧复用；MUST NOT 派发 agent（派发职责在
daemon/admin_monitor 层）。

设计要点（add-code-review-agent-and-quality-tab）：
- 存储独立于 evolution 的 items.jsonl（语义不同，D2）；
- 指纹去重：``sha1(file|category|normalize_title(title))[:12]``；
- ``manual_full`` 全仓快照核销（D5），窗口审查只增不核销；
  evo-add-review-night-defer-snapshot-writeoff 3.2 起全仓收集的 scheduled
  （window_start=None，scope=full 周期审查档）同样具备核销资格（解锁仍由
  覆盖完整性守卫把关）；
- 并发写复用 evolution 的 flock + 原子替换形态（_with_lock/_atomic_write）。

日志通道（code-review item 87d7bf7e7ba4）：本模块运维告警（分片目录列举
失败、疑似错名分片点名、items.jsonl 损坏跳过、STATE 判重读取失败、
code_review_state.json 写入失败）走裸 ``logging.getLogger("fenixd.code_review")``。
多项目同进程下该裸子日志器无自有 handler，记录按传播语义串写进最后构造
实例项目的 fenix-harness.log，生效级别随最后实例的 _level 漂移（core/logger.py
明示的 last-wins 局限，item 9ed664019b2d）——跨项目排障时知悉这些记录
可能落错项目的日志文件。
"""

import difflib
import glob
import hashlib
import json
import logging
import math
import os
import re
import shutil
import stat
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from core.fs_utils import with_file_lock
# SPEC 名正则单源（code-review item 646ae9d116e4）：本链路引用宽松中间态
# 契约 KEBAB_LOOSE_RE（_slugify 产物允许前导数字，权威名 KEBAB_RE 会拒掉
# 既有合法 slug），差异与取舍见 core/spec_naming.py 常量注释。
from core.spec_naming import KEBAB_LOOSE_RE
from core.timelib import now_local, parse_ts

_logger = logging.getLogger("fenixd.code_review")

# ── 读取路径告警的进程级一次性去重（code-review item caeafd8e81b1）────
# 错名分片 / 缺 file 字段坏行是持久状态，read_progress 被前端进度轮询与
# admin_monitor 巡检反复调用（_read_progress_with_manifest 内 shard_paths
# 还会连读两遍），不节流则同一条 WARNING 每轮重复落盘、淹没真实告警。
# 复用 evolution._ORPHAN_TODO_MARKERS_WARNED 的模块级 set 范式：进程生命
# 周期内同键至多放行一次（点名效果不变）。键空间 = (告警类别, run_id,
# 文件名/行号)，由实际出问题的分片/坏行数决定、人工清理前有限；仍设上限
# 整体清空兜底，防海量坏行等异常输入把集合撑爆（清空后至多重放一轮
# WARNING，可接受）。
_WARN_ONCE_KEYS: set = set()
_WARN_ONCE_KEYS_MAX = 512


def _warn_once(key: tuple) -> bool:
    """进程生命周期内同键至多放行一次 WARNING；返回 True 表示首次。"""
    if key in _WARN_ONCE_KEYS:
        return False
    if len(_WARN_ONCE_KEYS) >= _WARN_ONCE_KEYS_MAX:
        _WARN_ONCE_KEYS.clear()
    _WARN_ONCE_KEYS.add(key)
    return True


# 「确认缺失 vs 访问失败」stat 分口三态（code-review 59499d08cc03 收敛）：
# 缺失静默跳过 / 访问失败 warn-once 留痕后跳过 / 常规文件在场。各读取路径
# 按三态自行决定后续动作（continue / 回调 / 收集）。
_STAT_MISSING = "missing"
_STAT_FAILED = "failed"
_STAT_PRESENT = "present"


def _stat_present_or_warn(path, warn_key, warn_fn, on_access_error=None) -> str:
    """stat 分口样板单源（收敛 shard-stat / out-stat / manifest-stat /
    current-stat 五处同款三态展开，code-review 59499d08cc03）。

    FileNotFoundError 确认缺失静默 → ``_STAT_MISSING``；其余 OSError 经
    warn-once（``warn_key`` 节流）调 ``warn_fn(e)`` 取完整告警文案留痕，
    可选 ``on_access_error(path, e)`` 回调（异常吞掉不影响读取主流程，
    对齐 read_review_out_rows 的 on_error 既有口径）→ ``_STAT_FAILED``；
    stat 成功后再 ``is_file()`` 兜底（目录/非常规文件按缺失）→ 存在返回
    ``_STAT_PRESENT``、否则 ``_STAT_MISSING``。各路径既有告警文案语义由
    ``warn_fn`` 原样承载，行为与逐处展开等价。

    语义异型不并入本助手（分口纪律同源但失败语义不同，改动即漂移）：
    ``_read_items_unlocked``（degraded_out 读降级拒写契约、恒留痕不分型）
    与 ``_spec_name_conflicted``（fail-closed 保守判冲突、is_dir 口径）。
    """
    try:
        path.stat()
    except FileNotFoundError:
        return _STAT_MISSING
    except OSError as e:
        if _warn_once(warn_key):
            _logger.warning("%s", warn_fn(e))
        if on_access_error is not None:
            try:
                on_access_error(path, e)
            except Exception:  # noqa: BLE001 — 回调异常不影响读取主流程
                pass
        return _STAT_FAILED
    return _STAT_PRESENT if path.is_file() else _STAT_MISSING


# ── 台账路径常量 ─────────────────────────────────────────────────────


def code_review_dir(project_root) -> Path:
    """框架侧代码审查暂存区根目录（gitignored，非交付物）。"""
    return Path(project_root) / ".fenix" / "code-review"


def items_path(project_root) -> Path:
    return code_review_dir(project_root) / "items.jsonl"


def manifest_path(project_root, run_id: str) -> Path:
    """某次 review run 的 manifest 文件（派发时落盘，进度 total 权威来源）。"""
    return code_review_dir(project_root) / f"manifest-{run_id}.json"


def out_path(project_root, run_id: str) -> Path:
    """某次 review run 的增量输出文件（agent 逐文件追加，进度 done 来源）。"""
    return code_review_dir(project_root) / f"out-{run_id}.jsonl"


def shard_paths(project_root, run_id: str) -> List[Path]:
    """某次 review run 的全部分片产物（``out-<run_id>-b<N>.jsonl``，N 数值升序）。

    分片发现唯一入口（add-code-review-sharded-out D1）：进度读侧、收尾
    ingest、产物硬门三消费侧 MUST 全部经本函数取分片集合，禁止任何一侧
    自写 glob——三处口径漂移是本仓高频事故模式。非 ``-b<正整数>`` 后缀的
    同形文件（如 ``-babc`` / 目录）MUST NOT 被消费。
    """
    d = code_review_dir(project_root)
    prefix = f"out-{run_id}-b"
    found: List[Tuple[int, Path]] = []
    try:
        for p in d.iterdir():
            name = p.name
            if not name.startswith(prefix) or not name.endswith(".jsonl"):
                continue
            n_str = name[len(prefix) : -len(".jsonl")]
            if not re.fullmatch(r"[0-9]+", n_str):
                continue
            try:
                n = int(n_str)
            except ValueError:
                # 超长数字段超 CPython int 串转换上限（4300 位，CVE-2020-10735
                # 回迁）：外部直写/手工编辑/agent 异常产物的超长批次号与
                # -babc 错名同属不受控输入，按非分片跳过（同口径），不让
                # ValueError 冒泡击穿「清单损坏按容错降级」的读取契约。
                continue
            if n < 1:
                continue
            # 「确认缺失 vs 访问失败」分口（对齐 _read_items_unlocked 的
            # d9690f2c3475；样板收敛至 _stat_present_or_warn，code-review
            # 59499d08cc03）：is_file() 对 stat 层异常（权限漂移、NFS 句柄
            # 失效等）同样回 False，瞬时访问失败不得与真缺失混同静默排除
            # ——否则该分片被三消费侧漏读且无留痕。WARNING（warn-once 节流，
            # read_progress 热路径且本函数每轮连读两遍）留痕后按缺失跳过；
            # 仅 FileNotFoundError 确认缺失维持静默。目录/非常规文件兜底
            # 保留（345902f74690 不改变既有排除语义）。
            if _stat_present_or_warn(
                p,
                ("shard-stat", run_id, p.name),
                lambda e, p=p, run_id=run_id: (
                    f"code_review: 访问分片 {p} 失败（run {run_id}），按缺失跳过，"
                    f"本分片发现可能漏读: {e}"
                ),
            ) != _STAT_PRESENT:
                continue
            found.append((n, p))
    except OSError as e:
        _logger.warning("code_review: 分片目录 %s 列举失败（按无分片处理）: %s", d, e)
        return []
    found.sort(key=lambda t: t[0])
    # 错名分片探测（2026-09-24 事故防线）：agent 曾把分片名截成
    # ``out-<epoch>-b<N>.jsonl``（缺 ``code-review-`` 段），三消费侧全盲。
    # run_id 去掉已知前缀后的同素材错名文件存在时 WARNING 点名——只告警
    # 不消费（读侧口径 fail-显式不 fail-静默，也不放宽 glob 兜错名）。
    # glob 列举全部批次候选（-b2/-b3 等错名分片同样点名），排除与正名
    # ``out-<run_id>-b<N>.jsonl`` 同形的路径（rest 退化拼出正名不误报）；
    # rest 拼模式前经 glob.escape 转义（与 legit_re 的 re.escape 对称），
    # run_id 含 [ ] * ? 等元字符时不被按通配/字符集语义误配。
    rest = run_id[len("code-review-"):] if run_id.startswith("code-review-") else ""
    if rest:
        try:
            legit_re = re.compile(re.escape(f"out-{run_id}-b") + r"[0-9]+\.jsonl")
            # 错名探测同款「确认缺失 vs 访问失败」分口（对齐 169-177 正名
            # 分支；code-review item fcbf11fa155b）：裸 is_file() 对 stat 层
            # 异常（权限漂移、NFS 句柄失效等）吞成 False，错名分片被静默
            # 跳过且无留痕——瞬时访问失败 warn-once 留痕后按缺失跳过，仅
            # FileNotFoundError 确认缺失维持静默。键用独立 stray-shard-stat
            # 类别而非复用下方错名点名的 stray-shard 键：stat 失败若消费
            # 点名键，其后恢复在场时的错名 WARNING 会被 warn-once 压制。
            # 正名同形排除前置：legit 路径自有 shard-stat 分口，不在此
            # 重复探测。
            strays = sorted(
                p
                for p in d.glob(f"out-{glob.escape(rest)}-b*.jsonl")
                if not legit_re.fullmatch(p.name)
                and _stat_present_or_warn(
                    p,
                    ("stray-shard-stat", run_id, p.name),
                    lambda e, p=p, run_id=run_id: (
                        f"code_review: 访问疑似错名分片 {p} 失败（run {run_id}），"
                        f"按缺失跳过，错名探测可能漏读: {e}"
                    ),
                )
                == _STAT_PRESENT
            )
            for stray in strays:
                if not _warn_once(("stray-shard", run_id, stray.name)):
                    continue
                _logger.warning(
                    "code_review: 疑似错名分片 %s（run %s 的分片名应为 "
                    "out-%s-b<N>.jsonl）——该文件不参与聚合消费，请核对"
                    "落盘方使用的 run_id 是否被截断",
                    stray.name,
                    run_id,
                    run_id,
                )
        except OSError:
            pass
    return [p for _, p in found]


def read_review_out_rows(project_root, run_id: str, on_error=None) -> List[dict]:
    """聚合读取某次 review run 的全部产物行（add-code-review-sharded-out D2）。

    迭代顺序：分片（``shard_paths`` N 升序）→ 主产物 ``out-<run_id>.jsonl``。
    逐行 json.loads，空行/不可解析行/非 dict 行/顶层 dict 缺 ``file``
    字段行过滤（缺字段行 WARNING 留痕后跳过）；同 ``file`` 多行保留
    **先见者**（分片是原始产出，主产物是汇总兜底——提示词已约束主 agent
    不重写分片批次，去重是机械兜底）。三消费侧（read_progress / 收尾
    ingest / 产物硬门）MUST 统一经本函数取行，禁止自写读取口径。

    ``on_error(source, exc)``：某来源（分片或主产物）读取发生 OSError 时
    回调注明并跳过该来源——单分片失败不中断整轮；不传则跳过（stat 与
    read_text 层失败均另记 WARNING 留痕，warn-once 节流——read_progress
    热路径不传回调，留痕全凭此）。stat
    层访问失败（``is_file()`` 对权限类异常同样回 False，不得与真缺失混同）
    同走本回调并另记 WARNING 留痕。文件缺失（如分片直写模式下主产物尚未
    创建）是常态而非错误，不回调。各
    消费侧更严的有效性判据（如 ingest/硬门要求 ``findings`` 为列表）由
    消费侧在返回行上自行过滤。
    """
    rows: List[dict] = []
    seen_files: set = set()
    for src in [*shard_paths(project_root, run_id), out_path(project_root, run_id)]:
        # 「确认缺失 vs 访问失败」分口（对齐 _read_items_unlocked 的
        # d9690f2c3475；样板收敛至 _stat_present_or_warn，code-review
        # 59499d08cc03）：is_file() 对 stat 层异常同样回 False，瞬时访问
        # 失败不得与真缺失混同静默跳过——WARNING（warn-once 节流，热路径）
        # 与 on_error 回调（助手内吞异常）留痕后跳过；仅 FileNotFoundError
        # 确认缺失维持静默不回调。stat 成功后的 is_file() 兜底保留。
        if _stat_present_or_warn(
            src,
            ("out-stat", run_id, src.name),
            lambda e, src=src, run_id=run_id: (
                f"code_review: 访问产物 {src} 失败（run {run_id}），按缺失跳过，"
                f"该来源发现可能漏读: {e}"
            ),
            on_access_error=on_error,
        ) != _STAT_PRESENT:
            continue
        try:
            text = src.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            # 读取层失败与 stat 分口同款 WARNING 留痕：read_progress 热路径
            # （_read_progress_with_manifest）不传 on_error，不留痕即完全
            # 静默——covered 得空集、done 骤降零，还会喂出零进度停滞误告警。
            if _warn_once(("out-read", run_id, src.name)):
                _logger.warning(
                    "code_review: 读取产物 %s 失败（run %s），按缺失跳过，"
                    "该来源发现可能漏读: %s",
                    src, run_id, e,
                )
            if on_error is not None:
                try:
                    on_error(src, e)
                except Exception:  # noqa: BLE001 — 回调异常不影响读取主流程
                    pass
            continue
        # code-review item 5313ea86be3a（同族修复，对齐 _read_items_unlocked
        # 与 evolution 5c34aacdbeec 先例）：分片为 agent 直写、写侧序列化是否
        # 转义 U+2028/U+2029/NEL 未核实，splitlines() 会按其边界把含此类字符
        # 的产物行裂成两个半行 JSON、双双解析失败被静默跳过（该来源发现漏读）；
        # 按 \n 硬分割 + 行尾 .strip() 兜 \r\n，与 items 侧读取口径对齐。
        for lineno, line in enumerate(text.split("\n"), 1):
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except (json.JSONDecodeError, RecursionError):  # 超深嵌套行沿不可解析行同路径跳过
                continue
            if not isinstance(rec, dict):
                continue
            file_ = str(rec.get("file") or "")
            if not file_:
                if _warn_once(("missing-file-field", str(src), lineno)):
                    _logger.warning(
                        "code_review: %s 第 %s 行为 JSON 对象但缺 file 字段，已跳过",
                        src, lineno,
                    )
                continue
            if file_ in seen_files:
                continue
            seen_files.add(file_)
            rows.append(rec)
    return rows


# ── 分片续跑：覆盖/剩余清单计算（evo-add-code-review-ratelimit-resume 3.1）──
# 事故基线（code-review-1790574672）：218 轮全仓审查死于账户级 429，自述 16
# 分片仅落 4 片；既有重派消费复用原 manifest 全量重跑（270 文件级，重烧约 14
# 美元），而分片行 file 字段与 manifest 清单足以算出剩余文件。本组纯函数只判
# 不派：剃余决策在 admin_monitor._consume_ratelimit_redispatch（消费侧回调），
# 核销解锁判定在 maintenance_runs.run_code_review 收尾分支。


def read_manifest_files(project_root, run_id: str) -> List[str]:
    """读取某次 review run 的 manifest 文件清单（派发时落盘，total 权威来源）。

    返回 ``files`` 字符串列表；manifest 缺失/损坏/字段非列表回退 ``[]``——
    调用方对空清单按「完整性不可判」处理（核销守卫维持抢救红线）。
    """
    data = _read_json_file(manifest_path(project_root, run_id))
    files = data.get("files")
    if not isinstance(files, list):
        return []
    # 非字符串元素直接丢弃（与 read_progress 的归一口径统一，code-review
    # a7568c98f784）：生产 manifest 恒为纯字符串列表；手工编辑/外部直写混入
    # 数组/对象等畸形元素时两读侧同口径，不再一弃一留漂移。
    return [f for f in files if isinstance(f, str)]


def read_manifest_meta(project_root, run_id: str) -> dict:
    """读取某次 review run 的 manifest 原始 dict（派发时落盘的审计载体）。

    返回整个 manifest JSON 对象（含 ``requested_at`` / ``redispatch_of`` /
    ``scope`` 等元数据字段）；manifest 缺失/损坏/非 dict 回退 ``{}``——调用
    方对空 dict 按「元数据不可得」处理（如保护带锚缺位不传并留痕）。
    ``read_manifest_files`` 是本函数的 files 字段窄化读侧，两读侧同源。
    """
    data = _read_json_file(manifest_path(project_root, run_id))
    return data if isinstance(data, dict) else {}


def covered_files(project_root, run_id: str) -> set:
    """某次 review run 已落账产物覆盖的文件集合（聚合口径：分片 + 主产物）。

    覆盖判定以聚合读侧行的 ``file`` 字段为准（agent 逐文件追加一行——
    含零发现文件，提示词已约束），与 read_progress 的 done 计数同源。
    产物全缺失（run 早夭零分片）→ 空集。
    """
    covered: set = set()
    for rec in read_review_out_rows(project_root, run_id):
        file_ = str(rec.get("file") or "")
        if file_:
            covered.add(file_)
    return covered


def redispatch_chain_run_ids(project_root, run_id: str) -> List[str]:
    """某次 review run 及其全部 429 重派后代（按 manifest ``redispatch_of``
    链路，先根后链，拓扑序）。

    全量扫描 code-review 暂存区的 manifest-*.json 建 ``run_id → redispatch_of``
    映射后回溯——manifest 派发时落盘且重派链路只增不改，扫描即权威。损坏/
    缺字段的 manifest 按「非重派」处理（不入链）；环防御：已入链 run 不重复
    展开（上限 1 的生产链长 ≤2，防御性容忍任意深度）。
    """
    of_map: Dict[str, str] = {}
    d = code_review_dir(project_root)
    try:
        candidates = list(d.glob("manifest-*.json"))
    except OSError:
        candidates = []
    for p in candidates:
        rid = p.name[len("manifest-"):-len(".json")]
        if not rid:
            continue
        parent = _read_json_file(p).get("redispatch_of")
        if isinstance(parent, str) and parent:
            of_map[rid] = parent
    chain = [run_id]
    # 广度优先展开后代：每个 rid 的直接子代 = of_map 中父指向 rid 的键
    frontier = [run_id]
    while frontier:
        parent = frontier.pop(0)
        children = sorted(rid for rid, of in of_map.items() if of == parent)
        for child in children:
            if child not in chain:  # 环防御
                chain.append(child)
                frontier.append(child)
    return chain


def cumulative_covered_files(project_root, run_id: str) -> set:
    """某次 review run 及其重派链的**累计覆盖**文件集合（task 3.2 核销解锁门
    与重派剃余共用的同一口径）。

    覆盖 = 链上每个 run（原 run + 全部重派后代）各自落账产物的 file 字段
    并集。「本轮累计覆盖 = 完整 manifest」之前 MUST NOT 触发全仓快照核销。
    """
    covered: set = set()
    for rid in redispatch_chain_run_ids(project_root, run_id):
        covered |= covered_files(project_root, rid)
    return covered


def remaining_manifest(manifest, covered: set) -> List[str]:
    """原清单 − 已覆盖 = 剩余待审清单（task 3.1）。

    保持原清单顺序并按原清单去重（重派 manifest 是原 manifest 的子序列，
    剃余只删不改序）；covered 中的文件剔除，其余原样保留。
    """
    covered_norm = {str(f) for f in covered}
    out: List[str] = []
    seen: set = set()
    for f in manifest:
        fs = str(f)
        if fs in covered_norm or fs in seen:
            continue
        seen.add(fs)
        out.append(fs)
    return out


def write_takeover_plan(
    project_root, resume_run_id: str, origin_run_id: str, remaining_files: list
) -> "Path | None":
    """按主 run 计划缺批预写续审 run 的批次计划（早退接管，add-review-early-
    exit-takeover 3.1）。

    读 ``.fenix/code-review/plan-<origin_run_id>.json``，取「计划缺批」（聚合
    产物对该批零结果行）各批的批号与 ``批文件 ∩ remaining_files``；剩余文件
    中不属于任何缺批的（主产物遗漏、部分落盘批的残余等）追加为尾批
    ``b<max+1>``（N 为计划中最大批号），原子写 ``plan-<resume_run_id>.json``。
    编排者据此直接按计划派发，无需从零重新规划。

    零结果行判据复用 ``covered_files``（聚合口径：分片 + 主产物，与收尾
    ``_reconcile_review_batch_plan`` 对账同一读侧）；文件序保持剩余清单顺序。
    origin 计划缺失 / 损坏 / 形态非法返回 None（续审沿既有自行规划口径，
    调用方留痕「无计划可接管」不阻断派发）。
    """
    cr_dir = code_review_dir(project_root)
    plan_path = cr_dir / f"plan-{origin_run_id}.json"
    try:
        raw = plan_path.read_text(encoding="utf-8")
    except (FileNotFoundError, OSError, ValueError):
        # FileNotFoundError=计划缺失；OSError/ValueError=读取失败
        # （UnicodeDecodeError 属 ValueError 系，编码损坏同口径放弃预写）。
        return None
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, RecursionError, ValueError):
        # 计划由审查 agent 写入、嵌套深度不可约束（对齐收尾对账的
        # RecursionError 口径），损坏一律按「无计划可接管」放弃预写。
        return None
    if not isinstance(data, list):
        return None
    try:
        origin_covered = covered_files(project_root, origin_run_id)
    except Exception:  # noqa: BLE001 — 覆盖读不出时放弃预写（宁缺毋滥）
        return None
    remaining = [str(f) for f in (remaining_files or []) if str(f)]
    remaining_set = set(remaining)
    batches: List[dict] = []
    used: set = set()
    max_n = 0
    for item in data:
        if not isinstance(item, dict):
            continue
        batch = str(item.get("batch") or "").strip()
        files_raw = item.get("files")
        if not batch or not isinstance(files_raw, list):
            continue
        m = re.fullmatch(r"b(\d+)", batch)
        if m:
            max_n = max(max_n, int(m.group(1)))
        files = {str(f) for f in files_raw if isinstance(f, str) and f}
        if not files:
            continue
        # 已有结果行的批（含部分落盘批）不进接管计划；其残余文件由尾批兜底。
        if files & origin_covered:
            continue
        inter = [f for f in remaining if f in files]
        if not inter:
            # 缺批文件已全部被链上其他 run 覆盖：不进接管计划。
            continue
        batches.append({"batch": batch, "files": inter})
        used |= set(inter)
    # 剩余文件中不属于任何缺批的追加尾批（保证全覆盖不依赖编排者补规划）。
    tail = [f for f in remaining if f not in used]
    if tail:
        batches.append({"batch": f"b{max_n + 1}", "files": tail})
    if not batches:
        # 剩余清单为空的调用方不应走到这里（派发前已按空清单短路）；
        # 防御性放弃预写（无可接管内容）。
        return None
    out = cr_dir / f"plan-{resume_run_id}.json"
    _atomic_write(out, json.dumps(batches, ensure_ascii=False, indent=2))
    return out


def _atomic_write(path: Path, content: str) -> None:
    """tempfile + fsync + os.replace 原子替换（StateMachine._write_all_locked 同式）。

    目录不存在时自动创建。写坏（中间被替换的文件内容）在系统层面不可能出现：
    rename 前文件不完整，rename 后旧内容消失。
    """
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    tmp_fd, tmp_path_str = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(parent))
    tmp_path = Path(tmp_path_str)
    try:
        try:
            f = os.fdopen(tmp_fd, "w", encoding="utf-8")
        except OSError:
            # fdopen 自身失败（fd 资源异常等极端场景）时 raw fd 尚未被 with
            # 接管，须显式关闭防泄漏，与下方 finally 的 unlink 同等收口
            #（code-review item 9bbdfbf44223）。
            try:
                os.close(tmp_fd)
            except OSError:
                pass
            raise
        with f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(str(tmp_path), str(path))
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _with_lock(path: Path, fn):
    """在 path 同目录的 ``.<name>.lock`` 文件上加 flock 互斥后执行 fn。

    本台账同时被 daemon（run 收尾 ingest、全仓核销）与 dashboard
    （generate-spec 置 in_spec、items/status 置 ignored、清除归属）两侧写入，
    无锁的「读-改-写」会整批丢条目（evolution design「daemon 与 Dashboard
    同时写同一存储」即为此先例）。MUST NOT 在 fn 内再次加同一把锁。
    """
    return with_file_lock(path, fn)


def _read_items_unlocked(
    path: Path,
    corrupted_out: Optional[List[str]] = None,
    degraded_out: Optional[List[bool]] = None,
) -> Dict[str, dict]:
    """锁内使用的 items.jsonl 读取（等价 read_items 但路径直传、不加锁）。

    解析口径单源：read_items 直接复用本实现（code-review item 07bedf124a12，
    原先两份逐字实现已漂移——锁内 OSError 静默、锁外记 WARNING）。容错与
    read_items 同款：文件缺失按空集，OSError / 单行 JSON 损坏记 WARNING 后
    降级，MUST NOT 让整个读取失败。MUST NOT 在此再加锁（_with_lock 契约
    禁止在 fn 内重入同一把锁）。

    可区分失败信号（code-review item 9a358bba128c）：返回值容错形态不变
    （未感知降级的既有调用方零改动），降级细节经可选出参回传——
    - ``degraded_out``：传列表则 OSError 读失败时置 ``[True]``（含 stat 层
      访问失败——``is_file()`` 对权限类异常同样回 False，不得与真缺失混同；
      stat 成功但非普通文件——目录/FIFO 等——同口径置降级）。
      全量替换写侧 MUST 据此拒绝本次落盘（瞬时读故障窗口内的全量替换会把
      台账整体清空）；读侧容错契约不受影响。
    - ``corrupted_out``：传列表则无法入账行的原始文本原样收集（JSON 损坏
      行，及解析成功但顶层非 dict / item_id 缺失或非字符串的行），回写侧
      MUST 追加回写保留现场，而非静默丢弃。
    """
    out: Dict[str, dict] = {}
    # 「确认不存在」与「访问失败」分口（code-review item d9690f2c3475）：
    # path.is_file() 对 stat 层异常（父目录权限不足、NFS 句柄失效等）同样
    # 返回 False，此前与真缺失共用「空集且不置降级」路径——恒全量重写的
    # upsert_findings 会按空集重建台账、把既有条目整体清掉。stat/read 的
    # OSError 统一置 degraded_out，使读降级拒写契约覆盖这条旁路（对齐
    # 9a358bba128c）；仅 FileNotFoundError 确认缺失按空集（既有语义不变）。
    try:
        st = path.stat()
    except FileNotFoundError:
        return out
    except OSError as e:
        _logger.warning("code_review: 访问 items.jsonl 失败: %s", e)
        if degraded_out is not None:
            degraded_out.append(True)
        return out
    if not stat.S_ISREG(st.st_mode):
        # 非普通文件（目录/FIFO 等，病理性场景）与 OSError 分支同款待遇：
        # 记 WARNING 并置 degraded_out，让「读降级拒写」契约覆盖这条旁路。
        # 否则此处静默返回空集，upsert_findings 的 mutator 在空集上恒 True、
        # _atomic_write 的 os.replace 目标为目录时抛 IsADirectoryError 穿透
        # （读侧未按降级拒写、写侧以未捕获异常收场，code-review item
        # 7459ded06ce2）。
        _logger.warning(
            "code_review: items.jsonl 非普通文件（目录/FIFO 等），按读降级处理: %s",
            path,
        )
        if degraded_out is not None:
            degraded_out.append(True)
        return out
    try:
        # errors="replace"：坏 UTF-8 字节降级为替换符，由后续逐行 JSON 解析自然
        # 兜底——否则 UnicodeDecodeError 会从全部读写路径穿透（同
        # read_review_out_rows 的读取口径）
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        _logger.warning("code_review: 读取 items.jsonl 失败: %s", e)
        if degraded_out is not None:
            degraded_out.append(True)
        return out
    # code-review item 5313ea86be3a（对齐 evolution._parse_items_text 的
    # 5c34aacdbeec 先例）：按 \n 硬分割而非 splitlines()——写侧
    # json.dumps(ensure_ascii=False) 不转义 U+2028/U+2029/NEL，splitlines()
    # 会按其边界拆行，含此类字符的台账记录（LLM 产出的 title/description/
    # evidence 可携带）裂成两个半行 JSON、双双解析失败，条目从全部按 index
    # 的读侧永久消失（半行仅以 corrupted_out 原样回写留痕，且每次读取都
    # 触发未节流的 JSON 损坏 WARNING）；落盘单行内唯一的真实换行即写侧追加
    # 的 \n，行尾 .strip() 兜住 \r\n，空行跳过语义不变。
    for lineno, line in enumerate(text.split("\n"), start=1):
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except (json.JSONDecodeError, RecursionError) as e:  # 超深嵌套行沿损坏行同路径留痕回写
            _logger.warning("code_review: items.jsonl 第 %s 行 JSON 损坏已跳过: %s", lineno, e)
            if corrupted_out is not None:
                corrupted_out.append(line)
            continue
        if isinstance(rec, dict) and isinstance(rec.get("item_id"), str):
            out[rec["item_id"]] = rec
        else:
            # 解析成功但无法入账（顶层非 dict / item_id 缺失或非字符串，如
            # 手工编辑混入的 {} 或 {"item_id": 123}）：与 JSON 损坏行同款
            # 待遇——记 WARNING 留痕 + 原样收进 corrupted_out 由回写侧追加
            # 回写保留。否则下次全量重写（_mutate_items_unlocked）即被静默
            # 清除，同为无法识别的台账内容一类留痕保留、一类无痕消失，台账
            # 内容丢失无从排查（code-review item 1e954a7a38ec，对齐
            # 9a358bba128c 的不静默丢弃契约）。
            _logger.warning(
                "code_review: items.jsonl 第 %s 行 JSON 可解析但无法入账"
                "（顶层非 dict 或 item_id 缺失/非字符串）已跳过: %.200s",
                lineno,
                line,
            )
            if corrupted_out is not None:
                corrupted_out.append(line)
    return out


def read_items(project_root) -> Dict[str, dict]:
    """读取 ``.fenix/code-review/items.jsonl``，按 item_id 建索引返回 dict。

    文件不存在按空集合处理；单行 JSON 损坏记 WARNING 后跳过（MUST NOT 让
    整个读取失败——dashboard 列表端点依赖此容错）。解析复用
    _read_items_unlocked（本函数本身无锁，直接走其不加锁实现，code-review
    item 07bedf124a12）。
    """
    return _read_items_unlocked(items_path(project_root))


def write_items(project_root, records) -> None:
    """全量写回 items.jsonl（读-改-写 + flock + 原子替换展开见 upsert_findings）。

    每条一行 JSON；调用方传入 ``records`` 兼容两种入参（docstring 既有契约）：
    - ``item_id → 记录 dict`` 的映射（直接取 .values()）；
    - 可迭代的记录序列。
    旧实现只按可迭代处理：真传入 dict 时迭代得到字符串键、全部被 continue
    跳过，最终 ``content = ""`` 会把台账整体清空——一次静默的全量丢失
    （code-review item f81b36084781）。此处入口统一归一化。
    同一 item_id MUST 只保留一条（dict 天然保证）。

    无生产调用方，仅供测试夹具使用；全量替换绕过读降级（degraded）/
    损坏行保留（corrupted）契约，调用方须自证整份记录完整后再落盘。
    """
    if isinstance(records, dict):
        records = list(records.values())
    recs: Dict[str, dict] = {}
    for rec in records:
        if not isinstance(rec, dict) or not isinstance(rec.get("item_id"), str):
            continue
        recs[rec["item_id"]] = rec
    content = "".join(json.dumps(recs[k], ensure_ascii=False) + "\n" for k in sorted(recs))

    path = items_path(project_root)

    def _do() -> None:
        _atomic_write(path, content)

    _with_lock(path, _do)


def _mutate_items_unlocked(
    path: Path,
    mutator,
    *,
    degraded_note: Optional[str] = None,
    strict_degraded: bool = False,
) -> None:
    """锁内使用的 items.jsonl 读-改-写单源（六处写路径共用样板）。

    upsert_findings / resolve_snapshot / set_item_status / _mark_in_spec /
    mark_resolved / mark_ignored 的同构闭包（锁内读取 → 守卫过滤 → sorted
    回写损坏行 → _atomic_write）收敛于此：``mutator(current) -> bool`` 对
    ``item_id → 记录 dict`` 原地施展各自的守卫过滤逻辑，返回是否需要落盘
    （False 即零命中不重写，对齐 9ec5d0c097ca 的 changed 短路）；True 则
    sorted 序列化 + JSON 损坏行原样回写保留（9a358bba128c：不静默丢弃）+
    原子替换。

    读降级（OSError 类）口径按各写路径既有行为逐路复刻、不借机统一：
    - ``strict_degraded=True``（须与 ``degraded_note`` 同传）：记 WARNING 后
      上抛 ``OSError``（_mark_in_spec 专属——SPEC 此刻已提交并注册，静默
      跳过会让 generate_fix_spec 误判置位成功、条目留在 open 下轮重复立项，
      8e0e362859de；上抛复用其置位写失败错误通道）；
    - 仅传 ``degraded_note``：记 WARNING（含该后缀文案）后拒绝本次全量替换
      保持台账原样（9a358bba128c——瞬时读故障窗口内的全量替换会把台账整体
      清空），mutator 不执行；
    - 二者皆缺省：不单独处置，降级读得空集后 mutator 照常执行
      （resolve_snapshot 靠零变更短路、set_item_status 走「条目不存在」，
      均为既有天然 no-op 口径）。

    MUST NOT 在此再加锁（_with_lock 契约禁止在 fn 内重入同一把锁）。
    """
    corrupted: List[str] = []
    read_degraded: List[bool] = []
    current = _read_items_unlocked(path, corrupted_out=corrupted, degraded_out=read_degraded)
    if read_degraded:
        if strict_degraded:
            # 防呆（code-review item 946b6afbed2e）：docstring 契约要求
            # strict_degraded 须与 degraded_note 同传，此处固化为代码约束——
            # 漏传时回退固定文案，避免日志/异常渲染出字面 None。
            note = degraded_note if degraded_note is not None else "原因未注明"
            _logger.warning("code_review: items.jsonl 读取降级，%s", note)
            raise OSError(f"items.jsonl 读取降级，{note}（{path}）")
        if degraded_note is not None:
            _logger.warning("code_review: items.jsonl 读取降级，%s", degraded_note)
            return
    if not mutator(current):
        return
    content = "".join(json.dumps(current[k], ensure_ascii=False) + "\n" for k in sorted(current))
    # JSON 损坏行原样回写保留（code-review item 9a358bba128c：不静默丢弃）
    content += "".join(raw + "\n" for raw in corrupted)
    _atomic_write(path, content)


# ── 指纹与归一化 ─────────────────────────────────────────────────────


def normalize_title(title: str) -> str:
    """标题归一化：去首尾空白、折叠内部连续空白为单空格、统一小写。

    保证同一问题跨轮 fingerprint 稳定（大小写/空白差异不产生新指纹）。
    """
    if not isinstance(title, str):
        title = str(title)
    return re.sub(r"\s+", " ", title.strip()).lower()


def fingerprint(file: str, category: str, title: str) -> str:
    """问题指纹：``sha1(f"{file}|{category}|{normalize_title(title)}")[:12]``。

    指纹去重权威（code-review-items 指纹去重场景）。
    """
    raw = f"{file}|{category}|{normalize_title(title)}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


# ── 快照核销来源标记与对账常量（evo-code-review-snapshot-writeoff-integrity）──
# 核销来源标记（R4）：快照核销统一写 resolution='snapshot_closed'，与合回
# 修复核销（mark_resolved 写 'code-fix-auto'）在台账字段、完成行与 dashboard
# 统计中分列——「假清零计入修复成果」的展示层混同面在此收口。存量
# resolution=None 的历史 resolved 条目按 snapshot_closed 口径解读，不回填
# 改写（design 决策 3）。
SNAPSHOT_CLOSED_RESOLUTION = "snapshot_closed"

# 对账阈值（R1/R5，design 决策 2）：归一化标题相似度 ≥ 0.55 视同同缺陷措辞
# 漂移。台账全量复核（2026-10-24）显示同缺陷双指纹对集中于 ≥0.82（最高
# 0.99），0.55 覆盖更重的措辞漂移形态并留出「真不同缺陷」的区分带（同组
# 跨指纹对中 ≥0.55 占 228/55979）。常量缺省，不新增配置键。
WRITEOFF_TITLE_SIMILARITY_THRESHOLD = 0.55

# 对账迁移时随观测记录刷新的展示字段（design 决策 5）：title/description/
# suggestion/evidence/line/severity + last_seen_at（核销时刻）+ review 元数据
# （review_id/review_kind/reviewed_at 仅观测记录携带时刷新）。file/category
# 是对账分组键（同组才可能命中），迁移不改变；item_id/first_seen_at/status/
# spec_name/spec 保持存量稳定（龄期与归属不因迁移漂移）。
_MIGRATE_DISPLAY_FIELDS = ("title", "description", "suggestion", "evidence", "line", "severity")
_MIGRATE_REVIEW_FIELDS = ("review_id", "review_kind", "reviewed_at")


# severity 归一映射（2026-09-23 根治漂移）：契约四档 critical|major|minor|info
# （agents/code-review.md「严重度定义」），但第一步 ocr scan 产出自带
# high/medium/low 值域，经 agent「原样透传」落台账（归一责任在 agent、写侧
# 此前无校验，实测漂移 80/543 条）。口径与 dashboard/data/artifacts.py 的
# verify-bugs 归一一致：high/medium→major、low→minor。severity 不参与
# fingerprint，归一不影响条目去重。
_SEVERITY_NORMALIZE = {
    "critical": "critical",
    "high": "major",
    "major": "major",
    "medium": "major",
    "minor": "minor",
    "low": "minor",
    "info": "info",
}


def normalize_severity(value) -> str:
    """severity 归一：漂移值域 high/medium/low 映射回契约四档。

    空/缺失回 info（与原 ``or "info"`` 缺省同语义）；表内命中归一；未知值
    原样透传（fail-open，同 artifacts.py 先例——读侧/前端有兜底排序与色系）。
    """
    raw = str(value or "info")
    return _SEVERITY_NORMALIZE.get(raw, raw)


# ── severity 分级门限（evo-add-codefix-severity-batch-gate）────────────
#
# 谓词单一函数供给 code_review.generate_fix_spec（候选层）与
# code_fix.select_batch / checkpoint（选批层）两处导入，避免规则漂移
# （design §3「双入口同门」）。门限比较按档位序 info < minor < major <
# critical；regression- 前缀条目（回归来源）豁免门限，保持既有当日重修
# 语义；code-review 来源未知档位按低于门限处理（fail-open 挂起而非误修）。

SEVERITY_GATE_MIN_DEFAULT = "major"
MINOR_BATCH_CADENCE_DEFAULT = 7

# 挂起标记字段名（evo-add-codefix-severity-batch-gate 2.1）：与既有
# WIP-defer 延迟合回台账（core/code_fix.py fix-deferred.json /
# _deferred_item_ids / first_deferred_at）显式区分——两机制不共载体、
# 不共放行判据（spec「deferred 与链收敛对账」Requirement）。
SEVERITY_DEFERRED_FIELD = "severity_deferred"
SEVERITY_DEFERRED_SINCE_FIELD = "severity_deferred_since"

# 档位序（低 → 高）：周批窗口与门限比较共用同一排序基准
_SEVERITY_GATE_TIERS = ("info", "minor", "major", "critical")
_SEVERITY_GATE_RANK = {tier: rank for rank, tier in enumerate(_SEVERITY_GATE_TIERS)}

# 周批窗口换算基数（秒/天）
_SEVERITY_GATE_DAY_SECONDS = 86400


def severity_gate_rank(value) -> int:
    """severity 档位序：info(0) < minor(1) < major(2) < critical(3)。

    已知漂移值域（high/medium/low）先经 normalize_severity 映射回契约四档
    再查序（code-review item 1e41ed9db29f：外部直写/手工编辑台账上的漂移
    档位按映射后档位参与门限与周批窗口判定，不再 rank -1 恒挂起且绕过
    design §5 的未知档位 warn-once 留痕；与 design「normalize_severity 把
    high/medium→major、low→minor 归一」的门限比较口径一致）。
    未知/缺失档位回 -1（低于任何门限）：词表硬编码 severity 的评审来源
    若未来出现新档位，须显式映射后才能进入选批（design §5）；缺失档位同
    口径处理（写侧 upsert_findings 经 normalize_severity 恒产词表值，缺失
    只可能来自外部直写的台账记录）。
    """
    raw = str(value or "")
    if not raw:
        return -1
    return _SEVERITY_GATE_RANK.get(normalize_severity(raw), -1)


def _normalize_cadence(value) -> int:
    """minor_batch_cadence 归一：正整数原样返回，否则回退缺省。

    bool 是 int 子类须显式排除（True 会被当 1 天窗口）；0/负数/非 int 一律
    回退 MINOR_BATCH_CADENCE_DEFAULT。severity_gate_from_config_segment /
    severity_gate_open / severity_gate_release_due 三处共用，校验口径单源
    （code-review item f164f3716dca，纯收敛零行为变化）。
    """
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return MINOR_BATCH_CADENCE_DEFAULT


def is_regression_finding(rec) -> bool:
    """regression- 前缀条目判别：回归来源豁免 severity 门限。

    回归复发（add-regression-auto-fix）保持既有当日重修语义，不参与
    minor/info 延后累积；「未知档位按低于门限」规则亦不作用于本来源
    （其 severity 为 high/medium/low 值域，design §2）。
    """
    return str((rec or {}).get("category") or "").startswith("regression-")


def severity_meets_gate(rec, gate) -> bool:
    """达门限判别（不含周批窗口）：regression- 豁免恒真。

    severity 档位序达到 ``min_immediate_severity`` 即为真；未知/缺失档位
    （rank -1）低于任何门限恒假（fail-open 挂起）。门限值本身为词表外
    （直传 gate dict 绕过 severity_gate_from_config_segment 归一的形态，
    如测试替身/未来调用方）时回退缺省门限——否则 min_rank -1 使任何条目
    恒判达门限，门限整体失效，方向与「未知档位按低于门限」fail-open 相反
    （与 core/config.py 及 severity_gate_from_config_segment 的非法值回退
    口径一致，同输入无论是否经上游归一判别结果相同）。
    """
    if is_regression_finding(rec):
        return True
    min_sev = (gate or {}).get("min_immediate_severity") or SEVERITY_GATE_MIN_DEFAULT
    min_rank = severity_gate_rank(min_sev)
    if min_rank < 0:
        min_rank = severity_gate_rank(SEVERITY_GATE_MIN_DEFAULT)
    return severity_gate_rank((rec or {}).get("severity")) >= min_rank


def severity_gate_from_config_segment(seg) -> Optional[dict]:
    """从 ``get_code_review_fix_config`` 段读取器输出取门限生效值。

    段读取器已做词表/正整数校验回退（core/config.py 1.1），此处对「测试
    替身 config 段未走读取器」的形态做同款兜底归一；checkpoint 选批与
    severity_gate_config（磁盘解析路径）共用本归一，避免双处漂移。

    总开关（2026-10-11）：``severity_batch_gate_enabled`` 缺省关闭——
    关闭时返回 ``None``（门限/周批整体旁路，当天发现的所有内容当天
    处理）；仅显式 ``True`` 时返回门限 dict。非 bool 值视同关闭（与
    读取器严格 bool 口径一致，测试替身段兜底）。
    """
    segd = seg or {}
    enabled = segd.get("severity_batch_gate_enabled", False)
    if not isinstance(enabled, bool):
        enabled = False
    if not enabled:
        return None
    min_sev = segd.get("min_immediate_severity")
    if not (isinstance(min_sev, str) and min_sev in _SEVERITY_GATE_RANK):
        min_sev = SEVERITY_GATE_MIN_DEFAULT
    cadence = _normalize_cadence(segd.get("minor_batch_cadence"))
    return {"min_immediate_severity": min_sev, "minor_batch_cadence": cadence}


def severity_gate_config(project_root) -> Optional[dict]:
    """解析 severity 门限生效值（模块级调用方路径，磁盘配置 fail-open）。

    沿 ``_stall_alert_minutes`` 同款范式：配置层任何异常回退缺省，不中断
    评审与修复主链。总开关关闭（缺省）时返回 ``None``＝门限旁路
    （severity_gate_from_config_segment 2026-10-11 缺省翻转）。
    """
    try:
        from core.config import ConfigLoader

        seg = ConfigLoader.get_code_review_fix_config(
            ConfigLoader.resolve_config(project_root)
        )
    except Exception:  # noqa: BLE001 — 配置层任何异常回退缺省
        seg = {}
    return severity_gate_from_config_segment(seg)


# ── 台账准入门（narrow-review-fix-loop）──────────────────────────────
#
# 审查发现进入 items.jsonl 前的准入判别：台账只装有限缺陷集（major+，
# 或 correctness/security 的 minor），其余（info、其他类别的 minor、未知
# 档位）在 upsert_findings 入口直接丢弃只计数。regression- 前缀条目豁免
# （回归来源保持既有当日重修语义，与 severity 门限的豁免口径同源）。
# 配置两档：``defect``（缺省，准入谓词生效）| ``all``（兼容旧口径，恒
# 准入，作回滚通道）。准入与 severity 门限正交：本门管「什么进台账」，
# 门限管「进台账的什么当天修」。

LEDGER_ADMISSION_VALUES = ("defect", "all")
LEDGER_ADMISSION_DEFAULT = "defect"

# defect 档下 minor 准入的类别集合（归一化后精确匹配）。单点扩表位：
# 日后需要时在此追加（design D2，不做类别白名单可配）。
_ADMITTED_MINOR_CATEGORIES = ("correctness", "security")


def _normalize_admission_category(value) -> str:
    """准入判别的 category 归一：去首尾空白、小写（与 minor 准入口径一致）。"""
    return str(value or "").strip().lower()


def finding_admitted(finding, policy: str = LEDGER_ADMISSION_DEFAULT) -> bool:
    """台账准入谓词（纯函数）：发现是否允许进入 items.jsonl。

    ``policy`` 为 ``all`` 时恒准入（逐字节旧行为）；其余取值（含缺省
    ``defect``）按有限缺陷集判别。非 dict 输入按不准入处理（与 upsert
    既有「非 dict 发现跳过」口径一致，两档同样生效）。本函数不读台账、
    不写台账，供 ``upsert_findings`` 与测试直调。
    """
    if not isinstance(finding, dict):
        return False
    if policy == "all":
        return True
    category = _normalize_admission_category(finding.get("category"))
    if category.startswith("regression-"):
        return True
    severity = normalize_severity(finding.get("severity"))
    if severity in ("critical", "major"):
        return True
    if severity == "minor" and category in _ADMITTED_MINOR_CATEGORIES:
        return True
    return False


def ledger_admission_config(project_root) -> str:
    """解析台账准入档位生效值（模块级调用方路径，磁盘配置 fail-open）。

    沿 ``severity_gate_config`` 同款范式：配置层任何异常回退缺省
    ``defect``，不中断评审与修复主链。词表外取值（读取器已回退缺省，
    此处对测试替身段兜底同口径）同样回 ``defect``。
    """
    try:
        from core.config import ConfigLoader

        seg = ConfigLoader.get_code_review_config(
            ConfigLoader.resolve_config(project_root)
        )
        value = (seg or {}).get("ledger_admission", LEDGER_ADMISSION_DEFAULT)
    except Exception:  # noqa: BLE001 — 配置层任何异常回退缺省
        value = LEDGER_ADMISSION_DEFAULT
    return value if value in LEDGER_ADMISSION_VALUES else LEDGER_ADMISSION_DEFAULT


# 相似去重（二级去重，narrow-review-fix-loop）：同一问题的措辞漂移合并
# 到既有条目而非新增。候选为同 ``file`` 且 ``|line 差| ≤ 30`` 的既有条目
# （每条发现最多比对 50 个最近邻候选）；归一化标题与候选 ``title`` 或其
# ``alias_titles`` 任一的相似度（difflib.SequenceMatcher.ratio）达到
# ``WRITEOFF_TITLE_SIMILARITY_THRESHOLD`` 即判同一问题。阈值/别名表上限
# 单源本段常量。
SIMILAR_DEDUP_LINE_WINDOW = 30
SIMILAR_DEDUP_MAX_CANDIDATES = 50
ALIAS_TITLES_LIMIT = 5

# 相似命中后按既有更新分支刷新的展示字段（不含 title/category/file：
# 三者是分组与指纹的构成/分组键，刷新会使条目存量 fingerprint 与
# file|category|title 复算值脱钩，并丢「旧措辞锚」，链式漂移比对失效；
# 与 resolve_snapshot 迁移的 _MIGRATE_DISPLAY_FIELDS 刻意差异点）。
_SIMILAR_REFRESH_FIELDS = ("line", "severity", "description", "suggestion", "evidence")

# 相似命中且既有条目为终态时的复发计数字段（open/in_spec 不计数）。
_RECURRENCE_COUNTED_STATUSES = ("resolved", "ignored")


def _ledger_line_int(value) -> int:
    """相似去重候选用 line 容错归一：非数值/0/None 回 0（不参与比对）。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _append_alias_title(rec: dict, new_title: str) -> None:
    """把相似命中的新措辞追加进条目 ``alias_titles``（去重、上限 5、超出丢最早）。

    去重按归一化标题比对（与 title 及既有别名任一相同即不追加）；存储
    原始措辞（比对侧统一 normalize_title，存储侧不预归一以保展示可读）。
    """
    norm_new = normalize_title(new_title)
    if not norm_new:
        return
    if norm_new == normalize_title(str(rec.get("title") or "")):
        return
    aliases = [a for a in (rec.get("alias_titles") or []) if isinstance(a, str)]
    if any(normalize_title(a) == norm_new for a in aliases):
        return
    aliases.append(str(new_title))
    while len(aliases) > ALIAS_TITLES_LIMIT:
        aliases.pop(0)
    rec["alias_titles"] = aliases


def _bump_recurrence_count(rec: dict) -> None:
    """终态条目复发计数 +1（缺省视 0；脏形态回 0 后计 1）。

    精确指纹命中与相似命中分流后的终态既有条目共用（recall
    fix-review-writeoff-chain-and-terminal-dedup 2.1/2.2）：只累加
    ``recurrence_count``，不改展示字段、不追加别名、不重开。
    """
    try:
        prev_rc = int(rec.get("recurrence_count") or 0)
    except (TypeError, ValueError):
        prev_rc = 0
    rec["recurrence_count"] = prev_rc + 1


def _find_similar_candidate(
    by_file: Dict[str, list], file_: str, title: str, line: int
) -> Optional[dict]:
    """二级去重匹配（纯读侧）：返回同文件邻域标题相似命中的既有条目或 None。

    候选：同 ``file``、``|line 差| ≤ 30``、``line`` 有效（0/None 条目不
    参与）的既有条目，按行距升序取前 ``SIMILAR_DEDUP_MAX_CANDIDATES`` 个；
    归一化标题与候选 ``title`` / ``alias_titles`` 任一比对，首个达到
    ``WRITEOFF_TITLE_SIMILARITY_THRESHOLD`` 者胜出。候选按状态分流
    （fix-review-writeoff-chain-and-terminal-dedup 2.1）：open / in_spec
    命中即返回；终态命中仅作回退——同位置同时存在 open 与终态候选时取
    open 合并（仍在修复池的条目不该被旁路成复发新建），扫描完全部候选
    仍只有终态命中时返回首个终态候选。
    """
    norm_title = normalize_title(title)
    if not norm_title or not line:
        return None
    scored: list = []
    for cand in by_file.get(file_) or ():
        cand_line = _ledger_line_int(cand.get("line"))
        if not cand_line:
            continue
        dist = abs(cand_line - int(line))
        if dist > SIMILAR_DEDUP_LINE_WINDOW:
            continue
        scored.append((dist, cand))
    if not scored:
        return None
    scored.sort(key=lambda t: t[0])
    terminal_hit: Optional[dict] = None
    for _dist, cand in scored[:SIMILAR_DEDUP_MAX_CANDIDATES]:
        titles = [cand.get("title"), *(cand.get("alias_titles") or [])]
        for t in titles:
            sim = difflib.SequenceMatcher(None, norm_title, normalize_title(str(t or ""))).ratio()
            if sim >= WRITEOFF_TITLE_SIMILARITY_THRESHOLD:
                if cand.get("status") not in _RECURRENCE_COUNTED_STATUSES:
                    return cand
                if terminal_hit is None:
                    terminal_hit = cand
                break
    return terminal_hit


def _parse_gate_ts(value) -> Optional[float]:
    """挂起时间锚解析（epoch 秒）：ISO8601；解析失败回 None（窗口按未到）。

    走 timelib.parse_ts 唯一解析入口（naive 串按本地时区解读——全仓唯一
    策略；本模块挂起锚写入侧 _now_iso() 落带 +00:00 偏移的 UTC aware 串，
    不受影响）。
    """
    dt = parse_ts(str(value))
    if dt is None:
        return None
    return dt.timestamp()


def _gate_anchor_ts(rec) -> Optional[float]:
    """挂起锚逐字段解析（severity_gate_open / severity_gate_release_due 共用）。

    先解析 ``severity_deferred_since``，不可解析再回退 ``first_seen_at``
    （item 9e7e6a72def4：``or`` 选值在 deferred_since 为非空不可解析串时
    短路选定该值、存量 first_seen_at 回退语义对脏字段失效，条目恒挂起无
    法自愈）。两锚均不可解析时 warn-once 留痕（写侧恒产可解析 ISO，仅
    手工编辑/外部直写损坏锚触发），使恒挂起条目可排查。
    """
    recd = rec or {}
    anchor = _parse_gate_ts(recd.get(SEVERITY_DEFERRED_SINCE_FIELD))
    if anchor is None:
        anchor = _parse_gate_ts(recd.get("first_seen_at"))
    if anchor is None and _warn_once(
        ("gate-anchor-unparseable", recd.get("item_id"))
    ):
        _logger.warning(
            "code_review: 条目 %s 挂起锚不可解析（severity_deferred_since=%r、"
            "first_seen_at=%r 均无效），周批窗口按未到处理（保持挂起），"
            "请人工修复锚字段",
            recd.get("item_id"),
            recd.get(SEVERITY_DEFERRED_SINCE_FIELD),
            recd.get("first_seen_at"),
        )
    return anchor


def severity_gate_open(rec, gate=None, now_ts=None, release_due=False) -> bool:
    """severity 谓词（单一函数）：条目当前是否可进当日修复批。

    - regression- 前缀条目豁免门限（恒可进当日批）；
    - severity 达 ``min_immediate_severity``：当日批；
    - 低于门限：挂起，距挂起锚（``severity_deferred_since``，缺位回退
      ``first_seen_at``——存量条目零回填）达 ``minor_batch_cadence`` 天的
      周批窗口时放行；``release_due=True``（组放行窗口到期，由
      ``severity_gate_release_due`` 判定）时低于门限条目整组放行。

    ``gate`` 为 ``None``（总开关关闭，2026-10-11）：恒 True＝全放行
    当日批（无门限即无挂起）。
    """
    if gate is None:
        return True
    if severity_meets_gate(rec, gate):
        return True
    if release_due:
        return True
    cadence = _normalize_cadence((gate or {}).get("minor_batch_cadence"))
    anchor = _gate_anchor_ts(rec)
    if anchor is None:
        return False
    if now_ts is None:
        now_ts = datetime.now(timezone.utc).timestamp()
    return (now_ts - anchor) >= cadence * _SEVERITY_GATE_DAY_SECONDS


def severity_gate_release_due(recs, gate=None, now_ts=None) -> bool:
    """周批组放行窗口判定：挂起集中最早锚距今达 ``minor_batch_cadence`` 天。

    「整组放行」（design §2）：窗口到期时累积的全部低于门限条目一并进入
    当批（非逐条到期逐条放行）。锚取每条 ``severity_deferred_since``（缺位
    回退 ``first_seen_at``）的最早值；达门限/豁免条目不参与挂起组。挂起集
    为空或锚均不可解析 → False（窗口未到）。

    ``gate`` 为 ``None``（总开关关闭）：恒 False＝无挂起组（窗口恒未到）。
    ``recs`` 由调用方限定 open 池（resolved/ignored 条目的残留老锚
    MUST NOT 参与窗口判定——2026-10-11 口径修复，与 select_batch 同池）。
    """
    if gate is None:
        return False
    cadence = _normalize_cadence((gate or {}).get("minor_batch_cadence"))
    earliest = None
    for rec in recs or ():
        if not isinstance(rec, dict) or severity_meets_gate(rec, gate):
            continue
        anchor = _gate_anchor_ts(rec)
        if anchor is not None and (earliest is None or anchor < earliest):
            earliest = anchor
    if earliest is None:
        return False
    if now_ts is None:
        now_ts = datetime.now(timezone.utc).timestamp()
    return (now_ts - earliest) >= cadence * _SEVERITY_GATE_DAY_SECONDS


def apply_severity_gate_marker(rec, gate) -> bool:
    """按门限维护条目挂起标记（原位改写，返回是否有改动；落盘由调用方
    在既有读-改-写锁内完成）。

    - 达门限 / regression- 豁免：清挂起标记——重复发现把 severity 刷到
      达门限档位时按当日批处置并清除挂起标记（design §2）；
    - 低于门限：置标记；``severity_deferred_since`` 保留首个锚（同指纹
      重复发现刷新展示字段时不重置，周批窗口以首挂起时刻起算）。

    ``gate`` 为 ``None``（总开关关闭，2026-10-11）：不改标记返回 False
    （挂起标记留存量无害——读侧 ``gate`` 关闭时不消费；重开开关时周批
    窗口仍以首挂起锚起算）。
    """
    if gate is None:
        return False
    if severity_meets_gate(rec, gate):
        if rec.get(SEVERITY_DEFERRED_FIELD) is None and rec.get(
            SEVERITY_DEFERRED_SINCE_FIELD
        ) is None:
            return False
        rec.pop(SEVERITY_DEFERRED_FIELD, None)
        rec.pop(SEVERITY_DEFERRED_SINCE_FIELD, None)
        return True
    sev = str(rec.get("severity") or "")
    if sev and sev not in _SEVERITY_NORMALIZE:
        # 未知档位告警（design §5）：fail-open 挂起而非误修。warn-once 节流
        # （item d339113aea96）：词表外档位 fail-open 原样透传会长期留存，
        # 每轮 upsert/迁移都走到这里——同键（条目+档位）进程内至多放行一次。
        if _warn_once(("unknown-severity", rec.get("item_id"), sev)):
            _logger.warning(
                "code_review: 条目 %s severity %r 非 severity 词表值，"
                "按低于门限挂起（周批窗口后放行）",
                rec.get("item_id"),
                sev,
            )
    changed = False
    if rec.get(SEVERITY_DEFERRED_FIELD) is None:
        rec[SEVERITY_DEFERRED_FIELD] = True
        changed = True
    if rec.get(SEVERITY_DEFERRED_SINCE_FIELD) is None:
        rec[SEVERITY_DEFERRED_SINCE_FIELD] = _now_iso()
        changed = True
    return changed


def severity_deferred_open_ids(project_root, gate=None, now_ts=None,
                               exclude_ids=None) -> set:
    """open 且低于门限且未到周批窗口的条目 id 集（链收敛对账的挂起集）。

    组放行窗口到期时挂起集为空（整组已可进批，选批层将自然放行）。
    台账读失败按空集 fail-open（对账面只影响收敛文案分级，不影响选批）。

    口径（2026-10-11 误报修复）：与 ``select_batch`` 同池判定——池限定
    open 条目并排除 ``exclude_ids``（调用方传链内跳过集/失败档案并集，
    与选批排除同口径）；组放行窗口基于同池计算。resolved/ignored 条目的
    残留挂起锚 MUST NOT 参与窗口判定（曾令 release_due 误判到期 → 挂起
    集恒空 → blocked 误落 failed_batch_retained「链内跳过/预算内失败」
    文案而非 severity_deferred 健康等待态）。

    ``gate`` 为 ``None``（总开关关闭）：恒空集（无门限无挂起）。调用方
    显式传 ``None`` 即「已判定关闭」，本函数不回读磁盘配置（与
    severity_gate_open / severity_gate_release_due 同族谓词语义一致，
    配置解析职责在调用方，code-review item e2df6968c1ae）。
    """
    if gate is None:
        return set()
    g = gate
    try:
        items = read_items(project_root)
    except Exception:  # noqa: BLE001 — 读失败按空集（不误判收敛语义）
        return set()
    excluded = set(str(i) for i in (exclude_ids or ()))
    pool = [
        rec
        for rec in items.values()
        if isinstance(rec, dict)
        and rec.get("status") == "open"
        and str(rec.get("item_id")) not in excluded
    ]
    release = severity_gate_release_due(pool, g, now_ts=now_ts)
    return {
        str(rec.get("item_id"))
        for rec in pool
        if not severity_gate_open(rec, g, now_ts=now_ts, release_due=release)
    }


def _item_id(project: str, file: str, fp: str) -> str:
    """条目稳定 id：``sha1(project|file|fingerprint)[:12]``。

    同一问题重复观测不变（同一项目/文件/指纹 → 同 id）。
    """
    return hashlib.sha1(f"{project}|{file}|{fp}".encode("utf-8")).hexdigest()[:12]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _coerce_line(value) -> int:
    """把 LLM/ocr 产出的 ``line`` 字段容错归一为 int。

    agent 常写出非纯数字形态（``"12-15"`` / ``"L12"`` / ``"N/A"`` / 浮点串），
    直接 ``int()`` 会抛 ValueError/TypeError 并穿透 ``_with_lock``，使整轮落账
    被判失败（code-review item 26cc257399e7 / 9e4636798ccd）——与本函数「缺
    关键字段的发现跳过，不整批失败」的取向相悖。容错策略：先试 int，失败则
    用正则提取首个整数段，仍无则回退 1（行号仅用于排序展示，非事实字段）。
    """
    if value is None or value == "":
        return 1
    if isinstance(value, bool):
        return 1
    if isinstance(value, int):
        # 负数/0 与缺省回退同基准钳到 ≥1（与字符串分支口径对齐）
        return max(value, 1)
    if isinstance(value, float):
        # NaN/inf 截断为 int 会抛 ValueError/OverflowError（前置的 None/空串/
        # bool/int 条件均不覆盖），显式先行回退 1（value != value 仅 NaN 为
        # 真）；其余截断结果与 int 分支同口径钳到 ≥1
        #（0.9 → 1、-3.5 → 1，避免落账出 0/负行号）
        if value != value or math.isinf(value):
            return 1
        return max(int(value), 1)
    m = re.search(r"\d+", str(value))
    if m:
        try:
            # 提取段可能为 "0"（"0.9"/"L0" 等字符串形态命中 "0"），与
            # int/float 分支同口径钳到 ≥1，避免落账出 0/负行号
            return max(int(m.group(0)), 1)
        except ValueError:
            return 1
    return 1


# ── 条目 upsert（读-改-写 + flock） ─────────────────────────────────


def upsert_findings(
    project_root, findings: List[dict], review_id: str, review_kind: str, spec_map: Optional[dict] = None
) -> dict:
    """按 fingerprint 去重写入审查发现到台账（读-改-写 + flock 原子）。

    ``findings``: agent 逐文件审查产出的结构化发现列表，每条至少含
        file / category / title / severity / description / suggestion /
        evidence / line（可选，缺省 1）。
    ``review_id``: 本次 review run 的 run_id（code-review-<epoch>）。
    ``review_kind``: scheduled / manual_full / manual_window。
    ``spec_map``: fingerprint → spec_name 映射（可选，ingest 时已关联修复
        SPEC 的条目直接带归属）。

    去重语义：同 fingerprint 已存在 → 刷新除 status / spec_name /
    first_seen_at 外的全部展示字段（file / line / severity / category /
    title / description / suggestion / evidence / last_seen_at / review_id /
    review_kind / reviewed_at；spec_name 仅原值为空且本轮有关联时补写），
    命中 resolved / ignored 条目时同时 ``recurrence_count += 1``（只计复发
    不重开）；不存在 → 先做二级去重（同文件 ±30 行邻域归一化标题相似度
    命中既有条目：open / in_spec 按相似合并刷新，MUST NOT 改写
    fingerprint/item_id/first_seen_at/status/spec_name，新措辞追加进
    alias_titles；resolved / ignored 终态命中 MUST NOT 合并，按新发现插入
    新 open 条目并写 ``recurrence_of: <既有 item_id>``，既有条目只累加
    recurrence_count——修复引入的新缺陷要回修复池，fix
    review-writeoff-chain-and-terminal-dedup 2.1），仍未命中 → 插入新条目
    （status=open，first_seen_at == last_seen_at == now）。指纹未命中但
    item_id 复算命中缺 fingerprint 的存量条目时按更新分支同口径刷新
    （WARNING 留痕），不以插入覆写其终态。

    准入门（narrow-review-fix-loop）：每条发现在计算指纹之前先经
    ``finding_admitted`` 判别，不准入即跳过（不插入、不更新、不参与相似
    合并）并计入 ``skipped_admission``；``all`` 档恒准入。

    Returns: ``{"inserted": n, "updated": n, "skipped_admission": n,
    "merged_similar": n, "recurrence_opened": n}``（``merged_similar`` 是
    ``updated`` 的子集；``recurrence_opened`` 是 ``inserted`` 的子集——
    终态相似命中新建的复发条目数）；读降级拒写轮次追加 ``"degraded":
    True``——拒写与本轮零发现在 inserted/updated 上同为零值，消费方凭该
    信号程序化区分（item d3d0203509b1）。
    """
    spec_map = spec_map or {}
    now = _now_iso()
    project = str(Path(project_root).name) or str(project_root)
    path = items_path(project_root)
    inserted = 0
    updated = 0
    skipped_admission = 0
    merged_similar = 0
    # 复发新建计数（fix-review-writeoff-chain-and-terminal-dedup 2.1）：
    # 相似命中终态条目而新建的 open 条目数（inserted 的子集）
    recurrence_opened = 0
    # mutator 是否真正执行（item d3d0203509b1）：degraded_note 拒写路径下
    # _mutate_items_unlocked 不进 mutator，以此区分「落账被拒」与「零发现」。
    mutator_ran = False
    # severity 门限生效值（evo-add-codefix-severity-batch-gate 2.1）：锁外
    # 解析（磁盘配置读取不进 flock 临界区）。挂起标记随落账维护——低于
    # 门限条目首次观测即带挂起锚（首个 severity_deferred_since），选批/
    # 候选两层凭同一谓词判周批窗口；severity 刷到达门限档位时清标记
    # （升档晋级按当日批处置）。
    gate = severity_gate_config(project_root)
    # 准入档位（narrow-review-fix-loop）：锁外解析，同 gate 口径。
    admission_policy = ledger_admission_config(project_root)

    def _apply(current: Dict[str, dict]) -> bool:
        nonlocal inserted, updated, skipped_admission, merged_similar, mutator_ran
        nonlocal recurrence_opened
        mutator_ran = True
        by_fp: Dict[str, dict] = {}
        # 相似去重的既有条目索引（按 file；含缺 fingerprint 的条目——
        # 二级去重对它们同样生效）。line 无效（0/None）的条目入索引但
        # 匹配时被行窗过滤跳过。
        by_file: Dict[str, list] = {}
        for rec in current.values():
            fp = rec.get("fingerprint")
            if isinstance(fp, str):
                by_fp[fp] = rec
            f = str(rec.get("file") or "")
            if f:
                by_file.setdefault(f, []).append(rec)
        for finding in findings:
            if not isinstance(finding, dict):
                continue
            # 准入门（narrow-review-fix-loop）：在计算指纹之前判别，不准入
            # 即跳过——不插入、不更新、不参与相似合并、不写 alias_titles。
            if not finding_admitted(finding, admission_policy):
                skipped_admission += 1
                continue
            file_ = str(finding.get("file") or "")
            category = str(finding.get("category") or "")
            title = str(finding.get("title") or "")
            if not file_ or not title:
                # 缺关键字段的发现跳过（不整批失败），但按 (review_id, 缺失
                # 字段名) warn-once 留痕（item c638f1b27bea）：agent 产出格式
                # 漂移（如 title 字段改名/漏出）时整轮发现被无声丢弃、台账零
                # 增长无从排查——与 read_review_out_rows 缺 file 行的 WARNING
                # 同口径，不打断本批其余发现的入账。
                for field, value in (("file", file_), ("title", title)):
                    if not value and _warn_once(("upsert-skip-field", review_id, field)):
                        _logger.warning(
                            "code_review: run %s 有发现缺关键字段 %s，已跳过（不整批失败）",
                            review_id, field,
                        )
                continue
            fp = fingerprint(file_, category, title)
            rec = by_fp.get(fp)
            if rec is None:
                # 缺 fingerprint 的存量条目不进 by_fp 索引（手工编辑/外部直写/
                # 旧版本产物），但同一问题的 item_id 可由 project|file|fp 复算
                # 命中——补进索引后走下方既有更新分支（仅刷展示字段，status/
                # spec_name/first_seen_at 不动），避免落入插入分支被
                # current[item_id] = rec 无条件覆写：终态 resolved/ignored/
                # in_spec 静默重置回 open、first_seen_at 归零。对齐
                # resolve_snapshot 对同类条目的跳过+WARNING 防护与
                # evolution.ingest_item 的终态重入库守卫。
                rec = current.get(_item_id(project, file_, fp))
                if rec is not None:
                    by_fp[fp] = rec
                    _logger.warning(
                        "code_review: run %s 命中缺 fingerprint 的存量条目 %s"
                        "（同一问题按 item_id 复算），仅刷新展示字段，"
                        "status/spec_name/first_seen_at 保持不动",
                        review_id, rec.get("item_id"),
                    )
            similar_hit = False
            if rec is None:
                # 二级去重（narrow-review-fix-loop）：精确指纹未命中时与同
                # 文件 ±30 行邻域的既有条目做归一化标题相似度比对，命中即
                # 按同一条目刷新而非新增。
                rec = _find_similar_candidate(
                    by_file, file_, title, _coerce_line(finding.get("line"))
                )
                similar_hit = rec is not None
            base = {
                "file": file_,
                "line": _coerce_line(finding.get("line")),
                "severity": normalize_severity(finding.get("severity")),
                "category": category,
                "title": title,
                "description": str(finding.get("description") or ""),
                "suggestion": str(finding.get("suggestion") or ""),
                "evidence": str(finding.get("evidence") or ""),
                "fingerprint": fp,
            }
            if rec is None:
                rec = {
                    "item_id": _item_id(project, file_, fp),
                    "project": project,
                    "review_id": review_id,
                    "review_kind": review_kind,
                    "reviewed_at": now,
                    "spec": str(finding.get("spec") or ""),
                    "status": "open",
                    "spec_name": spec_map.get(fp),
                    "first_seen_at": now,
                    "last_seen_at": now,
                }
                rec.update(base)
                apply_severity_gate_marker(rec, gate)
                current[rec["item_id"]] = rec
                by_fp[fp] = rec
                by_file.setdefault(file_, []).append(rec)
                inserted += 1
            elif similar_hit and rec.get("status") in _RECURRENCE_COUNTED_STATUSES:
                # 相似命中终态条目（resolved/ignored）→ 新建复发条目
                # （fix-review-writeoff-chain-and-terminal-dedup 2.1，spec
                # 「指纹去重」要求）：同一位置在修复后以相似措辞再被报出，
                # 更可能是修复引入的新缺陷而非措辞漂移（实证 26c26c2585ec
                # ——修复本身在同一位置引入判空恒真的新缺陷，合并为别名会
                # 让它逃出修复池）。按新发现插入全新 open 条目（自己的
                # item_id / fingerprint / first_seen_at / 展示字段），写
                # recurrence_of 指向既有条目；既有条目只累加
                # recurrence_count，不改展示字段、不追加别名、不重开。
                new_rec = {
                    "item_id": _item_id(project, file_, fp),
                    "project": project,
                    "review_id": review_id,
                    "review_kind": review_kind,
                    "reviewed_at": now,
                    "spec": str(finding.get("spec") or ""),
                    "status": "open",
                    "spec_name": spec_map.get(fp),
                    "first_seen_at": now,
                    "last_seen_at": now,
                    "recurrence_of": rec.get("item_id"),
                }
                new_rec.update(base)
                apply_severity_gate_marker(new_rec, gate)
                current[new_rec["item_id"]] = new_rec
                by_fp[fp] = new_rec
                by_file.setdefault(file_, []).append(new_rec)
                _bump_recurrence_count(rec)
                inserted += 1
                recurrence_opened += 1
            elif similar_hit:
                # 相似合并（narrow-review-fix-loop）：按既有条目刷新而非新增。
                # 刷新面限展示字段（line/severity/description/suggestion/
                # evidence）+ review 元数据；fingerprint/item_id/first_seen_at/
                # status/spec_name/title/category/file 保持存量（title/category
                # 是指纹构成与分组键，刷新会使条目存量 fingerprint 脱钩并丢
                # 「旧措辞锚」——链式漂移比对依赖它）。新措辞追加进
                # alias_titles。本分支现仅覆盖 open / in_spec 既有条目——
                # 终态命中已被上一分支分流为复发新建。
                for key in _SIMILAR_REFRESH_FIELDS:
                    rec[key] = base[key]
                rec["last_seen_at"] = now
                rec["review_id"] = review_id
                rec["review_kind"] = review_kind
                rec["reviewed_at"] = now
                _append_alias_title(rec, title)
                apply_severity_gate_marker(rec, gate)
                merged_similar += 1
                updated += 1
            else:
                # 已存在（精确指纹命中）：仅刷新可变字段，状态/归属/首见时间不动
                rec.update(base)
                rec["last_seen_at"] = now
                rec["review_id"] = review_id
                rec["review_kind"] = review_kind
                rec["reviewed_at"] = now
                if not rec.get("spec_name") and spec_map.get(fp):
                    rec["spec_name"] = spec_map[fp]
                # 精确指纹命中终态条目（resolved/ignored）只计复发不重开
                # （fix-review-writeoff-chain-and-terminal-dedup 2.2）：其余
                # 沿既有「仅刷新展示字段」分支——展示字段刷新保留（措辞
                # 漂移随观测演进），状态不变。open/in_spec 命中不计数
                #（_RECURRENCE_COUNTED_STATUSES 门内只含终态）。
                if rec.get("status") in _RECURRENCE_COUNTED_STATUSES:
                    _bump_recurrence_count(rec)
                # 挂起标记随 severity 刷新维护（evo-add-codefix-severity-
                # batch-gate）：升档清标记晋级当日批、持续低于门限保留首个
                # 锚（同指纹合并沿既有分支，不新增立项路径）
                apply_severity_gate_marker(rec, gate)
                updated += 1
        # upsert 语义即全量重写（无零变更短路）：空 findings 也按现序重排落盘
        return True

    # 读降级拒写（code-review item 9a358bba128c）：台账完整性未知，拒绝本次
    # 全量替换保持台账原样——瞬时读故障窗口内的全量替换会把既有条目整体清掉
    _with_lock(path, lambda: _mutate_items_unlocked(path, _apply, degraded_note="本轮审查发现跳过落账"))
    if skipped_admission:
        # 准入丢弃留痕（narrow-review-fix-loop）：有丢弃才 warn 一条（含
        # run_id、生效档位、条数），零丢弃不留痕——丢弃计数接近 0 才是
        # 正常态，回升即说明审查器上报口径漂移（design D3 漂移信号）。
        _logger.warning(
            "code_review: run %s 台账准入（%s 档）丢弃 %d 条不准入发现"
            "（info/评判类不入账）",
            review_id, admission_policy, skipped_admission,
        )
    result = {"inserted": inserted, "updated": updated}
    result["skipped_admission"] = skipped_admission
    result["merged_similar"] = merged_similar
    result["recurrence_opened"] = recurrence_opened
    if not mutator_ran:
        # 读降级拒写（item d3d0203509b1）：追加显式信号，既有键不变以兼容
        # 现有调用方。
        result["degraded"] = True
    return result


def resolve_snapshot(
    project_root,
    observations,
    now: Optional[str] = None,
    protect_first_seen_after: Optional[str] = None,
) -> dict:
    """全仓快照核销：open 且本轮未再观测到的条目置 resolved（带来源标记）。

    调用方保证仅在 ``review_kind == "manual_full"`` 或全仓收集的 scheduled
    （window_start=None，evo-add-review-night-defer-snapshot-writeoff 3.2
    放宽）收尾时调用（本函数不做 review_kind 判定，核销资格与覆盖完整性
    职责在 run_code_review 收尾分支）。

    入参（evo-code-review-snapshot-writeoff-integrity R2）：``observations``
    为本轮**观测记录集**——每条含 ``file``/``category``/``title``/``fingerprint``
    （本轮新指纹）的 dict（生产侧由 maintenance_runs 收尾按 findings 同口径
    现算传入）；兼容裸指纹字符串形态（无 file/title 的记录不参与对账、仅按
    指纹命中）。

    核销前对账（R1/R5）：指纹构成含易变成分（normalize_title(title) 随审查
    模型每轮措辞重写而漂移），「指纹未命中」≠「缺陷消失」。故置 resolved
    前对未命中的 open 条目做同 file+category 的归一化标题相似度对账：

    - 命中（相似度 ≥ WRITEOFF_TITLE_SIMILARITY_THRESHOLD）：视同本轮已观测
      ——存量条目 fingerprint 迁移为本轮新指纹、保持 open、计 migrated
      （不核销）；下一轮直接命中，漂移闭环收敛；
    - 对账 1:1 领用：一条观测至多对账一条存量条目（相似度最高者优先，并列
      取 last_seen_at 更近者），被领用的观测不得再对账其他条目——防多条
      存量条目迁移到同一新指纹造成指纹碰撞与重复条目；
    - 迁移去重（孪生合并，design 决策 5）：本轮 upsert_findings 先于本函数
      执行，漂移轮次中新指纹已被 upsert 作为新 open 条目插入台账；迁移时
      MUST 合并孪生——保留存量条目（item_id/first_seen_at/龄期稳定）、以
      观测记录刷新其展示字段、删除孪生，维持「同一 fingerprint 至多一条
      台账条目」不变量；孪生已非 open（in_spec/ignored 等，缺陷已由他条
      承载）则放弃迁移，旧条目按未命中语义核销（缺陷不失踪）；
      open 孪生不区分「本轮 upsert 新插入」与「既有条目被本轮观测命中
      刷新」来路、一律并入删除——这是决策 5 的刻意语义而非误删
      （code-review item e59a135e95f2 复核回正，冻结契约
      test_migration_dedup_merges_twin_deletes_twin 锁定）：领用选择已
      刻意裁定存活条目身份（相似度最高优先、平局取更近 last_seen），
      展示字段随观测重并不丢观测信息；
    - 未命中（含放弃迁移）：按现语义置 resolved，且 resolution 写
      ``snapshot_closed``（与合回核销 ``code-fix-auto`` 区分，R4），保留
      resolved_at；``last_seen_at`` 保持最后观测时刻不动（核销时刻由
      resolved_at 承载）。

    MUST NOT 触碰 ``in_spec`` / ``ignored``（全仓快照核销场景）。
    fingerprint 缺失/空/非字符串的 open 条目（手工编辑、外部直写、旧版本
    条目）无法参与「本轮是否再观测」比对，跳过核销并 WARNING 留痕、保持
    open 交人工或后续全仓收集确认（code-review item 05643bc7ce47，对齐
    1e954a7a38ec 的「无法识别台账内容留痕、不无痕消失」取向）。

    链内新入账保护带（fix-review-writeoff-chain-and-terminal-dedup 1.1）：
    ``protect_first_seen_after`` 为可选 ISO 时刻锚——``first_seen_at`` 晚于
    该时刻的 open 条目按**已观测**处理（状态与全部字段不变、不计入
    ``snapshot_closed``、不参与相似对账 1:1 领用竞争），调用方（续审/重派
    run 收尾）传链根 run manifest 的 ``requested_at``，语义即「本链开始之后
    入账的条目不被本链核销」。即使观测集跨链累计因祖先产物缺失而不完整，
    保护带也保证本链自己入账的条目不被关掉（双保险，design D1）。保护带
    MUST NOT 影响 ``in_spec`` / ``ignored`` 条目（本就不在核销面内）与相似
    对账迁移分支（被保护条目不进未命中候选集，迁移无从触达）。锚不可解析
    按无保护带并 warn-once 留痕；条目 ``first_seen_at`` 缺失/不可解析时按
    受保护处理并留痕（宁锁勿白洗，与 fingerprint 缺失跳过核销同取向）。
    普通全仓 run（无 ``redispatch_of``）不传本参数，行为零变化。

    Returns: ``{"snapshot_closed": n, "fixed": 0, "protected": n}``（design
    决策 6：本函数不产生合回核销，fixed 恒 0 占位以对齐两计数口径——合回
    核销计数由 code-fix 链按 mark_resolved 真实命中自行累积；``protected``
    为受保护带保全的条数）。
    """
    now = now or _now_iso()
    path = items_path(project_root)
    # severity 门限生效值（锁外解析，磁盘配置读取不进 flock 临界区，同
    # upsert_findings 口径）：对账迁移刷新 severity 后按门限维护挂起标记
    # ——severity 刷到达门限档位时清挂起标记（apply_severity_gate_marker
    # 成文不变量，与 upsert 落账口径对齐；code-review item c4c15d27e5be）。
    gate = severity_gate_config(project_root)

    # 链内新入账保护带锚解析（锁外，同挂起锚/观测归一的锁外口径）：ISO 时刻
    # 经 _parse_gate_ts 同款解析入口（timelib.parse_ts 唯一入口，naive 串按
    # 本地时区——全仓唯一策略）。锚不可解析按无保护带并 warn-once 留痕：
    # 保护带缺位的最坏结局是核销滞后一夜（由下一次普通全仓 run 兜底），而
    # 抛异常中断核销会让整轮收尾失败——取向与覆盖守卫一致（留痕不阻断）。
    protect_ts: Optional[float] = None
    if protect_first_seen_after is not None:
        protect_ts = _parse_gate_ts(protect_first_seen_after)
        if protect_ts is None and _warn_once(
            ("protect-ts-unparseable", str(protect_first_seen_after))
        ):
            _logger.warning(
                "code_review: 保护带时刻 %r 不可解析，本轮按无保护带核销"
                "（调用方应传链根 manifest 的 requested_at ISO 串）",
                protect_first_seen_after,
            )

    def _protected(rec: dict) -> bool:
        """条目是否落在链内新入账保护带内（按已观测处理，不核销不领用）。

        ``first_seen_at`` 缺失/不可解析按受保护处理并 warn-once 留痕——
        宁锁勿白洗，与 fingerprint 缺失跳过核销同取向（写侧恒产可解析
        ISO，仅手工编辑/外部直写损坏触发）。
        """
        if protect_ts is None:
            return False
        first_ts = _parse_gate_ts(rec.get("first_seen_at"))
        if first_ts is None:
            if _warn_once(("protected-first-seen", str(rec.get("item_id")))):
                _logger.warning(
                    "code_review: 条目 %s first_seen_at 缺失或不可解析，"
                    "按链内新入账保护带受保护处理（不核销，待人工确认）",
                    rec.get("item_id"),
                )
            return True
        return first_ts > protect_ts

    # 观测记录归一（锁外）：dict 记录补算缺失指纹并透传展示字段；裸指纹
    # 字符串包装为无对账字段的记录；同指纹重复观测只留首条（1:1 领用的
    # 观测侧唯一性——同指纹观测在对账语义上等价，重复保留会造成领用竞态）。
    obs_records: List[dict] = []
    seen_obs_fp = set()
    for obs in observations or []:
        if isinstance(obs, str):
            rec = {"fingerprint": obs} if obs else None
        elif isinstance(obs, dict):
            file_ = str(obs.get("file") or "")
            category = str(obs.get("category") or "")
            title = str(obs.get("title") or "")
            fp = obs.get("fingerprint")
            if not isinstance(fp, str) or not fp:
                if not (file_ and title):
                    continue
                fp = fingerprint(file_, category, title)
            rec = {"fingerprint": fp, "file": file_, "category": category, "title": title}
            for key in ("line", "severity", "description", "suggestion", "evidence"):
                if key in obs and obs[key] is not None:
                    rec[key] = obs[key]
            for key in _MIGRATE_REVIEW_FIELDS:
                if key in obs and obs[key] is not None:
                    rec[key] = obs[key]
        else:
            rec = None
        if not rec or not rec.get("fingerprint") or rec["fingerprint"] in seen_obs_fp:
            continue
        seen_obs_fp.add(rec["fingerprint"])
        obs_records.append(rec)

    observed_fingerprints = {r["fingerprint"] for r in obs_records}
    counts = {"snapshot_closed": 0, "fixed": 0, "protected": 0}
    migrated_count = 0

    # 条目 last_seen_at 排序键（并列领用取更近者）：解析失败按最旧处理。
    def _last_seen_epoch(rec: dict) -> float:
        dt = parse_ts(str(rec.get("last_seen_at") or ""))
        try:
            return dt.timestamp() if dt is not None else 0.0
        except (OverflowError, OSError, ValueError):
            return 0.0

    # ── 对账 1:1 领用（纯计算）：候选对按（相似度降序, last_seen_at 更近
    #    优先, item_id 稳定序）贪心领用，被领用观测不复用。两两相似度为
    #    O(候选×同组观测) 的 SequenceMatcher 计算，只依赖条目集快照与本轮
    #    观测，不依赖锁内改写过程 ──
    def _claim_observations(unmatched: List[dict]) -> Dict[str, dict]:
        obs_by_group: Dict[Tuple[str, str], List[int]] = {}
        for idx, obs in enumerate(obs_records):
            if obs.get("file") and obs.get("title"):
                obs_by_group.setdefault(
                    (str(obs["file"]), str(obs["category"])), []).append(idx)
        pairs: List[Tuple[float, float, str, dict, int]] = []
        for rec in unmatched:
            group = (str(rec.get("file") or ""), str(rec.get("category") or ""))
            candidate_idx = obs_by_group.get(group)
            if not candidate_idx:
                continue
            norm_rec_title = normalize_title(str(rec.get("title") or ""))
            if not norm_rec_title:
                continue
            epoch = _last_seen_epoch(rec)
            for idx in candidate_idx:
                sim = difflib.SequenceMatcher(
                    None, norm_rec_title,
                    normalize_title(str(obs_records[idx].get("title") or "")),
                ).ratio()
                if sim >= WRITEOFF_TITLE_SIMILARITY_THRESHOLD:
                    pairs.append((sim, epoch, str(rec.get("item_id") or ""), rec, idx))
        pairs.sort(key=lambda p: (-p[0], -p[1], p[2]))
        claimed: Dict[str, dict] = {}  # item_id → 领用的观测记录
        used_obs: set = set()  # 已被领用的观测下标（1:1，不复用）
        for _sim, _epoch, _iid, rec, idx in pairs:
            iid = rec.get("item_id")
            if idx in used_obs or iid in claimed:
                continue
            used_obs.add(idx)
            claimed[iid] = obs_records[idx]
        return claimed

    # 相似度候选预计算放锁外（同 1197-1206 severity 门限 / 观测归一锁外
    # 口径）：此前整段两两相似度与贪心领用留在 flock 临界区内，大台账场景
    # 拉长锁持有时间、推迟 upsert_findings / set_item_status / mark_resolved
    # 等并发写方落盘（code-review item 12ca1fc54f77）。锁外快照仅用于预
    # 计算，映射按 item_id 键对齐，锁内 _apply 按同一未命中条件复检后消费：
    # 读取与进锁之间台账若被并发写方改动（所有写方均经同一把 flock 串行化，
    # 窗口内 upsert 只会插入本轮已观测指纹的新条目、不进未命中候选集；
    # set_item_status / mark_resolved 可使条目漂出 open 或消失），失配条目
    # 按键自然跳过——该条已不满足未命中 open 前提，核销语义由并发写方或
    # 下一轮承担，不丢核销、不错核销；观测零条时映射恒空，直接置空跳过
    # 快照读取。快照读降级（瞬时 IO 故障）时放弃预计算、交由锁内现算兜底
    #（基线口径）：降级空集上的空映射会让全部未命中条目跳过对账直接核销，
    # 属行为回退。
    claimed_precomputed: Optional[Dict[str, dict]] = None
    if obs_records:
        snapshot_degraded: List[bool] = []
        ledger_snapshot = _read_items_unlocked(path, degraded_out=snapshot_degraded)
        if not snapshot_degraded:
            snapshot_unmatched: List[dict] = []
            for rec in ledger_snapshot.values():
                if rec.get("status") != "open":
                    continue
                fp = rec.get("fingerprint")
                if not isinstance(fp, str) or not fp or fp in observed_fingerprints:
                    continue
                # 链内新入账保护带（锁外预计算同款过滤）：受保护条目按已
                # 观测处理，不进未命中候选集、不参与 1:1 领用竞争
                if _protected(rec):
                    continue
                snapshot_unmatched.append(rec)
            claimed_precomputed = _claim_observations(snapshot_unmatched)

    def _apply(current: Dict[str, dict]) -> bool:
        nonlocal migrated_count
        changed = False
        # 指纹索引（全态，同 upsert 的 by_fp 口径）：迁移去重的孪生定位
        by_fp: Dict[str, dict] = {}
        for rec in current.values():
            fp = rec.get("fingerprint")
            if isinstance(fp, str) and fp:
                by_fp[fp] = rec

        # ── 未命中 open 条目收集（对账候选；fingerprint 缺失跳过留痕）──
        unmatched: List[dict] = []
        for rec in current.values():
            if rec.get("status") != "open":
                continue
            fp = rec.get("fingerprint")
            if not isinstance(fp, str) or not fp:
                _logger.warning(
                    "code_review: 全仓核销跳过条目 %s（fingerprint 缺失或非字符串，"
                    "不参与本轮再观测比对，保持 open 待人工/后续收集确认）",
                    rec.get("item_id"),
                )
                continue
            if fp in observed_fingerprints:
                continue
            # 链内新入账保护带（锁内 _apply 同款复检，与锁外预计算同条件）：
            # first_seen_at 晚于保护时刻的条目按已观测处理——状态与全部字段
            # 不变、不计入 snapshot_closed、不参与领用竞争
            if _protected(rec):
                counts["protected"] += 1
                continue
            unmatched.append(rec)

        # ── 对账 1:1 领用：正常路径消费锁外预计算映射（按 item_id 对齐，
        #    领用判定基于锁外快照的同一未命中条件）；锁外快照读降级时
        #    回退锁内现算（基线口径，相似度计算进临界区）──
        claimed = (
            claimed_precomputed
            if claimed_precomputed is not None
            else _claim_observations(unmatched)
        )

        # ── 迁移 / 放弃迁移 / 核销 ──
        for rec in unmatched:
            iid = rec.get("item_id")
            obs = claimed.get(iid)
            twin = None
            if obs is not None:
                new_fp = obs["fingerprint"]
                twin = by_fp.get(new_fp)
                if twin is not None and twin is not rec and twin.get("status") != "open":
                    # 孪生非 open（in_spec/ignored/resolved，缺陷已由他条
                    # 承载）：放弃迁移，旧条目按未命中语义核销（缺陷不失踪）
                    obs = None
            if obs is not None:
                # 迁移：指纹换新、保持 open、展示字段随观测刷新（line/severity
                # 与 upsert 落账同口径归一——被删孪生是 upsert 归一产物，保留
                # 的存量条目刷新后形态须一致）
                rec["fingerprint"] = obs["fingerprint"]
                for key in _MIGRATE_DISPLAY_FIELDS:
                    if key not in obs:
                        continue
                    if key == "line":
                        rec[key] = _coerce_line(obs[key])
                    elif key == "severity":
                        rec[key] = normalize_severity(obs[key])
                    else:
                        rec[key] = obs[key]
                # 挂起标记随 severity 刷新维护（同 upsert_findings 落账
                # 口径）：迁移把 severity 刷到达门限档位时清挂起标记，防
                # 残留 severity_deferred 使台账展示仍呈「挂起待周批」态
                apply_severity_gate_marker(rec, gate)
                rec["last_seen_at"] = now
                for key in _MIGRATE_REVIEW_FIELDS:
                    if key in obs:
                        rec[key] = obs[key]
                if twin is not None and twin is not rec:
                    # 孪生合并（R1，design 决策 5）：保留存量条目（本 rec，
                    # item_id/first_seen_at 稳定），删除持同指纹的 open 孪生
                    # ——无论孪生是本轮 upsert 新插入还是既有条目被本轮观测
                    # 命中刷新（item e59a135e95f2 复核回正：身份/龄期刻意
                    # 保留在领用存活条目一侧，见函数 docstring 迁移去重段）
                    twin_id = twin.get("item_id")
                    if isinstance(twin_id, str) and twin_id in current:
                        del current[twin_id]
                by_fp[obs["fingerprint"]] = rec
                migrated_count += 1
                changed = True
            else:
                rec["status"] = "resolved"
                rec["resolution"] = SNAPSHOT_CLOSED_RESOLUTION
                rec["resolved_at"] = now
                # 核销即清挂起标记（code-review 934f0dd94524，与 mark_resolved
                # / _mark_in_spec 的「核销即批次完成」口径对齐）：快照核销
                # 产出的 resolved 条目不再残留 severity_deferred 挂起展示
                # 标记（判定侧无影响——severity_deferred_open_ids 池限定
                # open，此处清的是台账展示面口径分叉）。
                rec.pop(SEVERITY_DEFERRED_FIELD, None)
                rec.pop(SEVERITY_DEFERRED_SINCE_FIELD, None)
                counts["snapshot_closed"] += 1
                changed = True
        if migrated_count:
            _logger.info(
                "code_review: 全仓核销对账迁移 %d 条措辞漂移条目"
                "（同文件同类目标题相似度命中，保持 open 不核销）",
                migrated_count,
            )
        return changed

    # 读降级不单独处置（既有口径）：降级读得空集 → 零变更短路天然不落盘
    _with_lock(path, lambda: _mutate_items_unlocked(path, _apply))
    return counts


def set_item_status(project_root, item_id: str, status: str, spec_name: Optional[str] = None) -> dict:
    """人工状态流转（幂等）：``open`` / ``ignored`` 为人工可置状态。

    ``resolved`` 由全仓核销置入，``in_spec`` 由生成链路置入，二者 MUST NOT
    经本函数人工置入（本函数对这些值返回错误）。重开为 ``open`` 且调用方
    未显式指定 ``spec_name`` 时 MUST 同时清空旧归属（覆盖 ``in_spec`` 直转
    与经 ``ignored`` 中转重开）。未知 item_id 返回错误不抛异常。

    Returns: ``{"ok": bool, "item_id": ..., "status": ..., "error": str|null}``
    """
    if status not in ("open", "ignored"):
        return {
            "ok": False,
            "item_id": item_id,
            "status": status,
            "error": f"状态 {status!r} 不可经人工流转置入（仅 open/ignored）",
        }
    path = items_path(project_root)
    result: dict = {}

    def _apply(current: Dict[str, dict]) -> bool:
        rec = current.get(item_id)
        if rec is None:
            result.update({
                "ok": False,
                "item_id": item_id,
                "status": status,
                "error": f"条目不存在: {item_id}",
            })
            return False
        prev = rec.get("status")
        if prev == status:
            # 幂等：重复标记同一状态不报错、无副作用
            result.update({"ok": True, "item_id": item_id, "status": status, "error": None, "idempotent": True})
            return False
        rec["status"] = status
        # 终态/重开即清挂起标记（与 mark_resolved / _mark_in_spec /
        # resolve_snapshot 同口径）：ignored 条目不得残留挂起展示标记，
        # 重开为 open 时也清理历史残留，防台账展示面口径分叉
        rec.pop(SEVERITY_DEFERRED_FIELD, None)
        rec.pop(SEVERITY_DEFERRED_SINCE_FIELD, None)
        if status == "open" and spec_name is None:
            # 清除归属：重开为 open 且调用方未显式指定归属时清空旧
            # spec_name——重开即视为归属失效，不只 in_spec→open 直转，
            # 经 ignored 中转重开（prev 为 ignored）等所有路径同样清理，
            # open 条目不得残留 in_spec 时期的 SPEC 归属
            rec["spec_name"] = None
        if spec_name is not None:
            rec["spec_name"] = spec_name
        result.update({"ok": True, "item_id": item_id, "status": status, "error": None})
        return True

    # 读降级不单独处置（既有口径）：降级读得空集 → 走「条目不存在」错误且不落盘
    _with_lock(path, lambda: _mutate_items_unlocked(path, _apply))
    return result


# ── 周期窗口（与自省同源） ─────────────────────────────────────────


def _read_json_file(path: Path) -> dict:
    """读取 JSON 文件；缺失/损坏返回空 dict。"""
    try:
        # errors="replace"：坏 UTF-8 字节降级为替换符，由后续 json.loads 兜为
        # JSONDecodeError 路径——否则 UnicodeDecodeError 会穿透到进度端点与
        # 周期调度（同 _read_items_unlocked / read_request_result 的容错口径）
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError, RecursionError):
        # RecursionError：超深嵌套 JSON 非 JSONDecodeError 子类（对齐
        # prompt_builder._load_json_lenient 四元组口径，code-review dfd880a5fb27）
        return {}
    return data if isinstance(data, dict) else {}


def _iso_to_aware_dt(iso_str: Optional[str]) -> Optional[datetime]:
    """ISO 时间戳（含 Z 后缀）→ aware datetime；解析失败返回 None。

    SPEC-B 批④：原 ``_iso_to_local_dt``（aware 转本地后剥时区收尾，窗口
    边界为 naive ``datetime.now()``）随裸 ``now()`` 一起退役——窗口边界改
    aware（``compute_window`` 走 ``timelib.now_local()``），全链不再剥时区，
    aware/naive 混比 TypeError 风险随之消除。解析内核 timelib.parse_ts
    单源（consolidation-layer 4.1 收拢不变）。
    """
    return parse_ts(iso_str)


def compute_window(project_root, now: Optional[datetime] = None) -> Tuple[datetime, str]:
    """周期窗口起点：三态水位（add-code-review-run-at 3.2）。

    优先读 ``.fenix/code_review_state.json`` 的 ``last_run_at``（审查车道
    自身水位——触发时点与自省解耦后，窗口必须跟审查自身节奏，否则审查
    时点晚于自省时窗口被当晨自省覆写、两段审查之间的变更滑出所有窗口，
    静默覆盖缺口）；缺失（首跑/存量状态）回退读
    ``.fenix/self_review_state.json`` 的 ``last_run_at``（＝历史行为逐位
    一致）；再缺失回退 ``now - 24h``。

    ``window_kind`` 二值映射不变：读到任一 ``last_run_at``（审查自身或自省
    回退）返回 ``"last_run"``，双缺失回退 24h 返回 ``"fallback"``（消费方
    日志/审计口径不受三态水位影响）。``window_start`` 为 aware（瞬时与原
    naive 本地一致；时区表述随输入——naive 串按本地、aware 串保留原时区）。
    消费侧 ``collect_manifest`` 的 ``git log --since``（ISO 串带偏移，git
    按偏移解读）与 prompt/元数据 ``isoformat()`` 均瞬时等价。
    """
    now = now or now_local()
    cr_state = _read_json_file(_code_review_state_path(project_root))
    last_run_at = _iso_to_aware_dt(cr_state.get("last_run_at"))
    if last_run_at is not None:
        return last_run_at, "last_run"
    state = _read_json_file(Path(project_root) / ".fenix" / "self_review_state.json")
    last_run_at = _iso_to_aware_dt(state.get("last_run_at"))
    if last_run_at is not None:
        return last_run_at, "last_run"
    return now - timedelta(hours=24), "fallback"


# ── manifest 收集 ──────────────────────────────────────────────────


_SOURCE_EXTS = {
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".css",
}
# 排除规则单一来源（code-review item 3bc2bb0880a3 / 8dc7328123b8）：
# 顶层排除目录同时需要「路径前缀」与「任意层目录名」两种判据，此前
# _EXCLUDED_DIRS / _EXCLUDED_PREFIXES 两处各自列举、需人工同步（漏一处即
# 静默失效）。现由 _EXCLUDED_TOP_DIRS 单表派生两套判据，消除漂移面。
_EXCLUDED_TOP_DIRS = (
    "spec",
    "docs",
    "dist",
    ".fenix",
    ".git",
    # 测试代码不作为审查对象（2026-09-19 用户决策）：审查面对准产品代码。
    # 全仓 474 文件里 tests/ 占 251，且过半是断言细节而非产品逻辑——
    # 逐文件 LLM 审查既稀释了产品代码的注意力预算，也让 manifest 规模失去意义。
    # 测试自身的质量由测试套件自身把关。
    "tests",
    # vendored 第三方目录不作为审查对象（evo-code-review-vendored-scope）：
    # vendored 文件由上游同步流程承接（文件内自带上游同步注释与 fenix-ignore
    # 标注），入审查面只会逐轮全价重审——potplayer-base 的 whirehair.py
    # （thirdparty 下唯一 .py）5 轮被出题 17 item、两轮 fix batch 实测
    # $2.38/$2.03。目录段精确匹配；external 歧义大（仓内自有代码也可能叫
    # external）不收。vendored 内确需审查的文件走上游同步窗口人工触发专项评审。
    "thirdparty",
    "third_party",
    "vendor",
)
# 任意层级的排除目录名（不限于顶层）：顶层表 ∪ 依赖/缓存/归档目录。
# 注：多段路径（如 'static/dist'）不能放入此集合——判定按 ``p.split("/")``
# 的**单段**目录名比较，多段字符串永不相等（旧值的静默失效项，已移除；
# 构建产物由 _EXCLUDED_PREFIXES 的 core/dashboard/static/dist/ 覆盖）。
_EXCLUDED_DIRS = set(_EXCLUDED_TOP_DIRS) | {
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    "archive",
}
_EXCLUDED_PREFIXES = tuple(f"{d}/" for d in _EXCLUDED_TOP_DIRS) + (
    "core/dashboard/static/dist/",
)
# 生成物文件名判据（无法靠目录排除的）：``*.gen.css`` 等由构建命令产出
# （如 tailwind.gen.css 由 package.json 的 prebuild 生成），审查它们是
# 对压缩产物做 LLM 审查，无意义且极烧 token（单文件逾 1 万字符）。
_GENERATED_NAME_MARKERS = (".gen.", ".min.")
_GENERATED_SUFFIXES = (".d.ts",)


def _is_source_file(path_str: str) -> bool:
    """判定是否为受控产品源码文件（排除测试/文档/生成物/运行时产物）。

    排除维度：目录前缀（spec/docs/dist/.fenix/tests 与 vendored 第三方目录
    thirdparty/third_party/vendor）、路径中出现的排除目录名、
    扩展名白名单、以及生成物文件名判据（``.gen.`` / ``.min.`` / ``.d.ts``）。
    """
    p = path_str.replace("\\", "/")
    for prefix in _EXCLUDED_PREFIXES:
        if p.startswith(prefix):
            return False
    parts = p.split("/")
    for part in parts:
        if part in _EXCLUDED_DIRS:
            return False
    name = parts[-1].lower() if parts else ""
    for marker in _GENERATED_NAME_MARKERS:
        if marker in name:
            return False
    for suffix in _GENERATED_SUFFIXES:
        if name.endswith(suffix):
            return False
    ext = Path(p).suffix.lower()
    return ext in _SOURCE_EXTS


def _git(project_root, args: List[str]) -> str:
    """执行 git 命令（cwd=project_root），返回 stdout；失败返回空串。"""
    try:
        proc = subprocess.run(
            ["git", "-C", str(project_root)] + args,
            capture_output=True,
            text=True,
            # 固化解码（对齐 worktree_manager/repair_site.py 惯例）：默认走
            # locale 首选编码 + 严格模式，非 locale 可解码字节的路径/stderr
            # 会抛 UnicodeDecodeError；errors="replace" 保证解码不炸。
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired, ValueError) as e:
        # ValueError 兜 UnicodeDecodeError（对齐 git_base_branch._git_output），
        # 保证「失败返回空串」降级契约在解码故障下同样闭合，不沿
        # collect_manifest 冒泡中断周期审查的清单收集。
        # code-review item d8eec4681080。
        _logger.warning("code_review: git %s 执行失败: %s", args[0], e)
        return ""
    if proc.returncode != 0:
        # 非零退出码也留痕：git 层故障（非 git 仓库/索引锁/坏对象）表现为
        # 空 manifest，与「窗口内确实没有变更」不可区分，stderr 是唯一线索
        _logger.warning(
            "code_review: git %s 执行失败（退出码 %s）: %s",
            args[0],
            proc.returncode,
            (proc.stderr or "").strip()[:200],
        )
        return ""
    return proc.stdout


def collect_manifest(project_root, scope: str, window_start: Optional[datetime] = None) -> List[str]:
    """收集待审文件清单（manifest）。

    scope="window"：收集 ``window_start`` 之后合并/产出到主树的 SPEC 所
        变更文件（``git log --since`` + ``--name-only`` 推导）。
    scope="full"：收集全仓受控源码文件（``git ls-files``，排除
        spec/ docs/ dist/ .fenix/ 等非代码路径）。

    manifest 为空时 MUST NOT 返回「全绿」语义——返回空列表，由调用方
    明确置 ``no_files``（design Risk「空场景/空 manifest 白洗」）。
    """
    if scope == "full":
        # -z：以 NUL 分隔原样输出路径，不做 core.quotePath 引号转义（默认
        # true 时非 ASCII 文件名以带引号的八进制转义形式输出，与真实文件
        # 系统路径失配被 is_file 剔除，文件被静默排除出全仓清单；含引号或
        # 换行符的文件名同样错位）。code-review item 42577801cdb3。
        raw = _git(project_root, ["ls-files", "-z"])
        # ls-files 列举的是索引条目：工作树中已删除但未 stage 删除的路径
        # 仍会进入全仓清单，按工作树存在性剔除，兑现与下方 window scope
        # 同款「不让审查对已删除文件空转」的排除语义。
        # code-review item 3b306434100d。
        # 「确认缺失 vs 访问失败」分口（对齐 shard_paths，item
        # f3c3699dd0ac）：is_file() 对 stat 层异常（权限漂移、NFS 句柄失效）
        # 同样回 False，瞬时访问失败不得与真删除混同静默剔除出审查清单
        # ——OSError 记 WARNING（warn-once 节流）留痕后按缺失剔除；仅
        # FileNotFoundError 确认缺失维持静默。stat 成功后的 is_file() 兜底
        # 保留（非普通文件仍按缺失剔除）。
        files = []
        for line in raw.split("\0"):
            # -z 段两侧本无空白冗余，不得 strip：git 允许跟踪首尾带空白的
            # 文件名，strip 会与真实路径失配被 stat 静默剔除，违背上方
            # 「不静默漏读」纪律。code-review item e61a7724c6bf。
            if not line:
                continue
            p = Path(project_root) / line
            # 样板收敛至 _stat_present_or_warn（code-review 59499d08cc03）；
            # 键含文件路径：同项目多文件访问失败逐个点名留痕（对齐
            # shard-stat/out-stat 的文件级键粒度），不让留痕面塌缩为一条。
            if _stat_present_or_warn(
                p,
                ("manifest-stat", str(project_root), line),
                lambda e, p=p: (
                    f"code_review: 访问文件 {p} 失败（收集全仓清单时），"
                    f"按缺失剔除出审查清单: {e}"
                ),
            ) != _STAT_PRESENT:
                continue
            files.append(line)
    else:
        # 窗口：window_start 之后变更的文件（--since 走本地时间）。
        # 加 --diff-filter=ACMR：排除 D（删除）与其它无内容形态——已删除文件
        # 列入 manifest 会让审查对该文件空转（读不到内容，白烧一轮 token）。
        # code-review item f27271f33580。
        since = window_start.isoformat() if window_start is not None else None
        if since is None:
            return []
        raw = _git(
            project_root,
            [
                "log",
                "--since",
                since,
                "--diff-filter=ACMR",
                "--name-only",
                "--pretty=format:",
                # -z：文件名以 NUL 结尾且原样输出，不做 core.quotePath 引号
                # 转义（默认 true 时非 ASCII 文件名以带引号的八进制转义形式
                # 输出，与真实文件系统路径失配被下方 is_file 二次剔除，文件
                # 被静默排除出窗口清单）。与上方 full scope 同款修复，
                # code-review item 36685afefe53。
                "-z",
            ],
        )
        # -z 下多 commit 边界（--pretty=format: 空输出 + 分隔 NUL）会留出
        # 空段，文件路径不可能为空串，过滤空段即可还原逐文件序列。
        files = [line for line in raw.split("\0") if line]
        # --diff-filter=ACMR 按单次提交的变更类型过滤，挡不住窗口内先增/改、
        # 随后又删除的路径（A/M 事件仍会把已消失的文件列入清单）。按工作树
        # 存在性二次剔除，兑现上方「不让审查对已删除文件空转」的排除语义；
        # 「确认缺失 vs 访问失败」分口同上方 full scope（item f3c3699dd0ac）。
        present: List[str] = []
        for f in files:
            # 同上方 full scope：-z 段两侧无空白冗余，strip 会破坏带首尾
            # 空白的合法文件名（item e61a7724c6bf）。样板收敛至
            # _stat_present_or_warn（code-review 59499d08cc03）；键含文件
            # 路径：同上方 full scope 的文件级键粒度（多文件失败逐个点名）。
            p = Path(project_root) / f
            if _stat_present_or_warn(
                p,
                ("manifest-stat", str(project_root), f),
                lambda e, p=p: (
                    f"code_review: 访问文件 {p} 失败（收集窗口清单时），"
                    f"按缺失剔除出审查清单: {e}"
                ),
            ) != _STAT_PRESENT:
                continue
            present.append(f)
        files = present
    seen: set = set()
    out: List[str] = []
    for f in files:
        # 上游 -z 段已不做 strip（item e61a7724c6bf）：strip 会破坏带首尾
        # 空白的合法文件名，此处同样按原串去重与过滤。
        if not f or f in seen:
            continue
        seen.add(f)
        if _is_source_file(f):
            out.append(f)
    return out


# ── 手动触发判定结果回链（add-code-review-trigger-ack 1.1） ──────────

# daemon 消费端写回的判定结果文件，与 code_review_request.json 同族：
# dashboard 原子写信号 → daemon 主循环消费 → 判定结果原子写回，
# GET /api/code-review/run-result 只读透传（对齐 code-fix 结果回链先例）。
CODE_REVIEW_REQUEST_RESULT = ".fenix/code_review_request_result.json"

# 缺省态（文件缺失/损坏/非 dict）：全键在场且值为 null——读侧 MUST NOT 抛
# 异常，前端以 requested_at 真值判定「是否已有结果」。
_REQUEST_RESULT_DEFAULT = {
    "requested_at": None,
    "status": None,
    "reason": None,
    "message": None,
    "finished_at": None,
}


def write_request_result(project_root, requested_at, status, reason=None,
                         message=None, logger=None) -> bool:
    """原子写回手动触发判定结果（同目录 tmp + ``os.replace``，design D1）。

    单文件覆盖写、不清理——消费端每消费一条新信号即覆盖旧结果，``requested_at``
    回链保证前端只认本次触发。``finished_at`` 统一为「本条结果写入时刻」（对
    started 即受理时刻；daemon 不在 run 结束时回写，run 终态由 run 文件承载）。

    写失败（OSError，含 payload 序列化抛出的 TypeError/ValueError）仅经
    logger 记日志并返回 False——结果文件写不进属基础设施异常，无更好的
    用户反馈通道，MUST NOT 让调用方控制流因此中断。
    """
    payload = {
        "requested_at": requested_at,
        "status": status,
        "reason": reason,
        "message": message,
        "finished_at": datetime.now(timezone.utc).isoformat(),
    }
    result_path = Path(project_root) / CODE_REVIEW_REQUEST_RESULT
    try:
        # _atomic_write：mkstemp 唯一临时名 + fsync + os.replace，并发写方
        # 不共享固定名 .tmp，杜绝交错覆写（对齐本模块既有原子写模式，
        # 目录创建与残留 tmp 清理由其内部兜底）。code-review item 629d47de2b54。
        _atomic_write(result_path, json.dumps(payload, ensure_ascii=False, indent=2))
        return True
    except (OSError, TypeError, ValueError) as e:
        if logger is not None:
            logger.error("code_review", f"code_review 手动触发结果写入失败: {e}")
        return False


def read_request_result(project_root) -> dict:
    """读手动触发判定结果（缺省态兜底，MUST NOT 抛异常）。

    文件缺失 / JSON 损坏 / 顶层非 dict → 返回缺省态（全 null 形态）；
    合法 dict 原样返回（消费端写什么读什么，不做白名单裁剪——与
    ``core/dashboard/data`` 的 code-fix 结果读封装同口径：缺省态同为
    全 null 键形态，code-review item 351a32cc7049）。
    """
    path = Path(project_root) / CODE_REVIEW_REQUEST_RESULT
    try:
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError, UnicodeDecodeError, RecursionError):
        # RecursionError：超深嵌套 JSON 非 JSONDecodeError 子类（对齐
        # prompt_builder._load_json_lenient 四元组口径，code-review dfd880a5fb27）
        return dict(_REQUEST_RESULT_DEFAULT)
    return data if isinstance(data, dict) else dict(_REQUEST_RESULT_DEFAULT)


# ── 进度读取（真实进度，D4） ───────────────────────────────────────


def _latest_review_run(project_root) -> Optional[str]:
    """最新一次 review run 的 run_id（按内嵌 epoch 排序），无则 None。

    run_id 形如 ``code-review-<epoch>``，撞名退避时追加 ``-<n>``
    （maintenance_runs._unique_code_review_run_id，如 ``code-review-<epoch>-2``）。
    旧正则要求名字**以** 9~10 位数字结尾，这类带退避后缀的 run 会被跳过，
    使 read_progress 取到更旧的一次 run（total/done 全错、running 恒 false，
    并让 409 重复触发守卫失效）。故匹配「epoch 后可跟多个 -<n> 段」的形态，
    取首个 epoch 段排序（code-review item ab5d3b4c3fa9）。同秒撞名退避
    （手动+同秒周期双触发）会产出 ``code-review-<epoch>`` 与
    ``code-review-<epoch>-<n>`` 两份真实 run 并存，epoch 平局时以 epoch
    之后的退避后缀段**数值序列**为确定性次键取更大者——退避 run 由
    _unique_code_review_run_id 在基础候选被申领后才生成（创建序更晚），
    数值序更大即更新；纯名字字典序在退避序进位到两位数后会反序
   （``"-10" < "-2"``）误选更旧 run（code-review item 2317ab2b9af7），
    消除对 glob 目录序的依赖（code-review item f7b084c51199）。
    """
    d = code_review_dir(project_root)
    if not d.is_dir():
        return None
    latest: Optional[str] = None
    latest_key: Optional[tuple] = None
    try:
        for p in d.glob("manifest-*.json"):
            name = p.name[len("manifest-") : -len(".json")]
            m = re.search(r"(\d{9,10})(?:-\d+)*$", name)
            if not m:
                continue
            ts = int(m.group(1))
            # epoch 平局次键：退避后缀段取数值序列而非名字字典序——字典序
            # 在退避序进位到两位数后反序（"-10" < "-2"），会误选更旧 run
            #（code-review item 2317ab2b9af7）。无退避段为空元组，天然
            # 小于任何退避 run（创建序更晚）。
            try:
                backoff = tuple(
                    int(x) for x in re.findall(r"-(\d+)", name[m.end(1):])
                )
            except ValueError:
                # 退避段为任意长度数字串（正则未限位数），超 CPython int 串
                # 转换上限（4300 位，CVE-2020-10735 回迁）时抛 ValueError——
                # 外部直写/异常产物的超长退避段 manifest 与无匹配名同属
                # 不可解析，跳过该名继续扫描（不让外层仅捕 OSError 的
                # except 中断整轮 glob，read_progress 不因脏文件名失败）。
                continue
            key = (ts, backoff)
            if latest_key is None or key > latest_key:
                latest_key = key
                latest = name
    except OSError:
        pass
    return latest


def read_progress(project_root) -> dict:
    """读取当前 code-review 运行进度。

    Returns: ``{running, review_id, review_kind, total, done, current}``
    - ``done`` = 主产物 + 全部分片（out-<run_id>-b<N>.jsonl）按 ``file`` 去重
      后与 manifest 清单求交的有效行数（add-code-review-sharded-out：分片
      直写模式下进度聚合；空/不可解析行不计，同 file 多行只计一次；清单外
      路径（agent 幻觉产物）不计入，``done <= total`` 恒成立）；
    - ``total`` = 派发时落盘的 manifest-<review_id>.json 长度；
    - ``current`` = 最后落盘来源（mtime 最晚者，主产物或分片）末行的
      ``file``（被审文件路径，非分片文件名）；
    - ``ingest_stats`` = 最近一轮审查落账统计（narrow-review-fix-loop，
      ``read_ingest_stats`` 原样透出；文件缺失/损坏为 ``None``，不抛）；
    - ``running`` 判定：取最新一个 run（按 review_id 内嵌 epoch 排序），
      仅当该 run 的 ``.fenix/runs/<review_id>.jsonl`` 末行非终态（无
      result/error/interrupted/cancelled 终态行）且产物 mtime 未超既有
      stale 阈值时 ``running=true``；已有终态行或超时即 ``running=false``
      （对齐 core/dashboard/data/runs.py 的 _classify_run/_RUN_STALE_SECONDS
      同款口径）。终态集合取 _RUN_TERMINAL_STATUS_MAP 全量（result/error/
      interrupted/cancelled/frozen-terminated/superseded/gate-blocked）。
    """
    return _read_progress_with_manifest(project_root)[0]


def _read_progress_with_manifest(project_root) -> tuple:
    """read_progress 的共享内核：单次读盘同时产出进度 dict 与 manifest 数据。

    code-review 754390de7ac2：check_progress_stall 只需进度判定 + manifest
    ``requested_at``，原先独立调 read_progress 后再自行 _read_json_file 把
    manifest-<run_id>.json 在同一次调用链里读两遍（admin_monitor 周期节拍
    热路径的冗余 IO）——内核一次读取两处复用。返回 ``(progress, mdata)``：
    ``mdata`` 为 manifest 原始 dict（缺失/损坏回 {}，同 _read_json_file 容错
    口径）；``progress`` 结构与 read_progress 契约完全一致，manifest 数据
    不进返回 dict（响应字段形状守卫不受影响）。
    """
    base = {"running": False, "review_id": None, "review_kind": None,
            "total": 0, "done": 0, "current": None,
            # 入账统计透出（narrow-review-fix-loop）：文件缺失/损坏为 None，
            # 不抛（与其余进度字段容错口径一致）。
            "ingest_stats": read_ingest_stats(project_root)}
    run_id = _latest_review_run(project_root)
    if run_id is None:
        return base, {}
    # 读 manifest（total 权威来源；_read_json_file 自身已容错，缺失/损坏回空 dict）
    mpath = manifest_path(project_root, run_id)
    mdata = _read_json_file(mpath)
    files = mdata.get("files") if isinstance(mdata.get("files"), list) else []
    # 归一为纯字符串列表再求交（对齐 read_manifest_files 的归一口径）：
    # set.intersection 逐元素哈希，手工编辑/外部直写的畸形清单混入数组/
    # 对象等 unhashable 元素会抛 TypeError，穿透本函数「清单缺失/损坏按
    # 0 兜底」的容错契约（前端进度轮询与 admin_monitor 巡检热路径）
    files = [f for f in files if isinstance(f, str)]
    total = len(files)
    review_kind = mdata.get("review_kind")
    # 读产物（done/current：聚合分片 + 主产物；主产物缺失时进度不归零——
    # 只要有分片行，done 即分片去重行数）
    # [fenix-ignore:56eabf5a8dbe] 已知取舍非缺陷：done 语义需全量覆盖集，进程内 TTL 缓存属行为面新增（失效窗口/并发语义），不值得为此冒语义风险
    covered = {str(r.get("file") or "") for r in read_review_out_rows(project_root, run_id)}
    covered.discard("")
    # done 与 manifest 清单求交：agent 幻觉写出的清单外路径不计入进度，
    # done <= total 恒成立（清单缺失/损坏 → total=0 → done=0）
    done = len(covered.intersection(files))
    current = None
    sources = []
    for p in [*shard_paths(project_root, run_id), out_path(project_root, run_id)]:
        # 「确认缺失 vs 访问失败」分口（对齐 shard_paths / read_review_out_rows
        # 同款纪律；样板收敛至 _stat_present_or_warn，code-review
        # 59499d08cc03）：is_file() 对 stat 层异常（权限漂移、NFS 句柄失效等）
        # 同样回 False，瞬时访问失败经 warn-once 留痕后仍按缺失跳过——此处
        # 仅影响 current 展示字段（外观级退化），不致漏读；FileNotFoundError
        # 确认缺失维持静默。stat 成功后的 is_file() 兜底保留（非普通文件跳过）。
        if _stat_present_or_warn(
            p,
            ("current-stat", run_id, p.name),
            lambda e, p=p, run_id=run_id: (
                f"code_review: 访问产物 {p} 失败（run {run_id}），按缺失跳过，"
                f"current 可能退化: {e}"
            ),
        ) != _STAT_PRESENT:
            continue
        sources.append(p)
    if sources:
        try:
            # mtime 最晚者；平局（文件系统粒度粗）取规范序后者——
            # （mtime, index）元组比较，index 大者（主产物）胜出
            latest = max(
                enumerate(sources),
                # [fenix-ignore:90542a07fcf4] stat 已处于外层 try/except OSError 覆盖内，并发清理竞态的 FileNotFoundError 被兜底为 current=None，不会沿 read_progress 冒泡致端点 500
                key=lambda t: (t[1].stat().st_mtime, t[0]),
            )[1]
            # 末行只取 current 一项：复用 runs.py 公开 read_run_lines 的 64KB
            # 尾窗 seek（_read_run_tail，fix-dashboard-read-path-performance
            # D3 同款），不再对 latest 整读第二遍——本函数被前端进度轮询与
            # admin_monitor 巡检反复调用，上面 read_review_out_rows 已把分片+
            # 主产物全量读了一遍，mtime 最晚者（往往恰是最大的分片）再逐字
            # 整读第二遍是 O(文件大小) 的热路径读放大（code-review item
            # c5aa4e019015，对齐 529bc6a8edf2 对 runs/<run_id>.jsonl 的同型
            # 收敛）。解析容错口径不变：末行解析失败（JSON 损坏/非 dict，含
            # 尾窗降级包装的无 file 字段 stderr 伪事件）→ current=None。
            tail = _read_run_tail(latest, max_lines=1)
            last = tail[-1] if tail else None
            if isinstance(last, dict):
                # 缺 file（坏行/解析失败行）时置 None，不回退 title——current
                # 语义是被审文件路径（对齐 docstring），title 回退会让前端
                # 把问题标题当文件路径展示（15818a18ec23）
                current = last.get("file") or None
        except OSError:
            current = None
    # running 判定（终态 + stale 阈值，对齐 runs.py 口径）。末行读取复用
    # runs.py 的 64KB 尾窗 seek（_read_run_lines，fix-dashboard-read-path-
    # performance D3 同款）：审查 run 存续期产物含全部编排事件与超长 result
    # 行，可达数十 MB，而本函数被前端进度轮询与 admin_monitor 巡检反复调用，
    # 整读流是 O(文件大小) 的热路径放大（code-review 529bc6a8edf2）。
    running = False
    run_file = Path(project_root) / ".fenix" / "runs" / f"{run_id}.jsonl"
    if run_file.is_file():
        # _read_run_lines 全程容错不抛错（OSError/空文件 → []，损坏行降级
        # stderr 条目），「末行解析失败/空文件 → last_ev=None」容错口径不变
        # max_lines=3（与 runs.py classify 消费方 _run_meta_cached/run_activity
        # 同口径）：只取末 1 行时，被 64KB 尾窗截断的超长 result 终态行恰产出
        # 1 条伪 stderr 事件即满足 _read_run_lines「窗口内完整行数 >= max_lines」
        # 而返回，全量逐行读回退永不触发——已完成 run 被误判为 running（runs.py
        # _read_run_lines docstring 记载的事故形态），直到 stale 阈值才自愈，
        # 期间叠加 check_progress_stall 的零进度误告警
        tail = _read_run_tail(run_file, max_lines=3)
        last_ev = tail[-1] if tail else None
        terminal = _terminal_status_map()
        # c3bef177adc7 同款守卫（对齐 runs.py classify_run）：type 值为不可
        # 哈希类型（合法 JSON 但数组/对象，手工编辑/半损坏 run 文件）时 dict
        # 成员判定抛 TypeError——非 str 按非终态降级，走下方 mtime stale 判定
        ev_type = last_ev.get("type") if isinstance(last_ev, dict) else None
        if isinstance(ev_type, str) and ev_type in terminal:
            running = False
        else:
            # 末行非终态 → 看 mtime 是否超 stale 阈值（SPEC-B 批④：
            # now_local().timestamp() 与原 naive now().timestamp() 同一瞬时）
            try:
                age = now_local().timestamp() - run_file.stat().st_mtime
            except OSError:
                age = 10**9
            running = age <= _run_stale_seconds()
    else:
        # run 文件未创建（manifest 已落盘、agent run 未起跑——派发与首行之间
        # 的窗口，或 spawn 失败后永不创建）：上方 running 判定罩不住该形态，
        # 零进度停滞检测被 running 短路，run 以 running=false、done=0 静默
        # 滞留（code-review bd6ab58e5fe0）。按 requested_at 起算补窄口径
        # pending 判定：manifest 写入后 stale 阈值内仍视为 running（已派发
        # 未产出），check_progress_stall 的既有 requested_at 超时判定接手，
        # spawn 失败的 run 同样进入停滞告警面。
        started = _iso_to_aware_dt(mdata.get("requested_at"))
        if started is not None:
            age = now_local().timestamp() - started.timestamp()
            running = age <= _run_stale_seconds()
    progress = {
        "running": running,
        "review_id": run_id,
        "review_kind": review_kind,
        "total": total,
        "done": done,
        "current": current,
        # 入账统计透出（narrow-review-fix-loop）：文件缺失/损坏为 None。
        "ingest_stats": read_ingest_stats(project_root),
    }
    return progress, mdata


def _stall_alert_minutes(project_root) -> int:
    """停滞告警阈值（分钟）：``admin.code_review.stall_alert_minutes``，缺省 15。

    经 ``ConfigLoader.get_code_review_config`` 归一（与 enabled/max_files/scope
    同一单源）；配置缺失/解析失败/值非法（非正整数，含 bool）回退 15——
    巡检路径 MUST NOT 因配置脏值中断（add-code-review-sharded-out 1.3）。
    """
    default = 15
    try:
        from core.config import ConfigLoader

        cfg = ConfigLoader.resolve_config(project_root)
        value = ConfigLoader.get_code_review_config(cfg).get(
            "stall_alert_minutes", default
        )
    except Exception:  # noqa: BLE001 — 配置层任何异常回退缺省，不中断巡检
        return default
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        return default
    return value


def check_progress_stall(project_root, now: Optional[datetime] = None) -> Optional[dict]:
    """事中零进度停滞检测（add-code-review-sharded-out 1.3/D4）。

    最新 run 聚合口径 ``running=true`` 且 ``done==0`` 且运行时长（自 manifest
    ``requested_at`` 起算）超过 ``_stall_alert_minutes`` 阈值时返回
    ``{"run_id", "minutes"}``，否则 None。由 admin_monitor 周期节拍调用并
    负责落告警（本函数只判不写）；run 终态（``running=false``）短路不再触发。

    ``now`` 参数供测试注入时钟（naive/aware 皆可，按瞬时差计算）；生产路径
    缺省取 ``timelib.now_local()``（aware 本地，SPEC-B 批③收拢）。
    """
    # 共享内核一次读盘（code-review 754390de7ac2）：progress 与 manifest
    # mdata 同源于单次 manifest-<run_id>.json 读取，不再在 read_progress
    # 之后自行 _read_json_file 把同一文件重读一遍（巡检热路径冗余 IO）。
    progress, mdata = _read_progress_with_manifest(project_root)
    if not progress.get("running"):
        return None
    if progress.get("done") != 0:
        return None
    run_id = progress.get("review_id")
    if not run_id:
        return None
    started = _iso_to_aware_dt(mdata.get("requested_at"))
    if started is None:
        return None
    # SPEC-B 批③④：缺省钟与 started 均 aware；时长按 .timestamp() 瞬时差
    # 计算（naive 注入替身按本地解读 .timestamp()，aware 注入直取——皆与
    # 迁移前 naive-naive 减法同一瞬时）。
    now_dt = now if now is not None else now_local()
    minutes = int((now_dt.timestamp() - started.timestamp()) // 60)
    if minutes < _stall_alert_minutes(project_root):
        return None
    return {"run_id": str(run_id), "minutes": minutes}


def _read_run_tail(run_file, max_lines: int = 1) -> list:
    """run/产物文件末行事件（复用 runs.py 公开 read_run_lines 的 64KB 尾窗读取）。

    延迟导入避免 core.dashboard 导入链（与 _terminal_status_map 同款）；
    只需末行时 max_lines=1 把尾窗解析成本压到最低。两个消费方：running
    判定取 ``runs/<run_id>.jsonl`` 末行（传 max_lines=3，与 runs.py classify
    消费方同口径——只取末 1 行时被尾窗截断的超长终态行产出唯一伪事件即
    返回，会绕过全量逐行读回退，详见调用点注释）；read_progress 的 current
    取 mtime 最晚产物（分片/主产物）末行（max_lines=1）——后者同款收敛对
    最新产物文件的二次整读（code-review item c5aa4e019015）。
    """
    from core.dashboard.data.runs import read_run_lines

    return read_run_lines(run_file, max_lines=max_lines)


def _terminal_status_map() -> dict:
    """run 终态事件类型集合（RUN_TERMINAL_STATUS_MAP 全量）。

    读 runs.py 公开常量 RUN_TERMINAL_STATUS_MAP（延迟解析避免 core.dashboard
    导入链）；终态全集以 core/dashboard/data/runs.py 的映射为单源，此处不
    手抄枚举（含 frozen-terminated/gate-blocked 在内的全集见该映射，与
    read_progress docstring 同口径，避免两处清单各自漂移）。
    """
    from core.dashboard.data.runs import RUN_TERMINAL_STATUS_MAP

    return dict(RUN_TERMINAL_STATUS_MAP)


def _run_stale_seconds() -> float:
    """run 产物 stale 阈值（读 runs.py 公开常量 RUN_STALE_SECONDS）。"""
    from core.dashboard.data.runs import RUN_STALE_SECONDS

    return float(RUN_STALE_SECONDS)


def local_today_str() -> str:
    """本地自然日字符串 YYYY-MM-DD（状态文件同日防重复基准，与自省同源）。"""
    return now_local().date().isoformat()  # SPEC-B 批④收拢


def _code_review_state_path(project_root) -> Path:
    return Path(project_root) / ".fenix" / "code_review_state.json"


def read_code_review_state(project_root) -> dict:
    """读取 ``.fenix/code_review_state.json``（同日防重状态）。"""
    return _read_json_file(_code_review_state_path(project_root))


def save_code_review_state(project_root, date_str: Optional[str],
                           last_full_at: Optional[str] = None) -> None:
    """写入 ``.fenix/code_review_state.json``（同日防重 + 窗口水位）。

    与自省状态文件解耦（MUST NOT 复用 self_review_state.json 的
    last_run_date——会被同轮自省检查点写为今天导致本车道永不派发）。

    add-code-review-run-at 3.1：新增 ``last_run_at``（本轮审查调度收尾时刻，
    aware ISO8601 本地时区表述，与 ``self_review_state.last_run_at`` 一致，
    读侧 ``_iso_to_aware_dt`` 直读）——审查窗口水位归审查车道自身，
    ``compute_window`` 优先读它（解耦触发时点后防「自省先跑覆写窗口」的
    覆盖缺口）；兼容保留 ``last_run_date`` 自然日防重字段。

    add-review-full-cadence 1.2：可选参 ``last_full_at``（ISO 串）写入
    ``last_full_run_at`` 全仓兜底水位——只在全仓档 run 覆盖完整收尾时由
    run_code_review 收尾段传入。写法改 read-modify-write 合并：本次未提供
    的水位键保留既有值不复位（防重写入 MUST NOT 抹掉全仓兜底水位、写水位
    MUST NOT 复位既有 last_run_date/last_run_at，spec 同文件同原子写口径）。
    ``date_str`` 与 ``last_full_at`` 至少传其一；两者均 None 时无事可写
    直接返回（防御分支）。
    """
    if date_str is None and last_full_at is None:
        return
    path = _code_review_state_path(project_root)
    now = now_local()
    # 合并写：既有水位保留（缺失/损坏按空 dict 起底，_read_json_file 容错）
    merged = dict(read_code_review_state(project_root))
    if date_str is not None:
        merged["last_run_date"] = date_str
        merged["last_run_at"] = now.isoformat()  # add-code-review-run-at 3.1 水位
    if last_full_at is not None:
        merged["last_full_run_at"] = last_full_at  # add-review-full-cadence 1.2 水位
    merged["updated_at"] = now.isoformat()  # SPEC-B 批④收拢
    try:
        _atomic_write(
            path,
            json.dumps(
                merged,
                ensure_ascii=False,
                indent=2,
            ),
        )
    except OSError as e:
        _logger.warning("code_review: code_review_state.json 写入失败: %s", e)


def full_cadence_due(state: dict, every_days: int,
                     now: Optional[datetime] = None) -> "Tuple[bool, Optional[int]]":
    """全仓兜底周期到期判定纯函数（add-review-full-cadence 1.2）。

    按「本地日历日差而非 168 小时」口径（design D3：run_at=00:00 时「7 天后」
    落在同一时点，避免小时级漂移让周期在 6/7 天之间抖动）判 ``last_full_
    run_at`` 水位是否到期。

    返回 ``(due, days_since_full)``：
    - ``every_days <= 0``：0 = 关闭兜底，恒不到期 ``(False, None)``；
    - 水位缺失/为空/解析失败：视为到期（design D4 首夜一次性全仓），返回
      ``(True, None)``——days 无法给出，消费侧日志记 ``days_since_full=none``；
    - 其余：``days = now.date() − last_full_run_at.date()``（两侧统一转本地
      时区取日历日；``now`` 缺省 ``now_local()``，aware/naive 均容——naive
      按本地时区解读）。``days >= every_days`` 为到期；时钟回拨类负差值
      如实返回负数并判不到期。

    ``state`` 为 ``read_code_review_state`` 结果（dict，缺失键即缺失水位）。
    """
    if every_days is None or every_days <= 0:
        return (False, None)
    raw = state.get("last_full_run_at")
    last = _iso_to_aware_dt(raw) if isinstance(raw, str) and raw.strip() else None
    if last is None:
        return (True, None)
    if now is None:
        now = now_local()
    days = (now.astimezone().date() - last.astimezone().date()).days
    if days >= every_days:
        return (True, days)
    return (False, days)


# ── pending-writeoff 锚（evo-add-review-night-defer-snapshot-writeoff 3.1）──


def pending_writeoff_path(project_root) -> Path:
    """pending-writeoff 锚文件（error 收场抢救落账后、全仓核销解锁前的待办标记）。"""
    return code_review_dir(project_root) / "writeoff-pending.json"


def ingest_stats_path(project_root) -> Path:
    """入账统计文件（narrow-review-fix-loop：每轮审查落账后的覆盖写快照）。"""
    return code_review_dir(project_root) / "ingest-stats.json"


def write_ingest_stats(project_root, payload: dict) -> None:
    """覆盖写入账统计（flock + 原子替换，与 pending-writeoff 锚同风格）。

    写入点在 run_code_review 的落账段与各抢救落账段：结构
    ``{run_id, at, policy, inserted, updated, merged_similar,
    skipped_admission}``。覆盖写——只留最近一轮现场，读侧
    ``read_progress.ingest_stats`` 透出。
    """
    path = ingest_stats_path(project_root)

    def _do() -> None:
        _atomic_write(path, json.dumps(payload, ensure_ascii=False, indent=2))

    _with_lock(path, _do)


def read_ingest_stats(project_root):
    """读入账统计；缺失/损坏/非 dict 返回 None（读侧 MUST NOT 抛）。"""
    data = _read_json_file(ingest_stats_path(project_root))
    return data if isinstance(data, dict) and data else None


RECENT_TITLES_WINDOW_DAYS = 30
RECENT_TITLES_PER_FILE_LIMIT = 20


def recent_titles_path(project_root, run_id: str) -> Path:
    """已报标题对照文件（派发时生成、run 收尾删除，提示词引用路径）。"""
    return code_review_dir(project_root) / f"recent-titles-{run_id}.json"


def build_recent_titles(project_root, now: Optional[datetime] = None) -> Dict[str, list]:
    """从台账生成已报标题对照（``{file: [title…]}``，纯读侧）。

    取 ``last_seen_at`` 在近 ``RECENT_TITLES_WINDOW_DAYS`` 天内、任意
    ``status`` 的条目（含 ``alias_titles``），每文件最多
    ``RECENT_TITLES_PER_FILE_LIMIT`` 条、按 ``last_seen_at`` 倒序。台账读
    失败按空 dict（调用方降级为空对照文件，不阻断派发）。
    """
    if now is None:
        now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=RECENT_TITLES_WINDOW_DAYS)
    try:
        items = read_items(project_root)
    except Exception:  # noqa: BLE001 — 台账读失败按空对照（fail-open）
        return {}
    per_file: Dict[str, List[Tuple[float, str, list]]] = {}
    for rec in items.values():
        if not isinstance(rec, dict):
            continue
        file_ = str(rec.get("file") or "")
        title = str(rec.get("title") or "")
        if not file_ or not title:
            continue
        dt = parse_ts(str(rec.get("last_seen_at") or ""))
        try:
            ts = dt.timestamp() if dt is not None else 0.0
        except (OverflowError, OSError, ValueError):
            ts = 0.0
        if dt is not None and dt < cutoff:
            continue
        titles = [title]
        for alias in rec.get("alias_titles") or ():
            if isinstance(alias, str) and alias:
                titles.append(alias)
        iid = str(rec.get("item_id") or "")
        per_file.setdefault(file_, []).append((ts, iid, titles))
    out: Dict[str, list] = {}
    for file_, entries in per_file.items():
        # 每文件上限按条目计（含别名条目整体入围），条目内标题与别名全量带入
        entries.sort(key=lambda t: (-t[0], t[1]))
        titles: List[str] = []
        for _ts, _iid, entry_titles in entries[:RECENT_TITLES_PER_FILE_LIMIT]:
            titles.extend(entry_titles)
        out[file_] = titles
    return out


def write_pending_writeoff(project_root, payload: dict) -> None:
    """覆盖写 pending-writeoff 锚（flock + 原子替换，与 items.jsonl 同风格）。

    写入点在 run_code_review 的 error 收场抢救段：inserted/updated > 0 时
    记 ``{run_id, inserted, updated, at}`` 待核销现场。覆盖写——新事故顶旧
    锚，只留最近一次待核销现场；清除点见 ``clear_pending_writeoff``。

    payload 透传契约（add-review-early-exit-takeover 1.3）：本函数对 payload
    **不校验、不改写、不增删键**——调用方给什么写什么（含 gap_kind、
    undispatched_batches 等后续新增字段），读侧 ``read_pending_writeoff``
    原样返回；新旧消费侧按各自所需键取值，缺键按缺省处理，锚 payload 字段
    演进不需要本读写双端改版。
    """
    path = pending_writeoff_path(project_root)

    def _do() -> None:
        _atomic_write(path, json.dumps(payload, ensure_ascii=False, indent=2))

    _with_lock(path, _do)


def read_pending_writeoff(project_root) -> dict:
    """读 pending-writeoff 锚；缺失/损坏返回空 dict（＝无待核销现场）。"""
    return _read_json_file(pending_writeoff_path(project_root))


def clear_pending_writeoff(project_root) -> None:
    """清除 pending-writeoff 锚（核销执行且 resolved>0，或覆盖完整成功收尾）。"""
    path = pending_writeoff_path(project_root)

    def _do() -> None:
        path.unlink(missing_ok=True)

    _with_lock(path, _do)


# ── 修复 SPEC 生成（复用 evolution 链路，分组 6） ──────────────────

# 单源引用 core.spec_naming.KEBAB_LOOSE_RE（宽松中间态契约，与 evolution
# 链路同源收口，code-review item 646ae9d116e4；结尾锚 \Z 而非 $ 的理由与
# 保留宽松形态的取舍——_slugify 产物允许前导数字，权威正则会拒掉既有
# 合法 slug——见该模块常量注释）。当前 slug 恒出自 _slugify，防御一致性
# 对齐防止两侧命名校验再分叉。
_KEBAB_RE = KEBAB_LOOSE_RE


def _spec_yaml_content(created: str) -> str:
    """生成 .spec.yaml 内容（f-string 组装；`.format()` 实参为关键字、
    arity-guard 无法解析会误报「实参必填位不足」，故用 f-string 展开）。

    mode 写 fast-track（2026-11-01 放松，原为 full，与 evolution
    SPEC_YAML_TEMPLATE 同步）：fix-cr 修复 SPEC 出生进快速车道，规模预检
    与 bug-found 升级两道兜底超限仍回 full。
    """
    return f"schema: spec-driven\ncreated: {created}\nmode: fast-track\n"


def _slugify(text: str) -> str:
    """把任意文本推导为 kebab-case slug（^[a-z0-9][a-z0-9-]*$）。

    ``re.sub(r"[^a-z0-9]+", "-", ...).strip("-")`` 归一后 s 首字符必为
    [a-z0-9]（或 s 为空，已回退 "fix"），故无需再判「非字母数字前缀」的
    不可达分支（code-review item 4796c2e0774c 已移除该死代码）。
    """
    if not isinstance(text, str):
        text = str(text)
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    if not s:
        s = "fix"
    # 截断到安全长度：title 由 LLM 原样入库可达数百字符，不截断会使派生目录
    # 名（fix-cr-<slug>、drafts/specs/<capability>）超文件系统单段 255 字节
    # 上限，草稿落盘直接 OSError；重名由 -<fp[:6]> 后缀消解兜底
    #（code-review item 7467b582942b）
    return s[:50].rstrip("-")


def _spec_name_conflicted(project_root, state_machine, candidate: str) -> bool:
    """四处判重：spec/changes/<cand>、STATE 既有条目名、归档台账、spec/archive。

    与 evolution resolve_spec_name 同源口径：STATE / 归档台账读取与
    spec/archive 遍历故障均保守判冲突（fail-closed，不静默放行）；归档目录
    判重并入 _archive_name_candidates 归一化候选集（原样名含于候选集，覆盖
    ``YYYY-MM-DD-<name>-<n>`` / ``<name>-<epoch>`` 形态）与归档台账检查。
    """
    proot = Path(project_root)
    changes_dir = proot / "spec" / "changes" / candidate
    # 首处判重的 stat 分口与其余三处判重同口径 fail-closed：is_dir() 对
    # stat 层异常（权限漂移、NFS 句柄失效）回 False，会把瞬时访问失败
    # 当作「无冲突」放行（code-review item 9838bb2c94f3）；确认缺失
    #（FileNotFoundError）维持不冲突不误伤。
    try:
        changes_dir.stat()
    except FileNotFoundError:
        pass
    except OSError as e:
        _logger.warning(
            "code_review: 探测 spec/changes 候选目录判定重名失败，保守按冲突处理: %s", e
        )
        return True
    if changes_dir.is_dir():
        return True
    try:
        if state_machine is not None and candidate in state_machine.read_all():
            return True
    except Exception as e:
        # STATE 读取故障保守判冲突（fail-closed，与 evolution._conflicted
        # 同口径）：放行后 add_spec 会覆盖既有同名 STATE 条目的状态。
        _logger.warning("code_review: 读取 STATE 判定重名失败，保守按冲突处理: %s", e)
        return True
    # 归档台账并入撞名检查（与 evolution._conflicted 同口径）：仅在台账中
    # 登记、目录名归一化候选集不命中的已迁出名同样不可复用。
    try:
        from core.dashboard.data.state import parse_archived_state

        if candidate in parse_archived_state(proot):
            return True
    except Exception as e:
        # 归档台账读取故障与上方 STATE 读取、下方 spec/archive 遍历同口径
        # 保守判冲突（fail-closed）：瞬时故障静默放行会放过撞名候选。
        _logger.warning("code_review: 读取归档清单判定重名失败，保守按冲突处理: %s", e)
        return True
    arch_root = proot / "spec" / "archive"
    # arch_root 自身目录判定的 stat 分口（与上方 spec/changes 判重、下方
    # 条目级 stat 同款 fail-closed）：is_dir() 对 stat 层异常（权限漂移、
    # NFS 句柄失效）回 False，整段归档遍历被静默跳过、撞名候选被放行
    #（code-review item e71a495becce）；确认缺失（FileNotFoundError）维持
    # 不冲突不误伤。
    try:
        arch_root.stat()
    except FileNotFoundError:
        pass
    except OSError as e:
        _logger.warning(
            "code_review: 探测 spec/archive 目录判定重名失败，保守按冲突处理: %s", e
        )
        return True
    if arch_root.is_dir():
        # 导入并入使用处并纳入 fail-closed 兜底：顶部裸导入失败会以
        # ImportError 穿透判重契约（既不保守判冲突也不返回结构化错误），
        # 与同函数其余三处判重的失败语义不对称（code-review item
        # bfddcc138731）。
        try:
            from core.evolution import _archive_name_candidates
        except Exception as e:
            _logger.warning(
                "code_review: 导入归档名候选集工具判定重名失败，保守按冲突处理: %s", e
            )
            return True
        try:
            for archived in arch_root.iterdir():
                # 逐条目显式 stat 分口（与上方 spec/changes 判重同款
                # fail-closed，code-review item 44ab588f81cf）：is_dir() 会把
                # stat 层瞬时异常吞成 False，条目被当非目录跳过、不参与撞名
                # 比对即静默放行；确认缺失（FileNotFoundError）不误伤。
                try:
                    archived.stat()
                except FileNotFoundError:
                    continue
                except OSError as e:
                    _logger.warning(
                        "code_review: 探测 spec/archive 条目判定重名失败，保守按冲突处理: %s",
                        e,
                    )
                    return True
                if not archived.is_dir():
                    continue
                # 归档名以 ``-<candidate>`` 结尾（如 ``add-<name>`` 前缀形态）
                # 或其归一化候选集含 candidate（全等由候选集含原样名覆盖）均判
                # 冲突，口径与 evolution._conflicted 一致。
                if (archived.name.endswith("-" + candidate)
                        or candidate in _archive_name_candidates(
                            archived.name)):
                    return True
        except OSError as e:
            # 归档目录遍历失败与上方读取故障同口径保守判冲突（fail-closed）：
            # 瞬时 IO 故障静默放行会放过与既有归档撞名的候选名。
            _logger.warning("code_review: 遍历 spec/archive 判定重名失败，保守按冲突处理: %s", e)
            return True
    return False


def _resolve_fix_spec_name(project_root, state_machine, slug: str, first_fp: str) -> Optional[str]:
    """修复 SPEC 命名消解：基名 ``fix-cr-<slug>``，冲突追加 ``-<fp[:6]>``。

    首条目缺 fingerprint（外部直写/手工编辑，fp 兜空串）时后缀改用时间戳
    ``-<YYYYMMDDHHMM>``，不产出 ``fix-cr-<slug>-`` 尾随连字符形态——宽松
    KEBAB_LOOSE_RE 放行该名落盘，但权威 KEBAB_RE 要求段内以字母数字结尾，
    scheduling kick / verify progress 等消费点会拒判其为非法名
    （code-review item 2af5c07bc83f）。仍冲突返回 None（调用方返回错误
    不覆盖）。
    """
    if not isinstance(slug, str) or not _KEBAB_RE.match(slug):
        return None
    candidate = f"fix-cr-{slug}"
    if _spec_name_conflicted(project_root, state_machine, candidate):
        suffix = str(first_fp or "")[:6]
        if not suffix:
            suffix = now_local().strftime("%Y%m%d%H%M")
        candidate = f"fix-cr-{slug}-{suffix}"
        if _spec_name_conflicted(project_root, state_machine, candidate):
            return None
    return candidate


def _normalize_start_after(value) -> Tuple[bool, Optional[str], str]:
    """归一化 ``start_after`` 三态（与 ``set_spec_start_after`` 同源口径）。

    Returns: ``(ok, normalized, error)``——ok=False 时 normalized 无意义。
    - None / 空串 → ``(True, None, "")``（立即执行）
    - ``"manual"``（大小写不敏感 + strip）→ ``(True, "manual", "")``（待激活哨兵，
      跳过 ``parse_utc``——哨兵不是时间）
    - 合法 ISO8601 → ``(True, <归一 ISO>, "")``
    - 其它 → ``(False, None, <错误文案>)``（调用方拒绝写入，不半写）
    """
    from core.state_machine import parse_utc

    if value is None or (isinstance(value, str) and not value.strip()):
        return True, None, ""
    if isinstance(value, str) and value.strip().lower() == "manual":
        return True, "manual", ""
    dt = parse_utc(value) if isinstance(value, str) else None
    if dt is None:
        return False, None, f"start_after 非法 ISO8601: {value!r}"
    return True, dt.isoformat(), ""


def generate_fix_spec(
    project_root, state_machine, item_ids: List[str], start_after=None
) -> dict:
    """从选中问题条目机械合成为一个修复 SPEC（复用 evolution 链路）。

    - 筛出 ``status == "open"`` 且 ``file`` 非空的选中条目（其余进 skipped，
      不整批失败）；无有效条目返回错误；
    - ``start_after`` 三态（None/空 = 立即执行，``"manual"`` = 待激活哨兵，
      ISO8601 = 定时拾取）经 ``_normalize_start_after`` 归一后随 entry 注册；
      非法值在落盘**之前**拒绝（不半写）；
    - 复用 core.deliverables.lint_declared / lint_tasks_parseable 同源 lint
      预检，违规则删除草稿、返回错误、条目状态不变（不半写）；
    - 命名 ``fix-cr-<slug>``（slug 由首个条目 category/短标题推导），冲突
      追加 ``-<fingerprint[:6]>`` 重试；判重覆盖 spec/changes / STATE /
      归档台账 / spec/archive 四处；仍冲突返回错误不覆盖；
    - 落地：复制草稿到 spec/changes/<name> → git add+commit → add_spec
      (drafted, priority=5[, start_after])；成功后参与条目置 in_spec 并写 spec_name；
    - 幂等：同批 item_ids 已成功（全部 in_spec 且同 spec_name）时返回既有
      spec_name，不重复生成。
    - 并发防重（e92a09a6d740）：候选选定后锁内复核台账，窗口内已被承接
      （非 open）的条目剔出候选记 skipped；全部被剔且 spec_name 单一时
      按幂等成功返回，不做后缀消解生成重复 SPEC。

    Returns: ``{"ok": bool, "spec_name": str|null, "skipped": [..],
              "error": str|null, "start_after": str|null}``
    """
    ok_sa, normalized_sa, sa_err = _normalize_start_after(start_after)
    if not ok_sa:
        return {
            "ok": False,
            "spec_name": None,
            "skipped": [],
            "error": sa_err,
            "start_after": None,
        }

    items = read_items(project_root)
    # severity 门限（evo-add-codefix-severity-batch-gate 2.2）：候选层与
    # code_fix.select_batch 应用同一谓词（severity_gate_open 单一函数），
    # Dashboard 手工触发与 scheduled 触发走同门——未到周批窗口的纯
    # minor/info 触发按空批处理并说明原因。组放行窗口对 open 池判定
    #（与选批层同口径：窗口到期累积的挂起条目整组放行；resolved/
    # ignored 条目的残留老锚不参与——2026-10-11 口径修复）。gate 关闭
    #（缺省）时谓词恒放行，此处零分支旁路。
    gate = severity_gate_config(project_root)
    # 组放行窗口与 select_batch 同池同排除（code-review item cce28e7bcba2，
    # 同 severity_deferred_open_ids 的 exclude_ids 口径）：失败档案 ∪ 延迟
    # 台账等不可选 open 条目的残留挂起锚 MUST NOT 参与最早锚判定——否则本
    # 手工路径比选批路径更早判「组放行到期」，双入口同门分叉（方向偏宽松，
    # 低于门限条目提前入批）。链内跳过集/止损集为编排器实例态不落盘，本
    # 路径不可得；磁盘态排除源与选批层（_failed_item_ids / _deferred_item_ids）
    # 单点复用。读失败按空集 fail-open（同 severity_deferred_open_ids 台账
    # 读失败口径，不因排除源故障阻断手工生成）。
    from core.code_fix import _deferred_item_ids, _failed_item_ids

    try:
        _excluded = _failed_item_ids(project_root) | _deferred_item_ids(
            project_root
        )
    except Exception:  # noqa: BLE001 — 排除源读失败按空集 fail-open
        _excluded = set()
    release = severity_gate_release_due(
        [rec for rec in items.values()
         if isinstance(rec, dict)
         and rec.get("status") == "open"
         and str(rec.get("item_id")) not in _excluded],
        gate
    )
    candidates: List[dict] = []
    skipped: List[dict] = []
    in_spec_names: set = set()
    for item_id in item_ids:
        rec = items.get(item_id)
        if rec is None:
            skipped.append({"item_id": item_id, "reason": "条目不存在"})
            continue
        status = rec.get("status")
        if status == "in_spec" and rec.get("spec_name"):
            in_spec_names.add(str(rec["spec_name"]))
            skipped.append({"item_id": item_id, "reason": "already_in_spec"})
            continue
        if status != "open":
            skipped.append({"item_id": item_id, "reason": f"status={status}"})
            continue
        if not rec.get("file"):
            skipped.append({"item_id": item_id, "reason": "缺 file 字段"})
            continue
        if not severity_gate_open(rec, gate, release_due=release):
            skipped.append({"item_id": item_id, "reason": "severity_deferred"})
            continue
        candidates.append(rec)

    # 提交前锁内复查候选状态（code-review item e92a09a6d740）：上方快照
    # （read_items）到 _mark_in_spec 置位之间隔着 lint/git 提交等秒级窗口，
    # 并发另一侧 generate_fix_spec 在窗口内照常提交同标的 SPEC 并把条目置
    # in_spec；本侧若照常生成，_spec_name_conflicted 会因基名已被占用改走
    # -<fp[:6]> 后缀产出第二个无条目归属的重复 SPEC（下方 dest.exists 守卫
    # 只拦同名候选，拦不住后缀名），其 _mark_in_spec 又因 open 守卫全部
    # 静默跳过。把 _mark_in_spec 的 open 守卫前移到生成之前：锁内复核，
    # 已非 open 的条目剔出候选并记 skipped（in_spec 且带 spec_name 并入
    # in_spec_names 参与幂等判定）；全部被剔时复用下方空批分支——单一
    # spec_name 幂等成功，混合形态按错误返回不半写。
    if candidates:
        _ipath = items_path(project_root)
        _degraded: List[bool] = []
        _current = _with_lock(
            _ipath, lambda: _read_items_unlocked(_ipath, degraded_out=_degraded)
        )
        if _degraded:
            # 读降级无法核验候选是否已被承接，保守放弃本批（fail-closed，
            # 与 _spec_name_conflicted 的保守判冲突同口径），交由调用方重试。
            return {
                "ok": False,
                "spec_name": None,
                "skipped": skipped,
                "error": "提交前复核候选状态失败（items.jsonl 读取降级），已放弃本批生成",
                "start_after": normalized_sa,
            }
        _claimed: set = set()
        for rec in candidates:
            cur = _current.get(rec["item_id"])
            if cur is None or cur.get("status") == "open":
                # 条目已从台账消失（无法核验承接）或仍为 open：维持候选
                continue
            if cur.get("status") == "in_spec" and cur.get("spec_name"):
                in_spec_names.add(str(cur["spec_name"]))
                skipped.append({"item_id": rec["item_id"], "reason": "already_in_spec"})
            else:
                skipped.append(
                    {"item_id": rec["item_id"], "reason": f"status={cur.get('status')}"}
                )
            _claimed.add(rec["item_id"])
        candidates = [rec for rec in candidates if rec["item_id"] not in _claimed]

    if not candidates:
        # 幂等：跳过原因全部为 already_in_spec 且同一 spec_name → 返回既有
        # 结果（docstring 契约「全部 in_spec 且同 spec_name」）。混合批
        # （混入 resolved/ignored/缺 file/status 漂移等被跳过条目）不得误判
        # 幂等成功——那些条目并未被该 SPEC 承接，据 ok=True 展示「SPEC 已
        # 生成」会误导（code-review item cd1783aa3f68）；混合批落入下方错误
        # 分支，skipped 中保留各自原因。
        if len(in_spec_names) == 1 and all(
            s.get("reason") == "already_in_spec" for s in skipped
        ):
            return {
                "ok": True,
                "spec_name": next(iter(in_spec_names)),
                "skipped": skipped,
                "error": None,
                "start_after": normalized_sa,
                "idempotent": True,
            }
        if any(s.get("reason") == "severity_deferred" for s in skipped):
            # 未到周批窗口（纯 minor/info 或混有此类条目）：按空批处理并
            # 说明原因（spec「手工通道绕过被拒」Scenario），非错误态文案
            # 分级。文案区分纯挂起批与混合批——仅当 skipped 全部为
            # severity_deferred 时才用「均」；混合批（混入 already_in_spec/
            # 条目不存在等）对非挂起条目不得作「均低于门限」失真陈述，
            # 与上方幂等分支对混合批不得误判的取向一致
            #（code-review item 236b3265969f）。
            if all(s.get("reason") == "severity_deferred" for s in skipped):
                error = (
                    "选中条目均低于严重度门限（min_immediate_severity="
                    f"{gate['min_immediate_severity']}），已挂起待周批窗口"
                    f"（minor_batch_cadence={gate['minor_batch_cadence']} 天）"
                    "统一修复"
                )
            else:
                error = (
                    "部分选中条目低于严重度门限已挂起"
                    f"（min_immediate_severity={gate['min_immediate_severity']}），"
                    "其余条目跳过原因见 skipped 明细"
                )
        else:
            error = "无有效的 open 条目可生成"
        # 空批错误分支（低于严重度门限挂起 / 无有效 open 条目）与其余
        # 错误分支同形态回显归一化值，调用方回显用户设定不丢
        #（code-review item 1c1e73120656）。
        return {
            "ok": False,
            "spec_name": None,
            "skipped": skipped,
            "error": error,
            "start_after": normalized_sa,
        }

    # slug 推导（首个候选的 category 或短标题）
    first = candidates[0]
    # _slugify 输出恒匹配 _KEBAB_RE（见其 docstring），单次推导即终值，
    # 无需二次回退（item 23d18af486a2：回退分支不可达，已删）。
    slug = _slugify(str(first.get("category") or "") or str(first.get("title") or ""))
    first_fp = str(first.get("fingerprint") or "")
    name = _resolve_fix_spec_name(project_root, state_machine, slug, first_fp)
    if name is None:
        return {
            "ok": False,
            "spec_name": None,
            "skipped": skipped,
            "error": f"SPEC 名冲突无法消解（base fix-cr-{slug}）",
            "start_after": normalized_sa,
        }

    # capability 直接取 slug：_slugify 对空输入回退 "fix"、输出恒非空
    #（见其 docstring），or 回退分支不可达（item 26326a3492d1，对齐上方
    # 23d18af486a2 的清理取向）。
    capability = slug
    created = now_local().strftime("%Y-%m-%d")  # SPEC-B 批④收拢
    # 草稿目录逐次唯一（code-review item 4ab12a3c329a）：固定按派生名共享
    # （drafts/fix-cr-<slug>）时，两个并发 generate_fix_spec 推导出同名 SPEC
    # 会互相 rmtree/mkdir 覆写同一草稿目录，先落地方的 lint 与 copytree 读到
    # 的可能是对方覆写后的草稿，提交出的 SPEC 内容与 _mark_in_spec 标记的
    # item_ids 错位。目录名拼 pid+微秒时间戳后缀保证草稿目录与候选批次
    # 一对一；spec/changes 的 dest.exists 守卫仍负责拦截后落地一方，重名
    # mkdir 失败走既有 OSError 错误通道（fail-safe，不覆写）。
    draft_root = (
        code_review_dir(project_root)
        / "drafts"
        / f"{name}.{os.getpid()}.{now_local().strftime('%Y%m%d%H%M%S%f')}"
    )
    try:
        draft_root.mkdir(parents=True, exist_ok=False)
        spec_sub = draft_root / "specs" / capability
        spec_sub.mkdir(parents=True, exist_ok=True)
        (draft_root / "proposal.md").write_text(
            _proposal_md(name, candidates), encoding="utf-8"
        )
        (spec_sub / "spec.md").write_text(
            _spec_md(capability, candidates), encoding="utf-8"
        )
        (draft_root / "design.md").write_text(
            _design_md(name, candidates), encoding="utf-8"
        )
        (draft_root / "tasks.md").write_text(
            _tasks_md(name, candidates), encoding="utf-8"
        )
        (draft_root / ".spec.yaml").write_text(
            _spec_yaml_content(created), encoding="utf-8"
        )
    # 宽捕兜底（code-review item ea1cf35e682d）：_proposal_md 等组装函数内
    # 含延迟导入（core.deliverables），导入失败上抛 ImportError 不属
    # OSError，窄捕会裸穿调用方且 draft_root 已落盘无人清理——与下方 lint
    # 预检段 except Exception 同款对称；文案附异常类名区分导入失败与磁盘
    # 失败，便于排障。
    except Exception as e:
        shutil.rmtree(draft_root, ignore_errors=True)
        return {
            "ok": False,
            "spec_name": None,
            "skipped": skipped,
            "error": f"草稿落盘失败({type(e).__name__}): {e}",
            "start_after": normalized_sa,
        }

    # 同源 lint 预检（violation → 删除草稿、条目状态不变、返回错误）。
    # _lint_draft 委托的 evolution.lint_draft 对 lint 函数自身异常 fail-open，
    # 但 core.deliverables 导入失败会显式上抛（item 39d40a537c50）：裸抛会让
    # 已落盘的草稿目录无人清理（.fenix/code-review/drafts 残留垃圾目录），
    # 调用方也收不到本函数其余分支承诺的 {"ok": False, "error": ...} 形态
    # ——按上方 OSError 分支同款兜底：清草稿、返回结构化错误。
    try:
        violations = _lint_draft(draft_root, project_root)
    except Exception as e:
        shutil.rmtree(draft_root, ignore_errors=True)
        return {
            "ok": False,
            "spec_name": None,
            "skipped": skipped,
            "error": f"lint 预检异常: {e}",
            "start_after": normalized_sa,
        }
    if violations:
        shutil.rmtree(draft_root, ignore_errors=True)
        return {
            "ok": False,
            "spec_name": None,
            "skipped": skipped,
            "error": f"lint 未通过: {'；'.join(violations)}",
            "start_after": normalized_sa,
        }

    # 落地：复制到 spec/changes → git add+commit → add_spec
    dest = Path(project_root) / "spec" / "changes" / name
    if dest.exists():
        # 判重（_spec_name_conflicted）正确时本分支不可达；触达即并发生成
        # 竞态。安全方向是失败而非删除覆盖——rmtree 会毁掉另一侧已提交并
        # 注册的 SPEC，STATE 里留下磁盘目录已消失的 drafted 条目。
        shutil.rmtree(draft_root, ignore_errors=True)
        return {
            "ok": False,
            "spec_name": None,
            "skipped": skipped,
            "error": f"目标目录已存在（spec/changes/{name}），疑似并发生成",
            "start_after": normalized_sa,
        }
    try:
        shutil.copytree(draft_root, dest)
    except OSError as e:
        # 残留清理（code-review item c4c0bf80e685）：copytree 首个落盘动作
        # 是 os.makedirs(dst)（dirs_exist_ok=False 下 dst 已存在即抛
        # FileExistsError），其后才逐文件拷贝——FileExistsError 只可能来自
        # 入口建目录步，此时 dest 是并发另一侧先落地的目录、本侧未写入任何
        # 内容，不触碰以免毁掉他方 SPEC；其余失败已越过建目录步，在场残影
        # 必为本侧半途拷贝，rmtree 清理（与下方 git commit 失败分支的
        # dest 清理对称），不留无 STATE 条目的残留目录挤占后续候选名。
        if not isinstance(e, FileExistsError):
            shutil.rmtree(dest, ignore_errors=True)
        shutil.rmtree(draft_root, ignore_errors=True)
        return {
            "ok": False,
            "spec_name": None,
            "skipped": skipped,
            "error": f"复制到 spec/changes 失败: {e}",
            "start_after": normalized_sa,
        }

    ok, err = _git_commit(project_root, name)
    if not ok:
        # add 已写入索引而 commit 失败（hook 拒绝 / index.lock 竞争 / 缺
        # identity 等）时，先撤回 pathspec 暂存项再删工作树副本，避免留下
        # 「暂存新文件 + 工作树已删」的脏索引状态。
        _git(project_root, ["reset", "-q", "--", f"spec/changes/{name}"])
        shutil.rmtree(dest, ignore_errors=True)
        shutil.rmtree(draft_root, ignore_errors=True)
        return {
            "ok": False,
            "spec_name": None,
            "skipped": skipped,
            "error": f"git commit 失败: {err}",
            "start_after": normalized_sa,
        }

    registered = False
    try:
        if state_machine is not None:
            entry = {"status": "drafted", "priority": 5}
            # start_after 非空 = 定时拾取 / 待激活（add_spec 透传任意键）。
            # 与 evolution.accept 同形：哨兵 "manual" 原样落入，不做时间换算。
            if normalized_sa:
                entry["start_after"] = normalized_sa
            registered = state_machine.add_spec(name, entry)
        else:
            registered = True
    except Exception as e:
        _logger.warning("code_review: 注册 %s 失败: %s", name, e)
        registered = False

    if not registered:
        # 注册失败：清理草稿（已提交的 spec/changes 保留，供人工处置）
        shutil.rmtree(draft_root, ignore_errors=True)
        return {
            "ok": False,
            "spec_name": name,
            "skipped": skipped,
            "error": f"STATE 注册失败（spec/changes/{name} 已提交，可人工处置）",
            "start_after": normalized_sa,
        }

    shutil.rmtree(draft_root, ignore_errors=True)

    # 成功后把参与条目置 in_spec 并写 spec_name（in_spec 由生成链路置入，
    # 不经 set_item_status——后者仅允许人工 open/ignored，design 1.5）。
    # 置位失败（_atomic_write 磁盘满/权限）时 SPEC 已提交并注册为 drafted，
    # 裸抛会让调用方误判整批未生成而重试，_spec_name_conflicted 会给同一批
    # 问题追加 -<fp[:6]> 生成第二个修复 SPEC——记 warning 并返回错误提示人工核对。
    try:
        marked = _mark_in_spec(
            project_root, [rec["item_id"] for rec in candidates], name
        )
    except OSError as e:
        _logger.warning(
            "code_review: SPEC %s 已生成但台账条目置位 in_spec 失败: %s", name, e
        )
        return {
            "ok": False,
            "spec_name": name,
            "skipped": skipped,
            "error": f"SPEC {name} 已生成并提交，但台账条目置位 in_spec 失败: {e}（请勿重试生成以免重复 SPEC，需人工核对条目）",
            "start_after": normalized_sa,
        }
    if marked == 0:
        # 并发承接收口（code-review item ed82cad4e330）：候选全部在提交前
        # 锁内复核（e92a09a6d740）到 _mark_in_spec 的残余窗口内被并发
        # generate_fix_spec 置位，open 守卫静默跳过全部条目——本 SPEC 为
        # 无条目归属的重复 SPEC。SPEC 已提交并注册为 drafted（不可撤回），
        # 按上方既有「SPEC 已生成勿重试」通道降级返回，附承接 spec_name
        # （从台账反查候选条目当前归属）供对账；不以 ok=True 误报生成成功。
        # （部分跳过 0 < marked < 候选数属窗口内人工终态化守卫语义，SPEC
        # 对置位条目仍有归属，照常 ok=True。）
        current = read_items(project_root)
        takeover_names = sorted({
            str(cur.get("spec_name"))
            for cur in (
                current.get(rec["item_id"]) for rec in candidates
            )
            if isinstance(cur, dict) and cur.get("spec_name")
        })
        _logger.warning(
            "code_review: SPEC %s 置位数 0（候选已全部被并发 SPEC 承接：%s）",
            name, "、".join(takeover_names) or "台账无归属记录",
        )
        return {
            "ok": False,
            "spec_name": name,
            "skipped": skipped,
            "error": (
                f"SPEC {name} 已生成并提交，但候选条目已全部被并发 SPEC 承接"
                f"（{'、'.join(takeover_names) or '归属待对账'}）——本 SPEC 无条目"
                f"归属，请勿重试生成以免重复 SPEC，重复 drafted SPEC 需人工核对处置"
            ),
            "start_after": normalized_sa,
        }
    return {
        "ok": True,
        "spec_name": name,
        "skipped": skipped,
        "error": None,
        "start_after": normalized_sa,
    }


def _mark_in_spec(project_root, item_ids: List[str], spec_name: str) -> int:
    """把条目置 in_spec 并写入 spec_name（生成链路内部写路径，读-改-写锁内原子）。

    返回真实置位数（code-review item ed82cad4e330，形态对齐 mark_resolved
    的 hit 计数）：仅 open→in_spec 真实迁移才计数——generate_fix_spec 须
    据此判「置位数 0＝候选全部被并发 SPEC 承接」，避免重复 SPEC 以成功态
    收尾，不得以候选数假定置位成功。

    状态守卫与 ``mark_resolved`` / ``mark_ignored`` 对齐：仅 ``status ==
    "open"`` 的条目可置——generate_fix_spec 选出候选到置位之间隔着 lint/
    git 提交等秒级耗时，窗口内已被终态化（resolved/ignored）的条目跳过
    不覆写，不冲掉核销/忽略记录。

    读降级（items.jsonl OSError 类不可读）时记 WARNING 并上抛 ``OSError``：
    SPEC 此刻已提交并注册为 drafted，静默跳过会让调用方误判置位成功、条目
    留在 open 而下轮重复立项（code-review item 8e0e362859de）；上抛复用
    generate_fix_spec 的置位写失败错误通道（SPEC 已生成、请勿重试生成、
    需人工核对条目）。
    """
    path = items_path(project_root)
    marked = 0

    def _apply(current: Dict[str, dict]) -> bool:
        nonlocal marked
        changed = False
        for iid in item_ids:
            rec = current.get(iid)
            # 同 mark_resolved / mark_ignored 守卫（c729af4d1750）：并发
            # 窗口内被人工或 code-fix 车道终态化的条目跳过，不翻回 in_spec
            if rec is None or rec.get("status") != "open":
                continue
            rec["status"] = "in_spec"
            rec["spec_name"] = spec_name
            # 周批晋级条目立项即清挂起标记（evo-add-codefix-severity-batch-
            # gate：spec「批完成后 deferred 标记清除」——in_spec 立项是批次
            # 生效时点，标记不再参与任何判定，残留只会污染台账展示）
            rec.pop(SEVERITY_DEFERRED_FIELD, None)
            rec.pop(SEVERITY_DEFERRED_SINCE_FIELD, None)
            marked += 1
            changed = True
        return changed

    # 读降级 MUST 上抛而非静默 return（code-review item 8e0e362859de）：
    # SPEC 此刻已提交并注册，静默跳过会让 generate_fix_spec 以 ok=True
    # 收尾，条目留在 open、下轮对同一批问题重复立项；上抛 OSError 复用
    # 调用方置位写失败的既有错误通道（SPEC 已生成、勿重试、需人工核对）。
    _with_lock(
        path,
        lambda: _mutate_items_unlocked(
            path, _apply, degraded_note="in_spec 置位未落盘", strict_degraded=True
        ),
    )
    return marked


def mark_resolved(project_root, item_ids: List[str]) -> int:
    """自动修复车道核销（add-code-review-auto-fix D7）：把指定条目置 ``resolved``。

    与 ``set_item_status`` 的分工：后者是**人工**流转（仅 open/ignored），
    ``resolved`` 不可人工置入；本函数是**框架内部写路径**，形态对齐
    ``_mark_in_spec``（读-改-写走 ``_with_lock`` + ``_atomic_write``，只动
    命中条目）。约束（design 契约要点）：``resolved`` 只能由**合回成功**
    驱动——调用方（code-fix 批 worker）MUST 在 merge-back 成功后才调本函数，
    回归未通过或未合回时 MUST NOT 置 resolved。状态守卫与 ``mark_ignored``
    对齐：仅 ``status == "open"`` 的条目可置——``in_spec``（已立项）、
    ``ignored``（人工误报终态）、``resolved``（已核销）一律跳过不覆写，
    批重放/并发窗口不冲掉人工意图、不虚增进度。

    参数:
        project_root: 项目根（主树——台账在主树）。
        item_ids: 本批中产物行 ``status == "fixed"`` 的条目 id 列表。
            缺失的 item_id 静默跳过（不报错——台账并发演进下属正常态）。

    返回:
        命中并置为 resolved 的条目数（仅 open→resolved 真实迁移才计数；供
        进度 ``done`` 累计，MUST 以本值为准而非批条数——skipped 与未命中不计入）。
    """
    path = items_path(project_root)
    hit = 0
    now = _now_iso()

    def _apply(current: Dict[str, dict]) -> bool:
        nonlocal hit
        for iid in dict.fromkeys(item_ids):  # 去重：重复 id 只命中一次
            rec = current.get(iid)
            if rec is None or rec.get("status") != "open":  # 同 mark_ignored 守卫
                continue
            rec["status"] = "resolved"
            rec["resolution"] = "code-fix-auto"
            rec["resolved_at"] = now  # 同 mark_ignored 的 ignored_at / resolve_snapshot 的 resolved_at
            # 核销即批次完成（evo-add-codefix-severity-batch-gate）：清挂起
            # 标记，与 _mark_in_spec 同口径
            rec.pop(SEVERITY_DEFERRED_FIELD, None)
            rec.pop(SEVERITY_DEFERRED_SINCE_FIELD, None)
            hit += 1
        return bool(hit)

    # 读降级拒写（code-review item 9a358bba128c）：保持台账原样
    _with_lock(path, lambda: _mutate_items_unlocked(path, _apply, degraded_note="resolved 核销跳过落盘"))
    return hit


def mark_ignored(
    project_root, item_ids: List[str], reasons: Optional[Dict[str, str]] = None,
    by: str = "code-fix-agent",
) -> int:
    """code-fix 车道 ignored 置入（LLM 拒绝出口，2026-09-23）。

    与 ``set_item_status``（**人工**流转，仅 open/ignored）的分工：本函数是
    **框架内部写路径**（形态对齐 ``mark_resolved``：读-改-写走 ``_with_lock``
    + ``_atomic_write``，只动命中条目），由 code-fix 批 worker 在解析产物行
    时调用——agent 对条目显式标注 ``skip_reason ∈ {false_positive,
    not_worth_fixing}``（判误报/不值得修）时，把该条目置终态 ``ignored``，
    不再跨链重修。约束：仅 ``status == "open"`` 的条目可置（``in_spec`` 已
    立项的 MUST NOT 被车道降级；``resolved`` 是合回专属，同 ``mark_resolved``
    的分工契约）；记录 ``ignored_by`` / ``ignored_reason`` / ``ignored_at``
    供人工回溯与后续误判重开。

    参数:
        project_root: 项目根（主树——台账在主树）。
        item_ids: 产物行 ``status == "skipped"`` 且 skip_reason 属可忽略
            集合的条目 id 列表。缺失的 item_id 静默跳过（并发演进下属正常态）。
        reasons: ``item_id → skip_reason`` 映射（记入 ``ignored_reason``，
            缺失记空串——标注缺失不影响置入，可忽略性由调用方按产物行过滤）。
        by: 记入 ``ignored_by`` 的来源标注。

    返回:
        命中并置为 ignored 的条目数。
    """
    path = items_path(project_root)
    hit = 0
    now = _now_iso()
    reason_map = reasons or {}

    def _apply(current: Dict[str, dict]) -> bool:
        nonlocal hit
        for iid in dict.fromkeys(item_ids):  # 去重：重复 id 只命中一次
            rec = current.get(iid)
            if rec is None or rec.get("status") != "open":
                continue
            rec["status"] = "ignored"
            rec["ignored_by"] = by
            rec["ignored_reason"] = reason_map.get(iid, "")
            rec["ignored_at"] = now
            # 终态即清挂起标记（与 mark_resolved / _mark_in_spec /
            # resolve_snapshot 同口径）：ignored 条目不得残留
            # severity_deferred 挂起展示标记，防台账展示面口径分叉
            rec.pop(SEVERITY_DEFERRED_FIELD, None)
            rec.pop(SEVERITY_DEFERRED_SINCE_FIELD, None)
            hit += 1
        return bool(hit)

    # 读降级拒写（code-review item 9a358bba128c）：保持台账原样
    _with_lock(path, lambda: _mutate_items_unlocked(path, _apply, degraded_note="ignored 置位跳过落盘"))
    return hit


def _indent_block(text: str, prefix: str = "  ") -> List[str]:
    """把多行文本逐行加前缀（空行保留为裸空行），供嵌入 Markdown 列表。

    描述/证据字段可能含换行（实测台账存在多行 description）。直接内插会破坏
    列表缩进或撞上 tasks.md 的行首正则，故一律逐行加前缀后再拼接。
    """
    if not text:
        return []
    return [f"{prefix}{ln}" if ln.strip() else "" for ln in str(text).splitlines()]


def _one_line(text: str) -> str:
    """把标题类字段折叠为单行（连续空白含换行折叠为单空格、去首尾）。

    title 来自 LLM 产出原样入库（upsert_findings 仅 str() 不折叠），含换行
    时直接内插会把 `###`/`####` 标题行或 `- [ ] N.N` 任务行第二行起顶成裸
    文本——不再匹配行首形态，任务在进度跟踪与归属校验里静默消失。与
    _indent_block 同向防御（code-review item 1347190ca3c6）。
    """
    return re.sub(r"\s+", " ", str(text)).strip()


def _problem_lines(it: dict, detail_prefix: str = "  ") -> List[str]:
    """单条问题的结构化详情块（严重度 / 位置 / 描述 / 建议 / 证据）。

    修复 agent 需要问题**内容**而不仅是标题：只给一行标题会丢失
    description 里的复现路径与建议（2026-09-20 用户反馈）。严重度与位置由
    调用方各自渲染，本函数只负责描述/建议/证据三段（各自可选——suggestion
    实测大量为空，缺失时整段不渲染）。

    ``detail_prefix`` MUST 非空：三段文本同属 LLM 产出不受控输入，空缩进
    会让以「#### Scenario:」「### Requirement:」「- [ ]」等行首形态开头的
    行原样顶格，在宿主文档注入同形态结构行——全部渲染点统一走默认
    ``"  "``（与 _tasks_md 同口径），缩进后不匹配任何行首结构正则。
    """
    lines: List[str] = []
    for label, key in (("问题描述", "description"), ("修复建议", "suggestion"), ("证据", "evidence")):
        value = str(it.get(key) or "").strip()
        if not value:
            continue
        lines.append(f"{detail_prefix}**{label}**：")
        lines.append("")
        lines.extend(_indent_block(value, detail_prefix))
        lines.append("")
    return lines


def _unique_deliverable_paths(items: List[dict]) -> List[str]:
    """去重后的交付路径清单（按首次出现顺序）。

    多个问题可能指向同一文件，逐条声明会写出重复 ``path:`` 条目。
    """
    seen: List[str] = []
    for it in items:
        path = str(it.get("file") or "").strip()
        if path and path not in seen:
            seen.append(path)
    return seen


def _proposal_md(name: str, items: List[dict]) -> str:
    # Docs Impact 静态声明块的理由单源（docs-impact-declaration D8）；延迟
    # 导入防循环导入（deliverables 为纯函数模块，导入期无回环）
    from core.deliverables import DOCS_IMPACT_NO_IMPACT_REASON

    lines = [
        "## Why",
        "",
        "代码审查发现问题修复 SPEC（由 code-review 台账选中条目机械生成）。",
        "",
        "## What Changes",
        "",
        f"- 修复以下审查发现（SPEC `{name}`）：",
        "",
    ]
    for it in items:
        # severity/file/category/line 与 title 同属 agent 产出不受控输入
        # （upsert_findings 对 file/category 仅 str()、normalize_severity 对
        # 词表外值原样透传、line 落账恒为 int 但外部直写/手工编辑仍可能带入
        # 换行）：含换行会把标题行/类别行/位置行第二行起顶成裸文本，顶破
        # 「类别」行内代码与列表结构，与 _tasks_md 既有口径对齐折叠
        # （code-review item b66daebf15f0 / 0c453d90ccfa）。
        lines.append(f"### [{_one_line(it.get('severity'))}] {_one_line(it.get('title'))}")
        lines.append("")
        lines.append(f"- 类别：`{_one_line(it.get('category'))}`")
        lines.append(f"- 位置：`{_one_line(it.get('file'))}:{_one_line(it.get('line'))}`")
        lines.append("")
        lines.extend(_problem_lines(it))
    lines += [
        "## Capabilities",
        "",
        "### New Capabilities",
        "",
        "- 修复 code-review 台账中选中的代码质量问题。",
        "",
        "## Impact",
        "",
        "- 修改 `## Deliverables` 声明段所列文件。",
        "",
        # Docs Impact 静态声明块（docs-impact-declaration D8）：程序化生成
        # 通道不经 schemas/ 模板，截止常量落值后若无处置，每个 fix-cr-* SPEC
        # 都会被晋升 docs-impact 门拦下陷入晋升重试循环——生成端补块一次
        # 到位，不做名称前缀豁免（泛前缀扩大绕门面）。no_impact 静态理由
        # 单源 core.deliverables.DOCS_IMPACT_NO_IMPACT_REASON（family 通道
        # 同文案，延迟导入防循环导入）。
        "## Docs Impact",
        "",
        "```yaml",
        "impacted_docs: []",
        "knowledge_pages: []",
        f"no_impact: {DOCS_IMPACT_NO_IMPACT_REASON}",
        "```",
        "",
    ]
    return "\n".join(lines)


def _spec_md(capability: str, items: List[dict]) -> str:
    lines = [
        "# Spec Delta: " + capability,
        "",
        "## ADDED Requirements",
        "",
        "### Requirement: 修复选中的代码审查问题",
        "",
        "系统 SHALL 修复以下 code-review 台账选中的问题：",
        "",
    ]
    for it in items:
        # file/severity/line 经 _one_line 折叠：同 _proposal_md/_tasks_md
        # 口径，防多行脏值把 `####` 标题行顶破
        # （code-review item b66daebf15f0 / 0c453d90ccfa）。
        lines.append(f"#### `{_one_line(it.get('file'))}:{_one_line(it.get('line'))}` — {_one_line(it.get('title'))}")
        lines.append("")
        lines.append(f"- 严重度：{_one_line(it.get('severity'))}")
        lines.append("")
        lines.extend(_problem_lines(it))
    lines += [
        "#### Scenario: 修复完成",
        "",
        "- **WHEN** 修复提交",
        "- **THEN** 对应问题不再出现在 code-review open 列表",
        "",
    ]
    return "\n".join(lines)


def _design_md(name: str, items: List[dict]) -> str:
    """生成 design.md：Context/Decisions 为静态文案，「逐条修复方向」段
    引用 items（与 _proposal_md/_spec_md/_tasks_md 同口径）。

    注：code-review item 457092d12994 称本函数 items 未使用——经复核为误报，
    下方循环实际使用 items 渲染逐条修复方向，故保持签名不变。
    """
    lines = [
        f"# Design: {name}",
        "",
        "## Context",
        "",
        "由 code-review 台账选中问题机械生成的修复 SPEC。",
        "",
        "## Decisions",
        "",
        "- 逐条修复选中问题，目标文件见 Deliverables 声明。",
        "",
        "## 逐条修复方向",
        "",
    ]
    for it in items:
        # file/line 经 _one_line 折叠：同 _proposal_md/_spec_md/_tasks_md
        # 口径，防多行脏值顶破 `###` 标题行
        # （code-review item b66daebf15f0 / 0c453d90ccfa）。
        lines.append(f"### `{_one_line(it.get('file'))}:{_one_line(it.get('line'))}` — {_one_line(it.get('title'))}")
        lines.append("")
        lines.extend(_problem_lines(it))
    return "\n".join(lines)


def _tasks_md(name: str, items: List[dict]) -> str:
    lines = [
        f"# Tasks: {name}",
        "",
        "## Deliverables",
        "",
        "```yaml",
    ]
    for path in _unique_deliverable_paths(items):
        # file 与 title 同属 agent 产出不受控输入（upsert 仅 str() 入库）：
        # 含换行会把 deliverables yaml 块解析顶破（lint 整批失败，fail-closed
        # 可观测）。_one_line 折叠后再内插（code-review item 44975cdf30fb，
        # 与 1347190ca3c6 的 title 折叠同向防御）。
        lines.append(f"- path: {_one_line(path)}")
        lines.append("  kind: modify")
    lines += [
        "```",
        "",
        "## 1. 修复审查问题",
        "",
    ]
    for idx, it in enumerate(items, start=1):
        # 行首形态 MUST 保持 `- [ ] <编号>. <短标题>`：parse_tasks_md 的
        # `^- \[(x| )\] (\d+\.\d+[a-z]?)` 与产物归属 lint 都只认行首，
        # 破坏它等于任务清单在进度跟踪里静默消失（tasks.md 分组格式漂移事故）。
        # 完整内容一律以缩进子项挂在任务行下（缩进后不匹配 `^- \[`，也不
        # 参与归属校验）。
        # file/line 同经 _one_line 折叠：换行会使任务行第二行起沦为裸文本、
        # file:line 归属校验错位（44975cdf30fb）；与上方 deliverables path
        # 同口径折叠，两处引用保持一致。
        # 编号口径：组号固定 1、组内按条目序递增（1.1、1.2、…），符合常规
        # 「组.序」编号语义（code-review item f89dffefe985）。
        lines.append(
            f"- [ ] 1.{idx} {_one_line(it.get('title'))}"
            f" — {_one_line(it.get('file'))}:{_one_line(it.get('line'))}"
        )
        lines.append("")
        lines.extend(_problem_lines(it))
    lines.append("")
    return "\n".join(lines)


def _lint_draft(draft_dir_: Path, project_root) -> List[str]:
    """对草稿目录执行与 daemon 晋升同源的 lint 预检（薄委托 evolution.lint_draft）。

    唯一实现在 ``core.evolution.lint_draft``（sys.path 注入 + 两级失败语义：
    lint 函数自身异常 fail-open、``core.deliverables`` 导入失败显式上抛），
    本函数仅转发，防两套实现漂移（code-review item 2beb5528e1b9）。函数内
    延迟导入同 fenixd.py 既有口径；fail-open WARNING 的日志前缀随唯一实现
    落 ``fenixd.evolution`` 通道。
    """
    from core.evolution import lint_draft

    return lint_draft(draft_dir_, project_root)


def _git_commit(project_root, spec_name: str) -> Tuple[bool, str]:
    """仅提交目标 spec 目录（薄委托 evolution._git_commit 唯一实现）。

    add 与 commit 均以 ``spec/changes/<name>`` 同一 pathspec 限定（MUST NOT
    ``git add -A`` / ``git add .``），返回 ``(ok, error)``、error 前缀区分
    add / commit 阶段——语义详见唯一实现 docstring（code-review item
    2beb5528e1b9，单点演进防再漂移）。函数内延迟导入同 fenixd.py 既有口径。
    """
    from core.evolution import _git_commit as _evolution_git_commit

    return _evolution_git_commit(project_root, spec_name)
