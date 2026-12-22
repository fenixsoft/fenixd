#!/usr/bin/env python3
"""
fenixd_supervisor.py — Fenix Harness 外部看门狗（fix-admin-self-heal / fix-supervisor-hosting-chain）。

自杀式重启的根因：admin agent 是 daemon 的子进程，直接 kill daemon 会连带杀死
自己，导致「杀完重启」永远走不到、升级也发不出去。本 supervisor 独立于 daemon
运行，承担唯一的重启职责：

- daemon 意外退出（崩溃 / 被杀 / 被请求重启）后自动拉起
- 检测 .fenix/restart_request 文件 → SIGTERM daemon → 等退出 → 重启并清除请求
- .fenix/stop 文件存在时不再拉起（显式停止）
- 每次启动把时间戳写入 .fenix/daemon_started（供 admin/monitor 验证重启生效）

启动方式（推荐）：python3 .fenix/bin/fenixd_supervisor.py --project-root <root>
备选方式：cd <项目根> && python3 .fenix/bin/fenixd_supervisor.py

退出码协议（add-systemd-hosting，systemd Restart=on-failure 消费）：
  0   —— 有意退出：停机信号收尾（SIGTERM/SIGINT 转发收尾完成）或 .fenix/stop
         旗标在场退出（显式停止）。systemd 不拉回，unit 落 inactive。
  75  —— 有意放弃：启动失败熔断（supervisor_fused）或兜底收尸/收编复核超限
         放弃看护。unit 以 SuccessExitStatus=75 声明为成功——不被拉回，防
         熔断被 systemd 架空为「拉回→再熔断」告警风暴；恢复均人工。
  其余一切退出形态（SIGKILL、异常非零）→ systemd on-failure 拉回。
"""

import argparse
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import time
try:
    import fcntl
except ImportError:
    # W8：Windows 无 fcntl 模块——supervisor 是独立安装进程（stdlib-only，
    # 子项目根无 core/ 包可导入，平台原语以运行期等价内联而非 pal 导入），
    # 单实例锁运行期走 msvcrt.locking 等价（见 _acquire_supervisor_lock）；
    # Linux 导入路径不受影响。
    fcntl = None

# W8：Windows signal 模块缺 SIGKILL 属性（os.kill(pid, 9) 即 TerminateProcess
# 等价形态）；Linux 取模块原值。
_SIGKILL_NUM = getattr(signal, "SIGKILL", 9)
from datetime import datetime, timezone
from pathlib import Path

# cp1252 控制台防线（G1-05，code-review b4b8ad7f9474）：必须在模块顶部生效——
# 下方 _resolve_project_root() 在导入期即执行，其拼写近似 FATAL / 空值 FATAL /
# 路径解析 FATAL / -h 用法输出均含中文，若防线留在 main() 内（服务形态 NSSM
# 隐藏控制台下 stdout/stderr 走 cp1252），这些导入期分支会先于防线以
# UnicodeEncodeError 裸栈收场。文本流统一降级 errors="replace"（文件 sink 本
# 就是 UTF-8，不受影响）；与同目录 fenix_status.py / fenix_process.py 的模块
# 顶部兜底口径一致。main() 内同名分支保留为幂等调用。
if os.name == "nt":
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(errors="replace")
        except (AttributeError, OSError):
            pass


def _resolve_project_root() -> tuple:
    """解析目标项目根，返回 (Path, source 描述)。

    按 --project-root 参数 > FENIX_PROJECT_ROOT 环境变量 > Path.cwd() 解析；
    fix-supervisor-hosting-chain D1：移除 Path(__file__).resolve() 派生路径
    （该路径会跟随项目内 .fenix/bin 软链回到框架主树，导致子项目的 supervisor
    绑定错误目标）。解析结果以绝对路径规范化（expanduser().resolve()）。
    """
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--project-root", dest="project_root", default=None)
    # 导入态 argv 隔离（add-project-home-tab 全量回归实测）：本模块被 pytest
    # 测试文件导入（test_supervisor_hosting / test_stale_code_selfheal /
    # test_supervisor_log_single_write / test_systemd_hosting）时，
    # parse_known_args() 缺省读的是宿主 pytest 进程的 sys.argv——入口注入的
    # ``--basetemp=<worktree>/.fenix/pytest-basetemp`` 绝对路径一旦同时含
    # proj 与 root 子串（``/root/`` 前缀恒含 root；spec 名含 project 即含
    # proj），下方拼写近似守卫会把宿主参数误判为拼错的 --project-root 并
    # sys.exit(2)——import 期 SystemExit 直接触发 pytest INTERNALERROR，
    # 全量套件 exit 3 秒败（worktree 路径敏感，主树 basetemp 路径不含
    # proj 不触发）。故仅当 argv[0] 确为本脚本（真实 CLI 入口，含测试经
    # monkeypatch sys.argv 模拟 CLI 的形态）时才消费参数；宿主进程（argv[0]
    # 为 pytest 等）一律跳过解析、按 env/cwd 兜底——与旧导入态行为一致
    # （pytest argv 从不含 --project-root，argparse 结果同为 None）。
    if Path(sys.argv[0] if sys.argv else "").name == "fenixd_supervisor.py":
        args, unknown = parser.parse_known_args()
    else:
        args, unknown = parser.parse_known_args([])
    # code-review 1522e1224d6a：add_help=False 使 -h/--help 落入 unknown 且不
    # 命中下方拼写近似检测——按惯例查询用法的运维会看到 supervisor 在
    # cwd/FENIX_PROJECT_ROOT 解析出的项目上直接拉起 daemon（前台阻塞，Ctrl+C
    # 才优雅停机）。对请求性旗标显式打印一行用法后退出（argparse 惯例：帮助
    # 输出走 stdout、exit 0，与同目录标准 argparse 脚本的 --help 体验一致）；
    # 保持 parse_known_args 轻量口径，不引入完整 argparse。
    if "-h" in unknown or "--help" in unknown:
        print(
            "用法: fenixd_supervisor.py [--project-root <项目根>]\n"
            "  本脚本仅识别 --project-root；缺省时按 FENIX_PROJECT_ROOT 环境变量\n"
            "  或当前工作目录（cwd）解析目标项目根。",
        )
        sys.exit(0)
    # code-review 8acd5e209ae2：parse_known_args 会把拼错的 --project-root
    # （如 --project-roots / --projet-root）静默丢弃并回退 FENIX_PROJECT_ROOT /
    # cwd 解析——cwd 恰为另一个已初始化的 Fenix Harness 项目时，supervisor 会成功
    # 启动并看护错误项目且无任何告警，运维脚本上静默错绑比快速失败危害大。
    # 本脚本不向 daemon 转发任何未知参数（start_daemon 固定 argv），故只对
    # 「形似 --project-root 拼写近似」的未知参数快速失败：分隔符归一后同时
    # 命中 proj / root 两段即判定（覆盖 --project-roots、--project_root、
    # --projet-root 等变体），其余未知参数维持原有静默忽略不误伤。
    suspect_args = []
    for arg in unknown:
        if not arg.startswith("-"):
            continue
        normalized = arg.lower().replace("-", "").replace("_", "")
        if "proj" in normalized and "root" in normalized:
            suspect_args.append(arg)
    if suspect_args:
        print(
            f"FATAL: 未识别的参数 {suspect_args}——疑似 --project-root 拼写错误，"
            "按原逻辑会被静默丢弃并回退 FENIX_PROJECT_ROOT/cwd 解析项目根，"
            "存在看护错误项目的风险，故拒绝启动。\n"
            "  请改用 --project-root <项目根>（本脚本仅识别该参数）。",
            file=sys.stderr,
        )
        sys.exit(2)
    # code-review 6b192d4a918d：显式传参但值为空（--project-root "" /
    # --project-root=）与上方拼写近似参数同属静默错绑——default=None 下
    # args.project_root == "" 只可能来自显式传空，按 8acd5e209ae2 同一口径
    # 快速失败，拒绝启动。
    if args.project_root == "":
        print(
            "FATAL: --project-root 显式传入了空值——按原逻辑会被静默忽略并回退 "
            "FENIX_PROJECT_ROOT/cwd 解析项目根，存在看护错误项目的风险，故拒绝启动。\n"
            "  请改用 --project-root <项目根>（本脚本仅识别该参数）。",
            file=sys.stderr,
        )
        sys.exit(2)
    # code-review 946a6b1629b5：三路解析的 expanduser().resolve() 原先无异常包裹
    # ——FENIX_PROJECT_ROOT 为 ~ 前缀且 HOME 未设置时 expanduser 抛 RuntimeError、
    # 异常路径字符（含空字节）可致构造/resolve 抛 ValueError/OSError，进程在模块
    # 导入期以裸 traceback 退出（exit 1），运维拿到的是调用栈而非指向解析来源的
    # 可读提示。收口进 try：按本脚本既有 FATAL 风格输出含解析来源与原始值的错误，
    # 以参数错误语义的 exit 2 退出，与 main() 的 .fenix 缺失守卫处置口径对齐
    # （同目录 fenix_spec.py / fenix_archive.py 对同场景已是此防护）。
    source = "当前工作目录（cwd）"
    raw = "<工作目录不可读取>"
    try:
        if args.project_root:
            source, raw = "参数 --project-root", args.project_root
        else:
            env_root = os.environ.get("FENIX_PROJECT_ROOT")
            if env_root:
                source, raw = "环境变量 FENIX_PROJECT_ROOT", env_root
            else:
                raw = str(Path.cwd())
        return Path(raw).expanduser().resolve(), source
    except (ValueError, OSError, RuntimeError) as e:
        print(
            f"FATAL: 无法解析项目根路径: {e}。\n"
            f"  解析来源: {source}\n"
            f"  原始值: {raw}\n"
            f"  请确认该路径有效（~ 展开失败时检查 HOME 环境变量），"
            f"并显式指定 --project-root 或修正 FENIX_PROJECT_ROOT。",
            file=sys.stderr,
        )
        sys.exit(2)


PROJECT_ROOT, PROJECT_ROOT_SOURCE = _resolve_project_root()
FENIX_DIR = PROJECT_ROOT / ".fenix"
RESTART_REQUEST = FENIX_DIR / "restart_request"
STOP_FLAG = FENIX_DIR / "stop"
DAEMON_STARTED = FENIX_DIR / "daemon_started"
LOG_FILE = FENIX_DIR / "logs" / "supervisor.log"

# SIGKILL 等待缺省（旧硬编码 60s，interrupt-recovery-preserve D2 起为可配）：
# 排水模式下必须 ≥ daemon 排水窗口 + 固定余量，否则排水期被 SIGKILL 截断。
DEFAULT_SIGKILL_WAIT_SECONDS = 60
# evo-drain-inflight-run-protection 1.1/1.2：planned restart 收口路径专用回退
# （shutdown≤0 时），与 core/config.py 同名常量双侧同源（supervisor 不能反向
# import core，同字面 + 注释互指为 DRAIN_MARGIN_SECONDS 先例的协调方式）。
# 取值 = 目标排水窗 300s + PLANNED_DRAIN_TERMINATE_MARGIN_SECONDS 10s，使
# shutdown=0 部署的有效排水窗恰为 300s。仅作用 restart_request 收口路径；
# stop flag / SIGTERM 停机路径保持 DEFAULT_SIGKILL_WAIT_SECONDS=60 回退
# （shutdown=0 是部署对快速停机的显式申报，回退值全局提大会破坏该语义）。
PLANNED_RESTART_SIGKILL_WAIT_FALLBACK_SECONDS = 310
# 相对 admin.shutdown_drain_seconds 的固定余量（与 fenixd.py 的
# SUPERVISOR_KILL_MARGIN_SECONDS 同值，保证 daemon 排水期不被 supervisor 截断）。
DRAIN_MARGIN_SECONDS = 120

# ── 启动失败熔断（add-stale-code-selfheal D4）──────────────────────────
# 自动重启（陈旧自愈）会把新代码引入运行中的系统——若新代码无法启动则形成
# 「拉起→秒退→拉起」循环。daemon 启动后窗口内退出计为一次启动失败，连续失败
# 达阈值停止自动拉起：写熔断标记（.fenix/supervisor_fused）+ critical 告警，
# 人工修复代码后清除标记（或重启 supervisor 进程）恢复。阈值语义与停止路径的
# SIGKILL/排水常数相反（那些约束「停止」的宽限，这里判定「启动是否成功」），
# 刻意不共用同一常数。
SUPERVISOR_STARTUP_FAIL_WINDOW_SECONDS = 60
SUPERVISOR_STARTUP_FAIL_THRESHOLD = 3

# ── 兜底收尸等待上限（code-review 9266d3b0bff3）──────────────────────────
# 监视循环外的兜底 proc.wait() 原为无超时：daemon 陷不可中断睡眠（D 状态，
# NFS/存储抖动常见诱因）时 SIGKILL 也无法终结，supervisor 将无限期阻塞——
# 此后 stop/restart 请求无人消费，看门狗职责静默失效。改为带上限的等待
# 循环（单轮 DAEMON_REAP_WAIT_SECONDS × 至多 DAEMON_REAP_WAIT_ATTEMPTS 轮），
# 超限仍收不到尸则记 CRITICAL 放弃看护退出。刻意不重走拉起：旧 daemon 仍
# 存活并持有 daemon 单例锁，新拉起必秒退、被误计启动失败致假熔断。
DAEMON_REAP_WAIT_SECONDS = 60
DAEMON_REAP_WAIT_ATTEMPTS = 5

# ── 有意退出码（add-systemd-hosting，与 unit 模板 SuccessExitStatus 成对）──
# 数值与 core/systemd_hosting.py 的 SUPERVISOR_GAVE_UP_EXIT_CODE 成对维护。
# 0=停机收尾/stop 旗标（systemd on-failure 本就不拉回）；75=熔断/放弃看护，
# 经 SuccessExitStatus=75 声明为成功——不被拉回，防熔断被架空为告警风暴。
EXIT_CLEAN = 0
EXIT_GAVE_UP = 75


def _fuse_marker() -> Path:
    """熔断标记路径（调用时经 FENIX_DIR 解析，供测试注入 FENIX_DIR 后随动）。"""
    return FENIX_DIR / "supervisor_fused"


def _compute_startup_outcome(alive_seconds: float, fail_count: int) -> int:
    """纯函数：存活 < 窗口计一次启动失败；≥ 窗口重置计数为 0。

    供熔断判定与单测隔离：alive ≥ SUPERVISOR_STARTUP_FAIL_WINDOW_SECONDS 时
    返回 0（本次启动成功，连续失败计数清零）。
    """
    if alive_seconds < SUPERVISOR_STARTUP_FAIL_WINDOW_SECONDS:
        return fail_count + 1
    return 0


def _fuse_blocked() -> bool:
    """熔断标记判定：标记存在且 pid 等于当前 supervisor 进程 → 熔断生效。

    新 supervisor 进程（pid 不同）不继承旧熔断——「重启 supervisor 进程」即
    天然清除熔断状态（与「人工删除标记文件」均为恢复路径）；旧标记按无效处理
    （顺带清理，避免误读残留）；标记损坏/不可读同按未熔断处理（记日志并清理）。
    """
    marker = _fuse_marker()
    try:
        if not marker.is_file():
            return False
        data = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        # 标记损坏/不可读（外部改坏、磁盘问题）：按未熔断 fail-open 处理，但须
        # 留观测痕迹并清理残留（与下方 pid 不匹配路径对称）——否则「拉起→秒退→
        # 拉起」循环无痕恢复且 supervisor.log 零线索（code-review c13d4e9720ad）。
        log(f"fuse marker corrupt/unreadable — treated as not fused (non-blocking): {e}")
        try:
            marker.unlink(missing_ok=True)
        except OSError:
            pass
        return False
    if isinstance(data, dict) and data.get("pid") == os.getpid():
        return True
    # 标记来自其它 supervisor 进程（或格式损坏）→ 无效，清理后不熔断
    try:
        marker.unlink(missing_ok=True)
    except OSError:
        pass
    return False


def _atomic_write_text(target: Path, text: str, tmp_prefix: str, label: str) -> bool:
    """原子写入文本文件的共用实现（mkstemp → fsync → chmod → os.replace，失败清理 tmp）。

    chmod 对齐 core.fs_utils.atomic_write_text 单点口径（apply_mode 缺省开）：
    mkstemp 产物恒 0600，rename 前尽力而为修复——目标已存在时继承既有模式
    （stat.S_IMODE），否则 0o644；OSError 吞掉不阻断（code-review 2357128bd576）。

    mkdir 也在保护内（.fenix 只读/权限异常等）：任一步 OSError → 清理 tmp、
    经 log 记 ``{label} write failed (non-blocking)`` 并返回 False，不炸穿
    调用方；成功返回 True（成功日志文案各异，由各调用方自带）。
    """
    try:
        FENIX_DIR.mkdir(parents=True, exist_ok=True)
        tmp_fd, tmp_path = tempfile.mkstemp(
            prefix=tmp_prefix,
            suffix=".tmp",
            dir=str(FENIX_DIR),
        )
        try:
            # fdopen 本身可能抛异常（如 fd 无效）：此时 fd 尚未被接管，
            # 下方 except BaseException 只 unlink 临时路径不关 fd，会泄漏
            # 描述符，显式兜底关闭后再 raise（对齐 fixture_scheduling_showcase
            # / fenix_detect_artifacts 同型助手，code-review item 804a6cf78f92）。
            try:
                f = os.fdopen(tmp_fd, "w", encoding="utf-8")
            except Exception:
                try:
                    os.close(tmp_fd)
                except OSError:
                    pass
                raise
            with f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            # 尽力而为 chmod（对齐 fs_utils 单点口径）：目标已存在时继承既有
            # 模式，否则 0644；失败不阻断写入。
            try:
                try:
                    mode = stat.S_IMODE(os.stat(target).st_mode)
                except FileNotFoundError:
                    mode = 0o644
                os.chmod(tmp_path, mode)
            except OSError:
                pass
            os.replace(tmp_path, str(target))
        except BaseException:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise
        return True
    except OSError as e:
        log(f"{label} write failed (non-blocking): {e}")
        return False


def _atomic_write_json(target: Path, data: dict, tmp_prefix: str, label: str) -> bool:
    """原子写入 JSON 文件：序列化后走 _atomic_write_text 同一原子写实现。

    code-review 67015590c6ce：_write_fuse_marker / _write_supervisor_runtime /
    _write_daemon_runtime 三处近乎逐行相同的原子写样板收敛为单一实现，消除
    「同型逻辑多处内联、只改一处不改其余」的漂移面（本脚本漂移前科见
    _terminate_daemon docstring 引用的 interrupt-recovery-preserve D2）；
    code-review 3f99b6283270：daemon_started 时间戳标记亦统一到该口径，
    免除 write_text 直接截断写的半写/零写窗口被 admin/monitor 误读。
    """
    return _atomic_write_text(
        target, json.dumps(data, ensure_ascii=False), tmp_prefix, label
    )


def _write_fuse_marker(fail_count: int) -> None:
    """原子写入熔断标记（.fenix/supervisor_fused，含时间戳/失败次数/pid）。"""
    data = {"pid": os.getpid(), "failures": fail_count, "created": _now_iso()}
    if _atomic_write_json(_fuse_marker(), data, ".supervisor_fused.", "fuse marker"):
        log(f"fuse marker written: {_fuse_marker()} (failures={fail_count})")


def _write_fuse_alert() -> None:
    """熔断触发时经既有告警通道（AdminStore）产出 critical 告警。

    supervisor 是独立进程，写告警需把 .fenix/（FENIX_DIR）加入 sys.path 并实例化
    AdminStore；core 包经 .fenix/core → 框架 core/ 软链解析，项目布局缺该软链时
    导入失败。import/写入失败降级为日志（熔断标记与 supervisor.log critical 记录
    已落盘，告警是增强通道）。测试可用替身注入替换。
    """
    try:
        if str(FENIX_DIR) not in sys.path:
            sys.path.insert(0, str(FENIX_DIR))
        from core.admin_store import AdminStore, ESCALATION

        store = AdminStore(PROJECT_ROOT)
        store.append(
            {
                "kind": ESCALATION,
                "signal_type": "supervisor_fused",
                "spec": None,
                "severity": "critical",
                "description": "daemon 连续启动失败，已停止自动拉起"
                "（熔断标记 .fenix/supervisor_fused）",
                "evidence": (
                    f"连续 {SUPERVISOR_STARTUP_FAIL_THRESHOLD} 次启动后 "
                    f"{SUPERVISOR_STARTUP_FAIL_WINDOW_SECONDS}s 内退出"
                ),
                "action_taken": "supervisor 熔断：停止自动拉起，升级人工",
                "recommended_action": (
                    "修复 daemon 启动失败根因（多为陈旧自愈刚引入的新代码）→ 删除 "
                    ".fenix/supervisor_fused 熔断标记 → 重启 supervisor（或直接重启 "
                    "supervisor 进程，其不继承旧熔断）"
                ),
            }
        )
    except ImportError as e:  # 多为布局缺软链：给出排障指引
        log(
            f"fuse alert write failed (non-blocking): {e}"
            f"（导入失败：检查 {FENIX_DIR / 'core'} 软链是否指向框架 core/）"
        )
    except Exception as e:  # noqa: BLE001 — 告警通道非关键路径，失败降级日志
        log(f"fuse alert write failed (non-blocking): {e}")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load_shutdown_drain_seconds() -> int:
    """读取项目级 .fenix/config.yaml 的 admin.shutdown_drain_seconds（D2）。

    解析失败（文件缺失/非 YAML/字段缺失/非法值）回退 0 —— 调用方按
    ``0 = 现行快速停机`` 语义回退 DEFAULT_SIGKILL_WAIT_SECONDS，保持向后兼容。

    已知限制（code-review 7be89eb40a71）：本函数只读**项目级**
    .fenix/config.yaml，不与用户级 ~/.fenix/config.yaml 深合并——与 daemon 侧
    ``_shutdown_drain_seconds``（经 ConfigLoader.resolve_config 合并读取、
    缺省 1800）配置源不同。admin.shutdown_drain_seconds 只配在用户级时，
    daemon 按合并值排水而本侧按「缺失回退 0」走 60s SIGKILL 等待，排水会被
    截断；daemon 启动自检 ``_check_supervisor_drain_consistency`` 的 WARNING
    文案已指向该限制。未收敛同源的原因：合并读取（含 1800 缺省）会改变
    「项目级未配置 → 60s」既有契约，且使 TestSupervisorWait 的回退断言依赖
    宿主用户级配置（conftest 不隔离 HOME），影响面大于收益，先以标注 +
    自检指向缓解。
    """
    cfg_path = FENIX_DIR / "config.yaml"
    try:
        import yaml

        if not cfg_path.exists():
            return 0
        data = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return 0
        admin = data.get("admin")
        if not isinstance(admin, dict):
            return 0
        raw = admin.get("shutdown_drain_seconds")
        if raw is None:
            return 0
        # 严格整数口径（code-review item 71b46f333912，比照 core/pm_engine/
        # budget.py d769c8f9b968/ae68484c51b3）：仅 int 且非 bool 合法，非 int
        # （数字字符串/浮点/bool）一律非法回退 0。旧写法 int(raw) 会接受 "300"、
        # 把 300.7 截断为 300、把 true 折算为 1——true 时静默得到排水 1s、
        # SIGKILL 等待窗 121s，既非配置真值也非回退缺省。
        if isinstance(raw, bool) or not isinstance(raw, int):
            log(
                f"解析 {cfg_path} 的 admin.shutdown_drain_seconds 失败，回退 0 "
                f"(non-blocking): 非整数类型 {type(raw).__name__}（仅接受整数）"
            )
            return 0
        return raw if raw >= 0 else 0
    except ImportError:
        # PyYAML 缺失时按契约回退 0（= 现行快速停机），仅告警不中断看门狗
        log("PyYAML 未安装，无法解析 admin.shutdown_drain_seconds，回退 0 (non-blocking)")
        return 0
    except Exception as e:
        # 其余解析/读取异常（YAML 损坏、非法值、权限等）同样按契约回退 0，
        # 但须留观测痕迹——否则排水窗口被无声截断且 supervisor.log 零线索
        log(f"解析 {cfg_path} 的 admin.shutdown_drain_seconds 失败，回退 0 (non-blocking): {e}")
        return 0


def _sigkill_wait_seconds(planned_restart: bool = False) -> int:
    """SIGKILL 等待窗口 = admin.shutdown_drain_seconds + 120s 余量；0 时回退。

    interrupt-recovery-preserve D2：禁止只改 daemon 不改 supervisor——排水窗口
    启用后 supervisor 的 SIGKILL 等待必须不小于 daemon 排水上限，否则排水形同
    虚设。配置缺失/解析失败时按路径回退，行为与各自旧版一致：

    - ``planned_restart=False``（缺省，stop flag / SIGTERM 停机 / 启动收编路径）：
      回退 DEFAULT_SIGKILL_WAIT_SECONDS（60s），停机语义不变。
    - ``planned_restart=True``（restart_request 收口路径，evo-drain-inflight-
      run-protection 1.1/1.2）：回退 PLANNED_RESTART_SIGKILL_WAIT_FALLBACK_
      SECONDS（310s，与 core/config.py planned 分支双侧同源），使 shutdown=0
      部署的有效 restart 排水窗 ≥300s——旧 60s 回退被 daemon 侧 planned 分支
      夹紧成 50s，已四次截杀在飞 run（2026-11-10 code-review-1794326531 等）。

    shutdown>0 时两路径同值（drain + DRAIN_MARGIN_SECONDS），回退值只影响
    快速停机申报（shutdown≤0）部署。
    """
    drain = _load_shutdown_drain_seconds()
    if drain <= 0:
        if planned_restart:
            return PLANNED_RESTART_SIGKILL_WAIT_FALLBACK_SECONDS
        return DEFAULT_SIGKILL_WAIT_SECONDS
    return drain + DRAIN_MARGIN_SECONDS


# stdout→LOG_FILE 重定向探测结果缓存：(LOG_FILE 路径, 结论)。该前提（启动命令
# 把 stdout 重定向到 supervisor.log）在进程生命周期内不变，log() 高频路径按
# LOG_FILE 路径惰性缓存探测结果、只探测一次，免去每行日志的 fstat/stat 开销；
# 键含路径，测试 monkeypatch LOG_FILE 后缓存随路径变化自然失效（code-review
# 35745315e198）。
_stdout_redirect_cache = None


def _probe_stdout_points_to_log_file() -> bool:
    """stdout 是否已被重定向到 LOG_FILE（同一文件）。

    实际启动命令把 stdout 与 stderr 都重定向到同一文件
    （`python3 .fenix/bin/fenixd_supervisor.py ... >> .fenix/logs/supervisor.log
    2>&1`），此时若 log() 仍 print 会与文件写形成每行双写。用
    (st_dev, st_ino) 比较 stdout 与 LOG_FILE 是否同一文件；LOG_FILE 尚不存在
    （首次启动尚未 mkdir）时按 inode 无法比较，回退 /proc/self/fd/1 路径解析。
    """
    try:
        out_stat = os.fstat(sys.stdout.fileno())
        try:
            log_stat = LOG_FILE.stat()
        except OSError:
            # LOG_FILE 尚不存在：/proc 路径解析兜底（realpath 规范化比较）
            try:
                fd_link = os.readlink("/proc/self/fd/1")
            except OSError:
                return False
            return os.path.realpath(fd_link) == str(LOG_FILE)
        return (out_stat.st_dev, out_stat.st_ino) == (log_stat.st_dev, log_stat.st_ino)
    except (OSError, ValueError, AttributeError):
        return False


def _stdout_points_to_log_file() -> bool:
    """stdout 是否已被重定向到 LOG_FILE（探测结果按 LOG_FILE 路径惰性缓存）。"""
    global _stdout_redirect_cache
    cache_key = str(LOG_FILE)
    cached = _stdout_redirect_cache
    if cached is not None and cached[0] == cache_key:
        return cached[1]
    result = _probe_stdout_points_to_log_file()
    _stdout_redirect_cache = (cache_key, result)
    return result


def log(msg: str):
    line = f"{_now_iso()} supervisor: {msg}"
    # fix-observability-gaps 4.2：文件写为唯一 sink（stdout 已被重定向到同一
    # LOG_FILE 时不再 print——否则每行双写）。控制台可见性仅当 stdout 未被
    # 重定向到 LOG_FILE 时保留（直接终端运行仍可看到实时日志）。
    if not _stdout_points_to_log_file():
        # stdout 管道破裂（EPIPE/EBADF/closed file/UnicodeEncodeError）不得炸穿
        # 看门狗：与文件 sink 同口径吞错，降级为仅文件写（文件写紧随其后）。
        try:
            print(line, flush=True)
        except (OSError, ValueError):
            pass
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


# ── 启动自报：SIGKILL 等待窗口与启动时间戳（fix-daemon-lifecycle-races D2）──────
# supervisor 每次启动时原子覆写 supervisor_runtime.json，供 daemon 启动
# 自检读取：文件缺失 = 旧代码 supervisor 进程未升级（排水窗口可能被截断）；
# sigkill_wait < drain+120 = 配置漂移（建议重启 supervisor）。
# 路径在调用时经 FENIX_DIR 解析（而非模块加载时固化），保证测试注入
# FENIX_DIR 后写入目标随动。


def _supervisor_runtime_file() -> Path:
    return FENIX_DIR / "supervisor_runtime.json"


def _script_hash() -> str:
    """supervisor 脚本内容 sha256（读取失败返回空串，调用方省略该键）。"""
    try:
        import hashlib

        return hashlib.sha256(Path(__file__).absolute().read_bytes()).hexdigest()
    except OSError:
        return ""


def _write_supervisor_runtime() -> None:
    """原子写入 .fenix/supervisor_runtime.json（temp + rename）。

    fix-supervisor-hosting-chain D1/1.3：除既有 sigkill_wait / started_at 外
    追加 pid（自身进程 pid）、script_hash（本脚本内容 sha256，读取失败省略该键
    不中断）、project_root（解析出的绝对项目根）。
    """
    data = {
        "sigkill_wait": _sigkill_wait_seconds(),
        "started_at": _now_iso(),
        "pid": os.getpid(),
        "project_root": str(PROJECT_ROOT),
    }
    script_hash = _script_hash()
    if script_hash:
        data["script_hash"] = script_hash
    if _atomic_write_json(
        _supervisor_runtime_file(), data, ".supervisor_runtime.", "supervisor_runtime"
    ):
        log(
            f"supervisor_runtime written: sigkill_wait={data['sigkill_wait']}s, "
            f"started_at={data['started_at']}, pid={data['pid']}"
        )


def start_daemon():
    """启动 daemon 子进程（经 .fenix/fenixd.py 软链，保持其 FENIX_DIR 解析正确）。

    写 daemon_started 标记与 Popen 均包 OSError 保护：.fenix 只读/磁盘满等
    异常不再炸穿 main 循环致看门狗无痕退出（daemon 此后永无人拉起）。标记
    写失败仅记日志继续拉起；Popen 失败则删除刚写的伪时间戳（避免 admin/monitor
    误判重启已生效）并返回 None，由调用方按启动失败计数。
    """
    # 原子写口径与 fuse marker / supervisor_runtime / daemon_runtime 统一
    # （code-review 3f99b6283270）：失败已由 _atomic_write_text 记日志，
    # 非阻塞继续拉起（读侧 admin/monitor 以该文件判定重启是否生效）。
    _atomic_write_text(
        DAEMON_STARTED, _now_iso() + "\n", ".daemon_started.", "daemon_started"
    )
    try:
        return subprocess.Popen(
            [sys.executable, ".fenix/fenixd.py"],
            cwd=str(PROJECT_ROOT),
            env=os.environ.copy(),
        )
    except OSError as e:
        log(f"daemon spawn failed: {e}")
        try:
            if DAEMON_STARTED.exists():
                DAEMON_STARTED.unlink()
        except OSError:
            pass
        return None


# ── 遗留 daemon 收编（SIGKILL supervisor 后重启的双 daemon / 误熔断防护）──────
# SIGTERM/SIGINT 有转发收尾（见下方停机信号一节），SIGKILL 无法捕获：supervisor
# 被 SIGKILL 后旧 daemon 仍存活，新 supervisor 启动时无条件 start_daemon——daemon
# 有单例守卫时新 daemon 秒退被误计启动失败、连计 3 次触发熔断 critical 误告警
# （服务实际健康），无守卫时双 daemon 并发写 .fenix。故 daemon 拉起成功后把 pid
# 原子记录到 .fenix/daemon_runtime.json（supervisor 被杀后唯一存活的线索），拉起
# 前先检测收编。路径在调用时经 FENIX_DIR 解析（_fuse_marker 同款），测试注入随动。


def _daemon_runtime_file() -> Path:
    return FENIX_DIR / "daemon_runtime.json"


def _proc_starttime(pid: int):
    """读 /proc/<pid>/stat 的进程启动时刻（字段 22，系统启动后的时钟节拍数）。

    pid 回收精判用（code-review cf31d38b22a1）：pid 被复用后新进程的 starttime
    必然不同（内核单调递增），据此可判定 daemon_runtime.json 记录的 pid 是否
    仍是当年拉起的那个 daemon 进程。comm 字段（第 2 项）可含空格/括号，故以
    最后一个 ')' 切开，其后首项为 state（字段 3），starttime 相对索引 19。
    Windows（G1-04 过机复验补齐）：无 /proc，经 ctypes GetProcessTimes 取
    进程创建时刻 FILETIME（100ns 自 1601-01-01）——单位与 Linux 不同无关
    紧要，本文件只做「同 pid 现读值 vs 记录值」等值比对；跨平台自洽因记录
    侧 _write_daemon_runtime 与现读侧同走本函数。stdlib-only 纪律不变
    （ctypes 属 stdlib，不违反 W8「不导 pal」约定）。
    读取失败（进程已退 / 非 Linux / 权限）返回 None。
    """
    try:
        stat = Path(f"/proc/{pid}/stat").read_bytes()
        fields = stat.rsplit(b")", 1)[1].split()
        return int(fields[19])
    except (OSError, ValueError, IndexError):
        pass
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.windll.kernel32
        creation = wintypes.FILETIME()
        exit_ft, kernel_ft, user_ft = (wintypes.FILETIME(),
                                       wintypes.FILETIME(), wintypes.FILETIME())
        # PROCESS_QUERY_LIMITED_INFORMATION：跨 uid 最小查询权（Vista+）
        h = k32.OpenProcess(0x1000, False, pid)
        if not h:
            return None
        try:
            if not k32.GetProcessTimes(h, ctypes.byref(creation),
                                       ctypes.byref(exit_ft),
                                       ctypes.byref(kernel_ft),
                                       ctypes.byref(user_ft)):
                return None
            return (creation.dwHighDateTime << 32) | creation.dwLowDateTime
        finally:
            k32.CloseHandle(h)
    except Exception:
        return None


def _write_daemon_runtime(pid: int) -> None:
    """daemon 拉起成功后原子记录其 pid（temp + rename，供重启后收编检测）。

    写入失败降级日志：收编检测退化为旧行为（无条件拉起），不炸穿主循环。
    proc_starttime（code-review cf31d38b22a1）：写盘时一并记录该进程的
    /proc/<pid>/stat 启动时刻，收编侧据此精判 pid 是否被回收复用（读取失败
    省略该键，收编侧回退既有 cmdline 宽松校验，见 _adopt_leftover_daemon）。
    """
    data = {"pid": pid, "started_at": _now_iso()}
    starttime = _proc_starttime(pid)
    if starttime is not None:
        data["proc_starttime"] = starttime
    _atomic_write_json(
        _daemon_runtime_file(), data, ".daemon_runtime.", "daemon_runtime"
    )


def _pid_alive(pid: int):
    """os.kill(pid, 0) 存活探查三态：True 存活 / False 已退出 / None 权限受限。

    code-review 15557c8e364a：进程存在但属其它用户（或容器 uid 边界）时
    os.kill(pid, 0) 抛 PermissionError（EPERM）。若与 ESRCH 一并按 OSError
    「进程不存在」处理，会跳过收编随后无条件拉起 → 双 daemon 并发写 .fenix，
    与「宁可多等不双拉」的保守取向相悖。故两态须由调用方区分处置。

    W8：os.kill(pid, 0) 在 Windows 是 TerminateProcess（会把探活目标杀掉），
    Windows 分支换 psutil 原生探活（requirements-win32.txt 必选依赖）；
    EPERM 三态在 Windows 无对应形态，布尔收敛（与「EPERM=按存活」的保守
    方向同向）。Linux 三态语义逐位不变。
    """
    if os.name == "nt":
        import psutil

        return bool(psutil.pid_exists(pid))
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return None
    return True


def _proc_state(pid: int) -> "str | None":
    """读 /proc/<pid>/stat 的进程状态字段（Z=zombie 待收尸）；不可读返回 None。

    code-review item 70aae27faf6f：PID 1 不收尸孤儿的容器环境（无 tini/init
    的常见 Docker 部署）中，旧 daemon 退出即成持久 zombie——SIGTERM/SIGKILL
    对 zombie 均无效果、starttime 仍与记录一致、os.kill(pid, 0) 探活恒真，
    仅按 _pid_alive 复核会把它误判成 D 状态存活进程而放弃看护。
    """
    try:
        # comm 字节由内核原样写入不可信（可含任意非 UTF-8 序列），与 _proc_starttime 同走 read_bytes
        stat = Path(f"/proc/{pid}/stat").read_bytes()
    except OSError:
        return None
    # comm 字段可含空格与括号，状态字段是最后一个 ')' 之后的第 1 个字段
    tail = stat.rsplit(b")", 1)[1].split()
    return tail[0].decode("ascii", "replace") if tail else None


def _pid_reaped(pid: int) -> bool:
    """进程已退出（ESRCH）或已成 zombie 待收尸——两者都可直接放行拉起。"""
    if _pid_alive(pid) is False:
        return True
    return _proc_state(pid) == "Z"


def _adopt_leftover_daemon() -> bool:
    """拉起新 daemon 前收编 SIGKILL 遗留的存活旧 daemon（先收编再拉起）。

    读 daemon_runtime.json 记录的 pid：文件缺失/损坏按无旧 daemon 处理；
    os.kill(pid, 0) 报进程不存在（ESRCH，正常重启路径）同样跳过。EPERM（存活
    但属其它用户/uid 边界，code-review 15557c8e364a）按存活保守处理：收编
    序列中信号被拒时等待 sigkill_wait 超时后放行拉起（跳过收编立即拉起会
    双 daemon）。存活则按既有
    停止路径同款 SIGTERM → 等待（sigkill_wait 窗口）→ 超时 SIGKILL 收编，
    等待与收编均不计入启动失败熔断。pid 回收误判（存活但非 daemon）优先比对
    daemon_runtime.json 记录的 /proc/<pid>/stat 启动时刻（proc_starttime，
    code-review cf31d38b22a1：starttime 内核单调，pid 被编辑器/tail 等无关
    进程复用后必然不同，不再误发 SIGTERM/SIGKILL）；记录缺失（旧版 runtime
    文件 / 写盘时读取失败）回退 cmdline 含 Fenix Harness 字样的宽松校验（仅缓解），
    cmdline 不可读按存活保守处理（宁可多等不双拉）。os.kill(pid, 0) 对
    zombie 仍返回真：正常主机上旧 supervisor 死后 daemon 已 re-parent 由
    init 收尸、通常见不到 zombie，但 PID 1 不收尸孤儿的容器环境中旧 daemon
    退出即成持久 zombie——探活与状态字段（_pid_reaped）把它按「已退出待
    收尸」放行拉起，不再误判成 D 状态存活进程（code-review item
    70aae27faf6f）。

    返回 True=可放行拉起；False=放弃拉起（code-review 0c19b214e411）：SIGKILL
    后不再盲等 5s 即放行，改为轮询 _pid_alive 复核死亡（总时限与兜底收尸
    _wait_daemon_exit 同款：DAEMON_REAP_WAIT_ATTEMPTS × DAEMON_REAP_WAIT_SECONDS）
    ——旧 daemon 陷不可中断睡眠（D 状态）时 SIGKILL 不生效，放行拉起会因 daemon
    单例锁秒退、被误计启动失败连计假熔断，且主循环随即以新 pid 覆写
    daemon_runtime.json、旧 D 状态 pid 线索丢失。超限仍存活按「兜底收尸超限」
    同款处置：返回 False 放弃拉起，调用方退出看护（daemon_runtime.json 保持
    指向旧 pid 供人工处置）。停机信号/stop 旗标在两段收编等待窗内置位时提前
    返回 True（code-review fce505b98f54）：主循环收编后的旗标复查即刻走既有
    停机出口，不会真拉起新 daemon。
    """
    try:
        data = json.loads(_daemon_runtime_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    pid = data.get("pid") if isinstance(data, dict) else None
    # bool 是 int 子类（item 5578bb1f89b9）：runtime 文件损坏为 "pid": true
    # 时 True（==1）会通过纯 int 校验、信号误发到 PID 1，比照
    # _load_shutdown_drain_seconds 同款口径显式排除 bool。
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return True
    alive = _pid_alive(pid)
    if alive is False:
        return True
    if _proc_state(pid) == "Z":
        # zombie 待收尸（code-review item 70aae27faf6f）：信号与等待对它都无
        # 意义，按「已退出」放行拉起，不落入收编序列空等后误报放弃看护。
        log(f"daemon_runtime pid {pid} is zombie (unreaped) — treat as exited")
        return True
    if alive is None:
        # EPERM：进程存在但不可发信号（其它用户 / 容器 uid 边界）。按已死亡
        # 跳过收编随后无条件拉起 → 双 daemon 并发写 .fenix，恰是本函数要防的
        # 场景；按存活保守处理（宁可多等不双拉），收编序列中信号被拒时在
        # sigkill_wait 超时后放行拉起。
        log(
            f"daemon_runtime pid {pid} probe EPERM (alive, other uid?) "
            "— adopt conservatively"
        )
    recorded_starttime = data.get("proc_starttime")
    # bool 是 int 子类（item 0fa2b3729f74）：runtime 文件损坏为
    # "proc_starttime": true 时 True 通过纯 int 校验、恒不等于现读
    # starttime，收编被误判 pid 复用跳过、直接放行拉起 → 旧 daemon 存活时
    # 新 daemon 撞单例锁秒退、被误计启动失败假熔断。比照 pid 侧
    # 5578bb1f89b9 同款口径显式排除 bool，仅纯 int 才做 starttime 等值
    # 比对，否则按「记录缺失」走 cmdline 宽松校验 / 会话内基线分支。
    if isinstance(recorded_starttime, int) and not isinstance(recorded_starttime, bool):
        # 仅现读不等（可实锤 pid 复用）才跳过收编。现读为 None（code-review
        # 158644d95b99：恰在本窗口退出 / stat 不可读但仍存活，两种解释无法
        # 区分）不据此 skip——存活而不可读时跳过收编、主循环随即无条件拉起
        # 正是本函数要防的双 daemon，与 EPERM 分支「宁可多等不双拉」同款
        # 取向，落入收编序列：进程已退则 SIGTERM 立即 ProcessLookupError
        # 返回（无延迟亦无误杀），仍存活则被正常收编。
        now_starttime = _proc_starttime(pid)
        if now_starttime is not None and now_starttime != recorded_starttime:
            log(
                f"daemon_runtime pid {pid} alive but start time mismatch "
                "(pid reuse) — skip adopt"
            )
            return True
    else:
        try:
            cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
            if b"fenixd" not in cmdline:
                log(f"daemon_runtime pid {pid} alive but not Fenix Harness (pid reuse) — skip adopt")
                return True
        except OSError:
            log(f"daemon_runtime pid {pid} alive, cmdline unreadable — adopt conservatively")
        # code-review c6ac6582df44：proc_starttime 记录缺失（旧版 runtime /
        # 写盘时 /proc 读取失败省略）时，SIGKILL 升级前无 starttime 可比对，
        # pid 在 SIGTERM 等待窗内被 cmdline 恰含 Fenix Harness 字样的无关进程复用
        # 会误杀。现读一次 starttime 作会话内基线（须在 SIGTERM 发出前读：
        # 旧 daemon 秒退后 pid 被复用时，SIGTERM 后现读会把复用进程当基线），
        # 供升级前与现值比对；读不到保持缺省，升级前退回 cmdline 复核兜底。
        session_starttime = _proc_starttime(pid)
        if session_starttime is not None:
            recorded_starttime = session_starttime
    log(f"leftover daemon (pid {pid}) detected — SIGTERM before starting a new one")
    term_denied = False
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return True
    except PermissionError:
        # 信号被拒（跨 uid，code-review 15557c8e364a）：无法收编，但不立即
        # 放行拉起（双 daemon）——按保守取向等满 sigkill_wait 窗口再放行。
        term_denied = True
        log(f"SIGTERM to pid {pid} denied (EPERM) — waiting out window conservatively")
    sigkill_wait = _sigkill_wait_seconds()
    deadline = time.monotonic() + sigkill_wait
    while True:
        # _pid_reaped 含 zombie（容器环境无人收尸时 SIGTERM 后退出即成 zombie，
        # _pid_alive 探不出其已退）：code-review item 70aae27faf6f
        if _pid_reaped(pid):
            log(f"leftover daemon (pid {pid}) exited after SIGTERM")
            return True
        if time.monotonic() >= deadline:
            break
        time.sleep(0.5)
        # 停机请求落在 SIGTERM 等待窗内（code-review fce505b98f54）：SIGTERM
        # 已送达旧 daemon，不必等满 sigkill_wait（最长 drain+120s）才响应
        # systemctl stop——提前放行返回 True，主循环收编后的既有
        # STOP_FLAG/_shutdown_requested 复查即刻消费旗标走停机出口
        # （exit_code=0），不会拉起新 daemon。
        if _shutdown_requested or STOP_FLAG.exists():
            log(f"shutdown requested while waiting out pid {pid} — stop adopt wait")
            return True
    if term_denied:
        # 信号被拒无法升级 SIGKILL，保守窗口已耗尽 → 放行拉起
        log(f"pid {pid} unresponsive to denied signals — proceeding after {sigkill_wait}s")
        return True
    log(
        f"leftover daemon (pid {pid}) did not exit within {sigkill_wait}s "
        "after SIGTERM — SIGKILL"
    )
    # 升级 SIGKILL 前复核 starttime（code-review b5de7929b247）：旧 daemon 可能
    # 恰在 SIGTERM 等待窗内退出且 pid 被系统回收复用，轮询探活会把复用进程
    # 当存活旧 daemon，直接 SIGKILL 会命中无关进程。与首次收编比对同款取向：
    # 现读为 None（已退/不可读）或不等均跳过 SIGKILL（进程已退则无需强杀）。
    # 能走到这里说明 SIGTERM 已发成功（EPERM 早在 term_denied 分支放行），
    # 不存在「存活但 stat 不可读」的 EPERM 例外。
    # bool 是 int 子类（item 029b5c93ea48）：首个比对点已排除的 runtime
    # 损坏布尔形态（"proc_starttime": true）若会话内基线也未能建立，仍会
    # 保持 True 走到这里——纯 int 校验放行后 True 恒不等于现读 starttime，
    # 把确认仍存活的旧 daemon 误判 pid 复用跳过 SIGKILL 放行拉起（双
    # daemon）。与首个比对点同款口径排除 bool，落入 else 的 cmdline 复核兜底。
    if isinstance(recorded_starttime, int) and not isinstance(recorded_starttime, bool):
        now_starttime = _proc_starttime(pid)
        if now_starttime is None:
            log(
                f"daemon_runtime pid {pid} gone before SIGKILL "
                "(exited after SIGTERM?) — skip SIGKILL"
            )
            return True
        if now_starttime != recorded_starttime:
            log(
                f"daemon_runtime pid {pid} alive but start time mismatch before "
                "SIGKILL (pid reuse) — skip SIGKILL"
            )
            return True
    else:
        # code-review c6ac6582df44：会话内基线也未能建立（上面现读 starttime
        # 失败）时，SIGKILL 前至少重读 cmdline 复核仍含 Fenix Harness，避免把等待窗
        # 内被无关进程复用的 pid 强杀。能走到这里说明 SIGTERM 已发成功（无
        # EPERM 例外，同上），cmdline 不可读按已退处理、跳过强杀放行拉起。
        try:
            cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
        except OSError:
            log(f"daemon_runtime pid {pid} gone or unreadable before SIGKILL — skip SIGKILL")
            return True
        if b"fenixd" not in cmdline:
            log(
                f"daemon_runtime pid {pid} alive but not Fenix Harness before "
                "SIGKILL (pid reuse) — skip SIGKILL"
            )
            return True
    try:
        os.kill(pid, _SIGKILL_NUM)
    except ProcessLookupError:
        # SIGKILL 落在空档（SIGTERM 等待窗末才退）：已死亡，直接放行拉起
        return True
    except PermissionError:
        # SIGKILL 同被拒：无法终结旧 daemon，落入下方复核循环超时后的放弃
        # 路径（保守取向，不带着存活旧 daemon 放行拉起）
        pass
    # SIGKILL 后复核死亡（code-review 0c19b214e411）：原为盲等 5s 即放行拉起，
    # 旧 daemon 陷不可中断睡眠（D 状态）时 SIGKILL 不生效——新 daemon 因 daemon
    # 单例锁秒退、被误计启动失败连计 3 次假熔断，且主循环随即以新 pid 覆写
    # daemon_runtime.json、旧 D 状态 pid 线索丢失。改为轮询 _pid_alive 复核
    # （总时限与兜底收尸 _wait_daemon_exit 同款），确认死亡才放行；超限仍存活
    # 按「兜底收尸超限」同款放弃拉起并退出看护（宁可多等不双拉/不假熔断）。
    for attempt in range(1, DAEMON_REAP_WAIT_ATTEMPTS + 1):
        bucket_end = time.monotonic() + DAEMON_REAP_WAIT_SECONDS
        while time.monotonic() < bucket_end:
            # _pid_reaped 含 zombie（SIGKILL 后退出而无人收尸的容器形态，
            # code-review item 70aae27faf6f）：按已退出放行拉起，不误判成
            # D 状态存活进程而放弃看护。
            if _pid_reaped(pid):
                return True
            time.sleep(0.5)
            # 停机请求落在 SIGKILL 后复核窗内（code-review fce505b98f54）：
            # SIGKILL 已送达，提前放行返回 True 走主循环既有停机出口，
            # 不等满 300s 复核上限拖延 systemctl stop。
            if _shutdown_requested or STOP_FLAG.exists():
                log(f"shutdown requested while verifying pid {pid} — stop adopt wait")
                return True
        log(
            f"daemon pid {pid} still alive {attempt * DAEMON_REAP_WAIT_SECONDS}s "
            f"after SIGKILL (adopt verify {attempt}/{DAEMON_REAP_WAIT_ATTEMPTS}, "
            "uninterruptible sleep?) — keep waiting"
        )
    log(
        f"CRITICAL: 遗留 daemon pid {pid} SIGKILL 后 "
        f"{DAEMON_REAP_WAIT_ATTEMPTS * DAEMON_REAP_WAIT_SECONDS}s 仍存活"
        "（不可中断睡眠？）——放弃拉起，daemon_runtime.json 保持指向该 pid。"
        "请人工处理该进程（排查存储/NFS 抖动），随后重启 supervisor 恢复托管。"
    )
    return False


# ── supervisor 自身停机信号（code-review 09d6ed559666）────────────────────
# supervisor 被外部 SIGTERM/SIGINT（系统管理器 stop / 人为 kill）时若直接消亡，
# daemon 会成为孤儿，随后重启 supervisor 又无条件拉起新 daemon → 双 daemon 并发
# 写 .fenix。处理器仅置位停机标记（信号上下文里不做等待/IO），SIGTERM 转发与
# 等待退出由主循环按既有 stop/restart 同款路径完成；SIGKILL 无法捕获，不在
# 本机制的覆盖范围。
_shutdown_requested = False


def _request_shutdown(signum, frame):
    """SIGTERM/SIGINT 处理器：置位停机标记，收尾（转发+等待）由主循环完成。"""
    global _shutdown_requested
    _shutdown_requested = True


def _terminate_daemon(proc, sigkill_wait: int) -> None:
    """监视循环共用收尾：SIGTERM → wait(sigkill_wait) → 超时 SIGKILL → 5s 收尸。

    stop / restart 分支（code-review f9f8e81b6fa5）此前各自内联这段逻辑且逐行
    相同——本脚本的 sigkill 等待窗口出过「只改一处不改另一处」的漂移事故
    （interrupt-recovery-preserve D2），收编为单一实现消除同型风险。分支只保留
    各自的日志文案与 restart 标志；proc 由调用方保证非 None（start_daemon 失败
    分支在进入监视循环前已 continue）。
    """
    try:
        proc.send_signal(signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        proc.wait(timeout=sigkill_wait)
    except subprocess.TimeoutExpired:
        log(f"daemon did not exit within {sigkill_wait}s after SIGTERM — SIGKILL")
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            # SIGKILL 后仍可能因不可中断睡眠（D 状态）收尸超时，捕获以免异常
            # 炸穿 supervisor 主循环；进程最终退出时由监视循环外的 proc.wait()
            # 收尸。
            log(
                "daemon still alive 5s after SIGKILL "
                "(uninterruptible sleep?) — leave reaping to outer wait"
            )


def _wait_daemon_exit(proc):
    """带上限的兜底收尸：wait(timeout) 循环，超限返回 None（放弃收尸）。

    code-review 9266d3b0bff3：监视循环外的兜底 proc.wait() 原为无超时——
    daemon 陷不可中断睡眠（D 状态）时 SIGKILL 也无法终结，supervisor 无限期
    阻塞在这一行，此后 stop/restart 请求无人消费、看门狗职责静默失效。改
    为每轮 wait(timeout=DAEMON_REAP_WAIT_SECONDS)、至多
    DAEMON_REAP_WAIT_ATTEMPTS 轮：单轮超时记日志留痕后继续等；累计
    DAEMON_REAP_WAIT_ATTEMPTS × DAEMON_REAP_WAIT_SECONDS 仍收不到尸则返回
    None，由调用方放弃看护退出（不重走拉起，理由见常数处注释）。
    停机信号/stop 旗标在窗内置位时同样提前返回 None（code-review
    fce505b98f54）——终止序列（SIGTERM→SIGKILL）已送达，调用方须先复查
    旗标：在场则走既有停机出口（exit_code=0），不按放弃看护处置。
    """
    for attempt in range(1, DAEMON_REAP_WAIT_ATTEMPTS + 1):
        try:
            return proc.wait(timeout=DAEMON_REAP_WAIT_SECONDS)
        except subprocess.TimeoutExpired:
            log(
                f"daemon pid {proc.pid} not reaped {DAEMON_REAP_WAIT_SECONDS}s after "
                f"kill (reap wait {attempt}/{DAEMON_REAP_WAIT_ATTEMPTS}, "
                "uninterruptible sleep?) — keep waiting"
            )
            # 停机请求落在兜底收尸等待窗内（code-review fce505b98f54）：提前
            # 返回 None，由调用方按旗标在场走既有停机出口（见 main 的
            # rc is None 分支），不等满 300s 复核上限。
            if _shutdown_requested or STOP_FLAG.exists():
                log(f"shutdown requested while reaping pid {proc.pid} — stop reap wait")
                return None
    return None


# ── supervisor 单实例锁（code-review 8b00c1d597c4）────────────────────────
# 锁 fd 保持全局引用，进程生命周期内持有，退出时 OS 自动释放（daemon 侧
# _acquire_singleton_lock 同款形态）。双活 supervisor 的危害链：第二个实例
# 拉起的 daemon 因 daemon 单例锁秒退 → 被按启动失败连计 3 次触发假熔断
# critical 告警（服务实际经第一个 supervisor 健康）；且 _fuse_blocked 按 pid
# 不匹配会删掉第一个 supervisor 的熔断标记，熔断状态被并发方静默清除。在
# 入口排他掉，收编/熔断逻辑不变。
_LOCK_FD = None


def _acquire_supervisor_lock() -> None:
    """获取 supervisor 单实例 flock 排他锁，第二个实例打印提示并退出（非零码）。

    锁文件 .fenix/supervisor.lock，flock 非阻塞排他；持锁 fd 存入全局
    _LOCK_FD 保活至进程退出（中途关闭即放锁）。须在 _write_supervisor_runtime()
    与 start_daemon() 之前调用——第二实例不得覆写首个实例的 runtime 自报、
    不得参与 daemon 拉起/收编。
    """
    global _LOCK_FD
    lock_path = FENIX_DIR / "supervisor.lock"
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o644)
    except OSError as e:
        # 锁文件不可用（FENIX_DIR 只读、supervisor.lock 被同名目录占用等）：
        # 与本文件其余 .fenix 写路径同口径降级为可读错误+非零码干净退出，
        # 不裸栈——看门狗无痕死亡意味着 daemon 从此无人拉起。
        print(
            f"FATAL: 无法打开 supervisor 单实例锁文件 {lock_path}: {e}，本实例退出",
            file=sys.stderr,
        )
        log(f"cannot open singleton lock file {lock_path}: {e} — exiting")
        sys.exit(1)
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            # W8 Windows 等价：msvcrt.locking 非阻塞排他（1 字节锁面纪律，
            # 锁面从当前位置起算——先归零；os.open 的 fd 即 CRT fd）。
            # 锁被占抛 OSError，与 flock 分支同形被同一 except 捕获。
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    except OSError:
        os.close(fd)
        print(
            f"Fenix Harness supervisor 已在运行（单实例锁被持有: {lock_path}），本实例退出",
            file=sys.stderr,
        )
        log("another supervisor instance holds the singleton lock — exiting")
        sys.exit(1)
    _LOCK_FD = fd


def main():
    # 启动守卫（fix-supervisor-hosting-chain D1）：解析出的项目根下必须存在
    # .fenix/（目录或指向目录的软链），缺失或为普通文件时打印含解析来源与解析
    # 结果的可读错误并以非零码退出（is_dir() 对两者均假——否则普通文件情形
    # 会在下方 mkdir 抛 FileExistsError 炸穿）；必须在 _write_supervisor_runtime()
    # 与 start_daemon() 之前返回，不产生任何进程、不写入任何 runtime 文件。
    if not FENIX_DIR.is_dir():
        print(
            f"FATAL: supervisor 目标项目根下不存在 .fenix/（或不是目录）（{FENIX_DIR}）。\n"
            f"  解析来源: {PROJECT_ROOT_SOURCE}\n"
            f"  解析结果: {PROJECT_ROOT}\n"
            f"  请确认目标是一个已初始化（/fenix-setup 完成）的 Fenix Harness 项目，"
            f"并显式指定 --project-root 或在项目根下执行本命令。",
            file=sys.stderr,
        )
        sys.exit(2)
    FENIX_DIR.mkdir(parents=True, exist_ok=True)
    # cp1252 控制台防线（G1-05 过机复验发现）：服务形态（NSSM 隐藏控制台）
    # stdout/stderr 走 cp1252，中文日志行（CRITICAL 熔断文案等）经 log() 的
    # print(flush=True) 触发 UnicodeEncodeError 直接炸穿 supervisor——文本流
    # 统一降级 errors="replace"（文件 sink 本就是 UTF-8，不受影响）。
    # 该防线已前置到模块顶部（导入期 FATAL 分支先于本处执行），此处保留幂等调用。
    if os.name == "nt":
        for _stream in (sys.stdout, sys.stderr):
            try:
                _stream.reconfigure(errors="replace")
            except (AttributeError, OSError):
                pass
    # 单实例锁（code-review 8b00c1d597c4）：先于自报/收编/拉起，双活实例在此退出
    _acquire_supervisor_lock()
    log(f"supervisor starting (pid {os.getpid()}, root {PROJECT_ROOT})")
    # 启动自报：SIGKILL 等待窗口 + 启动时间（fix-daemon-lifecycle-races D2）。
    # daemon 启动一致性自检将读取该文件，缺失/不一致 → WARNING 提示重启 supervisor。
    _write_supervisor_runtime()

    # 停机信号注册（code-review 09d6ed559666）：SIGTERM/SIGINT → 转发给 daemon
    # 并等待退出后再退出，防孤儿 daemon / 重启后双 daemon。
    signal.signal(signal.SIGTERM, _request_shutdown)
    signal.signal(signal.SIGINT, _request_shutdown)
    if os.name == "nt":
        # W9：Windows 控制台形态补挂 CTRL_BREAK（pal 击杀序列第二跳）进同一
        # 优雅停机闭包；NSSM 服务形态无控制台，stop 走服务控制管理器不受影响。
        signal.signal(signal.SIGBREAK, _request_shutdown)

    # 连续启动失败计数（add-stale-code-selfheal D4）：仅「意外退出」累计，
    # 优雅重启（restart_request）/ 显式停止不计；存活 ≥ 60s 清零。
    fail_count = 0

    # 有意退出码（add-systemd-hosting）：break 前落码，循环出口 sys.exit。
    # 0=停机收尾/stop 旗标；75=熔断/放弃看护（systemd SuccessExitStatus=75
    # 声明为成功不拉回）；crash 路径不落码（异常传播/信号杀死保持原形态）。
    exit_code = EXIT_CLEAN

    while True:
        if STOP_FLAG.exists():
            log("stop flag present — supervisor exiting")
            break

        # supervisor 自身被请求停机（code-review 09d6ed559666）：尚未监视 daemon
        # （启动期/退避期）就收到 SIGTERM/SIGINT → 直接退出，不再拉起新 daemon。
        if _shutdown_requested:
            log("shutdown signal received — supervisor exiting")
            break

        # 熔断判定：存在属于当前 supervisor 进程的熔断标记 → 不再拉起。
        # 恢复路径：修复代码后删除标记，或重启 supervisor 进程（不继承旧熔断）。
        if _fuse_blocked():
            log(
                "fuse marker present (pid-matched) — supervisor stops starting daemon. "
                "Fix the startup failure, delete .fenix/supervisor_fused, and restart "
                "supervisor."
            )
            exit_code = EXIT_GAVE_UP
            break

        # 先收编再拉起（SIGKILL supervisor 后旧 daemon 可能仍存活，见
        # _adopt_leftover_daemon）：避免双 daemon 与启动失败误熔断。返回
        # False＝收编复核超限（SIGKILL 后旧 daemon 仍存活，不可中断睡眠？，
        # code-review 0c19b214e411）——与兜底收尸超限（下方 rc is None 分支）
        # 同款取向不重走拉起：旧 daemon 仍持有 daemon 单例锁，新拉起必秒退、
        # 被误计启动失败致假熔断，且会以新 pid 覆写 daemon_runtime.json、
        # 旧 D 状态 pid 线索丢失。放弃看护退出交人工/进程管理器接管（重启
        # supervisor 即恢复托管）。
        if not _adopt_leftover_daemon():
            exit_code = EXIT_GAVE_UP
            break

        # 收编等待窗（最长 sigkill_wait + 收编复核上限
        # DAEMON_REAP_WAIT_ATTEMPTS × DAEMON_REAP_WAIT_SECONDS）内到达的
        # 停机/stop 请求在此复查
        # （code-review 127aca02d9df）：循环开头的检查已过、等待期间标记只被
        # 置位不复查，直接 start_daemon 会闪现一次完整 daemon 启动（单例锁、
        # 启动扫描等副作用照常执行），与停机语义相悖。收编已让旧 daemon 退出，
        # 此处直接退出无孤儿、无双 daemon。
        if STOP_FLAG.exists():
            log("stop flag present — supervisor exiting")
            break
        if _shutdown_requested:
            log("shutdown signal received — supervisor exiting")
            break

        # 重启请求落在意外退出收尾段（上方 unlink 已过）之后的 3s 退避睡眠
        # 或收编等待窗内（code-review c18c68ff8329）：旧 daemon 已退出，重启
        # 语义与本轮自动拉起完全重合——此处直接清理消费该请求后照常拉起，
        # 否则下一轮会先拉起新 daemon，再在监视循环内对刚启动的 daemon 走
        # planned_restart 排水收口重启一次（多一轮完整启动 + 最长 drain
        # 等待的双周期浪费，planned restart 生效被显著推迟）。
        if RESTART_REQUEST.exists():
            log(
                "restart_request arrived after daemon exit — consume it; "
                "this startup fulfills the pending restart (no extra drain)"
            )
            try:
                RESTART_REQUEST.unlink()
            except OSError:
                pass

        proc = start_daemon()
        if proc is None:
            # Popen 失败（daemon 未启动）：按一次启动失败计入既有熔断计数
            # （存活 0s < 窗口 → +1），达阈值走与意外退出相同的熔断路径；
            # 未达阈值退避后重试，防止无间隔热循环。
            fail_count = _compute_startup_outcome(0.0, fail_count)
            if fail_count >= SUPERVISOR_STARTUP_FAIL_THRESHOLD:
                log(
                    f"CRITICAL: daemon 连续 {fail_count} 次 Popen 失败——"
                    f"停止自动拉起。修复启动失败根因后删除 .fenix/supervisor_fused "
                    f"或重启 supervisor 恢复。"
                )
                _write_fuse_marker(fail_count)
                _write_fuse_alert()
                exit_code = EXIT_GAVE_UP
                break
            time.sleep(3)
            log("restarting daemon...")
            continue
        # 存活时长用单调钟度量（code-review 682cf36c80ea）：time.time() 遇 NTP
        # 大步回拨/虚拟机迁移恢复时可能倒退，alive_seconds 变负 → 意外退出被
        # 误判为「存活 <60s 窗口」计启动失败，连续 3 次即假熔断。与
        # _adopt_leftover_daemon 等待窗（time.monotonic）同口径。
        started_ts = time.monotonic()
        log(f"daemon started (pid {proc.pid})")
        # 记录 daemon pid（原子覆写）：supervisor 被 SIGKILL 后重启时供
        # _adopt_leftover_daemon 检测收编（写入失败降级日志，不阻断监视）
        _write_daemon_runtime(proc.pid)

        # 监视循环：daemon 存活期间检测停止/重启请求
        restart = False
        while proc.poll() is None:
            if STOP_FLAG.exists():
                # 停止协作（fix-supervisor-hosting-chain 验证修复 BUG-01）：
                # stop_daemon 写 stop 后 SIGTERM 可能因竞态落在旧 daemon pid 上
                # （supervisor 正处 3s 退避、尚未拉起新 daemon），或 daemon 被外部
                # 重启换了 pid。监视循环内见 stop 即主动 SIGTERM 当前 daemon 并
                # 退出监视——收口不再依赖「daemon 自己先死」这一前提。
                log("stop flag detected during watch — SIGTERM daemon for stop")
                restart = False
                _terminate_daemon(proc, _sigkill_wait_seconds())
                break
            if _shutdown_requested:
                # supervisor 自身收到 SIGTERM/SIGINT（code-review 09d6ed559666）：
                # 按既有停止路径转发 SIGTERM 给 daemon 并等待退出后随同退出，
                # 避免孤儿 daemon / 重启 supervisor 后双 daemon。
                log("shutdown signal received — SIGTERM daemon for supervisor exit")
                restart = False
                # 收尾复用 _terminate_daemon 单一实现（同 stop/restart 分支），
                # 避免再内联复制 SIGTERM→wait→SIGKILL→收尸 序列复演漂移
                _terminate_daemon(proc, _sigkill_wait_seconds())
                break
            if RESTART_REQUEST.exists():
                log("restart_request detected — SIGTERM daemon for restart")
                restart = True
                # planned restart 收口路径（evo-drain-inflight-run-protection
                # 1.1/1.2）：shutdown≤0 时回退 310s（与 daemon 侧 planned 分支
                # 同源），保证 daemon 排水窗（缺省 300）不被本侧 60s 旧回退
                # 截断；stop/SIGTERM 停机路径保持 60s 回退语义不变。
                _terminate_daemon(proc, _sigkill_wait_seconds(planned_restart=True))
                break
            time.sleep(2)

        rc = proc.poll()
        if rc is None:
            # 监视循环内已处理退出，兜底再等（code-review 9266d3b0bff3：原为
            # 无超时 proc.wait()，daemon 陷 D 状态时看门狗永久停摆——改为带上
            # 限的等待循环，见 _wait_daemon_exit）
            rc = _wait_daemon_exit(proc)
        alive_seconds = time.monotonic() - started_ts
        log(
            f"daemon exited (rc={rc}, restart={'yes' if restart else 'auto'}, "
            f"alive={alive_seconds:.0f}s)"
        )

        # 清除重启请求（无论是否因重启请求退出）。兜底收尸超限（rc is None）
        # 放弃看护路径除外：此时重启请求未被执行、supervisor 又即将退出，若仍
        # 无条件 unlink 会把挂起重启意图静默消费掉（既无执行也无留痕）——保留
        # 该文件并把内容摘记进 supervisor.log，供人工重启 supervisor 恢复托管
        # 后续接（code-review 1c385131ce4c）。
        if rc is None:
            if RESTART_REQUEST.exists():
                try:
                    pending = RESTART_REQUEST.read_text(
                        encoding="utf-8", errors="replace"
                    ).strip()
                except OSError:
                    pending = "<unreadable>"
                log(
                    "pending restart_request preserved (not consumed): "
                    f"{pending!r}——人工重启 supervisor 恢复托管后将续接该重启"
                )
        else:
            try:
                RESTART_REQUEST.unlink()
            except OSError:
                pass

        if rc is None:
            # 停机请求落在兜底收尸等待窗内（code-review fce505b98f54，
            # _wait_daemon_exit 提前返回）：终止序列已送达，按旗标在场走
            # 既有停机出口（exit_code 保持 EXIT_CLEAN=0），不落入下方放弃
            # 看护的 EXIT_GAVE_UP=75 语义（退出码协议：停机收尾退出 → 0）。
            if _shutdown_requested or STOP_FLAG.exists():
                log("shutdown requested during reap wait — supervisor exiting")
                break
            # 兜底收尸超限（code-review 9266d3b0bff3）：不再无限阻塞（否则
            # stop/restart 请求无人消费、看门狗静默失效），也不重走拉起——
            # 旧 daemon 仍存活并持有 daemon 单例锁，新拉起必秒退、被误计启动
            # 失败致假熔断。放弃该 proc 句柄退出看护，交人工/进程管理器接管
            #（进程离开 D 状态后由 init 收尸；重启 supervisor 即恢复托管）。
            log(
                f"CRITICAL: daemon pid {proc.pid} 终止信号后 "
                f"{DAEMON_REAP_WAIT_ATTEMPTS * DAEMON_REAP_WAIT_SECONDS}s 仍不可收尸"
                "（不可中断睡眠？）——supervisor 放弃看护并退出。"
                "请人工处理该进程（排查存储/NFS 抖动），随后重启 supervisor 恢复托管。"
            )
            exit_code = EXIT_GAVE_UP
            break

        if STOP_FLAG.exists():
            log("stop flag present — supervisor exiting")
            break

        # supervisor 自身停机信号（code-review 09d6ed559666）：daemon 已随同
        # 退出 → 不再自动拉起，直接退出（此路径属优雅停机，不计熔断）。
        if _shutdown_requested:
            log("shutdown signal received — supervisor exiting")
            break

        # 启动失败熔断：仅意外退出（非优雅重启）计入；存活 < 60s 累加，≥ 60s 清零。
        if not restart:
            fail_count = _compute_startup_outcome(alive_seconds, fail_count)
            if fail_count >= SUPERVISOR_STARTUP_FAIL_THRESHOLD:
                log(
                    f"CRITICAL: daemon 连续 {fail_count} 次启动后 "
                    f"{SUPERVISOR_STARTUP_FAIL_WINDOW_SECONDS}s 内退出——"
                    f"停止自动拉起。修复启动失败根因后删除 .fenix/supervisor_fused "
                    f"或重启 supervisor 恢复。"
                )
                _write_fuse_marker(fail_count)
                _write_fuse_alert()
                exit_code = EXIT_GAVE_UP
                break
        else:
            # 优雅重启（supervisor 主动 SIGTERM）不计启动失败、清零连续计数
            fail_count = 0

        # 退避后自动拉起（自愈）
        time.sleep(3)
        log("restarting daemon...")

    # 有意退出出口（add-systemd-hosting）：exit_code 由各 break 点落码——
    # 0=停机收尾/stop 旗标，75=熔断/放弃看护；systemd Restart=on-failure +
    # SuccessExitStatus=75 据此不拉回。意外崩溃路径不走此出口（异常传播或
    # 信号杀死），退出码保持原形态、被 systemd 拉回。
    log(f"supervisor exiting (exit_code={exit_code})")
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
