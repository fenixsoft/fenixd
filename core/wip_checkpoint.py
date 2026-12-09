"""
wip_checkpoint.py — WIP checkpoint 提交与 merge-back 塌缩（add-impl-wip-checkpoint）。

框架控制的 WIP 提交只出现在以下可证明 agent 不再写盘的生命周期锚点：
  - 锚点 A（drain-preserve）：排水超时收口路径——所有在飞 agent 进程终止
    完成后（wait_for_running_agents 返回）、cleanup_orphans 之前，对保全集
    worktree 逐个提交（D2）。
  - 锚点 B（transient-backoff）：runner attempt 循环判定瞬断、写入
    transient_retry 记录后、进入 time.sleep(backoff) 前，对当前 attempt 的
    worktree 提交（D3）。
  - 锚点 C（turn-limit）：轮询环判定 run 触达 max_turns 轮次上限并对子进程
    执行终止（kill 序列）后、异常收口（append_run_error + raise）前，对当前
    attempt 的 worktree 提交——保全零提交型强杀现场（add-turn-limit-anchor-c
    D1：builtin a1 84min 未提交工作滞留 worktree 的事故补位）。
  - 锚点 E（extension-tail）：fast-track run 剩余时间进入末位窗口
    （remaining < EXTENSION_TAIL_WINDOW_SECONDS）时、超时收口尚未到点前，
    对当前 attempt 的 worktree 提交，run 继续轮询——超时到点后走既有
    收口，已完成轮次工作不随超时无保全作废（add-fast-track-scale-
    precheck D3）。
  - 锚点 F（freeze-hold）：轮询环检测到 spec 级冻结旗标命中、对仍存活
    的子进程执行 terminate/grace/kill 终止序列前，对当前 attempt 的
    worktree 提交——冻结终止即停，不再有下一 attempt 的退避窗口保全
    机会（add-freeze-stop-inflight-agents D1）。
  - 锚点 stall-budget：停滞判停路径——轮询环 stall 分支 kill 子进程、读
    线程已 join（finally 语义保证 worktree 静默可证明）后、判停收口
    （stall-budget-terminated 终态行）前，对当前 attempt 的 worktree
    提交——时序复用锚点 C 的强杀收口形态，独立锚点使提交消息可归因
    真实诱因（不再误标 turn-limit；code-review item c162e63ba9b2）。
  - 锚点 timeout：超时强杀路径——轮询环 timeout 分支 kill 子进程、读
    线程已 join（finally 语义保证 worktree 静默可证明）后、超时收口
    （append_run_error + raise）前，对当前 attempt 的 worktree 提交
    ——时序复用锚点 C 的强杀收口形态，独立锚点使提交消息可归因真实
    诱因（不再误标 turn-limit；code-review item 3a3430b79c63）。
  - 锚点 D（cancel）：run 取消路径——取消旗标在轮询环内确认命中、
    terminate/grace/kill 序列完成后、收口异常构造前，对当前 attempt 的
    worktree 提交（RunCancelledError 收口分支再兜底一次；add-run-cancel-
    wip-checkpoint：用户取消但现场已保全，审计可区分取消与损失）。

消息契约（D5）：``fenix(wip): checkpoint <anchor> <spec>``，机器可识别前缀
供 merge-back 前塌缩（D4）扫描与人工审计。塌缩（D4）把 merge-base 到分支
tip 的整段区间折叠为单提交：区间内全部提交（含非 WIP 的常规提交）一并
进入该单提交、从分支可达历史上消失，消息取区间内最终非 WIP 提交（仅
WIP 时改写前缀）。提交尊重 worktree 的 gitignore
（git add -A 天然排除 ignored）。

失败降级（D6）：所有 git 操作 15s 超时，失败仅 WARNING 留痕并继续既有收口/
重试流程——WIP 提交是尽力而为的保全增强，任何失败不改变现行行为。
"""

import subprocess
from typing import Any

WIP_COMMIT_PREFIX = "fenix(wip):"
WIP_TIMEOUT_SECONDS = 15

ANCHOR_DRAIN_PRESERVE = "drain-preserve"
ANCHOR_TRANSIENT_BACKOFF = "transient-backoff"
ANCHOR_TURN_LIMIT = "turn-limit"
ANCHOR_EXTENSION_TAIL = "extension-tail"
ANCHOR_FREEZE_HOLD = "freeze-hold"
ANCHOR_CANCEL = "cancel"
ANCHOR_STALL_BUDGET = "stall-budget"
ANCHOR_TIMEOUT = "timeout"


def _git(args: list, cwd: str, timeout: int) -> subprocess.CompletedProcess:
    """模块内 git 子进程调用统一入口：集中承载 capture_output/text/
    encoding/errors/timeout 五件套（D6 编码容错与超时口径的唯一出处），
    调用点只保留 git 子命令与语义判断。返回 CompletedProcess，由调用点
    按 returncode/stdout/stderr 判定；TimeoutExpired/OSError/ValueError
    仍由调用方既有 try/except 兜底降级。"""
    return subprocess.run(
        ["git", "-C", cwd, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _rollback_index(
    anchor: str, spec: str, path: str, reason: str, logger: Any, timeout: int
) -> None:
    """尽力而为 mixed reset 回滚 index（恢复到 HEAD，不动工作区），reset
    自身失败（非零退出/二次超时/OS/解码异常）仅 WARNING 追加留痕、不改
    调用方返回值与既有降级语义——add 失败 / commit 失败 / 超时复核三处
    回滚留痕的单一出处，后续调整回滚口径只改此处。"""
    try:
        reset = _git(["reset", "-q"], path, timeout)
        if reset.returncode != 0:
            logger.warning(
                "wip_checkpoint",
                f"WIP checkpoint (anchor '{anchor}', spec '{spec}') "
                f"index rollback (git reset) after {reason} failed "
                f"in '{path}': "
                f"{reset.stderr.strip() or reset.stdout.strip()} "
                f"— ignore (non-blocking)",
            )
    except (subprocess.TimeoutExpired, OSError, ValueError) as reset_err:
        logger.warning(
            "wip_checkpoint",
            f"WIP checkpoint (anchor '{anchor}', spec '{spec}') index "
            f"rollback (git reset) after {reason} failed "
            f"in '{path}': {reset_err} — ignore (non-blocking)",
        )


# ── 锚点提交（锚点 A / B 共用，D5/D6）───────────────────────────────────────


def commit_wip_checkpoint(
    wt_path: Any,
    spec: str,
    anchor: str,
    logger: Any,
    *,
    timeout: int = WIP_TIMEOUT_SECONDS,
) -> bool:
    """对 worktree 执行一次 WIP checkpoint 提交（尽力而为、不阻塞）。

    - ``git status --porcelain`` 为空 → 跳过（不产生空提交，幂等）
    - ``git add -A``（尊重 worktree gitignore）+ ``git commit``
    - 每个 git 操作限时 ``timeout`` 秒；失败/超时 → WARNING 留痕、返回 False
    - index 回滚（git reset）仅在 ``git add`` 已实际发出且 index 确被改写
      后的失败/超时路径执行（超时路径先经只读 status 复核 + ``git diff
      --cached`` vs HEAD 旁证判别 add 是否已完成索引落盘，无法确认时不动
      index）；status 阶段失败/超时不动 index，不误撤销 agent 既有 staged
      现场
    - 子树已在 git 内不可见/目录丢失等，一律按失败降级

    Returns: True 表示产生了一次提交；False 表示跳过（无变更）或失败。
    """
    path = str(wt_path)
    added = False  # add 发出前置 True（越过 status 门后）：使 add/commit 阶段超时均能进入回滚复核；index 是否确被改写由超时分支只读复核判别
    try:
        st = _git(["status", "--porcelain"], path, timeout)
        if st.returncode != 0:
            logger.warning(
                "wip_checkpoint",
                f"WIP checkpoint (anchor '{anchor}', spec '{spec}') "
                f"git status failed in '{path}': "
                f"{st.stderr.strip() or st.stdout.strip()} — skip (non-blocking)",
            )
            return False
        if not st.stdout.strip():
            return False  # 空变更：幂等跳过
        added = True
        add = _git(["add", "-A"], path, timeout)
        if add.returncode != 0:
            logger.warning(
                "wip_checkpoint",
                f"WIP checkpoint (anchor '{anchor}', spec '{spec}') "
                f"git add failed in '{path}': "
                f"{add.stderr.strip() or add.stdout.strip()} — skip (non-blocking)",
            )
            # git add -A 非原子：部分文件已暂存后才遇到不可读路径等错误即
            # exit 非零，index 已被本函数部分改写——与 commit 失败分支同理，
            # 残留 partial staged 现场被 keep_for_reuse 后继继承后使以 HEAD
            # 为基准的留证链路判读失真。补一次尽力而为的 mixed reset 回滚；
            # reset 自身失败仅追加留痕，不改变本函数返回值与既有降级语义。
            _rollback_index(anchor, spec, path, "failed add", logger, timeout)
            return False
        message = f"{WIP_COMMIT_PREFIX} checkpoint {anchor} {spec}"
        cm = _git(["commit", "-m", message], path, timeout)
        if cm.returncode != 0:
            logger.warning(
                "wip_checkpoint",
                f"WIP checkpoint (anchor '{anchor}', spec '{spec}') "
                f"git commit failed in '{path}': "
                f"{cm.stderr.strip() or cm.stdout.strip()} — skip (non-blocking)",
            )
            # add -A 已整树暂存而 commit 失败：mixed reset 把 index 恢复到
            # HEAD（不动工作区），避免 worktree 以「全量 staged、与 HEAD
            # 分叉」的现场被后继 run 继承（keep_for_reuse 认领同一目录），
            # 使 _snapshot_dirty_worktree/collapse 等以 HEAD 为基准的留证
            # 链路判读失真。尽力而为的失败不留副作用：reset 自身失败仅
            # 追加留痕，不改变本函数返回值与既有降级语义。
            _rollback_index(
                anchor, spec, path, "failed commit", logger, timeout
            )
            return False
        # 并发 WIP 竞态：同一 worktree 内 add 后 commit 前若又被改动（理论
        # 上极小，锚点时刻 worktree 静默），git commit 仍可能成功收编同批
        # 变更；本 helper 只保证不丢工作、不误报。
        logger.info(
            "wip_checkpoint",
            f"WIP checkpoint committed (anchor '{anchor}', spec '{spec}') "
            f"in '{path}': {message}",
        )
        return True
    except subprocess.TimeoutExpired:
        logger.warning(
            "wip_checkpoint",
            f"WIP checkpoint (anchor '{anchor}', spec '{spec}') timed out "
            f"after {timeout}s in '{path}' — skip (non-blocking); the "
            f"force-killed git subprocess may leave a stale lock (index.lock "
            f"under the worktree gitdir) — if later git ops keep failing with "
            f"lock conflicts, inspect and remove it manually",
        )
        # 超时可能落在 status / add / commit 任一阶段：仅当 add 已实际发出
        # （added=True）后 index 才可能被本函数改写。但 added 只证明 add 已
        # 发出、不证明其已完成索引改写——add 的索引更新在收尾经 index.lock
        # 原子落盘，超时可能落在 add 运行中（子进程被杀、索引未写），此刻
        # index 仍是 agent 既有现场（staged 删除、intent-to-add 等摘索引
        # 形态），与 status 阶段超时同型，reset 会误撤销之。故先以只读复核
        # 判别：重跑一次 status --porcelain 与 add 前快照（st）比对——一致
        # 通常说明 index 未被 add 改写，按 status 超时同口径留痕返回、不
        # reset；但须再以 git diff --cached --quiet HEAD（只读旁证）佐证
        # 排除「agent 现场本已全量 staged、porcelain 逐字不变」的漏判形态
        # （该态 exit 1，详见下方分支内注释）；不一致（条目已呈 staged 形
        # 态）才认定 index 已被本函数改写（add 已完成、commit 卡住/被杀的
        # 窗口，全量 staged 态与上方 commit 失败分支要防的现场一致——被
        # keep_for_reuse 后继继承后使以 HEAD 为基准的留证链路判读失真），
        # 此刻补一次尽力而为的 mixed reset 回滚。只读复核自身失败（二次超
        # 时/OS/解码异常）时无法区分，按保守口径留痕返回、不误撤销。本分支
        # 已在原 try 的 except 内，reset 自身的二次超时/OS/解码异常由
        # _rollback_index 就地兜住，失败仅追加留痕，不改返回值。
        if not added:
            return False
        try:
            st_after = _git(["status", "--porcelain"], path, timeout)
        except (subprocess.TimeoutExpired, OSError, ValueError) as probe_err:
            logger.warning(
                "wip_checkpoint",
                f"WIP checkpoint (anchor '{anchor}', spec '{spec}') timed "
                f"out after {timeout}s in '{path}'; index rewrite state "
                f"unverifiable ({probe_err}) — skip index rollback "
                f"(non-blocking, agent staged state preserved)",
            )
            return False
        if st_after.returncode != 0:
            logger.warning(
                "wip_checkpoint",
                f"WIP checkpoint (anchor '{anchor}', spec '{spec}') timed "
                f"out after {timeout}s in '{path}'; status recheck failed "
                f"({st_after.stderr.strip() or st_after.stdout.strip()}) — "
                f"cannot confirm index rewrite, skip index rollback "
                f"(non-blocking, agent staged state preserved)",
            )
            return False
        if st_after.stdout == st.stdout:
            # 与 add 前快照逐字一致：多数为 add 未完成索引改写（运行中被杀
            # 形态），index 仍是 agent 既有现场。但有一已知误判形态：agent
            # 既有现场本已全量 staged（index 与工作树同态，如 agent 自行执
            # 行过 git add -A）时，本函数的 add 即使已完成索引改写，porcelain
            # 也逐字不变——此刻 index 恰是上方 commit 失败分支要防的「全量
            # staged、与 HEAD 分叉」现场。补一条只读旁证佐证该态：git diff
            # --cached --quiet HEAD 在「全量 staged 分叉态」恒非空（exit 1），
            # 且该态与 index==HEAD 不可能并存（porcelain 非空且无 unstaged/
            # untracked 形态条目时，条目必为 index-vs-HEAD 差异）。旁证命中
            # 即与 commit 失败分支同口径补 mixed reset——无论 add 是否真已
            # 完成改写，该态处置一致（reset 只动索引，工作区内容不丢）；
            # exit 0/其他（含旁证自身二次超时/OS/解码异常，就地下兜）保持
            # 保守跳过、不误撤销 agent staged 现场。
            try:
                diverged = _git(
                    ["diff", "--cached", "--quiet", "HEAD"], path, timeout
                )
            except (subprocess.TimeoutExpired, OSError, ValueError):
                diverged = None
            if diverged is not None and diverged.returncode == 1:
                logger.warning(
                    "wip_checkpoint",
                    f"WIP checkpoint (anchor '{anchor}', spec '{spec}') "
                    f"timed out after {timeout}s in '{path}' during add — "
                    f"status recheck identical to pre-add snapshot but "
                    f"index diverged from HEAD (fully staged worktree "
                    f"state); treating index as rewritten and rolling it "
                    f"back (non-blocking); the reset also flattens "
                    f"pre-existing agent staged forms (e.g. staged "
                    f"deletions, intent-to-add) to HEAD state — contents "
                    f"remain in the worktree, only staged metadata is lost",
                )
            else:
                # 旁证未命中：按 status 超时同口径留痕返回，不动 index。
                logger.warning(
                    "wip_checkpoint",
                    f"WIP checkpoint (anchor '{anchor}', spec '{spec}') timed "
                    f"out after {timeout}s in '{path}' during add — status "
                    f"recheck identical to pre-add snapshot, index not "
                    f"rewritten; skip index rollback (non-blocking, agent "
                    f"staged state preserved)",
                )
                return False
        else:
            # 复核不一致（porcelain 与 add 前快照出现 staged 形态差异）：认定
            # add 已完成索引落盘。reset 前显式留痕——mixed reset 恢复到 HEAD
            # 会连带把 agent 既有 staged 形态一并抹成 HEAD 态（内容仍在工作
            # 区，仅 staged 元数据丢失），与「旁证未命中」分支的保全口径不同，
            # 供 keep_for_reuse 后继判读。
            logger.warning(
                "wip_checkpoint",
                f"WIP checkpoint (anchor '{anchor}', spec '{spec}') timed "
                f"out after {timeout}s in '{path}' during add — status "
                f"recheck differs from pre-add snapshot, index confirmed "
                f"rewritten; rolling it back (non-blocking); the reset "
                f"also flattens pre-existing agent staged forms (e.g. "
                f"staged deletions, intent-to-add) to HEAD state — "
                f"contents remain in the worktree, only staged metadata "
                f"is lost",
            )
        _rollback_index(
            anchor, spec, path, "timed-out checkpoint", logger, timeout
        )
        return False
    except (OSError, ValueError) as e:
        # UnicodeDecodeError 属 ValueError 族：解码失败同样按失败降级，不外溢。
        logger.warning(
            "wip_checkpoint",
            f"WIP checkpoint (anchor '{anchor}', spec '{spec}') failed in "
            f"'{path}': {e} — skip (non-blocking)",
        )
        return False


# ── merge-back 前塌缩（D4）───────────────────────────────────────────────────


def _collapse_message(project_root, commits, timeout=WIP_TIMEOUT_SECONDS):
    """塌缩单提交的提交消息：取自塌缩前最终提交。

    - 分支上有非 WIP 最终提交 → 使用其完整消息（Spec 3.2「消息取自最终提交」）；
      ``commits`` 以 tip 在前（git log 新→旧），取列表中第一个（即最新）非 WIP
      提交，覆盖最终提交被 WIP 夹在中间的交错形态（[wip, final, wip]）
    - 分支最新提交也是 WIP（仅 WIP 无最终提交）→ 以前缀改写生成非 WIP 消息
      （``fenix(wip):`` → ``[fenix]``），保证主树合并历史无 wip 前缀残留

    Returns: (message, ok)。ok=False 表示消息获取失败（调用方按失败降级）。
    """
    final_hash, final_subject = next(
        ((h, s) for h, s in commits if not s.startswith(WIP_COMMIT_PREFIX)),
        commits[0],
    )
    body = _git(["log", "-1", "--format=%B", final_hash], str(project_root), timeout)
    if body.returncode == 0 and body.stdout.strip():
        if final_subject.startswith(WIP_COMMIT_PREFIX):
            # 仅 WIP 无最终提交：以最新 WIP 的完整消息改写前缀生成塌缩消息。
            return body.stdout.replace(WIP_COMMIT_PREFIX, "[fenix]", 1), True
        return body.stdout, True
    # git log 失败/正文为空：消息获取失败，返回占位 subject 并置 ok=False，
    # 由调用方按失败降级（放弃本次塌缩）。
    if final_subject.startswith(WIP_COMMIT_PREFIX):
        return final_subject.replace(WIP_COMMIT_PREFIX, "[fenix]", 1), False
    return final_subject, False


def collapse_wip_commits(
    project_root: Any,
    branch: str,
    logger: Any,
    *,
    timeout: int = WIP_TIMEOUT_SECONDS,
) -> bool:
    """把 merge-base 到分支 tip 的整段区间塌缩为单提交（merge-back 前）。

    塌缩对象不止 ``fenix(wip):`` 前缀提交：区间内全部提交（含非 WIP 的
    常规提交）一并折叠进这单提交、从分支可达历史上消失；仅当区间内存在
    WIP 前缀提交才触发，消息取最终非 WIP 提交（仅 WIP 时改写前缀）。

    ``git merge-base HEAD branch`` 为基点：先读分支 tip commit sha 作 CAS
    旧值，再以该 tip 解析 tree（与旧值同一时点）经 ``git commit-tree`` 重建
    一个父为基点的单提交，``git update-ref`` 带 CAS 移动分支引用——窗口期
    分支被并发写入新提交时 CAS 失败、放弃塌缩，不会把引用指回旧 tip tree
    而丢掉新提交。
    soft-reset 语义等效（工作区/索引不动，文件内容逐字节不变），
    且不依赖分支所在 worktree 是否存在（纯 ref 操作，无 checkout）。

    幂等：分支上无 ``fenix(wip):`` 前缀提交时零动作（常规成功路径逐字节
    现行行为）。重入（merge-back 失败后重试）时 WIP 已塌缩，零动作无害。

    Returns: True 表示发生了塌缩；False 表示零动作或失败（调用方按失败
    降级，merge-back 以未塌缩分支继续，行为与现行一致）。
    """
    try:
        mb = _git(["merge-base", "HEAD", branch], str(project_root), timeout)
        if mb.returncode != 0 or not mb.stdout.strip():
            return False
        mb_sha = mb.stdout.strip()
        # CAS 旧值：先读分支 tip commit sha（非 tree sha），供 update-ref
        # 比较并交换——塌缩窗口内分支被写入新提交时 CAS 失败、放弃塌缩。
        # tip 必须先于区间 log 读取，log 以该 tip sha（而非 branch 符号名）
        # 取数：WIP 判定、消息选择、tree、CAS 旧值全部锚定同一 tip 时点，
        # 闭合两读窗口——否则 log 与 tip 之间新落的提交会被 CAS 放行折叠
        # 丢失其提交消息，或使 WIP 判定按旧区间漏判（仅窗口内有 WIP 时
        # 零动作放行，wip 前缀提交进入主树合并历史）。
        tip = _git(["rev-parse", f"refs/heads/{branch}"], str(project_root), timeout)
        if tip.returncode != 0 or not tip.stdout.strip():
            logger.warning(
                "wip_checkpoint",
                f"WIP collapse for branch '{branch}' failed to resolve tip — "
                f"merge-back continues on uncollapsed branch (non-blocking)",
            )
            return False
        log = _git(
            ["log", "--format=%H\t%s", f"{mb_sha}..{tip.stdout.strip()}"],
            str(project_root),
            timeout,
        )
        if log.returncode != 0:
            # 命令失败（对象库异常、并发 ref 删除等）与「区间无提交」不再同归
            # 静默（item 82510ddba44a）：前者按 D6「所有 git 操作失败仅 WARNING
            # 留痕」留痕——静默会让塌缩被跳过、WIP 提交进入主树合并历史，且
            # 事后无法从日志判别是「无需塌缩」还是「塌缩失败」。stdout 为空
            # 按正常零动作静默返回（分支已并入、无可塌缩提交）。
            logger.warning(
                "wip_checkpoint",
                f"WIP collapse for branch '{branch}' git log failed "
                f"(rc={log.returncode}): "
                f"{log.stderr.strip() or log.stdout.strip()} — merge-back "
                f"continues on uncollapsed branch (non-blocking)",
            )
            return False
        if not log.stdout.strip():
            return False
        commits = []
        for line in log.stdout.splitlines():
            if "\t" in line:
                h, s = line.split("\t", 1)
                commits.append((h, s))
        if not commits:
            return False
        if not any(s.startswith(WIP_COMMIT_PREFIX) for _h, s in commits):
            return False  # 无 WIP：零动作
        # 树以该 tip 解析而非现读 branch^{tree}：树与 CAS 旧值同一时点，
        # 否则两读之间新落的提交会被「旧树+新 tip 旧值」的 CAS 放行整笔丢弃。
        tree = _git(
            ["rev-parse", f"{tip.stdout.strip()}^{{tree}}"],
            str(project_root),
            timeout,
        )
        if tree.returncode != 0 or not tree.stdout.strip():
            logger.warning(
                "wip_checkpoint",
                f"WIP collapse for branch '{branch}' failed to resolve tree — "
                f"merge-back continues on uncollapsed branch (non-blocking)",
            )
            return False
        message, ok = _collapse_message(project_root, commits, timeout=timeout)
        if not ok:
            logger.warning(
                "wip_checkpoint",
                f"WIP collapse for branch '{branch}' failed to read final "
                f"commit message — merge-back continues on uncollapsed "
                f"branch (non-blocking)",
            )
            return False
        ct = _git(
            ["commit-tree", tree.stdout.strip(), "-p", mb_sha, "-m", message],
            str(project_root),
            timeout,
        )
        if ct.returncode != 0 or not ct.stdout.strip():
            logger.warning(
                "wip_checkpoint",
                f"WIP collapse for branch '{branch}' commit-tree failed: "
                f"{ct.stderr.strip() or ct.stdout.strip()} — merge-back "
                f"continues on uncollapsed branch (non-blocking)",
            )
            return False
        upd = _git(
            [
                "update-ref",
                f"refs/heads/{branch}",
                ct.stdout.strip(),
                tip.stdout.strip(),
            ],
            str(project_root),
            timeout,
        )
        if upd.returncode != 0:
            logger.warning(
                "wip_checkpoint",
                f"WIP collapse for branch '{branch}' update-ref failed "
                f"(tip moved concurrently or ref error): "
                f"{upd.stderr.strip() or upd.stdout.strip()} — merge-back "
                f"continues on uncollapsed branch (non-blocking)",
            )
            return False
        logger.info(
            "wip_checkpoint",
            f"WIP collapse for branch '{branch}': "
            f"{len([c for c in commits if c[1].startswith(WIP_COMMIT_PREFIX)])} "
            f"WIP commit(s) collapsed into 1 (message from final commit)",
        )
        return True
    except subprocess.TimeoutExpired:
        logger.warning(
            "wip_checkpoint",
            f"WIP collapse for branch '{branch}' timed out after {timeout}s — "
            f"merge-back continues on uncollapsed branch (non-blocking); the "
            f"force-killed git subprocess may leave a stale lock "
            f"(<gitdir>/refs/heads/{branch}.lock or packed-refs.lock) — if "
            f"later update-ref/merge-back ops keep failing with lock "
            f"conflicts, inspect and remove it manually",
        )
        return False
    except (OSError, ValueError) as e:
        # UnicodeDecodeError 属 ValueError 族：解码失败同样按失败降级，不外溢。
        logger.warning(
            "wip_checkpoint",
            f"WIP collapse for branch '{branch}' failed: {e} — merge-back "
            f"continues on uncollapsed branch (non-blocking)",
        )
        return False
