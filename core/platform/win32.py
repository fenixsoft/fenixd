"""win32.py — PAL Windows 后端（windows-native-support W8 全后端）。

本模块是 ``core/platform/`` 六组接口的 Windows 实现（SPEC-2 主体交付）。
与 ``linux.py`` 同名同签名同 ``__all__``：``__init__.py`` 按 ``sys.platform``
分发（win32 → 本模块），全部实现注入 ``core.platform.api`` 门面命名空间。

模块级导入面为 platform-neutral stdlib（与 linux.py 同纪律：MUST NOT
import 任何 core 模块；唯一例外 D 组 HostingProvider 门面在**函数体内**
延迟 import core.systemd_hosting 复用 unit 名与 env 文件单源）。全部
Windows 专属依赖（msvcrt / psutil / pywin32 形态的 ctypes API）均在
**函数体内**懒加载——本模块在 Linux 上可安全 import（tests/test_platform_pal.py
的 win32 契约测试以 mock 面在 Linux 运行，7.1）。

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
平台语义总表（W8 对照 linux.py 逐组落位；显式差异 MUST 文档化不静默降级）
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

A 进程生命周期
- spawn_detached / run_detached / spawn_detached_async
  ≙ ``CREATE_NEW_PROCESS_GROUP``（**不带** CREATE_NEW_CONSOLE——
  GenerateConsoleCtrlEvent 只能投递给与调用者同控制台的组，加
  CREATE_NEW_CONSOLE 会令 CTRL_BREAK 不可达）+ spawn 后建 Job Object
  （KILL_ON_JOB_CLOSE）assign 子进程：daemon 死亡 → 句柄表销毁 → job 关
  → 整树自杀（＝PDEATHSIG 泄漏即死的 spawn 侧等价物）。
- terminate_graceful：stdin-close（EOF 优雅层，claude/dsh CLI 以 stdin
  transport 收 prompt）→ CTRL_BREAK（有共享控制台时）→ wait(grace) →
  TerminateProcess 补刀。stdin-close 在 one_shot 车道天然先到
  （communicate 写完载荷即关闭），对残余 open 管道兜底。
- kill_tree：守卫语义与 linux 同构（拒自身/祖先链，WARNING 文案平台化）；
  SIGTERM → CTRL_BREAK（可达时）/ TerminateProcess（无控制台退化，显式
  文档化）；SIGKILL → Job Object 主（TerminateJobObject 整树）+ Toolhelp
  快照树杀兜底（弃 taskkill /T——评估实测 leader 已退出时静默漏杀
  rc=128）；SIGKILL 对已亡目标 ESRCH 静默语义逐位对齐。
- bind_to_parent ≙ PR_SET_PDEATHSIG：自建 KILL_ON_JOB_CLOSE job assign
  自身后把句柄 DuplicateHandle 进父进程并关闭自身副本——父死句柄表销毁
  → job 关 → 自杀。父已亡 / 打开父失败 → False（策略留消费端）。
- kill_group_alive：psutil 三态（True 存活 / False 已亡 / psutil 缺失
  None 无法核实）；Windows ``os.kill(pid, 0)`` 是 TerminateProcess
  （会杀进程！）——探活 MUST 走 psutil.pid_exists，本组绝不用 os.kill。

B 进程情报
- 全 psutil 7.x；``start_token`` = int(create_time() * 1000)（毫秒，
  pal 自产自销锚——跨后端不可比，SPEC 钉死换 CreationTime 同缝）。
- ``pid_alive_signal`` 与 ``pid_alive_stat`` 同走 psutil（前述
  os.kill(pid,0) 陷阱）；EPERM 形态（他主进程）psutil 侧 AccessDenied
  亦按存活——与 linux「EPERM=存活」保守方向同构。
- procfs 形态接口（proc_stat_fields / read_procfile / proc_socket_links）
  Windows 无 procfs → None（「无法核实」契约方向）；PROCFS_ROOT=None。
  ``pid_alive_stat`` 等具名接口不叠在 proc_stat_fields 上（避免
  fail-closed 翻转成全表误判死），全部原生 psutil 实现。
- listen_inodes_for_port → []（socket inode 概念 Windows 不存在；
  身份收口消费面「无监听」降级方向已文档化）。
- find_port_owner：psutil.net_connections（LISTEN + laddr.port 匹配）；
  无管理员权限时他人条目 pid=None → 视「无法判定」返回 None 并 stderr
  留痕（与 linux「探测异常≠无占用者」留痕语义同构）。地址匹配面
  **显式差异**（code-review item 556695ae9288）：本平台按端口匹配全部
  LISTEN 条目——绑到具体非环回地址（如 192.168.x.x）的监听同样判得出
  占用者；linux 后端白名单仅覆盖环回（127.0.0.1/::1）与通配
  （0.0.0.0/::）四种监听形态、绑其他本机地址按无占用者处理（linux.py
  「匹配不上即不接管」保守面）——同一接管决策面跨平台结果可分叉，
  属各自保守口径差异，仅文档化登记不静默对齐、不改判定面。
- exit_code_signal_name：退出码 → 信号死法标记名。Windows 退出码语义
  ≠ POSIX 信号（无 SIGTERM/SIGKILL 投递语义），闭集收编两类实证形态：
  0xC000013A STATUS_CONTROL_C_EXIT（控制台事件死法：CTRL_BREAK 默认处置
  /CTRL_CLOSE 关窗）→ "CTRL_BREAK"；0xFFFFFFFF（taskkill /F、
  Stop-Process 等 TerminateProcess 默认退出码）→ "SIGKILL"。其余退出码
  （含 143/128+N 数字形态——Windows 上是程序自选退出码，不构成信号死法
  证据）返回 None。

C 文件锁
- msvcrt.locking 1 字节纪律（offset 0，lock/unlock 前显式 lseek——
  locking 从**当前位置**起算的经典陷阱）；LK_NBLCK 单次 + blocking 形态
  以 50ms 步长无限重试表达。锁被占类 errno（EACCES/EAGAIN/EDEADLOCK）
  走 with_file_lock 既有两因分类；Windows LockFileEx 是强制锁
  （linux flock 建议锁）——伴生 ``.<name>.lock`` 布局与 1 字节纪律即
  为此设（design R3），跨平台语义一致。

D 托管：NSSM 服务后端（备选 WinSW；systemd 语义逐条映射，显式差异不静默）
- Restart=on-failure      → NSSM 缺省崩溃重启（AppExit=Default）；
- StartLimit/Burst 限频   → 无等价（NSSM 无 burst 限频）——显式差异；
- TimeoutStopSec=2100     → 无等价（NSSM 各停机方法缺省 1500ms）——显式差异；
- SuccessExitStatus=75    → 无等价（supervisor 退出码协议语义差异）——显式差异；
- EnvironmentFile 0600    → env 文件布局复用 project_env_file 单源
                            （<root>/.fenix/ 同位）；服务侧消费经 NSSM
                            AppEnvironmentExtra 由安装时逐行注入——差异；
- KillMode=mixed          → NSSM 停机树杀 ≈ 等价；
- journalctl              → AppStdout/AppStderr 文件日志（logs_hint 指向）。
- unit 名/路径单源：服务名 = systemd_hosting.unit_name_for(root) 去掉
  ``.service`` 后缀；supervisor 脚本路径同源
  ``<root>/.fenix/bin/fenixd_supervisor.py --project-root <root>``。
- systemctl 缝：systemctl_available() 恒 False；run_systemctl 抛
  SystemdHostingError（Windows 承载经 NSSM 指引文案）。

E 环境/用户/文件系统
- home_dir：env ``HOME``（unix-y 工具在 Windows 常设）→ ``USERPROFILE``
  → ``HOMEDRIVE+HOMEPATH`` → None。
- ensure_link：symlink（Developer Mode / SeCreateSymbolicLink 权限）→
  junction（``_winapi.CreateJunction``，目录等价、无特权要求）→ copy
  （``shutil.copytree`` 降级——**内容在位但非链接**，身份语义差异显式
  文档化，copy 失败 OSError 上抛）。幂等/悬空自愈纪律与 linux 同构。
- fsync_dir：``FlushFileBuffers``（FILE_FLAG_BACKUP_SEMANTICS 打开目录
  句柄）；尽力而为失败静默（linux 同契约）。
- atomic_replace：``os.replace`` 短重试（Windows 文件占用抖动——AV 扫描
  /并发读者短暂持有目标句柄时 replace 抛 PermissionError，按 20ms×5
  限时重试后原样上抛）；Linux 后端为 os.replace 直通。

F 测试基建
- pytest_timeout_method 恒 ``"thread"``（Windows 无 SIGALRM；pytest.ini
  timeout_method 平台拆分以此为准）。

信号常量面：Windows 无 ``signal.SIGKILL``（AttributeError）——本模块
导出 ``SIGTERM``/``SIGINT``（取 signal 模块）与 ``SIGKILL=9``（pal 逻辑
常量，kill_tree 分支用），业务侧经 pal 常量消费保证 Windows 可导入。
"""

import asyncio
import ctypes
import errno
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import List, Optional

from core.platform.api import (
    FileLockBusy,
    FileLockUnavailable,
    SystemdHostingError,
)

_logger = logging.getLogger("fenixd.platform.win32")

# ═══ 平台 logger stderr 编码安全（design D3 / C4 UnicodeEncodeError 面）═══
# 含中文的 win32 日志写 stderr 在 GBK/cp1252 等受限控制台编码下抛
# UnicodeEncodeError，traceback 混入捕获流会被部署者误判为故障。此处改
# logging handler 层（仅影响日志写出路径），不 reconfigure 进程全局 stderr；
# Linux 侧不安装本补丁（handler 行为逐位不动）。
_CONSOLE_EMIT_SAFE_INSTALLED = False


def _emit_degraded(handler, msg: str) -> None:
    """受限编码流的降级写出：不可编码字符以替换符（?）写出，不抛。"""
    stream = handler.stream
    enc = getattr(stream, "encoding", None) or "utf-8"
    try:
        safe = msg.encode(enc, errors="replace").decode(enc, errors="replace")
    except (LookupError, ValueError):  # 未知编码名等：按 ASCII 兜底
        safe = msg.encode("ascii", errors="replace").decode("ascii")
    stream.write(safe + handler.terminator)
    stream.flush()


def _install_console_encoding_safe_emit() -> None:
    """win32 平台日志输出编码安全：流编码无法无损编码待发消息时以替换符
    降级写出，不再以 traceback 形态混入捕获流（等价
    ``sys.stderr.reconfigure(errors="replace")`` 的 handler 层形态，
    不污染进程全局 stderr——design D3）。

    降级判定在委托前按流编码源头试编码完成，**不依赖异常从
    StreamHandler.emit 逸出**：其内部以 ``except Exception:
    self.handleError(record)`` 收口写流异常（Python 3.10 源码核实），
    UnicodeEncodeError 根本到不了包装层——曾有版本依赖 handleError 向
    sys.stderr 重写 traceback 时再次抛出才命中（handleError 写出面仅由
    except OSError 保护，UnicodeEncodeError 可穿透），而 stderr 多为
    backslashreplace 宽容流从不抛出：handler.stream 是 strict 编码的独立
    捕获文件等形态下补丁被完全旁路，record 静默丢弃 + traceback 照常混入
    （code-review item 37409d43d903）。"""
    global _CONSOLE_EMIT_SAFE_INSTALLED
    if sys.platform != "win32":
        return  # Linux 侧 handler 逐位不动
    if getattr(logging.StreamHandler, "_fenix_console_emit_orig", None) is not None:
        # 已安装（code-review item b2c814e8d002）：防重复的模块级旗标在
        # 模块 reload 时复位，仅靠它会在再入时把上一轮已补丁的 emit 误当
        # 「原始」再包一层——包装层逐次叠加。锚点存模块外（挂在
        # StreamHandler 类上的私有属性），在位即跳过；该属性同时是恢复原
        # emit 的卸载缝。
        _CONSOLE_EMIT_SAFE_INSTALLED = True
        return
    original_emit = logging.StreamHandler.emit

    def _emit_safe(self, record):
        # 源头试编码先行（见 _install_console_encoding_safe_emit docstring，
        # code-review item 37409d43d903）：可无损编码则复用已格式化消息按
        # 原 emit 写流形态直写（不再委托 original_emit，避免其内部二次
        # format，code-review item dcf6a665cd99）；不可编码则降级先行——
        # traceback 头不再先写进共享流。仅 strict 流需判定：宽容 errors 流
        # （backslashreplace/replace 等）与控制台 UTF-8 全可编码流自身即
        # 不抛，委托既有路径零行为变化。
        stream = self.stream
        enc = getattr(stream, "encoding", None)
        if enc is not None and getattr(stream, "errors", None) in (None, "strict"):
            msg = None
            try:
                msg = self.format(record)
                msg.encode(enc)
            except UnicodeEncodeError:
                try:
                    _emit_degraded(
                        self, msg if msg is not None else self.format(record))
                except Exception:
                    self.handleError(record)
                return
            except Exception:
                # format 非编码异常（formatter 缺陷等）与编码名不可解析
                # （LookupError）无法本地判定：委托 original_emit，其内部
                # handleError 保持既有行为（RecursionError 仍由内层透传）。
                pass
            else:
                # 可编码：已格式化消息按 StreamHandler.emit 内部同形态
                # （write(msg + terminator) + flush）直接写流，不再委托
                # original_emit——其内部会再次 self.format(record)，strict
                # 流上每条日志双份格式化（含异常 traceback 大字符串），长驻
                # daemon 高频日志的无谓 CPU 开销（code-review item
                # dcf6a665cd99）。异常口径对齐原 emit（Python 3.10 源码）：
                # RecursionError 透传（bpo-36272），写流异常 handleError。
                try:
                    stream.write(msg + self.terminator)
                    self.flush()
                except RecursionError:
                    raise
                except Exception:
                    self.handleError(record)
                return
        original_emit(self, record)

    logging.StreamHandler._fenix_console_emit_orig = original_emit
    logging.StreamHandler.emit = _emit_safe
    _CONSOLE_EMIT_SAFE_INSTALLED = True


_install_console_encoding_safe_emit()

# 平台谓词（业务代码平台分支的唯一合法替身）
IS_WINDOWS = True


# 信号常量（pal 导出面；Windows 无 signal.SIGKILL，见模块 docstring）
SIGTERM = signal.SIGTERM
SIGINT = signal.SIGINT
SIGKILL = 9


# ═══════════════════════════════════════════════════════════════════════
# Win32 常量与 ctypes 结构（纯数据定义，Linux 上导入安全）
# ═══════════════════════════════════════════════════════════════════════

CREATE_NEW_PROCESS_GROUP = 0x00000200  # winbase.h（不带 CREATE_NEW_CONSOLE，见 docstring）
CTRL_BREAK_EVENT = 1  # GenerateConsoleCtrlEvent 的 dwCtrlEvent
JOB_OBJECT_EXTENDED_LIMIT = 9  # JOBOBJECTINFOCLASS JobObjectExtendedLimitInformation
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
# 允许子进程 CREATE_BREAKAWAY_FROM_JOB 脱离本 job——self_update_apply 的
# Windows 断树层依赖：编排由即退中间进程经 Popen 直起并 breakaway 出 job，
# 中间进程退出关闭 job 句柄时不会经 KILL_ON_JOB_CLOSE 连带编排（2026-11-28
# dockur/windows 容器实证：不带 breakaway 时编排随中间进程退出被杀）。
JOB_OBJECT_LIMIT_BREAKAWAY_OK = 0x00000800
TH32CS_SNAPPROCESS = 0x00000002
PROCESS_TERMINATE = 0x0001
PROCESS_SET_QUOTA = 0x0100  # AssignProcessToJobObject 所需权限位
PROCESS_DUP_HANDLE = 0x0040
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
DUPLICATE_SAME_ACCESS = 0x0002
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
GENERIC_WRITE = 0x40000000
OPEN_EXISTING = 3
STATUS_CONTROL_C_EXIT = 0xC000013A  # 控制台事件死法退出码（CTRL_BREAK/CTRL_CLOSE）
TERMINATE_EXIT_CODE_EXTERNAL = 0xFFFFFFFF  # taskkill /F、Stop-Process 等默认退出码


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint64) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
    )]


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_uint32),
        ("cntUsage", ctypes.c_uint32),
        ("th32ProcessID", ctypes.c_uint32),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", ctypes.c_uint32),
        ("cntThreads", ctypes.c_uint32),
        ("th32ParentProcessID", ctypes.c_uint32),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", ctypes.c_uint32),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


_K32 = None


def _configure_k32_prototypes(k32) -> None:
    """kernel32 句柄与指针参数原型声明（64 位 HANDLE 必须显式声明）。

    默认 ctypes 行为把返回值/参数按 ``c_int``（32 位）转换：
    ``GetCurrentProcess()`` 返回的伪句柄 ``-1`` 会被截成
    ``0x00000000FFFFFFFF``，``AssignProcessToJobObject`` 因此判
    ``ERROR_INVALID_HANDLE(6)``——dockur 过机（G1-24）实测捕到的真实缺陷；
    同一问题也会让大于 2**31 的真实句柄被截断。故本模块用到的每个
    kernel32 入口在此一次性声明 restype/argtypes（c_void_p 承载 HANDLE）。
    """
    from ctypes import wintypes

    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.GetCurrentProcess.argtypes = []

    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]

    k32.SetInformationJobObject.restype = wintypes.BOOL
    k32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
    ]

    k32.AssignProcessToJobObject.restype = wintypes.BOOL
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]

    k32.TerminateJobObject.restype = wintypes.BOOL
    k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]

    k32.DuplicateHandle.restype = wintypes.BOOL
    k32.DuplicateHandle.argtypes = [
        wintypes.HANDLE, wintypes.HANDLE, wintypes.HANDLE,
        ctypes.POINTER(wintypes.HANDLE), wintypes.DWORD, wintypes.BOOL,
        wintypes.DWORD,
    ]

    k32.CloseHandle.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]

    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]

    k32.TerminateProcess.restype = wintypes.BOOL
    k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]

    k32.GenerateConsoleCtrlEvent.restype = wintypes.BOOL
    k32.GenerateConsoleCtrlEvent.argtypes = [wintypes.DWORD, wintypes.DWORD]

    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]

    k32.Process32FirstW.restype = wintypes.BOOL
    k32.Process32FirstW.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W),
    ]

    k32.Process32NextW.restype = wintypes.BOOL
    k32.Process32NextW.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W),
    ]

    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]

    k32.FlushFileBuffers.restype = wintypes.BOOL
    k32.FlushFileBuffers.argtypes = [wintypes.HANDLE]


def _k32():
    """kernel32延迟绑定（ctypes.WinDLL 仅 Windows 存在，函数体内取）。"""
    global _K32
    if _K32 is None:
        _K32 = ctypes.WinDLL("kernel32", use_last_error=True)  # noqa: 平台专属惰性
        _configure_k32_prototypes(_K32)
    return _K32


def _handle_valid(h) -> bool:
    """句柄有效性判定：NULL 与 INVALID_HANDLE_VALUE 均无效。

    ctypes 声明 restype=HANDLE（c_void_p）后调用方拿到的是 c_void_p 对象，
    与 int ``-1`` 直接比较恒不等；此处归一 .value 后按无符号
    ``2**64-1`` 判定，兼容 c_void_p / int 双形态（原型声明前的调用方）。
    """
    if isinstance(h, ctypes.c_void_p):
        h = h.value
    if not h:
        return False
    # INVALID_HANDLE_VALUE 口径就地单源：判断是双值集合（int -1——原型
    # 声明前的 int 形态；无符号 2**64-1——c_void_p 口径），非单值常量可
    # 表达，勿提回模块级常量。
    return h not in (-1, 0xFFFFFFFFFFFFFFFF)


# spawn 时登记的 Job Object（pid → (job 句柄, start_token 毫秒身份锚)）：
# kill_tree 的 SIGKILL/SIGTERM 退化主路径（TerminateJobObject 整树）依据；
# 身份锚供命中前核验 pid 未被复用（stale 条目不再谎报击杀成功）。条目摘
# 除点：自然退出由 _JobAttachedPopen 的 wait/poll 观测收尾（摘条目并关
# job 句柄——句柄关闭即 KILL_ON_JOB_CLOSE 收口，残余孙辈随原树终止，与
# PDEATHSIG「父亡即杀」同缝）；击杀/收尾路径由 _terminate_job_tree 摘除；
# 未被观测的 fire-and-forget 条目由 _registry_prune_dead 低频清扫（登记
# 水位过 _JOB_PRUNE_THRESHOLD 触发，只摘探活确定性已亡的条目）。保留兜
# 底语义不变：job 仍承担 daemon 死亡联动（句柄表销毁 → KILL_ON_JOB_CLOSE
# 兜底整树自杀），存活存疑（pid 复用/探活异常）的条目一律不清扫
# （code-review item 1c451effb097）。
_JOB_REGISTRY = {}
_JOB_LOCK = threading.Lock()
# fire-and-forget 条目低频清扫触发线与水位：登记数较上次清扫后再涨过
# 阈值才扫一次（摊销每 spawn O(1) 探活开销，无高频反复全表扫描）。
_JOB_PRUNE_THRESHOLD = 256
_JOB_PRUNE_FLOOR = 0


def _registry_put(pid: int, job_handle, start_token: Optional[int] = None) -> None:
    global _JOB_PRUNE_FLOOR
    with _JOB_LOCK:
        # 同 pid 让位：pop 旧条目后写新值。唯一调用点在 spawn 路径，同 pid
        # 覆盖＝旧进程已亡、pid 被系统复用（活进程不会拿到重复 pid）——
        # 旧条目因 fire-and-forget 无人 wait/poll 而滞留时，旧 job 句柄
        # 覆盖即泄漏且 KILL_ON_JOB_CLOSE 永不触发（code-review item
        # da568876d0f4）。摘除侧 _registry_prune_dead 的「值失配不碰」是
        # 防误摘新 occupant，与本处覆盖侧让位互补：新条目此刻已就位，
        # 关闭旧 job 只收口原树残员，不波及新 spawn。
        old_entry = _JOB_REGISTRY.pop(int(pid), None)
        _JOB_REGISTRY[int(pid)] = (job_handle, start_token)
        crowded = len(_JOB_REGISTRY) - _JOB_PRUNE_FLOOR >= _JOB_PRUNE_THRESHOLD
    if old_entry is not None and old_entry[0] is not None:
        try:
            _k32().CloseHandle(old_entry[0])
        except Exception:  # noqa: BLE001 — 句柄已失效：收口目标已达成
            pass
    if crowded:
        # 锁外清扫（_registry_prune_dead 临界区内只快照，逐条探活在锁外做，
        # 不拉长 spawn/pop 路径的等待面）。
        _registry_prune_dead()


def _registry_prune_dead() -> int:
    """摘除注册表中探活确定性已亡的 fire-and-forget 条目并关 job 句柄。

    未被 wait/poll 观测的 spawn（调用方不保留 Popen 引用）条目永不自然
    摘除，内核 job 句柄随 daemon 生命周期单调增长（code-review item
    1c451effb097）：``_registry_put`` 在登记水位较上次清扫后再涨过
    ``_JOB_PRUNE_THRESHOLD`` 时触发本清扫。摘除判据用 ``_pid_alive`` 的
    摘除专用保守形态 ``_pid_deterministically_dead``：仅 psutil.pid_exists
    确定性否定才摘条目并 CloseHandle——句柄关闭即 KILL_ON_JOB_CLOSE 收口
    残余孙辈，与自然退出收尾 _reap_job_registry 同缝。``_pid_alive`` 的
    OpenProcess 兜底 False 混入「句柄打不开的存活进程」（受保护进程/
    受限 DACL），按它摘除即 KILL_ON_JOB_CLOSE 整树误杀仍存活的 spawn 树，
    故摘除路径不用（code-review item c69f2ee90f5a）；True（存活，含 pid
    被复用误挂旧条目形态）与无法核实（psutil 缺失/探活异常）一律保守
    保留，不碰 daemon 死亡联动兜底。返回摘除条数（debug 留痕用）。

    三段执行：锁内只快照 pid→条目值（psutil/OpenProcess 逐条探活耗时与
    表长成正比，持锁做会拉长 spawn (_registry_put) 与击杀/收尾
    (_registry_pop) 路径的等待窗口）→ 锁外逐条探活 → 摘除经单锁窗口
    核验快照条目仍在位且同值才 pop（与 _registry_pop 同款 pop-first 单点
    语义：与自然退出收尾/击杀路径并发时后到者拿 None 跳过，不双关句柄；
    值失配＝探活判死后条目已被同 pid 新 spawn 覆盖——PID 复用窗口，误摘
    并关句柄会 KILL_ON_JOB_CLOSE 整树误杀无关新 occupant，故不碰）。
    """
    global _JOB_PRUNE_FLOOR
    pruned = 0
    with _JOB_LOCK:
        snapshot = dict(_JOB_REGISTRY)
    dead = [pid for pid in snapshot if _pid_deterministically_dead(pid)]
    for pid in dead:
        snap_entry = snapshot[pid]
        with _JOB_LOCK:
            cur = _JOB_REGISTRY.get(pid)
            if cur is None or cur != snap_entry:
                # None：与自然退出收尾/击杀路径并发，已被 pop-first 摘走；
                # 值失配：条目已被同 pid 新 spawn 覆盖（PID 复用窗口）。
                continue
            del _JOB_REGISTRY[pid]
        _k32().CloseHandle(cur[0])
        pruned += 1
    with _JOB_LOCK:
        remaining = len(_JOB_REGISTRY)
        _JOB_PRUNE_FLOOR = remaining
    if pruned:
        _logger.debug(
            "job registry prune: 摘除 %d 个探活已亡条目（剩余 %d）",
            pruned, remaining)
    return pruned


def _registry_pop(pid: int):
    with _JOB_LOCK:
        return _JOB_REGISTRY.pop(int(pid), None)


def _make_kill_on_close_job():
    """创建 KILL_ON_JOB_CLOSE 空.job（句柄无效返回 None——尽力而为基座）。"""
    k32 = _k32()
    job = k32.CreateJobObjectW(None, None)
    if not _handle_valid(job):
        return None
    info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = (
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_BREAKAWAY_OK)
    if not k32.SetInformationJobObject(
        job, JOB_OBJECT_EXTENDED_LIMIT,
        ctypes.byref(info), ctypes.sizeof(info),
    ):
        k32.CloseHandle(job)
        return None
    return job


def _attach_job(popen, keep_job_after_parent: bool = False) -> None:
    """spawn 后把子进程 assign 进新 KILL_ON_JOB_CLOSE job（尽力而为）。

    成功：daemon 死亡（句柄表销毁）→ job 关 → 子树自杀；kill_tree 的
    SIGKILL 主路径拿注册表句柄 TerminateJobObject 整树杀。失败（Win8 前
    嵌套 job 限制等）：记 WARNING 不阻断 spawn——Tree 杀仍有 Toolhelp
    兜底路径。

    ``keep_job_after_parent=True``（2026-11-28 客户端实证，瞬时触发方形态）：
    assign 后把 job 句柄 DuplicateHandle 进子进程——job 生命周期随编排进程
    自身，触发方（CLI ``fenix_update.py apply`` 受理即退）句柄表销毁不再
    联动 KILL_ON_JOB_CLOSE 秒杀编排进程。镜像先例＝bind_to_parent 的
    子→父移交，本处为父→子移交；子进程无需感知句柄（句柄表条目随进程
    存续），子进程自然退出时句柄关闭 job 随之关闭、KILL 落在已亡进程上
    ＝空操作。移交失败尽力而为（记 WARNING，行为退回既有形态）。
    """
    try:
        job = _make_kill_on_close_job()
        if job is None:
            _logger.warning(
                "spawn job attach: CreateJobObject/SetInformation 失败 "
                "(winerror=%d) — daemon 退出不联动子树（Toolhelp 兜底仍在）",
                ctypes.get_last_error(),
            )
            return
        # subprocess.Popen 没有公开的 .handle 属性（历史实现误用 → 每次 spawn
        # 都落 AttributeError、Job 主路径从未生效；dockur 过机实测捕获）。
        # 以公开 OpenProcess 取带 assign 所需权限的句柄，assign 后自行关闭。
        k32 = _k32()
        h_proc = _open_process(popen.pid, PROCESS_SET_QUOTA | PROCESS_TERMINATE)
        if not _handle_valid(h_proc):
            _logger.warning(
                "spawn job attach: OpenProcess(pid=%d) 失败 (winerror=%d) — "
                "Job 未绑定（Toolhelp 兜底仍在）",
                popen.pid, ctypes.get_last_error(),
            )
            k32.CloseHandle(job)
            return
        try:
            assigned = k32.AssignProcessToJobObject(job, h_proc)
            err = ctypes.get_last_error()
        finally:
            k32.CloseHandle(h_proc)
        if not assigned:
            _logger.warning(
                "spawn job attach: AssignProcessToJobObject(pid=%d) 失败 "
                "(winerror=%d) — 子进程可能已嵌套于其他 job",
                popen.pid, err,
            )
            k32.CloseHandle(job)
            return
        # 身份锚同条目登记（int(create_time()*1000) 毫秒，pal 自产自销口径）：
        # _terminate_job_tree 命中前据此核验 pid 未被复用。spawn 窗口 psutil
        # 编目竞态下锚可能缺席（None）——核验按不可比对放行（行为同旧）。
        _registry_put(popen.pid, job, proc_start_ticks(popen.pid))
        if keep_job_after_parent:
            h_child = _open_process(popen.pid, PROCESS_DUP_HANDLE)
            if not _handle_valid(h_child):
                _logger.warning(
                    "spawn job attach: 句柄移交 OpenProcess(pid=%d) 失败 "
                    "(winerror=%d) — 触发方退出仍会联动 KILL_ON_JOB_CLOSE",
                    popen.pid, ctypes.get_last_error(),
                )
            else:
                try:
                    dup = ctypes.c_void_p(0)
                    moved = k32.DuplicateHandle(
                        k32.GetCurrentProcess(), job, h_child,
                        ctypes.byref(dup), 0, False, DUPLICATE_SAME_ACCESS,
                    )
                    if moved:
                        _logger.info(
                            "spawn job attach: job 句柄已移交子进程 "
                            "(pid=%d) — 触发方退出不再联动子树终止",
                            popen.pid,
                        )
                    else:
                        _logger.warning(
                            "spawn job attach: 句柄移交失败 (winerror=%d) "
                            "— 触发方退出仍会联动 KILL_ON_JOB_CLOSE",
                            ctypes.get_last_error(),
                        )
                finally:
                    k32.CloseHandle(h_child)
    except Exception as e:  # noqa: BLE001 — attach 尽力而为，失败不阻断 spawn
        _logger.warning("spawn job attach 异常（忽略，Toolhelp 兜底仍在）: %s", e)


class _JobAttachedPopen(subprocess.Popen):
    """spawn_detached(new_session=True) 的返回形态（Popen 行为透传子类）。

    覆写 wait/poll 仅为一件事：观测到自然退出（returncode 就绪）后摘除
    注册表条目并关闭 job 句柄——正常退出不再永久滞留条目与内核句柄。
    句柄关闭即 KILL_ON_JOB_CLOSE 收口：直接子进程退出时仍滞留 job 的
    残余孙辈随原树终止（PDEATHSIG「父亡即杀」同缝；daemon 死亡联动语义
    收口到首个观测点）。attach 失败的 spawn 无条目，摘除为 no-op；
    communicate() 内部经 wait() 同样覆盖；wait 超时（未退出）不摘除。
    """

    def _reap_job_registry(self) -> None:
        if getattr(self, "_job_registry_reaped", False):
            return
        self._job_registry_reaped = True
        entry = _registry_pop(self.pid)
        if entry is not None:
            _k32().CloseHandle(entry[0])

    def poll(self, *args, **kwargs):
        returncode = super().poll(*args, **kwargs)
        if returncode is not None:
            self._reap_job_registry()
        return returncode

    def wait(self, *args, **kwargs):
        returncode = super().wait(*args, **kwargs)
        if returncode is not None:
            self._reap_job_registry()
        return returncode


def _terminate_job_tree(pid: int) -> Optional[bool]:
    """原子认领注册表条目 → 身份锚核验 → TerminateJobObject 整树杀。

    条目摘除即取得处置权（pop-first：与自然退出收尾并发时不双关句柄）。
    三态返回（code-review item 45e15686bcb7）：True＝击杀已发出；False＝
    条目未登记（job 未 attach，调用方既有 Toolhelp 兜底接手）；None＝
    stale 失配——命中后以登记的 start_token（毫秒）核验 pid 未被复用，
    当前 occupant 可读且失配 → 条目 stale（原进程已亡、pid 归他人）：只
    关 stale job（新 occupant 未入 job，KILL_ON_JOB_CLOSE 仅收口原树残
    员）并按 None 返回，调用方对 None 跳过按旧 pid 的 Toolhelp 击杀兜底
    （pid 已归无关新 occupant，按旧 pid 枚举+硬杀会整树误杀新占用者，
    绝不谎报击杀成功）。锚缺席/当前时刻读不到（已亡或不可核实）按命中
    处置：TerminateJobObject 只及原树成员，绝不波及 job 外进程。
    """
    entry = _registry_pop(int(pid))
    if entry is None:
        return False
    job, reg_start_token = entry
    if reg_start_token is not None:
        cur_token = proc_start_ticks(int(pid))
        if cur_token is not None and cur_token != int(reg_start_token):
            _logger.warning(
                "kill job tree: pid=%d 身份锚失配（登记 start_token=%d，"
                "当前 %d）——条目 stale（pid 复用），只关 stale job 并按 "
                "None 返回（调用方跳过按旧 pid 的击杀兜底）",
                pid, int(reg_start_token), cur_token,
            )
            _k32().CloseHandle(job)
            return None
    try:
        # 击杀退出码钉 TERMINATE_EXIT_CODE_EXTERNAL（0xFFFFFFFF，taskkill /F
        # 同款默认形态，code-review item 23f97a9ff631）：被杀进程 returncode
        # 经 wait()/psutil 报 -1 有符号形态，落进本模块 exit_code_signal_name
        # 已钉死的 SIGKILL 死法闭集——SIGKILL=9 在 Windows 闭集属「程序自选
        # 退出码」域（恒 None 无标签），自家看门狗击杀会与 Linux 同款击杀
        # （-9 可标 SIGKILL）跨平台分叉死法标签。
        _k32().TerminateJobObject(job, TERMINATE_EXIT_CODE_EXTERNAL)
    finally:
        _k32().CloseHandle(job)
    return True


def _pid_alive(pid: int) -> bool:
    """psutil.pid_exists 探活（os.kill(pid,0) 在 Windows 是 TerminateProcess，
    本模块进程探活绝不用 os.kill）。psutil 缺失 → OpenProcess 原生存在性
    探测兜底（PROCESS_QUERY_LIMITED_INFORMATION 句柄打开成功＝进程在），
    不折算确定性否定——kill_tree 守卫把 False 当 ESRCH 语义直接拒杀，
    「探活不可用」被伪装成「目标已亡」会让 job/Toolhelp/硬杀全链静默
    no-op、孤儿整树漏杀（bind_to_parent 同向缺席）；旧「击杀路径多打一发
    无害」注释的失败方向与它在 kill_tree 作守卫（False＝不发）的实际消费
    相反（code-review item b40932a5ab6d）。OpenProcess 也打不开（已亡/
    受保护进程——受保护进程 TerminateProcess 同样打不开，拒杀不损击杀
    可达性）才按 False。三态语义接口 kill_group_alive 单独处理 None。
    非 int 形态 pid（None 占位等，int(None) 抛 TypeError）同向 False——
    与 linux 后端 pid_alive_signal 的入参转换收口口径对齐。"""
    try:
        pid = int(pid)
    except (TypeError, OSError, ValueError, OverflowError):
        # OverflowError 同口径（int(inf) 非 ValueError，4d631e6c6be2）——
        # inf 型 float pid 同走「目标不存在」False 分支，不裸上抛穿透布尔契约。
        return False
    try:
        import psutil
    except ImportError:
        pass  # psutil 缺失：落原生 OpenProcess 兜底（非确定性否定）
    else:
        try:
            return psutil.pid_exists(pid)
        except (OSError, ValueError):
            return False
    try:
        h = _open_process(pid, PROCESS_QUERY_LIMITED_INFORMATION)
    except Exception:  # noqa: BLE001 — 非 Windows 装载形态（kernel32 不可用）
        return False
    if not _handle_valid(h):
        return False
    try:
        _k32().CloseHandle(h)
    except Exception:  # noqa: BLE001 — 句柄收尾尽力而为，不影响存在性判定
        pass
    return True


def _pid_deterministically_dead(pid: int) -> bool:
    """摘除路径专用判死：仅 psutil.pid_exists 确定性否定才返回 True。

    与 ``_pid_alive`` 的差异：psutil 缺失时后者落 OpenProcess 兜底，其
    False 同时涵盖「已亡」与「句柄打不开的存活进程」（受保护进程/受限
    DACL——psutil 侧 AccessDenied 折 True），并非确定性否定；摘除路径把
    该 False 当已亡摘条目并 CloseHandle 会经 KILL_ON_JOB_CLOSE 整树误杀
    仍存活的 spawn 树（code-review item c69f2ee90f5a）。故本函数在
    psutil 缺失与探活异常时一律返回 False（无法核实 ⇒ 保守不摘），仅
    psutil 可用且 pid_exists 返回 False 才放行摘除。kill_tree 守卫等
    其余 ``_pid_alive`` 消费方失败方向安全（False＝拒杀/不动作），不受
    本形态影响。
    """
    try:
        pid = int(pid)
    except (TypeError, OSError, ValueError, OverflowError):
        return False
    try:
        import psutil
    except ImportError:
        return False  # psutil 缺失：OpenProcess 兜底 False 非确定性，保守不摘
    try:
        return not psutil.pid_exists(pid)
    except (OSError, ValueError):
        return False  # 探活异常：保守不摘


def _descendant_pids(root_pid: int) -> List[int]:
    """Toolhelp 快照遍历 root_pid 的全部后代 pid（直接+间接）。

    kill_tree 的 SIGKILL 兜底路径（Job Object 未登记时）：快照一次
    {pid: ppid}，BFS 收集后代（不保证拓扑序——TerminateProcess 相互独立，
    顺序无语义）。快照失败返回空表（调用方仍直接杀 root 本体）。
    """
    k32 = _k32()
    snapshot = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not _handle_valid(snapshot):
        return []
    edges = {}
    try:
        entry = _PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
        ok = k32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            edges[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
            ok = k32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snapshot)
    children = {}
    for pid, ppid in edges.items():
        children.setdefault(ppid, []).append(pid)
    out: List[int] = []
    queue = [int(root_pid)]
    while queue:
        cur = queue.pop()
        for child in children.get(cur, ()):
            if child != int(root_pid) and child not in out:
                out.append(child)
                queue.append(child)
    return out


def _is_self_or_ancestor(pid: int) -> bool:
    """目标是否调用者自身或自身祖先（击杀守卫；ppid 链上溯，深度上限防环）。

    psutil 缺失时 ppid 链断裂仅能判「自身命中」——祖先链不可上溯按不命中
    放行（Windows 上击杀自身祖先的替身怪值形态由 _pid_alive 探活与调用方
    装载纪律共同兜底；linux 侧同名守卫语义见 linux.kill_tree docstring）。
    """
    pid = int(pid)
    if pid == os.getpid():
        return True
    cur = os.getppid()
    for _ in range(64):  # 深度上限：链环/孤儿收养异常形态防御
        if not cur or cur <= 0:
            return False
        if cur == pid:
            return True
        try:
            import psutil
            cur = psutil.Process(cur).ppid()
        except Exception:  # noqa: BLE001 — 链断（psutil 缺失/进程亡）按不命中
            return False
    return False


def _open_process(pid: int, access: int):
    return _k32().OpenProcess(access, False, int(pid))


# ═══════════════════════════════════════════════════════════════════════
# A 进程生命周期
# ═══════════════════════════════════════════════════════════════════════

# kill_tree 序列的 SIGTERM 优雅退出宽限参照值（与 linux.TERM_GRACE_SECONDS
# 同值同语义：进程组/整树清扫时序常量，取值由守卫测试钉住）
TERM_GRACE_SECONDS = 5


def _pop_creationflags(d: dict) -> int:
    """从 kwargs 取标准 ``creationflags``（兼容历史 ``creation_flags`` 拼写）。

    ``subprocess.Popen`` / ``asyncio.create_subprocess_*`` 的关键字是
    ``creationflags``（无下划线）——dockur 过机实测：误用 ``creation_flags``
    直接 TypeError，Windows 侧 spawn 全链不可用。两拼写按位合并，保留既有
    调用方（``creation_flags`` 形态）兼容。
    """
    return int(d.pop("creationflags", 0) or 0) | int(d.pop("creation_flags", 0) or 0)


def spawn_detached(cmd, cwd=None, env=None, *, new_session: bool = True,
                   keep_job_after_parent: bool = False,
                   **popen_kwargs) -> subprocess.Popen:
    """Popen 独立进程组形态：CREATE_NEW_PROCESS_GROUP + Job Object attach。

    ``new_session=True`` ≙ linux 的 start_new_session=True（独立控制台
    进程组，CTRL_BREAK 可按组投递 + spawn 后建 KILL_ON_JOB_CLOSE job）；
    ``new_session=False`` 为动态 passthrough（无组、无 job——信号直达直接
    子进程的既有语义）。``creation_flags`` 既有 kwargs 值按位并入不覆盖。
    不加 CREATE_NEW_CONSOLE：目标组须与调用者同控制台 CTRL_BREAK 才可达。

    ``keep_job_after_parent=True``：job 句柄移交子进程自持（瞬时触发方
    ——如 CLI ``fenix_update.py apply`` 受理即退——派生常驻编排进程的
    必选项，否则触发方退出联动 KILL_ON_JOB_CLOSE 秒杀子进程；详见
    _attach_job 注记）。仅 new_session=True 的 job 路径消费本参；
    new_session=False 下无 job、本参空转。
    """
    flags = _pop_creationflags(popen_kwargs)
    if new_session:
        flags |= CREATE_NEW_PROCESS_GROUP
        popen = _JobAttachedPopen(cmd, cwd=cwd, env=env, creationflags=flags,
                                  **popen_kwargs)
        _attach_job(popen, keep_job_after_parent=keep_job_after_parent)
        return popen
    return subprocess.Popen(cmd, cwd=cwd, env=env, creationflags=flags,
                            **popen_kwargs)


def run_detached(cmd, cwd=None, env=None, *, new_session: bool = True,
                 **run_kwargs) -> subprocess.CompletedProcess:
    """subprocess.run 独立进程组形态（run ≡ spawn + communicate + wait）。

    creation_flags 形态与 spawn_detached 同构；run 形态生命周期与调用方
    同步（等待返回），不做 Job Object attach（无孤儿泄漏面）。
    """
    flags = _pop_creationflags(run_kwargs)
    if new_session:
        flags |= CREATE_NEW_PROCESS_GROUP
    return subprocess.run(cmd, cwd=cwd, env=env, creationflags=flags,
                          **run_kwargs)


async def spawn_detached_async(cmd, cwd=None, env=None, *, new_session: bool = True,
                               shell: bool = False, **kwargs):
    """asyncio 子进程独立进程组形态（creation_flags 同步并入）。

    Windows 缺省事件循环为 Proactor（Python 3.8+），支持子进程；调用方
    显式 SelectorEventLoop 下 create_subprocess_* 会 RuntimeError 上抛
    （属调用方装配错误，不在本层吞）。asyncio.Process 无稳定句柄缝，
    不做 Job Object attach（整树兜底走 Toolhelp）。

    shell 分支入口形态守卫与 linux 后端同款（d99d44c4a26c 两后端同步）：
    既有契约是 cli_runner 的 [str(cmd)] 单元素表——空序列原 cmd[0] 会
    IndexError、多元素序列其余命令段静默丢弃、首元素非 str 静默接受，
    非「str 或单元素 [串] 序列」显式 ValueError。argv 分支 str 命令宽容
    折 ``[cmd]`` 同与 linux 后端同步（290f18d02fe0；code-review item
    98ca676c5f77）：防 *cmd 逐字符展开误用，入口形态守卫跨后端一致。
    """
    flags = _pop_creationflags(kwargs)
    if new_session:
        flags |= CREATE_NEW_PROCESS_GROUP
    kwargs["creationflags"] = flags
    if shell:
        if not isinstance(cmd, str):
            if (not isinstance(cmd, (list, tuple)) or len(cmd) != 1
                    or not isinstance(cmd[0], str)):
                raise ValueError(
                    "shell=True 需要字符串命令或单元素 [shell 串] 序列，"
                    f"得到：{cmd!r}")
            cmd = cmd[0]
        return await asyncio.create_subprocess_shell(
            cmd, cwd=cwd, env=env, **kwargs)
    # argv 形态对 str 命令做宽容折算（与 linux 后端同款，290f18d02fe0 两后端
    # 同步）：*cmd 原样展开会把整串拆成逐字符 argv（"git status" → 程序名
    # "g"），以误导性 FileNotFoundError 失败；折 [cmd] 单元素表＝整串作
    # 可执行名，入口拦截误用（code-review item 98ca676c5f77）
    if isinstance(cmd, str):
        cmd = [cmd]
    return await asyncio.create_subprocess_exec(
        *cmd, cwd=cwd, env=env, **kwargs)


def stdin_eof(proc) -> bool:
    """分层终止第一跳：关闭 stdin 管道投递 EOF（claude/dsh CLI 优雅层）。

    True＝管道在且本次关闭；False＝无管道/已关闭。one_shot 车道
    communicate 写完载荷即关闭（本接口对已关闭管道幂等返回 False），
    本兜底覆盖长持 stdin 的会话形态与残余管道。
    """
    stdin = getattr(proc, "stdin", None)
    if stdin is None or stdin.closed:
        return False
    try:
        stdin.close()
        return True
    except OSError:
        return False


def terminate_graceful(proc, grace_s: float = TERM_GRACE_SECONDS) -> None:
    """分层优雅终止：stdin-close → CTRL_BREAK → wait(grace) → TerminateProcess。

    分层顺序即 SPEC 钉死协议（stdin EOF 对 stdin-transport CLI 是无损
    优雅层；CTRL_BREAK 仅同控制台可达，失败静默落到补刀）。补刀后注册
    表残留的 job 句柄关闭（子树随 KILL_ON_JOB_CLOSE 收口）。收尾
    （communicate 排空等）差异化留调用方。
    """
    stdin_eof(proc)
    try:
        # CTRL_BREAK 按组投递（spawn 时 CREATE_NEW_PROCESS_GROUP 的组 id =
        # 子进程 pid）；无共享控制台（NSSM 服务等）时调用失败静默降级。
        _k32().GenerateConsoleCtrlEvent(CTRL_BREAK_EVENT, proc.pid)
    except Exception:  # noqa: BLE001 — 无控制台/句柄失效：优雅层静默缺席
        pass
    try:
        proc.wait(timeout=grace_s)
        _terminate_job_tree(proc.pid)
        return
    except subprocess.TimeoutExpired:
        pass
    # 补刀直接子进程走 _hard_kill_pid（exit code = TERMINATE_EXIT_CODE_
    # EXTERNAL 死法闭集，code-review item 3f9e95e9d129）：Popen.kill 在
    # Windows 是 TerminateProcess(handle, 1)，returncode 落 1 偏离
    # exit_code_signal_name 依赖的死法闭集；内部已吞已亡/权限异常，
    # 语义与原 proc.kill()+except OSError 静默降级等价。
    _hard_kill_pid(proc.pid)
    if _terminate_job_tree(proc.pid) is False:
        # job 未登记（attach 失败形态）：Toolhelp 兜底整树。stale 失配
        # （None，pid 已复用归无关新 occupant）跳过——按旧 pid 枚举+硬杀
        # 会整树误杀新占用者（code-review item 45e15686bcb7）。
        for pid in _descendant_pids(proc.pid):
            _hard_kill_pid(pid)


def _hard_kill_pid(pid: int) -> bool:
    """TerminateProcess 单进程硬杀（exit code = TERMINATE_EXIT_CODE_EXTERNAL
    ——SIGKILL 语义的 Windows 死法闭集形态，docstring 见 _terminate_job_tree
    注记；SIGKILL=9 在 Windows 上是程序自选退出码域，死法标签不可见）。"""
    try:
        h = _open_process(pid, PROCESS_TERMINATE)
        if not _handle_valid(h):
            return False
        try:
            return bool(_k32().TerminateProcess(h, TERMINATE_EXIT_CODE_EXTERNAL))
        finally:
            _k32().CloseHandle(h)
    except Exception:  # noqa: BLE001 — 已亡/权限：ESRCH 静默语义
        return False


def kill_tree(target_pid: int, sig: int, *, caller: str, resolve: bool = False) -> bool:
    """守卫版整树击杀：拒自身/祖先链；SIGTERM 优雅层 / SIGKILL 整树硬杀。

    守卫两拒绝分支与 linux.kill_tree 同构（命中记 WARNING 含调用点标识、
    按「目标不存在」语义返回 False）：

    1. 目标为调用者自身或自身祖先链成员（Windows 无进程组概念，守卫以
       ppid 上溯链替代 linux 的 getpgid(0) 自身组判定）；
    2. ``target_pid <= 0``（替身怪值——os.kill 语义下负值/0 是全组广播
       形态，Windows 上等价误杀面，一律拒绝）；非数值形态（None/str 型，
       int() 不可解析）同出口拒绝（code-review item 3fb18dd7a86c）。

    ``resolve`` 形态差异（显式文档化）：Windows 控制台进程组 id ＝ 组长
    pid（CREATE_NEW_PROCESS_GROUP 的入参即子进程 pid），本车道全部 spawn
    均为 new_session 组长形态，「成员 pid 解析组长」无独立语义——resolve
    形态下 target_pid 原样使用（与 linux 语义差异登记于知识页）。

    信号语义（返回 True＝击杀动作已发出；False＝守卫拒绝或目标不存在）：

    - SIGTERM：CTRL_BREAK 投递（同控制台可达；deliverable 探测即调用结果）
      → 不可达（无控制台）退化为 TerminateProcess（优雅层缺席显式降级；
      与 SIGKILL 同口径整树收口——组级投递缺席由 job/Toolhelp 整树硬杀
      补齐，不留代孤儿。返回 True——信号「已发出」语义）；
    - SIGKILL：Job Object 主（注册表句柄 TerminateJobObject 整树）+
      Toolhelp 后代枚举兜底 + root 本体补刀；
    - SIGTERM/SIGKILL 之外的信号值（sig==0 探活形态等）：按存在性检查
      处理（True/False），不投递。

    ESRCH 静默：目标已亡（打不开/探测不到）按 False 返回，调用方既有
    「组已不存在」路径不变。注册表条目 stale（pid 已复用归他人）同按
    False——不做任何按旧 pid 的击杀，防整树误杀新 occupant。
    """
    try:
        target_pid = int(target_pid)
    except (TypeError, ValueError, OverflowError):
        # 非数值目标 pid（None/str 形态）：与非正 pid 拒绝分支同出口
        # （code-review item 3fb18dd7a86c），按「目标不存在」语义返回 False。
        # OverflowError 同口径（int(inf) 非 ValueError，4d631e6c6be2）。
        _logger.warning(
            "kill_tree self-guard: caller=%s 非数值目标 pid=%r（替身怪值误杀面）"
            " — 拒绝击杀，按目标不存在静默返回",
            caller, target_pid,
        )
        return False
    if target_pid <= 0:
        _logger.warning(
            "kill_tree self-guard: caller=%s 非正目标 pid=%d（替身怪值误杀面）"
            " — 拒绝击杀，按目标不存在静默返回",
            caller, target_pid,
        )
        return False
    if _is_self_or_ancestor(target_pid):
        _logger.warning(
            "kill_tree self-guard: caller=%s 目标=调用者自身或祖先链成员 "
            "(pid=%d) — 拒绝击杀，按目标不存在静默返回",
            caller, target_pid,
        )
        return False
    if not _pid_alive(int(target_pid)):
        return False  # 已亡：ESRCH 静默语义，逐位对齐
    if sig == 0:
        return True  # 探活形态：存在即 True（未投递）
    if sig == SIGTERM:
        try:
            sent = bool(
                _k32().GenerateConsoleCtrlEvent(CTRL_BREAK_EVENT, int(target_pid)))
        except Exception:  # noqa: BLE001 — 无共享控制台：优雅层缺席
            sent = False
        if not sent:
            # CTRL_BREAK 不可达（NSSM 服务形态）：退化为 TerminateProcess。
            # 优雅层缺席是 Windows 无控制台承载的显式差异（知识页登记）。
            # 退化路径与 SIGKILL 同口径整树收口（job 主路径 + Toolhelp 兜底
            # + root 补刀）——优雅层的组级投递缺席须整树硬杀补齐，只杀
            # root 会留下代孤儿继续运行。
            job_rc = _terminate_job_tree(int(target_pid))
            if job_rc is True:
                return True
            if job_rc is None:
                # stale 失配（pid 已复用归他人）：不做任何按旧 pid 的击杀
                # （原目标已亡，Toolhelp 枚举+root 补刀会整树误杀新
                # occupant），按「目标不存在」语义返回 False。
                return False
            for pid in _descendant_pids(int(target_pid)):
                _hard_kill_pid(pid)
            _hard_kill_pid(int(target_pid))
        return True
    if sig == SIGKILL:
        job_rc = _terminate_job_tree(int(target_pid))
        if job_rc is True:
            return True
        if job_rc is None:
            return False  # stale 失配：不做任何按旧 pid 的击杀（原目标已亡）
        killed_any = False
        for pid in _descendant_pids(int(target_pid)):
            killed_any = _hard_kill_pid(pid) or killed_any
        return _hard_kill_pid(int(target_pid)) or killed_any
    # 其余信号值：Windows 无投递语义，按存在性收口（真值=目标在）
    return True


def bind_to_parent(sig: int = SIGTERM) -> bool:
    """PR_SET_PDEATHSIG 的 Windows 等价：Job Object kill-on-close 句柄移交父进程。

    自建 KILL_ON_JOB_CLOSE job → assign 自身 → 句柄 DuplicateHandle 进
    父进程 → 关闭自身副本：父死句柄表销毁 → job 关 → 自杀（泄漏即死，
    消费方 dashboard serve 孤儿自护）。``sig`` 形参保留签名兼容（linux
    侧为投递信号；Windows 侧 job 关闭是进程终止，信号值无语义，接收但不
    使用——文档化差异）。

    False＝父已亡 / 打开父失败 / job 建设或 assign 失败（嵌套 job 限制等）
    ——stderr 告警与「孤儿启动拒绝」策略留消费端（与 linux 同契约）。
    dup 移交失败的路径不等于进程终止：先摘 KILL_ON_JOB_CLOSE 限位再关
    自身副本（job 变 inert，关副本不再株连）；摘除失败则保留副本不关
    （句柄随进程生命周期存续）——两路均记 WARNING 后按 False 返回，
    进程存活、策略留消费端的契约保持成立。
    """
    try:
        ppid = os.getppid()
        if not ppid or ppid <= 0 or not _pid_alive(ppid):
            return False
        h_parent = _open_process(ppid, PROCESS_DUP_HANDLE)
        if not _handle_valid(h_parent):
            return False
        # k32 先于内层 try 绑定（OpenProcess 成功即 _K32 已缓存，此处不会
        # 抛）：finally 对 _make_kill_on_close_job 抛异常/返 None 的提前返回
        # 路径也能执行 CloseHandle(h_parent)，父进程句柄不随失败尝试泄漏。
        k32 = _k32()
        try:
            job = _make_kill_on_close_job()
            if job is None:
                return False
            if not k32.AssignProcessToJobObject(job, k32.GetCurrentProcess()):
                k32.CloseHandle(job)
                return False
            dup = ctypes.c_void_p(0)
            if not k32.DuplicateHandle(
                k32.GetCurrentProcess(), job, h_parent, ctypes.byref(dup),
                0, False, DUPLICATE_SAME_ACCESS,
            ):
                err = ctypes.get_last_error()
                # 自身副本此刻是 job 的最后一个句柄（父进程未拿到副本）：
                # 直接 CloseHandle 会触发 KILL_ON_JOB_CLOSE 整树终止＝在
                # return 前静默自尽。先摘 KILL_ON_JOB_CLOSE 限位使 job 变
                # inert（关副本不再株连）；摘除失败则保留副本不关（句柄
                # 随进程生命周期存续——宁泄漏勿自尽）。两路均记 WARNING
                # 后按 False 契约返回（进程存活，stderr 告警与孤儿启动
                # 拒绝策略照常留消费端）。
                disarm = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
                disarm.BasicLimitInformation.LimitFlags = 0
                disarmed = k32.SetInformationJobObject(
                    job, JOB_OBJECT_EXTENDED_LIMIT,
                    ctypes.byref(disarm), ctypes.sizeof(disarm),
                )
                _logger.warning(
                    "bind_to_parent: DuplicateHandle 失败 (winerror=%d) —"
                    "%s，按 False 返回（自身未被终止）",
                    err,
                    "KILL_ON_JOB_CLOSE 已摘除、自身副本安全关闭"
                    if disarmed else
                    "限位摘除失败、保留自身副本不关（随进程生命周期存续）",
                )
                if disarmed:
                    k32.CloseHandle(job)
                return False
            # 自身副本关闭：job 句柄此后仅存于父进程（父亡 → 表销毁 → 自杀）
            k32.CloseHandle(job)
            return True
        finally:
            k32.CloseHandle(h_parent)
    except Exception:  # noqa: BLE001 — 非 Windows/句柄异常按失败返回
        return False


def kill_group_alive(pgid: int) -> Optional[bool]:
    """进程组探活三态（sig=0 等价存在性检查，不投递信号）。

    True＝组长存活且有权探测 / False＝已亡（确定性否定）/ None＝psutil
    缺失等无法核实（调用方按各自保守方向处置）。Windows 组 id ≙ 组长 pid
    （见 kill_tree resolve 差异注记）；``pgid <= 0`` 与 ESRCH 同向 False
    （linux 同契约）；非数值 pgid（含 None 型占位）同向 False——两后端
    统一按「组不存在计」（code-review item cdd83a38c98f，收敛原 None
    裁决与 linux b75e7b05ba5d 口径的平台分叉：等待循环消费语义
    「False＝组空提前收口 / None＝按存活继续等待」不再跨后端漂移）。
    """
    try:
        pgid = int(pgid)
    except (TypeError, ValueError, OverflowError):
        # 非数值入参（含 None 型占位，int(None) 抛 TypeError 非 ValueError）
        # 按组不存在计（code-review item cdd83a38c98f，linux 后端
        # b75e7b05ba5d 同口径）：int() 转换收口进异常口径，不穿透三态契约。
        # OverflowError 同口径（int(inf) 非 ValueError，4d631e6c6be2）。
        return False
    if pgid <= 0:
        return False
    try:
        import psutil
    except ImportError:
        return None
    try:
        return psutil.pid_exists(pgid)
    except (OSError, ValueError):
        return None


# ═══════════════════════════════════════════════════════════════════════
# B 进程情报
# ═══════════════════════════════════════════════════════════════════════

def _psutil_process(pid: int):
    """psutil.Process 或 None（缺失/不存在/非法 pid——「读取失败」契约方向）。

    except 集含 TypeError（code-review item 29149927256e）：int(None) 抛
    TypeError 非 ValueError，None 型占位 pid 流入情报读面时按 None 收口
    （与 kill_group_alive 的 None 守卫及 linux 侧 ValueError→None 口径对齐），
    不得以异常穿透「读不到→None」契约。OverflowError 同口径收口
    （int(inf) 非 ValueError，4d631e6c6be2，linux 后端读面同族）。
    """
    try:
        import psutil
    except ImportError:
        return None
    try:
        return psutil.Process(int(pid))
    except (psutil.Error, TypeError, ValueError, OSError, OverflowError):
        return None


def read_cmdline_raw(pid: int) -> Optional[bytes]:
    """进程 cmdline 原始字节（NUL 分隔）；读不到（已退出/权限/psutil 缺失）
    → None；读到但 cmdline 为空 → b''（cmdline_argv 相应返回空列表）——
    「无法核实」与「确认无 argv」两态不折并，与 linux「存活但 cmdline 空
    返 b''」口径一致（code-review item 258801b94e60）。

    与 linux 契约同形：消费方 NUL 切 token / NUL→空格还原两形态各按既有
    口径（proc_utils.is_claude_process 以 argv[0] 判 claude/claude.exe）。
    """
    proc = _psutil_process(pid)
    if proc is None:
        return None
    try:
        argv = proc.cmdline()
    except Exception:  # noqa: BLE001 — psutil.AccessDenied/ZombieProcess 族
        return None
    if not argv:
        # 空 argv＝psutil 应答成功但确认无命令行：折 b''，与 linux 读到空
        # cmdline 返 b'' 同态（不与「读不到→None」合并）
        return b""
    return b"\0".join(str(a).encode("utf-8", "replace") for a in argv) + b"\0"


def cmdline_argv(pid: int) -> Optional[List[str]]:
    """cmdline 切 argv token（NUL 分隔、utf-8 replace 解码、空段丢弃）；读不到 → None。"""
    raw = read_cmdline_raw(pid)
    if raw is None:
        return None
    return [a.decode("utf-8", "replace") for a in raw.split(b"\0") if a]


def proc_stat_fields(pid: int) -> Optional[List[str]]:
    """Windows 无 procfs：恒 None（「读取失败」契约方向，形态兼容保留）。

    注意：探活/身份接口（pid_alive_stat / proc_start_ticks / process_info）
    在本后端**不叠本函数**（Windows 原生 psutil 实现），避免
    「读不到判死」的 fail-closed 翻转。
    """
    return None


def proc_start_ticks(pid: int) -> Optional[int]:
    """进程创建时刻（毫秒整，int(create_time()*1000)）；读不到 → None。

    pid + start_token 唯一确定一个进程实例（CreationTime 在进程创建时
    固定，对 exec/argv 变化免疫）——linux 侧 starttime 锚的平台同缝换。
    值为 pal 自产自销锚：跨后端（linux tick vs win32 毫秒）不可比，
    身份比对消费面两侧各自闭环。
    """
    proc = _psutil_process(pid)
    if proc is None:
        return None
    try:
        return int(proc.create_time() * 1000)
    except Exception:  # noqa: BLE001 — 读取竞态（进程恰亡）→ None
        return None


def pid_alive_stat(pid: int, zombie_is_dead: bool = False) -> bool:
    """进程存活判定；不可探测按已终止计（宁可少杀，linux 同方向）。

    ``zombie_is_dead`` 形参保留签名兼容：Windows 无僵尸态（无 Unix 父子
    收尸模型），两取值同语义（文档化差异）。非 int 形态 pid（None 占位等）
    按 False——int() 转换收口进 _pid_alive 异常口径
    （code-review item 29149927256e），不穿透布尔契约上抛。
    """
    return _pid_alive(pid)


def pid_alive_signal(pid: int) -> bool:
    """kill(pid,0) 口径存在性判定（Windows 上 os.kill(pid,0)＝TerminateProcess，
    MUST 走 psutil —— 见模块 docstring A 组陷阱注记）。

    他主进程（AccessDenied）按存活——与 linux「EPERM=存活」保守方向同构。
    非 int 形态 pid（None 占位等）同向按已终止计（False，int() 转换收口进
    _pid_alive 异常口径，linux pid_alive_signal 同族口径，
    code-review item 29149927256e）。
    """
    return _pid_alive(pid)


def readlink_cwd(pid: int) -> Optional[str]:
    """进程 cwd；读取失败/已退出/权限不足 → None。

    linux 侧「空串＝僵尸态原样返回」形态在 Windows 不存在（无僵尸态）。
    """
    proc = _psutil_process(pid)
    if proc is None:
        return None
    try:
        cwd = proc.cwd()
    except Exception:  # noqa: BLE001 — AccessDenied/读取竞态
        return None
    return str(cwd) if cwd else None


def parent_comm(pid: int) -> Optional[str]:
    """进程名（``/proc/<pid>/comm`` 的 psutil 同缝换：Process.name strip）；读不到 → None。"""
    proc = _psutil_process(pid)
    if proc is None:
        return None
    try:
        name = proc.name()
    except Exception:  # noqa: BLE001 — 读取竞态
        return None
    return str(name).strip() if name else None


def proc_dir_mtime(pid: int) -> Optional[float]:
    """进程创建时刻（秒级浮点，create_time 原值）；读不到 → None。

    ＝ linux「/proc/<pid> 目录 mtime ≈ 创建时刻」的 Windows 同缝换
    （v2_dev_server 启动宽限豁免的时间锚语义一致）。
    """
    proc = _psutil_process(pid)
    if proc is None:
        return None
    try:
        return float(proc.create_time())
    except Exception:  # noqa: BLE001 — 读取竞态
        return None


def read_procfile(relpath: str) -> Optional[bytes]:
    """Windows 无 procfs：恒 None（杂项消费点「读取失败」契约方向）。"""
    return None


PROCFS_ROOT = None  # Windows 无 procfs（路径构造消费面只存在于 linux 侧）


def proc_pids() -> List[str]:
    """全量 pid 枚举（psutil.pids 数字字符串列表；枚举失败异常上抛不吞）。

    linux 契约「OSError 上抛不吞」逐位对齐：吞成空表会把「无法枚举」
    伪装成「无进程」，破坏调用方降级语义。psutil 缺失折算 OSError 上抛
    （linux 契约类型口径同面）——ImportError 直穿会被只捕 OSError 的跨
    平台调用方击穿，本函数不设降级路径、但上抛类型与 linux 同一。
    """
    try:
        import psutil
    except ImportError as e:
        raise OSError("psutil 缺失：Windows 后端无法枚举进程 pid") from e
    return [str(p) for p in psutil.pids()]


# 合法 env 键名（与 linux.ENV_KEY_RE 同值同语义：非法键/含换行值跳过）
ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def process_environ(pid: int) -> dict:
    """读进程实环境为 dict（不可读/已退出 → 空 dict）。

    键集为在跑进程的实环境（迁移链非白名单凭记忆）；非法键名/含换行的值
    跳过（EnvironmentFile 行格式契约，与 linux 同构）。psutil 缺失 → {}。
    """
    proc = _psutil_process(pid)
    if proc is None:
        return {}
    try:
        raw_env = proc.environ()
    except Exception:  # noqa: BLE001 — AccessDenied/读取竞态
        return {}
    env = {}
    for key, value in dict(raw_env or {}).items():
        if not isinstance(key, str) or not ENV_KEY_RE.match(key):
            continue
        if not isinstance(value, str) or "\n" in value or "\r" in value:
            continue
        env[key] = value
    return env


def find_port_owner(port: int) -> Optional[dict]:
    """定位 LISTEN 目标端口的进程。

    端口契约 0..65535：畸形（int() 不可归一）/越界入参 stderr 留痕按
    None 返回，不做掩码折算（linux 后端 410d9030185c/fc74f3335509 同缝
    留痕纪律）。返回 {"pid": int, "cmdline": str, "starttime": int|None}
    或 None（无占用 / 无法判定）。psutil.net_connections（inet + LISTEN +
    laddr.port 匹配）；无管理员权限时他人条目 pid=None——全部候选均无
    pid 视「无法判定」（探测失败≠无占用者）返回 None 并 stderr 留痕，
    与 linux「匹配不上即不接管」保守语义同构。starttime 即
    proc_start_ticks 单源（接管方 kill 前身份复核，防 PID 复用误杀）。
    同端口多个**不同进程**的带 pid 占用者（SO_REUSE 跨进程共享监听等）
    按判定不唯一返回 None，与 linux 后端多占用者保守语义对齐
    （code-review item ccd773f6c5da）。同进程多地址/多 socket 并发监听
    （wildcard+具体地址并存等）按 pid 去重不触发多占用者判定——linux
    后端 /proc/<pid>/fd 扫描天然按 pid 去重，两后端对同一现场结论须
    一致（code-review item 956854d66f50）。

    地址匹配面与 linux 后端存在显式差异（code-review item 556695ae9288）：
    本平台按端口匹配 psutil 枚举的全部 LISTEN 条目——绑到具体非环回
    地址（如 192.168.x.x）的监听同样判得出占用者；linux 后端白名单仅
    覆盖环回（127.0.0.1/::1）与通配（0.0.0.0/::）四种监听形态，绑其他
    本机地址的监听按无占用者返回（linux.py「匹配不上即不接管」既有
    保守面）。同一接管决策面跨平台结果可分叉，属各自保守口径差异——
    仅文档化登记，不静默对齐、不改判定面。
    """
    try:
        port_int = int(port)
    except (TypeError, ValueError, OverflowError):
        # 入参畸形（含 None 型占位，int(None) 抛 TypeError 非 ValueError）：
        # 留痕按「无占用者」返回（code-review item 0a66449ae9da，对齐 linux
        # 后端 fc74f3335509 入参收口纪律——旧实现 int() 失败落入「探测异常」
        # 文案，排查方向被引向探测链而非上游入参）。OverflowError 同口径
        # （int(inf)，4d631e6c6be2 家族纪律）。
        sys.stderr.write(
            f"dashboard 端口占用者探测入参畸形 {port!r}"
            f"（合法 0..65535，按无占用者处理）\n")
        return None
    if not 0 <= port_int <= 0xFFFF:
        # 越界入参此前零留痕、循环比对恒不命中而静默返 None，「为何探测
        # 不到占用者」排查零线索；对齐 linux 后端 find_port_owner
        # （410d9030185c）的越界留痕纪律（code-review item 0a66449ae9da）。
        sys.stderr.write(
            f"dashboard 端口占用者探测入参越界 {port_int}"
            f"（合法 0..65535，按无占用者处理）\n")
        return None
    try:
        import psutil
    except ImportError:
        return None
    unknown_pid = False
    owners: List[dict] = []
    seen_pids: set = set()
    try:
        for conn in psutil.net_connections(kind="inet"):
            laddr = getattr(conn, "laddr", None)
            if laddr is None or getattr(laddr, "port", None) != port_int:
                continue
            if conn.status != psutil.CONN_LISTEN:
                continue
            pid = getattr(conn, "pid", None)
            if not pid:
                unknown_pid = True  # 无管理员权限形态：条目在、归属不可判
                continue
            if int(pid) in seen_pids:
                # 同进程多条 LISTEN 条目（同时绑 0.0.0.0 与 127.0.0.1 等多
                # 地址/多 socket 形态）：按 pid 去重跳过，仅「不同进程各持
                # 一条 LISTEN」触发多占用者判定（code-review item
                # 956854d66f50，与 linux 后端按 pid 去重行为对齐）。
                continue
            seen_pids.add(int(pid))
            argv = cmdline_argv(pid) or []
            owners.append({"pid": int(pid), "cmdline": " ".join(argv).strip(),
                           "starttime": proc_start_ticks(pid)})
    except Exception as e:  # noqa: BLE001 — 探测异常≠无占用者，兜底 None + 留痕
        sys.stderr.write(f"dashboard 端口占用者探测异常（按无占用者处理）: {e}\n")
        return None
    if len(owners) > 1:
        # 先收集全部占用者再判定（code-review item ccd773f6c5da，与 linux
        # 后端 find_port_owner 对齐）：psutil 枚举序非确定，命中首条即返回
        # 会让接管决策落在非预期进程上——按「无法判定」保守返回 None
        # （调用方接管策略对 None 既有保守处置）。
        sys.stderr.write(
            f"dashboard 端口 {port_int} 存在多个占用者 PID "
            f"{', '.join(str(o['pid']) for o in owners)}"
            f"（判定不唯一，按无占用者处理）\n")
        return None
    if owners:
        if unknown_pid:
            # 混合占用形态（code-review item 5d96bda4913c）：可归属占用者与
            # 不可归属（无管理员权限）监听并存——单一占用者结论成立，但他方
            # 监听归属未核实，补留痕防静默吞险（接管决策按单一占用者进行，
            # 风险面随留痕显性化）
            sys.stderr.write(
                f"dashboard 端口 {port_int} 归属占用者 PID {owners[0]['pid']}"
                f" 之外尚有归属不可判的监听条目（需要管理员权限）——按单一"
                f"占用者结论返回，他方监听归属未核实。\n")
        return owners[0]
    if unknown_pid:
        sys.stderr.write(
            f"dashboard 端口 {port_int} 存在监听但归属进程不可判（需要管理员"
            f"权限），按无占用者处理——接管语义保守跳过。\n")
    return None


def listen_inodes_for_port(port: int) -> List[str]:
    """Windows 无 socket inode 概念：恒 []（「无监听」降级方向已文档化）。

    身份收口消费面（v2_dev_server）以 inode 断 socket 身份——Windows 侧
    该判据不可用，消费面按「本轮无监听」处置（重试窗兜底不变）。
    """
    return []


def proc_socket_links(pid: int) -> Optional[List[str]]:
    """Windows 无 fd 软链接读面：恒 None（「无法核实」契约方向）。"""
    return None


def process_tree_cpu_seconds(proc) -> Optional[float]:
    """run 子进程进程树累计 CPU 时间（秒），不可解析返回 None（fail-open）。

    psutil Process.cpu_times()（user+system）+ children(recursive) 树汇总，
    对 execvp 形态的后代（node/ocr）覆盖与 linux 侧 /proc children 汇总
    同构。任一环节不可解析（psutil 缺失/进程亡/权限）→ None，看门狗
    fail-open 不触发（宁可漏杀不可误杀，linux 同方向）。
    """
    pid = getattr(proc, "pid", None)
    try:
        pid = int(pid)
    except (TypeError, ValueError, OverflowError):
        # 非数值 pid（str 形态等，None 已由下方非正判定覆盖）：int() 转换
        # 收口进契约口径（code-review item 22810760dbae），任一环节不可
        # 解析 → None fail-open，不在 try 块外抛异常穿透
        # OverflowError 同口径（int(inf) 非 ValueError，4d631e6c6be2）。
        return None
    if pid <= 0:
        return None
    try:
        import psutil
    except ImportError:
        return None
    try:
        root = psutil.Process(int(pid))
        procs = [root, *root.children(recursive=True)]
        total = 0.0
        read_any = False
        for p in procs:
            try:
                times = p.cpu_times()
            except (psutil.Error, OSError):
                continue  # 遍历间隙消亡的后代跳过
            total += float(times.user) + float(times.system)
            read_any = True
        if not read_any:
            # 全树零节点可读（含顶层进程自身恰亡的 NoSuchProcess 竞态/
            # AccessDenied，code-review item 4a6ab2ffb8f8）→ 判据不可用，
            # 与 linux 同口径折算 None（fail-open）：0.0 会被看门狗当成
            # 「进程树 CPU 零增长」的有效观测，与 mtime 判据叠加即误杀面。
            return None
        return total
    except (psutil.Error, OSError, ValueError):
        return None  # 顶层 pid 读不到 → 判据不可用，调用方 fail-open


# is_alive_with_identity 的合法锚键（与 linux 同闭集；未知锚键拒绝）
_IDENTITY_ANCHOR_KEYS = ("start_ticks", "cwd_real", "cwd_prefix")


def is_alive_with_identity(pid: int, identity) -> Optional[bool]:
    """身份锚定探活，fail-closed 三态：True＝锚定命中 / False＝失配 / None＝无法核实。

    锚键、备选析取/合取、三态合并语义与 linux 逐位同构（start_ticks 锚
    在本后端即 start_token 毫秒值，pal 自产自销闭环）；``cwd_real`` /
    ``cwd_prefix`` 锚经 psutil cwd + realpath 归一。读不到 → None，消费
    端保守方向各自保留，本接口不代选。
    """
    if identity is None:
        # None 型占位与空列表同口径折进契约异常（code-review item
        # ea0161a9722e，linux 后端同函数收口平移）：裸 list(None) 的
        # TypeError 不穿透三态契约面
        raise ValueError("identity 须为至少一个锚定字典（或其非空列表）")
    try:
        alternatives = [identity] if isinstance(identity, dict) else list(identity)
    except TypeError as e:
        # 不可迭代占位怪值（int/float 等）list() 抛裸 TypeError：收口进
        # 三态契约 ValueError 面（与上方 None 收口同文案，linux 后端同构
        # 点同步收口 c9484b17d167；code-review item dec5b730852c）
        raise ValueError("identity 须为至少一个锚定字典（或其非空列表）") from e
    if not alternatives:
        raise ValueError("identity 须为至少一个锚定字典（或其非空列表）")
    try:
        pid = int(pid)
    except (TypeError, ValueError, OverflowError):
        # 非数值 pid（含 None 型占位）按「无法核实」（None）返回：linux 后端
        # 同函数收口（code-review item 6a1435d49d45）平移，两后端三态契约
        # 一致，不裸抛 TypeError 穿透（code-review item 7e1b729cb45c）
        # OverflowError 同口径（int(inf) 非 ValueError，4d631e6c6be2）。
        return None
    any_unknown = False
    for alt in alternatives:
        if not isinstance(alt, dict) or not alt:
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
            return None
        # start_ticks 锚值非数值（str 占位、畸形反序列化产物等怪值）按
        # 「锚值不可核实」折算 None，不穿透三态契约（code-review item
        # 199dd40719b5，linux 后端同构点同步收口）：int(None) 抛 TypeError
        # 非 ValueError（726fe43ce12d / b75e7b05ba5d 同族双异常口径），
        # OverflowError 同口径（int(inf) 非 ValueError，4d631e6c6be2）。
        try:
            want_ticks = int(want)
        except (TypeError, ValueError, OverflowError):
            return None
        if got != want_ticks:
            return False
    if "cwd_real" in alt or "cwd_prefix" in alt:
        if ("cwd_real" in alt and (
                alt["cwd_real"] is None or not str(alt["cwd_real"]).strip())) or (
                "cwd_prefix" in alt and (
                    alt["cwd_prefix"] is None
                    or not str(alt["cwd_prefix"]).strip())):
            return None  # cwd 锚值为 None/空白串 → 无法核实（与 start_ticks
            # 锚 None 分流同构，防 realpath(str(None)) 折算字面 'None' 或
            # realpath("") 折算调用者 cwd 产出确定性 False 失配/前缀假命中
            # 误杀锚定消费方，code-review item a186408cbdac / e872032e77ad；
            # linux 后端同构点同口径）
        link = readlink_cwd(pid)
        if not link:
            return None  # 读不到 → 无法核实（不折算调用者 cwd，防身份误锚）
        cwd_real = os.path.realpath(link)
        if "cwd_real" in alt and cwd_real != os.path.realpath(str(alt["cwd_real"])):
            return False
        if "cwd_prefix" in alt:
            base_real = os.path.realpath(str(alt["cwd_prefix"]))
            if cwd_real != base_real and not cwd_real.startswith(base_real + os.sep):
                return False
    return True


def process_info(pid: int) -> Optional[dict]:
    """具名进程情报快照（SPEC 钉死形状 {alive, cmdline, exe, cwd, ppid,
    start_token}）；快照语义字段独立允许部分缺席；整体读不到 → None
    fail-closed 按死处置。``start_token`` 即 proc_start_ticks 单源。

    ``alive``/``start_token`` 自同一 proc 句柄派生（code-review item
    4d1ee155d73f，对齐 linux 单读快照纪律 78fde0c13fa5）：psutil.Process
    句柄按 (pid, create_time) 身份锚定，句柄上重读 is_running/create_time
    不受读取间隙 pid 复用影响——原先另经 _pid_alive/proc_start_ticks
    独立重读会拼出「新进程 alive=True 配旧进程毫秒锚」的自相矛盾快照，
    误锚 pid+start_token 复用防护消费面。cmdline 允许缺席，同走本锚定
    句柄读面（code-review item 16aea0aee201），不再经 cmdline_argv 另建
    句柄（通用 NUL 切 argv 读面仍供其余消费点使用）。
    """
    proc = _psutil_process(pid)
    if proc is None:
        return None
    try:
        # cmdline 同走锚定句柄（item 16aea0aee201）：原先经 cmdline_argv(pid)
        # 另建新句柄，读取间隙 pid 复用时可能取到新进程实例 argv，与旧实例
        # start_token 拼成矛盾快照。行为等价：读不到（AccessDenied/已退出/
        # 竞态）折 None，与 cmdline_argv「读不到 → None」契约同向；空 argv
        # 同返 []（不折 None，与 linux「确认无 argv」两态口径一致）。
        try:
            cmdline = proc.cmdline()
        except Exception:  # noqa: BLE001 — 读不到折 None（缺席语义）
            cmdline = None
        try:
            exe = str(proc.exe())
        except Exception:  # noqa: BLE001 — AccessDenied/已退出 → 缺席
            exe = None
        try:
            ppid = int(proc.ppid())
        except Exception:  # noqa: BLE001 — 读取竞态 → 缺席
            ppid = None
        try:
            cwd = proc.cwd()
        except Exception:  # noqa: BLE001 — AccessDenied → 缺席
            cwd = None
        try:
            start_token = int(proc.create_time() * 1000)
        except Exception:  # noqa: BLE001 — 读取竞态 → 缺席
            start_token = None
        try:
            alive = proc.is_running()
        except Exception:  # noqa: BLE001 — 不可核实按已终止计（宁可少杀）
            alive = False
        return {
            "alive": alive,
            "cmdline": cmdline,
            "exe": exe,
            "cwd": str(cwd) if cwd else None,
            "ppid": ppid,
            "start_token": start_token,
        }
    except Exception:  # noqa: BLE001 — 快照中途进程消亡按 None（fail-closed）
        return None


def orphaned_process() -> bool:
    """孤儿启动判据（linux「PPID==1 已被收养」的 Windows 同缝换）。

    Windows 无 pid 1 收养模型：父进程亡后 ppid 残留死值——判据为
    「父进程已不存在」（ppid 空值/已亡）。psutil 缺失或父进程可探测失败
    按 False（不阻断启动——bind_to_parent 的 job 兜底仍在；显式文档化
    「无法核实不拒启动」差异）。linux 后端实现为 ``os.getppid() == 1``
    逐位等价（消费方 server.py 平移链）。

    ppid==1 不作短路特判（code-review item ff9ba35edf96：原短路在核实
    父进程存在性之前即判孤儿，与上述「父进程已不存在」判据自相矛盾）
    ——统一落下方 pid_exists 存在性判据：原生 Windows pid 1 恒非真实
    进程（Idle=0、System=4），pid_exists(1)==False 判孤儿方向与旧短路
    行为收敛一致；pid 1 真实在位的异常形态按「父进程存在」不判孤儿，
    与判据自洽。
    """
    ppid = os.getppid()
    if not ppid or ppid <= 0:
        return True
    try:
        import psutil
    except ImportError:
        return False  # 无法核实 → 不阻断（job 兜底）
    try:
        return not psutil.pid_exists(ppid)
    except (OSError, ValueError):
        return False


def exit_code_signal_name(exit_code) -> Optional[str]:
    """退出码 → 信号死法标记名；非信号死法形态 → None。

    Windows 闭集（见模块 docstring B 组注记）：STATUS_CONTROL_C_EXIT →
    "CTRL_BREAK"；0xFFFFFFFF（taskkill /F、Stop-Process 默认形态）→
    "SIGKILL"。143/128+N/负值数字形态在 Windows 是程序自选退出码（无
    POSIX 信号投递语义），一律 None——runner 侧 [signal-kill:] 标签据此
    平台化（Linux 后端为 129..159/负信号闭集逐字平移）。
    """
    if not isinstance(exit_code, int) or exit_code == 0:
        return None
    # DWORD 归一（G1-12 过机复验发现）：subprocess.wait()/psutil 报有符号
    # 32 位形态（真 CTRL_BREAK 死 = -1073741510，外部强杀 = -1），与上面的
    # 无符号常量直接比较永不命中——纯逻辑测试喂无符号字面量所以 Linux 侧
    # 全绿，生产路径却整条失灵。仅大绝对值负数（NTSTATUS 域）还原 DWORD
    # 再比对；小负数（POSIX 信号形状 -9/-15）保持 None 不误标（docstring
    # 「负值一律 None」契约按信号形状域收窄解释）。
    code = exit_code
    if code < 0 and (abs(code) > 0xFFFF or code == -1):
        # -1 ＝ 0xFFFFFFFF 的有符号形态（TerminateProcess/Stop-Process 经
        # wait()/psutil 上报的形状），与 POSIX 信号形状不冲突（POSIX 无 -1）。
        code &= 0xFFFFFFFF
    if code == STATUS_CONTROL_C_EXIT:
        return "CTRL_BREAK"
    if code == TERMINATE_EXIT_CODE_EXTERNAL:
        return "SIGKILL"
    return None


# ═══════════════════════════════════════════════════════════════════════
# C 文件锁（msvcrt.locking 1 字节纪律）
# ═══════════════════════════════════════════════════════════════════════

# 「锁被占」类 errno（重试契约闭集）：EACCES/EAGAIN 与 linux 同闭集；
# EDEADLOCK（36，Windows msvcrt.locking 文档化返回码之一）平台补编。
# [fenix-ignore:25df3b25ad6e] 误报：MSDN _locking 页对 EDEADLOCK 的定义即
# 「Locking violation（LK_LOCK 10 次重试仍锁不上）」，与 EACCES 同属锁被占
# 信号，win32 真实锁竞争可报此码（b4fb193d8457 既有决策），摘出会把竞争
# 误判 FileLockUnavailable；自锁形态在 win32 无可区分 errno，无法按建议
# 选择性快速失败。
_LOCK_BUSY_ERRNOS = frozenset({
    errno.EACCES, errno.EAGAIN, getattr(errno, "EDEADLOCK", 36),
})

_LOCK_NBYTES = 1  # 1 字节加锁纪律（强制锁面，design R3）


def _msvcrt():
    import msvcrt  # noqa: 平台专属惰性导入（Linux 上 import 本模块不触发）
    return msvcrt


def _lock_fd(fileobj) -> int:
    """fileobj/fd 双形态归一为 fd（msvcrt.locking 只收 fd）。"""
    fd = getattr(fileobj, "fileno", None)
    return int(fd()) if fd is not None else int(fileobj)


def _seek0(fd: int) -> None:
    # msvcrt.locking 从**当前位置**起算（经典陷阱）：lock/unlock 前显式回 0
    os.lseek(fd, 0, os.SEEK_SET)


def flock_exclusive(fileobj, *, nonblocking: bool = False) -> None:
    """单次排他锁（msvcrt.locking LK_NBLCK 1 字节纪律；失败抛 OSError）。

    ``nonblocking=False`` 的「阻塞」语义以 50ms 步长无限重试表达
    （msvcrt LK_LOCK 仅重试 10 次，不满足 linux 无限阻塞契约）。
    锁被占类 errno 原样上抛（两因分类归 try_lock/exclusive_lock）。
    """
    msvcrt = _msvcrt()
    fd = _lock_fd(fileobj)
    _seek0(fd)
    deadline = None if nonblocking else time.monotonic() + float("inf")
    while True:
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, _LOCK_NBYTES)
            return
        except OSError as e:
            if e.errno not in _LOCK_BUSY_ERRNOS:
                raise
            if nonblocking:
                raise
            if time.monotonic() >= deadline:  # pragma: no cover — inf 不可达
                raise
            time.sleep(0.05)


def flock_release(fileobj) -> None:
    """LK_UNLCK 释放（close 亦隐式释放；失败原样上抛，linux 同契约）。"""
    msvcrt = _msvcrt()
    fd = _lock_fd(fileobj)
    _seek0(fd)
    msvcrt.locking(fd, msvcrt.LK_UNLCK, _LOCK_NBYTES)


@contextmanager
def _lock_handle(lock_f):
    """持锁句柄：yield 锁内区间，退出时 unlock + close（与 with_file_lock 同纪律）。"""
    try:
        yield lock_f
    finally:
        try:
            flock_release(lock_f)
        finally:
            lock_f.close()


def _open_companion_lock(path: Path):
    """``.<name>.lock`` 伴生锁文件打开（布局与 fs_utils.with_file_lock 同源）。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    return open(path.parent / f".{path.name}.lock", "w")


def try_lock(path):
    """单次抢伴生锁；成功返回持锁句柄，他方持锁返回 None；锁不可用抛
    ``FileLockUnavailable``（两因可区分契约与 linux 同构）。"""
    lock_f = _open_companion_lock(path)
    try:
        flock_exclusive(lock_f, nonblocking=True)
    except OSError as e:
        lock_f.close()
        if e.errno in _LOCK_BUSY_ERRNOS:
            return None
        raise FileLockUnavailable(f"文件系统不支持 flock（errno={e.errno}）") from e
    except BaseException:
        lock_f.close()
        raise
    return _lock_handle(lock_f)


def exclusive_lock(path, timeout_s: Optional[float] = None):
    """抢伴生锁；``timeout_s=None`` 无限轮询（现行缺省语义），有限值 50ms 步长限时。

    仅锁被占类 errno 值得重试，其余立即抛 ``FileLockUnavailable``；限时
    未抢到抛 ``FileLockBusy``（两因分类契约与 linux 同构）。
    """
    lock_f = _open_companion_lock(path)
    acquired = False
    try:
        if timeout_s is None:
            try:
                flock_exclusive(lock_f)
            except OSError as e:
                # 占用类 errno 在阻塞模式下由 flock_exclusive 无限重试不逃逸；
                # 非占用类（如文件系统不支持字节范围锁）按两因分类契约包装
                if e.errno not in _LOCK_BUSY_ERRNOS:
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
                    if e.errno not in _LOCK_BUSY_ERRNOS:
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
# D 托管（systemctl 缝 + NSSM 服务后端；systemd 语义映射见模块 docstring）
# ═══════════════════════════════════════════════════════════════════════

def _nssm_service_name(root) -> str:
    """服务名 = systemd_hosting.unit_name_for(root) 去 ``.service`` 后缀
    （命名单源跨平台一致；NSSM 服务名允许字母数字与连字符段）。"""
    import core.systemd_hosting as _hosting

    return _hosting.unit_name_for(root)[: -len(".service")]


def _require_nssm() -> str:
    """nssm.exe 路径探测；缺席抛 SystemdHostingError（含安装指引）。"""
    nssm = shutil.which("nssm")
    if not nssm:
        raise SystemdHostingError(
            "需要 NSSM：nssm.exe 不可用（Windows 承载后端为 NSSM 服务，"
            "备选 WinSW）。请安装 NSSM（winget install nssm 或 "
            "choco install nssm，或手动下载后加入 PATH）后重试。"
        )
    return nssm


_SERVICE_MISSING_RC = 1060  # ERROR_SERVICE_DOES_NOT_EXIST（首装预期态判据，design D1）


def _sc_query_rc(name: str):
    """``sc query <name>`` 一次执行： ``(stdout, rc)`` 失败证据透传形态。

    rc=None 表示异常形态（超时/SubprocessError/OSError，无退出码证据）；
    其余 rc 为 sc 退出码（数字、locale 无关）。stdout 在异常形态为 None，
    成功形态为 ``proc.stdout or ""``。
    """
    try:
        proc = subprocess.run(["sc", "query", name], capture_output=True,
                              text=True, encoding="utf-8", errors="replace",
                              timeout=30)
    except (subprocess.SubprocessError, OSError):
        return None, None
    return (proc.stdout or ""), proc.returncode


_SERVICE_STATE_RUNNING = 4  # SERVICE_RUNNING（数字态值，locale 无关）


def _service_state_ex(name: str):
    """状态查询 + 失败证据透传（design D1 私有助手；``_`` 面外，不触公开
    六协议进程 API——过机复验铁则口径不变）。

    Returns: (state, failure)
      - state: 解析出的数字态值；查询失败/解析失败时 None。
      - failure: None = 查询与解析均成功；``"not_installed"`` = sc query
        退出码 1060（ERROR_SERVICE_DOES_NOT_EXIST——服务确实未装=首装
        预期态）；其余非空字符串 = 真异常失败证据（非 1060 的非零退出码 /
        超时等 SubprocessError、OSError / rc 0 但无 STATE 段的解析失败）。
    """
    out, rc = _sc_query_rc(name)
    if rc is None:
        return None, "sc query 异常（超时/SubprocessError/OSError，无退出码）"
    if rc == _SERVICE_MISSING_RC:
        return None, "not_installed"
    if rc != 0:
        return None, f"sc query 退出码 {rc}"
    m = re.search(r"STATE\s*:\s*(\d+)", out or "")
    if m:
        return int(m.group(1)), None
    return None, "sc query rc 0 但无 STATE 段（解析失败）"


def _service_state(name: str) -> Optional[int]:
    """数字态值（兼容形态：失败证据不透传，stop/start/is_running 语义不变）。

    None 同时覆盖「未安装」「sc 瞬时失败/超时」「解析失败」——调用点不区分
    失败形态时沿用本入口；需要区分时改用 :func:`_service_state_ex`。
    """
    return _service_state_ex(name)[0]


def systemctl_available() -> bool:
    """Windows 无 systemd：恒 False（承载经 NSSM HostingProvider 六名）。"""
    return False


def run_systemctl(args, timeout: float = 30, *,
                  available: Optional[bool] = None) -> subprocess.CompletedProcess:
    """Windows 无 systemd：恒抛 SystemdHostingError（NSSM 承载指引文案）。"""
    raise SystemdHostingError(
        "需要 systemd：Windows 平台无 systemctl（非 systemd 环境）。"
        "Fenix Harness Windows 承载链为 NSSM 服务后端（HostingProvider 六名），"
        "systemctl 缝在本平台恒不可用。"
    )


def _nssm_set(nssm: str, name: str, param: str, *values: str) -> None:
    proc = subprocess.run([nssm, "set", name, param, *values],
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=60)
    if proc.returncode != 0:
        raise SystemdHostingError(
            f"nssm set {name} {param} 失败: {(proc.stderr or proc.stdout or '').strip()}")


def _nssm_remove_rollback(nssm: str, name: str) -> None:
    """半装服务回滚（code-review item 125d72161e26）：新装路径参数收口前失败
    时 ``nssm remove <name> confirm`` 摘除半装态——防半装被下次 install_unit
    的 already 分支伪装成健康（回滚判定见 install_unit 回滚锚注记）。尽力
    而为：remove 失败仅 WARNING 留对账锚不抛——本助手只在失败收尾路径调用，
    原始失败证据须原样透传调用者。"""
    try:
        proc = subprocess.run([nssm, "remove", name, "confirm"],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=60)
        if proc.returncode != 0:
            _logger.warning(
                "install_unit 回滚: nssm remove %s 失败（rc=%d: %s）——半装服务"
                "仍在位，请手工 nssm remove %s confirm 后重装", name,
                proc.returncode, (proc.stderr or proc.stdout or "").strip(), name)
        else:
            _logger.warning(
                "install_unit 回滚: %s 半装服务已 remove 摘除（参数收口前失败，"
                "不静默半装）", name)
    except (subprocess.SubprocessError, OSError) as e:
        _logger.warning(
            "install_unit 回滚: nssm remove %s 异常（%s）——半装服务仍在位，"
            "请手工 nssm remove %s confirm 后重装", name, e, name)


# ── A7/D5：服务环境注入（AppEnvironmentExtra REG_MULTI_SZ）与服务环境自检 ──

# NSSM 2.24 的环境注入参数是 AppEnvironmentExtra（REG_MULTI_SZ，元素边界
# 确定），不是 AppEnvironment；注入走注册表直写（winreg），绕开 nssm set
# 多参数引号坑（与 install.md §8 B3 口径一致）。
_SERVICE_ENV_VALUE = "AppEnvironmentExtra"


def _service_params_key(name: str) -> str:
    """服务 ``Parameters`` 键路径（f-string 现场构造——模块常量 ``str.format``
    会被调用点 arity 静态守卫误报为「模块函数缺实参」，测试
    test_callsite_arity_guard 实录）。"""
    return rf"SYSTEM\CurrentControlSet\Services\{name}\Parameters"


def _service_env_registry_read(name: str) -> Optional[list]:
    """读服务 ``Parameters\\AppEnvironmentExtra`` 现值（"K=V" 元素列表）。

    值/键缺席（首装、手工未配置）返回 []（fail-open——合并语义下空现值即
    纯增量写入）。读失败（权限形态等 OSError）返回 None＝现值不可考哨兵，
    调用方 MUST 跳过合并回写：空现值参与合并会整值替换既有手工条目，恰是
    本 SPEC 要防的清除形态（code-review item 1cf8b3a31062）。winreg 仅
    win32 存在：Linux 上恒 []（本模块 Linux 可 import，注入面经本 seam
    替身测试，docstring 模块头纪律不变）。
    """
    try:
        import winreg
    except ImportError:  # Linux：seam 替身测试注入面，真值读取不触达
        return []
    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            _service_params_key(name),
            0, winreg.KEY_READ,
        ) as key:
            value, _typ = winreg.QueryValueEx(key, _SERVICE_ENV_VALUE)
            if isinstance(value, (list, tuple)):
                return [str(v) for v in (value or [])]
            # 非 REG_MULTI_SZ 形态（管理员手工误以 REG_SZ 单字符串写入等，
            # code-review item f4c32ba946f1）：逐字符展开会把 "K=V" 炸裂成
            # 单字符列表、合并回写即摧毁手工现值——保守按单条目包装保留
            # 内容参与合并，WARNING 留痕供人工核对注册表值类型。
            if value:
                _logger.warning(
                    "install_unit: 读 %s 得到非多重字符串形态（类型 %s）——"
                    "按单条目包装保留现值参与合并，请人工核对注册表值类型",
                    _SERVICE_ENV_VALUE, _typ)
                return [str(value)]
            return []
    except FileNotFoundError:
        return []
    except OSError as e:
        # 读失败（权限形态非管理员等）：现值不可考时按空现值继续合并回写
        # 会把既有手工条目整值替换掉——恰是本 SPEC 要防的清除形态。返回
        # None 哨兵让调用方跳过合并写入（宁可本轮不注入也不覆写），WARNING
        # 留对账锚（code-review item 1cf8b3a31062）。
        _logger.warning(
            "install_unit: 读 %s 失败（%s）——现值不可考，跳过合并写入以防"
            "整值替换既有手工条目，服务环境本轮未注入，请人工核对注册表",
            _SERVICE_ENV_VALUE, e)
        return None


def _service_env_registry_write(name: str, values: list) -> bool:
    """整体回写 ``Parameters\\AppEnvironmentExtra``（REG_MULTI_SZ，原子）。

    Returns: True=写入成功；False=winreg 缺席（Linux seam 测试面）或写
    失败（调用方按 env 未生效口径继续，不阻塞安装主链）。
    """
    try:
        import winreg
    except ImportError:
        return False
    try:
        with winreg.CreateKey(
            winreg.HKEY_LOCAL_MACHINE,
            _service_params_key(name),
        ) as key:
            winreg.SetValueEx(
                key, _SERVICE_ENV_VALUE, 0, winreg.REG_MULTI_SZ,
                [str(v) for v in values])
        return True
    except OSError as e:
        _logger.warning(
            "install_unit: 写 %s 失败（%s）——服务环境未注入，重启后仍按"
            "系统环境解析", _SERVICE_ENV_VALUE, e)
        return False


def _merge_service_env(existing, env) -> list:
    """read-modify-write 合并（纯函数）：同键 K=V 覆盖、异键保留。

    install.md §8 手工 ``Set-ItemProperty -Name AppEnvironmentExtra`` 落的
    服务 PATH 最小集/DSH_HOME 等既有条目 MUST NOT 被整值替换清除——先取
    现值，env 同键替换、新键追加（顺序＝现值序在前、新增序在后）。无 '='
    的非法元素原样保留（注册表手工数据容错，不静默丢弃用户数据）。

    键名匹配按 casefold 归一（code-review item 9bf892d3b552）：Windows
    环境变量名大小写不敏感，同名异写（手工 ``Path=`` 与注入 ``PATH=``）
    按「同键覆盖」处置而非异键双写并存——Windows 环境块要求名称唯一，
    REG_MULTI_SZ 落下同名不同写条目即环境块畸形；覆盖写入保留 env 侧
    拼写，env 自身同名异写键保留首见拼写。
    """
    env = dict(env or {})
    env_keys = {str(k).casefold() for k in env}
    merged: list = []
    seen: set = set()
    seen_keys: set = set()
    for entry in existing or []:
        s = str(entry)
        key = s.split("=", 1)[0] if "=" in s else None
        if key is not None and key.casefold() in env_keys:
            continue  # 同键由新值覆盖（异键保留；键名 casefold 归一匹配）
        if s not in seen:
            seen.add(s)
            if key is not None:
                seen_keys.add(key.casefold())
            merged.append(s)
    for k, v in env.items():
        entry = f"{k}={v}"
        k_norm = str(k).casefold()
        if entry in seen or k_norm in seen_keys:
            continue  # env 自身同名异写键去重（保留首见拼写）
        seen.add(entry)
        seen_keys.add(k_norm)
        merged.append(entry)
    return merged


# ── fix-windows-service-userprofile：缺省 USERPROFILE 注入（LocalSystem
#    服务语义修复）──────────────────────────────────────────────────────
# SCM 为 LocalSystem 服务提供的 USERPROFILE 恒为 systemprofile（v0.1.5 真机
# 复现的漂移根因）；该后缀形态判定不依赖盘符与大小写。
_SYSTEMPROFILE_SUFFIX = "system32\\config\\systemprofile"

# LocalSystem 账户名等价形态（注册表 ObjectName 值域；小写归一比对）
_LOCALSYSTEM_ACCOUNT_NAMES = frozenset({
    "localsystem", ".\\localsystem",
    "nt authority\\system", "nt authority\\localsystem",
})


def _is_systemprofile_path(value: str) -> bool:
    """路径是否 SCM systemprofile（LocalSystem 缺省 USERPROFILE）形态。"""
    v = str(value).strip().strip('"').lower().replace("/", "\\")
    return v.endswith(_SYSTEMPROFILE_SUFFIX)


def _resolve_caller_userprofile():
    """安装调用者真实 profile 双读锚定（design D3，安装时刻解析）。

    ``os.environ["USERPROFILE"]`` 与 ``Path.home()`` 各读一侧，取非
    systemprofile 侧为锚（env 侧优先）；两读皆 systemprofile 或皆空
    （安装调用者本身已在服务上下文运行——此时调用者 profile 已不可考）
    → None，调用方跳过注入并附提示，不 fail 安装。
    """
    candidates = []
    env_profile = os.environ.get("USERPROFILE")
    if isinstance(env_profile, str) and env_profile.strip():
        candidates.append(env_profile.strip())
    try:
        home = str(Path.home())
    except (OSError, RuntimeError):
        home = None
    if home and home.strip():
        candidates.append(home)
    for cand in candidates:
        if not _is_systemprofile_path(cand):
            return cand
    return None


def _service_object_name(name: str):
    """服务账户（注册表 ``ObjectName`` 值——``sc qc`` SERVICE_START_NAME
    同源数据，读注册表免 sc 输出 locale 依赖）。

    Returns: 账户字符串；``ObjectName`` 值缺席（SCM 缺省）＝LocalSystem；
    winreg 缺席（Linux seam 测试面）或读失败 → None＝账户未知（守卫只对
    「判为非 LocalSystem」跳过，未知不拦截默认注入）。
    """
    try:
        import winreg
    except ImportError:
        return None
    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            rf"SYSTEM\CurrentControlSet\Services\{name}",
            0, winreg.KEY_READ,
        ) as key:
            value, _typ = winreg.QueryValueEx(key, "ObjectName")
        return str(value) if value else "LocalSystem"
    except FileNotFoundError:
        return "LocalSystem"  # ObjectName 缺席 = SCM 缺省 LocalSystem
    except OSError as e:
        _logger.warning(
            "install_unit: 读服务账户（ObjectName）失败（%s）——账户未知，"
            "缺省 USERPROFILE 注入不受守卫拦截", e)
        return None


def _is_localsystem_account(account) -> bool:
    """账户是否 LocalSystem 承载形态（守卫判据；空/未知 → False）。"""
    if not isinstance(account, str):
        return False
    return account.strip().lower() in _LOCALSYSTEM_ACCOUNT_NAMES


def _default_service_env(name: str, explicit_env, already_installed: bool):
    """缺省 env 集与跳过提示（本 SPEC 核心：LocalSystem 服务 profile 修复）。

    ``explicit_env`` 未显式指定 ``USERPROFILE``（键名 casefold 归一——
    Windows 环境变量名大小写不敏感）时缺省并入安装调用者
    profile：新装路径（无既存服务，NSSM 缺省 LocalSystem）恒注入；已装
    路径先过 LocalSystem 守卫——服务账户判为非 LocalSystem 专用账户时
    跳过（SCM 已为该账户提供真实 profile，注入安装者 profile 反成覆写
    错误值）。显式 env 同名键以显式值优先，守卫不约束显式传入。

    Returns: (default_env dict, userprofile_skip str|None)。跳过时
    default_env 为空、skip 为人读提示（返回 JSON ``userprofile_skip``
    字段，不 fail 安装）。
    """
    if "userprofile" in {str(k).casefold() for k in (explicit_env or {})}:
        # 键名 casefold 归一匹配（code-review item 9bf892d3b552）：显式传
        # 异写 ``userprofile`` 不触发跳过会让缺省注入与显式值经合并双写
        # 并存（Windows 环境块要求名称唯一，REG_MULTI_SZ 同名不同写）。
        return {}, None
    if already_installed:
        account = _service_object_name(name)
        if account is not None and not _is_localsystem_account(account):
            return {}, (
                f"服务账户为 {account}（非 LocalSystem）——SCM 已提供该账户"
                "真实 profile，跳过缺省 USERPROFILE 注入")
    anchor = _resolve_caller_userprofile()
    if anchor is None:
        return {}, (
            "无法确定安装调用者真实 profile（USERPROFILE 与 home 双读皆"
            "缺失或指向 systemprofile——安装调用者可能已在服务上下文运行），"
            "跳过缺省 USERPROFILE 注入；请由交互式管理员会话执行安装")
    return {"USERPROFILE": anchor}, None


def _service_env_map(name: str) -> dict:
    """AppEnvironmentExtra 元素 → dict（服务 PATH 视角自检用；无 '=' 忽略）。"""
    out = {}
    # 读失败哨兵 None 按缺席处理（fail-open）：自检回退系统 PATH 口径，
    # 不因现值不可考炸掉自检链
    for entry in _service_env_registry_read(name) or []:
        if "=" in entry:
            k, v = entry.split("=", 1)
            out[k] = v
    return out


# 自检工具面（A7）：服务 PATH 解析不到即缺陷——缺 PATH 正是 v0.1.1 实录
# 「预检放行、spawn 必败、三连烧」的服务侧根因，不等派发烧三轮才暴露。
_SERVICE_ENV_PROBES = (
    ("claude", "npm install -g @anthropic-ai/claude-code，或按 install.md §8 "
               "把 claude 所在目录补进服务 PATH 最小集"),
    ("git", "安装 Git for Windows，并把 <安装目录>\\cmd 补进服务 PATH 最小集"),
    ("python", "确认服务 PATH 含 Python 安装目录（或 install_unit env= 注入）"),
)


def _service_env_system_path() -> Optional[str]:
    """机器级系统 PATH（HKLM Session Manager Environment 的 Path）。

    服务实际继承的是 LocalSystem/服务账户的环境（机器级系统 PATH），
    与安装者进程（交互式管理员，叠加用户级 PATH）的 ``os.environ``
    PATH 可不同——A7 自检的回退取机器级同源值，避免「安装者 PATH 含
    claude/git/python 而服务 PATH 不含」的假阴性放行（code-review item
    b3dce02d0099）。winreg 仅 win32 存在：Linux 上返回 None（seam 替身
    测试注入面，真值读取不触达）；注册表不可达/值非字符串返回 None，
    由调用方落回安装者进程 PATH（假阴性边界见 _service_env_defects
    docstring）。
    """
    try:
        import winreg
    except ImportError:  # Linux：seam 替身测试注入面，真值读取不触达
        return None
    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
            0, winreg.KEY_READ,
        ) as key:
            value, _typ = winreg.QueryValueEx(key, "Path")
    except OSError:
        return None
    return value if isinstance(value, str) and value.strip() else None


def _service_env_defects(name: str, _resolve=None) -> list:
    """服务 PATH 视角解析 claude/git/python，缺失即缺陷明细（A7 自检）。

    服务 PATH＝AppEnvironmentExtra 内 PATH 条目（手工/install_unit 注入的
    最小集），未配置回退机器级系统 PATH（HKLM Session Manager
    Environment，LocalSystem 服务实际继承的同源取值）；机器级读取失败
    （Linux seam 测试宿主、注册表不可达）才落回安装者进程 PATH——该
    边界接受假阴性：安装者 PATH 是服务 PATH 超集时自检可能漏报（留此
    docstring 对账）。Returns: [{tool, hint}]，全解析成功为 []。
    ``_resolve`` seam：谓词注入面（tool, path_value）→ bool，测试替身
    用；生产经 shutil.which 按 PATHEXT 解析（.cmd shim 可见，与 spawn 侧
    spawn_argv0 同一解析口径）。
    """
    resolve = _resolve or (lambda tool, path_value: shutil.which(
        tool, path=path_value) is not None)
    env = _service_env_map(name)
    # PATH 条目读取按 casefold 归一（code-review item 9bf892d3b552）：
    # 手工异写 ``Path=`` 条目被精确匹配漏读会让自检误回退安装者自身
    # PATH，服务视角缺陷假阴性。
    path_value = next(
        (v for k, v in env.items() if str(k).casefold() == "path"), None
    ) or _service_env_system_path() or os.environ.get("PATH", "")
    defects = []
    for tool, hint in _SERVICE_ENV_PROBES:
        if not resolve(tool, path_value):
            defects.append({"tool": tool, "hint": hint})
    return defects


def _apply_service_env(name: str, env) -> bool:
    """env 非空时合并注入 AppEnvironmentExtra（read-modify-write 单跳）。

    Returns: True=注入已落（或 env 空/None 无事可做）；False=写入失败
    （不阻塞安装主链，WARNING 已留对账锚）。
    """
    if not env:
        return True
    existing = _service_env_registry_read(name)
    if existing is None:
        # 读失败哨兵：现值不可考时合并回写会以空现值整值替换既有手工条目
        # （install.md §8 手工 PATH 最小集等）——跳过写入，宁可本轮不注入
        # 也不覆写（code-review item 1cf8b3a31062；读取侧 WARNING 已留痕）。
        _logger.warning(
            "install_unit: %s 现值读取失败——跳过环境合并写入（防整值替换"
            "既有手工条目），服务环境本轮未注入", _SERVICE_ENV_VALUE)
        return False
    merged = _merge_service_env(existing, env)
    if not _service_env_registry_write(name, merged):
        return False
    _logger.info(
        "install_unit: %s 环境已合并写入 %s（%d 项）——服务运行中须 "
        "nssm restart 后新环境生效（SCM 仅在进程启动时读环境块）",
        name, _SERVICE_ENV_VALUE, len(merged))
    return True


def _already_installed_finish(
    name: str, root, supervisor, effective_env: dict,
    userprofile_skip, running: bool = False,
) -> dict:
    """已安装服务统一收尾（幂等重跑与 sc 抖动纠偏两分支共用单源）。

    env 注入（read-modify-write 合并；sc 抖动场景下服务环境此前从未被
    注入，照常落——code-review item c3ee353142b2）→ 服务环境自检 →
    supervisor 脚本在位同门校验（缺席时 nssm start 仍成功、python 找不
    到脚本立即退出、AppExit=0 Restart 无限节流重启——半坏被 ok=True
    伪装成健康，code-review item d69cdff3ab87 / 62104cbeae23）→ start
    拉起 → SystemdHostingError 转 dict 收尾。该约 30 行序列在 install_unit
    两分支近乎逐字重复且已发生过一次漂移，抽此处消除复制粘贴面
    （code-review item 169e8d77d26b）。

    ``running=True``（RUNNING 在位态）短路返回不 start——进程已在跑即
    脚本曾解析成功，拒判反破幂等承诺；纠偏分支恒 False（install 失败
    复查在位后一律补 start，RUNNING 时 start 自身幂等即返）。

    失败路径（supervisor 缺席 / start 失败）与成功路径同形附加
    ``env_defect`` / ``userprofile_skip``（code-review item
    20856db8906d）：env 注入与自检在 start 前已落，失败形状不收窄键集，
    消费端 .get 防御与下标取值两形态均安全。
    """
    _apply_service_env(name, effective_env)
    defects = _service_env_defects(name)
    if running:
        return {"ok": True, "error": None, "already": True, "unit": name,
                "env_defect": defects, "userprofile_skip": userprofile_skip}
    if not supervisor.is_file():
        return {"ok": False, "error": (
            f"supervisor 脚本缺席：{supervisor} 不存在——先完成项目部署"
            f"（.fenix/bin 播种）再安装服务。"), "already": True, "unit": name,
            "env_defect": defects, "userprofile_skip": userprofile_skip}
    try:
        start(root)
        return {"ok": True, "error": None, "already": True, "unit": name,
                "env_defect": defects, "userprofile_skip": userprofile_skip}
    except SystemdHostingError as e:
        return {"ok": False, "error": str(e), "already": True, "unit": name,
                "env_defect": defects, "userprofile_skip": userprofile_skip}


def install_unit(root, env=None) -> dict:
    """安装（如缺）并启动 NSSM 服务；幂等（已装且活跃不重建不重启）。

    ``env``（dict|None，A7/D5）：非空时经 ``_apply_service_env`` 以
    REG_MULTI_SZ 形态合并写入 ``Parameters\\AppEnvironmentExtra``（同键
    K=V 覆盖、异键保留——§8 手工服务 PATH 最小集不被整值替换清除）。

    缺省 USERPROFILE 注入（fix-windows-service-userprofile）：``env``
    未显式指定 ``USERPROFILE`` 时，缺省并入安装调用者真实 profile
    （安装时刻 ``USERPROFILE``/``Path.home()`` 双读锚定，取非
    systemprofile 侧）。新装服务 NSSM 缺省 LocalSystem，恒注入；已装
    服务先过 LocalSystem 守卫——服务账户（注册表 ``ObjectName``，与
    ``sc qc`` SERVICE_START_NAME 同源）判为非 LocalSystem 专用账户时
    跳过（SCM 已为该账户提供真实 profile，注入安装者 profile 反成覆写
    错误值）；显式 ``env`` 同名键以显式值优先（守卫不约束显式传入）。
    双读解析失败/守卫跳过均不 fail 安装——返回 JSON 附
    ``userprofile_skip`` 人读提示（None＝缺省注入已落或显式指定），
    LocalSystem 服务进程因此解析到真实用户 profile 而非
    ``C:\\WINDOWS\\system32\\config\\systemprofile``。

    Returns: {"ok": bool, "error": str|None, "already": bool, "unit": str}
    （形状与 linux 后端 install_project_unit 逐字段同构；全部返回路径
    统一附加 ``env_defect``：服务环境自检明细 [{tool, hint}]，空列表＝
    全解析成功或自检未及（失败路径不收窄键集，code-review item
    20856db8906d）——ok 仍 True 时缺陷是预警面非安装失败；
    ``userprofile_skip`` 同口径全路径附加）。

    服务命令与 linux ExecStart 同源：``<python> <root>/.fenix/bin/
    fenixd_supervisor.py --project-root <root>``（AppDirectory=root）；
    日志经 AppStdout/AppStderr 落 ``<root>/.fenix/nssm/<服务名>.log``。
    supervisor 脚本缺席按失败返回（可读错误，不静默半装）。
    """

    name = _nssm_service_name(root)
    proot = Path(root)
    supervisor = proot / ".fenix" / "bin" / "fenixd_supervisor.py"
    state, failure = _service_state_ex(name)
    # 缺省 USERPROFILE 注入集（本 SPEC）：已装路径过 LocalSystem 守卫、
    # 新装路径恒注入；显式 env 同名键以显式值优先（合并序＝缺省在前）。
    default_env, userprofile_skip = _default_service_env(
        name, env, already_installed=state is not None)
    effective_env = {**default_env, **dict(env or {})}
    if failure is not None:
        # 告警分级（design D1 / C4）：「not_installed」（sc query 退出码 1060，
        # 服务确实未装）是首装预期态——至多 debug 留痕，零 warning；拿到真
        # 瞬时失败证据（超时/异常/其他非零退出码/解析失败）才保留 warning
        # 对账锚。两者都按未安装走安装决策——若服务实际已在位，nssm install
        # 会因服务已存在失败，由下方 install 失败的 sc 复查纠偏为 already
        # 启动路径（幂等承诺在 sc 抖动下仍成立）。
        if failure == "not_installed":
            _logger.debug(
                "install_unit: %s 未安装（sc query 1060）—按首装走安装决策",
                name)
        else:
            _logger.warning(
                "install_unit: %s 状态查询失败（%s）—按未安装走安装决策，"
                "若服务实际已装由 install 失败复查纠偏", name, failure)
    if state is not None:
        # already 路径：env 注入照常落（read-modify-write 合并），运行中
        # 服务由 _apply_service_env 提示 restart 后生效；RUNNING 在位态
        # 短路不 start。env 注入/自检/supervisor 在位同门校验/start 收尾
        # 序列单源 _already_installed_finish（与 sc 抖动纠偏分支共用，
        # code-review item 169e8d77d26b）。
        return _already_installed_finish(
            name, root, supervisor, effective_env, userprofile_skip,
            running=state == _SERVICE_STATE_RUNNING)
    if not supervisor.is_file():
        # 失败路径同形附加两键（code-review item 20856db8906d）：服务尚未
        # 安装、自检未及，env_defect 恒空列表。
        return {"ok": False, "error": (
            f"supervisor 脚本缺席：{supervisor} 不存在——先完成项目部署"
            f"（.fenix/bin 播种）再安装服务。"), "already": False, "unit": name,
            "env_defect": [], "userprofile_skip": userprofile_skip}
    # 新装回滚锚（code-review item 125d72161e26）：nssm install 成功后服务已
    # 实际在位且 Application 已钉 sys.executable——参数写入任一步半途失败即
    # 半装态（AppParameters 缺失时 NSSM 以裸解释器运行服务、RUNNING 形态伪装
    # 健康；下次 install_unit 走 already 分支只补 env 注入与 start、不补参数，
    # 半装永不收敛）。两旗标在 try 外预置（except 判定须可引用）：
    # nssm_installed=True 仅在 install 成功返回后置位——sc 抖动纠偏/已装失败
    # 路径在位的服务非本轮所装，不回滚；params_sealed=True 在参数七连收口
    # （AppExit 双子参）后置位——收口后失败（含 start 失败）不回滚，服务已
    # 完整配置，remove 反毁完整安装（start 失败由下次 already 分支自愈拉起）。
    nssm_installed = False
    params_sealed = False
    try:
        nssm = _require_nssm()
        proc = subprocess.run(
            [nssm, "install", name, sys.executable], capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=60)
        if proc.returncode != 0:
            # sc 抖动误入重装（服务实际已装 → nssm install 因已存在失败）：
            # 复查一次状态纠偏——确认在位按 already=True 走启动路径返回
            # （幂等承诺在 sc 瞬时失败下仍成立）；确认不在位才按真失败上抛。
            state = _service_state(name)
            if state is not None:
                _logger.warning(
                    "install_unit: nssm install 失败但 %s 复查已在位"
                    "（state=%d）——按已安装纠偏走启动路径", name, state)
                # 纠偏分支先复算缺省注入集（code-review item 7eb287fa7083）：
                # sc 瞬时失败窗口内 default_env 曾按 already_installed=False
                # 计算、LocalSystem 守卫未生效——服务实际已在位须按已装复算
                # （守卫跳过形态同步更新 userprofile_skip），防专用账户服务
                # 手工配置的 USERPROFILE 条目被缺省注入整值覆盖。
                default_env, userprofile_skip = _default_service_env(
                    name, env, already_installed=True)
                effective_env = {**default_env, **dict(env or {})}
                # 纠偏收尾与 already 路径同源（_already_installed_finish，
                # code-review item 169e8d77d26b / c3ee353142b2）：env 注入与
                # 自检照常落（sc 抖动场景下服务环境此前从未被注入），恒补
                # start（无 RUNNING 短路，running=False）。
                return _already_installed_finish(
                    name, root, supervisor, effective_env, userprofile_skip)
            raise SystemdHostingError(
                f"nssm install {name} 失败: "
                f"{(proc.stderr or proc.stdout or '').strip()}")
        nssm_installed = True
        log_path = proot / ".fenix" / "nssm" / f"{name}.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        _nssm_set(nssm, name, "AppDirectory", str(proot))
        # NSSM install 已把 sys.executable 钉为 Application——AppParameters
        # 不得再带解释器（重复即 python 吃自身 MZ 头秒退，服务被 NSSM 节流
        # 置 SERVICE_PAUSED；G1-05 过机复验发现）。
        _nssm_set(nssm, name, "AppParameters",
                  f'"{supervisor}" --project-root "{proot}"')
        _nssm_set(nssm, name, "AppStdout", str(log_path))
        _nssm_set(nssm, name, "AppStderr", str(log_path))
        # NSSM 2.24 无 AppStdoutCreationBytesToPreserve（Invalid parameter 致
        # 安装断链）；OPEN_ALWAYS=4 追加语义，supervisor 重启续写同一日志。
        _nssm_set(nssm, name, "AppStdoutCreationDisposition", "4")
        _nssm_set(nssm, name, "Start", "SERVICE_AUTO_START")
        # NSSM 2.24 AppExit 需双子参（<exit_code> <action>），单值 "Default" 报
        # requires a subparameter（G1-05 过机复验发现）；显式钉 0→Restart 即默认看门狗语义。
        _nssm_set(nssm, name, "AppExit", "0", "Restart")
        params_sealed = True  # 参数七连收口：此后失败不回滚（服务已完整配置）
        # env 注入（A7/D5 + 本 SPEC 缺省 USERPROFILE）：安装完成路径在
        # start 前落（首启即读新环境块；NSSM 缺省 LocalSystem，调用者
        # profile 注入后服务内 Path.home() 即解析到真实用户 home）
        _apply_service_env(name, effective_env)
        defects = _service_env_defects(name)
        start(root)
        return {"ok": True, "error": None, "already": False, "unit": name,
                "env_defect": defects, "userprofile_skip": userprofile_skip}
    except SystemdHostingError as e:
        if nssm_installed and not params_sealed:
            _nssm_remove_rollback(nssm, name)
        # 失败路径同形附加两键（code-review item 20856db8906d）：此层自检
        # 未及（_require_nssm/nssm install 失败即抛时服务环境从未注入、
        # defects 局部未必已绑定），env_defect 恒空列表；userprofile_skip
        # 取入口缺省注入判定（纠偏复算形态已提前经 _already_installed_finish
        # 返回，不会落入本分支）。
        return {"ok": False, "error": str(e), "already": False, "unit": name,
                "env_defect": [], "userprofile_skip": userprofile_skip}
    except (subprocess.SubprocessError, OSError) as e:
        if nssm_installed and not params_sealed:
            _nssm_remove_rollback(nssm, name)
        return {"ok": False, "error": f"NSSM 服务安装失败: {e}",
                "already": False, "unit": name,
                "env_defect": [], "userprofile_skip": userprofile_skip}


def start(root) -> None:
    """拉起项目服务（幂等：RUNNING 即返回；失败 SystemdHostingError 上抛）。"""
    name = _nssm_service_name(root)
    state = _service_state(name)
    if state is None:
        raise SystemdHostingError(
            f"服务 {name} 未安装（sc query 无响应）——先 install_unit。")
    if state == _SERVICE_STATE_RUNNING:
        return
    nssm = _require_nssm()
    try:
        proc = subprocess.run([nssm, "start", name], capture_output=True,
                              text=True, encoding="utf-8", errors="replace",
                              timeout=60)
    except (subprocess.SubprocessError, OSError) as e:
        # nssm 超时等 SubprocessError/OSError 同口径包装上抛（linux 后端
        # run_systemctl 先例，两后端异常面一致）：install_unit already 路径
        # 只捕 SystemdHostingError 转 dict 返回，原样上抛会穿透其返回形态
        # 契约（code-review item 0d7f146e7635）。
        raise SystemdHostingError(f"nssm start {name} 执行失败: {e}") from e
    if proc.returncode != 0:
        raise SystemdHostingError(
            f"nssm start {name} 失败: "
            f"{(proc.stderr or proc.stdout or '').strip()}")


def stop(root) -> None:
    """停止项目服务（NSSM stop 同步等停——与 linux ``--no-block`` 即返的
    语义差异显式文档化；排水等待归消费端轮询的契约不变）。"""
    name = _nssm_service_name(root)
    if _service_state(name) is None:
        # _service_state 的 None 同时覆盖「未安装（returncode!=0）」与「sc 瞬时
        # 失败/超时（SubprocessError/OSError）」两形态——幂等静默只对前者
        # 成立；后者服务实际未被停止（消费端排水轮询按错误前提继续），
        # 留 WARNING 对账锚。
        _logger.warning(
            "stop: %s 状态查询无响应（未安装或 sc query 瞬时失败/超时）—"
            "按未安装幂等静默返回，若服务实际在运行则本次未被停止", name)
        return  # 未安装：幂等静默（linux stop 对缺失 unit 的静默语义同构）
    nssm = _require_nssm()
    try:
        proc = subprocess.run([nssm, "stop", name], capture_output=True,
                              text=True, encoding="utf-8", errors="replace",
                              timeout=60)
    except (subprocess.SubprocessError, OSError) as e:
        # 与 start 同口径包装（linux 后端 run_systemctl (SubprocessError,
        # OSError) 先例，code-review item 0d7f146e7635）：消费端对 stop 的
        # 失败面按 SystemdHostingError 契约消费。
        raise SystemdHostingError(f"nssm stop {name} 执行失败: {e}") from e
    if proc.returncode != 0:
        # FAILED 1062（SERVICE_NOT_ACTIVE）＝服务已不在运行：「先查 state 再
        # nssm stop」两步窗口内服务可能自行退出（崩溃/外部停止），停步语义
        # 已达成，竞态无害视为成功（code-review item 73e238426ed2；与
        # core/systemd_hosting.windows_service_stop 的 1062 容错先例、linux
        # 后端 systemctl stop 对已停 unit 的幂等成功同口径；数字码文本识别
        # 不随本地化漂移）。匹配以词边界锚定独立数字码（code-review item
        # 06a7817e160c）：失败输出含其他错误码拼接（10623 等）、路径段内嵌
        # 「1062」子串不再误命中为竞态成功；不加「FAILED 同行」强约束——
        # sc（FAILED 1062:）与 nssm 两宿失败文本形态存差异，词边界收窄是
        # 旧匹配集的真子集，只降误命中面不破既有容错面。
        if re.search(r"\b1062\b",
                     ((proc.stdout or "") + (proc.stderr or "")).upper()):
            return
        raise SystemdHostingError(
            f"nssm stop {name} 失败: "
            f"{(proc.stderr or proc.stdout or '').strip()}")


def is_running(root) -> bool:
    """服务是否 RUNNING（sc query 数字态解析，locale 无关）。"""
    return _service_state(_nssm_service_name(root)) == _SERVICE_STATE_RUNNING


def env_file(root):
    """项目服务 env 文件路径（复用 project_env_file 单源：<root>/.fenix/
    同位布局；消费经安装时注入 AppEnvironmentExtra——差异见 docstring）。"""
    import core.systemd_hosting as _hosting

    return _hosting.project_env_file(root)


def logs_hint(root) -> str:
    """日志排查提示（NSSM 文件日志形态，替 linux journalctl）。

    路径段加引号：项目根含空格（如 ``C:\\My Projects\\app``）时无引号的
    ``type`` 命令按空格断参失败，人工排查指引失效（code-review item
    77e878123c8a）；服务名段无空格不受影响，linux 侧 journalctl -u 单元
    名无空格无需同改。
    """
    log_path = Path(root) / ".fenix" / "nssm" / (
        _nssm_service_name(root) + ".log")
    return f'type "{log_path}"'


# ═══════════════════════════════════════════════════════════════════════
# E 环境/用户/文件系统
# ═══════════════════════════════════════════════════════════════════════

def home_dir(env: Optional[dict] = None) -> Optional[str]:
    """家目录三级解析：``HOME``（unix-y 工具常设）→ ``USERPROFILE`` →
    ``HOMEDRIVE+HOMEPATH`` → None（级内异常/空值落下一级，两级皆空 None）。
    ``~`` 展开由调用方按既有口径处理（git_env 侧 expanduser）。"""
    if env is None:
        env = os.environ
    home = env.get("HOME")
    if isinstance(home, str) and home.strip():
        return home
    profile = env.get("USERPROFILE")
    if isinstance(profile, str) and profile.strip():
        return profile
    drive = env.get("HOMEDRIVE")
    path_part = env.get("HOMEPATH")
    if isinstance(drive, str) and drive.strip() and isinstance(path_part, str) and path_part.strip():
        return drive + path_part
    return None


def current_user() -> Optional[str]:
    """当前用户名（getpass.getuser，env USERNAME 域内解析）；解析失败 → None。"""
    try:
        import getpass
        return getpass.getuser() or None
    except Exception:  # noqa: BLE001 — ImportError/无法解析（ linux 同契约 → None）
        return None


def ensure_link(src, dst) -> bool:
    """目录链接幂等补建：symlink → junction → copy 三级降级链。

    纪律与 linux 同构（src 缺席 → False；lexists 判定 + 悬空摘除自愈；
    有效链接/真实目录在位 → True 不重建；dst 被普通文件占位 → WARNING
    留痕按 False 返回（linux 同契约）；最终失败 OSError 上抛）。
    平台降级链差异：junction（``_winapi.CreateJunction``）目录等价无特权
    要求；copy（``shutil.copytree``）**内容在位但非链接**——身份语义
    （经链接读回同一文件）在 copy 态不成立，属显式文档化的最终降级
    （knowledge 页登记；消费面按「目录在位」语义消费不受影响）。
    """
    src = Path(src)
    dst = Path(dst)
    if not src.is_dir():
        return False
    if os.path.lexists(dst):
        is_link = dst.is_symlink() or _is_junction(dst)
        # Windows 悬空判定：链接目标不存在（islink/is_junction 形态统一按
        # 「exists()==False 但 lexists()==True」识别）→ 摘除重建
        if is_link and not dst.exists():
            # 悬空摘除统一 os.rmdir：is_dir() 跟随链接，悬空态恒 False（原
            # unlink 分支在 Windows 对目录符号链接/junction 抛 PermissionError，
            # 自愈永不生效）；本函数只产目录链接（target_is_directory=True /
            # junction 目录等价），rmdir 对两形态均有效。
            os.rmdir(str(dst))
        elif is_link and dst.is_dir():
            # 有效目录链接（symlink/junction 且目标确为目录）已在，不重建
            return True
        elif dst.is_dir():
            # 真实目录已在，不重建
            return True
        else:
            # 普通文件占位，或既有链接指向普通文件（目录链接并未真正在位，
            # code-review item ff834d4cad9e）：按未在位返回，False + WARNING
            # 留痕（linux 同契约：不抛异常，处置留消费端既有告警路径）
            _logger.warning(
                "ensure_link: dst 已被普通文件占位（非链接非目录，或既有链接"
                "指向普通文件），按未在位返回: %s",
                dst)
            return False
    try:
        dst.symlink_to(src, target_is_directory=True)
        return True
    except OSError:
        pass
    try:
        import _winapi  # noqa: 平台专属惰性（Linux 测试面以 mock 替换）
        _winapi.CreateJunction(str(src), str(dst))
        return True
    except OSError:
        pass
    # 最终降级：copy（内容在位、非链接——显式文档化差异）
    shutil.copytree(str(src), str(dst), dirs_exist_ok=True)
    return True


def _is_junction(path: Path) -> bool:
    """目录 junction 判定（reparse point 中 IO_REPARSE_TAG_MOUNT_POINT）。"""
    try:
        import _winapi  # noqa: 平台专属惰性
        return bool(
            os.lstat(str(path)).st_file_attributes
            & _winapi.FILE_ATTRIBUTE_REPARSE_POINT
        ) and not path.is_symlink()
    except (OSError, AttributeError, ImportError, ValueError):
        return False


def fsync_dir(path) -> None:
    """目录项刷盘纪律（FlushFileBuffers + FILE_FLAG_BACKUP_SEMANTICS）；
    尽力而为失败静默（linux 同契约：个别文件系统不支持时保留进程级
    崩溃安全保证）。"""
    try:
        k32 = _k32()
        h = k32.CreateFileW(
            str(path), GENERIC_WRITE, 0x7, None, OPEN_EXISTING,
            FILE_FLAG_BACKUP_SEMANTICS, None)
        if not _handle_valid(h):
            return
        try:
            k32.FlushFileBuffers(h)
        finally:
            k32.CloseHandle(h)
    except Exception:  # noqa: BLE001 — 尽力而为静默
        return


def atomic_replace(src, dst) -> None:
    """``os.replace`` + Windows 占用抖动短重试（20ms×5 后原样上抛）。

    Windows 上目标被他人短暂持有句柄（AV 扫描/并发读者）时 replace 抛
    PermissionError——限时重试吸收抖动，重试耗尽原样上抛（不吞）。
    Linux 后端为 ``os.replace`` 直通（零行为变化）。
    """
    src = str(src)
    dst = str(dst)
    last_err: Optional[OSError] = None
    for attempt in range(5):
        try:
            os.replace(src, dst)
            return
        except PermissionError as e:
            last_err = e
            if attempt < 4:  # 末次失败已无后续尝试，不再空等一轮
                time.sleep(0.02)
    raise last_err  # type: ignore[misc]


# ═══════════════════════════════════════════════════════════════════════
# F 测试基建
# ═══════════════════════════════════════════════════════════════════════

def pytest_timeout_method() -> str:
    """pytest-timeout 超时机制平台锚点：Windows 恒 ``"thread"``（无 SIGALRM）。"""
    return "thread"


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
