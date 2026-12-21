# ADR-417：更新网络出口代理显式参数透传、opener 单源、禁改进程环境变量

date: 2026-12-21
status: accepted

## Context

自动更新引擎有四个网络出口（GitHub `releases/latest` 查询、镜像健康探测、制品下载、sha256 下载），分属检查侧 `core/self_update.py` 与应用侧 `core/self_update_apply.py` 两个进程。给更新面加 `update.proxy` 配置时存在三种接法：① 保存配置时改写进程环境变量 `os.environ["https_proxy"]`（默认 opener 自动消费）；② 各出口函数内各自拼装代理 opener；③ 显式参数透传 + 引擎单点构造 opener。备选①被否：进程环境是全局可变状态，会波及 harness 子进程与环境捕获面（同族纪律见 ADR-340），多线程 dashboard 下读写竞态。备选②被否：四个出口各自拼接必产生漂移口。另有一个隐藏陷阱——检查侧 `_probe_mirror_url` 以 `http_get or _probe_http_get` 选 getter（1 字节受限读取，防镜像丢弃 Range 头时整包读入 daemon 内存，abf65cf3d8d9），若在 `run_check` 顶部把代理绑成全量 getter 的 partial 塞进 `http_get` 注入缝，会顶掉 1 字节探测 getter，重引已修掉的整包读入缺陷。

## Decision

- **代理只走显式参数**：`fetch_latest_release` / `_probe_mirror_url` / `download_and_verify` / `_fetch_expected_sha256` 及下游 getter 各带 `proxy: str = ""` 关键字参数，只有真实 getter 消费它；既有 `http_get` 测试注入缝优先级不变——注入时 proxy 不参与（测试零触网）。禁止 partial/contextvars/模块级当前代理等隐式携带。
- **opener 构造单源**：引擎唯一经 `_build_opener(proxy)` 取 opener——proxy 为空返回默认 `build_opener()`（环境变量语义与现状逐字相同）；非空返回 `build_opener(ProxyHandler({"http": proxy, "https": proxy}))`。现有与后续新增的更新网络出口 MUST 经它取 opener，MUST NOT 各自拼装。
- **不写进程环境变量**：更新代理的实现空间内禁止改写 `os.environ` 的代理键。

## Consequences

- 后续给更新面新增任何网络出口时，必须走 `_build_opener` 并沿显式参数链透传 proxy，不得自建 opener 或读环境变量。
- proxy 参数沿调用链占形参位，调用点多一个参数——以换取消除全局可变状态与 getter 顶替两类缺陷。
- 代理不可达时的失败以既有 `QueryError` / `ApplyError("download")` 归因链落到 `status.last_error`，不新增状态键，代理挂掉不做自动回退（配置是显式意图）。
