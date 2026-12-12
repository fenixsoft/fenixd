// RegressionTab.tsx — 项目页「测试回归」分面（add-test-regression-tab 5.2/5.6）
//
// 文案经 useIntl（i18n 修复轮 batch-P：本文件静态中文文案迁 i18n 目录）。
// 模块级映射/导出常量/纯渲染单元存 intl id，渲染期经 getIntl() 解析
// （无 hooks 的导出渲染单元先例：statusTagRow/overviewActions）。
//
// 承载全量回归结果视图（add-project-detail-tabs 预留的 `regression` key）：
// - active 门控：仅在选中本分面时拉取 `GET /api/regression/result`，未选中零
//   请求（对齐 QualityTab 的按需加载语义）。
// - 三态渲染（spec test-regression-view Requirement 1）：
//   1) 全绿（passed）：概览卡片（cmd 测试路径 / 用例总数 / 通过数 / 执行时间 /
//      总耗时）+ 若 long_tests 非空仍展示长耗时用例表；
//   2) 存在失败/错误/超时/长耗时：概览之下渲染结果表格（用例名 / 文件:行 /
//      耗时 / 分类：失败、错误、超时、长耗时）；
//   3) 未执行/不可解析（never_run / parse_error）：引导态（尚未执行过全量
//      回归 / 结果不可解析 + 原因），MUST NOT 报错或显示空表。
// - 「立即执行全量回归」按钮：POST /api/regression/run（手动触发不受周期开关
//   约束；周期开关配置归设置页「质量」页签，本分面只读展示 + 手动触发）。
// - 「自动修复回归问题」按钮（add-regression-auto-fix）：可用性由快照机械判定
//   （有异常用例才可用），POST /api/regression/fix 写触发信号 → daemon 消费
//   （回归快照→code-fix 台账条目→修复批），轮询 fix-result 回链反馈。
// - 「立即执行错误/长耗时回归」按钮（add-regression-issues-rerun）：POST
//   /api/regression/run-issues 写 scope=issues 信号 → daemon 消费端按最近
//   快照算 failures+long_tests 的 nodeid 并集定向重跑（无法定向时 fail-closed
//   回退全量）；快照带 run_scope=="issues" 时概览卡展示「定向子集」标识。
//
// 运行中判据（task 5.6）：以服务端快照的 `running` 字段为准（marker 新鲜度
// 判定，见 core/regression.is_regression_running），MUST NOT 仅以 POST 受理
// 时点在前端本地计时——回归可跑 1800s，跨刷新后本地态丢失会让分面回落到
// 「上次结果」。运行中轮询快照（2s），running 回落即刷新结果。
import { useCallback, useEffect, useRef, useState } from 'react';
import { getIntl, useIntl } from '@umijs/max';
import {
  Alert,
  App,
  Button,
  Card,
  Descriptions,
  Progress,
  Space,
  Table,
  Tag,
  theme,
  Tooltip,
  Typography,
} from 'antd';
import type { ColumnsType } from 'antd/es/table';
import {
  ApiError,
  fixRegression,
  getRegressionFixResult,
  getRegressionResult,
  isTriggerResultForRequest,
  triggerRegression,
  triggerRegressionIssues,
} from '@/services/dashboard';
import type {
  RegressionFixRunResult,
  RegressionProgress,
  RegressionResult,
} from '@/services/dashboard';
import { useIsMobile } from '@/hooks/useIsMobile';
// 时长格式化单源（utils/duration.ts，对齐 list.tsx/detail.tsx 既有口径）；
// 该单源空值回退为 ''，本页展示用 '—'，在调用处以 `|| '—'` 表达
import { fmtDuration } from '@/utils/duration';
// 日期时间格式化单源（utils/datetime.ts，code-review item 13ec66ff34fe）：
// 原 fmtExecTime 与 ArchitectureTab fmtTime / SpecTimeline 组件内 fmtTime
// 三处逐字重复，收敛单源；空值回退 '—' 与原实现一致
import { fmtDateTime } from '@/utils/datetime';
// 分面顶层卡体桌面 8px 档单源（2026-11-12 用户指令：对齐「功能开发」分面，
// 参照 2026-11-11 QualityTab 先例；移动端保持缺省 24px 见助手注释）
import { facetCardStyles } from './facetCardStyles';

interface RegressionTabProps {
  project: string;
  active: boolean;
}

// ── 分类 Tag：失败 / 错误 / 超时 / 长耗时（spec 三态渲染表列的「分类」）──
const KIND_COLOR: Record<string, string> = {
  failure: 'red',
  error: 'volcano',
  timeout: 'purple',
  long: 'gold',
};
// 分类文案单源（桌面结果表「分类」列与移动端堆叠卡共用）。i18n 修复轮
// batch-P：存 intl id（projects.regression.kind.*），渲染处 formatMessage 解析。
const KIND_LABEL: Record<string, string> = {
  failure: 'projects.regression.kind.failure',
  error: 'projects.regression.kind.error',
  timeout: 'projects.regression.kind.timeout',
  long: 'projects.regression.kind.long',
};
// 「分类」文案渲染单源（code-review item 353c0e826055）：桌面结果表「分类」
// 列与移动端堆叠卡共用。kind 来自后端快照 failures/long_tests 条目，裸真值
// 查找会命中 Object.prototype 继承键（如 'constructor'）拿到函数再传
// formatMessage，Table 渲染期抛 TypeError 致整张分面渲染失败——hasOwnProperty
// 自有键防御（statusTagRow 对 STATUS_TAG_TEXT 同款口径），命中返回 intl 文案，
// 未命中回显原码（兜底语义不变）。
function kindLabel(kind: string): string {
  const intl = getIntl();
  return Object.prototype.hasOwnProperty.call(KIND_LABEL, kind)
    ? intl.formatMessage({ id: KIND_LABEL[kind] })
    : kind;
}
// 「分类」Tag 配色渲染单源（code-review item 72b68cafadf7）：桌面「分类」列
// 与移动端堆叠卡共用。kind 来自后端快照自由字符串，裸下标查找会命中
// Object.prototype 继承键（如 'constructor'）拿到函数——truthy 且非
// undefined，`|| 'default'` 兜底被短路、函数对象被当 Tag color 传入——
// hasOwnProperty 自有键防御（同上方 kindLabel 口径），命中返回配色，未命中
// 回 'default'（兜底语义不变）。
function kindColor(kind: string): string {
  return Object.prototype.hasOwnProperty.call(KIND_COLOR, kind) ? KIND_COLOR[kind] : 'default';
}

// ── 概览状态 Tag：颜色/文案查找表（code-review item a22a55ff970a：嵌套
// 三元违反项目风格规则，改查找表单源；failed 与未知态缺省 = 红 / 存在失败）──
const STATUS_TAG_COLOR: Record<string, string> = {
  passed: 'green',
  timeout: 'purple',
};
// i18n 修复轮 batch-P：存 intl id（projects.regression.status.*），渲染处解析
const STATUS_TAG_TEXT: Record<string, string> = {
  passed: 'projects.regression.status.passed',
  timeout: 'projects.regression.status.timeout',
};

// ── 模块级命名常量（code-review item 5130098995b7）：2s 轮询（运行中与
// 等待启动两处）、结果表 pageSize、长耗时阈值展示缺省，调参只改这里。
// 概览卡底色不再走常量：已随暗色主题整改迁 theme token（code-review item
// 163f52ba25f3），见组件内 theme.useToken() 消费点。
const POLL_INTERVAL_MS = 2000;
const RESULT_PAGE_SIZE = 10;
// ── 自动修复回链轮询（add-regression-auto-fix 4.2）：受理后 1s 间隔轮询
// fix-result（request_created 回链守卫 + 命中即停），上限 30s——超限提示
// daemon 未响应并恢复按钮（对齐 QualityTab getCodeFixRunResult 既有范式）。
const FIX_POLL_INTERVAL_MS = 1000;
const FIX_POLL_LIMIT_MS = 30_000;
// 快照缺失时的展示回退，与后端 RegressionSpec.long_test_threshold_seconds
// 缺省口径一致（改动须与 core/verify_contract.py 同步）
const DEFAULT_LONG_TEST_THRESHOLD_SECONDS = 8;

// ── 触发按钮文案（code-review item c543cbb4b22b）：parse_error 与主分枝
// 各自复制的同一嵌套三元收敛为纯函数单源，增改状态只改这里；顺带消除
// 嵌套三元（同 a22a55ff970a 的项目风格结论）。
// i18n 修复轮 batch-P：返回 intl id，调用处 intl.formatMessage({ id }) 解析。
function triggerBtnLabel(running: boolean, awaitingStart: boolean): string {
  if (running) return 'projects.regression.btn.running';
  if (awaitingStart) return 'projects.regression.btn.awaiting';
  return 'projects.regression.btn.triggerFull';
}

// ── 定向子集触发（add-regression-issues-rerun 5.2）────────────────────
// 按钮文案 / Tooltip 单源（spec：primary 蓝底白字，位于全量按钮左侧；
// 回退行为在 Tooltip 预告，映射失败静默感由消费端 warning 留痕兜底）。
// i18n 修复轮 batch-P：导出常量存 intl id（消费端/测试经目录解析文案）。
export const ISSUES_BTN_TEXT = 'projects.regression.btn.issuesText';
export const ISSUES_BTN_TOOLTIP = 'projects.regression.btn.issuesTooltip';
export const ISSUES_BTN_DISABLED_TOOLTIP = 'projects.regression.btn.issuesDisabledTooltip';
export const SUBSET_TAG_TEXT = 'projects.regression.subsetTag';

/** 定向子集按钮可用性机械判定（spec 口径）：快照 failures 或 long_tests
 * 非空（结果表存在可重跑行；「整体超时」伪行非用例、不计入——与
 * fixAvailable 的 timeout 分支刻意不同口径，超时无可重跑的具体用例）。 */
export function issuesAvailable(snapshot: RegressionResult | null | undefined): boolean {
  return (
    (snapshot?.failures?.length ?? 0) > 0 ||
    (snapshot?.long_tests?.length ?? 0) > 0
  );
}

/** 子集快照判定：run_scope == "issues"（仅子集改写实际生效时后端 stamp）。 */
export function isSubsetSnapshot(snapshot: RegressionResult | null | undefined): boolean {
  return snapshot?.run_scope === 'issues';
}

/** 子集快照口径说明（概览卡「定向子集」Tag 旁 secondary 文案；非子集快照
 * 返回空串不渲染——防子集计数被误读为全量，spec Scenario「子集快照标识」）。
 * i18n 修复轮 batch-P：返回 intl id（消费处 formatMessage 解析），非子集仍
 * 返回空串（真值判定不变）。 */
export function subsetScopeNote(snapshot: RegressionResult | null | undefined): string {
  return isSubsetSnapshot(snapshot)
    ? 'projects.regression.subsetScopeNote'
    : '';
}

/** 概览卡状态行（非运行中分支，add-regression-issues-rerun 5.2 抽为纯渲染
 * 单元，供前端测试断言「定向子集」标识）：状态 Tag + 子集快照 Tag。
 * i18n 修复轮 batch-P：无 hooks 纯渲染单元经 getIntl() 渲染期解析
 * （utils/format.ts 先例：极端早调用由 formatMessage 回退兜底）。 */
export function statusTagRow(snapshot: RegressionResult | null) {
  const intl = getIntl();
  const status = snapshot?.status ?? 'never_run';
  const statusLabelId = Object.prototype.hasOwnProperty.call(STATUS_TAG_TEXT, status)
    ? STATUS_TAG_TEXT[status]
    : 'projects.regression.status.failed';
  return (
    <Space size={8}>
      {/* STATUS_TAG_COLOR 同款自有键防御（code-review item 72b68cafadf7）：status
          来自后端快照自由字符串，普通下标命中原型链继承键拿到函数时 `??`
          兜底被 truthy 函数短路，函数被当 Tag color 传入 */}
      <Tag color={Object.prototype.hasOwnProperty.call(STATUS_TAG_COLOR, status) ? STATUS_TAG_COLOR[status] : 'red'}>
        {intl.formatMessage({ id: statusLabelId })}
      </Tag>
      {isSubsetSnapshot(snapshot) ? <Tag color="blue">{intl.formatMessage({ id: SUBSET_TAG_TEXT })}</Tag> : null}
    </Space>
  );
}

/** 概览卡按钮行（add-regression-issues-rerun 5.2 抽为纯渲染单元，供前端
 * 测试以元素树断言形态与接线）：自动修复 → 定向子集（primary）→ 全量。
 * 三键禁用口径：running / awaitingStart / 任一回归动作在途（anyPending 交叉
 * 门控，code-review item 5cbfc2119f5a，对齐 QualityTab 交叉 pending 范式）全禁；
 * 定向子集另受可用性机械判定（不可用禁用，span+Tooltip 说明，对齐自动修复
 * 禁用态范式）。
 * mobile 形态（2026-11-07 用户指令「3个按钮从横向排列改为纵向排列」）：<768
 * 窄屏改纵向堆叠，三键 block 全宽（同页筛选 Drawer 页脚 block 按钮习语，
 * 触控目标友好）；桌面（缺省 false）横排右对齐零改动。 */
export function overviewActions(opts: {
  snapshot: RegressionResult | null;
  running: boolean;
  awaitingStart: boolean;
  triggering: boolean;
  issuesTriggering: boolean;
  fixPending: boolean;
  onFix: () => void;
  onTriggerIssues: () => void;
  onTrigger: () => void;
  mobile?: boolean;
}) {
  const { snapshot, running, awaitingStart } = opts;
  const mobile = opts.mobile ?? false;
  // i18n 修复轮 batch-P：无 hooks 纯渲染单元，getIntl() 渲染期解析文案
  //（statusTagRow 同款先例）
  const intl = getIntl();
  // 交叉 pending 门控（code-review item 5cbfc2119f5a）：任一回归动作 POST 在飞
  // （running/awaitingStart 尚未置位的受理窗口）即三键全禁，杜绝在飞窗口内
  // 并发下发两份触发信号——否则第二份只能靠后端 regression_already_running /
  // regression_request_pending 拒绝并弹 warning（对齐 QualityTab handleTrigger
  // 查 actionPending||ackPending、handleTriggerFixRun 查 fixRunPending||
  // actionPending 的既有范式）
  const anyPending = opts.triggering || opts.issuesTriggering || opts.fixPending;
  // 自动修复可用性（add-regression-auto-fix 既有口径：failures/long_tests
  // 非空或整体超时）——随按钮行一并收拢，行为与抽取前逐字节一致
  const fixAvailable =
    (snapshot?.failures?.length ?? 0) > 0 ||
    (snapshot?.long_tests?.length ?? 0) > 0 ||
    snapshot?.status === 'timeout';
  const issuesOk = issuesAvailable(snapshot);
  return (
    <div style={{ marginTop: 4, textAlign: 'right' }}>
      <Space
        direction={mobile ? 'vertical' : 'horizontal'}
        style={mobile ? { width: '100%' } : undefined}
      >
        {/* 自动修复回归问题（add-regression-auto-fix）：可用性由快照机械
            判定；全绿禁用态悬停提示「无异常用例可修复」。disabled 按钮
            不触发悬停事件，按 antd 惯例外包一层 span 承载 Tooltip。
            移动端纵排时 span 转 block 容器，block 全宽按钮得以铺满行宽。 */}
        <Tooltip title={fixAvailable ? undefined : intl.formatMessage({ id: 'projects.regression.btn.fixDisabledTooltip' })}>
          <span style={mobile ? { display: 'block' } : undefined}>
            <Button
              block={mobile}
              loading={opts.fixPending}
              disabled={!fixAvailable || running || awaitingStart || anyPending}
              onClick={opts.onFix}
            >
              {intl.formatMessage({ id: 'projects.regression.btn.fixText' })}
            </Button>
          </span>
        </Tooltip>
        {/* 定向子集回归（add-regression-issues-rerun）：primary 蓝底白字，
            位于全量按钮左侧；可用时 Tooltip 预告回退行为，不可用禁用态
            悬停提示「无异常用例可重跑」（同 span 承载范式） */}
        <Tooltip title={issuesOk ? intl.formatMessage({ id: ISSUES_BTN_TOOLTIP }) : intl.formatMessage({ id: ISSUES_BTN_DISABLED_TOOLTIP })}>
          <span style={mobile ? { display: 'block' } : undefined}>
            <Button
              type="primary"
              block={mobile}
              loading={opts.issuesTriggering}
              disabled={!issuesOk || running || awaitingStart || anyPending}
              onClick={opts.onTriggerIssues}
            >
              {intl.formatMessage({ id: ISSUES_BTN_TEXT })}
            </Button>
          </span>
        </Tooltip>
        <Button
          type="primary"
          block={mobile}
          loading={opts.triggering}
          disabled={running || awaitingStart || anyPending}
          onClick={opts.onTrigger}
        >
          {intl.formatMessage({ id: triggerBtnLabel(running, awaitingStart) })}
        </Button>
      </Space>
    </div>
  );
}

// ── 运行中/等待启动进度视图 ──────────────────────────────────────────
// 三态（对齐后端 read_progress 口径）：percent 确定值 → 确定进度条
// （estimated 注明口径）；percent null（或等待 daemon 启动窗口）→
// 满条流动动画（antd active 状态）表达「进行中但进度未知」。
function RunningProgressView({
  progress,
  waiting,
}: {
  progress?: RegressionProgress | null;
  waiting?: boolean;
}) {
  const intl = useIntl();
  const sub: string[] = [];
  if (waiting) {
    sub.push(intl.formatMessage({ id: 'projects.regression.progress.awaitingStart' }));
  } else if (progress?.estimated) {
    sub.push(intl.formatMessage({ id: 'projects.regression.progress.estimated' }));
  }
  if (!waiting && progress?.elapsed_seconds !== null && progress?.elapsed_seconds !== undefined) {
    sub.push(intl.formatMessage({ id: 'projects.regression.progress.elapsed' }, { dur: fmtDuration(progress.elapsed_seconds) || '—' }));
  }
  return (
    <div>
      <Progress
        percent={progress?.percent ?? 100}
        showInfo={progress?.percent !== null && progress?.percent !== undefined}
        status="active"
        // 样式对齐 spec 详情页 ProgressBarTile：标准蓝绿渐变 + 默认尺寸 + 占满容器
        strokeColor={{ '0%': '#108ee9', '100%': '#87d068' }}
        // width:100% 压过 .ant-progress 的 inline 排版（否则与说明文字同行）
        style={{ width: '100%' }}
      />
      {sub.length > 0 ? (
        <Typography.Text type="secondary" style={{ fontSize: 12, display: 'block' }}>
          {sub.join(' · ')}
        </Typography.Text>
      ) : null}
    </div>
  );
}

// ── 结果表行结构单源（code-review item 7360ae15ac6c）：buildRows 返回类型、
// 函数内 rows 局部类型与组件内 ColumnsType 泛型统一引用此定义，列字段变更只改这里。
interface CaseRow {
  key: string;
  name: string;
  file: string;
  line: number;
  // 整体超时伪行在快照 duration_seconds 缺失时为 null（耗时列渲染 '—'），
  // 其余行恒为 number
  time: number | null;
  kind: string;
}

/** 合并 failure/error 用例与长耗时用例为统一结果表（带分类列）。
 * i18n 修复轮 batch-P：整体超时伪行展示名由调用方经 intl 解析注入
 *（timeoutRowName），本函数保持零 React/文案依赖。 */
function buildRows(snapshot: RegressionResult, timeoutRowName: string): Array<CaseRow> {
  const rows: Array<CaseRow> = [];
  // 内容派生行 key（code-review item edc5eef19237）：跨快照刷新行身份稳定，
  // 头部增删不再使整表行 key 平移触发行重挂载；快照内同名同位用例唯一性
  // 由 dedup 逻辑隐含假设（failures 数组自身仍可能出现完全重复条目），
  // 冲突时回退下标后缀保证 key 唯一
  const usedKeys = new Set<string>();
  const rowKey = (kind: string, name: string, file: string, line: number): string => {
    const base = `${kind}-${name}-${file}-${line}`;
    let key = base;
    let n = rows.length;
    while (usedKeys.has(key)) {
      key = `${base}-${n}`;
      n += 1;
    }
    usedKeys.add(key);
    return key;
  };
  for (const f of snapshot.failures ?? []) {
    rows.push({
      key: rowKey(f.kind, f.name, f.file, f.line),
      name: f.name,
      file: f.file,
      line: f.line,
      time: f.time,
      kind: f.kind,
    });
  }
  // timeout：快照本身无独立用例表，以「整体超时」一行呈现（结果表 MUST 含
  // 超时行——spec Scenario「2 个失败用例 + 1 个超时 + 3 个长耗时用例」）。
  // file 置空串（「文件:行」列显示 —，code-review item 72c04148d4c9：旧实现
  // 把整段原始命令输出冒充 file 渲染进该列，误导）；output/reason 落概览卡
  // 的超时详情区（见下方渲染）。
  if (snapshot.status === 'timeout') {
    rows.push({
      key: rowKey('timeout', timeoutRowName, '', 0),
      name: timeoutRowName,
      file: '',
      line: 0,
      // duration 缺失兜底 null（非 0）：耗时列已有判空 '—' 分支，0 会被
      // 渲染成误导性的 "0s"
      time: snapshot.duration_seconds ?? null,
      kind: 'timeout',
    });
  }
  // 长耗时独立于 failures（一个慢但通过的用例也在其中，design D6）
  for (const lt of snapshot.long_tests ?? []) {
    // 已在 failures 中展示的同一用例去重（code-review item 3961343fa7e1：
    // 名字+文件+行号+耗时一致判同用例——参数化用例、不同类的同名方法等
    // 同名不同 file/line 形态只比名字+耗时会被误判为已展示而漏展长耗时行；
    // 任一侧 file 缺失时退回名字+耗时旧口径，保持旧行为不变）
    const dup = rows.some((r) => {
      if (r.kind === 'timeout' || r.name !== lt.name || r.time !== lt.time) return false;
      if (!lt.file || !r.file) return true;
      return r.file === lt.file && r.line === lt.line;
    });
    if (dup) continue;
    rows.push({
      key: rowKey('long', lt.name, lt.file, lt.line),
      name: lt.name,
      file: lt.file,
      line: lt.line,
      time: lt.time,
      kind: 'long',
    });
  }
  return rows;
}

// 业务拒绝稳定错误码 → warning 文案表（code-review item d478b034d5c3）：
// handleTrigger / handleFix / handleTriggerIssues 三个 rejection 分支共用，
// 新增错误码或改措辞只动这一处。错误码由后端 _coded_error 下发、
// ApiError.code 承载（934af264345f 范式：不做中文消息子串匹配）。
// i18n 修复轮 batch-P：存 intl id（projects.regression.reject.*），消费处
//（组件内 rejectWithWarning）intl.formatMessage 解析。
const REGRESSION_REJECT_MESSAGES: Record<string, string> = {
  regression_already_running: 'projects.regression.reject.alreadyRunning',
  regression_not_configured: 'projects.regression.reject.notConfigured',
  regression_never_run: 'projects.regression.reject.neverRun',
  regression_no_issues: 'projects.regression.reject.noIssues',
  regression_request_pending: 'projects.regression.reject.requestPending',
};

// run-issues 端点专属措辞覆盖（handleTriggerIssues 原分支文案逐字保留，
// no_issues 结尾动词与全量触发/自动修复语义不同）
const ISSUES_REJECT_MESSAGE_OVERRIDES: Record<string, string> = {
  regression_no_issues: 'projects.regression.reject.noIssuesRerun',
};

export default function RegressionTab({ project, active }: RegressionTabProps) {
  const { message } = App.useApp();
  const intl = useIntl();
  // 概览卡底色随主题走（code-review item 163f52ba25f3）：对齐 CodeFixProgressCard
  // 的整改口径，取 colorFillQuaternary 替代硬编码浅色，暗色主题不再出现突兀浅色块。
  const { token } = theme.useToken();
  // <768 窄屏布局切换（hook 须在早退 return 之前调用）：异常用例表从
  // 「用例名/文件:行/耗时/分类」四列表格切换为单列堆叠卡——用例名与
  // 文件:行都是不可断行的长标识符，任何列宽微调都压不住表格 min-content
  // 出界（2026-09-25 移动端越界实测：整表 913px / 视口 390px）。
  const isMobile = useIsMobile();
  const [snapshot, setSnapshot] = useState<RegressionResult | null>(null);
  // 快照 ref 镜像（code-review item e8b493096141，同步写于 setSnapshot 各写
  // 入点）：handleTrigger/handleTriggerIssues 受理成功后取 started_at 基线
  // 时，渲染期闭包捕获的 snapshot 可能已滞后——POST 往返期间某次 loadResult
  // 已把更新的 started_at 写进 state，闭包仍是旧值，基线与 state 不同源会让
  // started_at 推进 effect 把旧基线判为「已推进」，本次回归尚未启动即清除
  // 等待过渡态。读侧经 snapshotRef.current 取与 state 同源的最新快照；渲染
  // 口径仍读 state。
  const snapshotRef = useRef<RegressionResult | null>(null);
  const [triggering, setTriggering] = useState(false);
  const triggeringRef = useRef(false);
  // 受理已提交、daemon 尚未 mark_running 的过渡态：点击受理到服务端 running
  // 置位之间有主循环消费时延，此窗口内以「等待启动」动画条给即时反馈，
  // 按钮（及重复触发）同步禁用；running 置位或 120s 超时自动退出。
  const [awaitingStart, setAwaitingStart] = useState(false);
  // 轮询止损后的可见错误态（code-review item 11f99f1d80c5）：running 轮询
  // 失败即永久停轮询（e419d82ceb2b 对请求风暴的合理止损），但本地快照仍是
  // running=true 的旧帧——主视图按 running 渲染「正在执行」、触发/修复按钮
  // 禁用，一次性 toast 消失后页面无错误痕迹也无恢复入口。止损时置位，在
  // running 渲染分支显示提示条；下一次成功快照（重进分面/切项目后的加载）
  // 即清除。
  const [pollFailed, setPollFailed] = useState(false);
  // 快照读取失败的错误消息（code-review item 985a9797f8b1）：pollFailed 只承载
  // 「失败」事实（pollFailBanner 与等待窗口哨消费），错误消息单独留存——首载
  // 失败（无快照、非 running/awaitingStart）时 pollFailBanner 条件两值皆假无处
  // 渲染，此消息驱动 never_run 分支的常驻错误条 + 重试入口（比照 QualityTab
  // progressReadError 形制）；成功读取即清空，项目切换同点清空不跨项目滞留。
  const [resultReadError, setResultReadError] = useState<string | null>(null);
  const pollTimerRef = useRef<number | null>(null);
  // 自动修复（add-regression-auto-fix）：触发在途 loading 态 + 回链轮询哨
  const [fixPending, setFixPending] = useState(false);
  const fixPendingRef = useRef(false);
  const fixPollAbortedRef = useRef(false);
  // 定向子集触发（add-regression-issues-rerun）：在途 loading 态
  const [issuesTriggering, setIssuesTriggering] = useState(false);
  const issuesTriggeringRef = useRef(false);
  // 在途态 ref 镜像（code-review item 3c9de7427788）：useState 置位到下一次
  // 渲染前不生效，同一事件循环内先点「全量」再点「定向子集/自动修复」，第二
  // 个 handler 的交叉守卫读到的仍是旧 false，两份 POST 并发下发——交叉守卫
  // 改读同步写入的 ref；置位与复位（含 finally）都经下方 mark* 同步写双份，
  // 避免在途态卡死。渲染口径（loading/disabled）仍读 state。
  const markTriggering = (v: boolean) => {
    triggeringRef.current = v;
    setTriggering(v);
  };
  const markFixPending = (v: boolean) => {
    fixPendingRef.current = v;
    setFixPending(v);
  };
  const markIssuesTriggering = (v: boolean) => {
    issuesTriggeringRef.current = v;
    setIssuesTriggering(v);
  };
  // 请求序号守卫（对齐 QualityTab）：轮询与手动刷新并发时较慢的早期响应
  // 不得覆盖较新数据。
  const seqRef = useRef(0);
  // 在飞去重计数器（code-review item ccaadd7c9eb2 引入、4fa95e472568 升级为
  // 计数，对齐 QualityTab progressInFlightCountRef / ArchitectureTab 计数器
  // 口径）：running 轮询与等待启动窗口轮询的 2s interval 每 tick 原本无条件
  // 发起请求，统一请求超时 30s 下后端挂起时在飞请求最多堆积约 15 个（seqRef
  // 只拦过期响应写状态，不拦请求堆积本身）。并发 loadResult 路径（如
  // handleTrigger 受理后刷新直调不查在飞）下布尔标志会先完成者复位、另一
  // 请求仍在飞时 tick 继续放行新请求——计数器进入 +1、finally -1，tick 判
  // 大于 0 跳过，全部在飞落定后才放行下一轮。用 ref 而非 state：不参与渲染，
  // 卸载/切离清理路径无需额外复位（在飞响应本就被 seq 守卫丢弃）。
  const loadInFlightRef = useRef(0);

  const loadResult = useCallback(async () => {
    if (!active || !project) return;
    const seq = ++seqRef.current;
    loadInFlightRef.current += 1;
    try {
      const data = await getRegressionResult(project);
      if (seq !== seqRef.current) return;
      snapshotRef.current = data; // ref 镜像同步写（e8b493096141）
      setSnapshot(data);
      setPollFailed(false);
      setResultReadError(null); // 常驻错误条随成功读取自清（985a9797f8b1）
      // 运行中 → 轮询快照（2s）；回落即停止（task 5.6：以服务端 running 为准）
      if (data.running) {
        if (pollTimerRef.current === null) {
          pollTimerRef.current = window.setInterval(() => {
            // 在飞去重（ccaadd7c9eb2/4fa95e472568 计数器口径）：仍有在飞
            // loadResult 则跳过本轮 tick，避免后端挂起时在飞请求随 2s
            // interval 堆积
            if (loadInFlightRef.current > 0) return;
            void loadResultRef.current();
          }, POLL_INTERVAL_MS);
        }
      } else if (pollTimerRef.current !== null) {
        window.clearInterval(pollTimerRef.current);
        pollTimerRef.current = null;
      }
    } catch (e) {
      if (seq !== seqRef.current) return;
      // 轮询失败止损（code-review item e419d82ceb2b）：旧实现失败处不清
      // interval——持久后端错误时 running 轮询每 2s 持续打请求并重复弹同一
      // toast（请求风暴 + 刷屏）。失败即停 running 轮询并退出等待启动过渡态
      // （快照保留原值，重进分面/手动触发即恢复轮询）；等待启动窗口的
      // 120s 超时兜底因此不必等到期。
      if (pollTimerRef.current !== null) {
        window.clearInterval(pollTimerRef.current);
        pollTimerRef.current = null;
      }
      // 等待启动窗口的失败不再退出过渡态（code-review item 930374e7cd32）：
      // 原实现一次失败即静默清 awaitingStart——等待条消失、pollFailed 又只在
      // running 分支渲染无处展示，用户易误判触发失败而重复点击（再被后端
      // pending 拒绝）。保留过渡态，失败痕迹由 pollFailBanner 扩展到
      // awaitingStart 渲染分支承载，等待窗口轮询经 pollFailed 哨停摆（不刷
      // 屏），120s 超时兜底收口；下一次成功快照清 pollFailed 后轮询自动恢复。
      // running 轮询止损场景 awaitingStart 本为 false（running 置位已清），
      // 该场景语义不变。
      // 止损同时置页面内可见错误态（11f99f1d80c5）：running 旧帧仍按「正在
      // 执行」渲染且按钮禁用，提示条是 toast 之外唯一的失败痕迹与恢复指引
      setPollFailed(true);
      // 错误消息留档供常驻错误条展示（code-review item 985a9797f8b1）：toast
      // 消失后仍有失败痕迹与重试入口（首载失败场景见 never_run 分支
      // loadFailedNoSnapshot），不再只剩「尚未执行过全量回归」的反事实引导
      setResultReadError(e instanceof Error ? e.message : String(e));
      message.error(intl.formatMessage({ id: 'projects.regression.loadFailed' }, { msg: e instanceof Error ? e.message : String(e) }));
    } finally {
      // 成功/失败两条路径都递减在飞计数（ccaadd7c9eb2，对齐 ArchitectureTab）
      loadInFlightRef.current -= 1;
    }
  }, [active, project, message, intl]);

  // 最新 loadResult 经 ref 供长生命周期 interval 调用（code-review item
  // 828b713abd5b）：running 轮询 interval 只在首次创建后跨渲染复用，回调若
  // 直接闭包捕获创建时渲染的 loadResult 会绑定当时的 project——running 期间
  // 切换项目（或 active/project 身份变化）后旧 interval 继续轮询上个项目、
  // 把其快照写进当前视图。经 ref 取最新闭包，轮询目标始终跟随当前
  // active/project。
  const loadResultRef = useRef(loadResult);
  useEffect(() => {
    loadResultRef.current = loadResult;
  }, [loadResult]);

  // 当前 project 身份哨（code-review item f538e7f059ec，与 loadResultRef 同
  // 口径）：handleFix 的回链轮询闭包捕获点击时的 project，最长 30s 轮询期间
  // 切换项目（本分面仍选中时 abort 哨不触发）后旧轮询仍打旧项目接口，其
  // 结果提示弹在当前视图会被误读为新项目的结果——经 ref 读取最新身份，
  // 变化即中止本轮轮询与提示（handler 的 finally 复位 fixPending）。
  const projectRef = useRef(project);
  useEffect(() => {
    projectRef.current = project;
  }, [project]);

  // 跨项目切换清态（code-review item 0efd50f9753f，口径同 CodeFixProgressCard
  // 1d0b747da6b2）：本组件随 Tab 常驻挂载，project 变化只重启 active 门控的
  // 加载 effect、不卸载组件，组件级 snapshot 会保留上一项目最后一次快照——
  // 新项目首个响应返回前（约一次请求往返），概览卡与结果表仍按旧项目渲染，
  // 「自动修复回归问题」按钮也按旧快照判定可用性，而此刻点击 handleFix 实际
  // 作用于新项目，提示与所见内容不一致。对 project 专门 effect 清空 snapshot
  // 与 awaitingStart，分面回落引导/加载态直至新项目数据到达。声明序在加载
  // effect 之前：project 变化时清空先于新请求响应执行，不会误清新项目刚取到
  // 的数据。
  useEffect(() => {
    // 同口径作废在飞响应（对齐 active 清理 663 行与卸载清理 677 行，QualityTab
    // 728 行 project 切换同样走清理自增）：分面未选中时 project 切换不会有新
    // 的 loadResult 调用来取新号，切换前已发出的在飞响应晚到时 seq 仍是最新
    // 值、守卫放行，会把旧项目快照写进 state（正是上文要防的「串页」形态）。
    // 自增后切换前的在飞响应一律过期；active 门控随后的新加载重新取号，不受影响。
    seqRef.current += 1;
    snapshotRef.current = null; // ref 镜像同步写（e8b493096141）
    setSnapshot(null);
    setAwaitingStart(false);
    // 读取错误消息不跨项目滞留（985a9797f8b1，口径同 QualityTab 653 行）：
    // 否则新项目首载请求在飞窗口内会闪现上一项目的失败错误条
    setResultReadError(null);
    // 轮询止损标记同族错误态不跨项目滞留（985a9797f8b1 同族口径）：否则上一
    // 项目轮询止损后切到新项目并触发回归，受理窗口（awaitingStart 置位）内
    // pollFailBanner 命中 (running||awaitingStart)&&pollFailed 先渲染上一项目
    // 的「轮询失败」痕迹，等待窗口轮询也被 pollFailed 哨拦停——需等
    // handleTrigger/handleTriggerIssues 末尾 loadResult 成功清标记才随依赖
    // 重挂载。切换前在飞响应重新置位由上方 seqRef 自增守卫兜底
    setPollFailed(false);
  }, [project]);

  // active 门控：进入分面加载，离开分面停止轮询（未选中零请求）
  useEffect(() => {
    if (!active || !project) return;
    void loadResult();
  }, [active, project, loadResult]);

  // 服务端 running 置位 → 等待启动过渡态结束（进度条接管）
  const running = snapshot?.running ?? false;
  useEffect(() => {
    if (running) setAwaitingStart(false);
  }, [running]);

  // 快照 started_at 推进 → 过渡态结束（code-review item 1502e18f9add）：daemon
  // 可能在两次轮询之间完成启动并跑完全程，快照 running 恒未置位、直接落到有
  // 结果态——上面的 running 清除与 120s 超时兜底都接不住，「等待启动」条会与
  // 已完成结果并存且概览三键被禁至超时。以 started_at 相对受理时刻基线是否
  // 推进判定本次回归已实际启动（任务 5.6 判据同口径；两端同源服务端时钟，
  // 字符串比对即可），推进即退出过渡态。
  // 基线未就绪哨兵（code-review item 3319df42b46c）：undefined 表示受理时刻
  // 首载快照尚未落定（snapshotRef.current 为 null）、基线待补记——首个落定
  // 快照以其 started_at 补记基线并跳过本帧判定，避免上一项目/上一轮旧快照的
  // 非空 started_at 相对 null 基线被误判为「已推进」提前清除过渡态；null
  // 表示基线已就绪且受理时刻快照无 started_at（如 never_run），判定口径不变。
  const baselineStartedAtRef = useRef<string | null | undefined>(undefined);
  useEffect(() => {
    if (!awaitingStart || running) return;
    if (baselineStartedAtRef.current === undefined) {
      // 基线未就绪：快照未落定则继续等待，落定即以其 started_at 补记基线
      if (snapshot === null) return;
      baselineStartedAtRef.current = snapshot.started_at ?? null;
      return;
    }
    const startedAt = snapshot?.started_at ?? null;
    if (startedAt !== null && startedAt !== baselineStartedAtRef.current) {
      setAwaitingStart(false);
    }
  }, [awaitingStart, running, snapshot]);

  // 受理时刻 started_at 基线记录（handleTrigger/handleTriggerIssues 共用，
  // 3319df42b46c）：快照已落定 → 基线直接取受理时刻快照（e8b493096141 同源
  // 口径，正常窗口行为不变）；首载未落定（snapshotRef.current 为 null）→
  // 置 undefined 哨兵，由上方推进 effect 以首个落定快照补记基线
  const recordBaselineStartedAt = () => {
    if (snapshotRef.current === null) {
      baselineStartedAtRef.current = undefined;
      return;
    }
    baselineStartedAtRef.current = snapshotRef.current.started_at ?? null;
  };

  // 等待启动超时兜底：daemon 长时间未消费信号（如中途退出）不再无限等待。
  // 超时退出同时补一次轻量提示（code-review item 1087d6a7eb1a）：受理成功
  // 已弹「已受理」承诺，静默复位会让承诺悬空无任何「未启动」痕迹——口径对
  // 齐 QualityTab 两段等待的超时提示（未收到启动确认 → 去 daemon 侧确认），
  // 全量/定向子集两个入口共享本兜底，一处提示双双覆盖。
  // active 门控（code-review item 43a1b667a594）：过渡态的两条快照清除路径
  // （running 置位/started_at 推进）与等待窗口轮询都受 active 门控——切离
  // 分面后 120s 计时若继续走，即便 daemon 已正常 mark_running 甚至跑完全程，
  // 重进分面前必误弹「未收到启动确认」。离面即暂停计时（cleanup 清
  // timeout），重进分面重置计时窗口；期间 awaitingStart 保留，重进后由
  // 恢复的轮询快照按事实清除或走满本兜底。
  useEffect(() => {
    if (!awaitingStart || !active) return;
    const t = window.setTimeout(() => {
      setAwaitingStart(false);
      message.info(intl.formatMessage({ id: 'projects.regression.acceptNoStartConfirm' }));
    }, 120_000);
    return () => window.clearTimeout(t);
  }, [awaitingStart, active, message, intl]);

  // 等待启动窗口轮询：loadResult 的自轮询只在 running=true 时挂载，而受理
  // 到 daemon mark_running 之间有主循环消费时延——此窗口不轮询会让页面
  // 感知不到运行态置位（停在等待态直到超时）。2s 轮询直至 running 接管。
  // pollFailed 哨（code-review item 930374e7cd32）：窗口内轮询失败止损后
  // 不再每 2s 重试打请求（对齐 e419d82ceb2b 止损口径，toast 不刷屏），等待
  // 条与 pollFailBanner 痕迹保留、120s 超时兜底收口；下一次成功快照清
  // pollFailed 后本 effect 随依赖变化重新挂载，轮询自动恢复。
  useEffect(() => {
    if (!awaitingStart || !active || pollFailed) return;
    const t = window.setInterval(() => {
      // 在飞去重（ccaadd7c9eb2）：与 running 轮询同口径，见 loadInFlightRef 注释
      if (loadInFlightRef.current > 0) return;
      void loadResult();
    }, POLL_INTERVAL_MS);
    return () => window.clearInterval(t);
  }, [awaitingStart, active, pollFailed, loadResult]);

  // 切离分面清理轮询
  useEffect(() => {
    if (!active) {
      if (pollTimerRef.current !== null) {
        window.clearInterval(pollTimerRef.current);
        pollTimerRef.current = null;
      }
      // 自动修复回链轮询同口径中止（handler 的 finally 复位 fixPending）
      fixPollAbortedRef.current = true;
      // 清理即作废在飞响应（code-review item 7fe09ea34122，对齐 QualityTab
      // 31c9cfb5cb4e 在清理处自增 loadSeqRef 的口径）：seqRef 只在下一次调用
      // loadResult 时自增，切离分面并不作废已发出的请求——在飞响应（尤其
      // 失败分支）晚到时 seq 仍是最新值，守卫放行，会把「加载失败」toast 与
      // pollFailed 落在用户已离开的分面上（成功分支还会写旧快照、重启轮询）。
      // 自增后切离前的在飞响应一律过期；重进分面 loadResult 重新取号，正常
      // 加载不受影响。
      seqRef.current += 1;
    }
  }, [active]);

  useEffect(() => {
    return () => {
      if (pollTimerRef.current !== null) {
        window.clearInterval(pollTimerRef.current);
        pollTimerRef.current = null;
      }
      // 自动修复回链轮询哨：卸载即中止（handleFix 轮询内逐步检查后退出）
      fixPollAbortedRef.current = true;
      // 卸载同口径作废在飞响应（7fe09ea34122）：卸载前已发出的 loadResult
      // 响应一律过期，不向已卸载组件写快照/落错误态/弹 toast
      seqRef.current += 1;
    };
  }, []);

  // 业务拒绝共享分支（code-review item d478b034d5c3）：ApiError 且 code 命中
  // 文案表（overrides 优先）即 warning 并返回 true；命中 already_running 时
  // 额外立即刷新（running 已由服务端置位，轮询接管——7a7ce4f87987 口径：
  // 经 ref 取最新闭包，POST 往返期间切换项目后旧闭包后发先至，seq 守卫拦
  // 不住，刷新目标跟随当前 active/project）。未命中返回 false，由调用方按
  // 各自前缀走通用 error 兜底。
  const rejectWithWarning = (e: unknown, overrides?: Record<string, string>): boolean => {
    if (!(e instanceof ApiError) || e.code === undefined) return false;
    // 自有键防御（code-review item 972738f58ef6，同文件 STATUS_TAG_TEXT 同款
    // 口径）：e.code 来自后端错误载荷，普通下标会命中原型链继承键
    // （'constructor'/'toString'）拿到函数——truthy 且非 undefined，随后
    // formatMessage({ id: 函数 }) 在调用方 catch 分支内抛错、逃出 handler 成
    // 未处理 rejection，用户得不到任何反馈。overrides 与主表均按自有键判定
    // 后再取值，未命中统一走通用 error 兜底（兜底语义不变）。
    const textId =
      (overrides !== undefined && Object.prototype.hasOwnProperty.call(overrides, e.code)
        ? overrides[e.code]
        : undefined) ??
      (Object.prototype.hasOwnProperty.call(REGRESSION_REJECT_MESSAGES, e.code)
        ? REGRESSION_REJECT_MESSAGES[e.code]
        : undefined);
    if (textId === undefined) return false;
    message.warning(intl.formatMessage({ id: textId }));
    if (e.code === 'regression_already_running') void loadResultRef.current();
    return true;
  };

  // ── 手动触发（spec「手动触发按钮」Scenario）──────────────────────
  const handleTrigger = async () => {
    // 交叉 pending 门控（code-review item 5cbfc2119f5a，对齐 QualityTab
    // handleTrigger 查 actionPending||ackPending 的范式）：只查本动作在途态
    // 拦不住「点全量后立刻点定向子集/自动修复」——POST 受理返回前
    // running/awaitingStart 尚未置位，任一回归动作在途即不再受理新触发
    // （读 ref 镜像而非 state，3c9de7427788：state 到下一次渲染前不生效，
    // 同 tick 连点两键会双双通过守卫）
    if (triggeringRef.current || issuesTriggeringRef.current || fixPendingRef.current) return;
    markTriggering(true);
    try {
      await triggerRegression(project);
      // 受理副作用前核对项目身份（对齐 handleFix 的 f538e7f059ec 守卫口径）：
      // POST 往返期间切换项目后，受理提示、started_at 基线与 awaitingStart
      // 过渡态会落在切换后项目的视图上——新项目触发按钮被「等待启动」禁用至
      // 120s 超时并弹误导提示，目标项目也从未真正跑过回归。身份已变化即直接
      // 返回（finally 仍复位 triggering）
      if (projectRef.current !== project) return;
      message.success(intl.formatMessage({ id: 'projects.regression.acceptedFull' }));
      // 受理成功 → 等待启动过渡态（动画条即时反馈，running 置位后由
      // 真实进度接管；见 awaitingStart 注释）。记录受理时刻快照基线，供
      // started_at 推进清除 effect 判定本次回归已启动。经 snapshotRef 取
      // 最新快照（e8b493096141）：闭包捕获的 snapshot 在 POST 往返期间可能
      // 已被 loadResult 更新，基线须与 state 同源，否则推进 effect 会把旧
      // 基线判为「已推进」、本次回归尚未启动即清除过渡态。首载未落定时
      // 基线置未就绪哨兵（3319df42b46c），旧快照非空 started_at 不再被
      // 误判为「已启动」提前清过渡态
      recordBaselineStartedAt();
      setAwaitingStart(true);
      // 触发成功立即刷新：新一轮运行中态（running=true）由服务端 marker 提供，
      // 轮询接管（task 5.6）。经 ref 调最新闭包（code-review item 7a7ce4f87987）：
      // POST 往返期间切换项目时，渲染期捕获的 loadResult 仍绑定旧 project，
      // seq 守卫拦不住「旧闭包后发先至」，旧项目快照会写进新项目视图——经
      // loadResultRef 取最新闭包，刷新目标始终跟随当前 active/project。
      void loadResultRef.current();
    } catch (e) {
      // 业务拒绝按稳定错误码分支（code-review item 934af264345f：旧实现
      // 对后端中文消息做子串匹配，措辞/locale 改动静默落入通用错误分支；
      // 文案与刷新副作用已收拢至共享 rejectWithWarning / 文案表）
      if (!rejectWithWarning(e)) {
        const errMsg = e instanceof Error ? e.message : String(e);
        message.error(intl.formatMessage({ id: 'projects.regression.triggerFailed' }, { msg: errMsg }));
      }
    } finally {
      markTriggering(false);
    }
  };

  // ── 自动修复回归问题（add-regression-auto-fix 4.2）────────────────
  // 可用性由快照机械判定（有异常用例才可点）；点击写文件信号，daemon
  // 消费：读快照转换为 code-fix 台账条目并投递修复批。受理后 1s 间隔
  // 轮询判定结果（上限 30s），仅认 request_created 回链本次 requested_at
  // 的结果；触发成功指引「质量」页签既有 CodeFixProgressCard 看进展。
  const handleFix = async () => {
    // 交叉 pending 门控（同 handleTrigger，5cbfc2119f5a）：任一回归动作在途
    // 即不再受理；loading 防重复语义不变——在途时重复点击不产生第二个信号
    // （读 ref 镜像而非 state，3c9de7427788，同 handleTrigger 口径）
    if (fixPendingRef.current || triggeringRef.current || issuesTriggeringRef.current) return;
    markFixPending(true);
    fixPollAbortedRef.current = false; // 本轮请求开启新哨（上一轮取消状态作废）
    try {
      const res = await fixRegression(project);
      // POST 往返期间切换项目即直接返回（f538e7f059ec，对齐 handleTrigger/
      // handleTriggerIssues 的受理守卫口径）：回链时间戳缺失提示与后续轮询
      // 结果提示不得落在切换后项目的视图上（finally 仍复位 fixPending）
      if (projectRef.current !== project) return;
      const wantedAt = res.requested_at;
      // 防御守卫（code-review item c789aa093ba5，同 QualityTab
      // handleTriggerFixRun 口径）：回链时间戳缺失时 isTriggerResultForRequest
      // 恒不匹配，轮询必然空转到超时并误报「触发结果尚未就绪」，此处提前
      // 返回如实反馈
      if (!wantedAt) {
        message.info(intl.formatMessage({ id: 'projects.regression.fixNoEchoTimestamp' }));
        return;
      }
      const deadline = Date.now() + FIX_POLL_LIMIT_MS;
      let result: RegressionFixRunResult | null = null;
      while (Date.now() < deadline) {
        // 卸载/切走后停止轮询与提示（finally 复位 pending）
        if (fixPollAbortedRef.current) return;
        // 轮询期间切换项目（f538e7f059ec）：闭包捕获的 project 仍是点击时的
        // 旧项目，其结果提示弹在当前视图会被误读为新项目的结果——身份已
        // 变化即中止本轮轮询与提示
        if (projectRef.current !== project) return;
        await new Promise((resolve) => setTimeout(resolve, FIX_POLL_INTERVAL_MS));
        if (fixPollAbortedRef.current) return;
        if (projectRef.current !== project) return;
        // 剩余预算兜底（code-review item f2aaab239120，同 QualityTab
        // handleTriggerFixRun 口径）：睡眠返回后剩余预算 ≤0 时不再发起
        // 本轮请求，跳出走「尚未就绪」兜底分支。deadline 在循环入口即
        // 定为入口时刻+FIX_POLL_LIMIT_MS，此处剩余量恒不超预算上限，
        // 不再叠加 Math.min 顶钳（code-review item 8feabaa2387c）
        const remainMs = deadline - Date.now();
        if (remainMs <= 0) break;
        try {
          // 单次请求超时收敛到剩余预算（code-review item 082b4f2fb7bc）：
          // deadline 只在循环入口判定，若请求仍用统一 30s 超时，后端挂起时
          // 单轮迭代可膨胀到 30s+，总等待远超 FIX_POLL_LIMIT_MS 声明的上限
          const snap = await getRegressionFixResult(project, remainMs);
          if (isTriggerResultForRequest(snap, wantedAt)) {
            result = snap;
            break;
          }
        } catch {
          // 单轮读取失败不终止轮询（daemon 消费稍后补结果文件）
        }
      }
      if (fixPollAbortedRef.current) return;
      // 结果提示前再核对身份（f538e7f059ec）：轮询末次命中后切换项目，
      // 旧项目的成功/拒绝提示不得弹在当前（新项目）视图
      if (projectRef.current !== project) return;
      if (result) {
        if (result.triggered) {
          message.success(
            result.message || intl.formatMessage({ id: 'projects.regression.fixAcceptedFallback' }),
          );
        } else {
          // 拒绝原因（已有修复在跑/无 open 条目/回归契约缺失等）由 daemon
          // 结果文件的 message 如实回显；message 与 reason 皆缺省时兜底
          message.warning(
            result.message ||
              (result.reason ? intl.formatMessage({ id: 'projects.regression.fixDeliverFailedWithReason' }, { reason: result.reason }) : intl.formatMessage({ id: 'projects.regression.fixDeliverFailed' })),
          );
        }
      } else {
        // 轮询超限：恢复按钮（finally）并提示 daemon 未响应
        message.info(intl.formatMessage({ id: 'projects.regression.daemonNoResponse' }));
      }
    } catch (e) {
      // 业务拒绝按稳定错误码分支（对齐既有 triggerRegression 范式，
      // code-review item 934af264345f：不做中文消息子串匹配；文案收拢至
      // 共享 rejectWithWarning / 文案表）
      if (!rejectWithWarning(e)) {
        const errMsg = e instanceof Error ? e.message : String(e);
        message.error(intl.formatMessage({ id: 'projects.regression.fixFailed' }, { msg: errMsg }));
      }
    } finally {
      markFixPending(false);
    }
  };

  // ── 定向子集触发（add-regression-issues-rerun 5.2）────────────────
  // 受理范式对齐 handleTrigger：受理成功 → awaitingStart 过渡态 + 立即刷新
  // （轮询/进度条接管）；业务拒绝按稳定错误码分支（934af264345f），错误码
  // 面为 run-issues 端点专属五码 + 通用兜底。
  const handleTriggerIssues = async () => {
    // 交叉 pending 门控（同 handleTrigger，5cbfc2119f5a）：任一回归动作在途
    // 即不再受理，杜绝 POST 在飞窗口内并发下发两份触发信号
    // （读 ref 镜像而非 state，3c9de7427788，同 handleTrigger 口径）
    if (issuesTriggeringRef.current || triggeringRef.current || fixPendingRef.current) return;
    markIssuesTriggering(true);
    try {
      await triggerRegressionIssues(project);
      // 受理副作用前核对项目身份（同 handleTrigger 的 f538e7f059ec 守卫口径）：
      // POST 往返期间切换项目即直接返回，受理提示/started_at 基线/过渡态/刷新
      // 均不落在切换后项目的视图上（finally 仍复位 issuesTriggering）
      if (projectRef.current !== project) return;
      message.success(intl.formatMessage({ id: 'projects.regression.acceptedIssues' }));
      // 受理成功 → 等待启动过渡态（同 handleTrigger，running 置位后由真实
      // 进度接管；受理时刻快照基线同 handleTrigger，含首载未落定哨兵
      // 3319df42b46c）；经 ref 调最新闭包（7a7ce4f87987，切项目防旧闭包
      // 后发先至）；基线同样经 snapshotRef 取最新快照（e8b493096141，
      // 保证与 state 同源）
      recordBaselineStartedAt();
      setAwaitingStart(true);
      void loadResultRef.current();
    } catch (e) {
      // run-issues 端点专属五码 + 通用兜底；no_issues 结尾动词与全量触发/
      // 自动修复语义不同，经 ISSUES_REJECT_MESSAGE_OVERRIDES 覆盖
      if (!rejectWithWarning(e, ISSUES_REJECT_MESSAGE_OVERRIDES)) {
        const errMsg = e instanceof Error ? e.message : String(e);
        message.error(intl.formatMessage({ id: 'projects.regression.triggerFailed' }, { msg: errMsg }));
      }
    } finally {
      markIssuesTriggering(false);
    }
  };

  if (!active) return null;

  const status = snapshot?.status ?? 'never_run';

  // 轮询止损提示条（code-review item 11f99f1d80c5）：快照是 running 旧帧时
  // 触发/修复按钮均被禁用，此条是页面内唯一的失败痕迹与恢复指引；扩展到
  // 等待启动窗口（code-review item 930374e7cd32）——该窗口轮询失败原先
  // pollFailed 无处展示且等待条被静默清除，现保留过渡态并在此呈失败痕迹；
  // 下一次成功快照（running 回落/pollFailed 清除）后随之消失。
  const pollFailBanner =
    (running || awaitingStart) && pollFailed ? (
      <Typography.Text type="danger" style={{ fontSize: 12 }}>
        {intl.formatMessage({ id: 'projects.regression.pollFailedBanner' })}
      </Typography.Text>
    ) : null;

  // 首载失败且无快照的常驻错误态（code-review item 985a9797f8b1）：首载失败
  // 只弹一次性 toast，snapshot 保持 null → status 兜底 never_run → 渲染「尚未
  // 执行过全量回归」引导文案，与事实相反（项目可能已跑过回归，误导用户重复
  // 触发）。本条件命中「本次读取失败且无任何快照、也不在 running/等待启动过渡
  // 态」：running/awaitingStart 的失败痕迹仍由既有 pollFailBanner 承载（行为
  // 不变），有快照时失败仍只走 toast（不加常驻条）。比照 QualityTab
  // progressReadError 形制在 never_run 分支渲染错误条 + 重试入口，成功读取
  // （含重试）即自清回落引导态。
  const loadFailedNoSnapshot =
    resultReadError !== null && !running && !awaitingStart && snapshot === null;

  // ── 三态渲染（spec Requirement 1）─────────────────────────────
  // 状态机：
  //   never_run / parse_error（无有效结果）→ 引导态；
  //   其余（passed/failed/timeout，含 running 期间沿用旧快照）→ 概览 + 结果表。
  if (status === 'never_run') {
    return (
      <Card variant="borderless" styles={facetCardStyles(isMobile)}>
        <Space direction="vertical" style={{ width: '100%' }} size={16}>
          {running ? (
            <>
              <Typography.Text strong>{intl.formatMessage({ id: 'projects.regression.runningTitleFull' })}</Typography.Text>
              <RunningProgressView progress={snapshot?.progress} />
              {pollFailBanner}
              <Typography.Text type="secondary">
                {intl.formatMessage({ id: 'projects.regression.runningHint' })}
              </Typography.Text>
            </>
          ) : (
            <>
              {/* 首载失败错误态（985a9797f8b1）：以错误条 + 重试入口替代
                  「尚未执行过全量回归」引导文案——读取失败与「从未运行」不再
                  混淆；重试复用既有 loadResult，成功即自清回落引导态。形制
                  对齐 QualityTab progressReadError 错误条。 */}
              {loadFailedNoSnapshot ? (
                <Alert
                  type="error"
                  showIcon
                  message={intl.formatMessage({ id: 'projects.regression.readFailedTitle' })}
                  description={intl.formatMessage(
                    { id: 'projects.regression.readFailedDesc' },
                    { err: resultReadError ?? '' },
                  )}
                  action={
                    <Button size="small" onClick={() => void loadResult()}>
                      {intl.formatMessage({ id: 'projects.regression.retryRead' })}
                    </Button>
                  }
                />
              ) : (
                <>
                  <Typography.Text strong>{intl.formatMessage({ id: 'projects.regression.neverRunTitle' })}</Typography.Text>
                  <Typography.Text type="secondary">
                    {intl.formatMessage({ id: 'projects.regression.neverRunDesc' })}
                  </Typography.Text>
                </>
              )}
              {awaitingStart ? <RunningProgressView waiting /> : null}
              {pollFailBanner}
              <div style={{ textAlign: 'right' }}>
                {/* 交叉 pending 门控（code-review item f80503ee8385）：任一回归
                    动作在飞即禁用，对齐 overviewActions 三键 anyPending 与
                    handleTrigger 守卫口径，避免点击被守卫静默吞掉无反馈 */}
                <Button
                  type="primary"
                  loading={triggering}
                  disabled={awaitingStart || fixPending || issuesTriggering}
                  onClick={() => void handleTrigger()}
                >
                  {intl.formatMessage({ id: triggerBtnLabel(false, awaitingStart) })}
                </Button>
              </div>
            </>
          )}
        </Space>
      </Card>
    );
  }

  if (status === 'parse_error') {
    return (
      <Card variant="borderless" styles={facetCardStyles(isMobile)}>
        <Space direction="vertical" style={{ width: '100%' }} size={16}>
          <Typography.Text strong>{intl.formatMessage({ id: 'projects.regression.parseErrorTitle' })}</Typography.Text>
          <Typography.Text type="secondary">
            {snapshot?.reason || intl.formatMessage({ id: 'projects.regression.parseErrorFallback' })}
          </Typography.Text>
          {running ? <RunningProgressView progress={snapshot?.progress} /> : null}
          {pollFailBanner}
          {awaitingStart ? <RunningProgressView waiting /> : null}
          <div style={{ textAlign: 'right' }}>
            {/* 交叉 pending 门控（code-review item f80503ee8385）：任一回归
                动作在飞即禁用，对齐 overviewActions 三键 anyPending 与
                handleTrigger 守卫口径，避免点击被守卫静默吞掉无反馈 */}
            <Button
              type="primary"
              loading={triggering}
              disabled={running || awaitingStart || fixPending || issuesTriggering}
              onClick={() => void handleTrigger()}
            >
              {intl.formatMessage({ id: triggerBtnLabel(running, awaitingStart) })}
            </Button>
          </div>
        </Space>
      </Card>
    );
  }

  // 全绿 / 失败 / 超时：概览卡片 + （异常时）结果表
  const hasIssues =
    status !== 'passed' ||
    (snapshot?.failures?.length ?? 0) > 0 ||
    (snapshot?.long_tests?.length ?? 0) > 0;

  // 按钮行（自动修复/定向子集/全量）收拢在 overviewActions 纯渲染单元
  // （add-regression-issues-rerun 5.2）：可用性判定随行内聚，组件内不再
  // 重复展开

  const columns: ColumnsType<CaseRow> = isMobile
    ? [
        // <768 窄屏：单列堆叠卡——用例名（换行）、文件:行（换行）、分类 Tag +
        // 耗时同行。表格布局机制（tableLayout=fixed + 100% 宽）不变，四列
        // 内容的 min-content 出界问题随「改为堆叠」消除；分页/空态/行键
        // 仍由同一张 Table 承载。
        {
          title: intl.formatMessage({ id: 'projects.regression.colCase' }),
          key: 'case',
          render: (_: unknown, rec) => (
            <Space direction="vertical" size={4} style={{ width: '100%' }}>
              <Typography.Text style={{ wordBreak: 'break-all' }}>{rec.name}</Typography.Text>
              {rec.file ? (
                <Typography.Text code type="secondary" style={{ fontSize: 12, wordBreak: 'break-all' }}>
                  {rec.line > 0 ? `${rec.file}:${rec.line}` : rec.file}
                </Typography.Text>
              ) : null}
              <Space size={8}>
                <Tag color={kindColor(rec.kind)} style={{ marginInlineEnd: 0 }}>
                  {kindLabel(rec.kind)}
                </Tag>
                {/* 耗时口径对齐概览 fmtDuration（code-review item 1cc6e8c1c34f） */}
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  {fmtDuration(rec.time) || '—'}
                </Typography.Text>
              </Space>
            </Space>
          ),
        },
      ]
    : [
        {
          title: intl.formatMessage({ id: 'projects.regression.colName' }),
          dataIndex: 'name',
          key: 'name',
          ellipsis: true,
        },
        {
          title: intl.formatMessage({ id: 'projects.regression.colLoc' }),
          key: 'loc',
          // 用例名列过宽：文件:行固定占表宽 30%（配 tableLayout=fixed，用例名吃剩余）
          width: '30%',
          render: (_: unknown, rec) => {
            if (!rec.file) return '—';
            const loc = rec.line > 0 ? `${rec.file}:${rec.line}` : rec.file;
            return (
              <Typography.Text code style={{ fontSize: 12 }} ellipsis={{ tooltip: loc }}>
                {loc}
              </Typography.Text>
            );
          },
        },
        {
          title: intl.formatMessage({ id: 'projects.regression.colTime' }),
          dataIndex: 'time',
          key: 'time',
          width: 100,
          // 判空收敛进 fmtDuration（内部逐值显式比较，code-review item
          // 30024ba4279f）；参数类型对齐 CaseRow.time（number | null，整体超时
          // 伪行可为 null，item ffd13522bd1a），避免误导后续维护者按非空使用。
          // 展示口径对齐概览 fmtDuration（code-review item 1cc6e8c1c34f），
          // 空值回退 '—'
          render: (t: number | null | undefined) => fmtDuration(t) || '—',
        },
        {
          title: intl.formatMessage({ id: 'projects.regression.colKind' }),
          dataIndex: 'kind',
          key: 'kind',
          width: 100,
          render: (kind: string) => (
            <Tag color={kindColor(kind)}>{kindLabel(kind)}</Tag>
          ),
        },
      ];

  // 显式收窄（code-review item ecb6bc3c0979）：snapshot 为 null 时 status 必为
  // 'never_run' 已在上文早退，此处用类型检查固化该不变量，替代对早退链的
  // 非空断言隐式耦合
  if (snapshot === null) return null;
  const rows = buildRows(snapshot, intl.formatMessage({ id: 'projects.regression.timeoutPseudoRow' }));

  return (
    <Card variant="borderless" styles={facetCardStyles(isMobile)}>
      {/* 概览卡片（spec「全绿概览」Scenario）：测试路径 / 用例总数 / 通过数 /
          执行时间 / 总耗时 */}
      <Card
        size="small"
        style={{ marginBottom: 12, background: token.colorFillQuaternary }}
      >
        <Space direction="vertical" size={8} style={{ width: '100%' }}>
          {running ? (
            <Space direction="vertical" size={4} style={{ width: '100%' }}>
              <Space>
                <Tag color="processing">{intl.formatMessage({ id: 'projects.regression.runningTag' })}</Tag>
                <Typography.Text strong>{intl.formatMessage({ id: 'projects.regression.runningTitle' })}</Typography.Text>
              </Space>
              <RunningProgressView progress={snapshot?.progress} />
              {pollFailBanner}
            </Space>
          ) : (
            statusTagRow(snapshot)
          )}
          {/* 子集快照口径说明：防子集计数被误读为全量（用例总数按子集口径，
              单快照覆盖语义，再跑全量即恢复） */}
          {subsetScopeNote(snapshot) ? (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              {intl.formatMessage({ id: subsetScopeNote(snapshot) })}
            </Typography.Text>
          ) : null}
          <Descriptions
            className="regression-overview-desc"
            size="small"
            column={{ xs: 1, sm: 2, md: 3 }}
            items={[
              {
                key: 'cmd',
                label: intl.formatMessage({ id: 'projects.regression.labelCmd' }),
                children: (
                  <Typography.Text code style={{ fontSize: 12 }} ellipsis={{ tooltip: snapshot?.cmd }}>
                    {snapshot?.cmd || '—'}
                  </Typography.Text>
                ),
              },
              {
                key: 'total',
                label: intl.formatMessage({ id: 'projects.regression.labelTotal' }),
                children: `${snapshot?.total ?? 0}`,
              },
              {
                key: 'passed',
                label: intl.formatMessage({ id: 'projects.regression.labelPassed' }),
                children: `${snapshot?.passed ?? 0}`,
              },
              {
                key: 'failed',
                label: intl.formatMessage({ id: 'projects.regression.labelFailedErrors' }),
                children: `${(snapshot?.failed ?? 0) + (snapshot?.errors ?? 0)}`,
              },
              {
                key: 'skipped',
                label: intl.formatMessage({ id: 'projects.regression.labelSkipped' }),
                children: `${snapshot?.skipped ?? 0}`,
              },
              {
                key: 'time',
                label: intl.formatMessage({ id: 'projects.regression.labelStartedAt' }),
                children: fmtDateTime(snapshot?.started_at),
              },
              {
                key: 'duration',
                label: intl.formatMessage({ id: 'projects.regression.labelDuration' }),
                children: fmtDuration(snapshot?.duration_seconds) || '—',
              },
              {
                key: 'threshold',
                label: intl.formatMessage({ id: 'projects.regression.labelThreshold' }),
                children: `${snapshot?.long_test_threshold_seconds ?? DEFAULT_LONG_TEST_THRESHOLD_SECONDS}s`,
              },
            ]}
          />
          {status === 'timeout' && snapshot?.reason ? (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              {intl.formatMessage({ id: 'projects.regression.reasonLabel' }, { reason: snapshot.reason })}
            </Typography.Text>
          ) : null}
          {/* 超时详情区（code-review item 72c04148d4c9）：原始命令输出不再冒充
              结果表的「文件:行」值，落此独立展示（默认折叠 4 行可展开） */}
          {status === 'timeout' && snapshot?.output ? (
            <Typography.Paragraph
              type="secondary"
              style={{ fontSize: 12, marginBottom: 0, whiteSpace: 'pre-wrap' }}
              ellipsis={{ rows: 4, expandable: true, symbol: intl.formatMessage({ id: 'projects.regression.expand' }) }}
            >
              {intl.formatMessage({ id: 'projects.regression.outputLabel' }, { output: snapshot.output })}
            </Typography.Paragraph>
          ) : null}
          {awaitingStart && !running ? <RunningProgressView waiting /> : null}
          {/* 非 running 分支的止损痕迹（930374e7cd32）：等待启动窗口失败时等待
              条仍在、无 running 分支可挂 banner，在此展示；running 场景由上方
              running 分支内既有渲染位承载，避免双份 */}
          {!running ? pollFailBanner : null}
          {overviewActions({
            snapshot,
            running,
            awaitingStart,
            triggering,
            issuesTriggering,
            fixPending,
            mobile: isMobile,
            onFix: () => void handleFix(),
            onTriggerIssues: () => void handleTriggerIssues(),
            onTrigger: () => void handleTrigger(),
          })}
        </Space>
      </Card>

      {/* 异常态结果表（spec「失败/超时/长耗时用例表」Scenario）：概览之下列出
          失败/错误/超时/长耗时用例；全绿且无长耗时用例时不渲染表格 */}
      {hasIssues && rows.length > 0 ? (
        <Table
          className="regression-result-table"
          rowKey="key"
          dataSource={rows}
          columns={columns}
          tableLayout="fixed"
          size="small"
          pagination={{
            pageSize: RESULT_PAGE_SIZE,
            showSizeChanger: false,
            hideOnSinglePage: true,
          }}
          locale={{ emptyText: intl.formatMessage({ id: 'projects.regression.emptyText' }) }}
        />
      ) : null}
    </Card>
  );
}
