// 文案经 useIntl/intlText（i18n 修复轮 batch-G：本文件静态中文文案迁 i18n 目录）
// 消息列表面板 —— 迁移自 claudecodeui ChatMessagesPane.tsx（精简版）：
// 去 provider 管理/分页加载/导出/权限/空态组件，保留分组渲染 + 聊天区布局，
// 新增滚动跟随（接近底部时新消息自动滚到底）。
import { memo, useCallback, useLayoutEffect, useMemo, useRef } from 'react';
import { useIntl } from '@umijs/max';

import type { ChatMessage } from './types';
import { getIntrinsicMessageKey } from './messageKeys';
import { groupConsecutiveTools, isToolGroupItem } from './toolGrouping';

import MessageItem from './MessageItem';
import ToolGroupContainer from './ToolGroupContainer';

interface ClaudeMessageListProps {
  messages: ChatMessage[];
  showThinking?: boolean;
}

const BOTTOM_STICKY_THRESHOLD_PX = 80;

function ClaudeMessageList({ messages, showThinking = false }: ClaudeMessageListProps) {
  const intl = useIntl();
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const stickToBottomRef = useRef(true);

  const groupedMessages = useMemo(
    () => groupConsecutiveTools(messages, showThinking),
    [messages, showThinking],
  );

  // Stable, deterministic keys for the messages rendered this pass.
  // Deriving keys purely from this render's ordered messages (intrinsic key,
  // disambiguated by occurrence index on collision) yields the same key for the
  // same message order, so React preserves existing DOM nodes on prepend/append
  // ——该稳定性仅在无键碰撞时成立（适用边界，code-review item 68a12dff1333）：
  // 「加载更早事件」前置的消息若与既有消息落入同一内在键，其后同键消息的出现
  // 序号整体 +1，React 视为不同元素而卸载重挂（ToolCard 展开态 / Reasoning 折叠
  // 态丢失）。碰撞域极窄：本仓库唯一生产源 runEventsToChatMessages 中，七个身份
  // 字段仅 tool 消息携带（CLI tool_use id 全局唯一；id 缺失时回退 tool-<序号>
  // 本身即随位置漂移，属 runEvents.ts 兜底面、与本消歧无关），其余消息全走
  // 「时间戳 + toolName + 前 48 字符」回退键，撞键须同毫秒 + 同型 + 同前缀（或
  // 多条缺时间戳哨兵 0 事件内容重复），且事件级 prependWithoutOverlap 已保证前置
  // 事件与已加载窗口互不重复。按首次出现登记跨渲染 Map 理论上可消此边界，但
  // 变更消息（toolResult / thinking / task 回填）每轮转换换新引用，按对象身份
  // 登记的键随之漂移、活跃回填卡片反被重挂，劣化流式场景，故保留现实现。
  const messageKeyMap = useMemo(() => {
    const keys = new WeakMap<ChatMessage, string>();
    const occurrences = new Map<string, number>();
    const assign = (message: ChatMessage) => {
      const intrinsicKey = getIntrinsicMessageKey(message) ?? 'message-generated';
      const seen = occurrences.get(intrinsicKey) ?? 0;
      occurrences.set(intrinsicKey, seen + 1);
      keys.set(message, seen === 0 ? intrinsicKey : `${intrinsicKey}__${seen}`);
    };
    for (const item of groupedMessages) {
      if (isToolGroupItem(item)) {
        item.messages.forEach(assign);
      } else {
        assign(item);
      }
    }
    return keys;
  }, [groupedMessages]);

  const getMessageKey = useCallback(
    (message: ChatMessage) =>
      messageKeyMap.get(message) ?? getIntrinsicMessageKey(message) ?? 'message-generated',
    [messageKeyMap],
  );

  // 滚动跟随：接近底部时新内容自动滚到底，用户上滚阅读历史时不打扰
  // useLayoutEffect 在绘制前同步滚动，避免流式追加时先露底再跳底的抖动；
  // showThinking 入依赖：切换 thinking 显示会改变分组与高度，也须重新贴底。
  useLayoutEffect(() => {
    const el = scrollRef.current;
    if (!el || !stickToBottomRef.current) return;
    el.scrollTop = el.scrollHeight;
  }, [messages, showThinking]);

  const handleScroll = useCallback(() => {
    const el = scrollRef.current;
    if (!el) return;
    const distance = el.scrollHeight - el.scrollTop - el.clientHeight;
    stickToBottomRef.current = distance < BOTTOM_STICKY_THRESHOLD_PX;
  }, []);

  return (
    <div
      ref={scrollRef}
      onScroll={handleScroll}
      className="claude-msg-pane relative min-h-0 flex-1 overflow-y-auto overflow-x-hidden pt-3 pb-3"
    >
      <div className="w-full space-y-3 px-2 sm:px-4 sm:space-y-4">
        {messages.length === 0 ? (
          <div className="mt-8 text-center text-muted-foreground">
            {/* 空态文案走 claudeMsg.list.empty 键（item 6ce5dc26b09a）：此前硬编码
                中文，en-US 档下空态恒显中文，与 claude-msg 目录 batch-G 口径不一致 */}
            <p className="text-sm">{intl.formatMessage({ id: 'claudeMsg.list.empty' })}</p>
          </div>
        ) : (
          groupedMessages.map((item) => {
            if (isToolGroupItem(item)) {
              const first = item.messages[0];
              return (
                <ToolGroupContainer
                  key={`tool-group-${getMessageKey(first)}`}
                  group={item}
                  getMessageKey={getMessageKey}
                  showThinking={showThinking}
                />
              );
            }
            // 顶层有意不做相邻同角色合并：prevMessage 恒为 null，MessageItem 的
            // isGrouped（grouped class / 头像与头部抑制）在此永不生效，
            // 仅由 ToolGroupContainer 展开组内时传入真实 prevMessage 驱动。
            return (
              <MessageItem key={getMessageKey(item)} message={item} prevMessage={null} showThinking={showThinking} />
            );
          })
        )}
      </div>
    </div>
  );
}

export default memo(ClaudeMessageList);
