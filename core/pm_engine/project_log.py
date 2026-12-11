"""project_log.py — PROJECT_LOG.md 追加写共享助手（全库唯一写临界区）。

PROJECT_LOG.md（``<project>/.fenix/PROJECT_LOG.md``）的追加写统一经
``append_project_log_text``：模块级锁把「格式化后的单次 write」收进同一
临界区（code-review item 87e3e1de58ff）。EventBus 巡检线程
（engine._write_blocker_report 的 blocker 报告）与 worker/push 线程
（engine._append_project_log 的 run 收尾日志）可并发追加同一文件，
O_APPEND 只保证写入偏移原子、Linux 对常规文件的大块 write 不保证与其它
write 内容不交错——并发写者会在文件内互相插行（损伤仅限日志观测面）。
进程内线程锁跨进程不可见：task_reflow 回炉留痕可经 CLI 独立进程与
daemon 并发写同一 PROJECT_LOG.md（code-review item f75371b45d6b），
故写盘期间另对追加 fd 持跨进程排他锁（写毕 flush 后释放）——经 PAL
门面单源原语 ``pal.flock_exclusive`` / ``pal.flock_release``（C 组：
linux 后端 flock / win32 后端 msvcrt.locking 各自实现，业务代码零
POSIX 词面，守卫 tests/test_platform_guard.py 零豁免纪律）。全库写点
唯一经本助手，数据文件 fd 即互斥锚点，无需伴生 .lock；文件系统不支持
flock（OSError）时静默降级为仅进程内锁，追加写照常完成。
reporting.generate_daily_report 与 task_reflow.reflow_spec 的留痕写点
（code-review item 2e28eaf7801f / 47073f2c15cb）同经本助手落盘，全库
PROJECT_LOG.md 追加写只走这一个临界区。

依赖纪律：本模块仅依赖 stdlib 与平台基座底层叶子 core.platform（PAL
门面，不导入 pm_engine），engine / reporting / task_reflow 均可安全
导入；MUST NOT 反向导入 pm_engine 其它模块（engine 顶部已 imports
reporting，助手留驻 engine 会令 reporting 反向导入成环）。
"""

import threading
from pathlib import Path

from core.platform import api as pal

_PROJECT_LOG_WRITE_LOCK = threading.Lock()


def append_project_log_text(log_path: Path, text: str) -> None:
    """PROJECT_LOG.md 单次追加写共享助手（全库写点复用，串行化见模块注释）."""
    with _PROJECT_LOG_WRITE_LOCK:
        with open(log_path, "a", encoding="utf-8") as f:
            _locked = False
            try:
                pal.flock_exclusive(f)
                _locked = True
            except OSError:
                pass  # 文件系统不支持 flock：降级为仅进程内串行化
            try:
                f.write(text)
                f.flush()  # 落到内核后再释放跨进程锁，避免他进程插行
            finally:
                if _locked:
                    pal.flock_release(f)
