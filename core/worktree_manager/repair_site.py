"""repair_site.py — G9 repair/resume 站点认领（refactor-giant-classes D1/D5）。

原为 WorktreeManager 的 4 个方法，原样搬移为 mixin（方法体零改动）。
仅 repair_site_facts 是纯只读查询；resolve_repair_site/resolve_resume_site
属「查询 + 登记/重建」副作用方法（WT_AVAILABLE 时向 _active_worktrees/
_wt_branches 写入登记，WT_REBUILDABLE 时经 create_worktree_on_branch
新建 worktree）；claim_legacy_for_repair 有副作用（修改 self._legacy）。
"""

from __future__ import annotations

import subprocess
import time

from typing import Optional

from core.worktree_manager import (  # noqa: E402
    WT_AVAILABLE,
    WT_UNAVAILABLE,
)
from core.worktree_manager.constants import LEGACY_GRACE_SECONDS  # noqa: E402


class G9RepairSiteMixin:
    """G9 repair/resume 站点认领（design D1 表 A G9）；repair_site_facts 纯只读，其余方法带登记/重建副作用。"""

    def repair_site_facts(self, wt_path) -> dict:
        """repair 现场 git 事实（只读）：未解决冲突清单 + 是否残留未完成 merge。

        fix-repair-commit-enforcement D2：复核「冲突残留 + MERGE_HEAD」两项
        硬事实——
        - ``unmerged``：``git ls-files -u -z`` 输出的未合并路径清单（stage
          1/2/3 每冲突文件 1~3 条记录，按路径去重）；
        - ``merge_head``：worktree 内 ``git rev-parse -q --verify MERGE_HEAD``
          是否成功（MERGE_HEAD 是 worktree 级 git 文件，须以 wt_path 为 -C 目标）。

        查询异常时以保守值降级不抛穿（``unmerged=[]``、``merge_head=False``，
        与现状一致放行，不引入新假阴性硬门）。
        """
        facts = {"unmerged": [], "merge_head": False}
        if wt_path is None:
            return facts
        try:
            ls = subprocess.run(
                ["git", "-C", str(wt_path), "ls-files", "-u", "-z"],
                capture_output=True,
                text=True,
                # -z 记录以 NUL 分隔且不做路径引用（code-review item
                # fe265f8ce9c5）：文本模式默认按 core.quotePath 把「异常字符」
                # 路径做 C 风格引用——中文等非 ASCII 路径输出为带双引号的八进制
                # 转义（如 "\346\226\207.txt"），含反斜杠/双引号的路径也会被加
                # 引号转义，按行切分取到的将是转义形态而非真实路径（该引用发生
                # 在编码层之前，仅显式 UTF-8 解码达成不了中文可读）。-z 的路径
                # 字段即真实字节（记录终止符改为 NUL，字段内仍以 \t 分隔），
                # 按记录切分后路径与磁盘实际路径一致。
                # 显式 UTF-8：text=True 缺省按 locale 解码，非 UTF-8 locale
                # 下读中文等非 ASCII 未合并路径抛 UnicodeDecodeError（ValueError
                # 子类，逃逸下方 except 静默降级惯例）
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
            if ls.returncode == 0:
                paths = []
                seen = set()
                for record in ls.stdout.split("\x00"):
                    # 记录格式：<mode> <sha> <stage>\t<path>（路径不经引用，
                    # 不做 strip——真实路径允许首尾空格）
                    if "\t" in record:
                        path = record.split("\t", 1)[1]
                        # seen set 辅助判重（code-review item 54fd5aec9236）：
                        # 同路径随 stage 1/2/3 重复出现，列表 `in` 线性扫描在
                        # 冲突文件多时按平方增长；set 判重 O(1)，append 保序、
                        # 返回顺序仍按首次出现（解析）序。
                        if path and path not in seen:
                            seen.add(path)
                            paths.append(path)
                facts["unmerged"] = paths
            else:
                # 非零返回码降级留痕（code-review item ca9d898e1ab7，与下方
                # 超时/OSError 降级留痕同口径）：git 系统性失败（非 git 仓库/
                # 仓库损坏/权限等）同样表现为 unmerged=[] 复核恒放行，不落痕
                # 无从与「现场真无冲突」区分。放行语义不变，仅补可观测性。
                self.logger.warning(
                    "worktree_manager",
                    f"repair_site_facts('{wt_path}') git ls-files -u 返回非零"
                    f"降级 unmerged=[]: {ls.stderr.strip()[:200]}",
                )
        except (subprocess.TimeoutExpired, OSError) as e:
            # 超时/OSError 降级留痕（code-review item 58c3ba78c53b，与
            # queries.file_exists_on_branch 的「异常降级必 WARNING」惯例
            # 对齐）：unmerged=[] 保守放行方向不变，但不落痕时「git 系统性
            # 挂起导致复核恒放行」无从与「现场真干净」区分，排障缺线索。
            # self.logger 在 lifecycle.__init__ 以 _NullLogger 兜底恒非 None。
            self.logger.warning(
                "worktree_manager",
                f"repair_site_facts('{wt_path}') git ls-files -u 采集异常"
                f"降级 unmerged=[]: {e}",
            )
        try:
            mh = subprocess.run(
                ["git", "-C", str(wt_path), "rev-parse", "-q", "--verify", "MERGE_HEAD"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
            facts["merge_head"] = mh.returncode == 0
        except (subprocess.TimeoutExpired, OSError) as e:
            # 同上降级留痕（code-review item 58c3ba78c53b）：merge_head=False
            # 与「现场无残留 merge」在返回值上不可区分，不落痕时系统性 git
            # 异常表现为复核恒放行且无线索可循。放行语义不变，仅补可观测性。
            self.logger.warning(
                "worktree_manager",
                f"repair_site_facts('{wt_path}') git rev-parse MERGE_HEAD"
                f" 采集异常降级 merge_head=False: {e}",
            )
        return facts

    def resolve_repair_site(self, spec_name: str, branch: str):
        """解析 repair/恢复续做 分支载体三态（共用 is_available 单源查询，D5）。

        与 resolve_resume_site 同源（repair 换壳 / recovery 保留 续做）：
        - WT_AVAILABLE → 原地（git 注册的 worktree，登记活动集供 cleanup/sweeper 豁免）
        - WT_REBUILDABLE → 在既有分支上重建 worktree（checkout，create_worktree_on_branch）
        - WT_UNAVAILABLE → (None, None)，调用方降级清空重建

        Returns:
            - ``(wt_path, branch)``：载体可用——wt_path 为原 worktree（原地）
              或换壳新建的 worktree；branch 为实现分支名。
            - ``(None, None)``：载体不可用，调度层全新重派。
            产物自愈可静态判断本方法不涉 — 是否进入 repair 由调度层决定。
        """
        if not branch:
            return None, None
        # code-review item f7623a814c4d：先查一次注册路径，命中即以
        # known_registered 带入 is_available 复用同一次 ``git worktree list``
        # 结果——AVAILABLE 分支不再二次 find_worktree_path 子进程（对齐
        # e4d825bb770e 的重复子进程治理先例）；未命中不带入，保持原单源
        # 查询语义（is_available 内部自行判定）。
        existing = self.find_worktree_path(branch)
        if existing is not None:
            avail = self.is_available(branch=branch, known_registered=existing)
        else:
            avail = self.is_available(branch=branch)
        if avail == WT_UNAVAILABLE:
            return None, None
        if avail == WT_AVAILABLE:
            # known_registered 即三态判定所用的 registered：AVAILABLE 成立时
            # 必非 None（注册在场且目录有效）；None 防御保留（两次查询间
            # 的竞态窗口）→ 走下方重建分支，与原「意外返回 None」同语义。
            if existing is not None:
                self._active_worktrees.add(str(existing))
                self._wt_branches[str(existing)] = branch
                return existing, branch
        # WT_REBUILDABLE（或 WT_AVAILABLE 但注册路径意外为 None）
        wt = self.create_worktree_on_branch(spec_name, branch)
        if wt is None:
            return None, None
        # 重建新目录必无 node_modules（queries 层明示 create_worktree_on_branch
        # 「仅登记活动集与分支映射，不 seed」）——与 lifecycle.create() 两条出口
        # 共用同一段幂等供给（code-review item cb5e28c5cb13）。_provision_worktree_deps
        # best-effort：失败仅 WARNING 降级，不阻塞 repair/resume 认领。
        # 供给窗口豁免（code-review item e9cac0a5b84c，同 lifecycle.create()
        # 两条出口口径 bdba415bb5a7）：冷供给可达 NPM_PROVISION_TIMEOUT=900s、
        # 超 _lock_young 锁龄豁免阈值 120s；而 repair lane 的 ``{spec}:repair``
        # 锁在本方法返回之后才登记（repair_lane._claim_repair_site），供给窗口
        # 内既无锁也无供给标记时 has_active_worktree 拿不到任何判活依据，
        # 外部点火/重放路径可对同 spec 再发起派发——按 create() 同款先挂
        # _provision_in_progress 标记（键沿用 ``{spec}:repair`` 形态，
        # _lock_spec_name 解析回 spec 名后供给豁免对派发闸门保守判活），
        # finally 经 _provision_window_exit 摘标记（此刻锁尚不在册，仅摘标记
        # 不刷新锁龄）。add 持 _spec_lock_th（code-review item 0e60422dac12，
        # 同 create 出口持锁口径）：has_active_worktree 的供给豁免快照在锁内
        # 迭代本集合，无锁 add 可抛 "Set changed size during iteration" 穿出
        # 派发闸门判定链。本方法未持该锁（唯一调用方 repair_lane 亦未持），
        # 非重入无死锁。
        with self._spec_lock_th:
            self._provision_in_progress.add(f"{spec_name}:repair")
        try:
            self._provision_worktree_deps(wt)
        finally:
            self._provision_window_exit(f"{spec_name}:repair")
        return wt, branch

    def resolve_resume_site(self, spec_name: str, branch: str):
        """恢复续做载体三态解析（interrupt-recovery-preserve D4/D5）。

        与 resolve_repair_site 同源（共用 is_available 单源查询），语义相同：
        - WT_AVAILABLE → 原地续做（保留 node_modules/构建缓存/--resume 会话）
        - WT_REBUILDABLE → 在既有分支上重建 worktree（checkout，不从零新建分支）
        - WT_UNAVAILABLE → (None, None)，调用方降级清空重建并 WARNING

        与 resolve_repair_site 的区分：命名恢复专用（可独立演进语义），当前
        行为等价。resume 续做在 dispatch 层通过 pre_wt_path 进入 _execute_agent，
        复用 implementer 的 prompt 构建与 claude --resume 断点续跑。
        """
        return self.resolve_repair_site(spec_name, branch)

    def claim_legacy_for_repair(self, spec_name: str) -> Optional[dict]:
        """repair 认领时摘出 _legacy 登记（add-merge-back-repair-lane D4）。

        与 fast-track ``_take_reusable_worktree`` 同款 take 动作：认领即从
        ``_legacy`` 登记表摘出，sweeper 宽限期超时后不再回收该现场（遗产豁免
        只在登记期内生效）。物理回收（目录/分支）由 repair 链收尾决定——
        成功路径 consume_legacy，fallback 由调度层按既有清扫策略处理。

        Returns: 被摘出的遗产记录 dict（结构同 register_legacy），无则 None。

        出册持锁 + pop 后复核（code-review item ae4697f9486e，对齐包内 _legacy
        变更的单一持锁纪律 fb49eca84deb/d6c32c0b63b6）：认领探测与 pop 之间该
        spec 可能被并发车道重新登记——pop 到宽限期内刚登记的新遗产时 setdefault
        放回出册位并返回 None。认领被拒仅表示登记表条目保留（宽限期清扫豁免
        保持完整），现场仍被 repair 继续使用——调度层不因认领被拒改道：唯一
        调用方 repair_lane._claim_repair_site 不消费返回值（「降级全新建树」
        只发生在 resolve_repair_site 返回 (None, None) 的载体不可用分支，与本
        方法认领被拒无关），现场保护依赖 resolve_repair_site 的活动集登记
        （_active_worktrees，stale_sweep 跳过在册目录）与 {spec}:repair 锁
        （code-review item dc43d4058d17）。

        成功收尾真实语义（code-review item b3d6e5357355，修正旧 docstring 的
        失真描述）：本方法摘出的记录不会再被成功路径的 consume_legacy 回收
        （记录已出册，consume 的 pop 拿到 None 即空转）——worktree 目录已由
        repair 收尾的 cleanup(success=True) 回收；合并分支此刻正被 implemented
        态 STATE.branch 引用（_branch_protected_by_state 在飞保护），本就保留
        为 verify 派发锚点，由后继清扫/收编按同款保护口径延迟回收，与普通
        implementer 成功路径（cleanup 保留分支）一致。成功路径的 consume_legacy
        并非死代码：仅兜底仍在册的残留遗产（宽限期内放回后拖过宽限期、或并发
        车道重新登记且已超期者）。
        """
        with self._spec_lock_th:
            rec = self._legacy.pop(spec_name, None)
            if rec is not None and not isinstance(rec, dict):
                # 异形记录按噪声丢弃，与包内同表防御口径一致
                # （legacy_registry / stale_sweep 读取点均有 isinstance 门）。
                rec = None
            # registered_at 显式数值判定（code-review item 27158473324b，与同表
            # 读取点 legacy_registry 快照侧 fcc9cbe538f2 / pop 复核侧
            # aa38592f6e0f 的保守口径一致）：原 rec.get("registered_at", 0) 以 0
            # 兜底会使缺键记录恒判「宽限期已过」——本分支的设计目的正是放回
            # 宽限期内刚登记的新登记，缺键反而被直接认领摘出；值为非数值
            # （str 等）则在此处（持 _spec_lock_th 临界区内）抛 TypeError 穿出
            # repair 派发链。缺键/非数值按「无法证明过期」保守放回出册位，
            # 与同表「无法证明过期即不回收」哲学一致（登记写侧恒写数值
            # registered_at，此为纯防御）。
            if rec is not None and (
                not isinstance((ts := rec.get("registered_at")), (int, float))
                # bool 是 int 子类，须显式排除（否则 registered_at=True 会通过
                # 数值判定且距今远超宽限期而被误摘，与下方「无法证明过期保守
                # 放回」承诺相反；state_machine _verify_parallel_override 布尔
                # 拒绝先例同款守卫）
                or isinstance(ts, bool)
                or time.time() - ts <= LEGACY_GRACE_SECONDS
            ):
                self._legacy.setdefault(spec_name, rec)
                rec = None
        if rec:
            self.logger.info(
                "worktree_manager",
                f"Repair claimed legacy for '{spec_name}': "
                f"worktree={rec.get('path')} branch={rec.get('branch')}",
            )
        return rec

