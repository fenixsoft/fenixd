"""core.dashboard.data.quality_gates — 质量门禁读侧合成（add-quality-gates-visibility）。

契约源：spec/changes/add-quality-gates-visibility/specs/quality-gates-progress/spec.md。

- 落盘面（run 内自查 3 项）：implementer 收尾检查渐进写 worktree 内
  ``.fenix/verify-progress/<spec>/quality-gates.json``（顶层 ``{"gates": {...},
  "updated_at": ...}``），run 结束随既有 verify-progress 目录拷回机制落主树。
- 读侧面（本模块）：把 run 内 3 项 + 框架守卫 2 项（result-artifact-gate 按 run
  终态、deliverable-guard 按 STATE 状态，读侧合成不落盘）+ ocr 异步车道产物
  ``code-review.json``（三态 + 指纹校验）合成为统一 6 道门禁状态列表。

fail-open 契约：任何缺失/损坏不抛异常、不产生 error 字段（与 parse_verify_progress
容错语义一致）；历史 spec / 缺数据项显示 unknown 或 pending，不阻塞任何消费方。
键名在本模块逐字固化（历史 impl-code-review-gate 键名漂移事故教训）。
"""

import json
import subprocess
import time
from pathlib import Path

# ── 契约常量（键名固化，禁止同义改写） ─────────────────────────────

# run 内自查 3 项——quality-gates.json 落盘契约的 gate-id 全集与顺序。
# code-review（ocr 代码审查）不在落盘契约之内：实现者 MUST NOT 写该键
# （写了也被读侧忽略），该门由 ocr 异步车道产物读侧合成。
RUN_GATE_IDS = ("full-suite", "frontend-build", "interaction-contract")

# 落盘 status 四值枚举
GATE_STATUSES = ("passed", "failed", "running", "skipped")

# 统一 6 道门禁的契约顺序（详情页勾选列表与进度条按此渲染）
GATE_ORDER = (
    "full-suite",
    "frontend-build",
    "code-review",
    "interaction-contract",
    "result-artifact-gate",
    "deliverable-guard",
)

# 固定中文文案（契约固化，前端不自行翻译）
GATE_DESCS = {
    "full-suite": "全量回归测试",
    "frontend-build": "前端构建与类型检查",
    "code-review": "ocr 代码审查与处置",
    "interaction-contract": "交互契约自查",
    "result-artifact-gate": "结果文件产物硬门",
    "deliverable-guard": "交付物守卫与格式复检",
}

# 交付物守卫 blocked 归因关键词（子串匹配词表；实现时若实际 blocked 归因
# 措辞超出词表，按实际文案扩充并同步测试注入样本）
DELIVERABLE_BLOCKED_KEYWORDS = ("交付物", "deliverable", "dispute", "格式复检")

# pending/unknown 兜底归因文案（fix-quality-gates-flat-form-and-explainability
# 2.1，契约源 spec/changes/fix-quality-gates-flat-form-and-explainability/
# specs/quality-gates-explainability/spec.md）：六道门合成后对 status 为
# pending/unknown 且 detail 为空串的门项填充固定归因文案，UI 不再出现无解释的
# 未勾选项。已有非空 detail 原样保留（不覆盖），status 与 done 计数不变；
# 文案经既有前端 detail 透传链（gateDetailText）渲染，前端零改动。
PENDING_FALLBACK_DETAIL = "该门未了结（run 在飞或自查结果未落盘）"
UNKNOWN_FALLBACK_DETAIL = "门禁记录缺失或损坏"

# ocr 车道总开关关闭归因文案（fix-quality-gates-ocr-disabled-na）：设置关闭
# （verify.impl_code_review，用户级+项目级合并）后车道不再启动、code-review.json
# 永不产生，此前合成 pending 落兜底文案「该门未了结」归因错误——关闭时合成
# skipped（计入 done，与 unavailable 同口径），detail 固定归因设置。键名入
# 文案（契约固化，禁止同义改写）。
_OCR_DISABLED_BY_SETTING_REASON = "已在设置中关闭收尾代码质量审查（verify.impl_code_review）"

# STATE 状态进入该集合 → 框架守卫 2 项（result-artifact-gate / deliverable-guard）
# 合成 passed（run 已过产物硬门进入 implemented 及之后状态）
_FRAMEWORK_PASSED_STATUSES = ("implemented", "testing", "verified", "done", "pushed")

# ocr 车道产物（与 quality-gates.json 同目录，车道写、本模块只读）
_LANE_PRODUCT_NAME = "code-review.json"
_GATES_FILE_NAME = "quality-gates.json"

# full-suite 门终态豁免（fix-quality-gates-terminal-blindspot 2.1）：
# spec 进入终态后 main 持续前进，框架回归产物指纹必然陈旧不可见，且
# add-impl-selfcheck-model-probe 3.1 后实现者默认不写 full-suite 自查键
# ——终态 SPEC 该门恒 pending 语义错误（回归跟踪责任已移交主树）。
# 终态集合与 _FRAMEWORK_PASSED_STATUSES 有意不同：implemented/testing 仍在
# 流水线内（可能修复轮、回归重跑），显示实时状态；verified 起进入收尾。
# 键名/文案固化惯例，禁止同义改写。
_TERMINAL_EXEMPT_STATUSES = ("verified", "done", "pushed")
_TERMINAL_EXEMPT_REASON = "SPEC 已终态，全量回归跟踪移交主树"

# code-review 门终态豁免（code-review item 4b33094abd96，与上方 full-suite 门
# 终态盲区同形态）：ocr 车道上线前完成、或车道产物被清理而开关为开的终态
# SPEC，车道产物不可见时本门恒 pending、永不计入 done。复用同一终态集合，
# 仅在产物不可见路径短路（产物仍可见的终态 SPEC 照常显示真实三态，不在
# 函数入口短路）；文案固化惯例，禁止同义改写。
_CODE_REVIEW_TERMINAL_EXEMPT_REASON = "历史 SPEC 无车道记录，代码审查跟踪移交主树"


# ── 展示文案 i18n 结构（quality-gates-i18n）────────────────────────────────
# 门禁的框架组装文案（门名 / 归因 / 计数 / 进展）经 /api/specs/<spec> 与 SSE
# 广播（watcher 无请求语境、载荷跨客户端共享）下发，无法在路由层按
# Accept-Language 改写——改为随 zh 文案一并下发「i18n 结构」，前端按自身界面
# 语言渲染（与项目简介/双语标题「双语下发 + 消费侧选档」同模式：SSE/缓存零
# 耦合、切语言即时生效）。zh 字符串仍由本模块按同一模板渲染（render_node），
# 既有落盘契约与测试钉死的文案零变化。
#
# 节点形态（JSON 可序列化）：
#   {"key": "<前端目录键>", "params": {<名>: <节点|str|int>}}   目录文案 + 参数
#   {"join": [<节点>...], "sep": "comma"|"enum"}                  渲染后拼接，丢弃空串
#   "<自由文本>"                                                  落盘归因原文，不翻译
# 前端目录（src/locales/{zh-CN,en-US}.ts）登记同名键；zh 文案与本模块
# ZH_TEXT 逐字相等、后端可发键 ⊆ 前端目录键集，由 tests/test_quality_gates_i18n.py
# 双源同步守卫钉死。
_K_DESC_PREFIX = "projects.qualityGates.gate."
_K_SEP_COMMA = "common.sep.comma"
_K_SEP_ENUM = "common.sep.enum"
_K_DETAIL = "projects.qualityGates.detail."
_K_CURRENT = "projects.qualityGates.current."

# 固定文案键 → zh（值即上方契约常量，单一来源）
ZH_TEXT = {
    **{_K_DESC_PREFIX + gid: text for gid, text in GATE_DESCS.items()},
    _K_DETAIL + "pending": PENDING_FALLBACK_DETAIL,
    _K_DETAIL + "unknown": UNKNOWN_FALLBACK_DETAIL,
    _K_DETAIL + "ocrDisabled": _OCR_DISABLED_BY_SETTING_REASON,
    _K_DETAIL + "terminalExempt": _TERMINAL_EXEMPT_REASON,
    _K_DETAIL + "codeReviewTerminalExempt": _CODE_REVIEW_TERMINAL_EXEMPT_REASON,
    _K_DETAIL + "ocrRunning": "ocr 并行审查进行中",
    _K_DETAIL + "ocrUnavailable": "ocr 审查环境不可用",
    _K_DETAIL + "resultGatePassed": "实现 run 已过结果文件产物硬门",
    _K_DETAIL + "resultGateBlocked": "实现 run 被产物硬门打回",
    _K_DETAIL + "implRunning": "实现 run 在飞，收尾门禁未了结",
    _K_DETAIL + "deliverablePassed": "交付物声明对账与格式复检已过",
    _K_DETAIL + "blockedOther": "SPEC blocked（非交付物归因）",
    _K_DETAIL + "regressionProduct": "框架侧回归产物 .fenix/regression/last-run.json（分支指纹匹配）",
    _K_DETAIL + "reviewDone": "审查完成",
    # 带参模板（str.format 占位，与前端 ICU 简单插值同名）
    _K_DETAIL + "counts": "通过 {passed}，失败 {failed}",
    _K_DETAIL + "countsWithReason": "{counts}（{reason}）",
    _K_DETAIL + "reviewDoneWith": "审查完成：{parts}",
    _K_DETAIL + "findings": "发现 {count} 条",
    _K_DETAIL + "dispositions": "处置 {count} 条",
    _K_CURRENT + "running": "{desc}：进行中",
    _K_CURRENT + "failed": "{desc}：未通过{extra}",
    _K_CURRENT + "failedExtra": "（{detail}）",
    _K_SEP_COMMA: "，",
    _K_SEP_ENUM: "、",
}

# 后端可发的目录键全集（同步守卫测试据此断言 ⊆ 前端目录）
I18N_KEYS = frozenset(ZH_TEXT)


def _nk(key: str, **params) -> dict:
    """目录文案节点：params 为空时只携 key。"""
    node = {"key": key}
    if params:
        node["params"] = params
    return node


def _njoin(parts: list, sep: str = "comma") -> dict:
    """拼接节点：sep ∈ comma（zh「，」/ en ", "）| enum（zh「、」/ en ", "）。"""
    return {"join": parts, "sep": sep}


def render_node(node, texts: dict | None = None) -> str:
    """i18n 结构 → zh 文案（texts 缺省取 ZH_TEXT；join 丢弃渲染后空串的子节点）。

    未知键是编程错误（同步守卫测试锁定键集），不做容错——宁可测试红也不
    静默透出键名。
    """
    texts = ZH_TEXT if texts is None else texts
    if isinstance(node, dict):
        if "join" in node:
            sep = texts[_K_SEP_COMMA if node.get("sep") == "comma" else _K_SEP_ENUM]
            rendered = (render_node(p, texts) for p in node["join"])
            return sep.join(part for part in rendered if part)
        template = texts[node["key"]]
        params = {k: render_node(v, texts) for k, v in (node.get("params") or {}).items()}
        return template.format(**params) if params else template
    return str(node)


def _int_or_none(v):
    """宽松整数读值：bool 不算 int（防 True 计数）。"""
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _counts_node(p, f):
    """「通过 X，失败 Y」计数节点：None→'?' 兜底，p/f 皆缺返回空串（无节点）。

    run 自查源与框架产物源共用同一节点（契约固化，禁止单侧改写致同一门跨
    数据源口径漂移）。
    """
    if p is None and f is None:
        return ""
    return _nk(
        _K_DETAIL + "counts",
        passed=p if p is not None else "?",
        failed=f if f is not None else "?",
    )


def _format_pass_fail_counts(p, f) -> str:
    """「通过 X，失败 Y」计数文案（_counts_node 的 zh 渲染；兼容既有调用面）。"""
    return render_node(_counts_node(p, f))


# ── 双位置候选读取（worktree 优先、主树兜底） ───────────────────────


def _verify_progress_candidates(project_root, spec_name, spec_status: str, filename: str) -> list:
    """按读取策略返回候选路径（implementing 且 worktree 存在时 worktree 优先）。

    「优先」含回退分支：worktree 内无该文件时回退读主树版本（fast-track 等
    持主树 verify-progress 写授权的车道可能直落主树），双位置兜底才不致
    implementing 态漏读。复用 tasks.py 的 worktree 优先先例（D8：经门面解析）。
    """
    # 防穿越（code-review item b6159c3f747b）：spec_name 拼进
    # .fenix/verify-progress/<spec_name>/<file>（下方 worktree 与主树两处）前先过
    # kebab-case 白名单——spec_name 经 spec_summary 链来自可手工编辑的 STATE.md
    # 小节名，本模块此前无路径成分校验，含 ``..``/分隔符的小节名会使探测落到
    # 项目目录之外（固定文件名存在性与门禁状态外泄）。非法名返回空候选，经
    # _read_json_candidate 按既有「无记录」fail-open 口径（exists=False）处理，
    # 不抛异常；与读侧 resolve_spec_dir / 写侧 validated_spec_name（item
    # 8d9727c5ef7a）同源防线。
    import core.dashboard.data as _facade

    if _facade.validated_spec_name(spec_name) is None:
        return []
    cands = []
    # [fenix-ignore:f8c475fabe9d] 输入已由 parse_quality_gates 读取入口 strip
    # 归一化（937e5d93817b），脏空白不会漏掉 worktree 优先候选，精确比较不构成状态分歧。
    if spec_status == "implementing":
        wt = _facade.find_implementer_worktree(project_root, spec_name)
        if wt:
            cands.append(
                Path(wt) / ".fenix" / "verify-progress" / spec_name / filename
            )
    cands.append(
        Path(project_root) / ".fenix" / "verify-progress" / spec_name / filename
    )
    return cands


def _read_json_candidate(candidates: list) -> tuple:
    """读首个存在的候选文件，返回 (数据|None, exists)。

    exists = 文件是否可见（损坏文件同样可见——UI 据此区分「无记录」与「有但坏」）；
    读取/解析失败 data=None，不抛异常。
    """
    for p in candidates:
        try:
            if not p.is_file():
                continue
        except OSError:
            continue
        try:
            return json.loads(p.read_text(encoding="utf-8")), True
        except (OSError, ValueError, UnicodeDecodeError, RecursionError):
            # RecursionError 非 ValueError 子类：极深嵌套（上万层）的损坏
            # JSON 会使 loads 递归爆栈直穿本兜底，违背 docstring「读取/解析
            # 失败 data=None，不抛异常」的 fail-open 口径（对齐
            # core/config.py _load_optional_yaml 先例，item 5721eb0286f2 /
            # 40b623c7090b 同源），同按「解析失败」降级返回 (None, True)。
            return None, True
    return None, False


# ── ocr 车道产物指纹 ───────────────────────────────────────────────


def current_lane_fingerprint(project_root, entry=None) -> "dict | None":
    """当前 spec 的 ``(branch, merge_base, head_commit)`` 三元组指纹。

    branch 取 STATE 条目的 branch 字段；head_commit 为该分支当前指向；
    merge_base 相对主基线分支（main，回退 master）。任一环节不可计算
    （无 branch / 非 git 仓库 / 分支不存在）返回 None——读侧跳过指纹校验
    （fail-open），MUST NOT 因指纹能力缺失隐藏真实产物。

    基线回退口径与 core.regression.current_repo_fingerprint（full-suite 门与
    回归快照的指纹采集器）不同：后者只对 main 求 merge-base、无 master 回退
    （其 docstring：无 main 分支的仓库置空串）。两套生产者字段同名但基线面
    不同——仅 master 的仓库里 lane 指纹有 merge_base 而 full-suite 指纹恒空串。
    各生产者只与同源快照自比较；两指纹**禁止跨源比较**（如 result_gate 对账
    两指纹会在非 main 基线仓库失配）。共享 helper 收拢需改 regression.py，
    code-review item b93bad8d236e 本轮未做，以本注记单侧标注该约束。
    """
    branch = str((entry or {}).get("branch") or "").strip()
    # 拦截形如选项的取值（code-review item a2dd5c66d44f）：branch 源自可手工
    # 编辑的 STATE 条目，以 - 开头会被 git 当 flag 解析（ref 命名规则本就
    # 禁止 - 开头，拦截零误伤）→ 与无 branch 同路 fail-open 返回 None
    if not branch or branch.startswith("-"):
        return None

    def _git(*args) -> str:
        try:
            # errors="replace"（code-review item ed5653c45147）：对齐
            # regression.py current_repo_fingerprint，不依赖 except ValueError
            # 恰好兜住 UnicodeDecodeError 的隐式巧合
            out = subprocess.run(
                ["git", "-C", str(project_root), *args],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=15,
            )
        except (OSError, subprocess.TimeoutExpired, ValueError):
            return ""
        return out.stdout.strip() if out.returncode == 0 else ""

    head = _git("rev-parse", "--verify", branch)
    if not head:
        return None
    merge_base = ""
    for base_ref in ("main", "master"):
        merge_base = _git("merge-base", branch, base_ref)
        if merge_base:
            break
    return {"branch": branch, "merge_base": merge_base, "head_commit": head}


def _lane_fingerprint_ok(product: dict, expected) -> bool:
    """产物指纹是否可采信。

    - 当前指纹不可计算（expected None）→ fail-open 采信；
    - 产物缺 branch/head_commit（未绑定指纹的产物）→ 不采信（车道契约保证
      指纹在场，缺失即形态异常）；
    - 指纹与当前不符（修复轮 head 前移等）→ 不采信 stale 报告。

    指纹字段形态兼容（add-timeline-ocr-lane-visibility 修复轮）：真实车道
    产物（run_impl_ocr 写侧）把指纹嵌套在 ``fingerprint`` 子对象，历史
    手工/测试产物平铺在顶层——嵌套形态此前被误判「未绑定指纹」恒不采信，
    completed 产物永远回落 pending，翻转回落语义在真实产物下不可达。

    merge-back 豁免（fix-quality-gates-terminal-blindspot 1.1）：当前指纹
    ``merge_base == head_commit``（均非空）即分支尖已是主基线祖先 = 分支已
    完整合入——merge-back 后 ``git merge-base <branch> main`` 构造性前移到
    分支尖自身，与产物记录的评审基线（merge-back 前的 merge-base）必然不
    等，此前被判 stale 致已 completed 审查恒 pending（结构性必现：任何成功
    push 的 spec 该门恒 pending）。此形态下产物 merge_base 是历史事实而非
    陈旧，跳过该项比对；豁免不覆盖 branch/head_commit（修复轮 head 前移的
    重审拒采信语义不变），分支未合入路径逐字节不变。
    """
    if not isinstance(expected, dict):
        return True
    fp = product.get("fingerprint")
    src = fp if isinstance(fp, dict) else product
    p_branch = str(src.get("branch") or "").strip()
    p_head = str(src.get("head_commit") or "").strip()
    if not p_branch or not p_head:
        return False
    if p_branch != expected.get("branch") or p_head != expected.get("head_commit"):
        return False
    cur_mb = str(expected.get("merge_base") or "").strip()
    cur_head = str(expected.get("head_commit") or "").strip()
    if cur_mb and cur_head and cur_mb == cur_head:
        return True  # merge-back 豁免：仅跳过 merge_base 比对，branch/head 已全等
    p_mb = str(src.get("merge_base") or "").strip()
    if expected.get("merge_base") and p_mb and p_mb != expected["merge_base"]:
        return False
    return True


# 指纹缓存共用常量（code-review item f38f2ec2ae9b 自下方 full-suite 缓存小节
# 上移，让「共用」关系在文本顺序上先于两处首次使用点）：ocr 车道指纹缓存
# （_LANE_FINGERPRINT_CACHE）与 full-suite 仓库指纹缓存（_FINGERPRINT_CACHE）
# 共用同一 TTL/容量口径。
_FINGERPRINT_CACHE_TTL_SECONDS = 5.0
_FINGERPRINT_CACHE_MAX = 64


# ocr 车道指纹短 TTL 缓存（code-review item f3efcd5eff76）：current_lane_fingerprint
# 每次调用 1 次 rev-parse + 至多 2 次 merge-base 子进程（各 15s 超时），而
# _load_lane_product 在 parse_quality_gates 内对每个 spec 各调一次——与下方
# full-suite 指纹（_FINGERPRINT_CACHE，共用其 TTL/容量常量）同型热路径，同款
# 模块级 memo：TTL 内 head 移动的门禁可见性延迟至多一个 TTL（同一既有假设）。
# 公共 current_lane_fingerprint 本身保持无缓存：测试与外部直接调用依赖
# 「merge 后重取即新值」语义（mergeback 用例同参重取断言）。
_LANE_FINGERPRINT_CACHE: dict = {}


def _cached_lane_fingerprint(project_root, entry):
    """``current_lane_fingerprint`` 的短 TTL memo，键 (project_root, branch)。"""
    branch = str((entry or {}).get("branch") or "").strip()
    if not branch:
        # 空 branch 原函数短路返回 None（不拉子进程），透传不占缓存
        return current_lane_fingerprint(project_root, entry)
    key = (str(project_root), branch)
    now = time.monotonic()
    hit = _LANE_FINGERPRINT_CACHE.get(key)
    if hit is not None and now - hit[0] < _FINGERPRINT_CACHE_TTL_SECONDS:
        return hit[1]
    fp = current_lane_fingerprint(project_root, entry)
    # code-review item b6ee9c373f2c：超限改为逐出最早写入条目（dict 保序
    # FIFO），不再整体 clear()——对齐 runs.py _RUN_META_CACHE 同款演进
    # （item 150aeb1f50c4）：长驻 daemon 下触及上限全清会让下一轮对全部
    # 带 branch 的 spec 现算（rev-parse + merge-base 子进程），轮询热路径
    # 周期性重算刺峰；`>=` 判定使缓存稳态收敛于 _FINGERPRINT_CACHE_MAX 条
    if len(_LANE_FINGERPRINT_CACHE) >= _FINGERPRINT_CACHE_MAX:
        # code-review item da411411c317：next(iter(...)) 是对共享模块级 dict 的
        # 活迭代，与 ThreadingHTTPServer 并发请求线程同刻插入新键（触发扩容）
        # 相撞时可抛 RuntimeError——无捕获会沿 _load_lane_product/
        # parse_quality_gates 穿透模块头 fail-open 契约，使整次 /api/specs
        # 门禁合成失败而非单门降级。冲突时跳过本轮逐出（缓存暂超上限一条，
        # 下轮收敛），与下方 full-suite 仓库指纹缓存同改。
        try:
            _LANE_FINGERPRINT_CACHE.pop(next(iter(_LANE_FINGERPRINT_CACHE)), None)
        except RuntimeError:
            pass
    _LANE_FINGERPRINT_CACHE[key] = (now, fp)
    return fp


def _load_lane_product(project_root, spec_name, spec_status: str, entry: dict):
    """读 ocr 车道产物（worktree 优先、主树兜底 + 指纹校验）。

    返回可采信的产物 dict；不可见 / 损坏 / 指纹陈旧一律 None（按不可见处理）。
    """
    data, exists = _read_json_candidate(
        _verify_progress_candidates(project_root, spec_name, spec_status, _LANE_PRODUCT_NAME)
    )
    if not exists or not isinstance(data, dict):
        return None
    if not _lane_fingerprint_ok(data, _cached_lane_fingerprint(project_root, entry)):
        return None
    return data


# ── 分门合成 ───────────────────────────────────────────────────────


def _run_gate_detail(raw: dict, gid: str) -> tuple:
    """run 内项的辅助文案：full-suite 附计数，其余取 reason/detail。

    返回 ``(zh 文案, i18n 节点|None)``——reason 是落盘的自由文本（实现者自拟
    归因，产物语言归 agent），不做结构化（节点 None，前端原样透传）；仅
    full-suite 的计数/「计数（reason）」包裹是框架模板，携节点。
    """
    reason = str(raw.get("reason") or raw.get("detail") or "").strip()
    if gid == "full-suite":
        p, f = _int_or_none(raw.get("passed")), _int_or_none(raw.get("failed"))
        counts = _counts_node(p, f)
        if counts:
            if reason:
                node = _nk(_K_DETAIL + "countsWithReason", counts=counts, reason=reason)
            else:
                node = counts
            return render_node(node), node
    return reason, None


def _run_gate_status(raw, gid: str, source_ok: bool = True) -> tuple:
    """run 内 3 项单门状态：契约外键忽略由调用方保证，此处只判单门。

    source_ok=False（文件缺失/损坏，落盘数据源整体不可读）→ unknown；
    文件可读但该 gate-id 未写入（渐进落盘中间态）→ pending。
    返回 ``(status, zh 文案, i18n 节点|None)``。
    """
    if not source_ok:
        return ("unknown", "", None)
    if raw is None:
        return ("pending", "", None)
    if not isinstance(raw, dict):
        return ("unknown", "", None)
    status = raw.get("status")
    if status not in GATE_STATUSES:
        # 枚举外 status（同义改写/笔误）→ unknown 容错渲染，不崩
        return ("unknown", "", None)
    detail, node = _run_gate_detail(raw, gid)
    if status == "skipped" and not detail:
        # 契约：skipped MUST 附非空 reason；缺 reason 按 unknown 容错
        return ("unknown", "", None)
    return (status, detail, node)


def _ocr_lane_inflight(runs: list) -> bool:
    """ocr 车道在飞判据（add-timeline-ocr-lane-visibility 任务 1.3）。

    runs（get_runs 产物）中存在 run_id 前缀 ``impl-ocr-`` 且无终态事件的
    run 即在飞：车道 jsonl 启动写 ``start``、收尾写 ``result``/``error``，
    无终态即 in-flight——与既有 no-terminal→running 判定同约定（读侧合成
    status 为 running/empty；stale 是 mtime 兜底的断尾弃置，非真实在飞，
    不计）。runs 缺省（None）不判在飞（fail-open 落回产物状态）。
    """
    for r in runs or []:
        if not isinstance(r, dict):
            continue
        rid = str(r.get("run_id") or "")
        if rid.startswith("impl-ocr-") and r.get("status") in ("running", "empty"):
            return True
    return False


# 车道总开关读侧缓存（fix-quality-gates-ocr-disabled-na）：parse_quality_gates
# 热路径（每 spec 每次刷新各一次），resolve_config 是 O(YAML)——经
# summary._cached_config_value 公共流程（（用户级+项目级）config.yaml 双签名
# 键，写后自然失效），parse 只取 verify.impl_code_review 一个 bool。
_OCR_SWITCH_CACHE: dict = {}
_OCR_SWITCH_CACHE_MAX = 64


def _impl_ocr_enabled_cached(project_root) -> bool:
    """``verify.impl_code_review`` 有效开关（D8 经门面引用公共缓存流程）。"""
    import core.dashboard.data as _facade
    from core.config import ConfigLoader

    # 公开访问面（code-review item 20ad589a3bc4）：不跨组消费下划线私有名
    return _facade.cached_config_value(
        project_root, _OCR_SWITCH_CACHE, _OCR_SWITCH_CACHE_MAX,
        ConfigLoader.get_impl_code_review_enabled)


# 框架侧回归产物（.fenix/regression/last-run.json）status → 门状态映射
# （add-impl-selfcheck-model-probe 3.2）。映射外状态（parse_error 等）视为
# 本源异常 → fail-open 逐级回落，MUST NOT 硬译成 unknown。
_FULL_SUITE_PRODUCT_STATUS = {
    "passed": "passed",
    "failed": "failed",
    "timeout": "failed",
    "skipped": "skipped",
    "running": "running",
}


# 仓库指纹短 TTL 缓存（code-review item f10216997ee3）：current_repo_fingerprint
# 每次调用最多拉起 3 个 git 子进程（各 10s 超时），而 parse_quality_gates 在一次
# /api/specs 刷新内对每个 spec 各合成一次门禁（spec_detail 每请求两次 + SSE 重
# 推）——无缓存时热读路径每次请求拉起数十个 git 子进程。与 runs.py 的
# _RUN_META_CACHE 同款模块级 memo：TTL 内同 project_root 复用一次采集，代价是
# HEAD 恰在移动的边界场景下门禁可见性延迟至多一个 TTL（指纹新鲜度本就按
# 「刷新窗口内一致」语义消费）。
# TTL/容量常量见上方「指纹缓存共用常量」小节（与 ocr 车道指纹缓存共用，
# code-review item f38f2ec2ae9b）。
_FINGERPRINT_CACHE: dict = {}


def _cached_repo_fingerprint(project_root):
    """``current_repo_fingerprint`` 的短 TTL memo（见上方缓存说明）。"""
    key = str(project_root)
    now = time.monotonic()
    hit = _FINGERPRINT_CACHE.get(key)
    if hit is not None and now - hit[0] < _FINGERPRINT_CACHE_TTL_SECONDS:
        return hit[1]
    import core.regression as _reg

    fp = _reg.current_repo_fingerprint(project_root)
    # code-review item b6ee9c373f2c：同上方车道指纹缓存，超限 FIFO 逐出最早
    # 写入条目（对齐 runs.py:602-603 _RUN_META_CACHE 先例），不再整体 clear()。
    if len(_FINGERPRINT_CACHE) >= _FINGERPRINT_CACHE_MAX:
        # code-review item da411411c317：同上方车道指纹缓存，逐出段的活迭代
        # 与并发插入（扩容）相撞可抛 RuntimeError 穿透 fail-open 契约——
        # 冲突时跳过本轮逐出（缓存暂超上限一条，下轮收敛）。
        try:
            _FINGERPRINT_CACHE.pop(next(iter(_FINGERPRINT_CACHE)), None)
        except RuntimeError:
            pass
    _FINGERPRINT_CACHE[key] = (now, fp)
    return fp


def _full_suite_product_status(project_root) -> tuple:
    """full-suite 门的框架侧产物源：``.fenix/regression/last-run.json``。

    可见性按分支指纹校验（add-impl-selfcheck-model-probe 3.2）：快照带
    ``repo_fingerprint`` 且与当前仓库指纹 (branch, merge_base, head_commit)
    完全一致才可见——存量快照无指纹字段或指纹陈旧（HEAD / merge-base 已
    移动，产物对应旧代码）按不可见。产物缺失 / 损坏 / 当前指纹采集失败 /
    状态映射外 → ``(None, "")`` 表示本源不可用，调用方 fail-open 逐级回落。
    """
    import core.regression as _reg

    # read_result 只捕 JSONDecodeError/OSError（regression.py:366），快照含
    # 无效 UTF-8 时 read_text 抛 UnicodeDecodeError 穿透（regression.py
    # :312-315 同源实证）——在此原地降级返回 (None, "")，兑现本模块
    # fail-open 契约（code-review item 55b059d3c256），走既有逐级回落。
    try:
        data = _reg.read_result(project_root)
    except Exception:  # noqa: BLE001 —— fail-open：快照不可读降级 (None, "")，动机见上方注释
        return None, "", None
    # 定向子集快照不可见（add-regression-issues-rerun 4.1，D6）：快照为
    # dict 且 run_scope == "issues" → 按本源不可见返回 (None, "")——否则
    # 「子集 passed」会把 full-suite 门洗成 passed（与空场景白洗通道同类
    # 洞）。判定置于 status 白名单之前（子集快照无论什么状态都不采信）；
    # 本源不可见沿用既有 fail-open 逐级回落（回落 run 自查值），MUST NOT
    # 抛异常。
    if isinstance(data, dict) and data.get("run_scope") == "issues":
        return None, "", None
    status_raw = data.get("status") if isinstance(data, dict) else None
    if status_raw not in _FULL_SUITE_PRODUCT_STATUS:
        # never_run / parse_error / 状态映射外 → 本源不可用（成员判定直接
        # 对映射做——白名单字面量与键集双写会漂移，code-review item 75e44244301c）
        return None, "", None
    stamp = data.get("repo_fingerprint")
    if not isinstance(stamp, dict):
        return None, "", None  # 存量快照无指纹字段 → 不可见（按 3.2 契约）
    current = _cached_repo_fingerprint(project_root)
    if current is None:
        return None, "", None  # 当前指纹采集失败 → 新鲜度不可验证 → 不可见
    if (stamp.get("branch"), stamp.get("merge_base"), stamp.get("head_commit")) != (
            current.get("branch"), current.get("merge_base"),
            current.get("head_commit")):
        return None, "", None  # 指纹陈旧：产物对应旧 HEAD / merge-base
    status = _FULL_SUITE_PRODUCT_STATUS[status_raw]
    # 节点形态：来源文案 + 计数节点 + （skipped 时）回归模块写的 reason 自由文本，
    # 以「，」拼接；zh 渲染与改造前逐字一致
    parts = [_nk(_K_DETAIL + "regressionProduct")]
    counts = _counts_node(
        _int_or_none(data.get("passed")), _int_or_none(data.get("failed"))
    )
    if counts:
        parts.append(counts)
    if status_raw == "skipped":
        reason = str(data.get("reason") or "").strip()
        if reason:
            parts.append(reason)
    node = _njoin(parts, "comma")
    return status, render_node(node), node


def _full_suite_status(
    project_root, raw, source_ok: bool = True, spec_status: str = ""
) -> tuple:
    """full-suite 单门合成，数据源优先级：终态豁免 > 框架产物 > run 自查值 > 既有回落。

    fix-quality-gates-terminal-blindspot 2.1：spec status ∈ 终态集合时短路
    返回 skipped（固定文案，计入 done）——终态显示语义确定性，优先级高于
    框架产物源，不随后续 main 推进/回归重跑摆动；非终态数据源优先级与
    逐字节行为不变。

    add-impl-selfcheck-model-probe 3.2：全量回归由验证链执行后，run 内默认
    不写 full-suite 键（3.1 降级措辞）——读侧以框架侧回归产物为首选数据源
    （分支指纹校验新鲜度，结论不一致取产物）；产物不可见时回落 run 内自查
    值（``_run_gate_status`` 既有语义逐字节不变：文件可读键缺 → pending，
    文件整体缺失/损坏 → unknown 既有语义，键名全集与状态枚举零变化）。
    产物侧的缺失/损坏/存量无指纹/指纹陈旧/状态映射外均 fail-open 逐级回落，
    不向落盘面注入新的失败终态。
    """
    if str(spec_status or "").strip() in _TERMINAL_EXEMPT_STATUSES:
        return ("skipped", _TERMINAL_EXEMPT_REASON, _nk(_K_DETAIL + "terminalExempt"))
    status, detail, node = _full_suite_product_status(project_root)
    if status is not None:
        return status, detail, node
    return _run_gate_status(raw, "full-suite", source_ok=source_ok)


def _code_review_status(
    project_root, spec_name, spec_status: str, entry: dict, runs: list | None = None
) -> tuple:
    """ocr 门：按 ocr 异步车道产物三态合成（与车道降级不阻塞语义一致）。

    车道总开关关闭（verify.impl_code_review，fix-quality-gates-ocr-disabled-na）
    → skipped（detail 归因设置，计入 done——设置性不适用而非未了结），优先级
    最高：关闭后车道不再启动、产物不再产生，在飞判据与三态合成整体跳过。
    车道在飞（活跃 impl-ocr run 无终态事件）/产物 running → running；
    completed → passed（detail 附 findings 与处置计数摘要）；unavailable →
    skipped（detail 附 reason，计入 done——已了结而非未做）；产物不可见
    （含损坏/指纹陈旧）→ pending，唯终态 SPEC 豁免为 skipped（固定文案，
    计入 done——车道上线前完成/产物被清理的历史 SPEC 不再恒 pending，
    code-review item 4b33094abd96）。在飞判据优先于磁盘产物状态（重审轮
    head 前移后上一轮产物指纹陈旧，本就不可采信），也优先于终态豁免。
    """
    if not _impl_ocr_enabled_cached(project_root):
        return ("skipped", _OCR_DISABLED_BY_SETTING_REASON, _nk(_K_DETAIL + "ocrDisabled"))
    if _ocr_lane_inflight(runs):
        return ("running", ZH_TEXT[_K_DETAIL + "ocrRunning"], _nk(_K_DETAIL + "ocrRunning"))
    product = _load_lane_product(project_root, spec_name, spec_status, entry)
    if product is None:
        # 终态豁免（code-review item 4b33094abd96）：与 full-suite 门
        # _TERMINAL_EXEMPT_STATUSES 短路同形态——终态 SPEC 车道产物不可见
        # （车道上线前完成/产物被清理）→ 合成 skipped 计入 done，不再恒
        # pending；在飞判据与产物可见路径不参与豁免，真实三态优先。
        if str(spec_status or "").strip() in _TERMINAL_EXEMPT_STATUSES:
            return (
                "skipped",
                _CODE_REVIEW_TERMINAL_EXEMPT_REASON,
                _nk(_K_DETAIL + "codeReviewTerminalExempt"),
            )
        return ("pending", "", None)
    status = product.get("status")
    if status == "running":
        return ("running", ZH_TEXT[_K_DETAIL + "ocrRunning"], _nk(_K_DETAIL + "ocrRunning"))
    if status == "completed":
        findings = product.get("findings")
        dispositions = product.get("dispositions")
        parts = []
        if isinstance(findings, list):
            parts.append(_nk(_K_DETAIL + "findings", count=len(findings)))
        if isinstance(dispositions, list):
            parts.append(_nk(_K_DETAIL + "dispositions", count=len(dispositions)))
        if parts:
            node = _nk(_K_DETAIL + "reviewDoneWith", parts=_njoin(parts, "enum"))
        else:
            node = _nk(_K_DETAIL + "reviewDone")
        return ("passed", render_node(node), node)
    if status == "unavailable":
        reason = str(product.get("reason") or "").strip()
        # reason 为车道产物写的自由文本（ocr 环境探测原文），有则原样透传
        if reason:
            return ("skipped", reason, None)
        return ("skipped", ZH_TEXT[_K_DETAIL + "ocrUnavailable"], _nk(_K_DETAIL + "ocrUnavailable"))
    # 白名单外 status → unknown 容错
    return ("unknown", "", None)


def _latest_impl_run(runs: list):
    """最新 impl run（get_runs 已按 mtime 降序；fast-track 同为 implementer 前缀）。"""
    for r in runs or []:
        if isinstance(r, dict) and r.get("agent_type") == "implementer":
            return r
    return None


def _gate_blocked_reason(project_root, run_id: str) -> str:
    """gate-blocked 终态事件的截断归因原文（写侧已截断，读侧原样透出）。"""
    try:
        import core.dashboard.data as _facade

        # runs 组公开访问面（runs.py resolve_run_file/read_run_lines 单源绑定），
        # 不跨组消费下划线私有名（code-review item 8a5f26099241）
        path = _facade.resolve_run_file(project_root, run_id)
        lines = _facade.read_run_lines(path, max_lines=5)
    except Exception:  # noqa: BLE001 —— fail-open：读不到归因留空
        return ""
    for e in reversed(lines or []):
        if isinstance(e, dict) and e.get("type") == "gate-blocked":
            return str(e.get("error") or e.get("reason") or "").strip()
    return ""


def _result_artifact_gate_status(entry: dict, runs: list, project_root) -> tuple:
    """结果文件产物硬门：权威判定在 run 终态（读侧合成，不落盘）。"""
    # 与 _full_suite_status/_code_review_status 的终态豁免同口径（code-review
    # item a72c9af7f459）：STATE 条目可手工编辑，status 带空白或为 None 时
    # 先归一化再做集合成员/等值比较，六道门对同一脏数据不出现状态分歧。
    st = str(entry.get("status") or "").strip()
    if st in _FRAMEWORK_PASSED_STATUSES:
        return ("passed", ZH_TEXT[_K_DETAIL + "resultGatePassed"], _nk(_K_DETAIL + "resultGatePassed"))
    impl_run = _latest_impl_run(runs)
    if impl_run is not None and impl_run.get("status") == "gate-blocked":
        reason = _gate_blocked_reason(project_root, str(impl_run.get("run_id") or ""))
        # gate-blocked 归因是结果硬门写侧的截断原文（自由文本），有则原样透传
        if reason:
            return ("failed", reason, None)
        return ("failed", ZH_TEXT[_K_DETAIL + "resultGateBlocked"], _nk(_K_DETAIL + "resultGateBlocked"))
    if st == "implementing":
        return ("pending", ZH_TEXT[_K_DETAIL + "implRunning"], _nk(_K_DETAIL + "implRunning"))
    return ("unknown", "", None)


def _deliverable_guard_status(entry: dict) -> tuple:
    """交付物守卫与格式复检：权威判定在 STATE 状态（读侧合成，不落盘）。"""
    # 与 _result_artifact_gate_status 同口径（code-review item a72c9af7f459）：
    # 归一化后再比较，status 为 None 或带空白时不漏判 _FRAMEWORK_PASSED_STATUSES。
    st = str(entry.get("status") or "").strip()
    if st in _FRAMEWORK_PASSED_STATUSES:
        return ("passed", ZH_TEXT[_K_DETAIL + "deliverablePassed"], _nk(_K_DETAIL + "deliverablePassed"))
    if st == "blocked":
        err = str(entry.get("error") or "").strip()
        if err and any(k in err for k in DELIVERABLE_BLOCKED_KEYWORDS):
            # STATE error 为派发侧写的归因原文（自由文本），原样透传
            return ("failed", err, None)
        # blocked 但归因未命中交付物词表（预算/env 等）→ 非本门失败，pending
        return ("pending", ZH_TEXT[_K_DETAIL + "blockedOther"], _nk(_K_DETAIL + "blockedOther"))
    if st == "implementing":
        return ("pending", ZH_TEXT[_K_DETAIL + "implRunning"], _nk(_K_DETAIL + "implRunning"))
    return ("unknown", "", None)


def _adopt_flat_form(file_data: dict) -> dict:
    """平铺形态容错判定（fix-quality-gates-flat-form-and-explainability 1.1，
    契约源 specs/quality-gates-form-tolerance/spec.md）。

    落盘契约的合法形态仍是嵌套 ``{"gates": {...}}``；历史事故中实现者把门
    条目直接平铺在顶层（漏了包裹层），读侧取 ``gates`` 落空后把已通过的门
    全部判 pending（结论丢失）。本函数仅在 ``gates`` 键缺失或非 dict 时由
    parse_quality_gates 调用，判定规则：

    - 候选门集 = 顶层所有「值为 dict 且 ``status`` ∈ GATE_STATUSES」的键
      （字符串型元数据键如 ``updated_at`` 非 dict，天然忽略）；
    - 候选门集非空，且顶层不存在「值为 dict 但 status 枚举外或缺 status」
      的键 → 采信，候选门集即 file_gates；
    - 存在任一枚举外 dict 值，或候选集为空 → 返回空 dict 不采信（宁可维持
      既有 pending/unknown 语义，不误读半个文件）。

    采信产物直接作为 file_gates 进入既有下游（契约外 gate-id 忽略、
    ``_run_gate_status`` 单门判定、full-suite 双源优先级），与嵌套路径
    逐字节一致。平铺为读侧兼容而非合法写法——写侧偏离契约的事实由
    result_gate 宽松对账告警（quality-gates-form-drift）让人工可见，
    落盘契约文本不变。
    """
    candidates = {}
    for key, value in file_data.items():
        if not isinstance(value, dict):
            continue  # 字符串型元数据键（updated_at 等）忽略
        if value.get("status") not in GATE_STATUSES:
            return {}  # status 枚举外或缺 status 的 dict 值 → 整体不采信
        candidates[key] = value
    return candidates


def _gates_current(items: list) -> tuple:
    """当前进展文案：running 优先，其次 failed 归因；全了结为空串。

    返回 ``(zh 文案, i18n 节点|None)``：进展文案全由框架模板组装（门名经
    desc_key 节点、failed 的 detail 原文作参数透传），恒携节点。
    """
    for it in items:
        if it["status"] == "running":
            node = _nk(_K_CURRENT + "running", desc=_nk(it["desc_key"]))
            return render_node(node), node
    for it in items:
        if it["status"] == "failed":
            extra = _nk(_K_CURRENT + "failedExtra", detail=it["detail"]) if it["detail"] else ""
            node = _nk(_K_CURRENT + "failed", desc=_nk(it["desc_key"]), extra=extra)
            return render_node(node), node
    return "", None


def parse_quality_gates(project_root, spec_name: str, entry=None, runs=None) -> dict:
    """门禁状态解析合成（fail-open）：输入 spec 名，输出统一 6 道门列表。

    返回 ``{exists, done, total, current, current_i18n?, items: [{id, desc, desc_key,
    status, detail, detail_i18n?}]}``：

    - exists：quality-gates.json 是否可见（worktree 优先/主树兜底；损坏文件
      同样可见——UI 区分「无记录」与「有但坏」）；
    - items 恒 6 道、顺序同 GATE_ORDER；run 内 3 项取落盘文件，code-review 取
      ocr 车道产物，框架 2 项按 run 终态/STATE 合成；
    - desc_key / detail_i18n / current_i18n：框架组装文案的 i18n 结构（键入前端
      目录，形态与动机见模块 ZH_TEXT 段注释）；自由文本归因（落盘 reason /
      gate-blocked 原文 / STATE error）不携结构，前端原样透传 detail；
    - done = passed + skipped 数（skipped 表示该门已了结），total = 6；
    - runs：调用方预扫描的 run 记录列表（spec_summary 传入避免重复扫描）；
      缺省时自行扫描（详情页路径）。
    """
    entry = entry or {}
    # 门口径统一（code-review 937e5d93817b）：与三个门函数内部 strip-再比较
    # 一致，spec_status 先归一化，脏空白不致 _verify_progress_candidates 的
    # implementing 精确比较漏掉 worktree 优先候选。
    spec_status = str(entry.get("status") or "").strip()
    file_data, exists = _read_json_candidate(
        _verify_progress_candidates(project_root, spec_name, spec_status, _GATES_FILE_NAME)
    )
    file_gates = {}
    parsed = isinstance(file_data, dict)
    if parsed:
        gates_raw = file_data.get("gates")
        if isinstance(gates_raw, dict):
            # 嵌套形态（唯一合法写法，含空 gates dict）——平铺判定不参与，
            # 读侧行为与本变更前逐字节一致。
            file_gates = gates_raw
        else:
            # 平铺形态容错（fix-quality-gates-flat-form-and-explainability
            # 1.1）：gates 键缺失或非 dict 时尝试按顶层平铺采信；不采信时
            # 仍为空 dict，维持既有 pending/unknown 语义。损坏文件
            # （file_data=None）走不到此分支，unknown 语义不变。
            file_gates = _adopt_flat_form(file_data)
    if runs is None:
        import core.dashboard.data as _facade

        runs = _facade.get_runs(project_root, spec_name, include_archive=True)
    items = []
    for gid in GATE_ORDER:
        if gid in RUN_GATE_IDS:
            # 契约外 gate-id（含实现者误写的 code-review 键）天然不在
            # RUN_GATE_IDS 遍历面内 → 忽略，不污染合成。
            # full-suite 走双源优先级合成（add-impl-selfcheck-model-probe 3.2），
            # 其余 run 内项维持 _run_gate_status 单源语义。
            if gid == "full-suite":
                status, detail, node = _full_suite_status(
                    project_root, file_gates.get(gid), source_ok=parsed,
                    spec_status=spec_status)
            else:
                status, detail, node = _run_gate_status(
                    file_gates.get(gid), gid, source_ok=parsed)
        elif gid == "code-review":
            status, detail, node = _code_review_status(
                project_root, spec_name, spec_status, entry, runs
            )
        elif gid == "result-artifact-gate":
            status, detail, node = _result_artifact_gate_status(entry, runs, project_root)
        else:
            status, detail, node = _deliverable_guard_status(entry)
        item = {
            "id": gid,
            "desc": GATE_DESCS[gid],
            # 门名目录键：前端按界面语言渲染（desc 为 zh 契约文案，原样保留）
            "desc_key": _K_DESC_PREFIX + gid,
            "status": status,
            "detail": detail,
        }
        if node is not None:
            # 框架模板组装的 detail 携 i18n 结构；自由文本归因不携（前端透传 detail）
            item["detail_i18n"] = node
        items.append(item)
    done = sum(1 for it in items if it["status"] in ("passed", "skipped"))
    # pending/unknown 兜底归因文案（2.1）：组装后的单点后处理，只填空不覆盖
    # ——六道门来源不同（落盘/ocr 车道/框架守卫），收口在此保证语义一目了然，
    # 新增门来源时自动获得兜底；status 与 done 计数不变。
    for it in items:
        if it["status"] == "pending" and not it["detail"]:
            it["detail"] = PENDING_FALLBACK_DETAIL
            it["detail_i18n"] = _nk(_K_DETAIL + "pending")
        elif it["status"] == "unknown" and not it["detail"]:
            it["detail"] = UNKNOWN_FALLBACK_DETAIL
            it["detail_i18n"] = _nk(_K_DETAIL + "unknown")
    current, current_node = _gates_current(items)
    out = {
        "exists": exists,
        "done": done,
        "total": len(GATE_ORDER),
        "current": current,
        "items": items,
    }
    if current_node is not None:
        out["current_i18n"] = current_node
    return out
