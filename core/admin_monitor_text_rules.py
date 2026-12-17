"""
admin_monitor_text_rules.py — AdminMonitor 处置文本豁免/回拨的纯文本判定规则。

从 core/admin_monitor.py 抽出的纯函数模块（code-review a132ca295b06）：
family_explosion「放行一次」豁免位（_family_waiver）与 infra 回拨
（reclassify N rounds）的处置文本识别常量与判定逻辑。只做文本 → 布尔/轮次
的纯判定，不落任何状态、不打日志、不依赖 AdminMonitor 实例——副作用
（写豁免位、调 pm_engine 回拨、审计留痕）仍由 AdminMonitor 的
_apply_family_waiver / _apply_infra_reclassification 承载。
"""

import re


def assemble_disposition_text(disp) -> str:
    """AdminDisposition 处置文本四字段换行拼装（豁免/回拨判定共用的输入装配）。

    actions_taken / summary / recommended_action / problem 四字段按 ``\\n``
    串联——family_waiver_granted 与 infra_reclassify_rounds 的纯判定均以
    本装配结果为输入（code-review item e80fc2da9292：原 _apply_family_waiver
    与 _apply_infra_reclassification 各自内联逐字同构的拼装体，抽此单源防
    复制粘贴漂移）。summary/problem 为可选属性（getattr 防御），缺失按空串；
    actions_taken / recommended_action 为必有字段直接属性访问，与既有两处
    内联形态逐字一致，行为不变。
    """
    return (
        f"{(disp.actions_taken or '')}\n{(getattr(disp, 'summary', '') or '')}\n"
        f"{(disp.recommended_action or '')}\n{(getattr(disp, 'problem', '') or '')}"
    )


# family_explosion 放行文本兜底：仅当处置文本表达「显式放行」语义时才写豁免位。
# 2026-08-28 实证（fix-fix-fix-add-spec-context-menu）：旧的「包含 _family_waiver/
# 放行/waive 令牌即放行」宽松匹配，把处置叙述中否定句里的字面令牌（如
# 「明确不发放 _family_waiver」）误判为放行动作，给未放行的父 SPEC 错误写入
# _family_waiver=true。改为：命中否定短语即不放行；否则须命中赋值型/明确动词型
# 放行模式才写位。
# 2026-08-28 二次实证（fix-fix-fix-improve-failover-model-mapping-ui，admin run
# 1787945929）：否定清单缺「未发放/未放行」等完成时否定，且赋值型模式命中了处置
# 叙述里对【另一族谱】豁免位的提及（「全库唯一的 _family_waiver=true 在另一族谱」
# ——与本困境无关），双重误判给已终态父 SPEC 错误写入 _family_waiver=true。
# 修正：a) 否定清单补完成时/委婉否定；b) 赋值型/动词型模式须与「放行」动词在同句
# 才算放行（单纯提及字段名/他族谱状态不构成放行）。
# code-review 4dd652206902 补修：b) 的分句判定当时只落到赋值型兜底 _WAIVER_ASSIGN_RE，
# 动词型模式（同意放行/放行一次/经评估放行）仍在拼接全文上匹配且无同句限定——
# 处置叙述提及其他族谱/历史放行（「另一族谱已同意放行」「父 SPEC 此前已放行过
# 一次」且不含任何否定短语）会给未放行的本族父 SPEC 误写 _family_waiver=true。
# 现动词型模式同样分句判定，且命中句须含「本次处置」限定（_WAIVER_CURRENT_
# MARKERS 限定词或本 spec 名同现）；否定清单补「不再放行」（非「不放行」的连续
# 子串，此前漏检）「暂不发放」等变体。
# code-review a2644017472b 补修：赋值型兜底（_family_waiver=true 与「放行」同句）
# 未同步收口——「另一族谱已放行（全库唯一的 _family_waiver=true）」这类他族谱
# 叙述 + 字段赋值同句、无任何否定短语的句子仍会绕过限定，给未放行的本次父
# SPEC 误写 _family_waiver=true（与上文两次实证误判同型）。现赋值型兜底复用与
# 动词型相同的「本次处置」同句限定（_WAIVER_CURRENT_MARKERS 或本 spec 名同现）。
# 处置文本分句分隔符（family_waiver_granted / infra_reclassify_rounds 共用）：
# 句末标点（。！？\n 与半角 ! ? .）外补中文/英文分号——分号并列的「历史回拨/放行叙述；
# 本次指令」此前会被并为一句，re.search 取句内首个命中会拿到历史数字或历史
# 放行表述（code-review 83115be72911）。分句更细只会让「同句限定」更精确、
# 更漏不误，与模块保守方向（宁可漏放行/漏回拨，不可误扣 fail_rounds）一致。
# 逗号（，,）**不**并入此分句（code-review bad9bc188602）：逗号并列句的限定
# 词常在先导子句、回拨声明在后子句（「本次验证失败实为 infra 误计入
# fail_rounds，回拨 2 轮」——tests/test_infra_budget_exempt.py 既有夹具），
# 分句变细会让合法声明整体漏判，「更漏不误」对逗号不成立。逗号并列句内的
# 「首命中取到历史数字」改由 infra_reclassify_rounds 的 current_form/
# fallback_form 两档择取在句内取「本次声明」命中解决（仅 infra 回拨侧有
# 数字提取，waiver 无此故障模式）。
# 半角句末标点 ! ? . 并入分句（code-review c6d5b79edb5c）：模块同时服务英文
# 回拨模式（reclassify N (infra) rounds），半角句号行文下「本次处置」句级限
# 定退化为段落级、infra_reclassify_rounds 两档择取的逗号子句限定无从建立，
# 回退分支会把历史数字当本次声明。`.` 以负向环视 (?<!\d)\.(?!\d) 收录——
# 小数/版本号（1.5、v2.0）不被腰斩；分句更细只收紧句级限定边界（子句是原句
# 子串，限定判定只会更严），全角主路径文本不含半角句末标点、结果不变。
_SENTENCE_SPLIT_RE = re.compile(r"[。！？；;\n!?]|(?<!\d)\.(?!\d)")
_WAIVER_NEGATION_PHRASES = (
    "未放行",
    "不放行",
    "不再放行",
    "拒绝放行",
    "不予放行",
    "不发放",
    "未发放",
    "暂不发放",
    "不启用豁免",
    "未启用豁免",
    "不予豁免",
    "无须放行",
    "无需放行",
    "不必放行",
    # 「设置」动词前缀否定变体（code-review b64b0c015948）：赋值/动词型
    # 放行模式以「设置 _family_waiver 为 true」为触发前缀，此前否定清单
    # 不含其动词前缀否定——「本次不设置 _family_waiver 为 true，仅记录在
    # 案」这类显式拒绝表述否定检查不命中、模式命中且同句含「本次」限定词，
    # 被误判为放行。与 _RECLASSIFY_NEGATION_PHRASES 对 ce4fad2d751e 的
    # 前缀否定补齐方式对称（变体词族对齐本清单既有 不/未/勿/暂不/不予/
    # 无需/无须/不必 口径）。
    "不设置",
    "未设置",
    "勿设置",
    "暂不设置",
    "不予设置",
    "无需设置",
    "无须设置",
    "不必设置",
    # 「设置」拒绝/不同意前缀否定变体（code-review d354d726b359）：「设置」族
    # 缺「拒绝放行/不同意放行」同型的动词前缀否定——「本次拒绝设置 _family_waiver
    # 为 true」「不同意设置 _family_waiver 为 true」既不含「不设置」（非连续
    # 子串）也不含「拒绝放行/不同意放行」等既有短语，否定检查不命中、Grant
    # 模式原样命中，同句含「本次」限定词即给未放行的父 SPEC 误写
    # _family_waiver=true。与 8baf7e745abf 回拨侧补「拒绝回拨」同型；
    # 同意设置前缀词族对齐下方「同意放行」族口径（「暂不同意设置」含
    # 「不同意设置」连续子串已被覆盖，不另列）。
    "拒绝设置",
    "不同意设置",
    "未同意设置",
    "勿同意设置",
    "不予同意设置",
    "无需同意设置",
    "无须同意设置",
    "不必同意设置",
    # 「同意/经评估」动词前缀否定变体（code-review 1cebee9e1927）：动词型
    # 放行模式以「同意放行」「经评估放行」为触发子串，此前否定清单缺其
    # 前缀否定——「本次不同意放行」「未同意放行」「未经评估放行」不含任何
    # 既有否定短语的连续子串（「不放行」在「不同意放行」中不连续），否定
    # 检查不命中、反被放行模式原样命中，同句恰含「本次/该族/本族」限定词
    # 即给未放行的父 SPEC 误写 _family_waiver=true。与 b64b0c015948 为
    # 「设置」补前缀否定同型同款词族（不/未/勿/不予/无需/无须/不必）；
    # 「暂不同意放行」含「不同意放行」连续子串已被覆盖，不另列。
    "不同意放行",
    "未同意放行",
    "勿同意放行",
    "不予同意放行",
    "无需同意放行",
    "无须同意放行",
    "不必同意放行",
    "未经评估放行",
)
# true 值匹配片段（code-review 937fb4a54954：动词型/赋值型对 _family_waiver
# 的值匹配口径单源复用，防两处漂移）：(?i:true) 覆盖 True/TRUE 变体（消费口径
# family._waiver_flag_set 本就 str().lower() 无关大小写）；true 后词边界
# (?![A-Za-z0-9_]) 防 truthful 等尾巴；true 前词边界排除 untrue 等前缀。
_WAIVER_TRUE_FRAGMENT = r"(?<![A-Za-z0-9_])(?i:true)(?![A-Za-z0-9_])"
_WAIVER_GRANT_PATTERNS = (
    r"同意放行",
    r"放行一次",
    r"经评估放行",
    # 设置 _family_waiver 为 true（值口径与 _WAIVER_ASSIGN_RE 同源）
    r"设置\s*_family_waiver\s*为?\s*" + _WAIVER_TRUE_FRAGMENT,
)
# 动词型放行模式命中句的「本次处置」限定词：命中句须含其一（或与本次父 SPEC 名
# 同现）才算本次放行——他族谱/历史放行的叙述提及不构成对本次对象的放行。
_WAIVER_CURRENT_MARKERS = ("本次", "该族", "本族")
# 赋值型 _family_waiver=true 必须与放行动词同句（_SENTENCE_SPLIT_RE 分句）才算显式放行，
# 防止叙述中对字段名/其他族谱豁免状态的提及被误判为本次处置的放行动作。
# 前后词边界（code-review ff905118948e）：(?<![A-Za-z0-9_]) 排除
# not_family_waiver=true 这类以 _family_waiver 结尾的更长标识符被 re.search
# 子串误命中；true 值的边界/大小写口径见 _WAIVER_TRUE_FRAGMENT（与动词型单源复用）。
# 分隔符 {1,2}（code-review 781225d54ce3）：补代码引用式双等号赋值形态
# 「_family_waiver == true」——分隔符原只收单字符 [=:：]，该形态不命中赋值
# 型兜底。放宽仍受「与放行动词同句 + 本次处置限定」双门约束（见
# family_waiver_granted 赋值型兜底），只扩显式赋值识别面、不改放行门；
# 三等号 === 不匹配（{1,2} 上限，剩余 = 顶在 \s*['\"]? 后的 true 前沿），
# != 前缀 ! 不在分隔符类，均落漏判保守方向。
_WAIVER_ASSIGN_RE = re.compile(
    r"(?<![A-Za-z0-9_])_family_waiver['\"]?\s*[=:：]{1,2}\s*['\"]?" + _WAIVER_TRUE_FRAGMENT
)

# ── infra 回拨文本识别（evo-infra-failure-budget-exempt R3）──────────
# Administrator 处置文本显式声明「回拨 N 轮」（实为 infra 却计入 _verify_fail_rounds
# 的历史轮次减回 + 解冻）。与 _apply_family_waiver 同范式：结构字段
# disp.infra_reclassify_rounds 优先级最高，文本模式兜底。
# 匹配组 (?P<n>\d+) 给出减回轮次。
_RECLASSIFY_GRANT_PATTERNS = (
    r"回拨\s*(?P<n>\d+)\s*轮",
    # (?i) 大小写不敏感（code-review b53d1dccb378）：句首/首字母大写变体
    # 'Reclassify 3 rounds' 此前不命中授予模式；与否定侧英文短语的
    # 不敏感化同批收口。中文条目大小写无感知、不动。
    r"(?i)reclassify\s*(?P<n>\d+)\s*(?:infra)?\s*rounds?",
    # 已被第一条「回拨 N 轮」子串覆盖（n 捕获组同值），仅为文档性保留：消费方
    # 按数组顺序取首个命中，本条在正常输入下永不首中（仅「回拨 0 轮」与
    # 「infra 回拨 N>0 轮」同句的病理输入才会轮到），勿按三条独立匹配面理解。
    r"infra\s*回拨\s*(?P<n>\d+)\s*轮",
)
# 否定短语（保守方向：命中即不触发回拨，宁可漏回拨不可误扣 fail_rounds）。
# 「无需/无须/不必回拨」变体与 _WAIVER_NEGATION_PHRASES 的既有修正对称补齐
# （code-review ce4fad2d751e：处置文本「无需回拨 3 轮」曾因否定检查不命中、
# 反被 _RECLASSIFY_GRANT_PATTERNS 的「回拨 N 轮」当成放行，误减 fail_rounds）。
_RECLASSIFY_NEGATION_PHRASES = (
    "不回拨",
    "不应回拨",
    "不能回拨",
    "不予回拨",
    "无需回拨",
    "无须回拨",
    "不必回拨",
    # 唯一英文否定条目：判定侧对 text.lower() 做子串匹配、大小写不敏感
    # （code-review b53d1dccb378——授予模式以子串方式命中小写 'reclassify
    # N rounds'，否定侧若大小写敏感，'Do NOT reclassify 3 rounds' 这类
    # 大写否定句漏拦、反被授予模式误减 fail_rounds，违背保守方向）
    "not reclassify",
    "不适用回拨",
    # 委婉/完成时否定变体（code-review 2ebeb5e657bb）：比照 _WAIVER_NEGATION_
    # PHRASES 的 不/未/勿/暂不/不予/无需/无须/不必 口径补齐——此前缺「未回拨/
    # 勿回拨/不再回拨/不须回拨」，「本次勿回拨 3 轮，仅记录在案」这类委婉拒绝
    # 否定检查不命中、反被「回拨 N 轮」模式当成本次回拨声明误减 fail_rounds
    # （与 ce4fad2d751e 的「无需回拨」误判同型）。「不再回拨」非「不回拨」的
    # 连续子串（与 _WAIVER_NEGATION_PHRASES 补「不再放行」同理）；「暂不回拨」
    # 含「不回拨」连续子串已被覆盖，不另列。
    "未回拨",
    "勿回拨",
    "不再回拨",
    "不须回拨",
    # 动词前缀否定变体（code-review 8baf7e745abf）：此前缺「拒绝/暂缓/取消/
    # 停止」类动词前缀否定——「本次拒绝回拨 3 轮」不含任何既有否定短语的
    # 连续子串，否定检查不命中、反被「回拨 N 轮」模式当成本次回拨声明，
    # 误减 _verify_fail_rounds 并提前解冻（与 ce4fad2d751e/2ebeb5e657bb 两轮
    # 前缀否定补修同型）；waiver 侧清单已收「拒绝放行」「暂不发放」，此为
    # 回拨侧同位词补齐。
    "拒绝回拨",
    "暂缓回拨",
    "取消回拨",
    "停止回拨",
)
# 「本次处置」同句限定词（infra 回拨版）：与 _WAIVER_CURRENT_MARKERS 单源同
# 口径（code-review 666155d105ae）——命中句须含其一（或与本次 spec 名同现）
# 才算本次回拨声明，历史/他 spec 的回拨叙述提及不构成对本次对象的回拨指令。
_RECLASSIFY_CURRENT_MARKERS = _WAIVER_CURRENT_MARKERS


def family_waiver_granted(text: str, spec: str) -> bool:
    """family_explosion 处置文本是否表达「显式放行」语义（纯判定，不落位）。

    判定（沿用既有实证修正，与 ``_apply_family_waiver`` 文本兜底一致）：
      - 命中否定短语即不放行（保守方向：宁可漏放行、不可给未放行的父 SPEC
        错开派生口子）；
      - 否则动词型/赋值型模式按句（_SENTENCE_SPLIT_RE 分句：句末标点外加
        分号）判定，命中句须为本次处置的
        显式放行表述：含 _WAIVER_CURRENT_MARKERS 任一限定词（本次/该族/
        本族其一）或与本次父 SPEC 名同现——叙述
        提及其他族谱/历史放行（「另一族谱已同意放行」「父 SPEC 此前已放行过
        一次」）且不含否定短语不构成对本次对象的放行（code-review
        4dd652206902）；
      - 赋值型兜底：_family_waiver=true 须与「放行」动词同句，且命中句同样
        须含「本次处置」限定（a2644017472b，与动词型同款口径）才算显式放行。

    Args:
        text: 处置文本拼接（actions_taken/summary/recommended_action）；为
            None/非 str 时按空串处理（无否定短语、无模式命中，保守返回 False）。
        spec: 本次父 SPEC 名（同现限定用）；必须为非空 SPEC 名，为 None/空串/
            非 str 时同现限定不参与判定，仅依赖 _WAIVER_CURRENT_MARKERS 限定词。

    Returns:
        True 表示文本表达本次显式放行。
    """
    # text 防御（与下方 spec 防御 21a00a6ef714 同款口径）：None/非 str 会使
    # in 判定抛 TypeError——按空串处理，否定/放行判定自然落空（返回 False）。
    if not isinstance(text, str):
        text = ""
    negated = any(n in text for n in _WAIVER_NEGATION_PHRASES)
    if negated:
        return False
    # spec 防御（code-review 21a00a6ef714）：None/非 str 会使 in 判定抛
    # TypeError、空串使 `'' in sent` 恒真架空同现限定——非法时回退为仅靠
    # _WAIVER_CURRENT_MARKERS 限定词判定。
    # [fenix-ignore:7516b1d39baa] info 级启发式固有局限：「限定词或 spec 名同现」的或关系确有历史放行叙述同句残余窗口，但按 suggestion 补历史时态否定会把「已设置 _family_waiver=true」「此前失败 N 轮、本次同意放行」「此前已放行一次、本次延续豁免」等真放行句一并误杀（中文「已/了」兼表本次已完成动作的报道体），误杀代价大于此窗口收益，留观察。
    waived = any(
        any(m in sent for m in _WAIVER_CURRENT_MARKERS)
        or (isinstance(spec, str) and spec and spec in sent)
        for sent in _SENTENCE_SPLIT_RE.split(text)
        if any(re.search(p, sent) for p in _WAIVER_GRANT_PATTERNS)
    )
    if not waived:
        # 赋值型兜底：_family_waiver=true 须与「放行」动词同句才算
        # 显式放行——叙述中对他族谱豁免状态的提及不构成放行。
        # 「本次处置」同句限定（code-review a2644017472b，与动词型路径同款
        # 口径）：命中句须含 _WAIVER_CURRENT_MARKERS 限定词或与本次 spec 名
        # 同现——否则「另一族谱已放行（全库唯一的 _family_waiver=true）」
        # 这类他族谱叙述 + 字段赋值同句、无否定短语的句子会绕过限定，给未
        # 放行的本次父 SPEC 误写豁免位。
        waived = any(
            _WAIVER_ASSIGN_RE.search(sent)
            and "放行" in sent
            and (
                any(m in sent for m in _WAIVER_CURRENT_MARKERS)
                or (isinstance(spec, str) and spec and spec in sent)
            )
            for sent in _SENTENCE_SPLIT_RE.split(text)
        )
    return waived


def is_reclassify_negated(text: str) -> bool:
    """infra 回拨文本是否命中否定短语（命中即保守不触发回拨）。

    text 为 None/非 str 时按空串处理（无否定短语命中，返回 False）。
    英文短语大小写不敏感（code-review b53d1dccb378）。
    """
    # text 防御（与 family_waiver_granted 同款口径）：None/非 str 会使
    # in 判定抛 TypeError——按空串处理，否定短语判定自然落空（返回 False）。
    if not isinstance(text, str):
        text = ""
    # 英文否定短语大小写不敏感（code-review item b53d1dccb378）：否定
    # 常量均为小写、中文短语对 .lower() 无感知，对折后文本做子串匹配。
    return any(neg in text.lower() for neg in _RECLASSIFY_NEGATION_PHRASES)


# 历史叙述标记（code-review item d9600d6f8db7）：回拨命中近旁/句中出现即
# 视为数字属历史台账叙述（「此前已回拨 5 轮」「台账可查」），非本次回拨声明。
_RECLASSIFY_HISTORY_MARKERS = (
    "此前", "先前", "之前", "历史", "台账", "在案", "漏记", "既往",
)
# 「本次声明」近旁窗口：命中起点向前 10 字（覆盖「本次回拨」「该族回拨」
# 「本次 infra 回拨」形态——该形态「本」距命中起点恰 9 字，原 8 字窗只切到
# 「次 infra 」，限定词「本次」落窗外：无历史标记时退 fallback 档、句带
# 「台账/此前」等标记时整句误判历史叙述漏回拨；code-review afe8e2478713），
# 窗口内限定词在场即认本次声明。加大只外扩 2 字且 _match_is_history_narrative
# 按最贴近命中者定性，既有受保护形态（「本次核查确认此前已回拨 N 轮」等）
# 判定不变。
_RECLASSIFY_CURRENT_WINDOW = 10


def _match_current_window(match, sent: str) -> str:
    """命中起点前 _RECLASSIFY_CURRENT_WINDOW 字的近旁窗口文本。"""
    return sent[max(0, match.start() - _RECLASSIFY_CURRENT_WINDOW):match.start()]


def _match_is_history_narrative(match, sent: str) -> bool:
    """命中是否属历史叙述（数字属历史台账，非本次回拨声明）。

    跨句防误扣（code-review item d9600d6f8db7；bad9bc188602 的句内子句级
    口径由本函数按命中粒度承接）：「本次核查确认此前已回拨 5 轮」的句子
    能过句级门（「本次」在句）却把数字用于历史台账——
      1. 窗口内两类标记并存时取**最贴近命中**（rfind 位置最大）者定性：
         「此前该族已回拨」判历史；「（demo-spec 台账可查），本次回拨」
         中前位子句括注的「台账」离命中较远、近旁的「本次」定性本次声明
         （括注属前一命中的历史叙述，不得越窗误伤本命中）；
      2. 窗口带「本次」类限定词且无历史标记 → 本次声明（False）；
      3. 窗口无限定词而句带历史标记 → 历史叙述（限定词只修饰核查/盘点类
         动词，回拨数字属历史台账）；
      4. 全句无历史标记恒 False（不新增误拦面）。
    """
    window = _match_current_window(match, sent)
    best_pos = -1
    best_is_history = False
    for hk in _RECLASSIFY_HISTORY_MARKERS:
        p = window.rfind(hk)
        if p > best_pos:
            best_pos = p
            best_is_history = True
    for mk in _RECLASSIFY_CURRENT_MARKERS:
        p = window.rfind(mk)
        if p > best_pos:
            best_pos = p
            best_is_history = False
    if best_pos >= 0:
        return best_is_history
    return any(hk in sent for hk in _RECLASSIFY_HISTORY_MARKERS)


def infra_reclassify_rounds(text: str, spec: str = "") -> int:
    """infra 回拨文本兜底判定：返回显式声明的减回轮次（0=不触发）。

    匹配「回拨 N 轮」/「reclassify N rounds」等模式，按 _RECLASSIFY_GRANT_
    PATTERNS 数组（模式优先级）顺序取首个 n>0 的命中——非文本出现顺序；
    否定短语命中时保守返回 0（宁可漏回拨不可误扣 fail_rounds）。

    与 family_waiver_granted 同范式（code-review 666155d105ae）：按
    _SENTENCE_SPLIT_RE 分句（句末标点外加分号——分号并列的历史回拨叙述与
    本次指令不再同句，避免句内首命中取到历史轮次，code-review 83115be72911）；
    命中句须含「本次」类限定词（_RECLASSIFY_CURRENT_MARKERS）或与本次
    spec 名同现才算本次回拨声明——处置叙述对历史/其他 spec 的回拨提及
    （「此前已回拨 2 轮」「另一族谱已回拨 3 轮」）且不含否定短语不构成对
    本次对象的回拨指令。spec 为 None/空串/非 str 时同现限定不参与判定，
    仅依赖限定词。

    跨句/句内多命中择取（bad9bc188602 句内 + d9600d6f8db7 跨句）：先扫
    全部过门句子按命中分档——「本次回拨」近旁形态（限定词在命中前
    _RECLASSIFY_CURRENT_WINDOW 字窗口内）优先、过门且非历史叙述的命中
    次之；历史叙述句（限定词只修饰核查/盘点类动词、数字属历史台账，如
    「本次核查确认此前已回拨 5 轮的台账无误」）整句不入档，显式「本次回拨
    N 轮」的后续句得以命中。

    Args:
        text: 处置文本拼接（actions_taken/summary/recommended_action/problem）；
            为 None/非 str 时按空串处理（无否定短语、无模式命中，返回 0）。
        spec: 本次 SPEC 名（同现限定用），防御口径同 family_waiver_granted。
    """
    # text 防御（与 family_waiver_granted 同款口径）：None/非 str 会使下方
    # re.split 抛 TypeError——按空串处理，否定/模式判定自然落空（返回 0）。
    if not isinstance(text, str):
        text = ""
    if is_reclassify_negated(text):
        return 0
    for pattern in _RECLASSIFY_GRANT_PATTERNS:
        # 两档收集、显式「本次回拨」近旁形态优先（code-review item
        # d9600d6f8db7）：历史叙述句能过句级门且按句序先于真正的本次声明
        # 句，逐句即时取值会把历史数字当本次声明误扣 fail_rounds（实测
        # 「本次核查确认此前已回拨 5 轮的台账无误。本次回拨 1 轮」取 5
        # 非 1）。先扫全部过门句子分档再择取。
        current_form = None
        fallback_form = None
        for sent in _SENTENCE_SPLIT_RE.split(text):
            matches = list(re.finditer(pattern, sent))
            if not matches:
                continue
            # 「本次处置」同句限定（与 family_waiver_granted 同款写法）。
            if not (
                any(mk in sent for mk in _RECLASSIFY_CURRENT_MARKERS)
                or (isinstance(spec, str) and spec and spec in sent)
            ):
                continue
            for m in matches:
                # 历史叙述命中不入任何档（跨句防误扣 d9600d6f8db7；句内
                # 「本次决定，回拨 1 轮，先例回拨 2 轮在案」的历史居后命中
                # 同被跳过——原子句级 pick 的残余窗口就此收口）
                if _match_is_history_narrative(m, sent):
                    continue
                if any(
                    mk in _match_current_window(m, sent)
                    for mk in _RECLASSIFY_CURRENT_MARKERS
                ):
                    if current_form is None:
                        current_form = m
                elif fallback_form is None:
                    fallback_form = m
        chosen = current_form if current_form is not None else fallback_form
        if chosen is None:
            continue
        try:
            n = int(chosen.groupdict().get("n") or 0)
        except (TypeError, ValueError):
            n = 0
        if n <= 0:
            # 显式「本次回拨 0 轮」短路（code-review d47826656e2d）：择中
            # 命中已过句级「本次」限定且非历史叙述，n<=0 即本次处置显式
            # 声明 0 轮（或数字异常保守归 0）——若继续扫描，同文本后续
            # 过限定的 n>0 历史命中（如带 spec 名同现的历史回拨叙述句）
            # 会覆盖该显式 0 声明、误扣 fail_rounds，与「宁可漏回拨、不可
            # 误扣」的保守基调相悖，故直接收口返回 0。
            return 0
        return n
    return 0
