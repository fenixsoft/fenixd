"""locks.py — G3 锁治理/进程判活（refactor-giant-classes D1/D5）。

原为 WorktreeManager 的 10 个方法（`core/worktree_manager/_legacy.py`），
原样搬移为 mixin（方法体零改动）。跨组协作仍经宿主实例 `self.<method>`。

D3 patch 缝隙：本组使用 subprocess/time 等模块名，经包命名空间（__init__.py
re-export）或模块顶部导入均可——mock.patch("core.worktree_manager.subprocess.run")
修改的是 subprocess 模块对象本身，全进程共享，patch 依旧生效。
"""

from __future__ import annotations

import glob
import os
import re
import signal
import subprocess
import time

from core.agent_runner.run_files import run_spec_part  # noqa: E402
from core.platform import api as pal  # noqa: E402

from core.worktree_manager import _is_claude_process  # noqa: E402
from core.worktree_manager.constants import (  # noqa: E402
    PROCESS_SCAN_CACHE_SECONDS,
    STALE_LOCK_IDLE_SECONDS,
    STALE_LOCK_SWEEP_LOCK_AGE_CAP_SECONDS,
)


# pgrep 匹配名 slug 白名单守卫单源（code-review item 033018dfcae3，词表
# [A-Za-z0-9._-] 即 spec/worktree 目录名 slug 口径，与 _register_spec_locks
# 的登记告警同词表）：re.escape 按 Python 正则语法生成转义，其中 -、[、{ 等
# 的反斜杠形在 pgrep 的 POSIX ERE 中语义未定义（glibc 容忍口径与文档不一致），
# 匹配名含词表外字符时 pattern 最坏被 pgrep 整体拒绝（returncode 非 0 → 按
# 无进程处理）。消费方（_pgrep_spec_process / _worktree_has_live_process）
# 守卫不命中即不走 pgrep、按无进程返回——与 pgrep 不可用的既有保守语义一致，
# 调用方以 run 流新鲜度做二次确认兜底。Python re 消费点（_kill_worktree_strays
# 的 cmdline/argv 匹配）不在守卫范围：re.escape 产物在 Python 方言内语义
# 确定，豁免依据见该处注释。
def _pgrep_name_in_slug_whitelist(name: str) -> bool:
    """pgrep 匹配名是否属 slug 词表（[A-Za-z0-9._-]）——跨正则方言守卫单源。"""
    return bool(re.fullmatch(r"[A-Za-z0-9._-]+", name))


# pgrep 基础设施异常降级留痕的时间窗去重（code-review item 17081f08ded9）：
# _pgrep_spec_process 的消费链 _spec_process_alive（5s 缓存）在扫描异常时不落
# 缓存（code-review item feaf4e5208a0，防「判活不可用」被固化成「确定无进程」
# ），故障期内派发热路径/refresh_locks 每次判活都会真实重跑 pgrep 并再次命中
# 异常——逐次 WARNING 会在 pgrep 长期不可用时按 spec × 判定频度刷屏。按
# spec 名记最近留痕时刻，窗口内同 spec 只 WARNING 一次（不同 spec 各留一条，
# 排障时仍能看出受影响面）；窗口过期后再次异常照常留痕，pgrep 恢复即自然
# 停更。模块级状态即进程级语义：pgrep 基础设施故障本就是全局性的，多实例
# （测试）共享只影响留痕频度、不影响判活结果；写入方均在 _spec_lock_th 临界
# 区或启动清扫单线程路径，普通 dict 与 _proc_scan_cache 同款即可。
_PGREP_DEGRADE_WARN_INTERVAL_SECONDS = 60.0
_pgrep_degrade_warn_state: dict[str, float] = {}


class G3LockMixin:
    """G3 锁治理/进程判活——纯工具层，低耦合（design D1 表 A G3）。"""

    @staticmethod
    def _lock_spec_name(lock_key: str) -> str:
        """锁 key（``<spec>:<agent_type>``）→ spec 名。

        按首个冒号截断：spec 名含 ``:`` 时被截为冒号前缀，与登记端整名失配
        （code-review item ecc59bdc97a2）。不在此改 rsplit(":", 1) 的原因
        （原「cleanup finally 在 lifecycle.py 内裸解析造两套口径」的理由已
        失效：cleanup finally 已收敛为调用 _release_spec_locks_core 单源，
        全仓不再有 lifecycle.py 侧的裸 split/partition 锁键解析）：锁键的
        「首个冒号」解析口径现单源于本文件（本方法 / _lock_family_prefix /
        _release_spec_locks_core 的家族过滤同款切分），单改本方法为
        rsplit 会与同文件家族过滤口径分叉、须族内同改；现行防线是登记
        入口（_register_spec_locks 与 lifecycle.create 主登记路径）的
        slug 白名单 WARNING 告警（词表 ``[A-Za-z0-9._-]``，冒号本在词表
        外，与 _pgrep_spec_process 的 slug 白名单注释同口径），见该方法。
        残余面：冒号 spec 名下摘锁与闸门比对均按截断名失配——
        has_active_worktree / cleanup finally（经 _release_spec_locks_core
        单源，同按首个冒号截断）的摘锁比对恒 False/错配，闸门误判无锁
        （下游 create 精确键检查与 _stale_lock_owner_dead 兜底住双派发，
        代价退避空转）、cleanup 摘不到对应锁（refresh_locks 陈锁清扫
        兜底）；has_active_lock 整键精确比对不受影响。
        """
        return lock_key.split(":")[0]

    @staticmethod
    def _lock_family_prefix(lock_key: str) -> str | None:
        """锁 key（``<spec>:<agent_type>``）→ 该族 worktree/run 流的目录前缀。

        create() 的前缀裁定两族形状（lifecycle.create：verifier → "verify"，
        其余 agent_type → "impl"，与 cleanup finally / keep_for_reuse 的
        verifier/non-verifier 家族口径同源）；repair 键（repair_lane
        ._claim_repair_site 登记的 ``<spec>:repair``）单独映射 "repair"
        （code-review item e622a1c358b3）——repair 载体换壳态经
        create_worktree_on_branch 默认前缀即 ``repair-<spec>-<ts>``（queries
        ._WT_NAME_PREFIXES 同词表），run 流恒名 ``repair-<spec>-<ts>.jsonl``
        （runner repair run_id），按 impl 判活会把活 repair 误判死（换壳态
        进程扫描与流 mtime 双双落空、_lock_young 又因该键缺 _lock_since
        豁免失效；原地态 impl- 载体由 repair- 流新鲜度兜底覆盖）。该键缺
        _lock_since 的保守摘除守卫依赖不因此改变（98ad40e18a38 口径）。
        解析不出 agent_type（无 ":" 或空后缀）返回 None：调用方（refresh_locks
        陈锁回收）退回 spec 粒度保守判活，宁多留不误放。
        """
        agent_type = lock_key.partition(":")[2]
        if not agent_type:
            return None
        if agent_type == "verifier":
            return "verify"
        if agent_type == "repair":
            return "repair"
        return "impl"

    def _register_spec_locks(
        self, spec_name: str, extra_families: tuple[str, ...] = (),
    ) -> None:
        """按 spec 名重建两把锁（impl + verify），与 create() 的 key 形态一致。

        孤儿进程可能来自任一 agent 类型，进程表只能证明「该 spec 仍有活跃
        worktree」而无法可靠区分前缀，因此两把一起登记，宁可多拦不漏放。

        extra_families（code-review item d5a2f179592c）：探测到 impl/verify
        两族之外的载体族时并入登记对应族锁键（当前词表仅 ``repair``——
        repair- 前缀载体与 repair-*.jsonl 流，锁键 ``{spec}:repair`` 与
        repair_lane._claim_repair_site 同键形态、_lock_since 同步补写），
        使 daemon 重启后的重建锁与真实持锁者同族、家族过滤判活
        （refresh_locks / has_active_worktree 的 repair 族补扫按
        prefixes=("repair",) 探测）能持续保护在飞 repair，而不是让错族保护
        锁在年轻锁豁免（STALE_LOCK_IDLE_SECONDS）一过后被陈锁链按 spec
        前缀全摘、对在飞 repair 放行同 spec 双派发；词表外取值不识别即忽略
        （无既有锁键形态，宁缺勿造）。

        cc3fc088a7db 依赖边界声明：create() 的锁键词表覆盖 fast-track /
        implementer / planner-plan / planner-judge / verifier / code-fix 六种
        agent_type，而本进程判活重建只登记 implementer / verifier 两族。后果
        有界：spec 级探针 has_active_worktree(spec) 仍按 ``<spec>:`` 前缀匹配
        拦截（宁可多拦），仅 runner 侧按 agent_type 精确键的
        has_active_lock(spec, "<agent_type>") 对未登记族（fast-track、code-fix
        等）恒 False——attempt 级并行保护对该族失效，失效方向保守（放行而非
        误拦）。调用方依赖该族探针做 attempt 级互斥前，须先扩展此处的登记
        词表（或为进程 cmdline→agent_type 建立可靠解析）。

        add 与 _lock_since 写入全程持 _spec_lock_th（code-review item
        776cffc0a278），与 create / release_spec_lock 的加锁纪律对齐。

        owner 登记（fix-worktree-lock-release-degrade-gate D1/D3）：本写点无
        run 上下文，owner=None（_spec_lock_owners 无条目等价）——acquire 陈锁
        清扫对 owner 未知的锁退回锁龄判据（保守，缺 owner=无法核对存活）。
        """
        # 登记入口 slug 白名单告警（code-review item ecc59bdc97a2，不硬拒绝）：
        # 锁键 ``<spec>:<agent_type>`` 的解析端（_lock_spec_name /
        # _lock_family_prefix / _release_spec_locks_core 家族过滤）按首个冒号
        # 切分，spec 名含白名单（[A-Za-z0-9._-]，与 _pgrep_spec_process 的
        # spec/worktree 目录名 slug 口径同词表）外字符（典型 ``:``）时整名
        # 与截断名失配。此处只 WARNING 留痕不拒绝登记：拒绝会让进程表重建
        # 路径（daemon 重启 + 活子进程）失去锁保护，失败方向是放大双派发
        # 而非收敛。残余面：create() 主登记路径在 lifecycle.py 内直写
        # _spec_locks 不经本方法（同款 slug 白名单 WARNING 已由其登记入口
        # 自带）；cleanup finally 的摘锁已收敛到 _release_spec_locks_core
        # 单源、不再有 lifecycle.py 侧的裸 split 解析。口径关系与失配后果
        # 详见 _lock_spec_name docstring。
        if not re.fullmatch(r"[A-Za-z0-9._-]+", spec_name):
            self.logger.warning(
                "worktree_manager",
                f"Spec name '{spec_name}' contains characters outside the "
                "slug whitelist [A-Za-z0-9._-]; lock keys are parsed as "
                "'<spec>:<agent_type>' splitting at the FIRST ':', so gate "
                "matching and stale-lock release may miss this spec's locks "
                "(code-review item ecc59bdc97a2)",
            )
        with self._spec_lock_th:
            self._spec_locks.add(f"{spec_name}:implementer")
            self._lock_since[f"{spec_name}:implementer"] = time.time()
            self._spec_lock_owners.pop(f"{spec_name}:implementer", None)
            self._spec_locks.add(f"{spec_name}:verifier")
            self._lock_since[f"{spec_name}:verifier"] = time.time()
            self._spec_lock_owners.pop(f"{spec_name}:verifier", None)
            for family in extra_families:
                # repair 族并入登记（code-review item d5a2f179592c）：锁键
                # {spec}:repair 与 _lock_since 补写同 _claim_repair_site 认领
                # 形态（8e277da0e9a4——缺龄键的保守摘除守卫会跳过，陈锁链路
                # 摘锁落空）；owner 同 impl/verify 两把（本写点无 run 上下文，
                # owner=None 等价）。词表外 family 忽略，不造新键形态。
                if family == "repair":
                    self._spec_locks.add(f"{spec_name}:repair")
                    self._lock_since[f"{spec_name}:repair"] = time.time()
                    self._spec_lock_owners.pop(f"{spec_name}:repair", None)

    def _release_spec_locks(
        self, spec_name: str, reason: str, not_after: float | None = None,
        lock_key: str | None = None,
    ) -> list:
        """释放该 spec 的全部在册锁，返回被释放的 key（已不在册则返回空）。

        薄委托（code-review item 53b7d6a78045）：摘锁口径单源在
        ``_release_spec_locks_core``（与 legacy_registry._release_spec_locks_of
        同一底层实现，lock_key/family/not_after 三维可选），本方法保持既有签名
        （reason 供调用方表达语境、实现不消费）与行为不变。

        lock_key（code-review item 216784713669，refresh_locks 家族过滤回收
        专用）：传入时只摘这一把锁键——家族过滤判活只证明了本族已死，同 spec
        在飞他族锁的生死未判定，全摘会让其失去锁保护（重开双派发窗口）；None
        保持既有「按 spec 名全摘」语义（has_active_worktree 调用方不变）。

        not_after：入口时刻守卫（code-review item cec36ef4e1fb，与 cleanup
        finally 的 cleanup_entry_ts 同款）——仅摘除 _lock_since 不晚于该时刻
        的在册锁。判定链（进程扫描 / 流 mtime）在持锁之前完成，期间并发
        create() / _register_spec_locks 重新登记的同键新锁 _lock_since 晚于
        入口时刻，跳过不误删，防止新 run 在 create 到子进程可被进程表扫到
        的构建窗口内失去锁保护（重开双派发窗口）；None 表示不设限（行为同
        旧版）。
        """
        return self._release_spec_locks_core(
            spec_name, not_after=not_after, lock_key=lock_key,
        )

    def _release_spec_locks_core(
        self, spec_name: str, not_after: float | None = None,
        lock_key: str | None = None, family_verifier: str | None = None,
        exclude_repair: bool = False,
    ) -> list:
        """spec 摘锁单一底层实现（code-review item 53b7d6a78045）。

        locks._release_spec_locks（lock_key 精确摘除 / spec 前缀全摘 + not_after）
        与 legacy_registry._release_spec_locks_of（spec 前缀 + not_after + family
        过滤）原各有一套并行实现，核心判定高度重叠、口径调整须同改两处且已出现
        能力分叉——收敛为此单源，后续调整摘锁纪律只改此处。四个可选维度的组合
        语义：lock_key 传入时精确匹配该键（spec_name 不参与匹配），否则按
        ``<spec>:`` 前缀匹配；family_verifier 按 "verifier"/"non-verifier" 二族
        过滤锁键的 agent_type 后缀（code-review item 7fabab461c02 由 family 改名
        防混用：本参数取二族口径，与 _lock_young 的 family_prefix——
        _lock_family_prefix 前缀口径 verify/impl/repair——不同域，互传实参会造成
        过滤恒空或全量放行且静态检查无法发现）；exclude_repair 为 True 时额外
        排除 ``<spec>:repair`` 键（code-review item 2aef38a138ae）——"non-verifier"
        二族过滤按后缀 != "verifier" 判定，同 spec 在飞 repair 车道由
        repair_lane._claim_repair_site 认领登记的 ``{spec}:repair`` 键（后缀
        "repair"）同被命中：not_after 入口守卫只挡晚于收尾入口登记的新锁，
        挡不住先于收尾已认领的 repair 键，晚到 cleanup（defer 重试收尾等）与
        在飞 repair 车道并发时 repair worker 失去锁保护、重开同 spec 双派发
        窗口。repair 键的合法释放方是 repair_lane 直摘点（Thread 启动失败回滚
        / worker finally，均走 release_spec_lock 精确键，c0bb09091415），按 spec
        前缀全摘从来不是其释放路径，排除不产生摘锁泄漏。排除比较与
        family_verifier 同在 agent_type 后缀域（k.partition(":")[2]），不引入
        _lock_family_prefix 前缀口径（7fabab461c02 防混用口径不变）；缺省
        False 行为逐字不变（既有调用方零改动），后续 legacy_registry 同根因
        调用点可直接复用；not_after 仅摘 _lock_since
        不晚于该时刻的锁（None 不设限）。锁龄缺失（键在 _spec_locks 而无
        _lock_since 记录）按
        无法证明陈旧保守跳过摘除（code-review item 98ad40e18a38，与
        _lock_young「锁龄缺失按不年轻」同保守口径）：create /
        _register_spec_locks 之外可能存在只写 _spec_locks 不写 _lock_since
        的登记路径（repair_lane._claim_repair_site 的 ``<spec>:repair`` 曾
        是实例，8e277da0e9a4 起已随认领补写锁龄；守卫保留为未知登记路径的
        兜底防御），旧 ``get(k, 0.0)`` 兜底把这类新锁按远古时刻处理、恒过
        守卫被摘，判定链在飞期间并发登记的同键新锁失去保护（重开双派发
        窗口）。

        to_remove 计算与摘除全程持 _spec_lock_th（code-review item
        776cffc0a278）：无锁迭代 _spec_locks 时并发 create/cleanup 增删
        会抛 "Set changed size during iteration"，且摘除须与 _lock_since
        清理原子（纪律同 lifecycle.py:593 段）。调用方（has_active_worktree
        / refresh_locks / keep_for_reuse）均未持该非重入锁，锁内取锁无死锁
        风险。迭代用 sorted 快照（对齐 _release_spec_locks_of 既有纪律，
        消解 set 迭代序的非确定性），删除顺序不影响语义。
        """
        with self._spec_lock_th:
            to_remove = [
                k for k in sorted(self._spec_locks)
                if (
                    (k == lock_key)
                    if lock_key is not None
                    else (self._lock_spec_name(k) == spec_name)
                )
                and (
                    not_after is None
                    or (
                        # 缺 _lock_since 记录=无法证明陈旧，保守跳过摘除
                        # （code-review item 98ad40e18a38，口径见方法 docstring）
                        (since := self._lock_since.get(k)) is not None
                        and since <= not_after
                    )
                )
                and (
                    family_verifier is None
                    or (
                        (k.partition(":")[2] == "verifier")
                        if family_verifier == "verifier"
                        else (k.partition(":")[2] != "verifier")
                    )
                )
                # repair 键排除维（code-review item 2aef38a138ae）：与
                # family_verifier 同在 agent_type 后缀域，不引入
                # _lock_family_prefix 前缀口径；缺省 False 恒 True，行为不变。
                and (
                    (k.partition(":")[2] != "repair")
                    if exclude_repair
                    else True
                )
            ]
            for k in to_remove:
                self._spec_locks.discard(k)
                self._lock_since.pop(k, None)
                self._spec_lock_owners.pop(k, None)
            return to_remove

    def _lock_young(self, spec_name: str, family_prefix: str | None = None) -> bool:
        """该 spec 任一在册锁的锁龄 < STALE_LOCK_IDLE_SECONDS（create 构建窗口豁免）。

        family_prefix（code-review item 5d9601004a62，refresh_locks 家族过滤回收
        专用；code-review item 7fabab461c02 由 family 改名防混用：本参数取
        _lock_family_prefix 前缀口径 verify/impl/repair，与 _release_spec_locks_core
        的 family_verifier——"verifier"/"non-verifier" 二族口径——不同域，互传
        实参会造成过滤恒空或全量放行且静态检查无法发现）：
        传入时只考察该家族前缀（_lock_family_prefix 口径：verify/impl/repair）的在册
        锁，使构建窗口豁免与家族过滤判活同口径——本族陈锁不因同 spec 他族恰有
        年轻构建而被庇护跳过回收；None（缺省）保持 spec 全量扫描。
        has_active_worktree 调用点维持 spec 粒度（不传 family_prefix）：其陈锁释放按
        spec 全摘（含他族键），豁免须覆盖全部将被摘除的家族，按本族过滤会让
        他族年轻锁在全摘中失去锁保护、重开双派发窗口。

        锁龄缺失（历史锁未登记时刻）按不年轻处理——豁免只对确定年轻的锁生效，
        失败方向保守（宁可走既有陈锁回收，不额外放行）。

        迭代全程持 _spec_lock_th（code-review item 776cffc0a278，纪律同
        上方 _release_spec_locks）；调用方（has_active_worktree /
        refresh_locks）均未持锁，无嵌套取锁。
        """
        now = time.time()
        with self._spec_lock_th:
            for k in self._spec_locks:
                if self._lock_spec_name(k) != spec_name:
                    continue
                if family_prefix is not None and (
                    self._lock_family_prefix(k) != family_prefix
                ):
                    continue
                since = self._lock_since.get(k)
                if since is not None and (now - since) < STALE_LOCK_IDLE_SECONDS:
                    return True
            return False

    def _stale_lock_owner_dead(self, lock_key: str) -> tuple:
        """acquire 陈锁存活清扫的死亡判定（fix-worktree-lock-release-degrade-gate D3）。

        判据双源（任一命中即判死）：
        ① run 记录末行死亡判据：owner 已知且 ``.fenix/runs/<owner>.jsonl``
           （非归档）存在，末行事件 type ∈ ``RUN_TERMINAL_EVENT_TYPES`` ∪
           {"superseded"}——**比 liveness 存活判定单源口径有意多收 superseded**
           （弃置件即持锁主已死，10-26 事故形态正是尾行为 superseded 的陈锁）；
           liveness 侧判「在飞」保守正确、清扫侧判「持锁主死亡」必须含弃置件，
           两处口径分叉是实现要点。末行不可解析/文件不可读/大文件末行证据
           不足（有界模式不回退全量读，item 1d16e41a91be）一律 fail-open
           判活。
        ② 锁龄判据：run 记录不存在（或 owner 未知——_register_spec_locks /
           repair 车道等无 run 上下文登记点）且锁龄超过 early give-up cap
           （STALE_LOCK_SWEEP_LOCK_AGE_CAP_SECONDS，与 adaptive backoff
           预算封顶缺省同源）。owner 未知时仅本判据可用（缺 owner=无法核对
           存活，保守：锁龄未知/年轻一律判活）。

        返回 ``(dead, reason)``：dead=True 时 reason 为人类可读判据描述（调用
        方 WARNING 留痕消费）。只做判定不做摘除——调用方（create 早退段）持
        _spec_lock_th 临界区内调用，摘除由调用方锁内直做（本方法若自行摘锁须
        再取非重入锁，死锁）。

        liveness 尾读经函数级 import（防包初始化期 core.agent_runner.liveness →
        harness 链反向拉起本包的循环依赖，_NullLogger 延迟导入同款手法）。
        """
        owner = self._spec_lock_owners.get(lock_key)
        since = self._lock_since.get(lock_key)
        lock_age = (
            max(0.0, time.time() - float(since)) if since is not None else None
        )
        age_over_cap = (
            lock_age is not None
            and lock_age > STALE_LOCK_SWEEP_LOCK_AGE_CAP_SECONDS
        )
        if owner:
            run_file = self.project_root / ".fenix" / "runs" / f"{owner}.jsonl"
            if run_file.exists():
                from core.agent_runner.liveness import (  # noqa: E402 延迟导入防环
                    RUN_TERMINAL_EVENT_TYPES,
                    file_tail_event_type,
                )

                # 有界模式（code-review item 1d16e41a91be）：本判定经 create
                # 早退段在持 _spec_lock_th（全 spec 共享单锁）临界区内执行，
                # 末行跨窗/窗口内无完整行时不再回退全量逐行读 MB 级转录，
                # 证据不足返回 None 由下方 fail-open 判活——与 liveness 持锁
                # 消费两处先例（item 9888f747bd89 / 54825c3c4f73）同口径。
                tail_type = file_tail_event_type(
                    run_file, allow_full_fallback=False)
                if tail_type is None:
                    # 末行不可解析/不可读：fail-open 判活（错杀活锁 → 双派发）
                    return False, ""
                if (
                    tail_type in RUN_TERMINAL_EVENT_TYPES
                    or tail_type == "superseded"
                ):
                    return True, (
                        f"run record tail is terminal/superseded "
                        f"(type={tail_type}, owner={owner})"
                    )
                # 记录在飞且末行非死亡判据行：维持早退（宁可慢清扫不可错杀）
                return False, ""
            # run 记录不存在 → 判据②
            if age_over_cap:
                return True, (
                    f"run record missing and lock age {lock_age:.0f}s exceeds "
                    f"early give-up cap "
                    f"{STALE_LOCK_SWEEP_LOCK_AGE_CAP_SECONDS:.0f}s "
                    f"(owner={owner})"
                )
            return False, ""
        # owner 未知 → 仅判据②（锁龄判据）
        if age_over_cap:
            return True, (
                f"owner unknown and lock age {lock_age:.0f}s exceeds early "
                f"give-up cap {STALE_LOCK_SWEEP_LOCK_AGE_CAP_SECONDS:.0f}s"
            )
        return False, ""

    def _spec_process_alive(
        self, spec_name: str, prefixes: tuple[str, ...] | None = None,
    ) -> bool:
        """进程表中是否存在指向该 spec worktree 的进程（带短缓存）。

        进程消失/出现以缓存窗口（PROCESS_SCAN_CACHE_SECONDS）为粒度生效，
        避免派发热路径上的 pgrep 风暴。

        prefixes（code-review item 216784713669，refresh_locks 陈锁回收专用）：
        家族限定扫描——只匹配指定 worktree 前缀族（如 ("verify",)）的进程，使
        死家族的锁不被同 spec 他族活进程庇护。默认 None 保持 spec 粒度（
        has_active_worktree 派发闸门语义不变）。注入替身扫描器的契约只收
        spec 名（无家族维度），家族限定调用遇「调用帧级」TypeError（替身
        不收 prefixes= 关键字）即退回 spec 粒度（方向保守：只延后回收，
        不会误回收）；TypeError 源自扫描器实现内部（栈含被调帧）不再与
        契约降级同路静默——WARNING 留痕后同样退回 spec 粒度（code-review
        item 6283fbf0d943）。缓存键按扫描口径区分（spec
        粒度用裸 spec 名、家族限定用 (spec, prefixes) 二元组），互不串味。
        """
        now = time.monotonic()
        cache_key = spec_name if prefixes is None else (spec_name, prefixes)
        cached = self._proc_scan_cache.get(cache_key)
        if cached is not None and cached[0] > now:
            return cached[1]
        try:
            if prefixes is None:
                alive = bool(self._process_scanner(spec_name))
            else:
                try:
                    alive = bool(self._process_scanner(spec_name, prefixes=prefixes))
                except TypeError as e:
                    # TypeError 双源甄别（code-review item 6283fbf0d943）：替身
                    # 不收 prefixes= 的契约降级在本调用帧即抛（unexpected
                    # keyword argument 不进被调帧，栈仅剩本帧、tb_next 为
                    # None）；栈中还有更深帧即 TypeError 源自扫描器实现内部
                    # （错误参数传递/None 解引用前类型错误等），原实现与契约
                    # 降级同路静默会掩盖真实缺陷——WARNING 留痕后仍按 spec
                    # 粒度降级（方向保守不变：只延后回收，不会误回收）。
                    if e.__traceback__.tb_next is not None:
                        self.logger.warning(
                            "worktree_manager",
                            f"Family-scoped process scan for '{spec_name}' "
                            f"(prefixes={prefixes!r}) raised TypeError inside "
                            f"the scanner (not a stub-contract fallback): {e}",
                        )
                    alive = bool(self._process_scanner(spec_name))
        except Exception as e:  # 扫描异常视为不可用：保守按无进程处理并记日志
            self.logger.warning(
                "worktree_manager",
                f"Process scan failed for '{spec_name}' (treated as absent): {e}",
            )
            # 扫描异常不落缓存（code-review item feaf4e5208a0）：瞬时故障
            # （pgrep 超时/不可用）下的「判活不可用」不得在缓存窗口内被固化
            # 成「确定无进程」——不写缓存让下一次调用即重试真实扫描。本次仍
            # 按无进程返回，调用方以 run 流新鲜度做二次确认兜底；代价只是
            # 故障期内的重复扫描，不改变放行方向的既有保守语义。
            return False
        self._proc_scan_cache[cache_key] = (now + PROCESS_SCAN_CACHE_SECONDS, alive)
        return alive

    def _base_dir_leaf(self) -> str:
        """worktree 基目录末段目录名（slug 守卫，code-review item 5d78cd7f95e0）。

        _pgrep_spec_process / _worktree_has_live_process 的 pgrep pattern 与
        _kill_worktree_strays 的 cmdline token 原硬编码字面 ``worktrees/``，
        而 worktree.base_dir 可配置（fenixd.py 缺省 ``.claude/worktrees``，
        state_machine.py 亦可注入任意路径）——末段不叫 worktrees 时字面匹配
        恒落空（cmdline 归属判活只剩 run 流新鲜度兜底，残留清扫只剩 cwd
        分支），且无告警提示该耦合。改为按 self.base_dir 真实末段拼装：
        末段非空且属 slug 词表（[A-Za-z0-9._-]，单源
        _pgrep_name_in_slug_whitelist）才采用；否则回落 ``worktrees``（与
        旧字面行为一致）并 WARNING 留痕——词表外目录名拼入 pgrep pattern
        须转义，其反斜杠形在 POSIX ERE 中语义未定义，守卫依据与
        _pgrep_spec_process 的 spec 名白名单同源。
        """
        leaf = os.path.basename(os.path.normpath(str(self.base_dir)))
        if _pgrep_name_in_slug_whitelist(leaf):
            return leaf
        self.logger.warning(
            "worktree_manager",
            f"worktree.base_dir '{self.base_dir}' leaf segment is empty or "
            "outside slug whitelist [A-Za-z0-9._-]; pgrep/stray-sweep "
            "cmdline matching falls back to literal 'worktrees/' "
            "(code-review item 5d78cd7f95e0)",
        )
        return "worktrees"

    def _pgrep_spec_process(
        self, spec_name: str, prefixes: tuple[str, ...] = ("impl", "verify"),
    ) -> bool:
        """pgrep 匹配 cmdline 含 ``worktrees/{impl,verify}-<spec>-`` 的 agent 进程。

        prefixes（code-review item 216784713669）：家族限定扫描——refresh_locks
        陈锁回收按锁键的 agent_type 家族只扫本族前缀，使死家族的锁不被他族活
        进程庇护；缺省双族，行为同旧版。

        匹配串锚定 worktree 目录字面量（<prefix>-<spec>-<ts>），不匹配裸 spec 名，
        防止把无关进程当成持锁者；命中后还须经 ``_is_claude_process`` 确认程序为
        claude——测试子进程（dev-server 等）的 cmdline 同样含路径，agent 退出后
        成为永生孤儿，按路径匹配会把锁永久骗走。命中后再经
        ``_pid_in_project_worktrees`` 核对归属本项目（``worktrees/`` 字面匹配是
        全机性的，同机多项目同名 spec 会互相骗锁）。pgrep 不可用/超时时返回
        False（调用方以 run 流新鲜度做二次确认）。

        尾部锚定（code-review ffad20907ac6）：pattern 在 ``-{spec}-`` 之后
        要求时间戳段（``[[:digit:]]+``，create() 的 ts 恒为 int(time.time())
        纯数字）并以路径续接/空白/引号/行尾收尾（与 _worktree_has_live_process
        的锚定纪律一致）。裸 ``-{spec}-`` 尾随连字符在 spec 名互为前缀时过配
        ——fix-x 的 pattern 会命中兄弟 spec fix-x-y 的
        ``worktrees/impl-fix-x-y-<ts>``，其活进程持续把 fix-x 判存活、压制
        孤儿锁清理/重派。锚定后该形态后续字符非数字不再命中，语义等价于
        liveness._pgrep_live_attempt 命中后按 run_spec_part 全等归属的目录名
        解析（``{prefix}-{spec}-<纯数字>`` 同一尾部形状）；收紧只少误报，
        真实 agent cmdline 引用的目录名恒接时间戳，不引入漏报。
        """
        # spec 名字符白名单（code-review item de0ae18cadf3）：白名单外字符
        # （[、{ 等）若进入 pattern 须转义，而其反斜杠形在 pgrep 的
        # POSIX ERE 中语义未定义（glibc 容忍口径与文档不一致），pattern 最坏
        # 被 pgrep 整体拒绝（returncode 非 0 → 按无进程处理，方向保守不误
        # 放）。为消除跨正则方言的隐式依赖，spec 名含白名单（[A-Za-z0-9._-]，
        # spec/worktree 目录名 slug 口径）外字符即不走 pgrep，按无进程返回
        # ——与 pgrep 不可用的既有保守语义一致，调用方以 run 流新鲜度做二次
        # 确认兜底。守卫单源 _pgrep_name_in_slug_whitelist（code-review item
        # 033018dfcae3，_worktree_has_live_process 同款消费）。
        if not _pgrep_name_in_slug_whitelist(spec_name):
            return False
        for prefix in prefixes:
            # 字面拼接（code-review item ccc13606f00a）：不用 re.escape——
            # 白名单内的「-」经 re.escape 仍产出「\-」，而 POSIX ERE 对「\」
            # 跟普通字符（「-」在括号表达式外属普通字符）语义未定义，正是本
            # 守卫要消除的方言敏感形态。白名单内仅「.」是 ERE 特殊字符需
            # 转义，其余字符原样按字面放入，pattern 不含 POSIX 未定义形态，
            # 跨 ERE 引擎（glibc/busybox pgrep）语义自洽。
            escaped = spec_name.replace(".", r"\.")
            # 基目录末段动态拼装（code-review item 5d78cd7f95e0）：不再
            # 硬编码 worktrees/ 字面，base_dir 配置改名后匹配不静默降级；
            # 末段同为 slug 词表，「.」同款转义纪律
            base_leaf = self._base_dir_leaf().replace(".", r"\.")
            pattern = (
                f"{base_leaf}/{prefix}-{escaped}"
                f"-[[:digit:]]+([/[:space:]\"']|$)"
            )
            try:
                res = subprocess.run(
                    ["pgrep", "-f", pattern],
                    capture_output=True,
                    text=True,
                    # 显式 UTF-8（code-review item e6532767942c，对齐包内其余
                    # text=True 采集点）：text=True 缺省按 locale 解码，非 UTF-8
                    # locale 下非 ASCII 输出抛 UnicodeDecodeError（ValueError
                    # 子类，不在下方捕获范围），把「pgrep 基础设施异常」伪装成
                    # 其他归因。
                    encoding="utf-8",
                    errors="replace",
                    timeout=5,
                )
            except (subprocess.SubprocessError, OSError) as e:
                # 基础设施异常降级留痕（code-review item 17081f08ded9，对齐
                # 包内 _spec_process_alive / repair_site_facts 等采集点「异常
                # 降级必 WARNING」惯例）：pgrep 长期不可用/超时不再静默判无
                # 进程。按时间窗去重（_PGREP_DEGRADE_WARN_INTERVAL_SECONDS，
                # 理由见其注）——本函数故障路径不落 _proc_scan_cache，派发
                # 热路径高频重入，逐次留痕会刷屏。判定方向不变：仍按无进程
                # 返回，调用方以 run 流新鲜度做二次确认兜底。
                now = time.monotonic()
                if (
                    now - _pgrep_degrade_warn_state.get(spec_name, 0.0)
                    >= _PGREP_DEGRADE_WARN_INTERVAL_SECONDS
                ):
                    _pgrep_degrade_warn_state[spec_name] = now
                    self.logger.warning(
                        "worktree_manager",
                        f"pgrep process scan failed for spec '{spec_name}' "
                        f"(prefixes={prefixes!r}, treated as no live "
                        f"process; caller run-stream freshness recheck "
                        f"still applies): {e}",
                    )
                return False
            if res.returncode == 0 and res.stdout.strip():
                if any(
                    _is_claude_process(p) and self._pid_in_project_worktrees(p)
                    for p in res.stdout.split()
                ):
                    return True
        return False

    def _pid_in_project_worktrees(self, pid_str: str) -> bool:
        """核对命中进程归属本项目 worktrees（跨项目 slug 撞名防误判）。

        双重归属信号，任一命中即认：cmdline 含本项目 worktrees 基目录前缀
        （按目录边界匹配，code-review c2b43a144ff0：裸子串会把同前缀更长
        目录名如 worktrees-backup/ 的进程误判归属本项目），或 cwd 经
        realpath 归一后位于基目录之下（argv 缺路径的进程形态）。
        realpath 归一消解符号链接/挂载拼写差异，避免把自家 agent 误判为
        他家进程（自误杀 → 活锁被放行 → 双派发）。两信号皆不可得（/proc
        不可读等）按不归属处理，失败方向与既有扫描异常一致（保守无进程，
        调用方以 run 流新鲜度做二次确认）。
        """
        base_text = str(self.base_dir)
        base_real = os.path.realpath(base_text)
        # 4.1：cmdline 经 pal.read_cmdline_raw 单点（fail-closed；None ＝
        # 原读取失败口径，argv 信号缺席按空串计）
        raw = pal.read_cmdline_raw(int(pid_str))
        argv_text = (
            raw.replace(b"\0", b" ").decode("utf-8", "replace")
            if raw is not None
            else ""
        )
        # argv 命中同样按目录边界匹配（code-review c2b43a144ff0）：口径与
        # 下方 cwd 分支的 startswith(base_real + os.sep) 对齐，同前缀更长
        # 目录名（worktrees-backup/ 等）不再被误判归属本项目
        if base_text + os.sep in argv_text or base_real + os.sep in argv_text:
            return True
        # 4.1：cwd 经 pal.readlink_cwd 单点（None ＝ 原读取失败 → 不归属；
        # 空串＝僵尸态原样返回，realpath("") 折算形态与原 readlink 直读一致）
        try:
            cwd_link = pal.readlink_cwd(int(pid_str))
            cwd_real = os.path.realpath(cwd_link) if cwd_link is not None else None
        except (OSError, ValueError):
            return False
        if cwd_real is None:
            return False
        return cwd_real == base_real or cwd_real.startswith(base_real + os.sep)

    def _latest_stream_mtime(
        self, spec_name: str, prefixes: tuple[str, ...] = ("impl", "verify"),
    ) -> float | None:
        """该 spec 全部 run 流文件（.fenix/runs/{impl,verify}-<spec>-*.jsonl）的最新 mtime。

        prefixes（code-review item 216784713669）：家族限定——refresh_locks 只看
        本族流文件，他族流仍在增长不再庇护本族死锁；缺省双族，行为同旧版。

        无任何流文件返回 None。
        """
        runs_dir = self.project_root / ".fenix" / "runs"
        if not runs_dir.is_dir():
            return None
        newest: float | None = None
        try:
            for prefix in prefixes:
                for p in runs_dir.glob(f"{prefix}-{glob.escape(spec_name)}-*.jsonl"):
                    # 精确归属守卫（范式见 recovery.py）：spec 名互为前缀时
                    # glob 命中不得直接认定——fix-x 不得被 fix-x-y 的流判为残留
                    if run_spec_part(p.stem) != spec_name:
                        continue
                    try:
                        m = p.stat().st_mtime
                    except OSError:
                        continue
                    if newest is None or m > newest:
                        newest = m
        except OSError:
            return None
        return newest

    def _worktree_has_live_process(self, wt_name: str) -> bool:
        """进程表中是否存在引用该 worktree 目录的 agent 进程（启动清理用）。

        与 _pgrep_spec_process 不同：这里按完整 worktree 目录名匹配，不经过
        缓存（启动时一次性调用，结果必须实时）；命中后同样以 claude 进程
        为锚——仅剩 dev-server 孤儿的 worktree 应被判定为无主并进入清理。
        目录名匹配同为全机性字面匹配（同名 worktree 可属不同项目根），命中
        后经 ``_pid_in_project_worktrees`` 核对归属本项目再判存活。pattern
        以路径续接/空白/引号/行尾锚定尾部（与 _pgrep_spec_process 的锚定
        纪律一致）：防止 wt_name 是另一 worktree 目录名严格前缀时 pgrep
        子串过配（同基目录下归属核对无法二次区分）。
        """
        # slug 白名单守卫（code-review item 033018dfcae3，与 _pgrep_spec_process
        # 同款、单源 _pgrep_name_in_slug_whitelist）：wt_name（由 spec 名派生）
        # 含词表外字符时字面匹配所需引入的转义反斜杠形在 pgrep 的 POSIX ERE 中
        # 语义未定义、pattern 最坏被整体拒绝（returncode 非 0 → 按无进程处理）。
        # 不走 pgrep 按无进程返回并留痕，方向与 pgrep 不可用的既有保守语义一致
        # ——消费方 cleanup_stale_worktrees 对 False 另有 run 流新鲜度二次确认
        # 兜底（code-review item 51b88016057c），守卫不引入「误删在用 worktree」
        # 的新风险面。
        if not _pgrep_name_in_slug_whitelist(wt_name):
            self.logger.warning(
                "worktree_manager",
                f"Worktree name '{wt_name}' contains characters outside the "
                "slug whitelist [A-Za-z0-9._-]; skipped pgrep liveness probe "
                "(treated as no live process; stale-sweep run-stream "
                "freshness recheck still applies) "
                "(code-review item 033018dfcae3)",
            )
            return False
        # 字面拼接（code-review item 87d1c62b0593，与 _pgrep_spec_process
        # 同款纪律）：不用 re.escape——白名单内的「-」经 re.escape 仍产出
        # 「\-」，而 POSIX ERE 对「\」跟普通字符（「-」在括号表达式外属普通
        # 字符）语义未定义，正是本守卫要消除的方言敏感形态。白名单内仅「.」
        # 是 ERE 特殊字符需转义，其余字符原样按字面放入，pattern 不含 POSIX
        # 未定义形态，跨 ERE 引擎（glibc/busybox pgrep）语义自洽。
        escaped = wt_name.replace(".", r"\.")
        # 基目录末段动态拼装（code-review item 5d78cd7f95e0），理由与
        # _pgrep_spec_process 同款；「.」转义纪律同上
        base_leaf = self._base_dir_leaf().replace(".", r"\.")
        pattern = f"{base_leaf}/{escaped}([/[:space:]\"']|$)"
        try:
            res = subprocess.run(
                ["pgrep", "-f", pattern],
                capture_output=True,
                text=True,
                # 显式 UTF-8（code-review item e6532767942c），理由同
                # _pgrep_spec_process
                encoding="utf-8",
                errors="replace",
                timeout=5,
            )
        except (subprocess.SubprocessError, OSError) as e:
            # 基础设施异常降级留痕（code-review item 17081f08ded9，惯例对齐
            # 理由同 _pgrep_spec_process；本方法仅 daemon 启动清扫一次性消费
            # （cleanup_stale_worktrees），每 stale 候选目录至多一条，无刷屏
            # 面，不去重直接留痕）。判定方向不变：仍按无进程返回，
            # cleanup_stale_worktrees 删除前的 run 流新鲜度复核兜底照旧。
            self.logger.warning(
                "worktree_manager",
                f"pgrep liveness probe failed for worktree '{wt_name}' "
                f"(treated as no live process; stale-sweep run-stream "
                f"freshness recheck still applies): {e}",
            )
            return False
        return res.returncode == 0 and any(
            _is_claude_process(p) and self._pid_in_project_worktrees(p)
            for p in res.stdout.split()
        )

    def _kill_worktree_strays(self, wt_name: str) -> list:
        """杀掉 cmdline 或 cwd 引用该 worktree 的非 agent 残留进程，返回被杀 PID。

        agent 收工后其测试子进程（v2 dev-server 等）可能残留为 PPID=1 孤儿：
        cmdline 仍含 worktree 路径且永不退出，既让 worktree 目录删不干净，
        也曾借存活检测把派发锁永久骗走。claude agent 进程不在清扫范围
        （防误杀在跑的 attempt）。

        verify-process-lifecycle（D8 能力升级）：
        - cmdline 匹配外增加 ``/proc/<pid>/cwd`` readlink 归属匹配——覆盖 argv
          不含 worktree 路径的进程（如 agent 经 Bash 起的 ``npm run dev``，
          argv 是 shell 而 cwd 在 worktree 内）；
        - SIGTERM 后短等待（宽限期），无响应进程补 SIGKILL 兜底，不残留；
        - 投递 SIGTERM 与补 SIGKILL 前按 proc_start_ticks 快照复核候选身份
          （pid 复用防护），失配或快照不可读则跳过击杀并留痕。

        cmdline 命中的跨项目归属核对（code-review 40cfa57f5f02）：
        ``worktrees/<wt_name>`` 与 _pgrep_spec_process /
        _worktree_has_live_process 的匹配串同属全机性字面匹配——同机他项目
        可存在同名 worktree（跨项目 slug 撞名，见 _pid_in_project_worktrees），
        其下 npm/pytest 等进程的 argv 以绝对路径引用自家 worktree 时同样命中
        token，而 cwd 又不在本项目 worktree 内，若不做归属核对会被本清扫
        SIGTERM/SIGKILL 误杀、拖垮对方项目的活跃 run。因此 cmdline 命中须
        核对 argv 中被引用的 worktree 目录绝对路径（绝对前缀 + token 拼合，
        单看前缀无效：前缀按构造是基目录的父目录）：经 realpath 归一后等于
        本项目 token_real 才认，解析到他处即否决；argv 只含裸相对
        token（无绝对路径证据可判异）时维持命中即入候选的既有语义。cwd 分支
        以 token_real 锚定本项目，本就精确，但候选资格另经命令名白名单过滤
        （见下）。

        cwd 命中的命令名白名单（code-review item de55d604e087）：cwd 分支
        原语义「cwd 落在 worktree 内的一切非 claude 进程即杀」会把开发者/
        运维在 worktree 内打开的 vim/less/交互 shell 等一并误杀（不可逆）。
        本函数的设计意图是清 agent 收工后残留的测试子进程，故 cwd 独立命中
        （argv 不含 worktree 路径）的候选收紧为 argv[0] basename 属白名单：
        node/npm/npx/vite（dev-server 及 npm 链路——v2 dev-server 由本框架
        以 ``node <dev-server.mjs>`` 起停）、pytest/python（agent 验证遗留
        的测试进程，含 python3.11 等解释器版本后缀形态）。cmdline 命中原
        以为「argv 显式引用 worktree 路径，指向的即残留进程本身」而同样
        不经此过滤，但该假设不总成立（code-review item 176f4de1811b）：
        开发/运维在终端以路径实参引用 worktree 内文件的人类进程（less/
        tail/vim 打开 worktree 下日志或源码、grep -r 以 worktree 为搜索
        根）同样满足 token 边界匹配与跨项目归属核对（被引用路径确属本
        项目），会被不可逆 SIGTERM/SIGKILL 中断。故白名单过滤自
        de55d604e087 的 cwd 独立命中扩展为对全部候选（cmdline 与 cwd 两
        类命中）统一生效——已知易残留链路（argv[0] 属白名单）不漏杀，
        白名单外命令不再入候选（失败方向保守：残留目录删不干净可由人工
        清理重试，误杀交互式会话不可逆）。
        日志按 cmdline/cwd 归因分组，便于事后排查误杀/漏杀。
        """
        me = os.getpid()
        # 基目录末段动态拼装（code-review item 5d78cd7f95e0），不再硬编码
        # worktrees/ 字面；token 为纯字面串（下游 Python re 消费点各自
        # re.escape），无需 pgrep 侧的「.」转义
        token = f"{self._base_dir_leaf()}/{wt_name}"
        # token 的 realpath 归一形态（与 _pid_in_project_worktrees 的
        # base_real 同范式），供 cwd 归一后按目录边界精确归属
        token_real = os.path.realpath(os.path.join(str(self.base_dir), wt_name))
        # 方言豁免依据（code-review item 033018dfcae3）：下方 foreign_pattern
        # 与 cmdline_hit 两处 pattern 虽同用 re.escape 构造，但消费方是
        # Python re（re.compile/re.search——本方言即 re.escape 的原生目标，
        # 转义产物语义确定），非 pgrep 的 POSIX ERE，故无需 slug 白名单守卫
        # （_pgrep_name_in_slug_whitelist 的守卫范围只覆盖 pgrep 消费点）；
        # 含方言敏感字符的 wt_name 在此仍按字面精确匹配，漏杀方向保守
        # （残留可由下次清扫重试），加守卫反而只会无收益地缩窄清扫面。
        # argv 中「绝对路径 + token」命中提取式：捕获 worktrees/ 之前的绝对
        # 前缀，尾部锚定纪律与 cmdline_hit 一致（路径续接/空白/引号/行尾）
        foreign_pattern = re.compile(
            r"(/[^\s\"']*)" + re.escape(token) + r"(?:[/\s\"']|$)"
        )
        # 候选资格的 argv[0] basename 白名单（口径见 docstring）：cwd 与
        # cmdline 两类命中统一经此过滤（code-review item 176f4de1811b）
        candidate_whitelist = (
            "node", "npm", "npx", "vite", "pytest", "python", "python3",
        )
        candidates: list = []
        try:
            # 进程枚举与 cmdline 读取经 pal 单点（code-review item
            # 69017bee7fc8，与 _pid_in_project_worktrees 的 PAL 口径一致，
            # procfs 字面量不再散落业务侧）：proc_pids() 含 OSError 上抛
            # 契约，由本函数既有 except OSError 保守兜底（按无残留返回）。
            for pid_str in pal.proc_pids():
                pid = int(pid_str)
                if pid == me or _is_claude_process(pid_str):
                    continue
                # cmdline 匹配：尾部以路径续接/空白/引号/行尾锚定（与
                # _worktree_has_live_process 的锚定纪律一致），防止
                # wt_name 是另一 worktree 目录名严格前缀时子串过配、
                # 误杀兄弟 worktree 的残留进程。pal.read_cmdline_raw 读
                # 不到（已退出/权限）返回 None，按原读取失败口径 argv
                # 缺席处理。
                raw = pal.read_cmdline_raw(pid)
                argv = raw.split(b"\0") if raw is not None else []
                argv_text = " ".join(a.decode("utf-8", "replace") for a in argv if a)
                # argv[0] basename（cwd 命中白名单过滤用）；读取失败留空，
                # cwd 命中分支按不在白名单处理
                argv0_name = ""
                if argv and argv[0]:
                    argv0_name = (
                        argv[0].decode("utf-8", "replace").rsplit("/", 1)[-1]
                    )
                cmdline_hit = re.search(
                    re.escape(token) + r"(?:[/\s\"']|$)", argv_text
                )
                # cwd readlink 归属匹配（覆盖 argv 无路径的 Bash 包装进程）；
                # 与 _pid_in_project_worktrees 一致先 realpath 归一，消解
                # 符号链接/挂载拼写差异，避免同一物理 cwd 归属核对能命中、
                # 清扫却漏杀
                # 4.1：cwd 经 pal.readlink_cwd 单点（None ＝ 原读取失败 → "")
                try:
                    cwd_link = pal.readlink_cwd(int(pid_str))
                    cwd_real = (
                        os.path.realpath(cwd_link)
                        if cwd_link is not None
                        else ""
                    )
                except (OSError, ValueError):
                    cwd_real = ""
                # cmdline 命中的跨项目归属核对（code-review 40cfa57f5f02）：
                # token 是全机性字面匹配，他项目同名 worktree 下进程的 argv
                # 以绝对路径引用自家 worktree 时同样命中——拼合「绝对前缀 +
                # token」得到被引用的 worktree 目录绝对路径（仅比前缀不行：
                # 前缀按构造是基目录的父目录，realpath 后永不等价于基目录），
                # realpath 归一后不等于本项目 token_real 即否决，不入候选
                # （失败方向保守：漏杀的残留可由下次清扫重试，误杀他项目
                # 活跃进程不可逆）。argv 无绝对路径证据（裸相对 token，如
                # 伪装 argv0 的测试进程形态）时无从判异，维持命中即入候选
                # 的既有语义；cwd 分支以 token_real 精确锚定，保持直入候选。
                foreign_hit = False
                if cmdline_hit:
                    for m in foreign_pattern.finditer(argv_text):
                        ref_real = os.path.realpath(m.group(1) + token)
                        if ref_real != token_real:
                            foreign_hit = True
                            break
                cmdline_match = cmdline_hit and not foreign_hit
                cwd_match = cwd_real == token_real or cwd_real.startswith(
                    token_real + os.sep
                )
                if not (cmdline_match or cwd_match):
                    continue
                # 候选资格的统一保守过滤（de55d604e087 起于 cwd 独立命中，
                # 176f4de1811b 扩展到 cmdline 命中——人类进程以路径实参引用
                # worktree 内文件时同样满足 cmdline 匹配与归属核对）：仅
                # argv[0] 属白名单（node/npm 等已知易残留形态）才入候选，
                # 开发者的 vim/less/tail/grep/交互 shell 不再被清扫；
                # argv[0] 不可得按不在白名单处理（失败方向保守：漏杀可由
                # 下次清扫重试，误杀不可逆）。
                if not any(
                    argv0_name == name or argv0_name.startswith(name + ".")
                    for name in candidate_whitelist
                ):
                    continue
                if cmdline_match and cwd_match:
                    reason = "cmdline+cwd"
                elif cmdline_match:
                    reason = "cmdline"
                else:
                    reason = "cwd"
                # 探测时点身份快照（code-review item 3887eb6e26f3）：候选
                # 收集与投递信号之间隔着整轮 /proc 枚举 + SIGTERM 宽限窗口，
                # 候选在窗口内死亡、pid 被复用（新进程恰为 node/python 等
                # 白名单程序形态）时 SIGTERM/SIGKILL 会误投给无关进程且
                # 不可逆——记 proc_start_ticks 快照锚定探测时点身份，两次
                # 投递前各复核一次（下方 _identity_lost_since_probe，对齐
                # core/v2_dev_server.py 清扫段 f9d80df0bc48 先例）。
                candidates.append((pid, reason, pal.proc_start_ticks(pid)))
        except OSError:  # pal.proc_pids() 的 procfs 不可用上抛：保守按无残留
            return []

        def _identity_lost_since_probe(pid: int, ticks) -> bool:
            """投递前 pid 身份复核：快照缺失或当前读数失配返回 True（跳过击杀）。

            快照缺失（探测时 /proc 不可读）＝无身份锚，一律不投递；失配即
            枚举/宽限窗口内 pid 被复用，同样跳过——宁漏杀不误杀（漏杀可由
            下次清扫重试，误杀不可逆）。失配且进程已消亡是期望竞态结果，
            静默跳过；仍存活才 WARNING 留痕（对齐 v2_dev_server 清扫段口径）。
            """
            cur = pal.proc_start_ticks(pid)
            if ticks is not None and cur == ticks:
                return False
            if self._pid_alive(pid):
                why = (
                    "start_ticks unreadable at probe — no identity anchor"
                    if ticks is None
                    else "start_ticks changed between probe and kill — "
                    "pid likely reused"
                )
                self.logger.warning(
                    "worktree_manager",
                    f"Stray sweep skip kill pid={pid} for '{wt_name}': {why}; "
                    f"skipping without killing",
                )
            return True

        killed = []
        killed_by_reason: dict = {}
        for pid, reason, ticks in candidates:
            if _identity_lost_since_probe(pid, ticks):
                continue
            try:
                os.kill(pid, signal.SIGTERM)
                killed.append(pid)
                killed_by_reason.setdefault(reason, []).append(pid)
            except OSError:
                continue
        if killed:
            # SIGTERM 宽限期（~2s）：仍存活者 SIGKILL 兜底（D8）
            deadline = time.time() + 2.0
            while time.time() < deadline:
                alive = [p for p in killed if self._pid_alive(p)]
                if not alive:
                    break
                time.sleep(0.2)
            # 补 SIGKILL 前同款身份复核（code-review item 3887eb6e26f3）：
            # 宽限窗口内死亡并被复用的 pid 不补杀。
            ticks_by_pid = {pid: ticks for pid, _, ticks in candidates}
            for pid in killed:
                if _identity_lost_since_probe(pid, ticks_by_pid.get(pid)):
                    continue
                if self._pid_alive(pid):
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except OSError:
                        continue
        if killed:
            # 归因分组日志（code-review item de55d604e087）：cmdline=argv
            # 显式引用 worktree 路径；cwd=仅 cwd 落在 worktree 内（两类
            # 命中均经白名单过滤后入候选），便于事后排查误杀/漏杀
            reasons_text = "; ".join(
                f"{reason}={killed_by_reason[reason]}"
                for reason in sorted(killed_by_reason)
            )
            self.logger.warning(
                "worktree_manager",
                f"Killed stray worktree processes for '{wt_name}': {reasons_text}",
            )
        return killed

    def kill_strays(self, wt_name: str) -> list:
        """清扫指定 worktree 的残留进程的公开收口（code-review 2b6a4d03be2e）。

        Manager 外部调用方（agent_runner 终态收割等）只经本方法使用清扫
        能力，不直调下划线私有实现；实现仍委托 ``_kill_worktree_strays``。
        """
        return self._kill_worktree_strays(wt_name)

    @staticmethod
    def _pid_alive(pid: int) -> bool:
        """/proc 存活探针（kill 0）：进程存在即存活（僵尸差异可接受）。

        errno 区分（code-review item 4b55c542613d）：目标进程存活但无信号
        权限（EPERM，如异 uid 进程）时 os.kill 抛 PermissionError，与死亡
        （ESRCH）同为 OSError 子类——一律按死亡处理会让 _kill_worktree_strays
        的 SIGKILL 兜底把实际仍存活的残留进程当已退出而跳过补杀。故仅
        ProcessLookupError（ESRCH）判定死亡，其余 OSError（EPERM 等探针
        失效）保守按存活返回：误判存活至多多发一次无害 SIGKILL（兜底循环
        已吞异常），误判死亡则漏杀不可逆。
        """
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except OSError:
            return True
