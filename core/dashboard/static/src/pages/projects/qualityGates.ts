// 质量门禁渲染语义映射（add-quality-gates-visibility 任务 4.2/4.3）。
// 文案经 useIntl（i18n 修复轮 batch-P：本文件静态中文文案迁 i18n 目录）。
//
// node:test 原生 type-stripping 只能加载 .ts 不能加载 .tsx，六态→渲染语义的
// 映射判断抽到此纯函数模块（零运行时 import，node 与 Vite 双端可直接加载），
// detail.tsx 只做 JSX 套用；qualityGates.test.mjs 直接对本模块断言。
//
// i18n 注记（batch-P）：本模块不产出展示文案，gateSuffix/ocrJoinNote 只返回
// intl 目录键（'projects.qualityGates.*'），展示文案由消费方（detail.tsx /
// SpecTimeline.tsx）经 useIntl().formatMessage 解析。quality-gates-i18n 起后端
// 框架组装的门名/归因随 zh 文本一并下发 i18n 结构（desc_key / detail_i18n），
// 本模块 renderGateI18n 以注入的 fmt 按界面语言渲染（fmt 由消费方包
// useIntl，模块自身仍零运行时依赖；类型仅 type-import，擦除后无依赖）。
//
// 六态渲染语义（spec 任务 4.2 固化；2026-09-24 删除线视觉退役——已勾选黑色、
// 未勾选灰色）：
//   passed   勾选
//   failed   红色文字 + detail 归因辅助文案
//   running  「进行中」标识
//   pending  灰色
//   skipped  勾选 +「不适用」标识
//   unknown  「无记录」灰色
//
// 配色口径注记（code-review item f75679cd1b28）：gateTextColor 返回的 #cf1322 /
// #999 为有意豁免的浅色常量，非遗漏——本模块零 import 供 node type-stripping
// 直载，不能引 antd theme token；且 qualityGates.test.mjs 已把这三个返回值
// （#cf1322 / #999 / undefined）逐值钉为模块契约，改「语义档位 + 调用方映射」
// 须同步改该测试，超出本文件单方可变更范围（同 progressPhase.ts 头部豁免注记口径）。

import type { GateI18nNode } from '@/services/dashboard';

export type GateItem = {
  id: string;
  desc: string;
  /** 门名前端目录键（后端 desc_key）；有则按界面语言渲染，缺省回退 zh desc */
  desc_key?: string;
  status: string;
  detail?: string;
  /** 框架模板组装 detail 的 i18n 结构（后端 detail_i18n）；缺省 = detail 为自由文本 */
  detail_i18n?: GateI18nNode;
};

/** 目录文案求值函数（消费方注入 useIntl().formatMessage 的薄包装，本模块零 import） */
export type GateMessageFmt = (id: string, values?: Record<string, GateI18nNode>) => string;

// items 容错归一：非数组 → 空数组；项非对象剔除；缺字段补默认值——未知
// gate-id / 异常形状不崩（任务 4.3），渲染前统一过此归一。
export function normalizeGateItems(items: unknown): GateItem[] {
  if (!Array.isArray(items)) return [];
  return items
    .filter((it): it is Record<string, unknown> => !!it && typeof it === 'object')
    .map((it) => {
      const id = it.id != null ? String(it.id) : '';
      return {
        id,
        desc: it.desc != null ? String(it.desc) : id,
        ...(typeof it.desc_key === 'string' && it.desc_key ? { desc_key: it.desc_key } : {}),
        status: it.status != null ? String(it.status) : 'unknown',
        ...(it.detail != null ? { detail: String(it.detail) } : {}),
        ...(isGateI18nStructure(it.detail_i18n) ? { detail_i18n: it.detail_i18n } : {}),
      };
    });
}

// ── i18n 结构渲染（quality-gates-i18n）──────────────────────────────────
// 后端框架组装文案随 zh 文本一并下发结构（载荷跨客户端共享 + SSE 广播无请求语境），
// 前端按自身界面语言渲染；自由文本（落盘归因原文）原样透传不翻译。

/** 结构形态防御：非 string/number 的节点须是 {key} 或 {join} 形态，否则视为无结构 */
export function isGateI18nNode(v: unknown): v is GateI18nNode {
  if (typeof v === 'string' || typeof v === 'number') return true;
  return isGateI18nStructure(v);
}

/** 目录结构形态（{key} / {join}）：detail_i18n / desc 类顶层字段只接受结构——
 *  自由文本走 detail 原文透传，不以 detail_i18n 裸串重复承载 */
export function isGateI18nStructure(v: unknown): v is { key: string; params?: Record<string, GateI18nNode> } | { join: GateI18nNode[]; sep: 'comma' | 'enum' } {
  if (!v || typeof v !== 'object') return false;
  const n = v as Record<string, unknown>;
  if (Array.isArray(n.join)) return true;
  return typeof n.key === 'string' && n.key.length > 0;
}

/** 节点渲染：目录文案经 fmt 求值、参数递归渲染、join 以分隔符目录键拼接并丢弃空串 */
export function renderGateI18n(node: GateI18nNode | null | undefined, fmt: GateMessageFmt): string {
  if (node === null || node === undefined) return '';
  if (typeof node === 'number') return String(node);
  if (typeof node === 'string') return node;
  // 嵌套形状复检（code-review item 772347b42ed3）：normalizeGateItems 的结构校验
  // 只验 detail_i18n 外壳，join 元素 / params 值等子节点须在此逐层复检——既非
  // {key} 也非 {join} 形态的畸形节点返回空串跳过，不让异常载荷穿透到 fmt 使渲染中断
  if (!isGateI18nStructure(node)) return '';
  // join 分发保持单条件 'join' in node（复合条件会破坏 TS 联合类型收窄）；
  // join 非数组的畸形形态直接空串跳过（{join:'x', key:'a'} 已被上方结构复检拒绝，
  // 此处双保险防数组方法误调崩溃）
  if ('join' in node) {
    if (!Array.isArray(node.join)) return '';
    const sepId = node.sep === 'enum' ? 'common.sep.enum' : 'common.sep.comma';
    const sep = fmt(sepId);
    return node.join.map((p) => renderGateI18n(p, fmt)).filter((s) => s !== '').join(sep);
  }
  // key 兜底：结构校验已保证走到此分支的 key 为非空 string，此处双保险防
  // 校验与分发逻辑漂移时以 undefined 调 fmt 抛错中断 detail 渲染
  if (!node.key) return '';
  const values: Record<string, GateI18nNode> = {};
  for (const [k, v] of Object.entries(node.params ?? {})) values[k] = renderGateI18n(v, fmt) as GateI18nNode;
  return fmt(node.key, values);
}

/** 门名：有目录键按界面语言渲染，否则回退后端 zh desc（旧后端/未知 gate-id） */
export function gateDesc(item: GateItem, fmt: GateMessageFmt): string {
  return item.desc_key ? fmt(item.desc_key) : item.desc;
}

/** detail 的结构（框架模板组装时非空）；自由文本归因返回 null（消费方透传 detail） */
export function gateDetailI18n(item: GateItem): GateI18nNode | null {
  return item.detail_i18n ?? null;
}

// 计入完成度的两态：passed 与 skipped（不适用=已了结；后端 done 同口径含 skipped）
export function gateCounted(item: GateItem): boolean {
  return item.status === 'passed' || item.status === 'skipped';
}

// 勾选框视觉：passed 与 skipped 都勾（skipped 勾选表示该门已了结而非通过，
// 以「不适用」后缀区分）
export function gateChecked(item: GateItem): boolean {
  return gateCounted(item);
}

// 文字颜色：failed 红、pending/unknown 灰、其余默认
export function gateTextColor(item: GateItem): string | undefined {
  if (item.status === 'failed') return '#cf1322';
  if (item.status === 'pending' || item.status === 'unknown') return '#999';
  return undefined;
}

// 状态后缀标识：running/skipped/unknown 各有文案，其余空串。
// 返回值为 intl 目录键（非展示文案），消费方 formatMessage 解析（batch-P）
export function gateSuffix(item: GateItem): string {
  if (item.status === 'running') return 'projects.qualityGates.suffixRunning';
  if (item.status === 'skipped') return 'projects.qualityGates.suffixSkipped';
  if (item.status === 'unknown') return 'projects.qualityGates.suffixUnknown';
  return '';
}

// 辅助文案：detail 透传（failed 归因原文 / passed 通过失败计数 / skipped 不适用
// reason）；running 不渲染——其状态由「进行中」后缀承载，detail 为同义文案
export function gateDetailText(item: GateItem): string {
  if (item.status === 'running') return '';
  return item.detail || '';
}

// Card 渲染条件（任务 4.2）：drafted/ready 且无门禁文件 → 不渲染本 Card；
// 其余状态恒渲染（文件不可见时由调用方直接渲染「暂无质量门禁记录」空态文案）
export function shouldRenderGatesCard(
  status: string | null | undefined,
  exists: boolean,
): boolean {
  if (!exists && (status === 'drafted' || status === 'ready')) return false;
  return true;
}

// testing 停等注记（add-timeline-ocr-lane-visibility 任务 2.1）：时间轴最新
// 「→ testing」状态节点在 ocr 门（gate id code-review）状态为 running 时附注记；
// 其余状态（pending/skipped/completed/unknown/无记录/缺失）→ null（前端零渲染，
// 历史节点不携带与当前无关的进行时语义）。参数可选：时间轴条目来自无类型
// API 边界，status 缺省必须被容忍（调用方直传 item.ocr_gate?.status 无需预规范化）。
// 返回值为 intl 目录键（非展示文案），消费方 formatMessage 解析（batch-P）
export function ocrJoinNote(status?: string): string | null {
  if (status === 'running') return 'projects.qualityGates.ocrJoinNote';
  return null;
}
