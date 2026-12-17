// 项目简介双语选择（project-description-bilingual）。
//
// 简介以中英两键落盘（project.description / project.description_en），/api/projects
// 与 /api/overview 摘要原样下发两键（description / description_en），展示侧按当前
// 界面语言档选择——与 umi 目录「消费侧决定语言」同构：摘要索引缓存跨客户端共享，
// 后端不按请求 Accept-Language 改写，切语言无需重拉即即时生效。
//
// 回退契约：所选语言为空时回退另一语言（有一种就显示，不伪装「暂无简介」）；
// 两语言皆空返回空串，由调用方展示占位文案。
//
// 零 umi import（locale 以字符串传入）：node 直载测试链可引用本模块。

/** 携带双语简介字段的最小结构（ProjectSummary / ConfigData 均满足）。 */
export interface ProjectDescriptionFields {
  description?: string | null;
  description_en?: string | null;
}

/** 是否英文档：umi locale 值域 'zh-CN' | 'en-US'，按 en 前缀宽面判定。 */
export function isEnglishLocale(locale: string | undefined | null): boolean {
  return typeof locale === 'string' && locale.toLowerCase().startsWith('en');
}

/** 按语言档选择简介文本（回退契约见文件头）。 */
export function pickProjectDescription(
  fields: ProjectDescriptionFields | null | undefined,
  locale: string | undefined | null,
): string {
  // 非字符串（配置快照被写成数字等）按空串处理，与 llmHealth.ts asTrimmedString 口径对齐
  const zh = typeof fields?.description === 'string' ? fields.description.trim() : '';
  const en = typeof fields?.description_en === 'string' ? fields.description_en.trim() : '';
  if (isEnglishLocale(locale)) return en || zh;
  return zh || en;
}

/** 两语言简介拼接（小写），供台账关键词搜索同时命中中英文。 */
export function projectDescriptionSearchText(fields: ProjectDescriptionFields | null | undefined): string {
  return `${fields?.description ?? ''} ${fields?.description_en ?? ''}`.toLowerCase();
}
