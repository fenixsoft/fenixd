"""add-platform-abstraction-layer 6.1：PAL 守卫——业务代码 POSIX 面与平台判断面防漂移。

两组静态断言（AST 口径：调用/导入语法与字符串字面量；注释与 docstring 词面
天然不在 AST 里，不命中）：

- ① POSIX 面：core/（唯一豁免 ``core/platform/linux.py``）零 ``import fcntl``、
  ``from fcntl import``、``import pwd``、``os.killpg(``、``from os import
  killpg``、``os.setsid(``、``start_new_session=``、``prctl``、``/proc/``。
  ``/proc/`` 按裸字面量口径断言字符串常量（含 f-string 常量段、排除
  docstring）——任务书实测：存量 16 个命中文件中 6 个为单引号/f-string 形态，
  双引号前缀 grep 口径仅命中 10 个、会漏检回潮；裸 ``"/proc"``（无尾斜杠，
  ``os.listdir("/proc")`` 枚举形态，item 23c37faeb74e）同罪。systemd_hosting 两处渲染
  payload（unit 注释行 + environ 捕获失败错误文案，渲染逐字段一致是验收
  约束）按文件级豁免登记并双向钉计数防漂移。

- ② 平台判断面：core/（豁免整个 ``core/platform/``，``__init__.py`` 的
  sys.platform 单点分发为设计内唯一分支点）零 ``sys.platform`` /
  ``platform.system`` / ``os.name`` 属性访问（spec Requirement 1「业务代码
  零平台分支」场景的守卫执行面；平台判定唯一合法替身是 ``pal.IS_WINDOWS``）。
"""

import ast
import functools
import os
from pathlib import Path

CORE_DIR = Path(__file__).resolve().parent.parent / "core"

# ① 组整文件豁免（唯一）：pal Linux 后端本体——fcntl/pwd 导入、os.killpg/
# os.setsid 调用、start_new_session 关键字、prctl、procfs 路径常量的全库
# 唯一位点（数量面由 test_killpg_self_guard 的 _GUARD_MODULE_SITES 另行钉死）。
POSIX_EXEMPT_FILES = {"core/platform/linux.py"}

# ① 组 /proc/ 字符串面的文件级豁免（值＝该文件内命中 procfs 检测口径——
# 含 "/proc/" 子串或恰为裸 "/proc"——的非 docstring 字符串常量数量，
# 断言双向钉死：回潮或消失都判漂移）——systemd unit 注释行
# payload + environ 捕获失败错误文案，渲染逐字段一致是 SPEC 验收约束。
PROCFS_PAYLOAD_EXEMPT = {"core/systemd_hosting.py": 2}

# ① 组 start_new_session 关键字的位点级豁免（值＝该文件内 keyword 出现数，
# 断言双向钉死：回潮或消失都判漂移）——runner.py _run_agent spawn 位点是
# 测试缝 shadow 转发本身：start_new_session 键为主树 Popen 形态契约保留
# （test_harness_claude_snapshot golden 快照桩按主树键集逐位断言），实际经
# 模块级 _popen_via_pal 翻译为 pal.spawn_detached 单源 new_session——独立
# 进程组纪律仍收 pal，本豁免不构成 syscall 绕行通道。
START_NEW_SESSION_KEYWORD_EXEMPT = {"core/agent_runner/runner.py": 1}


def _iter_core_files():
    # 枚举走 os.walk（scandir）而非 Path.rglob：core/ 含 node_modules 大目录
    # 树，rglob 每次 ~0.9s 是 ① 组用例耗时残余大头，os.walk 同遍历面降至
    # ~0.55s。两者默认都不跟目录符号链接、产出同一文件集；排序统一由
    # sorted() 按全路径字符串完成，产出序逐位一致（实测 241 文件集与序
    # 全等）。守卫扫描面零变化。
    found = []
    for root, _dirs, names in os.walk(CORE_DIR):
        for name in names:
            if name.endswith(".py"):
                found.append(os.path.join(root, name))
    for path in sorted(map(Path, found)):
        yield path.relative_to(CORE_DIR.parent).as_posix(), path


@functools.lru_cache(maxsize=None)
def _parse_module(path):
    # 全量回归单用例 10s 硬门（pytest.ini timeout=10）：四个检测函数
    # （syntax/procfs/platform-branch/sns-hits）各自全量 walk 同一批 core/
    # 文件，无缓存时同一文件被 ast.parse 四遍（本机实测 ~6.6s，全量高负载
    # 下膨胀越门判超时失败）。守卫面是静态扫描（同一 pytest 进程内 core/
    # 源文件不变），进程级缓存安全：首个检测函数承担全部解析成本，后续
    # 零解析直用同一 AST 树（ast.walk 只读迭代）。
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _docstring_node_ids(tree):
    """模块/类/函数首语句 docstring 的 Constant 节点 id 集（/proc/ 面排除用）。"""
    ids = set()
    for node in ast.walk(tree):
        if isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            body = getattr(node, "body", [])
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                ids.add(id(body[0].value))
    return ids


def _module_aliases(tree):
    """{绑定名: 顶层模块名}——``import os`` → ``{"os": "os"}``、
    ``import os as o`` → ``{"o": "os"}``、``import os.path`` → ``{"os": "os"}``。
    属性访问基座经此映射还原真身，封 ``import os as o; o.killpg(...)`` 与
    ``import sys as s; s.platform`` 别名逃逸。"""
    aliases = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                aliases[a.asname or a.name.split(".")[0]] = a.name.split(".")[0]
    return aliases


# ① 组原始源码 token 子串超集预筛（intrinsic 提速，判定口径零变化）：
# ① 组每个检测的命中都必然以这些 ASCII 子串之一出现在源文本里——import
# 词面与 from os import 形态的导入名（fcntl/pwd/killpg/setsid 本名，别名
# 形态 ``import fcntl as f`` / ``import os as o; o.killpg()`` 仍含本名）、
# start_new_session 关键字、prctl Attribute/Name 词、"/proc" 字符串常量
# （含 f-string 常量段）。源文本不含任一 token 的文件不可能有任何 ① 组
# 命中，整体跳过 ast.parse+walk——零漏检：只有 AST 能排除的 docstring
# 命中也必然含 "/proc" 子串，仍会进 AST 精查，预筛只丢「确认无罪」的
# 文件。实测 core/ 241 个文件仅 36 个含任一 token（全量 parse ~2.0s →
# ~0.19s），是 ① 组用例耗时的主要杠杆。token 取 "/proc"（裸字面量口径）
# 而非 "/proc/"：裸 "/proc"（无尾斜杠）是 "/proc/" 前缀形态的超集，两类
# 检测面都被同一预筛覆盖。
_POSIX_PRESCREEN_TOKENS = (
    "fcntl", "pwd", "killpg", "setsid", "start_new_session", "prctl", "/proc",
)


@functools.lru_cache(maxsize=None)
def _scan_posix_face():
    """① 组扫描：一次 parse+walk 产出 syntax/sns_hits/procfs 三类命中。

    pytest.ini 单用例 10s 硬门（timeout=10）：原始实现四个检测函数各自
    全量 parse+walk 同一批 core/ 文件（本机实测 ~6.6s），全量回归高负载
    下膨胀越门判超时失败（run5/6/7 三连实锤）。守卫面是静态扫描（同一
    pytest 进程内 core/ 源文件不变），进程级缓存安全；各检测函数改薄壳
    消费本结果集，断言语义零变化。在缓存之上叠加两道 intrinsic 提速
    （违例清单内容与判定口径零变化）：② 组拆到 _scan_branch_face 单独
    缓存（本函数不再为只消费 ① 组数据的用例附带 ② 组 walk，同一份
    parse 经 _parse_module 缓存跨组复用）；叠加 _POSIX_PRESCREEN_TOKENS
    源码 token 超集预筛跳过不可能命中的文件。
    """
    syntax = []        # ① 组语法词面（fcntl/pwd 导入、killpg/setsid、prctl）
    sns_hits = []      # ① 组 start_new_session 关键字位点（豁免钉计数数据源）
    procfs = {}        # ① 组非 docstring procfs 字符串常量 {rel: [(lineno, repr)]}
    for rel, path in _iter_core_files():
        if rel in POSIX_EXEMPT_FILES:                         # ① 组整文件豁免
            continue
        source = path.read_text(encoding="utf-8")
        if not any(token in source for token in _POSIX_PRESCREEN_TOKENS):
            continue
        tree = _parse_module(path)
        aliases = _module_aliases(tree)
        ds = _docstring_node_ids(tree)
        for node in ast.walk(tree):
            lineno = getattr(node, "lineno", 0)
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] in ("fcntl", "pwd"):
                        syntax.append(f"{rel}:{lineno}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                names = ", ".join(a.name for a in node.names)
                if mod.split(".")[0] in ("fcntl", "pwd"):
                    syntax.append(f"{rel}:{lineno}: from {mod} import {names}")
                elif mod == "os" and any(
                    a.name in ("killpg", "setsid") for a in node.names
                ):
                    syntax.append(f"{rel}:{lineno}: from os import {names}")
            elif isinstance(node, ast.Call):
                func = node.func
                if (
                    isinstance(func, ast.Attribute)
                    and isinstance(func.value, ast.Name)
                    and aliases.get(func.value.id, func.value.id) == "os"
                    and func.attr in ("killpg", "setsid")
                ):
                    syntax.append(
                        f"{rel}:{lineno}: {func.value.id}.{func.attr}() 直调"
                    )
                for kw in node.keywords:
                    if kw.arg == "start_new_session":
                        sns_hits.append((rel, lineno))
            elif isinstance(node, ast.Attribute) and node.attr == "prctl":
                syntax.append(f"{rel}:{lineno}: prctl 属性访问")
            elif isinstance(node, ast.Name) and node.id == "prctl":
                syntax.append(f"{rel}:{lineno}: prctl 名字引用")
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in ds
                # 裸 "/proc"（无尾斜杠，os.listdir("/proc") 枚举形态）与
                # 前缀形态同罪（item 23c37faeb74e：仅 "/proc/" 子串口径对
                # 此漏检）；恰等判定不误伤 "/proc_utils" 类路径串。
                and ("/proc/" in node.value or node.value == "/proc")
            ):
                procfs.setdefault(rel, []).append((lineno, node.value[:60]))
    return {"syntax": syntax, "sns_hits": sns_hits, "procfs": procfs}


@functools.lru_cache(maxsize=None)
def _scan_branch_face():
    """② 组扫描：core/platform/ 外 sys.platform/platform.system/os.name
    属性访问与 from-import 直引名（判定逻辑与拆分前逐位一致；parse 走
    _parse_module 共享缓存，与 ① 组复用同一份 AST）。"""
    branch = []        # ② 组平台判断面（sys.platform/platform.system/os.name）
    for rel, path in _iter_core_files():
        if rel.startswith("core/platform/"):                  # ② 组目录豁免
            continue
        tree = _parse_module(path)
        aliases = _module_aliases(tree)
        for node in ast.walk(tree):
            lineno = getattr(node, "lineno", 0)
            if isinstance(node, ast.ImportFrom):
                mod = (node.module or "").split(".")[0]
                for a in node.names:
                    if (mod, a.name) in _BRANCH_JUDGED:
                        branch.append(
                            f"{rel}:{lineno}: from {mod} import {a.name}"
                        )
            elif isinstance(node, ast.Attribute) and isinstance(
                    node.value, ast.Name):
                base = aliases.get(node.value.id, node.value.id)
                if (base, node.attr) in _BRANCH_JUDGED:
                    branch.append(
                        f"{rel}:{lineno}: {base}.{node.attr} 平台判断"
                    )
    return {"branch": branch}


_BRANCH_JUDGED = {("sys", "platform"), ("platform", "system"), ("os", "name")}
_BRANCH_DIRECT_IMPORTS = _BRANCH_JUDGED


def _start_new_session_keyword_hits():
    """① 组 start_new_session 关键字出现位点（豁免钉计数的数据源）。"""
    return _scan_posix_face()["sns_hits"]


def _posix_syntax_violations():
    """① 组语法词面：fcntl/pwd 导入、killpg/setsid 调用与 from os import、
    start_new_session 关键字、prctl 引用（Attribute/Name 两形态）。"""
    violations = list(_scan_posix_face()["syntax"])
    # start_new_session 关键字经位点级豁免钉计数过滤（计数不匹配即报——
    # runner.py shadow 转发缝之外回潮任何一处都不可静默）。
    sns_hits = _start_new_session_keyword_hits()
    sns_counts = {}
    for rel, _ in sns_hits:
        sns_counts[rel] = sns_counts.get(rel, 0) + 1
    for rel, lineno in sns_hits:
        if sns_counts[rel] != START_NEW_SESSION_KEYWORD_EXEMPT.get(rel):
            violations.append(f"{rel}:{lineno}: start_new_session= 关键字")
    return violations


def _procfs_string_hits():
    """全 core/ 非 docstring 的 procfs 字符串常量：{rel: [(lineno, repr)]}。

    ast.walk 覆盖 f-string（JoinedStr）内的 Constant 常量段——单引号/f-string
    形态的回潮同罪（双引号前缀 grep 口径漏检面的补齐）；裸 "/proc"（无尾
    斜杠，os.listdir("/proc") 枚举形态）恰等命中同罪（item 23c37faeb74e）。
    """
    return _scan_posix_face()["procfs"]


def _platform_branch_violations():
    """② 组：core/platform/ 外零 sys.platform / platform.system / os.name
    属性访问（基座经 import 别名映射还原真身封 ``import sys as s`` 逃逸；
    裸 Name 基座才计数——``foo.platform.system`` 链式不误伤）+ from-import
    直引名禁面（``from sys import platform`` 后裸 Name 使用 AST 不可判，
    禁导入词面本身）。"""
    return _scan_branch_face()["branch"]


class TestPosixFaceBusinessClean:
    def test_no_posix_syntax_faces_outside_pal_linux(self):
        """fcntl/pwd 导入、killpg/setsid 直调（含 from os import 形态）、
        start_new_session 关键字、prctl 引用在 core/（唯一豁免 linux.py 外）
        零存在——回潮即违「平台 syscall 单点」架构约束。start_new_session
        经位点级豁免（runner.py shadow 转发缝的 Popen 形态契约保留），计数
        双向钉死：回潮或消失都须人工核对同步。"""
        drifted = {}
        violations = []
        collect_error = None
        try:
            drifted = {
                rel: sum(1 for r, _ in _start_new_session_keyword_hits()
                         if r == rel)
                for rel in START_NEW_SESSION_KEYWORD_EXEMPT
            }
            violations = _posix_syntax_violations()
        except Exception:  # noqa: BLE001 —— 取证：异常形态失败也须留详情
            import traceback
            collect_error = traceback.format_exc()
        if collect_error or violations or drifted != START_NEW_SESSION_KEYWORD_EXEMPT:
            # 失败取证落点：全量回归（bin/run_full_suite.py）的 pytest 详情
            # 随输出临时文件消失，断言消息之外这里留下唯一可读的违禁清单
            # （.history 在 .gitignore 内，绿跑零副作用）。
            import json as _json
            _dump = Path(__file__).resolve().parent.parent / ".history" / "guard-posix-failure.json"
            _dump.parent.mkdir(parents=True, exist_ok=True)
            _dump.write_text(_json.dumps({
                "drifted": drifted, "violations": violations,
                "collect_error": collect_error,
            }, ensure_ascii=False, indent=2), encoding="utf-8")
        assert collect_error is None, f"守卫收集异常：\n{collect_error}"
        assert drifted == START_NEW_SESSION_KEYWORD_EXEMPT, (
            f"start_new_session 豁免计数漂移（回潮或消失都须人工核对同步）："
            f"{drifted} != {START_NEW_SESSION_KEYWORD_EXEMPT}"
        )
        assert not violations, (
            "core/ 出现 POSIX 专属词面（须收敛到 core.platform.linux / pal）：\n"
            + "\n".join(violations)
        )

    def test_procfs_string_constants_zero_with_pinned_exempt(self):
        """procfs 字符串常量零回潮（含 "/proc/" 子串或恰为裸 "/proc" 字面
        量）；豁免文件计数双向钉死（漂移即人工核对）。"""
        hits = _procfs_string_hits()
        drifted = {
            rel: len(hits.get(rel, [])) for rel in PROCFS_PAYLOAD_EXEMPT
        }
        assert drifted == PROCFS_PAYLOAD_EXEMPT, (
            f"procfs payload 豁免计数漂移（回潮或消失都须人工核对同步）：{drifted} "
            f"!= {PROCFS_PAYLOAD_EXEMPT}"
        )
        violations = [
            f"{rel}:{lineno}: {snippet!r}"
            for rel, found in hits.items()
            if rel not in PROCFS_PAYLOAD_EXEMPT
            for lineno, snippet in found
        ]
        assert not violations, (
            "core/ 出现 \"/proc/\" 子串或裸 \"/proc\" 字符串常量（须改走 "
            "pal B 组原语 / "
            "PROCFS_ROOT 常量化；渲染 payload 须登记 PROCFS_PAYLOAD_EXEMPT）：\n"
            + "\n".join(violations)
        )


class TestPlatformBranchFaceBusinessClean:
    def test_no_platform_judgments_outside_pal(self):
        """core/（豁免整个 core/platform/）零 sys.platform / platform.system /
        os.name 属性访问——平台判定唯一合法替身 pal.IS_WINDOWS（4.3 已清零，
        本断言防回潮）。"""
        violations = _platform_branch_violations()
        assert not violations, (
            "core/ 业务代码出现平台判断（须改 pal.IS_WINDOWS；core/platform/ "
            "__init__.py 单点分发是设计内唯一分支点）：\n" + "\n".join(violations)
        )
