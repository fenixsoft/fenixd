// 文案经 useIntl（i18n 修复轮 batch-S：本文件静态中文文案迁 i18n 目录）
import { useIntl } from '@umijs/max';
import { Card, Form, InputNumber, Select, Tag, Typography } from 'antd';
import { forwardRef, useCallback, useEffect, useImperativeHandle, useState } from 'react';
import type { ConfigData } from '@/services/dashboard';
import { getChainOverview } from '@/services/dashboard';
import type { ChainConfig, ChainOverviewData } from '@/services/dashboard';
import { usePanelDirty } from '../panelDirty';
import { useSectionBackfill } from '../useSectionBackfill';
import type { SettingsSectionHandle } from './settingsSection';

const { Text } = Typography;

// add-escalation-chain-admin-arbiter 5.3：chain 配置节缺省与
// ConfigLoader.get_chain_config 缺省一致（admin_attempts=2 /
// arbiter_rulings=3 / reset_window_days=7 / blacklist=[]）。
// arbiter_rulings 缺省 2→3（2026-11-03 用户定调）：第二次裁决仍白名单外时
// 留第三次自主处置机会，不提前落人工。
const CHAIN_DEFAULTS: Required<ChainConfig> = {
  admin_attempts: 2,
  arbiter_rulings: 3,
  reset_window_days: 7,
  blacklist: [],
};

// 运行时水位轮询周期：与链头每次判定即时解析配置的热更新同拍——保存生效
// 后下一轮轮询即可观测新水位
const STATUS_REFRESH_MS = 30_000;

// blacklist 表单数组字段走 Form.List 的空态守卫值
const EMPTY_BLACKLIST: string[] = [];

// YAML 手编可能写入数字等非字符串条目，原样回填/提交时 sig.trim() 会抛
// TypeError 被 collect 的 catch 吞成「校验失败」误导提示——统一过滤非法
// 元素并归一为去空白的字符串（code-review item 8b0511acb2dd）
function normalizeBlacklistEntries(raw: unknown): string[] {
  if (!Array.isArray(raw)) return EMPTY_BLACKLIST;
  return raw
    .filter((sig): sig is string | number => typeof sig === 'string' || typeof sig === 'number')
    .map((sig) => String(sig).trim())
    .filter(Boolean);
}

// 四键表单映射单源（config 取值 ?? 缺省）：initialValues 与回填 effect 共用
// （ArbiterPanel 同款范式，避免两份映射漏改一处导致初值与回填值分叉）
function buildChainFormValues(cfg: ConfigData['chain'] | undefined) {
  return {
    admin_attempts: cfg?.admin_attempts ?? CHAIN_DEFAULTS.admin_attempts,
    arbiter_rulings: cfg?.arbiter_rulings ?? CHAIN_DEFAULTS.arbiter_rulings,
    reset_window_days: cfg?.reset_window_days ?? CHAIN_DEFAULTS.reset_window_days,
    blacklist: normalizeBlacklistEntries(cfg?.blacklist),
  };
}

interface ChainPanelProps {
  config: ConfigData;
  /** 项目名（项目级作用域下取运行时水位；用户级不传） */
  project?: string;
}

// 处置链设置面板（add-escalation-chain-admin-arbiter 5.3）：四键配置（配额
// 两轴 + 复位窗 + 信号黑名单）+ 运行时水位只读摘要（30s 轮询）。配置写回走
// 页签唯一保存按钮（ArbiterPanel 同款 collect 句柄模式，2026-11-05 用户指令
// 「仲裁页签只留最下一个保存按钮」——本面板原保存钮为堆叠页最下一个，收口后
// 由父页签底部唯一按钮替代），本面板经 ref 暴露 collect() 由父页签校验并合并
// 提交；链头每次判定即时解析项目级配置，保存即热更新（无需重启）。
const ChainPanel = forwardRef<SettingsSectionHandle, ChainPanelProps>(
  function ChainPanel({ config, project }, ref) {
  const intl = useIntl();
  const [form] = Form.useForm();
  // 用户编辑置脏：切页签/作用域前由 index 经 anyPanelDirty 弹丢弃确认
  // （code-review item 8a3eb01dc2b9）
  const { setDirty } = usePanelDirty();

  // 回填门控收敛进 settingsSection 家族共用 hook（code-review item
  // d6be920823de）：本面板只保留 buildChainFormValues 映射，序列化比较、
  // 异常兜底（首帧 item fb5ffaf7ba2a / 回填 item 83842c2b2344）与 ref 记账
  // 时序由 hook 单源承载（原手抄版与 useGatedFormPanel 防护不对称）。
  const { initialValues } = useSectionBackfill(
    form,
    () => buildChainFormValues(config.chain),
    [config.chain],
  );

  // 页签唯一保存入口的收集句柄：校验通过返回本节补丁，失败返回 null
  // （antd 已在表单内渲染 explain-error，静默返回不落 console）
  useImperativeHandle(
    ref,
    () => ({
      collect: async () => {
        try {
          const values = await form.validateFields();
          return {
            chain: {
              admin_attempts: values.admin_attempts,
              arbiter_rulings: values.arbiter_rulings,
              reset_window_days: values.reset_window_days,
              // tokenSeparators（','/' '）拆分路径不 trim（rc-select 仅回车
              // 提交路径 trim），带空白的片段原样落值会与告警签名精确比对
              // 永远失配——提交前规范化：去首尾空白 + 去空串 + 去重
              // （code-review bcd06dd27a19）
              blacklist: Array.from(new Set(normalizeBlacklistEntries(values.blacklist))),
            },
          };
        } catch {
          return null;
        }
      },
    }),
    [form],
  );

  // 运行时水位只读摘要（恒 200 自含端点，失败静默为空态——非关键数据；
  // ArbiterPanel 的过期响应守卫同款：per-effect alive 判活，项目切换/卸载
  // 的迟到响应一律丢弃）
  const [status, setStatus] = useState<ChainOverviewData | null>(null);
  const loadStatus = useCallback(async (name?: string, isStale?: () => boolean) => {
    if (!name) return;
    try {
      const next = await getChainOverview(name);
      if (isStale?.()) return;
      setStatus(next);
    } catch {
      if (isStale?.()) return;
      setStatus(null);
    }
  }, []);
  useEffect(() => {
    if (!project) return;
    // 项目切换先复位水位卡再拉新数据：面板实例跨项目复用（index 未按 project
    // 加 key），不清空会在新项目响应返回前短暂错显上一项目 in_flight/queue 等
    // 水位（与 QualityPanel.setRegressionCfg(null) 切项目先复位口径对齐，
    // code-review item 5e2e78de4a26）
    setStatus(null);
    let alive = true;
    void loadStatus(project, () => !alive);
    // 30s 轮询：观测水位自然演进（在办件收口/配额累计），与处置链视图页同拍
    const timer = setInterval(() => void loadStatus(project, () => !alive), STATUS_REFRESH_MS);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, [loadStatus, project]);

  const summary = status?.summary;

  return (
    <div data-testid="chain-panel">
      <h3>{intl.formatMessage({ id: 'settings.chain.title' })}</h3>
      <Text type="secondary">
        {intl.formatMessage({ id: 'settings.chain.desc' })}
      </Text>
      <Form
        form={form}
        initialValues={initialValues}
        layout="vertical"
        onValuesChange={() => setDirty(true)}
      >
        <Card style={{ marginTop: 12 }}>
          <Form.Item
            name="admin_attempts"
            label={
              <>
                {intl.formatMessage({ id: 'settings.chain.adminQuota.label' })}
                <span className="label-note">（chain.admin_attempts）</span>
              </>
            }
            rules={[
              { required: true, message: intl.formatMessage({ id: 'settings.chain.adminQuota.required' }) },
              { type: 'integer', min: 1, message: intl.formatMessage({ id: 'settings.chain.rules.integerTimes' }) },
            ]}
            data-testid="chain-field-admin_attempts"
          >
            <InputNumber precision={0} style={{ width: '100%' }} addonAfter={intl.formatMessage({ id: 'settings.chain.unit.perSignature' })} />
          </Form.Item>
          <Text type="secondary">
            {intl.formatMessage({ id: 'settings.chain.adminQuota.desc' }, { count: CHAIN_DEFAULTS.admin_attempts })}
          </Text>

          <Form.Item
            name="arbiter_rulings"
            label={
              <>
                {intl.formatMessage({ id: 'settings.chain.arbiterQuota.label' })}
                <span className="label-note">（chain.arbiter_rulings）</span>
              </>
            }
            style={{ marginTop: 24 }}
            rules={[
              { required: true, message: intl.formatMessage({ id: 'settings.chain.arbiterQuota.required' }) },
              { type: 'integer', min: 1, message: intl.formatMessage({ id: 'settings.chain.rules.integerTimes' }) },
            ]}
            data-testid="chain-field-arbiter_rulings"
          >
            <InputNumber precision={0} style={{ width: '100%' }} addonAfter={intl.formatMessage({ id: 'settings.chain.unit.perSignature' })} />
          </Form.Item>
          <Text type="secondary">
            {intl.formatMessage({ id: 'settings.chain.arbiterQuota.desc' }, { count: CHAIN_DEFAULTS.arbiter_rulings })}
          </Text>

          <Form.Item
            name="reset_window_days"
            label={
              <>
                {intl.formatMessage({ id: 'settings.chain.resetWindow.label' })}
                <span className="label-note">（chain.reset_window_days）</span>
              </>
            }
            style={{ marginTop: 24 }}
            rules={[
              { required: true, message: intl.formatMessage({ id: 'settings.chain.resetWindow.required' }) },
              { type: 'integer', min: 1, message: intl.formatMessage({ id: 'settings.chain.rules.integerDays' }) },
            ]}
            data-testid="chain-field-reset_window_days"
          >
            <InputNumber precision={0} style={{ width: '100%' }} addonAfter={intl.formatMessage({ id: 'settings.chain.unit.days' })} />
          </Form.Item>
          <Text type="secondary">
            {intl.formatMessage({ id: 'settings.chain.resetWindow.desc' }, { count: CHAIN_DEFAULTS.reset_window_days })}
          </Text>

          <Form.Item
            name="blacklist"
            label={
              <>
                {intl.formatMessage({ id: 'settings.chain.blacklist.label' })}
                <span className="label-note">（chain.blacklist）</span>
              </>
            }
            style={{ marginTop: 24 }}
            data-testid="chain-field-blacklist"
          >
            <Select
              mode="tags"
              open={false}
              tokenSeparators={[',', ' ']}
              placeholder={intl.formatMessage({ id: 'settings.chain.blacklist.placeholder' })}
              data-testid="chain-blacklist-input"
            />
          </Form.Item>
          <Text type="secondary">
            {intl.formatMessage({ id: 'settings.chain.blacklist.desc' })}
          </Text>
        </Card>
      </Form>

      {project && (
        <Card style={{ marginTop: 12 }} data-testid="chain-status-card">
          <h4 style={{ marginTop: 0 }}>
            {intl.formatMessage({ id: 'settings.chain.status.title' }, { seconds: STATUS_REFRESH_MS / 1000 })}
          </h4>
          {summary ? (
            <Text type="secondary">
              {intl.formatMessage(
                { id: 'settings.chain.status.main' },
                { inFlight: summary.in_flight, queue: summary.queue, signatures: summary.signatures },
              )}
              {summary.quota_exhausted > 0
                ? intl.formatMessage({ id: 'settings.chain.status.quotaExhausted' }, { count: summary.quota_exhausted })
                : ''}
              {intl.formatMessage({ id: 'settings.chain.status.tail' }, { escalations: summary.escalations })}
            </Text>
          ) : (
            <Text type="secondary">{intl.formatMessage({ id: 'settings.chain.status.unavailable' })}</Text>
          )}
          <div style={{ marginTop: 8 }}>
            {/* YAML 手编可写入重复信号串，原始串作 key 会触发 React 重复
                key 告警——渲染前按 Set 去重，顺带消除展示层重复标签
                （code-review c72293477c8b） */}
            {Array.from(new Set(Array.isArray(config.chain?.blacklist) ? config.chain.blacklist : [])).map((sig) => (
              <Tag key={sig} color="red" data-testid="chain-blacklist-tag">
                {sig}
              </Tag>
            ))}
          </div>
        </Card>
      )}
    </div>
  );
  },
);

export default ChainPanel;
