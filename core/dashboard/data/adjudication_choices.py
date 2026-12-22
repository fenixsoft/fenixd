"""core.dashboard.data.adjudication_choices — 裁决选项静态注册表（add-human-adjudication-choices D1）。

裁决本质是选择题（08-29~09-22 真实人工裁决复盘：全部裁决均为「在既有选项里
挑一个」）。本模块按 ``signal_type`` 静态映射桶 2（真需人决策）信号的裁决选项集：

- 发射点写告警时经 :func:`choices_for` 快照 ``choices`` 进告警记录（D2：告警是
  历史事实，注册表演进不回写历史告警的选项集）；
- 前端告警区对带 choices 的记录渲染下拉框 + 执行按钮；
- ``POST /api/alert-resolve`` 与 Administrator 处置消费按 ``action`` 字段映射到
  后端动词（admin_actions 既有动词 + 三个新裁决动词），三处共用同一事实源，
  MUST NOT 分散内联（D1）。

桶 0（知情/自愈类：stale_code、transient_break_storm、run_infra_failure 自动
恢复、run_cancelled、误报类）不在注册表内——:func:`choices_for` 对其返回空
元组，告警不携带 choices，前端只出「知道了」。

注册表为纯静态声明（模块常量），MUST NOT 依赖 LLM 生成。只读契约由结构保证
（code-review item fb6a53a88d08）：注册表外层与各选项 dict 均冻结为
MappingProxyType，:func:`choices_for` 返回选项的逐项拷贝——消费方就地改写
要么直接 TypeError、要么只作用于拷贝，不再有跨告警污染注册表的通道。

深冻结不覆盖持原始引用者（code-review item 012e3376b6d0）：跨信号单源常量
（_ABANDON/_FORCE_ADVANCE）与组装期 _ADJUDICATION_REGISTRY 仍是被代理 dict
的可变原始引用——代理是视图非拷贝，持原始引用者就地改写会同步透进冻结视图
并绕过导入期一致性自检。只读契约仅覆盖经 ADJUDICATION_CHOICES /
choices_for / resolve_choice 的消费方；为保住按引用复用的单源组装
（item 7542b25da792）不作深拷贝隔离，属有意取舍。
"""

from __future__ import annotations

import os
import re
from types import MappingProxyType

from core.state_machine import SCENARIO_REVISION_MAX_COUNT

# 桶 2 真裁决类信号的裁决选项集（初始覆盖 proposal 信号表 8 类，随演进按需
# 追加桶——勿引用本注释的计数作断言，覆盖清单以 registered_signal_types()
# 与测试 _EXPECTED_CHOICE_IDS 为准）。
# 每个选项四字段：
#   id     稳定字符串（同信号内唯一）
#   label  中文短标签（下拉框显示）
#   desc   一句话说明执行内容（下拉选项次行 / 二次确认文案）
#   action 映射的后端动词标识（admin_actions 既有动词或新增裁决动词；
#          alert-resolve 端点按它分派 execute_adjudication_choice）
# 可选第五字段：
#   destructive  True=不可逆/越权语义（abandon/skip_review_gate/
#                delete_untracked_stray）；前端据此决定执行前二次确认——
#                确认门由注册表单源驱动，前端不再硬编码业务 id
#                （code-review item 19f72b875e8f；历史告警快照缺该字段时
#                前端按已知不可逆 id 回退，回退清单见 useAlertAdjudication
#                .tsx 的 choiceNeedsConfirm，注册表新增 destructive 选项时
#                须同步该清单）
# 可选第六字段：
#   spec_scoped  True=spec 作用域动作（动作语义针对某个具体 spec 的状态机，
#                如 retry_review/force_advance/abandon）；False=非作用域
#                （仅确认/观察/写项目配置，不触碰任何 spec 状态机）。缺省按
#                True 保守处理（fix-global-signal-choice-execution 1.1）：
#                执行器与消费端据此守卫——全局信号（spec 为空或占位 'global'）
#                MUST NOT 执行 spec 作用域动作（无 spec 可操作），非作用域
#                动作不受限且保留全表反查可达。
# 可选第七字段：
#   requires_payload  True=该选项的动作执行 MUST 以 JSON 载荷为输入（载荷经
#                处置记录 choice_payload 或人工裁决 note 传入）；缺省按 False
#                处理（无需载荷）。纯静态声明（fix-admin-choice-payload-and-
#                scenario-pairing 1.1）：载荷要求判定收敛注册表单源，消费侧
#                （处置产物硬门、自动执行通道）经 choice_requires_payload()
#                只读本位，MUST NOT 各自硬编码选项名单。
# 可选第八字段：
#   risk_tier  风险档位声明（add-adjudication-auto-exec 1.2）：三档枚举
#              reversible-experiment（reset 类：清计数重验，失败自然再冻结
#              再告警的自限动作）/ state-advance（带病推进类：豁免闸门、
#              判断性声明或需人工核对归属的写副作用）/ terminal（终局不可逆
#              类：弃单、删除）。策略引擎（admin_auto_exec）仅自动执行
#              reversible-experiment 档；**缺档按 terminal 兜底**（不自动
#              执行，保守方向安全）——兜底口径单点在 choice_risk_tier()，
#              消费侧 MUST NOT 各自读键缺省。档位声明不改变既有解析/
#              payload 校验/执行行为。
# 跨信号逐字共享的选项提为模块级单源（code-review item 7542b25da792），
# 各信号元组按引用复用：字段演进只改一处，不再多点同步。desc 带信号特定
# 文案的同名选项（judge/verify 链的 manual_fixed_reverify、评审族的
# force_advance）语义有差异，保持就地声明不强行合并（risk_tier 由
# _assert_registry_consistency 钉死跨桶一致）。
_ABANDON = {
    "id": "abandon",
    "label": "撤销丢弃",
    "desc": "撤销并丢弃该 spec 的工作（软删除归档，留处置痕，不可自动恢复）",
    "action": "abandon",
    "destructive": True,
    "spec_scoped": True,
    "risk_tier": "terminal",
}
_FORCE_ADVANCE = {
    "id": "force_advance",
    "label": "接受现状推进",
    "desc": "人工豁免剩余缺口，spec 推进到 done 并解除冻结（留豁免痕）",
    "action": "force_advance",
    "spec_scoped": True,
    "risk_tier": "state-advance",
}
_MANUAL_FIXED_REVERIFY = {
    "id": "manual_fixed_reverify",
    "label": "人工已修复·重置验证重跑",
    "desc": "人工已修复问题：清场景与验证计数器后重置验证重跑",
    "action": "reset_verification",
    "spec_scoped": True,
    "risk_tier": "reversible-experiment",
}

# register-revise-scenario-choice-on-intervention-signals 1.1：场景修订重验
# 出口提为模块级单源——原仅内联于 inconclusive_loop 桶，现四桶按引用复用
# （inconclusive_loop / manual-intervention / verify_env_blocked /
# warning_stale_triage；各新桶的立项来源见其桶头注释）。desc 无信号特定
# 措辞（「上限 N 次（SCENARIO_REVISION_MAX_COUNT 派生），超限转人工」对四桶
# 同样成立），满足共享常量的单源
# 前提（头注约定：仅 desc 带信号特定文案的同名选项保持就地声明）。跨桶
# id/action/spec_scoped/destructive/requires_payload 一致性由 import 期
# _assert_registry_consistency fail-fast 钉死，任何单侧漂移直接拒绝启动。
_REVISE_SCENARIO_REVERIFY = {
    # evo-fix-env-exemption-gate-conflict-… 2.1：场景修订重验出口。
    # 失败确属场景定义不可行/夹具供给缺失（judge 或人工诊断结论）
    # 时，修订场景定义与夹具供给层文件并重置重验——先于升级的
    # re-entry 通道（修订后的重验轮再失败才升级停车）。修订次数有
    # 上限（SCENARIO_REVISION_MAX_COUNT，默认 4），超限拒绝并冻结
    # 转人工。载荷经 note 传 JSON：{"scenarios": [...], "reason":
    # "...", "fixture_files": [{"path", "content"}]}；文件路径仅限
    # 夹具供给层白名单（validate_scenario_revision_paths），产品
    # 代码路径拒绝。
    # requires_payload=True（fix-admin-choice-payload-and-
    # scenario-pairing 1.1）：该选项动作执行 MUST 以 JSON 载荷为输入
    # ——载荷经处置记录 choice_payload（Administrator 自动路径）或
    # 人工裁决 note（alert-resolve 端点）传入执行器；缺载荷时处置
    # 产物硬门判失败、自动执行通道跳过，不再产生「resolved 但执行
    # 必失败」的假收口。
    "id": "revise_scenario_reverify",
    "label": "修订场景·重验",
    "desc": "失败确属场景定义不可行/夹具缺供给：修订场景定义与夹具"
    f"供给层文件（仅白名单路径）并重置重验（上限 {SCENARIO_REVISION_MAX_COUNT} 次，超限转人工）",
    "action": "revise_scenario_reverify",
    "spec_scoped": True,
    "requires_payload": True,
    # 修订+重验属 reset 类自限动作（写入限夹具供给层白名单、修订次数有上限
    # 超限转人工，失败自然再冻结再告警）；requires_payload 载荷门使自动执行
    # 通道无载荷时必然跳过，档位声明只表达动作本身的不可逆性
    "risk_tier": "reversible-experiment",
}

# fix-global-signal-choice-execution 1.3：全局形态信号的非作用域收口动作。
# 全局信号（spec 为空或占位 'global'，如 daemon_errors——注册表无此桶）被
# 执行守卫拒入 spec 作用域动作后，仍须有非作用域动作可收口，不滞留 pending
# 无路可走（design 决策 5）。声明在可能全局形态的已注册桶内
# （build_artifact_paths_missing 的 spec 允许为空串）保证注册表单源可见；
# 未注册 signal_type 经 resolve_choice 的「非 spec_scoped 动作全表反查放行」
# 可达。提示词呈现侧不过滤（design 决策 5，执行时守卫已兜底）。
_ACK_SELF_HEAL = {
    "id": "ack_self_heal",
    "label": "确认自愈·继续观察",
    "desc": "确认信号属瞬时/自愈或暂不需处置：仅留痕并关闭本条信号，"
            "不触碰任何 spec 状态机（全局信号可执行）",
    "action": "ack_self_heal",
    "spec_scoped": False,
    # 纯知情收口零状态触碰，问题复发自然再告警（自限）
    "risk_tier": "reversible-experiment",
}

# evo-add-commit-stray-wip-choice 1.1：主树散件 WIP 的提交动作（全局信号，
# spec 恒 None）。语义按处置记录 4c8be9a8ea40 / 4a1464085660 两次回填的
# suggested_choice 原文：核对归属后直接提交信号清单内散件改动、与 stash 类
# 动作互斥（提交后清单内文件不再滞留，stash 语义已被取代）、处置记录附提交
# hash。spec_scoped=False 硬约束（design D1）：maintree_stray_wip_stale 是
# 全局信号，全局信号守卫会拒 spec_scoped 选项——漏声明则选项永远执行不了。
# 执行端另受 signal_type 绑定守卫收口（admin_actions._exec_commit_stray_wip，
# design D4：resolve_choice 非作用域全表反查通道会把本动作暴露给任意未注册
# 信号，执行器 MUST 校验 signal_type 后才落 git 写）。
# evo-register-warning-stale-triage-bucket 1.1：triage 分诊结论留痕收口动作
# （warning_stale_triage 桶专用）。与 _ACK_SELF_HEAL 语义同构（仅留痕并关闭
# 本条信号、不触碰任何 spec 状态机）但为独立 id：triage 处置统计与文案须与
# 全局自愈确认分开计数；action 按 design D2 复用既有 ack_self_heal 执行分支
# （admin_actions execute_adjudication_choice 已有分支，执行器零改动）——
# triage 结论经处置记录 note 留痕。spec_scoped=True：warning_stale_triage 是
# 携带具体 spec 的验证管线信号（非全局形态），收口语义锚定该 spec。
_ACK_TRIAGE = {
    "id": "ack_triage",
    "label": "分诊确认·留痕收口",
    "desc": "人工 triage 结论经处置记录留痕并收口本条信号：不触任何 spec "
            "状态机，问题复发自然再次发信号（自限）",
    "action": "ack_self_heal",
    "spec_scoped": True,
    # 纯留痕收口零状态触碰，与 _ACK_SELF_HEAL 同档（自限语义一致）
    "risk_tier": "reversible-experiment",
}

_COMMIT_STRAY_WIP = {
    "id": "commit_stray_wip",
    "label": "提交散件 WIP",
    "desc": "核对归属后直接提交主树信号清单内的散件改动（与 stash 类动作"
            "互斥，处置记录附提交 hash；全局信号可执行）",
    "action": "commit_stray_wip",
    "spec_scoped": False,
    # 主树 git 写副作用且依赖「核对归属」人工判断（归属误判非自限），不自动执行
    "risk_tier": "state-advance",
}

# evo-recurring-stray-remediation 1.1：主树散件的当场根治动作。被 track 的
# 生成物类散件（build 日志等）每次构建必然重新出现，「仅提交」只是把确定性
# 复发挂起（potplayer-base build-win-configure.log 三天两度处置实证）；
# untrack 断根：git rm --cached 出库 + .gitignore 追加（去重）+ 独立提交，
# 此后该路径改动由 ignore 规则自然吸收、不再产生散件告警。与 _COMMIT_STRAY_WIP
# 并存不互斥（提交留基线、untrack 断根，由处置者按复发形态选择）。
# spec_scoped=False + 执行端 signal_type 绑定守卫双保险，沿 _COMMIT_STRAY_WIP
# 同款先例（design D4：resolve_choice 非作用域全表反查通道对本动作同样可达，
# git 写暴露面由执行器收口到 maintree_stray_wip_stale）。
_UNTRACK_STRAY_WIP = {
    "id": "untrack_stray_wip",
    "label": "根治·散件出库",
    "desc": "复发型散件当场断根：对信号清单内文件执行 git rm --cached 出库、"
            ".gitignore 追加条目（已存在则不重复写）并以独立提交落地"
            "（结果附 untrack 清单与提交 hash；全局信号可执行）",
    "action": "untrack_stray_wip",
    "spec_scoped": False,
    # 主树 git 写 + 生成物判定依赖人工核对（同 commit_stray_wip 口径）
    "risk_tier": "state-advance",
}

# evo-stray-untracked-escalation 3.2：untracked 散件认领裁决（全局信号，
# spec 恒 None）。tracked 桶的 commit/untrack 不可复用：git rm --cached 对
# untracked 路径无语义、git add/commit 会把散件转正式 tracked 内容——认领
# 语义是「显式归档 / 补 ignore / 删除 / 认领登记」四选一（登记为
# evo-untracked-stray-content-claim 1.2 增补）。spec_scoped=False 硬约束同款
# （全局信号守卫拒 spec_scoped 选项）；执行端 signal_type 绑定白名单双保险
# （admin_actions.UNTRACKED_CLAIM_SIGNAL_TYPES 仅收录 maintree_untracked_stray_
# escalated，姊妹 info 信号与 tracked 桶信号拒绝、零 git 写零文件触碰，
# design D4：resolve_choice 非作用域全表反查通道对本组动作同样可达）。
_ARCHIVE_UNTRACKED_STRAY = {
    "id": "archive_untracked_stray",
    "label": "认领·归档散件",
    "desc": "显式归档：把信号清单内 untracked 散件移入登记目录 "
            ".fenix/stray-archive/<时间戳>/（保留相对路径，登记目录追加 "
            "ignore 规则并以独立提交落地，不再触发盘点告警）",
    "action": "archive_untracked_stray",
    "spec_scoped": False,
    # 文件搬迁依赖人工归属判断（可回搬但误判非自限）
    "risk_tier": "state-advance",
}
_IGNORE_UNTRACKED_STRAY = {
    "id": "ignore_untracked_stray",
    "label": "认领·追加 ignore",
    "desc": "把信号清单内 untracked 路径追加进 .gitignore（去重：条目已存在"
            "或既有规则已覆盖的不重复写，独立提交落地）",
    "action": "ignore_untracked_stray",
    "spec_scoped": False,
    # ignore 规则影响后续 tracked 判定，依赖人工归属判断
    "risk_tier": "state-advance",
}
_DELETE_UNTRACKED_STRAY = {
    "id": "delete_untracked_stray",
    "label": "认领·删除散件",
    "desc": "删除信号清单内的 untracked 散件文件（不可逆，仅普通文件，"
            "执行前二次确认）",
    "action": "delete_untracked_stray",
    "destructive": True,
    "spec_scoped": False,
    # 文件删除不可逆（终局）。有意不进 ADMIN_CHAIN_EXCLUDED_CHOICE_IDS：
    # 保留 agent 通道可达——受 UNTRACKED_CLAIM_SIGNAL_TYPES 信号绑定白名单
    # 收口（仅 maintree_untracked_stray_escalated 可触达）、risk_tier=terminal
    # 拦自动执行引擎，删除对象限信号清单内普通文件；与 abandon 档位差异
    # （spec 状态机终局弃单、不可归约）见排除集常量处注释。
    "risk_tier": "terminal",
}

# evo-untracked-stray-content-claim 1.2：认领·登记白名单（第四裁决，全局信号）。
# 既有三裁决对内容型散件全部错配（proposal 实证）：归档对持续创作无效
# （fenix-website articles/ 归档后次日同路径再现且内容增长）、ignore 方向性
# 错误（把正被创作的内容资产脱库）、删除不可逆。认领登记＝人工对主树目录
# 的归属声明：清单内散件按「最浅全 untracked 祖先目录」推导目录前缀集登记
# 进 stray_wip registry claimed_dirs 分区（零 git 写、零 .gitignore 追加、
# 不触碰文件本体），登记后同路径前缀退出 untracked 盘点信号面；撤销＝人工
# 编辑 registry 文件删除条目（resolve_note 留痕可回溯）。仅接 escalated
# 通道——first_sight/stale 姊妹 info 信号维持只告警设计（收录即降噪破防的
# 既定注记不破）。
_CLAIM_REGISTER_UNTRACKED_STRAY = {
    "id": "claim_register_untracked_stray",
    "label": "认领·登记白名单",
    "desc": "把信号清单内 untracked 散件按「最浅全 untracked 祖先目录」推导"
            "目录前缀集，登记进 stray_wip registry claimed_dirs 认领分区"
            "（零 git 写、零 .gitignore 追加、不触碰文件本体），登记后同路径"
            "退出 untracked 盘点信号面；散文件无 untracked 祖先时登记该文件"
            "路径本身，不会 claim 到含 tracked 内容的祖先目录或仓库根",
    "action": "claim_register_untracked_stray",
    "spec_scoped": False,
    # 认领过宽会遮蔽真实无主散件（依赖人工归属判断）；registry 条目载
    # claimed_by/claimed_at 可审计、删条目可撤销（非终局，非 destructive）
    "risk_tier": "state-advance",
}

# evo-add-adjudication-choice-coverage-and-stale-nudge 1.1：env 处置回执校验
# 失败族二选（spec 作用域）。发射点 admin_monitor._check_env_fix_receipts 直接
# store.append（kind=ESCALATION），不经 family 中心 choices 快照单点——选项由
# 读侧 _with_registry_choices 在告警区渲染与 alert-resolve 回退时注入。二选
# 语义：确认已修复（action=ignore 仅关告警，落地判定过窄误报的一键收口，
# proposal 实证 fenix-website 宿主已终态 done 的回执告警滞留 47.7~60.8h
# 无法一键关闭）/ 环境仍阻塞（复用既有 reset_verification 执行器，仅冻结/
# blocked 宿主放行——终态宿主走前者收口，reenv 重验对终态 spec 必败）。
_ENV_FIX_CONFIRM_RESOLVED = {
    "id": "env_fix_confirm_resolved",
    "label": "确认已修复·收口",
    "desc": "确认宿主 spec 环境问题已修复或已终态收敛：仅关闭本条回执校验"
            "告警，不改动 spec 状态（终态宿主唯一收口）",
    "action": "ignore",
    "spec_scoped": True,
    # 「确认已修复」是判断性声明（误关会遮蔽真实未落地处置），非自限
    "risk_tier": "state-advance",
}
_ENV_FIX_REENV_REVERIFY = {
    "id": "env_fix_reenv_reverify",
    "label": "环境仍阻塞·重置重验",
    "desc": "确认环境仍阻塞：复用重置验证重跑执行器（仅宿主 spec 冻结/"
            "blocked 时可用，终态 spec 请用「确认已修复·收口」）",
    "action": "reset_verification",
    "spec_scoped": True,
    # 复位执行器自带冻结/blocked 前置门（非冻结态执行必败），「环境仍阻塞」
    # 是判断性声明，非自限
    "risk_tier": "state-advance",
}

# evo-add-adjudication-choice-coverage-and-stale-nudge 1.1：回归契约缺段信号
# 全局三选（spec_scoped=False 硬约束——verify_regression_missing 是 spec=None
# 的全局信号，spec_scoped 动作会被全局信号守卫拒、永远执行不了）。三项均为
# 回归根治件落地前的过渡 shim（desc 注明让位关系）：根治件归档后连同注册桶
# 一并摘除（摘除不影响已 resolve 记录）。disable/waive 属项目级持久静默
# （类比 grant_env_exemption），已列入 ADMIN_CHAIN_EXCLUDED_CHOICE_IDS——
# 链上 Admin 对本信号仅可选 draft_minimal_regression（清 escalated 重投走
# 既有「仅补 regression 段」补段流程，下一轮摄取重投一次，补段成功由
# pre-probe 自动闭环，补段失败回归既有信号节流不成风暴）。
_DISABLE_REGRESSION_LANE = {
    "id": "disable_regression_lane",
    "label": "停用回归提醒车道",
    "desc": "写 .fenix/regression_lane.json mode=disabled：code-fix 回归契约"
            "守卫不再发 verify_regression_missing 信号（fail-closed 阻断行为"
            "不变），删除该文件即恢复；过渡 shim——回归根治件落地后摘除",
    "action": "disable_regression_lane",
    "spec_scoped": False,
    # 项目级持久静默（提醒车道停用），依赖人工拍板
    "risk_tier": "state-advance",
}
_DRAFT_MINIMAL_REGRESSION = {
    "id": "draft_minimal_regression",
    "label": "补最小测试体系",
    "desc": "清当前信号 escalated 标记重投 Administrator，走既有「仅补 "
            "regression 段」流程补最小可产出 JUnit XML 的测试命令（不批量清"
            "历史记录，防重投风暴）；过渡 shim——回归根治件落地后摘除",
    "action": "draft_minimal_regression",
    "spec_scoped": False,
    # 重投一次走既有节流与前置探测闭环（补段成功自动收口），非自限程度最低
    # 但仍依赖 Administrator 补段判断
    "risk_tier": "state-advance",
}
_WAIVE_REGRESSION_MISSING = {
    "id": "waive_regression_missing",
    "label": "框架豁免回归段",
    "desc": "写 .fenix/regression_lane.json mode=waived：回归契约守卫把缺失 "
            "regression 段视同已豁免（不再发信号、不再阻断批次），删除该"
            "文件即恢复；过渡 shim——回归根治件落地后摘除",
    "action": "waive_regression_missing",
    "spec_scoped": False,
    # 项目级持久豁免（质量闸门让位语义），依赖人工拍板
    "risk_tier": "state-advance",
}

_ADJUDICATION_REGISTRY: dict = {
    # ── 验证循环耗尽族 ────────────────────────────────────────────
    "impl_budget_exhausted": (
        {
            "id": "continue_auto_fix",
            "label": "继续自动修复",
            "desc": "解冻并重置实现预算计数（重新获得完整实现预算），继续自动修复",
            "action": "continue_auto_fix",
            "spec_scoped": True,
            "risk_tier": "reversible-experiment",
        },
        _MANUAL_FIXED_REVERIFY,
        _FORCE_ADVANCE,
        _ABANDON,
    ),
    "judge_rerun_cap": (
        {
            "id": "manual_fixed_reverify",
            "label": "人工已修复·重置验证重跑",
            "desc": "人工已修复验证链问题：清场景文件与 judge/验证计数器后重置重验",
            "action": "reset_verification",
            "spec_scoped": True,
            "risk_tier": "reversible-experiment",
        },
        _FORCE_ADVANCE,
        _ABANDON,
    ),
    "verify_fail_escalation": (
        {
            "id": "continue_auto_fix",
            "label": "继续自动修复",
            "desc": "解冻并重置验证失败轮计数（重新获得自动修复预算），继续自动修复",
            "action": "continue_auto_fix",
            "spec_scoped": True,
            "risk_tier": "reversible-experiment",
        },
        {
            "id": "manual_fixed_reverify",
            "label": "人工已修复·重置验证重跑",
            "desc": "人工已修复问题：清场景与验证失败轮计数后重置验证重跑",
            "action": "reset_verification",
            "spec_scoped": True,
            "risk_tier": "reversible-experiment",
        },
        _FORCE_ADVANCE,
        _ABANDON,
    ),
    # ── 链终点信号裁决桶（add-chain-signal-buckets 1.1）─────────────────
    # 升级面新增 signal_type 注册表 MUST 同步登记桶（registry 契约）：
    # 缺桶是结构性空转——链上白名单空集使 Admin 任何产出判越界转单
    # Arbiter、人工 alert-resolve 因空选项集直接 400，一条信号烧两条
    # agent run 且信号最终仍不收口（warning_stale_triage / blocked_stuck
    # 同族先例）。登记后发射点 family.py _send_human_escalation_alert 的
    # choices 快照单点自动取到新桶，发射点代码零改动。
    #
    # verify_repeat_failure：连续 ≥2 轮同失败签名直发 Arbiter 早期调查
    # （verification/escalation.py maybe_emit_verify_repeat_failure），
    # 链终点 arbiter-escalated 上升为人工裁决包。存量实弹（Fenix Harness 链
    # chain-1796275619558-f757c7c0）：3/3 轮同签名，唯一收敛动作=人工合回
    # 已验证修复分支——红线 3 禁 Agent 代行 merge 产品分支，故不新增
    # merge 执行器动词，manual_fixed_reverify（人工已修复，重置验证重跑）
    # 语义已覆盖「人工链外合回 → 解冻重验」完整出口（系统只接「已修复」
    # 事实，人类操作在系统外）。
    "verify_repeat_failure": (
        # 知情确认（保持冻结不动作）：复用 token_budget 同款五元组形态
        # （action=ignore / spec_scoped=False / reversible-experiment），
        # desc 带信号特定文案就地声明（头注约定：desc 差异不强行合并）。
        {
            "id": "ignore",
            "label": "知情确认",
            "desc": "确认保持冻结不动作（如人工已在链外接管），仅关闭本条告警",
            "action": "ignore",
            "spec_scoped": False,
            # 纯知情确认零状态触碰，问题复发自然再告警（自限，同 token_budget）
            "risk_tier": "reversible-experiment",
        },
        # 主出口：人工在链外完成合回后解冻重置验证重跑（单源常量按引用复用）。
        _MANUAL_FIXED_REVERIFY,
        # 降级出口（人类专属排除集）：跳过重验直接推进收尾。
        _FORCE_ADVANCE,
        _ABANDON,
    ),
    # scenario_defect_reroute_exhausted：验证失败清单全为场景缺陷
    # （product-bug=0）且改道重派预算耗尽，升级人工（verification/
    # escalation.py 改道止损 :2103 与场景原地修复再次耗尽 :3325 两发射点，
    # 均经 escalation_notifier 单点）。选项集与两发射点 recommended_action
    # 文案已列人工出口①②③④一一对应，文案与注册表互为印证。
    "scenario_defect_reroute_exhausted": (
        # ①③：场景修复 / 场景集过时删除冻结集重新出题——单源常量按引用
        # 复用，requires_payload=True 载荷门原样生效。
        _REVISE_SCENARIO_REVERIFY,
        # ②：确认为真产品缺陷，打回 implementer 续做（解冻清重试计数 →
        # ready 重派实现车道，修真缺陷而非场景）。
        {
            "id": "continue_auto_fix",
            "label": "打回实现·继续修复",
            "desc": "确认为真产品缺陷：解冻并清重试计数，打回 implementer 续做",
            "action": "continue_auto_fix",
            "spec_scoped": True,
            "risk_tier": "reversible-experiment",
        },
        # ④：人工处置完成后重置验证重跑（单源常量按引用复用）。
        _MANUAL_FIXED_REVERIFY,
        _ABANDON,
    ),
    # ── env 豁免握手 inconclusive 停车族（fix-env-exemption-exit-reachability
    # 4.1）────────────────────────────────────────────────────────
    # judge 已裁决全部失败归 env、豁免握手拦截（无 admin 放行记录不落
    # verified）后的升级停车。三选一：授予豁免（落 DISPOSITION 放行记录 +
    # 重置重验，下轮 verified 合法生效带豁免回链）/ 修环境重置重验 / 放弃。
    # 消费通道为 ESCALATION（前端告警区下拉），不加入 SIGNAL_CHANNEL_SIGNAL_
    # TYPES——SIGNAL 通道（Administrator 自动核查）与人工 choices 双通道并存。
    "inconclusive_loop": (
        {
            "id": "grant_env_exemption",
            "label": "授予 env 豁免",
            "desc": "确认失败确属环境且不可修复：落 env 豁免放行记录并重置验证"
            "重跑（下轮 verified 合法生效，报告带豁免回链）",
            "action": "grant_env_exemption",
            "spec_scoped": True,
            # 豁免是 spec 级持久放行语义（质量闸门让位），「确属环境且不可
            # 修复」本身是判断性声明——误放行非自限，不自动执行
            "risk_tier": "state-advance",
        },
        # register-revise-scenario-choice-on-intervention-signals 1.2：本桶
        # 内联声明提为模块常量 _REVISE_SCENARIO_REVERIFY（字段逐字不变，
        # 行为零变化），与新注册的 manual-intervention / verify_env_blocked
        # 两桶按引用共享同一单源。
        _REVISE_SCENARIO_REVERIFY,
        _MANUAL_FIXED_REVERIFY,
        _ABANDON,
    ),
    "redispatch_loop_detected": (
        {
            "id": "continue_auto_fix",
            "label": "继续自动修复",
            "desc": "解冻并清同因重派计数（同因重试从零起算），继续自动修复",
            "action": "continue_auto_fix",
            "spec_scoped": True,
            "risk_tier": "reversible-experiment",
        },
        _MANUAL_FIXED_REVERIFY,
        _FORCE_ADVANCE,
        _ABANDON,
    ),
    # ── 场景争议升级族（register-revise-scenario-choice-on-intervention-
    # signals 1.3）────────────────────────────────────────────────
    # 场景争议类升级实际流经的两信号：manual-intervention（Administrator
    # 处置请求转人工边，arbiter.py ARBITER_TRIGGER_SIGNAL_TYPES）、
    # verify_env_blocked（pipeline 争议/环境阻塞，arbiter.py / engine.py）。
    # 立项来源（两次实弹发作，结构性缺口同族）：2026-10-30
    # evo-refine-midflight-outlier-dims、2026-11-03 add-knowledge-inbox-
    # pipeline——revise_scenario_reverify 此前仅注册于 inconclusive_loop 桶，
    # resolve_choice 对 spec_scoped 动作的未注册信号返回 scoped-no-reverse
    # （有意防御，不拆），载荷完美也必被拒，每次烧满 admin run 预算后冻结
    # 转人工。两桶按引用复用 _REVISE_SCENARIO_REVERIFY 单源常量，
    # requires_payload 载荷门（处置产物硬门 / 自动执行通道）原样生效。
    # 单选项桶是有意收窄：不追加 grant_env_exemption 等其他选项（无实弹
    # 证据支撑，两次事故均为 revise_scenario_reverify），自由处置
    # （choice_id=None）通道不受影响，注册面不扩权。
    "manual-intervention": (_REVISE_SCENARIO_REVERIFY,),
    "verify_env_blocked": (_REVISE_SCENARIO_REVERIFY,),
    # ── blocked_stuck 桶（evo-env-fix-reverify-linkage 1.3）──────────────
    # blocked_stuck（blocked 悬置升级）处置成功的机械出口即「已修复→重置验
    # 证重跑」：manual_fixed_reverify（action=reset_verification，blocked→
    # testing/ready 复位直通道 + 重验派发）。单选项桶有意收窄（注册纪律同
    # manual-intervention / verify_env_blocked 先例）：revise_scenario_
    # reverify 等载荷型出口无实弹证据支撑不收录，自由处置（choice_id=None）
    # 通道不受影响，注册面不扩权。注册前缺口（实弹）：resolve_choice 对
    # spec_scoped 动作返回 scoped-no-reverse，admin 产出 manual_fixed_
    # reverify 被拒，每轮烧满预算后冻结转人工（cloud-phone 实例
    # web-browser-client 2026-11-11 admin run 实证）。
    "blocked_stuck": (_MANUAL_FIXED_REVERIFY,),
    # ── 验证 warning 悬置分诊族（evo-register-warning-stale-triage-bucket）──
    # 验证管线在「同一 spec 场景连续 ≥2 轮 warning」时发出
    # （core/pm_engine/verification/escalation.py），指向「需人工 triage 判断
    # 是否真缺陷被悬置」。注册前缺桶的结构性后果：链上白名单空集 → 任何
    # Admin 产出被判越界转 Arbiter、人工 alert-resolve 因空 choice 集 400
    # （2026-11-12 实弹：1 admin run + 2 arbiter run 全空转，信号仍
    # handled=false）。两选项：ack_triage 留痕收口（自限，复发再告警）/
    # revise_scenario_reverify 按引用复用单源常量（requires_payload 载荷门
    # 原样生效）。不追加 grant_env_exemption / abandon 等人类专属项——
    # 若需人类拍板仍走链终点升级；验证翻绿不等于 triage 完成，不接自动闭环
    # （alert_lifecycle 零改动）。
    "warning_stale_triage": (_ACK_TRIAGE, _REVISE_SCENARIO_REVERIFY,),
    # ── 评审族 ───────────────────────────────────────────────────
    "spec-review-rejected": (
        {
            "id": "revise_reproposal",
            "label": "已修订方案·重新评审",
            "desc": "人工已按否决意见修订方案（proposal.md/design.md）：清否决计数、"
            "解冻回 reviewing 重新评审",
            "action": "revise_reproposal",
            "spec_scoped": True,
            "risk_tier": "reversible-experiment",
        },
        {
            "id": "force_advance",
            "label": "接受现状推进",
            "desc": "人工裁定方向仍成立，豁免评审门推进到 done（留豁免痕）",
            "action": "force_advance",
            "spec_scoped": True,
            "risk_tier": "state-advance",
        },
        _ABANDON,
    ),
    "spec-review-incomplete": (
        {
            "id": "retry_review",
            "label": "重派评审",
            "desc": "评审链路已排查修复：解冻回 reviewing 重新派发评审",
            "action": "retry_review",
            "spec_scoped": True,
            "risk_tier": "reversible-experiment",
        },
        {
            "id": "skip_review_gate",
            "label": "人工授权跳过评审门",
            "desc": "评审器持续基础设施失败时人工授权放行：reviewing 直推 ready 进入"
            "正常实现调度（留授权痕）",
            "action": "skip_review_gate",
            "destructive": True,
            "spec_scoped": True,
            # 质量闸门人工授权放行（闸门让位语义），不自动执行
            "risk_tier": "state-advance",
        },
        _ABANDON,
    ),
    # ── token 预算 ───────────────────────────────────────────────
    "token_budget": (
        {
            "id": "ignore",
            "label": "知情确认",
            "desc": "确认 token 消耗符合预期，仅关闭本条告警，不改动 spec 状态",
            "action": "ignore",
            "spec_scoped": False,
            # 纯知情确认零状态触碰，预算再触线自然再告警（自限）
            "risk_tier": "reversible-experiment",
        },
        {
            "id": "freeze_stop_loss",
            "label": "冻结止损",
            "desc": "立即冻结该 spec（blocked + 冻结标记），停止自动派发止损",
            "action": "freeze_stop_loss",
            "spec_scoped": True,
            # 冻结标记解除需人工介入（误冻结非自限、停车等人工）
            "risk_tier": "state-advance",
        },
        {
            "id": "raise_budget",
            "label": "调大预算",
            "desc": "将 agents.token_budget_millions 翻倍并复位告警幂等标记，"
            "继续当前工作",
            "action": "raise_budget",
            "spec_scoped": False,
            # 预算翻倍是可逆配置写（失败=再触线再告警，连续 cap 节流成本放大）
            "risk_tier": "reversible-experiment",
        },
    ),
    # ── 配置裁决类（kind=SIGNAL，经 Administrator 处置契约消费，不经前端告警区）──
    "build_artifact_paths_missing": (
        {
            "id": "open_config",
            "label": "去配置表单裁决",
            "desc": "引导到 Dashboard 配置表单填写 worktree.has_build_artifacts / "
            "build_artifact_paths（本动作仅确认信号，不代填配置）",
            "action": "open_config",
            "spec_scoped": False,
            # 仅确认收口不修复（配置缺口仍在），关信号≠自愈，不自动执行
            "risk_tier": "state-advance",
        },
        {
            "id": "declare_no_artifacts",
            "label": "声明无产物",
            "desc": "探测确认项目无构建产物：写 has_build_artifacts=false 结案"
            "（留处置痕）",
            "action": "declare_no_artifacts",
            "spec_scoped": False,
            # 写配置判定的判断性声明（误声明使产物校验静默失效），不自动执行
            "risk_tier": "state-advance",
        },
        _ACK_SELF_HEAL,
        # 本桶末位追加 _ACK_SELF_HEAL：该桶 spec 允许为空串（可能全局形态的
        # 已注册桶，见 _ACK_SELF_HEAL 处注释），非作用域收口动作声明于此，
        # 供未注册 signal_type 经全表反查到达（fix-global-signal-choice-execution 1.3）。
    ),
    # ── 主树散件 WIP 滞留族（evo-add-commit-stray-wip-choice 1.1）──────
    # 全局信号（spec 恒 None，core/worktree_manager/stray_wip.py 周期盘点发射）。
    # 消费通道为 ESCALATION 语义的告警区下拉（STORED_SIGNAL_TYPES 已收录，
    # Administrator 自动唤起与 Dashboard 人工点击双通道并存）。10-02 以来
    # 四度同型裁决全部 choice_id=None 自由处置，登记一次即塌缩复发裁决代价。
    "maintree_stray_wip_stale": (
        _COMMIT_STRAY_WIP,
        _UNTRACK_STRAY_WIP,
    ),
    # ── 主树 untracked 散件滞留升级族（evo-stray-untracked-escalation 3.2）──
    # 全局信号（spec 恒 None，stray_wip 第二档升级发射）。姊妹 info 信号
    # maintree_untracked_stray_stale 维持无桶（只告警不处置）——本桶仅登记
    # 在升级信号上，四裁决由认领执行器消费（绑定白名单收口；登记裁决为
    # evo-untracked-stray-content-claim 1.2 增补）。
    "maintree_untracked_stray_escalated": (
        _ARCHIVE_UNTRACKED_STRAY,
        _IGNORE_UNTRACKED_STRAY,
        _DELETE_UNTRACKED_STRAY,
        _CLAIM_REGISTER_UNTRACKED_STRAY,
    ),
    # ── env 处置回执校验失败族（evo-add-adjudication-choice-coverage-and-
    # stale-nudge 1.1）────────────────────────────────────────────
    # env_fix_receipt_unverified（kind=ESCALATION，记录带 spec；发射点
    # admin_monitor._check_env_fix_receipts 直接 store.append，不经 family
    # 中心 choices 快照单点——选项由读侧 _with_registry_choices 在告警区
    # 渲染与 alert-resolve 回退时注入）。二选一：确认已修复收口（action=
    # ignore 仅关告警）/ 环境仍阻塞重置重验（复用 reset_verification，仅
    # 冻结/blocked 宿主放行；终态宿主用前者收口）。
    "env_fix_receipt_unverified": (
        _ENV_FIX_CONFIRM_RESOLVED,
        _ENV_FIX_REENV_REVERIFY,
    ),
    # ── 回归契约缺段信号族（evo-add-adjudication-choice-coverage-and-
    # stale-nudge 1.1）────────────────────────────────────────────
    # verify_regression_missing（kind=SIGNAL，spec=None 全局信号，发射点
    # code_fix.write_regression_signal，不入告警区——选项消费面是
    # Administrator 处置契约与 24h 附载，不承诺出现于 Dashboard 告警区
    # 下拉）。全局三选：停用提醒车道 / 补最小测试体系（链上 Admin 唯一
    # 可达项）/ 框架豁免。均为回归根治件落地前的过渡 shim，根治件归档后
    # 连同注册一并摘除。
    "verify_regression_missing": (
        _DISABLE_REGRESSION_LANE,
        _DRAFT_MINIMAL_REGRESSION,
        _WAIVE_REGRESSION_MISSING,
    ),
}

# 只读契约结构化（code-review item fb6a53a88d08）：构造期先以普通 dict 组装
# （选项常量被多信号按引用复用，组装逻辑不受影响），再整体冻结——外层注册表
# 与各选项 dict 均为 MappingProxyType，就地改写直接 TypeError。
ADJUDICATION_CHOICES: MappingProxyType = MappingProxyType({
    sig: tuple(MappingProxyType(choice) for choice in choices)
    for sig, choices in _ADJUDICATION_REGISTRY.items()
})


# ── 风险档位（add-adjudication-auto-exec 1.2）────────────────────────
# 三档枚举与缺档兜底口径单点。策略引擎（core/admin_auto_exec.py）仅自动执行
# reversible-experiment 档；档位排序供「共存更高档 pending 告警」判据（判据③）
# 比较，值即序（字典序与档位高低一致，勿改字面量形态）。
RISK_TIER_REVERSIBLE = "reversible-experiment"
RISK_TIER_STATE_ADVANCE = "state-advance"
RISK_TIER_TERMINAL = "terminal"
RISK_TIERS: tuple = (
    RISK_TIER_REVERSIBLE,
    RISK_TIER_STATE_ADVANCE,
    RISK_TIER_TERMINAL,
)


def choice_risk_tier(choice) -> str:
    """选项 dict → 风险档位（缺档按最保守 terminal 兜底）。

    add-adjudication-auto-exec 1.2：历史条目/笔误漏声明 ``risk_tier`` 时
    MUST NOT 被策略引擎自动执行——兜底取 terminal（不自动执行档），保守
    方向安全。枚举外脏值同样按 terminal 兜底（不臆造档位）。消费侧（策略
    引擎、读侧投影）经本函数取档，MUST NOT 各自读键缺省（兜底口径单源）。
    """
    tier = (choice or {}).get("risk_tier")
    return tier if tier in RISK_TIERS else RISK_TIER_TERMINAL


# 模块加载期自检（code-review item cf4b9efbae3a）：resolve_choice 的全表反查
# 在首个命中即返回，其结论以「同一 id 在各信号下 action 语义一致、spec_scoped
# 取值一致、destructive 取值一致、requires_payload 取值一致、risk_tier 取值
# 一致」为前提（见 resolve_choice docstring），该不变式此前无任何断言钉死——
# 同一 id 若以作用域/非作用域（或带/不带 destructive 确认门字段、带/不带
# requires_payload 载荷声明位、带不同 risk_tier 档位）两种形态登记在不同桶，
# 反查判 scoped-no-reverse 还是放行、返回的选项触发不触发前端二次确认、缺载荷
# 拦不拦、自动执行引擎放不放行，都将取决于注册表插入顺序。此处遍历全表
# fail-fast：任一 id 跨桶出现 action/spec_scoped/destructive/requires_payload/
# risk_tier 冲突即在 import 期拒绝，不留给运行期静默漂移
# （code-review item 26a81a23b8da；requires_payload 位随
# fix-admin-choice-payload-and-scenario-pairing 1.1 并入同一不变式；
# risk_tier 位随 add-adjudication-auto-exec 1.2 并入同一不变式）。
def _assert_registry_consistency() -> None:
    first_seen: dict = {}
    for sig, choices in ADJUDICATION_CHOICES.items():
        for choice in choices:
            cid = choice.get("id")
            action = choice.get("action")
            scoped = bool(choice.get("spec_scoped", True))
            destructive = bool(choice.get("destructive", False))
            requires_payload = bool(choice.get("requires_payload", False))
            tier = choice_risk_tier(choice)
            prev = first_seen.get(cid)
            if prev is not None and (
                (prev[1], prev[2], prev[3], prev[4], prev[5])
                != (action, scoped, destructive, requires_payload, tier)
            ):
                raise AssertionError(
                    f"choice id {cid!r} 跨桶语义冲突：桶 {prev[0]!r} 声明 "
                    f"action={prev[1]!r}/spec_scoped={prev[2]}"
                    f"/destructive={prev[3]}/requires_payload={prev[4]}"
                    f"/risk_tier={prev[5]}，"
                    f"桶 {sig!r} 声明 "
                    f"action={action!r}/spec_scoped={scoped}"
                    f"/destructive={destructive}"
                    f"/requires_payload={requires_payload}"
                    f"/risk_tier={tier}；resolve_choice "
                    "全表反查在首个命中即返回，结论将取决于注册表插入顺序"
                )
            first_seen[cid] = (
                sig, action, scoped, destructive, requires_payload, tier,
            )


_assert_registry_consistency()

# 消费通道约定（registry spec.md）：除下列 SIGNAL 通道信号外，各信号的告警
# 记录均为 kind=ESCALATION（进前端告警区渲染下拉）；SIGNAL 通道信号写
# kind=SIGNAL 记录，不进前端告警区，其 choices 由 Administrator 处置契约
# （与 24h 附载）消费。
SIGNAL_CHANNEL_SIGNAL_TYPES = (
    "build_artifact_paths_missing",
    # evo-add-adjudication-choice-coverage-and-stale-nudge 1.1：
    # verify_regression_missing 同为 SIGNAL 通道（发射点
    # code_fix.write_regression_signal，spec=None 全局信号）。
    "verify_regression_missing",
)


def _norm_signal_type(signal_type) -> str:
    """signal_type 归一口径单源：str 后 strip。

    choices_for / is_adjudicable / resolve_choice 三处共用，防止带首尾
    空白的信号名在「是否注册」判别与选项解析间口径漂移
    （code-review item b968f70a98cc）。
    """
    return str(signal_type or "").strip()


def choices_for(signal_type) -> tuple:
    """按 signal_type 查询裁决选项集。

    未注册信号（含桶 0 知情/自愈类与 None/空值）返回空元组，不抛异常——
    发射点以「非空才写入 choices 字段」判定，桶 0 天然不携带。

    返回普通 dict 的逐项拷贝（选项字段全为标量，浅拷贝即完全隔离）：
    键访问/迭代/isinstance(dict)/JSON 序列化形态与原共享元组一致，消费方
    即便就地改写也只作用于拷贝，不污染注册表（code-review item fb6a53a88d08）。
    """
    return tuple(
        dict(choice) for choice in ADJUDICATION_CHOICES.get(_norm_signal_type(signal_type), ())
    )


def is_adjudicable(signal_type) -> bool:
    """该 signal_type 是否在注册表内（桶 2 真裁决类判别）。"""
    return _norm_signal_type(signal_type) in ADJUDICATION_CHOICES


# add-escalation-chain-admin-arbiter 2.4 / evo-block-admin-direct-exclusive-
# choice 1.1：全部 agent 驱动通道共用的执行排除集——预算/豁免/进度/闸门类
# 属人类拍板专属，环境运维子集之外的注册表选项不进 Admin 车道的
# chain_choices 注入面；链侧对产出 choice_id 复核同集，执行机器
# （admin_choice_exec.execute_choice_for_disposition，直派/自动执行/链
# closed 出口三通道共用）入口守卫同判本集。维护约定：新增人类拍板专属
# 选项时同步收录；链侧复核（escalation_chain._run_admin_phase 越界转单）、
# prompt 注入（escalation_chain._dispatch_admin）与执行机器守卫
# （is_human_exclusive_choice）共用本单源，不复制第二份名单。链上预算
# 调整不走 raise_budget——Arbiter 车道的 budget_override 动作面（task 3.2）
# 是唯一的链内预算变更通道。
# delete_untracked_stray 有意不收录：散件删除保留 agent 通道可达属设计
# 取舍，与 abandon 档位差异——abandon 是 spec 状态机终局弃单且不可归约；
# delete_untracked_stray 受 UNTRACKED_CLAIM_SIGNAL_TYPES 信号绑定白名单
# 收口（执行端 fail-closed，仅 maintree_untracked_stray_escalated 可触达）、
# risk_tier=terminal 拦自动执行引擎，删除对象限信号清单内普通散件文件；
# 主树散件处置出口依赖 Admin/链上通道机械执行闭环，不得截断。
ADMIN_CHAIN_EXCLUDED_CHOICE_IDS: frozenset = frozenset({
    "abandon",              # 弃单（spec 终态裁决，人类专属）
    "force_advance",        # 进度强推（状态机越权，人类专属）
    "freeze_stop_loss",     # 熔断冻结（止损拍板，人类专属）
    "grant_env_exemption",  # 环境豁免（重验计数豁免，人类专属）
    "raise_budget",         # 预算上调（成本拍板，人类专属）
    "revise_reproposal",    # 方案重提案（spec 内容裁决，人类专属）
    "skip_review_gate",     # 评审闸门跳过（质量闸门裁决，人类专属）
    # evo-add-adjudication-choice-coverage-and-stale-nudge 1.1：回归提醒
    # 车道的项目级持久静默/豁免（写 .fenix/regression_lane.json，删除文件
    # 即恢复）属人类拍板面专属（类比 grant_env_exemption）——链上 Admin
    # 对 verify_regression_missing 仅可选 draft_minimal_regression。
    "disable_regression_lane",   # 停用回归提醒车道（项目级持久静默，人类专属）
    "waive_regression_missing",  # 框架豁免回归段（质量闸门让位，人类专属）
})


def is_human_exclusive_choice(choice_id) -> bool:
    """choice_id 是否属人类拍板面专属执行排除集（1.1 单源判别助手）。

    strip 归一化成员判断：Administrator 产出 / 自动执行推荐的 choice_id
    可能携带首尾空白，归一后再比对；空值恒 False（无 id 无从越界）。
    链侧复核（escalation_chain 越界转单）与执行机器入口守卫
    （admin_choice_exec.execute_choice_for_disposition）共用本判别，
    拒绝文案前缀「choice 越界（人类拍板面专属）」随之同源（design D2）。
    """
    return str(choice_id or "").strip() in ADMIN_CHAIN_EXCLUDED_CHOICE_IDS


def choices_for_admin_chain(signal_type) -> tuple:
    """链上 Admin 拍板面（环境运维子集）：注册表全量滤除人类拍板专属项。

    add-escalation-chain-admin-arbiter 2.4。未注册信号返回空元组（与
    choices_for 同口径——链上自由处置不受注册表收束，排除集只过滤注册表
    选项的表达）；返回逐项浅拷贝（消费方可就地改写不污染注册表）。
    """
    return tuple(
        dict(choice) for choice in choices_for(signal_type)
        if str(choice.get("id") or "") not in ADMIN_CHAIN_EXCLUDED_CHOICE_IDS
    )


def registered_signal_types() -> tuple:
    """注册表覆盖的全部 signal_type（发射点接线测试清单）。"""
    return tuple(ADJUDICATION_CHOICES.keys())


# 全局形态信号判定（fix-global-signal-choice-execution 1.2）：spec 为 None/空
# 串，或被空 spec 占位符顶替——core/agent_runner/maintenance_runs.py 以
# 'global' 占位空 spec（run 名、pending 记录、AdminDisposition.spec 均由此），
# 使全局信号在执行端表现为存在 spec 名。
GLOBAL_SPEC_PLACEHOLDER = "global"


def is_global_spec(spec) -> bool:
    """spec 是否全局形态（空值或占位 'global'）——无具体 spec 可操作。"""
    s = str(spec or "").strip()
    # 精确字面量比较（占位符写入点恒产小写 'global'，见上方常量注释）：
    # 大小写不敏感会把真实名为 Global 的 spec 误判为全局形态。
    return (not s) or s == GLOBAL_SPEC_PLACEHOLDER


# ── 场景修订出口文件路径白名单（evo-fix-env-exemption-gate-conflict-… 2.1）──
# 修订出口只允许写「场景定义文件 + 夹具供给层」，防借修订改产品代码把验证
# 出口变成后门。场景定义文件（test_scenarios.json / _scenarios_full.json）由
# 执行器按固定文件名成对落盘、不经路径参数；本白名单约束的是夹具供给层
# 文件的相对路径（载荷 fixture_files[].path），以被验项目 project_root 锚定。
# 白名单不是黑名单：新增供给层目录须显式扩表（review 可见）。
SCENARIO_REVISION_ALLOWED_DIRS = (
    ".fenix/fixtures",   # 项目夹具供给目录（verify.yaml prepare 层供给的夹具资源）
    "fixtures",          # 被验项目自身夹具目录
    "tests/fixtures",    # 测试夹具目录
    "test/fixtures",
)
# 白名单内可直接改写的单文件（夹具供给层配置，非产品代码）
SCENARIO_REVISION_ALLOWED_FILES = (
    ".fenix/verify.yaml",
)


def validate_scenario_revision_paths(project_root, paths) -> str:
    """修订出口文件路径白名单校验（2.1；返回空串=全部合法，非空=拒绝理由）。

    规则（project_root 锚定，fail-closed）：
      0. paths 须为路径序列；误传单个路径字符串整体拒绝（防 for 按字符
         迭代把首字符当路径展示，code-review item 7dad3d40224f）；
      1. 空/非字符串路径拒绝；
      2. 绝对路径（os.path.isabs，含 ``~`` 展开与 Windows 盘符形态）拒绝
         ——不以 project_root 为锚的路径一概不收；
      3. normpath 折叠并统一分隔符为 ``/`` 后，仍含 ``..`` 前导段（越出
         project_root 的穿越）拒绝；
      4. 落点不在白名单目录/文件内 → 产品代码路径，拒绝。

    仅做路径形态判定，不做磁盘存在性检查（夹具文件可以是新建）。符号链接
    语义由写端实际机制决定：唯一写端 ``_exec_revise_scenario_reverify`` 经
    ``scenario_gate.atomic_write_text`` 落盘（mkstemp 临时文件 + os.replace）
    ——落点**末段**为符号链接时 rename 整体替换链接本身、不跟随写入；但
    **中间目录**若为指向项目外的符号链接，写端 ``mkdir`` 与 ``mkstemp`` 均
    跟随、夹具内容可落到白名单之外（现状不设防）。白名单只承诺「字面路径
    不可越出供给层」，末段替换与中间目录跟随均属写端语义，非本校验兜底。

    # [fenix-ignore:2cf2273e66dd] 知情接受：不做 realpath 收口——利用前提是
    # 项目内预存恶意中间符号链接（能预置链接者已有项目写权限、可直接改产品
    # 代码，白名单对其本不构成边界）；且本仓自身测试布局即合法地把 .fenix
    # 符号链接到项目外（.fenix/fixtures 属白名单合法路径），realpath 越界
    # 复核会误伤；真闭环须写端 O_NOFOLLOW（共享基建 atomic_write_text），
    # 非本纯形态校验职责。
    """
    # 入参形态守卫（code-review item 7dad3d40224f）：paths 误传单个路径
    # 字符串时 for 会按字符迭代，拒绝理由把首字符当路径展示、误导排查；
    # 此处显式拒绝并点明形态错误，不静默归一掩盖调用方笔误。
    if isinstance(paths, str):
        return "paths 入参须为路径列表（收到字符串，请传 [path, ...]）"
    # 形态守卫补充（code-review item 05e2b4f09119）：其余不可迭代标量
    # （程序化直调误传整数等）会在下方 for 迭代处抛 TypeError 穿透，违背
    # 「返回空串或拒绝理由、不抛异常」的校验器契约；try iter 试迭代探形，
    # None/0 等 falsy 值仍落既有 `paths or []` 空集口径不受影响，dict 等
    # 合法可迭代形态不误伤。
    try:
        iter(paths or [])
    except TypeError:
        return "paths 入参须为路径列表（收到不可迭代标量，请传 [path, ...]）"
    base = os.path.abspath(str(project_root or ""))
    for raw in paths or []:
        p = str(raw or "").strip()
        if not p:
            return "夹具文件路径为空"
        # 盘符形态收窄检测（code-review item 23a1060d9490）：此前「首段含
        # 冒号即拒」会把 POSIX 合法的含冒号相对路径（如 run@10:30.log、
        # logs:latest/x.yaml）误判为 Windows 盘符；本守卫意图（规则 2）仅
        # 拒盘符形态，收窄为「首段以单字母+冒号开头」——无分隔符的 C:\evil
        # 形态首段是整串，用 match（非 fullmatch）保证仍被此门拦截并以
        # 「绝对路径」归因。白名单目录首段（.fenix/fixtures/tests/test）前
        # 两字符均非「字母+冒号」，合法夹具路径零影响。
        if p.startswith("~") or os.path.isabs(p) or re.match(
            r"[A-Za-z]:", p.split("/")[0]
        ):
            return f"拒绝绝对路径（修订仅允许项目内相对路径）：{p}"
        norm = os.path.normpath(p)
        # 分隔符统一为 "/" 后再做穿越判定与白名单比对（Windows 宿主上
        # normpath 输出反斜杠分隔，按 "/" 切分会与白名单整体失配，对一切
        # 合法夹具路径 fail-closed 全拒）；POSIX 上 os.sep 即 "/"，本替换
        # 为空操作、行为不变。
        norm = norm.replace(os.sep, "/")
        # ``..`` 须按整段精确匹配（code-review item e7289a7bd03e）：
        # startswith('..') 会误拒 '..data/x' 这类以两点开头、但首段并非
        # ``..`` 段、并不越出项目根的合法目录名
        if norm == "." or norm == ".." or norm.startswith("../"):
            return f"拒绝路径穿越（越出项目根）：{p}"
        # project_root 锚定复核：base 拼接归一后必须仍落在 base 内（双重
        # 保险——norm 已无前导 ``..``，此处防 project_root 形态异常）
        anchored = os.path.abspath(os.path.join(base, norm))
        if anchored != base and not anchored.startswith(base + os.sep):
            return f"拒绝路径穿越（越出项目根）：{p}"
        parts = [seg for seg in norm.split("/") if seg not in ("", ".")]
        if not parts:
            return f"路径为项目根本身：{p}"
        posix_rel = "/".join(parts)
        # 目录条目走前缀语义（子路径合法）；文件型条目
        # （SCENARIO_REVISION_ALLOWED_FILES，如 .fenix/verify.yaml）只做整路径
        # 相等匹配（code-review item eac5533dfa76）：文件的子前缀路径在磁盘上
        # 不可能落盘，放行只会把失败推迟到执行器写盘阶段——整路径匹配使
        # 「校验通过 ⇒ 可写」不变式成立
        if not any(
            posix_rel == a or posix_rel.startswith(a + "/")
            for a in SCENARIO_REVISION_ALLOWED_DIRS
        ) and posix_rel not in SCENARIO_REVISION_ALLOWED_FILES:
            return (
                "路径不在夹具供给层白名单内（产品代码路径拒绝；仅允许 "
                f"{', '.join(SCENARIO_REVISION_ALLOWED_DIRS + SCENARIO_REVISION_ALLOWED_FILES)}）：{p}"
            )
    return ""


def resolve_choice(choice_id, signal_type=""):
    """choice_id → (选项 dict 拷贝 | None, 拒绝原因)（注册表单源解析）。

    解析序与 ``execute_adjudication_choice`` 契约一致；执行器
    （admin_actions）与消费端守卫（admin_monitor._apply_choice_execution）
    共用本函数，防止双处解析漂移（fix-global-signal-choice-execution 1.1）：

    1. signal_type 已注册：桶内精确匹配；未命中 → (None, "not-in-bucket")
       （alert-resolve 契约「按 alert 的 signal_type 校验 choice_id 合法」，
       不跨信号放行）；
    2. signal_type 缺失/未注册：全表反查——同一 id 在各信号下 action 与
       destructive 语义一致（import 自检钉死，含确认门字段），但 spec 作用域
       动作（spec_scoped 缺省 True 保守）不再兜底放行
       （1.1 收紧只针对 spec_scoped 动作）→ (None, "scoped-no-reverse")；
       命中非作用域动作 → (拷贝, "")；
    3. 全表无此 id → (None, "unknown-choice")。

    返回选项的逐项拷贝（同 :func:`choices_for` 契约），消费方就地改写只作用
    于拷贝，不污染注册表。
    """
    cid = str(choice_id or "").strip()
    # 与 cid 同口径归一：带首尾空白的 signal_type 否则判为未注册、落入全表
    # 反查通道，非作用域动作被放行而同 id + 无空白 signal_type 会按
    # not-in-bucket 拒绝（code-review item 82900e54f287）
    sig = _norm_signal_type(signal_type)
    for c in ADJUDICATION_CHOICES.get(sig, ()):
        if c.get("id") == cid:
            return dict(c), ""
    if sig in ADJUDICATION_CHOICES:
        return None, "not-in-bucket"
    for sig_choices in ADJUDICATION_CHOICES.values():
        for c in sig_choices:
            if c.get("id") == cid:
                if c.get("spec_scoped", True):
                    return None, "scoped-no-reverse"
                return dict(c), ""
    return None, "unknown-choice"


def choice_requires_payload(choice_id, signal_type="") -> bool:
    """choice_id → 该选项是否强制要求 JSON 载荷（requires_payload 单源解析）。

    fix-admin-choice-payload-and-scenario-pairing 1.1：载荷要求判定收敛
    注册表单源——消费侧（处置产物硬门、自动执行通道）只读本助手，MUST NOT
    各自硬编码选项名单（新增载荷型选项时双处漏改即复发的先例教训）。内部走
    :func:`resolve_choice` 单源解析，与执行器/守卫同一解析序：

    - 注册桶内精确命中 → 选项声明位（未声明键按 False 缺省）；
    - choice 未注册 / 不在桶内 / 解析异常 → 兜底 False（缺省不拦处置，
      载荷合法性仍由执行器既有解析失败路径拒绝，不新增爆炸半径）。
    """
    # [fenix-ignore:c1e281f5786c] 解析异常按 False 放行是 docstring 已声明依据的 fail-open 缺省（载荷合法性由执行器缺载荷拒绝路径兜底），非缺陷维持现状
    try:
        choice, _reason = resolve_choice(choice_id, signal_type)
    except Exception:  # noqa: BLE001 — 注册表不可用时缺省不拦（执行器兜底）
        return False
    return bool((choice or {}).get("requires_payload", False))
