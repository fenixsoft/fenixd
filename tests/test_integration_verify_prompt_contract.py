"""tests/test_integration_verify_prompt_contract.py — 轮次提示词契约测试。

背景（round 28 / round 34 实证，2026-12-11）：冒烟轮 agent 阶段 25–40 分钟里
真正的验证内容不到 1 分钟，时间耗在每轮重新发明投递通道（自建 HTTP 服务、
公网下载 Python）、对付「可见 PowerShell 窗口」指令（SSH 里 Start-Process 起的
进程在 Session 0 桌面不可见且会话结束即被杀；`-Wait` 等满超时；后台轮询死等）
与反复踩同几个 CLI 坑上。提示词是车道的唯一注入面：这里把「走哪个命令、禁止
什么、为什么」固化成契约文本断言（形态参照 tests/test_code_fix_contract_wave_gate.py
对 agents/code-fix.md 的文本断言）。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import integration_verify as iv

ENDPOINT = "iv-demo-spec-1"
ROOT = Path("/tmp/iv-prompt-contract-root")


def _prompt() -> str:
    record = {
        "spec": "demo-spec", "round": 1,
        "scenarios": [{"id": "1", "name": "交付物冒烟: agents/x.md"},
                      {"id": "2", "name": "交付物冒烟: tests/test_x.py"}],
    }
    return iv.build_round_prompt(record, ROOT, ENDPOINT)


class TestWorkstationGuidanceRoutes:
    """投递、运行时、可见执行各走一条产品化命令，端点名已代入。"""

    def test_file_delivery_goes_through_push(self):
        assert f"playgroup push {ENDPOINT} --local <宿主文件> --remote C:/<路径>" in _prompt()

    def test_repo_content_is_archived_then_pushed(self):
        p = _prompt()
        assert "git archive" in p and "tar -xf" in p

    def test_python_runtime_goes_through_kit(self):
        p = _prompt()
        assert f"playgroup kit install {ENDPOINT}" in p
        assert "C:/playgroup/py/python.exe" in p

    def test_desktop_visible_steps_go_through_run_visible(self):
        assert f"playgroup run-visible {ENDPOINT} --script <宿主 .ps1>" in _prompt()

    def test_skill_is_loaded_before_operating(self):
        assert "先加载 fenix-playgroup skill" in _prompt()

    def test_missing_command_falls_back_to_sync_exec(self):
        assert "退回 exec 同步执行并如实留痕" in _prompt()


class TestRemovedTraps:
    """旧提示词里的陷阱配方必须消失，禁止条款必须写明原因。"""

    def test_start_process_window_recipe_is_gone(self):
        p = _prompt()
        assert "Start-Process powershell -ArgumentList" not in p
        assert "优先以**可见 PowerShell 窗口**执行" not in p

    def test_start_process_ban_states_session_zero_reason(self):
        assert "SSH 里起的进程在 Session 0" in _prompt()

    def test_self_built_delivery_and_public_download_are_forbidden(self):
        p = _prompt()
        assert "自建 HTTP 服务投递文件" in p
        assert "从公网下载运行时" in p

    def test_wait_and_unbounded_polling_are_forbidden(self):
        assert "`-Wait`、后台轮询或无上限等待" in _prompt()

    def test_forbidden_items_are_must_not(self):
        assert "MUST NOT" in _prompt()


class TestDisciplinePreserved:
    """未被本次修订触及的既有纪律原文保持。"""

    def test_text_only_and_visual_release(self):
        p = _prompt()
        assert "drive 默认 --text-only" in p
        assert "--allow-visual" in p

    def test_timeout_position_is_stated(self):
        assert "`--timeout N` 必须放在端点名之前" in _prompt()

    def test_healthy_endpoint_only(self):
        assert "只对 health:healthy 的端点执行操作" in _prompt()


class TestVerdictContract:
    """判词回写契约保持，并要求时间戳取实际时钟。"""

    def test_progress_and_result_paths(self):
        p = _prompt()
        assert str(ROOT / ".fenix" / "iv" / "demo-spec" / "round-1.progress.jsonl") in p
        assert str(ROOT / ".fenix" / "iv" / "demo-spec" / "round-1.result.json") in p

    def test_retry_limit_rendered(self):
        assert f"重试至多 {iv.SCENARIO_RETRY_LIMIT} 次" in _prompt()

    def test_scenarios_listed(self):
        p = _prompt()
        assert "- 交付物冒烟: agents/x.md" in p
        assert "- 交付物冒烟: tests/test_x.py" in p

    def test_ts_must_come_from_real_clock(self):
        assert "`ts` 取实际时钟（`date -u +%Y-%m-%dT%H:%M:%SZ`）" in _prompt()
