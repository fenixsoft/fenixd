"""
engine.py — 验证引擎主控（Runner 插件化调度，design D1）

职责（纯调度，不含 per-kind 执行分支）：
  - 接收测试场景列表，规范化并按 kind 查注册表分派
  - 验收门收集：逐场景委托 Runner.validate（失败不启任何 Runner、不执行）
  - 按场景集实际出现的 kind **lazy setup/teardown**（纯 CLI/API 轮次不启浏览器）
  - 拓扑排序 + 信号量并行执行（每场景委托 Runner.execute）
  - 环境健全性门骨架：候选识别 → 整轮一次探针（探针本体委托 Runner）→ 批量降级
  - 场景状态判定 / 进度写盘 / 报告构建与保存

并行策略（默认）：
  - 拓扑排序：按 depends_on 声明分层层级
  - 同层并行：依赖已满足的场景通过 asyncio.gather + Semaphore 并发
  - 信号量控制：max_parallel 限制同时运行的场景数（默认5）
"""

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .fs_ops import atomic_write_json
from .path_safety import safe_component
from .runner import (
    VerifyRunner,
    RUNNER_REGISTRY,
    get_runner_class,
    determine_scenario_status,
    _NullLogger,
)
from .scenarios import TestScenario, VALID_KINDS
from .env_gate import (
    finalize_scenario_status,
    is_env_candidate,
    is_connection_error_candidate,
    is_blank_render_candidate,
    probe_http_health,
)

# 导入 Runner 模块触发注册（web→WebRunner / api→ApiRunner / cli→CliRunner）；
# 引擎只按注册表分派，新增 kind 仅需在此追加导入。
from .web_runner import WebRunner, locate_app_base_url  # noqa: F401,E402
from .api_runner import ApiRunner  # noqa: F401,E402
from .cli_runner import CliRunner  # noqa: F401,E402

# 终态失败档（code-review item 5867b3576e1f）：依赖失败传播判定
# （_execute_parallel）与报告状态计数（_build_report）共用的单点字面量，
# 新增失败档状态在此同步扩展，勿在调用点散落硬编码。
TERMINAL_FAILURE_STATUSES = ("fail", "error")


class VerifyEngine:
    """验证引擎主控（纯调度）。

    流程：
    1. 加载测试场景（从JSON或直接传入）
    2. 验收门（逐场景委托 Runner.validate）
    3. 按场景集实际 kind lazy setup（只 setup 出现过的 Runner）
    4. 拓扑排序 → 并行执行场景（每场景委托对应 Runner.execute）
    5. 环境健全性门（探针委托 Runner.probe_env）
    6. 汇总报告
    7. teardown 全部已 setup 的 Runner
    """

    def __init__(
        self,
        spec_name: str,
        project_root: Path,
        logger=None,
        config: Optional[dict] = None,
        scenario_root: Optional[Path] = None,
    ):
        self.spec_name = spec_name
        self.project_root = project_root
        self.logger = logger or _NullLogger()
        self.config = config or {}
        # 场景执行根：worktree 轮传入 serving worktree 根，CLI 步骤
        # 缺省 cwd 以此为准；None 时回退 project_root（无 worktree 轮）。
        # 簿记路径（verify-progress）仍固定 project_root，不受此影响。
        self.scenario_root = scenario_root
        self._runners: dict[str, VerifyRunner] = {}
        self._env_probe = None
        # 契约统一供给的实例 base_url（design D4/D2.3：验证开始时确定，
        # 传给各 Runner，取代 navigate 文本正则考古）。无实例形态为空串。
        self.base_url = ""

        # 并行度配置（容错口径同 escalation.py：脏值回退默认 5，
        # 下限 1——信号量计数为 0 会令并行池永久拿不到许可而挂死）
        verify_cfg = (config or {}).get("verify_engine") or {}
        if not isinstance(verify_cfg, dict):  # 段非 dict（str/list 等）时回退空段
            verify_cfg = {}
        try:
            raw_parallel = verify_cfg.get("max_parallel", 5)
            # bool 是 int 子类：int(True)=1 会把默认并行度 5 静默收紧为 1
            # （int(False)=0 再被下方 max(1, ...) 抬回 1），TypeError/ValueError
            # 均拦不住；显式排除（口径对齐 config.py 的整型归一），回退默认
            # 5 并 warning 留痕。
            if isinstance(raw_parallel, bool):
                self.logger.warning(
                    "verify_engine",
                    f"verify_engine.max_parallel 为布尔值 {raw_parallel!r}，回退默认 5",
                )
                raw_parallel = 5
            self.max_parallel = max(1, int(raw_parallel))
        except (TypeError, ValueError, OverflowError) as exc:
            # OverflowError：int(float('inf'))（如 JSON 合法值 1e999）；nan 走 ValueError
            # 留痕口径对齐上方布尔分支（code-review item ddbbcd2e35a2）：
            # 配置降档附原始值与异常类型，排查时可追溯。
            self.logger.warning(
                "verify_engine",
                f"verify_engine.max_parallel 非法值 {raw_parallel!r}"
                f"（{type(exc).__name__}），回退默认 5",
            )
            self.max_parallel = 5

        # 兼容旧访问点：web Runner 的浏览器管理器（未创建 web Runner 时为
        # None；测试/回退路径可直连注入假浏览器）。
        self.browser = None

    # ── Runner 分派 ───────────────────────────────────────────

    def _runner_for(self, kind: str) -> VerifyRunner:
        """按 kind 查注册表惰性创建 Runner（memoize）。

        调度器唯一的分派点：无 per-kind if/else 执行分支。
        """
        if kind not in self._runners:
            cls = get_runner_class(kind)
            if cls is None:
                raise ValueError(
                    f"场景 kind '{kind}' 未注册 Runner，"
                    f"支持: {', '.join(sorted(RUNNER_REGISTRY))}"
                )
            runner = cls(
                self.spec_name,
                self.project_root,
                self.logger,
                self.config,
                scenario_root=self.scenario_root,
            )
            if self.base_url:
                runner.base_url = self.base_url
            self._runners[kind] = runner
            if kind == "web":
                self.browser = runner.browser  # 兼容旧访问点
        else:
            # memoize 命中同样刷新 base_url（code-review item 502246108731）：
            # 与 run() 入口重置探针 memoize 的复用纪律对齐——引擎实例复用跑
            # 第二轮时，首轮注入的地址已 stale（首轮无实例为空串而复用轮有
            # 实例、两轮实例地址变化、或首轮有实例而复用轮无实例），按新建
            # 分支同口径重注入。此处无条件赋值：空串与新建分支 __init__ 缺省
            # 等价（各 Runner 对空 base_url 的改写/注入均为无害空操作——
            # cli _build_env 的 if base_url 守卫、api rewrite_origin 空串直
            # 返原 URL），「有→无」序列由此回落为空操作注入，复用 Runner
            # 不带旧地址执行（code-review item 2e5b7ffe9151）。
            self._runners[kind].base_url = self.base_url
        return self._runners[kind]

    # ── 主入口 ────────────────────────────────────────────────

    async def run(self, scenarios: list) -> dict:
        """主入口。

        Args:
            scenarios: TestScenario 对象列表 或 dict 列表
                       如果传入dict，会自动做 from_dict 转换

        Returns:
            report dict，结构:
            {
                "spec": str,
                "timestamp": iso8601,
                "summary": {total, passed, warnings, failed},
                "scenarios": [{...}, ...],
            }
        """
        # 探针 memoize 以单次 run 为界（code-review 5e779321cdad）：引擎实例
        # 被复用跑第二轮时不得套用上一轮的探针结论，入口先重置。
        self._env_probe = None

        # 规范化场景
        normalized = []
        # 验收错误清单提前到规范化期收集：dict 形态场景解析失败也走下方
        # 验收门同一出口打回 plan（code-review item 6e84d77a0f58）。
        acceptance_errors: list[str] = []
        for i, s in enumerate(scenarios):
            if isinstance(s, TestScenario):
                normalized.append(s)
            elif isinstance(s, dict):
                # 逐条捕获（对齐 load_scenarios 的解析容错）：畸形 dict
                # （如缺 id 键）若放任 from_dict 抛 KeyError，会穿出 run()
                # 不落报告、不写进度、不走「场景验收失败」打回通道。
                try:
                    normalized.append(TestScenario.from_dict(s))
                except Exception as e:
                    acceptance_errors.append(
                        f"场景[{i}] dict 解析失败: {type(e).__name__}: {e}"
                    )
            elif hasattr(s, "to_dict"):
                # 跨代际场景对象机械收编（admin 修 2026-12-03 docs-sync-gates）：
                # 常驻进程 _reload_verify_engine_modules 热重载会在验证轮入口
                # 重绑 TestScenario 类对象；并发验证轮在重载前装载的旧代际实例
                # 对本代类 isinstance 恒 False 且 type 名相同——落入下方 else
                # 被整批静默跳过，引擎以 0 场景产出「场景集为空」假环境错误
                # （实证：2026-12-03 docs-sync-gates 与 add-chain-signal-buckets
                # 并发验证轮，即 pipeline.py 窄竞窗注记 9a936cc6529d 的静默跳过
                # 变体，非异常变体）。凡携带 to_dict 的场景形对象一律收编：
                # 经 to_dict→from_dict 以本代类重建，走与 dict 分支同一解析
                # 容错与下方验收门出口，不弱化任何校验。
                self.logger.warning(
                    "verify_engine",
                    f"场景[{i}] 跨代际 TestScenario 对象（热重载类身份失配），"
                    "经 to_dict 重建收编",
                )
                try:
                    normalized.append(TestScenario.from_dict(s.to_dict()))
                except Exception as e:
                    acceptance_errors.append(
                        f"场景[{i}] 跨代际对象解析失败: {type(e).__name__}: {e}"
                    )
            else:
                self.logger.warning(
                    "verify_engine",
                    f"跳过非场景对象: {type(s).__name__}",
                )

        # ── 场景验收门（2026-08-28：相对 navigate 导致白屏整轮假失败）──
        # 验收失败不启动任何 Runner、不执行任何场景，返回带 env_error 的
        # 空报告，由 pm_engine 退回 plan 阶段重新生成（上限与反馈机制在调用方）。
        seen_ids: set[str] = set()
        for s in normalized:
            # id 形态守卫（code-review item 1905de7d8585）：id 为 dict/list
            # 等不可哈希形态（冻结文件被手工修坏）时，下方对 set 的成员判断
            # 先抛 TypeError 穿出 run()——不落报告、不走「场景验收失败」打
            # 回通道，且成员判断先于 validate_scenario 的 isinstance 守卫执
            # 行，绕开了该防线。非 str 直接归入验收错误打回 plan。
            if not isinstance(s.id, str):
                acceptance_errors.append(
                    f"场景 id 必须为字符串，收到 {type(s.id).__name__}"
                )
                # id 已坏时逐字段校验无法归位（validate_scenario 内
                # id.strip() 会再抛 AttributeError），整场景跳过即可。
                continue
            # 跨场景 id 查重：validate 仅单场景校验不查重，重复 id 会被
            # _execute_parallel 的 completed_ids 过滤静默剔除（后到者不执行、
            # 不进报告），导致场景漏验证，故在此打回 plan。
            if s.id in seen_ids:
                acceptance_errors.append(
                    f"场景'{s.id}' id 重复（场景集内 id 必须唯一）"
                )
            else:
                seen_ids.add(s.id)
            # kind 形态守卫（同 item 1905de7d8585）：非 str kind 对 set 求
            # 成员先抛 TypeError，交 validate_scenario 的同源守卫报
            # 「未知 kind」（消息保留原值），此处仅避免成员判断先行爆炸。
            if not isinstance(s.kind, str) or s.kind not in VALID_KINDS:
                acceptance_errors.extend(s.validate())
                continue
            if get_runner_class(s.kind) is None:
                # kind 合法但 Runner 未注册（如 cli/api 尚未实现）：属验收
                # 错误打回 plan，而非运行时崩溃。
                acceptance_errors.append(
                    f"场景'{s.id}' kind '{s.kind}' 未注册 Runner，"
                    f"支持: {', '.join(sorted(RUNNER_REGISTRY))}"
                )
                continue
            acceptance_errors.extend(self._runner_for(s.kind).validate(s))
        # 悬空依赖校验：须在 seen_ids 收集完整个场景集后进行——前向引用
        # （被依赖场景定义在后）合法，不能在单遍循环里逐个判定。引用不
        # 存在的 dep id 会让 _execute_parallel 的就绪判定永远不满足，落入
        # 「ready 为空 → 全部并发」兜底，声明的先后顺序被静默丢弃。
        for s in normalized:
            # depends_on 形态守卫（code-review item 1905de7d8585）：容器非
            # list（冻结文件被修坏成 str/int 等）会让迭代本身抛 TypeError、
            # 元素为 dict 等不可哈希形态会让下方成员判断抛 TypeError，均穿出
            # run()。容器非 list 已由 validate_scenario 报「必须为场景ID列
            # 表」，此处跳过避免重复记账；非 str 元素归入验收错误打回 plan。
            if not isinstance(s.depends_on, list):
                continue
            for dep in s.depends_on:
                if not isinstance(dep, str):
                    acceptance_errors.append(
                        f"场景'{s.id}' depends_on 元素必须为场景ID字符串，"
                        f"收到 {type(dep).__name__}"
                    )
                elif dep == s.id:
                    # 自依赖（code-review item 1c64a79fa74f）：场景自身 id 已
                    # 在 seen_ids 内，悬空校验拦不住；放行到执行期就绪判定
                    # all(dep in completed_ids) 永不满足，落入「ready 为空 →
                    # 全部并发」兜底，绕过资源组互斥与依赖失败传播——与悬空
                    # 依赖同口径在此打回 plan。
                    acceptance_errors.append(
                        f"场景'{s.id}' depends_on 自引用（场景不能依赖自身）"
                    )
                elif dep not in seen_ids:
                    acceptance_errors.append(
                        f"场景'{s.id}' depends_on 引用不存在的场景 id '{dep}'"
                        f"（场景集内不存在该 id）"
                    )
        # 循环依赖检测（code-review item debe778781c0）：验收门此前只拦自
        # 依赖与悬空依赖，A↔B 互环可过验收放行到执行期——_execute_parallel
        # 每轮就绪集为空且无依赖失败可摘时落入「ready 为空 → 全部并发」
        # 兜底，声明的先后顺序与资源组互斥语义被静默丢弃，结果非确定。
        # 与自/悬空依赖同口径在此打回 plan。成环判定只取合法边（str 且存
        # 在于场景集且非自引用）：坏形态边已被上方分支逐类记账，所指场景
        # 不可达，不参与成环以免与既有错误重复归因。
        valid_edges: dict[str, list[str]] = {sid: [] for sid in seen_ids}
        for s in normalized:
            if isinstance(s.id, str) and isinstance(s.depends_on, list):
                valid_edges[s.id] = [
                    dep
                    for dep in s.depends_on
                    if isinstance(dep, str) and dep != s.id and dep in seen_ids
                ]
        # 迭代 DFS 三色标记（白=未访/灰=在当前路径上/黑=已收尾）：检视到
        # 指向灰节点的边即环，path 从该节点首次出现处截取即环成员。用显式
        # 栈而非递归，免深链场景集（异常冻结文件）触发 RecursionError 穿出
        # run() 绕过打回通道。每条边只在其源节点灰期被检视一次，同一环不
        # 会因起点不同重复报两条。
        WHITE, GRAY, BLACK = 0, 1, 2
        color: dict[str, int] = {sid: WHITE for sid in valid_edges}
        found_cycles: list[list[str]] = []
        for root in valid_edges:
            if color[root] != WHITE:
                continue
            stack: list[tuple[str, int]] = [(root, 0)]  # [节点, 下一待检视出边下标]
            path: list[str] = []
            while stack:
                node, ei = stack[-1]
                if ei == 0:
                    color[node] = GRAY
                    path.append(node)
                if ei == len(valid_edges[node]):
                    path.pop()
                    color[node] = BLACK
                    stack.pop()
                    continue
                stack[-1] = (node, ei + 1)
                dep = valid_edges[node][ei]
                c = color.get(dep, BLACK)
                if c == GRAY and dep in path:
                    found_cycles.append(path[path.index(dep):])
                elif c == WHITE:
                    stack.append((dep, 0))
        for cycle in found_cycles:
            acceptance_errors.append(
                f"场景 depends_on 存在循环依赖: {' -> '.join(cycle + [cycle[0]])}"
                f"（环上场景互相等待、无法分层执行）"
            )
        if acceptance_errors:
            head = "; ".join(acceptance_errors[:5])
            more = f" 等 {len(acceptance_errors)} 项" if len(acceptance_errors) > 5 else ""
            msg = f"场景验收失败（{head}{more}）"
            self.logger.error("verify_engine", msg)
            return self._abort_with_env_error(msg, len(normalized))

        # add-verify-parallel-backoff / design D3：降档轮（inconclusive 重验
        # 由 pm_engine 以 `_verify_parallel_override` 覆盖 max_parallel 后置位
        # `_parallel_override_active`）日志附降档来源标记，时间轴可追溯
        # 「因连续 blocked-env 降档至并行度 N」。
        _backoff_mark = (
            "（inconclusive 降档）" if getattr(self, "_parallel_override_active", False) else ""
        )
        self.logger.info(
            "verify_engine",
            f"🚀 开始验证 '{self.spec_name}': "
            f"{len(normalized)} 个场景, 并行度={self.max_parallel}{_backoff_mark}",
        )

        # ── 零场景守卫（code-review item d0db195a72b0）────────────
        # 入参为空列表或全部条目落入规范化期 warning 跳过分支时 normalized
        # 为空：验收门零错误、kinds 空集，若放行到底会以 total=0 的全绿报告
        # 结算并写「验证完成」进度。上游防线（frozen contract 空集 aborted、
        # load_scenarios 拒非法）被绕过时（如直接构造 engine 调用）整轮验证
        # 会以全绿假象收场，此处兜底：复用验收失败同款出口产出 env_error
        # 报告，不结算为成功。
        if not normalized:
            msg = "场景集为空/全部条目无法解析（无可验证场景）"
            self.logger.error("verify_engine", msg)
            return self._abort_with_env_error(msg, len(normalized))

        # ── lazy setup：仅对场景集中实际出现的 kind 执行 ──
        kinds = {s.kind for s in normalized}
        setup_done: list[str] = []
        for kind in kinds:
            runner = self._runner_for(kind)
            try:
                await runner.setup()
            except BaseException as e:
                # Runner setup 失败（如 ApiRunner 依赖缺失）＝验证环境错误，
                # 不判 bug-found（design D2：lazy setup 与资源纪律）。
                # 此处早退绕过了执行路径的 finally teardown，已完成 setup 的
                # Runner（如已启动浏览器的 WebRunner）须先 best-effort 释放，
                # 否则常驻 daemon 内每轮此类失败都泄漏一个浏览器实例。
                # 捕获面取 BaseException 而非 Exception（code-review item
                # bfd801e5e73d）：await 期间的取消抛 CancelledError（
                # BaseException 子类），仅 except Exception 拦不住，先前已
                # setup 的 Runner（如已启动的浏览器与 playwright driver）
                # 会泄漏至进程退出；清理完成后对非 Exception 原样 re-raise，
                # 不吞取消、不伪造环境错误报告。
                # 失败 Runner 自身也纳入 best-effort（[*setup_done, kind]）：
                # _runner_for 已把它构造并 memoize 进 self._runners，其 setup
                # 可能已分配部分资源（如 WebRunner 已 await async_playwright()
                # .start() 启动 driver 进程后才在 chromium.launch 失败），不释
                # 放则常驻 daemon 内每轮 setup 失败都泄漏一份直至进程退出。
                # teardown 对半初始化实例有空值守卫（BrowserManager.stop 逐步
                # 容错），残余异常由同款 try/except 兜底为 warning。
                # 清理循环捕获面取 BaseException（code-review item
                # 875ee6d12e5d，与上方 setup 同款纪律）：二次 cancel /
                # gather 级联取消恰落在某个 teardown 的 await 上时
                # CancelledError（BaseException 子类）仅 except Exception
                # 拦不住，会中断剩余 Runner 的清理、泄漏已启动资源；记录后
                # 继续清理其余 Runner，全部清理完毕原样 re-raise 不吞取消。
                _cleanup_cancel: Optional[BaseException] = None
                for done_kind in [*setup_done, kind]:
                    try:
                        await self._runners[done_kind].teardown()
                    except BaseException as te:
                        self.logger.warning("verify_engine", f"Runner '{done_kind}' teardown 异常: {te}")
                        if not isinstance(te, Exception):
                            # 多个 kind 的清理同时被取消时保留首个取消异常
                            # （code-review item e94b4b433864）：后续取消多为
                            # 前序取消级联落在剩余 teardown await 上的次生效应，
                            # 不覆盖前序 CancelledError 的 traceback/__context__
                            # 链，后续取消以 debug 留痕。
                            if _cleanup_cancel is None:
                                _cleanup_cancel = te
                            else:
                                self.logger.debug(
                                    "verify_engine",
                                    f"Runner '{done_kind}' 二次取消，保留首个取消异常: "
                                    f"{type(te).__name__}: {te}",
                                )
                if _cleanup_cancel is not None:
                    raise _cleanup_cancel
                if not isinstance(e, Exception):
                    # 取消（CancelledError）等非 Exception：清理完毕即原样
                    # 抛出，交由上层按取消语义收场。
                    raise
                msg = f"验证环境错误: {kind} Runner 初始化失败: {e}"
                self.logger.error("verify_engine", msg)
                # 与验收失败路径对称：早退也落一条进度，覆盖上一轮残留的
                # 「验证完成」等陈旧内容，避免仪表盘与当轮实际状态不符
                # （code-review 6b80ad1277a0）。
                return self._abort_with_env_error(msg, len(normalized))
            setup_done.append(kind)

        # 执行起点进度（fix-verify-progress-granularity）：此前首个写点在批次
        # 完成，出题结束到首批 gather 完成之间进度文件不存在，进度条恒 0。
        self._write_progress(0, len(normalized), "开始执行")

        try:
            results = await self._execute_parallel(normalized)
            # ── 环境健全性门：场景结算后的统一后置分类（design D1）──
            # mock 环境断流时等待类超时整批假阴性，不能逐场景烧 token 重验。
            # 探针在该轮验证中只执行一次（首个候选场景触达即 memoize），
            # 候选场景按各自 kind 的探针结论结算：失联 → 降级 blocked-env。
            await self._post_classify_environment(results)
        finally:
            # teardown 捕获面取 BaseException（code-review item 875ee6d12e5d，
            # 与 setup 失败清理 item bfd801e5e73d 纪律对齐）：取消（含二次
            # cancel、gather 级联取消）恰落在某个 teardown 的 await 上时
            # CancelledError（BaseException 子类）仅 except Exception 拦不住，
            # 异常穿出循环后剩余 kind 的 Runner 不再 teardown——常驻 daemon
            # 内已启动的浏览器/playwright driver 泄漏至进程退出；非 Exception
            # 记录后继续清理其余 Runner，全部清理完毕原样 re-raise 不吞取消。
            _teardown_cancel: Optional[BaseException] = None
            for kind in kinds:
                try:
                    await self._runners[kind].teardown()
                except BaseException as e:
                    self.logger.warning("verify_engine", f"Runner '{kind}' teardown 异常: {e}")
                    if not isinstance(e, Exception):
                        # 多个 kind 的 teardown 同时被取消时保留首个取消异常
                        # （code-review item e94b4b433864）：后续取消多为前序
                        # 取消级联落在剩余 teardown await 上的次生效应，不覆盖
                        # 前序 CancelledError 的 traceback/__context__ 链，
                        # 后续取消以 debug 留痕。
                        if _teardown_cancel is None:
                            _teardown_cancel = e
                        else:
                            self.logger.debug(
                                "verify_engine",
                                f"Runner '{kind}' 二次取消，保留首个取消异常: "
                                f"{type(e).__name__}: {e}",
                            )
            if _teardown_cancel is not None:
                raise _teardown_cancel

        report = self._build_report(results)
        self._save_report(report)

        # 验证完成，进度更新到 100%
        total = report["summary"]["total"]
        self._write_progress(
            total,
            total,
            f"验证完成: {report['summary']['passed']}通过, "
            f"{report['summary']['failed']}失败, "
            f"{report['summary']['errors']}错误",
        )

        return report

    # ── 并行执行引擎 ───────────────────────────────────────────

    async def _execute_parallel(self, scenarios: list[TestScenario]) -> list[dict]:
        """按依赖关系分层，同层场景通过信号量控制的并发池并行执行。

        每个场景按 kind 分派给对应 Runner.execute（调度器零 kind 分支）。
        依赖失败传播（code-review c240f974ba21）：依赖场景终态为 fail/error
        时下游不再照常执行——合成 blocked-env 跳过结果（非产品归因），避免
        夹具链断裂在缺失夹具状态下级联出连锁伪失败。
        """
        semaphore = asyncio.Semaphore(self.max_parallel)
        results: list[dict] = []
        completed_ids: set[str] = set()
        # 终态为 fail/error 的场景 id（含被级联跳过者）：依赖失败传播判定源
        failed_ids: set[str] = set()
        remaining = list(scenarios)
        batch_num = 0
        done_count = 0  # 逐场景完成计数（fix-verify-progress-granularity）
        total = len(scenarios)
        # 资源组互斥（evo-add-verify-scenario-resource-mutex 1.2）：scenario_id
        # → 同组在飞互斥顺延批次数。等待发生在 Runner.execute 启动之前（defer
        # 只挪批），步骤级等待计时均从 execute 内部起步——等待不计入场景超时。
        mutex_waits: dict[str, int] = {}

        while remaining:
            # 找出所有依赖已满足的场景
            ready = [s for s in remaining if all(dep in completed_ids for dep in s.depends_on)]

            # ── 依赖失败传播（code-review c240f974ba21）──────────────
            # completed_ids 只表达「已执行完」不区分成败：依赖场景（多为
            # seed/mock 夹具提供方）失败后，下游若照常执行会在夹具缺失
            # 状态下连锁失败，judge 易把连锁失败误归因为产品缺陷。此处把
            # 依赖失败的下游从本批摘出：不执行、直接合成 blocked-env 结果
            # （复用既有非产品归因状态——计入 warnings、judge 免失败分类
            # 强检、escalation 仅在全批无真实失败时才触发 inconclusive），
            # 并以 dependency_skipped/skipped_depends_on 标注级联来源；
            # 被跳过场景同样记入 failed_ids，使跨层级联（C→B→A）逐层传播。
            dep_skipped: list[tuple[TestScenario, list[str]]] = []
            runnable: list[TestScenario] = []
            for s in ready:
                broken = [dep for dep in s.depends_on if dep in failed_ids]
                if broken:
                    dep_skipped.append((s, broken))
                else:
                    runnable.append(s)

            for s, broken in dep_skipped:
                completed_ids.add(s.id)
                failed_ids.add(s.id)
                done_count += 1
                self._write_progress(
                    done_count, total, f"已完成 {done_count}/{total}（{s.id}，依赖失败跳过）"
                )
                self.logger.warning(
                    "verify_engine",
                    f"场景'{s.id}'依赖的场景失败（{', '.join(broken)}），"
                    f"跳过执行（依赖失败传播，非产品归因）",
                )
                skipped_result = {
                    "scenario_id": s.id,
                    "description": s.description,
                    "kind": s.kind,
                    "status": "blocked-env",
                    "error": (
                        f"依赖场景失败，未执行: {', '.join(broken)}"
                        f"（依赖失败传播，非本场景产品缺陷）"
                    ),
                    "step_results": [],
                    "assertion_results": [],
                    "visual_results": [],
                    "screenshots": [],
                    "dependency_skipped": True,
                    "skipped_depends_on": broken,
                }
                # 互斥顺延记账回填（code-review item b8605286841f）：合成结果
                # 不经过批次收尾的统一附加段，此前被资源组互斥顺延过的场景若
                # 不在此回填，_build_report 的 deferred_total 将丢失其顺延批次
                # 数。键形态照收尾段口径：仅被顺延过的场景才带键（值为 0 不落键）。
                if s.id in mutex_waits:
                    skipped_result["mutex_waited"] = True
                    skipped_result["mutex_wait_batches"] = mutex_waits[s.id]
                # 与批次收尾统一附加段对齐（item 7933ab1e041a）：合成结果同样
                # 带 resource_group/parallel_context，防 _build_report 的
                # resource_mutex 段在全批仅剩依赖跳过场景带资源组时整段丢失。
                # 合成时点先于批号自增与实测并行度计算：batch 取 +1 对齐收尾段
                # 自增后的批号口径；场景未执行、无同窗证据，peers/observed_parallel
                # 记空与 0。
                if s.resource_group:
                    skipped_result["resource_group"] = s.resource_group
                skipped_result["parallel_context"] = {
                    "batch": batch_num + 1,
                    "peers": [],
                    "observed_parallel": 0,
                }
                results.append(skipped_result)

            # ── 资源组在飞互斥（evo-add-verify-scenario-resource-mutex 1.2）──
            # 同 resource_group 场景在飞互斥：本批已接受某组场景时，同组其余
            # ready 场景顺延到下一批。defer 只挪批不改判失败归因——场景留在
            # remaining，下轮就绪判定自然重入。组名空 = 不受限，无组场景直接
            # 接受（扫描零改写、零开销）。批首场景的组必不在空集内 → 每批至少
            # 接受一个场景，无活锁。
            if runnable:
                inflight_groups: set[str] = set()
                accepted: list[TestScenario] = []
                deferred_now: list[TestScenario] = []
                for s in runnable:
                    grp = s.resource_group
                    if grp and grp in inflight_groups:
                        mutex_waits[s.id] = mutex_waits.get(s.id, 0) + 1
                        deferred_now.append(s)
                    else:
                        if grp:
                            inflight_groups.add(grp)
                        accepted.append(s)
                if deferred_now:
                    self.logger.info(
                        "verify_engine",
                        f"⏳ 资源组互斥: {len(deferred_now)} 个同组场景顺延下一批"
                        f"（{', '.join(s.id for s in deferred_now)}；"
                        f"在飞组: {', '.join(sorted(inflight_groups))}）",
                    )
                runnable = accepted
                ready = runnable
            elif dep_skipped:
                # 本批全部为依赖失败跳过（进度与 completed_ids 均已推进）：
                # 上方合成结果已按收尾段自增口径写 batch=batch_num+1，该批号
                # 已被本批跳过条目占用，此处必须同步推进 batch_num 再回循环头
                # ——否则下一真实批次自增后取同一批号，连续多个独占批次相互
                # 之间也复用同号，跨执行窗口撞号污染豁免复核归因的 batch 同窗
                # 证据（item b13d4b9a9b70）。
                batch_num += 1
                remaining = [s for s in remaining if s.id not in completed_ids]
                continue
            else:
                # 悬空与循环依赖均已在验收门打回（循环检测 item debe778781c0），
                # 正常路径走到这里不可达；保留兜底属纵深防御（如绕过 run()
                # 验收段直接构造引擎调用的场景）：就绪集为空只能全部并发
                # 执行——声明的依赖顺序在此被丢弃，是防线漂移的最后兜底。
                ready = remaining

            batch_num += 1
            # 实测并行度 = min(并行槽, 本批接受数)：批内 gather 逐个即取槽，
            # 同批在飞上界即此值（互斥 defer 发生在批次划分期，不产生批内等待）。
            batch_observed = min(self.max_parallel, len(ready))
            self.logger.info(
                "verify_engine",
                f"📦 批次{batch_num}: 并行执行 {len(ready)} 个场景"
                f"（实测并行度={batch_observed}）",
            )

            async def run_one(scenario: TestScenario) -> dict:
                nonlocal done_count
                async with semaphore:
                    try:
                        runner = self._runner_for(scenario.kind)
                        return await runner.execute(scenario)
                    finally:
                        # 逐场景完成即写进度（含异常路径，fix-verify-progress-granularity）：
                        # 批次级写点对无依赖场景集退化成「结尾一次性」（0→100% 跳变
                        # 根因 2）。事件循环单线程，done_count 递增与写文件间无 await。
                        done_count += 1
                        # [fenix-ignore:bf90f74e9d08] 写盘刻意保持事件循环内同步：
                        # 「逐场景完成写点对同批兄弟场景即时可见」是
                        # fix-verify-progress-granularity 固化的行为契约
                        # （tests/test_verify_progress_granularity.py 实测回归失败
                        # 证实 to_thread 化后 c2 开跑时观察到 done=0）；毫秒级同步
                        # 写盘是已接受取舍，异步化修复风险更大。
                        self._write_progress(
                            done_count, total, f"已完成 {done_count}/{total}（{scenario.id}）"
                        )

            batch_results = await asyncio.gather(
                *[run_one(s) for s in ready],
                return_exceptions=True,
            )

            for i, r in enumerate(batch_results):
                sid = ready[i].id
                completed_ids.add(sid)
                # 非 dict 结果与异常同口径降级（code-review item 687043281817）：
                # Runner.execute 契约回归返回 None/list 等时，下方 r.get("status")
                # 会抛 AttributeError 穿出结算循环与 run()（finally teardown 已
                # 完成，报告不落盘、进度不写），故并入既有合成 error 分支降级为
                # 单场景 error 档。含 CancelledError，防异常对象漏进结果集。
                if isinstance(r, BaseException) or not isinstance(r, dict):
                    failed_ids.add(sid)
                    if isinstance(r, BaseException):
                        self.logger.error("verify_engine", f"场景'{sid}'异常: {r}")
                    else:
                        self.logger.error(
                            "verify_engine",
                            f"场景'{sid}'返回非 dict 结果({type(r).__name__})，按 error 档结算: {r!r}",
                        )
                    r = {
                        "scenario_id": sid,
                        "description": ready[i].description,
                        "kind": ready[i].kind,
                        "status": "error",
                        "error": repr(r),
                        "step_results": [],
                        "assertion_results": [],
                        "visual_results": [],
                        "screenshots": [],
                    }
                else:
                    # 依赖失败传播判定源：终态 fail/error 的 id 记入 failed_ids
                    # （warning 属非失败档，不阻断下游，与验收门语义一致）
                    if r.get("status") in TERMINAL_FAILURE_STATUSES:
                        failed_ids.add(sid)
                # evo-add-verify-scenario-resource-mutex 1.2/2.2：同窗并行上下文
                # （batch/peers/observed_parallel，豁免条目复核归因的确定性证据
                # 源，正常与异常合成路径统一附加）与互斥等待标记（仅被顺延过的
                # 场景）——全部新键承载，既有结果键不动。
                grp = ready[i].resource_group
                if grp:
                    r["resource_group"] = grp
                if sid in mutex_waits:
                    r["mutex_waited"] = True
                    r["mutex_wait_batches"] = mutex_waits[sid]
                r["parallel_context"] = {
                    "batch": batch_num,
                    "peers": [o.id for o in ready if o.id != sid],
                    "observed_parallel": batch_observed,
                }
                results.append(r)

            # 批次收尾不再重复写进度：批次内每个场景的逐场景写点已覆盖

            remaining = [s for s in remaining if s.id not in completed_ids]

        return results

    # ── 状态判定（跨 kind 共用，design D3）──────────────────────

    def _determine_scenario_status(
        self,
        step_results: list[dict],
        assertion_results: list[dict],
        visual_results: list[dict],
    ) -> str:
        """判定场景整体状态（兼容访问点，委托 runner.determine_scenario_status）。"""
        return determine_scenario_status(step_results, assertion_results, visual_results)

    # ── 环境健全性门（design D1/D2）───────────────────────────

    async def _post_classify_environment(self, results: list[dict]) -> dict:
        """对全部场景结果做统一后置分类：候选场景 → 环境探针 → blocked-env。

        - 候选 = 场景 status==fail 且满足 env_gate 三类判据之一的析取
          （判据单一来源见 core/verify_engine/env_gate.py）：
          is_env_candidate（mock_api 步骤 + 纯等待超时失败）/
          is_connection_error_candidate（http_request、sse_connect 步骤
          error_type==connection_failed）/ is_blank_render_candidate（步骤
          显式 first_frame_ok is False，白屏渲染）。
        - 探针只跑一次（本方法入口即整轮验证的首次触达），结果 memoize 在
          self._env_probe，供候选场景共享。探针健康 → 维持 fail。
        - 探针失联 → 候选降级为 blocked-env（按各 kind 的探针结论逐组结算）。

        Returns:
            {"probe_healthy": bool, "blocked_env": int, "probe_detail": str}
        """
        # 候选先按 status=="fail" 过滤：is_env_candidate/is_blank_render_
        # candidate 的契约即「调用方须确保场景 status==fail」，与
        # finalize_scenario_status 的结算口径一致——非失败档（error/warning）
        # 残留等待超时类步骤失败时不得触发探针或计入候选（code-review 0ab1506306cc）。
        candidates = [
            r
            for r in results
            if r.get("status") == "fail"
            and (
                is_env_candidate(r)
                or is_connection_error_candidate(r)
                or is_blank_render_candidate(r)
            )
        ]
        if not candidates:
            self._env_probe = {"healthy": True, "detail": "无候选场景，跳过探针"}
            return {
                "probe_healthy": True,
                "blocked_env": 0,
                "probe_detail": self._env_probe["detail"],
            }

        # 首个候选触达时执行探针（整轮一次）
        if not getattr(self, "_env_probe", None):
            self._env_probe = await self._run_environment_probe(candidates)

        probe = self._env_probe
        overall_healthy = bool(probe.get("healthy", True))
        per_kind = probe.get("per_kind") or {}
        blocked_env = 0
        # 本轮真被降级（原 status==fail → blocked-env）的上游 id：依赖失败
        # 传播下游口径统一标注的判定源（code-review item 38d274684a9a）。
        downgraded_ids: set[str] = set()
        for r in results:
            # 混合 kind 候选集按各自 kind 的探针结论结算（逐组套用，避免
            # 单一探针裁决全部候选）；该 kind 未单独探针时回落整轮汇总结论。
            kind_probe = per_kind.get(r.get("kind", "web"))
            healthy = (
                bool(kind_probe.get("healthy", True)) if kind_probe else overall_healthy
            )
            detail = (
                kind_probe.get("detail", "") if kind_probe else probe.get("detail", "")
            )
            effective = finalize_scenario_status(r, healthy)
            if effective == "blocked-env":
                # 赋值前判定原档位：预先 blocked-env 的合成跳过结果
                # （dependency_skipped）非本次降级——整体保持原样，不盖
                # env_blocked/env_probe_detail、不进 blocked_env 计数，
                # 也不进 downgraded_ids（code-review item 21f569cf2b7a）。
                was_fail = r.get("status") == "fail"
                if was_fail:
                    r["status"] = "blocked-env"
                    r["env_blocked"] = True
                    if is_blank_render_candidate(r):
                        # 白屏候选降级（B1）不依赖探针结论：降级依据自含在
                        # 结果内并落来源标记，探针明细降为附注拼接保留——
                        # 避免探针健康时「连通」原文明细与 blocked-env
                        # 字面互相矛盾（code-review item 1b6109034ca9）。
                        r["blank_render_blocked"] = True
                        probe_note = f"；探针明细: {detail}" if detail else ""
                        r["env_probe_detail"] = (
                            f"探针{'健康' if healthy else '失联'}，"
                            "降级依据为首帧渲染失败（白屏候选，不依赖探针结论）"
                            f"{probe_note}"
                        )
                    else:
                        # 探针失联降级：维持现口径写探针原文明细。
                        r["env_probe_detail"] = detail
                    blocked_env += 1
                    downgraded_ids.add(str(r.get("scenario_id", "")))

        # 依赖失败传播下游口径统一（code-review item 38d274684a9a）：上游
        # fail 在此被降级 blocked-env 后，_execute_parallel 合成的下游跳过
        # 结果 error 文案仍断言「依赖场景失败，未执行」，归因表述与上游
        # 最终定性矛盾，judge/人工需二次核对两字段才能还原真相。此处向
        # 级联链条上的下游追加结构化标注 upstream_blocked_env（沿
        # skipped_depends_on 闭包传递，覆盖多级级联），供判读方直接识别
        # 「依赖失败实为环境阻塞」；不改写既有文案——归一化管道的依赖级
        # 联同文豁免依赖该文案逐字相同（tests 已钉），文案层失真由标注补偿。
        if downgraded_ids:
            changed = True
            while changed:
                changed = False
                for d in results:
                    if not d.get("dependency_skipped") or d.get("upstream_blocked_env"):
                        continue
                    if any(
                        dep in downgraded_ids
                        for dep in (d.get("skipped_depends_on") or [])
                    ):
                        d["upstream_blocked_env"] = True
                        downgraded_ids.add(str(d.get("scenario_id", "")))
                        changed = True

        self.logger.info(
            "verify_engine",
            f"环境健全性门: 候选={len(candidates)}, 探针={'健康' if overall_healthy else '失联'}, "
            f"blocked-env={blocked_env} — {probe.get('detail', '')}",
        )
        return {
            "probe_healthy": overall_healthy,
            "blocked_env": blocked_env,
            "probe_detail": probe.get("detail", ""),
        }

    async def _run_environment_probe(self, candidates: list[dict]) -> dict:
        """环境健全性探针：探针本体委托 Runner.probe_env（整轮一次）。

        按候选场景的 kind 分组分别探针（web 优先），各 kind 结论独立记录在
        per_kind，混合 kind 候选集互不套用对方结论（code-review d1441fc08f76）；
        汇总 detail 标注结论来源 kind 供 judge 判别。无 Runner 可探时（测试
        直连注入浏览器等回退路径）落回 _fallback_environment_probe。
        """
        kinds = []
        for c in candidates:
            k = c.get("kind", "web")
            if k not in kinds:
                kinds.append(k)
        kinds.sort(key=lambda k: 0 if k == "web" else 1)
        runners = getattr(self, "_runners", {})
        per_kind: dict = {}
        for kind in kinds:
            runner = runners.get(kind)
            if runner is None:
                continue
            sub = [c for c in candidates if c.get("kind", "web") == kind]
            # 探针异常兜底（code-review item f76556b99512）：VerifyRunner 契约
            # 仅以 docstring 约定 probe_env「返回不抛」，新增 Runner 或既有实现
            # 回归一旦抛错会穿出 run()——run() 对 _post_classify_environment 的
            # 包裹只有 finally 没有 except，整轮已执行结果既不落 report.json 也
            # 不写进度。按 probe_env 的保守语义降级：判健康 + WARNING 留痕，
            # 不让探针异常击穿已完成的执行结果。
            try:
                per_kind[kind] = await runner.probe_env(sub)
            except Exception as e:
                self.logger.warning(
                    "verify_engine",
                    f"环境探针 kind '{kind}' 抛异常，按保守口径判健康继续: "
                    f"{type(e).__name__}: {e}",
                )
                per_kind[kind] = {
                    "healthy": True,
                    "detail": f"探针异常（{type(e).__name__}），保守判健康",
                }
        if not per_kind:
            # 回退探针同款兜底（code-review item 5b7c3b8b98ce）：per_kind 为空
            # 走 _fallback_environment_probe 时 locate_app_base_url 与 to_thread
            # 调用无 runner.probe_env 的 try/except 保护，该函数抛异常会穿出
            # _post_classify_environment——run() 对其只有 finally 没有 except，
            # 整轮已执行结果既不落 report.json 也不写进度。按 probe_env 的保守
            # 语义降级：判健康 + WARNING 留痕，不让探针异常击穿已完成的执行结果。
            try:
                return await self._fallback_environment_probe(candidates)
            except Exception as e:
                self.logger.warning(
                    "verify_engine",
                    f"回退环境探针抛异常，按保守口径判健康继续: "
                    f"{type(e).__name__}: {e}",
                )
                return {
                    "healthy": True,
                    "detail": f"探针异常（{type(e).__name__}），保守判健康",
                }
        # 汇总：overall 取各 kind 探针的合取（任一失联即整轮判失联的保守
        # 口径），per-kind 差异由 _post_classify_environment 精确套用。
        healthy = all(p.get("healthy", True) for p in per_kind.values())
        detail = "；".join(
            f"{kind} 探针: {p.get('detail', '')}".strip(": ").strip()
            for kind, p in per_kind.items()
        )
        return {"healthy": healthy, "detail": detail, "per_kind": per_kind}

    async def _fallback_environment_probe(self, candidates: list[dict]) -> dict:
        """回退探针（无 Runner 可探：测试直连注入浏览器等路径）。

        与 WebRunner.probe_env 同语义（HTTP 连通 + 推流检查），供引擎在
        无 web Runner 的兼容形态下保持既有行为。
        """
        base = getattr(self.browser, "base_url", "") if self.browser else ""
        detail = ""
        healthy = True
        if not base and self.project_root:
            base = locate_app_base_url(candidates, logger=self.logger)
        if base:
            # 线程池执行：probe_http_health 为同步阻塞探测（最坏 3×2s），避免卡死事件循环
            healthy = await asyncio.to_thread(probe_http_health, base, timeout=2.0)
            detail = f"HTTP 探测 {base}: {'连通' if healthy else '失联'}"
        if healthy and self.browser and getattr(self.browser, "is_extension_project", False):
            try:
                from .web_runner import _probe_web_push

                push_ok = await _probe_web_push(self.browser)
                healthy = healthy and push_ok
                detail += f"；推流{'正常' if push_ok else '中断'}"
            except Exception as e:
                self.logger.debug("verify_engine", f"推流检查不可用，跳过: {e}")
        return {"healthy": healthy, "detail": detail.strip("；")}

    def _locate_app_base_url(self, candidates: list[dict]) -> str:
        """从候选场景的 navigate 步骤定位被测应用入口（兼容访问点）。"""
        return locate_app_base_url(candidates, logger=self.logger)

    # ── 报告生成 ───────────────────────────────────────────────

    def _build_report(self, scenario_results: list[dict]) -> dict:
        """构建最终验证报告。"""
        total = len(scenario_results)
        # status 键用 .get 防御口径（code-review item 2b1f9f814006）：与
        # _execute_parallel 的结算口径（r.get("status")）对齐——验收门只校验
        # 场景定义、不校验 Runner 结果形状，Runner.execute 返回缺 status 键的
        # 结果时直接下标会抛 KeyError 穿出 run()（此时 teardown 已完成、报告
        # 无法落盘）；缺键或取值非任何约定档位的畸形结果在此归入 errors 分档
        # （保守判失败而非静默放行，保证 total 恒等于各分档之和，code-review
        # item 18ccbdcf225b、ea075c9a39e5）。
        passed = sum(1 for r in scenario_results if r.get("status") == "pass")
        warnings = sum(1 for r in scenario_results if r.get("status") == "warning")
        # 终态失败档计数与依赖失败传播判定共用 TERMINAL_FAILURE_STATUSES
        # （code-review item 5867b3576e1f）：按状态名累计为 dict（code-review
        # item d97cec2ff662），不按序解包——新增失败档只扩展常量本身，本处
        # 不受档位数约束；报告 summary 键 failed/errors 与档位 fail/error
        # 的映射在此显式落定（get 兜底 0，档位被移除时对应结果经下方
        # legal_tiers 反选仍保守归入 errors）。
        failure_counts = {
            st: sum(1 for r in scenario_results if r.get("status") == st)
            for st in TERMINAL_FAILURE_STATUSES
        }
        failed = failure_counts.get("fail", 0)
        errors = failure_counts.get("error", 0)
        # 兜底档按取值反选（code-review item ea075c9a39e5）：缺 status 键
        # （get 得 None）或取值不在任何约定分档（None/空串/Runner 契约回归的
        # 未知值）都计入 errors，分档和与 total 对账一致，不再出现 total >
        # 分档和的缺口
        legal_tiers = ("pass", "warning", "blocked-env", *TERMINAL_FAILURE_STATUSES)
        errors += sum(
            1 for r in scenario_results if r.get("status") not in legal_tiers
        )
        blocked_env = sum(1 for r in scenario_results if r.get("status") == "blocked-env")

        # blocked-env 计入 warning 统计而非 fail（spec verify-environment-sanity-gate），
        # 并以独立 blocked_env 字段供放行门禁换算（旧 report 无该字段读为 0）。
        warnings += blocked_env

        report = {
            "spec": self.spec_name,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            # add-verify-parallel-backoff / design D3：所有轮都写有效并行度
            # （正常轮=配置值，降档轮=override 值），降档语义由值与配置值的差
            # + 启动日志降档标记承载，不新增布尔键。测试经 object.__new__
            # 轻量构造绕过 __init__ 时不带 max_parallel，容错回退配置默认 5。
            "effective_parallel": getattr(self, "max_parallel", 5),
            "summary": {
                "total": total,
                "passed": passed,
                "warnings": warnings,
                "failed": failed,
                "errors": errors,
                "blocked_env": blocked_env,
            },
            "scenarios": scenario_results,
        }
        # evo-add-verify-scenario-resource-mutex 1.2：互斥等待标记与实测并发
        # 用新键 resource_mutex 承载（deferred_total=全轮同组顺延累计批次数、
        # observed_parallel=全轮最大批实测并发），既有顶层 effective_parallel
        # 语义不变。仅当本轮存在资源组标记场景时写入：未标记轮 report 顶层
        # 零新增键，与既有行为完全一致。
        if any(r.get("resource_group") for r in scenario_results):
            observed = [
                r["parallel_context"]["observed_parallel"]
                for r in scenario_results
                if isinstance(r.get("parallel_context"), dict)
                and type(r["parallel_context"].get("observed_parallel")) is int
            ]
            report["resource_mutex"] = {
                "deferred_total": sum(
                    int(r.get("mutex_wait_batches", 0)) for r in scenario_results
                ),
                "observed_parallel": (
                    max(observed) if observed else getattr(self, "max_parallel", 5)
                ),
            }
        return report

    @staticmethod
    def _safe_component(name: str) -> str:
        """路径成分净化（code-review item 0f903db272c3）：与 browser.screenshot
        对 scenario.id 的同款纪律——拼入 verify-progress 路径前先净化成分，
        spec_name 含分隔符或点成分时经 f-string 拼接会写到预期目录之外
        （正常 kebab-case spec 目录名不受影响）。已覆盖成分：分隔符 ``/``
        与 ``\\``、NUL 替换为下划线；剥除空白后为空或全由 ``.`` 组成的
        成分（含 ``.`` / ``..``）归一为下划线。实现下沉 path_safety 共用
        （code-review items baf2a275da81/7e764b3f6b50：judge_files 与
        scenario_static_check 同口径净化，不再各自复刻正则）。
        """
        return safe_component(name)

    def _write_progress(self, done: int, total: int, current: str):
        """写入实时进度文件，供仪表盘读取。

        与旧版 verifier agent 写入的格式兼容：
        {"total": N, "done": D, "current": "描述"}
        """
        safe_name = self._safe_component(self.spec_name)
        progress_path = self.project_root / ".fenix" / "verify-progress" / f"{safe_name}.json"
        progress = {
            "total": total,
            "done": done,
            "current": current,
        }
        # 原子写（code-review item 4897aa6ba94f，对齐 regression._atomic_write
        # 的 mkstemp+os.replace 范式）：进度文件随每个场景完成高频重写，裸
        # open("w") 原地截断会让并发读取侧（dashboard/质量门）读到半截 JSON。
        # 正文下沉共享实现 fs_ops.atomic_write_json（code-review item
        # 24106d6108e2）；进度文件保持原无缩进形态，统一后新增的目录 fsync
        # 属口径收敛的可接受增强。
        try:
            # mkdir 一并纳入兜底（对齐 _save_report 与下方写盘段的「非致命」
            # 口径）：磁盘满/权限等 OSError 若穿出，会把 run() 的「验收失败
            # 打回 plan」等出口变成未捕获异常，run_one finally 中抛出更会吞
            # 掉 runner.execute 的正常结果、令场景被误记为 error。
            progress_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_json(
                progress_path,
                progress,
                tmp_prefix=f".{progress_path.name}.",
                tmp_suffix=".tmp",
                indent=None,
            )
        except Exception as e:
            self.logger.debug("verify_engine", f"进度文件写入失败（非致命）: {e}")

    def _save_report(self, report: dict):
        """将报告写入磁盘（mkstemp+os.replace 原子替换，防并发读侧撕裂）。

        写盘失败不向调用方抛出（code-review item 94bb0ab6bda3）：调用时全部
        场景已执行完、teardown 已完成，结果只存在于传入的 report 对象，异常
        穿出 run() 会把整轮验证结果替换成未捕获异常（验收失败早退路径还会把
        「打回 plan」通道变成 run 崩溃）。容错口径对齐 _write_progress：
        记日志留痕，保证 run() 恒返回报告对象。
        """
        try:
            # 同款净化（code-review item 0f903db272c3，见 _safe_component）
            report_dir = (
                self.project_root
                / ".fenix"
                / "verify-progress"
                / self._safe_component(self.spec_name)
            )
            report_dir.mkdir(parents=True, exist_ok=True)
            report_path = report_dir / "report.json"
            # 原子写（code-review item 4897aa6ba94f，同 _write_progress）：正文
            # 下沉共享实现 fs_ops.atomic_write_json（code-review item
            # 24106d6108e2），统一后新增的目录 fsync 属口径收敛的可接受增强。
            atomic_write_json(
                report_path,
                report,
                tmp_prefix=f".{report_path.name}.",
                tmp_suffix=".tmp",
            )
        except Exception as e:
            self.logger.error(
                "verify_engine",
                f"报告写盘失败（非致命，本轮结果仅在内存中，未落 report.json）: {e}",
            )
            return
        self.logger.info(
            "verify_engine",
            f"📊 报告已保存: {report_path}",
        )

    def _abort_with_env_error(self, msg: str, total: int) -> dict:
        """env_error 早退的公共出口：写进度、建报告、落盘并返回。

        验收失败、零场景守卫、Runner setup 失败三处早退共用同一尾部序列
        （code-review item 9d46aaa98972，同 fs_ops.atomic_write_json 的收敛
        先例）；各调用点保留差异化日志与 teardown 后改调本方法。total 为
        本轮场景总数，进度以 0 写入以覆盖上一轮残留内容（code-review
        6b80ad1277a0）。
        """
        self._write_progress(0, total, msg)
        report = self._build_report([])
        report["env_error"] = msg
        self._save_report(report)
        return report
