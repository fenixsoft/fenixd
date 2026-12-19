"""core.dashboard.data.admin_stray_wip — 主树散件 WIP 根治执行器。

code-review item 2b295d77482e（D3 分组惯例）：admin_actions.py 中 evo-stray
系列的主树 git 散件根治族（commit/untrack_stray_wip 与 untracked 认领的
archive/ignore/delete）整体拆出本模块——三类职责（请求信号与 STATE 写操作 /
裁决映射执行器 / 主树 git 散件根治）的失败语义、测试面与改动频率不同，
独立成模块降低单文件定位与并行改动摩擦。函数体逐行原样搬移，零逻辑改动。

兼容约定：admin_actions.py 顶部显式 re-export 本模块全部迁出符号，旧导入
路径（tests 与 core.worktree_manager.stray_wip 经 admin_actions 导入
parse_stray_wip_manifest / _exec_*）保持有效；.gitignore 字节写助手
_atomic_write_bytes 为两模块共用（admin_actions 的场景修订回滚亦消费），
同经 re-export 解析。

signal_type 绑定守卫单源（design D4）：本族执行器是 admin 处置动作中对主树
执行 git 写/文件触碰的唯一暴露面，各执行器入口 fail-closed 校验
signal_type 白名单（详见各常量注释）。
"""

import logging
import os
import re
from core.fs_utils import flock_exclusive, flock_release
from core.platform import api as pal
from core.dashboard.data._logutil import TagLoggerAdapter
import shutil
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

logger = logging.getLogger("fenixd.dashboard.admin_stray_wip")


# ── 主树散件 WIP 提交（evo-add-commit-stray-wip-choice 2.1）──────────────

# signal_type 绑定守卫单源（design D4）：commit_stray_wip 是 admin_actions
# 首个对主树执行 git 写的执行器（现存执行器只动 spec 状态机/配置），而
# resolve_choice 对未注册信号存在「非 spec_scoped 动作全表反查放行」通道
# （adjudication_choices.resolve_choice 解析序 2）——注册为非作用域动作后，
# 任意未注册 signal_type（含姊妹 info 信号 maintree_untracked_stray_stale）
# 都能解析到它。执行器 MUST 校验 signal_type 与本常量全等，其余一律拒绝
# （零 git 写），把 git 写暴露面收口到 maintree_stray_wip_stale。
COMMIT_STRAY_WIP_SIGNAL_TYPE = "maintree_stray_wip_stale"


def parse_stray_wip_manifest(evidence) -> list:
    """从信号记录 evidence 解析「文件清单(N):」段（stray_wip 内嵌 prose）。

    stray_wip._write_alert 把清单以 ``文件清单(N): a, b;`` 形态内嵌进 evidence
    文本（无结构化字段），本函数按段解析：返回清单内相对路径列表（保序
    去重）；无清单段 / 清单为「无」→ 空列表。只做段级文本解析，不做路径
    合法性裁决（合法性由调用方以「清单 ∩ 当刻 git status」求交保证）。

    分号截断缓解（code-review item 2dc676288186）：清单段以 ``;`` 收尾且
    文件名无转义，``[^;]+`` 在文件名自带的分号处截断、其后条目静默丢失
    （逗号拆散是碎片仍可探测，分号截断是丢尾）。声明计数 N 与实际解析
    条目数不符时 logger.warning 留痕，供人工按 evidence 原文核对——根治
    须写读两侧成对改结构化清单字段（stray_wip.py 在修复清单外）。
    """
    m = re.search(r"文件清单\((\d+)\):\s*([^;]+)", str(evidence or ""))
    if not m:
        return []
    declared = int(m.group(1))
    raw = m.group(2).strip()
    if not raw or raw == "无":
        return []
    # 写侧截断注记剥离（code-review item 25c02e6d1261，与
    # stray_wip._evidence_file_manifest 成对单源）：清单超 50 条时尾部附
    # 「等 N 项」（N＝声明总数），不剥离会被当作末位路径拼进清单、令执行器
    # 对着不存在的路径求交落空。截断态下「声明 N 条、实解析 50 条」属预期
    # 差异，豁免下方分号截断告警。
    truncated = False
    tail = re.search(r"\s等\d+项$", raw)
    if tail:
        truncated = True
        raw = raw[: tail.start()].rstrip()
    out: list = []
    for item in raw.split(","):
        p = item.strip()
        if p and p not in out:
            out.append(p)
    if declared and not truncated and len(out) != declared:
        logger.warning(
            "stray_wip 清单疑似分号截断：声明 %d 条、实解析 %d 条"
            "（文件名含分号会在该处截断丢尾），请按记录 evidence 原文人工核对",
            declared, len(out),
        )
    return out


def _stray_manifest_comma_fragments(candidates, probe) -> list:
    """检测清单疑似因文件名含逗号被按逗号切散的碎片路径（item 86cda9326ae7）。

    写侧 stray_wip._evidence_file_manifest 以 ``', '.join(files)`` 生成清单段
    且无转义，本模块 parse_stray_wip_manifest 按逗号切分——文件名本身含逗号
    时被拆成不存在的碎片路径，各执行器与当刻 status/磁盘求交全部落空，该
    散件永远无法经裁决动作处置。根治须写读两侧成对改（NUL 分隔或结构化
    清单字段），stray_wip.py 在修复清单外；本模块单侧缓解：把相邻候选按
    ``,`` 与 ``, ``（写侧 join 的两种分隔形态）重新拼合，probe（当刻 status
    路径集成员判定或磁盘存在判定）命中即视为疑似拆散碎片返回，供调用方在
    求交失败的 error/steps 附提示。只提示不改执行集合——重新拼合是对含糊
    文本的猜测性再分割（无法区分 'a,b.py'+'c' 与 'a'+'b,c.py'），不据此
    放行 git 写/文件触碰。连续拼合窗口限 6 段（覆盖单文件名至多 5 个逗号），
    防全量两两拼合的平方级膨胀。
    """
    frags: list = []
    n = len(candidates)
    for i in range(n):
        acc_cs = str(candidates[i])
        acc_cs_sp = acc_cs
        for j in range(i + 1, min(i + 6, n)):
            acc_cs = f"{acc_cs},{candidates[j]}"
            acc_cs_sp = f"{acc_cs_sp}, {candidates[j]}"
            for cand in (acc_cs, acc_cs_sp):
                if cand not in frags and probe(cand):
                    frags.append(cand)
    return frags


def _comma_frag_error_note(comma_frags) -> str:
    """碎片提示的 error 追加段（各执行器交集落空拒绝分支单源）。

    与 _stray_manifest_comma_fragments 检测配套的展示文案（检测见 item
    86cda9326ae7）：原文案在 commit（两个拒绝分支）/untrack/archive/delete
    四执行器逐字重复五份，措辞演进须同步改五处、易单侧漂移，收敛本单源
    （code-review item 8430eb210663，先例同 _resolve_stray_paths_candidates
    的三点拒绝文案收敛）。首字符 ``；`` 由本函数携带，调用方 ``err +=``
    原样拼接；文案与收敛前逐字等价，消费面（tests 断言/客户端展示）不变。
    """
    return (f"；另检测到清单段疑因文件名含逗号被切散出 "
            f"{len(comma_frags)} 个碎片路径"
            f"（{', '.join(comma_frags)}），本动作无法处置"
            "（清单段按逗号切分、写侧无转义的格式限制）")


def _comma_frag_steps_note(comma_frags) -> str:
    """碎片提示的 steps 披露行（成功结果附披露单源）。

    _comma_frag_error_note 的 steps 变体（首字符无 ``；``，尾段表述为
    「未纳入本动作」），原文案在四执行器逐字重复四份（code-review item
    8430eb210663），调用方 ``steps.append(...)`` 原样入列、文案逐字不变。
    """
    return (f"检测到清单段疑因文件名含逗号被切散出 {len(comma_frags)} 个碎片"
            f"路径（{', '.join(comma_frags)}），未纳入本动作（清单段按逗号"
            "切分、写侧无转义的格式限制）")


def _git_out(project_root, *args: str) -> str:
    """在 project_root 跑 git 命令，返回 stdout；非零退出抛 RuntimeError。

    固化解码口径 + 超时（code-review item f4c753f87e84）：text=True 缺省按
    随 locale 的默认编码解码，消费面含 ``status --porcelain -z`` /
    ``ls-files -z``（-z 对非 ASCII 路径原样输出字节），非 UTF-8 locale 下
    抛 UnicodeDecodeError——pipeline._fix_diff_files 同形态实测事故，修法
    对齐其 code-review item de067b5e1d70（encoding="utf-8"+errors="replace"）；
    无 timeout 时索引锁被占/hook 挂起会无限阻塞调用线程（alert-resolve/
    admin 处置端点所在线程），取 30s（与 _path_already_ignored 同口径），
    超时抛 RuntimeError 由各调用方既有 except 分支兜底。
    """
    try:
        r = subprocess.run(
            ["git", "-C", str(project_root), *args],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30,
        )
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(f"git 命令超时（30s）: {' '.join(args[:2])}") from e
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[:300])
    return r.stdout


# git commit 摘要行短哈希提取（code-review item eb7d53869643）：摘要行形如
# ``[<branch> <short-hash>] <subject>``（detached HEAD 时 branch 段为
# ``detached HEAD``）。refname 禁含空格与 ``[`` 但 ``]`` 合法，故不按首个
# ``]`` 切分、非贪婪跳过 branch 段后抓收口 ``]`` 前的空白分隔十六进制段。
_COMMIT_SUMMARY_HASH_RE = re.compile(r"\[.*?\s([0-9a-fA-F]{7,40})\]")


def _resolve_commit_output_hash(project_root, commit_stdout: str) -> str:
    """从 ``git commit`` stdout 摘要行解析本动作提交并解出全哈希。

    归属锚点取 commit 自身输出而非 commit 后 rev-parse HEAD（code-review
    item eb7d53869643）：短哈希经 ``rev-parse --verify <short>^{commit}``
    按对象名直接定位、与 HEAD 时点无关——并发提交落在 commit→回读毫秒
    窗口且触碰同一路径时，旧 HEAD 锚点捕获的哈希会与 pathspec 交叉校验
    一致错指并发提交、静默错记归属（校验只防住了并发提交在 rev-parse
    之后落位的单侧窗口），本锚点不受该窗口影响。摘要行缺失/短哈希不可
    解析返回空串；短哈希对象名歧义由 git 非零退出抛 RuntimeError，均由
    调用方降级兜底。
    """
    for line in commit_stdout.splitlines():
        m = _COMMIT_SUMMARY_HASH_RE.match(line.strip())
        if m:
            return _git_out(
                project_root, "rev-parse", "--verify",
                f"{m.group(1)}^{{commit}}",
            ).strip()
    return ""


def _git_status_paths(project_root) -> set:
    """当刻 ``git status --porcelain -z`` 涉及路径集（-z 免引号；含 rename 双侧）。"""
    tokens = _git_out(project_root, "status", "--porcelain", "-z").split("\0")
    paths: set = set()
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        i += 1
        # porcelain v1 行形态 ``XY <path>``（XY 两状态字符 + 空格）；rename/
        # copy 的 orig path 跟随在独立 NUL 字段（无 XY 前缀），显式消费。
        if len(tok) >= 4 and tok[2] == " ":
            paths.add(tok[3:])
            # R/C 不只出现在索引侧 X 位（worktree 侧 Y 位亦可为 R/C），orig
            # path 字段的跟随规则与列位无关，任一侧命中都须消费——否则该
            # token 落回主循环会被误当作状态行解析出幽灵路径（code-review
            # item 2025f23ba40a）。
            if (tok[0] in ("R", "C") or tok[1] in ("R", "C")) \
                    and i < len(tokens):
                paths.add(tokens[i])
                i += 1
    return paths


def _latest_stray_wip_manifest(project_root, signal_type: str) -> list:
    """store 内最新一条含可解析清单的 signal_type SIGNAL 记录 → 文件清单。

    strays 执行器（commit/untrack）共用的清单单源：read_all 倒序返回，取
    最新可解析记录；无匹配记录 / store 不可读 → 空列表（调用方按「无清单
    不执行 git 写」处置）。
    """
    from core.admin_store import SIGNAL, AdminStore

    try:
        records = AdminStore(Path(project_root), logger=None).read_all()
    except Exception:
        return []
    for rec in records:
        if (rec.get("kind") != SIGNAL
                or rec.get("signal_type") != signal_type):
            continue
        manifest = parse_stray_wip_manifest(rec.get("evidence"))
        if manifest:
            return manifest
    return []


def _resolve_stray_paths_candidates(manifest, paths) -> tuple:
    """显式 paths 白名单校验共用前置（commit/untrack/claim 三执行器单源）。

    paths 仅供程序化调用方显式收窄执行范围（MUST 为清单子集，清单外路径
    拒绝，design D2）；缺省（None）取整个清单。Returns: (candidates, error)
    —— error 非空时调用方按各自结果形态原样返回失败结果（零 git 写、零
    文件触碰），拒绝文案三执行器同源（code-review item 5db655e2f555 收敛
    三点逐字重复的前置段）。
    """
    if paths is None:
        return list(manifest), ""
    requested = [str(p).strip() for p in paths if str(p).strip()]
    outside = [p for p in requested if p not in manifest]
    if outside:
        return [], ("拒绝清单外路径（文件来源 MUST 限信号记录清单，"
                    f"design D2）：{', '.join(outside)}；"
                    f"信号清单({len(manifest)}): {', '.join(manifest)}")
    return requested, ""


def _resolve_tracked_stray_manifest(project_root, signal_type: str,
                                    paths=None, action_name: str = "") -> dict:
    """commit/untrack 执行器共用前置：绑定守卫 → 清单单源 → paths 白名单。

    binding 守卫在任何 git 读/写之前 fail-closed（design D4）；manifest 解析
    只读 AdminStore（零 git 零文件触碰）。untrack 的 UNTRACK_STRAY_WIP_SIGNAL_TYPE
    是 COMMIT 常量的模块级别名（下方定义），单常量守卫覆盖两执行器。
    paths 仅供程序化调用方显式收窄作用面（MUST 为清单子集，清单外拒绝，
    零 git 写）。收敛先例见认领族 _claim_untracked_manifest
    （code-review item 3446acdc01f5：守卫/清单缺失文案双点重复，单源防漂移）。

    Returns: {"manifest": [...], "candidates": [...], "error": str}
    error 非空时调用方原样返回失败结果（零 git 写、零文件触碰）。
    """
    sig = str(signal_type or "").strip()
    if sig != COMMIT_STRAY_WIP_SIGNAL_TYPE:
        return {
            "manifest": [], "candidates": [],
            "error": (f"signal_type '{sig or '缺失'}' 不可执行 {action_name}"
                      f"（仅限 {COMMIT_STRAY_WIP_SIGNAL_TYPE}；git 写暴露面"
                      f"收口到本信号，design D4）"),
        }
    proot = Path(project_root)
    # 清单单源：信号记录 evidence 清单段（拒任意路径）。
    manifest = _latest_stray_wip_manifest(proot, COMMIT_STRAY_WIP_SIGNAL_TYPE)
    if not manifest:
        return {
            "manifest": [], "candidates": [],
            "error": ("未找到含可解析文件清单的 maintree_stray_wip_stale 信号"
                      "记录（清单解析自记录 evidence「文件清单(N):」段），"
                      "不执行 git 写"),
        }
    # 显式 paths 白名单校验：清单外路径拒绝（零 git 写）——三执行器共用
    # 前置助手单源（code-review item 5db655e2f555，拒绝文案同源）。
    candidates, paths_error = _resolve_stray_paths_candidates(manifest, paths)
    if paths_error:
        return {"manifest": [], "candidates": [], "error": paths_error}
    return {"manifest": manifest, "candidates": candidates, "error": ""}


def _exec_commit_stray_wip(project_root, note: str = "", signal_type: str = "",
                           paths=None) -> dict:
    """commit_stray_wip：提交主树信号清单内的散件 WIP（全局信号专用）。

    约束（design D2/D4）：
    - signal_type 绑定守卫：仅 maintree_stray_wip_stale 可触达（其余信号类型
      ——含未注册信号与姊妹信号 maintree_untracked_stray_stale——一律拒绝，
      零 git 写）；
    - 文件来源 MUST 限信号记录 evidence 的「文件清单(N):」段与当刻
      ``git status --porcelain`` 的交集，拒任意路径；清单中已不在当刻 status
      的文件跳过不报错（同指纹一次性告警，清单会陈旧）；交集内未跟踪条目
      不随本动作提交（pathspec 提交对未跟踪文件必 fatal），提示走
      untrack_stray_wip；交集为空返回明确 error、不产生空提交；
    - 非 destructive（提交可回溯），无需确认门；成功结果附提交 hash。
      提交已落库而哈希回读失败（如超时）不回滚也不报失败，commit_hash 为
      空串并在 steps 说明（同 _exec_untrack_stray_wip 口径）。

    paths 仅供程序化调用方显式收窄提交范围（MUST 为清单子集，清单外路径
    拒绝，零 git 写）；缺省从 store 内最新一条含可解析清单的
    maintree_stray_wip_stale SIGNAL 记录解析（同指纹一次性告警语义下在途
    记录至多一条；execute_adjudication_choice 契约不携带告警 id，故按记录
    自取）。提交经 pathspec 形态（``git commit -- <paths>``）：只落清单内
    路径的工作区内容，不裹挟索引中其它暂存改动。
    """
    # D4 绑定守卫 + 清单单源 + paths 白名单校验：与 untrack 执行器共用
    # 前置助手单源（code-review item 3446acdc01f5，守卫/清单缺失文案同源）。
    pre = _resolve_tracked_stray_manifest(
        project_root, signal_type, paths, action_name="commit_stray_wip")
    if pre["error"]:
        return {"ok": False, "steps": [], "error": pre["error"]}
    manifest = pre["manifest"]
    candidates = pre["candidates"]

    proot = Path(project_root)

    # 与当刻 git status 求交：清单中已不在当刻 status 的文件跳过不报错。
    try:
        dirty = _git_status_paths(proot)
    except (OSError, RuntimeError) as e:
        # 不外泄裸异常文本（code-review item e584a2ede367）：_git_out 的
        # RuntimeError 消息含最多 300 字符 git stderr 原文，可能携带仓库内部
        # 路径，细节经服务端日志留痕，客户端收固定文案。
        logger.warning(
            "commit_stray_wip 读取 git status 失败: %s: %s",
            type(e).__name__, e,
        )
        return {"ok": False, "steps": [],
                "error": "读取 git status 失败（详见服务端日志）"}
    to_commit = [p for p in candidates if p in dirty]
    skipped = [p for p in candidates if p not in dirty]
    # 含逗号文件名拆散检测（item 86cda9326ae7，见 helper docstring）：碎片
    # 落空时在拒绝 error/steps 附提示，不据此改写执行集合。
    comma_frags = (
        _stray_manifest_comma_fragments(candidates, dirty.__contains__)
        if skipped else []
    )
    if not to_commit:
        err = ("信号清单内文件已全部不在当刻工作区改动中（同指纹一次性"
               "告警，清单陈旧），不产生空提交；"
               f"清单({len(manifest)}): {', '.join(manifest)}")
        if comma_frags:
            err += _comma_frag_error_note(comma_frags)
        return {"ok": False, "steps": [], "error": err}

    # 未跟踪分流（code-review item 48fc7cf0837c）：porcelain 交集自然混入
    # 未跟踪（??）条目，而 ``git commit -- <path>`` 对未跟踪文件报 fatal
    # 「pathspec did not match any file(s) known to git」，任一未跟踪项即
    # 整批提交放弃。tracked/未跟踪两态分流：只提交 tracked 子集；未跟踪
    # 散件按分工走 untrack_stray_wip（出库+ignore 根治，对已脱离索引条目
    # 幂等跳过），此处提示不报错。
    try:
        indexed = {p for p in _git_out(proot, "ls-files", "-z").split("\0") if p}
    except (OSError, RuntimeError) as e:
        # 不外泄裸异常文本（code-review item e584a2ede367）：同上，git stderr
        # 原文经服务端日志留痕，客户端收固定文案。
        logger.warning(
            "commit_stray_wip 读取 git 索引失败: %s: %s",
            type(e).__name__, e,
        )
        return {"ok": False, "steps": [],
                "error": "读取 git 索引失败（详见服务端日志）"}
    untracked = [p for p in to_commit if p not in indexed]
    to_commit = [p for p in to_commit if p in indexed]
    if not to_commit:
        # comma_frags 诊断提示与同函数「清单陈旧」分支及 untrack 执行器
        # 口径对齐（碎片不在索引内被判 untracked 是本分支常见成因）。
        err = ("信号清单∩当刻改动内文件均未被 git 跟踪（未跟踪散件按"
               "分工应走 untrack_stray_wip），不产生提交；"
               f"清单({len(manifest)}): {', '.join(manifest)}")
        if comma_frags:
            err += _comma_frag_error_note(comma_frags)
        return {"ok": False, "steps": [], "error": err}

    try:
        msg = (f"[fenix] admin: 提交主树散件 WIP"
               f"（{COMMIT_STRAY_WIP_SIGNAL_TYPE} 信号清单内 "
               f"{len(to_commit)} 文件）")
        if note:
            msg += f"\n\n裁决依据：{note}"
        # pathspec 字面化（code-review item 3e562aaf7483）：git 命令行
        # pathspec 缺省按 glob 通配解析，清单路径含 * ? [ ] 等元字符时除
        # 目标文件外还会把同 glob 匹配的其它文件一并提交入库，违背 design
        # D2「只落清单内路径、不裹挟」承诺（本执行器无 untrack 的提交集合
        # 复核防线兜底）；:(literal) magic 禁用 glob 解析、按字面匹配。
        commit_out = _git_out(
            proot, "commit", "-m", msg, "--",
            *(f":(literal){p}" for p in to_commit),
        )
    except (OSError, RuntimeError) as e:
        # 不外泄裸异常文本（code-review item e584a2ede367）：同上，git stderr
        # 原文经服务端日志留痕，客户端收固定文案。
        logger.warning(
            "commit_stray_wip git 提交失败: %s: %s", type(e).__name__, e,
        )
        return {"ok": False, "steps": [],
                "error": "git 提交失败（详见服务端日志）"}

    # 本动作提交哈希捕获（code-review item 2654167f337f，形态同
    # untrack_stray_wip 复核锚定 0d4a75feb221）：归属锚点取 commit 自身
    # stdout 摘要行内嵌短哈希（item eb7d53869643）——按对象名直接解全
    # 哈希、不依赖「commit 后 HEAD 恰为本动作提交」时点假设；旧
    # rev-parse HEAD 锚点在并发提交落入 commit→rev-parse 毫秒窗口且触碰
    # 同一路径时，捕获哈希与 pathspec 交叉校验会一致错指并发提交、静默
    # 错记归属（校验只防住并发提交在 rev-parse 之后落位的单侧窗口）。
    # 既有 pathspec 锚定回读（7fe327348b37）保留为交叉校验。捕获失败不
    # 回滚（a107cdc890b0 同口径：提交已落库），摘要行解析失败降级
    # rev-parse HEAD（旧时点假设仅存于此降级路径），再由 pathspec 回读
    # 兜底。
    my_commit_hash = ""
    try:
        my_commit_hash = _resolve_commit_output_hash(proot, commit_out)
    except (OSError, RuntimeError) as e:
        # 不外泄裸异常文本（code-review item e584a2ede367 同口径）。
        logger.warning(
            "commit_stray_wip 提交哈希捕获失败: %s: %s",
            type(e).__name__, e,
        )
    if not my_commit_hash:
        # 降级锚点（item eb7d53869643 前口径）：仅摘要行缺失/短哈希歧义
        # 等解析失败时走旧 rev-parse HEAD，毫秒窗口错记风险仅存于此分支。
        try:
            my_commit_hash = _git_out(proot, "rev-parse", "HEAD").strip()
        except (OSError, RuntimeError) as e:
            logger.warning(
                "commit_stray_wip 提交哈希捕获失败: %s: %s",
                type(e).__name__, e,
            )

    # pathspec 回读交叉校验（code-review item 7fe327348b37 / 2654167f337f）。
    # 回读 MUST 与上方 commit 分离（code-review item a107cdc890b0，同
    # dd2262c17587 在 _exec_untrack_stray_wip / _append_gitignore_and_commit
    # 已修的同形轻症）：此处失败时提交已落库，若仍并入 commit 的 try 走
    # 失败分支，调用方会据「git 提交失败」重试而产出重复提交，审计结果与
    # 盘面不一致。回读失败仅 WARNING 留痕，commit_hash 置空并在 steps 说明。
    pathspec_hash = ""
    try:
        # :(literal) 与上方 commit 的 pathspec 字面化同口径（code-review
        # item b136b88cdfce，3e562aaf7483 同型回读面）：清单路径含 glob
        # 元字符时缺省按通配解析会读回清单外路径的提交哈希。
        pathspec_hash = _git_out(
            proot, "log", "-1", "--format=%H", "--",
            *(f":(literal){p}" for p in to_commit),
        ).strip()
    except (OSError, RuntimeError) as e:
        # 不外泄裸异常文本（code-review item e584a2ede367 同口径）。
        logger.warning(
            "commit_stray_wip 提交已落库但哈希回读失败: %s: %s",
            type(e).__name__, e,
        )
    if my_commit_hash and pathspec_hash and pathspec_hash != my_commit_hash:
        # 校验不一致＝并发提交已触碰同一路径、pathspec 回读失真：审计
        # 归属以捕获哈希为准，仅 WARNING 留痕（哈希缺失不回滚口径不变）。
        logger.warning(
            "commit_stray_wip pathspec 哈希回读与捕获哈希不一致（并发提交"
            "已触碰同一路径，以捕获哈希为准）: %s -> %s",
            my_commit_hash, pathspec_hash,
        )
    commit_hash = my_commit_hash or pathspec_hash
    steps = [
        f"提交主树散件 WIP {len(to_commit)} 个文件（信号清单∩当刻改动）："
        f"{', '.join(to_commit)}",
    ]
    if commit_hash:
        steps.append(f"提交 hash: {commit_hash}")
    else:
        steps.append("提交已落库但哈希回读失败（commit hash 缺失，详见服务端日志）")
    if skipped:
        steps.append(
            f"清单内已不在当刻改动、跳过 {len(skipped)} 个：{', '.join(skipped)}"
        )
    if comma_frags:
        steps.append(_comma_frag_steps_note(comma_frags))
    if untracked:
        steps.append(
            f"清单内未跟踪散件 {len(untracked)} 个不随本动作提交"
            f"（pathspec 提交仅限 tracked；走 untrack_stray_wip 根治）："
            f"{', '.join(untracked)}"
        )
    if note:
        steps.append(f"裁决依据：{note}")
    return {
        "ok": True, "steps": steps, "error": None,
        "commit_hash": commit_hash,
        "committed_files": to_commit,
    }


# ── 主树复发型散件根治 untrack（evo-recurring-stray-remediation 1.2）──────

# signal_type 绑定守卫单源：与 commit_stray_wip 同一信号（design D4 同款
# 收口逻辑——resolve_choice 非作用域全表反查通道对本动作同样可达，执行器
# MUST 校验 signal_type 后才落 git 写）。
UNTRACK_STRAY_WIP_SIGNAL_TYPE = COMMIT_STRAY_WIP_SIGNAL_TYPE


def _path_already_ignored(proot, path: str) -> bool:
    """path 是否已被既有 ignore 规则覆盖（check-ignore --no-index 口径）。

    tracked 文件的普通 check-ignore 恒为非忽略（误报，stash_guard 同款教训），
    ``--no-index`` 只按 ignore 规则判定。git 不可用/超时按「未忽略」处理
    （保守追加，去重由字面行比对兜底）。

    解码口径与 _git_out 同款固化（code-review item d1081ee9fee8）：
    ``encoding="utf-8" + errors="replace"``（裸 text=True 缺省按 locale 解码，
    非 UTF-8 locale 下非 ASCII 字节流会抛 UnicodeDecodeError）；解码异常
    仍按「未忽略」保守处理。

    ``path`` 是**字面路径名**（check-ignore 对待测路径不按模式解析），
    故不做 gitignore 语法转义——转义只作用于写入 .gitignore 的规则行与
    字面行去重（_gitignore_escape_entry，code-review item f0d504af6cac）。
    """
    try:
        r = subprocess.run(
            ["git", "-C", str(proot), "check-ignore", "--no-index", "-q", "--", path],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30,
        )
    except (subprocess.TimeoutExpired, OSError, ValueError):
        # ValueError 兜 UnicodeDecodeError（code-review item d1081ee9fee8，
        # 解码口径对齐 _git_out 既有固化 f4c753f87e84；显式 encoding 后理论
        # 不可达，留作纵深防御），按「未忽略」保守追加语义处理。
        return False
    return r.returncode == 0


def _atomic_write_bytes(path, data: bytes) -> None:
    """mkstemp 唯一临时文件 + fsync + os.replace 原子**字节**写。

    fs_utils.atomic_write_text 的字节形态（item 41c87143c57e）：.gitignore
    追加/还原路径须保留既有非 UTF-8 字节，不能经文本解码往返，而
    atomic_write_text 只收 str——本助手沿用同一原子纪律（唯一临时名防并发
    截断 + fsync + replace），供 .gitignore 字节级写回专用。

    权限位保留与父目录 fsync（code-review item af658e96d7aa，对齐
    fs_utils.atomic_write_text 同款附属纪律）：mkstemp 恒以 0600 建临时
    文件，直接 replace 会把目标文件权限重置为 0600——.gitignore 等经追加/
    还原回写后其他用户/工具不可读（多用户检出下忽略规则对协作面失效）。
    替换既有文件时继承其 mode；新文件放宽到 0644。rename 后尽力而为
    fsync 父目录（目录项持久化，掉电不回退）。chmod 与目录 fsync 失败均
    不阻断写回主流程（权限/持久性是尽力而为的附属属性）。
    """
    path = Path(path)
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    tmp_fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(parent))
    tmp_path = Path(tmp_name)
    try:
        # fdopen 失败路径显式接管（对齐 admin_actions._atomic_write_request
        # 先例 cbb57806fbfd，item 2653e0aef8d6）：with 的 close 只在 fdopen
        # 成功后才生效，fdopen 自身抛错时裸 fd 无人关闭、下方 except 分支只
        # 清临时文件不关 fd——f 为 None 时兜底 os.close 接管（吞 OSError）。
        f = None
        try:
            f = os.fdopen(tmp_fd, "wb")
            f.write(data)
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
        try:
            # 单次 os.stat，以 FileNotFoundError 区分「不存在→0644」与
            # 「其他 OSError→跳过 chmod」（fs_utils.atomic_write_text 的
            # item 7b94b65d0f0c 同款：exists+stat 双探测在两步间目标被
            # 并发删除时会连带跳过 chmod）。
            try:
                mode = os.stat(path).st_mode & 0o777
            except FileNotFoundError:
                mode = 0o644
            os.chmod(tmp_path, mode)
        except OSError:
            pass
        os.replace(tmp_path, path)
        # 尽力而为 fsync 父目录（rename 的目录项变更须刷父目录才有掉电
        # 持久化保证，item f19b8ef57ce6 同口径）；目录 fsync 个别文件系统
        # 不支持，失败不阻断主流程。
        try:
            dir_fd = os.open(str(parent), os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _gitignore_escape_entry(entry: str) -> str:
    """把清单路径转义成 gitignore 字面匹配语义的规则行（item f0d504af6cac）。

    追加规则的目标是对清单路径**字面**忽略，但 gitignore 语法里首字符
    ``#`` 是注释、首字符 ``!`` 是反向排除、``* ? [ ]`` 是通配元字符、
    ``\\`` 是转义前缀、行尾空格被裁剪——含这些形态的文件名原样写入会
    语义失真，散件实际未被忽略（untrack_stray_wip 根治后文件重新浮现、
    同指纹告警复发）。转义口径：反斜杠与 glob 元字符前置 ``\\``、首字符
    ``#``/``!`` 前置 ``\\``、行尾空格逐个前置 ``\\``；普通文件名转义
    前后不变（零行为漂移）。
    """
    escaped = entry.replace("\\", "\\\\")
    escaped = re.sub(r"([*?\[\]])", r"\\\1", escaped)
    if escaped[:1] in ("#", "!"):
        escaped = "\\" + escaped
    escaped = re.sub(r" +$", lambda m: "\\ " * len(m.group()), escaped)
    return escaped


# 项目级 .gitignore 读-改-写互斥锁（code-review item b30e2e7dbcb7）：
# _atomic_write_bytes 只保证单次写的原子性，不串行化「读快照-追加/还原-
# 整文件 replace」序列——两个并发处置动作（人工裁决与 AdminMonitor 自动
# 执行同时触发 ignore/归档认领）各自基于旧快照落盘，后写者覆盖先写者，
# 先追加的 ignore 行静默丢失（散件未被忽略、同指纹告警复发）。比照
# AdminStore._lock 的 flock 口径为全模块 .gitignore 触碰点收口同一把锁；
# 锁文件落 ``.git/fenix-gitignore.lock``——.git 内容对 git status 恒不可见、
# 任何仓库（含测试临时检出）零新增散件面，落项目根或 .fenix 会在无既有
# 忽略规则的检出里自身成为 untracked 散件。flock 同进程跨 fd 亦互斥
# （AdminStore 同款），daemon 与 Dashboard 独立进程、ThreadingHTTPServer
# 每请求一线程均被串行化。
@contextmanager
def _gitignore_lock(proot):
    """.gitignore 读-改-写/快照还原序列的项目级排他锁（with 作用域持锁）。

    锁文件创建/acquire 失败（.git 缺失或不可写等异常环境）按 OSError 上抛，
    由调用方既有 OSError 兜底收敛为动作失败——锁不可得时放行写回会复活
    本锁要挡的并发丢写面，不静默降级。
    """
    lock_path = Path(proot) / ".git" / "fenix-gitignore.lock"
    # 不主动 mkdir（code-review item 73752e2d42ce）：mkdir(parents=True) 会在
    # .git 缺失（非 git 检出/路径传错）时凭空造出空 .git 目录再落锁文件，
    # 与上述「按 OSError 上抛、不静默降级」契约相悖。open() 自身即给出精确
    # 失败口径：.git 缺失→FileNotFoundError；.git 是文件（worktree gitdir
    # 链接形态，mkdir 路径下本就以 FileExistsError 失败）→NotADirectoryError
    # ——均为 OSError 子类，调用方兜底口径不变；.git 是目录→正常落锁文件。
    lf = open(lock_path, "w")
    try:
        flock_exclusive(lf)
        try:
            yield
        finally:
            flock_release(lf)
    finally:
        lf.close()


def _append_gitignore_entries(proot, paths, tail_state=None, pre_state=None,
                              rejected_state=None) -> list:
    """把 paths 逐条追加进 .gitignore（去重），返回实际新增条目列表。

    tail_state 为可选出参（code-review item b6dad07d327c）：实际发生写回时
    在持锁段内回填 ``[bool]``——True=前置末行无尾换行、本次追加以 sep 换行
    补了行界。读-改-写整体在持锁段内完成，调用方锁外自读快照会被并发追加
    者插队致形态失真，故由本函数带回；供 _append_gitignore_and_commit 还原
    分支剔除追加行后做字节级复原（剥掉追加侧补的 sep 换行）。

    pre_state 为可选出参（code-review item 52fe525833e6）：实际发生写回时
    在持锁段内回填 ``[bool]``——读快照时刻 .gitignore 是否已存在（同
    tail_state 出参先例）。前置存在性须以持锁时刻为准：调用方锁外自读的
    存在性快照会与并发处置的新建/删除交错失真，还原分支据此区分 unlink
    还原与按行过滤还原。

    rejected_state 为可选出参（code-review item 65f51dda4a21）：因含换行
    被 fail-closed 拒绝写入的条目收集于此（同 tail_state 出参先例），供
    调用方在 appended 为空时区分「既有规则已覆盖或条目已存在」与「含换行
    条目被拒未写入」两种原因——后者散件未被忽略、告警将复发，steps 文案
    不得统称无需追加。

    条目先经 _gitignore_escape_entry 转义成字面匹配规则行再比对/写入
    （code-review item f0d504af6cac），返回与写入的都是转义后的行。
    含换行（``\n``/``\r``）的条目整体拒绝不写入（code-review item
    dbe76ce6e8bf，fail-closed）：gitignore 按行解析规则，内嵌换行条目
    字面落盘会被拆成多条独立规则行、第二行起的首字符 #/! 语义不再受
    首字符转义保护；跳过 + logger.warning 留痕，零字节进入 .gitignore。
    去重双重口径：转义后条目字面行已在 .gitignore → 不重复写（幂等重入
    不增行）；``check-ignore --no-index`` 判定已被既有规则覆盖（如通配
    ``*.log``）→ 追加亦冗余，不写（复核仍传原始路径，见
    _path_already_ignored）。.gitignore 不存在则新建。

    读快照-去重判定-原子写回整体收进项目级排他锁（code-review item
    b30e2e7dbcb7，_gitignore_lock）：锁外并发追加各自基于旧快照整文件
    replace，后写者覆盖先写者、先追加的规则行静默丢失。
    """
    gi = Path(proot) / ".gitignore"
    with _gitignore_lock(proot):
        # 字节级读入（code-review item 41c87143c57e）：.gitignore 可能含历史手工
        # 编辑留下的非 UTF-8 字节，read_text(errors="replace") 再整文件回写会把
        # 坏字节静默改写成 U+FFFD——追加只增行，既有字节须原样保留。去重判定仍
        # 走文本口径（仅读侧比较，不回写）：合法行不受有损解码影响，比对不失真。
        gi_existed = gi.exists()
        raw = gi.read_bytes() if gi_existed else b""
        have_lines = {
            # 比对键只去换行不去空格（code-review item 876fb88ec426）：尾随
            # 空格文件名经 _gitignore_escape_entry 转义成「\ 」后条目以空格
            # 收尾，strip 会剥掉该空格致重入去重失配（重复追加）。splitlines
            # 已去换行，行原样入集。
            ln for ln in raw.decode("utf-8", errors="replace").splitlines()
        }
        appended: list = []
        for p in paths:
            # 含换行条目整体拒绝（code-review item dbe76ce6e8bf，fail-closed）：
            # gitignore 规则按行解析，内嵌 \n/\r 的条目字面写入会被拆成多条
            # 独立规则行，第二行起的首字符 #/! 不再受 _gitignore_escape_entry
            # 首字符转义保护（如 "a\n!.gitignore" 落成把 .gitignore 反向排除
            # 出忽略面的规则行）。跳过不写 + logger.warning 留痕（清单分号
            # 截断同款留痕形态），%r 使换行以 \n 字面进日志不拆行；返回形状
            # 不变（appended 仍只含实际写入行，回滚/还原语义不受影响）。
            if "\n" in p or "\r" in p:
                if rejected_state is not None:
                    rejected_state.append(p)
                logger.warning(
                    "stray_wip 清单条目含换行，拒绝写入 .gitignore: %r", p,
                )
                continue
            # 去重按转义后的字面行（item f0d504af6cac）：.gitignore 实际存的
            # 是转义行，按原始路径比对会漏判（如 # 开头文件名的历史行只是
            # 注释，永远等不到字面匹配）。
            entry = _gitignore_escape_entry(p)
            if entry in have_lines or _path_already_ignored(proot, p):
                continue
            appended.append(entry)
            have_lines.add(entry)
        if appended:
            sep = b"" if (not raw or raw.endswith(b"\n")) else b"\n"
            # 前置尾换行形态带回（code-review item b6dad07d327c）：末行无尾
            # 换行时上面补的 sep 换行在按行过滤还原后仍残留在 kept 末行尾，
            # 还原分支无从自当前内容辨出它（该 \n 与前置末行已无形态差异），
            # 须由持锁段内带回前置形态供字节级复原。
            if tail_state is not None:
                tail_state[:] = [sep == b"\n"]
            # 前置存在性带回（code-review item 52fe525833e6）：还原分支区分
            # unlink 还原与按行过滤还原以此为据——锁外 exists() 会与并发处置
            # 在本动作读取后、持锁写入前的新建/删除交错失真。
            if pre_state is not None:
                pre_state[:] = [gi_existed]
            # 原子写回（code-review item c971a8de0638）：裸 write_bytes 非原子，
            # 进程中断/磁盘满可留下截断的 .gitignore（仓库忽略规则整体丢失面）
            # ——gi_backup 只覆盖 _abort 显式回滚路径，不覆盖写半程中断。改走
            # mkstemp+replace 原子字节写（atomic_write_text 同纪律的字节形态，
            # item 41c87143c57e：既有字节不经解码往返）。
            _atomic_write_bytes(
                gi, raw + sep + ("\n".join(appended) + "\n").encode("utf-8"))
    return appended


def _exec_untrack_stray_wip(project_root, note: str = "", signal_type: str = "",
                            paths=None) -> dict:
    """untrack_stray_wip：主树复发型散件当场根治（git rm --cached + .gitignore）。

    对告警指认文件清单执行出库 + ignore 规则追加 + 独立提交（design D4：
    untrack 与 .gitignore 追加原子成一批独立提交，不与处置中其他改动混合，
    可整体 revert 回滚）。约束：

    - signal_type 绑定守卫（design D4，同 _exec_commit_stray_wip）：仅
      maintree_stray_wip_stale 可触达，其余一律拒绝、零 git 写；
    - 文件来源 MUST 限信号记录 evidence「文件清单(N):」段（拒任意路径）；
      与当刻 git status 与索引求交——已不在 status 的跳过（清单陈旧）；仍在
      status 但已脱离索引的视为已根治过，跳过不报错（幂等重入）；可执行
      集合为空返回明确 error、不产生空提交；
    - 复用 stash_guard staged 子集守卫/回滚骨架：rm 循环 → staged 子集守卫
      （口径与 ``_untrack_index_paths`` 一致，额外放行 .gitignore——根治
      提交的另一半；staged 名单同源反转义）→ 裸 commit；回滚段复用
      ``G6StashGuardMixin._reset_index_paths``（经 _UntrackGuardProbe 最小
      宿主），追加的 .gitignore 一并还原（暂存态 reset + 文件内容恢复），
      任何中止分支不残留半程改动。不打开 stash_guard「check-ignore 全须
      忽略」前置门（design D1）。不能用 ``commit -- <paths>`` 限定：路径已
      被 rm --cached 移出 index，pathspec 解析必 fatal（stash_guard 同款
      教训），故裸 commit + staged 子集守卫；守卫快照与裸 commit 之间的
      并发裹挟窗口（人工 git 操作/自动处置并发暂存）由提交后
      ``show --name-only`` 集合复核兜底（code-review item cf800d2e5f17）：
      越界即 ``reset --soft HEAD^`` 撤销提交并整体还原、如实报错（reset 前
      锚定校验 HEAD 仍为复核时刻哈希，复核→reset 窗口内并发提交已推进 HEAD
      时放弃撤销改报人工核查，code-review item 22360152e787）。

    paths 仅供程序化调用方显式收窄作用面（MUST 为清单子集，清单外拒绝，
    零 git 写）；缺省取 store 内最新一条含可解析清单的 maintree_stray_wip_stale
    SIGNAL 记录（execute_adjudication_choice 契约不携带告警 id，同
    commit 执行器按记录自取）。结果记录 untrack 文件清单（untracked_files）、
    .gitignore 实际新增条目（gitignore_appended）与提交号（commit_hash）。
    提交已落库而哈希回读失败（如超时）不回滚，commit_hash 为空串并在
    steps 说明。
    """
    # D4 绑定守卫 + 清单单源 + paths 白名单校验：与 commit 执行器共用前置
    # 助手单源（code-review item 3446acdc01f5，守卫/清单缺失文案同源；
    # UNTRACK_STRAY_WIP_SIGNAL_TYPE 是 COMMIT 常量别名，守卫语义与文案不变）。
    pre = _resolve_tracked_stray_manifest(
        project_root, signal_type, paths, action_name="untrack_stray_wip")
    if pre["error"]:
        return {"ok": False, "steps": [], "error": pre["error"]}
    manifest = pre["manifest"]
    candidates = pre["candidates"]

    proot = Path(project_root)

    # 与当刻 git status / 索引求交：三态分流。
    try:
        dirty = _git_status_paths(proot)
        indexed = {p for p in _git_out(proot, "ls-files", "-z").split("\0") if p}
    except (OSError, RuntimeError) as e:
        # 不外泄裸异常文本（code-review item e584a2ede367）：_git_out 的
        # RuntimeError 消息含最多 300 字符 git stderr 原文，可能携带仓库内部
        # 路径，细节经服务端日志留痕，客户端收固定文案。
        logger.warning(
            "untrack_stray_wip 读取 git 状态失败: %s: %s",
            type(e).__name__, e,
        )
        return {"ok": False, "steps": [],
                "error": "读取 git 状态失败（详见服务端日志）"}
    to_untrack = [p for p in candidates if p in dirty and p in indexed]
    skipped_stale = [p for p in candidates if p not in dirty]
    already_untracked = [p for p in candidates if p in dirty and p not in indexed]
    # 含逗号文件名拆散检测（item 86cda9326ae7，同 commit 执行器口径）。
    comma_frags = (
        _stray_manifest_comma_fragments(candidates, dirty.__contains__)
        if skipped_stale else []
    )
    if not to_untrack:
        err = ("信号清单内文件均已不在 git 索引（已根治过或已删除），"
               f"无需重复执行 untrack；清单({len(manifest)}): "
               f"{', '.join(manifest)}")
        if comma_frags:
            err += _comma_frag_error_note(comma_frags)
        return {"ok": False, "steps": [], "error": err}

    gi_path = proot / ".gitignore"
    # 快照预置 None（code-review item c6aba6cf1154）：快照读取已纳入下方
    # 主 try，读取失败（OSError）落既有 OSError 分支；还原主路径改持锁
    # 读-过滤-写后（code-review item 52fe525833e6）gi_backup 只作「前置有
    # 文件而还原时刻已被并发整删」的回退还原源，预置只为闭包引用作用域
    # 完备。
    gi_backup = None
    # 还原形态出参（code-review item 52fe525833e6，_append_gitignore_and_commit
    # 的 orig_tail_state 先例）：由 _append_gitignore_entries 在持锁段内回填
    # （锁外自读的前置存在性/尾换行形态会与并发处置交错失真），供 _abort
    # 按行过滤还原做前置形态复原。
    orig_tail_state: list = []
    orig_pre_state: list = []

    # 复用 stash_guard 回滚子函数的最小宿主（code_fix._main_tree_dirty_files
    # 的 ``_Probe(G6StashGuardMixin)`` 先例：完整 WorktreeManager 装配是死重；
    # 函数级 import 规避装载环）。不打开 stash_guard「check-ignore 全须忽略」
    # 前置门（design D1：目标生成物文件本就不被 ignore，独立执行器作用面
    # 限告警指认清单，误伤面最小）。
    from core.worktree_manager.stash_guard import G6StashGuardMixin
    from core.worktree_manager.mergeback import _unquote_git_path

    class _UntrackGuardProbe(G6StashGuardMixin):
        """仅承载 project_root/logger 的守卫探针壳（回滚子函数宿主）。"""

        def __init__(self, pr, base_logger):
            self.project_root = Path(pr)
            # stash_guard ``(tag, msg)`` 双参口径适配单源（原内联
            # _StashGuardTagLogger 已收敛至 _logutil.TagLoggerAdapter，
            # code-review item fa5e403e58d1）。
            self.logger = TagLoggerAdapter(base_logger)

    probe = _UntrackGuardProbe(proot, logger)
    processed: list = []   # 已成功 rm --cached 的路径（中止按此回滚索引态）
    appended: list = []    # 已写入 .gitignore 的条目（中止一并还原）
    # 含换行被拒未写入条目（code-review item 65f51dda4a21）：供 steps 在
    # appended 为空时区分「既有规则已覆盖」与「含换行条目被拒」两种原因。
    newline_rejected: list = []

    def _abort(reason: str) -> dict:
        rollback = list(processed)
        if appended:
            rollback.append(".gitignore")
        # 回滚段复用 stash_guard 骨架（_reset_index_paths：只重置索引不动
        # 工作区；尽力而为，失败仅记 warning 不掩盖原始原因）。
        probe._reset_index_paths(rollback)
        restore_note = ""
        if appended:
            try:
                # 还原不回写锁外旧快照（code-review item 52fe525833e6）：读-
                # 过滤-写整体收项目级排他锁内（code-review item b30e2e7dbcb7，
                # _gitignore_lock），持锁读当前字节、按 appended 行精确剔除后
                # 回写（对齐 _append_gitignore_and_commit 还原分支口径）——
                # 整文件快照回写（含持锁时刻快照）会把并发处置在本动作追加
                # 前后落盘的规则行一并抹掉，正是本锁要挡的并发丢写面。此处
                # 调用时刻无他锁在持（_append_gitignore_entries 已在其锁内
                # 完成写并释放），无嵌套死锁面。
                appended_lines = {e.encode("utf-8") for e in appended}
                with _gitignore_lock(proot):
                    existed_now = gi_path.exists()
                    kept = [
                        ln for ln in (
                            gi_path.read_bytes() if existed_now else b""
                        ).splitlines(keepends=True)
                        # 比对键只去换行不去空格（code-review item 876fb88ec426）：
                        # 尾随空格条目转义后以空格收尾，strip 会剥掉该空格致
                        # 刚写入的规则行匹配不上而被保留（还原漏滤）。
                        if ln.rstrip(b"\r\n") not in appended_lines
                    ]
                    if not (orig_pre_state and orig_pre_state[0]):
                        # 前置本无 .gitignore（本动作新建，code-review item
                        # e4455cf5f180 同口径）：剔除后无剩余规则行才 unlink
                        # 删除还原，不留空文件；并发处置在本动作新建文件上
                        # 的追加行保留。
                        if kept:
                            _atomic_write_bytes(gi_path, b"".join(kept))
                        else:
                            gi_path.unlink(missing_ok=True)
                    elif not existed_now:
                        # 前置有文件而还原时刻已被非锁定写者整删：此刻无当前
                        # 内容可保全，回退整文件备份还原（旧口径），不重建空
                        # 文件丢失前置规则。
                        if gi_backup is not None:
                            _atomic_write_bytes(gi_path, gi_backup)
                    else:
                        # 剥掉追加侧补的 sep 换行（code-review item b6dad07d327c，
                        # 同 _append_gitignore_and_commit 还原分支）：前置末行无
                        # 尾换行时追加曾以 sep 补行界，剔除追加行后残留在 kept
                        # 末行尾，按持锁段带回的前置形态剥掉这一个换行。
                        if (kept and orig_tail_state and orig_tail_state[0]
                                and kept[-1].endswith(b"\n")):
                            kept[-1] = kept[-1][:-1]
                        # 原子字节写回（code-review item 41c87143c57e，原子纪律
                        # 沿用 item 55aaffc3e33b，与 _append_gitignore_entries
                        # 同口径）：还原不经 decode/re-encode 往返——.gitignore
                        # 含非 UTF-8 字节时 errors="replace" 会把坏字节改写成
                        # U+FFFD；裸 write_bytes 非原子，还原时刻恰逢进程被杀/
                        # 磁盘满会留下截断的 .gitignore（仓库忽略规则整体丢失面）。
                        _atomic_write_bytes(gi_path, b"".join(kept))
            except OSError as e:
                # 还原失败不吞中止原因（code-review item c88d597d898e，比照
                # _append_gitignore_and_commit 还原分支同口径）：磁盘满/权限
                # 问题抛 OSError 会被 execute_adjudication_choice 的宽 except
                # 吃成泛化「动作执行异常」，且索引已重置而 .gitignore 未还原
                # ——细节日志留痕，steps 保留还原失败线索，error 仍携带原始
                # 中止 reason。
                logger.warning(
                    "untrack_stray_wip 中止还原 .gitignore 失败: %s: %s",
                    type(e).__name__, e,
                )
                restore_note = "；.gitignore 还原失败（保留现状）"
        abort_steps: list = []
        if restore_note:
            abort_steps.append(f"untrack 根治中止回滚{restore_note}")
        return {"ok": False, "steps": abort_steps,
                "error": f"untrack 根治中止已回滚（主树状态已还原）: {reason}"}

    try:
        # 快照读取纳入主 try（code-review item c6aba6cf1154）：读失败
        # （OSError）不再直穿 execute_adjudication_choice 的宽 except，由
        # 本 try 既有 OSError 分支给固定文案并日志留痕（此刻零 git 写零
        # 文件触碰，_abort 回滚集为空）。
        gi_backup = gi_path.read_bytes() if gi_path.exists() else None
        for path in to_untrack:
            # :(literal) 同款字面化（code-review item 3e562aaf7483，同型暴露
            # 面，只堵不扩）：下方 staged 子集守卫与提交集合复核虽可拦截
            # glob 裹挟，但越界即触发整轮回滚，字面化直接消除事故面。
            _git_out(proot, "rm", "-f", "--cached", "--", f":(literal){path}")
            processed.append(path)
        appended = _append_gitignore_entries(
            proot, to_untrack, orig_tail_state, pre_state=orig_pre_state,
            rejected_state=newline_rejected)
        if appended:
            _git_out(proot, "add", "--", ".gitignore")
        # staged 子集守卫（stash_guard._untrack_index_paths 同口径）：裸
        # commit 会把索引里其它 staged 条目连带入库，校验暂存集 ⊆ 本次
        # untrack 路径 ∪ {.gitignore}，越界先回滚再放弃。名单反转义：diff
        # --cached 对非 ASCII 路径默认输出 C-quoted 转义形。
        staged_out = _git_out(proot, "diff", "--cached", "--name-only", "HEAD")
        staged_set = {_unquote_git_path(ln) for ln in staged_out.splitlines()}
        allowed = set(to_untrack) | ({".gitignore"} if appended else set())
        if not staged_set <= allowed:
            return _abort(
                "索引存在本次作用面之外的暂存条目: "
                f"{sorted(staged_set - allowed)}"
            )
        msg = (f"[fenix] admin: 根治主树复发型散件"
               f"（untrack_stray_wip 出库 {len(to_untrack)} 文件）")
        if note:
            msg += f"\n\n裁决依据：{note}"
        # stdout 留存供下方本动作提交哈希锚点解析（code-review item
        # 377c9b05c77e，与 _exec_commit_stray_wip 同口径）。
        commit_out = _git_out(proot, "commit", "-m", msg)
        # 提交集合复核（code-review item cf800d2e5f17）：上方 staged 子集
        # 守卫取的是 diff --cached 时刻快照，其后到裸 commit 之间的窗口内
        # 被并发暂存的条目（人工 git 操作或 AdminMonitor 自动处置并发执行）
        # 不参与校验，会被裸 commit 一并裹挟入库——恰是守卫要防的「索引被
        # 裹挟」事故面。提交落地后读回实际提交集合复核，发现越界条目即
        # ``git reset --soft HEAD^`` 撤销提交（索引回到提交前暂存态，外来
        # 暂存保留），再走 _abort 整体还原并如实报错。
        try:
            # 本动作提交哈希锚点（code-review item 0d4a75feb221）：既有撤销
            # 前锚定校验（22360152e787）比较的两枚哈希均在提交之后读取，并发
            # 提交若插在 commit 与复核读取之间，两次读取会一致指向并发提交：
            # hijacked 判定对象错位、锚定校验恒通过、reset --soft HEAD^ 恰
            # 摘除他人提交。锚点取 commit 自身 stdout 摘要行内嵌短哈希按对象
            # 名解全哈希、与 HEAD 时点无关（code-review item 377c9b05c77e，
            # 对齐 _exec_commit_stray_wip / eb7d53869643 口径）；仅摘要行
            # 缺失/解析失败降级回落 rev-parse HEAD（旧时点假设仅存于此降级
            # 路径），复核读取失败仍并入本 try 既有「跳过复核」fail-open
            # 分支（提交已落库不动历史，最保守）。
            my_commit_hash = ""
            try:
                my_commit_hash = _resolve_commit_output_hash(proot, commit_out)
            except (OSError, RuntimeError) as e:
                # 不外泄裸异常文本（item e584a2ede367 同口径）。
                logger.warning(
                    "untrack_stray_wip 提交哈希捕获失败: %s: %s",
                    type(e).__name__, e,
                )
            if not my_commit_hash:
                my_commit_hash = _git_out(proot, "rev-parse", "HEAD").strip()
            committed_out = _git_out(
                proot, "show", "--name-only", "--format=", "HEAD")
            committed = {
                _unquote_git_path(ln)
                for ln in committed_out.splitlines() if ln.strip()
            }
            hijacked = sorted(committed - allowed)
            # 锚定哈希（code-review item 22360152e787）：与集合复核同窗口读回
            # HEAD hash，供 reset 前比对。读失败并入下方既有「跳过复核」分支
            # （提交已落库、fail-open 不动历史，最保守）。
            review_head_hash = _git_out(proot, "rev-parse", "HEAD").strip()
        except (OSError, RuntimeError) as e:
            # 复核读取失败时提交已落库，MUST NOT 走 _abort（dd2262c17587
            # 同款边界：回滚范围以「提交是否已落库」为界）——比照哈希回读
            # 失败先例仅 WARNING 留痕、跳过复核按成功收尾，steps 说明。
            # 不外泄裸异常文本（item e584a2ede367 同口径）。
            logger.warning(
                "untrack_stray_wip 提交集合复核读取失败（跳过复核）: %s: %s",
                type(e).__name__, e,
            )
            hijacked = None
        if hijacked is not None and review_head_hash != my_commit_hash:
            # 复核锚定校验（code-review item 0d4a75feb221）：review_head_hash
            # 不等于本动作提交哈希 ⇒ show/rev-parse 复核读取的已是并发提交
            # （HEAD 在 commit 与复核读取之间被推进），本动作提交内容未被
            # 复核、撤销 HEAD^ 也只会摘除他人提交——不信任复核结果、不动
            # 历史，如实上报人工核查。
            logger.warning(
                "untrack_stray_wip 复核锚定不匹配（HEAD 已被并发提交推进，"
                "复核对象错位，放弃撤销）: %s (本动作) -> %s",
                my_commit_hash, review_head_hash,
            )
            return {"ok": False, "steps": [],
                    "error": ("提交集合复核锚定不匹配：复核读取时 HEAD 已被"
                              "并发提交推进（本动作提交内容未被复核，撤销会"
                              "摘除他人提交），不动历史、需人工核查")}
        if hijacked:
            # reset 前锚定校验（code-review item 22360152e787）：show 复核与
            # reset 之间若并发写者落了新提交，HEAD 已指向并发提交、HEAD^ 恰
            # 是本动作提交——裸 reset --soft HEAD^ 会把并发提交从历史摘除
            # （提交对象孤儿化需 reflog 找回）。rev-parse HEAD 仍等于复核
            # 时刻哈希才执行撤销；不匹配改报人工核查、不动历史。（成立前提
            # 「复核时刻 HEAD==本动作提交」已由上方与本动作提交哈希的锚定
            # 校验 0d4a75feb221 背书。）
            try:
                current_head_hash = _git_out(
                    proot, "rev-parse", "HEAD").strip()
            except (OSError, RuntimeError) as e:
                # 锚定校验读取失败不撤销：此刻无法排除 HEAD 已被并发提交
                # 推进，撤销风险不可界定——比照撤销失败分支如实上报人工
                # 核查。不外泄裸异常文本（item e584a2ede367 同口径）。
                logger.warning(
                    "untrack_stray_wip 撤销前锚定校验读取失败: %s: %s",
                    type(e).__name__, e,
                )
                return {"ok": False, "steps": [],
                        "error": ("提交集合复核发现作用面之外的裹挟条目且撤销"
                                  "前锚定校验读取失败（提交已落库，需人工"
                                  f"核查）: {hijacked}")}
            if current_head_hash != review_head_hash:
                logger.warning(
                    "untrack_stray_wip 撤销前锚定校验不匹配（复核后 HEAD 已被"
                    "并发提交推进，放弃撤销）: %s -> %s",
                    review_head_hash, current_head_hash,
                )
                return {"ok": False, "steps": [],
                        "error": ("提交集合复核发现作用面之外的裹挟条目，但"
                                  "复核后 HEAD 已被并发提交推进（撤销会摘除"
                                  "他人提交），不动历史、需人工核查: "
                                  f"{hijacked}")}
            try:
                _git_out(proot, "reset", "-q", "--soft", "HEAD^")
            except (OSError, RuntimeError) as e:
                # 撤销失败不谎报「已回滚」：提交（含裹挟条目）已落库，如实
                # 上报人工核查；细节日志留痕、不外泄 git stderr 原文。
                logger.warning(
                    "untrack_stray_wip 撤销裹挟提交失败: %s: %s",
                    type(e).__name__, e,
                )
                return {"ok": False, "steps": [],
                        "error": ("提交集合复核发现作用面之外的裹挟条目且撤销"
                                  f"失败（提交已落库，需人工核查）: {hijacked}")}
            return _abort(
                "提交集合复核发现作用面之外的裹挟条目（已撤销提交并回滚）: "
                f"{hijacked}"
            )
    except OSError as e:
        # 不外泄裸异常文本（code-review item e584a2ede367）：OSError 可携带
        # 内部路径/errno，细节经服务端日志留痕，客户端收固定文案。
        logger.warning(
            "untrack_stray_wip git/文件操作失败: %s: %s",
            type(e).__name__, e,
        )
        return _abort("git 操作失败（详见服务端日志）")
    except RuntimeError as e:
        # subprocess.TimeoutExpired 不可达（code-review item 87fd1a921031）：
        # try 内全部 git 调用经 _git_out（内部已把超时归一为 RuntimeError
        # 抛出），.gitignore 判定的 _path_already_ignored 自吞
        # TimeoutExpired/OSError/ValueError（含解码异常，
        # code-review item d1081ee9fee8）——超时由本 RuntimeError 分支兜底。
        # 不外泄裸异常文本（code-review item e584a2ede367）：同上，_git_out
        # 的 RuntimeError 含 git stderr 原文，日志留痕、客户端收固定文案。
        logger.warning(
            "untrack_stray_wip git 命令失败: %s: %s", type(e).__name__, e,
        )
        return _abort("git 操作失败（详见服务端日志）")

    # pathspec 锚定读哈希（code-review item 7fe327348b37，同
    # _exec_commit_stray_wip / archive_commit.commit_archive_move 口径）：
    # 提交本体因 rm --cached 后 pathspec 解析必 fatal 而只能裸 commit
    # （stash_guard 同款教训），读哈希按被出库路径锚定，同样防
    # commit→读取窗口内并发提交记到别人头上。
    # 回读 MUST 与上方 commit 分离（code-review item dd2262c17587）：此处
    # 失败时提交已落库，若仍走 _abort 会把 .gitignore 还原为写前备份并对
    # 已不在索引的出库路径复位索引（ignore 规则在 HEAD 有、工作区无，被
    # 出库文件在后续盘点重新浮现），且「主树状态已还原」文案失实、调用方
    # 收失败结论而提交已发生——_abort 的回滚范围以「提交是否已落库」为界。
    # 回读失败仅 WARNING 留痕，按成功收尾并在 steps 说明哈希缺失。
    commit_hash = ""
    try:
        # :(literal) 与上方 rm 的 pathspec 字面化同口径（code-review
        # item b136b88cdfce，3e562aaf7483 同型回读面）：清单路径含 glob
        # 元字符时缺省按通配解析会读回清单外路径的提交哈希。
        commit_hash = _git_out(
            proot, "log", "-1", "--format=%H", "--",
            *(f":(literal){p}" for p in to_untrack),
        ).strip()
    except (OSError, RuntimeError) as e:
        # 不外泄裸异常文本（code-review item e584a2ede367 同口径）。
        logger.warning(
            "untrack_stray_wip 提交已落库但哈希回读失败: %s: %s",
            type(e).__name__, e,
        )

    steps = [
        f"untrack 出库 {len(to_untrack)} 个文件（信号清单∩当刻改动∩索引）："
        f"{', '.join(to_untrack)}",
    ]
    if appended:
        steps.append(f".gitignore 追加 {len(appended)} 条（去重后实际新增）: "
                     f"{', '.join(appended)}")
    elif newline_rejected:
        steps.append(
            f".gitignore 未追加：{len(newline_rejected)} 条清单条目含换行"
            "被拒未写入（详见服务端日志），其余条目已被既有规则覆盖或已"
            "存在——散件未被忽略，告警将复发"
        )
    else:
        steps.append(".gitignore 无需追加（既有规则已覆盖或条目已存在）")
    if commit_hash:
        steps.append(f"提交 hash: {commit_hash}")
    else:
        steps.append("提交已落库但哈希回读失败（commit hash 缺失，详见服务端日志）")
    if hijacked is None:
        steps.append("提交集合复核读取失败已跳过（并发裹挟防线本次未生效，"
                     "详见服务端日志）")
    if skipped_stale:
        steps.append(
            f"清单内已不在当刻改动、跳过 {len(skipped_stale)} 个: "
            f"{', '.join(skipped_stale)}"
        )
    if comma_frags:
        steps.append(_comma_frag_steps_note(comma_frags))
    if already_untracked:
        steps.append(
            f"清单内已脱离索引（已根治过）、跳过 {len(already_untracked)} 个: "
            f"{', '.join(already_untracked)}"
        )
    if note:
        steps.append(f"裁决依据：{note}")
    return {
        "ok": True, "steps": steps, "error": None,
        "commit_hash": commit_hash,
        "untracked_files": to_untrack,
        "gitignore_appended": appended,
    }


# ── 主树 untracked 散件认领（evo-stray-untracked-escalation 3.1）──────────

# signal_type 绑定白名单单源（design D4 同款收口逻辑）：认领执行器是主树
# git 写/文件删除的暴露面，白名单仅收录升级信号——姊妹 info 信号
# （maintree_untracked_stray_stale）与 tracked 桶信号（maintree_stray_wip_stale
# 等）一律拒绝、零 git 写零文件触碰。evidence 清单段解析复用
# parse_stray_wip_manifest（升级信号 evidence 与 info 前身同段级格式，仅指
# 解析器复用，不将 info 信号放行为执行目标）。
UNTRACKED_CLAIM_SIGNAL_TYPES = ("maintree_untracked_stray_escalated",)

# 显式归档登记目录（相对 project_root）：归档裁决把清单内散件移入该目录的
# UTC 时间戳子目录（保留清单内相对路径结构），并把登记目录本身追加进
# .gitignore——归档是「已认领存放」语义，登记目录 MUST NOT 计入后续
# untracked 盘点（无忽略规则的项目否则会把归档产物再当散件告警，裁决自我
# 循环）；.gitignore 追加以 pathspec 独立提交落地（可整体 revert）。
UNTRACKED_STRAY_ARCHIVE_DIR = ".fenix/stray-archive"


def _claim_untracked_manifest(project_root, signal_type: str, paths=None) -> dict:
    """认领执行器共用前置：绑定守卫 → 清单单源 → 显式 paths 白名单校验。

    binding 守卫在任何 git 读/写之前 fail-closed（spec「tracked 信号拒绝零
    git 写」验收口径）；manifest 解析只读 AdminStore（零 git 零文件触碰）。
    paths 仅供程序化调用方显式收窄作用面（MUST 为清单子集，清单外拒绝），
    语义对齐 commit/untrack 执行器同款 D2 约束。

    Returns: {"manifest": [...], "candidates": [...], "error": str}
    error 非空时调用方原样返回失败结果（零 git 写、零文件触碰）。
    """
    sig = str(signal_type or "").strip()
    if sig not in UNTRACKED_CLAIM_SIGNAL_TYPES:
        return {
            "manifest": [], "candidates": [],
            "error": (f"signal_type '{sig or '缺失'}' 不可执行 untracked 散件"
                      f"认领（白名单仅限 {', '.join(UNTRACKED_CLAIM_SIGNAL_TYPES)}；"
                      "tracked 桶与 info 信号零 git 写零文件触碰，design D4）"),
        }
    proot = Path(project_root)
    # 清单解析与传入 sig 严格绑定（code-review item 16ab21f59713）：先精确
    # 解析本信号自己的最新记录——白名单扩容为多信号后，纯遍历会把兄弟信号
    # 的清单记录当成 B 信号的执行目标（archive/ignore/delete 作用面错配）。
    # 仅当本 sig 无可解析记录时才回退遍历白名单（item a830be215f12 的
    # 「固定取 [0] 恒解析不到自己记录」问题由回退分支兜住）。
    manifest: list = _latest_stray_wip_manifest(proot, sig)
    if not manifest:
        for claim_sig in UNTRACKED_CLAIM_SIGNAL_TYPES:
            if claim_sig == sig:
                continue
            manifest = _latest_stray_wip_manifest(proot, claim_sig)
            if manifest:
                break
    if not manifest:
        return {
            "manifest": [], "candidates": [],
            "error": (f"未找到含可解析文件清单的 "
                      f"{', '.join(UNTRACKED_CLAIM_SIGNAL_TYPES)} 信号记录"
                      "（清单解析自记录 evidence「文件清单(N):」段），"
                      "不执行认领写"),
        }
    candidates, paths_error = _resolve_stray_paths_candidates(manifest, paths)
    if paths_error:
        return {"manifest": [], "candidates": [], "error": paths_error}
    return {"manifest": manifest, "candidates": candidates, "error": ""}


def _append_gitignore_and_commit(proot, entries, header: str) -> dict:
    """追加 .gitignore 并以 pathspec 独立提交落地（认领裁决共用）。

    pathspec 形态（``git commit -- .gitignore``，commit_stray_wip 同款）：
    只落 .gitignore 的工作区内容，不裹挟索引中其它暂存改动——认领裁决
    MUST NOT 制造「索引被裹挟」的新散件。.gitignore 尚未入库时先 add 再
    pathspec 提交（新文件须在索引内 pathspec 才可解析）。提交失败时尽力
    还原追加行（不残留半程改动；还原失败保留现状不掩盖原始原因）。

    Returns: {"appended": [...], "commit_hash": str, "newline_rejected": int,
              "error": str}
    """
    # 前置存在性出参（orig_pre_state）由持锁段回填：锁外快照会与并发
    # 处置交错失真，还原分支据此区分 unlink 与按行过滤回写。
    orig_pre_state: list = []
    # 追加段先于提交段独立保护（code-review item c6aba6cf1154）：锁获取
    # （.git 缺失/不可写→OSError）或原子写失败（磁盘满等）时零 git 写零
    # 文件触碰，直接返回固定文案——不走下方提交保护段的还原分支（其
    # 逻辑以「已有追加行落盘」为前提，追加失败时无行可还原）。
    # 前置尾换行形态出参（code-review item b6dad07d327c）：由
    # _append_gitignore_entries 在持锁段内回填（锁外自读会与并发追加竞态），
    # True=前置末行无尾换行、追加时以 sep 补过行界换行，提交失败还原分支
    # 据此做字节级复原。
    orig_tail_state: list = []
    # 含换行被拒条目出参（code-review item 65f51dda4a21）：透传给调用方，
    # appended 为空时区分「既有规则已覆盖/条目已存在」与「含换行条目被拒
    # 未写入」两种原因（后者散件未被忽略、告警将复发）。
    newline_rejected: list = []
    try:
        appended = _append_gitignore_entries(
            proot, entries, orig_tail_state, pre_state=orig_pre_state,
            rejected_state=newline_rejected)
    except (OSError, RuntimeError) as e:
        # 不外泄裸异常文本（item e584a2ede367 同口径）：细节服务端日志留痕。
        logger.warning(
            "_append_gitignore_and_commit .gitignore 追加失败"
            "（header=%s）: %s: %s",
            header, type(e).__name__, e,
        )
        return {"appended": [], "commit_hash": "",
                "newline_rejected": len(newline_rejected),
                "error": ".gitignore 追加失败（详见服务端日志）"}
    if not appended:
        return {"appended": [], "commit_hash": "",
                "newline_rejected": len(newline_rejected), "error": ""}
    # .gitignore 入库态快照（code-review item 8db336608775）：新文件场景 add
    # 已把 .gitignore 暂存，失败还原分支除回滚工作区内容外还须撤销暂存，
    # 否则残留 staged 半程改动。ls-files 失败时入库态未知，按「已跟踪」保守
    # 处理（不补 reset——git 已异常，再补写只会放大）。
    gitignore_untracked = False
    commit_hash = ""
    try:
        tracked = {p for p in _git_out(proot, "ls-files", "-z").split("\0") if p}
        gitignore_untracked = ".gitignore" not in tracked
        if gitignore_untracked:
            _git_out(proot, "add", "--", ".gitignore")
        msg = f"[fenix] admin: {header}（{len(appended)} 条）"
        _git_out(proot, "commit", "-m", msg, "--", ".gitignore")
    except (OSError, RuntimeError) as e:
        # 不外泄裸异常文本（code-review item e584a2ede367）：_git_out 的
        # RuntimeError 消息含最多 300 字符 git stderr 原文，可能携带仓库内部
        # 路径，细节经服务端日志留痕，客户端（认领裁决 alert-resolve 端点）
        # 收固定文案。OSError（如 git 二进制缺失 FileNotFoundError）同样
        # 收进本分支：还原追加行的逻辑只在这里，OSError 穿透到
        # execute_adjudication_choice 的宽 except 会留「规则已追加、提交未
        # 落地」半程态（code-review item 6c5aafc876e6，对齐哈希回读点
        # 337/860 与 untrack 执行器 823 的既有口径）。
        logger.warning(
            "_append_gitignore_and_commit 提交失败（header=%s）: %s: %s",
            header, type(e).__name__, e,
        )
        restore_note = ""
        try:
            gi = proot / ".gitignore"
            # 读-过滤-写整体收进项目级排他锁（code-review item b30e2e7dbcb7，
            # _gitignore_lock）：字节级行过滤还原同样是基于整文件快照的回写，
            # 锁外并发追加/他处还原会互相覆盖、先写的行静默丢失。此处调用
            # 时刻无他锁在持（_append_gitignore_entries 已释放），无嵌套死锁面。
            with _gitignore_lock(proot):
                appended_lines = {p.encode("utf-8") for p in appended}
                if not (orig_pre_state and orig_pre_state[0]):
                    # 前置态持锁时刻本无 .gitignore：剔除后空才 unlink，
                    # 并发处置在窗口内新建文件的规则行按行过滤回写保全。
                    kept = [
                        ln for ln in gi.read_bytes().splitlines(keepends=True)
                        if ln.rstrip(b"\r\n") not in appended_lines
                    ]
                    if kept:
                        _atomic_write_bytes(gi, b"".join(kept))
                    else:
                        gi.unlink(missing_ok=True)
                else:
                    # 字节级行过滤还原（code-review item 41c87143c57e）：还原不经
                    # 文本解码往返——.gitignore 含非 UTF-8 字节时
                    # read_text(errors="replace") 再回写会把坏字节改写成 U+FFFD。
                    # 追加行是本函数新写的完整行，按字节行精确匹配剔除即可。
                    # 比对键只去换行不去空格（code-review item 876fb88ec426）：
                    # 尾随空格文件名经 _gitignore_escape_entry 转义后条目以
                    # 空格收尾，ln.strip() 会剥掉该空格、刚写入的规则行匹配
                    # 不上而被保留（还原漏滤）——rstrip 只剥行尾换行符。
                    kept = [
                        ln for ln in gi.read_bytes().splitlines(keepends=True)
                        if ln.rstrip(b"\r\n") not in appended_lines
                    ]
                    # 字节级复原 sep 换行（code-review item b6dad07d327c）：
                    # 前置末行无尾换行时追加侧曾以 sep 补过一个行界换行，
                    # 剔除追加行后它残留在 kept 末行尾——原样回写比前置态多
                    # 一个尾换行，tracked .gitignore 还原后仍显示 modified。
                    # 按追加时记录的前置形态剥掉这一个换行（前置空文件不补
                    # sep、前置有尾换行无需剥，kept 为空时维持既有语义）。
                    if (kept and orig_tail_state and orig_tail_state[0]
                            and kept[-1].endswith(b"\n")):
                        kept[-1] = kept[-1][:-1]
                    # 原子写回（code-review item 8db336608775，与
                    # _append_gitignore_entries 同口径）：裸写回非原子，还原时刻
                    # 恰逢进程被杀/磁盘满会留下截断的 .gitignore（仓库忽略规则
                    # 整体丢失面）。
                    _atomic_write_bytes(gi, b"".join(kept))
        except OSError:
            restore_note = "；.gitignore 还原写回失败（保留现状）"
        if gitignore_untracked:
            try:
                _git_out(proot, "reset", "-q", "--", ".gitignore")
            except (OSError, RuntimeError) as reset_err:
                logger.warning(
                    "_append_gitignore_and_commit 撤销 .gitignore 暂存失败: "
                    "%s: %s", type(reset_err).__name__, reset_err,
                )
                restore_note += "；撤销 .gitignore 暂存失败（详见服务端日志）"
        return {"appended": [], "commit_hash": "",
                "newline_rejected": len(newline_rejected),
                "error": (f".gitignore 追加提交失败（已尽力还原追加行"
                          f"{restore_note}；详见服务端日志）")}
    # pathspec 锚定读哈希（code-review item 7fe327348b37，同
    # _exec_commit_stray_wip / archive_commit.commit_archive_move 口径：
    # 不用 rev-parse HEAD，防 commit→读取窗口内并发提交记到别人头上）。
    # 回读移出上方 try（code-review item dd2262c17587 同形轻症）：此处失败
    # 时提交已落库，走还原分支会把已入库的追加行从工作区剔除（工作区与
    # HEAD 脱钩）。失败仅 WARNING 留痕，commit_hash 置空由调用方 steps
    # 如实展示。
    try:
        commit_hash = _git_out(
            proot, "log", "-1", "--format=%H", "--", ".gitignore",
        ).strip()
    except (OSError, RuntimeError) as e:
        logger.warning(
            "_append_gitignore_and_commit 提交已落库但哈希回读失败"
            "（header=%s）: %s: %s",
            header, type(e).__name__, e,
        )
    return {"appended": appended, "commit_hash": commit_hash,
            "newline_rejected": len(newline_rejected), "error": ""}


def _stray_manifest_path_escapes(proot, paths) -> list:
    """清单路径「相对且不越出项目根」纵深校验，返回不合规条目（空=全部合法）。

    清单解析自告警 evidence 文本段（parse_stray_wip_manifest 只做段级文本
    解析，不做路径合法性裁决），绝对路径条目会使 ``proot / p`` 整体替换基准
    路径、含 ``..`` 条目可指向项目根之外（code-review item a2e84e9e166c）。
    同模块先例防线：夹具写入走 validate_scenario_revision_paths 白名单、
    spec 名拼路径走 kebab-case 正则；散件路径散布全仓、不在任何目录白名单
    内，故只取其绝对路径/穿越规则做同型校验，白名单目录约束不适用。
    首段冒号（Windows 盘符形态）检查仅 ``pal.IS_WINDOWS`` 生效（4.3 平台
    谓词单点，Linux 恒 False 同原 ``os.name == "nt"`` 口径）——POSIX
    文件名可合法含冒号，非 nt 下一律判不合规会把此类条目从 archive/ignore/
    delete 三个执行器永久剔除（code-review item 8502d6ba2438）；非 nt 的
    越界风险由绝对路径判定与下方 realpath 前缀锚定兜底。
    """
    base = os.path.realpath(os.path.abspath(str(proot)))
    check_win_drive = pal.IS_WINDOWS  # 4.3：平台谓词单点（Linux 恒 False）
    bad: list = []
    for raw in paths or []:
        p = str(raw or "").strip()
        if (not p or p.startswith("~") or os.path.isabs(p)
                or (check_win_drive and ":" in p.split("/")[0])):
            bad.append(p)
            continue
        norm = os.path.normpath(p)
        # 精确判定父级穿越（code-review item 81b87b774ad9）：裸 startswith("..")
        # 会误伤首段名字本身以 .. 开头的合法路径（如 ..data/config.json），
        # 使其在 archive/ignore/delete 执行器被永久剔除；其余越界形态由下方
        # realpath 前缀锚定兜底。
        if norm == "." or norm == ".." or norm.startswith(".." + os.sep):
            bad.append(p)
            continue
        # realpath 前缀断言：解析后必须仍落在项目根之内（顺带挡住中间目录为
        # 指向项目外符号链接的形态）。
        anchored = os.path.realpath(os.path.join(base, norm))
        if anchored != base and not anchored.startswith(base + os.sep):
            bad.append(p)
    return bad


def _exec_archive_untracked_stray(project_root, note: str = "", signal_type: str = "",
                                  paths=None) -> dict:
    """archive_untracked_stray：显式归档——清单内散件移入登记目录（全局信号专用）。

    约束（design D4 同款收口）：
    - signal_type 绑定白名单（UNTRACKED_CLAIM_SIGNAL_TYPES）：仅
      maintree_untracked_stray_escalated 可触达，tracked 桶与 info 信号一律
      拒绝，零 git 写零文件触碰；
    - 文件来源 MUST 限信号记录 evidence「文件清单(N):」段（拒任意路径）；
    - 归档落点 .fenix/stray-archive/<UTC时间戳>/（保留相对路径结构）；登记
      目录先追加 .gitignore 并独立提交（幂等，重入去重），再逐文件移动——
      已移动文件不回拉（移动是逐文件原子操作，留在登记目录属已认领态），
      失败如实上报、重试续移剩余文件；
    - 清单内已不在磁盘的文件跳过不报错（同指纹一次性告警，清单会陈旧）；
      可归档集合为空返回明确 error。移动前 ls-files 复核 untracked 身份
      （code-review item 6715a1facae4，同 commit/untrack 执行器）并对清单
      条目做相对路径/越界校验（code-review item a2e84e9e166c）：已变
      tracked 与绝对路径/穿越条目一并跳过（tracked 文件移动＝git 可见删改）。
    """
    pre = _claim_untracked_manifest(project_root, signal_type, paths)
    if pre["error"]:
        return {"ok": False, "steps": [], "error": pre["error"]}
    proot = Path(project_root)
    # 路径纵深校验（code-review item a2e84e9e166c，_stray_manifest_path_escapes
    # 同型防线）：不合规条目剔除、不阻断其余合规条目。
    escapes = _stray_manifest_path_escapes(proot, pre["candidates"])
    compliant = [p for p in pre["candidates"] if p not in escapes]
    # 三态分流（code-review item f7c915465d1d，与 delete 执行器的显式非普通
    # 文件分支对齐）：在盘但非普通文件（目录等）单列跳过原因，不落入「已不
    # 在磁盘」口径——条目实际在盘，只是不满足普通文件归档条件。
    existing, skipped, not_plain = [], [], []
    for p in compliant:
        f = proot / p
        if not f.exists():
            skipped.append(p)
        elif not f.is_file():
            not_plain.append(p)
        else:
            existing.append(p)
    # 含逗号文件名拆散检测（item 86cda9326ae7，求交探针改磁盘存在判定）。
    comma_frags = (
        _stray_manifest_comma_fragments(compliant, lambda p: (proot / p).exists())
        if skipped else []
    )
    # tracked 复核防线（code-review item 6715a1facae4，同 commit/untrack 执行器
    # 的 ls-files 求交）：清单+磁盘存在不代表仍 untracked——同指纹一次性告警的
    # 清单会陈旧，文件可能在告警后已被 commit_stray_wip 等途径提交跟踪（同一
    # 信号下并排裁决动作的先后组合）；对 tracked 路径执行移动会制造 git 可见
    # 的删改，违背「零 git 写、只动 untracked」契约。
    try:
        indexed = {p for p in _git_out(proot, "ls-files", "-z").split("\0") if p}
    except (OSError, RuntimeError) as e:
        # 不外泄裸异常文本（code-review item e584a2ede367）：git stderr 原文
        # 经服务端日志留痕，客户端收固定文案。
        logger.warning(
            "archive_untracked_stray 读取 git 索引失败: %s: %s",
            type(e).__name__, e,
        )
        return {"ok": False, "steps": [],
                "error": "读取 git 索引失败（详见服务端日志）"}
    newly_tracked = [p for p in existing if p in indexed]
    existing = [p for p in existing if p not in indexed]
    if not existing:
        # 首句按主导原因选用（code-review item b52cce2414ef）：本分支也吞
        # 已变 tracked/在盘但非普通文件/全部不合规条目，一律断言「均已不在
        # 磁盘」会与后续从句自相矛盾，误导操作者判「清单陈旧」而放弃处置；
        # 仅全集均为磁盘缺失时保留原表述，否则中性表述并逐项披露构成。
        if skipped and not (newly_tracked or not_plain or escapes):
            err = ("信号清单内文件均已不在磁盘（同指纹一次性告警，清单陈旧），"
                   f"无可归档文件；清单({len(pre['manifest'])}): "
                   f"{', '.join(pre['manifest'])}")
        else:
            err = ("信号清单内文件均无可归档（同指纹一次性告警，清单陈旧）；"
                   f"清单({len(pre['manifest'])}): "
                   f"{', '.join(pre['manifest'])}")
            if skipped:
                err += f"；其中 {len(skipped)} 个已不在磁盘"
        if newly_tracked:
            err += f"；其中 {len(newly_tracked)} 个已变 tracked（不执行归档移动）"
        if not_plain:
            err += f"；其中 {len(not_plain)} 个在盘但非普通文件（跳过不触碰）"
        if escapes:
            err += f"；其中 {len(escapes)} 条路径不合规已剔除"
        if comma_frags:
            err += _comma_frag_error_note(comma_frags)
        return {"ok": False, "steps": [], "error": err}
    gi = _append_gitignore_and_commit(
        proot, [f"{UNTRACKED_STRAY_ARCHIVE_DIR}/"], "登记 untracked 散件归档目录",
    )
    if gi["error"]:
        return {"ok": False, "steps": [], "error": gi["error"]}
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    dest_root = proot / UNTRACKED_STRAY_ARCHIVE_DIR / stamp
    moved, failed = [], ""
    try:
        for p in existing:
            dest = dest_root / p
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(proot / p), str(dest))
            moved.append(p)
    except OSError as e:
        # 不外泄裸异常文本（code-review item e584a2ede367）：OSError 可携带
        # 内部路径/errno，细节经服务端日志留痕，客户端收固定文案。
        logger.warning(
            "archive_untracked_stray 归档移动失败（已移动 %d 个）: %s: %s",
            len(moved), type(e).__name__, e,
        )
        failed = (f"归档移动失败（已移动 {len(moved)} 个留在登记目录，"
                  f"重试续移；详见服务端日志）")
    steps = []
    if gi["appended"]:
        if gi["commit_hash"]:
            steps.append(
                f"登记目录 {UNTRACKED_STRAY_ARCHIVE_DIR}/ 追加 ignore 并独立提交"
                f"（{gi['commit_hash'][:12]}）"
            )
        else:
            steps.append(
                f"登记目录 {UNTRACKED_STRAY_ARCHIVE_DIR}/ 追加 ignore 并独立提交；"
                "提交已落库但哈希回读失败（commit hash 缺失，详见服务端日志）"
            )
    elif gi["newline_rejected"]:
        steps.append(
            f"登记目录 {UNTRACKED_STRAY_ARCHIVE_DIR}/ ignore 未追加："
            f"{gi['newline_rejected']} 条清单条目含换行被拒未写入"
            "（详见服务端日志），其余条目已在 ignore 规则内"
        )
    else:
        steps.append(f"登记目录 {UNTRACKED_STRAY_ARCHIVE_DIR}/ 已在 ignore 规则内，无需追加")
    steps.append(
        f"归档 {len(moved)} 个 untracked 散件至 {UNTRACKED_STRAY_ARCHIVE_DIR}/{stamp}/"
        f"（保留相对路径）: {', '.join(moved)}"
    )
    if skipped:
        steps.append(f"清单内已不在磁盘、跳过 {len(skipped)} 个: {', '.join(skipped)}")
    if comma_frags:
        steps.append(_comma_frag_steps_note(comma_frags))
    if not_plain:
        steps.append(
            f"清单内在盘但非普通文件（目录等）、跳过不触碰 {len(not_plain)} 个"
            f"（不执行归档移动）: {', '.join(not_plain)}"
        )
    if newly_tracked:
        steps.append(
            f"清单内已变 tracked、跳过 {len(newly_tracked)} 个（告警后已被提交"
            f"跟踪，不执行归档移动）: {', '.join(newly_tracked)}"
        )
    if escapes:
        steps.append(
            f"清单内 {len(escapes)} 条路径不合规（绝对路径/越出项目根），"
            f"跳过不触碰: {', '.join(escapes)}"
        )
    if note:
        steps.append(f"裁决依据：{note}")
    if failed:
        steps.append(failed)
        return {"ok": False, "steps": steps, "error": failed}
    return {
        "ok": True, "steps": steps, "error": None,
        "archived_files": moved,
        "archive_dir": f"{UNTRACKED_STRAY_ARCHIVE_DIR}/{stamp}",
        "gitignore_appended": gi["appended"],
        "commit_hash": gi["commit_hash"],
    }


def _exec_ignore_untracked_stray(project_root, note: str = "", signal_type: str = "",
                                 paths=None) -> dict:
    """ignore_untracked_stray：清单内 untracked 路径追加 .gitignore（去重）。

    约束同认领族（白名单守卫/清单单源/pathspec 独立提交）。清单条目先经
    _stray_manifest_path_escapes 纵深校验（archive/delete 执行器同款防线，
    code-review item 97f425982d6e 对齐同族一致性）：不合规条目剔除并进
    steps 说明，全部不合规返回明确 error（对齐 archive/delete 空集拒绝口径）。
    去重双重口径复用 _append_gitignore_entries：条目字面行已存在或既有规则
    （含通配）已覆盖的不重复写。清单内路径无须仍在磁盘（ignore 规则对路径
    生效）。
    """
    pre = _claim_untracked_manifest(project_root, signal_type, paths)
    if pre["error"]:
        return {"ok": False, "steps": [], "error": pre["error"]}
    proot = Path(project_root)
    # 路径纵深校验（code-review item a2e84e9e166c 同型防线，同 archive/delete
    # 执行器）：不合规条目剔除、不阻断其余合规条目。
    escapes = _stray_manifest_path_escapes(proot, pre["candidates"])
    candidates = [p for p in pre["candidates"] if p not in escapes]
    if not candidates:
        return {
            "ok": False, "steps": [],
            "error": (f"信号清单内全部 {len(escapes)} 条路径不合规"
                      f"（绝对路径/越出项目根），无可忽略条目；"
                      f"清单({len(pre['manifest'])}): "
                      f"{', '.join(pre['manifest'])}"),
        }
    gi = _append_gitignore_and_commit(
        proot, candidates, "追加 untracked 散件 ignore 规则",
    )
    if gi["error"]:
        return {"ok": False, "steps": [], "error": gi["error"]}
    steps = []
    if gi["appended"]:
        steps.append(
            f".gitignore 追加 {len(gi['appended'])} 条（去重后实际新增）: "
            f"{', '.join(gi['appended'])}"
        )
        if gi["commit_hash"]:
            steps.append(f"独立提交 hash: {gi['commit_hash']}")
        else:
            steps.append("提交已落库但哈希回读失败（commit hash 缺失，详见服务端日志）")
    elif gi["newline_rejected"]:
        steps.append(
            f".gitignore 未追加：{gi['newline_rejected']} 条清单条目含换行"
            "被拒未写入（详见服务端日志），其余条目已被既有规则覆盖或已"
            "存在——散件未被忽略，告警将复发"
        )
    else:
        steps.append(".gitignore 无需追加（既有规则已覆盖或条目已存在）")
    if escapes:
        steps.append(
            f"清单内 {len(escapes)} 条路径不合规（绝对路径/越出项目根），"
            f"跳过不触碰: {', '.join(escapes)}"
        )
    if note:
        steps.append(f"裁决依据：{note}")
    return {
        "ok": True, "steps": steps, "error": None,
        "gitignore_appended": gi["appended"],
        "commit_hash": gi["commit_hash"],
    }


def _exec_delete_untracked_stray(project_root, note: str = "", signal_type: str = "",
                                 paths=None) -> dict:
    """delete_untracked_stray：删除清单内 untracked 散件文件（destructive）。

    约束同认领族。只删普通文件（is_file 门，防御性收口——目录与特殊文件
    拒绝，不 rmtree）；已不在磁盘的跳过不报错，全不存在时明确 error。
    删除前 ls-files 复核 untracked 身份（code-review item 6715a1facae4，同
    archive 执行器）并对清单条目做相对路径/越界校验（code-review item
    a2e84e9e166c）：已变 tracked 与绝对路径/穿越条目跳过不删。零 git 写
    （untracked 文件删除不经 git，ls-files 为只读复核；ignore/登记需求走
    其它两裁决），空目录残留不进 git status、无再告警面，不顺手清理
    （零额外触碰）。
    """
    pre = _claim_untracked_manifest(project_root, signal_type, paths)
    if pre["error"]:
        return {"ok": False, "steps": [], "error": pre["error"]}
    proot = Path(project_root)
    # 路径纵深校验（code-review item a2e84e9e166c，同 archive 执行器）：
    # 不合规条目剔除、不阻断其余合规条目。
    escapes = _stray_manifest_path_escapes(proot, pre["candidates"])
    compliant = [p for p in pre["candidates"] if p not in escapes]
    # 三态分流（与 archive 执行器同构），但 delete 保持整体拒绝语义（docstring
    # 防御性收口声明：目录与特殊文件拒绝，不 rmtree、不部分删除）——扫完全
    # 清单收集全部非普通文件，error 携带完整语境（全部受阻条目 + 未处置的
    # 普通文件数）供人工判断（code-review item ece5d22ae9ef）。
    targets, skipped, not_plain = [], [], []
    for p in compliant:
        f = proot / p
        if not f.exists():
            skipped.append(p)
        elif not f.is_file():
            not_plain.append(p)
        else:
            targets.append(p)
    if not_plain:
        err = ("拒绝删除非普通文件（防御性收口，仅文件删除）: "
               + ", ".join(not_plain))
        err += f"；其余 {len(targets)} 个普通文件未删除"
        return {"ok": False, "steps": [], "error": err}
    # 含逗号文件名拆散检测（item 86cda9326ae7，同 archive 执行器口径）。
    comma_frags = (
        _stray_manifest_comma_fragments(compliant, lambda p: (proot / p).exists())
        if skipped else []
    )
    # tracked 复核防线（code-review item 6715a1facae4，同 commit/untrack/
    # archive 执行器的 ls-files 求交）：告警后已被提交跟踪的路径不再删除，
    # 否则会把 tracked 文件的工作区副本直接 unlink 制造 git 可见删改。
    try:
        indexed = {p for p in _git_out(proot, "ls-files", "-z").split("\0") if p}
    except (OSError, RuntimeError) as e:
        # 不外泄裸异常文本（code-review item e584a2ede367）：git stderr 原文
        # 经服务端日志留痕，客户端收固定文案。
        logger.warning(
            "delete_untracked_stray 读取 git 索引失败: %s: %s",
            type(e).__name__, e,
        )
        return {"ok": False, "steps": [],
                "error": "读取 git 索引失败（详见服务端日志）"}
    newly_tracked = [p for p in targets if p in indexed]
    targets = [p for p in targets if p not in indexed]
    if not targets:
        # 首句按主导原因选用（code-review item b52cce2414ef，与 archive 执行
        # 器同款修正）：本分支也吞已变 tracked/全部不合规条目（非普通文件已
        # 在上方单独拒绝分支返回，此处 not_plain 必空），一律断言「均已不在
        # 磁盘」会与后续从句自相矛盾；仅全集均为磁盘缺失时保留原表述，否则
        # 中性表述并逐项披露构成。
        if skipped and not (newly_tracked or escapes):
            err = ("信号清单内文件均已不在磁盘（同指纹一次性告警，清单陈旧），"
                   f"无可删除文件；清单({len(pre['manifest'])}): "
                   f"{', '.join(pre['manifest'])}")
        else:
            err = ("信号清单内文件均无可删除（同指纹一次性告警，清单陈旧）；"
                   f"清单({len(pre['manifest'])}): "
                   f"{', '.join(pre['manifest'])}")
            if skipped:
                err += f"；其中 {len(skipped)} 个已不在磁盘"
        if newly_tracked:
            err += f"；其中 {len(newly_tracked)} 个已变 tracked（不执行删除）"
        if escapes:
            err += f"；其中 {len(escapes)} 条路径不合规已剔除"
        if comma_frags:
            err += _comma_frag_error_note(comma_frags)
        return {"ok": False, "steps": [], "error": err}
    deleted, failed = [], ""
    try:
        for p in targets:
            (proot / p).unlink()
            deleted.append(p)
    except OSError as e:
        # 部分删除如实回传（code-review item a527df01d2de，与 archive 执行器
        # 「已移动 N 个、重试续移」的部分进度口径对齐）：本轮已删清单并入
        # steps，不留对操作者不可见的半程删除状态。不外泄裸异常文本
        # （code-review item e584a2ede367）：OSError 细节日志留痕，客户端收
        # 固定文案。
        logger.warning(
            "delete_untracked_stray 删除失败（已删除 %d 个）: %s: %s",
            len(deleted), type(e).__name__, e,
        )
        failed = f"删除失败（已删除 {len(deleted)} 个，重试续删剩余；详见服务端日志）"
    steps = [f"删除 {len(deleted)} 个 untracked 散件文件: {', '.join(deleted)}"]
    if skipped:
        steps.append(f"清单内已不在磁盘、跳过 {len(skipped)} 个: {', '.join(skipped)}")
    if comma_frags:
        steps.append(_comma_frag_steps_note(comma_frags))
    if newly_tracked:
        steps.append(
            f"清单内已变 tracked、跳过 {len(newly_tracked)} 个（告警后已被提交"
            f"跟踪，不执行删除）: {', '.join(newly_tracked)}"
        )
    if escapes:
        steps.append(
            f"清单内 {len(escapes)} 条路径不合规（绝对路径/越出项目根），"
            f"跳过不触碰: {', '.join(escapes)}"
        )
    if note:
        steps.append(f"裁决依据：{note}")
    if failed:
        steps.append(failed)
        return {"ok": False, "steps": steps, "error": failed}
    return {
        "ok": True, "steps": steps, "error": None,
        "deleted_files": deleted,
    }


# ── 认领·登记白名单（evo-untracked-stray-content-claim 1.3）──────────────

# 升级信号字面量（stray_wip.UNTRACKED_ESCALATED_SIGNAL_TYPE 同值单源字面量
# 形态，与 UNTRACKED_CLAIM_SIGNAL_TYPES 同款登记惯例）：resolve_note 核销面
# 按族过滤用——只核销本族 SIGNAL 记录，姊妹 info 信号与 tracked 桶记录不可
# 经该路径写回。
UNTRACKED_ESCALATED_SIGNAL_TYPE = "maintree_untracked_stray_escalated"

# 认领来源标识（registry 条目 claimed_by 审计字段）：登记动作的机器稳定
# 溯源串（人工下拉与 Administrator 通道共用同一执行器，按动作名溯源）。
CLAIM_REGISTER_BY = "adjudication:claim_register_untracked_stray"


def _path_covered_by_prefixes(path: str, prefixes) -> bool:
    """路径是否落入认领前缀面（恰等于前缀或位于其前缀下）。

    前缀两形态（``_derive_claimed_dir_prefixes`` 产物）：目录前缀与散文件
    路径本身——两形态共用同一匹配判据。
    """
    for d in prefixes:
        if path == d or str(path).startswith(str(d) + "/"):
            return True
    return False


def _derive_claimed_dir_prefixes(candidates: list, indexed: set) -> list:
    """认领目录前缀集推导（1.3）：逐条取「最浅全 untracked 祖先目录」。

    判据单源复用 ``stray_wip._shallowest_untracked_ancestor``（与首现归组
    同一规范化根判据：``.`` 前缀 tmp 祖先优先，否则最浅全 untracked 祖先；
    design「复用首现归组判据」）——``.`` 前缀 tmp 子目录（如
    site/.tmp-build）下的清单条目认领收敛到该子目录，不 claim 外层项目
    源码目录（认领过宽会遮蔽真实无主散件，design 风险条目）。两类差异：
    - 全部祖先含 tracked 文件时**取该文件路径本身**（归组侧是 continue
      跳过——散文件不成目录集合；认领必须给出键，落文件路径本身，
      MUST NOT claim 到含 tracked 内容的祖先目录或仓库根，防遮蔽真实
      无主散件）；
    - 输入限定仍在盘且仍 untracked 的合格条目（调用方已分流出已变
      tracked/已消失条目——tracked 路径不在 untracked 盘点面，登记它是
      无效键）。

    返回去重排序后的前缀集（同一清单推导出的根天然互不嵌套：某条目若深
    于另一条目的 untracked 根，其最浅 untracked 祖先必更浅，推导不会选中
    深者；去重仅为同根条目收敛）。
    """
    from core.worktree_manager.stray_wip import _shallowest_untracked_ancestor

    tracked_dirs: set = set()
    for p in indexed:
        parts = str(p).split("/")
        for i in range(1, len(parts)):
            tracked_dirs.add("/".join(parts[:i]))
    prefixes: dict = {}
    for raw in candidates:
        root = _shallowest_untracked_ancestor(str(raw).split("/"), tracked_dirs)
        if root is None:
            root = str(raw)  # 散文件无 untracked 祖先 → 文件路径本身
        prefixes.setdefault(root, None)
    return sorted(prefixes)


def _resolve_covered_claim_signals(project_root, prefixes: list,
                                   resolve_note: str) -> int:
    """resolve_note 回填（1.3）：清单被认领前缀覆盖的未处理升级信号核销。

    认领登记把某路径前缀面登记进 registry 后，清单条目全部落入该前缀面的
    未处理 maintree_untracked_stray_escalated 记录其主体已被人工处置——经
    AdminStore.auto_resolve 批量核销（handled_by=auto-resolve，与
    auto_resolve_claim 消费端核销同署名族），resolve_note 载 registry 变更
    详情（审计留痕＝claimed_dirs 条目 + resolve_note，spec 契约）。仅未
    handled 条目（人工/既有处理记录不可覆盖，auto_resolve 内建守卫）；
    store 不可读/写失败按 0 返回（核销失败不回滚已生效的登记，告警面板
    仍有记录可人工闭环）。幂等：重复执行时已核销条目被 handled 守卫跳过。
    """
    from core.admin_store import SIGNAL, AdminStore

    try:
        store = AdminStore(Path(project_root), logger=None)
        records = store.read_all()
    except Exception:  # noqa: BLE001 — 读失败按零核销，不放大执行失败
        return 0
    resolutions = []
    for rec in records:
        if rec.get("kind") != SIGNAL or rec.get("handled"):
            continue
        if rec.get("signal_type") != UNTRACKED_ESCALATED_SIGNAL_TYPE:
            continue
        manifest = parse_stray_wip_manifest(rec.get("evidence"))
        if not manifest:
            continue
        if all(_path_covered_by_prefixes(p, prefixes) for p in manifest):
            resolutions.append(
                {"id": rec.get("id"), "spec": None,
                 "resolve_note": resolve_note}
            )
    if not resolutions:
        return 0
    try:
        return int(store.auto_resolve(resolutions) or 0)
    except Exception as e:  # noqa: BLE001 — 写失败按零核销，不放大执行失败
        logger.warning(
            "claim_register_untracked_stray 升级信号核销写回失败"
            "（登记已生效，resolve_note 未回填）: %s: %s",
            type(e).__name__, e,
        )
        return 0


def _exec_claim_register_untracked_stray(project_root, note: str = "",
                                         signal_type: str = "",
                                         paths=None) -> dict:
    """claim_register_untracked_stray：认领·登记白名单（零 git 写零文件触碰）。

    约束（design 同款收口）：
    - signal_type 绑定白名单（UNTRACKED_CLAIM_SIGNAL_TYPES，
      _claim_untracked_manifest 内建守卫）：仅 maintree_untracked_stray_
      escalated 可触达，tracked 桶与 info 信号拒绝，零 git 写零文件触碰；
    - 文件来源 MUST 限信号记录 evidence「文件清单(N):」段（拒任意路径）；
    - 认领零 git 写、零 .gitignore 追加、不触碰清单文件本体——registry 属
      .gitignore ``.fenix/*`` 忽略的运行时状态、无入库变更载体
      （_append_gitignore_and_commit 的 .gitignore pathspec 提交留痕先例
      不适用于认领：零追加返回空提交哈希、照抄清单条目则内容目录脱库，
      spec-review 修正）；
    - claimed 前缀推导（_derive_claimed_dir_prefixes）：最浅全 untracked
      祖先目录；散文件无 untracked 祖先取文件路径本身；禁 claim 含 tracked
      内容的祖先目录与仓库根；
    - 已变 tracked 与已消失条目跳过（不为其推导前缀）；全部条目跳过时
      明确 error（构成逐项披露，与 archive/delete 执行器同款口径）；
    - resolve_note 回填：清单被覆盖的未处理升级信号经 AdminStore.auto_
      resolve 核销，注记载 registry 变更详情。
    """
    pre = _claim_untracked_manifest(project_root, signal_type, paths)
    if pre["error"]:
        return {"ok": False, "steps": [], "error": pre["error"]}
    proot = Path(project_root)
    # 路径纵深校验（_stray_manifest_path_escapes，认领族同款防线）：
    # 不合规条目剔除、不阻断其余合规条目。
    escapes = _stray_manifest_path_escapes(proot, pre["candidates"])
    compliant = [p for p in pre["candidates"] if p not in escapes]
    # 含逗号文件名拆散检测（_stray_manifest_comma_fragments，认领族同款）。
    # 检测基线取「磁盘存在」口径（item 86cda9326ae7，与 archive 执行器同）。
    comma_frags = (
        _stray_manifest_comma_fragments(
            compliant, lambda p: (proot / p).exists())
        if any(not (proot / p).exists() for p in compliant) else []
    )
    # ls-files 一次取回（索引求交 + 前缀集推导共用，零写）。
    try:
        indexed = {p for p in _git_out(proot, "ls-files", "-z").split("\0") if p}
    except (OSError, RuntimeError) as e:
        # 不外泄裸异常文本（e584a2ede367 同口径）：细节服务端日志留痕。
        logger.warning(
            "claim_register_untracked_stray 读取 git 索引失败: %s: %s",
            type(e).__name__, e,
        )
        return {"ok": False, "steps": [],
                "error": "读取 git 索引失败（详见服务端日志）"}
    # 三态分流（与 archive/delete 执行器同构）：合格（在盘且仍 untracked）
    # 才参与前缀推导；已变 tracked / 已消失条目跳过并披露。
    eligible, vanished, newly_tracked = [], [], []
    for p in compliant:
        if p in indexed:
            newly_tracked.append(p)
        elif not (proot / p).exists():
            vanished.append(p)
        else:
            eligible.append(p)
    if not eligible:
        err = ("信号清单内文件均无可认领登记（同指纹一次性告警，清单陈旧）；"
               f"清单({len(pre['manifest'])}): {', '.join(pre['manifest'])}")
        if vanished:
            err += f"；其中 {len(vanished)} 个已不在磁盘"
        if newly_tracked:
            err += f"；其中 {len(newly_tracked)} 个已变 tracked（不在 untracked 盘点面）"
        if escapes:
            err += f"；其中 {len(escapes)} 条路径不合规已剔除"
        if comma_frags:
            err += _comma_frag_error_note(comma_frags)
        return {"ok": False, "steps": [], "error": err}
    prefixes = _derive_claimed_dir_prefixes(eligible, indexed)
    # 底线守卫（register_claimed_dirs 内建同款）：仓库根/空键拒绝后必须
    # 仍有键（推导不可能产出空键——chosen 恒为非空祖先或文件路径本身）。
    prefixes = [d for d in prefixes if d and d != "."]
    if not prefixes:
        return {"ok": False, "steps": [],
                "error": "认领前缀推导为空（防御性守卫，不应达）"}
    # 写 claimed_dirs 分区（零 git 写、零 .gitignore 追加、零文件触碰）：
    # 临时 sweeper 实例只触 registry 读盘/写盘（worktree_manager=None），
    # 挂既有载入/落盘路径（_load_untracked_registry / _persist_untracked_
    # registry），跨进程与 daemon 内存态经盘上分区合并收敛。
    from core.worktree_manager.stray_wip import MainTreeStrayWipSweeper

    sweeper = MainTreeStrayWipSweeper(proot, None)
    registered, reg_err = sweeper.register_claimed_dirs(
        prefixes, claimed_by=CLAIM_REGISTER_BY
    )
    if reg_err:
        return {"ok": False, "steps": [], "error": reg_err}
    claimed_at_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    registry_detail = (
        f"claimed_dirs += {{{', '.join(registered)}}}"
        f"（claimed_by={CLAIM_REGISTER_BY}，claimed_at={claimed_at_iso}）；"
        "零 git 写、零 .gitignore 追加、清单文件本体未触碰"
    )
    # resolve_note 回填：清单被前缀面覆盖的未处理升级信号核销。
    resolved = _resolve_covered_claim_signals(proot, registered, (
        f"认领登记核销（claim_register_untracked_stray）：registry 变更详情 "
        f"{registry_detail}；同路径前缀已退出 untracked 盘点信号面"
    ))
    steps = [
        f"认领登记 {len(registered)} 个目录前缀进 registry claimed_dirs 分区: "
        f"{', '.join(registered)}（最浅全 untracked 祖先目录；散文件无 "
        "untracked 祖先取文件路径本身）",
        f"registry 变更详情（resolve_note 同源）: {registry_detail}",
    ]
    if vanished:
        steps.append(
            f"清单内已不在磁盘、跳过 {len(vanished)} 个（不为其推导前缀）: "
            f"{', '.join(vanished)}"
        )
    if comma_frags:
        steps.append(_comma_frag_steps_note(comma_frags))
    if newly_tracked:
        steps.append(
            f"清单内已变 tracked、跳过 {len(newly_tracked)} 个（不在 "
            f"untracked 盘点面）: {', '.join(newly_tracked)}"
        )
    if escapes:
        steps.append(
            f"清单内 {len(escapes)} 条路径不合规（绝对路径/越出项目根），"
            f"跳过不触碰: {', '.join(escapes)}"
        )
    if resolved:
        steps.append(
            f"已核销 {resolved} 条清单被前缀面覆盖的未处理升级信号"
            "（resolve_note 回填 registry 变更详情）"
        )
    if note:
        steps.append(f"裁决依据：{note}")
    return {
        "ok": True, "steps": steps, "error": None,
        "claimed_dirs": registered,
        "resolve_note": (
            f"认领登记核销（claim_register_untracked_stray）：registry "
            f"变更详情 {registry_detail}；同路径前缀已退出 untracked "
            "盘点信号面"
        ),
        "resolved_signals": resolved,
    }

