# 提案：散件 WIP 升级条目的指纹入库自动核销

## Why

evo-add-stray-wip-claim-reconcile 已交付「散件指纹入库自动核销升级告警」，但实现面只对 kind=SIGNAL 记录生效（core/admin_store.py:85 CLAIM_RESOLVE_BY 白名单、core/worktree_manager/stray_wip.py:931 _claim_reconcile_locked），同族的 kind=escalation 记录不在探测面。dsh-plugins 2026-11-30 实测缺口兑现：底层信号 5795648c7fef 在用户提交 34a8652（仅 fenix-dsh-brand-fenix/client.js 一文件）后 1 分钟被 auto-resolve-claim 核销（resolve_note 载提交全 hash），而同族两条升级记录 6485c9e817ca（major）与 7e329471e320（critical）在标的物已入库、工作区 clean 后仍 handled=False 悬挂 13.6 小时以上，每日数据摘要继续按「未处理」呈报已解事项。该族历史损失已量化：两窗 14 次处置 run 合计约 $11.8（evo-persist-stray-tracked-registry 提案记载），本窗再产生 1 信号+1 处置 run（$0.96）+2 条悬挂升级。待消费草稿 bff2ae6556ae 只把核销面放宽到 disposition 且非目标明文排除 escalation 语义改动；c1a2beb174b7 注册表不含本族且保留孤儿 fail-closed——escalation 面无承接件。

## What Changes

- **升级条目纳入认领探测（core/worktree_manager/stray_wip.py）**：_claim_reconcile_locked 的探测面从 kind=SIGNAL 扩至 maintree_stray_wip_stale 族 kind=escalation 记录。升级条目无结构化指纹字段，文件集经 evidence 文本回提取获得（复用已交付件的存量回填提取器）；检测指纹文件集全部被 main 基线后新提交覆盖且工作区 clean 时核销该升级条目（handled=True、handled_by=auto-resolve-claim-escalation、resolve_note 回填认领提交 SHA 与「标的物已消解」注记）。
- **核销写回与存量回填（core/admin_store.py）**：escalation 条目的核销写回路径；旧形态升级条目按 evidence 回提取参与同一探测，回提取失败保守跳过（对齐既有白名单+保守缺省形态）。
- **摘要语义**：核销后的升级条目不再进入「未处理」计数面（每日自省摘要按 handled 状态自然收敛，无需额外注入）。

## Capabilities

- `specs/stray-wip-claim-reconcile/spec.md` — MODIFIED：散件 WIP 处置链升级条目的指纹核销收口

## Impact

- 受影响模块：core/worktree_manager/stray_wip.py（探测面扩展+回提取复用）；core/admin_store.py（escalation 核销写回+存量回填）；新增专项测试。
- 兼容性：只对 maintree_stray_wip_stale 族 kind=escalation 记录生效；回提取失败/非 git 仓库/部分文件未入库全部保守跳过零行为变化；孤儿处置组 fail-closed 升级语义不变（evo-admin-orphan-effect-generation-aware 管辖「处置已生效被新代际取代」亚型，与本条「处置未生效但标的物被人工提交消解」正交）；处置侧零触碰+升级节奏零改动。
- 无 UI、无数据迁移、无配置键；直接效果：人工提交认领后，同族悬挂升级在下一轮盘点自动附「标的物已消解」注记并收口。