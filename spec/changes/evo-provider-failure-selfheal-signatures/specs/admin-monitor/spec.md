# Spec: admin-monitor（daemon 错误升级与自愈豁免）

## 能力定义

admin_monitor 对 daemon 日志 ERROR 做指纹聚合与升级探测：同错误指纹在窗口内复现达阈值即升级 critical 告警并建议人工检查；对已知的「自愈链路留痕」类错误形态，经 SELF_HEAL_ERROR_SIGNATURES 注册表豁免——命中签名只压制升级（不产 critical、不召唤 Administrator），日志行原样保留，并留可审计命中计数；签名安静 24 小时后告警自动结账。

## 签名条目 schema（本变更新增维度）

- 既有：{name, component, message_prefix, consumer}——component 等值+message 前缀匹配。
- 新增可选：message_contains 子串列表，与既有字段 AND 语义（component 等值+列表内每个子串全部命中才豁免）；条目缺省无该键时行为与既有完全一致。设计动机：provider 链失败的判别特征（0-rounds 文案、provider 标记）位于错误消息中后段，前缀匹配够不着；AND 语义保证宽形态（如任何 run 失败）不被单值误豁免。

## provider 链失败签名族（本变更新增）

- 形态：组件（code-fix/fenixd 等车道组件）的「…run 失败…claude CLI failed: Exit code: 1 | … 0 rounds（无 API 往返样本）…」ERROR，stderr_tail 含 provider/模型链标记（API Error 402 Insufficient Balance、429、unrecognized_model、model-chain-unavailable）。
- 判定：message_contains AND 锚定「0 rounds（无 API 往返样本）」+至少一个 provider 标记子串——rounds>0 的真实 run 失败（跑了几百轮后死于产品缺陷）不含 0-rounds 文案，不会被误豁免。
- consumer 语义：provider 冷却过期与候选环回退重派自愈（bigmodel 300s 冷却过期后重派命中 glm 成功的实测闭环），错误留痕属外部 provider 链状态而非 daemon 自身故障，不升级、不建议重启 daemon。
- 豁免命中审计计数对新条目同样生效；真实 daemon/CLI 故障形态（rounds>0 或无 provider 标记）不命中，仍正常升级。