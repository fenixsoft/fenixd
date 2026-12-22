"""linux.py — PAL Linux 后端（既有行为逐条平移，core/ 唯一平台位面）。

本模块是 add-platform-abstraction-layer 的 Linux 后端实现：core/ 全部
平台敏感 syscall 与 /proc 读面的**单点归宿**。全部实现为既有代码的逐字
平移（含失败方向的注释语义），仅被平移模块自 W4/W5 起改为转发引用；
Linux 全部行为零变化是本 SPEC 的行为契约。

静态守卫（tests/test_platform_guard.py）以本文件为全库唯一豁免：
``fcntl`` / ``pwd`` / ``os.killpg`` / ``os.setsid`` / ``start_new_session=`` /
``prctl`` / ``/proc/`` 字面量 / ``sys.platform`` 分支在 core/ 业务侧零存在，
唯此文件可写。

纯 stdlib：模块级导入面 MUST NOT import 任何 core 模块（消费方向恒为
core.* → pal，模块级反向依赖会成环——proc_utils / fs_utils /
systemd_hosting 等将转发至此）。唯一例外：D 组 HostingProvider 六名
门面在**函数体内**延迟 import core.systemd_hosting 做同参转发（import
期零环：调用点才加载彼模块，彼时 core.platform 已完成分发注入；承载
业务语义仍留彼处，见对照表 D 组注记）。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
平移对照表（add-platform-abstraction-layer 7.2 自检锚，接口 → 平移源 → 说明）
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

A 进程生命周期
- TERM_GRACE_SECONDS            ← core/proc_utils.py:39（值 5 平移；proc_utils
                                  侧常量保留原位，3.1 转发化时对齐）
- spawn_detached                ← 新聚合接口：Popen 的 start_new_session 形态
                                  收敛点名（new_session=True ≡ 既有各 spawn
                                  位点的 start_new_session=True 字面；W5 消费
                                  端逐点迁移，动态 passthrough 经 new_session
                                  显式传参保 runner.py:7030 语义）
- run_detached                  ← 新聚合接口：subprocess.run 同参形态（run ≡
                                  spawn + communicate + wait，保留调用方既有
                                  CompletedProcess 消费形态）
- spawn_detached_async          ← 新聚合接口：asyncio.create_subprocess_exec/
                                  shell 的 start_new_session 形态（W5 cli_runner
                                  两处迁移；shell=True 形态传 str 命令）
- terminate_graceful            ← 新聚合接口：单进程 SIGTERM→wait(grace)→SIGKILL
                                  纪律（proc_utils.kill_process_group 为进程组
                                  形态单点，其时序语义独立保留）
- kill_tree                     ← core/proc_utils.py:331 guard_killpg 逐字平移
                                  （自保护守卫两拒绝分支 + ESRCH 静默；WARNING
                                  文案逐字节保留）；os.killpg 全库唯一位点随迁
                                  至此（tests/test_killpg_self_guard.py 的
                                  _GUARD_MODULE/_GUARD_LOGGER 簿记同 commit
                                  同步，语义断言零修改）
- bind_to_parent                ← core/dashboard/server.py:593-599 PDEATHSIG
                                  纪律平移（ctypes prctl(1, sig, 0, 0, 0)，
                                  != 0 按 errno 抛）；stderr 告警与 PPID==1 拒
                                  启动策略留消费端（server.py 平移链）

B 进程情报
- read_cmdline_raw / cmdline_argv ← 聚合既有各消费点的 /proc/<pid>/cmdline
                                  读面（raw bytes / NUL 切 token 两形态；
                                  decode("utf-8", "replace") 口径）
- proc_stat_fields              ← core/proc_utils.py:76 逐字平移（bytes 读 +
                                  rpartition(")") 尾段解析；dashboard/server
                                  侧 read_text+rindex 同义变体并入本单点，
                                  comm 畸形字节以 replace 解码为更防御口径，
                                  数值字段消费面行为不变）
- proc_start_ticks              ← core/proc_utils.py:119 逐字平移（fields[19]；
                                  dashboard/server._proc_starttime 同义并入）
- pid_alive_stat                ← core/proc_utils.py:98 逐字平移（zombie_is_dead
                                  显式选择 Z 态语义）
- pid_alive_signal              ← core/proc_utils.py:136 逐字平移（EPERM=存活）
- readlink_cwd                  ← 聚合 v2_dev_server._pid_cwd / locks 侧
                                  readlink 位点（OSError→None；空串＝僵尸态
                                  原样返回，调用方按各自语义处置）
- parent_comm                   ← 聚合 dashboard/server.py:416 comm 读面
                                  （bytes+replace 解码+strip；OSError→None）
- proc_dir_mtime                ← core/v2_dev_server.py:587 平移（/proc/<pid>
                                  目录 mtime＝启动时刻近似；OSError→None）
- read_procfile                 ← 新聚合原语：任意 /proc/<relpath> 字节读
                                  （杂项消费点如 /proc/self/* 经此；relpath
                                  校验禁 ".." 与绝对形态）
- kill_group_alive              ← 新组探活三态接口（serving_registry
                                  kill_process_group 等待循环 sig=0 直调
                                  上收，4.2）：True＝组存在且有权 / False＝
                                  ESRCH 组空（确定性否定）/ None＝EPERM 等
                                  无法核实（调用方按各自保守方向处置）
- proc_pids                     ← 新枚举原语：os.listdir("/proc") 数字目录名
                                  单点（fenix_session._procs_matching /
                                  systemd_hosting._find_dashboard_pid /
                                  serving_reclaim.has_live_process 三处同款
                                  枚举上收；OSError **上抛不吞**——各调用方
                                  「procfs 不可用」降级方向不同，吞成空表会
                                  把「无法枚举」伪装成「无进程」）
- PROCFS_ROOT                   ← 新常量：procfs 挂载根。dashboard/server 的
                                  stat/comm/cmdline 读取因 server.Path 测试
                                  缝（_patch_proc_files 经模块 Path 构造拦截
                                  重定向）保留本模块实现，路径构造引用本常量
                                  消 /proc/ 字面量（6.1 守卫口径）
- process_environ               ← core/systemd_hosting.py:184 read_process_env
                                  逐字平移（_ENV_KEY_RE + 换行值过滤）
- find_port_owner               ← core/dashboard/server.py:208
                                  _find_dashboard_occupant 逐字平移（含
                                  v4/v6 地址匹配形态、len(parts)<10 护栏、
                                  探测异常 stderr 留痕；starttime 经
                                  proc_start_ticks 单点）
- listen_inodes_for_port        ← core/v2_dev_server.py:399 _listen_inode 逐字
                                  平移（收集全部 LISTEN inode 非首条）
- proc_socket_links             ← core/v2_dev_server.py:444-457 fd 扫描平移
                                  （单 fd OSError 就地跳过；目录整体不可读
                                  →None；重试窗策略留消费端）
- process_tree_cpu_seconds      ← core/agent_runner/maintenance_runs.py:3710
                                  agent_process_cpu_seconds 逐字平移（stat
                                  utime+stime + task/<tid>/children 进程树
                                  汇总 + SC_CLK_TCK 缺省 100.0；形参保持
                                  「.pid 句柄」形态）
- is_alive_with_identity        ← 新聚合三态接口（serving_registry
                                  _harvest_identity_ok 的「锚定命中/失配/
                                  无法核实」三态语义一般化；备选字典列表＝
                                  析取，字典内锚＝合取；start_ticks/cwd_real/
                                  cwd_prefix 三锚；读不到→None，消费端保守
                                  方向各自保留）
- process_info                  ← 新具名情报快照接口（SPEC 钉死形状
                                  {alive, cmdline, exe, cwd, ppid,
                                  start_token}；字段经既有低位原语复合，
                                  start_token＝proc_start_ticks 单源——
                                  pid 复用防护统一锚，SPEC-2 换
                                  CreationTime 同缝；/proc 读不到→None
                                  fail-closed 按死处置）

C 文件锁
- flock_exclusive / flock_release ← core/fs_utils.py:167/181 逐字平移（W1
                                  收敛原语上收单源；fs_utils 3.1 起转发）
- exclusive_lock / try_lock     ← 新具名形态：fs_utils.with_file_lock 的
                                  锁文件布局（``.<name>.lock``）+ 轮询节奏
                                  （50ms）+ 两因分类（EAGAIN/EACCES 重试、
                                  其他 errno→FileLockUnavailable、超时→
                                  FileLockBusy）同源表达，无回调形态出口

D 托管（systemctl 缝）
- systemctl_available           ← core/systemd_hosting.py:96 逐字平移
- run_systemctl                 ← core/systemd_hosting.py:101 _run_systemctl
                                  逐字平移（shutil.which 探测 + list argv
                                  subprocess.run；SystemdHostingError 家于
                                  api.py，systemd_hosting 3.1 起再导出）
- HostingProvider 六名门面      ← core.systemd_hosting 既有业务实现逐条
  （install_unit / start / stop     同参转发：install_unit≡install_project_
  / is_running / env_file /         unit（幂等安装+enable --now）/ start≡
  logs_hint）                       _enable_now 拉起缝（不新开 systemctl
                                  位点）/ stop≡stop_unit_no_block（停机
                                  双轨 stop 半边）/ is_running≡unit_active
                                  / env_file≡project_env_file / logs_hint≡
                                  journalctl 提示段（SPEC-2 换事件日志）。
                                  函数内延迟 import 转发（见「纯 stdlib」
                                  注记）；SPEC 钉死名上收平台层，承载业务
                                  语义（unit 渲染 / HOME·PATH 基线 / stop
                                  双轨判定）留 systemd_hosting 不动
- unit 渲染（render_project_unit / render_dashboard_unit）保留
  core.systemd_hosting：其 HOME 基线经 core.git_env 三级解析（env→pwd→
  配置）、PATH 基线为承载语义常量——迁入 pal 破坏纯 stdlib 约束；渲染是
  systemd 指令模板而非平台 syscall，SPEC 验收（渲染输出与现行逐字段一致、
  既有 test_systemd_hosting 断言零修改通过）不受归宿影响。

E 环境/用户/文件系统
- home_dir                      ← core/git_env.py:50 _resolve_home 前两级
                                  平移（env 非空 HOME → pwd.getpwuid().pw_dir；
                                  配置级属业务语义留 git_env）
- current_user                  ← 新接口（pwd.getpwuid(os.getuid()).pw_name，
                                  KeyError/OSError→None），E 组契约面
- ensure_link                   ← core/agent_runner/harness/claude_adapter.py:
                                  183 _ensure_symlinks 单链接纪律平移
                                  （lexists 判定 + 悬空 unlink 自愈 + 有效
                                  不重建；src 缺席→False 跳过；OSError 上抛，
                                  告警文案留消费端）
- fsync_dir                     ← core/fs_utils.py:118-124 原子写尾部目录
                                  fsync 纪律平移（O_RDONLY|O_DIRECTORY，
                                  失败静默；fs_utils.fsync_parent_dir 3.1 起
                                  薄委托，统一 O_DIRECTORY 口径）

F 测试基建
- pytest_timeout_method         ← pytest.ini ``timeout_method = signal`` 的
                                  平台化锚点（linux 恒 "signal"，行为不变）
"""

import asyncio
import ctypes
import errno
import fcntl
import logging
import os
import pwd
import re
import shutil
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import List, Optional

from core.platform.api import (
    FileLockBusy,
    FileLockUnavailable,
    SystemdHostingError,
)

_logger = logging.getLogger("fenixd.platform.linux")

# 平台谓词（业务代码平台分支的唯一合法替身；守卫禁 sys.platform/os.name 于
# core/ 业务侧，唯 core/platform/ 可写）
IS_WINDOWS = False

# 信号常量（pal 导出面）：业务侧经 pal 消费保证 Windows 可导入（Windows 无
# signal.SIGKILL 属性，业务面裸引会在 win32 运行时 AttributeError）。Linux
# 侧取值即 signal 模块原值，行为零变化。
SIGTERM = signal.SIGTERM
SIGINT = signal.SIGINT
SIGKILL = signal.SIGKILL


# ═══════════════════════════════════════════════════════════════════════
# A 进程生命周期
# ═══════════════════════════════════════════════════════════════════════

# kill_tree 序列的 SIGTERM 优雅退出宽限参照值（平移自 proc_utils.TERM_GRACE
# _SECONDS；进程组清扫时序单点 kill_process_group 仍居 proc_utils，取值由
# tests/test_serving_registry_kill_timing.py 钉住）
TERM_GRACE_SECONDS = 5


def spawn_detached(cmd, cwd=None, env=None, *, new_session: bool = True,
                   keep_job_after_parent: bool = False,
                   **popen_kwargs) -> subprocess.Popen:
    """Popen 的独立进程组形态收敛点名（W5 spawn 面单源）。

    ``new_session=True`` ≡ 既有 spawn 位点的 ``start_new_session=True``
    字面（子进程 setsid 独立成组，超时强杀可带全组）；``new_session=False``
    平移 runner.py:7030 的动态 passthrough 语义（无独立进程组、SIGTERM 直杀
    直接子进程）。其余 kwargs（stdin/stdout/stderr/text 等）原样透传 Popen。

    ``keep_job_after_parent`` 仅 win32 后端有语义（Job 句柄移交子进程）；
    linux 无 job 对象、setsid 子进程本就独立于触发方生命周期，形参按
    签名对齐接收并忽略（两后端同构签名，调用方免平台分支）。
    """
    return subprocess.Popen(cmd, cwd=cwd, env=env,
                            start_new_session=new_session, **popen_kwargs)


def run_detached(cmd, cwd=None, env=None, *, new_session: bool = True,
                 **run_kwargs) -> subprocess.CompletedProcess:
    """subprocess.run 的独立进程组形态（run ≡ spawn + communicate + wait）。

    为既有 ``subprocess.run(..., start_new_session=True)`` 位点提供同参形态
    的收敛点名：CompletedProcess 消费形态、timeout 语义（超时杀子进程后抛
    TimeoutExpired）、capture_output/text 等 kwargs 逐位保留。
    """
    return subprocess.run(cmd, cwd=cwd, env=env,
                          start_new_session=new_session, **run_kwargs)


async def spawn_detached_async(cmd, cwd=None, env=None, *, new_session: bool = True,
                               shell: bool = False, **kwargs):
    """asyncio 子进程的独立进程组形态（W5 cli_runner 异步位点单源）。

    ``shell=True`` 接受 str 命令走 ``create_subprocess_shell``；缺省按 argv
    list 走 ``create_subprocess_exec``。``new_session`` 透传 asyncio 的
    start_new_session 语义（独立进程组：超时强杀可带全组）。stdin/stdout/
    stderr 等 kwargs 原样透传。

    入口形态守卫（290f18d02fe0）：缺省分支接受 str 命令宽容折 ``[cmd]`` 单
    元素表（防逐字符 argv 展开误用）；shell 分支非「str 或单元素 [串]
    序列」显式 ValueError（d99d44c4a26c：多元素序列的其余命令段会被静默
    丢弃、首元素非 str 被静默接受，均属误用形态，与 win32 后端同步拒绝）。
    """
    if shell:
        # shell 形态接受 str 或单元素列表（cli_runner 5.2 以 [str(cmd)] 单元素
        # 表表达「原 shell 串」——解包取串，避免 create_subprocess_shell 落
        # list 形态的 ValueError）；非「str 或单元素 [串] 序列」在此显式折算
        # ValueError（原样 cmd[0] 会 IndexError 误导为索引越界、多元素序列
        # 其余命令段静默丢弃致命令语义悄变；code-review item 290f18d02fe0 /
        # d99d44c4a26c 入口形态守卫）
        if not isinstance(cmd, str):
            if (not isinstance(cmd, (list, tuple)) or len(cmd) != 1
                    or not isinstance(cmd[0], str)):
                raise ValueError(
                    "shell=True 需要字符串命令或单元素 [shell 串] 序列，"
                    f"得到：{cmd!r}")
            cmd = cmd[0]
        return await asyncio.create_subprocess_shell(
            cmd, cwd=cwd, env=env, start_new_session=new_session, **kwargs)
    # argv 形态对 str 命令做宽容折算（*cmd 原样展开会把整串拆成逐字符 argv，
    # 如 "git status" → 程序名 "g"，以误导性 FileNotFoundError 失败；折 [cmd]
    # 单元素表＝整串作可执行名，入口拦截误用，与 _proc_path 对 pid 的入口
    # 校验纪律对齐；code-review item 290f18d02fe0）
    if isinstance(cmd, str):
        cmd = [cmd]
    return await asyncio.create_subprocess_exec(
        *cmd, cwd=cwd, env=env, start_new_session=new_session, **kwargs)


def terminate_graceful(proc, grace_s: float = TERM_GRACE_SECONDS) -> None:
    """单进程 SIGTERM→wait(grace)→SIGKILL 优雅终止纪律。

    进程组形态的单点是 proc_utils.kill_process_group（组内孙进程收整组），
    本接口为其单进程兜底形态：terminate 后限时等待，逾期 kill 补刀；收尾
    （communicate 排空等）差异化留调用方。
    """
    try:
        proc.terminate()
    except (ProcessLookupError, OSError):
        # 竞态退出窗口（returncode 尚未观测到 pid 已失效）：目标已亡即优雅
        # 终止语义已达，静默落入下方 wait 回收即可，不穿透本接口
        # （code-review item 48aa8189672f，与 win32 侧补刀路径守卫对齐）
        pass
    try:
        proc.wait(timeout=grace_s)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except (ProcessLookupError, OSError):
            # 补刀时进程已自然退出：终止语义已达，静默收口（同 item 48aa8189672f）
            pass


def kill_tree(target_pid: int, sig: int, *, caller: str, resolve: bool = False) -> bool:
    """守卫版 killpg：拒绝把信号发往调用者自身所在进程组（add-killpg-self-guard）。

    2026-10-07 两起同构事故：测试替身 proc 的 pid 怪值（0 等）流入产品清场
    代码，``os.killpg`` 命中调用者自身所在进程组，整个测试套件/批回归被团灭
    （ftrace 取证发送者＝pytest 主进程自身）。本守卫在任何清场击杀路径的
    信号发出前做统一校验，一次性根治所有替身 pid 怪值变体（含未来新增的）。

    两种入参形态（调用点按手上句柄显式选择，code review 逐点核对）：

    - ``resolve=True``（解析型）：``target_pid`` 为**组内成员 pid**（通常是
      ``Popen.pid``），先 ``os.getpgid(target_pid)`` 解析 pgid；解析失败
      （ProcessLookupError/OSError ＝ 组已不存在/权限不可判）走既有静默
      语义返回 False——该分支语义逐位不变，守卫不新增行为；
    - ``resolve=False``（直传型）：``target_pid`` 为**独立成组组长 pid**
      （spawn 侧 start_new_session=True 下 pgid==pid）或调用点已解析的
      pgid，直接作 pgid 使用。

    两个拒绝分支（命中即不发信号、记 WARNING（含调用点标识与目标 pgid）、
    按「组已不存在」语义返回 False；调用方对 False MUST NOT 再降级单 pid
    ``os.kill``——``os.kill(0, sig)`` 经同样折算是调用者自身组广播）：

    1. 解析结果 == ``os.getpgid(0)``（调用者自身所在进程组）——替身 pid 怪值
       解析到宿主组的事故形态（解析型 ``getpgid(0)`` 也返回自身组，同一
       分支拦截）；
    2. ``pgid <= 0``（仅直传型可达）——``os.killpg(0, sig)`` 经
       ``kill(-pgid)`` 折算等价 ``kill(0, sig)``＝向调用者自身进程组广播，
       数值上 ``0 != os.getpgid(0)`` 挡不住；负值折算为对任意 pid 的误投递
       （如 ``killpg(-1)`` ≡ ``kill(1)``）。非数值 pgid（None/str 型占位
       怪值）经入口 int() 收口同出口拒绝——与族纪律（pid_alive_signal
       726fe43ce12d / kill_group_alive b75e7b05ba5d）及 win32 后端同款收口
       （3fb18dd7a86c）对齐，占位 pid 流入清场链路不得崩溃调用方
       （code-review item c40e6213c535 补 linux 侧不对称遗漏）。

    返回 True＝信号已发出；False＝守卫拒绝或组已不存在（ESRCH 语义），
    调用方一律按既有「组已不存在」路径静默返回，不改变控制流。

    本实现为 core/proc_utils.py guard_killpg 的逐字平移（W3 上收 pal 单源）；
    os.killpg 的全库唯一直调位点随迁至此。
    """
    try:
        target_pid = int(target_pid)
    except (TypeError, ValueError, OverflowError):
        # 非数值目标 pid（None/str 型占位怪值）：resolve=True 下
        # os.getpgid(None/str) 抛 TypeError 不在捕获面、resolve=False 下
        # pgid <= 0 比较抛 TypeError，均会崩溃调用方；按「组已不存在」
        # 语义返回 False（code-review item c40e6213c535）。OverflowError
        # 同口径（int(inf) 非 ValueError，4d631e6c6be2）。
        _logger.warning(
            "killpg self-guard: caller=%s 非数值目标 pid=%r（替身怪值流入"
            "清场链路）— 拒绝发信号，按组不存在静默返回",
            caller, target_pid,
        )
        return False
    if resolve:
        try:
            pgid = os.getpgid(target_pid)
        except (ProcessLookupError, OSError, OverflowError):
            # OverflowError 同口径（超 C long 范围大整数 pid，如 1e300 经
            # int() 转换成功，在系统调用边界溢出，code-review item
            # 28aeea311756），与 pid_alive_signal 的收口对齐。
            return False  # 组已不存在：既有静默语义，逐位保持
    else:
        pgid = target_pid
    own_pgid = os.getpgid(0)  # pid 0 ＝ 调用者自身，恒可解析
    if pgid == own_pgid:
        _logger.warning(
            "killpg self-guard: caller=%s 目标组=调用者自身进程组 (pgid=%d)"
            " — 拒绝发信号，按组不存在静默返回",
            caller,
            pgid,
        )
        return False
    if pgid <= 0:
        _logger.warning(
            "killpg self-guard: caller=%s 非正 pgid=%d（killpg(0)/负值 经"
            " kill(-pgid) 折算等价自身组广播或误投递）— 拒绝发信号，按组"
            "不存在静默返回",
            caller,
            pgid,
        )
        return False
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, OSError, OverflowError):
        # OverflowError 同口径（超 C long 范围大整数 pgid 在系统调用边界
        # 溢出，code-review item 28aeea311756），与 pid_alive_signal 收口
        # 对齐。
        return False  # 组已不存在：既有静默语义，逐位保持
    return True


def bind_to_parent(sig: int = signal.SIGTERM) -> bool:
    """PR_SET_PDEATHSIG：父进程死亡时内核自动向本进程发 sig（泄漏即死）。

    平移自 dashboard/server.py _bind_parent_lifecycle 的 PDEATHSIG 纪律
    （PR_SET_PDEATHSIG = 1，linux/sched.h）。返回 True＝已设置；False＝
    非 Linux / libc 不可用 / prctl 失败——stderr 告警与「孤儿启动拒绝」
    等承载策略属消费端（server.py 平移链），不在本接口。
    """
    try:
        libc = ctypes.CDLL("libc.so.6", use_errno=True)
        # PR_SET_PDEATHSIG = 1（linux/sched.h）
        if libc.prctl(1, sig, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "prctl(PR_SET_PDEATHSIG) failed")
        return True
    except Exception:  # noqa: BLE001 — 非 Linux/libc 不可用按失败返回，策略留消费端
        return False


# ═══════════════════════════════════════════════════════════════════════
# B 进程情报
# ═══════════════════════════════════════════════════════════════════════

def _proc_path(pid, leaf: str = "") -> Path:
    """/proc/<pid>[/<leaf>] 路径构造（pid 纯数字校验防路径分段注入）。"""
    try:
        pid_int = int(pid)
    except (TypeError, OverflowError) as e:
        # 非数值 pid（含 None 型占位，int(None) 抛 TypeError 非 ValueError）
        # 与 inf 型 float pid（int(inf) 抛 OverflowError 非 ValueError，
        # code-review item 4d631e6c6be2）在此统一折算 ValueError：B 组全部
        # 读面的 except 只收 (OSError, ValueError)，裸 TypeError 会穿透崩溃
        # 调用方——与 pid_alive_signal（726fe43ce12d）/ kill_group_alive
        # （b75e7b05ba5d）及 win32 后端的双异常收口拉齐，占位 pid 怪值流入
        # 探活/清场链路不得崩溃调用方。
        raise ValueError(f"非法 pid：{pid!r}") from e
    pid_str = str(pid_int)
    if pid_str != str(pid).strip() or pid_int <= 0:
        raise ValueError(f"非法 pid：{pid!r}")
    return Path(PROCFS_ROOT, pid_str, leaf)


def read_cmdline_raw(pid: int) -> Optional[bytes]:
    """/proc/<pid>/cmdline 原始字节（NUL 分隔）；读不到（已退出/权限）→ None。

    消费形态分化留调用方：NUL→空格拼接（dashboard 占用者 cmdline）、NUL 切
    token（v2/fenix_session 的 argv 结构判据）等各按既有口径。
    """
    try:
        return _proc_path(pid, "cmdline").read_bytes()
    except (OSError, ValueError):
        return None


def cmdline_argv(pid: int) -> Optional[List[str]]:
    """/proc/<pid>/cmdline 切 argv token（NUL 分隔、utf-8 replace 解码、空段丢弃）。

    读不到 → None（调用方按各自保守方向处置）。
    """
    raw = read_cmdline_raw(pid)
    if raw is None:
        return None
    return [a.decode("utf-8", "replace") for a in raw.split(b"\0") if a]


def proc_stat_fields(pid: int) -> Optional[List[str]]:
    """读取 /proc/<pid>/stat，返回最后一个 ')' 之后的字段列表（首项即字段 3 state）。

    comm 字段（第 2 项）可含空格与括号，须从**最后一个** ')' 之后切分才是
    真正的状态字段区——这是 stat 解析的经典陷阱，此处单点收口，供存活判定
    （pid_alive_stat）与身份快照（proc_start_ticks）共用，避免同款解析在
    各模块漂移。

    读取失败（/proc 缺失、权限不足、非 Linux 等 OSError）或内容无右括号
    （畸形）返回 None。
    """
    try:
        with _proc_path(pid, "stat").open("rb") as f:
            data = f.read().decode("utf-8", "replace")
    except (OSError, ValueError):
        return None
    _, sep, tail = data.rpartition(")")
    if not sep:
        return None
    return tail.split()


def proc_start_ticks(pid: int) -> Optional[int]:
    """/proc/<pid>/stat 的 starttime 字段（字段 22，系统启动后的 tick 数），读不到返回 None。

    pid + starttime 唯一确定一个进程实例：原进程退出后 pid 被系统复用时，
    新进程的 starttime 必然不同——以此锚定登记项的收割目标（对 exec/argv
    变化免疫，starttime 在 fork 时即固定），serving_registry 登记制据此
    做 pid 复用防误杀。
    """
    fields = proc_stat_fields(pid)
    if fields is None or len(fields) < 20:
        return None
    try:
        return int(fields[19])
    except ValueError:
        return None


def pid_alive_stat(pid: int, zombie_is_dead: bool = False) -> bool:
    """/proc stat 口径的存活判定；僵尸态语义由 zombie_is_dead 显式选择。

    两种口径各有场景理由，由调用点显式参数选择而非隐式共享：

    - zombie_is_dead=True（v2_dev_server 孤儿清扫）：孤儿 dev-server 的父
      进程（已死 daemon 的 shell 链）可能不收尸，/proc 条目以 Z 态残留，
      须按已终止计，否则误补 SIGKILL 且漏计清理数；
    - zombie_is_dead=False：/proc 条目可读即存活（含 Z 态），与 kill(pid, 0)
      口径（pid_alive_signal）的「有主即活」保守方向一致。

    stat 不可读（/proc 缺失、权限、畸形）按已终止计（宁可少杀）。
    """
    fields = proc_stat_fields(pid)
    if fields is None:
        return False
    if zombie_is_dead and fields[:1] == ["Z"]:
        return False
    return True


def pid_alive_signal(pid: int) -> bool:
    """kill(pid, 0) 存在性判定：命中即存活（不区分僵尸态，够用）。

    EPERM 恰恰证明目标进程存在、仅属其他用户（无权发信号）——按存活。
    非正 pid（占位值 0、负值）按已终止计（code-review item 632cc2111da6），
    与 pid_alive_stat 经 _proc_path 拒绝非正 pid 的口径对齐。
    非数值 pid（含 None 型占位，int(None) 抛 TypeError 非 ValueError）同向
    按已终止计（code-review item 726fe43ce12d），与 kill_group_alive 的
    (TypeError, ValueError) 入参转换收口一致，不穿透布尔契约上抛。
    """
    try:
        pid = int(pid)
        if pid <= 0:
            # 非正 pid 按已终止计（code-review item 632cc2111da6）：pid=0 的
            # kill(0, 0) 探测的是调用者自身进程组、恒命中误判「存活」；负 pid
            # 经 kill(-pgid) 折算成对任意正组号的存在性探测。占位 pid 怪值
            # 流入清场/收割循环时不得据此跳过清理（kill_tree 自保护守卫同源
            # 的事故史），与 pid_alive_stat 的拒绝口径消分歧。
            return False
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OSError, TypeError, ValueError, OverflowError):
        # TypeError 同入异常口径（code-review item 726fe43ce12d）：int(None)
        # 抛 TypeError 非 ValueError，占位 pid 怪值（None 型）流入探活/清场
        # 链路按已终止计返回 False，与 kill_group_alive 的 (TypeError,
        # ValueError) 转换收口同向，不得让非数值 pid 直接崩溃调用方。
        # OverflowError 同口径（int(inf) 非 ValueError，4d631e6c6be2）。
        return False


def readlink_cwd(pid: int) -> Optional[str]:
    """/proc/<pid>/cwd 符号链接目标；读取失败/进程已消亡 → None。

    空串（僵尸态 readlink 成功但目标为空）**原样返回不折算**——realpath("")
    会落到调用者自身 cwd，构成身份误锚；调用方须按「无法核实」处置。
    """
    try:
        return os.readlink(str(_proc_path(pid, "cwd")))
    except (OSError, ValueError):
        return None


def parent_comm(pid: int) -> Optional[str]:
    """/proc/<pid>/comm（进程名，可经 PR_SET_NAME 写任意字节）strip 后文本。

    字节读 + replace 解码：严格解码的 UnicodeDecodeError（ValueError）会
    逃逸 OSError 处理器、违反「读取失败 → None」契约（dashboard 侧
    code-review 发现的陷阱平移）。读取失败 → None。
    """
    try:
        return _proc_path(pid, "comm").read_bytes().decode(
            "utf-8", "replace").strip()
    except (OSError, ValueError):
        return None


def proc_dir_mtime(pid: int) -> Optional[float]:
    """/proc/<pid> 目录 mtime＝该 PID 当前进程创建时刻（秒级近似）；读不到 → None。

    v2_dev_server 启动宽限豁免（新启进程本轮跳过）的时间锚。
    """
    try:
        return _proc_path(pid).stat().st_mtime
    except (OSError, ValueError):
        return None


def read_procfile(relpath: str) -> Optional[bytes]:
    """读 /proc/<relpath> 原始字节（杂项消费点单点：/proc/self/* 等）。

    relpath 为相对 /proc 的多段路径（如 "self/status"、"meminfo"）；
    ".." 段、绝对形态与 root 段拒绝（None），读取失败 → None。
    """
    rel = str(relpath).strip().lstrip("/")
    segs = rel.split("/")
    if not rel or ".." in segs:
        return None
    # procfs 符号链接产出段闭集拒绝（code-review item b9a3f0c02313）：root
    # 指向进程宿主根目录（/proc/<pid>/root，"self/root/etc/shadow" 借其穿越
    # 读宿主任意文件，".." 段校验拦不住，item 7e21e3584025）、cwd/exe 指向
    # 进程工作目录与可执行文件、fd/ 各项指向打开文件、ns/ 各项指向命名空间
    # 句柄、map_files/<addr> 指向进程地址空间映射文件（同为软链接穿越面，
    # code-review item 0e1d9d6d3c50）——均为可借链接解析离开 /proc 命名
    # 空间的逃逸面（如 "self/cwd/etc/passwd"、"self/fd/3"），与 root 同口径
    # 一律拒绝，把穿越面关死（纵深防御）。本接口消费面均为 self/* 常量
    # 路径，不受影响。
    if {"root", "cwd", "exe", "fd", "ns", "map_files"} & set(segs):
        return None
    try:
        return Path(PROCFS_ROOT, *segs).read_bytes()
    except (OSError, ValueError):
        # ValueError 同口径收口（code-review item af71b8c7347f）：Path 段含
        # 嵌入 null 字节时 read_bytes 抛 ValueError("embedded null byte")，
        # 不在 OSError 口径内；与 read_cmdline_raw/parent_comm/proc_dir_mtime/
        # proc_socket_links 同族读面对齐，不穿透「读取失败 → None」契约。
        return None


def kill_group_alive(pgid: int) -> Optional[bool]:
    """进程组探活三态（sig=0 存在性检查，不投递信号）。

    True＝killpg(pgid, 0) 命中（组存在且调用者有权）；False＝组已不存在
    （ProcessLookupError，确定性否定）；None＝组仍非空但无权探测（EPERM
    等 OSError，无法核实）。

    平移自 core/serving_registry.py kill_process_group 等待循环的组探活
    直调形态（4.2 上收单点）：等待循环须区分「组空 → 提前收口」与「无权
    → 按存活继续等待」两因，``kill_tree(sig=0)`` 的布尔折叠不表达该区分，
    故独立三态接口。非正 pgid 与 ESRCH 同向按 False（killpg 对负值/不存在
    组恒落 ProcessLookupError）；非数值 pgid 同按 False（int() 转换收口进
    异常口径，ValueError/TypeError 不穿透三态契约，code-review item
    b75e7b05ba5d）。
    """
    try:
        pgid = int(pgid)
    except (TypeError, ValueError, OverflowError):
        # 非数值 pgid（畸形入参，含 None 型占位）按组不存在计（code-review
        # item b75e7b05ba5d）：int() 转换收口进异常口径，ValueError/TypeError
        # （int(None) 抛 TypeError 非 ValueError）不穿透三态契约。
        # OverflowError 同口径（int(inf) 非 ValueError，4d631e6c6be2）。
        return False
    if pgid <= 0:
        return False
    try:
        os.killpg(pgid, 0)
        return True
    except (ProcessLookupError, OverflowError):
        # OverflowError 同口径（超 C long 范围大整数 pgid，如 1e300 经 int()
        # 转换成功，在系统调用边界溢出，code-review item 6da14ae86215）：
        # 确定性否定按组不存在计，不穿透三态契约，与 kill_tree /
        # pid_alive_signal 的族纪律对齐。
        return False
    except (OSError, ValueError):
        return None


def stdin_eof(proc) -> bool:
    """分层终止第一跳（stdin EOF 优雅层）：Linux 后端恒 False。

    Linux 终止纪律为信号面（SIGTERM→宽限→SIGKILL），不引入 stdin EOF
    层（零行为变化契约）；本接口为 Windows 分层协议（stdin-close →
    CTRL_BREAK → TerminateProcess）的签名兼容位——Windows kill 序列经
    pal.IS_WINDOWS 谓词显式调用，Linux 侧不触达。
    """
    return False


def exit_code_signal_name(exit_code) -> Optional[str]:
    """退出码 → 信号死法标记名；非信号死法形态 → None。

    平移自 runner._signal_kill_label 的 POSIX 闭集（W8 退出码映射平台化
    上收单源，runner 薄委托保留格式化）：负信号 -<N> 与 128+N 正数形态
    （129..159，shell 中转/其他 harness 上报形态）判信号死法；128 本身与
    ≥160 及 1..127 正数退出码不是信号死法。已知信号映射 SIGHUP/SIGINT/
    SIGKILL/SIGTERM，无法映射的信号号标 "unknown"（调用方如实带
    returncode，不得猜测信号发出者）。
    """
    if not isinstance(exit_code, int) or exit_code == 0:
        return None
    if exit_code < 0:
        signum = -exit_code
    elif 129 <= exit_code <= 159:
        signum = exit_code - 128
    else:
        return None
    return {1: "SIGHUP", 2: "SIGINT", 9: "SIGKILL",
            15: "SIGTERM"}.get(signum, "unknown")


def orphaned_process() -> bool:
    """孤儿启动判据：父进程已亡、本进程被 init 收养（``os.getppid() == 1``）。

    平移自 dashboard/server.py _bind_parent_lifecycle 的既有判据（逐位
    等价——消费方平移到 pal 调用后 Linux 语义零变化）；Windows 后端同缝
    换「父进程已不存在」判定（无 pid 1 收养模型）。
    """
    return os.getppid() == 1


# procfs 挂载根（内核进程表文件系统）。业务代码的 procfs 路径构造一律引用
# 本常量，禁再写字面量（6.1 守卫按「字符串常量含 /proc/」断言，字面量唯一
# 豁免位是 core/platform/ 包）。既有测试缝经消费模块的 Path 构造拦截
# （dashboard 侧 _patch_proc_files patch 的是 server.Path，fake_path 按拼合
# 完成后的完整路径串匹配），常量化不改变拦截形态。
PROCFS_ROOT = "/proc"


def proc_pids() -> List[str]:
    """/proc 下全部数字 pid 目录名（进程枚举单点；/proc 不可用抛 OSError）。

    故意**不吞** OSError：既有调用方（fenix_session._procs_matching 的
    「procfs 不可用 → OSError 上抛交调用方判未运行」、systemd_hosting 的
    「→ None」、serving_reclaim 的「→ True fail-safe」）各自的降级方向
    不同，吞成空表会把「无法枚举」伪装成「无进程」，破坏调用方语义契约；
    上抛由调用方按各自方向处置。
    """
    return [name for name in os.listdir(PROCFS_ROOT) if name.isdigit()]


# 合法 env 键名（/proc/<pid>/environ 可能含 bash 导出的函数键 `BASH_FUNC_…%%`
# 等，写入 EnvironmentFile 会被 systemd 拒绝整行解析，跳过）。原
# systemd_hosting._ENV_KEY_RE，W3 上收公开单源（environ 捕获与候选稿过滤
# 同用此单点，systemd_hosting 以 _ENV_KEY_RE 别名再导出）。
ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def process_environ(pid: int) -> dict:
    """读 /proc/<pid>/environ 为 dict（不可读/已退出 → 空 dict）。

    键集来源为在跑进程的实环境（design R1：非白名单凭记忆——漏掉 load-bearing
    键会让迁移后 agent run 全灭）。非法键名/含换行的值（bash 导出函数等）跳过：
    EnvironmentFile 行格式装不下，整行会被 systemd 拒解析。

    平移自 core.systemd_hosting.read_process_env（W3 D/B 组上收单源）。
    """
    try:
        raw = _proc_path(int(pid), "environ").read_bytes()
    except (OSError, TypeError, ValueError, OverflowError):
        # TypeError 同入异常口径（code-review item 6a1435d49d45）：调用点的
        # int(pid) 先于 _proc_path 执行，None 型占位在此抛 TypeError 非
        # ValueError，须就地收口——按「不可读」返空 dict，不穿透契约上抛。
        # OverflowError 同口径（int(inf) 非 ValueError，4d631e6c6be2）。
        return {}
    env = {}
    for chunk in raw.split(b"\0"):
        if not chunk:
            continue
        key, sep, value = chunk.decode("utf-8", "replace").partition("=")
        if not sep or not ENV_KEY_RE.match(key):
            continue
        if "\n" in value or "\r" in value:
            continue
        env[key] = value
    return env


def find_port_owner(port: int) -> Optional[dict]:
    """定位占用目标端口的进程。

    返回 {"pid": int, "cmdline": str, "starttime": int|None} 或 None
    （无占用 / 无法判定）。

    判定（inode 映射，避免 /proc/<pid>/net/tcp 按网络命名空间而非进程返回错误 PID）：
    1. 读 /proc/net/tcp（及 /proc/net/tcp6）收集监听目标端口的**全部** socket
       inode（不取首条，与 listen_inodes_for_port 的收集纪律对齐），地址匹配
       127.0.0.1 / 0.0.0.0 通配（IPv4）与 :: 通配 / ::1（IPv6）
       （code-review item 9df14cc4442f）；
    2. 遍历 /proc/<pid>/fd/* 软链接，匹配 socket:[inode] 得到真正持有该
       端口的 PID（按 pid 去重）；
    3. 读取该进程 cmdline。

    端口契约 0..65535：越界入参留痕按 None 返回，不做掩码折算（code-review
    item 410d9030185c）。多个不同进程持有同端口 LISTEN socket 时占用者
    判定不唯一（表行序内核决定非确定，取首条会让接管决策落在非预期进程
    上），按「无法判定」留痕返回 None（code-review item ccd773f6c5da）。

    平移自 core/dashboard/server.py _find_dashboard_occupant（含探测异常
    stderr 留痕与「匹配不上即不接管」保守语义）；starttime 经
    proc_start_ticks 单点（接管方 kill 前据此复核进程身份，防「查询后目标
    死亡、PID 被复用」误杀，code-review item 5612e191a8f5）。
    """
    try:
        port_int = int(port)
        # 端口契约 0..65535（code-review item 410d9030185c）：旧实现
        # ``port & 0xffff`` 掩码折算会把越界输入静默映射成另一端口的占用者
        # （如 69080 → 3500），本结果用于占用者呈现与接管决策，折算等于把
        # 上游输入缺陷放大为对无关进程的误判——留痕按「无占用者」返回。
        if not 0 <= port_int <= 0xFFFF:
            sys.stderr.write(
                f"dashboard 端口占用者探测入参越界 {port_int}"
                f"（合法 0..65535，按无占用者处理）\n")
            return None
        port_hex = f"{port_int:04X}"
        # 匹配形态放宽（code-review item 9df14cc4442f）：bind 127.0.0.1:port 对
        # 0.0.0.0 通配、IPv6 通配（::）或 ::1 上的监听同样 EADDRINUSE，旧实现
        # 只扫 IPv4 表 /proc/net/tcp 且仅认 0100007F，此时定位不到占用者、
        # serve() 只能报「未知进程（PID ?）」。现补充扫描 /proc/net/tcp6（禁用
        # IPv6 的机器上该文件不存在，按无此表跳过）；IPv6 地址列 32 hex、按
        # 32 位字小端打印，通配 :: 为全零、::1 为 …01000000。匹配不上仍返回
        # None——「匹配不上即不接管」的保守语义不变。
        # 匹配面口径（code-review item f0bb849de28b）：白名单仅覆盖环回
        # （127.0.0.1/::1）与通配（0.0.0.0/::）四种监听形态；dashboard 绑到
        # 其他本机地址（如 192.168.x.x）监听时表行匹配不上，按无占用者返回、
        # 接管决策退化为「未知进程」——属「匹配不上即不接管」保守语义的
        # 既有保守面（仅匹配环回/通配监听），不改匹配面扩地址收集以免行为
        # 变更。
        v4_addrs = ("0100007F", "00000000")  # 127.0.0.1 / 0.0.0.0 通配
        v6_addrs = (
            "0" * 32,  # :: 通配
            "00000000000000000000000001000000",  # ::1
        )
        inodes: List[str] = []
        for net_table, listen_addrs in (
            (Path(PROCFS_ROOT, "net/tcp"), v4_addrs),
            (Path(PROCFS_ROOT, "net/tcp6"), v6_addrs),
        ):
            if not net_table.exists():
                continue
            for line in net_table.read_text(
                encoding="utf-8", errors="replace"
            ).split("\n")[1:]:
                parts = line.split()
                # 字段数护栏按实际取用下标（inode 是第 10 列）判定（code-review item
                # aaf3f304a0de）：旧实现只查 `len(parts) < 4`，而下方读 `parts[9]`——
                # 4~9 个字段的截断/畸形行会抛 IndexError，被外层 `except Exception:
                # return None` 吞掉，使「解析失败」与「无占用者」不可区分；调用方据此
                # 打印误导性的「未知进程」并非 0 退出，而不是接管陈旧 dashboard 实例。
                if len(parts) < 10:
                    continue
                local = parts[1]
                state = parts[3]
                if state != "0A":  # 0A = LISTEN
                    continue
                if ":" not in local:
                    continue
                addr, p = local.split(":", 1)
                if p.upper() == port_hex and addr.upper() in listen_addrs:
                    # 全量收集不取首条（code-review item ccd773f6c5da）：通配
                    # 与具体地址可被不同进程同时 LISTEN，表行序由内核决定非
                    # 确定，命中首条即 break 会跨次调用返回不同占用者——与
                    # listen_inodes_for_port 的收集纪律对齐。
                    inodes.append(parts[9])
        if not inodes:
            return None
        # 通过 /proc/<pid>/fd 软链接匹配 inode → 真正持有端口的 PID
        targets = {f"socket:[{inode}]" for inode in inodes}
        owners: List[dict] = []
        for pid_dir in Path(PROCFS_ROOT).glob("[0-9]*"):
            fd_dir = pid_dir / "fd"
            if not fd_dir.is_dir():
                continue
            try:
                for link in fd_dir.iterdir():
                    try:
                        target = os.readlink(str(link))
                    except OSError:
                        continue
                    if target in targets:
                        # cmdline 读面单点收口 read_cmdline_raw（对照表 B 组
                        # 注记，其 docstring 已把「NUL→空格拼接」列为本处消费
                        # 形态，code-review item ef8aa8ff8da3）：读不到（OSError
                        # →None）按既有 OSError 兜底折算空串，输出行为不变。
                        pid = int(pid_dir.name)
                        raw = read_cmdline_raw(pid)
                        cmdline = (raw.replace(b"\x00", b" ").decode(
                            "utf-8", "replace").strip()
                            if raw is not None else "")
                        owners.append({"pid": pid, "cmdline": cmdline,
                                       "starttime": proc_start_ticks(pid)})
                        break  # 该 pid 已确证持有监听 socket，无需扫余项 fd
            except OSError:
                continue
        if len(owners) > 1:
            # 多个进程持有同端口 LISTEN socket：占用者判定不唯一，静默取首条
            # 会让接管决策落在非预期进程上——按「无法判定」保守返回 None 并
            # 留痕（「匹配不上即不接管」的同向延伸，调用方接管策略对 None
            # 既有保守处置）。
            sys.stderr.write(
                f"dashboard 端口 {port_int} 存在多个占用者 PID "
                f"{', '.join(str(o['pid']) for o in owners)}"
                f"（判定不唯一，按无占用者处理）\n")
            return None
        return owners[0] if owners else None
    except Exception as e:  # noqa: BLE001 — 探测失败≠无占用者，兜底 None 保行为
        # 探测失败≠无占用者（code-review item 532de62ce081）：兜底仍返回 None
        # 保持行为不变，但写一行 stderr 留痕，与「端口确实空闲」区分，便于排查。
        sys.stderr.write(f"dashboard 端口占用者探测异常（按无占用者处理）: {e}\n")
        return None


def listen_inodes_for_port(port: int) -> List[str]:
    """取 port 当前全部 LISTEN socket 的 inode（/proc/net/tcp[6]；无则空表）。

    /proc/net/tcp 固定布局：local_address 形如 0100007F:4A38（IP:十六进制
    端口）、第 4 列 st=0A 即 LISTEN、第 10 列为 socket inode。收集该端口
    全部 LISTEN 条目而非首条：wildcard（00000000/::）与具体地址（如
    0100007F）可被不同进程同时 LISTEN 同一端口，只取首条可能命中他方
    socket 的 inode，导致身份收口误判。

    平移自 core/v2_dev_server.py _listen_inode。

    port 入参在入口 int() 归一（code-review item 6b8b54f6ef1c）：表内
    ``int(…, 16) == port`` 对 str 形态入参恒不等、会无告警地返回空表——
    「未监听」的保守误判零留痕。对齐 find_port_owner 的入参收口纪律：
    畸形值（含 None 型占位，int(None) 抛 TypeError 非 ValueError）留痕
    按「无监听」返空表，越界值（0..65535 之外）同套留痕返空表
    （code-review item fc74f3335509），与「无则空表」契约及调用方重试窗
    兜底同向。
    """
    inodes: List[str] = []
    try:
        port = int(port)
    except (TypeError, ValueError, OverflowError):
        # OverflowError 同口径（int(inf) 抛 OverflowError 非 ValueError，
        # 4d631e6c6be2 家族纪律，code-review item 881da434e932）：不穿透
        # 「无则空表」契约，调用方重试窗兜底照常收到空表。
        sys.stderr.write(
            f"listen_inodes_for_port 端口入参畸形 {port!r}"
            f"（合法 0..65535，按无监听处理）\n")
        return []
    if not 0 <= port <= 0xFFFF:
        # 越界整数此前零留痕、因表内端口恒不等而静默返空表，「为何探测
        # 不到监听」排查零线索；对齐 find_port_owner（410d9030185c）的
        # 越界留痕纪律（code-review item fc74f3335509）。
        sys.stderr.write(
            f"listen_inodes_for_port 端口入参越界 {port}"
            f"（合法 0..65535，按无监听处理）\n")
        return []
    for table in (f"{PROCFS_ROOT}/net/tcp", f"{PROCFS_ROOT}/net/tcp6"):
        # 解码与异常口径对齐 find_port_owner（code-review item 95f7574ff21e）：
        # strict 解码的 UnicodeDecodeError（ValueError）不在 except OSError
        # 口径内，一旦触发会穿透「无则空表」契约直接上抛。
        try:
            rows = Path(table).read_text(
                encoding="utf-8", errors="replace").splitlines()[1:]
        except (OSError, ValueError):
            continue
        for row in rows:
            fields = row.split()
            try:
                if fields[3] == "0A" and int(fields[1].rsplit(":", 1)[1], 16) == port:
                    inodes.append(fields[9])
            except (IndexError, ValueError):
                continue
    return inodes


def proc_socket_links(pid: int) -> Optional[List[str]]:
    """/proc/<pid>/fd/* 全部软链接目标（socket:[inode] 等形态混含）。

    单个 fd 可能在遍历间隙被对端关闭（readlink 落 ENOENT）：跳过该 fd 继续
    扫余项；procfs 目录整体不可读 → None（调用方按「本轮放弃」处置，交由
    各自重试窗兜底）。平移自 v2_dev_server._port_listened_by 的扫描内层。
    """
    try:
        fd_dir = _proc_path(pid, "fd")
        links: List[str] = []
        for fd in fd_dir.iterdir():
            try:
                links.append(os.readlink(str(fd)))
            except OSError:
                continue
        return links
    except (OSError, ValueError):
        return None


def process_tree_cpu_seconds(proc) -> Optional[float]:
    """run 子进程进程树的累计 CPU 时间（秒），不可解析返回 None。

    decouple-codefix-review-lanes 看门狗判据 2（design D2）：网络僵死的 run
    表现为「进程活着但 CPU 停止增长」（09-24 事故：2h20m 仅 49s CPU），单
    mtime 判据会被这种形态欺骗，故看门狗以 mtime + CPU 双判据同时无进展
    才判定停滞。读 /proc/<pid>/stat 的 utime+stime（含其后代进程树——审查
    run 的 scan 子进程经 execvp 后以 node/ocr 形态挂在 CLI 子进程下，只看
    顶层 pid 会漏掉真实负载）；任一环节不可解析（进程已退出 / 非 Linux /
    权限不足）返回 None，调用方按 fail-open 不触发（看门狗宁可漏杀不可误杀，
    且无进程句柄时 cancel_run 也无从终止）。

    ``proc`` 为 subprocess.Popen 或等价句柄（只需 .pid 属性）；子进程遍历用
    内核提供的 /proc/<pid>/task/<tid>/children（比全表扫 /proc 匹配 ppid 便宜
    且无「孙进程在遍历间隙被收养」的误判面）。

    平移自 core/agent_runner/maintenance_runs.py agent_process_cpu_seconds。
    """
    pid = getattr(proc, "pid", None)
    try:
        pid = int(pid)
    except (TypeError, ValueError, OverflowError):
        # 非数值 pid 句柄（含 None 型占位，int(None) 抛 TypeError 非
        # ValueError）按「不可解析」返回 None（code-review item
        # 75b167590119）：`pid <= 0` 对 str 等形态抛 TypeError 穿透契约，
        # 收口进异常口径与 pid_alive_signal（726fe43ce12d）/
        # kill_group_alive（b75e7b05ba5d）/ is_alive_with_identity
        # （6a1435d49d45）同族一致。
        # OverflowError 同口径（int(inf) 非 ValueError，4d631e6c6be2）。
        return None
    if not pid or pid <= 0:
        return None
    ticks = 0.0
    read_any = False
    seen: set = set()
    queue = [int(pid)]
    try:
        clk_tck = os.sysconf("SC_CLK_TCK")
    except (ValueError, OSError, AttributeError):
        clk_tck = 100.0
    if not clk_tck:
        clk_tck = 100.0
    while queue:
        cur = queue.pop()
        if cur in seen:
            continue
        seen.add(cur)
        try:
            with _proc_path(cur, "stat").open("rb") as f:
                stat = f.read()
        except (OSError, ValueError):
            # ValueError＝_proc_path 对非正/畸形 pid 的拒绝（children 读面在
            # 遍历间隙产出的怪值）：按该节点不可读跳过（code-review item
            # 2067d12f4edd，procfs 路径构造与 B 组其余读面统一收口 _proc_path）。
            continue
        # stat 的 comm 字段可含空格/括号，以最后一个 ')' 切开取其后字段
        rparen = stat.rfind(b")")
        if rparen < 0:
            continue
        fields = stat[rparen + 2 :].split()
        # fields[11]=utime fields[12]=stime（14th/15th 列，state 从 fields[0] 起）
        if len(fields) < 13:
            continue
        try:
            ticks += int(fields[11]) + int(fields[12])
        except ValueError:
            continue
        read_any = True
        # 逐线程 children 汇总（同 pid 多线程时 children 记录在各 task 下）；
        # with 形态保证迭代中断（下方 except OSError 跳过）时目录 fd 确定性
        # 释放，不依赖解释器 GC 兜底（code-review item 47ebba19ec0e——长驻
        # daemon 看门狗高频轮询下的句柄确定性收口）
        try:
            with os.scandir(_proc_path(cur, "task")) as task_it:
                for tid_dir in task_it:
                    try:
                        with _proc_path(
                            cur,
                            f"task/{tid_dir.name}/children").open("rb") as f:
                            queue.extend(int(x) for x in f.read().split())
                    except (OSError, ValueError):
                        continue
        except OSError:
            continue
    if not read_any:
        # 顶层 pid 就读不到（已退出/权限）→ 判据不可用，调用方 fail-open
        return None
    return ticks / clk_tck


# is_alive_with_identity 的合法锚键（未知锚键拒绝——锚定接口的静默漏锚会
# 把「应锚定」悄悄降级为无条件探活）
_IDENTITY_ANCHOR_KEYS = ("start_ticks", "cwd_real", "cwd_prefix")


def is_alive_with_identity(pid: int, identity) -> Optional[bool]:
    """身份锚定探活，fail-closed 三态：True＝锚定命中 / False＝失配 / None＝无法核实。

    ``identity`` 为锚定字典或其列表（列表＝备选析取，任一备选命中即 True；
    单字典即单锚合取）。合法锚键：

    - ``start_ticks``：/proc stat starttime 等值（pid 复用防护，对 exec/argv
      变化免疫）；
    - ``cwd_real``：cwd 经 realpath 归一后全等（消解符号链接/挂载拼写差异）；
    - ``cwd_prefix``：cwd realpath 位于该目录之下（前缀按目录边界
      ``+ os.sep`` 匹配，防同前缀更长目录名误归属——locks 侧
      worktrees-backup/ 先例）。

    三态语义（平移 serving_registry._harvest_identity_ok 的一般化）：备选内
    任一锚确定性失配 → 该备选 False；锚底层读面不可得（进程已退出、/proc
    不可读、僵尸态空 cwd）→ 该备选 None（无法核实）；全备选 False 且存在
    None → None；全备选 False 且无 None → False；任一备选 True → True。
    调用方对 None 按各自保守方向处置（登记制→视存活、清扫→跳过等），
    本接口不代选。
    """
    if identity is None:
        # None 型占位与空列表同口径折进契约异常（code-review item
        # ea0161a9722e）：裸 list(None) 的 TypeError 穿透本接口以 ValueError
        # 表达的契约面，与同族占位怪值收口纪律一致
        raise ValueError("identity 须为至少一个锚定字典（或其非空列表）")
    try:
        alternatives = [identity] if isinstance(identity, dict) else list(identity)
    except TypeError as e:
        # 不可迭代占位怪值（int/float 等）list() 抛裸 TypeError：收口进本
        # 接口 ValueError 契约面（与上方 None 收口及空容器分支同文案，同族
        # 占位怪值统一 ValueError 纪律——str 形态经 list('abc') 折成字符
        # 备选再撞下方 ValueError，int 型怪值不再击穿只捕 ValueError 的
        # 调用方；code-review item c9484b17d167）
        raise ValueError("identity 须为至少一个锚定字典（或其非空列表）") from e
    if not alternatives:
        raise ValueError("identity 须为至少一个锚定字典（或其非空列表）")
    try:
        pid = int(pid)
    except (TypeError, ValueError, OverflowError):
        # 非数值 pid（含 None 型占位）按「无法核实」（None）返回（code-review
        # item 6a1435d49d45）：int() 转换收口进异常口径，与 pid_alive_signal
        # （726fe43ce12d）/ kill_group_alive（b75e7b05ba5d）同族双异常收口
        # 一致，不穿透三态契约上抛。
        # OverflowError 同口径（int(inf) 非 ValueError，4d631e6c6be2）。
        return None
    any_unknown = False
    for alt in alternatives:
        if not isinstance(alt, dict) or not alt:
            # 空锚定字典（零锚）会静默退化为无条件命中——锚定接口的静默
            # 漏锚与无条件放行同罪，显式拒绝
            raise ValueError(f"锚定备选须为非空 dict：{alt!r}")
        unknown_keys = set(alt) - set(_IDENTITY_ANCHOR_KEYS)
        if unknown_keys:
            raise ValueError(f"未知身份锚键：{sorted(unknown_keys)}（合法："
                             f"{list(_IDENTITY_ANCHOR_KEYS)}）")
        verdict = _identity_alternative_match(pid, alt)
        if verdict is True:
            return True
        if verdict is None:
            any_unknown = True
    return None if any_unknown else False


def _identity_alternative_match(pid: int, alt: dict) -> Optional[bool]:
    """单备选合取判定：任一锚确定性失配 → False；任一锚不可核实 → None。"""
    if "start_ticks" in alt:
        want = alt["start_ticks"]
        if want is None:
            return None
        got = proc_start_ticks(pid)
        if got is None:
            return None  # 读不到（已退出/权限）→ 无法核实
        # start_ticks 锚值非数值（str 占位、畸形反序列化产物等怪值）按
        # 「锚值不可核实」折算 None，不穿透三态契约（code-review item
        # a36844bb9a01，win32 后端同构点同步收口；pid_alive_signal
        # 726fe43ce12d / kill_group_alive b75e7b05ba5d 同族双异常口径——
        # int(None) 抛 TypeError 非 ValueError），OverflowError 同口径
        # （int(inf) 非 ValueError，4d631e6c6be2）。
        try:
            want_ticks = int(want)
        except (TypeError, ValueError, OverflowError):
            return None
        if got != want_ticks:
            return False  # 确定性失配：starttime 在 fork 时固定，不等即换进程
    if "cwd_real" in alt or "cwd_prefix" in alt:
        if ("cwd_real" in alt and (
                alt["cwd_real"] is None or not str(alt["cwd_real"]).strip())) or (
                "cwd_prefix" in alt and (
                    alt["cwd_prefix"] is None
                    or not str(alt["cwd_prefix"]).strip())):
            return None  # cwd 锚值为 None/空白串 → 无法核实（与 start_ticks
            # 锚 None 分流同构：realpath(str(None)) 会折成相对调用者 cwd 的
            # 字面路径 'None'、realpath("") 直接折成调用者 cwd，产出确定性
            # False 失配/前缀假命中误杀锚定消费方，code-review item
            # a186408cbdac / 01418820ec5a；win32 后端同构点同口径）
        link = readlink_cwd(pid)
        if not link:
            return None  # 空串（僵尸态）或读不到 → 无法核实（realpath("") 会
            # 落到调用者自身 cwd，绝不可折算，防身份误锚）
        cwd_real = os.path.realpath(link)
        if "cwd_real" in alt and cwd_real != os.path.realpath(str(alt["cwd_real"])):
            return False
        if "cwd_prefix" in alt:
            base_real = os.path.realpath(str(alt["cwd_prefix"]))
            if cwd_real != base_real and not cwd_real.startswith(base_real + os.sep):
                return False
    return True


def process_info(pid: int) -> Optional[dict]:
    """具名进程情报快照（B 组钉死接口，PID 复用防护统一在此）。

    返回 ``{alive, cmdline, exe, cwd, ppid, start_token}``：全部字段经
    既有低位原语复合读取，各自独立、允许部分缺席（快照语义，单一读面
    失败不整体作废）。``alive``/``ppid``/``start_token`` 恒出自同一次
    stat 读取（code-review item 78fde0c13fa5：各经低位原语独立重读会在
    读取间隙进程退出/pid 复用时拼出自相矛盾的快照）。``cmdline``/``exe``/
    ``cwd`` 晚于该 stat 独立重读 /proc，读毕以 starttime 复核（重读
    /proc/<pid>/stat 比对 start_token，不一致＝pid 已易主→整组折 None，
    code-review item f7a015832ead）收敛跨实例混读——复核本身仍有窗口，
    属收敛非消除，不保证与 start_token 绝对同实例。``start_token`` 即
    本次 fields 的 starttime（proc_start_ticks 单源同字段）：pid +
    starttime 唯一确定一个进程实例，复用防护锚定统一以
    此为身份令牌（SPEC-2 win32 后端同缝换 CreationTime）。``alive`` 取
    pid_alive_stat 缺省口径（stat 可读即存活，与 kill(pid, 0) 的
    「有主即活」保守方向一致；僵尸态语义由调用方经 pid_alive_stat 显式
    另判）——本快照内 fields 读得即 True。

    /proc 整体读不到（已退出、procfs 缺失、非法 pid）→ None：fail-closed
    按死处置——情报接口拿不到情报，不伪装成「活着但字段全空」。
    """
    fields = proc_stat_fields(pid)
    if fields is None:
        return None
    try:
        exe = os.readlink(str(_proc_path(pid, "exe")))
    except (OSError, ValueError):
        exe = None  # 无读权限（ptrace 限制）/已退出/内核线程无 exe → 缺席
    try:
        ppid = int(fields[1])
    except (IndexError, ValueError):
        ppid = None  # 畸形 stat（护栏口径与 proc_start_ticks 一致）→ 缺席
    try:
        start_token = int(fields[19])
    except (IndexError, ValueError):
        start_token = None  # 同上护栏口径（len<20 或非数值）→ 缺席
    # cmdline/cwd（含上方 exe）均晚于 fields 那次 stat 独立重读 /proc：
    # 读取间隙进程退出且 pid 被复用时，会读到新实例的值与旧实例
    # start_token 拼成跨实例组合（code-review item f7a015832ead）。读毕
    # 以 proc_start_ticks 重读 starttime 复核：与 start_token 不一致＝pid
    # 已易主→晚读字段整组折 None。复核自身仍留窗口（复核读之后仍可
    # 复用），属收敛非消除；取证快照调用频度（非热路径，全仓无轮询
    # 消费点）承受得起每调用一次额外 /proc stat 读，故选复核而非仅在
    # docstring 登记不保证。start_token 缺席（畸形 stat）时无从锚定，
    # 保持原样不折；复核读失败（恰在读取后退出、pid 未及复用）说明
    # 晚读值大概率仍属原实例，不据「核实不到」过度折算。
    cmdline = cmdline_argv(pid)
    cwd = readlink_cwd(pid)
    if start_token is not None:
        recheck = proc_start_ticks(pid)
        if recheck is not None and recheck != start_token:
            exe = None
            cmdline = None
            cwd = None
    return {
        # alive 与 start_token 均派生自上方同一次 stat 读取（code-review item
        # 78fde0c13fa5）：原先各经 pid_alive_stat / proc_start_ticks 独立重读，
        # 读取间隙进程退出/pid 复用会拼出自相矛盾的快照组合。fields 读得即
        # pid_alive_stat 缺省口径的「可读即存活」（含 Z 态，僵尸态语义仍由
        # 调用方经 pid_alive_stat 显式另判）；start_token 与 proc_start_ticks
        # 同取 fields[19]（护栏口径一致）。
        "alive": True,
        "cmdline": cmdline,
        "exe": exe,
        "cwd": cwd,
        "ppid": ppid,
        "start_token": start_token,
    }


# ═══════════════════════════════════════════════════════════════════════
# C 文件锁
# ═══════════════════════════════════════════════════════════════════════

def flock_exclusive(fileobj, *, nonblocking: bool = False) -> None:
    """对已打开的锁文件做单次 ``LOCK_EX``（nonblocking 时 | ``LOCK_NB``）flock。

    core/ 全部 flock syscall 的单源原语（C 组，平移自 fs_utils 同名原语）：
    需要自持 fd 管理锁生命周期的消费点各自保留既有轮询节奏 / errno 分类 /
    降级策略，syscall 调用收口于此。fileobj 接受文件对象或 fd（fcntl.flock
    两种形态均接受）。失败抛 OSError，errno 原样上抛。
    """
    flags = fcntl.LOCK_EX | (fcntl.LOCK_NB if nonblocking else 0)
    fcntl.flock(fileobj, flags)


def flock_release(fileobj) -> None:
    """``LOCK_UN`` 释放（close 亦隐式释放；失败处理策略归调用方，原样上抛）。"""
    fcntl.flock(fileobj, fcntl.LOCK_UN)


@contextmanager
def _lock_handle(lock_f):
    """持锁句柄：yield 锁内区间，退出时 LOCK_UN + close（与 with_file_lock 同纪律）。"""
    try:
        try:
            yield lock_f
        finally:
            flock_release(lock_f)
    finally:
        # close 不依赖 LOCK_UN 成败（code-review item 32c402109b87）：release
        # 落 OSError 时 fd 也必须回收，否则长驻进程每次退出累积泄漏一个 fd；
        # with_file_lock 的 ``with open`` 外框对 close 提供同款无条件保证。
        lock_f.close()


def _open_companion_lock(path: Path):
    """``.<name>.lock`` 伴生锁文件打开（布局与 fs_utils.with_file_lock 同源）。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    return open(path.parent / f".{path.name}.lock", "w")


def try_lock(path):
    """单次 ``LOCK_EX | LOCK_NB`` 抢伴生锁；成功返回持锁句柄，他方持锁返回 None。

    fail-fast 形态出口（无轮询）：仅「锁被占」类 errno（EAGAIN/EACCES）→
    None；flock 本身不可用（特殊文件系统等其余 errno）→ 抛
    ``FileLockUnavailable``。用法::

        lock = pal.try_lock(path)
        if lock is None:
            ...  # 他方持锁降级路径
            return
        with lock:
            ...  # 锁内区间
    """
    lock_f = _open_companion_lock(path)
    try:
        flock_exclusive(lock_f, nonblocking=True)
    except OSError as e:
        lock_f.close()
        if e.errno in (errno.EACCES, errno.EAGAIN):
            return None
        raise FileLockUnavailable(f"文件系统不支持 flock（errno={e.errno}）") from e
    except BaseException:
        lock_f.close()
        raise
    return _lock_handle(lock_f)


def exclusive_lock(path, timeout_s: Optional[float] = None):
    """``LOCK_EX`` 抢伴生锁；``timeout_s=None`` 无限阻塞（现行缺省语义），有限值限时轮询。

    锁文件布局 / 轮询节奏（50ms）/ 两因分类与 fs_utils.with_file_lock 同源：
    仅 EAGAIN/EACCES 值得重试，其余 errno 立即抛 ``FileLockUnavailable``；
    限时未抢到抛 ``FileLockBusy``。成功返回持锁句柄（用法同 try_lock）。
    """
    lock_f = _open_companion_lock(path)
    acquired = False
    try:
        if timeout_s is None:
            # 无限阻塞路径同套两因分类（code-review item 25ab2df665e2）：
            # 特殊文件系统不支持 flock（EINVAL 等）时不再裸上抛原始 OSError，
            # 与限时轮询路径对同一 errno 的分类口径对齐（调用方按契约捕
            # FileLockUnavailable 降级留痕两种 timeout 取值都接得到）。
            # EAGAIN/EACCES 在阻塞形态不会出现，万一出现按原值放行保留
            # 既有异常身份。
            try:
                flock_exclusive(lock_f)
            except OSError as e:
                if e.errno not in (errno.EACCES, errno.EAGAIN):
                    raise FileLockUnavailable(
                        f"文件系统不支持 flock（errno={e.errno}）") from e
                raise
        else:
            deadline = time.monotonic() + max(0.0, float(timeout_s))
            while True:
                try:
                    flock_exclusive(lock_f, nonblocking=True)
                    break
                except OSError as e:
                    if e.errno not in (errno.EACCES, errno.EAGAIN):
                        raise FileLockUnavailable(
                            f"文件系统不支持 flock（errno={e.errno}）") from e
                    if time.monotonic() >= deadline:
                        raise FileLockBusy(
                            f"限时 {float(timeout_s):g}s 内未抢到锁（他方持锁）"
                        ) from e
                    time.sleep(0.05)
        acquired = True
    finally:
        if not acquired:
            lock_f.close()
    return _lock_handle(lock_f)


# ═══════════════════════════════════════════════════════════════════════
# D 托管（systemctl 缝）
# ═══════════════════════════════════════════════════════════════════════

def systemctl_available() -> bool:
    """systemctl 是否可执行（非 systemd 环境 → False，调用方拒绝并给可读错误）。"""
    return shutil.which("systemctl") is not None


def run_systemctl(args, timeout: float = 30, *,
                  available: Optional[bool] = None) -> subprocess.CompletedProcess:
    """systemctl 调用单缝（subprocess.run，list argv 不经 shell）。

    systemctl 不可用时抛 SystemdHostingError（可读错误含「需要 systemd」指引），
    由调用方转成各自的错误返回形态（fenix_session 返回 dict，hook 记 failure）。

    ``available``：调用方已判定的可用性可信结论直传（None＝本缝自行探测）。
    为 systemd_hosting._run_systemctl 转发层保留缝的可拦截性——该模块的
    ``systemctl_available`` 是既有 monkeypatch 缝（tests/test_systemd_hosting
    缝契约），转发层先行本模块判定后把结论直传于此，两因错误文案
    （「需要 systemd」/「执行失败」）与本实现逐字一致。

    平移自 core/systemd_hosting.py _run_systemctl（W3 D 组上收单源）。
    """
    ok = systemctl_available() if available is None else available
    if not ok:
        raise SystemdHostingError(
            "需要 systemd：systemctl 不可用（非 systemd 环境？）。"
            "Fenix Harness 托管链已迁移 systemd unit 承载（tmux 路径退役），"
            "请在 systemd 环境运行或人工以旧配方恢复。"
        )
    try:
        return subprocess.run(
            ["systemctl", *args],
            capture_output=True,
            text=True,
            # encoding/errors 固化（对齐 win32 后端 / knowledge_backfill._git）：
            # 裸 text=True 走 locale strict 解码，非 UTF-8 输出字节的
            # UnicodeDecodeError（ValueError）不在下方 except 口径内，
            # 会以裸异常穿透 SystemdHostingError 契约
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except (subprocess.SubprocessError, OSError) as e:
        raise SystemdHostingError(f"systemctl {' '.join(args)} 执行失败: {e}") from e


# ── HostingProvider 六名门面（SPEC 钉死托管操作面，D 组）────────────────
# 承载业务语义（unit 渲染、HOME/PATH 基线、stop 双轨判定）居
# core.systemd_hosting（对照表 D 组注记）；SPEC 钉死名在平台层出六名门面，
# Linux 后端逐条同参转发该模块既有实现，systemd 语义一字不动。转发经函数
# 内延迟 import：模块级导入面保持纯 stdlib（core.platform 先于 core.* 初
# 始化，模块级 import 会成环），调用点才加载彼模块（彼时 core.platform 已
# 完成分发注入，无环）。SPEC-2：Windows 后端同缝换计划任务/服务后端。


def install_unit(root) -> dict:
    """安装（如缺）并 enable --now 项目 unit；幂等（已装且活跃不重建不重启）。

    ≡ core.systemd_hosting.install_project_unit 同参转发。
    Returns: {"ok": bool, "error": str|None, "already": bool, "unit": str}
    """
    import core.systemd_hosting as _hosting

    return _hosting.install_project_unit(root)


def start(root) -> None:
    """拉起项目 unit：daemon-reload + enable --now（既有拉起缝，幂等）。

    ≡ core.systemd_hosting._enable_now(unit_name_for(root)) 同参转发——与
    install_project_unit 的拉起语义同源，不新开 systemctl 位点；unit 未
    安装时 enable 失败经 SystemdHostingError 上抛。
    """
    import core.systemd_hosting as _hosting

    _hosting._enable_now(_hosting.unit_name_for(root))


def stop(root) -> None:
    """停机双轨 stop 半边：``systemctl stop --no-block`` 即刻返回（排水等待归调用方轮询）。

    ≡ core.systemd_hosting.stop_unit_no_block(unit_name_for(root)) 同参转发。
    """
    import core.systemd_hosting as _hosting

    _hosting.stop_unit_no_block(_hosting.unit_name_for(root))


def is_running(root) -> bool:
    """unit 服务是否活跃（is-active 返回 0）。

    ≡ core.systemd_hosting.unit_active(unit_name_for(root)) 同参转发。
    """
    import core.systemd_hosting as _hosting

    return _hosting.unit_active(_hosting.unit_name_for(root))


def env_file(root):
    """项目 unit 的正式 EnvironmentFile 路径（unit 模板引用同一函数，防漂移）。

    ≡ core.systemd_hosting.project_env_file 同参转发。
    """
    import core.systemd_hosting as _hosting

    return _hosting.project_env_file(root)


def logs_hint(root) -> str:
    """unit 日志排查提示（journalctl 命令段；SPEC-2 换事件日志形态）。

    unit 名派生经 unit_name_for 单源（与 install/start/stop/is_running
    同一口径）。
    """
    import core.systemd_hosting as _hosting

    return f"journalctl -u {_hosting.unit_name_for(root)}"


# ═══════════════════════════════════════════════════════════════════════
# E 环境/用户/文件系统
# ═══════════════════════════════════════════════════════════════════════

def home_dir(env: Optional[dict] = None) -> Optional[str]:
    """HOME 两级解析：进程 env 非空 ``HOME`` → ``pwd.getpwuid(uid).pw_dir``。

    平移自 core/git_env.py _resolve_home 前两级（级内异常 fail-open 落下一
    级；三级解析中的配置覆盖级属业务语义，留 git_env 单点）。两级皆空返回
    None。``~`` 形态的展开由调用方按既有口径处理（git_env 侧 expanduser）。
    """
    if env is None:
        env = os.environ
    home = env.get("HOME")
    if isinstance(home, str) and home.strip():
        return home
    try:
        pw_dir = pwd.getpwuid(os.getuid()).pw_dir
        if isinstance(pw_dir, str) and pw_dir.strip():
            return pw_dir
    except (KeyError, OSError):
        # pwd 数据库无当前 uid 条目（极端容器环境）：两级皆空 → None
        pass
    return None


def current_user() -> Optional[str]:
    """当前 uid 的用户名（pwd.getpwuid().pw_name）；解析失败 → None。"""
    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except (KeyError, OSError):
        return None


def ensure_link(src, dst) -> bool:
    """symlink 幂等补建（悬空自愈）；返回是否在位，OSError 上抛。

    纪律平移自 claude_adapter._ensure_symlinks 单链接形态：

    - 源缺席 → 返回 False（优雅降级，调用方跳过不告警）；
    - 存在性判定用 lexists（不跟随链接）：悬空 symlink（指向已清理的目标）
      的 exists() 返回 False，但路径项仍在，symlink_to 会抛 FileExistsError
      ——先 unlink 摘除旧链接项再重建，自愈语义才对悬空形态生效；
    - 有效链接（指向目录）或真实目录已在 → 返回 True（不重建）；
    - dst 被非目录占位（普通文件，或指向普通文件的非悬空链接）→ WARNING
      留痕按 False 返回（不抛异常，处置留消费端既有告警路径；win32 后端
      同契约）；
    - 建链失败 OSError 原样上抛（告警文案与降级策略留消费端）。

    目录链接（target_is_directory=True）语义固定平移。
    """
    src = Path(src)
    dst = Path(dst)
    if not src.is_dir():
        return False
    if os.path.lexists(dst):
        if dst.is_symlink() and not dst.exists():
            dst.unlink()
        elif dst.is_dir():
            # 在位判定加目录约束（code-review item f0237305c19c）：is_dir
            # 跟随链接，「指向目录的链接」与「真实目录」同判在位；指向
            # 普通文件的非悬空链接不算在位——目录链接从未建立，声称在位
            # 会让消费端跳过补建、后续依赖该目录链接的路径解析失败。
            return True
        else:
            # 非目录占位（普通文件，或指向普通文件的既有链接）：链接并未
            # 在位，False + WARNING 留痕（不抛异常，处置留消费端既有告警
            # 路径；win32 后端同契约）
            _logger.warning(
                "ensure_link: dst 已被非目录占位（普通文件或指向文件的链接），"
                "按未在位返回: %s", dst)
            return False
    dst.symlink_to(src, target_is_directory=True)
    return True


def fsync_dir(path) -> None:
    """目录项 fsync 纪律（rename 后掉电持久化保证；尽力而为，失败静默）。

    平移自 fs_utils.atomic_write_text 尾部内联纪律（O_RDONLY|O_DIRECTORY
    口径）：临时文件 fsync 只保证文件内容落盘，rename 的目录项变更是否持久
    化取决于父目录是否刷盘。目录 fsync 在个别文件系统上不支持或失败
    （EINVAL 等），静默忽略，此时仍保留进程级崩溃安全保证。
    """
    try:
        dir_fd = os.open(str(path), os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        pass
    finally:
        try:
            os.close(dir_fd)
        except OSError:
            # close 竞态失败同样纳入静默口径（code-review item 832893631c49）：
            # 尽力而为契约不应被 close 阶段的 OSError 穿透
            pass


def atomic_replace(src, dst) -> None:
    """``os.replace`` 直通（原子改名语义零变化）。

    E 组原子写单源的最后一跳（fs_utils.atomic_write_text 委托点）：
    Windows 后端在此位加占用抖动短重试（AV 扫描/并发读者短暂持有目标
    句柄），Linux 无此形态直通即可。
    """
    os.replace(str(src), str(dst))


# ═══════════════════════════════════════════════════════════════════════
# F 测试基建
# ═══════════════════════════════════════════════════════════════════════

def pytest_timeout_method() -> str:
    """pytest-timeout 超时机制的平台锚点：Linux 恒 ``"signal"``（现行不变）。

    pytest.ini 的 ``timeout_method`` 平台拆分（6.2）以此为准；win32 后端
    （SPEC-2）须换 ``"thread"``（Windows 无 SIGALRM）。
    """
    return "signal"


__all__ = [
    "IS_WINDOWS",
    "TERM_GRACE_SECONDS",
    "PROCFS_ROOT",
    "FileLockBusy",
    "FileLockUnavailable",
    "SystemdHostingError",
    "SIGTERM",
    "SIGINT",
    "SIGKILL",
    # A
    "spawn_detached",
    "run_detached",
    "spawn_detached_async",
    "terminate_graceful",
    "kill_tree",
    "bind_to_parent",
    "kill_group_alive",
    "stdin_eof",
    "exit_code_signal_name",
    # B
    "read_cmdline_raw",
    "cmdline_argv",
    "proc_stat_fields",
    "proc_start_ticks",
    "pid_alive_stat",
    "pid_alive_signal",
    "readlink_cwd",
    "parent_comm",
    "proc_dir_mtime",
    "read_procfile",
    "proc_pids",
    "process_environ",
    "find_port_owner",
    "listen_inodes_for_port",
    "proc_socket_links",
    "process_tree_cpu_seconds",
    "is_alive_with_identity",
    "process_info",
    "orphaned_process",
    # C
    "flock_exclusive",
    "flock_release",
    "exclusive_lock",
    "try_lock",
    # D
    "systemctl_available",
    "run_systemctl",
    "install_unit",
    "start",
    "stop",
    "is_running",
    "env_file",
    "logs_hint",
    # E
    "home_dir",
    "current_user",
    "ensure_link",
    "fsync_dir",
    "atomic_replace",
    # F
    "pytest_timeout_method",
    # D/B 支撑单源
    "ENV_KEY_RE",
]
