"""
api_assertions.py — API 结构化断言库（spec multi-kind-scenario-model「API 词表与响应捕获」）

分层语义跨 kind 统一：
  第1层 存在性/状态（确定性，0误判）：status_code / sse_event_count
  第3层 内容正确性（确定性，0误判）：json_path / response_header /
        body_contains / json_schema / sse_event_matches
  第4层 启发式阈值（失败=warning，需上下文判定）：latency_under

第1-3层断言失败 = 一定是Bug。CLI/API 无第 2 层（交互可用性是 DOM 概念）。

断言引用响应 MUST 通过 ``response`` 字段指向命名捕获（缺省=最近一次响应）。
每个 ``http_request`` 响应捕获 ``{status, headers, body, json, latency_ms}``；
``sse_connect`` 捕获 ``{type: "sse", events: [...], duration}``。

jsonschema 依赖：json_schema 断言在验收期检查依赖（缺失=验收报错打回），
不在执行期静默跳过（spec verify-runner-engine：httpx 为 ApiRunner 硬依赖；
jsonschema 缺失时 json_schema 断言在验收期报错打回）。
"""

import asyncio
import json
import math
import re
from typing import Any

# 词表 layer 表单一权威源在 scenarios.py（KIND_ASSERTION_LAYERS 的 api 侧），
# 此处别名导入不再维护副本，避免新增 api 断言类型时两表漂移、layer 静默落 0
from .scenarios import API_ASSERTION_LAYERS as ASSERTION_LAYERS

# jsonschema 缺省缺失不算词表错误——直到 json_schema 断言被使用才报错
_JSONSCHEMA_OK = None


def json_schema_available() -> bool:
    """jsonschema 库是否可用（验收期依赖检查用）。"""
    global _JSONSCHEMA_OK
    if _JSONSCHEMA_OK is None:
        try:
            import jsonschema  # noqa: F401

            _JSONSCHEMA_OK = True
        except ImportError:
            _JSONSCHEMA_OK = False
    return _JSONSCHEMA_OK


# ── regex 预检（实现下沉共享层，api/cli/scenarios 三侧共用）──────
# 原单点实现曾在本模块；scenarios 的 expect_network URL 匹配也要同一防护
# 口径（code-review item ee72d324ea15），而 scenarios 是本模块的被依赖侧
# （本模块顶层 import 它的词表常量），反向 import 本模块即成环——故实现
# 下沉到无依赖共享模块 regex_safety。此处显式 re-export，保住既有 import
# 路径（cli_assertions 等历史引用面）不因下沉漂移。
from .regex_safety import (  # noqa: F401 - re-export 供既有引用面使用
    _REGEX_MATCH_TIMEOUT_SECONDS,
    _TimeoutRegex,
    _compile_regex,
    _regex_lib,
    TimeoutRegexError,
    has_nested_quantifier,
)


def _stdlib_fallback_regex_reject(expected) -> "str | None":
    """regex 库缺失（stdlib re 回退）时嵌套量词病态正则的定向预检。

    TimeoutRegex 在 regex 库缺失时 search 走 stdlib re 无超时执行
    （regex_safety.TimeoutRegex.search 的回退分支），而 install.sh 与
    requirements-win32.txt 均未安装 regex 包——标准部署即走该回退路径；
    planner 生成的嵌套量词病态模式（有幻觉正则原语前科）对 1MB JSON
    载荷 / 64KB body 可指数回溯、无限阻塞验证事件循环。regex 库可用时
    其引擎自带线性化保护与 timeout，无须预检（宁少拦不误拦）。四处
    内容断言 regex 分支（json_path / response_header / body_contains /
    sse_event_matches）进匹配前统一调用，返回拒绝文案（None 表示放行）；
    口径对齐 scenarios.url_matches_network_pattern 与 cli_assertions._match
    的回退兜底（code-review item 3605c276c232）。
    """
    if _regex_lib is None and has_nested_quantifier(str(expected)):
        return (
            f"正则含嵌套量词高危形态（组内变长量词再被无上界量词化，"
            f"灾难性回溯风险），regex 库缺失时 stdlib re 回退无超时上界，"
            f"已拒绝执行: {expected!r}；改写建议：把无上界量词上提为顶层"
            f"有界重复，如 (?:\\d{{1,3}}\\.)* → (?:[0-9]{{1,3}}\\.){{0,20}}"
        )
    return None


# ── json_schema 断言防护（pattern 回溯预检 + 校验超时兜底）────────

# jsonschema.validate 的墙上时钟上限（秒）：schema 的 pattern/patternProperties
# 正则由 jsonschema 内部用 stdlib re 无超时执行，病态 pattern（嵌套量词）对
# 最长 1MB（api_runner._JSON_PARSE_LIMIT）的响应体可指数回溯、同步阻塞验证
# 事件循环（本断言是 async 方法内的同步阻塞调用）；主防线是 validate 前的
# 嵌套量词预检（_find_risky_schema_pattern），此处上限是兜底封顶——合法
# schema 对 1MB 载荷的整体校验远低于此值（口径参考 regex_safety 单次正则
# 匹配 1s 上限，整体校验是多次匹配之和故放宽一个量级）
_JSON_SCHEMA_VALIDATE_TIMEOUT_SECONDS = 10.0


def _find_risky_schema_pattern(node: Any, seen: "set[int] | None" = None) -> "str | None":
    """递归遍历 schema 结构，返回首个嵌套量词高危形态的 pattern 正则。

    JSON Schema 的正则载体是 ``pattern`` 键的值与 ``patternProperties`` 键
    的键名；对 dict/list 无差别递归即覆盖 items/properties/
    additionalProperties/allOf 等全部嵌套层，无须理解 schema 语义。命中按
    「schema 非法」定向失败（fail-closed），与 regex_safety 对场景自有正则
    的防护纪律对齐（code-review item 0e57ece6909c）。seen 以 id() 去重防环：
    场景 YAML 的递归锚点（``&a {x: *a}``）经 safe_load 会产出自引用结构，
    无环检测则预检在 run() 的 try 之外 RecursionError，比既有 validate 兜底
    口径更糟。
    """
    if seen is None:
        seen = set()
    if isinstance(node, dict):
        if id(node) in seen:
            return None
        seen.add(id(node))
        for key, value in node.items():
            if key == "pattern" and isinstance(value, str):
                if has_nested_quantifier(value):
                    return value
            elif key == "patternProperties" and isinstance(value, dict):
                for pat in value:
                    if isinstance(pat, str) and has_nested_quantifier(pat):
                        return pat
            found = _find_risky_schema_pattern(value, seen)
            if found is not None:
                return found
    elif isinstance(node, list):
        if id(node) in seen:
            return None
        seen.add(id(node))
        for item in node:
            found = _find_risky_schema_pattern(item, seen)
            if found is not None:
                return found
    return None


# ── JSONPath 求值（点路径子集）──────────────────────────────────

# 求值失败哨兵：区分「路径不存在」与「求值结果为 null」。
# 缺省求值仍返回 None（旧签名行为，供 cli_assertions 等调用方保持兼容）。
_MISSING = object()


def _split_path_tokens(path: str) -> list[str]:
    """按点切分路径，引号段（``'...'`` / ``"..."``）内的点不切分。

    分词正则支持引号键形态（``data['a.b']``），若直接 ``re.split(r"\\.", path)``
    会把含点的引号键撕裂成两段静默求值失败，故逐字符感知引号后再切分。
    产出空段（连续点/首尾点，如 ``a..b`` / ``.name``）、裸引号段（如
    ``data.'a.b'`` 的 ``'a.b'``——引号键仅 ``data['a.b']`` 括号形态在契约
    内）或引号未闭合（如 ``data['a.b``）时抛 ValueError：空段若被静默跳过、
    裸引号段/未闭合引号若被当普通字符求值，拼错的 path 会等价于另一条路径
    在错误节点上求值、判 pass/fail，与「未知 mode」的配置错误可见化口径
    相悖（fail-closed）。
    """
    parts: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    for ch in path:
        if quote is not None:
            buf.append(ch)
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
            buf.append(ch)
        elif ch == ".":
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))
    if any(not part for part in parts):
        raise ValueError(f"路径非法（含连续点或首尾点空段）: {path!r}")
    if quote is not None:
        # 未闭合引号若静默流入求值，引号字符被当普通键名、按「路径不存在」
        # 失败，场景路径笔误会被误归因为产品缺陷——与空段同口径 fail-closed
        raise ValueError(f"路径非法（引号未闭合）: {path!r}")
    if any(part[0] in ("'", '"') for part in parts):
        # 裸引号段（如 data.'a.b'）流入求值同样带引号字符整段查键、必然
        # miss 并按「路径不存在」失败，judge 会把「路径形态不支持」误归因
        # 为产品/场景路径缺失——与未闭合引号同口径显式 fail-closed
        raise ValueError(
            f"路径非法（裸引号段，引号键须用括号形态 data['a.b']）: {path!r}"
        )
    return parts


def evaluate_json_path(data: Any, path: str, missing: Any = None) -> Any:
    """按点路径求值 JSON 子树。

    支持的路径形态：
      - ``data.id``（对象键）
      - ``items[0].name``（数组下标）
      - 点分数字下标（与括号下标同语义）：``data.items.0`` 对 list 按
        下标求值——scenarios.py 权威断言字段表（json_path/json_output 的
        extra.path 示例）即以此形态为例，求值器 MUST 接受，否则 planner
        照示例生成的路径对数组载荷确定性「不存在」假失败
        （code-review item bd6d1757d874）
      - 混合：``a.b[1].c``
      - 引号键（含点的键名）：``data['a.b']``
      - 宽松形态（有意放行，code-review item 80f0a81fbd6c）：下标段后可
        省略点分隔直接跟标识符，``items[0]name`` 按 ``items[0].name``
        求值——语义无歧义、不会指错节点，故不按非法路径报错；收紧该
        形态会改变「当前合法」路径的接受面（存量场景可能已有此写法），
        维持宽松并在此注明属已知取舍，不在下方「路径非法」清单内
    求值失败（键缺失/越界）返回 ``missing``（缺省 None——与「值相等或不等」
    语义无关，断言结果通过 actual=None 与 expected 对比即可区分；
    传入哨兵可区分「路径不存在」与「显式 null」）。
    路径非法（含空段、裸引号段、引号未闭合或畸形括号段）抛 ValueError，
    由调用方归一为显式 error。
    """
    if not path:
        return data
    cur = data
    for token in _split_path_tokens(path):
        # 中段显式 null（前缀节点为 null 且还有后续段）同走此 missing 出口：
        # 结论与键缺失一致（该路径确实不存在），归因粒度由调用方「路径不存在」
        # 文案注明，无须在此区分返回形态（code-review item 321b73c6994b）
        if cur is None:
            return missing
        while token:
            m = re.match(r"([^\[]+)|\[(\d+|'[^']*'|\"[^\"]*\")\]", token)
            if not m:
                # 首分支 [^\[]+ 对任何非 [ 起始的 token 恒可匹配，失配必为
                # [ 起始的畸形括号段（未闭合下标 data[0、裸标识符 data[abc]、
                # 数字后缀 data[0x] 等）。若静默按「路径不存在」失败，judge
                # 会把路径语法笔误误归因为产品/场景缺陷——与 _split_path_tokens
                # 对空段/裸引号段/未闭合引号的口径一致，显式 fail-closed
                raise ValueError(
                    f"路径非法（括号段须为数字下标或引号键）: {path!r}"
                )
            if m.group(1) is not None:
                key = m.group(1)
                # 段中引号形态（如 data.a'b'——引号出现在段中部，
                # _split_path_tokens 的裸引号段拦截只查段首字符故漏过）：整段
                # 连同引号字符当普通键名查 dict 必然 miss 后按「路径不存在」
                # 失败，路径语法笔误被 judge 误归因为产品/场景缺路径；引号键
                # 仅 data['a.b'] 括号形态在契约内（该形态经上方括号分支消费、
                # 键到此处时已无引号字符），归入既有裸引号段文案显式
                # fail-closed（code-review item c57899a2b596）
                if "'" in key or '"' in key:
                    raise ValueError(
                        f"路径非法（裸引号段，引号键须用括号形态 data['a.b']）: {path!r}"
                    )
                if isinstance(cur, dict) and key in cur:
                    cur = cur[key]
                elif isinstance(cur, list) and key.isdigit():
                    # 点分纯数字段（data.items.0）对 list 与括号下标同语义：
                    # dict 数字键仍优先按键查（上一分支），此分支只兜 dict
                    # 查不上的 list 载荷；越界/非数字键维持既有 missing 语义
                    # （code-review item bd6d1757d874，scenarios.py 示例
                    # data.items.0 形态的求值单点）
                    try:
                        idx = int(key)
                    except ValueError:
                        # isdigit 对上标数字等非十进制形态也为 True，int
                        # 失败按「路径不存在」回落（与括号分支同口径）
                        return missing
                    if 0 <= idx < len(cur):
                        cur = cur[idx]
                    else:
                        return missing
                else:
                    return missing
                token = token[len(key) :]
            else:
                idx_s = m.group(2)
                if idx_s.startswith(("'", '"')):
                    key = idx_s[1:-1]
                    if isinstance(cur, dict) and key in cur:
                        cur = cur[key]
                    else:
                        return missing
                    token = token[len(m.group(0)) :]
                else:
                    try:
                        idx = int(idx_s)
                    except ValueError:
                        return missing
                    if isinstance(cur, list) and 0 <= idx < len(cur):
                        cur = cur[idx]
                    else:
                        return missing
                    token = token[len(m.group(0)) :]
                # 括号段消费后剩余部分以引号字符开头（如 data['x']'y' /
                # items[0]'y'——引号段紧贴括号段，_split_path_tokens 的裸引号段
                # 拦截只查每段首字符故漏过）：带引号整段会被上方 [^\[]+ 分支当
                # 普通键名查 dict、确定性 miss 后按「路径不存在」失败，路径笔误
                # 被 judge 误归因为产品/数据缺路径；归入既有裸引号段文案显式
                # fail-closed（code-review item 2a6dceb159b6）。宽松形态
                # items[0]name（裸标识符紧跟、非引号开头）不受影响，照常放行
                if token.startswith(("'", '"')):
                    raise ValueError(
                        f"路径非法（裸引号段，引号键须用括号形态 data['a.b']）: {path!r}"
                    )
    return cur


def _missing_expected(expected: Any, mode: Any) -> bool:
    """expected 缺失/空串的 fail-closed 拦截判定（本模块四处内容断言共用）。

    语义口径（固化于此，调用点勿各自解读）：
    - None 是 Assertion 的「未设置」哨兵（非显式 null），任何 mode 都拦截
      ——否则 exact 与 None 判等、contains 以 "None" 子串、regex 以字面
      None 为模式参与匹配，配置缺失被静默当作合法期望；
    - 空串仅在 contains/regex 下拦截（空串 contains 恒真、regex 恒匹配，
      假绿）；exact 空串是合法期望（断言值为空），放行。

    调用点：json_path / response_header / body_contains / sse_event_matches；
    语义若要调整只改此处，防四处拦截口径漂移分叉。
    """
    return expected is None or (expected == "" and mode in ("contains", "regex"))


def _json_path_match_text(value: Any) -> str:
    """json_path contains/regex 子串匹配的文本归一单源。

    容器节点（dict/list）按 json.dumps（ensure_ascii=False）序列化参与匹配
    ——与同函数失败证据侧 shown_actual 的序列化同形，保证「参与匹配的文本」
    与「judge 透出的证据」一致（code-review item 9e414455fd22：此前容器按
    str() 走 Python repr 单引号形态，planner 按证据展示或 JSON 惯例写双引号
    子串期望时内容存在却确定性失配）；不可序列化对象回落 str()。
    标量 str/int/float 维持 str() 归一；bool/None 按 JSON 文本形态归一为
    'true'/'false'/'null'（code-review item e1dd4e9b1068：证据侧 shown_actual
    对 bool/None 保持原值、经下游 JSON 序列化呈现 true/false/null，匹配侧若走
    str() 变 'True'/'None' 则 planner 按 JSON 惯例写的子串期望恒失配——匹配
    文本与证据文本形态 MUST 一致）。
    contains 与 regex 两处匹配文本 MUST 经此单源，防两分支形态漂移。
    """
    if isinstance(value, (dict, list)):
        try:
            return json.dumps(value, ensure_ascii=False)
        except (TypeError, ValueError):
            return str(value)
    if isinstance(value, bool):
        # bool 须先于兜底 str() 判定（isinstance(True, int) 为 True），
        # 否则会被 int 路径吞掉回到 Python repr 形态
        return "true" if value else "false"
    if value is None:
        return "null"
    return str(value)


def _json_exact_equal(actual, expected) -> bool:
    """json_path exact 的 JSON 语义严格相等（任意层级 bool 交叉拦截）。

    顶层 isinstance(bool) 守卫只拦两侧同为标量的形态，容器内部仍走
    Python ==（bool 是 int 子类，True == 1 沿容器递归成立），嵌套布尔
    字段的类型回归（path=obj、{"enabled": true} 被 {"enabled": 1} 满足，
    [true] 与 [1] 同样判等）会产出假绿。容器逐元素递归、bool 与非 bool
    在任意层级交叉判不等；同为数值（int/float 均非 bool）保持既有 ==
    语义（1 与 1.0 相等属 JSON 数值语义内的合理宽松，不额外收紧，与
    exact 分支顶层守卫声明同口径）；其余标量（str/null 及跨类型）维持
    ==。dict 键集合不等（含 mock/手写 capture 的非字符串键形态）与
    list 长度不等直接判不等（与 dict/list == 的既有行为一致）。
    （code-review item 8036772a1adf）
    """
    if isinstance(actual, bool) != isinstance(expected, bool):
        return False
    if isinstance(actual, dict) and isinstance(expected, dict):
        if set(actual.keys()) != set(expected.keys()):
            return False
        return all(_json_exact_equal(actual[k], expected[k]) for k in actual)
    if isinstance(actual, list) and isinstance(expected, list):
        if len(actual) != len(expected):
            return False
        return all(_json_exact_equal(a, b) for a, b in zip(actual, expected))
    return actual == expected


class ApiAssertionRunner:
    """执行结构化 API 断言。

    每个断言方法签名为: async def _assert_<type>(self, resp, assertion) -> dict
    返回统一格式 dict: {type, pass, ...}；layer 不由 handler 携带，统一由
    run() 从 ASSERTION_LAYERS（scenarios.py 权威词表）注入。

    ``resp`` 为响应捕获（status/headers/body/json/latency_ms 或 events）。
    """

    # ── 断言执行入口 ──────────────────────────────────────────

    async def run(self, captures: dict, assertions: list[dict]) -> list[dict]:
        """执行断言列表，返回每个断言的结果。

        Args:
            captures: 命名响应捕获表（含 ``_latest`` 最近一次响应；
                ``{"create": {...}, "_latest": {...}}``）。
            assertions: 断言定义列表。
        """
        results: list[dict] = []
        for assertion in assertions:
            if not isinstance(assertion, dict):
                # fail-closed：非 dict 断言条目（planner/自愈链路产出的畸形
                # 条目，如字符串或 None）会让下方 assertion.get 抛
                # AttributeError，且在 run() 的 try 之外直接穿透（try 只包
                # handler 调用）；本文件对 capture 形状（events 非 dict、
                # schema 非 dict）都有显式防御，断言条目是同级别的不可信
                # 输入。按「未知断言类型」同款结构返回确定性失败
                results.append(
                    {
                        "type": None,
                        "layer": 0,
                        "pass": False,
                        "error": (
                            f"断言条目非法: 须为 dict，"
                            f"实际 {type(assertion).__name__}"
                        ),
                    }
                )
                continue
            a_type = assertion.get("type", "")
            if not isinstance(a_type, str):
                # fail-closed：type 为 list/dict 等不可哈希形态（planner/自愈
                # 链路产出的畸形条目）会让下方各早退分支的
                # ASSERTION_LAYERS.get(a_type, 0) 先抛 TypeError，且该查表
                # 在 run() 逐条 try 之外——单条畸形冲出 run() 使整批断言以
                # 异常收场。按「未知断言类型」同款结构返回确定性失败（layer
                # 固定 0、type 原值回显），不参与词表查表；error 文案对不可
                # 哈希原值用 repr 并截断防超长（code-review item 05f010301df8）
                type_repr = repr(a_type)
                if len(type_repr) > 80:
                    type_repr = type_repr[:80] + "…"
                results.append(
                    {
                        "type": a_type,
                        "layer": 0,
                        "pass": False,
                        "error": f"未知断言类型: {type_repr}",
                    }
                )
                continue
            handler = getattr(self, f"_assert_{a_type}", None)
            if handler is None:
                results.append(
                    {
                        "type": a_type,
                        "layer": ASSERTION_LAYERS.get(a_type, 0),
                        "pass": False,
                        "error": f"未知断言类型: {a_type}",
                    }
                )
                continue
            resp, ref, ref_error = self._resolve_response(captures, assertion)
            if ref_error is not None:
                # fail-closed：response 字段为 list/dict 等畸形形态（不可哈希）
                # 归一为单条确定性失败，不冲垮整批断言（口径对齐非 dict 条目）
                results.append(
                    {
                        "type": a_type,
                        "layer": ASSERTION_LAYERS.get(a_type, 0),
                        "pass": False,
                        "error": ref_error,
                    }
                )
                continue
            if resp is None:
                # ref 由 _resolve_response 单源解析并随结果返回（缺省回退
                # 口径仅 None/缺字段算缺省，code-review item 929a7e0e68bd，
                # 已在该处执行），此处直接复用不再二次回退，保证错误文案
                # 的捕获名与实际解析语义同源不漂移
                results.append(
                    {
                        "type": a_type,
                        "layer": ASSERTION_LAYERS.get(a_type, 0),
                        "pass": False,
                        "error": f"断言引用的响应 '{ref}' 不存在"
                        f"（response 字段指向命名捕获，缺省=最近一次）",
                    }
                )
                continue
            if not isinstance(resp, dict):
                # fail-closed：捕获本体为字符串/列表等非 dict 形态（mock/
                # 手写 capture 来源，防御假设同 latency_under 对 latency_ms
                # 非数字的预检）会让各 handler 首行 resp.get 抛
                # AttributeError，被 try 兜底包成笼统「断言执行异常」——
                # 预检归一为定向 error（code-review item e56643fb8af0）
                results.append(
                    {
                        "type": a_type,
                        "layer": ASSERTION_LAYERS.get(a_type, 0),
                        "pass": False,
                        "error": (
                            f"断言引用的响应捕获结构非法: 须为 dict，"
                            f"实际 {type(resp).__name__}"
                        ),
                    }
                )
                continue
            try:
                result = await handler(resp, assertion)
                result.setdefault("type", a_type)
                result.setdefault("layer", ASSERTION_LAYERS.get(a_type, 0))
                results.append(result)
            except Exception as e:
                results.append(
                    {
                        "type": a_type,
                        "layer": ASSERTION_LAYERS.get(a_type, 0),
                        "pass": False,
                        "error": f"断言执行异常: {e}",
                    }
                )
        return results

    def _resolve_response(self, captures: dict, assertion: dict) -> tuple[Any, Any, str | None]:
        """断言引用的响应：response 字段指定命名捕获，缺省=最近一次。

        返回 (捕获, ref, error)：error 非 None 时捕获为 None；ref 为含
        缺省回退（仅 None/缺字段算缺省）后的最终捕获名，run() 错误文案
        直接复用避免第二份回退逻辑漂移。非字符串 ref（YAML 场景把
        response 写成序列/映射的畸形形态）对 dict.get 是不可哈希键，
        会抛 TypeError 且本方法在 run() 逐条 try 之外被调用，单条畸形
        断言会冲垮整批——预检归一为定向 error（code-review
        item dd263a2dbc01）。
        """
        ref = assertion.get("response")
        if ref is None:
            # 仅显式缺省（缺字段/显式 null）回落最近一次捕获：`or "_latest"`
            # 会把 0/False/""/[]/{} 等 falsy 值也静默折叠成缺省引用——它们
            # 跳过下方非 str 校验直接读 _latest，畸形配置被当成合法缺省，
            # 断言可能读错捕获且假通过（code-review item 929a7e0e68bd）
            ref = "_latest"
        if not isinstance(ref, str):
            return None, ref, (
                f"断言引用的响应字段非法: response 须为字符串捕获名，"
                f"实际 {type(ref).__name__}"
            )
        return captures.get(ref), ref, None

    # ═══════════════════════════════════════════════════════════════
    # 第1层：存在性/状态（确定性，0误判）
    # ═══════════════════════════════════════════════════════════════

    async def _assert_status_code(self, resp, a: dict) -> dict:
        """断言 HTTP 状态码等于期望值（expected 允许 str/int 表示等价，如 "200"）。"""
        # 定向提示：SSE 捕获（{type: sse, events, duration}）无 status，actual
        # 取 None 后会静默 pass=False 且无 error，judge 须能区分「场景把断言
        # 挂错捕获类型」与真实「状态码不符」（口径对齐 json_path / latency_under
        # 的 SSE 定向归因，code-review item 6f38e20828ab）
        if resp.get("type") == "sse":
            return {
                "type": "status_code",
                "expected": a.get("expected"),
                "actual": None,
                "pass": False,
                "error": (
                    "status_code 断言不支持 SSE 捕获（无 status）；"
                    "状态码断言请引用 http_request 捕获"
                ),
            }

        def _numeric(value: Any) -> Any:
            # 仅做 str/int 表示归一：可解析为整型则按数值比较，否则保持原值严格相等
            try:
                return int(str(value).strip())
            except (TypeError, ValueError):
                return value

        expected = a.get("expected")
        actual = resp.get("status")
        norm_expected = _numeric(expected) if expected is not None else None
        # 非法形态判定提前到 passed 计算之前（口径对齐 sse_event_count 的
        # invalid_min / latency_under 的 limit None 哨兵：配置非法即确定性
        # 失败）。float 形态（如 200.0）经 _numeric 归一失败原值保留，
        # 200 == 200.0 数值相等会判 pass，不先拦截会产生 pass=True 与下方
        # 「期望须为整型」error 并存的自相矛盾证据（code-review item
        # 91f27822d323）；bool 是 int 子类须排除，先例同 sse_event_count
        invalid_expected = not isinstance(norm_expected, int) or isinstance(
            norm_expected, bool
        )
        # actual 同口径预检：非整型非 None 形态（mock/手写 capture 的 bool、
        # 非数字字符串如 "ok"、list/dict 等）经 _numeric 归一失败原值保留，
        # 严格不等恒 False 却仅静默 pass=False 无 error，judge 须能区分
        # 「响应捕获畸形」与真实状态码不符。bool 是 int 子类须显式排除
        # （True==1 数值巧合否则被静默折算判 pass），float 形态（200.0）
        # 拦截口径对齐 expected 侧先例（item 91f27822d323）；可整型化的
        # str（"200"）不受影响，仍走既有 str/int 表示归一正常比较
        # （code-review item b1fbbc4394c0）
        invalid_actual = actual is not None and (
            isinstance(actual, bool) or not isinstance(_numeric(actual), int)
        )
        # fail-closed：expected 缺失时不得借 None==None 蒙混判 pass（验收期
        # 必填表 ASSERTION_REQUIRED_FIELDS 是前置防线，此处兜住运行期自愈/
        # 绕过验收的调用路径），口径对齐 json_path 断言的 fail-closed
        passed = (
            expected is not None
            and not invalid_expected
            and not invalid_actual
            and _numeric(actual) == norm_expected
        )
        result = {
            "type": "status_code",
            "expected": expected,
            "actual": actual,
            "pass": passed,
        }
        if expected is None:
            result["error"] = "断言缺 expected，无法与实际状态码对比（fail-closed）"
        elif invalid_expected:
            # fail-closed：expected 不可整型化（如 "2xx" 通配形态）时原值
            # 参与严格不等比较恒 False 且无 error，judge 须能区分场景配置
            # 错误与产品缺陷（口径对齐 sse_event_count 的 min 非数字定向
            # 归因）
            result["error"] = (
                f"status_code 期望须为整型状态码，不支持通配形态: {expected!r}"
            )
        elif actual is None:
            # 定向归因：非 SSE 的 dict 捕获缺 status 键（mock/手写 capture
            # 形态），actual 取 None 后静默 pass=False 且无 error，judge 须能
            # 区分「响应捕获畸形/断言挂错捕获」与真实状态码不符（口径对齐
            # latency_under 的 actual=None 分支，code-review item d519c708a30d）
            result["error"] = "响应捕获无 status 状态码，无法与期望状态码对比"
        elif invalid_actual:
            # 定向归因：actual 为非整型畸形（bool/非数字字符串等），原值
            # 参与严格不等比较恒 False 且无 error——归因口径对齐上方
            # actual=None 分支与 sse_event_count 的 min 非数字定向归因
            # （code-review item b1fbbc4394c0）
            result["error"] = (
                f"响应捕获 status 非整型，无法与期望状态码对比: {actual!r}"
            )
        return result

    async def _assert_sse_event_count(self, resp, a: dict) -> dict:
        """断言 SSE 窗口内事件数不少于下限（第1层存在性）。"""
        # 定向提示：http_request 捕获（{status, headers, body, json, latency_ms}）
        # 无 events，事件计数挂在普通捕获上会恒按 0 事件失败且无 error，judge
        # 须能区分「场景把断言挂错捕获类型」与真实「事件数不足」（反向形态，
        # 口径对齐 json_path / latency_under 的 SSE 定向归因）
        if resp.get("type") != "sse":
            return {
                "type": "sse_event_count",
                "min": a.get("min", 1),
                "actual": None,
                "pass": False,
                "error": (
                    "sse_event_count 断言不支持 http_request 捕获（无 events）；"
                    "事件计数请引用 sse_connect 捕获"
                ),
            }
        events = resp.get("events")
        # 形态预检：events 非 list（str/dict/int 等）时 len() 会把字符数/键数
        # 当事件数参与 min 比较（可与下限误判 pass 假绿或 actual 失真）、int
        # 形态直接抛 TypeError 被包成笼统「断言执行异常」——mock/手写 capture
        # 来源可能出现，防御假设同 sse_event_matches 的 non_dict 预检
        # （code-review item 5099d56875e6）
        if not isinstance(events, list):
            return {
                "type": "sse_event_count",
                "min": a.get("min", 1),
                "actual": None,
                "pass": False,
                "error": f"events 字段非法: 须为 list，实际 {type(events).__name__}",
            }
        raw_min = a.get("min", 1)
        # fail-closed：min 非数字时不得让 int() 抛 ValueError 被 run() 包成
        # 笼统「断言执行异常」，judge 须能区分场景配置错误与产品缺陷
        # （口径对齐 _assert_latency_under 的 expected 预检）
        # bool 是 int 子类须在 int() 前显式排除（先例
        # verify_contract._positive_int_or_default）：min: true 否则被静默
        # 折算成 1 按正常下限裁决，配置改写无定向归因
        if isinstance(raw_min, bool):
            minimum = None
        else:
            try:
                minimum = int(raw_min)
            except (TypeError, ValueError, OverflowError):
                # ±inf 是 YAML 合法浮点（.inf）但在 int() 边界抛 OverflowError
                # 而非 ValueError，漏收则穿出本函数被 run() 包成笼统「断言执行
                # 异常」、min/events 定向证据一并丢失（code-review item
                # a00dd1bd98f2；OverflowError 同口径见 linux.py 的
                # 4d631e6c6be2 家族收口）
                minimum = None
            else:
                # 非整数值 float（如 2.5）显式拦下：int() 会静默向下截断、
                # 事件数下限被悄悄放宽，凑不足声明下限的响应也会判 pass
                # （假绿方向），而同值字符串形态（"2.5"）走 ValueError 报
                # 「非数字」——同一配置值两种书写形态裁决分叉；整数值
                # float（2.0）放行，int() 对其无截断语义损失（口径对齐
                # _assert_latency_under 的同款防护，code-review item
                # 5a648e6421f1）
                if isinstance(raw_min, float) and minimum != raw_min:
                    minimum = None
        # fail-closed：负数下限对任意事件数（含 0）恒真；0 下限在「actual >=
        # minimum」语义下对任意事件数（含非零）同样恒真——按「0 是合法期望
        # （断言零事件）」写 min=0 的场景将永远通过、恒真假绿。两者均不附
        # error 即静默放行，与本文件对 expected 缺失/未知 mode 的 fail-closed
        # 拦截纪律同口径；「断言零事件」须由相等语义断言承载，不在本下限
        # 词表表达范围内（code-review item 820f6cc34f42）
        invalid_min = minimum is not None and minimum <= 0
        if invalid_min:
            minimum = None
        actual = len(events)
        result = {
            "type": "sse_event_count",
            "min": minimum,
            "actual": actual,
            "pass": minimum is not None and actual >= minimum,
        }
        if minimum is None:
            if invalid_min:
                result["error"] = (
                    f"sse_event_count 的 min 须为正整数（事件数下限；min=0 恒真、"
                    f"零事件断言不支持）: {raw_min!r}"
                )
            elif isinstance(raw_min, float) and math.isfinite(raw_min):
                # 非整数值 float 的定向归因（口径对齐 _assert_latency_under
                # 的 float 分支）：文案点明截断放宽语义，作者可定位书写
                # 形态问题（code-review item 5a648e6421f1）；±inf 非有限值
                # 无截断语义，落「非数字」分支定向归因（a00dd1bd98f2）
                result["error"] = (
                    "sse_event_count 的 min 须为正整数（事件数下限），"
                    f"非整数值浮点会被 int() 截断放宽下限: {raw_min!r}"
                )
            else:
                result["error"] = (
                    f"sse_event_count 的 min 非数字（事件数下限）: {raw_min!r}"
                )
        return result

    # ═══════════════════════════════════════════════════════════════
    # 第3层：内容正确性（确定性，0误判）
    # ═══════════════════════════════════════════════════════════════

    async def _assert_json_path(self, resp, a: dict) -> dict:
        """断言 JSON 子树与期望值相等（path 点路径求值）。"""
        path = a.get("path")
        expected = a.get("expected")
        # mode 提前取定：所有出口（含早期失败分支）统一回显，结果证据形态
        # 与 body_contains / sse_event_matches 对齐（code-review item
        # 3cf9e89cc36a）；只作证据回显，不影响下方 mode 分支与
        # _missing_expected 拦截判定
        mode = a.get("mode", "exact")
        payload = resp.get("json")
        if payload is None:
            if resp.get("type") == "sse":
                # 定向提示：SSE 捕获（{type: sse, events, duration}）无 JSON
                # 载荷属捕获类型不匹配，非「响应体非合法 JSON」，防 judge 误
                # 归因；SSE 事件内容断言应走 sse_event_matches
                return {
                    "type": "json_path",
                    "path": path,
                    "expected": expected,
                    "mode": mode,
                    "actual": None,
                    "pass": False,
                    "error": (
                        "json_path 断言不支持 SSE 捕获（无 JSON 载荷）；"
                        "事件内容断言请改用 sse_event_matches"
                    ),
                }
            # fail-closed：无 JSON 载荷时不得以 actual=None 与 expected=None 蒙混判 pass
            if resp.get("read_truncated"):
                # capture 标注透出：响应体超读入上限被截断置 json=None。截断
                # 必然伴随超大（读入上限 > 解析上限），若先走「超大未解析」
                # 分支会把框架读入截断误归因为响应体积缺陷，故截断分支须
                # 前置（口径对齐 body_contains 的 body_truncated 专项 error，
                # code-review item 1ba4ef49abca）
                return {
                    "type": "json_path",
                    "path": path,
                    "expected": expected,
                    "mode": mode,
                    "actual": None,
                    "pass": False,
                    "error": f"{resp['read_truncated']}，截断致 JSON 不完整，无 JSON 载荷可求值",
                }
            if resp.get("read_deadline_truncated"):
                # capture 标注透出：响应体读取超过步骤 timeout 总时长被截断
                # 置 json=None（已收前缀仍参与解析，前缀 JSON 不完整时解析
                # 失败），兜底「非合法 JSON」文案会把证据不完整误归因为响应
                # 格式缺陷（口径对齐上方 read_truncated 分支，code-review
                # item 6088e9613973）
                return {
                    "type": "json_path",
                    "path": path,
                    "expected": expected,
                    "mode": mode,
                    "actual": None,
                    "pass": False,
                    "error": f"{resp['read_deadline_truncated']}，截断致 JSON 不完整，无 JSON 载荷可求值",
                }
            if resp.get("json_parse_skipped"):
                # capture 标注透出：响应体超解析上限被跳过解析置 json=None，
                # 「非合法 JSON」文案会把体积问题误归因为响应格式缺陷
                return {
                    "type": "json_path",
                    "path": path,
                    "expected": expected,
                    "mode": mode,
                    "actual": None,
                    "pass": False,
                    "error": f"{resp['json_parse_skipped']}，无 JSON 载荷可求值",
                }
            if resp.get("json_parse_failed"):
                # capture 标注透出：响应体 JSON 嵌套过深触发解析器递归上限置
                # json=None，兜底「非合法 JSON」文案会把深度问题误归因为响应
                # 格式缺陷（口径对齐 json_parse_skipped 分支；cli_runner 对同
                # 场景把深度说明并入 json_parse_skipped 单键，api 侧标注独立
                # 成键，断言侧在此补齐定向消费——code-review item b5e0c9ea4cb5）
                return {
                    "type": "json_path",
                    "path": path,
                    "expected": expected,
                    "mode": mode,
                    "actual": None,
                    "pass": False,
                    "error": f"{resp['json_parse_failed']}，无 JSON 载荷可求值",
                }
            return {
                "type": "json_path",
                "path": path,
                "expected": expected,
                "mode": mode,
                "actual": None,
                "pass": False,
                "error": "响应体非合法 JSON（或 JSON 根为 null），无 JSON 载荷可求值",
            }
        # fail-closed：path 缺失/空串时 evaluate_json_path 按缺省语义返回整棵
        # 文档，exact 拿整文档对比且无定向 error（与「未知 mode」「缺少
        # expected」口径不一致，judge 难归因）；非字符串 path 同样不静默
        # str() 归一求值。口径对齐 cli 侧 file_exists 的「缺少 path 字段」
        # （验收期必填表 ASSERTION_REQUIRED_FIELDS 是前置防线，此处兜住
        # 运行期自愈/绕过验收的调用路径）
        if not isinstance(path, str) or not path:
            return {
                "type": "json_path",
                "path": path,
                "expected": expected,
                "mode": mode,
                "actual": None,
                "pass": False,
                "error": "缺少 path 字段",
            }
        try:
            actual = evaluate_json_path(payload, path, missing=_MISSING)
        except ValueError as e:
            # 路径非法可见化：与「未知 mode」口径对齐，避免拼错的 path 沿
            # 另一条路径静默求值、被判为产品缺陷
            return {
                "type": "json_path",
                "path": path,
                "expected": expected,
                "mode": mode,
                "actual": None,
                "pass": False,
                "error": str(e),
            }
        # fail-closed：expected 缺失（None 是 Assertion 的「未设置」哨兵，
        # 非显式 null）时 exact 与 None 判等、contains 以 "None" 子串、
        # regex 以字面 None 为模式参与匹配，配置缺失被静默当作合法期望；
        # 空串 expected 加 contains/regex 同样假绿（空串 contains 恒真、
        # regex 恒匹配），与 body_contains / sse_event_matches 同口径拦截
        # （exact 空串是合法期望，不在拦截之列；拦截谓词统一走
        # _missing_expected，四处调用点口径单一来源）
        if _missing_expected(expected, mode):
            return {
                "type": "json_path",
                "path": path,
                "expected": expected,
                "mode": mode,
                "actual": None,
                "pass": False,
                "error": "缺少 expected 字段",
            }
        path_missing = actual is _MISSING
        if path_missing:
            # 哨兵仅用于内部判定，不外泄到结果（actual 归一为 None）
            actual = None
        passed = False
        error = None
        if mode not in ("exact", "contains", "regex"):
            # 配置错误可见化：与 run() 入口「未知断言类型」口径对齐，
            # 避免拼写错的 mode 静默按失败处理、被误归因为产品缺陷
            error = f"未知 mode: {mode}"
        elif path_missing:
            # 0 误判：expected=null 时「路径不存在」≠「显式 null」，fail-closed。
            # 路径缺失对任何内容比对 mode 都显式报错（与 exact 分支口径统一，
            # 供 judge 区分「路径缺失——多为产品/场景缺陷」与「内容不符」）；
            # 否则 contains/regex 会把缺失归一为空串静默失败，expected 可
            # 匹配空串时甚至假阳性通过
            passed = False
            error = (
                f"路径 {path!r} 在 JSON 载荷中不存在（区别于显式 null；前缀"
                f"某中段键为显式 null 时同样按此归因），无法与 expected 对比"
            )
        elif mode == "exact":
            # 类型一致性守卫：bool 与非 bool 跨类型判不等（True==1、
            # True==1.0 的 Python 数值巧合是 JSON 类型语义下的假阳性
            # 通道，口径对齐 _assert_status_code 的 invalid_actual/
            # invalid_expected 与 sse_event_count/latency_under 的 bool
            # 前置排除）；同为数值（int/float 均非 bool）保持既有 ==
            # 语义（1 与 1.0 相等属 JSON 数值语义内的合理宽松，不额外
            # 收紧）；其余类型（str/null/list/dict）维持 ==。该拦截在
            # 嵌套容器内部同样成立（bool 是 int 子类，True == 1 沿 ==
            # 递归成立、顶层守卫拦不到），exact 比较统一走递归严格
            # 相等单源 _json_exact_equal（code-review item 8036772a1adf）
            passed = _json_exact_equal(actual, expected)
        elif mode == "contains":
            # actual 不作 None 预折叠：路径命中显式 null 时经
            # _json_path_match_text 归一为 "null"，与证据侧 shown_actual 的
            # JSON 渲染形态一致（匹配文本 = judge 看到的证据文本）；预折叠
            # 为空串会使按证据形态写的 "null" 子串期望恒假失败（code-review
            # item 55578b4c7e08）。左侧 expected 一并归一（数值/布尔形态不抛
            # TypeError，与 sse_event_matches 口径对齐）；容器节点经
            # _json_path_match_text 按 json.dumps 序列化参与匹配，与本函数
            # 下方证据侧 shown_actual 同形（匹配文本 = judge 看到的证据文本）
            passed = _json_path_match_text(expected) in _json_path_match_text(actual)
        else:  # regex
            # regex 库缺失（stdlib re 回退无超时上界）时嵌套量词病态正则
            # 定向拒绝，口径对齐 scenarios / cli_assertions 的回退兜底
            # （code-review item 3605c276c232，详见 helper docstring）
            guard = _stdlib_fallback_regex_reject(expected)
            if guard is not None:
                pattern, regex_error = None, guard
            else:
                pattern, regex_error = _compile_regex(str(expected))
            if pattern is not None:
                try:
                    # 匹配文本不预折叠显式 null（口径对齐上方 contains 分支，
                    # code-review item 55578b4c7e08）
                    passed = bool(pattern.search(_json_path_match_text(actual)))
                except re.error as e:
                    # 匹配执行期定向归因（code-review item 65e8c9d6f908）：
                    # TimeoutRegex.search 超时/regex 库判定非法沿
                    # TimeoutRegexError（re.error 子类）抛出，不捕获会逃到
                    # run() 兜底被替换成笼统「断言执行异常」，已算出的
                    # path/mode/actual 等证据字段一并丢失（口径对齐 web 侧
                    # _assert_text_match 的 except re.error）；异常文案已
                    # 自含超时预算与匹配面体量，直接透传
                    error = str(e)
            else:
                # 非法正则显式报错：与「内容确实不匹配」可区分，judge
                # 不把场景配置错误误归因为产品缺陷
                error = regex_error
        # 结果体积界：actual 指向大 JSON 子树（path 命中容器节点）时原样
        # 塞进结果 dict 会让报告体积失控，超长截断为 200 字符 snippet（口径
        # 对齐 body_contains 的 actual_snippet 上限；dashboard/judge 侧仅作
        # 证据展示，渲染本就走 JSON.stringify）；pass 判定已在上方完成，
        # 截断不影响结论
        shown_actual = actual
        if isinstance(shown_actual, str):
            shown_actual = shown_actual[:200]
        elif isinstance(shown_actual, (dict, list)):
            # 不可序列化容器（mock/手写 capture 携带 set/datetime 等对象）回落
            # str()，回落形态与上方 _json_path_match_text 单源同款（code-review
            # item 0274976fd784）：此处 TypeError 穿出会被 run() 兜底替换成笼统
            # 「断言执行异常」，已算出的 pass 裁决与定向 error 一并丢失——证据
            # 侧不得比匹配侧少这层防御
            try:
                shown_actual = json.dumps(shown_actual, ensure_ascii=False)
            except (TypeError, ValueError):
                shown_actual = str(shown_actual)
            shown_actual = shown_actual[:200]
        elif not isinstance(shown_actual, (int, float, bool)) and shown_actual is not None:
            # 其余非 JSON 标量类型先 str() 归一，保证 result["actual"] 恒为
            # 可序列化形态（下游引擎证据序列化不再二次失败）
            shown_actual = str(shown_actual)[:200]
        result = {
            "type": "json_path",
            "path": path,
            "expected": expected,
            "mode": mode,
            "actual": shown_actual,
            "pass": passed,
        }
        if error is not None:
            result["error"] = error
        return result

    async def _assert_response_header(self, resp, a: dict) -> dict:
        """断言响应头存在且匹配（header 名大小写不敏感）。"""
        header = a.get("header", "")
        expected = a.get("expected")
        mode = a.get("mode", "exact")
        # fail-closed：header 缺失/空串（非字符串同样不静默 str() 归一）时
        # 下方大小写不敏感匹配必然 miss，最终落到「响应头 '' 不存在」——
        # 场景配置缺字段被误导为「产品没返回该头」，judge 会误归因为产品
        # 缺陷。口径对齐 json_path 的 path 预检（验收期必填表
        # ASSERTION_REQUIRED_FIELDS 是前置防线，此处兜住运行期自愈/绕过
        # 验收的调用路径）
        if not isinstance(header, str) or not header:
            return {
                "type": "response_header",
                "header": header,
                "expected": expected,
                "mode": mode,
                "actual": None,
                "pass": False,
                "error": "缺少 header 字段",
            }
        if resp.get("type") == "sse":
            return {
                "type": "response_header",
                "header": header,
                "expected": expected,
                "mode": mode,
                "actual": None,
                "pass": False,
                "error": (
                    "response_header 断言不支持 SSE 捕获（无 headers）；"
                    "响应头断言请引用 http_request 捕获"
                ),
            }
        raw_headers = resp.get("headers")
        # fail-closed：headers 非 dict 形态（mock/手写 capture 来源的 list/str
        # 等）会让下方 .items() 抛 AttributeError，被 run() 兜底包成笼统
        # 「断言执行异常」，judge 无法区分场景捕获畸形与产品行为——定向
        # 归因口径对齐 _assert_sse_event_matches 对 events 非 dict 的预检；
        # None = 无 headers（不算畸形），保持下方 or {} 的既有行为
        if raw_headers is not None and not isinstance(raw_headers, dict):
            return {
                "type": "response_header",
                "header": header,
                "expected": expected,
                "mode": mode,
                "actual": None,
                "pass": False,
                "error": (
                    f"响应捕获 headers 字段非法: 须为 dict 键值映射，"
                    f"实际 {type(raw_headers).__name__}，capture 结构非法"
                ),
            }
        # fail-closed：headers 键为非字符串形态（mock/手写 capture 的 int 等
        # 键）会让下方 k.lower() 抛 AttributeError，被 run() 兜底包成笼统
        # 「断言执行异常」且异常归因名与真实故障（capture 畸形）错位——
        # 定向归因口径对齐上方 headers 非 dict 预检
        # （code-review item ebd8c63b5b9e）
        if raw_headers and not all(isinstance(k, str) for k in raw_headers):
            return {
                "type": "response_header",
                "header": header,
                "expected": expected,
                "mode": mode,
                "actual": None,
                "pass": False,
                "error": (
                    "响应捕获 headers 含非字符串键，无法比对（capture 结构非法）"
                ),
            }
        actual = None
        found = False
        for k, v in (raw_headers or {}).items():
            if k.lower() == str(header).lower():
                actual = v
                found = True
                break
        passed = False
        error = None
        if mode not in ("exact", "contains", "regex"):
            # 配置错误可见化：与 run() 入口「未知断言类型」口径对齐
            error = f"未知 mode: {mode}"
        elif _missing_expected(expected, mode):
            # fail-closed：缺 expected 时 contains 空串恒真、regex 空串恒匹配，
            # 只要头存在即假通过（exact 与空串比较则是确定性伪失败且不附
            # error，judge 会把配置缺失误归因为产品缺陷）；口径对齐
            # body_contains / sse_event_matches（exact 空串是合法期望——
            # 断言头为空值，不在拦截之列）
            error = "缺少 expected 字段"
        elif actual is not None:
            if mode == "exact":
                # expected 归一复用 _json_path_match_text：bool/None 按 JSON 文本
                # 形态 'true'/'false'/'null' 参与匹配（e1dd4e9b1068 固化原则），
                # 防 str(True)='True' 对 JSON 字面证据确定性失配
                passed = str(actual).strip() == _json_path_match_text(expected).strip()
            elif mode == "contains":
                # expected 归一口径同上（数值形态不抛 TypeError）
                passed = _json_path_match_text(expected) in str(actual)
            elif mode == "regex":
                # regex 库缺失（stdlib re 回退无超时上界）时嵌套量词病态
                # 正则定向拒绝，口径对齐 scenarios / cli_assertions 的回退
                # 兜底（code-review item 3605c276c232，详见 helper docstring）
                guard = _stdlib_fallback_regex_reject(expected)
                if guard is not None:
                    pattern, regex_error = None, guard
                else:
                    pattern, regex_error = _compile_regex(str(expected))
                if pattern is not None:
                    try:
                        passed = bool(pattern.search(str(actual)))
                    except re.error as e:
                        # 匹配执行期定向归因（口径对齐 json_path 的同款捕获，
                        # code-review item 65e8c9d6f908）：超时/regex 库判定
                        # 非法沿 TimeoutRegexError 抛出，不捕获会逃到 run()
                        # 兜底丢掉 header/mode/actual 证据字段
                        error = str(e)
                else:
                    error = regex_error
        elif found:
            # 头存在但值为显式 null（手写 capture / 异常 mock 形态
            # headers={'X': None}）≠「头缺失」：共用「不存在」文案会把结构
            # 性脏值误导为产品未返回该头，judge 误归因；口径对齐 json_path
            # 缺失分支的「区别于显式 null」定向报错（不按空串归一参与比较，
            # 否则 exact+空期望会把 null 头假绿）
            error = f"响应头 '{header}' 存在但值为 null"
        else:
            # 头不存在与值不匹配区分归因（与 json_path 缺失分支口径对齐），
            # judge 无须从 actual=None 自行推断
            error = f"响应头 '{header}' 不存在"
        result = {
            "type": "response_header",
            "header": header,
            "expected": expected,
            "mode": mode,
            "actual": actual,
            "pass": passed,
        }
        if error is not None:
            result["error"] = error
        return result

    async def _assert_body_contains(self, resp, a: dict) -> dict:
        """断言响应体包含期望文本。"""
        # fail-closed：缺 expected 时 contains 空串恒真、regex 空串恒匹配，
        # mode 缺省 contains 下会假绿；口径对齐 _assert_sse_event_matches
        # （exact 空串是合法期望——断言响应体为空，不在拦截之列）
        expected = a.get("expected")
        mode = a.get("mode", "contains")
        if _missing_expected(expected, mode):
            return {
                "type": "body_contains",
                "expected": expected,
                "mode": mode,
                "pass": False,
                "actual_snippet": "",
                "error": "缺少 expected 字段",
            }
        # 定向归因：SSE 捕获（{type: sse, events, duration}）无 body，经下方
        # 缺失归一得空串后会按「响应体不包含期望文本」失败
        # （actual_snippet 为空），judge 无法看出是捕获类型不匹配；口径对齐
        # json_path / json_schema 的 SSE 分流，防误归因为产品缺陷
        if resp.get("type") == "sse":
            return {
                "type": "body_contains",
                "expected": expected,
                "mode": mode,
                "pass": False,
                "actual_snippet": "",
                "error": (
                    "body_contains 断言不支持 SSE 捕获（无响应体）；"
                    "事件内容断言请改用 sse_event_matches"
                ),
            }
        # 以 is not None 判空：or 会把 0/False 等 falsy 合法值折叠为 ""
        # （口径对齐 _assert_json_path contains 分支与 _assert_sse_event_matches）
        body = resp.get("body")
        if body is None:
            body = ""
        passed = False
        error = None
        if mode not in ("exact", "contains", "regex"):
            # 配置错误可见化：与 run() 入口「未知断言类型」口径对齐
            error = f"未知 mode: {mode}"
        elif mode == "exact":
            passed = str(body).strip() == _json_path_match_text(expected).strip()
        elif mode == "contains":
            # expected 归一复用 _json_path_match_text（数值/布尔形态不抛
            # TypeError，与 sse_event_matches 口径对齐）：bool/None 按 JSON
            # 文本形态参与匹配，防 str(True)='True' 恒失配
            # （e1dd4e9b1068 固化原则）
            passed = _json_path_match_text(expected) in str(body)
        elif mode == "regex":
            # regex 库缺失（stdlib re 回退无超时上界）时嵌套量词病态正则
            # 定向拒绝，口径对齐 scenarios / cli_assertions 的回退兜底
            # （code-review item 3605c276c232，详见 helper docstring）
            guard = _stdlib_fallback_regex_reject(expected)
            if guard is not None:
                pattern, regex_error = None, guard
            else:
                pattern, regex_error = _compile_regex(str(expected))
            if pattern is not None:
                try:
                    passed = bool(pattern.search(str(body)))
                except re.error as e:
                    # 匹配执行期定向归因（口径对齐 json_path 的同款捕获，
                    # code-review item 65e8c9d6f908）：超时/regex 库判定
                    # 非法沿 TimeoutRegexError 抛出，不捕获会逃到 run()
                    # 兜底丢掉 expected/mode/actual_snippet 证据字段
                    error = str(e)
            else:
                error = regex_error
        result = {
            "type": "body_contains",
            "expected": expected,
            "mode": mode,
            "pass": passed,
            "actual_snippet": str(body)[:200] if not passed and body else "",
            # 透出截断标记：body 证据在 capture 侧已按 64KB 截断（_truncate），
            # 截断点之后的期望文本匹配不到会产生假失败（json 侧已以「先解析
            # 后截断」修复同类问题，body 断言只能以标记提示兜底），judge 须
            # 能区分「内容不匹配」与「证据不完整」
            "body_truncated": bool(resp.get("truncated")),
            # 透出读取超时截断标记（code-review item 6088e9613973）：读取
            # 超过步骤 timeout 时仅已收前缀参与匹配，且前缀 <64KB 时上方
            # body_truncated 不置位，期望文本位于截断点之后将无任何提示
            "read_deadline_truncated": bool(resp.get("read_deadline_truncated")),
        }
        if error is not None:
            result["error"] = error
        elif not passed and result["body_truncated"]:
            result["error"] = (
                "响应体超过 64KB 已截断，仅前 64KB 参与匹配，"
                "期望文本可能位于截断点之后；本失败不能单独作为产品缺陷证据"
            )
        elif not passed and result["read_deadline_truncated"]:
            result["error"] = (
                "响应体读取超过步骤 timeout 总时长已截断，仅保留已收前缀参与匹配，"
                "期望文本可能位于截断点之后；本失败不能单独作为产品缺陷证据"
            )
        return result

    async def _assert_json_schema(self, resp, a: dict) -> dict:
        """断言响应体 JSON 符合 schema（jsonschema 库；验收期已查依赖）。"""
        if not json_schema_available():
            return {
                "type": "json_schema",
                "pass": False,
                "error": "json_schema 断言需要 jsonschema 库（验收期已打回，此处不应到达）",
            }
        import jsonschema

        schema = a.get("schema")
        if not isinstance(schema, dict):
            # schema 缺失/非 dict 预检：jsonschema.validate 对非 dict schema
            # 抛 SchemaError 而非 ValidationError，不预检会被 run() 包成笼统
            # 「断言执行异常」，judge 无法区分「响应不合 schema」与「场景
            # schema 本身写错」
            return {
                "type": "json_schema",
                "pass": False,
                "error": (
                    f"schema 非法: 须为 JSON Schema 对象（dict），"
                    f"实际 {type(schema).__name__}"
                ),
            }
        payload = resp.get("json")
        if payload is None:
            if resp.get("type") == "sse":
                # 定向提示：SSE 捕获（{type: sse, events, duration}）无 JSON
                # 载荷属捕获类型不匹配，非「响应体非合法 JSON」（口径对齐
                # json_path 的 SSE 分流），防 judge 误归因
                error = (
                    "json_schema 断言不支持 SSE 捕获（无 JSON 载荷）；"
                    "事件内容断言请改用 sse_event_matches"
                )
            elif resp.get("read_truncated"):
                # capture 标注透出：响应体超读入上限被截断置 json=None（截断
                # 分支前置口径对齐 _assert_json_path，code-review item
                # 1ba4ef49abca）
                error = f"{resp['read_truncated']}，截断致 JSON 不完整，无法做 schema 校验"
            elif resp.get("read_deadline_truncated"):
                # capture 标注透出：响应体读取超过步骤 timeout 总时长被截断
                # 置 json=None（已收前缀仍参与解析，前缀 JSON 不完整时解析
                # 失败），非「响应体非合法 JSON」（口径对齐上方
                # read_truncated 分支与 json_path 的同款消费，code-review
                # item 6088e9613973）
                error = f"{resp['read_deadline_truncated']}，截断致 JSON 不完整，无法做 schema 校验"
            elif resp.get("json_parse_skipped"):
                # capture 标注透出：响应体超解析上限被跳过解析置 json=None，
                # 非「响应体非合法 JSON」
                error = f"{resp['json_parse_skipped']}，无法做 schema 校验"
            elif resp.get("json_parse_failed"):
                # capture 标注透出：响应体 JSON 嵌套过深触发解析器递归上限置
                # json=None，非「响应体非合法 JSON」（口径对齐上方
                # json_parse_skipped 分支与 json_path 的同款消费，
                # code-review item b5e0c9ea4cb5）
                error = f"{resp['json_parse_failed']}，无法做 schema 校验"
            else:
                error = "响应体非合法 JSON，无法做 schema 校验"
            return {
                "type": "json_schema",
                "pass": False,
                "error": error,
            }
        risky = _find_risky_schema_pattern(schema)
        if risky is not None:
            # validate 前定向拦截：schema 的 pattern 正则由 jsonschema 内部用
            # stdlib re 无超时执行，嵌套量词形态对最长 1MB 响应体可指数回溯、
            # 挂起整个验证事件循环（口径对齐 regex_safety 对场景自有正则的
            # 防护纪律；code-review item 0e57ece6909c）
            return {
                "type": "json_schema",
                "pass": False,
                "error": (
                    "schema 非法: pattern 存在嵌套量词高危形态"
                    f"（灾难性回溯）: {risky!r}"
                ),
            }
        try:
            # 校验放线程 + 墙上时钟上限（兜底）：预检只拦结构典型的嵌套量词
            # 形态，重叠分支等不典型病态 schema 仍可能长时间回溯；to_thread +
            # wait_for 封顶阻塞窗口，超时后校验线程仍会跑完但事件循环不再被
            # 阻塞（code-review item 0e57ece6909c）
            await asyncio.wait_for(
                asyncio.to_thread(jsonschema.validate, payload, schema),
                timeout=_JSON_SCHEMA_VALIDATE_TIMEOUT_SECONDS,
            )
            return {"type": "json_schema", "pass": True}
        except asyncio.TimeoutError:
            return {
                "type": "json_schema",
                "pass": False,
                "error": (
                    "schema 校验超时（>"
                    f"{_JSON_SCHEMA_VALIDATE_TIMEOUT_SECONDS}s，疑似 schema "
                    "pattern 灾难性回溯），已中止以保住验证事件循环"
                ),
            }
        except jsonschema.ValidationError as e:
            return {
                "type": "json_schema",
                "pass": False,
                "error": f"schema 校验失败: {e.message}（{e.json_path}）",
            }
        except jsonschema.SchemaError as e:
            # 运行期兜底（自愈/绕过验收的调用路径）补全：schema 本身写错
            # 属场景缺陷，与「响应不合 schema」须可区分
            return {
                "type": "json_schema",
                "pass": False,
                "error": f"schema 非法: {e.message}",
            }
        except Exception as e:
            # 终极兜底：schema 含不可解析 $ref 等校验器异常（具体类型随
            # jsonschema 版本而异，如 RefResolutionError）也不得漏成笼统
            # 「断言执行异常」，与上方 SchemaError 分支同口径归一
            return {
                "type": "json_schema",
                "pass": False,
                "error": f"schema 非法或校验器异常: {e}",
            }

    async def _assert_sse_event_matches(self, resp, a: dict) -> dict:
        """断言 SSE 窗口内存在与期望匹配的事件（data 字段）。"""
        # 定向提示：http_request 捕获（{status, headers, body, json, latency_ms}）
        # 无 events，直接落下方形态预检的「events 字段非法: 须为 list，实际
        # NoneType」，judge 无法区分「断言挂错捕获类型」与 capture 结构畸形；
        # 口径对齐 _assert_sse_event_count 的反向分支（code-review item
        # 53f408ed7954）
        if resp.get("type") != "sse":
            return {
                "type": "sse_event_matches",
                "expected": a.get("expected"),
                "mode": a.get("mode", "contains"),
                "actual_hits": [],
                "hit_count": 0,
                "pass": False,
                "error": (
                    "sse_event_matches 断言不支持 http_request 捕获（无 events）；"
                    "事件内容断言请引用 sse_connect 捕获"
                ),
            }
        raw_events = resp.get("events")
        # 形态预检：events 为 None/int/float/bool 等非 list 形态时 enumerate
        # 直接抛 TypeError 被包成笼统「断言执行异常」（mock/手写 capture 来源
        # 可能出现），judge 须能区分 capture 结构非法与真实无匹配——文案口径
        # 对齐 _assert_sse_event_count 的同款预检（code-review item
        # 017d2fc42cec）；dict/str 可迭代形态由下方 non_dict 扫描兜住。不得
        # 用 `or []` 预折叠：None/""/0/False 等 falsy 垃圾会被静默折成空事件
        # 表、按「零事件无匹配」误归因为事件内容不匹配，与本函数下方及
        # sse_event_count 对同字段的「events 字段非法」定向归因漂移
        # （code-review item 855c6f81d3f6）
        if not isinstance(raw_events, list):
            return {
                "type": "sse_event_matches",
                "expected": a.get("expected"),
                "mode": a.get("mode", "contains"),
                "actual_hits": [],
                "hit_count": 0,
                "pass": False,
                "error": f"events 字段非法: 须为 list，实际 {type(raw_events).__name__}",
            }
        # 配置错误可见化：events 含非 dict 元素时不再让 dict() 抛 TypeError
        # 被包成笼统「断言执行异常」（capture 由 mock/手写来源构造时可能出
        # 现），与本文件其余断言的定向归因口径对齐
        non_dict = [i for i, e in enumerate(raw_events) if not isinstance(e, dict)]
        if non_dict:
            return {
                "type": "sse_event_matches",
                "expected": a.get("expected"),
                "mode": a.get("mode", "contains"),
                "actual_hits": [],
                "hit_count": 0,
                "pass": False,
                "error": (
                    f"events 含非 dict 元素（第 {non_dict[0]} 个为 "
                    f"{type(raw_events[non_dict[0]]).__name__}，"
                    f"共 {len(non_dict)} 个），capture 结构非法"
                ),
            }
        events = [dict(e) for e in raw_events]
        expected = a.get("expected")
        mode = a.get("mode", "contains")
        # fail-closed：缺 expected（None 哨兵，与本文件 _assert_json_path 口径
        # 一致）时一律显式失败——contains 空串恒真、regex 空串恒匹配、exact
        # 空串会误命中窗口内的空/纯空白 data 事件（keep-alive 常见形态）；与
        # web 侧 text_match 缺参显式失败口径一致（显式设置的空串 exact 期望
        # 仍照常放行）（code-review item d6f5b0adcfc6）
        if _missing_expected(expected, mode):
            return {
                "type": "sse_event_matches",
                "expected": expected,
                "mode": mode,
                "actual_hits": [],
                "hit_count": 0,
                "pass": False,
                "error": "缺少 expected 字段",
            }
        # 配置错误可见化：与 run() 入口「未知断言类型」口径对齐（未知 mode 不再静默）
        error = None if mode in ("exact", "contains", "regex") else f"未知 mode: {mode}"
        # 非法正则进匹配前预检（口径对齐 web 侧 _assert_text_match）：逐事件
        # 静默吞 re.error 会与「无事件匹配」混淆、误归因为产品缺陷
        pattern = None
        if mode == "regex" and error is None:
            # regex 库缺失（stdlib re 回退无超时上界）时嵌套量词病态正则
            # 定向拒绝，口径对齐 scenarios / cli_assertions 的回退兜底
            # （code-review item 3605c276c232，详见 helper docstring）
            guard = _stdlib_fallback_regex_reject(expected)
            if guard is not None:
                error = guard
            else:
                pattern, regex_error = _compile_regex(str(expected))
                if pattern is None:
                    error = regex_error
        hits = []
        for ev in events:
            # 以 is not None 判空：or 会把 0/False 等 falsy 合法值折叠为 ""，
            # 导致 contains "0" 对 data=0 的事件漏匹配（口径对齐 _assert_json_path
            # contains 分支）
            data = str(v) if (v := ev.get("data")) is not None else ""
            if mode == "exact":
                # expected 归一复用 _json_path_match_text（e1dd4e9b1068 固化
                # 原则）：bool 期望按 JSON 文本形态 'true'/'false' 匹配，
                # 防 str(True)='True' 对 SSE JSON 字面 data 确定性失配
                matched = data.strip() == _json_path_match_text(expected).strip()
            elif mode == "contains":
                # expected 归一口径同上
                matched = _json_path_match_text(expected) in data
            elif mode == "regex":
                try:
                    matched = pattern is not None and bool(pattern.search(data))
                except re.error as e:
                    # 匹配执行期定向归因（口径对齐本文件其余 regex 分支的
                    # 同款捕获，code-review item 65e8c9d6f908）：逐事件
                    # search 的超时/regex 库判定非法沿 TimeoutRegexError
                    # 抛出，不捕获会逃到 run() 兜底丢掉 expected/mode/
                    # actual_hits 证据；以定向失败提前收口（error 不与
                    # pass=True 并存），已收集命中随结果透出
                    return {
                        "type": "sse_event_matches",
                        "expected": expected,
                        "mode": mode,
                        "actual_hits": hits[:5],
                        "hit_count": len(hits),
                        "pass": False,
                        "error": str(e),
                    }
            else:
                matched = False
            if matched:
                # 证据体积界：命中判定已在上方用完整 data 完成，截断仅作用于
                # 证据回显——单事件 data 经 capture 侧截断上限 64KB、最多 5 条
                # 命中，原样透传最坏约 320KB 随 run 结果/报告膨胀；口径对齐
                # json_path 的 shown_actual 与 body_contains 的 actual_snippet
                # 200 字符 snippet 上限（code-review item dc45007e97a8）
                hits.append(data[:200])
        result = {
            "type": "sse_event_matches",
            "expected": expected,
            "mode": mode,
            "actual_hits": hits[:5],
            "hit_count": len(hits),
            "pass": len(hits) > 0,
        }
        # capture 截断标注透出（口径对齐 body_contains 的 body_truncated 专项
        # error）：事件数触顶/单事件 data 超 64KB 后证据不完整，期望内容可能
        # 位于截断点之后，judge 须能区分「事件内容不匹配」与「证据不完整」
        evidence_truncated = bool(resp.get("truncated") or resp.get("data_truncated"))
        if error is not None:
            result["error"] = error
        elif not result["pass"] and evidence_truncated:
            result["error"] = (
                "SSE 事件证据不完整（事件数触顶或单事件 data 超 64KB 已截断），"
                "期望内容可能位于截断点之后；本失败不能单独作为产品缺陷证据"
            )
        return result

    # ═══════════════════════════════════════════════════════════════
    # 第4层：启发式阈值（失败=warning，需上下文判定）
    # ═══════════════════════════════════════════════════════════════

    async def _assert_latency_under(self, resp, a: dict) -> dict:
        """断言响应延迟低于毫秒上限（启发式，慢环境不判产品缺陷）。

        latency_ms 口径＝请求发起到响应体全部下载完成（含建连与传输时长，
        非纯服务器处理延迟，见 api_runner http_request 计时点注释），expected
        上限应按该口径设定，大响应体端点勿按服务器延迟语义设过紧上限。
        """
        expected = a.get("expected")
        actual = resp.get("latency_ms")
        # fail-closed：expected 缺失或非数字时不得让 int() 抛 TypeError 被
        # run() 包成笼统「断言执行异常」，judge 须能区分场景配置错误与产品
        # 缺陷（口径对齐 status_code 的 expected 校验）
        # bool 是 int 子类须在 int() 前显式排除（同 actual_numeric 对 bool
        # 的排除口径、先例 verify_contract._positive_int_or_default）：
        # expected: true 否则被静默折算成 1 按「<1ms」裁决
        if isinstance(expected, bool):
            limit = None
        else:
            try:
                limit = int(expected)
            except (TypeError, ValueError, OverflowError):
                # ±inf 是 YAML 合法浮点（.inf）但在 int() 边界抛 OverflowError
                # 而非 ValueError，漏收则穿出本函数被 run() 包成笼统「断言执行
                # 异常」、expected/actual 定向证据一并丢失（code-review item
                # 00e95c01b3f9；OverflowError 同口径见 linux.py 的
                # 4d631e6c6be2 家族收口）
                limit = None
            else:
                # 非整数值 float（如 100.5）显式拦下：int() 会静默向下截断、
                # 实际生效上限被悄悄放宽，而同值字符串形态（"100.5"）走
                # ValueError 报「非数字」——同一配置值两种书写形态裁决分叉；
                # 整数值 float（100.0）放行，int() 对其无截断语义损失
                # （code-review item b043b129be2c）
                if isinstance(expected, float) and limit != expected:
                    limit = None
        # fail-closed：非正上限（<=0）对任意非负延迟恒假（负上限恒假、0 上限
        # 对 latency_ms >= 0 恒假），静默 pass=False 且无定向归因会逼 judge 从
        # expected 自行推断是场景配置错误；口径对齐 sse_event_count 的负/零
        # min 拦截（code-review item 2b1741d66255）
        non_positive_limit = limit is not None and limit <= 0
        if non_positive_limit:
            limit = None
        # fail-closed：actual（resp.get("latency_ms")）为字符串等非数字时
        # actual < limit 抛 TypeError 被 run() 包成笼统「断言执行异常」，
        # 恰好是本文件处处避免的误归因形态（mock/手写 capture 可能出现，
        # 防御假设同 sse_event_matches 对 events 非 dict 的预检）；bool 是
        # int 子类须一并排除
        actual_numeric = isinstance(actual, (int, float)) and not isinstance(
            actual, bool
        )
        passed = limit is not None and actual_numeric and actual < limit
        result = {
            "type": "latency_under",
            "expected": expected,
            "actual": actual,
            "pass": passed,
        }
        if expected is None:
            result["error"] = (
                "latency_under 缺少数字型 expected，无法与延迟上限对比（fail-closed）"
            )
        elif limit is None:
            if non_positive_limit:
                result["error"] = (
                    f"latency_under 的 expected 须为正整数毫秒（延迟上限）: {expected!r}"
                )
            elif isinstance(expected, float) and math.isfinite(expected):
                # 非整数值 float 的定向归因（口径对照下方「非数字」分支的
                # fail-closed 结构）：文案点明截断放宽语义，作者可定位书写形态
                # 问题（code-review item b043b129be2c）；±inf 非有限值无截断
                # 语义，落「非数字」分支定向归因（00e95c01b3f9）
                result["error"] = (
                    "latency_under 的 expected 须为整数毫秒（延迟上限），"
                    f"非整数值浮点会被 int() 截断放宽上限: {expected!r}"
                )
            else:
                result["error"] = (
                    f"latency_under 的 expected 非数字（毫秒），无法与延迟上限对比: {expected!r}"
                )
        elif actual is None:
            # 无载荷定向归因：SSE 捕获（{type: sse, events, duration}）无
            # latency_ms 采样，静默 pass=False 会逼 judge 自行推断捕获类型
            # 不匹配（口径对齐 json_path 的 SSE 定向提示）
            if resp.get("type") == "sse":
                result["error"] = "latency_under 断言不支持 SSE 捕获（无 latency_ms 延迟采样）"
            else:
                result["error"] = "响应捕获无 latency_ms 延迟采样，无法与延迟上限对比"
        elif not actual_numeric:
            # 定向归因：捕获到的 latency_ms 非数字（与 expected 非数字分支
            # 同结构），judge 须能区分「响应捕获字段畸形」与真实延迟表现
            result["error"] = (
                f"响应捕获 latency_ms 非数字（毫秒），无法与延迟上限对比: {actual!r}"
            )
        return result
