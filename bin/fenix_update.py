#!/usr/bin/env python3
"""fenix_update.py — Fenix Harness 框架与 dsh-plugins 更新 CLI。

bin/fenix_update.py check|apply|status —— 与 dashboard 更新面共用同一引擎
（core/self_update.py 检查 / core/self_update_apply.py 应用编排），无
dashboard 的 CLI-only 部署可用（design D7）。

用法：
    python3 bin/fenix_update.py check    # 同步检查并回写状态（可加 --json）
    python3 bin/fenix_update.py apply    # 触发分离编排进程后立即退出（受理即返）
    python3 bin/fenix_update.py status   # 打印 status.json 摘要（可加 --json）

退出码：0 = 成功（有可用更新 / 受理 / 状态读取成功）；1 = 无更新
（check：已是最新或 source/无插件安装态；apply：无可用的框架更新）；
2 = 失败（查询失败 / 409 冲突 / 编排受理失败 / 检查被跳过——检查锁被占 /
apply：框架为源码形态）。
"""

import argparse
import json
import sys
from pathlib import Path

# bin/ 直跑形态：框架根入 sys.path（与 bin/ 既有 CLI 同款装配）
_FRAMEWORK_ROOT = Path(__file__).resolve().parents[1]
if str(_FRAMEWORK_ROOT) not in sys.path:
    sys.path.insert(0, str(_FRAMEWORK_ROOT))

EXIT_OK = 0
EXIT_NO_UPDATE = 1
EXIT_FAILURE = 2


def _cmd_check(args) -> int:
    from core.self_update import load_update_config, run_check

    cfg = load_update_config()
    status = run_check("cli", framework_root=_FRAMEWORK_ROOT, config=cfg)
    if status.get("skipped"):
        # run_check 检查锁被他方占用的短路形态（item 40609b2a5fea）：
        # {"skipped": "locked", "status": existing}，顶层无 framework/
        # plugins/last_error 键——继续走常规分支会因各段取空落入「已是
        # 最新」+ EXIT_NO_UPDATE，把「检查被跳过」伪装成「确认无更新」。
        # 此处单列文案与退出码（归 2 失败通道）；--json 仍透出原始短路
        # 形态供解析，退出码同口径。
        if args.json:
            print(json.dumps(status, ensure_ascii=False, indent=1))
        else:
            print("检查被跳过（他方检查进行中）")
        return EXIT_FAILURE
    framework = status.get("framework") or {}
    plugins = status.get("plugins") or {}
    if args.json:
        # --json 同样兑现退出码契约（item 850847f12e5a）：查询失败
        # （last_error 在场）返回 EXIT_FAILURE，payload 照常输出供解析，
        # 与 docstring「2 = 失败（查询失败……）」口径一致，避免按契约
        # 编写的 CI/批量调用方把 --json 模式下的失败误判为成功。
        print(json.dumps(status, ensure_ascii=False, indent=1))
        if status.get("last_error"):
            return EXIT_FAILURE
        # 「已是最新」同样兑现 1（item 61946bb27e37）：与非 json 分支的
        # EXIT_NO_UPDATE 口径一致，按契约编写的 --json 消费方无需解析
        # payload 即可与「有可用更新」（0）区分。
        if not framework.get("update_available") and not plugins.get("update_available"):
            return EXIT_NO_UPDATE
        return EXIT_OK
    if status.get("last_error"):
        print(f"检查失败: {status['last_error']}")
        return EXIT_FAILURE
    print(f"框架: 本地 {framework.get('local_version') or '—'}"
          f"（{framework.get('form')}）"
          f" 远端 {framework.get('remote_version') or '—'}")
    print(f"插件: 本地 {plugins.get('local_version') or '—'}"
          f"（{plugins.get('form')}）"
          f" 远端 {plugins.get('remote_version') or '—'}")
    if framework.get("update_available"):
        print(f"框架可更新 → {framework.get('remote_version')}："
              "执行 python3 bin/fenix_update.py apply 一键更新")
    if plugins.get("update_available"):
        print(f"dsh-plugins 可更新 → {plugins.get('remote_version')}")
    if not framework.get("update_available") and not plugins.get("update_available"):
        if framework.get("form") == "source":
            print("已是最新（源码形态：请以 git pull 更新，不参与制品更新）")
        else:
            print("已是最新")
        return EXIT_NO_UPDATE
    return EXIT_OK


def _cmd_apply(args) -> int:
    from core.self_update import FORM_SOURCE, read_framework_version, read_status
    from core.self_update_apply import spawn_apply

    local = read_framework_version(_FRAMEWORK_ROOT)
    if local.form == FORM_SOURCE:
        if args.json:
            # 早退分支同样兑现 --json（item 830a0c8010d1）：与 check --json
            # 的全路径 JSON 口径对齐，按契约编写的 CI/批量消费方在这两个场景
            # 拿到可解析的失败原因而非纯文本，退出码仍走失败/无更新通道。
            print(json.dumps({"ok": False, "reason": "source_form"}, ensure_ascii=False, indent=1))
        else:
            print("框架为源码形态（无 VERSION 文件），不参与制品更新——请 git pull")
        return EXIT_FAILURE
    st = read_status() or {}
    framework = st.get("framework") or {}
    if not framework.get("update_available"):
        if args.json:
            print(json.dumps({"ok": False, "reason": "no_update"}, ensure_ascii=False, indent=1))
        else:
            print("无可用的框架更新（请先执行 check）")
        return EXIT_NO_UPDATE
    result = spawn_apply(framework_root=_FRAMEWORK_ROOT, source="cli")
    if args.json:
        # 受理结果 JSON 输出（item 56a08ae77b00）：--json 旗标此前声明而
        # 未被消费，help 明示的「输出受理结果 JSON」契约落空；payload 键形
        # 与 spawn_apply 返回（{"ok","pid"} / {"ok":False,"conflict","error"}）
        # 一一对应，退出码与人类可读分支同口径。
        print(json.dumps(result, ensure_ascii=False, indent=1))
        return EXIT_OK if result.get("ok") else EXIT_FAILURE
    if result.get("ok"):
        print(f"更新编排已受理（分离进程 pid={result.get('pid')}）——"
              "进度与结果经 python3 bin/fenix_update.py status 轮询查看")
        return EXIT_OK
    print(f"更新受理失败: {result.get('error')}"
          + ("（409 冲突）" if result.get("conflict") else ""))
    return EXIT_FAILURE


def _cmd_status(args) -> int:
    from core.self_update import STATUS_PATH, read_status

    status = read_status()
    if args.json:
        print(json.dumps(status or {"checked": False}, ensure_ascii=False, indent=1))
        return EXIT_OK
    if not status:
        print(f"尚无更新检查记录（{STATUS_PATH} 不存在）——"
              "执行 python3 bin/fenix_update.py check 发起首次检查")
        return EXIT_OK
    framework = status.get("framework") or {}
    plugins = status.get("plugins") or {}
    apply_seg = status.get("apply") or {}
    print(f"上次检查: {status.get('last_check_at') or '—'}"
          + (f"（上次成功: {status['last_success_at']}）"
             if status.get("last_success_at") else ""))
    if status.get("last_error"):
        print(f"最近失败: {status['last_error']}")
    print(f"框架: {framework.get('local_version') or '—'}"
          f"（{framework.get('form')}） ← {framework.get('remote_version') or '—'}"
          + ("  [可更新]" if framework.get("update_available") else ""))
    print(f"插件: {plugins.get('local_version') or '—'}"
          f"（{plugins.get('form')}） ← {plugins.get('remote_version') or '—'}"
          + ("  [可更新]" if plugins.get("update_available") else ""))
    phase = apply_seg.get("phase")
    if phase and phase != "idle":
        print(f"应用编排: {phase}"
              + (f"（阶段: {' → '.join(s.get('stage', '?') for s in apply_seg.get('stages') or [] if isinstance(s, dict))}）"
                 if apply_seg.get("stages") else "")
              + (f"  [失败阶段: {apply_seg['failed_stage']}]" if apply_seg.get("failed_stage") else ""))
    return EXIT_OK


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="fenix_update", description="Fenix Harness 框架与 dsh-plugins 更新 CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check", help="同步检查更新并回写状态")
    p_check.add_argument("--json", action="store_true", help="输出完整状态 JSON")
    p_check.set_defaults(fn=_cmd_check)

    p_apply = sub.add_parser("apply", help="触发一键更新（分离编排进程，受理即返）")
    p_apply.add_argument("--json", action="store_true", help="输出受理结果 JSON")
    p_apply.set_defaults(fn=_cmd_apply)

    p_status = sub.add_parser("status", help="查看更新状态摘要")
    p_status.add_argument("--json", action="store_true", help="输出完整状态 JSON")
    p_status.set_defaults(fn=_cmd_status)

    args = parser.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
