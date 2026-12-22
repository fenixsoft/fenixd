"""session.py — SessionTracker：resumable session id 提取与 usage 解析（claude CLI 流事件）（refactor-core-packages 阶段 3）。"""

from pathlib import Path
import json
import logging
import math
import sys

# session 事件提取窗口（code-review item 18321ea53e1c）：run jsonl 物理首行是
# prompt 自有行而非 system/init（prompt-viewer 契约），head 窗口须容纳超长
# prompt 行之后的 init 事件，取 256KiB；tail 窗口只取结尾 result 事件，保持
# 64KiB 与 runner 侧「尾部 64KiB 同口径」读取一致。
_SESSION_HEAD_WINDOW_BYTES = 262144
_SESSION_TAIL_WINDOW_BYTES = 65536

_logger = logging.getLogger("fenixd.agent_runner.session")


def _to_int(value) -> int:
    """容错转 int：假值/非法值（None、非数值字符串等）统一回退 0（code-review item 7b1ad7313c54）。

    _extract_usage_info 的四个 token 字段原本各自复制一段同构的
    try/except (TypeError, ValueError) 容错转换，收敛为单一助手消除重复；
    ``value or 0`` 假值兜底与异常捕获口径和原四段逐字等价，容错思路与
    同包 token_budget._to_int / maintenance_runs._safe_int 一致（各自独立，不跨模块收敛）。
    code-review item 578ff5ba74ea：``int(float("inf"))`` 抛的是 OverflowError
    （畸形 usage 经网关回传或 JSON 往返可携带 Infinity），一并入捕、回退 0，
    口径与 token_budget._to_int（c7706d3ad78d）/ maintenance_runs._safe_int（dc8f109b8b60）对齐。
    code-review item 8d5d66eb594c：bool 是 int 子类，对齐 _extract_usage_info
    成本字段的 bool 钳制（13ad2d001e8b）——网关畸形回传 token 字段 true/false
    经 ``value or 0``/int() 会折成 1/0，按缺失处理回 0，不计入 token 统计。
    """
    if isinstance(value, bool):
        return 0
    try:
        return int(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0


class SessionTracker:
    """SessionTracker组件（门面 AgentRunner 的组合组件）。"""

    def __init__(self, pm):
        self._pm = pm  # 门面回引（design D3 规则 3：组件 → 门面 单向）

    @staticmethod
    def _resumable_session_id(
        session_id: str | None,
        session_provider: str | None,
        current_provider: str | None,
        reuse_worktree: bool,
    ) -> str | None:
        """决定本次 attempt 是否可 --resume（fix 跨 provider resume）。

        session 存在于其创建时的 CLAUDE_CONFIG_DIR；add-provider-failover 切换候选后
        baseurl/隔离目录均不同，携带旧 provider 的 session_id 去 --resume 必然
        'No conversation found with session ID' 秒挂——一次瞬态 unrecognized_model
        即烧尽全部 attempt。仅当 worktree 可复用且 provider 未变时才续跑。
        """
        if not reuse_worktree or not session_id:
            return None
        if session_provider != current_provider:
            return None
        return session_id

    @staticmethod
    def dsh_session_key(run_id: str) -> str:
        """dsh 通道的 Fenix Harness 侧 session 记账键（add-dsh-adapter-integration 4.1：
        ``fenix-<run_id>`` 命名空间，design D3）。

        dsh 的 ``--session-id`` 是严格采纳语义（未知 id fail-loud），全新会话
        的 dsh 侧真实 id 由 session 事件回报（``session-<uuid>``，经投影 init
        落 run jsonl、_extract_session_id 原样取回）；本键是 Fenix Harness 侧
        session 元数据的命名空间键（provider 指纹绑定的记账主体、采纳失败
        回退留痕的关联 id），MUST NOT 作为 ``--session-id`` 传给 dsh。
        """
        return f"fenix-{run_id}"

    @staticmethod
    def _extract_session_id(run_file: Path) -> str | None:
        """从 run 产物提取 session_id（供 --resume 续跑）。

        session_id 出现在两类事件：开头的 system/init 事件（会话建立时），以及
        结尾的 result 事件。max_turns/超时强杀时 CLI 不会输出 result 事件，
        必须从 init 事件取，否则 resume 在 Max turns 场景失效（fix）。
        文件不存在/损坏返回 None。两条「退化为全新会话」路径均留痕：
        stat/open 抛 OSError 记 DEBUG（文件缺失属预期内产物缺失——spawn
        秒败等场景 jsonl 根本未落盘，code-review item f46f574c640e）；
        head 窗口取 256KiB：超长 prompt 行会把 init 事件挤出更小的窗口，
        强杀路径（无 result 事件）下两窗口均无 session 事件会静默退化成
        全新会话——返回 None 前记 WARNING 留痕（code-review item 18321ea53e1c）。
        """
        try:
            size = run_file.stat().st_size
            with run_file.open("rb") as f:
                # [fenix-ignore:c28a0140fd72] not_worth_fixing：64KiB<size≤256KiB 时 tail⊆head 确实重复解析同一事件，但匹配幂等（返回首个含 session_id 的事件）正确性不受影响，且本函数每次收工仅调用一次、冗余解析上限约 64KiB，收益不及增加分支复杂度
                if size > _SESSION_TAIL_WINDOW_BYTES:
                    # [fenix-ignore:3d4f7f1b7a20] 证伪：seek 目标受上方守卫恒为 size-65536≥1 不可能为负；并发截断后正偏移绝对 seek 越界合法（读到 EOF 返回空，不抛错），负向目标在本平台也抛 OSError（EINVAL，已被下方捕获），ValueError 无触发路径
                    f.seek(size - _SESSION_TAIL_WINDOW_BYTES)
                tail = f.read().decode("utf-8", "replace")
                f.seek(0)
                head = f.read(_SESSION_HEAD_WINDOW_BYTES).decode("utf-8", "replace")
        except OSError as exc:
            # code-review item f46f574c640e：与下方「两窗口均无 session 事件」
            # 的 WARNING 留痕对称——stat/open 失败也留痕（含路径与 errno），
            # 产物意外丢失不再只能靠推断。文件缺失属预期内产物缺失
            # （spawn 秒败等场景 jsonl 根本未落盘），故取 DEBUG 级避免
            # 告警通道噪音，级别口径与无事件路径的 WARNING 区分。
            _logger.debug(
                "extract_session_id: run 文件 stat/open 失败"
                f"（errno={exc.errno}, {exc.strerror}）: {run_file}"
                "——按无产物处理，本次 attempt 将退化为全新会话"
            )
            return None
        for chunk in (head, tail):
            for line in chunk.splitlines():
                try:
                    e = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(e, dict):
                    continue
                if e.get("type") == "result" and e.get("session_id"):
                    return e["session_id"]
                if e.get("type") == "system" and e.get("subtype") == "init" and e.get("session_id"):
                    return e["session_id"]
        # 文件可读但两窗口均无含 session_id 的事件：留痕区分「窗口外截断」与
        # 「文件损坏」（code-review item 18321ea53e1c）；OSError 路径已在上方单独返回。
        _logger.warning(
            "extract_session_id: run 文件两窗口均未发现含 session_id 的事件"
            f"（size={size}, head={_SESSION_HEAD_WINDOW_BYTES}B,"
            f" tail={_SESSION_TAIL_WINDOW_BYTES}B,"
            f" head 覆盖全文件={size <= _SESSION_HEAD_WINDOW_BYTES}）: {run_file}"
            "——本次 attempt 将退化为全新会话（疑窗口外截断或文件损坏）"
        )
        return None

    @staticmethod
    def _extract_usage_info(result_event: dict | None) -> dict:
        """从 stream-json 终态 result 事件提取 usage 与成本（add-cost-observability D1）。

        返回结构固定（缺失字段按 0 / None 兜底），供收工处累加与展示层消费：
            {
              "input_tokens": int,            # input（含 prompt 缓存写/读，分项见下）
              "output_tokens": int,
              "cache_creation_input_tokens": int,
              "cache_read_input_tokens": int,
              "cost_usd": float | None,       # 网关回传 total_cost_usd 才非 None；不伪造
              "unobserved": True,             # result 缺失/非 dict 时才置位（见下）
            }

        Claude CLI stream-json 的 result 事件 usage 字段形如：
            {"input_tokens": N, "output_tokens": M,
             "cache_creation_input_tokens": C, "cache_read_input_tokens": R}
        旧版可能落在 ``total_cost_usd`` 或 ``cost_usd``。任何解析异常 → 全 0 / None（保守）。

        unobserved 语义（add-turn-limit-anchor-c design D4）：turn-limit/timeout
        等强杀路径无 result 终态事件，此时四数值键全 0 是**观测兜底**而非确认真实
        消耗为零——真实消耗大概率非零（对照 a2 实测成本证明）。result 为 None 或
        非 dict 时置 ``"unobserved": True``，供调用方区分「观测不到」与「确认为零」；
        正常 result 路径不置位。STATE 累计侧读固定四键，多余 key 自然忽略、不泄入
        展示层。调用方 12 处返回形状不变（向后兼容）。
        """
        empty = {
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
            "cost_usd": None,
        }
        if not isinstance(result_event, dict):
            return {**empty, "unobserved": True}
        usage = result_event.get("usage") or {}
        if not isinstance(usage, dict):
            usage = {}
        out = dict(empty)
        out["input_tokens"] = _to_int(usage.get("input_tokens"))
        out["output_tokens"] = _to_int(usage.get("output_tokens"))
        out["cache_creation_input_tokens"] = _to_int(usage.get("cache_creation_input_tokens"))
        out["cache_read_input_tokens"] = _to_int(usage.get("cache_read_input_tokens"))
        # code-review item dcd820e98fd8：_to_int 对合法超大整数字面量（JSON/YAML
        # 任意精度往返产生的 10**400 级）不做量级守卫、原样放行，而 cost 侧已有
        # OverflowError 捕获 + math.isfinite 钳制（下方）、token_budget 累计侧
        # _accumulate_token_usage 亦设 sys.float_info.max 门，四个 token 字段唯独
        # 缺同款防护——畸形超大值可经公开入口 extract_usage_info（D8）泄入
        # harness 适配层与 verify-progress 侧车 tokens.json 落盘，报告合成侧做
        # float 换算时会抛 OverflowError。比照 token_budget 累计侧边界口径：超
        # float 可表示范围（sys.float_info.max）才视为畸形（合法大值不受影响），
        # 按缺失处理回 0 并留 warning。code-review item c105598101d1：网关畸形
        # 回传亦可携带负值（如 input_tokens=-100），_to_int 原样放行、超出门槛
        # 的 abs() 检查拦不住，负数会经公开入口泄入下游累计把 token 统计拉成
        # 负数——负值一并并入本钳制，与 cost 侧按缺失处理的防御口径对称。
        oversized = [
            k
            for k in (
                "input_tokens",
                "output_tokens",
                "cache_creation_input_tokens",
                "cache_read_input_tokens",
            )
            if abs(out[k]) > sys.float_info.max or out[k] < 0
        ]
        if oversized:
            bad = {k: out[k] for k in oversized}
            _logger.warning(
                "extract_usage_info: token 字段畸形（负值或超 float 可表示范围），"
                f"按缺失处理回 0：{bad!r}"
            )
            for k in oversized:
                out[k] = 0
        # 成本字段：仅网关真实回传时非空（design D5 / spec「金额展示不伪造」）
        cost = result_event.get("total_cost_usd")
        if cost is None:  # 键缺失或显式 null 均回退旧版键；显式判 None，0.0 不误回退
            cost = result_event.get("cost_usd")
        # cost 为 None 时 float(None) 抛 TypeError，由 except 归位 None（out 初始即 None）
        if cost is not None and type(cost) is bool:
            # bool 是 int 子类（code-review item 13ad2d001e8b，对齐
            # token_budget._check_token_budget 的 bool 钳制口径）：网关畸形回传
            # total_cost_usd=true 经 float() 成功折成 1.0 且是有限值，下游非有
            # 限值守卫拦不住，1.0 美元会真实累计进 STATE 成本——按缺失处理。
            cost = None
        try:
            cost_val = float(cost)
        # OverflowError：JSON 任意精度往返可携带超大整数字面量（如 10**400），
        # float() 溢出——口径对齐 _to_int 兜底（code-review item 86f44192983b）
        except (TypeError, ValueError, OverflowError):
            cost_val = None
        # 非有限值钳制（code-review item df7550907642，口径对齐 token_budget
        # 累计侧 math.isfinite(total_cost)）：json.loads 默认接受 NaN/Infinity
        # 字面量、float('nan')/float('inf') 亦成功，NaN/inf 经公开入口泄入
        # harness 适配层与 verify-progress 侧车并可落盘 tokens.json——按缺失处理。
        if cost_val is not None and not math.isfinite(cost_val):
            cost_val = None
        out["cost_usd"] = cost_val
        return out

    @staticmethod
    def extract_usage_info(result_event: dict | None) -> dict:
        """跨模块消费 ``_extract_usage_info`` 的公开入口（code-review item
        9795d1041268：harness 适配层按 design D8 只承诺依赖公开纯工具模块，
        不应锚定本类下划线私有成员）。产物与 ``_extract_usage_info`` 完全
        同一（直通转发）；类内既有消费路径与 runner 门面委托别名均不动。
        """
        return SessionTracker._extract_usage_info(result_event)
