// 文案经 useIntl/intlText（i18n 修复轮 batch-G：本文件静态中文文案迁 i18n 目录）
// 消息分组与工具卡片纯工具函数 —— 迁移自 claudecodeui toolGrouping.ts，
// add-run-record-readability 起同时承载卡片摘要/耗时/同类聚合的纯逻辑
//（node:test 直载 .ts 单测覆盖，见 tests/toolGrouping.test.mjs）。

import type { ChatMessage, ToolResult } from './types';
// 非 React 模块的 intl 单源取值 shim（带 .ts 扩展名供直载测试按 ESM 解析，
// raw node 直载回落 zh 目录，既有中文断言零改动）。
import { intlText } from '../../utils/intlText.ts';

export const TOOL_GROUP_THRESHOLD = 2;

// ── 工具输入解析与摘要（自 ToolCard/ToolGroupContainer 收敛至此，单测可达） ──

// 任意值 → 展示文本：字符串原样，其余 JSON 缩进序列化（序列化失败回退 String）。
export function prettyJson(value: unknown): string {
  if (typeof value === 'string') return value;
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

// tool_result → 展示文本（唯一权威口径，code-review item 02e9d98baada）：
// MessageItem 工具错误摘要行与 ToolCard 展开态结果区共用，防两处内联同一
// 表达式的双写漂移（折叠摘要与展开卡片单侧改动即分叉）——anthropic
// tool_result 的 content 可为数组 blocks 形态，字符串原样、其余
// prettyJson(content ?? result)（item 66ee31b2f104 抽单源口径的落地）。
// 与 runEvents.ts 的模块私有同名函数（入参为 content、块数组 text 拼接）无关。
export function resultContentToText(result: ToolResult | null | undefined): string {
  if (result == null) return '';
  return typeof result.content === 'string'
    ? result.content
    : prettyJson(result.content ?? result);
}

export function parseToolInput(toolInput: unknown): unknown {
  if (typeof toolInput !== 'string') {
    return toolInput;
  }
  try {
    return JSON.parse(toolInput);
  } catch {
    return toolInput;
  }
}

// 摘要递归深度上限：parseToolInput 直传的非 JSON.parse 产物对象可能深嵌套甚至
// 循环引用，超限截断为省略号，防栈溢出与超长摘要（code-review item bf8f9ef81bf8）。
const SUMMARIZE_MAX_DEPTH = 5;

function summarize(value: unknown, depth = 0): string {
  if (depth > SUMMARIZE_MAX_DEPTH) return '…';
  if (value == null) return '';
  if (typeof value === 'string') return value;
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  if (Array.isArray(value)) return value.slice(0, 3).map((v) => summarize(v, depth + 1)).join(', ');
  if (typeof value === 'object') {
    const entries = Object.entries(value as Record<string, unknown>);
    const primaryKeys = ['command', 'file_path', 'path', 'pattern', 'url', 'query', 'description', 'prompt'];
    // primaryKeys 命中改查 entries 建好的 Map（code-review item 31aa7ebb3c02）：
    // 替代每键一次的线性 find（O(8n)），命中语义与 primaryKeys 顺序均不变
    const entryMap = new Map(entries);
    const preferred = primaryKeys
      .filter((k) => entryMap.has(k))
      .slice(0, 2)
      .map((k) => summarize(entryMap.get(k), depth + 1));
    if (preferred.length > 0) return preferred.join(' | ');
    return entries.slice(0, 2).map(([k, v]) => `${k}=${summarize(v, depth + 1)}`).join(' ');
  }
  return String(value);
}

// 摘要单值长度上限（code-review item 407e897b563e）：summarize 对字符串值原样
// 返回、description 分支原样 trim 返回，数千字符的 command/prompt 会整串进入
// 卡片预览与组头摘要。对齐 runEvents.ts 系统条摘要 80 字上限的口径；该文件的
// truncateText 为模块私有未导出，在此实现等价行为（trim + 超长截断加省略号）。
// 渲染层虽有 CSS truncate 视觉兜底，但摘要作为文本内容渲染，超长串仍整段进 DOM。
const SUMMARY_MAX_LENGTH = 80;

function truncateSummary(text: string): string {
  const t = text.trim();
  return t.length > SUMMARY_MAX_LENGTH ? `${t.slice(0, SUMMARY_MAX_LENGTH)}…` : t;
}

// 卡片语义摘要（design D3）：优先取工具输入的 description 字段（agent 写的意图
// 描述）；缺失时按工具类型回落既有 summarize 兜底（Bash 用 command 原文、文件类
// 工具用 file_path/path，其余沿用 primaryKeys）。
export function describeToolInput(toolInput: unknown): string {
  const parsed = parseToolInput(toolInput);
  if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
    const description = (parsed as Record<string, unknown>).description;
    if (typeof description === 'string' && description.trim()) {
      return truncateSummary(description);
    }
  }
  // 出口统一截断：summarize 的 key=value / preferred 首值拼接以 key 或首值开头，
  // 整串截断仍保留前缀语义，无需下沉到 summarize 各叶子值
  return truncateSummary(summarize(parsed));
}

// 卡片预览（verification BUG-01 修复）：task_started 凭 tool_use_id 回填的
// taskDescription 是任务意图的权威描述，优先于工具输入摘要（Task 工具输入只
// 有 prompt 长文）；无回填时回落 describeToolInput 既有兜底。
export function toolCardPreview(message: ChatMessage): string {
  const backfilled =
    typeof message.taskDescription === 'string' ? message.taskDescription.trim() : '';
  return backfilled || describeToolInput(message.toolInput);
}

// 工具耗时标注格式（design D3）：秒 → 「XmYs」；非法/负值返回空串（调用方
// 无值不渲染）。
export function formatElapsedSeconds(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return '';
  const total = Math.round(seconds);
  const m = Math.floor(total / 60);
  const s = total % 60;
  // [fenix-ignore:d1c8323f34bb] 「XmYs」是上方注释明示的设计口径（design D3，info 级且 >1h 任务通知罕见），维持现状
  if (m === 0) return `${s}s`;
  return `${m}m${s}s`;
}

// ── 同类连续聚合（design D2） ────────────────────────────────────────

// 工具→类映射：查阅=Read/Grep/Glob、命令=Bash、编辑=Edit/Write；
// 不在映射内的工具沿用既有同名连续分组逻辑。
export type ToolClass = 'read' | 'bash' | 'edit';

const TOOL_CLASS_BY_NAME: Record<string, ToolClass> = {
  Read: 'read',
  Grep: 'read',
  Glob: 'read',
  Bash: 'bash',
  Edit: 'edit',
  Write: 'edit',
};

export function toolClassOf(toolName: string): ToolClass | null {
  // toolName 来自 run 事件流（外部工具注册数据，非受控枚举），先做自有键判定
  // （同 signalTypeLabel 先例）：'constructor'/'toString' 等继承键若直索引会命中
  // Object.prototype 上的函数，被误当合法工具类走进编辑组分支
  if (!Object.hasOwn(TOOL_CLASS_BY_NAME, toolName)) return null;
  return TOOL_CLASS_BY_NAME[toolName] ?? null;
}

// 组标题：同类连续组按类命名并带计数
export function toolGroupTitle(kind: ToolClass, count: number): string {
  if (kind === 'read') return intlText('claudeMsg.toolGroup.readTitle', { count });
  if (kind === 'bash') return intlText('claudeMsg.toolGroup.bashTitle', { count });
  return intlText('claudeMsg.toolGroup.editTitle', { count });
}

// 编辑组收起态：组内文件路径按首现顺序去重
export function editFilePaths(messages: ChatMessage[]): string[] {
  const seen = new Set<string>();
  const paths: string[] = [];
  for (const message of messages) {
    const input = parseToolInput(message.toolInput);
    if (!input || typeof input !== 'object' || Array.isArray(input)) continue;
    const rec = input as Record<string, unknown>;
    // file_path/path 回退链展开（项目清单禁嵌套三元，code-review item 4ac183111d64）
    let p = '';
    if (typeof rec.file_path === 'string') {
      p = rec.file_path;
    } else if (typeof rec.path === 'string') {
      p = rec.path;
    }
    if (p && !seen.has(p)) {
      seen.add(p);
      paths.push(p);
    }
  }
  return paths;
}

export interface ToolGroupItem {
  _isGroup: true;
  toolName: string;
  /** 同类聚合组的类（read/bash/edit）；同名连续组不设 */
  groupKind?: ToolClass;
  /** 语义化组标题（如「执行 5 条命令」）；未设时展示沿用 toolName */
  groupTitle?: string;
  messages: ChatMessage[];
  timestamp: ChatMessage['timestamp'];
}

export type MessageListItem = ChatMessage | ToolGroupItem;

export function isToolGroupItem(item: MessageListItem): item is ToolGroupItem {
  return '_isGroup' in item && (item as ToolGroupItem)._isGroup === true;
}

function isGroupableToolMessage(message: ChatMessage): message is ChatMessage & { toolName: string } {
  return Boolean(message.isToolUse && message.toolName);
}

// thinking 隐藏判定（唯一权威口径，code-review item 2faec963d2ea）：开关关闭
// 且非兜底强制渲染的 thinking 消息不可见。渲染层（MessageItem 隐藏分支）与
// 分组层（隐藏消息不打断同类连续分组）共用本谓词——此前两处各自内联同一
// 不变式（`!thinkingForced` vs `thinkingForced !== true`），单侧改动就会产出
// 「隐藏但破坏分组」或「可见却被分组」的不一致。
export function isThinkingHidden(message: ChatMessage, showThinking: boolean): boolean {
  // 兜底强制渲染的 thinking（thinkingForced）真实可见，须照常打断同类连续分组。
  // （静默事件在 runEventsToChatMessages 即不产出条目，此处不再保留
  // rendersNothing 防御标记分支——全仓无赋值点的死标记只会误导读者，
  // code-review item fcd96aabd6d9）
  return Boolean(message.isThinking && !showThinking && message.thinkingForced !== true);
}

// 任务通知状态点配色（唯一权威口径，code-review item 1dd4d551b484）：
// MessageItem 任务通知行与 ToolCard 终态摘要行共用，completed 绿 / 其余琥珀，
// 色彩映射单源持有防两处视觉漂移（如未来 failed 独立配色只改这里）。
export function taskStatusDotClass(status?: string): string {
  return status === 'completed' ? 'bg-green-400' : 'bg-amber-400';
}

// 工具图标映射（唯一权威口径，code-review item 00df5be42e62）：ToolCard 卡片
// 与 ToolGroupContainer 组头共用，防两处复制粘贴双写漂移（同一工具在卡片与
// 组头显示不同图标）。未命中回落工具名首字母大写。
const TOOL_ICONS: Record<string, string> = {
  Bash: '$',
  Read: '📄',
  Write: '✏️',
  Edit: '✏️',
  Grep: '🔍',
  Glob: '🔍',
  WebFetch: '🌐',
  WebSearch: '🌐',
  TodoWrite: '☑️',
  Task: '🤖',
};

export function toolIcon(toolName: string): string {
  // 同 toolClassOf：自有键判定防继承键命中 Object.prototype 函数被当 React 子节点
  if (!Object.hasOwn(TOOL_ICONS, toolName)) return toolName.slice(0, 1).toUpperCase();
  return TOOL_ICONS[toolName] || toolName.slice(0, 1).toUpperCase();
}

// 组头类图标单源（code-review item 30c470894be5）：从 TOOL_ICONS 对应工具项
// 取值，ToolGroupContainer 组头类图标不再本地复制字面量——未来调整某工具
// 图标时卡片与同类组头恒同步，头注释「与 ToolCard 共源」的声明成立。
export const TOOL_CLASS_ICONS: Record<ToolClass, string> = {
  read: TOOL_ICONS.Read,
  bash: TOOL_ICONS.Bash,
  edit: TOOL_ICONS.Edit,
};

// 同组判定：同类（read/bash/edit）连续即可成组；类外工具沿用同名连续
function sameGrouping(firstToolName: string, firstClass: ToolClass | null, candidate: ChatMessage & { toolName: string }): boolean {
  if (firstClass != null) {
    return toolClassOf(candidate.toolName) === firstClass;
  }
  return candidate.toolName === firstToolName;
}

export function groupConsecutiveTools(
  messages: ChatMessage[],
  showThinking: boolean = true,
): MessageListItem[] {
  const items: MessageListItem[] = [];
  let index = 0;

  while (index < messages.length) {
    const message = messages[index];

    if (!isGroupableToolMessage(message)) {
      items.push(message);
      index += 1;
      continue;
    }

    const firstClass = toolClassOf(message.toolName);
    const run: ChatMessage[] = [message];
    let nextIndex = index + 1;

    while (nextIndex < messages.length) {
      const candidate = messages[nextIndex];

      if (isThinkingHidden(candidate, showThinking)) {
        nextIndex += 1;
        continue;
      }

      if (isGroupableToolMessage(candidate) && sameGrouping(message.toolName, firstClass, candidate)) {
        run.push(candidate);
        nextIndex += 1;
        continue;
      }

      break;
    }

    if (run.length >= TOOL_GROUP_THRESHOLD) {
      // 编辑组计数口径（code-review item 256863dd44ef）：标题「N 个文件」与
      // 收起态去重路径列表（editFilePaths）同口径，同一文件连续多次 Edit/Write
      // 不再按消息条数虚报；去重为 0（输入缺 file_path/path）时回落消息条数
      // 兜底。其余类沿用消息条数（每条即一次查阅/命令，无去重语义）。
      const titleCount =
        firstClass === 'edit' ? editFilePaths(run).length || run.length : run.length;
      items.push({
        _isGroup: true,
        toolName: message.toolName,
        groupKind: firstClass ?? undefined,
        groupTitle: firstClass ? toolGroupTitle(firstClass, titleCount) : undefined,
        messages: run,
        timestamp: message.timestamp,
      });
    } else {
      items.push(...run);
    }

    index = nextIndex;
  }

  return items;
}
