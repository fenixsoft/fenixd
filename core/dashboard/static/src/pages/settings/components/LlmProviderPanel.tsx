import { App, Button, Card, Col, Form, Input, InputNumber, Popconfirm, Row, Space, Switch, Tooltip, Typography } from 'antd';
import { DownOutlined, HeartOutlined, MinusCircleOutlined, PlusOutlined, RightOutlined } from '@ant-design/icons';
import { useIntl } from '@umijs/max';
import { useEffect, useRef, useState } from 'react';
import { checkLlmHealth } from '@/services/dashboard';
import type { ConfigData, LlmProvider, ProviderBillingPrice } from '@/services/dashboard';
import { toHealthDisplay, type HealthCheckDisplay } from '@/utils/llmHealth';
// dashboard-dark-theme 4.2：theme.ts 常量消费改引 global.less 主题 CSS 变量
// （值源 theme.ts 档位镜像：浅档与原字面值逐字节一致、深档=D2 映射；var()
// 形态使切档零 React 参与即时生效，同名局部常量保持既有消费点字面不变）。
const DSH_ERROR = 'var(--fenix-error)';
const DSH_SUCCESS = 'var(--fenix-success)';
const DSH_BORDER_SECONDARY = 'var(--fenix-border-secondary)';

import SyncFromUserButton from './SyncFromUserButton';
import { SETTINGS_ACTIONS_ROW_STYLE } from '../styles';
import { usePanelDirty } from '../panelDirty';
import { useGatedFormPanel } from '../useGatedFormPanel';

const { Text } = Typography;

// env 对象 ↔ 编辑行数组（Form.List 需要数组形态）
interface EnvEntry {
  key: string;
  value: string;
}

// improve-provider-billing-config（task 3.3）：价格行编辑值（归属所在卡片，
// 无 provider 字段；四项单价允许空，保存时校验）
interface PriceRowValues {
  model?: string;
  // 四项单价运行时可为字符串形态：价格 InputNumber 的 parser 返回字符串
  // （JSX 处 InputNumber<number | string>），form store 可残留空串与 "1.2"
  // 等字符串——类型声明须与运行时一致，否则 isBlankPriceRow /
  // beforeValidate 的 `v === ''` 守卫被 tsc 判恒假（TS2367），误导后续维护
  // 者按 number-only 语义删掉看似恒假的守卫（code-review item
  // fc413acb0527）。保存链路统一 Number() 收敛（beforeValidate 拦不可解析、
  // toProviders 落盘前转换），此处不收敛。
  input_per_million?: number | string | null;
  output_per_million?: number | string | null;
  cache_read_per_million?: number | string | null;
  cache_creation_per_million?: number | string | null;
}

interface ProviderRowValues extends Partial<LlmProvider> {
  envEntries?: EnvEntry[];
  billingEnabled?: boolean;
  prices?: PriceRowValues[];
}

interface FormValues {
  providers: ProviderRowValues[];
}

// 四项单价字段（顺序固定；Form.Item label 作标题栏，布局范式同「名称 / Base URL」行）
// labelId 持目录键（渲染期经 intl 取文案），消费点见价格行 Form.Item 与保存前拦截
const PRICE_FIELDS: Array<{
  key: keyof PriceRowValues;
  labelId: string;
}> = [
  { key: 'input_per_million', labelId: 'settings.llm.priceField.input' },
  { key: 'output_per_million', labelId: 'settings.llm.priceField.output' },
  { key: 'cache_read_per_million', labelId: 'settings.llm.priceField.cacheRead' },
  { key: 'cache_creation_per_million', labelId: 'settings.llm.priceField.cacheWrite' },
];

// 折叠区头部行样式（「启用计费」「自定义环境变量」共用）：整行可点切换展开
const COLLAPSE_HEADER_STYLE: React.CSSProperties = {
  display: 'flex',
  justifyContent: 'space-between',
  alignItems: 'center',
  cursor: 'pointer',
  userSelect: 'none',
  padding: '4px 0',
};

// 折叠箭头（展开 ↓ / 折叠 →）
function CollapseArrow({ open }: { open: boolean }) {
  return open ? (
    <DownOutlined style={{ color: 'var(--fenix-text-tertiary)', fontSize: 12 }} />
  ) : (
    <RightOutlined style={{ color: 'var(--fenix-text-tertiary)', fontSize: 12 }} />
  );
}

// 渲染后把活跃卡片 key 同步进 ref（供 handleSave 校验失败时一键展开折叠区）。
// 写 ref 必须落在 effect 内、渲染保持纯净（同 CodeFixProgressCard 约定：
// 渲染期写 ref 在并发渲染下可能带上被丢弃渲染的值）
function ActiveKeysSync({ keys, target }: { keys: number[]; target: { current: number[] } }) {
  useEffect(() => {
    target.current = keys;
  }, [target, keys]);
  return null;
}

function toEnvEntries(env?: Record<string, string>): EnvEntry[] {
  return Object.entries(env || {}).map(([key, value]) => ({ key, value }));
}

// 环境变量值脱敏启发式（code-review item 66fb800a55e7）：env 值是敏感凭据的
// 常见落点（*_TOKEN/*_KEY/*_SECRET/*_PASSWD 等），key 名命中时值输入框按密码态
// 渲染，与同卡片 API Key 字段的 Input.Password 脱敏口径对齐；其余变量保持明文。
const SENSITIVE_ENV_KEY_RE = /(token|key|secret|passwd|password)/i;

function isSensitiveEnvKey(key: string | undefined): boolean {
  return !!key && SENSITIVE_ENV_KEY_RE.test(key);
}

// 该卡片的内嵌价格行（billing.prices 直接回填，无 provider 字段）
function pricesForProvider(prices: PriceRowValues[] | undefined): PriceRowValues[] {
  return (prices || []).map((p) => ({ ...p }));
}

// provider 行 → 表单值单源构建（code-review item b5c2b4e67d3b，比照
// StaleCodeSelfhealPanel 的 buildScsFormValues 同族约定）：initialValues 与
// 回填 effect 原各内联一份完全相同的映射，行对象增删派生字段时漏改一处即
// 初值与回填值分叉——抽单源两处共用。
function buildProvidersFormValues(providers: LlmProvider[] | undefined) {
  return {
    providers: (providers || []).map((p) => ({
      ...p,
      envEntries: toEnvEntries(p.env),
      billingEnabled: p.billing?.enabled ?? false,
      prices: pricesForProvider(p.billing?.prices),
    })),
  };
}

// 完全空的价格行（无模型名且四项单价全空）——保存时先行剔除，避免阻塞校验
function isBlankPriceRow(r: PriceRowValues | undefined): boolean {
  if (!r) return true;
  if ((r.model || '').trim()) return false;
  return [r.input_per_million, r.output_per_million, r.cache_read_per_million, r.cache_creation_per_million]
    .every((v) => v == null || v === '');
}

function toProviders(values: FormValues): LlmProvider[] {
  // 剥离回填时 spread 进行对象的旧 env/billing 键（code-review item 6f3dd544086b）：
  // initialValues/回填 effect 用 { ...p, ... } 构造行对象，旧 env/billing 作为
  // inert 键留在 store 里并经 validateFields 回流；billing 下方无条件覆盖本无碍，
  // 但 env 仅在非空时覆盖——删空全部环境变量行后 env={} 会跳过赋值，rest.env
  // 仍是旧对象被整体写回，删除操作被静默吞掉。故解构时同步剥离两键。
  return values.providers.map(({ prices, envEntries, billingEnabled, env: _staleEnv, billing: _staleBilling, ...rest }) => {
    const env: Record<string, string> = {};
    (envEntries || []).forEach((e) => {
      const k = (e?.key || '').trim();
      // 值保留原始形态不 trim（键仍 trim 用于判重归一）：后端仅要求值为
      // 字符串，首尾空白/末尾换行属用户输入，静默改写致界面/回读不一致。
      const v = e?.value ?? '';
      // 保留空值条目（code-review item 2606c79ffa80）：键有值空是合法语义
      //（部分工具区分「未设置」与「空串」，如清空代理变量），旧条件 `k && v`
      // 会把它静默吞掉，保存成功但回读丢失；后端 env 仅要求值为 str
      //（core/config.py），空串合法。重复键已由 handleSave 保存前拦截，
      // 此处不存在静默覆盖。
      if (k) env[k] = v;
    });
    // improve-provider-billing-config（task 3.4）：价格行写入 providers[i].billing
    // 内嵌结构；卡片开关关闭时不携带生效价格行（enabled: false + 空 prices）——
    // 此处显式置空，不依赖「prices Form.List 已随开关条件卸载、validateFields
    // 解析值不含未注册字段」的 rc-field-form 隐式语义。
    const cardPrices: ProviderBillingPrice[] = (billingEnabled ? prices || [] : [])
      .filter((r) => !isBlankPriceRow(r))
      .map((r) => ({
        model: (r.model || '').trim(),
        // 保存前 validateFields 已保证四项单价必填，beforeValidate 的
        // Number()+isFinite 拦截已保证可解析（item 80ede6245f6d）；此处显式
        // Number() 收敛残存的字符串形态，不再盲 as number 强转
        input_per_million: Number(r.input_per_million),
        output_per_million: Number(r.output_per_million),
        cache_read_per_million: Number(r.cache_read_per_million),
        cache_creation_per_million: Number(r.cache_creation_per_million),
      }));
    // 旧 env/billing 已剥离（见上），env/billing 均无条件覆盖写入：
    // env={}（用户删空全部环境变量行）也必须落盘，否则删除操作静默失效
    //（item 6f3dd544086b 的缺陷本体）。
    return { ...rest, env, billing: { enabled: !!billingEnabled, prices: cardPrices } } as LlmProvider;
  });
}

// 行身份串（item 728382baa797）：runHealthCheck 实际检测的三个字段拼接——
// 回填等长整值替换时 rc-field-form 按位置复用行 key，healthMap 按 field.key
// 缓存的旧检测结果会原样留给换掉的新行，需逐行比对身份后再清理
function healthRowIdentity(p: ProviderRowValues | undefined): string {
  return [p?.baseurl, p?.apikey, p?.model].map((v) => (v || '').trim()).join('\n');
}

interface LlmProviderPanelProps {
  config: ConfigData;
  onSave: (values: Partial<ConfigData>) => Promise<boolean>;
  /** 当前项目名；项目级作用域才显示「同步用户级设置」按钮 */
  project?: string;
  /** 同步成功后回填配置（父组件 setConfig 驱动表单刷新） */
  onConfigSynced?: (config: ConfigData) => void;
}

export default function LlmProviderPanel({ config, onSave, project, onConfigSynced }: LlmProviderPanelProps) {
  const { message } = App.useApp();
  const intl = useIntl();
  const [form] = Form.useForm();
  // 用户编辑置脏：切页签/作用域前由 index 经 anyPanelDirty 弹丢弃确认
  // （code-review item 8a3eb01dc2b9）
  const { setDirty } = usePanelDirty();
  // 观察整个 providers 数组以驱动每张卡片「启用计费」开关对价格区的显隐
  const providersWatch = Form.useWatch('providers', form);
  // 每卡片两个折叠区（环境变量 / 计费价格）的展开态，key=Form.List field.key
  // （稳定 id；删除卡片后残留条目无害）。默认全部折叠。
  const [envOpenMap, setEnvOpenMap] = useState<Record<number, boolean>>({});
  const [billingOpenMap, setBillingOpenMap] = useState<Record<number, boolean>>({});
  // 活跃卡片 key（由 ActiveKeysSync 渲染后写入）：校验失败时一键展开，
  // 让藏在折叠区的错误可见（折叠用 display 切换，字段恒注册，值与校验不受折叠影响）
  const activeKeysRef = useRef<number[]>([]);

  // 校验/拦截失败时展开全部折叠区——错误行（价格必填、重复 model）可能藏在
  // 折叠区内，不展开会让保存看起来「静默失败」
  const expandAllSections = () => {
    const allOpen: Record<number, boolean> = {};
    activeKeysRef.current.forEach((k) => {
      allOpen[k] = true;
    });
    setEnvOpenMap((m) => ({ ...m, ...allOpen }));
    setBillingOpenMap((m) => ({ ...m, ...allOpen }));
  };

  // 每张卡片的健康检测状态（key=Form.List field.key 稳定 id；仅保留最近一次
  // 结果，检测中 loading 禁重复点击——add-provider-health-check 4.1）
  const [healthMap, setHealthMap] = useState<
    Record<number, { loading: boolean; display?: HealthCheckDisplay }>
  >({});

  // 健康检测同帧重入守卫（code-review item eea9b5b7cbd1，比照 QualityPanel 的
  // installInFlight / useGatedFormPanel 的 savingRef 口径）：healthMap 的
  // loading state 渲染生效存在 React 调度间隙，拦不住同帧双击——checkLlmHealth
  // 是慢请求（含网关往返超时），同帧连点会并发发出多个检测请求（重复 toast +
  // last-write-wins 的检测结果）。按 field.key 记录在飞行、入口写读同帧原子
  // 短路；healthMap 的 loading 仍保留，仅作按钮 loading/disabled 视觉反馈。
  const healthCheckInFlightRef = useRef<Set<number>>(new Set());

  // 表单脚手架统一走 useGatedFormPanel（code-review item 5c5a259b8443）：
  // 序列化比较回填门控（原 item 5d6582ba9951）、savingRef 重入守卫（原 item
  // fe84991f84a0 / 41641b9b90a5）、校验/持久化分离（原 item 25f889b81633）由
  // hook 承载；本面板保留价格行/环境变量字段映射（buildProvidersFormValues /
  // toProviders）与保存前拦截规则（beforeValidate）。
  const { saving, initialValues, handleSave } = useGatedFormPanel({
    form,
    // llm?. 段缺失防护（code-review item a635f4d4c830，比照 ParallelSettingsPanel
    // item 60ae9a174a6c / TokenBudgetPanel item bf63df93837f 同族口径）：旧版本
    // 配置或接口降级响应可能缺 llm 段，首帧 buildValues 即执行本调用，直接解引用
    // 会抛 TypeError 白屏；缺段时回退空列表，buildProvidersFormValues 内部已有
    // (providers || []) 兜底。
    buildValues: () => buildProvidersFormValues(config.llm?.providers ?? []),
    backfillDeps: [config.llm?.providers],
    onSave,
    buildPayload: (values: FormValues) => ({ llm: { providers: toProviders(values) } }),
    // 保存入口、校验前的面板专属拦截：先剔除完全空的价格行（占位行），再做
    // 重复键/重复模型名检查；返回 false = 已提示并中止本次保存
    beforeValidate: () => {
      // 先剔除完全空的价格行（占位行），避免其阻塞整体校验；裁剪后不再自行
      // validateFields——handleSave 在本回调返回后统一执行一次全量校验并渲染
      // 错误提示（code-review item bc0a25ee3902：原先 fire-and-forget 的那次
      // 与 hook 校验重复且吞错，已删除）
      const snapshot = form.getFieldsValue(true);
      (snapshot?.providers || []).forEach((p: ProviderRowValues, i: number) => {
        const rows = Array.isArray(p?.prices) ? p.prices : [];
        const kept = rows.filter((r) => !isBlankPriceRow(r));
        if (kept.length !== rows.length) {
          form.setFieldValue(['providers', i, 'prices'], kept);
        }
      });
      // 同卡片重复 model 前端拦截（先于必填校验执行：spec「重复时保存被拦截并提示」，
      // 即使新增重复行尚未填价也给出明确提示；后端同样校验，双保险）
      const dupCheck = form.getFieldsValue(true);
      const dupRows = dupCheck?.providers || [];
      for (let i = 0; i < dupRows.length; i++) {
        const p = dupRows[i] as ProviderRowValues;
        // 自定义环境变量重复键拦截（code-review item 2606c79ffa80）：多条同键
        // 条目经对象字面量赋值后仅最后一行生效，界面所见两行与实际落盘一行
        // 不一致——保存前显式拦截（口径同下方重复 model 拦截；后端 env 只做
        // str 类型校验不查重，此为前端专属防线）。所有卡片均校验：环境变量
        // 不随计费开关卸载，与价格行口径不同。
        const seenEnvKeys = new Set<string>();
        for (const e of Array.isArray(p?.envEntries) ? p.envEntries : []) {
          const k = (e?.key || '').trim();
          if (!k) continue;
          if (seenEnvKeys.has(k)) {
            message.error(
              intl.formatMessage(
                { id: 'settings.llm.envKeyDuplicate' },
                { provider: p?.name || String(i + 1), key: k },
              )
            );
            expandAllSections(); // 重复行可能在折叠区内，展开让用户可见可改
            return false;
          }
          seenEnvKeys.add(k);
        }
        // 计费开关关闭的卡片跳过重复校验：此时价格 Form.List 已被条件卸载，
        // store 里 preserve 的隐藏行既不参与保存（toProviders 对关闭卡片
        // 显式落空 prices），用户也无界面路径查看/删除——若据此拦截保存，
        // 用户只能先打开开关才能修复。口径与实际保存保持一致。
        if (!p?.billingEnabled) continue;
        const cardPrices = (Array.isArray(p?.prices) ? p.prices : [])
          .filter((r) => !isBlankPriceRow(r));
        // 已启用计费但没有任何有效价格行拦截（code-review item 3803f05ae388）：
        // required 必填校验只作用于已渲染的行，删空全部价格行后 Form.List 为空
        // 即可通过校验，落盘 billing={enabled:true, prices:[]}——本地计价消费方
        // 遍历 prices 无命中行时按无成本处理，开关显示开启却没有任何成本产出且
        // 全程无提示。保存前显式拦截（口径同下方重复 model 拦截）。
        if (cardPrices.length === 0) {
          message.error(
            intl.formatMessage(
              { id: 'settings.llm.priceMissing' },
              { provider: p?.name || String(i + 1) },
            )
          );
          expandAllSections(); // 价格区可能在折叠区内，展开让用户可见可改
          return false;
        }
        const seen = new Set<string>();
        for (const row of cardPrices) {
          const model = (row?.model || '').trim();
          if (!model) continue;
          if (seen.has(model)) {
            message.error(
              intl.formatMessage(
                { id: 'settings.llm.priceDuplicate' },
                { provider: p?.name || String(i + 1), model },
              )
            );
            expandAllSections(); // 重复行可能在折叠区内，展开让用户可见可改
            return false;
          }
          seen.add(model);
        }
        // 单价数值合法性拦截（code-review item 80ede6245f6d）：InputNumber parser
        // 仅剥离非 [\d.] 字符，「1.2.3」这类多小数点输入会原样留存，required 只
        // 保证非空不保证可解析（NaN 也不算空）——盲强转后 NaN/字符串会原样写入
        // billing.prices，本地成本计算产出 NaN。保存前 Number()+isFinite 复核，
        // 非法即提示并中止本次保存（口径同上方重复 model 拦截：仅校验计费开启的
        // 卡片，关闭卡片的隐藏行既不可见也不参与保存）。
        for (const row of cardPrices) {
          for (const f of PRICE_FIELDS) {
            const v = row?.[f.key];
            if (v == null || v === '') continue; // 空值交由 required 必填校验提示
            if (Number.isFinite(Number(v))) continue;
            message.error(
              intl.formatMessage(
                { id: 'settings.llm.priceInvalid' },
                {
                  provider: p?.name || String(i + 1),
                  model: (row?.model || '').trim(),
                  field: intl.formatMessage({ id: f.labelId }),
                  value: String(v),
                },
              )
            );
            expandAllSections(); // 非法行可能在折叠区内，展开让用户可见可改
            return false;
          }
        }
      }
      return undefined; // 通过：显式收口（noImplicitReturns）
    },
    // 校验失败：展开全部折叠区，让藏在折叠区的错误（如价格行必填）可见
    // （antd 已在表单内渲染提示）
    onValidateError: expandAllSections,
    // 等长整值替换时 rc-field-form 按位置复用行 key（field.key 不变），而
    // healthMap 以 field.key 为键——载荷内容变化（如「同步用户级设置」拉平后
    // providers 数量不变但 provider/model 已换）会让换掉的新行原样继承旧行的
    // 健康徽标（旧配置的检测结果，item 728382baa797）。回填写入（apply）前先取
    // 当前各行身份串（runHealthCheck 实测的 baseurl/apikey/model），逐 index 与
    // 回填载荷比对，身份变化的行清掉对应 key 的缓存条目。envOpenMap/billingOpenMap
    // 是纯界面展开偏好（非数据派生），保留不动：回填刷新后折叠区维持用户
    // 原有的展开视野。
    onBackfill: (next, apply) => {
      const prevRows = (form.getFieldsValue(true)?.providers || []) as ProviderRowValues[];
      const nextRows = next.providers || [];
      apply();
      setHealthMap((m) => {
        // providers 数量变化（「同步用户级设置」等操作中间增删 provider）时，
        // 逐位比对必错位（item ff70835868ab）：前段身份未变行的徽标会被误清、
        // 或留下错位徽标。新集合下旧徽标本就不可信，直接整表清空（宁可丢徽标
        // 重测，不可保留错配结论）；等长替换才走下方逐位比对。
        if (prevRows.length !== nextRows.length) {
          return Object.keys(m).length > 0 ? {} : m;
        }
        let touched = false;
        const cleared = { ...m };
        activeKeysRef.current.forEach((k, i) => {
          if (cleared[k] === undefined) return;
          if (healthRowIdentity(prevRows[i]) === healthRowIdentity(nextRows[i])) return;
          delete cleared[k];
          touched = true;
        });
        return touched ? cleared : m;
      });
    },
  });
  // 清除单卡片健康检测条目（口径同 AgentModelPanel 行级清理 item 495527f13465）：
  // 检测结论是特定 baseurl/apikey/model 组合的一次性结论，原位改任一项后旧徽标
  // （可能是绿色「已验证」）不再代表当前配置，须清掉避免错配误导
  const clearHealthCard = (key: number) => {
    setHealthMap((m) => {
      if (!(key in m)) return m;
      const next = { ...m };
      delete next[key];
      return next;
    });
  };

  // 表单当前值直传（未保存修改即测）；Base URL / API Key / 默认模型名任一为空
  // 直接提示补齐、不发请求（spec「表单值不完整不发请求」）
  const runHealthCheck = async (field: { key: number; name: number }) => {
    const baseurl = (form.getFieldValue(['providers', field.name, 'baseurl']) || '').trim();
    const apikey = (form.getFieldValue(['providers', field.name, 'apikey']) || '').trim();
    const model = (form.getFieldValue(['providers', field.name, 'model']) || '').trim();
    const missing = [
      !baseurl && 'Base URL',
      !apikey && 'API Key',
      !model && intl.formatMessage({ id: 'settings.llm.modelLabel' }),
    ].filter(
      Boolean,
    );
    if (missing.length > 0) {
      message.warning(
        intl.formatMessage(
          { id: 'settings.llm.healthCheckMissing' },
          { fields: missing.join(intl.formatMessage({ id: 'settings.llm.listSeparator' })) },
        )
      );
      return;
    }
    // 同帧短路（item eea9b5b7cbd1）：前置补齐检查是同步代码、无调度间隙，守卫
    // 紧贴请求发起即可；ref 写读同帧原子，命中 = 该卡片已有检测在飞。命中不静默
    // 吞掉：在飞期间改动 baseurl/apikey/model 会经 clearHealthCard 删掉 healthMap
    // 条目、按钮 loading/disabled 随之消失，此时再点击会命中守卫，须给轻提示
    //（code-review item 31eb25117704）。ref 的 key 仍由在飞请求 finally 释放，
    // 不在 clearHealthCard 同步删（否则旧请求 finally 会误删新请求的在飞标记）
    if (healthCheckInFlightRef.current.has(field.key)) {
      message.info(intl.formatMessage({ id: 'settings.llm.healthCheckInFlight' }));
      return;
    }
    healthCheckInFlightRef.current.add(field.key);
    // 发起时捕获卡片身份串：await 返回后配置可能已被改（原位改 Base URL/API
    // Key/模型名、同步回填覆盖），旧结论（可能是绿色「已验证」）不再代表当前
    // 组合，写回前重算比对、不一致则丢弃（code-review item c761b15bf353，
    // 口径同 AgentModelPanel.runRowHealthCheck 的行参数指纹）
    const startIdentity = healthRowIdentity(
      form.getFieldValue(['providers', field.name]) as ProviderRowValues | undefined,
    );
    // 身份不一致时的统一丢弃：不写结论、不播按旧参数的 toast；条目已在飞期间
    // 被清（onChange/回填清理）则不复活，否则仅复位 loading 防按钮悬挂转圈
    const discardStale = () => {
      setHealthMap((m) => {
        if (!(field.key in m)) return m;
        return { ...m, [field.key]: { loading: false } };
      });
    };
    setHealthMap((m) => ({ ...m, [field.key]: { loading: true } }));
    try {
      const r = await checkLlmHealth({ baseurl, apikey, model });
      if (
        healthRowIdentity(
          form.getFieldValue(['providers', field.name]) as ProviderRowValues | undefined,
        ) !== startIdentity
      ) {
        discardStale();
        return;
      }
      const display = toHealthDisplay(r);
      setHealthMap((m) => {
        // 条目在飞期间已被清（onChange/回填清理）→ 丢弃，不复活过期徽标
        // （与 AgentModelPanel.runRowHealthCheck 写回守卫同口径，
        // code-review item d5322fde638d）
        if (!(field.key in m)) return m;
        return { ...m, [field.key]: { loading: false, display } };
      });
      if (r.ok) {
        message.success(
          intl.formatMessage(
            { id: 'settings.llm.healthCheckPassed' },
            { model, result: display.short },
          )
        );
      } else {
        message.error(
          intl.formatMessage(
            { id: 'settings.llm.healthCheckFailed' },
            { detail: `${r.error_kind || ''}${r.error ? `（${r.error}）` : ''}` },
          )
        );
      }
    } catch (e) {
      // 同成功路径：配置在飞期间已变则丢弃异常结论（item c761b15bf353）
      if (
        healthRowIdentity(
          form.getFieldValue(['providers', field.name]) as ProviderRowValues | undefined,
        ) !== startIdentity
      ) {
        discardStale();
        return;
      }
      const msg = e instanceof Error ? e.message : String(e);
      setHealthMap((m) => {
        // 同成功路径：条目在飞期间已被清 → 丢弃，不复活过期徽标
        if (!(field.key in m)) return m;
        return {
          ...m,
          [field.key]: { loading: false, display: { kind: 'fail', short: intl.formatMessage({ id: 'settings.llm.healthCheckErrorShort' }), tooltip: msg } },
        };
      });
      message.error(
        intl.formatMessage({ id: 'settings.llm.healthCheckRequestFailed' }, { message: msg })
      );
    } finally {
      healthCheckInFlightRef.current.delete(field.key);
    }
  };

  return (
    <div>
      <h3>{intl.formatMessage({ id: 'settings.llm.title' })}</h3>
      <Text type="secondary">{intl.formatMessage({ id: 'settings.llm.desc' })}</Text>
      <Form form={form} initialValues={initialValues} layout="vertical" onValuesChange={() => setDirty(true)} style={{ marginTop: 12 }}>
        <Form.List name="providers">
          {(fields, { add, remove }) => (
            <>
              {/* 渲染后收集活跃卡片 key（供 handleSave 校验失败时一键展开折叠区） */}
              <ActiveKeysSync keys={fields.map((f) => f.key)} target={activeKeysRef} />
              {fields.map((field, index) => {
                // 折叠态与概要计数（useWatch 驱动；field.key 为卡片稳定 id）
                const envOpen = !!envOpenMap[field.key];
                const billingOpen = !!billingOpenMap[field.key];
                const health = healthMap[field.key];
                const envCount = ((providersWatch?.[field.name]?.envEntries || []) as EnvEntry[]).filter(
                  (e) => (e?.key || '').trim(),
                ).length;
                const priceCount = ((providersWatch?.[field.name]?.prices || []) as PriceRowValues[]).filter(
                  (r) => !isBlankPriceRow(r),
                ).length;
                return (
                <Card
                  key={field.key}
                  style={{ marginBottom: 16 }}
                  title={`Provider ${index + 1}`}
                  extra={
                    <Space size={4}>
                      {/* 最近一次健康检测结果内联展示（成功绿/失败红，tooltip 完整错误） */}
                      {health?.display && (
                        <Tooltip title={health.display.tooltip}>
                          <Text
                            data-testid={`health-result-${index}`}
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
                      {/* 健康检测图标按钮：与模型分配页签行内按钮同款（心形+tooltip） */}
                      <Button
                        size="small"
                        type="text"
                        icon={<HeartOutlined />}
                        data-testid={`health-check-btn-${index}`}
                        title={intl.formatMessage({ id: 'settings.llm.healthCheck.title' })}
                        aria-label={intl.formatMessage({ id: 'settings.llm.healthCheck.title' })}
                        loading={!!health?.loading}
                        disabled={!!health?.loading}
                        onClick={() => runHealthCheck(field)}
                      />
                      <Popconfirm
                        title={intl.formatMessage({ id: 'settings.llm.deleteProviderConfirm' })}
                        onConfirm={() => remove(field.name)}
                        okText={intl.formatMessage({ id: 'settings.llm.deleteOk' })}
                        cancelText={intl.formatMessage({ id: 'settings.llm.cancel' })}
                      >
                        <Button
                          type="text"
                          danger
                          icon={<MinusCircleOutlined />}
                          title={intl.formatMessage({ id: 'settings.llm.deleteProvider' })}
                          aria-label={intl.formatMessage({ id: 'settings.llm.deleteProvider' })}
                        />
                      </Popconfirm>
                    </Space>
                  }
                >
                  {/* 名称 / Base URL / API Key / 默认模型名：标签与输入框同行
                      （单项 horizontal 覆盖 Form 的 vertical），labelCol 固定宽
                      保证四行输入框左缘对齐、等宽拉伸 */}
                  <Row gutter={16}>
                    <Col xs={24} md={12}>
                      <Form.Item
                        name={[field.name, 'name']}
                        label={intl.formatMessage({ id: 'settings.llm.nameLabel' })}
                        layout="horizontal"
                        labelCol={{ flex: '0 0 96px' }}
                        wrapperCol={{ flex: '1 1 0%' }}
                        rules={[{ required: true, message: intl.formatMessage({ id: 'settings.llm.nameRequired' }) }]}
                      >
                        <Input placeholder={intl.formatMessage({ id: 'settings.llm.namePlaceholder' })} />
                      </Form.Item>
                    </Col>
                    <Col xs={24} md={12}>
                      <Form.Item
                        name={[field.name, 'baseurl']}
                        label="Base URL"
                        layout="horizontal"
                        labelCol={{ flex: '0 0 96px' }}
                        wrapperCol={{ flex: '1 1 0%' }}
                        rules={[{ required: true, message: intl.formatMessage({ id: 'settings.llm.baseUrlRequired' }) }]}
                      >
                        <Input
                          // 改 Base URL 即检测目标变化，旧健康结论失效，清条目
                          // （code-review item c761b15bf353）
                          onChange={() => clearHealthCard(field.key)}
                          placeholder="https://api.openai.com/v1"
                        />
                      </Form.Item>
                    </Col>
                  </Row>
                  <Row gutter={16}>
                    <Col xs={24} md={12}>
                      <Form.Item
                        name={[field.name, 'apikey']}
                        label="API Key"
                        layout="horizontal"
                        labelCol={{ flex: '0 0 96px' }}
                        wrapperCol={{ flex: '1 1 0%' }}
                        rules={[{ required: true, message: intl.formatMessage({ id: 'settings.llm.apiKeyRequired' }) }]}
                      >
                        <Input.Password
                          // 非站点登录凭据，抑制浏览器保存密码提示与自动回填
                          // （code-review item 23e95e5945c3）
                          autoComplete="off"
                          // 改 API Key 即检测目标变化，旧健康结论失效，清条目
                          // （code-review item c761b15bf353）
                          onChange={() => clearHealthCard(field.key)}
                          placeholder="sk-..."
                        />
                      </Form.Item>
                    </Col>
                    <Col xs={24} md={12}>
                      <Form.Item
                        name={[field.name, 'model']}
                        label={intl.formatMessage({ id: 'settings.llm.modelLabel' })}
                        layout="horizontal"
                        labelCol={{ flex: '0 0 96px' }}
                        wrapperCol={{ flex: '1 1 0%' }}
                      >
                        <Input
                          // 改默认模型名即检测目标变化，旧健康结论失效，清条目
                          // （code-review item c761b15bf353）
                          onChange={() => clearHealthCard(field.key)}
                          placeholder="deepseek-v4-flash"
                        />
                      </Form.Item>
                    </Col>
                  </Row>
                  {/* 折叠区 1：自定义环境变量（默认折叠；display 切换保 Form.List
                      注册，折叠时值与校验不受影响——保存照常带上隐藏行） */}
                  <div
                    style={COLLAPSE_HEADER_STYLE}
                    onClick={() => setEnvOpenMap((m) => ({ ...m, [field.key]: !m[field.key] }))}
                    onKeyDown={(e) => {
                      // 键盘可达（code-review item bc2a9b78c985）：role=button+tabIndex
                      // 先例 activities 页 anchorActivate 口径；仅 Enter/Space 激活，
                      // Space preventDefault 防触发同时滚动页面；target 守卫防嵌套
                      // 控件（计费开关）的 keydown 冒泡误触发折叠切换
                      if ((e.key === 'Enter' || e.key === ' ') && e.target === e.currentTarget) {
                        e.preventDefault();
                        setEnvOpenMap((m) => ({ ...m, [field.key]: !m[field.key] }));
                      }
                    }}
                    role="button"
                    tabIndex={0}
                    aria-expanded={envOpen}
                    data-testid={`env-collapse-${index}`}
                  >
                    <span>
                      {intl.formatMessage({ id: 'settings.llm.envTitle' })}
                      <span className="label-note">
                        {intl.formatMessage({ id: 'settings.llm.envNote' })}
                      </span>
                      {!envOpen && envCount > 0 && (
                        <span className="label-note" style={{ marginLeft: 8 }}>
                          {intl.formatMessage({ id: 'settings.llm.envCount' }, { count: String(envCount) })}
                        </span>
                      )}
                    </span>
                    <CollapseArrow open={envOpen} />
                  </div>
                  <div style={{ display: envOpen ? undefined : 'none', marginBottom: 16, marginTop: 8 }}>
                    <Form.List name={[field.name, 'envEntries']}>
                      {(envFields, { add: addEnv, remove: removeEnv }) => (
                        <>
                          {envFields.map((envField) => {
                            // 敏感 env 值掩码（item 66fb800a55e7）：key 名命中敏感词
                            // 时值框按密码态渲染；useWatch 驱动，随 key 输入实时切换
                            const envRow = ((providersWatch?.[field.name]?.envEntries || []) as EnvEntry[])[
                              envField.name
                            ];
                            const maskEnvValue = isSensitiveEnvKey(envRow?.key);
                            return (
                            <Row key={envField.key} gutter={8} align="middle" style={{ marginBottom: 8 }}>
                              <Col xs={11} md={12}>
                                <Form.Item name={[envField.name, 'key']} noStyle>
                                  <Input placeholder={intl.formatMessage({ id: 'settings.llm.envKeyPlaceholder' })} />
                                </Form.Item>
                              </Col>
                              <Col xs={10} md={11}>
                                <Form.Item name={[envField.name, 'value']} noStyle>
                                  {maskEnvValue ? (
                                    <Input.Password
                                      // 非站点登录凭据，抑制浏览器保存密码提示与自动回填
                                      // （口径同上方 API Key，item 23e95e5945c3）
                                      autoComplete="off"
                                      placeholder={intl.formatMessage({ id: 'settings.llm.envValuePlaceholder' })}
                                    />
                                  ) : (
                                    <Input placeholder={intl.formatMessage({ id: 'settings.llm.envValuePlaceholder' })} />
                                  )}
                                </Form.Item>
                              </Col>
                              <Col xs={3} md={1} style={{ textAlign: 'right' }}>
                                <Button
                                  type="text"
                                  danger
                                  icon={<MinusCircleOutlined />}
                                  aria-label={intl.formatMessage({ id: 'settings.llm.deleteEnvRow' }, { index: String(envField.name + 1) })}
                                  onClick={() => removeEnv(envField.name)}
                                />
                              </Col>
                            </Row>
                            );
                          })}
                          <Button type="dashed" onClick={() => addEnv()} block icon={<PlusOutlined />}>
                            {intl.formatMessage({ id: 'settings.llm.addEnv' })}
                          </Button>
                        </>
                      )}
                    </Form.List>
                  </div>
                  {/* 折叠区 2：启用计费（task 3.2 开关 + 折叠箭头同行；开关开启
                      自动展开价格编辑区；点开关不触发折叠切换） */}
                  <div
                    style={COLLAPSE_HEADER_STYLE}
                    onClick={() => setBillingOpenMap((m) => ({ ...m, [field.key]: !m[field.key] }))}
                    onKeyDown={(e) => {
                      // 键盘可达（bc2a9b78c985）：同上 env 折叠头口径；target 守卫
                      // 防开关自身键盘激活的 keydown 冒泡双触发折叠切换
                      if ((e.key === 'Enter' || e.key === ' ') && e.target === e.currentTarget) {
                        e.preventDefault();
                        setBillingOpenMap((m) => ({ ...m, [field.key]: !m[field.key] }));
                      }
                    }}
                    role="button"
                    tabIndex={0}
                    aria-expanded={billingOpen}
                    data-testid={`billing-collapse-${index}`}
                  >
                    <span>
                      <Form.Item
                        name={[field.name, 'billingEnabled']}
                        valuePropName="checked"
                        noStyle
                      >
                        <Switch
                          data-testid={`billing-switch-${index}`}
                          onClick={(_, e) => e.stopPropagation()}
                          onChange={(checked) => {
                            // 开启计费：自动展开价格区；若无有效价格行则自动补
                            // 一行（预填卡片默认模型名），免手工点击。跳过判断
                            // 剔除全空白占位行（口径同保存链路 isBlankPriceRow
                            // 剔除，code-review item fd1f67a74b1a）
                            if (!checked) return;
                            setBillingOpenMap((m) => ({ ...m, [field.key]: true }));
                            const prices = form.getFieldValue(['providers', field.name, 'prices']);
                            if (Array.isArray(prices) && prices.some((r: PriceRowValues) => !isBlankPriceRow(r))) return;
                            const cardModel = form.getFieldValue(['providers', field.name, 'model']) || '';
                            form.setFieldValue(['providers', field.name, 'prices'], [{ model: cardModel }]);
                          }}
                        />
                      </Form.Item>
                      <span style={{ marginLeft: 8 }}>
                        {intl.formatMessage({ id: 'settings.llm.billingTitle' })}
                        <span className="label-note">
                          {intl.formatMessage({ id: 'settings.llm.billingNote' })}
                        </span>
                      </span>
                      {!billingOpen && priceCount > 0 && (
                        <span className="label-note" style={{ marginLeft: 8 }}>
                          {intl.formatMessage({ id: 'settings.llm.priceCount' }, { count: String(priceCount) })}
                        </span>
                      )}
                    </span>
                    <CollapseArrow open={billingOpen} />
                  </div>
                  {/* 价格编辑区：开关开启且折叠展开时可见。外层 display 保
                      Form.List 恒注册——折叠不丢行、校验照常（开关关闭仍条件
                      渲染，与旧语义一致：关=不带价格行保存） */}
                  <div style={{ display: billingOpen ? undefined : 'none' }}>
                    {!!(providersWatch?.[field.name]?.billingEnabled) && (
                      <Form.List name={[field.name, 'prices']}>
                        {(priceFields, { add: addPrice, remove: removePrice }) => (
                          <>
                            {priceFields.map((priceField, rowIndex) => (
                              <div
                                key={priceField.key}
                                className="billing-price-row"
                                style={{
                                  border: `1px solid ${DSH_BORDER_SECONDARY}`,
                                  borderRadius: 8,
                                  padding: '4px 12px 0',
                                  marginBottom: 12,
                                }}
                              >
                                <Row gutter={16} align="middle">
                                  <Col xs={23} md={23}>
                                    <Form.Item
                                      name={[priceField.name, 'model']}
                                      label={intl.formatMessage({ id: 'settings.llm.priceModelLabel' })}
                                      rules={[{ required: true, message: intl.formatMessage({ id: 'settings.llm.priceModelRequired' }) }]}
                                    >
                                      <Input placeholder={intl.formatMessage({ id: 'settings.llm.priceModelPlaceholder' })} />
                                    </Form.Item>
                                  </Col>
                                  {/* 删除符号占 1 格，其余宽度给模型名；行高 86（Form.Item 62
                                      + 底 margin 24）居中下 marginTop 6 使按钮与「模型名」
                                      输入框垂直居中对齐（按钮中心 = (86-32-6)/2+6+16 = 46） */}
                                  <Col xs={1} md={1} style={{ textAlign: 'right', marginTop: 6 }}>
                                    <Button
                                      type="text"
                                      danger
                                      icon={<MinusCircleOutlined />}
                                      aria-label={intl.formatMessage({ id: 'settings.llm.deletePriceRow' }, { index: String(rowIndex + 1) })}
                                      onClick={() => removePrice(priceField.name)}
                                    />
                                  </Col>
                                </Row>
                                <Row gutter={16}>
                                  {PRICE_FIELDS.map((f) => (
                                    <Col xs={12} md={12} key={f.key}>
                                      <Form.Item
                                        name={[priceField.name, f.key]}
                                        label={
                                          <>
                                            {intl.formatMessage({ id: f.labelId })}
                                            <span className="label-note">($/1M tokens)</span>
                                          </>
                                        }
                                        rules={[
                                          {
                                            required: true,
                                            message: intl.formatMessage(
                                              { id: 'settings.llm.priceField.required' },
                                              { field: intl.formatMessage({ id: f.labelId }) },
                                            ),
                                          },
                                        ]}
                                      >
                                        <InputNumber<number | string>
                                          min={0}
                                          step={0.01}
                                          placeholder="0.00"
                                          style={{ width: '100%' }}
                                          controls={false}
                                          parser={(v) => (v == null ? '' : v.replace(/[^\d.]/g, ''))}
                                          title={intl.formatMessage(
                                            { id: 'settings.llm.priceField.title' },
                                            { field: intl.formatMessage({ id: f.labelId }) },
                                          )}
                                        />
                                      </Form.Item>
                                    </Col>
                                  ))}
                                </Row>
                              </div>
                            ))}
                            <Button
                              type="dashed"
                              onClick={() => {
                                // task 3.3：新增行自动预填卡片「默认模型名」（可修改）
                                const cardModel = form.getFieldValue(['providers', field.name, 'model']) || '';
                                addPrice({ model: cardModel });
                              }}
                              block
                              icon={<PlusOutlined />}
                            >
                              {intl.formatMessage({ id: 'settings.llm.addPrice' })}
                            </Button>
                          </>
                        )}
                      </Form.List>
                    )}
                  </div>
                </Card>
                );
              })}
              <Button
                type="dashed"
                onClick={() => add()}
                block
                icon={<PlusOutlined />}
                style={{ marginBottom: 16 }}
              >
                {intl.formatMessage({ id: 'settings.llm.addProvider' })}
              </Button>
            </>
          )}
        </Form.List>
        <div style={project ? SETTINGS_ACTIONS_ROW_STYLE : { textAlign: 'right', marginTop: 24 }}>
          {project && onConfigSynced && (
            <SyncFromUserButton project={project} page="llm" onSynced={onConfigSynced} />
          )}
          <Button type="primary" onClick={handleSave} loading={saving} disabled={saving}>
            {intl.formatMessage({ id: 'settings.llm.save' })}
          </Button>
        </div>
      </Form>
    </div>
  );
}
