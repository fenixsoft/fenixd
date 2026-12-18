import { App, Button, Card, Col, Form, Input, Row, Select, Space, Tooltip, Typography } from 'antd';
import {
  CopyOutlined,
  DownOutlined,
  HeartOutlined,
  HolderOutlined,
  MinusCircleOutlined,
  PlusOutlined,
  SnippetsOutlined,
  UpOutlined,
} from '@ant-design/icons';
import { useEffect, useRef, useState } from 'react';
import { useIntl } from '@umijs/max';
import { checkLlmHealth } from '@/services/dashboard';
import type { AgentModelAssignment, AgentsConfig, AgentsModels, ConfigData, QuickAssignResponse } from '@/services/dashboard';
import { cloneRoleValue, type RoleValue } from '@/utils/agentModels';
import { resolveHealthCheckParams, toHealthDisplay, type HealthCheckDisplay } from '@/utils/llmHealth';
import { useIsMobile } from '@/hooks/useIsMobile';

import QuickAssignModal from './QuickAssignModal';
import SyncFromUserButton from './SyncFromUserButton';
import { SETTINGS_ACTIONS_ROW_STYLE } from '../styles';
import { usePanelDirty } from '../panelDirty';
import { useGatedFormPanel } from '../useGatedFormPanel';
// 状态/焦点色取宿主对齐单源（theme.ts；DESIGN.md「宿主对齐基线」+ 配色单源红线）
// dashboard-dark-theme 4.2：theme.ts 常量消费改引 global.less 主题 CSS 变量
// （值源 theme.ts 档位镜像：浅档与原字面值逐字节一致、深档=D2 映射；var()
// 形态使切档零 React 参与即时生效，同名局部常量保持既有消费点字面不变）。
const DSH_BG_ELEVATED = 'var(--fenix-bg-elevated)';
const DSH_BG_MODULE = 'var(--fenix-bg-module)';
const DSH_BORDER_SECONDARY = 'var(--fenix-border-secondary)';
const DSH_ERROR = 'var(--fenix-error)';
const DSH_LINK = 'var(--fenix-link)';
const DSH_SPLIT = 'var(--fenix-split)';
const DSH_SUCCESS = 'var(--fenix-success)';
const DSH_TEXT_CAPTION = 'var(--fenix-text-caption)';
const DSH_TEXT_SECONDARY = 'var(--fenix-text-secondary)';
const DSH_TEXT_TERTIARY = 'var(--fenix-text-tertiary)';
const DSH_WARNING = 'var(--fenix-warning)';

const { Text } = Typography;

// 与后端 KNOWN_AGENT_TYPES 严格一致（含 code-review/code-fix/knowledge-distiller
// 共 13 个角色，勿增删；code-review item f62e36d1531f：旧注释写 9 个，已漂移——
// 后端新增角色时此处必须同步，tests/test_agent_prompt_files.py 有守卫）
const AGENT_ROLES = [
  { key: 'implementer', labelKey: 'settings.agents.role.implementer' },
  { key: 'planner-plan', labelKey: 'settings.agents.role.plannerPlan' },
  { key: 'planner-judge', labelKey: 'settings.agents.role.plannerJudge' },
  { key: 'verifier', labelKey: 'settings.agents.role.verifier' },
  { key: 'administrator', labelKey: 'settings.agents.role.administrator' },
  // evolution（框架自进化）复用本条模型链（agents.models.self-review → 回退 administrator），
  // 后端不设 agents.models.evolution 键，故不单独成 card
  { key: 'self-review', labelKey: 'settings.agents.role.selfReview' },
  { key: 'fast-track', labelKey: 'settings.agents.role.fastTrack' },
  { key: 'spec-review', labelKey: 'settings.agents.role.specReview' },
  { key: 'dispute-judge', labelKey: 'settings.agents.role.disputeJudge' },
  // add-code-review-agent-and-quality-tab：code-review（周期性仓库级代码审查），
  // 独立模型链（agents.models.code-review → 回退 self-review → administrator）
  { key: 'code-review', labelKey: 'settings.agents.role.codeReview' },
  // add-code-review-auto-fix：code-fix（自动修复车道），模型链复用 code-review
  // （agents.models.code-fix → 回退 code-review → self-review → administrator）
  { key: 'code-fix', labelKey: 'settings.agents.role.codeFix' },
  // add-knowledge-atlas：knowledge-distiller（归档蒸馏车道），SPEC 归档后由
  // commit_archive_move 单点派发；模型链 agents.models.knowledge-distiller →
  // 回退默认网关（无中间回退级）
  { key: 'knowledge-distiller', labelKey: 'settings.agents.role.knowledgeDistiller' },
  // add-arbiter-lane：arbiter（全局决策者车道），模型链 agents.models.arbiter
  // → 未分配时钉死 bigmodel/glm-5.3-flash（不回落默认网关）
  { key: 'arbiter', labelKey: 'settings.agents.role.arbiter' },
];

// 后端 normalize_agent_models 输出 → 编辑器行（str / 对象 / 混合数组统一为 {provider, model}；
// 行内自带 roleKey，保存时按 key 映射回后端，不依赖「第 i 项 == 第 i 角色」下标不变量）
function toRoleList(models: AgentsModels = {}): RoleValue[] {
  return AGENT_ROLES.map(({ key }) => {
    const m: AgentModelAssignment | undefined = models[key];
    const raw = (m && m.provider) || [];
    const rows = (Array.isArray(raw) ? raw : [raw])
      .map((r) =>
        typeof r === 'string'
          ? { provider: r, model: '' }
          : { provider: (r && r.provider) || '', model: (r && r.model) || '' },
      )
      .filter((r) => r.provider !== '');
    return {
      roleKey: key,
      roleModel: (m && m.model) || '',
      rows,
    };
  });
}

// 编辑器状态 → agents.models patch（仅收集已选 provider 的行；未配置的角色不写）。
// 按 roleKey 映射（code-review item 042e1dc46cb4）：按下标映射依赖「表单第 i 项
// == AGENT_ROLES 第 i 项」的隐式不变量，角色表调整/外部 setFieldsValue 注入/后端
// merge 回填使顺序或长度漂移时，某角色的模型会被静默写到错误的后端键上。缺
// roleKey 的行（异常注入形态）回落下标，索引越界则跳过。
function toModels(roleList: RoleValue[] = []): AgentsModels {
  const models: AgentsModels = {};
  roleList.forEach((rv, index) => {
    const key = rv?.roleKey || AGENT_ROLES[index]?.key;
    if (!key) return;
    const roleModel = (rv?.roleModel || '').trim();
    const chain = (rv?.rows || [])
      .map((r) => ({ provider: (r?.provider || '').trim(), model: (r?.model || '').trim() }))
      .filter((r) => r.provider);
    if (chain.length === 0 && !roleModel) return;
    const entry: AgentModelAssignment = { provider: chain };
    if (roleModel) entry.model = roleModel;
    models[key] = entry;
  });
  return models;
}

// 白名单外键透传（code-review item fef803c3bf3c）：toRoleList 只遍历
// AGENT_ROLES 构造表单、toModels 只按表单行产出，config.agents.models 中
// 名单外的键（后端新增角色未同步前端、或外部写入的未知键）进不了保存
// patch；而后端 _deep_merge_managed 对 agents.models 是整体替换语义
// （core/dashboard/data/config_admin.py「agents.models: 整体替换」分支），
// patch 缺键即抹掉该键——漂移窗口内在本页签做任意修改并保存，会静默删除
// 未知角色的模型配置。保存时把白名单外键原样并回 patch，实现「已知键可
// 编辑、未知键只读透传」。
function passThroughModels(models: AgentsModels = {}): AgentsModels {
  const known = new Set(AGENT_ROLES.map(({ key }) => key));
  const out: AgentsModels = {};
  Object.keys(models).forEach((key) => {
    if (!known.has(key)) out[key] = models[key];
  });
  return out;
}

// config.agents → 表单值单一构造点（code-review item 6c1f14c01b5c）：
// initialValues 与 useEffect 原各自展开同一份键清单，增删键会漂移——抽
// buildFormValues 供两处复用。
function buildFormValues(agents: AgentsConfig) {
  return {
    roleList: toRoleList(agents.models),
    subagentModelOverride: agents.subagent_model_override || '',
  };
}

// 渲染后把各角色「rows」Form.List 的 fields 快照写进 ref（比照 LlmProviderPanel
// 的 ActiveKeysSync：写 ref 必须落在 effect 内、渲染保持纯净——渲染期写 ref 在
// 并发渲染下可能带上被丢弃渲染的值，handlePaste 会按陈旧快照清理 healthRows、
// 把健康徽标条目清错行）。fields 含稳定 field.key：handlePaste 是事件回调、拿
// 不到内层 List 的 fields，清理条目须按「行位置 → key」映射
// （code-review item 46bf16b0f8df）
function RowFieldsSync({
  index,
  fields,
  target,
}: {
  index: number;
  fields: Array<{ key: number }>;
  target: { current: Record<number, Array<{ key: number }>> };
}) {
  useEffect(() => {
    target.current[index] = fields;
  }, [target, index, fields]);
  return null;
}

// 保存按钮行样式（code-review item afb40be7b9f8）：移动端吸附条 / 项目级 /
// 用户级三分支原以内嵌嵌套三元书写，违反前端「禁止嵌套三元」审查规则——
// 比照同目录 SystemPanel renderAdminField、ProjectProfilePanel
// renderAutodraftButton 同款整改抽具名函数以 if/else 表达，JSX 内只留一次
// 调用。各分支样式语义出处见渲染处注释。
function buildSaveRowStyle(isMobile: boolean, project?: string): React.CSSProperties {
  if (isMobile) {
    return {
      position: 'sticky',
      bottom: 0,
      zIndex: 20,
      display: 'flex',
      alignItems: 'center',
      gap: 8,
      margin: '16px -4px -24px',
      padding: '10px 16px calc(10px + env(safe-area-inset-bottom))',
      background: DSH_BG_ELEVATED, // 壳卡同源（antd colorBgContainer 对应变量，深档经 --fenix-bg-elevated 映射）
      borderTop: `1px solid ${DSH_SPLIT}`,
      borderRadius: '0 0 10px 10px',
    };
  }
  if (project) return SETTINGS_ACTIONS_ROW_STYLE;
  return { textAlign: 'right', marginTop: 24 };
}

interface AgentModelPanelProps {
  config: ConfigData;
  /** 父级 index.handleSave（返回 Promise<boolean>），与 useGatedFormPanel
   *  onSave 契约同型（Promise<boolean | void>）——收窄为 Promise<void> 会在
   *  渲染处产生 TS2322（先例注见 BranchGcPanelProps）。 */
  onSave: (values: Partial<ConfigData>) => Promise<boolean | void>;
  /** 当前项目名；项目级作用域才显示「同步用户级设置」按钮 */
  project?: string;
  /** 同步成功后回填配置（父组件 setConfig 驱动表单刷新） */
  onConfigSynced?: (config: ConfigData) => void;
  /** 已注册项目名列表（快速分配「指定项目」多选来源） */
  projects: string[];
  /** 快速分配应用结束回调（父组件按结果决定重载当前作用域与成功提示） */
  onQuickAssignApplied: (result: QuickAssignResponse) => void;
}

export default function AgentModelPanel({ config, onSave, project, onConfigSynced, projects, onQuickAssignApplied }: AgentModelPanelProps) {
  const intl = useIntl();
  const { message } = App.useApp();
  const [form] = Form.useForm();
  // 用户编辑置脏：切页签/作用域前由 index 经 anyPanelDirty 弹丢弃确认
  // （code-review item 8a3eb01dc2b9）
  const { setDirty } = usePanelDirty();
  // llm?. 段缺失防护（code-review item 32345d97b66b，与 LlmProviderPanel item
  // a635f4d4c830 同段防护口径对齐）：旧版本配置或接口降级响应可能缺 llm 段，
  // 直接解引用会在首帧渲染抛 TypeError 使设置页白屏；本读取位于组件体顶层，
  // 不在 hook 的 buildValues try/catch 兜底覆盖面内，必须自带可选链。
  const providers = config.llm?.providers || [];

  // 「复制/粘贴」临时剪贴板：存放某个角色当前的分配（角色级默认模型 + Provider 行链）。
  // 仅存活于本组件生命周期（刷新即失效），用于把一份配置快速套用到其他角色。
  const [clipboard, setClipboard] = useState<{ label: string; value: RoleValue } | null>(null);

  // 快速分配弹窗（add-agent-model-quick-assign 5.2）：标题行右侧入口按钮 +
  // 受控弹窗；应用结果逐项展示在弹窗内，重载/成功提示由父组件承担。
  const [quickAssignOpen, setQuickAssignOpen] = useState(false);

  // 行拖拽排序（原生 HTML5 DnD，零依赖）：
  // - dragReady：当前「按住手柄」的行（`${roleIndex}-${rowIndex}`）——行默认
  //   draggable=false，仅按住手柄时启用，避免输入框/下拉的正常选词被拖拽劫持
  // - dragOver：拖动中悬停的目标行（同结构），用于落位高亮
  const [dragReady, setDragReady] = useState<string | null>(null);
  const [dragOver, setDragOver] = useState<string | null>(null);

  // 移动端（<768px，useIsMobile 判定）折叠态：默认全折叠 = 分配清单读态（折叠头
  // 摘要显示链序或「未分配」），点摘要条展开进入编辑态。按角色 key 记录、与表单
  // 值无关；PC 端不渲染折叠结构，本状态恒不被消费（isMobile 条件分支整体收口，
  // 桌面零影响）。形态出处：2026-11-07 用户会话内批准的移动端原型
  // （.fenix/prototypes/settings-agent-model-mobile，vendor 层真组件定稿）。
  const isMobile = useIsMobile();
  const [collapsedRoles, setCollapsedRoles] = useState<Record<string, boolean>>({});
  const toggleRoleCollapsed = (key: string) =>
    setCollapsedRoles((m) => ({ ...m, [key]: !(m[key] ?? true) }));

  // 全局兜底复位（code-review item 9dcac1b55672）：mouseUp 只挂手柄元素上，
  // 按住后移出元素再松开（未触发 HTML5 drag、dragend 不派发）时 dragReady
  // 永不复位，行停留半透明拖动态。置位期间挂 document 级 mouseup 兜底复位；
  // 真实拖拽期间原生 drag 不派发 mouseup，监听随 dragReady 复位（onDrop/
  // onDragEnd 置 null）自动摘除
  useEffect(() => {
    if (dragReady === null) return;
    const resetDrag = () => {
      setDragReady(null);
      setDragOver(null);
    };
    document.addEventListener('mouseup', resetDrag);
    return () => document.removeEventListener('mouseup', resetDrag);
  }, [dragReady]);

  // 行内健康检测（add-provider-health-check 4.2）：每行独立状态，loading 防行内
  // 并发重复、行间互不影响。键用 `${index}-${rowField.key}` 组合串（code-review
  // item 0f5501b57f78）：纯位置串会随行删除/拖拽换序把检测结论按位置错配；但裸
  // field.key 也不够——12 个角色 Card 的内层 Form.List 是独立实例、各自 keyRef
  // 从 0 递增，角色间同位置的 field.key 相同，检测状态会错配到其他角色卡的同
  // 位置行（item d4d61f25f4d4）。角色前缀保证跨实例唯一；field.key 部分保证
  // 同卡内删除行时同步清除条目、换序时键随行走、不随位置迁移错配。
  const [healthRows, setHealthRows] = useState<
    Record<string, { loading: boolean; display?: HealthCheckDisplay }>
  >({});

  // 行内健康检测同帧重入守卫（code-review item abd644ca22c4，比照 QualityPanel
  // 的 installInFlight / useGatedFormPanel 的 savingRef 口径）：healthRows 的
  // loading state 渲染生效存在 React 调度间隙，拦不住同帧双击——checkLlmHealth
  // 是慢请求（含网关往返超时），同帧连点会并发发出多个检测请求（重复 toast +
  // last-write-wins 的检测结论）。按 rowKey 记录在飞行、入口写读同帧原子短路；
  // healthRows 的 loading 仍保留，仅作按钮 loading/disabled 视觉反馈。
  const healthCheckInFlight = useRef<Set<string>>(new Set());

  // 各角色「rows」Form.List 的 fields 快照（经 RowFieldsSync 在 effect 内捕获，
  // 渲染保持纯净）：handlePaste 是事件回调、拿不到内层 List 的稳定 field.key，
  // 粘贴覆盖后清理 healthRows 须按「行位置 → key」映射定位条目
  // （code-review item 46bf16b0f8df）。
  const rowFieldsRef = useRef<Record<number, Array<{ key: number }>>>({});

  // 监听表单值：行内 Provider 选项回显保真 + 模型输入框 placeholder 随角色级缺省联动
  const watchList: RoleValue[] = Form.useWatch('roleList', form) || [];

  const providerOptions = (current: string) => {
    const names = providers.map((p) => p.name);
    if (current && !names.includes(current)) {
      names.unshift(current);
    }
    return names.map((n) => ({ value: n, label: n }));
  };

  // 选中 Provider 后模型名留空 → 自动填入该 Provider 的默认模型（显式化运行期
  // 的「留空回退 Provider 默认」解析值）；已手填不覆盖，无默认模型则保持留空。
  const autofillProviderDefault = (roleIndex: number, rowIndex: number, providerName: string) => {
    if (!providerName) return;
    const rows = form.getFieldValue(['roleList', roleIndex, 'rows']);
    if (!Array.isArray(rows)) return;
    const row = rows[rowIndex];
    if (!row || (row.model || '').trim()) return;
    const def = (providers.find((p) => p.name === providerName) || {}).model;
    if (!def) return;
    // 只写目标字段路径（code-review item a65a4acb0953）：旧实现读整份 rows 后
    // 全量写回（读-改-写），若期间用户在其它行输入/勾选 Provider（或其它自动
    // 填充并发执行），会以快照覆盖这些更新。form.setFieldValue 支持嵌套路径
    // 数组成员，直接定位该行 model 字段避免整数组替换。
    form.setFieldValue(['roleList', roleIndex, 'rows', rowIndex, 'model'], def);
    // setFieldValue 只发 valueUpdate 通知、不回调 onValuesChange，本面板判脏完全
    // 依赖 onValuesChange 显式置脏（panelDirty.ts）——程序化写值后须补置脏，
    // 否则自动填充的修改切页签时不弹丢弃确认、随卸载静默丢失
    // （code-review item ad4ec63bd751）
    setDirty(true);
  };

  // 行参数指纹（provider 名 + 行内/角色级模型段）：口径与 clearHealthRow /
  // handlePaste staleKeys 的「provider/生效模型变化即清」一致（item
  // 495527f13465），覆盖 resolveHealthCheckParams 检测目标解析链（design D6）
  // 的前两层（行内 model → 角色级默认）。健康检测是慢请求（含网关往返超时），
  // 结论只对发起时的组合有效，写回前据此比对。
  // Provider 默认层不纳入指纹（code-review item 5d83bc88d372，修正 item
  // e393eb65d815 的注释声称）：本函数与 runRowHealthCheck 同为渲染闭包内的
  // 函数实例，onClick 绑定的是点击时刻那次渲染的 handler；await 期间父级
  // setConfig 刷新 providers 只产出新渲染的新函数实例，在飞 async 帧引用的
  // 始终是旧闭包——发起后重算指纹与 startFingerprint 读到的 providers 同源，
  // providerDefault 段恒相等，纳入指纹对在飞比对是死代码。providers 在飞漂移
  // （默认模型变化影响留空行生效模型）由下方 providers 变更清理 effect 删条目
  // + 写回前 `rowKey in m` 在场守卫承担，不经指纹识别。
  const rowHealthFingerprint = (index: number, rIdx: number): string => {
    const rv = form.getFieldValue(['roleList', index]) as RoleValue | undefined;
    const row = (rv?.rows || [])[rIdx];
    const providerName = (row?.provider || '').trim();
    return `${providerName}|${(row?.model || '').trim() || (rv?.roleModel || '').trim()}`;
  };

  // 行内健康检测：检测目标按运行期同款链解析（design D6 / spec「模型分配页签
  // 行内图标按钮」）——模型 = 行内模型 → 角色级默认 → Provider 默认；baseurl/
  // apikey 按行内所选 Provider 名解析。config.llm.providers（props，当前作用域
  // 已保存配置）同时充当表单当前值与回退源：本页签只编辑角色分配、不编辑
  // Provider 本体，两者同源；解析失败提示原因、不发请求。
  const runRowHealthCheck = async (index: number, rIdx: number, rowKey: string) => {
    const rv = form.getFieldValue(['roleList', index]) as RoleValue | undefined;
    const row = (rv?.rows || [])[rIdx];
    const resolved = resolveHealthCheckParams({
      formProviders: providers,
      savedProviders: providers,
      providerName: row?.provider,
      rowModel: row?.model,
      roleModel: rv?.roleModel,
    });
    if ('error' in resolved) {
      message.warning(resolved.error);
      return;
    }
    // 同帧短路（item abd644ca22c4）：前置参数解析是同步代码、无调度间隙，守卫
    // 紧贴请求发起即可；ref 写读同帧原子，命中 = 该行已有检测在飞。命中不静默
    // 吞掉：在飞期间原位改 Provider/模型名（或删行/粘贴覆盖）会经 clearHealthRow
    // 删掉 healthRows 条目、按钮 loading/disabled 随之消失，此时再点击会命中守卫，
    // 须给轻提示（口径同 LlmProviderPanel 同款守卫 item 31eb25117704）。ref 的
    // key 仍由在飞请求 finally 释放，不在 clearHealthRow 同步删（否则旧请求
    // finally 会误删新请求的在飞标记）
    if (healthCheckInFlight.current.has(rowKey)) {
      message.info(intl.formatMessage({ id: 'settings.agents.healthCheck.inFlight' }));
      return;
    }
    healthCheckInFlight.current.add(rowKey);
    // 发起时捕获行参数指纹：await 返回后行配置可能已被改（原位改 provider/
    // 模型、粘贴覆盖、删行），旧结论（可能是绿色「已验证」）不再代表当前
    // 组合，写回前重算比对、不一致则丢弃（code-review item a62520ebd290）
    const startFingerprint = rowHealthFingerprint(index, rIdx);
    // 指纹不一致时的统一丢弃：不写结论、不播按旧参数的 toast；在飞条目可能
    // 仍在（如拖拽换序后按发起时的旧位置重算指纹），复位 loading 防按钮悬挂转圈
    const discardStale = () => {
      setHealthRows((m) => {
        if (!(rowKey in m)) return m;
        return { ...m, [rowKey]: { loading: false } };
      });
    };
    setHealthRows((m) => ({ ...m, [rowKey]: { loading: true } }));
    try {
      const r = await checkLlmHealth(resolved);
      if (rowHealthFingerprint(index, rIdx) !== startFingerprint) {
        discardStale();
        return;
      }
      const display = toHealthDisplay(r);
      setHealthRows((m) => {
        // 条目在飞期间已被清（删行/粘贴覆盖/改配置）→ 丢弃，不复活过期徽标
        if (!(rowKey in m)) return m;
        return { ...m, [rowKey]: { loading: false, display } };
      });
      if (r.ok) {
        message.success(
          intl.formatMessage(
            { id: 'settings.agents.healthCheck.passed' },
            { model: resolved.model, result: display.short },
          ),
        );
      } else {
        // 失败原因（error_kind+error 原文）进主反馈通道：detail 拼接口径与
        // LlmProviderPanel healthCheckFailed 同款；此前实参传给无占位符的
        // 『失败』词条被 react-intl 静默丢弃（code-review item d31ad22ef7ad）
        message.error(
          intl.formatMessage(
            { id: 'settings.agents.healthCheck.failedDetail' },
            { detail: `${r.error_kind || ''}${r.error ? `（${r.error}）` : ''}` },
          ),
        );
      }
    } catch (e) {
      // 同成功路径：行配置在飞期间已变则丢弃异常结论（item a62520ebd290）
      if (rowHealthFingerprint(index, rIdx) !== startFingerprint) {
        discardStale();
        return;
      }
      const msg = e instanceof Error ? e.message : String(e);
      setHealthRows((m) => {
        if (!(rowKey in m)) return m;
        return {
          ...m,
          [rowKey]: {
            loading: false,
            display: {
              kind: 'fail',
              short: intl.formatMessage({ id: 'settings.agents.healthCheck.exceptionShort' }),
              tooltip: msg,
            },
          },
        };
      });
      message.error(
        intl.formatMessage({ id: 'settings.agents.healthCheck.requestFailed' }, { msg }),
      );
    } finally {
      healthCheckInFlight.current.delete(rowKey);
    }
  };

  // 清除单行健康检测条目（按 handlePaste 同款「provider/生效模型变化即清」口径）：
  // 检测结论是特定 provider+模型组合的一次性结论，行内原位改 Provider 或模型名后
  // 旧徽标（可能是绿色「已验证」）不再代表当前组合，须清掉避免错配误导
  // （code-review item 495527f13465）
  const clearHealthRow = (rowKey: string) => {
    setHealthRows((m) => {
      if (!(rowKey in m)) return m;
      const next = { ...m };
      delete next[rowKey];
      return next;
    });
  };

  // Provider 默认模型变更清理（code-review item e393eb65d815）：同步用户级设置
  // （SyncFromUserButton → onConfigSynced）与快速分配应用都会经父级 setConfig
  // 在不卸载本面板的前提下回填 config.llm.providers——行内 model 与角色级默认
  // 均留空的行生效模型取 Provider 默认（解析链第三层，rowHealthFingerprint 不
  // 覆盖该层、见其注释），默认模型
  // 变化即生效模型变化，旧徽标（可能是绿色「已验证」）不再代表当前组合，比照
  // roleModel onChange 的「行位置 → key」映射清留空行条目。首挂只记基线不清理
  // （重挂后徽标本为空）；内容未变的引用刷新（config 对象更新但 providers 同值）
  // 在浅比较处短路，零误清。
  const prevProviderDefaultsRef = useRef<Record<string, string> | null>(null);
  useEffect(() => {
    const nextDefaults: Record<string, string> = {};
    providers.forEach((p) => {
      if (p.name) nextDefaults[p.name] = p.model || '';
    });
    const prev = prevProviderDefaultsRef.current;
    prevProviderDefaultsRef.current = nextDefaults;
    if (!prev) return;
    const changedNames = new Set(
      Object.keys({ ...prev, ...nextDefaults }).filter(
        (n) => (prev[n] || '') !== (nextDefaults[n] || ''),
      ),
    );
    if (changedNames.size === 0) return;
    const staleKeys: string[] = [];
    const roleList = form.getFieldValue('roleList') as RoleValue[] | undefined;
    (Array.isArray(roleList) ? roleList : []).forEach((rv, index) => {
      if ((rv?.roleModel || '').trim()) return; // 角色级默认非空 → 不吃 Provider 默认
      (rowFieldsRef.current[index] || []).forEach((f, rIdx) => {
        const row = (Array.isArray(rv?.rows) ? rv.rows : [])[rIdx];
        if ((row?.model || '').trim()) return; // 行内模型非空 → 不吃 Provider 默认
        const p = (row?.provider || '').trim();
        if (p && changedNames.has(p)) staleKeys.push(`${index}-${f.key}`);
      });
    });
    if (staleKeys.length === 0) return;
    setHealthRows((m) => {
      if (!staleKeys.some((k) => k in m)) return m;
      const next = { ...m };
      staleKeys.forEach((k) => {
        delete next[k];
      });
      return next;
    });
    // form 实例与 rowFieldsRef 均为渲染期稳定引用（Form.useForm / useRef），
    // 无需进依赖数组；providers 引用随 config 刷新，是本 effect 的唯一数据源
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [providers]);

  // 复制某角色的当前分配到剪贴板（深拷贝，之后编辑该卡片不影响副本）
  const handleCopy = (index: number) => {
    const cur = form.getFieldValue(['roleList', index]) as RoleValue | undefined;
    // 下标空值防护（code-review item 2863ab0c2d54）：Form.List 项数可能多于
    // AGENT_ROLES（角色表删减/外部 setFieldsValue 注入），裸下标解引用会抛
    // TypeError 使整个设置页白屏。
    const roleLabel = intl.formatMessage(
      { id: AGENT_ROLES[index]?.labelKey ?? 'settings.agents.roleFallback' },
      { index: index + 1 },
    );
    setClipboard({ label: roleLabel, value: cloneRoleValue(cur) });
    message.success(
      intl.formatMessage({ id: 'settings.agents.copy.copied' }, { role: roleLabel }),
    );
  };

  // 把剪贴板内容覆盖到某角色（角色级默认模型与全部 Provider 行一起替换）。
  // roleKey 重写为目标卡片的 key：粘贴体携带的是源角色的 key，不改写会把
  // 本卡（B 角色）的分配经 roleKey 直写进源角色（A）的后端键。
  const handlePaste = (index: number) => {
    if (!clipboard) return;
    const before = form.getFieldValue(['roleList', index]) as RoleValue | undefined;
    const pasted = {
      ...cloneRoleValue(clipboard.value),
      roleKey: AGENT_ROLES[index]?.key,
    };
    form.setFieldValue(['roleList', index], pasted);
    // 粘贴整值替换时 rc-field-form 的 keyManager 按位置复用行 key（keys 只在
    // add/remove/move 时更新，外部 setFieldValue 不重建），而 healthRows 按
    // 组合键缓存「该 key 上一次检测的 provider+model」结论——被覆盖行的旧
    // 徽标（可能是绿色「已验证」）会错配到粘贴后的新组合上。与删除行口径一致：
    // 替换前后 provider 与生效模型（行内 model → 角色级缺省）不一致、或被裁剪
    // 掉的旧行，清除该 key 的条目（code-review item 46bf16b0f8df）。
    const oldRows = before?.rows || [];
    const newRows = pasted.rows || [];
    const oldRoleModel = (before?.roleModel || '').trim();
    const newRoleModel = (pasted.roleModel || '').trim();
    const staleKeys = (rowFieldsRef.current[index] || [])
      .map((f, rIdx) => ({ key: f.key, oldRow: oldRows[rIdx], newRow: newRows[rIdx] }))
      .filter(
        ({ oldRow, newRow }) =>
          (oldRow?.provider || '').trim() !== (newRow?.provider || '').trim() ||
          ((oldRow?.model || '').trim() || oldRoleModel) !==
            ((newRow?.model || '').trim() || newRoleModel),
      )
      // rowFieldsRef 存裸 field.key，healthRows 键带角色前缀（见 healthRows 注释）
      .map(({ key }) => `${index}-${key}`);
    if (staleKeys.length > 0) {
      setHealthRows((m) => {
        if (!staleKeys.some((k) => k in m)) return m;
        const next = { ...m };
        staleKeys.forEach((k) => {
          delete next[k];
        });
        return next;
      });
    }
    // setFieldValue 不触发 onValuesChange，判脏不置位会导致粘贴内容切页签时
    // 被静默丢弃（无丢弃确认），写值后显式置脏（code-review item ad4ec63bd751）
    setDirty(true);
    message.success(
      intl.formatMessage(
        { id: 'settings.agents.paste.pasted' },
        {
          source: clipboard.label,
          target: intl.formatMessage(
            { id: AGENT_ROLES[index]?.labelKey ?? 'settings.agents.roleFallback' },
            { index: index + 1 },
          ),
        },
      ),
    );
  };

  // 表单脚手架统一走 useGatedFormPanel（code-review item 5c5a259b8443）：
  // savingRef 重入守卫（原 item d0faa2345d54 / 38bd12fc895c）、序列化比较回填
  // 门控（原 item 9f98edec21fa）、校验/持久化分离的 handleSave（原 item
  // 3086b7e96c4f）由 hook 承载；本面板保留字段映射（buildFormValues / toModels）
  // 与角色链可用模型校验（checkValues）。
  const { saving, initialValues, handleSave } = useGatedFormPanel({
    form,
    // agents 段空值防护（item daa896661772，比照 ParallelSettingsPanel 与上方
    // providers 的兜底口径）：降级响应可能缺 agents 段，直接传入会在
    // buildFormValues 内解引用抛 TypeError 首帧白屏，`?? {}` 交给缺省兜底
    buildValues: () => buildFormValues(config.agents ?? {}),
    backfillDeps: [config.agents],
    onSave,
    buildPayload: (values): Partial<ConfigData> => ({
      agents: {
        // 白名单外键透传（item fef803c3bf3c）：已知键取表单产物（toModels），
        // 未知键取当前作用域已保存配置原样并回（buildValues 同源的 config，
        // 保存点击时为最新渲染闭包）；两集合互斥，spread 序即并集
        models: { ...passThroughModels(config.agents?.models), ...toModels(values.roleList) },
        subagent_model_override: (values.subagentModelOverride || '').trim(),
      },
    }),
    // v1 improve-failover-model-mapping-ui D4 校验：已配置的链不允许整链无可用模型
    checkValues: (values) => {
      const roleList: RoleValue[] = values.roleList;
      const providerDefaults: Record<string, string> = {};
      providers.forEach((p) => {
        if (p.name) providerDefaults[p.name] = p.model || '';
      });
      const missing: string[] = [];
      const noChain: string[] = [];
      roleList.forEach((rv, index) => {
        const roleDefault = (rv.roleModel || '').trim();
        const rows = rv?.rows || [];
        if (!rows.some((r) => (r?.provider || '').trim())) {
          // 只有角色级默认模型而无有效 Provider 行时 toModels 仍产出 provider 为空的条目、后端校验必拒，保存前显式拦截
          if (roleDefault) {
            noChain.push(
              intl.formatMessage(
                { id: AGENT_ROLES[index]?.labelKey ?? 'settings.agents.roleFallback' },
                { index: index + 1 },
              ),
            );
          }
          return;
        }
        const allRowsHaveModel = rows.every((r) => {
          const p = (r?.provider || '').trim();
          if (!p) return true; // 空 provider 行保存时丢弃
          return !!((r?.model || '').trim() || roleDefault || providerDefaults[p]);
        });
        // 只判 allRowsHaveModel（code-review item bc1ba7979cf5）：roleDefault
        // 非空时 every 的或链恒真，旧写法 `!roleDefault && !allRowsHaveModel`
        // 的前半永不成立——语义与 `!allRowsHaveModel` 等价，去掉死条件免误导。
        if (!allRowsHaveModel) {
          missing.push(
            intl.formatMessage(
              { id: AGENT_ROLES[index]?.labelKey ?? 'settings.agents.roleFallback' },
              { index: index + 1 },
            ),
          );
        }
      });
      if (noChain.length > 0) {
        return intl.formatMessage(
          { id: 'settings.agents.checkValues.roleDefaultNoChain' },
          { roles: noChain.join(intl.formatMessage({ id: 'settings.llm.listSeparator' })) },
        );
      }
      if (missing.length > 0) {
        return intl.formatMessage(
          { id: 'settings.agents.checkValues.noAvailableModel' },
          { roles: missing.join(intl.formatMessage({ id: 'settings.llm.listSeparator' })) },
        );
      }
      return undefined; // 通过：显式收口（noImplicitReturns）
    },
    // 回填整值替换 roleList 时 rc-field-form 按位置复用行 key，旧健康徽标会错配新链：比照 LlmProviderPanel 的 onBackfill 按行指纹（provider+生效模型）逐位清理、数量变化时整表清空；在飞检测由 startFingerprint 比对与在场守卫兜底
    onBackfill: (next, apply) => {
      const prevList = (form.getFieldValue('roleList') || []) as RoleValue[];
      const nextList = next.roleList || [];
      apply();
      if (prevList.length !== nextList.length) {
        setHealthRows((m) => (Object.keys(m).length > 0 ? {} : m));
        return;
      }
      const staleKeys: string[] = [];
      prevList.forEach((pRv, index) => {
        const nRv = nextList[index];
        const pDef = (pRv?.roleModel || '').trim();
        const nDef = (nRv?.roleModel || '').trim();
        (rowFieldsRef.current[index] || []).forEach((f, rIdx) => {
          const pRow = (pRv?.rows || [])[rIdx];
          const nRow = (nRv?.rows || [])[rIdx];
          const pId = `${(pRow?.provider || '').trim()}|${(pRow?.model || '').trim() || pDef}`;
          const nId = `${(nRow?.provider || '').trim()}|${(nRow?.model || '').trim() || nDef}`;
          if (pId !== nId) staleKeys.push(`${index}-${f.key}`);
        });
      });
      if (staleKeys.length === 0) return;
      setHealthRows((m) => {
        if (!staleKeys.some((k) => k in m)) return m;
        const left = { ...m };
        staleKeys.forEach((k) => delete left[k]);
        return left;
      });
    },
  });

  return (
    <div>
      {/* 标题行右侧「快速分配」入口（add-agent-model-quick-assign 5.2）：整体
          覆盖全部角色的分配模板编辑入口；small 档与面板既有按钮规格一致。
          h3 不压 margin（与各设置页签裸 h3 同款 UA 默认上下 margin ≈16.38px）：
          flex 行 align-items:center 下对称 margin 不偏移按钮居中，同时保住
          标题-注释间距与其他页签一致的节奏（2026-11-16 用户反馈间距异常） */}
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
        <h3>{intl.formatMessage({ id: 'settings.agents.title' })}</h3>
        <Button size="small" data-testid="quick-assign-open" onClick={() => setQuickAssignOpen(true)}>
          {intl.formatMessage({ id: 'settings.agents.quickAssign.open' })}
        </Button>
      </div>
      <Text type="secondary">{intl.formatMessage({ id: 'settings.agents.desc' })}</Text>
      {providers.length === 0 && (
        <div style={{ color: DSH_WARNING, marginTop: 12 }}>
          {intl.formatMessage({ id: 'settings.agents.noProviders' })}
        </div>
      )}
      <Form form={form} initialValues={initialValues} layout="vertical" onValuesChange={() => setDirty(true)} style={{ marginTop: 12 }}>
        <Form.Item
          name="subagentModelOverride"
          label={intl.formatMessage({ id: 'settings.agents.subagentOverride.label' })}
          tooltip={intl.formatMessage({ id: 'settings.agents.subagentOverride.tooltip' })}
          extra={
            // 移动端悬停提示不可达：tooltip 文案平铺为输入框下说明文字（原型定稿）
            isMobile ? (
              <span style={{ fontSize: 11, color: DSH_TEXT_TERTIARY, lineHeight: 1.5 }}>
                {intl.formatMessage({ id: 'settings.agents.subagentOverride.tooltip' })}
              </span>
            ) : undefined
          }
        >
          <Input
            placeholder={intl.formatMessage({ id: 'settings.agents.subagentOverride.placeholder' })}
          />
        </Form.Item>
        <Form.List name="roleList">
          {(fields) => (
            <>
              {fields.map((field, index) => {
                const role = AGENT_ROLES[index] ?? {
                  key: `role-${index}`,
                  labelKey: 'settings.agents.roleFallback',
                };
                const roleLabel = intl.formatMessage({ id: role.labelKey }, { index: index + 1 });
                const rv = watchList[index] ?? {};
                const roleModel = (rv?.roleModel || '').trim();
                // 折叠态与折叠头摘要（仅移动端渲染）：链序即回退序，单行文本
                // 「缺省 X · a → b」；未分配（无链无角色级缺省）显示灰「未分配」。
                // 全部折叠时页面即一张分配清单读态（2026-11-07 批准原型定稿形态）。
                const collapsed = isMobile && (collapsedRoles[role.key] ?? true);
                const chainNames = (rv?.rows || [])
                  .map((r) => (r?.provider || '').trim())
                  .filter(Boolean);
                return (
                  <Card
                    key={field.key}
                    style={{ marginBottom: isMobile ? 10 : 16 }}
                    styles={
                      isMobile
                        ? { header: { minHeight: 44, paddingInline: 12 }, body: { padding: '12px 14px 14px' } }
                        : undefined
                    }
                    title={roleLabel}
                    extra={
                      <Space size={0}>
                        <Button
                          type="text"
                          icon={<CopyOutlined />}
                          title={intl.formatMessage({ id: 'settings.agents.copy.title' })}
                          aria-label={intl.formatMessage({ id: 'settings.agents.copy.title' })}
                          onClick={() => handleCopy(index)}
                        />
                        <Button
                          type="text"
                          icon={<SnippetsOutlined />}
                          title={
                            clipboard
                              ? intl.formatMessage(
                                  { id: 'settings.agents.paste.titleWithSource' },
                                  { source: clipboard.label },
                                )
                              : intl.formatMessage({ id: 'settings.agents.paste.emptyClipboard' })
                          }
                          aria-label={intl.formatMessage({ id: 'settings.agents.paste.ariaLabel' })}
                          disabled={!clipboard}
                          onClick={() => handlePaste(index)}
                        />
                      </Space>
                    }
                  >
                    {/* 折叠/展开切换条（仅移动端）：卡头下方整条可点，32px 触控
                        高度；展开态兼作「收起」入口与当前链上下文展示。折叠实现
                        走 display:none 隐藏而非卸载字段——antd Form 字段值与校验
                        依赖挂载字段，display:none 对 form store 零影响，折叠期间
                        保存/校验/切页签判脏语义与桌面完全一致。 */}
                    {isMobile && (
                      <div
                        onClick={() => toggleRoleCollapsed(role.key)}
                        onKeyDown={(e) => {
                          // 键盘可达（code-review item 15fffdaee4f2，比照
                          // LlmProviderPanel 折叠头先例 bc2a9b78c985）：仅
                          // Enter/Space 激活，Space preventDefault 防触发改折叠
                          // 同时滚动页面；target 守卫防嵌套控件 keydown 冒泡
                          // 误触发折叠切换
                          if ((e.key === 'Enter' || e.key === ' ') && e.target === e.currentTarget) {
                            e.preventDefault();
                            toggleRoleCollapsed(role.key);
                          }
                        }}
                        role="button"
                        tabIndex={0}
                        aria-expanded={!collapsed}
                        style={{
                          display: 'flex',
                          alignItems: 'center',
                          gap: 8,
                          minHeight: 32,
                          cursor: 'pointer',
                          borderBottom: collapsed ? undefined : `1px solid ${DSH_SPLIT}`,
                          paddingBottom: collapsed ? 0 : 8,
                          marginBottom: collapsed ? 0 : 12,
                        }}
                      >
                        <div
                          style={{
                            flex: 1,
                            minWidth: 0,
                            overflow: 'hidden',
                            textOverflow: 'ellipsis',
                            whiteSpace: 'nowrap',
                            fontSize: 12,
                          }}
                        >
                          {chainNames.length === 0 && !roleModel ? (
                            <span style={{ color: DSH_TEXT_CAPTION }}>
                              {intl.formatMessage({ id: 'settings.agents.unassigned' })}
                            </span>
                          ) : (
                            <span style={{ color: DSH_TEXT_SECONDARY, fontVariantNumeric: 'tabular-nums' }}>
                              {[
                                roleModel
                                  ? intl.formatMessage(
                                      { id: 'settings.agents.chainDefault' },
                                      { model: roleModel },
                                    )
                                  : '',
                                chainNames.length > 0
                                  ? chainNames.join(' → ')
                                  : intl.formatMessage({ id: 'settings.agents.emptyChain' }),
                              ]
                                .filter(Boolean)
                                .join(' · ')}
                            </span>
                          )}
                        </div>
                        {collapsed ? (
                          <DownOutlined style={{ fontSize: 12, color: DSH_TEXT_CAPTION }} />
                        ) : (
                          <UpOutlined style={{ fontSize: 12, color: DSH_TEXT_CAPTION }} />
                        )}
                      </div>
                    )}
                    <div style={isMobile && collapsed ? { display: 'none' } : undefined}>
                    <Form.Item
                      name={[field.name, 'roleModel']}
                      label={
                        <>
                          {intl.formatMessage({ id: 'settings.agents.roleModel.label' })}
                          <span className="label-note">
                            {intl.formatMessage({ id: 'settings.agents.roleModel.note' })}
                          </span>
                        </>
                      }
                    >
                      <Input
                        placeholder={intl.formatMessage({ id: 'settings.agents.roleModel.placeholder' })}
                        onChange={() => {
                          // 角色级默认模型变化 = 该卡内 model 留空行的「生效模型」变化
                          // （rowHealthFingerprint 同口径），旧徽标（可能是绿色「已验证」）
                          // 不再代表当前组合，按「行位置 → key」映射清留空行的条目，
                          // 与粘贴路径的 roleModel 比对口径对齐
                          // （code-review item 29d4ba80aae0）
                          const rows = form.getFieldValue(['roleList', index, 'rows']);
                          (rowFieldsRef.current[index] || []).forEach((f, rIdx) => {
                            const row = (Array.isArray(rows) ? rows : [])[rIdx];
                            if (!((row?.model || '').trim())) clearHealthRow(`${index}-${f.key}`);
                          });
                        }}
                      />
                    </Form.Item>
                    <Form.List name={[field.name, 'rows']}>
                      {(rowFields, { add: addRow, remove: removeRow, move: moveRow }) => {
                        // 行节点单点构造：移动端/桌面端只分支行内布局与容器，行级
                        // 处理器（健康检测/删除/Provider 自动填充/清徽标）两态共用
                        // 同一份逻辑，不复制粘贴两份 map
                        const rowNodes = rowFields.map((rowField, rIdx) => {
                            const curProvider = ((watchList[index]?.rows || [])[rIdx]?.provider || '').trim();
                            const rowId = `${index}-${rIdx}`;
                            const dragging = dragReady === rowId;
                            // 悬停指示线与 onDrop 落点同一套角色校验（code-review item
                            // b0e132f22074）：跨角色卡片的换序会被 onDrop 静默拒绝，
                            // 指示线不应高亮这类非法落点，避免视觉反馈与行为矛盾。
                            const dragFromRole = dragReady === null ? null : Number(dragReady.split('-')[0]);
                            const isOverTarget =
                              dragOver === rowId && dragReady !== null && dragReady !== rowId && dragFromRole === index;
                            // 健康状态按「角色前缀 + 稳定 field.key」组合键取
                            // （跨角色卡唯一；同卡内不随删除/换序的位置迁移错配）
                            const health = healthRows[`${index}-${rowField.key}`];
                            // 移动端行两线堆叠（原型定稿）：一线 [序号徽|Provider|
                            // 健康检测|删除]，二线 [模型|↑|↓]——触屏无 HTML5 拖拽，
                            // 回退顺序改 ↑/↓ 显式微调（首末行诚实禁用）；健康结论
                            // 平铺行尾，悬浮 tooltip 内容退化为原生 title。桌面 Row
                            // 分支原样保留（含拖拽手柄列）。
                            return isMobile ? (
                              <div
                                key={rowField.key}
                                style={{ position: 'relative', paddingBottom: 12 }}
                              >
                                <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                                  <span
                                    aria-hidden
                                    style={{
                                      flexShrink: 0,
                                      width: 20,
                                      height: 20,
                                      borderRadius: 999,
                                      background: DSH_BG_MODULE,
                                      border: `1px solid ${DSH_BORDER_SECONDARY}`,
                                      color: DSH_TEXT_SECONDARY,
                                      fontSize: 11,
                                      fontWeight: 600,
                                      display: 'inline-flex',
                                      alignItems: 'center',
                                      justifyContent: 'center',
                                      fontVariantNumeric: 'tabular-nums',
                                      position: 'relative',
                                      zIndex: 1,
                                    }}
                                  >
                                    {rIdx + 1}
                                  </span>
                                  <div style={{ flex: 1, minWidth: 0 }}>
                                    <Form.Item name={[rowField.name, 'provider']} noStyle>
                                      <Select
                                        size="small"
                                        placeholder={intl.formatMessage({ id: 'settings.agents.providerSelect.placeholder' })}
                                        options={providerOptions(curProvider)}
                                        style={{ width: '100%' }}
                                        onChange={(val) => {
                                          // 切 Provider 后旧健康结论错配到新组合，先清
                                          // 条目（code-review item 495527f13465）
                                          clearHealthRow(`${index}-${rowField.key}`);
                                          autofillProviderDefault(index, rIdx, val as string);
                                        }}
                                      />
                                    </Form.Item>
                                  </div>
                                  <Button
                                    type="text"
                                    icon={<HeartOutlined />}
                                    data-testid={`health-row-btn-${rowId}`}
                                    title={intl.formatMessage({ id: 'settings.agents.healthCheck.title' })}
                                    aria-label={intl.formatMessage({ id: 'settings.agents.healthCheck.title' })}
                                    loading={!!health?.loading}
                                    disabled={!!health?.loading}
                                    onClick={() => runRowHealthCheck(index, rIdx, `${index}-${rowField.key}`)}
                                  />
                                  <Button
                                    type="text"
                                    danger
                                    icon={<MinusCircleOutlined />}
                                    title={intl.formatMessage({ id: 'settings.agents.deleteRow.title' })}
                                    aria-label={intl.formatMessage({ id: 'settings.agents.deleteRow.title' })}
                                    onClick={() => {
                                      removeRow(rIdx);
                                      // 清除被删行的健康检测条目（code-review item
                                      // 0f5501b57f78）：组合键不随位置迁移被覆盖，
                                      // 须显式清除
                                      clearHealthRow(`${index}-${rowField.key}`);
                                    }}
                                  />
                                </div>
                                <div
                                  style={{
                                    display: 'flex',
                                    alignItems: 'center',
                                    gap: 6,
                                    marginTop: 6,
                                    paddingLeft: 26,
                                  }}
                                >
                                  <div style={{ flex: 1, minWidth: 0 }}>
                                    <Form.Item name={[rowField.name, 'model']} noStyle>
                                      <Input
                                        size="small"
                                        // 改模型名即生效模型变化，旧健康结论失效，清条目
                                        // （code-review item 495527f13465）
                                        onChange={() => clearHealthRow(`${index}-${rowField.key}`)}
                                        placeholder={
                                          roleModel
                                            ? intl.formatMessage(
                                                { id: 'settings.agents.rowModel.placeholderWithRoleDefault' },
                                                { model: roleModel },
                                              )
                                            : intl.formatMessage({ id: 'settings.agents.rowModel.placeholder' })
                                        }
                                      />
                                    </Form.Item>
                                  </div>
                                  <Button
                                    type="text"
                                    icon={<UpOutlined />}
                                    title={intl.formatMessage({ id: 'settings.agents.moveUp.title' })}
                                    aria-label={intl.formatMessage(
                                      { id: 'settings.agents.moveUp.aria' },
                                      { index: rIdx + 1 },
                                    )}
                                    disabled={rIdx === 0}
                                    onClick={() => {
                                      moveRow(rIdx, rIdx - 1);
                                      // moveRow 经 Form.List 的 Field 包装 onChange 走
                                      // dispatch updateValue，已触发 onValuesChange 置脏；
                                      // 显式 setDirty 仅为防御性双保险（防 rc-field-form
                                      // 升级改变回调链，比照 autofill 的 setDirty 口径）
                                      setDirty(true);
                                    }}
                                  />
                                  <Button
                                    type="text"
                                    icon={<DownOutlined />}
                                    title={intl.formatMessage({ id: 'settings.agents.moveDown.title' })}
                                    aria-label={intl.formatMessage(
                                      { id: 'settings.agents.moveDown.aria' },
                                      { index: rIdx + 1 },
                                    )}
                                    disabled={rIdx === rowFields.length - 1}
                                    onClick={() => {
                                      moveRow(rIdx, rIdx + 1);
                                      // 同上：onValuesChange 已置脏，此处防御性双保险
                                      setDirty(true);
                                    }}
                                  />
                                </div>
                                {health?.display && (
                                  <div
                                    data-testid={`health-row-result-${rowId}`}
                                    title={health.display.tooltip}
                                    style={{
                                      fontSize: 12,
                                      marginTop: 4,
                                      paddingLeft: 26,
                                      color: health.display.kind === 'ok' ? DSH_SUCCESS : DSH_ERROR,
                                      whiteSpace: 'nowrap',
                                      overflow: 'hidden',
                                      textOverflow: 'ellipsis',
                                      fontVariantNumeric: 'tabular-nums',
                                    }}
                                  >
                                    {health.display.short}
                                  </div>
                                )}
                              </div>
                            ) : (
                              <Row
                                key={rowField.key}
                                gutter={8}
                                align="middle"
                                style={{
                                  marginBottom: 8,
                                  // 拖动中的源行淡显；悬停目标行顶部插入指示线。
                                  // 注意 draggable 放手柄 span 上——antd Row 不透传
                                  // draggable 到 DOM（实测被吞），手柄是原生元素可靠；
                                  // dragstart 自手柄冒泡到本行处理器。
                                  opacity: dragging ? 0.5 : undefined,
                                  boxShadow: isOverTarget ? `inset 0 2px 0 ${DSH_LINK}` : undefined,
                                  borderRadius: isOverTarget ? 4 : undefined,
                                }}
                                onDragStart={(e) => {
                                  e.dataTransfer.effectAllowed = 'move';
                                  // Firefox 需要 setData 才会进入拖拽
                                  e.dataTransfer.setData('text/plain', rowId);
                                }}
                                onDragOver={(e) => {
                                  if (dragReady === null || dragReady === rowId) return;
                                  e.preventDefault(); // 允许成为 drop 目标
                                  e.dataTransfer.dropEffect = 'move';
                                  setDragOver(rowId);
                                }}
                                onDrop={(e) => {
                                  e.preventDefault();
                                  const fromId = dragReady;
                                  setDragReady(null);
                                  setDragOver(null);
                                  if (!fromId || fromId === rowId) return;
                                  const [fromRole, fromRow] = fromId.split('-').map(Number);
                                  // 只允许同角色卡片内换序（跨卡片行分属不同 Form.List）
                                  if (fromRole !== index) return;
                                  // moveRow 会触发 onValuesChange 置脏，拖拽换序无需显式
                                  // setDirty（移动端按钮的显式 setDirty 仅为双保险）
                                  moveRow(fromRow, rIdx);
                                }}
                                onDragEnd={() => {
                                  // 拖拽取消/落点无效时也要复位（drop 不总触发）
                                  setDragReady(null);
                                  setDragOver(null);
                                }}
                              >
                                <Col flex="32px" style={{ textAlign: 'center' }}>
                                  <span
                                    title={intl.formatMessage({ id: 'settings.agents.dragHandle.title' })}
                                    aria-label={intl.formatMessage(
                                      { id: 'settings.agents.dragHandle.aria' },
                                      { index: rIdx + 1 },
                                    )}
                                    draggable={dragging}
                                    style={{
                                      cursor: dragging ? 'grabbing' : 'grab',
                                      color: DSH_TEXT_TERTIARY,
                                      padding: '4px 6px',
                                      userSelect: 'none',
                                    }}
                                    onMouseDown={() => setDragReady(rowId)}
                                    onMouseUp={() => setDragReady(null)}
                                  >
                                    <HolderOutlined />
                                  </span>
                                </Col>
                                <Col flex="220px">
                                  <Form.Item name={[rowField.name, 'provider']} noStyle>
                                    <Select
                                      placeholder={intl.formatMessage({ id: 'settings.agents.providerSelect.placeholder' })}
                                      options={providerOptions(curProvider)}
                                      style={{ width: '100%' }}
                                      onChange={(val) => {
                                        // 切 Provider 后旧健康结论错配到新组合，先清条目
                                        // （code-review item 495527f13465）
                                        clearHealthRow(`${index}-${rowField.key}`);
                                        autofillProviderDefault(index, rIdx, val as string);
                                      }}
                                    />
                                  </Form.Item>
                                </Col>
                                <Col flex="auto">
                                  <Form.Item name={[rowField.name, 'model']} noStyle>
                                    <Input
                                      // 改模型名即生效模型变化，旧健康结论失效，清条目
                                      // （code-review item 495527f13465）
                                      onChange={() => clearHealthRow(`${index}-${rowField.key}`)}
                                      placeholder={
                                        roleModel
                                          ? intl.formatMessage(
                                              { id: 'settings.agents.rowModel.placeholderWithRoleDefault' },
                                              { model: roleModel },
                                            )
                                          // 无角色级缺省时按保存校验口径提示
                                          //（逐行须自带模型或依赖 Provider 默认
                                          // 模型；code-review item 7c607abbfc9b）
                                          : intl.formatMessage({ id: 'settings.agents.rowModel.placeholder' })
                                      }
                                    />
                                  </Form.Item>
                                </Col>
                                {/* 最近一次健康检测结果内联展示（口径同模型页签 4.1） */}
                                <Col flex="0 0 auto" style={{ maxWidth: 150 }}>
                                  {health?.display && (
                                    <Tooltip title={health.display.tooltip}>
                                      <Text
                                        data-testid={`health-row-result-${rowId}`}
                                        style={{
                                          color: health.display.kind === 'ok' ? DSH_SUCCESS : DSH_ERROR,
                                          fontSize: 12,
                                          whiteSpace: 'nowrap',
                                        }}
                                      >
                                        {health.display.short}
                                      </Text>
                                    </Tooltip>
                                  )}
                                </Col>
                                {/* 健康检测图标按钮：32px 列，置于删除图标之前（spec 4.2） */}
                                <Col flex="32px" style={{ textAlign: 'right' }}>
                                  <Button
                                    type="text"
                                    size="small"
                                    icon={<HeartOutlined />}
                                    data-testid={`health-row-btn-${rowId}`}
                                    title={intl.formatMessage({ id: 'settings.agents.healthCheck.title' })}
                                    aria-label={intl.formatMessage({ id: 'settings.agents.healthCheck.title' })}
                                    loading={!!health?.loading}
                                    disabled={!!health?.loading}
                                    onClick={() => runRowHealthCheck(index, rIdx, `${index}-${rowField.key}`)}
                                  />
                                </Col>
                                <Col flex="32px" style={{ textAlign: 'right' }}>
                                  <Button
                                    type="text"
                                    danger
                                    icon={<MinusCircleOutlined />}
                                    title={intl.formatMessage({ id: 'settings.agents.deleteRow.title' })}
                                    aria-label={intl.formatMessage({ id: 'settings.agents.deleteRow.title' })}
                                    onClick={() => {
                                      removeRow(rIdx);
                                      // 清除被删行的健康检测条目（code-review item
                                      // 0f5501b57f78）：组合键不随位置迁移被覆盖，
                                      // 须显式清除
                                      clearHealthRow(`${index}-${rowField.key}`);
                                    }}
                                  />
                                </Col>
                              </Row>
                            );
                        });
                        return (
                          <>
                            {/* 行 fields 快照经 RowFieldsSync 在 effect 内写入 rowFieldsRef
                                （渲染保持纯净，见 RowFieldsSync 注释）；清理 healthRows 仍按
                                「行位置 → key」映射（code-review item 46bf16b0f8df） */}
                            <RowFieldsSync index={index} fields={rowFields} target={rowFieldsRef} />
                            {isMobile ? (
                              <div style={{ position: 'relative' }}>
                                {/* 候选链优先级链轨（移动端）：序号徽后的竖向细线连接
                                    各行，回退顺序成为可见结构；灰卡上分栏线档（黑 8%）
                                    不可辨，升次级边框档（黑 10%，theme.ts 边框双档） */}
                                {rowFields.length > 1 && (
                                  <div
                                    aria-hidden
                                    style={{
                                      position: 'absolute',
                                      left: 9,
                                      top: 24,
                                      bottom: 26,
                                      width: 2,
                                      background: DSH_BORDER_SECONDARY,
                                    }}
                                  />
                                )}
                                {rowNodes}
                              </div>
                            ) : (
                              rowNodes
                            )}
                            <Button
                              type="dashed"
                              onClick={() => addRow({ provider: '', model: '' })}
                              block
                              icon={<PlusOutlined />}
                            >
                              {intl.formatMessage({ id: 'settings.agents.addRow' })}
                            </Button>
                          </>
                        );
                      }}
                    </Form.List>
                    </div>
                  </Card>
                );
              })}
              {/* 保存按钮行复用统一常量（code-review item 7c1311483b0a）：与其余六个
                  设置面板同一写法，项目/非项目两分支间距一致，避免视觉漂移。移动端
                  改底部吸附保存条（原型定稿）：13 卡长页保存不依赖滚到页尾；sticky
                  占据文档流不永久遮挡内容。负边距两端耦合 index.tsx 移动端右栏
                  padding '12px 4px 24px'（-4 吃横距、-24 吃底距落页底），右栏
                  padding 调整须同步本处；圆角随壳卡灰底准例 10px 收口。 */}
              <div style={buildSaveRowStyle(isMobile, project)}>
                {project && onConfigSynced && (
                  <SyncFromUserButton project={project} page="agents" onSynced={onConfigSynced} />
                )}
                <Button
                  type="primary"
                  style={isMobile ? { flex: 1 } : undefined}
                  onClick={handleSave}
                  loading={saving}
                  disabled={saving}
                >
                  {intl.formatMessage({ id: 'settings.agents.save' })}
                </Button>
              </div>
            </>
          )}
        </Form.List>
      </Form>
      <QuickAssignModal
        open={quickAssignOpen}
        project={project}
        projects={projects}
        providers={providers}
        onCancel={() => setQuickAssignOpen(false)}
        onApplied={onQuickAssignApplied}
      />
    </div>
  );
}
