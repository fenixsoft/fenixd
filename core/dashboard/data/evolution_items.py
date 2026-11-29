"""core.dashboard.data.evolution_items — 建议改进项读取助手（evolution_items 组）。

refactor-dashboard-data-module D3 分组：本模块承载 evolution_items 职责域。
包含 6.4/6.5 草稿/分析文档读取与白名单校验。
"""

from datetime import datetime, timezone
import logging
from pathlib import Path

from core import timelib

logger = logging.getLogger("fenixd.dashboard.data.evolution_items")

# 文档/分析全文读取的字节截断上限：与 project_files 内容通道共用同一契约
# （256 KiB，超限截断并在返回体附 truncated 标记，避免单个「查看」请求把
# 超大文档整读进内存并整体塞进 JSON 响应体）；截断解码经共享助手
# decode_text_capped 单点实现（code-review item 0fc95fab8437）
from .project_files import CONTENT_LIMIT_BYTES, decode_text_capped

# ── 建议改进项读取助手（add-framework-self-evolution 6.4/6.5）────────

# 草稿文档白名单（doc 参数；spec → specs/<capability>/spec.md）
EVOLUTION_DOC_WHITELIST = ("proposal", "design", "tasks", "spec")

# spec 之外三项 doc → 文件名映射（草稿路径与 SPEC 回退路径共用，单点维护）
EVOLUTION_DOC_FILES = {
    "proposal": "proposal.md",
    "design": "design.md",
    "tasks": "tasks.md",
}


def _safe_capability(capability) -> str:
    """capability 路径成分校验（code-review item 1479f8f0b077）。

    capability 取自可手工编辑的 items.jsonl（与 item_id 同一威胁模型），会被
    直接拼进 ``specs/<capability>/spec.md`` 相对路径——含分隔符/``..`` 等
    相对路径片段时仅靠下游 is_relative_to 拦越界，未越出基目录的形态
    （如 ``..``）可读到草稿/SPEC 目录内任意 md。与 _safe_draft_dir 同款
    防线：非法值按「无 capability」空串处理（草稿路径跳过、SPEC 回退走
    唯一子目录兜底）。
    """
    cap = str(capability or "").strip()
    if (
        not cap
        or cap in (".", "..")
        or "/" in cap
        or "\\" in cap
        or "\x00" in cap
    ):
        return ""
    return cap


def _parse_ts(value) -> "datetime | None":
    """ISO 串 → aware UTC；缺失/解析失败返回 None（排序键按失败垫底处理）。

    与 command_center._parse_ts 同款（timelib.parse_ts 恒返回 aware，naive
    输入按本地时区归一，无第二种时区口径）。
    """
    if not value:
        return None
    return timelib.parse_ts(str(value))


def _probe_is_dir(path: Path) -> bool:
    """``is_dir()`` 的 OSError 容错包装：探测失败按 False + WARNING。

    同 knowledge_routes._probe_is_file/_probe_is_dir 容错口径：草稿目录
    探测遇 EIO/EACCES（挂载点抖动、网络 home 目录、权限收紧）时裸
    is_dir() 上抛，沿列表端点/文档端点被 base 层兜成 500，违反本模块
    docstring「单行损坏 MUST NOT 让整个列表 500」与 server.py「所有 API
    容错：数据源损坏以字段标记返回，不 500」契约；按无草稿降级维持
    has_draft/doc_source/found 字段级语义（code-review item 89922e460e0b）。
    """
    try:
        return path.is_dir()
    except OSError as exc:
        logger.warning("evolution 草稿目录探测失败 %s: %s", path, exc)
        return False


# 排序垫底键共享表达：解析失败/缺失的时间戳统一垫到 datetime.min UTC（早于
# 一切真实时刻）。与 command_center 的 _DT_SORT_FLOOR_UTC 同款常量——口径
# 对齐照抄、不另立第二种垫底表达。
_DT_SORT_FLOOR_UTC = datetime.min.replace(tzinfo=timezone.utc)


def read_evolution_items(project_root, project_filter=None) -> list:
    """读 ``.fenix/evolution/items.jsonl`` 生成摘要列表（6.4）。

    摘要字段：id / project / date_section / section / title / 三项判定 /
    status / has_draft（草稿目录是否存在）/ spec_name / created_at /
    decided_at / doc_source。

    ``doc_source`` 取值：``"draft"``（草稿目录存在）、``"spec"``（草稿不存在
    但 spec_name 能解析出 SPEC 目录）、``None``（两者皆无）。前端据此决定
    「查看」弹窗是否渲染文档页签。

    按 created_at 倒序；文件缺失返回空列表；单行 JSON 损坏由
    read_items 容错跳过（MUST NOT 让整个列表 500）。
    """
    from core.evolution import (
        read_items,
        _safe_draft_dir,
        resolve_accepted_spec_dir,
    )

    items = read_items(project_root)
    proot = Path(project_root)
    # 归档清单缓存盒（code-review item 13574ce93f9b）：活跃目录与全等墓碑
    # 未命中时原本每条都要 iterdir() 全量扫描 spec/archive/，列表端点一次
    # 刷新即 N 条目 × 归档目录数的无缓存读放大。缓存盒传给共享解析器，首
    # 个落到归档扫描的条目才触发一次扫描并在本列表内复用，纯草稿/活跃命
    # 中的列表零扫描；活跃目录与全等墓碑仍逐条 stat 判定。快照不跨调用存
    # 活，接受/归档等写操作后无陈旧 doc_source 窗口。
    archive_dirs_cache = [None]

    def _spec_doc_resolvable(spec_name: str) -> bool:
        """spec_name 能否解析出 SPEC 目录（布尔口径，共享归档快照）。

        判定与目录解析共用 core.evolution.resolve_accepted_spec_dir 单一实
        现（命中即返回非 None），归档扫描经缓存盒在本列表内共享，不再维护
        平行判定副本。
        """
        return (
            resolve_accepted_spec_dir(
                proot, spec_name, archive_dirs_cache=archive_dirs_cache
            )
            is not None
        )

    out = []
    for rec in items.values():
        if not isinstance(rec, dict):
            continue
        if project_filter and rec.get("project") != project_filter:
            continue
        eid = rec.get("id")
        # 与 read_evolution_draft 同防线：eid 取自可手工编辑的 items.jsonl，
        # 须经 _safe_draft_dir 校验（分隔符/``..``/resolve 越界全查），非法
        # id 一律视为无草稿——否则 ``../../x`` 类 id 可把「任意目录是否存在」
        # 经 has_draft/doc_source 布尔位泄露给端点
        # （code-review item 5550e5e65275）。
        d = _safe_draft_dir(project_root, str(eid)) if eid else None
        has_draft = d is not None and _probe_is_dir(d)
        if has_draft:
            doc_source = "draft"
        elif rec.get("spec_name") and _spec_doc_resolvable(str(rec["spec_name"])):
            doc_source = "spec"
        else:
            doc_source = None
        out.append(
            {
                "id": eid,
                "project": rec.get("project"),
                "date_section": rec.get("date_section"),
                "section": rec.get("section"),
                "title": rec.get("title"),
                "verdict": rec.get("verdict"),
                "status": rec.get("status"),
                "has_draft": has_draft,
                "spec_name": rec.get("spec_name"),
                "doc_source": doc_source,
                "created_at": rec.get("created_at"),
                "decided_at": rec.get("decided_at"),
            }
        )
    # created_at 解析为 datetime 作排序键（code-review item b2940d2acc11）：
    # 字典序仅在全部记录为同构 ISO 串时等价时序，'Z'/'+00:00'/naive 混存会
    # 同刻附近漂移；解析失败/缺失垫底（_DT_SORT_FLOOR_UTC），与
    # command_center.aggregate_inbox 的 created_at 排序口径同款。str(id)
    # 保留为次级稳定键。
    out.sort(
        key=lambda x: (
            _parse_ts(x.get("created_at")) or _DT_SORT_FLOOR_UTC,
            str(x.get("id") or ""),
        ),
        reverse=True,
    )
    return out


def read_evolution_analysis(project_root, item_id_) -> dict:
    """读取某条目的分析结论全文（6.5）。

    返回 ``{"found": True, "content": analysis_md, "truncated": bool}`` 或
    ``{"not_found": True}``（item_id 未知 → 端点 404）。

    analysis_md 取自 items.jsonl，run 产物可写入任意大文本，透出前按
    CONTENT_LIMIT_BYTES 字节上限截断并附 truncated 标记（增量键，不改变
    既有键，前端 markdown 渲染不受影响）。
    """
    from core.evolution import read_items

    items = read_items(project_root)
    rec = items.get(item_id_)
    if rec is None:
        return {"not_found": True}
    analysis_md = rec.get("analysis_md") or ""
    if not isinstance(analysis_md, str):
        # 与 _safe_capability/eid 同一威胁模型：analysis_md 取自可手工编辑
        # 的 items.jsonl，真值非 str（手工写成数字/列表等）按空串容错，
        # MUST NOT 让端点 500（code-review item 3693823cf64a）。
        analysis_md = ""
    # errors="replace"（code-review item ed36151c7a69）：手工编辑的 items.jsonl
    # 可能含 JSON 孤立代理转义（如 \ud800），json.loads 产出的 str 在 strict
    # encode 时抛 UnicodeEncodeError 穿透端点成 500——与上方非 str 容错同一
    # 「MUST NOT 让端点 500」契约，坏字符按替换符编码（产物仍为合法 UTF-8，
    # 下方 strict 解码不受影响）
    raw = analysis_md.encode("utf-8", errors="replace")
    # 截断解码走共享助手（code-review item 0fc95fab8437）：切点可能落在
    # 多字节 UTF-8 序列中间，助手内增量解码器把尾部不完整序列留在缓冲
    # 丢弃（MUST NOT 切出半个字符）；analysis_md 是合法 str 的编码产物，
    # 不存在中段坏字节，strict 缺省不触发
    analysis_md, truncated = decode_text_capped(raw)
    return {"found": True, "content": analysis_md, "truncated": truncated}


def read_evolution_draft(project_root, item_id_, doc) -> dict:
    """读取草稿文档（6.5），草稿优先、SPEC 位置回退（evo-item-retention-doc-tracking D6）。

    - ``doc`` 非白名单 → ``{"invalid_doc": True}``（端点 400，MUST NOT 读取
      草稿目录与 SPEC 目录之外的任何文件）；
    - ``item_id`` 未知 → ``{"not_found": True}``（端点 404）；
    - 草稿目录内目标文件存在 → 读草稿（既有行为不变，``pending`` 等条目零
      影响）；草稿缺失但条目记录含 ``spec_name`` 时，以 ``spec_name`` 为权威
      名解析 SPEC 目录（活跃 ``spec/changes/<spec_name>/`` 优先、归档
      ``spec/archive/`` 回退），从该目录读取对应文档——使已被同意立项、草稿
      已随接受删除的条目仍可查看其文档（spec 文档取
      ``specs/<capability>/spec.md``，capability 取条目记录 spec.capability，
      缺失时回退到唯一的能力子目录）；
    - 两条路径均无该文档 → ``{"found": False}``（端点 200 + 空态）。

    读取路径 MUST 由 item_id / spec_name 推导；解析后的目标路径 MUST 仍位于
    所解析目录内（草稿：``_safe_draft_dir`` 校验；SPEC：``is_relative_to``
    校验），越界一律拒绝（返回 ``invalid_doc``），MUST NOT 接受任意路径参数。
    """
    from core.evolution import (
        read_items,
        _safe_draft_dir,
        resolve_accepted_spec_dir,
    )

    if doc not in EVOLUTION_DOC_WHITELIST:
        return {"invalid_doc": True}
    items = read_items(project_root)
    rec = items.get(item_id_)
    if rec is None:
        return {"not_found": True}

    def _read_target(target: Path, base: Path) -> dict:
        """目标文件读取（含越界校验）；base 为解析后目录。"""
        try:
            resolved = target.resolve()
            if not resolved.is_relative_to(base.resolve()):
                return {"invalid_doc": True}
            if not resolved.is_file():
                return {"found": False}
        except (OSError, ValueError):
            # 存在性探测（resolve/is_relative_to/is_file）遇 EIO/EACCES 等
            # 非 ENOENT/ENOTDIR errno 同样按不可读落空态，与 _probe_is_dir
            # 「探测失败降级字段级语义、MUST NOT 让端点 500」契约及下方
            # open/read 的容错口径一致（code-review item b9cad789f3d5）
            return {"found": False}
        try:
            # 字节截断（对齐 project_files 内容通道契约）：只读
            # LIMIT+1 字节判超限，避免超大文档整读进内存；截断解码走
            # 共享助手（code-review item 0fc95fab8437），切点尾部不完整
            # 序列丢弃，中段真坏字节仍严格报错
            with resolved.open("rb") as f:
                raw = f.read(CONTENT_LIMIT_BYTES + 1)
            content, truncated = decode_text_capped(raw)
        except (OSError, UnicodeDecodeError):
            # 文档可被手工编辑成非 UTF-8 编码，解码失败与 IO 错误同样按
            # 不可读落空态，不穿透为不透明 500（同 settings_routes 的
            # _read_project_doc 双分支防护）
            return {"found": False}
        return {"found": True, "content": content, "truncated": truncated}

    def _record_capability(rec: dict) -> str:
        """提取条目记录的 spec.capability（非 dict 或缺失时返回空串）。"""
        spec = rec.get("spec") if isinstance(rec.get("spec"), dict) else None
        return (spec.get("capability") or "") if spec else ""

    # 1. 草稿目录优先（既有行为）
    d = _safe_draft_dir(project_root, item_id_)
    if d is not None and _probe_is_dir(d):
        if doc == "spec":
            capability = _safe_capability(_record_capability(rec))
            # capability 为空时令 rel 落空（跳过草稿读取、走 SPEC 回退），与
            # SPEC 回退路径的空值处理对齐，避免构造出 specs//spec.md 双斜杠路径
            rel = f"specs/{capability}/spec.md" if capability else None
        else:
            rel = EVOLUTION_DOC_FILES[doc]
        if rel is not None:
            result = _read_target(d / rel, d)
            if result.get("found") or result.get("invalid_doc"):
                return result

    # 2. SPEC 位置回退：草稿缺失但条目记录含 spec_name
    if rec.get("spec_name"):
        spec_dir = resolve_accepted_spec_dir(project_root, str(rec["spec_name"]))
        if spec_dir is not None:
            if doc == "spec":
                # capability 取条目记录 spec.capability；缺失或目录不存在时
                # 回退到唯一的能力子目录
                capability = _safe_capability(_record_capability(rec))
                if capability:
                    sub = spec_dir / "specs" / capability
                    # 同 _probe_is_dir 容错口径：探测期 IO/权限错误降级 False
                    # 走唯一能力子目录回退，MUST NOT 沿端点穿透为 500
                    if _probe_is_dir(sub):
                        rel = f"specs/{capability}/spec.md"
                    else:
                        rel = None
                else:
                    rel = None
                if rel is None:
                    try:
                        caps = (
                            sorted(p.name for p in (spec_dir / "specs").iterdir() if p.is_dir())
                            if (spec_dir / "specs").is_dir()
                            else []
                        )
                    except OSError:
                        caps = []  # 目录扫描期 IO/权限错误降级为空态，与 _read_target 一致
                    if len(caps) == 1:
                        rel = f"specs/{caps[0]}/spec.md"
                    else:
                        # <capability> 子目录不存在已由上方 is_dir 判定，无第三种
                        # 解析来源，直接落空态（与函数底部返回同形），不再构造
                        # 注定读不到的 rel 路径
                        return {"found": False}
            else:
                rel = EVOLUTION_DOC_FILES[doc]
            result = _read_target(spec_dir / rel, spec_dir)
            if result.get("found") or result.get("invalid_doc"):
                return result

    return {"found": False}
