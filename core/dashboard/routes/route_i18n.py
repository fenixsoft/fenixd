"""route_i18n.py — dashboard routes 共用的请求 locale 解析与回链文案键前缀。

code-review item d821487578b5：``_i18n_locale`` 与 ``_CODE_FIX_RESULT_KEY_PREFIX``
原在 code_review_routes 与 regression_routes 各持一份逐字重复（docstring 仅措辞
之差），单边演进（新增 locale 来源、前缀键调整）会静默漂移。收口到本共享模块
供两族 routes 共用，两 routes 模块 re-import 保持既有属性路径可解析（对齐
_guard_hosting_state 提升先例 item fcadb893a1c8）。本模块仅依赖 stdlib
（core.i18n 在函数内延迟导入），MUST NOT 反向依赖任何 routes 模块或 base.py，
避免导入环。
"""

from __future__ import annotations

# 手动触发回链结果的路由层翻译键前缀（后端组装展示文案收口，同 label.zone.*
# 先例）：daemon 写结果文件时无请求上下文，zh 文案落盘；GET result 路由按
# Accept-Language 以 reason 查 label.* 键改写 message。目录缺键时原样透传，
# 宁 zh 不假翻。
_CODE_FIX_RESULT_KEY_PREFIX = "label.codeFixResult."


def _i18n_locale(handler) -> str:
    """add-framework-i18n-zh-en 4.4：请求 → 展示 locale（Accept-Language）。

    ``_coded_error`` 无 key 通道（base.py 主线已定形），其调用点的展示文本
    在调用前经本 helper 解析 locale 后用 ``t()`` 展开。
    """
    from core.i18n import resolve_locale

    return resolve_locale(handler.headers.get("Accept-Language"))
