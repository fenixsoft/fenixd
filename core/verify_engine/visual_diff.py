"""
visual_diff.py — 截图视觉对比

基于SSIM（结构相似性指数）的截图对比，与像素diff相比：
  - 容忍抗锯齿/亚像素渲染差异
  - 更符合人眼感知

阈值分档：
  >= 0.95 : 通过
  0.85-0.95 : 警告（需Planner判定）
  < 0.85 : 差异显著

降级方案：scikit-image 不可用时使用 PIL 像素百分比对比

视觉校验稳健性（fix-visual-baseline-settle）：
  - 截图前动画静置（settle）：等待 document.getAnimations() 全部 finished，
    覆盖 CLS 检测不到的 opacity/transform 渐变动画（antd Modal ~300ms fade
    污染基线事故链根因）。
  - SSIM 低分限次自动重拍（默认 2 次，每次重拍前再 settle），取最高 SSIM 分；
    仍低维持原判定（不放宽阈值、不篡改分数）。
  - 基线固化门：首次固化仅当该场景步骤与断言全部通过，否则 baseline_deferred
    顺延（健全性判定 blank/low_contrast 拒绝固化在门前保持）。
  - 存量污染基线侦测：连续 ≥3 轮 diff_detected 且 DOM 全过 → 基线标记
    suspicious + admin 告警；重建交人工确认（不自动覆盖/删除）。

场景感知阈值与门内收敛复核（evo-visual-low-contrast-gate）：
  - low_contrast 判定上限按场景感知取值：场景 id 命中声明性子串
    （empty/zero-state/placeholder/low-contrast/low_contrast）用放宽上限，
    普通场景缺省不变（R1，判定在 screenshot_lab，本模块按场景传参）。
  - 首跑污染门命中先做一次门内收敛复核：延时重截复测，收敛（复测通过）
    先把复测件回写 current_path 再按正常流程固化/放行，仍污染才
    baseline_rejected，每场景每轮至多一次重截（R2）。
  - 污染命中分支把当轮截图复制到 .fenix/verify-evidence/<spec>/（首截与
    复测件均落盘，复测件带 r{n} 后缀），免人工重跑探针取证（R3）。
"""

import asyncio
import json
import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import Optional

from .browser import wait_animations_settled
from .fs_ops import atomic_write_json, fsync_dir
from .path_safety import safe_component
from .screenshot_lab import classify_screenshot, low_contrast_upper_for_scenario


class VisualDiffer:
    """基于SSIM的截图对比器。

    职责：
    - 首次运行建立基线（含动画静置 + 健全性判定 + 通过性固化门）
    - 后续运行与基线做SSIM对比（含低分限次重拍）
    - 生成差异图（高亮变化区域）
    - scikit-image 不可用时降级为像素diff
    - 追踪存量污染基线（baseline_streaks + suspicious 标记 + admin 告警）
    """

    # 阈值常量
    SSIM_PASS = 0.95  # >= 此值视为通过
    SSIM_WARN = 0.85  # >= 此值视为警告，< 此值视为失败
    PIXEL_DIFF_PASS = 0.01  # 像素差异 < 1% 视为通过
    PIXEL_DIFF_WARN = 0.05  # 像素差异 < 5% 视为警告

    # 配置缺省（fix-visual-baseline-settle D6）
    DEFAULT_SETTLE_TIMEOUT_MS = 3000
    DEFAULT_RETAKE_MAX = 2
    # 配置量级上限（code-review item dec52a5d7a65）：与 scenarios.MAX_STEP_TIMEOUT
    # 同型防线——毫秒/秒单位误写（如 6000000）会让页面存在常驻动画（loading
    # spinner 等）时每次截图如实等满上限，首截+门内复测+每次重拍各等一轮，
    # 单场景占住并行槽挂起数小时；retake_max 误写大值则放大为百次截图。
    # 有限大值钳到量级上限并留 warning 痕，防单场景拖垮整轮验证。
    MAX_SETTLE_TIMEOUT_MS = 60000  # 60 秒
    MAX_RETAKE_MAX = 5

    # 污染基线告警阈值（连续 ≥3 轮 diff_detected 且 DOM 全过）
    SUSPICIOUS_STREAK_THRESHOLD = 3
    # 门内收敛复核固定次数（evo-visual-low-contrast-gate R2）：污染门命中后
    # 延时重截复测恰好一次。固定为 1 是防死循环的设计选择，非可调参数——
    # 复测实现只做单次 settle+重截+复测，调本值不会增加复测轮数（改名自
    # POLLUTION_RECHECK_MAX，code-review item 27bc2489c6ef）；复测件证据
    # 命名后缀引用本常量，恒为 _r1，对齐既有重拍 r{n}=实际轮次的语义。
    POLLUTION_RECHECK_COUNT = 1
    # 侧车 ssims 滑动窗口上限（阈值 ×2）：长期 diff_detected（恰是本机制要
    # 侦测的污染场景）下逐轮 append 无上界，侧车 JSON 随时间无界增长——
    # 只保留最近窗口条目，告警证据可读性不受影响。
    SSIMS_WINDOW_LIMIT = SUSPICIOUS_STREAK_THRESHOLD * 2

    def __init__(
        self, spec_name: str, project_root: Path, config: Optional[dict] = None, logger=None
    ):
        self.spec_name = spec_name
        self.project_root = Path(project_root)
        self.config = config if isinstance(config, dict) else {}
        self.logger = logger
        # skipped 留痕开关：每实例（=每 spec）至多一次 WARNING
        # （code-review item 15b2f0052c4c）
        self._skipped_warned = False
        # bool 误配留痕开关：每实例（=每 spec）每键至多一次 WARNING
        # （code-review item e0d837668c05）
        self._settle_bool_warned = False
        self._retake_bool_warned = False
        # 量级超限钳制留痕开关：每实例（=每 spec）每键至多一次 WARNING
        # （code-review item dec52a5d7a65，留痕形态对齐上方 bool 误配）
        self._settle_clamp_warned = False
        self._retake_clamp_warned = False
        # 非 bool 非法形态回退留痕开关（字符串 "abc"、dict/None 等走
        # int() except 分支）：每实例（=每 spec）每键至多一次 WARNING
        # （code-review item f04e38e650bb，留痕形态对齐上方 bool 误配）
        self._settle_type_warned = False
        self._retake_type_warned = False
        # 构造期 base_dir 同样净化 spec_name（code-review item fd57e4dcc561）：
        # baselines/、screenshots/、baseline_streaks.json 等全部落在本前缀下，
        # 只靠 compare() 入口净化可被 spec_name 一层绕过；kebab-case 常规名
        # 为恒等变换，既有路径不变。
        self.base_dir = (
            self.project_root / ".fenix" / "verify-progress" / safe_component(spec_name)
        )

    # ── 配置读取（verify_engine 段，向后兼容缺省）────────────────

    def _verify_config(self) -> dict:
        """verify_engine 配置段（非 dict/缺失返回空 dict）。"""
        ve = self.config.get("verify_engine")
        return ve if isinstance(ve, dict) else {}

    def _settle_timeout_ms(self) -> int:
        """settle 等待上限（毫秒）；0/负值=禁用（行为与现状一致）。"""
        raw = self._verify_config().get(
            "visual_settle_timeout_ms", self.DEFAULT_SETTLE_TIMEOUT_MS
        )
        if isinstance(raw, bool):
            # bool 是 int 子类，int(True)=1 会把静置上限静默降为 1 毫秒，
            # 近乎禁用截图前动画静置防线（fix-visual-baseline-settle 引入，
            # 覆盖 opacity/transform 渐变动画对基线的污染）。对齐 engine
            # max_parallel / scenarios._num_field 的 bool 拒绝口径：不吞
            # bool，回退缺省并留 warning 痕（code-review item e0d837668c05）
            if not self._settle_bool_warned:
                self._settle_bool_warned = True
                self._log_warning(
                    f"配置 verify_engine.visual_settle_timeout_ms 为布尔值 "
                    f"（{raw!r}）不受支持，回退缺省 "
                    f"{self.DEFAULT_SETTLE_TIMEOUT_MS}ms"
                )
            raw = self.DEFAULT_SETTLE_TIMEOUT_MS
        try:
            val = int(raw)
        except (TypeError, ValueError, OverflowError):
            # 非 bool 非法形态（字符串 "abc"、dict/None 等）同样把 settle
            # 防线静默改回缺省，排障时无痕可查；对齐上方 bool 误配分支
            # 同口径留一次 warning 痕（code-review item f04e38e650bb）
            if not self._settle_type_warned:
                self._settle_type_warned = True
                self._log_warning(
                    f"配置 verify_engine.visual_settle_timeout_ms={raw!r} "
                    f"不是合法整数，回退缺省 {self.DEFAULT_SETTLE_TIMEOUT_MS}ms"
                )
            val = self.DEFAULT_SETTLE_TIMEOUT_MS
        if val > self.MAX_SETTLE_TIMEOUT_MS:
            # 毫秒/秒单位误写（如 6000000）会让常驻动画页面每次截图如实等满
            # 上限，单场景占住并行槽挂起整轮验证（对齐 scenarios
            # MAX_STEP_TIMEOUT 量级防线）；钳到上限并留一次 warning 痕
            # （code-review item dec52a5d7a65）
            if not self._settle_clamp_warned:
                self._settle_clamp_warned = True
                self._log_warning(
                    f"配置 verify_engine.visual_settle_timeout_ms={val} 超出量级上限，"
                    f"已钳到 {self.MAX_SETTLE_TIMEOUT_MS}ms"
                )
            val = self.MAX_SETTLE_TIMEOUT_MS
        return max(val, 0)

    def _retake_max(self) -> int:
        """SSIM 低分重拍次数上限。"""
        raw = self._verify_config().get("visual_retake_max", self.DEFAULT_RETAKE_MAX)
        if isinstance(raw, bool):
            # bool 是 int 子类，int(True)=1 会把重拍上限静默降为 1 次，
            # 削弱 SSIM 低分限次重拍的抗时序噪声防线；与 _settle_timeout_ms
            # 同款 bool 拒绝口径：回退缺省并留 warning 痕
            # （code-review item e0d837668c05）
            if not self._retake_bool_warned:
                self._retake_bool_warned = True
                self._log_warning(
                    f"配置 verify_engine.visual_retake_max 为布尔值 "
                    f"（{raw!r}）不受支持，回退缺省 {self.DEFAULT_RETAKE_MAX}"
                )
            raw = self.DEFAULT_RETAKE_MAX
        try:
            val = int(raw)
        except (TypeError, ValueError, OverflowError):
            # 同 _settle_timeout_ms：非 bool 非法形态回退缺省留一次
            # warning 痕（code-review item f04e38e650bb）
            if not self._retake_type_warned:
                self._retake_type_warned = True
                self._log_warning(
                    f"配置 verify_engine.visual_retake_max={raw!r} "
                    f"不是合法整数，回退缺省 {self.DEFAULT_RETAKE_MAX}"
                )
            val = self.DEFAULT_RETAKE_MAX
        if val > self.MAX_RETAKE_MAX:
            # 误写大值（如 100）会放大为百次截图+百轮 settle，单场景占住
            # 并行槽；钳到上限并留一次 warning 痕（对齐 _settle_timeout_ms
            # 同款量级防线，code-review item dec52a5d7a65）
            if not self._retake_clamp_warned:
                self._retake_clamp_warned = True
                self._log_warning(
                    f"配置 verify_engine.visual_retake_max={val} 超出量级上限，"
                    f"已钳到 {self.MAX_RETAKE_MAX}"
                )
            val = self.MAX_RETAKE_MAX
        return max(val, 0)

    @staticmethod
    def _scenario_passed(scenario_context: Optional[dict]) -> bool:
        """场景通过性上下文（web_runner 传入）：步骤全成功且断言全 pass。

        上下文缺失（向后兼容旧调用 / 测试直调）按通过处理。判定失败场景
        不固化基线的语义基础（fix-visual-baseline-settle D3）。
        """
        if not isinstance(scenario_context, dict):
            return True
        if scenario_context.get("steps_failed"):
            return False
        for a in scenario_context.get("assertion_results") or []:
            # 畸形断言条目兜底与判定侧同款（code-review item 3c13a61f83a1）：
            # 非 dict 条目（上游畸形）与 dict 缺 pass 键均按失败兜底，对齐
            # determine_scenario_status / web_runner 取证分支的缺省口径——
            # 场景判 fail 则不固化基线、不计 streak，两侧消费点口径一致。
            if not (isinstance(a, dict) and a.get("pass", False)):
                return False
        return True

    async def compare(
        self,
        page,
        baseline_name: str,
        scenario_id: str,
        scenario_context: Optional[dict] = None,
    ) -> list[dict]:
        """对当前页面与基线进行视觉对比。

        Args:
            page: Playwright Page 对象
            baseline_name: 基线名称（用于文件命名和查找）
            scenario_id: 场景ID（用于生成当前截图文件名）
            scenario_context: 场景通过性上下文（steps_failed + 断言结果），
                供基线固化门与污染基线侦测判定「DOM 是否全过」。

        Returns:
            对比结果列表（通常只有1个元素，但保留扩展性）
        """
        # 路径成分净化（code-review item 8edfc0134edb）：入口处统一净化，
        # 覆盖本方法与下游 _ssim_compare/_pixel_fallback_compare/
        # _mark_suspicious 的全部拼路径位
        baseline_name = safe_component(baseline_name)
        scenario_id = safe_component(scenario_id)
        baseline_path = self.base_dir / "baselines" / f"{baseline_name}.png"
        screenshots_dir = self.base_dir / "screenshots"
        screenshots_dir.mkdir(parents=True, exist_ok=True)
        current_path = screenshots_dir / f"{scenario_id}_current.png"

        settle_timeout_ms = self._settle_timeout_ms()
        retake_max = self._retake_max()
        retake_count = 0
        settle_waited_ms = 0

        async def _settle():
            """截图前动画静置；累计实际等待毫秒（记录于 settle_waited_ms）。"""
            nonlocal settle_waited_ms
            if settle_timeout_ms <= 0:
                return
            t0 = time.monotonic()
            await wait_animations_settled(page, settle_timeout_ms)
            settle_waited_ms += int((time.monotonic() - t0) * 1000)

        def _evidence_fields(result: dict) -> dict:
            """结果 dict 统一补充重拍/静置证据字段（未等待为 0）。"""
            merged = dict(result)
            merged["retake_count"] = retake_count
            merged["settle_waited_ms"] = settle_waited_ms
            merged["scenario_id"] = scenario_id
            return merged

        def _compare_once(
            current_file: Optional[Path] = None, diff_file: Optional[Path] = None
        ) -> list[dict]:
            """单次对比（SSIM，skimage 不可用时降级像素对比）。

            解码失败（基线/当前截图损坏或非图像文件）不向上抛：返回
            status='error' 结构化结果，首次对比与重拍循环两条路径同被覆盖。

            current_file/diff_file：重拍轮传入轮次命名文件，避免未入选轮次
            覆写标准证据路径（code-review item 4693d3ce3731）。
            """
            try:
                try:
                    return self._ssim_compare(
                        baseline_path,
                        current_file or current_path,
                        baseline_name,
                        scenario_id,
                        screenshots_dir,
                        diff_path=diff_file,
                    )
                except ImportError:
                    return self._pixel_fallback_compare(
                        baseline_path,
                        current_file or current_path,
                        baseline_name,
                        scenario_id,
                        diff_path=diff_file,
                    )
            except Exception as e:
                # 兜底其余异常（ImportError 已在内层先行分流到像素降级）：
                # PIL 的 UnidentifiedImageError 属 OSError 子系、skimage 对
                # 损坏文件多抛 ValueError，但特殊位深/超大图内存峰值等输入
                # 下 skimage/numpy 可能抛 RuntimeError/MemoryError 等其他
                # 类型——统一返回结构化 error 结果（与 size_mismatch/
                # skipped 同型），不击穿整场验证、不丢后续
                # _update_baseline_streaks 侧车记账。KeyboardInterrupt/
                # SystemExit 等 BaseException 不在此列，照常上抛。
                return [
                    {
                        "baseline": baseline_name,
                        "status": "error",
                        "ssim": None,
                        "pass": False,
                        "detail": (
                            "截图读取/解码失败，视觉对比不可用: "
                            f"{type(e).__name__}: {e}"
                        ),
                        "scenario_id": scenario_id,
                    }
                ]

        # 截取当前页面（截图前动画静置——opacity 渐变动画只有 getAnimations
        # 能判定，CLS 布局偏移对纯淡入不敏感，见 _wait_stable 注释）
        await _settle()
        await page.screenshot(path=str(current_path), full_page=False)

        # ── 视觉基线防污染（attribution-freshness-governance / D5）──
        # 首次建立基线前先做健全性判定：命中 blank_screenshot / low_contrast →
        # 拒绝固化（白屏/低对比度基线无断言价值，且会污染后续 SSIM 对比——
        # 事故链教训：白屏被固化为基线，干净截图反而被判差异）。后续轮次
        # 截图干净时正常建立，不扩大失败。
        if not baseline_path.exists():
            # 线程池执行：classify_screenshot 为同步 CPU 密集解码+统计，避免卡死事件循环。
            # low_contrast 上限按场景感知取值（evo-visual-low-contrast-gate R1）：
            # 场景 id 命中声明性子串（empty/zero-state/placeholder/low-contrast/
            # low_contrast）时用放宽上限，普通场景缺省 0.08 行为不变
            labels = await asyncio.to_thread(
                classify_screenshot,
                str(current_path),
                low_contrast_upper=low_contrast_upper_for_scenario(scenario_id),
            )
            has_pollution = labels.get("blank_screenshot") or labels.get("low_contrast")
            if has_pollution:
                # ── 证据自动落盘（evo-visual-low-contrast-gate R3）──
                # 污染命中即把首截复制到 .fenix/verify-evidence/<spec>/，
                # 免人工重跑探针取证（历史 admin run 为像素探针烧 400s+）
                self._copy_pollution_evidence(scenario_id, current_path)

                # ── 门内收敛复核（evo-visual-low-contrast-gate R2）──
                # 首跑污染门命中先做一次延时重截复测：时序性伪画面（动画
                # 未完成、渐进渲染早段）重截即收敛；确定性低对比（空态/
                # 大屏天然 std 贴阈值）复测不变，由场景感知阈值（R1）放行。
                # 每场景每轮至多一次重截（POLLUTION_RECHECK_COUNT 固定 1），防死循环。
                # 复测件先落盘到轮次命名文件（对齐既有重拍纪律
                # code-review 4693d3ce3731），未回写不覆写标准证据路径。
                recheck_shot = screenshots_dir / (
                    f"{scenario_id}_current_r{self.POLLUTION_RECHECK_COUNT}.png"
                )
                recheck_ran = False
                recheck_converged = False
                recheck_labels = labels
                try:
                    await _settle()
                    await page.screenshot(path=str(recheck_shot), full_page=False)
                    recheck_ran = True
                    recheck_labels = await asyncio.to_thread(
                        classify_screenshot,
                        str(recheck_shot),
                        low_contrast_upper=low_contrast_upper_for_scenario(
                            scenario_id
                        ),
                    )
                    if (
                        "pixel_std" not in recheck_labels
                        or "dominant_color_pct" not in recheck_labels
                    ):
                        # 复测判定自身失败（fail-open 空标签）转 except 同款 fail-closed
                        recheck_labels = labels
                        raise RuntimeError(
                            "复测件 classify 结果缺量化键（判定自身失败）"
                        )
                    recheck_polluted = recheck_labels.get(
                        "blank_screenshot"
                    ) or recheck_labels.get("low_contrast")
                    if not recheck_polluted:
                        # 复测通过（收敛）：MUST 先把复测件回写标准路径
                        # current_path 再进入正常流程——基线固化从
                        # current_path 复制（见下方固化段），不回写即把污染
                        # 首图固化为基线，与本门目的相反。回写后继续走既有
                        # 门序（判定失败防护、基线固化门），判定失败防护用
                        # 复测件标签自然衔接。
                        shutil.copy(str(recheck_shot), str(current_path))
                        labels = recheck_labels
                        recheck_converged = True
                except Exception as e:
                    # 复测自身失败（页面崩溃/截图/回写异常）不掩盖污染判定：
                    # 按首截污染拒绝（fail-closed，与门的 fail-closed 语义一致）
                    self._log_warning(
                        f"污染门收敛复测自身失败（按首截污染拒绝）: "
                        f"{type(e).__name__}: {e}"
                    )
                if recheck_ran:
                    # 复测件证据落盘（r{n} 后缀，与既有重拍命名同型）：
                    # 收敛与否均落盘，两态可离线核对
                    self._copy_pollution_evidence(
                        scenario_id,
                        recheck_shot,
                        suffix=f"_r{self.POLLUTION_RECHECK_COUNT}",
                    )
                # 工作副本不留盘（入选内容已回写标准路径+证据目录，
                # 与重拍循环「未入选轮次文件不留盘」同纪律）；清理尽力
                # 而为（code-review item 0f4f42b45dd4）：权限/只读盘等
                # OSError 记 warning 降级，不穿出掩盖已收敛的复测结果
                self._unlink_best_effort(recheck_shot, "复测件")

                if not recheck_converged:
                    # 仍污染（或复测未完成）：baseline_rejected 早返回
                    final_labels = recheck_labels if recheck_ran else labels
                    polluted_key = (
                        "blank_screenshot"
                        if final_labels.get("blank_screenshot")
                        else "low_contrast"
                    )
                    recheck_note = (
                        "门内延时重截复测仍污染（每场景每轮至多一次重截），"
                        if recheck_ran
                        else "门内收敛复测未完成（按首截污染拒绝），"
                    )
                    return [
                        _evidence_fields(
                            {
                                "baseline": baseline_name,
                                "status": "baseline_rejected",
                                "ssim": None,
                                "pass": False,
                                "note": (
                                    "首次运行，截图健全性判定不通过"
                                    f"（{polluted_key}），{recheck_note}"
                                    "拒绝固化为基线——环境性伪画面不得固化，"
                                    "后续轮次截图干净时正常建立基线"
                                ),
                                "screenshot_labels": final_labels,
                            }
                        )
                    ]

            # ── 判定失败防护（code-review item 8953abec4c68）──
            # classify_screenshot 判定自身异常（解码失败、0 像素图除零等）时
            # fail-open 返回空 dict（「绝不抛出」契约），与「无标签=正常态」
            # 不可区分——异常截图会静默绕过上方污染门被固化为基线，防污染
            # 门对「判定自身失败」形态失效。正常路径必产的量化键（pixel_std/
            # dominant_color_pct，见 _classify_impl 的 labels 组装）缺失即
            # 判定失败形态：与污染同罪拒绝固化，记 warning 留痕，本轮不固化
            # 顺延下轮（baseline_deferred 非 pass 非 fail，下游按非打回依据
            # 处理），下轮截图判定正常时再建立基线。
            if "pixel_std" not in labels or "dominant_color_pct" not in labels:
                self._log_warning(
                    f"视觉基线健全性判定自身失败（classify 结果缺量化键: {labels}），"
                    f"拒绝固化基线 {baseline_name}，顺延下轮重试"
                )
                return [
                    _evidence_fields(
                        {
                            "baseline": baseline_name,
                            "status": "baseline_deferred",
                            "ssim": None,
                            "pass": False,
                            "note": (
                                "首次运行，截图健全性判定自身失败"
                                "（classify 结果缺量化指标，如解码失败），"
                                "无法证实画面正常，拒绝固化为基线，顺延下轮重试"
                            ),
                            "screenshot_labels": labels,
                        }
                    )
                ]

            # ── 基线固化门（fix-visual-baseline-settle D3）──
            # 健全性判定在前（拒绝污染画面），通过性门在后（拒绝失败场景固化）
            # ——两道独立防线。不满足前置条件则本轮不固化，视觉结果记
            # baseline_deferred（非 pass 非 fail，下游按非打回依据处理），
            # 下轮干净时正常固化。已声明无法验证的步骤失败/断言失败画面
            # 与断言态不一致，固化即污染（取证定案：antd Modal 首轮 fade
            # 未完成 → 污染基线恒比恒低）。
            if not self._scenario_passed(scenario_context):
                return [
                    _evidence_fields(
                        {
                            "baseline": baseline_name,
                            "status": "baseline_deferred",
                            "ssim": None,
                            "pass": False,
                            "note": (
                                "首次运行且存在步骤/断言失败，基线固化前置条件不满足"
                                "（步骤全成功 + 断言全通过才固化），本轮不固化，"
                                "顺延至场景干净轮次"
                            ),
                        }
                    )
                ]

        # 首次运行：建立基线（正常画面 + 通过性门通过）；原子固化与旧
        # episode 侧车清理细节见 _create_baseline_locked（code-review
        # item 7b2c63efa451：从 compare() 门序中拆出的自包含段）
        if not baseline_path.exists():
            return [
                _evidence_fields(
                    self._create_baseline_locked(
                        baseline_path, current_path, baseline_name, scenario_id
                    )
                )
            ]

        # 执行对比（首次）
        # [fenix-ignore:7cf3ba96236e] 问题已由提交 9362f29b 修复：_compare_once
        # 内层已有 (OSError, ValueError) 解码异常兜底，返回与 size_mismatch/
        # skipped 同型的 status='error' 结构化结果，首次调用与重拍循环均覆盖。
        # 线程池执行：SSIM/像素 diff 为同步 CPU 密集计算（全图 float64），避免卡死事件循环
        results = await asyncio.to_thread(_compare_once)
        best = results[0]

        # ── SSIM 低分自动重拍（fix-visual-baseline-settle D2）──
        # pass=False（含 warning 档：0.85-0.95 的时序噪声）时重拍，每次重拍前
        # 再 settle；限 retake_max 次，取最高 SSIM 分做最终结果。时序噪声单侧
        # 分布（重拍只会更干净），取最高分等价「择优取证」；重拍后仍低则维持
        # 原判定（不掩盖真回归），不重拍第 N+1 次。
        for _ in range(retake_max):
            if best.get("pass"):
                break
            if best.get("status") not in ("warning", "diff_detected"):
                break  # 结构性失败（size_mismatch 等）重拍无意义
            await _settle()
            # 重拍先落盘到轮次命名文件（code-review item 4693d3ce3731）：
            # 仅当该轮分数胜出时才把截图/差异图复制回标准证据路径，保证
            # 返回的 best（ssim/status）与磁盘上的 current_image/diff_image
            # 恒对应——此前每轮重拍无条件覆写标准路径，best 来自更早轮时
            # 报告分数与证据文件内容错位，误导人工核验。
            retake_no = retake_count + 1
            retake_shot = screenshots_dir / f"{scenario_id}_current_r{retake_no}.png"
            retake_diff = screenshots_dir / f"{scenario_id}_diff_r{retake_no}.png"
            try:
                await page.screenshot(path=str(retake_shot), full_page=False)
                retake_count += 1
                cand = (
                    await asyncio.to_thread(_compare_once, retake_shot, retake_diff)
                )[0]
                # 跨标尺防护（code-review e91595028247）：SSIM 分与像素降级折算分
                # （1-差异比）语义不同，极端情况下首轮 SSIM、重拍轮 skimage 失效
                # 降级像素时直接比较无意义；方案标识不一致时维持 best 不择优。
                if self._score_scheme(cand) == self._score_scheme(
                    best
                ) and self._compare_score(cand) > self._compare_score(best):
                    # 入选回写尽力而为（code-review item eb8d9cd3920d，对齐
                    # 0f4f42b45dd4 清理降级口径）：磁盘满/只读盘时 OSError
                    # 不穿出 compare 打断结构化结果契约；两处复制均成功才
                    # 采纳候选，落盘失败维持现有 best——返回的分数与磁盘
                    # 标准路径证据（current_image/diff_image）恒对应，不
                    # 采纳只存在于轮次命名文件（finally 清理）的候选。
                    # 原子提交（code-review item 1e373c4bc22e）：两件证据
                    # 先复制到同目录临时文件——copy 可能因磁盘满/只读失败，
                    # 此阶段 std 路径均未动，任一步失败维持 best 即无错位；
                    # 两步就绪后再 os.replace（同目录 rename，原子且不占
                    # 新空间）提交。注意 POSIX 无跨两文件的原子提交
                    # （code-review item 9e837bd2785f）：首步 diff replace
                    # 成功而第二步 current 截图 replace 失败时旧 diff 已被
                    # 覆盖、无从回滚，会留下「diff 新轮 / current 旧轮」
                    # 半套错位证据——故 diff replace 前先把旧 std_diff 备份
                    # 到同目录临时文件，第二步失败时 os.replace 回滚还原
                    # 旧值；备份 copy 本身失败（磁盘满/只读）则放弃本次
                    # 提交、维持 best（std 路径未动，无错位）。
                    cand_diff = cand.get("diff_image")
                    tmp_shot = current_path.with_name(current_path.name + ".retake_tmp")
                    tmp_diff = None
                    bak_diff = None
                    std_diff = None
                    replaced_diff = False
                    try:
                        cand["current_image"] = str(current_path)
                        if cand_diff:
                            std_diff = screenshots_dir / f"{scenario_id}_diff.png"
                            tmp_diff = std_diff.with_name(std_diff.name + ".retake_tmp")
                            shutil.copy(str(cand_diff), str(tmp_diff))
                            cand["diff_image"] = str(std_diff)
                            if std_diff.exists():
                                # 旧 diff 备份（item 9e837bd2785f）：std_diff
                                # 尚不存在（首轮对比未产出差异图）时无需备份，
                                # 回滚按「还原为不存在」处理（见 except 分支）
                                bak_diff = std_diff.with_name(
                                    std_diff.name + ".retake_bak"
                                )
                                shutil.copy(str(std_diff), str(bak_diff))
                        shutil.copy(str(retake_shot), str(tmp_shot))
                        if tmp_diff is not None:
                            os.replace(str(tmp_diff), str(std_diff))
                            replaced_diff = True
                        os.replace(str(tmp_shot), str(current_path))
                        if bak_diff is not None:
                            # 提交成功：旧 diff 备份使命完成，不留残盘
                            self._unlink_best_effort(bak_diff, "重拍差异图备份")
                        best = cand
                    except OSError as e:
                        if replaced_diff:
                            # 截图 replace 失败但 diff 已换新（item
                            # 9e837bd2785f）：回滚 std_diff 旧值，恢复
                            # 「返回 best 分数与磁盘标准路径证据对应」不变式
                            try:
                                if bak_diff is not None:
                                    os.replace(str(bak_diff), str(std_diff))
                                else:
                                    std_diff.unlink(missing_ok=True)
                            except OSError:
                                self._log_warning(
                                    "重拍入选回写失败后 std_diff 旧值回滚失败"
                                    "（磁盘差异图与返回 best 分数可能错位，"
                                    "需人工核验）"
                                )
                        if tmp_diff is not None:
                            self._unlink_best_effort(tmp_diff, "重拍差异图临时文件")
                        self._unlink_best_effort(tmp_shot, "重拍截图临时文件")
                        if bak_diff is not None:
                            # 回滚成功时 bak 已被 replace 消费；回滚失败时
                            # 此处清掉旧值残留副本（错位已告警，不留残盘）
                            self._unlink_best_effort(bak_diff, "重拍差异图备份")
                        self._log_warning(
                            f"重拍入选回写标准证据路径失败（维持现有 best，"
                            f"不采纳落盘失败候选）: {e}"
                        )
            finally:
                # 未入选轮次文件不留盘（入选内容已复制回标准路径）；
                # 截图/对比中途抛异常（页面崩溃/连接断开）时同样清理
                # （code-review item fd9393af89ee），异常穿出 compare 后
                # 轮次命名文件不残留累积占盘；清理尽力而为
                # （code-review item 0f4f42b45dd4）：finally 内 OSError 记
                # warning 降级，不替换比对轮正常结果或原始异常
                self._unlink_best_effort(retake_shot, "重拍截图")
                self._unlink_best_effort(retake_diff, "重拍差异图")

        final = _evidence_fields(best)

        # ── 存量污染基线侦测（fix-visual-baseline-settle D5）──
        # 同场景连续 diff_detected 且同期 DOM 全过 → 累计；达 3 轮标记基线
        # suspicious + admin 人工告警。基线只标记不处置（重建交人工确认，
        # 自动覆盖会洗白「基线对、当前版本真回归」镜像场景）。
        self._update_baseline_streaks(scenario_id, baseline_name, scenario_context, final)

        return [final]

    def _create_baseline_locked(
        self,
        baseline_path: Path,
        current_path: Path,
        baseline_name: str,
        scenario_id: str,
    ) -> dict:
        """原子固化基线并清理旧 episode 侧车（compare() 首跑固化段）。

        段内无 await 点（固化与侧车记账均为同步文件操作），故按本类既有
        私有助手先例用普通同步方法而非人工协程（code-review item
        7b2c63efa451）；返回裸结果 dict，重拍/静置证据字段由调用方
        _evidence_fields 统一补齐。
        """
        baseline_path.parent.mkdir(parents=True, exist_ok=True)
        # 原子固化（code-review item ad6629b5e2fd，与 _save_baseline_streaks
        # 的 temp + rename 同型）：裸 copy 直写中途被杀（daemon SIGKILL/
        # 断电）会在 baselines/ 留下截断 PNG，下一轮 exists() 误判已有基线
        # 进入对比路径，该场景视觉验证永久 error。先 copy 到同目录临时文
        # 件再 os.replace，保证读者只见完整基线。
        fd, tmp_path = tempfile.mkstemp(
            dir=str(baseline_path.parent),
            prefix=f".{baseline_path.name}.",
            suffix=".tmp",
        )
        os.close(fd)
        try:
            shutil.copy(str(current_path), tmp_path)
            # tmp 内容 fsync（对齐 fs_ops._atomic_write 口径，code-review
            # item 9a78e7a5eb83）：copy 返回只保证数据进了页缓存，掉电重排
            # 下 rename 目录项可能先于 PNG 内容落盘——exists() 判真进对比
            # 路径后 io.imread 解码失败恒 error，且 error 档在
            # _update_baseline_streaks 不累计不清零、无自动恢复通道，需人工
            # 删基线重建。fsync 失败属异常路径（OSError），与 _atomic_write
            # 同口径上抛并清理 tmp。
            with open(tmp_path, "rb") as f:
                os.fsync(f.fileno())
            os.replace(tmp_path, baseline_path)
            # 目录项持久化（POSIX 下 os.replace 落盘 ≠ 目录项已持久化）：
            # 复用 fs_ops.fsync_dir 共享 helper，尽力而为吞 OSError。
            fsync_dir(baseline_path.parent)
        except OSError:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise
        # 重建基线即新 episode（code-review item f67d3318a6a7）：旧基线
        # 被人工删除后此处重建，若不清侧车，残留的 suspicious=True 会让
        # 下一轮对比 newly_suspicious 恒 False——二次污染的
        # _mark_suspicious/_alert_suspicious 永久静默，且 ssims 窗口混入
        # 旧 episode 分数误导人工核验。与 _update_baseline_streaks 的
        # pass/warning 分支同款清理（重置条目 + 撤已失基线的 suspicious
        # 标记）；首次建基线无既有条目，不动侧车文件。
        streaks = self._load_baseline_streaks()
        if isinstance(streaks.get(scenario_id), dict):
            streaks[scenario_id] = {"count": 0, "suspicious": False, "ssims": []}
            self._save_baseline_streaks(streaks)
        self._remove_suspicious(baseline_name)
        return {
            "baseline": baseline_name,
            "status": "baseline_created",
            "ssim": None,
            "pass": True,
            "note": "首次运行，已自动建立基线",
        }

    @staticmethod
    def _score_scheme(result: dict) -> str:
        """比较分所属标尺（与 _compare_score 同源判定）：ssim / pixel / none。

        供重拍循环择优前确认 cand 与 best 可比（跨标尺比较语义未定义）。
        """
        if isinstance(result.get("ssim"), (int, float)):
            return "ssim"
        if isinstance(result.get("pixel_diff_ratio"), (int, float)):
            return "pixel"
        return "none"

    @staticmethod
    def _compare_score(result: dict):
        """单次对比结果的比较分（越高越好）：SSIM 优先，像素降级用 1-差异比。"""
        ssim = result.get("ssim")
        if isinstance(ssim, (int, float)):
            return float(ssim)
        ratio = result.get("pixel_diff_ratio")
        if isinstance(ratio, (int, float)):
            return 1.0 - float(ratio)
        return -1.0

    # ── 存量污染基线侦测 ──────────────────────────────────────

    def _streaks_path(self) -> Path:
        return self.base_dir / "baseline_streaks.json"

    def _load_baseline_streaks(self) -> dict:
        """读取连续异常计数侧车（同 warning_streaks.json 模式）。

        结构 {scenario_id: {"count": int, "suspicious": bool,
        "ssims": [每轮最终 SSIM]}}；缺失/损坏返回 {}（fail-open）。
        """
        path = self._streaks_path()
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError, UnicodeDecodeError, RecursionError):
            return {}
        if not isinstance(data, dict):
            return {}
        return data

    def _save_baseline_streaks(self, streaks: dict) -> None:
        """原子写回连续异常计数侧车（temp + rename，与 warning_streaks 同型）。

        并发语义（code-review item c046b5c543e6）：读-改-写三段非原子，
        两进程并发验证同一 spec 时为后写覆盖，最多丢对方一轮累计——仅把
        suspicious 告警推迟一轮、不产生误报；每轮 _update_baseline_streaks
        都重新 load 盘上最新态，下一轮即追平。故有意不加锁/不合并：
        count 存在清零分支（pass/DOM 失败），max 类合并会在「并发一真
        pass 一 diff」交错下复活已清零的计数，风险大于收益。
        """
        path = self._streaks_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            # 原子写正文下沉共享实现（fs_ops.atomic_write_json，code-review
            # item 0b7c1aa62ab1）：原裸 with 在 fdopen 抛错时泄漏 fd，统一后
            # 接管兜底消除；新增的文件/目录 fsync 属口径收敛的可接受增强。
            atomic_write_json(
                path, streaks, tmp_prefix=".baseline_streaks.", tmp_suffix=".json.tmp"
            )
        except OSError as e:
            self._log_warning(f"baseline_streaks 写回失败: {e}")

    def _suspicious_marker_path(self, baseline_name: str) -> Path:
        return self.base_dir / "baselines" / f"{baseline_name}.suspicious"

    def _mark_suspicious(self, baseline_name: str, scenario_id: str) -> None:
        """基线旁写 <name>.suspicious 标记文件（只标记，不覆盖/删除基线）。"""
        try:
            marker = self._suspicious_marker_path(baseline_name)
            marker.parent.mkdir(parents=True, exist_ok=True)
            # 原子写正文下沉共享实现（与 _save_baseline_streaks 同型，
            # fs_ops.atomic_write_json，code-review item 0b7c1aa62ab1）：标记
            # 写一半被杀会留下截断 JSON 误导人工核实；原裸 with 在 fdopen
            # 抛错时泄漏 fd，统一后接管兜底消除。
            atomic_write_json(
                marker,
                {
                    "baseline": baseline_name,
                    "scenario_id": scenario_id,
                    "suspicious": True,
                    "note": "连续多轮 diff_detected 且 DOM 断言全过，基线疑似污染；"
                    "重建需人工确认（框架不会自动覆盖/删除基线）",
                },
                tmp_prefix=f".{marker.name}.",
                tmp_suffix=".tmp",
            )
        except OSError as e:
            self._log_warning(f"suspicious 标记写失败: {e}")

    def _remove_suspicious(self, baseline_name: str) -> None:
        """SSIM 恢复非 diff_detected 时撤除 suspicious 标记。"""
        try:
            self._suspicious_marker_path(baseline_name).unlink(missing_ok=True)
        except OSError:
            pass

    def _alert_suspicious(
        self, scenario_id: str, baseline_name: str, count: int, ssims: list
    ) -> None:
        """连续 ≥3 轮 diff_detected + DOM 全过 → admin 人工告警（D5）。

        复用既有 admin 告警通道（AdminStore，.fenix/admin_alerts.json），
        正文含场景 ID、各轮 SSIM、基线文件路径（与人工冻结/失效可修等既有
        告警同模式）。告警只提醒人工核实，不自动处置。
        """
        try:
            from core.admin_store import AdminStore, ESCALATION

            baseline_path = self.base_dir / "baselines" / f"{baseline_name}.png"
            ssim_text = ", ".join(str(s) if s is not None else "-" for s in (ssims or []))
            store = AdminStore(self.project_root, self.logger)
            entry = {
                "kind": ESCALATION,
                "signal_type": "visual_baseline_suspicious",
                "spec": self.spec_name,
                "severity": "major",
                "description": (
                    f"视觉基线疑似污染：场景 {scenario_id}（基线 {baseline_name}）"
                    f"连续 {count} 轮 SSIM 恒 diff_detected 且 DOM 断言全过"
                ),
                "evidence": (f"各轮 SSIM: {ssim_text}；基线文件: {baseline_path}"),
                "recommended_action": (
                    "人工核实基线画面与断言态是否一致（如首轮 antd Modal fade "
                    "未完成固化的污染基线）；确认为污染后删除基线文件，下一轮"
                    "验证将自动重建干净基线——框架不会自动覆盖或删除已固化基线。"
                ),
            }
            from core.alert_lifecycle import build_trigger

            trigger = build_trigger("visual_baseline_suspicious", self.spec_name)
            if trigger:
                entry["trigger"] = trigger
            written = store.append(entry)
            if written is None:
                # 下限保护拒写（code-review item f143ae9dbf3d）：append 返回
                # None＝记录未落盘；newly_suspicious 置位后本告警不再重复
                # 触发，拒写即永久丢失，须记 WARNING 留痕（与 rollback.py
                # _emit_mergeback_alert 同口径），不伪造「已写入」。
                refusal = getattr(store, "last_write_refusal", None)
                reason = f"：{refusal}" if refusal else ""
                self._log_warning(
                    f"visual_baseline_suspicious 告警未落盘 "
                    f"（admin store 下限保护拒写{reason}，非阻塞）"
                )
        except Exception as e:
            self._log_warning(f"suspicious 告警发送失败: {type(e).__name__}: {e}")

    def _update_baseline_streaks(
        self, scenario_id: str, baseline_name: str, scenario_context: Optional[dict], result: dict
    ) -> None:
        """连续异常计数侧车更新（D5，仅对已存在基线的对比轮）。

        - diff_detected + DOM 全过 → 计数 +1（达 3 标记 suspicious + 告警）
        - diff_detected + DOM 有失败 → 本轮不累计、计数清零（真实产品缺陷
          不伪装成基线污染，不告警）
        - 恢复 pass/warning → 计数清零并撤 suspicious 标记
        - baseline_deferred 等其他状态 → 不累计也不清零（等下次真实对比再判定）
        """
        status = result.get("status")
        streaks = self._load_baseline_streaks()
        if status == "diff_detected":
            if self._scenario_passed(scenario_context):
                entry = streaks.get(scenario_id)
                if not isinstance(entry, dict):
                    entry = {"count": 0, "suspicious": False, "ssims": []}
                # 脏 suspicious 容错（code-review item a8c71a93a7b4）：侧车被
                # 手改/历史写手写成 "false"/0/"0" 等非布尔真值时，
                # `not entry.get("suspicious")` 恒为 False，newly_suspicious
                # 永不置位，_mark_suspicious/_alert_suspicious 被永久静默
                # （连续 diff_detected 的污染基线不再告警）。口径与下方
                # count/ssims 的脏值容错一致：仅接受 True/False，其余按
                # False 归一后再参与判定与写回。
                if not isinstance(entry.get("suspicious"), bool):
                    entry["suspicious"] = False
                # 脏 count 容错（code-review item c106c112a806）：侧车仅校验
                # 顶层 dict，条目内 count 可能为 null/非数值（历史写手/手改），
                # 与 _settle_timeout_ms/_retake_max 同惯例回退 0，防脏值击穿对比
                try:
                    prev_count = int(entry.get("count", 0))
                except (TypeError, ValueError, OverflowError):
                    prev_count = 0
                entry["count"] = prev_count + 1
                ssim = result.get("ssim")
                ssim_list = entry.setdefault("ssims", [])
                if not isinstance(ssim_list, list):
                    # 脏 ssims 容错：侧车条目 ssims 可能为字符串/null（历史
                    # 写手/手改），直接 append 抛 AttributeError 击穿对比轮，
                    # 与上方 count 容错同口径回退空列表（fail-open）
                    ssim_list = []
                    entry["ssims"] = ssim_list
                ssim_list.append(
                    round(float(ssim), 4) if isinstance(ssim, (int, float)) else None
                )
                # 滑动窗口截断（code-review item 76391cfd1e3c）：持续
                # diff_detected 下 ssims 逐轮追加无上界，防侧车文件无界增长
                del ssim_list[: max(0, len(ssim_list) - self.SSIMS_WINDOW_LIMIT)]
                newly_suspicious = entry[
                    "count"
                ] >= self.SUSPICIOUS_STREAK_THRESHOLD and not entry.get("suspicious")
                if newly_suspicious:
                    entry["suspicious"] = True
                    self._mark_suspicious(baseline_name, scenario_id)
                    self._alert_suspicious(
                        scenario_id, baseline_name, entry["count"], entry.get("ssims") or []
                    )
                streaks[scenario_id] = entry
            else:
                # DOM 有真实失败：该轮不累计，计数清零；已标记的 suspicious
                # 保留待人工（仅在 SSIM 恢复时撤除，见下方 pass/warning 分支）
                prev = streaks.get(scenario_id)
                prev_suspicious = (
                    prev.get("suspicious") if isinstance(prev, dict) else None
                )
                # 脏 suspicious 同款严格布尔归一（code-review item
                # a8c71a93a7b4）：非布尔真值不原样继承保留
                streaks[scenario_id] = {
                    "count": 0,
                    "suspicious": prev_suspicious is True,
                    "ssims": [],
                }
        elif status in ("pass", "warning"):
            # SSIM 恢复非 diff_detected → 清零并撤 suspicious 标记
            streaks[scenario_id] = {"count": 0, "suspicious": False, "ssims": []}
            self._remove_suspicious(baseline_name)
        else:
            # baseline_deferred / baseline_rejected / baseline_created /
            # size_mismatch / error / skipped：不累计也不清零
            return
        self._save_baseline_streaks(streaks)

    # ── 污染证据自动落盘（evo-visual-low-contrast-gate R3）──────

    def _evidence_dir(self) -> Path:
        """污染证据落盘目录。

        ``.fenix/verify-evidence/<spec>/``（相对项目根）——与
        evo-verify-evidence-tiered-retention 的缺省证据落位
        （core/verify_contract.py default_evidence_dir）同目录，写入即受
        分级保留生命周期管理，不新造清理面。
        """
        return (
            self.project_root
            / ".fenix"
            / "verify-evidence"
            / safe_component(self.spec_name)
        )

    def _copy_pollution_evidence(
        self, scenario_id: str, shot: Path, suffix: str = ""
    ) -> None:
        """把污染命中轮的截图复制到证据目录（非阻塞，失败仅记 warning）。

        命名含场景名与轮次（毫秒时间戳，每轮 compare 即一轮）；门内复测件
        经 ``suffix="_r{n}"`` 带 r{n} 后缀，与既有重拍命名同型，首截与复测
        件可离线核对两态。落盘失败不阻断验证主流程——证据是增强不是门。
        """
        try:
            evidence_dir = self._evidence_dir()
            evidence_dir.mkdir(parents=True, exist_ok=True)
            stamp = (
                time.strftime("%Y%m%d_%H%M%S")
                + f"{int((time.time() % 1) * 1000):03d}"
            )
            dest = evidence_dir / f"{scenario_id}_polluted_{stamp}{suffix}.png"
            shutil.copy(str(shot), str(dest))
        except OSError as e:
            self._log_warning(f"污染证据落盘失败（非阻塞）: {e}")

    def _log_warning(self, message: str) -> None:
        """宽容双形态 logger（兼容标准 logging 与 Fenix Harness (component, msg)）。"""
        if not self.logger:
            return
        log_fn = getattr(self.logger, "warning", None)
        if not log_fn:
            return
        try:
            log_fn(f"[visual_diff] {message}")
        except TypeError:
            log_fn("visual_diff", message)

    def _unlink_best_effort(self, path: Path, label: str) -> None:
        """轮次命名工作文件清理：尽力而为，清理不引入新故障。

        missing_ok 只兜 FileNotFoundError；权限/只读盘等 OSError 记
        warning 降级（残留文件不影响判定语义，轮次命名文件下轮重拍
        可复用/覆盖），不穿出 compare 打断验证轮或替换在飞异常。
        """
        try:
            path.unlink(missing_ok=True)
        except OSError as e:
            self._log_warning(f"{label}清理失败（非阻塞）: {e}")

    # ── 结果构造（降级路径共用，保证结果形状单一出处）────────────

    def _skipped_result(self, baseline_name: str, scenario_id: str, reason: str) -> dict:
        """构造 skipped 结果（PIL/numpy 缺失，视觉断言未实际执行）。

        skipped 虽 pass=True，但属「断言未执行却按通过计」的 fail-open 形态：
        下游 determine_scenario_status 将其与 baseline_deferred 同待遇自然放行
        （runner.py 显式特判注释），场景状态不反映依赖缺失；改语义须联动
        runner/verdict 两侧词表、超出留痕边界。故此处每实例（=每 spec，web_runner
        每 spec 构造一个 differ）至多发一次 WARNING 留痕；logger 为 None 时
        _log_warning 静默（测试直调不受影响）。
        """
        if not self._skipped_warned:
            self._skipped_warned = True
            self._log_warning(
                "视觉对比依赖缺失，视觉断言未实际执行而按 skipped 计（pass=True，"
                f"每 spec 一次留痕）: {reason}"
            )
        return {
            "baseline": baseline_name,
            "status": "skipped",
            "ssim": None,
            "pass": True,
            "error": reason,
            "scenario_id": scenario_id,
        }

    def _size_mismatch_result(
        self, baseline_name: str, scenario_id: str, detail: str
    ) -> dict:
        """构造 size_mismatch 结果（SSIM 与像素降级两路共用）。

        detail 文案两路不同（skimage 侧含通道数、PIL 侧仅宽高），由调用方
        计算，此处只保证结果字典形状单一出处。
        """
        return {
            "baseline": baseline_name,
            "status": "size_mismatch",
            "ssim": None,
            "pass": False,
            "detail": detail,
            "scenario_id": scenario_id,
        }

    # ── SSIM 对比 ──────────────────────────────────────────────

    def _ssim_compare(
        self,
        baseline_path: Path,
        current_path: Path,
        baseline_name: str,
        scenario_id: str,
        output_dir: Path,
        diff_path: Optional[Path] = None,
    ) -> list[dict]:
        """使用 scikit-image 的 SSIM 进行感知对比。"""
        from skimage.metrics import structural_similarity as ssim
        from skimage import io, img_as_float
        import numpy as np

        baseline_img = img_as_float(io.imread(str(baseline_path)))
        current_img = img_as_float(io.imread(str(current_path)))

        # 尺寸不匹配
        if baseline_img.shape != current_img.shape:
            # detail 透出完整 shape（含通道数）：HxW 相同但通道数不同（如基线
            # PNG 带 alpha 4 通道、当前截图 3 通道）时仅拼宽高会显示两侧完全
            # 相同的尺寸，自相矛盾的证据会误导 judge 与人工核验
            def _shape_desc(arr) -> str:
                desc = f"{arr.shape[1]}x{arr.shape[0]}"
                if arr.ndim == 3:
                    desc += f"x{arr.shape[2]}"
                return desc

            return [
                self._size_mismatch_result(
                    baseline_name,
                    scenario_id,
                    (
                        f"尺寸不匹配: "
                        f"baseline={_shape_desc(baseline_img)}, "
                        f"current={_shape_desc(current_img)}"
                    ),
                )
            ]

        # 计算 channel-by-channel SSIM；2D 灰度图（无第 3 通道）不传
        # channel_axis——skimage 对 2D 数组硬传 channel_axis=2 会抛
        # ValueError，被 _compare_once 的 except Exception 兜成「截图读取/
        # 解码失败」的泛化 error 文案，与真实解码失败不可区分。形状相等
        # 已在上方保证两侧 ndim 一致，按任一侧分派即可。
        ssim_kwargs = {"channel_axis": 2} if baseline_img.ndim == 3 else {}
        score = float(
            ssim(
                baseline_img,
                current_img,
                data_range=1.0,
                **ssim_kwargs,
            )
        )

        # 生成差异图（diff_path 缺省时写标准路径；重拍轮传入轮次命名路径，
        # 见 compare() 重拍循环注释）
        if diff_path is None:
            diff_path = output_dir / f"{scenario_id}_diff.png"
        diff_img = (np.abs(baseline_img - current_img) * 255).astype(np.uint8)
        io.imsave(str(diff_path), diff_img)

        # 判定
        if score >= self.SSIM_PASS:
            status = "pass"
        elif score >= self.SSIM_WARN:
            status = "warning"
        else:
            status = "diff_detected"

        return [
            {
                "baseline": baseline_name,
                "status": status,
                "ssim": score,
                "pass": status == "pass",
                "threshold_pass": self.SSIM_PASS,
                "threshold_warn": self.SSIM_WARN,
                "diff_image": str(diff_path),
                "current_image": str(current_path),
                "baseline_image": str(baseline_path),
                "scenario_id": scenario_id,
            }
        ]

    # ── 降级方案：像素对比 ──────────────────────────────────────

    def _pixel_fallback_compare(
        self,
        baseline_path: Path,
        current_path: Path,
        baseline_name: str,
        scenario_id: str,
        diff_path: Optional[Path] = None,
    ) -> list[dict]:
        """降级方案：简单的像素百分比差异。

        使用 PIL，无额外依赖。容忍 10 个像素值的着色差异。
        """
        try:
            from PIL import Image
        except ImportError:
            return [self._skipped_result(
                baseline_name, scenario_id, "PIL 不可用，无法进行像素对比，跳过"
            )]
        try:
            import numpy as np
        except ImportError:
            return [self._skipped_result(
                baseline_name, scenario_id, "numpy 不可用，无法进行像素对比，跳过"
            )]

        with Image.open(baseline_path) as base_src:
            baseline = base_src.convert("RGB")
        with Image.open(current_path) as cur_src:
            current = cur_src.convert("RGB")

        if baseline.size != current.size:
            return [
                self._size_mismatch_result(
                    baseline_name,
                    scenario_id,
                    (
                        f"尺寸不匹配: "
                        f"baseline={baseline.size[0]}x{baseline.size[1]}, "
                        f"current={current.size[0]}x{current.size[1]}"
                    ),
                )
            ]

        b_arr = np.array(baseline)
        c_arr = np.array(current)

        # 容忍10像素值的着色差异（掩码归约到像素级：(H,W,3) 逐通道比较经
        # any(axis=2) 收敛为 (H,W)，否则布尔索引赋值 [255,0,0] 无法广播）
        diff_mask = (np.abs(b_arr.astype(int) - c_arr.astype(int)) > 10).any(axis=2)
        diff_pixels = int(diff_mask.sum())
        total_pixels = int(b_arr.shape[0] * b_arr.shape[1])
        if total_pixels == 0:
            # 0 像素图（0x0）除零：ZeroDivisionError 属 Exception，会被
            # _compare_once 的 except Exception 笼统兜底接住（不击穿对比轮），
            # 但 detail 只会归因为「截图读取/解码失败」的泛化文案；提前返回
            # 带专属 detail 的同型结构化 error 结果，保住 0 像素归因信息
            return [
                {
                    "baseline": baseline_name,
                    "status": "error",
                    "ssim": None,
                    "pass": False,
                    "detail": "基线为 0 像素图，无法计算像素差异比",
                    "scenario_id": scenario_id,
                }
            ]
        diff_ratio = diff_pixels / total_pixels

        # 生成差异图（diff_path 缺省时写标准路径；重拍轮传入轮次命名路径，
        # 见 compare() 重拍循环注释）
        if diff_path is None:
            diff_path = self.base_dir / "screenshots" / f"{scenario_id}_diff.png"
        diff_img = np.zeros_like(b_arr)
        diff_img[diff_mask] = [255, 0, 0]  # 差异像素标红
        Image.fromarray(diff_img).save(str(diff_path))

        if diff_ratio < self.PIXEL_DIFF_PASS:
            status = "pass"
        elif diff_ratio < self.PIXEL_DIFF_WARN:
            status = "warning"
        else:
            status = "diff_detected"

        return [
            {
                "baseline": baseline_name,
                "status": status,
                "pixel_diff_ratio": diff_ratio,
                "diff_pixels": diff_pixels,
                "total_pixels": total_pixels,
                "pass": status == "pass",
                "threshold_pass": self.PIXEL_DIFF_PASS,
                "threshold_warn": self.PIXEL_DIFF_WARN,
                "diff_image": str(diff_path),
                "current_image": str(current_path),
                "baseline_image": str(baseline_path),
                "scenario_id": scenario_id,
                "note": "使用像素对比降级方案（安装 scikit-image 可获得更准确的SSIM对比）",
            }
        ]
