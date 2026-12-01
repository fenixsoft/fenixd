"""project_files.py — 项目文件浏览数据模块（add-project-home-tab）。

项目首页页签三通道（目录列表 / 文件内容 / 文件下载）的数据逻辑单源：
- 文件集合：``git ls-files --cached --others --exclude-standard``（cwd=项目根）
  全集 + ``.git/index`` mtime 进程内缓存（30s TTL 兜底），天然排除
  gitignored（node_modules / dist / .fenix）与 ``.git``；
- 忽略项通道（2026-11-11 增强）：``git ls-files --others --ignored
  --exclude-standard --directory``（全忽略目录折叠为 ``dir/`` 单条，sub-second）
  + 30s TTL 进程内缓存，为目录列表补 ``hidden`` 条目（灰色字体呈现）；
  ``.git`` 不在此通道输出；
- 目录条目：在集合上做前缀分组构建（目录条目 = 集合内存在该前缀下文件的
  去重目录名），目录先行、名称不分大小写升序；忽略项子项按同名归并
  （全忽略目录为目录条目、忽略文件为文件条目，标 ``hidden: true``）；
- git 属性：每条目单飞 ``git log -1``（目录条目传目录路径，git 自动取目录
  下最近提交；忽略项路径无提交 → null）；整仓最近提交与分支名仅根目录查询附带；
- 内容通道：256 KiB 截断、前 8 KiB 含 NUL 判二进制、README 判定链。

安全约束：``resolve_relative`` 是全部通道共用的 containment 单点
（URL 解码后的 relpath → resolve → is_relative_to 校验），越界/绝对路径/
``..`` / ``.git`` 内路径一律抛 ``PathEscape``，由路由层转 400 泛化文案。
"""

from __future__ import annotations

import codecs
import logging
import re
import subprocess
import threading
import time
from pathlib import Path

logger = logging.getLogger("fenixd.dashboard.data.project_files")

# 目录条目数上限（design D3）：超出截断，响应附 truncated_count
MAX_DIR_ENTRIES = 200
# 文本内容截断上限（bytes，design D2）
CONTENT_LIMIT_BYTES = 256 * 1024
# 二进制判定窗口：前 8 KiB 含 NUL 字节 → binary（design D4）
BINARY_SNIFF_BYTES = 8192
# 子进程超时（秒）：ls-files 在大仓也是亚秒级，15s 已是极宽上界
_GIT_TIMEOUT_SECONDS = 15

# 下载分块大小（design D4）
DOWNLOAD_CHUNK_BYTES = 64 * 1024

# 图片内联通道（project-home-tab 增强 2026-11-10）：扩展名 → Content-Type
# 白名单。raw 通道（_api_project_files_raw）仅服务此集合，供前端 <img>
# 直显；svg 因可内嵌 <script> 由路由层追加 CSP sandbox 防线。
IMAGE_INLINE_TYPES: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".ico": "image/x-icon",
    ".avif": "image/avif",
    ".svg": "image/svg+xml",
}


def image_content_type(abs_path: Path) -> str | None:
    """按扩展名（不分大小写）返回图片 Content-Type；非白名单返回 None。"""
    return IMAGE_INLINE_TYPES.get(abs_path.suffix.lower())


class PathEscape(Exception):
    """路径越界（绝对路径 / ``..`` / symlink 逃逸 / ``.git`` 内路径）。

    路由层捕获后统一回 400 泛化文案（响应体不含内部路径细节）。
    """


# ── git 子进程底座 ────────────────────────────────────────────────────

def _git_run(root: Path, args: list[str]) -> subprocess.CompletedProcess:
    """在项目根执行只读 git 命令（显式 UTF-8 解码，同 architecture_routes
    ``_repo_head`` 先例：text=True 缺省按 locale 解码，LC_ALL=C 环境下非
    ASCII 提交信息会 UnicodeDecodeError）。"""
    return subprocess.run(
        ["git", *args],
        cwd=str(root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=_GIT_TIMEOUT_SECONDS,
    )


def _inside_work_tree(root: Path) -> bool:
    """``git rev-parse --is-inside-work-tree`` 复核（任务 1.1）：命令失败
    / 空输出歧义时区分「非 git 目录」与「git 仓但集合查询异常」。"""
    try:
        proc = _git_run(root, ["rev-parse", "--is-inside-work-tree"])
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0 and (proc.stdout or "").strip() == "true"


# ── 文件集合单源（任务 1.1）──────────────────────────────────────────

# 进程内缓存：{root_str: (index_mtime | None, cached_at, files)}。
# `.git/index` mtime 变化即失效（提交/暂存必翻 mtime），mtime 缺席（空仓
# 无 index、裸布局异常）时靠 TTL 窗口兜底。ThreadingHTTPServer 多工作线程
# 并发读，最坏竞态是多算一次子进程（写覆盖为等值集合），无正确性风险。
_LS_FILES_CACHE_TTL = 30.0
_LS_FILES_CACHE: dict[str, tuple[float | None, float, list[str]]] = {}
_LS_FILES_CACHE_LOCK = threading.Lock()


def _index_mtime(root: Path) -> float | None:
    try:
        return (root / ".git" / "index").stat().st_mtime
    except OSError:
        return None


def visible_files(root: Path) -> list[str] | None:
    """git 可见文件集合全集（仓库根相对路径列表）。

    非 git 目录（git 命令不可用 / 不在工作树内）返回 ``None``——调用方
    据此置 ``non_git`` 标记。空仓（init 无提交）返回空列表而非 None：
    ``ls-files`` 正常成功、``--others`` 仍可列出未跟踪文件，属 git 项目。
    """
    key = str(root)
    mtime = _index_mtime(root)
    now = time.monotonic()
    with _LS_FILES_CACHE_LOCK:
        hit = _LS_FILES_CACHE.get(key)
        if hit is not None:
            cached_mtime, cached_at, cached_files = hit
            fresh = now - cached_at < _LS_FILES_CACHE_TTL
            same_rev = mtime is not None and cached_mtime == mtime
            both_stale = mtime is None and cached_mtime is None
            if fresh and (same_rev or both_stale):
                return cached_files

    try:
        proc = _git_run(
            root, ["ls-files", "-z", "--cached", "--others", "--exclude-standard"]
        )
    except (OSError, subprocess.SubprocessError):
        proc = None
    if proc is None or proc.returncode != 0:
        # 空输出/失败歧义复核（任务 1.1）：仍在工作树内视为 git 仓（暂无
        # 可见文件），复核失败判非 git
        return [] if _inside_work_tree(root) else None

    # -z：NUL 分隔的原始路径（不分行）——缺省按行输出会对非 ASCII 路径启用
    # core.quotePath 八进制引号形态（"\350\257\264.md"），集合整体失真
    files = [line for line in (proc.stdout or "").split("\x00") if line]
    with _LS_FILES_CACHE_LOCK:
        _LS_FILES_CACHE[key] = (mtime, time.monotonic(), files)
    return files


# ── 忽略项通道（2026-11-11 增强：目录列表 hidden 条目）───────────────

# 忽略项缓存 TTL（秒）：.gitignore 变化与新增未跟踪文件不挪 .git/index
# mtime，mtime 失效判据对此通道无效，退化为纯 TTL（30s 内的滞后对浏览
# 视图无害，与 visible_files 同量级）。
_IGNORED_CACHE_TTL = 30.0
# 容量上限（对齐 config_admin._EFFECTIVE_CONFIG_CACHE 治理形态）：键含前端
# 目录导航的任意子目录（ignored_entries_scoped 的 rel_dir 维度），TTL 命中
# 判定只读不逐出、过期条目滞留字典，长驻 daemon 下自动化轮询/爬览目录时
# 缓存无界单调增长；超限逐出最早写入条目（dict 保序 FIFO），str 与 tuple
# 两类键统一生效。
_IGNORED_CACHE_MAX = 512
_IGNORED_CACHE: dict[str | tuple[str, str], tuple[float, list[str]]] = {}
_IGNORED_CACHE_LOCK = threading.Lock()


def ignored_entries(root: Path) -> list[str] | None:
    """git 忽略项全集（仓库根相对路径；``--directory`` 折叠形态）。

    ``git ls-files --others --ignored --exclude-standard --directory``：
    全忽略目录折叠为 ``dir/`` 单条（尾斜杠标记）、忽略文件按实际路径逐条
    输出；``.git`` 永不出现。非 git 目录或命令失败返回 ``None``——调用方
    据此跳过 hidden 合并（主列表不受影响，忽略项是增强非依赖）。
    """
    key = str(root)
    now = time.monotonic()
    with _IGNORED_CACHE_LOCK:
        hit = _IGNORED_CACHE.get(key)
        if hit is not None and now - hit[0] < _IGNORED_CACHE_TTL:
            return hit[1]

    try:
        proc = _git_run(
            root,
            ["ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory"],
        )
    except (OSError, subprocess.SubprocessError):
        proc = None
    if proc is None or proc.returncode != 0:
        return None
    # -z 同 visible_files：禁用 core.quotePath 八进制引号形态
    entries = [line for line in (proc.stdout or "").split("\x00") if line]
    with _IGNORED_CACHE_LOCK:
        if len(_IGNORED_CACHE) >= _IGNORED_CACHE_MAX:
            # [fenix-ignore:1be6733d6a37] pop 段在 _IGNORED_CACHE_LOCK 锁内执行、全部读写均持锁，
            # 不存在并发插入扩容前提（先例 runs/quality_gates/config_admin 逐出段均无锁，类比不成立）
            _IGNORED_CACHE.pop(next(iter(_IGNORED_CACHE)), None)
        _IGNORED_CACHE[key] = (time.monotonic(), entries)
    return entries


def ignored_children(entries: list[str], rel_dir: str) -> list[str]:
    """在忽略项全集上提取 rel_dir 直接子项名（纯函数，可独立单测）。

    返回名字列表：全忽略目录带尾斜杠（``node_modules/``）、忽略文件为裸名。
    去重 + 名称不分大小写升序。根目录（rel_dir 空串）取全集首段。
    """
    prefix = f"{rel_dir}/" if rel_dir else ""
    children: set[str] = set()
    for entry in entries:
        if prefix:
            if not entry.startswith(prefix):
                continue
            rest = entry[len(prefix):]
        else:
            rest = entry
        if not rest:
            continue
        slash = rest.find("/")
        if slash >= 0:
            children.add(rest[:slash] + "/")
        else:
            children.add(rest)
    return sorted(children, key=str.lower)


def ignored_entries_scoped(root: Path, rel_dir: str) -> list[str] | None:
    """纯忽略目录的下一层扫描（2026-11-11）。

    根级流经 ``--directory`` 折叠后，被整目录忽略的深层内容不可见
    （如 ``node_modules/`` 折叠后拿不到 ``pkg/``）——导航进入这类目录时按
    目录 scope（pathspec ``:(literal)<rel_dir>/``，literal magic 禁 glob
    解释——目录名可合法含 ``* ? [ ]`` 等元字符，默认 pathspec 语法会错位
    匹配；目录前缀形态天然匹配该目录下全部条目）再扫一层。注意 scope 扫描不能带
    ``--directory``：git 对整体忽略的目录恒折叠为 ``dir/`` 单条，pathspec
    指到目录内部也无效；去掉该旗标后输出递归文件明细，交
    ``ignored_children`` 取直接子项（深层目录自然归并为 ``child/``）。
    输出为仓库根相对路径。同 ``ignored_entries`` 走纯 TTL 缓存（键带
    rel_dir）；失败返回 None 静默跳过。
    """
    # 元组键（str 键与 tuple 键恒不相等）：拼 ``root::rel_dir`` 字符串键
    # 会与根路径自身含 ``::`` 的 plain 键（ignored_entries 的 str(root)）
    # 碰撞，两语义不同的忽略项集合互相覆盖串用缓存。
    key = (str(root), rel_dir)
    now = time.monotonic()
    with _IGNORED_CACHE_LOCK:
        hit = _IGNORED_CACHE.get(key)
        if hit is not None and now - hit[0] < _IGNORED_CACHE_TTL:
            return hit[1]

    try:
        proc = _git_run(
            root,
            ["ls-files", "-z", "--others", "--ignored", "--exclude-standard",
             "--", f":(literal){rel_dir}/"],
        )
    except (OSError, subprocess.SubprocessError):
        proc = None
    if proc is None or proc.returncode != 0:
        return None
    entries = [line for line in (proc.stdout or "").split("\x00") if line]
    with _IGNORED_CACHE_LOCK:
        if len(_IGNORED_CACHE) >= _IGNORED_CACHE_MAX:
            # [fenix-ignore:0b3accb0243a] 同上型：scoped 写入口逐出段同持 _IGNORED_CACHE_LOCK，
            # 锁内无并发插入扩容前提，RuntimeError 不可达
            _IGNORED_CACHE.pop(next(iter(_IGNORED_CACHE)), None)
        _IGNORED_CACHE[key] = (time.monotonic(), entries)
    return entries


# ── 路径安全（任务 1.2）──────────────────────────────────────────────

def resolve_relative(root: Path, relpath: str) -> Path:
    """containment 单点：relpath（HTTP 层 parse_qs 已完成 URL 解码——路由
    表下发的 query 值是解码后形态，此处 MUST NOT 二次 unquote，否则文件名
    真含 ``%2F`` 的合法场景被误拆）解析为项目根内的绝对路径。

    - 绝对路径（POSIX ``/`` 或 Windows 盘符形态）直接拒绝；
    - ``Path.resolve()`` 消化 ``..`` 与 symlink 后仍须位于项目根内
      （is_relative_to），越界抛 ``PathEscape``；
    - 畸形字节（URL 解码出的嵌入式 NUL / 非 UTF-8 代理字符）使 ``resolve()``
      抛 ValueError 族（UnicodeEncodeError 亦属之），与 OSError 一并收敛为
      ``PathEscape``（路由层统一转 400，避免穿透成 500）；
    - ``.git`` 全链路排除：解析后相对项目根的任意路径分量恰为 ``.git``
      （根级 ``.git`` 本身——worktree 布局下它是文件同样命中；嵌套仓库 /
      子模块的 ``.git`` 目录或文件）抛 ``PathEscape``；``.gitignore`` /
      ``.github`` 等仅前缀含 ``.git`` 的合法名不受影响。
    """
    if not relpath:
        return root.resolve()
    if relpath.startswith("/") or relpath.startswith("\\") or re.match(
        r"^[A-Za-z]:[/\\]", relpath
    ):
        # 含 Windows 盘符形态（如 C:/x、C:\x）：与 POSIX 绝对路径同一拒绝口径
        raise PathEscape("absolute path")
    try:
        resolved_root = root.resolve()
        candidate = (resolved_root / relpath).resolve()
    except (OSError, ValueError) as exc:
        raise PathEscape(f"unresolvable path: {type(exc).__name__}") from exc
    if not candidate.is_relative_to(resolved_root):
        raise PathEscape("escapes project root")
    # .git 防线按路径分量判：相对项目根的任意分量恰为 ``.git`` 即拦截，
    # 覆盖根级 ``.git`` 与任意层级的嵌套仓库 / 子模块 ``.git``（目录或
    # 文件）；``.gitignore`` / ``.github`` 等仅含 ``.git`` 前缀的合法名
    # 不受影响。分量比较大小写不敏感：resolve() 不归一化大小写，
    # case-insensitive 文件系统（macOS APFS / Windows NTFS）上
    # ``.GIT/config`` 分量仍是 ``.GIT``，精确等值判定会放行却命中真实
    # git 目录；Linux 大小写敏感部署下行为不变。
    if any(p.lower() == ".git" for p in candidate.relative_to(resolved_root).parts):
        raise PathEscape(".git path")
    return candidate


def is_known_path(files: list[str], rel_dir: str) -> bool:
    """list 通道集合校验（任务 1.2 双保险）：rel_dir 必须是集合内的文件
    或某条目路径的前缀目录。根目录（空串）恒真。"""
    if rel_dir == "":
        return True
    prefix = rel_dir + "/"
    return any(f == rel_dir or f.startswith(prefix) for f in files)


# ── 目录条目构建（任务 1.1）──────────────────────────────────────────

def build_entries(
    files: list[str], rel_dir: str, hidden_names: list[str] | None = None
) -> tuple[list[dict], int]:
    """在文件集合上做前缀分组，构建目录条目列表。

    目录条目 = 集合内存在该前缀下文件的去重首段目录名；目录先行、同类型
    名称不分大小写升序。``hidden_names``（ignored_children 产物，目录带
    尾斜杠）按名归并进同序：同名已可见（部分忽略的混合目录等）以可见
    为准不标 hidden；纯忽略目录/文件为 ``hidden: true`` 条目。超出
    ``MAX_DIR_ENTRIES`` 截断（目录优先列），返回 ``(entries, truncated_count)``。
    """
    prefix = f"{rel_dir}/" if rel_dir else ""
    dir_names: set[str] = set()
    file_names: list[str] = []
    for f in files:
        if prefix:
            if not f.startswith(prefix):
                continue
            rest = f[len(prefix):]
        else:
            rest = f
        if not rest:
            continue
        slash = rest.find("/")
        if slash >= 0:
            dir_names.add(rest[:slash])
        else:
            file_names.append(rest)

    # 忽略项归并（2026-11-11 增强）：同名可见优先（混合目录不标灰），纯
    # 忽略项补入对应类目。
    hidden_set: set[str] = set()
    for name in hidden_names or []:
        is_dir = name.endswith("/")
        plain = name[:-1] if is_dir else name
        if plain in dir_names or plain in file_names:
            continue  # 同名可见（混合内容目录）：保持可见形态，不标 hidden
        if is_dir:
            dir_names.add(plain)
        else:
            file_names.append(plain)
        hidden_set.add(plain)

    dirs_sorted = sorted(dir_names, key=str.lower)
    files_sorted = sorted(file_names, key=str.lower)
    ordered = dirs_sorted + files_sorted
    total = len(ordered)
    truncated = max(0, total - MAX_DIR_ENTRIES)
    if truncated:
        ordered = ordered[:MAX_DIR_ENTRIES]
    dir_boundary = len(dirs_sorted)
    entries = [
        {
            "name": name,
            "dir": i < dir_boundary,
            "hidden": name in hidden_set,
            "last_commit": None,
        }
        for i, name in enumerate(ordered)
    ]
    return entries, truncated


# ── git 属性（任务 1.3）──────────────────────────────────────────────

def _run_git_log(root: Path, fmt: str, path: str | None = None) -> str | None:
    """``git log -1 --format=<fmt>``（path 在场时以 ``-- <path>`` 限定
    pathspec；整仓查询（latest_commit）不带 path——``-- HEAD`` 会把 HEAD
    当 pathspec 致查询恒空）。"""
    args = ["log", "-1", f"--format={fmt}"]
    if path is not None:
        args += ["--", path]
    try:
        proc = _git_run(root, args)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    line = (proc.stdout or "").strip()
    return line or None


def entry_commit(root: Path, rel_path: str) -> dict | None:
    """单条目最近提交（任务 1.3 单飞 ``git log -1``；目录条目传目录路径，
    git 自动取该目录下最近一次提交）。无提交历史/命令失败 → None。

    字段分隔用 git 占位符 ``%x00``（format 传字面占位符，git 在 stdout 输出
    真 NUL，与 visible_files 的 ``-z`` 通道同款；字面 NUL 进不了 execve
    参数，占位符是唯一写法）而非 ``\\x1f``：提交标题自身可合法含该控制
    字符，用它切分会在标题内提前截断、time 字段被污染。输出面（subject
    恒不含 NUL）前提已核实（code-review item 6f4c38314cee）：写路径
    commit_tree_extended 显式拒绝消息含 NUL 的提交（commit.c "a NUL byte
    in commit log message not allowed."，本机 git 2.54.0 二进制 strings
    实证在位），正常通道产不出 subject 含 NUL 的提交；即便 commit 对象
    被 ``hash-object`` 绕过手工伪造，%s 的提取（pretty.c
    format_subject/get_one_line）在 NUL 字节处截断且不把该字节计入输出
    长度，NUL 到不了 stdout——字段切分仍无歧义，最坏仅伪造 subject 的
    显示被截断（fsck 亦判此类对象 body 损坏）。"""
    # pathspec literal magic（code-review item 973c539ccea5）：合法文件名可含
    # ``* ? [ ]`` 等 glob 元字符，缺省 pathspec 按 fnmatch 通配解释会错位匹配
    # （``report[draft].md`` 的 ``[draft]`` 被当字符类匹配不到自身 → last_commit
    # None；名为 ``*`` 则匹配全仓 → 取回无关的整仓最近提交）——与
    # ignored_entries_scoped 的 ``:(literal)`` 口径对齐；latest_commit 不带
    # path 不受影响。
    line = _run_git_log(root, "%h%x00%s%x00%aI", f":(literal){rel_path}")
    if line is None:
        return None
    parts = line.split("\x00", 2)
    if len(parts) < 3:
        return None
    return {"hash": parts[0], "message": parts[1], "time": parts[2]}


def latest_commit(root: Path) -> dict | None:
    """整仓最近一次提交（任务 1.3，仅根目录查询附带）。

    字段分隔与 entry_commit 同款用 ``%x00`` 占位符：作者名同为 git
    自由文本字段（git 不校验控制字符），``\\x1f`` 可被作者名合法包含，
    用它切分会在名字内提前截断、hash/time 字段错位污染。"""
    line = _run_git_log(root, "%an%x00%h%x00%aI")
    if line is None:
        return None
    parts = line.split("\x00", 2)
    if len(parts) < 3:
        return None
    return {"author": parts[0], "hash": parts[1], "time": parts[2]}


def branch_name(root: Path) -> str | None:
    """当前分支名（任务 1.3）：``git rev-parse --abbrev-ref HEAD``；
    detached HEAD（输出字面 ``HEAD``）回退短 hash。空仓（无 HEAD）→ None。"""
    try:
        proc = _git_run(root, ["rev-parse", "--abbrev-ref", "HEAD"])
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    name = (proc.stdout or "").strip()
    if name != "HEAD":
        return name or None
    try:
        short = _git_run(root, ["rev-parse", "--short", "HEAD"])
    except (OSError, subprocess.SubprocessError):
        return None
    if short.returncode != 0:
        return None
    return (short.stdout or "").strip() or None


# ── 内容通道与 README（任务 1.4）─────────────────────────────────────

def decode_text_capped(
    raw: bytes, limit: int = CONTENT_LIMIT_BYTES, *, errors: str = "strict"
) -> tuple[str, bool]:
    """截断 + UTF-8 解码共用助手（code-review item 0fc95fab8437）。

    本模块 file_content 与 evolution_items（analysis_md 内存切片、草稿文件
    LIMIT+1 读取）三处同契约实现的单点收敛：``raw`` 超过 ``limit`` 字节即
    截断并附 ``truncated`` 标记。切点可能落在多字节 UTF-8 序列中间——截断
    分支用 codecs 增量解码器且不 flush，把切点处不完整的尾部序列留在缓冲
    丢弃（MUST NOT 切出半个字符）；解码策略经 ``errors`` 单点收敛：

    - ``strict``（默认）：中段真坏字节抛 ``UnicodeDecodeError``，由调用方
      按各自口径处理（evolution 草稿读取转不可读空态；analysis_md 是合法
      str 的编码产物，不存在中段坏字节）；
    - ``replace``：中段真坏字节渲染 U+FFFD（file_content 既有宽容口径，
      截断行为差异仅在切点尾部不再产出替换符）。

    非截断分支为普通 ``bytes.decode``（读到 EOF 无切点问题）。返回
    ``(content, truncated)``。
    """
    truncated = len(raw) > limit
    if truncated:
        raw = raw[:limit]
        # final=False：尾部不完整序列留在解码器缓冲不 flush，即丢弃
        content = codecs.getincrementaldecoder("utf-8")(errors).decode(raw)
    else:
        content = raw.decode("utf-8", errors=errors)
    return content, truncated


def readme_name(files: list[str]) -> str | None:
    """README 判定链（任务 1.4）：README.md → readme.md，按 git 可见集合
    判定（与列表边界一致——gitignored README 不在列表也不渲染盒）。
    仅根目录查询时由调用方附带。"""
    for cand in ("README.md", "readme.md"):
        if cand in files:
            return cand
    return None


def file_content(abs_path: Path) -> dict:
    """内容通道（任务 1.4）：文本读至 256 KiB 截断（truncated 标记 +
    行数/字节数）；二进制（前 8 KiB 含 NUL）置 ``binary=true`` 不带 content。

    调用方（路由层）已保证 abs_path 存在且为文件；读取竞态（并发删除）
    的 OSError 上抛由路由层转 404。bytes 字段恒为 stat 实值（截断时也是
    文件总字节数，前端「N 行 · x KB」按实值展示）。
    """
    size = abs_path.stat().st_size
    with abs_path.open("rb") as f:
        head = f.read(BINARY_SNIFF_BYTES)
    if b"\x00" in head:
        return {
            "content": None, "lines": 0, "bytes": size,
            "truncated": False, "binary": True,
        }
    with abs_path.open("rb") as f:
        raw = f.read(CONTENT_LIMIT_BYTES + 1)
    # 截断解码走共享助手（code-review item 0fc95fab8437 / aa78b1edb178）：
    # 与 evolution_items 同契约单点实现，切点尾部不完整序列丢弃而非渲染
    # U+FFFD；中段真坏字节仍 replace 宽容渲染（既有口径不变）
    text, truncated = decode_text_capped(raw, errors="replace")
    return {
        "content": text,
        "lines": len(text.splitlines()),
        "bytes": size,
        "truncated": truncated,
        "binary": False,
    }


# ── list 通道组装 ─────────────────────────────────────────────────────

def list_directory(root: Path, rel_dir: str) -> dict:
    """目录列表响应体（design D2 契约）：``{branch, latest, entries,
    readme, non_git}``（+ 可选 ``truncated_count``）。

    非 git 项目：``non_git=true``、entries 空、branch/latest/readme 全
    null。latest/readme 仅根目录查询（rel_dir 为空串）附带。文件条目附
    ``bytes``（os.stat 实际大小；目录/读取失败为 None——目录尺寸需递归
    汇总，前端以「目录」文案呈现，不做伪尺寸）。每条目附 ``hidden``
    （2026-11-11 增强）：纯忽略目录/文件为 true（前端灰色字体），同名
    可见条目恒 false；忽略项通道失败时静默跳过合并（主列表不受影响）。
    """
    files = visible_files(root)
    if files is None:
        return {
            "branch": None, "latest": None, "entries": [],
            "readme": None, "non_git": True,
        }
    is_root = rel_dir == ""
    ignored = ignored_entries(root)
    hidden_children = ignored_children(ignored, rel_dir) if ignored is not None else []
    if not hidden_children and rel_dir and not any(
        f.startswith(f"{rel_dir}/") for f in files
    ):
        # 纯忽略目录（不在可见集合）：根级流已折叠拿不到深层子项，
        # 按目录 scope 再扫一层（2026-11-11）
        scoped = ignored_entries_scoped(root, rel_dir)
        if scoped is not None:
            hidden_children = ignored_children(scoped, rel_dir)
    entries, truncated = build_entries(files, rel_dir, hidden_children)
    # [fenix-ignore:b73cc3db9cd4] 单飞为注释明示的有意设计，批量化改造涉及 git 调用契约变化，超出本批最小改动边界
    for entry in entries:
        entry["last_commit"] = entry_commit(
            root, f"{rel_dir}/{entry['name']}" if rel_dir else entry["name"]
        )
        if entry["dir"]:
            entry["bytes"] = None
        else:
            abs_path = root / rel_dir / entry["name"] if rel_dir else root / entry["name"]
            try:
                entry["bytes"] = abs_path.stat().st_size
            except OSError:
                entry["bytes"] = None
    payload: dict = {
        "branch": branch_name(root),
        "latest": latest_commit(root) if is_root else None,
        "entries": entries,
        "readme": readme_name(files) if is_root else None,
        "non_git": False,
    }
    if truncated:
        payload["truncated_count"] = truncated
    return payload
