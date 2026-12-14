// 集成验证时间轴节点的进度行文案单源（2026-12-14 用户指令「当前所进行的
// 事情，要在上方进度条中显示」）。
//
// 「当前事项」由后端推导：进行中且处于 agent 阶段的轮次，节点带
// current_scenario = 按声明序首个尚无判词的场景名
//（core/dashboard/data/timeline.py _iv_current_scenario）。本函数只负责拼行：
// 容器创建阶段显示创建提示；agent 阶段「场景进度 x/y」，后端下发当前场景时
// 追加「当前：<场景名>」，全部场景已出判词而轮次仍活跃时追加收尾态。
import type { SpecDetail } from '@/services/dashboard';

/** 时间轴节点类型（与 SpecTimeline.tsx 的 TimelineItem 同源：SpecDetail.timeline 元素）。 */
type TimelineNode = NonNullable<SpecDetail['timeline']>[number];

export type IvMessageFormatter = (
  id: string,
  values?: Record<string, string | number>,
) => string;

export function ivProgressLine(
  item: TimelineNode,
  progress: { done: number; total: number },
  fmt: IvMessageFormatter,
): string {
  if (item.phase === 'creating') return fmt('projects.iv.phase.creating');
  const head = fmt('projects.iv.progress', {
    done: progress.done || 0,
    total: progress.total || 0,
  });
  const name = item.current_scenario;
  if (name) return `${head} · ${fmt('projects.timeline.iv.current', { name })}`;
  if ((progress.done || 0) >= (progress.total || 0)) {
    return `${head} · ${fmt('projects.timeline.iv.finalizing')}`;
  }
  return head;
}
