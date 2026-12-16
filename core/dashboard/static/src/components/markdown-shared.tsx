import { createContext, isValidElement, useContext } from 'react';
import type { CSSProperties, ReactElement, ReactNode } from 'react';
import type { Components } from 'react-markdown';
// dashboard-dark-theme 4.2：markdown 面深档配色——浅档值与改造前逐字节一致；
// 深档取 theme.ts 深档常量（配色单源）：代码块 #1b1b1c 系（design.md D7）、
// 表格网格线=发丝线深档、表头底=bg-layer-1、内联 chip 字色=链接深档。
import { useDshPalette, useThemeScheme } from '@/utils/themeHooks';
import { CodeHighlighter, codeHighlightStyle } from './prismLight';
import { languageFromCodeClassName } from './markdownCodeLang';
import {
  DSH_BG_ELEVATED_DARK,
  MARKDOWN_CODE_BLOCK_DARK,
  OV_HAIRLINE_DARK,
} from '@/theme';

/**
 * Markdown 渲染共享层（code-review item 54951d20a40d）：react-markdown 的
 * components 映射（markdownComponents）与链接兜底（SafeLink/isPageAnchor）自
 * SpecDocModal 下沉至此——映射的消费方横跨页面层（spec 文档/项目列表/活动/
 * 设置/帮助中心）与共享组件层（告警展示 alert-shared），定义留在页面组件下
 * 会形成共享层反向依赖 pages 的循环 import 隐患；现各消费方与 SpecDocModal
 * 同向依赖本模块（SpecDocModal 保留 re-export，既有 import 路径不变）。
 * 安全约束：本映射不放行 raw HTML，不得引入 rehype-raw，否则静默放开 HTML 注入面。
 */

// 允许的链接协议白名单（共享导出，code-review item e571142420c3）：SafeLink 与
// claude-msg/Markdown.tsx 的链接白名单兜底同源消费，单一来源避免两份白名单各自漂移
export const ALLOWED_PROTOCOLS = new Set(['http:', 'https:', 'mailto:']);

// 纯页内锚点判定（#xxx，排除 SPA 路由 #/ 与裸 #）：SafeLink 与帮助中心（help 页，
// 自建 a 组件做页内滚动）共用的条件口径，单一来源避免双处判定各自漂移
export const isPageAnchor = (href: string): boolean =>
  href.startsWith('#') && !href.startsWith('#/') && href.length > 1;

// 自定义链接组件：非白名单协议不输出可点击链接
// （导出供帮助中心等其它 markdown 场景的链接兜底复用，保持协议白名单口径一致）
export const SafeLink: Components['a'] = ({ node: _node, href, children, ...props }) => {
  if (!href) {
    return <span>{children}</span>;
  }

  // 页内锚点（#xxx，排除 SPA 路由 #/ 与裸 #）：仅拦截原生跳转，不做页内滚动定位。
  // 本组件管线不给标题生成 id（markdownComponents 的 heading 只定样式，无 rehype-slug），
  // 页内锚点没有跳转目标；需要真实锚点跳转的场景（帮助中心）自建 a 组件并注入 heading
  // slug id，不经过本组件。
  // 仍须 preventDefault：本应用基于 hash 路由，原生跳转会把 location.hash 从 #/... 改写成
  // #xxx，被路由当作路径变更导致当前页面被切走
  if (isPageAnchor(href)) {
    return (
      <a href={href} onClick={(e) => e.preventDefault()} {...props}>
        {children}
      </a>
    );
  }

  // SPA 路由链接（#/）：保持原生跳转
  if (href.startsWith('#/')) {
    return (
      <a href={href} {...props}>
        {children}
      </a>
    );
  }

  // 裸 #（如 LLM 生成 markdown 里的 [占位](#)）：与上方页内锚点同理须 preventDefault，
  // 原生跳转会清空 location.hash，被路由当作路径变更切回缺省页导致当前页面被切走
  if (href === '#') {
    return (
      <a href={href} onClick={(e) => e.preventDefault()} {...props}>
        {children}
      </a>
    );
  }

  // 站点相对链接（index.md、./design.md 等无协议路径）：解析后仍指向本站，
  // 而 dashboard 没有承载这些仓库相对路径的页面，target=_blank 只会新开站点
  // 404 页——降级为纯文本作站内反馈；协议相对链接（//host）解析为外部站点，
  // 不在此拦截
  if (!/^[a-z][a-z0-9+.-]*:/i.test(href) && !href.startsWith('//')) {
    return <span>{children}</span>;
  }

  try {
    // 绝对链接与协议相对链接基于当前页面解析，解析结果仍须过协议白名单
    const url = new URL(href, window.location.href);
    if (ALLOWED_PROTOCOLS.has(url.protocol)) {
      return (
        <a href={href} target="_blank" rel="noopener noreferrer" {...props}>
          {children}
        </a>
      );
    }
  } catch {
    // 无效 URL，作为纯文本处理
  }

  // 非白名单协议或无效 URL，渲染为纯文本
  return <span>{children}</span>;
};

// 给映射组件挂标签名（供 collectTableText 把映射后的函数型元素归一成标签名，见
// HEADER_TEXT_ELEMENTS 处说明）：react-markdown v10 下映射命中的元素渲染成函数
// 组件、元素 type 是函数，只能靠 displayName 认回标签名。经 unknown 断言写入，
// 绕开 Components['a'] 等宽联合（含 string 成员）上的直赋类型误差；displayName
// 仅是识别标签，不参与渲染
const setDisplayName = (component: unknown, tagName: string): void => {
  (component as { displayName?: string }).displayName = tagName;
};
setDisplayName(SafeLink, 'a');

// 内联代码 chip（GitHub 风格）：`xx` 渲染为灰底圆角等宽片段，与正文可区分。
// 底色中性 alpha 双档通用（浅/深底上同观感），字色按档取链接色。
const CODE_CHIP_FONT =
  'SFMono-Regular, Consolas, "Liberation Mono", Menlo, monospace';
function useCodeChipStyle(): CSSProperties {
  const pal = useDshPalette();
  return {
    padding: '0.15em 0.4em',
    borderRadius: 4,
    background: 'rgba(135,131,120,0.15)',
    color: pal.link,
    fontFamily: CODE_CHIP_FONT,
    fontSize: '0.9em',
  };
}

// 围栏代码块与表格网格线深档取值（浅档字面=现状逐字节；深档=theme.ts 常量）。
// mapped 组件是函数组件：hooks 在其体内合法调用（react-markdown 渲染为组件）。
function useMarkdownSurfaceTokens() {
  const scheme = useThemeScheme();
  const dark = scheme === 'dark';
  return {
    preBg: dark ? MARKDOWN_CODE_BLOCK_DARK : '#f6f8fa',
    gridBorder: dark ? OV_HAIRLINE_DARK : '#e8e8e8',
    thBg: dark ? DSH_BG_ELEVATED_DARK : '#fafafa',
  } as const;
}

// 从表格 children 的表头子树（thead/tr/th）递归收集文本，用于表头指纹识别与
// th 定宽查找（同一取文本口径）。只下钻表头元素：remark-gfm 把 GFM 表格首行
// 渲染为 <thead><tr><th>、表体在 <tbody> 内，指纹特征词必须落在表头才算命中
// ——若连表体全文一起匹配，普通表格正文恰好出现「编号」「摘要」等特征词就会
// 被误套知识表定宽布局。表头内的行内格式元素（`code`、**strong** 等 GFM 内联
// 语法产物、链接及 SafeLink 降级 span）同样下钻取纯文本，含格式的表头不失宽。
// 注意下钻名单按「标签名」判定：未映射宿主元素（strong/em/del/span/br）的元素
// type 就是标签名字符串；而 markdownComponents 映射命中的元素（th、a→SafeLink、
// code→内联 chip）在 react-markdown v10 下渲染成函数组件，元素 type 是函数、
// String(type) 是函数源码、永不等于标签名——按字符串查集合会在这些节点连同其
// 后文本一起截断（th 被截断则连指纹都收集不到）。映射组件统一经 setDisplayName
// 挂上标签名，elementTagName 按其归一后再查集合。
const HEADER_TEXT_ELEMENTS = new Set([
  'thead', 'tr', 'th',
  'code', 'strong', 'em', 'del', 'a', 'span', 'br',
]);
// 元素 type → 参与表头取文本判定的标签名：字符串 type 即标签名；映射出的函数型
// 组件取挂上的 displayName（字符串字面量不受构建压缩改名影响，函数 name 属性会
// 被改写，不可依赖）
const elementTagName = (type: unknown): string => {
  // 先按 unknown 断言取 displayName 形状（unknown 断言恒合法；映射组件皆是函数，
  // 字符串 type 已在下方先行返回）
  const comp = type as { displayName?: string };
  if (typeof type === 'string') return type;
  return comp.displayName ?? '';
};
const collectTableText = (node: ReactNode): string => {
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(collectTableText).join('');
  if (isValidElement(node)) {
    const el = node as ReactElement<{ children?: ReactNode }>;
    if (!HEADER_TEXT_ELEMENTS.has(elementTagName(el.type))) return '';
    return collectTableText(el.props.children);
  }
  return '';
};

// 知识真相源表格的列宽定义：按表头指纹（两个特征词同时出现）识别表格类型，
// 经 Context 由 table 组件下发给 th 定宽；无命中的表格不设宽不受影响。
const KNOWLEDGE_TABLE_WIDTHS: { fingerprint: [string, string]; widths: Record<string, string> }[] = [
  // 总目录「能力域」分组五列表：6/20/48/8/18（总和 100%，fixed 布局按比例归一）。
  // 2026-11-08 index 分组导航后新增「编号」首列——fixed 布局下无宽度键的列分得
  // 0% 宽、内容溢出压到邻列（编号与域名重叠事故）；每列 MUST 有宽度键。
  // 2026-11-04 用户指令：能力域列由 30% 缩至其 70%（21%）腾份额给简介列；2026-11-08 新增编号列后按 6/20/48/8/18 重新归一。
  { fingerprint: ['编号', '能力数量'], widths: { 编号: '6%', 能力域: '20%', 简介: '48%', 能力数量: '8%', 更新时间: '18%' } },
  // 域导航「能力页」三列表：28/52/20
  { fingerprint: ['能力页', '简介'], widths: { 能力页: '28%', 简介: '52%', 更新时间: '20%' } },
  // ADR 索引「编号/状态/摘要」三列表：15/15/70
  { fingerprint: ['编号', '摘要'], widths: { 编号: '15%', 状态: '15%', 摘要: '70%' } },
];
const TableWidthContext = createContext<Record<string, string> | null>(null);

// 自定义 components 配置（验证结论等其它 markdown 场景复用）
// 标题/正文/列表显式定字号，覆盖容器继承（容器多为 13px）
export const markdownComponents: Components = {
  a: SafeLink,
  // react-markdown v10 无 inline prop：以 className（language-*）或内容含换行
  // 判围栏块（CommonMark 围栏内容恒以换行结尾），其余按内联 chip 渲染
  code: ({ node: _node, className, children, ...props }) => {
    // 换行探测只取字符串片段（code-review 0ead74c7ce53）：含 React 元素的
    // children 不直接 String()——元素 type（映射组件下是函数）会 String 化出
    // 函数源码字符串、常含换行，可能把内联 code 误判为块级；数组场景收集全部
    // 字符串片段统一检测，混合数组也能正确判块级（code-review f7b04940fbdd）
    const isBlock =
      (typeof className === 'string' && className.includes('language-')) ||
      (typeof children === 'string'
        ? /\n/.test(children)
        : Array.isArray(children) &&
          /\n/.test(
            children.filter((c) => typeof c === 'string').join(''),
          ));
    const chipStyle = useCodeChipStyle();
    if (isBlock) {
      return (
        <code className={className} {...props}>
          {children}
        </code>
      );
    }
    return <code style={chipStyle}>{children}</code>;
  },
  // 围栏代码块高亮（2026-12-16 用户指令「文档代码块引入语言高亮」）：有 language-xxx 类名且语言
  // 已注册时经 PrismLight 渲染（替换整个 pre——高亮器自带 <pre>，不可嵌套在 pre 内）；
  // 无类名 / 显式纯文本 / 未知语言保持原样纯文本 pre。主题按档 oneLight / oneDark，背景与
  // 字号沿用原 pre 口径，使高亮块与纯文本块观感连续。语言集与注册单源 prismLight.ts。
  pre: ({ node, children, ...props }) => {
    const { preBg } = useMarkdownSurfaceTokens();
    const scheme = useThemeScheme();
    const codeEl = node?.children?.find((c) => c.type === 'element' && c.tagName === 'code');
    const lang = codeEl && codeEl.type === 'element' ? languageFromCodeClassName(codeEl.properties.className) : null;
    if (lang && codeEl && codeEl.type === 'element') {
      const text = codeEl.children
        .map((c) => (c.type === 'text' ? c.value : ''))
        .join('')
        .replace(/\n$/, '');
      return (
        <CodeHighlighter
          language={lang}
          style={codeHighlightStyle(scheme)}
          wrapLongLines={false}
          customStyle={{
            margin: 0,
            background: preBg,
            padding: '12px 16px',
            borderRadius: 6,
            fontSize: 13,
            lineHeight: 1.6,
          }}
          codeTagProps={{ style: { fontFamily: 'inherit', background: 'transparent' } }}
        >
          {text}
        </CodeHighlighter>
      );
    }
    return (
      <pre
        style={{
          background: preBg,
          padding: '12px 16px',
          borderRadius: 6,
          overflowX: 'auto',
          fontSize: 13,
          lineHeight: 1.6,
        }}
        {...props}
      >
        {children}
      </pre>
    );
  },
  // h1 28：原 24 为 DESIGN.md 字号阶外值（2026-12-16 用户裁决归阶 11/12/13/14/16/18/28）
  h1: ({ children }) => <h1 style={{ fontSize: 28, fontWeight: 600 }}>{children}</h1>,
  h2: ({ children }) => <h2 style={{ fontSize: 16, fontWeight: 600 }}>{children}</h2>,
  h3: ({ children }) => <h3 style={{ fontSize: 14, fontWeight: 600 }}>{children}</h3>,
  h4: ({ children }) => <h4 style={{ fontSize: 14, fontWeight: 400 }}>{children}</h4>,
  h5: ({ children }) => <h5 style={{ fontSize: 14, fontWeight: 400 }}>{children}</h5>,
  h6: ({ children }) => <h6 style={{ fontSize: 14, fontWeight: 400 }}>{children}</h6>,
  p: ({ children }) => <p style={{ fontSize: 14, lineHeight: 1.9 }}>{children}</p>,
  ul: ({ children }) => <ul style={{ fontSize: 14, lineHeight: 1.9 }}>{children}</ul>,
  ol: ({ children }) => <ol style={{ fontSize: 14, lineHeight: 1.9 }}>{children}</ol>,
  // antd reset 去掉了表格默认边框，这里补齐：通宽 + 灰色细线网格。
  // 知识真相源表格（指纹命中）加 table-layout:fixed——auto layout 下 th width
  // 只是提示（如总和 105% 会被浏览器重分配），fixed 才能按定义精确控宽
  table: ({ node: _node, children, ...props }) => {
    const head = collectTableText(children);
    const hit = KNOWLEDGE_TABLE_WIDTHS.find((w) => w.fingerprint.every((k) => head.includes(k)));
    return (
      <TableWidthContext.Provider value={hit ? hit.widths : null}>
        <table
          style={{
            width: '100%',
            borderCollapse: 'collapse',
            margin: '12px 0',
            ...(hit ? { tableLayout: 'fixed' as const } : {}),
          }}
          {...props}
        >
          {children}
        </table>
      </TableWidthContext.Provider>
    );
  },
  // 列宽经 TableWidthContext 由所在 table 下发（td 跟随所在列宽，无需单设）；
  // 取文本与 table 指纹识别同口径（collectTableText），行内格式表头不失宽
  th: ({ node: _node, children, ...props }) => {
    const widths = useContext(TableWidthContext);
    const { gridBorder, thBg } = useMarkdownSurfaceTokens();
    // [fenix-ignore:c2d36490f051] 映射组件拿不到列 index，按序号下发需新增 tr 映射+行内计数，而定宽仅指纹命中的内置受控表格（列名唯一）启用，重复列名歧义不可达，改动风险大于收益
    const key = collectTableText(children).trim();
    const width = widths && Object.hasOwn(widths, key) ? widths[key] : undefined;
    return (
      <th
        style={{
          border: `1px solid ${gridBorder}`,
          padding: '8px 12px',
          textAlign: 'left',
          background: thBg,
          fontSize: 14,
          ...(width ? { width } : {}),
        }}
        {...props}
      >
        {children}
      </th>
    );
  },
  td: ({ node: _node, children, ...props }) => {
    const { gridBorder } = useMarkdownSurfaceTokens();
    return (
      <td style={{ border: `1px solid ${gridBorder}`, padding: '8px 12px', fontSize: 14 }} {...props}>
        {children}
      </td>
    );
  },
};

// code/th 经 markdownComponents 映射后元素 type 是函数（collectTableText 处
// elementTagName 说明），挂标签名供其归一进表头取文本名单；仅识别用，不改渲染
setDisplayName(markdownComponents.code, 'code');
setDisplayName(markdownComponents.th, 'th');
