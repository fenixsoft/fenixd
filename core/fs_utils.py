"""fs_utils.py — 文件产物原子写公共助手。

verify_report 与 verify_scenarios 此前各持一份近乎相同的 ``_atomic_write``
拷贝（注释互称「同款」）且权限策略已漂移（code-review item 8b26fd7980ce）：
本模块收口为单一实现，mkstemp 唯一临时文件 + fsync + os.replace 的纪律一处
维护，两模块曾有差异的权限口径以参数显式表达：

- ``inherit_existing_mode=True``（verify_report 口径）：替换**既有**文件时
  继承其原权限——运维刻意收紧为 0600 的产物不被框架重合成静默放宽；
  **新**文件放宽到 0644，与常规 write_text 的 umask 缺省一致。
- ``inherit_existing_mode=False``（verify_scenarios 口径，缺省）：无条件
  chmod 0644，产物对非 root 辅助进程/人工其它账号可读。

另收口 ``fsync_parent_dir``：rename 后父目录 fsync 原语（item
74e17a6b9d5c 的持久化纪律），原为 admin_store 私有 ``_fsync_parent_dir``
被 signals/state_machine/admin_monitor/serving_registry 跨模块 import
私有名（item 671399f09114），提升于此公共归属，与 ``atomic_write_text``
尾部内联的目录 fsync 同属原子写持久化纪律族。

另收口跨模块共用的 flock 互斥原语 ``with_file_lock``：evolution 与
self_review 写 ``todo.md`` 须同一把锁，原语原为 evolution 私有
``_with_lock`` 被外部 import，提升于此公共归属（item 1a8a9328767b）。

另收口 ``git_c_env``：evolution 与 deliverables 此前各持一份逐字相同的
私有 ``_git_c_env``（git 子进程环境，强制 ``LC_ALL=C`` 消除文案判别对
运行环境本地化的依赖），环境口径演进存在两处漏改面（item 7ceb4ed0fe0f），
单点维护于此。

只依赖 stdlib，任何 core 模块均可安全导入。
"""

import errno
import logging
import os
import tempfile
import time
from pathlib import Path
from typing import Optional

from core.platform import api as pal
from core.platform.api import FileLockBusy, FileLockUnavailable

_logger = logging.getLogger("fenixd.fs_utils")


def atomic_write_text(path, content: "str | bytes", inherit_existing_mode: bool = False,
                      *, apply_mode: bool = True, fsync_parent: bool = True,
                      new_file_mode: int = 0o644) -> None:
    """mkstemp 唯一临时文件 + fsync + os.replace 原子写（单点实现）。

    固定 ``<name>.tmp`` 临时名在并发写同一目标时会互相截断：进程 A 完成
    write_text 后、进程 B 在同一 .tmp 上截断改写，随后任一方的 replace 都
    可能把截断内容落盘。唯一临时名保证并发写不可能产生截断产物——rename
    前目标不变，rename 后内容完整。

    mkstemp 以 0600 建临时文件，rename 前按 ``inherit_existing_mode`` 修复
    权限（语义见模块 docstring）；chmod 失败不阻断写入（权限是尽力而为的
    附属属性）。``apply_mode=False`` 跳过 chmod（产物保持 mkstemp 0600，
    平移自 runner/claude_adapter/state_machine 三份私有原子写的现行口径，
    W2 收敛时以参数显式表达而非默认放宽）。

    ``new_file_mode``（默认 0644，现网行为不变）：``inherit_existing_mode=True``
    且目标不存在（无既有权限可继承）时落盘的新文件权限。消费方对新文件
    有更保守口径时以该参数显式表达（registry.save 传 0600：dashboard.yaml
    含本机项目路径清单，其原私有实现回退 mkstemp 0600，收编到单点时
    不放宽），而非在调用方模块内私留原子写拷贝。``new_file_mode`` 仅在
    inherit 分支生效：``inherit_existing_mode=False``（缺省）路径无条件
    chmod 0644，此时显式传入非缺省 ``new_file_mode`` 会被入口守卫以
    ``ValueError`` 拒绝而非静默忽略（item 4134035d1dc3）。

    ``content`` 支持 bytes（str 先按 utf-8 编码落盘由 ``"w"`` 模式承担，
    bytes 直接 ``"wb"`` 写原始字节——runner 平移口径，不因文本模式编解码
    抛 UnicodeEncodeError、不改变字节）。

    rename 后尽力而为 fsync 父目录（code-review item f19b8ef57ce6）：fsync
    临时文件只保证文件内容持久，目录项改动（rename 本身）须 fsync 父目录
    才在整机断电/内核崩溃后有持久化保证，否则可能出现「写成功但重启后回到
    旧内容」。进程被 kill 的场景 page cache 仍在、无影响；目录 fsync 失败
    不阻断写入（与 chmod 同为尽力而为的附属纪律）。``fsync_parent=False``
    平移自原无父目录刷盘的私有实现口径。
    """
    # 守卫（item 4134035d1dc3）：new_file_mode 仅在 inherit 分支且目标不存在
    # 时生效，缺省 False 路径无条件 chmod 0644——显式传入非缺省值会被静默
    # 忽略、产物放宽。宁可 fail fast 抛 ValueError 把「参数被忽略」显式化，
    # 也不静默吃掉调用方的保守意图。缺省值即 0o644，未传参的既有调用不受
    # 影响；new_file_mode 为 keyword-only，非缺省必来自显式传参。
    if not inherit_existing_mode and new_file_mode != 0o644:
        raise ValueError(
            "new_file_mode 仅在 inherit_existing_mode=True 时生效"
            f"（inherit_existing_mode=False 路径无条件 chmod 0644，"
            f"传入的 new_file_mode={new_file_mode:#o} 会被忽略）"
        )
    path = Path(path)
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    tmp_fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(parent))
    tmp_path = Path(tmp_name)
    try:
        # fdopen 失败路径显式接管（state_machine._atomic_write_text 先例
        # cbb57806fbfd 平移）：with 的 close 只在 fdopen 成功后才生效，
        # fdopen 自身抛错时裸 fd 无人关闭——f 为 None 时兜底 os.close。
        f = None
        try:
            if isinstance(content, (bytes, bytearray)):
                f = os.fdopen(tmp_fd, "wb")
                f.write(content)
            else:
                f = os.fdopen(tmp_fd, "w", encoding="utf-8")
                f.write(content)
            f.flush()
            os.fsync(f.fileno())
        finally:
            if f is not None:
                f.close()
            else:
                try:
                    os.close(tmp_fd)
                except OSError:
                    pass
        if apply_mode:
            try:
                if inherit_existing_mode:
                    # 单次 os.stat，以 FileNotFoundError 区分「不存在→
                    # new_file_mode（默认 0644）」与「其他 OSError→跳过
                    # chmod 留 debug 日志」；先 exists() 再
                    # stat() 的双探测在两步间目标被并发删除时会连带跳过 chmod，
                    # 产物静默保持 0600（item 7b94b65d0f0c）
                    try:
                        mode = os.stat(path).st_mode & 0o777
                    except FileNotFoundError:
                        mode = new_file_mode
                else:
                    mode = 0o644
                os.chmod(tmp_path, mode)
            except OSError as exc:
                _logger.debug("atomic_write_text: best-effort chmod skipped for %s: %s", path, exc)
        # W8 退出码/O_BINARY 族平台化：replace 最后一跳经 pal.atomic_replace
        # （Windows 占用抖动短重试；Linux 后端 os.replace 直通，语义不变）。
        pal.atomic_replace(tmp_path, path)
        if fsync_parent:
            # 尽力而为 fsync 父目录（rename 目录项持久化，item f19b8ef57ce6）；
            # 失败不阻断主流程。W3 起纪律原语上收 pal.fsync_dir（E 组单点）。
            pal.fsync_dir(parent)
    finally:
        # 无条件按路径 unlink（item b5cf8ed27892）：成功路径 replace 后临时名
        # 已释放，先 exists() 再 unlink 的双探测窗口内另一进程 mkstemp 若恰好
        # 复用同名，本方会误删对方在写的临时文件；missing_ok 单次 unlink 收窄
        # 窗口且不依赖 exists() 判定，FileNotFoundError/OSError 均容忍。
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass


def fsync_parent_dir(path: Path) -> None:
    """rename 原子替换后刷父目录项，保证替换结果掉电不回退（尽力而为）。

    临时文件 fsync 只保证文件内容落盘，rename 的目录项变更是否持久化取决于
    父目录是否刷盘——不刷则掉电重启后文件可能整体回退为旧内容（code-review
    item 74e17a6b9d5c）。收口自 admin_store 私有 ``_fsync_parent_dir``
    （item 671399f09114）：admin_store 侧薄委托引用，serving_registry 直用
    公共名。目录 fsync 在个别文件系统上不支持或失败（EINVAL 等），静默
    忽略，此时仍保留进程级崩溃安全保证。

    ``path`` 是**文件**路径：本函数取 ``path.parent`` 刷其父目录（全部调用
    方传 rename 目标文件路径，不支持下传目录路径——传目录会刷到其祖父级，
    持久化保证落空且无报错）。

    W3 起为 pal.fsync_dir 薄委托（O_DIRECTORY 口径统一，E 组单点；调用方
    传文件路径，行为与原 O_RDONLY 形态逐位等价）。
    """
    pal.fsync_dir(path.parent)


# FileLockBusy / FileLockUnavailable 家址上收 core.platform.api（C 组契约面，
# 见头部 import）——W1 收敛期本模块为其原始定义处，W3 转发化后以同名字再
# 导出，既有 ``fs_utils.FileLockBusy`` 引用身份不变（is 同一类对象）。


def flock_exclusive(fileobj, *, nonblocking: bool = False) -> None:
    """对已打开的锁文件做单次 ``LOCK_EX``（nonblocking 时 | ``LOCK_NB``）flock。

    core/ 全部 flock syscall 的单源原语（platform-abstraction C 组转发面，
    零行为变化平移）：需要自持 fd 管理锁生命周期的消费点（持锁横跨多个
    调用、或以 contextmanager 形态 yield 锁内区间）各自保留既有轮询节奏 /
    errno 分类 / 降级策略，syscall 调用收口于此；with_file_lock 是其上的
    标准封装（锁文件布局 ``.<name>.lock`` 一处维护）。fileobj 接受文件对象
    或 fd（fcntl.flock 两种形态均接受）。失败抛 OSError，errno 原样上抛。

    W3 起为 pal.flock_exclusive 薄委托（syscall 家址上收 core.platform.linux）。
    """
    pal.flock_exclusive(fileobj, nonblocking=nonblocking)


def flock_release(fileobj) -> None:
    """``LOCK_UN`` 释放（close 亦隐式释放；失败处理策略归调用方，原样上抛）。

    W3 起为 pal.flock_release 薄委托。
    """
    pal.flock_release(fileobj)


# 锁竞争 errno 闭集与 PAL win32 后端 _LOCK_BUSY_ERRNOS 及 verify_* 同类闭集
# 同口径：Windows msvcrt.locking 锁被占可报 EDEADLOCK(36)，缺位会把锁竞争
# 误判为「文件系统不支持 flock」。
_LOCK_BUSY_ERRNOS = frozenset({
    errno.EACCES,
    errno.EAGAIN,
    errno.EWOULDBLOCK,
    getattr(errno, "EDEADLOCK", 36),
})


def with_file_lock(path: Path, fn, *, nonblocking: bool = False,
                   timeout_s: Optional[float] = None):
    """在 path 同目录的 ``.<name>.lock`` 文件上加 flock 互斥后执行 fn。

    调用方（daemon 主线程 / dashboard server 线程）可能同时写同一存储；
    flock 提供跨进程与跨线程互斥（与 StateMachine.write_all 同范式）。
    MUST NOT 在 fn 内再次加同一把锁（同进程二次 flock 自阻塞）。

    原 evolution 私有 ``_with_lock``，self_review 三处跨模块 import 以共用
    todo.md 锁，提升于此公共归属（item 1a8a9328767b）；evolution 侧以
    ``as _with_lock`` 别名引用，内部调用面与锁文件布局不变。

    可选参数（platform-abstraction W1 前置扩展，默认行为不变）：

    - 默认（无新参）：现行阻塞 ``LOCK_EX`` 语义，完全不变。
    - ``nonblocking=True``：以 ``LOCK_EX | LOCK_NB`` 轮询抢锁而非无限阻塞，
      ``timeout_s``（默认 0 = 仅尝试一次）内每 50ms 重试；仅「锁被占」类
      errno（EAGAIN/EACCES）值得重试，其余（特殊文件系统不支持 flock 等）
      立即抛 ``FileLockUnavailable``；限时未抢到抛 ``FileLockBusy``——两因
      可区分，调用方可分别降级留痕（对齐 verify_scenarios 现行分类）。
      ``timeout_s`` 仅在 nonblocking 下生效。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.parent / f".{path.name}.lock"
    with open(lock_path, "w") as lock_f:
        if nonblocking:
            deadline = time.monotonic() + max(0.0, float(timeout_s or 0.0))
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
                            f"限时 {float(timeout_s or 0.0):g}s 内未抢到锁（他方持锁）"
                        ) from e
                    time.sleep(0.05)
        else:
            flock_exclusive(lock_f)
        try:
            return fn()
        finally:
            flock_release(lock_f)


def git_c_env() -> dict:
    """git 子进程环境：合并 ``os.environ`` 并强制 ``LC_ALL=C``（单点实现）。

    evolution（todo 回写 commit/push 的良性无变更文案判别，item
    9a333cd43cd0）与 deliverables（「路径确定不存在」stderr 文案判别，item
    77767180a566）的 git 文案匹配都依赖 C locale 下的英文输出。两车道此前
    各持一份逐字相同的私有 ``_git_c_env``，任何一侧调整环境口径（如补
    GIT_CONFIG_NOSYSTEM）另一侧易漏，届时两车道判别行为分叉（item
    7ceb4ed0fe0f），收口于此；两车道薄委托引用。合并而非整体替换，保留
    调用方的 PATH 等既有环境。
    """
    env = dict(os.environ)
    env["LC_ALL"] = "C"
    return env
