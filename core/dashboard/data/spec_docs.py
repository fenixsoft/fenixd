"""core.dashboard.data.spec_docs — SPEC 文档读取（spec_docs 组）。

refactor-dashboard-data-module D3 分组：本模块承载 SPEC 文档/场景职责域。
resolve_spec_dir / 文档白名单 / 场景计数与生成进度。
"""

import json
import re
import threading
import time
from pathlib import Path

import yaml

# 文档查看通道 256 KiB 字节上限截断契约（与 project_files / evolution_items
# 同契约单点对齐，code-review item d48927182a54）
from .project_files import CONTENT_LIMIT_BYTES, decode_text_capped

# kebab-case：小写字母/数字开头，仅含小写字母/数字/连字符（防御路径穿越）
# 注意：本正则是**读侧**白名单，目的是防路径穿越（点/斜杠均被排除），宽于
# core/spec_gen.py 的 kebab-case 权威**创建**口径 ^[a-z][a-z0-9]*(-[a-z0-9]+)*$
# （复制见 core/signals.py，两处要求字面同步）——写侧产生不了的形态
# （数字开头如 ``1abc``、连续/尾随连字符如 ``a--b``/``abc-``）在此也能命中
# 活跃/归档目录解析。非同一口径，勿混同维护。
_SPEC_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*\Z")
# doc 白名单：仅允许读取这些核心设计文档（tasks.md 与 proposal.md 同目录）
_SPEC_DOC_WHITELIST = ("proposal", "design", "tasks", "verification", "scenarios")


# ── 归档清单 memo（resolve_spec_dir 热路径，2026-10-15 性能诊断） ──────────
# resolve_spec_dir 对活跃目录缺失的 spec 逐个全量 iterdir 归档根；/api/specs
# 每请求对全部归档 spec 调用一次（生产 416 归档目录 × ~404 无活跃目录 spec ≈
# 每请求 ~17.8 万次 stat，服务端 2.7s 的主体）。归档根的直接子项只在三类写入
# 时变化：正常归档落盘 / 软删除墓碑新增 / 归档回退搬动——三者都是**子目录
# 增删**，必翻 nlink（目录 nlink = 2 + 直接子目录数，stat 免费拿到），mtime/
# size 同刻碰撞（Linux 目录时间戳为 jiffy 级粗时钟）也兜得住。失效键 = 根
# 目录 (mtime_ns, size, nlink) + TTL：命中路径只剩每 spec 一次根目录 stat，
# 无需侵入归档动作做事件钩子。键全等而内容仍变仅剩「根内等长改名」一角
# （框架写入口不产生），由 TTL 把最坏陈旧窗口压到秒级。进程级共享（dashboard
# 摘要索引 / 详情签名 / 文档读取同进程消费），按归档根绝对路径分键；键数以
# 项目根数为界（生产个位数），内存量级每键数百个 Path，无需上限治理。
_ARCHIVE_LIST_TTL = 1.0  # 秒；同刻时间戳碰撞的兜底陈旧窗口
_ARCHIVE_LIST_CACHE: dict = {}  # archive_root 路径串 -> (根目录签名, (Path 子目录…), 构建时刻 monotonic)
_ARCHIVE_LIST_LOCK = threading.Lock()


def _stat_sig(path: Path):
    """目录失效签名 (mtime_ns, size, nlink)；缺失/不可 stat 返回 None。

    与 summary._stat_sig 同源约定加 nlink 位（不跨组引用下划线私有名，本地
    同形复制）：nlink 覆盖「同刻批量归档/删除」下 mtime+size 双双不翻转的
    粗时钟碰撞面，子目录增删必变 nlink。
    """
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_nlink)


def _archive_dir_entries(archive_root: Path) -> tuple:
    """归档根的直接子目录清单（签名 + TTL 失效 memo）。

    返回共享缓存 tuple：不可变类型即「调用方只读」契约的结构保证（tuple
    迭代成本与 list 等同），调用方只读遍历。命中条件 = 根目录签名全等且
    缓存未过 TTL（TTL 只兜根内改名的同刻碰撞角，常规写入口经 nlink/mtime
    即时失效）。根目录 stat 失败（竞态消失等）不读写缓存，本调用退化为
    现扫空表，与无缓存行为一致。
    """
    sig = _stat_sig(archive_root)
    key = str(archive_root)
    now = time.monotonic()
    if sig is not None:
        with _ARCHIVE_LIST_LOCK:
            hit = _ARCHIVE_LIST_CACHE.get(key)
            if (
                hit is not None
                and hit[0] == sig
                and now - hit[2] < _ARCHIVE_LIST_TTL
            ):
                return hit[1]
    try:
        entries = tuple(d for d in archive_root.iterdir() if d.is_dir())
    except OSError:
        return ()
    if sig is not None:
        with _ARCHIVE_LIST_LOCK:
            _ARCHIVE_LIST_CACHE[key] = (sig, entries, now)
    return entries


# ── SPEC 文档读取（proposal.md / design.md，add-spec-doc-buttons） ──


def _spec_dir_symlink_escape(d: Path, project_root) -> bool:
    """SPEC 目录条目（活跃/归档根的单组件直接子项）是否为指外符号链接。

    code-review item 2a4c099f552a：resolve_spec_dir 的候选均为 changes/
    archive 根的直接子项——条目为真实目录时其 resolve() 即
    ``resolve(根)/name``（name 过 _SPEC_NAME_RE 或来自 iterdir，恒为单
    组件，无 ``..``/``/``），天然落在根内，无需比对（热路径 /api/specs
    每 spec 一次本判定，零额外 resolve 开销，口径同模块头归档 memo 的
    性能纪律）；唯一越界通道是条目本身被符号链接替换——此时文件级越界
    校验（get_spec_doc：``target vs spec_dir.resolve()``）因两侧同被
    resolve 到根外而恒通过，白名单文档名可从仓库外读回。故仅对符号链接
    条目做 resolve 后越界比对（根同侧 resolve，``spec/`` 树整体合法搬迁
    为符号链接的形态不误伤）；探测/resolve 失败按越界 fail-closed（调用
    方降级形态即既有「无命中」口径，同 item 986e87b0f182 的读侧纪律）。
    """
    try:
        if not d.is_symlink():
            return False
        rd = d.resolve()
        roots = (
            (Path(project_root) / "spec" / "changes").resolve(),
            (Path(project_root) / "spec" / "archive").resolve(),
        )
    except (OSError, ValueError, RuntimeError):
        return True
    return not any(rd.is_relative_to(r) for r in roots)


def resolve_spec_dir(project_root, spec) -> Path | None:
    """解析 SPEC 目录：活跃优先，归档回退（fix-archived-spec-doc-readback D1）。

    1. spec 不匹配 ``_SPEC_NAME_RE`` → 返回 None（kebab-case 白名单天然排除
       ``..``/``/``，此处校验同时强化 parse_tasks 的健壮性）
    2. ``spec/changes/<spec>`` 为目录 → 返回活跃目录（活跃优先，既有行为不变）
    3. 否则查 ``spec/archive/``：目录名 → 基名候选分组单源
       _archive_candidate_pairs（日期前缀剥取 + 尾部数字后缀剥除 + 软删除
       墓碑按全等名登记不进 exact 集；与原按名正则
       ``^\\d{4}-\\d{2}-\\d{2}-{re.escape(spec)}(-\\d+)*$`` 同一命中集），
       spec 名下取用走 _latest_candidate：**全等目录名（剥日期前缀后与
       spec 全等）优先**，同层 ``sorted()[-1]`` 兜底（字典序最大 = 日期
       最新/后缀最大）
    4. 无命中 → None；活跃/归档条目本身为指外符号链接时同样按无命中降级
       （_spec_dir_symlink_escape，item 2a4c099f552a：目录自身被符号链接
       替换到根外时文件级越界校验恒通过，读侧在解析源头收口）

    与 evolution.resolve_accepted_spec_dir 的取舍差异（code-review item
    ff739784add1）：归档下软删除墓碑目录（``archive/<spec>`` 全等形态）与
    日期全等目录并存时，evolution 对墓碑**无条件优先**返回；本函数墓碑不
    参与 exact 优先集（exact_pattern 只匹配日期前缀全等形态），仅当无任何
    exact（日期全等）命中时才与日期候选同层进入 sorted 兜底，且因字典序
    （字母 > 数字）通常压过日期前缀候选而胜出（仅 spec 名以数字开头的
    极端命名才可能被日期目录压过）——存在日期全等命中并存时本函数解析
    到日期最新的全等归档目录，evolution 解析到墓碑。理由：本模块服务
    文档读取回退，日期全等目录是该 spec 最后一次正规归档、文档最完整；
    evolution 以条目 spec_name 为权威做知识溯源，软删除终态墓碑即其权威
    位置。该墓碑取舍已随解析/取用规则单源进 _archive_candidate_pairs /
    _latest_candidate，不再有「两处只改其一」的读取漂移面
    （code-review item 60b5d65f546d）。
    """
    if not isinstance(spec, str) or not _SPEC_NAME_RE.match(spec):
        return None
    active = Path(project_root) / "spec" / "changes" / spec
    try:
        if active.is_dir() and not _spec_dir_symlink_escape(active, project_root):
            return active
    except OSError:
        # 入口探测 OSError 守卫（item 986e87b0f182）：pathlib 的 is_dir/exists
        # 只吞存在性 errno（ENOENT/ENOTDIR 等），EACCES/EIO（权限收紧、挂载
        # 抖动）会上抛击穿读侧 fail-open 契约——count_scenarios 对本函数的
        # 调用位于其自身 try 块之外，summary 摘要链无自兜底。探测失败按
        # 「无命中」降级，落归档回退（口径同 _archive_dir_entries 的 iterdir
        # 失败退空表）。
        pass
    archive_root = Path(project_root) / "spec" / "archive"
    try:
        if not archive_root.is_dir():
            return None
    except OSError:
        # 同上守卫（item 986e87b0f182）：归档根探测失败等价无归档命中
        return None
    # 归档根清单走签名失效 memo（模块头注释）：签名未变零 iterdir，不再
    # 每 spec 全量扫描归档根。遍历失败（IO/权限等）等价无归档命中，与
    # _read_spec_scenarios 兜底口径一致（_archive_dir_entries 内处理）。
    # 候选分组与 exact 判定单源 _archive_candidate_pairs：spec 名下的
    # 日期/后缀候选即原按名正则命中的同一目录集合。
    pairs = _archive_candidates_cached(archive_root).get(spec, [])
    # 软删除墓碑形态（soft_delete_spec 的 ``<spec>-<Unix秒>`` 命名同样落
    # archive/）：目录名与 spec 名**全等**即命中——知识溯源链接以归档目录名
    # 剥日期前缀引用软删除 SPEC（无日期可剥，名字原样传入）。spec 已过
    # kebab-case 白名单（无 ``/``/``..``），路径拼接安全；全等比较无前缀
    # 歧义（``evo-foo`` 不会误命中 ``evo-foo-<ts>``）。按路径直构探测而非
    # 只依赖助手名册：spec 名自带日期前缀的极端形态会被日期分支吞掉登记，
    # 直构通道不漏；与名册重复登记无害（取用 sorted 取最大）。
    tombstone = archive_root / spec
    try:
        extra = [tombstone] if tombstone.is_dir() else []
    except OSError:
        # 同上守卫（item 986e87b0f182）：墓碑探测失败按无墓碑降级
        extra = []
    if not pairs and not extra:
        return None
    # exact 优先 + sorted 兜底的取用单源 _latest_candidate（全等目录名优先
    # 的归属歧义理由见其 docstring）
    winner = _latest_candidate(pairs, extra)
    if _spec_dir_symlink_escape(winner, project_root):
        # 胜出条目为指外符号链接：按无命中降级（fail-closed，不回退次优
        # 候选），item 2a4c099f552a。
        return None
    return winner


# ── SPEC 中文标题读取（add-spec-chinese-title D2/D3） ──────────────

# 签名缓存（对齐 core/spec_mode.py read_spec_mode 的 (path, mtime_ns, size)
# 有界缓存模式，specMode 模块头注释的已知窗口同款接受）：命中不重读文件与
# YAML 解析；写路径不维护显式失效（写后 mtime 已变，自然失效）。有界：超出
# 上限整体清空。缓存值含 None（「缺 title」也是有效读结果，归档 509 目录每
# 轮都要读，None 不入缓存会退化为每轮全量重读），命中判定用哨兵 get() 单次
# 原子查表（None 值不与缺失混淆；两步式 in+取值在并发 clear() 下可 KeyError，
# code-review item 0504070cb6f1）。
_SPEC_TITLE_CACHE: dict = {}
_SPEC_TITLE_CACHE_MAX = 2048
_SPEC_TITLE_CACHE_MISSING = object()  # 哨兵：get() 未命中，区别于缓存值 None


def _read_title_fields(yaml_path: Path) -> dict:
    """读单个 ``.spec.yaml`` 的 ``title`` 与 ``title_en`` 字段（签名缓存 + 容错）。

    add-locale-driven-artifacts-and-titles 3.1：同一份 yaml 只解析一次，两字段
    同批取出（缓存值从单字段改为双字段 dict，同一缓存键语义不变）。字段缺失 /
    值非非空字符串 / 文件缺失 / 解析失败一律返回 None 值，不抛异常。title/
    title_en 为去首尾空白后的非空字符串时返回该字符串（YAML plain scalar 常态
    无空白包裹，strip 仅兜手写尾部空白等形态）。
    """
    try:
        spec_dir = yaml_path.parent.resolve()
        if not yaml_path.resolve().is_relative_to(spec_dir):
            return {"title": None, "title_en": None}
    except (OSError, ValueError, RuntimeError):
        return {"title": None, "title_en": None}
    try:
        st = yaml_path.stat()
        key = (str(yaml_path.resolve()), st.st_mtime_ns, st.st_size)
    except OSError:
        # 与 spec_mode 同款：resolve() 罕见 FS 异常（ELOOP 等）退哨兵 None 键，
        # 本次只计算不读写缓存，保持读侧「不抛异常」契约与自愈性。
        key = None
    if key is not None:
        # 单次原子查表（哨兵比对）：in+取值两步之间另一线程可在缓存超限时
        # clear() 抹掉该键，KeyError 会穿透本函数违反读侧「不抛异常」契约。
        hit = _SPEC_TITLE_CACHE.get(key, _SPEC_TITLE_CACHE_MISSING)
        if hit is not _SPEC_TITLE_CACHE_MISSING:
            return hit
    fields: dict = {"title": None, "title_en": None}
    if yaml_path.is_file():
        try:
            data = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError):
            data = None
        if isinstance(data, dict):
            for field in ("title", "title_en"):
                raw = data.get(field)
                if isinstance(raw, str) and raw.strip():
                    fields[field] = raw.strip()
    if key is not None:
        if len(_SPEC_TITLE_CACHE) > _SPEC_TITLE_CACHE_MAX:
            _SPEC_TITLE_CACHE.clear()
        _SPEC_TITLE_CACHE[key] = fields
    return fields


def read_spec_titles(project_root, spec_name, archive_dirs: dict | None = None) -> dict:
    """读取 SPEC 双语标题（add-locale-driven-artifacts-and-titles 3.1）。

    返回 ``{"title": str|None, "title_en": str|None}``：活跃优先、归档回退、
    签名缓存与 ``read_spec_title`` 共用（同一次 yaml 解析）。

    活跃目录 ``spec/changes/<spec>`` 存在时只读活跃侧 ``.spec.yaml``（与
    resolve_spec_dir「活跃优先」同语义：活跃目录存在即整体覆盖同名归档目录）；
    缺失时归档回退——archive_dirs 提供调用方预建的名称→目录映射
    （archive_dir_map 单次扫描产物）则查表（/api/specs 索引路径，免 per-spec
    归档解析），缺省 None 走 resolve_spec_dir（详情页等低频路径）。

    字段缺失 / 文件缺失 / YAML 解析失败 / 非法 spec 名一律返回 None 值的
    dict（读侧容错，不抛异常），spec 名白名单与 resolve_spec_dir 同口径
    （_SPEC_NAME_RE 读侧防穿越白名单）。
    """
    spec_name = _validated_spec_name(spec_name)
    if spec_name is None:
        return {"title": None, "title_en": None}
    active = Path(project_root) / "spec" / "changes" / spec_name
    try:
        if active.is_dir() and not _spec_dir_symlink_escape(active, project_root):
            return _read_title_fields(active / ".spec.yaml")
    except OSError:
        # 入口探测 OSError 守卫（item 986e87b0f182）：EACCES/EIO 等非存在性
        # errno 上抛会击穿 docstring 明言的「读侧容错」契约，探测失败按无命中
        # 降级（_read_title_fields 自身读侧容错，正常不外抛）。
        return {"title": None, "title_en": None}
    if archive_dirs is not None:
        arc = archive_dirs.get(spec_name)
        if arc is None or _spec_dir_symlink_escape(Path(arc), project_root):
            return {"title": None, "title_en": None}
        return _read_title_fields(Path(arc) / ".spec.yaml")
    arc_dir = resolve_spec_dir(project_root, spec_name)
    if arc_dir is None:
        return {"title": None, "title_en": None}
    return _read_title_fields(arc_dir / ".spec.yaml")


def read_spec_title(project_root, spec_name, archive_dirs: dict | None = None) -> str | None:
    """读取 SPEC 主标题（add-locale-driven-artifacts-and-titles 3.1 薄包装）。

    语义与签名不变（返回 ``title`` 字段值，str | None）；内部委托
    ``read_spec_titles``（同一缓存键、同一次 yaml 解析），既有调用方
    （summary.py / promotion.py 等）零改动。
    """
    return read_spec_titles(project_root, spec_name, archive_dirs=archive_dirs)["title"]


# 归档目录名解析（add-spec-chinese-title D3）：日期前缀剥取与尾部「-<数字>」
# 冲突后缀剥除（原 resolve_spec_dir 按名正则 `(-\d+)*$` 匹配语义的逆操作；
# 该双写已由下方 _archive_candidate_pairs 单源收编——item 60b5d65f546d）。
_ARCHIVE_DATE_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-(.+)$")
_TRAILING_NUM_GROUP_RE = re.compile(r"^(.+)-\d+$")


def _archive_candidate_pairs(entries) -> dict:
    """归档目录项清单 → 基名 → [(剥日期前缀名, 是否 exact 候选, 目录), ...]。

    「日期前缀剥取 + 尾部数字后缀剥除 + 软删除墓碑全等登记不进 exact 集」
    的归档目录解析**单源**（resolve_spec_dir / archive_dir_map 共同消费，
    消除两处并行实现——item 60b5d65f546d：双写只改其一会造成读取漂移）。
    一个目录除全等名外还登记到全部尾部数字后缀剥除基名下（evo-foo-2-3 →
    evo-foo-2 → evo-foo），登记项是否 exact 由「剥前缀名 == 登记基名」判定
    （exact 仅保留最内层全等形态）；软删除墓碑（无日期前缀、名字过
    _SPEC_NAME_RE）按全等名登记且不进 exact 集。纯函数：只读 entries、
    不触碰缓存与文件系统，返回值交由 _latest_candidate 做 exact 优先 +
    sorted 兜底取用。
    """
    candidates: dict = {}
    for d in entries:
        m = _ARCHIVE_DATE_PREFIX_RE.match(d.name)
        if m:
            stripped = m.group(1)
            first = True
            while True:
                candidates.setdefault(stripped, []).append((stripped, first, d))
                parent = _TRAILING_NUM_GROUP_RE.match(stripped)
                if parent is None:
                    break
                # 剥一层后缀后降级为后缀候选（exact 仅保留最内层全等形态）
                stripped = parent.group(1)
                first = False
        elif _SPEC_NAME_RE.match(d.name):
            # 软删除墓碑（无日期前缀）：按全等名登记，不进 exact 集
            candidates.setdefault(d.name, []).append((d.name, False, d))
    return candidates


# 候选分组 memo（fix-dashboard-page-load-performance D1 profile 对症下沉）：
# _archive_candidate_pairs 是纯 CPU 分组（日期剥取 + 尾部数字后缀剥除正则），
# 输入只依赖归档根子目录清单——但 resolve_spec_dir 对每个活跃目录缺失的 spec
# 各调一次，温读路径重复重付全量分组（生产 623 spec × ~570 归档目录 ≈ 68 万次
# 正则 match/请求，温读 419ms 的 ~78%，cProfile 实测 2026-12-04）。分组结果
# 按「根目录签名 + TTL」memo（与 _archive_dir_entries 同款失效纪律：常规写入
# 口径三类归档动作都是子目录增删必翻 nlink，TTL 只兜根内改名的同刻碰撞角）。
# 值为共享只读 dict：消费方 MUST NOT mutate（archive_dir_map 的墓碑补登记经
# 浅拷贝 + 重建 list 落笔，不写共享对象）。
_ARCHIVE_PAIRS_TTL = 1.0  # 秒；与 _ARCHIVE_LIST_TTL 同窗口
_ARCHIVE_PAIRS_CACHE: dict = {}  # archive_root 路径串 -> (根目录签名, 分组 dict, 构建时刻 monotonic)
_ARCHIVE_PAIRS_LOCK = threading.Lock()


def _archive_candidates_cached(archive_root: Path) -> dict:
    """归档根候选分组（根目录签名 + TTL 失效 memo，单源 _archive_candidate_pairs）。

    命中条件 = 根目录签名全等且未过 TTL；签名不可得（根目录 stat 失败）不
    读写缓存、退化为现算，与 _archive_dir_entries 同口径。返回共享缓存 dict，
    调用方只读。
    """
    sig = _stat_sig(archive_root)
    key = str(archive_root)
    now = time.monotonic()
    if sig is not None:
        with _ARCHIVE_PAIRS_LOCK:
            hit = _ARCHIVE_PAIRS_CACHE.get(key)
            if (
                hit is not None
                and hit[0] == sig
                and now - hit[2] < _ARCHIVE_PAIRS_TTL
            ):
                return hit[1]
    pairs = _archive_candidate_pairs(_archive_dir_entries(archive_root))
    if sig is not None:
        with _ARCHIVE_PAIRS_LOCK:
            if len(_ARCHIVE_PAIRS_CACHE) > 64:
                _ARCHIVE_PAIRS_CACHE.clear()
            _ARCHIVE_PAIRS_CACHE[key] = (sig, pairs, now)
    return pairs


def _latest_candidate(pairs, extra=()) -> Path:
    r"""归档候选取用单源：exact（日期全等）优先，同层 ``sorted()[-1]`` 兜底。

    全等目录名（剥日期前缀后与 spec 全等）优先（对齐
    evolution.resolve_accepted_spec_dir 口径）：合法 spec 名允许数字结尾，
    可选数字后缀 (-\d+)* 会把独立 spec（如 evo-foo 与 evo-foo-2 并存）的
    归档目录一并命中，sorted 兜底因后缀字典序更大而误归属到错误 spec；
    无全等命中时才回退到含数字后缀的归一化候选层。sorted 取字典序最大 =
    日期最新/后缀最大。extra 为 resolve_spec_dir 按路径直构的软删除墓碑
    补充候选（可能与 pairs 名册重复，重复元不影响 sorted 最大值）。
    """
    exact = [d for _, is_exact, d in pairs if is_exact]
    return sorted(exact or [d for _, _, d in pairs] + list(extra))[-1]


def archive_dir_map(project_root) -> dict:
    """归档根单次扫描建立 spec 名 → 归档目录映射（add-spec-chinese-title D3）。

    /api/specs 索引路径的归档 title 读取下发表：SummaryIndex 每轮调用一次
    本函数（目录清单走 _archive_dir_entries 签名+TTL memo，非全量 iterdir），
    消费侧 read_spec_title 按 spec 名 O(1) 查表——归档条目 title 读取
    MUST NOT per-spec 逐个归档解析。

    解析语义与 resolve_spec_dir 同源单策略：分组走 _archive_candidate_pairs
    （剥日期前缀后与 spec 名全等为 exact 候选；冲突后缀目录
    （``<date>-<spec>-<n>`` 形态）剥后缀登记到基名下作后缀候选；软删除墓碑
    目录（无日期前缀、名字即 spec 名）按全等名登记且不进 exact 集——对齐
    墓碑不参与 exact 优先、仅兜底取胜出的取舍），取用走 _latest_candidate
    （exact 优先 + sorted 兜底，字典序最大 = 日期最新/后缀最大；独立 spec
    并存——如 ``evo-foo`` 与 ``evo-foo-2``——的歧义由 exact 优先还原）。
    单源化后不再有「两处只改其一」的读取漂移面（item 60b5d65f546d）。映射
    仅服务 title 读取的候选目录解析，非一般目录寻址入口。
    """
    archive_root = Path(project_root) / "spec" / "archive"
    try:
        if not archive_root.is_dir():
            return {}
    except OSError:
        # 入口探测 OSError 守卫（item 986e87b0f182 同款）：pathlib 的 is_dir
        # 只吞存在性 errno，EACCES/EIO 上抛会沿 SummaryIndex 重建路径击穿读侧
        # fail-open（该调用点无本地兜底，/api/specs 索引整轮失败），探测失败
        # 按空映射降级（口径同 resolve_spec_dir 的归档根探测）。
        return {}
    entries = _archive_dir_entries(archive_root)
    # 分组走 memo 单点（fix-dashboard-page-load-performance）：共享缓存 dict
    # 只读消费，墓碑补登记不得 mutate 共享对象——浅拷贝外层、键命中时重建
    # list 追加（不写共享 list）。
    candidates = dict(_archive_candidates_cached(archive_root))
    # 墓碑直构探测同步（对齐 resolve_spec_dir 的按路径直构通道）：spec 名自带
    # 日期前缀的极端形态（如 ``2024-11-24-foo``）其软删除墓碑
    # ``archive/<spec>`` 会被日期分支吞掉登记（落到剥前缀基名下），名册缺该
    # 全等名键——详情路径靠直构通道命中、索引路径查表 miss，两处展示分叉。
    # 此处对「日期分支条目且全等名过 spec 白名单」补登记墓碑候选（不进
    # exact 集，口径同 _archive_candidate_pairs 的墓碑登记；与名册重复登记
    # 无害——_latest_candidate exact 优先 + sorted 取最大），索引与详情的
    # 归档目录解析同源。
    for d in entries:
        if _ARCHIVE_DATE_PREFIX_RE.match(d.name) and _SPEC_NAME_RE.match(d.name):
            candidates[d.name] = [*candidates.get(d.name, []), (d.name, False, d)]
    out: dict = {}
    for name, pairs in candidates.items():
        out[name] = _latest_candidate(pairs)
    return out


class InvalidSpecName(ValueError):
    """spec 名称非法（非 kebab-case 或含路径穿越）。"""


class SpecDocPathEscape(InvalidSpecName):
    """解析后文档路径越出 SPEC 目录（目录内容被符号链接替换等）。

    spec 名本身已过 kebab-case 白名单，与「名字非法」语义不同故单列类型；
    仍继承 InvalidSpecName 保持既有捕获面（路由 404 映射）不变。
    """


class InvalidSpecDoc(ValueError):
    """doc 参数非法（不在 _SPEC_DOC_WHITELIST 白名单——单一来源，防注释漂移）。"""


def get_spec_doc(project_root, spec: str, doc: str) -> dict:
    """读取 SPEC 的 proposal.md / design.md / tasks.md 原文。

    Args:
        project_root: 项目根目录
        spec: SPEC 名称（须 kebab-case）
        doc: 文档类型，"proposal" / "design" / "tasks" / "verification"（验证报告）/ "scenarios"（测试场景清单汇总）

    Returns:
        {"found": bool, "content": str, "truncated": bool}
        - 文件存在：found=True, content=文件原文（按 CONTENT_LIMIT_BYTES=256 KiB
          字节上限截断，附 truncated 标记）
        - 文件不存在：found=False, content=""

    Raises:
        InvalidSpecName: spec 非 kebab-case（含可能的路径穿越片段）
        SpecDocPathEscape: 解析后路径越出 SPEC 目录（符号链接指外等；
            InvalidSpecName 子类）
        InvalidSpecDoc: doc 不在白名单
    """
    if not isinstance(spec, str) or not _SPEC_NAME_RE.match(spec):
        raise InvalidSpecName(spec)
    if doc not in _SPEC_DOC_WHITELIST:
        raise InvalidSpecDoc(doc)

    spec_dir = resolve_spec_dir(project_root, spec)
    if spec_dir is None:
        # spec 合法但活跃/归档目录均不存在 → 与原有"目录不存在"行为一致
        return {"found": False, "content": ""}
    if doc == "verification":
        # 验证报告：verification-report.md（可能尚未生成 → found=False）
        target = (spec_dir / "verification-report.md").resolve()
    elif doc == "scenarios":
        # 测试场景清单：specs/<capability>/spec.md 的汇总拼接
        return _read_spec_scenarios(spec_dir / "specs")
    else:
        target = (spec_dir / f"{doc}.md").resolve()
    # 防御性校验：解析后必须仍位于该 SPEC 目录内（活跃/归档回退同样生效），
    # 杜绝任何 `..` 拼接越界。spec 名已过白名单，此处触发只可能是目录内容
    # 被符号链接替换等越界形态（非名字非法），故用 SpecDocPathEscape 单列；
    # 目录自身被符号链接替换到根外的窗口（此处两侧同被 resolve、恒通过）
    # 由 resolve_spec_dir 源头的 _spec_dir_symlink_escape 收口
    # （item 2a4c099f552a）
    if not target.is_relative_to(spec_dir.resolve()):
        raise SpecDocPathEscape(f"{spec}: 解析后文档路径越出 SPEC 目录")
    if not target.is_file():
        return {"found": False, "content": ""}
    try:
        # 字节上限读取（LIMIT+1 判超限），避免超大文档整读进内存；
        # 截断解码走共享助手（code-review item d48927182a54）
        with target.open("rb") as f:
            raw = f.read(CONTENT_LIMIT_BYTES + 1)
        content, truncated = decode_text_capped(raw)
    except (OSError, UnicodeDecodeError):
        return {"found": False, "content": ""}
    return {"found": True, "content": content, "truncated": truncated}


def _read_spec_scenarios(specs_dir: Path) -> dict:
    """汇总 change 的 specs/<capability>/spec.md 为测试场景清单（markdown 拼接）。

    每个 capability 以 `# <capability-name>` 一级标题分隔，场景原文保持不变。
    越界防御（与文件型 doc 的 SpecDocPathEscape 同口径）：specs 下的
    capability 目录可能被符号链接替换到 SPEC 目录之外，解析后的 spec.md
    不在 SPEC 目录（specs_dir 的父目录，get_spec_doc 以 <spec_dir>/specs
    传入）内则跳过不读。
    """
    try:
        if not specs_dir.is_dir():
            return {"found": False, "content": ""}
    except OSError:
        # 入口探测 OSError 守卫（item 986e87b0f182 同款）：EACCES/EIO 上抛
        # 既非具名异常也非 found=False 形态，get_spec_doc 路由链只能以 500
        # 兜底，探测失败按「specs 目录不存在」降级（口径同 resolve_spec_dir）。
        return {"found": False, "content": ""}
    root = specs_dir.parent.resolve()
    sep = "\n\n---\n\n"
    parts = []
    total_bytes = 0
    truncated = False
    try:
        for cap_dir in sorted(specs_dir.iterdir()):
            if truncated:
                break
            f = cap_dir / "spec.md"
            if cap_dir.is_dir() and f.is_file() and f.resolve().is_relative_to(root):
                try:
                    # 单文件同样按 LIMIT+1 字节上限读取（code-review item
                    # d48927182a54）：汇总体按同一上限截断并附 truncated 标记
                    with f.open("rb") as fh:
                        raw = fh.read(CONTENT_LIMIT_BYTES + 1)
                    content, file_truncated = decode_text_capped(raw)
                except (OSError, UnicodeDecodeError):
                    continue
                content = content.strip()
                if content:
                    piece = f"# {cap_dir.name}\n\n{content}"
                    if parts:
                        total_bytes += len(sep.encode("utf-8"))
                    total_bytes += len(piece.encode("utf-8"))
                    parts.append(piece)
                    if file_truncated or total_bytes > CONTENT_LIMIT_BYTES:
                        truncated = True
    except OSError:
        pass
    if not parts:
        return {"found": False, "content": ""}
    combined = sep.join(parts)
    if truncated or len(combined.encode("utf-8")) > CONTENT_LIMIT_BYTES:
        combined, _ = decode_text_capped(
            combined.encode("utf-8"), CONTENT_LIMIT_BYTES
        )
        truncated = True
    return {"found": True, "content": combined, "truncated": truncated}


def _validated_spec_name(spec) -> str | None:
    """spec 名 kebab-case 白名单校验（与 get_spec_doc/resolve_spec_dir 同口径）。

    合法返回原名；非法（非字符串/含 ``..``、路径分隔符等穿越片段）返回 None，
    供 count 系列 fail-open 以 0 计（纯展示信号，不阻断摘要）。
    """
    if not isinstance(spec, str) or not _SPEC_NAME_RE.match(spec):
        return None
    return spec


# 公开访问面（code-review item 8d7139bcb499）：tasks 组经门面消费本助手，
# 此前只能引用下划线私有名——私有名不在公开契约内，本模块重命名/搬移即令
# 消费方运行时 AttributeError。公开名与私有定义同一对象单源绑定（非复制定义），
# 私有名与门面 re-export 面原样保留。
validated_spec_name = _validated_spec_name


def count_scenarios(project_root, spec_name) -> int:
    """统计 SPEC 各 spec.md 中 Scenario 数量。

    目录解析复用 resolve_spec_dir（活跃优先/归档回退），与 get_spec_doc 的
    文档读取口径一致——归档 SPEC 的场景计数不再恒为 0；spec 完全不存在
    （活跃/归档均无命中）或无 specs 子目录时仍以 0 计（fail-open 纯展示）。
    仅逐 capability 的 ``specs/<capability>/spec.md`` 计数（与
    _read_spec_scenarios 的汇总口径一致），capability 目录下的其它 md 不计；
    解析后越出 SPEC 目录的条目（符号链接替换等）跳过不计（越界防御同口径）。
    """
    spec_name = _validated_spec_name(spec_name)
    if spec_name is None:
        return 0
    spec_dir = resolve_spec_dir(project_root, spec_name)
    if spec_dir is None:
        return 0
    specs_dir = spec_dir / "specs"
    try:
        if not specs_dir.is_dir():
            return 0
    except OSError:
        # 入口探测 OSError 守卫（item 986e87b0f182 同款）：探测须在本函数
        # fail-open 契约内（调用方 summary 摘要链无自兜底），EACCES/EIO
        # 不外抛，按「无 specs 子目录」以 0 计（口径同 resolve_spec_dir）。
        return 0
    # 越界防御（与文件型 doc 的 SpecDocPathEscape 同口径）：capability 目录
    # 被符号链接替换到 SPEC 目录之外时跳过不计，不读目录外内容
    root = spec_dir.resolve()
    count = 0
    try:
        for sf in specs_dir.glob("*/spec.md"):
            if not sf.resolve().is_relative_to(root):
                continue
            try:
                content = sf.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                # 单文件不可读/解码失败跳过该文件，不影响其余文件计数
                # （与 _read_spec_scenarios 逐文件容错口径一致）
                continue
            for line in content.split("\n"):
                if re.match(r"^####\s+Scenario:", line):
                    count += 1
    # 外层只兜 glob/resolve 的 OSError：解码异常已由内层逐文件容错覆盖，
    # glob/resolve/is_relative_to/re.match 均不会抛 UnicodeDecodeError；
    # 调用方（summary 摘要）无自兜底，依赖本函数 fail-open 不外抛，故
    # 外层 try 须保留
    except OSError:
        pass
    return count


def _load_planned_scenarios(project_root, spec_name) -> "list | None":
    """装载 planner 出题产物场景列表（两个场景计数函数的共享装载助手）。

    读 `.fenix/verify-progress/<spec>/test_scenarios.json`（planner-plan 出题
    产物，分批整体重写），完成 spec 名校验、路径拼接、exists 检查、json 解析、
    dict 解包 scenarios 与列表类型校验后返回场景 list。缺失/损坏/非列表返回
    None——出题进度是纯展示信号，任何解析异常都不阻断摘要（fail-open，
    与 count_scenarios 同风格）；调用侧各自只保留 sum 谓词，读入口径
    （路径迁移、容错分支）只改本处。
    """
    spec_name = _validated_spec_name(spec_name)
    if spec_name is None:
        return None
    pf = Path(project_root) / ".fenix" / "verify-progress" / spec_name / "test_scenarios.json"
    try:
        if not pf.exists():
            return None
    except OSError:
        # 入口探测 OSError 守卫（item 986e87b0f182）：exists 的非存在性 errno
        # （EACCES/EIO）上抛会击穿 fail-open（出题进度纯展示信号，任何解析
        # 异常不阻断摘要），探测失败按缺失降级返回 None。
        return None
    try:
        data = json.loads(pf.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError, UnicodeDecodeError, RecursionError):
        # RecursionError：外部直写超深嵌套 JSON 触发 C 解析器递归爆栈，它不
        # 继承 ValueError，不接住会穿透本函数 fail-open 契约（口径同
        # llm_health.py / prototype_io.py append_feedback）
        return None
    if isinstance(data, dict):
        data = data.get("scenarios")
    if not isinstance(data, list):
        return None
    return data


def count_generated_scenarios(project_root, spec_name, data=None) -> int:
    """统计 planner 已补全的场景数（verification-phase-progress）。

    读 .fenix/verify-progress/<spec>/test_scenarios.json（装载助手
    _load_planned_scenarios，缺失/损坏/非列表以 0 计）。

    口径=「已补全场景数」（steps/assertions 非空才算）：分批落盘强制骨架
    先行（fix-planner-scenarios-batching-hook）后，骨架含全部 id 但无肉，
    若按条数计则骨架落盘瞬间出题条 0→N/N 一次跳；数带肉场景使出题条
    随每 1/3 重写真实爬升。

    data 可选传入已装载的场景列表（spec_generation_progress 同一次进度
    查询内与分母共享装载、免重复读盘）；缺省 None 时自行经装载助手装载。
    """
    if data is None:
        data = _load_planned_scenarios(project_root, spec_name)
    if data is None:
        return 0
    return sum(
        1 for sc in data if isinstance(sc, dict) and (sc.get("steps") or sc.get("assertions"))
    )


def count_planned_scenarios(project_root, spec_name, data=None) -> int:
    """统计 planner 本轮规划的场景条目总数（骨架含全部 id）。

    读本轮 planner 出题产物 `.fenix/verify-progress/<spec>/test_scenarios.json`
    （装载助手 _load_planned_scenarios，缺失/损坏/非列表以 0 计）的场景条目
    数——这是**「出题 N/M」分母的权威来源**。分批落盘强制骨架先行
    （fix-planner-scenarios-batching-hook）后，骨架即含全部 id（steps/assertions
    空），故骨架落盘瞬间 total 即达最终值，分子（已补全数）随每 1/3 重写爬升，
    done≤total 恒成立。

    ⚠️ 曾误用 count_scenarios（数 specs/<cap>/spec.md 的 `#### Scenario:` 块）作
    分母——但 planner 会把单个 Scenario 按其交付物形态**拆成多形态条目**
    （web/cli/api，见 agents/planner-plan.md 判定树），二者单位不同、数量无
    绑定关系（实测 243/267 个 spec 出现 done>total，如 20/11）；且非「多形态
    验收」类 spec 的 spec.md 根本不含 `#### Scenario:` 块（分母为 0）。

    data 可选传入已装载的场景列表（spec_generation_progress 同一次进度
    查询内与分子共享装载、免重复读盘）；缺省 None 时自行经装载助手装载。
    """
    if data is None:
        data = _load_planned_scenarios(project_root, spec_name)
    if data is None:
        return 0
    return sum(1 for sc in data if isinstance(sc, dict))


def spec_generation_progress(project_root, spec_name, entry, vp=None) -> dict | None:
    """出题进度（verification-phase-progress）：场景生成阶段的 N/M 进度。

    场景生成（planner-plan）是验证链主要耗时而后续执行很快——testing 且执行
    进度未产生（verify_total=0）时返回 {"done": 已补全场景数, "total": 本轮规划
    场景条目总数}；其余状态 / 执行已开始 / 尚无场景落盘均返回 None。

    total 与 done **同源**（同一份 test_scenarios.json 的条目数），只是 done 只
    数 steps/assertions 非空的（带肉）。骨架落盘即 total 达终值，done 随每批
    重写爬升，done≤total 恒成立。done>0 才返回（0 场景无进度可言）。
    """
    # entry 形态守卫：非 dict（None/脏数据）与其他非 testing 状态一样以 None
    # 计，与同模块计数函数的 fail-open 风格对齐
    if not isinstance(entry, dict) or entry.get("status") != "testing":
        return None
    if vp is None:
        # 跨组引用（artifacts 组）经门面延迟解析（D4）
        import core.dashboard.data as _facade

        vp = _facade.parse_verify_progress(project_root, spec_name)
    if vp.get("total", 0):
        return None
    # 同一次进度查询只装载一遍 test_scenarios.json，分子/分母共享同一 list
    scenarios = _load_planned_scenarios(project_root, spec_name)
    if scenarios is None:
        # 装载失败（缺失/损坏/非列表）时分子必为 0、本就以 None 收场；直接
        # 走既有 None 返回，避免把 None 传给计数函数命中其各自的「调用方未
        # 传则重装载」兜底、对同一缺失文件重复 exists/读盘/解析
        return None
    done = count_generated_scenarios(project_root, spec_name, scenarios)
    if not done:
        return None
    return {"done": done, "total": count_planned_scenarios(project_root, spec_name, scenarios)}
