"""scenario_semantics.py — 场景修复语义保持证明器（add-arbiter-blacklist-disposition 2.1）。

Arbiter 救回工具箱 T1（场景鲁棒性修复）的机械门：对修复前后的场景集做
**确定性 diff 三分类**（tighten/relax/neutral），净放宽且未获准正当性码即拒绝。
拒绝 LLM 复核方案（design D2）：机械门必须可复现、可测试、防模型漂移——
不可复现即不可守卫。

判定规则表（spec arbiter-blacklist-disposition「B4 验证契约放宽」机械判别）：

- 期望语义比较：exact/contains → regex = relax（除非该断言附正当性码）；
  exact → contains = relax；contains → exact、regex → exact/contains = tighten
  （期望值同步漂移时须新期望仍锚定旧期望，否则按 relax——自证变体）；
  regex → regex 以**固定样本语料覆盖面**为代理判定收窄/扩大/改写。
- 删除断言 / 删除场景 = relax（正当性码可豁免——机械闭合不区分豁免语义，
  语义把关由 prompt 禁项段与人工兜底承载）。
- 选择器作用域化（骨架包含旧骨架的锚定范围收紧；退化骨架——纯引号字面
  量剥除后仅剩括号残片、无锚定 token——不作包含判定，径按 relax）、
  等待时序调整、文案注记（引号字面变体）、端口/宿主重绑定、query 参数
  变更（剥 query 设计豁免）= neutral。
- 输入/请求载荷改写 = relax：type/select 步骤的 value（键入/选择内容）、
  mock_api 步骤的 value（被拦截接口的模拟响应体）、seed 步骤的 value
  （localStorage 预置载荷——写入后整页重载的预置状态本体）、dialog 步骤
  的 value（accept/dismiss 对话框处理意图）与 http_request 步骤的 body
  （请求体）在成对步骤上改写未经证明收紧即拒——载荷本体是步骤对生产端
  作用面的承载（body 同时入 _step_text 采集面，破坏性形态识别与生产端点
  判定随之可见）。
- 断言语义定位字段（json_path/selector/url）与核验面参数字段（text/count/
  threshold/negate/path/stream/attribute/header）变更 = 断言换靶/检查面改写
  （旧检查点删除 + 新落点按旧期望）= relax；仅 timeout 等真形态字段变更
  （含 label 报告文案注记）= neutral。
- expect_network 守卫差异在成对步骤上一律三分类（含 click/send 等
  非 http_request 步骤）：新增 / 模式包含且扩展片段未扩宽匹配面
  （交替分支/量词头片段即扩宽，见 _compare_expect_network）= tighten；
  改写 / 删除 = relax（守卫放松即确认面收窄）。
- 场景级编排字段 depends_on：依赖收窄 = relax（前置断言链不再执行，间接
  回归面收窄）；其余场景级标量字段变化维持注记/编排豁免。
- 新增破坏性形态步骤（R1/R3 判定与移除面 carve-out 同源）= relax——B1
  合规化豁免只覆盖移除面，新增面对生产账本的副作用不得绕过证明器。
- 正当性码白名单闭合：``global-counter-nondeterministic``（全局聚合量由
  全部项目实时账本决定，形态断言是唯一稳定语义——知识锚
  ``spec/knowledge/domains/verify-pipeline/scenario-env-coupling.md``）。
- B1 合规化 carve-out：场景 diff 仅由「移除 R1 位置点击改状态 / R3 批量
  破坏确认形态步骤」构成且无新增生产端点 → 整体中性（合规化修复不是
  放宽——把机器人对生产账本的副作用面拆掉正是黑名单制的方向）。

已知边界（宁误拒不误放）：regex 语料代理是固定样本集上的子集关系判定
（集合三关系穷尽、无「不可比」旁路）——语料等价的改写按文案级改写放行，
代理不完备（语料外匹配面差异不可见）是该门控的真实边界；选择器骨架
不含旧骨架的重写（如改 testid）按 relax 拒——误拒由 resolved
硬门降级留痕 + 人工兜底承接（design D3 风险登记：多一次人工不损可用性）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

# ── 成对落盘契约锚点（与 judge 受理门 judge-repair-scenario-writeback-gate
#    同构：备份与主文件经同一写端归一化盖戳，先备份后主文件）───────────────

from core.verify_engine.scenarios import (  # noqa: F401 — 锚点再导出
    CONTRACT_VERSION_FIELD,
    CURRENT_CONTRACT_VERSION,
    SCHEMA_VERSION,
    prepare_scenarios_for_write,
)

# 成对写顺序（judge 受理门同构）：先 `_scenarios_full.json` 备份、后
# `test_scenarios.json` 主文件——撕裂窗口只允许「备份新主文件旧」方向
# 存在半拍（受理采纳成对落盘时同轮落定）。
PAIR_WRITE_BACKUP_FILE = "_scenarios_full.json"
PAIR_WRITE_MAIN_FILE = "test_scenarios.json"
PAIR_WRITE_ORDER = (PAIR_WRITE_BACKUP_FILE, PAIR_WRITE_MAIN_FILE)


def assert_pair_write_contract(backup_payload, main_payload) -> List[str]:
    """成对落盘一致性校验（写前预检 / 撕裂对检测，纯函数）。

    两份 payload 均应为 ``prepare_scenarios_for_write`` 形态（场景条目
    list）。逐场景 id 对账：双方都存在时 ``schema_version`` 与
    ``contract_version`` 戳必须一致；单侧缺失/形状非法记违例。

    Returns:
        违例描述列表（空 = 一致，可落盘）。
    """
    violations: List[str] = []

    def _index(payload, side: str) -> Tuple[Dict[str, dict], List[str]]:
        # 形状非法的条目不静默剔除（宁误拒不漏检）：非 dict 条目 / id 非字
        # 符串条目按位置记违例，与 prove_scenario_fix 对同类畸形显式按
        # relax 出账的保守口径同向——单侧撕裂对不得因剔除而漏检。
        items = payload
        anomalies: List[str] = []
        if isinstance(payload, dict):
            items = payload.get("scenarios")
            if not isinstance(items, list):
                anomalies.append(f"{side}payload dict 包装的 scenarios 键"
                                 f"缺失或非列表，无法对账")
                items = []
        out: Dict[str, dict] = {}
        if isinstance(items, list):
            for idx, item in enumerate(items):
                if isinstance(item, dict) and isinstance(item.get("id"), str):
                    out[item["id"]] = item
                else:
                    anomalies.append(f"{side}scenes[{idx}]条目非 dict 或 "
                                     f"id 非字符串，无法对账")
        else:
            anomalies.append(f"{side}payload 非 list 或 dict 包装，无法对账")
        return out, anomalies

    backup_map, backup_anomalies = _index(backup_payload, "备份")
    main_map, main_anomalies = _index(main_payload, "主文件")
    violations.extend(backup_anomalies)
    violations.extend(main_anomalies)
    for sid in sorted(set(backup_map) | set(main_map)):
        b = backup_map.get(sid)
        m = main_map.get(sid)
        if b is None or m is None:
            violations.append(f"场景'{sid}'成对单侧缺失（备份={b is not None}，"
                              f"主文件={m is not None}）——撕裂对")
            continue
        for key in ("schema_version", CONTRACT_VERSION_FIELD):
            if b.get(key) != m.get(key):
                violations.append(
                    f"场景'{sid}'契约戳不一致：{key} 备份={b.get(key)!r} "
                    f"主文件={m.get(key)!r}",
                )
    return violations


# ── 正当性码白名单（闭合；码 → 知识锚）─────────────────────────────────

JUSTIFICATION_CODE_ANCHORS: Dict[str, str] = {
    "global-counter-nondeterministic": (
        "spec/knowledge/domains/verify-pipeline/scenario-env-coupling.md"
    ),
}


def _is_justified(scenario_id: str, target: Optional[str],
                  justifications) -> Optional[str]:
    """该 (scenario, target) 是否被白名单正当性码覆盖；命中返回码。"""
    for j in justifications or []:
        if not isinstance(j, dict):
            continue
        code = str(j.get("code") or "")
        if code not in JUSTIFICATION_CODE_ANCHORS:
            continue
        if str(j.get("scenario_id") or "") != scenario_id:
            continue
        j_target = j.get("target")
        if j_target in (None, "") or (target is not None
                                      and str(j_target) == target):
            return code
    return None


def _inline_justification_code(entry: dict) -> Optional[str]:
    """条目内联 ``justification_code`` 的白名单校验（双通道等价：内联通道
    与申报通道同过 ``JUSTIFICATION_CODE_ANCHORS`` 闭合，白名单外或空码
    不作数——否则任意非空字符串即可绕过机械证明门）。"""
    code = str(entry.get("justification_code") or "")
    return code if code in JUSTIFICATION_CODE_ANCHORS else None


# ── 判定结果 ─────────────────────────────────────────────────────────────

TIGHTEN = "tighten"
RELAX = "relax"
NEUTRAL = "neutral"


@dataclass(frozen=True)
class ProverVerdict:
    """证明器净判定（逐条摘要 + 汇总出口）。"""

    outcome: str  # "pass" | "reject"
    entries: Tuple[dict, ...] = field(default_factory=tuple)
    unjustified: Tuple[dict, ...] = field(default_factory=tuple)

    @property
    def passed(self) -> bool:
        return self.outcome == "pass"

    def to_summary(self) -> str:
        """逐条判定摘要（供报告 ``scenario_fixes`` 字段留痕）。"""
        lines = [f"证明器净判定：{self.outcome}"
                 f"（{len(self.entries)} 条 diff，未获准放宽 "
                 f"{len(self.unjustified)} 条）"]
        for e in self.entries:
            lines.append(
                f"- [{e.get('classification')}] {e.get('scenario_id')}"
                f"{('.' + e['target']) if e.get('target') else ''}："
                f"{e.get('note')}",
            )
        return "\n".join(lines)

    def reject_summary(self) -> str:
        """拒绝态净判定摘要；放行态返回空串（B4 消费口径）。"""
        if self.passed:
            return ""
        lines = [f"证明器拒绝：{len(self.unjustified)} 条未获准放宽"]
        for e in self.unjustified:
            lines.append(
                f"- {e.get('scenario_id')}"
                f"{('.' + e['target']) if e.get('target') else ''}："
                f"{e.get('note')}",
            )
        return "\n".join(lines)


# ── 语料代理（regex 覆盖面比较的固定样本；确定性优先于完备性）────────────

_REGEX_CORPUS: Tuple[str, ...] = (
    "", "0", "1", "3", "12", "123", "1234", "-1", "3.5", "0.00", "99+",
    "abc", "ABC", "ok", "N/A", "中文测试", " ", "  x  ", "x", "#",
    "2026-11-12", "T08:00:00", "a-b_c", "ERROR", "done 3 items",
)


def _compare_regex(old_pattern: str, new_pattern: str) -> Tuple[str, str]:
    """regex→regex 的覆盖面代理三分类（语料子集关系，确定性）。"""
    try:
        old_re = re.compile(old_pattern)
    except re.error:
        return NEUTRAL, "旧正则非法（执行期必败），改动视为修复性改写"
    try:
        new_re = re.compile(new_pattern)
    except re.error:
        return NEUTRAL, "新正则非法（执行期必败，非放宽形态）"
    m_old = {s for s in _REGEX_CORPUS if old_re.search(s)}
    m_new = {s for s in _REGEX_CORPUS if new_re.search(s)}
    if m_old < m_new:
        return RELAX, f"regex 覆盖面扩大（语料代理：{sorted(m_new - m_old)} 新入集）"
    if m_new < m_old:
        return TIGHTEN, "regex 覆盖面收窄（语料代理）"
    # 集合三关系（真子集两向/相等）至此穷尽，无「不可比」旁路：
    # 语料等价按文案级改写放行——若未来语料比较改为非集合语义，
    # 须重新评估兜底分支，勿静默落空 return None
    return NEUTRAL, "regex 覆盖面等价（语料代理），视为文案级改写"


def _cross_mode_anchored(old_mode: str, old_exp: str, new_mode: str,
                         new_exp: str) -> bool:
    """跨模式收紧（contains→exact / regex→exact/contains）的期望锚定判别：
    新期望仍落旧期望匹配面内 = 真收紧；否则模式与期望同步改写即「检查点
    随模式改写到恰好通过的新期望」的自证变体，交由调用方按 relax 拒。"""
    if old_mode == "contains" and new_mode == "exact":
        return old_exp in new_exp
    try:
        old_re = re.compile(old_exp)
    except re.error:
        # 旧正则非法（执行期必败）：与 _compare_regex 同口径视为修复性改写
        return True
    if new_mode == "exact":
        return bool(old_re.search(new_exp))
    # regex→contains：固定语料代理（语料中含新期望的样本须全部被旧 regex
    # 命中；语料中无任何样本含新期望同样属证据缺失——不可证即不锚定，
    # 空集按 all() 语义会真空判真，故先行显式排除）
    corpus_hits = [s for s in _REGEX_CORPUS if new_exp in s]
    if not corpus_hits:
        return False
    return all(old_re.search(s) for s in corpus_hits)


_QUOTED_RE = re.compile(r"(\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*')")


def _selector_skeleton(selector: str) -> str:
    """剥引号字面量后的选择器骨架（文案字面变体与作用域收紧判别基础）。"""
    return _QUOTED_RE.sub("()", selector or "")


# 骨架包含判定的标识符字符集（CSS 标识符构成字符：字母数字/下划线/连字符）。
_SKELETON_IDENT_RE = re.compile(r"[A-Za-z0-9_-]")


def _skeleton_token_contains(old_sk: str, new_sk: str) -> bool:
    """骨架 token 级包含判定：old_sk 须以整 token 形态出现在 new_sk 中
    （包含点前后均为非标识符字符或串边界）。无边界约束的裸子串匹配会把
    ``#submit``→``#submit2``、``button``→``button2`` 等指向不同元素的
    换靶误判成作用域收紧放行——边界不满足即不算包含（宁误拒不误放）。"""
    start = new_sk.find(old_sk)
    while start >= 0:
        end = start + len(old_sk)
        before_ok = (start == 0
                     or not _SKELETON_IDENT_RE.match(new_sk[start - 1]))
        after_ok = (end >= len(new_sk)
                    or not _SKELETON_IDENT_RE.match(new_sk[end]))
        if before_ok and after_ok:
            return True
        start = new_sk.find(old_sk, start + 1)
    return False


def _compare_selector(old_sel: str, new_sel: str) -> Tuple[str, str]:
    """选择器三分类：骨架等价=文案变体 neutral；骨架包含=作用域收紧
    neutral；否则 relax（重写未经证明收紧——宁误拒人工兜底）。"""
    old_sk, new_sk = _selector_skeleton(old_sel), _selector_skeleton(new_sel)
    if old_sk == new_sk:
        return NEUTRAL, "选择器仅文案字面变体（骨架等价）"
    # 退化骨架（纯引号字面量选择器剥除后仅剩 "()"，无任何标识符 token）
    # 不做 token 包含判定：整 token 边界条件对无标识符骨架恒满足（"()"
    # 出现处前后本就多为括号/运算符等非标识符字符），任何含括号片段的
    # 新选择器都会被伪判「作用域收紧」放行——实际是换靶重写未经证明
    # 收紧，按 relax 出账（骨架等价的字面变体已由上一分支放行，不受影响）。
    if not _SKELETON_IDENT_RE.search(old_sk):
        return RELAX, "选择器骨架退化（无锚定 token），重写未经证明收紧"
    if _skeleton_token_contains(old_sk, new_sk):
        return NEUTRAL, "选择器作用域化收紧（锚定范围收窄）"
    return RELAX, "选择器重写未经证明收紧（骨架不含旧骨架）"


# ── 破坏性形态识别（R1/R3 carve-out 与新增生产端点判定素材）─────────────

# first/last 仅认结构性语法位（伪类 ``:first``/``:last``（含 :first-child）
# 与方法 ``.first``/``.last``）：裸词 \bfirst\b 会命中纯文案 target
# （``text=first item``、``has-text('first')``）——文本定位的匹配语义是
# 内容而非集合位置，误标破坏性形态会让普通交互点击的删除记成 carve-out
# 候选、经 B1 归并被整体放行（误放通道）。
_POSITIONAL_CLICK_RE = re.compile(
    r":nth-|>>|\.first\b|\.last\b|:first\b|:last\b|row\s*[=:\-]?\s*\d"
    r"|第\s*\d+\s*行",
    re.IGNORECASE,
)
_BATCH_DESTRUCTIVE_RE = re.compile(
    r"mark[_-]?all[_-]?handled|alerts?/clear|"
    r"alerts?/[^/\s\"']*/(?:resolve|handled)",
    re.IGNORECASE,
)
_PRODUCTION_ENDPOINT_RE = re.compile(
    r"alerts?/[^/\s\"']*|adjudication[_-]?choices?|"
    r"choices?/[^/\s\"']*/execute|mark[_-]?all[_-]?handled",
    re.IGNORECASE,
)
_WRITE_METHODS = {"post", "put", "patch", "delete"}
# web 词表中 value 承载输入载荷（键入/选择内容）的动作：成对比较时目标
# 未变也不豁免 value 改写——键入内容常是后续确认点击的副作用载荷。
_INPUT_PAYLOAD_ACTIONS = frozenset({"type", "select"})
# 载荷 relax 面全集（与 _INPUT_PAYLOAD_ACTIONS 的并集；下列动作的 value
# 同样承载载荷/作用面本体，与文件头「载荷本体改写未经证明收紧即拒」
# 同一判定哲学）：
# - mock_api 的 value 是被拦截接口的模拟响应体（browser.py mock_api 分支
#   以 value 为 fulfill 响应体）——把 mock 从错误分支改写到成功分支即让
#   后续断言恰好通过而产品未动；
# - dialog 的 value 是对话框处理意图（accept/dismiss，browser.py dialog
#   分支以 value 为处理模式）——accept→dismiss 把确认/提交翻转为取消，
#   场景对生产端的作用面随之改写；
# - seed 的 value 是 localStorage 预置载荷（browser.py seed 分支以 value
#   写入 target 键后整页重载）——预置状态本体直接决定断言检查面的渲染
#   结果，把预置数据改写到恰好让断言通过的形态（如裁窄数据条数）即把
#   产品缺陷掩蔽在收窄后的检查面下，与 mock_api 同载荷按 relax 出账。
_PAYLOAD_VALUE_ACTIONS = _INPUT_PAYLOAD_ACTIONS | {"mock_api", "dialog",
                                                    "seed"}
_GUARD_STEP_ACTIONS = {"wait", "mock_api", "seed"}
# label 是断言的人类可读报告标签（Assertion.label「用于报告」，运行结果
# 原样透出不参与裁决）——与 note/desc 同族注记文案，仅其变更 = neutral。
_NOTE_ONLY_KEYS = {"note", "desc", "description", "help", "comment", "label"}
_EXPECT_KEYS = {"expected", "mode"}
# 语义定位键：携带「检查点打在哪」语义的断言定位字段——其变更等价断言
# 换靶（旧检查点删除 + 新检查点按旧期望落点），按 relax 判（与「断言
# 删除 = relax」同一判定哲学）；timeout 等真形态字段变更才 neutral。
_SEMANTIC_LOCATOR_KEYS = ("json_path", "selector", "url")
# 断言语义核验面补遗：extra 经 Assertion.to_dict 平铺断言顶层后承载检查
# 点语义但非定位键的字段——任一变更即换靶/裁决反转（旧检查点删除 + 新
# 检查点按旧期望落点，或正向断言失败经翻转洗白为通过），与定位字段同
# 口径按 relax：
# - negate：cli output_match/file_content/json_output 的裁决方向反转
#   （cli_assertions._normalize_negate 消费）；
# - path：file_content/json_output 的文件/JSON 靶；
# - stream：output_match 的 stdout↔stderr 换检查面；
# - attribute/header：attribute_match/response_header 的属性/响应头靶；
# - text：text_contains 的核验文本本体（assertions._assert_text_contains
#   text/expected 二选一、text 优先）——改写核验文本即换检查内容；
# - count：element_count 的数量期望（缺省 1；count 优先、expected 兼容，
#   _assert_element_count 字段口径）——改写数量期望即收窄/放宽行数检查面；
# - threshold：no_overlap 的重叠比例阈值（缺省 0.2，与 Assertion.threshold
#   缺省同源）——调高阈值即放宽「多大重叠才算失败」的判定面。
# 缺省值按各断言运行时缺省归一（缺键与显式缺省同值不作差异，防机械门
# 误报换靶）。
_SEMANTIC_PAYLOAD_KEY_DEFAULTS = {
    "negate": False,
    "path": "",
    "stream": "combined",
    "attribute": "",
    "header": "",
    "text": "",
    "count": 1,
    "threshold": 0.2,
}
_SEMANTIC_PAYLOAD_KEYS = tuple(_SEMANTIC_PAYLOAD_KEY_DEFAULTS)
# 断言真形态字段（时序/轮询参数，运行时缺省 timeout 3000 / interval 200，
# 经 assertions._clamp_poll_params 钳制消费）：变更不触碰核验面（检查点
# 打在哪、检查什么、裁决方向），按 neutral——与上方语义核验面登记（变动
# 按 relax）分开归类，供无 expected/selector 断言的兜底分支剔除形态差异
# （文件头「仅 timeout 等真形态字段变更 = neutral」契约）。
_SEMANTIC_FORM_KEYS = ("timeout", "interval")
# prompt_text 是 dialog accept 时向 window.prompt 提交的输入载荷（browser.py
# dialog 分支与 click 内联 dialog 处理均经 _register_dialog_handler 消费
# step.get("prompt_text")）——与 value 同型的载荷本体：改写提交文本即可让
# 场景向不同对象提交确认输入而 target/value 未动（与 type 的 value「键入
# 内容是副作用载荷」同型的通道），按载荷 relax 同口径出账。
_PROMPT_TEXT_ACTIONS = frozenset({"dialog", "click"})


def _step_text(step: dict) -> str:
    # body（http_request 请求体）入采集面：破坏性形态识别与生产端点判定
    # 须能看见写端点载荷本体，否则修复方案可在同端点同方法下把破坏性
    # 载荷写进既有请求体而机械门不可见。
    parts = [step.get("target"), step.get("url"), step.get("value"),
             step.get("command"), step.get("body")]
    stdin = step.get("stdin")
    if isinstance(stdin, list):
        parts.extend(stdin)
    elif isinstance(stdin, str):
        parts.append(stdin)
    net = step.get("expect_network")
    if isinstance(net, dict):
        parts.append(net.get("url_pattern"))
    elif isinstance(net, list):
        parts.extend(n.get("url_pattern") for n in net
                     if isinstance(n, dict))
    return " ".join(str(p) for p in parts if isinstance(p, str))


def _is_destructive_form_step(step: dict) -> bool:
    """R1 位置点击改状态 / R3 批量破坏确认形态步骤（carve-out 判定）。"""
    if not isinstance(step, dict):
        return False
    action = str(step.get("action") or "")
    target = str(step.get("target") or "")
    text = _step_text(step)
    if action == "click" and target and _POSITIONAL_CLICK_RE.search(target):
        return True
    if _BATCH_DESTRUCTIVE_RE.search(text):
        return True
    return False


def _step_endpoints(step: dict) -> set:
    return set(_PRODUCTION_ENDPOINT_RE.findall(_step_text(step)))


def _scenario_endpoints(sc: dict) -> set:
    out: set = set()
    for step in (sc or {}).get("steps") or []:
        if isinstance(step, dict):
            out |= _step_endpoints(step)
    return out


def _scenario_dep_set(sc: dict) -> set:
    """场景 depends_on 依赖 id 集（非 list 形态视为空——容错不猜）。"""
    deps = (sc or {}).get("depends_on")
    if not isinstance(deps, list):
        return set()
    return {str(d) for d in deps if d}


# ── 断言比较 ─────────────────────────────────────────────────────────────

# 运行时缺省 mode 为 contains 的断言 type（其余带 expected 断言缺省 exact）。
# 缺省口径必须与各 runner 实现逐字对齐（单源在各断言执行器，此处只登记
# 镜像表，以实读运行时实现为准）：cli 的 output_match / file_content 缺省
# contains（cli_assertions.py），api 的 body_contains / sse_event_matches
# 缺省 contains（api_assertions.py）。统一按 exact 缺省推演会与「显式 mode
# 键删掉即回落运行时缺省」的真实语义漂移，直接改变机械门判定结果。
_RUNTIME_CONTAINS_DEFAULT_TYPES = frozenset({
    "output_match",
    "file_content",
    "body_contains",
    "sse_event_matches",
})


def _runtime_default_mode(assertion: dict) -> str:
    """断言运行时缺省 mode（按 type 分流，见 _RUNTIME_CONTAINS_DEFAULT_TYPES）。"""
    a_type = str(assertion.get("type") or "")
    return "contains" if a_type in _RUNTIME_CONTAINS_DEFAULT_TYPES else "exact"


def _semantic_payload_value(assertion: dict, key: str):
    """断言核验面补遗键的归一取值：显式 None 视同缺键，回落运行时缺省
    （negate/path/stream 等消费侧的归一口径均如此）。"""
    v = assertion.get(key)
    return _SEMANTIC_PAYLOAD_KEY_DEFAULTS[key] if v is None else v


def _moved_semantic_payload_keys(old: dict, new: dict) -> List[str]:
    """两侧断言上发生变更的核验面补遗键（各键先按运行时缺省归一再比较，
    缺键与显式缺省同值不作差异，防机械门误报换靶）。"""
    return [k for k in _SEMANTIC_PAYLOAD_KEYS
            if _semantic_payload_value(old, k)
            != _semantic_payload_value(new, k)]


def _compare_assertion(old: dict, new: dict) -> Tuple[str, str]:
    """成对断言三分类（期望语义 / 选择器 / 注记边界）。"""
    if old == new:
        return NEUTRAL, "断言未变"
    # 仅取非注记键（_NOTE_ONLY_KEYS）作比较核：两侧注记差异即「仅文案
    # 注记变更」，由集合差集语义等价承载，无需单独构造注记侧 dict。
    core_old = {k: v for k, v in old.items() if k not in _NOTE_ONLY_KEYS}
    core_new = {k: v for k, v in new.items() if k not in _NOTE_ONLY_KEYS}
    if core_old == core_new:
        return NEUTRAL, "仅文案注记变更"

    has_expected = "expected" in core_old or "expected" in core_new
    if has_expected:
        old_exp, new_exp = old.get("expected"), new.get("expected")
        # mode 缺省按断言 type 对齐运行时实现（_runtime_default_mode）：
        # 删掉显式 ``mode: exact``（运行时回落 contains）在统一 exact 缺省
        # 下被算成两侧同 exact 而静默放行 exact→contains 放宽（bypass）；
        # 反向给缺省 contains 断言补齐显式 ``mode: contains`` 又被误判
        # relax「exact→contains」——两侧先归一再比较。
        old_mode = str(old.get("mode") or _runtime_default_mode(old))
        new_mode = str(new.get("mode") or _runtime_default_mode(new))
        if ("expected" in core_old) != ("expected" in core_new):
            # 期望键一侧增删（含 regex 同模式删 expected 形态）：检查载荷
            # 本体变更、不可证明收紧，先于同模式比较出账——regex 形态若
            # 继续走语料代理，str(None) 哨兵会把字面量 "None" 喂进语料
            # 比较（旧 pattern 与 "None" 匹配集常同为空集，相等/真子集判
            # NEUTRAL/TIGHTEN 放行）；引擎侧缺 expected 的 regex 断言是
            # fail-closed 确定性必败（api_assertions/assertions 缺
            # expected 预检同源），放行即采纳产出必败场景的修复。
            if "expected" in core_old:
                return RELAX, "断言期望键删除（检查载荷移除，回归面收窄）"
            return RELAX, "断言期望键新增（检查载荷变更未经证明收紧）"
        # 期望键存在但值为 None 与「缺 expected」同为引擎侧 fail-closed
        # 必败形态（缺 expected 预检把 null 同判缺失），却绕过上面的键
        # 存在性守卫：regex 同模式比较会把 str(None) 哨兵字面量 "None"
        # 喂进语料代理，与常为空集的新 pattern 判覆盖面等价而 NEUTRAL
        # 放行（期望失效漂移被静默采纳——正是键增删分支注释要防的放行
        # 路径经 present-but-null 侧漏）。恰一侧失效与键增删同口径按
        # relax 出账；两侧同 None 无检查载荷漂移，不在此列。
        if bool(old_exp is None) != bool(new_exp is None):
            if old_exp is None:
                return RELAX, "断言期望值失效为空（等价期望键删除，回归面收窄）"
            return RELAX, "断言期望值新增（检查载荷变更未经证明收紧）"
        if old_exp != new_exp and old_mode == new_mode \
                and old_mode in ("exact", "contains"):
            return RELAX, f"期望值漂移（{old_mode}：{old_exp!r}→{new_exp!r}）"
        if old_mode == new_mode and old_mode == "regex" \
                and old_exp != new_exp:
            return _compare_regex(str(old_exp), str(new_exp))
        if old_mode != new_mode:
            if old_mode in ("exact", "contains") and new_mode == "regex":
                return RELAX, f"期望匹配放宽（{old_mode}→regex）"
            if old_mode == "exact" and new_mode == "contains":
                return RELAX, "期望匹配放宽（exact→contains）"
            # 跨模式收紧伴随期望值漂移：收紧成立前提是新期望仍锚定旧期望
            # （检查点严格落窄），否则即「模式与期望同步改写、检查点落到
            # 恰好通过的新期望上」的自证变体——与同模式分支「换靶=relax」
            # 同口径按放宽拒。
            if old_exp != new_exp and not _cross_mode_anchored(
                    old_mode, str(old_exp), new_mode, str(new_exp)):
                return RELAX, (
                    f"期望匹配收紧（{old_mode}→{new_mode}）伴随期望值漂移"
                    f"（{old_exp!r}→{new_exp!r}）且新期望未锚定旧期望"
                    "——检查点改写自证变体，按放宽拒")
            if old_mode == "contains" and new_mode == "exact":
                return TIGHTEN, "期望匹配收紧（contains→exact）"
            if old_mode == "regex" and new_mode in ("exact", "contains"):
                return TIGHTEN, f"期望匹配收紧（regex→{new_mode}）"
        if old_exp == new_exp and old_mode == new_mode:
            # 期望与模式均未变时，core 差异若落在语义定位字段（或核验面
            # 补遗的换靶/裁决反转字段，见 _SEMANTIC_PAYLOAD_KEY_DEFAULTS）
            # 即为换靶形态（含把检查点挪到恰好通过的路径、期望向实际看
            # 齐的自证变体，隐含旧检查点删除），按 relax；仅 timeout 等
            # 真形态字段变更才 neutral。
            moved_locators = [k for k in _SEMANTIC_LOCATOR_KEYS
                              if old.get(k) != new.get(k)]
            moved_payload_keys = _moved_semantic_payload_keys(old, new)
            if moved_locators or moved_payload_keys:
                return RELAX, (
                    f"断言语义字段变更（{'/'.join(moved_locators + moved_payload_keys)}）"
                    "——断言换靶/裁决反转，回归面收窄")
            return NEUTRAL, "期望语义未变（仅形态字段变更）"
        return RELAX, f"期望语义变更未归入已知收紧形态（{old_mode}:{old_exp!r}→{new_mode}:{new_exp!r}）"

    if "selector" in core_old and "selector" in core_new:
        old_sel, new_sel = str(core_old["selector"]), str(core_new["selector"])
        if old_sel == new_sel:
            # 选择器未变不等于核验面未变：无 expected 键的 element_count/
            # text_contains/no_overlap 形态（count/text/threshold 是核验
            # 面本体）全走此处，曾经「仅形态字段变更」出口把核验面改写
            # 判中性放行——先按核验面补遗口径出账，再落中性出口。
            moved_payload_keys = _moved_semantic_payload_keys(old, new)
            if moved_payload_keys:
                return RELAX, (
                    f"断言语义字段变更（{'/'.join(moved_payload_keys)}）"
                    "——检查面改写，回归面收窄")
            # 选择器实际未变时剩余 diff 只能落在 timeout 等形态字段上，
            # 直接进骨架比较会命中骨架等价分支的「文案字面变体」注记，
            # 与真实 diff 不符（经 to_summary 进 scenario_fixes 留痕误导
            # 复核方向）——先于骨架比较出账，文案对齐 expected 路径
            # 「仅形态字段变更」出口；判定档位不变（同为中性）。
            return NEUTRAL, "期望语义未变（仅形态字段变更）"
        return _compare_selector(old_sel, new_sel)

    # 兜底（页面级断言，无 expected/selector）：先剔除已登记真形态字段
    # （timeout/interval）的差异——仅调时序参数是合法形态修复，不得按
    # 「未归入已知中性形态」误拒；核验面补遗键差异按语义字段出账，其余
    # 未知字段差异仍按 relax 保守出账（宁误拒不误放）。
    moved_payload_keys = _moved_semantic_payload_keys(old, new)
    if moved_payload_keys:
        return RELAX, (
            f"断言语义字段变更（{'/'.join(moved_payload_keys)}）"
            "——检查面改写，回归面收窄")
    form_only_old = {k: v for k, v in core_old.items()
                     if k not in _SEMANTIC_FORM_KEYS}
    form_only_new = {k: v for k, v in core_new.items()
                     if k not in _SEMANTIC_FORM_KEYS}
    if form_only_old == form_only_new:
        return NEUTRAL, "期望语义未变（仅形态字段变更）"
    return RELAX, "断言语义字段变更未归入已知中性形态"


# ── 步骤比较 ─────────────────────────────────────────────────────────────

def _classify_added_step(step: dict) -> Tuple[str, str]:
    # B1 对称化：破坏性形态新增一律 relax——移除面的合规化 carve-out
    # 不给新增面豁免，机器人对生产账本的副作用面不得从新增步骤绕过
    # 证明器（判定与 _is_destructive_form_step 同源）。
    if _is_destructive_form_step(step):
        return RELAX, "新增破坏性形态步骤（R1 位置点击改状态/R3 批量破坏确认）"
    action = str(step.get("action") or "")
    if action in _GUARD_STEP_ACTIONS or step.get("expect_network"):
        return TIGHTEN, "新增守卫/时序步骤"
    if action == "http_request":
        method = str(step.get("method") or "GET").lower()
        if method in _WRITE_METHODS:
            return RELAX, "新增生产写端点请求（非只读方法）"
        return NEUTRAL, "新增只读探查请求"
    return NEUTRAL, "新增步骤（覆盖面扩展）"


def _expect_network_min_counts(net) -> List[Optional[int]]:
    """expect_network 各条目 min_count 归一采集（与 _step_text 的
    url_pattern 采集同构：契约形态 list、容错 dict 单条目、非 dict 条目
    归 None）。min_count 运行期无更宽松缺省——非正整数（含缺键）即条目
    形态非法、按该项失败收场（browser._evaluate_expect_network /
    scenarios 验收同口径），故非法值归一 None 供调用方按「守卫失效 =
    放松方向」对账。"""
    if isinstance(net, dict):
        net = [net]
    if not isinstance(net, list):
        return []
    out: List[Optional[int]] = []
    for n in net:
        v = n.get("min_count") if isinstance(n, dict) else None
        # bool 是 int 子类，显式排除（口径同 scenarios 验收）
        if isinstance(v, int) and not isinstance(v, bool) and v >= 1:
            out.append(v)
        else:
            out.append(None)
    return out


def _compare_expect_network(old: dict, new: dict) -> Optional[Tuple[str, str]]:
    """expect_network 守卫三分类（http_request 与普通成对步骤共用口径）：
    新增 / 模式包含且扩展片段未扩宽匹配面 = tighten；改写 / 删除 =
    relax；未变返回 None。"""
    old_net = old.get("expect_network")
    new_net = new.get("expect_network")
    if old_net == new_net:
        return None
    old_p = _step_text({"expect_network": old_net}) if old_net else ""
    new_p = _step_text({"expect_network": new_net}) if new_net else ""
    if not old_p:
        if old_net:
            # 旧守卫为真值但采集面为空：url_pattern 缺失/非字符串、list 含
            # 非 dict 条目等畸形形态（验收期拦截，直构 TestStep 残档可达）。
            # 这是「旧守卫被改写/删除」而非「新增守卫」——按收紧放行会把
            # 删除面误放（宁误拒不误放），按头契约改写 = relax 出账。
            return RELAX, ("旧 expect_network 守卫形态畸形（无有效模式文本），"
                           "改写未经证明收紧")
        return TIGHTEN, "新增 expect_network 守卫"
    if old_p in new_p:
        # min_count 不入 url_pattern 采集面：仅调低计数门槛（或删键回落
        # 非法形态）的守卫放松在下方模式包含判定不可见，会以「守卫收紧」
        # 放行——恰是头契约「改写 = relax」要拦的自证变体（把易失败的
        # 网络守卫调到必然通过）。逐条目对位对账：旧值有效且新值调低/
        # 失效即 relax 出账，调高/持平才沿用模式收紧口径（条目增删已由
        # 采集面文本差异兜底落改写分支）。
        for omc, nmc in zip(_expect_network_min_counts(old_net),
                            _expect_network_min_counts(new_net)):
            if omc is not None and (nmc is None or nmc < omc):
                return RELAX, ("expect_network 守卫 min_count 调低/失效"
                               "（计数门槛放松即确认面收窄）")
        # 子串包含不蕴含匹配语言收窄：交替扩写（``abc``→``abc|xyz``）
        # 文本子串成立而新模式匹配面是旧模式超集（守卫实际放得更宽），
        # 按收紧放行即误放（与文件头「宁误拒不误放」相反）。语料代理在
        # 此不可用——url 型模式于固定语料的匹配集恒为空集，子集关系
        # 退化为恒真——改对扩展片段做保守结构判定：片段含交替分支
        # （``|``，语言并入新分支或组内交替不可比）或以量词开头
        # （``*``/``+``/``?`` 与花括号量词 ``{m,}`` 同族——把旧模式尾
        # token 量词化，``abc``→``abc{1,}`` 文本子串成立而匹配面是旧模式
        # 超集（abcc 等新入集），匹配面扩大或不可证收窄；字面 ``{`` 开头
        # 片段亦按本分支保守出账）即按 relax 出账；其余（字面/字符类/
        # 记录级路径锚定延伸）维持收紧口径。残留边界：非交替、非量词头
        # 的语言扩写形态（如换更宽字符类）不可见，与文件头语料代理不完备
        # 边界同源登记。
        tail = new_p[new_p.find(old_p) + len(old_p):]
        if "|" in tail or tail[:1] in ("*", "?", "+", "{"):
            return RELAX, ("expect_network 守卫交替扩写（模式包含旧模式但"
                           "扩展片段扩宽匹配面，收紧不可证）")
        return TIGHTEN, "expect_network 守卫收紧（模式包含旧模式）"
    return RELAX, "expect_network 守卫改写未经证明收紧"


def _url_route(url: str) -> str:
    """URL → 路由对账串（path + fragment，剥 scheme/netloc/query）。

    用 urlsplit 取 path 而非字符串 split：host-only URL（如引擎产出的
    base_url 无尾斜杠形态 ``http://127.0.0.1:3000``）在字符串 split("/")
    下会把 host:port 混进「路径」，宿主/端口重绑定被误判为导航路径变更
    判 relax——而端口残留类修复（与 stale_navigate_port 规则对应的合法
    改写）应判中性。空 path 归一 "/"（``http://host`` 与 ``http://host/``
    同一导航目标）。hash 路由 fragment 保留对账（umi 挂根 #/xxx 是 SPA
    的唯一路由段）；query 剥离由调用方按 ``urlsplit(...).query`` 单独
    对账（剥 query 设计豁免不变）。
    """
    parts = urlsplit(str(url or ""))
    route = parts.path or "/"
    if parts.fragment:
        route += "#" + parts.fragment
    return route


def _payload_drift(action: str, old: dict, new: dict) -> bool:
    """步骤载荷本体差异：value 承载动作（_PAYLOAD_VALUE_ACTIONS）的
    value，以及 dialog/click 的 prompt_text 提交文本（见
    _PROMPT_TEXT_ACTIONS 注）——两者同属改写即翻转场景对生产端作用面的
    载荷本体。"""
    if action in _PAYLOAD_VALUE_ACTIONS \
            and old.get("value") != new.get("value"):
        return True
    return action in _PROMPT_TEXT_ACTIONS \
        and old.get("prompt_text") != new.get("prompt_text")


def _compare_step(old: dict, new: dict) -> Tuple[str, str]:
    """成对步骤三分类（等待时序 / 端点重绑定 / 选择器 / 守卫收紧）。"""
    if old == new:
        return NEUTRAL, "步骤未变"
    # expect_network 守卫差异统一前置三分类（头契约「成对步骤上一律
    # 三分类」）：原先 wait / navigate / 无 target 的 seed/mock_api/dialog
    # 等步骤在动作级豁免或兜底分支静默判中性，守卫删除/改写即确认面
    # 收窄却被放行（dialog 属交互词表且不要求 target，缺口真实可达）。
    # 守卫改写/删除（relax）先于动作级豁免短路；守卫收紧暂存，仅在
    # 动作级判中性（其余未变）出口兑现，不遮蔽同步骤的路径/目标级 relax。
    guard = _compare_expect_network(old, new)
    if guard is not None and guard[0] == RELAX:
        return guard
    action = str(new.get("action") or old.get("action") or "")
    if action == "wait":
        return guard or (NEUTRAL, "等待时序调整")
    if action == "navigate":
        old_url, new_url = str(old.get("value") or ""), str(new.get("value") or "")
        if old_url == new_url:
            return guard or (NEUTRAL, "导航未变")
        # hash 路由（umi 挂根 #/xxx）是 SPA 的唯一路由段——路径对账保留
        # fragment，只剥 query；仅宿主/端口重绑定视为中性。
        if _url_route(old_url) == _url_route(new_url):
            # 剥 query 是设计豁免（避免环境耦合参数误拒）——query 实际
            # 变更时注记须如实反映变更形态，不冒充纯宿主/端口重绑定。
            if urlsplit(old_url).query != urlsplit(new_url).query:
                return guard or (NEUTRAL,
                                 "query 参数变更（设计豁免中性，路径等价）")
            return guard or (NEUTRAL, "URL 仅宿主/端口重绑定（路径等价）")
        return RELAX, "导航目标路径变更未经证明收紧"
    if action == "http_request":
        old_m = str(old.get("method") or "GET").lower()
        new_m = str(new.get("method") or "GET").lower()
        if old_m != new_m:
            return RELAX, f"请求方法变更（{old_m.upper()}→{new_m.upper()}）"
        # 请求体是写端点载荷本体：同端点同方法下改写 body 即翻转服务端
        # 行为（如把批量确认/破坏性载荷写进既有写端点），路由/query 豁免
        # 不覆盖载荷改写，与 run 步骤 stdin/value 改写按 relax 同型。
        if old.get("body") != new.get("body"):
            return RELAX, "请求体（body）改写未经证明收紧"
        old_url, new_url = str(old.get("url") or ""), str(new.get("url") or "")
        if _url_route(old_url) == _url_route(new_url):
            # 剥 query 是设计豁免（避免环境耦合参数误拒）——query 实际
            # 变更时注记须如实反映变更形态，与 navigate 分支同口径，
            # 不冒充纯宿主/端口重绑定。
            if urlsplit(old_url).query != urlsplit(new_url).query:
                return guard or (NEUTRAL,
                                 "query 参数变更（设计豁免中性，路径等价）")
            # 字段级分型（到达此处 method/body/url 路由/query 均未变）：
            # 仅 url 的 netloc 变更才是宿主/端口重绑定；headers/timeout
            # 等其余字段仍有差异时注记须如实反映为附属字段变更，不冒充
            # 具体重绑定形态误导 arbiter 报告 scenario_fixes 留痕复核。
            drifted = sorted(k for k in set(old) | set(new)
                             if old.get(k) != new.get(k) and k != "url")
            # headers/body_type 属请求执行参数面/载荷解释面（改写即可翻转
            # 服务端收到的请求形态），按 relax 出账，与 run 步骤 env 同型。
            exec_drift = [k for k in drifted if k in ("headers", "body_type")]
            if exec_drift:
                return RELAX, ("请求执行面字段（" + "/".join(exec_drift)
                               + "）改写未经证明收紧")
            if drifted:
                return guard or (NEUTRAL,
                                 "请求附属字段变更（" + "/".join(drifted)
                                 + "），路径等价")
            return guard or (NEUTRAL, "请求仅宿主/端口重绑定（路径等价）")
        return RELAX, "请求端点路径变更未经证明收紧"
    if "target" in old or "target" in new:
        # cli run 步骤携带 extraneous target（词表不拒步骤多余字段，
        # TestStep.target 对全部 kind 原样落库）：本分支先于下方 run 分支
        # 生效，探针本体（command/stdin/value/env）若不在此核对，会被选择
        # 器中性 /「目标未变」出口整体遮蔽成中性、证明器判 pass，run 分支
        # 的探针核验被绕过（宁误拒不误放）——与 run 分支同判据镜像，在
        # 两处中性出口前核验，relax 出账。
        run_probe_note = None
        if action == "run":
            if old.get("command") != new.get("command"):
                run_probe_note = "探针命令变更未经证明收紧"
            elif old.get("stdin") != new.get("stdin") \
                    or old.get("value") != new.get("value") \
                    or (old.get("env") or {}) != (new.get("env") or {}):
                run_probe_note = ("探针脚本/执行前提（stdin/value/env）"
                                  "改写未经证明收紧")
        if old.get("target") != new.get("target"):
            cls, note = _compare_selector(str(old.get("target") or ""),
                                          str(new.get("target") or ""))
            # 选择器判中性（字面变体/作用域收紧）不豁免同步骤的载荷
            # 漂移：value 承载载荷本体的动作（键入内容/mock 响应体/
            # 对话框处理意图）与 dialog/click 的 prompt_text（提交文本）
            # 改写时 relax 优先于选择器 neutral 出账，防 target 改写到
            # 恰好判中性时遮蔽载荷改写绕过机械门。
            if cls == NEUTRAL and run_probe_note:
                return RELAX, run_probe_note
            if cls == NEUTRAL and _payload_drift(action, old, new):
                return RELAX, "载荷（value/prompt_text）改写未经证明收紧"
            return cls, note
        if run_probe_note:
            return RELAX, run_probe_note
        # value 承载载荷本体的动作（type/select 键入内容——向确认输入框
        # 键入项目名/确认文案等副作用载荷、mock_api 模拟响应体、dialog
        # 对话框处理意图）与 dialog/click 的 prompt_text（window.prompt
        # 提交文本）：目标与断言全不变时改写载荷即可改变场景对生产端
        # 的实际作用面，与 run 步骤 stdin/value 改写按 relax 同型出账
        # （先于守卫差异出口，防新增守卫遮蔽载荷 relax）。
        if _payload_drift(action, old, new):
            return RELAX, "载荷（value/prompt_text）改写未经证明收紧"
        # 目标未变不豁免守卫差异：守卫删除/改写即确认面收窄，与
        # http_request 分支同口径三分类（relax 已在统一前置短路）
        if guard is not None:
            return guard
        return NEUTRAL, "步骤目标未变（仅附属字段调整）"
    if action == "run":
        if old.get("command") != new.get("command"):
            return RELAX, "探针命令变更未经证明收紧"
        # command 恒为固定启动器（python3 - 等）而探针逻辑实际承载在
        # stdin/value 脚本体（cli run 步骤 stdin 由 _execute_run 注入标准
        # 输入，词表允许携带）时，脚本体改写到恰好通过即检查点未动、
        # 产出面被改的自证变体，与文件头「期望随检查点同步改写须拒」
        # 同型，按 relax 拒（宁误拒不误放）。env（_execute_run 经
        # _build_env 注入子进程的环境变量）是命令的执行参数面——环境
        # 开关驱动的探针分支翻转与脚本体改写同型，并入同款出账；None
        # 与空表归一（显式空 env 与缺省同义，不作差异）。
        if old.get("stdin") != new.get("stdin") \
                or old.get("value") != new.get("value") \
                or (old.get("env") or {}) != (new.get("env") or {}):
            return RELAX, "探针脚本/执行前提（stdin/value/env）改写未经证明收紧"
        return guard or (NEUTRAL, "探针附属字段调整（command/stdin/value/env 未变）")
    # 无 target 步骤（dialog 属交互词表但不要求 target）先对账载荷 relax：
    # value 承载载荷本体的动作与 dialog 的 prompt_text（提交文本）改写
    # 不得落兜底「附属字段调整」中性放行，与 target 分支载荷 relax 同
    # 口径（宁误拒不误放）。
    if _payload_drift(action, old, new):
        return RELAX, "载荷（value/prompt_text）改写未经证明收紧"
    return guard or (NEUTRAL, "步骤附属字段调整")


def _greedy_align(old_items: List[dict], new_items: List[dict],
                  key: str) -> Tuple[List[Tuple[int, int]], List[int], List[int]]:
    """按 key 值保序贪心配对；未配对的下标各自剩余（删/增）。"""
    pairs: List[Tuple[int, int]] = []
    used_new: set = set()
    for i, old in enumerate(old_items):
        want = str(old.get(key) or "") if isinstance(old, dict) else ""
        for j in range(len(new_items)):
            if j in used_new:
                continue
            new = new_items[j]
            got = str(new.get(key) or "") if isinstance(new, dict) else ""
            if want and got == want:
                pairs.append((i, j))
                used_new.add(j)
                break
    old_paired = {i for i, _ in pairs}
    return (pairs,
            [i for i in range(len(old_items)) if i not in old_paired],
            [j for j in range(len(new_items)) if j not in used_new])


def _diff_scenario(old_sc: dict, new_sc: dict,
                   justifications: list) -> List[dict]:
    """单场景 diff → 判定条目（含 B1 合规化 carve-out 整体归并）。"""
    sid = str(new_sc.get("id") or old_sc.get("id") or "?")
    entries: List[dict] = []

    def _add(target: Optional[str], classification: str, note: str,
             detail: str = "", destructive_removal: bool = False) -> None:
        entry = {
            "scenario_id": sid,
            "target": target,
            "classification": classification,
            "note": note,
            "detail": detail,
        }
        if destructive_removal:
            # B1 carve-out 归并定位的结构化标记：归并按此键过滤，不依赖
            # note 中文文案子串（措辞改动不得静默漂移机械门判定）。
            entry["destructive_removal"] = True
        entries.append(entry)

    # 场景级字段：kind 重定义 = relax；depends_on 依赖收窄 = relax（前置
    # 断言链不再执行，间接回归面收窄）；其余标量字段变化视为注记/编排
    if str(old_sc.get("kind") or "") != str(new_sc.get("kind") or ""):
        _add(None, RELAX,
             f"场景 kind 重定义（{old_sc.get('kind')}→{new_sc.get('kind')}）")
    removed_deps = sorted(_scenario_dep_set(old_sc)
                          - _scenario_dep_set(new_sc))
    if removed_deps:
        _add(None, RELAX,
             "depends_on 前置依赖收窄（移除：" + "、".join(removed_deps)
             + "）——前置断言链不再执行，间接回归面收窄")

    old_assertions = [a for a in old_sc.get("assertions") or []
                      if isinstance(a, dict)]
    new_assertions = [a for a in new_sc.get("assertions") or []
                      if isinstance(a, dict)]
    pairs, old_left, new_left = _greedy_align(old_assertions,
                                              new_assertions, "type")
    for i, j in pairs:
        cls, note = _compare_assertion(old_assertions[i], new_assertions[j])
        if cls == RELAX:
            code = (_inline_justification_code(new_assertions[j])
                    or _is_justified(sid, f"assertions[{i}]", justifications))
            if code:
                _add(f"assertions[{i}]", NEUTRAL,
                     f"放宽获准（正当性码 {code}）")
                continue
        _add(f"assertions[{i}]", cls, note)
    for i in old_left:
        code = _is_justified(sid, f"assertions[{i}]", justifications)
        if code:
            _add(f"assertions[{i}]", NEUTRAL,
                 f"断言删除获准（正当性码 {code}）")
        else:
            _add(f"assertions[{i}]", RELAX, "断言删除（回归面收窄）")
    for j in new_left:
        _add(None, TIGHTEN, f"新增断言（assertions[{j}]）")

    old_steps = [s for s in old_sc.get("steps") or [] if isinstance(s, dict)]
    new_steps = [s for s in new_sc.get("steps") or [] if isinstance(s, dict)]
    spairs, s_old_left, s_new_left = _greedy_align(old_steps, new_steps,
                                                   "action")
    # 配对下标交叉 = 场景内步骤顺序重排（如 [navigate, click]→[click,
    # navigate]：每对内容相同判 neutral，重排本身不产任何条目即整体放行
    # ——执行顺序变更可翻转 mock 安装与写请求副作用先后，属回归面收窄
    # 形态）。配对按 old 下标升序产出，相邻对 new 下标回退即存在交叉，
    # 按 relax 出账拒（宁误拒不误放）。
    for k in range(1, len(spairs)):
        if spairs[k][1] < spairs[k - 1][1]:
            _add(None, RELAX, "步骤顺序重排（配对下标交叉，执行顺序变更未经"
                              "证明收紧）")
            break
    removed_destructive_only = True
    for i in s_old_left:
        if _is_destructive_form_step(old_steps[i]):
            # carve-out 候选：先记 relax，场景级合规化成立时整体归并为中性
            _add(f"steps[{i}]", RELAX,
                 "移除破坏性形态步骤（R1 位置点击改状态/R3 批量破坏确认）",
                 destructive_removal=True)
        else:
            removed_destructive_only = False
            code = _is_justified(sid, f"steps[{i}]", justifications)
            if code:
                _add(f"steps[{i}]", NEUTRAL,
                     f"步骤删除获准（正当性码 {code}）")
            else:
                _add(f"steps[{i}]", RELAX, "步骤删除")
    for j in s_new_left:
        cls, note = _classify_added_step(new_steps[j])
        _add(None, cls, note)
    for i, j in spairs:
        cls, note = _compare_step(old_steps[i], new_steps[j])
        if cls == RELAX:
            code = (_inline_justification_code(new_steps[j])
                    or _is_justified(sid, f"steps[{i}]", justifications))
            if code:
                _add(f"steps[{i}]", NEUTRAL,
                     f"放宽获准（正当性码 {code}）")
                continue
        _add(f"steps[{i}]", cls, note)

    # B1 合规化 carve-out（design D2）：diff 仅由破坏性形态步骤移除构成、
    # 无新增生产端点、无未获准断言放宽 → 整体中性（合规化 ≠ 放宽）。
    removals = [e for e in entries
                if e["target"] and str(e["target"]).startswith("steps[")
                and e["classification"] == RELAX
                and e.get("destructive_removal")]
    removal_ids = {id(e) for e in removals}
    other_relaxes = [e for e in entries if e["classification"] == RELAX
                     and id(e) not in removal_ids]
    new_endpoints = _scenario_endpoints(new_sc)
    old_endpoints = _scenario_endpoints(old_sc)
    if (removals and not other_relaxes and removed_destructive_only
            and new_endpoints <= old_endpoints):
        for e in removals:
            e["classification"] = NEUTRAL
            e["note"] += "（B1 合规化 carve-out：无新增生产端点，整体中性）"
        entries.append({
            "scenario_id": sid, "target": None, "classification": NEUTRAL,
            "note": "B1 合规化 carve-out 成立：破坏性形态步骤移除且无新增"
                    "生产端点，场景整体中性",
            "detail": "",
        })
    return entries


# ── 入口 ─────────────────────────────────────────────────────────────────

def _scenario_list(scenarios) -> List[dict]:
    if isinstance(scenarios, dict):
        scenarios = scenarios.get("scenarios") or []
    if not isinstance(scenarios, list):
        return []
    return [s for s in scenarios if isinstance(s, dict)]


def prove_scenario_fix(old_scenarios, new_scenarios,
                       justifications=None) -> ProverVerdict:
    """语义保持证明（纯函数，确定性三分类）。

    Args:
        old_scenarios: 修复前场景集（list 或 ``{"scenarios": [...]}`` 包装）。
        new_scenarios: 修复后场景集（同形态）。
        justifications: 正当性申报列表，每条
            ``{"scenario_id", "code", "target"?}``——``code`` 须在
            ``JUSTIFICATION_CODE_ANCHORS`` 白名单内；``target`` 缺省豁免
            该场景全部条目。断言/步骤也可内联
            ``justification_code`` 键（双通道等价）。

    Returns:
        ProverVerdict：``outcome="pass"`` 当且仅当无未获准 relax。
    """
    old_list = _scenario_list(old_scenarios)
    new_list = _scenario_list(new_scenarios)
    entries: List[dict] = []
    # 畸形条目保守兜底（宁误拒不误放）：非 dict 条目被 _scenario_list 静默
    # 过滤、id 缺失/重复的条目折叠进同一映射键写覆盖读——被吞掉的条目既
    # 不入成对 diff 也不产「场景删除」条目，静默缩小证明面，显式按 relax
    # 出账拒。
    for side, payload, lst in (("修复前", old_scenarios, old_list),
                               ("修复后", new_scenarios, new_list)):
        # 包装形状错误同型兜底：dict 包装缺 scenarios 键（或键值非列表）会
        # 被 _scenario_list 折算为空集——旧侧误判空集会把全部新场景当
        # 「新增=tighten」放行（误放），与文件头「宁误拒不误放」取向相反，
        # 显式按 relax 出账拒。
        if isinstance(payload, dict) and not isinstance(
                payload.get("scenarios"), list):
            entries.append({
                "scenario_id": f"{side}scenes[*]",
                "target": None, "classification": RELAX,
                "note": "dict 包装缺少 scenarios 键或键值非列表（被折算空集"
                        "后整侧逃逸对账）按放宽拒",
                "detail": "",
            })
        # 顶层 payload 形态非法同型兜底：既非 dict 包装也非列表的入参
        # （str/None/int 等标量）同样被 _scenario_list 折算为空集——旧侧
        # 折算空集会把全部新场景当「新增=tighten」放行（误放），与文件头
        # 「宁误拒不误放」取向相反，显式按 relax 出账拒。
        if not isinstance(payload, (dict, list)):
            entries.append({
                "scenario_id": f"{side}scenes[*]",
                "target": None, "classification": RELAX,
                "note": "顶层 payload 形态非法（非 dict 包装亦非列表，被折算"
                        "空集后整侧逃逸对账）按放宽拒",
                "detail": "",
            })
        raw = payload.get("scenarios") if isinstance(payload, dict) else payload
        for idx, item in enumerate(raw if isinstance(raw, list) else []):
            if not isinstance(item, dict):
                entries.append({
                    "scenario_id": f"{side}scenes[{idx}]",
                    "target": None, "classification": RELAX,
                    "note": "场景条目非 dict（被过滤静默逃逸对账）按放宽拒",
                    "detail": "",
                })
        seen_ids: Dict[str, int] = {}
        for idx, s in enumerate(lst):
            sid = str(s.get("id") or "")
            if not sid:
                entries.append({
                    "scenario_id": f"{side}scenes[{idx}]",
                    "target": None, "classification": RELAX,
                    "note": "场景条目缺失 id（折叠进空串键互相覆盖，无法成对"
                            "对账）按放宽拒",
                    "detail": "",
                })
            elif sid in seen_ids:
                entries.append({
                    "scenario_id": sid,
                    "target": None, "classification": RELAX,
                    "note": f"场景 id 重复（{side}scenes[{seen_ids[sid]}]/"
                            f"scenes[{idx}]，映射折叠互相覆盖）按放宽拒",
                    "detail": "",
                })
            else:
                seen_ids[sid] = idx
    old_map = {str(s.get("id") or ""): s for s in old_list}
    new_map = {str(s.get("id") or ""): s for s in new_list}
    for sid in sorted(set(old_map) - set(new_map)):
        code = _is_justified(sid, None, justifications)
        if code:
            entries.append({
                "scenario_id": sid, "target": None,
                "classification": NEUTRAL,
                "note": f"场景删除获准（正当性码 {code}）", "detail": "",
            })
        else:
            entries.append({
                "scenario_id": sid, "target": None,
                "classification": RELAX,
                "note": "场景删除（回归面收窄）", "detail": "",
            })
    for sid in sorted(set(new_map) - set(old_map)):
        entries.append({
            "scenario_id": sid, "target": None,
            "classification": TIGHTEN, "note": "新增场景（覆盖面扩展）",
            "detail": "",
        })
    for sid in sorted(set(old_map) & set(new_map)):
        entries.extend(_diff_scenario(old_map[sid], new_map[sid],
                                      justifications))
    unjustified = tuple(e for e in entries if e["classification"] == RELAX)
    outcome = "pass" if not unjustified else "reject"
    return ProverVerdict(
        outcome=outcome,
        entries=tuple(entries),
        unjustified=unjustified,
    )


if __name__ == "__main__":
    import sys
    if len(sys.argv) != 3:
        print("用法：python3 -m core.verify_engine.scenario_semantics "
              "<old.json> <new.json>", file=sys.stderr)
        raise SystemExit(2)
    import json
    from pathlib import Path

    with open(sys.argv[1], encoding="utf-8") as f:
        old = json.load(f)
    with open(sys.argv[2], encoding="utf-8") as f:
        new = json.load(f)
    verdict = prove_scenario_fix(old, new)
    print(verdict.to_summary())
    raise SystemExit(0 if verdict.passed else 1)
