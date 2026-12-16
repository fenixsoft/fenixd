"""
cli_runner.py — CliRunner：subprocess 驱动的 CLI 场景执行（spec verify-runner-engine PR3）

步骤（限 cli 词表）：``run``——command（字符串=经 shell 执行、列表=argv
直接执行，与 prepare 解析约定同源）、cwd（相对验证树根）、env（值支持
{env:VAR} 插值）、stdin、timeout、as（命名结果）。

CLI 特异执行语义（与 web「失败即中断」唯一的分歧点，design D3）：
  - **非零退出码不判步骤失败**：错误路径测试的正常预期，结果照常记录
    （exit_code/stdout/stderr），由 exit_code 断言仲裁
  - **超时强杀 = 步骤失败**：hang 本身是要抓的缺陷；杀整个进程组防孤儿子进程
  - **信号死亡 = error**：被信号终止（如段错误）判 error 而非 fail，
    不进 product-bug 管道——仅 argv 形态成立；shell 形态被监控的是 shell，
    内部命令信号死亡只体现为 shell 退出码 128+n，走非零退出码不判失败
    路径、由 exit_code 断言仲裁；argv 二进制不存在（FileNotFoundError）、
    cwd 目录不存在同判 error
  - 环境注入：``FENIX_VERIFY_BASE_URL`` / ``FENIX_VERIFY_PORT`` 自动注入且
    框架值优先——场景 env 中同名变量被框架值覆盖（防 stale 地址事故同一
    防护逻辑，design D4）；无实例形态下注入为空操作
  - 证据纪律：stdout/stderr 捕获超过 64KB 截断并带截断标记；
    场景结果 screenshots/visual_results 恒为空列表
"""

import asyncio
import json
import math
import os
import signal
from pathlib import Path
from urllib.parse import urlparse

from ._evidence import _EVIDENCE_LIMIT, _truncate, _interpolate_env  # 共享证据工具（符号出口保持）
from .runner import VerifyRunner, register_runner, determine_scenario_status
from .cli_assertions import CliAssertionRunner
from .scenarios import MAX_STEP_TIMEOUT, validate_scenario
from ..proc_utils import guard_killpg
from core.platform import api as pal  # 5.2 spawn_detached_async 消费

DEFAULT_RUN_TIMEOUT = 60.0

# run 步骤输出读入硬上限（比照 api_runner 的 _RESPONSE_READ_LIMIT 口径，读入侧，
# 独立于解析侧 _RUN_JSON_PARSE_LIMIT 与证据侧 64KB 截断）：失控命令（如持续刷
# 日志的进程）在超时窗口内可产出 GB 级输出，无上限 slurp 会全量驻留内存放大
# OOM 风险（code-review item cba7e5aca858）。
_OUTPUT_READ_LIMIT = 8 * 1024 * 1024
# JSON 解析侧上限（比照 api_runner 的 _JSON_PARSE_LIMIT 口径）：完整 stdout
# 超限时跳过 json.loads——解析对象树与原文同时驻留会放大内存峰值，json 输出
# 类断言按「非 JSON」口径失败，结果带标注供 judge 归因。
_RUN_JSON_PARSE_LIMIT = 1024 * 1024
# stdin 注入上限（按 encode 后 UTF-8 字节数判定，比照 _OUTPUT_READ_LIMIT
# 读入侧字节口径）：场景 stdin 被误塞大文本（整份日志/文件内容）时 str 与
# encode 后 bytes 双份驻留，且 _pump_stdin 一次性 write 全量进传输层缓冲，
# 内存峰值不受约束——执行前超限即结构化打回，不进执行期注入
# （code-review item 895096ef7bd4；字节口径 item 9bbaf5192f95）。
_STDIN_LIMIT = 8 * 1024 * 1024


@register_runner
class CliRunner(VerifyRunner):
    """subprocess 驱动的 CLI Runner。"""

    kind = "cli"

    def __init__(
        self, spec_name, project_root=None, logger=None, config: dict = None, scenario_root=None
    ):
        super().__init__(spec_name, project_root, logger, config, scenario_root=scenario_root)
        # 契约统一供给的实例 base_url（引擎注入；FENIX_VERIFY_BASE_URL/PORT
        # 注入依据）。无实例形态（纯 cli 轮次）为空字符串（注入空操作）。
        self.base_url = ""
        self.asserter = CliAssertionRunner(
            project_root=self.project_root,
            scenario_root=self.scenario_root,
        )

    # ── 场景验收 ───────────────────────────────────────────────

    def validate(self, scenario) -> list[str]:
        """cli 词表校验（仅 run 步骤 + CLI 断言必填字段）。"""
        errors = validate_scenario(scenario)
        if errors:
            return errors
        # as 命名保留键验收（code-review item d1c601e57293）：'_latest' 是
        # 框架保留键（断言缺省引用最近一次 run 结果）。步骤内检查在命令已
        # 完整执行后才触发（_execute_run 在进程退出后），文件写入/外部服务
        # 调用等命令副作用已真实落地而命名结果被整体丢弃，可能污染同一环
        # 境上后续场景的执行前提——前移到验收期在执行前拒绝，与 api_runner
        # 同款对称；_execute_run 运行期检查保留为兜底。
        # as 命名查重（code-review item e3a53dde9242）：同名步骤按 _execute_run
        # 的直接赋值语义后者静默覆盖前者，引用该名的断言实际仲裁的是最后一
        # 步输出——同样在验收期拒绝（fail-fast），口径照保留键先例报结构化
        # 错误。
        first_as_step: dict[str, int] = {}
        for i, step in enumerate(scenario.steps):
            if step.action != "run":
                continue
            if step.as_ == "_latest":
                errors.append(
                    f"场景'{scenario.id}'步骤{i}: "
                    f"as 命名 '_latest' 是框架保留键，请改用其他名称"
                )
                continue
            if step.as_:
                if step.as_ in first_as_step:
                    errors.append(
                        f"场景'{scenario.id}'步骤{i}: "
                        f"as 命名 '{step.as_}' 与步骤{first_as_step[step.as_]} 重复，"
                        f"前一步骤命名结果会被静默覆盖，请改用其他名称"
                    )
                else:
                    first_as_step[step.as_] = i
        return errors

    # ── 生命周期 ───────────────────────────────────────────────

    async def setup(self):
        pass  # subprocess 驱动无全局资源

    async def teardown(self):
        pass

    # ── 场景执行 ───────────────────────────────────────────────

    async def execute(self, scenario) -> dict:
        """执行单个 cli 场景：run 步骤序列 + CLI 断言。"""
        named_results: dict = {}
        step_results: list[dict] = []
        steps_failed = False

        for step in scenario.steps:
            step_dict = step.to_dict()
            result = await self._execute_run(step_dict, named_results)
            step_results.append(result)
            if result.get("error_level") == "error":
                # 信号死亡/argv 二进制不存在/cwd 目录不存在 → 场景 error
                # （不进 product-bug 管道）
                return {
                    "scenario_id": scenario.id,
                    "description": scenario.description,
                    "kind": "cli",
                    "status": "error",
                    "error": result.get("error", ""),
                    "step_results": step_results,
                    "assertion_results": [],
                    "visual_results": [],
                    "screenshots": [],
                }
            if not result.get("success"):
                steps_failed = True
                break

        assertion_results: list[dict] = []
        if not steps_failed:
            assertion_defs = [a.to_dict() for a in scenario.assertions]
            assertion_results = await self.asserter.run(named_results, assertion_defs)

        status = determine_scenario_status(step_results, assertion_results, [])

        return {
            "scenario_id": scenario.id,
            "description": scenario.description,
            "kind": "cli",
            "status": status,
            "step_results": step_results,
            "assertion_results": assertion_results,
            "visual_results": [],
            "screenshots": [],
        }

    async def _execute_run(self, step_dict: dict, named_results: dict) -> dict:
        """执行单个 run 步骤（subprocess，进程组会话隔离）。"""
        cmd = step_dict.get("command")
        if not cmd:
            # 缺 command 属场景定义缺陷：判 error 与 cwd/env/stdin/timeout
            # 兜底同口径，不进 product-bug 管道（item 74368415e965）
            return {
                "success": False,
                "action": "run",
                "error_level": "error",
                "error": "run 步骤缺少 command",
            }
        # 场景 command 非 str/list 形态（dict/数值等场景定义脏值）：验收层
        # 形态拦截（item 071b40c06e33）只覆盖验收路径，绕过验收的调用路径下
        # use_shell = not isinstance(cmd, list) 会把一切非 list 值 str() 成
        # shell 命令文本执行，Python repr 单引号文本被 shell 按语法解析，行为
        # 不可预期且无结构化留痕——比照 env 非 dict/stdin 非 str/timeout
        # 非法的运行期兜底口径归一为本步骤结构化失败（code-review item
        # 17c2161cf5c9），判 error 与 cwd 缺失同口径：场景定义缺陷不进
        # product-bug 管道（item 74368415e965）
        if not isinstance(cmd, (str, list)):
            return {
                "success": False,
                "action": "run",
                "error_level": "error",
                "error": (
                    f"command 须为字符串（经 shell 执行）或列表（argv 直接执行），"
                    f"收到 {type(cmd).__name__}"
                ),
            }
        use_shell = not isinstance(cmd, list)
        cwd = self._resolve_cwd(step_dict.get("cwd", ""))
        if cwd is None:
            # cwd 缺失属场景/环境缺陷：判 error 与信号死亡/二进制不存在同规
            # （不进 product-bug 管道），与 FileNotFoundError 分支口径一致
            return {
                "success": False,
                "action": "run",
                "error_level": "error",
                "error": f"cwd 目录不存在: {step_dict.get('cwd')}",
            }
        # 仅以 is None 判缺失（code-review item 9d5e1c10b673，与下方 stdin/
        # timeout 同口径）：or {} 兜底会把显式 0/False/"" 等显式 falsy 脏值
        # 静默折叠成空 env，下方非 dict 结构化守卫因 or 短路对这些值不可达，
        # 场景声明的环境前提静默失效且归因无据——键缺失（None）才按空 env
        # 处理，其余非 dict 形态走既有结构化失败分支
        _raw_env = step_dict.get("env")
        declared_env = _raw_env if _raw_env is not None else {}
        if not isinstance(declared_env, dict):
            # 场景 env 非 dict 形态（如列表/字符串）：from_dict 对非空非 dict
            # 原样保留而词表校验不拦，直接进 _build_env 会 .items() 抛
            # AttributeError 穿出整个场景——归一为本步骤结构化失败（code-review
            # item 345415c58ac8，与 timeout 非法同规），判 error 与 cwd 缺失
            # 同口径：场景定义缺陷不进 product-bug 管道（item 74368415e965）
            return {
                "success": False,
                "action": "run",
                "error_level": "error",
                "error": f"env 须为 object（键值表），收到 {type(declared_env).__name__}",
            }
        # 场景 env 键为空串或含 "="、控制字符（\x00、\n、\r 等）时，环境块
        # 无法表达，create_subprocess_shell/exec 会在 spawn 阶段抛 ValueError
        # 穿出 execute（except 只捕 FileNotFoundError）——归一为本步骤结构化
        # 失败（code-review item e9f97be76cd7，与 env 非 dict/timeout 非法
        # 同规），判 error 与 cwd 缺失同口径：场景定义缺陷不进 product-bug
        # 管道（item 74368415e965）。校验 _build_env 实际落键的 str(k) 形态
        for _k in declared_env:
            _key = str(_k)
            if not _key or "=" in _key or any(
                ord(c) < 32 or ord(c) == 127 for c in _key
            ):
                return {
                    "success": False,
                    "action": "run",
                    "error_level": "error",
                    "error": f"env 键须为非空且不含 '=' 或控制字符: {_k!r}",
                }
        for _k, _v in declared_env.items():
            # 场景 env 值非字符串形态（null/数值/布尔/list/dict 等）：str() 强转
            # 会把字面 "None"/Python repr（如 "{'a': 1}"）静默注入子进程环境，
            # 命令侧读到的值与场景作者意图偏离且无留痕——归一为本步骤结构化
            # 失败（code-review item 191a4c7db8e6，与 stdin 非 str 同规），判
            # error 与 cwd 缺失同口径：场景定义缺陷不进 product-bug 管道
            # （item 74368415e965）
            if not isinstance(_v, str):
                return {
                    "success": False,
                    "action": "run",
                    "error_level": "error",
                    "error": f"env 值须为字符串，收到 {type(_v).__name__}: {_k!r}",
                }
        env = self._build_env(declared_env)
        for _k in declared_env:
            # 场景 env 值含 NUL 空字节（场景 JSON \u0000 转义可构造）：
            # create_subprocess_shell/exec 在 spawn 阶段 os.fsencode 值时抛
            # ValueError: embedded null byte 穿出 execute（下方 except 只捕
            # FileNotFoundError）——校验 _build_env 落键的 _interpolate_env
            # 插值终值，归一为本步骤结构化失败（code-review item
            # 1878eb42b3d7，与 env 非 dict/env 键非法同规），判 error 与
            # cwd 缺失同口径：场景定义缺陷不进 product-bug 管道
            # （item 74368415e965）
            if "\x00" in env[str(_k)]:
                return {
                    "success": False,
                    "action": "run",
                    "error_level": "error",
                    "error": f"env 值不得含 NUL 空字节: {_k!r}",
                }
            # 场景 env 值含孤立代理符（场景 JSON \ud800 等转义可构造）：
            # NUL 校验放行后，spawn 阶段 os.fsencode 抛 UnicodeEncodeError
            # （ValueError 子类而非 OSError，下方 except FileNotFoundError/
            # OSError 均不捕获）穿出 execute——进执行前对插值终值试编码，
            # 归一为本步骤结构化失败（code-review item a3e5ebdbf17e，与
            # NUL 校验同规），判 error 与 cwd 缺失同口径：场景定义缺陷
            # 不进 product-bug 管道（item 74368415e965）
            try:
                env[str(_k)].encode("utf-8")
            except UnicodeEncodeError:
                return {
                    "success": False,
                    "action": "run",
                    "error_level": "error",
                    "error": f"env 值不得含无法编码的孤立代理符: {_k!r}",
                }
        # 仅以 is None 判缺失（code-review item 9d5e1c10b673）：or "" 兜底
        # 会把显式 0/False/[] 等显式 falsy 脏值静默当「未提供」清空，且下方
        # 非字符串守卫因 or 短路对这些值不可达——与 browser.py value/target
        # 归一口径（item 205fe924442d）及本文件 timeout 的「区分键缺失与
        # 显式 0」纪律对齐：缺省（空串）语义仅在键缺失时生效
        _raw_stdin = step_dict.get("stdin")
        if _raw_stdin is not None and not isinstance(_raw_stdin, str):
            # 场景 stdin 非字符串形态（dict/list/布尔/数值等）：str() 强转会
            # 把 Python repr（如 "{'a': 1}"）当文本静默注入子进程标准输入
            # ——归一为本步骤结构化失败（code-review item 166d6bced5d5，
            # 与 env 非 dict/timeout 非法同规），判 error 与 cwd 缺失同口径：
            # 场景定义缺陷不进 product-bug 管道（item 74368415e965）
            return {
                "success": False,
                "action": "run",
                "error_level": "error",
                "error": f"stdin 须为字符串，收到 {type(_raw_stdin).__name__}",
            }
        stdin = _raw_stdin if _raw_stdin is not None else ""
        try:
            # 场景 stdin 含孤立代理符（场景 JSON \ud800 等转义可构造）：
            # 字符串类型守卫放行后，下方 stdin.encode() 抛 UnicodeEncodeError
            # 无 try 包裹直接穿出 _execute_run——进执行前试编码，归一为本
            # 步骤结构化失败（code-review item a3e5ebdbf17e，与 env 值
            # 孤立代理符/NUL 校验同规），判 error 与 cwd 缺失同口径：
            # 场景定义缺陷不进 product-bug 管道（item 74368415e965）
            stdin.encode("utf-8")
        except UnicodeEncodeError:
            return {
                "success": False,
                "action": "run",
                "error_level": "error",
                "error": "stdin 不得含无法编码的孤立代理符",
            }
        # 上限按 encode 后 UTF-8 字节数判定（code-review item 9bbaf5192f95）：
        # 字符数口径在全多字节内容（如全中文）下放行的实际注入字节数可达上限
        # 的 4 倍，与 _OUTPUT_READ_LIMIT/_RUN_JSON_PARSE_LIMIT 的字节口径
        # 不一致；孤立代理符已由上方守卫拦截，此处 encode 不会失败，errors=
        # "replace" 仅作兜底。注入逻辑本身不变
        stdin_size = len(stdin.encode("utf-8", errors="replace"))
        if stdin_size > _STDIN_LIMIT:
            # 场景 stdin 超过注入上限：_pump_stdin 会把全量内容一次性 write
            # 进传输层缓冲（str 与 encode 后 bytes 双份驻留），内存峰值不受
            # 约束——比照 _OUTPUT_READ_LIMIT 读入侧硬上限，执行前结构化打回
            # （code-review item 895096ef7bd4，与 stdin 非 str/孤立代理符
            # 同规），判 error 与 cwd 缺失同口径：场景定义缺陷不进
            # product-bug 管道（item 74368415e965）
            return {
                "success": False,
                "action": "run",
                "error_level": "error",
                "error": (
                    f"stdin 超过注入上限（{stdin_size} 字节 > 上限 {_STDIN_LIMIT}），拒绝注入"
                ),
            }
        try:
            # 区分「键缺失」与「显式 0」：or 兜底会把显式 0（立即超时）静默
            # 改写成缺省 60s，与 api 侧 _execute_http_request 的 timeout 口径
            # 对齐——缺省仅在键缺失时生效
            _raw_timeout = step_dict.get("timeout")
            # bool 是 int 子类，须在 float() 前显式排除（同 cli_assertions
            # _assert_exit_code 的 expected、engine max_parallel 先例）：
            # float(True/False) 会合法折算 1.0/0.0，False（0.0s）可穿过下方
            # 负值/非有限值/MAX_STEP_TIMEOUT 上限三道拦截成 wait_for(
            # timeout=0.0) 立即 TimeoutError 走超时强杀，把 timeout: true/false
            # 笔误伪装成 hang 类产品缺陷（code-review item f197156bd05a），
            # 并入既有「timeout 须为数字（秒）」结构化失败分支
            if isinstance(_raw_timeout, bool):
                raise TypeError(f"布尔值须先排除: {type(_raw_timeout).__name__}")
            timeout = float(
                DEFAULT_RUN_TIMEOUT if _raw_timeout is None else _raw_timeout
            )
        except (TypeError, ValueError, OverflowError) as e:
            # 非法 timeout（非数字字符串/结构化值）归一为本步骤结构化失败，
            # OverflowError 兜住 JSON 超长整数（float(10**400)）——json.loads
            # 解析为精确 int 后 float() 溢出，不捕会穿出被引擎 gather 兜成
            # 无步骤定位的裸 error 并丢失同场景步骤证据（code-review item
            # c945eef50d07，与 engine.py max_parallel 捕 OverflowError 同规）。
            # 而非 ValueError 穿出令整个场景 run 异常中断（与 api_runner 同规）。
            # 判 error 与 cwd 缺失同口径：场景定义缺陷不进 product-bug 管道
            # （item 74368415e965）
            return {
                "success": False,
                "action": "run",
                "error_level": "error",
                "error": f"timeout 须为数字（秒）: {step_dict.get('timeout')!r} ({e})",
            }
        if timeout <= 0:
            # 负数/显式 0 timeout 直通 wait_for 会立即抛 TimeoutError 走超时
            # 强杀，把场景定义错误误判成 hang 缺陷：归一为本步骤结构化失败
            # （code-review item bf2ffeded38c，词表校验层已同拦负值/显式 0
            # ——item 6cc59ec66a46 补 0 支；item 233c33d2e833 曾在运行层以
            # <= 0 收口显式 0，词表层前移后此处保留兜底），
            # 判 error 同上口径（item 74368415e965）
            return {
                "success": False,
                "action": "run",
                "error_level": "error",
                "error": f"timeout 须为正数（秒）: {step_dict.get('timeout')!r}",
            }
        if not math.isfinite(timeout):
            # float() 接受 "inf"/"1e999"（→inf）与 "nan"，负值检查对两者均
            # 放行：inf 传 wait_for 等效无限等待，「超时强杀」hang 兜底失效，
            # 一条场景声明即可挂起整轮验证——非有限值与负值同口径结构化失败
            # （code-review item 670544033774）
            return {
                "success": False,
                "action": "run",
                "error_level": "error",
                "error": f"timeout 须为有限数字（秒）: {step_dict.get('timeout')!r}",
            }
        if timeout > MAX_STEP_TIMEOUT:
            # 有限大值（如 planner 以毫秒语义误写 "600000"≈7 天）能过负值/
            # 非有限值两道拦截，作为 wait_for 秒数如实等待，单场景占住并行
            # 槽直至外部监督介入，与上方 inf 被拦所防的后果相同：超量级上限
            # 按结构化失败打回，文案附原始值（code-review item 9fdde9c28d89，
            # 词表校验层 scenarios._validate_typed 已同拦量级）
            return {
                "success": False,
                "action": "run",
                "error_level": "error",
                "error": f"timeout 超过上限 {MAX_STEP_TIMEOUT:g} 秒（{MAX_STEP_TIMEOUT / 60:g} 分钟）"
                f": {step_dict.get('timeout')!r}",
            }
        name = str(step_dict.get("as") or "")
        if name == "_latest":
            # `_latest` 是框架保留键（断言缺省引用最近一次 run 结果）：场景
            # as 命名撞上会与 named_results["_latest"] 同槽自我覆盖，执行期
            # 拒绝为结构化失败（code-review item 30a8c34f0535），判 error 与
            # cwd 缺失同口径：场景定义缺陷不进 product-bug 管道
            # （item 74368415e965）
            return {
                "success": False,
                "action": "run",
                "error_level": "error",
                "error": f"as 命名 '{name}' 是框架保留键，请改用其他名称",
            }

        # 场景 command 含 NUL 空字节或孤立代理符（场景 JSON \u0000/\ud800
        # 转义可构造）：类型守卫放行后，create_subprocess_shell/exec 在
        # spawn 阶段对含 NUL 的 argv 抛 ValueError: embedded null byte、
        # os.fsencode 孤立代理符抛 UnicodeEncodeError（ValueError 子类而非
        # OSError），两者均穿透下方 except FileNotFoundError/OSError 沿
        # execute 外泄，被引擎 gather(return_exceptions=True) 兜成无步骤
        # 定位、error 为 repr 的裸条目并丢失同场景其余步骤证据——按 spawn
        # 实际形态（shell 串或 argv 逐元素 str 化）执行前试编码校验，归一
        # 为本步骤结构化失败（code-review item 9de07c127425，与 env 值
        # NUL/孤立代理符守卫同规），判 error 与 cwd 缺失同口径：场景定义
        # 缺陷不进 product-bug 管道（item 74368415e965）
        for _part in [str(cmd)] if use_shell else [str(c) for c in cmd]:
            if "\x00" in _part:
                return {
                    "success": False,
                    "action": "run",
                    "error_level": "error",
                    "error": f"command 不得含 NUL 空字节: {_part!r}",
                }
            try:
                _part.encode("utf-8")
            except UnicodeEncodeError:
                return {
                    "success": False,
                    "action": "run",
                    "error_level": "error",
                    "error": f"command 不得含无法编码的孤立代理符: {_part!r}",
                }

        try:
            if use_shell:
                # 5.2：异步 spawn 经 pal.spawn_detached_async 单点（shell
                # 形态收 str 命令单元素表；new_session 透传独立进程组语义）
                proc = await pal.spawn_detached_async(
                    [str(cmd)],
                    cwd=str(cwd),
                    env=env,
                    stdin=asyncio.subprocess.PIPE if stdin else asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    new_session=True,  # 独立进程组：超时强杀可带全组
                    shell=True,
                )
            else:
                # [fenix-ignore:1c3540b39037] 空 list 在函数入口 if not cmd:（173 行）已按 falsy 拦截为「缺少 command」结构化 error（与验收层 not value 同构、cwd 缺失同口径），空列表走不到本 spawn，TypeError 场景不可达
                proc = await pal.spawn_detached_async(
                    [str(c) for c in cmd],
                    cwd=str(cwd),
                    env=env,
                    stdin=asyncio.subprocess.PIPE if stdin else asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    new_session=True,
                )
        except FileNotFoundError as e:
            # 空 cwd 回退链根目录（scenario_root/project_root）不做存在性校验，
            # 其缺失同样抛 FileNotFoundError，先区分文案避免误导向「二进制不存在」
            if not cwd.is_dir():
                return {
                    "success": False,
                    "action": "run",
                    "error_level": "error",
                    "error": f"cwd 目录不存在: {cwd}",
                }
            if use_shell:
                # shell 形态 FileNotFoundError 只可能来自 shell 解释器本体
                # 缺失（部署环境极罕见），按形态区分文案避免误导排障方向
                # （code-review item 6b63412f7366）
                return {
                    "success": False,
                    "action": "run",
                    "error_level": "error",
                    "error": f"shell 解释器路径错误: {e}",
                }
            return {
                "success": False,
                "action": "run",
                "error_level": "error",
                "error": f"命令二进制不存在（argv 形态）: {e}",
            }
        except OSError as e:
            # 同族 OSError（argv 命令存在但不可执行 PermissionError、命令路径
            # 中某段是文件 NotADirectoryError 等；shell 形态解释器本体权限异常
            # 同此）：与 FileNotFoundError 同为环境/场景定义缺陷，归一为本步骤
            # 结构化失败（code-review item 1cf6a3ab4c62），判 error 与 cwd 缺失
            # 同口径：不进 product-bug 管道（item 74368415e965）——异常穿出会被
            # 引擎 gather(return_exceptions=True) 兜成无步骤定位、error 为
            # repr 的裸条目
            return {
                "success": False,
                "action": "run",
                "error_level": "error",
                "error": f"命令启动失败（{'shell' if use_shell else 'argv'} 形态）: {e}",
            }

        # 输出累积容器挂在闭包外层（code-review item 7568acfb1ded）：超时
        # 路径 wait_for 取消 _collect 连带取消 _read_capped 任务后，任务
        # 局部的 chunks 列表（上限可达 _OUTPUT_READ_LIMIT）会随之不可达——
        # 外层容器让已从管道读走的输出前缀在取消后仍可读回。append 在每次
        # read 返回后同步发生，取消只在 await 点送达，取值时同步读容器、
        # 不等待任务，所见即已读全量
        stdout_chunks: list[bytes] = []
        stderr_chunks: list[bytes] = []

        async def _read_capped(stream, chunks):
            # 读入侧硬上限：先收下当前块再判触顶，与 api_runner capture 的
            # 「append 后判 >=」同口径——恰好越界的那个读取块保留在证据前缀
            # 里，最终字节量至多为 limit + 一个读取块，触顶标注在收下越界块
            # 后置位。触顶后停止累积但继续排空管道：只停读不排空会让超限
            # 输出写满管道阻塞子进程、把退出语义改写成「写阻塞超时被强杀」，
            # 归因失真；排空丢弃只约束内存驻留，不改变子进程行为。触顶标注
            # 随结果透出供 judge 归因（code-review item cba7e5aca858）。
            total = 0
            read_truncated = False
            while True:
                chunk = await stream.read(65536)
                if not chunk:
                    return b"".join(chunks), read_truncated
                if read_truncated:
                    # 已触顶：只排空不再累积
                    continue
                chunks.append(chunk)
                total += len(chunk)
                if total >= _OUTPUT_READ_LIMIT:
                    read_truncated = True

        stdin_data = stdin.encode() if stdin else None

        async def _pump_stdin():
            # communicate 的 stdin 泵送等价物：写完即关写端（防子进程等 EOF
            # 挂起），写失败（断管等）按容错吞掉，不改变子进程可见行为
            try:
                proc.stdin.write(stdin_data)
                await proc.stdin.drain()
            except Exception:
                pass
            finally:
                try:
                    proc.stdin.close()
                except Exception:
                    pass

        readers = [
            asyncio.ensure_future(_read_capped(proc.stdout, stdout_chunks)),
            asyncio.ensure_future(_read_capped(proc.stderr, stderr_chunks)),
        ]
        stdin_pump = None
        if stdin_data and proc.stdin is not None:
            # stdin 泵送不入 readers 等待集合（code-review item c5c50c3a4a9f）：
            # stdin 注入量超 OS 管道缓冲（_STDIN_LIMIT 上限内可达 8MB）且子
            # 进程已正常退出、进程组内孙进程（new_session 下继承 stdin 读端）
            # 持端不读不退出时，drain() 在 BrokenPipe 之前一直阻塞——泵送若
            # 与输出 reader 同入 gather，已完成的命令会被 wait_for 拖满
            # timeout 强杀，真实 exit_code/stdout 证据被丢弃、步骤误报为
            # timeout hang。stdin 未能送达本是子进程行为，不应反过来吞掉主
            # 命令的退出证据：泵送后台自行收尾（写失败在 _pump_stdin 内吞掉、
            # finally 关写端），_collect 只等两个输出 reader 加 proc.wait()
            stdin_pump = asyncio.ensure_future(_pump_stdin())

        async def _collect():
            # communicate() 契约的两段缺一不可：读尽流（EOF）之后还须 wait()
            # 收割子进程，proc.returncode 才保证就绪——流 EOF 只证明子进程
            # 已退出，child watcher 的收割是异步的，省略 wait() 会竞态读到
            # returncode=None，信号死亡判类与 exit_code 断言全部失真（定向
            # 重试轮回归：test_signal_death_is_error 等六例）。EOF 已证明
            # 进程退出，wait() 只做收割、立即返回，不额外拉长超时预算。
            gathered = await asyncio.gather(*readers)
            await proc.wait()
            return gathered

        try:
            gathered = await asyncio.wait_for(_collect(), timeout=timeout)
            stdout_b, stdout_read_truncated = gathered[0]
            stderr_b, stderr_read_truncated = gathered[1]
        except asyncio.CancelledError:
            # 外层任务取消（CancelledError 为 BaseException 子类，不经
            # TimeoutError/Exception 两条分支）：已 spawn 的 new_session 子
            # 进程组若不杀会遗留孤儿命令进程（引擎侧 teardown 对 cli runner
            # 无进程清理）。按超时/异常路径同规强杀进程组并尽力收割后原样
            # re-raise，保持取消语义（code-review item 134f22833679）
            self._kill_process_group(proc)
            try:
                await asyncio.wait_for(proc.wait(), timeout=5)
            except Exception:
                pass
            raise
        except asyncio.TimeoutError:
            if stdin_pump is not None and not stdin_pump.done():
                # 同上：强杀后读端全关、泵送本会以 EPIPE 自行收尾，显式
                # cancel 只是确定性收口（CancelledError 属 BaseException
                # 不被 _pump_stdin 的 except Exception 吞掉，任务按取消
                # 终态结束、finally 照常关写端）
                stdin_pump.cancel()
            # 超时强杀整个进程组（防孤儿子进程）＝步骤失败（hang 是要抓的缺陷）
            self._kill_process_group(proc)
            try:
                await asyncio.wait_for(proc.wait(), timeout=5)
            except Exception:
                pass
            # 强杀后回收超时前子进程已产出的输出证据：communicate 被 wait_for
            # 取消时传输层缓冲仍在 StreamReader 里，SIGKILL 后管道随即 EOF、
            # read 会很快返回——丢弃会让排障看不到子进程超时前打印了什么
            # （code-review item 728aacc5729c）。回收是尽力而为：读不到就
            # 放弃（不因回收证据引入新故障），附进结果沿用 64KB 证据纪律。
            # 回收两段叠加（code-review item 7568acfb1ded）：① _read_capped
            # 已从管道读走、累积在闭包外层容器的前缀（reader 任务随 _collect
            # 被 wait_for 取消，容器仍可达，取值不等待任务）；② 传输层缓冲
            # 残余。已读走的前缀不再在缓冲里，两段不重叠；只靠②会丢掉上限
            # 可达 _OUTPUT_READ_LIMIT 的前缀、judge 归因 hang 类缺陷时只看到
            # 极小尾部。拼接与截断口径不变（_OUTPUT_READ_LIMIT 前缀 + 64KB
            # 证据纪律）
            stdout_b = b"".join(stdout_chunks) + await self._drain_after_kill(
                proc.stdout
            )
            stderr_b = b"".join(stderr_chunks) + await self._drain_after_kill(
                proc.stderr
            )
            stdout, stdout_truncated = _truncate(stdout_b.decode(errors="replace"))
            stderr, stderr_truncated = _truncate(stderr_b.decode(errors="replace"))
            # 两条前缀容器均为空＝超时前已读走的输出未能回收、证据只剩强杀
            # 后缓冲残余（可能不完整），如实标注供 judge 归因，不冒充完整证据
            evidence_note = (
                "（输出证据为强杀后残余，可能不完整）"
                if not stdout_chunks and not stderr_chunks
                else ""
            )
            return {
                "success": False,
                "action": "run",
                "error_type": "timeout",
                "stdout": stdout,
                "stderr": stderr,
                "error": f"命令超时（>{timeout}s），已强杀进程组: {cmd}"
                + evidence_note
                + ("（stdout 已截断 64KB）" if stdout_truncated else "")
                + ("（stderr 已截断 64KB）" if stderr_truncated else ""),
            }
        except Exception as e:
            # _collect 非超时异常（_read_capped 在 stream.read 上遇传输层
            # 异常关闭等罕见形态，item fe248994c174）：不捕会沿 _execute_run
            # 裸穿，被引擎 gather(return_exceptions=True) 兜成无步骤定位的
            # 裸 error，本步骤与同场景其余步骤证据全丢——spawn OSError 守卫
            # （item 1cf6a3ab4c62）同款所避形态，归一为本步骤结构化失败，
            # 判 error 与信号死亡同口径，不进 product-bug 管道
            # （item 74368415e965）
            # 读侧异常不证明子进程已亡：与超时路径同规强杀进程组收口（防
            # 孤儿进程组持管道），_kill_process_group 对已亡/守卫拒绝静默；
            # 证据照搬超时路径两段叠加回收（闭包外层容器前缀 + 强杀后传输
            # 层缓冲残余），64KB 证据纪律口径不变
            self._kill_process_group(proc)
            try:
                await asyncio.wait_for(proc.wait(), timeout=5)
            except Exception:
                pass
            # 非超时异常路径 reader 任务收口（item e36ebe42a3ae）：gather 单路
            # 抛异常只向上传播、不取消另一路（仅 gather 自身被取消才连带取消
            # 子任务），不收口则另一路 _read_capped 仍持 StreamReader 在读，
            # 与下方 _drain_after_kill 并发读同一流——残余证据被拆两处（join
            # 快照之后读者 append 的字节进不了结果），未取消任务的异常也可能
            # 无人取回。超时路径 wait_for 取消 _collect 连带取消 gather 子任务，
            # 无此问题。逐个 cancel 后以 return_exceptions=True 收尾：已完成
            # 任务 cancel 是无害 no-op，CancelledError 随 return_exceptions
            # 归入结果列表不外穿；保证证据回收前同一 StreamReader 无并发读者
            for reader in readers:
                reader.cancel()
            await asyncio.gather(*readers, return_exceptions=True)
            stdout_b = b"".join(stdout_chunks) + await self._drain_after_kill(
                proc.stdout
            )
            stderr_b = b"".join(stderr_chunks) + await self._drain_after_kill(
                proc.stderr
            )
            stdout, stdout_truncated = _truncate(stdout_b.decode(errors="replace"))
            stderr, stderr_truncated = _truncate(stderr_b.decode(errors="replace"))
            evidence_note = (
                "（输出证据为强杀后残余，可能不完整）"
                if not stdout_chunks and not stderr_chunks
                else ""
            )
            return {
                "success": False,
                "action": "run",
                "error_level": "error",
                "error_type": "exception",
                "stdout": stdout,
                "stderr": stderr,
                "error": f"命令输出采集异常（{e!r}），已强杀进程组: {cmd}"
                + evidence_note
                + ("（stdout 已截断 64KB）" if stdout_truncated else "")
                + ("（stderr 已截断 64KB）" if stderr_truncated else ""),
            }
        finally:
            if stdin_pump is not None and not stdin_pump.done():
                # stdin 泵送收口统一到此（item fe248994c174）：主命令已退出
                # （成功/超时/采集异常殊途同归），stdin 送达机会已结束，收掉
                # 仍阻塞在 drain() 的泵送任务（孙进程持读端不读的病态形态）
                # 不留悬挂任务——原成功/超时路径各自收口，非超时异常路径曾
                # 漏网。cancel 只请求不等待（对齐超时路径收口写法）：
                # CancelledError 属 BaseException 不被 _pump_stdin 的
                # except Exception 吞掉，任务按取消终态结束、finally 照常
                # 关写端；超时路径已 cancel 过的任务此处重复 cancel 安全无害
                stdin_pump.cancel()

        exit_code = proc.returncode
        if exit_code is not None and exit_code < 0:
            # 被信号终止（如 SIGSEGV）→ error，不进 product-bug 管道。
            # 仅 argv 形态成立：shell 形态被监控的是 shell，内部命令信号死亡
            # 只体现为 shell 退出码 128+n，由 exit_code 断言仲裁
            # （code-review item bf0cbf18b226）
            sig = -exit_code
            # 崩溃前输出恰恰是段错误排障最需要的证据：与超时强杀路径同款 64KB
            # 证据纪律附上 stdout/stderr，丢弃会让 judge/排障只看到「被信号 N
            # 终止」一行（code-review item f2459fbe9674）
            stdout, stdout_truncated = _truncate(
                (stdout_b or b"").decode(errors="replace")
            )
            stderr, stderr_truncated = _truncate(
                (stderr_b or b"").decode(errors="replace")
            )
            return {
                "success": False,
                "action": "run",
                "error_level": "error",
                "error_type": "signal",
                "signal": sig,
                "stdout": stdout,
                "stderr": stderr,
                "error": f"命令被信号 {sig} 终止（段错误等），判 error 不进 product-bug 管道"
                + ("（stdout 已截断 64KB）" if stdout_truncated else "")
                + ("（stderr 已截断 64KB）" if stderr_truncated else ""),
            }

        stdout_full = stdout_b.decode(errors="replace") if stdout_b else ""
        stderr_full = stderr_b.decode(errors="replace") if stderr_b else ""
        # JSON 解析必须用完整 stdout，早于证据截断（与 api_runner 同规）：
        # 若先 _truncate 再 json.loads，>64KB 的合法 JSON 会被截成非法文本 →
        # json_output 断言必然假失败（harness 缺陷，非产品缺陷、非场景缺陷）。
        # json_parsed 与 json 分开存：区分「非法 JSON」与合法的字面量 null。
        # 解析侧体积上限（比照 api_runner 的 _JSON_PARSE_LIMIT 口径）：超限跳过
        # 解析——json.loads 的对象树与原文同时驻留会放大内存峰值；json 输出类
        # 断言按「非 JSON」口径失败，带标注供 judge 归因。
        # 按原始字节串计量（code-review item 88ce80f1dc18）：stdout_b 的
        # len 即真实体积且零开销——对解码文本二次全量 encode 会瞬时复制
        # 一份大字符串（与读入上限防 OOM 的初衷相悖），且 decode(errors=
        # "replace") 再 encode 的往返把非法字节折成 U+FFFD（3 字节），使
        # 下方标注中的「N 字节」与真实输出体积不一致
        stdout_text_bytes = len(stdout_b)
        json_parse_skipped = stdout_text_bytes > _RUN_JSON_PARSE_LIMIT
        # 深层嵌套输入会让 json.loads 抛 RecursionError（非 JSONDecodeError
        # 子类，code-review item 165718b4ea07）：不捕会穿出 _execute_run 被
        # 引擎侧 gather 兜成无步骤定位的裸 error，超时前已采集的 stdout/
        # stderr/exit_code 等全部步骤证据随之丢失——与 result_gate 对超深
        # 嵌套的处置同款捕获，同口径置空并附标注供断言侧归因
        json_parse_depth_note = ""
        if stdout_full.strip() and not json_parse_skipped:
            try:
                stdout_json = json.loads(stdout_full)
                stdout_json_parsed = True
            except json.JSONDecodeError:
                stdout_json = None
                stdout_json_parsed = False
            except RecursionError:
                stdout_json = None
                stdout_json_parsed = False
                json_parse_depth_note = (
                    f"stdout 嵌套过深解析中止（RecursionError，{stdout_text_bytes} 字节）"
                )
        else:
            stdout_json = None
            stdout_json_parsed = False
        stdout, stdout_truncated = _truncate(stdout_full)
        stderr, stderr_truncated = _truncate(stderr_full)

        result = {
            "exit_code": exit_code,
            "stdout": stdout,
            "stderr": stderr,
            "json": stdout_json,
            "json_parsed": stdout_json_parsed,
        }
        # 读入/解析侧越界标注（与 api_runner capture 同形态）：断言侧据此可把
        # json 输出类失败归因为「输出超限未解析」而非路径不存在
        if json_parse_skipped:
            result["json_parse_skipped"] = (
                f"stdout 超大未解析（{stdout_text_bytes} 字节 > 上限 {_RUN_JSON_PARSE_LIMIT}）"
            )
        # 嵌套过深与体积超限同键同形态透出（两者互斥：解析仅在未超限时发生，
        # 无覆盖冲突）：断言侧 _assert_json_output 据此把 json 输出类失败归
        # 因为「解析中止」而非「非合法 JSON」格式缺陷
        if json_parse_depth_note:
            result["json_parse_skipped"] = json_parse_depth_note
        if stdout_read_truncated:
            result["read_truncated"] = (
                f"stdout 超过读入上限（{_OUTPUT_READ_LIMIT} 字节），仅保留前缀参与解析与证据"
            )
        # stderr 与 stdout 双流各自独立触顶，标注须同规（code-review item
        # 63f5db958d66）：只标注 stdout 会让 stderr 失控刷屏时的证据不完整
        # 外观完整，judge 无法把失败归因为「输出超限」
        if stderr_read_truncated:
            result["read_truncated_stderr"] = (
                f"stderr 超过读入上限（{_OUTPUT_READ_LIMIT} 字节），仅保留前缀参与证据"
            )
        # 证据侧 64KB 截断标记（与 read_truncated 同形态，字符串标注）：
        # 截断事实此前只散落在返回值 detail 散文里，named_results 内的
        # result 无机器可读标记，断言侧 _assert_output_match 对截断样本
        # 做 contains/regex/negate 匹配时无从判断样本边界——negate 命中
        # 片段落在截断点之后会静默假通过（假绿），正向断言也会保守假
        # 失败且无标注可归因（code-review item 6544067fb025）
        if stdout_truncated:
            result["stdout_truncated"] = (
                f"stdout 超过证据上限（{_EVIDENCE_LIMIT} 字节），仅保留前缀参与断言与报告"
            )
        if stderr_truncated:
            result["stderr_truncated"] = (
                f"stderr 超过证据上限（{_EVIDENCE_LIMIT} 字节），仅保留前缀参与断言与报告"
            )
        if name:
            named_results[name] = result
        named_results["_latest"] = result

        # 非零退出码不判步骤失败：照常记录，由 exit_code 断言仲裁。
        # stdout/stderr（已按 64KB 证据纪律截断）随步骤结果透出：named_results
        # 仅在 execute 内喂断言器、不落报告，不带则未命名步骤的输出证据进不了
        # report.json，judge 只能看断言失败条目的 actual_snippet 片段——与超时
        # 强杀路径携带截断输出的证据面对称（code-review item e82ec5b8e71b）
        return {
            "success": True,
            "action": "run",
            "command": cmd,
            "exit_code": exit_code,
            "stdout": stdout,
            "stderr": stderr,
            "as": name or None,
            "detail": f"退出码 {exit_code}"
            + ("（stdout 已截断 64KB）" if stdout_truncated else "")
            + ("（stderr 已截断 64KB）" if stderr_truncated else "")
            + ("（stdout 超读入上限，仅保留前缀）" if stdout_read_truncated else "")
            + ("（stderr 超读入上限，仅保留前缀）" if stderr_read_truncated else ""),
        }

    # ── 辅助 ───────────────────────────────────────────────────

    def _resolve_cwd(self, rel: str):
        """cwd 相对验证树根（scenario_root）；无显式 cwd 时以验证树根为
        缺省（worktree 轮落验证树，无 worktree 轮回退 project_root）；
        根链全空再回退进程当前目录（与 CliAssertionRunner 同款兜底，
        code-review item 3a0dbb80dcf8）。
        目录不存在返回 None（判 error，不进 product-bug 管道）。
        """
        root = self.scenario_root or self.project_root or "."
        if not rel:
            # 回退链：scenario_root（有 serving worktree 时）→ project_root
            # → "."（进程 cwd，兜底口径与 cli_assertions.py 同款）
            return Path(root)
        # 有显式 cwd 时：相对验证树根。护栏与 cli_assertions._resolve_under_root
        # 同款（code-review item 6b9b164b3ed9）：pathlib 的 ``/`` 对绝对路径
        # 直接取绝对路径、``..`` 段就地折叠，放行会让子进程落在验证树之外
        # （worktree 轮即绕过隔离语义，产物/副作用落到主树）；resolve 后
        # 再校验前缀仍在本根内（防符号链接逃逸）。非法按 cwd 缺失同口径
        # 判 error，不进 product-bug 管道。
        root_path = Path(root)
        rel_path = Path(str(rel))
        if rel_path.is_absolute() or ".." in rel_path.parts:
            return None
        p = root_path / rel_path
        try:
            p.resolve().relative_to(root_path.resolve())
        except (ValueError, OSError):
            # resolve 对循环符号链接（ELOOP）等文件系统异常抛 OSError 而非
            # ValueError：与 cli_assertions._resolve_under_root 同口径一并
            # 归 None，按 cwd 缺失判 error，不穿出场景执行
            # （code-review item 878ec506609c）
            return None
        # [fenix-ignore:5f27f4a2d378] cwd 含 NUL 时上方 p.resolve() 先抛 ValueError 已被 except 捕获返回 None（即便落至 is_dir()，pathlib 自身也吞 ValueError 返 False），结构化 cwd 缺失口径已在位，所述穿出路径不存在
        return p if p.is_dir() else None

    def _build_env(self, declared_env: dict) -> dict:
        """执行环境组装：进程环境 + 场景 env（{env:VAR} 插值）+ 框架注入优先。"""
        env = dict(os.environ)
        base_url, port = self._base_url_parts()
        if base_url:
            # 先播种框架值：让场景 env 的 {env:FENIX_VERIFY_*} 插值可见，
            # 否则 daemon 进程环境无同名变量时占位符按「未命中」残留字面文本
            env["FENIX_VERIFY_BASE_URL"] = base_url
            env["FENIX_VERIFY_PORT"] = port
        for k, v in (declared_env or {}).items():
            env[str(k)] = _interpolate_env(str(v), env)
        if base_url:
            # 框架值优先：覆盖场景声明中的同名变量（防 stale 地址事故）
            env["FENIX_VERIFY_BASE_URL"] = base_url
            env["FENIX_VERIFY_PORT"] = port
        return env

    def _base_url_parts(self) -> tuple:
        """从契约 base_url 解析 (FENIX_VERIFY_BASE_URL, FENIX_VERIFY_PORT)。"""
        if not self.base_url:
            return "", ""
        parsed = urlparse(self.base_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return self.base_url, ""
        try:
            port = parsed.port
        except ValueError:
            # 端口段非法（非数字/越界，如 http://host:abc）：按非 http(s)
            # 分支原样透出 base_url、不注入端口，异常不作结构化穿出
            return self.base_url, ""
        # [fenix-ignore:bd473bfb0530] 引擎产出的 base_url 恒带端口（static/command server、serving 兜底、browser 四路均 f"http://127.0.0.1:{port}"），无显式端口形态链路不可达，scheme 默认端口即该无端口 URL 的语义端口，保持现状
        port = port or (443 if parsed.scheme == "https" else 80)
        return self.base_url.rstrip("/"), str(port)

    @staticmethod
    def _kill_process_group(proc):
        """强杀整个进程组（SIGKILL）。

        击杀经自保护守卫（add-killpg-self-guard，resolve 型）：守卫拒绝
        （自身组/非正 pgid）与组已不存在同样静默——不降级单 pid proc.kill
        （pid=0 经 os.kill 折算同为调用者自身组广播），既有 ESRCH 场景该
        降级本就 no-op（目标已亡），收口后行为不变。
        """
        guard_killpg(
            proc.pid,
            signal.SIGKILL,
            caller="verify_engine.cli_runner._kill_process_group",
            resolve=True,
        )

    @staticmethod
    async def _drain_after_kill(stream) -> bytes:
        """强杀后回收超时前已缓冲的输出证据（小超时+异常安全的尽力而为）。

        communicate 被 wait_for 取消后，传输层已送达的数据仍留在 StreamReader
        缓冲；SIGKILL 后管道随即 EOF，read(_EVIDENCE_LIMIT + 1) 在缓冲枯竭
        或 EOF 时立即返回（多读 1 字节用于区分「恰满 64KB」与「超限截断」，
        超限部分本就按证据纪律截断丢弃）。读不到（读侧异常/1s 内未 EOF）就
        返回空——证据回收不得引入新故障（code-review item 728aacc5729c）。
        """
        if stream is None:
            return b""
        try:
            return await asyncio.wait_for(
                stream.read(_EVIDENCE_LIMIT + 1), timeout=1.0
            )
        except Exception:
            return b""

    # ── 环境探针（环境门委托）─────────────────────────────────

    async def probe_env(self, candidates: list[dict]) -> dict:
        """CLI 第 1 版不做降级探针（超时=fail 是真缺陷语义）。

        返回保守健康——CLI 场景永不降级 blocked-env（is_env_candidate 只认
        mock_api/连接失败类，cli 无此类候选，本方法实际不被引擎触达）。
        """
        return {"healthy": True, "detail": "cli 第 1 版不做降级探针（超时=fail）"}
