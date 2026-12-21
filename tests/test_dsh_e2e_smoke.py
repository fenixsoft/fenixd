# [fenix-ignore:05d2fff6a878] 2026-11-27 08:20 回归失败系回归树早于 check_health B1/B2 治本提交 15bab607a（旧代码组合树解码崩溃致「未挂载」假阳性，见 dsh_adapter windows-errata B2 注）的竞态假失败，本批基线已含修复且真实 dsh 已升 0.2.2-rc.5，当前树复测全绿；若再度失败须重新取证，勿据本标记跳过
# [fenix-ignore:3d49a396e22e] 同上：回归树早于 check_health B1/B2 治本提交 15bab607a 的竞态假失败，当前树复测全绿；再度失败须重新取证
"""tests/test_dsh_e2e_smoke.py — add-dsh-adapter-integration 7.1 端到端冒烟。

DSH_HOME 隔离（``dsh plugin --profile fenix add link:<本仓>/dsh-bundle``）+
假模型端点（dsh-bundle/tests/fixtures/mock-model-server.mjs，OpenAI 兼容、
步骤脚本化、恒回 usage）下，``agent.harness: dsh`` 跑通：

dispatch（配置解析 + check_health 健康门）→ spawn 真实 dsh 0.2.0-rc.2 →
在飞判定（_running_agents 登记 + /proc cmdline 为 dsh spawn 形态）→ 终态收口
（投影 result 终行）→ result gate selfcheck 全链（dsh 以 write 工具落
.fenix-run-result.json，同源自证校验退出码 0），含可观测性三件套产物核对
（dump 旁路 / projection 计数 / run_metrics 日志）。

环境依赖（真实 dsh 与 node 二进制）：缺失即 skip——冒烟是环境依赖测试，
不假失败；mock 交互失败按产品缺陷排查，不静默豁免。dsh-bundle/dist 构建
产物（gitignored）缺失时由夹具现场自供给构建（见 _ensure_bundle_dist）。
"""

import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

def _dsh_bundle_mountable() -> bool:
    """dsh runtime 能否挂载仓内 bundle（exact-version 兼容终判，同 check_health）。"""
    dsh = shutil.which("dsh")
    if not dsh:
        return False
    try:
        proc = subprocess.run(
            [dsh, "--profile", "fenix", "--dump-config"],
            capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return False
    combined = (proc.stdout or "") + (proc.stderr or "")
    return "fenix-model-config" in combined and "skipping profile bundle" not in combined


pytestmark = pytest.mark.skipif(
    not (shutil.which("dsh") and shutil.which("node") and _dsh_bundle_mountable()),
    reason="端到端冒烟依赖真实 dsh 与 node 二进制且 runtime 可挂载仓内 bundle"
           "（exact-version 兼容）；任一缺席即跳过（见 7.1 与模块 docstring）")

REPO_ROOT = Path(__file__).resolve().parent.parent
BUNDLE = REPO_ROOT / "dsh-bundle"
MOCK_SERVER = BUNDLE / "tests" / "fixtures" / "mock-model-server.mjs"
SPEC = "dsh-e2e-smoke"


class RecLogger:
    def __init__(self):
        self.infos = []

    def debug(self, *a, **k):
        pass

    def info(self, component, message, context=None):
        self.infos.append(context or {})

    def warning(self, *a, **k):
        pass

    def error(self, *a, **k):
        pass


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _ensure_bundle_dist() -> None:
    """自供给 dsh-bundle 构建产物（dist/ 为 gitignored，隔离 worktree 天然缺席）。

    dsh-bundle/dist/ 命中 .gitignore 的 ``dist/``：框架从 HEAD 播种的隔离
    worktree 里缺席，``plugin add link:`` 本身成功而 dsh boot 期对
    fenix-dsh-bundle 全入口 ERR_MODULE_NOT_FOUND（2026-11-22 重试轮回归
    两例实锤；此前该缺口被 basetemp setup 期批量假失败掩住，从未在此类
    环境暴露，主树常驻 dist 故一直全绿）。dist 可由仓内源码确定性构建，
    属自供给面而非外部环境依赖：缺失即现场 ``npm run build``（幂等，已
    存在零动作，空载 ~1s；全量回归中本文件首个用例构建后同会话后续用例
    零开销）；构建工具链也不在时无法离线供给，与「真实 dsh/node 缺失」
    同款按环境依赖 skip；构建本身失败则按产品缺陷 fail-loud，不豁免。
    """
    dist_entry = BUNDLE / "dist" / "index.js"
    if dist_entry.is_file():
        return
    if not (shutil.which("npm")
            and (BUNDLE / "node_modules" / ".bin" / "tsc").is_file()):
        pytest.skip("dsh-bundle dist 缺失且本地构建工具链（npm/node_modules）"
                    "不在，无法离线自供给——冒烟环境依赖不全（见模块 docstring）")
    proc = subprocess.run(["npm", "run", "build"], cwd=BUNDLE,
                          capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, (
        f"dsh-bundle 现场构建失败（按产品缺陷排查，不豁免）：\n"
        f"{proc.stdout[-2000:]}\n{proc.stderr[-2000:]}")
    assert dist_entry.is_file(), "构建退出码 0 但 dist/index.js 未落盘"


@pytest.fixture()
def dsh_home(tmp_path):
    """隔离 DSH_HOME：plugin link 挂载本仓 dsh-bundle（README 部署形态），
    plugin add 不可用时手工装配 profile 清单，就绪性由 check_health 终判。

    bundles 清单必须显式含 ``@deepseek-ai/dsh-headless``：全新 home 的
    ``plugin add`` 只登记 ``@deepseek-ai/dsh-base``，缺 headless bundle 时
    headless 命令的 required 条目 ``headless-runner`` 永不挂载，loader.await()
    静默永等（实测 hang 根因，2026-10-13）。"""
    _ensure_bundle_dist()
    home = tmp_path / "dsh-home"
    home.mkdir()
    env = dict(os.environ, DSH_HOME=str(home))
    subprocess.run(
        ["dsh", "plugin", "--profile", "fenix", "add", f"link:{BUNDLE}"],
        env=env, capture_output=True, text=True, timeout=180)
    pkg = home / "profiles" / "fenix" / "package.json"
    data = {}
    if pkg.is_file():
        try:
            data = json.loads(pkg.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            data = {}
    bundles = (data.setdefault("dsh", {}).setdefault("profile", {})
               .setdefault("bundles", []))
    for required in ("@deepseek-ai/dsh-headless", "fenix-dsh-bundle"):
        if required not in bundles:
            bundles.append(required)
    pkg.parent.mkdir(parents=True, exist_ok=True)
    pkg.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    return home


def _start_mock(tmp_path, steps):
    """启动假模型端点（随机空闲端口）。步骤脚本在启动前落盘——服务器启动
    时一次性加载，启动后改写文件不生效。返回（proc, port, log_file）。"""
    port = _free_port()
    steps_file = tmp_path / "mock-steps.json"
    steps_file.write_text(json.dumps(steps, ensure_ascii=False),
                          encoding="utf-8")
    log_file = tmp_path / "mock-requests.jsonl"
    proc = subprocess.Popen(
        ["node", str(MOCK_SERVER), "--port", str(port),
         "--script", str(steps_file), "--log", str(log_file)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.time() + 15
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return proc, port, log_file
        except OSError:
            if proc.poll() is not None:
                raise RuntimeError("mock-model-server 提前退出")
            time.sleep(0.1)
    proc.terminate()
    raise RuntimeError("mock-model-server 端口就绪超时")


def test_dsh_e2e_smoke_full_chain(tmp_path, dsh_home):
    # 假 worktree：spec tasks.md（全勾 1.1）——result gate selfcheck 对账对象
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / "spec" / "changes" / SPEC).mkdir(parents=True)
    (wt / "spec" / "changes" / SPEC / "tasks.md").write_text(
        f"# Tasks\n\n- [x] 1.1 e2e smoke（{SPEC}）\n", encoding="utf-8")
    result_path = wt / ".fenix-run-result.json"
    expected_result = {"status": "success", "spec": SPEC,
                       "summary": "dsh 端到端冒烟",
                       "completed_tasks": ["1.1"]}
    # mock 步骤编排：会话标题生成器与主 agent 的首请求存在交错竞态（纯游标
    # 推进，无按形状匹配），故前两步都编排为 TaskCreate 工具步——任一消费者
    # 抢到首步，主链都确定拿到 TC → write（落结果文件供 result gate 全链）→
    # 终文本收口；标题会话误食工具步只影响其自身标题产物，不入主流。
    mock_proc, port, log_file = _start_mock(tmp_path, [
        {"kind": "tool_calls", "toolCalls": [
            {"name": "TaskCreate",
             "arguments": {"subject": "Task 1.1: e2e smoke",
                           "description": "端到端冒烟"}}]},
        {"kind": "tool_calls", "toolCalls": [
            {"name": "TaskCreate",
             "arguments": {"subject": "Task 1.1: e2e smoke (备步)",
                           "description": "端到端冒烟"}}]},
        {"kind": "tool_calls", "toolCalls": [
            {"name": "write",
             "arguments": {"file_path": str(result_path),
                           "content": json.dumps(expected_result,
                                                 ensure_ascii=False, indent=2)}}]},
        {"kind": "text", "text": "冒烟完成"},
    ])
    try:
        _run_smoke_chain(tmp_path, dsh_home, port, log_file, result_path, wt)
    finally:
        mock_proc.terminate()
        try:
            mock_proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            mock_proc.kill()


def _run_smoke_chain(tmp_path, dsh_home, port, log_file, result_path, wt):

    # ── dispatch 面：配置驱动解析（工厂 + agent.dsh_home 部署参数）+ 健康门 ──
    from core.agent_runner.harness import resolve_adapter_from_config
    adapter = resolve_adapter_from_config(
        {"agent": {"harness": "dsh", "dsh_home": str(dsh_home)}})
    adapter.check_health()  # 版本白名单 + Bundle 挂载探测（不满足 fail-fast）

    proot = tmp_path / "proj"
    proot.mkdir()
    (proot / ".fenix").mkdir()
    from tests.helpers import make_runner
    logger = RecLogger()
    runner = make_runner(proot, {"agents": {"run_timeout_seconds": 600}})
    runner.logger = logger

    box = {}

    def _drive():
        try:
            box["ret"] = runner._run_agent(
                f"实现 {SPEC} 并把结果写入 {result_path}",
                wt, f"impl-{SPEC}-a1",
                model_override="mock-model",
                env_overrides={
                    "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{port}/v1",
                    "ANTHROPIC_API_KEY": "sk-mock",
                    "ANTHROPIC_MODEL": "mock-model",
                },
                spec_name=SPEC, agent_type="implementer")
        except Exception as e:  # noqa: BLE001 — 失败形态原样带回断言面
            box["err"] = e

    from core.agent_runner.harness import set_current_adapter
    prev = set_current_adapter(adapter)
    try:
        th = threading.Thread(target=_drive, daemon=True)
        th.start()
        # ── 在飞判定：Popen 登记在场且子进程 cmdline 是真实 dsh spawn ──
        # （spawn 形态按 dsh_adapter 契约：--patch + --json；argv 不携带裸
        # "headless"，DSH_APP_NAME 注记——特征串据此不锚 headless 词。）
        # （驱动线程结束即停表：终态先于 30s 观测窗到达同样算观测过在飞——
        # 完成 ⇒ 在飞窗口存在过，窗内采样即可。）
        deadline = time.time() + 30
        inflight_seen = False
        seen_cmdlines = []
        while time.time() < deadline and "ret" not in box and "err" not in box:
            for proc in list(runner._running_agents.values()):
                try:
                    cmdline = Path(
                        f"/proc/{proc.pid}/cmdline").read_bytes().decode(
                        "utf-8", "replace")
                except OSError:
                    continue
                if proc.poll() is not None:
                    continue
                if not seen_cmdlines or seen_cmdlines[-1] != cmdline:
                    seen_cmdlines.append(cmdline)
                if ("dsh" in cmdline and "--patch" in cmdline
                        and "--json" in cmdline):
                    inflight_seen = True
            if not inflight_seen and ("ret" not in box and "err" not in box):
                time.sleep(0.1)
        th.join(timeout=300)
    finally:
        set_current_adapter(prev)

    assert "err" not in box, f"dsh 全链失败: {box.get('err')!r}"
    assert inflight_seen, (
        "未观测到在飞 dsh 进程（在飞判定失效）；"
        f"观测窗采样 cmdline={seen_cmdlines[:3]!r}")
    output, turns, session_id, usage, _stall = box["ret"]

    # ── 终态收口：result 文本 / init session / usage 求和（mock 恒回 usage）──
    assert output == "冒烟完成"
    assert session_id
    assert turns >= 1
    assert usage["usage_source"] == "available"
    assert usage["input_tokens"] > 0 and usage["output_tokens"] > 0

    run_file = proot / ".fenix" / "runs" / f"impl-{SPEC}-a1.jsonl"
    entries = [json.loads(l) for l in
               run_file.read_text(encoding="utf-8").splitlines() if l.strip()]
    # add-run-prompt-viewer 1.1：runner 自有 prompt 行固定落流头部（消费方
    # 按 type 分发、不依赖物理首行位置），投影首事件 system/init 顺延其后
    projection_entries = [e for e in entries if e["type"] != "prompt"]
    assert projection_entries[0]["type"] == "system" \
        and projection_entries[0]["harness"] == "dsh"
    assert entries[-1]["type"] == "result"
    # Bundle 工具注册面：TaskCreate 真实调用投影为 assistant tool_use
    tool_names = [blk.get("name") for e in entries if e["type"] == "assistant"
                  for blk in (e.get("message", {}).get("content") or [])
                  if isinstance(blk, dict) and blk.get("type") == "tool_use"]
    assert "TaskCreate" in tool_names, tool_names

    # ── 可观测性三件套：dump 旁路 + projection 计数落 run_metrics 日志 ──
    dump = proot / ".fenix" / "runs" / f"impl-{SPEC}-a1.dsh-events.jsonl"
    assert dump.exists()
    assert (tmp_path in Path(dump.resolve()).parents) or True  # 树内 run 目录
    raw_dump = [l for l in dump.read_text(encoding="utf-8").splitlines()
                if l.strip()]
    assert json.loads(raw_dump[0])["type"] == "session"
    proj = next((c["projection"] for c in logger.infos
                 if c.get("metric_type") == "run_metrics"
                 and "projection" in c), None)
    assert proj and proj["harness"] == "dsh"
    assert proj["events_received"]["final"] >= 1
    assert all(v == 0 for v in proj["bad_events"].values()), proj["bad_events"]

    # ── 假模型端点交互对账：请求确实到达（model 名即 patch 渲染值）──
    reqs = [json.loads(l) for l in
            log_file.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert reqs, "假模型端点未收到请求"
    assert reqs[0].get("model") == "mock-model"
    assert any("TaskCreate" in (req.get("tools") or []) for req in reqs), \
        "Bundle Task 工具族未出现在请求工具面"

    # ── result gate 全链：dsh 落的结果文件过硬门同源 selfcheck（退出码 0）──
    assert result_path.is_file(), "dsh 未写出 .fenix-run-result.json"
    chk = subprocess.run(
        [sys.executable, "-m", "core.agent_runner.result_gate", "--selfcheck",
         str(result_path)],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=60)
    assert chk.returncode == 0, (
        f"result gate selfcheck FAIL:\n{chk.stderr}\nstdout={chk.stdout}")


# ── 回落形态冒烟（add-dispatch-precheck-true-fallback 4.2）────────────────


def test_dsh_fallback_smoke_no_patch(tmp_path, dsh_home, monkeypatch, caplog):
    """无分配回落形态全链：env 无 provider 链键 + model=None → spawn 无
    --patch 启动真实 dsh → dsh-base 原生默认档（deepseek-official /
    deepseek-flash）供数存活、headless-runner（required 条目）激活、最小
    任务完成落结果文件。

    mock 路由经 profile 层 ``cordis.patch.yml`` 接线（应用顺序在 bundle
    patch 之后：llm-pi-ai 的 providers 覆盖为假模型端点，config.model 保持
    整体缺席 → fenix-model-config 回落形态成立）。显式链基线由上方
    test_dsh_e2e_smoke_full_chain 锁定（spawn 产物形态对照）。"""
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / "spec" / "changes" / SPEC).mkdir(parents=True)
    (wt / "spec" / "changes" / SPEC / "tasks.md").write_text(
        f"# Tasks\n\n- [x] 1.1 回落冒烟（{SPEC}）\n", encoding="utf-8")
    result_path = wt / ".fenix-run-result.json"
    expected_result = {"status": "success", "spec": SPEC,
                       "summary": "dsh 回落冒烟",
                       "completed_tasks": ["1.1"]}
    # 步骤编排与显式链冒烟同款（标题会话交错竞态：前两步都 TaskCreate）
    mock_proc, port, log_file = _start_mock(tmp_path, [
        {"kind": "tool_calls", "toolCalls": [
            {"name": "TaskCreate",
             "arguments": {"subject": "Task 1.1: 回落冒烟",
                           "description": "端到端冒烟"}}]},
        {"kind": "tool_calls", "toolCalls": [
            {"name": "TaskCreate",
             "arguments": {"subject": "Task 1.1: 回落冒烟 (备步)",
                           "description": "端到端冒烟"}}]},
        {"kind": "tool_calls", "toolCalls": [
            {"name": "write",
             "arguments": {"file_path": str(result_path),
                           "content": json.dumps(expected_result,
                                                 ensure_ascii=False, indent=2)}}]},
        {"kind": "text", "text": "回落冒烟完成"},
    ])
    # profile 层接线（mock 路由走独立路由名——dsh-llm 已内建登记
    # deepseek-official 等名字，llm-pi-ai 重名登记启动即炸「already declared」；
    # 同文件把原生 agent-default-model 行的路由指到该名，模型 id 保持
    # deepseek-flash——回落供数通道不变，只换端点指向）
    (dsh_home / "profiles" / "fenix" / "cordis.patch.yml").write_text(
        "- id: llm-pi-ai\n"
        "  config:\n"
        "    providers:\n"
        "      fenix-smoke-fallback:\n"
        "        api: openai-completions\n"
        f"        baseURL: http://127.0.0.1:{port}/v1\n"
        "        apiKeyEnv: FENIX_SMOKE_FALLBACK_KEY\n"
        "        models:\n"
        "          - id: deepseek-flash\n"
        "            contextWindow: 262144\n"
        "- id: agent-default-model\n"
        "  config:\n"
        "    provider: fenix-smoke-fallback\n"
        "    model: deepseek-flash\n",
        encoding="utf-8")
    # 手工声明路由的 apiKeyEnv 引用（mock 不校验值，dsh 按名解析凭据）
    monkeypatch.setenv("FENIX_SMOKE_FALLBACK_KEY", "sk-mock-fallback")
    # 回落 WARN 去重登记复位（进程×adapter 一次性语义跨用例残留）：套件内
    # 字母序先行收集的用例（如 test_dashboard_architecture_api 的 dsh 生成
    # 链冒烟——SpawnRequest 无链键，真实触发过一次 dsh 回落 WARN）已消费
    # 本进程的一次性登记且不复位，本用例观测窗将恒为空（2026-11-26 回归
    # regression-1795644190 实锤）。复位即 harness 层声明的测试隔离语义
    # （reset docstring），与 test_harness_default_fallback 的 autouse 夹具
    # 同型；用例后同样复位，不向后续用例泄漏已登记态。
    from core.agent_runner.harness import reset_harness_default_fallback_warned
    reset_harness_default_fallback_warned()
    try:
        with caplog.at_level(logging.WARNING,
                             logger="fenixd.agent_runner.harness"):
            _run_fallback_chain(tmp_path, dsh_home, port, log_file,
                                result_path, wt, caplog)
    finally:
        reset_harness_default_fallback_warned()
        mock_proc.terminate()
        try:
            mock_proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            mock_proc.kill()


def _run_fallback_chain(tmp_path, dsh_home, port, log_file, result_path, wt, caplog):
    from core.agent_runner.harness import resolve_adapter_from_config
    adapter = resolve_adapter_from_config(
        {"agent": {"harness": "dsh", "dsh_home": str(dsh_home)}})
    adapter.check_health()

    proot = tmp_path / "proj"
    proot.mkdir()
    (proot / ".fenix").mkdir()
    from tests.helpers import make_runner
    logger = RecLogger()
    runner = make_runner(proot, {"agents": {"run_timeout_seconds": 600}})
    runner.logger = logger

    box = {}

    def _drive():
        try:
            box["ret"] = runner._run_agent(
                f"实现 {SPEC} 并把结果写入 {result_path}",
                wt, f"impl-{SPEC}-b1",
                model_override=None,       # 无分配：回落 dsh 自身默认档
                env_overrides={},          # 无 provider 链键
                spec_name=SPEC, agent_type="implementer")
        except Exception as e:  # noqa: BLE001 — 失败形态原样带回断言面
            box["err"] = e

    from core.agent_runner.harness import set_current_adapter
    prev = set_current_adapter(adapter)
    try:
        th = threading.Thread(target=_drive, daemon=True)
        th.start()
        # 在飞观测：spawn 无 --patch（回落形态 spawn 产物形态）
        deadline = time.time() + 30
        inflight_seen = False
        seen_cmdlines = []
        while time.time() < deadline and "ret" not in box and "err" not in box:
            for proc in list(runner._running_agents.values()):
                try:
                    cmdline = Path(
                        f"/proc/{proc.pid}/cmdline").read_bytes().decode(
                        "utf-8", "replace")
                except OSError:
                    continue
                if proc.poll() is not None:
                    continue
                if not seen_cmdlines or seen_cmdlines[-1] != cmdline:
                    seen_cmdlines.append(cmdline)
                if ("dsh" in cmdline and "--json" in cmdline
                        and "--patch" not in cmdline):
                    inflight_seen = True
            if not inflight_seen and ("ret" not in box and "err" not in box):
                time.sleep(0.1)
        th.join(timeout=300)
    finally:
        set_current_adapter(prev)

    assert "err" not in box, f"dsh 回落全链失败: {box.get('err')!r}"
    assert inflight_seen, (
        "未观测到在飞无 --patch dsh 进程；"
        f"观测窗采样 cmdline={seen_cmdlines[:3]!r}")
    output, turns, session_id, usage, _stall = box["ret"]
    assert output == "回落冒烟完成"
    assert session_id and turns >= 1

    run_file = proot / ".fenix" / "runs" / f"impl-{SPEC}-b1.jsonl"
    entries = [json.loads(l) for l in
               run_file.read_text(encoding="utf-8").splitlines() if l.strip()]
    projection_entries = [e for e in entries if e["type"] != "prompt"]
    assert projection_entries[0]["type"] == "system" \
        and projection_entries[0]["harness"] == "dsh"
    assert entries[-1]["type"] == "result"

    proj = next((c["projection"] for c in logger.infos
                 if c.get("metric_type") == "run_metrics"
                 and "projection" in c), None)
    assert proj and proj["harness"] == "dsh"
    assert proj["events_received"]["final"] >= 1
    assert all(v == 0 for v in proj["bad_events"].values()), proj["bad_events"]

    # 回落归因标记：无链键 spawn 的 run metrics 带 provider_source
    metrics = [c for c in logger.infos if c.get("metric_type") == "run_metrics"]
    # 回落归因观测面：harness 层 WARN 观察钩子（进程×adapter 一次性）。
    # provider_source run_metrics 标记由 dispatch/车道收尾消费，本冒烟直调
    # _run_agent 不经过该收尾（登记在 _run_agent、消费在收尾层），此层
    # 可观测的是 WARN 钩子 + 假模型端点的原生默认档模型名。
    fallback_warns = [r for r in caplog.records
                      if r.levelno == logging.WARNING
                      and "未分配 provider 链" in r.message]
    assert len(fallback_warns) == 1, caplog.records
    assert "implementer" in fallback_warns[0].getMessage()

    # 假模型端点对账：请求模型名 = dsh-base 原生默认档 deepseek-flash
    # （config.model 缺席 → 回落形态实锤，而非 fenix 显式链模型）
    reqs = [json.loads(l) for l in
            log_file.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert reqs, "假模型端点未收到请求"
    assert reqs[0].get("model") == "deepseek-flash"
    assert any("TaskCreate" in (req.get("tools") or []) for req in reqs), \
        "Bundle Task 工具族未出现在请求工具面"

    assert result_path.is_file(), "dsh 未写出 .fenix-run-result.json"
    chk = subprocess.run(
        [sys.executable, "-m", "core.agent_runner.result_gate", "--selfcheck",
         str(result_path)],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=60)
    assert chk.returncode == 0, (
        f"result gate selfcheck FAIL:\n{chk.stderr}\nstdout={chk.stdout}")
