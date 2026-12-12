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
// 回填 effect 流程主体（解析+键序列化+比较+setFieldsValue+ref 记账+两处
// warning 兜底）进一步与 useGatedFormPanel 收敛为共用内部助手 useBackfillGate
// （code-review item a43df8cb2314，实现与全链语义注记见 useGatedFormPanel.ts），
// 本 hook 不传 onBackfill——缺省直接 setFieldsValue，与三面板原手抄语义逐点
// 等价；文案复用 useGatedFormPanel 的 settings.gatedForm.backfillFailed 消息
// id（warning 由助手内部发出），不新增词条。
import type { FormInstance } from 'antd';
import { useState } from 'react';
import { useBackfillGate } from './useGatedFormPanel';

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

  // 回填门控 effect 主体由 useBackfillGate 单源承载（见文件头互指注记与
  // useGatedFormPanel.ts 助手注记）：键序列化沿用 f112a7c0c231 归一单源（对
  // 三面板现值域与原裸 JSON.stringify 逐字节等价）、两处 warning 兜底
  // （83842c2b2344）与「ref 记账移到回填成功之后」的重试语义（51e106646c29）
  // 不再与本 hook 各持一份手抄副本；依赖清单（form 由助手自动追加）与三面板
  // 原实现一致。
  useBackfillGate(form, buildValues, backfillDeps);

  return { initialValues };
}
