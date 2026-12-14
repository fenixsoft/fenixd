"""core.dashboard.data.spec_archive — SPEC 归档/软删除（spec_archive 组）。

refactor-dashboard-data-module D3 分组：本模块承载 SPEC 归档职责域。
软删除、归档、归档检查、state_machine 交互。
"""

import shutil
import time
from pathlib import Path

# 跨组引用（D4：叶子→中枢，直接导入无环——spec_archive 不被中枢反向 import）
from core.timelib import now_local
from core.archive_commit import commit_archive_move

# state 组（叶子组已搬移，直接导入无环）
from .state import parse_state, parse_archived_state

# spec_docs 组（叶子组，模块级仅标准库 import，直接导入无环）：软删除/归档
# 入口的 spec 名防穿越白名单（code-review item 8d9727c5ef7a），与读侧
# resolve_spec_dir/get_spec_doc/parse_tasks 同一单源
from .spec_docs import validated_spec_name

# 共享日志兜底出口（e57bb78b236c：_archive_log 与 runs.py _retention_log 同款逻辑单源）
from ._logutil import fallback_log

# 删除先停后删的等待总上限（add-freeze-stop-inflight-agents 5.3：admin_actions
# 与 spec_archive 共用同一常量；顶层导入使测试可 patch 覆盖窗口时长）
from .admin_actions import SPEC_DELETE_STOP_WAIT_TOTAL_SECONDS  # noqa: F401

# SPEC 终态口径单源（code-review item 6569c5ad7aa8）：archive_spec 的防御性
# 终态校验、backfill_archived_entries 的孤儿判定、auto_archive_check 的阈值
# 统计三处共用，避免内联 ("done", "pushed") 多处漂移。
_TERMINAL_STATUSES = ("done", "pushed")


def _rewrite_knowledge_sources(project_root, spec_name: str, archive_path) -> list:
    """归档溯源改写 pass（move-distill-trigger-to-push 3.2，本模块三调用点共用）。

    目录移动成功后、归档提交前调用：把 ``spec/knowledge/`` 全页中该 SPEC 的
    ``spec/changes/<名>`` 溯源引用批量改写为当次实际归档目录（实现单源在
    ``core.knowledge.rewrite_source_links_to_archive``，本壳层只做延迟导入与
    fail-open——软删除命名 ``<名>-<Unix秒>`` 同样按实际归档目录名注入）。
    改写异常只留痕不阻塞归档：返回空清单，归档照常（此时知识页出现死链，由
    knowledge audit 链接门在下一轮审计兜底暴露）。延迟导入保持与 runs 清理
    等环节同口径。
    """
    try:
        from core.knowledge import rewrite_source_links_to_archive

        return rewrite_source_links_to_archive(
            project_root, spec_name, Path(archive_path).name
        )
    except Exception as e:  # noqa: BLE001 — 改写失败不阻塞归档（fail-open）
        fallback_log(
            None,
            "warning",
            f"[fenix] archive: 知识页溯源改写失败（spec={spec_name}，"
            f"归档照常）: {type(e).__name__}: {e}",
        )
        # 改写 pass 中途失败时原异常携带 partial 属性 = 抛出前已成功改写落盘
        # 的页面清单（core.knowledge.rewrite_source_links_to_archive）：并入
        # 返回清单随归档同一提交入库，否则已落盘改写页滞留为主树散件 WIP
        # （与 bin/fenix_archive.py 调用侧同口径，告警留痕语义不变）。
        partial = getattr(e, "partial", None)
        if partial:
            return list(partial)
        return []

# 孤儿接管（R3）滞留阈值（evo-spec-changes-archive-drain R2/R3 共用判据；
# remove-aged-spec-archive：R2 终态时效归档已移除，本阈值现仅 R3 孤儿接管
# 使用）：目录 mtime 滞留 ≥ 3 天（72 小时）才满足归档判据；时间基准统一为
# 目录 mtime（目录 mtime 即内容最后变更时刻；STATE `updated` 仅用于 R1
# 排序，孤儿目录无 STATE 字段）。
STALE_ARCHIVE_AGE_SECONDS = 72 * 3600

# R3 孤儿接管判据的验证报告文件名（core/verify_report.py 在验证裁决放行时
# 写盘，可作「已验证」物证；report_gate 把关）。
_VERIFICATION_REPORT_NAME = "verification-report.md"

# R4 每日滞留盘点的 24 小时去重窗口（auto_archive_check 每 300s 调用一次，
# 去重防刷屏；design 决策 5）。
_DAILY_AUDIT_INTERVAL_SECONDS = 24 * 3600

# 每日盘点去重水位（进程内单调时钟时间戳；模块级变量便于测试逐用例重置）。
# 用 time.monotonic 与 soft_delete_spec 的限时 deadline 及 quality_gates 指纹
# 缓存 TTL 同口径（code-review item 22e39ebbfdec：墙钟回拨会令 24h 去重窗口
# 拉长或提前到期）。0.0 哨兵 =「从未盘点」，恒放行首次盘点（monotonic 基准
# 不保证大于 0，不能沿用墙钟版「now-0.0 恒超窗」的隐式判断）。
_daily_audit_last_ts = 0.0

# 非终态孤儿条目告警的 24 小时去重窗口（backfill_archived_entries：与 R4
# 盘点同类的长期滞留异常信号，同口径降噪防 300s 周期重复发同一条 WARNING；
# code-review item 92609c46e652）。
_BACKFILL_ORPHAN_WARN_INTERVAL_SECONDS = 24 * 3600

# 非终态孤儿告警去重水位（进程内单调时钟，spec 名 → 上次告警时刻；模块级
# 变量便于测试逐用例重置；daemon 重启后清零=首轮即报，与 R4 水位同预期）。
_backfill_orphan_warn_ts: dict[str, float] = {}


def _rollback_nested_archive_move(
    spec_dir: Path, target: Path, moved: Path
) -> tuple[str, Path | None]:
    """TOCTOU 嵌套落位的回滚处置（soft_delete_spec/archive_spec 共用单源）。

    exists 预检与 shutil.move 之间归档目标若被并发创建为目录，move 会把源
    目录嵌套移入其内部（target/<name>/）而非独占落位。处置对齐
    bin/fenix_archive.py::archive_change 的同源逻辑：原位空闲则移回原位完成
    回滚；原位已被并发重建、回滚自身失败或回滚时二次嵌套则放弃回滚，报错
    文案带实际落点供人工核对。不改用 os.rename 独占落位——归档可能跨设备
    （rename 会 EXDEV 失败，bin/ 侧同款裁决）。

    Returns:
        (error_msg, stranded_path)：stranded_path 非 None 表示内容未能回滚至
        原位、滞留在该嵌套路径，调用方记账/展示须以它为实际落点。
    """
    # 原位探测容错（code-review item f3ad94d123a1，与 soft_delete_spec 入口/
    # 冲突预检同族口径）：is_dir() 仅吞 ENOENT/ENOTDIR，EACCES/EIO（权限
    # 收紧、挂载抖动）上抛会穿出本助手，破坏「恒返回 (error_msg,
    # stranded_path)」契约——soft_delete_spec 调用点无 try 包裹，裸异常直穿
    # 其「以返回 dict 报错」形态。按回滚失败保守处置：内容滞留 moved，
    # 报错带探测失败原因供人工核对。
    try:
        spec_dir_present = spec_dir.is_dir()
    except OSError as e:
        return (
            f"归档移动失败: {e} — 回滚原位探测失败，误移内容保留在 {moved}，"
            "请手工核对处置",
            moved,
        )
    if spec_dir_present:
        # 原位已被并发重建：此时移回会被 shutil.move 嵌套进重建目录内部
        # （层级二次漂移），放弃回滚，报错带实际落点供排障者直接定位。
        return (
            f"归档目标被并发创建: {target} — 原位 {spec_dir} 已被并发重建，"
            f"误移内容保留在 {moved}，请手工核对处置",
            moved,
        )
    try:
        shutil.move(str(moved), str(spec_dir))
    except OSError as e:
        # 回滚移回原位自身失败（原位被占、跨设备复制中断等）时内容仍滞留
        # 嵌套层级，报错带实际落点，与上方并发重建分支口径对齐。
        return (
            f"归档移动失败: {e} — 回滚移回原位失败，误移内容保留在 {moved}，"
            "请手工核对处置",
            moved,
        )
    # 二次 TOCTOU：回滚前 is_dir 检查与移动之间原位若被并发者重建为同名
    # 目录，shutil.move 会把内容静默嵌套移入其内部（spec_dir/<name>/）而不
    # 抛异常，报错须带实际落点（对齐 bin/ 侧同款检查）。
    nested = spec_dir / moved.name
    # 嵌套落点二次复核容错（code-review item f3ad94d123a1，与上方原位探测
    # 同族口径）：exists() 仅吞 ENOENT/ENOTDIR，EACCES/EIO 上抛同样穿出
    # 「恒返回 (error_msg, stranded_path)」契约。按回滚失败保守处置：实际
    # 落点无法确认时按滞留 moved 记账，报错带探测失败原因供人工核对。
    try:
        nested_present = nested.exists()
    except OSError as e:
        return (
            f"归档移动失败: {e} — 回滚嵌套落点探测失败，误移内容保留在 {moved}，"
            "请手工核对处置",
            moved,
        )
    if nested_present:
        return (
            f"归档目标被并发创建: {target} — 回滚时原位 {spec_dir} 已被并发"
            f"重建，误移内容嵌套保留在 {nested}，请手工核对处置",
            nested,
        )
    return (
        f"归档移动失败: 目标 {target} 在移动前一刻被并发创建（exists 预检与"
        f"移动之间的竞态窗口），内容已回滚至原位 {spec_dir}",
        None,
    )


def _close_linked_alerts(proot: Path, spec: str, result: dict,
                         channel: str = "soft-delete") -> None:
    """软删除/归档成功后的告警联动（add-spec-softdelete-alert-linkage 1.2 +
    evo-alert-disposition-closure-linkage 2.3/R5）。

    按 spec 名联动关闭 admin_alerts.json 中引用该 spec 的全部未处理告警
    （AdminStore.close_alerts_for_deleted_spec：escalation/signal 双 kind、
    排他锁内单次读改写、已 handled 条目逐位不动）——主体消失后这些告警
    失去可处置性，悬空会让告警推荐的 abandon 永久失败。

    channel 区分两通道的注记与 handled_by（关闭谓词完全一致）：
    - ``"soft-delete"``（缺省）：软删除通道，注记「已软删除」、署名
      SPEC_SOFT_DELETED_BY（既有语义不变）；
    - ``"archive"``：SPEC 归档通道（R5），注记「已归档（spec/archive/<目录>）」、
      署名 SPEC_ARCHIVED_BY——两通道注记与署名 MUST 区分，审计不得把归档
      误读为已软删除；归档通道去向取结果 dict 的 ``to``（归档目标路径，
      archive_spec 成功形态无 archived/archive_path 键，直接复用软删除分支
      会写出错误注记）。

    fail-open：告警写回失败（含 AdminStore 拒写、IO 异常）不使删除/归档
    失败、不回滚目录迁移，只把失败说明落 ``alert_link_error`` 独立字段并
    WARNING 留痕——顶层 ``error`` 是删除本体的既有失败语义键（
    ``_exec_abandon`` 据其判成功分类、删除端点据其报失败），被联动失败占用
    会把已成功的删除对两个调用方反转成失败，重造本 SPEC 要消除的状态分裂。
    关闭条数如实携带于 ``alerts_closed``（零命中为 0，零写回）。

    resolve_note 按通道与删除形态注记去向（spec.md Requirement 1 形态单源）：
    软删除目录迁移形态含归档目录名；目录缺失仅清状态形态如实注记无目录；
    归档通道含归档目录名。
    """
    if channel == "archive":
        to_path = str(result.get("to") or "")
        archive_dir = Path(to_path).name if to_path else ""
        note = (
            f"SPEC {spec} 已归档"
            + (f"（spec/archive/{archive_dir}）" if archive_dir else "")
            + "，关联告警联动关闭"
        )
    else:
        if result.get("archived"):
            note = (
                f"SPEC {spec} 已软删除"
                f"（归档至 spec/archive/{Path(result['archive_path']).name}），"
                "关联告警联动关闭"
            )
        else:
            note = f"SPEC {spec} 已软删除（无目录，仅清理状态登记），关联告警联动关闭"
    try:
        from core.admin_store import SPEC_ARCHIVED_BY, SPEC_SOFT_DELETED_BY

        # 通道→署名常量对账（导入成功即与 store 单源一致；import 失败走
        # 下方 except 的 fail-open 分支）。handled_by 首次赋值在本 try 内、
        # 不设字面量初值：except 分支不消费该值，字面量初值在两条路径上
        # 均不可达（死赋值，code-review item 5aedb738288c）。
        handled_by = (
            SPEC_ARCHIVED_BY if channel == "archive" else SPEC_SOFT_DELETED_BY
        )
        from core.admin_store import AdminStore

        result["alerts_closed"] = AdminStore(proot).close_alerts_for_deleted_spec(
            spec, note, handled_by=handled_by
        )
    except Exception as e:  # noqa: BLE001 — 联动失败不阻断删除本体（fail-open）
        result["alerts_closed"] = 0
        result["alert_link_error"] = f"告警联动关闭失败: {type(e).__name__}: {e}"
        _archive_log(
            None,
            "warning",
            f"告警联动关闭失败（删除/归档本体不受影响，spec={spec}）: "
            f"{type(e).__name__}: {e}",
        )


def soft_delete_spec(project_root, spec: str, stop_callback=None) -> dict:
    """软删除 SPEC：STATE.md 移除条目 + spec/changes/<name>/ 移入 archive。

    两步任一失败则尽量回滚以保持两端数据一致（第 1 步移动目录失败时 STATE.md
    尚未改动、天然一致；第 2 步剔除 STATE 失败时尽力把已归档目录移回原位），
    由调用方依据返回码处理：
    - 活跃 STATE.md 与归档清单均不含该 spec → {found: False}（幂等，
      不发任何文件操作；add-archive-state-migration D6：found 判定含清单）
    - 运行中保护：扫描 ``.fenix/runs/*.jsonl`` 顶层（活跃目录），用末行
      非终态判定在跑（终态口径 = ``RUN_TERMINAL_EVENT_TYPES`` 并集，含
      frozen-terminated，不复用 ``classify_run``：superseded 不在终态集合内）。
      归属全等匹配（``run_spec_part(p.stem) == spec``）。
      - 有在跑 + stop_callback 为 None → {running: True}（回退既有 409
        拒绝语义，保持既有单测零改动）。
      - 有在跑 + stop_callback 非 None → 调用停止回调并有界等待终态
        （每 run 宽限 10s + 总上限 SPEC_DELETE_STOP_WAIT_TOTAL_SECONDS）；
        超时 → {ok: False, running: True, pending: [...]}（不改 STATE/
        目录）；全部终止 → 继续正常删除。
    - 正常：remove_spec 原子剔除条目；目录若存在则 shutil.move 到
      spec/archive/<name>-<Unix秒>/；目录缺失仅清状态（幂等）。
    - 目录移动失败（OSError，含目录存在性探测失败，code-review item
      a39b3f02d484）：返回含 ``error``（``归档移动失败: ...``）的
      失败 dict（不裸抛异常）；STATE.md 尚未改动、目录留在原位。
    - STATE 剔除失败（OSError 或其他异常）：重读活跃 STATE 确认条目仍在册时
      尽力把已归档目录移回 ``spec/changes/<name>`` 并返回含 ``error`` 的失败
      dict（不裸抛异常）；条目已删成功、或已在等待窗口被并发迁出（复核确认
      不在册）而仅清单小节移除失败时目录保持在 archive（与已删条目自洽，
      重试可完成清单清理），不回滚。回滚亦失败时
      ``archived``/``archive_path`` 保留滞留位置并写入 ``error``。
    - 归档同名冲突（极小概率）：在名字追加微秒后缀重试，直至成功。
    - 预检与移动之间目标被并发创建（TOCTOU，code-review item 48f255c71094）：
      内容回滚至原位并按 ``归档移动失败`` 失败形态返回（STATE.md 未改动）；
      无法回滚时 ``error`` 带实际落点留人工核对，``archived``/``archive_path``
      恒为 False/None（不作为有效归档入库）。

    Returns:
        {"found", "running", "archived": bool, "archive_path": str|null,
         "error": str|null, "pending": list|null, "stopped": int|null}
        仅 ``archived=True`` 的路径（成功 / 部分完成）附加：
        ``committed``（bool，归档自动提交是否成功）；提交失败时另有
        ``commit_warning``（str，告警文案，无告警不带该键）。
        成功路径（``error`` 为 None）与部分完成态（``error`` 非 None 且
        spec 已不在活跃 STATE——STATE 条目已删成功（仅清单小节移除失败），
        或条目在等待窗口已被并发迁出（复核确认不在册），关联告警同样失去
        可处置主体，code-review item 01b857cd4ccb / 3e19492ef628）另附
        告警联动结果（add-spec-softdelete-alert-linkage 1.2，fail-open）：
        ``alerts_closed``（int，联动关闭的未处理告警条数，零命中为 0）；
        联动写回失败时另有 ``alert_link_error``（str，失败说明）——独立字段，
        不占用顶层 ``error``（该键是删除本体既有失败语义键，联动失败不参与
        abandon 执行器的成功分类）。
    """
    # ── 阶段结构总览（code-review item 6c0e162da277，拆分方向注记）──
    # 本函数体量较大、返回 dict 形态多处（含 {found: False} 早退等，具体
    # 行数不注记以防与代码规模再漂移，code-review item eb50dc81f86b），
    # 七个阶段顺序内联：
    #   ① 预检：名字白名单 + found 判定（含归档清单），非法/未注册名幂等
    #      {found: False}，零文件操作
    #   ② 运行中保护：在跑扫描 + stop_callback 有界等待（失败形态含
    #      running/pending/stopped 三键，超时复查一轮防边界竞态）
    #   ③ 目录迁移：shutil.move → spec/archive/<名>-<Unix秒>/（OSError 与
    #      TOCTOU 嵌套落位各按「归档移动失败」形态返回，STATE 未改动）
    #   ④ 状态清理：remove_spec + 清单小节移除；异常时重读活跃 STATE 确认
    #      条目仍在册才回滚目录（条目已删/已并发迁出的部分完成态不回滚、
    #      保持滞留 archive）
    #   ⑤ 归档自动提交：_commit_archived 单源（成功与部分完成态共用，fail-open）
    #   ⑥ 告警联动：_close_linked_alerts（fail-open，成功与 STATE 条目已删
    #      的部分完成态接入）
    # 后续重构方向：按「运行保护 / 目录迁移 / 状态清理 / 收尾联动」抽阶段
    # 助手，返回 dict 集中一处构造（stopped/alerts_closed/alert_link_error
    # 等附加键最易在各分支遗漏），与既有 _rollback_nested_archive_move /
    # _commit_archived 单源化口径一致；拆分前不得改变任一返回形态的键集合。
    from core.agent_runner.liveness import AGENT_TERMINATE_GRACE_SECONDS
    # SPEC_DELETE_STOP_WAIT_TOTAL_SECONDS 已在模块顶层导入（测试可 patch 覆盖）
    from .admin_actions import (
        RUN_SCAN_INTERRUPTED_SENTINEL,
        running_run_ids_for_spec,
    )
    proot = Path(project_root)
    # 防穿越（code-review item 8d9727c5ef7a）：spec 名拼进 spec/changes/<spec>
    # 与 spec/archive/<spec>-<Unix秒>（下方 shutil.move）前先过 kebab-case
    # 白名单——手工编辑的 STATE.md/归档清单若含 ``../`` 形态小节名，归档移动
    # 会把目录落到仓库布局之外。与读侧 resolve_spec_dir/parse_tasks（item
    # 91ba50839948）同口径；非法名按本函数既有「未找到」形态返回（幂等，
    # 不发任何文件操作，调用方 404 / spec not found 语义不变）
    if validated_spec_name(spec) is None:
        return {"found": False}
    # 初始在跑计数（stopped 字段：有在跑 agent 时记录回调前计数，无在跑为 None）
    initial_running_count = 0
    specs = parse_state(proot)
    # found 判定含清单（add-archive-state-migration D6）：条目已迁出（仅清单
    # 有）的已归档 SPEC 同样可软删除；仅清单态的清理动作 = 移除清单小节
    # （此时 spec/changes/ 活跃目录已不存在，下方 spec_dir.is_dir() 分支不
    # 触发，无任何目录动作）。
    # spec/archive/ 下的既有归档目录有意保留，非「归档目录移除」（code-review
    # item f993dbe11c02：原注释与实现不符，实现自始无该动作）：软删除只清
    # 活跃登记面（STATE 条目 + 清单小节），归档内容按软删除墓碑语义留在
    # 归档区，供 resolve_spec_dir 归档回退 / archive_dir_map 标题映射 /
    # 交付计数与知识页溯源链接继续消费（与 docstring「目录缺失仅清状态
    # （幂等）」同口径）。
    in_manifest = spec in parse_archived_state(proot)
    if spec not in specs and not in_manifest:
        return {"found": False}

    # ── 运行中保护：末行非终态判定（add-freeze-stop-inflight-agents 4.1/4.2）──
    # 扫描 .fenix/runs/*.jsonl 顶层（活跃目录），用 run_spec_part 全等归属
    # + 末行非终态判定在跑。末行终态 = RUN_TERMINAL_EVENT_TYPES（含本 SPEC
    # 新增的 frozen-terminated），superseded 不在该集合内（原地重试弃置，
    # 其后还有新 attempt 在跑）——classify_run 误判 superseded 为终态会把
    # 活跃 run 当已终态，让删除在 run 仍可能写盘时移走目录。
    running_ids: list = running_run_ids_for_spec(proot, spec)

    if running_ids:
        if stop_callback is None:
            # 回退既有 409 拒绝语义（保持既有单测零改动）
            return {
                "found": True,
                "running": True,
                "archived": False,
                "archive_path": None,
                "error": "spec 有进行中的运行",
                "pending": None,
                "stopped": None,
            }
        # 哨兵甄别（code-review item 8a4860e16442）：runs 目录扫描中断时
        # running_run_ids_for_spec 返回 RUN_SCAN_INTERRUPTED_SENTINEL 单元素
        # 保守哨兵列表，哨兵不是真实 run 产物 stem——不得作为 run_id 传给
        # stop_callback（对不存在的 run 徒劳终止），也不得进入 pending 外显
        # 或「N 个 run」计数文案。哨兵在场仍按「未知即有在跑」保守不删除：
        # 下方等待循环对哨兵恒判非空、只会走到超时专用文案，不放行删除。
        # 哨兵在场且无真实 run 时跳过回调（无可终止对象），等待循环照常有界
        # 重扫：扫描恢复且确认无在跑 → 放行删除；扫描持续失败 → 走超时分支
        # 的「扫描失败无法确认」专用文案，保守不删除（既有 fail-closed 不变）
        real_running_ids: list = [
            rid for rid in running_ids if rid != RUN_SCAN_INTERRUPTED_SENTINEL
        ]
        initial_running_count = len(real_running_ids)
        if real_running_ids:
            # 有真实在跑 agent → 经回调请求停止，有界等待终态
            try:
                stop_callback(real_running_ids)
            except Exception as e:
                return {
                    "found": True,
                    "running": True,
                    "archived": False,
                    "archive_path": None,
                    "error": f"停止回调执行失败: {e}",
                    "pending": real_running_ids,
                    "stopped": 0,
                }
        # 有界等待：每 AGENT_TERMINATE_GRACE_SECONDS 轮询一次，总上限。
        # 在跑判定每轮复用 running_run_ids_for_spec（code-review item
        # 4b5e9fa50b3a：与初始判定单源同口径，不内联重写末行终态判定；
        # OSError 容错也由该助手内部承担）
        # 有界等待 deadline 用单调时钟（code-review item d19c607f08ef）：
        # 墙钟可能因 NTP 校时/手工设置回拨，deadline 相对变远会按回拨幅度
        # 拉长请求阻塞窗口；time.monotonic 不受跳变影响，与本仓库其他限时
        # 逻辑（quality_gates 指纹缓存 TTL）同口径
        deadline = time.monotonic() + SPEC_DELETE_STOP_WAIT_TOTAL_SECONDS
        while time.monotonic() < deadline:
            still_running: list = running_run_ids_for_spec(proot, spec)
            if not still_running:
                running_ids = []
                break
            running_ids = still_running
            # sleep 前钳制 remaining（code-review item 02f76ca4add6）：上一轮
            # 扫描 runs 目录可能耗时越过 deadline，time.sleep(负值) 抛
            # ValueError 会破坏本函数「以返回 dict 报错、不裸抛异常」契约
            remaining = deadline - time.monotonic()
            if remaining > 0:
                time.sleep(min(AGENT_TERMINATE_GRACE_SECONDS, remaining))
        if running_ids:
            # 循环是「检查→sleep」结构，deadline 到期退出时 running_ids 还是
            # 上一轮快照（code-review item ad478fc32a9f）：run 可能在最后一
            # 次 sleep 期间全部终止，退出后复查一次，仍非空才判超时
            running_ids = running_run_ids_for_spec(proot, spec)
        if running_ids:
            # 超时仍有 run 未终止 → 返回失败，不改 STATE/目录
            # 超时形态同样先剔哨兵（code-review item 8a4860e16442）：pending
            # 不外显哨兵字符串、stopped 差值不把哨兵当真实 run；哨兵在场时
            # error 改用「扫描失败无法确认在跑状态」专用语义（等待窗口内扫描
            # 始终未恢复，无法证明无在跑），混有真实 run 时附已知计数。
            timeout_scan_interrupted = (
                RUN_SCAN_INTERRUPTED_SENTINEL in running_ids
            )
            real_pending: list = [
                rid for rid in running_ids if rid != RUN_SCAN_INTERRUPTED_SENTINEL
            ]
            if timeout_scan_interrupted:
                timeout_error = "runs 目录扫描失败，无法确认在跑状态，保守不删除"
                if real_pending:
                    timeout_error += f"（已知仍有 {len(real_pending)} 个 run 未终止）"
            else:
                timeout_error = f"等待超时仍有 {len(running_ids)} 个 run 未终止"
            return {
                "found": True,
                "running": True,
                "archived": False,
                "archive_path": None,
                "error": timeout_error,
                "pending": real_pending,
                # 已终止计数 = 回调前在跑数 - 复查后仍未终止数（code-review
                # item d09db0e81f6a：硬编码 0 与「已停止计数」语义不符）
                # 复查是全量重扫，等待窗口内新派发的 run 可能混入，钳 0
                # 防止负值（code-review item c1a66669c252）
                "stopped": max(0, initial_running_count - len(real_pending)),
            }
        # 全部已终止，继续正常删除流程

    from core.state_machine import StateMachine, project_state_logger

    # 跨进程写入者 MUST 注入真实 logger（fix-state-atomicity-and-selfheal-restart
    # 1.3/D2）：dashboard 与 daemon 是不同进程，无 logger 构造会让
    # remove_spec 的「Removed SPEC」留痕静默丢失。
    sm = StateMachine(proot / ".fenix" / "STATE.md", project_state_logger(proot))

    # 1. 先移动目录（若失败，STATE.md 尚未改动，天然一致）
    changes_root = proot / "spec" / "changes"
    spec_dir = changes_root / spec
    # archive 与 changes 平级（spec/archive/），不嵌套在 changes/ 下
    archive_root = proot / "spec" / "archive"
    archived = False
    archive_path = None
    # 入口探测容错（code-review item a39b3f02d484，与下方移动失败分支及
    # archive_spec/is_spec_archived 入口探测同族口径）：pathlib is_dir() 仅吞
    # ENOENT/ENOTDIR 等存在性 errno，EACCES/EIO（权限收紧、挂载抖动）会上抛，
    # 破坏本函数「以返回 dict 报错、不裸抛异常」契约。按既有「归档移动失败」
    # 失败形态返回：STATE.md 尚未改动、目录留在原位（不落仅清状态形态，防
    # 探测失败窗口把仍在册条目误清状态），环境恢复后重试自愈。
    try:
        spec_dir_present = spec_dir.is_dir()
    except OSError as e:
        return {
            "found": True,
            "running": False,
            "archived": False,
            "archive_path": None,
            "error": f"归档移动失败: {e}",
            "pending": None,
            "stopped": initial_running_count if initial_running_count else None,
        }
    if spec_dir_present:
        ts = int(time.time())
        base_name = f"{spec}-{ts}"
        dest = archive_root / base_name
        # 同名冲突：追加微秒后缀重试，避免 shutil.move 覆盖丢失数据。
        # 冲突预检容错（code-review item cb76b84a4c4d，与上方入口探测/下方
        # mkdir+move 容错同族口径）：exists() 仅吞 ENOENT/ENOTDIR 等存在性
        # errno，EACCES/EIO（权限收紧、挂载抖动）上抛会破坏「以返回 dict
        # 报错、不裸抛异常」契约——探测失败≠目标被占用（非 conflict 业务
        # 拒绝），按既有「归档移动失败」失败形态返回：STATE.md 尚未改动、
        # 目录留在原位，环境恢复后重试自愈。
        try:
            if dest.exists():
                micros = now_local().strftime("%f")  # SPEC-B 批④收拢（微秒唯一性后缀）
                dest = archive_root / f"{base_name}-{micros}"
                # 极端情况仍冲突，再用递增序号兜底
                n = 1
                while dest.exists():
                    dest = archive_root / f"{base_name}-{micros}-{n}"
                    n += 1
        except OSError as e:
            return {
                "found": True,
                "running": False,
                "archived": False,
                "archive_path": None,
                "error": f"归档移动失败: {e}",
                "pending": None,
                "stopped": initial_running_count if initial_running_count else None,
            }
        try:
            # mkdir 同样收进 try（code-review item 3dbdfe8302c9）：权限不足/
            # 磁盘满等 OSError 一并按「归档移动失败: ...」返回 dict，不裸抛
            archive_root.mkdir(parents=True, exist_ok=True)
            moved = Path(shutil.move(str(spec_dir), str(dest)))
        except OSError as e:
            # 比照 archive_spec（同文件）以返回码告知调用方，不裸抛 OSError：
            # STATE.md 尚未改动、目录留在原位，两端天然一致
            return {
                "found": True,
                "running": False,
                "archived": False,
                "archive_path": None,
                "error": f"归档移动失败: {e}",
                "pending": None,
                "stopped": initial_running_count if initial_running_count else None,
            }
        # 独占落位复核（code-review item 48f255c71094）：exists 探测与 move 之间
        # dest 若被并发创建为目录，shutil.move 会把 spec 目录嵌套移入其内部
        # （dest/<spec>/），archive_path 按外层 dest 记账即与实际内容错位。
        # 回滚处置单源 _rollback_nested_archive_move（对齐 bin/fenix_archive.py::
        # archive_change 同款 TOCTOU 处置，不换 os.rename：归档可能跨设备
        # EXDEV）。本步先于 STATE.md 改动，回滚/滞留后按既有「归档移动失败」
        # 失败形态返回，STATE 未改动、两端天然一致；内容滞留嵌套层时不置
        # archived/archive_path（不作为有效归档入库），实际落点在 error 中留痕。
        if moved != dest:
            error, _stranded = _rollback_nested_archive_move(spec_dir, dest, moved)
            return {
                "found": True,
                "running": False,
                "archived": False,
                "archive_path": None,
                "error": error,
                "pending": None,
                "stopped": initial_running_count if initial_running_count else None,
            }
        archived = True
        archive_path = str(dest)

    # 2. 再原子剔除 STATE.md 条目。remove_spec 契约（core/state_machine.py
    # remove_spec docstring）：删除与目录归档是两次独立系统操作，一致性由
    # 调用方负责——此处剔除失败时目录已移入 archive，MUST 尽力移回原位，
    # 否则 spec 永久卡在「STATE 有条目 + 活跃目录不存在」的不一致态
    # （archive_spec 报「活跃目录已不存在」、auto_archive_check 不再纳入，
    # 只能手工修复），并以返回码而非裸异常告知调用方。
    # 条目仅在清单（已迁出）时 remove_spec 无条目可剔（返回 False 幂等），
    # 改为移除清单小节；双源并存（迁出中间态）时两处都清。
    # in_manifest 复核（code-review item 438a77769e78）：上方快照取自
    # stop_callback 有界等待前，等待期间条目可能已被同周期的
    # backfill_archived_entries 并发迁出（STATE 条目进了清单），按陈旧快照
    # 会跳过清单小节移除，软删除以成功形态返回后归档清单残留该 spec 条目。
    # 与 f57d00940d1d 对 specs 快照的处置对齐：进入清理段前重新判定。
    in_manifest = spec in parse_archived_state(proot)
    state_entry_removed = False

    # 归档自动提交单点（code-review item 91d8bd85673d）：下方异常路径（目录
    # 滞留 archive 的部分完成）与成功路径共用同一提交样板——知识页溯源改写
    # pass + commit_archive_move + committed/commit_warning 回填——收拢到同一
    # 助手单源维护，fail-open 语义与告警字段名两条路径不漂移（对齐
    # archive_spec 的提交写法，见 core/archive_commit.py）。
    def _commit_archived(result, archive_path):
        rewritten = _rewrite_knowledge_sources(proot, spec, archive_path)
        cr = commit_archive_move(proot, spec, archive_path, extra_paths=rewritten)
        result["committed"] = cr["committed"]
        if cr["warning"]:
            result["commit_warning"] = cr["warning"]

    try:
        # 无条件调用、以 remove_spec 真实返回值驱动（code-review item
        # f57d00940d1d / 9aa62f27206d）：specs 是 stop_callback 有界等待前的
        # 快照，等待窗口内条目可能已被并发迁出（如同周期先跑的
        # backfill_archived_entries，remove_spec 幂等空转返回 False），也可能
        # 被并发重新登记进活跃 STATE（自动化/人工恢复，快照中无此名）——
        # 按陈旧快照预判跳过剔除会留下「STATE 有条目 + 活跃目录已迁入
        # archive」的不可收敛半态。remove_spec 在锁内对缺席条目幂等返回
        # False、无副作用，不得恒置 True 也不得以快照预判代替真实调用：
        # 半态提示与回滚守卫（下方 not state_entry_removed 的 in-STATE
        # 复核）均按真实返回值驱动。
        state_entry_removed = sm.remove_spec(spec)
        if in_manifest:
            # 清单小节移除在 .STATE.md.lock 的 flock 内执行（与迁出/回填的
            # 清单写入同锁，避免并发竞态，design D6）
            sm.remove_archived_entry(spec)
    # 非 OSError 异常（STATE.md 解析/flock 等环节，异常面同 auto_archive_check
    # 兜底注释的确认）同样不能裸抛：目录此时可能已移入 archive，STATE 条目
    # 未删成功时尽力回滚目录，再以结构化 error dict 告知调用方（code-review
    # item f9e4288dd75f）
    except Exception as e:
        rollback_err = None
        # 回滚守卫不按陈旧的 state_entry_removed 单独裁决（code-review item
        # 3e19492ef628）：该布尔为 False 有两种形态——条目确实仍在册（应回滚），
        # 以及条目在 stop_callback 有界等待期间已被并发迁出、remove_spec 对
        # 缺席条目幂等空转返回 False（不应回滚）。与本函数 in_manifest 复核、
        # remove_spec 真实返回值消费对同一竞态的既有 per-candidate 复查风格
        # 对齐，回滚前重读一次活跃 STATE 判定条目是否真的仍在册。
        state_present = None  # None = 复核读取失败：保守维持现状不回滚
        if not state_entry_removed:
            try:
                state_present = spec in parse_state(proot)
            except Exception:
                state_present = None
        # 仅在 STATE 条目确实仍在册时回滚目录（code-review item f7777b34d0fc）：
        # remove_spec 已成功（或条目已被并发迁出）而清单小节移除失败时，把
        # 目录移回活跃区会卡进「STATE 无条目 + 目录在 changes/ + 清单小节
        # 残留」的不可收敛半态（引擎按 STATE 派发不触及该 spec，
        # auto_archive_check/backfill 只遍历 parse_state 收敛不了，
        # is_spec_archived 因活跃目录存在判 False）；目录留在 archive 与已删
        # 条目、清单旧条目的可见性口径自洽，重试即可完成清单清理。
        if archived and state_present:
            # 回滚次序与 _rollback_nested_archive_move 单源对齐（code-review
            # item 479ff3e0c0c5）：先检原位是否已被并发重建再移动，消除与本
            # 助手「先检再动 / 先动再检」两种次序并存。原位在册时移回会被
            # shutil.move 嵌套进重建目录内部（层级二次漂移），与助手版同款
            # 裁决放弃移动：归档目录保留在 archive 原位（archive_path 不变，
            # archived 保持 True 仍按滞留归档入库），按回滚失败记账带落点
            # 供人工核对。不直接复用助手本身：本路径的 error 文案契约
            # （「移除 STATE.md 条目失败…；归档目录回滚失败（滞留于…）」）
            # 与 archived/archive_path 记账形式有别，仅对齐处置次序。
            # 原位探测容错（code-review item 618a5c96f3c6，与本函数入口/
            # 冲突预检同族口径）：is_dir() 仅吞 ENOENT/ENOTDIR，EACCES/EIO
            # （权限收紧、挂载抖动）上抛会穿出本 except 处理器，破坏本函数
            # 「以返回 dict 报错、不裸抛异常」契约。探测失败按回滚放弃保守
            # 处置：归档目录保留滞留 archive（archived=True 记账带落点），
            # 与下方并发重建分支同形态，环境恢复后重试自愈。
            spec_dir_present = None  # None = 原位探测失败：保守放弃回滚
            try:
                spec_dir_present = spec_dir.is_dir()
            except OSError as e:
                rollback_err = (
                    f"回滚放弃: 原位 {spec_dir} 探测失败（{e}），"
                    "归档目录保留在原归档位置（请手工核对处置）"
                )
            if spec_dir_present:
                rollback_err = (
                    f"回滚放弃: 原位 {spec_dir} 已被并发重建为目录，"
                    "归档目录保留在原归档位置（请手工核对处置）"
                )
            elif rollback_err is None:
                try:
                    shutil.move(archive_path, str(spec_dir))
                    # 回滚嵌套落位复核（code-review item 4f7878f4ef0f，与
                    # _rollback_nested_archive_move 同口径）：预检与移动之间
                    # 原位若被并发重建为目录，shutil.move 会把归档目录静默
                    # 嵌套移入其内部（spec_dir/<归档名>/）且不抛异常——按
                    # 回滚失败记账并带实际落点（docstring「回滚亦失败时
                    # archived/archive_path 保留滞留位置并写入 error」），
                    # 不按回滚成功清账。
                    nested = spec_dir / Path(archive_path).name
                    if nested.exists():
                        rollback_err = (
                            "回滚移回原位时原位已被并发重建，归档目录嵌套滞留"
                            "（请手工核对处置）"
                        )
                        archive_path = str(nested)
                    else:
                        archived = False
                        archive_path = None
                except Exception as re_:
                    rollback_err = str(re_)
        error = f"移除 STATE.md 条目失败: {e}"
        if state_entry_removed and in_manifest:
            # 双源两步非原子的部分完成事实：STATE 条目已删而清单小节残留、
            # 第一步不可回滚，error 明示半态并给出重试自愈路径
            # （code-review item e7d9f9c7e861）
            error += "；STATE.md 条目已删除但归档清单小节未移除，可重试以完成清理"
        if rollback_err is not None:
            error += f"；归档目录回滚失败（滞留于 {archive_path}）: {rollback_err}"
        result = {
            "found": True,
            "running": False,
            "archived": archived,
            "archive_path": archive_path,
            "error": error,
            "pending": None,
            "stopped": initial_running_count if initial_running_count else None,
        }
        # 归档自动提交（code-review item db68f681c1d0）：目录滞留 archive 的部分
        # 完成路径（回滚失败 / STATE 条目已删而清单小节移除失败）同样入库——
        # 错误文案引导的重试只补 STATE/清单清理，届时 spec_dir 已不在 changes/
        # （archived=False），成功路径的 if archived 分支不再触发，首次移动产生
        # 的归档目录将永久未入库。fail-open：提交失败仅追加告警字段，不吞原
        # 错误信息（对齐成功路径与 archive_spec 的提交写法）。
        if archived:
            _commit_archived(result, archive_path)
        # 联动关闭关联告警（code-review item 01b857cd4ccb / 3e19492ef628）：
        # spec 已不在活跃 STATE 的失败路径均接入——STATE 条目已删成功
        # （state_entry_removed=True，仅清单小节移除失败）的部分完成态，以及
        # 条目在 stop_callback 有界等待期间已被并发迁出（state_entry_removed
        # 为 False 但复核确认不在册）的形态，关联告警同样失去可处置主体——
        # 与成功路径同一判据接入联动，悬空告警不再依赖用户按 error 文案重试
        # 成功才收口（backfill 只扫活跃 STATE，也收敛不了该形态）。仅条目经
        # 复核确认仍在册（或复核读取失败）的失败路径维持既有「不提前误关」
        # 判据。fail-open 语义与 alerts_closed/alert_link_error 独立字段契约
        # 与成功路径一致（领域页 admin-ops/spec-softdelete-alert-linkage）。
        if state_entry_removed or state_present is False:
            _close_linked_alerts(proot, spec, result)
        return result
    result = {
        "found": True,
        "running": False,
        "archived": archived,
        "archive_path": archive_path,
        "error": None,
        "pending": None,
        # 有在跑 agent 时登记已停止计数（initial_running_count 在回调前记录，
        # 等待循环把 running_ids 置空后仍可引用）；无在跑时为 None
        "stopped": initial_running_count if initial_running_count else None,
    }
    # 归档自动提交：目录确实移动成功才提交（fail-open，见 core/archive_commit.py）。
    # 提交前先做知识页溯源改写 pass（move-distill-trigger-to-push 3.2），改写
    # 文件与归档两侧并入同一 [fenix] archive: 提交。
    if archived:
        _commit_archived(result, archive_path)
    # 联动关闭关联告警（add-spec-softdelete-alert-linkage 1.2，fail-open）：
    # 成功路径接入；STATE 条目已删成功的部分完成态（上方 except 分支，
    # code-review item 01b857cd4ccb）同判据接入。其余失败路径（running/
    # 移动失败/STATE 剔除失败且条目仍在册）spec 本体仍在册，告警仍可处置，
    # 联动会提前误关。
    _close_linked_alerts(proot, spec, result)
    return result


def is_spec_archived(
    project_root, spec_name: str, state_entries: dict | None = None,
    archived_entries: dict | None = None,
) -> bool:
    """归档判定：活跃目录 `spec/changes/<name>/` 不存在，且活跃 STATE.md 或
    归档清单 `.fenix/STATE.archive.md` 有该条目（双源合取，D4）。

    state_entries / archived_entries: 调用方已解析的活跃 STATE.md / 归档清单
    快照（与 project_summary(specs=...) 同模式，SummaryIndex 重建链透传；
    code-review item c5e751f5a595——重建期逐 spec 全量重解析双 STATE 文件是
    O(N) 放大）。缺省 None 时内部自行解析，行为与原先一致；任一侧缺省仅
    该侧回退自解析，两侧快照均须各自完整（活跃侧/清单侧，不收合并快照）。

    D1：归档可见性以活跃目录存在性为准——不检测 archive/ 下具体路径
    形态（删除路径命名 `<name>-<Unix秒>` 不同、手动移动命名不可控），也不写
    STATE.md 标志。三条归档路径（界面 API / CLI skill / 手动 mv）产出相同可见性。
    条目已迁出（仅清单有，add-archive-state-migration 3.1）仍判已归档；
    双源均无该条目（从未创建/已软删除/名字拼错）返回 False 而非 True——
    合取校验防未注册名误判已归档（fix 3505adf6b20e）。
    """
    # 防穿越白名单（code-review item 2b27e89684ae）：spec_name 拼进
    # spec/changes/<name> 前先过 kebab-case 白名单，与同模块写侧
    # soft_delete_spec/archive_spec 及读侧 resolve_spec_dir 单源同口径。
    # 本函数只读（stat 与集合成员判断）无完整性风险，非法名按既有「未归档」
    # 形态返回 False——``../`` 形态条目名不应落到白名单外路径上做归档判定
    if validated_spec_name(spec_name) is None:
        return False
    # 先查目录：未归档 spec 短路返回 False，不额外读 STATE.md（性能敏感路径，
    # /api/specs 对全部 spec 逐个调用）；目录缺席再合取双源条目校验。
    # 探测容错（code-review item 7589045ec4a9，与 get_runs /
    # runs_retention_check 入口探测同族口径）：is_dir() 仅吞 ENOENT/ENOTDIR
    # 等存在性 errno，EACCES/EIO（权限收紧、挂载抖动）会上抛并沿 spec_summary
    # （summary.py 调用点无 try）穿透成 /api/specs 500。探测失败按既有
    # 「未归档」形态返回 False 降级：本函数只读，不可达不作归档判定依据，
    # 环境恢复后下轮自愈（对齐上方白名单非法名同样返回 False 的形态；不落
    # 下方双源条目校验，防活跃条目在探测失败窗口被误判已归档）。
    try:
        active = (Path(project_root) / "spec" / "changes" / spec_name).is_dir()
    except OSError:
        return False
    if active:
        return False
    if state_entries is None:
        state_entries = parse_state(project_root)
    if spec_name in state_entries:
        return True
    if archived_entries is None:
        archived_entries = parse_archived_state(project_root)
    return spec_name in archived_entries


def archive_spec(
    project_root, spec_name: str, archived_by: str = "ui",
    allow_unregistered: bool = False,
    state_entries: dict | None = None,
) -> dict:
    """归档 SPEC：把 `spec/changes/<name>/` 移到 `spec/archive/YYYY-MM-DD-<name>/`。

    命名约束（code-review item 23f0e3650197，既有契约非缺陷）：目标名取
    ``date.today()`` 本地日期、无唯一性后缀——同一天对同名 spec 再次归档
    直接落 ``conflict``（由调用方改名/改日解决，原目录不会被覆盖）；跨时区
    迁移历史归档或日界附近的自动归档可能因本地日期口径出现「同 spec 同日期」
    形态，调用方按既定 conflict 语义预期即可。与软删除通道 ``soft_delete_spec``
    的 ``<名>-<Unix秒>`` 命名（天然唯一）不同属有意设计：归档目录名前缀即
    通道指纹（知识页 admin-ops/spec-softdelete-alert-linkage「归档通道目录
    命名判别」），如需幂等须先评估消费方对命名形态的依赖，不在本函数单方面
    追加后缀。

    与 `bin/fenix_archive.py::archive_change` 相同的移动逻辑与命名规则
    （D2：不 import 脚本，函数级复用核心逻辑）。归档移动成功后即迁出
    STATE.md 条目至归档清单（add-archive-state-migration D3：归档成功即迁出；
    ``archived_by`` 以本参数区分 ui/auto 两条共用路径），迁出失败降级为
    结果 dict 的 ``evict_warning`` 字段——不回滚目录移动、不改 ok 语义，
    条目留待存量回填下一轮迁出。
    终态校验在 API 层做（仅 done/pushed 可归档），本函数仍做防御性校验，
    供 daemon 自动归档（D4）与手动 API 两条路径复用同一入口。

    Args:
        project_root: 项目根目录。
        spec_name: 要归档的 SPEC 名。
        archived_by: 迁出路径溯源（缺省 ``ui``；daemon 自动归档传 ``auto``，
            孤儿接管传 ``auto-orphan``）。
        allow_unregistered: 孤儿形态入参（evo-spec-changes-archive-drain
            design 决策 6）：True 时跳过 STATE 成员查找与终态防御校验，供
            STATE.md 无条目的孤儿目录归档（R3，配 ``archived_by=auto-orphan``）。
            其余机制全部保留——防穿越白名单、TOCTOU 回滚、runs 产物清理、
            commit_archive_move 自动提交；孤儿无条目可迁出，evict 迁出环节
            跳过，不写 STATE/清单条目（不改 STATE 语义）。孤儿判据（含验证
            报告 + 滞留超期）由调用方承担（见 _archive_aged_specs）。归档
            溯源以成功结果 dict 的 ``archived_by`` 字段与调用方日志为台账
            （孤儿不落清单条目）。
        state_entries: 调用方已解析的活跃 STATE.md 快照（可选，与
            is_spec_archived 的同模式参数语义一致；code-review item
            e5dd332d4b4b——auto_archive_check 的 R1/R3 排水循环逐候选调用
            本函数，透传快照免单轮 O(N) 次重复全量重解析）。缺省 None 时
            内部自行解析，行为与原先一致。快照仅供成员查找与终态防御预检，
            归档自身的条目迁出由 evict 环节的 StateMachine 重读 STATE.md
            完成、不消费快照；同轮候选各只处理一次，透传过期快照的最坏情形
            是并发外部迁出让预检过期落到下方活跃目录缺失的
            archived_already 安全跳过路径，不产生错误判定。

    Returns:
        {"ok": bool, "found": bool, "from": str|null, "to": str|null, "error": str|null}
        - spec 不在 STATE.md → {"ok": False, "found": False, ...}（孤儿形态
          跳过该校验）
        - 非终态 → {"ok": False, "found": True, "error": "仅终态..."}（孤儿
          形态跳过该校验）
        - 活跃目录缺失（已归档）→ {"ok": False, "found": True, "archived_already": True}
        - 目标已存在 → {"ok": False, "found": True, "conflict": True}（不覆盖；
          含预检后并发创建的竞态冲突——能回滚则回滚后报 conflict，无法回滚时
          ``to`` 为内容实际落点、error 带落点留人工核对）
        - 移动失败（OSError）→ {"ok": False, "found": True, "move_failed": True}
          （权限/磁盘等基础设施故障，code-review item d3e801b3c737）
        - 活跃目录探测失败（EACCES/EIO 等 OSError）→ 同 move_failed 标志
          （code-review item a39b3f02d484：探测失败≠已归档，按基础设施故障
          降级，不误落 archived_already 的业务拒绝语义）
        - 成功 → {"ok": True, "found": True, "from": 原路径, "to": 目标路径,
          "archived_by": <溯源值>}
          附 ``state_evicted``（迁出成功）或 ``evict_warning``（迁出失败降级）；
          孤儿形态无迁出环节，两者均不出现

        结构化标志（archived_already/conflict/move_failed）供 HTTP 层按标志
        选状态码，与 error 展示文案无耦合。
    """
    proot = Path(project_root)
    # 防穿越（code-review item 8d9727c5ef7a）：spec_name 拼进
    # spec/changes/<name> 与 spec/archive/<date>-<name>（下方 shutil.move）前
    # 先过 kebab-case 白名单，与读侧 resolve_spec_dir/get_spec_doc 同口径
    # （读侧 code-review item 91ba50839948 已确立，写侧对齐）；非法名按本函数
    # 既有「未找到」形态返回——HTTP 层 found=False → 404，daemon 自动归档路径
    # 按 error 跳过并记日志，不引入新返回形态。孤儿形态同样不豁免白名单
    # （design 决策 6：防穿越白名单保留）。
    if validated_spec_name(spec_name) is None:
        return {
            "ok": False,
            "found": False,
            "from": None,
            "to": None,
            "error": f"spec not found: {spec_name}",
        }
    # state_entries 快照（code-review item e5dd332d4b4b，与 is_spec_archived
    # 的同模式参数语义一致）：R1/R3 循环调用方透传已解析的活跃 STATE.md 快照，
    # 免单轮 O(N) 次重复全量重解析；缺省 None 时内部自解析，行为不变。快照
    # 只供下方成员查找与终态预检——归档自身的条目迁出由 evict 环节的
    # StateMachine 重读 STATE.md 完成、不消费快照。
    specs = parse_state(proot) if state_entries is None else state_entries
    if not allow_unregistered:
        if spec_name not in specs:
            return {
                "ok": False,
                "found": False,
                "from": None,
                "to": None,
                "error": f"spec not found: {spec_name}",
            }
        status = specs[spec_name].get("status")
        if status not in _TERMINAL_STATUSES:
            return {
                "ok": False,
                "found": True,
                "from": None,
                "to": None,
                "error": f"仅终态 spec（done/pushed）可归档，当前状态: {status}",
            }
    # 孤儿形态（allow_unregistered=True）：跳过上方成员查找与终态防御校验
    # （design 决策 6）——孤儿目录无 STATE 条目可查、无状态可校验，归档判据
    # 由调用方（_archive_aged_specs 的 R3 分流）承担。

    change_dir = proot / "spec" / "changes" / spec_name
    # 入口探测容错（code-review item a39b3f02d484，与 is_spec_archived /
    # backfill_archived_entries 入口探测同族口径）：pathlib is_dir() 仅吞
    # ENOENT/ENOTDIR 等存在性 errno，EACCES/EIO（权限收紧、挂载抖动）会上抛，
    # 破坏本函数「以返回 dict 报错、不裸抛异常」契约（HTTP 层与 daemon 周期
    # 任务双调用方）。探测失败≠目录已归档，按既有 move_failed 结构化标志
    # 降级（基础设施故障语义，HTTP 层据此选 500 而非误落 archived_already
    # 的 409 业务拒绝），环境恢复后重试自愈。
    try:
        change_dir_present = change_dir.is_dir()
    except OSError as e:
        return {
            "ok": False,
            "found": True,
            "from": None,
            "to": None,
            "move_failed": True,
            "error": f"归档目录探测失败: {e}",
        }
    if not change_dir_present:
        return {
            "ok": False,
            "found": True,
            "from": None,
            "to": None,
            "archived_already": True,
            "error": f"Spec '{spec_name}' 活跃目录已不存在（可能已归档）",
        }

    from datetime import date

    target = proot / "spec" / "archive" / f"{date.today().isoformat()}-{spec_name}"
    # 同名冲突预检容错（code-review item cb76b84a4c4d，与上方入口探测/下方
    # mkdir+move 容错同族口径）：exists() 仅吞 ENOENT/ENOTDIR 等存在性
    # errno，EACCES/EIO（权限收紧、挂载抖动）上抛会破坏「以返回 dict 报错、
    # 不裸抛异常」契约（HTTP 层与 daemon 周期任务双调用方）。探测失败≠目标
    # 被占用——非 conflict 业务拒绝（误落 409 会引导调用方改名重试），按既有
    # move_failed 结构化标志降级（基础设施故障语义，HTTP 层据此选 500），
    # 环境恢复后重试自愈。
    try:
        target_exists = target.exists()
    except OSError as e:
        return {
            "ok": False,
            "found": True,
            "from": str(change_dir),
            "to": str(target),
            "move_failed": True,
            "error": f"归档目标探测失败: {e}",
        }
    if target_exists:
        return {
            "ok": False,
            "found": True,
            "from": str(change_dir),
            "to": str(target),
            "conflict": True,
            "error": f"归档目标已存在: {target} — 请改名或改日再归档，原目录不会被覆盖",
        }

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        moved = Path(shutil.move(str(change_dir), str(target)))
    except OSError as e:
        # move_failed 结构化标志（code-review item d3e801b3c737）：移动失败属
        # 基础设施故障（权限/磁盘等），与 conflict（目标占用）/archived_already
        # （已归档）的业务拒绝对分——HTTP 层据此选 500 而非误落 403
        # （「非终态不可归档」）。daemon 自动归档路径只读 ok/error，附加键
        # 对既有消费方零影响。
        return {
            "ok": False,
            "found": True,
            "from": str(change_dir),
            "to": str(target),
            "move_failed": True,
            "error": f"归档移动失败: {e}",
        }
    # 独占落位复核（code-review item 48f255c71094）：exists 预检与 move 之间
    # target 若被并发创建为目录，shutil.move 会把 change 目录嵌套移入其内部
    # （target/<name>/）。回滚处置单源 _rollback_nested_archive_move（对齐
    # bin/fenix_archive.py::archive_change 同源逻辑，不换 os.rename：归档可能
    # 跨设备 EXDEV），按既有 conflict 形态返回；内容滞留嵌套层时 to 记实际
    # 落点，防止 to 记外层路径与实际内容错位。
    if moved != target:
        error, stranded = _rollback_nested_archive_move(change_dir, target, moved)
        return {
            "ok": False,
            "found": True,
            "from": str(change_dir),
            "to": str(stranded) if stranded is not None else str(target),
            "conflict": True,
            "error": error,
        }
    result = {"ok": True, "found": True, "from": str(change_dir), "to": str(moved), "error": None}
    # 归档台账溯源：archived_by 随成功结果带回（daemon 自动归档与孤儿接管的
    # 溯源单点）。孤儿形态不写 STATE/清单条目（design 决策 6），其「台账」
    # 即本字段 + 调用方 _archive_log 的 info 留痕。
    result["archived_by"] = archived_by
    # 归档联动关闭关联告警（evo-alert-disposition-closure-linkage 2.3/R5，
    # fail-open）：镜像 abandon（软删除）通道既有语义扩展到 archive 通道——
    # spec 已归档（终态迁出）后关联 escalation/signal 告警失去可处置性；
    # 归档通道写独立注记与 SPEC_ARCHIVED_BY 署名，禁复用「已软删除」文案
    # （channel 参数区分，见 _close_linked_alerts）。所有成功路径共用本入口
    # （daemon 自动归档 / 界面归档 / 孤儿接管），孤儿形态同判据接入（关联
    # 告警引用的 spec 目录已迁出，处置性同样消失）。
    _close_linked_alerts(proot, spec_name, result, channel="archive")
    # 归档成功即迁出（add-archive-state-migration D3）：目录已移入 archive/，
    # 立即把 STATE.md 条目迁出至归档清单。迁出失败降级为 evict_warning——
    # 不回滚目录移动、不改 ok 语义；条目留在 STATE.md 等待存量回填下一轮迁出。
    # 孤儿形态（allow_unregistered=True）无条目可迁出：跳过 evict 环节，
    # 不写 STATE/清单条目（design 决策 6）。
    if not allow_unregistered:
        from core.state_machine import StateMachine, project_state_logger

        try:
            sm = StateMachine(proot / ".fenix" / "STATE.md", project_state_logger(proot))
            ev = sm.evict_spec(spec_name, archived_by=archived_by)
            if ev.get("ok"):
                result["state_evicted"] = True
            else:
                result["evict_warning"] = ev.get("error")
        except Exception as e:  # noqa: BLE001 fail-open：move 已成功，迁出异常只降级为告警
            result["evict_warning"] = str(e)
    # remove-auto-run-cleanup：run 产物清理的唯一入口 = SPEC 归档。change 目录
    # 移动成功后，清理 .fenix/runs/ 中属于该 spec 的产物（fix-run-cleanup-
    # attach-spec-archive D1：顶层与 archive/ 归档副本一并删除，不再移档）。
    # 与 bin/fenix_archive.py::archive_change 同源同步——本函数是
    # daemon 自动归档（auto_archive_check）与 Dashboard 界面归档
    # （POST /api/spec-archive）共用的入口，此前漏挂此步，SPEC 归档后 run 产物
    # 永久滞留 runs 顶层（实证：138 个已归档 SPEC 中 127 个的产物仍在顶层）。
    # fail-open：runs 清理失败仅在返回 dict 追加告警字段，不阻断 change 归档主流程。
    # D8：经门面延迟解析（tests 以 patch.object(dash_data, "archive_spec_runs") 替换）
    import core.dashboard.data as _facade

    # 容错口径与上方 evict 环节一致，放宽为 Exception（code-review item
    # ae9ada1e41dd）：此刻目录已移动、STATE 条目已迁出，archive_spec_runs 抛
    # 非 OSError 一路上抛会让调用方拿到异常与半完成态，违背 fail-open 承诺。
    try:
        result["runs_archived"] = _facade.archive_spec_runs(proot / ".fenix" / "runs", spec_name)
    except Exception as e:  # noqa: BLE001 fail-open：runs 清理失败只降级为告警
        result["runs_archive_warning"] = str(e)
    # 归档自动提交：移动成功立即入库（fail-open，见 core/archive_commit.py）。
    # 提交前先做知识页溯源改写 pass（move-distill-trigger-to-push 3.2，daemon
    # R1/R3 自动归档主线经此；R2 时效归档已移除，remove-aged-spec-archive），
    # 改写文件与归档两侧并入同一提交。
    rewritten = _rewrite_knowledge_sources(proot, spec_name, moved)
    cr = commit_archive_move(proot, spec_name, moved, extra_paths=rewritten)
    result["committed"] = cr["committed"]
    if cr["warning"]:
        result["commit_warning"] = cr["warning"]
    return result


def _archive_log(logger, level: str, msg: str):
    """auto_archive_check/backfill 共用的日志出口（单源：_logutil.fallback_log）。"""
    fallback_log(logger, level, msg)


def backfill_archived_entries(project_root, logger=None) -> dict:
    """幂等存量回填（add-archive-state-migration D5）：把「已归档但条目未迁出」
    的存量条目批量迁出至归档清单。

    扫描活跃 STATE.md 中「终态 + 活跃目录 `spec/changes/<name>/` 已不存在」
    的条目，逐个 ``evict_spec(name, "backfill")``。单条失败跳过并记日志，
    不中断回填；非终态孤儿条目（活跃目录缺失的异常态）不迁出，记 WARNING
    留人工排查——按 spec 名做 24 小时进程内去重（与 R4 盘点同口径降噪，防
    300s 周期重复发同一条告警；首轮即报，daemon 重启后水位清零即首轮）。
    回填可安全重复执行——已迁出条目自然不在扫描集内。changes 根整体缺失
    /不可见（环境异常窗口）时本轮降级零计数返回、不迁出（与 R4/R3 的
    changes 根防护同口径），防终态条目整批误迁出。

    调用点挂在 ``auto_archive_check`` 的同一周期触发处（先回填后阈值归档），
    但不受 ``archive.auto_threshold`` 开关约束（阈值 0 仍回填）。

    Args:
        project_root: 项目根目录。
        logger: Logger 实例（可选；缺省 print 到 stderr）。

    Returns:
        {"scanned": int, "evicted": int, "skipped": int, "nonterminal_skipped": int}
    """
    proot = Path(project_root)
    specs = parse_state(proot)
    changes_root = proot / "spec" / "changes"
    # 环境异常守卫（code-review item bcce78167f2c，与 _scan_stale_dirs /
    # _archive_aged_specs 的 changes 根防护同口径）：根整体缺失/不可见时，
    # 下方逐条目录检查对每个条目都判 False，全部终态条目会被 evict_spec
    # 误迁出至归档清单（迁出原语只校验在册与终态，无活跃目录守卫），权限
    # /挂载恢复后形成「活跃目录在 changes/ + STATE 无条目 + 清单有条目」
    # 的无主态——引擎按 STATE 派发不再触及、is_spec_archived 因目录存在
    # 判 False，R1 排水与本回填通道均无法自愈。故根缺失 = 扫描失败，本轮
    # 降级零计数返回不迁出（STATE 仍有条目时记 WARNING，与 R3 iterdir
    # 失败告警同频次口径）；单目录缺失才属正常迁出形态。环境异常轮次跳过
    # 下方水位裁剪无碍：裁剪前置仅约束健康轮次（baa62bc38436），恢复后
    # 首个健康轮次即补裁剪。
    try:
        root_missing = not changes_root.is_dir()
    except OSError as exc:
        # 根探测失败（pathlib is_dir 只吞 ENOENT/ENOTDIR 等存在性 errno，
        # EIO/EACCES 上抛，与下方逐项探测同口径；code-review item
        # 7589045ec4a9）：不可见≠缺失，但同按扫描失败降级——本轮零计数
        # 返回不迁出，亦不落下方水位裁剪（与根缺失分支同契约，恢复后首个
        # 健康轮次补裁剪）。
        if specs:
            _archive_log(
                logger, "warning",
                f"存量回填跳过本轮: spec/changes/ 根探测失败: {exc}"
                f"（防终态条目整批误迁出，STATE 现有 {len(specs)} 条）",
            )
        return {"scanned": 0, "evicted": 0, "skipped": 0, "nonterminal_skipped": 0}
    if root_missing:
        if specs:
            _archive_log(
                logger, "warning",
                f"存量回填跳过本轮: spec/changes/ 根缺失"
                f"（防终态条目整批误迁出，STATE 现有 {len(specs)} 条）",
            )
        return {"scanned": 0, "evicted": 0, "skipped": 0, "nonterminal_skipped": 0}
    orphans = []
    for n in specs:
        try:
            missing = not (changes_root / n).is_dir()
        except OSError as exc:
            # 逐项探测失败 ≠ 目录已消失（pathlib is_dir 只吞 ENOENT/ENOTDIR
            # 等，EIO/EACCES 上抛，registry.probe_child 有同款显式 try/except）：
            # 不可达不可作迁出依据，本轮保守不计入孤儿（不迁出该条目），
            # 环境恢复后下轮重查。
            _archive_log(
                logger, "warning",
                f"存量回填跳过条目（活跃目录探测失败，本轮不迁出）: {n}: {exc}",
            )
            continue
        if missing:
            orphans.append(n)

    global _backfill_orphan_warn_ts

    # 水位只保留仍处异常态的名字：异常解除（条目迁出/活跃目录恢复）后同名
    # 再次成为孤儿属新事件，恢复首轮即报；同时防长期运行下水位无界增长。
    # 裁剪置于早退 return 之前（code-review item baa62bc38436）：零孤儿轮次
    # 同样执行裁剪——此前记录过告警水位的 spec 异常解除后，若某轮扫描恰好
    # 零孤儿，其水位条目不再滞留到未来再次出现孤儿的周期（零孤儿时
    # orphans 为空 → 水位清空）。
    _backfill_orphan_warn_ts = {
        k: v for k, v in _backfill_orphan_warn_ts.items() if k in orphans
    }
    if not orphans:
        return {"scanned": 0, "evicted": 0, "skipped": 0, "nonterminal_skipped": 0}

    from core.state_machine import StateMachine, project_state_logger

    sm = StateMachine(proot / ".fenix" / "STATE.md", project_state_logger(proot))
    evicted = skipped = nonterminal = 0
    now_mono = time.monotonic()
    for name in orphans:
        if specs[name].get("status") not in _TERMINAL_STATUSES:
            nonterminal += 1
            # 24h 去重（code-review item 92609c46e652，与 _daily_stale_audit
            # 的进程内水位做法同口径）：非终态孤儿是长期滞留的异常态，300s
            # 周期下每轮重发同一条 WARNING 会无界刷盘；窗口内静默、窗外重报，
            # 首轮（水位无记录）恒放行即报。
            last_warn = _backfill_orphan_warn_ts.get(name)
            if last_warn is None or (
                now_mono - last_warn >= _BACKFILL_ORPHAN_WARN_INTERVAL_SECONDS
            ):
                _archive_log(
                    logger,
                    "warning",
                    f"存量回填跳过非终态孤儿条目（活跃目录缺失，留人工排查）: {name}",
                )
                _backfill_orphan_warn_ts[name] = now_mono
            continue
        try:
            r = sm.evict_spec(name, archived_by="backfill")
        except Exception as e:  # noqa: BLE001 单条失败不中断回填
            skipped += 1
            _archive_log(logger, "warning", f"存量回填迁出异常，跳过: {name}: {e}")
            continue
        if r.get("ok"):
            evicted += 1
            _archive_log(logger, "info", f"存量回填迁出: {name}（archived_by=backfill）")
        else:
            skipped += 1
            _archive_log(
                logger, "warning", f"存量回填迁出未成功，跳过: {name}: {r.get('error')}"
            )
    return {
        "scanned": len(orphans),
        "evicted": evicted,
        "skipped": skipped,
        "nonterminal_skipped": nonterminal,
    }


def _archive_aged_specs(project_root, logger=None) -> dict:
    """R3 孤儿目录时效接管（remove-aged-spec-archive：原 R2/R3 共用入口收敛）。

    扫描 ``spec/changes/`` 活跃目录，把满足「STATE 无条目（孤儿）+ 目录含
    verification-report.md + 目录 mtime 滞留 ≥ 3 天（72 小时）」判据的孤儿
    目录经孤儿形态入参归档（allow_unregistered=True，archived_by=auto-orphan，
    不写 STATE/清单条目，evo-spec-changes-archive-drain design 决策 6）。
    孤儿不计入阈值水位、无其他自动清理通道，本通道是孤儿脏目录的唯一自动
    清理路径；独立于 ``archive.auto_threshold``（threshold=0 时与 R1 一并
    禁用，remove-aged-spec-archive 决策 3）。

    STATE 有条目的目录（终态或在途）不进入本通道（remove-aged-spec-archive
    决策 1）：终态归档仅由 R1 阈值排水驱动，时效驱动归档已整体移除；
    非终态活跃在途目录受 R5 保护永不归档。其余目录不动作（仅每日盘点暴露，
    见 _daily_stale_audit）。

    Args:
        project_root: 项目根目录。
        logger: Logger 实例（可选，用于记录归档动作）。

    Returns:
        {"orphan_archived": int, "orphan_skipped": int}
    """
    proot = Path(project_root)
    changes_root = proot / "spec" / "changes"
    # 根探测容错（code-review item 3d6a21a00491，与 backfill_archived_entries /
    # _scan_stale_dirs 的 changes 根防护同族口径）：is_dir() 仅吞 ENOENT/
    # ENOTDIR 等存在性 errno，EACCES/EIO（权限收紧、挂载抖动）上抛——本函数
    # 与唯一生产调用方 auto_archive_check 的 R3 调用点均无 try 包裹，异常穿出
    # 会把本轮已执行的 R1 排水结果及后续 R4 盘点整体丢弃。探测失败≠根缺失，
    # 但同按下方 iterdir 失败的扫描失败口径降级零计数返回并告警，下轮重试自愈。
    try:
        root_missing = not changes_root.is_dir()
    except OSError as e:
        _archive_log(
            logger, "warning",
            f"孤儿接管跳过本轮: spec/changes/ 根探测失败: {e}",
        )
        return {"orphan_archived": 0, "orphan_skipped": 0}
    if root_missing:
        return {"orphan_archived": 0, "orphan_skipped": 0}
    specs = parse_state(proot)
    now = time.time()
    orphan_archived = orphan_skipped = 0
    # iterdir 容错（code-review item dbfe3c826417）：changes 根权限/IO 异常
    # 按空清单降级并告警（与 spec_docs._archive_dir_entries / signature 对
    # iterdir 的既有容错口径一致）；只吞 OSError，其余异常照常上抛。
    try:
        children = sorted(changes_root.iterdir())
    except OSError as e:
        _archive_log(
            logger, "warning",
            f"孤儿接管跳过本轮: spec/changes/ 扫描失败: {e}",
        )
        return {"orphan_archived": 0, "orphan_skipped": 0}
    for child in children:
        try:
            is_dir = child.is_dir()
        except OSError:
            continue  # 目录并发消失/不可读：本轮跳过，下轮再看（与下方 stat 同口径）
        if not is_dir:
            continue
        name = child.name
        # 防穿越同口径预筛：白名单外的目录名不进入自动归档（archive_spec
        # 入口校验同样会拒，提前跳过免无谓解析与日志噪声）。
        if validated_spec_name(name) is None:
            continue
        try:
            has_report = (child / _VERIFICATION_REPORT_NAME).is_file()
            aged = (now - child.stat().st_mtime) >= STALE_ARCHIVE_AGE_SECONDS
        except OSError:
            continue  # 目录并发消失/不可读：本轮跳过，下轮再看
        if not (has_report and aged):
            continue
        if name in specs:
            # R2 已移除（remove-aged-spec-archive 决策 1）：STATE 有条目的
            # 目录不再时效归档——终态目录等 R1 阈值水位排水，非终态受 R5
            # 保护永不归档。属预期常态，静默跳过不发日志。
            continue
        # 竞态防线（code-review item 5dbb9a6d7224）：上方 specs 是函数入口
        # 单次解析快照，单轮此前已串行跑完 backfill 与 R1 排水（含多次 git
        # 提交），窗口可达分钟级；若人工在此窗口把满足判据的目录登记进
        # STATE（如手工恢复 adopting），按陈旧快照仍判孤儿并经
        # allow_unregistered=True 归档，产生「STATE 有条目 + 活跃目录不存在」
        # 的不一致态（非终态条目还会落 backfill 非终态孤儿告警循环）。故对
        # 每个即将归档的候选重查一次活跃 STATE（候选为满足 72h 判据的极少
        # 数目录，每候选一次解析成本可接受）。
        if name in parse_state(proot):
            continue
        # archive_spec 内部仅捕获 OSError；其余异常兜底转失败 dict，单条
        # 失败跳过并记日志，不中断本轮（与 R1 排水循环同口径）。specs 透传
        # 免 archive_spec 入口重复解析；「快照单轮内准确」仅对孤儿归档自身
        # 不写 STATE 成立，外部并发注册由上方每候选重查防线兜底（code-review
        # item e5dd332d4b4b、5dbb9a6d7224）。
        try:
            result = archive_spec(
                proot, name, archived_by="auto-orphan",
                allow_unregistered=True,
                state_entries=specs,
            )
        except Exception as e:  # noqa: BLE001
            result = {
                "ok": False,
                "found": True,
                "from": None,
                "to": None,
                "error": f"归档异常: {e}",
            }
        if result.get("ok"):
            orphan_archived += 1
            _archive_log(
                logger, "info",
                f"孤儿目录自动归档(auto-orphan): {name} → {result.get('to')}",
            )
        else:
            orphan_skipped += 1
            _archive_log(
                logger, "warning", f"孤儿归档跳过 {name}: {result.get('error')}"
            )
    return {
        "orphan_archived": orphan_archived,
        "orphan_skipped": orphan_skipped,
    }


def _scan_stale_dirs(proot: Path) -> dict | None:
    """R4 盘点扫描（只读）：返回终态水位与孤儿目录清单。

    口径（remove-aged-spec-archive R4，原 ①③ 单目录列示已并入水位观测）：
    - ① 终态水位观测：STATE 终态且活跃目录仍存在的目录计数与最老终态目录
      滞留天数（与 R1 阈值统计同口径，不以 verification-report.md 区分——
      R1 排水不以报告为前置，有/无报告终态在水位模型下地位等同）；
    - ② 孤儿目录：STATE 无条目的活跃目录（无条件列示，满足 R3 判据者归档
      后自然移出清单）。

    changes 根缺失/不可见（环境异常窗口，code-review item 8f11e0d6240f）、
    iterdir 失败或终态水位逐目录探测失败（权限/IO 等 OSError）时返回 None
    表示本轮扫描未完成（调用方不消耗 24h 去重水位，下一周期重试）——根缺失
    与 iterdir 失败同按扫描失败
    降级，与 backfill_archived_entries/_archive_aged_specs 的 changes 根防护
    口径一致，不把环境异常窗口记成「零滞留干净」而白白消耗去重水位。
    """
    changes_root = proot / "spec" / "changes"
    # 根探测容错（code-review item 7589045ec4a9）：is_dir() 仅吞 ENOENT/
    # ENOTDIR 等存在性 errno，EACCES/EIO（权限收紧、挂载抖动）上抛——探测
    # 失败与根缺失同按 docstring「根缺失/不可见」的扫描失败降级口径返回
    # None，调用方不消耗 24h 去重水位，下一周期重试。
    try:
        root_missing = not changes_root.is_dir()
    except OSError:
        return None
    if root_missing:
        return None
    specs = parse_state(proot)
    now = time.time()
    # 终态水位：与 R1 阈值统计同口径（终态条目 + 活跃目录仍在），逐目录
    # 读 mtime 取最老滞留；目录并发消失/不可读（OSError）时该目录不计入
    # 龄期，计数口径不受影响。
    terminal_count = 0
    oldest_age: float | None = None
    for name, entry in specs.items():
        if entry.get("status") not in _TERMINAL_STATUSES:
            continue
        spec_dir = changes_root / name
        # 逐目录探测容错（code-review item a39b3f02d484，与上方根探测/下方
        # 孤儿循环逐项探测同族口径）：is_dir() 仅吞 ENOENT/ENOTDIR 等存在性
        # errno，EACCES/EIO（权限收紧、挂载抖动）上抛会穿出本函数（调用链
        # _daily_stale_audit → auto_archive_check 均无 try），破坏「扫描失败
        # 返回 None」契约。探测失败≠已归档，与根缺失/iterdir 失败同按扫描
        # 失败降级返回 None 触发本轮跳过——静默跳过该目录会低估终态水位，
        # 可能把异常窗口记成「零滞留干净」而白白消耗 24h 去重水位；下周期
        # 重试自愈。
        try:
            dir_present = spec_dir.is_dir()
        except OSError:
            return None
        if not dir_present:
            continue  # 已归档，不计入水位
        terminal_count += 1
        try:
            age = now - spec_dir.stat().st_mtime
        except OSError:
            continue
        if oldest_age is None or age > oldest_age:
            oldest_age = age
    # 孤儿目录（②）：iterdir 容错（code-review item dbfe3c826417）与既有
    # 口径一致；只吞 OSError 并以 None 信号扫描失败，其余异常照常上抛。
    try:
        children = sorted(changes_root.iterdir())
    except OSError:
        return None
    orphans = []
    for c in children:
        try:
            is_dir = c.is_dir()
        except OSError:
            continue  # 目录并发消失/不可读：本轮跳过（与上方逐项 stat 同口径）
        if is_dir and c.name not in specs:
            orphans.append(c.name)
    return {
        "terminal_unarchived": terminal_count,
        "oldest_terminal_age_days": (
            None if oldest_age is None else round(oldest_age / 86400, 1)
        ),
        "orphans": orphans,
    }


def _daily_stale_audit(proot: Path, logger=None) -> dict:
    """R4 每日滞留盘点（24 小时去重，纯信号零动作，design 决策 5）。

    remove-aged-spec-archive：R2 时效归档移除后，「终态+报告+滞留≥72h」从
    异常形态变为预期常态（等待 R1 阈值排水），原 ①（报告+滞留单目录列示）
    ③（终态无报告单列）合并为**终态水位观测**——终态未归档计数非零时发
    一条 INFO 列示计数与最老终态目录滞留天数（不按单目录列示、不区分含/
    不含 verification-report.md，契合告警降噪偏好）；② STATE 无条目的孤儿
    目录无条件列示不变（满足 R3 判据者归档后自然移出清单）。

    24 小时内不重复发送，防 300 秒周期刷盘；不受 ``archive.auto_threshold``
    开关约束（threshold=0 时仍执行，作为滞留积压的兜底可观测）。

    Returns:
        {"fired": bool, "stale_dirs": [孤儿目录名...],
         "terminal_unarchived": int, "oldest_terminal_age_days": float|None}
        fired=False 表示本轮在 24h 去重窗口内未触发盘点，或本轮扫描失败
        未消耗去重窗口（下周期重试）。
    """
    global _daily_audit_last_ts
    idle = {"fired": False, "stale_dirs": [], "terminal_unarchived": 0,
            "oldest_terminal_age_days": None}
    now = time.monotonic()
    # 0.0 哨兵（初始值/测试重置值）=「从未盘点」，恒放行；否则按单调钟差
    # 落在 24h 去重窗口内的跳过
    if _daily_audit_last_ts > 0.0 and (
        now - _daily_audit_last_ts < _DAILY_AUDIT_INTERVAL_SECONDS
    ):
        return dict(idle)
    flagged = _scan_stale_dirs(proot)
    if flagged is None:
        # 水位推进后置（code-review item dbfe3c826417）：仅在扫描成功返回后
        # 推进 _daily_audit_last_ts——扫描失败不消耗去重窗口，下一周期重试，
        # 滞留信号不因单轮 iterdir OSError 静默丢失 24 小时。
        _archive_log(
            logger, "warning",
            "每日滞留盘点跳过: spec/changes/ 扫描失败（不消耗去重窗口）",
        )
        return dict(idle)
    _daily_audit_last_ts = now
    terminal_count = flagged["terminal_unarchived"]
    oldest_days = flagged["oldest_terminal_age_days"]
    orphans = flagged["orphans"]
    segments: list = []
    if terminal_count:
        oldest_repr = "未知" if oldest_days is None else f"{oldest_days}"
        segments.append(
            f"终态未归档 {terminal_count} 个（最老滞留 {oldest_repr} 天，"
            "等待阈值排水）"
        )
    if orphans:
        segments.append("孤儿目录: " + "、".join(orphans))
    if segments:
        _archive_log(logger, "info", "每日滞留盘点: " + "；".join(segments))
    return {
        "fired": True,
        "stale_dirs": orphans,
        "terminal_unarchived": terminal_count,
        "oldest_terminal_age_days": oldest_days,
    }


def auto_archive_check(project_root, config: dict, logger=None) -> dict:
    """daemon 周期自动归档检查（D4 + evo-spec-changes-archive-drain R1-R4）。

    主循环每 300s 调用一次，单轮内依次执行：

    1. 存量回填（先回填后归档，D5；不受 auto_threshold 开关约束）；
    2. **R1 阈值排水**：终态未归档计数 **>=** ``archive.auto_threshold`` 即
       触发（evo-spec-changes-archive-drain R1：触发由「>」改为「>=」，消除
       饱和点计数恰等于阈值时的恒不触发冻结），按 STATE.md ``updated`` 升序
       持续归档可归档条目（最久完成的先；不以 verification-report.md 为
       前置——否则无报告终态残留会让排水循环无法收敛），直至终态目录计数
       **低于**阈值。单条失败（目标已存在等）跳过并记日志、不中断循环；
       失败条目不减少计数，循环遍历全部候选、达标即止。
    3. **R3 孤儿目录接管**（_archive_aged_specs）：STATE 无条目的孤儿目录
       含验证报告且目录 mtime 滞留 ≥ 3 天 → 经孤儿形态入参归档
       （archived_by=auto-orphan，不写 STATE/清单条目）——独立于阈值，
       threshold=0 时与 R1 一并禁用（remove-aged-spec-archive 决策 3：
       auto_threshold=0 禁用 R1/R3 全部自动归档动作）。STATE 有条目的目录
       不进入该通道——R2 时效归档已移除（remove-aged-spec-archive），终态
       归档仅由步骤 2 的阈值水位驱动。
    4. **R4 每日滞留盘点**（_daily_stale_audit）：24 小时去重，① 终态水位
       观测（终态未归档计数 + 最老终态目录滞留天数，一条 INFO；终态积压
       滞留属预期形态，等待 R1 排水）/ ② 孤儿目录无条件列示时发一条 INFO——
       纯信号零动作，不受 threshold 约束。

    Args:
        project_root: 项目根目录
        config: 有效配置 dict（由 ConfigLoader.resolve_config 解析）
        logger: Logger 实例（可选，用于记录归档动作；缺省 print 到 stderr）

    Returns:
        {"archived": int, "skipped": int, "target_count": int,
         "threshold": int, "total_terminal_unarchived": int, "backfill": dict,
         "orphan_archived": int, "orphan_skipped": int, "audit": dict}
        archived/skipped 为 R1 排水计数；target_count 为本轮排水拟归档数 =
        max(total_terminal_unarchived - threshold + 1, 0)（排水至低于阈值；
        threshold<=0 阈值归档关闭，target_count 恒 0）；
        total_terminal_unarchived 恒为回填后终态未归档真实总数，阈值关闭时
        仍照常统计（code-review item 1045349ad1a8）；
        backfill 为本轮存量回填计数（add-archive-state-migration 4.2）；
        orphan_archived/orphan_skipped 为 R3 孤儿接管计数（R2 时效归档已移除，
        remove-aged-spec-archive）；
        audit 为 R4 盘点结果 {"fired": bool, "stale_dirs": [孤儿目录...],
        "terminal_unarchived": int, "oldest_terminal_age_days": float|None}。
    """
    from core.config import ConfigLoader

    # 先回填后阈值归档（D5）：存量「终态 + 目录已归档」条目迁出不受
    # auto_threshold 开关约束，阈值 0 仍执行。
    backfill = backfill_archived_entries(project_root, logger)

    threshold = ConfigLoader.effective_auto_archive_threshold(config)

    proot = Path(project_root)
    # 回填后重读活跃 STATE：刚迁出的条目不再进入本轮阈值统计
    specs = parse_state(proot)

    # 统计终态 + 未归档（活跃目录仍存在）。阈值关闭（<=0）时同样先完成统计：
    # total_terminal_unarchived 契约为终态未归档总数，报 0 会让基于该字段的
    # 监控/日志误判无积压（code-review item 1045349ad1a8）
    candidates = []
    for name, entry in specs.items():
        if entry.get("status") not in _TERMINAL_STATUSES:
            continue
        try:
            present = (proot / "spec" / "changes" / name).is_dir()
        except OSError:
            # 探测失败 ≠ 已归档：保守计入候选（archive_spec 自带存在守卫，
            # 失败落 skipped+告警），防单点 EIO 低估 total 让排水在饱和点冻结
            present = True
        if not present:
            continue  # 已归档，不计入
        candidates.append((name, entry))

    total = len(candidates)

    # ── R1 阈值排水（evo-spec-changes-archive-drain）────────────────────
    # 触发条件由「total > threshold」改为「total >= threshold」：阈值是活跃区
    # 期望水位，计数到达水位即排水——单轮按 updated 升序持续归档可归档条目，
    # 直至终态目录计数低于阈值（需成功归档 total - threshold + 1 条；饱和点
    # 计数恰等于阈值时单轮只腾挪 1 条，下一周期继续收敛）。threshold=0 仍为
    # 禁用（语义不变）。R2 时效归档已移除（remove-aged-spec-archive）：终态
    # 归档仅由本通道水位驱动，活跃区水位维持在阈值左右是预期形态。
    archived_count = 0
    skipped_count = 0
    target_count = 0
    if threshold > 0 and total >= threshold:
        # 按 updated 升序（最久完成的先归档）；缺 updated 归队尾——哨兵取
        # "9999-12-31"（updated 为 ISO 8601 字符串，字典序必小于该哨兵；空串最小
        # 会排到队头、抢在最久完成的 spec 之前被归档，code-review item
        # 411679cf624d）。
        def _sort_key(item):
            return item[1].get("updated") or "9999-12-31"

        candidates.sort(key=_sort_key)
        target_count = total - threshold + 1
        for name, _entry in candidates:
            # 达标即止：终态目录计数已低于阈值。目标已存在等单条失败跳过并
            # 记日志（失败不减少计数，由后续候选让位补位，排水目标仍尽力
            # 收敛）；archive_spec 内部仅捕获 OSError，其余异常兜底转既有
            # error dict 形态走统一 skip 日志路径（code-review item
            # 7b8b81ef3a8e）。
            if archived_count >= target_count:
                break
            try:
                # specs 为回填后单次解析的快照，循环内透传免逐候选重复解析
                # STATE.md（单轮 O(N) 次冗余读，code-review item
                # e5dd332d4b4b）：本轮各成功归档对 STATE.md 的迁出改写由
                # archive_spec 的 evict 环节重读文件完成，快照仅供成员/终态
                # 预检，候选各只处理一次，不会因快照滞后产生错误判定。
                result = archive_spec(
                    proot, name, archived_by="auto", state_entries=specs,
                )
            except Exception as e:
                result = {
                    "ok": False,
                    "found": True,
                    "from": None,
                    "to": None,
                    "error": f"归档异常: {e}",
                }
            if result.get("ok"):
                archived_count += 1
                msg = f"自动归档: {name} → {result['to']}"
                if result.get("evict_warning"):
                    msg += f"（迁出告警，条目留待回填: {result['evict_warning']}）"
                _archive_log(logger, "info", msg)
            else:
                skipped_count += 1
                msg = f"自动归档跳过 {name}: {result.get('error')}"
                if result.get("evict_warning"):
                    msg += f"（迁出告警: {result['evict_warning']}）"
                _archive_log(logger, "warning", msg)

    # ── R3 孤儿目录接管（独立于阈值；threshold=0 与 R1 一并禁用，
    # remove-aged-spec-archive 决策 3。STATE 有条目的终态目录不进入该通道：
    # R2 时效归档已移除，终态归档仅由上方 R1 阈值水位驱动）──────────────
    if threshold > 0:
        aged = _archive_aged_specs(proot, logger)
    else:
        aged = {"orphan_archived": 0, "orphan_skipped": 0}

    # ── R4 每日滞留盘点（24h 去重，纯信号，不受 threshold 约束）──────────
    audit = _daily_stale_audit(proot, logger)

    return {
        "archived": archived_count,
        "skipped": skipped_count,
        "target_count": target_count,
        "threshold": threshold,
        "total_terminal_unarchived": total,
        "backfill": backfill,
        "orphan_archived": aged["orphan_archived"],
        "orphan_skipped": aged["orphan_skipped"],
        "audit": audit,
    }
