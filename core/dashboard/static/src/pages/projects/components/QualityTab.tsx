// QualityTab.tsx — 项目页「代码审查」分面（add-code-review-agent-and-quality-tab D7/5.2-5.10）
//
// 承载当前代码仓的 code-review 问题台账：
// - 可复选问题表格（严重度/问题/状态列，严重度与状态过滤排序）；
//   「问题」列两行堆叠：第一行 标题 + 文件:行（同行不换行）/ 第二行 内容
//   （内容最多两行，悬浮浮层显示全文）；
//   浮层用 Popover + Markdown 渲染（与「功能开发」分面「名称」列的 Why 浮层同形制，
//   描述里的 `` `code` `` / 列表 / 表格按 Markdown 排版）
// - 右上角五个动作按钮（全库审查 / 当期审查 / 自动修复 / 生成修复 SPEC / 全部忽略）
//   「生成修复 SPEC」MUST 先弹确认框（含执行时间三档，2026-09-20 用户要求）；
//   时刻选择器与设置页「同意立项」共用 ScheduleFields（单一实现点）
// - 运行中真实进度条（done/total 百分比）+ 当前文件 + 取消按钮
// - 表格无操作列（2026-09-24 用户要求：逐条「忽略/清除归属」入口随列下线）；
//   批量「全部忽略」= 把表格勾选的条目置 ignored（2026-09-20 用户要求）
//
// 配置归属（2026-09-19 用户决策）：本分面**只读触发与展示**，不再承载
// admin.code_review.enabled 开关——配置项归设置页「质量」页签统一管理
// （QualityPanel.tsx），分面承担的是「看结果 + 手动触发」。
//
// active 门控（按需加载约定）：仅在选中本分面时拉取数据与订阅 SSE，
// 未选中零请求（project-page-tabs 按需加载语义）。
import { useCallback, useEffect, useRef, useState } from 'react';
import type { Key } from 'react';
import {
  Alert,
  App,
  Button,
  Card,
  Popover,
  Select,
  Space,
  Table,
  Tag,
  Typography,
  theme,
} from 'antd';
import type { ColumnsType } from 'antd/es/table';
import Markdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { useIntl } from '@umijs/max';
import { markdownComponents } from '@/components/markdown-shared';
import {
  ApiError,
  cancelRun,
  generateFixSpec,
  getCodeFixRunResult,
  getCodeReviewItems,
  getCodeReviewProgress,
  getCodeReviewRunResult,
  getConfig,
  isTriggerResultForRequest,
  setCodeReviewItemStatus,
  triggerCodeFixRun,
  triggerCodeReview,
} from '@/services/dashboard';
import type { CodeFixRunResult, CodeReviewItem, CodeReviewProgress, CodeReviewRunResult } from '@/services/dashboard';
import CodeFixProgressCard from './CodeFixProgressCard';
import { facetCardStyles } from './facetCardStyles';
import ProgressBarTile from './ProgressBarTile';
import ScheduleFields, {
  describeStartAfter,
  isStartAfterValid,
  nextRunAtISO,
} from '@/components/ScheduleFields';
import type { AcceptSchedule } from '@/components/ScheduleFields';
import { useIsMobile } from '@/hooks/useIsMobile';
// SSE 单源连接共享 hook（样板收敛 code-review item 97a49df83a67）：连接管理
// / 解析守卫 / 卸载 close 移交单源，本组件只留事件过滤与心跳兜底
import { useStreamEvents } from '@/hooks/useStreamEvents';

// remarkPlugins 提为模块级常量（code-review item 201fe8d8fd75）：内联 [remarkGfm]
// 数组每次渲染新建引用会让 react-markdown 把浮层整段描述重新 parse（SSE 帧、
// 30s 心跳轮询、选中变化等与本页内容无关的重渲染也触发），比照 help 页
// HELP_REMARK_PLUGINS / KnowledgeTab KNOWLEDGE_REMARK_PLUGINS 先例复用同一引用。
const QR_REMARK_PLUGINS = [remarkGfm];

interface QualityTabProps {
  project: string;
  active: boolean;
}

// 严重度色系：high/medium/low 三档是 ocr scan 产出经 agent「原样透传」落台账
// 的漂移值（提示词 agents/code-review.md 契约四档 critical|major|minor|info，
// 归一责任在 agent，实测 Fenix Harness 台账漂移 80/543 条），色系按后端读侧归一口径
// 对齐（high/medium→major 档 orange，low→minor 档 gold）。
// 排序权重表不在此维护：两列排序已下沉 server-side（2026-09-24 台账分页配套，
// 权重/白名单见 dashboard/data/code_review.py read_code_review_items）。
const SEVERITY_COLOR: Record<string, string> = {
  critical: 'red',
  high: 'orange',
  major: 'orange',
  medium: 'orange',
  minor: 'gold',
  low: 'gold',
  info: 'blue',
};

// 恒等占位映射（code-review item db49364585bf）：键值相同、当前不改变任何
// 渲染结果，保留作将来中文化预留位（真映射见下方 REVIEW_KIND_TEXT）
const STATUS_TEXT: Record<string, string> = {
  open: 'open',
  in_spec: 'in_spec',
  resolved: 'resolved',
  ignored: 'ignored',
};

// review_kind 英文枚举 → 中文文案（枚举值与 core/code_review.py 的
// review_kind 契约对齐；未收录值回退英文原样，与 STATUS_TEXT 同风格）
const REVIEW_KIND_TEXT: Record<string, string> = {
  scheduled: 'projects.quality.reviewKind.scheduled',
  manual_full: 'projects.quality.reviewKind.manualFull',
  manual_window: 'projects.quality.reviewKind.manualWindow',
};

// 条目表格 server-side 分页页大小（2026-09-24 用户要求：台账 resolved 上千行
// 不再一次全量拉取，过滤/分页下沉后端；与既有分页 UI 的 pageSize:10 一致）
const ITEMS_PAGE_SIZE = 10;

const STATUS_COLOR: Record<string, string> = {
  open: 'blue',
  in_spec: 'purple',
  resolved: 'green',
  ignored: 'default',
};

// 状态过滤下拉选项（value/label 单源）：状态 Select 与表格空态文案共用同一
// 词表，避免平行维护漂移（code-review item 0ca9da12f1df）。
// resolved 选项文案（evo-code-review-snapshot-writeoff-integrity R4）：
// 「已修复」改为来源中立的「已核销」——快照核销（本轮未再观测）与合回修复
// 核销在该状态下混列，单称「已修复」会把假清零计入修复成果；具体来源由
// 行内 RESOLUTION_BADGE 徽标分列展示。
const STATUS_FILTER_OPTIONS = [
  { value: 'open', label: 'projects.quality.status.open' },
  { value: 'in_spec', label: 'projects.quality.status.inSpec' },
  { value: 'resolved', label: 'projects.quality.status.resolved' },
  { value: 'ignored', label: 'projects.quality.status.ignored' },
];

// 查表自有键防御单源（code-review item a566f22db9e8，口径同 projectHomeShared
// .prismLanguageFor / RegressionTab.kindLabel）：severity/status/resolution/
// review_kind 皆后端下发的自由字符串，裸下标查找恰命中 Object.prototype 继承键
// （constructor/toString 等）时拿到函数且 truthy，`|| 'default'`/`??` 兜底被
// 短路——函数被当 Tag color 传入，或 formatMessage({ id: 函数 }) 渲染期抛错。
// 命中自有键返回表值，未命中返回 fallback（各调用点既有兜底值逐字不变）。
function lookupOwn<T>(table: Record<string, T>, key: string, fallback: T): T {
  return Object.prototype.hasOwnProperty.call(table, key) ? table[key] : fallback;
}

// resolved 条目核销来源徽标（evo-code-review-snapshot-writeoff-integrity
// R4）：code-fix-auto=已修复（合回修复核销）/ snapshot_closed=快照关闭
// （本轮未再观测而关闭，非修复成果）；resolution 缺失（存量历史条目）按
// 快照关闭口径解读（后端不回填改写存量，design 决策 3）。
const RESOLUTION_BADGE: Record<string, { text: string; color: string }> = {
  'code-fix-auto': { text: 'projects.quality.resolution.codeFixAuto', color: 'green' },
  snapshot_closed: { text: 'projects.quality.resolution.snapshotClosed', color: 'default' },
};

function resolutionBadgeOf(rec: CodeReviewItem): { text: string; color: string } {
  return lookupOwn(RESOLUTION_BADGE, rec.resolution ?? '', { text: 'projects.quality.resolution.snapshotClosed', color: 'default' });
}

// 复发链次级标签（fix-review-writeoff-chain-and-terminal-dedup 3.2）：带
// recurrence_of 的行渲染「复发自 {item_id 前 8 位}」（title 悬浮显示全
// id）——终态相似命中改为新建条目后，读侧可见复发关系（新缺陷回修复池、
// 与旧条目的因果可聚合）。缺字段的存量条目不渲染（后端无归一/不补缺省，
// 零迁移）。桌面「问题」列标题行与移动端堆叠卡 Tag 行共用本组件。
function RecurrenceTag({ rec }: { rec: CodeReviewItem }) {
  const intl = useIntl();
  if (!rec.recurrence_of) return null;
  return (
    <Tag
      color="default"
      style={{ flex: '0 0 auto', marginInlineEnd: 0, fontSize: 12, lineHeight: '18px' }}
      title={rec.recurrence_of}
    >
      {intl.formatMessage(
        { id: 'projects.quality.recurrenceOf' },
        { itemId: rec.recurrence_of.slice(0, 8) },
      )}
    </Tag>
  );
}

// ── 「问题」列单元格：两行堆叠 + 内容行悬浮浮层 ──────────────────────
// 行布局（2026-09-20 用户要求）：第一行 = 问题标题 + `文件:行`（同一行不换行，
// `文件:行` 过长时单行省略 + 原生 tooltip）；第二行 = 内容。
// 浮层形制对齐「功能开发」分面「名称」列的 Why 浮层（Popover + Markdown 渲染）：
// 描述里常见 `` `code` `` / 列表 / 表格，纯文本 Tooltip 会原样显示反引号，
// 这里按 Markdown 排版。
// 宽度（2026-09-20 用户要求）：浮层宽度 = 所在「问题」列宽度的 80%——列宽随
// 视口自适应（无固定 width），故在悬浮时实测所在 td 宽度再换算，而非写死 px。
// 延迟（2026-09-20 用户要求）：鼠标悬停满 1s 才弹出浮层，快速划过不触发
// （避免浏览列表时浮层乱闪）；移出经短延迟窗口关闭，浮层本体纳入停留判定
// （code-review item 1662abbac61e：移入浮层滚动/复制全文不断开）。
// 魔数收敛（code-review item ba13417eb1ff）：本组件用到的间隔/比例一律抽
// 具名模块常量，SSE 端点走 services/dashboard 的 STREAM_URL 单源。
const POPOVER_DELAY_MS = 1000;
// 浮层宽度 = 所在「问题」列 td 实测宽度的比例（见上方「宽度」注释）
const POPOVER_WIDTH_RATIO = 0.8;
// 已弹出浮层的延迟关闭窗口（code-review item 1662abbac61e）：浮层受控弹出后
// 用户移入浮层本体（placement topLeft，位于单元格上方）即离开 Paragraph，
// 原实现立即关闭使全文无法滚动/复制。移出后先开本窗口再关，窗口内鼠标进入
// 浮层本体或移回单元格即取消关闭，仅真正离开两者时关闭；窗口同时覆盖
// Paragraph 与浮层间的 arrow 间隙段。
const POPOVER_CLOSE_DELAY_MS = 150;
// 运行中进度轮询间隔（运行结束即 clearInterval）
const PROGRESS_POLL_INTERVAL_MS = 2000;
// 心跳兜底刷新间隔（SSE 不可达时保底新鲜度，见下方 effect 注释）
const HEARTBEAT_REFRESH_INTERVAL_MS = 30000;
// 触发后「等结果」轮询预算（add-code-review-trigger-ack 3.3）：1s 间隔轮询
// run-result，超过即兜底提示并解禁（含 daemon 旧码未落结果文件的场景）
const ACK_RESULT_POLL_BUDGET_MS = 120_000;
// started 后「等启动」轮询预算（add-code-review-trigger-ack 3.4）：2s 间隔
// 轮询 progress 等 running=true，超过即「启动较慢」提示并解禁（30s 心跳兜底）
const ACK_START_POLL_BUDGET_MS = 60_000;
// 触发修复后「等结果」轮询预算：1s 间隔轮询判定结果，超过即提示未受理（见 handleTriggerFixRun）
const FIX_RUN_RESULT_POLL_BUDGET_MS = 20_000;

function ProblemCell({ rec }: { rec: CodeReviewItem }) {
  const [open, setOpen] = useState(false);
  const [popoverWidth, setPopoverWidth] = useState<number>();
  const cellRef = useRef<HTMLDivElement>(null);
  const timerRef = useRef<number | null>(null);
  // 延迟关闭定时器（1662abbac61e）：移出 Paragraph 后开的关闭窗口
  const closeTimerRef = useRef<number | null>(null);

  // 定时器统一清理：卸载 / 移出 / 重复进入都不会留下悬挂 timer
  const clearTimer = () => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  };

  const clearCloseTimer = () => {
    if (closeTimerRef.current !== null) {
      window.clearTimeout(closeTimerRef.current);
      closeTimerRef.current = null;
    }
  };

  const handleEnter = () => {
    // 移回单元格取消延迟关闭（1662abbac61e）：单元格与浮层同为停留区
    clearCloseTimer();
    clearTimer();
    // 宽度在延迟结束、真正弹出前实测（列宽可能因视口/内容变化）
    timerRef.current = window.setTimeout(() => {
      timerRef.current = null;
      const td = cellRef.current?.closest('td');
      const colWidth = td?.getBoundingClientRect().width ?? 0;
      if (colWidth > 0) setPopoverWidth(Math.round(colWidth * POPOVER_WIDTH_RATIO));
      setOpen(true);
    }, POPOVER_DELAY_MS);
  };

  // 移出 Paragraph（1662abbac61e）：取消未触发的打开定时器并开延迟关闭窗口
  // ——窗口内鼠标移入浮层本体（handlePopoverEnter）或移回单元格（handleEnter）
  // 都取消关闭，窗口到期才真正关闭；未弹出时窗口到期 setOpen(false) 幂等。
  const handleLeave = () => {
    clearTimer();
    clearCloseTimer();
    closeTimerRef.current = window.setTimeout(() => {
      closeTimerRef.current = null;
      setOpen(false);
    }, POPOVER_CLOSE_DELAY_MS);
  };

  // 鼠标移入浮层本体：取消延迟关闭，保持浮层开启（滚动/复制全文）
  const handlePopoverEnter = () => {
    clearCloseTimer();
  };

  // 鼠标离开浮层本体：真正离开单元格与浮层两者，立即关闭
  const handlePopoverLeave = () => {
    clearCloseTimer();
    setOpen(false);
  };

  useEffect(
    () => () => {
      clearTimer();
      clearCloseTimer();
    },
    [],
  );

  return (
    <div ref={cellRef}>
      <Space direction="vertical" size={2} style={{ width: '100%' }}>
        {/* 第一行：问题标题 + 文件:行（同一行，`文件:行` 过长时单行省略，
            不换行——用户 2026-09-20 要求）。标题同样 nowrap + 省略（code-review
            item f5f87cee3ace）：缺省 whiteSpace 下长标题会换行、挤压 `文件:行`，
            破坏单行布局契约；flex 收缩 + 省略后超长标题截断展示。 */}
        <div style={{ display: 'flex', alignItems: 'baseline', gap: 8, minWidth: 0 }}>
          <span
            style={{
              fontWeight: 500,
              flex: '0 1 auto',
              minWidth: 0,
              overflow: 'hidden',
              textOverflow: 'ellipsis',
              whiteSpace: 'nowrap',
            }}
          >
            {rec.title}
          </span>
          {/* 复发链次级标签（3.2）：带 recurrence_of 的行在标题旁展示 */}
          <RecurrenceTag rec={rec} />
          <Typography.Text
            code
            style={{ fontSize: 12, flex: '0 1 auto', minWidth: 0 }}
            ellipsis={{ tooltip: true }}
          >
            {rec.file}:{rec.line}
          </Typography.Text>
        </div>
        {/* 第二行：内容，最多两行，悬浮显示全文 */}
        <Popover
          open={open}
          placement="topLeft"
          content={
            <div
              // 浮层本体纳入停留判定（1662abbac61e）：在浮层内滚动/复制期间
              // 不触发关闭，离开浮层本体才关
              onMouseEnter={handlePopoverEnter}
              onMouseLeave={handlePopoverLeave}
              style={{
                width: popoverWidth ? `${popoverWidth}px` : undefined,
                maxWidth: '80vw',
                fontSize: 13,
                lineHeight: 1.65,
              }}
            >
              <Markdown remarkPlugins={QR_REMARK_PLUGINS} components={markdownComponents}>
                {`[${rec.category}] ${rec.description}`}
              </Markdown>
            </div>
          }
        >
          <Typography.Paragraph
            type="secondary"
            style={{ fontSize: 12, marginBottom: 0, wordBreak: 'break-word' }}
            ellipsis={{ rows: 2, tooltip: false }}
            onMouseEnter={handleEnter}
            onMouseLeave={handleLeave}
          >
            [{rec.category}] {rec.description}
          </Typography.Paragraph>
        </Popover>
      </Space>
    </div>
  );
}

// 移动端（<768）堆叠卡形态的「问题」单元格：严重度/状态 Tag 行 → 标题
// （换行）→ 文件:行（换行）→ 描述全文（换行）。与桌面版 ProblemCell 的
// 差异：① 标题不再与文件:行挤同一行（nowrap 单行契约在 139px 列宽下
// 只剩 6~8 字）；② 描述直接全文展示——桌面版全文走悬浮 1s 的 Popover，
// 触屏设备没有 hover，该通道在移动端不可达。
function ProblemCellMobile({ rec }: { rec: CodeReviewItem }) {
  const intl = useIntl();
  const badge = rec.status === 'resolved' ? resolutionBadgeOf(rec) : null;
  return (
    <Space direction="vertical" size={4} style={{ width: '100%' }}>
      <Space size={4} wrap>
        <Tag color={lookupOwn(SEVERITY_COLOR, rec.severity, 'default')} style={{ marginInlineEnd: 0 }}>
          {rec.severity}
        </Tag>
        <Tag color={lookupOwn(STATUS_COLOR, rec.status, 'default')} style={{ marginInlineEnd: 0 }}>
          {lookupOwn(STATUS_TEXT, rec.status, rec.status)}
        </Tag>
        {/* resolved 来源徽标（R4）：快照核销与合回修复在移动端同样分列 */}
        {badge && (
          <Tag color={badge.color} style={{ marginInlineEnd: 0 }}>
            {intl.formatMessage({ id: badge.text })}
          </Tag>
        )}
        {/* 复发链次级标签（3.2）：移动端堆叠卡同样可见复发关系 */}
        <RecurrenceTag rec={rec} />
      </Space>
      <Typography.Text style={{ fontWeight: 500, wordBreak: 'break-word' }}>
        {rec.title}
      </Typography.Text>
      <Typography.Text code type="secondary" style={{ fontSize: 12, wordBreak: 'break-all' }}>
        {rec.file}:{rec.line}
      </Typography.Text>
      <Typography.Paragraph
        type="secondary"
        style={{ fontSize: 12, marginBottom: 0, whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}
      >
        [{rec.category}] {rec.description}
      </Typography.Paragraph>
    </Space>
  );
}

export default function QualityTab({ project, active }: QualityTabProps) {
  const intl = useIntl();
  const { message, modal } = App.useApp();
  // 「审查进行中」卡片底色 theme token 单源（code-review item cfc1bf612341）：
  // 与并排 CodeFixProgressCard 同用 colorFillQuaternary，暗色主题下两卡不再
  // 一暗一白分裂；useToken 只能在组件内调用（CodeFixProgressCard 同款）。
  const { token } = theme.useToken();
  // <768 窄屏布局切换：台账表从「严重度/问题/状态」三列切换为单列堆叠卡
  // （390px 视口下「问题」列仅 139px，单行 nowrap 契约把标题压到 6~8 字；
  // 触屏无 hover，悬浮 Popover 全文通道不可达——2026-09-25 移动端实测）。
  const isMobile = useIsMobile();
  const [items, setItems] = useState<CodeReviewItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [selectedKeys, setSelectedKeys] = useState<Key[]>([]);
  const [severityFilter, setSeverityFilter] = useState<string | undefined>();
  const [statusFilter, setStatusFilter] = useState<string | undefined>('open');
  const [progress, setProgress] = useState<CodeReviewProgress | null>(null);
  // 审查进度读取失败的可见错误态（code-review item c936bdeb1a76，对齐
  // ArchitectureTab 55aea63bbe02 / RegressionTab e419d82ceb2b 的轮询失败止损
  // 口径）：止损只停定时器的话，progress 停在最后一次成功快照，running 态会
  // 一直渲染「审查进行中」且进度不再推进，toast 消失后无任何错误展示与恢复
  // 入口。这里把失败暴露为常驻错误条 + 重试读取按钮；仅记录「进度读取失败」，
  // 不改写 progress，与 run 真实失败语义不混淆。下一次成功读取（含既有 30s
  // 心跳的自愈读取）或切换项目即清除。
  const [progressReadError, setProgressReadError] = useState<string | null>(null);
  // 条目表格 server-side 分页态（2026-09-24）：页码/过滤后总数；fixRunning
  // 来自 CodeFixProgressCard 的运行态上抛，供「自动修复」按钮门控。
  // total 为 undefined（后端未升级，返回无 total 的旧契约）时传给 antd 回退
  // 「按 dataSource 长度」的本地分页口径——旧后端下退化为一次性加载+本地翻页，
  // 新后端（daemon 重启后）起 server-side 生效。
  const [itemsPage, setItemsPage] = useState(1);
  const [itemsTotal, setItemsTotal] = useState<number | undefined>(undefined);
  // 排序 server-side（2026-09-24 台账分页配套）：severity/status 两列排序的
  // 字段/方向经 loadItems 下发后端，全量排序后再切片——客户端 sorter 在分页
  // 形态下只重排当页 10 行，排序语义失真。sortField 为 undefined 即取消排序，
  // 回退后端默认排序（severity 升序）；排序变化与过滤同约定回第 1 页。
  const [sortField, setSortField] = useState<'severity' | 'status' | undefined>();
  const [sortOrder, setSortOrder] = useState<'ascend' | 'descend' | undefined>();
  const [fixRunning, setFixRunning] = useState(false);
  const handleFixRunningChange = useCallback((r: boolean) => setFixRunning(r), []);
  const [generating, setGenerating] = useState(false);
  // 触发/取消请求进行中的 pending 门控（code-review item 133cba8a5748）：旧实现
  // 仅依据 progress 快照 disable 按钮、且 handleTrigger 只乐观写 runningRef 不
  // 置 progress，在「新一轮 run 已开始 / run 刚结束」窗口内可重复触发或取消到
  // 错误 review_id。用独立的 pending 态在这两个动作进行期间禁用按钮。
  const [actionPending, setActionPending] = useState(false);
  const actionPendingRef = useRef(false);
  // 「自动修复」独立 pending 门控（add-code-fix-manual-trigger 4.1）：
  // 触发流程含最长 20s 的结果轮询，不复用 actionPending——否则轮询期间
  // 其余动作按钮被连带禁用 20s。
  const [fixRunPending, setFixRunPending] = useState(false);
  const fixRunPendingRef = useRef(false);
  // 触发成功重启信号（code-review item 62f764043d88）：CodeFixProgressCard
  // 随 Tab 常驻挂载、轮询停即死；触发成功递增本计数作为 restartKey 传入，
  // 重启其轮询以接管新修复链的进度展示（触发成功不额外操作的既有契约不变）。
  const [fixRunRestartTick, setFixRunRestartTick] = useState(0);
  const pollTimerRef = useRef<number | null>(null);
  // 自动修复 20s 轮询取消哨（code-review item 34247364a750）：卸载/切页签/
  // 切项目时由 SSE effect 清理置位（与 pollTimerRef 同点清理），轮询每轮与
  // 出消息前检查——不再对用户已离开的页面继续 1s 轮询 20s、也不向已卸载
  // 组件弹成功/失败 toast。
  const fixRunPollAbortedRef = useRef(false);
  // 审查触发受理等待轮询取消哨（add-code-review-trigger-ack 3.2）：复用
  // fixRunPollAbortedRef 模式——卸载/切页签/切项目时由 SSE effect 清理置位
  // （同点清理），两段等待轮询每轮与出消息前检查——不向已离开的页面继续
  // 轮询，也不向已卸载组件弹提示。
  const ackPollAbortedRef = useRef(false);
  // 受理等待独立门控态（add-code-review-trigger-ack 3.2）：触发后的两段等待
  // （等结果 120s + 等启动 60s）只禁用两个审查触发按钮，不并入
  // actionPending——后者语义是「HTTP 请求进行中」，会连带禁用取消与自动
  // 修复按钮。
  const [ackPending, setAckPending] = useState(false);
  const ackPendingRef = useRef(false);
  // 在途态 ref 镜像（code-review item 086a8a10e39d，对齐 RegressionTab
  // 3c9de7427788 的 mark* 范式）：useState 置位到下一次渲染前不生效，同一
  // 事件循环内连点两个动作按钮时，后一个 handler 的入口守卫读到的仍是旧
  // false，两份触发 POST 并发下发——入口守卫改读同步写入的 ref；置位与
  // 复位（含 finally）都经下方 mark* 同步写双份，避免在途态卡死。渲染口径
  // （loading/disabled）仍读 state。
  const markActionPending = (v: boolean) => {
    actionPendingRef.current = v;
    setActionPending(v);
  };
  const markFixRunPending = (v: boolean) => {
    fixRunPendingRef.current = v;
    setFixRunPending(v);
  };
  const markAckPending = (v: boolean) => {
    ackPendingRef.current = v;
    setAckPending(v);
  };
  // 409 二次确认等待独立门控（code-review item 416cd96bd32d）：确认弹窗可被
  // 用户无限期搁置，等待期间 actionPending 已释放（不连带禁用取消/自动修复
  // 按钮，语义口径见下方 ackPending 注释），以本 ref 同步拦住重入——否则
  // 确认等待中的再次点击会开出第二个确认框
  const confirmGateRef = useRef(false);
  // 忽略操作独立 pending 门控（code-review item 717b2251caaa）：行级忽略与
  // 批量「全部忽略」共用该门控——请求进行中禁用/呈 loading 入口按钮并防连点，
  // 避免 Promise.allSettled 期间对同一批 item_id 重复发请求、叠加多条 toast。
  const [ignorePending, setIgnorePending] = useState(false);
  // 在途态 ref 镜像（code-review item 2920db7991e0，同上方 mark* 范式）：
  // 入口守卫读同步写入的 ref，state 仅负责渲染（loading/disabled）
  const ignorePendingRef = useRef(false);
  const markIgnorePending = (v: boolean) => {
    ignorePendingRef.current = v;
    setIgnorePending(v);
  };
  // 请求序号守卫（code-review item 103bd502bd1e）：loadItems 会被 SSE 回调、
  // 30s 心跳、轮询结束兜底与 filter 变化并发触发，较慢的早期响应会覆盖较新数据。
  const loadSeqRef = useRef(0);
  // 「已有任何数据」标记：后台刷新不置 loading，避免表格反复闪烁。
  const loadedOnceRef = useRef(false);

  // ── 数据拉取（active 门控：未选中零请求） ────────────────────────
  // opts.background：后台刷新（30s 心跳/SSE state|run_meta 帧/轮询完成兜底）
  // 置真——失败静默不弹 toast（code-review item 6e920015ea87）：瞬态后端故障
  // 不再每 30s（及每个 SSE 帧）弹「加载失败」直到恢复；仅用户动作（进入页签/
  // 切换过滤/手动触发后的刷新）报错。
  const loadItems = useCallback(async (opts?: { background?: boolean }) => {
    if (!active || !project) return;
    const seq = ++loadSeqRef.current;
    const firstLoad = !loadedOnceRef.current;
    try {
      // 仅首屏置 loading（code-review item 103bd502bd1e）：后台刷新不置，避免
      // 表格在 SSE/心跳驱动下反复闪烁。
      if (firstLoad) setLoading(true);
      // 过滤+排序+分页 server-side（2026-09-24）：status/severity/sort/page
      // 下发，返回当页行 + 过滤后总数。
      // 排序方向映射拆出嵌套三元（code-review item 3e7626cec465）：先判排序
      // 字段是否生效，再单独求 asc/desc，与空态文案/review_kind 的整改范式对齐
      let sortOrderParam: 'asc' | 'desc' | undefined;
      if (sortField) {
        sortOrderParam = sortOrder === 'descend' ? 'desc' : 'asc';
      }
      const data = await getCodeReviewItems(project, {
        statuses: statusFilter ? [statusFilter] : undefined,
        severity: severityFilter,
        sortBy: sortField,
        sortOrder: sortOrderParam,
        page: itemsPage,
        pageSize: ITEMS_PAGE_SIZE,
      });
      if (seq !== loadSeqRef.current) return; // 过期响应丢弃（陈旧覆盖防护）
      setItems(data.items || []);
      setItemsTotal(typeof data.total === 'number' ? data.total : undefined);
      // 越界页收敛（仅 server-side total 可判定）：浏览中条目被核销/过滤致总
      // 页数缩水时收回末页，避免停在空页误读为无数据（setItemsPage 触发本
      // loader 重跑，seq 守卫防乱序）。
      if (typeof data.total === 'number') {
        const lastPage = Math.max(1, Math.ceil(data.total / ITEMS_PAGE_SIZE));
        if (itemsPage > lastPage) setItemsPage(lastPage);
      }
      loadedOnceRef.current = true;
    } catch (e) {
      if (seq !== loadSeqRef.current) return;
      if (!opts?.background) {
        message.error(intl.formatMessage({ id: 'projects.quality.loadFailed' }, { msg: e instanceof Error ? e.message : String(e) }));
      }
    } finally {
      if (firstLoad && seq === loadSeqRef.current) setLoading(false);
    }
  }, [active, project, statusFilter, severityFilter, itemsPage, sortField, sortOrder, message, intl]);

  // loadItems 的 ref 视图（code-review item 2723381276fb）：轮询 interval 这类
  // 长生命周期闭包经此读取最新 loader——statusFilter 变化会重建 loadItems，
  // interval 回调直呼创建时捕获的旧闭包会用旧过滤条件的结果覆盖正确过滤的列表。
  const loadItemsRef = useRef(loadItems);

  // 当前 project 身份哨（code-review item 542c6d30255e，比照 RegressionTab
  // f538e7f059ec 范式）：handleIgnoreAll 的 Promise.allSettled 批量请求与
  // handleGenerate onOk 的 generateFixSpec 往返最长可达数秒，abort/seq 哨只
  // 覆盖轮询与过期响应段、不覆盖请求往返，期间切换项目后成功提示仍以旧闭包
  // project 发出并弹在切换后项目的视图上，会被误读为新项目的操作结果——经
  // ref 读取最新身份，提示前复核，不一致即提前返回（数据写入目标本身正确，
  // 列表刷新走 loadItemsRef 最新闭包、选中清理由 project 切换 effect 承担，
  // 均无需随守卫处理）。
  const projectRef = useRef(project);
  useEffect(() => {
    projectRef.current = project;
  }, [project]);

  // 进度请求序号守卫（code-review item 665b617e8d6e）：与 loadItems 的
  // loadSeqRef 同款防护——loadProgress 会被数据加载 effect、SSE 帧、30s 心跳
  // 并发触发，切项目/切页签后旧项目的在飞响应晚到，无守卫时会把新项目
  // progress 覆盖回旧值（最多等 30s 心跳才自愈），且 running=true 时会在
  // SSE 清理之后重建闭包捕获旧 project 的 2s 轮询（占据 pollTimerRef 还会
  // 让新项目因「已有轮询」拿不到自己的轮询）。除每次调用自增外，SSE effect
  // 清理处也自增（卸载/active 翻转/project 切换），使切换前所有在飞响应
  // 一律过期——含切到非激活态（effect 早退不调用本函数）的窗口。
  const progressSeqRef = useRef(0);

  // 在飞去重引用计数（初版 code-review item 269005cbcda4 为布尔标志，仿
  // ArchitectureTab 7756f9675f6a 的 loadInFlightRef 惯例；code-review item
  // 59ceed862544 改为整数计数）：running 轮询的 2s interval 每 tick 原本
  // 无条件发起请求，统一请求超时 30s 下后端挂起时在飞请求最多堆积约 15 个
  // （progressSeqRef 只拦过期响应写状态，不拦请求堆积本身）。loadProgress
  // 入口与轮询 tick 各自 +1、各自 finally -1，tick 见计数 >0 则跳过本轮，
  // 等全部在飞请求落定后再发下一轮——布尔在两次 loadProgress 近乎同时触发
  // （数据加载 effect/SSE 帧/30s 心跳）时会被先完成者的 finally 提前复位，
  // 削弱去重效果。用 ref 而非 state：不参与渲染，卸载/切页签清理路径无需
  // 额外复位（在飞响应本就被 seq 守卫丢弃）。
  const progressInFlightCountRef = useRef(0);

  const loadProgress = useCallback(async () => {
    if (!active || !project) return;
    const seq = ++progressSeqRef.current;
    progressInFlightCountRef.current += 1;
    try {
      const p = await getCodeReviewProgress(project);
      if (seq !== progressSeqRef.current) return; // 过期响应丢弃（陈旧覆盖/旧轮询重建防护）
      setProgress(p);
      setProgressReadError(null);
      if (p.running) {
        // 运行中：轮询进度（2s），结束兜底刷新表格
        if (pollTimerRef.current !== null) return;
        pollTimerRef.current = window.setInterval(async () => {
          // 在飞去重（code-review item 269005cbcda4）：仍有在飞请求未落定则
          // 跳过本轮 tick，避免后端挂起时在飞请求随 2s interval 堆积
          if (progressInFlightCountRef.current > 0) return;
          progressInFlightCountRef.current += 1;
          // 过期守卫（code-review item bcdc14169759）：cleanup（卸载/切项目/
          // 切页签）自增 progressSeqRef 并清 interval，但已发出的在飞轮询响应
          // 仍会晚到——每轮请求前快照序号、响应到达后复核，过期即丢弃，防旧
          // 项目进度覆盖新项目，也防旧 tick 的 !running 分支误清新项目的轮询。
          // 快照声明在 try 之外（c936bdeb1a76）：失败响应晚到时 catch 同样复核
          // 序号决定是否止损——try 块内声明的常量 catch 不可见。
          const tickSeq = progressSeqRef.current;
          try {
            const p2 = await getCodeReviewProgress(project);
            if (tickSeq !== progressSeqRef.current) return; // 过期响应丢弃（含 cleanup 后晚到）
            setProgress(p2);
            setProgressReadError(null);
            if (!p2.running) {
              if (pollTimerRef.current !== null) {
                window.clearInterval(pollTimerRef.current);
                pollTimerRef.current = null;
              }
              // 运行结束：刷新问题表格（经 ref 取最新 loader，避免沿用创建
              // interval 时捕获的旧 statusFilter——见上方 loadItemsRef 注释；
              // 后台兜底刷新，失败静默）
              void loadItemsRef.current({ background: true });
            }
          } catch (e) {
            // 过期 tick（cleanup 后晚到的失败响应）不止损不提示，与成功分支
            // 同口径复核序号
            if (tickSeq !== progressSeqRef.current) return;
            // 轮询失败止损（对齐 ArchitectureTab 55aea63bbe02 / RegressionTab
            // e419d82ceb2b）：持久后端错误时不再每 2s 重复打失败请求——停 2s
            // 轮询；止损之外同步落地常驻错误条与手动重试入口（形制对齐
            // ArchitectureTab readErrorBanner），后端恢复后既有 30s 心跳的成功
            // 读取会自清错误条并重建轮询
            if (pollTimerRef.current !== null) {
              window.clearInterval(pollTimerRef.current);
              pollTimerRef.current = null;
            }
            const errMsg = e instanceof Error ? e.message : String(e);
            setProgressReadError(errMsg);
            message.error(intl.formatMessage({ id: 'projects.quality.loadFailed' }, { msg: errMsg }));
          } finally {
            progressInFlightCountRef.current -= 1;
          }
        }, PROGRESS_POLL_INTERVAL_MS);
      }
    } catch (e) {
      // 过期响应（cleanup 后晚到的失败）不止损不提示，与轮询 tick catch 同口径
      // 复核序号；置位常驻错误条（code-review item 948fbc0a4798）：首载/30s
      // 心跳/SSE 触发的读取失败此前被本分支整体吞掉，错误条只覆盖 running 轮询
      // tick 失败路径——此处补齐使错误条机制覆盖全部进度读取失败路径。不弹
      // toast：心跳/SSE 周期性触发本函数，弹窗噪音大，错误条 + 「重试读取」
      // 入口即恢复通道（成功读取经 setProgressReadError(null) 自清）。
      if (seq !== progressSeqRef.current) return;
      setProgressReadError(e instanceof Error ? e.message : String(e));
    } finally {
      // 成功/失败两条路径都递减在飞计数（269005cbcda4，对齐 ArchitectureTab；
      // 59ceed862544 起引用计数递减，先完成者不再提前放行并发中的另一请求）
      progressInFlightCountRef.current -= 1;
    }
  }, [active, project, message, intl]);

  // project 变化清态（code-review item 1189a998e8c1）：组件随 Tabs 常驻挂载、
  // project 变化不卸载，loadItems 又仅首载置 loading（loadedOnceRef 已为 true），
  // 新项目首帧响应返回前表格仍渲染上一项目条目，此窗口内勾选/忽略会拿旧项目
  // item_id 配新 project 发请求（后端找不到该条目报错）。project 变化即清空
  // 条目与选中并复位首载标记，分面回落加载态直至新项目数据到达（口径对齐
  // CodeFixProgressCard 1d0b747da6b2 先例）。progress 同点复位（code-review
  // item 1699f5c3678b）：否则新项目 progress 响应返回前「审查进行中」卡片
  // 仍渲染上一项目 running 态与 review_id，此时点取消会以新 project 携带旧
  // 项目的 review_id 调 cancelRun。itemsPage/itemsTotal 同点复位（code-review
  // item b3d0f1356d02）：否则项目 A 翻到高页码后切到条目较少的项目 B，loadItems
  // 仍以旧页码请求——新后端靠越界页收敛多发一次请求自愈（收敛前先渲染空页），
  // 旧后端（无 total）无收敛路径，antd 回退本地分页后停在空页。复位会经
  // loadItems 依赖多触发一次重拉（仅 page>1 时），loadSeqRef 守卫保证旧页
  // 响应按过期丢弃。声明序在下方数据加载 effect 之前：
  // project 变化时先清态再触发重查。
  useEffect(() => {
    setItems([]);
    setSelectedKeys([]);
    setProgress(null);
    setProgressReadError(null); // 进度读取错误条不跨项目滞留（口径同 ArchitectureTab）
    setItemsPage(1);
    setItemsTotal(undefined);
    loadedOnceRef.current = false;
  }, [project]);

  // 数据加载 effect（仅依赖 active/project/过滤条件）——与 SSE 订阅分离
  // （code-review item 797015d4ba47）：旧实现把 SSE/心跳与数据拉取放在同一
  // effect 且依赖 loadItems/loadProgress（二者又依赖 statusFilter），切换状态
  // 过滤时会重建 EventSource、重建心跳、清掉进度轮询，既造成连接抖动（/api/stream
  // 有连接数上限）也可能重置轮询状态机。
  useEffect(() => {
    if (!active || !project) return;
    void loadItems();
    void loadProgress();
  }, [active, project, loadItems, loadProgress]);

  // SSE 增量刷新订阅移交 useStreamEvents 共享单源（code-review item
  // 97a49df83a67）：连接管理（active/project 有效性经 enabled 门控、project
  // 切换经 resetKey 重建）、JSON 解析守卫（含字面量 "null" 报文丢弃）、迟到
  // 事件 live 哨（原 disposed 守卫）与卸载 close 由 hook 承担；onerror 维持
  // 原空缺——EventSource 原生自动重连，无降级动作
  const registerStreamEvent = useStreamEvents<{ type?: string; project?: string }>({
    // 与下方 effect 的 early-return 同口径（active 门控 + project 空串防御）
    enabled: active && !!project,
    resetKey: project,
  });

  // SSE 增量刷新订阅 + 心跳兜底（仅依赖 active/project，转义为 ref 读取最新
  // loader；loadItemsRef 声明在 loadProgress 之前供轮询回调共用）
  const loadProgressRef = useRef(loadProgress);
  useEffect(() => {
    loadItemsRef.current = loadItems;
    loadProgressRef.current = loadProgress;
  }, [loadItems, loadProgress]);

  useEffect(() => {
    if (!active || !project) return;
    // disposed 原兼两职：onmessage 迟到事件守卫（移交 hook 的 live 哨）与
    // 心跳回调守卫——后者保留（心跳句柄仍由本 effect 清理）
    let disposed = false;

    // 报文经 hook 的解析与非对象守卫后到达此处，本处只留 type/project 过滤。
    // 订阅**后端真实存在**的事件（code-review item 1354814ba4bf）：旧实现监听
    // `code_review_updated` / `code_review_run_done`，但 core/dashboard/watcher.py
    // 只会广播 refresh / state / detail / run_events / run_meta / admin_activities
    // ——这两个事件全仓不存在，该「随 SSE 增量刷新」链路实际永不触发，数据新鲜度
    // 完全依赖 2s 轮询与 30s 心跳（心跳窗口内审查结果不刷新）。改为：
    // - `state`（watcher 的状态增量）中匹配本 project 的帧 → 刷新；
    // - `run_meta`（状态转换，低频）→ 刷新；
    // - 全局 `refresh` 心跳不在此消费（由下方 30s 心跳兜底，避免每 2s 全量重拉）。
    registerStreamEvent((msg) => {
      if (
        (msg.type === 'state' || msg.type === 'run_meta') &&
        (!msg.project || msg.project === project)
      ) {
        void loadItemsRef.current({ background: true });
        void loadProgressRef.current();
      }
    });

    // 心跳兜底：每 30s 刷新进度（运行中轮询已覆盖，此处只兜非运行态下的
    // 表格刷新——事件流不可达时数据仍保持新鲜）
    const heartbeat = window.setInterval(() => {
      if (!disposed) {
        void loadItemsRef.current({ background: true });
        void loadProgressRef.current();
      }
    }, HEARTBEAT_REFRESH_INTERVAL_MS);

    return () => {
      disposed = true;
      window.clearInterval(heartbeat);
      // 清理即作废所有在飞进度响应（code-review item 665b617e8d6e）：与下方
      // pollTimerRef 清理同点（卸载/active 翻转/project 切换都走这里）——否则
      // 旧项目 running=true 的晚到响应会在本轮清理之后，经过期闭包重建捕获
      // 旧 project 的 2s 轮询。
      progressSeqRef.current += 1;
      // 同步作废所有在飞 loadItems 响应（code-review item 31c9cfb5cb4e）：与
      // progressSeqRef 同口径——卸载/active 翻转/project 切换都走本清理，使
      // 切换前旧项目已发出的在飞 loadItems 一律过期，防旧闭包晚到响应把旧
      // 项目台账写进新项目视图；新建 loadItems 会再次自增，不影响正常刷新。
      loadSeqRef.current += 1;
      if (pollTimerRef.current !== null) {
        window.clearInterval(pollTimerRef.current);
        pollTimerRef.current = null;
      }
      // 卸载/active 翻转/project 切换都会走本清理：连带置位自动修复轮询
      // 取消哨与审查触发受理等待取消哨（add-code-review-trigger-ack 3.2）
      fixRunPollAbortedRef.current = true;
      ackPollAbortedRef.current = true;
    };
  }, [active, project, registerStreamEvent]);

  // 未激活时清理轮询
  useEffect(() => {
    if (!active && pollTimerRef.current !== null) {
      window.clearInterval(pollTimerRef.current);
      pollTimerRef.current = null;
    }
    if (!active) fixRunPollAbortedRef.current = true;
    if (!active) ackPollAbortedRef.current = true;
  }, [active]);

  // ── 手动触发按钮（5.4 + add-code-review-trigger-ack 3.2-3.4） ────
  // 触发改两段等待（design D5）：POST 200 只代表信号已写、不构成启动确认，
  // 不再弹「已受理」假承诺 toast。置独立 ackPending 门控（不复用
  // actionPending——其语义是「HTTP 请求进行中」，连带禁用取消/自动修复按钮）
  // 后：第 1 段 1s 间隔轮询 run-result（上限 120s）等 daemon 判定结果，仅认
  // requested_at 回链本次的记录；读到 started 进第 2 段 2s 间隔轮询 progress
  // 等 running=true（上限 60s）交由既有进度卡片接管。dropped/failed/两段
  // 超时各自明确反馈；任一段结束（含超时/失败）复位 ackPending；卸载/切
  // 页签/切项目置位哨兵立即停止轮询且不弹提示。
  const handleTrigger = async (scope: 'full' | 'window') => {
    const label = scope === 'full'
      ? intl.formatMessage({ id: 'projects.quality.reviewKind.manualFull' })
      : intl.formatMessage({ id: 'projects.quality.reviewKind.manualWindow' });
    if (actionPendingRef.current || ackPendingRef.current || confirmGateRef.current)
      return; // pending 门控（code-review item 133cba8a5748 + 416cd96bd32d）
    markActionPending(true);
    ackPollAbortedRef.current = false; // 本轮请求开启新哨（上一轮取消状态作废）
    let wantedAt: string | undefined;
    try {
      let res: { ok: boolean; scope: string; requested_at: string };
      try {
        res = await triggerCodeReview(project, scope);
      } catch (e) {
        // 二次全仓叠加防护（evo-add-code-review-ratelimit-resume 4.1）：台账
        // open 超阈值时后端回 409 确认态，弹确认框二次放行（confirm=true
        // 重发；取消则维持拒绝，不派发）
        if (
          e instanceof ApiError &&
          e.code === 'code_review_open_backlog' &&
          scope === 'full'
        ) {
          // 确认等待可长达任意久（code-review item 416cd96bd32d）：先释放
          // actionPending——其语义是「HTTP 请求进行中」（见 ackPending 注释），
          // 弹窗搁置期间不得连带禁用取消/自动修复按钮；另以 confirmGateRef
          // 拦住重入（确认等待中的再次触发会开出第二个确认框），用户确认放行
          // 后再重新置位发起重发，重发失败仍走外层 catch/finally 复位
          markActionPending(false);
          confirmGateRef.current = true;
          let go: boolean;
          try {
            go = await new Promise<boolean>((resolve) => {
              modal.confirm({
                title: intl.formatMessage({ id: 'projects.quality.backlogTitle' }),
                content: e.message,
                okText: intl.formatMessage({ id: 'projects.quality.backlogOk' }),
                cancelText: intl.formatMessage({ id: 'projects.quality.cancel' }),
                onOk: () => resolve(true),
                onCancel: () => resolve(false),
              });
            });
          } finally {
            confirmGateRef.current = false;
          }
          if (!go) {
            message.info(intl.formatMessage({ id: 'projects.quality.triggerCancelled' }));
            return;
          }
          // 补发前核对项目身份（code-review item e069ca1ebfd4，对齐
          // 542c6d30255e 口径）：确认框可被无限期搁置（App 级 modal.confirm
          // 不随项目切换关闭），搁置期间切换项目后用户再确认，不得对旧项目
          // 补发全仓审查触发（写信号、消耗 daemon 轮次）
          if (projectRef.current !== project) {
            message.info(intl.formatMessage({ id: 'projects.quality.triggerAbandonedProject' }));
            return;
          }
          markActionPending(true);
          res = await triggerCodeReview(project, scope, true);
        } else {
          throw e;
        }
      }
      wantedAt = res.requested_at;
      // 经 ref 取最新 loader（code-review item 75c98014e626）：await 往返期间发生
      // 项目切换时，本闭包捕获的旧 loader 直呼会用旧项目刷新覆盖新视图——ref 视图
      // 随 loadItems/loadProgress 重建每轮同步为最新闭包（同 SSE/心跳刷新路径）。
      void loadProgressRef.current();
      void loadItemsRef.current({ background: false });
      // 防御守卫（与 handleTriggerFixRun 的同款守卫反馈口径一致）：POST 成功
      // 但回链时间戳缺失时 isTriggerResultForRequest 恒不匹配，受理等待必然
      // 空转到超时并误报「启动确认未收到」，此处如实反馈后解禁返回；下方外层
      // `if (!wantedAt) return` 只承接 catch 异常路径（已反馈，不重复提示）
      if (!wantedAt) {
        // 提示前核对项目身份：POST 往返期间切换项目后，不弹旧项目的回执缺失提示
        if (projectRef.current !== project) return;
        message.info(intl.formatMessage({ id: 'projects.quality.noTriggerEcho' }));
        return;
      }
    } catch (e) {
      if (projectRef.current !== project) return;
      const errMsg = e instanceof Error ? e.message : String(e);
      // 业务拒绝按稳定错误码分支（code-review item fbdb437a22a0）：旧实现对
      // 后端中文文案做子串匹配，措辞一改即静默落入通用错误分支；错误码由
      // 后端 _coded_error 下发、ApiError.code 承载（同 RegressionTab 先例）
      if (e instanceof ApiError && e.code === 'code_review_running') {
        message.warning(intl.formatMessage({ id: 'projects.quality.reviewRunningWarning' }));
      } else if (e instanceof ApiError && e.code === 'code_review_open_backlog') {
        // 409 确认放行后的重发仍被业务拒绝（code-review item 2194fc10dad6）：
        // 不再冒泡成「全库审查失败: <原文>」的裸错误串，按稳定错误码给出业务化
        // 提示（文案复用确认框标题措辞；此处只展示不重发，防循环）。重发撞
        // code_review_running 时由上方既有分支承接，无需重复
        message.warning(intl.formatMessage({ id: 'projects.quality.backlogBusy' }));
      } else if (e instanceof ApiError && e.code === 'code_review_ack_pending') {
        // 受理窗口守卫（add-code-review-trigger-ack 2.3）：上一触发已被
        // daemon 受理但 run 尚未开始，窗口内重复触发被显式拒绝
        message.warning(errMsg);
      } else {
        message.error(intl.formatMessage({ id: 'projects.quality.triggerFailed' }, { label, msg: errMsg }));
      }
    } finally {
      markActionPending(false);
    }
    if (!wantedAt) return; // 触发未受理（catch 分支已反馈），不进入受理等待态

    markAckPending(true);
    try {
      // 第 1 段：等结果（1s 间隔，上限 120s）
      const deadline = Date.now() + ACK_RESULT_POLL_BUDGET_MS;
      let result: CodeReviewRunResult | null = null;
      while (Date.now() < deadline) {
        if (ackPollAbortedRef.current) return; // 卸载/切走后停止轮询与提示
        await new Promise((resolve) => setTimeout(resolve, 1000));
        if (ackPollAbortedRef.current) return;
        // 剩余预算兜底（code-review item 25707d0b3e28）：1s 睡眠返回后可能已
        // 越过 deadline，剩余预算 ≤0 时负数会被原样传成请求超时（AbortSignal
        // 语义下立即中止，白费一轮），此处直接跳出走下方超时兜底分支
        const remainMs = Math.min(deadline - Date.now(), ACK_RESULT_POLL_BUDGET_MS);
        if (remainMs <= 0) break;
        try {
          // 单次请求超时收敛到剩余预算（code-review item 85cf36b04e26，同
          // RegressionTab 082b4f2fb7bc 口径）：deadline 只在循环入口判定，若
          // 请求仍用统一 30s 超时，后端挂起时单轮迭代可膨胀到 30s+，总等待
          // 远超 ACK_RESULT_POLL_BUDGET_MS 声明的上限
          const snap = await getCodeReviewRunResult(project, remainMs);
          // 仅认定是本次触发的结果（统一回链判读，见 isTriggerResultForRequest）
          if (isTriggerResultForRequest(snap, wantedAt)) {
            result = snap;
            break;
          }
        } catch {
          // 单轮读取失败不终止轮询（daemon 消费稍后补结果文件）
        }
      }
      if (ackPollAbortedRef.current) return;
      if (!result) {
        // 120s 未读到本次结果（含 daemon 旧码在飞、结果文件不产生），兜底
        // 提示并解禁，不挂死在等待态
        message.info(intl.formatMessage({ id: 'projects.quality.noStartAck' }, { label }));
        return;
      }
      if (result.status === 'dropped') {
        // 拒绝原因由 daemon 结果文件的 message 如实回显，不让用户对着无反应
        // 的按钮猜；message 与 reason 皆缺省时兜底固定文案（勿渲染 undefined）
        message.warning(
          result.message ||
            (result.reason
              ? intl.formatMessage({ id: 'projects.quality.triggerRejectedReason' }, { reason: result.reason })
              : intl.formatMessage({ id: 'projects.quality.triggerRejected' })),
        );
        return;
      }
      if (result.status === 'failed') {
        message.error(
          result.message ||
            (result.reason
              ? intl.formatMessage({ id: 'projects.quality.startFailedReason' }, { reason: result.reason })
              : intl.formatMessage({ id: 'projects.quality.startFailed' })),
        );
        return;
      }
      // status=started → 第 2 段：等启动（2s 间隔轮询 progress，上限 60s），
      // running=true 前不弹无信息量的中间提示
      const runDeadline = Date.now() + ACK_START_POLL_BUDGET_MS;
      let started = false;
      // 末轮 progress 快照（code-review item d1b1cf750cd7）：闭包里的 state
      // 不随 setProgress 更新，收尾判读须用局部变量兜住最后一轮读到的形状
      let lastProgress: CodeReviewProgress | null = null;
      while (Date.now() < runDeadline) {
        if (ackPollAbortedRef.current) return;
        await new Promise((resolve) => setTimeout(resolve, 2000));
        if (ackPollAbortedRef.current) return;
        // 剩余预算兜底（code-review item 25707d0b3e28，同上口径）：2s 睡眠
        // 返回后剩余预算 ≤0 时不再发起本轮请求，跳出走「启动较慢」兜底分支
        const remainMs = Math.min(runDeadline - Date.now(), ACK_START_POLL_BUDGET_MS);
        if (remainMs <= 0) break;
        try {
          // 单次请求超时收敛到剩余预算（85cf36b04e26，同上口径）
          const p = await getCodeReviewProgress(project, remainMs);
          // 过期守卫（code-review item bcdc14169759）：请求在飞期间发生卸载/
          // 切项目/切页签时，cleanup 置位的取消哨拦不住已发出的本轮响应——
          // 出消息前复核一次，防旧项目进度覆盖新项目（连带 Cancel 按钮拿到
          // 跨项目 review_id）。
          if (ackPollAbortedRef.current) return;
          setProgress(p);
          lastProgress = p;
          if (p.running) {
            started = true;
            break;
          }
        } catch {
          // 单轮读取失败继续（下轮重试）
        }
      }
      if (ackPollAbortedRef.current) return;
      if (started) {
        // running=true：既有「审查进行中」卡片与 2s 进度轮询自动接管
        // （loadProgress 见 running 起轮询，经 ref 取最新闭包，同 loadItemsRef）
        void loadProgressRef.current();
      } else if (
        lastProgress &&
        !lastProgress.running &&
        lastProgress.total > 0 &&
        lastProgress.done >= lastProgress.total
      ) {
        // 终态判读（code-review item d1b1cf750cd7）：run 在两次 2s 轮询之间
        // 已启动并收尾（秒级完成的 window 审查）时，每轮读到的都是
        // running=false，循环空转到上限——而覆盖集已达量（done<=total 恒
        // 成立，后端求交保证）说明审查已跑完；此时「审查进行中」卡片因
        // running=false 不再渲染，再弹「启动较慢」与可见事实矛盾。改弹完成
        // 确认。total>0 蕴含有 run（total 来自 manifest 清单长度），run 从未
        // 起跑（pending 窄口径下 running=true）与中途失败（done<total）均不
        // 命中本分支，仍走下方原文案。
        message.info(intl.formatMessage({ id: 'projects.quality.reviewDone' }, { total: lastProgress.total }));
      } else {
        // run 仍可能稍后开始（既有 30s 心跳兜底刷新进度），明确提示并解禁
        message.info(intl.formatMessage({ id: 'projects.quality.startSlow' }));
      }
    } finally {
      markAckPending(false);
    }
  };

  // ── 自动修复（add-code-fix-manual-trigger 4.1） ─────────────
  // 手动即临时授权：点击写文件信号，daemon 以 override_enabled=True 消费
  // （开关关闭也修这一批）。受理后 1s 间隔轮询判定结果（上限 20s），仅认
  // request_created 回链本次 requested_at 的结果；触发成功不额外操作——
  // CodeFixProgressCard 既有 2s 轮询自动接管进度展示。
  const handleTriggerFixRun = async () => {
    if (fixRunPendingRef.current || actionPendingRef.current) return; // pending 门控防连点
    markFixRunPending(true);
    fixRunPollAbortedRef.current = false; // 本轮请求开启新哨（上一轮取消状态作废）
    try {
      const res = await triggerCodeFixRun(project);
      setFixRunRestartTick((t) => t + 1); // 重启进度卡片轮询（见 fixRunRestartTick 注释）
      const wantedAt = res.requested_at;
      // 防御守卫（与 handleTrigger 的 `if (!wantedAt) return` 口径一致）：
      // 回链时间戳缺失时 isTriggerResultForRequest 恒不匹配，轮询必然空转到
      // 超时并误报「触发结果尚未就绪」，此处提前返回如实反馈
      if (!wantedAt) {
        if (projectRef.current !== project) return;
        message.info(intl.formatMessage({ id: 'projects.quality.noTriggerEcho' }));
        return;
      }
      const deadline = Date.now() + FIX_RUN_RESULT_POLL_BUDGET_MS;
      let result: CodeFixRunResult | null = null;
      while (Date.now() < deadline) {
        // 卸载/切走后停止轮询与提示（finally 复位 pending）
        if (fixRunPollAbortedRef.current) return;
        await new Promise((resolve) => setTimeout(resolve, 1000));
        if (fixRunPollAbortedRef.current) return;
        // 剩余预算兜底（code-review item 25707d0b3e28，同上口径）：1s 睡眠
        // 返回后剩余预算 ≤0 时不再发起本轮请求，跳出走「尚未就绪」兜底分支
        const remainMs = Math.min(deadline - Date.now(), FIX_RUN_RESULT_POLL_BUDGET_MS);
        if (remainMs <= 0) break;
        try {
          // 单次请求超时收敛到剩余预算（85cf36b04e26，同上口径）
          const snap = await getCodeFixRunResult(project, remainMs);
          if (isTriggerResultForRequest(snap, wantedAt)) {
            result = snap;
            break;
          }
        } catch {
          // 单轮读取失败不终止轮询（daemon 消费稍后补结果文件）
        }
      }
      if (fixRunPollAbortedRef.current) return;
      if (result) {
        if (result.triggered) {
          message.success(result.message || intl.formatMessage({ id: 'projects.quality.fixDispatched' }));
        } else {
          // 拒绝原因（无待修条目/已有修复在跑/回归契约缺失等）由 daemon
          // 结果文件的 message 如实回显，不让用户对着无反应的按钮猜；
          // message 与 reason 皆缺省时兜底为固定文案（勿渲染 undefined）
          message.warning(
            result.message ||
              (result.reason
                ? intl.formatMessage({ id: 'projects.quality.fixDispatchRejectedReason' }, { reason: result.reason })
                : intl.formatMessage({ id: 'projects.quality.fixDispatchRejected' })),
          );
        }
      } else {
        message.info(intl.formatMessage({ id: 'projects.quality.triggerResultPending' }));
      }
    } catch (e) {
      if (projectRef.current !== project) return;
      const errMsg = e instanceof Error ? e.message : String(e);
      // 业务拒绝按稳定错误码分支（code-review item fbdb437a22a0）：409「已有
      // 未消费的修复触发请求」由后端 _coded_error 下发 code，不再对展示文案
      // 做子串匹配（措辞一改即静默落入通用错误分支）
      if (e instanceof ApiError && e.code === 'fix_run_request_pending') {
        message.warning(errMsg);
      } else {
        message.error(intl.formatMessage({ id: 'projects.quality.autoFixFailed' }, { msg: errMsg }));
      }
    } finally {
      markFixRunPending(false);
    }
  };

  // ── 取消（5.5） ───────────────────────────────────────────────
  // 二次确认（add-run-cancel-wip-checkpoint 2.1）：取消会终止在飞审查 run，
  // 不确认直发易误触。复用同文件 modal.confirm 先例 + okButtonProps danger
  // 标识（同 SpecStatusModal / ProjectCards 形态）；确认后才调 cancelRun。
  // 错误处理沿用 ApiError.code 稳定错误码分支（cancel 409 冲突由后端
  // _coded_error 下发 code，不对展示文案做子串匹配）。
  // 弹窗重入门（code-review item cbb95e893825，比照 2639d933f356 的
  // generateModalOpenRef 范式）：progress?.running 期间连点「取消」每次都会
  // 新开一个确认框（onOk 内的 actionPendingRef 守卫只拦 HTTP 在飞段，拦不住
  // 确认框本身的重复弹出）。useRef 写读同帧原子：入口先占住门，弹窗最终
  // 关闭（确定/取消两条路径）再释放。
  const cancelModalOpenRef = useRef(false);
  const handleCancel = () => {
    // review_id 为空时给出可见反馈而非静默 return（code-review item 133cba8a5748：
    // 旧实现在按钮已渲染（progress.running 为真）却 review_id 缺失时什么都不做）。
    if (!progress?.review_id) {
      message.warning(intl.formatMessage({ id: 'projects.quality.progressNotReady' }));
      return;
    }
    if (actionPendingRef.current || cancelModalOpenRef.current) return;
    // 弹窗停留期间 progress 可能被 SSE/轮询刷新：onOk 用开框前捕获的
    // reviewId，不再读闭包里的 progress（同 handleGenerate 的 ref 复核思路，
    // 取消目标在确认时已锁定）。
    const reviewId = progress.review_id;
    cancelModalOpenRef.current = true;
    modal.confirm({
      title: intl.formatMessage({ id: 'projects.quality.cancelTitle' }),
      content: intl.formatMessage({ id: 'projects.quality.cancelContent' }),
      okText: intl.formatMessage({ id: 'projects.quality.cancelOk' }),
      cancelText: intl.formatMessage({ id: 'projects.quality.cancelNo' }),
      okButtonProps: { danger: true },
      onOk: async () => {
        markActionPending(true);
        try {
          await cancelRun(project, reviewId);
          // 提示前核对项目身份（code-review item 542c6d30255e，见 projectRef 注释）：
          // 确认框可被无限期搁置，cancelRun 往返期间切换项目后（组件不卸载），
          // 成功提示不得弹在切换后项目的视图上（同 handleGenerate/handleIgnoreAll 口径）
          if (projectRef.current !== project) return;
          message.success(intl.formatMessage({ id: 'projects.quality.cancelAccepted' }));
        } catch (e) {
          // 失败提示同款复核（542c6d30255e）：不弹在切换后项目的视图上
          if (projectRef.current !== project) return;
          const errMsg = e instanceof Error ? e.message : String(e);
          if (e instanceof ApiError && e.code === 'cancel_run_request_pending') {
            message.warning(errMsg);
          } else {
            message.error(intl.formatMessage({ id: 'projects.quality.cancelFailed' }, { msg: errMsg }));
          }
        } finally {
          markActionPending(false);
        }
      },
      // 弹窗最终关闭（确认/不取消两条路径）后释放重入门（见上方注释）
      afterClose: () => {
        cancelModalOpenRef.current = false;
      },
    });
  };

  // ── 生成修复 SPEC（5.6；2026-09-20 用户要求加确认框 + 执行时间） ──────
  //
  // 二次确认弹窗（Modal.confirm）里带执行时间三档选择，复用设置页「同意立项」
  // 的 ScheduleFields——两处的时刻语义（立即=null / 定时=UTC ISO / 手工激活
  // = 哨兵）必须同源。预填值取 self_evolution.spec_run_at（与设置页同一配置
  // 键），经 nextRunAtISO 换算成下一次到期时刻。
  const configStartAfter = async (): Promise<string | null> => {
    try {
      const cfg = await getConfig(project);
      return nextRunAtISO(cfg.self_evolution?.spec_run_at);
    } catch {
      // 配置读取失败不阻塞生成：按「立即执行」预填（用户仍可在弹窗里改）
      return null;
    }
  };

  // 弹窗重入门（code-review item 2639d933f356）：generating 在 onOk 内才置位，
  // 两次快速点击都能通过检查、各自 await configStartAfter 后各开一个确认框
  // （及两次 getConfig）。useRef 写读同帧原子：await 前先占住门，弹窗最终
  // 关闭再释放（afterClose 对 ok/cancel 两条路径都触发；onOk 校验失败保持
  // 弹窗打开期间门不释放，与「弹窗开着」一致）。
  const generateModalOpenRef = useRef(false);

  // items/selectedKeys 的 ref 镜像（code-review item 26608e9a5426）：modal.confirm
  // 的 onOk 闭包捕获的是渲染期旧 state，弹窗停留期间 SSE state/run_meta 帧、
  // 30s 心跳与幽灵选中清理仍在刷新台账与选中——onOk 须经 ref 读最新值复核
  // open 过滤，不把停留期间已流转为 in_spec/resolved/ignored 的 item_id 提交
  // 给 generateFixSpec。写 ref 落 effect（与 loadItemsRef 同款纪律）。
  const itemsRef = useRef(items);
  const selectedKeysRef = useRef(selectedKeys);
  useEffect(() => {
    itemsRef.current = items;
    selectedKeysRef.current = selectedKeys;
  }, [items, selectedKeys]);

  // 勾选中 status==='open' 的条目数（code-review item 7530070b52fe +
  // b6fe254b5962）：「生成修复 SPEC」「全部忽略」按钮标签计数与弹窗内 count
  // （剔除非 open 后的 openKeys.length）、工具栏「已选 N 条」统一用本口径——
  // 原始勾选数混有 in_spec/resolved/ignored 条目时与实际处理数互相矛盾。
  const openSelectedCount = items.filter(
    (it) => selectedKeys.includes(it.item_id) && it.status === 'open',
  ).length;

  // 本页 resolved 来源分列统计（evo-code-review-snapshot-writeoff-integrity
  // R4「已修复统计按来源分列」）：server-side 分页下只能对当页行计数（口径
  // 与上方「本页已选 N 条」一致，标注「本页」防误读为全量）；resolution
  // 缺失的存量历史条目计入快照关闭（按快照关闭口径解读，后端不回填）。
  const resolvedSplit = items.reduce(
    (acc, it) => {
      if (it.status === 'resolved') {
        if (it.resolution === 'code-fix-auto') acc.fixed += 1;
        else acc.snapshot += 1;
      }
      return acc;
    },
    { fixed: 0, snapshot: 0 },
  );

  // 打开弹窗前把配置里的默认执行时刻算好（异步；算完再弹，避免弹窗内
  // 初始值闪一下从「立即」跳到「定时」）
  const handleGenerate = async () => {
    if (selectedKeys.length === 0 || generating || generateModalOpenRef.current) return;
    // 与 handleIgnoreAll 同一过滤口径（code-review item 1b5c5415dd5e）：幽灵
    // 选中清理只保证条目可见、不保证 status==='open'，非 open（in_spec/
    // resolved/ignored）条目不能进入修复 SPEC 流程，提交前先剔除。
    const openKeys = items
      .filter((it) => selectedKeys.includes(it.item_id) && it.status === 'open')
      .map((it) => String(it.item_id));
    if (openKeys.length === 0) {
      // 与 handleIgnoreAll 同款反馈（code-review item 7530070b52fe）：按钮
      // disabled 只看勾选数、勾选全是非 open 条目时仍可点，静默 return 会让
      // 用户对着无反应的按钮猜
      message.warning(intl.formatMessage({ id: 'projects.quality.noOpenForFix' }));
      return;
    }
    generateModalOpenRef.current = true;
    let initial: string | null;
    try {
      initial = await configStartAfter();
    } catch {
      // configStartAfter 内部已吞错，此处纯防御：取值失败释放重入门
      generateModalOpenRef.current = false;
      return;
    }
    const count = openKeys.length;
    const holder: AcceptSchedule = { startAfter: initial };
    modal.confirm({
      title: intl.formatMessage({ id: 'projects.quality.generateFixSpec' }),
      width: 640,
      content: (
        <>
          <div style={{ marginBottom: 12 }}>
            {intl.formatMessage({ id: 'projects.quality.generateContent' }, { count })}
          </div>
          <ScheduleFields holder={holder} initial={initial} hint={intl.formatMessage({ id: 'projects.quality.scheduleHint' })} />
        </>
      ),
      okText: intl.formatMessage({ id: 'projects.quality.generateOk' }),
      cancelText: intl.formatMessage({ id: 'projects.quality.cancel' }),
      onOk: async () => {
        // 哨兵 manual 不参与时刻校验（add-spec-manual-activation D11）；
        // 仅 ISO 定时需晚于当前时刻（与设置页「同意立项」同一判据）
        if (!isStartAfterValid(holder.startAfter)) {
          message.error(intl.formatMessage({ id: 'projects.quality.startTimeInvalid' }));
          return Promise.reject(new Error('invalid start time'));
        }
        // 提交前按最新 items/selectedKeys 复核 open 过滤（code-review item
        // 26608e9a5426）：弹窗停留期间条目可能已被自动修复/其他会话流转为
        // 非 open，打开前的快照 openKeys 不再可信——剔除非 open 条目后再
        // 提交；复核为 0 则提示且不提交（reject 保持弹窗打开，与上方时刻
        // 校验失败同口径）。
        const latestOpenKeys = itemsRef.current
          .filter((it) => selectedKeysRef.current.includes(it.item_id) && it.status === 'open')
          .map((it) => String(it.item_id));
        if (latestOpenKeys.length === 0) {
          if (projectRef.current !== project) return;
          message.warning(intl.formatMessage({ id: 'projects.quality.noOpenLeftForFix' }));
          return Promise.reject(new Error('no open items left'));
        }
        setGenerating(true);
        try {
          const result = await generateFixSpec(project, latestOpenKeys, holder.startAfter);
          // 提示前核对项目身份（code-review item 542c6d30255e，见 projectRef
          // 注释）：往返期间切换项目后，「已生成修复 SPEC」提示不得弹在切换
          // 后项目的视图上
          if (projectRef.current !== project) return;
          if (result.ok) {
            // 文案带复核后的实际提交条数（code-review item dc04881f9aa7）：弹窗
            // 停留期间台账可刷新，实际提交数可能少于打开时承诺的 count
            message.success(
              intl.formatMessage(
                { id: 'projects.quality.generated' },
                { count: latestOpenKeys.length, name: result.spec_name, suffix: describeStartAfter(holder.startAfter) },
              ),
            );
            setSelectedKeys([]);
            // 经 ref 取最新 loader（code-review item 31c9cfb5cb4e，同 75c98014e626）：
            // await generateFixSpec 往返期间发生项目切换时，直呼本闭包捕获的旧
            // loader 会拿旧 project 重新请求并把旧项目条目写进新项目视图——此时
            // seq 取到的仍是最新值，loadItems 的 seq 过期守卫拦不住。
            void loadItemsRef.current();
          } else {
            if (projectRef.current !== project) return;
            message.error(result.error || intl.formatMessage({ id: 'projects.quality.generateFailedRaw' }));
            // 失败时保留弹窗（用户看清文案再决定重试/改时刻）
            return Promise.reject(new Error(result.error || 'generate failed'));
          }
        } catch (e) {
          if (projectRef.current !== project) return;
          message.error(intl.formatMessage({ id: 'projects.quality.generateFailed' }, { msg: e instanceof Error ? e.message : String(e) }));
          return Promise.reject(e instanceof Error ? e : new Error(String(e)));
        } finally {
          setGenerating(false);
        }
      },
      // 弹窗最终关闭（确定/取消两条路径）后释放重入门（见上方注释）
      afterClose: () => {
        generateModalOpenRef.current = false;
      },
    });
  };

  // ── 批量「全部忽略」（2026-09-20 用户要求）：把勾选条目全部置 ignored ──
  // 选中可能混入非 open 条目（in_spec/resolved），逐条忽略会让后端的
  // 「仅 open/ignored 可人工置入」约束报错；这里只对 open 条目发请求。
  // 用 Promise.allSettled 并发跑完整批，不因单条失败中断其余；结束后统一
  // 提示成功/失败计数并刷新列表（不做逐条 toast，避免刷屏）。
  const handleIgnoreAll = async () => {
    if (ignorePendingRef.current) return; // pending 门控防连点（code-review item 717b2251caaa，经 ref 镜像读）
    const targets = items.filter((it) => selectedKeys.includes(it.item_id) && it.status === 'open');
    if (targets.length === 0) {
      message.warning(intl.formatMessage({ id: 'projects.quality.noOpenForIgnore' }));
      return;
    }
    markIgnorePending(true);
    try {
      const results = await Promise.allSettled(
        targets.map((it) => setCodeReviewItemStatus(project, it.item_id, 'ignored')),
      );
      // 提示前核对项目身份（code-review item 542c6d30255e，见 projectRef 注释）：
      // 批量往返期间切换项目后，成功/失败计数提示不得弹在切换后项目的视图上
      if (projectRef.current !== project) return;
      const failed = results.filter((r) => r.status === 'rejected').length;
      const ok = targets.length - failed;
      if (failed === 0) {
        message.success(intl.formatMessage({ id: 'projects.quality.ignoredAll' }, { ok }));
      } else {
        message.warning(intl.formatMessage({ id: 'projects.quality.ignoredPartial' }, { ok, failed }));
      }
      setSelectedKeys([]);
      // 经 ref 取最新 loader（code-review item 31c9cfb5cb4e，同 75c98014e626）：
      // Promise.allSettled 期间发生项目切换时，直呼本闭包捕获的旧 loader 会拿
      // 旧 project 重新请求并把旧项目条目写进新项目视图——此时 seq 取到的仍
      // 是最新值，loadItems 的 seq 过期守卫拦不住。
      void loadItemsRef.current();
    } finally {
      markIgnorePending(false);
    }
  };

  // 渲染行即 items（当页行）：status/severity 过滤已下沉 server-side
  // （2026-09-24 分页配套，台账上千行不再全量拉取），本地不再二次过滤；
  // 幽灵选中清理随之与当页行求交（翻页/过滤收窄即清掉不可见旧选中，
  // 语义与原先一致）。

  // 选中项与**实际渲染行**求交（code-review item 01f6207c6b11 + a4922e615ddf）：
  // 后端流转为 resolved/in_spec、或过滤/翻页后，旧选中 key 会残留为「幽灵选中」，
  // 使「已选 N 条」计数错误、并把不可见 item_id 提交给后端。
  useEffect(() => {
    setSelectedKeys((prev) => {
      const visible = new Set(items.map((it) => String(it.item_id)));
      const next = prev.filter((k) => visible.has(String(k)));
      return next.length === prev.length ? prev : next;
    });
  }, [items]);

  const columns: ColumnsType<CodeReviewItem> = isMobile
    ? [
        // <768 窄屏：单列堆叠卡（勾选列由 rowSelection 自动保留，批量
        // 「生成修复 SPEC / 全部忽略」不受影响）；列头排序（server-side
        // 交互）在移动端不下发，过滤仍走工具栏两个下拉。
        {
          title: intl.formatMessage({ id: 'projects.quality.col.problem' }),
          key: 'problem',
          render: (_: unknown, rec: CodeReviewItem) => <ProblemCellMobile rec={rec} />,
        },
      ]
    : [
        {
          title: intl.formatMessage({ id: 'projects.quality.col.severity' }),
          dataIndex: 'severity',
          key: 'severity',
          width: 90,
          // critical > major > minor > info（code-review item 2cde5d51a359）。
          // 排序 server-side（2026-09-24 台账分页配套）：sorter: true 只保留列头
          // 排序交互（antd 不再本地重排 dataSource），字段/方向经受控 sortOrder
          // + Table onChange 写入 state 后由 loadItems 下发后端——客户端 sorter
          // 在分页形态下只重排当页 10 行，排序语义失真。
          sorter: true,
          sortOrder: sortField === 'severity' ? sortOrder : undefined,
          render: (sev: string) => <Tag color={lookupOwn(SEVERITY_COLOR, sev, 'default')}>{sev}</Tag>,
        },
        {
          title: intl.formatMessage({ id: 'projects.quality.col.problem' }),
          key: 'problem',
          render: (_: unknown, rec: CodeReviewItem) => <ProblemCell rec={rec} />,
        },
        {
          title: intl.formatMessage({ id: 'projects.quality.col.status' }),
          dataIndex: 'status',
          key: 'status',
          width: 100,
          // 排序 server-side（open → in_spec → resolved → ignored 次序即后端
          // STATUS_ORDER 白名单），受控方式同上方严重度列
          sorter: true,
          sortOrder: sortField === 'status' ? sortOrder : undefined,
          render: (status: string, rec: CodeReviewItem) => {
            const badge = status === 'resolved' ? resolutionBadgeOf(rec) : null;
            return (
              <Space size={4} wrap>
                <Tag color={lookupOwn(STATUS_COLOR, status, 'default')}>
                  {lookupOwn(STATUS_TEXT, status, status)}
                </Tag>
                {/* resolved 核销来源徽标（R4）：code-fix-auto=已修复 /
                    snapshot_closed=快照关闭 / 缺失按快照关闭口径解读 */}
                {badge && (
                  <Tag color={badge.color} style={{ marginInlineEnd: 0 }}>
                    {intl.formatMessage({ id: badge.text })}
                  </Tag>
                )}
              </Space>
            );
          },
        },
        // 操作列已按用户 2026-09-24 要求整体移除（逐条「忽略/清除归属」入口随列
        // 下线；批量「全部忽略」入口保留在工具栏），对应 renderOps/handleIgnore/
        // handleClearAttribution 一并删除。
      ];

  // 旧 progressPercent 已删：进度条换 ProgressBarTile 后由 done/total 直驱
  // （2026-09-24 用户要求：与「自动修复代码问题」卡片同控件同观感），无百分
  // 比散置消费点。

  return (
    <Card
      variant="borderless"
      // 桌面卡体 8px 档（2026-11-11 先例：本卡此前吃 antd 缺省 24px，与
      // 「功能开发」8px 档并排切换观感差异明显；2026-11-12 起口径收敛到
      // facetCardStyles 单源并推广到测试回归/架构蓝图/项目知识三分面）。
      // 移动端保持缺省 24px 不动——facetWrap 的 -20px 抵消口径按 24px 卡体
      // 调校（抵后 4 + 容器 12 = 每侧 16px），改 8 会把两侧压穿到负值。
      styles={facetCardStyles(isMobile)}
    >
      {/* 工具栏：左对齐（严重度/状态下拉框 + 已选计数），右对齐（三个动作按钮同排） */}
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          flexWrap: 'wrap',
          gap: 8,
          marginBottom: 8,
        }}
      >
        <Space wrap>
          <Select
            placeholder={intl.formatMessage({ id: 'projects.quality.filter.severity' })}
            allowClear
            style={{ width: 110 }}
            value={severityFilter}
            onChange={(v) => {
              setSeverityFilter(v);
              setItemsPage(1); // 过滤条件变化回第 1 页（server-side 过滤配套）
            }}
            // 只保留契约四档（用户 2026-09-26 要求）：漂移值 high/medium/low
            // 已在写侧+读侧归一（见 SEVERITY_COLOR 注释），不再作为过滤选项
            // [fenix-ignore:679043c64a68] high/medium/low 选项残留已在 fde342a2 修复，当前仅契约四档
            options={[
              { value: 'critical', label: 'critical' },
              { value: 'major', label: 'major' },
              { value: 'minor', label: 'minor' },
              { value: 'info', label: 'info' },
            ]}
          />
          <Select
            placeholder={intl.formatMessage({ id: 'projects.quality.filter.status' })}
            allowClear
            style={{ width: 190 }}
            value={statusFilter}
            onChange={(v) => {
              setStatusFilter(v);
              setItemsPage(1); // 过滤条件变化回第 1 页（server-side 过滤配套）
            }}
            // 状态中文解释（用户 2026-09-23 要求）：仅下拉选项文案，表格
            // Tag 仍走 STATUS_TEXT 英文短标签
            options={STATUS_FILTER_OPTIONS.map((o) => ({ ...o, label: intl.formatMessage({ id: o.label }) }))}
          />
          {/* server-side 分页下幽灵选中清理与当页行求交（见下方 effect），批量
              操作作用域即当前页——计数口径与按钮 title 同步标注「本页」，
              与实际作用范围一致（code-review item ae38a1a29bd8） */}
          <Typography.Text type="secondary" style={{ fontSize: 12 }}>
            {intl.formatMessage({ id: 'projects.quality.selectedOnPage' }, { n: openSelectedCount })}
          </Typography.Text>
        </Space>
        <Space wrap>
          {/* 三个触发按钮均为 primary（蓝底白字，用户 2026-09-22 要求，
              覆盖此前 2026-09-20 的「默认样式一致」约定）；
              「生成修复 SPEC」保持 primary（主操作按钮）；
              「全部忽略」为 primary + danger（红底白字，用户 2026-09-20 要求） */}
          {/* 两个审查触发按钮在受理等待态（ackPending）也禁用并呈 loading
              （add-code-review-trigger-ack 3.2）：等待期（最长 120s+60s）内
              重复点击被挡住，且触发后立即可见「正在等待启动」的反馈——
              ackPending 只作用于这两个按钮，取消/自动修复按钮不受影响 */}
          <Button
            type="primary"
            disabled={progress?.running || actionPending || ackPending}
            loading={actionPending || ackPending}
            onClick={() => void handleTrigger('full')}
          >
            {intl.formatMessage({ id: 'projects.quality.triggerFull' })}
          </Button>
          <Button
            type="primary"
            disabled={progress?.running || actionPending || ackPending}
            loading={actionPending || ackPending}
            onClick={() => void handleTrigger('window')}
          >
            {intl.formatMessage({ id: 'projects.quality.triggerWindow' })}
          </Button>
          {/* 「自动修复」（add-code-fix-manual-trigger）：手动触发即临时授权
              （开关关闭也修这一批），蓝底白字与相邻触发按钮一致；触发流程
              （含结果轮询）进行中呈 loading 态并防连点。修复链在飞（fixRunning，
              CodeFixProgressCard 上抛）时同样禁用——与审查按钮在审查进行中
              禁用的语义对齐（2026-09-24 用户要求） */}
          <Button
            type="primary"
            disabled={actionPending || fixRunning}
            loading={fixRunPending}
            onClick={() => void handleTriggerFixRun()}
          >
            {intl.formatMessage({ id: 'projects.quality.autoFix' })}
          </Button>
          <Button
            type="primary"
            title={intl.formatMessage({ id: 'projects.quality.pageScopeHint' })}
            disabled={selectedKeys.length === 0}
            loading={generating}
            onClick={() => void handleGenerate()}
          >
            {/* 计数括注并入 intl 占位变体（code-review item 9a45a13ee1b3）：
                括号标点随 locale（zh 全角/en 半角），en 语区不再残留 CJK 标点 */}
            {intl.formatMessage(
              openSelectedCount > 0 ? { id: 'projects.quality.generateFixSpecCount' } : { id: 'projects.quality.generateFixSpec' },
              { count: openSelectedCount },
            )}
          </Button>
          {/* 「全部忽略」：红底白字（type="primary" danger，用户 2026-09-20 要求），
              未勾选任何条目时禁用（selectedKeys 为空即无目标）；批量请求进行中
              呈 loading 态防连点（code-review item 717b2251caaa） */}
          <Button
            type="primary"
            danger
            title={intl.formatMessage({ id: 'projects.quality.pageScopeHint' })}
            disabled={selectedKeys.length === 0}
            loading={ignorePending}
            onClick={() => void handleIgnoreAll()}
          >
            {/* 计数括注并入 intl 占位变体（code-review item 9a45a13ee1b3）：
                括号标点随 locale（zh 全角/en 半角），en 语区不再残留 CJK 标点 */}
            {intl.formatMessage(
              openSelectedCount > 0 ? { id: 'projects.quality.ignoreAllCount' } : { id: 'projects.quality.ignoreAll' },
              { count: openSelectedCount },
            )}
          </Button>
        </Space>
      </div>

      {/* 本页 resolved 来源分列统计（R4）：当页无 resolved 行时不渲染。
          「已修复」仅指合回修复核销（code-fix-auto），快照核销单列为「快照
          关闭」——假清零不再混入修复成果统计。 */}
      {resolvedSplit.fixed + resolvedSplit.snapshot > 0 ? (
        <Typography.Text type="secondary" style={{ fontSize: 12, display: 'block', marginBottom: 8 }}>
          {intl.formatMessage(
            { id: 'projects.quality.resolvedSplit' },
            { total: resolvedSplit.fixed + resolvedSplit.snapshot, fixed: resolvedSplit.fixed, snapshot: resolvedSplit.snapshot },
          )}
        </Typography.Text>
      ) : null}

      {/* 上轮入账统计（narrow-review-fix-loop）：最近一轮审查落账的入账 /
          相似合并 / 准入丢弃计数（read_progress.ingest_stats 透出）。有数据
          才渲染；准入丢弃持续偏高即审查器上报口径漂移的信号。 */}
      {progress?.ingest_stats ? (
        <Typography.Text type="secondary" style={{ fontSize: 12, display: 'block', marginBottom: 8 }}>
          {intl.formatMessage(
            { id: 'projects.quality.ingestStats' },
            {
              inserted: progress.ingest_stats.inserted,
              merged: progress.ingest_stats.merged_similar,
              skipped: progress.ingest_stats.skipped_admission,
              policy: progress.ingest_stats.policy,
            },
          )}
        </Typography.Text>
      ) : null}

      {/* 审查进度读取失败错误条（code-review item c936bdeb1a76）：轮询止损后
          的常驻提示与手动重试入口——running 旧帧仍按「审查进行中」渲染但进度
          已停更，提示条是 toast 之外唯一的失败痕迹与恢复指引。仅标注「进度读取
          失败」，不改写 progress 语义（与 run 真实失败不混淆）；「重试读取」只
          重新拉进度，不触发新的审查。形制对齐 ArchitectureTab readErrorBanner。 */}
      {progressReadError ? (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 12 }}
          message={intl.formatMessage({ id: 'projects.quality.readFailedTitle' })}
          description={intl.formatMessage({ id: 'projects.quality.readFailedDesc' }, { err: progressReadError })}
          action={
            <Button size="small" onClick={() => void loadProgress()}>
              {intl.formatMessage({ id: 'projects.quality.retryRead' })}
            </Button>
          }
        />
      ) : null}

      {progress?.running ? (
        <Card size="small" style={{ marginBottom: 12, background: token.colorFillQuaternary }}>
          <Space direction="vertical" style={{ width: '100%' }} size={4}>
            <Space style={{ justifyContent: 'space-between', width: '100%' }}>
              <Typography.Text strong>
                {intl.formatMessage(
                  { id: 'projects.quality.reviewRunning' },
                  { kind: (() => { const k = lookupOwn(REVIEW_KIND_TEXT, progress.review_kind || '', ''); return k ? intl.formatMessage({ id: k }) : progress.review_kind || 'code-review'; })() },
                )}
              </Typography.Text>
              <Button size="small" loading={actionPending} onClick={() => void handleCancel()}>
                {intl.formatMessage({ id: 'projects.quality.cancel' })}
              </Button>
            </Space>
            {/* 与「自动修复代码问题」卡片同控件（ProgressBarTile，2026-09-24
                用户要求观感一致）：大百分比 + 已完成 x/y + 渐变条 */}
            <ProgressBarTile done={progress.done} total={progress.total} status="active" />
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              {intl.formatMessage({ id: 'projects.quality.progressFiles' }, { total: progress.total })}
              {progress.current ? intl.formatMessage({ id: 'projects.quality.progressCurrent' }, { current: progress.current }) : ''}
            </Typography.Text>
          </Space>
        </Card>
      ) : null}

      {/* 自动修复进度卡片（add-code-review-auto-fix，task 9.4）：与「审查进行中」
          卡片并存（两条进度各自独立读取/轮询，不共用响应字段）。active 门控沿用
          本分面约定（未选中零请求）；进入终态/收尾时回调刷新条目表格（核销/状态
          变化落台账后用户立即可见）。 */}
      <CodeFixProgressCard
        project={project}
        active={active}
        restartKey={fixRunRestartTick}
        onSettled={() => void loadItemsRef.current({ background: true })}
        onRunningChange={handleFixRunningChange}
      />

      <Table<CodeReviewItem>
        rowKey="item_id"
        loading={loading}
        dataSource={items}
        columns={columns}
        size="small"
        // tableLayout=fixed（2026-09-26 用户要求）：ignored 等过滤下存在 120 字符
        // 英文标题、70 字符无空格文件路径、900+ 字符描述，默认 auto 布局按内容
        // min-content 撑开列宽，单元格内的省略样式永不触发、表格被撑出容器。
        // 定宽后「问题」列吃剩余宽度，行内既有的 nowrap/ellipsis/line-clamp
        // 截断真正生效（形制对齐 RegressionTab / 项目列表，2026-09-25 移动端
        // 越界定调「改布局不改宽度」的同一机制）。
        tableLayout="fixed"
        rowSelection={{
          selectedRowKeys: selectedKeys,
          onChange: (keys) => setSelectedKeys(keys),
        }}
        pagination={{
          // server-side 分页（2026-09-24）：current/total 受控，翻页触发
          // loadItems 重取当页（itemsPage 在 loader deps 中）
          current: itemsPage,
          pageSize: ITEMS_PAGE_SIZE,
          total: itemsTotal,
          showSizeChanger: false,
          hideOnSinglePage: true,
          onChange: (p) => setItemsPage(p),
        }}
        onChange={(_pg, _filters, sorter, extra) => {
          // 排序变化（server-side 配套）：字段/方向写入受控态并回第 1 页，
          // loadItems 依赖 sortField/sortOrder 重建后重查。翻页/过滤走
          // action==='paginate'/'filter'——翻页仍由 pagination.onChange 接管，
          // 此处直接放行；第三击取消排序（order 为空）即回后端默认排序。
          if (extra.action !== 'sort') return;
          const s = Array.isArray(sorter) ? sorter[0] : sorter;
          if (
            s &&
            (s.columnKey === 'severity' || s.columnKey === 'status') &&
            (s.order === 'ascend' || s.order === 'descend')
          ) {
            setSortField(s.columnKey);
            setSortOrder(s.order);
          } else {
            setSortField(undefined);
            setSortOrder(undefined);
          }
          setItemsPage(1); // 排序条件变化回第 1 页（与过滤变化同约定）
        }}
        // 空态文案随状态过滤动态生成（code-review item 0ca9da12f1df）：
        // 非 open 过滤（in_spec/resolved/ignored）为空时按所选状态的展示文案
        // 生成，避免误显「暂无未处理问题」让用户以为过滤未生效；
        // open（默认值）与无过滤（allowClear 清空）保持原空态文案
        locale={{
          emptyText:
            !statusFilter || statusFilter === 'open'
              ? intl.formatMessage({ id: 'projects.quality.emptyOpen' })
              : intl.formatMessage(
                { id: 'projects.quality.emptyFiltered' },
                { label: (() => { const o = STATUS_FILTER_OPTIONS.find((opt) => opt.value === statusFilter)?.label; return o ? intl.formatMessage({ id: o }) : statusFilter; })() },
              ),
        }}
      />
    </Card>
  );
}