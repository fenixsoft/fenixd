#!/usr/bin/env python3
"""
Incremental test selection tool for Fenix.

Analyzes Python import chains to determine which tests are affected by
changes to specific files. Uses AST parsing for accurate analysis.

Usage:
    python3 bin/test_for.py <file1> [file2 ...]     # Run affected tests
    python3 bin/test_for.py --dry-run <file1> ...    # List tests without running
    python3 bin/test_for.py --all                     # Run all tests

并发隔离声明（concurrent-suite-isolation）：本工具不承诺并发隔离——不注入
FENIX_SUITE_PORT_BASE 端口段环境变量，也不参与 .fenix/full-suite.lock 主机级
互斥（两者均只在 bin/run_full_suite.py / core/regression.py 全量入口实现）。
增量选测与 --all 两条 pytest 路径继承父环境直接起子进程，选中的用例同样会拉起
固定端口（19000-19019 全主机编译期常量段）的 dev server/daemon 类集成测试，
与并发执行的全量套件或其他增量跑存在撞端口风险：请勿与全量入口并发使用。
"""

import argparse
import ast
import os
import sys
from collections import deque
from pathlib import Path
from typing import Set, Dict, List, Optional
import subprocess

_FRAMEWORK_ROOT = Path(__file__).resolve().parent.parent
if str(_FRAMEWORK_ROOT) not in sys.path:
    sys.path.insert(0, str(_FRAMEWORK_ROOT))

# W9 平台化收口：击杀/信号常量经平台缝单点（signal.SIGKILL 在 Windows 缺失）
from core.platform import api as pal

# 有界运行约定（对齐 bin/run_full_suite.py 的 fix-run-hang-amplification）：
# faulthandler_timeout 让挂起用例先打印各线程栈（定位挂点），子进程硬超时兜底
# 中止（独立进程组 SIGTERM→SIGKILL，孙进程一并中止）——存量死循环挂起可超
# 1 小时，裸跑会让开发者终端被无限期挂住。
FAULTHANDLER_TIMEOUT_SECONDS = 300
SUBPROCESS_TIMEOUT_SECONDS = 3600


def normalize_module_path(file_path: str, project_root: Path) -> Optional[str]:
    """Convert file path to Python module path (relative to project root).

    先按 project_root 归一（resolve 会一并解析符号链接），归一失败（目标不在
    项目内）返回 None 由调用方告警——否则绝对路径/无 core·tests 前缀的路径会
    拼出永不匹配的模块名，静默零命中后以「No tests affected」exit 0 收场。
    """
    # Remove .py extension
    path = Path(file_path)
    if path.suffix == ".py":
        path = path.with_suffix("")

    # Normalize to a path under project_root (absolute or cwd-relative alike)
    try:
        rel = path.resolve().relative_to(project_root)
    except ValueError:
        return None

    # Convert to module path (replace / with .)
    parts = list(rel.parts)

    # 保留 project_root 相对全路径作为模块名。旧实现用 parts.index 剥首个出现的
    # core/tests 段，但顶层 core/…、tests/… 路径的模块名本就以该段开头（截断属
    # no-op），而中段同名目录（如 tests/fixtures/scheduling-showcase/tests/
    # foo.py）会被错误折叠成与 build_import_graph 的 tests.* 键空间不符的模块名
    # （core.foo 等），导入链匹配零命中——故取消截断。
    return ".".join(parts)


def extract_imports_from_file(file_path: str, package: Optional[str] = None) -> Set[str]:
    """Extract all imports from a Python file using AST.

    ``package`` 是该文件所在包的绝对模块路径（如 tests/helpers.py 属于包
    tests），用于把相对导入归一为绝对模块名；无包信息时相对导入不记边
    （不再退回按可能撞名的顶层名记边）。
    """
    imports = set()

    try:
        with open(file_path, "r", encoding="utf-8") as f:
            content = f.read()

        tree = ast.parse(content, filename=file_path)

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imports.add(alias.name)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    # 相对导入归一口径：level 为相对所在包的上溯层数（level=1
                    # 基准即所在包本身，先剥 level-1 层包前缀），结合所在文件
                    # 包路径归一成绝对模块名再记边——`from .pkg import y` 不
                    # 再按顶层 'pkg' 撞名误配；`from . import x`（module 为
                    # None）至少记录所在包自身依赖边，并补 alias 级子模块边
                    # 防漏配。过度上溯（剥空包前缀）不记边。
                    if package:
                        base_parts = package.split(".")
                        # level-1 超过包深度时剩余前缀长度 <= 0：负切片会从尾
                        # 部回剥留下非空前缀（如包深度 2、level=4 时 anchor 落
                        # 在顶层包名），记入源码运行时必然 ImportError 的假依
                        # 赖边，过度上溯（cut<=0）须一律跳过记边
                        cut = len(base_parts) - (node.level - 1)
                        if cut <= 0:
                            continue
                        anchor = base_parts[:cut]
                        if anchor:
                            base = ".".join(anchor)
                            if node.module:
                                imports.add(f"{base}.{node.module}")
                            else:
                                imports.add(base)
                                for alias in node.names:
                                    imports.add(f"{base}.{alias.name}")
                elif node.module:
                    imports.add(node.module)
    # ValueError：ast.parse 对含 NUL 字节等非法源文本抛 ValueError 而非
    # SyntaxError（source code string cannot contain null bytes），并入同一
    # 单文件 fail-open 口径告警后跳过，不让单个坏文件打断全图构建。
    except (SyntaxError, UnicodeDecodeError, ValueError) as e:
        print(f"Warning: Could not parse {file_path}: {e}", file=sys.stderr)
    except OSError as e:
        # rglob 扫描与读取之间目标可能被并发删除、权限受限，或是名为 *.py 的
        # 目录；OSError 族按同样 fail-open 口径告警后返回空 imports，单文件
        # 失败不中断全图构建。
        print(f"Warning: Could not read {file_path}: {e}", file=sys.stderr)

    return imports


def _is_executable_test_module(module_path: str, tests_dir: str) -> bool:
    """模块键是否对应 pytest 可收集执行的测试文件（末段 test_* / *_test 命名）。

    图节点含 conftest/helpers/__init__ 等非测试命名中转模块，仅在最终把
    选中项转成可执行文件列表（及 conftest 作用域选测）时按此口径过滤。

    判定与 _module_suffix_to_test_file 同一口径：键内的 "." 既可能是目录
    边界，也可能是文件名自带的点号（tests/test_v1.2.py → tests.test_v1.2），
    直接 rsplit 取末段会把点号文件名截成 "2" 而误判为非测试模块、在出口
    被丢弃漏跑（code-review item fe4865bb5b9c）。因此先按同一套逐位置探测
    把键回转成实际文件、以真实文件名去 .py 后的完整末段判定；键回转不出
    任何实际文件（如显式映射指向不存在路径）时退回 rsplit 末段口径，维持
    「命名不合法」与「文件不存在」两类出口告警的既有分流。两个调用方（
    conftest 作用域选测、main 出口过滤）传入的键均带 tests. 前缀，与
    module_path[6:] 的切片约定一致。
    """
    test_file = _module_suffix_to_test_file(Path(tests_dir), module_path[6:])
    if test_file is not None:
        stem = test_file.stem
        return stem.startswith("test_") or stem.endswith("_test")
    last_segment = module_path.rsplit(".", 1)[-1]
    return last_segment.startswith("test_") or last_segment.endswith("_test")


def build_import_graph(tests_dir: str) -> Dict[str, Set[str]]:
    """Build import graph for all Python modules under tests/.

    tests/ 下全部 .py（含 conftest.py、helpers.py、__init__.py 等非测试
    命名模块）都入图作中转节点：helpers 等中转模块的依赖边靠图遍历传递
    到间接 import 它们的测试，conftest 目标靠作用域特判选中（见
    find_affected_tests）；仅最终出口按 test_*.py / *_test.py 命名过滤成
    可执行文件列表。隐藏文件（. 开头的探针脚本）不可被导入，不入图。
    """
    graph = {}

    # rglob 递归覆盖嵌套测试目录（如 tests/v2/、tests/fixtures/…/tests/）。
    for py_file in sorted(Path(tests_dir).rglob("*.py")):
        if any(part.startswith(".") for part in py_file.relative_to(Path(tests_dir)).parts):
            continue

        rel_module = ".".join(py_file.relative_to(Path(tests_dir)).with_suffix("").parts)
        module_path = f"tests.{rel_module}"
        # 所在包路径 = py_file.parent 相对 tests_dir 的目录段以 "." 拼接（无目录
        # 段时回退顶层包 tests），不从模块键 rsplit 推导：文件名自带点号时（如
        # tests/test_v1.2.py → 键 tests.test_v1.2）末段点号会被误当段边界，把
        # 所在包错推成 tests.test_v1（真实包为 tests），相对导入会被锚到不存在
        # 的包而生成永不匹配的依赖边；按目录段拼接与文件名是否含点号解耦，普通
        # 文件两种推导结果完全一致。
        package = ".".join(("tests", *py_file.parent.relative_to(Path(tests_dir)).parts))
        imports = extract_imports_from_file(str(py_file), package)
        graph[module_path] = imports

    return graph


def _module_suffix_to_test_file(base: Path, module_suffix: str) -> Optional[Path]:
    """把模块键剥掉 ``tests.`` 前缀后的后缀回转成 ``base`` 下实际存在的测试文件。

    模块键由 build_import_graph 把路径分隔符全拼成 "." 生成（仅剥文件自身的
    .py 后缀），键内的 "." 因此既可能是目录边界，也可能是文件名/目录名自带的
    点号（如 tests/test_v1.2.py → tests.test_v1.2、tests/pkg.v2/test_x.py →
    tests.pkg.v2.test_x）：机械地把全部 "." 当分隔符回转会折成不存在的路径
    （test_v1/2.py、pkg/v2/test_x.py），该测试被排除出增量选测。这里在键内
    每个 "." 逐位置区分段边界，优先按目录边界解释、无可命中再回退整段作文件
    名——无点号场景两个解释重合，结果与旧机械回转完全一致；返回第一个实际
    存在的文件，无任何解释命中时返回 None（由调用方按「回转后文件不存在」告警）。
    """
    start = 0
    while True:
        dot = module_suffix.find(".", start)
        if dot == -1:
            break
        sub = _module_suffix_to_test_file(
            base / module_suffix[:dot], module_suffix[dot + 1:]
        )
        if sub is not None:
            return sub
        start = dot + 1
    whole = base / (module_suffix + ".py")
    return whole if whole.exists() else None


def find_affected_tests(
    target_module: str,
    import_graph: Dict[str, Set[str]],
    tests_dir: str,
    max_depth: int = 3,
) -> Set[str]:
    """Find tests affected by changes to target module.

    Uses BFS to traverse import chain up to max_depth levels.
    Handles partial matches (e.g., core.pm_engine.dispatch matches core.pm_engine).
    """
    affected = set()
    # conftest.py 目标特判：conftest 变更实际作用于其所在目录（含子目录）
    # 作用域内的全部测试，而没有任何测试显式 import conftest——仅靠导入链
    # 匹配必然零命中（虚假绿色）。工具无 pytest 收集器，按目录映射为该作用
    # 域下全部可执行测试模块（tests/conftest.py → tests. 前缀全部；嵌套
    # conftest 如 tests.v2.conftest → tests.v2. 前缀）。
    if target_module.endswith(".conftest"):
        scope_prefix = target_module[: -len(".conftest")] + "."
        for test_module in import_graph:
            if _is_executable_test_module(
                test_module, tests_dir
            ) and test_module.startswith(scope_prefix):
                affected.add(test_module)
    # __init__.py 目标特判：包 __init__（core/__init__.py、tests/pkg/__init__.py）
    # 归一后以 .__init__ 结尾（core.__init__），而导入图依赖边只有包（core）或
    # 子模块（core.xxx）形态——末段 __init__ 永不出现在边上，三种匹配式对子模块
    # 导入者恒不成立（改 core/__init__.py 实际作用于 import core 任意子模块的
    # 全部测试，仅裸包导入可经 module.startswith(imp + '.') 偶合命中），典型
    # 结果接近零命中后以「No tests affected」exit 0 收场（虚假绿色）。把导入链
    # 匹配目标回退为父包名（core.__init__ → core），既有匹配式即可按前缀命中
    # 全部导入者，命中集是原行为的超集；tests/ 下 __init__ 同样受益
    # （tests.pkg.__init__ → tests.pkg）。目标自身的 self-inclusion 检查仍按
    # 原模块名（tests/**/__init__.py 在图中是中转键，维持既有出口过滤口径）。
    match_target = target_module
    if match_target.endswith(".__init__"):
        match_target = match_target[: -len(".__init__")]
    # 目标本身是被索引的模块（如直接编辑 tests/test_x.py 自身）时必然要跑
    # 自己：下方循环只按 imports 反查 importer，目标自身永不命中——否则改测试
    # 文件会零命中，以「No tests affected」exit 0 收场（虚假绿色）。graph 键即
    # tests/ 下全部 .py 模块（含 conftest/helpers 等非测试命名中转节点，
    # 出口处再按可执行命名过滤），成员判断已含该口径。
    if target_module in import_graph:
        affected.add(target_module)
    # deque + popleft（item c17938698c1d）：list.pop(0) 头部弹出 O(n)，整轮
    # BFS 最坏 O(n²)；deque 头弹 O(1)，append 入队侧语义不变。
    queue = deque([(match_target, 0)])
    visited = set()
    # 因 max_depth 截断未继续展开的命中项计数（code-review item bddfaa7fe44c）：
    # 深层导入链被静默漏选构成虚假绿色风险，出口处按计数告警
    depth_truncated = 0

    while queue:
        module, depth = queue.popleft()

        if module in visited or depth > max_depth:
            continue

        visited.add(module)

        # Check if any test imports this module (or a parent module)
        for test_module, imports in import_graph.items():
            # Check for exact match or partial match (parent module)
            for imp in imports:
                if module == imp or module.startswith(imp + ".") or imp.startswith(module + "."):
                    # 截断计数按首次命中去重：同一 test_module 可从多个父模块
                    # （或同父模块多条 import 边）反复命中，不去重会重复累加
                    # 致告警数字虚高。用 affected 而非 visited 判重——截断项
                    # 不入队、永不入 visited，visited 判不了重
                    first_hit = test_module not in affected
                    affected.add(test_module)
                    # Also check transitive imports
                    if depth < max_depth:
                        queue.append((test_module, depth + 1))
                    elif first_hit:
                        depth_truncated += 1
                    break

    if depth_truncated:
        print(
            f"Warning: {depth_truncated} matched test module(s) sit at the BFS "
            f"depth limit (max_depth={max_depth}); import chains passing through "
            "them are not followed, so tests beyond this depth may be missed. "
            "Raise it via the --max-depth flag if deeper coverage is needed.",
            file=sys.stderr,
        )
    return affected


def load_test_map(tests_dir: str) -> Dict[str, str]:
    """Load explicit test mappings from test_map.yaml."""
    map_file = Path(tests_dir) / "test_map.yaml"

    if not map_file.exists():
        return {}

    try:
        # 延迟导入（同 bin/fenix_detect_artifacts.py 口径）：PyYAML 缺失的
        # 环境里 --help/--dry-run 不再以 ImportError traceback 收场，此处
        # ImportError 由下方 except Exception 兜住告警后降级为空映射。
        import yaml

        with open(map_file, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)

        if not data or "explicit" not in data:
            return {}

        # explicit 空段（yaml 解析为 None）或误写为列表时回退空映射，
        # 避免 apply_explicit_mappings 对其调 .items() 抛 AttributeError 崩溃。
        if not isinstance(data["explicit"], dict):
            print(
                "Warning: test_map.yaml 'explicit' is not a mapping; ignoring explicit mappings.",
                file=sys.stderr,
            )
            return {}

        return data["explicit"]
    except Exception as e:
        print(f"Warning: Could not load test_map.yaml: {e}", file=sys.stderr)
        return {}


def apply_explicit_mappings(
    target_files: List[str], explicit_map: Dict[str, str], project_root: Path
) -> Set[str]:
    """Apply explicit test mappings for files without import relationships."""
    affected = set()

    # 键/值非字符串（值如手改 yaml 写成 core/foo.py: 123，键如裸数字 8787: ...
    # 被 safe_load 解析为 int）时打告警跳过——值异常进入 affected 后会在消费处
    # test_path.startswith("tests/") 抛 AttributeError，键异常则在本函数
    # pattern.endswith("/") 处抛 AttributeError，均使工具 traceback 崩溃。
    valid_map: Dict[str, str] = {}
    for pattern, test_file in explicit_map.items():
        if isinstance(pattern, str) and isinstance(test_file, str):
            valid_map[pattern] = test_file
        else:
            print(
                f"Warning: test_map.yaml explicit mapping {pattern!r} -> {test_file!r} "
                "is not a string; ignoring this mapping.",
                file=sys.stderr,
            )
    explicit_map = valid_map

    for target_file in target_files:
        # Normalize path——与 normalize_module_path 同口径（先 resolve 再相对化），
        # 否则传入 ./、绝对路径或含 .. 的目标时 startswith 对 yaml 中
        # core/xxx 形态的 pattern 全部失配，显式映射被静默跳过；
        # 归一失败（目标不在项目内）回退原串，保留旧行为。
        # 统一 as_posix()/os.sep→'/' 归一：Windows 上 str(Path) 产出反斜杠，
        # 与 test_map.yaml 按仓库惯例写成正斜杠的 pattern 整体静默失配，
        # 显式映射失效且无告警（漏跑增量测试成虚假绿色）。
        target_path = Path(target_file)
        try:
            target_str = target_path.resolve().relative_to(project_root).as_posix()
        except ValueError:
            target_str = str(target_path).replace(os.sep, "/")

        for pattern, test_file in explicit_map.items():
            # 按路径边界匹配：仅以 '/' 结尾的 pattern 视为目录前缀（前缀匹配），
            # 其余要求与目标完全相等——避免宽松 pattern（如 core/pm）把
            # core/pm_engine/... 等不相关目标也映射进 affected。
            # pattern 同样归一到正斜杠，两侧形态一致后再比较。
            pattern = pattern.replace(os.sep, "/")
            if pattern.endswith("/") and target_str.startswith(pattern):
                affected.add(test_file)
            elif target_str == pattern:
                affected.add(test_file)

    return affected


def _sweep_process_group(proc: subprocess.Popen) -> None:
    """三段清扫阶梯：SIGTERM 优雅窗口→整组 SIGKILL→收割（超时与 Ctrl-C 两路共用）。

    W9 平台化收口：击杀经 pal.kill_tree（守卫单点 + Windows 分层终止；
    resolve 型——start_new_session=True ⇒ pgid==pid 成员形态）。组已
    不存在时 pal 静默 False，与原 killpg 的 OSError 静默同向。阶梯执行
    期间再次 Ctrl-C 被吞掉以保证阶梯幂等走完，不留半截清扫的孤儿；首次
    Ctrl-C 仍由调用方（run_bounded）原样重抛（code-review item b19468cab880）。
    """
    try:
        pal.kill_tree(proc.pid, pal.SIGTERM,
                      caller="bin.test_for.run_bounded", resolve=True)
    except OSError:
        pass  # 进程已退出，无需再中止
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass
    except KeyboardInterrupt:
        # 宽限窗口内再次 Ctrl-C：吞掉，保证下方 SIGKILL 补杀+收割阶梯走完
        # （忽略 SIGTERM 的孙进程不因半截清扫成孤儿占端口），首次 Ctrl-C
        # 由调用方原样重抛（code-review item b19468cab880）。
        pass
    # 宽限期结束无论组长是否已退出都对整组补发 SIGKILL：pytest 组长通常
    # 即刻响应 SIGTERM 退出（上方 wait 正常返回），SIGKILL 若只留在 wait
    # 超时分支，组内忽略 SIGTERM 的孙进程（及窗口期新拉起的子进程）会
    # 逃过清扫成为孤儿；组已空时 pal 静默 False（原 killpg
    # ProcessLookupError 同向），静默吞掉。
    try:
        pal.kill_tree(proc.pid, pal.SIGKILL,
                      caller="bin.test_for.run_bounded", resolve=True)
    except OSError:
        pass  # 进程组已不存在
    try:
        proc.wait(timeout=10)  # 收割 SIGKILL 后的子进程，不留僵尸
    except subprocess.TimeoutExpired:
        # 击杀未完全生效的留痕（同 bin/run_full_suite.run_command 口径）：
        # SIGKILL 后 10s 仍不退仅见于 D 态等不可中断场景，静默吞掉会让
        # 「组内残留未收割进程」在复盘时无从发现。
        print(
            f"[test_for] 组内进程 SIGKILL 后 10s 仍存活，未完成收割 pid={proc.pid}",
            file=sys.stderr,
        )
    except KeyboardInterrupt:
        # 同上：收割等待被再次 Ctrl-C 打断时吞掉继续（SIGKILL 已补发完，
        # 至多少一次僵尸收割，本进程退出后由 init 兜底回收）。
        pass


def run_bounded(cmd: List[str], cwd, timeout: int = SUBPROCESS_TIMEOUT_SECONDS) -> tuple:
    """有界运行命令，硬超时时中止**整个进程组**（同 bin/run_full_suite.run_command）。

    子进程以独立进程组启动（``start_new_session=True``）：超时先对整组发
    SIGTERM 给短暂优雅窗口，宽限期结束再对整组**无条件**补发 SIGKILL（不
    论组长是否已退出——组长通常即刻退出，SIGKILL 若只挂在 wait 超时分支，
    组内忽略 SIGTERM 的幸存孙进程会逃过清扫；组已空时补发是无害 no-op）
    ——pytest 拉起的孙进程（v2 dev server、daemon 集成类测试等）一并中止，
    不留孤儿继续占端口/内存（本仓库已知残留 daemon 占端口会让下一次运行
    恒失败）。进程已退出、进程组已空（ProcessLookupError）等 killpg 失败
    静默吞掉。输出不经管道、直接透传终端，faulthandler 栈仍实时可见。

    返回 ``(returncode, timed_out)``；超时中止时 returncode 为 None。
    Ctrl-C（KeyboardInterrupt）中断等待时按同一阶梯清扫整组后原样重抛。
    """
    # [fenix-ignore:f4847e3ea045] basetemp 无需在此注入：tests/conftest.py 的 autouse 会话夹具已把未指定 --basetemp 的直接 pytest 运行兜底指到项目内 .fenix/pytest-basetemp 并在会话末自清，本工具两条 pytest 路径均必然加载该 conftest，不会落系统 /tmp 默认基址。
    proc = subprocess.Popen(cmd, cwd=str(cwd), start_new_session=True)
    try:
        return proc.wait(timeout=timeout), False
    except subprocess.TimeoutExpired:
        _sweep_process_group(proc)
        return None, True
    except KeyboardInterrupt:
        # 终端 Ctrl-C 的 SIGINT 只送达本脚本（子进程 start_new_session=True
        # 独立成组，不收该信号）：无清理即退出会让 pytest 及其孙进程
        # （dev server/daemon 集成测试）成为孤儿，继续占用本工具与全量
        # 入口共用的 19000-19019 端口段，打挂下一次运行。与超时路径同
        # 阶梯（SIGTERM 优雅窗口→整组 SIGKILL→收割）清扫后原样重抛。
        _sweep_process_group(proc)
        raise


def _build_pytest_cmd(extra: List[str]) -> List[str]:
    """构造有界 pytest 命令（run_tests 与 main --all 两路共用，单源化防漂移）。"""
    return [
        sys.executable,
        "-m",
        "pytest",
        "-v",
        "-o",
        f"faulthandler_timeout={FAULTHANDLER_TIMEOUT_SECONDS}",
    ] + extra


def _print_timeout_hint() -> None:
    """打印硬超时中止提示（run_tests 与 main --all 两路共用，单源化防漂移）。"""
    print(
        f"[test_for] 测试运行超过 {SUBPROCESS_TIMEOUT_SECONDS}s，已中止"
        f"（faulthandler {FAULTHANDLER_TIMEOUT_SECONDS}s 起打印的挂起栈见上方输出）；"
        f"挂起定位请改用: python3 bin/run_full_suite.py"
    )


def run_tests(test_files: List[str], dry_run: bool = False) -> int:
    """Run the specified test files.

    Bounded run: pytest runs with ``-o faulthandler_timeout`` (dumps thread
    stacks on hangs) and a subprocess hard timeout that kills the whole
    process group (孙进程一并中止，同 ``bin/run_full_suite.py``); on timeout
    a hint points to ``bin/run_full_suite.py`` for hanging-test triage.

    与该入口的同构仅限有界运行纪律；本路径不注入端口段、不参与主机锁（见
    模块 docstring 的并发隔离声明），勿与全量套件并发使用。

    Returns:
        pytest 子进程退出码（dry-run/无测试为 0）；硬超时中止返回 124（与
        ``bin/run_full_suite.py`` 及 timeout(1) 惯例一致，code-review item
        b8986e2d5546）。负值 = 被信号终止，调用方按 128+signum 归一退出（与
        main --all 分支同口径，code-review item dca024958cc3），不再折叠成
        普通失败 exit 1。
    """
    if not test_files:
        print("No tests affected. Consider running full test suite.")
        return 0

    if dry_run:
        print("Tests that would be run:")
        for test_file in sorted(test_files):
            print(f"  {test_file}")
        return 0

    # Run pytest with selected test files (bounded, 同 run_full_suite 约定)
    cmd = _build_pytest_cmd(test_files)
    print(f"Running: {' '.join(cmd)}")

    returncode, timed_out = run_bounded(
        cmd, Path(__file__).resolve().parent.parent, timeout=SUBPROCESS_TIMEOUT_SECONDS
    )
    if timed_out:
        _print_timeout_hint()
        # 超时退出码 124（timeout(1) 惯例，与 bin/run_full_suite.py 同口径，
        # code-review item b8986e2d5546）：调用方可区分「测试失败」与「挂起」
        return 124
    if returncode < 0:
        # 负 rc = pytest 子进程被信号终止（如 OOM killer 的 SIGKILL → -9）：按
        # shell 惯例补一行 128+signum 提示，退出码以负 rc 原样透传给调用方按
        # 同口径归一（code-review item dca024958cc3：与 main --all 分支一致，
        # 调用方可区分普通测试失败与 OOM/信号终止）。
        print(
            f"Warning: pytest was terminated by signal {-returncode} "
            f"(shell-convention exit code {128 - returncode}); "
            "this is not an ordinary test failure.",
            file=sys.stderr,
        )
    return returncode


def main():
    """Main entry point."""
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)

    # Parse arguments（argparse：未知 -- 开头参数报错退出 2，不再被误当目标文件）
    parser = argparse.ArgumentParser(description="Incremental test selection tool for Fenix.")
    parser.add_argument("files", nargs="*", help="target source files to analyze")
    parser.add_argument(
        "--dry-run", action="store_true", help="list affected tests without running them"
    )
    parser.add_argument("--all", action="store_true", help="run all tests")
    parser.add_argument(
        "--max-depth",
        type=int,
        default=3,
        help="BFS depth limit for import-chain analysis (default: 3); raise "
        "it if the depth-truncation warning reports missed deep tests",
    )
    args = parser.parse_args()

    dry_run = args.dry_run
    run_all = args.all
    target_files = list(args.files)

    # Get project root
    project_root = Path(__file__).resolve().parent.parent
    tests_dir = project_root / "tests"

    if run_all:
        if target_files:
            # --all 与位置文件参数同传时本分支只跑全量，文件列表被静默丢弃——
            # 打告警提示，避免使用者误以为两类输入都生效。
            print(
                f"Warning: --all ignores the {len(target_files)} given target "
                "file(s); the full test suite will run instead.",
                file=sys.stderr,
            )
        # 有界运行同 run_tests（同款常量）：faulthandler 先打印挂起栈，硬超时兜底中止
        cmd = _build_pytest_cmd([str(tests_dir)])
        if dry_run:
            # --dry-run 与 --all 组合：对齐 run_tests 的 dry-run 语义，
            # 仅列出将执行的完整命令，不实际起 pytest（避免 3600s 硬超时内的真实副作用）
            print(f"Dry-run: {' '.join(cmd)}")
            sys.exit(0)
        print("Running all tests...")
        returncode, timed_out = run_bounded(
            cmd, project_root, timeout=SUBPROCESS_TIMEOUT_SECONDS
        )
        if timed_out:
            _print_timeout_hint()
            # 超时退出码 124（timeout(1) 惯例，与 bin/run_full_suite.py 同口径，
            # code-review item b8986e2d5546）
            sys.exit(124)
        # 负 rc = pytest 子进程被信号终止（如 OOM killer 的 SIGKILL → -9）：按
        # shell 惯例归一为 128+signum（同 bin/run_full_suite.py 的归一口径）——
        # 负值原样经 sys.exit 会按 C 惯例对 256 取模回绕成无关退出码（-9 → 247），
        # 调用方无法识别。超时分支已在上方退出，此处 returncode 必为 int。
        sys.exit(128 + abs(returncode) if returncode < 0 else returncode)

    if not target_files:
        print("Error: No files specified. Use --all to run all tests.")
        sys.exit(1)

    # Build import graph
    print("Analyzing import chains...")
    import_graph = build_import_graph(str(tests_dir))
    if not import_graph:
        # 空图（tests/ 缺失或无测试文件）时提示可能分析失效，
        # 避免与「真无受影响测试」混淆后以 exit 0 静默收场。
        print(
            f"Warning: import graph is empty (no test files indexed from {tests_dir}); "
            "analysis may be broken.",
            file=sys.stderr,
        )

    # Find affected tests
    affected_tests = set()

    for target_file in target_files:
        # Convert to module path
        target_module = normalize_module_path(target_file, project_root)
        if target_module is None:
            # 归一失败（目标不在 project_root 下）：模块名不可信，告警并跳过
            # 导入链分析，不让单目标静默零命中后以「No tests affected」exit 0 收场。
            print(
                f"Warning: target {target_file!r} is not under project root "
                f"{project_root}; skipping import-chain analysis for it.",
                file=sys.stderr,
            )
            continue

        # Find tests through import analysis（--max-depth 透传：为 BFS 截断
        # 告警的调高深度指引提供可操作 CLI 入口，code-review item 10f9dbf1893c）
        tests = find_affected_tests(
            target_module, import_graph, str(tests_dir), max_depth=args.max_depth
        )
        if not tests:
            # 单目标零命中：增量选测可能漏掉该文件，告警提示（不改变退出码）。
            print(
                f"Warning: no indexed test imports {target_module} "
                f"(from {target_file!r}); incremental selection may have missed it.",
                file=sys.stderr,
            )
        affected_tests.update(tests)

    # Apply explicit mappings
    explicit_map = load_test_map(str(tests_dir))
    explicit_tests = apply_explicit_mappings(target_files, explicit_map, project_root)
    # Convert explicit test paths to module paths for consistency
    for test_path in explicit_tests:
        # 统一归一到正斜杠再判断前缀/切分：Windows 配置者按本机习惯写反斜杠
        # 值（或上游归一产物含 os.sep）时，"tests/" 前缀判断与 '/'→'.' 替换
        # 会整体失配，映射静默失效无告警（漏跑增量测试成虚假绿色）。
        test_path = test_path.replace(os.sep, "/")
        # Convert "tests/test_foo.py" to "tests.test_foo"
        if test_path.startswith("tests/"):
            # 先剥 .py 后缀再替换分隔符，避免串内 ".py" 片段被全量误删；
            # as_posix 保证 Windows 上 str(Path) 不回灌反斜杠进模块路径
            tail = Path(test_path[6:]).with_suffix("").as_posix()
            module_path = "tests." + tail.replace("/", ".")
            affected_tests.add(module_path)
        elif test_path.startswith("tests."):
            affected_tests.add(test_path)
        elif test_path:
            # 非 tests/、tests. 前缀的非空值（如误写成 unit/test_x.py 或绝对
            # 路径）在此既不生效也不告警，配置者会误以为映射已生效而漏测；
            # 空字符串值（docs/ → "" 表示无需测试）维持静默跳过的既有约定
            print(
                f"Warning: test_map.yaml explicit mapping value {test_path!r} is "
                "not under tests/ (nor a tests. module path); ignoring it.",
                file=sys.stderr,
            )

    # Convert module paths to file paths
    test_files = []
    for test_module in affected_tests:
        if test_module.startswith("tests."):
            # 图中非测试命名节点（conftest/helpers/__init__ 等中转模块）不转
            # 可执行文件——pytest 选中它们只会空跑或报错；选中项出口统一按
            # test_*.py / *_test.py 命名过滤（显式映射来的模块同样过此关）。
            if not _is_executable_test_module(test_module, str(tests_dir)):
                # conftest.py 身为目标是受支持的输入（self-inclusion 口径进入
                # 选中集），其作用域测试已由 find_affected_tests 的 conftest
                # 特判选中；此处静默跳过，避免对合法目标打出误导性告警
                # （code-review item 663020d62138）。
                if test_module.endswith(".conftest"):
                    continue
                # 包 __init__.py 身为目标同样是受支持的输入（self-inclusion
                # 口径进入选中集），其父包作用域测试已由 find_affected_tests
                # 的 match_target 父包回退特判选中；导入边末段 __init__ 恒不
                # 出现，走到这里的 .__init__ 项只可能是该特判放行的合法目标，
                # 比照 conftest 口径静默跳过（code-review item 6101522682d5）。
                if test_module.endswith(".__init__"):
                    continue
                # 显式映射值若写成目录形态（如 tests/sub/）或其他非测试命名
                # 模块，归一后在此被静默丢弃，配置者会误以为映射已生效而漏
                # 测；对齐同函数其余出口告警口径。
                print(
                    f"Warning: selected test {test_module!r} is not an "
                    "executable test module (expected test_*.py / *_test.py "
                    "naming); ignoring it.",
                    file=sys.stderr,
                )
                continue
            # 模块段的 '.' 既来自路径分隔符拼接（见 build_import_graph），也可能
            # 是文件名/目录名自带的点号；回转须还原 '/' 且保住点号名——否则嵌套
            # 测试目录（如 tests/fixtures/scheduling-showcase/tests/）的测试被
            # 折叠成不存在的单段路径而被静默丢弃，点号名文件（tests/test_v1.2.py）
            # 则被 with_suffix 截断改写成 test_v1/2.py 同样漏跑。
            test_file = _module_suffix_to_test_file(tests_dir, test_module[6:])
            if test_file is not None:
                test_files.append(str(test_file))
            else:
                # 选中项回转后无任何解释命中实际文件：告警避免静默漏测后给出虚假
                # 绿色结论。
                print(
                    f"Warning: selected test {test_module!r} maps to no existing "
                    f"file under {tests_dir}; it will not run.",
                    file=sys.stderr,
                )

    # Run tests
    returncode = run_tests(test_files, dry_run)
    # 负 rc = 被信号终止：与 --all 分支同口径归一 128+signum（code-review item
    # dca024958cc3），不再与普通测试失败同折叠 exit 1
    sys.exit(128 + abs(returncode) if returncode < 0 else returncode)


if __name__ == "__main__":
    main()
