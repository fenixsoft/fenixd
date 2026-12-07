// 文案经 useIntl/intlText（i18n 修复轮 batch-G：本文件静态中文文案迁 i18n 目录）
// 单条消息渲染 —— 迁移自 claudecodeui MessageComponent.tsx（精简版）：
// - 去 i18n / provider logo / 语音 / 附件（图片、文件）/ 交互式 prompt
// - 头像用固定字符（U / 工具 / 错误）与品牌图标（经 HarnessBrand context
//   投影，add-harness-brand-projection 1.3）
// - thinking 折叠用本目录 Reasoning（无 radix 依赖）
import { memo, useMemo } from 'react';
import { useIntl } from '@umijs/max';
import { App } from 'antd';

import { intlText } from '@/utils/intlText';
import type { ChatMessage, ChatMessageType } from './types';
import { formatUsageLimitText } from './chatFormatting';
// 隐藏判定与 toolGrouping 同源单点（code-review item 2faec963d2ea /
// 1dd4d551b484）：渲染与分组共用同一谓词，防双写漂移
import { isThinkingHidden, resultContentToText } from './toolGrouping';
import { Markdown, copyToClipboard } from './Markdown';
import { Reasoning } from './Reasoning';
import { useHarnessBrand, type HarnessBrandValue } from './HarnessBrand';
import ToolCard from './ToolCard';

// 非用户消息的头像与头部文案（code-review item fd9e3ef421b4）：旧实现以三层嵌套
// 三元链选择头像元素与文案，违反本项目前端「禁止嵌套三元」规则（先例：runEvents.ts
// 同款展开、QualityPanel renderOcrStatus、SystemPanel renderAdminField），抽模块级
// helper 以 if/else 表达 error / tool / system / 默认（assistant 等）四分支。
// 品牌投影（add-harness-brand-projection 1.3）：默认（assistant 等 agent 消息）
// 分支的头像图标与头部标签经 useHarnessBrand() 取得——错误/工具/系统等非 agent
// 消息的既有标签语义不变；未注入 Provider 时缺省 Claude 品牌，行为与现状一致。
function avatarFor(type: ChatMessageType, brand: HarnessBrandValue) {
  if (type === 'error') {
    return (
      <div className="flex h-8 w-8 flex-shrink-0 items-center justify-center rounded-full bg-destructive text-sm text-white">
        !
      </div>
    );
  }
  if (type === 'tool') {
    return (
      <div className="flex h-8 w-8 flex-shrink-0 items-center justify-center rounded-full bg-gray-600 text-sm text-white">
        🔧
      </div>
    );
  }
  if (type === 'system') {
    return (
      <div className="flex h-8 w-8 flex-shrink-0 items-center justify-center rounded-full bg-gray-400 text-sm text-white">
        ⚙
      </div>
    );
  }
  return (
    <div className="flex h-8 w-8 flex-shrink-0 items-center justify-center rounded-full p-0.5">
      <brand.Logo className="h-full w-full" />
    </div>
  );
}

function headerLabelFor(type: ChatMessageType, brandName: string) {
  // 文案在调用期经 intlText 取值（禁模块顶层求值，batch-G）
  if (type === 'error') return intlText('common.error');
  if (type === 'tool') return intlText('claudeMsg.message.labelTool');
  if (type === 'system') return intlText('claudeMsg.message.labelSystem');
  return brandName;
}

// 工具错误摘要行的文本化口径（item 66ee31b2f104）：与同一条消息展开后的
// ToolCard 结果区同源（toolGrouping.resultContentToText 单源，code-review
// item 02e9d98baada 防双写漂移）——anthropic tool_result 的 content 可为
// 数组 blocks 形态，此前 String() 直出会渲染字面 '[object Object]'，折叠
// 摘要与展开卡片两态展示分叉
function toolErrorSummaryText(message: ChatMessage): string {
  return resultContentToText(message.toolResult);
}

// 摘要行截断上限（code-review item abcfdb0a987f）：错误摘要行常显渲染且无
// CSS 兜底，失败 Bash/Read 类工具动辄数十万字符 stderr 整段进入常显区，
// 触发 ToolCard RESULT_RENDER_LIMIT 注释载明的同款同步布局卡顿——摘要行取
// 更小的摘要级上限截断，完整内容经上方 ToolCard 展开区（64KiB 口径）查看。
const TOOL_ERROR_SUMMARY_LIMIT = 500;

// JSON 正文展示截断上限（code-review item c10c6645a6eb）：error 类型消息正文
// 常为整段 API 错误 JSON，JSON.parse + indent=2 美化后体积进一步膨胀，整段
// 注入无虚拟化消息列表会触发 ToolCard RESULT_RENDER_LIMIT 注释载明的同款
// 同步布局卡顿（同型问题第三处）——套用 ToolCard 同口径 64KiB；仅展示层
// 截断，完整正文仍在 message.content 不受影响。
const JSON_BODY_RENDER_LIMIT = 64 * 1024;

function ToolErrorSummaryLine({ message }: { message: ChatMessage }) {
  const intl = useIntl();
  const full = toolErrorSummaryText(message);
  const truncated = full.length > TOOL_ERROR_SUMMARY_LIMIT;
  const text = truncated ? full.slice(0, TOOL_ERROR_SUMMARY_LIMIT) : full;
  return (
    <div className="mx-3 mt-1 rounded-md bg-destructive/10 px-3 py-2 text-xs text-destructive">
      {text}
      {truncated && (
        <>
          {' '}
          {intl.formatMessage(
            { id: 'claudeMsg.toolCard.summaryTruncated' },
            { count: full.length },
          )}
        </>
      )}
    </div>
  );
}

// 复制统一复用 Markdown.tsx 的 copyToClipboard（item 562395f77242）：带
// execCommand 降级路径，非安全上下文（如 http://<局域网IP> 访问 dashboard，
// navigator.clipboard 为 undefined）下复制不再静默失效
function MessageCopyControl({ content }: { content: string }) {
  // 失败反馈对齐 ClaudeOutputPane.copyPrompt（item 5b908e7da183）：copyToClipboard
  // 恒 resolve boolean（内部吞错、降级失败返回 false）而非 reject，旧 .catch(() => {})
  // 既接不到异常也掩盖了 false 返回——非安全上下文复制失败时点击无任何反馈
  const { message } = App.useApp();
  const intl = useIntl();
  return (
    <button
      type="button"
      className="text-muted-foreground opacity-0 transition-opacity group-hover:opacity-100"
      title={intl.formatMessage({ id: 'common.copy' })}
      onClick={async () => {
        const ok = await copyToClipboard(content);
        if (!ok) {
          message.error(intl.formatMessage({ id: 'claudeMsg.common.copyFailed' }));
        }
      }}
    >
      {intl.formatMessage({ id: 'common.copy' })}
    </button>
  );
}

type MessageItemProps = {
  message: ChatMessage;
  prevMessage: ChatMessage | null;
  showThinking?: boolean;
};

const MessageItem = memo(({ message, prevMessage, showThinking = false }: MessageItemProps) => {
  // 品牌投影（add-harness-brand-projection 1.3）：agent 消息的头像图标与头部
  // 标签经 context 取得；context 变更穿透 memo 传播，无需props逐层传
  const brand = useHarnessBrand();
  // ChatMessageType 全部类型均参与相邻同类型分组，仅需相邻两条类型一致
  const isGrouped = prevMessage && prevMessage.type === message.type;

  const formattedMessageContent = useMemo(
    () => formatUsageLimitText(String(message.content || '')),
    [message.content],
  );

  // JSON 正文探测与格式化纳入 useMemo（item 14eea692ef38）：此前在渲染 IIFE 内
  // 每次组件渲染都重复 JSON.parse + JSON.stringify，长 JSON 正文叠加父列表重
  // 渲染产生重复解析开销——仅在正文变化时重算，非 JSON 返回 null 走普通分支
  const jsonFormattedContent = useMemo<string | null>(() => {
    const trimmed = formattedMessageContent.trim();
    if (
      (trimmed.startsWith('{') || trimmed.startsWith('[')) &&
      (trimmed.endsWith('}') || trimmed.endsWith(']'))
    ) {
      try {
        return JSON.stringify(JSON.parse(trimmed), null, 2);
      } catch {
        // Not valid JSON, fall through to normal rendering
      }
    }
    return null;
  }, [formattedMessageContent]);

  // 展示文本派生（截断下沉 memo，code-review item c10c6645a6eb）：气泡渲染与
  // 复制按钮共用同一截断文本，保持「剪贴板 == 气泡所见」口径不漂移；全文与
  // 总长度经 totalLength 供截断提示展示
  const jsonBodyView = useMemo(() => {
    if (jsonFormattedContent === null) return null;
    const truncated = jsonFormattedContent.length > JSON_BODY_RENDER_LIMIT;
    return {
      text: truncated ? jsonFormattedContent.slice(0, JSON_BODY_RENDER_LIMIT) : jsonFormattedContent,
      truncated,
      totalLength: jsonFormattedContent.length,
    };
  }, [jsonFormattedContent]);

  const formattedTime = useMemo(() => {
    // 非法 timestamp（缺失/格式错）解析得 Invalid Date，toLocaleTimeString 会把
    // 字面 'Invalid Date' 渲染到头像行/气泡时间（code-review item 4bc55b8aa8d6）：
    // 校验解析结果，非法时省略时间显示（类型契约只保证字段存在，不保证可解析）。
    // 哨兵 0 兜底（runEvents.ts 缺时间戳事件保键稳定所设）解析合法但指向 1970
    // 纪元，同样渲染出误导性假时间（code-review item 99140a20c1e4）：一并省略。
    const t = new Date(message.timestamp);
    return Number.isNaN(t.getTime()) || t.getTime() <= 0 ? '' : t.toLocaleTimeString();
  }, [message.timestamp]);
  // thinkingForced：无正文兜底强制渲染的 thinking（design D4）不受开关隐藏，
  // 否则 thinking-only 流的兜底产物在渲染层被击穿（verification BUG-02）。
  // 判定经 toolGrouping.isThinkingHidden 与分组层同源（item 2faec963d2ea）
  if (isThinkingHidden(message, showThinking)) {
    return null;
  }

  return (
    <div
      className={`chat-message ${message.type} ${isGrouped ? 'grouped' : ''} ${
        message.type === 'user' ? 'flex justify-end px-1 sm:px-0' : 'px-1 sm:px-0'
      }`}
    >
      {message.type === 'user' ? (
        <div className="flex w-full items-end space-x-0 sm:w-auto sm:max-w-[85%]">
          <div className="flex min-w-0 flex-1 flex-col items-end gap-2 sm:flex-initial">
            <div className="group max-w-full rounded-2xl rounded-br-md border border-border/60 bg-muted/60 px-3 py-2 text-foreground shadow-sm">
              <div dir="auto" className="break-words font-serif text-sm">
                <Markdown breaks className="prose prose-sm max-w-none font-serif">
                  {message.content}
                </Markdown>
              </div>
              <div className="mt-1 flex items-center justify-end gap-1 text-xs text-muted-foreground">
                {/* 复制口径与气泡展示同源（item 1c90277944ce）：用户气泡原样渲染
                    message.content，复制原始 content；assistant 气泡渲染的是经
                    formatUsageLimitText（及 JSON 格式化）后的文本，复制同源格式化
                    文本——两处统一为「剪贴板 == 气泡所见」，不做跨类型拉齐 */}
                {String(message.content || '').trim().length > 0 && (
                  <MessageCopyControl content={String(message.content || '')} />
                )}
                <span>{formattedTime}</span>
              </div>
            </div>
          </div>
          {!isGrouped && (
            <div className="hidden h-8 w-8 flex-shrink-0 items-center justify-center rounded-full bg-primary text-sm text-primary-foreground sm:flex">
              U
            </div>
          )}
        </div>
      ) : (
        <div className="w-full">
          {!isGrouped && (
            <div className="mb-2 flex items-center space-x-3">
              {avatarFor(message.type, brand)}
              <div className="whitespace-nowrap text-sm font-medium text-foreground">
                {headerLabelFor(message.type, brand.name)}
              </div>
              <span className="ml-auto text-[11px] text-muted-foreground">{formattedTime}</span>
            </div>
          )}

          <div className="w-full">
            {message.isToolUse ? (
              <>
                {message.displayText && (
                  <Markdown className="prose prose-sm max-w-none font-serif">
                    {String(message.displayText)}
                  </Markdown>
                )}
                <ToolCard message={message} />
                {message.toolResult?.isError && <ToolErrorSummaryLine message={message} />}
              </>
            ) : message.isThinking ? (
              <Reasoning
                defaultOpen={false}
                className="group"
                staticDuration={typeof message.thinkingSeconds === 'number' ? message.thinkingSeconds : undefined}
                preview={typeof message.thinkingPreview === 'string' ? message.thinkingPreview : undefined}
              >
                <Markdown className="prose prose-sm prose-gray max-w-none">
                  {message.content}
                </Markdown>
                <div className="mt-3 flex items-center text-[11px]">
                  <MessageCopyControl content={String(message.content || '')} />
                </div>
              </Reasoning>
            ) : message.type === 'system' ? (
              <div className="whitespace-pre-wrap text-xs text-muted-foreground">
                {formattedMessageContent}
              </div>
            ) : (
              <div dir="auto" className="text-sm text-foreground">
                {(() => {
                  // JSON 探测/格式化结果已 memo 化（item 14eea692ef38），此处只做分支渲染
                  if (jsonBodyView !== null) {
                    return (
                      <div className="my-2">
                        <div className="overflow-hidden rounded-lg border border-border bg-muted">
                          <pre className="overflow-x-auto p-4">
                            <code className="block whitespace-pre font-mono text-sm text-foreground">
                              {jsonBodyView.text}
                            </code>
                          </pre>
                          {/* 截断提示（code-review item c10c6645a6eb）：文案复用
                              ToolCard 同款 resultTruncated（截断口径一致，提示
                              措辞同源） */}
                          {jsonBodyView.truncated && (
                            <div className="px-4 pb-2 text-[10px] text-muted-foreground">
                              {intlText(
                                'claudeMsg.toolCard.resultTruncated',
                                { count: jsonBodyView.totalLength },
                              )}
                            </div>
                          )}
                        </div>
                      </div>
                    );
                  }

                  return message.type === 'assistant' ? (
                    <Markdown className="prose prose-sm prose-gray max-w-none">
                      {formattedMessageContent}
                    </Markdown>
                  ) : (
                    <div className="whitespace-pre-wrap">{formattedMessageContent}</div>
                  );
                })()}
              </div>
            )}

            {message.type === 'assistant' &&
              !message.isThinking &&
              !message.isToolUse &&
              String(message.content || '').trim().length > 0 && (
                /* 复制口径与气泡展示同源（item 1c90277944ce）：气泡渲染的是
                   formatUsageLimitText 后的文本（JSON 正文分支则为截断后的
                   jsonBodyView.text，item d49ecef4bdd2 / c10c6645a6eb），复制
                   同源格式化文本，保证「剪贴板 == 气泡所见」（用户消息侧同理
                   复制其原样展示的 content） */
                <div className="group mt-1 flex w-full items-center gap-2 text-[11px] text-muted-foreground">
                  <MessageCopyControl
                    content={jsonBodyView !== null ? jsonBodyView.text : formattedMessageContent}
                  />
                </div>
              )}
          </div>
        </div>
      )}
    </div>
  );
});

MessageItem.displayName = 'MessageItem';

export default MessageItem;
