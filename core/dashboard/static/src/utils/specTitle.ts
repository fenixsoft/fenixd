// SPEC 标题双语选择（add-locale-driven-artifacts-and-titles 4.1）。
//
// 标题以中英两字段落盘（.spec.yaml 的 title / title_en；title = 项目 locale
// 语言的展示标题），/api/specs 列表项与详情原样下发两键（title / title_en），
// 展示侧按当前界面语言档选择——与项目简介（utils/projectDescription.ts）
// 「双语下发 + 消费侧选档」同一模式：摘要索引缓存跨客户端共享，后端不按
// 请求 Accept-Language 改写，切语言无需重拉即即时生效。
//
// 回退契约（三级容错）：当前语言标题缺失时取另一语言标题（有一种就显示）；
// 两种标题皆空返回空串，调用方不渲染副标题行——spec name 已在主行显示，
// 副标题不再重复 name（spec-chinese-title「两种标题都缺失」Scenario）。
//
// 零 umi import（locale 以字符串传入）：node 直载测试链可引用本模块。

import { isEnglishLocale } from './projectDescription.ts';

/** 携带双语标题字段的最小结构（SpecSummary / SpecDetail 均满足）。 */
export interface SpecTitleFields {
  title?: string | null;
  title_en?: string | null;
}

export { isEnglishLocale };

/**
 * 按语言档选择 SPEC 标题（回退契约见文件头）。
 *
 * `name` 参数为签名对齐位（与 pickProjectDescription(fields, locale) 同族的
 * 调用形态，且为调用点保留「主行已显示 name」语境）：两种标题都空时返回
 * 空串而非 name——name 已在主行渲染，副标题不再重复（调用方据空串跳过
 * 副标题行）。
 */
export function pickSpecTitle(
  fields: SpecTitleFields | null | undefined,
  name: string | undefined | null,
  locale: string | undefined | null,
): string {
  void name;
  // 非字符串（.spec.yaml 快照被人工直写成数字等）按空串处理，与 pickProjectDescription 同款守卫
  const zh = typeof fields?.title === 'string' ? fields.title.trim() : '';
  const en = typeof fields?.title_en === 'string' ? fields.title_en.trim() : '';
  if (isEnglishLocale(locale)) return en || zh;
  return zh || en;
}

/** 两种标题拼接（小写），供名称关键字搜索同时命中中英文标题。 */
export function specTitleSearchText(
  fields: SpecTitleFields | null | undefined,
): string {
  return `${fields?.title ?? ''} ${fields?.title_en ?? ''}`.toLowerCase();
}
