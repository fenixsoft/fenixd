// 告警人工裁决共享交互（add-human-adjudication-choices 5.2/5.4）：
// SPEC 详情页告警与 overview AlertBanner 的裁决闭环此前近乎逐行双写（状态
// 四元组 + handleResolve + destructive 二次确认门），两副本会各自漂移（caveat
// 判定一处 !r.marked、一处 r.marked === false）。收敛为共享 hook + 执行按钮
// 控件（code-review item f86171cc149d）：防重、结果文案、二次确认门、服务端
// 契约单源；两 surface 只注入裁决成功后的界面刷新回调。Select/Input 的容器
// 布局差异（横幅把执行按钮放 List actions 列、详情页与控件同行为内联行）留在
// 各自 surface，不做强行统一的视觉变更。
import { App, Button, Input, Popconfirm, Typography } from 'antd';
import { useIntl } from '@umijs/max';
import { useRef, useState } from 'react';
import type { Dispatch, SetStateAction } from 'react';
import { KNOWN_IRREVERSIBLE_CHOICE_IDS } from '@/pages/command-center/shared';
import type { AlertChoice, AlertItem } from '@/services/dashboard';
import { resolveAlert } from '@/services/dashboard';

export type AlertResolveMsg = { text: string; tone: 'error' | 'info' | 'warning' };

// ── 载荷起草裁决（evo-add-adjudication-choice-coverage-and-stale-nudge 问题2）──
// 注册表 requires_payload 选项（revise_scenario_reverify）的载荷是唯一裁决
// 输入通道：过去只能把 JSON 手写进附注输入框，点执行后才被后端以「需要 JSON
// 载荷」400 拒绝（告警保持未处理）。这里收敛单源三件套：预填模板 + 客户端
// 形校验 + 执行门禁，让「点击执行」只发生在载荷形合法时；字段级业务验收
// （场景契约、夹具白名单、终态/冻结门）仍以后端执行器为单源——前端放行
// 不代表后端必成功（失败告警保持未处理可调整后重试，语义不变）。
export const ALERT_PAYLOAD_TEMPLATE = `{
  "scenarios": [],
  "reason": "",
  "fixture_files": []
}`;

// 注册表驱动的载荷编辑判定（前端不硬编码业务 id，口径同 choiceNeedsConfirm
// 对 destructive 的消费）；历史快照缺 requires_payload 字段时无从识别，
// 维持原附注通道（与今日行为一致，不做 id 清单回退）。
export function payloadNeedsEditor(selChoice: AlertChoice | undefined): boolean {
  return selChoice?.requires_payload === true;
}

// 客户端形校验：只拦格式级点击报错（不可解析 / 非对象 / scenarios 空集）。
export function validatePayloadDraft(text: string): {
  ok: boolean;
  code?: 'parse' | 'shape' | 'emptyScenarios';
} {
  let data: unknown;
  try {
    data = JSON.parse(text);
  } catch {
    return { ok: false, code: 'parse' };
  }
  if (typeof data !== 'object' || data === null || Array.isArray(data)) return { ok: false, code: 'shape' };
  const scenarios = (data as { scenarios?: unknown }).scenarios;
  if (!Array.isArray(scenarios) || scenarios.length === 0) return { ok: false, code: 'emptyScenarios' };
  return { ok: true };
}

// note 读取走自有键防御（口径同各 surface 的 hasOwnProperty 读法，code-review
// item c9b3c218e5e4）：告警 id 来自服务端数据，继承键（constructor 等）下
// 普通查找会命中 Object 原型函数。导出为各 surface 的单源读取 helper：
// MobileAlertRow / QueueRow 等 surface 的「已填」判定与输入框 value 一律经本
// 函数读，禁止裸读 adj.alertNotes[id]（code-review item 8a697255430f）。
export function noteOf(adj: AlertAdjudication, id: string): string {
  return Object.prototype.hasOwnProperty.call(adj.alertNotes, id) ? adj.alertNotes[id] : '';
}

// 裁决选择题/执行回显 map 读取同 noteOf 防御口径（code-review item
// 79cb1e1a82e6 / cae956fca7d0）：告警 id 命中继承键（constructor 等）时裸读
// 会取到 Object 原型函数——选择题 value 显示异常且 selChoice find 落空后
// needsConfirm 误判「无需确认」，回显 msg 恒真值渲染空 div。各 surface 与
// AlertAdjudicationExec 一律经本组 helper 读，禁止裸读 adj.alertChoiceSels[id]
// / adj.alertResolveMsgs[id]。
export function choiceSelOf(adj: AlertAdjudication, id: string): string {
  return Object.prototype.hasOwnProperty.call(adj.alertChoiceSels, id) ? adj.alertChoiceSels[id] : '';
}

export function alertResolveMsgOf(adj: AlertAdjudication, id: string): AlertResolveMsg | undefined {
  return Object.prototype.hasOwnProperty.call(adj.alertResolveMsgs, id) ? adj.alertResolveMsgs[id] : undefined;
}

// 不可逆/越权裁决执行前二次确认（5.3）：确认门由注册表 destructive 标志单源
// 驱动（code-review item 19f72b875e8f，前端不硬编码业务 id）；历史告警快照
//（D2 不回写）缺该字段时按已知不可逆 id 回退保底——回退清单 import shared.ts
// 的 KNOWN_IRREVERSIBLE_CHOICE_IDS 单源常量（code-review item 3a6a2d1bc5f7），
// 与收件箱 isDestructiveChoice 同一口径，本地不再维护副本。
export function choiceNeedsConfirm(selChoice: AlertChoice | undefined, selChoiceId: string): boolean {
  return (
    selChoice?.destructive === true ||
    (selChoice?.destructive === undefined && KNOWN_IRREVERSIBLE_CHOICE_IDS.includes(selChoiceId))
  );
}

export interface AlertAdjudication {
  alertChoiceSels: Record<string, string>;
  setAlertChoiceSels: Dispatch<SetStateAction<Record<string, string>>>;
  alertNotes: Record<string, string>;
  setAlertNotes: Dispatch<SetStateAction<Record<string, string>>>;
  resolvingAlerts: Set<string>;
  alertResolveMsgs: Record<string, AlertResolveMsg>;
  handleResolve: (a: AlertItem, choiceId: string, opts?: { onResolved?: () => void }) => Promise<void>;
}

export function useAlertAdjudication(): AlertAdjudication {
  const { message } = App.useApp();
  // 结果回显/告警 toast 文案经 useIntl 渲染期取值（add-framework-i18n-zh-en 3.5）
  const intl = useIntl();
  // 裁决选择题交互状态（按告警 id 分键）
  const [alertChoiceSels, setAlertChoiceSels] = useState<Record<string, string>>({});
  const [alertNotes, setAlertNotes] = useState<Record<string, string>>({});
  const [resolvingAlerts, setResolvingAlerts] = useState<Set<string>>(new Set());
  // 同步防重（code-review item 529fb89487dc）：resolvingAlerts 是本次渲染的
  // state 快照，双击间隔小于一帧时两次调用都读到旧值、各自发出不可逆裁决请求；
  // ref 在请求发出前同步置位、finally 清除，拦住同帧二次点击，state 仅驱动 loading 视图。
  const resolvingIdsRef = useRef<Set<string>>(new Set());
  const [alertResolveMsgs, setAlertResolveMsgs] = useState<Record<string, AlertResolveMsg>>({});

  // 人工裁决一次选择完成处置闭环（动作执行 + 状态推进 + handled + 处置留痕）。
  // loading 防重；成功回显执行步骤并按后端结果如实组织文案（code-review item
  // a09d0b6c26dd / 896c7e54dafd：动作成功但 marked/disposition_logged 为 false
  // 时告警未入已处理/留痕缺失，一律报「留痕已写入」会诱导用户对不可逆裁决
  // 重复执行；31bff0fb52a8：回执字段缺失（版本代差）同按「留痕状态未知」
  // 处理而非视为成功）；失败展示错误且恢复可交互（告警保持未处理，可调整后重试）。
  // [fenix-ignore:933c26125263] 调用点仅 AlertAdjudicationExec 两处 JSX 直接事件绑定，React 离散事件恒取最新提交渲染闭包，读渲染期 alertNotes 无滞后路径；ref 化需渲染期赋值（并发反模式）或 useEffect 同步（新时序假设），防御不存在路径净增复杂度。
  const handleResolve = async (
    a: AlertItem,
    choiceId: string,
    opts?: { onResolved?: () => void },
  ) => {
    if (resolvingIdsRef.current.has(a.id)) return;
    resolvingIdsRef.current.add(a.id);
    setResolvingAlerts((s) => new Set(s).add(a.id));
    setAlertResolveMsgs((m) => {
      const n = { ...m };
      delete n[a.id];
      return n;
    });
    try {
      // note 读取同 noteOf 防御口径（code-review item dd55faad55b5）：告警 id
      // 命中继承键时普通查找会取到原型函数对象作 note 上送。
      const note = Object.prototype.hasOwnProperty.call(alertNotes, a.id) ? alertNotes[a.id] : '';
      const r = await resolveAlert(a.project, a.id, choiceId, note);
      const steps = Array.isArray(r.steps) ? r.steps : [];
      // 步骤串接与 caveat 包裹标点随语言取值（zh 全角「：；」，en 半角）
      const joiner = (intl.locale || '').startsWith('en') ? '; ' : '；';
      const stepSuffix = steps.length
        ? intl.formatMessage(
            { id: 'components.alertAdjudication.stepSuffix' },
            { steps: steps.join(joiner) },
          )
        : '';
      const caveats: string[] = [];
      if (r.marked === false)
        caveats.push(intl.formatMessage({ id: 'components.alertAdjudication.caveatNotMarked' }));
      if (r.disposition_logged === false)
        caveats.push(intl.formatMessage({ id: 'components.alertAdjudication.caveatNotLogged' }));
      // 回执字段缺失（前后端版本代差，旧 daemon 不回这两字段）不能默认成功：
      // 如实报「留痕状态未知」走 warning，避免照常宣称「处置留痕已写入」诱导
      // 用户对不可逆裁决重复执行（code-review item 31bff0fb52a8；现役后端
      // 成功路径恒回两字段，缺失仅出现在版本代差场景）。
      if (r.marked === undefined || r.disposition_logged === undefined)
        caveats.push(intl.formatMessage({ id: 'components.alertAdjudication.caveatLogUnknown' }));
      const text = caveats.length
        ? `${intl.formatMessage({ id: 'components.alertAdjudication.executedBare' })}${stepSuffix}${intl.formatMessage({ id: 'components.alertAdjudication.caveatWrap' }, { caveats: caveats.join(joiner) })}`
        : `${intl.formatMessage({ id: 'components.alertAdjudication.executedLogged' })}${stepSuffix}`;
      // 内联回显 tone 与 toast 同严重度口径（code-review item d9623fe78e7a）：
      // caveat 场景 toast 走 warning，内联也落 warning 警示样式而非 info 灰色。
      setAlertResolveMsgs((m) => ({ ...m, [a.id]: { text, tone: caveats.length ? 'warning' : 'info' } }));
      if (caveats.length) {
        message.warning(text);
      } else {
        // toast 与内联回显同源复用 text（含 stepSuffix），避免双处文案漂移
        // （code-review item fcac377b58a4；caveat 分支同款做法见上）。
        message.success(text);
      }
      opts?.onResolved?.();
    } catch (err) {
      setAlertResolveMsgs((m) => ({
        ...m,
        [a.id]: { text: err instanceof Error ? err.message : String(err), tone: 'error' },
      }));
      message.error(intl.formatMessage({ id: 'components.alertAdjudication.execFailed' }));
    } finally {
      resolvingIdsRef.current.delete(a.id);
      setResolvingAlerts((s) => {
        const n = new Set(s);
        n.delete(a.id);
        return n;
      });
    }
  };

  return {
    alertChoiceSels,
    setAlertChoiceSels,
    alertNotes,
    setAlertNotes,
    resolvingAlerts,
    alertResolveMsgs,
    handleResolve,
  };
}

// 裁决执行按钮（含 destructive 二次确认门）：横幅放 List actions 列、详情页放
// 裁决控件行尾，确认门/防重/loading 态经共享 hook 单源；onResolved 供 surface
// 注入裁决成功后的界面刷新（横幅重拉列表、详情页刷新告警与 spec 详情）。
export function AlertAdjudicationExec({
  alert,
  adj,
  onResolved,
}: {
  alert: AlertItem;
  adj: AlertAdjudication;
  onResolved?: () => void;
}) {
  const intl = useIntl();
  const selChoiceId = choiceSelOf(adj, alert.id);
  const selChoice = (alert.choices || []).find((c) => c.id === selChoiceId);
  const needsConfirm = choiceNeedsConfirm(selChoice, selChoiceId);
  const resolving = adj.resolvingAlerts.has(alert.id);
  // 载荷执行门禁（问题2）：requires_payload 选项在载荷形不合法时禁用执行，
  // 点击即报错的路径在源头被截断——错误反馈由 AlertPayloadEditor 内联给出。
  const payloadInvalid =
    payloadNeedsEditor(selChoice) && !validatePayloadDraft(noteOf(adj, alert.id)).ok;
  const execBtn = (
    <Button
      size="small"
      type={needsConfirm ? 'primary' : 'default'}
      danger={needsConfirm}
      loading={resolving}
      disabled={!selChoiceId || resolving || payloadInvalid}
      title={
        payloadInvalid
          ? intl.formatMessage({ id: 'components.alertAdjudication.payloadBlocked' })
          : undefined
      }
      onClick={() =>
        selChoiceId && !needsConfirm && void adj.handleResolve(alert, selChoiceId, { onResolved })
      }
    >
      {intl.formatMessage({ id: 'components.alertAdjudication.exec' })}
    </Button>
  );
  if (!needsConfirm) return execBtn;
  return (
    <Popconfirm
      title={intl.formatMessage({ id: 'components.alertAdjudication.confirmTitle' })}
      description={
        selChoice?.desc ||
        intl.formatMessage({ id: 'components.alertAdjudication.confirmFallbackDesc' })
      }
      okText={intl.formatMessage({ id: 'components.alertAdjudication.okConfirm' })}
      cancelText={intl.formatMessage({ id: 'common.cancel' })}
      onConfirm={() =>
        selChoiceId && void adj.handleResolve(alert, selChoiceId, { onResolved })
      }
      disabled={resolving}
    >
      {execBtn}
    </Popconfirm>
  );
}

// 载荷编辑器（问题2）：surfaces 在 requires_payload 选项选中时以本控件替换
// 附注输入框——同写 alertNotes 状态通道（handleResolve 原样作 note 上送，
// 后端契约不变），首焦预填模板、随输入内联校验（错误红/合法绿），与执行
// 门禁双保险。JSON 属字段级业务验收仍归后端单源，此处只保形合法。
export function AlertPayloadEditor({ alert, adj }: { alert: AlertItem; adj: AlertAdjudication }) {
  const intl = useIntl();
  const value = noteOf(adj, alert.id);
  const res = validatePayloadDraft(value);
  return (
    <div style={{ width: 340 }}>
      <Input.TextArea
        rows={10}
        style={{ fontFamily: 'monospace', fontSize: 12 }}
        value={value}
        onChange={(e) => adj.setAlertNotes((s) => ({ ...s, [alert.id]: e.target.value }))}
        onFocus={() => {
          if (!value.trim()) adj.setAlertNotes((s) => ({ ...s, [alert.id]: ALERT_PAYLOAD_TEMPLATE }));
        }}
        placeholder={ALERT_PAYLOAD_TEMPLATE}
      />
      <div style={{ marginTop: 4 }}>
        <Typography.Text type="secondary" style={{ fontSize: 12 }}>
          {intl.formatMessage({ id: 'ops.alerts.payloadHint' })}
        </Typography.Text>
      </div>
      <div style={{ marginTop: 2 }}>
        {!value.trim() ? null : res.ok ? (
          <Typography.Text type="success" style={{ fontSize: 12 }}>
            {intl.formatMessage({ id: 'ops.alerts.payloadValid' })}
          </Typography.Text>
        ) : (
          <Typography.Text type="danger" style={{ fontSize: 12 }}>
            {intl.formatMessage({
              id:
                res.code === 'parse'
                  ? 'ops.alerts.payloadInvalidParse'
                  : res.code === 'shape'
                    ? 'ops.alerts.payloadInvalidShape'
                    : 'ops.alerts.payloadInvalidEmpty',
            })}
          </Typography.Text>
        )}
      </div>
    </div>
  );
}
