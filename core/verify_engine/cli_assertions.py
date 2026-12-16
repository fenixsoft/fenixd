"""
cli_assertions.py — CLI 结构化断言库（spec multi-kind-scenario-model「CLI 词表与执行语义」）

分层语义跨 kind 统一：
  第1层 存在性/状态（确定性，0误判）：exit_code / file_exists / dir_contains
  第3层 内容正确性（确定性，0误判）：output_match / file_content / json_output

第1-3层断言失败 = 一定是Bug。CLI 无第 2 层（交互可用性是 DOM 概念）。

断言引用命名结果 MUST 通过 ``step`` 字段（对应 run 步骤的 ``as`` 命名；
缺省=最近一次 run）。``file_exists`` / ``file_content`` / ``dir_contains``
的 path/glob 相对验证树根。

非零退出码不判步骤失败（错误路径测试的正常预期），由 ``exit_code`` 断言
仲裁——本库只读 step_results 中的 exit_code/stdout/stderr 字段。
"""

import json
from itertools import islice
from pathlib import Path

from .api_assertions import (
    _MISSING,
    _json_exact_equal,
    _json_path_match_text,
    evaluate_json_path,
)
from .regex_safety import compile_regex, has_nested_quantifier
from .scenarios import CLI_ASSERTION_LAYERS

# 文件内容断言读取上限（MB 级）：场景断言 path 误指向构建产物/日志等大文件时，
# 只读前 N 字节参与匹配，防全量读入撑爆验证进程内存（与 stdout 侧 64KB 证据
# 截断纪律同旨，文件匹配留 MB 级余量）。
_FILE_CONTENT_LIMIT = 8 * 1024 * 1024

# _match 合法匹配 mode 单源（output_match / file_content / json_output 共用）：
# 三个 handler 的 mode 预检与 _match 内校验引用同一元组，防双份枚举漂移。
_MATCH_MODES = ("exact", "contains", "regex")

# dir_contains glob 枚举上限（条数）：glob 含 ** 递归段且验证树/worktree 规模
# 大（如含 node_modules、.git 对象库）时，全量物化+排序可达数十万条目、秒级
# 耗时并放大内存占用。islice 只取前 N+1 条（N+1 用于判定超限）即刻停止遍历，
# 超限按截断计数参与 min/max 裁决并在结果 truncated/note 留痕（与 file_content
# 的截断纪律同旨：截断只作证据/性能防线并显式留痕，不静默改变常规规模下的
# 判定语义）。
_DIR_GLOB_LIMIT = 10_000

# output_match 命中片段硬上限（字符口径，与本文件 160/200 字符 snippet 先例
# 同基）：actual 侧已被 cli_runner 按 64KB 截断（实际可控），但命中片段窗口
# 终点随 expected 长度线性放大——expected 超长（场景作者粘贴大段文本）时
# 片段会被撑到 len(expected)+160 入 report.json 与 judge 归因上下文。超限仅
# 对写入结果截断并留 truncated 标注，判定已基于完整 actual 完成（与
# dir_contains/file_content 的截断纪律同旨：显式留痕，不静默截断）。
_OUTPUT_SNIPPET_LIMIT = 1024


class CliAssertionRunner:
    """执行结构化 CLI 断言。

    每个断言方法签名为: async def _assert_<type>(self, result, assertion) -> dict
    返回统一格式 dict: {type, layer, pass, ...}。
    """

    # 依赖命名 run 结果的断言类型单源：这些类型在派发前先经 _resolve_step
    # 取 step 再调 handler（签名 (step, assertion)），其余类型直接以
    # (assertion,) 调用。新增依赖命名结果的 _assert_<type> 时 MUST 同步登记。
    STEP_ASSERTIONS = frozenset({"exit_code", "output_match", "json_output"})

    def __init__(self, project_root=None, scenario_root=None):
        # 文件类断言解析根：worktree 轮用 scenario_root（步骤写入隔离树），
        # 无 worktree 轮用 project_root（既有行为）。
        self.project_root = Path(scenario_root or project_root or ".")

    # ── 断言执行入口 ──────────────────────────────────────────

    async def run(self, named_results: dict, assertions: list[dict]) -> list[dict]:
        """执行断言列表。

        Args:
            named_results: 命名 run 结果表（含 ``_latest`` 最近一次；
                每条含 exit_code/stdout/stderr）。
            assertions: 断言定义列表。
        """
        results: list[dict] = []
        for assertion in assertions:
            if not isinstance(assertion, dict):
                # fail-closed：非 dict 断言条目（planner/自愈链路产出的畸形
                # 条目，如字符串或 None）会让下方 assertion.get 抛
                # AttributeError，且在 run() 的 try 之外直接穿透（try 只包
                # handler 调用）；本文件对 path/glob/expected 等字段的防御
                # 注释多处宣称兜住运行期自愈路径，断言条目是同级别的不可信
                # 输入。按「未知断言类型」同款结构返回确定性失败（与 api 侧
                # run() 的同款守卫口径对齐）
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
            handler = getattr(self, f"_assert_{a_type}", None)
            if handler is None:
                results.append(
                    {
                        "type": a_type,
                        "layer": 0,
                        "pass": False,
                        "error": f"未知断言类型: {a_type}",
                    }
                )
                continue
            # [fenix-ignore:c6da0c430d19] 非 str a_type（YAML list/dict 等不可哈希值）不可达本行：102 行 getattr 以 str(a_type) 拼属性名分发，拼出的 "_assert_[...]/_assert_{...}" 不存在（类无 __getattr__、仅 6 个 _assert_* 方法），必得 handler=None 先行走上方未知类型结构化失败分支；能到本行的 a_type 恒为 str，TypeError 无穿透路径
            if a_type in self.STEP_ASSERTIONS:
                step = self._resolve_step(named_results, assertion)
                if step is None:
                    # 错误文案的 ref 与 _resolve_step 缺省口径同源（仅 None
                    # 算缺省）：or 折叠会把 falsy 显式值回显成 "_latest"，
                    # 失去定向归因
                    ref = assertion.get("step")
                    if ref is None:
                        ref = "_latest"
                    results.append(
                        {
                            "type": a_type,
                            "layer": CLI_ASSERTION_LAYERS.get(a_type, 0),
                            "pass": False,
                            "error": f"断言引用的 run 结果 '{ref}' 不存在"
                            f"（step 字段对应 run 步骤 as 命名，缺省=最近一次）",
                        }
                    )
                    continue
                try:
                    result = await handler(step, assertion)
                    # 层归属按词表 CLI_ASSERTION_LAYERS 单点覆盖（对齐 web 侧
                    # assertions.py run() 出口口径，code-review item
                    # 9a9a94495197）：handler 内硬编码 layer 是第二副本，词表
                    # 调整层归属时成功路径不再静默漂移；未登记类型保留
                    # handler 原值（缺省 0，与未知类型回退口径一致）。
                    result["layer"] = CLI_ASSERTION_LAYERS.get(
                        a_type, result.get("layer", 0)
                    )
                    results.append(result)
                    continue
                except Exception as e:
                    results.append(
                        {
                            "type": a_type,
                            "layer": CLI_ASSERTION_LAYERS.get(a_type, 0),
                            "pass": False,
                            "error": f"断言执行异常: {e}",
                        }
                    )
                    continue
            # 文件系统断言（不依赖命名结果）
            try:
                result = await handler(assertion)
                # 同上：层归属按 CLI_ASSERTION_LAYERS 词表单点覆盖（对齐
                # web 侧出口口径，code-review item 9a9a94495197），handler
                # 硬编码 layer 不再是第二副本漂移面。
                result["layer"] = CLI_ASSERTION_LAYERS.get(
                    a_type, result.get("layer", 0)
                )
                results.append(result)
            except Exception as e:
                results.append(
                    {
                        "type": a_type,
                        # 按词表映射归层（file_content 属第 3 层），未登记类型回退 0
                        "layer": CLI_ASSERTION_LAYERS.get(a_type, 0),
                        "pass": False,
                        "error": f"断言执行异常: {e}",
                    }
                )
        return results

    def _resolve_step(self, named_results: dict, assertion: dict):
        """断言引用的 run 结果：step 字段指定命名，缺省=最近一次
        （仅缺字段/显式 null 算缺省，对齐 api 侧 _resolve_response 口径）。"""
        ref = assertion.get("step")
        if ref is None:
            # 仅显式缺省回落最近一次：`or "_latest"` 会把 0/False/""/[]/{}
            # 等 falsy 值也静默折叠成缺省引用——它们跳过下方非 str 校验直接
            # 读 _latest，畸形配置被当成合法缺省，断言可能读错 run 结果且
            # 无定向归因（对齐 api 侧 _resolve_response，code-review item
            # 929a7e0e68bd）
            ref = "_latest"
        # 不可哈希 step（list/dict，YAML 合法表达）会让 dict.get 抛
        # TypeError，且本函数调用在 run() 的 per-assertion try 之外，
        # 异常整批穿透使全部断言结果被场景级 error 取代（同 122-141 行
        # 非 dict 守卫口径：断言字段是同级别的不可信输入）——按下方
        # 「引用的 run 结果不存在」同款定向失败归一为 None
        if not isinstance(ref, str):
            return None
        return named_results.get(ref)

    # ── 匹配辅助 ──────────────────────────────────────────────

    def _match(
        self, actual, expected, mode: str, negate: bool, *,
        exact_strip: bool = True, json_text_normalize: bool = False,
    ) -> bool:
        """exact/contains/regex 匹配单一实现（output_match / file_content /
        json_output 共用，防双实现漂移）。

        exact_strip=True（缺省，文本断言）：exact 对两侧 .strip() 后比较——
            terminal 输出/文件内容常带首尾空白（如尾换行），strip 更宽容。
        exact_strip=False（json_output）：exact 直接结构相等比较——actual 是
            JSON 子树，可为 int/bool/None/list/dict，字符串化会改变语义
            （如 5.0 == 5 成立而 "5.0" != "5"），故不做 str() 也不 strip；
            bool 与非 bool（含 int）在任意层级交叉判不等（api 侧单源
            _json_exact_equal，嵌套容器内同样拦截）——bool 是 int 子类，
            True == 1 会被 == 判等，布尔字段 true→1 的类型回归须显式失败，
            不属 5.0 == 5 那类数值等价的有意口径。
        contains/regex：json_text_normalize=False（缺省，output_match /
            file_content 文本断言）actual 为 str 时原样参与（调用方传入恒为
            str），非 str 兜底 str()；=True（仅 json_output）经 api 侧单源
            _json_path_match_text 归一——容器 dict/list 按 json.dumps
            （ensure_ascii=False）、bool/None 按 true/false/null 文本形态、
            标量维持 str()（纯字符串 actual 行为不变）——与 api 侧 json_path
            子串匹配同口径。此前非 str 一律 str() 走 Python repr 单引号形态，
            同一 planner 写出的 JSON 容器子串断言在 api 场景可匹配、在 cli
            json_output 场景恒失配（code-review item 882af69cdb67）。
        """
        # 配置错误可见化：未知 mode 显式走断言异常通道（与 api 侧
        # sse_event_matches「未知 mode」及 run()「未知断言类型」口径对齐），
        # 不静默按 contains 匹配掩盖场景编写缺陷
        if mode not in _MATCH_MODES:
            raise ValueError(f"未知 mode: {mode}")
        if mode == "exact":
            if exact_strip:
                m = (actual or "").strip() == str(expected).strip()
            else:
                # bool 交叉拦截走 api 侧单源 _json_exact_equal（递归严格相等，
                # code-review item eee98ae36d50）：bool 是 int 子类，True == 1 /
                # False == 0 会被 == 判等，布尔语义字段（如 enabled）true→1 的
                # 类型回归会被 json_output exact 静默放过——顶层 isinstance 守卫
                # 只拦两侧同为标量的形态，容器内部仍沿 Python == 递归判等
                # （{"enabled": true} 与 {"enabled": 1} 判等），故以递归实现
                # 令任意层级 bool 与非 bool 交叉判不等，与 api 侧 json_path
                # exact 同一实现防双实现漂移
                m = _json_exact_equal(actual, expected)
        else:
            # json_output 路径按 api 侧容器序列化口径归一匹配文本（详见
            # docstring）；文本断言路径维持既有 str 兜底不变
            text = (
                _json_path_match_text(actual)
                if json_text_normalize
                else actual if isinstance(actual, str) else str(actual)
            )
            if mode == "regex":
                # 高危形态预检：灾难性回溯正则（嵌套量词类）可在 MB 级文本上
                # 长时间占住断言协程。显式拒绝走断言异常通道而非静默执行（与
                # 下方非法正则的口径对齐；预检保守宁少拦不误拦，见函数
                # docstring）
                if has_nested_quantifier(str(expected)):
                    raise ValueError(
                        f"正则含嵌套量词高危形态（组内变长量词再被无上界量词"
                        f"化，灾难性回溯风险），已拒绝执行: {expected!r}；"
                        f"改写建议：把无上界量词上提为顶层有界重复，如 "
                        f"(?:\\d{{1,3}}\\.)* → (?:[0-9]{{1,3}}\\.){{0,20}}"
                    )
                # 复用 regex_safety 公共名 compile_regex/TimeoutRegex 包装匹配：regex 库
                # 可用时 search 带 1s 时限，预检刻意漏拦的不典型回溯形态（如
                # 重叠分支）由超时收口而非无限占住断言协程。超时沿
                # TimeoutRegexError（re.error 子类）fail-closed：本函数不转译，
                # 直接穿透 run() 泛化异常兜底归一为「断言执行异常」，仅靠消息
                # 文本保留 expected 归因、无结构化定位字段回显（code-review
                # item a908b71a5ce7：先前注释宣称「走下方非法正则同一异常
                # 通道」与实际不符——非法正则是本函数显式 raise ValueError，
                # 二者仅同为 fail-closed 出口、异常面并不相同）。库缺失时回退
                # stdlib re，行为同无防护版
                pattern, regex_error = compile_regex(str(expected))
                if regex_error is not None:
                    # 非法正则是场景编写缺陷，显式走断言异常通道（与
                    # _assert_exit_code 对非法 expected 对齐），不令 m=False
                    # 掩盖——negate 场景会静默假绿
                    raise ValueError(f"非法正则表达式: {expected!r}（{regex_error}）")
                m = bool(pattern.search(text))
            else:  # contains（缺省）
                # expected 同经归一（api 侧 contains 双侧同款处理）；str/数值
                # 标量归一恒等原样，仅容器/bool/None 形态变化
                needle = (
                    _json_path_match_text(expected)
                    if json_text_normalize
                    else str(expected)
                )
                m = needle in text
        return (not m) if negate else m

    def _normalize_bool_field(self, raw, field: str) -> bool:
        """布尔字段显式归一单实现（negate / exists 共用，防多内联口径漂移）。

        bool 原样收；数值 0/1 按布尔语义映射（与字符串 "1"/"0" 同为无歧义
        表示；int 分支须在 bool 之后——bool 是 int 子类）；字符串按
        "true"/"false"/"1"/"0" 解析；其余脏值显式失败——bool("false") 类
        非空字符串恒真会静默反转断言裁决方向（contains 命中判 fail、negate
        场景假绿），且结果字段无从察觉写的是 "false"。
        """
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, int) and raw in (0, 1):
            return bool(raw)
        normalized = raw.strip().lower() if isinstance(raw, str) else raw
        if normalized in ("true", "1"):
            return True
        if normalized in ("false", "0"):
            return False
        raise ValueError(
            f"{field} 非法，须为布尔或数值 0/1 或 'true'/'false'/'1'/'0': {raw!r}"
        )

    def _normalize_negate(self, a: dict) -> bool:
        """negate 显式归一（output_match / file_content / json_output 共用）。

        与 _assert_file_exists 对 exists 的归一口径对齐：二者共用
        _normalize_bool_field 单实现（bool 原样收；数值 0/1 按布尔语义映射；
        字符串四值解析；其余脏值显式失败，详见其 docstring）。
        """
        return self._normalize_bool_field(a.get("negate", False), "negate")

    def _resolve_under_root(self, raw) -> "Path | None":
        """文件类断言 path/glob 的统一解析护栏：限定在验证树根内。

        与 docstring「path/glob 相对验证树根」的承诺对齐：拒绝绝对路径
        （pathlib 的 ``/`` 对绝对路径直接取绝对路径，静默落到树根之外）
        与含 ``..`` 的段；resolve 后再校验前缀仍在本根内（防符号链接
        逃逸）。worktree 轮若放行，断言会读到主树而非隔离树的文件，
        产生假结果。返回 None 表示路径非法，由调用方按断言失败语义
        记录错误，不抛异常破坏断言收集流程。
        """
        rel = Path(str(raw))
        if rel.is_absolute() or ".." in rel.parts:
            return None
        # NUL 字节等非法路径（YAML 双引号串 "\0" 可合法表达）会让 resolve()
        # 抛 ValueError（OSError 为文件系统层兜底），违背本函数「不抛异常
        # 破坏断言收集流程」的契约——归一为 None（路径非法），调用方走既有
        # 「path 非法」定向失败分支而非泛化「断言执行异常」
        try:
            resolved = (self.project_root / rel).resolve()
        except (ValueError, OSError):
            return None
        try:
            resolved.relative_to(self.project_root.resolve())
        except ValueError:
            return None
        return resolved

    def _contained_under_root(self, path) -> bool:
        """glob 命中条目的逃逸复核：resolve 后前缀仍在本根内。

        glob 模式中含通配符的组件在 _resolve_under_root 里只按字面量解析
        （``*`` 等不被展开、照字面通过校验），防不住遍历时命中的条目——
        通配组件匹配到指向验证树外的 symlink 目录/文件会把树外条目计入
        断言计数。命中条目是具体路径，逐个 resolve 后复核前缀即与
        _resolve_under_root 的逃逸判定同口径；resolve 抛错（NUL 字节等）
        按不可信条目剔除。
        """
        try:
            resolved = Path(path).resolve()
            resolved.relative_to(self.project_root.resolve())
        except (ValueError, OSError):
            return False
        return True

    # ═══════════════════════════════════════════════════════════════
    # 第1层：存在性/状态（确定性，0误判）
    # ═══════════════════════════════════════════════════════════════

    async def _assert_exit_code(self, step, a: dict) -> dict:
        """断言命令退出码等于期望值（缺省期望 0）。"""
        expected = a.get("expected", 0)
        # bool 是 int 子类，须在 int() 前显式排除（同 _normalize_negate 的
        # 先-bool-后-int 纪律、verify_contract._positive_int_or_default 先例）：
        # expected: true 否则被静默折算成 1 改写断言目标而非显式报错
        if isinstance(expected, bool):
            raise ValueError(f"expected 非法，须为整数: {expected!r}")
        # 非整数 float（如 3.7）会被 int() 静默截断改写断言目标（3.7→3），
        # 与字符串 "3.7" 报错、上方 bool 排除的「非法显式报错，不回退掩盖
        # 场景编写错误」口径不一致——显式报错（is_integer 对 nan/inf 恒
        # False，天然一并拦截）
        if isinstance(expected, float) and not expected.is_integer():
            raise ValueError(f"expected 非法，须为整数: {expected!r}")
        try:
            expected = int(expected)
        except (TypeError, ValueError):
            # expected 非法（如 "zero"/null）显式走断言异常通道，不回退 0 掩盖场景编写错误
            raise ValueError(f"expected 非法，须为整数: {expected!r}")
        actual = step.get("exit_code")
        return {
            "type": "exit_code",
            "layer": 1,
            "expected": expected,
            "actual": actual,
            "pass": actual == expected,
        }

    async def _assert_file_exists(self, a: dict) -> dict:
        """断言文件/目录存在（exists 缺省 true；path 相对验证树根）。"""
        # exists 显式归一：与 negate 共用 _normalize_bool_field 单实现
        # （bool 原样收；数值 0/1 按布尔语义映射；字符串四值解析；其余脏值
        # 显式失败，防 bool("false") 类非空字符串恒真静默反转断言语义产出
        # 假失败，与 _assert_exit_code 对非法 expected 的口径对齐）
        want = self._normalize_bool_field(a.get("exists", True), "exists")
        raw_path = a.get("path", "")
        if raw_path is None or (isinstance(raw_path, str) and not raw_path.strip()):
            # 空/空白 path 经 Path("") 归一为 "." 落回验证树根本体——根本体
            # exists() 恒真产出假通过；显式 null 经 Path(str(None)) 伪装成
            # 字面量 "None" 路径，exists=false 断言恒通过，同按缺参失败。与
            # 缺 expected 的显式失败口径对齐（验收期必填表
            # ASSERTION_REQUIRED_FIELDS 是前置防线，此处兜住运行期自愈/绕过
            # 验收的调用路径）
            return {
                "type": "file_exists",
                "layer": 1,
                "path": raw_path,
                "pass": False,
                "error": "缺少 path 字段",
            }
        # fail-closed：非字符串 path（如 YAML 合法标量 path: 5 归一成 int）
        # 不经 _resolve_under_root 的 Path(str(raw)) 静默归一成字面量路径
        # "5"——exists=false 判失败时证据落在「<root>/5 不存在」，把场景
        # 编写类型错误误导为产品未产出文件；与 _assert_json_output 对非
        # 字符串 path 的显式类型拦截同口径（验收期必填表
        # ASSERTION_REQUIRED_FIELDS 是前置防线，此处兜住运行期自愈/绕过
        # 验收的调用路径）
        if not isinstance(raw_path, str):
            return {
                "type": "file_exists",
                "layer": 1,
                "path": raw_path,
                "pass": False,
                "error": "path 类型非法（path 须为字符串）",
            }
        path = self._resolve_under_root(raw_path)
        if path is None:
            return {
                "type": "file_exists",
                "layer": 1,
                "path": str(a.get("path", "")),
                "pass": False,
                "error": "path 非法：须为相对验证树根的路径（不得为绝对路径或含 '..' 段）",
            }
        exists = path.exists()
        return {
            "type": "file_exists",
            "layer": 1,
            "path": str(path),
            "exists": exists,
            "pass": exists == want,
        }

    async def _assert_dir_contains(self, a: dict) -> dict:
        """断言目录通配匹配数量在 [min, max] 内（glob 相对验证树根）。"""
        raw_glob = a.get("glob")
        # fail-closed：非字符串 glob（如 YAML 合法标量 glob: 5）不经下方
        # str() 静默归一成字面量 "5"——glob 计 0 无 min/max 时假通过、带
        # min/max 时把场景编写类型错误误导为目录内容不符；与
        # _assert_json_output 对非字符串 path 的显式类型拦截同口径（显式
        # null 仍由下方缺参分支按「缺少 glob 字段」处理，不在此误伤）
        if raw_glob is not None and not isinstance(raw_glob, str):
            return {
                "type": "dir_contains",
                "layer": 1,
                "glob": raw_glob,
                "count": 0,
                "pass": False,
                "error": "glob 类型非法（glob 须为字符串）",
            }
        # 先拦 None 再字符串化：显式 null 经 str(None)="None" 会伪装成非空串
        # 绕过空值拦截（字面量 "None" 路径 glob 计 0，无 min/max 时恒通过），
        # 与空/缺失 glob 同按缺参失败
        glob = "" if raw_glob is None else str(raw_glob)
        if not glob.strip():
            # 空/缺失/显式 null glob 经 _resolve_under_root 落回树根本体并走
            # 下方 ``if glob else []`` 计 0——无 min/max 声明时恒通过。词表将
            # glob 列为必填（ASSERTION_REQUIRED_FIELDS mode "post"，缺失/
            # 空串均非法，本库无「glob 缺省=只验目录存在」语义），与缺
            # expected 的显式失败口径对齐
            return {
                "type": "dir_contains",
                "layer": 1,
                "glob": glob,
                "count": 0,
                "pass": False,
                "error": "缺少 glob 字段",
            }
        if self._resolve_under_root(glob) is None:
            return {
                "type": "dir_contains",
                "layer": 1,
                "glob": glob,
                "count": 0,
                "pass": False,
                "error": "glob 非法：须为相对验证树根的路径（不得为绝对路径或含 '..' 段）",
            }
        # 枚举上限防线（见 _DIR_GLOB_LIMIT 注释）：islice 取前 N+1 条即可判定
        # 超限并即刻停止遍历，防 ** 递归模式在大树上全量物化排序；超限时按
        # 截断计数参与下方 min/max 裁决，并在结果 truncated/note 留痕供归因
        hits = self.project_root.glob(glob) if glob else iter(())
        # 命中条目逐个复核 symlink 逃逸（消费谓词内联过滤，先 filter 再
        # islice）：通配组件在 _resolve_under_root 只做字面量校验，逃逸出
        # 验证树的命中条目不计入计数（防树外文件参与 min/max 裁决）。剔除
        # 须先于截断——若先 islice 后剔除，树外逃逸条目会挤占截断预算把
        # 树内真实条目提前挤出窗口，且剔除后计数可低于上限却仍带
        # truncated=True（「已截断」标注与「计数<上限」并列自相矛盾）；
        # filter 后再 islice 让截断判定与计数同为「树内命中条目」口径
        paths = sorted(
            islice(
                (p for p in hits if self._contained_under_root(p)),
                _DIR_GLOB_LIMIT + 1,
            )
        )
        glob_truncated = len(paths) > _DIR_GLOB_LIMIT
        if glob_truncated:
            paths = paths[:_DIR_GLOB_LIMIT]
        count = len(paths)
        minimum = a.get("min")
        maximum = a.get("max")
        # bool 是 int 子类，须在 int() 前显式排除（同 _assert_exit_code 的
        # bool 前判口径）：min/max: true 否则被静默折算成 1 改写断言边界
        if isinstance(minimum, bool) or isinstance(maximum, bool):
            raise ValueError(
                f"min/max 非法，须为整数: min={minimum!r}, max={maximum!r}"
            )
        # 非整数 float（如 2.5）会被 int() 静默截断改写断言边界，与
        # _assert_exit_code 对非法 expected 的同款显式报错口径对齐
        if (isinstance(minimum, float) and not minimum.is_integer()) or (
            isinstance(maximum, float) and not maximum.is_integer()
        ):
            raise ValueError(
                f"min/max 非法，须为整数: min={minimum!r}, max={maximum!r}"
            )
        try:
            min_n = None if minimum is None else int(minimum)
            max_n = None if maximum is None else int(maximum)
        except (TypeError, ValueError):
            # min/max 非法（如 "two"）显式带参数名走断言异常通道，与
            # _assert_exit_code 对非法 expected 的文案口径对齐——裸 int() 的
            # 「invalid literal」报错定位不到是哪个边界写错
            raise ValueError(
                f"min/max 非法，须为整数: min={minimum!r}, max={maximum!r}"
            )
        # fail-closed：min/max 同时缺省时 ok_min/ok_max 恒真（下方两行对
        # None 短路），无论 glob 命中 0 条还是任意条都判 pass——词表对本断言
        # 只登记 glob 必填（ASSERTION_REQUIRED_FIELDS），glob-only 写法是框架
        # 可见的无信息假绿断言，与「缺少 glob 字段」的缺参失败口径对齐拒绝
        # （code-review item a13dd28913b3）
        if min_n is None and max_n is None:
            return {
                "type": "dir_contains",
                "layer": 1,
                "glob": glob,
                "count": count,
                "pass": False,
                "error": (
                    "缺少 min/max 字段（同时缺省时断言恒通过，无信息量）；"
                    "声明 min（如 min: 1）或 max 以明确裁决边界"
                ),
            }
        # min 非正（<=0）恒真（count 恒 >= 0）与同缺省同型假绿，按
        # sse_event_count 的正整数下限 fail-closed 口径显式拒绝（max=0 是
        # 「零命中」合法断言，不在此误伤）
        if min_n is not None and min_n <= 0:
            raise ValueError(
                f"min 非法，须为正整数（min<=0 时下限恒真）: min={minimum!r}"
            )
        ok_min = min_n is None or count >= min_n
        ok_max = max_n is None or count <= max_n
        passed = ok_min and ok_max
        result = {
            "type": "dir_contains",
            "layer": 1,
            "glob": glob,
            "count": count,
            "pass": passed,
        }
        if min_n is not None:
            result["min"] = min_n
        if max_n is not None:
            result["max"] = max_n
        if glob_truncated:
            result["truncated"] = True
            result["note"] = (
                f"glob 命中数（剔除验证树外逃逸条目后）超过上限 "
                f"{_DIR_GLOB_LIMIT}，仅统计前 {_DIR_GLOB_LIMIT} 条树内条目"
            )
        if not passed:
            # [fenix-ignore:d04e97a136eb] paths 是 self.project_root.glob 产物（未 resolve 改写），parts 前缀与树根归一形态恒一致，relative_to 按构造不会抛 ValueError，相对/ symlink 根形态均已实测排除
            result["matches"] = [str(p.relative_to(self.project_root)) for p in paths[:10]]
        return result

    # ═══════════════════════════════════════════════════════════════
    # 第3层：内容正确性（确定性，0误判）
    # ═══════════════════════════════════════════════════════════════

    async def _assert_output_match(self, step, a: dict) -> dict:
        """断言命令输出匹配（stream ∈ stdout/stderr/combined；mode/negate）。"""
        stream = str(a.get("stream", "combined"))
        if stream not in ("stdout", "stderr", "combined"):
            # stream 非法（如拼写错误 "stdoud"）显式失败而非静默按 combined
            # 匹配：拼接体可能因另一股流的巧合内容假通过/假失败且无任何提示，
            # 与未知 mode / 缺 expected 的显式失败口径对齐
            return {
                "type": "output_match",
                "layer": 3,
                "stream": stream,
                "pass": False,
                "error": f"stream 非法，须为 stdout/stderr/combined: {stream!r}",
            }
        stdout = str(step.get("stdout") or "")
        stderr = str(step.get("stderr") or "")
        if stream == "stdout":
            actual = stdout
        elif stream == "stderr":
            actual = stderr
        else:  # combined（缺省）
            actual = stdout + "\n" + stderr
        expected = a.get("expected")
        mode = a.get("mode", "contains")
        # mode/negate 预检（口径对齐上方 stream 预检）：二者非法原经 _match /
        # _normalize_bool_field 的 ValueError 被 run() 兜底成泛化「断言执行
        # 异常」，丢掉 stream/expected 等定位字段，judge 无从定位是哪条输出
        # 断言的配置错误（如 mode 拼写为 "has_text"、negate 写成脏值）——
        # 命中即按结构化失败回显 stream/mode/expected/negate
        if mode not in _MATCH_MODES:
            return {
                "type": "output_match",
                "layer": 3,
                "stream": stream,
                "mode": mode,
                "expected": expected,
                "negate": a.get("negate", False),
                "pass": False,
                "error": f"mode 非法，须为 exact/contains/regex: {mode!r}",
            }
        try:
            negate = self._normalize_negate(a)
        except ValueError as e:
            return {
                "type": "output_match",
                "layer": 3,
                "stream": stream,
                "mode": mode,
                "expected": expected,
                "negate": a.get("negate", False),
                "pass": False,
                "error": str(e),
            }
        # 判空口径（expected is None 才算缺参）：None 恒拦——exact 缺参仍须按
        # 缺参失败，否则会滑进 _match 与 str(None)="None" 比对；空串仅拦
        # contains/regex（`"" in actual` 恒真、空正则恒匹配），exact 空串是
        # 「命令输出恰为空」的合法期望故放行（与 _assert_file_content 的
        # 「文件恰为空」口径对齐）；数值 expected（如 0）非空值，按 str()
        # 归一参与 _match 匹配，与 api 侧数值归一放行口径一致，不按缺参误拦
        if expected is None or (expected == "" and mode != "exact"):
            # 显式失败而非静默恒真：缺参/空串的 contains 对任意输出恒真、
            # regex 空串恒匹配，会产出假通过；与 web 侧
            # text_contains 缺参口径对齐
            return {
                "type": "output_match",
                "layer": 3,
                "stream": stream,
                "mode": mode,
                "expected": expected,
                "negate": negate,
                "pass": False,
                "error": "缺少 expected 字段",
            }
        # 截断样本护栏（与 _assert_file_content 的「截断 + negate」fail-closed
        # 口径一致，code-review item 6544067fb025）：step['stdout']/['stderr']
        # 是证据 64KB 截断后的前缀（读入侧 8MB 触顶时前缀更小），截断事实由
        # runner 侧以 stdout_truncated/stderr_truncated/read_truncated* 字符串
        # 标注透出（直接构造 step 的调用方缺这些键时按未截断放行，行为不变）。
        # 命中片段落在截断点之后时 negate 断言无法在样本上完整反证、会静默
        # 假通过（假绿）；正向 contains/regex 也会保守假失败——negate 按
        # 「无法完整比对即判失败」拦截，正向照常裁决但带截断标注供归因
        trunc_notes: list[str] = []
        if stream in ("stdout", "combined"):
            for key in ("stdout_truncated", "read_truncated"):
                if step.get(key):
                    trunc_notes.append(str(step[key]))
                    break
        if stream in ("stderr", "combined"):
            for key in ("stderr_truncated", "read_truncated_stderr"):
                if step.get(key):
                    trunc_notes.append(str(step[key]))
                    break
        truncated = bool(trunc_notes)
        if truncated and negate:
            passed = False
            error = "；".join(trunc_notes) + "，negate 断言无法在截断样本上完整反证，判失败"
        else:
            passed = self._match(actual, expected, mode, negate)
            error = ""
        # 证据纪律：报告只保留命中片段（前后文各 80 字符，整体受
        # _OUTPUT_SNIPPET_LIMIT 硬上限截断 + truncated 留痕），不膨胀
        snippet = ""
        snippet_truncated = False
        # is not None 判空：数值 expected（如 0）匹配失败时也带命中片段证据
        if not passed and expected is not None:
            idx = actual.find(str(expected))
            if idx >= 0:
                snippet = actual[max(0, idx - 80) : idx + len(str(expected)) + 80]
            else:
                snippet = actual[:160]
            # 硬上限截断（命中窗口/未命中前缀同一出口统一收口，两侧口径不分叉）：
            # expected 超长时窗口会被放大到 len(expected)+160，与证据截断纪律
            # 不符；判定已基于完整 actual 完成，仅对写入结果截断（留痕形态
            # 对齐 json_output 的 actual_truncated 先例，不静默截断）
            if len(snippet) > _OUTPUT_SNIPPET_LIMIT:
                snippet = snippet[:_OUTPUT_SNIPPET_LIMIT]
                snippet_truncated = True
        result = {
            "type": "output_match",
            "layer": 3,
            "stream": stream,
            "mode": mode,
            "expected": expected,
            "negate": negate,
            "pass": passed,
            "actual_snippet": snippet,
        }
        if snippet_truncated:
            result["actual_snippet_truncated"] = True
        if truncated:
            result["truncated"] = True
            if not negate:
                # negate 已被上方 fail-closed 拦截；正向 contains/regex 只在
                # 截断前缀上裁决，命中落在截断点之后的真实出现会保守假失败
                # ——显式标注样本边界供归因，不改 pass 判定语义
                result["note"] = "；".join(trunc_notes) + "，仅截断前缀参与匹配"
        if error:
            result["error"] = error
        return result

    async def _assert_file_content(self, a: dict) -> dict:
        """断言文件内容匹配（path 相对验证树根；mode/negate）。"""
        raw_path = a.get("path", "")
        if raw_path is None or (isinstance(raw_path, str) and not raw_path.strip()):
            # 空/缺失/显式 null path 经 Path("") 归一为 "." 落回验证树根本体，
            # 根本体 is_file() 为 False 误报「文件不存在」，把场景编写缺参
            # 误导为产品未产出文件；与 _assert_file_exists 的缺参显式失败
            # 口径对齐（验收期必填表 ASSERTION_REQUIRED_FIELDS 是前置防线，
            # 此处兜住运行期自愈/绕过验收的调用路径）
            return {
                "type": "file_content",
                "layer": 3,
                "path": raw_path,
                "pass": False,
                "error": "缺少 path 字段",
            }
        # fail-closed：非字符串 path（如 YAML 合法标量 path: 5 归一成 int）
        # 不经 _resolve_under_root 的 Path(str(raw)) 静默归一成字面量路径
        # "5"——那会以「文件不存在: <root>/5」失败，把场景编写类型错误
        # 误导为产品未产出文件；与 _assert_json_output 对非字符串 path 的
        # 显式类型拦截同口径（验收期必填表 ASSERTION_REQUIRED_FIELDS 是
        # 前置防线，此处兜住运行期自愈/绕过验收的调用路径）
        if not isinstance(raw_path, str):
            return {
                "type": "file_content",
                "layer": 3,
                "path": raw_path,
                "pass": False,
                "error": "path 类型非法（path 须为字符串）",
            }
        path = self._resolve_under_root(raw_path)
        if path is None:
            return {
                "type": "file_content",
                "layer": 3,
                "path": str(a.get("path", "")),
                "pass": False,
                "error": "path 非法：须为相对验证树根的路径（不得为绝对路径或含 '..' 段）",
            }
        if not path.is_file():
            return {
                "type": "file_content",
                "layer": 3,
                "path": str(path),
                "pass": False,
                "error": f"文件不存在: {path}",
            }
        # 大文件防护：读取前先取 size。超限时 contains/regex 只读前 N 字节匹配
        # （结果带 truncated 标记），exact 模式无法截断比对，直接判失败。
        # 哨兵区分缺参与显式空串/null（复用 api 侧 _MISSING）：缺参归一 ""
        # 会让 explicit null 在 exact 模式放行，滑进 _match 与
        # str(None)="None" 的比对——文件内容恰为 "None" 时断言假通过，正是
        # _assert_output_match 判空注释防住的失效形态
        expected = a.get("expected", _MISSING)
        mode = a.get("mode", "contains")
        # mode/negate 预检（口径对齐 _assert_output_match，见其注释）：二者非法
        # 原经 _match / _normalize_bool_field 的 ValueError 被 run() 兜底成
        # 泛化「断言执行异常」丢掉 path 定位——按结构化失败回显 path/mode/
        # expected/negate（此处 path 已过上方非法/缺失预检，恒为可用定位字段）
        if mode not in _MATCH_MODES:
            return {
                "type": "file_content",
                "layer": 3,
                "path": str(path),
                "mode": mode,
                "expected": None if expected is _MISSING else expected,
                "negate": a.get("negate", False),
                "pass": False,
                "error": f"mode 非法，须为 exact/contains/regex: {mode!r}",
            }
        try:
            negate = self._normalize_negate(a)
        except ValueError as e:
            return {
                "type": "file_content",
                "layer": 3,
                "path": str(path),
                "mode": mode,
                "expected": None if expected is _MISSING else expected,
                "negate": a.get("negate", False),
                "pass": False,
                "error": str(e),
            }
        missing = expected is _MISSING or expected is None
        if missing or (expected == "" and mode != "exact"):
            # 显式失败而非静默恒真：缺 expected 时 contains 的 `"" in 内容`
            # 恒真、regex 空串恒匹配，会产出假通过；空串仅拦 contains/regex，
            # exact 空串是空文件合法期望故放行（仅显式空串，缺参/null 均按
            # 缺参失败）；数值 expected（如 0）非空值，按 str() 归一参与
            # 匹配，不按缺参误拦（与 _assert_output_match 及 api 侧数值归一
            # 口径对齐）。验收期必填表 ASSERTION_REQUIRED_FIELDS 是前置
            # 防线，此处兜住运行期自愈/绕过验收的调用路径
            return {
                "type": "file_content",
                "layer": 3,
                "path": str(path),
                "mode": mode,
                "expected": None if expected is _MISSING else expected,
                "negate": negate,
                "pass": False,
                "error": "缺少 expected 字段",
            }
        # TOCTOU 兜底：上方 is_file 预检与本次读取之间验证树可能被并发清理/
        # 构建产物滚动删除，stat/open 抛 OSError 若不接住会被 run() 兜底成
        # 泛化「断言执行异常」丢掉 path 定位——按上方「文件不存在」同款
        # 结构化失败返回（判定语义不变仍为失败，仅保住定向归因信息）
        try:
            size = path.stat().st_size
        except OSError:
            return {
                "type": "file_content",
                "layer": 3,
                "path": str(path),
                "pass": False,
                "error": f"文件不存在: {path}",
            }
        if mode == "exact" and size > _FILE_CONTENT_LIMIT:
            return {
                "type": "file_content",
                "layer": 3,
                "path": str(path),
                "mode": mode,
                "expected": expected,
                "negate": negate,
                "pass": False,
                "error": f"文件过大（{size} 字节 > 上限 {_FILE_CONTENT_LIMIT}），exact 模式不做截断比对，判失败",
            }
        truncated = size > _FILE_CONTENT_LIMIT
        try:
            with path.open("rb") as fh:
                content = fh.read(_FILE_CONTENT_LIMIT).decode("utf-8", errors="replace")
        except OSError:
            # stat 已过但 open 前文件仍可能被删除（同一 TOCTOU 窗口的后半段），
            # 按同款「文件不存在」结构化失败返回
            return {
                "type": "file_content",
                "layer": 3,
                "path": str(path),
                "pass": False,
                "error": f"文件不存在: {path}",
            }
        if truncated and negate:
            # 大文件超限 + negate：只读前 N 字节的截断样本无法完整反证「不包含
            # expected」，截断点之后的真实出现会被漏检而静默假绿（truncated 标记
            # 不参与裁决）。按断言失败处理（与 exact 超限分支同原则：无法完整
            # 比对即判失败），并带 error/truncated 供定位。
            passed = False
            error = (
                f"文件过大（{size} 字节 > 上限 {_FILE_CONTENT_LIMIT}），"
                f"negate 断言无法在截断样本上完整反证，判失败"
            )
        else:
            passed = self._match(content, expected, mode, negate)
            error = ""
        result = {
            "type": "file_content",
            "layer": 3,
            "path": str(path),
            "mode": mode,
            "expected": expected,
            "negate": negate,
            "pass": passed,
            "actual_snippet": content[:200] if not passed else "",
        }
        if truncated:
            result["truncated"] = True
            if not negate:
                # negate 已被上方 fail-closed 拦截；正向 contains/regex 只在
                # 截断样本上裁决，命中落在截断点之后的真实出现会保守假失败
                # ——显式标注样本边界供归因，不改 pass 判定语义
                result["note"] = (
                    f"文件超过上限 {_FILE_CONTENT_LIMIT} 字节，"
                    f"仅前 {_FILE_CONTENT_LIMIT} 字节参与匹配"
                )
        if error:
            result["error"] = error
        return result

    async def _assert_json_output(self, step, a: dict) -> dict:
        """断言命名结果 stdout 的 JSON 子树（step 指定解析哪个命名结果）。

        优先取 runner 预解析的 ``json`` 字段——它在证据截断**之前**由完整
        stdout 解析（>64KB 输出不因截断而解析失败）；无该字段时回退为解析
        ``stdout``（兼容直接构造 step 的调用方）。
        """
        stdout = str(step.get("stdout") or "")
        if "json_parsed" in step:
            if not step.get("json_parsed"):
                if step.get("json_parse_skipped"):
                    # runner 越界标注透出：stdout 超解析上限被跳过解析置
                    # json=None，「非合法 JSON」文案会把体积问题误归因为
                    # 响应格式缺陷（口径对齐 api 侧 _assert_json_path）
                    return {
                        "type": "json_output",
                        "layer": 3,
                        "step": a.get("step"),
                        "path": a.get("path"),
                        "pass": False,
                        "error": f"{step['json_parse_skipped']}，无 JSON 载荷可求值",
                    }
                return {
                    "type": "json_output",
                    "layer": 3,
                    "step": a.get("step"),
                    "path": a.get("path"),
                    "pass": False,
                    "error": f"stdout 非合法 JSON: {stdout[:120]}",
                }
            if "json" not in step:
                # 读取键与哨兵键配对：json_parsed=True 但缺 json 键属直接构造
                # step 的调用方缺陷，显式失败而非 data=None 参与比对（path 为
                # 空时 None 与 expected 静默对照，可假通过或产生无从解释的
                # 失败）。按键存在性校验：合法的字面量 null 走 json=None 值，
                # 不在此误伤
                return {
                    "type": "json_output",
                    "layer": 3,
                    "step": a.get("step"),
                    "path": a.get("path"),
                    "pass": False,
                    "error": "step 含 json_parsed=True 但缺 json 字段（两者由 cli_runner 成对写入，直接构造 step 时须同时提供）",
                }
            data = step.get("json")
        else:
            try:
                data = json.loads(stdout)
            except json.JSONDecodeError:
                return {
                    "type": "json_output",
                    "layer": 3,
                    "step": a.get("step"),
                    "path": a.get("path"),
                    "pass": False,
                    "error": f"stdout 非合法 JSON: {stdout[:120]}",
                }
            except RecursionError:
                # 超深嵌套 stdout 会让 json.loads 抛 RecursionError（非
                # JSONDecodeError 子类）：不捕会穿到 run() 泛化兜底丢掉定向
                # 归因，口径对齐 cli_runner 解析侧同款文案
                return {
                    "type": "json_output",
                    "layer": 3,
                    "step": a.get("step"),
                    "path": a.get("path"),
                    "pass": False,
                    "error": (
                        "stdout 嵌套过深解析中止"
                        f"（RecursionError，{len(stdout.encode('utf-8'))} 字节）"
                    ),
                }
        # fail-closed：非字符串 path（如 YAML 合法标量 path: 5 归一成 int）
        # 不静默放行——原样传给 evaluate_json_path 会在路径 token 拆分时抛
        # TypeError，被 run() 兜底归一成泛化「断言执行异常」，丢掉「path 字段
        # 类型非法」这一可直接修复的定位信息。口径对齐 api 侧 _assert_json_path
        # （验收期必填表 ASSERTION_REQUIRED_FIELDS 是前置防线，此处兜住运行期
        # 自愈/绕过验收的调用路径）
        path = a.get("path")
        if not isinstance(path, str) or not path:
            return {
                "type": "json_output",
                "layer": 3,
                "step": a.get("step"),
                "path": path,
                "pass": False,
                "error": "缺少 path 字段或类型非法（path 须为非空字符串）",
            }
        expected = a.get("expected", _MISSING)
        # mode 提前取定：所有出口（含下方路径非法分支）统一回显（口径对齐
        # api 侧 _assert_json_path）
        mode = a.get("mode", "exact")
        # 哨兵区分「路径不存在」与「显式 null」（与 api 侧 _assert_json_path
        # 口径对齐）：expected=null 且路径缺失时 None==None 会假通过
        try:
            actual = evaluate_json_path(data, path, missing=_MISSING)
        except ValueError as e:
            # 路径非法可见化（口径对齐 api 侧 _assert_json_path）：畸形 path
            # （空段/裸引号段/引号未闭合/畸形括号段）按结构化定向失败回显
            # step/path/expected/mode，而非穿到 run() 兜底归一成泛化
            # 「断言执行异常」丢掉定位证据
            return {
                "type": "json_output",
                "layer": 3,
                "step": a.get("step"),
                "path": path,
                "expected": None if expected is _MISSING else expected,
                "mode": mode,
                "actual": None,
                "pass": False,
                "error": str(e),
            }
        path_missing = bool(path) and actual is _MISSING
        if path_missing:
            # 哨兵仅内部判定，不外泄（actual 归一为 None）
            actual = None
        # mode/negate 预检（口径对齐 _assert_output_match / _assert_file_content，
        # 见其注释）：二者非法原经 _match / _normalize_bool_field 的 ValueError
        # 被 run() 兜底成泛化「断言执行异常」丢掉 step/path 定位——按结构化
        # 失败回显 step/path/mode/expected/negate
        if mode not in _MATCH_MODES:
            return {
                "type": "json_output",
                "layer": 3,
                "step": a.get("step"),
                "path": path,
                "mode": mode,
                "expected": None if expected is _MISSING else expected,
                "negate": a.get("negate", False),
                "pass": False,
                "error": f"mode 非法，须为 exact/contains/regex: {mode!r}",
            }
        try:
            negate = self._normalize_negate(a)
        except ValueError as e:
            return {
                "type": "json_output",
                "layer": 3,
                "step": a.get("step"),
                "path": path,
                "mode": mode,
                "expected": None if expected is _MISSING else expected,
                "negate": a.get("negate", False),
                "pass": False,
                "error": str(e),
            }
        if path_missing:
            # fail-closed：路径缺失对任何比对 mode 都显式报错（negate 下也不
            # 放行——缺失属场景/产品缺陷，须可定位），不做内容比对
            return {
                "type": "json_output",
                "layer": 3,
                "step": a.get("step"),
                "path": path,
                "expected": None if expected is _MISSING else expected,
                "actual": None,
                "mode": mode,
                "pass": False,
                "error": (
                    f"路径 {path!r} 在 JSON 载荷中不存在（区别于显式 null；前缀"
                    f"某中段键为显式 null 时同样按此归因），无法与 expected 对比"
                ),
            }
        # fail-closed：比照 _assert_file_content 缺 expected 预检（None 是
        # 「未设置」哨兵非显式 null）——缺参时 exact 的 None==None 会把目标
        # 值为显式 null 的假通过计入裁决，contains 则滑进 str(None)="None"
        # 子串比对（验收期必填表 ASSERTION_REQUIRED_FIELDS 已登记 expected，
        # 此处兜住运行期自愈/绕过验收的调用路径）；空串仅拦 contains/regex
        # （`"" in str(actual)` 对任意 JSON 子树恒真、空正则恒匹配），exact
        # 空串对字符串子树是合法期望故放行（与 _assert_output_match /
        # _assert_file_content 的判空口径对齐）
        if expected is _MISSING or expected is None or (expected == "" and mode != "exact"):
            return {
                "type": "json_output",
                "layer": 3,
                "step": a.get("step"),
                "path": path,
                "expected": None if expected is _MISSING else expected,
                "mode": mode,
                "negate": negate,
                "pass": False,
                "error": "缺少 expected 字段",
            }
        # 匹配逻辑与 _match 共用单一实现；exact 走结构相等（JSON 值可非字符串，
        # 不做 str()/strip），与文本断言的 strip 语义以 exact_strip 开关区分；
        # contains/regex 以 json_text_normalize 走 _json_path_match_text 归一
        # （容器 json.dumps、bool/None 按 true/false/null），对齐 api 侧
        # json_path 子串匹配口径（code-review item 882af69cdb67）
        passed = self._match(
            actual, expected, mode, negate,
            exact_strip=False, json_text_normalize=True,
        )
        result = {
            "type": "json_output",
            "layer": 3,
            "step": a.get("step"),
            "path": path,
            "expected": expected,
            "actual": actual,
            "mode": mode,
            "pass": passed,
        }
        # 证据纪律（对齐 output_match 的 160 字符 snippet / file_content 与
        # api 侧的 [:200] 先例）：path 为空时 actual 是整棵解析文档、有 path
        # 时是任意 JSON 子树，而 cli_runner 侧 json 由完整 stdout 解析、上限
        # _RUN_JSON_PARSE_LIMIT 为 1MB——原样入结果会把最高 1MB 的 JSON 文本
        # 带进 report.json 与 judge 归因上下文。判定已基于完整值完成，仅对
        # 写入结果的 actual 截断（repr 后 200 字符 + truncated 标注）
        actual_repr = repr(actual)
        if len(actual_repr) > 200:
            result["actual"] = actual_repr[:200]
            result["actual_truncated"] = True
        return result
