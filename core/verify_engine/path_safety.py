"""path_safety.py — verify-progress 写盘路径成分净化（跨模块共用口径）。

engine / judge_files / scenario_static_check 拼接 ``.fenix/verify-progress``
下的写盘路径前统一套用本净化：spec_name 含 ``/``、``\\``、NUL 或为
``.`` / ``..`` 等纯点成分时经 f-string 拼接会写到预期目录之外
（正常 kebab-case spec 目录名不受影响）。
实现唯一（原 engine._safe_component 下沉，code-review items baf2a275da81 /
7e764b3f6b50），保证各处口径一致；本模块只依赖标准库，不引入反向依赖。
"""

from __future__ import annotations

import hashlib
import re


# 单成分字节上限（文件系统每成分 255 字节，预留 ``.json`` / ``_<seq>.png`` /
# ``report-<run_id>.json`` 等后缀空间）；超长按 UTF-8 字符边界安全截断，
# 防异常超长 spec 名拼出超限成分令 mkdir/open 抛 OSError（进度与报告静默缺失）。
_MAX_COMPONENT_BYTES = 200

# 超长截断时附加的唯一定长后缀（``-`` + sha1 原名前 8 位 hex = 9 字节）：
# 纯字节截断会让仅在 200 字节之后才不同的两个原名折叠为同一成分，共用
# verify-progress 目录 / 同名文件而互相覆盖；截断预算相应让位给后缀，
# 总长仍不超 ``_MAX_COMPONENT_BYTES``。
_TRUNCATION_SUFFIX_BYTES = 9

# Windows 保留设备名（不区分大小写；含带扩展名变体，如 con.json 的基底名
# 仍是 con）：spec 命名契约 ^[a-z][a-z0-9]*(-[a-z0-9]+)*$ 放行 'con' /
# 'nul' 这类全小写词，而 win32 后端对设备名的匹配不区分大小写，此类成分
# 拼进 .fenix/verify-progress/<name>/ 后 mkdir/open 可能失败或把文件写进
# 设备句柄。命中时对词干段追加 '_' 转义（裸名 con → con_，带点成分
# con.json → con_.json）；读写两侧路径同走本函数，口径仍一致
# （code-review item a9ee1968e4cd）。
_WINDOWS_RESERVED_DEVICE_NAMES = frozenset(
    ["CON", "PRN", "AUX", "NUL"]
    + [f"COM{i}" for i in range(1, 10)]
    + [f"LPT{i}" for i in range(1, 10)]
)


def _escape_windows_reserved(component: str) -> str:
    """基底名（首个 ``.`` 之前、大小写不敏感）命中保留设备名时对词干段追加 ``_``。

    裸名 con → con_；带点成分 con.json → con_.json。须改词干而非在整个成分
    尾部追加：尾部追加产出 con.json_ 的词干仍是 con，而 Windows 对保留设备名
    的匹配覆盖「名称+扩展名」形态（NUL.txt 同为保留名），转义不彻底
    （code-review item 9492e71ed234）。
    """
    stem = component.split(".", 1)[0]
    if stem.upper() in _WINDOWS_RESERVED_DEVICE_NAMES:
        return stem + "_" + component[len(stem):]
    return component


def safe_component(name: str) -> str:
    """净化单个路径成分：分隔符（``/`` 与 ``\\``）与控制字符（含 NUL，
    ``\\x00-\\x1f`` 与 DEL）替换为下划线；剥除空白后为空或全由 ``.`` 组成
    的成分（含 ``.`` / ``..``）归一为下划线，避免拼接后逃出预期目录
    （code-review item b2c8a1c36121）。产出再截断到 ``_MAX_COMPONENT_BYTES``
    字节——只在多字节字符中间截断时回退到字符边界，超长时另附加原名
    sha1 前 8 位 hex 后缀保持唯一（code-review item 3375e13dae62），正常
    kebab-case 名不受影响。产出基底名命中 Windows 保留设备名时对词干段追加
    ``_`` 转义（a9ee1968e4cd）。读写两侧路径同走本函数，截断与后缀口径
    天然一致（sha1 对同一原名恒定，确定性映射）。
    """
    stripped = str(name).strip()
    if not stripped or not stripped.strip("."):
        return "_"
    # Win32 路径解析会丢弃成分尾部的点与空格（如 "foo.b.." 实际解析为
    # "foo.b"），先剥除尾部点/空格，避免读写两侧定位到不一致的目录名
    # （code-review item 34a189b9175e）。
    cleaned = re.sub(r"[\\/\x00-\x1f\x7f]", "_", stripped).rstrip(". ")
    if not cleaned:
        return "_"
    encoded = cleaned.encode("utf-8", errors="ignore")
    suffix = ""
    if len(encoded) > _MAX_COMPONENT_BYTES:
        suffix = "-" + hashlib.sha1(encoded).hexdigest()[:8]
        encoded = encoded[:_MAX_COMPONENT_BYTES - _TRUNCATION_SUFFIX_BYTES]
    while encoded:
        try:
            return _escape_windows_reserved((encoded.decode("utf-8") or "_") + suffix)
        except UnicodeDecodeError:
            encoded = encoded[:-1]
    return "_" + suffix
