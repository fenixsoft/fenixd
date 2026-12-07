"""reporting.py — ReportBuilder：项目报告/日报/pushable specs（refactor-core-packages 阶段 6）。

SPEC 状态经门面回引 self._pm.state_machine（design D3 规则 3）；
组件内非自有状态/方法的 self.X 一律改写为 self._pm.X，保住门面
实例上的测试补丁缝与跨组件调用路径。

"""

from datetime import datetime, timezone
import re

from core.state_machine import (
    PUSH_ATTEMPTS_FIELD,
    PUSH_BACKOFF_NEXT_RETRY_AT_FIELD,
)
from core.pm_engine.project_log import append_project_log_text


def _coerce_int(value):
    """宽松 int 转换：缺失/非法（含经 STATE.md 往返的 str/None）回 None。"""
    try:
        return int(value)
    # 补捕 OverflowError（code-review item abf2ddd38f62）：STATE/priority 等
    # 字段经 YAML 往返可携带 .inf/1e400 形态的 float inf，int(inf) 抛
    # OverflowError（int(nan) 才是 ValueError）——priority=.inf 时
    # generate_report 的 _priority_key 崩掉整份报告；push 退避字段被外部
    # 直改为 .inf 时 _is_push_backoffed/_get_push_retry_count 在
    # approve_push 持锁路径上抛异常。三个调用点经本助手统一回 None（按
    # 缺失处置），与文件内 fad622117935 对 float(next_retry) 的
    # OverflowError 防御同口径。
    except (TypeError, ValueError, OverflowError):
        return None


def extract_push_backoff_marker(error_text):
    """从 error 文本摘取 push 退避截止标记并返回 unix 时间戳；无标记回 None。

    读侧回退解析与 clear_spec_error 过渡期摘取共用的单一实现（防词形
    漂移）。标记约定：``[push_backoff next_retry_at=<unix_ts>]``。
    """
    m = re.search(r"\[push_backoff next_retry_at=(\d+)\]", str(error_text or ""))
    return _coerce_int(m.group(1)) if m else None


def extract_push_attempts_marker(error_text):
    """从 error 文本摘取 push 连续重试计数标记并返回 int；无标记回 None。

    标记约定：``[push_attempts=N]``。共用约定同 extract_push_backoff_marker。
    """
    m = re.search(r"\[push_attempts=(\d+)\]", str(error_text or ""))
    return _coerce_int(m.group(1)) if m else None


class ReportBuilder:
    """项目报告组件（门面 PMEngine 的组合组件）。"""

    def __init__(self, pm):
        self._pm = pm  # 门面回引（design D3 规则 3：组件 → 门面 单向）

    def generate_report(self) -> str:
        """Generate a project status report."""
        all_specs = self._pm.state_machine.read_all()

        if not all_specs:
            return "📋 No SPECs yet. Create one with /fenix:new"

        # 与 get_health_summary 同款防御（code-review item c924a12cde3d）：
        # STATE 解析异常产出的非 dict 条目直接过滤，不让 entry.get 抛
        # AttributeError 使报告整体不可用。
        all_specs = {k: v for k, v in all_specs.items() if isinstance(v, dict)}

        # status 键存在但值为 None（YAML 空值形态）时 .get 默认值不生效，
        # counts 以 None 为键，Stats 区 sorted 混合 None/str 键抛 TypeError
        # 使报告整体不可用；非 str（含空串）归一 "unknown"，与 _priority_key
        # 的 _coerce_int 防御同口径（code-review item d06cd0d4af77）。
        def _status_of(entry):
            s = entry.get("status")
            return s if isinstance(s, str) and s else "unknown"

        # Count by status
        counts = {}
        for entry in all_specs.values():
            s = _status_of(entry)
            counts[s] = counts.get(s, 0) + 1

        lines = [
            f"## Fenix Project Report — {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}",
            "",
            "### Summary",
        ]

        status_icons = {
            "drafted": "📝",
            "ready": "📌",
            "implementing": "🔨",
            "implemented": "🧪",
            "testing": "🔍",
            "verified": "✅",
            "bug-found": "🐛",
            "blocked": "⛔",
            "done": "🎯",
            "pushed": "🚀",
            "reviewing": "💬",
        }

        # priority 经 STATE 往返可为字符串，sorted key 混合 int/str 会抛
        # TypeError；_coerce_int 归一，缺失/非法回 999 排末尾
        # （code-review item c924a12cde3d）。
        def _priority_key(item):
            p = _coerce_int(item[1].get("priority"))
            return 999 if p is None else p

        for name, entry in sorted(all_specs.items(), key=_priority_key):
            status = _status_of(entry)
            icon = status_icons.get(status, "❓")
            # priority 键存在但值为 None（YAML 空值形态）时 .get 默认值不
            # 生效，行内展示 PNone；非数字值（经 STATE 往返的 str 或畸形
            # 形态）还会渲染 "Phigh" 等。经 _coerce_int 归一，缺失/非法
            # 一律 "?"，P 后恒为数字，与 _priority_key 同口径
            # （code-review item d6290b004f66）。
            priority = _coerce_int(entry.get("priority"))
            priority = "?" if priority is None else priority
            lines.append(f"- {icon} **{name}** (P{priority}): {status}")

        lines.append("")
        lines.append("### Stats")
        lines.append(f"- Total: {len(all_specs)}")
        for status, count in sorted(counts.items()):
            icon = status_icons.get(status, "❓")
            lines.append(f"- {icon} {status}: {count}")

        return "\n".join(lines)

    def generate_daily_report(self):
        """Generate daily report and append to PROJECT_LOG.md（.fenix/ 下）."""
        log_path = self._pm.project_root / ".fenix" / "PROJECT_LOG.md"
        # （b21d8f2d8247）报告可丢，主链不可断：STATE 读取（generate_report
        # → read_all，读失败 fail-loud 上抛，StateParser.parse 不降级）与
        # .fenix 不可写/磁盘满时写 PROJECT_LOG 失败均降级 WARNING 不外抛，
        # 与 engine._write_blocker_report 同口径（code-review item
        # 73c715f2be3a）；3a9840c05337 将 generate_report 一并纳入本 try
        # 降级范围，ValueError 覆盖 read_text 编码损坏的 UnicodeDecodeError。
        try:
            report = self._pm.generate_report()
            # 经共享串行化写助手落盘（code-review item 2e28eaf7801f）：与
            # engine._write_blocker_report/_append_project_log 共用
            # project_log.append_project_log_text 的模块级写锁临界区
            # （87e3e1de58ff）——裸 open 直写时多行日报可与 blocker 报告/
            # run 收尾单行日志并发追加互相插行，正是该锁要消除的形态。
            append_project_log_text(log_path, f"\n\n---\n\n{report}\n")
        except (OSError, ValueError) as e:
            self._pm.logger.warning(
                "pm_engine",
                f"Daily report generation/write failed "
                f"(daily report droppable): {e}",
            )
            return

        self._pm.logger.info("pm_engine", "Daily report generated")

    def get_pushable_specs(self):
        """Get all done SPECs awaiting push approval."""
        return self._pm.state_machine.get_by_status("done")

    @staticmethod
    def _is_push_backoffed(spec: dict) -> bool:
        """判断 spec 是否在 push 退避期内（专用字段优先，error 文本标记回退）。

        双源约定（code-review item bbba88d8e6af）：退避标记原先仅寄居 error
        文本，Dashboard「清除错误」整段清 error 时连根抹掉 → 退避期归零、
        自动 push 从零重新起算。字段化后：写侧（engine._handle_push_failure）
        专用字段 + error 文本双活写入；本读侧专用字段优先，缺字段（存量
        spec）回退文本解析，现状行为不变。设计原则（D3）：退避期内 recovery
        重放直接跳过，不发 push 命令。
        """
        next_retry = _coerce_int(spec.get(PUSH_BACKOFF_NEXT_RETRY_AT_FIELD))
        if next_retry is None:
            next_retry = extract_push_backoff_marker(spec.get("error") or "")
        if next_retry is None:
            return False
        try:
            return float(next_retry) > datetime.now(timezone.utc).timestamp()
        # 补捕 OverflowError（code-review item fad622117935）：next_retry 经
        # _coerce_int（任意精度 int）得到，error 文本损坏出 400 位数字标记时
        # float() 抛 OverflowError 不在原元组，异常从判定点穿透中断 push 重试。
        except (TypeError, ValueError, OverflowError):
            return False

    @staticmethod
    def _get_push_retry_count(spec: dict) -> int:
        """提取 push 连续重试次数（专用字段优先，error 文本标记回退）。

        双源约定同 _is_push_backoffed（code-review item bbba88d8e6af）：
        存量 spec 无专用字段时按文本 `[push_attempts=N]` 解析（现状不变），
        两源皆缺回 0。
        """
        attempts = _coerce_int(spec.get(PUSH_ATTEMPTS_FIELD))
        if attempts is None:
            attempts = extract_push_attempts_marker(spec.get("error") or "")
        if attempts is None:
            return 0
        # 负值钳制（code-review item 27f5f4f2425a）：字段被外部直改成负数时，
        # engine 退避表消费点 backoff_seconds[min(attempts - 1, ...)] 以负索引
        # 取秒数抛 IndexError（持锁路径内中断该轮 push 收口），此处在源头钳 0。
        return max(0, attempts)
