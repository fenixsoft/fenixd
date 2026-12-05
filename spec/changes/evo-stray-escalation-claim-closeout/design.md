# 设计：散件 WIP 升级条目指纹核销收口

## 背景

evo-add-stray-wip-claim-reconcile 落地了「指纹文件集全部入库→signal 条目自动核销」并在 2026-11-30 实战生效（5795648c7fef 于人工提交 34a8652 后 1 分钟核销）。但同族 kind=escalation 记录不在 CLAIM_RESOLVE_BY 白名单与 _claim_reconcile_locked 探测面内，实测两条升级（6485c9e817ca/7e329471e320）在标的物入库后悬挂 13.6 小时以上。升级条目与 signal 条目的结构差异：无结构化 fingerprint_files 字段，文件集只在 evidence 文本中。

## 方案

1. **探测面扩展**：_claim_reconcile_locked（core/worktree_manager/stray_wip.py:931）在现有 signal 扫描后追加 escalation 扫描段：按 kind=escalation + maintree_stray_wip_stale 族签名过滤，复用已交付件的 evidence 文件集回提取器（存量回填路径）取得文件集；为避免每轮重复解析，回提取结果按条目 id 缓存于内存（进程内即可，失败结果不缓存以便 evidence 修订后重试）。
2. **核销语义**：命中（文件集全入库+工作区 clean）时经 AdminStore 写 handled=True、handled_by="auto-resolve-claim-escalation"、resolve_note="标的物已消解：文件集已由提交 <SHA> 认领入库，请确认是否仍需建立 worktree 车道"；核销记录本身不进入处置留痕面（与 signal 核销同形态）。
3. **边界**：仅 maintree_stray_wip_stale 族 kind=escalation；孤儿处置组生效核查升级的 evidence 无文件清单，回提取自然失败→保守跳过，维持 fail-closed 人工出口（evo-admin-orphan-effect-generation-aware 的代际感知管另一亚型，互不覆盖）。disposition 面归待消费草稿 bff2ae6556ae，本件不触碰。覆盖判定基线取 escalation 条目自身 created：认领提交早于升级条目创建的边缘形态（升级链在提交后才成条）覆盖判定保守失败→继续悬置（等于现状，保守侧正确），MUST NOT 以放宽基线换取覆盖面。

## 兼容性与风险

- 探测为纯读（git log/check-ignore）+ 单条写回；失败路径全部保守跳过。
- 误核销风险：文件集回提取把无关路径当文件集→核销了不该核销的升级。缓解：回提取复用已交付件同款提取器（该件已实战验证）；核销 resolve_note 必附 SHA 供人工复核，误核销可手工改回。
- 与「同指纹一次性告警」语义兼容：核销只动台账状态，不动盘点指纹与复位逻辑。