"""
screenshot_lab.py — 截图健全性算法标签（screenshot-evidence-labeling）

设计依据：design.md D1 / spec: screenshot-evidence-labeling。

职责：
  - 对落盘截图做像素级健全性判定（纯算法，不依赖 LLM/多模态能力）
  - 产出结构化标签（blank_screenshot / low_contrast + 量化指标）
  - 判定自身异常时返回空标签并记 warning，绝不抛出（不阻断截图主流程）

阈值集中为模块常量，便于调参。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

# ── 阈值常量 ───────────────────────────────────────────────────
# 主色占比阈值：> 99% 像素属于同一颜色 → 纯色图（blank_screenshot 标签）
# 纯色判定只看主色占比，不以通道值 std 设门槛：std 按跨 RGB 通道展开的
# 全部通道值计算，灰阶纯色（纯白/纯黑/灰）std=0 固然可命中，但饱和色纯色
# 图跨通道展开 std 虚高（整屏 (0,128,0) ≈ 0.24、整屏 (0,80,255) ≈ 0.42），
# 按 std 判定会漏判渲染失败/伪造证据中常见的整屏单色形态
BLANK_DOMINANT_COLOR_PCT = 0.99

# 低对比度阈值（对齐 skimage exposure.is_low_contrast 的 int8 口径）
# skimage 默认 low_contrast_limit=0.4（对应直方图累积范围占比）
# 此处用像素值范围 / std 近似：std < 0.08 且未命中纯色判定即视为低对比度
# （std 很低但主色占比未过线的画面，如 ~98% 单色图，同样归入此标签）
LOW_CONTRAST_STD_UPPER = 0.08

# 低对比度放宽上限（场景感知阈值，evo-visual-low-contrast-gate R1 极性纠偏
# ——admin add-pinned-tabs-bar 2026-12-15）：
# low_contrast 判定方向是 std < 上限（低对比=画面平坦=无断言价值）。R1 曾把
# 本档取 0.095（>缺省 0.08），方向弄反：对声明场景反而把 [0.08, 0.095) 新增
# 划入拒绝带，天然稀疏页面（std 低于两档阈值）永远无法建立基线——实证
# add-pinned-tabs-bar/ptb-empty-state-hint-line 连续 2 轮 baseline_rejected
# （10 张证据截图跨 2 天 5 轮 pixel_std 0.0707-0.0753、dominant_color_pct
# ~0.76，首截与门内复测指标逐位一致=确定性真实渲染，4 条功能断言全过）。
# 纠偏后语义：声明场景把拒绝带上界从 0.08 下压到 0.05，落在实证天然稀疏带
# （R1 三例豁免握手家族 0.06-0.094、本例 0.070-0.075）之下，整带放行；
# 真空白（std≈0，主色占比分支先行接住）与近空白污染（std 0.01-0.04）仍在
# 拒绝带内，防污染保护不缩窄。
# 维护线索（item 0539fed5b11a 演化）：调档前先对豁免家族重新做天然 std
# 分位统计取证，勿凭单例调档；若出现天然 std < 0.05 的真实稀疏页面族群，
# 再按实证下压本档。
LOW_CONTRAST_STD_UPPER_RELAXED = 0.05

# 场景感知放宽的声明性子串（大小写不敏感）：
#   - empty-state / empty_state：空态类场景天然低对比。empty 必须以复合词
#     形态命中：裸 "empty" 子串会误命中 form-not-empty-validation、
#     non_empty_submit 等仅词面含该词的普通场景，拒绝带被误下压到 0.05，
#     std 0.05-0.08 的污染画面绕过 blank/low_contrast 拒绝固化门
#   - zero-state / zero_state：零状态场景天然低对比
#   - empty-placeholder / placeholder-state（item 800cbfec8147）：占位类
#     复合词形态。placeholder 必须以复合词命中——裸 "placeholder" 子串会
#     误命中 placeholder-attribute-validation、input_placeholder_style 等
#     占位符交互/样式验证的普通场景（画面正常渲染，并不天然低对比），与
#     empty 的复合词防御标准一致；仓库内暂无实证的 placeholder 豁免家族
#     （R1 提案声明无实证背书），复合词形态是防御性默认，出现真实豁免
#     家族时再按实证名登记
#   - low-contrast / low_contrast：场景 id 显式声明低对比的保留标记
#     （复用同一子串匹配，不新增场景 schema 字段）
# 连字符与下划线两种命名形态均在列，覆盖净化前后（safe_component 保连字符）
# 的场景 id。
LOW_CONTRAST_SCENARIO_MARKERS = (
    "empty-state",
    "empty_state",
    "empty-placeholder",
    "empty_placeholder",
    "placeholder-state",
    "placeholder_state",
    "zero-state",
    "zero_state",
    "low-contrast",
    "low_contrast",
)


def is_low_contrast_declared_scenario(name: Any) -> bool:
    """场景名是否声明了低对比（命中声明性子串，大小写不敏感）。

    非 str（None/异常上下文）按未声明处理，回退缺省上限。
    """
    if not isinstance(name, str):
        return False
    lowered = name.lower()
    return any(marker in lowered for marker in LOW_CONTRAST_SCENARIO_MARKERS)


def low_contrast_upper_for_scenario(name: Any) -> float:
    """按场景名计算 low_contrast 判定的 std 上限（拒绝带 [0, 上限)）。

    声明性场景名（empty-state/empty_state、empty-placeholder/
    empty_placeholder、placeholder-state/placeholder_state、
    zero-state/zero_state、low-contrast/low_contrast 子串，大小写不敏感，
    empty 与 placeholder
    均要求复合词形态）用放宽上限（拒绝带上界下压到天然稀疏带之下），
    其余场景（含无场景上下文）维持缺省 0.08 行为不变。
    """
    if is_low_contrast_declared_scenario(name):
        return LOW_CONTRAST_STD_UPPER_RELAXED
    return LOW_CONTRAST_STD_UPPER

logger = logging.getLogger("fenixd.verify_engine.screenshot_lab")


def classify_screenshot(
    path: str | Path,
    *,
    blank_dominant_pct: float = BLANK_DOMINANT_COLOR_PCT,
    low_contrast_upper: float = LOW_CONTRAST_STD_UPPER,
) -> dict[str, Any]:
    """对截图做健全性判定，返回结构化标签字典。

    标签规则：
      - blank_screenshot: 主色占比 > blank_dominant_pct（纯色图判定，
        涵盖灰阶与饱和色纯色；不设通道值 std 门槛——饱和色纯色图跨通道
        展开 std 虚高，按 std 判定会漏判，见 BLANK_DOMINANT_COLOR_PCT 注释）
      - low_contrast: std < low_contrast_upper 且未命中 blank_screenshot
        （边界：std 已低于低对比上限但主色占比未过 blank_dominant_pct
        的画面，如 ~98% 单色图，同样归入 low_contrast）
      - 无标签: 正常截图（消费方以「缺标签」为正常态，向后兼容）

    Args:
        path: 截图 PNG 文件路径
        blank_dominant_pct: 纯色判定的主色占比下限
        low_contrast_upper: 低对比度判定的 std 上限

    Returns:
        dict: 标签字典，可能含 blank_screenshot / low_contrast 标签（bool），
              及量化指标（pixel_std, dominant_color_pct, width, height）；
              正常截图两键皆缺（消费方以「缺标签」为正常态）；
              判定异常时返回空 dict。
    """
    try:
        return _classify_impl(
            path,
            blank_dominant_pct,
            low_contrast_upper,
        )
    except Exception as e:
        logger.warning(
            "screenshot_lab: 截图健全性判定失败（跳过标签，截图照常落盘）: "
            f"{type(e).__name__}: {e}",
        )
        return {}


def _classify_impl(
    path: str | Path,
    blank_dominant_pct: float,
    low_contrast_upper: float,
) -> dict[str, Any]:
    """classify_screenshot 的内部实现（异常由调用方 try/except 捕获）。"""
    import numpy as np
    from PIL import Image

    with Image.open(str(path)) as src:
        img = src.convert("RGB")
    width, height = img.size
    raw = np.asarray(img, dtype=np.uint8)  # shape: (H, W, 3), range [0, 255]

    # 像素标准差（全局，跨 RGB 通道）。
    # 不再把全图无条件展开为 float64（4K 视口约 199MB 瞬时峰值，此前的
    # 采样保护只覆盖主色统计路径）：保留 uint8 原始数组，分块以 float64
    # 累加、两遍算法（先均值后方差）计算，数值语义与 np.std(ddof=0)
    # 一致（仅求和顺序存在 float64 尾数量级差异），中间块恒为 chunk_size
    flat_vals = raw.reshape(-1)
    chunk_size = 1_000_000
    total = 0.0
    for start in range(0, flat_vals.size, chunk_size):
        block = flat_vals[start:start + chunk_size].astype(np.float64)
        total += float(block.sum())
    mean = total / flat_vals.size
    sq_total = 0.0
    for start in range(0, flat_vals.size, chunk_size):
        block = flat_vals[start:start + chunk_size].astype(np.float64)
        block -= mean
        sq_total += float(np.dot(block, block))
    pixel_std = float((sq_total / flat_vals.size) ** 0.5 / 255.0)

    # 主色占比：统计最常见像素值（RGB 三元组）的出现比例
    # 将每个像素展平为单个 "颜色 token"，统计频次
    flat = raw.reshape(-1, 3)
    # 用 numpy unique 按行统计；为避免 OOM 对超大图采样
    max_samples = 500_000
    if flat.shape[0] > max_samples:
        rng = np.random.default_rng(42)
        indices = rng.choice(flat.shape[0], size=max_samples, replace=False)
        flat = flat[indices]
    # 按行 hash 统计唯一值出现次数
    # PIL RGBA→RGB 已确保 3 通道；将 RGB 拼成单个 int 以便 unique
    color_tokens = (
        flat[:, 0].astype(np.uint32) << 16
        | flat[:, 1].astype(np.uint32) << 8
        | flat[:, 2].astype(np.uint32)
    )
    unique, counts = np.unique(color_tokens, return_counts=True)
    dominant_count = int(counts.max())
    dominant_color_pct = dominant_count / len(color_tokens)

    # 判定
    labels: dict[str, Any] = {
        "pixel_std": round(pixel_std, 6),
        "dominant_color_pct": round(dominant_color_pct, 6),
        "width": width,
        "height": height,
    }

    if dominant_color_pct > blank_dominant_pct:
        # 主色占比过线即独立判定纯色图，不以通道值 std 一票否决：
        # 饱和色纯色图跨通道展开 std 虚高（如整屏 (0,128,0) ≈ 0.24），
        # 按 std 判定会漏判整屏单色这类渲染失败/伪造证据形态
        labels["blank_screenshot"] = True
    elif pixel_std < low_contrast_upper:
        # 未命中纯色判定（含 std 很低但主色占比未过线）且 std 低于低对比上限
        labels["low_contrast"] = True
    # else: 无标签（正常截图）

    return labels
