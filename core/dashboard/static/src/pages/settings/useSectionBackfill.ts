// settingsSection 家族共用回填门控 hook（code-review item d6be920823de）。
//
// StaleCodeSelfhealPanel / ArbiterPanel / ChainPanel 三个 settingsSection 面板
// 因 collect() 收集句柄流程未接入 useGatedFormPanel（那边由页签唯一保存按钮经
// ref 句柄 collect 合并提交，没有面板级 onSave/handleSave 可收敛），各自手抄了
// 同一段 lastBackfillRef 序列化比较回填 effect（三处逐行同构），且缺 hook 侧
// 已补的两条异常兜底——首帧 initialValues 渲染期无 try/catch（useGatedFormPanel
// item fb5ffaf7ba2a）与回填 buildValues/setFieldsValue 无 try/catch 降级
// （item 83842c2b2344，异常穿透 effect 会卸载整棵设置页树白屏）。同一类防护
// 在面板族内出现两条口径，收敛进本 hook 后三面板只保留 buildXxxFormValues
// 映射，序列化比较、异常兜底与 ref 记账时序全部单源。
// 文案复用 useGatedFormPanel 的 settings.gatedForm.backfillFailed 消息 id，
// 不新增词条。
import { App } from 'antd';
import type { FormInstance } from 'antd';
import { useIntl } from '@umijs/max';
import { useEffect, useRef, useState } from 'react';
import { toBackfillKeyValues } from './useGatedFormPanel';

/**
 * 回填门控（含异常兜底）+ 首帧 initialValues，供 settingsSection 家族面板使用。
 *
 * @param form         面板 <Form> 的实例（Form.useForm 产物）
 * @param buildValues  单源表单值构建：initialValues 与回填门控共用（面板提供
 *                     buildXxxFormValues 映射，config 取值 ?? 缺省）
 * @param backfillDeps 回填 effect 依赖的面板 config 段（form 由 hook 自动追加，
 *                     依赖清单与各面板原实现一致）
 * @returns initialValues 供 <Form initialValues={...}> 首帧直出真实配置
 */
export function useSectionBackfill<TValues>(
  form: FormInstance<TValues>,
  buildValues: () => TValues,
  backfillDeps: readonly unknown[],
) {
  // 回填失败 warning 经 App.useApp() 取上下文实例（与 useGatedFormPanel
  // item 4afc8dbb7bd0 同口径）：静态 message 不经过 App/ConfigProvider 上下文
  const { message } = App.useApp();
  const intl = useIntl();

  // 首帧初值与回填共用 buildValues 单源，useState 惰性初始化（传函数引用，
  // 非调用结果）让 buildValues 仅首帧执行一次。
  // 首帧初始化异常兜底（对齐 useGatedFormPanel item fb5ffaf7ba2a）：惰性初始
  // 化在首帧渲染期执行 buildValues，位于渲染路径且原手抄版无兜底——映射对畸
  // 形配置段解引用抛异常会在首帧直接冒泡白屏。catch 后回退空对象初值，异常
  // 的提示与重试交由回填 effect 接力（effect 挂载即跑且自带 warning 降级与
  // 重试语义），表单停留旧值而非整页卸载。
  const [initialValues] = useState<TValues>(() => {
    try {
      return buildValues();
    } catch {
      return {} as TValues;
    }
  });

  // 回填门控（三面板原手抄 cbec8303669f 同族语义 + useGatedFormPanel item
  // 83842c2b2344 兜底）：无条件 setFieldsValue 会在保存往返或父级 setConfig
  // 刷新 config 时覆盖用户尚未保存的输入；对回填产物做序列化比较，只在内容
  // 真变化时回填。buildValues、键序列化或 setFieldsValue 抛异常时降级 warning
  // 提示、不穿透 effect；catch 后直接 return、key 不落 lastBackfillRef——沿用
  // 「ref 记账移到回填成功之后」的重试语义（item 51e106646c29），同样的配置
  // 内容依赖下次变化仍会重试回填。
  const lastBackfillRef = useRef('');
  useEffect(() => {
    let next: TValues;
    let key: string;
    try {
      next = buildValues();
      // 键经归一副本序列化（useGatedFormPanel item f112a7c0c231 单源复用），
      // 与求值时刻的墙钟日期无关；对三面板现值域（原始值/数组）与原裸
      // JSON.stringify 逐字节等价，接入 TimePicker 等 dayjs 值时无需再各自补齐
      key = JSON.stringify(toBackfillKeyValues(next));
    } catch (error) {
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
      form.setFieldsValue(next);
    } catch (error) {
      message.warning(
        intl.formatMessage(
          { id: 'settings.gatedForm.backfillFailed' },
          { msg: error instanceof Error ? error.message : String(error) },
        ),
      );
      return;
    }
    lastBackfillRef.current = key;
    // 依赖由调用方按面板订阅的 config 段传入（长度逐面板恒定）
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...backfillDeps, form]);

  return { initialValues };
}
