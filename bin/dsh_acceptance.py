#!/usr/bin/env python3
"""bin/dsh_acceptance.py — dsh 通道一键验收脚本（dsh-primary-acceptance-switch）。

三模式（spec「一键验收脚本」）：

- ``fixture``：生成玩具项目夹具（临时目录 + 最小 SPEC 种子 + 唯一前缀），
  打印 manifest 后默认即弃（``--keep`` 保留供人工排查）。
- ``smoke``：假端点全链冒烟——DSH_HOME 隔离（同 SPEC-3 冒烟 7.1 装置）+
  dsh-bundle/tests/fixtures/mock-model-server.mjs 假模型端点，无凭据可重复，
  覆盖 ≥3 车道（implementer / verifier / 监督 judge，judge 经 harness.
  run_one_shot）。证据只收既有机制产物：run jsonl、SPEC-3 投影可观测性
  计数（含坏事件分类）、``.fenix-run-result.json`` 硬门（result gate
  selfcheck 同源）、run_metrics 耗时指标。
- ``accept``：真实全链验收——执行前自检凭据/健康检查并输出 dry-run 计划；
  缺项时列出缺失项与修复指引且**不发起任何真实模型调用**。真实执行必须
  显式 ``--go``（人工触发，信号式交付：agent 只预演，用户发起，见
  .fenix/todo.md 队列）。

证据判定 **fail-loud**：任一车道任一检查不过 → 汇总失败明细、退出码 1，
MUST NOT 产出「假绿」报告。夹具与 runs 产物在 finally 清理（唯一前缀识
别），并对真实项目注册表与 ~/.dsh 做零残留核对。

设计决策锚点（spec/changes/dsh-primary-acceptance-switch/design.md）：
决策 1（既有机制产物为唯一真相源，脚本只收集比对）、决策 2（真实验收信
号式交付）、决策 4（验收发现的缺陷回归本 SPEC 修复）、决策 5（玩具夹具
即测即弃）。

用法::

    python3 bin/dsh_acceptance.py fixture [--keep]
    python3 bin/dsh_acceptance.py smoke [--lanes implementer,verifier,judge]
                                        [--evidence-dir DIR] [--timeout S]
                                        [--baseline-json FILE] [--keep]
    python3 bin/dsh_acceptance.py accept [--go] [--project-root DIR]
                                         [--model M] [--evidence-dir DIR]
                                         [--no-claude-baseline]

退出码：0=全绿；1=验收失败（fail-loud，证据文件内含失败明细）；2=用法/
装置错误。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    # 以仓库根为 import 锚点（脚本从任意 CWD 可执行）
    sys.path.insert(0, str(REPO_ROOT))

# W9/W14 平台化收口：/proc 读面与击杀/信号常量经平台缝单点（W8 后端
# procfs 形态接口在 Windows 恒 None，消费点已按 None 降级）
from core.platform import api as pal

BUNDLE = REPO_ROOT / "dsh-bundle"
MOCK_SERVER = BUNDLE / "tests" / "fixtures" / "mock-model-server.mjs"

#: 证据默认落点（仓库内 .fenix 运行时目录，已 gitignore；stray-first-sight）
DEFAULT_EVIDENCE_DIR = REPO_ROOT / ".fenix" / "verify-evidence" / \
    "dsh-primary-acceptance-switch"

#: 夹具唯一前缀词干（清理与零残留核对的识别锚点）
FIXTURE_STEM = "dshacc"

#: smoke 假端点模型名（patch 渲染值；假模型端点请求日志对账用）
MOCK_MODEL = "mock-model"

#: smoke 车道词表（任务 2.1：≥3 车道；judge = 监督 judge，经 run_one_shot）
SMOKE_LANES: Tuple[str, ...] = ("implementer", "verifier", "judge")

#: 监督 judge 的裁决词表（与 core.agent_runner.liveness 判定提示词同口径）
JUDGE_VERDICTS = ("advancing", "stagnant")

#: 单车道期望超时（秒）——smoke 缺省；超时按 fail-loud 计失败，不静默豁免
DEFAULT_LANE_TIMEOUT = 300.0


def utc_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + "Z"


def unique_prefix() -> str:
    """夹具唯一前缀（秒级时间戳 + 6 位随机），清理与残留核对凭它识别。"""
    return f"{FIXTURE_STEM}-{time.strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"


def redact(value: str, keep: int = 4) -> str:
    """凭据脱敏（只露尾 4 位；空值原样）。"""
    if not value:
        return ""
    return f"***{value[-keep:]}" if len(value) > keep else "***"


# ══════════════════════════════════════════════════════════════════════
# 玩具项目夹具（决策 5：即测即弃，不污染真实项目注册表）
# ══════════════════════════════════════════════════════════════════════

def build_fixture(parent: Path, prefix: str) -> Dict[str, Any]:
    """生成玩具项目夹具：临时项目根（含 .fenix/runs）+ 玩具 worktree（最小
    SPEC 种子：impl/verify 两个 spec 各一份全勾 tasks.md，供 result gate
    tasks.md 对账）。

    返回 manifest dict（含全部路径与前缀）。不写任何注册表——runner 在进
    程内以 project_root=玩具根构造，隔离由构造保证。
    """
    project_root = parent / f"proj-{prefix}"
    worktree = parent / f"wt-{prefix}"
    (project_root / ".fenix" / "runs").mkdir(parents=True, exist_ok=True)
    worktree.mkdir(parents=True, exist_ok=True)
    impl_spec = f"{prefix}-impl"
    verify_spec = f"{prefix}-verify"
    for spec in (impl_spec, verify_spec):
        spec_dir = worktree / "spec" / "changes" / spec
        spec_dir.mkdir(parents=True)
        (spec_dir / "proposal.md").write_text(
            f"# {spec}\n\ndsh 验收冒烟夹具 SPEC（玩具，勿当真实变更）。\n",
            encoding="utf-8")
        # 全勾 tasks.md：result gate 的 completed_tasks↔tasks.md 对账对象
        #（同 SPEC-3 e2e 冒烟装置；勾选纪律约束的是真实 run，夹具种子是
        # 硬门机制的判定输入）。
        (spec_dir / "tasks.md").write_text(
            f"# Tasks\n\n- [x] 1.1 dsh 验收冒烟（{spec}）\n", encoding="utf-8")
    return {
        "prefix": prefix,
        "parent": str(parent),
        "project_root": str(project_root),
        "worktree": str(worktree),
        "runs_dir": str(project_root / ".fenix" / "runs"),
        "impl_spec": impl_spec,
        "verify_spec": verify_spec,
    }


def cleanup_fixture(manifest: Dict[str, Any]) -> Dict[str, Any]:
    """清理夹具（项目根 + worktree + 脚本自建的空掉父目录），返回清理回执。

    用户经 ``--parent`` 显式传入的 parent 即便被夹具清空也不代删（删除
    用户目录属未声明副作用）；回执 ``parent_cleanup_skipped`` 注明原因。
    """
    removed = []
    for key in ("project_root", "worktree"):
        path = Path(manifest[key])
        if path.exists():
            shutil.rmtree(path, ignore_errors=True)
            removed.append(manifest[key])
    parent = Path(manifest["parent"])
    parent_removed = False
    # 缺键按脚本自建处理（smoke/accept 的 mkdtemp holder 与既有调用均走
    # 此默认）；仅脚本自建的 parent 才随清理 rmdir
    user_parent = manifest.get("parent_created_by_script", True) is False
    if not user_parent:
        try:
            if parent.is_dir() and not any(parent.iterdir()):
                parent.rmdir()
                parent_removed = True
        except OSError:
            pass
    return {
        "removed": removed,
        "parent_removed": parent_removed,
        "parent_cleanup_skipped": (
            "parent 由 --parent 显式传入（非脚本自建），即便清空也不代删"
            if user_parent else None),
        "residue_free": all(not Path(p).exists() for p in removed),
    }


# ══════════════════════════════════════════════════════════════════════
# 装置：假模型端点 + DSH_HOME 隔离（装置与 SPEC-3 e2e 冒烟 7.1 同源）
# ══════════════════════════════════════════════════════════════════════

# [fenix-ignore:3ab95b705a6d] 本机瞬时 TOCTOU 概率低（item 自认可接受现状）；收敛需 node bind(0) 端口回传文件，改动面大不值得修
def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class MockModelServer:
    """dsh-bundle 假模型端点封装（SPEC-2 交付的 mock-model-server.mjs）。

    每车道独立实例（独立端口/步骤脚本/请求日志），杜绝跨车道步骤游标竞态。
    """

    def __init__(self, steps: List[Dict[str, Any]], workdir: Path):
        if not MOCK_SERVER.is_file():
            raise RuntimeError(
                f"假模型端点脚本缺失：{MOCK_SERVER}——SPEC-2 dsh-bundle 交付物"
                f"不在场，无法装置假端点冒烟")
        self.steps = steps
        self.workdir = workdir
        self.proc: Optional[subprocess.Popen] = None
        self.port = 0
        self.steps_file = workdir / "mock-steps.json"
        self.log_file = workdir / "mock-requests.jsonl"

    def __enter__(self) -> "MockModelServer":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()

    def start(self) -> None:
        if shutil.which("node") is None:
            raise RuntimeError(
                "node 不在 PATH：假模型端点（mock-model-server.mjs）依赖 "
                "node 运行——请安装 node.js 后重试")
        self.port = _free_port()
        # 步骤脚本启动前落盘（服务器启动时一次性加载，启动后改写不生效）
        self.steps_file.write_text(
            json.dumps(self.steps, ensure_ascii=False), encoding="utf-8")
        # stderr 落盘（code-review item 7a36b069f06d）：DEVNULL 让「提前退出/
        # 端口就绪超时」只剩一句报错无从定位根因（node 语法错误、端口被占等）；
        # 失败路径的 RuntimeError 附 stderr 尾部，stdout 保持 DEVNULL
        self.stderr_log = self.workdir / "mock-server-stderr.log"
        with open(self.stderr_log, "w", encoding="utf-8") as fh:
            self.proc = subprocess.Popen(
                ["node", str(MOCK_SERVER), "--port", str(self.port),
                 "--script", str(self.steps_file), "--log", str(self.log_file)],
                stdout=subprocess.DEVNULL, stderr=fh)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(
                        ("127.0.0.1", self.port), timeout=0.5):
                    return
            except OSError:
                if self.proc.poll() is not None:
                    raise RuntimeError(
                        f"mock-model-server 提前退出，stderr 尾部: "
                        f"{self._stderr_tail()}")
                time.sleep(0.1)
        self.stop()
        raise RuntimeError(
            f"mock-model-server 端口就绪超时（15s），stderr 尾部: "
            f"{self._stderr_tail()}")

    def _stderr_tail(self, keep: int = 600) -> str:
        """stderr 日志尾部（失败诊断附文；日志不可读时如实说明）。"""
        path = getattr(self, "stderr_log", None)
        if path is None or not path.is_file():
            return "（stderr 日志不存在）"
        try:
            return (path.read_text(encoding="utf-8", errors="replace")
                    .strip()[-keep:]) or "（空）"
        except OSError:
            return "（stderr 日志不可读）"

    def stop(self) -> None:
        if self.proc is None:
            return
        self.proc.terminate()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            try:
                self.proc.wait(timeout=5)  # kill 后收割退出状态，不留僵尸
            except subprocess.TimeoutExpired:
                pass
        self.proc = None

    def requests(self) -> List[Dict[str, Any]]:
        if not self.log_file.is_file():
            return []
        out = []
        # errors="replace"（code-review item acb6f1727988，对齐 _stderr_tail
        # 口径）：坏字节 UnicodeDecodeError 不在下方 JSONDecodeError 捕获面内，
        # 会把已成功车道在证据采集阶段翻转成 error（假阴性）；坏字节行替换后
        # 由既有逐行跳过兜住
        for line in self.log_file.read_text(
                encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            # 坏行跳过（code-review item f16c11d2e45e，对齐 _read_jsonl_entries
            # 口径）：服务端仍在写入时可能读到半写行，JSONDecodeError 不放大
            # 成车道装置失败（假阴性）
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            # 非 dict 顶层行跳过（code-review item 15ed9d646766，对齐
            # _read_jsonl_entries 口径）：数组/数字等顶层行能通过 json.loads，
            # 消费点 reqs[0].get("model") 等会 AttributeError，把已成功车道
            # 在证据采集阶段翻转成 error（假阴性）
            if isinstance(payload, dict):
                out.append(payload)
        return out

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"


def ensure_bundle_dist() -> None:
    """Bundle 构建产物保障：dist 缺失时就地 ``npm run build``（幂等环境预
    置；gitignored 构建产物在全新 checkout/worktree 缺席是常态）。构建失败
    仍 fail-loud，不带病挂载（缺 dist 时插件 failed to import）。"""
    if (BUNDLE / "dist" / "index.js").is_file():
        return
    if shutil.which("npm") is None:
        raise RuntimeError(
            f"dsh-bundle 缺构建产物（{BUNDLE / 'dist' / 'index.js'} 不存在）"
            f"且 npm 不在 PATH：请在 dsh-bundle/ 下 npm ci && npm run build")
    try:
        subprocess.run(["npm", "run", "build"], cwd=str(BUNDLE),
                       capture_output=True, text=True, timeout=300,
                       check=True)
    except (subprocess.SubprocessError, OSError) as e:
        # 诊断附文（code-review item 9eeb49f46205，对齐 MockModelServer
        # _stderr_tail 口径）：capture_output 捕获的输出只回退出码则无从
        # 定位根因；stdout/stderr 可能为 None（OSError/超时未产出）须容缺
        out = getattr(e, "stdout", None) or ""
        err = getattr(e, "stderr", None) or ""
        raise RuntimeError(
            f"dsh-bundle 构建失败（{e}）：stdout 尾部: "
            f"{out[-500:] or '（无）'}，stderr 尾部: {err[-500:] or '（无）'}；"
            f"请在 dsh-bundle/ 下手工执行 npm ci && npm run build 后重试") from e


def prepare_dsh_home(profile: str = "fenix",
                     workdir: Optional[Path] = None) -> Dict[str, Any]:
    """DSH_HOME 隔离装置（与 tests/test_dsh_e2e_smoke.py dsh_home 夹具同源）：
    temp home + ``dsh plugin --profile <p> add link:<repo>/dsh-bundle``，
    plugin add 不可用时手工装配 profile 清单。就绪性由 adapter.check_health
    终判（调用方执行）。

    bundles 清单必须显式含 ``@deepseek-ai/dsh-headless``：全新 home 的
    ``plugin add`` 只登记 ``@deepseek-ai/dsh-base``，缺 headless bundle 时
    headless 命令静默永等（实测 hang 根因，2026-10-13）。
    """
    if shutil.which("dsh") is None:
        raise RuntimeError(
            "dsh 不在 PATH：请安装（npm install -g @deepseek-ai/dsh，见 "
            "dsh-bundle/README.md 部署段），或将 agent.harness 改回 claude")
    ensure_bundle_dist()
    home = Path(tempfile.mkdtemp(prefix="dshacc-home-", dir=str(workdir) if
                                 workdir else None))
    env = dict(os.environ, DSH_HOME=str(home))
    try:
        added = subprocess.run(
            ["dsh", "plugin", "--profile", profile, "add", f"link:{BUNDLE}"],
            env=env, capture_output=True, text=True, timeout=180)
    except (OSError, subprocess.SubprocessError) as e:
        shutil.rmtree(home, ignore_errors=True)
        raise RuntimeError(f"dsh plugin add 失败（{e}）——DSH_HOME 隔离装置"
                           f"不可用") from e
    pkg = home / "profiles" / profile / "package.json"
    data: Dict[str, Any] = {}
    if pkg.is_file():
        try:
            data = json.loads(pkg.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            data = {}
        if not isinstance(data, dict):
            raise RuntimeError(
                f"profile 清单 {pkg} 顶层不是 JSON 对象"
                f"（{type(data).__name__}）：请手工装配 profile"
                f"（dsh plugin --profile {profile} add link:{BUNDLE}）后重试")
    # 逐级类型守卫（dsh/profile 须 JSON 对象、bundles 须 JSON 数组）：畸形
    # 清单报与顶层同款修复指引，而非裸 AttributeError
    dsh_cfg = data.get("dsh")
    if dsh_cfg is not None and not isinstance(dsh_cfg, dict):
        raise RuntimeError(
            f"profile 清单 {pkg} \"dsh\" 键不是 JSON 对象"
            f"（{type(dsh_cfg).__name__}）：请手工装配 profile"
            f"（dsh plugin --profile {profile} add link:{BUNDLE}）后重试")
    dsh_cfg = data.setdefault("dsh", {}) if dsh_cfg is None else dsh_cfg
    prof_cfg = dsh_cfg.get("profile")
    if prof_cfg is not None and not isinstance(prof_cfg, dict):
        raise RuntimeError(
            f"profile 清单 {pkg} \"dsh.profile\" 不是 JSON 对象"
            f"（{type(prof_cfg).__name__}）：请手工装配 profile"
            f"（dsh plugin --profile {profile} add link:{BUNDLE}）后重试")
    prof_cfg = (dsh_cfg.setdefault("profile", {})
                if prof_cfg is None else prof_cfg)
    bundles = prof_cfg.get("bundles")
    if bundles is not None and not isinstance(bundles, list):
        raise RuntimeError(
            f"profile 清单 {pkg} \"dsh.profile.bundles\" 不是 JSON 数组"
            f"（{type(bundles).__name__}）：请手工装配 profile"
            f"（dsh plugin --profile {profile} add link:{BUNDLE}）后重试")
    if bundles is None:
        bundles = prof_cfg.setdefault("bundles", [])
    for required in ("@deepseek-ai/dsh-headless", "fenix-dsh-bundle"):
        if required not in bundles:
            bundles.append(required)
    pkg.parent.mkdir(parents=True, exist_ok=True)
    pkg.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    device: Dict[str, Any] = {"home": str(home), "profile": profile}
    if added.returncode != 0:
        # plugin add 失败不静默滑入手工装配分支：原始失败原因留痕（供证据
        # 与报告引用；就绪性仍由调用方 check_health 终判）
        device["plugin_add_fallback"] = {
            "returncode": added.returncode,
            "stderr_head": (added.stderr or added.stdout or "").strip()[:300]}
    return device


def dispose_dsh_home(device: Dict[str, Any]) -> None:
    shutil.rmtree(device["home"], ignore_errors=True)


# ══════════════════════════════════════════════════════════════════════
# 证据采集：结构化日志捕获 + 最小 runner 装配
# ══════════════════════════════════════════════════════════════════════

class EvidenceLogger:
    """结构化日志捕获（run_metrics 落盘读侧同形状：info(component, message,
    context)）。warning/error 同样入册——fail-loud 的诊断素材。"""

    def __init__(self) -> None:
        self.infos: List[Dict[str, Any]] = []
        self.problems: List[str] = []

    def debug(self, *a, **k) -> None:
        pass

    def info(self, component, message, context=None) -> None:
        self.infos.append({"component": component, "message": str(message),
                           "context": context or {}})

    def warning(self, component, message, context=None) -> None:
        self.problems.append(f"[warn] {component}: {message}")

    def error(self, component, message, context=None) -> None:
        self.problems.append(f"[error] {component}: {message}")

    def run_metrics_entries(self) -> List[Dict[str, Any]]:
        return [i["context"] for i in self.infos
                if i["context"].get("metric_type") == "run_metrics"]

    def projections(self) -> List[Dict[str, Any]]:
        return [c["projection"] for c in self.run_metrics_entries()
                if "projection" in c]


def build_runner(project_root: Path, logger: EvidenceLogger,
                 lane_timeout: float):
    """最小 AgentRunner 装配（与 tests/helpers.make_runner 同一形状：绕过
    真实 __init__ 的 worktree/state_machine 依赖；进程内驱动 _run_agent 全
    链——构造方式是测试装置既定形态，非桩：spawn/读环/投影/收口全真）。
    """
    from core.agent_runner import AgentRunner

    runner = AgentRunner.__new__(AgentRunner)
    runner.config = {"agents": {"run_timeout_seconds": int(lane_timeout)}}
    runner.worktree_manager = None
    runner.state_machine = None
    runner.project_root = Path(project_root)
    runner.logger = logger
    runner._running_agents = {}
    runner._daily_run_count = 0
    runner._provider_circuit._daily_reset_date = None
    runner._provider_circuit._daily_provider_attempts = {}
    runner._provider_circuit._daily_provider_warned = {}
    runner._provider_circuit.provider_circuits = {}
    return runner


def _proc_cmdline(pid: int) -> str:
    # W14 平台化：cmdline 读面经 pal.read_cmdline_raw（fail-closed None），
    # 读不到/非 Linux 一律空串（原 OSError 路径同向）。
    raw = pal.read_cmdline_raw(pid)
    if raw is None:
        return ""
    return raw.decode("utf-8", "replace")


def _snapshot_running_agents(runner) -> List[Any]:
    """_running_agents 在飞进程快照：该 dict 由车道驱动线程并发增删，
    list(dict.values()) 与增删交错会抛 RuntimeError（dictionary changed
    size during iteration），在飞采样循环若未捕获会把成功车道误判为失败
    （假阴性）。短重试后仍冲突则返回空列表、放弃本轮采样/收割——观测窗
    下一轮会重采样，不放大为车道失败。"""
    for _ in range(3):
        try:
            return list(getattr(runner, "_running_agents", {}).values())
        except RuntimeError:
            time.sleep(0.05)
    return []


def _snapshot_dict_values(mapping: Dict[Any, Any]) -> List[Any]:
    """并发 dict.values() 快照：与 _snapshot_running_agents 同族竞态同口径
    ——list(dict.values()) 与车道线程的 pop 交错会抛 RuntimeError
    （dictionary changed size during iteration），短重试后仍冲突则返回
    空列表、放弃本轮遍历（调用面逐项 try/except 已兜住漏项后果）。"""
    for _ in range(3):
        try:
            return list(mapping.values())
        except RuntimeError:
            time.sleep(0.05)
    return []


def reap_lane_processes(runner) -> None:
    """车道挂起兜底：SIGTERM→SIGKILL 两段式收割在飞进程组（与 harness.
    one_shot 清场语义同构；spawn 以 start_new_session 启动，pgid==pid）。"""
    for proc in _snapshot_running_agents(runner):
        if proc.poll() is not None:
            continue
        # W9 平台化收口：击杀经 pal.kill_tree（守卫单点 + Windows 分层；
        # resolve 型——spawn 以 start_new_session 启动，pgid==pid）。组已
        # 不存在时 pal 静默 False（原 killpg 的 ProcessLookupError 同向 break）。
        for sig in (pal.SIGTERM, pal.SIGKILL):
            try:
                if not pal.kill_tree(proc.pid, sig,
                                     caller="dsh_acceptance.reap_lane_processes",
                                     resolve=True):
                    break
            except (ProcessLookupError, PermissionError, OSError):
                break
            try:
                proc.wait(timeout=5)
                break
            except subprocess.TimeoutExpired:
                continue


def _reap_spawned_proc(proc) -> None:
    """单进程两段式收割（reap_lane_processes 的单进程形态）：judge 车道走
    run_one_shot 无 runner 句柄，兜底超时收割登记的是 spawn 回调观测到的
    Popen——SIGTERM→wait(5)→SIGKILL→wait(5) 同语义收割。"""
    if proc is None or proc.poll() is not None:
        return
    for sig in (pal.SIGTERM, pal.SIGKILL):
        try:
            if not pal.kill_tree(proc.pid, sig,
                                 caller="dsh_acceptance._reap_spawned_proc",
                                 resolve=True):
                break
        except (ProcessLookupError, PermissionError, OSError):
            break
        try:
            proc.wait(timeout=5)
            break
        except subprocess.TimeoutExpired:
            continue


def _read_jsonl_entries(path: Path) -> Tuple[List[Dict[str, Any]], int]:
    """jsonl 逐行容错解析（与 _last_jsonl_type 同口径）：坏行/非 dict 行跳过
    并计数，不抛异常——证据解析失败不放大成装置失败。返回 (entries, 坏行数)。"""
    entries: List[Dict[str, Any]] = []
    bad_lines = 0
    if not path.is_file():
        return entries, bad_lines
    # errors="replace"（code-review item acb6f1727988，对齐 _stderr_tail 口径）：
    # 单个坏字节的 UnicodeDecodeError 属 ValueError 族但不在本函数逐行
    # JSONDecodeError 捕获面内，会把已成功车道在证据采集阶段翻转成 error；
    # 坏字节替换后由坏行跳过+计数兜住，不改变车道判定值
    for line in path.read_text(
            encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            bad_lines += 1
            continue
        if isinstance(payload, dict):
            entries.append(payload)
    return entries, bad_lines


# runner 自有 daemon 事件行（与 runner._run_agent 的 provider_marker /
# throttled-wait / add-run-prompt-viewer prompt 行同族）：它们是 runner 写进
# run jsonl 的自有事件行，消费方按 type 字段分发、不依赖「物理首行」位置；
# prompt 行固定落盘于流头部（Popen 之前），dsh 投影的 system/init 首事件行
# 因此顺延为物理第 2 行。证据采集取「首个非 runner 自有行」＝投影首事件。
# stderr（2026-11-09 dsh 0.2.2-rc.1 适配）：runner 的 stderr 兜底行
# （runner.py _read_stream is_stderr 分支，形状 {"type":"stderr","line":...}）
# 与投影事件无关——新版 CLI 在首个 stdout 事件前会先向 stderr 写插件启动
# 告警（如 permission presets 提示），若不跳过会被误认成投影首行。纯致命
# stderr 仍由各车道退出码/stderr 检查兜住，此处跳过不掩盖失败。
_RUNNER_OWNED_LINE_TYPES = frozenset(
    {"prompt", "provider_marker", "throttled-wait", "stderr"})


def _first_projection_entry(
        entries: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """返回首个投影事件行（跳过 runner 自有 daemon 行），全被跳过时 None。"""
    for entry in entries:
        if entry.get("type") not in _RUNNER_OWNED_LINE_TYPES:
            return entry
    return None


# ══════════════════════════════════════════════════════════════════════
# 车道驱动（≥3 车道假端点全链；各车道终态/在飞判定/产物硬门）
# ══════════════════════════════════════════════════════════════════════

def result_file_payload(spec: str, summary: str) -> Dict[str, Any]:
    """夹具车道结果文件载荷（与 tasks.md 全勾种子对账；result gate 同源
    selfcheck 判定对象）。"""
    return {"status": "success", "spec": spec, "summary": summary,
            "completed_tasks": ["1.1"]}


def lane_prompt(lane: str, fixture: Dict[str, Any],
                real: bool = False) -> str:
    """车道提示词（smoke 夹具与真实模式分形：smoke 由假端点编排工具调用，
    真实模式给真实任务语义）。"""
    spec = fixture["impl_spec"] if lane == "implementer" else \
        fixture["verify_spec"]
    result_path = Path(fixture["worktree"]) / ".fenix-run-result.json"
    if real:
        if lane == "implementer":
            return (f"实现 {spec}：完成 tasks.md 1.1（在 {fixture['worktree']} "
                    f"下创建 hello.txt 内容 dsh-ok），完成后把结果 JSON 写入 "
                    f"{result_path}（status=success, spec={spec}, "
                    f"completed_tasks=[\"1.1\"]）")
        report_path = (Path(fixture["worktree"]) / "spec" / "changes" / spec /
                       "verification-report.md")
        return (f"验证 {spec}：核对 hello.txt 存在且内容为 dsh-ok，把验证"
                f"报告写入 {report_path}，并把结果 JSON 写入 {result_path}"
                f"（status=success, spec={spec}, completed_tasks=[\"1.1\"]）")
    if lane == "implementer":
        return f"实现 {spec} 并把结果写入 {result_path}"
    report_path = (Path(fixture["worktree"]) / "spec" / "changes" / spec /
                   "verification-report.md")
    return (f"验证 {spec}：把验证报告写入 {report_path}，"
            f"并把结果写入 {result_path}")


def lane_steps(lane: str, fixture: Dict[str, Any],
               real: bool = False) -> List[Dict[str, Any]]:
    """车道假端点步骤编排（smoke 专用；real 模式无假端点不编排）。"""
    spec = fixture["impl_spec"] if lane == "implementer" else \
        fixture["verify_spec"]
    result_path = Path(fixture["worktree"]) / ".fenix-run-result.json"
    if real:
        return []
    if lane == "judge":
        return judge_lane_steps()
    if lane == "implementer":
        return impl_lane_steps(result_path, spec)
    report_path = (Path(fixture["worktree"]) / "spec" / "changes" / spec /
                   "verification-report.md")
    return verify_lane_steps(result_path, report_path, spec)


def impl_lane_steps(result_path: Path, spec: str) -> List[Dict[str, Any]]:
    """implementer 车道假端点步骤编排：TaskCreate（双步防会话标题竞态，
    任一消费者抢到首步主链都确定拿到 TC）→ write 结果文件 → 终文本收口。"""
    payload = result_file_payload(spec, "dsmoke 实现 lane 完成")
    return [
        {"kind": "tool_calls", "toolCalls": [
            {"name": "TaskCreate",
             "arguments": {"subject": "Task 1.1: dsh 验收冒烟",
                           "description": "implementer lane"}}]},
        {"kind": "tool_calls", "toolCalls": [
            {"name": "TaskCreate",
             "arguments": {"subject": "Task 1.1: dsh 验收冒烟（备步）",
                           "description": "implementer lane"}}]},
        {"kind": "tool_calls", "toolCalls": [
            {"name": "write",
             "arguments": {"file_path": str(result_path),
                           "content": json.dumps(payload, ensure_ascii=False,
                                                 indent=2)}}]},
        {"kind": "text", "text": "实现冒烟完成"},
    ]


def verify_lane_steps(result_path: Path, report_path: Path,
                      spec: str) -> List[Dict[str, Any]]:
    """verifier 车道：TaskCreate（双步）→ write 验证报告 → write 结果文件
    → 终文本收口。"""
    payload = result_file_payload(spec, "dsmoke 验证 lane 完成")
    report = (f"# 验证报告 — {spec}\n\n| 场景 | 判定 | 失败数 |\n"
              f"|---|---|---|\n| dsh-acceptance-smoke | pass | 0/1 |\n")
    return [
        {"kind": "tool_calls", "toolCalls": [
            {"name": "TaskCreate",
             "arguments": {"subject": "Task 1.1: dsh 验收冒烟",
                           "description": "verifier lane"}}]},
        {"kind": "tool_calls", "toolCalls": [
            {"name": "TaskCreate",
             "arguments": {"subject": "Task 1.1: dsh 验收冒烟（备步）",
                           "description": "verifier lane"}}]},
        {"kind": "tool_calls", "toolCalls": [
            {"name": "write",
             "arguments": {"file_path": str(report_path), "content": report}}]},
        {"kind": "tool_calls", "toolCalls": [
            {"name": "write",
             "arguments": {"file_path": str(result_path),
                           "content": json.dumps(payload, ensure_ascii=False,
                                                 indent=2)}}]},
        {"kind": "text", "text": "验证冒烟完成"},
    ]


def judge_prompt() -> str:
    """监督 judge 提示词（与 core.agent_runner.liveness 判定提示词同形）。"""
    return (
        "你是监督 judge。根据以下 run 快照判定活性：\n"
        "快照：run impl-dshacc 正在推进，最近 3 分钟有 tool_use 事件。\n"
        '输出一行 JSON：{"verdict": "advancing|stagnant", '
        '"evidence": "简短判定依据（<=200字）"}\n'
    )


def judge_lane_steps() -> List[Dict[str, Any]]:
    """judge 车道假端点步骤：裁决文本双步（防标题请求竞态）+ loop 兜底。"""
    verdict = json.dumps({"verdict": "advancing",
                          "evidence": "dsmoke: 最近事件为 tool_use，活性推进"},
                         ensure_ascii=False)
    return [{"kind": "text", "text": verdict},
            {"kind": "text", "text": verdict}]


def _check_health_with_retry(adapter) -> None:
    """check_health + 并发组合撕裂自愈重试（code-fix 4357445c4b34）。

    dsh CLI 每次组合都重写组合缓存 cordis.yml（非原子写，实测 mtime 每次
    组合都变），并发读侧偶见撕裂（「must be a top-level YAML array of
    entries」）——回归负载拉大交织窗口后成 smoke 假失败根因（快败 ~3s、
    单跑难复现）。瞬时签名退避重试自愈；真实 profile 缺陷（版本漂移/未
    挂载 bundle 等）不含该签名，立即原样 fail-loud，健康门语义不变。
    """
    from core.agent_runner.harness import HarnessHealthError

    for attempt in range(3):
        try:
            adapter.check_health()  # 版本白名单 + Bundle 挂载探测（fail-fast）
            return
        except HarnessHealthError as e:
            msg = str(e)
            transient = ("cordis.yml" in msg
                         or "must be a top-level" in msg)
            if attempt == 2 or not transient:
                raise
            time.sleep(0.5 * (attempt + 1))


# [fenix-ignore:d74774709e7c] smoke/real 车道驱动同构但证据面形状已分叉（证据键顺序/run_jsonl_exists/error 路径 problems/截断/result_gate 时机/端点注入均不同），逐字节等价抽取需大范围参数化，超出最小修复口径
def run_agent_lane(*, lane: str, device: Dict[str, Any], fixture: Dict[str, Any],
                   mock: MockModelServer, timeout: float,
                   defer_result_gate: bool = False,
                   skip_health_check: bool = False,
                   runner_sink=None) -> Dict[str, Any]:
    """implementer/verifier 车道：经 AgentRunner._run_agent 的全链驱动
    （dispatch 面 adapter 装配 + 健康门 → 真实 dsh spawn → 在飞判定 → 终态
    收口 → 产物硬门）。证据只取既有机制产物。

    ``defer_result_gate``（并发 smoke 专用）：两 agent 车道共享
    ``.fenix-run-result.json`` 写点，gate 读侧推迟到全部车道写点收口后由
    run_smoke 统一补算，消除并发写-读撕裂窗口（判定对象与判据不变）。

    ``skip_health_check``（并发 smoke 专用）：健康门已由 run_smoke 在车道
    启动前以同一 adapter 配置共享预检（单次 check_health 取代逐车道重复
    spawn，并消除并发组合撕裂源头），车道内跳过；缺省 False 保持真实车道
    逐车道预检现状。
    """
    from core.agent_runner.harness import resolve_adapter, set_current_adapter

    spec = fixture["impl_spec"] if lane == "implementer" else \
        fixture["verify_spec"]
    run_id = f"{'impl' if lane == 'implementer' else 'verify'}-{spec}-a1"
    result_path = Path(fixture["worktree"]) / ".fenix-run-result.json"
    report_path = (Path(fixture["worktree"]) / "spec" / "changes" / spec /
                   "verification-report.md")
    runs_dir = Path(fixture["runs_dir"])

    adapter = resolve_adapter("dsh", {"agent": {
        "harness": "dsh", "dsh_home": device["home"],
        "dsh_profile": device["profile"]}})
    if not skip_health_check:
        _check_health_with_retry(adapter)

    prompt = lane_prompt(lane, fixture)
    logger = EvidenceLogger()
    runner = build_runner(Path(fixture["project_root"]), logger, timeout)
    if runner_sink is not None:
        # 兜底超时收割登记（code-review item 0df5709864be）：并发 smoke 对
        # 挂起车道线程持有的 runner 补 reap_lane_processes，正常路径不消费
        runner_sink(runner)

    box: Dict[str, Any] = {}
    # 车道收口事件：观测窗等待的事件驱动出口（车道线程终态即时唤醒，
    # 尾采样不再平白拖最多一个采样间隔进 elapsed/墙钟）
    lane_done = threading.Event()

    def _drive() -> None:
        try:
            box["ret"] = runner._run_agent(
                prompt, Path(fixture["worktree"]), run_id,
                model_override=MOCK_MODEL,
                env_overrides={
                    "ANTHROPIC_BASE_URL": mock.base_url,
                    "ANTHROPIC_API_KEY": "sk-mock",
                    "ANTHROPIC_MODEL": MOCK_MODEL,
                },
                spec_name=spec, agent_type=lane)
        except Exception as e:  # noqa: BLE001 — 失败形态原样带回判定面
            box["err"] = e
        finally:
            lane_done.set()

    prev = set_current_adapter(adapter)
    started = time.perf_counter()
    try:
        th = threading.Thread(target=_drive, daemon=True)
        th.start()
        # 在飞判定：Popen 登记在场且子进程 cmdline 是真实 dsh headless
        #（完成 ⇒ 在飞窗口存在过，终态先于观测窗到达同样算观测过）
        inflight_seen = False
        sampled: List[str] = []
        # 观测窗与车道线程同生命周期（沿用 join 截止时刻）：spawn 前置
        # （adapter 健康门/bundle 探测）耗时超独立固定窗，会把成功完成的
        # 车道误判成「未观测到在飞 dsh headless 进程」（假阴性）
        # 截止钟用 monotonic（code-review item 52dead905b99）：墙钟遇 NTP 回拨
        # /虚拟机迁移恢复会倒退，观测窗被提前耗尽、正常车道误判超时收割；
        # 与 run_full_suite/fenixd_supervisor 等待窗的单调钟口径对齐
        lane_deadline = time.monotonic() + timeout + 60
        while (time.monotonic() < lane_deadline
               and "ret" not in box and "err" not in box):
            for proc in _snapshot_running_agents(runner):
                if proc.poll() is not None:
                    continue
                cmdline = _proc_cmdline(proc.pid)
                if cmdline and (not sampled or sampled[-1] != cmdline):
                    sampled.append(cmdline)
                if "dsh" in cmdline and "--profile" in cmdline:
                    inflight_seen = True
            # 观测到在飞后仍保留固定采样间隔：满速热自旋空耗 CPU，且与被
            # 观测的 dsh 子进程争抢，反过来拉长被测车道耗时（elapsed_seconds
            # 是基线对比输入）。事件驱动等待：车道收口即时退出观测窗
            lane_done.wait(0.2 if inflight_seen else 0.1)
        th.join(timeout=max(0.0, lane_deadline - time.monotonic()))
    finally:
        set_current_adapter(prev)
    if th.is_alive() and "ret" not in box and "err" not in box:
        # 驱动线程超时未归：收割在飞进程组（fail-loud，不静默挂起）
        reap_lane_processes(runner)
        box["err"] = RuntimeError(
            f"车道驱动线程 {timeout + 60}s 未归（run_timeout_seconds="
            f"{int(timeout)} 强制未生效？）——已收割在飞进程组")
    elapsed = time.perf_counter() - started

    ev: Dict[str, Any] = {
        "lane": lane, "run_id": run_id, "spec": spec,
        "elapsed_seconds": round(elapsed, 3),
        "inflight_observed": inflight_seen,
        "inflight_cmdline_sample": sampled[:1],
    }
    if "err" in box:
        ev["error"] = repr(box["err"])
        ev["problems"] = logger.problems[:5]
        return ev

    output, turns, session_id, usage, _stall = box.get("ret") or ("", 0, None, {}, {"rounds": 0, "stalls": 0, "max": None})
    ev.update({
        "output": output, "turns": turns, "session_id": session_id,
        "usage_source": usage.get("usage_source"),
        "usage": {k: usage.get(k) for k in
                  ("input_tokens", "output_tokens", "cost_usd")},
        "problems": logger.problems[:5],
    })

    # ── 证据 1：run jsonl（既有机制产物；逐行容错，坏行跳过+计数）──
    run_file = runs_dir / f"{run_id}.jsonl"
    ev["run_jsonl_path"] = str(run_file)
    entries, ev["run_jsonl_bad_lines"] = _read_jsonl_entries(run_file)
    first = _first_projection_entry(entries)
    ev["run_jsonl_first"] = {"type": first.get("type"),
                             "harness": first.get("harness")} \
        if first else None
    ev["run_jsonl_last_type"] = entries[-1].get("type") if entries else None
    ev["tool_use_names"] = sorted(
        x for x in {
            blk.get("name") for e in entries if e.get("type") == "assistant"
            for blk in ((e.get("message") or {}).get("content") or [])
            if isinstance(blk, dict) and blk.get("type") == "tool_use"}
        if x is not None)

    # ── 证据 2：投影可观测性（run_metrics 结构化日志：逐级计数+坏事件）──
    projs = logger.projections()
    ev["projection"] = projs[-1] if projs else None

    # ── 证据 3：原始 dsh 事件 dump 旁路 ─────────────────────────────
    dump = runs_dir / f"{run_id}.dsh-events.jsonl"
    ev["raw_dump_path"] = str(dump)
    ev["raw_dump_exists"] = dump.is_file()
    if dump.is_file():
        dump_entries, _ = _read_jsonl_entries(dump)
        ev["raw_dump_first_type"] = dump_entries[0].get("type") \
            if dump_entries else None
    else:
        ev["raw_dump_first_type"] = None

    # ── 证据 4：产物硬门（result gate selfcheck 同源）────────────────
    ev["result_file_path"] = str(result_path)
    if not defer_result_gate:
        ev["result_gate"] = result_gate_selfcheck(result_path)
    ev["verification_report_written"] = (
        report_path.is_file() if lane == "verifier" else None)

    # ── 证据 5：run_metrics 耗时（既有机制产物，非脚本自测秒表单源）──
    metrics = [c for c in logger.run_metrics_entries()
               if c.get("run_id") == run_id or c.get("spec") == spec]
    ev["run_metrics"] = metrics[-1] if metrics else None

    # ── 假端点交互对账：请求到达 + model 名即 patch 渲染值 ───────────
    reqs = mock.requests()
    ev["mock_requests"] = len(reqs)
    ev["mock_model_seen"] = reqs[0].get("model") if reqs else None
    ev["mock_tools_contain_taskcreate"] = any(
        "TaskCreate" in (req.get("tools") or []) for req in reqs)
    return ev


def run_judge_lane(*, device: Dict[str, Any], fixture: Dict[str, Any],
                   mock: MockModelServer, timeout: float,
                   proc_sink=None) -> Dict[str, Any]:
    """监督 judge 车道：经 harness.run_one_shot（claude 通道 judge 通道的
    dsh 同构——adapter 只换不分支）。dsh stdout 为 NDJSON 事件流，终文本取
    final 事件 text（claude 的整体 JSON payload 形态同样兼容解析）。
    """
    from core.agent_runner.harness import resolve_adapter
    from core.agent_runner.harness.one_shot import run_one_shot
    from core.agent_runner.harness.protocol import (
        ENV_MODE_CLEAN, SpawnRequest,
    )

    adapter = resolve_adapter("dsh", {"agent": {
        "harness": "dsh", "dsh_home": device["home"],
        "dsh_profile": device["profile"]}})

    inflight: Dict[str, Any] = {"observed": False, "cmdline": ""}

    def _on_spawn(proc) -> None:
        cmdline = _proc_cmdline(proc.pid)
        if "dsh" not in cmdline or "--profile" not in cmdline:
            # exec 竞态复采（与 agent 车道观测窗同形）：on_spawn 在 Popen
            # 返回后立即回调，此刻子进程可能尚未 exec，cmdline 仍为父进程
            # 解释器命令行或为空——单次采样落空会把实际成功的 judge 车道
            # 误判成「未观测到在飞 dsh 进程」（fail-loud 假阴性）。短窗内
            # 以 0.1s 间隔重读数次，任一次命中即定观测；进程先行退出时
            # pal 读面 fail-closed 返回空串，循环自然耗尽、不放大失败
            for _ in range(4):
                time.sleep(0.1)
                cmdline = _proc_cmdline(proc.pid)
                if "dsh" in cmdline and "--profile" in cmdline:
                    break
        inflight["cmdline"] = cmdline
        if "dsh" in cmdline and "--profile" in cmdline:
            inflight["observed"] = True
        if proc_sink is not None:
            # 兜底超时收割登记（code-review item 0df5709864be）：run_one_shot
            # 无 runner 句柄，登记在飞 spawn 供超时路径两段式收割
            proc_sink(proc)

    request = SpawnRequest(
        judge_prompt(),
        cwd=str(fixture["worktree"]),
        output_format="json",
        model=MOCK_MODEL,
        env_mode=ENV_MODE_CLEAN,
        env_overrides={
            "ANTHROPIC_BASE_URL": mock.base_url,
            "ANTHROPIC_API_KEY": "sk-mock",
        },
    )
    started = time.perf_counter()
    err: Optional[BaseException] = None
    result = None
    try:
        result = run_one_shot(adapter, request, timeout=timeout,
                              on_spawn=_on_spawn)
    except Exception as e:  # noqa: BLE001
        err = e
    elapsed = time.perf_counter() - started

    # 与 agent 车道同形：首条完整 cmdline 的单元素列表（未观测为空列表）
    ev: Dict[str, Any] = {
        "lane": "judge", "run_id": "judge-one-shot",
        "elapsed_seconds": round(elapsed, 3),
        "inflight_observed": inflight["observed"],
        "inflight_cmdline_sample": ([inflight["cmdline"]]
                                    if inflight["cmdline"] else []),
    }
    if err is not None:
        ev["error"] = repr(err)
        return ev
    stdout = result.stdout or ""
    ev["returncode"] = result.returncode
    ev["timed_out"] = result.timed_out
    ev["final_text"], ev["stream_error"] = _parse_dsh_one_shot_stream(stdout)
    ev["verdict"] = _parse_verdict(ev["final_text"])
    ev["stderr_head"] = (result.stderr or "")[:300]
    reqs = mock.requests()
    ev["mock_requests"] = len(reqs)
    ev["mock_model_seen"] = reqs[0].get("model") if reqs else None
    return ev


def _parse_dsh_one_shot_stream(stdout: str) -> Tuple[str, Optional[str]]:
    """judge 通道 stdout 解析：NDJSON 事件流取 final.text；error 事件回传
    供 fail-loud；整体 JSON 优先整体 loads——claude 形态首行即含
    "type"（{"type":"result","result": ...}），不能按首行 type 守卫分流。"""
    text = stdout.strip()
    if not text:
        return "", "stdout 为空（无任何事件）"
    if text.lstrip().startswith("{"):
        try:
            payload = json.loads(text)
        except json.JSONDecodeError:
            payload = None
        if isinstance(payload, dict) and payload.get("result"):
            return str(payload["result"]), None
    final_text = ""
    stream_error: Optional[str] = None
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict):
            continue
        if entry.get("type") == "final":
            final_text = entry.get("text") or ""
        elif entry.get("type") == "error":
            stream_error = str(entry.get("message") or entry)
    if not final_text and stream_error is None:
        stream_error = "事件流中无 final/error 终态"
    return final_text, stream_error


def _balanced_json_object(text: str) -> Optional[str]:
    """括号配对扫描：提取 text 中首个括号平衡的 JSON 对象片段（字符串字面量
    内的引号/转义不参与配对）。栅栏包裹、嵌套对象、前后混杂文本均容忍——
    非贪婪正则遇嵌套对象会在首个 ``}`` 截出括号不平衡的片段，配对扫描不受
    影响。"""
    start = text.find("{")
    if start < 0:
        return None
    depth = 0
    in_str = False
    escaped = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    return None


def _parse_verdict(text: str) -> Optional[Dict[str, Any]]:
    """裁决 JSON 提取（容忍代码栅栏包裹与嵌套对象；词表对齐 liveness 判定）。"""
    if not text:
        return None
    candidates = [text.strip()]
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fenced:
        candidates.insert(0, fenced.group(1))
    balanced = _balanced_json_object(text)
    if balanced and balanced not in candidates:
        candidates.insert(0, balanced)
    for cand in candidates:
        try:
            payload = json.loads(cand)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict) and payload.get("verdict"):
            return {"verdict": str(payload["verdict"]),
                    "evidence": str(payload.get("evidence") or "")}
    return None


def result_gate_selfcheck(result_path: Path) -> Dict[str, Any]:
    """产物硬门：result gate selfcheck（与 daemon 收工硬门同源校验函数）。"""
    if not result_path.is_file():
        return {"exit_code": None, "passed": False,
                "detail": f"结果文件缺失：{result_path}"}
    try:
        chk = subprocess.run(
            [sys.executable, "-m", "core.agent_runner.result_gate",
             "--selfcheck", str(result_path)],
            cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        # 硬门子进程挂起按该车道硬门未过计入 failures，不放大成装置失败
        # 中止整轮验收
        return {"exit_code": None, "passed": False,
                "detail": "result gate selfcheck 超时（120s）"}
    except OSError as e:
        # spawn 期瞬态故障（本脚本并发拉起子进程时 fd/进程数耗尽等）同款
        # 收敛为该车道硬门未过，不放大成装置失败
        return {"exit_code": None, "passed": False,
                "detail": f"result gate selfcheck 启动失败：{e}"}
    return {
        "exit_code": chk.returncode,
        "passed": chk.returncode == 0,
        "detail": (chk.stderr or chk.stdout or "").strip()[:500],
    }


# ══════════════════════════════════════════════════════════════════════
# 证据判定（纯函数，fail-loud）
# ══════════════════════════════════════════════════════════════════════

def evaluate_agent_lane(ev: Dict[str, Any], real: bool = False) -> List[str]:
    """implementer/verifier 车道判定：返回失败明细（空 = 全过）。

    real=True（accept --go 真实车道）：真实模型终文本与工具面不受假端点
    步骤编排约束，去掉 smoke 专属判据（固定终文本 / TaskCreate 工具面 /
    假端点请求对账），只保留终文本非空下限；既有机制产物判据两模式同口径
    （真实车道由 _real_agent_lane 补采同形状证据）。
    """
    failures: List[str] = []
    if ev.get("error"):
        failures.append(f"车道异常：{ev['error']}")
        return failures
    if real:
        if not str(ev.get("output") or "").strip():
            failures.append("终态 output 为空（真实车道模型无终文本）")
    else:
        expect_text = ("实现冒烟完成" if ev["lane"] == "implementer"
                       else "验证冒烟完成")
        if ev.get("output") != expect_text:
            failures.append(
                f"终态 output={ev.get('output')!r}（期望 {expect_text!r}）")
    if not ev.get("session_id"):
        failures.append("session_id 缺失（session 事件未投影）")
    if not (ev.get("turns") or 0) >= 1:
        failures.append(f"num_turns={ev.get('turns')}（期望 ≥1）")
    if ev.get("usage_source") != "available":
        failures.append(f"usage_source={ev.get('usage_source')}（期望 available）")
    usage = ev.get("usage") or {}
    if not usage.get("input_tokens") or not usage.get("output_tokens"):
        failures.append(f"usage 数值异常：{usage}")
    if not ev.get("inflight_observed"):
        failures.append("未观测到在飞 dsh headless 进程（在飞判定失效）")
    rj = ev.get("run_jsonl_first")
    if not rj or rj.get("type") != "system" or rj.get("harness") != "dsh":
        failures.append(f"run jsonl 首行异常：{rj}")
    if ev.get("run_jsonl_last_type") != "result":
        failures.append(f"run jsonl 末行非 result 终态：{ev.get('run_jsonl_last_type')}")
    if not real and "TaskCreate" not in (ev.get("tool_use_names") or []):
        failures.append(
            f"Bundle Task 工具族未投影（tool_use={ev.get('tool_use_names')}）")
    proj = ev.get("projection")
    if not proj:
        failures.append("run_metrics 缺 projection 计数（可观测性三件套缺失）")
    else:
        if proj.get("harness") != "dsh":
            failures.append(f"projection.harness={proj.get('harness')}")
        received = proj.get("events_received") or {}
        if not received.get("final", 0) >= 1:
            failures.append(f"projection.events_received.final<1：{received}")
        bad = proj.get("bad_events") or {}
        if any(v for v in bad.values()):
            failures.append(f"坏事件计数非零：{bad}")
    if not ev.get("raw_dump_exists"):
        failures.append("原始 dsh 事件 dump 旁路文件缺失")
    elif ev.get("raw_dump_first_type") != "session":
        failures.append(f"dump 首行非 session：{ev.get('raw_dump_first_type')}")
    gate = ev.get("result_gate") or {}
    if not gate.get("passed"):
        failures.append(f"产物硬门 selfcheck 未过：{gate.get('detail')}")
    if ev["lane"] == "verifier" and not ev.get("verification_report_written"):
        failures.append("verifier 车道验证报告未落盘")
    if real:
        return failures
    if not ev.get("mock_requests"):
        failures.append("假模型端点零请求（交互未发生）")
    elif ev.get("mock_model_seen") != MOCK_MODEL:
        failures.append(
            f"假端点收到的 model={ev.get('mock_model_seen')}（期望 "
            f"{MOCK_MODEL}，patch 渲染未达传输层）")
    if ev.get("mock_requests") and not ev.get("mock_tools_contain_taskcreate"):
        failures.append("请求工具面未含 TaskCreate（Bundle 工具注册缺失）")
    return failures


def evaluate_judge_lane(ev: Dict[str, Any], real: bool = False) -> List[str]:
    """监督 judge 车道判定：run_one_shot 终态 + 在飞 + 裁决可解析。

    real=True 时去掉 smoke 专属的假端点请求对账（真实车道无假端点）。
    """
    failures: List[str] = []
    if ev.get("error"):
        failures.append(f"judge 车道异常：{ev['error']}")
        return failures
    if ev.get("timed_out"):
        failures.append("judge 车道超时收割（timed_out=True）")
    if ev.get("returncode") != 0:
        failures.append(f"judge 退出码={ev.get('returncode')}（期望 0）；"
                        f"stderr={ev.get('stderr_head')!r}")
    if not ev.get("inflight_observed"):
        failures.append("未观测到在飞 judge dsh 进程")
    if ev.get("stream_error"):
        failures.append(f"事件流异常：{ev['stream_error']}")
    verdict = ev.get("verdict")
    if not verdict:
        failures.append(f"裁决不可解析：final_text={ev.get('final_text')!r}")
    elif verdict.get("verdict") not in JUDGE_VERDICTS:
        failures.append(f"裁决词表外：{verdict.get('verdict')!r}")
    elif not verdict.get("evidence"):
        failures.append("裁决 evidence 为空")
    if not real and not ev.get("mock_requests"):
        failures.append("假模型端点零请求（judge 交互未发生）")
    return failures


def evaluate_evidence(lanes: List[Dict[str, Any]],
                      real: bool = False) -> Dict[str, Any]:
    """全量判定：任一车道任一检查不过 → 整体失败（fail-loud）。real=True
    切换真实车道判定口径（见 evaluate_agent_lane / evaluate_judge_lane）。"""
    failures: Dict[str, List[str]] = {}
    for ev in lanes:
        lane = ev.get("lane", "?")
        if lane == "judge":
            lane_failures = evaluate_judge_lane(ev, real=real)
        else:
            lane_failures = evaluate_agent_lane(ev, real=real)
        if lane_failures:
            failures[lane] = lane_failures
    return {"ok": not failures, "failures": failures}


def compare_baseline(lanes: List[Dict[str, Any]],
                     baseline_path: Optional[Path]) -> Dict[str, Any]:
    """与同夹具 claude 通道基线比对（耗时；基线文件由 claude 通道同夹具
    run 的 run_metrics 产出，``--baseline-json`` 提供）。缺基线 → 显式
    unavailable（不伪造对比结论）。"""
    if baseline_path is None or not Path(baseline_path).is_file():
        return {"status": "unavailable",
                "reason": "未提供 claude 通道基线（--baseline-json）；"
                          "smoke 模式默认无基线，真实验收由 accept --go "
                          "现场采集同夹具 claude 车道"}
    try:
        baseline = json.loads(Path(baseline_path).read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError) as e:
        # 非 UTF-8/二进制基线文件在读取阶段抛 UnicodeDecodeError（ValueError
        # 族，不被 OSError 覆盖）：同款降级 unavailable 不裸抛 traceback
        # （code-review item d11a2ef679dd）
        return {"status": "unavailable", "reason": f"基线文件不可读：{e}"}
    base_lanes = baseline.get("lanes") if isinstance(baseline, dict) else None
    if not isinstance(base_lanes, dict) and isinstance(baseline, dict):
        # 兼容 accept --go 产出的 rows 数组形态（{status, source, rows:
        # [{lane, claude_seconds, ...}]}；整份 accept 证据 JSON 同样可回灌，
        # 其 baseline 子对象即此形态）：就地投影成 lanes/duration_seconds，
        # 两模式基线互为 --baseline-json 输入
        rows_doc = baseline if isinstance(baseline.get("rows"), list) \
            else baseline.get("baseline")
        rows = rows_doc.get("rows") if isinstance(rows_doc, dict) else None
        if isinstance(rows, list):
            base_lanes = {
                r.get("lane"): {"duration_seconds": r.get("claude_seconds")}
                for r in rows if isinstance(r, dict) and r.get("lane")}
    if not isinstance(base_lanes, dict):
        return {"status": "unavailable", "reason": "基线文件缺 lanes 对象"}
    rows = []
    for ev in lanes:
        lane = ev.get("lane")
        base = base_lanes.get(lane)
        # 失败车道（装置异常路径）证据只有 lane/error 键、无 elapsed_seconds：
        # 折算 0 秒会让基线表渲染出 dsh=0、ratio=0.0 的误导行——与基线缺项
        # 分支同款置 None（code-review item 3c05b58cf78a）
        if (not isinstance(base, dict) or not base.get("duration_seconds")
                or "error" in ev or not ev.get("elapsed_seconds")):
            rows.append({"lane": lane, "dsh_seconds": ev.get("elapsed_seconds"),
                         "claude_seconds": None, "ratio": None})
            continue
        dsh_s = ev["elapsed_seconds"]
        try:
            claude_s = float(base["duration_seconds"])
        except (TypeError, ValueError) as e:
            # 基线文件是调用方任意提供的路径：畸形 duration_seconds 与缺
            # lanes 对象同款降级 unavailable（本函数在 run_smoke 的
            # try/except 之外调用，不裸抛 traceback）
            return {"status": "unavailable",
                    "reason": f"基线文件 lanes[{lane}].duration_seconds "
                              f"非数值（{base['duration_seconds']!r}）：{e}"}
        rows.append({
            "lane": lane, "dsh_seconds": dsh_s, "claude_seconds": claude_s,
            "ratio": round(dsh_s / claude_s, 3) if claude_s else None,
        })
    return {"status": "available", "source": str(baseline_path), "rows": rows}


# ══════════════════════════════════════════════════════════════════════
# 验收报告（五段证据 + 决策申请段；模板与 runbook 3.2 节同构）
# ══════════════════════════════════════════════════════════════════════

def render_report_md(evidence: Dict[str, Any]) -> str:
    """验收报告 Markdown（五段证据 + 决策申请段）——结构与
    docs/help/15-dsh-harness-runbook.md 报告模板节逐段同构。"""
    mode = evidence.get("meta", {}).get("mode", "?")
    lines: List[str] = []
    lines.append(f"# dsh 通道验收报告（{mode}）")
    lines.append("")
    lines.append(f"- 生成时间：{evidence.get('meta', {}).get('finished_at')}")
    fixture_cleanup = evidence.get("fixture_cleanup") or {}
    if fixture_cleanup.get("skipped"):
        fixture_note = (f"（--keep 保留："
                        f"`{evidence.get('meta', {}).get('fixture_kept', '?')}`，"
                        "需手工清理）")
    else:
        fixture_note = "（即测即弃，已清理）"
    lines.append(f"- 夹具前缀：`{evidence.get('meta', {}).get('prefix')}`"
                 f"{fixture_note}")
    lines.append(f"- 判定：**{'PASS' if evidence.get('evaluation', {}).get('ok') else 'FAIL'}**"
                 "（fail-loud：任一检查不过即 FAIL）")
    lines.append("")
    lines.append("## 一、各车道终态")
    lines.append("")
    lines.append("| 车道 | 终态 | 在飞判定 | turns | session | 耗时(s) |")
    lines.append("|---|---|---|---|---|---|")
    for ev in evidence.get("lanes", []):
        if ev.get("lane") == "judge":
            terminal = "returncode=%s" % ev.get("returncode")
            if ev.get("timed_out"):
                terminal += " (timed_out)"
            inflight = "✓" if ev.get("inflight_observed") else "✗"
            lines.append(f"| judge | {terminal} | {inflight} | - | - | "
                         f"{ev.get('elapsed_seconds')} |")
        elif ev.get("lane", "").startswith("claude"):
            # claude 基线车道（--go 现场采集）非 dsh 证据面：标注基线并只
            # 展示耗时，不按 dsh 车道字段取值（避免成片 None 单元格）
            lines.append(f"| {ev.get('lane')} | -（claude 基线车道）| - | - | "
                         f"- | {ev.get('elapsed_seconds')} |")
        else:
            inflight = "✓" if ev.get("inflight_observed") else "✗"
            lines.append(
                f"| {ev.get('lane')} | {ev.get('run_jsonl_last_type')} | "
                f"{inflight} | {ev.get('turns')} | "
                f"{'有' if ev.get('session_id') else '无'} | "
                f"{ev.get('elapsed_seconds')} |")
    lines.append("")
    lines.append("## 二、投影计数与坏事件统计")
    lines.append("")
    lines.append("| 车道 | final 收到 | 投影各类型 | 坏事件（解析失败/未知类型/超限截断） |")
    lines.append("|---|---|---|---|")
    for ev in evidence.get("lanes", []):
        if ev.get("lane", "").startswith("claude"):
            lines.append(
                f"| {ev.get('lane')} | -（claude 基线车道不落投影）| - | - |")
            continue
        proj = ev.get("projection")
        if ev.get("lane") == "judge" or not proj:
            lines.append(f"| {ev.get('lane')} | -（one-shot 通道不落投影）| - | - |")
            continue
        bad = proj.get("bad_events") or {}
        lines.append(
            f"| {ev.get('lane')} | {(proj.get('events_received') or {}).get('final')} | "
            f"{json.dumps(proj.get('events_projected') or {}, ensure_ascii=False)} | "
            f"{bad.get('json_parse_failed')}/{bad.get('unknown_type')}/"
            f"{bad.get('over_limit_truncated')} |")
    lines.append("")
    lines.append("## 三、usage 降级情况")
    lines.append("")
    lines.append("| 车道 | usage_source | input | output | cost_usd |")
    lines.append("|---|---|---|---|---|")
    for ev in evidence.get("lanes", []):
        if ev.get("lane") == "judge":
            lines.append(f"| judge | -（judge 通道不落 run usage）| - | - | - |")
            continue
        if ev.get("lane", "").startswith("claude"):
            lines.append(
                f"| {ev.get('lane')} | -（claude 基线车道）| - | - | - |")
            continue
        usage = ev.get("usage") or {}
        lines.append(
            f"| {ev.get('lane')} | {ev.get('usage_source')} | "
            f"{usage.get('input_tokens')} | {usage.get('output_tokens')} | "
            f"{usage.get('cost_usd')} |")
    lines.append("")
    lines.append("## 四、耗时对比 claude 基线")
    lines.append("")
    baseline = evidence.get("baseline") or {}
    if baseline.get("status") == "available":
        lines.append("| 车道 | dsh(s) | claude(s) | 倍率 |")
        lines.append("|---|---|---|---|")
        for row in baseline.get("rows", []):
            lines.append(f"| {row.get('lane')} | {row.get('dsh_seconds')} | "
                         f"{row.get('claude_seconds')} | {row.get('ratio')} |")
    else:
        lines.append(f"基线状态：**unavailable**——{baseline.get('reason', '')}")
    lines.append("")
    lines.append("## 五、产物硬门结果")
    lines.append("")
    lines.append("| 车道 | 结果文件 | result gate selfcheck |")
    lines.append("|---|---|---|")
    for ev in evidence.get("lanes", []):
        if ev.get("lane") == "judge":
            lines.append("| judge | -（judge 通道无结果文件产物）| - |")
            continue
        if ev.get("lane", "").startswith("claude"):
            # 基线车道有 result_gate（成功路径），照常展示自检结论
            gate = ev.get("result_gate") or {}
            lines.append(f"| {ev.get('lane')} | -（claude 基线车道）| "
                         f"{'PASS' if gate.get('passed') else 'FAIL'} |")
            continue
        gate = ev.get("result_gate") or {}
        lines.append(f"| {ev.get('lane')} | `{ev.get('result_file_path')}` | "
                     f"{'PASS' if gate.get('passed') else 'FAIL'} |")
    lines.append("")
    lines.append("## 六、默认值翻转决策申请（用户裁决项）")
    lines.append("")
    lines.append("> 本段为**决策申请**，不是决策。`agent.harness` 缺省值是否"
                 "由 `claude` 翻转为 `dsh` 由用户依据本报告裁决；翻转属后续"
                 "一次性微变更（config 缺省值 + ADR-271 补记），不在验收链路"
                 "自动化范围内。")
    lines.append("")
    ok = evidence.get("evaluation", {}).get("ok")
    lines.append("- 建议：%s" % (
        "证据齐备，可进入真实验收（accept --go）或由用户裁决翻转" if ok
        else "存在失败项（见证据文件 failures），不建议翻转"))
    if baseline.get("status") == "available":
        lines.append("- 影响面：耗时对比见第四节；假端点证据与真实模型行为"
                     "差异需以真实证据（accept --go 产出）复核")
    else:
        lines.append("- 影响面：缺 claude 基线对比与真实模型行为证据，翻转"
                     "决策只认真实证据")
    lines.append("")
    return "\n".join(lines)


def write_evidence(evidence: Dict[str, Any], evidence_dir: Path,
                   stem: str) -> Path:
    evidence_dir.mkdir(parents=True, exist_ok=True)
    path = evidence_dir / f"{stem}.json"
    path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    return path


# ══════════════════════════════════════════════════════════════════════
# 模式：smoke（假端点全链冒烟，无凭据可重复）
# ══════════════════════════════════════════════════════════════════════

def run_smoke(args: argparse.Namespace) -> int:
    started = utc_iso()
    prefix = unique_prefix()
    lanes = [l.strip() for l in (args.lanes or ",".join(SMOKE_LANES)).split(",")
             if l.strip()]
    # 保序去重：重复车道会让第二个线程 mkdir 撞名，报出误导性装置错误
    lanes = list(dict.fromkeys(lanes))
    unknown = [l for l in lanes if l not in SMOKE_LANES]
    if unknown or not lanes:
        print(f"未知车道：{unknown}（合法值 {list(SMOKE_LANES)}）",
              file=sys.stderr)
        return 2

    # 装置创建收口进 try（code-review item 61687c562eff）：/tmp 写满或权限
    # 异常时 mkdtemp/mkdir 抛 OSError，裸抛以 traceback + 退出码 1 收场，
    # 违背模块头「2=用法/装置错误」退出码契约（同 run_accept 路径解析收口）
    holder: Optional[Path] = None
    try:
        holder = Path(tempfile.mkdtemp(prefix=f"{FIXTURE_STEM}-"))
        fixture = build_fixture(holder, prefix)
        workdir = holder / "mock"
        workdir.mkdir()
    except (ValueError, OSError) as e:
        print(f"夹具装置创建失败：{e}", file=sys.stderr)
        # mkdtemp 成功但 build_fixture/workdir.mkdir 中途失败：holder 已落
        # 磁盘而 evidence 未产出、前缀无从追查——按模块头零残留契约就地
        # 回收（同 finally 的 rmtree 口径）；mkdtemp 自身失败时 holder 为 None
        if holder is not None:
            shutil.rmtree(holder, ignore_errors=True)
        return 2
    device: Optional[Dict[str, Any]] = None
    evidence: Dict[str, Any] = {
        "meta": {"spec": "dsh-primary-acceptance-switch", "mode": "smoke",
                 "prefix": prefix, "lanes": lanes, "started_at": started,
                 "repo_root": str(REPO_ROOT), "dsh_profile": args.profile},
        "lanes": [],
    }
    try:
        device = prepare_dsh_home(profile=args.profile, workdir=workdir)
        evidence["meta"]["dsh_home"] = device["home"]
        if device.get("plugin_add_fallback"):
            evidence["meta"]["plugin_add_fallback"] = \
                device["plugin_add_fallback"]
        # 三车道并发驱动（各车道独立 mock 端点/端口/步骤脚本/请求日志，彼此
        # 无共享可变状态；DSH_HOME 只读共享——daemon 下 adapter 单例并发驱动
        # 多 run 本就是适配层既定形态）。进程级当前 adapter 在整个并发窗口钉
        # 在 dsh adapter 上：车道内 set/restore 的 prev 均为等价配置的 dsh
        # 实例，永不落到 claude 惰性回落。两 agent 车道共享
        # .fenix-run-result.json 写点，result gate 自检统一推迟到全部车道
        # 收口后补算（写完再读；判据自 payload 内 spec 定位 tasks.md，两车道
        # 种子等价，判定值不变）。
        from core.agent_runner.harness import resolve_adapter, set_current_adapter
        shared_adapter = resolve_adapter("dsh", {"agent": {
            "harness": "dsh", "dsh_home": device["home"],
            "dsh_profile": device["profile"]}})
        prev_adapter = set_current_adapter(shared_adapter)
        try:
            # 共享健康预检（车道启动前单次 check_health 取代两 agent 车道各自
            # 并发的 check_health）：同一 adapter 配置、同一 fail-loud 语义（预检
            # 失败经外层 except 落 device_error → 整体 ok=False），少起 2 次 dsh
            # 子进程，且把「并发组合撕裂退避重试（0.5/1.0s）」移出车道关键路径
            # ——健康门在车道起步前已过，撕裂源头交织不再落在被测车道窗口内。
            _check_health_with_retry(shared_adapter)
            lane_evs: Dict[str, Dict[str, Any]] = {}
            # 车道资源登记（code-review item 0df5709864be）：兜底超时路径据此
            # 对仍挂起车道线程持有的 mock/runner 做有界收割；车道正常收口
            # （with 退出，mock 已 stop）即注销，超时收割只作用于挂起者
            lane_mocks: Dict[str, Any] = {}
            lane_reapers: Dict[str, Any] = {}

            def _drive_lane(lane: str) -> None:
                ev: Dict[str, Any]
                try:
                    (workdir / lane).mkdir()
                    # 步骤脚本启动前落盘（服务器启动时一次性加载）
                    steps = lane_steps(lane, fixture)
                    with MockModelServer(steps, workdir / lane) as mock:
                        lane_mocks[lane] = mock
                        try:
                            if lane == "judge":
                                ev = run_judge_lane(
                                    device=device, fixture=fixture,
                                    mock=mock, timeout=args.timeout,
                                    proc_sink=lambda proc: lane_reapers.update(
                                        {lane: lambda: _reap_spawned_proc(proc)}))
                            else:
                                ev = run_agent_lane(
                                    lane=lane, device=device,
                                    fixture=fixture, mock=mock,
                                    timeout=args.timeout,
                                    defer_result_gate=True,
                                    skip_health_check=True,
                                    runner_sink=lambda runner: lane_reapers.update(
                                        {lane: lambda: reap_lane_processes(runner)}))
                        finally:
                            lane_mocks.pop(lane, None)
                            lane_reapers.pop(lane, None)
                except Exception as e:  # noqa: BLE001 — 车道装置失败入证据 fail-loud
                    ev = {"lane": lane, "error": repr(e)}
                lane_evs[lane] = ev
                # 逐车道渐进输出（Dashboard 可见性）
                print(f"[lane] {lane}: "
                      f"{'error: ' + ev['error'] if ev.get('error') else 'done'}"
                      f"（{ev.get('elapsed_seconds')}s）", file=sys.stderr,
                      flush=True)

            # 车道线程启动（预检抛错同样经本 finally 恢复进程级当前 adapter）
            lane_threads = [
                threading.Thread(target=_drive_lane, args=(lane,),
                                 name=f"dsh-acc-{lane}", daemon=True)
                for lane in lanes]
            for th in lane_threads:
                th.start()
            # join 兜底超时（防御深度）：车道内层各有超时（agent 车道
            # lane_deadline=timeout+60 观测窗 + reap 兜底、judge 车道
            # run_one_shot(timeout) 两段式收割），正常路径必然归位；但内层
            # 收割机制自身失效时 _drive_lane 会永久挂起，裸 join 让整轮验收
            # 无限阻塞、证据文件永不落盘。共享截止取 timeout+180（略大于最
            # 慢内层总时限 timeout+60+收割余量），任一车道超时按装置失败
            # 抛出 → 经外层 except 落 device_error，评估/落盘/退出照常收口
            # join 兜底截止同用 monotonic（code-review item 52dead905b99）：
            # 与车道观测窗同钟，墙钟回拨不会提前耗尽兜底窗
            lane_join_deadline = time.monotonic() + args.timeout + 180
            for th in lane_threads:
                th.join(timeout=max(0.0, lane_join_deadline - time.monotonic()))
                if th.is_alive():
                    # 兜底超时的有界收割（code-review item 0df5709864be）：仍
                    # 挂起车道线程持有的 runner/mock 不在任何 finally 链上
                    # （daemon 线程不随主进程退出收尾），直接 raise 会让该车道
                    # 拉起的 node 假端点与在飞 dsh headless 进程在主进程退出
                    # 后成孤儿驻留——raise 前对仍登记的车道资源补一次 reap +
                    # mock stop（正常收口车道此刻已注销登记；与挂起车道线程
                    # 并发访问由收割原语的 poll/ProcessLookupError 防护兜住，
                    # 逐项吞掉异常不放大装置失败收口；登记 dict 的遍历快照
                    # 走 _snapshot_dict_values 短重试——裸 list() 与并行收口
                    # 车道的 pop 交错抛 RuntimeError，会以裸异常顶替本兜底
                    # 「超时未归」文案、根因信息失真）
                    for _reap in _snapshot_dict_values(lane_reapers):
                        try:
                            _reap()
                        except Exception:  # noqa: BLE001 — 收割失败不阻断收口
                            pass
                    for _mock in _snapshot_dict_values(lane_mocks):
                        try:
                            _mock.stop()
                        except Exception:  # noqa: BLE001 — 收割失败不阻断收口
                            pass
                    raise RuntimeError(
                        f"smoke 车道线程 {th.name} 兜底超时未归"
                        f"（run_timeout_seconds={int(args.timeout)}+180s，"
                        f"内层车道超时收割失效？）——按装置失败收口")
        finally:
            set_current_adapter(prev_adapter)

        # result gate 补算（全部车道写点已收口；与串行同判据同判定对象）。
        # 各车道 selfcheck 是相互独立的子进程、结果只写各自的 ev 键——线程
        # 并发等待不改变任何判定值，只把 2×(python -m spawn) 的串行墙钟压成
        # 一轮并发（regression-long-test 优化：车道收口后的判后开销不占车道
        # 被测窗口）。
        gate_lanes = [lane for lane in lanes
                      if (lane_evs.get(lane) or {}).get("result_file_path")
                      and "result_gate" not in lane_evs[lane]]

        def _gate_selfcheck(lane: str) -> None:
            ev = lane_evs[lane]
            try:
                ev["result_gate"] = result_gate_selfcheck(
                    Path(ev["result_file_path"]))
            except Exception as e:  # noqa: BLE001 — 线程内裸异常同收敛为硬门未过
                # daemon 线程裸异常只落 stderr，ev["result_gate"] 永不写入时
                # 评估面 fallback 报「selfcheck 未过：None」、根因不进证据文件
                # （code-review item 0a47833f9e3f）——按 TimeoutExpired/OSError
                # 同款失败形态落盘
                ev["result_gate"] = {"exit_code": None, "passed": False,
                                     "detail": repr(e)}

        gate_threads = [
            threading.Thread(target=_gate_selfcheck, args=(lane,),
                             name=f"dsh-acc-gate-{lane}", daemon=True)
            for lane in gate_lanes]
        for th in gate_threads:
            th.start()
        for th in gate_threads:
            th.join()
        for lane in lanes:
            evidence["lanes"].append(lane_evs[lane])
    except Exception as e:  # noqa: BLE001 — 装置失败同样 fail-loud 入证据
        evidence["device_error"] = repr(e)
    finally:
        if device is not None:
            dispose_dsh_home(device)
        if args.keep:
            # 调试保留：跳过清理与残留核对（runbook 手工清理兜底命令收尾）
            evidence["fixture_cleanup"] = {
                "removed": [], "parent_removed": False, "residue_free": None,
                "skipped": True, "reason": f"--keep 保留夹具 {holder}",
                "manual_cleanup": (
                    f"rm -rf {holder}；再核对 rm -rf ~/.dsh 中 *{prefix}* 残留")}
            evidence["residue_check"] = {"residue_free": None,
                                         "skipped": True}
            evidence["meta"]["fixture_kept"] = str(holder)
        else:
            evidence["fixture_cleanup"] = cleanup_fixture(fixture)
            shutil.rmtree(holder, ignore_errors=True)
            evidence["residue_check"] = residue_check(prefix, fixture, holder)

    evidence["baseline"] = compare_baseline(
        evidence["lanes"],
        Path(args.baseline_json) if args.baseline_json else None)
    evidence["evaluation"] = evaluate_evidence(evidence["lanes"])
    if evidence.get("device_error"):
        evidence["evaluation"]["ok"] = False
        evidence["evaluation"]["failures"]["device"] = [evidence["device_error"]]
    cleanup = evidence["fixture_cleanup"]
    if cleanup.get("residue_free") is False:
        evidence["evaluation"]["ok"] = False
        evidence["evaluation"]["failures"]["fixture_cleanup"] = [
            "夹具清理后仍有残留"]
    if evidence["residue_check"].get("residue_free") is False:
        evidence["evaluation"]["ok"] = False
        evidence["evaluation"]["failures"]["residue_check"] = \
            evidence["residue_check"].get("problems") or ["残留核对未过"]
    evidence["meta"]["finished_at"] = utc_iso()

    evidence_dir = Path(args.evidence_dir or DEFAULT_EVIDENCE_DIR)
    # 证据落盘收口（code-review item 81713d377a47）：磁盘满/权限异常时
    # write_evidence 抛 OSError，裸抛以 traceback + 非受控退出码收场——
    # 全绿验收轮会被外部调用方按 exit 1 误读为验收失败，违背模块头
    # 「2=用法/装置错误」退出码契约（同装置创建路径 item 61687c562eff
    # 收口口径；此时评估已完成、夹具已清理，stderr 留痕是唯一诚实干道）
    try:
        path = write_evidence(evidence, evidence_dir,
                              f"dsh-acceptance-smoke-{prefix}")
    except OSError as e:
        print(f"证据写盘失败：{evidence_dir}：{e}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(evidence, ensure_ascii=False, indent=2))
    else:
        _print_summary(evidence, path)
    return 0 if evidence["evaluation"]["ok"] else 1


def residue_check(prefix: str, fixture: Dict[str, Any],
                  holder: Optional[Path] = None) -> Dict[str, Any]:
    """零残留核对（spec Scenario「假端点模式可重复」）：真实项目注册表与
    ~/.dsh 零残留。"""
    problems: List[str] = []
    # HOME 解析收口（code-review item e441c9f9788a）：HOME 未设置且 passwd
    # 查询失败时 Path.home() 裸抛 RuntimeError，从 run_smoke/execute_real_
    # acceptance 的 finally 段逃逸，评估结果与证据 JSON 尚未落盘即以 traceback
    # + 退出码 1 收场，破坏模块头退出码契约（口径对齐仓库 CLI expanduser
    # 防护惯例）
    try:
        home = Path.home() / ".dsh"
    except (OSError, RuntimeError) as e:
        home = None
        # fail-loud：与下方「~/.dsh 扫描失败」分支同口径计入 problems，
        # residue_free=False 使评估判 FAIL
        problems.append(f"无法定位 HOME（{e}），~/.dsh 残留核对跳过")
    if home is not None and home.is_dir():
        try:
            names = [p.name for p in home.rglob(f"*{prefix}*")]
            if names:
                problems.append(f"~/.dsh 出现夹具残留：{names[:5]}")
        except OSError as e:
            problems.append(f"~/.dsh 扫描失败：{e}")
    # 夹具目录树必须已消失（cleanup_fixture 后核对）
    for key in ("project_root", "worktree"):
        if Path(fixture[key]).exists():
            problems.append(f"夹具未清理：{fixture[key]}")
    if holder is not None and holder.exists():
        problems.append(f"夹具父目录未清理：{holder}")
    return {"residue_free": not problems, "problems": problems}


def _print_summary(evidence: Dict[str, Any], path: Path) -> None:
    meta = evidence.get("meta", {})
    ev_all = evidence.get("evaluation", {})
    print(f"== dsh 验收（{meta.get('mode')}）前缀 {meta.get('prefix')} ==")
    for ev in evidence.get("lanes", []):
        lane = ev.get("lane")
        if ev.get("error"):
            print(f"  [{lane}] ERROR: {ev['error']}")
        else:
            print(f"  [{lane}] ok（{ev.get('elapsed_seconds')}s）")
    for name, failures in (ev_all.get("failures") or {}).items():
        for f in failures:
            print(f"  [FAIL:{name}] {f}")
    print(f"判定：{'PASS' if ev_all.get('ok') else 'FAIL'}；证据：{path}")


# ══════════════════════════════════════════════════════════════════════
# 模式：accept（真实全链验收——自检/dry-run/--go 人工触发）
# ══════════════════════════════════════════════════════════════════════

def accept_selfcheck(project_root: Path, profile: str,
                     with_claude_baseline: bool) -> List[Dict[str, Any]]:
    """真实验收前置自检（缺项列缺失项+修复指引；全程零真实模型调用）。

    检查项：dsh 在 PATH + 健康门（版本白名单/Bundle 挂载/headless 运行时）、
    provider 链凭据（llm.providers baseurl+apikey 非空，值脱敏）、claude CLI
    （基线车道）、临时夹具可写。
    """
    checks: List[Dict[str, Any]] = []

    def add(name: str, ok: bool, detail: str, fix: str = "") -> None:
        checks.append({"name": name, "ok": ok, "detail": detail, "fix": fix})

    if shutil.which("dsh") is None:
        add("dsh 可用", False, "dsh 不在 PATH",
            "npm install -g @deepseek-ai/dsh（见 dsh-bundle/README.md 部署段）")
    else:
        add("dsh 可用", True, f"PATH 命中：{shutil.which('dsh')}")

    # 配置单次解析（code-review item fcac790f8719）：provider 链凭据与 dsh
    # 健康门（agent.dsh_api）两处消费共用同一份，删除下方重复的别名再导入
    # （_ConfigLoader）与二次 resolve_config——解析代价上升时不再双倍放大。
    cfg = None
    cfg_error: Optional[Exception] = None
    try:
        from core.config import ConfigLoader
        cfg = ConfigLoader.resolve_config(project_root)
    except Exception as e:  # noqa: BLE001 — 配置解析失败即缺凭据
        cfg_error = e

    # provider 链凭据（accept 的模型三要素来源；值永不打印）
    providers: List[Dict[str, Any]] = []
    if cfg is None:
        add("provider 链凭据", False, f"配置解析失败：{cfg_error}",
            "检查 .fenix/config.yaml 的 llm.providers 段")
    else:
        prov_error = ""
        try:
            raw = ((cfg.get("llm") or {}).get("providers")) or []
        except AttributeError:
            # llm 键为非 dict 真值（如手改 YAML 误写成字符串/列表）时 .get
            # 抛 AttributeError（code-review item 6d29405384a5）：不防护会让
            # dry-run 整条自检以裸 traceback 收场、无缺失项清单——降级为缺项
            # 条目，与 execute_real_acceptance（item 523b310151a6）的可读
            # 降级口径一致。
            raw = None
            prov_error = ("llm 键形状非法（应为映射，实为 "
                          f"{type(cfg.get('llm')).__name__}）")
        if isinstance(raw, list):
            providers = [p for p in raw
                         if isinstance(p, dict) and p.get("baseurl")
                         and p.get("apikey")]
        elif raw:
            # providers 段为非列表真值（如手改 YAML 误写成单对象映射）时
            # （code-review item 499536b5052e）：只报「无 baseurl+apikey 齐备
            # 项」会让修复指引指向添加 provider 而非纠正形状——与上方 llm 键
            # 形状非法的降级口径对齐
            prov_error = ("llm.providers 形状非法（应为列表，实为 "
                          f"{type(raw).__name__}）")
        if providers:
            p0 = providers[0]
            names = [str(p.get("name")) for p in providers]
            add("provider 链凭据", True,
                f"{len(providers)} 个可用 provider：{names}；缺省选中首个 "
                f"baseurl={_host_of(str(p0.get('baseurl')))}，"
                f"apikey={redact(str(p0.get('apikey')))}"
                f"（首个可能已失效——用 --provider <name> 显式指定）")
        else:
            add("provider 链凭据", False,
                prov_error or "llm.providers 无 baseurl+apikey 齐备项",
                "在 .fenix/config.yaml 的 llm.providers 配置 baseurl+apikey")

    # dsh 健康门（真实部署：默认 DSH_HOME + profile）
    if shutil.which("dsh") is not None:
        try:
            from core.agent_runner.harness import resolve_adapter
            # 线协议随 config 装配（agent.dsh_api）：Anthropic 兼容形态
            # baseurl 须配 anthropic-messages，否则健康门过的 Bundle 照样
            # 在真实调用上 TRANSPORT 断流（2026-10-14 两轮验收实证）。
            _dsh_api = (
                str(ConfigLoader.get(cfg, "agent.dsh_api", "") or "").strip()
                if cfg is not None else "")
            # dsh_home 显式对齐 --go 路径（execute_real_acceptance 同键，
            # code-review item affce3f38e52）：harness._dsh_str_param 对
            # 「缺键」与「空串」均归一化空串、下游 falsy 不注入 DSH_HOME，
            # 语义当前等价；显式传是为锁死两处装配键集合一致，防漂移。
            adapter = resolve_adapter("dsh", {"agent": {
                "harness": "dsh", "dsh_profile": profile,
                "dsh_home": os.environ.get("DSH_HOME", ""),
                "dsh_api": _dsh_api}})
            adapter.check_health()
            add("dsh 健康门", True,
                f"版本白名单 + Bundle 挂载探测通过（profile={profile}）")
        except Exception as e:  # noqa: BLE001 — 健康门异常含修复指引
            add("dsh 健康门", False, str(e),
                "按 dsh-bundle/README.md 部署段修复，或将 agent.harness 改回 "
                "claude")

    if with_claude_baseline:
        if shutil.which("claude") is None:
            add("claude CLI（基线车道）", False, "claude 不在 PATH",
                "安装 claude CLI，或以 --no-claude-baseline 跳过基线对比"
                "（报告第四节将标记 unavailable）")
        else:
            add("claude CLI（基线车道）", True,
                f"PATH 命中：{shutil.which('claude')}")

    try:
        probe = Path(tempfile.mkdtemp(prefix=f"{FIXTURE_STEM}-probe-"))
        shutil.rmtree(probe, ignore_errors=True)
        add("临时夹具可写", True, "临时目录可创建可删除")
    except OSError as e:
        add("临时夹具可写", False, f"临时目录创建失败：{e}", "检查 TMPDIR 权限")
    return checks


def dry_run_plan(lanes: List[str],
                 args: argparse.Namespace) -> List[Dict[str, Any]]:
    """dry-run 计划（预演输出；不发起任何调用）。"""
    plan: List[Dict[str, Any]] = []
    baseline = not args.no_claude_baseline
    order = (["claude-implementer（基线）"] if baseline else []) + list(lanes)
    for lane in order:
        harness = "claude" if lane.startswith("claude") else "dsh"
        plan.append({
            "lane": lane,
            "harness": harness,
            "driver": ("harness.run_one_shot（监督 judge 通道）" if "judge" in lane
                       else "AgentRunner._run_agent"),
            "expected_timeout_seconds": args.timeout,
            "real_model_call": True,
        })
    plan.append({
        "lane": "报告产出",
        "harness": "-",
        "driver": "render_report_md → 五段证据 + 决策申请段",
        "expected_timeout_seconds": 0,
        "real_model_call": False,
        # 文件名含运行时生成的唯一前缀（code-review item 8fdd5858d3ed）：
        # 预演计划按字面去找静态路径会落空，给出占位描述并注明前缀来源
        "output": (str(Path(args.evidence_dir or DEFAULT_EVIDENCE_DIR) /
                       "dsh-acceptance-real-<prefix>.json")
                   + " 与同名 .md（<prefix> 为运行时生成的唯一前缀）"),
    })
    return plan


def run_accept(args: argparse.Namespace) -> int:
    # expanduser（code-review item cb5b661b9cb2）：引号包裹传入的 ~ 开头路径按
    # 字面解析会读不到 provider 凭据、自检把缺项误归因 config，口径对齐仓库 CLI
    try:
        # 路径解析收口进 try（与 fenix_detect_artifacts.py 等仓库 CLI 惯例对齐）：
        # expanduser 解析不出家目录抛 RuntimeError、含空字节路径在构造阶段抛
        # ValueError，裸抛会以 traceback 收场而非可读错误退出
        project_root = Path(args.project_root or REPO_ROOT).expanduser().resolve()
    except (ValueError, OSError, RuntimeError) as e:
        print(f"错误: 项目根目录无法解析: {e}", file=sys.stderr)
        # 参数/装置错误按模块头口径归 2（code-review item 9e78b1086b81）：
        # 该路径失败无证据文件产出，归 1 会与「验收失败（证据内含明细）」
        # 语义混淆，命令行调用方判读口径不稳。
        return 2
    profile = args.profile
    checks = accept_selfcheck(project_root, profile,
                              with_claude_baseline=not args.no_claude_baseline)
    missing = [c for c in checks if not c["ok"]]
    plan = dry_run_plan(list(SMOKE_LANES), args)

    if not args.go:
        # 预演：自检 + dry-run 计划；缺项列出修复指引；**零真实模型调用**
        print("== dsh 真实验收预演（dry-run，未发起任何真实模型调用）==")
        for c in checks:
            mark = "✓" if c["ok"] else "✗"
            print(f"  [{mark}] {c['name']}：{c['detail']}")
            if not c["ok"] and c.get("fix"):
                print(f"        修复指引：{c['fix']}")
        print("-- 执行计划 --")
        for step in plan:
            print(f"  - {step['lane']}（{step['harness']}，"
                  f"{step['driver']}，timeout={step['expected_timeout_seconds']}s）")
        if missing:
            print(f"自检未过：{len(missing)} 项缺失——修复后重跑；本次未执行"
                  f"任何真实调用", file=sys.stderr)
            # 自检拒绝无证据文件产出，按模块头口径归 2（用法/装置错误）——
            # 归 1 会被「验收失败（证据内含明细）」误读（同上方路径解析
            # 收口先例；code-review item 5c27cb8e8983）
            return 2
        print("自检全绿。真实执行需显式 --go（人工触发；见 .fenix/todo.md "
              "真实验收执行请求）")
        return 0

    # ── --go：真实执行（人工触发路径）────────────────────────────────
    if missing:
        print("自检未过，拒绝 --go 真实执行；缺失项：",
              "；".join(c["name"] for c in missing), file=sys.stderr)
        # 同自检拒绝口径：无证据文件产出，归 2（item 5c27cb8e8983）
        return 2
    return execute_real_acceptance(args, project_root, profile, checks)


def execute_real_acceptance(args: argparse.Namespace, project_root: Path,
                            profile: str, checks: List[Dict[str, Any]]) -> int:
    """真实验收执行（--go）：同夹具 dsh 三车道 + claude 基线车道（可选），
    产出五段证据报告。"""
    from core.config import ConfigLoader
    try:
        # provider 选择段（resolve_config→env_overrides 构造）整体纳入 try
        # （code-review item 523b310151a6）：若 config 的 llm 键为非 dict 真值，
        # .get 抛 AttributeError 会以裸 traceback 收场；accept_selfcheck 同款
        # 表达式降级为「配置解析失败」并拒绝 --go，两处口径保持一致。
        cfg = ConfigLoader.resolve_config(project_root)
        # provider 选择：--provider 按 name 精确选；缺省取首个合格项——盲取
        # providers[0] 曾选中已失效网关（404，2026-10-14 run1 实证），自检段
        # 会列出全部候选名提示显式指定。
        providers = [p for p in (cfg.get("llm") or {}).get("providers") or []
                     if isinstance(p, dict) and p.get("baseurl") and p.get("apikey")]
        wanted = str(getattr(args, "provider", "") or "").strip()
        if wanted:
            provider = next((p for p in providers
                             if str(p.get("name", "")) == wanted), None)
            if provider is None:
                print(f"--provider {wanted!r} 不在 provider 链：可用 "
                      f"{[str(p.get('name')) for p in providers]}", file=sys.stderr)
                # 前置拒绝（provider/model 缺失）无证据文件产出，归 2 对齐
                # 模块头「2=用法/装置错误」（item 5c27cb8e8983，同 run_accept
                # 自检拒绝口径）；下方链空/model 缺失两分支同此
                return 2
        else:
            provider = providers[0] if providers else None
        if provider is None:
            print("provider 链无 baseurl+apikey 齐备项", file=sys.stderr)
            return 2
        model = args.model or str(provider.get("model") or "")
        if not model:
            print("未指定 --model 且 provider 缺 model 字段——dsh 通道要求显式模型",
                  file=sys.stderr)
            return 2
        env_overrides = {
            "ANTHROPIC_BASE_URL": str(provider["baseurl"]),
            "ANTHROPIC_API_KEY": str(provider["apikey"]),
        }
    except Exception as e:  # noqa: BLE001 — 配置解析失败可读退出，不裸抛 traceback
        print(f"配置解析失败：{e}", file=sys.stderr)
        # 前置拒绝（配置解析失败/provider 链取值异常）无证据文件产出，归 2
        # 对齐模块头「2=用法/装置错误」（code-review item a1d1c098089b，同
        # 上方 provider/model 缺失分支与 run_accept 自检拒绝口径）；归 1 会
        # 被命令行调用方误读为「验收失败且已有证据」
        return 2

    started = utc_iso()
    prefix = unique_prefix()
    # 装置创建收口进 try（code-review item 61687c562eff，同 run_smoke 口径）：
    # mkdtemp/build_fixture 抛 OSError 时以裸 traceback + 退出码 1 收场，违背
    # 模块头「2=用法/装置错误」契约；此处失败无证据文件产出，归 1 会与
    # 「验收失败（证据内含明细）」语义混淆（同 run_accept 路径解析收口先例）
    holder: Optional[Path] = None
    try:
        holder = Path(tempfile.mkdtemp(prefix=f"{FIXTURE_STEM}-"))
        fixture = build_fixture(holder, prefix)
    except (ValueError, OSError) as e:
        print(f"夹具装置创建失败：{e}", file=sys.stderr)
        # mkdtemp 成功但 build_fixture 中途失败：holder 已落磁盘而 evidence
        # 未产出、前缀无从追查——按模块头零残留契约就地回收（同 finally 的
        # rmtree 口径）；mkdtemp 自身失败时 holder 为 None
        if holder is not None:
            shutil.rmtree(holder, ignore_errors=True)
        return 2
    evidence: Dict[str, Any] = {
        "meta": {"spec": "dsh-primary-acceptance-switch", "mode": "accept",
                 "prefix": prefix, "started_at": started,
                 "repo_root": str(REPO_ROOT), "dsh_profile": profile,
                 "model": model,
                 "baseurl_host": _host_of(str(provider["baseurl"])),
                 # 自检基线随证据落档：--go 可追溯执行时刻的自检结论（已脱敏）
                 "selfcheck": checks},
        "lanes": [],
    }
    try:
        from core.agent_runner.harness import resolve_adapter, set_current_adapter
        # 真实部署不隔离 home：adapter 按 ambient DSH_HOME/默认 home 装配；
        # 线协议随 config 装配（agent.dsh_api，见 self-check 同款注释）
        adapter = resolve_adapter("dsh", {"agent": {
            "harness": "dsh", "dsh_profile": profile,
            "dsh_home": os.environ.get("DSH_HOME", ""),
            "dsh_api": str(ConfigLoader.get(cfg, "agent.dsh_api", "") or "").strip()}})
        adapter.check_health()

        # 与同文件车道纪律一致：进入循环前装配并记录 prev，每条车道收口恢复
        # prev（此前 finally 硬编码新建 ClaudeAdapter()，不随调用方上下文走）
        prev_adapter = set_current_adapter(adapter)
        lanes = list(SMOKE_LANES)
        for lane in lanes:
            started_lane = time.perf_counter()
            try:
                if lane == "judge":
                    ev = _real_judge_lane(adapter, fixture, model,
                                          env_overrides, args.timeout)
                else:
                    ev = _real_agent_lane(lane, adapter, fixture,
                                          model, env_overrides, args.timeout)
            finally:
                set_current_adapter(prev_adapter)
            ev["elapsed_seconds"] = round(time.perf_counter() - started_lane, 3)
            evidence["lanes"].append(ev)
            print(f"[lane] {lane}: "
                  f"{'error: ' + ev['error'] if ev.get('error') else 'done'}",
                  file=sys.stderr, flush=True)

        # claude 基线（同夹具同 provider 链）
        if not args.no_claude_baseline:
            started_lane = time.perf_counter()
            baseline_ev = _real_claude_baseline_lane(fixture, model,
                                                     env_overrides,
                                                     args.timeout)
            baseline_ev["elapsed_seconds"] = round(
                time.perf_counter() - started_lane, 3)
            evidence["lanes"].append(baseline_ev)
            if baseline_ev.get("error"):
                # 失败基线车道（error/超时收割）elapsed_seconds 只是收割前
                # 部分耗时：照常标 available 会以部分耗时算倍率，误导第四节
                # 与第六节翻转决策——与 smoke 侧 compare_baseline 失败车道
                # 置 None 纪律对齐（code-review item 3c05b58cf78a、
                # 7285055c3075）；error 进 reason 使失败信息在报告中可见
                evidence["baseline"] = {
                    "status": "unavailable",
                    "reason": f"claude 基线车道失败：{baseline_ev['error']}"}
            else:
                impl_ev = next(
                    (e for e in evidence["lanes"]
                     if e.get("lane") == "implementer"), None)
                impl_s = impl_ev.get("elapsed_seconds") if impl_ev else None
                evidence["baseline"] = {
                    "status": "available", "source": "同夹具 claude 车道现场采集",
                    "rows": [{"lane": "implementer",
                              "claude_seconds": baseline_ev.get("elapsed_seconds"),
                              "dsh_seconds": impl_s}],
                    }
                # 失败 implementer 车道（error/超时收割）elapsed_seconds 只是
                # 收割前部分耗时：照常算倍率会渲染出暗示 dsh 更快的误导行——
                # 与 smoke 侧 compare_baseline 失败车道及上方 claude 基线失败
                # 分支置 None 纪律同口径；dsh 耗时缺失同样不出倍率（不用 0
                # 折算）（code-review item df2daa95d0a5、3c05b58cf78a、
                # 7285055c3075）
                evidence["baseline"]["rows"][0]["ratio"] = round(
                    impl_s / baseline_ev["elapsed_seconds"], 3) \
                    if impl_s and not (impl_ev or {}).get("error") else None
        else:
            evidence["baseline"] = {
                "status": "unavailable",
                "reason": "--no-claude-baseline 指定：跳过基线车道"}
    except Exception as e:  # noqa: BLE001 — fail-loud 入证据
        evidence["device_error"] = repr(e)
    finally:
        evidence["fixture_cleanup"] = cleanup_fixture(fixture)
        shutil.rmtree(holder, ignore_errors=True)
        evidence["residue_check"] = residue_check(prefix, fixture, holder)

    evidence["evaluation"] = evaluate_evidence(
        [e for e in evidence["lanes"]
         if not e.get("lane").startswith("claude")], real=True)
    if evidence.get("device_error"):
        evidence["evaluation"]["ok"] = False
        evidence["evaluation"]["failures"]["device"] = [evidence["device_error"]]
    cleanup = evidence["fixture_cleanup"]
    if cleanup.get("residue_free") is False:
        evidence["evaluation"]["ok"] = False
        evidence["evaluation"]["failures"]["fixture_cleanup"] = [
            "夹具清理后仍有残留"]
    if evidence["residue_check"].get("residue_free") is False:
        evidence["evaluation"]["ok"] = False
        evidence["evaluation"]["failures"]["residue_check"] = \
            evidence["residue_check"].get("problems") or ["残留核对未过"]
    evidence["meta"]["finished_at"] = utc_iso()

    evidence_dir = Path(args.evidence_dir or DEFAULT_EVIDENCE_DIR)
    # 证据 JSON 与报告 .md 落盘收口（code-review item 81713d377a47，同
    # run_smoke 口径）：磁盘满/权限异常时裸抛 traceback 破坏退出码契约，
    # 统一按装置错误 exit 2 并向 stderr 留痕
    try:
        json_path = write_evidence(evidence, evidence_dir,
                                   f"dsh-acceptance-real-{prefix}")
        report_path = evidence_dir / f"dsh-acceptance-real-{prefix}.md"
        report_path.write_text(render_report_md(evidence), encoding="utf-8")
    except OSError as e:
        print(f"证据/报告写盘失败：{evidence_dir}：{e}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(evidence, ensure_ascii=False, indent=2))
    else:
        _print_summary(evidence, json_path)
        print(f"验收报告：{report_path}")
    return 0 if evidence["evaluation"]["ok"] else 1


def _host_of(url: str) -> str:
    # 剥离 userinfo（user:pass@）：baseurl 内嵌凭据时不得经自检明细 /
    # evidence["meta"] 进入 stdout 与证据文件（code-review item 0451f32db731，
    # 对齐本文件「provider 链凭据值永不打印」的脱敏纪律）
    m = re.match(r"https?://([^/]+)", url or "")
    if m:
        return m.group(1).rsplit("@", 1)[-1]
    # 回退分支（无 scheme/其他协议形态）同样剥离：须先剥 userinfo 再截断——
    # 若先 [:40] 截断，长凭据会把 @ 边界切在截断点之外令 rsplit 落空，
    # user:pass 片段经自检明细/证据 meta 原样外泄（code-review item
    # 03172e12a665，同上方脱敏纪律）
    return (url or "").rsplit("@", 1)[-1][:40]


def _real_agent_lane(lane: str, adapter, fixture: Dict[str, Any],
                     model: str, env_overrides: Dict[str, str],
                     timeout: float) -> Dict[str, Any]:
    """真实 dsh 车道（--go）：与 smoke 同一驱动与证据面，端点换 provider 链。"""
    spec = fixture["impl_spec"] if lane == "implementer" else \
        fixture["verify_spec"]
    run_id = f"{'impl' if lane == 'implementer' else 'verify'}-{spec}-a1"
    result_path = Path(fixture["worktree"]) / ".fenix-run-result.json"
    prompt = lane_prompt(lane, fixture, real=True)
    logger = EvidenceLogger()
    runner = build_runner(Path(fixture["project_root"]), logger, timeout)

    box: Dict[str, Any] = {}

    def _drive() -> None:
        try:
            box["ret"] = runner._run_agent(
                prompt, Path(fixture["worktree"]), run_id,
                model_override=model, env_overrides=dict(env_overrides),
                spec_name=spec, agent_type=lane)
        except Exception as e:  # noqa: BLE001
            box["err"] = e

    from core.agent_runner.harness import set_current_adapter
    prev = set_current_adapter(adapter)
    inflight_seen = False
    sampled: List[str] = []
    started = time.perf_counter()
    try:
        th = threading.Thread(target=_drive, daemon=True)
        th.start()
        # 同 run_agent_lane：观测窗沿用 join 截止时刻，与车道线程同生命周期
        # 截止钟用 monotonic（code-review item 52dead905b99）：同 run_agent_lane
        # 观测窗口径，墙钟回拨不提前耗尽观测窗误判超时
        lane_deadline = time.monotonic() + timeout + 120
        while (time.monotonic() < lane_deadline
               and "ret" not in box and "err" not in box):
            for proc in _snapshot_running_agents(runner):
                if proc.poll() is not None:
                    continue
                cmdline = _proc_cmdline(proc.pid)
                if cmdline and (not sampled or sampled[-1] != cmdline):
                    sampled.append(cmdline)
                if "dsh" in cmdline and "--profile" in cmdline:
                    inflight_seen = True
            # 同 run_agent_lane：在飞观测后保留固定采样间隔，不做热自旋
            time.sleep(0.4 if inflight_seen else 0.2)
        th.join(timeout=max(0.0, lane_deadline - time.monotonic()))
    finally:
        set_current_adapter(prev)
    if th.is_alive() and "ret" not in box and "err" not in box:
        reap_lane_processes(runner)
        box["err"] = RuntimeError(
            f"车道驱动线程 {timeout + 120}s 未归——已收割在飞进程组")
    elapsed = time.perf_counter() - started

    ev: Dict[str, Any] = {"lane": lane, "run_id": run_id, "spec": spec,
                          "elapsed_seconds": round(elapsed, 3),
                          "inflight_observed": inflight_seen,
                          "inflight_cmdline_sample": sampled[:1]}
    if "err" in box:
        ev["error"] = repr(box["err"])
        return ev
    output, turns, session_id, usage, _stall = box.get("ret") or ("", 0, None, {}, {"rounds": 0, "stalls": 0, "max": None})
    ev.update({"output": output[:500], "turns": turns,
               "session_id": session_id,
               "usage_source": usage.get("usage_source"),
               "usage": {k: usage.get(k) for k in
                         ("input_tokens", "output_tokens", "cost_usd")},
               "problems": logger.problems[:5]})
    run_file = Path(fixture["runs_dir"]) / f"{run_id}.jsonl"
    ev["run_jsonl_path"] = str(run_file)
    ev["run_jsonl_exists"] = run_file.is_file()
    ev["run_jsonl_last_type"] = _last_jsonl_type(run_file)
    # 真实车道判定面补采（与 smoke 同判据同形状）：run jsonl 首行/tool 面、
    # 原始事件 dump 旁路（投影器按 run 目录无条件落盘）、verifier 报告落盘
    run_entries, ev["run_jsonl_bad_lines"] = _read_jsonl_entries(run_file)
    first = _first_projection_entry(run_entries)
    ev["run_jsonl_first"] = {"type": first.get("type"),
                             "harness": first.get("harness")} \
        if first else None
    ev["tool_use_names"] = sorted(
        x for x in {
            blk.get("name") for e in run_entries
            if e.get("type") == "assistant"
            for blk in ((e.get("message") or {}).get("content") or [])
            if isinstance(blk, dict) and blk.get("type") == "tool_use"}
        if x is not None)
    dump = Path(fixture["runs_dir"]) / f"{run_id}.dsh-events.jsonl"
    ev["raw_dump_path"] = str(dump)
    ev["raw_dump_exists"] = dump.is_file()
    dump_entries, _ = _read_jsonl_entries(dump)
    ev["raw_dump_first_type"] = dump_entries[0].get("type") \
        if dump_entries else None
    report_path = (Path(fixture["worktree"]) / "spec" / "changes" / spec /
                   "verification-report.md")
    ev["verification_report_written"] = (
        report_path.is_file() if lane == "verifier" else None)
    projs = logger.projections()
    ev["projection"] = projs[-1] if projs else None
    ev["result_file_path"] = str(result_path)
    ev["result_gate"] = result_gate_selfcheck(result_path)
    metrics = [c for c in logger.run_metrics_entries()
               if c.get("run_id") == run_id or c.get("spec") == spec]
    ev["run_metrics"] = metrics[-1] if metrics else None
    return ev


def _real_judge_lane(adapter, fixture: Dict[str, Any], model: str,
                     env_overrides: Dict[str, str],
                     timeout: float) -> Dict[str, Any]:
    """真实监督 judge 车道（--go）：run_one_shot，裁决按 advancing 预期
    （快照描述推进中的 run）。"""
    from core.agent_runner.harness.one_shot import run_one_shot
    from core.agent_runner.harness.protocol import ENV_MODE_CLEAN, SpawnRequest

    inflight: Dict[str, Any] = {"observed": False, "cmdline": ""}

    def _on_spawn(proc) -> None:
        cmdline = _proc_cmdline(proc.pid)
        if "dsh" not in cmdline or "--profile" not in cmdline:
            # exec 竞态复采（与 run_judge_lane 同形）：on_spawn 在 Popen
            # 返回后立即回调，此刻子进程可能尚未 exec，cmdline 仍为父进程
            # 解释器命令行或为空——单次采样落空会把实际成功的 judge 车道
            # 误判成「未观测到在飞 dsh 进程」（fail-loud 假阴性）。短窗内
            # 以 0.1s 间隔重读数次，任一次命中即定观测；进程先行退出时
            # pal 读面 fail-closed 返回空串，循环自然耗尽、不放大失败
            for _ in range(4):
                time.sleep(0.1)
                cmdline = _proc_cmdline(proc.pid)
                if "dsh" in cmdline and "--profile" in cmdline:
                    break
        inflight["cmdline"] = cmdline
        if "dsh" in cmdline and "--profile" in cmdline:
            inflight["observed"] = True

    request = SpawnRequest(
        judge_prompt(), cwd=str(fixture["worktree"]),
        output_format="json", model=model, env_mode=ENV_MODE_CLEAN,
        env_overrides=dict(env_overrides))
    err = None
    result = None
    try:
        result = run_one_shot(adapter, request, timeout=timeout,
                              on_spawn=_on_spawn)
    except Exception as e:  # noqa: BLE001
        err = e
    # 与 agent 车道同形：首条完整 cmdline 的单元素列表（未观测为空列表）
    ev: Dict[str, Any] = {"lane": "judge", "run_id": "judge-one-shot",
                          "inflight_observed": inflight["observed"],
                          "inflight_cmdline_sample": ([inflight["cmdline"]]
                                                      if inflight["cmdline"]
                                                      else [])}
    if err is not None:
        ev["error"] = repr(err)
        return ev
    ev["returncode"] = result.returncode
    ev["timed_out"] = result.timed_out
    ev["final_text"], ev["stream_error"] = _parse_dsh_one_shot_stream(
        result.stdout or "")
    ev["verdict"] = _parse_verdict(ev["final_text"])
    ev["stderr_head"] = (result.stderr or "")[:300]
    return ev


def _real_claude_baseline_lane(fixture: Dict[str, Any], model: str,
                               env_overrides: Dict[str, str],
                               timeout: float) -> Dict[str, Any]:
    """claude 基线车道（--go）：同夹具同 provider 链走 claude 通道。"""
    spec = fixture["impl_spec"]
    run_id = f"impl-{spec}-claude-base"
    result_path = Path(fixture["worktree"]) / ".fenix-run-result-claude.json"
    prompt = (f"实现 {spec}：完成 tasks.md 1.1（在 {fixture['worktree']} 下"
              f"创建 hello-claude.txt 内容 claude-ok），完成后把结果 JSON 写"
              f"入 {result_path}（status=success, spec={spec}, "
              f"completed_tasks=[\"1.1\"]）")
    logger = EvidenceLogger()
    runner = build_runner(Path(fixture["project_root"]), logger, timeout)
    box: Dict[str, Any] = {}

    def _drive() -> None:
        try:
            box["ret"] = runner._run_agent(
                prompt, Path(fixture["worktree"]), run_id,
                model_override=model, env_overrides=dict(env_overrides),
                spec_name=spec, agent_type="implementer")
        except Exception as e:  # noqa: BLE001
            box["err"] = e

    from core.agent_runner.harness import ClaudeAdapter, set_current_adapter
    prev = set_current_adapter(ClaudeAdapter())
    started = time.perf_counter()
    try:
        th = threading.Thread(target=_drive, daemon=True)
        th.start()
        th.join(timeout=timeout + 120)
    finally:
        set_current_adapter(prev)
    if th.is_alive() and "ret" not in box and "err" not in box:
        # 驱动线程超时未归：收割在飞进程组（fail-loud 口径对齐 dsh 车道，
        # 不遗留 daemon 驱动线程与 claude 子进程孤儿）
        reap_lane_processes(runner)
        box["err"] = RuntimeError(
            f"claude 基线车道驱动线程 {timeout + 120}s 未归——已收割在飞进程组")
    ev: Dict[str, Any] = {"lane": "claude-implementer（基线）",
                          "run_id": run_id, "spec": spec,
                          "elapsed_seconds": round(time.perf_counter() - started, 3)}
    if "err" in box:
        ev["error"] = repr(box["err"])
        return ev
    output, turns, session_id, usage, _stall = box.get("ret") or ("", 0, None, {}, {"rounds": 0, "stalls": 0, "max": None})
    ev.update({"turns": turns, "session_id": session_id,
               "usage_source": usage.get("usage_source"),
               "result_gate": result_gate_selfcheck(result_path)})
    return ev


def _last_jsonl_type(run_file: Path) -> Optional[str]:
    if not run_file.is_file():
        return None
    last = None
    # errors="replace"（code-review item 13cefd5210f5，对齐 _read_jsonl_entries
    # 口径）：单个坏字节的 UnicodeDecodeError 不在本函数逐行 JSONDecodeError
    # 捕获面内，会把整轮 --go 验收翻转成 device_error；坏字节替换后由坏行
    # 跳过兜住，不影响车道判定值
    for line in run_file.read_text(
            encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            last = payload.get("type")
    return last


# ══════════════════════════════════════════════════════════════════════
# CLI
# ══════════════════════════════════════════════════════════════════════

def _positive_float(raw: str) -> float:
    # --timeout 取值校验（code-review item dbee0430b819）：0/负值会流入
    # lane_deadline（timeout+60/120）与 run_timeout_seconds——观测窗退化、
    # runner 收到负超时，车道以难解读的失败证据收场。按用法错误拒绝
    # （argparse error 退出码 2，与模块头「2=用法/装置错误」口径一致）。
    try:
        value = float(raw)
    except ValueError:
        raise argparse.ArgumentTypeError(f"无效数值：{raw!r}") from None
    if value <= 0:
        raise argparse.ArgumentTypeError(f"须为正数（秒），得到 {raw!r}")
    # 分数秒截断守卫（code-review item 4b58007075b0）：build_runner 以
    # int(lane_timeout) 装配 run_timeout_seconds，0<x<1 截断后为 0——恰是
    # 本守卫要阻止的退化值。显式按用法错误拒绝，不静默抬升掩盖用户误传。
    if int(value) < 1:
        raise argparse.ArgumentTypeError(
            f"须为不小于 1 秒的数值（秒），得到 {raw!r}")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dsh_acceptance",
        description="dsh 通道一键验收：fixture / smoke / accept 三模式")
    sub = parser.add_subparsers(dest="mode", required=True)

    p_fx = sub.add_parser("fixture", help="生成玩具项目夹具并打印 manifest")
    p_fx.add_argument("--parent", default=None,
                      help="夹具父目录（缺省系统临时目录）")
    p_fx.add_argument("--keep", action="store_true", help="保留夹具不清理")
    p_fx.add_argument("--json", action="store_true", help="机器可读输出")

    p_sm = sub.add_parser("smoke", help="假端点全链冒烟（无凭据可重复）")
    p_sm.add_argument("--lanes", default=",".join(SMOKE_LANES),
                      help=f"车道清单（逗号分隔，合法值 {list(SMOKE_LANES)}）")
    p_sm.add_argument("--profile", default="fenix", help="dsh profile 名")
    p_sm.add_argument("--timeout", type=_positive_float,
                      default=DEFAULT_LANE_TIMEOUT,
                      help="单车道超时秒数")
    p_sm.add_argument("--evidence-dir", default=str(DEFAULT_EVIDENCE_DIR))
    p_sm.add_argument("--baseline-json", default=None,
                      help="claude 通道基线文件（耗时对比）")
    p_sm.add_argument("--keep", action="store_true",
                      help="调试：保留夹具目录（正常情况 finally 清理）")
    p_sm.add_argument("--json", action="store_true", help="机器可读输出")

    p_ac = sub.add_parser("accept", help="真实全链验收（自检/dry-run；--go 人工触发）")
    p_ac.add_argument("--go", action="store_true",
                      help="真实执行（人工触发；缺省只自检+输出 dry-run 计划）")
    p_ac.add_argument("--project-root", default=None,
                      help="项目根（provider 链配置来源；缺省仓库根）")
    p_ac.add_argument("--profile", default="fenix", help="dsh profile 名")
    p_ac.add_argument("--model", default=None,
                      help="真实验收模型名（缺省取 provider 配置）")
    p_ac.add_argument("--provider", default=None,
                      help="provider 链按 name 选择（缺省取首个合格项；"
                           "自检会列出全部候选名）")
    p_ac.add_argument("--timeout", type=_positive_float, default=900.0,
                      help="单车道超时秒数（真实模式放宽）")
    p_ac.add_argument("--evidence-dir", default=str(DEFAULT_EVIDENCE_DIR))
    p_ac.add_argument("--no-claude-baseline", action="store_true",
                      help="跳过 claude 基线车道（报告第四节标记 unavailable）")
    p_ac.add_argument("--json", action="store_true", help="机器可读输出")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.mode == "fixture":
        # expanduser（code-review item cb5b661b9cb2）：引号包裹传入的 ~ 开头路径
        # 按字面解析会在 cwd 下创建字面 "~" 目录，口径对齐仓库其他 CLI
        try:
            # 路径解析收口进 try（与 fenix_detect_artifacts.py 等仓库 CLI 惯例对齐）：
            # expanduser 解析不出家目录抛 RuntimeError、含空字节路径在构造阶段抛
            # ValueError，裸抛会以 traceback 收场而非可读错误退出
            parent = (Path(args.parent).expanduser().resolve() if args.parent
                      else Path(tempfile.mkdtemp(prefix=f"{FIXTURE_STEM}-")))
        except (ValueError, OSError, RuntimeError) as e:
            print(f"错误: fixture parent 路径无法解析: {e}", file=sys.stderr)
            return 2
        # parent 须已存在（code-review item b59b3fd7ce56）：build_fixture 的
        # mkdir(parents=True) 会在多级不存在路径下连带创建全部祖先，cleanup
        # 只 rmdir 最深一层、中间空目录残留违背零残留目标——不存在直接按
        # 用法错误退出（模块头口径 2=用法/装置错误）。
        if args.parent is not None and not parent.is_dir():
            print(f"错误: --parent 指向的目录不存在: {parent}",
                  file=sys.stderr)
            return 2
        prefix = unique_prefix()
        # 装置创建收口进 try（code-review item 032980ea998e，同 run_smoke 口径）：
        # parent 子目录创建遇权限不足/只读文件系统等 OSError 时裸抛以
        # traceback + 退出码 1 收场，违背模块头「2=用法/装置错误」退出码契约
        try:
            manifest = build_fixture(parent, prefix)
        except (ValueError, OSError) as e:
            print(f"夹具装置创建失败：{e}", file=sys.stderr)
            # mkdtemp 成功但 build_fixture 中途失败：脚本自建父目录已落盘而
            # cleanup_fixture 尚未接管——按模块头零残留契约就地回收（同
            # run_smoke / execute_real_acceptance 口径）；用户 --parent 显式
            # 传入的目录不代删（同 manifest["parent_created_by_script"] 记账）
            if args.parent is None:
                shutil.rmtree(parent, ignore_errors=True)
            return 2
        # parent 来源记账：脚本 mkdtemp 自建的随清理 rmdir；用户 --parent
        # 显式传入的目录不代删（cleanup_fixture 凭此键区分）
        manifest["parent_created_by_script"] = args.parent is None
        if not args.keep:
            receipt = cleanup_fixture(manifest)
            manifest["cleanup"] = receipt
        else:
            manifest["kept"] = True
        print(json.dumps(manifest, ensure_ascii=False, indent=2))
        return 0
    if args.mode == "smoke":
        return run_smoke(args)
    if args.mode == "accept":
        return run_accept(args)
    return 2


if __name__ == "__main__":
    sys.exit(main())
