"""route_probes.py — dashboard routes 共用的文件系统探测 OSError 容错助手。

code-review item 137f7de019ac：``_probe_is_file`` 在 regression_routes 与
knowledge_routes 各持一份逐字重复（仅日志前缀一词之差），容错口径调整
（异常类型扩充等）须双点同修；knowledge_routes 另有同口径的
``_probe_is_dir`` 一并收口。裸 ``is_file()``/``is_dir()`` 只吞
ENOENT/ENOTDIR/EBADF/ELOOP，遇 EACCES/EIO（挂载点抖动、权限异常）会上抛
穿透端点被 base 层兜成 500，违背 server.py 模块头「所有 API 容错：数据源
损坏以字段标记返回，不 500」契约；探测失败按「不存在」降级，维持调用方
的字段级 / 兜底分支语义（item a14761651d30）。收口到本共享模块供各 routes
模块共用，原持有点 re-import 保持既有属性路径可解析（对齐 route_i18n 先例
item d821487578b5 与 hosting_guard 先例 item fcadb893a1c8）。日志统一经本
模块 logger 记录（原 regression/knowledge 前缀收拢为探测对象种类标签，
完整路径自可定位来源项目）。本模块仅依赖 stdlib，MUST NOT 反向依赖任何
routes 模块或 base.py，避免导入环。
"""

from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger("fenixd.dashboard.routes.route_probes")


def _probe_is_file(path: Path) -> bool:
    """``is_file()`` 的 OSError 容错包装：探测失败按 False + WARNING。

    同 registry._state_md_is_file 容错口径：裸 ``is_file()`` 只吞
    ENOENT/ENOTDIR/EBADF/ELOOP，遇 EACCES/EIO（挂载点抖动、网络 home
    目录、权限异常）会上抛——GET 端点内穿出会被 base 层兜成 500，违背
    server.py 模块头「所有 API 容错：数据源损坏以字段标记返回，不 500」
    契约；同步生成端点内穿出则破坏其「执行失败走 HTTP 200 + {error}」
    错误契约。探测失败按「文件不存在」降级，维持调用方的字段级 / 兜底
    分支语义（code-review item a14761651d30）。
    """
    try:
        return path.is_file()
    except OSError as exc:
        logger.warning("文件探测失败 %s: %s", path, exc)
        return False


def _probe_is_dir(path: Path) -> bool:
    """``is_dir()`` 的 OSError 容错包装，口径同 :func:`_probe_is_file`。"""
    try:
        return path.is_dir()
    except OSError as exc:
        logger.warning("目录探测失败 %s: %s", path, exc)
        return False
