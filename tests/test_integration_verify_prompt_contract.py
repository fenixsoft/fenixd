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

    def test_repo_content_is_archived_then_pushed_and_extracted_visibly(self):
        """round 37 实证：轮次前 65% 的时间 VNC 上什么都没有——解压这类工位侧实质步骤
        也要进可见窗口，而不是留在 exec 后台。"""
        p = _prompt()
        assert "git archive" in p
        assert "工位侧的解压写进脚本经 run-visible 执行" in p

    def test_python_runtime_goes_through_kit(self):
        p = _prompt()
        assert f"playgroup kit install {ENDPOINT} --visible" in p
        assert "安装过程显示在桌面可见窗口里" in p
        assert "C:/playgroup/py/python.exe" in p

    def test_desktop_visible_steps_go_through_run_visible_and_stay(self):
        """`--keep`：工位用后即毁，窗口留到轮次结束，观察者看得到每一步的输出。"""
        p = _prompt()
        assert f"playgroup run-visible {ENDPOINT} --script <宿主 .ps1> --keep" in p
        assert "`--keep` 让窗口留到轮次结束" in p
        assert "观察者在 VNC 上只看得到这些窗口" in p

    def test_skill_is_loaded_before_operating(self):
        assert "先加载 fenix-playgroup skill" in _prompt()

    def test_missing_command_falls_back_with_minimal_alternative_path(self):
        """旧版 playgroup（无 push/kit）上轮次仍须能完成：回退给出最小替代路径并要求留痕。"""
        p = _prompt()
        assert "上述命令不存在时（playgroup 版本较旧）" in p
        assert "在判词 note 中留痕所用替代路径" in p

    def test_delivery_bans_are_conditional_on_new_commands(self):
        """投递/运行时的禁止条款以新命令可用为前提，否则与回退条款自相矛盾。"""
        assert "新命令可用时 MUST NOT" in _prompt()

    def test_window_and_wait_bans_are_unconditional(self):
        assert "任何情况下 MUST NOT" in _prompt()

    def test_drive_channel_invocation_present(self):
        assert f"python3 -m playgroup drive {ENDPOINT} -- <操作>" in _prompt()

    def test_long_task_timeout_guidance_present(self):
        """与「超时即判失败」并存的必须是「先显式调大超时」，否则慢步骤被误判失败。"""
        p = _prompt()
        assert "长任务显式调大 `--timeout N`" in p
        assert "调大后仍超时才判失败并记录原因" in p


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
