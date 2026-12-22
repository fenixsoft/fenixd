"""platform-abstraction PAL 行为对齐单测。

按 core/platform/ 六组 PAL 接口组织（A 进程生命周期 / B 进程情报 /
C 文件锁 / D 托管 / E 环境用户文件系统 / F 测试基建锚点）。本文件随
W1 前置扩展先行建立（with_file_lock 三形态，tasks.md 1.1），W3 骨架
落地后补齐 A–E 组行为对齐断言（tasks.md 2.2）。

行为对齐口径（spec「Linux 行为零变化」）：每个接口断言与被平移源实现
等价的行为锚点，而非 PAL 内部实现细节。
"""
import errno
import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import fs_utils


# ══════════════════════════════════════════════════════════════════
# C 组文件锁：with_file_lock 三形态（tasks.md 1.1）
# ══════════════════════════════════════════════════════════════════


def _hold_companion_lock(target: Path):
    """在目标伴生 ``.<name>.lock`` 上另开 fd 持锁（模拟他方持锁者）。

    flock 按打开文件描述符生效：同进程另开 fd 亦互斥（serving_registry /
    verify_report 既有注释口径），故本进程内即可模拟跨进程竞争。
    返回 (fd, lock_path)；调用方负责 close 释放。
    """
    lock_path = target.parent / f".{target.name}.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o644)
    import fcntl

    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd, lock_path


class TestWithFileLockDefaultForm:
    """默认形态：与现行阻塞 LOCK_EX 语义完全一致（spec Scenario「默认参数行为不变」）。"""

    def test_runs_fn_and_returns_result(self, tmp_path):
        target = tmp_path / "data.json"
        result = fs_utils.with_file_lock(target, lambda: {"ok": True})
        assert result == {"ok": True}

    def test_creates_companion_lock_file_layout(self, tmp_path):
        target = tmp_path / "data.json"
        fs_utils.with_file_lock(target, lambda: None)
        assert (tmp_path / ".data.json.lock").exists()

    def test_lock_released_after_return(self, tmp_path):
        target = tmp_path / "data.json"
        fs_utils.with_file_lock(target, lambda: None)
        # 释放后另开 fd 的 NB 尝试应立即成功（不抛 EAGAIN）
        fd = os.open(str(tmp_path / ".data.json.lock"), os.O_RDWR | os.O_CREAT)
        try:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)

    def test_lock_held_during_fn(self, tmp_path):
        target = tmp_path / "data.json"
        observed = {}

        # fn 执行期间锁被本调用持有：另开 fd 的 NB 抢锁应失败（EAGAIN）
        def probe_held():
            lock_path = tmp_path / ".data.json.lock"
            fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT)
            try:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                observed["held"] = False
            except OSError as e:
                observed["held"] = e.errno in (errno.EAGAIN, errno.EACCES)
            finally:
                os.close(fd)

        fs_utils.with_file_lock(target, probe_held)
        assert observed["held"] is True


class TestWithFileLockNonblockingForm:
    """nonblocking=True：锁被占时立即失败不阻塞（spec Scenario「NB fail-fast 语义保持」）。"""

    def test_nb_acquires_when_free(self, tmp_path):
        target = tmp_path / "data.json"
        result = fs_utils.with_file_lock(
            target, lambda: "ran", nonblocking=True
        )
        assert result == "ran"

    def test_nb_busy_fails_fast_without_running_fn(self, tmp_path):
        target = tmp_path / "data.json"
        fd, _ = _hold_companion_lock(target)
        try:
            ran = {"called": False}

            def fn():
                ran["called"] = True

            start = time.monotonic()
            with pytest.raises(fs_utils.FileLockBusy):
                fs_utils.with_file_lock(target, fn, nonblocking=True)
            elapsed = time.monotonic() - start
            # 立即返回失败：远小于任何阻塞等待（现行 NB 消费点口径）
            assert elapsed < 2.0
            assert ran["called"] is False
        finally:
            os.close(fd)

    def test_nb_busy_single_attempt_when_timeout_zero(self, tmp_path):
        target = tmp_path / "data.json"
        fd, _ = _hold_companion_lock(target)
        try:
            start = time.monotonic()
            with pytest.raises(fs_utils.FileLockBusy):
                fs_utils.with_file_lock(
                    target, lambda: None, nonblocking=True, timeout_s=0
                )
            assert time.monotonic() - start < 0.5
        finally:
            os.close(fd)


class TestWithFileLockTimeoutForm:
    """nonblocking=True + timeout_s：限时轮询后仍 busy 才失败。"""

    def test_timeout_waits_then_raises_busy(self, tmp_path):
        target = tmp_path / "data.json"
        fd, _ = _hold_companion_lock(target)
        try:
            start = time.monotonic()
            with pytest.raises(fs_utils.FileLockBusy):
                fs_utils.with_file_lock(
                    target, lambda: None, nonblocking=True, timeout_s=0.3
                )
            # 限时轮询确实等待了近似 timeout_s 才放弃
            assert time.monotonic() - start >= 0.25
        finally:
            os.close(fd)

    def test_timeout_acquires_when_holder_releases_midway(self, tmp_path):
        target = tmp_path / "data.json"
        fd, _ = _hold_companion_lock(target)

        import threading

        def release_soon():
            time.sleep(0.15)
            os.close(fd)

        t = threading.Thread(target=release_soon)
        t.start()
        try:
            result = fs_utils.with_file_lock(
                target, lambda: "after-wait", nonblocking=True, timeout_s=5.0
            )
            assert result == "after-wait"
        finally:
            t.join()


class TestFileLockUnavailableMapping:
    """非「锁被占」类 errno：立即抛 FileLockUnavailable（不轮询不降级）。"""

    def test_non_retryable_errno_maps_to_unavailable(self, tmp_path, monkeypatch):
        target = tmp_path / "data.json"

        def _raise_enolck(fileobj, *, nonblocking=False):
            raise OSError(errno.ENOLCK, "No locks available")

        monkeypatch.setattr(fs_utils, "flock_exclusive", _raise_enolck)
        with pytest.raises(fs_utils.FileLockUnavailable):
            fs_utils.with_file_lock(
                target, lambda: None, nonblocking=True, timeout_s=5.0
            )

    def test_edeadlock_is_busy_not_unavailable(self, tmp_path, monkeypatch):
        """Windows msvcrt.locking 锁被占可报 EDEADLOCK(36)：与 PAL win32 后端
        / verify_* 闭集同口径按锁竞争重试（超时抛 FileLockBusy），不得误判为
        「文件系统不支持 flock」。"""
        target = tmp_path / "data.json"

        def _raise_edeadlock(fileobj, *, nonblocking=False):
            raise OSError(getattr(errno, "EDEADLOCK", 36), "Resource deadlock avoided")

        monkeypatch.setattr(fs_utils, "flock_exclusive", _raise_edeadlock)
        with pytest.raises(fs_utils.FileLockBusy):
            fs_utils.with_file_lock(
                target, lambda: None, nonblocking=True, timeout_s=0.05
            )


class TestFlockPrimitives:
    """flock_exclusive / flock_release 单源原语（消费点自持 fd 形态）。"""

    def test_exclusive_then_release_roundtrip(self, tmp_path):
        p = tmp_path / "lockfile"
        fd = os.open(str(p), os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fs_utils.flock_exclusive(fd, nonblocking=True)
            fs_utils.flock_release(fd)
            # 释放后另 fd 可再抢
            fd2 = os.open(str(p), os.O_RDWR | os.O_CREAT, 0o644)
            try:
                fs_utils.flock_exclusive(fd2, nonblocking=True)
            finally:
                os.close(fd2)
        finally:
            os.close(fd)

    def test_blocking_default_form(self, tmp_path):
        p = tmp_path / "lockfile"
        fd = os.open(str(p), os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fs_utils.flock_exclusive(fd)
            fs_utils.flock_release(fd)
        finally:
            os.close(fd)

    def test_busy_raises_oserror_with_errno(self, tmp_path):
        p = tmp_path / "lockfile"
        fd1 = os.open(str(p), os.O_RDWR | os.O_CREAT, 0o644)
        fd2 = os.open(str(p), os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fs_utils.flock_exclusive(fd1, nonblocking=True)
            with pytest.raises(OSError) as exc_info:
                fs_utils.flock_exclusive(fd2, nonblocking=True)
            assert exc_info.value.errno in (errno.EAGAIN, errno.EACCES)
        finally:
            os.close(fd1)
            os.close(fd2)


# ══════════════════════════════════════════════════════════════════
# W3 骨架（tasks.md 2.2）：A–E/F 组行为对齐 + 后端契约形制
# ══════════════════════════════════════════════════════════════════

import signal
import socket
import subprocess

from core.platform import api as pal
try:
    from core.platform import linux as pal_linux
except ImportError:  # Windows：POSIX 后端不可导入（fcntl/pwd/procfs 面不存在）
    pal_linux = None
from core.platform import win32 as pal_win32


def _pid_ceiling() -> int:
    """超出内核 pid_max 的必死 pid（ESRCH 判定用，杜绝 pid 复用竞态）。"""
    try:
        return int(Path("/proc/sys/kernel/pid_max").read_text().strip()) + 1
    except OSError:
        return 2 ** 22


def _spawn_sleeper(tmp_path=None):
    """独立进程组 sleep 子进程（A/B 组真进程锚），调用方负责终止+收尸。"""
    proc = pal.spawn_detached(["sleep", "30"], cwd=str(tmp_path) if tmp_path else None)
    return proc


def _reap(proc):
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=5)


# ── 后端契约形制（api 六组 Protocol 结构化断言）───────────────────────

class TestBackendContractShape:
    def test_linux_conforms_to_all_six_protocols(self):
        from core.platform import api as api_contract

        for proto in (api_contract.ProcessLifecycle, api_contract.ProcessIntelligence,
                      api_contract.FileLocking, api_contract.HostingSeam,
                      api_contract.HostingProvider,
                      api_contract.EnvironmentUserFs, api_contract.TestInfra):
            assert isinstance(pal_linux, proto), proto.__name__

    def test_win32_backend_conforms_to_all_six_protocols(self):
        # W8 全后端落地：形制契约与 linux 后端一致（结构化 Protocol 判定）
        from core.platform import api as api_contract

        for proto in (api_contract.ProcessLifecycle, api_contract.ProcessIntelligence,
                      api_contract.FileLocking, api_contract.HostingSeam,
                      api_contract.HostingProvider,
                      api_contract.EnvironmentUserFs, api_contract.TestInfra):
            assert isinstance(pal_win32, proto), proto.__name__

    def test_business_facade_is_injected_backend(self):
        # __init__.py 单点分发：门面属性即 linux 后端实现对象
        assert pal.spawn_detached is pal_linux.spawn_detached
        assert pal.kill_tree is pal_linux.kill_tree
        assert pal.IS_WINDOWS is False
        assert pal_win32.IS_WINDOWS is True


# ── A 组进程生命周期 ─────────────────────────────────────────────────

class TestSpawnDetached:
    def test_new_session_true_creates_session_leader(self):
        proc = _spawn_sleeper()
        try:
            # start_new_session=True 平移锚：子进程独立成组（pgid == pid）
            assert os.getpgid(proc.pid) == proc.pid
        finally:
            _reap(proc)

    def test_new_session_false_stays_in_caller_group(self):
        # runner.py:7030 动态 passthrough 语义锚：False = 无独立进程组
        proc = pal.spawn_detached(["sleep", "30"], new_session=False)
        try:
            assert os.getpgid(proc.pid) == os.getpgid(0)
        finally:
            _reap(proc)

    def test_keep_job_after_parent_accepted_and_ignored_on_linux(self):
        # 2026-11-28 客户端实证（Windows CLI 触发编排被 KILL_ON_JOB_CLOSE
        # 秒杀）新增的触发方形态参数：win32 后端把 job 句柄移交子进程；
        # linux 无 job 对象，形参按两后端同构签名对齐接收并忽略——
        # spawn 正常、子进程独立于触发方（本测试进程退出不受影响）。
        proc = pal.spawn_detached(["true"], keep_job_after_parent=True)
        assert proc.wait(timeout=10) == 0

    def test_kwargs_passthrough_and_cwd_env(self, tmp_path):
        proc = pal.spawn_detached(
            ["sleep", "30"], cwd=str(tmp_path), env={"PATH": os.environ["PATH"]},
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            assert pal.readlink_cwd(proc.pid) == str(tmp_path)
        finally:
            _reap(proc)


class TestRunDetached:
    def test_completed_process_form_preserved(self):
        cp = pal.run_detached([sys.executable, "-c", "print('ok')"],
                              capture_output=True, text=True)
        assert cp.returncode == 0
        assert cp.stdout.strip() == "ok"

    def test_new_session_leader_semantics(self):
        # run 形态同保独立进程组语义：子进程自报 pgid == pid（会话首进程）
        cp = pal.run_detached(
            [sys.executable, "-c", "import os; print(os.getpgid(0) == os.getpid())"],
            capture_output=True, text=True,
        )
        assert cp.returncode == 0
        assert cp.stdout.strip() == "True"


class TestSpawnDetachedAsync:
    def test_exec_form_new_session(self):
        import asyncio

        async def _go():
            proc = await pal.spawn_detached_async(["sleep", "30"])
            try:
                # asyncio.Process 与 Popen 形态差异：断言在 loop 内完成，
                # 收尸走 terminate + await wait（无 .poll()/.wait() 同步形态）
                return os.getpgid(proc.pid) == proc.pid
            finally:
                proc.terminate()
                await proc.wait()

        assert asyncio.run(_go()) is True

    def test_shell_form_returncode(self):
        import asyncio

        async def _go():
            proc = await pal.spawn_detached_async("exit 0", shell=True)
            await proc.wait()
            return proc.returncode

        assert asyncio.run(_go()) == 0


class TestTerminateGraceful:
    def test_sigterm_then_exit(self):
        proc = _spawn_sleeper()
        pal.terminate_graceful(proc, grace_s=2)
        assert proc.returncode == -signal.SIGTERM

    def test_timeout_escalates_to_sigkill(self):
        # 子进程打 ready 行后 SIGTERM IGNORE 才装好（否则 TERM 落在解释器
        # 启动窗内按默认动作即死，升级纪律无从验证）
        proc = pal.spawn_detached(
            [sys.executable, "-c",
             "import signal, sys; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
             "print('ready', flush=True); import time; time.sleep(30)"],
            stdout=subprocess.PIPE, text=True)
        try:
            assert proc.stdout.readline().strip() == "ready"
            pal.terminate_graceful(proc, grace_s=0.5)
            assert proc.wait(timeout=5) == -signal.SIGKILL
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)


class TestKillTreeGuard:
    """guard_killpg 语义锚（pal.kill_tree；执行跳宿主迁移后语义逐位一致）。"""

    def test_own_process_group_rejected(self):
        own_pgid = os.getpgid(0)
        assert pal.kill_tree(own_pgid, signal.SIGTERM, caller="t.pal", resolve=False) is False

    def test_nonpositive_pgid_rejected_both(self):
        assert pal.kill_tree(0, signal.SIGTERM, caller="t.pal", resolve=False) is False
        assert pal.kill_tree(-1, signal.SIGTERM, caller="t.pal", resolve=False) is False

    def test_resolve_form_esrch_silent_false(self):
        dead = _pid_ceiling()
        assert pal.kill_tree(dead, signal.SIGTERM, caller="t.pal", resolve=True) is False

    def test_resolve_form_hits_own_group_rejected(self):
        assert pal.kill_tree(os.getpid(), signal.SIGTERM, caller="t.pal", resolve=True) is False

    def test_direct_form_real_group_killed(self):
        proc = _spawn_sleeper()
        try:
            assert pal.kill_tree(proc.pid, signal.SIGTERM, caller="t.pal", resolve=False) is True
            assert proc.wait(timeout=5) == -signal.SIGTERM
        finally:
            _reap(proc)

    def test_probe_zero_signal_group_alive_semantics(self):
        # sig=0 探活：组在→True；组不在→False（kill_process_group 探活口径平移）
        proc = _spawn_sleeper()
        try:
            assert pal.kill_tree(proc.pid, 0, caller="t.pal", resolve=False) is True
            _reap(proc)
            dead = _pid_ceiling()
            assert pal.kill_tree(dead, 0, caller="t.pal", resolve=False) is False
        finally:
            _reap(proc)



class TestKillGroupAlive:
    def test_self_group_alive(self):
        # 自身进程组恒有权且存在 → True
        assert pal.kill_group_alive(os.getpgrp()) is True

    def test_nonexistent_group_false(self):
        # 不存在的组（高位 pid 段）→ ESRCH 确定性否定 False
        assert pal.kill_group_alive(_pid_ceiling() + 10_000) is False

    def test_nonpositive_false(self):
        # 非正 pgid 与 ESRCH 同向
        assert pal.kill_group_alive(0) is False
        assert pal.kill_group_alive(-5) is False

    def test_contract_shape(self):
        # win32 后端同签名（W8 全后端落地，三态契约同形）
        from core.platform import win32

        assert hasattr(win32, "kill_group_alive")

class TestBindToParent:
    def test_pdeathsig_set_in_child(self, tmp_path):
        # prctl 须在被绑定进程内执行：子进程内调 bind_to_parent 并回传结果，
        # 不污染 pytest 自身（绑定 pytest 到其父会引入跨套件生命周期风险）
        code = (
            "import sys; sys.path.insert(0, r'%s'); "
            "from core.platform import api as pal; print(pal.bind_to_parent())"
            % Path(__file__).resolve().parent.parent
        )
        cp = pal.run_detached([sys.executable, "-c", code],
                              capture_output=True, text=True, cwd=str(tmp_path))
        assert cp.stdout.strip() == "True", cp.stderr


# ── B 组进程情报 ─────────────────────────────────────────────────────

class TestCmdlineReads:
    def test_raw_and_argv_forms(self):
        proc = _spawn_sleeper()
        try:
            # fork→exec 窗口竞态：exec 完成前 /proc/<pid>/cmdline 为空（全量
            # 回归高负载下 exec 被推迟时首读得 b''）。轮询至 exec 完成再断言，
            # 被测原语不变，仅消解读取时序的脆弱面。
            raw = b""
            deadline = time.monotonic() + 5.0
            while not raw and time.monotonic() < deadline:
                raw = pal.read_cmdline_raw(proc.pid) or b""
                if not raw:
                    time.sleep(0.01)
            assert raw.startswith(b"sleep")
            argv = pal.cmdline_argv(proc.pid)
            assert argv is not None and argv[0].endswith("sleep") and "30" in argv
        finally:
            _reap(proc)

    def test_dead_pid_returns_none(self):
        dead = _pid_ceiling()
        assert pal.read_cmdline_raw(dead) is None
        assert pal.cmdline_argv(dead) is None


class TestProcStatFamily:
    def test_fields_shape(self):
        fields = pal.proc_stat_fields(os.getpid())
        assert fields is not None and len(fields) >= 20
        assert fields[0] in ("R", "S", "D", "Z", "T", "I")

    def test_start_ticks_positive_int(self):
        st = pal.proc_start_ticks(os.getpid())
        assert isinstance(st, int) and st > 0

    def test_stat_malformed_returns_none(self, tmp_path):
        # 非法 pid 形态 fail-closed 映射 None（不读取他者路径，与读不到同口径）
        assert pal.proc_stat_fields("self/thread-self") is None
        assert pal.proc_stat_fields(0) is None

    def test_alive_stat_zombie_semantics(self):
        proc = pal.spawn_detached(["sleep", "30"])
        proc.kill()
        time.sleep(0.05)
        # 未收尸 → Z 态残留：zombie_is_dead 两口径各归其位（v2 清扫口径）
        assert pal.pid_alive_stat(proc.pid, zombie_is_dead=False) is True
        assert pal.pid_alive_stat(proc.pid, zombie_is_dead=True) is False
        proc.wait(timeout=5)

    def test_alive_stat_dead_pid(self):
        assert pal.pid_alive_stat(_pid_ceiling()) is False

    def test_alive_signal_forms(self):
        assert pal.pid_alive_signal(os.getpid()) is True
        assert pal.pid_alive_signal(_pid_ceiling()) is False


class TestCwdCommMtimeProcfile:
    def test_readlink_cwd(self, tmp_path):
        proc = pal.spawn_detached(["sleep", "30"], cwd=str(tmp_path))
        try:
            assert os.path.realpath(pal.readlink_cwd(proc.pid)) == os.path.realpath(tmp_path)
        finally:
            _reap(proc)

    def test_parent_comm_shape(self):
        comm = pal.parent_comm(os.getpid())
        assert isinstance(comm, str) and comm and "\n" not in comm

    def test_proc_dir_mtime_near_now(self):
        # 用新鲜 spawn 的子进程断言「mtime ≈ 启动时刻」：本测试进程的 /proc
        # mtime 停在 pytest 启动时刻，全量长跑下距 now 可远超任意固定窗。
        import subprocess as sp

        proc = sp.Popen(["sleep", "30"])
        try:
            mtime = pal.proc_dir_mtime(proc.pid)
            assert isinstance(mtime, float) and abs(time.time() - mtime) < 300
            assert pal.proc_dir_mtime(10**9) is None  # 不存在 pid → None
        finally:
            proc.kill()
            proc.wait(timeout=5)

    def test_read_procfile_and_traversal_guard(self):
        assert pal.read_procfile("self/status").startswith(b"Name:")
        assert pal.read_procfile("../etc/passwd") is None
        assert pal.read_procfile("/etc/passwd") is None

    def test_invalid_pid_forms_map_to_unreadable(self):
        # fail-closed：非正数/非数字 pid 一律按「读不到」→ None（防路径分段注入）
        assert pal.read_cmdline_raw(0) is None
        assert pal.readlink_cwd(-5) is None
        assert pal.read_cmdline_raw("self/thread-self") is None

    def test_proc_pids_enumerates_self(self):
        # 4.1 新增枚举原语：含自身 pid、全数字目录名；procfs 不可用上抛
        # OSError（不吞成空表，各调用方降级方向不同）
        pids = pal.proc_pids()
        assert str(os.getpid()) in pids
        assert all(name.isdigit() for name in pids)

    def test_procfs_root_constant(self):
        # procfs 挂载根常量（业务路径构造引用它消 /proc/ 字面量）
        assert pal.PROCFS_ROOT == "/proc"
        import core.platform.linux as pal_linux

        assert pal.PROCFS_ROOT is pal_linux.PROCFS_ROOT


class TestProcessEnviron:
    def test_self_environ_has_path(self):
        env = pal.process_environ(os.getpid())
        assert "PATH" in env

    def test_dead_pid_empty_dict(self):
        assert pal.process_environ(_pid_ceiling()) == {}


class TestPortOwner:
    def test_find_port_owner_loopback(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.listen(1)
        try:
            owner = pal.find_port_owner(port)
            assert owner is not None
            assert owner["pid"] == os.getpid()
            assert owner["cmdline"]
            assert owner["starttime"] == pal.proc_start_ticks(os.getpid())
            inodes = pal.listen_inodes_for_port(port)
            assert inodes
            links = pal.proc_socket_links(os.getpid())
            assert links is not None
            assert set(f"socket:[{i}]" for i in inodes) & set(links)
        finally:
            s.close()

    def test_find_port_owner_wildcard(self):
        s = socket.socket()
        s.bind(("0.0.0.0", 0))
        port = s.getsockname()[1]
        s.listen(1)
        try:
            owner = pal.find_port_owner(port)
            assert owner is not None and owner["pid"] == os.getpid()
        finally:
            s.close()

    def test_no_listener_returns_none(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        assert pal.find_port_owner(port) is None
        assert pal.listen_inodes_for_port(port) == []


class TestProcessTreeCpu:
    def test_live_child_returns_float(self):
        proc = pal.spawn_detached(
            [sys.executable, "-c", "sum(i*i for i in range(2000000)); import time; time.sleep(0.3)"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            value = pal.process_tree_cpu_seconds(proc)
            assert isinstance(value, float) and value >= 0.0
        finally:
            _reap(proc)

    def test_dead_handle_returns_none(self):
        class _H:
            pid = _pid_ceiling()

        assert pal.process_tree_cpu_seconds(_H()) is None
        assert pal.process_tree_cpu_seconds(object()) is None


class TestIsAliveWithIdentity:
    def test_start_ticks_true_false_none(self, tmp_path):
        proc = pal.spawn_detached(["sleep", "30"], cwd=str(tmp_path))
        try:
            st = pal.proc_start_ticks(proc.pid)
            assert pal.is_alive_with_identity(proc.pid, {"start_ticks": st}) is True
            assert pal.is_alive_with_identity(proc.pid, {"start_ticks": st + 1}) is False
            assert pal.is_alive_with_identity(proc.pid, {"start_ticks": None}) is None
            assert pal.is_alive_with_identity(_pid_ceiling(), {"start_ticks": 1}) is None
        finally:
            _reap(proc)

    def test_cwd_anchors(self, tmp_path):
        proc = pal.spawn_detached(["sleep", "30"], cwd=str(tmp_path))
        try:
            assert pal.is_alive_with_identity(proc.pid, {"cwd_real": str(tmp_path)}) is True
            assert pal.is_alive_with_identity(proc.pid, {"cwd_real": "/nonexistent-xyz"}) is False
            assert pal.is_alive_with_identity(proc.pid, {"cwd_prefix": str(tmp_path)}) is True
            # 目录边界：同前缀更长目录名不误归属（locks worktrees-backup/ 先例）
            assert pal.is_alive_with_identity(proc.pid, {"cwd_prefix": "/usr"}) is False
        finally:
            _reap(proc)

    def test_alternatives_disjunction(self, tmp_path):
        proc = pal.spawn_detached(["sleep", "30"], cwd=str(tmp_path))
        try:
            st = pal.proc_start_ticks(proc.pid)
            identity = [{"start_ticks": st + 999}, {"cwd_prefix": str(tmp_path)}]
            assert pal.is_alive_with_identity(proc.pid, identity) is True
        finally:
            _reap(proc)

    def test_anchor_validation(self):
        with pytest.raises(ValueError):
            pal.is_alive_with_identity(os.getpid(), [])
        with pytest.raises(ValueError):
            pal.is_alive_with_identity(os.getpid(), {})
        with pytest.raises(ValueError):
            pal.is_alive_with_identity(os.getpid(), [{}])
        with pytest.raises(ValueError):
            pal.is_alive_with_identity(os.getpid(), {"bogus_anchor": 1})


class TestProcessInfo:
    """B 组具名情报快照（SPEC 钉死形状 {alive, cmdline, exe, cwd, ppid, start_token}）。"""

    def test_live_child_shape(self, tmp_path):
        proc = _spawn_sleeper(tmp_path)
        try:
            info = pal.process_info(proc.pid)
            start_ticks = pal.proc_start_ticks(proc.pid)
        finally:
            _reap(proc)
        assert info is not None
        assert info["alive"] is True
        # start_token＝proc_start_ticks 单源（PID 复用防护统一锚）
        assert info["start_token"] == start_ticks and start_ticks > 0
        assert info["ppid"] == os.getpid()
        assert info["cmdline"] and info["cmdline"][0].endswith("sleep")
        # exe 可读性随内核 ptrace 限制浮动：有值必指向 sleep 二进制
        assert info["exe"] is None or info["exe"].endswith("sleep")
        assert os.path.realpath(info["cwd"]) == os.path.realpath(str(tmp_path))

    def test_self_snapshot(self):
        info = pal.process_info(os.getpid())
        assert info["alive"] is True
        assert info["ppid"] == os.getppid()
        assert info["start_token"] == pal.proc_start_ticks(os.getpid())
        assert os.path.realpath(info["cwd"]) == os.path.realpath(os.getcwd())

    def test_dead_pid_maps_to_none(self):
        # 必死 pid（pid_max+1）：杜绝复用竞态的确定性否定（fail-closed 按死处置）
        assert pal.process_info(_pid_ceiling()) is None

    def test_invalid_pid_forms_map_to_none(self):
        assert pal.process_info(0) is None
        assert pal.process_info(-1) is None


# ── C 组具名形态（try_lock / exclusive_lock）─────────────────────────

class TestNamedLockForms:
    def test_try_lock_free_then_context(self, tmp_path):
        target = tmp_path / "data.json"
        lock = pal.try_lock(target)
        assert lock is not None
        with lock:
            # 锁内区间：他方 fd NB 抢锁失败
            with pytest.raises(OSError):
                fs_utils.flock_exclusive(
                    os.open(str(tmp_path / ".data.json.lock"), os.O_RDWR | os.O_CREAT),
                    nonblocking=True)
        # 退出后可再抢
        assert pal.try_lock(target) is not None

    def test_try_lock_busy_returns_none(self, tmp_path):
        target = tmp_path / "data.json"
        fd, _ = _hold_companion_lock(target)
        try:
            assert pal.try_lock(target) is None
        finally:
            os.close(fd)

    def test_exclusive_lock_timeout_busy(self, tmp_path):
        target = tmp_path / "data.json"
        fd, _ = _hold_companion_lock(target)
        try:
            start = time.monotonic()
            with pytest.raises(pal.FileLockBusy):
                pal.exclusive_lock(target, timeout_s=0.3)
            assert time.monotonic() - start >= 0.25
        finally:
            os.close(fd)

    def test_exclusive_lock_blocking_until_release(self, tmp_path):
        import threading

        target = tmp_path / "data.json"
        fd, _ = _hold_companion_lock(target)

        def release_soon():
            time.sleep(0.15)
            os.close(fd)

        t = threading.Thread(target=release_soon)
        t.start()
        try:
            with pal.exclusive_lock(target):
                pass  # 阻塞形态在持锁者释放后进入
        finally:
            t.join()

    def test_exclusive_lock_non_retryable_errno(self, tmp_path, monkeypatch):
        def _raise_enolck(fileobj, *, nonblocking=False):
            raise OSError(errno.ENOLCK, "No locks available")

        monkeypatch.setattr(pal_linux, "flock_exclusive", _raise_enolck)
        with pytest.raises(pal.FileLockUnavailable):
            pal.exclusive_lock(tmp_path / "data.json", timeout_s=5.0)


# ── D 组 systemctl 缝 ────────────────────────────────────────────────

class TestSystemctlSeam:
    def test_unavailable_raises_hosting_error(self, monkeypatch):
        monkeypatch.setattr(pal_linux, "systemctl_available", lambda: False)
        with pytest.raises(pal.SystemdHostingError, match="需要 systemd"):
            pal.run_systemctl(["is-active", "nonexistent-unit-xyz"])

    def test_exception_identity_single_source(self):
        # 门面/后端/被平移源三方同类（再导出保既有引用身份不变）
        from core.systemd_hosting import SystemdHostingError as SdhError

        assert pal.SystemdHostingError is pal_linux.SystemdHostingError
        assert pal.SystemdHostingError is SdhError
        from core import fs_utils

        assert fs_utils.FileLockBusy is pal.FileLockBusy
        assert fs_utils.FileLockUnavailable is pal.FileLockUnavailable

    @pytest.mark.skipif(not pal.systemctl_available(), reason="无 systemd 环境")
    def test_version_roundtrip(self):
        cp = pal.run_systemctl(["--version"])
        assert cp.returncode == 0
        assert "systemd" in cp.stdout

    def test_available_reflects_which(self, monkeypatch):
        monkeypatch.setattr(pal_linux.shutil, "which", lambda name: None)
        assert pal.systemctl_available() is False


class TestHostingProviderFacade:
    """D 组六名门面：同参转发 core.systemd_hosting 既有实现（语义一字不动）。

    转发面 monkeypatch 断言：SPEC 钉死名 → 既有业务函数，unit 名派生经
    unit_name_for 单源，不新开 systemctl 位点。
    """

    def test_facade_injected_from_linux_backend(self):
        # __init__.py 单点分发：七名（process_info + 六名门面）即 linux 后端实现对象
        assert pal.process_info is pal_linux.process_info
        assert pal.install_unit is pal_linux.install_unit
        assert pal.stop is pal_linux.stop

    def test_install_unit_forwards(self, monkeypatch, tmp_path):
        import core.systemd_hosting as sh

        calls = {}
        sentinel = {"ok": True, "error": None, "already": True, "unit": "u.service"}

        def _fake_install(root):
            calls["root"] = root
            return sentinel

        monkeypatch.setattr(sh, "install_project_unit", _fake_install)
        assert pal.install_unit(tmp_path) is sentinel
        assert calls["root"] == tmp_path

    def test_lifecycle_three_forward_with_derived_unit(self, monkeypatch, tmp_path):
        import core.systemd_hosting as sh

        seen = []
        monkeypatch.setattr(sh, "_enable_now",
                            lambda unit: seen.append(("start", unit)))
        monkeypatch.setattr(sh, "stop_unit_no_block",
                            lambda unit: seen.append(("stop", unit)))
        monkeypatch.setattr(sh, "unit_active",
                            lambda unit: seen.append(("is_running", unit)) or True)
        assert pal.start(tmp_path) is None
        assert pal.stop(tmp_path) is None
        assert pal.is_running(tmp_path) is True
        want = sh.unit_name_for(tmp_path)
        assert seen == [("start", want), ("stop", want), ("is_running", want)]

    def test_env_file_identity_with_project_env_file(self, tmp_path):
        import core.systemd_hosting as sh

        assert pal.env_file(tmp_path) == sh.project_env_file(tmp_path)

    def test_logs_hint_contains_derived_unit(self, tmp_path):
        import core.systemd_hosting as sh

        hint = pal.logs_hint(tmp_path)
        assert "journalctl" in hint
        assert sh.unit_name_for(tmp_path) in hint


# ── E 组环境/用户/文件系统 ────────────────────────────────────────────

class TestHomeAndUser:
    def test_env_tier(self):
        assert pal.home_dir({"HOME": "/tmp/pal-home-probe"}) == "/tmp/pal-home-probe"

    def test_pwd_fallback_on_blank_home(self):
        import pwd

        assert pal.home_dir({"HOME": ""}) == pwd.getpwuid(os.getuid()).pw_dir
        assert pal.home_dir({}) == pwd.getpwuid(os.getuid()).pw_dir

    def test_default_uses_process_environ(self):
        want = os.environ.get("HOME")
        if want and want.strip():
            assert pal.home_dir() == want

    def test_current_user(self):
        import pwd

        assert pal.current_user() == pwd.getpwuid(os.getuid()).pw_name


class TestEnsureLink:
    def test_create_and_idempotent(self, tmp_path):
        src = tmp_path / "skills-src"
        src.mkdir()
        dst = tmp_path / "skills"
        assert pal.ensure_link(src, dst) is True
        assert dst.is_symlink() and os.readlink(dst) == str(src)
        assert pal.ensure_link(src, dst) is True

    def test_missing_src_skipped(self, tmp_path):
        assert pal.ensure_link(tmp_path / "no-such-src", tmp_path / "dst") is False

    def test_dangling_link_self_heal(self, tmp_path):
        src1 = tmp_path / "src1"
        src1.mkdir()
        dst = tmp_path / "link"
        assert pal.ensure_link(src1, dst) is True
        src1.rmdir()  # 源清理 → 悬空
        assert dst.is_symlink() and not dst.exists()
        src2 = tmp_path / "src2"
        src2.mkdir()
        assert pal.ensure_link(src2, dst) is True
        assert os.readlink(dst) == str(src2)

    def test_real_dir_in_place_not_rebuilt(self, tmp_path):
        src = tmp_path / "src"
        src.mkdir()
        dst = tmp_path / "dst"
        dst.mkdir()  # 真实目录已在
        assert pal.ensure_link(src, dst) is True
        assert dst.is_dir() and not dst.is_symlink()

    def test_fsync_dir_silent(self, tmp_path):
        pal.fsync_dir(tmp_path)  # 不抛即纪律成立（个别 FS 不支持时静默）


# ── F 组测试基建锚点 ─────────────────────────────────────────────────

class TestPytestTimeoutAnchor:
    def test_linux_is_signal(self):
        assert pal.pytest_timeout_method() == "signal"


# ── win32 后端契约扩展（W8 全后端落地，Task 7.1）──────────────────────
# 两层形制：
# 1) Linux 可跑层——win32 模块的形制/常量/纯逻辑契约（不触 msvcrt/
#    psutil/_winapi 真实面），在 Linux CI 上持续守护；
# 2) Windows-only 层——真实 win32 API 面行为（Job Object/CTRL_BREAK/
#    msvcrt.locking/junction），Linux 上 skip，dockur 过机（G1-24）时生效。

class TestWin32BackendPureLogicOnLinux:
    """win32 后端在 Linux 上可验的契约（模块级纯 stdlib，懒加载纪律）。"""

    def test_import_hygiene_no_windows_modules_on_linux(self):
        # 模块级纯 stdlib 纪律：Linux 上导入 win32 后端不得拉起任何
        # Windows 专属模块（msvcrt/psutil/_winapi 全部函数内懒加载——
        # 双后端可同进程共存是 PAL 分发的硬前提）
        code = (
            "import sys; sys.path.insert(0, r'%s'); "
            "import core.platform.win32 as w; "
            "banned = ('msvcrt', 'psutil', '_winapi'); "
            "hits = [m for m in banned if m in sys.modules]; "
            "assert not hits, hits; assert w.IS_WINDOWS is True"
        ) % str(Path(__file__).parent.parent)
        subprocess.run(
            [sys.executable, "-c", code], check=True,
            capture_output=True, text=True,
        )

    def test_all_names_parity_with_linux_backend(self):
        # 56 名奇偶一致（win32 docstring 契约：__all__ 与 linux 对齐）
        assert set(pal_win32.__all__) == set(pal_linux.__all__)

    def test_signal_constants_cross_platform_values(self):
        # pal 常量家址（W9）：SIGTERM/SIGINT 取 signal 模块原值（两平台
        # 同值）；SIGKILL 属性 Windows 缺失，pal 钉 9；宽限常量单源。
        assert pal_win32.SIGTERM == 15
        assert pal_win32.SIGINT == 2
        assert pal_win32.SIGKILL == 9
        assert pal_win32.TERM_GRACE_SECONDS == pal_linux.TERM_GRACE_SECONDS
        assert pal_linux.SIGKILL == signal.SIGKILL

    def test_env_key_re_parity(self):
        # 环境变量白名单正则两后端同源（E 组 family 一致性）
        assert pal_win32.ENV_KEY_RE.pattern == pal_linux.ENV_KEY_RE.pattern

    def test_procfs_form_interfaces_none_or_empty(self):
        # procfs 形态接口在 Windows 恒 None/[]（docstring B 组注记钉死；
        # 探活/身份接口不在此列——原生 psutil 实现，见 Windows-only 层）
        assert pal_win32.proc_stat_fields(1) is None
        assert pal_win32.read_procfile("self/stat") is None
        assert pal_win32.proc_socket_links(1) is None
        assert pal_win32.listen_inodes_for_port(1) == []
        assert pal_win32.PROCFS_ROOT is None

    def test_exit_code_signal_name_windows_closed_set(self):
        # Windows 闭集两态：CTRL_BREAK（GenerateConsoleCtrlEvent 退出形态）
        # 与 SIGKILL（TerminateProcess(-1) / taskkill /F 的 0xFFFFFFFF 形态，
        # Python subprocess 报 unsigned DWORD）；143/128+N 数字形态在
        # Windows 是程序自选退出码、非信号死法（W14 决策 6）
        assert pal_win32.exit_code_signal_name(0xC000013A) == "CTRL_BREAK"
        assert pal_win32.exit_code_signal_name(0xFFFFFFFF) == "SIGKILL"
        assert pal_win32.exit_code_signal_name(-1) == "SIGKILL"  # 有符号形态（wait/psutil 报 -1）
        assert pal_win32.exit_code_signal_name(143) is None
        assert pal_win32.exit_code_signal_name(-15) is None
        assert pal_win32.exit_code_signal_name(0) is None
        assert pal_win32.exit_code_signal_name("x") is None

    def test_exit_code_signal_name_linux_closed_set(self):
        # Linux POSIX 闭集（平移自 runner._signal_kill_label 原判定体，
        # 逐位等价回归锚）
        assert pal_linux.exit_code_signal_name(-9) == "SIGKILL"
        assert pal_linux.exit_code_signal_name(-15) == "SIGTERM"
        assert pal_linux.exit_code_signal_name(143) == "SIGTERM"
        assert pal_linux.exit_code_signal_name(137) == "SIGKILL"
        assert pal_linux.exit_code_signal_name(129) == "SIGHUP"
        assert pal_linux.exit_code_signal_name(131) == "unknown"
        assert pal_linux.exit_code_signal_name(145) == "unknown"
        assert pal_linux.exit_code_signal_name(160) is None
        assert pal_linux.exit_code_signal_name(128) is None
        assert pal_linux.exit_code_signal_name(42) is None
        assert pal_linux.exit_code_signal_name(0) is None
        assert pal_linux.exit_code_signal_name(None) is None

    def test_runner_signal_kill_label_thin_delegation(self):
        # W14：runner 标签格式化薄委托 pal（provider_circuit 冷却链经
        # `[signal-kill:` 前缀消费，格式不变）
        from core.agent_runner.runner import AgentRunner

        assert AgentRunner._signal_kill_label(143) == "[signal-kill: SIGTERM/143]"
        assert AgentRunner._signal_kill_label(-9) == "[signal-kill: SIGKILL/-9]"
        assert AgentRunner._signal_kill_label(131) == "[signal-kill: unknown/131]"
        assert AgentRunner._signal_kill_label(0) is None
        assert AgentRunner._signal_kill_label(42) is None

    def test_orphaned_process_predicate_platform_single_source(self):
        # 孤儿判据两后端各自实现、消费面单点 pal.orphaned_process
        # （server.py:543 平移锚；Linux 语义 os.getppid() == 1 逐位等价）
        assert pal.orphaned_process() == (os.getppid() == 1)


@pytest.mark.skipif(sys.platform != "win32",
                    reason="win32 真实 API 面（Job Object/CTRL_BREAK/msvcrt/"
                           "junction）——Linux 跳过，dockur 过机（G1-24）生效")
class TestWin32RealBackendWindowsOnly:
    """Windows-only 层：真实 win32 API 面行为（G1 清单 G1-24 的 pytest 面）。"""

    def test_kill_tree_terminates_sleeper(self):
        proc = subprocess.Popen(["ping", "-n", "30", "127.0.0.1"],
                                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        pal_win32.kill_tree(proc.pid, pal_win32.SIGKILL,
                            caller="test_win32_kill_tree", resolve=False)
        proc.wait(timeout=10)
        assert proc.returncode != 0

    def test_sigkill_probe_does_not_kill_target(self):
        # win32 三大陷阱之一收口验证：sig==0 探活不终止目标进程
        proc = subprocess.Popen(["ping", "-n", "5", "127.0.0.1"],
                                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        try:
            assert pal_win32.kill_tree(proc.pid, 0,
                                       caller="test_win32_probe",
                                       resolve=False) is True
            assert proc.poll() is None  # 目标仍在（未被 os.kill(pid,0) 误杀）
        finally:
            proc.kill()
            proc.wait(timeout=10)

    def test_msvcrt_lock_two_process_mutual_exclusion(self, tmp_path):
        lock_path = tmp_path / "probe.lock"
        holder = pal_win32.try_lock(lock_path)
        assert holder is not None
        # 子进程抢同锁：try_lock 契约是「他方持锁 → 返回 None」（非抛异常，
        # 两因分类的 Windows 形态），故以子进程输出判定互斥生效。
        code = (
            "import sys; sys.path.insert(0, r'%s'); "
            "from core.platform import win32 as w; "
            "r = w.try_lock(r'%s'); "
            "print('BUSY' if r is None else 'ACQUIRED')"
        ) % (str(Path(__file__).parent.parent), str(lock_path))
        with holder:
            r = subprocess.run([sys.executable, "-c", code],
                               capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stderr
        assert "BUSY" in r.stdout

    def test_atomic_replace_retry_semantics(self, tmp_path):
        src = tmp_path / "src.txt"
        dst = tmp_path / "dst.txt"
        src.write_text("payload", encoding="utf-8")
        pal_win32.atomic_replace(src, dst)
        assert dst.read_text(encoding="utf-8") == "payload"

    def test_bind_to_parent_registers_job(self):
        # Job Object 绑定自证：bind_to_parent 成功返回且注册表记录句柄
        assert pal_win32.bind_to_parent() is True

    def test_ensure_link_dangling_self_heal(self, tmp_path):
        # 悬空目录链接自愈：摘除须走 os.rmdir（Windows 对目录符号链接/
        # junction 的 os.unlink 抛 PermissionError），摘除后重建生效。
        src1 = tmp_path / "src1"
        src1.mkdir()
        dst = tmp_path / "link"
        assert pal_win32.ensure_link(src1, dst) is True
        src1.rmdir()  # 源清理 → 悬空
        assert os.path.lexists(dst) and not dst.exists()
        src2 = tmp_path / "src2"
        src2.mkdir()
        # 自愈重建不抛 PermissionError（symlink/junction 两降级形态均覆盖）
        assert pal_win32.ensure_link(src2, dst) is True
        assert dst.exists()  # 重建后链接有效（不再悬空）


# ══════════════════════════════════════════════════════════════════
# fix-windows-review-longtail：纯逻辑层覆盖（D1–D6，宿主 Linux 可跑）
# ══════════════════════════════════════════════════════════════════
import ast
import importlib.machinery
import importlib.util
import inspect
import io
import logging
from unittest import mock

_FENIX_INIT_PATH = Path(__file__).resolve().parents[1] / "fenix-init"


def _load_fenix_init():
    """按脚本路径加载仓库根 fenix-init（无 .py 后缀，SourceFileLoader）。"""
    loader = importlib.machinery.SourceFileLoader(
        "fenix_init_under_test", str(_FENIX_INIT_PATH))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def _make_fake_home(root: Path, missing=()) -> Path:
    """构造 preflight 全读面齐备的假框架根（可指定缺失项，design D4）。

    全读面 = .fenix/{config,config.user}.template.yaml + FENIX_LINKS 各项 +
    AGENT_LINKS 各项 + templates/ 三个必读文件（gitignore-fenix.txt /
    STATE.md / PROJECT_LOG.md）。
    """
    home = root / "fakehome"
    (home / ".fenix").mkdir(parents=True)
    (home / "agents").mkdir()
    (home / "templates").mkdir()
    for rel in ("core", "bin", "tests"):
        (home / rel).mkdir()
    (home / "fenixd.py").write_text("# entry", encoding="utf-8")
    for rel in (".fenix/config.template.yaml", ".fenix/config.user.template.yaml"):
        (home / rel).write_text("# template", encoding="utf-8")
    for rel in ("agents/implementer.md", "agents/verifier.md"):
        (home / rel).write_text("# agent", encoding="utf-8")
    for rel in ("templates/gitignore-fenix.txt", "templates/STATE.md",
                "templates/PROJECT_LOG.md"):
        (home / rel).write_text("# template", encoding="utf-8")
    for rel in missing:
        p = home / rel
        if p.exists():
            p.unlink()
    return home


class TestWin32CaptureOutputDecodeSafe:
    """design D2：subprocess 解码加固（GBK 控制台 sc.exe 输出不再崩）。"""

    def test_all_capture_output_sites_decode_hardened(self):
        # 静态守卫：win32.py 每个 capture_output=True 的 subprocess.run 必须
        # 显式携带 text=True + encoding="utf-8" + errors="replace"——默认按
        # locale 解码在 GBK 控制台确定性抛 UnicodeDecodeError（C5 根因，
        # 读线程崩后被归一成「状态查询无响应」假告警）。
        tree = ast.parse(inspect.getsource(pal_win32))
        checked = 0
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "run"):
                continue
            kw_names = {k.arg for k in node.keywords}
            if "capture_output" not in kw_names:
                continue
            assert {"text", "encoding", "errors"} <= kw_names, (
                f"win32.py:{node.lineno} subprocess.run(capture_output=True) "
                "缺 text/encoding=utf-8/errors=replace 解码加固（design D2）")
            checked += 1
        assert checked >= 5  # 守卫自证：确实覆盖到既有调用点（sc/nssm 面）

    def test_gbk_byte_stream_decode_with_replace(self):
        # 行为冒烟：GBK 双字节序列经同款参数组合解码不抛，替换符降级
        proc = subprocess.run(
            [sys.executable, "-c",
             "import sys; sys.stdout.buffer.write(bytes([0xb5, 0xf7, 0xd7, 0xb4]))"],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=30)
        assert proc.returncode == 0
        assert "\ufffd" in proc.stdout


class TestInstallUnitFirstInstallQuiet:
    """design D1：首装路径零 warning（sc 1060 未安装=预期态，至多 debug）。"""

    def test_first_install_path_no_warning(self, tmp_path, caplog):
        with mock.patch.object(pal_win32, "_service_state_ex",
                               return_value=(None, "not_installed")), \
             mock.patch.object(pal_win32, "_nssm_service_name",
                               return_value="fenix-test-svc"):
            with caplog.at_level(logging.DEBUG, logger="fenixd.platform.win32"):
                # supervisor 缺席 → 提前返回（不触 nssm，纯逻辑层收口）
                result = pal_win32.install_unit(tmp_path)
        assert result["ok"] is False
        assert "supervisor" in result["error"]
        warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
        assert warnings == []  # 首装预期态零 warning（C4 目标）

    def test_transient_failure_evidence_keeps_warning(self, tmp_path, caplog):
        with mock.patch.object(pal_win32, "_service_state_ex",
                               return_value=(None, "sc query 退出码 5")), \
             mock.patch.object(pal_win32, "_nssm_service_name",
                               return_value="fenix-test-svc"):
            with caplog.at_level(logging.WARNING, logger="fenixd.platform.win32"):
                result = pal_win32.install_unit(tmp_path)
        assert result["ok"] is False
        assert any(r.levelno >= logging.WARNING for r in caplog.records)

    def test_service_state_ex_evidence_matrix(self):
        # 失败证据透传矩阵（D1 判据：1060=预期态，其余=真失败证据）
        def _run_with(rc=None, out=None, exc=None):
            def fake_run(*a, **k):
                if exc is not None:
                    raise exc
                return subprocess.CompletedProcess(a[0], rc, out, "")
            with mock.patch.object(pal_win32.subprocess, "run",
                                   side_effect=fake_run):
                return pal_win32._service_state_ex("svc")

        assert _run_with(rc=1060, out="") == (None, "not_installed")
        assert _run_with(rc=0, out="STATE              : 4  RUNNING")[0] == 4
        st, fail = _run_with(rc=5, out="")
        assert st is None and fail and fail != "not_installed"
        st, fail = _run_with(exc=subprocess.TimeoutExpired(cmd="sc", timeout=30))
        assert st is None and fail and fail != "not_installed"
        st, fail = _run_with(rc=0, out="no state segment")
        assert st is None and fail and fail != "not_installed"


class TestWin32LoggerEncodingSafe:
    """design D3：平台 logger stderr 编码安全（受限控制台不 traceback）。"""

    def test_degraded_emit_no_raise_replaces_unencodable(self):
        buf = io.BytesIO()
        stream = io.TextIOWrapper(buf, encoding="cp1252", errors="strict")
        handler = logging.StreamHandler(stream)
        handler.setFormatter(logging.Formatter("%(message)s"))
        pal_win32._emit_degraded(
            handler, "install_unit: demo 未安装（sc query 1060）—按安装决策")
        stream.flush()
        out = buf.getvalue().decode("cp1252")
        assert "?" in out           # 不可编码字符以替换符降级写出
        assert "未安装" not in out  # 原中文不以异常形态混入

    def test_linux_platform_patch_not_installed(self):
        # Linux 侧 handler 行为逐位不动（design D3）：编码安全 emit 未安装
        assert pal_win32._CONSOLE_EMIT_SAFE_INSTALLED is False


class TestFenixInitPreflight:
    """design D4/D6：preflight 前置硬失败 + 骨架清单无悬空引用 + 原子回滚。"""

    def test_fenix_links_no_dangling_init(self):
        mod = _load_fenix_init()
        assert "__init__.py" not in mod.FENIX_LINKS  # D6 悬空引用移除

    def test_preflight_missing_template_exit2_no_files(self, tmp_path):
        fake_home = _make_fake_home(tmp_path,
                                    missing=[".fenix/config.template.yaml"])
        target = tmp_path / "proj"
        target.mkdir()
        driver = (
            "import importlib.machinery, importlib.util, sys\n"
            "from pathlib import Path\n"
            "loader = importlib.machinery.SourceFileLoader('fx', "
            f"{str(_FENIX_INIT_PATH)!r})\n"
            "spec = importlib.util.spec_from_loader(loader.name, loader)\n"
            "mod = importlib.util.module_from_spec(spec)\n"
            "loader.exec_module(mod)\n"
            f"mod.FENIX_HARNESS_HOME = Path({str(fake_home)!r})\n"
            "sys.argv = ['fenix-init', '.', '--name', 'demo', '--type', 'web']\n"
            "try:\n"
            "    mod.main()\n"
            "except SystemExit as e:\n"
            "    sys.exit(e.code if isinstance(e.code, int) else 1)\n"
        )
        proc = subprocess.run([sys.executable, "-c", driver], cwd=str(target),
                              capture_output=True, text=True, timeout=60)
        assert proc.returncode == 2  # design D4：exit 2
        assert "config.template.yaml" in proc.stdout + proc.stderr  # 缺失明细
        assert list(target.iterdir()) == []  # 先于任何 mkdir：无半成品

    def test_preflight_all_present_passes_and_skeleton_built(self, tmp_path):
        # 真框架根（源码形态）全读面在位：完整 init 冒烟，产物落 tmp 隔离
        target = tmp_path / "proj"
        target.mkdir()
        proc = subprocess.run(
            [sys.executable, str(_FENIX_INIT_PATH), str(target),
             "--name", "demo", "--type", "web"],
            capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        cfg = (target / ".fenix" / "config.yaml").read_text(encoding="utf-8")
        assert "demo" in cfg and "web" in cfg
        for rel in ("core", "bin", "tests", "fenixd.py"):
            assert (target / ".fenix" / rel).exists(), rel
        assert not (target / ".fenix" / "__init__.py").exists()  # D6 不虚构

    def test_render_failure_rolls_back_created_dirs(self, tmp_path):
        fake_home = _make_fake_home(tmp_path)
        target = tmp_path / "proj"
        target.mkdir()
        driver = (
            "import importlib.machinery, importlib.util, sys\n"
            "from pathlib import Path\n"
            "loader = importlib.machinery.SourceFileLoader('fx', "
            f"{str(_FENIX_INIT_PATH)!r})\n"
            "spec = importlib.util.spec_from_loader(loader.name, loader)\n"
            "mod = importlib.util.module_from_spec(spec)\n"
            "loader.exec_module(mod)\n"
            f"mod.FENIX_HARNESS_HOME = Path({str(fake_home)!r})\n"
            "def _boom(*a, **k):\n"
            "    raise RuntimeError('render 爆炸')\n"
            "mod.render_config = _boom\n"
            "sys.argv = ['fenix-init', '.', '--name', 'demo', '--type', 'web']\n"
            "try:\n"
            "    mod.main()\n"
            "except SystemExit as e:\n"
            "    sys.exit(e.code if isinstance(e.code, int) else 1)\n"
        )
        proc = subprocess.run([sys.executable, "-c", driver], cwd=str(target),
                              capture_output=True, text=True, timeout=60)
        assert proc.returncode != 0
        assert list(target.iterdir()) == []  # 已建目录回滚，不留半成品


class TestFenixInitVersion:
    """design D5：--version 机器可判读（部署验证门）。"""

    def test_version_flag_exit_zero_with_output(self, tmp_path):
        proc = subprocess.run(
            [sys.executable, str(_FENIX_INIT_PATH), "--version"],
            capture_output=True, text=True, timeout=30, cwd=str(tmp_path))
        assert proc.returncode == 0
        assert (proc.stdout + proc.stderr).strip()  # VERSION 缺失时为 unknown

    def test_read_version_file_and_missing_fallback(self, tmp_path):
        mod = _load_fenix_init()
        home = tmp_path / "home"
        home.mkdir()
        mod.FENIX_HARNESS_HOME = home
        (home / "VERSION").write_text("0.2.0\n", encoding="utf-8")
        assert mod._read_version() == "0.2.0"
        (home / "VERSION").unlink()
        assert mod._read_version() == "unknown"


# ══════════════════════════════════════════════════════════════════
# 过机门（G1-24）：POSIX 对齐用例在 Windows 上的 skipif 收敛
# ══════════════════════════════════════════════════════════════════
# 本文件主体是「linux.py 后端行为逐位对齐」的 POSIX 用例（sleep/procfs/
# fcntl/os.getpgid 面），Windows 无对应实现可跑；mock win32 纯逻辑用例与
# 真实 win32-only 用例（上方 TestWin32*）在 Windows 上照常生效。
# 采用类级 skipif 而非模块级 skip：G1-24 要求 Windows-only 用例「此时生效」，
# 整模块 skip 会让真实 win32 API 面一并失验。
if sys.platform == "win32":
    _WINDOWS_RUNNABLE = {
        "TestWin32RealBackendWindowsOnly",   # 真实 win32 API，Windows 生效
        "TestWin32CaptureOutputDecodeSafe",  # 纯逻辑（AST 守卫+解码冒烟）
        "TestInstallUnitFirstInstallQuiet",  # 纯逻辑（mock 状态查询面）
    }
    for _cls_name, _cls_obj in list(globals().items()):
        if (
            isinstance(_cls_obj, type)
            and getattr(_cls_obj, "__module__", None) == __name__
            and _cls_name.startswith("Test")
            and _cls_name not in _WINDOWS_RUNNABLE
        ):
            globals()[_cls_name] = pytest.mark.skipif(
                True,
                reason="POSIX-only PAL 对齐用例（linux.py 后端面）；"
                       "Windows 由 win32 后端用例覆盖",
            )(_cls_obj)
