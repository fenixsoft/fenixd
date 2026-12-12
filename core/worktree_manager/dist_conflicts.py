"""dist_conflicts.py — G5 构建产物冲突/dist 重建（refactor-giant-classes D1/D5）。

原为 WorktreeManager 的 G5 职责方法集，原样搬移为 mixin（搬移时方法体
零改动；搬移后又追加了新方法，数量不以初搬清单为限）。
verify_contract 函数延迟导入（原方法体内已有延迟 import 模式）。
"""

from __future__ import annotations

import os
import signal
import subprocess

from pathlib import Path
from typing import Optional

from core.platform import api as pal
from core.worktree_manager.constants import (  # noqa: E402
    DASHBOARD_STATIC_ROOT,
)
# quotePath 反转义按实现归属直接取单源 core.git_text（code-review item
# 9d23b5840ade：不再经最重的兄弟模块 mergeback 反向导入其别名，避免连带
# 继承 mergeback 的模块级导入面），别名沿用旧名保住调用点与字符串 patch
# 路径零改动。
from core.git_text import unquote_git_path  # noqa: E402

_unquote_git_path = unquote_git_path
# C-quote 感知 rename 拆分单源（code-review item 446fb1f82c92）：porcelain 对
# 含空格路径强制引号包裹（git ≥ 2.25），引号内「 -> 」不参与切分；包 __init__
# 先 re-export constants 再装载子模块，本导入无装载环。
from core.worktree_manager.stash_guard import _split_rename_sides  # noqa: E402
from core.proc_utils import guard_killpg  # noqa: E402


def _collect_unmerged_paths(status_text: str) -> list:
    """从 ``git status --porcelain`` 输出采集 unmerged 冲突路径（唯一采集口径）。

    porcelain 状态码过滤（含 U 的双字符码与 AA/DD/AU/UA/DU/UD）+ rename
    ``old -> new`` 双胞胎拆分（两侧路径都计入）。``_resolve_build_artifact_conflicts``
    的产物自愈判定与 ``_collect_conflict_paths`` 的失败分类共用本函数，
    口径变更只动这一处，避免自愈判定与冲突分类漂移。

    路径段统一经 ``_unquote_git_path`` 反转义 C 引号形（code-review item
    446fb1f82c92）：porcelain 对含空格/非 ASCII 路径强制引号包裹
    （quotePath=false 只去非 ASCII 八进制转义、不去引号形，git ≥ 2.25 起
    含空格路径必带引号），不反转义则 paths_in 产物判定、checkout/git rm
    pathspec、冲突分类证据三条消费链全部失配。rename 拆分 C-quote 感知
    （stash_guard 单源 ``_split_rename_sides``），引号内自含「 -> 」不被
    误切，无引号载荷切分结果与旧 ``split(" -> ")`` 逐字节一致。
    """
    paths: list = []
    for line in status_text.splitlines():
        st = line[:2]
        if not ("U" in st or st in ("AA", "DD", "AU", "UA", "DU", "UD")):
            continue
        # 路径段不 strip（code-review item 980508d0cc99，口径对齐
        # _list_unmerged_files 的 4d158f275b1c「真实路径允许首尾空格」）：
        # porcelain v1 行前缀固定为「两字符状态码+一个空格」，切片 [3:] 已
        # 天然去掉分隔空格；strip 对引号形路径（两端是引号字符）本为 no-op，
        # 对裸形态路径（旧版 git 对空格路径不加引号）会剥掉真实首尾空格，
        # checkout/rm pathspec 与产物判定均不命中，产物冲突被静默归入语义
        # 冲突降级道。
        path = line[3:]
        # [fenix-ignore:5df180a3c6f5] 歧义成立但触发面趋零（文件名含 " -> " 且恰处 unmerged rename 条目且恰走产物自愈）且失败走语义冲突降级道非静默腐蚀；切 -z 须同改本文件 3 处 git 采集命令并把本唯一口径的输入契约改为 NUL 形态（调用方误喂行形态会静默采空致自愈整体失效），且与仓内 stash_guard/archive_commit/knowledge_backfill/spec_review 等其余行形态 " -> " 解析点割裂成格式孤岛，改动面与回归风险超出 info 级病态输入影响面
        if " -> " in path:
            paths.extend(_unquote_git_path(p) for p in _split_rename_sides(path))
        else:
            paths.append(_unquote_git_path(path))
    return [p for p in paths if p]


# 回退构建路径的整程超时（code-review item abd64890c023）：prepare 契约路径的
# 每步超时由 PREPARE_STEP_TIMEOUT 统一约束，本常量为回退路径（npm run build）
# 的同一量纲单点出处——调参时两条构建路径须同步评估，避免「契约路径成功、
# 回退路径超时」的口径分叉。
FALLBACK_BUILD_TIMEOUT_SECONDS = 600


def run_dist_build(
    project_root: Path,
    static_root: str | Path = DASHBOARD_STATIC_ROOT,
    logger=None,
    error_detail: list | None = None,
) -> bool:
    """执行主树构建（.fenix/verify.yaml prepare 驱动，回退 npm run build）。

    构建什么从 verify.yaml 的 prepare 段读取——不预设目标为 nodejs 项目，
    步骤自带 cwd、每步受 PREPARE_STEP_TIMEOUT 约束；契约缺失时回退历史
    行为（static_root 下 npm run build）；契约存在但未声明 prepare 视为
    「无构建步骤」，直接成功。回退路径下 static_root 无 package.json 视为
    skip（无可构建目标），与真实构建失败共用 False 返回值，error_detail
    留 skip 文案供调用方区分。

    fix-verdict-env-exemption-admin-handshake 1.1：自 ``_run_dist_build``
    提取的构建执行体模块级化（merge-back 确定性重建与 serving dist 新鲜度
    探针两处同源复用；design D3「构建命令契约与 merge-back 同源，不在
    serving 层硬编码 npm run build」）。

    Args:
        project_root: 主树项目根。
        static_root: 静态根（回退构建 cwd 与日志文案），缺省 dashboard 静态根。
        logger: 结构化 logger（warning 口径与提取前逐字一致）；传 None 时
            入口静默兜底（_NullLogger），按缺省签名调用不会 AttributeError。
        error_detail: 可选失败现场收集器（list）：失败时追加尾部日志文案
            （prepare 失败原因 / fallback 构建 stderr+stdout 尾 200 字符 /
            回退无 package.json 的 skip 说明），供 serving 探针把构建失败
            尾部日志写入 run 错误现场；不传时行为与提取前逐字节一致。
    """
    # logger=None 兜底（code-review item 0f9cdf3a8cec）：按缺省签名（只传
    # project_root）调用时，契约缺失回退 / prepare 失败 / 回退构建失败 /
    # 构建调用异常四条路径无条件 logger.warning 会 AttributeError。对齐
    # lifecycle.py 与 state_machine.py:502 的 _NullLogger 先例（延迟导入
    # 避免循环依赖；warning 为 *args 形参，与两参结构化调用签名兼容）。
    if logger is None:
        from core.state_machine import _NullLogger
        logger = _NullLogger()

    from core.verify_contract import (
        ensure_main_tree_deps,
        load_verify_contract,
        read_config_deps_mode,
        resolve_deps_mode,
        run_prepare_steps,
    )

    contract = load_verify_contract(project_root, logger)
    if contract is not None:
        if not contract.prepare:
            return True
        # add-main-tree-deps-provision：merge 后主树重建 dist 与验证同样
        # 可能缺 node_modules（主树只被 merge-back 写入、无人手工安装），
        # prepare 前按 cwd 集合预装依赖（mode 无 pm 配置通道，走
        # read_config_deps_mode + resolve_deps_mode 同源解析）。
        ensure_main_tree_deps(
            project_root,
            sorted({(s.cwd or ".") for s in contract.prepare}),
            mode=resolve_deps_mode(contract, read_config_deps_mode(project_root)),
            logger=logger,
        )
        # logger=logger（code-review item 144af89d6676）：per-step 信息与
        # fcntl 主机锁等待诊断（含持有者 pid 留痕）走此通道，漏传则 prepare
        # 失败只剩最终 err 串、构建卡点/持锁阻塞证据链缺失——与上方
        # ensure_main_tree_deps / load_verify_contract 的传参口径对齐。
        err = run_prepare_steps(contract, project_root, logger=logger)
        if err:
            logger.warning(
                "worktree_manager",
                f"dist rebuild prepare 失败: {err}",
            )
            if error_detail is not None:
                error_detail.append(str(err))
            return False
        return True
    static_dir = Path(project_root) / static_root
    if not (static_dir / "package.json").exists():
        logger.warning(
            "worktree_manager",
            f"dist rebuild skipped: no package.json under {static_root}",
        )
        # skip 也留现场（item bd0dbf8b8778）：skip 与真实构建失败共用 False
        # 返回值，无文案时调用方（serving 探针）拿不到任何失败原因。
        if error_detail is not None:
            error_detail.append(f"no package.json under {static_root}")
        return False
    try:
        # 回退构建改用 start_new_session + 超时进程组清扫（code-review item
        # 23fb5d47f396）：裸 subprocess.run(timeout=...) 超时只 kill 直接子进
        # 程 npm，npm 派生的 node 孙进程未经收组残留，会继续写 dist 目录，与
        # 紧随其后的 git add/checkout 竞态——按 verify_contract
        # ``_run_npm_provision`` 同款组清扫纪律（只读参照，本文件自含实现）：
        # start_new_session 使 leader 即进程组长（pgid == p.pid），超时 SIGTERM
        # 组 → wait → SIGKILL 组补刀 → 补 communicate 排空管道收尸，随后按
        # subprocess.run 同约定向调用方抛 TimeoutExpired（TimeoutExpired 属
        # SubprocessError 族，由下方既有 except 接管，失败口径不变）。
        p = pal.spawn_detached(
            ["npm", "run", "build"],
            cwd=str(static_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            # errors="replace"（对齐 wip_checkpoint.py 惯例）：非 UTF-8 构建
            # 输出（本地化工具链 GBK 等）按 strict 解码抛 UnicodeDecodeError
            # ——它属 ValueError 族，不在下方 except 范围内，会沿调用链上抛；
            # 降级为可截断的 error_detail 现场而非未捕获异常。
            text=True,
            encoding="utf-8",
            errors="replace",
            new_session=True,
        )
        try:
            out, err = p.communicate(timeout=FALLBACK_BUILD_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            # 提前取定 pgid 句柄：wait 回收 leader 后 getpgid 将抛
            # ProcessLookupError（亦可能 PermissionError 及其他 OSError
            # 族，均为 OSError 直接子类，单一 except OSError 已完整覆盖），
            # 组清扫补刀须用此句柄。
            try:
                pgid = os.getpgid(p.pid)
            except OSError:
                pgid = p.pid
            # 击杀最后一跳经自保护守卫（add-killpg-self-guard）：pgid 已提前
            # 取定直传；守卫拒绝（自身组/非正 pgid）与组已不存在同样静默。
            guard_killpg(
                pgid, signal.SIGTERM, caller="dist_conflicts.run_dist_build", resolve=False
            )
            try:
                p.wait(timeout=5)
            except Exception:
                pass
            # 组清扫补刀：leader 退出不等于组内已清——忽略 SIGTERM 的孙进程
            # （npm 派生的 node）会残留继续写 dist，无论 wait 成败都补一次
            # SIGKILL；ProcessLookupError＝组已清空，静默即可。
            guard_killpg(
                pgid, signal.SIGKILL, caller="dist_conflicts.run_dist_build", resolve=False
            )
            # 收尸：补一次 communicate 排空 stdout/stderr 管道并回收退出状态。
            try:
                p.communicate(timeout=5)
            except Exception:
                pass
            # 尽力回收：二次 communicate 超时（逃逸组外的孙进程持管道致 EOF
            # 不到来）时 leader 已被 SIGKILL，补 wait 即时回收其退出状态，
            # 不依赖 Popen.__del__ 挂入 subprocess._active 延迟轮询。
            try:
                p.wait(timeout=1)
            except Exception:
                pass
            raise
        if p.returncode != 0:
            # 回退构建失败时保留输出尾部现场（截断口径与 commit 失败取
            # stderr[:200] 的既有做法一致），编译错误多在末尾，便于从日志
            # 直接定位而不必人工重跑。
            detail = ((err or "") + "\n" + (out or "")).strip()[-200:]
            logger.warning(
                "worktree_manager",
                f"dist rebuild fallback build failed: {detail}",
            )
            if error_detail is not None:
                error_detail.append(detail)
        return p.returncode == 0
    except (subprocess.SubprocessError, OSError) as e:
        logger.warning(
            "worktree_manager",
            f"dist build invocation failed: {e}",
        )
        if error_detail is not None:
            error_detail.append(str(e))
        return False


class G5DistConflictsMixin:
    """G5 构建产物冲突/dist 重建（design D1 表 A G5）。"""


    def _resolve_build_artifact_conflicts(self) -> bool:
        """merge 冲突自愈：产物冲突无条件对齐 HEAD，语义冲突只看非产物路径。

        dist 冲突根治 A（2026-09-04 task-track 混合冲突连坐治理）。仅分支模式
        调用（merge 冲突态中）。判定与解决：
        1. ``git status --porcelain`` 收集 unmerged 条目（rename 形如
           ``old -> new`` 两侧路径都计入）；
        2. 无产物冲突路径 → False（纯语义冲突，交回调用方语义路径）；
        3. 产物路径**无条件对齐 HEAD**：HEAD 存在 → checkout HEAD -- p；
           HEAD 已删 → git rm。不再区分对齐分支版/主树版——merge 时 dist 永远
           以主树为准，分支重建的最终一致性由 merge 后 ``_rebuild_dist_after_merge``
           从合并后 src 确定性重建（dist 只是 src 的投影）；
        4. 收口：分支侧**干净 add** 的产物（非冲突新增，如新 hash chunk）一律
           移除，不复活旧构建物（原「布局被主树移动」场景的 stray 收口无条件化）；
        5. 全部冲突均为产物 → commit 完成 merge，return True；仍有语义冲突 →
           return False（**不 abort**——调用方语义路径统一 abort 并分类，
           此时收集到的冲突清单只含语义文件，失败指纹不再被 dist 噪声污染）。

        Returns: True 表示自愈完成且 merge 已提交。
        """
        try:
            # -c core.quotePath=false（code-review item 4b0f8e543e15）：非 ASCII
            # 路径保持原样输出，否则 porcelain 的 C 转义引号形会让下方
            # checkout/git rm 因路径失配而静默失效。与 _collect_conflict_paths
            # 的采集点同口径。
            res = subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.project_root),
                    "-c",
                    "core.quotePath=false",
                    "status",
                    "--porcelain",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            if res.returncode != 0:
                # status 采集失败留痕（code-review item c2811e63ab03）：命令失败
                # 与「无产物冲突」共用 False 返回语义，静默时调用方无法区分两
                # 者；且语义路径分类依赖的 _collect_conflict_paths 同样会失败
                # 返回空列表，分类证据一并缺失——非阻塞记录（行为不变：本轮
                # 自愈放弃，交回调用方语义冲突路径），口径对齐下方 staged/复查
                # 失败留痕。
                self.logger.warning(
                    "worktree_manager",
                    f"Build-artifact self-heal status probe failed "
                    f"(rc={res.returncode}): "
                    f"{(res.stderr or '').strip()[:200]} — abandoning "
                    f"self-heal this round, falling back to the caller's "
                    f"semantic conflict path",
                )
                return False

            conflict_paths = _collect_unmerged_paths(res.stdout)
            if not conflict_paths:
                return False
            # 产物判定走实例判定器（evo-merge-back-wip-artifact-scope D3）：
            # 项目配置的产物路径（如根级 dist/）也参与自愈判定。
            artifact_paths = self._artifacts.paths_in(conflict_paths)
            if not artifact_paths:
                return False

            # 产物路径无条件对齐 HEAD（HEAD 存在→取 HEAD 版；HEAD 已删→删除）
            head_artifacts = self._artifact_paths("HEAD")
            if head_artifacts is None:
                # HEAD 产物集不可知（item 57d34aa036b5）：命令失败时按保守
                # 分支放弃本轮自愈、交回调用方语义路径（abort 分类），不得把
                # 空集当「HEAD 已删」执行 git rm——HEAD 实际还存在的产物会被
                # 错删且随 merge 提交固化。
                self.logger.warning(
                    "worktree_manager",
                    "Build-artifact self-heal skipped: HEAD artifact paths "
                    "unknown (ls-tree failed)",
                )
                return False
            for p in artifact_paths:
                if p in head_artifacts:
                    co = subprocess.run(
                        # :(literal) 钉死字面量匹配（code-review item
                        # c3041a39b33e，对齐 stash_guard 的既有纪律）：产物
                        # 路径含 [ ] * ? 通配元字符时裸 pathspec 被 fnmatch
                        # 展开，同名通配邻件的工作区改动被 checkout 一并覆盖
                        ["git", "-C", str(self.project_root), "checkout", "HEAD", "--", f":(literal){p}"],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=60,
                    )
                    if co.returncode != 0:
                        # 非阻塞记录（remaining 复查仍兜底降级语义冲突），
                        # 避免 checkout 失败被静默吞掉（item 4b0f8e543e15）
                        self.logger.warning(
                            "worktree_manager",
                            f"checkout HEAD -- {p} failed during artifact "
                            f"self-heal: {(co.stderr or '').strip()[:200]}",
                        )
                else:
                    rm = subprocess.run(
                        [
                            # :(literal) 钉死字面量匹配（code-review item
                            # c3041a39b33e，对齐 stash_guard 既有纪律）：通配
                            # 元字符路径被裸 pathspec 展开会连带删除无关文件
                            "git",
                            "-C",
                            str(self.project_root),
                            "rm",
                            "-f",
                            "--ignore-unmatch",
                            "--",
                            f":(literal){p}",
                        ],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=30,
                    )
                    if rm.returncode != 0:
                        self.logger.warning(
                            "worktree_manager",
                            f"git rm -- {p} failed during artifact "
                            f"self-heal: {(rm.stderr or '').strip()[:200]}",
                        )
            # 收口：分支侧干净 add 的产物（非冲突新增）不复活——staged 产物中
            # HEAD 没有的一律移除（含旧路径双胞胎、对方重命名后的旧 hash chunk）。
            # 全量 staged 新增后按配置判定器过滤（code-review item
            # 6d8414eb218c）：不带 DASHBOARD_STATIC_ROOT 路径限定——配置在静态
            # 根之外（如根级 dist/）的产物同属「一律移除」语义，与判定器口径一致。
            # -c core.quotePath=false（code-review item 2ae764751712）：非 ASCII
            # 产物路径保持原样输出，否则 C 转义引号形让下方 _artifacts.paths_in
            # 判不中、git rm pathspec 失配，stray 收口漏收。与 _artifact_paths/
            # _list_unmerged_files 等采集点同口径。
            staged = subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.project_root),
                    "-c",
                    "core.quotePath=false",
                    "diff",
                    "--cached",
                    "--name-only",
                    "--diff-filter=A",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            if staged.returncode == 0:
                # 逐行反转义（code-review item e8b6c6ac8ddd，与
                # _artifact_paths/_rebuild_dist_after_merge 采集口径对齐）：
                # quotePath=false 只豁免非 ASCII 的 C 转义，含双引号/反斜杠/
                # 控制字符的路径仍输出 C-quote 引号形（-z 才不 munge）——
                # head_artifacts 已反转义，原样引号形行 paths_in 判不中且
                # 比对错位，stray 产物漏收随 merge 提交复活；无引号行原样
                # 返回（幂等）。
                strays = [
                    line
                    for line in self._artifacts.paths_in(
                        [
                            _unquote_git_path(p)
                            for p in staged.stdout.splitlines()
                            if p
                        ]
                    )
                    if line not in head_artifacts
                ]
                for p in strays:
                    rm = subprocess.run(
                        # :(literal) 钉死字面量匹配（code-review item
                        # c3041a39b33e，对齐 stash_guard 既有纪律）：stray
                        # 产物路径含通配元字符时裸 pathspec 被展开会连带
                        # 删除无关文件
                        ["git", "-C", str(self.project_root), "rm", "-q", "-f", "--", f":(literal){p}"],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=30,
                    )
                    if rm.returncode != 0:
                        # 非阻塞记录（remaining 复查与 commit 兜底不变），
                        # 避免 rm 失败致 stray 产物随 merge 提交复活且无告警
                        self.logger.warning(
                            "worktree_manager",
                            f"git rm -- {p} failed during stray "
                            f"artifact removal: {(rm.stderr or '').strip()[:200]}",
                        )
            else:
                # staged 采集失败留痕（code-review item c0ed1f04d75b）：无 else
                # 分支时旧 hash chunk / rename 双胞胎旧路径等 staged 新增产物会
                # 随 merge 提交复活且无告警——非阻塞记录（remaining 复查与
                # commit 兜底不变），口径对齐下方复查失败留痕。
                self.logger.warning(
                    "worktree_manager",
                    f"Build-artifact self-heal staged-adds probe failed "
                    f"(rc={staged.returncode}): "
                    f"{(staged.stderr or '').strip()[:200]} — cannot sweep "
                    f"stray branch-added artifacts, they may survive the "
                    f"merge commit",
                )
            # 剩余冲突：非产物路径仍冲突 → 语义冲突，交回调用方（不 abort）
            res2 = subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.project_root),
                    "-c",
                    "core.quotePath=false",
                    "status",
                    "--porcelain",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            remaining = _collect_unmerged_paths(res2.stdout) if res2.returncode == 0 else []
            if res2.returncode != 0:
                # 复查失败 = 无法确认剩余冲突：不静默吞掉分类证据，记 warning
                # 后仍尝试 commit（若确有 unmerged 条目，git 会拒绝提交走向
                # abort 路径，等价交回调用方）。
                self.logger.warning(
                    "worktree_manager",
                    f"Build-artifact self-heal status recheck failed "
                    f"(rc={res2.returncode}): "
                    f"{(res2.stderr or '').strip()[:200]} — cannot confirm "
                    f"remaining semantic conflicts, trying commit anyway",
                )
            if remaining:
                self.logger.warning(
                    "worktree_manager",
                    f"Build-artifact conflicts aligned to HEAD "
                    f"({len(artifact_paths)} paths); semantic conflicts remain: "
                    f"{remaining[:5]}",
                )
                return False
            # 完成原 merge
            commit = subprocess.run(
                ["git", "-C", str(self.project_root), "commit", "--no-edit"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
            )
            if commit.returncode != 0:
                self.logger.warning(
                    "worktree_manager",
                    f"Build-artifact self-heal commit failed: "
                    f"{(commit.stderr or '').strip()[:200]}",
                )
                subprocess.run(
                    ["git", "-C", str(self.project_root), "merge", "--abort"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                )
                return False
            self.logger.warning(
                "worktree_manager",
                f"Build-artifact conflicts aligned to HEAD "
                f"({len(artifact_paths)} paths) — dist rebuilt from merged src "
                f"afterwards to restore cross-spec consistency",
            )
            return True
        except (subprocess.SubprocessError, OSError) as e:
            self.logger.warning(
                "worktree_manager",
                f"Build-artifact self-heal error: {e}",
            )
            try:
                subprocess.run(
                    ["git", "-C", str(self.project_root), "merge", "--abort"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                )
            except Exception:
                pass
            return False

    def _run_dist_build(self) -> bool:
        """执行主树构建（.fenix/verify.yaml prepare 驱动，回退 npm run build）。

        fix-verdict-env-exemption-admin-handshake 1.1：构建执行体已提取为
        模块级 ``run_dist_build``（serving dist 新鲜度探针同源复用），本方法
        保留为薄委托、行为不变。供 merge 后确定性重建使用；测试通过 patch
        本方法模拟构建产物/失败的既有契约不变。
        """
        return run_dist_build(self.project_root, DASHBOARD_STATIC_ROOT, self.logger)

    def _unstage_static_root(self) -> None:
        """pathspec 限定 unstage 静态根（item 8bb77946bb6b/75e4515b7204）。

        不带 pathspec 的 reset 会把主树既有暂存（stash 降级残留等）一并
        unstage——限定 ``-- DASHBOARD_STATIC_ROOT`` 与 add -A 的 static 根
        作用域对称。``_rebuild_dist_after_merge`` 的 foreign 越界、HEAD 已在
        upstream、amend 失败恢复三个分支共用同一 unstage 语义，收敛于此
        （原为三处逐字重复调用）。
        """
        res = subprocess.run(
            [
                "git",
                "-C",
                str(self.project_root),
                "reset",
                "-q",
                "--",
                DASHBOARD_STATIC_ROOT,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        if res.returncode != 0:
            # 非零退出也留痕（item f5a16f7ba5c3，口径对齐 _heal_unmerged_files
            # 的 reset 失败处理）：index.lock 争用等场景下 unstage 失败时，越
            # 界/stale 暂存条目会残留 index，可被后续全树 amend/commit 静默
            # 折进提交——非阻塞记录，不改控制流（三个调用分支均按「unstage
            # 已尽力、仅保留工作区重建」继续）。
            self.logger.warning(
                "worktree_manager",
                f"git reset unstage of {DASHBOARD_STATIC_ROOT} failed: "
                f"{(res.stderr or '').strip()[:200]}",
            )

    def _rebuild_dist_after_merge(self) -> None:
        """merge 后从合并后 src 确定性重建主树产物（dist 冲突根治 B）。

        dist 已不入库（2026-09-04 决策）：本方法只负责刷新主树工作区产物，
        供常驻 dashboard（实时读盘）立即呈现合并后 UI。git 侧语义：dist 被
        ignore，重建产物不再 amend 进提交（git add 无可暂存）；历史分支仍
        携带跟踪版 dist 时，产物冲突无条件对齐 HEAD（=删除），merge 后重建
        即恢复工作区版。构建内容从 .fenix/verify.yaml prepare 读取（契约
        驱动，见 _run_dist_build）。
        仅当 merge 提交（HEAD^1..HEAD）触碰 static 根下非产物路径时重建。
        失败时保留现有工作区产物并告警——不回滚 merge、不抛异常（merge
        本身的成功语义不被重建失败否定）。
        """
        try:
            # -c core.quotePath=false：与本文件其余采集点同口径，非 ASCII 的
            # src 路径不做 C 转义引号形，startswith(DASHBOARD_STATIC_ROOT)
            # 与 is_artifact 才能命中（code-review item 4de8cd258b75）
            diff = subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.project_root),
                    "-c",
                    "core.quotePath=false",
                    "diff",
                    "--name-only",
                    "HEAD^1",
                    "HEAD",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            if diff.returncode != 0:
                # diff 探测失败留痕（code-review item fdf7b8522ab9）：浅克隆/
                # 被改写历史等场景 HEAD^1..HEAD 可能确定性失败，静默 return 与
                # docstring「失败时保留现有工作区产物并告警」承诺相悖——非阻
                # 塞记录（行为不变，仅补可见性），口径对齐下方口径漂移留痕。
                self.logger.warning(
                    "worktree_manager",
                    f"merge diff probe failed (rc={diff.returncode}): "
                    f"{(diff.stderr or '').strip()[:200]} — cannot tell whether "
                    f"the merge touched src, skipping dist rebuild; "
                    f"working-tree artifacts may lag merged src, rebuild "
                    f"manually per the .fenix/verify.yaml prepare contract",
                )
                return
            # 不 strip（code-review item bdcf16283b42，口径对齐
            # _list_unmerged_files 的 4d158f275b1c）：splitlines 已去换行，
            # 原行原样保留——diff --name-only（quotePath=false）对含首尾
            # 空格的路径原样输出不加引号，strip 会剥掉路径首尾空格致与
            # staged_paths 及磁盘真实路径失配（src_touched 漏判 / foreign
            # 误判跳过 amend）。
            # 逐行反转义（code-review item 1d06a81b3019）：diff --name-only
            # （quotePath=false）对含双引号/反斜杠/控制字符的路径仍输出
            # C-quote 引号形，不反转义则与已反转义的 staged_paths 及磁盘
            # 真实路径失配（src_touched 漏判 / foreign 误判跳过 amend）；
            # 无引号行原样返回（幂等），首尾空格不 strip 的口径不变。
            changed = [
                _unquote_git_path(l) for l in diff.stdout.splitlines() if l
            ]
            # 首个子句以 DASHBOARD_STATIC_ROOT 限定重建作用域（Non-Goals：不改
            # 重建触发面）；产物判定走实例判定器（evo-merge-back-wip-artifact-scope
            # D3，与预演闸/自愈同一口径）。
            src_touched = any(
                p.startswith(DASHBOARD_STATIC_ROOT) and not self._artifacts.is_artifact(p)
                for p in changed
            )
            if not src_touched:
                # 口径漂移留痕（code-review item 46163c06eb90）：自愈/产物判定
                # 面由配置驱动（全树），重建触发面限静态根——changed 命中配置
                # 产物路径但重建未触发时告警，不让工作区产物静默停留陈旧/缺失
                # 态（触发面行为不变，仅补可见性）。
                artifact_hits = self._artifacts.paths_in(changed)
                if artifact_hits:
                    self.logger.warning(
                        "worktree_manager",
                        f"merge changed configured artifact path(s) "
                        f"{artifact_hits[:10]} but static-root rebuild not "
                        f"triggered (no non-artifact src under "
                        f"{DASHBOARD_STATIC_ROOT}) — working-tree artifacts may "
                        f"lag merged src; rebuild manually per the "
                        f".fenix/verify.yaml prepare contract if needed",
                    )
                return
            if not self._run_dist_build():
                self.logger.error(
                    "worktree_manager",
                    "dist rebuild failed after merge — keeping existing "
                    "working-tree dist (may lag merged src); rebuild manually "
                    "per the .fenix/verify.yaml prepare contract (build root: "
                    f"{DASHBOARD_STATIC_ROOT})",
                )
                return
            add = subprocess.run(
                ["git", "-C", str(self.project_root), "add", "-A", "--", DASHBOARD_STATIC_ROOT],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
            )
            if add.returncode != 0:
                # add 失败可见性（code-review item 53677e0b5ef7）：非零原本静默
                # 落入下方 staged 为空早退；显式降级——保留工作区重建，不 amend。
                self.logger.warning(
                    "worktree_manager",
                    f"dist rebuild git add failed: "
                    f"{(add.stderr or '').strip()[:200]} — keeping rebuilt "
                    f"dist in working tree only",
                )
                return
            staged = subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.project_root),
                    # -c core.quotePath=false：与本文件其余采集点同口径（同
                    # 上方 diff），非 ASCII 路径不做 C 转义引号形，下方与
                    # changed 的子集比对才能命中
                    "-c",
                    "core.quotePath=false",
                    "status",
                    "--porcelain",
                    "--",
                    DASHBOARD_STATIC_ROOT,
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            if staged.returncode != 0:
                # 探针失败可见性（code-review item 52b11b78f27f）：与 add 失败 /
                # foreign / upstream 各分支同口径——不把命令失败当「空暂存」
                # 早退（add -A 已暂存的重建产物会无留痕残留、被后续全树提交
                # 静默折入），记 warning 并走 _unstage_static_root 收口。
                self.logger.warning(
                    "worktree_manager",
                    f"dist rebuild staged probe failed: "
                    f"{(staged.stderr or '').strip()[:200]} — unstaging static root",
                )
                self._unstage_static_root()
                return
            if not staged.stdout.strip():
                return  # 重建结果与提交版一致，无需 amend
            # 暂存范围守卫（code-review item 53677e0b5ef7）：add -A 面向整个
            # static 根，会把与本次 merge 无关的文件一并暂存（static 根下
            # untracked 非忽略文件；ensure_clean_tree stash 失败降级时残留的
            # tracked 脏改动），随 amend 写进合并提交后难以剥离。amend 前校验
            # staged 条目须全部落在「本次 merge 触碰路径（changed）∪ 产物路径」
            # 内（产物判定与上方 src_touched 同一实例判定器；重建生成的内容
            # 哈希新产物名不在 changed，靠 is_artifact 放行）——越界即 unstage、
            # 跳过 amend，仅保留工作区重建，合并提交内容不偏离「分支并入」语义。
            staged_paths = [
                # porcelain 行形态路径反转义（code-review item 446fb1f82c92）：
                # 含空格产物路径恒带引号包裹，不反转义则与 changed/判定器比对
                # 永不命中、真实产物误判 foreign 跳过 amend；rename 取新侧且
                # C-quote 感知（_split_rename_sides 单源），引号内「 -> 」不
                # 误切，无引号载荷行为不变。
                _unquote_git_path(_split_rename_sides(ln[3:])[-1])
                for ln in staged.stdout.splitlines()
                # porcelain 首位（index 列）非空格＝该条目确已暂存（item
                # 2e8df62a8f9a）：" M"/" D" 等仅工作树态条目并非 staged；
                # "??" untracked 条目首位为 "?" 同样未暂存（item
                # d2a54e88e9a9），一并排除不参与 foreign 判定——正常序列下
                # add -A 后静态根无未暂存残留，过滤仅为消除对「add 与探针
                # 之间无其他写手」这一时序假设的依赖，避免未来插入写手时把
                # 未暂存路径误判越界而跳过 amend。
                if len(ln) > 3 and ln[0] != " " and ln[:2] != "??"
            ]
            foreign = [
                p for p in staged_paths
                if p not in changed and not self._artifacts.is_artifact(p)
            ]
            if foreign:
                self.logger.warning(
                    "worktree_manager",
                    f"dist rebuild staged path(s) unrelated to this merge "
                    f"({foreign[:10]}) — amend skipped, rebuilt dist kept in "
                    f"working tree only",
                )
                # pathspec 限定 unstage 范围，语义见 _unstage_static_root。
                self._unstage_static_root()
                return
            # merge 提交已在 upstream 上（已被外部推送）时，amend 会改写已发布
            # 历史——跳过 amend，unstage 后仅保留工作区重建。
            if self._head_on_upstream():
                # 同 foreign 分支：unstage 语义见 _unstage_static_root。
                self._unstage_static_root()
                self.logger.warning(
                    "worktree_manager",
                    "merge commit already on upstream — dist rebuild kept in "
                    "working tree only, amend skipped",
                )
                return
            # pathspec 限定 amend 作用域（code-review item fde5d41d1130）：不带
            # pathspec 的 amend 提交整个 index，static 根之外若已有暂存内容
            # （stash 降级残留被后续操作暂存、并发组件写入 index）会被一并折进
            # 合并提交——与上方守卫检查面（-- DASHBOARD_STATIC_ROOT）及 unstage
            # 分支同口径，语义同 _commit_verification_report 的 --only。
            amend = subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.project_root),
                    "commit",
                    "--amend",
                    "--no-edit",
                    "--",
                    DASHBOARD_STATIC_ROOT,
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
            )
            if amend.returncode != 0:
                # 恢复干净：unstage + dist 回到提交版，不让脏树阻塞后续 merge。
                # （reset 语义见 _unstage_static_root，与 foreign/upstream 同款。）
                self._unstage_static_root()
                checkout = subprocess.run(
                    [
                        "git",
                        "-C",
                        str(self.project_root),
                        "checkout",
                        "HEAD",
                        "--",
                        DASHBOARD_STATIC_ROOT,
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=60,
                )
                if checkout.returncode != 0:
                    # 复位失败留痕（code-review item 5f78bd6f89c0，口径对齐
                    # _unstage_static_root 的非零 WARNING）：静态根下无 HEAD
                    # 跟踪文件（dist 不入库语义下常见）时 checkout 因
                    # pathspec 无匹配而失败，「dist 回到提交版」意图静默落
                    # 空——非阻塞记录，不改控制流（恢复分支本以「尽力复位」
                    # 继续）。
                    self.logger.warning(
                        "worktree_manager",
                        f"git checkout restore of {DASHBOARD_STATIC_ROOT} "
                        f"failed, static-root working tree not reset: "
                        f"{(checkout.stderr or '').strip()[:200]}",
                    )
                self.logger.error(
                    "worktree_manager",
                    f"dist rebuild amend failed: " f"{(amend.stderr or '').strip()[:200]}",
                )
                return
            self.logger.info(
                "worktree_manager",
                "dist rebuilt from merged src（不入库；常驻 dashboard 读盘即最新）",
            )
        except (subprocess.SubprocessError, OSError) as e:
            self.logger.error(
                "worktree_manager",
                f"dist rebuild after merge failed unexpectedly: {e}",
            )

    def _head_on_upstream(self) -> bool:
        """HEAD 是否已被推送到 upstream（远程跟踪分支已包含 HEAD）。

        code-review item 302b781b7c51：amend 会改写刚产生的合并提交，若该提交
        已被外部（人工/其它实例）推送，amend 即改写已发布历史。判定口径：
        ``@{u}`` 存在且 HEAD 为其祖先（``merge-base --is-ancestor``，覆盖
        upstream 等于或领先 HEAD 两种已推送形态）。无 upstream 或探针失败时
        返回 False——保守维持原 amend 行为，不让探针故障阻断重建。
        """
        try:
            upstream = subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.project_root),
                    "rev-parse",
                    "--verify",
                    "--quiet",
                    "@{u}",
                ],
                capture_output=True,
                text=True,
                # encoding/errors（code-review item 09184c397108）：text=True
                # 缺省按 locale strict 解码，非 ASCII upstream 名会抛
                # UnicodeDecodeError（不在下方 except 捕获范围）——与本文件
                # 其余采集点同口径。
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            if upstream.returncode != 0 or not upstream.stdout.strip():
                return False
            ancestor = subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.project_root),
                    "merge-base",
                    "--is-ancestor",
                    "HEAD",
                    "@{u}",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            return ancestor.returncode == 0
        except (subprocess.SubprocessError, OSError):
            return False

    def _artifact_paths(self, rev: str) -> Optional[set]:
        """列出 <rev> 中全部构建产物路径（按目录层次容错判定，全树枚举）。

        全树枚举（code-review item 044c4c78d747）：产物路径由项目配置驱动，
        可声明在 DASHBOARD_STATIC_ROOT 之外（如根级 dist/）；若只在 static 根
        内枚举，冲突对齐分支会把这些路径误判为「HEAD 已删」而遭 git rm——
        错误删除随 merge 提交固化，且 ``_rebuild_dist_after_merge`` 的
        src_touched 判定同样限静态根、不会触发重建兜底。
        """
        # -c core.quotePath=false（code-review item 3de86817b197）：非 ASCII
        # 产物路径保持原样输出，否则 HEAD 侧 C 转义引号形与 conflict_paths
        # 的原样形态失配，真实存在的路径会误判「HEAD 已删」而遭 git rm。
        # 与 _resolve_build_artifact_conflicts/_collect_conflict_paths 的
        # 采集点同口径。
        try:
            ls = subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.project_root),
                    "-c",
                    "core.quotePath=false",
                    "ls-tree",
                    "-r",
                    "--name-only",
                    rev,
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
        except (subprocess.SubprocessError, OSError) as e:
            # 超时（TimeoutExpired）/git 缺失等异常路径与非零返回码同口径
            # （item fcf3a6b13d0c）：返回 None 让调用方走「HEAD 产物集不可知，
            # 跳过自愈」的轻量分支——异常若穿透到
            # _resolve_build_artifact_conflicts 的外层 except 会直接 abort
            # merge，丢弃整轮合并重试成本。
            self.logger.warning(
                "worktree_manager",
                f"git ls-tree {rev} raised during artifact paths probe: {e}",
            )
            return None
        if ls.returncode != 0:
            # 命令失败 ≠ HEAD 无产物（item 57d34aa036b5）：瞬时故障（超时/
            # git 锁争用）下静默返回空集会让调用方把「HEAD 产物集不可知」
            # 等价为「HEAD 已删」而落 git rm 分支——留痕并返回 None，与
            # checkout/git rm 失败分支的 warning 口径一致。
            self.logger.warning(
                "worktree_manager",
                f"git ls-tree {rev} failed during artifact paths probe: "
                f"{(ls.stderr or '').strip()[:200]}",
            )
            return None
        # 产物判定走实例判定器（evo-merge-back-wip-artifact-scope D3），与其余
        # 调用点同一口径。逐行反转义（code-review item 1d06a81b3019，与
        # _collect_unmerged_paths/_parse_merge_blockers 的采集口径对齐）：
        # core.quotePath=false 只豁免非 ASCII 的 C 转义，含双引号/反斜杠/
        # 控制字符的路径仍被 C-quote 引号形（-z 才不 munge）——集合内存引号
        # 形会与冲突侧反转义后的真实路径失配，HEAD 仍存在的产物误走 git rm
        # 分支且随 merge 提交固化、stray 收口的比对同样错位；无引号行原样
        # 返回（幂等）。
        return {
            path
            for path in (
                _unquote_git_path(line) for line in ls.stdout.splitlines()
            )
            if self._artifacts.is_artifact(path)
        }

    def _parse_merge_blockers(self, error: str) -> list:
        """从 git 的 'local changes would be overwritten by merge' 错误中解析路径。

        错误形如::

            error: Your local changes to the following files would be overwritten by merge:
            \t<path1>
            \t<path2>
            Please commit your changes or stash them before you merge.

        无法解析或不含该错误时返回空列表。
        """
        # [fenix-ignore:1ec8c40ae174] 唯一调用点 mergeback.py 的全部 git merge 子进程已注入 env LC_ALL=C 固化 C locale（75b31cad），error 恒为英文文案，条目所述本地化解析失效不存在
        marker = "would be overwritten by merge:"
        idx = error.find(marker)
        if idx == -1:
            return []
        paths = []
        for line in error[idx + len(marker) :].splitlines():
            if not line.strip():
                if paths:
                    break  # 空行＝路径段结束
                continue
            # 路径段不 strip（code-review item 4b2c83b56c2e，口径对齐
            # _collect_unmerged_paths 980508d0cc99 / _list_unmerged_files
            # 4d158f275b1c「真实路径允许首尾空格」）：阻塞路径行固定为「单个
            # 分隔 tab + 路径原文」（unpack-trees.c add_rejected_path 输出
            # ``\t<path>\n``，splitlines 已去换行），removeprefix 只去分隔
            # tab；strip 会剥掉路径真实首尾空格，下游 untrack（check-ignore
            # --stdin 精确匹配）/ discard（show <branch>:<path>）自愈 pathspec
            # 静默不命中，两级自动自愈整体失效。哨兵行（Please commit 等）
            # 不带 tab 前缀，removeprefix 对其为 no-op，终止判定不受影响。
            text = line.removeprefix("\t")
            if not text or text.startswith(("Please commit", "Aborting", "error:", "Merge with")):
                break
            # code-review item 66c36ab8700a：core.quotePath 缺省开启，git 对
            # 非 ASCII 阻塞路径输出带引号 C 转义形（LC_ALL=C 只固化文案语言，
            # 不关 quotePath），不反转义则与工作区真实路径失配、下游自愈
            # pathspec 静默不命中；无引号 ASCII 路径原样返回（幂等）。
            paths.append(_unquote_git_path(text))
        return paths

    def _list_unmerged_files(self) -> list | None:
        """枚举主树中全部 UU 未合并文件（merge 冲突 / stash pop 冲突残留）。

        ``git ls-files -u -z`` 对每个冲突文件输出 1~3 条记录（stage 1/2/3），
        NUL 分隔、记录末段为路径；去重后返回排序后的路径列表。命令失败（子进程异常/非零返回）返回
        ``None``（code-review item f636712de58a）：与「rc=0 且无输出＝确无 UU
        文件」的空列表可区分，调用方在 pop CONFLICT 分支据此走保守分支处置，
        不得把枚举失败当作「无冲突/自愈完成」。

        路径不转义不 strip（口径对齐 repair_site.repair_site_facts 的 -z 记录
        切分，code-review item 4d158f275b1c）：``-z`` 下路径不经引用，路径段
        仅凭制表符定位、原样保留——真实路径允许首尾空格，strip 会让返回路径
        与磁盘真实路径失配。路径原样传给 ``_triage_stash_pop_conflicts`` 拼
        cat-file/checkout --theirs 的 pathspec，引号 C 转义形或首尾失配都
        会永不命中，态 1/态 2 自愈对该类冲突文件恒失败退到态 3；
        ``-c core.quotePath=false``（与 ``_collect_conflict_paths`` 的采集点
        同口径）保留为防线。
        """
        try:
            # [fenix-ignore:b229780a54d9] 本采集点已带 -c core.quotePath=false（与 _collect_conflict_paths 同口径），非 ASCII 路径原样返回，条目描述的转义失配不存在
            ls = subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.project_root),
                    "-c",
                    "core.quotePath=false",
                    "ls-files",
                    "-u",
                    "-z",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
        except (subprocess.SubprocessError, OSError):
            return None
        if ls.returncode != 0:
            # 非零返回＝枚举失败，不得与「rc=0 且无输出＝确无 UU 文件」混淆
            return None
        if not ls.stdout.strip():
            return []
        paths: set = set()
        # -z 记录以 NUL 分隔且路径段不经引用（与 repair_site.repair_site_facts
        # 同款切分）：记录格式 <mode> <hash> <stage>\t<path>，仅凭制表符定位
        # 路径段、原样保留不 strip——真实路径允许首尾空格（item
        # 4d158f275b1c：原 strip 口径会剥掉首尾空格致路径与磁盘失配，下游
        # :(literal) pathspec 恒不命中、态 1/态 2 自愈退态 3）；末尾 NUL 切出
        # 的空记录被下方无制表符检查自然跳过。
        for record in ls.stdout.split("\x00"):
            if "\t" not in record:
                continue
            path = record.split("\t", 1)[1]
            if path:
                paths.add(path)
        return sorted(paths)

    def _collect_conflict_paths(self) -> list:
        """枚举主树 merge 冲突挂起态的冲突路径（自愈判定与 repair 分类共用）。

        add-merge-back-repair-lane D1：与 ``_resolve_build_artifact_conflicts``
        同一采集口径（``git status --porcelain`` 中 unmerged 状态码的路径，
        rename ``old -> new`` 双胞胎两侧都计入），确保「产物自愈已尝试仍失败」的
        冲突分类与实际自愈判定一致。非冲突态/命令失败返回空列表。
        """
        try:
            # -c core.quotePath=false：与 _resolve_build_artifact_conflicts 的
            # 采集点同口径（item 4b0f8e543e15），非 ASCII 路径不做 C 转义
            res = subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.project_root),
                    "-c",
                    "core.quotePath=false",
                    "status",
                    "--porcelain",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
        except (subprocess.SubprocessError, OSError):
            return []
        if res.returncode != 0:
            return []
        return _collect_unmerged_paths(res.stdout)

    def _rm_working_tree_leftover(self, f: str) -> None:
        """checkout 自愈失败后清除「HEAD 侧已删」冲突文件的工作区残留。

        DU/UD（modify/delete）冲突中 HEAD 侧已删该路径时，``checkout -f
        HEAD -- <f>`` 因 pathspec 在 HEAD 不存在而必然失败，仅靠调用方的
        ``git reset`` 只把 index 条目清回 HEAD（即从 index 移除），stash/冲突
        侧版本仍残留在工作区成 untracked 文件，可被后续全树 ``add -A`` 类操
        作静默收编复活已删路径。先 ``cat-file -e HEAD:<f>`` 探明 HEAD 确无
        该路径（探针非零退出须带缺失语义才走 rm 分支——rc=1 或 stderr 缺失
        文案；其余非零退出按探针不可知保守不清，与 _artifact_paths 探针失败
        返回 None 的保守口径一致，code-review item c3ace5e2257a。
        checkout 因瞬时故障失败但 HEAD 仍在时不误删，保持原样交调
        用点 remaining 复查兜底），再 ``git rm -f --ignore-unmatch`` 同步清
        掉 index 条目与工作区残留——口径对齐
        ``_resolve_build_artifact_conflicts`` 的「HEAD 已删 → git rm」分支。
        rm 失败仅留痕非阻塞（残留复查与条目保留机制仍兜底）。
        """
        try:
            probe = subprocess.run(
                ["git", "-C", str(self.project_root), "cat-file", "-e", f"HEAD:{f}"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
        except (subprocess.SubprocessError, OSError) as e:
            # 探针不可用（超时/git 缺失）＝HEAD 侧有无不可知：保守不清，
            # 与 _artifact_paths 探针失败返回 None 的保守口径一致
            self.logger.warning(
                "worktree_manager",
                f"HEAD existence probe for {f} failed during self-heal: "
                f"{type(e).__name__}: {e}",
            )
            return
        if probe.returncode == 0:
            # HEAD 侧仍在：保持原样交调用点 remaining 复查兜底（不误删）。
            return
        probe_stderr = probe.stderr or ""
        # 非零退出须区分「HEAD 确无该路径」与「探针瞬时失败」（code-review
        # item c3ace5e2257a，对齐 _artifact_paths 探针失败返回 None 的
        # 57d34aa036b5 保守口径）：rc=1（``-e`` 的纯缺失语义）或 stderr 为
        # 缺失文案——实测形态「fatal: path '<f>' does not exist in
        # 'HEAD'」，旧版/其他形态「Not a valid object name HEAD:<f>」——才
        # 走 git rm；其余非零退出（对象库读错误、HEAD 解析异常等）＝探针
        # 不可知，保守不清：HEAD 侧文件实际仍在（探针瞬时故障）时直接 rm
        # 会误删 tracked 文件并把删除固化进后继 merge 提交。
        if not (
            probe.returncode == 1
            or "does not exist in" in probe_stderr
            or "Not a valid object name" in probe_stderr
        ):
            self.logger.warning(
                "worktree_manager",
                f"HEAD existence probe for {f} inconclusive during self-heal "
                f"(rc={probe.returncode}): {probe_stderr.strip()[:200]} — "
                f"conservative skip",
            )
            return
        rm = subprocess.run(
            # :(literal) 钉死字面量匹配（code-review item c3041a39b33e，
            # 对齐 stash_guard 的既有纪律）：冲突路径含 [ ] * ? 通配元字符时
            # 裸 pathspec 被 fnmatch 展开，无关文件被连带移出索引与工作区
            ["git", "-C", str(self.project_root), "rm", "-f", "--ignore-unmatch", "--", f":(literal){f}"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        if rm.returncode != 0:
            self.logger.warning(
                "worktree_manager",
                f"git rm -- {f} failed during self-heal (HEAD-side "
                f"deleted): {(rm.stderr or '').strip()[:200]}",
            )

    def _heal_unmerged_files(self, conflict_files: list) -> None:
        """对 UU 文件执行自愈：丢弃 stash/冲突合并态，统一回退 HEAD 版本。

        ``-f`` 是兼容性防御而非该形态下的必需：带 tree-ish 的 ``git checkout
        HEAD -- <file>`` 本身即覆盖工作区并清除 UU 冲突态（新式 git 实测
        rc=0），报 "path is unmerged" 的是无 tree-ish 的索引形态 ``git
        checkout -- <file>``（部分旧版 git 行为更保守）——``-f`` 保证各版本
        各形态下都强制从 HEAD 还原。stash 应用内容与冲突合并态一并丢弃，
        工作区与 index 统一回到 HEAD 侧版本（不存在被「保留」的 merge 结果，
        丢弃面即 conflict_files 上的全部本地改动，调用点告警须明示）。随后
        ``git reset``（pathspec 限定冲突文件）兜底清空 index 中残留的冲突
        条目，使主树回到干净可写状态。
        """
        for f in conflict_files:
            try:
                # [fenix-ignore:ba7d0580ab35] 条目描述的裸 pathspec 调用在当前代码中不存在：本函数 checkout/reset、_resolve_build_artifact_conflicts 的 checkout/rm/stray rm、_rm_working_tree_leftover 的 rm 已按 item c3041a39b33e（提交 dff2058b1）全部钉 :(literal)
                res = subprocess.run(
                    # :(literal) 钉死字面量匹配（code-review item c3041a39b33e，
                    # 对齐 stash_guard 的既有纪律）：冲突路径含 [ ] * ? 通配元
                    # 字符时裸 pathspec 被 fnmatch 展开，同名通配邻件的未提交
                    # 改动被 checkout 一并覆盖丢失
                    ["git", "-C", str(self.project_root), "checkout", "-f", "HEAD", "--", f":(literal){f}"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=30,
                )
            except (subprocess.SubprocessError, OSError) as e:
                self.logger.warning(
                    "worktree_manager",
                    f"checkout -f HEAD -- {f} failed during self-heal: "
                    f"{type(e).__name__}: {e}",
                )
                # 异常态同样意味着自愈未完成、HEAD 侧已删路径的工作区残留
                # 可能在场，与 rc!=0 分支同款清理防残留被后续 add -A 类操作
                # 复活（item 47ad509cb046；_rm_working_tree_leftover 自带
                # cat-file 探针，HEAD 侧仍在时保守不清，异常态下调用同样安全）
                self._rm_working_tree_leftover(f)
            else:
                if res.returncode != 0:
                    # 非阻塞记录（调用点 remaining 复查仍兜底），避免 checkout
                    # 失败被静默吞掉（item f5c6d3e28733，口径对齐
                    # _resolve_build_artifact_conflicts 的先例）
                    self.logger.warning(
                        "worktree_manager",
                        f"checkout -f HEAD -- {f} failed during stash-pop "
                        f"self-heal: {(res.stderr or '').strip()[:200]}",
                    )
                    self._rm_working_tree_leftover(f)
        # 清空 index 残留的 staged 冲突条目（mixed reset，不动工作区）。
        # pathspec 限定 reset 范围（code-review item d2a5c64158c4，与
        # _rebuild_dist_after_merge 的 8bb77946bb6b/75e4515b7204 先例同口径）：
        # 不带 pathspec 的裸 reset 作用域是整个 index，会把主树中与本轮
        # stash-pop/merge 冲突无关的既有暂存（用户手工暂存、ensure_clean_tree
        # stash 失败降级残留等）一并 unstage，静默打散用户暂存集——unmerged
        # 条目对指定路径 reset 到 HEAD 即可清除冲突态，无需全树 reset。
        if not conflict_files:
            # 调用点保证非空；防御空表时退化为无 pathspec 的全树 reset
            return
        try:
            res = subprocess.run(
                [
                    # :(literal) 钉死字面量匹配（code-review item
                    # c3041a39b33e，对齐 stash_guard 既有纪律）：逐路径钉
                    # 字面量，通配元字符路径被裸 pathspec 展开会把无关文件
                    # 的 index 态一并 unstage
                    "git",
                    "-C",
                    str(self.project_root),
                    "reset",
                    "-q",
                    "--",
                    *[f":(literal){p}" for p in conflict_files],
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
        except (subprocess.SubprocessError, OSError) as e:
            self.logger.warning(
                "worktree_manager",
                f"git reset failed during stash-pop self-heal: {type(e).__name__}: {e}",
            )
        else:
            if res.returncode != 0:
                # 非零退出也留痕（item 0854cf852ce3，口径对齐上方 checkout 的
                # rc 检查）：reset 失败时残留冲突条目不再静默无任何留痕，非阻
                # 塞不改控制流，调用点 remaining 复查仍兜底。
                self.logger.warning(
                    "worktree_manager",
                    f"git reset failed during stash-pop self-heal: "
                    f"{(res.stderr or '').strip()[:200]}",
                )
