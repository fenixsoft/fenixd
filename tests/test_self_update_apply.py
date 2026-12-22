"""tests/test_self_update_apply.py — add-auto-update 任务 2.8

core/self_update_apply.py 应用编排测试：
- staging 完整性断言（package.sh 清单缺项拦截）；
- 三段式换装状态机推进与失败回滚（stop/start/rename 全部注入 fake）；
- 在飞 run 预检拒绝（活跃 run 记录判读）与 apply.lock 互斥；
- 幂等恢复（残留 staging / 根缺失 .old 场景）与代际清理；
- 插件重注册（dsh CLI 调用注入，desktop 排除、非 fenix 插件不碰、
  框架根内 link 检出跳过）；
- CLI 三子命令退出码（bin/fenix_update.py）。

全程临时目录沙箱：框架根/插件目录/profiles/update 状态目录全部落
tmp_path，不触真实框架根与真实 ~/.dsh；网络交互经 http_get /
download_impl 注入缝全 mock。
"""

import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import time
import zipfile
from pathlib import Path

import pytest

from core.self_update import (
    APPLY_PHASE_FAILED,
    APPLY_PHASE_QUEUED,
    APPLY_PHASE_RUNNING,
    APPLY_PHASE_SUCCESS,
    UpdateConfig,
    read_status,
)
from datetime import timedelta
from core.self_update_apply import (
    INTEGRITY_REQUIRED,
    ApplyContext,
    ApplyError,
    assert_integrity,
    extract_to_staging,
    find_inflight_runs,
    recover_interrupted,
    rollback_swap,
    run_apply_orchestration,
    rebind_desktop_profile,
    spawn_apply,
    update_plugins,
    verify_plugin_exports,
)

FW_REPO = "fenixsoft/fenix-harness"
PLUGINS_REPO = "fenixsoft/dsh-plugins"

# 供 CLI 直测的模块（bin/fenix_update.py 非包内模块，经 sys.path 导入）
BIN_DIR = Path(__file__).resolve().parents[1] / "bin"


# ── 夹具构造助手 ──────────────────────────────────────────────────────


def make_artifact_tree(root: Path, version: str) -> Path:
    """按完整性清单构造一个最小制品形态框架根。"""
    root.mkdir(parents=True, exist_ok=True)
    (root / "VERSION").write_text(version, encoding="utf-8")
    required_files = [p for p in INTEGRITY_REQUIRED if p != "VERSION"]
    dirs = {str(Path(p).parent) for p in required_files}
    for d in dirs:
        (root / d).mkdir(parents=True, exist_ok=True)
    for p in required_files:
        (root / p).write_text(f"stub:{p}\n", encoding="utf-8")
    return root


def make_tarball(content_root: Path, top_dir: str, dest: Path) -> Path:
    """把 content_root 打包为带顶层目录的 tar.gz（模拟 GitHub release 制品）。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(dest, "w:gz") as tf:
        for p in sorted(content_root.rglob("*")):
            arcname = str(Path(top_dir) / p.relative_to(content_root))
            tf.add(str(p), arcname=arcname)
    return dest


def make_zip(content_root: Path, top_dir: str, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w") as zf:
        for p in sorted(content_root.rglob("*")):
            if p.is_file():
                zf.write(str(p), str(Path(top_dir) / p.relative_to(content_root)))
    return dest


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


def sha256sum_two_lines(tar: Path, zzip: Path) -> bytes:
    return (f"{sha256_file(tar)}  {tar.name}\n"
            f"{sha256_file(zzip)}  {zzip.name}\n").encode("utf-8")


class FakeRelease:
    """fetch_latest_release 注入替身（duck-typing ReleaseInfo）。"""

    def __init__(self, repo, tag_name, assets):
        self.repo = repo
        self.tag_name = tag_name
        self.assets = assets


@pytest.fixture()
def sandbox(tmp_path):
    """编排沙箱：旧制品框架根 v0.1.7 + 隔离 update 状态目录 + 空 profiles。"""
    root = tmp_path / "fenix-harness"
    make_artifact_tree(root, "v0.1.7")
    update_dir = tmp_path / "update-state"
    update_dir.mkdir()
    profiles_dir = tmp_path / ".dsh" / "profiles"
    profiles_dir.mkdir(parents=True)
    return {"tmp": tmp_path, "root": root, "update_dir": update_dir,
            "profiles_dir": profiles_dir}


def make_ctx(sb, **overrides) -> ApplyContext:
    """构造全注入的 ApplyContext（不触真实网络 / systemd / ~/.dsh）。"""
    defaults = dict(
        framework_root=sb["root"],
        source="test",
        update_dir=sb["update_dir"],
        profiles_dir=sb["profiles_dir"],
        config=UpdateConfig(),
        http_get=fake_http_factory(),
        download_impl=lambda url, dest: (_ for _ in ()).throw(
            AssertionError(f"unexpected download: {url}")),
        project_roots_fn=lambda: [sb["root"]],
        injected_daemon_roots=[],
        injected_dashboard=False,
    )
    defaults.update(overrides)
    return ApplyContext(**defaults)


def fake_http_factory(framework_tar=None, framework_zip=None,
                      plugins_zip=None, responses=None):
    """http_get 注入缝：API 查询与 sha256 资产全部 canned。

    - releases/latest 两个仓库各返回 canned release JSON（含资产名）；
    - `<pkg>.sha256` 资产按包级双行形态返回（package.sh 实际产物形态）。
    """
    calls = []

    def http_get(url, headers=None, timeout_s=30.0):
        calls.append(url)
        if responses and url in responses:
            return responses[url]
        if "/releases/latest" in url:
            repo = "fenixsoft/fenix-harness" if "fenix-harness/releases" in url else PLUGINS_REPO
            if repo == FW_REPO:
                assets = [Path(n).name for n in (framework_tar, framework_zip) if n]
                assets.append("fenix-harness-v0.1.8.sha256")  # package.sh 包级双行校验文件
                body = {"tag_name": "v0.1.8", "assets": [
                    {"name": n, "browser_download_url":
                     f"https://github.com/{repo}/releases/download/v0.1.8/{n}"}
                    for n in assets]}
            else:
                assets = [Path(n).name for n in (plugins_zip,) if n]
                assets.append("dsh-plugins-v0.1.3.sha256")
                body = {"tag_name": "v0.1.3", "assets": [
                    {"name": n, "browser_download_url":
                     f"https://github.com/{repo}/releases/download/v0.1.3/{n}"}
                    for n in assets]}
            return 200, json.dumps(body).encode("utf-8")
        if url.endswith(".sha256"):
            if "dsh-plugins" in url:
                return 200, (
                    f"{sha256_file(plugins_zip)}  {Path(plugins_zip).name}\n").encode()
            return 200, sha256sum_two_lines(framework_tar, framework_zip)
        raise AssertionError(f"unexpected HTTP GET: {url}")

    http_get.calls = calls
    return http_get


# ── 2.2 staging 完整性断言 / 解压 ─────────────────────────────────────


class TestIntegrity:
    def test_complete_tree_passes(self, tmp_path):
        root = make_artifact_tree(tmp_path / "content", "v0.1.8")
        assert_integrity(root)

    def test_missing_file_rejected(self, tmp_path):
        root = make_artifact_tree(tmp_path / "content", "v0.1.8")
        (root / "schemas" / "spec-driven" / "schema.yaml").unlink()
        with pytest.raises(ApplyError) as ei:
            assert_integrity(root)
        assert "schema.yaml" in str(ei.value)
        assert ei.value.stage == "staging"

    def test_unsafe_archive_members_rejected(self, tmp_path):
        root = make_artifact_tree(tmp_path / "content", "v0.1.8")
        dest = tmp_path / "evil.tar.gz"
        with tarfile.open(dest, "w:gz") as tf:
            info = tarfile.TarInfo(name="../escape.txt")
            info.size = 3
            tf.addfile(info, io.BytesIO(b"bad"))
        with pytest.raises(ApplyError):
            extract_to_staging(dest, tmp_path / "staging")

    def test_tar_extract_single_content_root(self, tmp_path):
        root = make_artifact_tree(tmp_path / "content", "v0.1.8")
        dest = make_tarball(root, "fenix-harness-v0.1.8", tmp_path / "pkg.tar.gz")
        content = extract_to_staging(dest, tmp_path / "staging")
        assert content.name == "fenix-harness-v0.1.8"
        assert (content / "VERSION").read_text(encoding="utf-8").strip() == "v0.1.8"


# ── 下载重试与阶段归位（2026-11-28 实证：读停滞超时裸上穿记 unexpected）


class _FakeResp:
    """urlopen 返回的极小上下文管理器（供 _download_file 流式读取）。"""

    def __init__(self, payload: bytes):
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, size=-1):
        if not self._payload:
            return b""
        chunk, self._payload = self._payload[:size], self._payload[size:]
        return chunk


class _StubOpener:
    """opener.open 注入桩：按序产出结果（异常实例或 bytes payload）。

    add-update-proxy 后下载路径经 ``core.self_update._build_opener(proxy).open``
    （design D1 单源），原 ``urllib.request.urlopen`` 补丁点迁移为本桩。
    """

    def __init__(self, outcomes, calls=None):
        self._outcomes = outcomes
        self._calls = calls if calls is not None else {"n": 0}

    def open(self, req, timeout=None):
        idx = min(self._calls["n"], len(self._outcomes) - 1)
        outcome = self._outcomes[idx]
        self._calls["n"] += 1
        if isinstance(outcome, Exception):
            raise outcome
        if isinstance(outcome, bytes):
            return _FakeResp(outcome)
        return outcome


class TestDownloadRetry:
    """真实下载路径（无 download_impl 注入）的失败收口与重试行为。"""

    def _patch_urlopen(self, monkeypatch, outcomes):
        """按序注入 opener.open 结果（异常实例或 bytes payload）；记录调用数。

        补丁点=引擎 opener 构造单源 ``core.self_update._build_opener``
        （add-update-proxy：四个网络出口统一经它取 opener，裸 urlopen
        补丁不再命中下载路径）。
        """
        calls = {"n": 0}

        def fake_build_opener(proxy=""):
            return _StubOpener(outcomes, calls)

        import core.self_update as self_update_mod
        monkeypatch.setattr(self_update_mod, "_build_opener", fake_build_opener)
        monkeypatch.setattr(time, "sleep", lambda s: None)
        return calls

    def test_retry_recovers_after_stalled_reads(self, tmp_path, monkeypatch):
        import socket
        import urllib.error

        dest = tmp_path / "dl" / "asset.tar.gz"
        calls = self._patch_urlopen(monkeypatch, [
            socket.timeout("The read operation timed out"),
            urllib.error.URLError("Connection reset by peer"),
            b"payload-ok",
        ])
        from core.self_update_apply import _download_file
        out = _download_file("https://github.com/x/y/releases/download/v/a.gz", dest)
        assert out.read_bytes() == b"payload-ok"
        assert calls["n"] == 3

    def test_exhausted_retries_raise_download_stage(self, tmp_path, monkeypatch):
        import socket

        dest = tmp_path / "dl" / "asset.tar.gz"
        self._patch_urlopen(monkeypatch, [
            socket.timeout("The read operation timed out"),
        ])
        from core.self_update_apply import _download_file
        with pytest.raises(ApplyError) as ei:
            _download_file("https://github.com/x/y/releases/download/v/a.gz", dest)
        assert ei.value.stage == "download"
        assert "重试" in str(ei.value)
        assert "update.mirror" in str(ei.value)
        # 半截产物已清理
        assert not dest.exists()

    def test_sha256_fetch_network_error_lands_verify_stage(
            self, tmp_path, monkeypatch):
        """download_and_verify 内 sha256 资产网络裸异常归位 verify 阶段。"""
        from core.self_update import ReleaseInfo
        from core.self_update_apply import download_and_verify

        release = ReleaseInfo(
            repo="fenixsoft/fenix-harness", tag_name="v0.1.8",
            assets={"a.tar.gz": "https://github.com/o/r/releases/download/v0.1.8/a.tar.gz"},
        )

        def exploding_get(url, headers=None, timeout_s=30.0):
            raise OSError("boom")

        with pytest.raises(ApplyError) as ei:
            download_and_verify(
                release, "a.tar.gz", tmp_path,
                download_impl=lambda url, dest: dest.write_bytes(b"data"),
                http_get=exploding_get,
            )
        assert ei.value.stage == "verify"


# ── 2.3 在飞 run 预检 / apply.lock 互斥 / spawn ───────────────────────


class TestInflightRuns:
    def test_fresh_run_record_is_inflight(self, tmp_path):
        proot = tmp_path / "proj"
        runs = proot / ".fenix" / "runs"
        runs.mkdir(parents=True)
        (runs / "run-a.jsonl").write_text('{"type":"init"}', encoding="utf-8")
        inflight = find_inflight_runs([proot])
        assert len(inflight) == 1
        assert inflight[0]["run"].name == "run-a.jsonl"

    def test_stale_run_record_not_inflight(self, tmp_path):
        proot = tmp_path / "proj"
        runs = proot / ".fenix" / "runs"
        runs.mkdir(parents=True)
        f = runs / "run-crash.jsonl"
        f.write_text("{}", encoding="utf-8")
        old = time.time() - 7 * 3600  # 超 6h 空闲 = 崩溃残留
        os.utime(f, (old, old))
        assert find_inflight_runs([proot]) == []

    def test_archived_runs_ignored(self, tmp_path):
        proot = tmp_path / "proj"
        arc = proot / ".fenix" / "runs" / "archive"
        arc.mkdir(parents=True)
        (arc / "done.jsonl").write_text("{}", encoding="utf-8")
        assert find_inflight_runs([proot]) == []

    def test_apply_rejected_with_inflight(self, sandbox):
        runs = sandbox["root"] / ".fenix" / "runs"
        runs.mkdir(parents=True)
        (runs / "active.jsonl").write_text("{}", encoding="utf-8")
        ctx = make_ctx(sandbox)
        from core.self_update_apply import apply_framework

        with pytest.raises(ApplyError) as ei:
            apply_framework(ctx)
        assert ei.value.stage == "preflight"
        assert "在飞" in str(ei.value)


class TestApplyLockAndSpawn:
    def test_orchestration_exits_when_lock_held(self, sandbox):
        from core.self_update import UpdateLock
        from core.self_update import APPLY_LOCK_STALE_S

        lock = UpdateLock(sandbox["update_dir"] / "apply.lock",
                          stale_s=APPLY_LOCK_STALE_S)
        assert lock.acquire() is True
        ctx = make_ctx(sandbox)
        result = run_apply_orchestration(ctx)
        assert result["status"] == "failed"
        assert "apply.lock 被占" in result["error"]
        # 锁被占属「本次未起跑」而非编排失败（code-review item 5e32402f623d）：
        # 共享 status.apply 段属在飞编排，本分支 MUST NOT 整段覆写 FAILED
        st = read_status(sandbox["update_dir"] / "status.json") or {}
        assert not (st.get("apply") or {}).get("phase")
        lock.release()

    def test_spawn_conflict_on_running_phase(self, sandbox):
        from core.self_update import mark_apply_phase

        mark_apply_phase(APPLY_PHASE_RUNNING, {"trigger": "other"},
                         status_path=sandbox["update_dir"] / "status.json")
        result = spawn_apply(framework_root=sandbox["root"],
                             status_path=sandbox["update_dir"] / "status.json",
                             apply_lock_path=sandbox["update_dir"] / "apply.lock")
        assert result["ok"] is False
        assert result["conflict"] is True

    def test_spawn_waives_stale_running_phase(self, sandbox, monkeypatch):
        # running 孤儿豁免（2026-11-28 客户端实证：编排被硬杀未收尾，
        # status 永久停留 running 楔死更新通道）——超龄放行重触发
        import core.self_update_apply as sua
        from core.self_update import APPLY_LOCK_STALE_S, mark_apply_phase
        from core.timelib import now_utc, to_storage

        old = to_storage(now_utc() - timedelta(seconds=APPLY_LOCK_STALE_S + 60))
        mark_apply_phase(APPLY_PHASE_RUNNING,
                         {"trigger": "other", "started_at": old},
                         status_path=sandbox["update_dir"] / "status.json")

        class FakeProc:
            pid = 424242

        monkeypatch.setattr(sua.pal, "spawn_detached",
                            lambda cmd, cwd=None, env=None, **kw: FakeProc())
        result = spawn_apply(framework_root=sandbox["root"], source="test",
                             status_path=sandbox["update_dir"] / "status.json",
                             apply_lock_path=sandbox["update_dir"] / "apply.lock")
        assert result["ok"] is True
        st = read_status(sandbox["update_dir"] / "status.json")
        assert st["apply"]["phase"] == APPLY_PHASE_QUEUED

    def test_running_orphaned_timestamp_semantics(self):
        from core.self_update import APPLY_LOCK_STALE_S
        from core.self_update_apply import apply_running_orphaned
        from core.timelib import now_utc, to_storage

        # 时间缺失/不可解析 → 宁拒不误清
        assert apply_running_orphaned({"phase": "running"}) is False
        assert apply_running_orphaned({}) is False
        fresh = to_storage(now_utc() - timedelta(minutes=5))
        old = to_storage(now_utc() - timedelta(seconds=APPLY_LOCK_STALE_S + 60))
        assert apply_running_orphaned({"started_at": fresh}) is False
        assert apply_running_orphaned({"started_at": old}) is True
        # stages[-1].ts 晚于 started_at → 按较新者判存活（下载中段不误杀）
        assert apply_running_orphaned({
            "started_at": old,
            "stages": [{"stage": "download", "ok": True, "ts": fresh}],
        }) is False

    def test_spawn_conflict_on_lock(self, sandbox):
        from core.self_update import UpdateLock, APPLY_LOCK_STALE_S

        lock = UpdateLock(sandbox["update_dir"] / "apply.lock",
                          stale_s=APPLY_LOCK_STALE_S)
        assert lock.acquire() is True
        result = spawn_apply(framework_root=sandbox["root"],
                             status_path=sandbox["update_dir"] / "status.json",
                             apply_lock_path=sandbox["update_dir"] / "apply.lock")
        assert result["conflict"] is True
        lock.release()

    def test_spawn_marks_queued_and_detaches(self, sandbox, monkeypatch):
        import core.self_update_apply as sua

        spawned = []

        class FakeProc:
            pid = 424242

        def fake_spawn(cmd, cwd=None, env=None, **kw):
            spawned.append({"cmd": cmd, "cwd": cwd, "env": env})
            return FakeProc()

        monkeypatch.setattr(sua.pal, "spawn_detached", fake_spawn)
        result = spawn_apply(framework_root=sandbox["root"], source="test",
                             status_path=sandbox["update_dir"] / "status.json",
                             apply_lock_path=sandbox["update_dir"] / "apply.lock")
        assert result["ok"] is True
        assert result["pid"] == 424242
        assert spawned[0]["cmd"][:3] == [sys.executable, "-m",
                                         "core.self_update_apply"]
        # 编排进程 cwd 绝不能落在框架根内：Windows 禁止重命名存活进程 CWD
        # 所在目录，编排自身占坑会让 swap 的旧根 rename 必败（2026-11-28
        # dockur/windows 容器实证）。中性落点=框架根父目录。
        assert spawned[0]["cwd"] == str(sandbox["root"].parent)
        # `-m core.self_update_apply` 靠 CWD 找 core 包——cwd 离开框架根后
        # PYTHONPATH 必须显式补包路径，否则编排进程启动即 ImportError
        # （v0.2.7 初版修复漏掉这半边，同容器实测 pid 秒死卡 queued）。
        pp = spawned[0]["env"]["PYTHONPATH"].split(os.pathsep)
        assert str(sandbox["root"]) in pp
        st = read_status(sandbox["update_dir"] / "status.json")
        assert st["apply"]["phase"] == APPLY_PHASE_QUEUED
        assert st["apply"]["trigger"] == "test"

    def test_windows_spawn_goesthrough_tree_breaking_launcher(
            self, sandbox, monkeypatch):
        """Windows：编排经即退中间进程断树拉起（NSSM 树杀遍历不到）。"""
        import core.self_update_apply as sua

        spawned = []

        class FakeProc:
            pid = 515151

        def fake_spawn(cmd, cwd=None, env=None, **kw):
            spawned.append({"cmd": cmd, "cwd": cwd, "env": env})
            return FakeProc()

        monkeypatch.setattr(sua.pal, "spawn_detached", fake_spawn)
        monkeypatch.setattr(sua.pal, "IS_WINDOWS", True)
        result = spawn_apply(framework_root=sandbox["root"], source="test",
                             status_path=sandbox["update_dir"] / "status.json",
                             apply_lock_path=sandbox["update_dir"] / "apply.lock")
        assert result["ok"] is True
        # 中间 launcher 毫秒即退，其 pid 对排障无意义（code-review item
        # 15a28a0ad88f）：Windows 断树分支返回 pid=None，真编排 pid 由
        # 编排进程自写 status 承载
        assert result["pid"] is None
        launched = spawned[0]
        # 中间进程 = python -c <断树代码> <原编排 cmd...>
        assert launched["cmd"][0] == sys.executable
        assert launched["cmd"][1] == "-c"
        assert "FENIX_APPLY_CWD" in launched["cmd"][2]
        # 编排必须 breakaway 出中间进程的 job（KILL_ON_JOB_CLOSE 通道隔离）
        assert "0x01000000" in launched["cmd"][2]
        assert launched["cmd"][3:6] == [sys.executable, "-m",
                                        "core.self_update_apply"]
        env = launched["env"]
        assert str(sandbox["root"]) in env["PYTHONPATH"]
        assert env["FENIX_APPLY_CWD"] == str(sandbox["root"].parent)
        assert launched["cwd"] == str(sandbox["root"].parent)


# ── 2.4 三段式换装 + 2.5 回滚 / 幂等恢复 ──────────────────────────────


class TestFullApply:
    def _prepare(self, sb):
        """构造 v0.1.8 假 release 资产 + 全注入 http/download。"""
        new_root = sb["tmp"] / "new-build"
        make_artifact_tree(new_root, "v0.1.8")
        tar = make_tarball(new_root, "fenix-harness-v0.1.8",
                           sb["tmp"] / "dist" / "fenix-harness-v0.1.8.tar.gz")
        zzip = make_zip(new_root, "fenix-harness-v0.1.8",
                        sb["tmp"] / "dist" / "fenix-harness-v0.1.8.zip")
        http = fake_http_factory(framework_tar=tar, framework_zip=zzip)

        def download_impl(url, dest):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(tar.read_bytes())

        return http, download_impl

    def test_success_end_to_end(self, sandbox):
        http, download_impl = self._prepare(sandbox)
        calls = {"stop": [], "start": []}

        ctx = make_ctx(
            sandbox,
            http_get=http,
            download_impl=download_impl,
            stop_units_fn=lambda roots, dash: (calls["stop"].append(
                (list(roots), dash)) or {"errors": []}),
            start_units_fn=lambda roots, dash: (calls["start"].append(
                (list(roots), dash)) or {"errors": []}),
        )
        result = run_apply_orchestration(ctx)
        assert result["status"] == "success", result
        # 换装后 VERSION 读回为目标 tag
        assert (sandbox["root"] / "VERSION").read_text(
            encoding="utf-8").strip() == "v0.1.8"
        # 旧根保留为回滚副本（一代）
        olds = list(sandbox["root"].parent.glob("fenix-harness.old-*"))
        assert len(olds) == 1
        assert (olds[0] / "VERSION").read_text(
            encoding="utf-8").strip() == "v0.1.7"
        # 未服务化场景：停步跳过并注明（无 unit 被停/起）
        assert calls["stop"] == [([], False)]
        st = read_status(sandbox["update_dir"] / "status.json")
        assert st["apply"]["phase"] == APPLY_PHASE_SUCCESS
        stage_names = [s["stage"] for s in st["apply"]["stages"]]
        assert "stop" in stage_names and "swap" in stage_names and "start" in stage_names
        assert "未服务化" in json.dumps(st["apply"]["stages"], ensure_ascii=False)
        # 审计留痕
        audits = (sandbox["update_dir"] / "audits.jsonl").read_text(
            encoding="utf-8").strip().splitlines()
        entry = json.loads(audits[-1])
        assert entry["kind"] == "apply"
        assert entry["result"] == "success"

    def test_start_failure_rolls_back(self, sandbox):
        http, download_impl = self._prepare(sandbox)

        def start_fail(roots, dash):
            return {"errors": ["simulated start failure"]}

        ctx = make_ctx(sandbox, http_get=http, download_impl=download_impl,
                       start_units_fn=start_fail)
        result = run_apply_orchestration(ctx)
        assert result["status"] == "failed"
        assert "simulated start failure" in result["framework_error"]
        # 回滚：旧版本恢复为框架根
        assert (sandbox["root"] / "VERSION").read_text(
            encoding="utf-8").strip() == "v0.1.7"
        st = read_status(sandbox["update_dir"] / "status.json")
        assert st["apply"]["phase"] == APPLY_PHASE_FAILED
        assert st["apply"]["failed_stage"] == "start"
        assert st["apply"]["rollback"] is True
        assert st["apply"]["rollback_restored"] is True

    def test_stop_failure_no_changes(self, sandbox):
        http, download_impl = self._prepare(sandbox)

        def stop_fail(roots, dash):
            return {"errors": ["simulated stop failure"]}

        ctx = make_ctx(sandbox, http_get=http, download_impl=download_impl,
                       stop_units_fn=stop_fail)
        result = run_apply_orchestration(ctx)
        assert result["status"] == "failed"
        # 本地安装不受任何改动（spec 硬门）
        assert (sandbox["root"] / "VERSION").read_text(
            encoding="utf-8").strip() == "v0.1.7"
        assert not list(sandbox["root"].parent.glob("fenix-harness.old-*"))
        st = read_status(sandbox["update_dir"] / "status.json")
        assert st["apply"]["failed_stage"] == "stop"

    def test_source_form_rejected(self, tmp_path):
        src_root = tmp_path / "src-tree"
        src_root.mkdir()
        sb = {"tmp": tmp_path, "root": src_root,
              "update_dir": tmp_path / "u", "profiles_dir": tmp_path / "p"}
        sb["update_dir"].mkdir()
        sb["profiles_dir"].mkdir(parents=True)
        ctx = make_ctx(sb)
        result = run_apply_orchestration(ctx)
        assert result["status"] == "failed"
        assert "源码形态" in result["framework_error"]

    def test_target_not_newer_skips_swap(self, sandbox):
        # 本地已是最新（= 远端 latest）→ 幂等跳过换装（2026-11-30 用户裁决：
        # 插件边有更新即整轮成功；重复触发一键更新不再假失败）
        http, download_impl = self._prepare(sandbox)
        (sandbox["root"] / "VERSION").write_text("v0.1.8", encoding="utf-8")
        ctx = make_ctx(sandbox, http_get=http, download_impl=download_impl)
        result = run_apply_orchestration(ctx)
        assert result["status"] == "success"
        assert result["framework"]["status"] == "skipped"
        assert "跳过换装" in result["framework"]["detail"]
        # 本地安装不受任何改动
        assert (sandbox["root"] / "VERSION").read_text(
            encoding="utf-8").strip() == "v0.1.8"
        st = read_status(sandbox["update_dir"] / "status.json")
        assert st["apply"]["phase"] == "success"
        assert st["apply"]["framework"] == "skipped"

    def test_dashboard_unit_included_in_stop(self, sandbox):
        http, download_impl = self._prepare(sandbox)
        calls = {}

        ctx = make_ctx(
            sandbox,
            http_get=http, download_impl=download_impl,
            injected_daemon_roots=[sandbox["root"].parent / "proj-a"],
            injected_dashboard=True,
            stop_units_fn=lambda roots, dash: (
                calls.update(stop=(list(roots), dash)) or {"errors": []}),
            start_units_fn=lambda roots, dash: (
                calls.update(start=(list(roots), dash)) or {"errors": []}),
            drain_poll_fn=lambda roots: [],  # 排水即时完成
        )
        # injected daemon root 不存在不影响编排（stop 为注入函数）
        result = run_apply_orchestration(ctx)
        assert result["status"] == "success"
        assert calls["stop"] == ([sandbox["root"].parent / "proj-a"], True)
        assert calls["start"] == ([sandbox["root"].parent / "proj-a"], True)


class TestRecovery:
    def test_root_missing_rolls_back_from_old(self, sandbox):
        # 模拟换装②完成③前进程死亡：根缺失 + .old 在位
        old = sandbox["root"].parent / "fenix-harness.old-20260101-000000"
        os.rename(sandbox["root"], old)
        note = recover_interrupted(make_ctx(sandbox))
        assert "恢复" in note
        assert sandbox["root"].exists()
        assert (sandbox["root"] / "VERSION").read_text(
            encoding="utf-8").strip() == "v0.1.7"

    def test_recovered_then_apply_succeeds(self, sandbox):
        old = sandbox["root"].parent / "fenix-harness.old-20260101-000000"
        os.rename(sandbox["root"], old)
        ctx = make_ctx(sandbox)
        recover_interrupted(ctx)
        # 恢复后继续走完整 apply
        new_root = sandbox["tmp"] / "new-build"
        make_artifact_tree(new_root, "v0.1.8")
        tar = make_tarball(new_root, "fenix-harness-v0.1.8",
                           sandbox["tmp"] / "dist" / "fenix-harness-v0.1.8.tar.gz")
        zzip = make_zip(new_root, "fenix-harness-v0.1.8",
                        sandbox["tmp"] / "dist" / "fenix-harness-v0.1.8.zip")
        http = fake_http_factory(framework_tar=tar, framework_zip=zzip)

        def download_impl(url, dest):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(tar.read_bytes())

        ctx2 = make_ctx(sandbox, http_get=http, download_impl=download_impl)
        result = run_apply_orchestration(ctx2)
        assert result["status"] == "success"
        assert (sandbox["root"] / "VERSION").read_text(
            encoding="utf-8").strip() == "v0.1.8"

    def test_incomplete_staging_cleaned(self, sandbox):
        stale = sandbox["root"].parent / "fenix-harness-update-staging-20260101-000000"
        (stale / "fenix-harness-v0.1.6").mkdir(parents=True)
        (stale / "fenix-harness-v0.1.6" / "README.md").write_text("half", encoding="utf-8")
        note = recover_interrupted(make_ctx(sandbox))
        assert "不完整" in note
        assert not stale.exists()

    def test_complete_staging_taken_over(self, sandbox):
        # 完整 staging → 编排接管（不再下载——download_impl 被调用即失败）
        new_root = sandbox["tmp"] / "new-build"
        make_artifact_tree(new_root, "v0.1.8")
        stale = sandbox["root"].parent / "fenix-harness-update-staging-20260101-000000"
        stale.mkdir(parents=True)
        os.rename(new_root, stale / "fenix-harness-v0.1.8")
        tar = make_tarball(stale / "fenix-harness-v0.1.8", "fenix-harness-v0.1.8",
                           sandbox["tmp"] / "dist" / "fenix-harness-v0.1.8.tar.gz")
        zzip = make_zip(stale / "fenix-harness-v0.1.8", "fenix-harness-v0.1.8",
                        sandbox["tmp"] / "dist" / "fenix-harness-v0.1.8.zip")
        ctx = make_ctx(sandbox, http_get=fake_http_factory(
            framework_tar=tar, framework_zip=zzip))
        # download_impl 缺省：被调用即抛断言（接管路径 MUST 零下载）
        note = recover_interrupted(ctx)
        assert "接管" in note
        assert ctx.recovered_staging is not None
        result = run_apply_orchestration(ctx)
        assert result["status"] == "success"
        assert (sandbox["root"] / "VERSION").read_text(
            encoding="utf-8").strip() == "v0.1.8"

    def test_generation_cleanup_keeps_one(self, sandbox):
        # 两代 .old 残留 + 本轮成功 → 仅保留本次一代
        for ts in ("20250101-000000", "20250202-000000"):
            old = sandbox["root"].parent / f"fenix-harness.old-{ts}"
            old.mkdir()
            (old / "VERSION").write_text("v0.1.6", encoding="utf-8")
        new_root = sandbox["tmp"] / "new-build"
        make_artifact_tree(new_root, "v0.1.8")
        tar = make_tarball(new_root, "fenix-harness-v0.1.8",
                           sandbox["tmp"] / "dist" / "fenix-harness-v0.1.8.tar.gz")
        zzip = make_zip(new_root, "fenix-harness-v0.1.8",
                        sandbox["tmp"] / "dist" / "fenix-harness-v0.1.8.zip")
        http = fake_http_factory(framework_tar=tar, framework_zip=zzip)

        def download_impl(url, dest):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(tar.read_bytes())

        result = run_apply_orchestration(
            make_ctx(sandbox, http_get=http, download_impl=download_impl))
        assert result["status"] == "success"
        olds = list(sandbox["root"].parent.glob("fenix-harness.old-*"))
        assert len(olds) == 1  # 仅本轮一代


# ── 2.6 插件更新编排 ──────────────────────────────────────────────────


def _plugins_fixture(sb, extra_old=(), extra_new=(), plain_new=()):
    """旧插件 v0.1.2（含两个 fenix 插件 + lib）+ 新版 v0.1.3 zip 假资产。

    extra_old：仅加进旧根的插件目录名（「旧根有但未注册」场景）；
    extra_new：新根附加的 bundle 型插件（package.json 声明 dsh.bundle，
    与 fenix-dsh-pinned-tabs 真实形态一致）；plain_new：新根附加的 plain
    型插件（未声明 dsh.bundle，须经 cordis.patch.yml insert 装载）。
    """
    plugins_parent = sb["tmp"] / "tools"
    old_root = plugins_parent / "dsh-plugins-v0.1.2"
    for plug in ("fenix-dsh-auth", "fenix-dsh-chat-polish", *extra_old):
        pdir = old_root / plug
        pdir.mkdir(parents=True)
        (pdir / "package.json").write_text(json.dumps({
            "name": plug, "exports": {"import": "./lib/index.js"},
        }), encoding="utf-8")
        (pdir / "lib").mkdir()
        (pdir / "lib" / "index.js").write_text("module.exports={};", encoding="utf-8")
    new_root = sb["tmp"] / "new-plugins"
    for plug in ("fenix-dsh-auth", "fenix-dsh-chat-polish"):
        pdir = new_root / plug
        pdir.mkdir(parents=True)
        (pdir / "package.json").write_text(json.dumps({
            "name": plug, "exports": {"import": "./lib/index.js"},
        }), encoding="utf-8")
        (pdir / "lib").mkdir()
        (pdir / "lib" / "index.js").write_text("module.exports={};", encoding="utf-8")
    for plug in extra_new:
        pdir = new_root / plug
        pdir.mkdir(parents=True)
        (pdir / "package.json").write_text(json.dumps({
            "name": plug, "exports": {"import": "./lib/index.js"},
            "dsh.bundle": {"entry": "./lib/index.js"},
        }), encoding="utf-8")
        (pdir / "lib").mkdir()
        (pdir / "lib" / "index.js").write_text("module.exports={};", encoding="utf-8")
    for plug in plain_new:
        pdir = new_root / plug
        pdir.mkdir(parents=True)
        (pdir / "package.json").write_text(json.dumps({
            "name": plug, "exports": {"import": "./lib/index.js"},
        }), encoding="utf-8")
        (pdir / "lib").mkdir()
        (pdir / "lib" / "index.js").write_text("module.exports={};", encoding="utf-8")
    zzip = make_zip(new_root, "dsh-plugins-v0.1.3",
                    sb["tmp"] / "dist" / "dsh-plugins-v0.1.3.zip")
    return old_root, zzip


def _write_profile(profiles_dir, name, deps, extra_payload=None):
    pdir = profiles_dir / name
    pdir.mkdir(parents=True, exist_ok=True)
    payload = {"dependencies": deps}
    if extra_payload:
        payload.update(extra_payload)
    (pdir / "package.json").write_text(
        json.dumps(payload), encoding="utf-8")
    return pdir


def _write_profile_patch(profiles_dir, name, patch_text):
    """写 profile 的 cordis.patch.yml（plain 型插件装载面场景）。"""
    pdir = profiles_dir / name
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "cordis.patch.yml").write_text(patch_text, encoding="utf-8")
    return pdir / "cordis.patch.yml"


def _stub_dsh_pkg_writer(profiles_dir, dsh_calls):
    """dsh 桩：add/remove 同步维护 profile package.json dependencies（模拟
    真 dsh CLI 的「读-加-写回」行为），供幂等/重复执行断言。恒成功。"""
    def runner(argv):
        dsh_calls.append(argv)
        if argv[:2] == ["plugin", "--profile"] and len(argv) >= 5:
            pname, op, ref = argv[2], argv[3], argv[-1]
            pkg = Path(profiles_dir) / pname / "package.json"
            try:
                payload = json.loads(pkg.read_text(encoding="utf-8"))
            except (OSError, ValueError, UnicodeDecodeError):
                payload = {"dependencies": {}}
            deps = payload.setdefault("dependencies", {})
            if op == "add":
                deps[Path(ref[len("link:"):]).name] = ref
            elif op == "remove":
                deps.pop(ref, None)
            pkg.write_text(json.dumps(payload), encoding="utf-8")
        return 0, "", ""
    return runner


def _place_new_root_on_disk(sb, plugins=("fenix-dsh-auth",
                                         "fenix-dsh-chat-polish",
                                         "fenix-dsh-pinned-tabs"),
                            root_tag="dsh-plugins-v0.1.3"):
    """把与 v0.1.3 zip 同内容的新版本根直接预置在盘（中断恢复形态）。"""
    new_root = (sb["tmp"] / "tools" / root_tag)
    new_root.mkdir(parents=True, exist_ok=True)
    for plug in plugins:
        pdir = new_root / plug
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "package.json").write_text(json.dumps({
            "name": plug, "exports": {"import": "./lib/index.js"},
            "dsh.bundle": {"entry": "./lib/index.js"},
        }), encoding="utf-8")
        (pdir / "lib").mkdir(exist_ok=True)
        (pdir / "lib" / "index.js").write_text("module.exports={};", encoding="utf-8")
    return new_root


class TestPluginsUpdate:
    def _ctx(self, sb, old_root, zzip, dsh_calls, **overrides):
        http = fake_http_factory(plugins_zip=zzip)

        def download_impl(url, dest):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(zzip.read_bytes())

        def dsh_runner(argv):
            dsh_calls.append(argv)
            return 0, "", ""

        overrides.setdefault("http_get", http)
        overrides.setdefault("download_impl", download_impl)
        overrides.setdefault("dsh_runner", dsh_runner)
        return make_ctx(sb, **overrides)

    def test_reregistration_flow(self, sandbox):
        old_root, zzip = _plugins_fixture(sandbox)
        old_abs = old_root.resolve()
        _write_profile(sandbox["profiles_dir"], "fenix", {
            "fenix-dsh-auth": f"link:{old_abs}/fenix-dsh-auth",
            "fenix-dsh-chat-polish": f"link:{old_abs}/fenix-dsh-chat-polish",
            "dsh-plugin-loopback-trust": "link:/opt/other/loopback-trust",
        })
        dsh_calls = []
        ctx = self._ctx(sandbox, old_root, zzip, dsh_calls)
        result = update_plugins(ctx)
        assert result["status"] == "success"
        assert result["version"] == "v0.1.3"
        # remove + add 各两次，指向新目录
        adds = [a for a in dsh_calls if a[:2] == ["plugin", "--profile"]
                and "add" in a]
        removes = [a for a in dsh_calls if a[:2] == ["plugin", "--profile"]
                   and "remove" in a]
        assert len(adds) == 2 and len(removes) == 2
        for a in adds:
            assert a[2] == "fenix"
            assert a[-1].startswith("link:")
            assert "dsh-plugins-v0.1.3" in a[-1]
        # 非 fenix 插件零触碰
        assert not any("loopback" in json.dumps(a) for a in dsh_calls)
        # 新目录在位、旧版本根清理
        new_root = old_root.parent / "dsh-plugins-v0.1.3"
        assert (new_root / "fenix-dsh-auth" / "lib" / "index.js").exists()
        assert not old_root.exists()

    def test_cleanup_spares_physically_referenced_root(self, sandbox,
                                                       monkeypatch):
        """实物保护（2026-11-30 悬空事故防御纵深）：清单/实物脱节时保留旧根。

        rebind 谎报成功（清单判定放行）但 node_modules 仍物理指向旧根——
        旧逻辑会删掉桌面版正通过实链使用的目录。
        """
        import core.self_update_apply as sua
        old_root, zzip = _plugins_fixture(sandbox)
        old_abs = old_root.resolve()
        _write_profile(sandbox["profiles_dir"], "fenix", {
            "fenix-dsh-auth": f"link:{old_abs}/fenix-dsh-auth",
            "fenix-dsh-chat-polish": f"link:{old_abs}/fenix-dsh-chat-polish",
        })
        desktop = _write_profile(sandbox["profiles_dir"], "desktop", {
            "fenix-dsh-auth": f"link:{old_abs}/fenix-dsh-auth",
        })
        nm = desktop / "node_modules"
        nm.mkdir(exist_ok=True)
        os.symlink(str(old_abs / "fenix-dsh-auth"), str(nm / "fenix-dsh-auth"))
        monkeypatch.setattr(sua, "rebind_desktop_profile",
                            lambda *a, **k: {"status": "success",
                                             "detail": "stub 谎报成功"})
        dsh_calls = []
        ctx = self._ctx(sandbox, old_root, zzip, dsh_calls)
        result = update_plugins(ctx)
        assert result["status"] == "success"
        assert old_root.exists()  # 物理指向保护：不删
        assert any("物理指向" in line for line in result["detail"].split("；"))

    def test_dangling_links_reported(self, sandbox, monkeypatch):
        """悬空巡检：链接指向不存在目标时 seg 显式告警（不静默潜伏）。"""
        import core.self_update_apply as sua
        old_root, zzip = _plugins_fixture(sandbox)
        old_abs = old_root.resolve()
        _write_profile(sandbox["profiles_dir"], "fenix", {
            "fenix-dsh-auth": f"link:{old_abs}/fenix-dsh-auth",
            "fenix-dsh-chat-polish": f"link:{old_abs}/fenix-dsh-chat-polish",
        })
        desktop = _write_profile(sandbox["profiles_dir"], "desktop", {
            "fenix-dsh-auth": f"link:{old_abs}/fenix-dsh-auth",
        })
        nm = desktop / "node_modules"
        nm.mkdir(exist_ok=True)
        # dangling：指向不存在目录
        os.symlink(str(sandbox["tmp"] / "no-such-root" / "fenix-x"),
                   str(nm / "fenix-dsh-auth"))
        monkeypatch.setattr(sua, "rebind_desktop_profile",
                            lambda *a, **k: {"status": "failed",
                                             "detail": "stub 失败"})
        dsh_calls = []
        ctx = self._ctx(sandbox, old_root, zzip, dsh_calls)
        result = update_plugins(ctx)
        assert result["status"] == "success"
        assert result.get("dangling_links")
        assert any("desktop/fenix-dsh-auth" in x
                   for x in result["dangling_links"])
        assert "悬空" in result["detail"]

    def test_desktop_profile_auto_rebound(self, sandbox, monkeypatch):
        import core.self_update_apply as sua
        """desktop 自动挂接（v0.2.25 用户裁决：不再让用户手工做）。

        rebind 打桩为成功：seg 带 desktop_rebind、detail 留痕、desktop 视同
        已重注册（旧根清理放行）、dsh CLI 侧仍零 desktop 调用（重写走
        rebind_desktop_profile 的 package.json+pnpm 路径，不经 dsh CLI）。
        """
        old_root, zzip = _plugins_fixture(sandbox)
        old_abs = old_root.resolve()
        _write_profile(sandbox["profiles_dir"], "fenix", {
            "fenix-dsh-auth": f"link:{old_abs}/fenix-dsh-auth",
        })
        dsh_calls = []
        ctx = self._ctx(sandbox, old_root, zzip, dsh_calls)
        desktop_pkg = _write_profile(sandbox["profiles_dir"], "desktop", {
            "fenix-dsh-auth": f"link:{old_abs}/fenix-dsh-auth",
        })
        rebind_calls = []

        def fake_rebind(*, profiles_dir, pnpm_runner=None):
            rebind_calls.append(profiles_dir)
            return {"status": "success", "detail": "desktop: 1 个插件 link 已重写",
                    "version": "v0.1.3"}

        monkeypatch.setattr(sua,
                            "rebind_desktop_profile", fake_rebind)
        result = update_plugins(ctx)
        assert result["status"] == "success"
        assert result["desktop_rebind"]["status"] == "success"
        assert len(rebind_calls) == 1
        assert any("desktop profile 自动挂接" in d
                   for d in result["detail"].split("；"))
        assert not any(a[2] == "desktop" for a in dsh_calls)
        # 挂接成功 → desktop 计入已重注册 → 旧根清理放行
        assert not old_root.exists()

    def test_desktop_rebind_failure_kept_soft(self, sandbox, monkeypatch):
        import core.self_update_apply as sua
        """挂接失败不阻断编排：status failed 留痕、旧根保留（desktop 仍引用）。"""
        old_root, zzip = _plugins_fixture(sandbox)
        old_abs = old_root.resolve()
        _write_profile(sandbox["profiles_dir"], "fenix", {
            "fenix-dsh-auth": f"link:{old_abs}/fenix-dsh-auth",
        })
        ctx = self._ctx(sandbox, old_root, zzip, [])
        _write_profile(sandbox["profiles_dir"], "desktop", {
            "fenix-dsh-auth": f"link:{old_abs}/fenix-dsh-auth",
        })

        def fake_rebind(*, profiles_dir, pnpm_runner=None):
            return {"status": "failed", "detail": "pnpm install 失败（桌面版运行中）"}

        monkeypatch.setattr(sua,
                            "rebind_desktop_profile", fake_rebind)
        result = update_plugins(ctx)
        assert result["status"] == "success"  # 插件边不因 desktop 失败而失败
        assert result["desktop_rebind"]["status"] == "failed"
        assert any("下次更新自动重试" in d
                   for d in result["detail"].split("；"))
        # desktop 未挂接成功 → 旧根仍被引用 → 保留判定生效
        assert old_root.exists()

    def test_framework_internal_links_skipped(self, sandbox):
        old_root, zzip = _plugins_fixture(sandbox)
        # dsh-bundle 已随制品夹具建好（INTEGRITY_REQUIRED 覆盖），直接引用
        fw_link = sandbox["root"] / "dsh-bundle"
        _write_profile(sandbox["profiles_dir"], "fenix", {
            "fenix-dsh-bundle": f"link:{fw_link}",
            "fenix-dsh-auth": f"link:{old_root.resolve()}/fenix-dsh-auth",
        })
        dsh_calls = []
        ctx = self._ctx(sandbox, old_root, zzip, dsh_calls)
        result = update_plugins(ctx)
        assert result["status"] == "success"
        assert "随框架换装" in result["detail"]
        # 框架根内插件不参与重注册（只有 fenix-dsh-auth 被动）
        assert len(dsh_calls) == 2  # 1 remove + 1 add

    def test_plugins_inside_framework_root_skipped(self, sandbox):
        # 插件目录位于框架根内（源码形态）→ 整体跳过
        fw_plugins = sandbox["root"] / "dsh-plugins-v0.1.2" / "fenix-dsh-auth"
        fw_plugins.mkdir(parents=True)
        (fw_plugins / "package.json").write_text("{}", encoding="utf-8")
        _write_profile(sandbox["profiles_dir"], "fenix", {
            "fenix-dsh-auth": f"link:{fw_plugins}",
        })
        ctx = make_ctx(sandbox)
        result = update_plugins(ctx)
        assert result["status"] == "skipped"
        assert "框架根内" in result["detail"]

    def test_no_plugins_state_skipped(self, sandbox):
        ctx = make_ctx(sandbox)  # 空 profiles
        result = update_plugins(ctx)
        assert result["status"] == "skipped"

    def test_missing_export_detected(self, sandbox):
        old_root, zzip = _plugins_fixture(sandbox)
        old_abs = old_root.resolve()
        _write_profile(sandbox["profiles_dir"], "fenix", {
            "fenix-dsh-auth": f"link:{old_abs}/fenix-dsh-auth",
        })
        # 新版缺 lib/index.js → exports 校验拦截
        new_root = sandbox["tmp"] / "bad-plugins"
        pdir = new_root / "fenix-dsh-auth"
        pdir.mkdir(parents=True)
        (pdir / "package.json").write_text(json.dumps({
            "name": "fenix-dsh-auth", "exports": {"import": "./lib/index.js"},
        }), encoding="utf-8")
        bad_zip = make_zip(new_root, "dsh-plugins-v0.1.3",
                           sandbox["tmp"] / "dist2" / "dsh-plugins-v0.1.3.zip")
        dsh_calls = []
        ctx = self._ctx(sandbox, old_root, bad_zip, dsh_calls)
        # plugins_zip 参数需与 sha256 对应——重建 http
        ctx.http_get = fake_http_factory(plugins_zip=bad_zip)

        def download_impl(url, dest):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(bad_zip.read_bytes())

        ctx.download_impl = download_impl
        with pytest.raises(ApplyError) as ei:
            update_plugins(ctx)
        assert "exports" in str(ei.value)

    # ── 新发布插件自动注册（add-auto-register-new-plugins）───────────────

    NEW_PLUGIN = "fenix-dsh-pinned-tabs"

    def test_new_plugin_auto_registered(self, sandbox):
        """新发布插件自动注册：v0.1.2→v0.1.3 含 pinned-tabs，串行 add +
        exports 验证，new_plugins.registered 形状符合契约。"""
        old_root, zzip = _plugins_fixture(sandbox, extra_new=(self.NEW_PLUGIN,))
        old_abs = old_root.resolve()
        _write_profile(sandbox["profiles_dir"], "fenix", {
            "fenix-dsh-auth": f"link:{old_abs}/fenix-dsh-auth",
            "fenix-dsh-chat-polish": f"link:{old_abs}/fenix-dsh-chat-polish",
        })
        dsh_calls = []
        ctx = self._ctx(sandbox, old_root, zzip, dsh_calls)
        result = update_plugins(ctx)
        assert result["status"] == "success"
        adds = [a for a in dsh_calls if a[:2] == ["plugin", "--profile"]
                and "add" in a]
        removes = [a for a in dsh_calls if a[:2] == ["plugin", "--profile"]
                   and "remove" in a]
        # 既有 2 插件重注册（remove+add）+ 1 个新插件 add（无 remove）
        assert len(removes) == 2 and len(adds) == 3
        new_root = old_root.parent / "dsh-plugins-v0.1.3"
        assert adds[-1] == ["plugin", "--profile", "fenix", "add",
                            f"link:{new_root}/{self.NEW_PLUGIN}"]
        seg = result["new_plugins"]
        assert seg["failed"] == []
        assert len(seg["registered"]) == 1
        item = seg["registered"][0]
        assert item["profile"] == "fenix"
        assert item["plugin"] == self.NEW_PLUGIN
        assert item["target"].replace("\\", "/").endswith(
            f"dsh-plugins-v0.1.3/{self.NEW_PLUGIN}")
        detail_lines = result["detail"].split("；")
        assert any("新发布插件已注册" in ln for ln in detail_lines)
        assert any("需重启 dsh web / 完全退出桌面版（含托盘）后加载新插件"
                   in ln for ln in detail_lines)

    def test_old_root_unregistered_plugin_not_expanded(self, sandbox):
        """旧根有但用户从未注册的插件不借更新扩权（差集以旧根为基）。"""
        old_root, zzip = _plugins_fixture(
            sandbox, extra_old=("fenix-dsh-brand-fenix",),
            extra_new=(self.NEW_PLUGIN,), plain_new=("fenix-dsh-brand-fenix",))
        old_abs = old_root.resolve()
        _write_profile(sandbox["profiles_dir"], "fenix", {
            "fenix-dsh-auth": f"link:{old_abs}/fenix-dsh-auth",
            "fenix-dsh-chat-polish": f"link:{old_abs}/fenix-dsh-chat-polish",
        })
        dsh_calls = []
        ctx = self._ctx(sandbox, old_root, zzip, dsh_calls)
        result = update_plugins(ctx)
        assert result["status"] == "success"
        assert [i["plugin"] for i in result["new_plugins"]["registered"]] \
            == [self.NEW_PLUGIN]
        assert not any("brand-fenix" in json.dumps(a) for a in dsh_calls)

    def test_new_plugin_add_failure_isolated(self, sandbox):
        """单插件 add 失败（incompatible-version）：段 success、failed 落账、
        重注册结果不受影响、旧根清理仍按既有保留判定执行。"""
        old_root, zzip = _plugins_fixture(sandbox, extra_new=(self.NEW_PLUGIN,))
        old_abs = old_root.resolve()
        _write_profile(sandbox["profiles_dir"], "fenix", {
            "fenix-dsh-auth": f"link:{old_abs}/fenix-dsh-auth",
            "fenix-dsh-chat-polish": f"link:{old_abs}/fenix-dsh-chat-polish",
        })
        dsh_calls = []
        http = fake_http_factory(plugins_zip=zzip)

        def download_impl(url, dest):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(zzip.read_bytes())

        def dsh_runner(argv):
            dsh_calls.append(argv)
            if self.NEW_PLUGIN in json.dumps(argv) and "add" in argv:
                return 1, "", "incompatible-version: dsh >= 99 required"
            return 0, "", ""

        ctx = make_ctx(sandbox, http_get=http, download_impl=download_impl,
                       dsh_runner=dsh_runner)
        result = update_plugins(ctx)
        assert result["status"] == "success"  # 附加项失败不阻断更新
        assert result["new_plugins"]["failed"] == [{
            "profile": "fenix", "plugin": self.NEW_PLUGIN,
            "error": "incompatible-version: dsh >= 99 required"}]
        assert result["new_plugins"]["registered"] == []
        # 重注册照常完成（2 remove + 2 add）、旧根清理照常（保留判定放行）
        removes = [a for a in dsh_calls if a[:2] == ["plugin", "--profile"]
                   and "remove" in a]
        assert len(removes) == 2
        assert not old_root.exists()
        assert any("新发布插件注册失败" in ln
                   for ln in result["detail"].split("；"))

    def test_auto_register_disabled(self, sandbox):
        """配置关闭：不执行注册步，无 new_plugins 键，detail 无新插件条目。"""
        old_root, zzip = _plugins_fixture(sandbox, extra_new=(self.NEW_PLUGIN,))
        old_abs = old_root.resolve()
        _write_profile(sandbox["profiles_dir"], "fenix", {
            "fenix-dsh-auth": f"link:{old_abs}/fenix-dsh-auth",
            "fenix-dsh-chat-polish": f"link:{old_abs}/fenix-dsh-chat-polish",
        })
        dsh_calls = []
        ctx = self._ctx(sandbox, old_root, zzip, dsh_calls,
                        config=UpdateConfig(plugins_auto_register_new=False))
        result = update_plugins(ctx)
        assert result["status"] == "success"
        assert "new_plugins" not in result
        adds = [a for a in dsh_calls if a[:2] == ["plugin", "--profile"]
                and "add" in a]
        assert len(adds) == 2  # 仅重注册
        assert not any(self.NEW_PLUGIN in json.dumps(a) for a in dsh_calls)
        assert not any("新发布" in ln for ln in result["detail"].split("；"))

    def test_resume_registers_missing_new_plugin_zero_churn(self, sandbox):
        """中断恢复：profile 已不落后（link 指向新根）但缺 pinned-tabs——
        补注册、既有插件零 remove/add、未触发 zip 下载与就位（复用盘上新根）。"""
        old_root, zzip = _plugins_fixture(sandbox, extra_new=(self.NEW_PLUGIN,))
        new_root = _place_new_root_on_disk(sandbox)
        new_abs = new_root.resolve()
        _write_profile(sandbox["profiles_dir"], "fenix", {
            "fenix-dsh-auth": f"link:{new_abs}/fenix-dsh-auth",
            "fenix-dsh-chat-polish": f"link:{new_abs}/fenix-dsh-chat-polish",
        })
        dsh_calls = []
        http = fake_http_factory(plugins_zip=zzip)

        def download_impl(url, dest):
            raise AssertionError(f"恢复形态不得重新下载: {url}")

        ctx = make_ctx(sandbox, http_get=http, download_impl=download_impl,
                       dsh_runner=_stub_dsh_pkg_writer(
                           sandbox["profiles_dir"], dsh_calls))
        result = update_plugins(ctx)
        assert result["status"] == "success"  # skip 门扩门放行（非 skipped）
        removes = [a for a in dsh_calls if a[:2] == ["plugin", "--profile"]
                   and "remove" in a]
        assert removes == []  # 零 remove churn
        assert [a[-1] for a in dsh_calls if "add" in a] == [
            f"link:{new_abs}/{self.NEW_PLUGIN}"]
        assert [i["plugin"] for i in result["new_plugins"]["registered"]] \
            == [self.NEW_PLUGIN]
        assert old_root.exists()  # 回落差集基线根保留（清理判定不波及）

    def test_skip_gate_holds_when_no_missing_new_plugins(self, sandbox):
        """无滞后且无缺失新插件（差集剔除已注册依赖后为空）→ 保持整边 skip
        语义，不产生任何 dsh 调用。"""
        old_root, zzip = _plugins_fixture(sandbox, extra_new=(self.NEW_PLUGIN,))
        new_root = _place_new_root_on_disk(sandbox)
        new_abs = new_root.resolve()
        _write_profile(sandbox["profiles_dir"], "fenix", {
            "fenix-dsh-auth": f"link:{new_abs}/fenix-dsh-auth",
            "fenix-dsh-chat-polish": f"link:{new_abs}/fenix-dsh-chat-polish",
            self.NEW_PLUGIN: f"link:{new_abs}/{self.NEW_PLUGIN}",
        })
        dsh_calls = []
        http = fake_http_factory(plugins_zip=zzip)

        def download_impl(url, dest):
            raise AssertionError(f"已最新形态不得下载: {url}")

        ctx = make_ctx(sandbox, http_get=http, download_impl=download_impl,
                       dsh_runner=_stub_dsh_pkg_writer(
                           sandbox["profiles_dir"], dsh_calls))
        result = update_plugins(ctx)
        assert result["status"] == "skipped"
        assert dsh_calls == []

    def test_skip_gate_notes_missing_baseline_root(self, sandbox):
        """旧根缺失不猜（skip 门路径）：profile 已指新根且盘上无更旧版本根
        （差集基线不可判）→ 整边 skipped 且 detail 逐 profile 注明「旧版本根
        缺失，无法判定新发布插件」；配置关闭时不注明（注册步整体不在场）。"""
        old_root, zzip = _plugins_fixture(sandbox, extra_new=(self.NEW_PLUGIN,))
        new_root = _place_new_root_on_disk(sandbox)
        new_abs = new_root.resolve()
        _write_profile(sandbox["profiles_dir"], "fenix", {
            "fenix-dsh-auth": f"link:{new_abs}/fenix-dsh-auth",
            "fenix-dsh-chat-polish": f"link:{new_abs}/fenix-dsh-chat-polish",
        })
        import shutil as _shutil
        _shutil.rmtree(old_root)  # 盘上无更旧根 → 差集基线回落不可得
        dsh_calls = []
        http = fake_http_factory(plugins_zip=zzip)

        def download_impl(url, dest):
            raise AssertionError(f"已最新形态不得下载: {url}")

        ctx = make_ctx(sandbox, http_get=http, download_impl=download_impl,
                       dsh_runner=_stub_dsh_pkg_writer(
                           sandbox["profiles_dir"], dsh_calls))
        result = update_plugins(ctx)
        assert result["status"] == "skipped"
        assert dsh_calls == []  # 不为该 profile 注册任何插件（不猜）
        assert any("旧版本根缺失，无法判定新发布插件" in ln
                   for ln in result["detail"].split("；"))
        # 配置关闭：注册步不在场，detail 不含注明
        ctx_off = make_ctx(sandbox, http_get=http, download_impl=download_impl,
                           dsh_runner=_stub_dsh_pkg_writer(
                               sandbox["profiles_dir"], dsh_calls),
                           config=UpdateConfig(plugins_auto_register_new=False))
        result_off = update_plugins(ctx_off)
        assert result_off["status"] == "skipped"
        assert not any("旧版本根缺失" in ln
                       for ln in result_off["detail"].split("；"))

    def test_plain_new_plugin_gets_cordis_insert(self, sandbox):
        """plain 型新插件（未声明 dsh.bundle）：add 后 cordis.patch.yml 顶层
        - insert: 条目补齐；重复执行不重复追加。"""
        plain_name = "fenix-dsh-notes"
        old_root, zzip = _plugins_fixture(sandbox, plain_new=(plain_name,))
        old_abs = old_root.resolve()
        _write_profile(sandbox["profiles_dir"], "fenix", {
            "fenix-dsh-auth": f"link:{old_abs}/fenix-dsh-auth",
        })
        dsh_calls = []
        ctx = self._ctx(sandbox, old_root, zzip, dsh_calls,
                        dsh_runner=_stub_dsh_pkg_writer(
                            sandbox["profiles_dir"], dsh_calls))
        result = update_plugins(ctx)
        assert result["status"] == "success"
        patch = (sandbox["profiles_dir"] / "fenix" / "cordis.patch.yml").read_text(
            encoding="utf-8")
        assert "- insert:" in patch
        assert f"- id: {plain_name}" in patch
        assert f"name: {plain_name}" in patch
        # 重复执行：插件已在依赖中（桩写回）→ 稳态整边 skipped、insert 不重复
        before = patch
        result2 = update_plugins(ctx)
        assert result2["status"] == "skipped"
        patch2 = (sandbox["profiles_dir"] / "fenix" / "cordis.patch.yml").read_text(
            encoding="utf-8")
        assert patch2 == before

    def test_two_new_plugins_added_serially(self, sandbox):
        """两个新插件时 add 严格串行（按调用序断言，无交错）。"""
        old_root, zzip = _plugins_fixture(
            sandbox, extra_new=("fenix-dsh-zeta", "fenix-dsh-alpha"))
        old_abs = old_root.resolve()
        _write_profile(sandbox["profiles_dir"], "fenix", {
            "fenix-dsh-auth": f"link:{old_abs}/fenix-dsh-auth",
            "fenix-dsh-chat-polish": f"link:{old_abs}/fenix-dsh-chat-polish",
        })
        dsh_calls = []
        ctx = self._ctx(sandbox, old_root, zzip, dsh_calls)
        result = update_plugins(ctx)
        assert result["status"] == "success"
        new_root = old_root.parent / "dsh-plugins-v0.1.3"
        seq = [a for a in dsh_calls if a[:2] == ["plugin", "--profile"]
               and "add" in a and ("fenix-dsh-zeta" in a[-1]
                                   or "fenix-dsh-alpha" in a[-1])]
        # sorted(missing) 顺序：alpha → zeta，且两调用之间无其他调用交错
        idx = [dsh_calls.index(a) for a in seq]
        assert seq == [
            ["plugin", "--profile", "fenix", "add",
             f"link:{new_root}/fenix-dsh-alpha"],
            ["plugin", "--profile", "fenix", "add",
             f"link:{new_root}/fenix-dsh-zeta"]]
        assert idx[1] == idx[0] + 1

    def test_profile_without_fenix_links_untouched(self, sandbox):
        """无 fenix link 的 profile（headless）零触碰。"""
        old_root, zzip = _plugins_fixture(sandbox, extra_new=(self.NEW_PLUGIN,))
        old_abs = old_root.resolve()
        _write_profile(sandbox["profiles_dir"], "fenix", {
            "fenix-dsh-auth": f"link:{old_abs}/fenix-dsh-auth",
        })
        _write_profile(sandbox["profiles_dir"], "headless", {
            "dsh-plugin-loopback-trust": "link:/opt/other/loopback-trust",
        })
        dsh_calls = []
        ctx = self._ctx(sandbox, old_root, zzip, dsh_calls)
        result = update_plugins(ctx)
        assert result["status"] == "success"
        assert not any(a[2] == "headless" for a in dsh_calls
                       if a[:2] == ["plugin", "--profile"])
        assert not (sandbox["profiles_dir"] / "headless" / "cordis.patch.yml").exists()

    def test_missing_old_root_skipped_with_note(self, sandbox):
        """旧根缺失（悬空 link）：不为该 profile 注册任何插件，detail 注明
        「旧版本根缺失，无法判定新发布插件」。"""
        old_root, zzip = _plugins_fixture(sandbox, extra_new=(self.NEW_PLUGIN,))
        old_abs = old_root.resolve()
        _write_profile(sandbox["profiles_dir"], "fenix", {
            "fenix-dsh-auth": f"link:{old_abs}/fenix-dsh-auth",
            "fenix-dsh-chat-polish": f"link:{old_abs}/fenix-dsh-chat-polish",
        })
        import shutil as _shutil
        _shutil.rmtree(old_root)  # 旧根已被历史清理 → 悬空 link
        dsh_calls = []
        ctx = self._ctx(sandbox, old_root, zzip, dsh_calls)
        result = update_plugins(ctx)
        assert result["status"] == "success"  # 重注册照常（新根在盘）
        assert result["new_plugins"]["registered"] == []
        assert result["new_plugins"]["failed"] == []
        assert any("旧版本根缺失，无法判定新发布插件" in ln
                   for ln in result["detail"].split("；"))


class TestVerifyExports:
    def test_missing_paths_listed(self, tmp_path):
        pdir = tmp_path / "plug"
        pdir.mkdir()
        (pdir / "package.json").write_text(json.dumps({
            "exports": {"import": "./lib/index.js", "types": "./index.d.ts"},
        }), encoding="utf-8")
        missing = verify_plugin_exports(pdir)
        assert sorted(missing) == ["index.d.ts", "lib/index.js"]

    def test_ok_when_files_exist(self, tmp_path):
        pdir = tmp_path / "plug"
        (pdir / "lib").mkdir(parents=True)
        (pdir / "lib" / "index.js").write_text("x", encoding="utf-8")
        (pdir / "package.json").write_text(json.dumps({
            "exports": {"import": "./lib/index.js"},
        }), encoding="utf-8")
        assert verify_plugin_exports(pdir) == []


# ── 2.7 CLI 三子命令退出码 ────────────────────────────────────────────


class TestCli:
    def _run_cli(self, argv, env_home=None):
        env = dict(os.environ)
        if env_home:
            env["FENIX_HOME"] = str(env_home)
        return subprocess.run(
            [sys.executable, str(BIN_DIR / "fenix_update.py"), *argv],
            capture_output=True, text=True, env=env, timeout=60)

    def test_status_no_record_exit_ok(self, tmp_path):
        r = self._run_cli(["status"], env_home=tmp_path)
        assert r.returncode == 0
        assert "尚无更新检查记录" in r.stdout

    def test_status_json_with_record(self, tmp_path):
        update_dir = tmp_path / ".fenix" / "update"
        update_dir.mkdir(parents=True)
        (update_dir / "status.json").write_text(json.dumps({
            "framework": {"form": "artifact", "local_version": "v0.1.7",
                          "remote_version": "v0.1.8", "update_available": True},
            "plugins": {}, "last_check_at": "2026-01-01T00:00:00Z",
            "apply": {"phase": "idle"},
        }), encoding="utf-8")
        r = self._run_cli(["status", "--json"], env_home=tmp_path)
        assert r.returncode == 0
        payload = json.loads(r.stdout)
        assert payload["framework"]["update_available"] is True

    def test_help_zero(self):
        r = self._run_cli(["--help"])
        assert r.returncode == 0


class TestCliExitCodes:
    """CLI 退出码语义（进程内直调 main，引擎函数 monkeypatch 控制分支）。"""

    @classmethod
    def setup_class(cls):
        if str(BIN_DIR) not in sys.path:
            sys.path.insert(0, str(BIN_DIR))
        import fenix_update  # noqa: F401 — 装载 CLI 模块

        cls.cli = fenix_update

    def test_check_success_with_update(self, monkeypatch, capsys):
        import core.self_update as su

        monkeypatch.setattr(su, "run_check", lambda *a, **k: {
            "framework": {"form": "artifact", "local_version": "v0.1.7",
                          "remote_version": "v0.1.8", "update_available": True},
            "plugins": {}, "last_error": None,
        })
        assert self.cli.main(["check"]) == self.cli.EXIT_OK

    def test_check_no_update(self, monkeypatch, capsys):
        import core.self_update as su

        monkeypatch.setattr(su, "run_check", lambda *a, **k: {
            "framework": {"form": "artifact", "local_version": "v0.1.7",
                          "remote_version": "v0.1.7", "update_available": False},
            "plugins": {}, "last_error": None,
        })
        assert self.cli.main(["check"]) == self.cli.EXIT_NO_UPDATE

    def test_check_failure(self, monkeypatch, capsys):
        import core.self_update as su

        monkeypatch.setattr(su, "run_check", lambda *a, **k: {
            "framework": {}, "plugins": {}, "last_error": "GitHub API 限流",
        })
        assert self.cli.main(["check"]) == self.cli.EXIT_FAILURE

    def test_apply_source_form_rejected(self, monkeypatch, capsys):
        import core.self_update as su
        from core.self_update import LocalVersion

        monkeypatch.setattr(su, "read_framework_version",
                            lambda *a, **k: LocalVersion(None, "source"))
        assert self.cli.main(["apply"]) == self.cli.EXIT_FAILURE

    def test_apply_no_update(self, monkeypatch, capsys):
        import core.self_update as su
        from core.self_update import LocalVersion

        monkeypatch.setattr(su, "read_framework_version",
                            lambda *a, **k: LocalVersion("v0.1.7", "artifact"))
        monkeypatch.setattr(su, "read_status", lambda *a, **k: {})
        assert self.cli.main(["apply"]) == self.cli.EXIT_NO_UPDATE

    def test_apply_accepted(self, monkeypatch, capsys):
        import core.self_update as su
        import core.self_update_apply as sua
        from core.self_update import LocalVersion

        monkeypatch.setattr(su, "read_framework_version",
                            lambda *a, **k: LocalVersion("v0.1.7", "artifact"))
        monkeypatch.setattr(su, "read_status", lambda *a, **k: {
            "framework": {"update_available": True}})
        monkeypatch.setattr(sua, "spawn_apply",
                            lambda **k: {"ok": True, "pid": 1})
        assert self.cli.main(["apply"]) == self.cli.EXIT_OK

    def test_apply_conflict_failure(self, monkeypatch, capsys):
        import core.self_update as su
        import core.self_update_apply as sua
        from core.self_update import LocalVersion

        monkeypatch.setattr(su, "read_framework_version",
                            lambda *a, **k: LocalVersion("v0.1.7", "artifact"))
        monkeypatch.setattr(su, "read_status", lambda *a, **k: {
            "framework": {"update_available": True}})
        monkeypatch.setattr(sua, "spawn_apply",
                            lambda **k: {"ok": False, "conflict": True,
                                         "error": "已有更新编排进行中"})
        assert self.cli.main(["apply"]) == self.cli.EXIT_FAILURE


class _HeaderResp:
    """带响应头的流式假响应（Content-Length 进度断言用）。"""

    def __init__(self, payload: bytes, headers=None):
        self._payload = payload
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, size=-1):
        if not self._payload:
            return b""
        chunk, self._payload = self._payload[:size], self._payload[size:]
        return chunk


class TestDownloadProgress:
    """下载进度写面（progress.json）：字节/总数/阶段与终态清理。"""

    def _patch_urlopen(self, monkeypatch, outcomes):
        calls = {"n": 0}

        def fake_build_opener(proxy=""):
            return _StubOpener(outcomes, calls)

        import core.self_update as self_update_mod
        monkeypatch.setattr(self_update_mod, "_build_opener", fake_build_opener)
        monkeypatch.setattr(time, "sleep", lambda s: None)
        return calls

    def _writer(self, tmp_path):
        from core.self_update_apply import UpdateProgressWriter
        return UpdateProgressWriter(tmp_path / "progress.json")

    def test_bytes_total_percent_recorded(self, tmp_path, monkeypatch):
        payload = b"x" * (256 * 1024 + 100)  # 两个 chunk
        self._patch_urlopen(monkeypatch, [
            _HeaderResp(payload, headers={"Content-Length": str(len(payload))}),
        ])
        from core.self_update_apply import _download_file
        w = self._writer(tmp_path)
        dest = tmp_path / "dl" / "asset.tar.gz"
        _download_file("https://github.com/x/y/releases/download/v/a.gz",
                       dest, progress=w)
        raw = json.loads((tmp_path / "progress.json").read_text())
        assert raw["asset"] == "asset.tar.gz"
        assert raw["stage"] == "download"
        assert raw["downloaded"] == len(payload)
        assert raw["total"] == len(payload)
        assert raw["percent"] == 100.0
        assert raw["attempt"] == 1
        assert raw["updated_at"]

    def test_unknown_length_degrades_to_null_percent(self, tmp_path, monkeypatch):
        payload = b"y" * 5000
        self._patch_urlopen(monkeypatch, [_HeaderResp(payload)])  # 无 Content-Length
        from core.self_update_apply import _download_file
        dest = tmp_path / "dl" / "asset.tar.gz"
        _download_file("https://github.com/x/y/releases/download/v/a.gz",
                       dest, progress=self._writer(tmp_path))
        raw = json.loads((tmp_path / "progress.json").read_text())
        assert raw["downloaded"] == len(payload)
        assert raw["total"] is None
        assert raw["percent"] is None

    def test_attempt_counter_resets_progress(self, tmp_path, monkeypatch):
        import socket
        payload = b"z" * 1000
        self._patch_urlopen(monkeypatch, [
            socket.timeout("The read operation timed out"),
            _HeaderResp(payload, headers={"Content-Length": str(len(payload))}),
        ])
        from core.self_update_apply import _download_file
        dest = tmp_path / "dl" / "asset.tar.gz"
        _download_file("https://github.com/x/y/releases/download/v/a.gz",
                       dest, progress=self._writer(tmp_path))
        raw = json.loads((tmp_path / "progress.json").read_text())
        assert raw["attempt"] == 2
        assert raw["downloaded"] == len(payload)

    def test_verify_failure_keeps_progress_file(self, tmp_path, monkeypatch):
        payload = b"q" * 64
        self._patch_urlopen(monkeypatch, [
            _HeaderResp(payload, headers={"Content-Length": str(len(payload))}),
        ])
        from core.self_update_apply import download_and_verify
        rel = FakeRelease(repo="fenixsoft/fenix-harness", tag_name="v9.9.9",
                          assets={"asset.tar.gz": "https://github.com/x/y/releases/download/v9.9.9/asset.tar.gz",
                                  "asset.sha256": "https://github.com/x/y/releases/download/v9.9.9/asset.sha256"})
        bad_sha = "0" * 64

        def fake_http_get(url, headers=None, timeout_s=30.0):
            return 200, f"{bad_sha}  asset.tar.gz\n".encode()

        with pytest.raises(ApplyError) as ei:
            download_and_verify(rel, "asset.tar.gz", tmp_path / "dl",
                                http_get=fake_http_get,
                                progress=self._writer(tmp_path))
        assert ei.value.stage == "verify"
        raw = json.loads((tmp_path / "progress.json").read_text())
        assert raw["stage"] == "verify"
        assert raw["asset"] == "asset.tar.gz"

    def test_verify_success_deletes_progress_file(self, tmp_path, monkeypatch):
        import hashlib
        payload = b"ok-bytes"
        good_sha = hashlib.sha256(payload).hexdigest()
        self._patch_urlopen(monkeypatch, [
            _HeaderResp(payload, headers={"Content-Length": str(len(payload))}),
        ])
        from core.self_update_apply import download_and_verify
        rel = FakeRelease(repo="fenixsoft/fenix-harness", tag_name="v9.9.9",
                          assets={"asset.tar.gz": "https://github.com/x/y/releases/download/v9.9.9/asset.tar.gz",
                                  "asset.sha256": "https://github.com/x/y/releases/download/v9.9.9/asset.sha256"})

        def fake_http_get(url, headers=None, timeout_s=30.0):
            return 200, f"{good_sha}  asset.tar.gz\n".encode()

        out = download_and_verify(rel, "asset.tar.gz", tmp_path / "dl",
                                  http_get=fake_http_get,
                                  progress=self._writer(tmp_path))
        assert out.read_bytes() == payload
        assert not (tmp_path / "progress.json").exists()

    def test_finish_is_idempotent(self, tmp_path):
        from core.self_update_apply import UpdateProgressWriter
        w = UpdateProgressWriter(tmp_path / "progress.json")
        w.start("a.gz", 10)
        assert (tmp_path / "progress.json").exists()
        w.finish()
        w.finish()  # 缺席再次删除不报错
        assert not (tmp_path / "progress.json").exists()


class TestChannelFallback:
    """双通道下载（2026-11-28 默认镜像通道）：镜像优先、直连兜底。"""

    # sha256 硬门是真的：期望值必须等于下载载荷的真实哈希
    GOOD_SHA = hashlib.sha256(b"payload").hexdigest()

    @staticmethod
    def _rel():
        return FakeRelease(
            repo="fenixsoft/fenix-harness", tag_name="v9.9.9",
            assets={"a.bin": "https://github.com/o/r/releases/download/v9.9.9/a.bin",
                    "a.bin.sha256": "https://github.com/o/r/releases/download/v9.9.9/a.bin.sha256"})

    @staticmethod
    def _sha_http():
        def fake_http_get(url, headers=None, timeout_s=30.0):
            return 200, f"{TestChannelFallback.GOOD_SHA}  a.bin\n".encode()
        return fake_http_get

    def test_mirror_fails_direct_fallback_succeeds(self, tmp_path):
        """镜像通道失败 → 直连兜底成功；URL 顺序 = [镜像, 官方]。"""
        seen = []

        def download_impl(url, dest):
            seen.append(url)
            if len(seen) == 1:
                raise ApplyError("download", "mirror 通道失败")
            dest.write_bytes(b"payload")

        from core.self_update_apply import download_and_verify
        out = download_and_verify(
            self._rel(), "a.bin", tmp_path / "dl",
            mirror="https://m.example.com", http_get=self._sha_http(),
            download_impl=download_impl)
        assert out.read_bytes() == b"payload"
        assert seen == [
            "https://m.example.com/o/r/releases/download/v9.9.9/a.bin",
            "https://github.com/o/r/releases/download/v9.9.9/a.bin",
        ]

    def test_all_channels_exhausted_raises_download(self, tmp_path):
        calls = []

        def download_impl(url, dest):
            calls.append(url)
            raise ApplyError("download", f"down: {url}")

        from core.self_update_apply import download_and_verify
        with pytest.raises(ApplyError) as ei:
            download_and_verify(
                self._rel(), "a.bin", tmp_path / "dl",
                mirror="https://m.example.com", http_get=self._sha_http(),
                download_impl=download_impl)
        assert ei.value.stage == "download"
        assert "双通道" in str(ei.value)
        assert "update.mirror" in str(ei.value)
        # 每通道一次（download_impl 面不套 _download_file 重试）
        assert len(calls) == 2
        assert not (tmp_path / "dl" / "a.bin").exists()

    def test_explicit_official_skips_mirror(self, tmp_path):
        """显式官方（mirror=""）仅直连通道，不静默绕道镜像。"""
        seen = []

        def download_impl(url, dest):
            seen.append(url)
            dest.write_bytes(b"payload")

        from core.self_update_apply import download_and_verify
        download_and_verify(
            self._rel(), "a.bin", tmp_path / "dl",
            mirror="", http_get=self._sha_http(), download_impl=download_impl)
        assert seen == ["https://github.com/o/r/releases/download/v9.9.9/a.bin"]

    def test_sha256_fetch_channel_fallback(self, tmp_path):
        """sha256 资产同样双通道：镜像通道失败 → 直连取回。"""
        from core.self_update_apply import _fetch_expected_sha256
        seen = []

        def fake_http_get(url, headers=None, timeout_s=30.0):
            seen.append(url)
            if "m.example.com" in url:
                raise OSError("mirror sha fetch failed")
            return 200, f"{TestChannelFallback.GOOD_SHA}  a.bin\n".encode()

        got = _fetch_expected_sha256(
            self._rel(), "a.bin", mirror="https://m.example.com",
            http_get=fake_http_get)
        assert got == TestChannelFallback.GOOD_SHA
        assert seen[0].startswith("https://m.example.com/")
        assert seen[1].startswith("https://github.com/")


class TestDownloadHardening:
    """下载加固（2026-11-28 客户端实证两形态）：干净截断与慢速滴流。"""

    def _patch_urlopen(self, monkeypatch, outcomes):
        calls = {"n": 0}

        def fake_build_opener(proxy=""):
            return _StubOpener(outcomes, calls)

        import core.self_update as self_update_mod
        monkeypatch.setattr(self_update_mod, "_build_opener", fake_build_opener)
        monkeypatch.setattr(time, "sleep", lambda s: None)
        return calls

    def test_clean_truncation_retries_via_size_assert(self, tmp_path, monkeypatch):
        """Content-Length 已知时 EOF 短读判截断进重试（不等 sha256 拦）。"""
        full = b"full-payload-bytes"
        dest = tmp_path / "dl" / "a.gz"
        calls = self._patch_urlopen(monkeypatch, [
            _HeaderResp(full[:5], headers={"Content-Length": str(len(full))}),
            _HeaderResp(full, headers={"Content-Length": str(len(full))}),
        ])
        from core.self_update_apply import _download_file
        out = _download_file("https://github.com/x/y/releases/download/v/a.gz", dest)
        assert out.read_bytes() == full
        assert calls["n"] == 2

    def test_truncation_exhausted_raises_download_stage(self, tmp_path, monkeypatch):
        dest = tmp_path / "dl" / "a.gz"
        self._patch_urlopen(monkeypatch, [
            _HeaderResp(b"abc", headers={"Content-Length": "100"}),
        ])
        from core.self_update_apply import _download_file
        with pytest.raises(ApplyError) as ei:
            _download_file("https://github.com/x/y/releases/download/v/a.gz", dest)
        assert ei.value.stage == "download"
        assert not dest.exists()

    def test_wall_clock_deadline_cuts_slow_drip(self, tmp_path, monkeypatch):
        """socket 空闲超时不触发的慢速滴流，由墙钟硬上限切进重试。"""
        import itertools
        monotonic_values = iter([0.0, 10 ** 9])  # attempt1: deadline=0+600，读循环即超限

        def fake_monotonic():
            return next(itertools.chain(monotonic_values, itertools.repeat(0.0)))

        monkeypatch.setattr(time, "monotonic", fake_monotonic)
        payload = b"drip"
        calls = self._patch_urlopen(monkeypatch, [
            _HeaderResp(payload, headers={"Content-Length": str(len(payload))}),
            _HeaderResp(payload, headers={"Content-Length": str(len(payload))}),
        ])
        from core.self_update_apply import _download_file
        dest = tmp_path / "dl" / "a.gz"
        out = _download_file("https://github.com/x/y/releases/download/v/a.gz", dest)
        assert out.read_bytes() == payload
        assert calls["n"] == 2


class TestWindowsDashboardHosting:
    """Windows NSSM/sc dashboard 承载兜底（2026-11-28 用户实证：自建 NSSM
    服务工作目录=旧框架根，不停导致换装 rename 句柄锁失败）。"""

    def test_windows_probe_fallback_in_collect(self, monkeypatch):
        import core.self_update_apply as sua
        import core.systemd_hosting as sh

        monkeypatch.setattr(sh, "systemctl_available", lambda: False)
        calls = {"n": 0}

        def fake_installed(service=sh.DASHBOARD_WINDOWS_SERVICE):
            calls["n"] += 1
            return True

        monkeypatch.setattr(sh, "windows_service_installed", fake_installed)
        monkeypatch.setattr(sh, "windows_service_active", lambda service=None: True)
        # pal D 组 daemon 判定走注入缝外的真实 pal——沙箱路径无服务，异常吞掉
        daemon_roots, dashboard = sua.collect_hosted_targets([])
        assert dashboard is True
        assert calls["n"] == 1

    def test_systemd_hit_skips_windows_probe(self, monkeypatch):
        import core.self_update_apply as sua
        import core.systemd_hosting as sh

        monkeypatch.setattr(sh, "systemctl_available", lambda: True)
        monkeypatch.setattr(sh, "unit_installed", lambda unit: True)
        monkeypatch.setattr(sh, "unit_active", lambda unit: True)
        probe = {"n": 0}

        def fail_probe(service=None):
            probe["n"] += 1
            raise AssertionError("systemd 命中后不应再探测 Windows 服务")

        monkeypatch.setattr(sh, "windows_service_installed", fail_probe)
        _, dashboard = sua.collect_hosted_targets([])
        assert dashboard is True
        assert probe["n"] == 0

    def test_stop_start_units_platform_dispatch(self, monkeypatch):
        import core.platform.api as pal
        import core.self_update_apply as sua
        import core.systemd_hosting as sh

        ops = []
        monkeypatch.setattr(sh, "windows_service_stop",
                            lambda service=None: ops.append("sc-stop"))
        monkeypatch.setattr(sh, "windows_service_start",
                            lambda service=None: ops.append("sc-start"))
        monkeypatch.setattr(sh, "windows_service_wait_stopped",
                            lambda service=None, timeout_s=30.0,
                            poll_interval=0.5: ops.append("sc-wait-stopped")
                            or True)
        monkeypatch.setattr(sh, "stop_unit_no_block",
                            lambda unit: ops.append(f"systemd-stop:{unit}"))
        monkeypatch.setattr(sh, "start_unit_no_block",
                            lambda unit: ops.append(f"systemd-start:{unit}"))

        monkeypatch.setattr(pal, "IS_WINDOWS", True)
        assert sua._default_stop_units([], True) == {"errors": []}
        assert sua._default_start_units([], True) == {"errors": []}
        monkeypatch.setattr(pal, "IS_WINDOWS", False)
        assert sua._default_stop_units([], True) == {"errors": []}
        assert sua._default_start_units([], True) == {"errors": []}
        assert ops == ["sc-stop", "sc-wait-stopped", "sc-start",
                       "systemd-stop:fenix-dashboard.service",
                       "systemd-start:fenix-dashboard.service"]

    def test_sc_query_text_parsing(self, monkeypatch):
        import subprocess
        import core.systemd_hosting as sh

        def fake_sc(args, timeout=15):
            return subprocess.CompletedProcess(
                ["sc", *args], 0,
                stdout="STATE              : 4  RUNNING\n", stderr="")

        monkeypatch.setattr(sh, "_run_sc", fake_sc)
        monkeypatch.setattr(sh.pal, "IS_WINDOWS", True)
        assert sh.windows_service_installed() is True
        assert sh.windows_service_active() is True

        def fake_sc_pending(args, timeout=15):
            return subprocess.CompletedProcess(
                ["sc", *args], 0,
                stdout="STATE              : 3  STOP_PENDING\n", stderr="")

        monkeypatch.setattr(sh, "_run_sc", fake_sc_pending)
        assert sh.windows_service_active() is False

        def fake_sc_missing(args, timeout=15):
            return subprocess.CompletedProcess(["sc", *args], 1060, stdout="", stderr="failed")

        monkeypatch.setattr(sh, "_run_sc", fake_sc_missing)
        assert sh.windows_service_installed() is False
        assert sh.windows_service_active() is False

    def test_non_windows_gates_short_circuit(self, monkeypatch):
        import subprocess
        import core.systemd_hosting as sh

        monkeypatch.setattr(sh.pal, "IS_WINDOWS", False)
        boomed = {"n": 0}

        def boom(args, timeout=15):
            boomed["n"] += 1
            raise AssertionError("非 Windows 不应触达 sc")

        monkeypatch.setattr(sh, "_run_sc", boom)
        assert sh.windows_service_installed() is False
        assert sh.windows_service_active() is False
        sh.windows_service_stop()   # no-op，不触 sc
        sh.windows_service_start()  # no-op，不触 sc
        assert boomed["n"] == 0


class TestDesktopRebind:
    """rebind_desktop_profile（v0.2.20）：§12.4 手动半步一键化的引擎侧。"""

    def _fixture(self, sb, extra_new=(), plain_new=(), with_assembly=True):
        """desktop profile（link 指向旧 v0.1.2 根）+ 已就位新 v0.1.3 根。

        with_assembly=True 时 desktop package.json 带 dsh.profile.bundles
        数组、cordis.patch.yml 带既有 insert 条目（装配三件套完整形态）。
        """
        plugins_parent = sb["tmp"] / "tools"
        old_root = plugins_parent / "dsh-plugins-v0.1.2"
        new_root = plugins_parent / "dsh-plugins-v0.1.3"
        for root in (old_root, new_root):
            for plug in ("fenix-dsh-auth", "fenix-dsh-chat-polish"):
                pdir = root / plug
                pdir.mkdir(parents=True, exist_ok=True)
                (pdir / "package.json").write_text(json.dumps({
                    "name": plug, "exports": {"import": "./lib/index.js"},
                }), encoding="utf-8")
                (pdir / "lib").mkdir(exist_ok=True)
                (pdir / "lib" / "index.js").write_text(
                    "module.exports={};", encoding="utf-8")
        for plug, bundle in ([(p, True) for p in extra_new]
                             + [(p, False) for p in plain_new]):
            pdir = new_root / plug
            pdir.mkdir(parents=True)
            pkg = {"name": plug, "exports": {"import": "./lib/index.js"}}
            if bundle:
                pkg["dsh.bundle"] = {"entry": "./lib/index.js"}
            (pdir / "package.json").write_text(json.dumps(pkg), encoding="utf-8")
            (pdir / "lib").mkdir()
            (pdir / "lib" / "index.js").write_text(
                "module.exports={};", encoding="utf-8")
        old_abs = old_root.resolve()
        assembly = ({"dsh": {"profile": {"bundles": ["fenix-dsh-bundle"]}}}
                    if with_assembly else None)
        desktop = _write_profile(sb["profiles_dir"], "desktop", {
            "fenix-dsh-auth": f"link:{old_abs}/fenix-dsh-auth",
            "fenix-dsh-chat-polish": f"link:{old_abs}/fenix-dsh-chat-polish",
            "dsh-plugin-loopback-trust": "link:/opt/other/loopback-trust",
        }, extra_payload=assembly)
        if with_assembly:
            _write_profile_patch(sb["profiles_dir"], "desktop",
                                 "# 既有 patch 条目\n- insert:\n"
                                 "    - id: dsh-plugin-loopback-trust\n"
                                 "      name: dsh-plugin-loopback-trust\n")
        return desktop, old_root, new_root.resolve()

    def test_rebind_junction_fallback_without_pnpm(self, sandbox, monkeypatch):
        """pnpm 全域不可得 → 按 link 清单手工重建 node_modules 指向。

        2026-11-30 客户端实测：desktop package.json link 已改写但 pnpm 不在
        编排服务进程 PATH → 挂接 soft-fail。兜底重建后 exports 由
        verify_plugin_exports 收口，挂接应整轮 success。
        """
        import core.self_update_apply as sua
        desktop, old_root, new_root = self._fixture(sandbox)
        monkeypatch.setattr(sua, "_run_pnpm_default",
                            lambda args, cwd: (
                                1, "", "pnpm 未找到（已探测: PATH）"))
        result = rebind_desktop_profile(
            profiles_dir=sandbox["profiles_dir"])
        assert result["status"] == "success"
        deps = json.loads((desktop / "package.json").read_text(
            encoding="utf-8"))["dependencies"]
        # node_modules 指向已重建到新根
        link = desktop / "node_modules" / "fenix-dsh-auth"
        assert link.is_symlink() or link.exists()
        assert Path(link.resolve()).parent == new_root / "fenix-dsh-auth" or \
            Path(os.path.realpath(str(link))) == (new_root / "fenix-dsh-auth")
        assert deps["fenix-dsh-auth"].startswith("link:")

    def test_pnpm_discovery_uses_fallback_path(self, sandbox, monkeypatch):
        """PATH 无 pnpm 时探测常用安装落点（LOCALAPPDATA/pnpm/pnpm.exe 等）。"""
        import core.self_update_apply as sua
        calls = []

        def fake_run(argv, **kw):
            calls.append(argv)
            return _SubprocessResult(0, "", "")

        class _SubprocessResult:
            def __init__(self, rc, out, err):
                self.returncode, self.stdout, self.stderr = rc, out, err

        monkeypatch.setattr(sua.shutil, "which", lambda name: None)
        fake_pnpm = sandbox["tmp"] / "LocalAppData" / "pnpm" / "pnpm.exe"
        fake_pnpm.parent.mkdir(parents=True)
        fake_pnpm.write_text("", encoding="utf-8")
        monkeypatch.setenv("LOCALAPPDATA", str(fake_pnpm.parent.parent))
        monkeypatch.setattr(sua.subprocess, "run", fake_run)
        rc, out, err = sua._run_pnpm_default(["install"], cwd=".")
        assert rc == 0
        assert calls and calls[0][0] == str(fake_pnpm)

    def test_rebind_success(self, sandbox):
        desktop, old_root, new_root = self._fixture(sandbox)
        calls = []
        result = rebind_desktop_profile(
            profiles_dir=sandbox["profiles_dir"],
            pnpm_runner=lambda argv, cwd: (
                calls.append((argv, cwd)), (0, "", ""))[1])
        assert result["status"] == "success"
        assert result["version"] == "v0.1.3"
        deps = json.loads((desktop / "package.json").read_text(
            encoding="utf-8"))["dependencies"]
        # fenix 插件 link 重写到新根（正斜杠绝对形态）；非 fenix 零触碰
        assert deps["fenix-dsh-auth"] == f"link:{new_root}/fenix-dsh-auth".replace("\\", "/")
        assert deps["fenix-dsh-chat-polish"].replace("\\", "/") == f"link:{new_root}/fenix-dsh-chat-polish"
        assert deps["dsh-plugin-loopback-trust"] == "link:/opt/other/loopback-trust"
        # pnpm install 在 profile 目录执行
        assert len(calls) == 1 and calls[0][0] == ["install"]
        assert calls[0][1] == str(desktop.resolve())

    def test_rebind_noop_when_already_latest(self, sandbox):
        desktop, old_root, new_root = self._fixture(sandbox)
        pkg = desktop / "package.json"
        payload = json.loads(pkg.read_text(encoding="utf-8"))
        payload["dependencies"]["fenix-dsh-auth"] = (
            f"link:{new_root}/fenix-dsh-auth")
        payload["dependencies"]["fenix-dsh-chat-polish"] = (
            f"link:{new_root}/fenix-dsh-chat-polish")
        pkg.write_text(json.dumps(payload), encoding="utf-8")
        # node_modules 指向已正确 → 真 noop（缺失/失配会被重建，不再 noop）
        nm = desktop / "node_modules"
        nm.mkdir(exist_ok=True)
        for plug in ("fenix-dsh-auth", "fenix-dsh-chat-polish"):
            os.symlink(str(Path(str(new_root)) / plug), str(nm / plug))
        result = rebind_desktop_profile(
            profiles_dir=sandbox["profiles_dir"],
            pnpm_runner=lambda argv, cwd: (_ for _ in ()).throw(
                AssertionError("noop must not run pnpm")))
        assert result["status"] == "noop"

    def test_rebind_rebuilds_stale_junctions(self, sandbox):
        """link 已指向最新根但 node_modules 仍指旧根（上一轮 pnpm 失败残留）
        → 不再 noop（否则旧根清理后桌面 link 悬空），重建后按 success 收口。
        """
        import core.self_update_apply as sua
        desktop, old_root, new_root = self._fixture(sandbox)
        pkg = desktop / "package.json"
        payload = json.loads(pkg.read_text(encoding="utf-8"))
        for plug in ("fenix-dsh-auth", "fenix-dsh-chat-polish"):
            payload["dependencies"][plug] = f"link:{new_root}/{plug}"
        pkg.write_text(json.dumps(payload), encoding="utf-8")
        # junctions 仍指旧根（dangling-on-cleanup 形态）
        nm = desktop / "node_modules"
        nm.mkdir(exist_ok=True)
        for plug in ("fenix-dsh-auth", "fenix-dsh-chat-polish"):
            os.symlink(str(old_root.resolve() / plug), str(nm / plug))

        calls = []
        result = rebind_desktop_profile(
            profiles_dir=sandbox["profiles_dir"],
            pnpm_runner=lambda argv, cwd: (
                calls.append(argv), (0, "", ""))[1])
        assert result["status"] == "success"
        assert "已重建" in result["detail"]
        assert calls  # pnpm 被调起重建失配指向（真实重建由 pnpm 完成）

    def test_rebind_rebuilds_stale_junctions_without_pnpm(self, sandbox,
                                                          monkeypatch):
        """同上，且 pnpm 全域不可得 → junction 手工兜底路径同样收口 success。"""
        import core.self_update_apply as sua
        desktop, old_root, new_root = self._fixture(sandbox)
        pkg = desktop / "package.json"
        payload = json.loads(pkg.read_text(encoding="utf-8"))
        payload["dependencies"]["fenix-dsh-auth"] = f"link:{new_root}/fenix-dsh-auth"
        pkg.write_text(json.dumps(payload), encoding="utf-8")
        nm = desktop / "node_modules" / "fenix-dsh-auth"
        nm.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(str(old_root.resolve() / "fenix-dsh-auth"), str(nm))
        monkeypatch.setattr(sua, "_run_pnpm_default",
                            lambda args, cwd: (
                                1, "", "pnpm 未找到（已探测: PATH）"))
        result = rebind_desktop_profile(
            profiles_dir=sandbox["profiles_dir"])
        assert result["status"] == "success"
        assert Path(os.path.realpath(str(nm))) == new_root / "fenix-dsh-auth"

    def test_rebind_absent(self, sandbox):
        result = rebind_desktop_profile(
            profiles_dir=sandbox["profiles_dir"],
            pnpm_runner=lambda argv, cwd: (0, "", ""))
        assert result["status"] == "absent"

    def test_rebind_dangling_old_root(self, sandbox):
        # 旧根已被编排清理（desktop-only 客户端 v0.2.19 之前的行为）——
        # 按目录名形态匹配仍可重写到新根
        desktop, old_root, new_root = self._fixture(sandbox)
        import shutil as _shutil
        _shutil.rmtree(old_root)
        result = rebind_desktop_profile(
            profiles_dir=sandbox["profiles_dir"],
            pnpm_runner=lambda argv, cwd: (0, "", ""))
        assert result["status"] == "success"
        deps = json.loads((desktop / "package.json").read_text(
            encoding="utf-8"))["dependencies"]
        assert "dsh-plugins-v0.1.3" in deps["fenix-dsh-auth"]

    def test_rebind_no_new_root(self, sandbox):
        # 盘上无任何 dsh-plugins-* 版本根（编排未就位/整树被清）→ 明确失败
        desktop, old_root, new_root = self._fixture(sandbox)
        import shutil as _shutil
        _shutil.rmtree(new_root)
        _shutil.rmtree(old_root)
        result = rebind_desktop_profile(
            profiles_dir=sandbox["profiles_dir"],
            pnpm_runner=lambda argv, cwd: (0, "", ""))
        assert result["status"] == "failed"
        assert "新版本根" in result["detail"]

    def test_rebind_pnpm_failure_reports(self, sandbox):
        desktop, old_root, new_root = self._fixture(sandbox)
        result = rebind_desktop_profile(
            profiles_dir=sandbox["profiles_dir"],
            pnpm_runner=lambda argv, cwd: (1, "", "pnpm boom"))
        assert result["status"] == "failed"
        assert "pnpm install 失败" in result["detail"]

    # ── desktop 补新插件条目（add-auto-register-new-plugins D5）─────────

    NEW_PLUGIN = "fenix-dsh-pinned-tabs"

    def test_desktop_new_bundle_plugin_assembly_appended(self, sandbox):
        """bundle 型新插件：dependencies link + dsh.profile.bundles 数组条目
        被追加；不进 cordis.patch.yml insert（禁入防双重装载）。"""
        desktop, old_root, new_root = self._fixture(
            sandbox, extra_new=(self.NEW_PLUGIN,))
        result = rebind_desktop_profile(
            profiles_dir=sandbox["profiles_dir"],
            pnpm_runner=lambda argv, cwd: (0, "", ""))
        assert result["status"] == "success"
        payload = json.loads((desktop / "package.json").read_text(
            encoding="utf-8"))
        deps = payload["dependencies"]
        assert deps[self.NEW_PLUGIN].replace("\\", "/") == \
            f"link:{new_root}/{self.NEW_PLUGIN}"
        assert payload["dsh"]["profile"]["bundles"] == [
            "fenix-dsh-bundle", self.NEW_PLUGIN]
        patch = (desktop / "cordis.patch.yml").read_text(encoding="utf-8")
        assert self.NEW_PLUGIN not in patch  # bundle 型禁入 insert
        assert "- id: dsh-plugin-loopback-trust" in patch  # 既有条目保留

    def test_desktop_new_plain_plugin_insert_appended(self, sandbox):
        """plain 型新插件：dependencies link + cordis.patch.yml insert 条目
        被追加；不进 bundles 数组。"""
        plain_name = "fenix-dsh-notes"
        desktop, old_root, new_root = self._fixture(
            sandbox, plain_new=(plain_name,))
        result = rebind_desktop_profile(
            profiles_dir=sandbox["profiles_dir"],
            pnpm_runner=lambda argv, cwd: (0, "", ""))
        assert result["status"] == "success"
        payload = json.loads((desktop / "package.json").read_text(
            encoding="utf-8"))
        assert payload["dependencies"][plain_name].replace("\\", "/") == \
            f"link:{new_root}/{plain_name}"
        assert payload["dsh"]["profile"]["bundles"] == ["fenix-dsh-bundle"]
        patch = (desktop / "cordis.patch.yml").read_text(encoding="utf-8")
        assert f"- id: {plain_name}" in patch
        assert f"name: {plain_name}" in patch

    def test_desktop_append_idempotent(self, sandbox):
        """重复执行不产生重复条目（deps / bundles / insert 按 id 去重）。"""
        desktop, old_root, new_root = self._fixture(
            sandbox, extra_new=(self.NEW_PLUGIN,))
        kwargs = dict(profiles_dir=sandbox["profiles_dir"],
                      pnpm_runner=lambda argv, cwd: (0, "", ""))
        assert rebind_desktop_profile(**kwargs)["status"] == "success"
        payload1 = json.loads((desktop / "package.json").read_text(
            encoding="utf-8"))
        patch1 = (desktop / "cordis.patch.yml").read_text(encoding="utf-8")
        assert rebind_desktop_profile(**kwargs)["status"] == "success"
        payload2 = json.loads((desktop / "package.json").read_text(
            encoding="utf-8"))
        patch2 = (desktop / "cordis.patch.yml").read_text(encoding="utf-8")
        assert payload2["dsh"]["profile"]["bundles"].count(self.NEW_PLUGIN) == 1
        assert list(payload2["dependencies"].keys()) == list(
            payload1["dependencies"].keys())
        assert patch2 == patch1

    def test_desktop_missing_old_root_no_append(self, sandbox):
        """旧根缺失：跳过追加不报错，既有重写流程不受影响。"""
        desktop, old_root, new_root = self._fixture(
            sandbox, extra_new=(self.NEW_PLUGIN,))
        import shutil as _shutil
        _shutil.rmtree(old_root)  # 差集基线根不在盘 → 不追加
        result = rebind_desktop_profile(
            profiles_dir=sandbox["profiles_dir"],
            pnpm_runner=lambda argv, cwd: (0, "", ""))
        assert result["status"] == "success"
        payload = json.loads((desktop / "package.json").read_text(
            encoding="utf-8"))
        assert self.NEW_PLUGIN not in payload["dependencies"]
        assert payload["dsh"]["profile"]["bundles"] == ["fenix-dsh-bundle"]

    def test_desktop_already_latest_appends_new_plugin(self, sandbox):
        """desktop 已指向最新根但缺新插件（挂接后、补条目前中断）：回落盘上
        更旧根做差集补条目，junction 重建后 success。"""
        import core.self_update_apply as sua
        desktop, old_root, new_root = self._fixture(
            sandbox, extra_new=(self.NEW_PLUGIN,))
        pkg = desktop / "package.json"
        payload = json.loads(pkg.read_text(encoding="utf-8"))
        for plug in ("fenix-dsh-auth", "fenix-dsh-chat-polish"):
            payload["dependencies"][plug] = f"link:{new_root}/{plug}"
        pkg.write_text(json.dumps(payload), encoding="utf-8")
        nm = desktop / "node_modules"
        nm.mkdir(exist_ok=True)
        for plug in ("fenix-dsh-auth", "fenix-dsh-chat-polish"):
            os.symlink(str(new_root / plug), str(nm / plug))
        result = rebind_desktop_profile(
            profiles_dir=sandbox["profiles_dir"],
            pnpm_runner=lambda argv, cwd: (0, "", ""))
        assert result["status"] == "success"
        payload = json.loads((desktop / "package.json").read_text(
            encoding="utf-8"))
        assert payload["dependencies"][self.NEW_PLUGIN].replace("\\", "/") == \
            f"link:{new_root}/{self.NEW_PLUGIN}"
        assert payload["dsh"]["profile"]["bundles"] == [
            "fenix-dsh-bundle", self.NEW_PLUGIN]
        assert "新插件装配条目已补" in result["detail"]

    def test_plugins_cleanup_preserves_desktop_referenced_root(
            self, sandbox, monkeypatch):
        # desktop-only 客户端 + 挂接失败（v0.2.25 起挂接由编排自动执行，
        # 保留路径=挂接失败时；v0.2.20 的「检出即保留」语义已被自动挂接替代）
        import core.self_update_apply as sua
        old_root, zzip = _plugins_fixture(sandbox)
        old_abs = old_root.resolve()
        _write_profile(sandbox["profiles_dir"], "desktop", {
            "fenix-dsh-auth": f"link:{old_abs}/fenix-dsh-auth",
        })
        dsh_calls = []

        def dsh_runner(argv):
            dsh_calls.append(argv)
            return 0, "", ""

        def download_impl(url, dest):
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(zzip.read_bytes())

        monkeypatch.setattr(sua, "rebind_desktop_profile",
                            lambda *, profiles_dir, pnpm_runner=None:
                            {"status": "failed", "detail": "pnpm boom"})
        ctx = make_ctx(sandbox, http_get=fake_http_factory(plugins_zip=zzip),
                       download_impl=download_impl, dsh_runner=dsh_runner)
        result = update_plugins(ctx)
        assert result["status"] == "success"
        assert not any(a[2] == "desktop" for a in dsh_calls)
        assert old_root.exists()  # desktop 仍引用（挂接失败）→ 保留
        assert any("保留" in d for d in result["detail"].split("；"))


# ── add-update-proxy：应用侧代理透传（TDD 先红后绿）────────────────────

from test_self_update import _FakeProxy  # noqa: E402 — 夹具复用 1.1 形态


@pytest.fixture()
def fake_proxy():
    proxy = _FakeProxy()
    yield proxy
    proxy.stop()


class TestApplyProxyPassthrough:
    """应用侧网络出口经代理（add-update-proxy：假代理实证，design D8）。

    不注入 download_impl/http_get——走真实下载路径（opener 单源），断言
    假代理收到对制品 URL 主机的 CONNECT 而非直连；假代理断连的网络失败
    进既有重试链，穷尽归因 ApplyError("download")。
    """

    _RELEASE_ASSETS = {
        "fenix-harness-v0.1.8.tar.gz":
            "https://github.com/o/r/releases/download/v0.1.8/fenix-harness-v0.1.8.tar.gz",
        "fenix-harness-v0.1.8.sha256":
            "https://github.com/o/r/releases/download/v0.1.8/fenix-harness-v0.1.8.sha256",
    }

    def _release(self):
        from core.self_update import ReleaseInfo
        return ReleaseInfo(repo="fenixsoft/fenix-harness", tag_name="v0.1.8",
                           assets=dict(self._RELEASE_ASSETS))

    def test_download_and_verify_via_fake_proxy(self, tmp_path, monkeypatch,
                                                fake_proxy):
        monkeypatch.setattr(time, "sleep", lambda s: None)  # 重试退避裁剪
        from core.self_update_apply import download_and_verify

        with pytest.raises(ApplyError) as ei:
            download_and_verify(self._release(), "fenix-harness-v0.1.8.tar.gz",
                                tmp_path / "dl", proxy=fake_proxy.url)
        assert ei.value.stage == "download"
        assert "update.proxy" in str(ei.value)
        assert any("CONNECT github.com:443" in line
                   for line in fake_proxy.received)

    def test_fetch_expected_sha256_via_fake_proxy(self, fake_proxy):
        from core.self_update_apply import _fetch_expected_sha256

        with pytest.raises(ApplyError) as ei:
            _fetch_expected_sha256(self._release(), "fenix-harness-v0.1.8.tar.gz",
                                   proxy=fake_proxy.url)
        assert ei.value.stage == "verify"
        assert any("CONNECT github.com:443" in line
                   for line in fake_proxy.received)

    def test_empty_proxy_keeps_direct_path_and_never_hits_fake_proxy(
            self, tmp_path, monkeypatch, fake_proxy):
        """proxy="" 与现状逐字同语义：默认 opener 直连，绝不触假代理。"""
        monkeypatch.setattr(time, "sleep", lambda s: None)
        seen = []

        class _NoNetOpener:
            def __init__(self, proxy):
                seen.append(proxy)

            def open(self, req, timeout=None):
                import urllib.error
                raise urllib.error.URLError("no network in test")

        import core.self_update as self_update_mod
        monkeypatch.setattr(self_update_mod, "_build_opener",
                            lambda proxy="": _NoNetOpener(proxy))
        from core.self_update_apply import download_and_verify

        with pytest.raises(ApplyError) as ei:
            download_and_verify(self._release(), "fenix-harness-v0.1.8.tar.gz",
                                tmp_path / "dl", proxy="")
        assert ei.value.stage == "download"
        assert seen and all(p == "" for p in seen)
        assert fake_proxy.received == []
