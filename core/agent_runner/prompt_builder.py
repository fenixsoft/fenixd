"""prompt_builder.py — PromptBuilder：Agent 提示词构建。

通用 prompt 主体文件化（add-agent-prompt-files D1）：全部
AGENT_PROMPT_FILES 白名单类型的静态主体存于框架根
agents/<agent-type>.md（唯一真相，无内置副本），加载时以
str.replace 填充路径类占位符（{spec_name}/{spec_dir}/{scenarios_path}/
{result_path}/{report_path}/{progress_path}，administrator 另有困境信号
字段占位符）；不用 str.format——prompt 正文含大量 {} JSON 示例。条件动态段
（REPLAN 反馈、断点续跑、上轮 error、遗产、场景冻结、交互契约、复核清单、
verdict 退回）仍由代码按状态追加。文件缺失派发显式报错。
跨域依赖（state_machine/worktree_manager/验证进度读取等）经门面回引
self._pm，不在本组件持有状态。
"""

from core.timelib import now_local
from core.git_base_branch import resolve_base_branch
# verify-progress 路径成分净化单源（code-review item 9665956bd581）：下方
# verdict 拒绝闭环三处注入段的读点必须与写方（verdict_evidence.
# _spec_dir_component / verify_engine.judge_files / 引擎 _save_report）同走
# safe_component，病理 spec 名（含 ``/``、``..`` 等）时读点才与落盘目录一致。
# path_safety 只依赖标准库、不反向依赖，模块级导入无环。
from core.verify_engine.path_safety import safe_component
import json
import logging
import re
from pathlib import Path

# 框架根（与 core/spec_gen.py SCHEMA_DIR 同型推导）；agents/ 提示词目录
FRAMEWORK_ROOT = Path(__file__).resolve().parents[2]
AGENT_PROMPT_DIR = FRAMEWORK_ROOT / "agents"

# 可传播到 Fenix Harness 已挂载 handler 的结构化日志器（与 pm_engine.spec_integrity 同型）
_logger = logging.getLogger("fenixd.agent_runner.prompt_builder")

# 未解析占位符扫描（add-code-review-auto-fix）：填充后残留的 {snake_case} 记
# warning——模板笔误/重命名占位符、条件键未注入（如非 verifier/fast-track 的
# progress_path）原样留在派发提示词属 fail-open，静默丢失预期注入。
# 字符类含数字（code-review item 791453120270）：{step_1}/{v2_path} 类含数字
# 占位符的笔误/重命名残留同样要触发告警；首字符仍限字母/下划线，纯数字
# 花括号字面量（如 {1}）不落入扫描。
_PLACEHOLDER_RE = re.compile(r"\{[a-z_][a-z0-9_]*\}")

# ── add-dsh-adapter-integration 6.1：{harness_notes} 占位符的 claude 注入值 ──
# 非交互契约段与长任务等待节里 claude 行为模型描述的原文单源：claude 通道
# 注入本常量后与改造前逐字节一致（快照测试 test_prompt_harness_notes.py
# 锁定）；dsh 通道由 DshAdapter.harness_notes() 注入 headless 行为模型——
# 两通道 prompt 差异全部收敛在 harness_notes 替换位（design D6）。
CLAUDE_HARNESS_NOTES = "`claude -p`"

# 全部 agent 类型 → 提示词文件名（agent-type 白名单的单一来源，Dashboard 端点复用）
# add-daily-self-review：新增 self-review（每日自省）类型。
# add-deliverable-declaration-triage：新增 dispute-judge（交付物缺件 LLM 终审）类型。
# add-framework-self-evolution：新增 evolution（框架自进化复核）类型。
# add-spec-review-gate：新增 spec-review（SPEC 方案评审）类型。
# add-code-review-agent-and-quality-tab：新增 code-review（周期性仓库级代码审查）类型。
AGENT_PROMPT_FILES = {
    "implementer": "implementer.md",
    "verifier": "verifier.md",
    "planner-plan": "planner-plan.md",
    "planner-judge": "planner-judge.md",
    "fast-track": "fast-track.md",
    "administrator": "administrator.md",
    "self-review": "self-review.md",
    "dispute-judge": "dispute-judge.md",
    "evolution": "evolution.md",
    "spec-review": "spec-review.md",
    "code-review": "code-review.md",
    # add-code-review-auto-fix：新增 code-fix（自动修复车道 agent，可改码）。
    "code-fix": "code-fix.md",
    # add-arbiter-lane：新增 arbiter（全局决策者车道——冻结/升级事件自动
    # 派发的跨车道验尸者，agents/arbiter.md 载权限红线与处置白名单）。
    "arbiter": "arbiter.md",
}

# code-fix prompt {items} 注入字段白名单（09-23 提速）：台账原始行的框架
# 字段（project/review_id/review_kind/reviewed_at/spec/status/spec_name/
# fingerprint 等）对修复 agent 无用，注入只会稀释注意力与放大 prompt——
# 只保留定位与判定所需字段；None/缺失字段整键剔除。
_CODE_FIX_ITEM_FIELDS = (
    "item_id", "file", "line", "severity", "category",
    "title", "description", "suggestion",
)

# 空 items 告警进程级去重集合（evo-fix-fastlane-items-dispatch 1.3）：同一
# 派发源（键 = 构造入参 run_id，fastlane 路径实为 spec 标识）只 WARNING 一次，
# 防重派风暴刷屏；触顶裁剪防长驻进程集合无界增长。
_EMPTY_FASTLANE_ITEMS_WARNED: set = set()
_EMPTY_FASTLANE_ITEMS_WARNED_CAP = 512


def _warn_empty_fastlane_items_once(key: str, dispatch_source: str) -> None:
    """items 空但派发方声明存在待修失败场景时的 WARNING 留痕（进程级去重）。

    消灭静默空转（evo-fix-fastlane-items-dispatch 1.3）：fastlane 经 detail
    顶层键 ``has_failed_scenarios`` 声明存在待修失败场景，items 却为空说明
    转单链路失效（历史形态：code-fix 载具恒拿 "[]" 白烧 run 且 run 归档
    thinking 自证「The items list is empty」）。触发面以 fastlane 派发为限
    ——其余 code-fix 消费面（code-review-fix 台账批、maintenance 车道）有意
    不带 items 属正常形态，不注入该顶层键即不告警、零误报。
    """
    if key in _EMPTY_FASTLANE_ITEMS_WARNED:
        return
    if len(_EMPTY_FASTLANE_ITEMS_WARNED) >= _EMPTY_FASTLANE_ITEMS_WARNED_CAP:
        _EMPTY_FASTLANE_ITEMS_WARNED.clear()
    _EMPTY_FASTLANE_ITEMS_WARNED.add(key)
    _logger.warning(
        "code-fix prompt items 为空但派发方声明存在待修失败场景"
        "（source=%s，spec/run=%s）——items 注入回退为空清单，修复条目转单"
        "疑似失效，请核查 fastlane 转单链（evo-fix-fastlane-items-dispatch"
        " 1.3 留痕）",
        dispatch_source or "unknown",
        key,
    )


def _str_field(value) -> str:
    """占位符填充前的字符串归一：dict/list 序列化为 JSON 串。

    占位符填充走 ``str.replace``，非字符串值会抛
    ``TypeError: replace() argument 2 must be str, not dict``。信号字段
    （尤其 ``evidence``）来自多条路径，历史/直发记录可能是结构化值。
    """
    if value is None or isinstance(value, str):
        return value or ""
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value)


# administrator 信号 evidence 注入防御性体量上限
# （evo-fix-stray-escalation-evidence-budget 1.2/R2）：任意信号类型的
# evidence 值超过该字符数时 fail-open 截断（截断优于拒绝）并附「已截断」
# 注记，保证注入后提示词长度有界——2026-10-24 事故 6.6MB evidence 撑爆
# Administrator 处置提示词（API 400 prompt_too_long 首轮即拒）的装配侧
# 兜底，对存量肥大历史信号同样生效。截断发生在 ``_fill_and_scan_placeholders``
# 单趟填充之前；注记为纯文本、不含占位符字面量（``_PLACEHOLDER_RE`` 形态），
# 残留扫描告警语义不变。
ADMIN_SIGNAL_EVIDENCE_MAX_CHARS = 200_000


def _bounded_evidence(text: str) -> str:
    """{evidence} 注入值体量上限单源：超限 fail-open 截断＋注记。

    上限内原样返回（与既有输出逐字节一致）；超限截断并追加
    「[evidence 已截断：原 N 字符]」注记——注记锚定在截断点尾部，
    Administrator 可感知证据缩水，全量明细经注册表/落盘记录追溯。
    """
    if len(text) <= ADMIN_SIGNAL_EVIDENCE_MAX_CHARS:
        return text
    return (
        text[:ADMIN_SIGNAL_EVIDENCE_MAX_CHARS]
        + f" [evidence 已截断：原 {len(text)} 字符]"
    )


def _safe_json_text(value) -> str:
    """信号载荷 JSON 序列化 fail-open（code-review item d1e0e8ead6b0）。

    ``default=str`` 只兜底不可序列化的值、不作用于 dict 键——载荷含 tuple
    等非基本类型键时 ``json.dumps`` 抛 TypeError，沿 _fill_placeholders →
    _build_prompt 冒泡会中止整次派发。与 _str_field 同型收口：序列化失败
    回空串零注入，兑现「信号注入失败不阻断派发」。
    """
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return ""


def _str_id_list(value) -> list:
    """字符串 id 列表归一：非 list 脏值作废回空 list，成员强转 str 并剔除空值。

    code-review item 7673c27f0dd8：scenario_ids / requeue_scenario_ids 等
    被拒场景清单由框架落盘 JSON 读取（_load_json_lenient），上游回归可能
    落字符串/标量——join 按单字符迭代把场景清单渲染成逐字符畸形注入文本，
    标量更会抛 TypeError 中断 prompt 构建。与 conflict_paths（item
    7387ef13061b）、failed_ids 的 isinstance list 防御同口径。
    """
    if not isinstance(value, list):
        return []
    return [str(s) for s in value if s]


def _load_json_lenient(path) -> object | None:
    """宽松 JSON 读取共享 helper：读文件 + json.loads，缺失/不可读/损坏 → None。

    code-review item 55833364d23c：「JSON 损坏 → 空串零注入」兜底契约
    （OSError/json.JSONDecodeError/UnicodeDecodeError/RecursionError 四元组 +
    「RecursionError：超深嵌套 JSON 非 JSONDecodeError 子类（对齐 result_gate
    同口径）」注释）曾在 8 处逐字手写并并存两套等价写法，新增段落易再漂移
    （_impl_diagnosis_section 漏 RecursionError 即同族漂移实例）。统一收敛到
    本 helper：四元组任一命中返回 None，调用方按各自降级语义兜底（多为
    「None 即空串零注入」单行）；顶层形状判定（isinstance）仍留在调用方。
    UnicodeDecodeError / json.JSONDecodeError 均为 ValueError 子类，显式列出
    仅为口径自文档（对齐 result_gate 同口径）。
    """
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (
        OSError, json.JSONDecodeError, UnicodeDecodeError, RecursionError
    ):
        return None


def _vp_read_path(project_root, spec_name: str, filename: str) -> Path:
    """verify-progress 净化目录读点路径单源（code-review item fad934bce7e6）。

    封装 ``.fenix/verify-progress/<safe_component(spec_name)>/<filename>``
    读点拼接：该模式曾在约十处逐字手写、历史上多处漏 safe_component
    （item 178aec94817f / 694d1d7ac13f / 9665956bd581 / c6d32fd8ff1e 逐一
    补修），每新增读点重写一遍净化拼接、漏写即病理 spec 名下写读分裂、
    注入静默失效。读点统一调本 helper（与 planner_result_path /
    spec_review_result_path 的单源纪律同型）；写侧与有意不净化族
    （planner_result_path、{progress_path} 裸 spec_name 拼接，item
    e978a64adde2）不在收敛范围。
    """
    return (
        Path(project_root)
        / ".fenix"
        / "verify-progress"
        / safe_component(spec_name)
        / filename
    )


def _render_mode_section(root) -> tuple[str, str]:
    """arbiter 处置哲学模式段渲染（文案与谓词单源，add-arbiter-blacklist-
    disposition 4.2）。

    委托 ``arbiter_blacklist.render_mode_sections``；import/渲染故障按空串
    降级（fail-open：缺段 = prompt 无禁项注入，模型按保守习惯处置，机械门
    是唯一防线不受影响）。返回 (mode_section, writable_surface_note)。
    """
    try:
        from core.pm_engine.arbiter_blacklist import render_mode_sections

        sections = render_mode_sections(root)
        return sections.get("mode_section", ""), \
            sections.get("writable_surface_note", "")
    except Exception:  # noqa: BLE001 — 渲染故障按空段降级
        return "", ""


# 续审接管条件段剥除（add-review-early-exit-takeover 3.3/D4）：无接管时把
# agents/code-review.md 的「续审接管（条件式）」段整段移除（含
# {takeover_plan_path} 占位符行），保证填充后的 prompt 与无接管形态逐字节
# 一致（既有 prompt 契约测试对无占位符形态有 verbatim 断言）。段边界以模板
# 内固定的相邻标题锚定：起点「### 续审接管（条件式）」，终点下一「### 」
# 小节标题；模板重排该段时本正则与契约测试同步跟改。
_CODE_REVIEW_TAKEOVER_SECTION_RE = re.compile(
    r"\n\n### 续审接管（条件式）\n.*?(?=\n\n### )", re.S
)


def _strip_code_review_takeover_section(template: str) -> str:
    """剥除 code-review 模板的「续审接管（条件式）」段（无接管形态单源）。

    只在 detail 未携带接管计划路径时调用（普通周期 run 常态）；剥除结果
    与该段加入前的模板逐字节一致（段以 ``\\n\\n### `` 前缀插入，剥除把前缀
    与段体一并移走、下一小节标题原样保留）。
    """
    return _CODE_REVIEW_TAKEOVER_SECTION_RE.sub("", template)


def _single_pass_replace(template: str, values: dict[str, str]) -> str:
    """单趟多模式占位符填充：dict→compiled alternation，一次 re.sub 扫完。

    逐键 str.replace 是缺陷模式（code-review item 7975ab14dbe7）：会把上一键
    的替换结果作为下一键的替换对象——先注入的值（来自用户数据或 LLM 产物，
    常嵌入 {result_path}/{out_path} 等占位符字面量）被后续键二次替换、污染
    注入内容。re.sub 单趟扫描永不重扫替换文本，杜绝二次替换；不用
    str.format——prompt 正文含大量 {} JSON 示例。统一填充入口：主路径
    _fill_placeholders 与四条独立构建路径共用同一实现，防多份漂移。
    """
    if not values:
        return template
    # 长键优先参与匹配：Python re 的 alternation 按书写顺序取首个命中而非最长
    # 命中，互为前缀的键（如 {out_path} 与 {out_path2}）短键在前会把长占位符
    # 截断替换、静默污染注入内容。按键长度降序排序杜绝前缀遮蔽（同长键互不为
    # 前缀，次序无关）。
    return re.compile(
        "|".join(re.escape(k) for k in sorted(values, key=len, reverse=True))
    ).sub(lambda m: values[m.group(0)], template)


def _fill_and_scan_placeholders(
    template: str,
    values: dict[str, str],
    agent_type: str,
    context_id: str,
    label: str = "run_id",
    template_name: str | None = None,
) -> str:
    """独立构建路径与主路径共用收尾：单趟填充 + 未解析占位符残留双通道判别。

    code-review item ebd39ad068f3：self-review/evolution/code-review/code-fix
    四条独立构建路径（不走 _fill_placeholders）原先各自 _single_pass_replace
    后直接返回，仅 code-review 有残留扫描——模板漂移导致的注入静默丢失在
    其余三条车道不可见，与 add-code-review-auto-fix 的 fail-open 可观测口径
    不齐。统一收尾：独立路径用默认 label="run_id"（context_id 传 run
    token），主路径 _fill_placeholders 传 label="spec"（context_id 传
    spec_name）——同一收尾不再维护两份手写扫描拷贝。

    双通道判别（evo-improve-placeholder-scan-discrimination D1）：残留扫描
    拆两段，分清「模板骨架真漂移」（值得告警）与「注入值字面量」（合法文本）：

    - 通道一（模板侧真漂移）：填充前对模板骨架扫描（findall(template)）与
      values 键集作差——模板引用了构建方未填充的占位符，保留 WARNING 且消息
      补模板名（template_name，由 AGENT_PROMPT_FILES[agent_type] 导出），
      可直达模板文件；扫描覆盖面与 AGENT_PROMPT_FILES 白名单同步（实测
      零漂移），无需预置豁免机制。
    - 通道二（注入值字面量）：填充后残差扣除模板侧已告警键——注入值文本
      （code-review 台账引用的源码片段 f-string「{e}」、URL 模板「&doc=${doc}」
      等）里的花括号字面量是合法内容，降为 INFO 计数不再打 WARNING（历史
      WARNING 无人消费且字面量键名回流下游形成自指噪音）。

    template_name keyword 缺省 None 时退化为单通道现行为（全残差 WARNING、
    无通道判别），不破坏潜在非白名单调用方；填充行为保持无条件 return out
    不阻断派发。边界注记（评审修补）：注入值字面量与模板真漂移同键时，残差
    扣除 template_leftover 会把该字面量一并归入模板通道——仅多计一条
    WARNING，无 INFO 漏报，亦不影响返回值，保守方向可接受，不预置消歧机制。
    另一边界（code-review item 72a80eb4d715）：注入值文本内嵌与本次填充键
    同名的占位符字面量时（如 evidence 值含「{result_path}」且该键本轮确被
    填充），单趟替换后该字面量原样残留，却被 value_keys 作差减掉——通道一/
    二双双失明。下方对注入值原始文本单独扫描求交，命中键以 INFO
    （injected_literal_shadowed）留痕补口；仍不进 WARNING、不影响返回值
    （残留是注入值合法组成，方向保守）。
    """
    out = _single_pass_replace(template, values)
    value_keys = set(values)
    if template_name is None:
        # 向后兼容：未传模板标识的调用方退化单通道现行为（不判别通道）。
        leftover = sorted(set(_PLACEHOLDER_RE.findall(out)) - value_keys)
        if leftover:
            _logger.warning(
                "提示词占位符未解析（模板漂移，注入内容可能静默丢失）: "
                "agent=%s %s=%s leftover=%s",
                agent_type,
                label,
                context_id,
                leftover,
            )
        return out
    # 通道一：模板骨架真漂移（填充前扫描，与 values 键集作差）。
    template_leftover = set(_PLACEHOLDER_RE.findall(template)) - value_keys
    # 通道二：注入值字面量（填充后残差扣除模板侧已告警键）。
    injected_literals = (
        set(_PLACEHOLDER_RE.findall(out)) - value_keys - template_leftover
    )
    if template_leftover:
        _logger.warning(
            "提示词占位符未解析（模板漂移，注入内容可能静默丢失）: "
            "agent=%s template=%s %s=%s leftover=%s",
            agent_type,
            template_name,
            label,
            context_id,
            sorted(template_leftover),
        )
    if injected_literals:
        _logger.info(
            "提示词占位符字面量（注入值合法文本，不计模板漂移）: "
            "agent=%s template=%s %s=%s count=%s",
            agent_type,
            template_name,
            label,
            context_id,
            len(injected_literals),
        )
    # 盲区补口（code-review item 72a80eb4d715）：注入值原始文本内嵌与填充键
    # 同名的占位符字面量时，单趟替换后原样残留却被上方 value_keys 作差减掉
    # ——通道一/二均不可见。对注入值原始文本单独扫描与 value_keys 求交，
    # 命中键以 INFO 留痕；方向保守，不计 WARNING、不影响返回值。
    shadowed: set = set()
    for _raw in values.values():
        if isinstance(_raw, str):
            shadowed |= value_keys.intersection(_PLACEHOLDER_RE.findall(_raw))
    if shadowed:
        _logger.info(
            "提示词注入值字面量与填充键同名（injected_literal_shadowed，残留原样保留，仅留痕）: "
            "agent=%s template=%s %s=%s shadowed=%s",
            agent_type,
            template_name,
            label,
            context_id,
            sorted(shadowed),
        )
    return out


def planner_result_path(project_root, spec_name: str, agent_type: str) -> Path:
    """planner 阶段产物结果文件路径（add-judge-artifact-gate D1，注入/校验同源）。

    - planner-judge 结果文件 = ``<vp_dir>/.fenix-run-result.json``
    - planner-plan  场景集   = ``<vp_dir>/test_scenarios.json``

    prompt_builder 注入侧（{result_path}/{scenarios_path} 占位符）与 runner 产物
    硬门校验侧共用同一计算，避免双实现漂移；其余 agent 类型无 planner 产物契约，
    调用即 ValueError（fail-fast，防误用）。

    一致性边界（code-review item 75b7205fa2f7）：本族路径有意不做 safe_component
    净化——prompt 注入（{result_path}/{scenarios_path}）、agent 写侧与产物硬门
    校验（result_gate / runner 遗留清理）三方均复用本函数同源计算，病理 spec 名
    下路径仍三方自洽；同目录树内与 safe_component 净化族（report.json 等）的
    目录分裂系跨族并存、双侧各自自洽。若未来收敛净化，MUST 在本函数单点改
    （三方自动同步），勿在调用点各自拼路径。
    """
    vp_dir = Path(project_root) / ".fenix" / "verify-progress" / spec_name
    if agent_type == "planner-judge":
        return vp_dir / ".fenix-run-result.json"
    if agent_type == "planner-plan":
        return vp_dir / "test_scenarios.json"
    raise ValueError(f"planner_result_path 仅支持 planner-judge/planner-plan，收到 '{agent_type}'")


# planner 裁决结果文件顶层 status 白名单（fix-verdict-read-failclosed D3）。
# runner 产物硬门（_check_agent_result_artifact）与 pm_engine 读侧
# （_read_verifier_result）共用此单一来源——白名单外取值（如 implementer 共享
# 文件残留的 "success"/"error"）一律不得视作合法裁决。语义错位 status 若被
# 读侧当作 verified 放行即历史 fail-open 事故（add-verify-contract-autodraft）。
# 注意：verifier 裁决读取器（core/pm_engine/verification/report_gate.
# _read_verifier_result）亦消费本常量作裁决白名单；PLANNER 前缀系历史命名
# （状态族单一来源落在 prompt_builder），给 verifier 增删专属 status 同样改
# 此处，勿在验证侧另立词表。
PLANNER_RESULT_STATUS_WHITELIST = (
    "verified",
    "bug-found",
    "plan-ready",
    "scenario-repaired",
)

# 评审结果 status 白名单（add-spec-review-gate）
SPEC_REVIEW_RESULT_STATUS_WHITELIST = (
    "approved",
    "repaired",
    "rejected",
)

# ── 验收偏差上报契约（evo-add-acceptance-deviation-reporting 1.2/2.1）────────
# impl run 结果 findings 类型白名单与勾选纪律措辞的**单源**：类型常量 / 白名单 /
# 行内注解短语在此定义，result_gate 产物硬门经 import 共用（依赖方向
# result_gate → prompt_builder，反向 import 会成环）。提示词注入段与硬门校验/
# 拒绝文案引用同一常量，新增类型或字段只改此处即两侧同源生效，防漂移。
ACCEPTANCE_DEVIATION_TYPE = "acceptance-deviation"

IMPL_FINDINGS_TYPE_WHITELIST = (
    ACCEPTANCE_DEVIATION_TYPE,  # 验收偏差：{task, literal, substitute, evidence}
    "pending-interaction",  # 待裁决交互（交互契约）
    "deliverable-dispute",  # 交付物异议（声明清单对账）
)

# 任务行内注解短语（1.1 勾选纪律）：替代验收时任务行内 MUST 注明「以 X 替代验收」。
ACCEPTANCE_DEVIATION_ANNOTATION = "替代验收"


def acceptance_deviation_discipline_section() -> str:
    """实现者勾选纪律契约段（_result_gate_section 注入，result_gate 硬门同源）。

    措辞引用模块常量（类型/白名单/注解短语），与 result_gate 的 findings 校验
    及 success∧偏差∈completed_tasks 拒绝文案单源——改措辞只改本函数与常量。
    """
    findings_example = (
        '{"type": "%s", "task": "<任务id>", "literal": "<未满足的字面验收>", '
        '"substitute": "<实际替代方式>", "evidence": "<替代证据路径>"}'
        % ACCEPTANCE_DEVIATION_TYPE
    )
    return (
        "- **任务勾选纪律**：任务字面"
        "验收未满足时**不允许**勾选完成。采用替代验证顶替时**必须**在该任务行内"
        f"注明「以 X {ACCEPTANCE_DEVIATION_ANNOTATION}」，并在结果文件顶层 "
        f"`findings` 数组登记条目 `{findings_example}`，且该任务当轮 "
        "**不允许勾选**，列入 `unfinished` 申报走 partial；success 结果中"
        "偏差任务出现在 `completed_tasks` 会被产物硬门拒绝。规划层按行内注解以"
        "替代方式重出验证场景链后，后续实现轮以替代场景链为该任务验收基准，"
        "达标即可勾选且不再重复登记偏差条目。\n"
    )


def spec_review_result_path(project_root, spec_name: str) -> Path:
    """评审结果文件路径（add-spec-review-gate）。

    返回 <项目根>/.fenix/spec-review/<spec_name>/.fenix-run-result.json

    一致性边界（code-review item 75b7205fa2f7）：本族路径有意不做 safe_component
    净化——注入（{result_path}）、写侧与产物硬门校验（result_gate / runner /
    spec_review）三方均复用本函数同源计算，病理 spec 名下路径仍三方自洽；
    若未来收敛净化，MUST 在本函数单点改（三方自动同步），勿在调用点各自拼路径。
    """
    return Path(project_root) / ".fenix" / "spec-review" / spec_name / ".fenix-run-result.json"


def impl_result_path(wt_path) -> Path:
    """实现者车道（implementer / fast-track）结果文件路径（fix-impl-resultfile-contract-gap D1）。

    返回 ``<worktree>/.fenix-run-result.json``；产物硬门（result_gate）与契约段
    （_result_gate_section）共用——注入/校验同源，与 planner_result_path /
    spec_review_result_path 同款约定。依赖方向 result_gate → prompt_builder 不可反
    （反向必成循环 import，使 test_agent_runner_modules_contract:71 红）。
    """
    return Path(wt_path) / ".fenix-run-result.json"


def project_agents_dir(proot) -> Path | None:
    """项目级 agents 目录 <项目根>/.fenix/agents；解析为通用层时返回 None。

    项目通道永不触碰通用层：仅当 <项目根>/.fenix/agents 经符号链接解析为
    通用层 AGENT_PROMPT_DIR 本身（废弃 .fenix 自引用软链布局）时，读取会
    把通用文件当项目附加叠加、写入会覆盖通用文件——读取返回 None（零注入）、
    写入端点拒绝。普通项目（.fenix 为真实目录，含 Fenix Harness 自身：项目级即
    <root>/.fenix/agents/，与通用层 agents/ 互不相干）不受任何特殊处理。
    模块级函数供 PromptBuilder 与 Dashboard 端点共用同一判定。
    """
    d = Path(proot) / ".fenix" / "agents"
    try:
        if d.resolve() == AGENT_PROMPT_DIR.resolve():
            return None
    except OSError:
        return None
    return d


class PromptBuilder:
    """Agent 提示词构建器（门面 AgentRunner 的组合组件）。"""

    def __init__(self, pm):
        self._pm = pm  # 门面回引（design D3 规则 3：组件 → 门面 单向）

    # ── 通用层文件加载与占位符（add-agent-prompt-files D1）────────────

    def agent_prompt_path(self, agent_type: str) -> Path:
        """agent-type → 提示词文件路径；未知类型抛 ValueError（fail-fast）。"""
        rel = AGENT_PROMPT_FILES.get(agent_type)
        if rel is None:
            raise ValueError(
                f"未知 agent 类型: {agent_type}（合法: {', '.join(sorted(AGENT_PROMPT_FILES))}）"
            )
        return AGENT_PROMPT_DIR / rel

    def _load_agent_template(self, agent_type: str) -> str:
        """加载 agents/<agent-type>.md；文件缺失显式报错，不回退内置副本。"""
        path = self.agent_prompt_path(agent_type)
        if not path.is_file():
            raise FileNotFoundError(
                f"agent 提示词文件缺失: {path} — agents/ 是 prompt 唯一真相，"
                "不回退内置副本（add-agent-prompt-files D1）"
            )
        return path.read_text(encoding="utf-8")

    def _fill_placeholders(
        self, template: str, agent_type: str, spec_name: str, detail: dict | None,
    ) -> str:
        """占位符填充：单趟多模式替换（正文含大量 {} JSON 示例，禁用 str.format）。

        progress_path 语义按 agent 现行为保持：verifier 写
        verify-progress/<spec>.json；fast-track 写 verify-progress/<spec>/<spec>.json。
        administrator 困境信号字段由 detail 注入（其余 agent 文件不含这些占位符）。
        """
        root = self._pm.project_root
        vp_dir = root / ".fenix" / "verify-progress" / spec_name
        sig = detail or {}
        # add-judge-artifact-gate D1：planner 产物路径经 planner_result_path 统一
        # 计算（注入侧与 runner 硬门校验侧同源，防双实现漂移）。{result_path}/
        # {scenarios_path} 值按两类型产物文件名恒定——judge/plan 共用的
        # .fenix-run-result.json 与 test_scenarios.json 同此路径。
        # 四键按 agent_type 白名单装配（code-review item e6a50ee450b3；{report_path}/
        # {judge_attribution_path} 一并纳入 = item 3f3a0b605c32）：仅现状真正引用
        # 它们的模板拿到值（agents/*.md 逐一核对）——{scenarios_path}：
        # planner-plan/planner-judge/fast-track/verifier；{result_path}：
        # planner-plan/planner-judge/spec-review（spec-review 由下方分支按车道
        # 覆写为评审结果路径；fast-track 模板不引用 {result_path}——结果文件落点
        # 在模板内以字面量 .fenix-run-result.json 描述，item 0f3cc16d840f 起不再
        # 预填）；{report_path}：planner-judge/verifier；{judge_attribution_path}：
        # planner-judge。其余类型不预填——未来模板误引用该占位符时键缺失，自然
        # 落入 _fill_and_scan_placeholders 残留扫描告警，不再静默填成主树 planner
        # 产物路径误导 agent。
        values = {
            "{spec_name}": spec_name,
            "{spec_dir}": f"spec/changes/{spec_name}",
            # add-dsh-adapter-integration 6.1/6.2：模板 harness 行为注记统一
            # 占位符化（implementer.md 长任务等待节消费；claude 注入现状原文
            # ——快照零差异；dsh 注入 headless 行为模型）。非路径类注记，
            # 全类型预填安全（残留扫描语义不受影响）。
            "{harness_notes}": self._harness_notes(),
        }
        if agent_type in ("planner-judge", "verifier"):
            # 读点净化与写侧单源（code-review item 546b99ae29b2）：{report_path}
            # 指向引擎 _save_report 落盘位，写方经 safe_component 净化目录成分，
            # 注入值同走 safe_component（vp_dir 另供其余占位符，不在本条目范围内）。
            values["{report_path}"] = str(
                _vp_read_path(root, spec_name, "report.json")
            )
        if agent_type == "planner-judge":
            # add-judge-incremental-attribution：judge 归因产物逐场景条目文件。
            # 读点净化与写侧单源（code-review item 334ea71f5bd9）：直接复用写方/
            # 读方同一函数 judge_files._attribution_path（目录成分经 safe_component），
            # 病理 spec 名下注入值不再以裸 spec_name 指向从未落盘的目录；常规名下
            # safe_component 恒等、路径不变。函数内局部 import（同下方 scenarios
            # 先例）避免模块级拉起 verify_engine 包重依赖。导入/路径计算纳入
            # try（code-review item 8ca00cd8a74a，与 _render_mode_section 同型
            # fail-open）：依赖损坏/循环导入时记 WARNING 并跳过占位符装配（键
            # 缺失自然落入残留扫描告警），不中止派发 prompt 构建。
            try:
                from core.verify_engine.judge_files import _attribution_path

                values["{judge_attribution_path}"] = str(_attribution_path(root, spec_name))
            except Exception as exc:  # noqa: BLE001 — prompt 软约束 fail-open，不阻断派发
                _logger.warning(
                    "judge_files._attribution_path 导入/计算失败，"
                    "{judge_attribution_path} 零注入：%r", exc)
        if agent_type in ("planner-plan", "planner-judge", "fast-track", "verifier"):
            values["{scenarios_path}"] = str(
                planner_result_path(root, spec_name, "planner-plan"))
        # verifier 并入 {result_path} 白名单（admin-evo-refine-midflight-outlier-dims
        # 1793369785 根治，2026-10-30）：verifier 裁决结果文件与 planner-judge 同路径
        # （primary per-spec 裁决位，verifier 派发时 _prewrite_verifier_dispatch_stamp
        # 预写 dispatched 戳、读侧 _read_verdict 见 primary 存在即短路）。原模板仅以
        # 裸相对文件名引用 .fenix-run-result.json、无落位限定，legacy verifier 收尾按
        # 文件系统先例消歧把裁决写到主树项目根（任何读侧都不消费的位置），6/6 全过
        # 的验证轮被 not-produced fail-closed 整轮丢弃（blocked 实证）。读侧收紧时
        # 写侧指令必须同步收紧——绝对路径注入与 planner 车道同源。
        if agent_type in ("planner-plan", "planner-judge", "verifier"):
            values["{result_path}"] = str(
                planner_result_path(root, spec_name, "planner-judge"))
        # 一致性边界（code-review item e978a64adde2）：verifier/fast-track 的
        # {progress_path} 有意走裸 spec_name——注入值与读侧
        # runner._read_verify_progress 及 dashboard 裸读面同源拼接，断点续跑
        # 单源自洽；引擎 _write_progress 对目录成分走 safe_component 净化族，
        # 与本族跨族并存，病理 spec 名下两侧指向不同文件、互不可见（读空即
        # 零注入 fail-open，不阻断派发；正常 kebab-case 名恒等）。若未来收敛
        # 净化 MUST 注入/runner/dashboard 读侧多点同步改，勿单点切。
        if agent_type == "verifier":
            values["{progress_path}"] = str(
                root / ".fenix" / "verify-progress" / f"{spec_name}.json"
            )
        elif agent_type == "fast-track":
            values["{progress_path}"] = str(vp_dir / f"{spec_name}.json")
            # 不预填 {result_path}：fast-track 模板不引用该占位符（item
            # 0f3cc16d840f）——结果文件落点在模板内以字面量 .fenix-run-result.json
            # 描述，收工硬门段由 _result_gate_section 按车道另行注入。
        elif agent_type == "dispute-judge":
            # 交付物缺件 LLM 终审（add-deliverable-declaration-triage D3）：
            # 输入（缺件清单 + spec 语境 + findings + basename 候选）由 dispatch
            # 层落盘，结果契约由 judge 写回（与 planner 结果文件并置、独立命名）。
            # 读点净化与写侧单源（code-review item 07c69f301902）：注入值与最终
            # 消费读侧 adjudication._read_dispute_verdicts 及写侧
            # runner.run_dispute_judge 的 vp_dir 三方同走 safe_component 净化
            # 目录成分（_vp_read_path 单源），病理 spec 名下 judge 按
            # {dispute_result_path} 写盘的裁决文件必落在净化读点内、写读不再
            # 分裂（原裸 spec_name 拼接下消费侧恒读空、裁决等价 unclear 转人工，
            # 注入静默失效）；正常 kebab-case 名 safe_component 恒等、路径不变。
            values["{dispute_input_path}"] = str(
                _vp_read_path(root, spec_name, "dispute_judge_input.json")
            )
            values["{dispute_result_path}"] = str(
                _vp_read_path(root, spec_name, "dispute_judge_result.json")
            )
        elif agent_type == "spec-review":
            # SPEC 方案评审（add-spec-review-gate）；不预填 {state_path}——
            # agents/*.md 无任何模板引用该占位符（item 0f3cc16d840f）。
            values["{result_path}"] = str(spec_review_result_path(root, spec_name))
            # 自动复评上下文（2026-09-15 评审误判事故）：上一轮被否决时 STATE 的
            # error 内携带 blocking 摘要，注入复评 prompt 的「上轮否决结论」段。
            # 复评者据此逐条回答「是前提被证伪（判 blocking）还是文档内部不一致
            # （判 repairable 并就地修）」——把误判自愈在体系内的关键输入。
            # 非复评场景（首次评审）该键为空串，prompt 段指示「首次评审」。
            _prev_rej = ""
            try:
                # 归一口径（code-review item 585fff2270e1）：error 与 evidence 同属
                # 多路径信号字段，结构化脏值直接 startswith 抛 AttributeError 被
                # except 吞掉后「上轮否决结论」段静默丢失——先经 _str_field 归一
                # 再做前缀判断，与 _prev_error_section（1d699dd25240）对齐。
                _err = _str_field(
                    (self._pm.state_machine.read_one(spec_name) or {}).get("error")
                )
                if _err.startswith("spec-review-rejected:"):
                    _prev_rej = _err[len("spec-review-rejected:") :].strip()
            except Exception:  # noqa: BLE001 — 注入失败不得阻断派发
                _prev_rej = ""
            values["{prev_review_rejection}"] = _prev_rej
        # 信号键与路径键同白名单纪律（code-review item 5fb2eb7040e2）：八个信号
        # 键仅 administrator 模板引用（agents/*.md 逐一核对），只对 administrator
        # 装配——其余类型不预填，未来非 admin 模板误写 {description} 等键时自然
        # 落入残留扫描告警，不再被静默填成空串（模板漂移告警不被永久静音）。
        if agent_type == "administrator":
            values.update(
                {
                    # 信号字段统一走 _str_field（历史/直发记录可能是结构化值，非字符串
                    # 到达 str.replace 抛 TypeError 中止整个提示词构建——归一不对称防回归）。
                    "{sig_type}": _str_field(sig.get("signal_type")) or "unknown",
                    "{sig_spec}": _str_field(sig.get("spec")) or spec_name,
                    # 严重度缺失显式标记 unknown（与 sig_type 缺省口径一致）——
                    # 不伪造 "major"，避免向 administrator 注入未经证实的优先级。
                    "{severity}": _str_field(sig.get("severity")) or "unknown",
                    # 同族信号字段与 evidence 同口径截断（code-review item
                    # df8905a6d94f）：description/recommendation/chain_choices
                    # 同为历史/直发信号可携带超大体量文本的注入面（evidence
                    # 2026-10-24 撑爆提示词事故的同构来源），复用单源截断＋注记
                    # 防同型首轮被拒。
                    "{description}": _bounded_evidence(_str_field(sig.get("description"))),
                    "{evidence}": _bounded_evidence(_str_field(sig.get("evidence"))),
                    "{recommendation}": _bounded_evidence(_str_field(sig.get("recommended_action"))),
                    # 旧全局路径 .fenix/admin_disposition.json 已废弃不再读写
                    # （maintenance_runs.py），无 disposition_path 时留空——兜底指向
                    # 废弃位置会把管理员导向永不被告知读取的写入点。
                    "{disp_path}": _str_field(sig.get("disposition_path")),
                    "{dash_script}": f"{root}/.fenix/bin/fenix_dashboard.py",
                    # add-escalation-chain-admin-arbiter 2.2/2.4：链上处置上下文
                    # ——chain_choices 环境运维拍板面子集（JSON 数组字面量，
                    # 单源 choices_for_admin_chain）。非链派发（admin_monitor
                    # 人工唤起通道）该键缺席 → 空串，模板段按「处置面不受限」
                    # 语义叙述，双通道共用同一模板。
                    # 序列化 fail-open（code-review item d1e0e8ead6b0，经
                    # _safe_json_text）：default=str 不作用于 dict 键，非基本
                    # 类型键回空串零注入，模板段按「处置面不受限」语义叙述。
                    "{chain_choices}": (
                        _bounded_evidence(_safe_json_text(sig.get("chain_choices")))
                        if sig.get("chain_choices")
                        else ""
                    ),
                }
            )
        # add-arbiter-lane 3.1：arbiter 模板复用信号七键（{sig_type}/{sig_spec}/
        # {severity}/{description}/{evidence}/{recommendation}/{dash_script}；
        # 较 administrator 少 {disp_path}——arbiter 模板不消费处置路径键，
        # code-review item e2935db5c487）
        # + 车道专属 {report_path}（调查报告实例文件，注入值 = 框架读侧路径
        # 同源防漂移，run_arbiter 硬门读同一路径）与 {run_id}（报告契约段
        # 回填用）。与 admin 同白名单纪律：键仅 arbiter 模板引用。
        if agent_type == "arbiter":
            # 车道惰性导入 fail-open（code-review item 8ca00cd8a74a，与
            # _render_mode_section / planner-judge 分支同族）：pm_engine.arbiter
            # 依赖损坏/循环导入时记 WARNING 并跳过 {report_path} 装配（键缺失
            # 自然落入残留扫描告警），不中止派发 prompt 构建。
            try:
                from core.pm_engine.arbiter import arbiter_report_path
            except Exception as exc:  # noqa: BLE001 — prompt 软约束 fail-open，不阻断派发
                arbiter_report_path = None
                _logger.warning(
                    "arbiter_report_path 导入失败，{report_path} 零注入：%r", exc)

            _arb_run_id = _str_field(sig.get("run_id"))
            # 单次渲染、二元组解包复用（code-review item f452bb0e6810）：
            # 模式段/可写面注记两占位符各自内联调用会把 render_mode_sections
            # 完整执行两次（含模块导入与 root 下渲染 IO），sig 未随信号注入
            # 这两键（非链直派常态）时每轮派发都双倍支付。
            _mode_secs = _render_mode_section(root)
            values.update(
                {
                    "{sig_type}": _str_field(sig.get("signal_type")) or "unknown",
                    "{sig_spec}": _str_field(sig.get("spec")) or spec_name,
                    "{severity}": _str_field(sig.get("severity")) or "unknown",
                    # 与 admin 分支同口径截断（item df8905a6d94f）：信号字段
                    # 不设上限会以未截断形态注入调查 prompt，复现同型故障。
                    "{description}": _bounded_evidence(_str_field(sig.get("description"))),
                    "{evidence}": _bounded_evidence(_str_field(sig.get("evidence"))),
                    "{recommendation}": _bounded_evidence(_str_field(sig.get("recommended_action"))),
                    "{dash_script}": f"{root}/.fenix/bin/fenix_dashboard.py",
                    "{run_id}": _arb_run_id,
                    # 装配随导入成功与否（item 8ca00cd8a74a）：导入失败时键
                    # 缺席 → 残留扫描告警，不静默填空串误导 run_arbiter 硬门
                    # 对账（{report_path} 注入值 = 框架读侧路径，见上方注）。
                    **(
                        {
                            "{report_path}": str(
                                arbiter_report_path(root, _arb_run_id or spec_name)
                            ),
                        }
                        if arbiter_report_path is not None
                        else {}
                    ),
                    # add-escalation-chain-admin-arbiter 3.1：转单载荷注入——
                    # Admin 尝试痕（逐 run 的 run_id/result/error/choice/
                    # handoff_reason 结构化数组）与转单理由进调查 prompt。非
                    # 转单触发（事件/回扫直派）两键为空串，模板段按「无链上
                    # 前科」语义叙述，单/双通道共用同一模板。
                    # 同 {chain_choices} 口径（item d1e0e8ead6b0）：序列化失败
                    # 回空串零注入，不中止 arbiter prompt 构建。
                    "{chain_trail}": (
                        _bounded_evidence(_safe_json_text(sig.get("admin_trail")))
                        if sig.get("admin_trail")
                        else ""
                    ),
                    # 同口径截断（code-review item 195290d0621c）：admin LLM
                    # 自由文本无长度上限，失控超长 handoff_reason 未截断进调查
                    # prompt 复现 evidence 撑爆提示词同型首轮 API 400 拒绝。
                    "{handoff_reason}": _bounded_evidence(
                        _str_field(sig.get("admin_handoff_reason"))
                    ),
                    # add-arbiter-blacklist-disposition 4.2：处置哲学模式段
                    # （黑名单禁项/救回工具箱/回滚态升级偏向）与红线 2 可写面
                    # 注记——文案与谓词单源（arbiter_blacklist 渲染函数），
                    # sig 提供值（run_arbiter 注入）优先、缺省取上方单次渲染
                    # 结果兜底（item f452bb0e6810：不重复执行渲染）。
                    "{disposition_mode_section}": (
                        _str_field(sig.get("disposition_mode_section"))
                        or _mode_secs[0]
                    ),
                    "{writable_surface_note}": (
                        _str_field(sig.get("writable_surface_note"))
                        or _mode_secs[1]
                    ),
                }
            )
        # 一次性多模式替换（code-review item 7975ab14dbe7）：逐键 str.replace 会把
        # 上一轮结果作为下一键的替换对象——注入值（信号 evidence 常嵌入 run 产物
        # 路径与提示词片段）本身含 {result_path} 等占位符字面量时被后续键二次
        # 替换、污染注入内容。re.sub 单趟扫描永不重扫替换文本，杜绝二次替换。
        # 廉价后置检查（add-code-review-auto-fix）：存在未解析占位符记 warning，
        # 不阻断派发（fail-open），但让模板漂移导致的注入静默丢失在日志可见。
        # 与四条独立构建路径共用同一收尾 _fill_and_scan_placeholders（原手写拷贝
        # 仅日志字段不同，已参数化），日志按本路径维度记 spec=<spec_name>。
        return _fill_and_scan_placeholders(
            template, values, agent_type, spec_name, label="spec",
            template_name=AGENT_PROMPT_FILES[agent_type],
        )

    def _build_prompt(
        self,
        spec_name: str,
        agent_type: str,
        detail: dict | None = None,
        wt_path: Path | None = None,
    ) -> str:
        """构建 claude CLI prompt：文件主体 + 占位符填充 + 动态段按状态追加。

        detail: 可选。administrator 分支接收困境信号 dict；
            repair 分支接收冲突分类信息（conflict_summary 结构，见
            _build_repair_prompt）。
        wt_path: 可选。本次 run 的 impl worktree 路径（add-planner-efficiency：
            路由地图注入用；planner 阶段在 prompt 组装前已把地图生成到
            <wt_path>/.fenix/route-map.md，此处按 生成>静态>无 的优先级注入）。
        """
        # repair prompt 完全独立构建（不走 agents/ 模板）：须先于模板加载判断，
        # 否则 _load_agent_template("repair") 因类型不在白名单而 fail-fast
        # （add-agent-prompt-files 重构引入的顺序问题，repair-lane 测试暴露）。
        if agent_type == "repair":
            return self._build_repair_prompt(spec_name, detail or {})

        # add-daily-self-review：自省 prompt 独立构建（无 spec 维度占位符，
        # 注入近 24 小时数据摘要与可选 todo.md 全文）。
        if agent_type == "self-review":
            return self._build_self_review_prompt(spec_name, detail or {})

        # add-framework-self-evolution：分析 run prompt 独立构建（无 spec
        # 维度占位符，注入就绪项目 todo.md 全文与待分析条目清单）。
        if agent_type == "evolution":
            return self._build_evolution_prompt(spec_name, detail or {})

        # add-code-review-agent-and-quality-tab：周期/手动代码审查 run prompt
        # 独立构建（无 spec 维度占位符，注入 manifest 文件清单、审查窗口与
        # 增量落盘路径）。
        if agent_type == "code-review":
            return self._build_code_review_prompt(spec_name, detail or {})

        # add-code-review-auto-fix：code-fix（自动修复车道）run prompt 独立
        # 构建（无 spec 维度占位符，注入本批条目 JSON、产物路径与 worktree）。
        if agent_type == "code-fix":
            return self._build_code_fix_prompt(spec_name, detail or {})

        template = self._load_agent_template(agent_type)
        prompt = self._fill_placeholders(template, agent_type, spec_name, detail)

        if agent_type == "implementer":
            # 上轮 error 上下文注入（add-implementer-deliverable-gate D4）+
            # 恢复重派遗产上下文（add-recovery-legacy-check 2.1/2.2）。
            prompt += self._prev_error_section(spec_name)
            # 上轮结构化诊断注入（fix-run-hang-amplification 2.4）：重派 attempt
            # 继承终态类型/归因/结论/进度，无诊断时零注入。
            prompt += self._impl_diagnosis_section(spec_name)
            prompt += self._build_legacy_section(spec_name)
            # 恢复来源择一注入（code-review item 82d4de9525cd，同 fast-track 分支
            # 的 fix-fasttrack-recovery-resume D6 口径）：仅带恢复来源标记
            # （recovery=True）的复用记录注入「中断恢复续做」注记；transient 终态
            # keep → 重派认领等无恢复标记的复用轮（_take_reusable_worktree 通路
            # 覆盖 implementer）退回 Worktree 继承注记——不得向普通重派/复用轮
            # 注入「曾因 daemon 重启被中断」的错误归因文案，也不得让继承说明丢失。
            prompt += (
                self._recovery_resume_note(spec_name, require_recovery=True)
                or self._fast_track_reuse_note(spec_name)
            )
            # 任务进度契约段（fix-implementer-task-progress D1）：full/fast-track
            # 两个 implementer 分支共用同一文本，保证 harness TaskCreate/TaskUpdate
            # 行为与 tasks.md 编号对齐（进度可见性断链的根治点）。
            prompt += self._task_progress_contract_section(spec_name)
            # 结果文件硬门契约段（fix-impl-resultfile-contract-gap D1/D2）：
            # 告知实现者「不写结果文件 = run 失败 + 原地重派」，闭合「硬门在拦、
            # 提示词不说」的反馈断链。注入点与 fast-track 共用同一函数（路径按
            # agent_type 分派），置于任务进度契约段之后、声明现实处方之前。
            prompt += self._result_gate_section(
                spec_name, "implementer", wt_path=wt_path)
            # 派发前声明现实处方（add-deliverable-declaration-triage D2）：有声明段
            # SPEC 把「声明清单 × 仓库现实」快照注入，实现者开工前即知候选矛盾。
            prompt += self._declared_reality_section(spec_name)
        elif agent_type == "verifier":
            prompt += self._verifier_breakpoint_section(spec_name)
        elif agent_type == "planner-plan":
            prompt += self._replan_feedback_section(spec_name)
            prompt += self._scenario_freeze_section(spec_name)
            prompt += self._interaction_contract_section(spec_name)
            prompt += self._triage_recheck_section(spec_name)
            # add-judge-artifact-gate D2：产物硬门契约注入（结果文件缺失=run失败）
            # 显式传 agent_type（code-review item dc83fd9baa34）：消除对签名
            # 缺省值 planner-judge 的隐式依赖——该段当前对 judge/plan 渲染同一
            # 段双路径文本，未来若按 agent_type 分叉渲染，planner-plan 不至
            # 静默拿到 planner-judge 形态而不触发任何告警。
            prompt += self._result_gate_section(spec_name, agent_type="planner-plan")
            # evo-planner-scenario-schema-alignment 2.1：断言/操作 schema 单源注入
            # （planner-plan 是第一条会重写 test_scenarios.json 断言/操作结构的车道）
            # evo-scenario-product-toplevel-contract 1.2：顶层纯数组交付契约
            # 随段注入（仅 planner-plan 生效，与 agents/planner-plan.md 双保险）
            prompt += self._scenario_schema_section(include_top_level_contract=True)
        elif agent_type == "planner-judge":
            prompt += self._scenario_freeze_section(spec_name)
            prompt += self._triage_recheck_section(spec_name)
            # 跨轮已裁决场景注入（judge 效率治理 E）：先于驳回段——正向复用
            # 清单在前，强制修复清单殿后保持紧迫性
            prompt += self._verdict_cache_section(spec_name)
            prompt += self._verdict_rejection_section(spec_name)
            # 批量归因查重重合成指令段（fix-verdict-dedup-resynthesis）：查重
            # 拒绝时框架写 dedup_resynthesis_directive.json——注入被拒场景清单 +
            # 差异化素材 + 归因文本契约；非拒绝轮文件缺失零注入。
            prompt += self._resynthesis_directive_section(spec_name)
            # 回炉清单注入（add-judge-incremental-attribution 2.2）：requeue
            # 子集驱动下轮 judge 只重做该子集，文件缺失零注入。
            prompt += self._requeue_manifest_section(spec_name)
            # 场景静态缺陷情报段（add-scenario-defect-triage-gate D5）：在
            # verdict 缓存之后、硬门契约之前——先给情报（修复属 judge 职责、
            # 先修已知缺陷再裁决）后给结果文件硬门，情报不改变硬门契约语义。
            prompt += self._scenario_static_findings_section(spec_name)
            # 场景缺陷改道指令段（add-scenario-defect-triage-gate D2）：改道
            # 触发时由框架写 scenario_reroute_directive.json 注入——上轮清单
            # 全场景缺陷统计 + MUST 申报 scenario-repaired 禁止 bug-found +
            # 已裁决场景修复合法与冻结记账保护声明。非改道轮文件缺失零注入。
            prompt += self._scenario_reroute_directive_section(spec_name)
            # add-judge-artifact-gate D3：截断恢复注入（上一轮 checkpoint 残留
            # 已归因场景直接沿用、只补缺失）——先于硬门契约段注入
            prompt += self._checkpoint_recovery_section(spec_name)
            # add-judge-artifact-gate D2：产物硬门契约注入（结果文件缺失=run失败）
            prompt += self._result_gate_section(spec_name)
            # evo-planner-scenario-schema-alignment 2.4：第三条写入车道——judge
            # 原地修复协议要求其直接改写 {scenarios_path} 的步骤与断言
            # （agents/planner-judge.md 原地修复协议），同样注入 schema 单源段。
            prompt += self._scenario_schema_section()
        elif agent_type == "fast-track":
            # 任务进度契约段（fix-implementer-task-progress D1，与 full 分支共用
            # 同一文本；fast-track 的 PHASE 1 主体已迁移 agents/fast-track.md）。
            prompt += self._task_progress_contract_section(spec_name)
            # 结果文件硬门契约段（fix-impl-resultfile-contract-gap D1/D2）：
            # 与 implementer 共用同一函数，路径按 agent_type 分派（fast-track 在
            # worktree 根写 .fenix-run-result.json，含 verification 段）。
            prompt += self._result_gate_section(
                spec_name, "fast-track", wt_path=wt_path)
            prompt += self._scenario_freeze_section(spec_name)
            prompt += self._interaction_contract_section(spec_name)
            # 场景集路径经 planner_result_path 单源计算（code-review item
            # 3dbe97e6fc39）：不再内联第三份路径拼接，与 {scenarios_path} 注入侧
            # 及 runner 产物硬门校验侧同源（防双实现漂移）。
            prompt += self._designed_ids_line(
                planner_result_path(self._pm.project_root, spec_name, "planner-plan")
            )
            # 之前只有 implementer 分支注入 prev_error，fast-track 打回后新 run
            # 完全不知道上次为何失败（fix-implementer-task-progress 三连打回）。
            prompt += self._prev_error_section(spec_name)
            # 上轮结构化诊断注入（fix-run-hang-amplification 2.4，与 implementer 分支共用）。
            prompt += self._impl_diagnosis_section(spec_name)
            # 恢复来源择一注入（fix-fasttrack-recovery-resume D6）：恢复续做命中
            # （mark_reused 带 recovery=True，经 require_recovery=True 判据命中）时
            # 注入「中断恢复续做」注记；普通打回重派/瞬断重试轮（复用痕迹存在但
            # 无恢复来源标记）MUST 退回既有 Worktree 继承注记——不得让普通重派轮
            # 丢失继承说明，也不得向普通重派轮注入「曾因 daemon 重启被中断」的
            # 错误归因文案（design D6）。两条语义重叠，MUST NOT 同时注入。
            note = (
                self._recovery_resume_note(spec_name, require_recovery=True)
                or self._fast_track_reuse_note(spec_name)
            )
            prompt += note
            # evo-planner-scenario-schema-alignment 2.1/2.3：fast-track 的 PHASE 2
            # 自行生成并写入 test_scenarios.json（第二条写入车道），注入同一 schema
            # 单源段；agents/fast-track.md 内联的第二份枚举已收敛到本段。
            prompt += self._scenario_schema_section()
        elif agent_type == "spec-review":
            # 结果文件硬门契约段（2026-09-15 事故修复）：此前评审车道缺本段，
            # 模型把结果 JSON 当正文输出、结果文件从未落盘 → 整轮白烧重试。
            prompt += self._result_gate_section(spec_name, "spec-review")
            # 重试上下文：上轮失败死因注入（同 implementer/fast-track 的
            # _prev_error_section）。缺本段时评审重试是盲重试，不知道为什么被重派。
            # lane="review"（code-review item 4525a1155d2c）：被重派的是上一轮
            # 评审 run 而非实现 run，归因措辞须用评审车道；注入结构不变
            # （{prev_review_rejection} 剥前缀版与本段前缀原文并存维持现状）。
            prompt += self._prev_error_section(spec_name, lane="review")
        # administrator 无条件动态段：困境信号经占位符注入
        if agent_type == "administrator":
            # fix-frozen-scenario-orphan-reservoir D6：admin 处置场景文件时的
            # 约束指令——修复写回必须过结构校验门（validate_scenario_dicts），
            # 被门拒绝时须按逐条错误清单重修；test_scenarios.json 与 scenarios.json
            # 同源坏条目须同步清理（双文件一致性），处置结果须报告两文件状态。
            prompt += self._admin_scenario_fix_constraints()
            # 契约静态检查情报段（planner-contract-findings，design D4）：admin
            # 职责含修正验证契约（judge 不修契约故不注入 judge）——serve 入口
            # 路径/端口注入类偏差在处置时可直接定位修正。findings 缺失零注入。
            prompt += self._contract_findings_section(spec_name)
            # evo-planner-scenario-schema-alignment 2.4 边界（显式保持）：admin
            # 修复通道**不注入** schema 段——其约束段已机械告知「写回必过
            # validate_scenario_dicts 门 + 按框架回传的逐条错误清单重修」，走
            # 门+错误清单自纠闭环，不依赖先验 schema 知识；此边界为有意选择，
            # 不得顺手给 admin 也加注入段。

        # 非交互契约段（fix-agent-noninteractive-contract D1）：统一收尾处
        # 无条件注入——所有模板型 agent（AGENT_PROMPT_FILES 白名单全部条目，
        # 含 arbiter）自动继承，新增 agent 类型进白名单即生效。位置固定：agent_type 特异
        # 动态段与 administrator 段之后、项目级附加段之前（保护「项目级附加段
        # 位于 prompt 末尾」约定，不得插到 _project_extra_section 之后）。
        prompt += self._noninteractive_contract_section()

        # fix-agent-lane-efficiency D2/D4：长车道效率/取证深度/长任务三段动态
        # 契约段，按 agent_type 注入（implementer / fast-track / spec-review 三
        # 车道；其它类型零注入返回空串）。位置：非交互契约段之后、项目级附加段
        # 之前（遵守「项目级附加段在 prompt 末尾」约定，不得插到其之后）。
        prompt += self._tool_call_efficiency_section(agent_type)
        prompt += self._forensic_depth_section(agent_type)
        prompt += self._long_task_wait_section(agent_type)

        # add-impl-ocr-parallel-lane（任务 5.1）：ocr 修复轮 findings 注入——
        # 统一收尾处注入（非交互契约段之后、项目级附加段之前），只覆盖两条实现
        # 车道；框架侧 join 打回时写 ocr_findings_directive.json，非打回轮文件
        # 缺失零注入（prompt += "" 逐字节不变）。收尾 ocr 审查本身已由实现者
        # 内联义务退役为框架侧异步车道（impl-ocr-parallel-lane），实现者不再
        # 在收工前自跑 ocr。
        if agent_type in ("implementer", "fast-track"):
            prompt += self._ocr_findings_section(spec_name)

        # add-quality-gates-visibility（任务 3.1）：质量门禁落盘契约注入——
        # 独立段，与收尾审查段无耦合；同样只覆盖两条实现车道（fast-track 收尾
        # 同样落盘门禁数据），统一收尾处、项目级附加段之前。
        if agent_type in ("implementer", "fast-track"):
            prompt += self._quality_gates_section(spec_name)

        # add-verify-evidence-placement-contract 1.3：验证证据落位契约注入——
        # quality-gates 同族位置，覆盖两条实现车道 + verifier（验证/核查链：
        # verifier 是原始证据的主要产地——扫描转储/探针产物/场景中间输出）。
        if agent_type in ("implementer", "fast-track", "verifier"):
            prompt += self._evidence_placement_section(spec_name)

        # add-impl-selfcheck-model-probe（1.2/3.1）：收工自证契约段——自检
        # CLI 完整命令 + dispositions 正反例 + status/必填键固化说明。统一
        # 收尾处注入（项目级附加段之前），只覆盖两条实现车道（fast-track
        # 收尾同样写结果文件，同等受自检义务约束）。
        if agent_type in ("implementer", "fast-track"):
            prompt += self._selfcheck_section(spec_name, wt_path)

        # docs-sync-gates 3.1：收尾 docs-lint 自检项——仅当项目根存在
        # scripts/docs_lint.py 时注入；脚本缺席返回空串（prompt 逐字节不变，
        # 对齐现有条件注入先例）。只覆盖两条实现车道。
        if agent_type in ("implementer", "fast-track"):
            prompt += self._docs_lint_section()

        # 产物语言注入段（add-locale-driven-artifacts-and-titles 1.2）：运行时
        # 注入段末尾、项目级附加段之前，全部 agent 类型一致注入。
        # add-spec-level-locale-override 1.3：模板路径覆盖全部 SPEC 对象车道
        # （D2：SPEC 是本次 run 的实现/评审/验证对象），传入 spec_name 按 SPEC
        # 解析（无覆盖回退项目 locale，零迁移）。
        prompt += self._locale_section(spec_name)

        # 项目级附加提示词（D2）：附加在完整 prompt（通用主体 + 动态段）之后
        prompt += self._project_extra_section(agent_type, spec_name, wt_path)
        return prompt

    def _admin_scenario_fix_constraints(self) -> str:
        """admin 处置场景文件的约束指令段（fix-frozen-scenario-orphan-reservoir D6）。

        追加在 administrator prompt 末尾，约束 admin 修复场景文件时的行为：
          1. 修复写回必须通过结构校验门（与读端 load_scenarios 同源，
             validate_scenario_dicts）——被门拒绝时按逐条错误清单重修；
          2. test_scenarios.json 与 scenarios.json（持久化集）同源坏条目必须
             同步清理（双文件一致性），防储库复活；
          3. 处置结果须报告两文件状态（清理/修复情况）。
        """
        return (
            "\n\n## 场景文件修复约束（写端结构校验门 + 双文件一致性）\n"
            "当你修复/清理验证场景文件（test_scenarios.json 或 scenarios.json）时：\n"
            "1. **修复写回必须通过结构校验**：所有写回的内容会经过与读端同源的"
            "结构校验门（validate_scenario_dicts，逐条检查 id/kind/steps 等）。"
            "若你的写入被门拒绝，框架会反馈逐条错误清单，请按错误清单逐条重修后"
            "再次写回，不要绕过门或整文件乱写。\n"
            "2. **双文件一致性**：test_scenarios.json 与 scenarios.json 是同一场景"
            "集的两种形态，同源坏条目（如缺 kind 的孤儿条目）必须在两文件中同步清理"
            "，只清一个文件会让孤儿在另一个文件中存活、跨轮复活。\n"
            "3. **处置结果报告两文件状态**：在处置记录中写明 test_scenarios.json 与 "
            "scenarios.json 的清理/修复情况（各清了几条、剩几条）。\n"
        )

    def _contract_findings_section(self, spec_name: str) -> str:
        """契约静态检查情报段（planner-contract-findings，design D4）。

        读取 ``contract_findings.json``（scan_contract 落盘：serve 入口存在性 /
        与 package.json start 一致性 / 端口注入缺失等只读检查）渲染定向情报
        段——逐条 rule_id + severity + message + evidence，并声明「本情报为
        机械检出，处置前请以源码/执行证据核实」。findings 缺失/为空/损坏 →
        返回空串（零注入，prompt 与现状逐字节一致）。
        """
        # 读点净化与写侧单源（code-review item 178aec94817f）：写方
        # scenario_static_check.write_contract_findings 经 safe_component 落盘，
        # 此处裸内插 spec_name 在病理名下恒读空，contract findings 注入失效。
        path = _vp_read_path(
            self._pm.project_root, spec_name, "contract_findings.json"
        )
        if not path.exists():
            return ""
        findings = _load_json_lenient(path)
        if findings is None:
            return ""
        if not isinstance(findings, list) or not findings:
            return ""
        lines = [
            "",
            "## 契约静态检查情报（定向情报，供处置参考）",
            "",
            "框架对验证契约做了机械可查的只读一致性检查，下列偏差已检出：",
            "",
        ]
        for f in findings:
            if not isinstance(f, dict):
                continue
            rid = f.get("rule_id") or "?"
            sev = f.get("severity") or "?"
            # message/evidence 过 _bounded_evidence 单源截断（code-review item
            # 2eb8a336d5f5，与 verdict 缓存/ocr findings 注入口径同族）：检出的
            # evidence 类自由文本写侧无机械上限，病理肥大条目不得撑爆 prompt。
            msg = _bounded_evidence(_str_field(f.get("message")))
            ev = _bounded_evidence(_str_field(f.get("evidence")))
            lines.append(f"- `{rid}` [{sev}]: {msg}" + (f"\n  evidence: {ev}" if ev else ""))
        lines += [
            "",
            "处置要求：",
            "- **修正契约是你的职责**：入口路径/端口注入类偏差可在处置时直接修正 "
            "（.fenix/verify.yaml serve 段），修正后 git 提交并复位 spec 触发重验证；",
            "- **本情报为机械检出，处置前请以源码/执行证据核实**，两类偏差可能是"
            "合法设计（如 start 为 dev 形态、serve 为构建产物形态），核实后再动。",
            "",
        ]
        # 聚合总量再截断（code-review item d3c9367e166b）：单条 message/evidence
        # 的 200k 上限只约束逐条情报文本，条数不设限，join 后段落总量随条目数
        # 线性膨胀。与同族聚合截断先例（_ocr_findings_section baceba51c93f /
        # code-fix {items} de15b8f3f03e / _build_evolution_prompt 6ca1fec001f5）
        # 同口径：对渲染后段落整体再过一次 _bounded_evidence，保证情报段注入
        # 长度有界；上限内原样返回（prompt 与现状逐字节一致）。
        return _bounded_evidence("\n".join(lines))

    def _harness_notes(self) -> str:
        """当前 harness 的行为注记（{harness_notes} 注入值，add-dsh-adapter-
        integration 6.1）。

        duck-typing：当前 adapter 暴露 harness_notes() 即注入其产物（dsh=
        headless 行为模型）；claude adapter 无该方法 → 回落 CLAUDE_HARNESS_
        NOTES 原文（快照零差异）。装配点未注入 adapter 时 get_current_adapter
        惰性回落 claude，同现状。模块导入/adapter 装配/注入调用任一抛错 →
        记 WARNING 并回落同一常量（code-review item 2ae5222f3421 与
        4f278aab8e0d，fail-open 不阻断 prompt 构建）。
        """
        try:
            from core.agent_runner.harness import get_current_adapter

            notes_fn = getattr(get_current_adapter(), "harness_notes", None)
        except Exception as exc:  # noqa: BLE001 — prompt 软约束 fail-open（与本文件 schema/freeze/evidence/selfcheck 段同族）：harness 导入/adapter 装配抛错仅记 WARNING 并回落 claude 原文，不阻断 prompt 构建/派发（code-review item 4f278aab8e0d）
            _logger.warning(
                "harness adapter 获取失败，回落 CLAUDE_HARNESS_NOTES：%r", exc)
            return CLAUDE_HARNESS_NOTES
        if notes_fn is not None:
            try:
                return notes_fn()
            except Exception as exc:  # noqa: BLE001 — prompt 软约束 fail-open（与本文件 schema/freeze/evidence/selfcheck 段同族）：adapter 注入值抛错仅记 WARNING 并回落 claude 原文，不阻断 prompt 构建/派发（code-review item 2ae5222f3421）
                _logger.warning(
                    "harness_notes() 注入失败，回落 CLAUDE_HARNESS_NOTES：%r",
                    exc)
        return CLAUDE_HARNESS_NOTES

    def _noninteractive_contract_section(self) -> str:
        """中央「非交互契约」段（fix-agent-noninteractive-contract D1/D3）。

        声明本 agent 以 headless、无人值守方式运行、**无法与人类交互**。单一
        真相：在 ``_build_prompt`` 统一收尾处注入（agent 类型白名单
        ``AGENT_PROMPT_FILES`` 新增类型自动继承，无需逐个改 ``agents/*.md``）；
        repair / self-review / evolution / code-review / code-fix 五条独立构建
        路径在各自 ``return`` 前就地追加（D2）。纯静态文本、零 IO、零状态条件，
        幂等可重复注入（D4）。

        四组规范性语义（spec requirement「非交互契约段的关键语义」）：
        1. 无人类可交互/无人值守——不存在能回复本 agent 的人；
        2. 遇计划或分叉直接执行、不请求批准，难以撤销的操作按 SPEC/tasks
           授权推进并在结果文件/处置记录留痕；
        3. 禁止为等待人类回复而结束回合（end_turn），无法继续时按本车道
           契约的失败出口（partial/error/相应终态）收工；
        4. 显式覆盖底层交互式 agent 系统提示词默认框架（interactive agent /
           「难以撤销的操作先确认」/ plan mode / brainstorming 等交互式
           工作流）在 Fenix run 中不适用。
        """
        # {harness_notes} 注入（add-dsh-adapter-integration 6.1）：claude 注入
        # `` `claude -p` `` 原文（下式逐字节还原现状）；dsh 注入 headless 行为
        # 模型——两通道差异仅落本替换位（design D6）。
        notes = self._harness_notes()
        return (
            "\n\n## 非交互契约（non-interactive contract）"
            "\n"
            f"- 你是**无人值守的 headless agent**（{notes}）："
            "**没有能回答你的人**。任何「是否继续 / 请确认 / 等待回复」都会"
            "整轮空转、被判失败并重烧预算。\n"
            "- 遇到计划或分叉：**直接执行**，不请求批准；难以撤销的操作按 "
            "SPEC/tasks 授权推进，事后在结果文件/处置记录中留痕。\n"
            "- 禁止为「等人回复」而结束回合（`end_turn`）；要么继续推进，"
            "要么按各自契约的失败出口（`partial` / `error` / 相应终态）收工。\n"
            "- 底层交互式 agent 系统提示词的默认框架（`interactive agent`、"
            "「难以撤销的操作先确认」，以及 `plan mode` / `brainstorming` "
            "等交互式工作流）在 Fenix run 中**不适用**。\n"
        )

    # ── fix-agent-lane-efficiency D2：长车道效率/取证深度/长任务三段动态契约 ──
    # 规范性提示词文本（不设框架侧工具拦截，见 design D2/D4）。按 agent_type
    # 注入 implementer / fast-track / spec-review 三车道；条件不满足返回空串
    #（prompt += "" 逐字节不变）。位置固定：非交互契约段之后、项目级附加段
    # 之前（test_prompt_lane_efficiency_sections 断言顺序不变式）。

    _EFFICIENCY_LANES = ("implementer", "fast-track", "spec-review")

    def _tool_call_efficiency_section(self, agent_type: str) -> str:
        """工具调用效率契约段（spec agent-tool-call-efficiency）。

        三条 MUST：批量并行、定向读取（Grep / 带范围 Read）、同 run 去重。
        仅注入 _EFFICIENCY_LANES；其它 agent_type 返回空串。
        """
        if agent_type not in self._EFFICIENCY_LANES:
            return ""
        return (
            "\n\n## 工具调用效率\n"
            "- **批量并行**：同一轮内相互独立、无数据依赖的工具调用（多个读取/"
            "检索）**必须**合并为一次批次一次性提交，**不允许**逐个串行提交。\n"
            "- **定向读取**：定位代码或内容**必须**优先用 `Grep` / 带范围参数的"
            " `Read`，**不允许**对未发生变更的大文件反复整文件读取。\n"
            "- **同 run 去重**：同一 run 内已读取且未变更的文件**不允许**重复"
            "整文件读取（需复核时用范围读或检索）。\n"
        )

    def _forensic_depth_section(self, agent_type: str) -> str:
        """取证深度上限与输出裁剪段（spec agent-tool-call-efficiency）。

        取证以「最小可判反证」为限（评审判 blocking vs repairable、实现不重复
        重跑）；大块输出 MUST 裁剪后入对话。仅注入 _EFFICIENCY_LANES。
        """
        if agent_type not in self._EFFICIENCY_LANES:
            return ""
        return (
            "\n\n## 取证深度上限与输出裁剪\n"
            "- **取证深度上限**：取证**必须**以**足以判定结论的最小可判反证**为限"
            "。评审车道判定 `blocking`（前提被证伪）vs `repairable`（文档内可修）"
            "所必需的最小证据之外，**不允许**为完整复现 SPEC 的每条断言而穷尽探测"
            "/重跑；实现车道不得为「完整复现」而重复重跑全量套件。\n"
            "- **输出裁剪**：可能产生大块输出的命令（探针/日志/构建）**必须**裁剪"
            "输出，用 `head -c` / 只取关键行 / 落临时文件后只回读关键片段，"
            "**不允许**将数十 KB 原始输出整块投入对话上下文。\n"
        )

    def _long_task_wait_bullets(self) -> str:
        """长任务后台等待契约句（单一来源；唯一注入点 = _long_task_wait_section）。

        唯一注入点在 `_long_task_wait_section`（_build_prompt 统一收尾处，
        仅 implementer / fast-track 两车道）。`_result_gate_section` 实现者
        分支曾在结果硬门段尾部再拼一份，同一 prompt 内出现两份逐字重复块，
        已移除（code-review item b7136122191e）。单一来源提取初衷（防多处
        手写漂移，2026-09-21 能力事实更正即只落了一处，code-review item
        c2a7b93f2bc8）由本函数继续承担；后续新增注入点须先确认目标车道
        不经 _long_task_wait_section，否则会回退成同 prompt 双份。
        """
        # {harness_notes} 注入（add-dsh-adapter-integration 6.1）：claude 原文
        # 零差异、dsh 注入 headless 行为模型（与 _noninteractive_contract_
        # section 同一注入源，design D6）。
        notes = self._harness_notes()
        return (
            f"- **两类后台能力均不可用于等待**：非交互派发（{notes}）下"
            "既无 `ScheduleWakeup` 类定时唤醒，后台任务（Bash 等）的**完成"
            "通知也不会送达**，run 结束当前 turn 即进程终止，后台子进程随之"
            "被杀。「后台启动 + 等通知」在本模式下与「启动即忘」是同一件事。\n"
            "- **有界入口优先前台直跑**：可能超过 600s 工具上限的长任务（全量"
            "回归、大范围构建、超时探针等），若存在受硬超时约束、必在返回前给"
            "出完整结果的有界入口（如项目 `.fenix/verify.yaml` `regression` 段声明的回归命令），"
            "**必须**直接前台跑该入口。\n"
            "- **无有界入口才用后台**：确无有界入口且任务可能无限期运行时，"
            "才用**一次**后台调用（`run_in_background: true`）启动；启动后"
            "**不允许**在等待期间收工，必须显式 `Read` 该后台任务的**输出"
            "文件**（`output-file` 路径）确认完成或失败，**不允许**依赖任何"
            "「完成通知」。\n"
            "- **禁止空转**：**不允许**用 `sleep` / 周期性 `ps` 空转模拟等待。\n"
        )

    def _long_task_wait_section(self, agent_type: str) -> str:
        """长任务前台等待段（fix-agent-lane-efficiency，D4）。

        一次后台启动 + 显式轮询输出文件；MUST NOT 用 sleep / 周期性 ps 自旋；
        有界入口（超时内必返回）优先前台直接跑。

        **能力事实（2026-09-21 更正）**：非交互派发（`claude -p`）下既无
        `ScheduleWakeup` 定时唤醒，后台 Bash 任务的**完成通知也不会送达**——
        run 结束当前 turn 即进程终止，后台子进程随之被杀。「后台启动 + 等通知」
        在本模式下与「启动即忘」等价（writepath 冻结事故：模型依旧文案起后台
        回归等通知 → 每轮 partial 占位 → 同因熔断）。旧文案「完成通知真实可用」
        已废弃。

        仅注入实现者两条车道（implementer / fast-track）；本段是
        _long_task_wait_bullets 的唯一注入点（_build_prompt 统一收尾处，
        code-review item b7136122191e）。
        """
        if agent_type not in ("implementer", "fast-track"):
            return ""
        return (
            "\n\n## 长任务前台等待\n"
            + self._long_task_wait_bullets()
        )

    def _ocr_findings_section(self, spec_name: str) -> str:
        """ocr 修复轮 findings 注入段（add-impl-ocr-parallel-lane，任务 5.1）。

        文件驱动（对齐 `_scenario_reroute_directive_section` 手法）：框架侧 join
        裁决在 gate 档打回时把 findings 清单写入主树
        ``.fenix/verify-progress/<spec>/ocr_findings_directive.json``，本段读同
        一文件生成注入；非打回轮文件缺失/不可读 → 零注入（空串）。

        覆盖三块义务：findings 清单（逐条 path/line/category/severity/content）；
        disposition 处置契约（fixed/rejected/deferred 三值，rejected/deferred
        MUST 附非空 reason——复用既有 disposition 语义）；修码后重验要求（定向
        测试 + 全量回归走项目 `.fenix/verify.yaml` `regression` 段声明的有界
        入口前台直跑）。

        路径语义（沿用 fix-impl-code-review-writepath 教训）：给实现者的处置
        登记路径一律是 **worktree 相对路径**（实现者在自己的 worktree 内写
        ``.fenix/verify-progress/<spec>/code-review.json`` 的逐条 disposition，
        经既有拷回通道单向 worktree→主树）；本段 MUST NOT 出现主树绝对路径字样。
        本段自身读框架写的 directive 文件走主树路径（框架侧读，与实现者写侧
        分离），该主树路径不出现在注入文本中。
        """
        # 读点净化与写侧单源（code-review item 178aec94817f）：写方
        # pm_engine.dispatch.queue._write_ocr_findings_directive 经 safe_component
        # 落盘，裸内插 spec_name 在病理名下恒读空，ocr findings 注入失效。
        directive_path = _vp_read_path(
            self._pm.project_root, spec_name, "ocr_findings_directive.json"
        )
        data = _load_json_lenient(directive_path)
        if data is None:
            return ""
        if not isinstance(data, dict):
            return ""
        findings = data.get("findings")
        if not isinstance(findings, list) or not findings:
            return ""
        try:
            round_no = int(data.get("round", 1) or 1)
        except (TypeError, ValueError):
            round_no = 1
        try:
            max_rounds = int(data.get("max_rounds", 1) or 1)
        except (TypeError, ValueError):
            max_rounds = 1
        lines = [
            "\n\n## ocr 代码审查 findings 修复义务\n"
            f"你本轮是被框架侧 ocr 代码审查车道打回的**修复轮**"
            f"（第 {round_no} 轮，修复轮上限 {max_rounds} 次，达上限后仍出现的 "
            "findings 将全部转入 code-review 台账、不再打回）。以下是逐条 findings，"
            "它们是你的**修复义务**：\n"
        ]
        for i, f in enumerate(findings, start=1):
            if not isinstance(f, dict):
                continue
            loc = str(f.get("path") or f.get("file") or "?")
            # 显式 None 判空回退链（code-review item 21948dc74bb6）：.get 默认值
            # 仅在键缺席时生效，start_line 键存在但为 None 时会取到 None 渲染成
            # 「path:None」——与 _impl_diagnosis_section 的 4fb225d924c3 同族
            # 问题，键在但 None 时回退 line，仍缺再回退 "?"。
            start_line = f.get("start_line")
            if start_line is None:
                # 第二级同为显式 None 判定（code-review item 209491466bb2）：
                # .get 缺省值仅在键缺席时生效，line 键在但值也是 None 时
                # 仍会取到 None 渲染「path:None」——兜底到 "?" 兑现注释
                # 声称的完整回退链。
                start_line = f.get("line")
                if start_line is None:
                    start_line = "?"
            category = str(f.get("category") or "general")
            severity = str(f.get("severity") or "info")
            content = str(f.get("content") or f.get("description") or "").strip()
            if len(content) > 600:
                # 截断注记（code-review item b5759f3e7e00）：与 _prev_error_section
                # 同款口径——静默「…」截断让修复 agent 无法感知 finding 内容缩水。
                content = (
                    f"{content[:600]}…"
                    f"（finding 原文共 {len(content)} 字，已尾部截断）"
                )
            lines.append(
                f"{i}. `{loc}:{start_line}` [{severity}/{category}] {content}\n"
            )
        artifact_rel = f".fenix/verify-progress/{spec_name}/code-review.json"
        lines.append(
            "### disposition 处置契约（机械对账）\n"
            "对上面每条 finding 逐条评估「真实问题 vs 误报」，**修正真实问题的"
            "裁量权归你**（发现的真实问题应修正）；并把处置登记到 "
            f"`{artifact_rel}`（**相对当前工作目录（worktree）的相对路径**，"
            "**不允许**用主树绝对路径）：文件不存在则按该路径新建，结构为 "
            '`{"status": "completed", "findings": [...]}`；在对应 finding 对象上'
            "增写两个字段：\n"
            '- `"disposition"`：`"fixed"`（已修码）/ `"rejected"`（误报驳回）/'
            ' `"deferred"`（本轮不修）；\n'
            '- `"reason"`：`rejected`/`deferred` **必须**附**非空**理由'
            "（fixed 可附验证方式）。\n"
            "逐条都须有处置，缺处置的 finding 视为未裁决，下轮 join 仍按"
            "「非 rejected findings」计数。\n"
            "### 修码后重验\n"
            "修码完成后**必须**重验，**不允许**跳过：\n"
            "1. **定向测试**：先跑与本轮改动直接相关的测试文件/用例，全绿；\n"
            "2. **全量回归**：走项目 `.fenix/verify.yaml` `regression` 段声明的有界入口 "
            "**前台直跑**（受硬超时约束，必在返回前给出完整结果），**不允许**无限等待地裸跑；"
            "与基线对比零引入失败。\n"
            "3. 完成后照常逐项勾选 tasks.md、提交、写 `.fenix-run-result.json` "
            "收工。merge-back 成功后框架侧车道会对增量自动重审，你 **不允许** "
            "自己跑 ocr。\n"
        )
        # 聚合总量再截断（code-review item baceba51c93f）：单条 600 字上限只
        # 约束逐条 finding 的 content，条数不设限——findings 与 code-fix
        # {items} 的 description/suggestion 同源（审查 agent 自由文本产物），
        # 跨条目叠加总量随条目数线性膨胀。与 code-fix 车道（de15b8f3f03e）/
        # evolution 车道（6ca1fec001f5）聚合截断先例同口径：对渲染后段落整体
        # 再过一次 _bounded_evidence，保证本段注入长度有界；上限内原样返回。
        return _bounded_evidence("".join(lines))

    def _quality_gates_section(self, spec_name: str) -> str:
        """质量门禁落盘契约段（add-quality-gates-visibility，任务 3.1）。

        对 implementer / fast-track 无条件注入（落盘是 prompt 软约束，读侧
        fail-open，无配置开关）。内容按 spec 逐字固化：路径、顶层 schema、
        gate-id 全集（run 内自查 3 项，**无 code-review 键**——ocr 由框架侧
        异步车道执行，add-impl-ocr-parallel-lane）、status 四值枚举、渐进更新
        要求、frontend-build 条件执行语义、父目录创建指示、读侧双位置兜底。

        与 `_impl_code_review_section` 无耦合：本段不含 ocr 命令与
        code-review.json 字样，两段可独立增删。
        """
        path = f".fenix/verify-progress/{spec_name}/quality-gates.json"
        return (
            "\n\n## 质量门禁落盘（quality-gates.json）\n"
            "收尾检查阶段（全部 tasks.md 任务完成并提交之后、写 `.fenix-run-result.json`"
            "之前）逐项完成 run 内自查（`frontend-build` / `interaction-contract` "
            "两项常规执行；`full-suite` 仅降级路径执行，见下），并把结果**渐进**写入 "
            "worktree 内相对路径：\n"
            f"`{path}`\n"
            "- **写入前先创建父目录**：`.fenix/verify-progress/<spec>/` 子目录在新建 "
            "worktree 中不保证存在（`.fenix/` 运行时目录经 .gitignore 不入库），须先以 "
            "mkdir -p 语义创建再写。\n"
            "- **顶层 schema 固定**：`{\"gates\": {<gate-id>: {\"status\": <枚举>, "
            "...详情键}}, \"updated_at\": \"<UTC ISO8601>\"}`。键名**必须**与本段逐字"
            "一致，禁止同义改写（历史键名漂移事故教训）。\n"
            "- **gate-id 全集（仅 3 项，无第 4 项）**：`full-suite`（全量回归测试）/ "
            "`frontend-build`（前端构建与类型检查）/ `interaction-contract`（交互契约"
            "自查）。**没有 `code-review` 一项**，ocr 代码审查与处置由框架侧异步车道"
            "执行，不在 run 内自查之列，你**不允许**向本文件写 `code-review` 键（写了"
            "也被读侧忽略）。\n"
            "- **full-suite 降级路径**：全量"
            "回归由验证链执行，收尾**默认不跑回归、也不写 `full-suite` 键**（读侧"
            "按数据源优先级呈现，缺项零打回）；仅当确认框架侧回归产物不可用"
            "（如验证链被冻结/跳过）时才在 run 内执行并落盘该键。\n"
            "- **status 四值枚举**：`passed` / `failed` / `running` / `skipped`；"
            "未写入的 gate-id 由读侧视为 pending。\n"
            "- **渐进更新**：每完成一项检查即**全量重写**该文件（小文件原子重写，"
            "无并发写者），让 Dashboard 在 run 进行中即可见进展，不得等收工一次性写。\n"
            "- **frontend-build 条件执行**：仅当本次改动涉及前端"
            "（`core/dashboard/static/`）时执行构建与类型检查；无前端改动时写 "
            "`{\"status\": \"skipped\", \"reason\": \"<非空说明，项目 locale 语言>\"}`（skipped **必须**"
            "附非空 reason）。\n"
            "- **full-suite 详情键**：可附 `passed` / `failed` 计数，如 `{\"status\": "
            "\"passed\", \"passed\": 128, \"failed\": 0}`；failed 时建议附 "
            "`reason`。\n"
            "- **双位置兜底**：读侧对 worktree/主树双位置 fail-open 兜底，本 run "
            "正常写 worktree 相对路径即可；fast-track 车道持主树 verify-progress "
            "写授权，允许直落主树同名目录，两种落点读侧均可见。\n"
        )

    def _evidence_placement_section(self, spec_name: str) -> str:
        """验证证据落位契约段（add-verify-evidence-placement-contract 1.3）。

        指引验证/核查 run 把原始证据统一落**消费项目主树**（绝对路径）——
        evidence 是「run 后人工核查」语义，落主树与 worktree 生命周期解耦
        （worktree 销毁后报告引用不断链）。落点缺省
        ``.fenix/verify-evidence/<spec>/``，验证契约 ``evidence_dir`` 显式
        声明时以其为准（``resolve_evidence_dir`` 单源解析）。契约加载失败
        回退缺省——prompt 软约束 fail-open，不阻断派发（与 quality-gates
        同族模式，``_quality_gates_section`` 先例）。指引须写明「主树根绝对
        路径」，防验证 agent 在 worktree 内自发落位、run 结束即失联。
        """
        rel_dir = ""
        max_binary_bytes = 0
        try:
            from core.verify_contract import (
                DEFAULT_EVIDENCE_MAX_BINARY_BYTES,
                default_evidence_dir,
                load_verify_contract,
            )

            contract = load_verify_contract(self._pm.project_root, logger=None)
            if contract is not None:
                rel_dir = contract.resolve_evidence_dir(spec_name)
                max_binary_bytes = contract.evidence_max_binary_bytes
            if not rel_dir:
                rel_dir = default_evidence_dir(spec_name)
            if not max_binary_bytes:
                max_binary_bytes = DEFAULT_EVIDENCE_MAX_BINARY_BYTES
        except Exception:  # noqa: BLE001 — prompt 软约束 fail-open
            rel_dir = ""
            max_binary_bytes = 0
        if not rel_dir:
            # 最终兜底（code-review item e2d71bbe1a6a）：core.verify_contract
            # 模块级导入/加载整体失败时不再让 ImportError 冒泡中止 _build_prompt
            # （派发中止）——本地硬编码缺省目录，与该模块 DEFAULT_EVIDENCE_DIR_
            # TEMPLATE（".fenix/verify-evidence/{spec}"）字面等价，任何导入路径
            # 失败都只回退缺省 rel_dir。
            rel_dir = f".fenix/verify-evidence/{spec_name}"
        if not max_binary_bytes:
            # 最终兜底（与上方 rel_dir 兜底同族）：模块级导入/加载整体失败时
            # 取缺省 10MB（与 verify_contract.DEFAULT_EVIDENCE_MAX_BINARY_BYTES
            # 字面等价），分级条款照常渲染、派发不因软约束失败中止。
            max_binary_bytes = 10485760

        def _fmt_bytes(n: int) -> str:
            if n % (1024 * 1024) == 0:
                return f"{n // (1024 * 1024)}MB"
            return f"{n} 字节"

        threshold_text = _fmt_bytes(max_binary_bytes)
        abs_dir = Path(self._pm.project_root) / rel_dir
        return (
            "\n\n## 验证证据落位（.fenix/verify-evidence/<spec>/）\n"
            "验证/核查 run 产生的原始证据文件（扫描结果/转储/探针产物/中间"
            "输出）统一落**消费项目主树根**：\n"
            f"- 落点（绝对路径）：`{abs_dir}`（相对主树根为 `{rel_dir}`；"
            "验证契约 `evidence_dir` 显式声明时以契约为准）。\n"
            "- **不允许落在本次 run 的 worktree 内或 worktree 相对路径**，"
            "worktree 是临时隔离副本，run 结束即销毁，证据落 worktree 等于"
            "销毁证据、报告引用断链失联；同样**不允许**散落在主树根或其它"
            "未约定目录（untracked 证据散件会触发主树盘点告警）。\n"
            "- 报告本体只引用**以主树根为基准的相对路径**（如 "
            f"`{rel_dir}/<文件名>`），供 run 结束后人工核查回查。\n"
            "- 写入前先以 mkdir -p 语义创建目录；`.fenix/` 已被消费项目忽略"
            "规则覆盖，不产生 git status 噪声。\n"
            "- **分级留存**（阈值随验证契约 "
            "`evidence_retention.max_binary_bytes` 联动，当前 "
            f"{threshold_text}）：文本/JSON/哈希/小日志直接入库；超过阈值的"
            "二进制证据**不允许**入 git，改落 sha256 sidecar + 复现命令 + "
            "存放路径登记文件（与报告同目录）。\n"
        )

    def _selfcheck_section(self, spec_name: str, wt_path: Path | None = None) -> str:
        """收工自证契约段（add-impl-selfcheck-model-probe 1.2）。

        把 daemon 侧收工硬门的自检 CLI（``python3 -m core.agent_runner.result_gate
        --selfcheck``）与结果文件形状契约注入实现者收尾检查：agent 在退出前即可
        发现 dispositions 字符串数组等形状陷阱并修复，不再依赖 daemon 侧打回整轮
        重派（add-impl-ocr-parallel-lane r2/r3 连烧实证）。

        单源纪律：status 枚举取自 ``AgentRunner._IMPL_RESULT_STATUSES``、
        disposition 白名单取自 ``result_gate.DISPOSITION_WHITELIST``（均惰性
        导入，prompt_builder 模块层 MUST NOT import result_gate——result_gate
        反向依赖本模块，模块层互 import 会成环），MUST NOT 在本段另写一份
        可能与校验体漂移的字面量。正反例 JSON 片段逐字固化（spec 契约措辞）。
        """
        if wt_path is not None:
            result_path = str(impl_result_path(wt_path))
            wt_note = ""
        else:
            # wt_path 不可得（测试/异常构建路径）→ 命令模板只用纯相对路径，
            # worktree 位置说明放命令行外散文（code-review item 2797b67b5935）：
            # 全角括号说明嵌进反引号命令会被照抄执行、整体当路径实参，自检必
            # 以文件不存在失败并误导修复方向。
            result_path = ".fenix-run-result.json"
            wt_note = "  （路径为 worktree 根目录下的相对路径）\n"
        try:
            from core.agent_runner.runner import AgentRunner
            from core.agent_runner.result_gate import DISPOSITION_WHITELIST
        except Exception:  # noqa: BLE001 — prompt 软约束 fail-open（与 _scenario_freeze_section 同族），缺段零注入不阻断派发
            return ""

        statuses_src = getattr(AgentRunner, "_IMPL_RESULT_STATUSES", None)
        if statuses_src is None:
            # 属性漂移防御（code-review item 954b4802838b）：模块导入成功而私有
            # 属性被重命名/收编时按缺段返回空串——与上方 from-import 的 except
            # 口径一致，兑现「缺段零注入不阻断派发」的 fail-open 承诺。
            return ""
        statuses = " / ".join(f'`"{s}"`' for s in statuses_src)
        dispositions = " / ".join(f'`"{d}"`' for d in DISPOSITION_WHITELIST)
        return (
            "\n\n## 结果文件收工自证（result-gate selfcheck）"
            "\n"
            "- **结果文件写完必跑自检、非零退出不得收工**：`.fenix-run-result.json` "
            "写完（含每次修复改写后）**必须**立即运行：\n"
            f"  `python3 -m core.agent_runner.result_gate --selfcheck {result_path}`\n"
            f"{wt_note}"
            "  它与 daemon 侧收工硬门同源（同一校验函数对象，零网络零 daemon 依赖，"
            "只读不写）。退出码 0=PASS；**非零退出不得收工**，按 stderr 逐条违规"
            "明细（含字段路径与期望形态）修复后重跑自检，直至退出码 0 再继续收尾。\n"
            "- **status 必填键固化**（以校验体为单源）：顶层 `status` 枚举仅 "
            f"{statuses}；`spec`/`summary` 必填；`status=\"success\"` 时 "
            "`completed_tasks` 数组必填且与 tasks.md 勾选集合逐条一致；"
            "`status=\"partial\"` 时 `completed_tasks` + `unfinished` "
            "（+ 可选 `unattainable`）申报必须能对上全部数字任务。\n"
            "- **dispositions 形状正反例**（逐字对照，字符串数组是历史连烧两轮的"
            "实锢单点）：若结果文件含 `code_review` 段，`dispositions` **必须**为"
            "**对象数组**，\n"
            "  - 合法正例：`[{\"disposition\": \"fixed\"}, {\"disposition\": "
            "\"deferred\", \"reason\": \"<非空理由>\"}]`\n"
            "  - 非法反例：`[\"fixed\", \"fixed\"]`（字符串数组必被硬门拒绝）\n"
            f"  - 每项 `disposition` 枚举仅 {dispositions}；`rejected`/`deferred` **必须**"
            "附非空 `reason`。\n"
        )

    def _docs_lint_section(self) -> str:
        """收尾 docs-lint 自检项（docs-sync-gates 3.1，条件注入）。

        ``scripts/docs_lint.py`` 在场（以 ``project_root`` 为基准解析，MUST NOT
        依赖进程 cwd）才追加独立自检条目；脚本缺席返回空串，收尾 prompt 逐字节
        不变（对齐条件注入先例语义）。条目是**独立自检项**，不是
        ``quality-gates.json`` 的 gate-id——gate-id 全集保持 3 项不变。

        哨兵短语（守卫测试锚定）：``帮助文档自检（docs-lint，强制，docs-sync-gates）``。
        本段是动态契约、不落静态模板 ``agents/implementer.md``（防双源漂移）。
        """
        try:
            script = Path(self._pm.project_root) / "scripts" / "docs_lint.py"
        except (AttributeError, TypeError):
            # 构建路径异常（pm 缺 project_root）→ 缺段零注入，不阻断派发
            # （与 _selfcheck_section 同族 fail-open）。
            return ""
        if not script.is_file():
            return ""
        return (
            "\n\n## 帮助文档自检\n"
            "- **收工前必跑 docs-lint、非零退出不得收工**：本次改动涉及帮助文档"
            "或知识页时，写好 `.fenix-run-result.json` 之前**必须**运行：\n"
            "  `python3 scripts/docs_lint.py`\n"
            "  退出码 0=PASS；非零退出按输出逐条违规（相对链接/锚点/图片/哨兵"
            "双写/知识页符号/读者身份 R1–R5/文风 S1–S9/双语配对）修复后重跑，"
            "直至退出码 0 再收尾。\n"
            "- **写作标准以 `/fenix-docs` skill 为准**：新增或修订 `docs/help/**` "
            "须先读 `skills/fenix-docs/SKILL.md`（开工必读 ADR-409 → "
            "help-docs.md 写作契约 → docs-map → 机制覆盖面），中文稿与 "
            "`docs/help/en/<同名路径>` 英文稿**同批交付**（标题数一致），"
            "再运行 `python3 scripts/gen_llms_txt.py` 与 "
            "`python3 scripts/gen_help_manifest.py` 再生成索引与清单（`--check` "
            "随 full-suite 门）。\n"
            "- 该检查为收尾自检项，**不是** `quality-gates.json` 的 gate-id"
            "（gate-id 全集维持 3 项不变）；它把文档断链/锚点漂移的反馈环从 CI "
            "提前到收工时刻。\n"
        )

    # ── 产物语言注入段（add-locale-driven-artifacts-and-titles 1.2）──────

    def _locale_section(self, spec_name: "str | None" = None) -> str:
        """「产物语言」注入段（add-locale-driven-artifacts-and-titles 1.2；
        SPEC 级覆盖 add-spec-level-locale-override 1.3）。

        文案单源 ``core/i18n.py`` 键 ``prompt.locale_artifact_language``（zh/en
        各一条，框架内唯一的双语提示词文案，design D1）；产物语言经
        ``core.i18n.spec_locale`` 单源解析（缺省/非法回退项目 locale 再回退
        zh，knowledge 三车道同源）。

        design D2 判定规则（后续车道接入时按此解释，不各自另行裁断）：**
        ``spec_name`` 存在且该 SPEC 是本次 run 的实现/评审/验证对象时按 SPEC
        解析**（``_build_prompt`` 全部模板车道：planner-plan / planner-judge /
        implementer / fast-track / verifier / spec-review / administrator /
        arbiter / dispute-judge，及 ``_build_repair_prompt``、
        ``_build_code_fix_prompt``）；**无 SPEC 对象的路径保持项目 locale**——
        ``_build_self_review_prompt``（token 语境，非 SPEC）、
        ``_build_evolution_prompt``（spec_name 语义是「被复核的条目」而非实现
        对象）、``_build_code_review_prompt``（周期审查，无 SPEC）不传本参，
        knowledge 三条车道（知识页是项目级产物）继续直调 ``project_locale``。

        ``spec_name`` 缺省 None：不传即与既有行为逐字节一致（无 SPEC 覆盖时
        ``spec_locale`` 回退 ``project_locale``，零迁移）。

        位置约定：运行时注入段**末尾**、项目级附加段之前——模板路径
        （``_build_prompt``）与五条独立构建路径（repair / self-review /
        evolution / code-review / code-fix）均在 ``_project_extra_section``
        之前就地追加，不改变既有段落顺序（agent-prompt-files 注入顺序不变式
        只约束动态段之间的相对次序，本段殿后不插队）。
        """
        from core.i18n import spec_locale, t  # 目录与解析单源（局部导入防环，runner 同款先例）

        return "\n\n" + t(
            "prompt.locale_artifact_language",
            spec_locale(self._pm.project_root, spec_name),
        )

    def _project_extra_section(
        self, agent_type: str, spec_name: str = "", wt_path: Path | None = None
    ) -> str:
        """项目级附加提示词段（add-agent-prompt-files D2 / 任务 2.1）。

        <项目根>/.fenix/agents/<agent-type>.md 存在则读入，以
        「## 项目附加提示词」标题附加在 prompt 完整内容（通用主体 + 动态段）
        之后；缺席零注入（prompt 与仅通用层时逐字节一致）。
        通用层重合布局跳过（project_agents_dir 返回 None，见其 docstring）。

        路由地图段（add-planner-efficiency：planner-route-map 1.3）：
        planner 阶段附加已知入口索引（生成地图 > 主树静态 > 无），
        措辞固定为「已知入口索引、非穷尽清单；spec 涉及但地图未覆盖的
        入口仍须自行源码取证」——防线在措辞（生成器覆盖不全时 planner
        不放弃取证）。
        """
        base = ""
        # 白名单外类型（repair 等无 agents/*.md 模板主体的独立构建车道）无文件
        # 名映射 → 安全返回空串零注入，不 KeyError（code-review item
        # 81254b74082a）；日后白名单纳管 repair 即自动生效。
        fname = AGENT_PROMPT_FILES.get(agent_type)
        if fname is None:
            return base
        agents_dir = self._project_agents_dir()
        if agents_dir is not None:
            path = agents_dir / fname
            if path.is_file():
                try:
                    content = path.read_text(encoding="utf-8").strip()
                except (OSError, UnicodeDecodeError):
                    # 非 UTF-8 编码的项目附加文件零注入而非崩掉派发（与
                    # _route_map_section/_replan_feedback_section 口径对齐）。
                    content = ""
                if content:
                    # 注入体量上限（code-review item c2a76ecdfbf8）：项目附加
                    # 文件全文 f-string 注入各模板型 agent prompt 原无上限——
                    # 文件经 Dashboard 可编辑、写侧无长度校验（写侧同样无尺寸
                    # 约束），超大体量内容对每条走 _project_extra_section 的
                    # 车道（implementer/verifier/planner/code-review/code-fix
                    # 等）线性放大注入体量，复现 2026-10-24 evidence 撑爆提示词
                    # （API 400 prompt_too_long 首轮即拒）同型故障。复用
                    # _bounded_evidence 单源截断（20 万字符上限＋截断注记），与
                    # _route_map_section（item 91d1cebc5009）同型注入面口径
                    # 对齐；上限内原样返回，行为不变。
                    content = _bounded_evidence(content)
                    base = f"\n\n## 项目附加提示词\n\n{content}\n"
        # ── 路由地图段（planner-plan 专属，planner-judge 不出题无需注入）──
        if agent_type == "planner-plan" and spec_name:
            rm = self._route_map_section(spec_name, wt_path)
            if rm:
                base += rm
        return base

    def _route_map_section(self, spec_name: str, wt_path: Path | None = None) -> str:
        """路由地图注入段（add-planner-efficiency：planner-route-map 1.3）。

        优先级：worktree 生成地图 > 主树静态 `.fenix/route-map.md` > 无。
        措辞固定为「已知入口索引、非穷尽清单」+ 取证义务提醒。

        Returns:
            prompt 段字符串（含导航信息时）或空串（fail-open / 无地图）。
        """
        try:
            from core.agent_runner.runner import ROUTE_MAP_REL
        except Exception:  # noqa: BLE001 — prompt 软约束 fail-open（与 _scenario_freeze_section 同族），缺段零注入
            return ""

        project_root = self._pm.project_root
        map_path: Path | None = None
        # 1. worktree 生成地图（planner 阶段在 prompt 组装前已生成）
        if wt_path is not None:
            candidate = Path(wt_path) / ROUTE_MAP_REL
            if candidate.is_file():
                map_path = candidate
        # 2. 主树静态地图（人工提交 / 无生成器项目）
        if map_path is None:
            candidate = Path(project_root) / ROUTE_MAP_REL
            if candidate.is_file():
                map_path = candidate
        if map_path is None:
            return ""
        try:
            content = map_path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            return ""
        if not content:
            return ""
        # 注入体量上限（code-review item 91d1cebc5009）：地图全文 f-string
        # 注入 planner prompt 原无上限——地图由项目声明生成器产出（写侧同样
        # 无尺寸约束），大仓多入口项目输出可随入口数线性膨胀，复现 2026-10-24
        # evidence 撑爆提示词（API 400 prompt_too_long 首轮即拒）同型故障。
        # 复用 _bounded_evidence 单源截断（20 万字符上限＋截断注记），与同文件
        # todo_md/evidence/code-fix items 注入面既有口径对齐；上限内原样返回。
        content = _bounded_evidence(content)
        return (
            f"\n\n## 路由地图（已知入口索引、非穷尽清单）\n\n"
            f"{content}\n\n"
            f"> **注意**：以上为项目已知入口索引，**非穷尽清单**。spec 涉及但"
            f"地图未覆盖的入口，你仍须自行源码取证（grep/阅读源码，导航出处须"
            f"包含 `文件:行号`）。不可仅凭此地图断言无新入口。\n"
        )

    def _project_agents_dir(self):
        """项目级 agents 目录；解析为通用层时返回 None（见 project_agents_dir）。"""
        return project_agents_dir(self._pm.project_root)

    def _verifier_breakpoint_section(self, spec_name: str) -> str:
        """断点续跑段（verifier-checkpoint-resume spec）。

        读取上次 attempt 的进度文件，存在且 0<done<total 时把断点信息注入提示词，
        让新 agent 从 done+1 场景继续，不再从头重跑。文件缺失 / done==0 /
        done==total（上一 attempt 已写完全部场景进度、死于收尾前的收敛态，注入会
        同时给出「从 total+1 开始执行」与「直至 done 达到 total」互斥指令，见下）
        / JSON 损坏 → 不注入、全新开始，损坏文件移除以免污染后续 attempt。
        """
        try:
            progress = self._pm.read_verify_progress(spec_name)
        except Exception:  # noqa: BLE001 — 与 _declared_reality_snapshot 同型 fail-open：读取入口异常跳过注入，不阻断派发
            return ""
        if progress is None:
            return ""
        # [fenix-ignore:aec6c50f26ae] 读侧 _read_verify_progress 已强校验 total 恒为非布尔 int（缺失/非法即移除进度文件并返回 None，本段随之零注入），total=None 注入不可达
        total = progress.get("total")
        done = progress.get("done") or 0
        # 字符串归一（code-review item fe2dfa173370）：current 与同族多路径
        # 信号字段（error/evidence）同口径 _str_field 归一——进度文件由多代
        # 写方落盘，dict/list 等结构化脏值直接内插会以 Python repr 形态渲染
        # 进断点续跑文案。
        current = _str_field(progress.get("current"))
        # done 判据排除 bool（code-review item 8a09eafba407，与下方 total 的
        # total_is_int 口径对齐）：isinstance(True, int) 为真，脏数据 done=True
        # 会通过判据并在续跑指令中渲染出「done=True、从第 2 个场景开始执行」
        # 的畸形注入。
        if not (isinstance(done, int) and not isinstance(done, bool) and done > 0):
            return ""
        # 收敛态守卫（code-review item 0e0a4e955cf3）：done==total 表示上一
        # attempt 已写完全部场景的进度文件、在写结果文件/收尾前死亡——此时照常
        # 注入会同时给出「跳过全部场景、从第 total+1 个场景开始执行」与
        # 「直至 done 达到 total」两条互斥指令，续跑 agent 行为摇摆。视作无断点
        # 零注入（全新收尾）。total 类型随读侧 _read_verify_progress 的强校验
        # 口径（恒为非布尔 int）一并守卫，保证比较不因契约外脏数据抛 TypeError。
        total_is_int = isinstance(total, int) and not isinstance(total, bool)
        if not total_is_int or done >= total:
            return ""
        initial_done = done
        start_scenario = done + 1
        return (
            f"\n⚠️ RESUME CHECKPOINT (断点续跑) — 你是从上次中断处续跑的验证 Agent。\n"
            f"上次验证进度：total={total}, done={done}, 上次进行中的场景: '{current}'\n"
            f"指令：\n"
            f"  1. 跳过已完成的 {done} 个场景，从第 {start_scenario} 个场景开始执行\n"
            f"     （场景总数保持 {total} 不变，不要重新数；已完成的场景视为已通过）。\n"
            f"  2. 首次写入进度时直接写 done={initial_done}（不要重置为 0），"
            f"之后每完成一个场景将 done 递增 1 并更新 current。\n"
            f"  3. 直至 done 达到 {total}，写入 done={total} 与最终结果。\n"
            f"  4. 不要重复执行已完成场景的截图/报告，但需确保本次从断点起的场景全部真实在\n"
            f"     浏览器中跑通（DOM snapshot 文本验证）。\n\n"
        )

    def _replan_feedback_section(self, spec_name: str) -> str:
        """REPLAN 反馈内联段（fix-replan-feedback-injection）。

        验收退回时把上一轮错误清单直接内联进 prompt——此前只写
        REPLAN_FEEDBACK.md 靠 agent 自觉去读，实测 planner 会无视。文件
        缺失 / 读取失败 → 返回空串（不注入）。
        """
        # 写侧 pipeline.verify_progress_dir 经 safe_component 净化目录成分落盘
        # REPLAN_FEEDBACK.md（item dd07c72fe22d），读点同走净化保持两侧目录
        # 一致——病理 spec 名（含 / 或 ..）时裸内插会写读分裂、注入静默失效
        # （code-review item 95c4a63f53be，与同文件其余指令文件读点同口径）。
        replan_fb_path = _vp_read_path(
            self._pm.project_root, spec_name, "REPLAN_FEEDBACK.md"
        )
        if not replan_fb_path.exists():
            return ""
        try:
            fb_raw = replan_fb_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return ""
        fb_text = fb_raw[:3000]
        if len(fb_raw) > len(fb_text):
            # 截断守卫（code-review item 09930ae9d026，对齐 _prev_error_section
            # 的截断口径）：段尾指令要求「全部修正」，静默截断会让尾部错误条目
            # 对 agent 不可见、形成不可满足指令并引发验收反复拒绝——截断时
            # 明示原文总字数与完整清单的读取来源。
            fb_text = (
                f"{fb_text}\n…（上轮清单原文共 {len(fb_raw)} 字，已尾部截断；"
                f"完整清单以 {replan_fb_path} 为准，可自行读取）"
            )
        return (
            f"\n## ⚠️ 上一轮场景验收未通过（MANDATORY：逐条修复后再输出）\n\n"
            f"{fb_text}\n\n"
            f"上述错误清单来自验收器，必须在本轮输出中全部修正；"
            f"若沿用上一轮场景文件原样重写，验收将再次拒绝并消耗重排预算。\n"
        )

    def _impl_diagnosis_section(self, spec_name: str) -> str:
        """上轮结构化诊断注入段（fix-run-hang-amplification 2.4）。

        implementer 与 fast-track 共用：重派 attempt 注入上轮 run 的结构化诊断摘要
        （终态类型 + 归因 + 已定性结论 + 已提交进度），新 run 据此直接调整策略而非
        从零重复探测同一阻塞（run-budget-continuity 要求）。无诊断时返回空串
        （prompt 与现状逐字节一致）。

        fix-impl-resultfile-contract-gap 2.2：诊断以 JSON 字符串存储，解析失败
        （非法 JSON）降级为原文截断呈现而非抛错；attribution / conclusion 渲染
        各自截断（500 / 800 字）避免重试轮提示词膨胀。`error` 原文内含 attribution
        子串系两字段同源（均取自 final_error，写侧单点
        ``adjudication._record_impl_diagnosis``），不计为重复渲染（字段级判据，D3）。
        """
        diag_raw = ""
        try:
            entry = self._pm.state_machine.read_one(spec_name) or {}
            if isinstance(entry, dict):
                # 字符串归一（code-review item 9b6a7fe90455）：与
                # _prev_error_section 的 error（item 1d699dd25240）同口径——
                # _impl_diagnosis 同属该 STATE 条目的多路径状态字段，历史/
                # 直发记录或上游回归可能落结构化值，裸 isinstance(str) 判空
                # 会把 dict/list 形态诊断整段静默丢弃（重派 attempt 完全拿
                # 不到上轮死因）。先经 _str_field 序列化归一再判空/解析，
                # 结构化脏值降级为可渲染文本（dict 形态可被下方 json.loads
                # 正常还原注入）。
                diag_raw = _str_field(entry.get("_impl_diagnosis"))
        except Exception:
            return ""
        if not isinstance(diag_raw, str) or not diag_raw.strip():
            return ""
        try:
            diag = json.loads(diag_raw)
        except (ValueError, TypeError, RecursionError):
            # RecursionError：超深嵌套 JSON 非 ValueError 子类，补齐与本文件
            # 其余 JSON 读取段（_load_json_lenient 口径）一致的异常面（code-
            # review item f15166900fef）；字符串解析无文件读取面，OSError/
            # UnicodeDecodeError 不适用。解析失败：降级为原文截断呈现（2.2），
            # MUST NOT 抛错——重派轮仍携带上轮死因文本（哪怕结构损坏），
            # 不静默丢弃。
            # 截断注记（code-review item a7268e81a61e）：与本文件其余截断点
            # （_prev_error_section、_replan_feedback_section 等）同口径——
            # 超限注明原文总字数，不让重派 agent 无从感知诊断证据缩水。
            diag_stripped = diag_raw.strip()
            diag_text = diag_stripped[:500]
            if len(diag_stripped) > 500:
                diag_text += f"\n…（原文共 {len(diag_stripped)} 字，已尾部截断）"
            return (
                f"\n\n## Previous run diagnosis (raw, inherited by this attempt)\n"
                f"Use this raw diagnosis text to adjust your strategy — do NOT "
                f"repeat the same detection:\n\n{diag_text}\n"
            )
        if not isinstance(diag, dict) or not diag.get("terminal"):
            return ""
        # progress 守卫（code-review item 4fb225d924c3）：存储诊断可含
        # "progress": null 或非 dict（与上文 json.loads / 非 dict 守卫同源
        # 的脏数据面），.get 默认值仅在键缺席时生效——链式 .get 会抛
        # AttributeError 中断重派 attempt 的提示词构建，与 fail-safe 姿态
        # 不符。非 dict 一律按空 dict 缺省呈现。
        progress = diag.get("progress")
        if not isinstance(progress, dict):
            progress = {}
        branch = progress.get("branch") or "unknown"
        tasks = progress.get("tasks_checked")
        # 截断守卫（2.2）：attribution / conclusion 各自截断防提示词膨胀。
        # 截断注记（code-review item 38856360a5ad）：与上方降级原文分支及
        # _prev_error_section 同口径——超限注明原文总字数，不让重派 agent
        # 无从感知诊断证据缩水。
        # attribution / conclusion 归一（code-review item 8f72c70e843f）：与
        # 下方 terminal / tasks_checked（cf0ae2a07e93）同口径经 _str_field
        # 归一后再截断，消除同函数内两套取值口径并存——裸 str() 对嵌套
        # dict/list 脏值会以 Python repr 形态渲染进重派提示词。
        attr_raw = _str_field(diag.get("attribution"))
        attr = attr_raw[:500]
        if len(attr_raw) > 500:
            attr += f"\n…（原文共 {len(attr_raw)} 字，已尾部截断）"
        conc_raw = _str_field(diag.get("conclusion"))
        conc = conc_raw[:800]
        if len(conc_raw) > 800:
            conc += f"\n…（原文共 {len(conc_raw)} 字，已尾部截断）"
        # terminal / tasks_checked 归一（code-review item cf0ae2a07e93）：与
        # _verifier_breakpoint_section 的 current 同口径经 _str_field 归一后再
        # 内插——唯一写方 adjudication._record_impl_diagnosis 恒写字符串枚举
        # 与整数、当前实际不可达，防未来新增诊断写入方落结构化脏值时以
        # Python repr 形态渲染进重派提示词（与 error/evidence 多路径信号
        # 字段统一走 _str_field 归一的口径对齐）。
        terminal = _str_field(diag.get("terminal"))
        tasks_checked = _str_field(tasks)
        return (
            f"\n\n## Previous run diagnosis (structured, inherited by this attempt)\n"
            f"Use this diagnosis to adjust your strategy — do NOT repeat the same detection:\n\n"
            f"- terminal: {terminal}\n"
            f"- attribution: {attr}\n"
            f"- conclusion: {conc}\n"
            f"- progress: branch={branch}, tasks_checked={tasks_checked}\n"
        )

    def _prev_error_section(self, spec_name: str, lane: str = "implementation") -> str:
        """上轮 error 上下文注入段（add-implementer-deliverable-gate D4）。

        implementer 与 fast-track 共用：打回重派 run 携带上次失败原因，agent
        无需重新考古即知补什么。无 error 时返回空串（prompt 与现状逐字节一致）。

        lane="review"（code-review item 4525a1155d2c，spec-review 重评注入）：
        归因措辞改用评审车道——被重派的是上一轮评审 run 而非实现 run，
        implementation attempt 措辞对评审车道失实；缺省 implementation 与
        既有文案逐字节一致。
        """
        prev_error = ""
        try:
            entry = self._pm.state_machine.read_one(spec_name) or {}
            # 字符串归一（code-review item 1d699dd25240）：error 与 evidence
            # 同属多路径信号字段，历史/直发记录可能落结构化值——非字符串脏值
            # 会让下方 len()/切片抛 TypeError 冲出本段、中止重派轮整次 prompt
            # 构建。真值判断先行保持 falsy 脏值丢弃语义，归一口径与
            # _impl_diagnosis_section 的 isinstance str 守卫对齐。
            if isinstance(entry, dict) and entry.get("error"):
                prev_error = _str_field(entry.get("error"))
        except Exception:
            prev_error = ""
        if not prev_error:
            return ""
        # 截断守卫（code-review item 1cf7f4fb4e17）：与 _impl_diagnosis_section
        # 对 attribution/conclusion 的截断同口径——上轮 error 可能携带大段日志/
        # 堆栈/网关错误原文，全文注入会让重派轮 prompt 随之线性膨胀。保留头部
        # 2000 字并在段内注明已截断，保持重派轮提示词尺寸有界。
        if len(prev_error) > 2000:
            prev_error = (
                f"{prev_error[:2000]}\n"
                f"…（上轮 error 原文共 {len(prev_error)} 字，已尾部截断防提示词膨胀）"
            )
        if lane == "review":
            lead = (
                "The previous review attempt was rejected and this is a re-review. "
            )
        else:
            lead = (
                "The previous implementation attempt failed and was re-dispatched. "
            )
        return (
            f"\n\n## Previous run error (context for this attempt)\n"
            f"{lead}"
            f"Use this to focus your work — do NOT repeat the same gap:\n"
            f"\n{prev_error}\n"
        )

    def _declared_reality_snapshot(self, spec_name: str) -> "dict | None":
        """「声明清单 × 仓库现实」快照（add-deliverable-declaration-triage PR2 2.1）。

        仅对有 ``## Deliverables`` 声明段的 SPEC 干跑：以统一解析入口
        （add-declaration-relocation-protocol D1，分支/worktree 优先、主树回退，
        与收工守卫同源）取原始条目（path+kind），对每个 new/modify/delete
        路径做主树存在性检查与 basename 匹配，产出快照：

        ``{"entries": [{"path", "kind", "exists", "candidates"}]}``

        reference 条目仅保留 kind/exists（软校验，不做候选匹配）；delete 条目
        保留 kind 与 exists（其主树存在性语义不同——存在即删除目标确认、不存在
        即无可删疑似笔误，见 ``_declared_reality_section``），主树不存在时同样
        纳入 basename 候选匹配（add-deliverable-delete-kind 5.1：候选条件与
        new/modify 同源，供「无可删+候选」处方出词）。无声明段、
        spec 目录读取失败或任何干跑异常 → ``None``（fail-open，跳过注入，
        派发照常——2.3）。

        Returns:
            快照 dict 或 None。
        """
        try:
            from core.deliverables import match_basename_in_tree, resolve_effective_declaration
        except Exception:  # noqa: BLE001 — prompt 软约束 fail-open（与 _selfcheck_section/_route_map_section 同族）：模块级导入失败仅置 None 跳过注入，不中止派发
            return None

        # 分支/worktree 上下文：派发时从 spec 状态与 worktree_manager 解析
        branch = None
        worktree_path = None
        try:
            entry = self._pm.state_machine.read_one(spec_name) or {}
            branch = entry.get("branch") or None
            if branch:
                wm = getattr(self._pm, "worktree_manager", None)
                if wm is not None:
                    worktree_path = wm.find_worktree_path(branch)
        except Exception:
            pass
        try:
            resolved = resolve_effective_declaration(
                spec_name,
                branch=branch,
                worktree_path=worktree_path,
                project_root=self._pm.project_root,
            )
            entries = resolved["entries"]
        except Exception:
            return None
        if not entries:
            return None

        snap: list = []
        for e in entries:
            # 条目防御（code-review item 4171644a4d03）：非 dict 或缺 path/kind
            # 键的条目直接跳过——兑现本函数 docstring 的 fail-open 承诺，解析器
            # 回归/脏数据不得让 KeyError/TypeError 冒泡中止派发 prompt 构建。
            if not isinstance(e, dict):
                continue
            path = e.get("path")
            kind = e.get("kind")
            if not isinstance(path, str) or not path or not kind:
                continue
            # 存在性检查锚定收口（code-review item 629fa1e0c090）：声明 path 由
            # LLM/人维护，误写绝对路径时 pathlib 拼接语义是整体替换，存在性检查
            # 逃出主树基准、会把文件系统任意位置的文件误标「主树存在」；含 ..
            # 上跳成分同理。锚定口径（code-review item fa58c356430e）：含
            # drive/root 成分即统一剥除 PurePath.anchor（POSIX 前导 /、Windows
            # 盘符绝对 C:\、无盘符反斜杠根 \、UNC 共享前缀）后按主树相对位置
            # 检查——旧实现只比对 parts[0] == "/"，Windows 宿主（仓库已含
            # Windows 原生承载链）盘符/反斜杠根形态 parts[0] 非 "/" 漏剥，
            # pathlib 拼接整体替换仍逃主树基准、把任意位置文件误标「主树存在」；
            # 剥后仍含 .. 成分或剥空（含剥 anchor 抛 ValueError 的不可锚定
            # 形态）一律 exists=False（下游按「主树不存在，疑似声明笔误」呈现），
            # 存在性检查恒锚定主树根；candidates 匹配只取 basename
            # （match_basename_in_tree 自 project_root 遍历），原样传入无逃逸面。
            # POSIX 宿主行为逐位不变：drive 恒空、root 非空 ⇔ 绝对路径，与旧
            # parts[0] == "/" 判定等价，剥除结果同为前导 / 之后的相对成分。
            declared = Path(path)
            if declared.drive or declared.root:
                try:
                    declared = declared.relative_to(declared.anchor)
                except ValueError:  # 防御：drive/root 非空时路径必以 anchor 开头，剥除失败即不可锚定
                    declared = None
            parts = () if declared is None else declared.parts
            if parts and ".." not in parts:
                exists = bool((self._pm.project_root / Path(*parts)).exists())
            else:
                exists = False
            item = {
                "path": path,
                "kind": kind,
                "exists": exists,
                "candidates": [],
            }
            if kind in ("new", "modify", "delete") and not item["exists"]:
                try:
                    item["candidates"] = match_basename_in_tree(self._pm.project_root, path)
                except Exception:
                    item["candidates"] = []
            snap.append(item)
        return {"entries": snap}

    def _declared_reality_section(self, spec_name: str) -> str:
        """派发前声明现实处方注入段（add-deliverable-declaration-triage D2/PR2 2.2）。

        快照存在（有声明段 SPEC）时把「声明清单 × 仓库现实」注入 implementer
        提示词：存在的 modify 路径标注为修改目标；不存在的 new/modify 路径标注
        并列出全部 basename 命中候选（若有）。delete 条目按其特有语义出词
        （add-deliverable-delete-kind 5.2）：主树存在 → 「删除目标确认」；
        主树不存在 → 「无可删，疑似声明笔误」+ 候选；MUST NOT 复用 modify 的
        「修改目标确认」表述。文案约定：判断声明路径系笔误时
        以实际正确路径实现，并在 ``.fenix-run-result.json`` 的 ``findings`` 登记
        ``deliverable-dispute``（element/current/suggestion），MUST NOT 静默改变
        交付落点。无声明段或干跑异常（快照为 None）→ 返回空串（fail-open，
        prompt 与现状逐字节一致——2.3）。
        """
        snapshot = self._declared_reality_snapshot(spec_name)
        if snapshot is None or not snapshot.get("entries"):
            return ""
        lines = [
            "",
            "## 声明清单 × 仓库现实（deliverable-declaration-triage 处方）",
            "",
            "以下为本 SPEC 交付物声明的仓库现实快照（主树存在性 × basename 候选）：",
            "",
            "**重要**：下文的「主树」状态仅供声明对账参考。你的全部实现读写都必须"
            "发生在**当前工作目录（run 专属 worktree）**内，一律使用相对路径，"
            "禁止按绝对路径写主树（上下文里出现的主树绝对路径如 skill 基路径"
            "只是部署位置参考，不是交付落点）。",
            "",
        ]
        for item in snapshot["entries"]:
            path = item["path"]
            kind = item["kind"]
            cands = item.get("candidates") or []
            if item["exists"]:
                if kind == "delete":
                    lines.append(f"- `{path}`（kind: {kind}），主树存在，删除目标确认。")
                else:
                    lines.append(f"- `{path}`（kind: {kind}），主树存在，修改/引用目标确认。")
            else:
                note = ""
                if cands:
                    note = f"；basename 命中候选：{'、'.join(cands)}"
                if kind == "delete":
                    lines.append(
                        f"- `{path}`（kind: {kind}），主树不存在，无可删，" f"疑似声明笔误{note}。"
                    )
                else:
                    lines.append(
                        f"- `{path}`（kind: {kind}），主树不存在，疑似声明笔误" f"{note}。"
                    )
        lines += [
            "",
            "**处方**：若你判断声明路径系笔误（候选命中与 spec 语境等价），"
            "以实际正确路径实现，并在 `.fenix-run-result.json` 的 `findings` "
            "登记 `deliverable-dispute` 条目（`element`=声明路径，`current`=现状，"
            "`suggestion`=应归的实际路径/依据），不得静默改变交付落点；"
            "非笔误时按声明路径实现（收工守卫会按声明对账缺件）。",
            "",
        ]
        return "\n".join(lines)

    def _task_progress_contract_section(self, spec_name: str) -> str:
        """任务进度契约段（fix-impl-tasks-completion-gate D5/6.3）。

        full 与 fast-track 两个 implementer 分支共用同一文本（同源生成，内容
        逐字一致）。契约载体：

        - **必选（无条件生效）**：``.fenix-run-result.json`` 顶层 MUST 携带
          ``completed_tasks`` 数组（已完成任务的 tasks.md id），可选 ``unfinished``
          数组（未完成 id）；清单与 tasks.md 勾选状态一一对应（每个 ``- [x]``
          数字任务在 completed_tasks 恰出现一次，每个 ``- [ ]`` 数字任务在
          partial 收工时于 unfinished 恰出现一次）。禁止把多条任务归并、禁止把
          分组标题当任务登记。
        - **任务粒度映射（无条件生效）**：每条任务一个 TaskCreate、subject 以
          ``Task <tasks.md id>: <标题>`` 开头、完成瞬间对同一 taskId 发
          ``TaskUpdate status=completed`` 不得攒批。

        工具可用性**恒为可用**——不再按历史 run 的 ``init.tools`` 探测。
        根因（2026-09-17 定案）：``_run_agent`` 已无条件注入
        ``CLAUDE_CODE_ENABLE_TODO_TOOLS=1``（见 runner.py，工具族恒可用），
        而旧探测读的是**派发前最新一个历史 run**——新 run 的 ``init`` 事件要等
        run 启动后才产生，故新 spec（无历史 run）/ 修复轮（历史 run 是修复前跑的）
        必然误判「工具不可用」→ 注入禁止段 → agent 不用工具 → 下一轮更读不到
        工具，自我延续（fix-impl-resultfile-contract-gap 事故实证：init.tools
        26 个含 TaskCreate，转录里 TaskCreate 调用 0 次）。工具可用性是派发路由
        的**静态属性**，与 runner 的单点注入对齐，不再靠历史 run 猜。

        ``spec_name`` 保留在签名中（两处调用点仍按位置传参）——契约段内容
        已与 spec 无关，留着以备将来需要按 spec 差异化时不再改调用点。
        """
        task_lines = (
            f'- 每一条 tasks.md 任务（如 "1.3 配置解析签名缓存"）只能由一个 '
            f'TaskCreate 对应，TaskCreate 的 subject **必须**以 "Task <id>: '
            f'<标题>" 开头，id **逐字照抄 tasks.md 的"分组号.任务号"**（含'
            f'小写字母后缀，如 "Task 1.2b: ..."、"Task 4.6b: ..."；后缀'
            f"不是笔误），禁止把多条任务归并为一条 TaskCreate，也禁止把分组"
            f"（## 标题）当任务创建。\n"
            f"- 开始实现某任务时创建其 TaskCreate；该任务完成的瞬间立刻对同一"
            f"taskId 发 TaskUpdate status=completed，不得攒批到收尾。TaskUpdate "
            f"的 taskId 取 TaskCreate 结果返回的任务编号（1 基创建序，形如 "
            f'"Task #1 created"）。\n'
        )
        return (
            f"\n## 任务进度契约\n"
            f'- 每条 tasks.md 任务（如 "1.3 配置解析签名缓存"）完成时逐项把 '
            f"`- [ ]` 改为 `- [x]`；收尾时逐项勾选所有已完成任务。\n"
            f"- .fenix-run-result.json 顶层**必须**携带 `completed_tasks` 数组（已完成"
            f'任务的 tasks.md id，如 ["1.1", "2.3"]，**含字母后缀的 id 逐字照抄**'
            f'如 ["1.2b", "4.6b"]），与 tasks.md 勾选状态一一'
            f"对应，每个 `- [x]` 数字任务在 completed_tasks 中恰出现一次；做不完时"
            f'**必须**以 `status: "partial"` 收工并如实登记 `unfinished` 数组（未完成'
            f"任务 id，每个 `- [ ]` 数字任务恰出现一次），**不允许**用 success 掩盖"
            f"未完成项，禁止「先勾后做」。禁止把多条任务归并为一个条目，禁止把分组"
            f"（## 标题）当任务登记。\n"
            f"- **诚实退出（unattainable）**：若某未完成任务客观上无法由你完成（例如"
            f"人工运维门控，需用户亲手重启 daemon、需人工审批、需外部资源），"
            f"**必须**在 .fenix-run-result.json 顶层增设 `unattainable` 数组诚实申报，"
            f"**不得**为过门而把它勾成完成（禁止先勾后做）："
            f"`\"unattainable\": [{{\"task\": \"7.3\", \"reason\": \"<为何 agent 无法完成>\", "
            f"\"evidence\": \"<依据>\"}}]`。申报后以 `status: \"partial\"` 收工，门禁会"
            f"从缺口里扣除已申报任务并放行，且**不会**因此判失败重派"
            f"（人工无法代做的任务重派再多轮也是同一终局）；未申报的未完成任务"
            f"仍按缺口拦截。申报 id **必须**确有未勾任务与之对应（伪造豁免会被判失败）。"
            f"**unattainable 以外的缺失申报会被拒回**，故若确有此类任务，收工前"
            f"务必确认它已进入 unattainable 数组（不得改勾选、不得写 success）。\n"
            f"{task_lines}"
            f"- 收尾时逐项 Edit tasks.md，把每条已完成任务 `- [ ]` 改为 `- [x]`，"
            f"与 completed_tasks 清单一一对应，不留半勾。\n"
            f"\n## 有界全量套件入口\n"
            f"全量回归由验证链执行，run 内**默认不跑**（仅当确认框架侧回归产物不可用时才在 run 内执行并落盘）"
            f"。一旦在 "
            f"run 内执行，全量回归的命令与超时以项目 ``.fenix/verify.yaml`` 的 ``regression`` 段为准"
            f"（框架按项目测试体系起草，受硬超时约束；没有该段即视为无有界入口），**必须**"
            f"前台跑该有界入口，**不允许**无限等待地裸跑测试套件。有界入口以硬超时运行套件，"
            f"挂起时中止并输出挂起测试标识；入口支持基线对比时（如 Fenix Harness 自身的 "
            f"``python3 bin/run_full_suite.py --timeout 3600 --baseline <ref>``），超时或挂起时的失败"
            f"可据此归类存量/引入。无限等待地裸跑在存量挂起时可烧穿全部预算。\n"
        )

    def _designed_ids_line(self, scenarios_path) -> str:
        """当前设计集场景 ID 清单行（硬校验比对基准的 prompt 侧可见性）。"""
        # JSON 读取收敛单源（code-review item bcd81cb9912a）：内联 try/
        # json.loads/read_text 属 _load_json_lenient 收敛后残留的手写拷贝
        # （更宽 except Exception 兜底），改走共享 helper——四元组异常面随
        # 单源同步演进不再漂移；顶层形状判定（isinstance list）留在调用方。
        data = _load_json_lenient(scenarios_path)
        designed_ids: list = []
        if isinstance(data, list):
            designed_ids = [
                str(s.get("id"))
                for s in data
                if isinstance(s, dict) and s.get("id") is not None
            ]
        if not designed_ids:
            return ""
        return (
            f"- 当前设计集（上一轮遗留；若与本轮 Phase 2 规划不一致，"
            f"以本轮 Phase 2 重写后的设计集为准）:\n"
            f"  {', '.join(designed_ids)}\n"
        )

    def _build_repair_prompt(self, spec_name: str, conflict_summary: dict) -> str:
        """构建 repair agent 提示词（add-merge-back-repair-lane D5）。

        prompt 形态（spec 要求）：
        - spec 身份与实现目标简述
        - 冲突文件清单摘要（来自 merge 失败输出）
        - 修复方向说明：把 main 合入分支、解决语义冲突、运行测试、commit
        - 显式失败出口
        - **不含**原 worktree 地址类间接情报（agent 即在现场，冲突状态自查）

        Args:
            spec_name: SPEC 名称
            conflict_summary: 调度层传入的冲突分类摘要 dict，字段：
                - merge_error: merge 原始错误文本
                - conflict_paths: 冲突路径列表
                - has_semantic_conflict: 是否含语义冲突
                - repair_round: 当前是第几轮 repair
                - amended_inflight: 主树已提交在飞修订提交短哈希列表
                  （evo-inflight-spec-amendment-watch 1.3，可选；非空时注入
                  「主树在飞修订根因」段）
        """
        spec_dir = f"spec/changes/{spec_name}"
        # _str_field 归一：键缺失、显式 None 或结构化值都安全（None 切片 [:2000] 抛
        # TypeError——历史修复防回归）。
        merge_error = _str_field(conflict_summary.get("merge_error")) or "（未提供原始错误）"
        # 条目防御（code-review item 7387ef13061b）：非 list 的脏值（如上游回归
        # 传入字符串）直接作废回空——否则 for 循环按字符迭代，冲突清单渲染成逐
        # 字符一行一项的畸形段（与 _declared_reality_snapshot 的条目防御同口径，
        # 脏数据不得让 prompt 段畸形）。
        conflict_paths = conflict_summary.get("conflict_paths") or []
        if not isinstance(conflict_paths, list):
            conflict_paths = []
        # 脏值归一（code-review item 9a719e17381c）：与同族 merge_error（
        # _str_field）、conflict_paths/amended_inflight（isinstance list 防御）
        # 同口径——上游回归把该字段落成 None/字符串/列表时，裸内插 f-string 会
        # 渲染出 "repair round None" 之类的畸形身份句注入 repair agent。int
        # 容错转换失败回退 1；bool 是 int 子类须先排除（True/False 不代表
        # 轮次，统一回退 1 而非渲染成 repair round 1/0）。
        repair_round = conflict_summary.get("repair_round", 1)
        if isinstance(repair_round, bool) or not isinstance(repair_round, int):
            try:
                repair_round = int(repair_round)
            except (TypeError, ValueError):
                repair_round = 1
        # 主树在飞修订根因（evo-inflight-spec-amendment-watch 1.3）：merge-back
        # 侧检出 spec/changes/<spec>/ 的主树已提交修订时由调度层透传——非空才
        # 注入根因段（未命中时 prompt 与现状逐字节一致）。
        # 条目防御（code-review item d2ddbf82808b）：与 conflict_paths 的
        # isinstance list 防御同口径——非 list 脏值（如上游回归传入字符串）
        # 作废回空，join 按单字符迭代会把在飞修订提交哈希清单渲染成逐字符
        # 一行的畸形注入段，误导 repair agent 的冲突根因判断。
        amended_inflight = conflict_summary.get("amended_inflight") or []
        if not isinstance(amended_inflight, list):
            amended_inflight = []

        # 基线分支经共享解析器单源解析（code-review item d5648e874065）：
        # 提示词此前写死 `git merge main`，master 主干且无 main 分支的消费项目
        # （core/git_base_branch 模块 docstring 自述的仓库形态）repair agent
        # 照抄执行必以 unknown revision 失败。resolve_base_branch 永不抛异常、
        # 无 None 语义（origin/HEAD → 本地 main → master → 回退 "main"），
        # main 主干仓库解析结果与原字面量逐字节一致，无行为漂移。
        base_branch = resolve_base_branch(self._pm.project_root)

        conflict_section = ""
        if conflict_paths:
            path_list = "\n".join(f"  - {p}" for p in conflict_paths)
            conflict_section = (
                f"\n## 冲突文件清单\n"
                f"以下文件在 merge {base_branch} → 当前分支 时发生冲突：\n{path_list}\n"
            )
        else:
            conflict_section = (
                f"\n## 冲突文件清单\n" f"请自行通过 `git status --porcelain` 检查当前冲突文件。\n"
            )
        if amended_inflight:
            amended_list = ", ".join(str(c) for c in amended_inflight)
            conflict_section += (
                f"\n## 主树在飞修订根因（spec_amendment_inflight）\n"
                f"本次冲突的已知根因：本 SPEC 的 spec/changes/{spec_name}/ 在实现"
                f"期间被框架外提交者在主树直接修订（提交：{amended_list}），与实现"
                f"分支对该目录的改动（如 tasks.md 勾选）相撞。\n"
                f"解决 spec 目录内冲突时：先读主树修订内容（git log {base_branch} 侧），"
                f"保留修订的有效意图，再叠加分支侧的任务进度；禁止盲目 "
                f"`git checkout --ours/--theirs` 整文件覆盖（会丢掉一侧的修订或"
                f"进度）。\n"
            )

        # 截断注记（code-review item c2e1ae217aa3）：与 _prev_error_section 同款
        # 口径——保留头部 2000 字并注明原文总字数，不静默截断。
        merge_error_txt = merge_error
        if len(merge_error) > 2000:
            merge_error_txt = (
                f"{merge_error[:2000]}\n"
                f"…（原始 merge 错误原文共 {len(merge_error)} 字，已尾部截断防提示词膨胀）"
            )
        prompt = (
            f"You are the Fenix Repair Agent. You are in repair round {repair_round} "
            f"for the SPEC at {spec_dir}/.\n\n"
            f"## 身份与目标\n"
            f"你正在修复 SPEC `{spec_name}` 的 merge-back 冲突。上一次 merge {base_branch} 分支到实现"
            f"分支时失败。你的任务是在当前实现分支一侧，把 {base_branch} 合进分支、解决所有语义冲突"
            f"并提交，提交是本轮 repair 的强制终点，先于测试；测试仅用于提交后的定向回归"
            f"验证。\n\n"
            f"## 原始 merge 错误\n"
            f"```\n{merge_error_txt}\n```\n"
            f"{conflict_section}"
            f"## 修复方向（必须按顺序执行）\n"
            f"1. 开场清理残留 merge：检测当前 worktree 是否残留上一轮未完成 merge，"
            f"`git rev-parse -q --verify MERGE_HEAD`；若存在（上一轮 merge 未收尾），"
            f"先 `git merge --abort` 复位到干净 tip，禁止把上一轮半成品现场当作本轮起点\n"
            f"2. 检查当前状态：`git status --porcelain` 和 `git log --oneline -3`\n"
            f"3. 把 {base_branch} 合进当前分支：`git merge {base_branch}`（此时会遇到冲突）\n"
            f"4. 解决冲突：对每个冲突文件，读取两边版本，保留正确的实现内容\n"
            f"5. **提交冲突解决（强制终点，先于测试）**：\n"
            f'   `git commit -m "[fenix] {spec_name}: resolve merge conflicts"`\n'
            f"   提交是本轮 repair 的强制终点，必须在运行任何测试之前完成；禁止"
            f"「跑完测试再决定是否提交」，禁止因测试未跑完而不提交\n"
            f"6. 定向回归（提交之后）：对本次合并触及文件的定向回归 + 有界超时，例如\n"
            f"   `timeout 600 python3 -m pytest <touched_test_files> -q`\n"
            f"   不要以全量套件作为提交前置；无法在窗口内跑完测试时，提交已解决的合并"
            f"并在 .fenix-run-result.json 的 summary 中如实标注未跑完的验证边界\n\n"
            f"## 完成后\n"
            f"成功：写 .fenix-run-result.json:\n"
            f'{{"status": "success", "spec": "{spec_name}", '
            f'"summary": "<简述解决的冲突；若测试未跑完，如实标注未验证的边界>"}}\n\n'
            f"失败：如果无法解决冲突，写 .fenix-run-result.json:\n"
            f'{{"status": "error", "spec": "{spec_name}", '
            f'"error": "<说明为何无法解决>"}}\n\n'
            f"重要限制：\n"
            f"- 不要修改任务书（tasks.md）中的勾选状态\n"
            f"- 不要重新实现功能，只解决 merge 冲突\n"
            f"- 提交先于测试且为强制终点：测试无法在窗口内跑完时，**必须**提交已解决的"
            f"合并并以 summary 标注未跑完的验证边界，禁止因测试未完而不提交\n"
            f"- 无法解决时必须显式报告失败（写 .fenix-run-result.json error status），"
            f"框架会据此回退到 fallback 重派\n"
            f"IMPORTANT: Do NOT modify STATE.md."
        )
        # 非交互契约段（fix-agent-noninteractive-contract D2）：独立构建路径
        # 不走统一收尾处注入，就地追加（return 之前）。
        prompt += self._noninteractive_contract_section()
        # 项目级附加提示词（code-review item 81254b74082a）：repair 同属独立
        # 构建路径（不走 _build_prompt 统一注入点），与 self-review/evolution/
        # code-review/code-fix 四车道（item 46a07114e4f4）同形态就地追加，置于
        # 收尾维持「项目级附加段位于 prompt 末尾」约定。repair 无模板白名单
        # 条目（prompt 完全代码内构建，见 _build_prompt 分派处注释），本调用
        # 今日按白名单外类型零注入落地——日后纳管自动生效，无 KeyError 面。
        # 产物语言注入段（add-locale-driven-artifacts-and-titles 1.2）：独立
        # 构建路径同款殿后注入（项目级附加段之前）。repair 的修复对象就是本
        # spec（D2），传入 spec_name 按 SPEC 解析。
        prompt += self._locale_section(spec_name)
        prompt += self._project_extra_section("repair", spec_name)
        return prompt

    def _build_self_review_prompt(self, token: str, detail: dict) -> str:
        """构建每日自省 prompt（add-daily-self-review design D2/D3）。

        首参 token 即统一入口 _build_prompt 的 spec_name 槽位（按位置传入）；
        self-review 车道无 spec 维度，复用该槽位传入自省归属日期字符串。
        加载 agents/self-review.md（文件化体系，缺失 fail-fast），经
        _single_pass_replace 单趟填充占位符（不用 str.format——正文含大量
        {} JSON 示例）：
        - {review_date}: 自省归属执行日
        - {daily_summary}: 框架聚合的近 24 小时数据摘要（五源：STATE 终态 /
          runs 统计 / admin 告警与处置 / 日志 ERROR / 近 3 日 git 提交）
        - {todo_md_content}: read_todo=true 时的既有 todo.md 全文；
          关闭或不存在时为占位提示（Agent 无需区分）
        - {todo_entries}: read_todo=true 时 ID 标注的近 3 日条目清单
          （闭环判定对象），空窗口渲染「（近3日窗口内无既有条目）」；
          read_todo=false 时为显式未收集陈述；意外空值才落兜底提示
        - {out_path}: 回顾 JSON 写入路径（.fenix/self_review_out-<run_id>.json）
        """
        template = self._load_agent_template("self-review")
        # 单趟填充（code-review item 7975ab14dbe7 同款语义）：daily_summary/
        # todo_md 等注入值来自用户数据/LLM 产物，可能本身含占位符字面量，
        # 逐键 str.replace 会被后续键二次替换污染。
        # 注入值统一经 _str_field 归一（与 _fill_placeholders 同口径，归一
        # 不对称防回归）：结构化值序列化为 JSON 串，非字符串直达 re.sub 的
        # 替换回调会抛 TypeError 中断整条 self-review run 的提示词构建；
        # None/缺失归一为空串后仍落到原默认占位提示，正常字符串值原样通过。
        # out_path 兜底不参与读侧契约：生产链路 run_self_review 恒传由 run_id
        # 派生的 out_path（读侧只读该路径），本兜底仅测试/异常构建路径触达。
        # token 是自省归属日期而非 run_id，仅日期命名同日多 run 仍互覆——加
        # 秒级时间戳把碰撞窗口缩到同秒（前缀形态对齐 REVIEW_OUT_PREFIX）。
        out_path = detail.get("out_path") or (
            self._pm.project_root
            / ".fenix"
            / f"self_review_out-{token}-{now_local():%Y%m%d%H%M%S}.json"
        )
        prompt = _fill_and_scan_placeholders(
            template,
            {
                "{review_date}": token,
                "{daily_summary}": _str_field(detail.get("daily_summary"))
                or "（无数据）",
                "{todo_md_content}": _str_field(detail.get("todo_md"))
                or "（read_todo 关闭或 todo.md 不存在，不注入）",
                # or-fallback 收窄为意外空值兜底（evo-add-self-review-todo-
                # fallback-honesty）：组装侧（self_review._execute_review）已
                # 保证注入值非空——read_todo=false 给显式未收集陈述、true 给
                # render_todo_entries 渲染（含空窗口结论）；本兜底仅测试/异常
                # 构建路径触达，文案与两种真实状态均可分辨。
                "{todo_entries}": _str_field(detail.get("todo_entries"))
                or "（意外空值：既有条目清单未提供）",
                "{out_path}": str(out_path),
            },
            "self-review",
            token,
            template_name=AGENT_PROMPT_FILES["self-review"],
        )
        # 非交互契约段（fix-agent-noninteractive-contract D2）：独立构建路径
        # 不走统一收尾处注入，就地追加（return 之前）。
        prompt += self._noninteractive_contract_section()
        # 项目级附加提示词（code-review item 46a07114e4f4）：独立构建路径此前
        # 从不经过 _build_prompt 模板路径的统一注入点，Dashboard 可编辑的项目
        # 附加内容对本车道静默 no-op——与模板路径调用点同形态就地追加（置于
        # 收尾，维持「项目级附加段位于 prompt 末尾」约定；缺席零注入）。
        # 产物语言注入段（add-locale-driven-artifacts-and-titles 1.2）：独立
        # 构建路径同款殿后注入（项目级附加段之前）。self-review 无 SPEC 对象
        # （token 语境，add-spec-level-locale-override D2）——不传 spec_name，
        # 按项目 locale 解析。
        prompt += self._locale_section()
        prompt += self._project_extra_section("self-review", token)
        return prompt

    def _build_evolution_prompt(self, spec_name: str, detail: dict) -> str:
        """构建框架自进化分析 run 的 prompt（add-framework-self-evolution D6）。

        加载 agents/evolution.md（文件化体系，缺失 fail-fast），经
        _single_pass_replace 单趟填充占位符（不用 str.format——正文含大量
        {} JSON 示例）：
        - {run_id}: run 标识（首参 spec_name 槽位传入 run_evolution 生成的
          真实 run_id，契约 run_id 字段照抄该值——与 code-review 车道
          2026-09-24 事故后口径一致，标识符禁由 LLM 自行推导）
        - {todo_sections}: 就绪项目清单，每项目含项目名、项目根与 todo.md 全文
        - {pending_entries}: 待分析条目清单（含 id、日期节、小节、标题）
        - {out_path}: 契约产物路径（.fenix/evolution/out-<run_id>.json）
        - {project_root}: 框架主树（项目根）
        """
        template = self._load_agent_template("evolution")
        # 条目防御（code-review item 6b4814372b6a）：与 conflict_paths（item
        # 7387ef13061b）/manifest（item 6bd00329828c）/items（item
        # f63f5a976a87）的 isinstance list 防御同口径——非 list 脏值作废回空。
        # 逐条目 isinstance dict 守卫虽保证不崩，但字符串按单字符迭代会静默
        # 退化成「（无就绪项目）/（无待分析条目）」零注入，payload 静默丢失
        # 不可观测，与同族防御口径不齐。
        projects: list = detail.get("ready_projects") or []
        if not isinstance(projects, list):
            projects = []
        pending: list = detail.get("pending_entries") or []
        if not isinstance(pending, list):
            pending = []

        secs = []
        for proj in projects:
            if not isinstance(proj, dict):
                continue
            name = proj.get("name") or "?"
            root = proj.get("path") or self._pm.project_root
            # todo_md 全文注入过单源截断＋注记（code-review item
            # 06e5e8e7a9e6）：上游 strip_processed_entries 后未截断，异常肥大
            # 的 todo.md 不设上限会复现 2026-10-24 evidence 撑爆提示词的
            # 同型首轮 API 400 拒绝——与 administrator/arbiter 分支同口径。
            todo = _bounded_evidence(str(proj.get("todo_md") or "（无 todo.md 内容）"))
            secs.append(f"### 项目：{name}（项目根：{root}）\n" f"```\n{todo}\n```\n")
        # 聚合总量再截断（code-review item 6ca1fec001f5）：单项目 200k 上限
        # 只约束各 todo.md 原文，跨项目 join 后的注入总量随就绪项目数线性
        # 膨胀——就绪项目较多且各自 todo.md 接近上限时仍可复现 2026-10-24
        # evidence 撑爆提示词（API 400 prompt_too_long 首轮即拒）的同型故障。
        # 与同函数 entries_txt 的聚合截断口径一致：对 join 结果整体再过一次
        # _bounded_evidence，保证 evolution prompt 长度有界。
        todo_sections = _bounded_evidence("\n".join(secs) or "（无就绪项目）")

        lines = []
        for idx, entry in enumerate(pending, start=1):
            if not isinstance(entry, dict):
                continue
            lines.append(
                f"- #{idx} [id={entry.get('id') or '?'}] "
                f"{entry.get('date_section') or '?'} / "
                f"{entry.get('section') or '?'}：{entry.get('title') or '?'}"
            )
        # 条目清单渲染结果同口径截断（code-review item 06e5e8e7a9e6）：多项目
        # 并列/超大条目清单同属无上限注入面，保证 evolution prompt 长度有界。
        entries_txt = _bounded_evidence("\n".join(lines) or "（无待分析条目）")

        out_path = detail.get("out_path")
        if not out_path:
            # 兜底不参与读侧契约（生产链路 run_evolution 恒传 out-<run_id>.json，
            # 读侧只读该路径）：固定 out.json 多 run 必互覆——加秒级时间戳把
            # 碰撞窗口缩到同秒。
            out_path = (
                self._pm.project_root
                / ".fenix"
                / "evolution"
                / f"out-{now_local():%Y%m%d%H%M%S}.json"
            )
        # 单趟填充（code-review item 7975ab14dbe7 同款语义）：todo.md 全文/
        # 条目清单来自用户数据，可能本身含占位符字面量，逐键 str.replace
        # 会被后续键二次替换污染。
        prompt = _fill_and_scan_placeholders(
            template,
            {
                # {run_id} 注入（code-review 车道 2026-09-24 事故后同款口径）：
                # 首参 spec_name 槽位即 run_evolution 生成的真实 run_id，契约
                # run_id 字段照抄注入值。此前模板示例是字面 {epoch} 且无任何
                # 填充点，每次派发触发模板漂移 WARNING 并让 LLM 自行推导。
                "{run_id}": str(spec_name),
                "{todo_sections}": todo_sections,
                "{pending_entries}": entries_txt,
                "{out_path}": str(out_path),
                "{project_root}": str(self._pm.project_root),
            },
            "evolution",
            spec_name,
            template_name=AGENT_PROMPT_FILES["evolution"],
        )
        # 非交互契约段（fix-agent-noninteractive-contract D2）：独立构建路径
        # 不走统一收尾处注入，就地追加（return 之前）。
        prompt += self._noninteractive_contract_section()
        # 项目级附加提示词（code-review item 46a07114e4f4）：独立构建路径此前
        # 从不经过 _build_prompt 模板路径的统一注入点，Dashboard 可编辑的项目
        # 附加内容对本车道静默 no-op——与模板路径调用点同形态就地追加（置于
        # 收尾，维持「项目级附加段位于 prompt 末尾」约定；缺席零注入）。
        # 产物语言注入段（add-locale-driven-artifacts-and-titles 1.2）：独立
        # 构建路径同款殿后注入（项目级附加段之前）。evolution 的 spec_name
        # 语义是「被复核的条目」而非本次 run 的实现对象（add-spec-level-
        # locale-override D2）——不传 spec_name，按项目 locale 解析。
        prompt += self._locale_section()
        prompt += self._project_extra_section("evolution", spec_name)
        return prompt

    def _build_code_review_prompt(self, token: str, detail: dict) -> str:
        """构建 code-review（周期/手动代码审查）run 的 prompt。

        首参 token 即统一入口 _build_prompt 的 spec_name 槽位（按位置传入）；
        code-review 车道无 spec 维度，复用该槽位传入 run 标识（run_id）。
        加载 agents/code-review.md（文件化体系，缺失 fail-fast），经
        _single_pass_replace 单趟填充占位符（不用 str.format——正文含大量
        {} JSON 示例）：
        - {run_id}: run 标识（分片名 out-{run_id}-b<N>.jsonl 的注入源，2026-09-24
          事故根治：禁止 agent 自行推导分片名）
        - {manifest}: 待审文件清单（框架侧先行算出，进度 total 权威来源）
        - {total_files}: manifest 长度（agent 据此核对是否覆盖完全）
        - {review_window}: 审查窗口描述（scheduled/manual_window 为
          [window_start, now]，manual_full 为全仓）
        - {out_path}: 逐文件增量落盘路径（.fenix/code-review/out-<run_id>.jsonl）
        - {repo_concurrency}: 全仓审查并发（verify.repo_code_review_concurrency，
          缺省 2）——子代理并行扇出上限（波内并行）与 ``ocr scan --concurrency``
          双通道共用同键（add-code-review-concurrency-and-429-resilience）
        - {recent_titles_path}: 已报标题对照文件（narrow-review-fix-loop，
          recent-titles-<run_id>.json）——上报前按文件查已报标题，指向同一
          问题的（换措辞亦算）不报
        - {takeover_plan_path}: 早退接管计划路径（add-review-early-exit-
          takeover 3.3，条件段）——非空时模板「续审接管（条件式）」段渲染
          （续审 run 直接按框架预写计划派发、同步派发子代理）；空串时整段
          移除且占位符行一并移除（prompt 与无接管形态逐字节一致）。
        """
        template = self._load_agent_template("code-review")
        # 续审接管条件段（add-review-early-exit-takeover 3.3/D4）：detail
        # 未携带接管计划路径（普通周期 run 常态）时把整段从模板中剥除，
        # 保证填充后的 prompt 与无接管形态逐字节一致；非空时走下方单趟
        # 填充注入路径。沿用「仅重试轮注入」同款条件渲染模式。
        takeover_plan_path = str(detail.get("takeover_plan_path") or "")
        if not takeover_plan_path:
            template = _strip_code_review_takeover_section(template)
        # 条目防御（code-review item 6bd00329828c）：与 conflict_paths（item
        # 7387ef13061b）/amended_inflight（item d2ddbf82808b）的 isinstance list
        # 防御同口径——非 list 脏值（如上游回归传入字符串）作废回空，否则 len
        # 变字符数、清单 join 按单字符迭代渲染成逐字符一行一项的畸形段注入
        # prompt（_str_id_list item 7673c27f0dd8 同族漂移防回归）。当前唯一
        # 生产构造点（maintenance_runs）恒构造 list，防御对齐同族口径。
        files = detail.get("manifest") or []
        if not isinstance(files, list):
            files = []
        total = len(files)
        # 注入体量上限（code-review item 5c2cf07a2e96）：manifest_txt 经
        # _build_prompt 公开门面注入，长度只受上游 code_review.max_files（可
        # 配置）与窗口收集范围约束，窗口 scope 按窗口收集不受该上限约束——
        # 长窗口叠加活跃仓库时条目数可达数千，join 后注入量随条目数线性膨胀，
        # 可复现 2026-10-24 evidence 撑爆提示词（API 400 prompt_too_long
        # 首轮即拒）同型故障。复用 _bounded_evidence 单源截断（20 万字符上限
        # ＋截断注记），与同文件 {items}/failure_summary/requeue manifest 等
        # 聚合注入面同口径收口；上限内与原输出逐字节一致。
        manifest_txt = _bounded_evidence(
            "\n".join(f"- {f}" for f in files) or "（manifest 为空，本 run 不应派发，见调用方）"
        )
        window = detail.get("review_window") or "（全仓）"
        # 全仓审查并发注入（add-code-review-concurrency-and-429-resilience）：
        # detail 缺失/脏值时回退读取器缺省 2，与 get_repo_code_review_concurrency
        # 单点缺省一致（evo-add-code-review-429-fanout-throttle 1.3 与
        # evo-code-review-subagent-429-throttle 双 SPEC 同步降档 4→2，
        # 本 fail-open 回退面须同步，否则异常路径绕过降档）。
        # 惰性导入 fail-open（code-review item 47c1b275c52d）：与本文件其余惰性
        # 导入同口径——导入/读取器计算异常回退缺省并发 2，软约束失败零注入/
        # 回退缺省，不阻断 code-review prompt 构建与派发。读取器调用与导入一并
        # 纳入同一 try（code-review item af89727c8458，与 _fill_placeholders 的
        # judge_attribution_path 段「导入与计算一并 try」同型）：core.config
        # API 漂移（重命名/收编）时 AttributeError 沿 _build_prompt 冒泡会中止
        # 整次派发，与本段 fail-open 承诺相悖——异常记 WARNING 留痕后回退 2。
        repo_concurrency = detail.get("repo_concurrency")
        if (
            not isinstance(repo_concurrency, int)
            or isinstance(repo_concurrency, bool)
            or repo_concurrency <= 0
        ):
            try:
                from core.config import ConfigLoader

                repo_concurrency = ConfigLoader.get_repo_code_review_concurrency(
                    getattr(self._pm, "config", {}) or {}
                )
            except Exception as exc:  # noqa: BLE001 — prompt 软约束 fail-open，不阻断派发
                _logger.warning(
                    "core.config 读取器导入/计算失败，{repo_concurrency} 回退缺省 2：%r", exc)
                repo_concurrency = 2
        out_path = detail.get("out_path")
        if not out_path:
            out_path = self._pm.project_root / ".fenix" / "code-review" / f"out-{token}.jsonl"
        # 已报标题对照路径（narrow-review-fix-loop）：run_code_review 派发前
        # 生成 recent-titles-<run_id>.json 并随 detail 传入；缺失时回退本 run
        # 的缺省路径（与 out_path 缺省表达式同形态），占位符恒被填充、模板
        # 不残留未渲染占位符。
        recent_titles_path = detail.get("recent_titles_path")
        if not recent_titles_path:
            recent_titles_path = (
                self._pm.project_root / ".fenix" / "code-review"
                / f"recent-titles-{token}.json"
            )
        # 单趟填充（code-review item 7975ab14dbe7 同款语义）：manifest 文件清单
        # 来自仓库实际路径，可能本身含占位符字面量，逐键 str.replace 会被后续键
        # 二次替换污染。
        # {run_id} 分片名注入（2026-09-24 事故根治）：分片名 out-{run_id}-b<N>.jsonl
        # 由框架填具体值，提示词不再让 agent 从 {out_path} 推导——LLM 做字符串
        # 推导曾把 run_id 截成纯 epoch，6 个分片读侧全盲。
        values = {
            "{run_id}": str(token),
            "{manifest}": manifest_txt,
            "{total_files}": str(total),
            "{review_window}": str(window),
            "{repo_concurrency}": str(repo_concurrency),
            "{out_path}": str(out_path),
            "{recent_titles_path}": str(recent_titles_path),
            # 续审接管计划路径（条件段，上方已按空值剥除整段；非空时单趟
            # 填充注入。计划路径来自框架落盘路径，可能含占位符字面量，与
            # 本函数其余键同走 _fill_and_scan_placeholders 单趟替换）。
            "{takeover_plan_path}": takeover_plan_path,
        }
        # 填充 + 残留占位符扫描告警走共用收尾（code-review item ebd39ad068f3）；
        # 日志参数用 token（本函数无 run_id 名，误引用曾致 NameError 使派发失败）。
        prompt = _fill_and_scan_placeholders(
            template, values, "code-review", str(token),
            template_name=AGENT_PROMPT_FILES["code-review"],
        )
        # 重启排水批边界自检段（evo-drain-inflight-run-protection 2.1）：detail
        # 携带 checkpoint_flag_path（由 run_code_review 经单源 helper 传入）时
        # 注入。code-review run 是单次 CLI 派发、agent 进程内自切批，Python 层
        # 无法在排水时刻追加注入——指令必须随派发静态在场，置位判定在 agent
        # 侧批边界执行（flag 文件由 broadcast_restart_checkpoint 在排水期写入，
        # 派发时点恒不存在，故以「detail 是否携带路径」为注入开关而非文件在
        # 否）。缺席零注入（其它调用方行为不变）。
        checkpoint_flag_path = detail.get("checkpoint_flag_path")
        if checkpoint_flag_path:
            prompt += self._code_review_checkpoint_flag_section(
                str(checkpoint_flag_path))
        # 非交互契约段（fix-agent-noninteractive-contract D2）：独立构建路径
        # 不走统一收尾处注入，就地追加（return 之前）。
        prompt += self._noninteractive_contract_section()
        # 项目级附加提示词（code-review item 46a07114e4f4）：独立构建路径此前
        # 从不经过 _build_prompt 模板路径的统一注入点，Dashboard 可编辑的项目
        # 附加内容对本车道静默 no-op——与模板路径调用点同形态就地追加（置于
        # 收尾，维持「项目级附加段位于 prompt 末尾」约定；缺席零注入）。
        # 产物语言注入段（add-locale-driven-artifacts-and-titles 1.2）：独立
        # 构建路径同款殿后注入（项目级附加段之前）。周期审查无 SPEC 对象
        # （token 语境，add-spec-level-locale-override D2）——不传 spec_name，
        # 按项目 locale 解析。
        prompt += self._locale_section()
        prompt += self._project_extra_section("code-review", token)
        return prompt

    def _code_review_checkpoint_flag_section(self, flag_path: str) -> str:
        """重启排水批边界自检段（evo-drain-inflight-run-protection 2.1）。

        悬空超时强制重启的排水窗内，daemon 对在飞 run 广播 checkpoint 旗标
        （broadcast_restart_checkpoint 写 run 控制文件）。code-review run 的
        响应语义以本段注入：每批分片直写后自检旗标，置位则单批收尾退出——
        把「等不到收尾被 SIGTERM/SIGKILL」从结构性压缩到单批粒度。退出路径
        的 writeoff 锚落账由框架侧收尾检测承担（run_code_review 收尾段），
        agent 无须写锚，只须把已审结论落盘并退出。
        """
        return (
            "\n\n## 重启排水批边界自检（drain-inflight-run-protection）\n\n"
            "daemon 规划性重启前会进入排水窗并广播重启 checkpoint 旗标。旗标"
            f"文件路径（本 run 专属）：`{flag_path}`\n\n"
            "自检纪律（每批边界执行一次）：\n"
            "- 每完成一批分片直写（batch_N.json 等分片文件全部落盘）后，立即"
            "检查上述旗标文件是否在册（如 `test -f` / `ls`）。\n"
            "- 旗标**未置位**：按既有纪律继续切下一批，审查行为不变。\n"
            "- 旗标**置位**：**不允许**开启新批。完成当前批已审文件的分片直写"
            "与终局收尾（终局消息写明「重启排水旗标响应退出」、已审文件数与"
            "未审文件清单），随即正常退出本轮 run。\n"
            "- 提前退出**不视为失败**：剩余未审文件由框架 writeoff 锚即时续审"
            "链路分钟级接管，**不允许**为凑齐 manifest 清单而硬撑超窗（超窗"
            "被 SIGTERM/SIGKILL 时已落盘分片虽可抢救，但终局结论与退出时点"
            "信息会丢失）。\n"
        )

    def _build_code_fix_prompt(self, run_id: str, detail: dict) -> str:
        """构建 code-fix（自动修复车道）run 的 prompt。

        加载 agents/code-fix.md（文件化体系，缺失 fail-fast），经
        _single_pass_replace 单趟填充占位符（不用 str.format——正文含大量
        {} JSON 示例）：
        - {items}: 本批条目 JSON（按 ``_CODE_FIX_ITEM_FIELDS`` 白名单序列化——
          台账原始行的框架字段（project/review_id/review_kind/reviewed_at/
          spec/status/spec_name/fingerprint 等）不注入 prompt，缺省值字段
          同样剔除；多行缩进渲染）
        - {out_path}: 逐条增量落盘路径（缺省 worktree 内
          .fenix/code-review/fix-out-<run_id>.jsonl）
        - {worktree}: 本批 worktree 根路径（agent 工作目录）
        """
        template = self._load_agent_template("code-fix")
        # 条目防御（code-review item f63f5a976a87）：与 conflict_paths（item
        # 7387ef13061b）/amended_inflight（item d2ddbf82808b）的 isinstance list
        # 防御同口径——非 list 脏值作废回空；否则 for 迭代按字符/键进行、
        # slim_items 静默变空清单，且 items 真值非空会绕过下方空 items 告警。
        items: list = detail.get("items") or []
        if not isinstance(items, list):
            items = []
        if not items and detail.get("has_failed_scenarios"):
            # 空 items + 派发方声明存在待修失败场景（fastlane 经 detail 顶层
            # 键注入的失败上下文标记）→ WARNING 留痕（进程级去重），替换静默
            # 空回退（evo-fix-fastlane-items-dispatch 1.3）。触发面以 fastlane
            # 派发为限：其余 code-fix 消费面不带 items 属正常形态不误报。
            _warn_empty_fastlane_items_once(
                str(run_id), str(detail.get("dispatch_source") or "unknown")
            )
        slim_items = [
            {k: it[k] for k in _CODE_FIX_ITEM_FIELDS if it.get(k) is not None}
            for it in items if isinstance(it, dict)
        ]
        # json.dumps 对空列表即返回 "[]"，无需兜底（code-review e6a36e939590）
        # 注入体量上限（code-review item de15b8f3f03e）：白名单字段中的
        # description/suggestion 来自审查 agent 自由文本产物，台账写入口
        # （code_review.py findings 归档）原样 str() 无机械长度约束，
        # select_batch 亦不截——单条异常肥大或批内多条目叠加后总量无上界，
        # 可复现 2026-10-24 6.6MB evidence 撑爆提示词（API 400
        # prompt_too_long 首轮即拒）同型故障。复用 _bounded_evidence 单源
        # 截断（20 万字符上限＋截断注记），与 administrator/arbiter 信号
        # 字段、evolution todo.md 三处既有口径对齐，保证本车道提示词长度
        # 有界；上限内与原输出逐字节一致。
        items_txt = _bounded_evidence(json.dumps(slim_items, ensure_ascii=False, indent=2))
        # worktree 缺省表达式单次求值（code-review item 0c3da925ee91）：
        # out_path 拼接与 {worktree} 占位符共用同一变量，缺省语义单源不漂移。
        worktree = detail.get("worktree") or self._pm.project_root
        out_path = detail.get("out_path")
        if not out_path:
            out_path = Path(worktree) / ".fenix" / "code-review" / f"fix-out-{run_id}.jsonl"
        # 批内波次上限自适应（add-codefix-affinity-batching 2.2）：按本批
        # items 的文件组数 G 分档（≤4→4；5–8→6；≥9→8），经 {wave_cap} 注入
        # 模板。懒加载规避装载环（code_fix 属编排侧，不反向依赖本模块——同
        # code_fix.py:241 先例）。模板缺占位符时旧文案「固定上限 4」原样保留
        # （回退缺省 4 的旧模板兼容，无需注入侧分支）。
        try:
            from core.code_fix import wave_cap_for_groups

            group_files = {
                str(it.get("file") or "")
                for it in items
                if isinstance(it, dict) and it.get("file")
            }
            wave_cap = wave_cap_for_groups(len(group_files))
        except Exception:  # noqa: BLE001 — 分档失败回退缺省下限（fail-open）
            wave_cap = 4
        # 单趟填充（code-review item 7975ab14dbe7 同款语义）：条目 JSON 来自
        # LLM 审查产物，description/evidence 可能含占位符字面量，逐键
        # str.replace 会被后续键二次替换污染。
        prompt = _fill_and_scan_placeholders(
            template,
            {
                "{items}": items_txt,
                "{out_path}": str(out_path),
                "{worktree}": str(worktree),
                "{wave_cap}": str(wave_cap),
            },
            "code-fix",
            run_id,
            template_name=AGENT_PROMPT_FILES["code-fix"],
        )
        # 回归失败重试轮注入（task 5.6）：上一轮全量回归的失败用例摘要——
        # 令 agent 优先修复其上轮修复引入的回归，再继续处置清单剩余条目。
        failure_summary = detail.get("failure_summary")
        if failure_summary:
            # 重试轮注入同样过单源截断（code-review item de15b8f3f03e）：
            # 现实构造源 _failure_summary 虽已有 [:20] 条数×[:200] 单条机械
            # 约束，但 detail 经 _build_prompt 公开门面注入，消费侧不设防
            # 则截断口径依赖上游单点——与 {items} 同口径装配侧兜底（上限内
            # 逐字节一致，不改变既有重试轮注入内容）。
            failure_summary = _bounded_evidence(_str_field(failure_summary))
            prompt += (
                "\n\n## 上一轮回归失败用例（重试轮注入）\n\n"
                "上一轮全量回归未通过（你的修复可能引入了回归）。请**优先**修复"
                "下列失败用例对应的回归，再继续处置清单中的剩余条目：\n\n"
                f"{failure_summary}\n"
            )
        # 非交互契约段（fix-agent-noninteractive-contract D2）：独立构建路径
        # 不走统一收尾处注入，就地追加（return 之前）。
        prompt += self._noninteractive_contract_section()
        # 项目级附加提示词（code-review item 46a07114e4f4）：独立构建路径此前
        # 从不经过 _build_prompt 模板路径的统一注入点，Dashboard 可编辑的项目
        # 附加内容对本车道静默 no-op——与模板路径调用点同形态就地追加（置于
        # 收尾，维持「项目级附加段位于 prompt 末尾」约定；缺席零注入）。
        # 产物语言注入段（add-locale-driven-artifacts-and-titles 1.2）：独立
        # 构建路径同款殿后注入（项目级附加段之前）。add-spec-level-locale-
        # override 1.3 / D2：本函数首参在 fastlane 修复轮承载失败用例所属 SPEC
        # 名（_execute_agent(spec_name, "code-fix", ...) 直通），传入按 SPEC
        # 解析；周期批（run_code_fix）该槽位是 run_id（code-fix-<epoch>，非
        # SPEC 目录名），read_spec_locale 解析为 None 自动回退项目 locale，
        # 「可能为空」的两态由此统一收口，不抛错。
        prompt += self._locale_section(run_id)
        prompt += self._project_extra_section("code-fix", run_id)
        return prompt

    def _fast_track_reuse_note(self, spec_name: str) -> str:
        """worktree 继承说明：本轮在上一轮打回保留的 worktree 中继续（仅复用时注入）。"""
        wm = getattr(self._pm, "worktree_manager", None)
        if wm is None or not hasattr(wm, "get_reuse_record"):
            return ""
        rec = wm.get_reuse_record(spec_name)
        if not rec:
            return ""
        return (
            f"\n## Worktree 继承（worktree-reuse）\n"
            f"本轮 worktree 复用自上一轮未通过框架校验的同 spec run：上一轮已实现的"
            f"代码提交在当前分支上，tasks.md 可能已有勾选。从 tasks.md 第一个未勾选"
            f"项继续，不要重做已完成的工作，不要重置或回滚已有改动。\n"
        )

    def _recovery_resume_note(self, spec_name: str, require_recovery: bool = False) -> str:
        """恢复续做说明：中断恢复保留分支的 resume 派发时注入（interrupt-recovery-preserve）。

        dispatch 层在保留分支的 worktree 内续做（``mark_reused`` 登记继承痕迹，
        prompt 构建据此注入）。语义与 worktree-reuse 继承一致：延续已有成果、
        从 tasks.md 第一个未勾选项继续，不重做、不回滚。未登记复用痕迹时返回空串
        （prompt 与现状逐字节一致）。

        Args:
            require_recovery: 为真时，除 ``get_reuse_record`` 非空外还 MUST 要求
                该记录携带恢复来源标记（``rec.get("recovery")``），否则返回空串。
                implementer 分支（code-review item 82d4de9525cd 起同 fast-track
                口径）与 fast-track 分支（fix-fasttrack-recovery-resume 3.1）均以
                ``require_recovery=True`` 择一注入；缺省 False 仅为兼容保留。

        判定源说明（fix-fasttrack-recovery-resume 3.4）：
        ① 本函数与 ``_fast_track_reuse_note`` 共享同一 ``_active_reuse`` 判定源
        （``wm.get_reuse_record``），fast-track 分支以 ``require_recovery=True``
        择一注入（恢复续做注记优先，未命中退回 Worktree 继承注记）；
        ② ``_active_reuse`` 亦由 ``_take_reusable_worktree`` / 跨 attempt 复用
        （``runner.py`` 补记）写入，故 ``require_recovery`` 判据不可省略——否则
        普通打回重派轮会被注入「曾因 daemon 重启被中断」的错误归因文案。
        """
        wm = getattr(self._pm, "worktree_manager", None)
        if wm is None or not hasattr(wm, "get_reuse_record"):
            return ""
        rec = wm.get_reuse_record(spec_name)
        if not rec:
            return ""
        if require_recovery and not rec.get("recovery"):
            return ""
        branch = rec.get("branch") or ""
        return (
            f"\n## 中断恢复续做（recovery resume）\n"
            f"本 spec 的实现 run 曾因 daemon 重启/停机被中断，框架保留了你在分支"
            f"上的已提交成果，本轮在原 worktree 内继续实现（当前分支："
            f"`{branch}`）。检查当前分支上已有的提交与 tasks.md 勾选进度，从第一个"
            f"未勾选项继续，不要重做已完成的工作，不要重置或回滚已有改动；中断前"
            f"未提交的现场（如有）同样在你的工作目录中，可审阅后继续使用。\n"
        )

    def _build_legacy_section(self, spec_name: str) -> str:
        """构建 implementer prompt 的「遗产检查」段（add-recovery-legacy-check 2.1）。

        无在册遗产返回空串（2.2：prompt 与现状逐字节一致）。有遗产时追加：
        - 遗产 worktree 绝对路径、分支名（worktree 模式），或仅分支名（仅分支模式）；
        - 现场快照：worktree 模式为 ``git status --short`` 脏文件（截断 50 行）；
          仅分支模式为 ``git log --oneline main..branch`` 提交快照；
        - 只读约束（不得在遗产内工作，已物理隔离为新 worktree）；
        - 收编 / 弃用自主决策要求与响应格式（含 ``salvaged from <branch>`` 标注）。

        仅分支模式（守卫拒绝重派接入）：守卫拒绝发生在成功收工清理之后，worktree
        已物理删除、仅分支留存完整已提交成果——告知后继 run 让其自主判断收编
        （cherry-pick / checkout 路径）或弃用，而非从零重做无感知。

        worktree_manager 缺失（测试/未初始化）时安全返回空串。快照采集失败时
        降级为「（无法读取快照）」，不阻断注入。
        """
        wm = getattr(self._pm, "worktree_manager", None)
        if wm is None or not hasattr(wm, "get_legacy"):
            return ""
        legacy = wm.get_legacy(spec_name)
        if not legacy:
            return ""
        path = legacy.get("path", "")
        branch = legacy.get("branch") or ""
        # None 值防御（code-review item 3d209a1b2914，与 _recovery_resume_note
        # 的 ``rec.get("branch") or ""`` 同口径）：.get 缺省值仅在键缺席时生效，
        # 键在值为 None 时按字面渲染会产出无法对账的 `None` 分支名继承指令；
        # 为空时以「（分支未登记）」占位渲染（与「条目缺场景标识」回退形态一致）。
        branch_disp = branch or "（分支未登记）"
        if path:
            location = (
                f"### 遗产位置\n"
                f"- 路径（只读参考，绝对路径）: `{path}`\n"
                f"- 分支名: `{branch_disp}`\n\n"
                f"### 脏文件快照（git status --short，继承自上轮未完成的工作）\n"
                f"```\n{self._legacy_dirty_snapshot(path)}\n```\n\n"
            )
            context = (
                f"上一次实现 run 在死亡前留下了未提交的半成品 worktree，被保留为「遗产」"
                f"供你参考与收编（框架不担保其内容正确性，决策权在你）。\n\n"
            )
        else:
            location = (
                f"### 遗产位置\n"
                f"- 分支名: `{branch_disp}`（worktree 已按成功收工清理，仅分支留存完整"
                f"已提交成果）\n\n"
                f"### 分支提交快照（相对基线分支的新增提交，git log --oneline）\n"
                f"```\n{self._legacy_branch_snapshot(branch)}\n```\n\n"
            )
            context = (
                f"上一次实现 run 自称完成但被收工守卫拒绝合并（缺件/异议见上文 "
                f"Previous run error），worktree 已清理，**完整的已提交成果仍保留在"
                f"分支上**，被登记为「遗产」供你参考与收编（框架不担保其内容满足"
                f"守卫要求，决策权在你）。\n\n"
            )
        return (
            f"\n\n## ⚠️ RECOVERY LEGACY (遗产检查 — 你是从守卫拒绝/死亡 run 的重派)\n"
            f"\n"
            f"{context}"
            f"{location}"
            f"### 边界约束（务必遵守）\n"
            f"- 遗产为**只读参考**：你只能在其中 inspect（cat / git log / git diff），"
            f"**不得**在其中执行任何写操作（不要 Edit/Write/commit；worktree 模式下"
            f"不要把遗产 worktree 作为你的工作目录，也不要在其中继续开发）。\n"
            f"- 你当前的工作目录是**全新的** worktree（与现状一致，物理隔离），所有新工作"
            f"都必须在你自己的 worktree 内进行。\n\n"
            f"### 你的决策权（二选一，框架不强加）\n"
            f"inspect 遗产后，自行决定：\n"
            f"1. **收编 (salvage)**：若遗产中的成果有价值，把对应内容引入你自己的"
            f" worktree（worktree 模式：复制文件内容并适配后提交；仅分支模式："
            f"`git cherry-pick <commit>` 或 `git checkout {branch_disp} -- <path>`）、"
            f"适配后提交，并在提交信息中注明来源分支，格式：\n"
            f"   `[fenix] {spec_name}: <改动> (salvaged from {branch_disp})`\n"
            f"   ，便于事后溯源，且验证链会照常全量验收你的产出（收编不豁免测试）。\n"
            f"2. **弃用 (discard)**：若遗产为破碎半成品或不值收编，从你自己的干净状态重做，"
            f"并在最终产出说明中注明弃用理由（无强制格式，一句话即可）。\n\n"
            f"### 响应格式要求\n"
            f"在你的任务书响应中明确声明本次选择了哪条路径：\n"
            f"- 收编：列出你从遗产移植的文件与其来源分支 `{branch_disp}`；\n"
            f"- 弃用：简述弃用理由。\n"
            f"若未使用遗产（首次实现 / 遗产已被兜底回收），本段不会出现，正常实现即可。\n"
        )

    def _legacy_branch_snapshot(self, branch: str) -> str:
        """现场采集仅分支遗产的提交快照（``git log --oneline <基线>..branch``）。

        基线经共享解析器 ``resolve_base_branch`` 取（origin/HEAD → 本地
        main → master → 回退 "main"，evo-fix-resume-base-branch-portability
        4.2）——非 main 主干仓库此前 unknown revision 恒空。采集失败（分支
        不存在等）返回降级提示串，不抛出异常。
        """
        import subprocess as _sp

        base = resolve_base_branch(self._pm.project_root)
        try:
            res = _sp.run(
                [
                    "git",
                    "-C",
                    str(self._pm.project_root),
                    "log",
                    "--oneline",
                    "-10",
                    f"{base}..{branch}",
                ],
                capture_output=True,
                text=True,
                timeout=10,
            )
        except Exception as e:
            return f"（快照采集失败: {e}）"
        out = (res.stdout or "").strip()
        if res.returncode != 0:
            return f"（快照采集失败: {(res.stderr or '').strip()[:120]}）"
        if not out:
            return "（分支相对基线无独立提交）"
        # 截断注记（code-review item c2e1ae217aa3）：与 _prev_error_section 同款
        # 口径——注明原文总字数，不静默截断。
        if len(out) > 2000:
            return f"{out[:2000]}\n…（快照原文共 {len(out)} 字，已尾部截断防提示词膨胀）"
        return out

    def _legacy_dirty_snapshot(self, wt_path: str) -> str:
        """现场采集遗产 worktree 的 ``git status --short`` 脏文件清单，截断 50 行。

        采集失败（worktree 已不存在等）返回降级提示串，不抛出异常。
        """
        import subprocess as _sp

        try:
            res = _sp.run(
                ["git", "-C", str(wt_path), "status", "--short"],
                capture_output=True,
                text=True,
                timeout=10,
            )
        except Exception:
            return "（无法读取遗产快照）"
        if res.returncode != 0:
            return "（无法读取遗产快照）"
        lines = res.stdout.splitlines()
        if not lines:
            return "（无脏文件，遗产已干净提交）"
        if len(lines) > 50:
            lines = lines[:50] + [f"... 其余 {len(lines) - 50} 个文件省略"]
        return "\n".join(lines)

    def _scenario_freeze_section(self, spec_name: str) -> str:
        """构建场景集冻结约束段（add-verify-scenario-freeze / design D1-D2）。

        修复轮（``_verify_fail_rounds > 0`` 或 tasks.md 含「## 验证修复」）时注入
        持久化集与「仅新增范围可追加、删减须理由」约束；首轮验证返回空串（不约束）。

        纯本地确定性读取（core.verify_scenarios），不触发 LLM。
        """
        try:
            from core.verify_scenarios import (
                load_scenario_set,
                is_repair_round,
                read_verify_fix_section,
                declares_new_delivery,
            )
        except Exception:
            return ""
        entry = None
        try:
            entry = self._pm.state_machine.read_one(spec_name)
        except Exception:
            entry = None
        # 冻结段主体 fail-open（code-review item edd7de1adc89）：is_repair_round /
        # load_scenario_set / read_verify_fix_section / declares_new_delivery /
        # persisted.scenarios 迭代任一抛错（如 tasks.md 读取 OSError、脏场景集）
        # 均回空串零注入，不沿 _build_prompt 冒泡中止该次派发——与同族
        # schema/freeze/evidence 段「prompt 软约束失败不阻断派发」口径一致。
        try:
            if not is_repair_round(self._pm.project_root, spec_name, entry):
                return ""
            persisted = load_scenario_set(self._pm.project_root, spec_name)
            if persisted is None or not persisted.scenarios:
                return ""
            fix_section = read_verify_fix_section(self._pm.project_root, spec_name)
            extended = declares_new_delivery(fix_section)
            ids = "、".join(s.id for s in persisted.scenarios)
            lines = [
                "",
                "## 验证场景集冻结（修复轮约束）",
                "",
                f"- 你处于**修复轮**：必须复用持久化场景集，不得重新膨胀场景面。",
                f"- 持久化集共 {len(persisted.scenarios)} 个既有场景（第 "
                f"{persisted.round} 轮稳定），**必须**全部覆盖：{ids}",
            ]
            if extended:
                lines.append(
                    "- 修复段声明了**新增交付范围**：仅允许为该新增范围追加场景，"
                    "新增场景在 JSON 顶层用 ``added_in_round`` 标注本轮轮次；"
                    "非该范围的场景不得新增。"
                )
            else:
                lines.append(
                    "- 修复段**未声明新增交付范围**：**不允许**新增任何场景"
                    "（修复轮不扩容，design D2）。"
                )
            lines.append(
                "- 移除既有场景**必须**在场景对象上用 ``remove_reason`` 字段给出理由"
                "（如对应功能已按任务书移除）；无理由的缺场景将被确定性校验器以"
                "持久化集补齐（等效于忽略你的删减），验证报告标注。"
            )
            lines.append("")
            return "\n".join(lines)
        except Exception:  # noqa: BLE001 — prompt 软约束 fail-open（同族段同口径），缺段零注入不阻断派发
            return ""

    def _interaction_contract_section(self, spec_name: str) -> str:
        """构建交互契约约束段（add-interaction-contract-and-per-assert-triage 1.2）。

        从 SPEC 文档声明式提取可交互候选（design D1 首版模式）；检出候选时注入
        覆盖要求与 ``covers`` / ``declared_display`` 元数据登记规范。未检出候选
        返回空串（prompt 与现状逐字节一致，与 legacy-section 同型）。
        """
        try:
            from core.interaction_contract import (
                InteractiveCandidate,
                collect_spec_candidates,
            )

            candidates = collect_spec_candidates(self._pm.project_root, spec_name)
        except Exception:
            return ""
        # 条目防御（code-review item a939a486bfeb）：collect_spec_candidates 上游
        # 回归返回非 list（如 dict/str）或条目非 InteractiveCandidate 时，渲染
        # 循环的属性访问会抛 AttributeError 冲出本段、中止整次派发 prompt 构建。
        # 与 _contract_findings_section 的 isinstance list 形状门 + 逐条目
        # isinstance 跳过、_verdict_cache_section 的逐条目防御同口径：脏数据
        # 逐条作废零注入，prompt 软约束失败不阻断派发。
        if not isinstance(candidates, list) or not candidates:
            return ""
        lines = [
            "",
            "## 交互契约",
            "",
            "- 页面中渲染为**可交互形态**的元素（按钮/按钮组/链接样式卡片/可点击行/"
            "表单控件）**必须**至少对应一个交互场景（点击/操作后的可观察结果断言），"
            "或在元素定义处声明「纯展示、不可交互」。",
            "- 本 SPEC 检出的可交互候选（声明式首版模式）：",
        ]
        for c in candidates:
            if not isinstance(c, InteractiveCandidate):
                continue
            note = "（SPEC 已标注纯展示）" if c.declared_display else ""
            lines.append(f"  - `{c.raw}`（{c.source}:{c.line}）{note}")
        lines += [
            "- 产出场景时，在场景对象上用 ``covers`` 字段登记该场景覆盖的元素标识"
            '（如 "covers": ["card-link"]）。',
            "- 无法生成交互场景的元素（纯展示），在任一场景对象上用 "
            '``declared_display`` 登记（如 "declared_display": ["btn-x"]）。',
            "- 契约校验器会确定性 diff 候选集与场景集：既无覆盖又无声明的元素会"
            "导致场景验收失败并退回重排（含链接样式卡片，v2-overview-page 事故的"
            "复发点）。",
            "",
        ]
        return "\n".join(lines)

    def _scenario_schema_section(self, include_top_level_contract: bool = False) -> str:
        """断言/操作必填字段 schema 注入段（evo-planner-scenario-schema-alignment 2.1）。

        三条会重写 ``test_scenarios.json`` 断言/操作结构的 agent 分支共用：
        planner-plan（出题）、fast-track（PHASE 2 自行写入场景集）、planner-judge
        （原地修复协议直接改写步骤与断言）。**administrator 修复通道不注入**——
        其约束段（``_admin_scenario_fix_constraints``）已机械告知「写回必过
        validate_scenario_dicts 门 + 按框架回传的逐条错误清单重修」，走
        「门 + 错误清单」自纠闭环而非生成侧盲写（2.4 边界，显式保持）。

        内容由 ``core/verify_engine/scenarios.py`` 的 ASSERTION_REQUIRED_FIELDS /
        ACTION_REQUIRED_FIELDS 单源表运行时渲染（每类型必填字段说明 + 合法 JSON
        样例）——与写端校验天然同源，改单源表即在此处生效，MUST NOT 手改任何
        prompt 文件（4.1/4.4 一致性回归锁定：改常量 → 注入文本随之变化）。

        ``include_top_level_contract``（evo-scenario-product-toplevel-contract 1.2）：
        仅 planner-plan 会话传 True——在段首注入 test_scenarios.json 顶层纯数组
        交付契约（正反例 + 与同目录 scenarios.json 的 dict 形态区分），与
        agents/planner-plan.md 静态模板互为双保险（D2）；fast-track / planner-judge
        等其他写入车道既有内容不变。
        """
        try:
            from core.verify_engine.scenarios import (
                ASSERTION_REQUIRED_FIELDS,
                ACTION_REQUIRED_FIELDS,
                CLI_ASSERTIONS,
                API_ASSERTIONS,
            )
        except Exception:  # noqa: BLE001 — prompt 软约束 fail-open（与 _scenario_freeze_section 同族），缺段零注入
            return ""

        try:
            lines = [
                "",
                "## 场景断言/操作必填字段（schema 单源，运行时渲染）",
                "",
            ]
            if include_top_level_contract:
                lines += [
                    "### test_scenarios.json 顶层交付契约（违反即整份拒收）",
                    "",
                    "test_scenarios.json 顶层必须是**纯 JSON 数组**，**不允许**用 "
                    '{"scenarios": […]} 之类 dict 包裹，读端对顶层非数组直接抛'
                    "「场景文件格式错误」整份拒收。",
                    '- 正例：`[{"id": "login-ok", "description": "…", '
                    '"steps": […], "assertions": […]}, …]`',
                    '- 反例（拒收）：`{"spec": "…", "scenarios": '
                    '[{"id": "login-ok", …}, …]}`',
                    "- 同目录 `scenarios.json`（场景持久化集）形状**相反**：其顶层是 "
                    'dict（读端要求含 "scenarios" 键）。两个文件形状不得互抄，写 '
                    "test_scenarios.json 时**不允许**参照 scenarios.json 的 dict 形态。",
                    "",
                ]
            lines += [
                "以下必填字段规则由 `core/verify_engine/scenarios.py` 的单源表"
                "（ASSERTION_REQUIRED_FIELDS / ACTION_REQUIRED_FIELDS）运行时渲染，"
                "与写端结构校验（validate_scenario_dicts）天然同源，缺必填字段的"
                "断言/操作会被写端校验剔除并触发退回重排（2026-09-13 两批 100% 剔除"
                "事故根因：生成侧只列类型名、未说明必填字段）。生成或修复场景时"
                "**必须**按下列字段填写完整，**不允许**仅写断言/操作类型名。",
                "",
                "### cli 断言必填字段",
                "",
            ]
            for atype in sorted(CLI_ASSERTIONS):
                lines.append(self._render_schema_type_line(atype, ASSERTION_REQUIRED_FIELDS, "type"))
            lines += ["", "### api 断言必填字段", ""]
            for atype in sorted(API_ASSERTIONS):
                lines.append(self._render_schema_type_line(atype, ASSERTION_REQUIRED_FIELDS, "type"))
            lines += ["", "### 操作必填字段（cli/api）", ""]
            for (kind, action), _specs in sorted(ACTION_REQUIRED_FIELDS.items()):
                lines.append(
                    self._render_schema_type_line(action, {action: _specs}, "action", kind=kind)
                )
            lines += [
                "",
                "### 场景顶层可选字段 resource_group（资源组互斥）"
                "",
                "",
                "权威源：`core/verify_engine/scenarios.py` 的 TestScenario.resource_group"
                "（字段语义与写端归一口径均以此为准，**不允许**自造同义字段名）。",
                "- 语义：并行执行时**同 resource_group 场景在飞互斥**，组内已有场景在飞"
                "时，同组其余场景自动顺延到下一批执行（等待不计入场景超时）。缺省空串 = "
                "不受限，未标记场景调度行为不变。",
                "- 词表：任意非空字符串组名（建议 kebab-case，如 `heavy-build`、"
                "`emulator`）。仅接受字符串形态；dict/bool/数字/null 会被写端归一为"
                "空串（视为未标记），不会报错打回。",
                "- 何时标记：重型场景**标记同一组**以互斥，交叉构建、模拟器、全量 "
                "ctest、长视频编码等高负载场景同批并行会互相挤占资源（2026-10-05 "
                "potplayer-base 交叉构建与 cfc 模拟器同批高负载下默认档 mp4 瞬时缺 "
                "moov atom 被误判失败）。样例："
                '`{"id": "win-cross-build", "resource_group": "heavy-build", ...}`。',
                "",
                "### flaky/env 豁免须附同窗并行上下文",
                "",
                "把失败场景归类 flaky/env（豁免）时，豁免理由**必须**附**同窗并行场景"
                "清单**（同批执行的场景 id）与**有效并行度**。引擎已在每个场景结果附 "
                "`parallel_context`（batch/peers/observed_parallel），豁免 evidence "
                "直接引用该字段即可；验证报告对缺该上下文的豁免条目自动落"
                "「证据不全」标记（缺证据时复核归因无法排除高负载互扰）。",
            ]
            lines.append("")
            return "\n".join(lines)
        except Exception as exc:  # noqa: BLE001 — prompt 软约束 fail-open（与 _scenario_freeze_section 同族）：单源表结构漂移回空串零注入，不阻断 prompt 构建/派发
            _logger.warning(
                "scenario schema section render failed, fail-open with empty section: %s",
                exc,
            )
            return ""

    def _render_schema_type_line(
        self, name: str, table: dict, type_key: str, kind: str = ""
    ) -> str:
        """渲染单源表条目为 prompt 行：必填字段说明 + 合法 JSON 样例。

        ``type_key``：样例的首键名（断言为 ``"type"``、操作为 ``"action"``）。
        样例的 JSON 形态 = 字段键放顶层（extra 键在 dict 形态即为顶层键，
        Assertion.from_dict 将其吸收进 extra）——样例即合法可复制结构。
        """
        specs = table.get(name) or ()
        field_bits = []
        for spec in specs:
            short = spec.get("short") or spec.get("key", "?")
            if spec.get("help"):
                field_bits.append(f"`{short}`（{spec['help']}）")
            else:
                field_bits.append(f"`{short}`")
        head = f"- `{name}`"
        if kind:
            head += f"（kind: {kind}）"
        if not specs:
            return f"{head}：无必填字段"
        sample_parts = [f'{{"{type_key}": "{name}"']
        for spec in specs:
            key = (spec.get("key") or "").replace("extra.", "")
            sample_parts.append(f', "{key}": {spec.get("example", "...")}')
        sample_parts.append("}")
        return f"{head}：必填 {'、'.join(field_bits)}。" f"样例：`{''.join(sample_parts)}`"

    def _triage_recheck_section(self, spec_name: str) -> str:
        """构建优先复核注入段（add-verdict-evidence-taxonomy D5）。

        读取 pm_engine 落盘的 ``.fenix/verify-progress/<spec>/triage_recheck.json``
        （连续 2 轮 warning 的场景清单），注入 planner prompt 的「优先复核」清单，
        与 scenario-freeze 的基准集注入同一接入点（纯本地确定性读取，不触发 LLM）。
        文件缺失 / 为空 → 返回空串（不约束）。
        """
        # 读点净化与写侧单源（code-review item 694d1d7ac13f，同下方
        # _verdict_rejection_section 手法）：写方 escalation 三处 triage_recheck
        # 路径经 safe_component 净化目录成分，此处裸内插 spec_name 在病理名下
        # 会嵌套子目录、恒读空，优先复核注入静默失效。
        recheck_path = _vp_read_path(
            self._pm.project_root, spec_name, "triage_recheck.json"
        )
        if not recheck_path.exists():
            return ""
        data = _load_json_lenient(recheck_path)
        if data is None:
            return ""
        if not isinstance(data, list) or not data:
            return ""
        ids = "、".join(str(s) for s in data if s)
        if not ids:
            return ""
        return (
            "\n\n## 优先复核清单（warning 收敛升级）\n"
            f"- 以下场景连续 2 轮验证均为 warning，被标记为「优先复核」：{ids}\n"
            "- 你必须优先重新执行这些场景，甄别其根因究竟是真实产品缺陷（应改判 "
            "classification=product-bug 并 failed）还是确属 flaky/env（可维持 warning）。\n"
            "- 切勿继续无限悬置为 warning；若确为产品缺陷，必须在本次裁决中如实分类并 failed。\n"
        )

    def _verdict_rejection_section(self, spec_name: str) -> str:
        """构建裁决驳回注入段（verdict-rejection-retry：重试幂等陷阱修复）。

        读取 pm_engine 落盘的 ``.fenix/verify-progress/<spec>/verdict_violations.json``
        （上一轮裁决被确定性校验驳回的违规明细），注入 judge prompt，告知重试
        judge 具体缺口。文件缺失/为空 → 返回空串（首轮裁决不注入）。

        fix-verdict-dedup-resynthesis：兼容批量归因查重违规形态（条目
        ``{"scenario_ids": [...], "reason": ...}``，无单场景 scenario_id），
        并扩展定向纪律——查重拒绝的重试是**轻量重合成**：只重写清单内场景的
        ``first_failed_step`` 与断言 triage evidence 归因文本字段，其余字段
        原样保留，禁止复现/调查/改判定。
        """
        # 读点净化与写侧单源（code-review item 9665956bd581）：写方
        # verdict_evidence._verdict_violations_path 经 _spec_dir_component
        # （= safe_component），此处裸内插 spec_name 在病理名下会嵌套子目录、
        # 恒读空，verdict-rejection-retry 定向注入静默失效。
        rejection_path = _vp_read_path(
            self._pm.project_root, spec_name, "verdict_violations.json"
        )
        if not rejection_path.exists():
            return ""
        data = _load_json_lenient(rejection_path)
        if data is None:
            return ""
        if not isinstance(data, list) or not data:
            return ""
        lines = [
            "\n\n## ⚠️ 上一轮裁决已被校验驳回\n"
            "- 你现在看到的是重试裁决：上一轮写回的 report.json 未通过框架确定性校验，"
            "违规明细如下：\n"
        ]
        is_dedup = False
        # reason/status 等文本呈现字段经 _str_field 归一（code-review item
        # 79092a1e677b）：与本文件 error/evidence/terminal 同族口径对齐，
        # 上游回归落结构化脏值时不以 repr 形态渲染进 judge 重试提示词。
        for v in data:
            if not isinstance(v, dict):
                continue
            sids = _str_id_list(v.get("scenario_ids"))
            if sids:
                # 批量归因查重违规（fix-verdict-dedup-resynthesis）：无单场景
                # scenario_id，场景集在 scenario_ids 列表；非 list 脏值经
                # _str_id_list 作废回空（落单场景分支呈现，is_dedup 不误标）
                is_dedup = True
                lines.append(
                    f"  - 批量归因查重违规（场景：{'、'.join(sids)}）："
                    f"{_str_field(v.get('reason'))}\n"
                )
            else:
                # 空标识回退（code-review item df7cbbba39fe，与
                # _resynthesis_directive_section 的同款回退同口径）：
                # scenario_id 缺失/None 时标注「条目缺场景标识」，status 缺省
                # 呈现 ?，避免 judge 拿到「场景 `None`（status=None）：None」
                # 无法对账的空清单行。
                sid = v.get("scenario_id")
                sid_disp = f"`{sid}`" if sid else "（条目缺场景标识）"
                status_disp = _str_field(v.get("status")) or "?"
                lines.append(
                    f"  - 场景 {sid_disp}（status={status_disp}）："
                    f"{_str_field(v.get('reason'))}\n"
                )
                # 步骤失败型场景（verdict-step-failure-evidence-derivation）：
                # 框架已由失败信号派生缺省 failed_assertions 清单，逐条抄入
                # evidence.failed_assertions 并给出对应 assertion_triage 即可通过
                # 覆盖校验——重试轮直接拿到应申报条目，不再撞空表死循环。
                derived = v.get("derived_failed_assertions")
                if isinstance(derived, list) and derived:
                    lines.append(
                        "    - 应申报条目（框架派生缺省清单，步骤失败型场景必填）："
                        "逐条抄入 evidence.failed_assertions，并逐条给出对应 "
                        "assertion_triage 归因：\n"
                    )
                    for d in derived:
                        if isinstance(d, dict):
                            # 逐条 JSON 注入过 _bounded_evidence 单源截断
                            # （code-review item 2eb8a336d5f5，同族注入口径）
                            lines.append(
                                "      - "
                                + _bounded_evidence(json.dumps(d, ensure_ascii=False))
                                + "\n"
                            )
        lines.append(
            "- ⚠️ report.json 中已存在的 classification/evidence（上一轮残留）"
            "不代表裁决合规，缺失的 `assertion_triage` 逐断言归因同样是强制字段。\n"
            "- **重试定向纪律（judge 效率治理 2026-09-06）**：只对上述违规清单中的"
            "场景重新裁决/取证；其余非 PASS 场景已写入 report.json 的 "
            "classification/evidence/assertion_triage 视为受理，**原样保留、"
            "禁止重新复现或改写**，覆盖写回时不得改动清单外场景的任何字段"
            "（整轮重跑式重试是 15-25 分钟×N 的确定性浪费）。\n"
        )
        if is_dedup:
            lines.append(
                "- **查重拒绝 = 轻量重合成**："
                "对上述查重违规场景，**必须**只重写其归因**文本字段**（`first_failed_step` "
                "与断言 triage 的 `evidence`），**不允许**重新调查/复现/改写判定、"
                "**不允许**改动任何未拒绝场景的字段；归因文本**必须**引用本场景自己的"
                "步骤序号/断言 label/完整 error（见下方重合成指令段逐场景素材），"
                "**不允许**套用共享模板串，连步骤引用都复制的同文仍会被查重门再拒。\n"
            )
        return "".join(lines)

    def _resynthesis_directive_section(self, spec_name: str) -> str:
        """重合成指令注入段（fix-verdict-dedup-resynthesis 3.2）。

        批量归因查重拒绝时框架写 ``dedup_resynthesis_directive.json``；存在时
        注入：被拒场景清单 + 逐场景现有归因文本与失败步骤序号/断言 label 差异化
        素材 + 归因文本契约（MUST 引用本场景局部数据、MUST NOT 套用共享模板串）。
        文件缺失/损坏 → 返回空串（普通裁决轮零注入，prompt 与现状逐字节一致）。
        """
        # 读点净化与写侧单源（code-review item 9665956bd581）：写方
        # verdict_evidence._resynthesis_directive_path 同走 safe_component。
        directive_path = _vp_read_path(
            self._pm.project_root, spec_name, "dedup_resynthesis_directive.json"
        )
        if not directive_path.exists():
            return ""
        data = _load_json_lenient(directive_path)
        if data is None:
            return ""
        if not isinstance(data, dict):
            return ""
        # violations/scenarios 形状防御（code-review item 87cab1ee84ae）：脏值
        # 为非可迭代真值标量时裸 for 迭代抛 TypeError 中止整次 judge prompt
        # 构建，为字符串时按单字符迭代静默渲染空清单——非 list 作废回空，走
        # 既有真值早退分支，与 _verdict_rejection_section 的 isinstance list
        # 判定及 _str_id_list 归一同族口径对齐。
        violations = data.get("violations")
        if not isinstance(violations, list):
            violations = []
        scenarios = data.get("scenarios")
        if not isinstance(scenarios, list):
            scenarios = []
        if not violations or not scenarios:
            return ""
        lines = [
            "\n\n## ♻️ 批量归因查重重合成指令\n"
            "- 本轮是**轻量重合成**：只重写下列被拒场景的归因文本字段"
            "（`first_failed_step` 与断言 triage 的 `evidence`），**不允许**"
            "调查/复现/改写判定、**不允许**改动未拒绝场景的任何字段。\n"
            "- 被拒场景清单：\n"
        ]
        for v in violations:
            if not isinstance(v, dict):
                continue
            # 空标识回退（code-review item fe726cbd29b2）：与 _verdict_rejection_
            # section 的单场景分支同口径——scenario_ids 缺失或经 _str_id_list
            # 作废回空时回退渲染单场景 scenario_id，两者皆空保留 reason 并标注
            # 缺场景标识，避免 judge 拿到「- : <理由>」无法对账的空清单行。
            sids = "、".join(_str_id_list(v.get("scenario_ids")))
            if not sids:
                single = v.get("scenario_id")
                sids = f"`{single}`" if single else "（条目缺场景标识）"
            lines.append(f"  - {sids}: {_str_field(v.get('reason'))}\n")
        lines.append(
            "- 各被拒场景的差异化素材（框架已掌握的场景局部数据，归因改写**必须**"
            "逐场景引用，**不允许**套用共享模板串）：\n"
        )
        # classification/status/reason 等文本呈现字段经 _str_field 归一
        # （code-review item 79092a1e677b）：与 _verdict_rejection_section
        # 同族口径，畸形结构化脏值不以 repr 形态渲染进重合成指令。
        for sc in scenarios:
            if not isinstance(sc, dict):
                continue
            sid = sc.get("scenario_id") or "?"
            # 归因素材过 _bounded_evidence 单源截断（code-review item
            # 2eb8a336d5f5，同族注入口径）：first_failed_step/断言 label 源于
            # 裁决自由文本，病理肥大条目不得撑爆 judge prompt。
            ffs = _bounded_evidence(_str_field(sc.get("first_failed_step")))
            step_no = sc.get("failed_step_number") or ""
            labels = (
                _bounded_evidence(
                    "、".join(str(s) for s in (sc.get("assertion_labels") or []))
                )
                or "（无）"
            )
            lines.append(
                f"  - `{sid}`（classification={_str_field(sc.get('classification')) or '?'}，"
                f"status={_str_field(sc.get('status')) or '?'}）:\n"
                f"      first_failed_step 现状: {ffs}\n"
                f"      失败步骤序号: {step_no or '（未提取）'}；"
                f"断言 label: {labels}\n"
                f"      → 改写后 first_failed_step/断言 evidence **必须**引用上述"
                f"本场景步骤序号与断言 label（完整 error 优先取自 assertion_results），"
                f"禁止与其它场景共享逐字相同的归因文本\n"
            )
        return "".join(lines)

    def _requeue_manifest_section(self, spec_name: str) -> str:
        """回炉清单注入段（add-judge-incremental-attribution 2.2 / design D2）。

        场景级查重拒绝时框架写 ``requeue_manifest.json``（requeue 子集清单）；
        存在时注入：本轮 judge MUST 只重做 requeue 子集场景的归因文本字段，
        其余（accept）场景归因原样保留复用——MUST NOT 重写非回炉场景。
        文件缺失/损坏 → 返回空串（普通裁决轮零注入，prompt 与现状逐字节一致）。
        """
        # 读点净化与写侧单源（code-review item 9665956bd581）：写方
        # verify_engine.judge_files._requeue_manifest_path 本就经
        # safe_component，此前裸内插在病理名下恒读空、回炉清单注入失效。
        manifest_path = _vp_read_path(
            self._pm.project_root, spec_name, "requeue_manifest.json"
        )
        if not manifest_path.exists():
            return ""
        data = _load_json_lenient(manifest_path)
        if data is None:
            return ""
        if not isinstance(data, dict):
            return ""
        requeue_ids = _str_id_list(data.get("requeue_scenario_ids"))
        if not requeue_ids:
            return ""
        return (
            "\n\n## 🔄 场景级回炉清单\n"
            "- 本轮是 **requeue 子集回炉**：只重做下列被拒场景的归因文本字段"
            "（`first_failed_step` 与断言 triage 的 `evidence`），**不允许**"
            "调查/复现/改写判定。\n"
            f"- 回炉场景清单：{'、'.join(requeue_ids)}\n"
            "- 清单外场景归因已通过查重（accept），**原样保留复用，不允许"
            "重写/复现/改动任何字段**；回炉完成后框架会对整轮再做一次查重校验。\n"
            "- 归因文本契约同「批量归因查重重合成指令」：**必须**逐场景引用本场景"
            "局部数据（步骤序号/断言 label/完整 error），**不允许**套用共享模板串。\n"
        )

    def _result_gate_section(self, spec_name: str, agent_type: str = "planner-judge",
                             wt_path: Path | None = None) -> str:
        """产物硬门契约注入段（add-judge-artifact-gate D2）。

        告知 planner-judge/planner-plan：run 成功判定 = 进程正常退出 **且** 结果
        文件落盘且为可解析非空 JSON；收工不写/写空/非法 JSON → 判失败并自动原地
        退避重试（不进裁决重试预算）。路径经 planner_result_path 与 runner 硬门
        同源计算。纯静态文本，零 IO、零状态条件。

        spec-review（2026-09-15 事故修复）：评审车道此前没有本段，模型把结果
        JSON 当正文 fenced 代码块吐出、end_turn 自然收工，结果文件从未落盘。
        评审段额外强调「正文里的 JSON 不算交付，框架只读文件」并把路径经
        spec_review_result_path 同源计算。

        implementer / fast-track（fix-impl-resultfile-contract-gap D1/D2）：实现者
        车道此前也没有本段——plan/评审补充后仍漏实现者两分支，2026-09-16 起
        implementer 收工硬门（_check_impl_result_artifact，fail-closed）一直拦截，
        但提示词从未告知「不写=判失败」，模型把结果文件当最后一件家务、优先跑
        全量套件/核实交付物，验证中自然 end_turn → 文件从未落盘 → 整轮白烧重派
        （7 次实证，合计 $97.86）。本段按 agent_type 分派路径并补齐实现者特有
        要素：先落盘再深入（绑定到全量套件**之前**）、无后台节拍声明。
        """
        if agent_type == "spec-review":
            result_path = spec_review_result_path(self._pm.project_root, spec_name)
            return (
                "\n\n## 结果文件硬门\n"
                "- 框架对本次评审的成功判定 = 进程正常退出 **且** 结果文件已落盘"
                "且为可解析的非空 JSON。\n"
                f"  - 评审结果文件（**唯一交付落点**）：{result_path}\n"
                "- **只把 JSON 写在回复正文里不算交付**：框架不解析正文，只读文件。"
                "正文里的 JSON 会被当作「结果文件缺失」→ 本次评审判**失败**并整轮"
                "重派（浪费一轮 token）。\n"
                "- **必须**用 Write 工具写入上方路径；收工前未写 / 文件为空 / 非法 "
                "JSON → 判**失败**并原地重试（fail-closed）。\n"
                "- 结果文件**必须**为合法 JSON，字符串内换行/引号/控制字符必须转义。\n"
                "- **先落盘再深入**：先完成最小必要结果落盘，再做深入调查/复现，"
                "深入调查不会为产物缺失兜底。\n"
            )
        if agent_type in ("implementer", "fast-track"):
            if wt_path is not None:
                result_path = str(impl_result_path(wt_path))
                wt_note = ""
            else:
                # wt_path 不可得（测试/异常场景）→ 降级相对路径表述（D1），不崩溃。
                # worktree 位置说明放路径之外独立一行（同 _selfcheck_section
                # wt_note 口径，code-review item 308bdf1cbab0）：全角括号说明
                # 紧贴路径会被照抄进路径/命令实参，路径保持纯净相对路径字面量。
                result_path = ".fenix-run-result.json"
                wt_note = "  （路径为 worktree 根目录下的相对路径）\n"
            text = (
                "\n\n## 结果文件硬门（实现者收工契约）\n"
                "- 框架对本次 run 的成功判定 = 进程正常退出 **且** 结果文件已落盘"
                "且为可解析的非空 JSON。\n"
                f"  - 结果文件（**唯一交付落点**）：{result_path}\n"
                f"{wt_note}"
                "- **收工前未写 / 文件为空 / 非法 JSON → 本次 run 判失败并原地"
                "退避重试（整轮 token 重烧）**。\n"
                "- **正文里的 JSON 不算交付**：框架不解析正文，只读文件，正文里的"
                "JSON 会被当作「结果文件缺失」→ 本次 run 判**失败**。\n"
                "- **先落盘再深入**：先写一份最小可判的结果文件，再做（降级路径的）"
                "全量套件回归 / 交付物核实等收尾工作，深入调查/验证不会为产物缺失"
                "兜底。\n"
                "- 结果文件**必须**为合法 JSON，字符串内换行/引号/控制字符必须转义"
                "（建议以 `json.dump` 生成而非手工拼接文本）。\n"
                # 任务勾选纪律 + findings 验收偏差契约（evo-add-acceptance-
                # deviation-reporting 1.2）：措辞单源于模块级函数，result_gate
                # 硬门共用同一常量（implementer/fast-track 两车道同义生效）。
                + acceptance_deviation_discipline_section()
                # 长任务后台等待契约句不在本段重复注入：_build_prompt 统一
                # 收尾处 _long_task_wait_section 已覆盖 implementer/fast-track
                # 两车道（同一单一来源），此处再拼会致同一 prompt 内双份
                # （code-review item b7136122191e）。
            )
            if agent_type == "fast-track":
                # add-fasttrack-verification-write-gate（任务 1.2）：fast-track
                # 专属契约句，与 run 末产物硬门（result_gate._check_impl_result_
                # artifact → parse_fast_track_verification）同一解析口径。MUST
                # 仅在 fast-track 车道拼入——本块被 implementer（full 车道）
                # 共用，无条件注入会给 full 车道强加 fast-track 专属义务。
                text += (
                    "- **fast-track 车道专属**：success 结果文件必须含合法 "
                    "verification 段（scenarios 非空、每条含非空 "
                    "scenario_id/description、status 枚举合法、verdict 属 "
                    "verified/bug-found），run 末产物硬门按同一解析口径校验，"
                    "缺段/不完整当场拒收并要求原地补写。\n"
                )
            return text
        if agent_type not in ("planner-plan", "planner-judge"):
            # 未知车道白名单拦截（code-review item 229d2ae6428b）：此前任何其余
            # agent_type（未来新增车道误调/调用方拼错）都会静默落到本段 planner
            # 硬门，误导 agent 向主树 planner 产物路径写文件——与 _fill_placeholders
            # 的 fail-loud 白名单纪律同口径。选返回空串 + WARNING 而非抛错：调用点
            # （_build_prompt）以 prompt += 拼接，抛错会中断整次 prompt 构建，
            # 空串仅缺本段并留告警痕迹，不影响其余段落照常注入。
            _logger.warning(
                "_result_gate_section 收到未知 agent_type=%r，跳过产物硬门段注入",
                agent_type,
            )
            return ""
        result_path = planner_result_path(self._pm.project_root, spec_name, "planner-judge")
        scenarios_path = planner_result_path(self._pm.project_root, spec_name, "planner-plan")
        return (
            "\n\n## 结果文件硬门\n"
            "- 框架对本次 run 的成功判定 = 进程正常退出 **且** 结果文件已落盘"
            "且为可解析的非空 JSON。\n"
            f"  - planner-judge 结果文件：{result_path}\n"
            f"  - planner-plan 结果文件：{scenarios_path}\n"
            "- 收工前未写 / 文件为空 / 非法 JSON → 本次 run 判**失败**并自动原地"
            "退避重试（不消耗裁决重试预算）；产物缺失的运行结果不会被当作成功采纳"
            "（fail-closed）。\n"
            "- 结果文件**必须**为合法 JSON，字符串内换行/引号/控制字符必须转义，"
            "建议以代码 `json.dump` 生成而非手工拼接文本（不可解析的裁决读侧按 fail-closed 阻断，不视为 verified）"
            "。\n"
            "- **先落盘再深入**：先完成最小必要产物落盘，再做深入调查/复现，"
            "深入调查不会为产物缺失兜底。\n"
        )

    # ── 截断恢复（add-judge-artifact-gate D3：逐场景 checkpoint 的恢复语义）────
    # 判据与跨轮裁决缓存（指纹匹配）不同：checkpoint 恢复只看**字段在位性**——
    # classification/evidence 已合法落盘的非 PASS 场景视为已归档，重试 judge
    # 直接沿用、只补缺失/非法场景；不要求断言指纹跨轮一致（其实是同一轮失败后的
    # 原地重试，复现结果天然一致）。

    _CLASSIFICATION_VALUES = ("product-bug", "test-defect", "flaky", "env")

    @staticmethod
    def _scenario_classified(scenario: dict) -> bool:
        """非 PASS 场景是否已归因存档：classification 合法且 evidence 非空。

        evo-env-attribution-evidence-gate 1.2 辅门收紧：env 分类条目还须
        过证据门（可复核环境量测 + 验证窗口外对照样本双要件，结构化字段
        优先、文本回退，判据单源 ``judge_files.judge_env_evidence_gate``）
        ——缺证据字段不视为「已归因存档」，截断恢复不沿用、重试 judge 重
        裁决（迁移期历史 checkpoint 中无证据字段的 env 条目会被重裁决一次，
        方向保守正确：宁重检不误 accept）。
        """
        if not isinstance(scenario, dict):
            return False
        cls = scenario.get("classification")
        if not isinstance(cls, str) or cls not in PromptBuilder._CLASSIFICATION_VALUES:
            return False
        ev = scenario.get("evidence")
        if not (isinstance(ev, dict) and bool(ev)):
            return False
        if cls == "env":
            # 与 _verdict_cache_section 同族 fail-open（code-review item
            # ba12983532e0）：judge_files 模块级故障时导入/门检异常回 False——
            # 该 env 场景不进截断恢复沿用清单、零注入，不阻断 judge 提示词构建。
            try:
                from core.verify_engine.judge_files import judge_env_evidence_gate

                gate_ok, _missing = judge_env_evidence_gate(scenario)
            except Exception:  # noqa: BLE001 — prompt 软约束 fail-open，缺段零注入不阻断派发
                return False
            if not gate_ok:
                return False
        return True

    def _checkpoint_recovery_section(self, spec_name: str) -> str:
        """截断恢复注入段（add-judge-artifact-gate D3，checkpoint 恢复语义）。

        上一轮 run 可能已把对 report.json 的增强以逐场景 checkpoint 形式落盘
        （流截断后产物硬门判失败 → 原地重试）。读取现 report.json，把已带合法
        classification/evidence 的非 PASS 场景注入「直接沿用、只补缺失」清单——
        与跨轮已裁决场景注入段（judge 效率治理 E，断言指纹判据）正交：本段判据为
        **字段在位性**，是同一轮失败后原地重试的恢复语义。

        报告文件缺失/损坏/无遗留 → 返回空串（零注入，首轮 judge 不注入）。
        """
        # 读点净化与写侧单源（code-review item 546b99ae29b2）：写方
        # verify_engine._save_report 经 safe_component 净化目录成分，裸内插
        # spec_name 在病理名下指向从未落盘的目录，截断恢复注入静默失效。
        report_path = _vp_read_path(self._pm.project_root, spec_name, "report.json")
        data = _load_json_lenient(report_path)
        if data is None:
            return ""
        if not isinstance(data, dict):
            return ""
        # scenarios 形状防御（code-review item 6c4b177ebf52）：落盘 JSON 的
        # scenarios 为非可迭代真值标量（如数字）时裸 for 迭代抛 TypeError 中止
        # 整次 judge 派发 prompt 构建——非 list 作废回空，走既有 kept 空早退
        # 零注入，与 _verdict_rejection_section 的 isinstance list 判定同口径。
        scenarios = data.get("scenarios")
        if not isinstance(scenarios, list):
            scenarios = []
        kept = []
        for sc in scenarios or []:
            if not isinstance(sc, dict):
                continue
            if sc.get("status") in ("pass", "passed"):
                continue
            if self._scenario_classified(sc):
                kept.append(sc)
        if not kept:
            return ""
        # 空标识回退（code-review item bdcb4527dfb6，与 _verdict_rejection_
        # section / _resynthesis_directive_section 的「条目缺场景标识」回退同
        # 口径）：kept 准入判据 _scenario_classified 只守卫 classification 与
        # evidence，不守卫 scenario_id——缺失/为空的脏 report.json 条目裸
        # str() 会以字面 None 进入 judge 的「直接沿用」清单（judge 无法定位
        # 该场景却被告知沿用其结论）。有标识条目渲染与现状逐字节一致。
        ids = "、".join(
            str(sc.get("scenario_id")) if sc.get("scenario_id") else "（条目缺场景标识）"
            for sc in kept
        )
        return (
            "\n\n## ♻️ 截断恢复：已归因场景直接沿用\n"
            "- 上一次以失败收场的 run（网关流截断等瞬态）已对下列场景完成逐场景"
            "checkpoint 写盘，其 classification/evidence 已合法落盘，"
            "**直接沿用，不允许二次裁决/复现/改写**，覆盖写回时对仍在位的字段"
            "原样保留：\n"
            f"  - {ids}\n"
            "- 已归档场景仍需逐场景核对 `assertion_triage` 是否齐全：缺则只补断言"
            "归因后覆盖写回，不重新取证。\n"
            "- 仅对**缺失或非法**（无 classification / 非法 classification / "
            "空 evidence）的场景做完整裁决，并逐一写回 checkpoint。\n"
        )

    def _verdict_cache_section(self, spec_name: str) -> str:
        """跨轮已裁决场景注入段（judge 效率治理 E，2026-09-06）。

        当前轮 report.json 的非 PASS 场景按断言指纹（``scenario_fingerprint``，
        引擎侧失败断言内容 hash）比对上轮采纳缓存（verdict_cache.json），命中
        者注入「结论可直接沿用」清单——judge 对命中场景免复现/免重取证，仅把
        既有结论原样写回 report.json（确定性校验器仍要求全量字段在位，写回
        不可省）。无缓存/零命中/读取异常 → 返回空串（零注入，prompt 回退）。
        """
        try:
            from core.verdict_check import load_verdict_cache, scenario_fingerprint
        except Exception:  # noqa: BLE001 — prompt 软约束 fail-open（与 _scenario_freeze_section 同族），缺段零注入
            return ""

        # 读点净化与写侧单源（code-review item 546b99ae29b2）：写方
        # verify_engine._save_report 经 safe_component 净化目录成分，裸内插
        # spec_name 在病理名下指向从未落盘的目录，跨轮已裁决缓存注入静默失效。
        report_path = _vp_read_path(self._pm.project_root, spec_name, "report.json")
        report = _load_json_lenient(report_path)
        if report is None:
            return ""
        if not isinstance(report, dict):
            return ""
        try:
            cache = load_verdict_cache(self._pm.project_root, spec_name)
            if not cache:
                return ""
            hits = []
            for sc in report.get("scenarios") or []:
                if not isinstance(sc, dict) or sc.get("status") in ("pass", "passed"):
                    continue
                entry = cache.get(str(sc.get("scenario_id")))
                if not isinstance(entry, dict):
                    continue
                # 空指纹按未命中处理（fail-open，code-review item 369dcba19363，
                # 与 tag_cached_attributions 的空指纹守卫同口径）：两侧空串相等
                # 会把「无法计算指纹」误判成「失败复现一致」，向 judge 下发免复现
                # 注入。
                fp = entry.get("fingerprint") or ""
                if not fp or fp != scenario_fingerprint(sc):
                    continue
                hits.append((str(sc.get("scenario_id")), entry))
        except Exception:  # noqa: BLE001 — 兑现 docstring fail-open 承诺（code-review item fdd69e5b513e）：缓存读取 OSError/畸形场景 dict 令指纹计算抛异常时零注入回退，不中断 judge 派发
            return ""
        if not hits:
            return ""
        lines = [
            "\n\n## ♻️ 跨轮已裁决场景（断言指纹一致，免复现）\n"
            "- 下列场景的失败断言内容与上一轮已采纳裁决完全一致（框架指纹比对），"
            "其下述 classification/evidence/assertion_triage **直接原样写回 "
            "report.json**，**不允许**重新复现/重取证/改写（重验轮的确定性浪费）。\n"
            "- 仅对本清单之外的场景做完整裁决。\n"
        ]
        for sid, entry in hits:
            # 体量上限（code-review item 51afdd0563fd）：命中条目的
            # evidence/assertion_triage 复用 _bounded_evidence 单源截断＋注记，
            # 与 admin evidence 预算截断口径一致，防上轮肥大信号线性膨胀 judge prompt。
            # classification 同族归一＋截断（code-review item 9360ef0b82e1）：与
            # evidence/assertion_triage 及 _verdict_rejection_section 的
            # status/reason 口径对齐——verdict_cache.json 属落盘 JSON 读侧，
            # 上游回归落 dict/list/超长脏值时不以 repr 或未截断原文形态渲染。
            lines.append(
                f"  - `{sid}`: "
                f"classification={_bounded_evidence(_str_field(entry.get('classification')))}, "
                f"evidence={_bounded_evidence(json.dumps(entry.get('evidence'), ensure_ascii=False))}, "
                f"assertion_triage={_bounded_evidence(json.dumps(entry.get('assertion_triage'), ensure_ascii=False))}\n"
            )
        return "".join(lines)

    def _scenario_static_findings_section(self, spec_name: str) -> str:
        """场景静态缺陷情报段（add-scenario-defect-triage-gate D5）。

        读取 ``scenario_static_findings.json``（扫描器落盘，pattern 表驱动：
        跨轮端口残留 / 双汉字文本选择器等机械可查模式）渲染定向情报段——
        逐条 scenario_id + 缺陷说明，声明「修复属 judge 职责、先修已知缺陷
        再裁决」。findings 缺失/为空/损坏 → 返回空串（零注入，prompt 与现状
        逐字节一致）。
        """
        try:
            from core.verify_engine.scenario_static_check import load_findings
        except Exception:  # noqa: BLE001 — prompt 软约束 fail-open（与 _scenario_freeze_section 同族），缺段零注入
            return ""

        findings = load_findings(self._pm.project_root, spec_name)
        if not findings:
            return ""
        lines = [
            "",
            "## 场景静态缺陷情报（定向情报，修复属 judge 职责）",
            "",
            "框架对当前场景集做了机械可查的静态缺陷扫描，下列场景存在已知缺陷模式：",
            "",
        ]
        for f in findings:
            if not isinstance(f, dict):
                continue
            # message 过 _bounded_evidence 单源截断（code-review item
            # 2eb8a336d5f5，同族注入口径）
            lines.append(
                f"- `{f.get('scenario_id')}` [{f.get('rule_id')} "
                f"{f.get('location')}]: {_bounded_evidence(_str_field(f.get('message')))}"
            )
        lines += [
            "",
            "处理要求：",
            "- **修复属 judge 职责**：对上述已检出场景，必须先修复已知缺陷再裁决"
            "（属场景文件缺陷 → 按文末「原地修复协议」申报 scenario-repaired）；",
            "- 修复已裁决场景（含跨轮写回场景）合法，受冻结 diff 记账保护"
            "（无理由移除才确定性补齐），不视为冻结违规；",
            "- 本情报为静态机械检出（只收确定性模式），可能误报，修复前请以源码/"
            "执行证据核实，非缺陷项在 evidence 中说明即可。",
            "",
        ]
        # 聚合总量再截断（code-review item d3c9367e166b）：单条 message 的 200k
        # 上限只约束逐条情报文本，条数不设限，join 后段落总量随条目数线性膨胀。
        # 与同族聚合截断先例（_ocr_findings_section baceba51c93f / code-fix
        # {items} de15b8f3f03e / _build_evolution_prompt 6ca1fec001f5）同口径：
        # 对渲染后段落整体再过一次 _bounded_evidence，保证情报段注入长度有界；
        # 上限内原样返回（prompt 与现状逐字节一致）。
        return _bounded_evidence("\n".join(lines))

    def _scenario_reroute_directive_section(self, spec_name: str) -> str:
        """场景缺陷改道指令段（add-scenario-defect-triage-gate D2）。

        改道门把 bug-found 清单判为全场景缺陷时，框架写
        ``scenario_reroute_directive.json`` 并重派 judge——本段读取渲染定向指令：
          1. 上轮清单全场景缺陷统计（失败场景全部 test-defect/flaky，
             product-bug=0，未显式分类保守不改道）；
          2. MUST 申报 ``scenario-repaired`` 按原地修复协议修场景，禁止申报
             bug-found（真产品缺陷才允许 bug-found）；
          3. 已裁决场景修复合法 + 冻结 diff 记账保护声明（无理由移除才确定性
             补齐，不视为冻结违规）。
        文件缺失/损坏 → 返回空串（零注入，非改道轮 prompt 与现状逐字节一致）。
        """
        # 读点净化与写侧单源（code-review item c6d32fd8ff1e）：写方
        # escalation 改道指令落盘同走 safe_component 净化目录成分，此处
        # 裸内插 spec_name 在病理名下会嵌套子目录、与 report.json 等同族
        # 目录分裂（清理盲区），且恒读空、改道定向注入静默失效。
        directive_path = _vp_read_path(
            self._pm.project_root, spec_name, "scenario_reroute_directive.json"
        )
        if not directive_path.exists():
            return ""
        data = _load_json_lenient(directive_path)
        if data is None:
            return ""
        if not isinstance(data, dict):
            return ""
        counts = data.get("counts") or {}
        if not isinstance(counts, dict):
            counts = {}
        # 清单经 _str_id_list 归一（code-review item 461ea5a824be，与
        # _requeue_manifest_section 同族口径）：非 list 作废回空、滤 falsy，
        # null/空串场景 id 不再以字面 None/空段渲染进 judge 强制修复清单。
        requeue_ids = _str_id_list(data.get("failed_ids"))
        if not requeue_ids:
            return ""
        id_line = "、".join(requeue_ids)
        counts_txt = (
            "、".join(f"{k}={v}" for k, v in counts.items()) if counts else "全 test-defect"
        )
        # 申报落点 = judge 结果文件（与 _result_gate_section 同源计算；
        # code-review item 8fbab623b92d：旧实现字符串缺 f 前缀，占位符
        # 原样吐出，counts_txt/id_line 成死变量且 result_path 不在作用域）
        result_path = planner_result_path(
            self._pm.project_root, spec_name, "planner-judge"
        )
        return (
            f"\n\n## ⚠️ 场景缺陷改道（MANDATORY：按原地修复协议申报 scenario-repaired）\n"
            f"\n"
            f"- 框架已判定：上一轮失败清单全部为**场景文件缺陷**（classification "
            f"分布 {counts_txt}，product-bug=0），打回 implementer 修场景是错误路由，"
            f"**修场景是你的职责**（与出题同源知识 + 本轮执行证据）。\n"
            f"- **必须按文末「原地修复协议」直接修场景文件并在 {result_path} "
            f"申报 ``scenario-repaired``**；禁止申报 ``bug-found``（仅当你在修复过程"
            f"中发现真产品缺陷，选择器/场景与源码对证为产品 bug，才允许改判 "
            f"product-bug 并申报 bug-found）。\n"
            f"- 本上轮清单场景：{id_line}，修复前先核对场景文件现状，确认缺陷"
            f"根因后逐条修复（补自建夹具/seed、修正客观错误步骤与断言、补 "
            f"depends_on 串接）。\n"
            "- **修复已裁决场景（含跨轮写回场景）合法**：受冻结 diff 记账保护，"
            "无理由的移除才会被确定性补齐，有理由的修复/移除不会被回补，"
            "不视为冻结违规。\n"
            "- 修完逐场景以 checkpoint 写回 report.json（test-defect + evidence 写明"
            "「场景文件缺陷：<改了什么、为什么>」），最后申报 scenario-repaired。\n"
        )
