// 文案经 useIntl（i18n 修复轮 batch-P：本文件静态中文文案迁 i18n 目录）。
// 模块级映射/纯函数存 intl id，渲染期经 getIntl() 解析（t() 助手：极端早
// 调用回退 zh 目录不抛错，utils/format.ts 先例）。
import { PageContainer } from '@ant-design/pro-components';
import { PageTitleBar } from '@/components/PageTitleBar';
// 跨页 Bento 色值单源（theme.ts；item b4f39b38d814 上收）
// dashboard-dark-theme 4.2：theme.ts 常量消费改引 global.less 主题 CSS 变量
// （值源 theme.ts 档位镜像：浅档与原字面值逐字节一致、深档=D2 映射；var()
// 形态使切档零 React 参与即时生效，同名局部常量保持既有消费点字面不变）。
const OV_HAIRLINE = 'var(--fenix-hairline)';
const OV_TEXT_TERTIARY = 'var(--fenix-ov-text-tertiary)';
import { Alert, App, Badge, Button, Card, Collapse, Descriptions, Dropdown, Empty, Image, Input, Modal, Popconfirm, Popover, Select, Space, Spin, Tabs, Tag, theme, Tooltip, Typography } from 'antd';
import { CloseOutlined, DownOutlined, ExclamationCircleFilled, InfoCircleFilled } from '@ant-design/icons';
import { DshNewSessionButton } from '@/components/DshNewSessionButton';
import { useCallback, useEffect, useRef, useState } from 'react';
import { getIntl, history, useParams, useLocation, useIntl } from '@umijs/max';
import { isEnLocale } from '@/utils/format';
import zhCN from '../../locales/zh-CN';

// 模块级文案解析（i18n 修复轮 batch-P）：渲染期经 getIntl()；极端早调用
//（模块顶属纯函数在 React 树外被调用）回退 zh 目录不抛错（utils/format.ts
// 第 8-18 行注释先例）。禁止模块顶层求值译文。
const t = (id: string, values?: Record<string, unknown>): string => {
  try {
    return getIntl().formatMessage({ id }, values);
  } catch {
    return (zhCN as Record<string, string>)[id] ?? id;
  }
};
import dayjs from 'dayjs';
import Markdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { blockedPhaseMeta, clearSpecError, getAlerts, getConfig, getHookAudit, getPlaygroupSummary, getSpecDetail, getSpecs, markAlertHandled, saveConfig, triggerIntegrationVerify } from '@/services/dashboard';
// SSE 单源连接共享 hook（样板收敛 code-review item 97a49df83a67）：连接管理
// / 解析守卫 / 卸载 close 移交单源，本页只留事件分发与节流/心跳
import { useStreamEvents } from '@/hooks/useStreamEvents';
import type { AlertItem, ConfigData, HookAuditRecord, HookConfig, HooksConfig, IvRound, SpecDetail, SpecSummary } from '@/services/dashboard';
// 「重拉基底 + hooks 段整体替换」与设置页 HooksPanel 共用单源
// （code-review item 7add07b1e0e8）
import { saveHooksSection } from '@/services/hooksSection';
import HookManager from '@/components/HookManager';
import { markdownComponents } from '@/components/markdown-shared';
import SpecDocModal from './components/SpecDocModal';
import type { DocType } from './components/SpecDocModal';
// 「快速/完整模式」标记单源（code-review item 504cf2d4b647）：标题旁标记与
// SPEC 切换列表的执行模式列共用，判据/文案/配色与列表页同源
import { ModeTag } from './components/ModeTag';
import RunRecordModal from './components/RunRecordModal';
// 集成验证轮次实况弹窗（add-integration-verify 4.2；时间轴节点点击打开）
import IntegrationVerifyModal from './components/IntegrationVerifyModal';
import RunCancelModal from './components/RunCancelModal';
// 运行时间轴渲染编排抽至独立子组件（code-review item fa5ce9f79354）；formatUsd
// 随时间轴 helper 迁入该文件（本页头部信息区/降级注记仍消费，回导入避免重复实现）
import SpecTimeline, { formatUsd } from './components/SpecTimeline';
// 「任务进度」同款进度条控件 2026-09-23 抽出共享（CodeFixProgressCard 复用），原内联定义已删
import ProgressBarTile from './components/ProgressBarTile';
import { ivFlavorOptions as deriveIvFlavorOptions, selectIvFlavor } from '@/utils/ivFlavor';
import { ivFlavorLabelKey } from '@/utils/ivViewerKind';
// 「壳先出、数据后填」共用骨架预设（add-dashboard-shell-first-loading 1.1/3.1）：
// detail===null 时顶部卡槽/页签体的静态占位单源
import { PageSkeletonCards, PageSkeletonDescriptions, PageSkeletonTableRows, PageSkeletonTimeline } from '@/components/PageSkeleton';
// 快速切换下拉按项目缓存（add-dashboard-shell-first-loading 1.2/3.2）：首次展开
// 按需拉取的 stale-while-revalidate 缓存单源
import { getSpecSwitchCache, isSpecSwitchCacheStale, setSpecSwitchCache } from './specSwitchCache';
import { OutlinedTag } from '@/components/StatusTag';
import { useIsMobile } from '@/hooks/useIsMobile';
// 告警裁决交互共享 hook + 执行按钮（与 overview AlertBanner 同源，
// code-review item f86171cc149d）
import { AlertAdjudicationExec, AlertPayloadEditor, payloadNeedsEditor, useAlertAdjudication } from '@/hooks/useAlertAdjudication';
// 告警严重度标签/配色走告警展示单源（code-review item a6db9e33af09：本地副本
// 缺 warning 键与单源漂移，warning 告警在本页误渲染灰色标签）
import { SEV_COLOR, SEV_LABEL } from '@/components/alert-shared';
// 时长格式化与列表页「耗时」列共用单源（code-review item f8307715a795：
// 两页逐行重复实现抽公共模块，本页不再在组件体内每渲染重建）
import { fmtDuration } from '@/utils/duration';
import { requestHostNewSession } from '@/utils/embedBridge';
import { isEmbedMode, withApiBase } from '@/utils/embedMount';
// 刷新/心跳节奏常量与列表页共用单源（code-review item 73395d34f3de）
import { HEARTBEAT_MS, REFRESH_THROTTLE_MS } from '@/utils/refreshPolicy';
import { fmtEvidence } from '@/utils/evidence';
import { fetchProposalWhy } from '@/utils/proposalWhy';
// SPEC 双语标题选择单源（add-locale-driven-artifacts-and-titles 4.2）
import { pickSpecTitle } from '@/utils/specTitle';
import { fmtInputTokens, fmtMillions } from '@/utils/tokens';
// add-quality-gates-visibility：六态渲染语义映射抽到纯函数模块（node:test 可
// 加载 .ts），本文件只做 JSX 套用
import {
  gateChecked,
  gateDesc,
  gateDetailI18n,
  gateDetailText,
  gateSuffix,
  gateTextColor,
  normalizeGateItems,
  renderGateI18n,
  shouldRenderGatesCard,
  type GateMessageFmt,
} from './qualityGates';

// 测试截图 URL 单源（code-review item 53b349d82505）：本页四处拼接收敛于此，
// 前缀如需调整（加子路径/签名参数）只改这一处。返回值经 withApiBase 前缀化
// 单源（embed-mount 域规则：后端下发 URL 一律经唯一单点拼接）——本产物是
// <img src> 直连后端（不经 fetch），嵌入态（apiBase=/fenix-dashboard/ 反代）
// 不加前缀会以根相对形态打到宿主根路径 → 宿主 404 裂图（2026-12-04 用户
// 报告「测试截图无法显示」的根因；help 图片 / architectureDiagramUrl /
// project-files raw 同先例）。缺省（独立访问）恒等，逐字节不变。
const screenshotUrl = (project: string, spec: string, file: string) =>
  withApiBase(
    `/screenshots/${encodeURIComponent(project)}/${encodeURIComponent(spec)}/${encodeURIComponent(file)}`,
  );

// remarkPlugins 提为模块级常量（code-review item 25305c3b66d9，比照 SpecDocModal
// SPEC_DOC_REMARK_PLUGINS 先例）：验证结论/任务背景描述两处 Markdown 共用同一
// 数组标识，避免 SSE 驱动的高频重渲染每帧重建数组触发整篇重新 parse
const DETAIL_REMARK_PLUGINS = [remarkGfm];

// ── Bento 色值（2026-11-06 用户指令：顶栈卡片对齐 v2 磁贴 + 任务清单改 v2
// 行渲染；色值取自当日的 v2 域 token 表——该域 2026-11-07 已退役，此处值为
// 独立存量）。卡片皮肤与勾选块样式镜像在 global.less `.spec-bento-card` /
// `.ov-task-check` / `.ov-mono`（圆角固定 12px，DESIGN.md 通用条款）。
// 任务编号链接色：原硬编码浅档 #4176e6 在深档卡底对比度不足（code-review
// item a3d683e5e151），比照 OV_HAIRLINE 同款修法改引 global.less 主题 CSS
// 变量 `--fenix-link`（DSH_LINK 档位镜像单源，与 list.tsx / ChainPanel 等页
// 常量别名形态一致；浅档 #4176e6 逐字节不变、深档 #7aaaff 更亮一档）。
const OV_LINK = 'var(--fenix-link)';
// 任务条目描述文字（2001 行）深档不可读原地修复（2026-11-25 用户验收）：原
// 硬编码 #475569（浅档台账次级文字）在深档 #232324 卡底同色系近隐——改消费
// global.less `--fenix-ov-text-secondary` CSS 变量（浅档 #475569 逐字节不变，
// 深档 #cfd3d6=任务分组标题同族灰，global.less 深档块已有定义）。
// OV_HAIRLINE / OV_TEXT_TERTIARY 上收 @/theme 跨页单源（item b4f39b38d814，
// 与 list.tsx / overview/ProjectTable.tsx 共用）；OV_LINK 为本页独用，已随
// item a3d683e5e151 一并改引主题 CSS 变量（见上）。

// 与 v2 static/app.js renderVerdict 保持同一判定逻辑：
// parse_verdict 的 status 串自带 emoji 前缀（如 "❌ 未通过（Bug Found）"），先剥离再判定，
// 避免与 AntD Tag 的配色语义重复；产品Bug>0 → error，环境问题>0 → warning，其余 → success。
const VERDICT_EMOJI_RE = /^[\s\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}\u{2190}-\u{21FF}\u{2B00}-\u{2BFF}\u{FE0F}\u{2705}\u{274C}\u{26A0}]+/u;

function verdictTone(v: NonNullable<SpecDetail['verdict']>): { color: 'success' | 'warning' | 'error'; label: string } {
  const s = v.summary || {};
  const num = (x: string | null | undefined) => parseInt(x || '', 10) || 0;
  const status = (v.status || '').replace(VERDICT_EMOJI_RE, '');
  if (num(s.product_bugs) > 0 || /未通过|Bug Found|失败/.test(status)) {
    return { color: 'error', label: t('projects.detail.verdict.failed') };
  }
  if (num(s.env_issues) > 0 || /环境|无法验证|不可达|unreachable/i.test(status)) {
    return { color: 'warning', label: t('projects.detail.verdict.envDivergence') };
  }
  return { color: 'success', label: t('projects.detail.verdict.passed') };
}

// i18n 修复轮 batch-P：值存 intl id（projects.detail.count.*），消费处解析
const VERDICT_COUNTS: Array<[keyof NonNullable<SpecDetail['verdict']>['summary'] & string, string]> = [
  ['passed', 'projects.detail.count.passed'],
  ['failed', 'projects.detail.count.failed'],
  ['errors', 'projects.detail.count.errors'],
  ['product_bugs', 'projects.detail.count.productBugs'],
  ['env_issues', 'projects.detail.count.envIssues'],
];

// 断言类型标签（对齐 core/verify_engine/scenarios.py 三套词表；未收录值原样显示）。
// i18n 修复轮 batch-P：存 intl id（projects.detail.assertType.*），消费处经 t() 解析
const ASSERTION_LABELS: Record<string, string> = {
  // web（18 种）
  element_visible: 'projects.detail.assertType.elementVisible',
  element_count: 'projects.detail.assertType.elementCount',
  element_not_exist: 'projects.detail.assertType.elementNotExist',
  element_focused: 'projects.detail.assertType.elementFocused',
  element_enabled: 'projects.detail.assertType.elementEnabled',
  no_click_interception: 'projects.detail.assertType.noClickInterception',
  no_overlap: 'projects.detail.assertType.noOverlap',
  in_viewport: 'projects.detail.assertType.inViewport',
  z_index_order: 'projects.detail.assertType.zIndexOrder',
  text_match: 'projects.detail.assertType.textMatch',
  text_contains: 'projects.detail.assertType.textContains',
  attribute_match: 'projects.detail.assertType.attributeMatch',
  no_console_error: 'projects.detail.assertType.noConsoleError',
  no_network_error: 'projects.detail.assertType.noNetworkError',
  no_auth_error: 'projects.detail.assertType.noAuthError',
  dom_structure: 'projects.detail.assertType.domStructure',
  no_overflow: 'projects.detail.assertType.noOverflow',
  alignment: 'projects.detail.assertType.alignment',
  // cli
  exit_code: 'projects.detail.assertType.exitCode',
  file_exists: 'projects.detail.assertType.fileExists',
  output_match: 'projects.detail.assertType.outputMatch',
  file_content: 'projects.detail.assertType.fileContent',
  json_output: 'projects.detail.assertType.jsonOutput',
  dir_contains: 'projects.detail.assertType.dirContains',
  // api
  status_code: 'projects.detail.assertType.statusCode',
  json_path: 'projects.detail.assertType.jsonPath',
  response_header: 'projects.detail.assertType.responseHeader',
  body_contains: 'projects.detail.assertType.bodyContains',
  json_schema: 'projects.detail.assertType.jsonSchema',
  latency_under: 'projects.detail.assertType.latencyUnder',
  sse_event_matches: 'projects.detail.assertType.sseEventMatches',
  sse_event_count: 'projects.detail.assertType.sseEventCount',
};

// ── code-review item c82855079fcb：以下三张映射表均由嵌套三元改造而来
// （嵌套三元违反本仓前端审查规则），比照 RegressionTab STATUS_TAG_TEXT /
// SpecTimeline CHAIN_KIND_META 查表先例抽表 + 兜底，逐档平移、输出语义不变 ──
// text_match 三态 baseId（mode 来自后端 JSON 自由 string，命中经查表，
// 未知/缺省档回 equals，口径同 assertionLabel 的 hasOwnProperty 自有键防御）
const TEXT_MATCH_BASE_IDS: Record<string, string> = {
  regex: 'projects.detail.assert.textMatchRegex',
  contains: 'projects.detail.assert.textMatchContains',
};

// output_match 的流别词（stderr/stdout 显式档，未知/缺省档回「输出」文案）
const STREAM_WORDS: Record<string, string> = {
  stderr: 'stderr',
  stdout: 'stdout',
};

// 裁决回显 tone → Typography.Text type（tone 为封闭枚举，见 useAlertAdjudication
// 的 AlertResolveMsg；error→danger / warning→warning / info→secondary，
// 兜底 secondary 防枚举漂移）
const RESOLVE_TONE_TYPES: Record<string, 'danger' | 'warning' | 'secondary'> = {
  error: 'danger',
  warning: 'warning',
  info: 'secondary',
};

// 断言类型值 → 中文标签；bug.assertion 可能是「type + 附加说明」自由文本，命中前缀时仅替换前缀
function assertionLabel(type?: string): string {
  if (!type) return '?';
  // 首查用 hasOwnProperty 自有键防御（code-review item 79f777bb1118，口径同
  // 本文件 msg.details / SEV_LABEL）：type 恰为 constructor 等继承键时普通
  // 查找命中原型链函数且 truthy，作为 React 子节点渲染会抛运行时错；前缀
  // 匹配走 Object.keys（只含自有键）不受影响
  // i18n 修复轮 batch-P：映射值已改存 intl id，命中经 t() 解析后再拼前缀
  if (Object.prototype.hasOwnProperty.call(ASSERTION_LABELS, type)) return t(ASSERTION_LABELS[type]);
  const hit = Object.keys(ASSERTION_LABELS).find((k) => type.startsWith(k));
  return hit ? `${t(ASSERTION_LABELS[hit])} ${type.slice(hit.length)}` : type;
}

type AssertionResultItem = NonNullable<
  NonNullable<SpecDetail['scenarios']>[number]['assertion_results']
>[number];

// 断言行明细摘要：优先设计 label / 结果 message；通过断言常缺省这两者，
// 按引擎输出字段（core/verify_engine/assertions.py / api_assertions.py /
// cli_assertions.py 口径）分类型组装可读文本（字段驱动，不按 kind 分支）
function assertionDetail(a: AssertionResultItem): string {
  if (a.label) return a.label;
  if (a.message) return a.message;
  switch (a.type) {
    // ── web ──
    case 'element_count':
      return t('projects.detail.assert.elementCount', { expected: a.expected ?? 1, actual: a.actual ?? '?' });
    case 'element_not_exist':
      return a.actual_count != null ? t('projects.detail.assert.elementLeftover', { count: a.actual_count }) : '';
    case 'text_match': {
      // i18n 修复轮 batch-P：三态全短语键（en 语序独立，不拆 modeWord）。
      // 查表消费见 TEXT_MATCH_BASE_IDS（code-review item c82855079fcb）
      const modeKey = typeof a.mode === 'string' ? a.mode : '';
      const baseId = Object.prototype.hasOwnProperty.call(TEXT_MATCH_BASE_IDS, modeKey)
        ? TEXT_MATCH_BASE_IDS[modeKey]
        : 'projects.detail.assert.textMatchEquals';
      const actual = a.actual != null && a.actual !== '' ? t('projects.detail.assert.actualSuffix', { actual: a.actual }) : '';
      return `${t(baseId, { expected: a.expected ?? '' })}${actual}`;
    }
    case 'text_contains':
      return a.text ? t('projects.detail.assert.textContainsHit', { text: a.text }) : '';
    case 'attribute_match': {
      const actual = a.actual != null ? t('projects.detail.assert.actualSuffix', { actual: a.actual }) : '';
      return `${a.attribute || t('projects.detail.assert.attributeFallback')} ${a.expected != null ? t('projects.detail.assert.expectedSuffix', { expected: a.expected }) : ''}${actual}`;
    }
    case 'no_console_error': {
      const filtered = (a.filtered_network || []).length;
      return t('projects.detail.assert.consoleErrors', { count: (a.errors || []).length }) + (filtered ? t('projects.detail.assert.consoleErrorsFiltered', { count: filtered }) : '');
    }
    case 'no_network_error':
      return t('projects.detail.assert.networkErrors', { count: (a.errors || []).length });
    case 'no_auth_error': {
      const m = a.matched || [];
      // 枚举分隔符随语言取值（zh 顿号、en 半角逗号），判别消费 utils/format.ts
      // isEnLocale 单源（code-review item ce063caff25d）
      const sep = isEnLocale() ? ', ' : '、';
      return m.length ? t('projects.detail.assert.authHits', { keywords: m.join(sep) }) : t('projects.detail.assert.authNoHit');
    }
    case 'dom_structure':
      return `${a.parent || '?'} ${a.relation === 'direct-child' ? t('projects.detail.assert.relDirectChild') : t('projects.detail.assert.relContains')} ${a.child || '?'}`;
    case 'z_index_order':
      return t('projects.detail.assert.zIndexOrder', { selector: a.selector || '?', self: a.z_index_self ?? '?', operator: a.operator || '>', compare: a.z_index_compare ?? '?', vs: a.compare_selector || '?' });
    // ── cli ──
    case 'exit_code':
      return t('projects.detail.assert.exitCode', { expected: a.expected ?? 0, actual: a.actual ?? '?' });
    case 'file_exists':
      return `${a.path || '?'} ${a.exists ? t('projects.detail.assert.exists') : t('projects.detail.assert.notExists')}`;
    case 'dir_contains':
      return t('projects.detail.assert.dirContains', { glob: a.glob || '?', count: a.count ?? '?' });
    case 'output_match': {
      // 查表消费见 STREAM_WORDS（code-review item c82855079fcb）
      const streamKey = typeof a.stream === 'string' ? a.stream : '';
      const streamWord = Object.prototype.hasOwnProperty.call(STREAM_WORDS, streamKey)
        ? STREAM_WORDS[streamKey]
        : t('projects.detail.assert.streamOutput');
      const neg = a.negate ? t('projects.detail.assert.negated') : '';
      const snippet = a.actual_snippet ? t('projects.detail.assert.snippetSuffix', { snippet: a.actual_snippet }) : '';
      return `${streamWord} ${t('projects.detail.assert.matches', { expected: a.expected ?? '' })}${neg}${snippet}`;
    }
    case 'file_content':
      return `${t('projects.detail.assert.fileContentMatches', { expected: a.expected ?? '' })}${a.negate ? t('projects.detail.assert.negated') : ''}`;
    case 'json_output': {
      const expected = a.expected !== undefined ? t('projects.detail.assert.expectedSuffix', { expected: JSON.stringify(a.expected) }) : '';
      const actual = a.actual !== undefined ? t('projects.detail.assert.actualSuffix', { actual: JSON.stringify(a.actual) }) : '';
      return `JSON ${a.path || '?'}${expected}${actual}`;
    }
    // ── api ──
    case 'status_code':
      return t('projects.detail.assert.statusCode', { expected: a.expected ?? '?', actual: a.actual ?? '?' });
    case 'json_path': {
      const expected = a.expected !== undefined ? t('projects.detail.assert.expectedSuffix', { expected: JSON.stringify(a.expected) }) : '';
      const actual = a.actual !== undefined ? t('projects.detail.assert.actualSuffix', { actual: JSON.stringify(a.actual) }) : '';
      return `${t('projects.detail.assert.pathPrefix', { path: a.path || '?' })}${expected}${actual}`;
    }
    case 'response_header':
      return t('projects.detail.assert.responseHeader', { header: a.header || '?', expected: a.expected ?? '', actual: a.actual ?? '' });
    case 'body_contains':
      return a.actual_snippet ? t('projects.detail.assert.bodyContainsHit', { expected: a.expected ?? '', snippet: a.actual_snippet }) : t('projects.detail.assert.bodyContains', { expected: a.expected ?? '' });
    case 'json_schema':
      return t('projects.detail.assert.jsonSchemaValidation');
    case 'latency_under':
      return t('projects.detail.assert.latencyUnder', { expected: a.expected ?? '?', actual: a.actual ?? '?' });
    case 'sse_event_matches':
      return t('projects.detail.assert.sseEventMatches', { expected: a.expected ?? '', count: a.hit_count ?? 0 });
    case 'sse_event_count':
      return t('projects.detail.assert.sseEventCount', { min: a.min ?? 1, actual: a.actual ?? 0 });
    // ── 字段驱动兜底（cli/api 无 selector；按实际存在字段摘要）──
    default: {
      if (a.selector) return a.selector;
      const bits: string[] = [];
      if (a.path) bits.push(t('projects.detail.assert.bitPath', { path: a.path }));
      if (a.header) bits.push(t('projects.detail.assert.bitHeader', { header: a.header }));
      if (a.expected !== undefined) bits.push(t('projects.detail.assert.bitExpected', { value: JSON.stringify(a.expected) }));
      if (a.actual !== undefined && a.actual !== null && a.actual !== '')
        bits.push(t('projects.detail.assert.bitActual', { value: JSON.stringify(a.actual) }));
      return bits.join(t('projects.detail.assert.bitJoin'));
    }
  }
}

// 场景结果状态 Tag 的配色/文案（code-review item 9901ec50d3e8：具名函数替代
// 嵌套三元，先例 progressPhase.ts strokeColorFor）。fail/error 共用 error 配色，
// 文案区分「失败/错误」，与过滤条色值同源。
function scenarioStatusColor(status: string): string {
  if (status === 'pass') return 'success';
  if (status === 'warning') return 'warning';
  return 'error';
}

function scenarioStatusLabel(status: string): string {
  if (status === 'pass') return t('projects.detail.verdict.passed');
  if (status === 'warning') return t('projects.detail.scenario.warning');
  if (status === 'fail') return t('projects.detail.scenario.failed');
  return t('projects.detail.scenario.error');
}

// Bug 严重度 → Tag 配色（code-review item aad21e0a380f：具名映射替代嵌套三元；
// info 及未知档兜底 blue）。
const SEVERITY_TAG_COLOR: Record<string, string> = {
  critical: 'error',
  major: 'orange',
  minor: 'default',
};

// 场景 kind 徽章（web/cli/api 视觉区分；multi-kind-report-compat）
const KIND_META: Record<string, { color: string; label: string }> = {
  web: { color: 'blue', label: 'web' },
  cli: { color: 'purple', label: 'cli' },
  api: { color: 'geekblue', label: 'api' },
};

function KindBadge({ kind }: { kind?: string }) {
  const key = kind || 'web';
  // KIND_META 查找用 hasOwnProperty 自有键防御（code-review item 79f777bb1118，
  // 口径同 assertionLabel）：key 恰为 constructor 等继承键时普通查找命中原型
  // 链函数，「|| 兜底」被跳过，label/color 落到继承函数的属性
  const meta = Object.prototype.hasOwnProperty.call(KIND_META, key) ? KIND_META[key] : { color: 'default', label: key };
  return <Tag color={meta.color} style={{ marginInlineEnd: 0 }}>{meta.label}</Tag>;
}

// 任务完成勾选块（code-review item 865ff6923f53）：任务清单与质量门禁两处行
// 渲染共用，完成=蓝底勾选 SVG（.ov-task-check）、未完成=空心方框
// （.ov-task-empty），两态同几何；样式单源在 global.less
function TaskCheckMark({ done }: { done: boolean }) {
  return done ? (
    <span className="ov-task-check" aria-hidden>
      {/* 勾选字 stroke=currentColor：随 .ov-task-check color（恒白）——勾选块
          深浅两档同为蓝底 #2563eb（2026-11-25 用户指令「深浅都用蓝色风格
          复选框」，撤早间白底反墨档），白勾双档可见。 */}
      <svg width={9} height={9} viewBox="0 0 10 10" fill="none">
        <path d="M1.5 5.2 4 7.6 8.5 2.6" stroke="currentColor" strokeWidth={1.6} strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    </span>
  ) : (
    // 未完成=空心方框（2026-11-06 用户指令「未勾选保持方形」）
    <span className="ov-task-empty" aria-hidden />
  );
}

function VerdictPanel({ verdict }: { verdict: NonNullable<SpecDetail['verdict']> }) {
  const tone = verdictTone(verdict);
  const s = verdict.summary || {};
  // VERDICT_COUNTS 值为 intl id（batch-P：projects.detail.count.*），须经 t()
  // 解析后拼数字——直渲染会把裸键连同数字一起展示，zh/en 两档全失效
  // （code-review item 449d517ab31f，同 verdictTone/assertionLabel t() 先例）
  const counts = VERDICT_COUNTS.filter(([k]) => s[k] != null).map(([k, label]) => `${t(label)} ${s[k]}`);
  const status = (verdict.status || '').replace(VERDICT_EMOJI_RE, '');
  return (
    <div>
      <Space size={8} style={{ marginBottom: 8 }} wrap>
        <Tag color={tone.color}>{tone.label}</Tag>
        {status && <Typography.Text strong>{status}</Typography.Text>}
        {verdict.status_detail && <Typography.Text type="secondary">{verdict.status_detail}</Typography.Text>}
      </Space>
      {counts.length > 0 && (
        <div style={{ marginBottom: 8 }}>
          {counts.map((c) => (
            <Tag key={c}>{c}</Tag>
          ))}
        </div>
      )}
      {verdict.conclusion && (
        <div style={{ marginBottom: 0 }}>
          <Markdown remarkPlugins={DETAIL_REMARK_PLUGINS} components={markdownComponents}>
            {verdict.conclusion}
          </Markdown>
        </div>
      )}
    </div>
  );
}

// fix-verify-verdict-visibility：被分类过滤（非 product-bug）失败场景的分类中文标签
// （对齐 verdict-evidence-taxonomy 分类：test-defect/flaky/env）
// i18n 修复轮 batch-P：存 intl id（projects.detail.filteredClass.*），消费处解析
const FILTERED_FAILURE_LABELS: Record<string, string> = {
  'test-defect': 'projects.detail.filteredClass.testDefect',
  flaky: 'projects.detail.filteredClass.flaky',
  env: 'projects.detail.filteredClass.env',
};
const FILTERED_FAILURE_COLORS: Record<string, string> = {
  'test-defect': 'orange',
  flaky: 'purple',
  env: 'blue',
};

// 被裁决过滤的失败/错误场景摘要区块：消除「运行时间轴有失败 + 失败截图有图 +
// Bug 列表为空」的三页签矛盾——展示裁决结论（分类、理由、证据）。纯展示区块，
// 无交互（截图缩略图复用 Image 预览放大，与 Bug 卡片同款）。
function FilteredFailuresBlock({
  filtered,
  name,
  spec,
  collapsed,
}: {
  filtered: NonNullable<SpecDetail['filtered_failures']>;
  name: string;
  spec: string;
  collapsed: boolean;
}) {
  // 硬编码浅色主题色值改随主题 token（code-review item 8c78ce04ebcc，同
  // SpecTimeline.tsx b64f38deac7d 修法）；useToken 只能在组件内调用
  const { token } = theme.useToken();
  const intl = useIntl();
  const body = (
    <div>
      {filtered.map((f, idx) => (
        <div
          // SSE 增量刷新可能在既有条目间增删（裁决/重跑），索引 key 会按位置
          // 错位复用节点（截图 Image 预览等内部状态串到语义已变的条目）。
          // scenario_id+分类做复合稳定前缀，索引仅作同型重复条目兜底（对齐
          // Bug 卡片同款口径 code-review item 9c754a9839af，本条 02204ea37b0e）
          key={`${f.scenario_id}-${f.classification || ''}-${idx}`}
          data-testid="filtered-failure-item"
          style={{
            padding: '8px 12px',
            marginBottom: 8,
            background: token.colorBgLayout,
            border: `1px solid ${token.colorBorderSecondary}`,
            borderRadius: 6,
          }}
        >
          <Space size={8} wrap style={{ marginBottom: 4 }}>
            <Typography.Text strong>{f.scenario_id}</Typography.Text>
            {/* FILTERED_FAILURE_* 查找用 hasOwnProperty 自有键防御（code-review
                item 2ece34489ab7，口径同 SEVERITY_TAG_COLOR）：classification
                漂移为 constructor 等继承键时普通查找命中原型链函数，被当 Tag
                color/子节点渲染会抛错 */}
            <Tag color={Object.prototype.hasOwnProperty.call(FILTERED_FAILURE_COLORS, f.classification || '') ? FILTERED_FAILURE_COLORS[f.classification || ''] : 'default'} style={{ marginInlineEnd: 0 }}>
              {Object.prototype.hasOwnProperty.call(FILTERED_FAILURE_LABELS, f.classification || '') ? intl.formatMessage({ id: FILTERED_FAILURE_LABELS[f.classification || ''] }) : f.classification || intl.formatMessage({ id: 'projects.detail.filteredClass.unclassified' })}
            </Tag>
            {/* status 口径（code-review item 998cf7db7436）：后端契约封闭——
                parse_filtered_failures 仅经 _iter_failure_scenarios 的三值枚举
                过滤产出条目（core/dashboard/data/artifacts.py：status 不在
                fail/failed/error 即 continue，warning 不入档），故此处
                error→「错误」、其余→「失败」两档渲染在契约内完备（failed 与
                fail 同归「失败」，语义正确）。后端若扩档（如 warning 入
                filtered_failures），此处须同步对齐场景卡片
                scenarioStatusColor/scenarioStatusLabel 四态口径，防止单向漂移 */}
            <Tag color={f.status === 'error' ? 'red' : 'default'} style={{ marginInlineEnd: 0 }}>
              {f.status === 'error' ? intl.formatMessage({ id: 'projects.detail.chip.error' }) : intl.formatMessage({ id: 'projects.detail.chip.fail' })}
            </Tag>
            {f.status_corrected && (
              <Tag color="green" style={{ marginInlineEnd: 0 }}>
                {intl.formatMessage({ id: 'projects.detail.scenario.statusCorrected' })}
              </Tag>
            )}
          </Space>
          {f.evidence_summary ? (
            <Typography.Text type="secondary" style={{ display: 'block', fontSize: 13 }}>
              {f.evidence_summary}
            </Typography.Text>
          ) : null}
          {f.screenshots && f.screenshots.length > 0 && (
            <div style={{ marginTop: 8, display: 'flex', flexWrap: 'wrap', gap: 8 }}>
              {f.screenshots.map((file, sIdx) => (
                <Image
                  // 文件名即稳定 key：索引 key 在 SSE 增量刷新下错位复用
                  // Image 实例，预览等内部状态串到语义已变的截图
                  key={file}
                  src={screenshotUrl(name, spec, file)}
                  alt={intl.formatMessage({ id: 'projects.detail.alt.filteredScenarioShot' }, { scenario: f.scenario_id, idx: sIdx + 1 })}
                  width={150}
                  height={100}
                  style={{
                    objectFit: 'cover',
                    border: `1px solid ${token.colorBorderSecondary}`,
                    borderRadius: 4,
                  }}
                  preview={{ mask: intl.formatMessage({ id: 'projects.detail.previewMask.view' }) }}
                />
              ))}
            </div>
          )}
        </div>
      ))}
    </div>
  );

  if (collapsed) {
    // bugs 非空时摘要折叠为次级区块，避免双列表混淆
    return (
      <Collapse
        ghost
        size="small"
        data-testid="filtered-failures-collapse"
        style={{ marginTop: 16 }}
        items={[
          {
            key: 'filtered-failures',
            label: (
              <Typography.Text type="secondary" style={{ fontSize: 13 }}>
                {intl.formatMessage({ id: 'projects.detail.filteredSectionTitle' }, { count: filtered.length })}
              </Typography.Text>
            ),
            children: body,
          },
        ]}
      />
    );
  }

  return (
    <div data-testid="filtered-failures-block" style={{ marginTop: 16 }}>
      <Typography.Text strong style={{ display: 'block', marginBottom: 4 }}>
        {intl.formatMessage({ id: 'projects.detail.filteredSectionTitle' }, { count: filtered.length })}
      </Typography.Text>
      <Typography.Text type="secondary" style={{ display: 'block', marginBottom: 8, fontSize: 12 }}>
        {intl.formatMessage({ id: 'projects.detail.filteredSectionDesc' })}
      </Typography.Text>
      {body}
    </div>
  );
}

// ── spec 详情页 Hook 页签（add-spec-hooks）─────────────────────────
// 「生效中的 Hooks」= 全局 + 本 spec 合并（来源标注）；「本 spec 的 Hooks」
// = spec 级 CRUD（写入 hooks.specs.<spec>）；「最近执行」= 该 spec 审计。
function SpecHooksSection({ name, spec, readOnly = false }: { name: string; spec: string; readOnly?: boolean }) {
  const intl = useIntl();
  const { message } = App.useApp();
  // 迟到保存守卫（code-review item d9af09d2b926）：本组件随 [name, spec] 变化
  // 不重挂载（Tabs children 同位置复用），保存请求在飞期间切换 SPEC 后旧项目
  // 的响应会经 setConfig 无条件写入（组件无轮询不会自愈）。effect 内同步
  // 「当前路由值」，保存返回时比对不一致即丢弃（与主页面 loadSpecAlerts /
  // handleClearInfo 同款 nameSpecRef 纪律）
  const nameSpecRef = useRef({ name, spec });
  useEffect(() => {
    nameSpecRef.current = { name, spec };
  }, [name, spec]);
  const [config, setConfig] = useState<ConfigData | null>(null);
  const [audit, setAudit] = useState<HookAuditRecord[]>([]);
  const [auditLoading, setAuditLoading] = useState(false);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let cancelled = false;
    // config 残留守卫（code-review item 168df7b31f80）：本组件随 [name, spec]
    // 变化不重挂载（Tabs children 同位置复用），config 只在加载/保存成功时被
    // 覆盖——切 SPEC 后新配置加载失败时 catch 仅弹错不清空，或在飞期间尚未
    // 返回，上一个 SPEC 的配置仍残留展示，handleSave 的 !config 守卫不触发，
    // 编辑保存会把展示的旧 SPEC hook 列表写入新 SPEC 的 specs 键（跨 SPEC
    // 串写）。随 [name, spec] 变更先复位为 null 使守卫生效（与 proposalWhy /
    // specAlerts 的切换清空同口径，code-review item 8679562dec5e）
    setConfig(null);
    const load = async () => {
      setAuditLoading(true);
      try {
        const [cfg, aud] = await Promise.all([
          getConfig(name),
          getHookAudit(name, spec, 20),
        ]);
        if (!cancelled) {
          setConfig(cfg);
          setAudit(aud.audit ?? []);
        }
      } catch (e) {
        // 不落 console，避免触发验证场景的 no_console_error 断言（同族面板口径，
        // 对齐设置页 HooksPanel 的 getHookAudit 加载失败处理）
        if (!cancelled) message.error(intl.formatMessage({ id: 'projects.detail.hook.loadFailed' }, { msg: e instanceof Error ? e.message : String(e) }));
      } finally {
        if (!cancelled) setAuditLoading(false);
      }
    };
    load();
    return () => { cancelled = true; };
  }, [name, spec, message]);

  const hooksCfg: HooksConfig = config?.hooks ?? {};
  const globalHooks: HookConfig[] = Array.isArray(hooksCfg.global) ? hooksCfg.global : [];
  const specHooks: HookConfig[] = Array.isArray(hooksCfg.specs?.[spec]) ? hooksCfg.specs![spec] : [];

  // 生效合并视图（含来源标注）
  const effective = [
    ...globalHooks.map((hook) => ({ hook, source: 'global' as const })),
    ...specHooks.map((hook) => ({ hook, source: 'spec' as const })),
  ];

  const handleSave = async (nextSpecHooks: HookConfig[]) => {
    // config 为 null（首次加载中或加载失败）时阻断保存并提示重试/刷新
    // （code-review item a6c65167219a）
    if (!config) {
      message.error(intl.formatMessage({ id: 'projects.detail.hook.notLoaded' }));
      return;
    }
    setSaving(true);
    try {
      // 基底用保存前重拉的最新配置 + hooks 段整体替换抽为 saveHooksSection
      // 单源（「patch 存在即整体替换」语义见该模块头注释，
      // code-review item bf045d7ed0b9 原始修复点）
      const cfg = await saveHooksSection(
        name,
        (latestHooks) => ({
          ...latestHooks,
          specs: { ...(latestHooks.specs || {}), [spec]: nextSpecHooks },
        }),
        (patch) => saveConfig(name, patch),
      );
      // 在飞期间已切换 SPEC：响应属旧项目配置，丢弃且不提示（nameSpecRef 纪律，
      // code-review item d9af09d2b926）；return 仍走 finally 的 setSaving(false)
      if (nameSpecRef.current.name !== name || nameSpecRef.current.spec !== spec) return;
      setConfig(cfg);
      message.success(intl.formatMessage({ id: 'projects.detail.saveSuccess' }));
    } catch (e) {
      // 在飞期间已切换 SPEC：失败提示与成功路径同口径静默丢弃（不再弹
      // message.error）——错误文案指向旧 SPEC，弹在已切换后的页面会让提示
      // 与当前页面不一致（code-review item 1ba3cd3fac5f）；return 仍走
      // finally 的 setSaving(false)
      if (nameSpecRef.current.name !== name || nameSpecRef.current.spec !== spec) return;
      message.error(intl.formatMessage({ id: 'projects.detail.hook.saveFailed' }, { msg: e instanceof Error ? e.message : String(e) }));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div style={{ padding: '20px 0' }}>
      <HookManager
        hooks={specHooks}
        onSave={handleSave}
        saving={saving}
        effective={effective}
        audit={audit}
        auditLoading={auditLoading}
        readOnly={readOnly}
      />
    </div>
  );
}

// ── spec 详情页内容页签子组件（code-review item 00ecaf2a9bac）──────────────
// 场景结果 / Bug 列表两大页签的内容渲染自 SpecDetailPage 抽出（延续
// SpecTimeline / FilteredFailuresBlock 的模块级抽取节奏），tabItems 只保留
// 页签编排与计数徽标。子组件必须定义在模块级：定义在组件体内会每渲染生成
// 新组件身份，Tabs 已挂载页签整树重挂载（截图预览等内部状态丢失）。
// 交互态（scenarioFilter）仍留在主组件——SPEC 快速切换时主 effect 的归零
// 复位（code-review item 3c54c109b5f6）必须够得到它，经 props 注入。

// 场景结果状态过滤值（'' = 全部）
type ScenarioStatusFilter = 'pass' | 'warning' | 'fail' | 'error' | '';

// 场景结果页签：状态过滤条 + 场景卡片列表（v1 scenarioCard 同款：状态 +
// 场景 ID + 描述 + 失败步骤/断言明细）
function ScenariosTabPane({
  scenarios,
  reportError,
  filter,
  onFilterChange,
}: {
  scenarios?: SpecDetail['scenarios'];
  reportError?: string | null;
  filter: ScenarioStatusFilter;
  onFilterChange: (next: ScenarioStatusFilter) => void;
}) {
  // useToken 只能在组件内调用（FilteredFailuresBlock 同款）
  const { token } = theme.useToken();
  const intl = useIntl();
  return (
    <div style={{ padding: '20px 0' }}>
      {scenarios?.length ? (
        <div>
          {/* 状态过滤条（点击筛选，再点取消；计数取自场景数组本身） */}
          <div style={{ marginBottom: 16 }}>
            <Space size={8} wrap>
              {(
                [
                  { key: 'pass', color: 'success' },
                  { key: 'warning', color: 'warning' },
                  { key: 'fail', color: 'error' },
                  { key: 'error', color: 'error' },
                ] as const
              ).map((c) => {
                const active = filter === c.key;
                return (
                  <Tag
                    key={c.key}
                    color={active ? c.color : 'default'}
                    style={{ cursor: 'pointer' }}
                    onClick={() => onFilterChange(active ? '' : c.key)}
                  >
                    {intl.formatMessage({ id: `projects.detail.chip.${c.key}` })} {scenarios.filter((s) => s.status === c.key).length}
                  </Tag>
                );
              })}
            </Space>
          </div>

          {/* 场景卡片列表（v1 scenarioCard 同款：状态 + 场景 ID + 描述 + 失败步骤/断言明细） */}
          {(filter
            ? scenarios.filter((s) => s.status === filter)
            : scenarios
          ).map((scenario, idx) => {
            const failedSteps = (scenario.step_results || []).filter((s) => !s.success);
            const assertions = scenario.assertion_results || [];
            return (
              <Card
                // SSE 增量刷新可能在既有条目之间增删（场景重跑），索引 key 会
                // 按位置错位复用节点；kind 缺省按 web 拼前缀保证跨 kind 唯一，
                // 索引仅作同型重复条目 tie-breaker
                // （code-review item 92d9f4c54ba9）
                key={`${scenario.kind || 'web'}-${scenario.scenario_id}-${idx}`}
                size="small"
                style={{ marginBottom: 12 }}
                title={
                  <Space size={8}>
                    <Tag color={scenarioStatusColor(scenario.status)}>
                      {scenarioStatusLabel(scenario.status)}
                    </Tag>
                    <KindBadge kind={scenario.kind} />
                    <Typography.Text strong>{scenario.scenario_id}</Typography.Text>
                  </Space>
                }
              >
                {/* 场景内容放正文，14px */}
                {scenario.description && (
                  <Typography.Text style={{ fontSize: 14, display: 'block', marginBottom: 8 }}>
                    {scenario.description}
                  </Typography.Text>
                )}

                {/* 失败步骤明细（仅未成功步骤，v1 同款） */}
                {failedSteps.length > 0 && (
                  <div style={{ marginBottom: assertions.length ? 8 : 0 }}>
                    <Typography.Text style={{ display: 'block', marginBottom: 4 }}>
                      {intl.formatMessage({ id: 'projects.detail.failedStepsLabel' })}
                    </Typography.Text>
                    {failedSteps.map((step, sIdx) => (
                      <div
                        // 复合稳定 key（code-review item 81564d8b530d，口径同
                        // 下方断言行）：场景重跑/SSE 整表替换在中间增删时避免
                        // 按位置复用错位，内容拼前缀、索引仅作 tie-breaker
                        key={`${step.action || ''}-${step.description || ''}-${sIdx}`}
                        style={{
                          padding: '4px 8px',
                          marginBottom: 4,
                          background: token.colorErrorBg,
                          border: `1px solid ${token.colorErrorBorder}`,
                          borderRadius: 4,
                        }}
                      >
                        <Typography.Text type="danger">
                          ✗ {step.action || '?'} {step.description || ''} {step.error || step.detail || ''}
                        </Typography.Text>
                      </div>
                    ))}
                  </div>
                )}

                {/* 断言明细（失败标红，v1 同款） */}
                {assertions.length > 0 && (
                  <div>
                    <Typography.Text style={{ display: 'block', marginBottom: 4 }}>
                      {intl.formatMessage({ id: 'projects.detail.assertionsLabel' })}
                    </Typography.Text>
                    {assertions.map((a, aIdx) => {
                      const ok = a.pass !== false;
                      const detailText = assertionDetail(a);
                      const failReason = a.message || a.detail || a.error || '';
                      return (
                        <div
                          // SSE 增量刷新可能在既有条目间增删（重跑），索引 key
                          // 会按位置错位复用节点（Tooltip 悬停态等内部状态串到
                          // 语义已变的条目）。后端断言无稳定 id，取类型+内容
                          // 复合稳定前缀，索引仅作同型重复条目 tie-breaker
                          // （对齐 Bug 卡片口径 code-review item 9c754a9839af，
                          // 本条 2c4fbd8964f8）
                          key={`assertion-${a.type || ''}-${a.label || a.message || a.detail || ''}-${aIdx}`}
                          style={{
                            padding: '4px 8px',
                            marginBottom: 4,
                            background: ok ? token.colorSuccessBg : token.colorErrorBg,
                            border: `1px solid ${ok ? token.colorSuccessBorder : token.colorErrorBorder}`,
                            borderRadius: 4,
                          }}
                        >
                          <Typography.Text type={ok ? undefined : 'danger'}>
                            {ok ? '✓' : '✗'}{' '}
                            <Tooltip title={intl.formatMessage({ id: 'projects.detail.assertTypeTooltip' }, { type: a.type || '?' })}>
                              {assertionLabel(a.type)}
                            </Tooltip>
                            {/* 明细/失败原因拼接为空时跳过分隔符，避免通过断言
                                （如 element_visible 无附加字段）渲染「元素可见 : 」
                                尾随冒号或孤立的「—」（code-review item 32bb6c687d10） */}
                            {detailText ? `: ${detailText}` : ''}
                            {!ok && failReason ? ` — ${failReason}` : ''}
                          </Typography.Text>
                        </div>
                      );
                    })}
                  </div>
                )}
              </Card>
            );
          })}
        </div>
      ) : reportError ? (
        <Empty description={intl.formatMessage({ id: 'projects.detail.empty.reportBroken' })} />
      ) : (
        <Empty description={intl.formatMessage({ id: 'projects.detail.empty.noScenarios' })} />
      )}
    </div>
  );
}

// Bug 列表页签：Bug 卡片列表（严重度 + 来源 + 描述 + 关联场景/断言/证据/截图）
// + 被裁决过滤场景摘要（FilteredFailuresBlock，bugs 空与非空两分支各一形态）
function BugsTabPane({
  bugs,
  filteredFailures,
  name,
  spec,
}: {
  bugs?: SpecDetail['bugs'];
  filteredFailures?: SpecDetail['filtered_failures'];
  name: string;
  spec: string;
}) {
  // useToken 只能在组件内调用（FilteredFailuresBlock 同款）
  const { token } = theme.useToken();
  const intl = useIntl();
  return (
    <div style={{ padding: '20px 0' }}>
      {bugs && bugs.length > 0 ? (
        <div>
          {bugs.map((bug, idx) => (
            <Card
              // SSE 增量刷新可能在既有条目间增删（重跑产生新 Bug），索引 key
              // 会按位置错位复用节点（截图 Image 预览等内部状态串到语义已变
              // 的条目）。后端 report 分支 bug 无 id（artifacts.py parse_bugs
              // 仅 run-result 回退分支带 id 且可为空），取 scenario+断言+描述
              // 复合稳定前缀，索引仅作同型重复条目 tie-breaker（对齐场景列表
              // 口径 code-review item 92d9f4c54ba9，本条 9c754a9839af）
              key={`bug-${bug.scenario || ''}-${bug.assertion || ''}-${bug.description}-${idx}`}
              size="small"
              style={{ marginBottom: 12 }}
              title={
                <Space size={8}>
                  {/* SEVERITY_TAG_COLOR 查找用 hasOwnProperty 自有键防御（code-review
                      item 79f777bb1118，口径同 assertionLabel）：severity 漂移为
                      constructor 等继承键时普通查找命中函数，「?? 兜底」不生效 */}
                  <Tag color={Object.prototype.hasOwnProperty.call(SEVERITY_TAG_COLOR, bug.severity) ? SEVERITY_TAG_COLOR[bug.severity] : 'blue'}>
                    {bug.severity || 'major'}
                  </Tag>
                  <Typography.Text type="secondary">{bug.source || 'report'}</Typography.Text>
                </Space>
              }
            >
              <Typography.Paragraph style={{ marginBottom: 8 }}>
                {bug.description}
              </Typography.Paragraph>

              {/* 关联场景 */}
              {bug.scenario && (
                <div style={{ marginBottom: 8 }}>
                  <Typography.Text type="secondary">{intl.formatMessage({ id: 'projects.detail.relatedScenarioLabel' })}</Typography.Text>
                  <Typography.Text>{bug.scenario}</Typography.Text>
                </div>
              )}

              {/* 断言类型 */}
              {bug.assertion && (
                <div style={{ marginBottom: 8 }}>
                  <Typography.Text type="secondary">{intl.formatMessage({ id: 'projects.detail.assertTypeLabel' })}</Typography.Text>
                  <Tooltip title={assertionLabel(bug.assertion) !== bug.assertion ? bug.assertion : ''}>
                    <Typography.Text>{assertionLabel(bug.assertion)}</Typography.Text>
                  </Tooltip>
                </div>
              )}

              {/* 证据 */}
              {bug.evidence && (
                <div
                  style={{
                    padding: '8px 12px',
                    marginBottom: 8,
                    background: token.colorFillTertiary,
                    borderRadius: 4,
                    fontFamily: 'monospace',
                    fontSize: 13,
                  }}
                >
                  <Typography.Text>{bug.evidence}</Typography.Text>
                </div>
              )}

              {/* 截图缩略图 */}
              {bug.screenshots && bug.screenshots.length > 0 && (
                <div style={{ marginTop: 8, display: 'flex', flexWrap: 'wrap', gap: 8 }}>
                  {bug.screenshots.map((file, sIdx) => (
                    <Image
                      // 文件名即稳定 key：索引 key 在 SSE 增量刷新下错位复用
                      // Image 实例，预览等内部状态串到语义已变的截图
                      key={file}
                      src={screenshotUrl(name, spec, file)}
                      alt={intl.formatMessage({ id: 'projects.detail.alt.bugShot' }, { idx: idx + 1, idx2: sIdx + 1 })}
                      width={150}
                      height={100}
                      style={{
                        objectFit: 'cover',
                        // 硬编码浅色边框随主题 token（code-review item 99c497187038，
                        // 同 FilteredFailuresBlock 口径）
                        border: `1px solid ${token.colorBorderSecondary}`,
                        borderRadius: 4,
                      }}
                      preview={{ mask: intl.formatMessage({ id: 'projects.detail.previewMask.preview' }) }}
                    />
                  ))}
                </div>
              )}
            </Card>
          ))}
          {/* fix-verify-verdict-visibility：bugs 非空时被过滤场景摘要折叠为次级区块 */}
          {filteredFailures && filteredFailures.length > 0 && (
            <FilteredFailuresBlock
              filtered={filteredFailures}
              name={name}
              spec={spec}
              collapsed
            />
          )}
        </div>
      ) : (
        <div>
          {/* filtered_failures 为空时行为与现状完全一致：仅「无遗留 Bug」空态 */}
          <Empty description={intl.formatMessage({ id: 'projects.detail.empty.noBugs' })} />
          {filteredFailures && filteredFailures.length > 0 && (
            <FilteredFailuresBlock
              filtered={filteredFailures}
              name={name}
              spec={spec}
              collapsed={false}
            />
          )}
        </div>
      )}
    </div>
  );
}

export default function SpecDetailPage() {
  const { name = '', spec = '' } = useParams<{ name: string; spec: string }>();
  const location = useLocation();
  const intl = useIntl();
  // quality-gates-i18n：门禁框架文案的目录求值函数（注入 intl；参数经
  // renderGateI18n 已渲染为字符串）
  const gateFmt: GateMessageFmt = (id, values) =>
    intl.formatMessage({ id }, values as Record<string, string> | undefined);
  // 页面多处硬编码浅色主题色值改随主题 token（code-review item 8c78ce04ebcc，
  // 同 SpecTimeline.tsx b64f38deac7d 修法）；useToken 只能在组件内调用
  const { token } = theme.useToken();
  const isMobile = useIsMobile();
  const [detail, setDetail] = useState<SpecDetail | null>(null);
  const [specAlerts, setSpecAlerts] = useState<AlertItem[]>([]);
  const [docModalOpen, setDocModalOpen] = useState(false);
  // SPEC 下拉快速切换：项目下所有 SPEC 列表（首次展开下拉时按需拉取，
  // 失败静默为空；缓存见 specSwitchCache.ts）
  const [specList, setSpecList] = useState<SpecSummary[]>([]);
  const [switchOpen, setSwitchOpen] = useState(false);
  // 下拉按需拉取的在飞标记（仅无缓存展开时面板内显示 loading；命中缓存的
  // 后台重校验期间面板照常渲染缓存列表）
  const [switchLoading, setSwitchLoading] = useState(false);
  // add-harness-brand-projection 3.1：弹窗目标连同 run meta 的 harness 一起
  // 记录（时间轴 run 节点透出；存量 run 缺字段 → undefined → 回退链缺省 claude）
  const [recordRun, setRecordRun] = useState<{ runId: string; harness?: string } | null>(null);
  // 集成验证轮次弹窗（add-integration-verify 4.2/4.3）：时间轴节点点击打开；
  // 头部触发按钮与弹窗页脚重发共用 triggerIntegrationVerify 服务
  const [ivOpen, setIvOpen] = useState(false);
  const [ivRound, setIvRound] = useState<(Partial<IvRound> & { round: number }) | null>(null);
  const [ivTriggering, setIvTriggering] = useState(false);
  // add-iv-workstation-flavors 2.2：确认层「工位形态」选项与缺省。
  // 选项由 /api/playgroup/summary 的 capabilities 推导（windows 恒可用），
  // 配置缺省取 /api/config 的 iv.flavor（非法/越界回退 windows）；拉取失败
  // 按仅 windows 处理（不渲染选择器、触发请求与变更前逐字节一致）。
  const [ivFlavors, setIvFlavors] = useState<string[]>(['windows']);
  const [ivConfiguredFlavor, setIvConfiguredFlavor] = useState<string>('windows');
  // 端点实况类型 map（summary viewer_kind）：终点轮端点销毁后缺失，组件回退
  // 轮次 flavor 推导（utils/ivViewerKind.resolveViewerKind）。
  const [ivViewerKinds, setIvViewerKinds] = useState<Record<string, 'vnc' | 'terminal' | null>>({});
  const [ivFlavorModalOpen, setIvFlavorModalOpen] = useState(false);
  const [ivSelectedFlavor, setIvSelectedFlavor] = useState<string>('windows');
  // add-run-cancel（4.2）：终止运行确认弹窗的目标 run_id + 受理后行内反馈
  const [cancelRunId, setCancelRunId] = useState<string | null>(null);
  // 已受理取消的行内反馈（run_id → 文案）；弹窗关闭后仍保留直至再次刷新
  const [cancelNotices, setCancelNotices] = useState<Record<string, string>>({});
  // 文档弹窗打开时定位的页签（时间轴报告链接 → 验证报告；项目信息「文档」→ 需求背景）
  const [docInitial, setDocInitial] = useState<DocType>('proposal');
  // 告警内容默认折叠（只显示标题），展开后的告警 id 集合
  const [expandedAlerts, setExpandedAlerts] = useState<Set<string>>(new Set());
  // add-human-adjudication-choices 5.2/5.3：告警内嵌选择题交互状态——
  // 选项值/note 按告警 id 分键；resolving 防重；执行结果/失败信息按告警留显。
  // 交互实体经共享 hook（与 overview AlertBanner 同源，code-review item
  // f86171cc149d），刷新回调在告警渲染处经执行按钮 onResolved 注入
  const adj = useAlertAdjudication();
  const {
    alertChoiceSels, setAlertChoiceSels, alertNotes, setAlertNotes,
    resolvingAlerts, alertResolveMsgs,
  } = adj;
  // 场景结果状态过滤（'' = 全部）
  const [scenarioFilter, setScenarioFilter] = useState<ScenarioStatusFilter>('');
  // 任务背景描述 = proposal 文档 ## Why 段（spec 列表悬停同名内容），懒加载
  const [proposalWhy, setProposalWhy] = useState<string | null>(null);
  // 占位判定唯一键 = detail === null（dashboard-shell-first-loading D2）：整页
  // loading/Spin 门已随「壳先出」模型移除（原 `if (loading) return <Spin>` 整页
  // 门退役），loading 类标志不再存在——数据未到时页面框架照常渲染、数据区渲染
  // 静态骨架；数据到达后经 applyDetail 与 SSE 更新同一条 setState 路径原位填充。
  const [error, setError] = useState('');
  // SPEC 下拉快速切换不重挂载本组件：事件回调（handleClearInfo / 告警裁决
  // onResolved）闭包里的 name/spec 是调用时刻的值，迟到响应会把旧 SPEC 详情
  // 整表写入已切换页面。effect 内同步的 ref 提供「当前路由值」，响应返回时
  // 比对不一致即整表丢弃（与主 effect 的 cancelled 守卫同一约定，
  // code-review item cae55cf05562）。同步放 effect（post-commit）而非渲染期
  // ——渲染必须保持纯净，与 list.tsx specMapRef
  // 同一纪律（code-review item 35e26d047a50）
  const nameSpecRef = useRef({ name, spec });
  useEffect(() => {
    nameSpecRef.current = { name, spec };
  }, [name, spec]);
  // applyDetail 通道（含 lastDetailRef 内容判等 + appliedSeq 时序守卫）定义在
  // 主 effect 内，组件级刷新（handleClearInfo / 告警裁决 onResolved）够不到——
  // 直接 setDetail 不推进序号，清除落地后在飞旧 REST 快照仍能通过序号比对把
  // 已清除的信息条写回。以 ref 提升到组件作用域，两类写入共享同一防回跳守卫
  // （code-review item bb989e8b9dff）
  const applyDetailRef = useRef<(data: SpecDetail) => void>(() => {});
  // 告警「清除」在飞防重守卫（code-review item 03dafe97efab，比照既有在飞防重守卫
  // sendingRef 同帧原子短路口径）：网络往返窗口内连点/回车只放行首个调用，
  // 不并发重复 markAlertHandled、不多次 loadSpecAlerts。按告警 id 分键而非
  // 全局单布尔（code-review item 75bcd3ef3540）：单布尔会把在飞窗口内另一条
  // 告警的清除点击静默吞掉，分键后不同告警互不阻塞、同告警仍只放行首个。
  // 分键容器用 Map 而非 Record（code-review item 76f038fcb7f7）：alert id 源于
  // 后端无类型 JSON 边界，恰为 constructor 等继承键时 Record 普通属性读取命中
  // Object.prototype.constructor（truthy）守卫恒真，Map.get 不受原型链影响
  const markHandledInFlightRef = useRef<Map<string, boolean>>(new Map());
  // 「清除 spec 信息」在飞防重守卫（code-review item e64b394f6856，比照上面
  // markHandledInFlightRef 同帧原子短路口径）：网络往返窗口内连点「清除」只
  // 放行首个调用，不并发重复 clearSpecError、不弹多条「已清除」toast
  const clearingRef = useRef(false);
  // 集成验证触发在飞防重守卫（code-review item 75bbdc61fb9c，比照 clearingRef /
  // markHandledInFlightRef 同帧原子短路口径）：ivTriggering state 的渲染生效存在
  // 调度间隙，拦不住同帧连点；ref 检查+同步置位只放行首个调用，ivTriggering
  // state 仅保留按钮 loading 视觉用途
  const ivTriggeringRef = useRef(false);
  // 集成验证 5 秒延时补拉定时器句柄（code-review item 2d35d309e22a）：真卸载
  // 清理里 clearTimeout，离开页面后不再补发无意义请求
  const ivRefreshTimerRef = useRef<number | undefined>(undefined);
  // 组件卸载守卫（code-review item 3715a5ab7677）：loadSpecAlerts / 告警裁决
  // onResolved 的迟到响应只靠 nameSpecRef 路由值比对，该 ref 卸载后仍保持最后
  // 值，拦不住卸载后的 setState。置位须在仅真卸载触发的清理里——主 effect 的
  // 清理随 [name, spec] 切换同样触发（本组件切 SPEC 不重挂载），复用会把
  // 切换后的正常刷新一并拦死，故独立空依赖 effect：挂载期复位兼容 StrictMode
  // 双挂载
  const unmountedRef = useRef(false);
  useEffect(() => {
    unmountedRef.current = false;
    return () => {
      unmountedRef.current = true;
      // 5 秒延时补拉定时器随真卸载一并取消（code-review item 2d35d309e22a）
      window.clearTimeout(ivRefreshTimerRef.current);
    };
  }, []);

  // 集成验证形态选项与缺省（add-iv-workstation-flavors 2.2）：summary 提供
  // 可用形态（capabilities）与端点实况类型（viewer_kind），config 提供
  // iv.flavor 缺省。拉取失败按仅 windows 处理（选择器不渲染、请求零变化）；
  // nameSpec 切换不重挂载，迟到响应以 cancelled 守卫丢弃。
  useEffect(() => {
    let cancelled = false;
    void getPlaygroupSummary()
      .then((summary) => {
        if (cancelled) return;
        setIvFlavors(deriveIvFlavorOptions(summary?.capabilities));
        // null 也入 map：登记了端点但无 viewer 的形态（如 SSH 工位未提供
        // 终端页）与「summary 未命中该端点」区分——后者回退轮次 flavor。
        const kinds: Record<string, 'vnc' | 'terminal' | null> = {};
        for (const ep of summary?.endpoints || []) {
          kinds[ep.id] = ep.viewer_kind ?? null;
        }
        setIvViewerKinds(kinds);
      })
      .catch(() => {
        if (cancelled) return;
        setIvFlavors(['windows']);
        setIvViewerKinds({});
      });
    void getConfig(name)
      .then((cfg) => {
        if (!cancelled) setIvConfiguredFlavor(cfg?.iv?.flavor || 'windows');
      })
      .catch(() => {
        if (!cancelled) setIvConfiguredFlavor('windows');
      });
    return () => { cancelled = true; };
  }, [name]);

  const toggleAlert = (id: string) => {
    setExpandedAlerts((prev) => {
      const next = new Set(prev);
      if (next.has(id)) {
        next.delete(id);
      } else {
        next.add(id);
      }
      return next;
    });
  };

  // SSE 订阅移交 useStreamEvents 共享单源（code-review item 97a49df83a67）：
  // 连接管理（name/spec 缺失经 enabled 门控不订阅、SPEC 切换经 resetKey 重建）、
  // JSON 解析守卫（含字面量 "null" 报文丢弃）、迟到事件 live 哨与卸载 close 由
  // hook 承担；onOpen/onError 维持原空缺——EventSource 原生自动重连 + 30s 心跳
  // 兜底已覆盖断连面，无降级动作
  const registerStreamEvent = useStreamEvents<{
    type?: string; project?: string; spec?: string;
    data?: SpecDetail; details?: Record<string, SpecDetail>;
  }>({ enabled: !!name && !!spec, resetKey: `${name}/${spec}` });

  useEffect(() => {
    if (!name || !spec) return;

    // SPEC 快速切换（renderSpecSwitch 内 history.push）不重挂载本组件，
    // scenarioFilter 等本地过滤态会跨 SPEC 残留：上一 SPEC 选中的「失败」
    // 过滤原样作用于新 SPEC 场景列表（列表页过滤粘性在 URL query、此处为
    // 隐式残留）。随 [name, spec] 变更归零（code-review item 3c54c109b5f6）；
    // expandedAlerts 按告警 id、cancelNotices 按 run_id 索引，失效键多为
    // 无害空读，不重置
    setScenarioFilter('');

    // SSE 热更新：后台刷新必须静默原位进行——不能走 setLoading（整页被
    // Spin 替换再重建，交互状态全丢、agent 运行期间页面持续闪烁）。
    // applyDetail 以 JSON 内容判等，数据无变化时跳过 setState 避免无谓重渲染。
    const lastDetailRef = { current: '' };
    // 已应用详情的单调时序标记：REST 快照的服务端读取可能早于已落地的 SSE
    // 事件、响应却晚于事件返回——仅 JSON 内容判等拦不住「内容确实变旧」的
    // 回写（详情视图短暂回跳旧态，需等下一条 SSE 或 30s 心跳才自愈）。SSE
    // 每次实际写入时前进序号，REST 响应落地前与发出时的基线比对，序号已
    // 前进即整表丢弃本次快照（code-review item d5c13e7ab70c）。该守卫是单向
    // 的：存在对称反向窗口——SSE 事件在服务端早于 REST 读取生成（内容较旧）
    // 却更晚送达落地，更新的 REST 快照被同一条件误丢。前端无从判别两端数据
    // 新旧（事件无时间戳），丢弃时经 scheduleRePull 补一次节流重拉收敛，
    // 不再依赖下一条 SSE / 30s 心跳自愈（code-review item 63278f4244d9）
    let appliedSeq = 0;
    const applyDetail = (data: SpecDetail) => {
      const serialized = JSON.stringify(data);
      if (serialized === lastDetailRef.current) return;
      lastDetailRef.current = serialized;
      appliedSeq += 1;
      setDetail(data);
    };
    // effect 随 [name, spec] 重挂载时同步换成新闭包（序号/判等基线随 SPEC 归零）
    applyDetailRef.current = applyDetail;

    // SPEC 下拉快速切换时本 effect 重挂载，cancelled 丢弃被取代作用的迟到
    // 响应，防止旧 SPEC 的详情经 getSpecDetail 写入新页面状态（同文件
    // fetchProposalWhy/getSpecs effect 同模式）
    let cancelled = false;

    // 详情轮询/确认心跳（SSE 触发的 throttledLoad → 本函数）统一经
    // getSpecDetail → request() 封装发出——本文件不直连 fetch。request() 的
    // ETag 条件请求通道（add-dashboard-paging-and-etag 3.1）对详情端点透明
    // 生效：数据源未变时服务端回 304，request() 原样返回缓存 JSON，
    // applyDetail 的内容判等照常短路 setState——心跳空转零 body 传输、零重渲染。
    // [fenix-ignore:86be6fff51e0] 心跳/SSE 节流/补偿重拉并发在飞属记录性观察：appliedSeq
    // 时序守卫兜住不回写旧态、304 使空转成本趋零，加单飞去重反引入新竞态面，维持现状
    const load = async (initial = false) => {
      // 时序基线：await 期间若有 SSE 详情落地（appliedSeq 前进），本次 REST
      // 快照相对已应用内容已过期，落地时整表丢弃、不把页面拉回旧态
      const seqAtRequest = appliedSeq;
      try {
        const data = await getSpecDetail(name, spec);
        if (cancelled) return;
        // 丢弃分支见 appliedSeq 注释的反向窗口说明；scheduleRePull 声明在
        // 本函数之后（下方 SSE 节流段）：仅 await 之后运行时求值，effect
        // 同步体此时已执行完，与 loadSpecAlerts 的前向引用同一纪律
        if (appliedSeq === seqAtRequest) applyDetail(data);
        else scheduleRePull();
        // 拉取成功即复位错误，不限首载：首载失败进入数据区错误 Alert 后 SSE
        // 心跳触发的后台 load 仍在跑，若只在首载清错页面将永远停在错误页、
        // 无法随数据恢复自愈（code-review item f11b7ed7d05a）
        setError('');
      } catch (e) {
        // 后台刷新失败静默保留旧视图（dashboard-shell-first-loading D2.3：
        // data !== null 不回退占位），只有首载失败（detail 仍为 null）才在
        // 数据区原位呈现错误提示 + 重试入口
        if (initial && !cancelled) setError(e instanceof Error ? e.message : String(e));
      }
    };

    void load(true);

    // watcher 的 detail/state 事件自带完整详情可直接采用；
    // run_meta/refresh 只带轻量通知，节流后重拉 REST（与 list.tsx 同策略）。
    // 节流无尾沿补偿：500ms 窗口内到达的最后一条轻量通知被丢弃不补拉，但
    // refresh 为全局心跳兜底信号、事件流持续到来，最终一致性可恢复，仅存在
    // 一段滞后窗口。属信息级且自愈，不设尾沿定时器（code-review item
    // 6058215a190e）
    let lastRefresh = 0;
    const throttledLoad = () => {
      const now = Date.now();
      if (now - lastRefresh < REFRESH_THROTTLE_MS) return;
      lastRefresh = now;
      void load();
    };
    // REST 快照被时序守卫丢弃后的补偿重拉：单飞尾沿定时器，同一时刻至多一个
    // 待决重拉——活跃 run 期间 SSE 连续落地导致的连续丢弃合并为一次，防重拉
    // 风暴。与 throttledLoad 刻意不同必须设尾沿：refresh 类信号有事件流持续
    // 到来自愈，而被丢弃的快照没有后续信号兜底，不补拉则旧态窗口退回 30s 心跳
    let rePullTimer: ReturnType<typeof setTimeout> | null = null;
    const scheduleRePull = () => {
      if (rePullTimer !== null) return;
      rePullTimer = setTimeout(() => {
        rePullTimer = null;
        void load();
      }, REFRESH_THROTTLE_MS);
    };
    // SSE 端点经 useStreamEvents 走 services/dashboard 的 STREAM_URL 单源，
    // 不写字面量（code-review item 2099376c1f44，同 list.tsx / QualityTab；
    // 装配样板收敛 item 97a49df83a67：解析守卫与连接生命周期移交 hook）
    registerStreamEvent((msg) => {
      if (msg.type === 'detail' && msg.project === name && msg.spec === spec && msg.data) {
        applyDetail(msg.data);
        return;
      }
      if (msg.type === 'state' && msg.project === name) {
        // spec 来自路由参数，details 查找用 hasOwnProperty 自有键防御
        // （code-review item 9aea22a9ee35，口径同 SpecTimeline AdminNode 的
        // SEV_LABEL / codeFixGuidance.isKnownReason）：spec 名恰为
        // constructor 等继承键时普通查找命中函数，会把垃圾值写进 detail state
        const d = Object.prototype.hasOwnProperty.call(msg.details ?? {}, spec) ? msg.details![spec] : undefined;
        if (d) {
          applyDetail(d);
          return;
        }
        // 本 SPEC 条目未变但项目有变化（如日志新增/其他 SPEC 变更）：
        // 时间轴取自日志，节流重拉兜底（与 list.tsx 同策略）
        throttledLoad();
      }
      // run_meta 负载带 project（watcher 仅在状态转换时广播）：只响应本项目，
      // 多项目宿主上其他项目的 run 转换不再触发本页重拉（code-review item
      // 844dd6f5108b）；refresh 是全局心跳/兜底信号，负载无 project，不过滤
      if ((msg.type === 'run_meta' && msg.project === name) || msg.type === 'refresh') {
        throttledLoad();
      }
      // admin_activities：AdminMonitor 新写入人工升级告警时按 project 广播——长驻
      // 本页期间新升级的告警（含需裁决的 choices）实时上屏，与 overview 横幅的
      // 实时告警口径一致（code-review item b16075711be1）；帧只带 project，
      // spec 归属由 loadSpecAlerts 按当前路由值过滤，重复触发幂等
      if (msg.type === 'admin_activities' && (!msg.project || msg.project === name)) {
        // loadSpecAlerts 声明在本 effect 之后（组件体后段）：闭包内引用仅
        // 运行时求值，且其身份只随 [name, spec] 变化，与 effect 重建时机一致
        void loadSpecAlerts();
      }
    });
    // 30s 轮询兜底（对齐 list.tsx 心跳模式）：服务端连接数满回 503 时浏览器
    // EventSource 对非 200 响应永久停止重连，而本页 throttledLoad 只由 SSE 消息
    // 触发——SSE 建立失败/彻底断开后详情将静默停止刷新。SSE 正常时 load 被
    // request() 的 ETag 304 + applyDetail 内容判等短路，心跳空转零 body、零重渲染
    // （code-review item d20c72c42c89）
    const hb = setInterval(() => void load(), HEARTBEAT_MS);
    return () => {
      cancelled = true;
      clearInterval(hb);
      if (rePullTimer !== null) clearTimeout(rePullTimer);
    };
  }, [name, spec, registerStreamEvent]);

  // SPEC 快速切换（同实例不重挂载）骨架复位（dashboard-shell-first-loading
  // 3.1 / v3-spec-detail-page「切换 SPEC 复位骨架」）：随 [name, spec] 变更把
  // detail/error 复位为 null——旧 SPEC 内容立即移除、卡槽骨架重现，不沿用
  // 上一 SPEC 的内容；告警信息条同步清空（原 loadSpecAlerts effect 的切换
  // 清空职责收编至此，code-review item 8679562dec5e 同口径）；specList 属
  // 上一项目下拉数据，一并清空（下次展开按新项目经 specSwitchCache 取数）。
  // 置于主加载 effect 之后声明：同一 commit 内先于其异步 applyDetail 执行，
  // 复位不会被本 SPEC 的在途旧快照覆盖（applyDetail 内容判等基线随主 effect
  // 重挂换新闭包，与复位序解耦）。
  useEffect(() => {
    setDetail(null);
    setError('');
    setSpecAlerts([]);
    setSpecList([]);
  }, [name, spec]);

  const { message } = App.useApp();

  // 本 SPEC 的人工升级告警（未处理），拉取失败静默不影响主视图
  const loadSpecAlerts = useCallback(() => {
    getAlerts()
      .then((d) => {
        // 卸载守卫：组件已卸载的迟到响应不再写 state（code-review item 3715a5ab7677）
        if (unmountedRef.current) return;
        // 迟到响应守卫：等待期间已切换 SPEC → 丢弃旧告警列表，不串页（与
        // handleClearInfo / 告警裁决 onResolved 对 setDetail 的守卫同型，
        // code-review item b11dfba1da23）
        if (nameSpecRef.current.name !== name || nameSpecRef.current.spec !== spec) return;
        setSpecAlerts((d.alerts || []).filter((a) => a.project === name && a.spec === spec));
      })
      .catch(() => {});
  }, [name, spec]);

  // 告警请求退出争用窗口（dashboard-shell-first-loading 3.3 / D3.2）：getAlerts
  // 原在详情页挂载期与 getSpecDetail 同窗并发（GIL 下把 82KB 关键请求饿死），
  // 改为 detail 首次非空后发射一次。判定键 = detail !== null（R6：REST 或 SSE
  // applyDetail 任一通道先落地同样触发，不以 REST loading 收口为键）；切换 SPEC
  // 后经复位 effect detail 归 null，本 effect 随新 SPEC 数据落地再发射一次。
  // 既有卸载守卫与 nameSpecRef 迟到守卫保留在 loadSpecAlerts 内；admin_activities
  // SSE 事件的按需重拉（主 effect 分发）与清除/裁决后的刷新调用点不变。
  // MUST NOT 改用 /api/alerts?project= 分支（口径不同：全记录、无 project 字段、
  // 无 choices 注入，会使裁决下拉退化为「知道了」形态）。
  const alertsLaunchedRef = useRef(false);
  useEffect(() => {
    alertsLaunchedRef.current = false;
  }, [name, spec]);
  useEffect(() => {
    if (detail === null || alertsLaunchedRef.current) return;
    alertsLaunchedRef.current = true;
    loadSpecAlerts();
  }, [detail, loadSpecAlerts]);

  // 任务背景描述懒加载（proposal ## Why），spec 切换时重取
  useEffect(() => {
    // 下拉快速切换 SPEC 不重挂载本组件，旧描述会残留渲染到新响应返回才被
    // 覆盖：随 [name, spec] 变更先复位（与主 effect 的 scenarioFilter 复位
    // 同口径，code-review item 0947e28834f6）
    setProposalWhy(null);
    let cancelled = false;
    if (!name || !spec) return;
    fetchProposalWhy(name, spec).then((text) => {
      if (!cancelled) setProposalWhy(text);
    });
    return () => {
      cancelled = true;
    };
  }, [name, spec]);

  // 下拉快速切换数据源：按需拉取（dashboard-shell-first-loading 3.2 / D3.1，
  // 用户指令「不自动调用、点击切换时调用」）。挂载期不再拉取——原「项目变化时
  // 拉一次」effect 退役（712KB 全量摘要在挂载期与 getSpecDetail 争用 GIL）；
  // 首次展开下拉时经 specSwitchCache 读缓存：命中未过期直接渲染零请求、过期
  // 先显缓存再同窗后台重校验原地更新、无缓存面板内 loading。失败静默空列表
  // （与「无其他 SPEC」空态共用渲染，不另加错误文案），不写缓存（下次展开
  // 重试）。在飞防重：同项目在飞期间重复展开不并发重拉；迟到响应经
  // nameSpecRef 路由值比对丢弃（切换项目后的旧响应不写新页）。
  const switchInflightRef = useRef<string | null>(null);
  const loadSpecSwitchList = useCallback(() => {
    const project = name;
    if (!project || switchInflightRef.current === project) return;
    switchInflightRef.current = project;
    setSwitchLoading(true);
    getSpecs(project)
      .then((d) => {
        const list = d.specs || [];
        setSpecSwitchCache(project, list);
        if (unmountedRef.current) return;
        if (nameSpecRef.current.name !== project) return;
        setSpecList(list);
      })
      .catch(() => {
        if (unmountedRef.current) return;
        if (nameSpecRef.current.name !== project) return;
        setSpecList([]);
      })
      .finally(() => {
        if (switchInflightRef.current === project) switchInflightRef.current = null;
        if (!unmountedRef.current && nameSpecRef.current.name === project) setSwitchLoading(false);
      });
  }, [name]);

  // 下拉展开/收起：首次展开时按需拉取（数据未到不再阻碍箭头渲染，箭头常驻）。
  const handleSwitchOpenChange = (open: boolean) => {
    setSwitchOpen(open);
    if (!open || !name) return;
    const entry = getSpecSwitchCache(name);
    if (entry) {
      // 命中缓存：立即渲染（无 loading）；超过 30s 同窗后台重校验原地更新
      setSpecList(entry.list);
      if (isSpecSwitchCacheStale(entry)) loadSpecSwitchList();
      return;
    }
    // 无缓存：面板 loading，响应后渲染并写入缓存
    setSpecList([]);
    loadSpecSwitchList();
  };

  // 详情页头部状态标签（add-blocked-repairing-display 2.3）：blocked 处置相位
  // 三态与主列表同源（dashboard.ts blockedPhaseMeta 单源，无平行实现）——
  // repairing→修复中蓝、queued→排队中橙、缺席/null/非法值→阻塞红原样
  const statusInfo = blockedPhaseMeta(detail);

  // 形态选项与缺省（add-iv-workstation-flavors 2.2）：仅一个可用形态时
  // 确认层与请求逐字节不变（不传 flavor）；多形态以受控 Modal + Select 承载
  // （antd Popconfirm 内嵌 Select 的下拉点外部会收起确认层）。
  const ivHasMultipleFlavors = ivFlavors.length > 1;
  const ivDefaultFlavor = selectIvFlavor(ivFlavors, ivConfiguredFlavor);

  // 触发集成验证追加轮（add-integration-verify 4.3）：受理→成功提示并刷新
  // 详情；未安装→警告提示（后端 200 + {ok:false, installed:false}）；形态未
  // 就绪→警告提示（200 + {ok:false, flavor_unavailable:true}）；其余失败→
  // 错误提示。刷新走 handleClearInfo 同款 getSpecDetail + applyDetailRef 直拉
  //（effect 内 load 不在组件作用域）；两次 await 返回后各设一道 nameSpecRef
  // 迟到响应守卫（比照 handleClearInfo / 告警裁决 onResolved 同款纪律，
  // code-review item cfc21f0a8078）：切换不重挂载本组件、闭包 name/spec 是
  // 调用时刻值，在飞期间已切换 SPEC → 提示与详情写入一并静默丢弃，不串页
  //（本通道的 fresh 快照会推进 appliedSeq 判等基线，序号守卫拦不住，见下）
  const handleIvTrigger = async (flavor?: string) => {
    // 在飞防重：ivTriggeringRef 同帧原子短路（比照 clearingRef 口径，
    // code-review item 75bbdc61fb9c），state 型守卫拦不住同帧连点
    if (ivTriggeringRef.current) return;
    ivTriggeringRef.current = true;
    setIvTriggering(true);
    try {
      const resp = await triggerIntegrationVerify(name, spec, flavor);
      // 迟到响应守卫：等待期间已切换 SPEC → 成功/失败提示一并静默丢弃，
      // 不弹在已切换后的页面（同 hook 保存错误提示处理口径，
      // code-review item 1ba3cd3fac5f）
      if (nameSpecRef.current.name !== name || nameSpecRef.current.spec !== spec) return;
      if (resp.ok) {
        message.success(intl.formatMessage({ id: 'projects.detail.iv.triggerOk' }));
        // 刷新与触发分开捕获（code-review item 44df63f0cd2c，对齐 handleClearInfo
        // 898eb44cb047 先例）：轮次已受理成功，紧随其后的详情补拉失败不得落入外层
        // catch 误报为「触发失败」诱导重复触发；降级 warning，等 5 秒延时补拉自愈
        try {
          const fresh = await getSpecDetail(name, spec);
          // 迟到响应守卫：二次等待期间已切换 SPEC → 丢弃旧 SPEC 详情，
          // 不经新闭包 applyDetail 写入新页 state
          if (nameSpecRef.current.name !== name || nameSpecRef.current.spec !== spec) return;
          applyDetailRef.current(fresh);
        } catch (err) {
          // 刷新失败提示同守卫：切换后的 warning 同样不该弹在新 SPEC 页面
          if (nameSpecRef.current.name !== name || nameSpecRef.current.spec !== spec) return;
          message.warning(intl.formatMessage({ id: 'projects.detail.iv.refreshFailed' }, { msg: err instanceof Error ? err.message : String(err) }));
        }
        // 轮次台账落盘异步于受理响应（daemon 消费信号 → 开轮写 <n>.json），
        // 紧随其后的首轮刷新可能早于台账创建而看不到新轮节点；延时补一次
        ivRefreshTimerRef.current = window.setTimeout(() => {
          // 卸载守卫：5 秒内已离开页面 → 不再补拉（句柄另在卸载清理 effect
          // 中 clearTimeout，双保险）（code-review item 2d35d309e22a）
          if (unmountedRef.current) return;
          if (nameSpecRef.current.name !== name || nameSpecRef.current.spec !== spec) return;
          void getSpecDetail(name, spec).then((later) => {
            if (unmountedRef.current) return;
            if (nameSpecRef.current.name !== name || nameSpecRef.current.spec !== spec) return;
            applyDetailRef.current(later);
          }).catch(() => {});
        }, 5000);
      } else if (resp.flavor_unavailable) {
        // 200 + ok:false 的契约内受理拒绝：明确提示不发起轮次（无 5xx）
        message.warning(intl.formatMessage(
          { id: 'projects.detail.iv.flavorUnavailable' },
          { flavor: resp.flavor || flavor || ivDefaultFlavor },
        ));
      } else if (resp.installed === false) {
        message.warning(resp.reason || intl.formatMessage({ id: 'projects.detail.iv.notInstalled' }));
      } else {
        message.warning(resp.reason || intl.formatMessage({ id: 'projects.detail.iv.triggerFailed' }, { msg: 'unknown' }));
      }
    } catch (err) {
      // 迟到响应守卫：触发请求失败且等待期间已切换 SPEC → 错误提示一并静默
      //（同上方成功/失败提示口径，不弹在已切换后的页面）
      if (nameSpecRef.current.name !== name || nameSpecRef.current.spec !== spec) return;
      message.error(intl.formatMessage({ id: 'projects.detail.iv.triggerFailed' }, { msg: err instanceof Error ? err.message : String(err) }));
    } finally {
      ivTriggeringRef.current = false;
      setIvTriggering(false);
    }
  };

  // 下拉快速切换项：项目下除当前 SPEC 外的其他未归档 SPEC。
  // archived 缺省（旧后端）按未归档处理，与列表页 !!s.archived 过滤语义一致。
  // 过滤语义不变；数据未到（首次展开在飞）时面板显示 loading，已到且为空
  // （或拉取失败静默空列表）显示「无其他 SPEC」空态——数据已到的真实空态，
  // 不违反假空态红线（dashboard-shell-first-loading）。
  const otherSpecs = specList.filter((s) => s.name !== spec && !s.archived);

  // 下拉快速切换面板（表格形式）：SPEC 名称（过长截断 + 悬停提示） + 状态标签（blockedPhaseMeta 同列表页三态语义）。
  // 面板宽度上限 360px 且移动端不超出视口（max-width: calc(100vw - 32px)），内容区限高滚动。
  const renderSpecSwitch = () => (
    <div
      className="spec-quick-switch-panel"
      style={{
        width: 360,
        maxWidth: 'calc(100vw - 32px)',
        background: token.colorBgContainer,
        border: `1px solid ${token.colorBorderSecondary}`,
        borderRadius: 8,
        boxShadow: '0 6px 16px 0 rgba(0, 0, 0, 0.08), 0 3px 6px -4px rgba(0, 0, 0, 0.12)',
        overflow: 'hidden',
      }}
    >
      <div style={{ maxHeight: '60vh', overflow: 'auto', padding: 4 }}>
        {switchLoading && specList.length === 0 ? (
          // 无缓存的首次展开：面板内 loading（用户明示打开的瞬态面，局部
          // Spin 形态属 D2 规则 2 的内联提示口径，可容忍 0.5–1s）
          <div style={{ display: 'flex', justifyContent: 'center', padding: '18px 0' }}>
            <Spin size="small" />
          </div>
        ) : otherSpecs.length > 0 ? (
          otherSpecs.map((s) => {
          // 快速切换下拉状态标签与主列表三态语义一致（同源 blockedPhaseMeta，
          // add-blocked-repairing-display 2.3）
          const m = blockedPhaseMeta(s);
          return (
            <div
              key={s.name}
              className="spec-quick-switch-row"
              role="button"
              tabIndex={0}
              onClick={() => {
                setSwitchOpen(false);
                // 项目名/SPEC 名经 URL 编码再拼路径（项目名取目录名，可含 #/?/% 等），
                // 与 index.tsx 的 encodeURIComponent 口径对齐（code-review item 90704bcf4e7b）
                history.push(`/projects/${encodeURIComponent(name)}/${encodeURIComponent(s.name)}`);
              }}
              onKeyDown={(e) => {
                // 键盘可达（code-review item cadf21251f15）：Enter/Space 触发与点击
                // 相同的跳转，preventDefault 防空格滚动页面（与 ProjectCards 项目名
                // 跳转同口径）
                if (e.key === 'Enter' || e.key === ' ') {
                  e.preventDefault();
                  setSwitchOpen(false);
                  history.push(`/projects/${encodeURIComponent(name)}/${encodeURIComponent(s.name)}`);
                }
              }}
              style={{
                display: 'flex',
                alignItems: 'center',
                gap: 12,
                padding: '8px 10px',
                borderRadius: 6,
                cursor: 'pointer',
                color: 'inherit',
              }}
            >
              <Typography.Text ellipsis={{ tooltip: s.name }} style={{ flex: 1, minWidth: 0, fontSize: 13 }}>
                {s.name}
              </Typography.Text>
              {/* 执行模式列：单源 ModeTag compact 形态（code-review item 504cf2d4b647，
                  fast-track 单 run 全包，存量无 mode 字段按完整模式） */}
              <ModeTag mode={s.mode} compact />
              <OutlinedTag tone={m.tone}>{m.label}</OutlinedTag>
            </div>
          );
        })
        ) : (
          // 数据已到且无其他未归档 SPEC（或拉取失败静默空列表）：面板内真实
          // 空态；箭头按钮保留（spec-detail-quick-switch「箭头常驻」契约）。
          // 文案走 intl 目录 zh/en 双登记（projects.detail.switch.empty）。
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={intl.formatMessage({ id: 'projects.detail.switch.empty' })}
            style={{ padding: '12px 0' }}
          />
        )}
      </div>
    </div>
  );

  // 富标题组合（unified-page-title-bar D6 整体迁移）：返回箭头 + SPEC 名 +
  // 模式/状态 Tag + 快速切换下拉作为 ReactNode 整体传入 PageTitleBar title
  // 槽位——控件对富节点透明不拆解重组，快速切换下拉保持在 SPEC 名旁
  // （spec-detail-quick-switch 契约延续），wrap 语义在行壳位内继续成立
  // （mobile-detail-header-density 载体迁移）。位置指示由标题本身承担
  // （全局面包屑已退役）。
  //
  // 中文标题下方行（2026-11-06 用户指令「中文标题放在英文标题下方」，v2
  // specDetail 同款）：详情响应 title 作为块级第二行收进富标题内部（同列表
  // 名称列副标题行形态：次级字号/色/单行省略），不经 subtitle 槽——槽位行尾
  // 跟随是概览等页副标题形态，详情中文标题要的是确定性换行位置。title 缺失
  // 不渲染（缺失容错与列表规则一致）；移动端隐藏（同 subtitle 槽既有规则，
  // 页级 gate）；参数缺失/loading/error 分支 detail 必为空、自然不渲染。
  // 同日用户指令「模式标签/状态标签/下拉箭头垂直居中」两连落地：首版 Space
  // align center 只让标签在首行内互相对齐（量测标签簇中心 21px vs 标题栏中心
  // 28px，仍偏高 7px）——改两列结构：左列（英文名+中文下方行）、右簇（Tag+
  // 下拉，Space 保留 size 8/wrap）分列，外层 alignItems center 使右簇随标题
  // 块整体取中（v2 specDetail 同款）；窄视口外层 wrap 右簇下坠（同旧形态）。
  // 标题行文本（add-locale-driven-artifacts-and-titles 4.2）：双语标题按界面
  // 语言选择（pickSpecTitle 单源，当前语言缺失回退另一语言），双缺失返回空串
  // 不渲染副标题行——主行已显示 spec name。
  const detailTitle = pickSpecTitle(detail, spec, intl.locale);
  const richTitle = (
    <span style={{ display: 'flex', alignItems: 'center', flexWrap: 'wrap', columnGap: 8, rowGap: 2, minWidth: 0 }}>
      <span style={{ display: 'block', minWidth: 0 }}>
        <span style={{ display: 'block' }}>{spec}</span>
        {!isMobile && detailTitle ? (
          <span
            style={{
              display: 'block',
              fontSize: 12,
              fontWeight: 400,
              color: token.colorTextTertiary,
              // 贴排（2026-11-06 用户指令「中文与英文标题之间的间隔缩小」）：
              // 零外边距 + 行高收紧 14px，只留行盒固有半行距（v2 specDetail 同款）
              lineHeight: '14px',
              // 定宽技巧同 v2：width 0 不参与左列 max-content 定宽、minWidth
              // 100% 撑回列宽（列宽只由英文名决定，右簇不被标题行宽度推开）
              width: 0,
              minWidth: '100%',
              whiteSpace: 'nowrap',
              overflow: 'hidden',
              textOverflow: 'ellipsis',
            }}
          >
            {detailTitle}
          </span>
        ) : null}
      </span>
      {/* 右簇移动端不渲染（2026-11-06 用户指令「移动端设备样式中只显示标题」
          ——模式/状态 Tag 与快速切换下拉全hide，中文下方行既有移动端隐藏同门；
          快速切换移动端无入口为该指令显式接受），桌面随标题块整体垂直居中 */}
      {!isMobile ? (
        <Space size={8} align="center" wrap style={{ flexShrink: 0 }}>
          {/* add-fast-track-mode（task 7.2）：执行模式标记——单源 ModeTag
              （code-review item 504cf2d4b647），fast-track 单 run 全包，其余
              （含存量无 mode 字段的 spec）统一展示「完整模式」，可辨识两条路径。
              ModeTag 依赖 detail 的标签随槽隐藏（dashboard-shell-first-loading
              3.1）：detail===null 时不渲染（null 传入会误显示「完整模式」） */}
          {detail && <ModeTag mode={detail.mode} />}
          {detail?.status && (
            <OutlinedTag tone={statusInfo.tone}>{statusInfo.label}</OutlinedTag>
          )}
          {/* 集成验证（立项声明）徽标（add-integration-verify 4.3）：.spec.yaml
              声明 integration_verify: true 时显示（spec_detail fail-open 下发），
              形态对齐 prototype/ 锚 iv-spec-badges（purple Tag） */}
          {detail?.integration_verify_declared && (
            <Tooltip title={intl.formatMessage({ id: 'projects.detail.iv.badgeTip' })}>
              <Tag color="purple" style={{ marginInlineEnd: 0 }}>
                {intl.formatMessage({ id: 'projects.detail.iv.badge' })}
              </Tag>
            </Tooltip>
          )}
          {/* 「发起集成验证」按钮（2026-12-14 由「触发集成验证」改名）原在此
              头部右簇（add-integration-verify 4.3）；
              2026-12-11 批注会话 dashboard-spec-detail 用户指令移至运行时间轴
              右下角——见 renderTimeline 的 SpecTimeline footer 插槽 */}
          {/* 快速切换箭头常驻（dashboard-shell-first-loading 3.2 / D3.1，用户
              选定方案 A）：退役「仅有当前一个 SPEC 不展示箭头」契约——按需
              拉取后挂载期不再知道项目下有无其他 SPEC，无法也无需要判定；
              单 SPEC 项目展开显示「无其他 SPEC」面板内空态。spec-detail-
              quick-switch 旧契约「数据不可用时不展示箭头」同步退役。 */}
          <Dropdown trigger={['click']} placement="bottomLeft" popupRender={renderSpecSwitch} open={switchOpen} onOpenChange={handleSwitchOpenChange}>
            <Button
              type="text"
              size="small"
              icon={<DownOutlined />}
              title={intl.formatMessage({ id: 'projects.detail.switchSpec' })}
              aria-label={intl.formatMessage({ id: 'projects.detail.switchSpec' })}
              style={{ paddingInline: 4, minWidth: 24, minHeight: 24 }}
            />
          </Dropdown>
        </Space>
      ) : null}
    </span>
  );
  const backToList = () => {
    // 返回列表优先历史回退：列表页过滤态承载在 URL query 上
    // （add-spec-list-filter-stickiness），push 裸 URL 会新开无参历史条目，
    // 列表重挂载时过滤归零；仅直达打开（无应用内历史）时兜底 push。
    // 币值守卫（code-review item 1c4f3c30258d）：window.history.length 是
    // 会话级计数——外链/重定向链进入时 length>1 但上一条目在应用外，
    // history.back() 会退出 dashboard 或落在无关页面；react-router v6 的
    // location.key !== 'default' 才表示本条目由应用路由推入（存在应用内
    // 上一条目），刷新后 key 复位为 default，此时兜底 push 不会退出应用。
    if (location.key !== 'default') history.back();
    // 项目名经 URL 编码再拼路径，与 index.tsx 的 encodeURIComponent 口径对齐
    // （code-review item 90704bcf4e7b）
    else history.push(`/projects/${encodeURIComponent(name)}`);
  };

  // 首载失败重试入口（dashboard-shell-first-loading 3.1，数据区原位 Alert +
  // 重试）：主加载 effect 内 load 不在组件作用域，走 handleClearInfo 同款
  // getSpecDetail + applyDetailRef 直拉（经 applyDetail 通道写保序号/判等基线
  // 一致；返回后设 nameSpecRef 迟到守卫，同 handleIvTrigger 纪律）。失败保持
  // 错误提示可再试；SSE 心跳兜底重拉仍在跑，亦可随数据恢复自愈。
  const handleDetailRetry = async () => {
    try {
      const fresh = await getSpecDetail(name, spec);
      if (unmountedRef.current) return;
      if (nameSpecRef.current.name !== name || nameSpecRef.current.spec !== spec) return;
      applyDetailRef.current(fresh);
      setError('');
    } catch {
      // 重试失败：错误提示保持原位，等下一次心跳或再次点击重试
    }
  };

  // 参数缺失防御（code-review item 5aa57e968aad）：路由匹配成功但 name/spec
  // 为空时主加载 effect 直接 return，页面将停留在骨架态无人填充。守卫须放在
  // 全部 hook 之后（条件 return 前置会破坏 hook 顺序，同 ClaudeOutputPane），
  // 以参数缺失提示兜底。
  if (!name || !spec) {
    return (
      <><PageTitleBar title={richTitle} back={backToList} /><PageContainer title={false} breadcrumbRender={false} pageHeaderRender={false}>
        <Alert type="warning" showIcon message={intl.formatMessage({ id: 'projects.detail.missingParams.title' })} description={intl.formatMessage({ id: 'projects.detail.missingParams.desc' })} />
      </PageContainer></>
    );
  }

  // 整页 loading Spin 门已随「壳先出、数据后填」模型删除（dashboard-shell-
  // first-loading 3.1）：detail === null 时不再早退，页面框架（标题栏、卡框、
  // 页签条）照常渲染、数据区各卡槽渲染静态骨架（见下方渲染体槽级条件渲染）。

  // 首载失败（error && detail === null）：数据区原位 Alert + 重试（D2.3）；
  // detail !== null 的后台刷新失败维持「静默保留旧视图」口径（error 已被
  // load() 成功路径复位，且此处不再拦截）。SSE 心跳触发的后台 load 在失败后
  // 仍在跑，点重试或等心跳均可随数据恢复自愈（code-review item f11b7ed7d05a）。
  if (error && detail === null) {
    return (
      <><PageTitleBar title={richTitle} back={backToList} /><PageContainer title={false} breadcrumbRender={false} pageHeaderRender={false}>
        <Alert
          type="error"
          showIcon
          message={intl.formatMessage({ id: 'projects.detail.loadFailedTitle' })}
          description={error}
          action={
            <Button size="small" onClick={() => { void handleDetailRetry(); }}>
              {intl.formatMessage({ id: 'common.retry' })}
            </Button>
          }
        />
      </PageContainer></>
    );
  }

  // 格式化函数见 @/utils/tokens（fmtMillions / fmtInputTokens）

  // 告警标记人工已处理（同 overview 横幅）；成功后刷新本 SPEC 告警。
  // 同一告警在飞即短路（markHandledInFlightRef 按告警 id 分键判断+置位，
  // code-review item 03dafe97efab / 75bcd3ef3540），finally 复位后仍照常
  // 刷新一次告警列表
  const handleMarkAlertHandled = async (a: AlertItem) => {
    if (markHandledInFlightRef.current.get(a.id)) return;
    markHandledInFlightRef.current.set(a.id, true);
    try {
      await markAlertHandled(a.project, a.id);
      // 迟到响应守卫（item b684b590330a，比照 handleIvTrigger 口径）：await
      // 返回后已切换 SPEC 时静默丢弃提示——SPEC 下拉快速切换不重挂载本
      // 组件，在飞期间切换后提示会弹在已切换的新 SPEC 页面上
      if (nameSpecRef.current.name !== name || nameSpecRef.current.spec !== spec) return;
      message.success(intl.formatMessage({ id: 'projects.detail.markHandled' }));
    } catch (err) {
      if (nameSpecRef.current.name !== name || nameSpecRef.current.spec !== spec) return;
      message.error(intl.formatMessage({ id: 'projects.detail.markFailed' }, { msg: err instanceof Error ? err.message : String(err) }));
    } finally {
      markHandledInFlightRef.current.delete(a.id);
    }
    loadSpecAlerts();
  };

  // 清除 spec 信息（同列表页清除 error）；成功后重拉详情使信息条消失。
  // 清除与刷新分开捕获：「清除失败」只在 clearSpecError 本身失败时出现，清除已
  // 成功后刷新失败不得误报为清除失败、诱导重复提交（code-review item 898eb44cb047）。
  // 在飞防重：clearingRef 同帧原子短路（比照 markHandledInFlightRef 口径，
  // code-review item e64b394f6856），连点「清除」时静默只放行首个调用
  const handleClearInfo = async () => {
    if (clearingRef.current) return;
    clearingRef.current = true;
    try {
      try {
        await clearSpecError(name, spec);
      } catch (err) {
        // 迟到响应守卫（item b684b590330a）：等待期间已切换 SPEC 时静默丢弃
        // 失败提示，不弹在已切换后的新 SPEC 页面（与 handleIvTrigger 同口径）
        if (nameSpecRef.current.name !== name || nameSpecRef.current.spec !== spec) return;
        message.error(intl.formatMessage({ id: 'projects.detail.clearFailed' }, { msg: err instanceof Error ? err.message : String(err) }));
        return;
      }
      // 迟到响应守卫（item b684b590330a）：spec 级操作的「已清除」确认弹在
      // 已切换后的新 SPEC 页面上误导更直接
      if (nameSpecRef.current.name !== name || nameSpecRef.current.spec !== spec) return;
      message.success(intl.formatMessage({ id: 'projects.detail.cleared' }));
      try {
        const fresh = await getSpecDetail(name, spec);
        // 迟到响应守卫：等待期间已切换到另一 SPEC → 丢弃旧详情，不串页
        if (nameSpecRef.current.name !== name || nameSpecRef.current.spec !== spec) return;
        // 经 applyDetail 通道直写：推进 appliedSeq + 更新内容判等基线，使清除落地
        // 前发出的在飞旧快照被序号守卫整表丢弃（code-review item bb989e8b9dff）
        applyDetailRef.current(fresh);
      } catch (err) {
        // 刷新失败提示同守卫：切换后的 warning 同样不该弹在新 SPEC 页面
        if (nameSpecRef.current.name !== name || nameSpecRef.current.spec !== spec) return;
        message.warning(intl.formatMessage({ id: 'projects.detail.clearedRefreshFailed' }, { msg: err instanceof Error ? err.message : String(err) }));
      }
    } finally {
      clearingRef.current = false;
    }
  };

  const openDocModal = (doc: DocType) => {
    setDocInitial(doc);
    setDocModalOpen(true);
  };

  // 计算任务进度
  const taskGroups = detail?.tasks || [];
  const allTasks = taskGroups.flatMap((g) => g.tasks || []);
  // 参数名 task：避让模块级 i18n 助手 t（code-review item 35b8538505c4），回调内
  // 后续补文案时误把任务对象当翻译函数调用
  const completedTasks = allTasks.filter((task) => task.done).length;
  const totalTasks = allTasks.length;

  // 渲染时间轴内容 — state/admin/verify/run 四类节点渲染编排抽至
  // components/SpecTimeline（code-review item fa5ce9f79354，对齐 ProgressBarTile
  // 既有抽取节奏），本组件保留数据流与页签编排；时间轴交互（终止 run/最大化
  // 运行记录/打开验证报告弹窗）经回调 props 注入。空态判断留在此处。
  const renderTimeline = () => {
    // 槽级骨架（dashboard-shell-first-loading 3.1）：detail===null 时时间轴
    // 页签体渲染时间线骨架——「暂无运行时间轴」空态与「发起集成验证」按钮
    // 均为数据已到语义，骨架期不得出现（数据依赖操作按钮随槽不渲染）。
    if (!detail) return <PageSkeletonTimeline items={5} />;
    const timeline = detail?.timeline || [];
    // done/pushed/integrating SPEC「发起集成验证」（add-integration-verify
    // 4.3）：入口在运行时间轴右下角（2026-12-11 批注会话 dashboard-spec-detail
    // 用户指令——点击后新轮节点追加在时间轴末尾，入口紧邻其产物）；时间轴为
    // 空的降级分支同样挂在空态之下，入口不因时间轴无数据而丢失。确认弹层
    // 说明追加轮语义（新容器工位追加一轮/不影响既有 done 结论/容器用后
    // 即毁）；未安装 playgroup 时点击给出未安装提示（后端 200+installed:false）
    //
    // add-iv-workstation-flavors 2.2：可用形态仅 windows 时保持现 Popconfirm
    // 路径与请求形态逐字节不变；多形态时以受控 Modal 承载 Select（不把
    // Select 塞进 Popconfirm——下拉在弹层外点击会收起确认层），选择随触发
    // 请求 flavor 提交。
    const ivTriggerButton = (onClick?: () => void) => (
      <Button type="primary" size="small" loading={ivTriggering} onClick={onClick}>
        {intl.formatMessage({ id: 'projects.detail.iv.trigger' })}
      </Button>
    );
    const ivTriggerEntry =
      detail?.status === 'done' || detail?.status === 'pushed' || detail?.status === 'integrating' ? (
        ivHasMultipleFlavors ? (
          <>
            {ivTriggerButton(() => {
              setIvSelectedFlavor(ivDefaultFlavor);
              setIvFlavorModalOpen(true);
            })}
            <Modal
              open={ivFlavorModalOpen}
              title={intl.formatMessage({ id: 'projects.detail.iv.triggerTitle' })}
              okText={intl.formatMessage({ id: 'projects.detail.iv.triggerOkText' })}
              cancelText={intl.formatMessage({ id: 'common.cancel' })}
              confirmLoading={ivTriggering}
              onOk={() => {
                setIvFlavorModalOpen(false);
                void handleIvTrigger(ivSelectedFlavor);
              }}
              onCancel={() => setIvFlavorModalOpen(false)}
            >
              <div style={{ fontSize: 12, color: 'var(--fenix-ov-text-secondary, #5f6368)', marginBottom: 12 }}>
                {intl.formatMessage({ id: 'projects.detail.iv.triggerDesc' })}
              </div>
              <div style={{ fontSize: 13, marginBottom: 6 }}>
                {intl.formatMessage({ id: 'projects.detail.iv.flavorLabel' })}
              </div>
              <Select
                value={ivSelectedFlavor}
                onChange={(v) => setIvSelectedFlavor(v)}
                style={{ width: '100%' }}
                options={ivFlavors.map((flavor) => ({
                  value: flavor,
                  label: intl.formatMessage({ id: ivFlavorLabelKey(flavor) }),
                }))}
              />
            </Modal>
          </>
        ) : (
          <Popconfirm
            title={intl.formatMessage({ id: 'projects.detail.iv.triggerTitle' })}
            description={intl.formatMessage({ id: 'projects.detail.iv.triggerDesc' })}
            okText={intl.formatMessage({ id: 'projects.detail.iv.triggerOkText' })}
            cancelText={intl.formatMessage({ id: 'common.cancel' })}
            onConfirm={() => { void handleIvTrigger(); }}
          >
            {ivTriggerButton()}
          </Popconfirm>
        )
      ) : null;
    if (!timeline.length) {
      return (
        <>
          <Empty description={intl.formatMessage({ id: 'projects.detail.empty.noRunTimeline' })} />
          {ivTriggerEntry ? (
            <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: 12 }}>{ivTriggerEntry}</div>
          ) : null}
        </>
      );
    }
    return (
      <SpecTimeline
        timeline={timeline}
        isMobile={isMobile}
        name={name}
        spec={spec}
        cancelNotices={cancelNotices}
        onCancelRun={setCancelRunId}
        onViewRecord={(runId, harness) => setRecordRun({ runId, harness })}
        onOpenVerificationReport={() => openDocModal('verification')}
        onOpenIntegrationVerify={(item) => { setIvRound({ ...item, round: item.round ?? 0 }); setIvOpen(true); }}
        viewerKinds={ivViewerKinds}
        footer={ivTriggerEntry}
      />
    );
  };

  // 页签配置
  const tabItems = [
    {
      key: 'timeline',
      label: intl.formatMessage({ id: 'projects.detail.tab.runTimeline' }),
      children: (
        <div style={{ padding: '20px 0' }} className="spec-detail-timeline">
          {renderTimeline()}
        </div>
      ),
    },
    {
      key: 'scenarios',
      label: (
        <span>
          {intl.formatMessage({ id: 'projects.detail.tab.scenarios' })}
          <Badge
            count={detail?.scenarios?.length ?? 0}
            // 徽标不压字（fix-dashboard-dark-theme-ui-defects 4.1）：行内流形态
            // （app.tsx OpsMenuName 同款先例）压掉 .ant-badge-count 缺省角标定位
            // （position:absolute + translate(50%,-50%) 会以 -5px 上提盖住页签
            // 文字），随文字参与排版落在文字右侧
            style={{
              position: 'static',
              transform: 'none',
              display: 'inline-block',
              marginInlineStart: 5,
              verticalAlign: 'top',
            }}
          />
        </span>
      ),
      // 内容渲染抽至 ScenariosTabPane（code-review item 00ecaf2a9bac）：
      // scenarioFilter 仍留在主组件（SPEC 切换归零复位必须够得到），经 props 注入
      children: detail ? (
        <ScenariosTabPane
          scenarios={detail?.scenarios}
          reportError={detail?.report?.error}
          filter={scenarioFilter}
          onFilterChange={setScenarioFilter}
        />
      ) : (
        // 槽级骨架（dashboard-shell-first-loading 3.1）：数据未到渲染行块骨架
        <PageSkeletonTableRows rows={6} />
      ),
    },
    {
      key: 'bugs',
      label: (
        <span>
          {intl.formatMessage({ id: 'projects.detail.tab.bugs' })}
          <Badge
            count={detail?.bugs?.length ?? 0}
            // 徽标不压字：行内流形态（同场景结果页签，4.1 口径一致）
            style={{
              position: 'static',
              transform: 'none',
              display: 'inline-block',
              marginInlineStart: 5,
              verticalAlign: 'top',
            }}
          />
        </span>
      ),
      // 内容渲染抽至 BugsTabPane（code-review item 00ecaf2a9bac），此处只保留编排
      children: detail ? (
        <BugsTabPane
          bugs={detail?.bugs}
          filteredFailures={detail?.filtered_failures}
          name={name}
          spec={spec}
        />
      ) : (
        // 槽级骨架（dashboard-shell-first-loading 3.1）
        <PageSkeletonTableRows rows={4} />
      ),
    },
    {
      key: 'screenshots',
      label: (
        <span>
          {intl.formatMessage({ id: 'projects.detail.tab.screenshots' })}
          <Badge
            count={detail?.screenshots?.length ?? 0}
            // 徽标不压字：行内流形态（同场景结果页签，4.1 口径一致）
            style={{
              position: 'static',
              transform: 'none',
              display: 'inline-block',
              marginInlineStart: 5,
              verticalAlign: 'top',
            }}
          />
        </span>
      ),
      children: detail ? (
        <div style={{ padding: '20px 0' }}>
          {detail?.screenshots && detail.screenshots.length > 0 ? (
            <div>
              <div style={{ marginBottom: 12 }}>
                <Typography.Text type="secondary">
                  {intl.formatMessage({ id: 'projects.detail.screenshotsCount' }, { count: detail.screenshots.length })}
                </Typography.Text>
              </div>
              <Image.PreviewGroup
                items={detail.screenshots.map((s) => ({
                  src: screenshotUrl(name, spec, s.file),
                  alt: s.file,
                }))}
              >
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
                  {detail.screenshots.map((s) => (
                    <Image
                      // 文件名即稳定 key（list_screenshots 目录内文件名唯一）：
                      // 索引 key 在 SSE 增量刷新下错位复用 Image 实例，预览等
                      // 内部状态串到语义已变的截图（对齐 Bug 截图同款修法）
                      key={s.file}
                      src={screenshotUrl(name, spec, s.file)}
                      alt={s.file}
                      width={150}
                      height={100}
                      style={{
                        objectFit: 'cover',
                        // 硬编码浅色边框随主题 token（code-review item 99c497187038，
                        // 同 FilteredFailuresBlock 口径）
                        border: `1px solid ${token.colorBorderSecondary}`,
                        borderRadius: 4,
                        cursor: 'pointer',
                      }}
                      preview={{
                        mask: intl.formatMessage({ id: 'projects.detail.previewMask.preview' }),
                      }}
                    />
                  ))}
                </div>
              </Image.PreviewGroup>
            </div>
          ) : (
            <Empty description={intl.formatMessage({ id: 'projects.detail.empty.noScreenshots' })} />
          )}
        </div>
      ) : (
        // 槽级骨架（dashboard-shell-first-loading 3.1）：截图磁贴位静态骨架卡
        <div style={{ padding: '20px 0', display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(220px, 1fr))', gap: 12 }}>
          <PageSkeletonCards count={4} lines={2} minHeight={110} />
        </div>
      ),
    },
    // Hook 页签始终展示：pushed（终态）spec 仍可查看执行记录，
    // 只是订阅配置转只读（新增/编辑/启停禁用，见 HookManager readOnly）
    {
      key: 'hooks',
      label: <span>Hook</span>,
      children: detail ? (
        <SpecHooksSection name={name} spec={spec} readOnly={detail?.status === 'pushed'} />
      ) : (
        // 槽级骨架（dashboard-shell-first-loading 3.1）
        <PageSkeletonDescriptions rows={4} />
      ),
    },
  ];

  // 成本列三态渲染（code-review item c82855079fcb）：原嵌套三元违反本仓
  // 前端审查规则，比照同组件 renderTimeline 局部渲染函数先例抽 if 逐档
  // 返回（未加载 → — / 已计价 → 金额+未计价 run 提示 / 不可计价 → 提示，
  // 各分支产物自原三元链逐臂平移，渲染输出语义不变）
  const renderCostCell = () => {
    if (!detail) return '—';
    if (detail.cost_summary?.computed_usd != null) {
      return (
        <>
          <Typography.Text>{formatUsd(detail.cost_summary.computed_usd)}</Typography.Text>
          {detail.cost_summary.unpriced_runs > 0 && (
            <Typography.Text type="secondary" style={{ marginLeft: 4 }}>
              {intl.formatMessage({ id: 'projects.detail.unpricedRuns' }, { count: detail.cost_summary.unpriced_runs })}
            </Typography.Text>
          )}
        </>
      );
    }
    return (
      <Typography.Text type="secondary">
        {intl.formatMessage({ id: 'projects.detail.costUnavailable' })}
      </Typography.Text>
    );
  };

  return (
    // spec-detail-page 标记类：页级 chrome 作用域挂点（overview-page 同族模式），
    // global.less 借 :has() 给内容区顶呼吸带垫 16px（2026-11-06 用户指令：
    // 首 bento 卡上方留出间距，对齐 overview；数值登记 DESIGN.md 一般域条款）
    <div className="spec-detail-page">
    <PageTitleBar
      title={richTitle}
      filters={
        /* 「新会话」按钮（2026-11-11 用户需求）：仅 dsh web 嵌入态渲染
           （standalone dashboard 无宿主，按钮不可见）；embed 档经 filters
           槽位落标题行右端（界面右上角）。点击 postMessage 宿主桥并携带
           「对于 <SPEC 英文名> SPEC：」前缀（SPEC 英文名是 canonical 标识，
           宿主经 uiWorkspace.startSession(ws, { prompt }) 预填新会话输入
           框首行）。缺参数/加载/错误分支页（上方早退渲染）不挂按钮。 */
        isEmbedMode() ? (
          /* 2026-11-12 用户需求：按钮样式 / 图标与 dsh web 左侧菜单「新会话」
             一致（DshNewSessionButton 单点承载外观，hover 态在 global.less）。 */
          <DshNewSessionButton
            onClick={() => {
              requestHostNewSession(name, intl.formatMessage({ id: 'projects.detail.newSession.promptPrefix' }, { spec }));
            }}
          />
        ) : undefined
      }
      // 中文标题已收进 richTitle 内部下方行（2026-11-06 用户指令「中文标题
      // 放在英文标题下方」），不经 subtitle 槽——见上方富标题组合注
      back={backToList}
    /><PageContainer title={false} breadcrumbRender={false} pageHeaderRender={false}>
      {/* 项目信息（置顶）：基础元信息 + 累计 Token 消耗（只展示输入/输出，成本不回传不准不算）+ 耗时/成本。
          Bento 皮肤（2026-11-06 用户指令：顶栈卡片对齐 v2 磁贴，内容不变）走
          .spec-bento-card 覆写类（global.less 单源）。
          槽级条件渲染（dashboard-shell-first-loading 3.1）：detail===null 时同几何
          卡壳渲染静态骨架；标题行的「文档」链接为数据依赖操作控件，随槽不渲染
          （骨架槽不渲染可用按钮）。子组件契约不变（本卡内联 Descriptions 无子组件）。 */}
      {detail ? (
      <Card
        className="spec-bento-card"
        title={
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
            <span>{intl.formatMessage({ id: 'projects.detail.card.projectInfo' })}</span>
            <Typography.Link onClick={() => openDocModal('proposal')} className="touch-expand">{intl.formatMessage({ id: 'projects.detail.docLink' })}</Typography.Link>
          </div>
        }
        size="small"
        style={{ marginBottom: 16 }}
      >
        {/* spec-detail-desc：三列等宽分配（global.less 中 table-layout:fixed），移动端单列不适用 */}
        <Descriptions className="spec-detail-desc" column={{ xs: 1, sm: 2, md: 3 }} size="small">
          <Descriptions.Item label={intl.formatMessage({ id: 'projects.detail.field.priority' })}>
            <span>P{detail?.priority ?? '?'}</span>
          </Descriptions.Item>
          <Descriptions.Item label={intl.formatMessage({ id: 'projects.detail.field.createdAt' })}>
            {detail?.created && dayjs(detail.created).isValid()
              ? dayjs(detail.created).format('YYYY-MM-DD HH:mm:ss')
              : (detail?.created || '—')}
          </Descriptions.Item>
          <Descriptions.Item label={intl.formatMessage({ id: 'projects.detail.field.updatedAt' })}>
            {detail?.updated && dayjs(detail.updated).isValid()
              ? dayjs(detail.updated).format('YYYY-MM-DD HH:mm:ss')
              : (detail?.updated || '—')}
          </Descriptions.Item>
          <Descriptions.Item label={intl.formatMessage({ id: 'projects.detail.field.dependsOn' })}>
            {detail?.depends_on || intl.formatMessage({ id: 'projects.detail.noDeps' })}
          </Descriptions.Item>
          <Descriptions.Item label={intl.formatMessage({ id: 'projects.detail.field.inputTokens' })}>
            {detail?.token_usage ? fmtInputTokens(detail.token_usage) : '—'}
          </Descriptions.Item>
          <Descriptions.Item label={intl.formatMessage({ id: 'projects.detail.field.outputTokens' })}>
            {detail?.token_usage ? fmtMillions(detail.token_usage.tokens_out) : '—'}
          </Descriptions.Item>
          {/* add-spec-detail-duration：耗时与列表页「耗时」列同源同口径（后端
              _spec_total_duration 共享实现），格式同列表 fmtDuration */}
          <Descriptions.Item label={intl.formatMessage({ id: 'projects.detail.field.duration' })}>
            {detail ? fmtDuration(detail.total_duration ?? 0) : '—'}
          </Descriptions.Item>
          {/* add-model-billing-cost-display + 成本恒显示：computed_usd 非空 → 金额
              （含未计价 run 提示）；计价表为空（后端不下发 cost_summary）或全部
              run 不可计价 → 「成本不可用」，绝不显示 $0.00；detail 未加载完显示
              — 防止加载瞬间闪「成本不可用」 */}
          <Descriptions.Item label={intl.formatMessage({ id: 'projects.detail.field.cost' })}>
            {/* 三态渲染抽 renderCostCell 局部函数（code-review item c82855079fcb） */}
            {renderCostCell()}
          </Descriptions.Item>
        </Descriptions>
      </Card>
      ) : (
        <Card className="spec-bento-card" title={intl.formatMessage({ id: 'projects.detail.card.projectInfo' })} size="small" style={{ marginBottom: 16 }}>
          <PageSkeletonDescriptions rows={5} />
        </Card>
      )}

      {/* 告警与信息：仅在有内容时展示（spec.error 语义是需知会的信息而非错误，按 info 样式渲染）。
          标题统一 14px、图标固定 16px（覆盖 antd 带 description 时 16px 标题/24px 图标的默认样式）；
          告警内容默认折叠，右侧箭头展开；操作统一为右侧 X 清除链接。
          以 detail!==null 为前置门（dashboard-shell-first-loading 3.1）：数据未到
          期间本区不渲染——清除/裁决为数据依赖控件，骨架期不得出现可用按钮
          （告警数据只会晚于主体落地，见 loadSpecAlerts 延后发射）。 */}
      {detail !== null && (detail?.error || specAlerts.length > 0) && (
        <div style={{ marginBottom: 16, display: 'flex', flexDirection: 'column', gap: 8 }}>
          {specAlerts.map((a) => {
            const sev = a.severity || '';
            const evidenceText = fmtEvidence(a.evidence);
            const hasContent = !!(a.recommended_action || evidenceText);
            const expanded = expandedAlerts.has(a.id);
            /* add-human-adjudication-choices 5.2：带 choices 的告警渲染裁决
               选择题（Select + note + 执行）；无 choices 保持「知道了」形态 */
            const adjudicable = Array.isArray(a.choices) && a.choices.length > 0;
            /* alertChoiceSels/alertNotes/alertResolveMsgs 与上面 markHandledInFlightRef 同为告警 id
               （后端无类型 JSON 边界）分键容器，但来自共享 hook（Record 形态，
               多页面消费不便收敛为 Map）：读取走 hasOwnProperty 自有键防御
               （口径同上方 SEV_LABEL/SEV_COLOR 查找），继承键 id 下不读到
               Object.prototype 上的函数对象 */
            const selChoiceId = Object.prototype.hasOwnProperty.call(alertChoiceSels, a.id)
              ? alertChoiceSels[a.id] : '';
            const selNote = Object.prototype.hasOwnProperty.call(alertNotes, a.id)
              ? alertNotes[a.id] : '';
            const selChoice = (a.choices || []).find((c) => c.id === selChoiceId);
            const resolving = resolvingAlerts.has(a.id);
            const resolveMsg = Object.prototype.hasOwnProperty.call(alertResolveMsgs, a.id)
              ? alertResolveMsgs[a.id] : undefined;
            return (
              <Alert
                key={a.id}
                className="spec-detail-alert"
                type={a.severity === 'critical' ? 'error' : 'warning'}
                showIcon
                icon={<ExclamationCircleFilled style={{ fontSize: 16 }} />}
                /* padding 钉在收缩态基准值上：展开/收起外边距恒定，箭头与叉号不移位 */
                style={{ padding: '8px 12px' }}
                message={
                  <Space size={6} wrap>
                    <span style={{ fontSize: 14 }}>{intl.formatMessage({ id: 'projects.detail.alertPrefix' }, { text: a.description || a.action_taken || intl.formatMessage({ id: 'projects.detail.alertFallback' }) })}</span>
                    <Tag color={Object.prototype.hasOwnProperty.call(SEV_COLOR, sev) ? SEV_COLOR[sev] : 'default'} style={{ marginInlineEnd: 0 }}>
                      {/* SEV_LABEL/SEV_COLOR 查找用 hasOwnProperty 自有键防御
                          （code-review item c9b3c218e5e4，口径同 SpecTimeline
                          AdminNode 的 SEV_LABEL）：severity 漂移为 constructor
                          等继承键时普通查找命中函数，作为 React 子节点渲染会抛
                          运行时错 */}
                      {Object.prototype.hasOwnProperty.call(SEV_LABEL, sev) ? SEV_LABEL[sev] : sev || intl.formatMessage({ id: 'projects.detail.unknownShort' })}
                    </Tag>
                  </Space>
                }
                description={
                  hasContent || adjudicable || resolveMsg ? (
                    <>
                      {hasContent && (
                        /* description 常驻（折叠时仅 display:none）：Alert 始终保持 with-description
                           变体，展开/收起不再触发布局切换导致箭头与叉号移位 */
                        <div style={expanded ? { fontSize: 12, whiteSpace: 'pre-wrap', marginTop: 8 } : { display: 'none' }}>
                          {a.recommended_action && (
                            <div>
                              <Typography.Text type="secondary">{intl.formatMessage({ id: 'projects.detail.suggestPrefix' }, { text: a.recommended_action })}</Typography.Text>
                            </div>
                          )}
                          {evidenceText && (
                            <div>
                              <Typography.Text type="secondary">{intl.formatMessage({ id: 'projects.detail.evidencePrefix' }, { text: evidenceText })}</Typography.Text>
                            </div>
                          )}
                        </div>
                      )}
                      {adjudicable && (
                        /* 裁决控件常驻（不随折叠隐藏）：wrap 布局适配窄屏。
                           执行按钮（含 destructive 二次确认门）经共享控件，
                           确认门与 overview AlertBanner 同源（item f86171cc149d）*/
                        <div style={{ marginTop: 8, display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6 }}>
                          <Select
                            size="small"
                            style={{ minWidth: 220, flex: '1 1 220px' }}
                            placeholder={intl.formatMessage({ id: 'projects.detail.placeholder.adjudicationChoice' })}
                            value={selChoiceId || undefined}
                            onChange={(v) => setAlertChoiceSels((m) => ({ ...m, [a.id]: v }))}
                            disabled={resolving}
                            options={(a.choices || []).map((c) => ({ value: c.id, label: c.label, title: c.desc }))}
                          />
                          {payloadNeedsEditor(selChoice) ? (
                            /* requires_payload 选项（revise_scenario_reverify）
                               以载荷编辑器替换 basis 输入（maxLength=200 会截断
                               JSON 载荷；问题2：过去手写 JSON 点执行才被后端
                               400，现预填模板+内联校验+执行门禁） */
                            <Popover
                              title={intl.formatMessage({ id: 'ops.alerts.payloadTitle' })}
                              trigger="click"
                              content={<AlertPayloadEditor alert={a} adj={adj} />}
                            >
                              <Button size="small">
                                {intl.formatMessage({ id: 'ops.alerts.payload' })}
                                {selNote ? intl.formatMessage({ id: 'ops.alerts.noteFilled' }) : ''}
                              </Button>
                            </Popover>
                          ) : (
                            <Input
                              size="small"
                              style={{ width: 200, flex: '1 1 160px' }}
                              maxLength={200}
                              placeholder={intl.formatMessage({ id: 'projects.detail.placeholder.dispositionBasis' })}
                              value={selNote}
                              onChange={(e) => setAlertNotes((m) => ({ ...m, [a.id]: e.target.value }))}
                              disabled={resolving}
                            />
                          )}
                          <AlertAdjudicationExec
                            alert={a}
                            adj={adj}
                            /* 裁决成功后重拉告警列表与 spec 详情（处置闭环回显） */
                            onResolved={() => {
                              loadSpecAlerts();
                              getSpecDetail(name, spec)
                                .then((d) => {
                                  // 卸载守卫：已卸载的迟到响应不再经 applyDetail 通道
                                  // 写入（code-review item 3715a5ab7677）
                                  if (unmountedRef.current) return;
                                  // 迟到响应守卫：等待期间已切换 SPEC → 丢弃旧详情，不串页
                                  if (nameSpecRef.current.name !== name || nameSpecRef.current.spec !== spec) return;
                                  // 经 applyDetail 通道直写，同 handleClearInfo（code-review item bb989e8b9dff）
                                  applyDetailRef.current(d);
                                })
                                .catch(() => {});
                            }}
                          />
                        </div>
                      )}
                      {selChoice?.desc && adjudicable && (
                        <div style={{ marginTop: 4, fontSize: 12 }}>
                          <Typography.Text type="secondary">{selChoice.desc}</Typography.Text>
                        </div>
                      )}
                      {resolveMsg && (
                        <div style={{ marginTop: 4, fontSize: 12, whiteSpace: 'pre-wrap' }}>
                          {/* 查表消费见 RESOLVE_TONE_TYPES（code-review item c82855079fcb） */}
                          <Typography.Text type={RESOLVE_TONE_TYPES[resolveMsg.tone] ?? 'secondary'}>
                            {resolveMsg.text}
                          </Typography.Text>
                        </div>
                      )}
                    </>
                  ) : undefined
                }
                action={
                  <Space size={12}>
                    {hasContent && (
                      <a
                        role="button"
                        tabIndex={0}
                        onClick={() => toggleAlert(a.id)}
                        onKeyDown={(e) => {
                          // 键盘可达（code-review item 5c90f027199a）：裸 a 无 href
                          // 不进焦点序，比照 SPEC 切换行（item cadf21251f15）补
                          // role/tabIndex/onKeyDown，preventDefault 防空格滚动页面
                          if (e.key === 'Enter' || e.key === ' ') {
                            e.preventDefault();
                            toggleAlert(a.id);
                          }
                        }}
                        title={expanded ? intl.formatMessage({ id: 'projects.detail.collapse' }) : intl.formatMessage({ id: 'projects.detail.expand' })}
                      >
                        <DownOutlined rotate={expanded ? 180 : 0} />
                      </a>
                    )}
                    <Typography.Link
                      role="button"
                      tabIndex={0}
                      onClick={() => void handleMarkAlertHandled(a)}
                      onKeyDown={(e) => {
                        // 键盘可达（code-review item 5c90f027199a）：同上口径
                        if (e.key === 'Enter' || e.key === ' ') {
                          e.preventDefault();
                          void handleMarkAlertHandled(a);
                        }
                      }}
                      title={intl.formatMessage({ id: 'projects.detail.clearTitle' })}
                    >
                      <CloseOutlined />
                    </Typography.Link>
                  </Space>
                }
              />
            );
          })}
          {detail?.error && (
            <Alert
              type="info"
              showIcon
              icon={<InfoCircleFilled style={{ fontSize: 16 }} />}
              message={<span style={{ fontSize: 14 }}>{intl.formatMessage({ id: 'projects.detail.infoPrefix' }, { text: detail.error })}</span>}
              action={
                <Typography.Link
                  role="button"
                  tabIndex={0}
                  onClick={() => void handleClearInfo()}
                  onKeyDown={(e) => {
                    // 键盘可达（code-review item 5c90f027199a）：同告警清除口径
                    if (e.key === 'Enter' || e.key === ' ') {
                      e.preventDefault();
                      void handleClearInfo();
                    }
                  }}
                  title={intl.formatMessage({ id: 'projects.detail.clearTitle' })}
                >
                  <CloseOutlined />
                </Typography.Link>
              }
            />
          )}
        </div>
      )}

      {/* 任务清单（overview 任务进度同款控件 + 分组勾选；列表行渲染 2026-11-06
          用户指令改 v2 形态——蓝底勾选块/空心圆 + mono 编号 + 发丝线行分隔）。
          槽级条件渲染（dashboard-shell-first-loading 3.1）：detail===null 时卡壳
          渲染行块骨架（「暂无任务」等空态文案为数据已到语义，骨架期不得出现）。 */}
      {detail ? (
      <Card title={intl.formatMessage({ id: 'projects.detail.card.tasks' })} size="small" style={{ marginBottom: 16 }} className="spec-bento-card">
        {/* run 层实时线索（fix-implementer-task-progress D3）：tasks.md 快照
            落后于 run 实际推进时叠加显示，不再静止 0/N。run_progress/run_activity
            本就不依赖 tasks.md 编号与任务工具（code-review item bc1afc221833），
            置于任务清单条件之外：tasks.md 缺失或空解析时活跃 run 仍有存活提示 */}
        {detail?.run_progress && detail.run_progress.done > completedTasks ? (
          <Typography.Text
            type="warning"
            data-testid="run-progress-hint"
            style={{ display: 'block', marginTop: 6, fontSize: 12 }}
          >
            {intl.formatMessage({ id: 'projects.detail.runReported' }, { done: detail.run_progress.done, total: detail.run_progress.total })}
          </Typography.Text>
        ) : null}
        {detail?.run_progress?.current?.length ? (
          <Typography.Text
            type="warning"
            data-testid="run-progress-current"
            style={{ display: 'block', marginTop: 6, fontSize: 12 }}
          >
            {/* 枚举分隔符随语言取值（zh 顿号、en 半角逗号），判别消费 utils/format.ts
                isEnLocale 单源（code-review item ce063caff25d） */}
            {intl.formatMessage({ id: 'projects.detail.runInProgressList' }, { list: detail.run_progress.current.join(isEnLocale() ? ', ' : '、') })}
          </Typography.Text>
        ) : null}
        {/* 存活心跳（2026-09-15 原地补充）：run_progress 依赖 TaskCreate/
            TaskUpdate；该工具族虽经 CLAUDE_CODE_ENABLE_TODO_TOOLS=1 恢复，
            但实现期间 agent 未必立刻建 Task、历史 run 也可能无事件。run_activity
            用「产物是否仍在写」提供不依赖任务工具的存活线索，仅在无更细粒度
            线索（current）时兜底显示，避免误读成「卡死」。 */}
        {!detail?.run_progress?.current?.length && detail?.run_activity?.active ? (
          <Typography.Text
            type="warning"
            data-testid="run-activity-active"
            style={{ display: 'block', marginTop: 6, fontSize: 12 }}
          >
            {intl.formatMessage({ id: 'projects.detail.runInProgress' })}
          </Typography.Text>
        ) : null}
        {taskGroups.length > 0 ? (
          <>
            <ProgressBarTile done={completedTasks} total={totalTasks} />
            {proposalWhy ? (
              <div
                style={{
                  fontSize: 13,
                  lineHeight: 1.65,
                  color: token.colorTextSecondary,
                  marginBottom: 10,
                }}
              >
                <Markdown remarkPlugins={DETAIL_REMARK_PLUGINS} components={markdownComponents}>
                  {proposalWhy}
                </Markdown>
              </div>
            ) : null}
            {taskGroups.map((group, idx) => (
              // 分组/条目同样随 SSE 刷新整表替换，tasks.md 分组中途插入或重排时
              // 索引 key 会按位置错位复用节点。分组取标题、条目取 id（缺省回退
              // desc）拼复合稳定前缀，索引仅作同型重复兜底（对齐断言行/Bug 卡片
              // 口径，code-review item c5d9105ded47）
              <div
                key={`task-group-${group.title}-${idx}`}
                style={{ marginBottom: idx === taskGroups.length - 1 ? 0 : 12 }}
              >
                {/* v2 列表渲染（2026-11-06 用户指令）：分组行=三阶灰摘要
                    「标题 · done/total」（镜像 v2 TaskCard 分组行） */}
                <div className="ov-num" style={{ fontSize: 12, color: OV_TEXT_TERTIARY, marginBottom: 2 }}>
                  {group.title} · {group.done}/{group.total}
                </div>
                {group.tasks.map((task, taskIdx) => (
                  // 行渲染镜像 v2 TaskCard：完成=蓝底勾选块、未完成=空心圆，
                  // mono 编号（链接蓝）+ mono 描述，发丝线行分隔（.ov-task-check/
                  // .ov-mono 样式镜像在 global.less）
                  <div
                    key={`task-${task.id || task.desc}-${taskIdx}`}
                    style={{ display: 'flex', gap: 10, padding: '7px 0', borderBottom: `1px solid ${OV_HAIRLINE}` }}
                  >
                    <TaskCheckMark done={task.done} />
                    <div style={{ minWidth: 0, fontSize: 13 }}>
                      <span className="ov-mono" style={{ color: OV_LINK, fontWeight: 600, marginRight: 8 }}>{task.id}</span>
                      <span className="ov-mono" style={{ fontSize: 12.5, color: 'var(--fenix-ov-text-secondary)' }}>{task.desc}</span>
                    </div>
                  </div>
                ))}
              </div>
            ))}
          </>
        ) : detail?.tasks_note ? (
          // tasks.md 存在但未解析出任务分组（task-track R3）：warning 空态，
          // 与无 tasks.md 文件的 secondary 空态可区分
          <Typography.Text type="warning" data-testid="tasks-note-warning">
            {detail.tasks_note}
            <br />
            {intl.formatMessage({ id: 'projects.detail.tasksFormatHint' })}
          </Typography.Text>
        ) : (
          <Typography.Text type="secondary">{intl.formatMessage({ id: 'projects.detail.empty.noTasks' })}</Typography.Text>
        )}
      </Card>
      ) : (
        <Card title={intl.formatMessage({ id: 'projects.detail.card.tasks' })} size="small" style={{ marginBottom: 16 }} className="spec-bento-card">
          <PageSkeletonTableRows rows={6} />
        </Card>
      )}

      {/* 质量门禁（add-quality-gates-visibility）：统一 6 道门禁勾选列表。
          drafted/ready 且无门禁文件不渲染本 Card（早期 spec 无门禁可言）；
          其余状态文件不可见时显示空态兜底。
          槽级条件渲染（dashboard-shell-first-loading 3.1）：detail===null 时状态
          未定（shouldRenderGatesCard 无法判定），卡壳按必然渲染形态出骨架。 */}
      {detail === null ? (
        <Card title={intl.formatMessage({ id: 'projects.detail.card.qualityGates' })} size="small" style={{ marginBottom: 16 }} className="spec-bento-card" data-testid="quality-gates-card">
          <PageSkeletonTableRows rows={6} />
        </Card>
      ) : shouldRenderGatesCard(detail?.status, !!detail?.quality_gates?.exists) ? (
        <Card title={intl.formatMessage({ id: 'projects.detail.card.qualityGates' })} size="small" style={{ marginBottom: 16 }} className="spec-bento-card" data-testid="quality-gates-card">
          {detail?.quality_gates?.exists ? (
            <>
              <ProgressBarTile
                done={detail.quality_gates.done}
                total={detail.quality_gates.total}
              />
              {detail.quality_gates.current ? (
                <Typography.Text type="secondary" style={{ display: 'block', marginBottom: 8 }}>
                  {/* 进展文案：后端框架模板组装时携 current_i18n 结构，按界面语言渲染；
                      旧后端无结构时回退 zh current 原文（quality-gates-i18n） */}
                  {intl.formatMessage(
                    { id: 'projects.detail.currentPrefix' },
                    {
                      value: detail.quality_gates.current_i18n
                        ? renderGateI18n(detail.quality_gates.current_i18n, gateFmt)
                        : detail.quality_gates.current,
                    },
                  )}
                </Typography.Text>
              ) : null}
              {normalizeGateItems(detail.quality_gates.items).map((item, idx) => {
                // 行渲染对齐任务清单 v2 形态（2026-11-06 用户指令）：完成=蓝底
                // 勾选块、未完成=空心圆，发丝线行分隔；状态语义保留——failed 红
                // 字 / pending·unknown 灰字（gateTextColor 数据语义色不随视觉
                // 换轨），后缀与 detail 文案原样
                // gateSuffix 返回 intl 目录键而非展示文案（batch-P 契约），空串
                // 键不传 formatMessage，此处解析（对齐 SpecTimeline ocrJoinNote
                // 消费习语，code-review item 37251e9c9951）
                const suffixId = gateSuffix(item);
                // 门名/框架归因按界面语言渲染（quality-gates-i18n）：门名经 desc_key；
                // detail 有 i18n 结构（框架模板）则结构渲染，否则透传落盘自由文本
                const detailNode = gateDetailI18n(item);
                const detailText =
                  gateDetailText(item) === ''
                    ? ''
                    : detailNode
                      ? renderGateI18n(detailNode, gateFmt)
                      : gateDetailText(item);
                return (
                <div
                  // 复合 key（item a5c8442ab8ef，沿用本文件既有口径）：空 id
                  // 条目（qualityGates.ts 归一允许空串）在 SSE 增量刷新下纯
                  // 索引 key 按位置错位复用节点，desc/status 渲染可能串位
                  key={`gate-${item.id || item.desc}-${idx}`}
                  data-testid="quality-gate-item"
                  style={{ display: 'flex', gap: 10, padding: '7px 0', borderBottom: `1px solid ${OV_HAIRLINE}` }}
                >
                  <TaskCheckMark done={gateChecked(item)} />
                  <div style={{ minWidth: 0, fontSize: 13 }}>
                    <span style={{ color: gateTextColor(item) }}>
                      {gateDesc(item, gateFmt)}
                      {suffixId ? intl.formatMessage({ id: suffixId }) : ''}
                    </span>
                    {detailText ? (
                      <Typography.Text type="secondary" style={{ marginLeft: 8, fontSize: 12 }}>
                        {detailText}
                      </Typography.Text>
                    ) : null}
                  </div>
                </div>
                );
                })}
            </>
          ) : (
            <Typography.Text type="secondary">{intl.formatMessage({ id: 'projects.detail.empty.noQualityGates' })}</Typography.Text>
          )}
        </Card>
      ) : null}

      {/* 验证进度（overview 任务进度同款控件 + 当前步骤）。槽级条件渲染
          （dashboard-shell-first-loading 3.1）：detail===null 时卡壳渲染骨架。 */}
      {detail ? (
      <Card title={intl.formatMessage({ id: 'projects.detail.card.verifyProgress' })} size="small" style={{ marginBottom: 16 }} className="spec-bento-card">
        {detail?.verify_progress?.exists ? (
          <>
            {detail.verify_progress.error && (
              <Alert type="error" showIcon message={intl.formatMessage({ id: 'projects.detail.progressFileBroken' })} style={{ marginBottom: 8 }} />
            )}
            <ProgressBarTile done={detail.verify_progress.done} total={detail.verify_progress.total} />
            {detail.verify_progress.current && (
              <Typography.Text type="secondary">{intl.formatMessage({ id: 'projects.detail.currentPrefix' }, { value: detail.verify_progress.current })}</Typography.Text>
            )}
          </>
        ) : detail?.generation ? (
          /* verification-phase-progress：场景生成阶段（执行未开始）展示出题进度 */
          <>
            <Typography.Text type="secondary">{intl.formatMessage({ id: 'projects.detail.generatingScenarios' })}</Typography.Text>
            <ProgressBarTile done={detail.generation.done} total={detail.generation.total} />
          </>
        ) : (
          <Typography.Text type="secondary">{intl.formatMessage({ id: 'projects.detail.empty.noVerifyProgress' })}</Typography.Text>
        )}
      </Card>
      ) : (
        <Card title={intl.formatMessage({ id: 'projects.detail.card.verifyProgress' })} size="small" style={{ marginBottom: 16 }} className="spec-bento-card">
          <PageSkeletonDescriptions rows={2} />
        </Card>
      )}

      {/* 验证结论。槽级条件渲染（dashboard-shell-first-loading 3.1）：detail===null
          时卡壳渲染骨架（「暂无验证结论」空态文案为数据已到语义，骨架期不得出现）。 */}
      {detail ? (
      <Card title={intl.formatMessage({ id: 'projects.detail.card.verifyConclusion' })} size="small" style={{ marginBottom: 16 }} className="spec-bento-card">
        {detail?.verdict?.exists ? (
          <VerdictPanel verdict={detail.verdict} />
        ) : (
          <Typography.Text type="secondary">{intl.formatMessage({ id: 'projects.detail.empty.noConclusion' })}</Typography.Text>
        )}
        {/* add-planready-artifact-gate D4：降级标注一行提示（报告 degrade_annotation
            字段条件渲染；无字段不渲染）。新验证流程 planner 阶段失败降级 legacy 时
            合成报告携带该标注，前端据此透出降级事实与代价。 */}
        {detail?.report?.degrade_annotation && (
          <Alert
            type="warning"
            showIcon
            data-testid="degrade-annotation"
            style={{ marginTop: 12 }}
            message={
              <span>
                {intl.formatMessage({ id: 'projects.detail.degrade.header' }, {
                  reason: detail.report.degrade_annotation.reason || intl.formatMessage({ id: 'projects.detail.degrade.unknownReason' }),
                })}
                {/* 金额口径复用 formatUsd 单源（< $0.01 显三位小数，避免降级轮次
                    小额成本显示 $0.00，code-review item a01ad2aa3fa8） */}
                {intl.formatMessage({ id: 'projects.detail.degrade.run' }, {
                  run: detail.report.degrade_annotation.run_id || intl.formatMessage({ id: 'projects.detail.degrade.unknownRun' }),
                  duration: detail.report.degrade_annotation.duration_seconds != null
                    ? `${(detail.report.degrade_annotation.duration_seconds / 60).toFixed(1)}min`
                    : intl.formatMessage({ id: 'projects.detail.degrade.durationUnknown' }),
                  cost: detail.report.degrade_annotation.cost_usd != null
                    ? ` / ${formatUsd(detail.report.degrade_annotation.cost_usd)}`
                    : '',
                })}
              </span>
            }
          />
        )}
      </Card>
      ) : (
        <Card title={intl.formatMessage({ id: 'projects.detail.card.verifyConclusion' })} size="small" style={{ marginBottom: 16 }} className="spec-bento-card">
          <PageSkeletonDescriptions rows={3} />
        </Card>
      )}

      {/* 页签区（2026-11-06 用户指令：tab 菜单不入 bento 卡，避免卡套卡；
          时间轴节点各自成磁贴，见 components/SpecTimeline cardBox）。
          页签条首帧渲染（dashboard-shell-first-loading 3.1）：计数徽标在
          detail===null 时以 count=0 缺省不显示（antd Badge count=0 不渲染
          sup，见各页签 label）；当前页签体在 renderTimeline / 各 tab children
          内按 detail===null 渲染骨架。 */}
      <Card className="spec-detail-card">
        <Tabs items={tabItems} />
      </Card>

      {/* SPEC 文档弹窗（时间轴报告链接 → 验证报告；项目信息「文档」→ 需求背景） */}
      <SpecDocModal
        project={name}
        spec={spec}
        open={docModalOpen}
        onClose={() => setDocModalOpen(false)}
        initialDoc={docInitial}
      />

      {/* 运行记录最大化弹窗（时间轴「查看运行记录」旁全屏入口） */}
      <RunRecordModal runId={recordRun?.runId ?? null} harness={recordRun?.harness} project={name} onClose={() => setRecordRun(null)} />
      <IntegrationVerifyModal
        open={ivOpen}
        project={name}
        spec={spec}
        round={ivRound}
        flavorOptions={ivFlavors}
        defaultFlavor={ivDefaultFlavor}
        viewerKinds={ivViewerKinds}
        onClose={() => { setIvOpen(false); setIvRound(null); }}
      />

      {/* add-run-cancel（4.2）：终止运行确认弹窗，受理后行内反馈 */}
      <RunCancelModal
        project={name}
        runId={cancelRunId}
        onClose={() => setCancelRunId(null)}
        onAccepted={(rid) =>
          setCancelNotices((prev) => ({ ...prev, [rid]: intl.formatMessage({ id: 'projects.detail.cancelAccepted' }) }))
        }
      />
    </PageContainer>
    </div>
  );
}