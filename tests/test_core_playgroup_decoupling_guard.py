"""tests/test_core_playgroup_decoupling_guard.py — playgroup 解耦守卫（D5）。

硬约束（add-playgroup-integration design D5 / specs/playgroup-panel「解耦边界」）：
fenix 核心车道（daemon、派发、验证、实现）对 playgroup 集成模块
（core/dashboard/data/playgroup.py、core/dashboard/routes/playgroup_routes.py）
零 import、零子进程依赖；playgroup 缺席的机器上核心测试全绿。

守卫内容：
1. import 扫描：core/ 全模块树内，含 ``playgroup`` 的 import 语句只允许出现
   在集成面家族（数据模块本体 / 路由模块 / server.py 注册接触点）——
   违规即失败并指出文件与行；
2. 子进程依赖扫描：core/ 树内（家族之外）不得出现 ``-m playgroup`` 形态的
   CLI 调用字面量（防绕过 import 走 subprocess 消费）；
3. 缺席环境抽样：以空 HOME（无 ``~/.fenix-playgroup``）跑核心测试抽样
   子进程，断言全绿——缺席语义不产生任何核心车道失败。
"""
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

# 集成面家族白名单（唯一允许引用 playgroup 的 core/ 文件）：
# - data/playgroup.py：模块本体
# - routes/playgroup_routes.py：路由层（消费数据模块）
# - server.py：mixin 挂载级接触（design D5「仅路由注册级接触」）
# - integration_verify.py：集成验证车道本体（add-integration-verify D7——
#   新车道对 playgroup CLI 的消费单点收编入白名单；核心车道对其余 playgroup
#   集成模块仍零感知，扩展由 tests/test_integration_verify.py 同款守卫镜像固化）
_INTEGRATION_FAMILY = {
    "core/dashboard/data/playgroup.py",
    "core/dashboard/routes/playgroup_routes.py",
    "core/dashboard/server.py",
    "core/integration_verify.py",
}

# import 语句行（含 playgroup 字样）——注释/文档字符串不以 from/import 起首，
# 不会被误伤
_IMPORT_LINE = re.compile(r"^\s*(?:from\s+[\w.]+\s+)?(?:import|from)\s", re.M)
# ``-m playgroup`` CLI 子进程字面量（data/playgroup.py 的 describe 封装是唯一合法点）
_CLI_LITERAL = "-m playgroup"


def _core_py_files():
    core_dir = REPO_ROOT / "core"
    return sorted(p for p in core_dir.rglob("*.py") if p.is_file())


def _scan_violations():
    """返回 (违规文件相对路径, 行号, 行文) 列表；家族白名单外命中即违规。"""
    violations = []
    for p in _core_py_files():
        rel = p.relative_to(REPO_ROOT).as_posix()
        if rel in _INTEGRATION_FAMILY:
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except OSError:
            continue
        for i, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if not _IMPORT_LINE.match(stripped):
                continue
            if re.search(r"\bplaygroup\b", stripped):
                violations.append((rel, i, stripped))
        if _CLI_LITERAL in text:
            violations.append((rel, 0, f"<contains {_CLI_LITERAL!r}>"))
    return violations


class TestPlaygroupDecouplingGuard:
    def test_no_playgroup_import_outside_integration_family(self):
        """核心车道零反向依赖：家族外任何 core/ 文件不得 import playgroup
        集成模块，也不得以 -m playgroup 子进程消费（D5 守卫）。"""
        violations = _scan_violations()
        assert not violations, (
            "playgroup 解耦边界被侵蚀：core/ 集成面家族之外出现 playgroup "
            "import 或 CLI 子进程字面量（核心车道对 playgroup 零感知，"
            "见 specs/playgroup-panel「解耦边界」）: " + repr(violations)
        )

    def test_integration_family_files_exist(self):
        """白名单文件在位（守卫自身不因家族文件缺失而空转——集成面被移除时
        本用例失败，提示同步收敛守卫白名单）。"""
        for rel in _INTEGRATION_FAMILY:
            assert (REPO_ROOT / rel).is_file(), f"集成面家族文件缺失: {rel}"

    def test_core_sample_green_without_playgroup(self, tmp_path):
        """playgroup 缺席环境（空 HOME，无 ~/.fenix-playgroup）下核心测试
        抽样全绿——缺席语义不产生核心车道失败（specs/playgroup-panel
        「核心测试在 playgroup 缺席机器全绿」）。

        抽样选 HOME 无关、快速、且覆盖 dashboard 服务器装配链的文件：
        help 注册守卫（import server 全链）+ playgroup 契约套件自身 +
        help API（DashboardHTTPServer 实装配）。
        """
        fake_home = tmp_path / "home"
        fake_home.mkdir()
        # 缺席前提自证：空 HOME 下探测面必然未命中
        assert not (fake_home / ".fenix-playgroup").exists()
        sample = [
            "tests/test_help_doc_registry.py",
            "tests/test_dashboard_playgroup.py",
            "tests/test_dashboard_help_api.py",
        ]
        for rel in sample:
            assert (REPO_ROOT / rel).is_file(), f"抽样文件缺失: {rel}"
        env = {**os.environ, "HOME": str(fake_home)}
        cmd = [
            sys.executable, "-m", "pytest", "-q",
            "-p", "no:cacheprovider",
            f"--basetemp={tmp_path / 'basetemp'}",
            *sample,
        ]
        try:
            proc = subprocess.run(
                cmd, cwd=str(REPO_ROOT), env=env, timeout=600,
                capture_output=True, text=True,
            )
        except subprocess.TimeoutExpired as exc:
            pytest.fail(f"缺席环境抽样超时（600s）: {exc.stdout[-2000:] if exc.stdout else ''}")
        assert proc.returncode == 0, (
            "playgroup 缺席环境下核心测试抽样出现失败（缺席语义必须全绿）:\n"
            + (proc.stdout or "")[-4000:]
        )
