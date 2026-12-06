// 文案经 useIntl/intlText（i18n 修复轮 batch-G：本文件静态中文文案迁 i18n 目录）
// 连续同类工具调用合并折叠 —— 迁移自 claudecodeui ToolGroupContainer.tsx（精简版）：
// 去 getToolConfig 依赖，图标/标签取自 toolGrouping 的单点映射（与 ToolCard 共源）。
// add-run-record-readability 2.1：同类连续组渲染语义化组标题；编辑组收起态按
// 首现顺序去重展示文件路径。
import { useMemo, useState } from 'react';
import { useIntl } from '@umijs/max';

import type { ChatMessage } from './types';
import type { ToolGroupItem } from './toolGrouping';
import { editFilePaths, TOOL_CLASS_ICONS, toolCardPreview, toolIcon } from './toolGrouping';
import MessageItem from './MessageItem';
import ToolCard from './ToolCard';

// 非编辑组收起态预览的消息条数上限
const PREVIEW_COUNT = 2;

interface ToolGroupContainerProps {
  group: ToolGroupItem;
  getMessageKey: (message: ChatMessage) => string;
  showThinking?: boolean;
}

export default function ToolGroupContainer({
  group,
  getMessageKey,
  showThinking = false,
}: ToolGroupContainerProps) {
  const [isExpanded, setIsExpanded] = useState(false);
  const intl = useIntl();
  // 同类组用语义化标题（组名已含计数，省去 xN 徽标）；同名连续组沿用工具名
  const label = group.groupTitle || group.toolName;
  // 组头类图标经 toolGrouping.TOOL_CLASS_ICONS 单源（code-review item
  // 30c470894be5）：不再本地复制字面量，与 ToolCard 卡片图标共源
  const icon = group.groupKind
    ? TOOL_CLASS_ICONS[group.groupKind]
    : toolIcon(group.toolName);

  const preview = useMemo(() => {
    // 编辑组收起态：按首现顺序去重展示文件路径（design D2）
    if (group.groupKind === 'edit') {
      const paths = editFilePaths(group.messages);
      const visible = paths.slice(0, 3);
      const text = visible.join(', ');
      if (!text) return '';
      const extra = paths.length - visible.length;
      return extra > 0
        ? intl.formatMessage({ id: 'claudeMsg.toolGroup.moreFiles' }, { text, count: extra })
        : text;
    }
    const visiblePreviews = group.messages
      .slice(0, PREVIEW_COUNT)
      .map((m) => toolCardPreview(m))
      .filter(Boolean);

    // 「+N 条」按未展示的消息条数计，与预览是否为空的展示口径解耦
    const extraCount = Math.max(0, group.messages.length - PREVIEW_COUNT);
    const previewText = visiblePreviews.join(', ');

    if (!previewText) {
      return extraCount > 0
        ? intl.formatMessage({ id: 'claudeMsg.toolGroup.moreMessages' }, { count: extraCount })
        : '';
    }

    return extraCount > 0
      ? intl.formatMessage(
          { id: 'claudeMsg.toolGroup.previewMoreMessages' },
          { text: previewText, count: extraCount },
        )
      : previewText;
  }, [group.messages, group.groupKind, intl]);

  return (
    <div className="chat-message tool px-3 sm:px-0">
      <button
        type="button"
        className="group flex w-full items-center gap-2 border-l-2 border-border rounded-r-md bg-muted/25 px-3 py-2 text-left transition-colors hover:bg-muted/40"
        onClick={() => setIsExpanded((current) => !current)}
        aria-expanded={isExpanded}
      >
        <svg
          className={`h-3.5 w-3.5 flex-shrink-0 text-muted-foreground transition-transform ${isExpanded ? 'rotate-90' : ''}`}
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="2"
          strokeLinecap="round"
          strokeLinejoin="round"
          aria-hidden
        >
          <path d="M9 18l6-6-6-6" />
        </svg>
        <span className="flex h-5 w-5 flex-shrink-0 items-center justify-center rounded bg-background/80 text-xs font-medium">
          {icon}
        </span>
        <span className="min-w-0 flex-shrink-0 text-xs font-medium text-foreground">{label}</span>
        {!group.groupTitle && (
          <span className="flex-shrink-0 rounded-full bg-muted px-1.5 py-0.5 text-[10px] font-medium text-muted-foreground">
            x{group.messages.length}
          </span>
        )}
        {preview && (
          <>
            <span className="text-[10px] text-muted-foreground/40">/</span>
            <span className="min-w-0 truncate font-mono text-xs text-muted-foreground">{preview}</span>
          </>
        )}
      </button>

      {isExpanded && (
        <div className="mt-2 space-y-3 sm:space-y-4">
          {group.messages.map((message, index) => (
            <MessageItem
              key={getMessageKey(message)}
              message={message}
              prevMessage={index > 0 ? group.messages[index - 1] : null}
              showThinking={showThinking}
            />
          ))}
        </div>
      )}
    </div>
  );
}
