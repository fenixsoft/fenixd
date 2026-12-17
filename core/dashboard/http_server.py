"""http_server.py — DashboardHTTPServer（refactor-giant-classes D1/D3/D6）。

原为 `core/dashboard/server.py` 的伴生类 `DashboardHTTPServer`
（design D1 表 C「伴生类」），原样搬移。

D6 无环约束：本模块 MUST NOT 顶部 import `core.dashboard.server`
（server.py 引用本模块的 DashboardHTTPServer）——
`DashboardHandler`（handler_class）经 `__init__` 参数注入 + 延迟解析。

D3 patch 缝隙：`MAX_SERVER_THREADS` 常量仍定义在 `core.dashboard.server`
命名空间（测试 `monkeypatch.setattr(server_mod, "MAX_SERVER_THREADS", 2)`
patch 该命名空间属性）——本模块调用点 MUST 经 `core.dashboard.server`
命名空间**延迟解析**（不得顶部 import 绑定常量），否则重绑不生效。
"""

from __future__ import annotations

import socket
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

from core.platform import api as pal

from . import data as dashboard_data
from .registry import Registry
from .sse import SSEHub


class DashboardHTTPServer(ThreadingHTTPServer):
    """携带 registry / static_dir / 项目缓存的自定义 HTTP 服务器。

    W13 端口语义平台化（address-family 缝在 server_bind 覆写，allow_reuse_address
    仅 Linux 形态开关）：

    - Linux：``allow_reuse_address = True``（SO_REUSEADDR，既有 TIME_WAIT
      快速重绑语义，行为逐位不变）；
    - Windows：SO_REUSEADDR 语义反转——它允许第二个 socket **完全劫持**
      同端口（两个进程同时 bind 成功、连接随机分派），独占必须改用
      SO_EXCLUSIVEADDRUSE。故 Windows 关闭 REUSEADDR（False 是 Windows
      上唯一安全缺省）并由 server_bind 显式设 EXCLUSIVEADDRUSE，端口
      独占/接管判据由 server.py 的 errno 扩展闭集（10048/10013）承接。
    """

    daemon_threads = True
    allow_reuse_address = not pal.IS_WINDOWS

    def server_bind(self):
        if pal.IS_WINDOWS:
            # Windows 端口独占纪律：防 REUSEADDR 式完全劫持（上方 docstring）。
            # SO_EXCLUSIVEADDRUSE 必须在 bind **之前**设于 listening socket——
            # 故先设选项再委托父类 bind（self.socket 已在 TCPServer.__init__
            # 创建）；setsockopt 失败不阻断（与独占判据 errno 闭集同向兜底）。
            try:
                self.socket.setsockopt(
                    socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1
                )
            except OSError:
                pass
        super().server_bind()

    def __init__(self, addr, registry: Registry, static_dir: Path, handler_class=None):
        # D6 无环：handler_class（DashboardHandler）由 server.py 注入；
        # 缺省经延迟解析兜底（http_server 自身不得顶部 import server）。
        if handler_class is None:
            from core.dashboard import server as _server_mod

            handler_class = _server_mod.DashboardHandler
        super().__init__(addr, handler_class)
        self.registry = registry
        self.static_dir = Path(static_dir)
        self.sse_hub = SSEHub()
        self.summary_index = dashboard_data.SummaryIndex()  # 摘要索引（thread-safe）
        self.watcher = None  # serve() 中创建并启动
        self._projects_cache = []
        self._cache_ts = 0.0
        self._cache_ttl = 10.0
        # 并发请求槽位计数（dashboard-connection-limit D6）：entry 获取、finally 释放
        self._request_slots = 0
        self._slots_lock = threading.Lock()
        # projects() TTL 缓存锁：TTL 判断→discover→写回序列互斥，防止 TTL 到期
        # 瞬间的并发请求各自触发一次 discover 重复扫盘
        self._projects_lock = threading.Lock()

    def _try_acquire_request_slot(self) -> bool:
        """尝试获取一个处理槽位；并发数 ≥ MAX_SERVER_THREADS 时拒绝。

        D3 缝隙：上限常量经 `core.dashboard.server` 命名空间延迟解析。
        """
        from core.dashboard import server as _server_mod

        max_threads = getattr(_server_mod, "MAX_SERVER_THREADS", 64)
        with self._slots_lock:
            if self._request_slots >= max_threads:
                return False
            self._request_slots += 1
            return True

    def _release_request_slot(self):
        with self._slots_lock:
            if self._request_slots <= 0:
                # 记账异常可观测（code-review item e5b3900dbc71）：release 必须
                # 与成功 acquire 配对，此处计数本应 ≥ 1；出现 ≤ 0 说明存在
                # 重复释放或未 acquire 先释放的路径，无声钳回 0 会掩盖错误并
                # 滑向并发上限旁路（_try_acquire 的 ≥ 上限判定永不触发），
                # 故钳制同时打 warning 暴露记账错误。
                from core.dashboard import server as _server_mod

                _server_mod.logger.warning(
                    "请求槽位记账异常：release 未与 acquire 配对（当前计数=%d），已钳回 0",
                    self._request_slots,
                )
            self._request_slots = max(0, self._request_slots - 1)

    def projects(self) -> list:
        """带 TTL 的发现结果缓存（扫描开销低但避免每次请求都扫盘）。

        发现异常兜底（fix-dashboard-fault-isolation D5）：`discover()` 抛异常时
        保留上次成功结果（从未成功过则为空列表）并记录错误，异常 MUST NOT
        冒泡；`_cache_ts` 无条件推进，使 TTL 内后续请求复用上次结果而非每个
        请求都重试一次注定失败的发现。

        「TTL 判断→discover→写回」序列由 `_projects_lock` 互斥（双重检查：
        未过期走无锁快路径；同一 TTL 窗口只有一个线程真正执行 discover，
        其余并发请求等锁后直接复用刚写回的缓存，不重复扫盘）。
        """
        from core.dashboard import server as _server_mod

        logger = _server_mod.logger
        # 快路径无锁读取舍（对齐 data/summary.py 免锁注释风格）：锁外读
        # _cache_ts/_projects_cache 依赖 GIL 原子性与写侧列表整体替换（discover
        # 结果只换引用、不原地改内容），最坏 TTL 内多一次 discover，无半构造
        # 列表或数据损坏面，故不加锁。
        # 两条路径统一返回浅拷贝（code-review item 2b49369bf438）：项目数极小
        # （拷贝开销远低于一次 discover），换调用方误 append/sort(inplace) 不
        # 污染 TTL 窗口内其他请求共享的缓存列表；元素 dict 仍共享，调用方本就
        # 只读（project_by_name/routes/watcher 均仅遍历）。
        if time.time() - self._cache_ts <= self._cache_ttl:
            return list(self._projects_cache)
        with self._projects_lock:
            if time.time() - self._cache_ts > self._cache_ttl:
                try:
                    self._projects_cache = self.registry.discover()
                except Exception as exc:  # noqa: BLE001 —— 发现层兜底，不得使请求失败
                    # 保留 _projects_cache 原值；记录错误；不抛出
                    logger.error("项目发现失败，复用上次成功结果: %s", exc)
                finally:
                    # 以扫描完成时刻起算 TTL：慢扫描（含注定失败的发现）不压缩缓存有效期
                    self._cache_ts = time.time()
            return list(self._projects_cache)

    def invalidate_projects_cache(self):
        """使 projects() 的 TTL 缓存立即失效（下一次调用强制重新 discover）。

        改变发现结果的写操作（删除项目等）完成后必须调用：缓存 TTL 内的
        后续读请求否则会拿到变更前的旧项目集——已删项目在概览页
        「消失→马上重现→约 10s（=TTL）后才再消失」。

        失效标记写入必须持 `_projects_lock`（code-review fa3db1c77606）：
        否则与在飞 discover 竞态——扫描（扫出变更前旧项目集）的 finally
        以 time.time() 重写 `_cache_ts` 会覆盖失效标记，旧集在 TTL 内复活。
        持锁后失效与「discover→写回→推进时间戳」序列互斥：失效要么排在
        写回之后重新打标记（后续请求经锁内双重检查立即重新 discover），
        要么先于扫描发生（新扫描直接扫出变更后的项目集），不会被覆盖。
        """
        with self._projects_lock:
            self._cache_ts = 0.0

    def project_by_name(self, name: str):
        for p in self.projects():
            # [fenix-ignore:d957702d341c] discover() 契约保证 name 恒存在（docstring 声明返回 [{name, path, ...}]；显式分支对非字符串/空白 name 回退 rp.name or key、扫描分支 child.name or key，两路均产非空 str），p["name"] 无 KeyError 面，保持现状
            if p["name"] == name:
                return p
        return None