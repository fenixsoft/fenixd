"""spec_naming.py — SPEC 名合法性契约单源（code-review item a26570d2bf14）。

kebab-case 权威正则的写入方 core/spec_gen.py（new_change._validate_name）与
消费方 core/signals.py（validate_scheduling_kick_spec / parse_verify_progress
的路径穿越防护）共享同一命名契约。历史上两侧各持同值副本，对齐纯靠注释里
的人工纪律维持：spec_gen 侧放宽/收紧命名规则后，new_change 能创建而
validate_scheduling_kick_spec 拒绝（write_scheduling_kick 功能性失效），或
parse_verify_progress 把合法 spec 判为不存在（路径穿越防护误伤）。收口到本
模块后命名规则演进改一处即全链生效。

两个消费方 MUST 直接从本模块导入使用，MUST NOT 另立同值副本。

两条同样产出落盘 SPEC 的邻域链路（core/evolution.py、core/code_review.py）
引用下方宽松中间态契约 KEBAB_LOOSE_RE，同样从本模块导入、MUST NOT 另立
同值副本（code-review item 646ae9d116e4）。knowledge 链路（core/knowledge.py）
的 capability/目录名/页名校验同值消费该契约（语义域为知识页命名而非 SPEC
名，当前与 KEBAB_LOOSE_RE 逐字同值），亦从本模块别名导入、MUST NOT 另立
同值副本（code-review item 52ea5b199066）。

本模块保持中立：不 import 仓库内任何其他模块（stdlib-only），
core.spec_gen 与 core.signals 均可无循环障碍地引用。
"""

import re

# SPEC 名 kebab-case 权威正则：^[a-z][a-z0-9]*(-[a-z0-9]+)*\Z（结尾锚纪律
# 与下方 KEBAB_LOOSE_RE 同口径，论证见其注释 43-45 行）
KEBAB_RE = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*\Z")

# 宽松中间态契约：^[a-z0-9][a-z0-9-]*\Z（code-review item 646ae9d116e4，
# 原 evolution.py / code_review.py 各持的同值副本收拢至此单源）。与上方
# 权威正则的差异：放行前导数字、连续连字符与尾随连字符。保留宽松形态是
# 显式取舍而非疏漏——
# - core/evolution.py：agent 产出裸名/capability 的入口契约与
#   agents/evolution.md 对 agent 明文承诺的形态一致（收紧会在材料化入口
#   拒掉按契约产出的合法草稿）；resolve_accepted_spec_dir 的存量名消解
#   防护同口径（spec/archive/ 下日期前缀归档名首字符为数字，仅宽松形态
#   放行，严格正则会拒掉存量合法名）。
# - core/code_review.py：_slugify 组件 slug 的入口防护（产物允许前导
#   数字，如标题「404 页面…」→ slug「404-…」，权威正则会拒掉既有
#   合法流）。
# 权威正则口径仍归 KEBAB_RE：宽松形态放行的 a--b / 尾随连字符经前缀
# 拼接（evo-<name>、fix-cr-<slug>）落盘后，signals 等消费侧按权威正则
# 判定。结尾锚用 \Z 而非 $：$ 亦匹配串尾换行符之前，会放行带尾部换行的
# name/slug（agent 产出 JSON 携带 \n），进而以带换行的目录名落盘、注册
# 进 STATE（code-review item bd2227732d7e）。
KEBAB_LOOSE_RE = re.compile(r"^[a-z0-9][a-z0-9-]*\Z")

# SPEC 名 UTF-8 字节长度上限：文件系统文件名 255 字节上限的入口预检，200
# 预留 .json / 日期等后缀拼接余量。写入侧（core/spec_gen._validate_name）
# 与消费侧同引此常量，MUST NOT 另立同值字面量，否则单源调整上限时写入侧
# 与消费侧再次漂移出「能创建但消费侧拒绝」（code-review item dd667bf16e41）。
MAX_SPEC_NAME_BYTES = 200


def validate_spec_name(spec: str) -> str | None:
    r"""校验 SPEC 名是否为合法 kebab-case（命名契约单源的唯一校验入口）。

    判据即上方 KEBAB_RE 权威正则（^[a-z][a-z0-9]*(-[a-z0-9]+)*\Z），外加
    UTF-8 字节长度上限 200：SPEC 名用作目录名（spec/changes/<name>/）与
    信号文件名（scheduling_kick/<spec>.json 等），超长输入在校验入口即拒绝，
    不留到下游 mkdir/open 才暴露 ENAMETOOLONG。黑名单式拒绝
    （仅查空串 / `/` / `\` / `..`）会放过 `.`、前导点、含 `:` 或非 ASCII 等
    「能当文件名但不合规」的输入——正则白名单与之等价且无遗漏。

    本函数语义中性、不绑定单一车道：write_scheduling_kick 信号文件名、
    parse_verify_progress 路径穿越防护、adjudication_narrative 产物路径拼接
    防护等场景同源引用。core.signals.validate_scheduling_kick_spec 为本函数
    的兼容别名薄委托（既有调用方沿用，新代码请直接用本名）。

    Returns:
        合法返回 None；不合法返回非空错误描述。
    """
    if not isinstance(spec, str):
        return f"spec 名必须为字符串（当前类型 {type(spec).__name__}）"
    if not spec:
        return "spec 名为空"
    # 长度上限按 UTF-8 字节计（文件系统文件名 255 字节上限的入口预检），
    # 200 预留 .json / 日期等后缀拼接余量；置于形态校验之前，避免超长串
    # 整体回显进下方错误文案。
    try:
        name_bytes = len(spec.encode("utf-8"))
    except UnicodeEncodeError:
        # 含未配对代理字符（lone surrogate，如 surrogateescape 解码出的畸形
        # 文件名）无法按 UTF-8 计长，按返回值契约归入「不合法」描述而非外抛
        # （item f21056e28beb）；截断回显口径与下方超长分支一致。
        return f"spec 名含非法字符（无法按 UTF-8 编码）：{spec[:32]!r}…"
    if name_bytes > MAX_SPEC_NAME_BYTES:
        return (
            f"spec 名过长（{name_bytes} 字节，上限 {MAX_SPEC_NAME_BYTES}）："
            f"{spec[:32]!r}…"
        )
    if not KEBAB_RE.fullmatch(spec):
        return (
            f"spec 名不合法（须为 kebab-case，如 'fix-foo-bar'）：{spec!r}"
        )
    return None
