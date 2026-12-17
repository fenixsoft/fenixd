"""spec_mode.py — SPEC 执行模式与产物语言读取器（add-fast-track-mode / D2）。

读取 ``spec/changes/<spec>/.spec.yaml`` 的 ``mode`` 字段：

  - ``fast-track``：快速路径——单个 agent run 全包（实现 → 场景设计 → 验证 → 判定）
  - ``full``（缺省）：完整模式——现有多 Agent 分段流水线

读取侧容错（design D2）：字段缺失 / 值非法 / 文件不存在 / 解析失败，
一律返回 ``"full"``——存量 spec 零迁移，行为与引入本能力之前完全一致。

add-spec-level-locale-override 1.1：同文件新增 ``read_spec_locale``，读可选
``locale`` 字段（SPEC 级产物语言覆盖，值域 ``zh``/``en``）；缺失 / 非法 /
文件不存在 / 解析失败一律返回 ``None``（可选字段＝不覆盖，回退链由
core.i18n.spec_locale 收口），解析口径与缓存模式与 ``read_spec_mode`` 一致。

纯函数模块（仅依赖 yaml 与命名契约单源 core.spec_naming，后者 stdlib-only
不回指本模块、无循环障碍），daemon 派发路径与 Dashboard data 层共用。
"""

import yaml
from pathlib import Path

from core.spec_naming import validate_spec_name

# 合法模式取值
VALID_SPEC_MODES = ("fast-track", "full")

# 缺省模式
DEFAULT_SPEC_MODE = "full"

# SPEC 级产物语言取值白名单（add-spec-level-locale-override 1.1 / D4）：locale
# 字段出现时取值仅接受 zh/en，白名单外读侧按非法处理返回 None（lint 是写侧
# 硬门，见 promotion._lint_locale_dir）。与 core.i18n.VALID_LOCALES /
# ConfigLoader.VALID_LOCALES 同值域——语言档位 zh/en 两值域冻结，本模块保持
# 「仅依赖 yaml 与 spec_naming」的纯函数依赖面（见模块 docstring），不在
# 依赖图上引入 i18n/ConfigLoader；扩档时三处词表同改即生效。
VALID_SPEC_LOCALES = ("zh", "en")

# 签名缓存（dashboard-spec-summary-index D4）：按 (真实路径, mtime_ns, size) 缓存，
# 命中不重读文件与 YAML 解析；写路径不维护显式失效（写后 mtime 已变，自然失效，
# 与 data._RUN_TASK_CACHE 同模式）。有界：超出上限整体清空（防写频繁时旧键残留无界增长）。
# 已知窗口（接受现状）：键取自 stat、内容取自其后的 read_text，两步之间若文件被改写
# 且改写后 (mtime_ns, size) 恰好与旧值一致（如 cp -p 回灌同尺寸内容），新内容会记在
# 旧键下、同键命中返回过期模式——概率极低，且下一次真实 mtime 变化即自愈；读后复核
# 只能把窗口缩小到 read→复核 stat 之间而无法消除，故不做复核，仅在此标注该窗口。
_SPEC_MODE_CACHE: dict = {}
_SPEC_MODE_CACHE_MAX = 2048

# locale 签名缓存（add-spec-level-locale-override 1.1）：与 _SPEC_MODE_CACHE
# 同模式（键取 stat、有界整体清空、写后 mtime 变化自然失效）；独立字典不与
# mode 缓存混用——两字段缓存值语义不同。None（未覆盖）同样入缓存，读取侧以
# `in` 判存区分「缓存了 None」与「未缓存」，无哨兵歧义。
_SPEC_LOCALE_CACHE: dict = {}
_SPEC_LOCALE_CACHE_MAX = 2048


def read_spec_mode(project_root, spec_name: str) -> str:
    """读取 spec 的执行模式，缺省/非法一律返回 ``"full"``。

    Args:
        project_root: 项目根路径（str 或 Path）。
        spec_name: SPEC 名称（kebab-case，spec/changes/<spec>/ 目录名）。

    Returns:
        ``"fast-track"`` 或 ``"full"``。文件缺失 / 无 mode 字段 / 值非法 /
        解析失败均返回 ``"full"``（读侧容错，不抛异常）。``spec_name`` 未通过
        spec_naming.validate_spec_name 命名契约（含空值、路径成分、NUL 字节、
        非 str 类型、非 kebab-case 形态、超 200 字节）时同样返回 ``"full"``。
    """
    if validate_spec_name(spec_name) is not None:
        # 命名守卫复用 spec_naming 单源（item d71d640e2ef1，勿另立同值副本）：
        # kebab-case 白名单天然覆盖旧黑名单的全部拒绝面——空值、``.``、``..``、
        # 路径分隔符均不匹配 ^[a-z][a-z0-9]*(-[a-z0-9]+)*$，NUL 字节亦然（不
        # 在 [a-z0-9-] 内，无须额外保留黑名单分支），由此守住「防止拼接过
        # spec/changes 越界读其他目录」与「NUL 会让 stat()/resolve() 抛
        # ValueError（embedded null byte，except OSError 兜不住）」两条既有
        # 防线；单源还额外拦下 'Fix_Foo'、'.foo'、超 200 字节等旧黑名单放过、
        # 能走到 stat/read 的输入。非 str 入参（int/list 等）会让成员测试抛
        # TypeError、lone surrogate 会让文件名编码抛 UnicodeEncodeError，均在
        # 单源入口先拒绝（类型防御口径对齐 item aa0fdc867986）。不合法一律
        # 按读侧容错返回缺省模式，行为契约不变。
        return DEFAULT_SPEC_MODE
    yaml_path = Path(project_root) / "spec" / "changes" / spec_name / ".spec.yaml"
    try:
        st = yaml_path.stat()
        key = (str(yaml_path.resolve()), st.st_mtime_ns, st.st_size)
    except OSError:
        # resolve() 在祖先目录符号链接成环（ELOOP）等罕见 FS 异常下自身也会抛
        # OSError，兜底退回原始路径作缓存键，保证读侧容错「不抛异常」契约。
        # 该哨兵键与文件真实状态无关联，一旦落缓存便同键永久命中、无法自愈
        # （如 EACCES 事后修复仍会返回过期模式），故 key=None 表示本次只计算
        # 不读写缓存——下次调用重新 stat，与键取自真实 stat 的路径同享自愈性。
        key = None
    if key is not None:
        cached = _SPEC_MODE_CACHE.get(key)
        if cached is not None:
            return cached
    mode = DEFAULT_SPEC_MODE
    if yaml_path.is_file():
        try:
            data = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError, RecursionError):
            # RecursionError 并入容错口径（item 061e7c5a8e6c）：深嵌套/损坏的
            # .spec.yaml 触发 yaml.safe_load RecursionError 时与其他解析失败
            # 同口径落缺省模式，不击穿读侧「解析失败不抛异常」契约（对齐
            # signals.py 对 _existing_created 与 parse_verify_progress 的既有口径）。
            data = None
        if isinstance(data, dict) and data.get("mode") in VALID_SPEC_MODES:
            mode = data["mode"]
    if key is not None:
        if len(_SPEC_MODE_CACHE) > _SPEC_MODE_CACHE_MAX:
            _SPEC_MODE_CACHE.clear()
        _SPEC_MODE_CACHE[key] = mode
    return mode


def read_spec_locale(project_root, spec_name: str) -> "str | None":
    """读取 spec 的产物语言覆盖（add-spec-level-locale-override 1.1）。

    与 :func:`read_spec_mode` 同居同模式：同一 ``yaml.safe_load`` 解析口径
    （含 RecursionError 并入容错）、同一签名缓存模式（按真实路径 + mtime_ns +
    size 缓存，有界整体清空）、同一命名契约守卫。读 ``.spec.yaml`` 的可选
    ``locale`` 字段（值域 ``zh`` / ``en``）。

    与 read_spec_mode 的差异只在缺省值：``locale`` 是**可选覆盖字段**——
    「缺失＝不覆盖」，回退到项目 locale 的决策属 core.i18n.spec_locale 的
    回退链职责（design D1 解析单源分工：本函数只回答「SPEC 写没写、写得
    合不合法」），故文件缺失 / 无 locale 字段 / 值非法（白名单外）/ 解析
    失败一律返回 ``None``，不落缺省语言、不抛异常。

    归档语义与 read_spec_mode 一致：只读活跃路径
    ``spec/changes/<spec>/.spec.yaml``，已归档 SPEC 的 locale 解析为 ``None``
    （与归档条目 mode 落缺省同款行为；locale 无展示 UI，透传面 null 即可）。

    Args:
        project_root: 项目根路径（str 或 Path）。
        spec_name: SPEC 名称（kebab-case，spec/changes/<spec>/ 目录名）。

    Returns:
        ``"zh"`` / ``"en"`` 或 ``None``。``spec_name`` 未通过
        spec_naming.validate_spec_name 命名契约（含空值、路径成分、NUL 字节、
        非 str 类型等，守卫理由见 read_spec_mode 内注释，同款复用）时同样
        返回 ``None``。
    """
    if validate_spec_name(spec_name) is not None:
        # 命名守卫单源复用（item d71d640e2ef1，勿另立同值副本）——守卫理由与
        # 拒绝面见 read_spec_mode 同款注释；非法名按读侧容错返回 None。
        return None
    yaml_path = Path(project_root) / "spec" / "changes" / spec_name / ".spec.yaml"
    try:
        st = yaml_path.stat()
        key = (str(yaml_path.resolve()), st.st_mtime_ns, st.st_size)
    except OSError:
        # resolve() 罕见 FS 异常（ELOOP 等）兜底回原始路径作缓存键——哨兵键
        # 无自愈性的窗口与处置（key=None 只计算不读写缓存）见 read_spec_mode
        # 同款注释，两函数同口径。
        key = None
    if key is not None and key in _SPEC_LOCALE_CACHE:
        # `in` 判存而非 .get() 判 None：None（未覆盖）同样入缓存，与命中值
        # 共享同一签名键——无覆盖 SPEC 不必每次重解析（SummaryIndex 每轮重建
        # 逐 spec 调用的性能纪律与 read_spec_mode 对齐）。
        return _SPEC_LOCALE_CACHE[key]
    locale = None
    if yaml_path.is_file():
        try:
            data = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError, RecursionError):
            # RecursionError 并入容错口径（item 061e7c5a8e6c 同款），与
            # read_spec_mode 对齐：深嵌套/损坏文件不击穿「不抛异常」契约。
            data = None
        if isinstance(data, dict) and data.get("locale") in VALID_SPEC_LOCALES:
            locale = data["locale"]
    if key is not None:
        if len(_SPEC_LOCALE_CACHE) > _SPEC_LOCALE_CACHE_MAX:
            _SPEC_LOCALE_CACHE.clear()
        _SPEC_LOCALE_CACHE[key] = locale
    return locale


def is_fast_track(project_root, spec_name: str) -> bool:
    """便捷判定：spec 是否走快速路径。"""
    return read_spec_mode(project_root, spec_name) == "fast-track"
