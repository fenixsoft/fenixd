"""legacy_registry.py — G2 遗产/复用注册表（refactor-giant-classes D1/D5）。

原为 WorktreeManager 的 11 个方法，原样搬移为 mixin（方法体零改动）。
宿主实例 `self._legacy` 字典为遗产存储载体，`self._active_reuse` 为复用记录。
"""

from __future__ import annotations

import shutil
import subprocess
import time

from pathlib import Path
from typing import Optional

from core.worktree_manager.constants import (  # noqa: E402
    LEGACY_GRACE_SECONDS,
    WT_AVAILABLE,
)
from core.worktree_manager.shape import branch_shape_is_verifier

class G2LegacyRegistryMixin:
    def register_legacy(self, spec_name: str, worktree_path, branch: str) -> None:
        """登记某 spec 的死亡 run 遗产（worktree 路径 + 分支）。

        覆盖式更新（D5）：同一 spec 再次死亡时仅保留最新一份登记（避免遗产链
        膨胀）。本方法**只覆盖内存登记、不做物理回收**——旧遗产的 worktree 目录
        与分支交由既有清扫路径兜底回收（``_reclaim_expired_legacy`` 宽限期回收 /
        ``consume_legacy`` 收编回收 / 孤儿清扫），被覆盖的登记随之出册、不再受
        清扫豁免。daemon 重启后内存态丢失，遗产按孤儿清扫兜底回收。

        支持两种模式（守卫拒绝重派接入，add-project-description 事故治理）：
        - worktree 模式：worktree_path 非空 —— 死亡 run 的未提交半成品目录保留；
        - 仅分支模式：worktree_path 为 None/空 —— 守卫拒绝发生在成功收工清理之后，
          worktree 已物理删除，仅分支留存（完整已提交成果），path 记空串。

        Args:
            spec_name: 死亡 run 所属 SPEC。
            worktree_path: 死亡 run 的 worktree 绝对路径（Path 或 str）；
                仅分支模式传 None。
            branch: 死亡 run 的分支名（仅分支模式下为收编唯一线索，必填）。

        并发纪律（code-review item fb49eca84deb）：覆盖判定与入册写全程持
        _spec_lock_th，与陈锁兜底注册（``_maybe_register_legacy_for_stale_lock``
        的「has_legacy 复核 + 登记」原子段）互斥——否则陈锁线程入口检查通过后、
        登记写之前，同 spec 收尾线程恰经 keep_for_reuse 登记的 reuse 遗产会被
        本处无 reuse 的覆盖登记顶掉（下轮 create 认领失效退化为全新建树，宽限
        期后现场目录被 sweeper 当无主孤儿回收）。实际写体在
        ``_register_legacy_unlocked``（threading.Lock 非重入，已持锁语境不得再
        走本方法）。
        """
        if not spec_name or not branch:
            return
        wt_str = str(worktree_path) if worktree_path else ""
        # 覆盖式更新（D5：仅留最新一份登记；旧遗产物理回收交由清扫器）。
        # 写段持 _spec_lock_th（code-review item fb49eca84deb，纪律同
        # _release_spec_locks_of：锁内只做读判定与写，留痕日志移出锁外补记）。
        with self._spec_lock_th:
            replaced_path = self._register_legacy_unlocked(spec_name, wt_str, branch)
        if replaced_path is not None:
            self.logger.info(
                "worktree_manager",
                f"Replacing prior legacy for '{spec_name}' ({replaced_path}) "
                f"— superseded by newer death",
            )
        self._log_legacy_registered(spec_name, wt_str, branch)

    def _log_legacy_registered(self, spec_name: str, wt_str: str, branch: str) -> None:
        """遗产登记成功入册的统一留痕（register_legacy / 陈锁兜底原子段共用）。"""
        self.logger.warning(
            "worktree_manager",
            f"Registered legacy for '{spec_name}': "
            f"{'worktree=' + wt_str if wt_str else 'branch-only'} branch={branch}",
        )

    def _register_legacy_unlocked(
        self, spec_name: str, wt_str: str, branch: str,
    ) -> Optional[str]:
        """register_legacy 的实际写体（MUST 持 _spec_lock_th 调用）。

        覆盖式更新（D5：仅留最新一份登记；旧遗产物理回收交由清扫器）。
        返回被覆盖的旧遗产 path（无覆盖返回 None），供调用方在锁外补留痕日志。
        """
        old = self._legacy.get(spec_name)
        self._legacy[spec_name] = {
            "path": wt_str,
            "branch": branch or "",
            "worktree_name": (
                wt_str.rstrip("/").split("/")[-1] if wt_str else f"branch-only:{branch}"
            ),
            "registered_at": time.time(),
            "dirty": bool(wt_str),  # worktree 模式待刷新脏快照；仅分支模式无脏文件
        }
        # 非 dict 防御（code-review item 16a559a09f44，与 stale_sweep.
        # cleanup_stale_worktrees 读取同表的防御口径对齐）：当前写入方均产出
        # dict，纯防御——异形记录混入时不 AttributeError 穿出，视为无覆盖。
        return old.get("path") if isinstance(old, dict) else None

    def get_legacy(self, spec_name: str) -> Optional[dict]:
        """返回某 spec 的遗产记录（copy），无则 None。

        调用方（agent_runner 的 prompt 构建）据此注入遗产上下文；返回副本避免
        外部直接改内部态。结构见 register_legacy。
        """
        rec = self._legacy.get(spec_name)
        # 非 dict 记录守卫（code-review item 4ef804ffdd27，与 consume_legacy
        # 35dfd88369df / get_reuse_record 7fdbff295c15 / _take_reusable_worktree
        # 7fdbff295c15 / _reclaim_expired_legacy 873493c07398 的同表读取防御
        # 口径对齐）：isinstance 先行，异形记录按无遗产返回 None，不让
        # dict(rec) 在 prompt 构建关键路径 ValueError/TypeError 穿出。
        if rec is None:
            return None
        if not isinstance(rec, dict):
            self.logger.warning(
                "worktree_manager",
                f"Legacy record for '{spec_name}' is not a dict "
                f"({type(rec).__name__}) — treated as no legacy",
            )
            return None
        return dict(rec)

    def consume_legacy(self, spec_name: str) -> Optional[dict]:
        """回收某 spec 的遗产（后继 run 成功 merge 时调用），返回被回收的记录。

        返回 None 表示该 spec 无在册遗产（幂等：重复调用安全）。回收时同步物理删除
        遗产 worktree 与分支（失败后保留的半成品不再需要），使清扫器不再对其豁免。
        物理删除失败仅记 WARNING，内存态遗产仍清除以放行后续逻辑。

        pop 后复核（code-review item 0a6ef391747a，739770aec4e5 改对象同一性
        范式）：pop 出的条目与入口快照非同一对象（间隙内被并发车道覆盖登记）
        才放回出册位并返回 None、不做物理回收——详见下方实现注。
        """
        # 两段式临界区（对象同一性范式，同 _pop_legacy_if_current
        # d6c32c0b63b6 的「快照段→出册段」结构）：入口段持锁快照该 spec 的
        # 登记条目，pop 段独立持锁、在锁内复核 pop 到的记录与快照的同一性。
        # _legacy 以 spec 为键、无 agent_type/family 维度，本 run 成功 merge
        # 消费遗产的同时，同 spec 另一车道（如 verifier 失败经 keep_for_reuse）
        # 可能在两段之间（锁已释放的间隙）并发覆盖登记——pop 出的记录与入口
        # 快照非同一对象 ＝间隙内被覆盖登记的并发新死亡现场：setdefault 放回
        # 出册位（保留清扫豁免与 reuse 认领）并返回 None；同一对象则视为本
        # run 要消费的旧遗产，照常物理回收。
        # 两段 MUST NOT 合并为单一临界区（code-review item aa15576ab386）：
        # 合并后 get→pop 背靠背原子完成，全部持锁写侧（register_legacy /
        # 陈锁兜底 / keep_for_reuse / _take_reusable_worktree /
        # _reclaim_expired_legacy / claim_legacy_for_repair）都无法落入两者
        # 之间，复核条件恒假、setdefault 放回成不可达死代码（ea06af4fba82
        # 的段合并即踩中此坑，「保留为防御」的复核对注释声明的持锁登记路径
        # 无一生效）——两段间锁已释放的间隙正是该复核的生效前提，并发覆盖
        # 登记在此落位后被 pop 段识破放回。
        # 取代原「registered_at 距今 ≤ LEGACY_GRACE_SECONDS」时间窗启发式
        # （code-review item 739770aec4e5）：时间窗无法区分并发新登记与本 run
        # 要消费的旧遗产——前一 run 死亡后宽限期内后继即成功 merge 的合法消费
        # 被误拒，调用方按无遗产处理不再重试，而 _reclaim_expired_legacy 仅
        # daemon 启动路径执行一次（见 _reclaim_expired_legacy docstring），遗产
        # worktree 目录与分支将滞留至重启。两个临界区内只做字典读写，
        # 物理回收留锁外。
        with self._spec_lock_th:
            entry_rec = self._legacy.get(spec_name)
        with self._spec_lock_th:
            rec = self._legacy.pop(spec_name, None)
            # 非 dict 记录守卫（code-review item 35dfd88369df，与
            # _register_legacy_unlocked 16a559a09f44 / _reclaim_expired_legacy
            # 873493c07398 的同表读取防御口径对齐）：isinstance 先行，异形
            # 记录不进对象同一性复核、不放回出册，落到下方锁外出口按无遗产
            # 返回（pop 已把异形记录清出册，维持「清除以放行后续逻辑」口径）。
            if isinstance(rec, dict) and rec is not entry_rec:
                self._legacy.setdefault(spec_name, rec)
                rec = None
        if rec is None:
            return None
        if not isinstance(rec, dict):
            # 异形记录出口（留痕移出锁外，同 register_legacy「锁内只做字典
            # 读写」纪律）：pop 已把非 dict 记录清出册，与 docstring「内存态
            # 遗产仍清除以放行后续逻辑」口径一致——按无遗产返回 None，不让
            # rec.get 在后继 run 成功 merge 的关键路径上 AttributeError 穿出。
            self.logger.warning(
                "worktree_manager",
                f"Legacy record for '{spec_name}' is not a dict "
                f"({type(rec).__name__}) — treated as no legacy",
            )
            return None
        # 复用记录清理（口径、持锁纪律与对象同一性复核单源在
        # _clear_stale_reuse_entry，code-review item 77bb2c967e6a；守卫口径
        # 同 keep_for_reuse 的 b249589d2069，历史溯源 3fb0fad83332 /
        # 5e3896872cf6 随实现收敛到 helper）：本 run 成功收编遗产的同时，
        # 同 spec 他 agent_type 车道（如 implementer 重派）可能刚经
        # _take_reusable_worktree 认领写入新复用记录——记录 path 仍在
        # _active_worktrees（其 run 在飞）则保留不得抹掉；指向已清
        # worktree 自身的残留照旧清除。留痕与物理回收留锁外不变。
        self._clear_stale_reuse_entry(spec_name)
        self.logger.info(
            "worktree_manager",
            f"Consumed legacy for '{spec_name}' (successor merged): {rec.get('path')}",
        )
        self._physically_reclaim_legacy(
            spec_name, rec, failure_label="consume physical reclaim",
        )
        return rec

    def has_legacy(self, spec_name: str) -> bool:
        """某 spec 是否有在册遗产（只读查询，prompt 注入 `无遗产不注入` 判定用）。

        非 dict 记录守卫（code-review item eec253ce3d37，与同表其余读取点
        get_legacy 4ef804ffdd27 / consume_legacy 35dfd88369df /
        mark_legacy_reusable 7a89d7509660 / _take_reusable_worktree
        7fdbff295c15 / _reclaim_expired_legacy 873493c07398 的防御口径对齐）：
        isinstance 先行，异形记录按无遗产返回 False——不再键存在即真，异形
        在册记录不虚占「有遗产」判定（陈锁兜底 ``_maybe_register_legacy_
        for_stale_lock`` 的入口快检与锁内复核不被其短路，真实孤儿目录照常
        获得遗产登记与清扫豁免；登记写侧 _register_legacy_unlocked 对异形
        旧记录照常覆盖，与 consume_legacy pop 清出册的清除口径一致）。
        不在此留痕：本方法被陈锁兜底的 _spec_lock_th 临界区调用，锁内只做
        字典读判定（留痕纪律同 register_legacy「锁外补记」）。
        """
        return isinstance(self._legacy.get(spec_name), dict)

    def mark_legacy_reusable(self, spec_name: str) -> bool:
        """把在册遗产标记为可被下轮 create 认领（reuse=True，与 keep_for_reuse 同源标记）。

        fix-relint-redispatch-legacy：守卫/relint 打回路径在 ``register_legacy``
        （仅分支模式，worktree_path=None）登记后调用——register_legacy 自身不置
        reuse，而 ``_take_reusable_worktree`` 认领条件要求 reuse 为真；仅分支遗产
        打上该标记后，下轮 create 才能在既有分支上重建载体认领同一分支，继承首轮
        已提交成果（而非仅靠 prompt 注入提示收编）。

        无在册遗产时安全返回 False（幂等，不抛异常）；fast-track 车道不走本方法
        （其现场保留经 ``keep_for_reuse`` 已置 reuse，若此处再置不改变语义）。
        """
        # 读条目与置 reuse 全程持 _spec_lock_th（code-review item 80b803df0a91，
        # 纪律同 register_legacy）：锁外 get-then-set 与并发 register_legacy /
        # 陈锁兜底的覆盖登记交错时，get 到的旧 dict 已被顶出册，置位丢失、
        # reuse 认领失效退化为全新建树。_spec_lock_th 为 threading.Lock 非重入，
        # 锁内只做字典读判定与写，不调用任何会重复取锁的方法。
        malformed_type: Optional[str] = None
        with self._spec_lock_th:
            rec = self._legacy.get(spec_name)
            # 非 dict 记录守卫（code-review item 7a89d7509660，与同表其余
            # 读取点 16a559a09f44/4ef804ffdd27/35dfd88369df/7fdbff295c15/
            # 873493c07398 的防御口径对齐）：isinstance 先行，异形记录按
            # 无在册遗产返回 False，不让 rec["reuse"] 置位在守卫/relint
            # 打回路径 TypeError 穿出。
            if rec is None:
                return False
            if not isinstance(rec, dict):
                malformed_type = type(rec).__name__
            else:
                rec["reuse"] = True
                return True
        if malformed_type is not None:
            # 异形记录留痕移出锁外（同 consume_legacy「锁内只做字典读写」
            # 纪律），文案与 get_legacy / consume_legacy 同款。
            self.logger.warning(
                "worktree_manager",
                f"Legacy record for '{spec_name}' is not a dict "
                f"({malformed_type}) — treated as no legacy",
            )
        return False

    def keep_for_reuse(self, spec_name: str, wt_path: Path, agent_type: str = "") -> None:
        """保留 worktree 目录与分支，登记供下轮重派继承。

        底层复用 register_legacy（同一登记表：宽限期回收、清扫器豁免全继承），
        仅追加 ``reuse`` 标记供 create() 认领。与 cleanup(success=False) 的差异：
        不删除目录与分支、仅释放锁与活动集；dev-server 由调用方先行回收。

        fix-provider-transient-backoff（D3）：transient 终态失败同样走此路径
        （替代 cleanup(success=False)），agent_type 参数供日志区分来源
        （fast-track / implementer / transient 其他 agent_type）。
        """
        # 入口时刻快照（code-review item ede232241fe2，与 cleanup finally 的
        # cleanup_entry_ts 同款）：两条出口的摘锁共用该基准——收尾期间并发
        # create() 登记的同 spec 他 agent_type 新锁 _lock_since 晚于该时刻即
        # 跳过不误摘（快照取方法入口，覆盖 _kill_worktree_strays 等耗时判定
        # 的全程窗口）。
        entry_ts = time.time()
        wt_str = str(wt_path)
        branch = self._wt_branches.get(wt_str) or self._guess_branch_from_worktree(wt_path)
        # agent_type 家族限定（code-review item 1c6d47a74461，对齐 cleanup
        # finally 的 79268616af63 口径）：摘锁只限本家族——verifier 收尾只摘
        # :verifier，非 verifier 车道不摘 :verifier。not_after 入口守卫只挡
        # 入口之后的新锁，挡不住入口之前他家族已持有的锁（如 verifier 收尾时
        # implementer 已重派持锁），误摘会让在飞 run 在构建窗口内失去锁保护
        # （重开 2026-09-03 双派发事故同型窗口）。调用方未传 agent_type 的
        # 旧调用点按被收尾 worktree 形状反推（shape.py 结构消歧单源，与
        # cleanup finally 同口径）：verifier 形状 → verifier 家族，实现族
        # 形状 → 非 verifier；形状完全不可辨时维持旧全摘。裸前缀
        # startswith("fenix/verify-") 会把 verify- 开头 spec 名的实现分支
        # 误判为 verifier 家族，keep_for_reuse 摘错族锁（implementer 锁
        # 泄漏，admin-global-1791999865 同型）。
        if agent_type == "verifier":
            lock_family = "verifier"
        elif agent_type:
            lock_family = "non-verifier"
        else:
            _shape = branch_shape_is_verifier(
                branch, wt_path.name, spec_hint=spec_name,
            )
            if _shape is None:
                lock_family = None
            else:
                lock_family = "verifier" if _shape else "non-verifier"
        # 收工清扫：agent 已退出，杀掉残留测试子进程（目录保留，进程不留）
        try:
            self._kill_worktree_strays(wt_path.name)
        except Exception as e:
            # 杀残留异常隔离（code-review item cf7571aa1fb1，与
            # _physically_reclaim_legacy 的 6bea25616b59 整改口径对齐）：
            # 删除/保留目录四路径（cleanup / cleanup_orphans /
            # _physically_reclaim_legacy / keep_for_reuse）中唯一裸调点——
            # 残余未预期异常穿出会跳过下方 register_legacy（清扫豁免）与
            # _release_spec_locks_of（摘锁），spec 锁泄漏后重派 create() 即
            # 撞锁（shape.py docstring 记录的同因重派循环 → spec 冻结事故
            # 形态）。WARNING 留痕后照常登记与摘锁收尾。
            self.logger.warning(
                "worktree_manager",
                f"keep_for_reuse stray-kill failed for '{spec_name}': {e}",
            )
        self.register_legacy(spec_name, wt_path, branch)
        # 登记生效判定（code-review item a35088c8bdbb）：不能只凭 rec 非 None——
        # 同 spec 已有更早遗产记录（如前次死亡登记后经 resolve_resume_site 续做/
        # mark_reused 路径复用，两者均不出册 _legacy）且本次 branch 双兜底皆空时，
        # register_legacy 对空分支直接早退、不触碰 _legacy，rec 会取到旧记录
        # （path 指向别的 worktree）：误盖 reuse=True 会让 _take_reusable_worktree
        # 认领旧 path，落入正常收尾分支又会把当前 wt_path 误摘活动集成无登记
        # 孤儿。按 path 归属校验取到的确属本次登记才置 reuse，否则归入下方的
        # 登记未生效出口（置 None 复用同一判定，正常/告警两出口结构不变）。
        # 读条目与置 reuse 收进 _spec_lock_th 临界区（code-review item
        # 80b803df0a91，纪律同 register_legacy）：register_legacy 返回后锁已
        # 释放，get 与置位留在锁外时，间隙内并发的覆盖登记（register_legacy /
        # 陈锁兜底）会把本线程 get 到的 dict 顶出册，置位丢失、reuse 认领失效
        # 退化为全新建树。锁内只做字典读判定与写（_spec_lock_th 为
        # threading.Lock 非重入，锁内不调用任何会重复取锁的方法），后续出口
        # 分支与留痕日志均留在锁外。
        with self._spec_lock_th:
            rec = self._legacy.get(spec_name)
            # 非 dict 记录守卫（code-review item 7a89d7509660，与同表其余
            # 读取点的防御口径对齐）：isinstance 先行，异形记录不触达
            # rec.get/rec["reuse"]，落入下方 else → rec = None，按「登记
            # 未生效」出口处置（WARNING 留痕 + 保留活动集成员身份 + 摘锁
            # 后降级收尾），维持收尾路径不因异形记录 AttributeError 中断。
            if isinstance(rec, dict) and rec.get("path") == wt_str:
                rec["reuse"] = True
            else:
                rec = None
        if rec is None:
            # 登记未生效（_wt_branches 与 _guess_branch_from_worktree 双兜底皆空，
            # register_legacy 对空分支直接 return；rec 非 None 时为同 spec 更早的
            # 旧遗产记录，未被本次登记覆盖）：本应受清扫豁免与 reuse 认领
            # 保护的现场会变成无登记孤儿、可被孤儿清扫回收。留痕并保留活动集
            # 成员身份使豁免仍生效；锁照常释放（run 已终结，扣锁会阻塞重派），
            # 仅降级说明 reuse 认领不可用（code-review item 431f12115971）。
            self.logger.warning(
                "worktree_manager",
                f"keep_for_reuse 登记未生效: spec '{spec_name}' 双兜底均未解析到分支"
                f"（wt={wt_path}），保留活动集成员身份防孤儿清扫，reuse 认领本轮不可用"
                + (f"，agent_type '{agent_type}'" if agent_type else ""),
            )
            # 复用记录清理与 _proc_scan_cache 家族键失效（口径、持锁纪律与
            # 对象同一性复核单源分别在 _clear_stale_reuse_entry /
            # _invalidate_proc_scan_cache，code-review item 77bb2c967e6a；
            # 历史溯源 b249589d2069 / 3fb0fad83332 / 5e3896872cf6 /
            # 2354ebc55bb6 / 20f10fcb8a39 随实现收敛到两 helper）：同 spec
            # 他 agent_type 车道刚认领、worktree 仍在 _active_worktrees
            # 在飞的记录不得在此抹掉。
            self._clear_stale_reuse_entry(spec_name)
            self._invalidate_proc_scan_cache(spec_name)
            self._release_spec_locks_of(spec_name, not_after=entry_ts, family=lock_family)
            return
        self._active_worktrees.discard(wt_str)
        self._wt_branches.pop(wt_str, None)
        # 复用记录清理与 _proc_scan_cache 家族键失效（口径、持锁纪律与对象
        # 同一性复核单源分别在 _clear_stale_reuse_entry /
        # _invalidate_proc_scan_cache，code-review item 77bb2c967e6a；历史
        # 溯源 b249589d2069 / 3fb0fad83332 / 5e3896872cf6 / 2354ebc55bb6 /
        # 20f10fcb8a39 随实现收敛到两 helper）：本 worktree 自身 path 已在
        # 上行摘出活动集，指向自身的残留照旧清除；记录 path 仍在活动集
        # （其 run 在飞）则保留。摘锁与留痕日志留在锁外不变。
        self._clear_stale_reuse_entry(spec_name)
        # 释放 spec 锁（与 cleanup 的 finally 段同语义，按 spec 精确匹配，
        # 并按 agent_type 家族限定——见上方 lock_family 推导注释）：
        # 摘锁口径与入口时刻守卫统一收敛到 _release_spec_locks_of 单一实现。
        self._release_spec_locks_of(spec_name, not_after=entry_ts, family=lock_family)
        self._invalidate_proc_scan_cache(spec_name)
        self.logger.info(
            "worktree_manager",
            f"Kept worktree for reuse: {wt_path} (branch {branch}, "
            f"spec '{spec_name}'" + (f", agent_type '{agent_type}'" if agent_type else "") + ")",
        )

    def _clear_stale_reuse_entry(self, spec_name: str) -> None:
        """仅清不再指向活动集成员的 _active_reuse 残留记录（单一实现）。

        consume_legacy / keep_for_reuse 登记未生效出口 / keep_for_reuse 正常
        收尾出口三度近乎逐字的同款块收敛到本 helper（code-review item
        77bb2c967e6a），后续调整口径只改此处，出口不再漂移。

        仅清不再指向活动集成员的残留（code-review item b249589d2069，同
        create() 097d73d377dd / cleanup finally 23e1bc091552 口径）：
        _active_reuse 以 spec 为键、无 agent_type 维度，同 spec 他
        agent_type 车道（如 verifier 收尾时 implementer 重派）刚经
        create()→_take_reusable_worktree 认领写入、worktree 仍在
        _active_worktrees 在飞的记录不得在此抹掉——否则 get_reuse_record
        随后返回 None，prompt 继承说明注入丢失。记录 path 仍在活动集
        （其 run 在飞）则保留；指向已出册/已摘出活动集 worktree 自身的
        残留照旧清除。

        get→判定→pop 收进 _spec_lock_th 临界区（code-review item
        3fb0fad83332，持锁纪律同本文件 _legacy 同表读改写）：全程无锁时，
        get 到旧记录后、pop 时刻同 spec 他车道经 _take_reusable_worktree
        刚写入的新记录已顶替入册，按 key pop 会误删。锁内只做字典/集合
        读判定与写（threading.Lock 非重入，锁内不调用任何会重复取锁的
        方法）。pop 改对象同一性条件删除（code-review item 5e3896872cf6，
        范式同 _pop_legacy_if_current d6c32c0b63b6）：写侧（mark_reused /
        _take_reusable_worktree）对 _active_reuse 的覆盖写不取本锁，本锁
        对写侧无互斥力——pop 前复核在册条目仍是判定时所读对象，仅同对象
        才 pop；覆盖写均为新 dict 整体替换（无原地改写），同一性判别可靠。

        调用方须在锁外调用（本方法自身取锁）；留痕日志与物理回收留锁外。
        """
        with self._spec_lock_th:
            reuse_rec = self._active_reuse.get(spec_name)
            # 非 dict 记录守卫（code-review item 68df7ba8a20c，与 _legacy 表
            # 各读取点 16a559a09f44 / 4ef804ffdd27 / 35dfd88369df 的 isinstance
            # 防御口径对齐）：异形记录不可能指向在飞 worktree（写侧
            # mark_reused / _take_reusable_worktree 均产出 dict 且带 path），
            # 视为残留照常清除，不让 reuse_rec.get("path") 在本临界区内
            # AttributeError 沿 consume_legacy / keep_for_reuse 收尾路径穿出；
            # 留痕不落锁内（锁内只做字典读写纪律），异形清除即出册。
            if (
                reuse_rec is not None
                and (
                    not isinstance(reuse_rec, dict)
                    or str(reuse_rec.get("path") or "") not in self._active_worktrees
                )
            ):
                if self._active_reuse.get(spec_name) is reuse_rec:
                    self._active_reuse.pop(spec_name, None)

    def _invalidate_proc_scan_cache(self, spec_name: str) -> None:
        """失效 _proc_scan_cache 的裸 spec 键与全部家族限定键（单一实现）。

        keep_for_reuse 两条出口（登记未生效 / 正常收尾）的四连 pop 收敛到
        本 helper（code-review item 77bb2c967e6a），后续新增缓存键形态只改
        此处，出口不再漂移。

        家族限定缓存键一并失效（code-review item 2354ebc55bb6，同
        lifecycle.py cleanup finally 的 47b98315d174 口径）：
        _spec_process_alive 按 (spec, prefixes) 二元组为家族限定扫描单独
        缓存（refresh_locks 家族过滤判活消费，prefixes 取
        _lock_family_prefix 值域 verify/impl/repair），仅清裸 spec 键会在
        缓存窗口内残留摘锁前的家族存活判定。repair 族键一并失效（code-
        review item 20f10fcb8a39）：上值域含 repair（refresh_locks 对
        <spec>:repair 键按 (spec,("repair",)) 读写本缓存，e622a1c358b3），
        补齐实现消除注释与实现漂移——当前摘锁点因缺 _lock_since 的保守
        守卫（98ad40e18a38）尚摘不到 repair 键，先补失效防未来释放路径
        残留陈旧存活判定。

        lifecycle.py cleanup finally 与 release_spec_lock 的同款四连 pop 亦已
        并入本实现（code-review item 09f001b0131d 单源收敛，三处口径不再
        漂移）。
        """
        self._proc_scan_cache.pop(spec_name, None)
        self._proc_scan_cache.pop((spec_name, ("verify",)), None)
        self._proc_scan_cache.pop((spec_name, ("impl",)), None)
        self._proc_scan_cache.pop((spec_name, ("repair",)), None)

    def _release_spec_locks_of(
        self, spec_name: str, not_after: float | None = None,
        family: str | None = None,
    ) -> None:
        """摘除该 spec 名下（`<spec>:<agent_type>` 键按 spec 前缀精确匹配）的在册锁。

        薄委托（code-review item 53b7d6a78045）：摘锁口径单源在
        ``_release_spec_locks_core``（与 locks._release_spec_locks 同一底层
        实现，lock_key/family/not_after 三维可选，调整摘锁纪律只改该处），
        本方法保持既有签名与行为不变。

        keep_for_reuse 两条出口（登记未生效 / 正常收尾）共用单一实现
        （code-review item fcffade60cc9）：两条出口行为不再漂移。

        not_after：入口时刻守卫（code-review item ede232241fe2，与 cleanup
        finally 的 cleanup_entry_ts 同款）——仅摘除 _lock_since 不晚于该时刻
        的锁：收尾期间派发器对同一 spec 换 agent_type 发起的新 create（如
        verifier 收尾时 implementer 重派，lifecycle.py 清理注释已承认该并发
        可发生）键不同故加锁成功，其 _lock_since 晚于入口时刻，跳过不误摘，
        防在飞 run 失去锁保护重开双派发窗口；None 表示不设限（旧版行为）。

        family：agent_type 家族限定（code-review item 1c6d47a74461，对齐
        cleanup finally 的 79268616af63 口径）——"verifier" 只摘 :verifier、
        "non-verifier" 不摘 :verifier（分支名只编码 verify/impl 两族形状，
        impl 族内具体 agent_type 不可辨，同族维持全摘）；None 表示不设限
        （被收尾 worktree 形状完全不可辨时的兜底）。

        repair 键恒排除（code-review item fd4f9bd15489，与 cleanup finally
        2aef38a138ae 同口径）："non-verifier" 二族过滤按 agent_type 后缀
        != "verifier" 判定，repair_lane._claim_repair_site 认领登记的
        ``{spec}:repair`` 键（后缀 "repair"）同被命中——not_after 入口守卫
        只挡晚于入口时刻登记的新锁，挡不住先于 keep_for_reuse（transient
        终态保留 / fast-track 延迟收尾等，晚于 repair 认领执行）已在飞的
        repair 键，误摘会让在飞 repair worker 失去互斥锁、重开同 spec 双派发
        窗口。repair 键的合法释放方是 repair_lane 直摘点（Thread 启动失败
        回滚 / worker finally，release_spec_lock 精确键，c0bb09091415），按
        spec 前缀全摘从来不是其释放路径，排除不产生摘锁泄漏；verifier 家族
        臂（只摘 :verifier）传 exclude_repair 为 no-op，统一传以防家族判定
        漂移。
        """
        # family_verifier 实参关键字（code-review item 7fabab461c02）：底层单源
        # 参数由 family 改名防与 _lock_young 的 family_prefix 前缀口径混用，
        # 本方法自身 family 签名（verifier/non-verifier 二族口径）不变
        self._release_spec_locks_core(
            spec_name, not_after=not_after, family_verifier=family,
            # repair 键排除（code-review item fd4f9bd15489）：本方法仅被
            # keep_for_reuse 两条出口调用，两出口一并防误摘在飞 repair 键
            exclude_repair=True,
        )

    def get_reuse_record(self, spec_name: str) -> Optional[dict]:
        """返回本轮 run 已认领的复用 worktree 记录（prompt 注入用），无则 None。"""
        rec = self._active_reuse.get(spec_name)
        # 非 dict 记录守卫（code-review item 68df7ba8a20c，与下方 _legacy 表
        # 读取点 7fdbff295c15 的 isinstance 防御口径对齐）：异形记录按无复用
        # 记录处置，不让 dict(rec) 在 prompt 注入查询路径 TypeError/ValueError
        # 穿出。
        if isinstance(rec, dict) and rec:
            return dict(rec)
        rec = self._legacy.get(spec_name)
        # 非 dict 记录守卫（code-review item 7fdbff295c15，与
        # _register_legacy_unlocked 16a559a09f44 / consume_legacy 35dfd88369df
        # / _reclaim_expired_legacy 873493c07398 的同表读取防御口径对齐）：
        # isinstance 先行，异形记录按无遗产处置，不让 rec.get 在 prompt
        # 注入查询 AttributeError 穿出。
        if isinstance(rec, dict) and rec.get("reuse"):
            return dict(rec)
        return None

    def mark_reused(
        self, spec_name: str, wt_path: Path, branch: str,
        recovery: bool = False,
    ) -> None:
        """标记跨 attempt 复用的 worktree（未走 create 认领路径时补记，幂等）。

        Args:
            recovery: 为真时把恢复来源标记写入记录（``{"path": …,
                "branch": …, "recovery": True}``），供 prompt 恢复续做判据
                （fix-fasttrack-recovery-resume 3.2b）区分「恢复续做」与
                「普通打回重派/跨 attempt 复用」——后者同样写入 _active_reuse，
                无来源判据会把「曾因 daemon 重启被中断」的错误归因注入普通
                重派轮（design D6）。缺省不写键，既有调用行为不变。
        """
        rec = {
            "path": str(wt_path),
            "branch": branch or "",
        }
        if recovery:
            rec["recovery"] = True
        self._active_reuse[spec_name] = rec

    def _pop_legacy_if_current(self, spec_name: str, rec: dict) -> bool:
        """认领路径的出册动作（code-review item d6c32c0b63b6）：锁内复核快照
        条目未被并发覆盖后才 pop。

        登记侧覆盖写（``_register_legacy_unlocked``）以新 dict 对象整体替换
        ``_legacy`` 条目，原地写仅 reuse 标记（``mark_legacy_reusable`` /
        ``keep_for_reuse``）——按对象同一性复核即可区分「仍是认领探测时的
        那条遗产」与「已被陈锁兜底 / keep_for_reuse 覆盖登记的新遗产」。

        复核失败不出册（返回 False）：新登记的 reuse 认领与清扫豁免保持完整，
        本轮认领放弃走全新建树；MUST NOT 无条件 pop——否则窗口内覆盖登记的
        新遗产被顶出册后既无 reuse 认领也无清扫豁免，宽限期后被 sweeper 回收
        （fb49eca84deb 要防的「reuse 顶掉→全新建树+孤儿回收」同型）。临界区
        内只做字典读判定与写（``_spec_lock_th`` 为 threading.Lock 非重入，
        不得调用任何会重复取锁或走 subprocess 的方法）。
        """
        with self._spec_lock_th:
            if self._legacy.get(spec_name) is not rec:
                return False
            self._legacy.pop(spec_name, None)
            return True

    def _take_reusable_worktree(
        self, spec_name: str, agent_type: str = "",
    ) -> Optional[tuple]:
        """认领该 spec 的复用遗产；有效返回 (wt_path, branch)，无效清理后返回 None。

        有效性：目录存在、仍是注册的 git worktree、分支仍可解析。认领即从
        _legacy 摘出（在用目录不再是「遗产」，防 sweeper 宽限期回收正在工作的
        worktree），转入 _active_reuse 供 prompt 注入与收尾清理。

        agent_type（code-review item 7f66c46fffef）：create 发起方 agent_type，
        供家族校验——verify 族 legacy（fenix/verify- 分支 / verify- 目录前缀）
        仅 verifier 可认领、非 verify 族 legacy 不被 verifier 认领（认领不校验
        家族会在 verify 载体上做实现，merge-back 分支语义随之混乱）。家族按
        keep_for_reuse / cleanup finally 同款形状反推（分支前缀优先、目录名
        兜底；仅分支模式 path 为空时以登记的 worktree_name 兜底），形状不可辨
        不设限（fail-open）。不匹配 → 跳过认领（不动在册遗产：verifier 后续
        重派仍可认领，宽限期回收兜底不变）返回 None 走全新建树；agent_type 为
        空（直调旧口径）不设限，行为同旧版。

        并发纪律（code-review item d6c32c0b63b6）：对 ``_legacy`` 的读改写与
        登记侧同一持锁纪律——锁内快照（读判定）、锁外做家族判定与
        ``create_worktree_on_branch`` / ``is_available`` 等 subprocess 探测、
        出册前经 ``_pop_legacy_if_current`` 锁内复核同一条目未被覆盖才 pop；
        复核失败＝快照遗产已被覆盖登记顶替，放弃认领走全新建树，新登记的
        reuse 认领与清扫豁免不受影响。
        """
        # ── 第一段：锁内快照（code-review item d6c32c0b63b6）──
        # 与登记侧（register_legacy / mark_legacy_reusable /
        # _maybe_register_legacy_for_stale_lock 的 fb49eca84deb / 80b803df0a91
        # 原子段）同一持锁纪律：对 _legacy 的读取持 _spec_lock_th。快照条目的
        # path/branch/worktree_name 登记后不再原地改写（仅 reuse 标记原地置位），
        # 锁外读取不失真；threading.Lock 非重入，临界区内只做字典读判定。
        with self._spec_lock_th:
            rec = self._legacy.get(spec_name)
            # 非 dict 记录守卫（code-review item 7fdbff295c15，与
            # _register_legacy_unlocked 16a559a09f44 / consume_legacy
            # 35dfd88369df / _reclaim_expired_legacy 873493c07398 的同表读取
            # 防御口径对齐）：isinstance 先行，异形记录按不可认领处置——
            # 不让 rec.get 在 create 认领路径 AttributeError 穿出（锁内
            # 早退后，下方锁外 rec.get("path")/rec.get("branch") 均不再触达）。
            if rec is None or not isinstance(rec, dict) or not rec.get("reuse"):
                return None
        path = rec.get("path") or ""
        branch = rec.get("branch") or ""
        if agent_type:
            wt_name = (
                path.rstrip("/").rsplit("/", 1)[-1]
                if path else str(rec.get("worktree_name") or "")
            )
            # 形状判定走 shape.py 结构消歧单源：裸前缀 startswith("fenix/verify-")
            # 会把 verify- 开头 spec 名的遗产实现分支误判为 verifier 族，被
            # implementer 认领时家族误配跳过 → 遗产认领失效退化为全新建树
            # （admin-global-1791999865 同型）。
            _shape = branch_shape_is_verifier(branch, wt_name, spec_hint=spec_name)
            if _shape is None:
                legacy_family = None
            elif _shape:
                legacy_family = "verifier"
            else:
                legacy_family = "non-verifier"
            if legacy_family is not None:
                claimant = "verifier" if agent_type == "verifier" else "non-verifier"
                if claimant != legacy_family:
                    self.logger.info(
                        "worktree_manager",
                        f"Reusable legacy for '{spec_name}' family mismatch "
                        f"(legacy={legacy_family}, claimant agent_type "
                        f"'{agent_type}') — skip claim, fresh create",
                    )
                    return None
        wt = Path(path) if path else None
        if wt is None:
            # 仅分支模式（fix-relint-redispatch-legacy，守卫/relint 打回）：成功收工
            # 后 worktree 已被 cleanup(success=True) 物理清理、仅分支留存完整已提交
            # 成果——在既有分支上重建载体（checkout）认领同一分支，MUST NOT 从
            # main HEAD 起新分支（继承首轮已提交工作）。仅在 path 为空时启用，
            # worktree 模式语义不变；分支不可解析或换壳失败 → fail-open 回退
            # 全新 create（遗产清除，防 sweeper 误豁免）。
            if not branch:
                self._pop_legacy_if_current(spec_name, rec)
                return None
            # 载体前缀按遗产分支形状选（code-review item f73657828755，对齐
            # shape.py 锚 2「create() 按 agent_type 定前缀（verifier →
            # verify-、其余 → impl-），从无歧义」）：写死 impl- 会给 verifier
            # 族仅分支遗产生成 impl- 目录名，目录锚失真为实现族，无
            # spec_hint/分支锚语境的形状判定会误判家族。判定走 shape.py
            # 结构消歧单源（入参与上方家族校验同款），形状不可辨维持 impl-
            # （历史缺省）。
            _rebuild_prefix = (
                "verify"
                if branch_shape_is_verifier(branch, "", spec_hint=spec_name)
                else "impl"
            )
            wt_path = self.create_worktree_on_branch(
                spec_name, branch, prefix=_rebuild_prefix,
            )
            if wt_path is None:
                self._pop_legacy_if_current(spec_name, rec)
                self.logger.info(
                    "worktree_manager",
                    f"Branch-only legacy for '{spec_name}' cannot be re-checked out "
                    f"(branch={branch or 'none'}) — fresh create",
                )
                return None
            # ── 第三段：出册（code-review item d6c32c0b63b6）──锁内复核快照
            # 条目未被覆盖登记顶替后才 pop；复核失败＝新登记在场，不认领、
            # 不写 _active_reuse，交全新建树（新遗产的 reuse 认领与清扫豁免
            # 保持完整）。
            if not self._pop_legacy_if_current(spec_name, rec):
                # code-review item 7de4a90300f2：放弃认领前回收上方
                # create_worktree_on_branch 刚建好的载体（该调用已把新
                # worktree 登记进 _active_worktrees 并 checkout 目标分支）
                # ——git 不允许同分支双 worktree，遗弃残留会钉住分支，令
                # 后续对同一分支的仅分支认领失败、fail-open 退化为全新建树，
                # 丢掉该路径要继承的首轮已提交成果。remove 只回收载体、
                # 不删分支（分支承载首轮已提交成果，绝不能 branch -D）；
                # remove 失败/异常仅留痕不抛出，discard/_wt_branches 摘除
                # 无条件执行，不留清扫豁免残留。
                try:
                    res = subprocess.run(
                        ["git", "-C", str(self.project_root), "worktree", "remove",
                         str(wt_path), "--force"],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=30,
                    )
                    if res.returncode != 0:
                        self.logger.warning(
                            "worktree_manager",
                            f"Branch-only legacy re-shell reclaim failed for "
                            f"'{spec_name}' ({wt_path}): "
                            f"{(res.stderr or '').strip()} — fresh create",
                        )
                except Exception as e:
                    self.logger.warning(
                        "worktree_manager",
                        f"Branch-only legacy re-shell reclaim error for "
                        f"'{spec_name}' ({wt_path}): {e} — fresh create",
                    )
                finally:
                    self._active_worktrees.discard(str(wt_path))
                    self._wt_branches.pop(str(wt_path), None)
                return None
            self._active_reuse[spec_name] = {"path": str(wt_path), "branch": branch}
            return wt_path, branch
        # 有效性判定收敛到 is_available 单源（interrupt-recovery-preserve D5）：
        # 目录存在 + git worktree 注册有效 + 分支可解析。判定口径与 repair
        # 换壳（resolve_repair_site）、recovery 保留一致，任何链路不自行拼装。
        valid = False
        try:
            valid = self.is_available(wt, branch) == WT_AVAILABLE
        except Exception:
            valid = False
        if not valid:
            # 失败出口同走复核出册（code-review item d6c32c0b63b6）：复核失败
            # ＝快照遗产已被覆盖登记顶替，不出册、新登记不受影响。
            self._pop_legacy_if_current(spec_name, rec)
            self.logger.info(
                "worktree_manager",
                f"Reusable legacy for '{spec_name}' no longer valid "
                f"(path={path or 'none'}, branch={branch or 'none'}) — fresh create",
            )
            return None
        # ── 第三段：出册（code-review item d6c32c0b63b6）──锁内复核快照条目
        # 未被覆盖登记顶替后才 pop；复核失败＝新登记在场，不认领、不写
        # _active_reuse，交全新建树（新遗产的 reuse 认领与清扫豁免保持完整）。
        if not self._pop_legacy_if_current(spec_name, rec):
            return None
        self._active_reuse[spec_name] = {"path": str(wt), "branch": branch}
        return wt, branch

    def _maybe_register_legacy_for_stale_lock(self, spec_name: str) -> None:
        """refresh_locks 释放陈锁时的遗产兜底注册（add-recovery-legacy-check D2）。

        若该 spec 已无在册锁、但有物理残留的 implementer worktree（孤儿目录），且
        该 worktree 当前未被活动集占用，则注册为遗产，避免被 cleanup_stale_worktrees
        直接回收（design D2「单点改动、无新增扫描」：复用 refresh_locks 的扫锁时机）。

        幂等：register_legacy 为覆盖式更新，已注册遗产不重复写。若该 spec 已在册
        遗产则跳过（不覆盖已有更早注册的遗产——更早注册的宽限期更短，应由其决定）。
        入口的 has_legacy 只是无锁快检（省后续目录扫描），权威判定在登记前与
        登记写同锁复核——code-review item fb49eca84deb：快检与登记写之间的窗口
        内，同 spec 收尾线程可能恰经 keep_for_reuse 登记带 reuse=True 的遗产，
        无锁覆盖会把 reuse 顶掉（下轮 create 认领失效退化为全新建树，宽限期后
        现场目录被 sweeper 当无主孤儿回收）。

        例外：分支三级兜底（get_branch_name/_wt_branches/_guess_branch_from_worktree）
        皆空时 register_legacy 对空 branch 直接早退不入册——该孤儿目录不获清扫豁免、
        将被 cleanup_stale_worktrees 正常回收，此时仅记 WARNING 留痕。
        """
        if self.has_legacy(spec_name):
            return
        wt = self.find_implementer_worktree(spec_name)
        if wt is None:
            return
        if str(wt) in self._active_worktrees:
            return  # 仍在活动集：未被清理，非孤儿，正常派发中
        branch = self.get_branch_name(wt) or self._wt_branches.get(str(wt))
        if not branch:
            branch = self._guess_branch_from_worktree(wt)
        if not branch:
            # 三级兜底皆空：register_legacy 对空 branch 直接 return 不入册，孤儿
            # worktree 未获清扫豁免。留痕说明放弃注册（对齐 keep_for_reuse 同型
            # 处理，code-review item 26cdfa042cf8）。
            self.logger.warning(
                "worktree_manager",
                f"Stale-lock legacy registration skipped for '{spec_name}': branch "
                f"unresolvable (wt={wt}) — no sweep exemption, orphan directory is "
                f"subject to cleanup_stale_worktrees reclaim",
            )
        # 原子段（code-review item fb49eca84deb）：has_legacy 复核 + 覆盖决定 +
        # 登记写全程持 _spec_lock_th，与 keep_for_reuse / register_legacy 的登记
        # 写互斥。写体走 _register_legacy_unlocked（本段已持锁，threading.Lock
        # 非重入，不得再走会重复取锁的 register_legacy）；「已在册不覆盖」与
        # 「空分支不入册」（register_legacy 对空 branch 直接早退的同语义）都在
        # 锁内判定，登记留痕照 register_legacy 口径移出锁外补记。
        with self._spec_lock_th:
            if self.has_legacy(spec_name) or not branch:
                return
            self._register_legacy_unlocked(spec_name, str(wt), branch)
        self._log_legacy_registered(spec_name, str(wt), branch)

    def _guess_branch_from_worktree(self, wt_path) -> str:
        """从 worktree 目录 HEAD 取分支名（register_legacy 兜底用）。"""
        try:
            br = subprocess.run(
                ["git", "-C", str(wt_path), "rev-parse", "--abbrev-ref", "HEAD"],
                capture_output=True,
                text=True,
                # 显式 UTF-8（code-review item 3847fde03f79）：text=True 缺省按
                # locale strict 解码，非 ASCII 分支名在非 UTF-8 locale 下抛
                # UnicodeDecodeError 使分支解析静默降级——与包内 dist_conflicts.py /
                # verify_report.py / repair_site.py 采集点同口径。
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
            if br.returncode == 0:
                branch = br.stdout.strip()
                # detached HEAD 时 rev-parse 返回字面量 "HEAD"（code-review item
                # c1c890cd48ff）：与 _physically_reclaim_legacy 的
                # branch != "HEAD" 守卫在源头对齐，过滤为空串交由调用方
                # `if not branch` 守卫承接，避免 "HEAD" 作为分支名入册误导。
                return "" if branch == "HEAD" else branch
        # 收窄捕获（code-review item 3847fde03f79）：subprocess.run 只会抛
        # SubprocessError（含 TimeoutExpired）或 OSError；解码异常已由上方
        # errors="replace" 消除，不再吞其他意外异常掩盖真实缺陷。
        except (subprocess.SubprocessError, OSError):
            pass
        return ""

    def _reclaim_expired_legacy(self, now: float | None = None) -> list:
        """宽限期兜底回收（add-recovery-legacy-check D2）：清扫器在扫孤儿前调用。

        对每条在册遗产，若注册时刻距今超过 LEGACY_GRACE_SECONDS（跟随孤儿清扫周期），
        视为无人收编而兜底回收：删除 worktree 目录 + 分支、记审计。返回被回收的
        spec 名列表（审计/测试用）。

        宽限期内（后继 run 尚在派发中）的遗产不动，交 merge 成功 / 重派逻辑处理。

        触发时机口径（code-review item 1ff2715901b2）：唯一调用点
        stale_sweep.cleanup_stale_worktrees 仅由 daemon 启动路径执行一次、无周期
        调度——本回收并非随孤儿清扫周期持续触发（「跟随孤儿清扫周期」仅指宽限
        时长与陈锁空闲阈值同源）；长驻 daemon 内新登记的遗产过期后滞留至下次
        重启才被本回收清除。
        """
        if not self._legacy:
            return []
        now = time.time() if now is None else now
        # 迭代前物化快照（code-review item 19fc3ac92552）：register_legacy
        # （runner 终态线程）/consume_legacy（merge-back 线程）/keep_for_reuse
        # 会在本回收运行期间增删 _legacy 同键，直接迭代 items() 会触发
        # "dictionary changed size during iteration" 并中断整轮回收；物化后
        # 迭代期间的增删不再作用于正在迭代的字典流（与 _release_spec_locks_of
        # 对 _spec_locks 的 sorted 快照同纪律）。
        # 物化本身收进 _spec_lock_th 临界区（code-review item 053ac6f9ebe4）：
        # list() 物化就是要迭代原字典，而登记侧 register_legacy 持本锁写
        # _legacy——物化若留在锁外，boot 清扫执行期间并发登记线程新增
        # _legacy 键（字典扩容）即在同一缺口抛 RuntimeError、中断整轮宽限期
        # 回收。锁内仅做快照拷贝（纯内存遍历，无 I/O），下方过期判定与物理
        # 回收照旧留锁外（与本方法 846 行 pop 段持锁口径一致；唯一调用点
        # stale_sweep.cleanup_stale_worktrees 不持本锁，无重入风险）。
        with self._spec_lock_th:
            legacy_snapshot = list(self._legacy.items())
        # 非 dict 记录守卫（code-review item 873493c07398，与 stale_sweep
        # cleanup_stale_worktrees 的 294379129b27 同表读取守卫口径对齐）：
        # _legacy 混入非 dict 记录时 rec.get 会 AttributeError 中断整轮
        # 宽限期回收（当前写入方均产出 dict，纯防御）。非 dict 记录保守
        # 跳过、不参与回收。缺 registered_at 键（或值非数值）的 dict 记录
        # 与非 dict 记录同款保守跳过、不参与回收（code-review item
        # fcc9cbe538f2）：原 rec.get("registered_at", 0) 以 0 兜底会使缺键
        # 记录恒判过期、立即进入物理回收序列（worktree remove/prune 与
        # 可能的 branch -D），同表两种「不完整记录」取相反保守方向；本链
        # 按「无法证明过期即不回收」处置，与文件其余位置哲学一致（locks
        # _release_spec_locks_core 缺 _lock_since 保守跳过、
        # _stale_lock_owner_dead 缺判据保守判活）。
        # registered_at 数值判定排除 bool（code-review item 1717a01ad79d，
        # 与 repair_site.claim_legacy_for_repair 27158473324b 同款守卫对齐）：
        # bool 是 int 子类，registered_at=True 会通过 isinstance 判定且
        # now - True 恒超宽限期，被误判过期进入物理回收序列（worktree
        # remove + 可能的 branch -D），与本链「无法证明过期即不回收」的
        # 保守口径相反——bool 按「无法证明过期」跳过回收（纯防御：登记
        # 写侧 _register_legacy_unlocked 恒写 time.time() 数值）。
        expired = [
            spec
            for spec, rec in legacy_snapshot
            if isinstance(rec, dict)
            and isinstance((ts := rec.get("registered_at")), (int, float))
            and not isinstance(ts, bool)
            and now - ts > LEGACY_GRACE_SECONDS
        ]
        # expired 为空提前返回（code-review item 5072c900cd3b）：下方 STATE
        # 快照仅供过期条目的冻结保全守卫消费，无过期条目即无消费者——daemon
        # 生命周期内的常态（全部遗产仍在宽限期内）不再多做一次 STATE 读取与
        # 解析；此时循环体不执行、返回值同为 []，与既有「无回收」语义一致
        # （调用点 stale_sweep.cleanup_stale_worktrees 不消费返回值）。
        if not expired:
            return []
        # 冻结保全现场守卫的 STATE 快照（fix-fasttrack-freeze-branch-preservation
        # R3）：整轮至多解析一次，逐条复用同一快照（与 stale_sweep 清扫段的
        # state_entries 单次读取同口径）。
        reclaim_states = self._read_state_entries()
        reclaimed: list = []
        for spec in expired:
            # ── 冻结保全现场守卫（fix-fasttrack-freeze-branch-preservation
            # R3）── spec frozen+_frozen_hold（R1 冻结即保管的在册登记）时跳过
            # 本条回收并 WARNING 留痕：本链的 `_physically_reclaim_legacy` 以
            # 无保护 `branch -D` 收尾（既有缺口，stale_sweep
            # _branch_protected_by_state 注释已点名），不守卫即 single-app
            # 事故删除者（启动清扫 → 过期遗产回收 → 实现分支被删）。
            # 守卫必须在出册（pop）**之前**：出册后跳过会永久丢失登记，目录
            # 随之失去清扫豁免反被孤儿清扫拾取——记录保持在册，宽限期豁免与
            # reuse 认领继续生效；人工解冻清 `_frozen_hold` 后下一轮自然放行。
            frozen_kept, frozen_reason = self._spec_frozen_hold_kept(
                spec, states=reclaim_states
            )
            if frozen_kept:
                self.logger.warning(
                    "worktree_manager",
                    f"Skip legacy reclaim for '{spec}' — {frozen_reason}，"
                    f"过期遗产保留在册（worktree/branch 待解冻续做），"
                    f"解冻后下轮清扫自然回收",
                )
                continue
            # pop、宽限期复核与放回全程持 _spec_lock_th（对齐 consume_legacy
            # 同款复核 0d5c6c7e148e 的持锁口径）：全程无锁时，pop 取到超期旧
            # 记录进入物理回收的间隙内，同 spec 可能被并发 register_legacy
            # 以相同 branch 覆盖登记（仅分支模式守卫拒绝重派可复用同一分支
            # 名），回收序列 branch -D 会删掉新登记仍在宽限期内的同分支遗产。
            # 临界区内只做字典读写（threading.Lock 非重入；唯一调用点
            # stale_sweep.cleanup_stale_worktrees 不持本锁），物理回收照旧
            # 留锁外。branch -D 时刻残余的再登记窗口由
            # _physically_reclaim_legacy 删分支前的同 spec 同分支宽限期
            # 复核兜住（code-review item 0bc6f9f9e69f）。
            with self._spec_lock_th:
                rec = self._legacy.pop(spec, None)
                # pop 后复核宽限期（code-review item 0d5c6c7e148e）：快照与
                # pop 之间该 spec 可能被 register_legacy 覆盖登记（再次死亡，
                # registered_at=now），pop 取出的是当前新记录；仍在宽限期内
                # 则放回出册位并跳过本条，不提前回收新遗产。setdefault 而非
                # 直接赋值，避免覆盖此间隙内更新的登记。
                # registered_at 显式数值判定（code-review item aa38592f6e0f，
                # 与上方快照侧 fcc9cbe538f2 的保守口径一致）：原
                # rec.get("registered_at", 0) 以 0 兜底会使缺键/非数值记录恒
                # 判「宽限期已过」不放回，出册后直接进入 worktree remove +
                # branch -D 物理回收序列，与快照侧「无法证明过期即不回收」
                # 相反——非数值/缺键按「无法证明未过期」保守放回出册位并
                # 跳过本条（纯防御：快照侧已要求数值 ts 才入 expired，登记
                # 写侧 _register_legacy_unlocked 恒写数值 registered_at）。
                # 非 dict 记录守卫（code-review item e051b762213e，与同文件
                # 其余 _legacy 读取点 16a559a09f44 / 873493c07398 等的
                # isinstance 先行纪律对齐）：快照与 pop 之间 _legacy[spec]
                # 被换入异形记录时 rec.get 在持锁临界区内抛 AttributeError、
                # 中断整轮启动期宽限期回收循环——非 dict 记录按「无法证明
                # 未过期」同款保守放回出册位并跳过本条（纯防御：快照侧
                # fcc9cbe538f2 已要求 isinstance(rec, dict) 才入 expired，
                # 登记写侧恒产出 dict）。
                if rec is not None and (
                    not isinstance(rec, dict)
                    or not isinstance((ts := rec.get("registered_at")), (int, float))
                    # bool 是 int 子类须显式排除（code-review item
                    # 1717a01ad79d，repair_site 27158473324b 同款守卫）：
                    # registered_at=True 恒判「宽限期已过」不放回、直接进入
                    # 下方物理回收序列——bool 按「无法证明不在宽限期」保守
                    # 放回出册位并跳过本条。
                    or isinstance(ts, bool)
                    or now - ts <= LEGACY_GRACE_SECONDS
                ):
                    self._legacy.setdefault(spec, rec)
                    rec = None
            if rec is None:
                continue
            path = rec.get("path", "")
            branch = rec.get("branch", "")
            self.logger.warning(
                "worktree_manager",
                f"Legacy grace period expired for '{spec}' — sweeper reclaiming "
                f"worktree={path} branch={branch}",
            )
            self._physically_reclaim_legacy(
                spec, rec, failure_label="sweeper reclaim",
            )
            reclaimed.append(spec)
        return reclaimed

    def _physically_reclaim_legacy(
        self, spec_name: str, rec: dict, *, failure_label: str,
    ) -> None:
        """对单条已出册遗产执行物理回收序列（consume / sweeper 共用单一实现）。

        完整销毁序列：git worktree remove --force → 失败且目录仍在时 rmtree
        兜底 → worktree prune → branch -D（跳过 HEAD）。rmtree 兜底统一采用
        较保守的 wt.exists() 判定，避免对已消失目录无条件 rmtree。

        三步彼此隔离容错（code-review item 2e481b11b82f）：任一步失败仅记
        WARNING、不向上抛，且不阻断后续步骤——调用方（consume / sweeper）已
        先行出册、无重试入口，单 try 短路会让死亡分支与目录长期残留
        （``failure_label`` 供两个入口区分失败日志文案）。prune 随每条记录执行
        （幂等），统一取代原先 consume 单次 / sweeper 循环收尾单次的两种落点。
        """
        path = rec.get("path", "")
        branch = rec.get("branch", "")
        if path:
            wt = Path(path)

            def _rmtree_fallback() -> None:
                # rmtree 兜底失败留痕（code-review item 8775e28ca392）：
                # ignore_errors=True 会把权限不足/文件被占用等部分或全部
                # 删除失败静默吞掉，目录残留无任何日志。失败仅记 WARNING
                # （含未删残留说明），不向上抛——与 branch -D / prune 同口径。
                # exists 判定保守前置：目录已消失则不做无条件 rmtree。
                if not wt.exists():
                    return
                try:
                    shutil.rmtree(str(wt))
                except OSError as e:
                    self.logger.warning(
                        "worktree_manager",
                        f"Legacy {failure_label} rmtree fallback failed for "
                        f"'{spec_name}': {e} — residual dir may remain at {wt}",
                    )

            # 删除前收尾清扫（code-review item d50610627782）：登记遗产的孤儿
            # 目录（daemon 重启、attempt 已死、cleanup 从未跑过）其残留子进程
            # 从未被收割——目录删除后它们成为 cwd 失效的永生孤儿（曾致存活检
            # 测永久受骗）。与 cleanup / cleanup_orphans / stale_sweep /
            # keep_for_reuse 四条删除或保留目录的路径同口径。
            try:
                self._kill_worktree_strays(wt.name)
            except Exception as e:
                # 杀残留异常隔离（code-review item 6bea25616b59，与
                # cleanup_orphans 的 5f3dee9b3ef8 整改口径对齐）：残余未预期
                # 异常不穿出本方法中断 _reclaim_expired_legacy 的回收循环与
                # consume_legacy 收编路径，WARNING 留痕后继续后续步骤。
                self.logger.warning(
                    "worktree_manager",
                    f"Legacy {failure_label} stray-kill failed for "
                    f"'{spec_name}': {e}",
                )
            # 删除前留档（code-review item d1735b0c555f，cleanup_orphans
            # docstring 声明的 MUST 不变量）：本方法面对的正是未提交半成品
            # （register_legacy：死亡 run 的未提交半成品目录保留），销毁前做
            # stash create 快照引用供事后取证；失败仅 WARNING，不阻断删除。
            try:
                self._snapshot_dirty_worktree(wt, branch or None)
            except Exception as e:
                # 快照异常隔离（code-review item 6bea25616b59，同上款口径）：
                # 失败仅 WARNING，不阻断删除序列与整轮回收循环。
                self.logger.warning(
                    "worktree_manager",
                    f"Legacy {failure_label} snapshot failed for "
                    f"'{spec_name}': {e}",
                )
            try:
                res = subprocess.run(
                    ["git", "-C", str(self.project_root), "worktree", "remove", str(wt), "--force"],
                    capture_output=True,
                    text=True,
                    # encoding/errors（code-review item 3847fde03f79）：缺省按
                    # locale strict 解码，非 ASCII 路径会使解码异常被下方 except
                    # 误判为 remove 失败——与 _guess_branch_from_worktree 同口径。
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                )
                if res.returncode != 0:
                    _rmtree_fallback()
            except Exception as e:
                self.logger.warning(
                    "worktree_manager",
                    f"Legacy {failure_label} worktree-remove failed for "
                    f"'{spec_name}': {e}",
                )
                # 异常兜底（code-review item 7ad969aa114b）：remove 抛异常
                # （TimeoutExpired / OSError）时目录可能仍在，与 returncode != 0
                # 分支同款做 rmtree 兜底——否则残留目录继续被存活探测当作有效
                # worktree 且无重试入口；兜底失败按同款口径留痕，不向上抛。
                _rmtree_fallback()
        # prune 提前到 branch -D 之前（code-review item 41d5c0def055）：remove
        # 失败而 rmtree 兜底成功时，该 worktree 的注册（.git/worktrees 条目）
        # 尚未清理，branch -D 会因「分支仍被该 worktree checkout」被 git 拒绝
        # 且记录已出册无重试入口，死分支就此残留；先 prune 清掉陈旧注册再删
        # 分支，对齐 cleanup() rmtree 兜底块内先 prune 再 branch -D 的成功次序
        # （prune 幂等，remove 成功的正常路径为 no-op）。
        try:
            res = subprocess.run(
                ["git", "-C", str(self.project_root), "worktree", "prune"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
            if res.returncode != 0:
                self.logger.warning(
                    "worktree_manager",
                    f"Legacy {failure_label} prune failed for '{spec_name}': "
                    f"{(res.stderr or '').strip()[:200]}",
                )
        except Exception as e:
            self.logger.warning(
                "worktree_manager",
                f"Legacy {failure_label} prune failed for '{spec_name}': {e}",
            )
        if branch and branch != "HEAD":
            # ── branch -D 前同 spec 再登记复核（code-review item 0bc6f9f9e69f）──
            # 调用方出册（pop）时刻的锁保护只覆盖 pop 瞬间：物理回收刻意留锁外
            # 执行，worktree remove/prune 的耗时窗口内同 spec 可能被并发
            # register_legacy 以相同 branch 重新登记（仍在宽限期内的新遗产）——
            # 此处直接删分支会删掉新登记遗产的分支，pop 时刻的锁保护对
            # branch -D 并不完整。删分支前持锁快照复核 _legacy：命中同 spec
            # 同 branch 且仍在宽限期内的登记则跳过删分支、仅保留上方已完成的
            # 目录回收（分支留给新遗产收编）。锁内只做字典读判定（_spec_lock_th
            # 为 threading.Lock 非重入；两个调用点 consume_legacy /
            # _reclaim_expired_legacy 均在锁外调用本方法，无重入死锁）。
            with self._spec_lock_th:
                cur = self._legacy.get(spec_name)
                # registered_at 显式数值判定（code-review item ab9001591e5c，
                # 与快照侧 fcc9cbe538f2 / pop 后复核侧 aa38592f6e0f 同表保守
                # 口径对齐）：原 cur.get("registered_at", 0) 以 0 兜底会使
                # 缺键记录恒判「非宽限期内」，刚并发再登记的新遗产被误判
                # 放行删分支；值为非数值时 time.time() 相减在持锁临界区内
                # 抛 TypeError 穿出本方法（consume_legacy /
                # _reclaim_expired_legacy 回收循环均无兜底）中断整轮清扫
                # ——缺键/非数值按「无法证明不在宽限期内」保守判命中、
                # 跳过删分支（纯防御：登记写侧 _register_legacy_unlocked
                # 恒写数值 registered_at）。
                re_registered = (
                    isinstance(cur, dict)
                    and cur.get("branch") == branch
                    and (
                        not isinstance(
                            (ts := cur.get("registered_at")), (int, float)
                        )
                        # bool 是 int 子类须显式排除（code-review item
                        # 1717a01ad79d，repair_site 27158473324b 同款守卫）：
                        # registered_at=True 恒判「宽限期已过」、放行删分支
                        # ——bool 按「无法证明不在宽限期内」保守判命中、
                        # 跳过删分支。
                        or isinstance(ts, bool)
                        or time.time() - ts <= LEGACY_GRACE_SECONDS
                    )
                )
            if re_registered:
                self.logger.warning(
                    "worktree_manager",
                    f"Legacy {failure_label} branch-delete skipped for "
                    f"'{spec_name}': 同 spec 同分支 '{branch}' 已被并发再登记"
                    f"（宽限期内）— 仅回收目录，分支留给新遗产",
                )
                return
            # ── 分支在飞引用保护（code-review item 77071d383b94）──
            # 删分支前复核该分支是否被 STATE 在飞/待收口 spec 引用
            # （implementing/implemented/testing/带 _recovery_resume 的 ready、
            # blocked+frozen+_frozen_hold 冻结保持），与 stale_sweep 孤儿清扫
            # 删分支同口径：命中则保留分支、仅回收 worktree 目录——否则冻结
            # 保持 spec 的分支被登记为遗产且宽限期耗尽时会被删，解冻后续做
            # 降级为从零重派。STATE 不可解析时 _branch_protected_by_state
            # 保守返回保留，不按「无引用」放行删除。
            kept, reason = self._branch_protected_by_state(branch)
            if kept:
                self.logger.warning(
                    "worktree_manager",
                    f"Legacy {failure_label} branch-delete skipped for "
                    f"'{spec_name}': 分支在飞引用保护保留 '{branch}'（{reason}）"
                    f"— worktree 目录已回收，分支留待恢复/后继 run 收编",
                )
            else:
                try:
                    res = subprocess.run(
                        ["git", "-C", str(self.project_root), "branch", "-D", branch],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=10,
                    )
                    if res.returncode != 0:
                        # 非零（如分支仍被其他 worktree checkout、引用锁定）时
                        # 分支会静默残留，记 WARNING 留痕（code-review item 20c7ad71a648）。
                        self.logger.warning(
                            "worktree_manager",
                            f"Legacy {failure_label} branch-delete failed for "
                            f"'{spec_name}': "
                            f"{(res.stderr or '').strip()[:200]}",
                        )
                except Exception as e:
                    self.logger.warning(
                        "worktree_manager",
                        f"Legacy {failure_label} branch-delete failed for "
                        f"'{spec_name}': {e}",
                    )

