import sys
from pathlib import Path

# ── 夹具骨架排除（fixture 项目自带测试不属 Fenix Harness 回归）────────────────────
# tests/fixtures/scheduling-showcase/ 是验证夹具骨架（见其 README），内含夹具
# 项目自己的 tests/test_schedset.py，依赖 scheduling_showcase 包（不在 Fenix Harness
# sys.path 上）。被 pytest tests/ 收集会在收集期 ModuleNotFoundError 中断整轮
# 回归。该目录内放 conftest.py 不行——与根 tests/conftest.py 同名，pytest 按
# basename 导入会撞名（ImportError: cannot import name ... from 'conftest'）。
# 故在此集中排除。
collect_ignore_glob = ["fixtures/scheduling-showcase/tests/*"]

# Add project root to sys.path for test discovery
# This ensures that 'core' module can be imported from test files
project_root = Path(__file__).resolve().parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

# ── 收集期导入硬守卫（fix-root-init-import-shadow）─────────────────────────
# 仓库根 __init__.py（08-16 迁移遗留）曾把 /root/fenix-harness 标记为同名包 Fenix Harness，
# 使 pytest 执行期 sys.path 命中 /root 时 `import fenixd` 被解析为空包而非
# 守护脚本模块 fenixd.py，下游静默 AttributeError。该包标记已随根因删除，
# 此处部署守卫：一旦守卫重现（如回滚不当重新引入 __init__.py），收集阶段
# 即显式硬失败，而非降级为用例执行期的静默 AttributeError。
try:
    import fenixd as _guard_fenixd
except ImportError as _guard_import_err:
    raise ImportError(
        f"import fenixd 失败（{_guard_import_err}）；请检查是否误删 fenixd.py"
    ) from _guard_import_err
if (
    Path(getattr(_guard_fenixd, "__file__", "")).name != "fenixd.py"
    and not hasattr(_guard_fenixd, "FenixDaemon")
):
    raise ImportError(
        "import fenixd 被同名包截胡（仓库根 __init__.py）：解析到 "
        f"{getattr(_guard_fenixd, '__file__', '<unknown>')}，而非守护脚本模块 "
        "fenixd.py。请删除仓库根 __init__.py 恢复 import 解析。"
    )

# ── Dashboard 测试共享夹具（自 test_dashboard_api.py 收敛，行为逐字等价）────
import json
import threading
from datetime import datetime, timezone

import pytest
from unittest import mock

from core.dashboard.registry import Registry
from core.dashboard.server import DashboardHTTPServer, find_free_port


@pytest.fixture(autouse=True, scope="session")
def _disable_verify_engine_reload():
    """测试进程禁用 verify_engine 热重载（常驻 daemon 专属设计）。

    ``pm_engine/verification.py`` 的 ``_run_three_stage_verification`` 开头对
    ``core.verify_engine.*`` 模块链做 ``importlib.reload`` 以支持生产 daemon
    常驻进程热更新。测试进程每个 pytest 会话都是新解释器，模块已是最新，
    reload 反而把 ``TestScenario``/``VerifyEngine`` 等类对象换新——使收集阶段
    绑定的旧类与 reload 后新类 ``isinstance`` 判定分裂，场景在 engine.run 里被
    静默丢弃（2026-09-11 全量回归：test_planready → test_verify_cli_runner 等
    18 个失败，summary.passed 恒 0）。项目内无任何测试依赖真 reload（既有
    fasttrack_orphan_planner_race / cancel_holdstate 等均点状 patch no-op），
    故在会话级统一禁用，消除「忘了 patch 就污染下游」的踩坑面。
    """
    with mock.patch("importlib.reload", lambda m: m):
        yield


@pytest.fixture(autouse=True, scope="session")
def _zero_post_ready_settle():
    """测试进程把探针通过后的静置秒数降为 0。

    ``_finalize_static`` 在生产中于就绪探针通过后固定静置
    ``POST_READY_SETTLE_SECONDS``（10s，白屏 env 事故第三道纵深）。该静置是
    真实墙钟等待，凡走 ``_ensure_app_reachable`` 的用例（9 个文件）各自白等
    10s；测试进程内无「冷实例后端收尾」长尾，静置无语义价值，故会话级置 0。
    静置行为本身由 test_verdict_evidence_taxonomy.TestPostReadySettle 用
    ``patch.object`` 断言原值（该用例自带 patch，不受本 fixture 影响）。
    """
    from core.pm_engine import verification as _vmod

    saved = _vmod.POST_READY_SETTLE_SECONDS
    _vmod.POST_READY_SETTLE_SECONDS = 0
    try:
        yield
    finally:
        _vmod.POST_READY_SETTLE_SECONDS = saved


@pytest.fixture(autouse=True, scope="session")
def _night_quiet_window_default_off():
    """测试进程把 code-fix 夜间静默窗缺省值压成 off（evo-codefix-night-quiet-window）。

    生产缺省 ``NIGHT_QUIET_WINDOW_DEFAULT="04:15-04:45"`` 是本地墙钟敏感守卫：
    套件按缺省跑时，每日 04:15-04:45 窗内执行的全量回归会让所有经 checkpoint()
    期望 dispatched 的存量用例被静默窗拦截（reason=night_quiet_window）而假
    失败——套件执行时刻不可控，不能引入按时刻翻转的 flakes。故会话级把缺省压
    成 off（与 _zero_post_ready_settle 同款「模块常量会话级覆盖」范式）；用例
    显式在 config 里配 night_quiet_window 的不受影响。静默窗自身行为由
    tests/test_code_fix_night_quiet_window.py 在用例内显式配置/注入时钟覆盖，
    缺省值本身由该文件 patch 常量断言。
    """
    from core import code_fix as _cf

    saved = _cf.NIGHT_QUIET_WINDOW_DEFAULT
    _cf.NIGHT_QUIET_WINDOW_DEFAULT = "off"
    try:
        yield
    finally:
        _cf.NIGHT_QUIET_WINDOW_DEFAULT = saved


@pytest.fixture(autouse=True)
def _reap_claude_watchdogs_after_each_test():
    """用例边界收割本进程内全部 claude-watchdog 线程（2026-10-07 团灭事故防线）。

    test_dashboard_orphan_guard 的 CLAUDE_PID 绑定用例经 _start_claude_watchdog
    装配**盯住 pytest 自身 pid** 的真 daemon 线程（name=claude-watchdog），
    monkeypatch 恢复 env 不影响已起的线程——用例一多即泄漏成族（全量实证
    89 个）。泄漏线程在套件收尾的负载窗口可能因「/proc 连续 3 次读取失败」
    误判目标死亡，集体执行 _terminate 的 os.kill(自身, SIGTERM) 团灭宿主
    （-15 变体；与 -9 的替身 pid=0 killpg 变体同构）。此处在每个用例
    teardown 拆除全部扳机：watchdog 线程最迟一个轮询间隔（5s）内裸退出，
    MUST NOT 再执行 on_death。惰性导入 + 吞异常：收割失败不得影响用例
    结果判定。
    """
    yield
    try:
        from core.dashboard.server import stop_all_claude_watchdogs

        stop_all_claude_watchdogs()
    except Exception:
        pass


@pytest.fixture(autouse=True)
def _disable_update_rescue_agent(monkeypatch):
    """测试全程禁用更新救援 agent 的真实派生（2026-11-30 救援兜底防线）。

    core.self_update_rescue.maybe_spawn_rescue 挂在编排 failed 收口点与
    dashboard 常驻扫描线程上——任一用例触达失败面（或起 dashboard）都可能
    派生真 dsh headless 进程。总开关环境变量在 spawn/pipeline 双侧把关，
    monkeypatch 保底还原。
    """
    monkeypatch.setenv("FENIX_RESCUE_DISABLE", "1")
    yield


@pytest.fixture(autouse=True)
def _clear_admin_dispatch_claims_after_each_test():
    """用例边界清空 admin 派发认领集合（evo-admin-awaken-inflight-claim-guard）。

    认领集合（core.admin_monitor._ADMIN_DISPATCH_CLAIMED_SPECS）是进程级
    模块状态；生产由 run_administrator 终态 finally 释放，但测试替身
    runner 的 run_administrator 不走该释放路径——自动通道派发过的用例会
    给同 spec 留下跨用例残留认领，后续用例的提交点复查被误让位（同文件
    内 test_admin_dispatch_window_avoidance 两例实证）。yield 后清理，
    惰性导入 + 吞异常：清理失败不得影响用例结果判定。
    """
    yield
    try:
        from core.admin_monitor import (
            _ADMIN_DISPATCH_CLAIMED_SPECS,
            _ADMIN_DISPATCH_CLAIM_LOCK,
            _ADMIN_DISPATCH_CLAIM_STATS,
        )

        with _ADMIN_DISPATCH_CLAIM_LOCK:
            _ADMIN_DISPATCH_CLAIMED_SPECS.clear()
        _ADMIN_DISPATCH_CLAIM_STATS["yield"] = 0
    except Exception:
        pass


def _sweep_dead_basetemp_roots(root: Path, keep: str) -> None:
    """清扫归属进程已死的 pid 唯一 basetemp 残根（防独占泄漏跨会话累积）。

    残根判定：目录名 ``pytest-basetemp-<pid>`` 且该 pid 探测已死
    （ProcessLookupError）。pid 复用/存活/探测失败（EPERM 等）一律保守跳过；
    清扫失败忽略（并发/权限）。只清本项目 .fenix/ 下、仅在本会话兜底路径
    setup 时调用一次。
    """
    import os
    import shutil

    try:
        children = list(root.iterdir())
    except OSError:
        return
    for child in children:
        if child.name == keep or not child.name.startswith("pytest-basetemp-"):
            continue
        suffix = child.name.rsplit("-", 1)[-1]
        if not suffix.isdigit():
            continue
        try:
            os.kill(int(suffix), 0)
        except ProcessLookupError:
            shutil.rmtree(child, ignore_errors=True)
        except OSError:
            continue


@pytest.fixture(autouse=True, scope="session")
def _isolated_basetemp_cleanup(request):
    """会话级：把 tmp_path 根隔离到项目 .fenix/，并在会话结束自清（清理方案 A+B）。

    背景：pytest 默认 basetemp 落 ``/tmp/pytest-of-<user>/``，多项目/多并发套件
    共用同一基址；pytest 仅在会话结束清理自己那一层并保留 ~5 个历史目录，长期
    累积到 GB 级（实测单机 1.4G / 33k 条目），且 tmp_path 的 ``make_numbered_dir``
    每用例扫一次目录，随条目数线性变慢。

    A：basetemp 改到 ``<project_root>/.fenix/pytest-basetemp-<pid>``（gitignored，
    随项目与会话隔离，--basetemp 由 run_full_suite.py 注入且其主机锁串行化，
    无须后缀；此处兜底直接跑 pytest 的场景无锁保护）。
    B：会话结束 ``shutil.rmtree`` 本次 basetemp，杜绝跨会话累积。

    对**给定 basetemp**（--basetemp 传入）pytest 会先清空再建——故即使上一轮
    进程被 SIGKILL 未走本清理，下一轮也从干净目录起跑，不会无限增长。

    C：进程级 ``GIT_CEILING_DIRECTORIES`` 钉到 basetemp 根，切断 git 仓库向上
    发现。成因：basetemp 落在 Fenix Harness 仓库内部（``.fenix/pytest-basetemp``，gitignore
    仅挡提交、不挡发现）→ 用例在 ``tmp_path`` 里再建临时目录时，任何不加 ``-C``
    的 ``git`` 调用都会经父目录链上溯命中 /root/fenix-harness/.git 主树。典型假失败：
    自省摘要 `_collect_recent_commits` 对「非 git 目录」本该降级为「（git log
    读取失败）」，却读到**主树提交**→ 降级分支永不触发（2026-09-22 全量回归
    ``TestSummaryGitCommits::test_daily_summary_git_unavailable_degrades``）。
    钉 ceiling 使 tmp 树对 git 呈「非仓库」态，与 /tmp 落点语义一致。仅设一次
    （setdefault）：尊重任何既有 ceiling。
    """
    import os
    import shutil

    factory = request.session.config._tmp_path_factory
    # 是否调用方显式给定（--basetemp，锁保护面共享根）——收尾清理按此分流
    # （自建 pid 唯一根照常自清；共享根不删，理由见函数尾注释）。
    given_by_caller = factory._given_basetemp is not None
    # 若调用方未指定 basetemp，兜底指到项目内（与 run_full_suite.py 同落点）。
    # 带 pid 后缀：裸 pytest 会话无主机锁保护，固定共享根下两个并发会话会在
    # 一方收尾时 rmtree 连根拔掉另一方在飞的 tmp 树——幸存方缓存 _basetemp
    # 不重建，后续全部 tmp_path 用例 setup 报 basetemp ENOENT（2026-11-21
    # 全量回归 16% 起批量 setup 假失败实证）。pid 唯一根互不交叉，宁可留
    # 残目录也不互删（对齐 run_full_suite.py 锁回退的 ``basetemp-<pid>``
    # 形态）；setup 顺带清扫死进程残根回收泄漏。
    if factory._basetemp is None and factory._given_basetemp is None:
        project_root = Path(__file__).resolve().parent.parent
        base = project_root / ".fenix" / f"pytest-basetemp-{os.getpid()}"
        base.parent.mkdir(parents=True, exist_ok=True)
        _sweep_dead_basetemp_roots(base.parent, keep=base.name)
        factory._given_basetemp = base
    # C：git 仓库发现上溯不得越过 basetemp 根（见 docstring）。
    base = factory._basetemp or factory._given_basetemp
    if base is not None:
        existing = os.environ.get("GIT_CEILING_DIRECTORIES")
        os.environ.setdefault(
            "GIT_CEILING_DIRECTORIES",
            str(base) + ((os.pathsep + existing) if existing else ""),
        )
    yield
    # 会话结束清理本次 basetemp，忽略失败（并发/权限）。只清自建 pid 唯一根
    # （该根无他者使用）；调用方给定共享根不再收尾 rmtree——同根无锁并发
    # 会话一方收尾连根拔掉另一方在飞 tmp 树，正是 2026-11-22 全量回归 907 例
    # 批量 setup 假失败事故的删除源之一（幂等兜底见 _ensure_basetemp_alive）。
    # 卫生由 pytest 给定根语义兜底：下一会话首次 getbasetemp() 先 rm_rf 再建，
    # 不跨会话累积。
    if not given_by_caller:
        try:
            if base is not None:
                shutil.rmtree(base, ignore_errors=True)
        except Exception:
            pass


# [fenix-ignore:0d455012bcbe] 2026-11-22 全量回归批量 setup ENOENT（共享根被外部删除后 TempPathFactory 缓存不重建，同根因台账条目 0d455012bcbe/0d70a3b6c355/0d7aa73387e7 等共 31 条）已由本函数两层生命线修复（pytest_runtest_setup 前置层 + _basetemp_liveness_guard 函数级兜底层），定向复现与防护自测均全绿，勿重报
def _ensure_basetemp_alive(factory) -> None:
    """尽力重建工厂已缓存的 basetemp 根（_basetemp_liveness_guard 行为体，独立成函数便于直测）。

    TempPathFactory 在首次 getbasetemp() 后缓存 ``_basetemp`` 且永不重建；
    共享固定根被外部删除者（无锁并发会话收尾 rmtree、外部清理周期等）中途
    拔掉时，幸存会话后续全部 tmp_path 用例 setup 直接报 basetemp ENOENT
    （2026-11-22 全量回归 907 例批量假失败形态）。每用例一次幂等 mkdir
    （stat 命中即返回）把该失败从「会话内剩余用例雪崩」降级为「该用例拿到
    一棵全新 tmp 树」。属性缺失/删除失败（并发/权限）fail-open，与
    _sweep_dead_basetemp_roots 同形态。
    """
    try:
        base = getattr(factory, "_basetemp", None) or getattr(
            factory, "_given_basetemp", None
        )
        if base is not None:
            base.mkdir(parents=True, exist_ok=True)
    except (AttributeError, OSError):
        pass


@pytest.fixture(autouse=True)
def _basetemp_liveness_guard(request):
    """每用例生命线：确保当前已缓存的 basetemp 根仍在盘（语义见 _ensure_basetemp_alive）。

    autouse 函数级夹具在同 scope 内先于显式请求的夹具装配，保障重建先于
    本用例 tmp_path 的 mktemp；即便删除发生在上一用例收尾与本用例装配之间
    的窗口，代价也只是本用例拿到一棵全新 tmp 树，不再全会话雪崩。

    作用域缺口：session/module 级夹具在函数级 autouse 之前实例化，共享根恰
    在其首次装配前被拔除时，重建来不及发生，夹具内直接报 basetemp ENOENT
    并级联拖垮该作用域全部用例——该缺口由下方 ``pytest_runtest_setup`` 前置
    钩子层收口（本夹具保留为函数级兜底层）。
    """
    _ensure_basetemp_alive(request.session.config._tmp_path_factory)
    yield


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    """setup 阶段前置生命线：先于**任何作用域**夹具实例化保 basetemp 根在盘。

    ``_basetemp_liveness_guard`` 是函数级 autouse 夹具，只先于同作用域显式
    夹具；session/module 级夹具在它之前装配——给定共享根恰在其首次实例化前
    被外部拔除（无锁并发会话收尾、外部清理周期）时，重建来不及发生，夹具内
    直接报 basetemp ENOENT 并级联拖垮该作用域全部用例。此钩子把重建提前到
    任何夹具装配之前：tryfirst 保证先于 runner 默认实现的夹具装配阶段；幂等
    mkdir（stat 命中即返回）+ fail-open 语义与 ``_ensure_basetemp_alive``
    一致。与函数级守卫构成两层（钩子为前置层，夹具为函数级兜底层）。
    """
    _ensure_basetemp_alive(item.session.config._tmp_path_factory)


def _collection_arg_is_conftest_file(invocation_dir: Path, arg: str) -> bool:
    """判定收集参数是否指向显式 conftest.py 文件目标。

    仅匹配「纯路径、文件名恰为 conftest.py、真实存在」形态；``::`` nodeid
    与目录参数不匹配（留给 pytest 原生语义），参数解析失败保守判否。
    """
    if "::" in arg:
        return False
    try:
        path = (invocation_dir / arg).resolve()
    except OSError:
        return False
    return path.name == "conftest.py" and path.is_file()


def pytest_configure(config):
    """收集参数生命线：剥离显式 conftest.py 目标，空集回退 ``tests/`` 全量。

    背景：定向回归把触碰面 ``tests/conftest.py`` 原样注入收集参数
    （core/code_fix.py 侧消毒守卫已将其剔除——但该守卫落地晚于活跃 daemon
    进程导入，旧代码窗口内 ``pytest ${FENIX_TEST_TARGETS:-tests/} …
    tests/conftest.py`` 双通道均注入 conftest.py）。pytest 对 conftest.py
    恒不收集（显式入参位亦然）→ 零用例、退出码 5 → junit tests=0 被
    fail-closed 判 parse_error，批回归整轮蒸发、批循环无限重烧
    （2026-11-22 code-fix 回归-1795330109 实测）。本钩子在 pytest 层补同
    语义生命线：剥离显式 conftest.py 文件参数（其余参数原样保留），剥离后
    空集按既有 fail-open 语义回退 ``tests/`` 全量——与 core 侧
    ``_test_target_poison_reason``「剔除后空集回退全量」约定对齐，新旧
    daemon 版本下行为一致（新版先消毒出全量参数时本钩子 no-op）。

    pytest 机制注记：``config.args`` 在 ``Config.parse`` 尾部 ``_decide_args``
    已定稿为 positional 收集参数，而收集在 ``pytest_collection``（晚于
    ``pytest_configure``）才经 ``perform_collect`` 消费 ``config.args``——
    就地改写即改本会话收集面。pytester 内层 run 不加载本 conftest（confcutdir
    隔离在 pytester tmp），不受影响。
    """
    args = list(getattr(config, "args", None) or [])
    if not args:
        return
    invocation_dir = getattr(config, "invocation_params", None)
    if invocation_dir is None:
        return
    dropped = [
        arg for arg in args if _collection_arg_is_conftest_file(invocation_dir.dir, arg)
    ]
    if not dropped:
        return
    kept = [arg for arg in args if arg not in dropped]
    fallback_full = not kept
    if fallback_full:
        kept = ["tests/"]
    config.args[:] = kept
    warnings.warn(
        "收集参数含显式 conftest.py 目标（pytest 恒不收集，零用例即空结果）："
        f"已剥离 {dropped!r}"
        + ("，空集回退 tests/ 全量" if fallback_full else "")
    )


# ── 单用例超时豁免清单（add-per-test-timeout-gate）─────────────────────────
# 全局门：pytest.ini timeout=10（signal）。确需超过 10s 的用例在
# tests/timeout-allowlist.yaml 显式登记（nodeid + timeout_seconds + reason），
# 钩子在收集期按 nodeid 逐字匹配注入 pytest.mark.timeout(N) 覆盖单用例阈值。
# 清单 schema（reason 非空、timeout_seconds > 0、YAML 可解析）由
# tests/test_timeout_gate.py::TestTimeoutAllowlistSchema 机械校验——违规判
# 测试失败（防静默豁免）；注入侧对不可解析清单只告警不炸收集。

import warnings

TIMEOUT_ALLOWLIST_PATH = Path(__file__).resolve().parent / "timeout-allowlist.yaml"


def load_timeout_allowlist(path=None):
    """读取豁免清单，返回 (entries, error)。

    entries：原始条目列表（逐条合法性交给 validate_timeout_allowlist /
    tests/test_timeout_gate.py 的 schema 校验）；文件缺失按空清单处理；
    YAML 解析失败或顶层结构非法时返回 ([], 原因文本)——调用方决定告警或判失败。
    """
    allowlist_path = path or TIMEOUT_ALLOWLIST_PATH
    if not allowlist_path.exists():
        return [], None
    try:
        import yaml

        data = yaml.safe_load(allowlist_path.read_text(encoding="utf-8"))
    except Exception as exc:  # yaml.YAMLError / 编码异常：清单不可解析
        return [], f"豁免清单 YAML 解析失败：{exc!r}"
    if data is None:
        data = {"entries": []}
    if not (isinstance(data, dict) and isinstance(data.get("entries"), list)):
        return [], (
            "豁免清单顶层须为 {entries: [...]} 映射（entries 为条目列表），"
            f"实际 {type(data).__name__}"
        )
    return data["entries"], None


def validate_timeout_allowlist(entries):
    """逐条校验豁免清单条目，返回违规描述列表（空列表 = 合法）。

    校验规则（防静默豁免）：nodeid 非空字符串；timeout_seconds 为 >0 数值
    （布尔不算数）；reason 非空字符串——豁免必须写明为何 10s 不够。
    """
    violations = []
    if not isinstance(entries, list):
        return [f"清单须为条目列表，实际 {type(entries).__name__}"]
    for idx, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
            violations.append(
                f"第 {idx} 条：条目须为映射（nodeid/timeout_seconds/reason），"
                f"实际 {type(entry).__name__}"
            )
            continue
        where = f"第 {idx} 条"
        nodeid = entry.get("nodeid")
        if not isinstance(nodeid, str) or not nodeid.strip():
            violations.append(
                f"{where}：nodeid 缺失或为空（须与 pytest --collect-only 输出逐字一致）"
            )
        else:
            where = f"第 {idx} 条（{nodeid}）"
        seconds = entry.get("timeout_seconds")
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or seconds <= 0:
            violations.append(f"{where}：timeout_seconds 须为 >0 的数值，实际 {seconds!r}")
        reason = entry.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            violations.append(f"{where}：reason 缺失或为空（豁免必须写明为何 10s 不够）")
    return violations


def _usable_allowlist_entry(entry):
    """钩子注入仅认结构合法的条目（条目级违规由 schema 校验用例拦截上报）。"""
    seconds = entry.get("timeout_seconds") if isinstance(entry, dict) else None
    return (
        isinstance(entry, dict)
        and isinstance(entry.get("nodeid"), str)
        and isinstance(seconds, (int, float))
        and not isinstance(seconds, bool)
        and seconds > 0
    )


def pytest_collection_modifyitems(config, items):
    """豁免清单注入（add-per-test-timeout-gate 任务 2.2）。

    按 nodeid 逐字匹配清单条目，命中即注入 pytest.mark.timeout(N) 覆盖全局
    10s 门。清单不可解析时发 warning 并放弃本轮注入（不炸收集）；条目级违规
    由 tests/test_timeout_gate.py::TestTimeoutAllowlistSchema 在回归中判失败。
    """
    entries, error = load_timeout_allowlist()
    if error is not None:
        warnings.warn(f"单用例超时豁免清单不可用，本轮未注入任何豁免：{error}")
        return
    by_nodeid = {
        entry["nodeid"]: entry for entry in entries if _usable_allowlist_entry(entry)
    }
    for item in items:
        entry = by_nodeid.get(item.nodeid)
        if entry is not None:
            item.add_marker(pytest.mark.timeout(entry["timeout_seconds"]))


def make_project(tmp_path: Path, name: str = "proj-a", otherspec: bool = True) -> Path:
    """构造一个可用的 Fenix Harness 项目目录。

    otherspec=False 时 STATE.md 不含 otherspec 条目（原 test_dashboard_watcher
    本地变体）；默认 True 与原 test_dashboard_api 版逐字节一致。
    """
    proot = tmp_path / name
    (proot / ".fenix" / "logs").mkdir(parents=True, exist_ok=True)
    (proot / ".fenix" / "runs").mkdir(parents=True, exist_ok=True)
    (proot / ".fenix" / "verify-progress" / "myspec" / "screenshots").mkdir(parents=True, exist_ok=True)
    (proot / "spec" / "changes" / "myspec" / "specs").mkdir(parents=True, exist_ok=True)

    state_body = (
        "# Fenix Project State\n\n## Specs\n\n"
        "### myspec\n- status: testing\n- priority: 2\n- created: 2026-01-01T00:00:00+00:00\n"
        "- updated: 2026-01-02T00:00:00+00:00\n- error: null\n- depends_on: null\n"
    )
    if otherspec:
        state_body += (
            "\n### otherspec\n- status: done\n- priority: 1\n- created: 2026-02-01T00:00:00+00:00\n"
            "- updated: 2026-02-02T00:00:00+00:00\n- error: null\n- depends_on: null\n"
        )
    (proot / ".fenix" / "STATE.md").write_text(state_body, encoding="utf-8")

    (proot / ".fenix" / "config.yaml").write_text("project:\n  name: fake\n", encoding="utf-8")

    (proot / "spec" / "changes" / "myspec" / "tasks.md").write_text(
        "## 1. 阶段一\n\n"
        "- [x] 1.1 任务一\n"
        "- [ ] 1.2 任务二\n\n"
        "## 2. 阶段二\n\n"
        "- [ ] 2.1 任务三\n",
        encoding="utf-8",
    )

    (proot / "spec" / "changes" / "myspec" / "specs" / "spec.md").write_text(
        "## ADDED Requirements\n\n### Requirement: 功能\n\n"
        "#### Scenario: 场景一\n- **WHEN** x\n- **THEN** y\n\n"
        "#### Scenario: 场景二\n- **WHEN** a\n- **THEN** b\n",
        encoding="utf-8",
    )

    # 验证产物
    (proot / ".fenix" / "verify-progress" / "myspec.json").write_text(
        json.dumps({"total": 3, "done": 1, "current": "场景二"}), encoding="utf-8"
    )
    (proot / ".fenix" / "verify-progress" / "myspec" / "report.json").write_text(
        json.dumps({
            "summary": {"total": 2, "passed": 1, "failed": 1, "warnings": 0, "errors": 0},
            "scenarios": [
                {"scenario_id": "sc-1", "status": "pass", "description": "通过场景",
                 "assertion_results": [{"type": "element_visible", "pass": True}]},
                {"scenario_id": "sc-2", "status": "fail", "description": "失败场景",
                 "assertion_results": [{"type": "text_match", "pass": False,
                                        "message": "期望 '5' 实际 'x'"}],
                 "screenshots": ["fail.png"]},
            ],
        }), encoding="utf-8"
    )
    (proot / ".fenix" / "verify-progress" / "myspec" / "test_scenarios.json").write_text(
        json.dumps([{"id": "sc-1"}, {"id": "sc-2"}]), encoding="utf-8"
    )
    (proot / ".fenix" / "verify-progress" / "myspec" / "screenshots" / "fail.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")

    # 运行记录（一条已完成 + 一条运行中）
    (proot / ".fenix" / "runs" / "impl-myspec-1780000000.jsonl").write_text(
        json.dumps({"type": "system", "subtype": "init"}, ensure_ascii=False) + "\n"
        + json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "开始实现"}]}}, ensure_ascii=False) + "\n"
        + json.dumps({"type": "result", "result": "完成", "num_turns": 5}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    (proot / ".fenix" / "runs" / "verify-myspec-1780001000.jsonl").write_text(
        json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "playwright_cli", "input": {"action": "click"}}]}}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    # 事件日志（时间戳必须是最近时间，get_recent_events 按分钟窗口过滤）。
    # 文件名用 FlockRotatingFileHandler 真实命名 fenix-harness.log（轮转备份为
    # fenix-harness.log.N）；旧值 fenix-harness-2026.log 是生产端不会产生的失真名，
    # get_recent_events 的 glob（fenix-harness.log*）匹配不到会假失败。
    (proot / ".fenix" / "logs" / "fenix-harness.log").write_text(
        json.dumps({"timestamp": datetime.now(timezone.utc).isoformat(), "level": "INFO",
                    "component": "pm_engine", "message": "scan"}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    (proot / "spec" / "changes" / "myspec" / "verification-report.md").write_text(
        "# 验证报告\n\n## Bug 汇总\n- 严重缺陷：点击保存按钮无反应\n  根因：事件未绑定\n",
        encoding="utf-8",
    )
    return proot


class _TestServer:
    """在临时目录上启动 DashboardHTTPServer，线程后台运行。"""

    def __init__(self, registry: Registry, static_dir: Path):
        self.port = find_free_port(20000)
        self.httpd = DashboardHTTPServer(("127.0.0.1", self.port), registry, static_dir)
        self.thread = threading.Thread(target=lambda: self.httpd.serve_forever(poll_interval=0.05), daemon=True)
        self.thread.start()

    def get(self, path: str, raw: bool = False):
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("GET", path)
            resp = conn.getresponse()
            body = resp.read()
            if raw:
                return resp.status, resp.getheader("Content-Type"), body
            return resp.status, json.loads(body)
        finally:
            conn.close()

    def get_ex(self, path: str, headers: dict | None = None):
        """GET 的扩展形态：可带请求头，返回 (status, 响应头 dict, body bytes)。

        条件请求用例（add-dashboard-paging-and-etag 1.4）需要读 ETag 响应头
        与原始空体；既有 get() 语义零改动，本方法独立并行。
        """
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("GET", path, headers=headers or {})
            resp = conn.getresponse()
            body = resp.read()
            return resp.status, {k: v for k, v in resp.getheaders()}, body
        finally:
            conn.close()

    def _req(self, method: str, path: str):
        import http.client
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(method, path)
            resp = conn.getresponse()
            body = resp.read()
            return resp.status, json.loads(body)
        finally:
            conn.close()

    def post(self, path: str):
        return self._req("POST", path)

    def post_json(self, path: str, payload: dict):
        import http.client
        body = json.dumps(payload).encode("utf-8")
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(
                "POST", path, body=body,
                headers={"Content-Type": "application/json",
                         "Content-Length": str(len(body))},
            )
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, json.loads(data)
        finally:
            conn.close()

    def delete(self, path: str):
        return self._req("DELETE", path)

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture()
def server_fx(tmp_path):
    proot = make_project(tmp_path)
    cfg = tmp_path / "dashboard.yaml"
    reg = Registry(config_path=cfg)
    reg.save({"port": 8787, "projects": [{"name": "proj-a", "path": str(proot)}],
              "scan_dirs": [str(tmp_path / "scan-empty")]})
    srv = _TestServer(reg, Path(__file__).resolve().parents[1] / "core" / "dashboard" / "static")
    yield proot, srv
    srv.stop()
