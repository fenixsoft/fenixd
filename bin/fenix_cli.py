#!/usr/bin/env python3
"""
fenix_cli.py — Fenix CLI 工具集（add-draft-promotion-gate D6）。

提供人工操作子命令（promote、review 等），与 Dashboard API 共享同一晋升语义。
不挂载 fenixd.py（误执行会拉起 daemon），独立入口。

用法:
    python3 bin/fenix_cli.py promote <spec> [--project <path>]
    python3 bin/fenix_cli.py review <spec> [--project <path>]
    python3 bin/fenix_cli.py reflow <spec> [--project <path>]
    python3 bin/fenix_cli.py activate <spec> [--project <path>]
"""

import argparse
import os
import sys
from pathlib import Path

# 框架根（定位 core/）
FRAMEWORK_ROOT = Path(__file__).resolve().parent.parent
if str(FRAMEWORK_ROOT) not in sys.path:
    sys.path.insert(0, str(FRAMEWORK_ROOT))

from core.i18n import t

# CLI locale 值域白名单（cli-message-i18n；白名单外值按缺省 zh 处理）
_CLI_LANGS = ("zh", "en")


def _resolve_cli_locale(args) -> str:
    """CLI 人读输出语言解析链（cli-message-i18n「CLI locale 解析链」）：
    ``--lang`` 参数 > ``FENIX_LANG`` 环境变量 > 配置 ``general.locale`` > 缺省
    ``zh``；白名单外值一律回退 ``zh``。配置读取失败（非项目目录等）不阻断
    解析链——回退 zh 后由调用方报错（错误提示本身也要有语言可用）。
    """
    lang = getattr(args, "lang", None)
    if lang in _CLI_LANGS:
        return lang
    env = os.environ.get("FENIX_LANG")
    if env in _CLI_LANGS:
        return env
    try:
        # [fenix-ignore:7001a8b55c00] 此处构造链已带 .expanduser().resolve()（自 d24d045d4 引入即在位），与 _resolve_project_root 口径一致，波浪线路径下 locale 读取不会失效
        from core.config import ConfigLoader

        proot = Path(getattr(args, "project", None) or Path.cwd()).expanduser().resolve()
        config = ConfigLoader.resolve_config(proot)
        value = (config.get("general") or {}).get("locale")
        if value in _CLI_LANGS:
            return value
    except Exception:
        # 配置损坏/环境问题：语言回退 zh，不影响既有错误处理路径
        pass
    return "zh"


def _resolve_project_root(args_project: str | None, locale: str = "zh") -> Path:
    """解析项目根路径：--project 或当前目录。"""
    if args_project:
        # 对齐 fenix_archive/fenix_dashboard 口径：先展开 ~ 前缀再解析，
        # 避免 ~/x 被误判为非 Fenix 项目目录且报错指向不存在的字面路径
        proot = Path(args_project).expanduser().resolve()
    else:
        proot = Path.cwd()
    if not (proot / ".fenix" / "STATE.md").exists():
        print(t("cli.error.not_project", locale, path=proot), file=sys.stderr)
        sys.exit(1)
    return proot


def cmd_promote(args):
    """晋升 drafted SPEC → ready / reviewing（按评审判定分流）。"""
    from core.pm_engine.promotion import promote_drafted
    from core.state_machine import StateMachine, project_state_logger
    from core.config import ConfigLoader

    proot = _resolve_project_root(args.project, getattr(args, "cli_locale", "zh"))
    # 复用按项目根缓存的 state logger：本就指向 .fenix/logs/fenix-harness.log 且与
    # STATE 写入同源；另构造 Logger 会摘除其 handler 并把留痕散落 <proot>/fenix-harness.log
    logger = project_state_logger(proot)
    sm = StateMachine(proot / ".fenix" / "STATE.md", logger)

    # 解析项目有效配置（用户级 + 项目级深合并），使评审分流判定与 daemon
    # 同源——不传 config 时 promote_drafted 无法评估跳过白名单，恒直通 ready。
    config = ConfigLoader.resolve_config(proot)

    result = promote_drafted(proot, args.spec, state_machine=sm, logger=logger, config=config)
    loc = getattr(args, "cli_locale", "zh")
    if result.get("ok"):
        # 依 promote_drafted 的分流结论执行转移（add-spec-review-gate 3.4）：
        # 命中跳过白名单 → ready；否则 → reviewing 待方案评审。与 _on_spec_drafted
        # 收尾语义一致，MUST NOT 硬编码 ready（否则 CLI 通道绕过评审门禁）。
        # 缺失分流结论 = 契约破坏，显式报错退出而非静默回退 ready——回退恰好
        # 复现本注释要防的绕过路径（code-review item 4103a14bb72e）。
        next_status = result.get("next_status")
        if not next_status:
            print(
                t("cli.promote.contract_missing_next_status", loc),
                file=sys.stderr,
            )
            sys.exit(1)
        # 取值范围同属契约（code-review item 0162bdbeb124）：越界值若照常执行
        # 转移，提示语会落入 else 分支向操作者谎报「已晋升 ready」——按契约
        # 破坏同口径显式报错退出。
        if next_status not in ("ready", "reviewing"):
            print(
                t("cli.promote.invalid_next_status", loc, value=next_status),
                file=sys.stderr,
            )
            sys.exit(1)
        # fix-observability-gaps 2.2：CLI 人工晋升来源（channel=manual）
        # transition 返回 False（spec 缺失或并发下状态已变，promote_drafted
        # 校验与 transition 落盘之间存在 TOCTOU）时如实报错退出，MUST NOT
        # 无条件宣称晋升成功误导人工操作者。
        if not sm.transition(
            args.spec, next_status,
            trigger_run_id=None, agent_type=None, channel="manual",
        ):
            print(
                t("cli.promote.transition_rejected", loc),
                file=sys.stderr,
            )
            sys.exit(1)
        if next_status == "reviewing":
            print(t("cli.promote.success_reviewing", loc, spec=args.spec))
        else:
            print(t("cli.promote.success_ready", loc, spec=args.spec))
        sys.exit(0)
    else:
        if "reason" in result:
            print(t("cli.promote.rejected", loc, reason=result["reason"]), file=sys.stderr)
        elif "violations" in result and result["violations"]:
            # violations 明细为 promote_drafted（后端）生成的中文文案，CLI 仅
            # 打印不翻译（超出 bin/fenix_cli.py 目录改造面）
            print(t("cli.promote.lint_failed", loc), file=sys.stderr)
            for v in result["violations"]:
                print(f"  - {v}", file=sys.stderr)
        else:
            print(t("cli.promote.failed", loc), file=sys.stderr)
        sys.exit(1)


def cmd_review(args):
    """重新评审 blocked SPEC（评审相关 blocked → reviewing）。"""
    from core.state_machine import StateMachine, project_state_logger

    proot = _resolve_project_root(args.project, getattr(args, "cli_locale", "zh"))
    # 同 cmd_promote：复用缓存 state logger（.fenix/logs），勿另构造 Logger 摘其 handler
    logger = project_state_logger(proot)
    sm = StateMachine(proot / ".fenix" / "STATE.md", logger)

    entry = sm.read_one(args.spec)
    loc = getattr(args, "cli_locale", "zh")
    if not entry:
        print(t("cli.review.not_found", loc, spec=args.spec), file=sys.stderr)
        sys.exit(1)

    # 沿用 SpecReviewManager.re_review 的开放条件校验
    from core.pm_engine.spec_review import SpecReviewManager

    review_manager = SpecReviewManager(proot, sm, None, None, {}, logger)
    ok, msg = review_manager.re_review(args.spec)
    if ok:
        print(t("cli.review.success", loc, spec=args.spec))
        sys.exit(0)
    else:
        print(t("cli.review.rejected", loc, reason=msg), file=sys.stderr)
        sys.exit(1)


def cmd_activate(args):
    """激活待激活 SPEC（start_after manual → null，立即进入调度）。

    判定与执行收敛到 core/dashboard/data/admin_actions.activate_spec 单一
    实现点（add-spec-manual-activation D6）——CLI 与 Dashboard API 共用同一
    幂等语义（非待激活拒绝、终态拒绝、found 404），MUST NOT 在 CLI 侧复写。

    信号写入结果如实回报（fix-scheduling-kick-single-slot D3/2.5）：start_after
    已成功置 null（exit 0），但即时唤醒信号写出失败时不宣称「立即进入调度」，
    改为提示将由下次扫描派发——CLI 是与 Dashboard 并列的第二个「动作方」。
    """
    from core.dashboard.data.admin_actions import activate_spec

    proot = _resolve_project_root(args.project, getattr(args, "cli_locale", "zh"))
    result = activate_spec(proot, args.spec)
    loc = getattr(args, "cli_locale", "zh")
    if result.get("ok"):
        kick = result.get("scheduling_kick")
        if kick and not kick.get("ok"):
            print(t("cli.activate.success_kick_failed", loc, spec=args.spec))
        else:
            print(t("cli.activate.success", loc, spec=args.spec))
        sys.exit(0)
    else:
        if not result.get("found"):
            reason = t("cli.activate.not_found", loc, spec=args.spec)
        elif result.get("terminal"):
            reason = t("cli.activate.terminal", loc, spec=args.spec)
        else:
            reason = result.get("reason") or t("cli.activate.unknown_reason", loc)
        print(t("cli.activate.rejected", loc, reason=reason), file=sys.stderr)
        sys.exit(1)


def cmd_reflow(args):
    """task-gap 滞留 verified SPEC 的人工回炉（verified → ready）。

    判定与执行收敛到 core/pm_engine/task_reflow.reflow_spec 单一实现点
    （fix-impl-tasks-completion-gate D8）——CLI 与 Dashboard API 共用同一开放
    条件、同一执行语义、同一日志留痕，MUST NOT 在 CLI 侧复写一套判定逻辑
    （add-spec-review-gate 的 CLI 绕过评审分流教训）。
    """
    from core.pm_engine.task_reflow import reflow_spec
    from core.state_machine import StateMachine, project_state_logger

    proot = _resolve_project_root(args.project, getattr(args, "cli_locale", "zh"))
    # 同 cmd_promote：复用缓存 state logger（.fenix/logs），勿另构造 Logger 摘其 handler
    logger = project_state_logger(proot)
    sm = StateMachine(proot / ".fenix" / "STATE.md", logger)

    result = reflow_spec(proot, args.spec, state_machine=sm, logger=logger, source="cli")
    loc = getattr(args, "cli_locale", "zh")
    if result.get("ok"):
        gap = result.get("gap_tasks") or []
        gap_note = t("cli.reflow.gap_note", loc, count=len(gap)) if gap else ""
        print(t("cli.reflow.success", loc, spec=args.spec, gap_note=gap_note))
        sys.exit(0)
    else:
        reason = result.get("reason") or t("cli.reflow.unknown_reason", loc)
        print(t("cli.reflow.rejected", loc, reason=reason), file=sys.stderr)
        sys.exit(1)


def main():
    parser = argparse.ArgumentParser(
        description="Fenix CLI 工具集（人工操作子命令）",
    )
    parser.add_argument(
        "--project",
        "-p",
        default=None,
        help="项目根目录（默认当前目录，子命令前后位置均可）",
    )
    # 人读输出语言（add-framework-i18n-zh-en 5.1）：解析链 --lang > FENIX_LANG >
    # general.locale > zh；白名单外值回退 zh。退出码/行为语义/机器可读输出零变化。
    parser.add_argument(
        "--lang",
        default=None,
        help="人读输出语言（zh/en；缺省取 FENIX_LANG 环境变量或配置 general.locale，"
        "均未设时为 zh）",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_promote = subparsers.add_parser(
        "promote",
        help="晋升 drafted SPEC → ready/reviewing（按评审判定分流，软化+lint+transition）",
    )
    p_promote.add_argument("spec", help="要晋升的 SPEC 名称")
    # --project 同时挂在顶层与各子 parser 上，使其置于子命令之前或之后均可；
    # 子 parser 侧用 SUPPRESS 默认值，避免未传参时以 None 覆盖顶层已解析值
    # （与 fenix_spec.py 同构）。
    p_promote.add_argument(
        "--project",
        "-p",
        default=argparse.SUPPRESS,
        help="项目根目录（等价于顶层 --project，子命令前后位置均可）",
    )

    p_review = subparsers.add_parser(
        "review",
        help="重新评审 blocked SPEC（评审相关 blocked → reviewing）",
    )
    p_review.add_argument("spec", help="要重新评审的 SPEC 名称")
    p_review.add_argument(
        "--project",
        "-p",
        default=argparse.SUPPRESS,
        help="项目根目录（等价于顶层 --project，子命令前后位置均可）",
    )

    p_reflow = subparsers.add_parser(
        "reflow",
        help="task-gap 滞留 verified SPEC 人工回炉（verified → ready，重派实现者）",
    )
    p_reflow.add_argument("spec", help="要回炉的 SPEC 名称")
    p_reflow.add_argument(
        "--project",
        "-p",
        default=argparse.SUPPRESS,
        help="项目根目录（等价于顶层 --project，子命令前后位置均可）",
    )

    p_activate = subparsers.add_parser(
        "activate",
        help="激活待激活 SPEC（start_after manual → null，立即进入调度）",
    )
    p_activate.add_argument("spec", help="要激活的 SPEC 名称")
    p_activate.add_argument(
        "--project",
        "-p",
        default=argparse.SUPPRESS,
        help="项目根目录（等价于顶层 --project，子命令前后位置均可）",
    )

    # --lang 同 --project 双挂模式（子命令前后位置均可，SUPPRESS 防覆盖）
    for sub in (p_promote, p_review, p_reflow, p_activate):
        sub.add_argument(
            "--lang",
            default=argparse.SUPPRESS,
            help="人读输出语言（等价于顶层 --lang，子命令前后位置均可）",
        )

    args = parser.parse_args()
    # 语言解析链（cli-message-i18n）：main 最早处解析（错误提示自身需要语言）
    args.cli_locale = _resolve_cli_locale(args)

    # 兜底对齐 fenix_spec._run / fenix_archive 的统一错误口径：cmd_* 内的
    # 延迟导入（from core...）与 ConfigLoader.resolve_config 在框架文件损坏、
    # 配置 YAML 非法等环境问题时抛 ImportError/yaml.YAMLError 等，裸抛会以
    # traceback 收场且让操作者无法区分 SPEC 状态问题与环境损坏。统一转
    # stderr（附异常类型名，同 _run 泛化分支格式）+ exit 1。SystemExit 是
    # BaseException，各 cmd_* 成功/业务拒绝路径的 sys.exit 不被此兜底吞掉。
    try:
        if args.command == "promote":
            cmd_promote(args)
        elif args.command == "review":
            cmd_review(args)
        elif args.command == "reflow":
            cmd_reflow(args)
        elif args.command == "activate":
            cmd_activate(args)
    except Exception as e:
        print(
            t("cli.exec.failed", getattr(args, "cli_locale", "zh"),
              exc_type=type(e).__name__, exc=e),
            file=sys.stderr,
        )
        sys.exit(1)
    # 未知命令分支不存在：subparsers required=True 使 parse_args 对非法/缺失
    # 命令直接报错退出（code-review item 76318b16fefc），此处四分支已穷尽。


if __name__ == "__main__":
    main()
