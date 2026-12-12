"""stray_wip.py — 主树散件 WIP 周期盘点（evo-add-maintree-stray-wip-sweep）。

流水线外产生的主树 tracked 未提交改动（散件）对 merge-back 闸门不可见：
pre-dispatch/merge-back autostash 会先把主树腾空，WIP overlap 占用者识别
全程不触发；周期巡检（``reclaim_stale_autostash``）对主树脏刻意「不抢」也
不报告——散件可无限期滞留，此前只能靠 LLM 复盘车道偶然检出（滞后小时级）。

本模块补一个**旁路只读观察者**：按 daemon 主循环节拍盘点主树 tracked 未
提交改动，复用既有机械归因器（``identify_wip_occupant``）对在飞实现车道
归因；归因到主树活交互会话的散件默认降级 info 留痕（可配置回退，见
``session_attribution_action``）；无主且宽限耗尽时经 AdminStore 发一次性
major 告警。设计决策：

- D1 计时用内容指纹，不用 mtime：改动路径排序集 + ``git diff HEAD`` 内容
  哈希（对 HEAD 求，含暂存+未暂存，与 porcelain tracked 口径一致——纯
  ``git diff`` 对纯暂存态散件为空，内容哈希会退化为空串哈希）。实证 autostash
  pop 会批量重写改动文件 mtime（纳秒级同刻），mtime 计时会被外部操作归零。
- D4 锁纪律对齐 ``stash_guard.reclaim_stale_autostash``：以非阻塞 acquire
  参与 ``_main_tree_lock`` 互斥，锁忙（merge-back 的 stash→merge→pop 临界
  区进行中）即放弃本轮——绝不与写临界区并发，也不阻塞调用方主循环。临界
  区内只调只读 git（status/diff）与不取锁的识别函数。
- D5 first_seen 注册表原为 daemon 内存态，重启即重置宽限：散件仍在场会重新
  起算并最终再告警，损失仅是时效；不引入新的持久化状态文件。**该决策已被
  两窗处置 run 空烧实证推翻，先后两步取代**：evo-persist-stray-escalation
  起对 untracked 注册表落盘——实证 daemon 重启间隔（最长约 11 小时）远短
  于 24 小时滞留升级阈值，重启重置使升级永不触发、同指纹一次性告警被击穿
  成重复多条，untracked 注册表（含首现登记与白名单脱落注册表分区）落盘
  ``.fenix/stray_untracked_registry.json``，跨重启连续计时/去重；
  evo-persist-stray-tracked-registry 起对 tracked 注册表同样落盘——
  「重启重置宽限的损失仅时效」对 tracked 流同被实证推翻：2026-11-21..22
  窗 4 次 daemon 重启后 69/71/69/69 秒内必重登记 first_seen（4/4 命中），
  30 分钟宽限耗尽即兑现为完整 administrator 处置 run（实测单次 120-232
  秒、约 0.8 美元），两窗 14 次 run 约 11.8 美元、外加零新信息知识回写
  commit；归档先例（spec/archive/2026-10-30-evo-persist-stray-escalation/
  design.md）同型口径：first_seen 重启后约 70 秒重登记、告警恰在宽限耗尽
  后发出。tracked 注册表现落盘 ``.fenix/stray_tracked_registry.json``
  （``_tracked_registry_path``）两分区：``tracked`` 计时注册表 +
  ``alert_history`` 同指纹静默窗台账，重启后宽限与静默窗跨重启连续。
  同时 tracked 流告警节奏由「同指纹一次性」改为 **24 小时滚动静默窗**
  （evo-persist-stray-tracked-registry 1.2）：同指纹距上次告警不足 24h
  不重告、仅累计抑制轮数；满 24h 可再发一条并在 evidence 携带累计度数
  ——长滞留人工散件的复发上界收敛为每指纹每 24 小时至多一条（一次性
  门槛在「永不重告」与「重启击穿后逐宽限重告」两个极端间实测双输）。
- 全程零触碰：不 stash、不 checkout、不 clean、不 reset，tracked 工作区
  内容不变——盘点/告警前后 ``git status --porcelain`` 的 tracked 行逐字节
  一致（落盘仅三处，均属框架运行时状态目录、非主树触碰：AdminStore 告警
  记录、untracked 注册表持久化文件、tracked 注册表持久化文件——后两者在
  ``.fenix/`` 忽略区内，不入库、也不计入 untracked 散件盘点）。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import subprocess
import tempfile
import time
from pathlib import Path

# 告警信号类型（admin_monitor 三表登记单源，见 core/admin_monitor.py）。
SIGNAL_TYPE = "maintree_stray_wip_stale"

# untracked 散件滞留一次性告警（add-verify-evidence-placement-contract 2.1）：
# info 级「只告警不处置」。admin_monitor 仅两表登记（SIGNAL_SEVERITY /
# SIGNAL_RECOMMENDATION），**MUST NOT 收录 STORED_SIGNAL_TYPES**——摄取循环
# 对收录类型无条件唤起、无 severity 过滤，收录即把 info 留痕升级为人工唤起，
# 与降噪意图相抵（可见性由 AdminStore 留痕与 Dashboard 承载）。
# evo-stray-untracked-escalation 显式修订上述裁定的适用边界：**info 信号本身
# 维持不收录，第二档升级信号（下常量）除外**——滞留时长或体积触顶时以
# major 升级并接入自动唤起，本信号的一次性 info 留痕语义不变。
UNTRACKED_SIGNAL_TYPE = "maintree_untracked_stray_stale"

# untracked 散件第二档升级信号（evo-stray-untracked-escalation 1.2）：severity
# major、经 admin_monitor 三表登记接入自动唤起（SIGNAL_SEVERITY /
# SIGNAL_RECOMMENDATION / STORED_SIGNAL_TYPES + 摄取项目名解析清单）。
UNTRACKED_ESCALATED_SIGNAL_TYPE = "maintree_untracked_stray_escalated"

# 目录型产物集合首现提示（evo-stray-first-sight-prevention 1.1）：info 级
# 「只提示不处置」，admin_monitor 仅两表登记（SIGNAL_SEVERITY /
# SIGNAL_RECOMMENDATION，info 先例 maintree_untracked_stray_stale），
# **MUST NOT 收录 STORED_SIGNAL_TYPES**——不自动唤起 admin run，否则提示
# 本身就变成新的浪费形态（proposal 风险条目）；也不启动升级时钟（24h 滞留
# /体积阈值的既有起点不变）。消费面为告警面板展示与后续评审/处置的背景
# 信息；建议面语义：提示只携带预防性 .gitignore 草案，ignore 动作仍走既有
# 裁决执行器或人工（盘点零写副作用）。
UNTRACKED_FIRST_SIGHT_SIGNAL_TYPE = "maintree_untracked_stray_first_sight"

# 白名单脱落信号（evo-whitelist-tracked-patrol 1.1）：被 .gitignore `!`
# 放行规则显式放行（＝声明了入库意图）却不在 git 索引中的路径——白名单
# 约定「状态文件随仓库入库」的机械反差，几乎必然是脱落事故（实证：c91213f
# 误删 .fenix/verify.yaml 后盘上 untracked 副本掩盖问题 6 天——negation
# 豁免让散件流正确地不计入它，豁免之后零机制反向核查 tracked 状态）。
# severity major、admin_monitor 三表登记接入自动唤起（对齐
# maintree_untracked_stray_escalated 先例）；即时发射无阈值无宽限（脱落
# 无「滞留容忍」语义）；不自动执行 git add 类修复动作，信号只唤起人工/裁决
# 处置（处置二选一：git add 恢复入库，或删除放行规则承认其为运行时文件）。
WHITELIST_UNTRACKED_SIGNAL_TYPE = "whitelist_untracked"

# 第二档升级滞留时长阈值（分钟）：24 小时（proposal 验收口径）。
UNTRACKED_ESCALATION_STALE_MINUTES = 24 * 60.0

# 第二档升级体积阈值缺省（字节）：500MB，可配（见
# untracked_stray_size_threshold_bytes）。
DEFAULT_UNTRACKED_ESCALATION_BYTES = 524288000

# untracked 散件告警阈值缺省（entry 个数）：info 级降噪起步，低于阈值不计
# 时不告警——构建型项目散件天然多，阈值兜噪声（design 风险条目）。
DEFAULT_UNTRACKED_THRESHOLD = 5

# 宽限缺省 30 分钟（对齐 admin.mergeback_wip_orphan_grace_minutes 先例量级）。
DEFAULT_GRACE_MINUTES = 30.0

# 合理宽限上限（一天）：超限等同「无限期静默等待」，回退缺省。
_MAX_GRACE_MINUTES = 24 * 60

# 会话归因留痕聚合窗口（秒）：60 分钟。tracked/untracked 两流三态留痕的
# 聚合行判定与两流 keep 回退注记的 60 分钟窗共用此常量（code-review item
# 5132d70c62ac 单源化——窗口值散落多处时单侧调整即产生行为漂移）。
SESSION_ATTRIBUTION_LOG_WINDOW_SECONDS = 3600

# git 空树对象固定哈希：unborn HEAD（新初始化、尚无任何提交）仓库里
# ``git diff HEAD`` 恒以 unknown revision 失败（_git 归一为 None），unborn
# 形态改对空树对象求 diff（code-review item c83f6152a72a）。
GIT_EMPTY_TREE_SHA = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"

# ls-files 索引路径集消费面形参缺省占位（code-review item f13cb07aa95d）：
# 独立调用形态自行查询；盘点轮内由 _sweep_locked 一次取回、经参数下发
# （「同命令只跑一遍」共用纪律），None（查询失败）随之经参数透传。
_INDEXED_PATHS_UNSET = object()

# untracked 注册表持久化文件（相对 project_root，evo-persist-stray-escalation
# 1.1）：.fenix/ 运行时状态区（与 restart_history.jsonl 同区）。消费仓库
# .gitignore 均有 ``.fenix/*``（或 ``.fenix/``）规则——文件不入库、也不被
# untracked 盘点计入散件（已 ignore 路径豁免，``_untracked_stray_entries``
# 豁免②）。文件缺失/损坏回退空表重新宽限（fail-open，不阻断主盘点）。
UNTRACKED_REGISTRY_RELPATH = ".fenix/stray_untracked_registry.json"

# 持久化条目字段白名单：与现行内存条目同构（first_seen/first_seen_iso/
# files/escalated_at/escalated_signal_at）。``sizes_bytes``/``total_bytes``
# 是每轮盘点的现采值，不持久化（design 1：落盘只承载时钟与标记，体积
# 升级判定用当轮现采数据）。双档标记 MUST 随注册表持久化：升级标记若丢
# 失，恢复的 first_seen（往往已 ≥24h）会在重启后首轮盘点重复发出升级信号，
# 违背「同一集合只升级一次」语义。
_UNTRACKED_PERSISTED_FIELDS = (
    "first_seen",
    "first_seen_iso",
    "files",
    "escalated_at",
    "escalated_signal_at",
)

# 持久化文件分区键（evo-stray-first-sight-prevention 1.2）：首现登记以独立
# 目录键结构与 untracked 指纹注册表同居一个持久化文件
# （``UNTRACKED_REGISTRY_RELPATH``），顶层两分区各司其键空间——目录路径
# 与 sha256 指纹不共享命名空间，混排会被既有 absent 复位（按「当轮指纹集」
# 清除）逐轮误清。载入对旧版扁平形态（顶层即指纹→条目，首现登记尚未存在）
# 做 legacy 适配：整体归入 untracked 分区、首现登记空表起步。
_UNTRACKED_SECTION_KEY = "untracked"
_FIRST_SIGHT_SECTION_KEY = "first_sight_dirs"

# 首现登记条目持久化字段白名单（同 ``_UNTRACKED_PERSISTED_FIELDS`` 投影
# 机制）：登记只承载「目录已见过」这一去重事实与证据快照，无升级时钟、
# 无双档标记语义。
_FIRST_SIGHT_PERSISTED_FIELDS = ("first_seen", "first_seen_iso", "files")

# 白名单脱落注册表分区键与持久化字段白名单（evo-whitelist-tracked-patrol
# 流与 untracked/first_sight 两分区同居一个持久化文件第三分区）：告警文案
# 「同指纹一次性告警」跨重启成立依赖 escalated_at 标记存活——注册表若仅
# 内存态，daemon 重启清空后同脱落集合会在首轮盘点重复发射 major 告警
# （evo-persist-stray-escalation 对 untracked 流的重启击穿论证同构适用）。
# ``rules`` 是放行规则快照（路径 → 规则行 pattern，str→str），供告警
# evidence 取证，随条目持久化。
_WHITELIST_SECTION_KEY = "whitelist"
_WHITELIST_PERSISTED_FIELDS = (
    "first_seen",
    "first_seen_iso",
    "files",
    "rules",
    "escalated_at",
)

# 认领登记注册表分区键与持久化字段白名单（evo-untracked-stray-content-claim
# 1.1，第四分区）：人工对 escalated 告警执行认领登记裁决后，被认领的主树
# 目录前缀退出 untracked 盘点信号面。与既有三分区（untracked 指纹注册表 /
# first_sight_dirs 首现登记 / whitelist 白名单脱落登记）刻意分账——whitelist
# 分区语义是「gitignore `!` 放行路径的脱落登记」（指纹键控、登记的是脱落
# 事实），认领是「人工对内容目录的归属声明」（路径键控、登记的是认领事实），
# 混排会撞车（design 锚点修正①）。条目键＝目录前缀（仓库相对路径，规范化
# 去尾斜杠）；「散文件无 untracked 祖先」形态的条目键＝文件路径本身
# （MUST NOT claim 到含 tracked 内容的祖先目录或仓库根，防遮蔽真实无主
# 散件）。``first_seen_iso``＝该目录首次登记认领的时刻（重登记不变），
# ``claimed_by``＝认领来源标识（adjudication 动作名），``claimed_at``＝
# 最近认领时刻（重登记刷新）——三者即审计留痕面。
_CLAIMED_SECTION_KEY = "claimed_dirs"
_CLAIMED_PERSISTED_FIELDS = (
    "first_seen_iso",
    "claimed_by",
    "claimed_at",
)

# tracked 流 first_seen 注册表持久化文件（相对 project_root，
# evo-persist-stray-tracked-registry 1.1）：.fenix/ 运行时状态区，与
# untracked 注册表（UNTRACKED_REGISTRY_RELPATH）同区异文件。D5 的
# 「tracked 流维持内存态、损失仅时效」取舍被同一实证推翻（见模块
# docstring D5 取代注记）：2026-11-21..22 窗 4 次 daemon 重启后 69-71 秒
# 内必重登记 first_seen（4/4 命中），30 分钟宽限耗尽即兑现为完整处置
# run，两窗 14 次 run 约 11.8 美元。文件两分区：``tracked``＝计时注册表
# （条目字段白名单同 untracked 计时条目，不写 escalated_signal_at——该档
# 属 untracked 升级语义）；``alert_history``＝同指纹静默窗台账。
TRACKED_REGISTRY_RELPATH = ".fenix/stray_tracked_registry.json"

# 持久化文件分区键（evo-persist-stray-tracked-registry 1.1）：顶层两分区
# 各司其键空间（同一改动指纹键），计时条目与静默窗台账分账——台账独立于
# 计时条目生命周期（pop/复位不清台账，spec 行为规范 6）。
_TRACKED_SECTION_KEY = "tracked"
_ALERT_HISTORY_SECTION_KEY = "alert_history"

# tracked 计时条目持久化字段白名单（evo-persist-stray-tracked-registry
# 1.1）：与 untracked 计时条目一致，缺 escalated_signal_at——双档升级标记
# 属 untracked 流语义（tracked 流无双档升级），escalated_at 仍随条目持久化
# 供审计与既有断言兼容（告警门槛已改由 alert_history 静默窗承载）。
_TRACKED_PERSISTED_FIELDS = (
    "first_seen",
    "first_seen_iso",
    "files",
    "escalated_at",
)

# tracked 流同指纹静默窗（evo-persist-stray-tracked-registry 1.2）：同一
# 改动指纹（同 fp ⟺ diff 字节级零演进）距上次告警不足本窗时长不重告、仅
# 累计抑制轮数；满窗可再发一条并在 evidence 携带累计抑制轮数。取代现行
# escalated_at 一次性门槛——两窗 7 轮 administrator 处置 run 空烧实证
# 「一次性」在人工散件长滞留场景退化为「重启击穿后每宽限一条」的高频重告
# （25/26 度以 37/35 分钟周期逐轮重发），24h 滚动冷却把复发上界收敛为
# 每指纹每 24 小时至多一条。指纹演进（新 fp）按常规宽限正常告警。
ALERT_SILENCE_WINDOW_SECONDS = 24 * 3600


def grace_minutes(config) -> float:
    """散件 WIP 滞留宽限（分钟）：``admin.maintree_stray_wip_grace_minutes``。

    经 ConfigLoader.get_finite_number 读取（数值守卫统一助手，code-review
    item 4f9cfdf0235d 收编），缺省 30（对齐 code_fix._orphan_grace_minutes
    同款守卫语义）：解析失败/NaN/±inf/负值/超一天上限一律回退缺省——配置
    事故 MUST NOT 放大成「无限期静默等待」极端。``0`` 是合法配置＝「耗尽
    即升级」（告警按指纹一次性去重，秒升级无刷屏风险）。
    """
    from core.config import ConfigLoader

    val = ConfigLoader.get_finite_number(
        config, "admin.maintree_stray_wip_grace_minutes",
        conv=float, get_default=DEFAULT_GRACE_MINUTES,
        fallback=DEFAULT_GRACE_MINUTES,
    )
    # 范围守卫在助手之外（助手只收口非有限预检与转换回退）：负值/超上限
    # 回退缺省，NaN/±inf 已由助手 isfinite 预检挡下。
    if val < 0 or val > _MAX_GRACE_MINUTES:
        return DEFAULT_GRACE_MINUTES
    return val


def untracked_stray_threshold(config) -> int:
    """untracked 散件告警阈值（entry 个数）：``admin.maintree_untracked_stray_threshold``。

    经 ConfigLoader.get_finite_number 读取（守卫统一助手，item
    4f9cfdf0235d 收编），缺省 5（info 级降噪起步）：解析失败/NaN/±inf/
    小于 1 一律回退缺省——阈值是降噪闸门，``0`` 会把任意 untracked 散件
    都升级成告警、等同关闭降噪，按配置事故回退处理（与 grace_minutes
    允许 ``0`` 的「耗尽即升级」语义刻意不同：阈值小了只会更吵，宽限小了
    只会更早报，方向相反）。
    """
    from core.config import ConfigLoader

    val = ConfigLoader.get_finite_number(
        config, "admin.maintree_untracked_stray_threshold",
        conv=float, get_default=DEFAULT_UNTRACKED_THRESHOLD,
        fallback=DEFAULT_UNTRACKED_THRESHOLD,
    )
    # 范围守卫在助手之外：<1（含 0/负值）按配置事故回退，见 docstring。
    # conv=float + 手动 int 而非 conv=int：保留「"5.9" → 5」截断语义
    # （conv=int 遇小数字符串会 ValueError 回退，行为分叉）。
    if val < 1:
        return DEFAULT_UNTRACKED_THRESHOLD
    return int(val)


def untracked_stray_size_threshold_bytes(config) -> int:
    """untracked 散件第二档升级体积阈值（字节）：
    ``admin.maintree_untracked_stray_size_threshold_bytes``。

    经 ConfigLoader.get_finite_number 读取（守卫统一助手，item
    4f9cfdf0235d 收编），缺省 524288000（500MB，proposal 验收口径，仿
    ``untracked_stray_threshold`` 的可配范式）：解析失败/NaN/±inf/小于 1
    一律回退缺省——阈值是升级降噪闸门，``0`` 会把任意体积的滞留集合都
    升级成 major 唤起、等同关闭降噪，按配置事故回退处理（与
    untracked_stray_threshold 同款守卫哲学）。
    """
    from core.config import ConfigLoader

    val = ConfigLoader.get_finite_number(
        config, "admin.maintree_untracked_stray_size_threshold_bytes",
        conv=float, get_default=DEFAULT_UNTRACKED_ESCALATION_BYTES,
        fallback=DEFAULT_UNTRACKED_ESCALATION_BYTES,
    )
    # 范围守卫在助手之外：<1（含 0/负值）按配置事故回退，见 docstring；
    # conv=float + 手动 int 截断语义同 untracked_stray_threshold。
    if val < 1:
        return DEFAULT_UNTRACKED_ESCALATION_BYTES
    return int(val)


# 会话归因散件的盘点动作（evo-add-maintree-interactive-session-attribution 2.1）：
# ``info``＝降级 info 留痕（不派 major、不触发 admin 代查）；``keep``＝现状
# 行为（按无主走既有宽限升级）。
_SESSION_ATTRIBUTION_ACTIONS = ("info", "keep")
DEFAULT_SESSION_ATTRIBUTION_ACTION = "info"


def session_attribution_action(config) -> str:
    """会话归因散件动作：``admin.maintree_session_attribution_action``。

    ``info``（缺省）＝活会话归因散件降级 info 留痕；``keep``＝现状行为
    （视同零命中按无主走既有宽限升级）。与 ``grace_minutes`` 同型加载
    （ConfigLoader 点号键）。**非法值守卫回退 keep**（保守方向：配置事故
    MUST NOT 静默吞 major——把失效变成缺省的安全侧，对齐 grace_minutes
    守卫哲学；``info`` 只在显式合法值上生效）。code_fix defer 侧消费同一
    读取器（同键约束：keep 时 defer 侧把会话归因视同零命中走 orphan
    宽限升级流，防「盘点侧可回退、defer 侧无开关」的不对称）。
    """
    from core.config import ConfigLoader

    raw = ConfigLoader.get(
        config,
        "admin.maintree_session_attribution_action",
        DEFAULT_SESSION_ATTRIBUTION_ACTION,
    )
    val = str(raw if raw is not None else "").strip().lower()
    return val if val in _SESSION_ATTRIBUTION_ACTIONS else "keep"


def _porcelain_untracked_paths(status_stdout: str) -> list:
    """``git status --porcelain -uall`` 的 untracked 逐文件路径清单。

    untracked 散件流与白名单脱落流的共同候选源（两流共用同一份 porcelain
    解析，``-uall`` 保证目录不折叠成 ``dir/``、entry 级判定成立）。``?? ``
    行按「反转义后末列」取路径（quoted-form 还原，与 mergeback 同款）。
    路径段不 strip：porcelain 对含首/尾空格的文件名不做 quotePath 引号
    （空格非可引号字符），strip 会截掉文件名自身的首尾空白、与 mergeback
    侧反转义口径漂移（code-review f59571853e2b）。
    """
    # quotePath 反转义单源直引 core.git_text（code-review 38f6bf04e517：原经
    # mergeback 私名别名绕道，导入即加载 mergeback 全模块且受其别名存废连带）。
    # 别名沿用旧名，调用点零改动，写法与 mergeback 导入行对齐。
    from core.git_text import unquote_git_path as _unquote_git_path

    paths: list = []
    for line in status_stdout.splitlines():
        if not line.startswith("?? "):
            continue
        raw = line[3:]
        if raw:
            paths.append(_unquote_git_path(raw))
    return paths


def _porcelain_dirty_paths(status_stdout: str) -> set:
    """``git status --porcelain -uall`` 全部涉及路径集（tracked 脏 + untracked）。

    认领核销「工作区该集合 clean」判定单源（evo-add-stray-wip-claim-
    reconcile 2.1）：指纹文件任一出现在本集即视为仍脏——untracked 形态
    （出库后散落）同样不算入库 clean。rename 行（``R  old -> new``）两侧
    均计（旧名已不在工作区、新名是新的脏点），拆分 C-quote 感知
    （stash_guard 单源 ``_split_rename_sides``，与 dist_conflicts 复用
    同款）。反转义与 _porcelain_untracked_paths 同款（core.git_text 单源）。
    """
    from core.git_text import unquote_git_path as _unquote_git_path
    # 函数内延迟导入：stash_guard 顶部反向导 core.worktree_manager 包，模块
    # 级导入成环（本模块既有 git_text 延迟导入同款手法）。
    from core.worktree_manager.stash_guard import _split_rename_sides

    paths: set = set()
    for line in status_stdout.splitlines():
        if len(line) < 4 or line[2] != " ":
            continue
        raw = line[3:]
        if not raw:
            continue
        # 仅 rename/copy 行（porcelain 状态码首两字符含 R/C）拆「 -> 」两侧
        # （code-review 9684f7f20b61）：文件名自身含「 -> 」的普通改动行盲拆
        # 会得到假路径、真实路径反而缺席脏集，认领核销据此把仍脏文件误判
        # clean。状态码恒占行首两字符（引号路径从第 3 字符起），判据与引号
        # 形态不冲突。拆分走 stash_guard 单源 C-quote 感知（code-review
        # 4dfd11251cf6）：porcelain 对 rename 两侧各自独立引号（含空格路径
        # 强制引号），旧名自含「 -> 」时形如 R  "a -> b.txt" -> c.txt，朴素
        # split(" -> ") 会在引号内切开产出两个假路径；_split_rename_sides
        # 只认引号外分隔符，无引号载荷切分与旧 split 逐字节一致，两侧
        # 各自反转义入集（9684f7f20b61 口径不变）。
        if ("R" in line[:2] or "C" in line[:2]) and " -> " in raw:
            for side in _split_rename_sides(raw):
                paths.add(_unquote_git_path(side))
        else:
            paths.add(_unquote_git_path(raw))
    return paths


def _iso_to_epoch(value) -> "float | None":
    """AdminStore ``created`` ISO 串 → epoch 秒；不可解析返回 None。

    生产形态是 ``datetime.now(timezone.utc).isoformat()``（含 ``+00:00``
    偏移）；兼容裸 ``Z`` 尾、±HHMM 偏移与无时区形态。解析收拢
    timelib.parse_ts 唯一入口——小数秒归一（3.10 只认 3/6 位小数，任意
    位数防御兼容，code-review d0cbc60fd643 同款顾虑）由内核
    ``_fromiso_compat`` 承接；naive 无后缀形态按 timelib 唯一策略解读
    本地时区（原「naive 按 UTC」第二策略已随 code-review 20911e4fdb9d
    退役，生产写侧恒产出 aware 串，该分支仅为脏形态兜底）。解析失败
    （脏形态人工修补/外部写入）由调用方按「保守跳过」处置——认领探测
    的基线不可判时不探测（evo-add-stray-wip-claim-reconcile 2.1）。
    """
    from core.timelib import parse_ts

    try:
        dt = parse_ts(str(value or "").strip())
        return dt.timestamp() if dt is not None else None
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def _parse_commit_files(log_out: str) -> list:
    """``git log --name-only --pretty=format:%x01%H %ct`` 输出解析。

    返回 ``[(sha, committed_epoch, {files})]``，保持 git log 既有序（最新
    在前）。``\\x01`` 哨兵行开头即提交头（SHA 与 committer 时间戳）；其余
    非空行为该提交触碰的文件路径，默认 quotePath 引号形态经
    unquote_git_path 反转义（与 status 解析同口径）。\\x01 不可出现在
    quotePath 转义后的路径行首，解析无歧义。
    """
    from core.git_text import unquote_git_path as _unquote_git_path

    commits: list = []
    cur: "tuple | None" = None
    for line in log_out.splitlines():
        if line.startswith("\x01"):
            head = line[1:].split(" ")
            if len(head) == 2 and head[1].isdigit():
                cur = (head[0], int(head[1]), set())
                commits.append(cur)
                continue
            cur = None
            continue
        if cur is not None and line.strip():
            cur[2].add(_unquote_git_path(line))
    return commits


# evo-stray-wip-escalation-claim-closeout 1.1：同族 escalation 条目跟随
# 关联键——signal 告警 evidence 的「指纹=<hex>」段（_write_alert 写侧
# `指纹={fp[:16]}`，升级条目发射时 evidence 逐字拷贝同段）。这是升级条目
# 与其源 signal 条目间唯一机械可取的关联痕迹（本族 spec=None 同域、无
# signal_id 硬链）。
_EVIDENCE_FP_TOKEN = re.compile(r"指纹=([0-9a-fA-F]{8,64})")


def _stray_evidence_fp_token(evidence) -> str:
    """evidence「指纹=<hex>」段 token 提取（escalation 跟随关联单源）。

    返回小写归一 token；无段/非法形态返回空串（调用方按「关联不上已命中
    signal」保守保留原状——误降级升级条目的代价是吞掉真问题，滞留的代价
    只是继续悬挂，保守侧正确）。
    """
    m = _EVIDENCE_FP_TOKEN.search(str(evidence or ""))
    return m.group(1).lower() if m else ""


def _numstat_rename_dst(display: str) -> str:
    """``git diff --numstat`` rename 显示形路径 → 目的端待还原路径串。

    numstat 对 rename/copy 条目的路径列不输出真实路径，而是对齐显示形
    （diff.c pprint_rename）：任一侧含 quotePath 可引号字符时两侧各自
    全引号 ``"old" => "new"``，否则恒为 brace 形 ``prefix{old_mid =>
    new_mid}suffix``（prefix/suffix 可为空，如 ``dir/{old => new}/file``、
    ``{old.bin => new.bin}``）。解析顺序：

    1. 全引号形优先（code-review item 3939b8a92b16）：按最靠右的
       `` => `` 切分、校验两侧均整体被引号包裹（配平）才命中，残段保留
       自身引号、交调用方 ``_unquote_git_path`` 还原——含 ``{``/``}`` 的
       全引号形（``"a{b}.bin" => "c{d}.bin"``）不再被花括号劫持拼出畸形
       串。brace 形不含引号字符（两侧均无可引号字符才出 brace 形），不
       会误入本分支。
    2. brace 形收紧：git wrapper 花括号取按嵌套配对计唯一包住 `` => ``
       分隔符的那一对——真实路径自带的花括号成对闭合在各自段内、不包裹
       分隔符，``dir/{weird}/{old => new}`` 据此取内层对拼回
       ``dir/{weird}/new``（旧实现按首 ``{`` 尾 ``}`` 最外层配对会被
       prefix 段自带花括号劫持出 ``dir/new``）。

    两分支均未命中时回退取最后一个 `` => `` 之后的残段，与既有占位语义
    一致。已知盲区：路径自身含 `` => `` 或不成对花括号时显示形天然歧义
    （pprint_rename 不转义花括号，纯解析无法完全还原），个别形态仍可能
    拼错残段——os.stat 失败走 unreadable 占位、该文件下轮指纹自然变化、
    计时重起，不虚构内容哈希；彻底消除需以 ``diff --numstat -z``（真实
    路径、无显示形）重查，留待后续。调用方须已判 `` => `` 在场（非显示
    形不进本函数，原样返回由 unquote 幂等兜底）。

    （code-review item e170743ae020：显示形若被当真实路径读盘，os.stat
    恒 OSError、恒定 unreadable 占位使 rename 后二进制内容演化不改指纹、
    宽限从旧 first_seen 续算。）
    """
    # 全引号形优先：最靠右且两侧引号配平（整体被引号包裹）的 " => " 切分
    # （右扫多候选，兼容路径段自身含 " => " 的全引号形）。
    sep_at = display.rfind(" => ")
    while sep_at != -1:
        right = display[sep_at + 4 :]
        if (
            len(right) >= 2
            and right[0] == right[-1] == '"'
            and len(display[:sep_at]) >= 2
            and display[sep_at - 1] == '"'
            and display[0] == '"'
        ):
            return right
        sep_at = display.rfind(" => ", 0, sep_at)
    # brace 形：按嵌套配对扫描，唯一包住分隔符的 {...} 即 git wrapper，
    # 命中则以 prefix + 新中段 + suffix 拼回真实路径。
    sep_at = display.rfind(" => ")
    if sep_at != -1:
        stack: list = []
        best_open = best_close = -1
        for i, ch in enumerate(display):
            if ch == "{":
                stack.append(i)
            elif ch == "}" and stack:
                open_at = stack.pop()
                if open_at < sep_at < i and (
                    best_open == -1 or i - open_at < best_close - best_open
                ):
                    best_open, best_close = open_at, i
        if best_open != -1:
            return (
                display[:best_open]
                + display[sep_at + 4 : best_close]
                + display[best_close + 1 :]
            )
    return display.rpartition(" => ")[2]


# evidence「文件清单(N):」段条目展示上限（code-review item 25c02e6d1261）：
# 超限仅展示前 50 条、尾部附「等 N 项」截断注记——未 ignore 的大型产物目录
# （数千 entry）若全量 join 会生成数十万字符 evidence，AdminStore 记录与告警
# 面板渲染同被放大。解析侧 admin_actions.parse_stray_wip_manifest 成对剥离
# 该尾巴（写读两端成对改，防截断注记被当作路径拼进清单）。
EVIDENCE_MANIFEST_PREVIEW_LIMIT = 50


def _evidence_file_manifest(files: list) -> str:
    """evidence「文件清单(N): a, b」段生成单源（code-review c65487d05d8a）。

    写侧五个告警构造点（_write_alert / _write_untracked_alert /
    _write_untracked_escalated_alert / _write_first_sight_alert /
    _write_whitelist_untracked_alert）同源引用本函数，与解析侧
    ``admin_actions.parse_stray_wip_manifest``（按「文件清单(N):」段级解析，
    复发计数 _prior_stray_rounds 与认领执行器的清单来源）形成写读两端的
    成对单源——任一侧调整段名/分隔符即与对侧显式对撞，不再出现单点内联
    改动令 re.search 匹配不到、复发型告警静默降级为首次口径的失配形态。
    段尾 ``; `` 分隔符由调用方拼接（本函数只产段本体）。

    条目数上限（code-review item 25c02e6d1261）：超过
    ``EVIDENCE_MANIFEST_PREVIEW_LIMIT`` 条仅展示前 50 条，尾部附「等 N 项」
    截断注记（N＝声明总数，与段头声明计数一致）；阈值内形态与既有输出
    逐字节一致。截断态下执行器/复发计数只消费前 50 条，残余条目由当刻
    status 求交与下轮盘点兜底。
    """
    count = len(files)
    if count <= EVIDENCE_MANIFEST_PREVIEW_LIMIT:
        return f"文件清单({count}): {', '.join(files) or '无'}"
    shown = files[:EVIDENCE_MANIFEST_PREVIEW_LIMIT]
    return f"文件清单({count}): {', '.join(shown)} 等{count}项"


def _shallowest_untracked_ancestor(parts: list, tracked_dirs: set) -> "str | None":
    """散件条目的规范化根目录单源判据（首现归组与认领前缀推导共用）。

    ``parts``＝路径段列表（``str(path).split("/")``），``tracked_dirs``＝
    ls-files 全量索引的目录前缀集（「目录下无 tracked 文件」＝前缀不在
    集内，机械判据见 ``_untracked_first_sight_groups``）。逐祖先浅→深扫描：

    - 命中 ``.`` 前缀的全 untracked 祖先即返回（evo-untracked-stray-content-
      claim 2.1 归组粒度修复：构建产物 tmp 目录惯例——``site/.tmp-build``）
      优先作规范化根，草案/认领不再扩大到外层全 untracked 的项目源码目录；
    - 否则取最浅全 untracked 祖先（1.1 归组约定既有判据）；
    - 全部祖先含 tracked 文件返回 None（既有目录内散文件——归组侧跳过、
      认领侧取文件路径本身，各自语义）。

    消费方：``_untracked_first_sight_groups``（首现归组）与 admin_stray_wip
    ``_derive_claimed_dir_prefixes``（认领前缀推导，design「复用首现归组
    判据」）——两面对同一散件集合产出同一规范化根，单源防漂移。
    """
    root = None
    for i in range(1, len(parts)):
        ancestor = "/".join(parts[:i])
        if ancestor in tracked_dirs:
            continue
        if parts[i - 1].startswith("."):
            return ancestor
        if root is None:
            root = ancestor
    return root


def _restore_claimed_entry(item) -> "dict | None":
    """claimed 分区单条目恢复投影（evo-untracked-stray-content-claim 1.1）。

    与 ``MainTreeStrayWipSweeper._restore_registry_entry`` 同型的恢复侧
    成对单源（写侧 ``_persist_untracked_registry`` 以
    ``_CLAIMED_PERSISTED_FIELDS`` 白名单投影落盘）：claimed 条目无计时形态
    （无 first_seen 数值/files 列表——``_restore_registry_entry`` 的条目级
    形态守卫不适用），独立投影：非 dict 剔除；三字段全部 or-空串缺省、
    字符串化（键序即白名单序，与写侧投影同名单同序）。字段语义见
    ``_CLAIMED_SECTION_KEY`` 常量注记。

    供载入路径（``_load_untracked_registry``）与跨进程合并路径
    （``_merge_claimed_from_disk``）共用——两处对同一盘上分区投影，单源
    防漂移。
    """
    if not isinstance(item, dict):
        return None
    return {
        name: str(item.get(name) or "")
        for name in _CLAIMED_PERSISTED_FIELDS
    }


def _evidence_size_manifest(sizes: dict) -> str:
    """evidence「条目体积(字节)」段生成单源（evo-fix-stray-escalation-evidence-budget 1.1）。

    与 ``_evidence_file_manifest`` 同型的头部截断：超过
    ``EVIDENCE_MANIFEST_PREVIEW_LIMIT`` 条仅展示前 50 条（按路径排序），
    尾部附「等 N 项」截断注记与体积合计字节聚合。全量逐项体积以当轮
    内存注册表 ``entry["sizes_bytes"]`` 为单源（``_untracked_signal`` 记账
    侧现采入条目；sizes_bytes/total_bytes 是现采值不持久化，仅随内存
    注册表存续，重启后不保留），不
    内联进 evidence——2026-10-24 事故 51054 项形态全量 join 撑出 6.6MB
    evidence，Administrator 处置首轮即 API 400 prompt_too_long。
    该段无解析侧消费方（全库仅写侧一处），截断不涉写读成对改造；
    截断态下体积合计仍为注册表全量聚合（非前 50 项部分和），与段头
    「体积合计=」字段同源可核对。阈值内形态与既有输出逐字节一致。
    """
    count = len(sizes)
    if count <= EVIDENCE_MANIFEST_PREVIEW_LIMIT:
        return f"条目体积(字节): {', '.join(f'{k}={v}' for k, v in sorted(sizes.items())) or '无'}"
    shown = sorted(sizes.items())[:EVIDENCE_MANIFEST_PREVIEW_LIMIT]
    total = sum(int(v) for v in sizes.values())
    return (
        f"条目体积(字节): {', '.join(f'{k}={v}' for k, v in shown)} "
        f"等{count}项，合计={total}字节"
        f"（全量逐项见当轮内存注册表 sizes_bytes，重启后不保留）"
    )


class MainTreeStrayWipSweeper:
    """主树散件 WIP 周期盘点器：只读建档 + 宽限升级，零触碰。

    注册表分账概述（code-review item ee9773d4dc18）：tracked 流 first_seen
    注册表（fingerprint → 条目，内存态即 ``_registry``）随
    evo-persist-stray-tracked-registry 落盘
    ``.fenix/stray_tracked_registry.json``（D5 内存态取舍已被两窗处置 run
    空烧实证推翻，见模块 docstring D5 取代注记）——同文件两分区：
    ``tracked`` 计时注册表（_registry 落盘镜像）+ ``alert_history`` 同指纹
    24h 静默窗台账（独立分账：pop 计时条目/复位不清台账，1.2）；untracked /
    first_sight / whitelist / claimed_dirs 四表随
    ``.fenix/stray_untracked_registry.json``
    分区落盘。两文件均跨重启存活。细节见模块 docstring 与 ``__init__``
    各注册表条目注记。由
    ``pm_engine.sweep_maintree_stray_wip`` 包装方法驱动（供在飞 run_ids 与
    WorktreeManager 句柄），无独立线程/定时器。
    """

    def __init__(self, project_root, worktree_manager, config=None, logger=None):
        self.project_root = Path(project_root)
        self.worktree_manager = worktree_manager
        self._config = config
        self._logger = logger
        # first_seen 注册表：fingerprint(hex) ->
        #   {"first_seen": epoch 秒, "first_seen_iso": str,
        #    "files": [路径...], "escalated_at": iso 或 ""}
        self._registry: dict = {}
        # untracked 散件注册表（add-verify-evidence-placement-contract 2.1）：
        # 形态同上，但指纹语义不同（两级：阈值下仅路径排序集，越过阈值后
        # 升级为追加逐文件内容 sha256 的完整指纹——untracked 不进 git diff
        # HEAD），与 tracked 注册表分账独立：
        # tracked 侧各分支按「当前 tracked 指纹集」复位，混账会被他侧清空。
        # 双档 escalated 标记（evo-stray-untracked-escalation 1.2）：
        # ``escalated_at``＝info 一次性告警标记；``escalated_signal_at``＝
        # 第二档升级信号标记——同一集合只升级一次。体积采集随注册表输出
        # （``sizes_bytes`` 逐条目字节 / ``total_bytes`` 集合合计）。
        # 本注册表随 evo-persist-stray-escalation 落盘持久化（D5 取代注记）：
        # ``_untracked_registry_loaded`` 守卫每进程只载入一次（盘点开始时），
        # 内存态此后为单源；``_untracked_persisted_payload`` 缓存上次落盘
        # 序列化结果，盘点收尾无变更不重写。
        self._untracked_registry: dict = {}
        self._untracked_registry_loaded = False
        self._untracked_persisted_payload: "str | None" = None
        # 「本轮禁写」哨兵（code-review item d055f002ec41）：载入遇
        # OSError/字节层损坏（瞬时读取故障等，非 JSON 层真损坏）时置位，
        # sweep 收尾据此跳过 _persist_untracked_registry——载入失败后内存态
        # 为空表，照常落盘会以仅含当轮新建条目的 payload 原子覆写盘上可能
        # 完好的注册表，first_seen 与 escalated_at/escalated_signal_at 永久
        # 丢失。实例级一次性（与 loaded 守卫同生命周期）：载入每进程仅一次，
        # 失败后本进程内存态不再是盘上镜像，禁写贯穿本进程，下轮由新进程
        # 重试载入；成功载入路径不置位。JSON 层 ValueError/TypeError（真
        # 损坏）不受此限，保持既有覆写自愈。
        self._untracked_persist_suppressed = False
        # 首现登记表（evo-stray-first-sight-prevention 1.2）：规范化根目录
        # （str）-> {"first_seen": epoch 秒, "first_seen_iso": str,
        # "files": [该目录下散件条目快照...]}。去重键为目录路径，MUST NOT
        # 复用条目集指纹——双层指纹随集合增删/跨阈值档切换漂移
        # （stray_wip.py::_untracked_signal），按指纹去重会在散件增长时重复
        # 提示；且 ``_reset_untracked_registry_absent`` 只保留当轮指纹，目录
        # 级条目混入同表会被每轮清除（独立分账）。随持久化文件分区落盘
        # （``_FIRST_SIGHT_SECTION_KEY``），跨重启不重复提示。
        self._first_sight_dirs: dict = {}
        # 白名单脱落注册表（evo-whitelist-tracked-patrol 1.1）：形态同上，
        # 指纹语义＝放行-未跟踪路径排序集 + 逐文件内容 sha256（复用
        # ``_untracked_fingerprint``，untracked 不可复用 tracked 指纹形态的
        # 同款论证适用）。与 tracked/untracked 注册表分账独立：各流按「当前
        # 指纹集」复位，混账会被他侧清空。``rules`` 键随条目留存 check-ignore
        # 放行规则快照，供告警 evidence 取证。随持久化文件第三分区落盘
        # （``_WHITELIST_SECTION_KEY``，本流无宽限、escalated_at 即唯一去重
        # 标记，重启清空＝同指纹重复发射 major，故须跨重启存活），载入随
        # ``_load_untracked_registry`` 一并恢复。
        self._whitelist_registry: dict = {}
        # 认领登记注册表（evo-untracked-stray-content-claim 1.1）：目录前缀
        # （str）-> {"first_seen_iso": str, "claimed_by": str, "claimed_at":
        # str}。与 tracked/untracked/first_sight/whitelist 各表分账独立（认领
        # 是人工归属声明，无计时无指纹语义），但落盘同一持久化文件第四分区
        # （``_CLAIMED_SECTION_KEY``），载入随 ``_load_untracked_registry`` 一并
        # 恢复。写者双通道（跨进程收敛，见 ``_merge_claimed_from_disk``）：
        # dashboard 进程认领执行器经 ``register_claimed_dirs`` 直写盘上分区，
        # 本进程每轮盘点开始合并盘上新增（ ``sweep`` 挂点）——内存态对 claimed
        # 分区是「盘上权威投影」（盘上分区重建 ∪ dirty 键，见下与
        # ``_merge_claimed_from_disk``）而非独占单源，避免 dashboard 写入被
        # 本进程收尾落盘镜像覆写、盘上刷新/删键被并集方向丢弃。
        self._claimed_dirs: dict = {}
        # 待落盘 dirty 键（code-review item 41ec697279e6/a5cebb4dca3a）：
        # register_claimed_dirs 登记后、persist 成功写盘前窗口内「内存比盘上
        # 新」的键集合。_merge_claimed_from_disk 以盘上分区为权威重建内存投影
        # 时，dirty 键让位于内存条目（否则刚登记未落盘的内容会被盘上旧投影
        # 冲掉）；成功落盘后清空（跳过写盘分支不清，由尾部盘上实测判定兜底）。
        # daemon 本进程对 claimed 无写点（见上注记），集合恒空＝投影完全跟随
        # 盘上——人工删键撤销在 daemon 运行期即生效。
        self._claimed_dirty_keys: "set[str]" = set()
        # tracked 流静默窗台账（evo-persist-stray-tracked-registry 1.2）：
        # fingerprint → {"last_alert_at": epoch 秒, "suppressed_count": int}。
        # 与 _registry（tracked 计时注册表）分账独立：_registry.pop（在飞
        # 车道命中 :1035 形态、会话归因 :1048 形态）与 _reset_registry_absent
        # 复位只清计时条目、MUST NOT 清本表——归因瞬时 pop 后同指纹重登记
        # 仍在 24h 窗内、不重告。淘汰仅「该指纹当轮不在场且 last_alert_at
        # 已超 24h」。随 tracked 注册表分区（_ALERT_HISTORY_SECTION_KEY）
        # 落盘，跨重启连续。
        self._alert_history: dict = {}
        # tracked 注册表持久化三态（与 untracked 注册表同构，evo-persist-
        # stray-tracked-registry 1.1）：``_tracked_registry_loaded`` 守卫每
        # 进程只载入一次（盘点开始时）；``_tracked_persisted_payload`` 缓存
        # 上次落盘序列化结果，收尾无变更不重写；「本轮禁写」哨兵
        # （``_tracked_persist_suppressed``，d055f002ec41 同款）＝载入遇
        # OSError/字节层损坏时置位，收尾跳过回写、本进程不覆写盘上完好
        # 文件，JSON 层真损坏不受此限（覆写自愈）。
        self._tracked_registry_loaded = False
        self._tracked_persisted_payload: "str | None" = None
        self._tracked_persist_suppressed = False
        # 静默窗抑制日志去重状态（1.2）：fp → (键, 计数, 上次留痕 ts)，
        # 形态对齐 _session_attr_dedup_log 三态（键＝路径排序文件集），
        # fp 键控独立槽（防多指纹互相抑制/误复位，与归因三态分槽同理）。
        # 进程内内存态，不做跨重启持久化：仅影响抑制日志频率，不影响告警
        # 发射与 suppressed_count 记账。
        self._suppressed_log_state: dict = {}
        # 会话归因留痕去重状态（evo-maintree-stray-attribution-log-dedup 1.1）：
        # 进程内内存态，不落 AdminStore（模块注释明令不新增 signal_type）。
        # ``_last_session_attr``＝上次留痕键 (路径排序文件集, 占用者会话
        # identity)：路径排序对齐 ``_fingerprint``「路径排序集」惯例，防调用方
        # 文件顺序抖动击穿去重；会话标识取 info.holders 首项 session 字典的
        # identity 字段（mergeback 会话 clue 构造同名、types.describe 渲染
        # 「会话=」同源），取不到用空串占位。``_attr_suppress_count``＝自上次
        # 留痕起被抑制的轮数；``_attr_last_log_ts``＝上次留痕时间戳
        # （time.time() 单调比较）。不做跨重启持久化：重启丢状态仅损失重启后
        # 首轮一条重复留痕（轻量——仅影响日志频率，不影响告警与升级节奏，
        # 与静默窗抑制日志去重槽 _suppressed_log_state 同一取舍）。
        self._last_session_attr: "tuple | None" = None
        self._attr_suppress_count = 0
        self._attr_last_log_ts = 0.0
        # keep 回退注记去重状态（两流各一槽，防互相抑制）：回退注记为静态
        # 文案（无文件身份），键去重不适用、按 60 分钟窗聚合即可；独立于
        # 上方三态留痕状态——那套被 ``_release_session_attr_if_gone`` 复位且
        # 与 R3 闭环绑定，混入回退态会在归因消失轮误触「解除」行。
        self._keep_fallback_tracked_ts = 0.0
        self._keep_fallback_untracked_ts = 0.0
        # untracked 流会话归因留痕去重状态（code-review e40837ad0250）：三态
        # 与 tracked 流同型、独立一套——untracked 探测流（
        # ``_untracked_attribution_probe``）与 tracked 流同题（会话归因命中
        # 逐轮无条件落 info 全量清单，同款日志放大形态），复用同款键去重 +
        # 60 分钟聚合窗；不并入 tracked 三态，那套被
        # ``_release_session_attr_if_gone`` 复位且与 R3 闭环绑定，untracked
        # 探测无解除单点，混账会互相抑制/误复位（与 keep 回退双槽同理）。
        # 同样不做跨重启持久化（取舍同上方 tracked 三态）。
        self._untracked_last_session_attr: "tuple | None" = None
        self._untracked_attr_suppress_count = 0
        self._untracked_attr_last_log_ts = 0.0

    # ── 基础 ────────────────────────────────────────────────────────────

    def _log(self, level: str, msg: str) -> None:
        if self._logger is None:
            return
        try:
            getattr(self._logger, level)("worktree_manager", msg)
        except Exception:  # noqa: BLE001 — 日志缺陷不阻断盘点
            pass

    @staticmethod
    def _iso(epoch: float) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))

    def _git(self, *args: str) -> "str | None":
        """只读 git 子进程：成功返回 stdout（str）；超时/不可用/非零退出码
        返回 None，调用方按放弃本轮处置。

        本方法与调用点均只发起读命令（status/diff）；任何会写工作区/索引/
        stash 栈的 git 操作都不允许出现在本模块（零触碰契约，见模块 docstring）。
        """
        try:
            res = subprocess.run(
                ["git", "-C", str(self.project_root), *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
        except (subprocess.TimeoutExpired, OSError):
            return None
        if res.returncode != 0:
            return None
        return res.stdout

    # ── 周期入口 ────────────────────────────────────────────────────────

    def sweep(self, running_run_ids=()) -> "dict | None":
        """单轮只读盘点。返回摘要 dict；None = 本轮放弃（锁忙/git 不可用）。

        整个盘点在 worktree_manager 主树锁上非阻塞 acquire（对齐
        ``reclaim_stale_autostash`` 的锁纪律）：锁被占用即放弃本轮，条目保留
        交下轮盘点。临界区内只调只读 git 与不取锁的识别函数。
        """
        lock = getattr(self.worktree_manager, "_main_tree_lock", None)
        if lock is None:
            self._log(
                "warning",
                "Stray WIP sweep skipped (worktree_manager has no "
                "_main_tree_lock; unexpected assembly)",
            )
            return None
        if not lock.acquire(blocking=False):
            self._log(
                "info",
                "Stray WIP sweep skipped (main tree lock busy: merge-back "
                "in progress)",
            )
            return None
        try:
            # 持久化时钟（evo-persist-stray-escalation 1.1/1.2）：盘点开始时
            # 载入（每进程一次，重启恢复 first_seen 与双档升级标记）；收尾
            # （含本轮放弃路径）惰性清理失效路径后按变更原子落盘。载入失败
            # fail-open（回退空表告警），落盘失败仅告警——持久化缺陷 MUST
            # NOT 放大成本轮盘点失败。唯一例外（code-review item
            # d055f002ec41）：载入遇 OSError/字节层损坏时置「本轮禁写」哨
            # 兵，收尾跳过落盘——空表 payload 覆写盘上可能完好的注册表＝
            # 永久丢失 first_seen 与双档升级标记，保留原文件（进程内不再
            # 重试载入，重启后由新进程重试）；
            # JSON 层真损坏仍覆写自愈。内层 finally 先于锁释放执行（落盘在
            # 持锁临界区内完成，写的是 .fenix/ 忽略区运行时文件，零触碰）。
            # tracked 注册表与静默窗台账同挂点同纪律（evo-persist-stray-
            # tracked-registry 1.1）：盘点开始载入（每进程一次）、内层
            # finally 收尾回写（含本轮放弃路径），OSError/字节层损坏置
            # tracked 版禁写哨兵、本进程不覆写盘上完好文件。
            self._load_untracked_registry()
            self._load_tracked_registry()
            # 认领分区跨进程合并（evo-untracked-stray-content-claim 1.1）：
            # claimed_dirs 的写者双通道之一在 dashboard 进程（认领裁决执行器
            # 经 register_claimed_dirs 直写盘上分区），本进程内存态须每轮
            # 盘点开始合并盘上新增，认领才能在下一轮盘点即生效（否则要等
            # daemon 重启才被载入路径看到）。
            self._merge_claimed_from_disk()
            try:
                return self._sweep_locked(running_run_ids)
            finally:
                self._prune_untracked_registry_stale_paths()
                if not self._untracked_persist_suppressed:
                    self._persist_untracked_registry()
                if not self._tracked_persist_suppressed:
                    self._persist_tracked_registry()
        finally:
            lock.release()

    def _sweep_locked(self, running_run_ids=()) -> "dict | None":
        """sweep 实现体，调用方必须已持有 _main_tree_lock。

        编排两路只读口径（add-verify-evidence-placement-contract 2.1）：
        tracked 散件流（``_tracked_sweep_locked``，盘点/归因/计时口径不变；
        告警门槛由一次性 escalated_at 改为 24h 静默窗、1.2 唯一行为改动，
        见该方法 4) 段注记；另有唯一历史例外：unborn HEAD 的 diff
        失败分支，见该方法 2) 段注记）+
        untracked 散件信号流（entry 级判定）。untracked 盘点插桩在 tracked
        空集早退**之前**——现行实现在 tracked 零改动时直接返回 clean，纯
        untracked 场景若在其后判定，信号永不触发。untracked 结果以附加键
        ``untracked``（子 dict）并入返回，既有键（status/files/fingerprint
        等）取值不变——tracked 口径零改动，消费方按增量键取用。
        """
        wm = self.worktree_manager
        # 1) tracked-only 脏判定（口径对齐 stash_guard._list_dirty_tracked_files，
        #    复用同一实现：porcelain 脏判定 / rename 两侧计入 / untracked 不计 /
        #    路径反转义）。-uall 一次取全量 stdout 供 1.5 untracked 流共用同一
        #    查询（tracked 解析跳过 ?? 行，口径不变），持锁临界区内同命令只跑
        #    一遍。空集直接返回（顺手复位注册表——改动全部消失）。
        status = self._git("status", "--porcelain", "-uall")
        if status is None:
            self._log(
                "warning",
                "Stray WIP sweep skipped (git status unavailable; "
                "conservative abandon, entries kept)",
            )
            return None
        # 1.2) 认领核销探测（evo-add-stray-wip-claim-reconcile 2.1）：消费端
        #      增量，插桩在 tracked/untracked 两流一切空集早退**之前**
        #      （evo-whitelist-tracked-patrol 1.1 同款红线——人工提交完指纹
        #      文件集后恰是 tracked 空集形态，插桩在后则核销目标时点永不
        #      执行）。探测失败按保守跳过（条目保留，行为等于现状），不
        #      阻断本轮盘点；只读 AdminStore 与只读 git，零触碰。
        self._claim_reconcile_locked(status)
        # 1.5) untracked 散件口径（2.1）：entry 级判定（porcelain -uall 逐文件
        #      展开），豁免 .fenix/ negation 放行项与已 ignore 路径。清单自身
        #      查询失败按放弃本轮（保守：条目保留，与 status 不可用同款处置）。
        #      check-ignore 批量通道一次取回、untracked 流与白名单脱落流
        #      （evo-whitelist-tracked-patrol 1.1）共用同一次查询——持锁临界
        #      区内同命令只跑一遍（与 status 共用同款纪律），两流各取各的
        #      判定（放行项此处豁免不计散件、彼处恰是检测目标），互不污染。
        #      该查询不可用按流解耦降级（code-review item a4b92c63a011）：仅
        #      放弃本轮 untracked 与白名单两流（untracked 置 None，两流注册表
        #      均不复位、条目保留交下轮），tracked 流只依赖 status/diff、与该
        #      查询无关，照常归因/计时/major 告警——不因 check-ignore 瞬时
        #      故障（index.lock 争用等）连带压制，git 过旧不支持 -n
        #      --non-matching 的恒失败退化也不再使 tracked major 告警无限期
        #      静默。
        stray_paths = _porcelain_untracked_paths(status)
        check_detail = (
            self._git_check_ignore_detail(stray_paths) if stray_paths else {}
        )
        if stray_paths and check_detail is None:
            self._log(
                "warning",
                "Stray WIP untracked/whitelist flows skipped (check-ignore "
                "inventory unavailable; conservative abandon, entries kept)",
            )
            untracked = None
        else:
            untracked = self._untracked_stray_entries(
                status_stdout=status, detail=check_detail
            )
            if untracked is None:
                self._log(
                    "warning",
                    "Stray WIP sweep skipped (untracked inventory unavailable; "
                    "conservative abandon, entries kept)",
                )
                return None
        # 与 identify_wip_occupant 同款防御（code-review item be32b52b6f91）：
        # 组装形态缺该方法（测试装配/未来重构拆分）时 AttributeError 会贯穿
        # sweep，此处按保守放弃本轮降级，维持「git 查询失败按放弃本轮」的
        # 流内容错一致性。
        list_dirty = getattr(wm, "_list_dirty_tracked_files", None)
        if not callable(list_dirty):
            self._log(
                "warning",
                "Stray WIP sweep skipped (_list_dirty_tracked_files unavailable; "
                "conservative abandon, entries kept)",
            )
            return None
        files = list(list_dirty(status_stdout=status))
        result = self._tracked_sweep_locked(files, running_run_ids)
        if result is None:
            # tracked 侧放弃本轮（diff 失败/识别器缺失）：tracked 条目保留
            # 交下轮、注册表不复位（保守不告警），以 ``tracked-abandoned``
            # 标记上抛（code-review item 577a6dcbb359）。白名单脱落流与
            # tracked 流解耦：status/check_detail 均已在手且不依赖 diff 与
            # 归因器，脱落是即时发射、无宽限的事故级 major 信号（c91213f
            # 事故 6 天未察实证等待机制不可用），diff 瞬时故障轮不再连带
            # 多压一轮其时效（同款解耦先例：1.5 check-ignore 降级轮已把
            # tracked 流从整轮放弃中解耦）。indexed 传缺省占位、由
            # _whitelist_signal 按放行候选在场自行查询（本分支不进入
            # untracked 流，无双查询面）；check-ignore 降级轮（detail 为
            # None）走 _whitelist_signal 既有 abandoned 语义，形态自洽。
            # untracked 散件流仍随轮放弃（条目保留交下轮，注册表不复位）。
            result = {"status": "tracked-abandoned"}
            result["whitelist_untracked"] = self._whitelist_signal(
                stray_paths, check_detail
            )
            return result
        # 1.55) 索引路径集一次取回（code-review item f13cb07aa95d）：``git
        #       ls-files -z`` 全量查询纳入「持锁临界区内同命令只跑一遍」共
        #       用纪律（与 status / check-ignore 批量明细同款）——放行候选
        #       （白名单脱落流）与目录型散件（首现归组流）同时在场的轮次
        #       不再重复跑两次全量子进程。仅在有消费面在场的轮次取回（两
        #       消费面分别以散件候选 / untracked 散件为输入），纯 tracked
        #       轮维持 ls-files 零开销，以缺省占位透传（白名单流放行候选
        #       空短路在先、首现流不进入，不会误按查询失败处置）；None＝
        #       查询失败，由消费面按各自既有语义处置（白名单流放弃本流、
        #       首现判定 abandoned）。check-ignore 降级轮（1.5 解耦注记）
        #       两消费面整流放弃，同轮跳过 ls-files 取回（沿用纯 tracked
        #       轮零开销口径）。
        indexed = (
            self._git_indexed_paths()
            if ((stray_paths or untracked) and check_detail is not None)
            else _INDEXED_PATHS_UNSET
        )
        # 1.6) 白名单脱落口径（evo-whitelist-tracked-patrol 1.1）：`!` 放行 +
        #      不在索引＝白名单脱落。插桩在 untracked 空集早退**之前**（与
        #      untracked 流插桩理由同款：早退不得吞掉本流判定），结果以附加键
        #      ``whitelist_untracked`` 并入返回。
        result["whitelist_untracked"] = self._whitelist_signal(
            stray_paths, check_detail, indexed
        )
        if untracked is None:
            # check-ignore 降级轮（1.5 解耦注记）：untracked 流整流放弃，注册
            # 表不复位（条目保留交下轮），tracked / 白名单结果照常上抛
            # （白名单流经 _whitelist_signal 既有 abandoned 语义处置）。
            return result
        if not untracked:
            self._reset_untracked_registry_absent(set())
            # 首现登记同款 absent 复位（evo-stray-first-sight-prevention 1.2）：
            # 零散件轮＝所有目录都不再贡献条目，整表复位——复位后再现视为
            # 新首现（proposal：目录消失走既有复位逻辑）。
            self._reset_first_sight_registry_absent(set())
            return result
        result["untracked"] = self._untracked_signal(
            untracked, running_run_ids, indexed
        )
        return result

    def _claim_reconcile_locked(self, status_stdout: str) -> None:
        """周期盘点挂认领核销探测（evo-add-stray-wip-claim-reconcile 2.1）。

        消费端增量（design D1/D2/D3）：对每个未核销的 maintree_stray_wip_
        stale 族 kind=SIGNAL 条目取指纹文件集（结构化字段 fingerprint_files
        优先、存量条目按 evidence 段回提取兜底，
        admin_store.stray_claim_fingerprint_files 单源），在本 sweeper
        project_root 内以只读 ``git log`` 判定「条目基线（created）之后
        存在覆盖全部指纹文件的提交（≥1 个，覆盖提交数不限）且工作区该
        集合 clean」，命中即经 AdminStore.auto_resolve_claim 批量核销
        （handled_by=CLAIM_RESOLVE_BY，resolve_note 回填最近覆盖提交 SHA
        与转向话术）。git 纪律对齐既有 ``git -C`` 只读口径，不跨仓。

        evo-stray-wip-escalation-claim-closeout 1.1：候选收集扩至同族未
        处理 escalation 条目——升级条目不独立判定，跟随本轮已判命中的
        signal 条目（文件集与 created 基线均复用 signal 条目）按 evidence
        「指纹=」段 token 关联降级注写（severity→info、close_cause 署名、
        「标的物已消解」注记含佐证提交 SHA；handled 保持 False 待人工
        确认，写回走 AdminStore.demote_escalations_for_claim）。关联不上
        已命中条目的升级条目维持保留。

        evo-alert-disposition-closure-linkage 1.3（R3）：候选收集再扩至同族
        未 handled 的 kind=DISPOSITION 条目（仅 aging 派生痕迹携带 alert_id
        指纹链）——处置痕迹不独立判定，按 disposition.alert_id → 同族
        escalation → 「指纹=」token 关联到本轮已命中 signal 后，将其 id 并入
        resolutions（store 侧 auto_resolve_claim 的 kind 门仅对该批 id 放宽），
        resolve_note 带覆盖提交 SHA 与人工追认位。admin 处置 pending/终态痕
        无 alert_id 指纹链，归处置收尾联动 / 滞留对账按 admin_run_id 收口，
        不纳入本路径；关联不上（alert_id 无对应 escalation / token 缺失 /
        源 signal 未命中）的 disposition 逐位保留（保守侧）。

        保守缺省（design D2）：文件集回提取失败 / created 不可解析 /
        git log 不可用 / store 不可读一律整流跳过（条目保留，行为等于
        现状）；部分入库或集合内仍脏逐位保留原状（升级节奏与人工队列
        可见性不变）。本探测是纯消费端增量：不改变任何盘点判定、注册表
        与本轮返回值。调用方（_sweep_locked）必须已持有主树锁。
        """
        from core.admin_store import (
            DISPOSITION,
            ESCALATION,
            SIGNAL,
            AdminStore,
            stray_claim_fingerprint_files,
        )

        try:
            store = AdminStore(self.project_root, logger=None)
            records = [
                rec
                for rec in store.read_all()
                if rec.get("kind") in (SIGNAL, ESCALATION, DISPOSITION)
                and rec.get("signal_type") == SIGNAL_TYPE
                and not rec.get("handled")
            ]
        except Exception:  # noqa: BLE001 — store 不可读按保守跳过，条目保留
            self._log(
                "warning",
                f"{SIGNAL_TYPE}: 认领核销探测跳过（AdminStore 不可读；"
                "保守跳过，条目保留）",
            )
            return
        candidates: list = []
        followers: list = []
        disp_followers: list = []
        esc_token_by_id: dict = {}
        probe_files: set = set()
        for rec in records:
            rid = rec.get("id")
            if not isinstance(rid, str) or not rid:
                continue
            if rec.get("kind") == ESCALATION:
                # evo-stray-wip-escalation-claim-closeout 1.1：同族升级条目
                # 只作跟随候选——不独立判定（文件集与 created 基线均复用
                # 其源 signal 条目，防「升级发射晚于认领提交时，覆盖提交
                # 早于 escalation 自身基线，按其重判永不命中」缝隙）。
                # 记录 id→指纹 token 映射供下方 disposition 跟随关联键
                # （1.3：aging 痕 alert_id → 同族 escalation → token）。
                followers.append(rec)
                esc_token_by_id[rid] = _stray_evidence_fp_token(
                    rec.get("evidence")
                )
                continue
            if rec.get("kind") == DISPOSITION:
                # evo-alert-disposition-closure-linkage 1.3：aging 派生
                # disposition 痕迹只作跟随候选——不独立判定、不进指纹探测
                # （disposition 不携带 fingerprint_files 文件集）；关联键在
                # 下方命中集合确定后解析（alert_id → escalation → token）。
                disp_followers.append(rec)
                continue
            files = {str(p) for p in stray_claim_fingerprint_files(rec)}
            if not files:
                # 回提取失败保守跳过（design D2 保守侧：不核销的代价是
                # 继续悬置（现状），误核销的代价是吞掉真问题）。
                continue
            base = _iso_to_epoch(rec.get("created"))
            if base is None:
                continue
            candidates.append(
                (rid, files, base, _stray_evidence_fp_token(rec.get("evidence")))
            )
            probe_files |= files
        if not candidates:
            return
        # 覆盖判定一问即答（design D1）：一次 git log 取回全部候选文件的
        # 触碰历史（多波覆盖＝多提交文件集并集覆盖，覆盖提交数不限）；
        # pathspec :(literal) 字面化（commit_stray_wip 执行器同款，防 glob
        # 元字符误匹配清单外路径）。
        log_out = self._git(
            "log",
            "--name-only",
            "--pretty=format:%x01%H %ct",
            "--",
            *(f":(literal){p}" for p in sorted(probe_files)),
        )
        if log_out is None:
            self._log(
                "warning",
                f"{SIGNAL_TYPE}: 认领核销探测跳过（git log 不可用；"
                "保守跳过，条目保留）",
            )
            return
        commits = _parse_commit_files(log_out)
        dirty = _porcelain_dirty_paths(status_stdout)
        resolutions: list = []
        hit_sha_by_token: dict = {}
        for rid, files, base, fp_token in candidates:
            if files & dirty:
                # 集合内仍有脏文件（含 untracked 出库散落形态）：逐位保留
                # （spec「未入库或仍脏不核销」，防半处置假闭环）。
                continue
            covered: set = set()
            latest_sha = ""
            for sha, cts, cfiles in commits:
                if cts <= base:
                    continue  # 只认条目基线之后的提交
                covered |= cfiles
                if not latest_sha and cfiles & files:
                    # git log 序最新在前：首个基线后触碰本条目文件的提交
                    # ＝最近覆盖提交（design D3 多波覆盖取最近覆盖提交 SHA）。
                    latest_sha = sha
            if not files <= covered:
                # 任一文件未被基线后提交覆盖（部分入库）：保留原状。
                continue
            resolutions.append(
                {
                    "id": rid,
                    "resolve_note": (
                        f"认领核销: 指纹文件集({len(files)})已全部被条目基线"
                        f"后提交覆盖（最近覆盖提交 {latest_sha}）；"
                        "人工已以提交认领主树直改形态，请确认是否仍需"
                        "建立 worktree 车道"
                    ),
                }
            )
            if fp_token:
                # 同族 escalation 跟随关联键（1.1）：命中 signal 的指纹
                # token → 最近覆盖提交 SHA（同 token 多命中取首个）。
                hit_sha_by_token.setdefault(fp_token, latest_sha)
        # evo-alert-disposition-closure-linkage 1.3（R3）：aging 痕迹跟随
        # 收口——disposition.alert_id → 同族 escalation → 「指纹=」token
        # 关联到本轮已命中 signal 后，将其 id 并入 resolutions（store 侧
        # auto_resolve_claim 的 kind 门仅对本批 id 放宽），注记带覆盖提交
        # SHA 与人工追认位（消费端自动收口与人工后续追认分离）。admin
        # 处置 pending/终态痕无 alert_id 指纹链，归处置收尾联动 / 滞留
        # 对账按 admin_run_id 收口，不纳入本路径；关联不上（alert_id 无
        # 对应 escalation / token 缺失 / 源 signal 未命中）逐位保留。
        for rec in disp_followers:
            token = esc_token_by_id.get(str(rec.get("alert_id") or ""))
            sha = hit_sha_by_token.get(token) if token else None
            if not sha:
                continue
            resolutions.append(
                {
                    "id": rec.get("id"),
                    "resolve_note": (
                        "处置痕迹收口: 同族告警条目认领复查命中（指纹文件集"
                        f"已全部被基线后提交覆盖，最近覆盖提交 {sha}）；"
                        "随指纹收编自动收口，待人工追认"
                    ),
                }
            )
        if not resolutions:
            return
        try:
            resolved = store.auto_resolve_claim(SIGNAL_TYPE, resolutions)
        except Exception:  # noqa: BLE001 — 核销写回失败不阻断盘点
            self._log(
                "warning",
                f"{SIGNAL_TYPE}: 认领核销写回失败（保守跳过，条目保留）",
            )
            return
        if resolved:
            self._log(
                "info",
                f"{SIGNAL_TYPE}: 认领核销 {resolved} 条已写回（指纹文件集"
                f"全部入库且集合 clean，候选 {len(resolutions)} 条）",
            )
        # evo-stray-wip-escalation-claim-closeout 1.1：同族升级条目跟随降级
        # （store 层写回见 AdminStore.demote_escalations_for_claim）。仅跟随
        # 本轮已判命中的 signal 条目——关联键 = evidence「指纹=」段 token
        # （升级条目发射时逐字拷贝源 signal evidence，见
        # _stray_evidence_fp_token）；关联不上（token 缺失 / 对应 signal
        # 未命中）逐位保留原状（design「同域多条 signal 部分命中时仅跟随
        # 已命中条目，未命中 signal 名下 escalation 保留原状」）。写回失败
        # 不阻断盘点（对齐上方核销写回保守面）。
        demotions: list = []
        for rec in followers:
            sha = hit_sha_by_token.get(
                _stray_evidence_fp_token(rec.get("evidence"))
            )
            if not sha:
                continue
            demotions.append(
                {
                    "id": rec.get("id"),
                    "resolve_note": (
                        "标的物已消解: 同族 signal 条目认领复查命中（指纹"
                        f"文件集已全部被基线后提交覆盖，佐证提交 {sha}）；"
                        "severity 降为 info 留痕，待人工确认后收口"
                    ),
                }
            )
        if not demotions:
            return
        try:
            demoted = store.demote_escalations_for_claim(SIGNAL_TYPE, demotions)
        except Exception:  # noqa: BLE001 — 降级写回失败不阻断盘点
            self._log(
                "warning",
                f"{SIGNAL_TYPE}: 升级条目降级注写失败（保守跳过，条目保留）",
            )
            return
        if demoted:
            self._log(
                "info",
                f"{SIGNAL_TYPE}: 认领复查命中后同族升级条目降级注写 "
                f"{demoted} 条（severity→info、handled 保持 False 待人工"
                f"确认，候选 {len(demotions)} 条）",
            )

    def _tracked_sweep_locked(
        self, files: list, running_run_ids=()
    ) -> "dict | None":
        """tracked 散件流（盘点/归因/计时口径不变；告警门槛一次性→24h 静默
        窗为 evo-persist-stray-tracked-registry 1.2 唯一行为改动，见 4) 段
        注记；唯一历史例外：unborn HEAD 的 diff
        失败分支，见 2) 段注记）：调用方必须已持有主树锁。"""
        wm = self.worktree_manager
        if not files:
            # 归因解除判定先行（文件消失迁移）：clean 早退到不了归因分支，
            # 见 _release_session_attr_if_gone（1.3 单点判定的消失分支调用）。
            self._release_session_attr_if_gone(False, files)
            self._reset_registry_absent(set())
            return {"status": "clean", "files": [], "fingerprint": ""}

        # 2) 内容指纹（D1）：路径排序集 + git diff HEAD 内容哈希。diff 对
        #    HEAD 求（含暂存+未暂存，与 porcelain tracked 口径一致）；diff
        #    失败按放弃本轮（保守：不建档不告警，条目保留交下轮）——唯一
        #    例外：unborn HEAD（新初始化、尚无任何提交）仓库里 diff HEAD 恒
        #    以 unknown revision 失败（_git 归一为 None，code-review item
        #    c83f6152a72a），以 ``git rev-list -n 1 --all`` 探测区分（输出为
        #    空＝无任何提交；探测失败不豁免，维持放弃），unborn 形态改对空
        #    树对象求 diff（无提交仓库下与 HEAD 口径等效、同样含暂存内容），
        #    不再连带放弃不依赖 HEAD 的 untracked/白名单/首现信号流
        #    （_sweep_locked 对 tracked None 仅上抛 tracked-abandoned 标记、
        #    白名单脱落流照常执行，577a6dcbb359 同款解耦）。
        diff = self._git("diff", "HEAD")
        treeish = "HEAD"
        if diff is None:
            probe = self._git("rev-list", "-n", "1", "--all")
            if probe is not None and not probe.strip():
                diff = self._git("diff", GIT_EMPTY_TREE_SHA)
                treeish = GIT_EMPTY_TREE_SHA
        if diff is None:
            self._log(
                "warning",
                "Stray WIP sweep skipped (git diff HEAD failed; "
                "conservative abandon, entries kept)",
            )
            return None
        # 二进制感知指纹补全（code-review item 9255bd1d2e39）：diff 文本对
        # 二进制文件只输出固定的「Binary files ... differ」行、与内容无关，
        # 二进制散件被反复改写时路径集与 diff 文本均不变、指纹恒定，宽限从
        # 旧 first_seen 继续累计（滞留时长高估、可能提前升级 major）。此处
        # 改以 numstat 识别二进制改动、逐文件内容 sha256 参与指纹——空补全
        # 段不追加哈希材料，纯文本集合指纹与既有值逐字节一致（既有注册表
        # 零扰动）。
        fp = self._fingerprint(
            files, diff, binary_content=self._binary_diff_content(treeish)
        )

        # 3) 机械归因（复用 identify_wip_occupant，不重造求交逻辑）：命中
        #    在飞实现车道 → 不计时不告警（归属期间不算散件滞留，既有计时
        #    条目复位——车道终态后若仍未提交则重新起算）；命中主树活交互
        #    会话 → 默认降级 info 留痕（不派 major、不触发 admin 代查，配置
        #    keep 回退现状）；零命中 → 按指纹维护 first_seen。
        identify = getattr(wm, "identify_wip_occupant", None)
        if not callable(identify):
            self._log(
                "warning",
                "Stray WIP sweep skipped (identify_wip_occupant unavailable)",
            )
            return None
        info = identify(files, list(running_run_ids or []))
        now = time.time()
        session_attributed = info.holder and info.is_session_attribution()
        # 归因解除单点判定（1.3）：挂在归因分支之前，MUST NOT 依赖归因分支
        # 被执行——占用者整体清空时 info.holder 为假（session_attributed=
        # False）、归因迁至在飞车道时 is_session_attribution() 为假，两种
        # 迁移归因分支都不进入、键比较不发生；宽限升级处置接管前必经「归因
        # 消失轮」（会话归因散件每轮被 pop/复位、不入 first_seen 注册表，
        # 自身永不升级），由本判定覆盖。
        self._release_session_attr_if_gone(bool(session_attributed), files)
        if info.holder and not session_attributed:
            self._registry.pop(fp, None)
            self._reset_registry_absent({fp})
            return {
                "status": "holder",
                "files": files,
                "fingerprint": fp,
                "holder_run_ids": info.holder_run_ids(),
            }
        if session_attributed and session_attribution_action(self._config) != "keep":
            # 会话归因散件降级 info 留痕（2.1）：计时/复位与在飞车道命中
            # 分支同型（pop 计时条目、指纹消失即复位）。留痕走盘点结构化
            # 返回值与既有日志通道，MUST NOT 新增 AdminStore signal_type
            # （免 admin_monitor 三表登记缺口——漏登记则落 store 后无人摄取）。
            self._registry.pop(fp, None)
            self._reset_registry_absent({fp})
            session = next(iter(info.holders), {}).get("session") or {}
            # 留痕三态（1.2，evo-maintree-stray-attribution-log-dedup）：键＝
            # (路径排序文件集, 占用者会话 identity)。键变化（首次/文件集变化/
            # 占用者变化）落全量行（沿用现文案）；键稳定且距上次留痕满 60
            # 分钟落 1 条聚合行（含重复计数）；其余轮次静默计数——归因结论
            # 稳定时不再逐轮重写同一行（5 天 5267 条、字节占比 57.9% 实证）。
            # 去重判定与聚合窗单源在 _session_attr_dedup_log（code-review
            # item 5132d70c62ac，untracked 探测流同款同实现）；状态槽仍本流
            # 独立——被 _release_session_attr_if_gone 复位且与 R3 闭环绑定。
            (
                self._last_session_attr,
                self._attr_suppress_count,
                self._attr_last_log_ts,
            ) = self._session_attr_dedup_log(
                (
                    self._last_session_attr,
                    self._attr_suppress_count,
                    self._attr_last_log_ts,
                ),
                files,
                session,
                now,
                (
                    f"主树散件 WIP 归因到主树活交互会话，降级 info 留痕（不派"
                    f" major 不触发 admin 代查）: {', '.join(files)}; "
                    f"{info.describe()}"
                ),
            )
            return {
                "status": "session-attributed",
                "files": files,
                "fingerprint": fp,
                "session_signals": list(session.get("signals") or []),
            }
        # 落入无主流形的两种情况共用既有宽限升级流：真零命中，或会话归因被
        # 配置 keep 回退（视同零命中走现状行为——配置事故/人工回退保守方向）。
        if session_attributed:
            # keep 回退注记按 60 分钟窗聚合（与 2.1 三态留痕同题同纪律）：
            # 配置 keep 且散件持续被归因时不再逐轮重写同一行，配置事故日志
            # 量由线性放大变有界。
            if (
                now - self._keep_fallback_tracked_ts
                >= SESSION_ATTRIBUTION_LOG_WINDOW_SECONDS
            ):
                self._keep_fallback_tracked_ts = now
                self._log(
                    "info",
                    "会话归因散件按 admin.maintree_session_attribution_action=keep "
                    "回退现状行为（视同零命中走无主宽限升级）",
                )

        entry = self._registry.get(fp)
        if entry is None:
            entry = {
                "first_seen": now,
                "first_seen_iso": self._iso(now),
                "files": files,
                "escalated_at": "",
            }
            self._registry[fp] = entry
        else:
            # 指纹不变沿用原 first_seen（D1：mtime 不可信，绝不归零重计）；
            # 仅刷新文件快照供告警 evidence 取最新清单。
            entry["files"] = files

        # 4) 宽限耗尽 → major 告警（同指纹 24h 滚动静默窗去重，
        #    evo-persist-stray-tracked-registry 1.2）：候选轮查
        #    ``alert_history[fp]``——无记录 → 发告警并记台账（last_alert_at=
        #    now、suppressed_count=0）；有记录且距上次告警不足 24h → 抑制
        #    （MUST NOT 写 AdminStore、MUST NOT 唤起 admin run，仅
        #    suppressed_count += 1 与 60 分钟聚合 info）；满 24h → 正常重告
        #    并在 evidence 携带累计抑制轮数（与 _prior_stray_rounds 复发轮
        #    数分列），随后刷新台账。escalated_at 仍写入/持久化（审计与既有
        #    断言兼容）但不再是告警门槛——持久化的 escalated_at 若继续禁告
        #    会把 24h 边界永久锁死（重启后满窗可再告的语义不可达）。台账缺
        #    last_alert_at（异常形态）按 0 处理＝满窗重告，不静默吞告警。
        #    AdminStore 拒写（_write_alert False）不记台账、escalated_at 不
        #    落、下轮重试（既有「告警不静默蒸发」语义）。
        grace = grace_minutes(self._config)
        elapsed_min = (now - entry["first_seen"]) / 60.0
        alerted = False
        if elapsed_min >= grace:
            hist = self._alert_history.get(fp)
            if hist is not None and (
                now - float(hist.get("last_alert_at") or 0.0)
                < ALERT_SILENCE_WINDOW_SECONDS
            ):
                # 抑制轮：仅累计台账计数与聚合日志，AdminStore 零写入、
                # sweep 返回 status 维持 orphan-timed（返回键集不变）。
                hist["suppressed_count"] = (
                    int(hist.get("suppressed_count") or 0) + 1
                )
                self._suppress_dedup_log(
                    fp,
                    files,
                    now,
                    (
                        f"{SIGNAL_TYPE}: 主树散件 WIP 同指纹静默窗抑制（距"
                        f"上次告警不足 24h，不重告、不写 AdminStore、不唤起"
                        f" admin run，仅累计抑制轮数）: {', '.join(files)}"
                    ),
                )
            else:
                suppressed_rounds = (
                    int(hist.get("suppressed_count") or 0) if hist else 0
                )
                if self._write_alert(
                    entry,
                    fp,
                    info,
                    grace,
                    elapsed_min,
                    silence_suppressed_rounds=suppressed_rounds,
                ):
                    entry["escalated_at"] = self._iso(now)
                    self._alert_history[fp] = {
                        "last_alert_at": now,
                        "suppressed_count": 0,
                    }
                    # 重告后清抑制日志槽：下个静默窗的抑制从全量行重新起算
                    # （键比较不残留旧窗状态）。
                    self._suppressed_log_state.pop(fp, None)
                    alerted = True

        # 5) 状态复位：指纹不再出现的条目清除（不告警不残留）。
        self._reset_registry_absent({fp})
        return {
            "status": "alerted" if alerted else "orphan-timed",
            "files": files,
            "fingerprint": fp,
            "first_seen_iso": entry["first_seen_iso"],
            "grace_minutes": grace,
            "elapsed_minutes": round(elapsed_min, 3),
        }

    def _release_session_attr_if_gone(
        self, session_attributed: bool, files: list
    ) -> None:
        """会话归因解除单点判定（evo-maintree-stray-attribution-log-dedup 1.3）。

        上轮已留痕而本轮归因不在场（not session_attributed 或 files 为空）→
        补一条解除行并清去重状态（``_last_session_attr`` 置空、抑制计数清
        零）；解除后同会话再归因键与解除前同值，因键已清判「与上次不同」，
        自然按首次落全量行（R3 闭环，防被抑制计数吞掉）。files 为空的 clean
        早退到不了归因分支，该分支以 ``session_attributed=False`` 先行调用
        （文件消失迁移）；调用点共两处，判定条件单点在本方法。
        """
        if self._last_session_attr is None:
            return
        if session_attributed and files:
            return
        self._log(
            "info",
            "主树散件 WIP 会话归因解除（文件集消失/占用者清空/归因迁移，"
            f"去重状态复位）: {', '.join(self._last_session_attr[0])}",
        )
        self._last_session_attr = None
        self._attr_suppress_count = 0

    def _session_attr_dedup_log(
        self,
        state: "tuple[tuple | None, int, float]",
        paths: list,
        session: dict,
        now: float,
        full_line: str,
    ) -> "tuple[tuple | None, int, float]":
        """会话归因留痕三态去重单源（tracked/untracked 两流共用，code-review
        item 5132d70c62ac）。

        留痕三态（evo-maintree-stray-attribution-log-dedup 1.2，两流同纪律）：
        键＝(路径排序文件集, 占用者会话 identity)。键变化（首次/文件集变化/
        占用者变化）落全量行（``full_line`` 由调用方拼装、两流文案各异）；
        键稳定且距上次留痕满 ``SESSION_ATTRIBUTION_LOG_WINDOW_SECONDS`` 落
        1 条聚合行（含重复计数）；其余轮次静默计数。计数先行自增：聚合行
        N＝自上次留痕以来的归因观测轮数（含本轮）。日志分级两流同为 info。

        ``state`` 三元组＝(上次留痕键, 抑制计数, 上次留痕时间戳)。两流状态
        槽各自独立（tracked 流那套被 ``_release_session_attr_if_gone`` 复位
        且与 R3 闭环绑定，untracked 探测无解除单点，混账会互相抑制/误复位），
        故状态经参数传入、返回新三元组由调用方回写各自槽位——单源化只收口
        判定逻辑，不收口状态归属。
        """
        key = (
            tuple(sorted(str(p) for p in paths)),
            str(session.get("identity") or ""),
        )
        last_key, count, last_ts = state
        count += 1
        if key != last_key:
            self._log("info", full_line)
            return key, 0, now
        if now - last_ts >= SESSION_ATTRIBUTION_LOG_WINDOW_SECONDS:
            self._log(
                "info",
                f"近 1h 重复归因 {count} 次，归因未变: {', '.join(paths)}",
            )
            return last_key, 0, now
        return last_key, count, last_ts

    def _suppress_dedup_log(
        self, fp: str, files: list, now: float, full_line: str
    ) -> None:
        """静默窗抑制聚合 info 日志（evo-persist-stray-tracked-registry 1.2）。

        形态对齐 _session_attr_dedup_log 三态（键＝路径排序文件集）：键变化
        （首次/文件集变化）落全量行（``full_line`` 由调用方拼装）；键稳定且
        距上次留痕满 ``SESSION_ATTRIBUTION_LOG_WINDOW_SECONDS``（60 分钟）
        落 1 条聚合行（含累计计数）；其余轮次静默计数。抑制轮以盘点节拍
        高频重复，逐轮重写同一行会重演归因留痕日志放大（5 天 5267 条、
        字节占比 57.9% 实证）。状态槽以 fp 键控独立（``_suppressed_log_state``，
        防多指纹互相抑制/误复位，与归因三态分槽同理）；进程内内存态，仅
        影响日志频率，不影响告警发射与台账 suppressed_count 记账。
        """
        key = tuple(sorted(str(p) for p in files))
        last_key, count, last_ts = self._suppressed_log_state.get(
            fp, (None, 0, 0.0)
        )
        count += 1
        if key != last_key:
            self._log("info", full_line)
            self._suppressed_log_state[fp] = (key, 0, now)
            return
        if now - last_ts >= SESSION_ATTRIBUTION_LOG_WINDOW_SECONDS:
            self._log(
                "info",
                f"静默窗抑制近 1h 累计 {count} 轮（同指纹 24h 内持续静默，"
                f"不重告不唤起）: {', '.join(files)}",
            )
            self._suppressed_log_state[fp] = (key, 0, now)
            return
        self._suppressed_log_state[fp] = (key, count, last_ts)

    # ── 指纹 / 注册表 ───────────────────────────────────────────────────

    @staticmethod
    def _fingerprint(files: list, diff_head: str, binary_content: str = "") -> str:
        """改动集指纹（D1）：路径排序集 + ``git diff HEAD`` 内容哈希。

        ``git diff HEAD`` 对 HEAD 求，含暂存+未暂存——纯 ``git diff`` 对纯
        暂存态散件为空、哈希会退化为空串哈希，故不用。路径集与内容哈希用
        NUL 分隔，防「文件列表拼接歧义」撞指纹。

        ``binary_content``（可选，code-review item 9255bd1d2e39）：二进制
        改动文件的逐文件内容 sha256 补全段（``_binary_diff_content`` 供给）
        ——diff 文本对二进制只输出固定一行、与内容无关，不补全则二进制散件
        内容演化不改指纹、宽限不重计。空串不追加任何哈希材料，纯文本集合
        指纹与既有值逐字节一致。
        """
        h = hashlib.sha256()
        h.update("\x00".join(sorted(str(p) for p in files)).encode("utf-8"))
        h.update(b"\x00\x00")
        h.update(diff_head.encode("utf-8"))
        if binary_content:
            h.update(b"\x00")
            h.update(binary_content.encode("utf-8"))
        return h.hexdigest()

    def _binary_diff_content(self, treeish: str) -> str:
        """二进制改动的指纹补全段（code-review item 9255bd1d2e39）。

        ``git diff <treeish>`` 对二进制文件只输出固定文本
        ``Binary files a/x and b/x differ``、与实际内容无关，D1「内容演化使
        指纹变化从而重置计时」的意图对二进制散件失效。本助手以
        ``git diff --numstat <treeish>`` 识别二进制改动（added/deleted 两列
        均为 ``-``），改读工作区内容 sha256 参与 ``_fingerprint``——内容
        演化改变指纹、宽限重起。numstat 路径列对 rename/copy 条目输出
        显示形（``old.bin => new.bin`` 或 brace 形 ``dir/{old => new}/file``）
        而非真实路径，须先经 ``_numstat_rename_dst`` 解析出目的端再读盘
        （code-review item e170743ae020：显示形直读则 os.stat 恒 OSError、
        恒定占位令 rename 后内容演化不改指纹、宽限从旧 first_seen 续算）。
        读盘口径对齐 ``_untracked_fingerprint``：先 lstat 判普通文件（防
        管道/设备文件挂起哈希循环；不跟随符号链接，指向仓库外普通文件的
        链接按非普通文件取 unreadable 占位、不越界读盘，item
        d05e3b49db73），OSError 按 unreadable 占位（真实路径解析后占位
        只剩真实不可读的盘上态，该文件下轮指纹自然变化、计时重起，不虚构
        内容哈希）。

        numstat 查询失败或无二进制改动返回空串——``_fingerprint`` 对空串
        不追加哈希材料，指纹与既有值一致（既有注册表零扰动；查询失败退化
        回 diff-only 旧口径，不放大成本轮放弃）。
        """
        # quotePath 反转义单源直引 core.git_text（code-review 38f6bf04e517，
        # 与 _porcelain_untracked_paths 同改）；别名沿用旧名，调用点零改动。
        from core.git_text import unquote_git_path as _unquote_git_path

        numstat = self._git("diff", "--numstat", treeish)
        if numstat is None:
            return ""
        rels: list = []
        for line in numstat.splitlines():
            cols = line.split("\t")
            if len(cols) >= 3 and cols[0] == "-" and cols[1] == "-":
                # rename/copy 条目路径列是显示形（``src => dst`` 或
                # ``dir/{old => new}/file``）而非真实路径，先解析出目的端
                # （否则 os.stat 恒失败、恒定 unreadable 占位使 rename 后
                # 二进制内容演化不改指纹，item e170743ae020），再走
                # quotePath 引号形还原（unquote_git_path 对无引号行幂等，
                # 与 porcelain 解析同口径），供下方按真实路径读盘。
                path = cols[2]
                if " => " in path:
                    path = _numstat_rename_dst(path)
                rels.append(_unquote_git_path(path))
        if not rels:
            return ""
        parts: list = []
        for rel in rels:
            digest = hashlib.sha256()
            try:
                # code-review item d05e3b49db73: lstat 不跟随符号链接，与
                # _untracked_fingerprint（d0bc909897b8）口径一致——指向仓库外
                # 文件的链接按非普通文件取 unreadable 占位，不跨界读盘。
                if not stat.S_ISREG(os.lstat(self.project_root / rel).st_mode):
                    content_fp = "unreadable"
                else:
                    with open(self.project_root / rel, "rb") as fh:
                        for chunk in iter(lambda: fh.read(65536), b""):
                            digest.update(chunk)
                    content_fp = digest.hexdigest()
            except OSError:
                content_fp = "unreadable"
            parts.append(f"{rel}={content_fp}")
        return "\x00".join(sorted(parts))

    def _reset_registry_absent(self, current_fingerprints: set) -> None:
        """清除指纹不再出现的注册表条目（1.5 状态复位：不告警不残留）。

        静默窗台账分账（evo-persist-stray-tracked-registry 1.2）：本复位只
        清计时条目；台账仅按「该指纹当轮不在场且 last_alert_at 已超 24h」
        淘汰（``_evict_alert_history_absent``）——在飞车道命中/会话归因
        分支 pop 计时条目与指纹消失清除都 MUST NOT 动 24h 静默窗内的台账
        条目（归因瞬时 pop 后同指纹重登记仍在窗内、不重告）；散件提交/
        还原后计时条目照旧清除。
        """
        for fp in [k for k in self._registry if k not in current_fingerprints]:
            del self._registry[fp]
        self._evict_alert_history_absent(current_fingerprints)

    def _evict_alert_history_absent(self, current_fingerprints: set) -> None:
        """静默窗台账淘汰（evo-persist-stray-tracked-registry 1.2）。

        仅淘汰「当轮不在场且距上次告警已满静默窗（24h）」的台账条目：窗内
        条目一律保留（含 pop/复位路径下的当轮在场指纹）；超窗且不在场才
        删——台账不随计时条目生命周期蒸发，也不无限累积。淘汰时顺带清该
        指纹的抑制日志去重槽（内存态，防陈旧键抑制下次全量行）。
        """
        now = time.time()
        for fp in [
            k for k in self._alert_history if k not in current_fingerprints
        ]:
            hist = self._alert_history[fp]
            if (
                now - float(hist.get("last_alert_at") or 0.0)
                >= ALERT_SILENCE_WINDOW_SECONDS
            ):
                del self._alert_history[fp]
                self._suppressed_log_state.pop(fp, None)

    # ── untracked 散件口径（add-verify-evidence-placement-contract 2.1）──

    def _untracked_stray_entries(
        self,
        status_stdout: "str | None" = None,
        detail: "dict[str, str] | None" = None,
    ) -> "list[str] | None":
        """untracked 散件清单（entry 级，已豁免放行项与 ignore 路径）。

        - ``git status --porcelain -uall``：untracked 逐文件展开（目录不折叠
          成 ``dir/``），entry 级判定由此保证——混合目录里已 tracked 条目不
          出现在 untracked 清单（verify-evidence/ 内已 tracked 条目不误报）；
        - 豁免①：``.fenix/`` negation 放行项——``git check-ignore -v -n
          --non-matching`` 对被 ``!`` 否定规则显式放行的路径输出以 ``!`` 开头
          的规则行（如 ``!.fenix/verify.yaml``，实测样本：.fenix/ 为混合目录
          时放行项恰恰以 ``??`` 形态出现在 porcelain 里），这是「框架有意
          放行的运行时状态文件」的机械判据，零 .gitignore 自解析；
        - 豁免②：已 ignore 路径——porcelain 缺省不列 ignored，check-ignore
          复核兜底（非 ``!`` 规则命中的同样不计）；
        - 无任何忽略规则的 ``.fenix/`` 证据散件**不豁免**（design 风险条目：
          契约不依赖消费项目忽略规则成立，此类散件由本信号兜底可见性）。

        Args:
            status_stdout: 已取回的 ``git status --porcelain -uall`` stdout，
                传入时跳过子进程直接解析——``_sweep_locked`` 持锁临界区内
                tracked 流与 untracked 流共用同一次查询、同命令只跑一遍
                （与 ``_list_dirty_tracked_files(status_stdout=...)`` 同款手法）。
            detail: 已取回的 check-ignore 批量明细（``_git_check_ignore_detail``
                返回形态）——``_sweep_locked`` 内 untracked 流与白名单脱落流
                共用同一次 check-ignore 查询（同命令只跑一遍）；缺省 None 时
                自行查询（独立调用形态保持可用）。

        git 查询失败返回 None（调用方按放弃本轮处置，条目保留）。check-ignore
        以 --stdin 批量一次调用（散件多时避免逐路径子进程，``-z`` NUL 分隔
        口径见 ``_git_check_ignore_detail``）；``-n --non-matching`` 保证每个
        输入路径都有输出记录（未匹配记录 pattern 段为空串），按记录回映射、
        不依赖顺序。
        """
        if status_stdout is None:
            status_stdout = self._git("status", "--porcelain", "-uall")
            if status_stdout is None:
                return None
        paths = _porcelain_untracked_paths(status_stdout)
        if not paths:
            return []
        if detail is None:
            detail = self._git_check_ignore_detail(paths)
            if detail is None:
                return None
        entries = []
        for p in paths:
            pattern = detail.get(p)
            if pattern is None:
                # check-ignore 未回该路径（异常形态）→ 保守不计入（宁漏勿误报）
                continue
            if not pattern:
                entries.append(p)  # 无规则命中＝真散件
            # 非 ``!`` 规则命中＝已 ignore（豁免②）；``!`` 开头＝negation
            # 放行项（豁免①）——两者都不计入。
        return sorted(entries)

    def _git_check_ignore_detail(self, paths: list) -> "dict[str, str] | None":
        """批量 ``git check-ignore -z -v -n --non-matching --stdin``。

        返回 路径 → 匹配规则（未匹配记录归一为空串）；check-ignore 退出码
        语义特殊（0=存在 ignored，1=全部未 ignored），1 是合法终态——与
        ``_git`` 的「非零即失败」不同，此处只把超时/不可用/128 视为失败返回
        None。-z（code-review item 1871c70f1a6f）：输入输出均 NUL 分隔，输出
        为 ``<source> <NUL> <linenum> <NUL> <pattern> <NUL> <pathname>
        <NUL>`` 四字段记录（pattern 段自带 ``!``/``/`` 修饰，未匹配记录为
        三空字段），pathname/pattern 均原文输出、不经 core.quotePath C 转
        义，回显键与输入真实路径恒等。取代旧逐行口径（``-c
        core.quotePath=false`` + 制表符右锚切分 + ``:<行号>:`` 正则切段，
        item 17e26b92199c / 92b0668114e5 / 589a995c72c6）：quotePath=false
        只豁免高位字节，路径含双引号/反斜杠/控制字符时回显仍是 C 转义形、
        回显键与真实路径恒不等——untracked 散件流对取不到 detail 的路径按
        异常形态保守剔除、白名单脱落流 ``!`` 放行判据恒 False，被 ``!``
        规则放行的该类脱落路径静默漏报；-z 记录下 source/linenum 独立成
        字段，冒号与制表符两类切分歧义一并消解。``-n --non-matching`` 保证
        每个输入路径恰有一条输出记录，按记录回映射、不依赖顺序。两个消费
        面同享正确 pattern。
        """
        try:
            res = subprocess.run(
                [
                    "git", "-C", str(self.project_root),
                    # -z（code-review item 1871c70f1a6f）：输入输出均 NUL 分隔、
                    # 输出路径不经 core.quotePath C 转义，免行内制表符/冒号
                    # 切分歧义（旧逐行口径的回显失配形态见 docstring）。
                    "check-ignore", "-z", "-v", "-n", "--non-matching", "--stdin",
                ],
                input="\0".join(paths),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
        except (subprocess.TimeoutExpired, OSError):
            return None
        if res.returncode not in (0, 1):
            return None
        detail: dict = {}
        # 四字段 NUL 记录：<source>/<linenum>/<pattern>/<pathname>，各字段
        # 后随一个 NUL——stdout 恰以 NUL 收尾、split 末项为空串，去尾后按
        # 步长 4 解构完整记录（尾段残缺记录被上界自然截除）：pathname 段
        # 作键、pattern 段（含未匹配空串）作值。
        records = res.stdout.split("\0")[:-1]
        for i in range(0, len(records) - 3, 4):
            detail[records[i + 3]] = records[i + 2]
        return detail

    def _untracked_signal(
        self, entries: list, running_run_ids=(), indexed=_INDEXED_PATHS_UNSET
    ) -> dict:
        """untracked 散件滞留信号流（2.1）：阈值闸门 + 宽限计时 + 一次性告警。

        记账/复位复用 tracked 形态（first_seen 注册表、同指纹一次性、指纹
        消失自动复位），注册表独立（``_untracked_registry``）。阈值
        （``admin.maintree_untracked_stray_threshold``，缺省 5）之下不告警
        但照常建档计时（两级指纹的路径级，零文件读盘）；越过阈值升级为
        内容级完整指纹，升级当刻 fp 变化、计时自然重起，此后稳定期内沿用
        原 first_seen 不重计。宽限复用
        ``admin.maintree_stray_wip_grace_minutes``
        （同族同语义，不膨胀配置面）。只告警不处置：info 级 AdminStore 留痕，
        不派 major、不唤起人工。

        越阈归因探测（evo-stray-untracked-session-attribution 1.1）：越过
        阈值后、宽限判定前调用 ``identify_wip_occupant``（与 tracked 流同一
        归因器、同一判据），命中即复位宽限计时、降级留痕、不升级——交互
        会话在写的 untracked WIP 不再与真散件同流；低于阈值早退分支不调用
        归因器（零子进程开销）。

        Args:
            entries: untracked 散件路径清单。
            running_run_ids: 在飞 run_id 列表，透传给越阈后的归因探测（与
                tracked 流同一入参口径；低于阈值时不消费）。
            indexed: 已取回的 ls-files 全量索引路径集（``_sweep_locked`` 同
                轮一次取回、经参数下发，code-review item f13cb07aa95d）；
                缺省占位时自行查询（独立调用形态保持可用），透传给首现
                归组。

        Returns: 子 dict（并入 sweep 返回的 ``untracked`` 键）：status 取
        ``below-threshold`` / ``timed`` / ``alerted`` / ``escalated`` /
        ``session-attributed`` / ``holder-attributed``（后两个归因命中态
        复位计时、不进宽限告警与升级判定）/ ``claimed-clean``（认领登记
        剔除后零剩余条目，evo-untracked-stray-content-claim 1.1）。七个返回
        分支的返回契约对称，均携带 ``first_sight`` 子 dict（code-review item
        26ab89c5709f）；发生认领剔除的分支另带 ``claimed_note`` 注记。
        """
        # 认领登记剔除（evo-untracked-stray-content-claim 1.1）：建档计时之前
        # 按 claimed 目录前缀集剔除——认领条目不进阈值计数、不建档计时、不进
        # 首现归组（下游 _untracked_first_sight 只看剩余条目），归因探测与
        # 宽限/升级时钟语义零改动（被剔除条目从未进入本轮判定）。剔除注记
        # 随告警 evidence 下发（「已认领登记（<claimed_at>）」），供人工判读
        # 「条目数为何小于告警面清单」。全部条目被剔除＝视同零散件轮（与
        # _sweep_locked 零散件早退同款双表复位语义，返回 claimed-clean 态）。
        claimed_note = ""
        if self._claimed_dirs:
            entries, excluded_claimed = self._filter_claimed_entries(entries)
            if excluded_claimed:
                claimed_note = self._claimed_exclusion_note(excluded_claimed)
        if not entries:
            self._reset_untracked_registry_absent(set())
            self._reset_first_sight_registry_absent(set())
            return {
                "status": "claimed-clean",
                "files": [],
                "count": 0,
                "threshold": untracked_stray_threshold(self._config),
                "first_sight": {"status": "clean", "dirs": [], "prompted": []},
                "claimed_note": claimed_note,
            }
        threshold = untracked_stray_threshold(self._config)
        count = len(entries)
        below_threshold = count < threshold
        # 两级指纹（常态开销收敛）：低于阈值仅按路径排序集建档计时（零文件
        # 读盘，IO 与散件内容规模解耦）；越过阈值升级为含内容 sha256 的完整
        # 指纹。级别切换改变 fp → 升级当刻计时自然重起（语义损失可控），
        # 同级别稳定期内沿用原 first_seen 不重计（与 tracked 流 D1 同款）。
        # 成本注记（code-review item c0420957589a）：内容级指纹在 sweep 持有
        # _main_tree_lock 的临界区内逐文件全量读盘，耗时随集合总体积线性
        # （集合可合法增长到升级体积阈值量级，缺省 500MB，见
        # DEFAULT_UNTRACKED_ESCALATION_BYTES），大体量越阈集合每轮盘点都会
        # 拉长与 merge-back 写互斥的主树锁持有时间（口径同 _git_indexed_paths
        # 对 ls-files 的明示成本注记）。未做降频缓释：内容级指纹是「同内容
        # 滞留 vs 持续演化」区分与级别切换重计时的判定数据源，任何按轮次/
        # TTL 的降频都会改变检测及时性语义；锁外哈希则需重排 sweep 锁契约
        # 并引入盘点-哈希竞态——成本在此明示，缓释与否供后续权衡。
        fp = self._untracked_fingerprint(
            entries, include_content=not below_threshold
        )
        now = time.time()
        entry = self._untracked_registry.get(fp)
        if entry is None:
            entry = {
                "first_seen": now,
                "first_seen_iso": self._iso(now),
                "files": list(entries),
                "escalated_at": "",
                # 双档标记建条即占位（evo-persist-stray-escalation 1.1：
                # 持久化条目与内存条目同构，空串＝未标记）。
                "escalated_signal_at": "",
            }
            self._untracked_registry[fp] = entry
        else:
            # 指纹不变沿用原 first_seen（与 tracked 流 D1 同款：不归零重计）；
            # 仅刷新文件快照供告警 evidence 取最新清单。
            entry["files"] = list(entries)
        self._reset_untracked_registry_absent({fp})

        # 首现判定（evo-stray-first-sight-prevention 1.1）：插桩在
        # below_threshold 早退**之前**——低于 entry 阈值的目录型集合同样
        # 提示（below_threshold 静默缺口正是本判定的填补对象）；与既有
        # 阈值/宽限/升级判定完全解耦（提示不启动升级时钟、不改 status
        # 语义，各返回分支均带 ``first_sight`` 子 dict 供消费方取用）。
        first_sight = self._untracked_first_sight(entries, indexed=indexed)

        if below_threshold:
            return {
                "status": "below-threshold",
                "files": list(entries),
                "count": count,
                "threshold": threshold,
                "fingerprint": fp,
                "first_sight": first_sight,
                "claimed_note": claimed_note,
            }
        # 越阈归因探测（evo-stray-untracked-session-attribution 1.1）：命中
        # （会话归因 / 在飞车道 holder）即复位计时并返回命中态，本轮不进宽限
        # 告警与升级判定；零命中（含 keep 回退）返回注记，维持现状宽限升级
        # 流，注记随升级 evidence 下发供 admin 处置侧判读。
        attributed, attribution_note = self._untracked_attribution_probe(
            entries, fp, threshold, running_run_ids
        )
        if attributed is not None:
            # 归因命中两分支（holder-attributed / session-attributed）同样补带
            # ``first_sight`` 子 dict（code-review item 26ab89c5709f）：与其余
            # 四个返回分支的返回契约对称——probe 的返回 dict 在此统一补键，
            # 避免按既有键形态强取的消费方在归因命中轮 KeyError / 静默取不到
            # 首现提示结果。
            attributed["first_sight"] = first_sight
            if claimed_note:
                attributed["claimed_note"] = claimed_note
            return attributed
        grace = grace_minutes(self._config)
        elapsed_min = (now - entry["first_seen"]) / 60.0
        # 体积采集（evo-stray-untracked-escalation 1.1）：越过阈值后在册集合
        # 每轮 stat 级采集体积（design 成本 containment：不在全量散件上每轮
        # du——entry 阈值门控后在册集合规模小，stat 成本可负担）。采集独立于
        # 滞留时长：MUST NOT 以 elapsed 达标为体积计算前置（否则体积超限的
        # 集合被额外门控在 24h 之内，与「elapsed 或体积」的或语义相抵）。
        sizes = self._untracked_entry_sizes(entries)
        total_bytes = sum(sizes.values())
        entry["sizes_bytes"] = sizes
        entry["total_bytes"] = total_bytes
        alerted = False
        if elapsed_min >= grace and not entry.get("escalated_at"):
            if self._write_untracked_alert(
                entry, fp, threshold, grace, elapsed_min,
                claimed_note=claimed_note,
            ):
                entry["escalated_at"] = self._iso(now)
                alerted = True
        # 第二档升级判定（1.2）：滞留时长 ≥24h 或集合体积 ≥阈值，或语义——
        # 两路径每轮独立评估、互不为前置；双档标记（escalated_signal_at）
        # 保证同一集合只升级一次（AdminStore 拒写不计标记，下轮重试）。
        size_threshold = untracked_stray_size_threshold_bytes(self._config)
        stale_hit = elapsed_min >= UNTRACKED_ESCALATION_STALE_MINUTES
        size_hit = total_bytes >= size_threshold
        escalation_fired = False
        if (stale_hit or size_hit) and not entry.get("escalated_signal_at"):
            if self._write_untracked_escalated_alert(
                entry, fp, threshold, total_bytes, size_threshold,
                elapsed_min, stale_hit, size_hit,
                attribution_note=attribution_note,
                claimed_note=claimed_note,
            ):
                entry["escalated_signal_at"] = self._iso(now)
                escalation_fired = True
        return {
            "status": (
                "escalated" if escalation_fired
                else ("alerted" if alerted else "timed")
            ),
            "files": list(entries),
            "count": count,
            "threshold": threshold,
            "fingerprint": fp,
            "first_seen_iso": entry["first_seen_iso"],
            "grace_minutes": grace,
            "elapsed_minutes": round(elapsed_min, 3),
            "total_bytes": total_bytes,
            "size_threshold_bytes": size_threshold,
            "escalated_signal": bool(entry.get("escalated_signal_at")),
            "first_sight": first_sight,
            "claimed_note": claimed_note,
        }

    def _untracked_attribution_probe(
        self, entries: list, fp: str, threshold: int, running_run_ids=()
    ) -> "tuple[dict | None, str]":
        """untracked 越阈集合的会话归因探测（evo-stray-untracked-session-attribution）。

        与 tracked 流同一归因器（``identify_wip_occupant``）、同一判据（近窗
        提交路径交/活跃 transcript 路径提及）。返回 ``(命中处置, 升级注记)``，
        归因器三态各自约定处置、无未定义态：

        - 命中会话归因且 ``admin.maintree_session_attribution_action != keep``
          （缺省 info）：pop 计时条目（宽限时钟复位——复位而非永久豁免，会话
          离场后 re-建档自然重新起算）、info 留痕，返回 ``(session-attributed
          结果, "")``；
        - 命中在飞实现车道 holder（非会话归因；机制可达：车道分支 git add 了
          与主树 untracked 同名的路径后三点 diff 与集合求交命中）：同样 pop
          计时、不告警，返回 ``(holder-attributed 结果, "")``——对齐 tracked
          流 holder 分支「归属期间不算滞留」，MUST NOT 视同零命中走宽限升级
          （否则对仍在飞 run 名下的文件发射 major）；
        - 零命中：返回 ``(None, 零命中注记)``，维持现状宽限升级流；
        - 命中会话归因但配置 keep：返回 ``(None, keep 回退注记)``，视同零命中
          （注记 MUST NOT 误述为零命中，误导 admin 判读）；
        - 归因器缺失：返回 ``(None, 未执行注记)``，fail-open 维持现状流（与
          主树会话探测「源缺失回无主」同方向，升级仅告警、误判影响有界）。

        pop 单独执行即可（absent 复位语义是清除「消失」指纹，pop 不属消失态
        ——由调用点的 ``_reset_untracked_registry_absent`` 在建档后处理），
        下轮指纹重建档 first_seen 重起即「复位时钟」；持久化注册表收尾落盘
        镜像自然不含被 pop 条目，无需额外落盘处理。
        """
        identify = getattr(self.worktree_manager, "identify_wip_occupant", None)
        if not callable(identify):
            self._log(
                "warning",
                "untracked 散件归因探测跳过（identify_wip_occupant 不可用；"
                "fail-open 维持现状宽限流）",
            )
            return None, "归因探测未执行（归因器不可用，维持现状宽限流）"
        info = identify(entries, list(running_run_ids or []))
        session_attributed = info.holder and info.is_session_attribution()
        if info.holder and not session_attributed:
            self._untracked_registry.pop(fp, None)
            return {
                "status": "holder-attributed",
                "files": list(entries),
                "count": len(entries),
                "threshold": threshold,
                "fingerprint": fp,
                "holder_run_ids": info.holder_run_ids(),
            }, ""
        if session_attributed and session_attribution_action(self._config) != "keep":
            # 降级 info 留痕（与 tracked 流会话归因分支同型）：pop 计时条目；
            # 留痕走既有日志通道，MUST NOT 新增 AdminStore signal_type（免
            # admin_monitor 三表登记缺口——漏登记则落 store 后无人摄取）。
            self._untracked_registry.pop(fp, None)
            session = next(iter(info.holders), {}).get("session") or {}
            # 留痕三态去重（与 tracked 流 2.1 同纪律，独立一套状态）：键＝
            # (路径排序文件集, 占用者会话 identity)。键变化（首次/文件集变化/
            # 占用者变化）落全量行（沿用现文案）；键稳定且距上次留痕满 60
            # 分钟落 1 条聚合行（含重复计数）；其余轮次静默计数——长驻交互
            # 会话持续命中时不再逐轮重写同一行（与 tracked 流 5 天 5267 条、
            # 字节占比 57.9% 实证同款放大形态）。去重判定与聚合窗单源在
            # _session_attr_dedup_log（code-review item 5132d70c62ac）；状态
            # 槽仍本流独立——untracked 探测无解除单点，混账会互相抑制/误
            # 复位（与 keep 回退双槽同理）。
            (
                self._untracked_last_session_attr,
                self._untracked_attr_suppress_count,
                self._untracked_attr_last_log_ts,
            ) = self._session_attr_dedup_log(
                (
                    self._untracked_last_session_attr,
                    self._untracked_attr_suppress_count,
                    self._untracked_attr_last_log_ts,
                ),
                entries,
                session,
                time.time(),
                (
                    f"主树 untracked 散件归因到主树活交互会话，复位宽限计时"
                    f"（不升级不处置）: {', '.join(entries)}; "
                    f"{info.describe()}"
                ),
            )
            return {
                "status": "session-attributed",
                "files": list(entries),
                "count": len(entries),
                "threshold": threshold,
                "fingerprint": fp,
                "session_signals": list(session.get("signals") or []),
            }, ""
        if session_attributed:
            # keep 回退守卫与 tracked 流同键（运维心智单一）：视同零命中走
            # 无主宽限升级，注记如实区分「命中但回退」与「零命中」。注记为
            # 静态文案，按 60 分钟窗聚合（与 tracked 流回退注记同款纪律），
            # 不再逐轮重写同一行；返回值不受门控（探测三态契约不变）。
            if (
                time.time() - self._keep_fallback_untracked_ts
                >= SESSION_ATTRIBUTION_LOG_WINDOW_SECONDS
            ):
                self._keep_fallback_untracked_ts = time.time()
                self._log(
                    "info",
                    "untracked 散件会话归因按 "
                    "admin.maintree_session_attribution_action=keep 回退现状行为"
                    "（视同零命中走无主宽限升级）",
                )
            return None, "归因探测已执行，命中但配置 keep 回退（视同零命中）"
        return (
            None,
            "归因探测已执行，零命中（判据：近窗提交路径交/活跃 transcript "
            "路径提及）",
        )

    def _untracked_fingerprint(self, entries: list, include_content: bool = True) -> str:
        """untracked 散件指纹（2.1）：路径排序集（+ 可选逐文件内容 sha256）。

        不可复用 tracked 形态（``git diff HEAD`` 哈希）：untracked 条目不进
        diff，复用会退化为纯路径集哈希——日志追加/转储重写等内容演化不再被
        计入，「同内容滞留」与「持续演化」两种形态不可分。路径与内容哈希用
        NUL 分隔，防「文件列表拼接歧义」撞指纹（与 ``_fingerprint`` 同款）。
        盘点与哈希之间文件被删改的竞态（OSError）按占位标记参与哈希：该
        entry 下轮指纹自然变化、计时重起，不虚构内容哈希。

        两级形态（常态开销收敛）：``include_content=False`` 只哈希路径排序
        集、零文件读盘——低于降噪阈值的常态轮次用此级建档计时，IO 与散件
        内容规模解耦；``include_content=True`` 追加逐文件 sha256（越过阈值
        后的告警判定级）。级别切换改变 fp 值，计时在升级当刻自然重起。

        成本注记（code-review item c0420957589a）：``include_content=True``
        对集合逐文件 64KB 分块全量读内容（下方循环体），耗时随集合总体积
        线性，且调用发生在 sweep 持有 ``_main_tree_lock`` 的临界区内——大体
        量集合（可合法增长到升级体积阈值量级，缺省 500MB，见
        ``DEFAULT_UNTRACKED_ESCALATION_BYTES``）会拉长与 merge-back 写互斥的
        主树锁持有时间（与 ``_git_indexed_paths`` 对 ls-files 的明示成本注记
        同款）。当前无体积/轮次降频缓释：内容哈希是「同内容滞留 vs 持续演化」
        区分与级别切换重计时的判定数据源，降频会改变检测及时性语义（取舍
        详见 ``_untracked_signal`` 调用处注记）。
        """
        h = hashlib.sha256()
        rels = sorted(str(p) for p in entries)
        h.update("\x00".join(rels).encode("utf-8"))
        h.update(b"\x00\x00")
        if not include_content:
            return h.hexdigest()
        for rel in rels:
            digest = hashlib.sha256()
            try:
                # code-review item 80b3fd45d00c: porcelain -uall 也会把管道/设备文件
                # （含指向 /dev/zero 等无限流的符号链接目标）列为 untracked 条目，
                # 读之会让哈希循环无限挂起、长期占用 _main_tree_lock 临界区——
                # 读前先 lstat 判普通文件，非普通文件与下方 OSError 同取
                # unreadable 占位参与哈希。
                # code-review item d0bc909897b8: stat 会解引用符号链接，指向
                # 仓库外普通文件的链接会被跨界读取——改用 lstat（不跟随链接），
                # 符号链接本身（含指向普通文件的）一律按非普通文件取
                # unreadable 占位，不越界读盘。
                if not stat.S_ISREG(os.lstat(self.project_root / rel).st_mode):
                    content_fp = "unreadable"
                else:
                    with open(self.project_root / rel, "rb") as fh:
                        for chunk in iter(lambda: fh.read(65536), b""):
                            digest.update(chunk)
                    content_fp = digest.hexdigest()
            except OSError:
                content_fp = "unreadable"
            h.update(rel.encode("utf-8"))
            h.update(b"\x00")
            h.update(content_fp.encode("utf-8"))
            h.update(b"\x00")
        return h.hexdigest()

    def _untracked_entry_sizes(self, entries: list) -> dict:
        """逐 entry 体积（字节，evo-stray-untracked-escalation 1.1）：lstat 级
        读元数据（不跟随符号链接），不读内容。

        不可读（竞态删除/权限）与非普通文件（含符号链接，item
        a89b77040924：链接目标在仓库外时不把外部体积计入阈值比较、不误触发
        升级告警）按 0 计——体积是升级判定的增强数据源，单条目
        不可读 MUST NOT 放大成本轮放弃（与指纹的 unreadable 占位语义不同：
        指纹占位参与哈希使下轮自然重计，体积只参与阈值比较）。
        """
        sizes: dict = {}
        for rel in entries:
            try:
                # code-review item a89b77040924: lstat 不跟随符号链接，与
                # _untracked_fingerprint 的 lstat 口径统一；非普通文件与下方
                # OSError 同按 0 计（体积只参与阈值比较）。
                st = os.lstat(self.project_root / rel)
                sizes[str(rel)] = st.st_size if stat.S_ISREG(st.st_mode) else 0
            except OSError:
                sizes[str(rel)] = 0
        return sizes

    def _reset_untracked_registry_absent(self, current_fingerprints: set) -> None:
        """清除指纹不再出现的 untracked 注册表条目（指纹消失自动复位）。"""
        for fp in [
            k for k in self._untracked_registry if k not in current_fingerprints
        ]:
            del self._untracked_registry[fp]

    # ── 认领登记剔除（evo-untracked-stray-content-claim 1.1）────────────

    def _filter_claimed_entries(self, entries: list) -> "tuple[list, list[str]]":
        """按 claimed 目录前缀集剔除条目：返回 (保留, 被剔除)。

        匹配判据＝条目路径恰等于认领键或位于其前缀下（认领键含「目录前缀」
        与「散文件路径本身」两形态，1.3 前缀推导先形）。认领表空＝零开销
        直通（常态轮次不付匹配成本）。
        """
        if not self._claimed_dirs:
            return list(entries), []
        kept, excluded = [], []
        for raw in entries:
            p = str(raw)
            if self._claimed_dir_of(p) is None:
                kept.append(raw)
            else:
                excluded.append(p)
        return kept, excluded

    def _claimed_dir_of(self, path: str) -> "str | None":
        """路径命中的认领键（None＝未认领）：最长前缀优先。

        跨期认领可合法嵌套（先认领 ``a/`` 后 ``a/b`` 下新散件再被认领），
        注记归属取最深命中键，避免把 ``a/b`` 下条目误注记到宽前缀 ``a``
        的认领时刻。
        """
        best = None
        for d in self._claimed_dirs:
            if path == d or path.startswith(d + "/"):
                if best is None or len(d) > len(best):
                    best = d
        return best

    def _claimed_exclusion_note(self, excluded: list) -> str:
        """剔除 evidence 注记：逐命中认领键「已认领登记（<claimed_at>）」。

        契约文案（spec 场景注记措辞），时刻取该认领键最近 ``claimed_at``
        （缺失容错 ``?``——损坏容错载入允许空串条目存活）。
        """
        dirs = sorted({self._claimed_dir_of(str(p)) for p in excluded} - {None})
        segs = []
        for d in dirs:
            at = (self._claimed_dirs.get(d) or {}).get("claimed_at") or "?"
            segs.append(f"{d}（已认领登记（{at}））")
        return "；".join(segs)

    # ── untracked 首现提示（evo-stray-first-sight-prevention 1.1/1.2）────

    def _untracked_first_sight(
        self, entries: list, indexed=_INDEXED_PATHS_UNSET
    ) -> dict:
        """目录型产物集合首现判定与一次性 info 提示（1.1/1.2）。

        归组（``_untracked_first_sight_groups``）后逐目录判定：首现登记无
        该目录记录即发一次 maintree_untracked_stray_first_sight（建议面，
        不自动 ignore、不升级不唤起）；登记命中仅刷新条目快照——同目录
        仅提示一次，集合内容增长（条目增删/跨阈值档指纹漂移）不视为新
        首现。复位判据＝目录整轮不再贡献散件条目（同 absent 复位模式），
        复位后再现视为新首现。

        Returns: 子 dict（并入 ``_untracked_signal`` 返回的 ``first_sight``
        键）：status 取 ``prompted`` / ``clean`` / ``abandoned``（归组查询
        不可用时放弃本轮首现判定——登记不动、不提示，既有阈值流不受影响）。
        """
        grouped = self._untracked_first_sight_groups(entries, indexed=indexed)
        if grouped is None:
            return {"status": "abandoned"}
        now = time.time()
        prompted: list = []
        for dir_path in sorted(grouped):
            group = grouped[dir_path]
            entry = self._first_sight_dirs.get(dir_path)
            if entry is not None:
                # 同目录仅提示一次：只刷新快照（兼供收尾落盘取最新清单），
                # 内容增长不重提示。
                entry["files"] = list(group)
                continue
            sizes = self._untracked_entry_sizes(group)
            total_bytes = sum(sizes.values())
            if self._write_first_sight_alert(dir_path, group, total_bytes):
                self._first_sight_dirs[dir_path] = {
                    "first_seen": now,
                    "first_seen_iso": self._iso(now),
                    "files": list(group),
                }
                prompted.append(dir_path)
            # 拒写不计首现登记（下轮重试），同「不让提示静默蒸发」口径。
        self._reset_first_sight_registry_absent(set(grouped))
        return {
            "status": "prompted" if prompted else "clean",
            "dirs": sorted(grouped),
            "prompted": prompted,
        }

    def _untracked_first_sight_groups(
        self, entries: list, indexed=_INDEXED_PATHS_UNSET
    ) -> "dict[str, list[str]] | None":
        """按「目录型产物集合的规范化根目录」归组散件条目（1.1 归组约定）。

        既有盘点无归组，本判定新增：对每个含目录成分的散件条目，取其
        **最浅的全 untracked 祖先目录**为规范化根目录（即「新建产物目录」
        ——不含任何 tracked 文件的目录；git 不跟踪目录本身，以「目录下
        无索引文件」为机械判据）；同一根目录下的条目归为一个集合。
        ``.`` 前缀子目录优先（evo-untracked-stray-content-claim 2.1 归组粒度
        修复）：祖先扫描中命中 ``.`` 前缀的全 untracked 祖先目录（构建产物
        tmp 惯例，如 site/.tmp-build）即以该子目录为根——外层全 untracked
        的项目源码目录（如整站 site/）不再被草案卷入。
        两类形态不在首现面、仍走既有阈值流：顶层散文件（无目录成分，如历史
        上入库的 build-win-configure.log 形态），与全部祖先目录都含 tracked
        文件的散件（落在既有目录内的散文件，如源码目录里的临时笔记——
        对其建议整目录 ignore 会误伤 tracked 文件）。

        Args:
            entries: untracked 散件路径清单。
            indexed: 已取回的 ls-files 全量索引路径集（``_sweep_locked`` 同
                轮一次取回、经参数下发，code-review item f13cb07aa95d）；
                缺省占位时自行查询（独立调用形态保持可用）。

        Returns: 根目录 → 条目清单（相对路径，排序不保证，发射侧 sorted）；
        ``git ls-files`` 不可用返回 None（调用方按放弃本轮首现判定处置）。
        无任何目录型候选时返回空 dict（零子进程开销）。
        """
        candidates = [str(e) for e in entries if "/" in str(e)]
        if not candidates:
            return {}
        if indexed is _INDEXED_PATHS_UNSET:
            indexed = self._git_indexed_paths()
        if indexed is None:
            return None
        # 索引目录前缀集一次构建（O(索引规模×路径深度)）：判据「目录下无
        # tracked 文件」＝该目录前缀不在集合中，避免逐候选目录全索引扫描。
        tracked_dirs: set = set()
        for p in indexed:
            parts = p.split("/")
            for i in range(1, len(parts)):
                tracked_dirs.add("/".join(parts[:i]))
        groups: dict = {}
        for raw in candidates:
            root = _shallowest_untracked_ancestor(
                str(raw).split("/"), tracked_dirs
            )
            if root is None:
                continue  # 全部祖先含 tracked 文件＝既有目录内散文件
            groups.setdefault(root, []).append(raw)
        return groups

    def _reset_first_sight_registry_absent(self, current_dirs: set) -> None:
        """清除本轮不再贡献散件条目的首现登记（同 absent 复位模式，1.2）。

        复位后再现视为新首现（复发场景正是提示价值所在）；调用点两处：
        ``_untracked_first_sight`` 收尾（含当轮目录集）与 ``_sweep_locked``
        零散件早退（空集＝全部目录都不再贡献）。
        """
        for d in [k for k in self._first_sight_dirs if k not in current_dirs]:
            del self._first_sight_dirs[d]

    def _write_first_sight_alert(
        self, dir_path: str, entries: list, total_bytes: int
    ) -> bool:
        """目录型产物集合首现一次性 info 提示（经 AdminStore.append 落盘）。

        ``signal_type=maintree_untracked_stray_first_sight``：admin_monitor
        仅两表登记（SIGNAL_SEVERITY=info / SIGNAL_RECOMMENDATION），MUST
        NOT 收录 STORED_SIGNAL_TYPES（不自动唤起 admin run）。evidence 携带
        条目清单、总体积与处置建议段：普通运行时产物目录附预防性
        .gitignore 条目草案（含成因注释，对齐 913f41b/151ff6e 预防性
        ignore 先例的注释风格）。交付物豁免（fix-review-disposition-
        stray-channel 1.1）：``spec``/``spec/`` 前缀目录是 SPEC 交付物
        目录——evidence MUST NOT 携带 gitignore 草案（人工按 recommended_
        action 采纳草案行会把交付物目录永久遮蔽出 git 与散件盘点），改
        携带交付物注记；首现提示本身保留（提醒人工提交的信号价值仍在）。
        内容目录分支（evo-untracked-stray-content-claim 2.1）：含 .md/.html
        内容源文件且非 ``.`` 前缀 tmp 惯例的目录同样不落草案（误标「运行时
        产物目录」的草案照抄会把正被创作的内容资产脱库），改建议「核对
        归属后提交入库或认领登记」。
        建议面语义：不自动执行任何工作区动作（盘点零写副作用）。AdminStore
        拒写时返回 False（不计首现登记，下轮重试），不让提示静默蒸发。
        """
        files = list(entries)
        # 交付物形态判据（1.1）：spec 交付物根目录（spec 本身或 spec/ 前缀）。
        is_deliverable_dir = dir_path == "spec" or dir_path.startswith("spec/")
        # 内容目录判据（evo-untracked-stray-content-claim 2.1）：含 .md/.html
        # 内容源文件（后缀判定大小写不敏感：.MD/.HTML 大写内容文件同判内容
        # 目录，否则误判「运行时产物」落草案照抄会把内容资产遮蔽出 git，
        # code-review item c9d4dd34c6cb）且非 `.` 前缀 tmp 目录惯例——不落
        # 「运行时产物」预防性
        # ignore 草案（首现草案照抄会把正被创作的内容资产脱库，多条 evidence
        # 在案），改建议「核对归属后提交入库或认领登记」。``.`` 前缀目录（构建
        # 产物 tmp 惯例，归组粒度修复后即草案根本身）即使内含 .html 构建输出
        # 也不算内容目录，照常走草案分支。
        is_dot_tmp_dir = any(
            part.startswith(".") for part in dir_path.split("/")
        )
        content_sources = (
            [
                p for p in files
                if str(p).lower().endswith((".md", ".html"))
            ]
            if not is_dot_tmp_dir
            else []
        )
        is_content_dir = bool(content_sources) and not is_deliverable_dir
        draft_line = f"{dir_path}/"
        draft_comment = (
            f"主树 untracked 散件首现自动起草：运行时产物目录，"
            f"{len(files)} 个未跟踪 entry（{int(total_bytes)} 字节）滞留，"
            "预防性 ignore 后不再产生散件告警"
        )
        if is_deliverable_dir:
            # 交付物形态：无草案行，改交付物注记；建议提交入库/迁出，
            # 不提追加 .gitignore（掐断「误 ignore 交付物目录」的开药方面）。
            disposition_segment = (
                "交付物注记: spec/ 交付物目录不应 ignore，应提交入库"
            )
            disposition_tail = "仅建议核对归属后提交入库"
            disposition_action = (
                "建议面（info 级只提示不处置，不唤起人工）：人工核对"
                "目录归属后提交入库（spec/ 交付物目录不应 ignore），"
                "或按产物真实落点迁出 spec/；本提示不自动执行任何"
                "工作区动作（提交/迁移仍走对应车道或人工）。同目录"
                "仅提示一次，目录消失复位后再现视为新首现"
            )
        elif is_content_dir:
            # 内容目录形态（2.1）：无草案行，改内容目录注记；建议提交入库/
            # 认领登记，不提追加 .gitignore（掐断「误 ignore 内容资产」的
            # 开药方面——11-28..30 articles/ 误标「运行时产物目录」草案实证）。
            disposition_segment = (
                f"内容目录注记: {dir_path}/ 含内容源文件"
                f"（{len(content_sources)} 个 .md/.html），不应预防性 ignore"
                "（会把正被创作的内容资产脱库）"
            )
            disposition_tail = "仅建议核对归属后提交入库或认领登记"
            disposition_action = (
                "建议面（info 级只提示不处置，不唤起人工）：人工核对"
                "目录归属后提交入库（内容源文件不应 ignore），或待滞留"
                "升级后对 escalated 告警执行 claim_register_untracked_"
                "stray 认领登记（registry claimed_dirs 分区，同路径退出"
                "untracked 盘点信号面）；本提示不自动执行任何"
                "工作区动作（提交/登记仍走对应裁决通道或人工）。同目录"
                "仅提示一次，目录消失复位后再现视为新首现"
            )
        else:
            disposition_segment = (
                f"gitignore草案: {draft_line}（成因注释: {draft_comment}）"
            )
            disposition_tail = "仅建议预防性 ignore"
            disposition_action = (
                "建议面（info 级只提示不处置，不唤起人工）：人工核对"
                "目录归属后，将 evidence 中 gitignore 草案行（含成因"
                "注释）追加至 .gitignore（预防性 ignore，一行消除该"
                "目录后续散件告警），或将默认落盘路径移出仓库树/挪入"
                "证据落位目录 .fenix/verify-evidence/<spec>/；本提示"
                "不自动执行 ignore 动作（ignore 仍走既有裁决执行器或"
                "人工）。同目录仅提示一次，目录消失复位后再现视为新"
                "首现"
            )
        evidence = (
            f"项目名={self.project_root.name}; "
            f"目录集合={dir_path}; "
            f"条目数={len(files)}; 体积合计={int(total_bytes)}字节; "
            f"{_evidence_file_manifest(files)}; "
            f"{disposition_segment}; "
            f"豁免注记: .fenix/ negation 放行项与已 ignore 路径不计入"
            f"（本集合未被 .gitignore 覆盖，否则不入散件清单）; "
            f"零触碰注记: 本盘点只读（未执行 stash/checkout/clean/reset），"
            f"提示发出前后主树工作区状态未变"
        )
        rec = self._append_signal(
            signal_type=UNTRACKED_FIRST_SIGHT_SIGNAL_TYPE,
            severity="info",
            description=(
                "主树 untracked 散件首现提示（周期盘点，info 级只提示"
                f"不处置）：目录型产物集合 {dir_path} 首次出现 "
                f"{len(files)} 个 untracked entry。同目录仅提示一次"
                "（集合内容增长不重提示），目录消失复位后再现视为新"
                "首现；本提示不启动升级时钟、不派生任何自动处置，"
                f"{disposition_tail}"
            ),
            evidence=evidence,
            recommended_action=disposition_action,
            reject_log=(
                f"{UNTRACKED_FIRST_SIGHT_SIGNAL_TYPE}: 提示写入被拒"
                f"（AdminStore 拒写），未落盘——本轮不计首现登记，下轮盘点"
                f"重试"
            ),
        )
        if rec is None:
            return False
        if is_deliverable_dir:
            scale = (
                f"{len(files)} entry / {int(total_bytes)} 字节，"
                "spec/ 交付物目录建议提交入库（无 gitignore 草案）"
            )
        elif is_content_dir:
            scale = (
                f"{len(files)} entry / {int(total_bytes)} 字节，"
                f"内容目录（{len(content_sources)} 个 .md/.html 源文件）"
                "建议提交入库或认领登记（无 gitignore 草案）"
            )
        else:
            scale = (
                f"{len(files)} entry / {int(total_bytes)} 字节，"
                f"gitignore 草案: {draft_line}"
            )
        self._log(
            "info",
            f"{UNTRACKED_FIRST_SIGHT_SIGNAL_TYPE}: 目录型产物集合首现提示"
            f"（{scale}）已发一次性 info 提示: {_evidence_file_manifest(files)}",
        )
        return True

    # ── untracked 注册表持久化（evo-persist-stray-escalation 1.1/1.2）────

    def _untracked_registry_path(self) -> Path:
        """注册表持久化文件落点（.fenix/ 运行时状态区，见模块常量注记）。"""
        return self.project_root / UNTRACKED_REGISTRY_RELPATH

    def _restore_registry_entry(self, item, fields) -> "dict | None":
        """注册表单条目恢复助手：按分区持久化字段白名单驱动投影。

        写侧 ``_persist_untracked_registry`` 以 ``*_PERSISTED_FIELDS`` 白名单
        投影落盘，本助手是恢复侧的成对单源（code-review item c305f1664948）：
        ``fields`` 传对应分区的持久化字段白名单，条目先过形态守卫（非 dict
        ／first_seen 非数值或非有限值／files 非列表 → None，调用方剔除该
        条目，部分损坏不株连完好条目），再逐字段强制转换投影出内存条目——键序即白
        名单序，与写侧投影同名单同序。新增持久化字段只须同步字段白名单与
        本助手转换分支两处，落盘与载入自动成对（消除「落盘存了、载入丢弃」
        的多处同步漂移面）。守卫与强制转换沿用此前三段手写循环的既有容忍
        度：``first_seen`` 显式排除 bool（bool 是 int 子类，落盘 true 会恢复
        为 1970 纪元秒击穿计时，code-review item 8e01ebea19b5）、
        ``first_seen_iso`` 缺失
        回退 ``_iso(first_seen)``、``rules`` 非 dict 容错空表、各标记
        or-空串缺省，均与原实现逐字段一致。
        """
        if not isinstance(item, dict):
            return None
        first_seen = item.get("first_seen")
        files = item.get("files")
        # bool 是 int 子类，isinstance(first_seen, int) 会放行 true/false
        # （code-review item 8e01ebea19b5，与 runner._read_verify_progress
        # total/done 守卫同口径）：落盘 true 恢复为 float 1.0（1970 纪元），
        # 下一轮盘点 elapsed 高达数十万分钟、立即兑现 major 升级告警并唤起
        # admin 处置 run——按条目剔除（None），与同模块 tracked 台账
        # suppressed_count 的「bool 不作数」口径对齐。
        if (
            isinstance(first_seen, bool)
            or not isinstance(first_seen, (int, float))
            or not isinstance(files, list)
        ):
            return None
        # json.loads 可原生解析任意精度整数：first_seen 为超界巨整时 float()
        # 抛 OverflowError（非 ValueError/TypeError，载入侧损坏容错拦不住，
        # 会穿透 fail-open 击穿「不阻断主盘点」契约）——此处按条目级形态守卫
        # 剔除该条目（None，部分损坏不株连完好条目），
        # code-review item 56afee1cd8e2。
        try:
            first_seen_f = float(first_seen)
        except OverflowError:
            return None
        # 非有限浮点（NaN/±inf，外部写入的极端形态）同理剔除：NaN 在 _iso
        # 兜底抛 ValueError 会被外层整体复位捕获，把 claimed_dirs/whitelist/
        # first_sight 等完好分区一并清空（部分损坏株连全部）；±inf 与超界
        # 有限值在 gmtime 抛 OverflowError 则穿透损坏容错、令整轮盘点失败
        # （code-review item 86ff28f263a5）。条目级剔除，fail-open 不株连。
        if not math.isfinite(first_seen_f):
            return None
        entry: dict = {}
        for name in fields:
            if name == "first_seen":
                entry[name] = first_seen_f
            elif name == "first_seen_iso":
                iso_raw = item.get("first_seen_iso")
                if not iso_raw:
                    # 兜底 _iso(first_seen)：超界有限值（外部写入的 1e300
                    # 等）gmtime 抛 OverflowError、属外层损坏容错未捕获类型
                    # 会穿透 fail-open 击穿「不阻断主盘点」契约（code-review
                    # item 86ff28f263a5）——捕获后回退空串占位，条目其余
                    # 字段照常恢复（部分缺陷不株连整条与其它分区）。
                    try:
                        iso_raw = self._iso(first_seen_f)
                    except (ValueError, OverflowError, OSError):
                        iso_raw = ""
                entry[name] = str(iso_raw)
            elif name == "files":
                entry[name] = [str(p) for p in files]
            elif name == "rules":
                rules_raw = item.get("rules")
                entry[name] = (
                    {str(k): str(v) for k, v in rules_raw.items()}
                    if isinstance(rules_raw, dict)
                    else {}
                )
            elif name == "escalated_at":
                entry[name] = str(item.get("escalated_at") or "")
            elif name == "escalated_signal_at":
                entry[name] = str(item.get("escalated_signal_at") or "")
        return entry

    def _load_untracked_registry(self) -> None:
        """盘点开始时载入持久化注册表（每进程一次），重启恢复时钟。

        文件缺失＝首启/无历史（正常形态，空表起步不告警）；损坏容错覆盖
        字节层与 JSON 层两类（半截写入/磁盘错误的典型损坏形态）：字节层
        （非法 UTF-8，``read_text`` 解码即抛 ``UnicodeDecodeError``）与
        JSON 层（坏 JSON/形态非法，``json.loads`` 抛 ``ValueError``/
        ``TypeError``；超深嵌套 JSON 另抛 ``RecursionError``，见 except 处
        注记）均回退空表并留一条告警（fail-open，不阻断主盘点
        ——损失仅为重新宽限，与 D5 决策被取代前的重启行为一致）。字节层
        失败（OSError/``UnicodeDecodeError``）另置「本轮禁写」哨兵，收尾
        跳过落盘、保留盘上原文件（进程内不再重试载入，重启后由新进程
        重试；code-review item d055f002ec41——瞬时读取故障下空表 payload
        覆写会永久抹掉原时钟标记）；JSON 层真损坏不受此限，收尾照常
        覆写自愈。条目级
        形态守卫：非 dict 指纹段 / 缺 first_seen 数值 / files 非列表的
        条目剔除（部分损坏不株连完好条目）。白名单脱落注册表分区
        （``_WHITELIST_SECTION_KEY``）同轮一并恢复：形态守卫同款（first_seen
        数值 / files 列表），``rules`` 非 dict 容错为空表，escalated_at 标记
        随盘存活使「同指纹一次性告警」跨重启成立。三分区条目恢复统一经
        ``_restore_registry_entry`` 按各自持久化字段白名单投影（与写侧
        ``_persist_untracked_registry`` 投影成对单源，code-review item
        c305f1664948）。载入后内存态为单源
        （``_untracked_registry_loaded`` 守卫），文件此后只是收尾落盘的
        镜像。
        """
        if self._untracked_registry_loaded:
            return
        self._untracked_registry_loaded = True
        path = self._untracked_registry_path()
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except (OSError, UnicodeDecodeError) as exc:
            # UnicodeDecodeError 是 ValueError 子类、非 OSError，须显式列出
            # 才能在 json.loads 之前拦住字节层损坏（evo 验证 BUG-01）。
            # OSError 多为瞬时读取故障（EIO 等），非真损坏，盘上文件可能
            # 完好：置「进程内禁写」哨兵（code-review item d055f002ec41），
            # sweep 收尾跳过落盘、保留盘上原文件——进程内不再重试载入
            # （哨兵无复位路径，``_untracked_registry_loaded`` 已先置位），
            # 本轮内存新增的时钟与升级标记不落盘、与盘上文件分叉，重启
            # 后由新进程重试载入。否则空表
            # payload 覆写会永久抹掉原 first_seen 与双档升级标记，击穿
            # whitelist「同指纹一次性 major」与 untracked「同集合只升级一
            # 次」的跨重启语义。JSON 层 ValueError/TypeError（真损坏）不受
            # 此限，保持覆写自愈。
            self._untracked_persist_suppressed = True
            self._log(
                "warning",
                f"untracked 注册表持久化文件读取失败或字节层损坏，回退空表"
                f"重新宽限（fail-open，不阻断主盘点）：进程内禁写、不再重试"
                f"载入，本轮内存新增的时钟与升级标记与盘上文件分叉、重启前"
                f"不落盘"
                f": {path}: {exc}",
            )
            return
        try:
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError(f"registry payload is not an object: {type(data)}")
            # 分区适配（evo-stray-first-sight-prevention 1.2，读写同步）：新版
            # 顶层分区（untracked 指纹注册表 / first_sight_dirs 目录键首现
            # 登记 / whitelist 白名单脱落注册表 / claimed_dirs 认领登记第四
            # 分区，evo-untracked-stray-content-claim 1.1）；旧版扁平形态（顶层
            # 即指纹→条目，首现登记与白名单注册表尚未存在）按 legacy 整体归入
            # untracked 分区，其余表空表起步——旧格式缺白名单分区即载入空
            # 注册表，向后兼容不抛错。
            if (
                _UNTRACKED_SECTION_KEY in data
                or _FIRST_SIGHT_SECTION_KEY in data
                or _WHITELIST_SECTION_KEY in data
                or _CLAIMED_SECTION_KEY in data
            ):
                untracked_raw = data.get(_UNTRACKED_SECTION_KEY) or {}
                first_sight_raw = data.get(_FIRST_SIGHT_SECTION_KEY) or {}
                whitelist_raw = data.get(_WHITELIST_SECTION_KEY) or {}
                claimed_raw = data.get(_CLAIMED_SECTION_KEY) or {}
                if (
                    not isinstance(untracked_raw, dict)
                    or not isinstance(first_sight_raw, dict)
                    or not isinstance(whitelist_raw, dict)
                    or not isinstance(claimed_raw, dict)
                ):
                    raise ValueError(
                        "registry sections must all be objects: "
                        f"{type(untracked_raw)}/{type(first_sight_raw)}/"
                        f"{type(whitelist_raw)}/{type(claimed_raw)}"
                    )
            else:
                untracked_raw, first_sight_raw, whitelist_raw = data, {}, {}
                claimed_raw = {}
            # 计时/登记三分区条目恢复统一经 _restore_registry_entry：以各分区
            # 持久化字段白名单驱动投影，与写侧 _persist_untracked_registry 的
            # 投影成对单源（code-review item c305f1664948），守卫与强制转换逐
            # 字段等价（None＝形态守卫不过，剔除该条目）。claimed 分区条目
            # 无计时形态（first_seen 数值/files 列表守卫不适用），走
            # _restore_claimed_entry 独立投影。
            restored: dict = {}
            for fp, item in untracked_raw.items():
                entry = self._restore_registry_entry(
                    item, _UNTRACKED_PERSISTED_FIELDS
                )
                if entry is None:
                    continue
                restored[str(fp)] = entry
            restored_dirs: dict = {}
            for d, item in first_sight_raw.items():
                entry = self._restore_registry_entry(
                    item, _FIRST_SIGHT_PERSISTED_FIELDS
                )
                if entry is None:
                    continue
                restored_dirs[str(d)] = entry
            restored_whitelist: dict = {}
            for fp, item in whitelist_raw.items():
                entry = self._restore_registry_entry(
                    item, _WHITELIST_PERSISTED_FIELDS
                )
                if entry is None:
                    continue
                restored_whitelist[str(fp)] = entry
            restored_claimed: dict = {}
            for d, item in claimed_raw.items():
                entry = _restore_claimed_entry(item)
                if entry is None:
                    continue
                restored_claimed[str(d)] = entry
        # RecursionError 并入 JSON 层损坏容错（code-review item
        # 0fa8651fa091）：超深嵌套 JSON 的 json.loads 抛 RecursionError
        # （RuntimeError 系、非 ValueError/TypeError 子类，对齐
        # prompt_builder._load_json_lenient 四元组同族口径），不拦会穿透
        # fail-open 令整轮盘点失败。按 JSON 层真损坏处置：回退空表重新
        # 宽限、收尾覆写自愈（不置禁写哨兵，与字节层分支口径分工一致）。
        except (ValueError, TypeError, RecursionError) as exc:
            self._untracked_registry = {}
            self._first_sight_dirs = {}
            self._whitelist_registry = {}
            self._claimed_dirs = {}
            self._log(
                "warning",
                f"untracked 注册表持久化文件损坏，回退空表重新宽限"
                f"（fail-open，不阻断主盘点）: {path}: {exc}",
            )
            return
        self._untracked_registry.update(restored)
        self._first_sight_dirs.update(restored_dirs)
        self._whitelist_registry.update(restored_whitelist)
        self._claimed_dirs.update(restored_claimed)
        self._prune_untracked_registry_stale_paths()

    def _prune_untracked_registry_stale_paths(self) -> None:
        """惰性清理（1.2）：剔除盘上已消失路径，集合为空的指纹整条删除。

        载入时与每轮盘点收尾各执行一次，使历史路径不当作存活散件参与计时
        与升级（已归档/删除的散件处置后不复燃）。逐路径 ``lexists()`` 探测
        （不跟随末级符号链接，与 _untracked_fingerprint/_untracked_entry_sizes
        的 lstat 口径对齐）开销与在册条目数线性（注册表规模小），不读内容。
        """
        root = self.project_root
        for fp in list(self._untracked_registry):
            entry = self._untracked_registry[fp]
            files = entry.get("files") or []
            # code-review item 327f83ec8ebb: lexists 不跟随末级符号链接——
            # 悬空 symlink（git -uall 仍列为 untracked 条目，指纹/体积层按
            # lstat 在场处理）不能判为已消失，否则注册表整条删除、
            # first_seen 复位，宽限计时永不累积、stale 升级告警永不触发。
            alive = [p for p in files if os.path.lexists(root / p)]
            if len(alive) == len(files):
                continue
            if alive:
                entry["files"] = alive
            else:
                del self._untracked_registry[fp]

    def _adopt_disk_non_claimed_sections(self) -> None:
        """落盘前以盘上现状重读 untracked/first_sight/whitelist 三分区。

        dashboard 进程认领执行器写路径专用（``register_claimed_dirs`` 经
        ``_persist_untracked_registry(adopt_disk_sections=True)`` 挂点）：
        该链路对三分区零本进程改动（只写 claimed），若以载入时的整份文件
        快照全量回写四分区，daemon 在 load→persist 窗口内完成自己的落盘时，
        其三分区新数据（first_seen/升级标记等）会被本进程旧快照回退，且
        daemon 侧 payload 缓存比较不重读盘上其它分区、回退不会被自动纠正
        （重启后由旧快照载入＝重计时/重复告警，code-review item
        a5cebb4dca3a）。落盘前重读盘上三分区并以其为准（读-改-写收窄），
        并发落盘的新数据不再被打回；条目恢复经 ``_restore_registry_entry``
        既有投影（与写侧白名单成对单源），本进程内存相对盘上的三分区差异
        （若有）随之丢弃——临时 sweeper 对三分区无写点，替换即收敛。

        失败容错（fail-open）：读盘失败/字节层损坏/JSON 层损坏一律保持
        内存现状（与 ``_merge_claimed_from_disk`` 同一降级方向——认领写
        路径的并发收敛缺陷 MUST NOT 放大成登记失败）。旧版扁平格式（无
        任何分区键在场）不动：载入路径 legacy 适配已把顶层归入 untracked
        分区，此处按空表替换会误丢 legacy 时钟数据。
        """
        try:
            raw = self._untracked_registry_path().read_text(encoding="utf-8")
            data = json.loads(raw)
            if not isinstance(data, dict):
                return
            if not (
                _UNTRACKED_SECTION_KEY in data
                or _FIRST_SIGHT_SECTION_KEY in data
                or _WHITELIST_SECTION_KEY in data
                or _CLAIMED_SECTION_KEY in data
            ):
                return  # 旧版扁平形态：载入 legacy 适配已归入 untracked
            for key, fields, attr in (
                (_UNTRACKED_SECTION_KEY, _UNTRACKED_PERSISTED_FIELDS,
                 "_untracked_registry"),
                (_FIRST_SIGHT_SECTION_KEY, _FIRST_SIGHT_PERSISTED_FIELDS,
                 "_first_sight_dirs"),
                (_WHITELIST_SECTION_KEY, _WHITELIST_PERSISTED_FIELDS,
                 "_whitelist_registry"),
            ):
                section_raw = data.get(key) or {}
                if not isinstance(section_raw, dict):
                    continue  # 损坏形态：该分区保持内存现状
                restored: dict = {}
                for fp, item in section_raw.items():
                    entry = self._restore_registry_entry(item, fields)
                    if entry is None:
                        continue
                    restored[str(fp)] = entry
                setattr(self, attr, restored)
        except (
            OSError, ValueError, TypeError, UnicodeDecodeError, RecursionError,
        ):
            # RecursionError 非 ValueError 系（RuntimeError 系）：超深嵌套
            # JSON 的 json.loads 同样按「保持内存现状」降级（code-review
            # item 0fa8651fa091，对齐 _load_json_lenient 四元组口径）。
            return

    def _persist_untracked_registry(
        self, adopt_disk_sections: bool = False,
    ) -> None:
        """注册表变更时原子落盘（tempfile + os.replace，沿 core/signals.py
        既有原子写范式）。

        序列化结果与上次落盘 payload 逐字节相同即跳过（无变更不写盘）。
        顶层分区（evo-stray-first-sight-prevention 1.2 起两分区，白名单
        脱落注册表以 ``_WHITELIST_SECTION_KEY`` 第三分区并入，认领登记以
        ``_CLAIMED_SECTION_KEY`` 第四分区并入
        evo-untracked-stray-content-claim 1.1，与载入适配同步）：
        ``untracked``＝指纹注册表（``_UNTRACKED_PERSISTED_FIELDS``
        投影），``first_sight_dirs``＝首现登记（
        ``_FIRST_SIGHT_PERSISTED_FIELDS`` 投影，目录键），``whitelist``＝
        白名单脱落注册表（``_WHITELIST_PERSISTED_FIELDS`` 投影，escalated_at
        随盘存活使「同指纹一次性告警」跨重启成立），``claimed_dirs``＝
        认领登记（``_CLAIMED_PERSISTED_FIELDS`` 投影）。sizes_bytes/
        total_bytes 等现采值不入。落盘前先重建盘上 claimed 分区投影
        （``_merge_claimed_from_disk``）：claimed 的写者双通道之一在
        dashboard 进程，本进程收尾镜像若不带盘上新增认领，会把
        dashboard 刚写入的认领覆写回退（跨进程收敛点）。成功写盘后清空
        claimed dirty 键集合（内容已随投影落盘，投影重回完全跟随盘上）。
        任何写盘失败仅告警（fail-open）：持久化缺失的代价是重启后重新
        宽限（D5 被取代前行为），MUST NOT 放大成本轮盘点失败。临时文件放
        同目录（os.replace 原子换入）且以点前缀命名，避免被任何
        ``*.json`` 扫描谓词命中并发写入中的半程文件。

        Args:
            adopt_disk_sections: dashboard 写者链路（``register_claimed_
                dirs``）置 True——落盘前以盘上现状重读 untracked/
                first_sight/whitelist 三分区并以其为准（读-改-写收窄，
                ``_adopt_disk_non_claimed_sections``，消除跨进程丢失更新
                code-review item a5cebb4dca3a）；daemon 本进程是三分区
                独占写者（内存态为单源），缺省 False 保持既有镜像语义。
        """
        if adopt_disk_sections:
            self._adopt_disk_non_claimed_sections()
        self._merge_claimed_from_disk()
        payload = {
            _UNTRACKED_SECTION_KEY: {
                str(fp): {k: entry[k] for k in _UNTRACKED_PERSISTED_FIELDS
                          if k in entry}
                for fp, entry in self._untracked_registry.items()
            },
            _FIRST_SIGHT_SECTION_KEY: {
                str(d): {k: entry[k] for k in _FIRST_SIGHT_PERSISTED_FIELDS
                         if k in entry}
                for d, entry in self._first_sight_dirs.items()
            },
            _WHITELIST_SECTION_KEY: {
                str(fp): {k: entry[k] for k in _WHITELIST_PERSISTED_FIELDS
                          if k in entry}
                for fp, entry in self._whitelist_registry.items()
            },
            _CLAIMED_SECTION_KEY: {
                str(d): {k: entry[k] for k in _CLAIMED_PERSISTED_FIELDS
                         if k in entry}
                for d, entry in self._claimed_dirs.items()
            },
        }
        text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
        if text == self._untracked_persisted_payload:
            return
        path = self._untracked_registry_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(
                dir=str(path.parent),
                prefix=".stray_untracked_registry.json.tmp.",
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(text)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp_path, path)
            except BaseException:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
                raise
        except OSError as exc:
            self._log(
                "warning",
                f"untracked 注册表持久化写入失败（fail-open，内存态不受影响，"
                f"重启后回退重新宽限）: {path}: {exc}",
            )
            return
        self._untracked_persisted_payload = text
        # claimed dirty 键已随投影落盘（写盘失败路径不清，下轮重试）；
        # 跳过写盘分支（payload 无变化）同样不清——尾部盘上实测判定兜底，
        # 残留仅存于临时 sweeper 实例（即弃），daemon 集合恒空。
        self._claimed_dirty_keys.clear()

    def _merge_claimed_from_disk(self) -> None:
        """盘上 claimed 分区重建内存投影（跨进程写者收敛，1.1）。

        claimed_dirs 的写者双通道：① 本进程（理论预留，现无写点）；②
        dashboard 进程认领执行器（``register_claimed_dirs`` 经临时 sweeper
        直写盘上分区）。本进程内存态若不合并盘上新增，收尾落盘镜像会把
        dashboard 刚写入的认领覆写回退、认领静默丢失。合并方向以盘上分区
        为权威重建（code-review item 41ec697279e6）：register_claimed_dirs
        对既有键刷新 claimed_by/claimed_at（同键内容不再等价），无差别
        setdefault 并集会把盘上刷新静默丢弃、收尾又以内存旧条目回写，击穿
        「claimed_at＝最近认领时刻」语义；且并集方向令人工删键撤销在 daemon
        运行期不生效（删除的键被内存并集复活）。重建后内存＝盘上全量投影
        ∪ dirty 键内存条目（``_claimed_dirty_keys``——登记后未落盘窗口的
        本进程新增/刷新让位于内存，dashboard 写链路专用；daemon 无写点＝
        集合恒空＝内存完全跟随盘上，删键撤销下轮盘点即生效，无须重启），
        并同步更新内存（合并即重建，无分叉窗口）。

        失败容错（fail-open）：文件读取失败/字节层损坏/JSON 层损坏一律跳过
        合并（保持内存现状）——认领分区合并缺陷 MUST NOT 放大成本轮盘点
        失败，与载入路径同一降级方向。分区缺失（旧版扁平格式无 claimed
        分区，或人工编辑删除整个分区）按空表重建——前者载入路径本就空表
        起步，后者正是删键撤销形态；分区在场但非 dict（损坏形态）跳过。
        字节层损坏场景由载入路径的禁写哨兵兜底（禁写轮本方法仍会读盘
        合并——只读操作，不覆写文件，安全）。
        """
        try:
            raw = self._untracked_registry_path().read_text(encoding="utf-8")
            data = json.loads(raw)
            claimed_raw = data.get(_CLAIMED_SECTION_KEY) if isinstance(
                data, dict
            ) else None
            if claimed_raw is None:
                claimed_raw = {}  # 分区缺失＝空表（旧格式/人工删整个分区）
            if not isinstance(claimed_raw, dict):
                return
            merged: dict = {}
            for d, item in claimed_raw.items():
                entry = _restore_claimed_entry(item)
                if entry is None:
                    continue
                merged[str(d)] = entry
            for dk in self._claimed_dirty_keys:
                mem = self._claimed_dirs.get(dk)
                if mem is not None:
                    merged[dk] = mem
            self._claimed_dirs = merged
        except (
            OSError, ValueError, TypeError, UnicodeDecodeError, RecursionError,
        ):
            # RecursionError 非 ValueError 系（RuntimeError 系）：超深嵌套
            # JSON 的 json.loads 同样按「跳过合并、保持内存现状」降级
            # （code-review item 0fa8651fa091，对齐 _load_json_lenient
            # 四元组口径）。
            return

    def register_claimed_dirs(
        self, dirs, claimed_by: str
    ) -> "tuple[list, str]":
        """登记认领目录进 claimed_dirs 分区并原子落盘（1.1/1.3 执行器入口）。

        dashboard 进程认领执行器（admin_stray_wip._exec_claim_register_
        untracked_stray）经临时 sweeper 实例调用——``worktree_manager`` 句柄
        允许 None（本方法链路只触 registry 读盘/写盘，零 git 零主树锁）。

        流程：载入盘上注册表（跨进程现状）→ 逐目录登记（新键建条，
        first_seen_iso/claimed_at 同刻；既有键只刷新 claimed_by/claimed_at
        ——first_seen_iso 保留首登时刻，重登记不重置首见审计锚；登记键记
        入 ``_claimed_dirty_keys``，落盘前盘上分区重建投影时让位于内存）→
        收尾落盘（挂既有 ``_persist_untracked_registry``，adopt 模式：落盘
        前以盘上现状重读 untracked/first_sight/whitelist 三分区并以其为准
        ——本链路对三分区零写点，读-改-写收窄防 daemon 并发落盘被本进程
        旧快照回退；claimed 分区含盘上重建合并）。**零 git 写、零
        .gitignore 追加、不触碰清单文件本体**：registry 属
        .gitignore ``.fenix/*`` 忽略的运行时状态、无入库变更
        载体（design/spec-review 修正：_append_gitignore_and_commit 的
        .gitignore pathspec 提交留痕先例不适用于认领，照抄清单条目则内容
        目录脱库）。

        Args:
            dirs: 认领目录前缀集（仓库相对路径）。空串/``.``（仓库根）条目
                拒绝（防遮蔽真实无主散件的底线守卫，1.3 前缀推导已有同款
                约束，此处兜底）；其余原样登记（规范化由推导侧负责）。
            claimed_by: 认领来源标识（审计字段）。

        Returns: (已登记目录列表, error)——error 非空＝无可登记条目或落盘
        失败（调用方按失败结果上报；内存态可能已变更但盘上未持久化，重启
        后自然收敛，不留半程 git/文件状态）。
        """
        now = time.time()
        iso = self._iso(now)
        self._load_untracked_registry()
        written: list = []
        for raw in dirs or []:
            d = str(raw).strip()
            if not d or d == ".":
                continue  # 仓库根/空键拒绝（底线守卫）
            entry = self._claimed_dirs.get(d)
            if entry is None:
                self._claimed_dirs[d] = {
                    "first_seen_iso": iso,
                    "claimed_by": str(claimed_by or ""),
                    "claimed_at": iso,
                }
            else:
                entry["claimed_by"] = str(claimed_by or "")
                entry["claimed_at"] = iso
            written.append(d)
        if not written:
            return [], "无可登记的认领目录（输入为空或全部为仓库根/空键）"
        # dirty 键（41ec697279e6）：登记内容在落盘前属「内存比盘上新」，
        # _merge_claimed_from_disk 的盘上权威重建投影须让位于内存条目，
        # 否则刚登记的内容会被盘上旧投影冲掉（成功写盘后由 persist 清空）。
        self._claimed_dirty_keys.update(written)
        prev_payload = self._untracked_persisted_payload
        if self._untracked_persist_suppressed:
            return written, (
                "认领登记落盘失败（注册表载入遇字节层损坏，进程内禁写；"
                "详见服务端日志）——内存态已登记、盘上未持久化"
            )
        # adopt 模式（a5cebb4dca3a）：三分区以盘上现状为准，读-改-写收窄。
        self._persist_untracked_registry(adopt_disk_sections=True)
        if self._untracked_persisted_payload == prev_payload:
            # payload 未变化＝写盘被跳过或失败。合法无变化形态仅「盘上已是
            # 同内容」（同秒重登记幂等），按盘上实测判定：
            try:
                data = json.loads(
                    self._untracked_registry_path().read_text(encoding="utf-8")
                )
                on_disk = data.get(_CLAIMED_SECTION_KEY) or {}
                if all(str(d) in on_disk for d in written):
                    return written, ""
            except (
                OSError, ValueError, TypeError, UnicodeDecodeError,
                RecursionError,
            ):
                # RecursionError 非 ValueError 系（RuntimeError 系）：超深
                # 嵌套 JSON 的回读校验同按「判落盘失败」处置（code-review
                # item 0fa8651fa091，对齐 _load_json_lenient 四元组口径）。
                pass
            return written, "认领登记落盘失败（详见服务端日志）——盘上未持久化"
        return written, ""

    # ── tracked 注册表持久化（evo-persist-stray-tracked-registry 1.1/1.2）──

    def _tracked_registry_path(self) -> Path:
        """tracked 注册表持久化文件落点（.fenix/ 运行时状态区，见常量注记）。"""
        return self.project_root / TRACKED_REGISTRY_RELPATH

    def _load_tracked_registry(self) -> None:
        """盘点开始时载入 tracked 注册表与静默窗台账（每进程一次）。

        容错形态与 _load_untracked_registry 同构：文件缺失＝首启/无历史
        （空表起步不告警）；字节层损坏（OSError/``UnicodeDecodeError``）
        置「进程内禁写」哨兵（d055f002ec41 同款——载入失败后内存态为空表，
        照常落盘会以仅含当轮新建条目的 payload 原子覆写盘上可能完好的注册
        表，first_seen 与静默窗台账永久丢失；本进程跳过回写、不再重试载入，
        重启后由新进程重试）；JSON 层 ValueError/TypeError/RecursionError
        （真损坏，RecursionError 见 except 处注记）回退
        空表、收尾照常覆写自愈。条目级形态守卫：计时条目经
        ``_restore_registry_entry`` 按 ``_TRACKED_PERSISTED_FIELDS`` 白名单
        投影（与写侧 ``_persist_tracked_registry`` 成对单源；非 dict／
        first_seen 非数值／files 非列表剔除，部分损坏不株连完好条目）；
        台账条目要求 last_alert_at 数值（缺失/非数值剔除该条目——台账是
        告警门槛单源，残缺条目宁可删去重开窗也不误判满窗）、suppressed_
        count 非整数归零（bool 不作数）。载入后内存态为单源
        （``_tracked_registry_loaded`` 守卫），文件此后只是收尾落盘的镜像。
        """
        if self._tracked_registry_loaded:
            return
        self._tracked_registry_loaded = True
        path = self._tracked_registry_path()
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except (OSError, UnicodeDecodeError) as exc:
            self._tracked_persist_suppressed = True
            self._log(
                "warning",
                f"tracked 注册表持久化文件读取失败或字节层损坏，回退空表"
                f"重新宽限（fail-open，不阻断主盘点）：进程内禁写、不再重试"
                f"载入，本轮内存新增的时钟与静默窗台账与盘上文件分叉、重启前"
                f"不落盘: {path}: {exc}",
            )
            return
        try:
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError(
                    f"registry payload is not an object: {type(data)}"
                )
            tracked_raw = data.get(_TRACKED_SECTION_KEY) or {}
            history_raw = data.get(_ALERT_HISTORY_SECTION_KEY) or {}
            if not isinstance(tracked_raw, dict) or not isinstance(
                history_raw, dict
            ):
                raise ValueError(
                    "registry sections must all be objects: "
                    f"{type(tracked_raw)}/{type(history_raw)}"
                )
            restored: dict = {}
            for fp, item in tracked_raw.items():
                entry = self._restore_registry_entry(
                    item, _TRACKED_PERSISTED_FIELDS
                )
                if entry is None:
                    continue
                restored[str(fp)] = entry
            restored_hist: dict = {}
            for fp, item in history_raw.items():
                if not isinstance(item, dict):
                    continue
                last_alert_at = item.get("last_alert_at")
                # bool 是 int 子类须显式排除（code-review item 8e01ebea19b5）：
                # 落盘 true 恢复为 float 1.0（1970 纪元）后静默窗被判早已过
                # 窗，窗内同指纹会被提前重告；与同循环 suppressed_count 的
                # 「bool 不作数」排除口径对齐。
                if isinstance(last_alert_at, bool) or not isinstance(
                    last_alert_at, (int, float)
                ):
                    continue
                try:
                    last_alert_f = float(last_alert_at)
                except OverflowError:
                    continue
                suppressed = item.get("suppressed_count")
                if isinstance(suppressed, bool) or not isinstance(
                    suppressed, int
                ):
                    suppressed = 0
                restored_hist[str(fp)] = {
                    "last_alert_at": last_alert_f,
                    "suppressed_count": suppressed,
                }
        # RecursionError 并入 JSON 层损坏容错（code-review item
        # 0fa8651fa091）：超深嵌套 JSON 非 ValueError/TypeError 子类
        # （RuntimeError 系，对齐 prompt_builder._load_json_lenient 四元组
        # 同族口径），不拦会穿透 fail-open 令整轮盘点失败；按 JSON 层真
        # 损坏处置：回退空表重新宽限、收尾覆写自愈。
        except (ValueError, TypeError, RecursionError) as exc:
            self._registry = {}
            self._alert_history = {}
            self._log(
                "warning",
                f"tracked 注册表持久化文件损坏，回退空表重新宽限（fail-open，"
                f"不阻断主盘点）: {path}: {exc}",
            )
            return
        self._registry.update(restored)
        self._alert_history.update(restored_hist)

    def _persist_tracked_registry(self) -> None:
        """tracked 注册表与静默窗台账变更时原子落盘（tempfile + os.replace）。

        序列化结果与上次落盘 payload 逐字节相同即跳过（无变更不写盘）。
        顶层两分区：``tracked``＝计时注册表（``_registry`` 内存态按
        ``_TRACKED_PERSISTED_FIELDS`` 投影，与恢复侧 _restore_registry_entry
        成对单源），``alert_history``＝静默窗台账（last_alert_at/
        suppressed_count）。写盘失败仅告警（fail-open）：持久化缺失的代价
        是重启后重新宽限与静默窗重开，MUST NOT 放大成本轮盘点失败。临时
        文件放同目录（os.replace 原子换入）且以点前缀命名，避免被任何
        ``*.json`` 扫描谓词命中并发写入中的半程文件；落点在 ``.fenix/``
        忽略区内，不入库、不计入 untracked 散件盘点、不扰动零触碰对账。
        """
        payload = {
            _TRACKED_SECTION_KEY: {
                str(fp): {
                    k: entry[k] for k in _TRACKED_PERSISTED_FIELDS
                    if k in entry
                }
                for fp, entry in self._registry.items()
            },
            _ALERT_HISTORY_SECTION_KEY: {
                str(fp): {
                    "last_alert_at": float(hist.get("last_alert_at") or 0.0),
                    "suppressed_count": int(
                        hist.get("suppressed_count") or 0
                    ),
                }
                for fp, hist in self._alert_history.items()
            },
        }
        text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
        if text == self._tracked_persisted_payload:
            return
        path = self._tracked_registry_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(
                dir=str(path.parent),
                prefix=".stray_tracked_registry.json.tmp.",
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(text)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp_path, path)
            except BaseException:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
                raise
        except OSError as exc:
            self._log(
                "warning",
                f"tracked 注册表持久化写入失败（fail-open，内存态不受影响，"
                f"重启后回退重新宽限）: {path}: {exc}",
            )
            return
        self._tracked_persisted_payload = text

    # ── 白名单脱落口径（evo-whitelist-tracked-patrol 1.1）────────────────

    def _whitelist_untracked_entries(
        self, paths: list, detail: "dict[str, str] | None",
        indexed=_INDEXED_PATHS_UNSET,
    ) -> "list[str] | None":
        """白名单脱落候选清单：命中 ``!`` 放行规则且不在 git 索引中的路径。

        判定两段（design 1）：
        - ``detail``（check-ignore 批量明细，与 untracked 散件流共用同一次
          查询）筛出规则以 ``!`` 开头的放行路径——放行即「声明入库意图」的
          机械判据，零 .gitignore 自解析（与豁免①同一查询的镜像消费：
          散件流对放行项豁免不计，本流恰以放行项为检测目标，两流互不污染）；
        - ``git ls-files`` 全量索引一次取回求交，不在索引中的放行路径即脱落
          候选（design 明示的第二段确认查询：候选源当前仅 porcelain ``??``
          路径时两段判定天然同真，ls-files 求交保持判定自洽、不依赖候选源
          恰为 untracked 的前提）。

        Args:
            paths: porcelain ``??`` 候选路径（``_porcelain_untracked_paths``）。
            detail: check-ignore 批量明细（``_git_check_ignore_detail`` 形态）。
            indexed: 已取回的 ls-files 全量索引路径集（``_sweep_locked`` 同
                轮一次取回、经参数下发，code-review item f13cb07aa95d——与
                status/check_detail 同款「同命令只跑一遍」共用手法，放行
                候选与目录型散件同时在场的轮次不再重复跑两次全量子进程）；
                缺省占位时自行查询（独立调用形态保持可用）。

        ls-files 查询失败返回 None（调用方按放弃本流处置：不告警不复位，
        注册表条目保留交下轮——保守语义与 tracked/untracked 流同款）。
        """
        if detail is None:
            return None
        released = [
            p for p in paths if (detail.get(p) or "").startswith("!")
        ]
        if not released:
            return []
        if indexed is _INDEXED_PATHS_UNSET:
            indexed = self._git_indexed_paths()
        if indexed is None:
            return None
        return sorted(p for p in released if p not in indexed)

    def _git_indexed_paths(self) -> "set[str] | None":
        """``git ls-files -z`` 全量索引路径集（只读，一次子进程）。

        全量取回而非逐路径查询：ls-files 实参按 pathspec 语义解析（glob/
        ``:`` magic），直传文件名有误读风险；-z 输出无引号包装，与 porcelain
        反转义路径直接可比。消费方两个：``_whitelist_untracked_entries``
        与 ``_untracked_first_sight_groups``——盘点轮内由 ``_sweep_locked``
        一次取回、经参数下发（code-review item f13cb07aa95d：与
        status/check_detail 同款「持锁临界区内同命令只跑一遍」纪律，放行
        候选与目录型散件同时在场的轮次不再重复跑两次全量子进程），消费面
        indexed 实参缺省占位时才自行查询（独立调用形态保持可用）。有消费
        面在场的轮次每轮盘点都会在主树锁内跑一次全量 ls-files（耗时随索引
        规模线性，拉长与 merge-back 写互斥的主树锁持有时间），「常态零开
        销」仅对纯 tracked 轮成立。
        """
        out = self._git("ls-files", "-z")
        if out is None:
            return None
        return {p for p in out.split("\0") if p}

    def _whitelist_signal(
        self, paths: list, detail: "dict[str, str] | None",
        indexed=_INDEXED_PATHS_UNSET,
    ) -> dict:
        """白名单脱落信号流（evo-whitelist-tracked-patrol 1.1）。

        即时发射（无阈值无宽限——「放行+未跟踪＝异常」，脱落没有滞留容忍
        语义，c91213f 事故 6 天未察实证等待机制不可用）；去重沿用 untracked
        流同款指纹注册表口径（``_whitelist_registry`` 分账独立 + 同指纹只发
        一次 + 指纹消失自动复位），指纹取放行-未跟踪路径排序集 + 逐文件内容
        sha256（复用 ``_untracked_fingerprint``：untracked 不可复用 tracked
        ``git diff HEAD`` 指纹形态的同款论证适用）。只告警不处置：不自动执行
        git add 类修复动作，信号唤起人工/裁决二选一（恢复入库或删除放行规则）。

        Returns: 子 dict（并入 sweep 返回的 ``whitelist_untracked`` 键）：
        status 取 ``clean`` / ``alerted`` / ``recorded`` / ``abandoned``。
        """
        entries = self._whitelist_untracked_entries(paths, detail, indexed)
        if entries is None:
            # ls-files/check-ignore 明细不可用：放弃本流（不告警不复位，条目
            # 保留交下轮）；散件流与 tracked 流不受影响（各自判定已在前序
            # 步骤完成，互不污染）。
            self._log(
                "warning",
                "Whitelist patrol skipped (git inventory unavailable; "
                "conservative abandon, entries kept)",
            )
            return {"status": "abandoned"}
        if not entries:
            self._reset_whitelist_registry_absent(set())
            return {"status": "clean", "files": [], "count": 0}
        fp = self._untracked_fingerprint(entries)
        now = time.time()
        entry = self._whitelist_registry.get(fp)
        if entry is None:
            entry = {
                "first_seen": now,
                "first_seen_iso": self._iso(now),
                "files": list(entries),
                "rules": {},
                "escalated_at": "",
            }
            self._whitelist_registry[fp] = entry
        else:
            # 指纹不变沿用原 first_seen（与 tracked/untracked 流同款）；
            # 仅刷新文件与放行规则快照供告警 evidence 取最新清单。
            entry["files"] = list(entries)
        entry["rules"] = {
            p: (detail or {}).get(p, "") for p in entries
        }
        self._reset_whitelist_registry_absent({fp})
        alerted = False
        if not entry.get("escalated_at"):
            if self._write_whitelist_untracked_alert(entry, fp):
                entry["escalated_at"] = self._iso(now)
                alerted = True
        return {
            "status": "alerted" if alerted else "recorded",
            "files": list(entries),
            "count": len(entries),
            "fingerprint": fp,
            "first_seen_iso": entry["first_seen_iso"],
        }

    def _reset_whitelist_registry_absent(self, current_fingerprints: set) -> None:
        """清除指纹不再出现的白名单注册表条目（指纹消失自动复位）。"""
        for fp in [
            k for k in self._whitelist_registry if k not in current_fingerprints
        ]:
            del self._whitelist_registry[fp]

    # [fenix-ignore:83fec06ee6d1] 白名单流未执行归因探测、调用点 scope 内无可传注记，补段需给该流新增探测行为非最小修复（suggestion 自允维持现状）
    def _write_whitelist_untracked_alert(self, entry, fp) -> bool:
        """白名单脱落一次性 major 告警（经 AdminStore.append 落盘）。

        ``signal_type=whitelist_untracked``：admin_monitor 三表登记接入自动
        唤起（SIGNAL_SEVERITY=major / SIGNAL_RECOMMENDATION /
        STORED_SIGNAL_TYPES + 摄取项目名解析清单，对齐
        maintree_untracked_stray_escalated 先例）。evidence 含「项目名=」段
        （无 spec 形态摄取解析单源 evidence_project）与「文件清单(N):」段，
        另附放行规则快照（人工处置时免二次考古 .gitignore）。AdminStore 拒写
        时返回 False（escalated_at 不落、下轮重试），不让告警静默蒸发。
        """
        files = list(entry.get("files") or [])
        rules = entry.get("rules") or {}
        evidence = (
            f"项目名={self.project_root.name}; "
            f"first_seen={entry.get('first_seen_iso') or '?'}; "
            f"指纹={fp[:16]}; "
            f"{_evidence_file_manifest(files)}; "
            f"放行规则: "
            f"{', '.join(f'{k}={v}' for k, v in sorted(rules.items())) or '无'}; "
            f"判定口径: negation 放行即声明入库意图，放行+未跟踪＝白名单脱落"
            f"（check-ignore -v 以 ! 规则命中且 git ls-files 不含该路径）; "
            f"计时口径: 内容指纹（放行-未跟踪路径排序集 + 逐文件内容 sha256）"
            f"——untracked 不进 git diff HEAD，不可复用 tracked 指纹形态; "
            f"豁免注记: 本信号不改变散件流豁免语义（放行项不计入散件，两流"
            f"分账）; "
            f"零触碰注记: 本盘点只读（未执行 stash/checkout/clean/reset/add），"
            f"告警发出前后主树工作区状态未变"
        )
        rec = self._append_signal(
            signal_type=WHITELIST_UNTRACKED_SIGNAL_TYPE,
            severity="major",
            description=(
                "白名单文件脱落（周期盘点，major）：negation 放行即声明"
                f"入库意图，放行+未跟踪＝白名单脱落——{len(files)} 个被 "
                ".gitignore ! 规则放行的路径不在 git 索引中，几乎必然是"
                "脱落事故（入库意图已声明、文件却未入库，只能等 fresh "
                "clone 或新开 worktree 断链才暴露）。本信号接入自动唤起，"
                "等待人工二选一处置（恢复入库或删除放行规则），不自动"
                "执行 git add 类修复动作"
            ),
            evidence=evidence,
            recommended_action=(
                "negation 放行即声明入库意图，放行+未跟踪＝白名单脱落，"
                "二选一处置：① git add 恢复入库（白名单状态文件应随仓库"
                "入库，如 .fenix/verify.yaml / todo.md / "
                "config.template.yaml）；② 删除 .gitignore 对应放行规则、"
                "承认其为运行时文件（确保整体 ignore 规则覆盖）。文件清单"
                "与放行规则见 evidence。同指纹一次性告警，指纹消失后盘点"
                "状态自动复位"
            ),
            reject_log=(
                f"{WHITELIST_UNTRACKED_SIGNAL_TYPE}: 告警写入被拒"
                f"（AdminStore 拒写），未落盘——本轮不计升级标记，下轮盘点重试"
            ),
        )
        if rec is None:
            return False
        self._log(
            "warning",
            f"{WHITELIST_UNTRACKED_SIGNAL_TYPE}: 白名单文件脱落"
            f"（{len(files)} 个放行-未跟踪路径，"
            f"first_seen={entry.get('first_seen_iso')}）已发一次性 major 告警"
            f": {_evidence_file_manifest(files)}",
        )
        return True

    def _write_untracked_alert(self, entry, fp, threshold, grace, elapsed_min,
                               claimed_note: str = "") -> bool:
        """untracked 散件滞留一次性 info 告警（经 AdminStore.append 落盘）。

        ``signal_type=maintree_untracked_stray_stale``：admin_monitor 仅两表
        登记（SIGNAL_SEVERITY=info / SIGNAL_RECOMMENDATION「只告警不处置」
        模板），**MUST NOT 收录 STORED_SIGNAL_TYPES**——摄取循环对收录类型
        无条件唤起、无 severity 过滤，收录即把 info 留痕升级为人工唤起
        （evo-stray-untracked-escalation 修订适用边界：info 信号维持不收录、
        升级信号除外）。可见性由 AdminStore 留痕与 Dashboard 承载；evidence
        含集合体积合计（1.1，逐条目体积随注册表 ``sizes_bytes`` 同源可查）。
        认领剔除注记段（evo-untracked-stray-content-claim 1.1，可选）：
        ``claimed_note`` 非空时随 evidence 下发（「已认领登记（<时刻>）」）。
        AdminStore 拒写时返回 False（escalated_at 不落、下轮重试），不让告警
        静默蒸发。
        """
        files = list(entry.get("files") or [])
        total_bytes = int(entry.get("total_bytes") or 0)
        evidence = (
            f"项目名={self.project_root.name}; "
            f"first_seen={entry.get('first_seen_iso') or '?'}; "
            f"滞留={round(elapsed_min, 1)}分钟; 宽限={grace:g}分钟; "
            f"阈值={threshold}个entry; 体积合计={total_bytes}字节; "
            f"指纹={fp[:16]}; "
            f"{_evidence_file_manifest(files)}; "
            f"计时口径: 内容指纹（untracked 路径排序集 + 逐文件内容 sha256"
            f"——untracked 不进 git diff HEAD，不可复用 tracked 指纹形态）; "
            f"豁免注记: .fenix/ negation 放行项与已 ignore 路径不计入; "
            f"零触碰注记: 本盘点只读（未执行 stash/checkout/clean/reset），"
            f"告警发出前后主树工作区状态未变"
        )
        if claimed_note:
            evidence += f"; 认领剔除注记: {claimed_note}"
        rec = self._append_signal(
            signal_type=UNTRACKED_SIGNAL_TYPE,
            severity="info",
            description=(
                "主树 untracked 散件超阈值滞留（周期盘点，info 级只告警"
                f"不处置）：{len(files)} 个 untracked entry 自 first_seen "
                f"起超过宽限 {grace:g} 分钟。本告警不派生任何自动处置、"
                "不唤起人工，仅留痕供 Dashboard 呈现与人工核查"
            ),
            evidence=evidence,
            recommended_action=(
                "只告警不处置（info 级）：人工按需核对主树这些 untracked "
                "文件归属，挪入证据落位目录 .fenix/verify-evidence/<spec>/、"
                "补 ignore 规则或删除；文件清单与滞留起点见 evidence。"
                "同指纹一次性告警，指纹消失后盘点状态自动复位"
            ),
            reject_log=(
                f"{UNTRACKED_SIGNAL_TYPE}: 告警写入被拒（AdminStore 拒写），"
                f"未落盘——本轮不计升级标记，下轮盘点重试"
            ),
        )
        if rec is None:
            return False
        self._log(
            "info",
            f"{UNTRACKED_SIGNAL_TYPE}: 主树 untracked 散件超阈值滞留"
            f"（{len(files)} entry，first_seen={entry.get('first_seen_iso')}）"
            f"已发一次性 info 告警: {_evidence_file_manifest(files)}",
        )
        return True

    def _write_untracked_escalated_alert(
        self, entry, fp, threshold, total_bytes, size_threshold,
        elapsed_min, stale_hit, size_hit, attribution_note: str = "",
        claimed_note: str = "",
    ) -> bool:
        """untracked 散件第二档升级 major 告警（evo-stray-untracked-escalation）。

        ``signal_type=maintree_untracked_stray_escalated``：admin_monitor 三表
        登记接入自动唤起（SIGNAL_SEVERITY=major / SIGNAL_RECOMMENDATION /
        STORED_SIGNAL_TYPES + 摄取项目名解析清单）——info 前身信号「MUST NOT
        收录」裁定的显式修订载体（info 信号维持不收录、升级信号除外）。触发
        路径（滞留时长/体积，可双命中）随 evidence 下发；evidence 含「项目名=」
        段（无 spec 形态摄取解析单源 evidence_project）与「文件清单(N):」段
        （认领执行器清单单源，parse_stray_wip_manifest 同段级口径复用）。
        归因探测注记段（evo-stray-untracked-session-attribution 1.2）：措辞
        按探测结果分档（零命中 / 命中但配置 keep 回退），供 admin 处置侧判读
        归因探测已执行（对齐 tracked 流告警归因证据段形态）。
        认领剔除注记段（evo-untracked-stray-content-claim 1.1，可选）：
        ``claimed_note`` 非空时随 evidence 下发（「已认领登记（<时刻>）」）。
        AdminStore 拒写时返回 False（escalated_signal_at 不落、下轮重试），
        不让升级静默蒸发。
        """
        from core.dashboard.data.adjudication_choices import choices_for

        files = list(entry.get("files") or [])
        triggers = []
        if stale_hit:
            triggers.append(
                f"滞留时长≥{UNTRACKED_ESCALATION_STALE_MINUTES / 60:g}小时"
            )
        if size_hit:
            triggers.append(f"集合体积≥{size_threshold}字节")
        sizes = entry.get("sizes_bytes") or {}
        evidence = (
            f"项目名={self.project_root.name}; "
            f"first_seen={entry.get('first_seen_iso') or '?'}; "
            f"滞留={round(elapsed_min, 1)}分钟; "
            f"entry阈值={threshold}个; 体积合计={int(total_bytes)}字节; "
            f"体积阈值={size_threshold}字节; 指纹={fp[:16]}; "
            f"{_evidence_file_manifest(files)}; "
            f"升级触发: {' + '.join(triggers) or '无'}; "
            f"{_evidence_size_manifest(sizes)}; "
            f"豁免注记: .fenix/ negation 放行项与已 ignore 路径不计入; "
            f"零触碰注记: 本盘点只读（未执行 stash/checkout/clean/reset），"
            f"告警发出前后主树工作区状态未变"
        )
        if attribution_note:
            # 基串末段（零触碰注记）无尾部分隔符，追加段自带 "; " 前缀
            # （对齐 _write_alert 复发注记段形态），防两段文本粘连
            evidence += f"; 归因探测: {attribution_note}"
        if claimed_note:
            evidence += f"; 认领剔除注记: {claimed_note}"
        rec = self._append_signal(
            signal_type=UNTRACKED_ESCALATED_SIGNAL_TYPE,
            severity="major",
            description=(
                "主树 untracked 散件滞留升级（周期盘点第二档，major）："
                f"{len(files)} 个 untracked entry（体积合计 "
                f"{int(total_bytes)} 字节）滞留时长超 24 小时或集合体积"
                "超阈值。本升级信号接入自动唤起，等待认领处置"
                "（归档/追加 .gitignore/删除/认领登记）"
            ),
            evidence=evidence,
            recommended_action=(
                "核对主树这些 untracked 文件归属后，执行裁决选项 "
                "archive_untracked_stray 显式归档（移入登记目录）、"
                "ignore_untracked_stray 追加 .gitignore、"
                "delete_untracked_stray 删除，或 "
                "claim_register_untracked_stray 认领登记（内容目录/人工"
                "已认领目录登记进 registry claimed_dirs 分区，同路径退出"
                "盘点信号面）；文件清单、体积与滞留起点见 "
                "evidence。同一集合只升级一次，指纹消失后盘点状态自动复位"
            ),
            choices=choices_for(UNTRACKED_ESCALATED_SIGNAL_TYPE),
            reject_log=(
                f"{UNTRACKED_ESCALATED_SIGNAL_TYPE}: 升级告警写入被拒"
                f"（AdminStore 拒写），未落盘——本轮不计升级标记，下轮盘点重试"
            ),
        )
        if rec is None:
            return False
        self._log(
            "warning",
            f"{UNTRACKED_ESCALATED_SIGNAL_TYPE}: 主树 untracked 散件滞留升级"
            f"（{len(files)} entry / {int(total_bytes)} 字节，"
            f"触发: {' + '.join(triggers)}）已发一次性 major 升级告警: "
            f"{_evidence_file_manifest(files)}",
        )
        return True

    # ── 告警（core/code_fix._write_defer_orphan_alert 同型）─────────────

    def _append_signal(
        self,
        signal_type: str,
        severity: str,
        description: str,
        evidence: str,
        recommended_action: str,
        choices=None,
        reject_log: str = "",
        extra_fields: "dict | None" = None,
    ) -> "dict | None":
        """五个 _write_* 告警写入函数的 append/拒写公共助手（code-review
        item 4d2583300182）。

        AdminStore 构造（logger=None）、payload 组装（``kind``/``spec``/
        ``source`` 三键五处同值；``choices`` 有无两形态的键序与原内联一致
        ——choices 紧随 signal_type）、append、拒写路径（rec is None →
        warning 日志并返回 None）收口于此，消除五处同型样板（调整拒写语义
        或日志通道只改本处）；各 _write_* 只拼 evidence 与文案后调用，
        成功路径的既有日志通道与文案（各异）留在调用方，调用方按返回值
        None/记录维持原有 False/True 返回语义。局部导入避免模块级环依赖
        （与原内联形态一致）。

        写失败降级（code-review item b7713ed44e88）：append 的读-改-写链
        （_mutate → _write_unlocked 的 mkdir/fsync/os.replace）在磁盘满/
        权限/IO 错误时上抛 OSError，AdminStore 无兜底——任一告警写失败若
        让异常穿出 _tracked_sweep_locked / _untracked_signal /
        _whitelist_signal，整轮盘点（含其余流）作废，违背模块「缺陷 MUST
        NOT 放大成本轮盘点失败」约定。故构造与 append 整体 try/except，
        失败并入拒写同路径（warning 日志 + 返回 None，各 _write_* 按 False
        返回、本轮其余流继续），对齐 _claim_reconcile_locked 对 store 写
        失败的降级口径。

        extra_fields（evo-add-stray-wip-claim-reconcile 1.1）：可选结构化
        附加字段（如 maintree_stray_wip_stale 的 ``fingerprint_files``
        指纹文件集路径列表，与 evidence「文件清单(N):」段同源），原样并入
        payload——消费方（认领核销探测）按结构化字段机械消费，不解析
        自然语言 evidence。
        """
        from core.admin_store import AdminStore, SIGNAL

        payload: dict = {
            "kind": SIGNAL,
            "signal_type": signal_type,
        }
        if choices is not None:
            payload["choices"] = list(choices)
        payload.update(
            {
                "spec": None,
                "severity": severity,
                "description": description,
                "evidence": evidence,
                "source": "maintree-stray-wip-sweep",
                "recommended_action": recommended_action,
            }
        )
        if extra_fields:
            payload.update(extra_fields)
        try:
            store = AdminStore(self.project_root, logger=None)
            rec = store.append(payload)
        except Exception:  # noqa: BLE001 — 告警写失败不放大为本轮盘点失败
            rec = None
        if rec is None:
            self._log("warning", reject_log)
            return None
        return rec

    def _prior_stray_rounds(self, files) -> int:
        """同文件历史 maintree_stray_wip_stale 告警/处置轮数（D2 复发计数）。

        evo-recurring-stray-remediation 2.1：以 AdminStore 既有 SIGNAL 记录
        为台账（design D2 不另建台账文件）——逐条解析 evidence「文件清单(N):」
        段（与 admin_actions.parse_stray_wip_manifest 同一段级口径，单源复用
        防 manifest 形态漂移后双处解析失配），与本次告警文件清单求交，非空即
        记一轮。store 不可读/解析链不可用按 0 处理——退化为「首次处置」语义，
        不阻断告警发射（复发检索是增强信息，不是告警门槛）。
        """
        if not files:
            return 0
        from core.admin_store import CLAIM_RESOLVE_BY, SIGNAL, AdminStore

        try:
            from core.dashboard.data.admin_actions import parse_stray_wip_manifest

            records = AdminStore(self.project_root, logger=None).read_all()
        except Exception:  # noqa: BLE001 — 复发检索失败不阻断告警发射
            return 0
        cur = {str(f) for f in files}
        rounds = 0
        for rec in records:
            if (rec.get("kind") != SIGNAL
                    or rec.get("signal_type") != SIGNAL_TYPE):
                continue
            if rec.get("handled_by") == CLAIM_RESOLVE_BY:
                # 自动核销非人工处置轮（evo-add-stray-wip-claim-reconcile
                # 2.4，design D3 署名互斥条款）：指纹入库认领核销的记录不
                # 计入「已 N 度处置」复发口径——计入会让下次同文件告警误
                # 带复发根治义务（人工从未处置过该文件）。
                continue
            if cur.intersection(parse_stray_wip_manifest(rec.get("evidence"))):
                rounds += 1
        return rounds

    def _write_alert(
        self,
        entry,
        fp,
        info,
        grace,
        elapsed_min,
        silence_suppressed_rounds: int = 0,
    ) -> bool:
        """宽限耗尽的 major 告警（经 AdminStore.append 落盘）。

        ``signal_type=maintree_stray_wip_stale``（admin_monitor 三表已登记：
        SIGNAL_SEVERITY=major / SIGNAL_RECOMMENDATION / STORED_SIGNAL_TYPES，
        漏登记则记录落 store 后无人摄取、Administrator 不唤起）。evidence 含
        文件清单/first_seen/归因证据/BLIND_SPOT_NOTE 与零触碰注记；记录附
        choices 快照（evo-add-commit-stray-wip-choice 2.2，commit_stray_wip），
        recommended_action 指向人工提交或 stash（无 spec 可重派，姊妹信号
        ``mergeback_wip_orphan_stuck`` 同款批语义适配）。AdminStore 拒写时
        返回 False（escalated_at 不落、下轮重试），不让告警静默蒸发。

        ``silence_suppressed_rounds``（evo-persist-stray-tracked-registry
        1.2）：同指纹静默窗（24h 滚动冷却）满窗重告时传入窗内累计抑制轮数，
        随 evidence 下发（「静默窗抑制轮数=N」，与 _prior_stray_rounds 复发
        轮数分列、语义不混）；首次告警缺省 0、不落该段。
        """
        files = list(entry.get("files") or [])
        evidence = (
            f"项目名={self.project_root.name}; "
            f"first_seen={entry.get('first_seen_iso') or '?'}; "
            f"滞留={round(elapsed_min, 1)}分钟; 宽限={grace:g}分钟; "
            f"指纹={fp[:16]}; "
            f"{_evidence_file_manifest(files)}; "
            f"归因证据: {info.describe()}; "
            f"计时口径: 内容指纹（改动路径集 + git diff HEAD 哈希），不依赖 "
            f"mtime——autostash pop 会批量重写改动文件 mtime; "
            f"零触碰注记: 本盘点只读（未执行 stash/checkout/clean/reset），"
            f"告警发出前后主树工作区状态未变"
        )
        # evo-recurring-stray-remediation 2.1：复发识别（design D2）——同文件
        # 历史 maintree_stray_wip_stale 告警/处置计数随 evidence 下发，使
        # 「第 2 度处置起必须根治」的义务在处置时点可判定，而非依赖 admin
        # 自行考古历史记录。
        prior_rounds = self._prior_stray_rounds(files)
        if prior_rounds >= 1:
            evidence += (
                f"; 复发注记: 同文件 maintree_stray_wip_stale 已 "
                f"{prior_rounds + 1} 度处置（历史告警/处置 {prior_rounds} 轮，"
                "本条为复发再告警）——复发型主树散件，第 2 度处置起 MUST 当场"
                "根治：执行裁决选项 untrack_stray_wip（git rm --cached 出库 + "
                ".gitignore 追加 + 独立提交，此后该路径改动由 ignore 规则自然"
                "吸收、不再产生散件告警）或等效操作，或在处置记录挂显式跟踪项"
                "（写明跟踪载体与复查时机）；MUST NOT 再以仅提交收尾"
            )
        # evo-persist-stray-tracked-registry 1.2：满窗重告携带静默窗累计
        # 抑制轮数（与上方复发轮数分列、语义不混——复发轮数是 AdminStore
        # 历史处置台账口径，抑制轮数是静默窗内未发射的盘点轮数口径）。
        if silence_suppressed_rounds >= 1:
            evidence += (
                f"; 静默窗抑制轮数={silence_suppressed_rounds}（同指纹 24h"
                " 滚动冷却期间累计抑制的盘点轮数，非处置轮数）"
            )
        # evo-add-commit-stray-wip-choice 2.2：发射点快照 choices（照
        # mergeback.py 先例）。注册表为单源（缺键回退），告警是历史事实，
        # 注册表演进不回写历史告警的选项集。局部导入避免模块级环依赖。
        from core.dashboard.data.adjudication_choices import choices_for

        if prior_rounds >= 1:
            # 复发型：recommended_action 换根治优先口径（铁律义务随告警
            # 下发，administrator.md 铁律区同源约束）。
            recommended = (
                "复发型主树散件（同文件第 2 度处置起）：MUST 当场执行根治——"
                "执行裁决选项 untrack_stray_wip 一键出库（git rm --cached + "
                ".gitignore 追加 + 独立提交）或等效操作，或在处置记录挂显式"
                "跟踪项；MUST NOT 以仅提交第三次收尾。文件清单与复发计数见 "
                "evidence。同指纹按 24h 滚动静默窗去重（满 24h 可再告），改动"
                "消失后盘点状态自动复位"
            )
        else:
            recommended = (
                "人工核对主树这些未提交改动的归属后，提交（git add/commit）"
                "或 stash（git stash push）主树这些改动；或执行裁决选项 "
                "commit_stray_wip 一键提交信号清单内文件（与 stash 类动作"
                "互斥，处置记录附提交 hash）。文件清单与滞留起点见 "
                "evidence（worktree 分支型在飞车道之外的主树直改形态会被"
                "按无主升级，升级仅为告警）。同指纹按 24h 滚动静默窗去重"
                "（满 24h 可再告），改动消失后盘点状态自动复位"
            )
        # code-review item bae007d37fb5：description 按归因形态分档措辞（对齐
        # _untracked_attribution_probe 的注记分档）——进宽限升级流的两形态里，
        # keep 回退形态 evidence 的「归因证据: info.describe()」写「占用者=
        # 主树活交互会话」，description 若仍写死「零命中」则同记录两段证据
        # 互相打架、admin 按 description 判读会误归因为无主。
        if info.is_session_attribution():
            attribution_clause = (
                "命中活交互会话但配置 "
                "admin.maintree_session_attribution_action=keep 回退，"
                "按无主升级"
            )
        else:
            attribution_clause = "在飞实现车道分支改动集零命中"
        rec = self._append_signal(
            signal_type=SIGNAL_TYPE,
            severity="major",
            description=(
                "主树 tracked 未提交改动（散件 WIP）经周期盘点确认为无主"
                f"滞留：{len(files)} 个文件自 first_seen 起超过宽限 "
                f"{grace:g} 分钟无人认领（{attribution_clause}）。"
                "盘点只读零触碰，等待人工提交或 stash 处置"
            ),
            evidence=evidence,
            recommended_action=recommended,
            choices=choices_for(SIGNAL_TYPE),
            extra_fields={
                # evo-add-stray-wip-claim-reconcile 1.1：指纹文件集路径列表
                # 落结构化字段（与上方 evidence「文件清单(N):」段同源——
                # 同一 files 列表经 _evidence_file_manifest 渲染），认领
                # 核销探测（2.1）按结构化字段机械消费，存量旧形态条目才走
                # evidence 段回提取（admin_store.stray_claim_fingerprint_
                # files 单源）。
                "fingerprint_files": [str(f) for f in files],
            },
            reject_log=(
                f"{SIGNAL_TYPE}: 告警写入被拒（AdminStore 拒写），未落盘——"
                f"本轮不计升级标记，下轮盘点重试"
            ),
        )
        if rec is None:
            return False
        self._log(
            "warning",
            f"{SIGNAL_TYPE}: 主树散件 WIP 滞留宽限耗尽（{len(files)} 文件，"
            f"first_seen={entry.get('first_seen_iso')}）已发 major 告警"
            f"（同指纹 24h 滚动静默窗去重，满窗可再告）"
            f": {_evidence_file_manifest(files)}",
        )
        return True
