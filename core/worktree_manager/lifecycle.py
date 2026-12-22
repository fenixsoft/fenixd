"""lifecycle.py — G1 创建/销毁生命周期（refactor-giant-classes D1/D5）。

原为 WorktreeManager 的 10 个方法（含 `__init__`），原样搬移为 mixin。
宿主实例化时按 MRO 命中本 mixin 的 `__init__`，实例属性初始化语义不变。
跨组协作经宿主实例 `self.<method>`（G1 无跨组方法直调）。

D3 patch 缝隙：本组使用 subprocess/time 模块名，经模块顶部导入即可——
mock.patch("core.worktree_manager.subprocess.run") 修改 subprocess 模块对象
自身，全进程共享，patch 依旧生效。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import threading
import time

from pathlib import Path
from typing import Callable, Dict, Optional, Set

from core.worktree_manager.constants import (  # noqa: E402
    STALE_LOCK_IDLE_SECONDS,
)
from core.worktree_manager.artifact_paths import (
    ArtifactPathMatcher,
    normalize_artifact_patterns,
)
from core.worktree_manager.shape import branch_shape_is_verifier


# preservation 共享引用命名空间（evo-impl-worktree-preservation-refs）：
# 快照/分支 tip 锚点统一写主 gitdir 的 refs/preservation/<run_id>，GC 天然
# 可达；生命周期（终态清理/冻结在途豁免）由 stale_sweep 按既有守卫链管理。
_PRESERVATION_REF_PREFIX = "refs/preservation/"


def _preservation_run_id(branch: Optional[str], wt_name: str) -> Optional[str]:
    """impl 分支名 → preservation 引用单段名（run_id）。

    口径（SPEC）：取 ``fenix/`` 前缀之后的剩余段（``<spec>-<ts>`` /
    ``verify-<spec>-<ts>``，天然含 spec 与时间戳、唯一；重扫 update-ref
    幂等覆盖）。分支未知（登记缺失 / detached HEAD 字面 "HEAD"）时回退
    worktree 目录名。候选含 ``/``、``..``、起始 ``.``、``.lock`` 结尾、
    ``@{`` 或引用非法字符（外部注入形态）时返回 None——调用方回退
    「仅日志留档」现状行为，不产畸形引用。
    """
    if branch and branch != "HEAD":
        cand = branch[len("fenix/"):] if branch.startswith("fenix/") else branch
    else:
        cand = wt_name
    if (
        not cand
        or "/" in cand
        or cand.startswith(".")
        or ".." in cand
        or cand.endswith(".lock")
        or "@{" in cand
        or re.search(r"[\s~^:?*\[\]\\]", cand)
    ):
        return None
    return cand


def _rmtree_with_residual_warning(logger, path, label: str) -> None:
    """worktree remove 失败后的 rmtree 兜底 + 残留复核留痕（cleanup/cleanup_orphans 共用）。

    ignore_errors=True 会静默吞掉权限不足/文件占用等删除失败，rmtree 后
    复核残留——目录仍在时追加 WARNING，否则下游存活探测/孤儿清扫继续受骗
    且无日志可查。label 为日志前缀（"Worktree" / "Orphan worktree"），
    与既有各处文案逐字对齐。
    """
    shutil.rmtree(str(path), ignore_errors=True)
    if path.exists():
        logger.warning(
            "worktree_manager",
            f"{label} dir still present after rmtree "
            f"fallback: {path}",
        )


def _wt_repo_common_dir(project_root):
    """项目根所属 git 仓库的 common dir（.git）。

    返回 ``(common_dir, probe_ok)`` 二元组（code-review item ea9db518bb1f，
    三态化）：

    - ``(None, True)``：git 正常应答「非 git 仓库」（rc!=0）——语境无「脏」
      概念，调用方可直接落软链；
    - ``(None, False)``：git 探测本身异常（OSError / TimeoutExpired / rc==0
      却输出空）——无法区分真非仓库与瞬时故障（如 10s 超时），调用方 MUST
      按「无法保证忽略」跳过软链并留痕，防真实 git 仓库中未跟踪软链永久
      弄脏 worktree；
    - 其余返回 ``(common_dir, True)``。

    worktree 软链的 git 不可见性要写仓库级 info/exclude——per-worktree 的
    <gitdir>/info/exclude 不被 git 读取（实测），exclude 规则只有 common dir
    一份。锚定 project_root 而非 worktree 自身：防嵌套仓库语境（测试
    basetemp 落在框架仓库内等）把排除规则误写到宿主仓库。
    """
    try:
        out = subprocess.run(
            ["git", "-C", str(project_root), "rev-parse", "--git-common-dir"],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None, False
    if out.returncode != 0:
        # git 正常应答（退出码确定）：判定非 git 仓库，非瞬时故障
        return None, True
    if not out.stdout.strip():
        # rc==0 却无输出：探测形态异常，不可据此断定非仓库
        return None, False
    p = Path(out.stdout.strip())
    if not p.is_absolute():
        p = Path(project_root) / p
    return p, True


def _path_git_ignored(wt_path, rel: str) -> bool:
    """rel 路径在该 worktree 的 git 判定下是否被忽略（check-ignore 语义：

    退出码 0=忽略、1=未忽略、128=出错；出错按未忽略处理，交由调用方走
    exclude 建立路径并复核）。
    """
    try:
        out = subprocess.run(
            ["git", "-C", str(wt_path), "check-ignore", "-q", rel],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return out.returncode == 0


def worktree_add_with_collision_retry(
    *,
    logger,
    spec_name: str,
    timestamp: int,
    build_command: Callable[[], list],
    on_collision: Callable[[int], tuple],
    log_attempt: Optional[Callable[[], None]] = None,
) -> subprocess.CompletedProcess:
    """执行 ``git worktree add`` 并就地消化同秒撞名（单源循环，两创建入口共用）。

    evo-fix-worktree-name-collision-retry 的撞名重试循环收敛于此（code-review
    item 011be88f54dc）：此前 queries.create_worktree_on_branch 与
    G1LifecycleMixin.create 各持一份同型实现（注释互指「同款/同步」却各自
    维护），重试上限、超时、locale 口径任一侧调整都须双写、漏改即静默漂移。
    现两入口仅注入差异面（命令构造闭包与名字重建闭包），循环语义单源：

    - 命令统一 ``timeout=30`` + ``env={**os.environ, "LC_ALL": "C"}``：git
      gettext 在非 C locale 下会把 "already exists" 翻译成本地化文案，子串
      匹配落空 → 换名重试不触发（本地化 git 下同秒撞名仅降级为不重试）；
      C locale 无翻译目录，输出恒为英文。
    - 退出条件（三者任一）：命令成功（returncode==0）；stderr 不含
      "already exists"（非撞名失败不重试）；换名已至多 2 次（总计至多 3 次
      创建尝试）。
    - 换名时间戳取 ``max(now, old+1)`` 保证新后缀严格大于旧值（事故现场
      胜者已占用原路径）。
    - 每次换名先经 ``on_collision(new_ts)`` 重建调用方名字状态（分支名/
      路径的换法由调用方闭包决定），返回 ``(旧名描述, 新名描述)``，统一
      WARNING 文案 ``Worktree name collision for '<spec>' (attempt n/3):
      <旧> already exists, retrying with <新>``。

    Args:
        logger: 宿主 ``self.logger``（双参 ``warning/info`` 风格）。
        spec_name: spec 名（仅入日志文案）。
        timestamp: 首次创建所用时间戳（调用方 ``int(time.time())`` 的既有
            初值），循环内单调递增推进。
        build_command: ``() -> list``——按调用方当前名字状态构造本条
            ``git worktree add`` argv（重试后经 on_collision 更新）。
        on_collision: ``(new_ts) -> (旧名描述, 新名描述)``——按新时间戳
            重建调用方名字状态并返回换名前后描述（路径或分支名，入日志）。
        log_attempt: 可选 ``() -> None``——每次创建尝试前的附加日志
            （create 的 "Creating worktree: ..." 行）。

    Returns: 末次 ``subprocess.CompletedProcess``；成败分流与失败放弃路径
        （错误日志/摘锁/return None）留在调用方既有后段。
        ``subprocess.TimeoutExpired`` 原样穿出，由调用方既有 except 守卫
        消费。
    """
    create_attempt = 0
    while True:
        create_attempt += 1
        if log_attempt is not None:
            log_attempt()
        result = subprocess.run(
            build_command(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            env={**os.environ, "LC_ALL": "C"},
        )
        if (
            result.returncode == 0
            or "already exists" not in (result.stderr or "")
            or create_attempt >= 3
        ):
            break
        timestamp = max(int(time.time()), timestamp + 1)
        old_desc, new_desc = on_collision(timestamp)
        logger.warning(
            "worktree_manager",
            f"Worktree name collision for '{spec_name}' "
            f"(attempt {create_attempt}/3): {old_desc} already "
            f"exists, retrying with {new_desc}",
        )
    return result


# info/exclude 追加段进程内互斥锁（code-review item d527064eead0）：并发
# create() 供给不同 worktree 的同一 rel 时，无锁读-追加可让两线程各自读到
# 「不含 rel」的旧内容并先后追加，info/exclude 出现重复注释/规则行（规则
# 幂等、对 git 忽略语义无害，纯文件整洁问题）。模块级而非实例级：本函数是
# 模块函数无 self，且 dashboard 侧会另起独立 WorktreeManager 实例，模块级
# 锁才能覆盖同进程全部调用方；临界区仅文件 I/O——两个子进程探测
# （_wt_repo_common_dir / _path_git_ignored）都在调用方于本函数之外执行，
# 无长临界区持锁跑子进程的死锁/放大风险。
_git_exclude_lock = threading.Lock()


def _ensure_git_exclude(common_dir, rel: str) -> bool:
    """把 rel 幂等追加进仓库 common dir 的 info/exclude；失败返回 False。

    info/exclude 是 git 为「仓库特定、无需共享」的忽略规则设计的本地位
    （不入库、不写工作区文件）。软链若不被 git 忽略，会以未跟踪形态永久
    弄脏 worktree——空变更 WIP checkpoint 的幂等跳过契约
    （tests/test_impl_wip_checkpoint 空变更断言）与 merge-back 干净判定都会
    被未跟踪软链击穿（3 例空变更断言失败的实证根因）。
    """
    excl = Path(common_dir) / "info" / "exclude"
    try:
        excl.parent.mkdir(parents=True, exist_ok=True)
        # 复读-判定-追加同持 _git_exclude_lock（code-review item d527064eead0）：
        # check-then-append 原子化，并发供给不再各自基于「不含 rel」的旧快照
        # 重复追加；锁内三次 write 也不会在并发交错中穿插行序。
        with _git_exclude_lock:
            # errors="replace"（code-review item 2febaa463d7f）：info/exclude
            # 被外部工具/人工以非 UTF-8 编码写入时，strict 解码抛
            # UnicodeDecodeError（ValueError 族，不在下方 except OSError 捕获
            # 面内），异常穿到 _provision_worktree_deps 的兜底 except Exception
            # 后归因成笼统的「worktree static 软链供给跳过」，真实根因（exclude
            # 文件编码不合法）被掩埋，与 docstring「失败返回 False」的降级契约
            # 不符。replace 后解码不再抛出（忽略规则行只做 strip 相等比对，
            # 替换字符不影响判定），与同仓库 git 采集点显式 errors="replace"
            # 的编码容错口径一致。
            existing = (
                excl.read_text(encoding="utf-8", errors="replace")
                if excl.exists()
                else ""
            )
            if any(line.strip() == rel for line in existing.splitlines()):
                return True
            with excl.open("a", encoding="utf-8") as f:
                if existing and not existing.endswith("\n"):
                    f.write("\n")
                f.write(
                    "# fenix worktree provisioning: v2 dev-server static root"
                    " (provisioned, do not track)\n"
                    f"{rel}\n"
                )
        return True
    except OSError:
        return False


class G1LifecycleMixin:
    """G1 创建/销毁生命周期（design D1 表 A G1）。"""
    def __init__(
        self,
        base_dir: Path,
        project_root: Path,
        logger,
        process_scanner=None,
        implement_branch_prefix: Optional[str] = None,
        state_reader=None,
        mergeback_wip_overlap_policy=None,
        merge_precheck_bypass=False,
        build_artifact_paths=None,
        has_build_artifacts=None,
        branch_gc_enabled=True,
        branch_gc_retention_days=7,
    ):
        self.base_dir = Path(base_dir)
        self.project_root = Path(project_root)
        # logger=None 兜底（add-cancelled-spec-resume-action BUG-01）：dashboard
        # 侧独立进程以 logger=None 构造（admin_actions.py unfreeze/resume 两处），
        # 而各组 mixin（如 queries.create_worktree_on_branch）无条件调
        # self.logger → AttributeError。对齐 state_machine.py:502 的 _NullLogger
        # 先例（延迟导入避免模块级循环依赖，stale_sweep 同款）。
        if logger is None:
            from core.state_machine import _NullLogger
            logger = _NullLogger()
        self.logger = logger
        self._active_worktrees: Set[str] = set()
        self._wt_branches: Dict[str, str] = {}  # wt_path -> branch name
        self._spec_locks: Set[str] = set()  # SPECs currently being worked on
        # 锁 owner 归属（fix-worktree-lock-release-degrade-gate D1）：锁键
        # ``<spec>:<agent_type>`` → 持锁 run_id（create(owner_run_id=…) 记录；
        # 无 run 上下文的登记路径（locks._register_spec_locks 重建、repair 车道
        # 直写 _spec_locks）无条目，owner 语义 = None）。与 _spec_locks 并行的
        # 归属映射而非改结构（design D1「新增 dict 或改结构均可」取前者）：既有
        # 成员判定/迭代/快照读点零改动，写侧摘锁点同步 pop 本表。释放 API
        # （release_spec_lock owner_run_id=…）与 acquire 陈锁清扫按本表核对
        # 持锁主归属；owner 未知（无条目）时清扫退回锁龄判据（保守不清扫）。
        self._spec_lock_owners: Dict[str, Optional[str]] = {}
        # 分支创建端口径前缀（fix-recovery-branch-anchor D2）：
        # 分支创建端硬编码 `fenix/`（同 mixin create() 内 _names 闭包的分支名
        # 拼装；code-review item ded13afb19bb：拆包后失效行号引用改方法级定位），
        # 此参数用于 `find_branches_by_spec` 枚举前缀——取配置值与创建端口径的并集，
        # 确保非 fenix 配置下仍命中 fenix 创建的分支（若配置值为 fenix，
        # 只枚举一次，无重复扫描）。
        self._implement_branch_prefix = implement_branch_prefix or "fenix"
        # STATE 读取器（fix-recovery-branch-anchor D6 分支在飞引用保护）：
        # 注入 `() -> Dict[spec_name, entry]`；缺省 None 时按 project_root
        # 就地解析 `.fenix/STATE.md`（StateParser 无循环依赖）。读取失败
        # MUST 保守处理（不清分支），不阻塞 boot 路径。
        self._state_reader = state_reader
        # 锁龄登记（双派发穿透原地修 2026-09-06）：key -> 拿锁时刻。run 流文件由
        # attempt 子进程启动后才创建，而锁在 create() 内即持有（worktree add + seed +
        # node_modules 供给实测可达十几秒）——重派 spec 按名 glob 必命中上一轮残留
        # 旧流，「无进程」时新旧流皆无法区分 create 构建中与孤儿死锁，陈锁判定按
        # 锁龄豁免构建窗口、不以流文件缺失为前提（见 _lock_young）。
        self._lock_since: Dict[str, float] = {}
        # 供给中标记（code-review item bdba415bb5a7）：create 持锁期间的
        # node_modules 冷供给可达 NPM_PROVISION_TIMEOUT=900s（verify_contract
        # 侧 npm ci 上限，超时/失败还有清理+重装兜底轮），远超锁龄豁免阈值
        # STALE_LOCK_IDLE_SECONDS=120s——供给窗口内无 attempt 子进程、无新鲜
        # run 流，锁龄一旦超 120s 即被 refresh_locks / has_active_worktree 按
        # 陈锁摘除并放行后续派发，重开同 spec 双派发窗口。键为
        # ``<spec>:<agent_type>``（与 _lock_since 同键形态），仅覆盖
        # _provision_worktree_deps 调用本身（create 两出口 try/finally 进出，
        # 见 _provision_window_exit），供给结束/失败即退回原锁龄口径，不存在
        # 永久豁免。
        self._provision_in_progress: Set[str] = set()
        # 锁治理（D4）：进程表扫描函数，默认 pgrep 实现；测试可注入替身。
        # 签名 (spec_name) -> bool，表示进程表中是否存在指向该 spec worktree 的进程。
        # （家族限定扫描会附带 prefixes= 关键字，替身不支持时按 TypeError 退回
        # spec 粒度——见 locks._spec_process_alive，code-review item 216784713669。）
        self._process_scanner = process_scanner or self._pgrep_spec_process
        # 键为裸 spec 名（spec 粒度扫描）或 (spec, prefixes) 二元组（家族限定扫描）
        self._proc_scan_cache: Dict[str, tuple] = {}  # spec/(spec,prefixes) -> (expires_at, alive)
        # 恢复重派遗产（add-recovery-legacy-check D1）：死亡 run 的 worktree 与分支
        # 注册为 spec 的遗产，保留至「后继 run 成功 merge」或「宽限期超时」二者先到。
        # 内存态，不持久化（与锁同策略，daemon 重启后遗产按孤儿清扫兜底）。覆盖式
        # 更新：同一 spec 多次死亡只留最新一份（D5 避免遗产链膨胀）。
        # 结构：{spec_name: {"path": str, "branch": str, "registered_at": float,
        #                     "dirty": bool, "worktree_name": str}}
        self._legacy: Dict[str, dict] = {}
        # worktree 继承（fast-track 打回重派复用）：本轮 run 已认领的复用 worktree
        # （take 时从 _legacy 摘出，防 sweeper 宽限期误回收在用目录）。prompt 构建
        # 据此注入「继承说明」。结构：{spec_name: {"path": str, "branch": str}}
        self._active_reuse: Dict[str, dict] = {}
        # 主树 merge-clean guard 串行锁（fix-autostash-orphans）：stash→merge→pop
        # 是必须原子完成的段——并发 worker 若各自独立 stash/pop，会与共享的 stash
        # 栈发生 LIFO 错配（A 恢复出 B 刚 stash 的内容）。
        self._main_tree_lock = threading.Lock()
        # spec 锁原子化（fix-restart-dual-dispatch S2）：create 的 check-then-add
        # 必须原子完成——2026-09-03 事故中两个并发 create 都通过了入口检查，同秒
        # 同名分支 fatal 后失败路径 discard 掉了胜出者刚 add 的同一把锁，第二梯队
        # 换名重试成功 → 两个 claude 并行跑同一 spec。
        self._spec_lock_th = threading.Lock()
        # 最近一次 guard 段内 stash pop 冲突自愈丢弃的文件清单（dispatch 层读走
        # 做 admin 告警后失效）；guard 进入时清空。
        self.last_stash_pop_conflicts: list = []
        # 最近一次 pop 冲突自愈后 stash 条目去向（fix-mergeback-stashpop-silent-loss
        # D1/D2）：{"kept": bool, "sha": str}——kept=False 表示已被自动 drop（sha
        # 可 gc 前找回），kept=True 表示条目保留。dispatch 层读走并入告警文本。
        self.last_stash_entry_fate: dict = {"kept": True, "sha": ""}
        # 本轮 WIP 重叠闸门 D3b 已对齐 HEAD 的产物清单（code-review item
        # 106be2cef569）：__init__ 显式初始化（与上两项同批次），使
        # merge_back_from_branch 的 spec 目录在飞卫检查早退路径读取本属性
        # 不依赖 _wip_overlap_gate 已执行；_wip_overlap_gate 体内只做重置。
        self._wip_gate_aligned_artifacts: list = []
        # merge-back 前 WIP 重叠闸门策略（evo-merge-back-wip-overlap-gate D1；
        # add-pipeline-throughput-governance D2 缺省处置改为升级拦截）：
        # 缺省 None → escalate（交集非空即拦截，不发起 merge、人工升级告警、
        # spec 保持可重试）；显式 "auto" = 保留自动收纳（stash→merge→恢复，pop
        # 冲突保留条目）；显式 "block" 并入升级出口。Fenix Harness 从
        # worktree.mergeback_wip_overlap_policy 解析注入；解析细节与变更依据见
        # mergeback._wip_gate_policy。
        self._mergeback_wip_overlap_policy = mergeback_wip_overlap_policy
        # merge 前置预检逃生门（add-pipeline-throughput-governance 2.3）：
        # true 时跳过 WIP 重叠预检直接 merge（紧急推送用，冲突按既有失败路径
        # 处理）。Fenix Harness 从 worktree.merge_precheck_bypass（兼容顶层键）注入。
        self._merge_precheck_bypass = merge_precheck_bypass

        # 构建产物路径判定器（evo-merge-back-wip-artifact-scope D4 /
        # fix-artifact-paths-hardcoded-default D1）：产物判定从全局常量改为实例
        # 状态。配置值经 normalize_artifact_patterns 规范化（非法项丢弃并 WARNING）；
        # 缺省 None / 全非法 → 空列表构造，判定恒假（未裁决的保守侧，**无任何内置
        # 默认路径**）。has_build_artifacts 三态注入（None=未裁决 / False=已声明无
        # 产物 / True=按路径判定），False 时判定器短路恒假。判定器是构造期必需
        # 属性——MUST NOT 用 getattr 兜底，缺失应暴露而非静默降级。
        self._artifacts = ArtifactPathMatcher(
            normalize_artifact_patterns(build_artifact_paths),
            has_build_artifacts=has_build_artifacts,
        )

        # 已合并分支 GC 配置（add-merged-branch-gc 2.1）：Fenix Harness 启动时经
        # ConfigLoader.get_branch_gc_config 解析注入（enabled 缺省 True /
        # retention_days 缺省 7）。GC 仅在 daemon 启动清扫路径执行一次，
        # 构造期注入与「每轮启动取当时配置」语义天然对齐（30s 热更新对
        # 启动一次性动作无意义）。enabled=False 时 GC 环节整体跳过且无日志。
        self._branch_gc_enabled = bool(branch_gc_enabled)
        # retention_days 非法值（非 int / bool / < 1）在此兜底回退 7：
        # 构造端（Fenix Harness / 测试）直传不经 ConfigLoader 归一时仍不放大脏值。
        self._branch_gc_retention_days = (
            branch_gc_retention_days
            if isinstance(branch_gc_retention_days, int)
            and not isinstance(branch_gc_retention_days, bool)
            and branch_gc_retention_days >= 1
            else 7
        )

    def read_last_stash_entry_fate(self) -> dict:
        """``last_stash_entry_fate`` 的只读快照访问器（code-review item
        715c6a6920ba）。

        dispatch 侧（``rollback._report_stash_pop_conflict``）此前为读取本
        属性直接进入私有锁 ``_main_tree_lock``——锁的获取/释放策略属本类
        内部实现细节，外部触碰在锁语义/命名变化时静默失效。收敛为显式
        访问器：锁内拷贝快照返回，与 guard 段写入及入口 ``_reset_stash_
        state()`` 重置同锁串行（code-review item 82f9406f7516 的无锁读
        窗口防护不变）。调用方 MUST 不持 ``_main_tree_lock`` 调用（现调用
        点位于 merge 结果处理、``merge_back_from_branch`` 返回之后，天然
        满足；本锁非 RLock，重入即死锁）。

        Returns: ``last_stash_entry_fate`` 的浅拷贝（``{"kept": bool,
        "sha": str}``）。
        """
        with self._main_tree_lock:
            return dict(self.last_stash_entry_fate)

    def create(self, spec_name: str, agent_type: str = "implementer",
               owner_run_id: Optional[str] = None) -> Optional[Path]:
        """
        Create a git worktree for an Agent run.

        Args:
            spec_name: The SPEC name (e.g., "add-user-login")
            agent_type: "implementer" or "verifier"
            owner_run_id: 持锁 run 归属（fix-worktree-lock-release-degrade-gate
                D1）：非 None 时登记进 _spec_lock_owners，供终态释放的 owner
                校验与 acquire 陈锁清扫的存活核对消费；缺省 None 维持现状
                （无 run 上下文的调用方零改动）。

        Returns: Path to the worktree, or None on failure.
        """
        # 登记入口 slug 白名单告警（code-review item 9dbda3430d01，不硬拒绝）：
        # 与 locks._register_spec_locks（进程表重建路径）同词表口径——锁键解析
        # 端（_lock_spec_name / _lock_family_prefix / cleanup finally 的 split）
        # 按首个冒号切分，spec 名含 [A-Za-z0-9._-] 外字符（典型 ``:``）时整名
        # 与截断名失配。本主登记路径原先直写 _spec_locks 不经该方法、无任何
        # 留痕，补 WARNING 使两路可观测性一致；登记行为保持原样不拒绝。
        if not re.fullmatch(r"[A-Za-z0-9._-]+", spec_name):
            self.logger.warning(
                "worktree_manager",
                f"Spec name '{spec_name}' contains characters outside the "
                "slug whitelist [A-Za-z0-9._-]; lock keys are parsed as "
                "'<spec>:<agent_type>' splitting at the FIRST ':', so gate "
                "matching and stale-lock release may miss this spec's locks "
                "(code-review item 9dbda3430d01)",
            )
        # Prevent duplicate worktrees for the same SPEC+agent_type
        # （fix-restart-dual-dispatch S2：check-then-add 原子化，见 __init__ 注释）
        lock_key = f"{spec_name}:{agent_type}"
        with self._spec_lock_th:
            if lock_key in self._spec_locks:
                # 陈锁存活清扫（fix-worktree-lock-release-degrade-gate D3）：
                # 早退前核对持锁 run 存活性——确认死亡（末行死亡判据 / 记录缺失
                # 且锁龄超 early give-up cap / owner 未知但锁龄超 cap）则清扫
                # 放行本次 acquire；判据不确定（记录在飞且末行非死亡判据行、
                # 锁龄未知或年轻）维持既有早退（宁可慢清扫不可错杀活锁）。
                # 判定与摘除同处持锁临界区（check-then-add 原子段内完成，并发
                # create 无缝隙可插）；_stale_lock_owner_dead 只做判定不做摘除
                # （_spec_lock_th 非重入，摘除由本调用方在锁内直做）。
                dead, sweep_reason = self._stale_lock_owner_dead(lock_key)
                if dead:
                    self.logger.warning(
                        "worktree_manager",
                        f"Stale lock swept for {lock_key}: {sweep_reason} "
                        f"— reacquiring (fix-worktree-lock-release-degrade-gate)",
                    )
                    self._spec_locks.discard(lock_key)
                    self._lock_since.pop(lock_key, None)
                    self._spec_lock_owners.pop(lock_key, None)
                else:
                    owner = self._spec_lock_owners.get(lock_key)
                    self.logger.warning(
                        "worktree_manager",
                        f"Worktree already active for {lock_key}"
                        + (f" (owner={owner})" if owner else ""),
                    )
                    return None
            self._spec_locks.add(lock_key)
            self._lock_since[lock_key] = time.time()
            self._spec_lock_owners[lock_key] = owner_run_id

        # try 覆盖锁释放前的全部步骤（code-review item 545846c6e8cd）：reuse
        # 认领段与 base_dir.mkdir 原先位于 try 之外，权限不足等 OSError 会让
        # 异常携带着入口已持有的 spec 锁穿出 create()，陈锁清扫超时前该
        # spec+agent_type 无法再派发。失败路径与下方既有 except 一致：
        # discard 锁并 return None。
        try:
            # worktree 继承（fast-track 打回重派 / fix-provider-transient-backoff D3：
            # transient 终态保留的全 agent_type 遗产）：优先认领上一轮保留的复用遗产，
            # 在同一目录同一分支上继续（继承已提交成果与未提交现场），不再从零新建。
            # code-fix 车道（evo-code-fix-api-timeout-salvage 2.2）：api_timeout
            # salvage 后的 recovery legacy（reuse=True）由同链下一批 create 经本
            # 既有认领通路继承 salvaged 分支；认领不可用 fail-open 全新建树。
            if agent_type in ("fast-track", "implementer", "planner-plan", "planner-judge", "verifier", "code-fix"):
                # 传发起方 agent_type 供家族校验（code-review item 7f66c46fffef）：
                # verify 族遗产仅 verifier 可认领、非 verify 族遗产不被 verifier
                # 认领，不匹配在 _take_reusable_worktree 内跳过认领走全新建树。
                reuse = self._take_reusable_worktree(spec_name, agent_type)
                if reuse is not None:
                    wt_path, branch = reuse
                    self._active_worktrees.add(str(wt_path))
                    self._wt_branches[str(wt_path)] = branch
                    self.logger.info(
                        "worktree_manager",
                        f"Reusing inherited worktree for '{spec_name}': "
                        f"{wt_path} (branch {branch})",
                    )
                    # 认领出口同样供给构建环境（code-review item 1e3f877e379b）：
                    # 仅分支模式经 create_worktree_on_branch 全新 checkout（queries
                    # 层明示「仅登记活动集与分支映射，不 seed」），新目录必无
                    # node_modules——与下方全新建树出口共用同一段幂等供给。
                    # 供给窗口豁免（code-review item bdba415bb5a7，同下方全新
                    # 建树出口）：冷供给可达 900s、超锁龄豁免阈值 120s，先挂
                    # _provision_in_progress 标记防并发陈锁判定摘锁。add 持
                    # _spec_lock_th（code-review item 0e60422dac12，纪律同
                    # _provision_window_exit 的持锁 discard）：has_active_worktree
                    # 的供给豁免快照在锁内迭代本集合，无锁 add 可在其迭代窗口
                    # 抛 "Set changed size during iteration" 穿出派发闸门判定链。
                    with self._spec_lock_th:
                        self._provision_in_progress.add(lock_key)
                    try:
                        self._provision_worktree_deps(wt_path)
                    finally:
                        self._provision_window_exit(lock_key)
                    return wt_path
                # 无可复用遗产 → 清除上一轮的认领痕迹（prompt 注入以实际为准）。
                # 仅清不再指向活动集成员的残留（code-review item 097d73d377dd）：
                # _active_reuse 以 spec 为键、无 agent_type 维度，同 spec 他
                # agent_type 并发 create 刚认领成功的记录（path 仍在
                # _active_worktrees，其 run 在飞）不得在此抹掉——否则后续
                # get_reuse_record 读到 None，prompt 继承说明注入丢失。收工路径
                # （cleanup / keep_for_reuse）已把 path 摘出活动集，残留痕迹照旧清除。
                # get→判定→pop 收进 _spec_lock_th 临界区 + pop 前对象同一性复核
                # （code-review item 323c14e8b7d7，口径同 consume_legacy
                # 3fb0fad83332 / keep_for_reuse b249589d2069 + 5e3896872cf6）：
                # 写侧（mark_reused / _take_reusable_worktree）对 _active_reuse
                # 的覆盖写不取 _spec_lock_th，本锁对写侧无互斥力——get 到旧记录
                # 后、pop 时刻写侧可已按键覆盖写入 path 在活动集的新记录，按 key
                # pop 会误删该新记录（get_reuse_record 随后返回 None，prompt
                # 继承说明注入丢失）。pop 前复核在册条目仍是判定时所读对象，
                # 仅同对象才 pop；覆盖写均为新 dict 整体替换（无原地改写），
                # 同一性判别可靠。锁内只做字典/集合读判定与写（threading.Lock
                # 非重入；本段处于 create 入口锁临界区之外，无嵌套取锁）。
                with self._spec_lock_th:
                    stale_rec = self._active_reuse.get(spec_name)
                    if (
                        stale_rec is not None
                        and str(stale_rec.get("path") or "")
                        not in self._active_worktrees
                        and self._active_reuse.get(spec_name) is stale_rec
                    ):
                        self._active_reuse.pop(spec_name, None)

            # Determine branch name — include timestamp to avoid collisions on re-verification
            # （evo-fix-worktree-name-collision-retry：跨 agent_type 同秒 create 会按
            # int(time.time()) 撞出同名分支与路径，后到者 add -b 报 already exists。
            # 在单次 create 调用内以单调递增时间戳同步重建分支名与路径就地重试
            # （换名至多 2 次、总计至多 3 次创建尝试），免去 runner 层 attempt
            # sleep 5 秒 + 重拉供给链的兜底消耗；末段保持纯数字时间戳，queries 层
            # rsplit+isdigit 解析契约不变。）
            timestamp = int(time.time())
            if agent_type == "verifier":
                prefix = "verify"
            else:
                prefix = "impl"

            def _names(ts: int):
                """按时间戳重建分支名与 worktree 目录名（撞名时同名双换）。"""
                if agent_type == "verifier":
                    return f"fenix/{prefix}-{spec_name}-{ts}", f"{prefix}-{spec_name}-{ts}"
                return f"fenix/{spec_name}-{ts}", f"{prefix}-{spec_name}-{ts}"

            branch, wt_name = _names(timestamp)
            wt_path = self.base_dir / wt_name

            self.base_dir.mkdir(parents=True, exist_ok=True)

            # 撞名重试循环单源（lifecycle.worktree_add_with_collision_retry，
            # 与 queries.create_worktree_on_branch 共用同一份实现，重试上限/
            # 时间戳换名/LC_ALL=C 口径只此一处）：非撞名失败不重试、换名至多
            # 2 次（总计至多 3 次创建尝试），耗尽仍失败沿用下方现状放弃路径
            # （discard 锁、return None），runner 层 attempt 循环兜底不变；
            # 重试全程持有创建锁（锁在入口获取、失败退出才释放），对调用方透明。

            def _log_attempt() -> None:
                self.logger.info(
                    "worktree_manager",
                    f"Creating worktree: {wt_path} on branch {branch}",
                )

            def _add_command() -> list:
                return [
                    "git",
                    "-C",
                    str(self.project_root),
                    "worktree",
                    "add",
                    "-b",
                    branch,
                    str(wt_path),
                    "HEAD",
                ]

            def _rename(new_ts: int) -> tuple:
                nonlocal timestamp, branch, wt_name, wt_path
                old_branch = branch
                timestamp = new_ts
                branch, wt_name = _names(timestamp)
                wt_path = self.base_dir / wt_name
                return old_branch, branch

            result = worktree_add_with_collision_retry(
                logger=self.logger,
                spec_name=spec_name,
                timestamp=timestamp,
                build_command=_add_command,
                on_collision=_rename,
                log_attempt=_log_attempt,
            )

            if result.returncode != 0:
                self.logger.error(
                    "worktree_manager",
                    f"Failed to create worktree: {result.stderr}",
                )
                with self._spec_lock_th:
                    self._spec_locks.discard(lock_key)
                    self._lock_since.pop(lock_key, None)
                    self._spec_lock_owners.pop(lock_key, None)
                    # 摘锁后失效进程扫描缓存（code-review item
                    # aca4a922721d，与 release_spec_lock / cleanup finally
                    # 同纪律）：摘锁前最近一次判活若已缓存 alive=True，缓存
                    # 窗口内派发闸门会读到陈旧存活结论而跳过派发（方向保守
                    # 仅延后，非双派发）。
                    self._invalidate_proc_scan_cache(spec_name)
                return None

            self._active_worktrees.add(str(wt_path))
            self._wt_branches[str(wt_path)] = branch

            # Seed SPEC files for implementer and fast-track worktrees
            if agent_type in ("implementer", "fast-track"):
                self._seed_spec(spec_name, wt_path)

            # 供给窗口豁免（code-review item bdba415bb5a7，同上方认领出口）：
            # 标记覆盖 _provision_worktree_deps 调用全程，finally 摘标记并按
            # 锁在册与否刷新锁龄，豁免不越过供给窗口存续。add 持 _spec_lock_th
            # （code-review item 0e60422dac12，同上方认领出口持锁口径）：
            # has_active_worktree 供给豁免快照锁内迭代本集合，无锁 add 可抛
            # "Set changed size during iteration" 中断派发闸门判定。
            with self._spec_lock_th:
                self._provision_in_progress.add(lock_key)
            try:
                self._provision_worktree_deps(wt_path)
            finally:
                self._provision_window_exit(lock_key)

            self.logger.info("worktree_manager", f"Worktree created: {wt_path}")
            return wt_path

        except subprocess.TimeoutExpired:
            self.logger.error("worktree_manager", "Worktree creation timed out")
            with self._spec_lock_th:
                self._spec_locks.discard(lock_key)
                self._lock_since.pop(lock_key, None)
                self._spec_lock_owners.pop(lock_key, None)
                # 同上失效纪律（code-review item aca4a922721d）。
                self._invalidate_proc_scan_cache(spec_name)
            return None
        except Exception as e:
            self.logger.error("worktree_manager", f"Worktree creation error: {e}")
            with self._spec_lock_th:
                self._spec_locks.discard(lock_key)
                self._lock_since.pop(lock_key, None)
                self._spec_lock_owners.pop(lock_key, None)
                # 同上失效纪律（code-review item aca4a922721d）。
                self._invalidate_proc_scan_cache(spec_name)
            return None

    def _provision_worktree_deps(self, wt_path: Path) -> None:
        """worktree 构建环境供给（deps_mode 双模式，best-effort 不阻塞派发）。

        git 不携带 node_modules，实现者每轮手工安装是既有摩擦源（fast-track
        复盘）。create() 的两条建树出口共用（全新 checkout / reuse 认领，含
        legacy_registry._take_reusable_worktree 的仅分支模式重建，code-review
        item 1e3f877e379b）：供给按 deps_mode 幂等，旧目录已带依赖时无副作用；
        失败仅 WARNING 降级，不阻塞派发。
        """
        # core/dashboard/static 软链供给（fix-v2-devserver-fallback-attribution
        # 1.2）：消除 v2 dev-server 的主树静态根回退形态本身。独立兜底 try：
        # 软链任何意外失败都不阻塞 node_modules 供给与派发。
        try:
            self._provision_worktree_static_root(wt_path)
        except Exception as e:
            self.logger.warning(
                "worktree_manager", f"worktree static 软链供给跳过: {e}"
            )
        try:
            from core.verify_contract import (
                load_verify_contract,
                provision_worktree_node_modules,
                read_config_deps_mode,
                resolve_deps_mode,
            )

            # logger 透传（code-review item 166b904b6d99）：契约解析异常/
            # 顶层非映射时 _load_verify_contract_with_raw 仅在 logger 为真
            # 才 WARNING，缺省 None 即静默拿 None、供给无声跳过；与
            # dist_conflicts.run_dist_build 的传参口径对齐。
            contract = load_verify_contract(self.project_root, self.logger)
            sub_dirs = sorted({(s.cwd or ".") for s in contract.prepare}) if contract else []
            if sub_dirs:
                provision_worktree_node_modules(
                    wt_path,
                    self.project_root,
                    sub_dirs,
                    mode=resolve_deps_mode(contract, read_config_deps_mode(self.project_root)),
                    logger=self.logger,
                )
        except Exception as e:
            self.logger.warning("worktree_manager", f"worktree node_modules 供给跳过: {e}")

    def _provision_window_exit(self, lock_key: str) -> None:
        """供给窗口收尾（code-review item bdba415bb5a7）：摘标记 + 刷新锁龄。

        create() 两条建树出口的 ``_provision_worktree_deps`` 调用以
        try/finally 进入本方法（供给窗口豁免的统一定界）：无论供给成功/
        失败都摘 ``_provision_in_progress`` 标记，豁免不越过供给窗口存续。
        锁仍在册时刷新 ``_lock_since``：供给结束后到 attempt 子进程与 run
        流建立之间还有一小段交接窗口（长供给已耗尽原锁龄的 120s 年轻豁免），
        刷新让 ``_lock_young`` 的年轻豁免接管该窗口，此后陈锁判定回到原
        口径；锁已不在册（create 失败路径 discard）则不写——不为已释放的
        锁复活锁龄记录。全程持 ``_spec_lock_th``（与 _lock_young /
        _release_spec_locks 读写同纪律；调用点在 create 主体、未持该锁，
        非重入无死锁）。
        """
        with self._spec_lock_th:
            self._provision_in_progress.discard(lock_key)
            if lock_key in self._spec_locks:
                self._lock_since[lock_key] = time.time()

    def _provision_worktree_static_root(self, wt_path: Path) -> None:
        """worktree 补 core/dashboard/static 软链（fix-v2-devserver-fallback-
        attribution 1.2，create 两出口共用——经 _provision_worktree_deps）。

        git 不携带构建产物目录：非框架目标项目（仓库无 core/dashboard）的
        worktree 天然缺 core/dashboard/static，v2 dev-server 启动即落主树静态
        根回退形态（argv 失去 worktree 归属线索，清扫判不可归因）。对框架侧
        静态根建软链——推导与 v2_dev_server.start() 回退分支同源（框架仓库
        根 = ``Path(__file__).parent.parent.parent``，本文件深踞
        core/worktree_manager/ 一层，比 core/v2_dev_server.py 多一层 parent），
        链接后 start() 走 worktree 路径、不再回退。幂等：目标
        已存在（跟踪产物或历史软链）跳过——框架目标项目 worktree 自带跟踪的
        static 目录，本供给零开销。

        git 不可见性闸门（回归修复）：软链对 git 是未跟踪文件，直接落盘会
        永久弄脏 worktree——空变更 WIP checkpoint 的幂等跳过契约与 merge-back
        干净判定都会被未跟踪软链击穿（tests/test_impl_wip_checkpoint 3 例空
        变更断言失败的实证根因）。故软链前确保路径被 git 忽略：已忽略（仓库
        自带 ignore 规则）直接链接；否则幂等追加进仓库 common dir 的
        info/exclude（不入库、不写工作区文件）并用 check-ignore 复核；无法
        保证忽略时**跳过软链**静默降级（仅 git 正常应答的确定非 git 仓库语境
        无「脏」概念，直接链接；git 探测异常按「无法保证忽略」同样跳过——
        code-review item ea9db518bb1f，防瞬时 rev-parse 失败令软链在真实
        git 仓库中绕过忽略闸门弄脏 worktree）。软链/闸门任何失败仅 WARNING，
        不阻塞 create 派发：回退形态
        仍有 argv 归因标记（1.1）与清扫记账（2.1）兜底。
        """
        wt_static = Path(wt_path) / "core" / "dashboard" / "static"
        if wt_static.is_dir() or wt_static.is_symlink():
            return  # 已有（跟踪产物/历史软链）：幂等跳过（is_dir 对指向目录
            # 的软链为真，先判软链覆盖悬空链形态）
        framework_static = (
            Path(__file__).absolute().parent.parent.parent
            / "core" / "dashboard" / "static"
        )
        if not framework_static.is_dir():
            return  # 框架侧无静态根（非常规布局）：无从链接，静默跳过
        rel = "core/dashboard/static"
        common_dir, probe_ok = _wt_repo_common_dir(self.project_root)
        if not probe_ok:
            # git 探测异常（item ea9db518bb1f）：rev-parse 瞬时失败（超时/
            # OSError/输出空）与「确定非 git 仓库」不可区分，不能据
            # 「探测失败≈非仓库」绕过忽略闸门直接落软链——按无法保证忽略
            # 跳过软链降级，防真实 git 仓库中未跟踪软链永久弄脏 worktree
            # （击穿空变更 WIP checkpoint 幂等与 merge-back 干净判定）。
            self.logger.warning(
                "worktree_manager",
                f"worktree static root provisioning skipped: {rel} git "
                f"探测异常（无法确认忽略闸门状态），按无法保证 git 不可见"
                f"跳过软链防 worktree 变脏；dev-server 走主树静态根回退"
                f"形态（argv 归因标记兜底）: {wt_static}",
            )
            return
        if common_dir is not None and not _path_git_ignored(wt_path, rel):
            # 仓库语境且路径尚未被忽略：先写 info/exclude 建立忽略并复核，
            # 通过才落软链；建不成（只读/异常/仓库否定规则反杀）→ 跳过软链
            # 降级，防未跟踪软链永久弄脏 worktree。
            if not _ensure_git_exclude(common_dir, rel) or not _path_git_ignored(
                wt_path, rel
            ):
                self.logger.warning(
                    "worktree_manager",
                    f"worktree static root provisioning skipped: {rel} 无法"
                    f"安全对 git 不可见（exclude 不可写或被仓库规则反杀），"
                    f"跳过软链防 worktree 变脏；dev-server 走主树静态根回退"
                    f"形态（argv 归因标记兜底）: {wt_static}",
                )
                return
        try:
            wt_static.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(framework_static, wt_static)
        except OSError as e:
            if wt_static.is_symlink():
                return  # EEXIST 竞态（并发 provision 已落地）：按已存在处理
            self.logger.warning(
                "worktree_manager",
                f"worktree static root symlink failed ({e}); dev-server 将走"
                f"主树静态根回退形态（argv 归因标记兜底）: {wt_static}",
            )
            return
        self.logger.info(
            "worktree_manager",
            f"worktree static root linked: {wt_static} -> {framework_static}",
        )

    def has_active_lock(self, spec_name: str, agent_type: str = "implementer") -> bool:
        """查询该 spec+agent_type 是否有活跃的 worktree 锁（fix-restart-dual-dispatch）。

        供 dispatch 派发前与 agent_runner attempt 重试前判定「是否已有另一 run
        在跑」——锁活跃即并行风险，调用方应放弃派发/重试，而不是换名再造一个
        worktree 形成并行 run（2026-09-03 双派发事故的第二梯队成因）。
        """
        return f"{spec_name}:{agent_type}" in self._spec_locks

    def release_spec_lock(self, spec_name: str, agent_type: str = "implementer",
                          owner_run_id: Optional[str] = None) -> bool:
        """释放该 spec+agent_type 的在册 spec 锁（code-fix defer 车道专用原语）。

        fix-codefix-wipgate-defer D3：defer 收尾保留 worktree 目录/分支与
        ``_active_worktrees`` 在册（sweeper 扫孤儿跳过在册目录、重试收尾
        ``cleanup`` 语义不变），仅摘锁——``create()`` 对同键命中即返回 None、
        批 worker 对 None 走 halt 终止链，不放锁则 defer 后下一批建树必败、
        整条车道在主树脏期间死锁。``wip_gate_blocked`` 标志与闸门策略零改动。

        owner_run_id（fix-worktree-lock-release-degrade-gate D1）：传非 None
        时做 owner 一致校验——在册锁的归属与本参一致才摘除，不一致 no-op +
        DEBUG 留痕（杜绝误放他人锁：陈锁清扫窗口内同键已被后继 run 重新取得
        时，原 run 迟到的终态释放不得把新锁摘掉）；不传（None）维持既有幂等
        语义（不校验归属，defer 车道既有 caller 零改动）。

        摘锁成功后失效该 spec 的进程扫描缓存（code-review item f1224c0cefe2，
        与 cleanup finally 同纪律），防释放后缓存窗口内派发闸门读到陈旧存活
        结论（裸 spec 键 + verify/impl/repair 三族元组键）。

        Returns: 是否确有在册锁被释放（无锁时 False，幂等安全）。
        """
        lock_key = f"{spec_name}:{agent_type}"
        with self._spec_lock_th:
            if lock_key not in self._spec_locks:
                return False
            if owner_run_id is not None:
                owner = self._spec_lock_owners.get(lock_key)
                if owner != owner_run_id:
                    self.logger.debug(
                        "worktree_manager",
                        f"release_spec_lock({lock_key}) skipped: owner "
                        f"mismatch (lock owner={owner!r}, releaser="
                        f"{owner_run_id!r}) — no-op",
                    )
                    return False
            released = True
            self._spec_locks.discard(lock_key)
            self._lock_since.pop(lock_key, None)
            self._spec_lock_owners.pop(lock_key, None)
            # 摘锁后失效进程扫描缓存（code-review item f1224c0cefe2）：与
            # cleanup finally 的失效纪律（47b98315d174「防读到陈旧存活结果」）
            # 同款——释放前最近一次判活写入的 alive=True 会在
            # PROCESS_SCAN_CACHE_SECONDS 缓存窗口内残留，期间派发闸门读到陈旧
            # 存活结论而跳过派发（spec 短暂停顿，方向保守非双派发）。按被摘键
            # 失效裸 spec 键与 verify/impl/repair 三族元组键，使释放后的下一
            # 次判定必然重新真实扫描；四连 pop 收敛单源
            # _invalidate_proc_scan_cache（code-review item 09f001b0131d，与
            # cleanup finally、legacy_registry keep_for_reuse 出口同实现，
            # 消除三处口径漂移）。注：repair_lane.py 的直摘点
            # （_claim_repair_site 登记 / Thread 启动失败回滚 / worker
            # finally）绕过本方法直写 _spec_locks、同无缓存失效，属独立面，
            # 本条目不改。
            self._invalidate_proc_scan_cache(spec_name)
        return released

    def _seed_spec(self, spec_name: str, wt_path: Path):
        """Seed SPEC source files into a new worktree.

        If spec/changes/<spec>/ exists in the main worktree but not in the
        new worktree (the branch HEAD doesn't contain it), copy the directory
        into the worktree and commit it to the isolated branch.

        Failures are logged but never block — the implementer falls back to
        the main repository path.
        """
        try:
            main_spec_dir = self.project_root / "spec" / "changes" / spec_name
            wt_spec_dir = wt_path / "spec" / "changes" / spec_name

            if not main_spec_dir.is_dir():
                return
            if wt_spec_dir.is_dir():
                return

            self.logger.info(
                "worktree_manager",
                f"Seeding SPEC '{spec_name}' into worktree",
            )

            # Copy the entire SPEC directory
            wt_spec_dir.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(str(main_spec_dir), str(wt_spec_dir))

            # Git add + commit in the worktree
            # add 范围收窄到实际 seed 的目录（code-review item 987ac0ef5810）：
            # 契约是只把 spec/changes/<spec>/ seed 进 worktree（上方 copytree
            # 仅复制该 spec 子目录），旧写法 add spec/changes/ 作用于整个
            # spec/changes/——worktree 创建到 seed 执行之间的窗口内该目录下
            # 出现其他未跟踪内容（外部工具/人工写入等异常窗口）会被连带
            # commit 进隔离分支并随 merge-back 带回主树。:(literal) 钉死
            # 字面量，spec 名含 */?/[ 等 glob 元字符时防 pathspec 通配展开
            # （与 file_exists_on_branch / _backup_untracked_spec_files 的
            # :(literal) 口径对齐）。
            result = subprocess.run(
                [
                    "git",
                    "-C",
                    str(wt_path),
                    "add",
                    "--",
                    f":(literal)spec/changes/{spec_name}",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            if result.returncode != 0:
                self.logger.warning(
                    "worktree_manager",
                    f"git add failed during seeding: {result.stderr}",
                )
                return

            result = subprocess.run(
                [
                    "git",
                    "-C",
                    str(wt_path),
                    "commit",
                    "-m",
                    f"[fenix] spec: {spec_name}",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            if result.returncode != 0:
                self.logger.warning(
                    "worktree_manager",
                    f"git commit failed during seeding: {result.stderr}",
                )
                return

            self.logger.info(
                "worktree_manager",
                f"SPEC '{spec_name}' seeded and committed in worktree",
            )
        except Exception as e:
            self.logger.warning(
                "worktree_manager",
                f"SPEC seeding failed (non-fatal): {e}",
            )

    def ensure_spec_committed(self, spec_name: str) -> bool:
        """派发 implementer 前把 spec 目录提交进主树（fix-merge-back-deadlock 根因修复）。

        spec 目录（spec/changes/<spec>/）若在主树 untracked，而 worktree 分支里
        _seed_spec 已 commit 一份同名路径，merge-back 时 git 会拒绝「untracked working
        tree files would be overwritten by merge」。在派发前把 spec 提交进主树使其被跟踪，
        分支从新 HEAD 建即可直接包含 spec（_seed_spec 跳过），merge 变为干净三方合并。

        Returns: True 表示已提交或本已无改动（干净）；False 表示提交失败。

        pathspec 防线（code-review item 98a4d23daa7c）：下方三处 git 调用的
        rel 统一钉 ``:(literal)``（与 _seed_spec 的 add、merge-back 各采集点
        同口径）——git 默认对裸 pathspec 按 fnmatch 展开 ``*?[`` 等通配符，
        spec 名含元字符时 status 会把兄弟目录的改动计入、add/commit 以同一
        错误 pathspec 甚至把兄弟 spec 的改动连带提交进主树，或无匹配致
        非零退出令本方法返回 False（主树 spec 目录仍 untracked，merge-back
        仍会撞「untracked would be overwritten」）。
        """
        rel = f"spec/changes/{spec_name}"
        literal_rel = f":(literal){rel}"
        try:
            status = subprocess.run(
                ["git", "-C", str(self.project_root), "status", "--porcelain", "--", literal_rel],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            if status.returncode != 0:
                return False
            if not status.stdout.strip():
                return True  # 本已 tracked + clean，无需提交

            add = subprocess.run(
                ["git", "-C", str(self.project_root), "add", "--", literal_rel],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            if add.returncode != 0:
                # 留痕口径对齐下方 commit 失败分支（code-review item fe67f0001bd2）
                self.logger.warning(
                    "worktree_manager",
                    f"SPEC add failed: {rel}: {add.stderr.strip() or add.stdout.strip()}",
                )
                return False

            # 路径作用域守卫（code-review item a83addc7fe6d）：裸 commit 会把 index
            # 里其它 staged 条目（用户手工暂存 / 自愈残留）连带入库。本场景 rel
            # 未被 rm --cached 移出 index（无 pathspec 解析失配问题），故改用
            # commit --only -- <rel> 限定提交集（与 _untrack_ignored_local_changes
            # / _purge_ignored_brought_in 的子集校验守卫同目的、实现更简）。
            commit = subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.project_root),
                    "commit",
                    "--only",
                    "-m",
                    f"[fenix] spec: {spec_name}",
                    "--",
                    literal_rel,
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            if commit.returncode != 0:
                self.logger.warning(
                    "worktree_manager",
                    f"SPEC commit failed: {commit.stderr.strip() or commit.stdout.strip()}",
                )
                return False
            self.logger.info("worktree_manager", f"Committed SPEC '{spec_name}' into main tree")
            return True
        except (subprocess.TimeoutExpired, OSError, ValueError) as e:
            self.logger.warning(
                "worktree_manager",
                f"SPEC commit aborted for '{spec_name}': {e}",
            )
            return False

    # [fenix-ignore:880e75c5874f] 条目过时：docstring 现行文案已写明 implementer 失败走 register_legacy 遗产保留不删分支，仅非实现者失败路径才 branch -D
    def cleanup(self, wt_path: Path, success: bool = True):
        """
        Clean up a worktree after an Agent run.

        Args:
            wt_path: Path to the worktree to clean up
            success: If True, retain the branch. If False, an implementer
                branch is NOT deleted: it is registered as legacy via
                register_legacy, keeping the worktree and branch for
                successor runs to consume; only non-implementer (e.g.
                verifier) failures delete the branch too (`branch -D`)
        """
        wt_str = str(wt_path)
        if wt_str not in self._active_worktrees:
            # d178acca8fe4：此处提前返回不经过 finally 摘锁段——若该 worktree
            # 的 spec 锁仍在 _spec_locks（登记表被 cleanup_orphans 清空后迟到的
            # cleanup、或调用方传入错误路径），锁由 refresh_locks 按陈锁空闲
            # 兜底回收（STALE_LOCK_IDLE_SECONDS，约 120s），期间 has_active_worktree
            # 持续 True、该 spec 派发短暂停顿（方向保守，不会双派发）。不在此处
            # 反推 spec 摘锁：spec 级锁可能属于同 spec 其他活跃 worktree，误摘
            # 会开双派发窗口。
            self.logger.warning(
                "worktree_manager",
                f"Unknown worktree: {wt_path} — 不在活动登记表，跳过收尾"
                f"（strays 清杀与快照留档一并跳过）；其 spec 锁若仍在册将由"
                f"陈锁清扫（约 120s）兜底回收，期间该 spec 派发可能短暂停顿",
            )
            return

        # ── 恢复重派遗产（add-recovery-legacy-check D1）─────────────────────────
        # 失败的 implementer worktree 不直接销毁，而是注册为「遗产」保留：死亡 run 的
        # 半成品可被后继重派的 run 收编（design D4）。verifier / 成功路径照常清理。
        # 判定依据分支名形状（verify- 开头 spec 名消歧，shape.py 单源）：实现
        # 族分支 `fenix/<spec>-<ts>`，verifier 分支 `fenix/verify-<spec>-<ts>`。
        # 裸前缀 startswith("fenix/verify-") 会把 verify- 开头 spec 名的实现
        # 分支（fenix/verify-dsh-plugins-live-<ts>）误判为 verifier 形状——
        # 失败路径遗产登记被跳过、分支被 -D（admin-global-1791999865 同型）。
        branch = self._wt_branches.get(wt_str)
        # 入口快照（code-review item 3413cfc5b6e3）：try 内两路收尾（遗产/常规）
        # 都已先 pop 分支表，finally 再 get(wt_str) 常规路径恒为 None，故 finally
        # 的键解析须用此处捕获的入口值。
        wt_branch_at_entry = branch
        # 入口时刻快照（code-review item 1d1b4be9de25）：finally 摘锁以
        # _lock_since 晚于该时刻即跳过为界，收尾期间并发的同 spec 新锁
        # （另一 agent_type）不被误删
        cleanup_entry_ts = time.time()
        is_implementer = bool(branch) and (
            branch_shape_is_verifier(branch, wt_path.name) is not True
        )

        try:
            self.logger.info(
                "worktree_manager",
                f"Cleaning up worktree: {wt_path} (success={success})",
            )

            if (not success) and is_implementer:
                # 死亡 implementer run：保留 worktree 与分支为遗产，仅释放锁 + 移出活动集。
                # 物理目录留给后继 run 只读参考，由 sweeper（宽限期超时）或 merge 成功
                # （consume_legacy）回收。注册发生在删除之前，避免指向已删路径。
                # 收工清扫（code-review item 54d372035862）：与常规路径及 keep_for_reuse
                # 口径对齐——目录保留，进程也不留。否则上一轮 dev-server 残留占着旧端口，
                # 后继 run create() 认领继承目录后可被存活探测误判为本轮实例已就绪。
                self._kill_worktree_strays(wt_path.name)
                # spec 解析以目录名为首选锚（admin-global-1791999865）：目录名
                # 前缀（impl-/verify-）按 agent_type 定、与 spec 名无关，对
                # verify- 开头 spec 名无歧义；_spec_from_branch 会把实现分支
                # fenix/verify-<spec>-<ts> 按验证语义剥前缀回推出错 spec。
                spec = self._spec_from_worktree_name(wt_path.name) or (
                    self._spec_from_branch(branch or "")
                )
                if spec:
                    self.register_legacy(spec, wt_path, branch)
                else:
                    # 登记不成立留痕（code-review item e0a4e5c15072）：spec 不可
                    # 解析时 register_legacy 无法登记遗产，目录失去清扫豁免、将被
                    # cleanup_stale_worktrees 按孤儿回收（对齐
                    # _maybe_register_legacy_for_stale_lock 的跳过留痕口径）。
                    self.logger.warning(
                        "worktree_manager",
                        f"Failed-worktree legacy registration skipped: spec "
                        f"unresolvable from branch '{branch}' (wt={wt_path}) — "
                        f"no sweep exemption, directory is subject to "
                        f"cleanup_stale_worktrees reclaim",
                    )
                self._active_worktrees.discard(wt_str)
                self._wt_branches.pop(wt_str, None)
                return

            # Get branch name BEFORE removing worktree
            branch = None
            if not success:
                try:
                    br = subprocess.run(
                        ["git", "-C", str(wt_path), "rev-parse", "--abbrev-ref", "HEAD"],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=10,
                    )
                    if br.returncode == 0:
                        branch = br.stdout.strip()
                    else:
                        # 解析失败留痕（code-review item c11ad5bb37e1）：branch
                        # 保持 None 会使下方 branch -D 整段跳过，失败分支静默
                        # 残留且无日志可查，与本方法 worktree remove / rmtree /
                        # branch -D 失败必记 WARNING 的口径对齐。
                        self.logger.warning(
                            "worktree_manager",
                            f"Branch name resolve failed for {wt_path} "
                            f"(rc={br.returncode}): {(br.stderr or '').strip()} — "
                            f"failure-path branch delete will be skipped",
                        )
                except Exception as e:
                    self.logger.warning(
                        "worktree_manager",
                        f"Branch name resolve error for {wt_path}: {e} — "
                        f"failure-path branch delete will be skipped",
                    )

            # 收工清扫：agent 已退出，先杀掉其残留测试子进程（dev-server 孤儿），
            # 否则目录删除后它们成为 cwd 失效的永生孤儿（曾致存活检测永久受骗）
            self._kill_worktree_strays(wt_path.name)

            # 硬删前置留档（fix-preserve-chain-first-round-gap D2）：删除前对
            # dirty worktree 做快照引用——不再只挂在 `git worktree remove`
            # 失败的 rmtree 兜底分支（排水强杀 --force 通常成功，旧路径
            # 系统性触发不了留档）；--force 成功路径同样留档。
            # 快照失败降级 WARNING，不阻断删除。
            self._snapshot_dirty_worktree(wt_path, self._wt_branches.get(wt_str))

            # Build command without empty strings
            cmd = [
                "git",
                "-C",
                str(self.project_root),
                "worktree",
                "remove",
                str(wt_path),
            ]
            if not success:
                cmd.append("--force")

            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )

            if result.returncode != 0:
                self.logger.warning(
                    "worktree_manager",
                    f"Worktree remove warning: {result.stderr}",
                )
                # If git worktree remove fails, try manual directory removal
                # 快照已在上方完成（Task 3.3 幂等保证），rmtree 前不再重复留档。
                if wt_path.exists():
                    # rmtree 兜底 + 残留复核留痕（code-review item 765918a1c98c，
                    # 与 cleanup_orphans 两处兜底分支收敛到同一模块级辅助）
                    _rmtree_with_residual_warning(self.logger, wt_path, "Worktree")
                    # Also prune the worktree reference
                    subprocess.run(
                        ["git", "-C", str(self.project_root), "worktree", "prune"],
                        capture_output=True,
                        timeout=10,
                    )

            # On failure, delete the branch we captured earlier
            # （code-review item 70ee0e162d66）branch -D 返回码须检查：失败时
            # stderr 已被 capture_output 吞掉，若仍记成功日志会掩盖残留死分支、
            # 误导排障，与 worktree remove 失败有 WARNING 的口径对齐。
            if not success and branch and branch != "HEAD":
                # 分支在飞引用保护（code-review item d35168265657，对齐
                # legacy_registry._physically_reclaim_legacy 与 stale_sweep 的
                # 删分支前口径）：失败分支被 STATE 在飞/冻结保持引用时保留分支
                # 仅回收 worktree，解冻后续做/恢复不降级为从零重做。
                kept, reason = self._branch_protected_by_state(branch)
                if kept:
                    self.logger.warning(
                        "worktree_manager",
                        f"分支在飞引用保护：保留分支 '{branch}'（{reason}）— "
                        f"worktree 已清理，分支留待恢复/后继 run 收编",
                    )
                else:
                    del_res = subprocess.run(
                        ["git", "-C", str(self.project_root), "branch", "-D", branch],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=10,
                    )
                    if del_res.returncode == 0:
                        self.logger.info("worktree_manager", f"Deleted branch: {branch}")
                    else:
                        self.logger.warning(
                            "worktree_manager",
                            f"Branch delete failed for {branch}: "
                            f"{(del_res.stderr or '').strip()}",
                        )

            self._active_worktrees.discard(wt_str)
            self._wt_branches.pop(wt_str, None)

        except Exception as e:
            self.logger.error("worktree_manager", f"Cleanup error: {e}")
        finally:
            # Release the spec lock
            # 键解析（code-review item 62e4613d6390）：用该 worktree 的分支反推
            # spec 后按 `<spec>:` 前缀精确匹配释放（与 keep_for_reuse
            # / legacy_registry 对齐）。旧子串包含匹配在 spec 名互为子串
            # （fix-auth 与 fix-auth2）时会把他 spec 的锁一并释放——在飞 run
            # 失去锁保护后派发器可对同一 spec 派第二个并行 run（双派发事故形态）。
            # 分支表缺失（daemon 重启重建表）时回落 worktree 目录名解析；两路
            # 皆不可解析则不释放（宁可靠 refresh_locks 的陈锁清扫兜底，不误放
            # 他人锁）。
            # 摘锁收敛单源 _release_spec_locks_core（code-review item
            # bcefe9329d97）：本 finally 原持有一份同口径内联摘锁副本（spec
            # 前缀精确匹配 + family 二族过滤 + 缺 _lock_since 保守跳过
            # 98ad40e18a38 + not_after 入口时刻守卫 1d1b4be9de25/279dac9d45dc
            # + 摘除同步清 owners），核心纪律维度与单源完全重叠、每轮摘锁
            # 纪律演进都须双写——收敛为调用单源，后续摘锁纪律演进只改单源
            # 一处。wt_own_lock 与 spec 反推守卫（载体形状维度，单源不感知）
            # 留在调用方前置判定；不可摘时传空不调用（返回空集等价），下方
            # 失效/清理循环零迭代，行为与旧内联版一致。to_remove 计算与摘除
            # 的持锁原子性由单源内部临界区保证（code-review item
            # 318f41dcf125 / 776cffc0a278），本 finally 不再外层持锁——
            # _spec_lock_th 非重入，外层持锁直调单源即自死锁。
            # 持锁只封得住计算中途插入的子窗口——封不住进入临界区之前已
            # 完成的并发新 create（code-review item 1d1b4be9de25：收尾期间
            # 派发器对同一 spec 换 agent_type 发起新 create，如 verifier
            # 收尾时 implementer 重派，键不同故加锁成功）。该窗口由单源的
            # not_after=cleanup_entry_ts 入口时刻守卫兜住：晚于入口登记的
            # 并发新锁不误删（同键新锁不可能存在——本锁仍持有时 create 同键
            # 命中即返回 None），否则新 run 在 create 到子进程可被进程表
            # 扫到之间的构建窗口内失去锁保护，重开双派发事故（2026-09-03）
            # 窗口。
            # spec 解析以目录名为首选锚（admin-global-1791999865，同上方
            # 失败路径口径）：_spec_from_branch 对 verify- 开头 spec 名的
            # 实现分支剥错前缀，wt_spec 对不上锁键段 → 过滤恒空、锁永不
            # 释放（与形状误判叠加的第二重泄漏机制）。
            wt_spec = self._spec_from_worktree_name(wt_path.name) or (
                self._spec_from_branch(wt_branch_at_entry or "")
            )
            # agent_type 维度限定（code-review item 79268616af63）：锁键为
            # "<spec>:<agent_type>"，仅按 spec 名过滤会把该 spec 名下全部
            # agent_type 的既有锁一并摘除——entry_ts 守卫只挡「cleanup 开始
            # 之后」新登记的锁，挡不住对方 run 在入口之前已 create 持有的键
            # （如 verifier 收尾时 implementer 已重派持锁），活 run 在构建
            # 窗口内失去锁保护（重开 2026-09-03 双派发事故同型窗口）。故按
            # 被清 worktree 自身形状反推键类型：verifier 形状（分支
            # fenix/verify-<spec>-<ts>，分支表缺失回落 verify- 目录前缀）
            # 只摘 :verifier；非 verifier 形状不摘 :verifier。分支名只编码
            # verify/impl 两族形状，impl 族内具体 agent_type（implementer/
            # fast-track 等）不可辨，同族维持全摘现状。非 impl-/verify-
            # 目录前缀的载体（create_worktree_on_branch 的 repair-/judge-
            # 产物等）自身从不登记锁，其收尾不摘任何键——同 spec 既有锁属
            # 他人，由其自身收尾释放或 refresh_locks 陈锁清扫兜底。
            # 形状判定单源走 shape.py 结构消歧（admin-global-1791999865
            # 根因修复）：裸前缀 startswith("fenix/verify-") 会把 verify-
            # 开头 spec 名的实现分支（fenix/verify-dsh-plugins-live-<ts>）
            # 误判为 verifier 形状，收尾只摘 :verifier 族锁 → 同键
            # :implementer 锁泄漏 → 后续重派 create() 即撞锁 early
            # give-up（Failed to create worktree）→ 同因重派循环 → spec
            # 冻结。
            wt_branch_text = wt_branch_at_entry or ""
            _shape = branch_shape_is_verifier(
                wt_branch_text, wt_path.name, spec_hint=wt_spec,
            )
            if _shape is None:
                wt_is_verifier = wt_path.name.startswith("verify-")
            else:
                wt_is_verifier = _shape
            wt_own_lock = wt_path.name.startswith(("impl-", "verify-"))
            # repair 键排除（code-review item 2aef38a138ae）："non-verifier"
            # 二族过滤按后缀 != "verifier" 判定，repair_lane._claim_repair_site
            # 认领登记的 ``{spec}:repair`` 键同被命中——not_after 入口守卫只
            # 挡晚于 cleanup_entry_ts 登记的新锁，挡不住先于收尾已认领的
            # repair 键；晚到 cleanup（defer 重试收尾等）与在飞 repair 车道
            # 并发时，repair worker 被摘掉互斥锁、重开同 spec 双派发窗口。
            # repair 键的合法释放方是 repair_lane 直摘点（Thread 启动失败
            # 回滚 / worker finally，release_spec_lock 精确键，c0bb09091415），
            # 本 finally 从不持有 repair 键（wt_own_lock 只认 impl-/verify-
            # 载体形状），排除零泄漏。verifier 形状臂（只摘 :verifier）传
            # exclude_repair 为 no-op，统一传以防形状判定漂移。
            to_remove = (
                self._release_spec_locks_core(
                    wt_spec, not_after=cleanup_entry_ts,
                    family_verifier=(
                        "verifier" if wt_is_verifier else "non-verifier"
                    ),
                    exclude_repair=True,
                )
                if wt_spec is not None and wt_own_lock
                else []
            )
            # 进程扫描缓存随之失效（下一次判定须重新扫描，防读到陈旧「存活」
            # 结果）：裸 spec 键 + verify/impl/repair 三族元组键收敛单源
            # _invalidate_proc_scan_cache（code-review item 09f001b0131d，与
            # release_spec_lock、legacy_registry keep_for_reuse 出口同实现，
            # 消除三处口径漂移）。家族限定键一并失效（code-review item
            # 47b98315d174）：_spec_process_alive 按 (spec, prefixes) 二元组为
            # 家族限定扫描单独缓存（refresh_locks 家族过滤判活消费，prefixes
            # 取 _lock_family_prefix 值域 verify/impl/repair），仅清裸 spec 键
            # 会在缓存窗口内残留摘锁前的家族存活判定；repair 族键一并失效——
            # repair 键 _lock_since 已随 _claim_repair_site 认领补写
            # （8e277da0e9a4，防摘锁残留陈旧 repair 存活判定的预埋失效随之
            # 生效），cleanup 家族过滤摘到该键时失效纪律同步覆盖。
            for k in to_remove:
                self._invalidate_proc_scan_cache(self._lock_spec_name(k))
            # worktree 继承：认领痕迹随之清除（防止后续 prompt 误注入继承说明）。
            # 仅清不再指向活动集成员的残留（code-review item 23e1bc091552，
            # 同 create() 的 097d73d377dd 口径）：_active_reuse 以 spec 为键、
            # 无 agent_type 维度，verifier 收尾只摘 :verifier 家族锁，仍按
            # spec 单键 pop 会把同 spec 仍在飞他族 run（如 implementer 重派）
            # 的认领记录一并抹掉——get_reuse_record 随后返回 None，后续
            # relint/重派 prompt 的继承说明注入丢失。记录 path 仍在活动集
            # （其 run 在飞）则保留；指向已清 worktree 自身的残留照旧清除。
            # get→判定→pop 收进 _spec_lock_th 临界区 + pop 前对象同一性复核
            # （code-review item 323c14e8b7d7，同 consume_legacy 3fb0fad83332 /
            # keep_for_reuse 5e3896872cf6 口径）：写侧（mark_reused /
            # _take_reusable_worktree）对 _active_reuse 的覆盖写不取本锁，
            # 持锁对本段同样无互斥力——get 到旧记录后、pop 时刻写侧可已按键
            # 覆盖写入新记录，按 key pop 会误删并发认领刚写入的新复用记录。
            # pop 前复核在册条目仍是判定时所读对象，仅同对象才 pop（覆盖写
            # 均为新 dict 整体替换，同一性判别可靠）。锁内只做字典/集合读
            # 判定与写（threading.Lock 非重入，锁内不调用任何会重复取锁的
            # 方法）。
            k_specs = [self._lock_spec_name(k) for k in to_remove]
            with self._spec_lock_th:
                for k_spec in k_specs:
                    reuse_rec = self._active_reuse.get(k_spec)
                    if (
                        reuse_rec is not None
                        and str(reuse_rec.get("path") or "")
                        not in self._active_worktrees
                        and self._active_reuse.get(k_spec) is reuse_rec
                    ):
                        self._active_reuse.pop(k_spec, None)

    def _write_preservation_ref(self, run_id: str, sha: str) -> tuple:
        """把快照 commit 写入主 gitdir 共享引用 ``refs/preservation/<run_id>``。

        update-ref 天然幂等（重扫覆盖）；经 project_root（主工作区）写——
        preservation 为共享引用命名空间，自任一 worktree 写等价，但主工作区
        不随本次 rmtree 消失，失败语义稳定可升 ERROR 留痕。

        Returns: (ok, stderr_reason)。
        """
        try:
            res = subprocess.run(
                ["git", "-C", str(self.project_root), "update-ref",
                 f"{_PRESERVATION_REF_PREFIX}{run_id}", sha],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
        except (subprocess.TimeoutExpired, OSError) as e:
            return False, str(e)[:200]
        if res.returncode != 0:
            return False, (
                (res.stderr or "").strip()[:200] or f"rc={res.returncode}"
            )
        return True, ""

    def _build_preservation_commit(
        self, wt_path: Path, stash_sha: str, ut_paths: list, message: str,
    ) -> tuple:
        """在 stash 快照之上构建含 untracked 文件的 preservation commit。

        stash create 的树只含已跟踪文件的工作区状态；本方法以临时 index
        （GIT_INDEX_FILE 指向仓库外临时文件，不动真实 index / 引用 / 工作区）
        ``read-tree <stash>`` 后 ``update-index --add`` 补入 untracked 文件
        （-z NUL 分隔，绕开 quotePath 转义与 argv 长度上限），``write-tree``
        + ``commit-tree -p <worktree HEAD>`` 产出快照 commit：untracked 内容
        进树，parent 链住 impl 分支 tip（引用 ``--contains`` 分支 tip 口径
        天然成立，交付链经引用可达）。

        Returns: (commit_sha | None, stderr_reason)。
        """
        try:
            head = subprocess.run(
                ["git", "-C", str(wt_path), "rev-parse", "HEAD"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
        except (subprocess.TimeoutExpired, OSError) as e:
            return None, str(e)[:200]
        parents = []
        if head.returncode == 0 and head.stdout.strip():
            parents = ["-p", head.stdout.strip()]
        try:
            fd, tmp_idx = tempfile.mkstemp(prefix="fenix-preserve-idx-")
            os.close(fd)
        except OSError as e:
            return None, f"temp index create failed: {e}"
        env = os.environ.copy()
        env["GIT_INDEX_FILE"] = tmp_idx
        try:
            steps = [(["git", "-C", str(wt_path), "read-tree", stash_sha], None)]
            if ut_paths:
                steps.append((
                    ["git", "-C", str(wt_path), "update-index", "--add", "-z",
                     "--stdin"],
                    ("\0".join(ut_paths) + "\0").encode("utf-8"),
                ))
            steps.append((["git", "-C", str(wt_path), "write-tree"], None))
            tree = ""
            for argv, stdin in steps:
                res = subprocess.run(
                    argv, input=stdin, capture_output=True, env=env, timeout=30,
                )
                if res.returncode != 0:
                    return None, (
                        res.stderr.decode("utf-8", "replace").strip()[:200]
                        or f"{' '.join(argv[-1:])} failed rc={res.returncode}"
                    )
                if argv[-1] == "write-tree":
                    tree = res.stdout.decode("utf-8", "replace").strip()
            if not tree:
                return None, "write-tree produced empty output"
            commit = subprocess.run(
                ["git", "-C", str(wt_path), "commit-tree", tree, *parents,
                 "-m", message],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
            if commit.returncode != 0 or not commit.stdout.strip():
                return None, (
                    (commit.stderr or "").strip()[:200] or "commit-tree failed"
                )
            return commit.stdout.strip(), ""
        except (subprocess.TimeoutExpired, OSError) as e:
            return None, str(e)[:200]
        finally:
            try:
                os.unlink(tmp_idx)
            except OSError:
                pass

    def _anchor_preservation_ref_to_tip(
        self, wt_path: Path, branch: str | None, run_id: str,
    ) -> tuple:
        """clean worktree：以 impl 分支 tip 写 ``refs/preservation/<run_id>``。

        已提交交付随分支删除同丢（Why 案例），clean 场景的交付链可达性由本
        引用保证。tip 解析顺序：登记分支名 → worktree HEAD（登记缺失兜底）；
        均失败返回空串交回退路径留痕。

        Returns: (tip_sha | "", err_reason)。
        """
        candidates = []
        if branch and branch != "HEAD":
            # refs/heads 显式限定：git DWIM 解析 refs/tags 先于 refs/heads，
            # 裸短名会被同名 tag 遮蔽、锚点指向错误对象（与 branch_exists
            # e15c05dd4ab5 / branch_tip 285f9f841681 同族口径，code-review
            # item 475314adb37b）；HEAD 兜底候选保持原样。
            candidates.append(f"refs/heads/{branch}")
        candidates.append("HEAD")
        tip = ""
        err = ""
        for cand in candidates:
            try:
                res = subprocess.run(
                    ["git", "-C", str(wt_path), "rev-parse", "--verify",
                     "--quiet", cand],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=15,
                )
            except (subprocess.TimeoutExpired, OSError) as e:
                err = str(e)[:200]
                continue
            if res.returncode == 0 and res.stdout.strip():
                tip = res.stdout.strip()
                break
            err = (res.stderr or "").strip()[:200] or f"{cand} unresolvable"
        if not tip:
            return "", err or "branch tip unresolvable"
        ok, ref_err = self._write_preservation_ref(run_id, tip)
        if not ok:
            return "", ref_err
        return tip, ""

    def _snapshot_dirty_worktree(self, wt_path: Path, branch: str | None = None) -> str:
        """cleanup rmtree 前对 worktree 做快照并写入共享引用留档。

        evo-impl-worktree-preservation-refs：快照不再停留于「悬空 commit +
        日志指引」（``git stash create`` 引用式不入栈，历史 8/8 零转正、GC
        窗口后即蒸发），改为写入主 gitdir 共享引用
        ``refs/preservation/<run_id>``（run_id = impl 分支名去 ``fenix/``
        前缀，含 spec+时间戳）——GC 天然可达，恢复指引直接引用名形态。
        两处 MUST 约定：

        - **untracked 纳入快照 commit**：stash create 不含未跟踪文件（历史
          注释已确认，code-review item c61688ecd88a），故 stash create 后以
          临时 index 构树补入 untracked 内容再 commit-tree 产出快照 commit
          （parent 链住分支 tip）；既有路径→blob SHA 日志留档保留为冗余。
        - **clean 分支 tip 锚定**：worktree clean（无可快照内容）时以 impl
          分支 tip 写该引用——已提交交付随分支删除同样丢失，clean 场景的
          「引用就位」前置由此满足。

        update-ref / 构树失败回退现状行为（悬空 stash commit + ``git stash
        store`` 指引日志），并把该指引升 ERROR 级（引用缺失＝交付临 GC
        蒸发，非常规 WARNING 量级）。

        Returns: 快照 commit SHA（引用写入成功时为 preservation commit；
        回退时为 stash commit）或空字符串（跳过/失败）。
        """
        run_id = _preservation_run_id(branch, wt_path.name)
        ut_paths: list = []
        try:
            status = subprocess.run(
                ["git", "-C", str(wt_path), "status", "--porcelain"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
            if status.returncode != 0:
                # 探测失败（超时/锁争用/git 故障）≠ 干净：脏 worktree 上静默
                # 跳过即现场毁灭后取证盲区，按失败降级口径 WARNING 留档。
                self.logger.warning(
                    "worktree_manager",
                    f"Pre-rmtree snapshot skipped for {wt_path}: "
                    f"git status failed rc={status.returncode} "
                    f"{(status.stderr or '').strip() or 'no stderr'} — "
                    f"snapshot not attempted, cleanup proceeds",
                )
                return ""
            if not status.stdout.strip():
                # 干净：无可快照内容，改以 impl 分支 tip 锚定引用（clean 分支
                # tip 锚定）。锚定失败升 ERROR 留痕后按现状返回空串。
                if run_id:
                    anchored, anchor_err = self._anchor_preservation_ref_to_tip(
                        wt_path, branch, run_id,
                    )
                    if anchored:
                        self.logger.info(
                            "worktree_manager",
                            f"Pre-rmtree preservation ref anchored for "
                            f"{wt_path} (branch {branch or '?'}): "
                            f"refs/preservation/{run_id} -> commit {anchored}"
                            f" — recover via: git branch rescue-{run_id} "
                            f"refs/preservation/{run_id}",
                        )
                        return anchored
                    self.logger.error(
                        "worktree_manager",
                        f"Pre-rmtree preservation ref anchor FAILED for "
                        f"{wt_path} (refs/preservation/{run_id}): "
                        f"{anchor_err} — clean worktree, delivery chain "
                        f"loses its ref anchor once the branch is deleted",
                    )
                return ""
            # untracked 留档（code-review item c61688ecd88a）：stash create 不含
            # 未跟踪文件，先把它逐个 hash-object -w 写入对象库并打日志；失败仅
            # WARNING，不阻断 stash create 与删除主流程。快照 commit 由下方
            # preservation 构树正式纳入 untracked 内容，本留档保留为冗余取证。
            # 枚举与冗余留档拆两个 try（code-review item 11bcf8685229）：原单
            # try 把 ls-files 枚举与 hash-object 冗余留档捆在一起，仅留档失败
            # 时 except 仍断言「untracked files are NOT in the snapshot」——但
            # ut_paths 已填充，下方 _build_preservation_commit 会经临时 index
            # update-index --add 把这些内容正式纳入 preservation commit，断言
            # 与快照实况不符，误导事故取证判读（内容实际未丢）。拆分后仅枚举
            # 失败才断言未入快照（此时确实丢失：stash create 本就不含
            # untracked、preservation 构树亦无 ut_paths 可补）；hash-object 仅
            # 服务冗余 blob 留档（c61688ecd88a），失败只降级留档文案、不误报
            # 内容丢失。
            try:
                # ls-files 侧 -z（code-review item a515d30d7e9d）：默认
                # core.quotePath=true 下非 ASCII/特殊字符路径会被 ls-files 输出
                # 成 C 转义引号形，而 --stdin-paths 按原始行取路径、不反转义，
                # hash-object 打不开该字面路径即 fatal、拖垮整批留档。-z 后
                # ls-files 侧拿到字面路径，非 ASCII 未跟踪文件留档不再失效。
                # hash-object 侧无 -z 开关（git 2.54 选项表实测 unknown
                # switch，code-review item 9734ebf6c937），--stdin-paths 只能
                # 按 LF 行读路径，故输入用 LF 分隔；路径含换行的极端形态
                # 不在留档覆盖内。
                others = subprocess.run(
                    ["git", "-C", str(wt_path), "ls-files", "-z", "--others",
                     "--exclude-standard"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=15,
                )
                if others.returncode != 0:
                    raise OSError(
                        (others.stderr or "").strip() or "ls-files failed"
                    )
                # 判空不 strip（code-review item 610982454bb1）：-z 输出以
                # \0 结尾，split 后末元素必为空串，if ln 即可滤掉空记录；
                # strip 会把文件名仅由空白组成的合法 untracked 路径判空丢弃。
                ut_paths = [ln for ln in others.stdout.split("\0") if ln]
            except (subprocess.TimeoutExpired, OSError) as ue:
                self.logger.warning(
                    "worktree_manager",
                    f"Pre-rmtree untracked enumeration failed for {wt_path}: "
                    f"{ue} — untracked files are NOT in the snapshot",
                )
            if ut_paths:
                try:
                    hashed = subprocess.run(
                        ["git", "-C", str(wt_path), "hash-object", "-w",
                         "--stdin-paths"],
                        input="\n".join(ut_paths) + "\n",
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=30,
                    )
                    if hashed.returncode != 0:
                        raise OSError(
                            (hashed.stderr or "").strip() or "hash-object failed"
                        )
                    ut_shas = hashed.stdout.split()
                    if len(ut_shas) != len(ut_paths):
                        raise OSError(
                            f"hash-object wrote {len(ut_shas)} blobs for "
                            f"{len(ut_paths)} untracked paths"
                        )
                    pairs = [
                        f"{p} -> {s}" for p, s in zip(ut_paths, ut_shas)
                    ]
                    shown = "; ".join(pairs[:20])
                    if len(pairs) > 20:
                        shown += f"; (+{len(pairs) - 20} more)"
                    self.logger.warning(
                        "worktree_manager",
                        f"Pre-rmtree untracked files archived for {wt_path} "
                        f"({len(pairs)} files, recover via git cat-file -p "
                        f"<sha>): {shown}",
                    )
                except (subprocess.TimeoutExpired, OSError) as ue:
                    self.logger.warning(
                        "worktree_manager",
                        f"Pre-rmtree untracked log archive failed for "
                        f"{wt_path}: {ue} — redundant blob log archive is "
                        f"missing only; the {len(ut_paths)} enumerated files "
                        f"still enter the preservation snapshot commit",
                    )
            snap = subprocess.run(
                [
                    "git",
                    "-C",
                    str(wt_path),
                    "stash",
                    "create",
                    f"fenix: pre-rmtree snapshot {branch or wt_path.name}",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            if snap.returncode != 0:
                # stash create 真实失败（.git 锁争用、对象库故障等，非
                # untracked-only 的空产出形态，code-review item
                # 94159461d431）：tracked 未提交改动仍在工作区，单次重试
                # （行为保守），成功即回到正常 stash 快照口径、不进降级分
                # 支。重试不以 ut_paths 非空为前提（code-review item
                # 7e05c7314807）：ut_paths 为空只代表无 untracked 文件，
                # tracked-only 脏 worktree 同样会 stash 失败，原门使该形态
                # 无重试、直接坠入下方 skip 分支。
                snap = subprocess.run(
                    [
                        "git",
                        "-C",
                        str(wt_path),
                        "stash",
                        "create",
                        f"fenix: pre-rmtree snapshot {branch or wt_path.name}",
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                )
            if snap.returncode != 0 or not snap.stdout.strip():
                if not ut_paths:
                    # ut_paths 为空 ≠ 无 tracked 改动（tracked-only 脏
                    # worktree 的常态即如此）：先 status 复核，确认无任何改动
                    # 才可走 skip 口径（code-review item 7e05c7314807）。复核
                    # 仍有改动（或复核本身失败）时 stash 失败形态恰恰可达本
                    # 分支——直接 skip 会让 preservation 引用不落、branch -D
                    # 后已提交交付进入 GC 可回收态，故降级走 HEAD 基准构树
                    # 出口（sha 为空 → 下方 pres_base=HEAD）保住分支 tip 锚
                    # 点，日志如实声明改动未入快照。
                    recheck = subprocess.run(
                        ["git", "-C", str(wt_path), "status", "--porcelain"],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=15,
                    )
                    if recheck.returncode == 0 and not recheck.stdout.strip():
                        self.logger.warning(
                            "worktree_manager",
                            f"Pre-rmtree snapshot skipped for {wt_path}: "
                            f"{snap.stderr.strip() or 'empty stash create output'}"
                            f" — status recheck confirms no changes",
                        )
                        return ""
                    recheck_detail = (
                        "still shows changes" if recheck.returncode == 0
                        else f"recheck failed rc={recheck.returncode}"
                    )
                    self.logger.warning(
                        "worktree_manager",
                        f"Pre-rmtree stash create produced no snapshot for "
                        f"{wt_path} (rc={snap.returncode}, "
                        f"{(snap.stderr or '').strip()[:150] or 'no stderr'}"
                        f"); status recheck {recheck_detail} — pending "
                        "changes are NOT in the snapshot; preservation "
                        "commit will cover HEAD tree only (no untracked "
                        "files enumerated)",
                    )
                elif snap.returncode == 0:
                    # 空产出（untracked-only WIP：实现者最常见形态，stash
                    # create 对纯 untracked 视为「无改动可保存」）：降级
                    # WARNING，preservation 构树改以 HEAD 树为基准（untracked
                    # 内容照常进快照 commit）。tracked 侧本就无改动，HEAD 基
                    # 准即完整现场。
                    self.logger.warning(
                        "worktree_manager",
                        f"Pre-rmtree stash create produced no commit for "
                        f"{wt_path} "
                        f"({(snap.stderr or '').strip()[:150] or 'no tracked changes'}"
                        "); preserving untracked files on HEAD tree",
                    )
                else:
                    # 重试仍真实失败：降级构树前显式声明 tracked 改动未入
                    # 快照——本形态 preservation 只含 HEAD 树 + untracked
                    # 内容（冗余 blob 留档亦仅覆盖 untracked），后续引用
                    # 写入即便成功也不含 tracked WIP，取证者不得按「快照
                    # 覆盖完整现场」判读。
                    self.logger.warning(
                        "worktree_manager",
                        f"Pre-rmtree stash create FAILED for {wt_path} "
                        f"(rc={snap.returncode}, "
                        f"{(snap.stderr or '').strip()[:150] or 'no stderr'}"
                        "); tracked uncommitted changes are NOT in the "
                        "snapshot — preservation commit will cover HEAD "
                        "tree + untracked files only",
                    )
            sha = snap.stdout.strip()
            # preservation 引用写入（SPEC 1.1）：stash 快照（或 HEAD——
            # untracked-only 形态 / stash create 真实失败降级形态）之上构树
            # 补入 untracked 内容、parent 链住分支 tip，
            # 写入共享引用后 GC 可达；任一步失败回退现状行为（悬空 commit +
            # stash store 指引）并升 ERROR——引用缺失＝交付临 GC 蒸发。
            preserved = ""
            pres_base = sha or "HEAD"
            if run_id:
                pres_sha, pres_err = self._build_preservation_commit(
                    wt_path, pres_base, ut_paths,
                    f"fenix: pre-rmtree preservation snapshot {run_id}",
                )
                if pres_sha:
                    ok, ref_err = self._write_preservation_ref(run_id, pres_sha)
                    if ok:
                        preserved = pres_sha
                    else:
                        # sha 为空（untracked-only，stash 无产出）时「git stash
                        # store 」是无产出的无效指引（code-review item
                        # 8ba49f94cdab，与下方回退出口同做空值分支）：此时唯一
                        # 可营救对象是已构树成功的 preservation commit 本身
                        # （悬空待 GC），指引复用成功出口的 rescue 分支机制改指
                        # 该 commit，不输出字面复用下方 hint 文案——本分支
                        # pres_sha 必非空，「no snapshot commit produced」与其
                        # 同句的「snapshot commit {pres_sha} is UNREFERENCED」
                        # 自相矛盾。
                        hint = (
                            f"recover via: git stash store {sha}" if sha
                            else f"recover via: git branch "
                            f"rescue-{run_id} {pres_sha}"
                        )
                        self.logger.error(
                            "worktree_manager",
                            f"Pre-rmtree preservation ref write FAILED for "
                            f"{wt_path} (refs/preservation/{run_id}): "
                            f"{ref_err} — snapshot commit {pres_sha} is "
                            f"UNREFERENCED and GC-prunable; {hint}",
                        )
                else:
                    # sha 为空（untracked-only 构树也失败）时复用下方回退出口
                    # 的 hint 条件构造（code-review item 8ba49f94cdab）：空 sha
                    # 下「git stash store 」退化为无效命令、误导取证恢复。
                    hint = (
                        f"recover via: git stash store {sha}" if sha
                        else "no snapshot commit produced, contents lost on cleanup"
                    )
                    self.logger.error(
                        "worktree_manager",
                        f"Pre-rmtree preservation commit build FAILED for "
                        f"{wt_path}: {pres_err} — snapshot commit "
                        f"{sha or '<none>'} is UNREFERENCED and GC-prunable; "
                        f"{hint}",
                    )
            if preserved:
                self.logger.warning(
                    "worktree_manager",
                    f"Pre-rmtree snapshot saved for {wt_path} "
                    f"(branch {branch or '?'}): commit {preserved} -> "
                    f"refs/preservation/{run_id} — recover via: git branch "
                    f"rescue-{run_id} refs/preservation/{run_id}",
                )
                return preserved
            if run_id:
                # 引用写入链失败：现状行为（悬空 commit + stash store 指引）
                # 升 ERROR 留痕，交由人工在 GC 窗口内转正；stash 无产出
                # （untracked-only 构树也失败）时明示快照未落任何对象。
                hint = (
                    f"recover via: git stash store {sha}" if sha
                    else "no snapshot commit produced, contents lost on cleanup"
                )
                self.logger.error(
                    "worktree_manager",
                    f"Pre-rmtree snapshot saved for {wt_path} "
                    f"(branch {branch or '?'}): commit {sha or '<none>'} — "
                    f"UNREFERENCED, GC-prunable; {hint}",
                )
            else:
                # 分支/目录名不可用（run_id 缺失）：无引用可写，现状 WARNING
                # 指引留档；stash 无产出（两次 stash create 均失败，空 sha）
                # 时「git stash store 」为无 commit 参数的无效命令、误导取证
                # 恢复，同上方回退出口做空值分支、明示快照未落任何对象
                # （code-review item 8ba49f94cdab 同款口径）。
                hint = (
                    f"recover via: git stash store {sha}" if sha
                    else "no snapshot commit produced, contents lost on cleanup"
                )
                self.logger.warning(
                    "worktree_manager",
                    f"Pre-rmtree snapshot saved for {wt_path} "
                    f"(branch {branch or '?'}): commit {sha or '<none>'} — "
                    f"{hint}",
                )
            return sha
        except (subprocess.TimeoutExpired, OSError, ValueError) as e:
            self.logger.warning(
                "worktree_manager",
                f"Pre-rmtree snapshot failed for {wt_path}: {e} — " f"cleanup proceeds",
            )
            return ""

    def cleanup_orphans(self, protected: set | None = None):
        """Clean up worktree directories registered in this process on shutdown.

        仅清理本轮在册（``_active_worktrees``）的 worktree 目录。daemon 重启后
        在册集为空，上一进程遗留的孤儿目录不在本方法覆盖范围，由陈锁清扫
        ``cleanup_stale_worktrees``（stale_sweep.py，daemon 启动路径调用，删除
        所有不在活动集合的目录）兜底回收，两法互补。

        Args:
            protected: 保护集（路径字符串集合）——被保全引用覆盖的 worktree
                （interrupt-recovery-preserve D6：`.fenix/interrupted_runs.json`
                在册项与保留分支对应的 worktree）在 shutdown 清理时跳过，
                防止「保全」与「清理」两条链路对同一 worktree 处置不一致。
                缺省空集，行为与旧版完全一致。

        清理协调（fix-preserve-chain-first-round-gap D2/D3）：任何删除 worktree
        目录的路径 MUST 在目录被物理删除前对该 worktree 执行
        ``_snapshot_dirty_worktree`` 留档——清理不留快照是最需要取证场景（排水
        强杀）里保全链系统性失效的另一半。快照失败降级 WARNING，不阻塞删除。

        收尾的 ``_active_worktrees.clear()`` 会连同 protected 跳过项的在册登记
        一并抹掉：shutdown 后登记随进程终结，无实害，语义上留意即可。
        """
        protected = {str(p) for p in (protected or set())}
        if not self.base_dir.exists():
            return

        # 迭代前物化快照（code-review item 17750ac199fb，同 _reclaim_expired_legacy
        # 对 _legacy 的物化纪律）：循环体内 rmtree / worktree remove 删除的是同一
        # base_dir 的子项，iterdir 惰性迭代期间修改目录在 POSIX 未定义（Linux
        # getdents 缓冲条目可能因并发删除漏报/重报），会跳过本轮 shutdown 清理的
        # 部分孤儿目录。
        for wt_dir in list(self.base_dir.iterdir()):
            if wt_dir.is_dir() and str(wt_dir) in self._active_worktrees:
                if str(wt_dir) in protected:
                    self.logger.info(
                        "worktree_manager",
                        f"Skip orphan cleanup for {wt_dir} — protected by "
                        f"interrupted-runs preserve entry",
                    )
                    continue
                self.logger.info("worktree_manager", f"Cleaning up orphan: {wt_dir}")
                # 异常时点标记初值（item 616dfc0a8f2b）：try 前置定义，保证
                # except 分支任何时点都可读（try 内首步异常时未越过置位行）。
                remove_started = False
                try:
                    # 收尾清扫（code-review item 11c4366528dc，与 cleanup() 口径对齐）：
                    # 删除目录前先杀掉其残留测试子进程（dev-server 孤儿），否则目录
                    # 删除后它们成为 cwd 失效的永生孤儿（曾致存活检测永久受骗）
                    # 杀残留与留档两调用移入 try（code-review item 5f3dee9b3ef8）：
                    # 未预期异常不再穿出 for 循环中断剩余孤儿目录的清理与登记
                    # 清空，由下方 except 分支按异常时点分流处置（code-review
                    # item 616dfc0a8f2b）：仅 remove 阶段异常做 rmtree 兜底，
                    # 杀残留/留档阶段异常保留目录 WARNING 后继续下一目录。
                    self._kill_worktree_strays(wt_dir.name)
                    # 硬删前留档（D2）：git worktree remove --force 成功路径同样先
                    # 留快照引用，消灭「先删后查」取证盲区；失败仅 WARNING 不阻塞。
                    self._snapshot_dirty_worktree(wt_dir, self._wt_branches.get(str(wt_dir)))
                    # 异常时点标记（item 616dfc0a8f2b）：自此进入删除阶段——
                    # 之后的异常（含 worktree remove 子命令挂起 TimeoutExpired /
                    # OSError）目录可能已被删除命令动过或残留，rmtree 兜底合理；
                    # 此前（杀残留/留档阶段）的异常目录尚未被删除链路触碰，此时
                    # rmtree 会在无任何 preservation 快照的情况下物理删除目录，
                    # 击穿 docstring「删除前必须留档」不变量（与 cleanup() 同类
                    # 异常只记日志不删目录的口径也不一致），须保留目录。
                    remove_started = True
                    result = subprocess.run(
                        [
                            "git",
                            "-C",
                            str(self.project_root),
                            "worktree",
                            "remove",
                            str(wt_dir),
                            "--force",
                        ],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=30,
                    )
                    # 返回非零（worktree locked / 权限 / 子模块残留）不抛异常：
                    # 参照 cleanup() 对 returncode != 0 做 rmtree 兜底，否则目录
                    # 静默滞留（末尾统一 worktree prune，此处不重复）。
                    if result.returncode != 0:
                        self.logger.warning(
                            "worktree_manager",
                            f"Orphan worktree remove warning: {result.stderr}",
                        )
                        if wt_dir.exists():
                            # rmtree 兜底 + 残留复核留痕（code-review item
                            # 765918a1c98c，与 cleanup() 收敛到同一模块级辅助）
                            _rmtree_with_residual_warning(
                                self.logger, wt_dir, "Orphan worktree"
                            )
                except Exception as e:
                    # subprocess 直接抛异常（如 git 挂起 TimeoutExpired / OSError），
                    # 上方杀残留/留档调用的未预期异常（item 5f3dee9b3ef8）同样落到
                    # 这里，均不静默吞掉：先记 WARNING 留痕（异常类型 + 现场），对齐
                    # cleanup() 与上方 returncode 分支「remove 失败必记 WARNING」
                    # 的口径（code-review item 67b788923b6e）。随后按异常时点分流
                    # （item 616dfc0a8f2b）：remove 阶段异常目录可能已被删除命令
                    # 动过，rmtree 兜底后复核残留，目录仍在（如被占用删不掉）时
                    # 追加留痕——否则下游存活探测/孤儿清扫判定继续受骗且无日志；
                    # 杀残留/留档阶段异常则保留目录（无快照即删违背 docstring
                    # 「删除前必须留档」不变量），交 cleanup_stale_worktrees
                    # （启动时删除所有不在活动集合的目录）/人工兜底。
                    stderr = getattr(e, "stderr", None) or ""
                    if isinstance(stderr, bytes):
                        stderr = stderr.decode("utf-8", "replace")
                    self.logger.warning(
                        "worktree_manager",
                        f"Orphan worktree remove failed for {wt_dir}: "
                        f"{type(e).__name__}: {e}"
                        + (
                            f"; stderr: {str(stderr).strip()[:200]}"
                            if str(stderr).strip()
                            else ""
                        ),
                    )
                    if remove_started:
                        _rmtree_with_residual_warning(
                            self.logger, wt_dir, "Orphan worktree"
                        )
                    else:
                        self.logger.warning(
                            "worktree_manager",
                            f"Orphan worktree cleanup aborted before delete "
                            f"(stray-kill/snapshot stage), directory preserved "
                            f"without pre-rmtree snapshot: {wt_dir}",
                        )

        # Prune stale worktree references
        # （code-review item 506b30212499）收尾 prune 与循环体同款保护：git 挂起
        # 超时会抛 TimeoutExpired 穿出 shutdown 清理链并跳过下方登记清空，还可能
        # 中断后续收尾步骤。失败仅 WARNING，登记表照常清空。
        try:
            subprocess.run(
                ["git", "-C", str(self.project_root), "worktree", "prune"],
                capture_output=True,
                timeout=10,
            )
        except (subprocess.SubprocessError, OSError) as e:
            self.logger.warning(
                "worktree_manager",
                f"Worktree prune failed during orphan cleanup: {e}",
            )

        # 登记清空与其他锁变更点同纪律持 _spec_lock_th（code-review item
        # 342c3b64ac76）：并发 runner/dispatcher 侧 _release_spec_locks 的
        # 列表推导迭代无 RuntimeError 容错，无锁 clear() 会令其抛
        # "Set changed size during iteration" 穿出派发闸门调用链。本方法
        # 其余路径未持该非重入锁，锁内取锁无死锁风险。
        with self._spec_lock_th:
            self._active_worktrees.clear()
            # 分支映射表与活动集同属 create/cleanup 成对维护的活动登记
            # （code-review item 3c4a2e810936）：shutdown 清理语义完整化，
            # 一并清空，防同实例二次 shutdown 时残留已删 worktree 的
            # path→branch 陈旧映射（此后按分支表反推 spec 的读路径不再命中
            # 已删目录）。dict.clear() 原子完成，无迭代撕裂问题；boot 侧
            # 恢复路径（recover_interrupted / preservation）自行重建登记，
            # 不依赖本进程残留。
            self._wt_branches.clear()
            self._spec_locks.clear()
            self._lock_since.clear()
            self._spec_lock_owners.clear()
            self._proc_scan_cache.clear()
            # _legacy / _active_reuse 不在此清空（code-review item
            # 3c4a2e810936 保留原因说明）：二者非本进程活动登记，有独立
            # 生命周期与专门回收机制——_legacy 保留至后继 run 成功 merge
            # （consume_legacy）或宽限期超时（stale_sweep 的
            # _reclaim_expired_legacy 兜底回收）；_active_reuse 由收工路径
            # （cleanup / keep_for_reuse / _take_reusable_worktree 认领时
            # 摘出）管理。shutdown 后登记随进程终结，同进程无再消费路径；
            # daemon 重启后本就为空（内存态不持久化），boot/恢复路径以
            # git 与 STATE 为真相重建，不读本进程残留（find_worktree_by_spec
            # 等明示不信任内存表）。测试复用同实例二次 shutdown 时残留记录
            # 为惰性数据：读取方（get_legacy / get_reuse_record → prompt
            # 注入）不在 shutdown 链路上，cleanup / 孤儿清扫循环另有
            # _active_worktrees 门卫，不会据陈旧记录错误动作。

    def has_active_worktree(self, spec_name: str) -> bool:
        """Check if any worktree is active for the given SPEC.

        锁治理（improve-run-lifecycle-governance D4）：先以进程表校验在册锁——
        锁在册但扫描不到进程、且 run 流文件停止增长超过 STALE_LOCK_IDLE_SECONDS
        时判定为陈锁并回收（孤儿 attempt 已死，锁放行后续派发；年轻锁按锁龄豁免
        回收，见下方豁免分支）；锁在册且进程存活（或流仍新鲜）则照常视为持锁。

        daemon 重启后内存锁丢失、但进程表仍存在指向该 spec worktree 的存活
        agent 进程时，同样返回 True（重建登记），防止创建第二个并发 worktree。

        create 供给窗口（node_modules 冷供给可达 NPM_PROVISION_TIMEOUT=900s，
        code-review item bdba415bb5a7）经 _provision_in_progress 标记豁免，
        供给结束即退回上述判定口径。
        """
        # [fenix-ignore:a83d069b9197] 台账所述子串比对已修复为 _lock_spec_name 精确比对（split(":")[0]==spec），spec 名互为子串不再误判持锁
        # 快照容错（code-review ae95d059b22）：sorted() 构建快照本身就要迭代原
        # 集合，并非原子——并发 create/cleanup 增删 _spec_locks 仍可能在此抛
        # "Set changed size during iteration"，故捕获后保守视为持锁（本方法是
        # 派发闸门，各调用方都把 True 解释为「spec 忙则不动」，误 True 仅延后
        # 派发不会双派发），下次调用自然重判。不整方法持 _spec_lock_th 是因
        # 下方 _release_spec_locks 会再次取同一非重入锁；快照后的 any() 遍历
        # 的是独立列表，不再触碰原集合。
        # 入口时刻守卫（code-review item cec36ef4e1fb）：判定链（进程扫描 / 流
        # mtime）在持锁前完成，期间并发 create() / _register_spec_locks 登记的
        # 同键新锁 _lock_since 晚于本时刻，_release_spec_locks 按 not_after
        # 跳过不误删（同 cleanup finally 的 cleanup_entry_ts 口径，防新 run
        # 在构建窗口内失去锁保护重开双派发窗口）。
        entry_ts = time.time()
        try:
            snapshot = sorted(self._spec_locks)
        except RuntimeError:
            return True
        registered = any(
            self._lock_spec_name(lock) == spec_name for lock in snapshot
        )
        if not registered:
            # 无在册锁：以进程为真相兜底（daemon 重启 / 孤儿 resume 场景），
            # 命中时重建登记，使后续判定回到内存快路径。
            # repair 族兜底补扫（code-review item d5a2f179592c）：缺省探针只
            # 扫 impl/verify 两族（_pgrep_spec_process / _latest_stream_mtime
            # 的缺省 prefixes），daemon 重启会清空内存态 {spec}:repair 锁
            # （repair_lane._claim_repair_site 直写 _spec_locks，不持久化），
            # repair- 前缀载体与 repair-*.jsonl 流双双在缺省探针覆盖面之外
            # ——只按缺省探针重建会登记 impl/verify 两把错族锁，年轻锁豁免
            # （STALE_LOCK_IDLE_SECONDS，约 120s）一过，缺省进程/流探针均判
            # 不出 repair 在飞，错族保护锁被下方陈锁释放按 spec 前缀全摘，
            # has_active_worktree 对在飞 repair 给出无锁结论、派发闸门放行
            # 同 spec 新 run 与存活 repair worker 并行、merge-back 相互踩踏
            # （下方 repair 族补扫注释自认的同型事故：该次修复只覆盖 repair
            # 键在册场景，未覆盖重启后锁丢失场景）。此处按 prefixes=("repair",)
            # 补进程/流同款双探针，任一命中即视为持锁，并把探测到的 repair 族
            # 并入重建登记（_register_spec_locks extra_families，{spec}:repair
            # 键 + _lock_since 同步补写），使重建锁与真实持锁者同族、家族过滤
            # 判活持续保护在飞 repair——宁可慢派发不双派发；repair 载体与流
            # 双亡时探测落空，照旧放行，不新增永久阻塞面。
            default_alive = self._spec_process_alive(spec_name)
            repair_alive = self._spec_process_alive(
                spec_name, prefixes=("repair",)
            )
            default_fresh = False
            repair_fresh = False
            if not (default_alive or repair_alive):
                # 流新鲜度作为进程双探针均未命中时的二次确认（与在册锁路径
                # 「进程扫描未命中但流仍在增长」的保守口径同款）。
                # impl/verify 缺省族同款兜底（code-review item e271d71259f8）：
                # 进程扫描系统性落空时（pgrep 缺失/超时、spec 名含 slug 词表
                # 外字符白名单守卫直接按无进程返回、claude 进程识别失配），在飞
                # implementer/verifier 的 run 流仍在增长——只对 repair 族补流
                # 新鲜度会把该情形判为无锁，派发闸门放行同 spec 第二个 run
                # （双派发）；在册锁路径（下方 mtime 复核）与 repair 族均把
                # 「进程未命中但流仍在增长」保守视为持锁，同一保护口径在此对
                # 缺省两族补齐。阈值与判断复用 repair 族同款
                # STALE_LOCK_IDLE_SECONDS（_latest_stream_mtime 缺省 prefixes
                # 即 impl/verify 两族），不发明新阈值；流亦停增时照旧放行，
                # 不新增永久阻塞面。
                default_mtime = self._latest_stream_mtime(spec_name)
                default_fresh = default_mtime is not None and (
                    time.time() - default_mtime
                ) <= STALE_LOCK_IDLE_SECONDS
                repair_mtime = self._latest_stream_mtime(
                    spec_name, prefixes=("repair",)
                )
                repair_fresh = repair_mtime is not None and (
                    time.time() - repair_mtime
                ) <= STALE_LOCK_IDLE_SECONDS
            if default_alive or repair_alive or default_fresh or repair_fresh:
                self._register_spec_locks(
                    spec_name,
                    extra_families=(
                        ("repair",) if (repair_alive or repair_fresh) else ()
                    ),
                )
                self.logger.info(
                    "worktree_manager",
                    f"Rebuilt lock from process table for '{spec_name}' "
                    "(daemon restart with live child)",
                )
                return True
            return False

        # 在册锁：疑似陈锁时按「进程 + 流新鲜度」二次确认
        if self._spec_process_alive(spec_name):
            return True
        mtime = self._latest_stream_mtime(spec_name)
        if mtime is not None and (time.time() - mtime) <= STALE_LOCK_IDLE_SECONDS:
            return True  # 进程扫描未命中但流仍在增长：保守视为持锁
        # repair 族判活补扫（code-review item 31df14a8a2e9）：上方缺省探针只扫
        # impl/verify 两族（_pgrep_spec_process / _latest_stream_mtime 的缺省
        # prefixes），repair- 前缀载体与 repair-*.jsonl run 流双双不在覆盖面；
        # <spec>:repair 锁（repair_lane._claim_repair_site 登记）彼时缺
        # _lock_since——不享受 _lock_young 豁免、摘锁的 not_after 守卫保守
        # 跳过该键（8e277da0e9a4 后已随认领补写锁龄，两守卫自此对该键正常
        # 生效），判定链原本走到底部无条件 return False：派发闸门对「注册着
        # 的在飞 repair 锁」给出无锁结论，外部 drafted 重放 / 重启回放 / admin
        # 复位 ready 等点火路径落到修复中 spec 时放行同 spec 双 run（新
        # implementer 与 repair worker 并行，merge-back 相互踩踏）。e622a1c358b3
        # 已为 refresh_locks 补 repair 族判活（按 impl 判活会把活 repair 误判
        # 死），同一探针在派发闸门此处同步收口：按在册锁键家族并集中缺省探针
        # 未覆盖的族追加同款族限定探测，进程存活或流仍在增长任一命中即视为持
        # 锁——宁可慢派发不双派发；repair 键泄漏（进程与流双亡）时探测落空，
        # 照旧走下方陈锁链路按锁龄放行摘除（8e277da0e9a4：该键 _lock_since
        # 已随 _claim_repair_site 认领登记，not_after 守卫可正常摘除），
        # 不新增永久阻塞面。解析不出 agent_type 的在册
        # 键维持缺省 spec 粒度口径（与 refresh_locks 的 family=None 分支同），
        # 不在此追加；同族重复键的重复探测经 _spec_process_alive 缓存近零成本。
        # 注：repair_lane.py 的直摘点（Thread 启动失败回滚 / worker finally）
        # 已统一走 release_spec_lock（c0bb09091415），摘锁、_lock_since 清理
        # 与进程扫描缓存失效同步完成。
        for k in snapshot:
            if self._lock_spec_name(k) != spec_name:
                continue
            family = self._lock_family_prefix(k)
            if family is None or family in ("impl", "verify"):
                continue
            if self._spec_process_alive(spec_name, prefixes=(family,)):
                return True
            family_mtime = self._latest_stream_mtime(spec_name, prefixes=(family,))
            if family_mtime is not None and (
                time.time() - family_mtime
            ) <= STALE_LOCK_IDLE_SECONDS:
                return True
        # create 构建窗口豁免（双派发穿透原地修 2026-09-06）：以锁龄二次确认——
        # 锁在 create() 拿到而 attempt 子进程与其流文件尚未产生（实测构建可达十几
        # 秒）。豁免按锁龄独立生效、不以「无流文件」为前提（code-review item
        # ee35ee5b3e5b）：流文件按 spec 名 glob 命中全部轮次并逐轮留存，重派 spec
        # 必有上一轮残留旧流（mtime 早超阈值），若仅无流才豁免，构建窗口内的年轻
        # 锁会被当陈锁摘除、重开双派发穿透窗口。年轻锁保守保留；超龄仍按陈锁
        # 回收，孤儿清理语义不变。此处豁免保持 spec 全量、不按家族过滤
        # （code-review item 5d9601004a62）：下方陈锁释放按 spec 全摘（含他族
        # 键），豁免须覆盖全部将被摘除的家族——按本族过滤会让他族年轻锁在全摘
        # 中失去锁保护、重开双派发穿透窗口；家族过滤豁免仅适用于 refresh_locks
        # 的单键回收路径。
        if self._lock_young(spec_name):
            return True
        # 供给窗口豁免（code-review item bdba415bb5a7）：node_modules 冷供给
        # 可达 NPM_PROVISION_TIMEOUT=900s、超锁龄豁免阈值，供给中标记按 spec
        # 全量生效——本方法陈锁释放按 spec 全摘（含他族键，上方 5d9601004a62
        # 同理），任一族正处供给窗口即整体保守视为持锁；标记 try/finally 进出，
        # 供给结束即退回原口径（无永久豁免）。spec 名快照锁内构建（与本函数
        # 其余锁面读点同纪律），避免与供给收尾 discard 并发时集合迭代
        # RuntimeError。
        with self._spec_lock_th:
            provisioning = {
                self._lock_spec_name(k) for k in self._provision_in_progress
            }
        if spec_name in provisioning:
            return True
        # ── 恢复重派遗产（add-recovery-legacy-check D2，同 refresh_locks 口径）──
        # 陈锁释放的同一时刻为孤儿 implementer worktree 注册遗产兜底
        # （code-review item 72e12f537b2a）：若锁在此处先被释放，refresh_locks
        # 的快照不再包含该键，D2 的遗产注册时机被永久跳过，死亡 run 的 WIP 目录
        # 失去清扫豁免与快照留档保障。幂等（register_legacy 覆盖式更新；
        # worktree 仍在活动集时该方法自身跳过）。
        self._maybe_register_legacy_for_stale_lock(spec_name)
        released = self._release_spec_locks(
            spec_name, "stale lock (no live process)", not_after=entry_ts
        )
        if released:
            self.logger.warning(
                "worktree_manager",
                f"Released stale lock(s) {released} for '{spec_name}' — "
                f"no live process and stream idle >{STALE_LOCK_IDLE_SECONDS}s",
            )
        # 摘锁后复查剩余在册锁（code-review item c46c043183ac）：上方入口时刻
        # 守卫只保证 not_after 不误删判定链期间并发登记的同键新锁（1895-1899
        # 注释），但被跳过的新锁仍在册——此处无条件 return False 会给派发闸门
        # 「无活跃 worktree」的假结论，外部点火路径据此再派发即同 spec 双 run
        # （2026-09-03 双派发事故同型窗口）。_spec_lock_th 非重入（摘锁内部已
        # 取过一次），摘锁返回后另行取锁复查剩余锁键：命中即保守 return True
        # ——与上方快照容错同方向：误 True 仅延后派发，误 False 才是双派发。
        # 复查放行之后、调用方 create 登记之前的残余缝由 create 自身的精确键
        # 检查与 acquire 陈锁清扫兜底，不在此扩面。
        with self._spec_lock_th:
            still_registered = any(
                self._lock_spec_name(k) == spec_name for k in self._spec_locks
            )
        if still_registered:
            self.logger.info(
                "worktree_manager",
                f"Lock(s) for '{spec_name}' still registered after stale "
                "release (concurrent registration newer than entry time) "
                "— treating spec as busy",
            )
            return True
        return False

    def refresh_locks(self) -> list:
        """以真实进程表重建/校验在册锁，回收陈锁（daemon 启动首扫 + 周期调用）。

        对每个在册锁（code-review item 216784713669：锁键为 <spec>:<agent_type>，
        进程扫描与流 mtime 判定按本族前缀 verify/impl 限定——同 spec 他族活进程/
        新鲜流不再庇护本族死锁，如 implementer 在飞时死 verifier 的锁可按时回收；
        解析不出 agent_type 的键维持 spec 粒度保守判活。回收只摘本族锁键，在飞
        他族锁不受牵连）：
          - 进程表存在指向该 spec worktree 的进程 → 保留（孤儿 resume 存活的情形）
          - 无匹配进程且对应 run 流文件 mtime 距今超过 STALE_LOCK_IDLE_SECONDS
            （或根本没有流文件）→ 陈锁，释放放行后续派发
          - 无匹配进程但流仍在增长 → 保守保留（进程扫描可能受窗口/权限影响）
          - 年轻锁（_lock_since 距今不足阈值）→ 保守保留（create 构建窗口豁免，
            按锁龄独立生效、不以流文件缺失为前提）
          - create 供给窗口（_provision_in_progress 标记，bdba415bb5a7）→ 按键
            豁免（冷供给可达 NPM_PROVISION_TIMEOUT=900s，超上方锁龄口径；
            本族陈锁不因同 spec 他族供给被庇护）

        Returns: 被回收的锁 key 列表（审计/测试用）。
        """
        # 入口时刻守卫（code-review item cec36ef4e1fb，同 has_active_worktree）：
        # 判定链在持锁前完成，期间并发 create 登记的同 spec 新锁按 not_after
        # 跳过不误删（防双派发窗口）。
        entry_ts = time.time()
        released: list = []
        # 快照容错（code-review ae95d059b22，同 has_active_worktree）：sorted()
        # 构建快照仍要迭代原集合，并非原子，并发 create/cleanup 增删可抛
        # RuntimeError。本轮放弃清扫即返回（陈锁回收是幂等周期任务，漏扫一轮
        # 由下一轮补上；保守方向——锁未回收只会延后派发，不会双派发）。
        try:
            snapshot = sorted(self._spec_locks)
        except RuntimeError:
            return released
        for lock_key in snapshot:
            spec = self._lock_spec_name(lock_key)
            # 家族过滤判活（code-review item 216784713669）：进程扫描与流 mtime
            # 按锁键 agent_type 的家族前缀（create() 两族形状：verifier → verify、
            # 其余 → impl；repair 键 → repair，code-review item e622a1c358b3——
            # repair 载体换壳态与 run 流均 repair- 前缀，按 impl 判活会把活
            # repair 误判死；该键 _lock_since 已随认领补写（8e277da0e9a4），
            # 陈锁经下方 not_after 守卫正常回收）限定，
            # 死家族的锁不再被同 spec 他族活进程/新鲜流庇护；解析不出 agent_type
            # 时退回 spec 粒度保守判活。
            family = self._lock_family_prefix(lock_key)
            if family is not None:
                alive = self._spec_process_alive(spec, prefixes=(family,))
                mtime = self._latest_stream_mtime(spec, prefixes=(family,))
            else:
                alive = self._spec_process_alive(spec)
                mtime = self._latest_stream_mtime(spec)
            if alive:
                continue
            if mtime is not None and (time.time() - mtime) <= STALE_LOCK_IDLE_SECONDS:
                continue
            if self._lock_young(spec, family_prefix=family):
                # 构建窗口豁免按锁龄独立生效、不以「无流文件」为前提（同
                # has_active_worktree 口径，code-review item ee35ee5b3e5b）：重派
                # spec 的上一轮残留旧流不使豁免失效。豁免只覆盖本族年轻锁
                # （code-review item 5d9601004a62）：与上方家族过滤判活同口径，
                # 本族陈锁不因他族年轻构建被庇护延后回收；family=None（键解析不
                # 出 agent_type）时维持 spec 粒度保守豁免，与同分支 alive/mtime 的
                # 退回口径一致。
                continue
            if lock_key in self._provision_in_progress:
                # 供给窗口豁免（code-review item bdba415bb5a7）：按本键精确
                # 豁免——family 已知时回收只摘本族锁键，本族陈锁不因同 spec
                # 他族供给被庇护延后回收（与上方家族过滤豁免同口径）；标记
                # try/finally 进出，供给结束即退回原口径（无永久豁免）。
                continue
            # ── 恢复重派遗产（add-recovery-legacy-check D2）──
            # 陈锁释放的同一时刻：若该 spec 尚有未被清理的 implementer worktree（孤儿，
            # 如 daemon 重启后锁已失、但 worktree 目录仍在），注册为遗产兜底保留，
            # 避免被下方 cleanup_stale_worktrees 直接回收。实现死亡主路径在 cleanup()
            # 已注册，此处为补充（幂等：register_legacy 覆盖式更新）。
            self._maybe_register_legacy_for_stale_lock(spec)
            released.extend(
                self._release_spec_locks(
                    spec,
                    f"stale lock: no live process, stream idle " f">{STALE_LOCK_IDLE_SECONDS}s",
                    not_after=entry_ts,
                    # 家族已知时只摘本锁键：同 spec 在飞他族锁的生死未判定，
                    # 全摘会让其失去锁保护（code-review item 216784713669）
                    lock_key=lock_key if family is not None else None,
                )
            )
        if released:
            self.logger.warning(
                "worktree_manager",
                f"refresh_locks released stale lock(s): {released}",
            )
        return released
