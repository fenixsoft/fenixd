"""queries.py — G8 查询/枚举（纯 git 只读，refactor-giant-classes D1/D5）。

原为 WorktreeManager 的 16 个方法（`core/worktree_manager/_legacy.py`），
原样搬移为 mixin（方法体零改动）。除 `create_worktree_on_branch` 这一个
写入口（`git worktree prune` / `git worktree add` 创建 worktree 并更新
`_active_worktrees` / `_wt_branches` 内存表，方法体原样搬移自写组）外，
其余均为纯 git 只读查询，无跨组写操作。

`_impl_branch_owned_by_spec` 为 staticmethod（tests 类直调，
design D3 须留类命名空间——mixin 上的 staticmethod 经继承仍挂在类命名空间）。
"""

from __future__ import annotations

import glob
import os
import subprocess
import time

from collections.abc import Iterable
from pathlib import Path
from typing import Optional

from core.git_base_branch import resolve_base_branch
from core.git_text import unquote_git_path

from core.worktree_manager import (  # noqa: E402
    WT_AVAILABLE,
    WT_REBUILDABLE,
    WT_UNAVAILABLE,
)
from core.worktree_manager.constants import WT_NAME_PREFIXES
from core.worktree_manager.lifecycle import worktree_add_with_collision_retry

# worktree 载体前缀词表（code-review de964a886af5 单源化）：历史上两处内联
# 各自为政，词表缺 judge 出过 a800466bdff4 事故（judge 载体无法归属 spec、
# 清扫侧保守永不清删，目录只增不减）。词表字面量已收敛至 constants.
# WT_NAME_PREFIXES 零依赖单源（code-review item 2723c75733e0：shape.py 锚 2
# 同源派生，消除自持词表漂移面；本模块以 _WT_NAME_PREFIXES 别名保持既有
# 单源访问点与全部引用不变）。_spec_from_worktree_name /
# _wt_name_matches_spec 统一引用本别名，create_worktree_on_branch 的合法
# prefix 取值同源——新增载体前缀只改 constants 一处。
_WT_NAME_PREFIXES = WT_NAME_PREFIXES


# porcelain 渲染解析单源（code-review item 5a95e5fdb8a7）：包内五处采集点
# （find_worktree_path / find_worktree_by_spec / find_worktrees_by_spec /
# mergeback._worktree_name_branch_pairs / stale_sweep._gc_merged_branches 的
# checked_out 采集）历史上各持一份同型解析（worktree 行开段、branch 行剥
# refs/heads/、unquote_git_path 兜底），仅靠注释互相宣称「同口径」——格式或
# 引号规则演进需多点同步、漏改即静默漂移。解析规则收敛于本函数，调用点只
# 保留各自的投影（取首个 / 按 spec 过滤 / 只取路径或分支名集合）。
def parse_worktree_porcelain(stdout: str) -> list:
    """解析 ``git worktree list --porcelain`` 渲染 → ``[(path, branch), ...]``。

    单源口径（包内五处采集点统一调用，见上方块注释）：

    - ``worktree <path>`` 行开新段：路径取行尾原文，经 :func:`unquote_git_path`
      兜底双引号/反斜杠等残余引号形（调用点叠加 ``-c core.quotePath=false``
      构成双保险，反转义单源在 core.git_text）；
    - ``branch refs/heads/<name>`` 行剥 ``refs/heads/`` 前缀归一为短分支名
      （只剥一次前缀：分支名内合法含 ``refs/heads/`` 字面量不受影响）；
    - detached worktree 无 branch 行 → ``branch=None``（五处现役用法的并集：
      只要分支的调用点自行滤除 None；find_worktrees_by_spec 的「目录名命中
      即收」恰恰需要计入 detached 载体，helper 不得先行丢弃）；
    - ``HEAD <sha>`` 行只是头部提交指针，不参与 detached 判定——detached 以
      无 branch 行为准；bare 段同样按无 branch 行处理。

    每段至多产出一条目；病态输入（branch 行前无 worktree 行、空路径段）不
    产出条目。命令执行（超时/非零退出/降级口径）留在各采集点，本函数只做
    纯文本解析。
    """
    sections: list = []
    path: Optional[str] = None
    branch: Optional[str] = None
    for line in stdout.splitlines():
        if line.startswith("worktree "):
            if path:
                sections.append((path, branch))
            path = unquote_git_path(line[len("worktree ") :].strip())
            branch = None
        elif line.startswith("branch ") and path and branch is None:
            branch = line[len("branch ") :].strip()
            if branch.startswith("refs/heads/"):
                branch = branch[len("refs/heads/") :]
    if path:
        sections.append((path, branch))
    return sections


# find_* 定位方法族的路径表征取舍（code-review item 803477a300b2）：族内三方法
# 历史形态并存——find_worktree_path → Optional[Path]；find_worktree_by_spec →
# ``(wt_path, branch)`` 元组（wt_path 为 str）；find_worktrees_by_spec →
# list[str]。统一收敛为单一表征需改写 daemon / state_machine / prompt_builder /
# repair 等多车道调用方的消费点，超出最小改动边界，故维持现状并在各方法
# docstring 显式标注自身形态；后续新增同族方法 MUST 按此注释选型、勿再引入
# 第四种漂移。
class G8QueryMixin:
    """G8 查询/枚举（纯 git 只读；唯一写入口 create_worktree_on_branch）——低耦合（design D1 表 A G8）。"""

    @staticmethod
    def _spec_from_worktree_name(wt_name: str) -> Optional[str]:
        """worktree 目录名（``{impl,verify,repair,judge}-<spec>-<ts>``）→ spec 名。

        spec 名自身可含连字符，因此取前缀之后、末段时间戳之前的部分；
        段数不足（非本框架产物）返回 None。

        前缀词表即模块级 ``_WT_NAME_PREFIXES``（与 create_worktree_on_branch
        的 prefix 取值对齐，code-review item a800466bdff4）：adjudication 以 prefix="judge" 建
        载体，词表缺 judge 会让 judge 载体无法归属 spec——boot 保全集/恢复
        保留判定漏收，清扫侧又因命名不识别保守永不清删，目录只增不减。
        """
        for prefix in _WT_NAME_PREFIXES:
            if wt_name.startswith(f"{prefix}-"):
                rest = wt_name[len(prefix) + 1 :]
                parts = rest.rsplit("-", 1)
                if len(parts) == 2 and parts[0] and parts[1].isdigit():
                    return parts[0]
        return None

    @staticmethod
    def _spec_from_branch(branch: str) -> Optional[str]:
        """分支名（``fenix/<spec>-<ts>`` / ``fenix/verify-<spec>-<ts>``）→ spec 名。

        实现 death 时据分支名回推 spec（cleanup 注册遗产用）。与 _spec_from_worktree_name
        对称：取 ``fenix/`` 之后、末段 ``-<ts>`` 之前的部分。verifier 分支含 ``verify-``
        前缀，去掉前缀后同样取到 spec。段数不足返回 None。

        解析骨架与 :meth:`_impl_branch_owned_by_spec` 同一（code-review item
        abf1ff801bd1 对偶约束）：去命名空间前缀、末段 MUST 为纯数字时间戳，
        再按前段形态判别。两链对「前段形如 ``verify-<spec>``」的选边解释相反
        且为既定取舍——分支名对「verify- 开头 spec 的实现分支」与「验证分支」
        天然不可区分：本回推链按**验证分支语义**剥 ``verify-`` 得 ``<spec>``
        （verifier 分支是本 helper 的活调用方，lifecycle 收尾锁释放以分支反推
        spec 依赖 verify→spec 映射，翻转选边会把 verifier 锁解析到错误键）；
        归属判定链按**实现分支语义**前段与 spec 名整体全等。对 spec 名不以
        ``verify-`` 开头的常规分支，两链与历史口径结果一致。
        """
        if not branch or not branch.startswith("fenix/"):
            return None
        parts = branch[len("fenix/") :].rsplit("-", 1)
        if len(parts) != 2 or not parts[0] or not parts[1].isdigit():
            return None
        front = parts[0]
        if front.startswith("verify-"):
            # 验证分支语义选边：剥 verify- 得 <spec>（空段退化形态返回 None）
            return front[len("verify-") :] or None
        return front

    def file_exists_on_branch(self, branch: str, rel_path: str) -> bool:
        """校验某相对路径在分支 HEAD 提交中是否存在（交付物守卫校验基准）。

        实现 run 收工时 worktree 已被清理，唯一留存的交付物是分支提交。
        用单次 ``git ls-tree -z <branch> -- <rel_path>`` 同时给出存在性与
        类型——纯文件系统/对象库探测，不触发 LLM / 测试 / 网络。

        Args:
            branch: 实现分支名（AgentRunResult.branch）
            rel_path: 相对项目根的交付路径（如 ``core/foo.py``）

        Returns:
            True 表示分支 HEAD 包含该路径（blob 文件，或非空 tree 目录）；
            symlink（mode 120000）不算落地。分支为空 / 不存在 / 路径不存在
            时返回 False。
        """
        if not branch or not rel_path:
            return False
        try:
            # 单次 ls-tree 合并「存在性 + 类型」两问（code-review ad5041fa5ac8，
            # 原 cat-file -e 预检删除——其短路收益只在「分支不存在」场景）：
            # rc!=0（分支不存在等）→ False；路径不存在时 rc=0 但输出为空 →
            # 同样 False。输出形如 ``<mode> <type> <sha>\t<path>``，首 token
            # 即 mode——类型判定须读 tree 条目的 mode 而非 cat-file -t：
            # symlink 与普通文件的对象类型同为 blob（区别仅在 tree 里的
            # mode 120000），cat-file -t 无法区分。文件实测 100644/100755、
            # 目录 040000、symlink 120000。
            # rel_path 包 :(literal)（code-review item b4b09e998e01，与
            # mergeback.py / stash_guard.py 的 ls-files 采集点同口径）：
            # 显式钉死字面量匹配、禁 pathspec glob——声明路径含 */?/[ 等
            # 元字符时不因 pathspec 通配语义（git 版本间对裸 path 参数的
            # 展开/字面量取舍有漂移）误命中别的存在文件，致交付守卫假阳性
            # 放行。literal 只禁通配，目录声明（尾斜杠）的前缀子条目匹配
            # 不受影响（实测 :(literal)<dir>/ 仍列子条目清单，无匹配时
            # rc=0 空输出与下方 False 判定兼容）。
            # tree-ish 同样 refs/heads 显式限定（code-review item a3382608002f，
            # 与 branch_exists e15c05dd4ab5 / branch_tip 285f9f841681 同源口径）：
            # DWIM 解析 refs/tags 先于 refs/heads，实现分支被同名 tag 遮蔽时
            # 裸短名会把存在性判定作用到 tag 的树而非分支 HEAD——分支上已
            # 落地的交付物可能被误判缺件（确定性打回循环）。收紧后对正常
            # 调用（无同名 tag）零行为变化。
            kind = subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.project_root),
                    "ls-tree",
                    "-z",
                    f"refs/heads/{branch}",
                    "--",
                    f":(literal){rel_path}",
                ],
                capture_output=True,
                text=True,
                # 显式 UTF-8（同包 repair_site.py 惯例，本文件全部 text=True
                # 子进程统一固化）：text=True 缺省按 locale 解码，非 UTF-8
                # locale 下非 ASCII 输出（refname/worktree 路径等）抛
                # UnicodeDecodeError（ValueError 子类），逃逸各调用点
                # (TimeoutExpired, OSError) 守卫沿调度/停机链路抛穿。
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            if kind.returncode != 0 or not kind.stdout:
                return False
            # 路径形态决定 ls-tree 输出形态：确切路径（无尾斜杠）命中时输出
            # 该路径自身条目（文件 100644/100755、目录 040000 tree、symlink
            # 120000，单条）；目录带尾斜杠（声明记法如 ``core/``，交付声明
            # 侧不剥尾斜杠）时输出其**子条目清单**。故逐条目扫描取「任一条
            # 目 mode 落在集合内」判定，不得拿首条目 mode 代表整体
            # （code-review item 274b5f7d5592）：混合内容目录首子项恰为
            # symlink/gitlink 时整目录被误判非落地 → 交付守卫确定性缺件 →
            # 打回循环烧预算（与下述死锁事故同向）。
            # 100644/100755（文件）= 落地交付物；040000（目录）同样算落地——
            # git 不追踪空目录，path 为 tree 必然内含文件（如构建产物 dist/
            # 整目录声明）。曾为 blob-only：目录声明成为不可满足契约 → 收工
            # 守卫确定性缺件 → 打回循环烧预算至 blocked
            # （remove-auto-run-cleanup 死锁事故 2026-09-03）。
            # symlink（120000）与 gitlink（160000）等其余类型不算——子条目
            # 清单里全为 symlink/gitlink 时同样判缺失（与单条 symlink 判定
            # 同口径）。
            for entry in kind.stdout.split("\0"):
                if not entry:
                    continue
                if entry.split(" ", 1)[0].strip() in ("100644", "100755", "040000"):
                    return True
            return False
        except subprocess.TimeoutExpired as e:
            # 超时降级同样留痕（code-review item ee855eef9341，与下方泛化
            # except 及文件内「异常降级必 WARNING」惯例对齐）：本地 ls-tree
            # 超时（timeout=30s）非常态，git 子进程反复挂起属系统性形态——
            # 交付守卫会全员确定性缺件打回且无线索可循，不落痕时无从区分
            # 「真缺件」与「git 超时」。fail-closed 语义不变，仅补留痕。
            self.logger.warning(
                "worktree_manager",
                f"file_exists_on_branch('{branch}', '{rel_path}') git 子进程"
                f"超时({e.timeout}s)降级 False",
            )
            return False
        except Exception as e:
            # 意外异常降级留痕（code-review item 7d41064eae86，与文件内
            # 其余采集点「异常降级必 WARNING」惯例对齐）：False 是交付守卫
            # 的 fail-closed 安全方向，但意外异常与「真缺件」在返回值上
            # 不可区分——不落痕时系统性异常形态（如 git 别名劫持、参数
            # 序列化错误）表现为所有 spec 持续性「缺件打回」循环且无线索
            # 可循。不收窄异常面（fail-closed 语义不变），仅补留痕。
            self.logger.warning(
                "worktree_manager",
                f"file_exists_on_branch('{branch}', '{rel_path}') 意外异常"
                f"降级 False: {e}",
            )
            return False

    def is_available(self, wt_path=None, branch=None, known_registered=None) -> str:
        """worktree 可用性三态单源查询（interrupt-recovery-preserve D5）。

        三态：
          - ``WT_AVAILABLE``（available）：分支可解析 + worktree 目录在场 +
            ``git worktree list`` 注册有效 → 原地可用，resume/reuse 直接进入；
          - ``WT_REBUILDABLE``（rebuildable）：分支可解析但无有效 worktree
            目录/注册（目录被外部删除、或从未在该分支建过 worktree）→ 可在
            既有分支上重建（checkout 而非 ``-b`` 新建）；
          - ``WT_UNAVAILABLE``（unavailable）：分支不可解析（已并入主树/已
            清扫/typo 分支名）→ 不可用，调用方降级到清空重建；另含两类
            保守降级：注册查询失败且候选目录在场可用（见下），以及候选
            目录缺失但分支仍被注册 checkout 在另一存活 worktree（重建
            必败，见下）。

        Args:
            wt_path: 候选 worktree 路径（Path/str，可选）。提供时与 git 注册
                结果核对：与注册不符的残留目录不视为可用（以 git 为准）。
            branch: 分支名（可选）。缺省时尝试从 wt_path 的 HEAD 解析分支。
            known_registered: 调用方已持有的 ``find_worktree_path(branch)``
                结果（Path，可选）。提供时直接复用、跳过内部重复的
                ``git worktree list`` 子进程（code-review item f7623a814c4d）；
                None（缺省）＝未提供，维持内部自行查询的原语义。调用方
                MUST 仅在实际查询且命中（非 None）时传入。

        查询失败口径（code-review item f81ac44dacec）：``find_worktree_path``
        对瞬时 git 失败（超时/非零退出）与「无注册」同样返回 None；本方法经
        其 out 标记区分两者，仅在「查询失败 + 候选目录在场且为可用 git 工作
        树」时保守判 UNAVAILABLE（附归因日志），未给候选路径时无「在场」
        可核验、维持 REBUILDABLE 原语义（调用方 create 失败自有降级，无损）。

        Returns: 三态字符串之一（WT_* 常量）。
        """
        if not branch:
            if wt_path is not None:
                branch = self._guess_branch_from_worktree(wt_path)
            if not branch:
                branch = self._wt_branches.get(str(wt_path)) if wt_path is not None else None
            if not branch:
                return WT_UNAVAILABLE
        if not self.branch_exists(branch):
            return WT_UNAVAILABLE
        registered = None
        wt_query_failed = False
        if known_registered is not None:
            registered = known_registered
        else:
            # 查询失败须与「无注册」区分（code-review item f81ac44dacec）：
            # find_worktree_path 对 git 超时/非零退出同样返回 None，out 标记
            # 回传失败事实，供下方保守选边——两者混同会误导调用方走注定
            # 失败的重建路径（见 wt_path 分支注释）。
            _failed: list = []
            registered = self.find_worktree_path(branch, query_failed=_failed)
            wt_query_failed = bool(_failed)
        if wt_path is not None:
            # 显式候选路径：以其自身目录存在性为「原地可用」判据——防止对
            # 已删目录盲派发（fix-resume-stale-worktree 同源缺口）。目录残留
            # 但非本分支 git 注册 worktree 时同样不可原地使用（以 git 为准）。
            candidate = Path(wt_path)
            if not candidate.is_dir():
                # 候选目录缺失不必然可重建（code-review item 4017e104fb7c）：
                # 分支仍被注册 checkout 在另一存活 worktree 时，重建路径的
                # prune 只移除目录已消失的注册、救不了在册项，``worktree
                # add`` 必报 already checked out——改判 UNAVAILABLE 让调用方
                # 走既有降级（清空重建 / 不作保全依据，均有 WARNING 留痕），
                # 省掉一次注定失败的创建。registered 即候选自身
                # （find_worktree_by_spec 传 known_registered=候选）或残注册
                # （目录随候选一并消失）时不触发，维持 REBUILDABLE（prune
                # 可救）；注册查询失败时 registered 为 None，同样维持
                # REBUILDABLE 原语义（无在场可核验，f81ac44dacec 同口径）。
                if registered is not None and Path(registered).is_dir():
                    self.logger.warning(
                        "worktree_manager",
                        f"is_available: candidate '{candidate}' is missing but "
                        f"branch '{branch}' is still checked out at live "
                        f"worktree '{registered}' — unavailable, not rebuildable",
                    )
                    return WT_UNAVAILABLE
                return WT_REBUILDABLE  # 分支在 → 可从分支重建
            if registered is not None:
                # 同目录判定（code-review item 420f79a8aa5d）：先词形相等短路
                # （免一次系统调用），不等再两侧 realpath 归一——base_dir 途经
                # symlink、路径含冗余 ./、候选来自内存表而注册来自 porcelain
                # 输出等词形差异下，纯词形比较会漏判在场的可用 worktree →
                # 误降级 REBUILDABLE 诱导调用方走重建（分支仍被注册 checkout
                # 时 create 必败，白付一次注定失败的创建）。
                reg_s, cand_s = str(Path(registered)), str(candidate)
                if reg_s == cand_s or os.path.realpath(reg_s) == os.path.realpath(cand_s):
                    return WT_AVAILABLE
            if wt_query_failed and self._candidate_git_usable(candidate):
                # 查询失败 ≠ 无注册（code-review item f81ac44dacec）：git
                # worktree list 瞬时故障（超时/非零退出）时注册状态不可知，
                # 此时目录在场判 REBUILDABLE 会诱导调用方 ``worktree add``
                # 重建——分支仍被注册 checkout 时 create 必败
                # （create_worktree_on_branch 只 prune 目录已消失的注册，
                # 救不了在册项），白付一次注定失败的创建。目录确为可用 git
                # 工作树（status 探测 rc=0）时保守判 UNAVAILABLE 让调用方
                # 整体降级；status 也不可用＝目录非有效 git 载体，重建语义
                # 本来成立，维持 REBUILDABLE 原语义。
                self.logger.warning(
                    "worktree_manager",
                    f"is_available: worktree registry query failed for branch "
                    f"'{branch}' while candidate '{candidate}' is present and "
                    f"usable — conservatively unavailable, not rebuildable",
                )
                return WT_UNAVAILABLE
            return WT_REBUILDABLE
        # 未给候选路径：以 git 注册为真相
        if registered is None or not Path(registered).is_dir():
            # 分支可解析但 git 无有效注册 worktree：目录即使残留也不可用，
            # 应从分支重建载体。
            return WT_REBUILDABLE
        return WT_AVAILABLE

    @staticmethod
    def _candidate_git_usable(candidate: Path) -> bool:
        """候选目录作为 git 工作树是否可用（``git status`` rc=0 判定）。

        is_available 查询失败保守选边的辅助探测（code-review item
        f81ac44dacec）：``git worktree list`` 查询失败时注册状态不可知——
        目录确为可用 git 工作树才值得保守判 UNAVAILABLE（原地是真载体，
        重建必败）；status 也失败＝目录非有效 git 载体，重建语义本来成立。
        """
        try:
            res = subprocess.run(
                ["git", "-C", str(candidate), "status", "--porcelain"],
                capture_output=True,
                text=True,
                # 显式 UTF-8（本文件全部 text=True 子进程统一固化惯例）：
                # 非 UTF-8 locale 下坏字节输出抛 UnicodeDecodeError 逃逸
                # except 守卫。
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
        except (subprocess.TimeoutExpired, OSError):
            return False
        return res.returncode == 0

    def create_worktree_on_branch(
        self, spec_name: str, branch: str, prefix: str = "repair"
    ) -> Optional[Path]:
        """在既有分支上创建 worktree（checkout 而非 ``-b`` 新建），供 repair 换壳 /
        fix-relint-redispatch-legacy 仅分支遗产认领。

        worktree 目录名 ``{prefix}-<spec>-<ts>``（默认 ``repair-``，区别于
        impl-/verify- 前缀，Dashboard/runs 检索据此辨识；仅分支遗产认领传
        ``impl`` 保持 implementer 通道语义；合法 prefix 取值即模块级
        ``_WT_NAME_PREFIXES``）。仅登记活动集与分支映射，不 seed
        spec 文件（分支已含实现历史，spec 文档已在其中）。

        Returns: worktree 路径，失败（分支不存在/该分支已有 worktree/git
        错误/异常）返回 None。
        """
        if not branch:
            return None
        # spec_name falsy 校验（code-review item 6f5c762e08eb）：spec_name 为空
        # 产出形如 repair--<ts> 的目录名，_spec_from_worktree_name rsplit 后前段
        # 为空串返回 None、_wt_name_matches_spec 对任意 spec 恒 False——载体建成
        # 后 boot 保全/恢复归属漏收、清扫侧又保守永不清删（与 prefix 校验同型的
        # 不可归属孤儿入口）。fail-fast：记 WARNING 拒绝创建。
        if not spec_name:
            self.logger.warning(
                "worktree_manager",
                f"create_worktree_on_branch: empty spec_name for branch "
                f"'{branch}' — refusing to create an unattributable worktree",
            )
            return None
        # prefix 合法性校验（code-review item 5a206c5d242e）：docstring 声明的
        # 「合法取值即 _WT_NAME_PREFIXES」在此处落地——未登记前缀产出的
        # {prefix}-<spec>-<ts> 不被 _spec_from_worktree_name /
        # _wt_name_matches_spec 识别（boot 保全/恢复归属漏收、清扫侧又保守
        # 永不清删，a800466bdff4 同型故障的复发入口）。fail-fast：记 WARNING
        # 拒绝创建，不造出永不归属的孤儿载体。
        if prefix not in _WT_NAME_PREFIXES:
            self.logger.warning(
                "worktree_manager",
                f"create_worktree_on_branch: invalid prefix '{prefix}' for "
                f"'{spec_name}' — not in {_WT_NAME_PREFIXES}, refusing to "
                f"create an unattributable worktree",
            )
            return None
        timestamp = int(time.time())
        wt_name = f"{prefix}-{spec_name}-{timestamp}"
        wt_path = self.base_dir / wt_name
        try:
            # 分支必须存在（严格限定 refs/heads 命名空间，防 typo 分支名）。
            # code-review item 502de8b111b4：裸 rev-parse --verify 对 tag、短
            # hash、HEAD 等任意可解析 rev 都返回 0，且解析顺序 refs/tags 先于
            # refs/heads——分支被同名 tag 遮蔽或误传 sha 时校验通过，随后
            # worktree add 会按 DWIM 规则建成 detached-HEAD 载体（指向 tag/sha
            # 内容），而 _wt_branches 仍把该路径记为该分支。校验统一走
            # branch_exists（e15c05dd4ab5 收紧口径）：查询失败（超时/OSError）
            # 按不存在保守拒绝，返回形态（None + WARNING）不变。
            if not self.branch_exists(branch):
                self.logger.warning(
                    "worktree_manager",
                    f"create_worktree_on_branch: branch '{branch}' not found — "
                    f"cannot re-shell repair site for '{spec_name}'",
                )
                return None
            # 清理陈注册（interrupt-recovery-preserve D5）：目录被外部删除但
            # worktree 注册仍在时，git 会拒绝「该分支已 checkout」。prune 只
            # 移除目录已消失的注册，安全幂等；失败不阻塞（create 自会报错）。
            try:
                subprocess.run(
                    ["git", "-C", str(self.project_root), "worktree", "prune"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=10,
                )
            except (subprocess.TimeoutExpired, OSError):
                pass
            # evo-fix-worktree-name-collision-retry（撞名重试循环单源：
            # lifecycle.worktree_add_with_collision_retry，与 lifecycle.create
            # 共用同一份实现——重试上限/时间戳换名/LC_ALL=C 口径只此一处）：
            # 同秒 int(time.time()) 对同一 spec+前缀撞出同名路径（repair 换壳
            # 与遗产认领并发）时 add 报 already exists，按单调递增时间戳就地
            # 换名重试（分支固定 checkout 不换）。非重名失败不重试，沿用现状
            # 放弃路径（return None）。

            def _add_command() -> list:
                return [
                    "git", "-C", str(self.project_root),
                    "worktree", "add", str(wt_path), branch,
                ]

            def _rename(new_ts: int) -> tuple:
                nonlocal timestamp, wt_name, wt_path
                old_path = wt_path
                timestamp = new_ts
                wt_name = f"{prefix}-{spec_name}-{timestamp}"
                wt_path = self.base_dir / wt_name
                return str(old_path), str(wt_path)

            result = worktree_add_with_collision_retry(
                logger=self.logger,
                spec_name=spec_name,
                timestamp=timestamp,
                build_command=_add_command,
                on_collision=_rename,
            )
            if result.returncode != 0:
                self.logger.error(
                    "worktree_manager",
                    f"Failed to create worktree on branch '{branch}': {result.stderr}",
                )
                return None
            self._active_worktrees.add(str(wt_path))
            self._wt_branches[str(wt_path)] = branch
            self.logger.info(
                "worktree_manager",
                f"Worktree re-shelled on existing branch '{branch}': {wt_path}",
            )
            return wt_path
        except subprocess.TimeoutExpired:
            self.logger.error("worktree_manager", "Worktree-on-branch creation timed out")
            return None
        except Exception as e:
            self.logger.error("worktree_manager", f"Worktree-on-branch creation error: {e}")
            return None

    def find_worktree_path(
        self, branch: str, *, query_failed: Optional[list] = None
    ) -> Optional[Path]:
        """按分支解析 worktree 路径（``git worktree list --porcelain`` 为准）。

        add-merge-back-repair-lane D3：以 git 事实为判定基准，不信任内存
        ``_active_worktrees``（daemon 重启即失）。同一分支 git 只允许一个
        worktree（``worktree add <path> <branch>`` 对已 checkout 分支会拒绝），
        故首个匹配即唯一。

        Args:
            branch: 分支名。
            query_failed: 可选 out 标记（list，code-review item
                f81ac44dacec）：提供（空 list）时，git 命令失败（超时/OSError/
                非零退出）会追加 True——把「查询失败」与「无匹配」（均返回
                None）区分开，供 is_available 保守选边；None（缺省）＝不采集，
                返回形态与历史完全一致，既有调用点零适配。

        Returns: worktree 绝对路径（Path——族内表征差异见模块级注释
            ``G8QueryMixin`` 上方）；无匹配/命令失败返回 None。
        """
        if not branch:
            return None
        try:
            # -c core.quotePath=false（code-review item 8360737f053f）：非 ASCII
            # worktree 路径缺省按 quotePath 的 C 转义引号形输出，按原文切分
            # 与 Path 实际形态失配 → is_available 误降级 REBUILDABLE；
            # 渲染解析统一走模块级 parse_worktree_porcelain（5a95e5fdb8a7
            # 单源化），unquote_git_path 兜底双引号/反斜杠等残余引号形在
            # helper 内（与 dist_conflicts 采集点同口径，单源在 core.git_text）。
            res = subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.project_root),
                    "-c",
                    "core.quotePath=false",
                    "worktree",
                    "list",
                    "--porcelain",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
        except (subprocess.TimeoutExpired, OSError):
            # 查询失败 ≠ 无匹配（code-review item f81ac44dacec）：out 标记
            # 回传失败事实，供 is_available 保守选边（缺省 None 不采集，
            # 返回形态与历史一致）。
            if query_failed is not None:
                query_failed.append(True)
            return None
        if res.returncode != 0:
            if query_failed is not None:
                query_failed.append(True)
            return None
        # porcelain 渲染解析统一走 parse_worktree_porcelain（5a95e5fdb8a7
        # 单源化；branch 行剥 refs/heads/ 已在 helper 内归一）。本方法只保留
        # 自己的投影：首个 branch 命中目标分支的 worktree 路径——同一分支
        # git 只允许一个 worktree（见上方 docstring），首个匹配即唯一；
        # detached（branch=None）不会命中具名分支。
        for listed_path, listed_branch in parse_worktree_porcelain(res.stdout):
            if listed_branch == branch:
                return Path(listed_path)
        return None

    def find_worktree_by_spec(self, spec_name: str) -> Optional[tuple]:
        """按 spec 名反查在册 worktree 与其分支（fix-preserve-chain-first-round-gap D1）。

        保全（``_preserve_interrupted_runs``）与恢复保留判定
        （``_recovery_preserve_spec``）在 STATE ``branch`` 缺失（首轮在飞
        run 未到终态）时的回落源：以 ``git worktree list --porcelain`` 为
        真相，不信任 ``_active_worktrees`` / ``_wt_branches`` 内存表（daemon
        重启即失，不足以支撑 boot 路径）。

        - 按 worktree 目录命名约定（``_WT_NAME_PREFIXES`` 全部前缀即
          ``{impl,verify,repair,judge}-<spec>-<ts>``，见
          create/create_worktree_on_branch）以
          **完整 spec 名 + 分隔符边界**匹配（解析命名得完整 spec 名再精确比较，
          禁止子串包含：spec 名互为前缀如 ``fix-x`` 与 ``fix-x-y`` 不误匹配）；
        - 歧义命中（同一 spec 存在多个在册 worktree）MUST NOT 静默取首个，
          返回 None 并 WARNING；
        - 候选经 ``is_available`` 三态单源校验：非 available/rebuildable
          不作保全与保留依据；
        - 命令超时/非零退出/异常降级 WARNING 返回 None，MUST NOT 阻塞停机路径。

        Returns: ``(wt_path, branch)`` 元组（wt_path 为 str——族内表征差异见
            模块级注释 ``G8QueryMixin`` 上方）；无匹配/歧义/不可用/git 失败返回 None。
        """
        if not spec_name:
            return None
        try:
            # -c core.quotePath=false + helper 内 unquote_git_path（code-review
            # item 8360737f053f，与 find_worktree_path 同口径）：非 ASCII
            # worktree 路径不被 C 转义引号形污染，目录名归属比对不失配。
            # 渲染解析统一走 parse_worktree_porcelain（5a95e5fdb8a7 单源化）。
            res = subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.project_root),
                    "-c",
                    "core.quotePath=false",
                    "worktree",
                    "list",
                    "--porcelain",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
        except (subprocess.TimeoutExpired, OSError) as e:
            self.logger.warning(
                "worktree_manager",
                f"find_worktree_by_spec('{spec_name}') 查询失败（降级不阻塞）: {e}",
            )
            return None
        if res.returncode != 0:
            self.logger.warning(
                "worktree_manager",
                f"find_worktree_by_spec('{spec_name}') git 非零退出（降级不阻塞）: "
                f"{res.stderr.strip()}",
            )
            return None

        # 本方法只保留自己的投影：目录名具名精确匹配的 (wt_path, branch)
        # 候选——detached worktree 无 branch 行（helper 记 branch=None），
        # 取不到具名分支，不作保全依据（滤除 None）。
        candidates: list = []  # (wt_path, branch) 具名精确匹配的候选
        for listed_path, listed_branch in parse_worktree_porcelain(res.stdout):
            if not listed_branch:
                continue
            if self._wt_name_matches_spec(Path(listed_path).name, spec_name):
                candidates.append((listed_path, listed_branch))

        if not candidates:
            return None
        # is_available 三态单源校验：非 available/rebuildable 候选不作为依据
        valid: list = []
        for path, branch in candidates:
            # known_registered=候选自身：上方 porcelain 解析即注册命中证据，
            # 复用之以免 is_available 内部对同一清单重复跑 git worktree list
            # 子进程（code-review item 7a197ebd354a，契约同 repair_site）
            state = self.is_available(path, branch, known_registered=Path(path))
            if state in (WT_AVAILABLE, WT_REBUILDABLE):
                valid.append((path, branch))
            else:
                self.logger.warning(
                    "worktree_manager",
                    f"find_worktree_by_spec('{spec_name}'): 候选 {path} "
                    f"(branch {branch}) 三态 {state}，不作保全/保留依据",
                )
        if len(valid) > 1:
            self.logger.warning(
                "worktree_manager",
                f"find_worktree_by_spec('{spec_name}'): 歧义命中 {len(valid)} 个 "
                f"在册 worktree（{[p for p, _ in valid]}）——不静默取首个，"
                f"按不可用处理",
            )
            return None
        if valid:
            return valid[0]
        return None

    def find_worktrees_by_spec(self, spec_name: str) -> list:
        """按 spec 名列出**全部**在册 worktree 路径（fix-recovery-branch-anchor D5）。

        与 ``find_worktree_by_spec`` 同源（``git worktree list --porcelain``
        真相 + 完整 spec 名 + 分隔符边界口径），但**不**做三态校验、**不**
        因歧义返回 None——停机保护集构造需要「同一 spec 的多个在册 worktree」
        的全部路径（「impl 已清只剩 repair」之外的常见形态：同一 spec 有
        impl- 与 repair- 两个在册 worktree）。

        算法：解析所有在册 worktree 的目录名，凡 ``_wt_name_matches_spec``
        命中即加入返回（目录名口径天然覆盖 ``_WT_NAME_PREFIXES`` 全部前缀
        impl/verify/repair/judge）。

        防御口径与 ``find_worktree_by_spec`` 同款：命令超时/非零退出/异常
        降级返回空清单，MUST NOT 阻塞调用路径。

        Returns: 在册 worktree 路径列表（str——族内表征差异见模块级注释
            ``G8QueryMixin`` 上方）；无匹配/git 失败返回 []。
        """
        if not spec_name:
            return []
        try:
            # -c core.quotePath=false + helper 内 unquote_git_path（code-review
            # item 8360737f053f，与 find_worktree_path 同口径）：非 ASCII
            # worktree 路径不被 C 转义引号形污染，目录名归属比对不失配。
            # 渲染解析统一走 parse_worktree_porcelain（5a95e5fdb8a7 单源化）。
            res = subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.project_root),
                    "-c",
                    "core.quotePath=false",
                    "worktree",
                    "list",
                    "--porcelain",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
        except (subprocess.TimeoutExpired, OSError) as e:
            self.logger.warning(
                "worktree_manager",
                f"find_worktrees_by_spec('{spec_name}') 异常降级空清单: {e}",
            )
            return []
        if res.returncode != 0:
            self.logger.warning(
                "worktree_manager",
                f"find_worktrees_by_spec('{spec_name}'): 非零退出→空清单 " f"(rc={res.returncode})",
            )
            return []
        # 本方法只保留自己的投影：目录名命中即收路径——helper 对 detached
        # 载体记 branch=None，此处不滤（「同一 spec 的多个在册 worktree」
        # 全集口径，含 detached，与既有行为一致）。
        paths: list = []
        for listed_path, _listed_branch in parse_worktree_porcelain(res.stdout):
            if self._wt_name_matches_spec(Path(listed_path).name, spec_name):
                paths.append(listed_path)
        return paths

    def find_branches_by_spec(self, spec_name: str) -> list:
        """按 spec 枚举候选实现分支（fix-recovery-branch-anchor D2/B，第三层回落）。

        事实源为 git refs（``git for-each-ref``），与 worktree 是否在册无关——
        覆盖「run 已成功、worktree 已清、branch 未落盘」窗口（本 SPEC 事故环 4）。

        - 枚举前缀与分支**创建端同源**：创建端硬编码 ``fenix/``
          （lifecycle.G1LifecycleMixin.create 内 _names 闭包的分支名拼装，
          code-review item ded13afb19bb：拆包后失效行号引用改方法级定位），
          配置 ``worktree.implement_branch_prefix`` 仅推送侧读取、
          非创建端事实源——本层取「配置值 ∪ 创建端 ``fenix/``」并集枚举，
          MUST NOT 仅凭配置值取前缀（非 fenix 配置下创建端仍产出
          ``fenix/<spec>-<ts>``，仅按配置枚举会扫空命名空间、本层静默失效）；
        - 候选口径为「完整 spec 名 + 分隔符边界」全等比较（与
          ``_wt_name_matches_spec`` / ``engine._resolve_push_branch`` 同口径）：
          去掉 ``<prefix>/`` 后按最后一个 ``-`` 分段，末段 MUST 为纯数字
          时间戳、其前段 MUST 与该 spec 名全等——spec 名互为前缀
          （``fix-x`` / ``fix-x-y``）时 glob 命中集合 MUST NOT 直接当候选；
          ``<prefix>/verify-<spec>-*`` 验证分支 MUST NOT 进入候选清单；
          解析统一走 :meth:`_impl_branch_owned_by_spec`（code-review
          9dd92d791918 三处内联归一）；
        - 排序（D2）：先取 ``git merge-base --is-ancestor <基线> <branch>``
          成立者（repair 已把基线合入分支的形态），按 committerdate 最新；
          无「已含基线」候选时取 ``git rev-list --count <基线>..<branch>``
          最大者；**零提交候选（``<基线>..branch`` 为空）自候选清单剔除、
          不参与排序**（闸门先于排序，见 tasks 2.5）；基线经共享解析器
          ``core.git_base_branch.resolve_base_branch`` 取（origin/HEAD →
          本地 main → master → 回退 "main"，evo-fix-resume-base-branch-
          portability 3.1——非 main 主干仓库此前分组恒退化、候选恒空）；
        - 防御口径（2.3）：命令超时/非零退出/异常降级 WARNING 返回空清单，
          MUST NOT 阻塞 boot 路径；MUST NOT 依赖 ``_active_worktrees`` /
          ``_wt_branches`` 内存表。

        Returns: 候选清单，每项 dict:
            ``{"branch": str, "ahead": int, "main_is_ancestor": bool,
              "committerdate": int}``
            按排序规则降序（最优在前）；无候选/失败返回 []。
        """
        if not spec_name:
            return []
        # 枚举前缀并集：创建端口径 fenix + 配置值（若不同）。MUST NOT 仅凭配置。
        prefixes = {"fenix", self._implement_branch_prefix or "fenix"}
        candidates: list = []  # {branch, ahead, main_is_ancestor, committerdate}
        try:
            # 基线经共享解析器取（evo-fix-resume-base-branch-portability
            # 3.1）：origin/HEAD → 本地 main → master → 回退 "main"，非
            # main 主干仓库不再恒空/分组退化。解析器吞异常回退常量、不抛错。
            base = resolve_base_branch(self.project_root)
            # sorted 收敛迭代序（与 pending_merge_since / _impl_branch_owned_by_spec
            # 的跨进程确定性惯例同源）：prefixes 是 set，裸迭代顺序受
            # PYTHONHASHSEED 影响逐进程不同；候选按本循环序追加后经 valid.sort
            # 稳定排序，主键并列时最终次序会随进程漂移。本处无需 len 降序——
            # 各 prefix 枚举的 pattern 互不重叠，无最长前缀优先诉求。
            for prefix in sorted(prefixes):
                # spec 名与命名空间前缀都套 glob.escape（与
                # locks._latest_stream_mtime 同口径），防 for-each-ref pattern
                # 按 fnmatch 展开元字符致枚举过配/漏配——prefix 来自配置
                # worktree.implement_branch_prefix 原样内插，取值含 * ? [ 时
                # 会被展开（code-review item e1018ad143ef）；普通字面量经
                # escape 原样返回，对既有配置无行为变化。
                pattern = (
                    f"refs/heads/{glob.escape(prefix)}/{glob.escape(spec_name)}-*"
                )
                res = subprocess.run(
                    [
                        "git",
                        "-C",
                        str(self.project_root),
                        "for-each-ref",
                        # lstrip=2 自 refs/heads 命名空间取短名
                        # （refs/heads/<prefix>/<branch> → <prefix>/<branch>），
                        # 不用 refname:short：仓库存在与分支同名的 tag 时
                        # short 名被消歧成 heads/<prefix>/<branch>，下游
                        # _impl_branch_owned_by_spec 的 <prefix>/ 前缀解析
                        # 失配 → 候选静默剔除（恢复锚回落失效；code-review
                        # item 2ab250db7a00）。无同名 tag 时两字段输出逐字
                        # 相同、零行为漂移。下游 rev 表达式同口径 refs/heads
                        # 显式限定——DWIM 解析 refs/tags 先于 refs/heads，
                        # 裸短名 rev 会被同名 tag 遮蔽算出假零提交（与
                        # branch_exists e15c05dd4ab5 同源口径）。
                        "--format=%(refname:lstrip=2)|%(committerdate:unix)",
                        "--sort=-committerdate",
                        pattern,
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=15,
                )
                if res.returncode != 0:
                    self.logger.warning(
                        "worktree_manager",
                        f"find_branches_by_spec('{spec_name}'): 枚举 "
                        f"'{pattern}' 非零退出（rc={res.returncode}）——降级空清单",
                    )
                    continue
                for line in res.stdout.splitlines():
                    # refname 允许含 "|"（check-ref-format 不禁），split("|")
                    # 会把名字含竖线的分支切错——parts[0] 成名字前缀、parts[1]
                    # 非时间戳（int 落 0），候选随后被静默剔除。解析意图实为
                    # 「最后一个 | 右侧是 committerdate」，改按最后一个 "|"
                    # 切分（code-review item 9b25e0c16044）；int 解析失败仍落 0。
                    name, sep, cdate_text = line.rpartition("|")
                    if not sep:
                        continue
                    name = name.strip()
                    try:
                        cdate = int(cdate_text.strip())
                    except ValueError:
                        cdate = 0
                    # 完整 spec 名 + 分隔符边界全等比较 + verify 验证分支剔除，
                    # 统一走 _impl_branch_owned_by_spec（9dd92d791918 三处内联
                    # 归一）：spec 名互为前缀（fix-x / fix-x-y）非全等命中剔除；
                    # verify- 按结构判别，spec 名自身以 verify- 开头的实现分支
                    # 不再被一刀切误伤（3f168f91d3af）。
                    if not self._impl_branch_owned_by_spec(name, spec_name, (prefix,)):
                        continue
                    candidates.append(
                        {
                            "branch": name,
                            "ahead": 0,
                            "main_is_ancestor": False,
                            "committerdate": cdate,
                        }
                    )
            if not candidates:
                return []
            # 逐候选计算 ahead 与「基线是否为祖先」；零提交候选剔除
            valid: list = []
            for cand in candidates:
                branch = cand["branch"]
                try:
                    anc = subprocess.run(
                        [
                            "git",
                            "-C",
                            str(self.project_root),
                            "merge-base",
                            "--is-ancestor",
                            # refs/heads 显式限定（与 branch_exists
                            # e15c05dd4ab5 同源口径）：DWIM 解析 refs/tags
                            # 先于 refs/heads，同名 tag 遮蔽裸短名 rev 解析。
                            # 基线侧 base 来自 resolve_base_branch 的裸短名
                            # （该名下本地分支已由解析器按 refs/heads 全名
                            # 校验存在），同法套全名防同名 tag 抢占基线致
                            # main_is_ancestor 分组失真；分支侧同口径。
                            f"refs/heads/{base}",
                            f"refs/heads/{branch}",
                        ],
                        capture_output=True,
                        timeout=15,
                    )
                    cand["main_is_ancestor"] = anc.returncode == 0
                except (subprocess.TimeoutExpired, OSError):
                    cand["main_is_ancestor"] = False
                try:
                    ahead = subprocess.run(
                        [
                            "git",
                            "-C",
                            str(self.project_root),
                            "rev-list",
                            "--count",
                            # refs/heads 显式限定（与 branch_exists
                            # e15c05dd4ab5 同源口径）：基线侧 base 同法套
                            # 全名，防同名 tag 抢占基线致 ahead 计数失真、
                            # 零提交剔除被遮蔽值污染。
                            f"refs/heads/{base}..refs/heads/{branch}",
                        ],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=15,
                    )
                    if ahead.returncode != 0:
                        continue  # 分支不可解析（已删）→ 剔除
                    try:
                        cand["ahead"] = int(ahead.stdout.strip() or "0")
                    except ValueError:
                        continue
                except (subprocess.TimeoutExpired, OSError):
                    continue
                if cand["ahead"] <= 0:
                    # 零提交候选（tip 与 main 同点）MUST NOT 为可保留锚点：
                    # 自候选清单剔除、不参与排序（tasks 2.5 闸门先于排序）
                    self.logger.warning(
                        "worktree_manager",
                        f"find_branches_by_spec('{spec_name}'): 零提交候选 "
                        f"'{branch}'（{base}..branch 为空）剔除，不参与排序",
                    )
                    continue
                valid.append(cand)
            if not valid:
                return []
            # 排序（D2，与 docstring/spec 排序规则一致）：「已含 main」分组
            # 优先；组内主排序键分形态——已含 main（repair 已把 main 合入
            # 分支的形态）按 committerdate 最新；无「已含 main」候选的回落
            # 形态按 ahead（``main..<branch>`` 提交数）最大；同键并列以
            # committerdate 最新裁决
            def _sort_key(c):
                if c["main_is_ancestor"]:
                    return (0, -c["committerdate"], -c["ahead"])
                return (1, -c["ahead"], -c["committerdate"])

            valid.sort(key=_sort_key)
            return valid
        except (subprocess.TimeoutExpired, OSError) as e:
            self.logger.warning(
                "worktree_manager",
                f"find_branches_by_spec('{spec_name}') 异常降级空清单: {e}",
            )
            return []

    @staticmethod
    def _wt_name_matches_spec(wt_name: str, spec_name: str) -> bool:
        """worktree 目录名是否精确对应 spec（``{impl,verify,repair,judge}-<spec>-<ts>``）。

        解析复用 :meth:`_spec_from_worktree_name`（目录名解析单源化，
        code-review item 69dad304997f——剥离载体前缀 + 末段纯数字时间戳
        的规则只此一份，任一侧边界规则调整不再静默漂移），再与目标精确
        比较（分隔符边界锚定，禁止子串包含）：``impl-fix-x-1`` 对 spec
        ``fix-x`` 命中、对 ``fix`` 不命中。非本框架命名（前缀不识别/
        缺时间戳段）解析返回 None，比较结果 False。前缀词表即模块级
        ``_WT_NAME_PREFIXES``（单源在 _spec_from_worktree_name 侧，含
        judge，a800466bdff4）。
        """
        if not wt_name or not spec_name:
            return False
        return G8QueryMixin._spec_from_worktree_name(wt_name) == spec_name

    def has_pending_merge(self, spec_name: str) -> bool:
        """该 spec 是否存在待合并实现分支（未并入 main 的提交）。

        evo-recovery-watch-transition-guard D1：recovery watch 判定 stale 前
        的过渡窗口豁免判据之一。判定标准：

          - 枚举 ``refs/heads/fenix/`` ∪ 配置 ``implement_branch_prefix``
            命名空间（创建端 ∪ 配置并集，与 find_branches_by_spec /
            _branch_protected_by_state 同口径；7c79c46aa62c——非 fenix 配置
            下仅按创建端命名空间枚举会漏配置命名空间的未合并分支，过渡豁免
            漏判走 fail-closed 方向：不豁免 → 提前判 stale）；
          - 候选分支按「完整 spec 名 + 分隔符边界」全等解析（去前缀后按
            最后一个 ``-`` 分段、末段 MUST 为纯数字、其前段与该 spec 名
            全等；口径同 :meth:`_wt_name_matches_spec`），验证分支 MUST NOT
            进入候选（归属解析统一走 ``_impl_branch_owned_by_spec``——
            verify- 结构判别，MUST NOT 复用 ``_spec_from_branch``：它剥
            ``verify-`` 前缀且硬编码 ``fenix/``）；
          - ``git rev-list --count <基线>..<branch>`` > 0（有未并入基线的提交；
            基线经共享解析器 ``resolve_base_branch`` 取，evo-fix-resume-base-
            branch-portability 3.1）。

        查询失败（git 超时/非零退出/异常）一律返回 False（fail-closed：不
        豁免 → 调用方走既有 stale 判定，不把真实卡死洗成健康）。

        Returns: 存在待合并分支 True；无/查询失败 False。
        """
        return self.pending_merge_since(spec_name) is not None

    def pending_merge_since(self, spec_name: str):
        """该 spec 待合并分支的产生时间（epoch 秒），无待合并返回 None。

        evo-recovery-watch-transition-guard D1（年龄来源）：供**有界性**回落
        ——自「未并入 main 的最新 committer date」起算，超过
        ``pm.recovery.transition_grace_minutes`` 仍未合并时回落既有 stale
        判定，避免「分支永挂 → 永不告警」把真实卡死洗成健康。

        取值口径：枚举归属该 spec 的实现分支（同 :meth:`has_pending_merge`
        的归属解析），对每个有未并入基线提交的候选分支取
        ``git log -1 --format=%ct <基线>..<branch>``（该分支未并入基线最新
        提交的 committer date，epoch 秒）；返回所有候选中的**最大值**（最近
        一次产生未合并提交的时刻——与实现分支自带的 ``-<ts>`` 时间戳同语义，
        均为「最近的实现/失败活动」，供调用方与 succeed 痕迹取 max 作年龄起点）。

        Returns: epoch 秒（int）；无待合并分支/git 失败返回 None（调用方
        MUST 以 ``isinstance(ts, (int, float))`` 判定，勿依赖 ``is not None``
        ——测试夹具替身 MagicMock 为真值）。
        """
        # 枚举前缀并集（7c79c46aa62c）：与 find_branches_by_spec /
        # _branch_protected_by_state 同口径——创建端 fenix ∪ 配置
        # implement_branch_prefix。非 fenix 配置下仅按创建端命名空间
        # （PENDING_MERGE_BRANCH_PREFIX）枚举会漏配置命名空间的未合并分支，
        # 过渡豁免漏判走 fail-closed（不豁免 → 提前判 stale）。
        prefixes = {"fenix", self._implement_branch_prefix or "fenix"}
        try:
            res = subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.project_root),
                    "for-each-ref",
                    # lstrip=2 自 refs/heads 命名空间取短名，理由同
                    # find_branches_by_spec（code-review item 2ab250db7a00）：
                    # refname:short 在同名 tag 并存时消歧成 heads/<prefix>/
                    # <branch>，_impl_branch_owned_by_spec 前缀解析失配 →
                    # 待合并候选漏判（has_pending_merge False → 过渡豁免
                    # 失效、仍具未合并分支的 spec 提前判 stale）。下游 rev
                    # 表达式同口径 refs/heads 显式限定——DWIM 解析 refs/tags
                    # 先于 refs/heads，裸短名 rev 会被同名 tag 遮蔽算出假
                    # 零提交、候选仍被剔（与 branch_exists e15c05dd4ab5
                    # 同源口径）。
                    "--format=%(refname:lstrip=2)",
                    # 前缀套 glob.escape（与 find_branches_by_spec 同源同口径，
                    # item e1018ad143ef）：prefix 来自配置 implement_branch_prefix
                    # 原样内插，含 * ? [ 时被 for-each-ref 按 fnmatch 展开/失配
                    # 致候选遗漏；普通字面量经 escape 原样返回，无行为变化。
                    *[f"refs/heads/{glob.escape(p)}" for p in sorted(prefixes)],
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
        except (subprocess.TimeoutExpired, OSError):
            return None
        if res.returncode != 0:
            return None
        # 基线经共享解析器取（evo-fix-resume-base-branch-portability 3.1）：
        # origin/HEAD → 本地 main → master → 回退 "main"；解析器吞异常回退
        # 常量、不抛错，查询失败方向由 rev-list 自身维持（非零退出 continue
        # → 最终 None，与既有 fail-closed 一致）。
        base = resolve_base_branch(self.project_root)
        latest: Optional[int] = None
        # [fenix-ignore:d0ec07620175] 性能余量非缺陷：候选仅归属该 spec 的数条分支，本地 git 子进程毫秒级，串行延迟可接受；批量改写在 boot/recovery 关键路径上的回归风险大于收益，保持现状
        for cand in res.stdout.splitlines():
            cand = cand.strip()
            if not self._impl_branch_owned_by_spec(cand, spec_name, prefixes):
                continue
            try:
                ahead = subprocess.run(
                    # refs/heads 显式限定（与 branch_exists e15c05dd4ab5
                    # 同源口径）：DWIM 解析 refs/tags 先于 refs/heads，
                    # 同名 tag 遮蔽裸短名 rev 解析。基线侧 base 来自
                    # resolve_base_branch 的裸短名，同法套全名防同名 tag
                    # 抢占基线致假零提交、候选仍被剔。
                    ["git", "-C", str(self.project_root), "rev-list", "--count", f"refs/heads/{base}..refs/heads/{cand}"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=15,
                )
            except (subprocess.TimeoutExpired, OSError):
                continue
            if ahead.returncode != 0:
                continue
            try:
                count = int(ahead.stdout.strip() or "0")
            except ValueError:
                continue
            if count <= 0:
                continue  # 已并入 main：不算待合并（design D1 反例：933/1014 已合并）
            try:
                ts = subprocess.run(
                    [
                        "git",
                        "-C",
                        str(self.project_root),
                        "log",
                        "-1",
                        "--format=%ct",
                        # refs/heads 显式限定（与 branch_exists
                        # e15c05dd4ab5 同源口径）：基线侧 base 同法套
                        # 全名，防同名 tag 抢占基线。
                        f"refs/heads/{base}..refs/heads/{cand}",
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=15,
                )
            except (subprocess.TimeoutExpired, OSError):
                continue
            if ts.returncode != 0:
                continue
            try:
                since = int(ts.stdout.strip())
            except ValueError:
                continue
            if latest is None or since > latest:
                latest = since
        return latest

    @staticmethod
    def _impl_branch_owned_by_spec(
        branch: str, spec_name: str, prefixes: Iterable[str] | None = None
    ) -> bool:
        """分支（``<prefix>/<spec>-<ts>``）是否精确归属该 spec 的实现分支（单一 helper）。

        evo-recovery-watch-transition-guard D1 归属精确性 + code-review
        9dd92d791918 三处内联归一：find_branches_by_spec /
        _branch_protected_by_state（stale_sweep G7）/ pending_merge_since 的
        「分支名去命名空间前缀 + 末段纯数字时间戳 + 前段与 spec 名全等」边界
        解析统一走本方法。MUST NOT 复用 ``_spec_from_branch``（它剥
        ``verify-`` 前缀，会把 ``<prefix>/verify-<spec>-<ts>`` 验证分支误算作
        本 spec 的实现分支）。对偶约束（code-review item abf1ff801bd1）：
        两者共享同一结构判别骨架，但对前段 ``verify-<spec>`` 选边解释相反——
        回推链按验证分支语义剥 ``verify-``（verifier 分支是其活调用方，
        lifecycle 收尾锁释放依赖该映射），本方法按实现分支语义整体全等；
        改任一侧选边 MUST 同步复核另一侧全部调用方。

        判别规则：

          - ``prefixes`` 缺省 ``("fenix",)``（创建端硬编码口径）；调用方按
            「创建端 ∪ 配置 implement_branch_prefix」并集传入（与
            find_branches_by_spec / _branch_protected_by_state 同口径，
            7c79c46aa62c）；匹配按**最长前缀优先**迭代（code-review item
            8492e629eaff）——并集是 set、迭代顺序受 PYTHONHASHSEED 影响，
            配置前缀为 fenix 的嵌套子命名空间（如 ``fenix/sub``）时，
            ``fenix/sub/<spec>-<ts>`` 须先命中 ``fenix/sub/`` 才能正确归属，
            最短先命中会把 rest 解析成 ``sub/<spec>`` 而误剔候选；
          - verify- 按**结构**判别而非裸 ``startswith("verify-")``
            （3f168f91d3af）：rest 去掉末段纯数字时间戳后，前段恰为
            ``verify-<spec>`` 才是验证分支——spec 名自身以 ``verify-`` 开头
            时，其实现分支（前段恰为 spec 名）不再被一刀切永久误伤
            （此前 recovery 回落候选清单与 pending_merge_since 对该类 spec
            恒为空，分支锚点回落与过渡豁免静默失效）。

        实锤（design D1 归属精确性）：`fenix/evo-add-fast-track-scale-precheck-*`
        命中 5 条分支，其中 ``...-4afdbe-<ts>``（2 条）属**另一 spec**
        ``evo-add-fast-track-scale-precheck-4afdbe``——前缀匹配会把别的 spec 的
        未合并提交算到本 spec 头上。本守卫对 spec ``evo-add-fast-track-scale-precheck``
        解析 ``...-4afdbe-1789277250`` 得前段 ``...-4afdbe`` ≠ spec → 不命中。

        Returns: 实现分支精确命中 True；验证分支 / 非本框架命名 / 他人分支 False。
        """
        if not branch or not spec_name:
            return False
        # [fenix:code-review:8492e629eaff] 最长前缀优先：调用方传 set
        # （fenix ∪ 配置 implement_branch_prefix），嵌套子命名空间配置下
        # 短前缀先命中会把 fenix/sub/<spec>-<ts> 误解析成 sub/<spec>，
        # 按 len 降序保证取最具体命名空间，跨进程确定性。
        for prefix in sorted(prefixes or ("fenix",), key=len, reverse=True):
            if branch.startswith(f"{prefix}/"):
                rest = branch[len(prefix) + 1 :]
                break
        else:
            return False
        parts = rest.rsplit("-", 1)
        if len(parts) != 2 or not parts[0] or not parts[1].isdigit():
            return False
        if parts[0] == f"verify-{spec_name}":
            return False  # 验证分支（<prefix>/verify-<spec>-<ts>）MUST NOT 进入候选
        return parts[0] == spec_name

    def branch_exists(self, branch: str) -> bool:
        """分支是否存在（``git show-ref --verify``）。repair 三态判定基准。

        严格限定 refs/heads 命名空间（code-review item e15c05dd4ab5）：
        ``rev-parse --verify`` 对 tag、短 hash、HEAD 等任意可解析 rev 都
        返回 0，且解析顺序 refs/tags 先于 refs/heads（同名 tag 会遮蔽
        分支）——与方法名/调用方语义（repair 三态「分支是否存活」）不符，
        异常输入（误传 sha/HEAD）会得到假阳性可用分支。调用方传入的均为
        短分支名字面量（``_guess_branch_from_worktree`` 的 abbrev-ref
        产出 / ``create_worktree_on_branch`` 入参 / repair 载体分支），
        收紧后对既有调用无行为变化。
        """
        if not branch:
            return False
        try:
            verify = subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.project_root),
                    "show-ref",
                    "--verify",
                    "--quiet",
                    f"refs/heads/{branch}",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
            return verify.returncode == 0
        except (subprocess.TimeoutExpired, OSError):
            return False

    def branch_tip(self, branch: str) -> Optional[str]:
        """分支 tip SHA（``git rev-parse --verify refs/heads/<branch>``），异常/不存在返回 None。

        显式限定 refs/heads 命名空间（code-review item 285f9f841681，口径
        对齐 ``branch_exists`` 的 e15c05dd4ab5 收紧）：裸 ``rev-parse
        --verify`` 对 tag、短 hash、HEAD 等任意可解析 rev 都返回 0，且解析
        顺序 refs/tags 先于 refs/heads——实现分支被同名 tag 遮蔽时，repair
        派发前后两次取到的基准 tip 都指向 tag 而非真实分支 tip，「分支 tip
        前进」校验被遮蔽值污染（误放行或误判未前进）。调用方传入的均为短
        分支名字面量，收紧后对既有调用无行为变化（refs/heads 全名解析仍
        输出该分支指向的 sha）。

        fix-repair-commit-enforcement D2：repair git 事实复核的「分支 tip 前进」
        判定基准——repair 派发前记录基准 tip，repair 后与当前 tip 比较。只读
        查询，不产生任何 worktree 写操作；超时/异常以 None 保守降级（调用侧
        据此跳过 tip 前进校验，不抛穿）。
        """
        if not branch:
            return None
        try:
            rev = subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.project_root),
                    "rev-parse",
                    "--verify",
                    f"refs/heads/{branch}",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
            if rev.returncode != 0:
                return None
            sha = rev.stdout.strip()
            return sha or None
        except (subprocess.TimeoutExpired, OSError):
            return None

    def find_implementer_worktree(self, spec_name: str) -> Optional[Path]:
        """Find the most recent active implementer worktree for a SPEC.

        Looks for directories matching impl-<spec>-* in the base dir.
        Returns the path of the newest one (by mtime), or None if none found.

        归属判定与 :meth:`_wt_name_matches_spec` 同口径：解析出完整 spec
        名全等比较（分隔符边界锚定，禁止子串包含）——spec 名互为前缀时
        （``fix-x`` vs ``fix-x-y``）裸 ``startswith`` 会误取他人 worktree。

        is_dir() 检查后 base_dir 被并发移除时 iterdir 抛
        FileNotFoundError/NotADirectoryError——对齐 stale_sweep 清扫侧的
        non-blocking 降级口径（code-review item bc23468839cf）：记 WARNING
        并返回 None，不沿 repair 认领调用链上抛。
        """
        if not self.base_dir.is_dir():
            return None
        candidates = []
        try:
            entries = list(self.base_dir.iterdir())
        except OSError as e:
            self.logger.warning(
                "worktree_manager",
                f"Implementer worktree scan failed (non-blocking): {e}",
            )
            return None
        for d in entries:
            if (
                d.is_dir()
                and d.name.startswith("impl-")
                and self._wt_name_matches_spec(d.name, spec_name)
            ):
                try:
                    candidates.append((d.stat().st_mtime, d))
                except OSError:
                    pass
        if not candidates:
            return None
        # 排序键显式取 mtime（code-review item 59ebdf72d4c4）：排序键语义
        # 显式、只按 mtime 比较；两个目录 mtime 完全相等时（低精度文件系统
        # 同一秒内创建的两个 worktree）Python 排序稳定、按元素插入序返回，
        # 不引入 (st_mtime, Path) 元组第二元素的隐式逐元素比较。
        candidates.sort(key=lambda t: t[0], reverse=True)
        return candidates[0][1]
