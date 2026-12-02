// 文案经 useIntl（i18n 修复轮 batch-S：本文件静态中文文案迁 i18n 目录）
import { useIntl } from '@umijs/max';
import { Button, Card, Form, Radio, Typography } from 'antd';
import type { ConfigData } from '@/services/dashboard';
import SyncFromUserButton from './SyncFromUserButton';
import { SETTINGS_ACTIONS_ROW_STYLE } from '../styles';
import { usePanelDirty } from '../panelDirty';
import { useGatedFormPanel } from '../useGatedFormPanel';

const { Text } = Typography;

// 单选选项行样式收敛（code-review item 5184fd263e11）：4 组 × 2 行共 8 个
// 选项行重复书写两组静态内联样式（组内首行带下间距、次行不带）——抽模块级
// 常量单源，避免逐处漂移。
const RADIO_OPTION_ROW_SPACED_STYLE: React.CSSProperties = {
  display: 'block',
  marginBottom: 16,
};
const RADIO_OPTION_ROW_STYLE: React.CSSProperties = { display: 'block' };

// gates 缺省值单源（code-review item 3f618ddb51cb）：四个缺省值旧实现
// 在 useEffect 与 <Form initialValues> 中各写一份，只改一处会漂移——抽
// DEFAULT_GATES 常量 + gatesFormValues 构建函数供两处复用。
const DEFAULT_GATES = {
  promote_mode: 'auto',
  approve_mode: 'manual',
  spec_review_mode: 'auto',
  start_after_scope: 'dispatch',
} as const;

function gatesFormValues(gates: ConfigData['gates']) {
  return {
    promote_mode: gates.promote_mode || DEFAULT_GATES.promote_mode,
    approve_mode: gates.approve_mode || DEFAULT_GATES.approve_mode,
    spec_review_mode: gates.spec_review_mode || DEFAULT_GATES.spec_review_mode,
    start_after_scope: gates.start_after_scope || DEFAULT_GATES.start_after_scope,
  };
}

interface ApprovalModePanelProps {
  config: ConfigData;
  /** 父级 index.handleSave（返回 Promise<boolean>），与 useGatedFormPanel
   *  onSave 契约同型（Promise<boolean | void>）——收窄为 Promise<void> 会在
   *  渲染处产生 TS2322（BranchGcPanel 头注点名的同款历史误差，本面板不新增）。 */
  onSave: (values: Partial<ConfigData>) => Promise<boolean | void>;
  /** 当前项目名；项目级作用域才显示「同步用户级设置」按钮 */
  project?: string;
  /** 同步成功后回填配置（父组件 setConfig 驱动表单刷新） */
  onConfigSynced?: (config: ConfigData) => void;
}

export default function ApprovalModePanel({ config, onSave, project, onConfigSynced }: ApprovalModePanelProps) {
  const intl = useIntl();
  const [form] = Form.useForm();
  // 用户编辑置脏：切页签/作用域前由 index 经 anyPanelDirty 弹丢弃确认
  // （code-review item 8a3eb01dc2b9）
  const { setDirty } = usePanelDirty();
  // 表单脚手架统一走 useGatedFormPanel（code-review item 5c5a259b8443，本面板
  // 由 item bcb1a46e7b69 收敛）：savingRef 保存重入守卫（原 item 589c1c98c5a4，
  // saving 期间按钮置 loading/disabled 并在入口短路）、buildValues 产物序列化
  // 比较的回填门控（原 item a8786c075c4f：config.gates 引用变化但内容相同时
  // ——保存后父组件 setConfig 重载、其它面板保存触发的刷新——不无条件
  // setFieldsValue，不静默丢弃用户尚未保存的单选修改；「同步用户级设置」等
  // 显式操作带来的是真正内容变化，序列化值不同，仍会回填覆盖）、校验与持久化
  // 分离的 handleSave（原 item 568b0ff8cce2：校验失败 antd 已在表单内渲染
  // 提示，静默返回不落 console）均由 hook 承载；本面板只保留 gates 字段映射
  // （gatesFormValues）与保存载荷组装（gates 四键）。
  const { saving, initialValues, handleSave } = useGatedFormPanel({
    form,
    // gates 段空值防护（item 3c4ad5353e36，比照 AgentModelPanel 的 agents 兜底
    // 口径）：降级响应可能缺 gates 段，直接传入会在 gatesFormValues 内解引用
    // 抛 TypeError 首帧白屏，`?? {}` 交给缺省兜底（GatesConfig 全字段可选）
    buildValues: () => gatesFormValues(config.gates ?? {}),
    backfillDeps: [config.gates],
    onSave,
    buildPayload: (values): Partial<ConfigData> => ({
      // add-spec-review-gate（task 5.2）：保存载荷 MUST 同时提交新键与既有
      // approve_mode/promote_mode——后端按 patch 整段合并，缺键会被 _deep_merge_managed
      // 视作「未提交」保留原值，但并发/双轨写入时整段覆盖有丢失既有设置的风险。
      gates: {
        promote_mode: values.promote_mode,
        approve_mode: values.approve_mode,
        spec_review_mode: values.spec_review_mode,
        start_after_scope: values.start_after_scope,
      },
    }),
  });

  return (
    <div>
      <h3>{intl.formatMessage({ id: 'settings.approval.title' })}</h3>
      <Text type="secondary">
        {intl.formatMessage({ id: 'settings.approval.desc' })}
      </Text>
      <Card style={{ marginTop: 12 }}>
        <Form
          form={form}
          initialValues={initialValues}
          layout="vertical"
          onValuesChange={() => setDirty(true)}
        >
          {/* 草稿晋升模式（add-draft-promotion-gate D5，值语义对齐 approve_mode） */}
          {/* 说明文字置于 label 内标题下方第二行（用户要求）。仍不可放 children：
              antd v6 的 Form.Item 仅在 children 为单个合法元素时注入 value/onChange，
              说明文字与 Radio.Group 并列会让四组单选与表单脱钩，validateFields 拿到
              的是回填旧值，保存静默丢弃用户修改（code-review item 36cb4a8a8641）。 */}
          <Form.Item
            name="promote_mode"
            label={
              // 外层 block 容器：antd label 是 inline-flex，直接并列两个 block
              // 会被当作两个 flex item 排成左右两栏（实测截图），包一层让其垂直堆叠
              <span style={{ display: 'block' }}>
                <span style={{ display: 'block' }}>
                  {intl.formatMessage({ id: 'settings.approval.promote.label' })}
                  <span className="label-note">（gates.promote_mode）</span>
                </span>
                <Text type="secondary" style={{ display: 'block', fontWeight: 400 }}>
                  {intl.formatMessage({ id: 'settings.approval.promote.desc' })}
                </Text>
              </span>
            }
            rules={[{ required: true, message: intl.formatMessage({ id: 'settings.approval.promote.required' }) }]}
          >
            <Radio.Group>
              <div style={RADIO_OPTION_ROW_SPACED_STYLE}>
                <Radio value="manual">
                  <strong>manual</strong> — {intl.formatMessage({ id: 'settings.approval.promote.manual' })}
                  <div>
                    <Text type="secondary">
                      {intl.formatMessage({ id: 'settings.approval.promote.manualDesc' })}
                    </Text>
                  </div>
                </Radio>
              </div>
              <div style={RADIO_OPTION_ROW_STYLE}>
                <Radio value="auto">
                  <strong>auto</strong> — {intl.formatMessage({ id: 'settings.approval.promote.auto' })}
                  <div>
                    <Text type="secondary">
                      {intl.formatMessage({ id: 'settings.approval.promote.autoDesc' })}
                    </Text>
                  </div>
                </Radio>
              </div>
            </Radio.Group>
          </Form.Item>
          {/* SPEC 方案评审（add-spec-review-gate D2/D3/D11，置于草稿晋升相邻位置） */}
          <Form.Item
            name="spec_review_mode"
            label={
              <span style={{ display: 'block' }}>
                <span style={{ display: 'block' }}>
                  {intl.formatMessage({ id: 'settings.approval.review.label' })}
                  <span className="label-note">（gates.spec_review_mode）</span>
                </span>
                <Text type="secondary" style={{ display: 'block', fontWeight: 400 }}>
                  {intl.formatMessage({ id: 'settings.approval.review.desc' })}
                </Text>
              </span>
            }
            rules={[{ required: true, message: intl.formatMessage({ id: 'settings.approval.review.required' }) }]}
          >
            <Radio.Group>
              <div style={RADIO_OPTION_ROW_SPACED_STYLE}>
                <Radio value="auto">
                  <strong>auto</strong> — {intl.formatMessage({ id: 'settings.approval.review.auto' })}
                  <div>
                    <Text type="secondary">
                      {intl.formatMessage({ id: 'settings.approval.review.autoDesc' })}
                    </Text>
                  </div>
                </Radio>
              </div>
              <div style={RADIO_OPTION_ROW_STYLE}>
                <Radio value="never">
                  <strong>never</strong> — {intl.formatMessage({ id: 'settings.approval.review.never' })}
                  <div>
                    <Text type="secondary">
                      {intl.formatMessage({ id: 'settings.approval.review.neverDesc' })}
                    </Text>
                  </div>
                </Radio>
              </div>
            </Radio.Group>
          </Form.Item>
          {/* 定时拾取覆盖范围（add-start-after-scope-config，置于方案评审与推送审批之间） */}
          <Form.Item
            name="start_after_scope"
            label={
              <span style={{ display: 'block' }}>
                <span style={{ display: 'block' }}>
                  {intl.formatMessage({ id: 'settings.approval.scope.label' })}
                  <span className="label-note">（gates.start_after_scope）</span>
                </span>
                <Text type="secondary" style={{ display: 'block', fontWeight: 400 }}>
                  {intl.formatMessage({ id: 'settings.approval.scope.desc' })}
                </Text>
              </span>
            }
            rules={[{ required: true, message: intl.formatMessage({ id: 'settings.approval.scope.required' }) }]}
          >
            <Radio.Group>
              <div style={RADIO_OPTION_ROW_SPACED_STYLE}>
                <Radio value="dispatch">
                  <strong>dispatch</strong> — {intl.formatMessage({ id: 'settings.approval.scope.dispatch' })}
                  <div>
                    <Text type="secondary">
                      {intl.formatMessage({ id: 'settings.approval.scope.dispatchDesc' })}
                    </Text>
                  </div>
                </Radio>
              </div>
              <div style={RADIO_OPTION_ROW_STYLE}>
                <Radio value="full">
                  <strong>full</strong> — {intl.formatMessage({ id: 'settings.approval.scope.full' })}
                  <div>
                    <Text type="secondary">
                      {intl.formatMessage({ id: 'settings.approval.scope.fullDesc' })}
                    </Text>
                  </div>
                </Radio>
              </div>
            </Radio.Group>
          </Form.Item>
          <Form.Item
            name="approve_mode"
            label={
              <span style={{ display: 'block' }}>
                <span style={{ display: 'block' }}>
                  {intl.formatMessage({ id: 'settings.approval.push.label' })}
                  <span className="label-note">（gates.approve_mode）</span>
                </span>
                <Text type="secondary" style={{ display: 'block', fontWeight: 400 }}>
                  {intl.formatMessage({ id: 'settings.approval.push.desc' })}
                </Text>
              </span>
            }
            rules={[{ required: true, message: intl.formatMessage({ id: 'settings.approval.push.required' }) }]}
          >
            <Radio.Group>
              <div style={RADIO_OPTION_ROW_SPACED_STYLE}>
                <Radio value="manual">
                  <strong>manual</strong> — {intl.formatMessage({ id: 'settings.approval.push.manual' })}
                  <div>
                    <Text type="secondary">
                      {intl.formatMessage({ id: 'settings.approval.push.manualDesc' })}
                    </Text>
                  </div>
                </Radio>
              </div>
              <div style={RADIO_OPTION_ROW_STYLE}>
                <Radio value="auto">
                  <strong>auto</strong> — {intl.formatMessage({ id: 'settings.approval.push.auto' })}
                  <div>
                    <Text type="secondary">
                      {intl.formatMessage({ id: 'settings.approval.push.autoDesc' })}
                    </Text>
                  </div>
                </Radio>
              </div>
            </Radio.Group>
          </Form.Item>
        </Form>
      </Card>
      <div style={project ? SETTINGS_ACTIONS_ROW_STYLE : { textAlign: 'right', marginTop: 24 }}>
        {project && onConfigSynced && (
          <SyncFromUserButton project={project} page="approval" onSynced={onConfigSynced} />
        )}
        <Button type="primary" onClick={handleSave} loading={saving} disabled={saving}>
          {intl.formatMessage({ id: 'common.save' })}
        </Button>
      </div>
    </div>
  );
}
