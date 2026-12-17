"""harness/claude_adapter.py — claude CLI harness adapter（add-harness-adapter-layer 2.x）。

「平移不是重写」（design D3）：命令构造、隔离 settings（原
``AgentRunner._build_isolated_settings``/``_ensure_agent_config_dir``）、env
路由与 banned env 清理（原 ``_run_claude`` 5676-5746 段与
core.agent_env_keys 消费点）整体平移进本模块，对同一 SpawnRequest 产出与
平移前逐字节相等的 SpawnSpec（快照测试 test_harness_claude_snapshot.py
以平移前金样本锁定）。``_run_claude`` 的「有意单体」注记由本模块替代其
命令构造职能后解除。

依赖方向（design D8）：本模块只依赖 stdlib 与既有纯工具模块
（core.agent_env_keys / core.agent_runner.session / core.agent_runner.
provider_circuit——后两者惰性 import），MUST NOT import runner/event_bus/
admin_monitor。
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from core.agent_env_keys import AGENT_RUN_BANNED_ENV_KEYS
from core.fs_utils import atomic_write_text
from core.agent_runner.harness.protocol import (
    ENV_MODE_AGENT_RUN,
    ENV_MODE_CLEAN,
    ENV_MODE_INHERIT,
    PROMPT_TRANSPORT_ARGV,
    PROMPT_TRANSPORT_STDIN,
    STDERR_CLASS_CLI_NOISE,
    STDERR_CLASS_UNRECOGNIZED_MODEL,
    STDERR_CLASS_GENERIC,
    HarnessAdapter,
    HarnessCapabilities,
    SpawnRequest,
    SpawnSpec,
    default_worktree_pgrep_patterns,
)

__all__ = [
    "ClaudeAdapter",
    "build_isolated_settings",
    "ensure_agent_config_dir",
    "ISOLATED_SETTINGS_SCHEMA_VERSION",
]


# fix-agent-lane-efficiency D1：隔离 settings.json 内容版本标记（原
# AgentRunner.ISOLATED_SETTINGS_SCHEMA_VERSION 单点平移）。旧版本（无 env
# 子代理模型映射）settings.json 在已部署机器上已存在（ensure_agent_config_dir
# 现行「marker 已存在即 return」会永不重建）——实现版本标记 + 内容不匹配时
# 原子重写，使新映射在存量隔离目录上也生效。
ISOLATED_SETTINGS_SCHEMA_VERSION = 2

# code-review item 70b377c3f451：settings.json 内记录本份内容的归属模型
# （provider_model 原值，含空串），供并发异模型仲裁比对（见
# ensure_agent_config_dir docstring「并发异模型」段）。
ISOLATED_SETTINGS_OWNER_MODEL_KEY = "_owner_model"

# 模型派生键集合：env 段整体（四键取值均单值派生自
# subagent_model_override → provider_model）与 owner 记账键。剥离这两键后
# 的「模型无关视图」用于判定内容不匹配是「并发车道异模型」还是「真实
# 内容漂移」（schema 版本/plugins/hooks/损坏/旧版）。
_MODEL_DERIVED_SETTINGS_KEYS = ("env", ISOLATED_SETTINGS_OWNER_MODEL_KEY)


def _model_free_view(settings_dict: dict) -> dict:
    """剥离模型派生键后的 settings 视图（并发异模型仲裁用，见上）。"""
    return {
        k: v
        for k, v in settings_dict.items()
        if k not in _MODEL_DERIVED_SETTINGS_KEYS
    }


def build_isolated_settings(
    project_root: Path | str, provider_model: str = "", config: Optional[dict] = None
) -> dict:
    """构造隔离 settings.json：enabledPlugins / hooks / env 子代理模型映射。

    原迹：AgentRunner._build_isolated_settings（spec D2/D3），除 self 依赖
    收敛为显式参数（project_root/config）外逐行平移。从 ~/.claude/settings.json
    复制 enabledPlugins（缺省 superpowers）。hooks 从 .fenix/agent-settings.json
    复制（PreToolUse block-image-read）。不复制宿主 ~/.claude/settings.json 的
    env 模型名映射——那属于 cc-switch 网关、对直连 Provider 无用且有毒化子代
    理解析的风险（如陈旧 hy3）。Provider 的 ANTHROPIC_MODEL/BASE_URL/API_KEY
    经进程 env 注入。

    provider_model（直连 Provider 车道）非空时，额外注入一段**按该 provider
    重算**的 env 模型映射——CLAUDE_CODE_SUBAGENT_MODEL 与
    ANTHROPIC_DEFAULT_{OPUS,SONNET,HAIKU}_MODEL 均映射到 provider 自身模型，
    取值优先级为 agents.subagent_model_override（非空）→ provider_model。这使
    子代理 tier 解析永不回落到宿主 cc-switch 的官方模型名（直连 Provider 无此
    模型 → model_not_found 404）。provider_model 为空（未分配 provider，走默认
    网关）时不写任何 env——该路径行为与变更前逐字节一致。
    """
    settings: Dict[str, Any] = {}
    source: Dict[str, Any] = {}
    home_settings = Path.home() / ".claude" / "settings.json"
    try:
        if home_settings.is_file():
            loaded = json.loads(home_settings.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                source = loaded
    except (OSError, json.JSONDecodeError, UnicodeDecodeError, RecursionError):
        # 非法 UTF-8 字节（磁盘损坏/外部工具误写）与坏 JSON 同路降级为空
        # source（口径对齐 admin_store._read_unlocked）。RecursionError 非
        # ValueError 子类（RuntimeError 系）：手编 settings 含数千层嵌套时
        # json 解析递归爆栈，同样降级，不向 run 构造链上抛（口径对齐
        # core/knowledge.py b100c02039bb / ec2f7257ae78）。
        source = {}

    plugins = source.get("enabledPlugins")
    if isinstance(plugins, dict) and plugins:
        settings["enabledPlugins"] = plugins
    else:
        settings["enabledPlugins"] = {"superpowers@claude-plugins-official": True}

    agent_settings = Path(project_root) / ".fenix" / "agent-settings.json"
    if agent_settings.is_file():
        try:
            loaded = json.loads(agent_settings.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("hooks"), dict):
                settings["hooks"] = loaded["hooks"]
            else:
                # 读侧降级与写侧 e207cc39ba4b 同口径 WARNING 留痕（item
                # e473eff35cba）：无留痕则运维无法察觉 agent 以缺 PreToolUse
                # hook（block-image-read 等）的降级配置运行。
                logger.warning(
                    "build_isolated_settings: %s 缺合法 hooks 段"
                    "（顶层非 dict 或 hooks 非 dict），隔离配置以无 hooks"
                    "降级", agent_settings,
                )
        except (OSError, json.JSONDecodeError, UnicodeDecodeError, RecursionError) as e:
            # RecursionError 非 ValueError 子类（RuntimeError 系）：手编文件
            # 数千层嵌套时 json 解析递归爆栈，与坏 JSON 同路降级（口径对齐
            # core/knowledge.py b100c02039bb）。降级留痕与写侧 e207cc39ba4b
            # 同口径（item e473eff35cba），不改变降级行为本身。
            logger.warning(
                "build_isolated_settings: %s 读取失败，隔离配置以无 hooks"
                "降级: %s", agent_settings, e,
            )

    if provider_model:
        # provider 作用域内重建的子代理模型映射（非复制宿主 cc-switch 映射）。
        # 取值优先级：agents.subagent_model_override（非空）→ provider 自身 model。
        from core.config import ConfigLoader as _CLSubagentModel

        cfg = config or {}
        subagent_model = (
            _CLSubagentModel.get_subagent_model_override(cfg)
            or provider_model
        )
        settings["env"] = {
            "CLAUDE_CODE_SUBAGENT_MODEL": subagent_model,
            "ANTHROPIC_DEFAULT_OPUS_MODEL": subagent_model,
            "ANTHROPIC_DEFAULT_SONNET_MODEL": subagent_model,
            "ANTHROPIC_DEFAULT_HAIKU_MODEL": subagent_model,
        }
    return settings


# fenixd. 可传播层级（对齐 one_shot.py；core/ 禁止裸 getLogger(__name__)）。
# 隔离配置写失败是不向上抛的降级语义，无留痕则运维无法察觉 agent 以缺
# hooks/模型映射的降级配置运行（code-review item e207cc39ba4b）。
logger = logging.getLogger("fenixd.agent_runner.harness.claude_adapter")


def ensure_agent_config_dir(
    project_root: Path | str,
    provider_name: str,
    provider_model: str = "",
    config: Optional[dict] = None,
) -> Path:
    """按需生成并返回 Provider 的隔离配置目录（spec D1/D2/D5）。

    原迹：AgentRunner._ensure_agent_config_dir，除 self 依赖收敛为显式参数
    外逐行平移（含 mkstemp 原子写与 symlink 补建两条 code-review 修复）。

    目录：<project_root>/.fenix/agent-config/<provider_name>/，含 settings.json
    与指向 ~/.claude 的 skills/plugins symlink（源目录不存在则跳过，优雅降级）。
    幂等：settings.json 已存在且内容与将写入内容一致（含 schema 版本标记）则
    跳过重建；存在旧版/内容不匹配时原子重写（tempfile + os.replace，保留既有
    symlink）。并发首次创建由原子 mkdir + temp+rename 写文件兜底。

    并发异模型（code-review item 70b377c3f451）：同一 provider_name 的两条
    并发车道可能分配到不同 model（provider 链元素级模型下不同角色各取不同
    元素），各自产物仅 env 模型映射不同。写侧在 settings 中记录
    _owner_model 归属模型仲裁：现有内容与本次产物「模型无关视图」一致、仅
    模型映射不同且现有归属模型 ≠ 本次 provider_model 时，判定为并发车道
    异模型交错——保留现有 settings.json 不重写（先写者胜出），仅 WARNING
    留痕（本次 run 子代理 tier 映射沿用现有内容，主车道 ANTHROPIC_MODEL
    经进程 env 注入不受影响）；模型无关内容有漂移（旧版/schema/plugins/
    hooks/损坏）仍走原子重写自愈，存量目录的映射升级路径不变。

    「先写者胜出」非零窗保证（code-review item 593fdcb4a3f6）：仲裁分支与
    首建判定都基于函数入口的读取快照，首建竞态窗口内后完成者本可无留痕
    覆盖先写者。写入路径在 rename 前重读现态收窄窗口（重读仍为异模型
    owner 且模型无关视图一致即放弃写入并 WARNING 留痕），仅重读到 rename
    之间的微小间隙仍属后写者胜出。
    """
    project_root = Path(project_root)
    # 写侧命名契约防线（code-review item 9736c2cea040，比照
    # spec_naming.validate_spec_name 的写侧拼接点校验范式）：provider_name
    # 直接拼进隔离目录路径，含「..」/「/」成分或绝对路径时会逸出
    # agent-config 目录写文件。provider 名非 SPEC 名（既有配置允许非
    # kebab-case 名），做成分白名单而非 kebab 正则：非空字符串、不含路径
    # 分隔符/NUL、不为「.」「..」即视为安全成分。非法值 WARNING 降级返回
    # agent-config 根目录（不建目录不写文件，与 mkdir 失败降级路径同形，
    # 不向上抛）——目录仍锁定在项目内，无逸出。
    if (
        not isinstance(provider_name, str)
        or provider_name in ("", ".", "..")
        or any(sep in provider_name for sep in ("/", "\\", "\x00"))
    ):
        logger.warning(
            "ensure_agent_config_dir: provider_name 含非法路径成分"
            "（%r），降级使用 agent-config 根目录"
            "（无隔离配置，无 hooks/模型映射/symlink）", provider_name,
        )
        return project_root / ".fenix" / "agent-config"
    cfg_dir = project_root / ".fenix" / "agent-config" / provider_name
    marker = cfg_dir / "settings.json"
    settings = build_isolated_settings(project_root, provider_model, config)
    settings["_schema_version"] = ISOLATED_SETTINGS_SCHEMA_VERSION
    # 70b377c3f451：记录归属模型（含空串——provider_model 为空时无 env 段，
    # 记账值仍落，保证仲裁比对两侧形态一致）。
    settings[ISOLATED_SETTINGS_OWNER_MODEL_KEY] = provider_model
    try:
        cfg_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        # 不向上抛的降级语义不变，但按 e207cc39ba4b 同口径 WARNING 留痕：
        # 目录缺席时 settings.json 与 skills/plugins symlink 均无从谈起。
        logger.warning(
            "ensure_agent_config_dir: 隔离配置目录创建失败"
            "（agent 以降级配置运行，无 hooks/模型映射/symlink）: %s", e,
        )
        return cfg_dir

    def _write_atomic() -> None:
        # W2 收敛：mkstemp 唯一临时文件（固定 .settings.tmp 在并发首建/重写
        # 时交错截断写坏 settings.json）+ replace 前刷缓冲并 fsync（code-
        # review item 161e36c1913c，掉电时 settings.json 不以空/部分内容经
        # rename 落位）单源于 core.fs_utils.atomic_write_text；现行口径经
        # 参数显式表达——settings.json 保持 mkstemp 0600 不放宽、不刷父目录。
        # 593fdcb4a3f6：rename 前重读现态收窄首建竞态窗口——上方仲裁分支
        # 与 marker.is_file() 首建判定都基于函数入口的读取快照，两车道并发
        # 首建（双侧都观测到 marker 缺席）或快照读后错峰交错时，后完成者
        # 会无留痕覆盖先写者，且先写车道此后每次 run 都命中 70b377c3f451
        # 仲裁分支持续沿用错车道映射。此处重读：现态已是异模型 owner 且
        # 模型无关视图一致 → 放弃写入并 WARNING 留痕（对齐上方仲裁分支
        # 形态），先写者内容保留；重读到同模型 owner、无 owner 存量或真实
        # 漂移则维持既有重写/自愈语义不变。放弃写入时调用侧照常补 symlink
        # 并返回（与仲裁分支收尾同形），无需区分返回值。
        try:
            current = json.loads(marker.read_text(encoding="utf-8"))
            if isinstance(current, dict):
                current_owner = current.get(ISOLATED_SETTINGS_OWNER_MODEL_KEY)
                if (
                    current_owner is not None
                    and current_owner != provider_model
                    and _model_free_view(current) == _model_free_view(settings)
                ):
                    logger.warning(
                        "ensure_agent_config_dir: 同 provider（%s）并发车道"
                        "首建竞态（rename 前重读发现现有 owner_model=%r，"
                        "本次 provider_model=%r），放弃写入保留现有 "
                        "settings.json（先写者优先，本次 run 子代理 tier "
                        "映射沿用现有内容）",
                        provider_name, current_owner, provider_model,
                    )
                    return
        except (OSError, json.JSONDecodeError, UnicodeDecodeError, RecursionError):
            # 与 marker.is_file() 分支同口径：读失败/坏 JSON 按现态未知
            # 继续，不为竞态检查引入新的失败路径。
            pass
        atomic_write_text(
            marker,
            json.dumps(settings, ensure_ascii=False, indent=2),
            apply_mode=False,
            fsync_parent=False,
        )

    # symlink 补建提取为小函数，marker 已存在的两条早退 return 路径同样执行
    # ——首次创建时建链失败（OSError 仅 WARNING 留痕）或事后被清理的隔离
    # 目录（含悬空链接）借此自愈，子代理能力不再静默降级。
    def _ensure_symlinks() -> None:
        # 幂等：源目录不存在则跳过（优雅降级）；链接已在则不重建。存在性
        # 判定用 lexists（不跟随链接）：悬空 symlink（指向已清理的目标）的
        # exists() 返回 False，但路径项仍在，symlink_to 会抛 FileExistsError
        # ——先 unlink 摘除旧链接项再重建，自愈语义才对悬空形态生效。
        for name in ("skills", "plugins"):
            src = Path.home() / ".claude" / name
            dst = cfg_dir / name
            try:
                if not src.is_dir():
                    continue
                if os.path.lexists(dst):
                    if dst.is_symlink() and not dst.exists():
                        dst.unlink()
                    else:
                        # 有效链接或真实目录已在，不重建
                        continue
                dst.symlink_to(src, target_is_directory=True)
            except OSError as e:
                logger.warning(
                    "ensure_agent_config_dir: %s symlink 补建失败"
                    "（子代理能力降级，无 skills/plugins）: %s", name, e,
                )

    if marker.is_file():
        # 提到 try 外初始化（Any：坏 JSON/非 dict 形态按下方「不匹配」降级），
        # 70b377c3f451 的并发异模型仲裁需要.loads 结果存活引用。
        existing: Any = None
        try:
            existing = json.loads(marker.read_text(encoding="utf-8"))
            if isinstance(existing, dict) and existing == settings:
                _ensure_symlinks()
                return cfg_dir
        except (OSError, json.JSONDecodeError, UnicodeDecodeError, RecursionError):
            # 非 UTF-8 字节（外部误写/磁盘损坏）与坏 JSON 同路降级：内容视为
            # 不匹配走下方原子重写路径（口径对齐 build_isolated_settings 与
            # admin_store._read_unlocked），不向 agent run 构造链上抛。
            # RecursionError 非 ValueError 子类（RuntimeError 系）：手编
            # settings 含数千层嵌套时 json 解析递归爆栈，同路按不匹配重写。
            pass
        # 并发异模型仲裁（70b377c3f451）：无 owner 记账的存量文件（旧版 v2
        # 部署残留）不适用仲裁（owner=None → 走下方重写收编并补记账）；有
        # owner 且 ≠ 本次模型、且模型无关视图一致时，差异只能来自另一条
        # 并发车道的模型映射——保留现有内容不重写（先写者胜出），避免后写
        # 者覆盖先写者、先 spawn 的子代理读到别车道模型映射（同 provider
        # 同 model 的重复写因内容全等在上方早退，不经此分支）。owner 与本次
        # 模型相同但内容仍不匹配、或模型无关视图漂移 → 仍按真实漂移重写。
        # owner 判据用 is not None 而非真值测试（item fcbf24351e52）：记账
        # 约定「含空串」（provider_model 为空时仍落 ""），空串是有效记账
        # 值，真值短路会把它误判成「无 owner」放行无条件重写。
        if isinstance(existing, dict):
            existing_owner = existing.get(ISOLATED_SETTINGS_OWNER_MODEL_KEY)
            if (
                existing_owner is not None
                and existing_owner != provider_model
                and _model_free_view(existing) == _model_free_view(settings)
            ):
                logger.warning(
                    "ensure_agent_config_dir: 同 provider（%s）并发车道模型"
                    "映射冲突（现有 owner_model=%r，本次 provider_model=%r），"
                    "保留现有 settings.json 不重写（先写者优先，本次 run 子代"
                    "理 tier 映射沿用现有内容）", provider_name, existing_owner,
                    provider_model,
                )
                _ensure_symlinks()
                return cfg_dir
        # 内容不匹配（旧版无 env / 用户改过 / 损坏）→ 原子重写（幂等陷阱处置）
        try:
            _write_atomic()
        except OSError as e:
            # 不向上抛的降级语义不变，但 WARNING 留痕（code-review item
            # e207cc39ba4b）：settings.json 缺失/停留旧版意味着 PreToolUse
            # hook（block-image-read）与子代理模型映射全部缺席
            logger.warning(
                "ensure_agent_config_dir: 隔离 settings.json 重写失败"
                "（agent 以降级配置运行，无 hooks/模型映射）: %s", e,
            )
        _ensure_symlinks()
        return cfg_dir

    try:
        _write_atomic()
    except OSError as e:
        logger.warning(
            "ensure_agent_config_dir: 隔离 settings.json 首建失败"
            "（agent 以降级配置运行，无 hooks/模型映射）: %s", e,
        )

    _ensure_symlinks()
    return cfg_dir


def _claude_settings_path(project_root: Path | str) -> Optional[str]:
    """agent 专用 settings 注入路径：.fenix/agent-settings.json 存在才返回。

    原迹：_run_claude 5737-5742（PreToolUse hook：阻止 Read 图片文件等——
    模型不支持图像输入，读截图会把图片送进对话导致 400 整轮失败）。不存在
    返回 None（不注入，行为不变）。
    """
    p = Path(project_root) / ".fenix" / "agent-settings.json"
    return str(p) if p.exists() else None


def _pop_stale_auth_token(
    env: Dict[str, str], env_overrides: Optional[Dict[str, str]]
) -> None:
    """Provider 链覆盖生效时清除继承的 ANTHROPIC_AUTH_TOKEN（agent-run 与
    clean 两 env 口径共用的清理门，item 18eb107922db 收敛为同一助手）。

    claude-code 认证时 AUTH_TOKEN 优先于 API_KEY：env_overrides 以
    BASE_URL/API_KEY 路由到 Provider 覆盖端点而 ambient 残留 AUTH_TOKEN
    （如 supervisor/tmux 环境里残留的火山 ark token）时，请求以错误的
    Bearer 认证打到覆盖端点 → 401。清理门放宽（code-review item
    902af6a32271）：baseurl-only 链同样受此故障影响，BASE_URL/API_KEY
    任一覆盖即清；覆写自身显式携带 AUTH_TOKEN 时不清（env.update 已落
    显式值，尊重调用方意图）。空 overrides 短路。
    """
    if not env_overrides:
        return
    if (
        "ANTHROPIC_AUTH_TOKEN" not in env_overrides
        and (
            "ANTHROPIC_BASE_URL" in env_overrides
            or "ANTHROPIC_API_KEY" in env_overrides
        )
    ):
        env.pop("ANTHROPIC_AUTH_TOKEN", None)


def build_env(req: SpawnRequest) -> Optional[Dict[str, str]]:
    """按 SpawnRequest.env_mode 构造子进程 env（三种口径，见 protocol 常量）。

    - agent-run：主车道口径，与原 _run_claude 5675-5703 逐字节等价——
      os.environ 副本 + env_overrides 合并（Provider 覆盖生效时清除继承的
      ANTHROPIC_AUTH_TOKEN）+ FENIX_RUN_PROJECT_ROOT/FENIX_RUN_WORKTREE +
      CLAUDE_CODE_ENABLE_TODO_TOOLS 注入；
    - clean：一次性 spawn 口径——os.environ 副本剔除 agent-run 专用键
      （AGENT_RUN_BANNED_ENV_KEYS 单一口径），链覆盖时与 agent-run 同门
      清除残留 ANTHROPIC_AUTH_TOKEN（item 18eb107922db）；
    - inherit：返回 None（Popen 不传 env，完整继承——叙事通道现状）。
    """
    # 未知 env_mode fail-fast（code-review item 0e2abeaf2b12，与
    # build_spawn_spec 的 prompt_transport 校验同口径）：分支结构会使未知值
    # 静默落入末尾 agent-run 主车道，向本应 clean/inherit 口径的一次性 spawn
    # 注入 FENIX_RUN_* 等 agent-run 专用键（跨车道上下文污染）。
    if req.env_mode not in (ENV_MODE_INHERIT, ENV_MODE_CLEAN, ENV_MODE_AGENT_RUN):
        raise ValueError(
            f"不支持的 env_mode 值：{req.env_mode!r}"
            f"（合法值：{ENV_MODE_INHERIT!r}/{ENV_MODE_CLEAN!r}/{ENV_MODE_AGENT_RUN!r}）"
        )
    if req.env_mode == ENV_MODE_INHERIT:
        return None
    if req.env_mode == ENV_MODE_CLEAN:
        env = os.environ.copy()
        # agent-run 专用上下文键不进一次性 spawn 子进程环境（单一口径）
        for key in AGENT_RUN_BANNED_ENV_KEYS:
            env.pop(key, None)
        if req.env_overrides:
            # 覆写键按**键自身**再过同一剔除口径（对齐 dsh 侧
            # is_dsh_banned_env_key 的 BUG-01 修复形态）：否则覆写字典
            # 可把剔除键回灌进一次性子进程环境。
            env.update(
                {
                    key: value
                    for key, value in req.env_overrides.items()
                    if key not in AGENT_RUN_BANNED_ENV_KEYS
                }
            )
        # 链覆盖清理门与 agent-run 口径收敛（item 18eb107922db）：clean 车道
        # 携带 ANTHROPIC_BASE_URL/API_KEY 覆盖时，ambient 残留 AUTH_TOKEN
        # 同样会以错误 Bearer 认证打到覆盖端点 → 401，复用同一助手函数
        # （助手自带空 overrides 短路与「覆写显式携带 AUTH_TOKEN 不清」）。
        _pop_stale_auth_token(env, req.env_overrides)
        _ensure_sandbox_flag(env)
        return env
    # ── ENV_MODE_AGENT_RUN（主车道）────────────────────────────────────
    env = os.environ.copy()
    if req.env_overrides:
        env.update(req.env_overrides)
        _pop_stale_auth_token(env, req.env_overrides)

    # worktree 隔离纵深（2026-09-08 skill 基路径锚定事故）：把项目根与本次
    # worktree 交给 PreToolUse 守卫 hook（block-main-tree-write.py），拦截
    # 「skill 注入的主树绝对路径被模型锚定为项目根」导致的写主树。无 worktree
    # 的 run（cwd == 项目根）置空，hook 全放行、行为不变。
    # project_root 真值判断与 build_spawn_spec 的 verify-progress 段（code-
    # review item 9316c944b27f）对齐「None 不注入字面量 "None"」的意图，但
    # falsy 兜底不同：此处 None/空置空串（hook 全放行），彼处回退相对
    # Path('.fenix/verify-progress')。
    env["FENIX_RUN_PROJECT_ROOT"] = (
        str(req.project_root) if req.project_root else ""
    )
    env["FENIX_RUN_WORKTREE"] = (
        str(req.cwd) if str(req.cwd) != str(req.project_root) else ""
    )

    # 任务清单工具显式启用（2026-09-15 原地修复）。claude CLI 2.1.272 起把
    # TaskCreate/TaskUpdate/TaskGet/TaskList 收窄为「仅第一方模型默认提供」，
    # 网关模型不再默认注入——需 CLAUDE_CODE_ENABLE_TODO_TOOLS=1 显式 opt-in。
    # 整套 run-progress 链路全部依赖该工具族；统一注入对该族工具「不适用」的
    # 第一方模型无副作用（本就默认提供）。
    env["CLAUDE_CODE_ENABLE_TODO_TOOLS"] = "1"
    _ensure_sandbox_flag(env)
    return env


def _ensure_sandbox_flag(env: Dict[str, str]) -> None:
    """root 部署兜底：确保 claude 子进程环境携带 IS_SANDBOX=1（2026-11-05）。

    claude CLI 安全规则：以 root/sudo 运行且使用 bypass 权限模式（主车道恒
    注入 --permission-mode bypassPermissions，与 --dangerously-skip-permissions
    同触发 root 检查）时，除非环境携带 IS_SANDBOX=1，否则启动即拒
    （exit_code=1、0 rounds，stderr 引用 --dangerously-skip-permissions）。
    systemd 托管部署下 daemon 可能继承裸环境缺该键（fenix-desktop 事故：
    unit 未提升 EnvironmentFile 稿，arbiter/spec-review run 三连秒死、
    SPEC 冻结）——在 adapter 层统一兜底注入，与 .fenix/systemd.env 提升稿
    互为纵深。仅 root（os.geteuid() == 0）注入（geteuid 在非 Unix 平台
    不存在，按非 root 跳过）：CLI 的 root 拒识只在
    root 下生效，非 root 场景该键不被读取、注入无行为意义，跳过以保持
    CLI 自身安全防线不被无条件关闭（code-review item 9cfb7777e4ac，
    root 兜底语义不变）。
    """
    # geteuid 在非 Unix 平台不存在，按非 root 处理（比照 browser.py 守卫形态）
    if getattr(os, "geteuid", None) is None or os.geteuid() != 0:
        return
    env["IS_SANDBOX"] = "1"


def _to_int(value: Any) -> int:
    """容错整数化（语义对齐 dsh_adapter._to_int，同包各持私有副本、
    不跨模块收敛——session.py/_to_int 既有约定）：假值兜底 0；
    inf 经 OverflowError 一并入捕。"""
    try:
        return int(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0


class ClaudeAdapter(HarnessAdapter):
    """claude CLI harness adapter（ADR-271：现状全量平移，行为零变化）。"""

    name = "claude"

    # ── 进程边界入侧 ──────────────────────────────────────────────────
    def build_spawn_spec(self, req: SpawnRequest) -> SpawnSpec:
        """SpawnRequest → SpawnSpec（argv/env/stdin 逐字节确定性）。

        argv 形态（平移自 _run_claude 5719-5746 与五处一次性 spawn 点现状）::

            claude -p [<prompt>]
                    [--output-format stream-json --verbose]   # stream-json 必带 --verbose
                    [--output-format <fmt>]                   # 一次性 json 单发等
                    [--add-dir <cwd>]                         # 主车道
                    [--permission-mode <mode>]
                    [--add-dir <主树 verify-progress>]        # 车道化注入（runner 决定）
                    [--settings <path>]                       # agent-run 缺省推导；显式 settings_path 恒注入
                    [--model <model>] [--resume <session_id>]

        prompt 经 stdin 传入（transport=stdin，缺省）：argv 全文驻留
        /proc/<pid>/cmdline，且单参数受 ARG_MAX 约束；transport=argv 保持
        autodraft/describe 现状形态（prompt 紧随 -p）。

        W9 分层终止协议的隐含前提：transport=stdin 使 claude 进程以 stdin
        为 prompt 通道，进程生命周期内 stdin 保持打开——Windows 后端的
        第一跳优雅退出（kill_tree 先关 stdin 投递 EOF，claude CLI 读到
        EOF 即走正常收尾路径）正依赖此形态；argv 形态无此通道，Windows
        上退化为 CTRL_BREAK/TerminateProcess 两跳。pal.stdin_eof（Linux
        恒 False）按 SpawnSpec 实际管道形态生效，本函数无需分叉。
        """
        # 未知 prompt_transport fail-fast（与 resolve_adapter 对未知 harness
        # 同口径）：静默落 None 会让 prompt 既不进 argv 也不进 stdin，子进程
        # 以空输入启动（claude -p 挂起等待 stdin 或空跑）。
        if req.prompt_transport not in (
            PROMPT_TRANSPORT_STDIN, PROMPT_TRANSPORT_ARGV
        ):
            raise ValueError(
                f"不支持的 prompt_transport 值：{req.prompt_transport!r}"
                f"（合法值：{PROMPT_TRANSPORT_STDIN!r}/{PROMPT_TRANSPORT_ARGV!r}）"
            )
        # 回落留痕（add-harness-default-key-fallback 2.1）：SpawnRequest 无
        # provider 链（env_overrides 无 ANTHROPIC_BASE_URL/API_KEY）即回落
        # 形态——claude 现状环境继承 + CLI 默认档天然工作，行为零变化（快照
        # 锁定），仅对称发一次进程级 WARN 留痕（10-09 CLI 默认档别名拒识
        # 教训的观察面；进程×adapter 去重见 warn_harness_default_fallback）。
        if not (
            ((req.env_overrides or {}).get("ANTHROPIC_BASE_URL") or "").strip()
            or ((req.env_overrides or {}).get("ANTHROPIC_API_KEY") or "").strip()
        ):
            from core.agent_runner.harness import warn_harness_default_fallback

            warn_harness_default_fallback(self.name, req.agent_role or "")
        # A3 解析单源化（fix-spawn-attribution-hardening D1）：argv[0] 经
        # spawn_argv0 解析——仅 win32 用 which 结果替换裸名（npm 安装的
        # claude CLI 仅有 .cmd/.ps1 shim，裸名直达 CreateProcess 只补 .exe
        # 必败 WinError 2）；POSIX 裸名逐位不变（快照金样本不失配，可达性
        # 由预检层负责）。解析不到 → 既有 HARNESS_CLI_UNAVAILABLE_MARKER
        # fail-fast 语义（与预检同源判定），不再走通用重试链。
        from core.agent_runner.harness import (
            HarnessCliUnavailableError,
            harness_unavailable_message,
            spawn_argv0,
        )

        _argv0 = spawn_argv0(self.name)
        if _argv0 is None:
            raise HarnessCliUnavailableError(
                harness_unavailable_message(self.name))
        argv: List[str] = [_argv0, "-p"]
        if req.prompt_transport == PROMPT_TRANSPORT_ARGV:
            argv.append(req.prompt)
        if req.output_format == "stream-json":
            # claude CLI 要求: --print + --output-format=stream-json 必须带 --verbose
            argv += ["--output-format", "stream-json", "--verbose"]
        elif req.output_format:
            argv += ["--output-format", req.output_format]
        if req.add_dir_cwd:
            argv += ["--add-dir", str(req.cwd)]
        if req.permission_mode:
            argv += ["--permission-mode", req.permission_mode]
        if req.add_main_tree_verify_progress:
            progress_dir = (
                Path(req.project_root) / ".fenix" / "verify-progress"
                if req.project_root
                else Path(".fenix") / "verify-progress"
            )
            argv += ["--add-dir", str(progress_dir)]
        # --settings 注入（code-review item 893a85999947）：显式 settings_path
        # 任何 env_mode 都尊重、不进 agent-run 整体门——此前显式传值在
        # clean/inherit 口径被静默丢弃（不进 argv、无日志）；缺省推导
        #（.fenix/agent-settings.json 存在才注入）保留 agent-run 限定，
        # 一次性 spawn 口径缺省仍不注入。
        settings_path = req.settings_path
        if (
            settings_path is None
            and req.env_mode == ENV_MODE_AGENT_RUN
            and req.project_root
        ):
            settings_path = _claude_settings_path(req.project_root)
        if settings_path:
            argv += ["--settings", settings_path]
        if req.model:
            argv += ["--model", req.model]
        if req.resume_session_id:
            argv += ["--resume", req.resume_session_id]
        if req.extra_args:
            argv += list(req.extra_args)

        stdin_payload = (
            req.prompt if req.prompt_transport == PROMPT_TRANSPORT_STDIN else None
        )
        return SpawnSpec(
            argv=argv,
            env=build_env(req),
            stdin_payload=stdin_payload,
            cwd=str(req.cwd),
        )

    # ── 事件归一化 ────────────────────────────────────────────────────
    def normalize_event(self, raw: Any) -> Optional[List[Dict[str, Any]]]:
        """claude stream-json → canon 事件（恒等映射）。

        唯一非恒等分支：system/thinking_tokens 遥测噪音不落盘（原 _run_claude
        读线程内联 ``continue`` 的平移，fix-fenix-token-waste——占旧转录 ~75%
        的纯噪音）。其余事件原样透传，run jsonl 落盘内容与现状逐字节一致
        （ADR-271：claude stream-json 为 canon 形状，读侧零改动）。
        """
        if (
            isinstance(raw, dict)
            and raw.get("type") == "system"
            and raw.get("subtype") == "thinking_tokens"
        ):
            return []
        if isinstance(raw, dict):
            return [raw]
        # 非 dict（含 None）丢弃、不透传裸类型：与 dsh_adapter.normalize_event
        # 的丢弃语义对齐，canon 事件恒为 dict（注解 Optional[List[Dict]]）。
        return []

    # ── stderr 分类 ───────────────────────────────────────────────────
    def classify_stderr(self, line: str) -> str:
        """stderr 单行分类（现状两条口径的组合平移）。

        - 归因口径：unrecognized_model 判别保持经
          ``ProviderCircuit.classify_unrecognized_model_error`` 委托的接入
          形态（原 runner.py:725 类级别名转发同源）；
        - 降噪口径（_denoise_stderr D5）：``[claude-code:*]`` 前缀族整体属
          CLI 启动期诊断噪声，其中命中拒模型判别的归 unrecognized_model 子类。

        降噪只影响 error 文本拼装，run jsonl 的 stderr 原始事件行保持不过滤
        （取证现场完整）。
        """
        from core.agent_runner.provider_circuit import (
            ProviderCircuit,
            is_cli_stderr_noise,
        )

        if not line:
            return STDERR_CLASS_GENERIC
        if ProviderCircuit.classify_unrecognized_model_error(line):
            return STDERR_CLASS_UNRECOGNIZED_MODEL
        # _denoise_stderr 降噪口径：`^[claude-code:` 前缀族（含
        # is_cli_stderr_noise 判别入口，语义只定义在 provider_circuit 一处）
        if line.startswith("[claude-code:") or is_cli_stderr_noise(line):
            return STDERR_CLASS_CLI_NOISE
        return STDERR_CLASS_GENERIC

    # ── 终态 result 提取 ──────────────────────────────────────────────
    def extract_result(
        self, events: Sequence[Any], exit_code: Optional[int] = None
    ) -> Dict[str, Any]:
        """从终态 result 事件提取 output/turns/session_id/usage（现状行为平移）。

        原迹：_run_claude 6847-6951 收口段 + SessionTracker._extract_usage_info。
        events 传入本 run 观测到的终态 result 事件（0 或 1 个；reader 线程
        残留存活时调用方传空列表=unobserved 口径，与现状「跳过 last_result
        消费」同形）。返回 dict 键::

            observed        是否有可消费的 result 事件（False = unobserved）
            output          result 文本（无 result 时 ""）
            turns           num_turns（无 result/缺键/非数值时 0，_to_int
                            容错归一，与 dsh 通道口径一致）
            session_id      会话 id（无 result 时 None）
            usage_info      SessionTracker.extract_usage_info 产物（unobserved
                            时四数值键 0 + unobserved=True 观测兜底）
            is_error/subtype/api_error_status/result_text
                            rc==0 伪装成功检测与异常归因素材（原样透传字段）
        """
        from core.agent_runner.session import SessionTracker

        last: Optional[Dict[str, Any]] = None
        for e in events:
            if isinstance(e, dict) and e.get("type") == "result":
                last = e
        if last is None:
            return {
                "observed": False,
                "output": "",
                "turns": 0,
                "session_id": None,
                "usage_info": SessionTracker.extract_usage_info(None),
                "is_error": False,
                "subtype": "success",
                "api_error_status": None,
                "result_text": "",
            }
        return {
            "observed": True,
            # 与 result_text 同口径：str 归一，保证 run 终态产物恒为字符串
            "output": str(last.get("result") or ""),
            "turns": _to_int(last.get("num_turns")),
            "session_id": last.get("session_id"),
            "usage_info": SessionTracker.extract_usage_info(last),
            "is_error": last.get("is_error", False),
            "subtype": last.get("subtype", "success"),
            "api_error_status": last.get("api_error_status"),
            "result_text": str(last.get("result") or ""),
        }

    # ── 进程识别（task 5.1 泛化源）────────────────────────────────────
    def process_patterns(self) -> List[str]:
        """agent 进程 argv[0] 识别 patterns（basename 集，与现状全等）。

        消费方：proc_utils.is_claude_process（清扫豁免锚点）、
        bin/fenix_dashboard.get_active_agents（活跃 agent 面板）。
        """
        return ["claude", "claude.exe"]

    def worktree_pgrep_patterns(self, spec_name: str) -> List[str]:
        """worktree 存活 pgrep -f patterns（admin_monitor/event_bus 消费）。

        与现状全等（admin_monitor._pgrep_live_worktree 平移）：三个车道前缀
        任一命中即判存活；构造单一来源为
        :func:`default_worktree_pgrep_patterns`（与 dsh 通道同构，演进只改
        一处）。前缀互撞的 cmdline 子串误判按既有处置记录 defer
        （fix-robustness-edge-cases 1.1），本平移不改判定语义。
        """
        return default_worktree_pgrep_patterns(spec_name)

    # ── 能力对账卡 ────────────────────────────────────────────────────
    def capabilities(self) -> HarnessCapabilities:
        return HarnessCapabilities(
            name=self.name,
            stream_json_output=True,
            resume_supported=True,
            isolated_settings_supported=True,
            max_turns_enforcement="daemon-side",
            process_patterns=self.process_patterns(),
        )
