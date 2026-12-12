// 设置面板表单脚手架公共 hook（code-review item 5c5a259b8443）。
// SystemPanel / LlmProviderPanel / MiscSettingsPanel / AgentModelPanel /
// QualityPanel / TokenBudgetPanel 六个面板此前各自复制同一套流程——
// buildXxxFormValues 单源映射、lastBackfillRef 序列化比较回填门控、savingRef
// 重入守卫、「校验与持久化分离」的 handleSave——逐份修补已产生口径漂移
// （重入守卫一度 savingRef 与仅 state 两种形态并存）。收敛为单个 hook 后，
// 各面板只保留字段映射（buildValues / buildPayload）与校验规则（表单 rules +
// checkValues），流程语义与各面板原实现逐点等价。
// 文案经 useIntl（i18n 修复轮 batch-S：本文件静态中文文案迁 i18n 目录）
import { App } from 'antd';
import type { FormInstance } from 'antd';
import { useIntl } from '@umijs/max';
import { useEffect, useRef, useState } from 'react';
import type { ConfigData } from '@/services/dashboard';

// 回填门控键的归一副本（code-review item f112a7c0c231）：表单值可含 dayjs
// 实例（TimePicker 值，如 QualityPanel 的 code_review_run_at），直接 stringify
// 经其 toJSON() 序列化为含当日日期的完整 ISO 时刻——面板带着未保存编辑跨
// 零点后，同内容刷新的键值必然与上次记账不同，门控误判为「内容真变化」执行
// setFieldsValue，恰好覆盖本守卫要保护的未保存编辑。仅对键的序列化输入把
// dayjs 字段归一为与配置同构的 'HH:mm' 字符串，使键只由配置内容决定、与
// 求值时刻的墙钟日期无关；回填数据本身仍用 buildValues 原产物（dayjs 值），
// 不受影响。归一递归展开数组与普通对象成员（code-review item 0ae3745d5a2e）：
// buildValues 若把 dayjs 值嵌进数组/嵌套对象，仅处理顶层会漏归一，键仍带墙钟
// 日期。dayjs 判定用 duck-typing（对象值且带 format 方法，Date/普通对象均无
// 此方法），避免为此引入 dayjs 依赖；递归只深入数组与普通对象（原型为
// Object.prototype/null），Date 等其它对象原样透传，序列化行为与此前一致。
// 值域契约（code-review item eee0335b6613）：按 'HH:mm' 收敛是无差别的
// duck-typing，仅覆盖当前消费面的 HH:mm TimePicker 值。date-only（DatePicker）
// 或含秒的 dayjs 值会与不同内容折叠成同一键，回填门控据此把真实配置变化
// 误判为「内容未变」而跳过 setFieldsValue，表单停留旧值且无提示。接入含
// 此类字段的面板前须按字段语义扩展归一（date-only 用 'YYYY-MM-DD'、含秒
// 补 ss），不可直接复用本助手。
// export（code-review item d6be920823de）：settingsSection 家族共用回填 hook
// useSectionBackfill 复用同一归一，避免两条回填链键序列化口径分叉。
export const toBackfillKeyValues = (values: unknown): Record<string, unknown> => {
  const normalize = (v: unknown): unknown => {
    if (Array.isArray(v)) return v.map(normalize);
    if (typeof v === 'object' && v !== null) {
      if (typeof (v as { format?: unknown }).format === 'function') {
        return (v as { format: (f: string) => string }).format('HH:mm');
      }
      const proto = Object.getPrototypeOf(v);
      if (proto === Object.prototype || proto === null) {
        const nested: Record<string, unknown> = {};
        for (const [k, item] of Object.entries(v as Record<string, unknown>)) {
          nested[k] = normalize(item);
        }
        return nested;
      }
    }
    return v;
  };
  const out: Record<string, unknown> = {};
  if (typeof values !== 'object' || values === null) return out;
  for (const [k, v] of Object.entries(values)) {
    out[k] = normalize(v);
  }
  return out;
};

// 回填门控 effect 主体单源助手（code-review item a43df8cb2314）：useGatedFormPanel
// 与 settingsSection 家族共用回填 hook useSectionBackfill 的回填 effect 此前
// 各持一份逐行同构手抄副本（仅 onBackfill 可选回调差异），任一侧修补重试/
// 告警语义时另一侧易漏改——「两条回填链键序列化口径分叉」（见上方
// toBackfillKeyValues 注记自证）即同族事故先例。收敛后「解析+键序列化+比较
// +setFieldsValue（或 onBackfill 定制写入）+ref 记账+两处 warning 兜底」全链
// 单源；两 hook 对外 API 不变，useSectionBackfill 不传 onBackfill（缺省直接
// setFieldsValue，见其文件头互指注记）。
// 回填失败 warning 经 App.useApp() 取上下文实例（code-review item
// 4afc8dbb7bd0）：静态 message 不经过 App/ConfigProvider 上下文（antd v5 会
// 提示 Static function can not consume context），与设置页壳及其余面板统一
// 口径。
export function useBackfillGate<TValues>(
  form: FormInstance<TValues>,
  buildValues: () => TValues,
  backfillDeps: readonly unknown[],
  onBackfill?: (next: TValues, apply: () => void) => void,
) {
  const { message } = App.useApp();
  const intl = useIntl();
  // 回填门控（各面板原 5be7cabc4d91 / 5d6582ba9951 / 0a2bd3f20fcd /
  // 9f98edec21fa / 241f4f2d452a / cbec8303669f 同族条目）：无条件
  // setFieldsValue 会在保存往返、「同步用户级设置」或其它面板保存触发的父级
  // setConfig 时，用外部值覆盖用户在请求在飞期间继续输入、尚未保存的内容。
  // 对 buildValues 产物做序列化比较，只在内容真变化时回填。
  const lastBackfillRef = useRef('');
  useEffect(() => {
    // 回填异常兜底（code-review item 83842c2b2344）：buildValues、键序列化、
    // onBackfill 前置逻辑、apply 或缺省 setFieldsValue 抛异常时不再穿透 effect
    // （React 对 render/effect 阶段逃逸的异常会卸载整棵组件树，设置页白屏），
    // 降级为 warning 提示；catch 后直接 return、key 不落 lastBackfillRef，沿用
    // 下方「ref 记账移到回填成功之后」的重试语义——依赖下次变化时同样的配置
    // 内容仍会重试回填，表单停留在旧值而非整页卸载。
    let next: TValues;
    let key: string;
    try {
      next = buildValues();
      // 键经归一副本序列化（code-review item f112a7c0c231，见上方
      // toBackfillKeyValues 注记），与求值时刻的墙钟日期无关；回填仍写原 next
      key = JSON.stringify(toBackfillKeyValues(next));
    } catch (error) {
      // toast 口径与下方回填写入失败同族（message 经 App.useApp() 取上下文，
      // 见上方助手注记），避免退化为无声失败
      message.warning(
        intl.formatMessage(
          { id: 'settings.gatedForm.backfillFailed' },
          { msg: error instanceof Error ? error.message : String(error) },
        ),
      );
      return;
    }
    if (key === lastBackfillRef.current) return;
    try {
      if (onBackfill) {
        onBackfill(next, () => form.setFieldsValue(next));
      } else {
        form.setFieldsValue(next);
      }
    } catch (error) {
      // toast 实例经 App.useApp() 取上下文（口径见上方助手注记），与
      // useGatedFormPanel.handleSave 的失败反馈同族，避免退化为无声失败
      message.warning(
        intl.formatMessage(
          { id: 'settings.gatedForm.backfillFailed' },
          { msg: error instanceof Error ? error.message : String(error) },
        ),
      );
      return;
    }
    // ref 记账移到回填成功之后（code-review item 51e106646c29）：onBackfill
    // 的 apply 前置清理（如 LlmProviderPanel 健康徽标缓存清理）或 setFieldsValue
    // 抛异常时 effect 中断、key 不落 ref，同样的配置内容在依赖下次变化时仍会
    // 重试回填；先写 ref 会把失败的那次变更因 key 相等永久跳过，表单停留旧值。
    lastBackfillRef.current = key;
    // 依赖由调用方按面板订阅的 config 段传入（长度逐面板恒定）
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...backfillDeps, form]);
}

export interface GatedFormPanelOptions<TValues> {
  /** 面板 <Form> 的实例（Form.useForm 产物） */
  form: FormInstance<TValues>;
  /** 单源表单值构建：initialValues 与回填门控共用（面板提供字段映射，config 取值 ?? 缺省） */
  buildValues: () => TValues;
  /** 回填 effect 依赖的面板 config 段（form 由 hook 自动追加，依赖清单与各面板原实现一致） */
  backfillDeps: readonly unknown[];
  /** 校验通过后组装保存载荷（面板字段映射；payload 构建与 onSave 同 try，构建异常也走保存失败反馈） */
  buildPayload: (values: TValues) => Partial<ConfigData>;
  /** 持久化入口（父级 index.handleSave）；resolve(false) = 保存失败已由父级提示，hook 不重复 toast */
  onSave: (payload: Partial<ConfigData>) => Promise<boolean | void>;
  /** 校验前的面板专属拦截（价格行裁剪 / 重复键检查等）：返回 false = 已提示并中止本次保存 */
  beforeValidate?: () => boolean | void;
  /** 校验通过后、持久化前的面板专属校验（如角色链可用模型检查）：返回错误文案 = 判定失败并中止 */
  checkValues?: (values: TValues) => string | void;
  /** 校验失败回调（antd 已在表单内渲染 explain-error；如 LlmProviderPanel 借此展开折叠区） */
  onValidateError?: () => void;
  /**
   * 回填定制（缺省直接 setFieldsValue）。apply() 内部才真正写入表单：需要
   * 在写入前读取旧值（如 LlmProviderPanel 回填前取当前行身份串清理健康徽标
   * 缓存）的面板在 apply 前后插入自身逻辑。
   */
  onBackfill?: (next: TValues, apply: () => void) => void;
}

export function useGatedFormPanel<TValues>(options: GatedFormPanelOptions<TValues>) {
  const {
    form,
    buildValues,
    backfillDeps,
    onSave,
    buildPayload,
    beforeValidate,
    checkValues,
    onValidateError,
    onBackfill,
  } = options;
  // 保存失败/校验失败 toast 经 App.useApp() 取上下文实例（code-review item
  // 4afc8dbb7bd0）：静态 message 不经过 App/ConfigProvider 上下文（antd v5
  // 会提示 Static function can not consume context），与 index 页壳及其余
  // 设置面板统一口径
  const { message } = App.useApp();
  const intl = useIntl();
  // 保存重入守卫（各面板原 8ccf20511320 / 53b14fb31196 / fe84991f84a0 /
  // bbc939741560 / d0faa2345d54 / 66e48a34144b 同族条目）：onSave 是异步，
  // 提交期间连点会发出重叠的 saveConfig 请求（并发写同一配置文件，落盘结果
  // 取决于到达顺序）——saving 期间按钮置 loading/disabled 并在入口短路；
  // setSaving 渲染生效存在 React 调度间隙，经 savingRef 写读同帧原子拦住
  // 连点，state 只负责按钮视觉反馈。
  const [saving, setSaving] = useState(false);
  const savingRef = useRef(false);

  // 首帧初值与回填共用 buildValues 单源：<Form initialValues> 首帧直出真实
  // 配置，不等回填 effect（消除一帧空显闪变）。antd 只在挂载时消费
  // initialValues，useState 惰性初始化（传函数引用，非调用结果）让 buildValues
  // 仅首帧执行一次，后续渲染不再白算。
  // 首帧初始化异常兜底（code-review item fb5ffaf7ba2a）：惰性初始化在首帧
  // 渲染期执行 buildValues，位于渲染路径且原本无兜底——任一接入面板传入的
  // 映射对畸形配置段解引用抛异常会在首帧直接冒泡（React 对 render/effect
  // 阶段逃逸的异常会卸载整棵组件树，设置页白屏），而下方回填 effect 已为
  // 同一 buildValues 配了完整兜底（code-review item 83842c2b2344），两条
  // 路径防护不对称。catch 后回退空对象初值，异常的提示与重试交由回填
  // effect 接力：effect 挂载即跑且自带 warning 降级与「key 不落
  // lastBackfillRef」的重试语义，表单停留旧值而非整页卸载。
  const [initialValues] = useState<TValues>(() => {
    try {
      return buildValues();
    } catch {
      return {} as TValues;
    }
  });

  // 回填门控（解析+键序列化+比较+setFieldsValue/onBackfill 定制写入+ref 记账
  // +两处 warning 兜底）流程主体单源收敛进 useBackfillGate（code-review item
  // a43df8cb2314，实现与全链语义注记见上方助手）：本 hook 传 onBackfill 可选
  // 回调（缺省直接 setFieldsValue），效果与原内联 effect 逐点等价。
  useBackfillGate(form, buildValues, backfillDeps, onBackfill);

  const handleSave = async () => {
    if (savingRef.current) return;
    // 先置位再校验（QualityPanel item 2a72f9839b69 口径）：validateFields 是
    // 异步微任务，重入短路必须先于任何 await 落位。
    savingRef.current = true;
    setSaving(true);
    try {
      // 保存入口、校验前的面板专属拦截；false = 面板已给出提示，中止本次保存。
      // 回调自身意外异常与 onSave 同口径兜底（否则穿透 handleSave 成为按钮
      // onClick 的未处理拒绝，saving 复位后按钮恢复可点却无任何错误提示）。
      let skipped: boolean | void;
      try {
        skipped = beforeValidate?.();
      } catch (error) {
        message.error(
          intl.formatMessage(
            { id: 'settings.gatedForm.saveFailed' },
            { msg: error instanceof Error ? error.message : String(error) },
          ),
        );
        return;
      }
      if (skipped === false) return;
      // 分离「表单校验」与「保存持久化」（各面板原 834f22222a24 / 25f889b81633
      // / 9125d4a7f7b4 / 3086b7e96c4f / def003cd8cff 同族条目）：校验失败 antd
      // 已在表单内渲染 explain-error 提示，静默返回（不落 console，避免触发
      // 验证的 no_console_error 断言）。
      let values: TValues;
      try {
        values = await form.validateFields();
      } catch {
        // onValidateError 意外异常同 onSave 兜底口径，不无声穿透 handleSave
        try {
          onValidateError?.();
        } catch (error) {
          message.error(
            intl.formatMessage(
              { id: 'settings.gatedForm.saveFailed' },
              { msg: error instanceof Error ? error.message : String(error) },
            ),
          );
          return;
        }
        return;
      }
      // checkValues 意外异常同 onSave 兜底口径，不无声穿透 handleSave
      let invalid: string | void;
      try {
        invalid = checkValues?.(values);
      } catch (error) {
        message.error(
          intl.formatMessage(
            { id: 'settings.gatedForm.saveFailed' },
            { msg: error instanceof Error ? error.message : String(error) },
          ),
        );
        return;
      }
      if (typeof invalid === 'string') {
        message.error(invalid);
        return;
      }
      try {
        const ok = await onSave(buildPayload(values));
        // ok === false：父级 handleSave 已 message.error 具体原因，此处不重复 toast
        if (ok === false) return;
      } catch (error) {
        // 持久化异常兜底：父级当前自带失败 toast 并以 resolve(false) 结束
        // （QualityPanel item 330164f11711：当前接线下子层观察不到拒绝），此
        // catch 保证父级反馈路径调整（onSave 不再自带 toast / 改为 reject）时
        // 保存失败不退化为无声失败
        message.error(
          intl.formatMessage(
            { id: 'settings.gatedForm.saveFailed' },
            { msg: error instanceof Error ? error.message : String(error) },
          ),
        );
      }
    } finally {
      savingRef.current = false;
      setSaving(false);
    }
  };

  return { saving, initialValues, handleSave };
}
