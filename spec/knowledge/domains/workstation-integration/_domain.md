# 工位集成
> 最后更新：2026-12-18 13:27 UTC+8

Fenix Harness 侧对 fenixd-playgroup（独立仓）Windows 测试工位的消费集成域：集成验证车道（真实工位轮次执行、每轮独占容器 CLI 编排）、dashboard 观察面（时间轴节点与轮次弹窗）、playgroup 数据面/接口契约、agent 可消费的 fenix-playgroup 探测式技能面四个能力，外加贯穿的解耦边界——核心车道对其余 playgroup 集成模块零感知、对方仓单向只读不改其文件（ADR-390）。

## 能力页

| 能力页 | 简介 | 更新时间 |
| --- | --- | --- |
| [integration-verify](integration-verify.md) | 集成验证车道核心（立项声明与提升预检校验、机械验证后自动追加、done SPEC 手动一次性轮、gate 随态判定、轮次台账与单槽信号受理、每轮独占容器 CLI 编排与孤儿收敛、agent 场景执行留痕、轮次提示词契约与 VNC 可见性口径、判词接收时刻台账、轮次销毁语义、并发上限、缺席 infra 降级） | 2026-12-18 13:27 |
| [integration-verify-timeline](integration-verify-timeline.md) | 集成验证观察面（时间轴节点与当前执行事项、进行中轮内嵌实况面板、VNC 帧按桌面分辨率定尺寸左对齐、轮次弹窗实况页签/场景清单/日志尾读/页脚操作、done 发起按钮与立项声明徽标、integration-verify 三端点、/api/playgroup/* 兼容承接、overview 面板移除零残留） | 2026-12-16 12:47 |
| [playgroup-panel](playgroup-panel.md) | playgroup 数据面与接口契约（探测双面+TTL 缓存、未安装统一语义、viewer 同源反代 SSRF 白名单、JSONL 尾读与载荷卫生、API 三端点、解耦守卫白名单四件）；overview 常驻面板 UI 已移除 | 2026-12-04 15:47 |
| [playgroup-skill](playgroup-skill.md) | fenix-playgroup 探测式可选技能面（探测首步双面口径、命中走统一 CLI 接口、未命中静默回退 win-vm 基线车道、零硬依赖、凭据与留痕纪律、工位会话语义与派生等待纪律、已知坑单点承载、run-visible 脚本 stderr 纪律、软链分发） | 2026-12-18 13:27 |
