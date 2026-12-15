// 项目/SPEC 深链 tab 题纯逻辑助手（2026-12-15 用户需求「网页 title 显示项目名
// 与 spec」）：SPEC 列表/详情页多页签并开时标签题只有「项目」无法区分是哪个
// 项目、哪条 SPEC——从 pathname 段解出项目名与 spec 名组合 document.title。
//
// 抽纯函数单源（对齐 pages/projects/specTitle.ts 习语）：app.tsx pageTitleRender
// 消费，本模块零 import 供 node:test 直测（渲染行为由 npm run build 与浏览器
// 冒烟覆盖）。umi layout pageTitleRender 返回串即 document.title 全量（pro-layout
// getPageTitleInfo 对无名路由直接取该串），无布局名后缀拼接。

/**
 * 项目/SPEC 深链 tab 题组合：
 * - /projects/<name>            → `<项目名> · ${projectsWord}`（SPEC 列表页）
 * - /projects/<name>/<spec>     → `<spec名> · <项目名>`（SPEC 详情页；spec 名取
 *   URL 英文名即 id 单源，不依赖详情数据加载，首帧即正确）
 *
 * 段为 encodeURIComponent 形态，解码失败（畸形输入如孤立 % 序列）回落原段；
 * 非两/三段形态（/projects 根、/projects/a/b/c 更深 junk、非 /projects 前缀）
 * 返回 null 由调用方回落页题目录键链路。「·」分隔沿用列表名称列副标题形态
 * （add-spec-subtitle-and-row-click 的「中文标题 · branch」先例）。
 */
export function projectPathTitle(pathname: string, projectsWord: string): string | null {
  const m = pathname.match(/^\/projects\/([^/]+)(?:\/([^/]+))?\/?$/);
  if (!m) return null;
  const decodeSeg = (s: string): string => {
    try {
      return decodeURIComponent(s);
    } catch {
      return s;
    }
  };
  const project = decodeSeg(m[1]);
  if (!m[2]) return `${project} · ${projectsWord}`;
  return `${decodeSeg(m[2])} · ${project}`;
}
