"""
spec_gen.py — fenix 原生 SPEC 生成器。

提供 spec-driven 工作流能力（行为对标原 vendored 的上游 npm 工具链实现）：
- new_change()：创建 change 脚手架（kebab-case 校验、同名拒绝、写 .spec.yaml）
- status()：按依赖顺序计算 artifact 完成状态（done/ready/blocked + missingDeps）
- instructions()：返回指定 artifact 的生成指引（outputPath/instruction/template/dependencies）

schema 数据 vendored 于框架根 schemas/spec-driven/（见其 README），
本模块不依赖 daemon，可独立调用。
"""

import glob
import logging
import re
import shutil
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

import yaml

from core.spec_naming import KEBAB_RE, MAX_SPEC_NAME_BYTES

SCHEMA_DIR = Path(__file__).resolve().parent.parent / "schemas" / "spec-driven"

DEFAULT_SCHEMA = "spec-driven"

_LOGGER = logging.getLogger("fenixd.spec_gen")


# ── Schema 加载 ────────────────────────────────────────────────────


def load_schema() -> Dict[str, Any]:
    """读取 vendored `schema.yaml` 并返回解析后的 dict。

    Raises:
        ValueError: schema 缺 'artifacts'，某 artifact 条目缺必需键
            （id/generates/template）、id/generates/template 非字符串，
            requires 非「缺省/空值/全字符串列表」形态，artifact id 重复，
            或 'apply' 段非映射（code-review item 4a26dbf8815f）。在加载期
            集中校验，让 schema 漂移可直读定位，而非散落在
            status/instructions 里以裸 KeyError/TypeError 失败。
        FileNotFoundError: schema.yaml 文件缺失。
    """
    schema_path = SCHEMA_DIR / "schema.yaml"
    if not schema_path.exists():
        raise FileNotFoundError(f"Schema file not found: {schema_path}")
    with open(schema_path, "r", encoding="utf-8") as f:
        schema = yaml.safe_load(f)
    if not isinstance(schema, dict) or "artifacts" not in schema:
        raise ValueError(f"Invalid schema (missing 'artifacts'): {schema_path}")
    if not isinstance(schema["artifacts"], list):
        raise ValueError(
            f"Invalid schema ('artifacts' is not a list): {schema_path}"
        )
    seen_ids: Dict[str, int] = {}
    for index, artifact in enumerate(schema["artifacts"]):
        if not isinstance(artifact, dict):
            raise ValueError(
                f"Invalid schema: artifacts[{index}] is not a mapping: {schema_path}"
            )
        missing = [key for key in ("id", "generates", "template") if key not in artifact]
        if missing:
            # id 缺失时用索引占位，保证错误信息仍可定位到具体条目。
            label = artifact.get("id", f"#{index}")
            raise ValueError(
                f"Invalid schema: artifact '{label}' missing required keys "
                f"{missing}: {schema_path}"
            )
        artifact_id = artifact["id"]
        if not isinstance(artifact_id, str):
            # 非字符串 id（list/dict 等不可哈希值直落下方 setdefault 会抛裸
            # TypeError）也归入加载期集中校验，文案与上方分支同形态定位到
            # 具体条目（code-review item 23ee8e95490c）。
            raise ValueError(
                f"Invalid schema: artifact '#{index}' has non-string id: {schema_path}"
            )
        for key in ("generates", "template"):
            if not isinstance(artifact[key], str):
                # 非字符串 generates/template 会在消费侧以裸 TypeError 冒出：
                # generates 落在 status() → _detect_completed → _is_glob_pattern
                # 的子串包含检查、template 落在 instructions() → _load_template
                # 的 Path 拼接。与上方 id 分支同归入加载期集中校验，文案同形态
                # 定位到具体条目（code-review item e7149c55f610）。
                raise ValueError(
                    f"Invalid schema: artifact '#{index}' has non-string "
                    f"{key}: {schema_path}"
                )
        requires = artifact.get("requires")
        if requires is None:
            # 显式空值（YAML `requires:`）与缺省同语义「无前置」：消费点
            # `.get("requires", [])` 只兜键缺失、不兜显式 None，空值会透传到
            # _get_build_order 的 len() 以裸 TypeError 冒出。归一写回空列表，
            # 让下游恒取列表（code-review item 1c2e82e53d9e）。
            artifact["requires"] = []
        elif not isinstance(requires, list):
            # 标量/字符串会被 _get_build_order/_get_next_artifacts/_get_blocked
            # 当作可迭代对象（字符串按字符迭代）静默错乱依赖关系。与上方各分支
            # 同归入加载期集中校验，文案同形态定位到具体条目。
            raise ValueError(
                f"Invalid schema: artifact '#{index}' has non-list "
                f"requires: {schema_path}"
            )
        elif not all(isinstance(req, str) for req in requires):
            raise ValueError(
                f"Invalid schema: artifact '#{index}' has non-string "
                f"elements in requires: {schema_path}"
            )
        first_index = seen_ids.setdefault(artifact_id, index)
        if first_index != index:
            # 重复 id 会让依赖建键静默覆盖、_artifact_by_id 恒取首条、isComplete
            # 永假，各处行为不一致且无报错指向漂移点（code-review item 226ad92bfa8d）。
            raise ValueError(
                f"Invalid schema: duplicate artifact id '{artifact_id}' at "
                f"artifacts[{first_index}] and artifacts[{index}]: {schema_path}"
            )
    apply = schema.get("apply")
    if apply is not None and not isinstance(apply, dict):
        # apply 段非映射（漂移成字符串/列表等 truthy 值）会绕过 status() 侧
        # `or {}` 回退，在 apply.get("requires") 以裸 AttributeError 冒出；
        # 同归入加载期集中校验，文案与上方各分支同形态定位到 schema 路径
        # （code-review item 4a26dbf8815f）。显式空值（YAML `apply:`）保留
        # 放行：status() 侧回退兜底属合法形态，非漂移。
        raise ValueError(f"Invalid schema ('apply' is not a mapping): {schema_path}")
    if apply is not None:
        apply_requires = apply.get("requires")
        if apply_requires is not None and (
            not isinstance(apply_requires, list)
            or not all(isinstance(req, str) for req in apply_requires)
        ):
            # apply.requires 与 artifact.requires 同口径校验形态；显式空值不
            # 在此归一——status() 侧对 None/缺省已有回退语义（依赖全部
            # artifact，上游行为对标），归一为空列表会改变 applyRequires 输出
            # （code-review item 1c2e82e53d9e）。
            raise ValueError(
                f"Invalid schema ('apply.requires' is not a list of strings): "
                f"{schema_path}"
            )
    return schema


def _load_template(template_path: str) -> str:
    """读取 schema 的模板文件内容。

    信任前提（code-review item d6e46b953912）：template 取自 vendored schema
    （随仓库分发的可信源），与用户输入 name 走 _validate_name 的穿越防护口径
    不同，此处对 template 不做 ../ 校验——绝对路径形态甚至会在 Path 拼接时整体
    替换前缀。若未来开放项目级 schema 覆盖（schema 变为用户可配置），此入口
    须加 resolve 后前缀归属校验（落点须在 SCHEMA_DIR/templates 之内）。
    """
    template_file = SCHEMA_DIR / "templates" / template_path
    if not template_file.exists():
        raise FileNotFoundError(f"Template not found: {template_file}")
    return template_file.read_text(encoding="utf-8")


# ── 名称校验 ───────────────────────────────────────────────────────


def _validate_name(name: str) -> Optional[str]:
    """kebab-case 名称校验；合法返回 None，否则返回具体错误信息。"""
    if not isinstance(name, str):
        # 非字符串入参的防御（item e594012e94b6）：否则 truthy 非字符串（如 int）
        # 会在 KEBAB_RE.fullmatch 处裸抛 TypeError。文案按本模块英文风格就地输出，
        # 不透传单源 validate_spec_name 的中文消息（item 9ead5b045f00）。
        return f"Change name must be a string, got {type(name).__name__}"
    if not name:
        return "Change name cannot be empty"
    # 与单源 validate_spec_name 同款 UTF-8 字节预检（item 5129708366fa）：
    # 创建侧不放行超长名——否则消费侧（write_scheduling_kick 信号文件名、
    # parse_verify_progress 路径穿越防护）会拒绝已创建的 spec，且 >255 字节
    # 名走到 mkdir 时以裸 OSError(ENAMETOOLONG) 冒出而非本函数调用方按契约
    # 兜住的 ValueError。上限与判定引 spec_naming 单源常量
    # MAX_SPEC_NAME_BYTES（item dd667bf16e41，勿另立同值字面量），文案按本
    # 模块英文风格就地输出（item 9ead5b045f00），不透传单源中文消息。
    try:
        name_bytes = len(name.encode("utf-8"))
    except UnicodeEncodeError:
        # 含未配对代理字符无法按 UTF-8 计长，与单源同口径归入「不合法」。
        return f"Change name contains invalid characters (not UTF-8 encodable): {name[:32]!r}…"
    if name_bytes > MAX_SPEC_NAME_BYTES:
        return (
            f"Change name too long ({name_bytes} bytes, "
            f"limit {MAX_SPEC_NAME_BYTES}): {name[:32]!r}…"
        )
    if not KEBAB_RE.fullmatch(name):
        if re.search(r"[A-Z]", name):
            return "Change name must be lowercase (use kebab-case)"
        if re.search(r"\s", name):
            return "Change name cannot contain spaces (use hyphens instead)"
        if "_" in name:
            return "Change name cannot contain underscores (use hyphens instead)"
        if name.startswith("-"):
            return "Change name cannot start with a hyphen"
        if name.endswith("-"):
            return "Change name cannot end with a hyphen"
        if "--" in name:
            return "Change name cannot contain consecutive hyphens"
        if re.search(r"[^a-z0-9-]", name):
            return "Change name can only contain lowercase letters, numbers, and hyphens"
        if name[0].isdigit():
            return "Change name must start with a letter"
        return "Change name must follow kebab-case convention (e.g., add-auth, refactor-db)"
    return None


def _resolve_change_dir(project_root: Path, name: str) -> Path:
    """校验 kebab-case 名称并定位已存在的 change 目录，status/instructions 共用。

    与 new_change 同口径校验（code-review item d708be010937）：name 未校验即拼
    路径，含 ../ 时 change_dir 可越出项目根。抽出共用前置块，避免两处错误文案
    与校验口径人工同步漂移（code-review item ddaf75e87ba9）。

    Raises:
        ValueError: 名称非 kebab-case，或 change 目录不存在。
    """
    error = _validate_name(name)
    if error:
        raise ValueError(error)

    change_dir = project_root / "spec" / "changes" / name
    if not change_dir.is_dir():
        raise ValueError(f"Change '{name}' not found at {change_dir}")
    return change_dir


# ── change 脚手架 ──────────────────────────────────────────────────


def new_change(project_root: Path, name: str) -> Path:
    """创建 change 脚手架：建立目录并写入 `.spec.yaml`。

    Raises:
        ValueError: 名称非 kebab-case，或同名 change 已存在（不覆盖；仅无
            `.spec.yaml` 的空目录视作中断残留半成品，清理后重建复用同名）；
            schema 制品缺件（写盘前前置 `load_schema()` 校验——避免半成品
            目录落盘后 status/instructions 才以 FileNotFoundError 暴露，
            v0.1.1 Windows 部署实录 A1r：codeload tarball 不含 schemas/）。
    """
    error = _validate_name(name)
    if error:
        raise ValueError(error)

    # 写盘前置校验：schema 缺件时干净失败（exit 非 0、零落盘），文案带
    # 修复指引（install.md §3A 注记从 codeload tarball 补齐 schemas/）。
    try:
        load_schema()
    except FileNotFoundError as e:
        raise ValueError(
            "制品缺件：spec-driven schema 不存在（"
            f"{e}）。按 install.md §3A 注记从 codeload tarball 补齐 "
            "schemas/ 目录，或升级 ≥ v0.1.2。"
        ) from None

    change_dir = project_root / "spec" / "changes" / name
    if change_dir.is_dir() and not any(change_dir.iterdir()):
        # 中断残留宽容判定（code-review item 04a641b0763b）：mkdir 与写 .spec.yaml
        # 两步之间被外部强制终止（kill/断电）时空目录已落盘，进程内回滚段不执行，
        # 此后同名重试恒命中 already exists 永久阻塞。空目录（零条目）是半成品
        # 脚手架的精确签名——真同名 change 至少含 .spec.yaml；非空目录或同名
        # 非目录一律仍按已存在拒绝，不吞用户数据。清掉残留后走下方建目录+写盘
        # 路径复用同名重建；rmtree 静默失败时由 mkdir 原子判重兜底回旧语义。
        shutil.rmtree(change_dir, ignore_errors=True)
    elif change_dir.exists():
        raise ValueError(f"Change '{name}' already exists at {change_dir}")

    try:
        # 原子建目录判重：并发同名调用只有一个能创建成功，避免先检查后创建的竞态覆写。
        change_dir.mkdir(parents=True)
    except FileExistsError:
        raise ValueError(f"Change '{name}' already exists at {change_dir}") from None
    # [fenix-ignore:e81928515ea8] .spec.yaml created 属渲染/对账面（无计算消费方）：本地裸日期与 fix-cr 草稿（code_review now_local().strftime，SPEC-B 批④收拢）及 evo 草稿（evolution，item d5d52cddf5d6「不用 UTC 日期」）同族同口径，单改 UTC 反致同树双口径；date.today() 不在 timelib AST 守卫禁用面。
    # locale 默认值在脚手架机械写入（add-spec-metadata-defaults-and-lint 1.1 /
    # design D1）：项目与 SPEC 同语言的常见情形不再依赖起草 agent 自觉写
    # locale 行；以其他语言起草时由 fenix-new 技能改写该行。project_locale
    # 局部导入防环（core.i18n ↔ 消费方包的导入顺序耦合，与 spec_locale 读侧
    # 同款先例）；导入或解析失败按 fail-open 回退 zh（与 project_locale 自身
    # 的兜底承诺同口径——缺失合法，读侧回退项目 locale，写侧不阻塞立项）。
    try:
        from core.i18n import project_locale

        spec_locale_value = project_locale(project_root)
    except Exception:  # noqa: BLE001 — 导入/解析失败一律回退 zh，不阻塞立项
        spec_locale_value = "zh"
    metadata = (
        f"schema: {DEFAULT_SCHEMA}\n"
        f"created: {date.today().isoformat()}\n"
        f"locale: {spec_locale_value}\n"
    )
    try:
        (change_dir / ".spec.yaml").write_text(metadata, encoding="utf-8")
    except Exception:
        # 回滚半成品脚手架：写失败残留的空目录会以 already exists 永久阻塞同名重试。
        shutil.rmtree(change_dir, ignore_errors=True)
        raise
    return change_dir


# ── artifact 状态计算 ──────────────────────────────────────────────


def _is_glob_pattern(pattern: str) -> bool:
    return any(ch in pattern for ch in ("*", "?", "["))


def _artifact_output_exists(change_dir: Path, generates: str) -> bool:
    """判断 artifact 的 `generates` 是否有产出文件。

    简单路径按文件存在判定；glob 模式（如 `specs/**/*.md`）以存在任意匹配文件判定。

    信任前提（code-review item d6e46b953912）：generates 取自 vendored schema
    （随仓库分发的可信源），不做穿越校验——generates 含 .. 时（直拼或 glob）可
    越出 change_dir 判定任意路径的存在性。若未来开放项目级 schema 覆盖，此入口
    须加 resolve 后前缀归属校验（落点须在 change_dir 之内）。
    """
    if not _is_glob_pattern(generates):
        return (change_dir / generates).is_file()
    return any(Path(p).is_file() for p in glob.glob(str(change_dir / generates), recursive=True))


def _detect_completed(change_dir: Path, schema: Dict[str, Any]) -> Set[str]:
    if not change_dir.is_dir():
        return set()
    return {
        artifact["id"]
        for artifact in schema["artifacts"]
        if _artifact_output_exists(change_dir, artifact["generates"])
    }


def _get_next_artifacts(schema: Dict[str, Any], completed: Set[str]) -> Set[str]:
    """全部依赖已完成且自身未完成的 artifact（可立即创建）。"""
    return {
        artifact["id"]
        for artifact in schema["artifacts"]
        if artifact["id"] not in completed
        and all(req in completed for req in artifact.get("requires", []))
    }


def _get_blocked(schema: Dict[str, Any], completed: Set[str]) -> Dict[str, List[str]]:
    """返回 blocked artifact 与其未完成依赖（missingDeps，排序稳定）。"""
    blocked: Dict[str, List[str]] = {}
    for artifact in schema["artifacts"]:
        if artifact["id"] in completed:
            continue
        unmet = sorted(req for req in artifact.get("requires", []) if req not in completed)
        if unmet:
            blocked[artifact["id"]] = unmet
    return blocked


def _get_build_order(schema: Dict[str, Any]) -> List[str]:
    """Kahn 拓扑排序，拓扑排序输出确定性（与上游 vendored schema 的 getBuildOrder 一致）。"""
    in_degree = {a["id"]: len(a.get("requires", [])) for a in schema["artifacts"]}
    dependents: Dict[str, List[str]] = {a["id"]: [] for a in schema["artifacts"]}
    for artifact in schema["artifacts"]:
        for req in artifact.get("requires", []):
            if req not in in_degree:
                # 悬空 requires（指向未声明 artifact）：跳过建边，依赖永不满足、
                # artifact 不入拓扑序，与 _get_blocked 的 blocked 语义一致而非 KeyError。
                continue
            dependents[req].append(artifact["id"])

    queue = sorted(aid for aid, deg in in_degree.items() if deg == 0)
    result: List[str] = []
    while queue:
        current = queue.pop(0)
        result.append(current)
        newly_ready = []
        for dep in dependents[current]:
            in_degree[dep] -= 1
            if in_degree[dep] == 0:
                newly_ready.append(dep)
        queue.extend(sorted(newly_ready))
    if len(result) != len(in_degree):
        # 拓扑序残缺时区分根因（code-review item c5a932a9bc83）：悬空 requires 与
        # 环依赖都表现为 artifact 永不入队，按各自成员分别告警，避免排障者按 cycle
        # 文案在 schema 里找环扑空；仅告警不抛错（vendored schema 无环）。
        unreachable = sorted(set(in_degree) - set(result))
        unreachable_set = set(unreachable)
        dangling = sorted(
            artifact["id"]
            for artifact in schema["artifacts"]
            if artifact["id"] in unreachable_set
            and any(req not in in_degree for req in artifact.get("requires", []))
        )
        cyclic = sorted(unreachable_set.difference(dangling))
        if dangling:
            _LOGGER.warning(
                "Dangling requires in schema '%s': artifacts requiring undeclared "
                "ids, never reachable in build order: %s",
                schema.get("name", DEFAULT_SCHEMA),
                dangling,
            )
        if cyclic:
            _LOGGER.warning(
                "Dependency cycle in schema '%s': artifacts never reachable in "
                "build order: %s",
                schema.get("name", DEFAULT_SCHEMA),
                cyclic,
            )
    return result


def status(project_root: Path, name: str) -> Dict[str, Any]:
    """计算 change 的 artifact 完成状态，输出状态 JSON（与上游 vendored schema 的 `status --json` 同构）。

    Raises:
        ValueError: 名称非 kebab-case，change 不存在，或 schema 校验失败
            （经 load_schema 抛出）。
        FileNotFoundError: schema.yaml 缺失（经 load_schema 抛出）。
    """
    # 名称校验 + change 目录定位收口 _resolve_change_dir（code-review item ddaf75e87ba9）。
    change_dir = _resolve_change_dir(project_root, name)

    schema = load_schema()
    completed = _detect_completed(change_dir, schema)
    ready = _get_next_artifacts(schema, completed)
    blocked = _get_blocked(schema, completed)

    artifacts = []
    for artifact in schema["artifacts"]:
        if artifact["id"] in completed:
            artifacts.append(
                {
                    "id": artifact["id"],
                    "outputPath": artifact["generates"],
                    "status": "done",
                }
            )
        elif artifact["id"] in ready:
            artifacts.append(
                {
                    "id": artifact["id"],
                    "outputPath": artifact["generates"],
                    "status": "ready",
                }
            )
        else:
            artifacts.append(
                {
                    "id": artifact["id"],
                    "outputPath": artifact["generates"],
                    "status": "blocked",
                    "missingDeps": blocked.get(artifact["id"], []),
                }
            )

    build_order = _get_build_order(schema)
    order_map = {aid: idx for idx, aid in enumerate(build_order)}
    # 回退值取 len(build_order) 而非 0（code-review item 482caa99457a）：悬空
    # requires/环依赖 artifact 不入拓扑序，回退 0 会与首位 artifact 同键、排序
    # 后窜到列表最前——回退末位序号使其排在所有可拓扑排序的 artifact 之后。
    artifacts.sort(key=lambda a: order_map.get(a["id"], len(build_order)))

    apply = schema.get("apply") or {}
    # 显式判空（code-review item c75680ee1793）：requires: [] 是「无前置」的
    # 合法声明，`or` 回退会因空列表 falsy 把语义误扩为全部 artifact 前置。
    reqs = apply.get("requires")
    apply_requires = reqs if reqs is not None else [a["id"] for a in schema["artifacts"]]

    return {
        "changeName": name,
        "schemaName": schema.get("name", DEFAULT_SCHEMA),
        "isComplete": len(completed) == len(schema["artifacts"]),
        "applyRequires": apply_requires,
        "artifacts": artifacts,
    }


# ── instructions 解析 ──────────────────────────────────────────────


def _artifact_by_id(schema: Dict[str, Any], artifact_id: str) -> Optional[Dict[str, Any]]:
    return next((a for a in schema["artifacts"] if a["id"] == artifact_id), None)


def instructions(project_root: Path, artifact_id: str, name: str) -> Dict[str, Any]:
    """返回指定 artifact 的生成指引（模板 + 指令 + 依赖信息）。

    Raises:
        ValueError: 名称非 kebab-case，change 不存在或 artifact 不在 schema 中。
        FileNotFoundError: schema.yaml 或 artifact 模板文件缺失
            （分别经 load_schema/_load_template 抛出）。
    """
    # 名称校验 + change 目录定位收口 _resolve_change_dir（code-review item ddaf75e87ba9）。
    change_dir = _resolve_change_dir(project_root, name)

    schema = load_schema()
    schema_name = schema.get("name", DEFAULT_SCHEMA)
    artifact = _artifact_by_id(schema, artifact_id)
    if not artifact:
        raise ValueError(f"Artifact '{artifact_id}' not found in schema '{schema_name}'")

    template = _load_template(artifact["template"])
    completed = _detect_completed(change_dir, schema)

    dependencies = []
    for req in artifact.get("requires", []):
        dep = _artifact_by_id(schema, req)
        dependencies.append(
            {
                "id": req,
                "done": req in completed,
                "path": dep["generates"] if dep else req,
                "description": (dep.get("description") or "") if dep else "",
            }
        )

    unlocks = sorted(a["id"] for a in schema["artifacts"] if artifact_id in a.get("requires", []))

    # description/instruction 用 `or ""` 归一（code-review item c8754f670984）：
    # `get(key, "")` 只兜键缺失，YAML 写作 `description:` 的显式空值会以 None 透传。
    return {
        "changeName": name,
        "artifactId": artifact_id,
        "schemaName": schema_name,
        "changeDir": str(change_dir.resolve()),
        "outputPath": artifact["generates"],
        "description": (artifact.get("description") or ""),
        "instruction": (artifact.get("instruction") or ""),
        "template": template,
        "dependencies": dependencies,
        "unlocks": unlocks,
    }
