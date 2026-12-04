# 工位集成
> 最后更新：2026-12-04 10:02 UTC+8

fenixd 侧对 fenixd-playgroup（独立仓）Windows 测试工位的消费集成域：dashboard 可观察（playgroup 条件面板）与 agent 可消费（fenix-playgroup 探测式技能面）两个边缘面，外加贯穿两者的解耦边界——fenix 核心车道对 playgroup 零感知、对方仓单向只读消费（ADR-390）。

## 能力页

| 能力页 | 简介 | 更新时间 |
| --- | --- | --- |
| [playgroup-panel](playgroup-panel.md) | dashboard playgroup 条件面板（探测双面+TTL 缓存、未安装统一语义整块隐藏、工位状态卡、viewer 同源反代 SSRF 白名单、JSONL 操作时间线尾读与载荷卫生、解耦守卫与真工位只读验证场景） | 2026-12-04 10:02 |
| [playgroup-skill](playgroup-skill.md) | fenix-playgroup 探测式可选技能面（探测首步双面口径、命中走统一 CLI 接口、未命中静默回退 win-vm 基线车道、零硬依赖、凭据与留痕纪律、软链分发） | 2026-12-04 10:02 |
