"""stale_sweep.py — G7 陈旧清扫（refactor-giant-classes D1/D5）。

原为 WorktreeManager 的 3 个方法，原样搬移为 mixin（方法体零改动）。
StateParser 延迟导入（方法体内已有 from core.state_machine import StateParser）。
"""

from __future__ import annotations

import shutil
import subprocess
import time

from pathlib import Path
from typing import Optional

from core.git_base_branch import resolve_base_branch
from core.worktree_manager.constants import STALE_LOCK_IDLE_SECONDS
# preservation 引用命名空间常量（evo-impl-worktree-preservation-refs 2.1）：
# 快照引用写入常量单源在 lifecycle，本模块只消费（引用生命周期管理）。
from core.worktree_manager.lifecycle import _PRESERVATION_REF_PREFIX
# porcelain 渲染解析单源（code-review item 5a95e5fdb8a7）：checked_out 采集段
# 只保留「分支名集合」投影，解析规则统一在 queries.parse_worktree_porcelain。
from core.worktree_manager.queries import parse_worktree_porcelain  # noqa: E402


class G7StaleSweepMixin:
    """G7 陈旧清扫（design D1 表 A G7）。"""

    # ── 已合并分支 GC（add-merged-branch-gc 2.2）─────────────────────
    # STATE.md 显式活跃状态集（静态清单，design 决策 2 守卫 (ii)）：补齐
    # _branch_protected_by_state 保护集未覆盖的活跃状态（reviewing 等）。
    # ready 仅当带 _recovery_resume、frozen+_frozen_hold 双键齐备时豁免
    # （后者不设 status 门——双键即 R1 冻结即保管的在册登记，与
    # _spec_frozen_hold_kept 同口径（code-review item 0fef0bef6eec），较
    # _branch_protected_by_state (c) 的 blocked 门略宽、方向保守：流程恒产
    # blocked，双键门只多覆盖条目被手工/外部编辑的场合）；drafted / ready（无
    # 恢复标记）/ bug-found / verified / done / pushed 不属活跃集——其已
    # 合并分支按宽限期正常回收。STATE.md 新增活跃状态时 MUST 同步本清单
    # 与 design/spec 的状态集枚举（design Risks「活跃状态集漂移」）。
    _BRANCH_GC_ACTIVE_STATUSES = frozenset(
        {"implementing", "implemented", "testing", "reviewing"}
    )
    # git 只读探测统一超时（秒）：与 queries/branch_exists 等同量级；
    # GC 在启动路径执行一次，万级分支下 for-each-ref 毫秒级，超时仅兜底
    # 异常挂起（文件系统抖动等）。
    _BRANCH_GC_GIT_TIMEOUT_SECONDS = 30

    def _gc_merged_branches_nonblocking(self) -> None:
        """分支 GC 的 non-blocking 包裹（add-merged-branch-gc 2.3）。

        GC 整体异常（git 命令失败、解析异常等）按既有清扫环节同口径兜底：
        降级 WARNING，不阻塞 daemon 启动清扫。挂载点（cleanup_stale_worktrees
        尾部 + 两处前置 early-return 出口）共用本包裹。
        """
        try:
            self._gc_merged_branches()
        except Exception as e:
            self.logger.warning(
                "worktree_manager",
                f"Merged branch GC failed (non-blocking): {e}",
            )

    def _gc_merged_branches(self, now: float | None = None) -> Optional[dict]:
        """已合并分支 GC：回收满足全部安全条件的实现/验证前缀家族分支。

        四条件判定（design 决策 2，缺一不删）：
        1. 已完全并入基线分支（``--merged`` 口径，基线经 resolve_base_branch：
           origin/HEAD → main → master 回退，不以硬编码 main 使 master 基线
           仓库整轮失效）；
        2. tip 提交时间早于宽限期（``worktree.branch_gc.retention_days``）；
        3. 未被任何 worktree checkout（git worktree list 全集判定，宁漏勿误）；
        4. spec 活跃豁免 = ``_branch_protected_by_state`` 在飞引用保护（单一
           来源复用，不复制状态常量）∪ STATE.md 显式活跃状态判定（本 mixin
           ``_BRANCH_GC_ACTIVE_STATUSES`` 静态清单 + ready/_recovery_resume、
           frozen/_frozen_hold 双键旗标条件）。spec 名解析复用
           ``_spec_from_branch`` 口径（其硬编码 ``fenix/`` 前缀，非 fenix
           配置命名空间分支解析失败 → 按宁漏勿误跳过不删）。

        另：被在册 recovery legacy 登记（``_legacy``，宽限期内同分支再登记
        含在内）引用的分支跳过——避免 GC 与 consume_legacy /
        _reclaim_expired_legacy 竞争同一分支，防「续做」降级为从零重派
        （对齐 legacy_registry.py:838 删分支前同 spec 再登记复核先例与
        freeze-stop 保留语义）。

        删除动作只用 ``git branch -d``（MUST NOT ``-D``）：唯一安全硬边界。
        扫描与删除之间的并发变化（新 worktree checkout / rebase 脱离 main）
        由 ``-d`` 拒绝语义兜底——最坏漏删，无误删路径。「同锁内执行」口径：
        GC 挂在启动清扫（cleanup_stale_worktrees）内执行，与清扫共享的
        ``_legacy`` 快照读持 ``_spec_lock_th``（对齐 _reclaim_expired_legacy
        的持锁读口径）；git 操作不持锁（低频启动路径 + ``-d`` 语义兜底竞态）。

        可观测（add-merged-branch-gc 2.4）：有删除时输出结构化日志（删除
        清单、总数、四档跳过计数 + legacy/解析失败/删除失败附加计数）；零
        删除静默（不产日志噪音，跳过计数同静默）；GC 关闭时整个环节跳过
        且无日志。

        Returns: 计数 dict（测试断言用）；GC 关闭返回 None。
        """
        # enabled=false：整个环节跳过且无日志（spec「GC 关闭时零动作」）
        if not self._branch_gc_enabled:
            return None
        now = time.time() if now is None else now
        # 在册 legacy 分支快照（持 _spec_lock_th，与清扫同锁语境）：扫描
        # 期间并发 register_legacy / consume_legacy 的增删不作用于已物化
        # 集合；快照非实时（清扫期间新登记的分支不在集合内），竞态兜底
        # 仍是 ``-d`` 语义（最坏漏删）。
        with self._spec_lock_th:
            legacy_branches = {
                rec.get("branch")
                for rec in list(self._legacy.values())
                if isinstance(rec, dict)
            } - {None, ""}
        # 前缀家族（tasks 2.1）：实现/验证分支前缀并集——创建端 fenix ∪
        # 配置 implement_branch_prefix（验证分支 fenix/verify-* 被 fenix/
        # 覆盖），与既有清扫分支删除的命名空间并集同口径（stale_sweep
        # 「框架归属校验」段）。快照：for-each-ref 一次取全部分支名与 tip
        # 提交时间，物化后删除不再作用于正在扫描的流（边扫边删防护）。
        prefixes = {f"{p}/" for p in ({"fenix", self._implement_branch_prefix or "fenix"})}
        snap = subprocess.run(
            [
                "git", "-C", str(self.project_root),
                "for-each-ref",
                # lstrip=2 自 refs/heads 命名空间取短名，不用 refname:short：
                # 仓库存在与分支同名的 tag 时 short 名被消歧成 heads/<branch>，
                # prefixes 前缀判定失配 → 该分支既不计数也不进删除面，静默
                # 滞留（code-review item 78ededb3fc65，与 queries
                # find_branches_by_spec 2ab250db7a00 同源口径）。无同名 tag
                # 时两字段输出逐字相同、零行为漂移。
                "--format=%(refname:lstrip=2)%09%(committerdate:unix)",
                "refs/heads/",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=self._BRANCH_GC_GIT_TIMEOUT_SECONDS,
        )
        if snap.returncode != 0:
            raise RuntimeError(
                f"branch GC for-each-ref failed: {(snap.stderr or '').strip()[:200]}"
            )
        tip_ts: dict = {}
        for line in snap.stdout.splitlines():
            name, _, ts_raw = line.partition("\t")
            if not name:
                continue
            try:
                tip_ts[name] = int(ts_raw.strip())
            except ValueError:
                # tip 时间不可解析（异常 ref 形态）：保守按「宽限期内」处理
                tip_ts[name] = None
        # 合并判定基线（design 决策 2）：既有 resolve_base_branch 单点。
        base = resolve_base_branch(self.project_root)
        merged_res = subprocess.run(
            [
                "git", "-C", str(self.project_root),
                # refs/heads 显式限定：--merged 的基线 rev 表达式若用裸短
                # 名走 DWIM 解析序 refs/tags 先于 refs/heads，同名 tag 遮
                # 蔽基线分支令 merged 集与分支 tip 实际合并状态脱节（item
                # c427a61e7120；与 queries.py e15c05dd4ab5 / 2ab250db7a00
                # 分支侧同源口径）。resolve_base_branch 探测成功路径已按
                # refs/heads/<name> 校验本地存在，显式限定不引入新失败面；
                # fallback 基线名下无本地分支时此处非零退出走 GC 整体异常
                # 兜底（保守不删，与 -d 拒绝语义同向）。
                "for-each-ref", f"--merged=refs/heads/{base}",
                # lstrip=2 取短名（code-review item 78ededb3fc65）：理由同
                # 上方 snap 采集点——同名 tag 并存时 short 名消歧致 merged
                # 集成员名与 tip 快照失配；两处采集点同步 lstrip=2，分支名
                # 口径恒一致（与 queries 侧同源）。
                "--format=%(refname:lstrip=2)",
                "refs/heads/",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=self._BRANCH_GC_GIT_TIMEOUT_SECONDS,
        )
        if merged_res.returncode != 0:
            raise RuntimeError(
                f"branch GC --merged scan failed: {(merged_res.stderr or '').strip()[:200]}"
            )
        merged = {ln.strip() for ln in merged_res.stdout.splitlines() if ln.strip()}
        # worktree 占用全集（宁漏勿误：git 注册的全部 checkout，含管理器
        # 未登记的 carrier）。git 自身亦拒绝删除被 checkout 的分支，此处
        # 预检只为跳过计数与减少无效删除尝试。porcelain 渲染解析统一走
        # queries.parse_worktree_porcelain（code-review item 5a95e5fdb8a7
        # 单源化）：本采集点只保留「分支名集合」投影，detached
        # （branch=None）不计。
        wt_res = subprocess.run(
            [
                "git", "-C", str(self.project_root),
                # -c core.quotePath=false：对齐 mergeback._worktree_name_branch_pairs
                # 等包内同型采集点（item 86475b8c092e 先例）。本投影只取分支
                # 名（quotePath 不作用于 branch 行）无正确性影响，统一参数
                # 形态避免同型采集点口径漂移（code-review item 5666418a4b2d）。
                "-c", "core.quotePath=false",
                "worktree", "list", "--porcelain",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=self._BRANCH_GC_GIT_TIMEOUT_SECONDS,
        )
        checked_out: set = set()
        if wt_res.returncode == 0:
            checked_out = {
                branch
                for _wt_path, branch in parse_worktree_porcelain(wt_res.stdout)
                if branch
            }
        # STATE 条目单次读取（守卫 (ii) 用）：None（不可解析）时全部分支
        # 由守卫 (i) 的「STATE 不可解析 → 保守保留」兜住，不在此放行。
        states = self._read_state_entries()
        cutoff = now - self._branch_gc_retention_days * 86400
        deleted: list = []
        failed: list = []
        n_unmerged = n_grace = n_active = n_worktree = 0
        n_legacy = n_unparseable = 0
        # preservation 引用未就位而保守保留的分支数（就位门跳过计数）
        n_pres_gap = 0
        # 逐条判定（物化快照后迭代；名称排序保证日志/删除次序确定性）
        for branch in sorted(tip_ts):
            if not any(branch.startswith(p) for p in prefixes):
                continue
            if branch not in merged:
                # 未合并分支永不进入删除（-d 语义 + 扫描阶段即排除），只计数
                n_unmerged += 1
                continue
            ts = tip_ts.get(branch)
            if ts is None or ts >= cutoff:
                # tip 时间缺失/不可解析保守并入宽限期内（宁漏勿误）
                n_grace += 1
                continue
            if branch in checked_out:
                n_worktree += 1
                continue
            spec = self._spec_from_branch(branch)
            if not spec:
                # 解析失败（含非 fenix 配置命名空间）：一律跳过不删
                n_unparseable += 1
                continue
            # 守卫 (ii)：STATE.md 显式活跃状态（含 ready/_recovery_resume、
            # frozen/_frozen_hold 双键旗标条件）。判定本体收敛到
            # _gc_spec_state_kept 单点（preservation 引用清理复用同判定，
            # evo-impl-worktree-preservation-refs 2.1 合并守卫不另起炉灶）。
            spec = self._resolve_verify_prefix_spec(branch, spec, states)
            entry = states.get(spec) if isinstance(states, dict) else None
            if self._gc_spec_state_kept(entry):
                n_active += 1
                continue
            if branch in legacy_branches:
                # 在册 legacy 登记引用：删除留给 legacy 兜底回收链按其既定
                # 口径执行（GC 与 consume/_reclaim 竞争规避）
                n_legacy += 1
                continue
            # 守卫 (i)：在飞引用保护（单一来源复用）。传入循环前的 states
            # 快照，避免逐分支重复解析 STATE（整轮 GC 至多解析一次）。
            # STATE 不可解析（states=None）时不进守卫、直接保守保留：None
            # 在守卫侧兼作「未传快照」缺省哨兵，原样传入会对每个分支各自
            # 重新读取/解析 STATE.md（N 倍 IO + 逐分支重复告警）；此处短路
            # 与守卫内「STATE 不可解析 → 保守保留」同文案同语义，故 GC
            # 不会在 STATE 异常窗口内误删。
            if states is None:
                kept, reason = True, "STATE 不可解析，保守保留"
            else:
                kept, reason = self._branch_protected_by_state(branch, states)
            if kept:
                n_active += 1
                continue
            # ── preservation 引用就位门（evo-impl-worktree-preservation-refs
            # 2.1）──删除终态分支前校验 refs/preservation/<run_id> 覆盖分支
            # tip（就位口径 = 引用 --contains tip）；缺失就地以 tip 补写
            # （update-ref 幂等），已存在但不含 tip（陈旧快照、tip 后移）时
            # 保守保留分支——引用未就位 MUST NOT 删除，宁漏勿误。
            ref_ok, ref_reason = self._ensure_preservation_ref_for_branch(branch)
            if not ref_ok:
                n_pres_gap += 1
                self.logger.warning(
                    "worktree_manager",
                    f"Skip branch GC delete for '{branch}' — preservation "
                    f"ref not in place: {ref_reason}",
                )
                continue
            # 删除动作：只用 -d（绝不 -D）。并发 checkout/脱离 main 时 git
            # 拒绝，记录明细后继续其余分支，不中断清扫轮。
            # 逐分支异常隔离（与 legacy_registry._physically_reclaim_legacy
            # 的 per-step 容错同口径）：TimeoutExpired / OSError 也不得中断
            # 剩余分支——GC 仅由 daemon 启动路径执行一次，单分支瞬时异常
            # 短路会让整轮 GC 对本 daemon 生命周期静默失效。
            try:
                del_res = subprocess.run(
                    ["git", "-C", str(self.project_root), "branch", "-d", branch],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=self._BRANCH_GC_GIT_TIMEOUT_SECONDS,
                )
            except (subprocess.SubprocessError, OSError) as e:
                failed.append(branch)
                self.logger.warning(
                    "worktree_manager",
                    f"Branch GC delete failed (non-blocking): '{branch}' — "
                    f"{str(e)[:200]}",
                )
                continue
            if del_res.returncode != 0:
                failed.append(branch)
                self.logger.warning(
                    "worktree_manager",
                    f"Branch GC delete failed (non-blocking): '{branch}' — "
                    f"{(del_res.stderr or '').strip()[:200]}",
                )
            else:
                deleted.append(branch)
        # ── preservation 引用终态清理（evo-impl-worktree-preservation-refs
        # 2.1）──spec 终态且引用写入时刻超宽限期后删除引用；冻结在途/活跃
        # spec 与分支 GC 同守卫链豁免。挂载于分支 GC 尾部同轮执行（无新增
        # 调度面），non-blocking 同口径：失败降级 WARNING，不阻塞分支 GC。
        try:
            pres_stats = self._gc_preservation_refs(
                states=states, cutoff=cutoff,
            )
        except Exception as e:
            self.logger.warning(
                "worktree_manager",
                f"Preservation ref GC failed (non-blocking): {e}",
            )
            pres_stats = {}
        pres_deleted = pres_stats.get("preservation_deleted", [])
        if not deleted and not pres_deleted:
            # 零删除静默：不产日志噪音（跳过计数同静默）
            return {
                "deleted": [], "failed": failed, "unmerged": n_unmerged,
                "grace_period": n_grace, "active_spec": n_active,
                "worktree_checkout": n_worktree, "legacy": n_legacy,
                "unparseable": n_unparseable, "preservation_gap": n_pres_gap,
                "base_branch": base, **pres_stats,
            }
        self.logger.info(
            "worktree_manager",
            f"Merged branch GC completed: deleted={len(deleted)} "
            f"branches=[{', '.join(deleted)}]; skipped: unmerged={n_unmerged} "
            f"grace_period={n_grace} active_spec={n_active} "
            f"worktree_checkout={n_worktree} legacy={n_legacy} "
            f"unparseable={n_unparseable} preservation_gap={n_pres_gap}; "
            f"delete_failed={len(failed)}; preservation refs deleted="
            f"{len(pres_deleted)} refs=[{', '.join(pres_deleted)}] "
            f"(base={base}, retention_days={self._branch_gc_retention_days})",
        )
        return {
            "deleted": deleted, "failed": failed, "unmerged": n_unmerged,
            "grace_period": n_grace, "active_spec": n_active,
            "worktree_checkout": n_worktree, "legacy": n_legacy,
            "unparseable": n_unparseable, "preservation_gap": n_pres_gap,
            "base_branch": base, **pres_stats,
        }

    @staticmethod
    def _gc_spec_state_kept(entry) -> bool:
        """STATE 条目的分支 GC 活跃/冻结豁免判定（守卫 (ii) 判定单点）。

        收敛自 ``_gc_merged_branches`` 内联三段（evo-impl-worktree-
        preservation-refs 2.1 合并判定约定）：活跃静态清单命中、ready 带
        ``_recovery_resume``、``frozen``+``_frozen_hold`` 双键齐备（冻结
        待人工裁决在途）任一命中即豁免。非 dict 条目一律不豁免。

        冻结豁免不设 status 门（code-review item 0fef0bef6eec）：双键即 R1
        「冻结即保管的在册登记」，与 worktree/legacy 清扫守卫
        ``_spec_frozen_hold_kept`` 同口径——解冻前 MUST NOT 删，删除即把
        续做降级为从零重派。冻结流程恒产 blocked（freeze_spec /
        freeze_for_human 恒写 BLOCKED、mark_frozen_hold 保持不改），无门
        形态只多覆盖条目被手工/外部编辑成非 blocked 双键的场合，方向保守。
        """
        if not isinstance(entry, dict):
            return False
        status = entry.get("status", "")
        if status in G7StaleSweepMixin._BRANCH_GC_ACTIVE_STATUSES:
            return True
        if status == "ready" and entry.get("_recovery_resume"):
            return True
        if entry.get("frozen") and entry.get("_frozen_hold"):
            # 冻结豁免无 status 门：与 _spec_frozen_hold_kept 同款双键判定
            # （code-review item 0fef0bef6eec），口径见上方 docstring。
            return True
        return False

    def _resolve_verify_prefix_spec(self, branch: str, spec: Optional[str],
                                    states) -> Optional[str]:
        """verify- 前缀归属歧义消解（_gc_preservation_refs 同款口径）。

        ``_spec_from_branch`` 按验证分支语义无条件剥 ``verify-``，spec 名
        自身以 ``verify-`` 开头时其实现分支被误归属为 ``<spec>``：默认
        候选非活跃且 ``verify-<spec>`` 整体候选在 STATE 在册时改判整体
        候选；默认候选活跃、双方均不在册、states 非 dict 时维持默认。
        """
        if not (spec and isinstance(states, dict)):
            return spec
        parts = branch.rsplit("-", 1)
        if (len(parts) != 2 or not parts[1].isdigit()
                or not parts[0].startswith("verify-")):
            return spec
        alt_spec = parts[0]
        if (alt_spec and alt_spec != spec
                and not self._gc_spec_state_kept(states.get(spec))
                and states.get(alt_spec) is not None):
            return alt_spec
        return spec

    def _preservation_ref_for_branch(self, branch: str) -> Optional[str]:
        """fenix/<run_id> 分支 → 对应 preservation 引用全名；非 fenix 命名
        空间或 run_id 含段内 ``/``（非框架形态）返回 None。"""
        if not branch or not branch.startswith("fenix/"):
            return None
        run_id = branch[len("fenix/"):]
        if not run_id or "/" in run_id or run_id.startswith("."):
            return None
        return f"{_PRESERVATION_REF_PREFIX}{run_id}"

    def _ensure_preservation_ref_for_branch(self, branch: str) -> tuple:
        """删除终态分支前的 preservation 引用就位校验（含就地补写）。

        就位口径（SPEC 2.1）：引用存在且 ``--contains`` 分支 tip
        （``merge-base --is-ancestor tip ref`` 等价口径）。引用缺失就地以
        tip 补写（update-ref 幂等，clean 快照缺失的兜底自愈）；已存在但不
        含 tip（陈旧快照、tip 后移）时保守返回 False——覆盖既有引用会孤儿化
        其快照 commit，宁保留分支交下轮清扫也不丢内容。

        Returns: (ok, reason)；False 时 reason 供保守保留日志引用。
        """
        ref = self._preservation_ref_for_branch(branch)
        if not ref:
            return False, "non-fenix branch namespace, no preservation ref"
        try:
            tip_res = subprocess.run(
                ["git", "-C", str(self.project_root), "rev-parse", "--verify",
                 "--quiet", f"refs/heads/{branch}"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self._BRANCH_GC_GIT_TIMEOUT_SECONDS,
            )
        except (subprocess.TimeoutExpired, OSError) as e:
            return False, f"tip probe failed: {str(e)[:200]}"
        if tip_res.returncode != 0 or not tip_res.stdout.strip():
            return False, (
                (tip_res.stderr or "").strip()[:200]
                or "branch tip unresolvable"
            )
        tip = tip_res.stdout.strip()
        try:
            ref_res = subprocess.run(
                ["git", "-C", str(self.project_root), "rev-parse", "--verify",
                 "--quiet", ref],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self._BRANCH_GC_GIT_TIMEOUT_SECONDS,
            )
            if ref_res.returncode == 0 and ref_res.stdout.strip():
                mb = subprocess.run(
                    ["git", "-C", str(self.project_root), "merge-base",
                     "--is-ancestor", tip, ref_res.stdout.strip()],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=self._BRANCH_GC_GIT_TIMEOUT_SECONDS,
                )
                if mb.returncode == 0:
                    return True, "preservation ref covers branch tip"
                if mb.returncode == 1:
                    return False, (
                        "ref exists but does not contain branch tip "
                        "(stale snapshot), keep branch to avoid orphaning it"
                    )
                return False, (
                    (mb.stderr or "").strip()[:200]
                    or "merge-base probe failed"
                )
            upd = subprocess.run(
                ["git", "-C", str(self.project_root), "update-ref", ref, tip],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self._BRANCH_GC_GIT_TIMEOUT_SECONDS,
            )
        except (subprocess.TimeoutExpired, OSError) as e:
            return False, f"preservation ref probe/write failed: {str(e)[:200]}"
        if upd.returncode != 0:
            return False, (
                (upd.stderr or "").strip()[:200]
                or f"update-ref failed rc={upd.returncode}"
            )
        return True, "preservation ref written from branch tip"

    def _gc_preservation_refs(
        self, states, cutoff: float,
    ) -> dict:
        """preservation 引用终态清理（evo-impl-worktree-preservation-refs 2.1）。

        终态口径：spec 解析（复用 ``_spec_from_branch``，对
        ``fenix/<run_id>`` 回推）后经分支 GC 同一守卫链判定（活跃静态清单 /
        ready+_recovery_resume / frozen+_frozen_hold 双键齐备任一命中即保留，
        冻结待人工裁决在途 MUST NOT 删）；spec 落在活跃守卫集合**之外**即入
        删除面（``_gc_spec_state_kept`` 返回 False——done / pushed 等终态、
        已归档无条目，以及 drafted 等非活跃状态，与分支 GC 守卫 (ii) 删除面
        同一口径），且引用写入时刻超宽限期（与分支 GC 同 cutoff：
        ``retention_days``）后删除——交付已被消费或显式放弃留痕后仓库不留
        长期悬挂引用。

        宽限期时钟只用**引用写入时刻**（loose ref 文件 mtime），不用所指
        commit 时刻：快照 commit 的 parent 链住旧 tip，commit 时刻可远早于
        引用写入时刻（就地补写场景补的是分支 tip，tip 提交时间与引用就位
        时刻之差无界），按 commit 时刻计会把刚写好的引用立即判超期——本轮
        清扫刚就位的引用必须至少存活一个宽限期。loose 文件缺失/不可读
        （``git gc`` 默认 packrefs=true 会 pack-refs --all 把引用打进
        packed-refs 并移除 loose 文件，或 stat 异常）时**不以 commit 时刻
        充当写入时钟**、一律按宽限期内保守保留跳过本轮（宁漏勿误，交下轮
        复核；packed 引用长期无 loose 形态则持续保留，属可接受成本）。
        loose 路径由 common gitdir + 枚举 refname 全名直拼（前缀来自
        ``_PRESERVATION_REF_PREFIX`` 过滤），无字面量重拼面。

        Returns: {preservation_deleted: [refname...], preservation_active: n,
        preservation_frozen: n, preservation_grace: n, preservation_unparseable: n,
        preservation_delete_failed: n}。
        """
        res = subprocess.run(
            [
                "git", "-C", str(self.project_root),
                "for-each-ref",
                "--format=%(refname)",
                _PRESERVATION_REF_PREFIX,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=self._BRANCH_GC_GIT_TIMEOUT_SECONDS,
        )
        if res.returncode != 0:
            raise RuntimeError(
                "preservation ref for-each-ref failed: "
                f"{(res.stderr or '').strip()[:200]}"
            )
        # loose ref 文件定位基准：common gitdir（project_root/.git 为常规主
        # 仓库形态；探测失败回退 .git 直拼，仅影响宽限期时钟读数、不影响判定
        # 保守方向——stat 失败按宽限期内保守保留）。
        common_dir = ""
        try:
            cd_res = subprocess.run(
                ["git", "-C", str(self.project_root), "rev-parse",
                 "--git-common-dir"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self._BRANCH_GC_GIT_TIMEOUT_SECONDS,
            )
            if cd_res.returncode == 0 and cd_res.stdout.strip():
                cd = Path(cd_res.stdout.strip())
                common_dir = str(cd if cd.is_absolute() else self.project_root / cd)
        except (subprocess.TimeoutExpired, OSError):
            pass
        cd_base = Path(common_dir) if common_dir else self.project_root / ".git"
        deleted_refs: list = []
        n_active = n_frozen = n_grace = n_unparseable = n_ref_del_fail = 0
        for line in res.stdout.splitlines():
            refname = line
            if not refname.startswith(_PRESERVATION_REF_PREFIX):
                continue
            run_id = refname[len(_PRESERVATION_REF_PREFIX):]
            spec = self._spec_from_branch(f"fenix/{run_id}")
            if not spec:
                # 解析失败（外部注入形态引用）：保守保留不删
                n_unparseable += 1
                continue
            # verify- 开头 spec 名的归属歧义消解（code-review b06a0254b67a）：
            # _spec_from_branch 按验证分支语义无条件剥 ``verify-`` 前缀，
            # spec 名自身以 verify- 开头时其实现分支（fenix/verify-<spec>-<ts>）
            # 与另一 spec <spec> 的验证分支同名同形，默认回推可能把引用归到
            # 错误 spec。以 STATE 实际存在的 spec 名做候选校验：剥离候选
            # <spec> 与整体候选 ``verify-<spec>`` 同时在册且默认候选活跃 →
            # 归属不明，按活跃侧保守保留；仅整体候选在册（或双方在册而默认
            # 候选非活跃）→ 归属改判整体候选，由后续同一守卫链判定（整体
            # 候选亦非活跃时与默认候选同落删除面，改判只为宽限期/冻结豁免
            # 挂对 spec）；双方均不在册（已归档无条目）→ 无论归属哪个候选
            # 都落在删除面，按默认回推继续。states 非 dict（不可解析）时
            # 不消解——下游守卫已对 None 保守保留整条引用。
            parts = run_id.rsplit("-", 1)
            if (
                len(parts) == 2 and parts[1].isdigit()
                and parts[0].startswith("verify-")
                and isinstance(states, dict)
            ):
                alt_spec = parts[0]
                if alt_spec and alt_spec != spec:
                    default_entry = states.get(spec)
                    if self._gc_spec_state_kept(default_entry):
                        # frozen 判别形态与下方主判定同款：blocked+frozen+
                        # _frozen_hold 计入 n_frozen，其余计入 n_active
                        # （code-review item ed7b5239fcc3：提前豁免此前一律
                        # n_active，冻结在途维度被低估）。
                        if (
                            isinstance(default_entry, dict)
                            and default_entry.get("status") == "blocked"
                            and default_entry.get("frozen")
                            and default_entry.get("_frozen_hold")
                        ):
                            n_frozen += 1
                        else:
                            n_active += 1
                        continue
                    if states.get(alt_spec) is not None:
                        spec = alt_spec
            entry = states.get(spec) if isinstance(states, dict) else None
            if states is None:
                # STATE 不可解析：与分支 GC 守卫 (i) 同款保守保留
                n_active += 1
                continue
            if self._gc_spec_state_kept(entry):
                if (
                    isinstance(entry, dict)
                    and entry.get("status") == "blocked"
                    and entry.get("frozen")
                    and entry.get("_frozen_hold")
                ):
                    n_frozen += 1
                else:
                    n_active += 1
                continue
            # 宽限期：引用写入时刻超 cutoff 才可删。写入时刻时钟只取 loose
            # ref 文件 mtime；loose 路径 = common gitdir + 枚举 refname 全名
            # （for-each-ref 过滤已保证 refs/preservation/ 前缀，refname 本身
            # 即 loose 相对路径，无字面量重拼）。loose 缺失/不可读（git gc
            # 默认 packrefs 会把引用打进 packed-refs 并移除 loose 文件，或
            # stat 异常）时不以 commit 时刻充当写入时钟——committerdate 与
            # 引用写入时刻之差无界（就地补写锚的是分支 tip，tip 提交可远早
            # 于引用就位），按它计时会出现引用刚补写即被判超期删除、对应
            # commit 继而被 git gc 清理；一律按宽限期内保守保留（宁漏勿误），
            # 待其以 loose 形态可读后再计时。
            ref_file = cd_base / refname
            try:
                ref_mtime = ref_file.stat().st_mtime
            except OSError:
                n_grace += 1
                continue
            if ref_mtime >= cutoff:
                n_grace += 1
                continue
            try:
                del_res = subprocess.run(
                    ["git", "-C", str(self.project_root), "update-ref", "-d",
                     refname],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=self._BRANCH_GC_GIT_TIMEOUT_SECONDS,
                )
            except (subprocess.SubprocessError, OSError) as e:
                n_ref_del_fail += 1
                self.logger.warning(
                    "worktree_manager",
                    f"Preservation ref delete failed (non-blocking): "
                    f"'{refname}' — {str(e)[:200]}",
                )
                continue
            if del_res.returncode != 0:
                n_ref_del_fail += 1
                self.logger.warning(
                    "worktree_manager",
                    f"Preservation ref delete failed (non-blocking): "
                    f"'{refname}' — {(del_res.stderr or '').strip()[:200]}",
                )
            else:
                deleted_refs.append(refname)
        if deleted_refs:
            self.logger.info(
                "worktree_manager",
                f"Preservation ref GC completed: deleted={len(deleted_refs)} "
                f"refs=[{', '.join(deleted_refs)}]; kept: active={n_active} "
                f"frozen_in_flight={n_frozen} grace_period={n_grace} "
                f"unparseable={n_unparseable}; delete_failed={n_ref_del_fail}",
            )
        return {
            "preservation_deleted": deleted_refs,
            "preservation_active": n_active,
            "preservation_frozen": n_frozen,
            "preservation_grace": n_grace,
            "preservation_unparseable": n_unparseable,
            "preservation_delete_failed": n_ref_del_fail,
        }

    def cleanup_stale_worktrees(self):
        """启动时全量清理孤儿 worktree：删除所有不在活动集合的目录 + 对应分支 + prune。

        与 shutdown 的 cleanup_orphans 互补：后者清活动集合内残留，本方法清
        上次异常退出遗留的孤儿。失败记 WARNING，不阻塞 daemon 启动。

        锁治理（improve-run-lifecycle-governance D4）：daemon 重启后仍可能有
        孤儿 attempt 进程在某个 worktree 里继续干活，删除其目录会让进程当场
        失去工作区。凡进程表仍能扫到指向该目录的进程，跳过清理并把锁重建
        回内存（保守：宁可不清理，不可误删在用的 worktree）。

        恢复重派遗产（add-recovery-legacy-check D2）：在册遗产 worktree 在宽限期内
        豁免清理（清扫器跳过），直到后继 run 成功 merge（consume_legacy）或宽限期
        超时（_reclaim_expired_legacy 兜底回收）。先触发一次宽限期兜底回收，再扫
        孤儿——宽限期内的遗产保持不动，宽限期外的遗产在此被兜底清除。

        触发时机（code-review item 1ff2715901b2）：本方法仅由 daemon 启动路径
        （fenixd.py start()）调用一次、无周期调度，宽限期兜底回收因此仅在启动时
        生效——长驻 daemon 内新登记的遗产过期后滞留至下次重启才被清除，并非按
        120s 宽限期持续回收（排查磁盘滞留时勿按周期回收预期）。

        已合并分支 GC（add-merged-branch-gc 2.1）：本轮清扫的追加环节，正常
        路径在 worktree 清扫（含收尾 prune）之后执行；两处前置 early-return
        （base_dir 不存在 / 目录扫描 OSError）不吞 GC——分支 GC 不依赖
        base_dir，出口处同样触发（挂载点绕开 early-return，tasks 2.1）。
        non-blocking 口径与清扫其余环节一致（_gc_merged_branches_nonblocking
        内部降级 WARNING，不阻塞 daemon 启动）。
        """
        # 宽限期兜底回收：超时遗产由 sweeper 在此清除并记审计（设计 D2）。
        # non-blocking 承诺（code-review item ea0ba60cd65f）：回收链内的
        # 分支保护判定等异常不得中断启动清扫，与 docstring「失败记 WARNING，
        # 不阻塞 daemon 启动」对齐——降级 WARNING 后继续扫孤儿。
        try:
            self._reclaim_expired_legacy()
        except Exception as e:
            self.logger.warning(
                "worktree_manager",
                f"Legacy grace-period reclaim failed (non-blocking): {e}",
            )
        if not self.base_dir.exists():
            # 分支 GC 不依赖 base_dir：worktree 清扫 early-return 前照常执行
            # （MUST NOT 被静默跳过，add-merged-branch-gc tasks 2.1）
            self._gc_merged_branches_nonblocking()
            return
        # 在册遗产 worktree 名集合（宽限期内豁免）。循环前一次性物化快照
        # （code-review item 19fc3ac92552）：register_legacy / consume_legacy /
        # keep_for_reuse 可在本清扫期间并发增删 _legacy，直接迭代 values() 会
        # 触发 "dictionary changed size during iteration"。已知窗口：快照非实时
        # （并非「实时监控」），清扫期间新登记的遗产目录不在集合内、仍会被本轮
        # 扫掉——后果温和（consume 侧 is_available 判无效回落全新 create，分支
        # 侧另有 _branch_protected_by_state 保护），不在循环内逐目录复核。
        # 非 dict 记录守卫（code-review item 294379129b27）：快照推导在本函数
        # try 保护范围之外，_legacy 混入非 dict 记录时 rec.get 会 AttributeError
        # 直接抛穿 cleanup_stale_worktrees，违背「失败记 WARNING，不阻塞 daemon
        # 启动」承诺（当前写入方均产出 dict，纯防御）。过滤后该记录不获豁免、
        # 照常参与孤儿清扫，与无 worktree_name 的分支模式记录同款兜底语义。
        # 快照读持 _spec_lock_th：口径同 _gc_merged_branches 的 _legacy 持锁读
        # （包内「_legacy 变更单一持锁纪律」，本函数调用链不持本锁，加锁无
        # 重入风险）。
        # 在册 legacy 分支快照（code-review item 727d94fd7f95）：供下方 branch -D
        # 删除段豁免被 _legacy 登记（宽限期内续做锚点）引用的分支——否则同一
        # spec 存在多在册载体时，清扫未豁免载体会 -D 掉 legacy 记录引用的实现
        # 分支，把 consume_legacy 的「续做」降级为从零重派，legacy 保护目的落空。
        # 命中即跳过删除（WARNING 留痕），删除留给 legacy 兜底回收链按既定口径
        # 执行；扫描期间并发 register_legacy / consume_legacy 的增删不作用于已
        # 物化集合，与 GC 路径的保护口径一致。
        # 两集合单次持锁同时物化（code-review item 483346c3076f）：原先两次
        # 独立加锁之间存在 register_legacy / consume_legacy 变更 _legacy 的
        # 窗口，目录豁免集与分支豁免集会取自不同时刻的登记状态；合并为单一
        # 临界区后两快照同刻一致（_legacy 全部变更写点均持同一把
        # _spec_lock_th，临界区内无并发变更可插入）。
        with self._spec_lock_th:
            legacy_names = {
                rec.get("worktree_name")
                for rec in list(self._legacy.values())
                if isinstance(rec, dict)
            }
            legacy_branches = {
                rec.get("branch")
                for rec in list(self._legacy.values())
                if isinstance(rec, dict)
            } - {None, ""}
        # STATE 条目单次读取（code-review item 74139324aa4f）：供下方 branch -D
        # 删除段复用（静态活跃清单守卫 + _branch_protected_by_state 在飞引用
        # 守卫传参共用）——静态清单与 _gc_merged_branches 守卫 (ii) 同条件
        # （_BRANCH_GC_ACTIVE_STATUSES + 同轮 _read_state_entries 快照），整轮清扫
        # 至多解析一次 STATE。None（STATE 不可解析）不在此放行豁免，也不原样
        # 下传两守卫——缺省哨兵语义会令守卫逐目录自行重读 STATE 并重复
        # WARNING（code-review item 8dd2ae9b5855）：冻结保全守卫调用点与
        # 分支处置点各自短路，后者取 _gc_merged_branches 同款「STATE 不可
        # 解析 → 保守保留」文案，保守方向不变。
        state_entries = self._read_state_entries()
        # 迭代前物化列表（sorted）：循环体内会删除 base_dir 的子目录
        # （git worktree remove / shutil.rmtree），边扫边删的目录遍历行为未定义，
        # 物化后删除不再作用于正在扫描的目录流。
        # 二次容错（code-review item ea0ba60cd65f）：exists() 检查后 base_dir
        # 被并发移除时 iterdir 抛 FileNotFoundError/NotADirectoryError，按
        # non-blocking 承诺降级 WARNING、本轮放弃清扫（下轮重启再扫）。
        try:
            stale_dirs = sorted(self.base_dir.iterdir())
        except OSError as e:
            self.logger.warning(
                "worktree_manager",
                f"Stale worktree scan failed (non-blocking): {e}",
            )
            # 分支 GC 不依赖 base_dir 扫描：worktree 清扫 early-return 前
            # 照常执行（MUST NOT 被静默跳过，add-merged-branch-gc tasks 2.1）
            self._gc_merged_branches_nonblocking()
            return
        for wt_dir in stale_dirs:
            if not wt_dir.is_dir() or str(wt_dir) in self._active_worktrees:
                continue
            # 遗产豁免（add-recovery-legacy-check D2）：宽限期内不得清，留给后继 run 收编
            if wt_dir.name in legacy_names:
                self.logger.info(
                    "worktree_manager",
                    f"Skip stale worktree cleanup for '{wt_dir.name}' — "
                    f"registered as recovery legacy (grace period)",
                )
                continue
            spec = self._spec_from_worktree_name(wt_dir.name)
            # 守卫与 spec 解析解耦（a3005d21763e）：活进程在场时无条件跳过清理，
            # 不依赖目录名能解析出 spec——repair- 等未识别前缀同样不得强删
            # （宁可不清理，不可误删在用的 worktree）。
            if self._worktree_has_live_process(wt_dir.name):
                if spec:
                    # 家族感知重建登记（code-review item d5a2f179592c）：daemon
                    # 重启会清空内存态 {spec}:repair 锁（repair_lane
                    # ._claim_repair_site 直写 _spec_locks，不持久化），
                    # repair- 前缀载体经本路径扫出存活时，缺省只登记 impl/
                    # verify 两把错族锁——年轻锁豁免（STALE_LOCK_IDLE_SECONDS，
                    # 约 120s）一过，has_active_worktree 缺省进程/流探针均判
                    # 不出 repair 在飞，错族保护锁被其陈锁链按 spec 前缀全摘、
                    # 派发闸门对在飞 repair 放行同 spec 双 run。按载体目录名
                    # 前缀（词表 queries._WT_NAME_PREFIXES 的 repair 形，同
                    # _spec_from_worktree_name 的 startswith(f"{prefix}-")
                    # 匹配口径）探测到 repair 族即并入重建登记（{spec}:repair
                    # 键 + _lock_since 同步补写），使重建锁与真实持锁者同族、
                    # 家族过滤判活持续保护在飞 repair；impl-/verify- 载体仍走
                    # 缺省两把（族键已覆盖），judge- 等无既有锁键形态的前缀
                    # 不并入。
                    self._register_spec_locks(
                        spec,
                        extra_families=(
                            ("repair",) if wt_dir.name.startswith("repair-") else ()
                        ),
                    )
                    self.logger.warning(
                        "worktree_manager",
                        f"Skip stale worktree cleanup for '{wt_dir.name}' — "
                        f"live process present, lock rebuilt for '{spec}'",
                    )
                else:
                    self.logger.warning(
                        "worktree_manager",
                        f"Skip stale worktree cleanup for '{wt_dir.name}' — "
                        f"live process present, spec unparseable, conservative keep",
                    )
                continue
            if not spec:
                # spec 解析失败（repair- 等非 impl-/verify- 命名）保守跳过清理
                self.logger.warning(
                    "worktree_manager",
                    f"Skip stale worktree cleanup for '{wt_dir.name}' — "
                    f"unrecognized worktree naming, conservative keep",
                )
                continue
            # ── 冻结保全现场守卫（fix-fasttrack-freeze-branch-preservation
            # R3）── spec frozen+_frozen_hold（R1 冻结即保管的在册登记）时整
            # 目录跳过：worktree remove 与下方分支处置一并保留——现场待人工
            # 解冻走 _resolve_preserved_branch 续做，删除即把续做降级为从零
            # 重派（single-app 事故形态：13 个已验证提交随 branch -D 险丢）。
            # 覆盖 keep_for_reuse 登记未生效 / 遗产出册异常等「无遗产豁免」
            # 窗口。复用上方 state_entries 单次快照，零新增锁序（R3）。
            if state_entries is None:
                # STATE 不可解析（code-review item 8dd2ae9b5855）：守卫缺省参数
                # 把 None 当「未传快照」自行重读（逐目录重复 IO + 重复 WARNING），
                # 此处不下传、直接短路；守卫正匹配对不可解析 STATE 本就不放行
                # 豁免（states 非 dict → (False, "")），稳态行为不变，与
                # _gc_merged_branches 的「STATE 不可解析 → 保守保留」单次快照
                # 处置同口径。
                frozen_kept, frozen_reason = False, ""
            else:
                frozen_kept, frozen_reason = self._spec_frozen_hold_kept(
                    spec, states=state_entries
                )
            if frozen_kept:
                self.logger.warning(
                    "worktree_manager",
                    f"Skip stale worktree cleanup for '{wt_dir.name}' — "
                    f"{frozen_reason}，worktree 与分支保留待解冻续做",
                )
                continue
            # pgrep 失效窗的二次确认（code-review item 51b88016057c）：_worktree_
            # has_live_process 在 pgrep 不可用/超时时按无进程返回 False，此处
            # 无法区分「真无进程」与「探针故障」——删除前复核 run 流新鲜度，
            # 仍在活动窗口内的目录本轮跳过（对齐 has_active_worktree /
            # refresh_locks 的 mtime 兜底与 _pgrep_spec_process docstring 的
            # 「调用方以 run 流新鲜度做二次确认」约定；宁可不清理，不可误删在用）。
            # 家族限定（code-review item 98fa0b97fbda，同步 locks 层 item
            # 216784713669 已固化的 refresh_locks 家族过滤口径）：按目录名前缀
            # 解析本目录家族（impl- → ("impl",)、verify- → ("verify",)、
            # repair- → ("repair",)），只考察本族 run 流的新鲜度——同 spec
            # 他族流仍在增长不再庇护本族孤儿目录（cleanup_stale_worktrees 仅
            # daemon 启动路径执行，spec 粒度误庇护会滞留整个 daemon 生命周期）。
            # repair 族纳入（code-review item 9282b8bf6b89）：repair 载体
            # （换壳态 repair-<spec>-<ts>）与其 run 流 repair-<spec>-<ts>.jsonl
            # 同族（locks._lock_family_prefix 单独映射 "repair"；
            # run_files.RUN_ID_AGENT_PREFIXES 的 repair- 前缀同证），此前
            # repair- 载体落入 family=None 分支、复核只按缺省 impl/verify 两族，
            # pgrep 失效窗（_worktree_has_live_process 对探针故障静默判无进程）
            # 内在飞 repair 的流新鲜度不参与复核、目录被 remove --force 误删
            # ——现按 refresh_locks / has_active_worktree 的 repair 族补扫同
            # 口径（prefixes=("repair",)）并入，探测取本函数上方 d5a2f179592c
            # 段同款 startswith("repair-") 形。judge- 等其余词表前缀
            # （_spec_from_worktree_name 词表可解析但无对应流家族）退回 spec
            # 粒度保守判活，同 refresh_locks 键解析不出 agent_type 的回退纪律：
            # 宁多留不误删。
            family = next(
                (
                    p
                    for p in ("impl", "verify", "repair")
                    if wt_dir.name.startswith(f"{p}-")
                ),
                None,
            )
            if family is not None:
                newest_mtime = self._latest_stream_mtime(spec, prefixes=(family,))
            else:
                newest_mtime = self._latest_stream_mtime(spec)
            if (
                newest_mtime is not None
                and time.time() - newest_mtime < STALE_LOCK_IDLE_SECONDS
            ):
                self.logger.warning(
                    "worktree_manager",
                    f"Skip stale worktree cleanup for '{wt_dir.name}' — run stream "
                    f"fresh in pgrep-unavailable window, conservative keep",
                )
                continue
            self._cleanup_stale_worktree_dir(wt_dir, state_entries, legacy_branches)

        # 收尾 prune 同样不得抛穿（297556cff10d）：与循环体一致降级 WARNING，
        # 不阻塞 daemon 启动清扫。
        try:
            prune_res = subprocess.run(
                ["git", "-C", str(self.project_root), "worktree", "prune"],
                capture_output=True,
                text=True,
                # 显式 UTF-8 + errors="replace"（对齐 repair_site.py 惯例）：
                # text=True 缺省按 locale 解码，非 UTF-8 locale 下非 ASCII 输出
                # （本地化报错/含中文路径的 worktree 名）抛 UnicodeDecodeError
                # （ValueError 子类），不被下方 except 元组接住会抛穿收尾清理；
                # 固化编码后解码不再抛错，守卫元组维持原样即可。
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
            if prune_res.returncode != 0:
                # 非零退出同样留痕（引用锁、.git/worktrees 残留锁冲突等会令
                # 陈旧注册静默残留且无下游信号兜底），对齐
                # legacy_registry._physically_reclaim_legacy 的 prune
                # returncode 检查 + WARNING 口径，兑现上方注释声明。
                self.logger.warning(
                    "worktree_manager",
                    f"Final worktree prune failed (non-blocking): "
                    f"{(prune_res.stderr or '').strip()[:200]}",
                )
        except (subprocess.TimeoutExpired, OSError) as e:
            self.logger.warning(
                "worktree_manager",
                f"Final worktree prune failed (non-blocking): {e}",
            )
        # ── 已合并分支 GC（add-merged-branch-gc 2.1）─────────────────────
        # worktree 清扫（含收尾 prune）完成后的追加环节：同一次启动清扫、
        # 同锁语境（_gc_merged_branches 的 _legacy 快照读持 _spec_lock_th）。
        # 异常经 _gc_merged_branches_nonblocking 降级 WARNING，不阻塞启动。
        self._gc_merged_branches_nonblocking()

    def _cleanup_stale_worktree_dir(
        self, wt_dir: Path, state_entries: Optional[dict], legacy_branches: set
    ) -> None:
        """单目录陈旧 worktree 清理（收敛自 cleanup_stale_worktrees 内联段，
        code-review item 6d58c6aa0552）：调用方主循环各守卫（在飞进程、命名
        解析、冻结保全、run 流新鲜度）通过后进入，本方法负责杀残留子进程 →
        解析 HEAD 分支 → 快照留档 → worktree remove（失败降级 rmtree +
        prune）→ 残留复核 → 分支处置（委托 _dispose_stale_branch）。逐目录
        容错口径不变：异常在本方法内降级 WARNING，不中断其余孤儿目录清理
        与收尾 prune。

        ``wt_dir`` 与 ``state_entries`` / ``legacy_branches``（主循环循环前
        物化的单次快照）显式传参，无闭包耦合。
        """
        self.logger.info("worktree_manager", f"Cleaning up stale worktree: {wt_dir}")
        try:
            # 无 agent 存活才走到这里：一并清掉残留测试子进程（dev-server 孤儿），
            # 避免删目录后留下 cwd 失效的永生进程。杀残留移入 try（code-review
            # item 76b5aa0c583d，对齐 cleanup_orphans 的 5f3dee9b3ef8 整改口径）：
            # 未预期异常不再穿出 for 循环中断剩余孤儿目录清理与收尾 prune，落到
            # 下方 except 降级 WARNING 后继续下一目录，与 docstring「失败记
            # WARNING，不阻塞」的逐目录容错口径一致。
            self._kill_worktree_strays(wt_dir.name)
            branch = None
            br = subprocess.run(
                ["git", "-C", str(wt_dir), "rev-parse", "--abbrev-ref", "HEAD"],
                capture_output=True,
                text=True,
                # 显式 UTF-8（对齐 repair_site.py 惯例）：text=True 缺省按
                # locale 解码，非 UTF-8 locale 下非 ASCII 输出抛
                # UnicodeDecodeError，中断本应可完成的清理。
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
            if br.returncode == 0:
                branch = br.stdout.strip()
            # 硬删前留档（lifecycle D2 同款约定）：本路径清的恰是上次异常
            # 退出遗留、最可能携带未提交现场的孤儿，删前必须快照留档，
            # 消灭「先删后查」取证盲区；失败降级 WARNING，不阻塞删除。
            self._snapshot_dirty_worktree(wt_dir, branch or None)
            res = subprocess.run(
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
                # 显式 UTF-8（对齐 repair_site.py 惯例），理由同上
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            if res.returncode != 0:
                # remove 失败先留痕（5e6b1e0ed934）：与同函数分支删除失败
                # / prune 失败同款 WARNING 口径——降级 rmtree 前记录 git 侧
                # 拒绝原因，避免「删不掉也不留痕」的清扫观测盲区。
                self.logger.warning(
                    "worktree_manager",
                    f"Stale worktree remove failed (non-blocking), "
                    f"falling back to rmtree: '{wt_dir}' — {res.stderr.strip()}",
                )
                # rmtree 兜底 + 残留复核留痕（code-review item cf1e1e8dde6e）：
                # 收敛到 cleanup/cleanup_orphans 共用的模块级辅助（同 lifecycle
                # 两处先例），残留时 WARNING 留痕、目录保留交下轮清扫。延迟
                # 导入对齐本模块 StateParser 惯例。
                from core.worktree_manager.lifecycle import (
                    _rmtree_with_residual_warning,
                )

                _rmtree_with_residual_warning(self.logger, wt_dir, "Stale worktree")
                # 兜底删除后先清注册再删分支（69bc35ca6e4c）：rmtree 只删目录
                # 不清 git 注册，陈旧注册仍 checkout 该分支会令下方 branch -D
                # 被 git 拒绝——对齐 lifecycle.cleanup() 先 prune 再 -D 的次序；
                # 收尾 prune 虽能清注册但目录已消失、分支无重试入口即残留。
                # prune 自身不得抛穿（code-review item 818b8da2477f）：对齐
                # 下方收尾 prune 的专属 except + WARNING + returncode 检查
                # 降级口径——TimeoutExpired/OSError 穿出到逐目录
                # except Exception 会整体跳过本目录剩余分支处置段（在飞
                # 引用保护复核与 branch -D 判定），而本清扫仅 daemon 启动
                # 执行一次、分支将滞留至下次重启。失败方向保守：注册未清
                # 则下方 branch -D 被 git 拒绝、分支保留交下轮清扫。
                try:
                    prune_res = subprocess.run(
                        ["git", "-C", str(self.project_root), "worktree", "prune"],
                        capture_output=True,
                        text=True,
                        # 显式 UTF-8 + errors="replace"（对齐收尾 prune 惯例，
                        # 理由同其注释：locale 缺省解码可抛 UnicodeDecodeError）
                        encoding="utf-8",
                        errors="replace",
                        timeout=10,
                    )
                    if prune_res.returncode != 0:
                        self.logger.warning(
                            "worktree_manager",
                            f"Post-rmtree worktree prune failed (non-blocking): "
                            f"{(prune_res.stderr or '').strip()[:200]}",
                        )
                except (subprocess.TimeoutExpired, OSError) as e:
                    self.logger.warning(
                        "worktree_manager",
                        f"Post-rmtree worktree prune failed (non-blocking): {e}",
                    )
            # 分支处置前复核目录残留（code-review item 9cc41ea4f6dc）：
            # remove 失败且 rmtree 兜底也失败时目录仍在（_rmtree_with_
            # residual_warning 只 WARNING 留痕、无返回值，目录按约定保留
            # 交下轮清扫），此时若继续下行，对未被 STATE/legacy 保护的
            # 分支执行的却是不可逆 branch -D——残留目录变成丢失分支的
            # 孤儿载体（提交未并入基线只余 reflog 可寻），与上方「目录
            # 保留交下轮清扫」声明及「宁可不清理，不可误删」保守口径
            # 矛盾。目录仍在即跳过本目录的分支处置（含在飞引用保护——
            # 保留分支无需豁免判定），目录与分支一并留待下轮清扫重试；
            # 正常路径目录已删、exists() 恒 False，不改变既有行为。
            if wt_dir.exists():
                self.logger.warning(
                    "worktree_manager",
                    f"Skip stale branch disposal for '{wt_dir.name}' — "
                    f"worktree dir still present after remove/rmtree "
                    f"fallback, dir and branch kept together for next sweep",
                )
                return
            self._dispose_stale_branch(branch, wt_dir, state_entries, legacy_branches)
        except Exception as e:
            self.logger.warning("worktree_manager", f"Stale worktree cleanup failed: {e}")

    def _dispose_stale_branch(
        self, branch: str, wt_dir: Path, state_entries: Optional[dict],
        legacy_branches: set,
    ) -> None:
        """陈旧 worktree 的分支处置判定链（收敛自 cleanup_stale_worktrees
        内联段，code-review item 6d58c6aa0552）。前置：worktree 目录已物理
        删除、或残留复核确认保留（后者已提前 return，不会进入本方法）。
        判定链顺序：在飞引用保护 → 静态活跃清单补位 → 在册 legacy 豁免 →
        fenix/ 命名空间门 → preservation 就位门 → branch -D；detached HEAD
        与 rev-parse 失败两旁路仅 WARNING 留痕不处置。所有保留/跳过路径
        WARNING 留痕，删除失败降级 WARNING 不中断（调用方逐目录 except
        兜底）。

        ``branch`` 为目录 HEAD 解析结果（空串=解析失败、字面 "HEAD"=
        detached）；``state_entries`` / ``legacy_branches`` 透传主循环
        单次快照。
        """
        if branch and branch != "HEAD":
            # ── 分支在飞引用保护（fix-recovery-branch-anchor D6）──
            # 删分支前检查该分支是否被 STATE 中在飞/待收口 spec 引用
            # （implementing/implemented/testing/带 _recovery_resume 的
            # ready），或按「完整 spec 名 + 分隔符边界」匹配任一
            # implementing spec 的实现分支（覆盖锚点尚未落盘的场合）。
            # 命中则保留分支（worktree 目录照常已删）并打 WARNING；
            # STATE 不可解析时保守处理（保留分支 + WARNING），
            # MUST NOT 按「无引用」放行删除。
            # 传快照复用（code-review item ced059f3dd1c，口径对齐
            # _gc_merged_branches 守卫 (i)）：state_entries 非 None 时
            # 在飞引用守卫与静态清单守卫共用同一轮快照，消除逐目录
            # 重复解析 STATE 与双快照不一致窗口。None 不再下传守卫——
            # 缺省哨兵语义会令守卫逐分支自行重读 STATE 并重复 WARNING
            # （code-review item 8dd2ae9b5855），此处短路保守保留，与
            # _gc_merged_branches 同文案同处置口径，保守方向不变。
            if state_entries is None:
                kept, reason = True, "STATE 不可解析，保守保留"
            else:
                kept, reason = self._branch_protected_by_state(
                    branch, states=state_entries
                )
            if not kept:
                # ── 静态活跃清单补位（code-review item 74139324aa4f）──
                # _branch_protected_by_state (a) 的状态集不含 reviewing
                # （仅 implementing/implemented/testing/带恢复标记的
                # ready），而本段是不可逆 branch -D（且不要求已合并）——
                # GC 路径（_gc_merged_branches 守卫 (ii)）对 reviewing
                # 分支即便已合并都保留，本路径保护反而更弱、方向倒挂。
                # 对齐 GC 同条件：同轮 state_entries 快照 +
                # _gc_spec_state_kept 判定单点命中即保留分支（worktree
                # 目录照常已删），分支留待 reviewing 车道收口/合回，
                # 避免续做降级为从零重派。
                # 复用单点（code-review item fd56ef92dcae）：判定面与 GC
                # 守卫 (ii) 字面一致（活跃静态清单 + ready/_recovery_resume
                # + frozen+_frozen_hold 双键），非 dict/None 条目由单点
                # 自行不豁免；后续 _gc_spec_state_kept 增补新豁免时此处
                # 自动跟随，消除复制粘贴漂移。
                branch_spec = self._resolve_verify_prefix_spec(
                    branch, self._spec_from_branch(branch), state_entries)
                branch_entry = (
                    state_entries.get(branch_spec)
                    if isinstance(state_entries, dict) and branch_spec
                    else None
                )
                if self._gc_spec_state_kept(branch_entry):
                    kept = True
                    reason = (
                        f"STATE 活跃状态引用（{branch_spec}: "
                        f"{branch_entry.get('status', '')}）"
                    )
            if kept:
                self.logger.warning(
                    "worktree_manager",
                    f"分支在飞引用保护：保留分支 '{branch}'（{reason}）— "
                    f"worktree 目录已清理，分支留待恢复/后继 run 收编",
                )
            else:
                # ── 框架归属校验（code-review item f01986d21d5c）──
                # 目录名能按 impl-/verify- 约定解析出 spec，不代表其
                # HEAD 分支属框架：外部（人工/其他工具）创建的合规命名
                # 目录可停在任意非框架分支（release-1.2、主库未 checkout
                # 的 main 等，且 STATE 无引用）。branch -D 不可逆，对齐
                # 「宁可不清理，不可误删」口径：仅当分支命中创建端
                # fenix/ 命名空间才删，否则保守保留分支（worktree 目录
                # 照常已清）并 WARNING 留痕。
                # 命名空间口径统一（code-review item 261114b6a780）：
                # 本门不再纳入配置 implement_branch_prefix 并集——下游
                # preservation 门（_ensure_preservation_ref_for_branch
                # → _preservation_ref_for_branch）硬编码只认 fenix/
                # 前缀（refs/preservation/<run_id> 以 fenix/<run_id>
                # 为唯一映射，接纳配置前缀会引入跨命名空间 run_id 撞名），
                # 配置前缀分支在此放行后必被 preservation 门以
                # 「non-fenix branch namespace」保守拒绝，形成门卫宣称
                # 可删、下游必拒的口径矛盾与每轮自相矛盾 WARNING。与
                # GC 侧 _spec_from_branch 硬编码 fenix/（非 fenix 配置
                # 命名空间分支解析失败一律跳过不删，design 决策 5「仅
                # 漏删无误删」）同一保守基线；非默认前缀部署的滞留分支
                # 保守保留留人工，删除面不放宽。
                prefixes = {"fenix"}
                if branch in legacy_branches:
                    # ── 在册 legacy 引用豁免（code-review item
                    # 727d94fd7f95）──对齐 _gc_merged_branches 的 legacy
                    # 豁免口径：分支被 _legacy 在册登记引用时不得 -D，
                    # 避免与 consume_legacy / _reclaim_expired_legacy
                    # 竞争同一分支；删除留给 legacy 兜底回收链按既定
                    # 口径执行，宽限期内的续做锚点得以保留。
                    self.logger.warning(
                        "worktree_manager",
                        f"Skip stale branch delete for '{branch}' — "
                        f"referenced by registered recovery legacy, "
                        f"deletion left to legacy reclaim chain",
                    )
                elif not any(branch.startswith(f"{p}/") for p in prefixes):
                    self.logger.warning(
                        "worktree_manager",
                        f"Skip stale branch delete for '{branch}' — "
                        f"non-framework branch namespace, conservative keep",
                    )
                else:
                    # ── preservation 引用就位门（evo-impl-worktree-
                    # preservation-refs 2.1）──不可逆 branch -D 前校验
                    # refs/preservation/<run_id> 覆盖分支 tip，缺失就地
                    # 补写（自愈），补写/校验失败保守保留分支交下轮
                    # 清扫——引用未就位 MUST NOT 删除。
                    ref_ok, ref_reason = (
                        self._ensure_preservation_ref_for_branch(branch)
                    )
                    if not ref_ok:
                        self.logger.warning(
                            "worktree_manager",
                            f"Skip stale branch delete for '{branch}' "
                            f"— preservation ref not in place: "
                            f"{ref_reason}",
                        )
                    else:
                        del_res = subprocess.run(
                            ["git", "-C", str(self.project_root),
                             "branch", "-D", branch],
                            capture_output=True,
                            text=True,
                            # 显式 UTF-8（对齐 repair_site.py 惯例），理由同上
                            encoding="utf-8",
                            errors="replace",
                            timeout=10,
                        )
                        if del_res.returncode != 0:
                            # 与同函数其它失败分支同款降级口径：删除失败不阻塞
                            # 清扫，但必须留 WARNING 线索，避免孤儿分支静默残留。
                            self.logger.warning(
                                "worktree_manager",
                                f"Stale branch delete failed (non-blocking): "
                                f"'{branch}' — {del_res.stderr.strip()}",
                            )
        elif branch == "HEAD":
            # detached HEAD 孤儿（code-review item 6bf99fe23da1）：
            # rev-parse --abbrev-ref 在 detached 态输出字面 "HEAD" 且
            # returncode 0，上方分支删除段与 rev-parse 失败分支均覆盖
            # 不到——整段分支处置静默跳过且零日志。此时目录已被
            # worktree remove --force 删除，其上未合并提交仅对象库
            # reflog 窗口内可寻，对齐同函数 remove 失败 / 删除失败 /
            # rev-parse 失败路径「静默残留必须 WARNING 留痕」的保守
            # 观测口径，避免删除已发生却无线索的观测盲区。
            self.logger.warning(
                "worktree_manager",
                f"Stale worktree '{wt_dir.name}' was in detached HEAD "
                f"state (no branch to dispose) — unmerged commits only "
                f"recoverable from object db within reflog window, "
                f"inspect manually via dir mtime and run logs",
            )
        elif not branch and not wt_dir.exists():
            # 分支名识别失败（rev-parse 非零退出，gitdir 损坏等）且
            # worktree 已删：分支处置（在飞引用保护 + 删除）整体跳过，
            # 残留分支成为无留痕孤儿——与同函数 remove 失败 / 删除失败
            # 路径同款 WARNING 留痕口径，不留「目录已删、分支静默残留
            # 无线索」的观测盲区（rmtree 兜底也失败的场合目录仍在、
            # 下轮可重试，不在此列）。
            self.logger.warning(
                "worktree_manager",
                f"Stale worktree branch name unresolved (rev-parse "
                f"failed, non-blocking): '{wt_dir}' — in-flight "
                f"protection and branch delete skipped, branch kept "
                f"as-is for manual inspection",
            )

    def _read_state_entries(self) -> Optional[dict]:
        """读取 STATE 全部 spec 条目（fix-recovery-branch-anchor D6）。

        经构造注入的 ``state_reader``（调用点 fenixd.py 传入 state_machine
        读取器）或就地解析 ``.fenix/STATE.md``（StateParser 无循环依赖）。
        读取/解析失败返回 None（区别于「无引用」的空 dict）——调用方据此
        保守处理（不清分支），MUST NOT 按「无引用」放行删除（tasks 6.3）。
        """
        if self._state_reader is not None:
            try:
                data = self._state_reader()
                if data is None:
                    return None
                if not isinstance(data, dict):
                    # 非 dict 形态（上游反序列化异常返回 list/str 等）属读取
                    # 异常，与 None 同路保守保留——归一为空 dict 会被按
                    # 「无引用」放行删分支，违背本函数的保守处理承诺。
                    self.logger.warning(
                        "worktree_manager",
                        f"state_reader 返回非 dict（{type(data).__name__}），"
                        f"按读取失败保守不清分支",
                    )
                    return None
                return data
            except Exception as e:
                self.logger.warning(
                    "worktree_manager",
                    f"state_reader 读取失败（保守不清分支）: {e}",
                )
                return None
        state_path = self.project_root / ".fenix" / "STATE.md"
        try:
            if not state_path.exists():
                return {}
            from core.state_machine import StateParser

            # 传 Path 而非文本（add-merged-branch-gc 修入）：StateParser.parse
            # 的入参是 state_path: Path（内部自做 exists() 与 read_text），历史上
            # 误传 read_text() 文本致 AttributeError 被上方 except 吞成
            # 「STATE.md 解析失败（保守不清分支）」——state_reader 未注入时
            # 在飞引用保护退化为恒保守（全部保留），GC 的 STATE 显式活跃
            # 状态判定（守卫 (ii)）也随之永不生效。修复后回退路径与注入路径
            # 同源生效；解析仍失败（文件损坏等）照旧走 None 保守保留。
            return StateParser.parse(state_path)
        except Exception as e:
            self.logger.warning(
                "worktree_manager",
                f"STATE.md 解析失败（保守不清分支）: {e}",
            )
            return None

    def _spec_frozen_hold_kept(
        self, spec_name: str, states: Optional[dict] = None
    ) -> tuple:
        """冻结保全现场守卫（fix-fasttrack-freeze-branch-preservation R3）。

        spec 处于 ``frozen=True`` 且 ``_frozen_hold: True``（即 R1 冻结即保全
        的在册登记）时，自动周期清理入口 MUST 跳过对该 spec 实现分支与
        worktree 的删除——现场待人工解冻走 ``_resolve_preserved_branch`` 续做，
        删除即把续做降级为从零重派。守卫只做**正向匹配**（条目在册且双键
        齐备才 kept）；STATE 不可解析（None）不在此放行豁免——目录/分支删除
        链各自的既有保守姿态（``_branch_protected_by_state`` 的
        「不可解析 → 保守保留」）继续兜底，本守卫不扩大 STATE 异常窗口的
        行为面。守卫只约束自动周期清理入口；显式 spec 删除/归档收尾通道
        （先清 STATE 条目、再清理现场）条目已不在册，天然不命中。

        ``states`` 为预取的 STATE 条目快照（``_read_state_entries`` 返回值），
        供批量调用复用同一快照；None（缺省）时自行读取。

        Returns: ``(kept: bool, reason: str)``——kept=True 即 MUST 跳过删除。
        """
        from core.state_machine import FROZEN_HOLD_FIELD

        if not spec_name:
            return False, ""
        if states is None:
            states = self._read_state_entries()
        if not isinstance(states, dict):
            return False, ""
        entry = states.get(spec_name)
        if (
            isinstance(entry, dict)
            and entry.get("frozen")
            and entry.get(FROZEN_HOLD_FIELD)
        ):
            # reason 携带实际 status 而非硬编码 blocked（code-review item
            # 0fef0bef6eec）：守卫只认双键不核 status，条目被手工/外部编辑
            # 成非 blocked 时告警文案如实反映现场；流程条目恒为 blocked，
            # 文案与旧硬编码形态逐字一致。
            return True, (
                f"冻结保全现场（{spec_name}: "
                f"{entry.get('status') or 'unknown'}+frozen+_frozen_hold）"
            )
        return False, ""

    def _branch_protected_by_state(
        self, branch: str, states: Optional[dict] = None
    ) -> tuple:
        """分支是否被 STATE 在飞/待收口 spec 引用（fix-recovery-branch-anchor D6）。

        判据（D6）：
        (a) 分支等于任一 ``implementing``/``implemented``/``testing`` spec 的
            ``branch`` 字段值；或带 ``_recovery_resume`` 标记的 ``ready`` spec
            （§4.3 失败回落形态）的 ``branch`` 字段值；
        (b) 分支按「完整 spec 名 + 分隔符边界」全等匹配任一 ``implementing``
            spec 的实现分支（``<prefix>/<spec>-<ts>``，解析统一走
            ``_impl_branch_owned_by_spec``（queries G8），口径同
            D2/find_branches_by_spec：去前缀后末段纯数字时间戳、其前段与
            spec 名全等）——覆盖锚点尚未落盘的场合；
        (c) ``blocked`` 且 ``frozen`` + ``_frozen_hold`` 的 spec，其 ``branch``
            字段值属冻结保持引用（add-freeze-stop-inflight-agents 2.7）：
            冻结终止的保留分支所在 spec 状态是 blocked（不在 (a) 的豁免集
            内），解冻前不得删，否则「解冻后续做」降级为从零重派。

        Returns: ``(kept: bool, reason: str)``；STATE 不可解析时 ``(True, ...)``
        保守保留。

        ``states`` 为预取的 STATE 条目快照（``_read_state_entries`` 返回值），
        供循环内批量判定复用同一快照、避免逐分支重复读取/解析 STATE；为
        None（缺省）时保持原行为自行读取。
        """
        if not branch:
            return False, ""
        if states is None:
            states = self._read_state_entries()
        if states is None:
            return True, "STATE 不可解析，保守保留"
        # (a) 字段值直接命中
        for sname, entry in states.items():
            if not isinstance(entry, dict):
                # 条目形态异常（上游反序列化产出 list/str 等）与
                # _read_state_entries 顶层归一同款保守姿态：按读取异常处理、
                # 保守保留分支，不抛 AttributeError——本守卫令下方 (a)/(b)
                # 两个循环均不再触达非 dict 条目（异常逃逸会在 cleanup 路径
                # 被吞成笼统告警、在 legacy 回收链一路传播中断启动清扫）。
                return True, (
                    f"STATE 条目形态异常（{sname}: {type(entry).__name__}），"
                    f"保守保留"
                )
            status = entry.get("status", "")
            if status in ("implementing", "implemented", "testing", "ready"):
                if entry.get("branch") == branch:
                    # ready 仅当带 _recovery_resume 标记才算在飞引用
                    if status != "ready" or entry.get("_recovery_resume"):
                        return True, f"STATE 字段引用（{sname}: {status}）"
            # add-freeze-stop-inflight-agents 2.7：frozen + _frozen_hold 的 spec
            # 其 branch 属在飞引用（保留分支）。冻结终止的保留分支所在 spec 是
            # blocked（不在既有豁免集内），而 _reclaim_expired_legacy 不查本保护
            # 地 git branch -D（legacy_registry），宽限期仅 LEGACY_GRACE_SECONDS
            # = 120s——若不扩展，冻结终止后在解冻前重启 daemon（cleanup_stale
            # _worktrees 在 Fenix Harness 启动路径）就可能删该分支，使「解冻后续做」
            # 降级为从零重派。entry.get("branch") 已在上方分支命中；此处按 status
            # 为 blocked 且 frozen+_frozen_hold 命中时直接判受保护。
            if status == "blocked" and entry.get("frozen") and entry.get("_frozen_hold"):
                if entry.get("branch") == branch:
                    return True, f"STATE 冻结保持引用（{sname}: blocked+frozen）"
        # (b) 命名空间口径：任一 implementing spec 的 <prefix>/<spec>-<ts>
        # 边界解析统一走 _impl_branch_owned_by_spec（9dd92d791918 三处内联
        # 归一：去前缀 + 末段纯数字时间戳 + 前段与 spec 名全等、verify- 结构
        # 判别剔除）；前缀并集 {"fenix", 配置值} 口径不变。
        prefixes = {"fenix", self._implement_branch_prefix or "fenix"}
        for sname, entry in states.items():
            if entry.get("status") != "implementing":
                continue
            if not sname:
                continue
            if self._impl_branch_owned_by_spec(branch, sname, prefixes):
                return True, f"命名空间匹配 implementing spec '{sname}'"
        return False, ""
