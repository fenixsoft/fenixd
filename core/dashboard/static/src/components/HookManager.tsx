// 文案经 useIntl/intlText（i18n 修复轮 batch-G：本文件静态中文文案迁 i18n 目录）
/**
 * HookManager — 共享 hook 管理组件（add-spec-hooks）。
 *
 * 功能：
 *  1. hook 列表（含可选来源列「全局/本 spec」、启停 Switch）
 *  2. 新增/编辑 Modal（事件多选 Select、动作下拉、按动作类型显隐参数
 *     url / command / message / timeout_seconds / target）
 *  3. 最近执行记录列表（时间 / 动作 / 结果 Tag / 耗时 / 摘要）
 *
 * 本组件不直接调用 API——通过 props 管理数据，由页面（设置页 / spec 详情页）
 * 统一读写 config hooks 段，避免跨组件状态碎片。
 */

import { DeleteOutlined, EditOutlined } from '@ant-design/icons';
import {
  App, Button, Form, Input, InputNumber, List, Modal, Popconfirm, Select, Space, Spin, Switch, Table, Tag, Tooltip, Typography,
} from 'antd';
import dayjs from 'dayjs';
import { useCallback, useEffect, useState, useMemo } from 'react';
import { useIntl } from '@umijs/max';
import { intlText } from '@/utils/intlText';
import { useIsMobile } from '@/hooks/useIsMobile';
import { HOOK_ACTION_LABELS } from '@/services/dashboard';
import type { HookAction, HookAuditRecord, HookConfig } from '@/services/dashboard';

const { Text, Title } = Typography;

const ALL_EVENTS: string[] = [
  'drafted', 'ready', 'reviewing', 'implementing', 'implemented',
  'testing', 'verified', 'bug-found', 'blocked', 'done', 'pushed',
];

// 事件展示名：getter 对象化（batch-A HOOK_ACTION_LABELS 先例）——访问期翻译，
// 禁模块顶层求值；事件名与 SPEC 状态同名，直接复用 services.status.*，
// 仅项目级伪事件 all-done 为 HookManager 专属新键。
const EVENT_LABELS: Record<string, string> = Object.setPrototypeOf(
  {
    get drafted() { return intlText('services.status.drafted'); },
    get ready() { return intlText('services.status.ready'); },
    // add-spec-review-gate D1：reviewing 状态可被 hook 订阅（状态 diff 驱动）
    get reviewing() { return intlText('services.status.reviewing'); },
    get implementing() { return intlText('services.status.implementing'); },
    get implemented() { return intlText('services.status.implemented'); },
    get testing() { return intlText('services.status.testing'); },
    get verified() { return intlText('services.status.verified'); },
    get 'bug-found'() { return intlText('services.status.bugFound'); },
    get blocked() { return intlText('services.status.blocked'); },
    get done() { return intlText('services.status.done'); },
    get pushed() { return intlText('services.status.pushed'); },
    // 项目级伪事件（fix-hook-all-specs-done）：全部 SPEC 均处 done/pushed 终态时触发，
    // 仅全局作用域（HookManager allowProjectEvent）可选，spec 级订阅被后端忽略
    get 'all-done'() { return intlText('components.hookManager.event.allDone'); },
  },
  null,
);
// null 原型（code-review item b4bb4f0533b5）：events 来自持久化 config（可被
// 手改/损坏），消费侧（本文件多处）以裸 `EVENT_LABELS[ev] || ev` 取值，值恰为
// 'constructor'/'toString' 等继承键名时会命中 Object 原型函数（真值）绕过
// `|| ev` 回退，函数对象入 React 子节点渲染即崩。断原型链使继承键名恒得
// undefined、落入原样回退；自有 getter 取值不受影响。口径同 services/
// dashboard.ts HOOK_ACTION_LABELS（item 9871b17fa164）。

const AUDIT_STATUS_COLORS: Record<string, string> = {
  success: 'green',
  failure: 'red',
  noop: 'blue',
  skipped: 'default',
};

// 审计结果展示名（getter 访问期翻译）：success/failure 复用 common.status.*，
// noop/skipped 为审计专属。
const AUDIT_STATUS_LABELS: Record<string, string> = Object.setPrototypeOf(
  {
    get success() { return intlText('common.status.success'); },
    get failure() { return intlText('common.status.failed'); },
    get noop() { return intlText('components.hookManager.auditNoop'); },
    get skipped() { return intlText('components.hookManager.auditSkipped'); },
  },
  null,
);
// null 原型（code-review item b4bb4f0533b5）：audit status 来自后端审计记录，
// 消费侧以裸 `AUDIT_STATUS_LABELS[s] || s` 取值，同 EVENT_LABELS 断原型链口径
// （防继承键名命中 Object 原型函数绕过回退）。

// 碰撞防护（code-review item b5e257b67e9e）：纯 Math.random 6 字符无唯一性
// 保证，id 碰撞后果是 React key 告警与渲染复用异常；改用「时间戳 + 会话内
// 单调计数器」保证确定唯一。不用 crypto.randomUUID——非安全上下文（http
// 访问 dashboard）下不可用，会直接抛错。
let shortIdSeq = 0;
function shortId(): string {
  return `h-${Date.now().toString(36)}-${(shortIdSeq += 1).toString(36)}`;
}

function paramSummary(h: HookConfig): string {
  switch (h.action) {
    case 'webhook': return h.url || '';
    case 'shell': return h.command || '';
    case 'commit':
    case 'commit-push': return h.message || '';
    case 'restart-dashboard': return h.target || '';
    default: return '';
  }
}

// 审计记录时间格式化单源（code-review item 63ae10b45cd9）：移动端 List 与桌面
// Table ts 列共用，防格式/占位口径单边漂移。dayjs 解析失败不抛异常而是返回
// Invalid Date，须显式判 isValid，失败兜底原文。
function formatAuditTime(ts: string): string {
  const d = dayjs(ts);
  return d.isValid() ? d.format('YYYY-MM-DD HH:mm:ss') : ts;
}

// 动作→消费参数白名单（code-review item 65e012b8404d）：Modal 内按动作条件
// 渲染的参数字段（antd Form.Item 缺省 preserve=true）卸载后值仍留在 form
// store，validateFields 会把旧动作的参数一并带出（如 webhook 改 commit 后
// 落盘残留 url/timeout_seconds，后端 validate_hook_entry 不拒绝动作外多余键）。
// 提交时按本表白名单收敛，非本动作消费的键不写入 entry（字段-动作对应与
// 后端 validate_hook_entry 口径一致）
const ACTION_PARAM_KEYS: Record<string, string[]> = {
  webhook: ['url', 'timeout_seconds'],
  shell: ['command', 'timeout_seconds'],
  commit: ['message'],
  'commit-push': ['message'],
  push: [],
  'restart-daemon': [],
  'restart-dashboard': ['target'],
};

// Modal 表单初值快照类型（code-review item eaa392cfc2db）：打开瞬间定格的可编辑
// 字段集合，不含 id——id 在提交时按 editIdx/存量补发决定（item 8e6f2324f94c）
type HookFormDraft = Partial<HookConfig>;

// ── Props ──────────────────────────────────────────────────────────

export interface HookManagerProps {
  /** 被管理作用域的 hooks（settings 传 hooks.global；spec 传 hooks.specs[spec]） */
  hooks: HookConfig[];
  /** 保存回调：传入更新后的列表（由页面 patch config.hooks 再调 saveConfig） */
  onSave: (next: HookConfig[]) => Promise<void> | void;
  saving?: boolean;
  /** 生效合并视图（可选，来源标注列）——spec 详情页传入；含此 prop 时额外渲染合并表 */
  effective?: Array<{ hook: HookConfig; source: 'global' | 'spec' }>;
  /** 最近执行记录（spec 面板已按 spec 过滤；全局面板跨 spec） */
  audit: HookAuditRecord[];
  auditLoading?: boolean;
  /** 是否隐藏生效合并视图（settings 全局面板无需） */
  hideEffective?: boolean;
  /** 终态只读：禁用所有编辑/删除操作，隐藏新增按钮 */
  readOnly?: boolean;
  /** 是否开放项目级伪事件 all-done（fix-hook-all-specs-done）：仅全局面板为 true */
  allowProjectEvent?: boolean;
}

// ── 组件 ──────────────────────────────────────────────────────────

export default function HookManager({
  hooks,
  onSave,
  saving,
  effective,
  audit,
  auditLoading,
  hideEffective,
  readOnly,
  allowProjectEvent,
}: HookManagerProps) {
  const [editIdx, setEditIdx] = useState<number | null>(null);
  const [modalOpen, setModalOpen] = useState(false);
  // Modal 初值快照（code-review item eaa392cfc2db）：打开瞬间定格，编辑期间不随
  // hooks prop 刷新回灌——effect 不追踪 hooks 引用，父级保存往返/重取配置不会
  // 覆盖用户正在编辑的内容
  const [draft, setDraft] = useState<HookFormDraft | null>(null);
  // Modal 提交本地 pending（code-review item 336b12c207dc）：confirmLoading 只在
  // 父组件 saving 回写后才生效，点击到回写之间存在窗口，双击保存会以同一份 hooks
  // prop 各自计算 next 调两次 onSave，落盘两条内容相同的 hook。本地状态在提交
  // 入口同步置位闸门，不依赖父组件回写时机（React 离散事件间必先 flush 渲染）
  const [submitting, setSubmitting] = useState(false);
  const [form] = Form.useForm();
  const { message } = App.useApp();
  const isMobile = useIsMobile();
  const intl = useIntl();

  const editingAction = Form.useWatch('action', form);

  // 保存窗口并发门控（code-review item 00869eda38f3）：启停/删除/编辑新增都从
  // hooks prop 同步算 next 再交 onSave 异步落盘，saving 期间父组件尚未回写
  // hooks prop，此窗口内再操作会基于旧列表计算、后落盘者整体覆盖丢失前一笔
  // （快速停用两行/连删两行）。落盘期间禁用全部变更入口——两个调用方的
  // saving 均贯穿保存全程（HTTP 往返 + config 回写同批完成），门控无隙
  // （对齐 QualityTab ignorePending 门控模式）。
  const opLocked = readOnly || !!saving;

  // 初值注入时机（code-review item eaa392cfc2db）：Modal destroyOnHidden 下关闭
  // 期间表单未挂载，此前在 setModalOpen(true) 之前对未连接的 form 实例调用
  // resetFields/setFieldsValue，依赖 rc-field-form「值先入 store、字段挂载后再
  // 拾取」的内部行为（开发态触发 Instance created by `useForm` is not connected
  // 告警）。改为 Modal 打开后注入：open 置真与 Modal 内容挂载属同一次 commit，
  // effect 执行时字段实体已注册，form 实例必已连接。
  useEffect(() => {
    if (!modalOpen || !draft) return;
    if (editIdx === null) form.resetFields();
    form.setFieldsValue(draft);
  }, [modalOpen, draft, editIdx, form]);

  const handleAdd = () => {
    setEditIdx(null);
    setDraft({ enabled: true, events: [], action: 'commit' });
    setModalOpen(true);
  };

  // 事件处理 useCallback 化（code-review item 0383473dd260）：columns 的
  // useMemo 闭包捕获这三个函数——不固定引用并列入依赖时，父组件更新 onSave
  // 引用而 hooks 未变会导致表格按钮持有旧 onSave 闭包（写入过期 props）。
  const handleEdit = useCallback(
    (idx: number) => {
      setEditIdx(idx);
      const h = hooks[idx];
      // 越界兜底（code-review item fd5e78bfac49）：hooks prop 收缩窗口内点击编辑
      // 会命中已不存在的下标，不设防则 TypeError 抛到 React 事件层且无任何反馈
      // （口径对齐 handleSubmit catch 对 editIdx 越界的处理）
      if (!h) return;
      setDraft({
        events: h.events,
        action: h.action,
        enabled: h.enabled !== false,
        url: h.url || '',
        command: h.command || '',
        message: h.message || '',
        timeout_seconds: h.timeout_seconds,
        target: h.target || '',
      });
      setModalOpen(true);
    },
    [hooks],
  );

  // 删除/启停与 handleSubmit 同款错误口径（code-review item c31395922dc3）：
  // 同步调用丢弃 Promise 时保存失败无任何反馈且可能 unhandled rejection；
  // 组件内无本地乐观更新（hooks 由父组件回写），失败仅补错误提示即可
  const handleDelete = useCallback(
    async (idx: number) => {
      const next = hooks.filter((_, i) => i !== idx);
      try {
        await onSave(next);
      } catch (e) {
        message.error(intl.formatMessage({ id: 'components.hookManager.saveFailed' }, { error: e instanceof Error ? e.message : String(e) }));
      }
    },
    [hooks, onSave, message, intl],
  );

  const handleToggle = useCallback(
    async (idx: number, checked: boolean) => {
      const next = hooks.map((h, i) => (i === idx ? { ...h, enabled: checked } : h));
      try {
        await onSave(next);
      } catch (e) {
        message.error(intl.formatMessage({ id: 'components.hookManager.saveFailed' }, { error: e instanceof Error ? e.message : String(e) }));
      }
    },
    [hooks, onSave, message, intl],
  );

  const handleSubmit = () => {
    // 防重复提交门控（code-review item 336b12c207dc）：首次提交立即置位，
    // 窗口内的再次 onOk 直接丢弃
    if (submitting) return;
    // 保存窗口并发门控（对齐 opLocked 与 onCancel/maskClosable 的守卫口径）：
    // 父级 saving 期间 hooks prop 尚未回写，此窗口内的 onOk 会基于旧列表
    // 计算 next 整体覆盖丢失前一笔保存
    if (saving) return;
    setSubmitting(true);
    form.validateFields().then(async (values) => {
      // 编辑目标越界兜底（code-review item eb7f14194f39）：Modal 打开期间 hooks
      // prop 收缩时 editIdx 可能已指向不存在的下标，此时是数据已被外部删除而非
      // 保存失败——直接关闭 Modal 并给出准确提示，避免笼统的「保存失败」文案
      // （口径对齐 handleEdit 的越界兜底）
      if (editIdx !== null && !hooks[editIdx]) {
        setModalOpen(false);
        message.warning(intl.formatMessage({ id: 'components.hookManager.hookDeletedWarning' }));
        setSubmitting(false);
        return;
      }
      // 白名单收敛（ACTION_PARAM_KEYS，code-review item 65e012b8404d）：动作
      // 切换后残留 form store 的旧参数不写入 entry
      const allowed = ACTION_PARAM_KEYS[values.action] ?? [];
      const entry: HookConfig = {
        // 编辑路径保留未在表单暴露的存量可选字段（code-review item 48b59607539e）：
        // 后端 validate_hook_entry 对 commit/commit-push 额外接受可选 paths（git
        // pathspec，缺省仅 DEFAULT_COMMIT_PATHS 收口产物），该键不在表单白名单——
        // 重建 entry 时先浅拷贝原条目承接此类键，再以下方表单值覆盖（表单管理的
        // 键恒写入、含被收敛为 undefined 的键，ACTION_PARAM_KEYS 收敛语义不变）
        ...(editIdx !== null ? hooks[editIdx] : null),
        // 存量无 id 条目补发（code-review item 8e6f2324f94c）：id 缺失时不再写成
        // 显式 undefined（判缺失口径与表格 key 的 `h.id || 'idx'` 一致），保持
        // id 字段语义恒为确定唯一
        id: editIdx !== null ? (hooks[editIdx].id || shortId()) : shortId(),
        enabled: values.enabled !== false,
        events: values.events,
        action: values.action,
        url: (allowed.includes('url') && values.url) || undefined,
        command: (allowed.includes('command') && values.command) || undefined,
        message: (allowed.includes('message') && values.message) || undefined,
        timeout_seconds: (allowed.includes('timeout_seconds') && values.timeout_seconds) || undefined,
        target: (allowed.includes('target') && values.target) || undefined,
        // item 710498523338: paths 为 commit/commit-push 专属可选键（git pathspec，
        // 不在表单白名单 ACTION_PARAM_KEYS，仅随上方 spread 承接存量条目）——
        // 动作切到其他动作后该键会陈旧残留并随配置持久化（后端 validate_hook_entry
        // 不拒绝动作外多余键），paramSummary 也不展示、用户无感知渠道。按动作
        // 显式收敛：仅 commit/commit-push 透传存量 paths，其余动作置 undefined
        // 剔除，维持「非本动作消费的键不写入 entry」白名单不变量
        paths:
          editIdx !== null && (values.action === 'commit' || values.action === 'commit-push')
            ? hooks[editIdx].paths
            : undefined,
      };
      let next: HookConfig[];
      if (editIdx !== null) {
        next = hooks.map((h, i) => (i === editIdx ? entry : h));
      } else {
        next = [...hooks, entry];
      }
      // 等 onSave 完成再关 Modal（code-review item aae592c70283）：destroyOnHidden
      // + preserve=false 下提前关闭会销毁表单丢用户编辑内容；失败保持打开可重试
      try {
        await onSave(next);
        setModalOpen(false);
      } catch (e) {
        message.error(intl.formatMessage({ id: 'components.hookManager.saveFailed' }, { error: e instanceof Error ? e.message : String(e) }));
      } finally {
        // 落盘成功或失败都解除门控（失败保持 Modal 打开可重试）
        setSubmitting(false);
      }
    })
    .catch((e) => {
      setSubmitting(false);
      // 校验不通过时 validateFields 会 reject（带 errorFields 属性，错误已由表单字段提示），
      // 静默吞掉避免 unhandled rejection；其余为 .then 回调内的运行时异常（如弹窗打开期间
      // hooks prop 收缩致 editIdx 越界），不能同路静默——补日志并给出保存失败提示（口径对齐 handleDelete/handleToggle）
      if (e && typeof e === 'object' && 'errorFields' in e) return;
      console.error('[HookManager] 保存 hook 失败', e);
      message.error(intl.formatMessage({ id: 'components.hookManager.saveFailed' }, { error: e instanceof Error ? e.message : String(e) }));
    });
  };

  // ── 列表表格列 ──────────────────────────────────────────────────

  const columns = useMemo(() => {
    const cols = [
      {
        title: intl.formatMessage({ id: 'components.hookManager.labelEvents' }),
        dataIndex: 'events',
        key: 'events',
        width: '18.6%',
        render: (events: string[]) => (
          <Space wrap size={4}>
            {events.map((ev) => (
              <Tag key={ev} color="blue">
                {EVENT_LABELS[ev] || ev}
              </Tag>
            ))}
          </Space>
        ),
      },
      {
        title: intl.formatMessage({ id: 'components.hookManager.labelAction' }),
        dataIndex: 'action',
        key: 'action',
        width: '41.3%',
        render: (a: HookAction | string) => HOOK_ACTION_LABELS[a as HookAction] || a,
      },
      {
        title: intl.formatMessage({ id: 'components.hookManager.labelParams' }),
        key: 'param',
        width: '25.6%',
        // 换行渲染（对齐执行记录摘要列口径）：ellipsis+maxWidth 会截断长
        // webhook URL/command；配合 tableLayout fixed 定宽，超宽文本换行展示
        render: (_: unknown, record: HookConfig) => (
          <Text
            type="secondary"
            style={{ display: 'block', whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}
          >
            {paramSummary(record)}
          </Text>
        ),
      },
      {
        title: intl.formatMessage({ id: 'components.hookManager.labelToggle' }),
        dataIndex: 'enabled',
        key: 'enabled',
        width: '6.8%',
        render: (_: unknown, __: HookConfig, idx: number) => (
          <Switch
            size="small"
            disabled={opLocked}
            checked={hooks[idx].enabled !== false}
            onChange={(checked) => handleToggle(idx, checked)}
          />
        ),
      },
      {
        title: intl.formatMessage({ id: 'components.hookManager.labelActions' }),
        key: 'actions',
        width: '7.6%',
        // 终态只读（与移动端口径一致）：隐藏编辑/删除，仅留禁用的启停 Switch
        render: (_: unknown, __: HookConfig, idx: number) => (
          readOnly ? null : (
            <Space size={4}>
              <Tooltip title={intl.formatMessage({ id: 'common.edit' })}>
                <Button type="link" size="small" icon={<EditOutlined />} disabled={opLocked} onClick={() => handleEdit(idx)} />
              </Tooltip>
              <Popconfirm
                title={intl.formatMessage({ id: 'components.hookManager.confirmDelete' })}
                onConfirm={() => handleDelete(idx)}
                okText={intl.formatMessage({ id: 'common.delete' })}
                cancelText={intl.formatMessage({ id: 'common.cancel' })}
              >
                <Button type="link" size="small" danger icon={<DeleteOutlined />} disabled={opLocked} />
              </Popconfirm>
            </Space>
          )
        ),
      },
    ];
    return cols;
  }, [hooks, handleToggle, handleEdit, handleDelete, readOnly, opLocked, intl]);

  // ── 生效合并表格列（仅 spec 详情页）────────────────────────────
  // 列宽口径：事件列实测 732px 收缩为 1/4（183）；腾出的宽度连同动作列
  // 原有宽度由动作列与参数列等宽平分（各 360），固定列总宽守恒。
  // 与主表格 columns 同口径 memo 化（item de988bb5e41f）：列定义仅依赖 intl 与
  // 模块级 getter 表（EVENT_LABELS/HOOK_ACTION_LABELS/paramSummary）
  const effectiveColumns = useMemo(() => [
    {
      title: intl.formatMessage({ id: 'components.hookManager.labelSource' }),
      dataIndex: 'source',
      key: 'source',
      width: 80,
      render: (s: string) => (
        <Tag color={s === 'global' ? 'orange' : 'purple'}>
          {s === 'global'
            ? intl.formatMessage({ id: 'components.hookManager.scopeGlobal' })
            : intl.formatMessage({ id: 'components.hookManager.scopeSpec' })}
        </Tag>
      ),
    },
    {
      title: intl.formatMessage({ id: 'components.hookManager.labelEvents' }),
      dataIndex: 'hook.events',
      key: 'events',
      width: 183,
      render: (_: unknown, r: { hook: HookConfig }) => (
        <Space wrap size={4}>
          {r.hook.events.map((ev) => (
            <Tag key={ev} color="blue">
              {EVENT_LABELS[ev] || ev}
            </Tag>
          ))}
        </Space>
      ),
    },
    {
      title: intl.formatMessage({ id: 'components.hookManager.labelAction' }),
      dataIndex: 'hook.action',
      key: 'action',
      width: 360,
      render: (_: unknown, r: { hook: HookConfig }) => HOOK_ACTION_LABELS[r.hook.action as HookAction] || r.hook.action,
    },
    {
      title: intl.formatMessage({ id: 'components.hookManager.labelParams' }),
      key: 'param',
      width: 360,
      // 换行渲染对齐主表格参数列口径：ellipsis+maxWidth 会截断长 webhook
      // URL/command 且无 tooltip，用户无法查看完整参数
      render: (_: unknown, r: { hook: HookConfig }) => (
        <Text
          type="secondary"
          style={{ display: 'block', whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}
        >
          {paramSummary(r.hook)}
        </Text>
      ),
    },
    {
      title: intl.formatMessage({ id: 'components.hookManager.labelStatus' }),
      key: 'enabled',
      width: 72,
      render: (_: unknown, r: { hook: HookConfig }) => (
        <Tag color={r.hook.enabled !== false ? 'green' : 'default'}>
          {r.hook.enabled !== false
            ? intl.formatMessage({ id: 'components.hookManager.enabled' })
            : intl.formatMessage({ id: 'components.hookManager.disabled' })}
        </Tag>
      ),
    },
  ], [intl]);

  // ── 最近执行记录表格列（桌面端）──────────────────────────────
  // 与主表格 columns/effectiveColumns 同口径 memo 化（item e4958d3d0aed）：
  // 列定义仅依赖 intl 与模块级常量/getter 表（formatAuditTime/
  // HOOK_ACTION_LABELS/AUDIT_STATUS_COLORS/AUDIT_STATUS_LABELS）；
  // 列宽百分比分配口径见表格使用处注释
  const auditColumns = useMemo(() => [
    {
      title: intl.formatMessage({ id: 'components.hookManager.colTime' }),
      dataIndex: 'ts',
      key: 'ts',
      width: '12%',
      render: (ts: string) => formatAuditTime(ts),
    },
    { title: 'SPEC', dataIndex: 'spec', key: 'spec', width: '18%' },
    {
      title: intl.formatMessage({ id: 'components.hookManager.labelAction' }),
      dataIndex: 'action',
      key: 'action',
      width: '12%',
      render: (a: string) => HOOK_ACTION_LABELS[a as HookAction] || a,
    },
    {
      title: intl.formatMessage({ id: 'components.hookManager.colResult' }),
      dataIndex: 'status',
      key: 'status',
      width: '5%',
      render: (s: string) => (
        <Tag color={AUDIT_STATUS_COLORS[s] || 'default'}>
          {AUDIT_STATUS_LABELS[s] || s}
        </Tag>
      ),
    },
    {
      title: intl.formatMessage({ id: 'components.hookManager.colDuration' }),
      dataIndex: 'duration_ms',
      key: 'duration_ms',
      width: '5%',
      render: (ms: number) => ms != null ? `${ms}ms` : '—',
    },
    {
      title: intl.formatMessage({ id: 'components.hookManager.colSummary' }),
      dataIndex: 'detail',
      key: 'detail',
      width: '48%',
      // 换行渲染（与移动端视图口径一致）；列宽由 colgroup 百分比定，
      // 不再需要 maxWidth 钳制
      render: (d: string) => (
        <Text
          type="secondary"
          style={{ display: 'block', whiteSpace: 'pre-wrap', wordBreak: 'break-all' }}
        >
          {d || '—'}
        </Text>
      ),
    },
  ], [intl]);

  return (
    <div>
      {/* ── 生效合并视图（spec 详情页，含来源标注） ───────────── */}
      {!hideEffective && effective && effective.length > 0 && (
        <>
          <Title level={5} style={{ marginTop: 0 }}>{intl.formatMessage({ id: 'components.hookManager.effectiveTitle' })}</Title>
          {isMobile ? (
            <List
              dataSource={effective.map((e, i) => ({ ...e, key: i }))}
              pagination={false}
              size="small"
              renderItem={(item: { hook: HookConfig; source: 'global' | 'spec'; key: number }) => (
                <List.Item>
                  <div style={{ width: '100%', minWidth: 0 }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                      <Tag color={item.source === 'global' ? 'orange' : 'purple'}>
                        {item.source === 'global'
                          ? intl.formatMessage({ id: 'components.hookManager.scopeGlobal' })
                          : intl.formatMessage({ id: 'components.hookManager.scopeSpec' })}
                      </Tag>
                      <Space wrap size={4}>
                        {item.hook.events.map((ev) => (
                          <Tag key={ev} color="blue">{EVENT_LABELS[ev] || ev}</Tag>
                        ))}
                      </Space>
                    </div>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginTop: 4, flexWrap: 'wrap' }}>
                      <Text strong>{HOOK_ACTION_LABELS[item.hook.action as HookAction] || item.hook.action}</Text>
                      <Tag color={item.hook.enabled !== false ? 'green' : 'default'}>
                        {item.hook.enabled !== false
                          ? intl.formatMessage({ id: 'components.hookManager.enabled' })
                          : intl.formatMessage({ id: 'components.hookManager.disabled' })}
                      </Tag>
                    </div>
                    {paramSummary(item.hook) && (
                      <Text type="secondary" style={{ display: 'block', marginTop: 4, wordBreak: 'break-all' }}>
                        {paramSummary(item.hook)}
                      </Text>
                    )}
                  </div>
                </List.Item>
              )}
            />
          ) : (
            <Table
              dataSource={effective.map((e, i) => ({ ...e, key: i }))}
              columns={effectiveColumns}
              pagination={false}
              size="small"
              rowKey="key"
              tableLayout="fixed"
              scroll={{ x: 'max-content' }}
              style={{ marginBottom: 24 }}
            />
          )}
        </>
      )}

      {/* ── Hook CRUD 列表 ──────────────────────────────────── */}
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
        <Title level={5} style={{ marginTop: 0 }}>{intl.formatMessage({ id: 'components.hookManager.listTitle' })}</Title>
        {!readOnly && (
          <Button type="primary" onClick={handleAdd} disabled={opLocked}>
            {intl.formatMessage({ id: 'components.hookManager.addHook' })}
          </Button>
        )}
      </div>
      {hooks.length === 0 ? (
        <Text type="secondary">{intl.formatMessage({ id: 'components.hookManager.empty' })}</Text>
      ) : isMobile ? (
        <List
          // 直接携带原始下标 idx（code-review item b1b8c06516be）：按 id 反查在
          // 无 id/重复 id 的 hook 上会永远命中第一条，误操作错误条目
          dataSource={hooks.map((h, i) => ({ ...h, key: `${h.id || 'idx'}-${i}`, idx: i }))}
          pagination={false}
          size="small"
          renderItem={(item: HookConfig & { key: string | number; idx: number }) => {
            const realIdx = item.idx;
            return (
              <List.Item>
                <div style={{ width: '100%', minWidth: 0 }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                    <Space wrap size={4}>
                      {item.events.map((ev) => (
                        <Tag key={ev} color="blue">{EVENT_LABELS[ev] || ev}</Tag>
                      ))}
                    </Space>
                    <Switch
                      size="small"
                      disabled={opLocked}
                      checked={item.enabled !== false}
                      onChange={(checked) => handleToggle(realIdx, checked)}
                    />
                  </div>
                  <div style={{ marginTop: 4 }}>
                    <Text strong>{HOOK_ACTION_LABELS[item.action as HookAction] || item.action}</Text>
                  </div>
                  {paramSummary(item) && (
                    <Text type="secondary" style={{ display: 'block', marginTop: 4, wordBreak: 'break-all' }}>
                      {paramSummary(item)}
                    </Text>
                  )}
                  {!readOnly && (
                    <Space style={{ marginTop: 8 }}>
                      <Button type="link" size="small" icon={<EditOutlined />} disabled={opLocked} onClick={() => handleEdit(realIdx)}>
                        {intl.formatMessage({ id: 'common.edit' })}
                      </Button>
                      <Popconfirm
                        title={intl.formatMessage({ id: 'components.hookManager.confirmDelete' })}
                        onConfirm={() => handleDelete(realIdx)}
                        okText={intl.formatMessage({ id: 'common.delete' })}
                        cancelText={intl.formatMessage({ id: 'common.cancel' })}
                      >
                        <Button type="link" size="small" danger icon={<DeleteOutlined />} disabled={opLocked}>
                          {intl.formatMessage({ id: 'common.delete' })}
                        </Button>
                      </Popconfirm>
                    </Space>
                  )}
                  {readOnly && (
                    <Text type="secondary" style={{ display: 'block', marginTop: 8, fontSize: 12 }}>
                      {intl.formatMessage({ id: 'components.hookManager.readOnlyHint' })}
                    </Text>
                  )}
                </div>
              </List.Item>
            );
          }}
        />
      ) : (
        <Table
          dataSource={hooks.map((h, i) => ({ ...h, key: `${h.id || 'idx'}-${i}` }))}
          columns={columns}
          pagination={false}
          size="small"
          rowKey="key"
          tableLayout="fixed"
          // 不用 scroll max-content；tableLayout fixed + 全列百分比定宽
          // （事件 18.6 / 动作 41.3 / 参数 25.6 / 启停 6.8 / 操作 7.6，
          // 1440 实测基准：参数列收到原弹性的 60%，40% 按原宽比例给事件/动作），
          // 各列随容器等比伸缩，长 URL/command 在参数列内换行
        />
      )}

      {/* ── 新增/编辑 Modal ─────────────────────────────────── */}
      <Modal
        title={
          editIdx !== null
            ? intl.formatMessage({ id: 'components.hookManager.editHook' })
            : intl.formatMessage({ id: 'components.hookManager.addHook' })
        }
        open={modalOpen}
        onOk={handleSubmit}
        onCancel={() => {
          // 保存进行中拒绝关闭：onSave 请求继续落盘，弹窗被关会让用户误以为保存已取消
          if (submitting || saving) return;
          setModalOpen(false);
        }}
        // 保存中三路关闭一并禁掉（遮罩点击 / Esc / 取消按钮，见 onCancel 守卫）：
        // onSave 请求继续落盘，弹窗被关会让用户误以为保存已取消
        maskClosable={!submitting && !saving}
        keyboard={!submitting && !saving}
        okText={
          saving || submitting
            ? intl.formatMessage({ id: 'components.hookManager.saving' })
            : intl.formatMessage({ id: 'common.save' })
        }
        confirmLoading={saving || submitting}
        destroyOnHidden
        width={520}
      >
        <Form form={form} layout="vertical" preserve={false}>
          <Form.Item
            name="events"
            label={intl.formatMessage({ id: 'components.hookManager.form.events' })}
            rules={[{ required: true, message: intl.formatMessage({ id: 'components.hookManager.form.eventsRequired' }) }]}
          >
            <Select
              mode="multiple"
              placeholder={intl.formatMessage({ id: 'components.hookManager.form.eventPlaceholder' })}
              // 两种作用域都保留 all-done 选项：存量 spec 级 hook 可能已订阅该事件
              // （后端忽略但配置存在，须可辨认/可移除）；spec 级标 disabled 并注明
              options={[...ALL_EVENTS, 'all-done'].map((ev) => {
                const projectOnly = ev === 'all-done' && !allowProjectEvent;
                const baseLabel = intl.formatMessage(
                  { id: 'components.hookManager.form.eventOptionLabel' },
                  { label: EVENT_LABELS[ev] || ev, event: ev },
                );
                return {
                  value: ev,
                  label: projectOnly
                    ? baseLabel + intl.formatMessage({ id: 'components.hookManager.form.eventOptionSuffix' })
                    : baseLabel,
                  disabled: projectOnly,
                };
              })}
            />
          </Form.Item>
          <Form.Item name="action" label={intl.formatMessage({ id: 'components.hookManager.labelAction' })} rules={[{ required: true }]}>
            <Select
              options={Object.entries(HOOK_ACTION_LABELS).map(([k, v]) => ({ value: k, label: v }))}
            />
          </Form.Item>
          <Form.Item name="enabled" label={intl.formatMessage({ id: 'components.hookManager.enabled' })} valuePropName="checked">
            <Switch />
          </Form.Item>

          {/* ── 按动作类型显隐参数 ────────────────────────── */}
          {editingAction === 'webhook' && (
            <Form.Item
              name="url"
              label={intl.formatMessage({ id: 'components.hookManager.form.urlLabel' })}
              rules={[{ required: true, message: intl.formatMessage({ id: 'components.hookManager.form.urlRequired' }) }]}
            >
              <Input placeholder="https://example.com/hook" />
            </Form.Item>
          )}
          {editingAction === 'shell' && (
            <Form.Item
              name="command"
              label={intl.formatMessage({ id: 'components.hookManager.form.commandLabel' })}
              rules={[{ required: true, message: intl.formatMessage({ id: 'components.hookManager.form.commandRequired' }) }]}
            >
              <Input.TextArea placeholder="echo $FENIX_HOOK_EVENT > /tmp/hook.log" autoSize={{ minRows: 2, maxRows: 5 }} />
            </Form.Item>
          )}
          {(editingAction === 'commit' || editingAction === 'commit-push') && (
            <Form.Item
              name="message"
              label={intl.formatMessage({ id: 'components.hookManager.form.messageLabel' })}
              // {spec}/{event} 是展示给用户的模板变量说明（字面花括号），非 ICU 插值：
              // 显式传同值避免 formatMessage 缺参抛错（zh/en 渲染结果与迁移前逐字一致）
              extra={intl.formatMessage(
                { id: 'components.hookManager.form.messageExtra' },
                { spec: '{spec}', event: '{event}' },
              )}
            >
              <Input
                placeholder={intl.formatMessage(
                  { id: 'components.hookManager.form.messagePlaceholder' },
                  { spec: '{spec}', event: '{event}' },
                )}
              />
            </Form.Item>
          )}
          {(editingAction === 'shell' || editingAction === 'webhook') && (
            <Form.Item
              name="timeout_seconds"
              label={intl.formatMessage({ id: 'components.hookManager.form.timeoutLabel' })}
              extra={
                editingAction === 'webhook'
                  ? intl.formatMessage({ id: 'components.hookManager.form.timeoutExtraWebhook' })
                  : intl.formatMessage({ id: 'components.hookManager.form.timeoutExtraShell' })
              }
            >
              <InputNumber min={1} max={3600} style={{ width: '100%' }} addonAfter={intl.formatMessage({ id: 'components.hookManager.form.secondsUnit' })} />
            </Form.Item>
          )}
          {editingAction === 'restart-dashboard' && (
            <Form.Item
              name="target"
              label={intl.formatMessage({ id: 'components.hookManager.form.targetLabel' })}
              extra={intl.formatMessage({ id: 'components.hookManager.form.targetExtra' })}
            >
              <Input placeholder="fenix-dashboard" />
            </Form.Item>
          )}
        </Form>
      </Modal>

      {/* ── 最近执行记录 ──────────────────────────────────────── */}
      <Title level={5} style={{ marginTop: 24 }}>{intl.formatMessage({ id: 'components.hookManager.auditTitle' })}</Title>
      {auditLoading ? (
        <Spin size="small" style={{ marginTop: 8 }} />
      ) : audit.length === 0 ? (
        <Text type="secondary">{intl.formatMessage({ id: 'components.hookManager.auditEmpty' })}</Text>
      ) : isMobile ? (
        <List
          dataSource={audit.map((a, i) => ({ ...a, key: a.ts + '-' + i }))}
          pagination={false}
          size="small"
          renderItem={(item: HookAuditRecord & { key: string }) => (
            <List.Item>
              <div style={{ width: '100%', minWidth: 0 }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    {formatAuditTime(item.ts)}
                  </Text>
                  <Tag color={AUDIT_STATUS_COLORS[item.status] || 'default'}>
                    {AUDIT_STATUS_LABELS[item.status] || item.status}
                  </Tag>
                </div>
                <div style={{ marginTop: 4, wordBreak: 'break-all' }}>
                  <Text strong>{HOOK_ACTION_LABELS[item.action as HookAction] || item.action}</Text>
                  <Text type="secondary" style={{ marginLeft: 8 }}>
                    {item.spec}{item.duration_ms != null ? ` · ${item.duration_ms}ms` : ''}
                  </Text>
                </div>
                {item.detail && (
                  <Text type="secondary" style={{ display: 'block', marginTop: 4, whiteSpace: 'pre-wrap', wordBreak: 'break-all', fontSize: 12 }}>
                    {item.detail}
                  </Text>
                )}
              </div>
            </List.Item>
          )}
        />
      ) : (
        <Table
          dataSource={audit.map((a, i) => ({ ...a, key: a.ts + '-' + i }))}
          pagination={false}
          size="small"
          rowKey="key"
          tableLayout="fixed"
          // 列宽为显式百分比分配（用户指定 colgroup：时间12/SPEC18/动作12/
          // 结果5/耗时5/摘要48）；不用 scroll max-content，max-content 定宽
          // 会被 detail 单行（命令输出 ≤2KB）撑爆整表
          columns={auditColumns}
        />
      )}
    </div>
  );
}
