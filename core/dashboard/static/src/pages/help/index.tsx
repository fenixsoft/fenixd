/**
 * 帮助中心（add-dashboard-help-center D4/D5）
 *
 * 桌面端：左侧文档目录（选中高亮）+ 右侧 Markdown 正文；页面纵向滚动统一走
 * 文档级——滚动条跨标题区域（2026-11-05 用户指令「全站滚动条范围统一」），
 * 原 2026-11-04 整卡定高 + 正文 div 自滚形态已整体退役；目录列本体 sticky
 * 钉在标题带下缘不随页面滚走（2026-11-05 用户指令「菜单/目录不能滚走」）。
 * 移动端（<768px）：正文上方抽屉式目录切换（Drawer）。
 * 桌面标题栏控件（revise-help-page-layout 1.1/1.2）：站内搜索框与「本页目录」
 * 折叠按钮经统一标题栏 filters 槽位落位（常驻主题切换图标左侧）；右栏小节
 * 目录默认收起（tocOpen 页内会话态，不持久化），按钮切换展开/收起。
 * URL query 同步当前文档：`?doc=<name>`，缺省 README.md，刷新/直链可还原。
 * 正文 mermaid 代码块动态 import 按需渲染；相对链接改为页内切换：
 * 纯文档名 → 切换文档；`doc.md#锚点` → 切换文档后滚动到小节；
 * `#锚点` → 当前文档页内滚动（heading 按 GitHub slug 规则注入 id）。
 */
import { Empty, Skeleton, Alert, Drawer, Button, Card, Input, Collapse, Image, Modal } from 'antd';
import { MenuOutlined, SearchOutlined, UnorderedListOutlined, ArrowLeftOutlined, ArrowRightOutlined } from '@ant-design/icons';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import Markdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { PageContainer } from '@ant-design/pro-components';
import { PageTitleBar } from '@/components/PageTitleBar';
import { DshIconButton } from '@/components/DshIconButton';
import type { Components, ExtraProps } from 'react-markdown';
import type { AnchorHTMLAttributes, ComponentProps, ComponentType, KeyboardEvent as ReactKeyboardEvent, ReactElement, ReactNode } from 'react';

// postHelpFeedback 不再被页面消费（revise-help-page-layout 2.3 反馈条移除），
// services 层导出与后端 POST /api/help/feedback 端点保留不动（D4）
import { getHelpDocs, getHelpDocLocalized } from '@/services/dashboard';
import type { HelpDocMeta, HelpDocItem } from '@/services/dashboard';
import { isPageAnchor, markdownComponents, SafeLink } from '@/pages/projects/components/SpecDocModal';
import { useIsMobile } from '@/hooks/useIsMobile';
import { isEmbedMode, withApiBase } from '@/utils/embedMount';
import { useIntl } from '@umijs/max'; // 文案目录接线（add-framework-i18n-zh-en 3.4）
// 选中底色单源（theme.ts；help.css 纯 CSS 无法 import，经内联样式注入，见 HelpMenu）。
// 2026-11-04 用户统一裁决：目录菜单选中底与侧栏/设置菜单看齐（DSH_MENU_SELECTED_BG，
// 黑 4% alpha），原冷灰 10% 显著深于其他菜单。
// dashboard-dark-theme 4.2：theme.ts 常量消费改引 global.less 主题 CSS 变量
// （值源 theme.ts 档位镜像：浅档与原字面值逐字节一致、深档=D2 映射；var()
// 形态使切档零 React 参与即时生效，同名局部常量保持既有消费点字面不变）。
const DSH_MENU_SELECTED_BG = 'var(--fenix-menu-selected-bg)';
import { MERMAID_INIT_CONFIG, MERMAID_INIT_CONFIG_DARK } from './mermaidInit';
import { useThemeScheme } from '@/utils/themeHooks';
// slug 与标题提取单源（expand-help-docs-coverage-ux 3.1，D6：与 lint 侧同算法）
import { githubSlug, allocHeadingIdByLine, extractTocHeadings, createHelpLineScanner, tokenize, excerptAround } from './helpUtils';
import { resolveDiagramSrc } from './helpDiagram';
// 连续截图图库判定与列数单源（2026-12-19 用户指令；p 组件按段落起始行查表渲染）
import { findImageGalleries, galleryColumns } from './helpGallery';
import type { ImageGallery } from './helpGallery';
import type { HelpHeading } from './helpUtils';
import './help.css';

// SafeLink 声明为 react-markdown 的宽联合类型 Components['a']，兜底分支直接作 JSX
// 元素会触发 TS2604/TS2786，此处断言为具体锚点组件类型
const SafeLinkComp = SafeLink as ComponentType<AnchorHTMLAttributes<HTMLAnchorElement>>;
// 共享层 pre 以 JSX 元素形态复用（Components['pre'] 为含 string 成员的宽联合，断言为组件类型）
// node 须透传（共享层据 hast code 子节点 className 判定高亮语言），类型按 react-markdown 的 pre 组件签名断言
const SharedPre = markdownComponents.pre as ComponentType<ComponentProps<'pre'> & ExtraProps>;
// 共享层 p 同形态复用：非图库段落委托共享层（段落 14/1.9 样式项归共享层，帮助页不覆盖）
const SharedP = markdownComponents.p as ComponentType<ComponentProps<'p'> & ExtraProps>;

const DEFAULT_DOC = 'README.md';

// ── 分组 IA 与相对路径解析（restructure-help-docs-ia D5）──────────────
// 侧栏固定分组顺序与组标题（group="" 归附录区，README 索引位在附录区顶部）。
const HELP_DOC_GROUPS: Array<{ key: string; labelId: string }> = [
  { key: 'getting-started', labelId: 'help.index.group.gettingStarted' },
  { key: 'scenarios', labelId: 'help.index.group.scenarios' },
  { key: 'guides', labelId: 'help.index.group.guides' },
  { key: 'reference', labelId: 'help.index.group.reference' },
  { key: 'runbooks', labelId: 'help.index.group.runbooks' },
  { key: '', labelId: 'help.index.group.appendix' },
];

/** 目录按钮显示面剥离标题中全部括号段（2026-12-04 用户指令：括号剥离对所有
 *  标题都适用，不再限定尾部一组）——全角（…）与半角 (...) 的每一组都移除
 *  （不递归、不处理嵌套），剩余空白折叠并去首尾。仅作用于 HelpMenu 按钮文本
 *  渲染面（桌面侧栏与移动抽屉共用同一组件，两处一致）；正文 H1、搜索结果、
 *  本页目录条目、后端 meta 均不经过本 helper。 */
function stripBrackets(title: string): string {
  return title.replace(/[（(][^（()）]*[)）]/g, '').replace(/\s{2,}/g, ' ').trim();
}

/** 取 POSIX 风格相对路径的目录部分（无目录返回空串）。 */
function posixDirname(p: string): string {
  const i = p.lastIndexOf('/');
  return i < 0 ? '' : p.slice(0, i);
}

/** 归一化 POSIX 相对路径：消解 `.` / `..` 与重复斜杠。 */
function normalizePosix(p: string): string {
  const out: string[] = [];
  for (const seg of p.split('/')) {
    if (!seg || seg === '.') continue;
    if (seg === '..') {
      out.pop();
      continue;
    }
    out.push(seg);
  }
  return out.join('/');
}

/** 基础路径（去掉英文覆盖层前缀 en/）：清单、URL、导航与归属判定都用基础路径（bilingual-help-docs）。 */
function baseDocName(name: string): string {
  return name.replace(/^en\//, '');
}

/** 以当前文档所在目录为基解析文档内相对链接/图片 src。 */
function resolveFromDoc(currentDoc: string, rel: string): string {
  if (rel.startsWith('/')) return rel.replace(/^\/+/, '');
  return normalizePosix(`${posixDirname(currentDoc)}/${rel}`);
}

// 目录列 sticky 钉住偏移（2026-11-05 用户指令「菜单/目录不能滚走」）：目录本体
// 钉在固定标题带下缘——standalone = ProLayout 顶栏 56（fixed，标题承载于顶栏
// 插槽）；embed = 统一标题栏行壳位 60（PageTitleBar sticky top:0 + minHeight 60，
// 本列钉其下）。仅定位用途（sticky top），不吃高度链——与已退役的
// HELP_FRAME_OFFSET 定高偏移（旧 56/60，见 git 历史）数值巧合、职责不同。
// 改顶栏/行壳位高度须回校本值。
const HELP_TOC_STICKY_TOP = isEmbedMode() ? 60 : 56;

// remarkPlugins 提为模块级常量（code-review item e80d92a09a0e）：内联数组每次渲染
// 新建引用会让 react-markdown 对整篇文档重新 parse（移动端开合目录抽屉、isMobile
// 变化等重渲染均触发），比照 activities 页 ACTIVITY_REMARK_PLUGINS 模式复用同一引用
const HELP_REMARK_PLUGINS = [remarkGfm];

function getDocFromUrl(): string {
  try {
    const params = new URLSearchParams(window.location.hash.split('?')[1] || '');
    return params.get('doc') || DEFAULT_DOC;
  } catch {
    return DEFAULT_DOC;
  }
}

function setDocInUrl(name: string) {
  const base = window.location.hash.split('?')[0] || '#/';
  const query = name === DEFAULT_DOC ? '' : `?doc=${encodeURIComponent(name)}`;
  if (`${base}${query}` !== window.location.hash) {
    window.location.hash = `${base}${query}`;
  }
}

// ── Mermaid 渲染 ────────────────────────────────────────────────────

let mermaidIdCounter = 0;

/** 动态 import mermaid：首次调用时初始化，后续复用实例。 */
let mermaidPromise: Promise<typeof import('mermaid').default> | null = null;

function getMermaid() {
  if (!mermaidPromise) {
    // fix ab0d49fdcd19：动态 import 失败即清除缓存并重抛，后续 mermaid 块可重新
    // 触发加载；否则 rejected promise 被永久缓存，整页会话内所有图退化为源码展示
    mermaidPromise = import('mermaid')
      .then((m) => m.default)
      .catch((err) => {
        mermaidPromise = null;
        throw err;
      });
  }
  return mermaidPromise;
}

async function renderMermaid(code: string, container: HTMLDivElement, scheme: 'light' | 'dark', isCancelled?: () => boolean) {
  try {
    const mermaid = await getMermaid();
    const id = `mermaid-${++mermaidIdCounter}`;
    // 初始化（幂等，重复调用无害）；浅档 neutral 低饱和文档形态，深档 'dark'
    // 内置深色语义——否则边框/连接线/文字与页面黑底融合（2026-11-25 验收）。
    // 字号双层配置的原因与 sequence 级联覆写陷阱见 mermaidInit.ts 头注
    // （守卫 tests/mermaidFontSize.test.mjs）
    mermaid.initialize(scheme === 'dark' ? MERMAID_INIT_CONFIG_DARK : MERMAID_INIT_CONFIG);
    const { svg } = await mermaid.render(id, code);
    // fix 396c3992c5ba：任务已失效（切档/卸载触发的时效令牌置位）则丢弃落位——
    // 否则新旧两次渲染并发完成顺序不定，旧档 SVG 晚到会覆盖新档结果且无机制重绘
    if (isCancelled?.()) return;
    container.innerHTML = svg;
  } catch (err) {
    // 渲染失败回退显示原始代码（D3 规定：不白屏）；失效任务同样不落位回退文案，
    // 避免旧任务的失败回退覆盖新任务的成功结果
    if (isCancelled?.()) return;
    container.innerHTML = `<pre style="background:var(--ant-color-fill-quaternary);padding:12px;border-radius:4px;overflow:auto"><code>${code.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')}</code></pre>`;
  }
}

// 在途 mermaid 渲染任务集：图经动态 import + mermaid.render 异步注入 SVG，
// 渲染完成后页面布局才稳定；锚点滚动等布局敏感逻辑需等待其全部结束
const pendingMermaidRenders = new Set<Promise<void>>();

/** 锚点滚动等待在途渲染的时长上限：单个渲染挂起时不永久阻塞滚动。 */
const MERMAID_RENDER_WAIT_TIMEOUT_MS = 15_000;

/**
 * 等待当前所有在途 mermaid 渲染结束；无在途渲染时立即完成。
 * fix f8c735d6d825：等待以 15s 有界竞速封顶——mermaid.render / 动态 import 均
 * 无超时包裹，单个渲染挂起时对应 promise 永不 settle，无界 Promise.all 会让
 * 此后所有锚点跳转静默失效。超时只让「等待」放弃并放行滚动，不触碰
 * pendingMermaidRenders：任务条目仍由 MermaidBlock 的 finally 正常摘除，
 * 不干扰渲染任务自身的登记生命周期。
 */
async function waitForMermaidRenders(): Promise<void> {
  await Promise.race([
    Promise.all(pendingMermaidRenders).then(() => undefined),
    new Promise<void>((resolve) => { setTimeout(resolve, MERMAID_RENDER_WAIT_TIMEOUT_MS); }),
  ]);
}

// ── MermaidBlock：承接 language-mermaid 围栏块（由 pre 覆盖拦截后转入）──

function MermaidBlock({ code }: { code: string }) {
  const ref = useRef<HTMLDivElement>(null);
  // 订阅主题档：SVG 是注入式非 React 树，切档不会自动重绘——以 scheme 进
  // deps 驱动整图按新档重渲染（2026-11-25 深色档验收）
  const scheme = useThemeScheme();
  useEffect(() => {
    // fix 396c3992c5ba：局部 cancelled 时效令牌——deps 切换/卸载先走 cleanup 置位，
    // 上一轮在途渲染（含异常回退分支）经 renderMermaid 内令牌检查丢弃落位，
    // 不再出现旧档 SVG 晚到覆盖新档结果的竞态
    let cancelled = false;
    if (ref.current && code) {
      // 登记在途渲染任务（renderMermaid 内部全量捕获异常，不会 reject）
      const task = renderMermaid(code, ref.current, scheme, () => cancelled);
      pendingMermaidRenders.add(task);
      void task.finally(() => pendingMermaidRenders.delete(task));
    }
    return () => {
      cancelled = true;
    };
  }, [code, scheme]);
  return <div ref={ref} style={{ margin: '12px 0', minHeight: 40, display: 'flex', justifyContent: 'center' }} />;
}

// ── 锚点支持：heading id 注入 + 锚点滚动 ───────────────────────────

/** nodeText 入参的最小结构：渲染树节点的鸭子类型形状（元素按其 children 形状递归）。
 * React 19 起 ReactElement.props 收紧为 unknown 无法直接下钻，故以 children 形状
 * 参数化元素分支，nodeText 全链路可查类型；ReactNode 侧以断言入此类型（见 Heading）。 */
type MdNodeLike =
  | string
  | number
  | boolean
  | null
  | undefined
  | readonly MdNodeLike[]
  | ReactElement<{ children?: MdNodeLike }>;

/** 提取 React 子节点的纯文本（heading 文本 → slug 用）。 */
function nodeText(node: MdNodeLike): string {
  if (node == null || node === false || node === true) return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(nodeText).join('');
  if (typeof node === 'object' && 'props' in node && node.props) return nodeText(node.props.children);
  return '';
}

/** GitHub 风格 slug 与去重 id 分配已抽至 ./helpUtils（D6 单源：TOC 提取、渲染
 * 管线、Python lint 侧三方同算法），此处仅导入使用——本地实现已删除，防止双写漂移。 */

/** 平滑滚动收敛守卫句柄：连续跳转时作废上一跳的在途守卫，防陈旧目标延迟补落。 */
let anchorConvergeTimer: ReturnType<typeof setTimeout> | null = null;

/** 收敛守卫判定窗：无头/降帧环境下平滑滚动动画可能停滞数秒（验证引擎实测
 * scrollY 迟到 3-4s，越过断言窗口；help-toc-render-jump-highlight 打回根因）。
 * 跳转后超窗未到位即瞬时补落——真实浏览器 <1s 收敛，守卫不触发、平滑体验
 * 保持；仅动画停滞环境以跳变换落点及时性。 */
const ANCHOR_CONVERGE_TIMEOUT_MS = 1600;

/** 收敛判定容差（px）：标题视口顶已落 scrollMarginTop 上缘带即视为到位。 */
const ANCHOR_CONVERGE_EPSILON = 2;

/**
 * 平滑滚动到文档内锚点；锚点不存在时静默。
 *
 * 平滑优先（scrollIntoView behavior:'smooth'），随后挂收敛守卫：超窗后检查
 * 标题视口顶是否已落 scrollMarginTop 上缘带（到位判定不依赖滚动动画自身的
 * 帧推进），未到位即瞬时补落——instant/auto 滚动同步更新 scrollY 并派发
 * scroll 事件，既有滚动联动高亮（scroll 事件 → rAF compute）随即回正。
 * 保证「点击跳转落点及时」不依赖平滑动画推进速率（降帧环境落点迟到会让
 * 滚动联动高亮一同缺席，验证链打回实证）。文档触底钳制场景 scrollIntoView
 * 原生处理，守卫的二次补落在已钳位置为无害空操作。
 */
function scrollToAnchor(anchor: string) {
  try {
    const el = document.getElementById(anchor);
    if (!el) return;
    const marginTop = parseFloat(getComputedStyle(el).scrollMarginTop || '0') || 0;
    el.scrollIntoView({ behavior: 'smooth', block: 'start' });
    if (anchorConvergeTimer !== null) clearTimeout(anchorConvergeTimer);
    anchorConvergeTimer = setTimeout(() => {
      anchorConvergeTimer = null;
      // 元素已被卸载（切文档等）则不作补落
      if (!el.isConnected) return;
      if (el.getBoundingClientRect().top > marginTop + ANCHOR_CONVERGE_EPSILON) {
        el.scrollIntoView({ behavior: 'auto', block: 'start' });
      }
    }, ANCHOR_CONVERGE_TIMEOUT_MS);
  } catch {
    // 元素未挂载等异常：静默
  }
}

/** heading 组件工厂：保留原字号样式，按预分配「行号→id」表查表注入 GitHub slug id（重复标题按 -1/-2 去重，锚点跳转目标）。 */
function headingComponent(
  Tag: 'h1' | 'h2' | 'h3' | 'h4' | 'h5' | 'h6',
  style: CSSProperties,
  idByLine: Map<number, string>,
  aside?: string,
) {
  return function Heading({ node, children }: ExtraProps & { children?: ReactNode }) {
    // 纯查表、零渲染期分配副作用（code-review item 4eecebfb3d14）：id 全部来自
    // buildHelpComponents 对文档正文一次性预分配的 allocHeadingIdByLine（与
    // extractTocHeadings 同一分配单源），按标题源行号（hast node.position，1 基）
    // 查表取 id。原实现 useState 惰性初始化器写共享 slugCounts 计数表属副作用，
    // dev StrictMode 对初始化器双调用使重复标题计数翻倍、DOM id 序列与 TOC
    // 提取侧错位；查表后任何挂载次数/渲染轮次下两侧序列恒一致（并发渲染丢弃
    // 重放、StrictMode 双挂载同理，code-review item 3b810b5fda58 的 ref 写入
    // 问题一并消除）。node 不透传 DOM（口径同 code/pre/a）。扫描口径外标题
    // （setext/引用块内等，查表落空）回退裸 slug 纯函数：TOC 不收录、不占去重
    // 槽位，仅保证节点不产出空 id。
    // ReactNode 无法结构匹配 MdNodeLike（React 19 下元素 props 为 unknown），此处按
    // nodeText 的鸭子类型口径断言入参（运行时形状不变，编译期检查在 nodeText 内完成）
    const line = node?.position?.start.line;
    const id = (line != null ? idByLine.get(line) : undefined) || githubSlug(nodeText(children as MdNodeLike));
    // h1 携带元信息 aside（2026-12-16 用户指令「最后更新…适用版本…」与标题同行、右端对齐）：
    // 标题列可收缩，aside 不换行；窄屏放不下时 aside 经 margin-left:auto 落到下一行仍右对齐
    if (aside) {
      return (
        <Tag
          id={id}
          style={{ ...style, scrollMarginTop: 76, display: 'flex', flexWrap: 'wrap', alignItems: 'baseline', columnGap: 16 }}
        >
          <span style={{ minWidth: 0 }}>{children}</span>
          <span
            style={{
              marginLeft: 'auto',
              flexShrink: 0,
              fontSize: 12,
              fontWeight: 400,
              lineHeight: 1.5,
              color: 'var(--ant-color-text-tertiary)',
              whiteSpace: 'nowrap',
            }}
          >
            {aside}
          </span>
        </Tag>
      );
    }
    return (
      <Tag id={id} style={{ ...style, scrollMarginTop: 76 }}>
        {children}
      </Tag>
    );
  };
}

// ── 语义 SVG 图内联渲染（rewrite-help-docs-for-users 2.3 / design D4/D5）──

const DIAGRAM_FORBIDDEN_TAGS = new Set(['script', 'foreignobject', 'iframe', 'image', 'a', 'style']);

/** DOMParser 解析 SVG 文本 → 白名单净化 → 返回 svg 根元素（失败返回 null）。 */
function sanitizeSvgText(text: string, alt: string): SVGSVGElement | null {
  try {
    const doc = new DOMParser().parseFromString(text, 'image/svg+xml');
    const root = doc.documentElement;
    if (!root || (root.localName || root.tagName).toLowerCase() !== 'svg') return null;
    const walk = (el: Element) => {
      for (const attr of Array.from(el.attributes)) {
        const name = attr.name.toLowerCase();
        if (name.startsWith('on')) {
          el.removeAttribute(attr.name);
        } else if (
          (name === 'href' || name === 'xlink:href') &&
          !attr.value.trim().startsWith('#')
        ) {
          el.removeAttribute(attr.name);
        }
      }
      for (const child of Array.from(el.children)) {
        const tag = (child.localName || child.tagName).toLowerCase();
        if (DIAGRAM_FORBIDDEN_TAGS.has(tag)) {
          child.remove();
        } else {
          walk(child);
        }
      }
    };
    walk(root);
    const cls = root.getAttribute('class') || '';
    if (!cls.split(/\s+/).includes('fenix-diagram')) {
      root.setAttribute('class', `${cls} fenix-diagram`.trim());
    }
    if (!root.getAttribute('aria-label') && !root.getAttribute('aria-labelledby')) {
      root.setAttribute('aria-label', alt);
    }
    return root as unknown as SVGSVGElement;
  } catch {
    return null;
  }
}

/** 内联语义 SVG：fetch 端点文本 → DOMParser 净化 → 内联 SVG；任一失败回退 <img>。
 *  2026-12-17 用户指令「图片显示宽度 ≤ 内容宽度 80%，点击查看完整比例」：显示态限宽 80% 居中
 *  （help.css .fenix-diagram-wrap），点击/Enter 打开弹窗按 100% 宽度重放同一份净化后的 SVG
 *  （原始 .svg 文件不含颜色，直接打开不可读，完整比例只能以内联形态呈现；弹窗内 .fenix-diagram
 *  词表经同一文档的 CSS 变量继续生效）。 */
function InlineDiagram({ name, alt, imgProps, caption }: { name: string; alt: string; imgProps: Record<string, unknown>; caption: (text: string) => string }) {
  const endpoint = `${withApiBase('/api/help/image')}?name=${encodeURIComponent(name)}`;
  const [markup, setMarkup] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  const [fullOpen, setFullOpen] = useState(false);
  const [svgTitle, setSvgTitle] = useState('');
  useEffect(() => {
    let cancelled = false;
    setFailed(false);
    setMarkup(null);
    (async () => {
      try {
        const res = await fetch(endpoint);
        if (!res.ok) throw new Error(`http ${res.status}`);
        const text = await res.text();
        if (cancelled) return;
        const svg = sanitizeSvgText(text, alt);
        if (!svg) { setFailed(true); return; }
        // 弹窗标题取 SVG 自带 <title>（短句）；alt 是整段散文，作标题会压到关闭按钮
        setSvgTitle(svg.querySelector('title')?.textContent?.trim() || alt.slice(0, 40));
        setMarkup(new XMLSerializer().serializeToString(svg));
      } catch {
        if (!cancelled) setFailed(true);
      }
    })();
    return () => { cancelled = true; };
  }, [endpoint, alt]);
  if (markup && !failed) {
    return (
      <>
        <figure className="help-figure">
          <span
            className="fenix-diagram-wrap"
            role="button"
            tabIndex={0}
            aria-label={alt}
            onClick={() => setFullOpen(true)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                setFullOpen(true);
              }
            }}
            dangerouslySetInnerHTML={{ __html: markup }}
          />
          <figcaption className="help-figure-caption">{caption(svgTitle || alt)}</figcaption>
        </figure>
        <Modal
          open={fullOpen}
          title={svgTitle}
          footer={null}
          width="90vw"
          centered
          onCancel={() => setFullOpen(false)}
          onOk={() => setFullOpen(false)}
          styles={{ body: { padding: '16px' } }}
        >
          <div
            className="fenix-diagram-full"
            style={{ width: '100%' }}
            dangerouslySetInnerHTML={{ __html: markup }}
          />
        </Modal>
      </>
    );
  }
  return (
    <figure className="help-figure help-figure-png">
      <Image
        className="help-figure-img"
        src={endpoint}
        alt={alt}
        preview={{ mask: null }}
        {...(imgProps as Record<string, never>)}
      />
      {alt ? <figcaption className="help-figure-caption">{caption(alt)}</figcaption> : null}
    </figure>
  );
}

// ── 连续截图图库（2026-12-19 用户指令，参照 dev.icyfenix.cn 首页 FIG. 7/8/9 缩略卡）──

/** 图库：一张起一行 2–4 张并排缩略卡（列数经 CSS 变量注入 help.css .help-gallery 网格），
 *  替代连续垂直平铺。缩略框 16:9 定比、contain 完整呈现（帮助截图长宽比 0.58–4.8 不等，
 *  裁切会丢内容）；图注「图-N 」+ alt 左对齐 3 行截断（全文在 title 与预览）；
 *  点击进入 antd Image 预览，PreviewGroup 使组内可左右切换。门面图不进图库（helpGallery.ts）。 */
function HelpGallery({ gallery, assetDoc, caption }: {
  gallery: ImageGallery;
  assetDoc: string;
  caption: (line: number | undefined, text: string) => string;
}) {
  const { cols, colsNarrow } = galleryColumns(gallery.items.length);
  // 外链 src 原样、相对路径以实际取到的文档目录为基解析后转图片端点 URL（口径同 img 组件）
  const items = gallery.items.map((it) => ({
    key: it.line,
    alt: it.alt || '',
    src: /^https?:\/\//i.test(it.src)
      ? it.src
      : `${withApiBase('/api/help/image')}?name=${encodeURIComponent(resolveFromDoc(assetDoc, it.src))}`,
  }));
  return (
    <div
      className="help-gallery"
      data-testid="help-gallery"
      style={{ '--help-gallery-cols': cols, '--help-gallery-cols-narrow': colsNarrow } as CSSProperties}
    >
      <Image.PreviewGroup items={items.map(({ src, alt }) => ({ src, alt }))}>
        {items.map(({ key, src, alt }) => {
          // 无 alt 不出图注（口径同单图 img 分支）
          const cap = alt ? caption(key, alt).trim() : '';
          return (
            <figure key={key} className="help-figure help-gallery-item">
              <div className="help-gallery-thumb">
                <Image className="help-gallery-img" src={src} alt={alt} preview={{ mask: null }} />
              </div>
              {cap ? (
                <figcaption className="help-figure-caption" title={cap}>{cap}</figcaption>
              ) : null}
            </figure>
          );
        })}
      </Image.PreviewGroup>
    </div>
  );
}

// ── MarkdownComponents：扩展 markdownComponents，拦截 mermaid + 帮助文档链接 ──

function buildHelpComponents(
  onNavigate: (docName: string, anchor?: string) => void,
  docs: HelpDocMeta[],
  currentDoc: string,
  assetDoc: string,
  content: string,
  locale: string,
  formatMessage: (desc: { id: string }, values?: Record<string, unknown>) => string,
): Components {
  // 界面语言（bilingual-help-docs）：图注前缀与元信息行形态随语言；currentDoc 是基础路径
  // （链接解析/清单命中），assetDoc 是实际取到的路径（可能带 en/ 前缀，图片/图内相对路径以它为基）
  const isEn = /^en/i.test(locale || '');
  const docNames = new Set(docs.map((d) => d.name));
  // 本轮文档的 heading id 预分配表（1 基行号 → id）：与 extractTocHeadings 同一
  // 分配单源（helpUtils.allocHeadings），随本轮 components 的生命周期新建（重建
  // components 即按本轮 content 重建）；Heading 组件仅查表，渲染期零计数副作用
  // （见 headingComponent 注释，code-review item 4eecebfb3d14）
  const idByLine = allocHeadingIdByLine(content);
  // 元信息行（知识页契约：主标题后的 `> 最后更新：YYYY-MM-DD ｜ 适用版本：…`）：文本由 h1
  // 以 aside 形态右对齐渲染，原 blockquote 节点不再单独占行（行号取自源文，与 h1 同一 content）
  // 图注编号（2026-12-17 用户指令「图注统一以“图-XXXX”开头」）：按文档内 ![...](...) 出现顺序
  // 从 1 编号，按源行号查表（与 heading id 同一预分配思路：渲染期零计数副作用）
  const figureNoByLine = new Map<number, number>();
  content.split('\n').forEach((ln, i) => {
    if (/!\[[^\]]*\]\(/.test(ln)) figureNoByLine.set(i + 1, figureNoByLine.size + 1);
  });
  const figureCaption = (line: number | undefined, text: string) =>
    // 前缀文案经 intl 目录接线（help.index.figureCaption 双语键）：
    // 硬编码中文模板字面量违反 noHardcodedZh 红线（打回修复轮 R2 修产品面）
    formatMessage(
      { id: 'help.index.figureCaption' },
      { num: String((line != null && figureNoByLine.get(line)) || ''), text },
    ).trim();
  // 连续截图图库（2026-12-19 用户指令）：按源行预扫描归并段（与 heading id / 图注编号同一
  // 预分配思路，渲染期零副作用）；门面图判定以实际取到的文档目录为基（assetDoc）
  const galleries = findImageGalleries(content, posixDirname(assetDoc));
  // 元信息行双语：中文「最后更新：… ｜ 适用版本：…」/ 英文「Last updated: … ｜ Applies to: …」
  const metaMatch = /^> (?:最后更新：|Last updated: )\d{4}-\d{2}-\d{2} ｜ (?:适用版本：|Applies to: )[^\n]+$/m.exec(content);
  const metaText = metaMatch ? metaMatch[0].replace(/^> /, '') : undefined;
  const metaLine = metaMatch ? content.slice(0, metaMatch.index).split('\n').length : -1;
  return {
    ...markdownComponents,
    blockquote({ node, children }: ComponentProps<'blockquote'> & ExtraProps) {
      if (node?.position?.start.line === metaLine) return null;
      // 引用块样式（2026-12-17 用户指令：原为 antd reset 后的裸 blockquote，与正文无异）：
      // 左侧强调竖线 + 次级字色 + 浅底，规则落 help.css .help-blockquote（token 取色，零动画）
      return <blockquote className="help-blockquote">{children}</blockquote>;
    },
    // 连续截图图库：段落起始行命中图库首行 → 渲染整座图库（段落本身只含图片，由
    // helpGallery.ts 的「独立成行」口径保证，children 弃用）；命中成员行（非首行的图片
    // 段落）→ 渲染 null（已并入图库）；其余段落委托共享层 p
    p({ node, children }: ComponentProps<'p'> & ExtraProps) {
      const line = node?.position?.start.line;
      const gallery = line != null ? galleries.byStartLine.get(line) : undefined;
      if (gallery) return <HelpGallery gallery={gallery} assetDoc={assetDoc} caption={figureCaption} />;
      if (line != null && galleries.memberLines.has(line)) return null;
      return <SharedP>{children}</SharedP>;
    },
    // 行内 code / 围栏 code 不再覆盖：沿用共享层 chip（链接色字 + 中性底 + 等宽栈）
    // 与块级形态，使帮助页与提示词面板、SPEC 文档弹窗、知识页签同一观感
    // （2026-12-16 用户裁决：帮助页接入共享层，蓝色 chip 写入 DESIGN.md）。
    // mermaid 代码块：pre 的 children 是尚未渲染的 code 组件元素（type 为 components
    // 里的 code 函数，永远不会是 MermaidBlock），无法据 children 识别；react-markdown
    // 开启 passNode，按注入的 hast 元数据判定——pre 的 children[0] 即 code 节点，
    // 其 className 含 language-mermaid。命中则直接返回图容器使其脱离 pre
    //（pre 仅允许 phrasing content，<pre><div> 属非法嵌套）；其余代码块原样渲染 pre
    pre({ node, children }: ComponentProps<'pre'> & ExtraProps) {
      const code = node?.children?.[0];
      if (code?.type === 'element') {
        const { className } = code.properties ?? {};
        if (Array.isArray(className) && className.includes('language-mermaid')) {
          const text = code.children[0];
          const codeStr = text?.type === 'text' ? text.value.replace(/\n$/, '') : '';
          return <MermaidBlock code={codeStr} />;
        }
      }
      // 普通代码块委托共享层 pre（#f6f8fa 底 / 深档常量、12px 16px、13/1.6；带 language-xxx
      // 类名时经 PrismLight 高亮）——以 JSX 元素形态调用，hooks 归属共享组件自身；node 必须
      // 透传：共享层据 hast code 子节点的 className 判定语言，缺 node 即回落纯文本
      return <SharedPre node={node}>{children}</SharedPre>;
    },
    // heading 注入 GitHub slug id（页内锚点跳转目标）；字号同 markdownComponents（h1 28 阶内）
    h1: headingComponent('h1', { fontSize: 28, fontWeight: 600 }, idByLine, metaText),
    h2: headingComponent('h2', { fontSize: 16, fontWeight: 600 }, idByLine),
    h3: headingComponent('h3', { fontSize: 14, fontWeight: 600 }, idByLine),
    h4: headingComponent('h4', { fontSize: 14, fontWeight: 400 }, idByLine),
    h5: headingComponent('h5', { fontSize: 14, fontWeight: 400 }, idByLine),
    h6: headingComponent('h6', { fontSize: 14, fontWeight: 400 }, idByLine),
    // node 剔除同 code/pre（passNode 注入的 hast 元数据不透传到 <a>/SafeLink）
    a({ node: _node, href, children, ...rest }: ComponentProps<'a'> & ExtraProps) {
      // 纯锚点（#xxx，排除 SPA 路由 #/）：当前文档页内滚动。判定条件复用 SafeLink
      // 的 isPageAnchor 单一口径源；分支不删、不能交由兜底 SafeLinkComp 承接——
      // 其管线不给标题生成 id，锚点分支仅拦截原生跳转不做滚动定位（见 SpecDocModal
      // 注释），本管线已注入 heading slug id，须做真实平滑滚动
      if (href && isPageAnchor(href)) {
        // {...rest} 前置：href/onClick 置于展开之后，拦截逻辑不被同名透传属性覆盖
        // （code-review item 5499a5f0770e）
        return (
          <a
            {...rest}
            href={href}
            onClick={(e) => { e.preventDefault(); scrollToAnchor(href.slice(1)); }}
            style={{ color: 'var(--ant-color-link)', cursor: 'pointer' }}
          >
            {children}
          </a>
        );
      }
      // 拦截指向帮助文档的相对链接（如 ../install.md、09-config.md#hooks）。
      // P1 分组 IA：文档内相对链接以**当前文档所在目录**为基解析（不再以
      // docs/help/ 根为基），解析结果命中清单才做页内切换。
      if (href && !href.startsWith('http') && !href.startsWith('mailto:')) {
        let docPart = href;
        let anchor = '';
        const hashIdx = href.indexOf('#');
        if (hashIdx >= 0) {
          anchor = href.slice(hashIdx + 1);
          docPart = href.slice(0, hashIdx);
        }
        let target: string | null = null;
        const resolved = resolveFromDoc(currentDoc, docPart);
        if (docNames.has(resolved)) target = resolved;
        if (target) {
          // {...rest} 前置：href/onClick 置于展开之后，拦截逻辑不被同名透传属性覆盖
          // （code-review item 5499a5f0770e）
          return (
            <a
              {...rest}
              href={`#${window.location.hash.split('?')[0].replace('#', '')}?doc=${encodeURIComponent(target)}`}
              onClick={(e) => { e.preventDefault(); onNavigate(target!, anchor || undefined); }}
              style={{ color: 'var(--ant-color-link)', cursor: 'pointer' }}
            >
              {children}
            </a>
          );
        }
        // 解析后不在帮助文档集内的仓库相对 .md 链接（如指向 spec/knowledge 能力页）：
        // 不触发页内文档切换、不向文档端点发越界请求，按路径文本渲染——
        // 渲染 href 路径（docPart）而非链接标签，用户可见链接的真实去向
        if (docPart.endsWith('.md')) {
          // 显示为仓库相对路径（去掉 ../ 前缀，如 spec/knowledge/domains/…）：中英文稿写法一致，
          // 读者看到的去向统一（2026-12-17 用户指令）
          return <span>{docPart.replace(/^(\.\.\/)+/, '')}</span>;
        }
      }
      // 其它链接：复用 SafeLink 的协议白名单兜底（非白名单协议/无效 URL 降级为纯文本），
      // 与 SpecDocModal 的 markdown 链接安全口径保持一致
      return <SafeLinkComp href={href} {...rest}>{children}</SafeLinkComp>;
    },
    // 图片：http(s) 外链 src 原样输出不经代理；其余（相对路径）src 以**当前
    // 文档所在目录**为基解析（P1 分组 IA，如 guides/16-*.md 的 `../images/x.png`
    // → `images/x.png`），再转图片端点 URL（端点路径相对 docs/help/ 根）。
    img({ node, src, alt, ...rest }: ComponentProps<'img'> & ExtraProps) {
      if (!src) return null;
      const caption = (text: string) => figureCaption(node?.position?.start.line, text);
      // 截图（PNG 等）：antd Image 自带预览——点击弹出可缩放/旋转的完整比例视图；显示宽度经
      // help.css .help-figure 限制在内容宽度 80% 并居中（2026-12-17 用户指令）
      if (/^https?:\/\//i.test(src)) {
        return (
          <figure className="help-figure help-figure-png">
            <Image className="help-figure-img" src={src} alt={alt ?? ''} preview={{ mask: null }} />
            {alt ? <figcaption className="help-figure-caption">{caption(alt)}</figcaption> : null}
          </figure>
        );
      }
      // 语义 SVG 门面图（diagrams/*.svg）：内联渲染以吃页面 CSS 词表；失败回退 <img>
      const diagram = resolveDiagramSrc(src, posixDirname(assetDoc));
      if (diagram.inline && diagram.name) {
        return (
          <InlineDiagram
            name={diagram.name}
            alt={alt ?? ''}
            imgProps={rest as Record<string, unknown>}
            caption={caption}
          />
        );
      }
      const resolved = resolveFromDoc(assetDoc, src);
      return (
        <figure className="help-figure help-figure-png">
          <Image
            className="help-figure-img"
            src={`${withApiBase('/api/help/image')}?name=${encodeURIComponent(resolved)}`}
            alt={alt ?? ''}
            preview={{ mask: null }}
          />
          {alt ? <figcaption className="help-figure-caption">{caption(alt)}</figcaption> : null}
        </figure>
      );
    },
  };
}

// fix b4b6a0746dbe：无 href 的可点击 <a> 不进 tab 序，键盘 Enter/Space 也不触发
// onClick——键盘用户无法激活搜索结果/本页目录/上下篇导航。对齐 activities 页
// anchorActivate 修复模式：调用点补 role="button"+tabIndex={0} 使其可聚焦，
// 本助手补 keydown 激活；Space 须 preventDefault 防触发同时滚动页面
function anchorActivate(handler: () => void) {
  return (e: ReactKeyboardEvent) => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      handler();
    }
  };
}

// ── 主组件 ──────────────────────────────────────────────────────────

/** 目录菜单：语义 <ol>（2026-12-04 用户指令：不再显示「一、二、…」序号，
 *  help.css 的 CSS 计数器已移除）；可点击语义由 li 内的真实 <button> 承担，
 *  不在 li 上覆写列表项角色；选中态高亮，桌面侧栏与移动抽屉共用。 */
function HelpMenu({ docs, currentDoc, onDocChange }: {
  docs: HelpDocMeta[];
  currentDoc: string;
  onDocChange: (name: string) => void;
}) {
  // 按组固定顺序分节渲染（组标题经 intl 目录：入门/指南/参考/运维手册/附录）；
  // docs 已由后端按 HELP_DOC_ORDER 排好序，这里只做稳定分组，组内顺序不变。
  const intl = useIntl();
  const sections = HELP_DOC_GROUPS
    .map((g) => ({ ...g, items: docs.filter((d) => (d.group ?? '') === g.key) }))
    .filter((s) => s.items.length > 0);
  return (
    <div className="help-menu-sections">
      {sections.map((section) => (
        <div key={section.key || 'appendix'} className="help-menu-group">
          <div className="help-menu-group-title">{intl.formatMessage({ id: section.labelId })}</div>
          <ol className="help-menu">
            {section.items.map((d) => (
              <li
                key={d.name}
                className="help-menu-item"
                aria-current={d.name === currentDoc ? 'page' : undefined}
              >
                {/* 真实 <button> 承担可点击语义：Enter/Space 激活由原生按钮行为提供。
                    选中底色走 theme.ts 单源冷灰（help.css 注释：primary-bg 族在黑主色
                    下派生暗色 ramp，不可用）；选中态只由底色承载，文字保持常规色 */}
                <button
                  type="button"
                  onClick={() => onDocChange(d.name)}
                  style={d.name === currentDoc ? { background: DSH_MENU_SELECTED_BG } : undefined}
                >
                  {/* 按钮显示面剥离全部括号段（stripBrackets，桌面+移动抽屉一致） */}
                  {stripBrackets((/^en/i.test(intl.locale) && d.title_en) || d.title)}
                </button>
              </li>
            ))}
          </ol>
        </div>
      ))}
    </div>
  );
}

// ── 站内搜索（expand-help-docs-coverage-ux 3.2，design D2：纯前端内存倒排）──

/** 单篇文档的搜索索引切片：文档级 token 集 + 小节切片（含标题锚点与 token 集）。 */
interface IndexedDoc {
  meta: HelpDocMeta;
  docTokens: Set<string>;
  sections: Array<{ title: string; anchor: string; tokens: Set<string>; text: string }>;
}

/** 查询结果：命中文档（按命中数降序）+ 命中小节（top2，含摘录）。 */
interface SearchHit {
  meta: HelpDocMeta;
  score: number;
  sections: Array<{ title: string; anchor: string; excerpt: string }>;
}

/**
 * 把正文按小节标题切片：从每个 h2/h3 标题行起，到下一个 h2/h3 标题行止。
 * 与 extractTocHeadings 同源（helpUtils.extractHeadings），锚点 id 与渲染 DOM 严格一致。
 */
function sliceSections(content: string): Array<{ title: string; anchor: string; text: string }> {
  // 粗切片：行级扫描复用 helpUtils.createHelpLineScanner 单一函数（code-review
  // item 0439bb2be1ce：围栏判定与标题行判定与 extractHeadings 完全同源，收敛
  // 此处复制粘贴的双份维护；围栏口径修正见 96bd0bbdcafe）。这里只需分界，
  // 不需要逐标题 slug——锚点 id 从 extractTocHeadings 取
  const lines = content.split('\n');
  const out: Array<{ title: string; anchor: string; text: string }> = [];
  let cur: { title: string; anchor: string; buf: string[] } | null = null;
  const headings = extractTocHeadings(content);
  let hIdx = 0;
  const scanLine = createHelpLineScanner();
  for (const rawLine of lines) {
    const s = scanLine(rawLine);
    // 非边界行（围栏开合行、围栏内代码行、缩进≥4 代码块行、普通正文行）的
    // heading 恒为 null：不作分界，原样进小节文本
    const hm = s.heading;
    // 空标题行（「## 」、图片锚文本为空等）经 scanner 的 inlinePlainText 非空
    // 校验（heading.text 为空串）不算小节分界，保证本扫描的分界序与
    // extractTocHeadings 的收录序一一对应，hIdx 顺序消费不错位。
    // 分界层级恰为 h2/h3（code-review item 9fed2f12cae3 收紧、2a04b2395aec 补漏）：
    // 下方消费的 headings 只收 h2/h3，h1 主标题（全部帮助文档首行）或 h4 等
    // 若也消耗 hIdx 槽位，会把其后所有小节的 title/anchor 整体后错一位、尾部
    // 小节因 headings[hIdx] 为 undefined 整体丢弃——须恰好 2/3 才与
    // extractTocHeadings 收录序一一对应
    const isHeading = !!hm && (hm.level === 2 || hm.level === 3) && !!hm.text;
    if (isHeading) {
      if (cur) out.push({ title: cur.title, anchor: cur.anchor, text: cur.buf.join('\n') });
      // extractTocHeadings 与本扫描的标题序一致（同一 scanner 围栏口径）；
      // 根级前置内容的 heading 序号对齐由下方 hIdx 顺序消费保证
      const h = headings[hIdx];
      cur = h ? { title: h.text, anchor: h.id, buf: [] } : null;
      hIdx++;
      continue;
    }
    if (cur) cur.buf.push(rawLine);
  }
  if (cur) out.push({ title: cur.title, anchor: cur.anchor, text: cur.buf.join('\n') });
  return out;
}

/** 建索引：拉取全部文档正文（清单已知后逐篇并发），切片 + 切词。 */
// [fenix-ignore:3d2cdf891b3e] 无上限并发属既有设计取舍：design D2 已声明纯前端内存倒排（上方区段头注释），帮助文档规模有界且单篇失败有 try/catch 兜底不阻塞建索引，窗口化并发属超前优化
async function buildSearchIndex(docs: HelpDocMeta[], locale: string): Promise<{ sections: IndexedDoc[]; inverted: Map<string, Set<number>> }> {
  const isEn = /^en/i.test(locale || '');
  const items = await Promise.all(
    docs.map(async (meta) => {
      try {
        const d = await getHelpDocLocalized(meta.name, locale);
        const docTitle = (isEn && meta.title_en) || meta.title;
        const secs = sliceSections(d.content).map((s) => {
          const tokens = new Set(tokenize(`${s.title}\n${s.text}`));
          return { ...s, tokens };
        });
        const docTokens = new Set<string>();
        for (const s of secs) s.tokens.forEach((t) => docTokens.add(t));
        // 无小节文档（如短 README）：整篇作为一个可命中条目
        if (!secs.length && d.content) {
          const tokens = new Set(tokenize(`${docTitle}\n${d.content}`));
          secs.push({ title: docTitle, anchor: '', tokens, text: d.content });
          tokens.forEach((t) => docTokens.add(t));
        }
        return { meta, docTokens, sections: secs };
      } catch {
        // 单篇拉取失败：该篇不参与搜索（不阻塞索引构建）
        return { meta, docTokens: new Set<string>(), sections: [] };
      }
    }),
  );
  const inverted = new Map<string, Set<number>>();
  items.forEach((it, i) => {
    it.docTokens.forEach((t) => {
      let s = inverted.get(t);
      if (!s) { s = new Set(); inverted.set(t, s); }
      s.add(i);
    });
  });
  return { sections: items, inverted };
}

/** 搜索框 + 结果面板（结果含文档标题、命中小节与 ±40 字符摘录，点击直达）。
 *  titlebar（revise-help-page-layout 1.1）：标题栏 filters 槽位形态——280px
 *  定宽 + small 28px 档（unified-page-title-bar 形态基准），结果面板随 28px
 *  输入框收窄落点；缺省为正文头部独立行旧形态（移动端继续使用）。 */
function HelpSearch({ docs, docsError = '', onNavigate, titlebar = false }: { docs: HelpDocMeta[]; docsError?: string; onNavigate: (name: string, anchor?: string) => void; titlebar?: boolean }) {
  const intl = useIntl();
  const [index, setIndex] = useState<{ sections: IndexedDoc[]; inverted: Map<string, Set<number>> } | null>(null);
  const [query, setQuery] = useState('');
  // 索引构建：进入帮助中心（docs 清单就绪）时一次性拉全量正文；
  // intl.locale：界面语言切换时按新语言重建索引（正文语言随 locale 拉取，
  // 口径同单篇加载 effect 的语言重取）
  useEffect(() => {
    if (!docs.length) return;
    let cancelled = false;
    setIndex(null);
    buildSearchIndex(docs, intl.locale)
      .then((idx) => { if (!cancelled) setIndex(idx); })
      .catch(() => { if (!cancelled) setIndex({ sections: [], inverted: new Map() }); });
    return () => { cancelled = true; };
  }, [docs, intl.locale]);

  const hits: SearchHit[] = useMemo(() => {
    const q = query.trim();
    if (!index || !q) return [];
    const rawTokens = Array.from(new Set(tokenize(q)));
    if (!rawTokens.length) return [];
    // 英文词按词边界前缀展开（spec「按词边界匹配」）：查询 token 之外，把索引中
    // 以其为词首的 token 一并纳入（「depend」命中 depends/depends_on 等长词）——
    // 索引 token 量级为千级，遍历成本可忽略；中文 bigram 查询精确命中不受影响。
    const qTokens = rawTokens.slice();
    for (const t of rawTokens) {
      for (const key of index.inverted.keys()) {
        if (key !== t && key.startsWith(t)) qTokens.push(key);
      }
    }
    // 倒排求交（AND）只用原始 rawTokens：展开 token 参与求交会把只含长词
    // （前缀命中）不含原词的文档在交集非空时整体排除（fix 2b3f209f810b）；
    // 展开 token 走下方 OR 补充与小节计分路径保住前缀召回
    const sets = rawTokens.map((t) => index.inverted.get(t));
    const orScores = new Map<number, number>();
    const andIds = new Set<number>();
    if (sets.every(Boolean)) {
      const inter = new Set<number>(sets[0]!);
      for (const s of sets.slice(1)) {
        for (const id of Array.from(inter)) if (!s!.has(id)) inter.delete(id);
      }
      inter.forEach((id) => andIds.add(id));
    }
    // OR 补充：交集空回退并集按命中 token 数排序（既有回退语义，单 token 查询
    // 两者等价）；交集非空但有前缀展开命中时补充只含长词的文档，排序落在
    // 加权置顶的 AND 精确命中之后
    let docIds: number[] = [];
    if (!andIds.size || qTokens.length > rawTokens.length) {
      for (const t of qTokens) {
        for (const id of index.inverted.get(t) ?? []) orScores.set(id, (orScores.get(id) ?? 0) + 1);
      }
      const ranked = Array.from(orScores.entries()).sort((a, b) => b[1] - a[1]).map(([id]) => id);
      docIds = andIds.size ? [...Array.from(andIds), ...ranked.filter((id) => !andIds.has(id))] : ranked;
    } else {
      docIds = Array.from(andIds);
    }
    return docIds
      .map((id) => {
        const it = index.sections[id];
        // 小节命中：含任一查询 token，按命中 token 数排序取 top2
        const secHits = it.sections
          .map((s) => {
            let n = 0;
            for (const t of qTokens) if (s.tokens.has(t)) n++;
            return { s, n };
          })
          .filter((x) => x.n > 0)
          .sort((a, b) => b.n - a.n)
          .slice(0, 2)
          .map(({ s }) => ({ title: s.title, anchor: s.anchor, excerpt: excerptAround(s.text, qTokens) }));
        let score = secHits.reduce((acc, _, i) => acc + secHits.length - i, 0);
        if (andIds.has(id)) score += rawTokens.length; // AND 全命中加权置顶（基准原始 token 数，不随前缀展开漂移）
        return { meta: it.meta, score, sections: secHits };
      })
      .sort((a, b) => b.score - a.score)
      .slice(0, 8);
  }, [index, query]);

  const hasQuery = query.trim().length > 0;
  return (
    <div data-testid={titlebar ? 'help-search-titlebar' : undefined} style={titlebar ? { position: 'relative', width: 280, flex: 'none' } : { position: 'relative', maxWidth: 520, width: '100%' }}>
      <Input
        allowClear
        size={titlebar ? 'small' : undefined}
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        placeholder={intl.formatMessage({ id: 'help.index.searchPlaceholder' })}
        prefix={<SearchOutlined style={{ color: 'var(--ant-color-text-quaternary)' }} />}
      />
      {hasQuery && (
        <Card
          size="small"
          style={{
            position: 'absolute', top: titlebar ? 34 : 40, left: 0, right: 0, zIndex: 20,
            maxHeight: 420, overflowY: 'auto',
            boxShadow: '0 4px 16px rgba(0,0,0,0.12)',
          }}
          styles={{ body: { padding: '4px 8px' } }}
        >
          {/* fix d5a408839472：文档清单加载失败时 docs 为空、索引 effect 前置不满足
              永不构建，失败态渲染「搜索不可用」终态而非永久停留「索引构建中」；
              重试走既有清单重载入口（renderContent 的 docsError Alert），面板不另设 */}
          {!index && !docsError && <div style={{ padding: '8px 12px', color: 'var(--ant-color-text-description)' }}>{intl.formatMessage({ id: 'help.index.searchIndexBuilding' })}</div>}
          {!index && docsError && <div style={{ padding: '8px 12px', color: 'var(--ant-color-text-description)' }}>{intl.formatMessage({ id: 'help.index.searchUnavailable' })}</div>}
          {index && !hits.length && <div style={{ padding: '8px 12px', color: 'var(--ant-color-text-description)' }}>{intl.formatMessage({ id: 'help.index.searchEmpty' })}</div>}
          {index && hits.map((hit) => (
            <div key={hit.meta.name} style={{ padding: '6px 4px', borderBottom: '1px solid var(--ant-color-border-secondary)' }}>
              {/* 键盘可达（fix b4b6a0746dbe）：role/tabIndex/Enter+Space 激活
                  同 anchorActivate 口径 */}
              <a
                role="button"
                tabIndex={0}
                onKeyDown={anchorActivate(() => { onNavigate(hit.meta.name); setQuery(''); })}
                onClick={(e) => { e.preventDefault(); onNavigate(hit.meta.name); setQuery(''); }}
                style={{ color: 'var(--ant-color-link)', fontWeight: 600, cursor: 'pointer' }}
              >
                {hit.meta.title}
              </a>
              {hit.sections.map((s) => (
                <div key={`${hit.meta.name}#${s.anchor}`} style={{ marginTop: 2 }}>
                  {/* 键盘可达（fix b4b6a0746dbe）：同 anchorActivate 口径 */}
                  <a
                    role="button"
                    tabIndex={0}
                    onKeyDown={anchorActivate(() => { onNavigate(hit.meta.name, s.anchor || undefined); setQuery(''); })}
                    onClick={(e) => { e.preventDefault(); onNavigate(hit.meta.name, s.anchor || undefined); setQuery(''); }}
                    style={{ color: 'var(--ant-color-link)', cursor: 'pointer', fontSize: 12 }}
                  >
                    {s.title}
                  </a>
                  <div style={{ fontSize: 12, color: 'var(--ant-color-text-description)', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {s.excerpt}
                  </div>
                </div>
              ))}
            </div>
          ))}
        </Card>
      )}
    </div>
  );
}

// ── 小节目录 TOC（expand-help-docs-coverage-ux 3.1）─────────────────

/** 文档小节目录：h2/h3 提取 + 点击平滑滚动 + 滚动高亮联动（文档级滚动监听）。 */
function DocToc({ content, onJump }: { content: string; onJump?: (anchor: string) => void }) {
  const intl = useIntl();
  const headings = useMemo(() => extractTocHeadings(content || ''), [content]);
  const [activeId, setActiveId] = useState('');
  useEffect(() => {
    // 滚动高亮：页面为文档级滚动（滚动条跨标题区域），监听 window scroll。
    // rAF 节流；判定口径为「最后一个顶部已越过标题带下缘（96px 阈值）的标题」。
    let raf = 0;
    const compute = () => {
      raf = 0;
      let current = '';
      for (const h of headings) {
        const el = document.getElementById(h.id);
        if (!el) continue;
        if (el.getBoundingClientRect().top <= 96) current = h.id;
        else break;
      }
      setActiveId(current);
    };
    const onScroll = () => {
      if (!raf) raf = requestAnimationFrame(compute);
    };
    window.addEventListener('scroll', onScroll, { passive: true });
    compute();
    return () => {
      window.removeEventListener('scroll', onScroll);
      if (raf) cancelAnimationFrame(raf);
    };
  }, [headings]);
  if (!headings.length) return null;
  const jump = (anchor: string) => {
    if (onJump) onJump(anchor);
    else scrollToAnchor(anchor);
  };
  // 条目 li 上下各 +2px 间距（revise-help-page-layout 2.2：右栏 TOC 密度微调，
  // 内联样式与组件既有风格一致）
  const list = (
    <ul style={{ listStyle: 'none', margin: 0, padding: 0, fontSize: 12, lineHeight: 1.8 }}>
      {headings.map((h: HelpHeading) => (
        <li key={h.id} style={{ paddingLeft: h.level === 3 ? 12 : 0, paddingTop: 2, paddingBottom: 2 }}>
          {/* 键盘可达（fix b4b6a0746dbe）：role/tabIndex/Enter+Space 激活
              同 anchorActivate 口径 */}
          <a
            role="button"
            tabIndex={0}
            onKeyDown={anchorActivate(() => jump(h.id))}
            onClick={(e) => { e.preventDefault(); jump(h.id); }}
            style={{
              cursor: 'pointer',
              display: 'block',
              color: h.id === activeId ? 'var(--ant-color-link)' : 'var(--ant-color-text)',
              fontWeight: h.id === activeId ? 600 : 400,
              borderLeft: `2px solid ${h.id === activeId ? 'var(--ant-color-link)' : 'transparent'}`,
              paddingLeft: 8,
            }}
            title={h.text}
          >
            {h.text}
          </a>
        </li>
      ))}
    </ul>
  );
  return (
    <div data-testid="help-doc-toc">
      <div style={{ fontWeight: 600, fontSize: 13, padding: '0 8px 8px', color: 'var(--ant-color-text-description)' }}>
        {intl.formatMessage({ id: 'help.index.pageToc' })}
      </div>
      {list}
    </div>
  );
}

// ── 上下篇导航（expand-help-docs-coverage-ux 3.3：按 HELP_DOC_ORDER 动线）──

function PrevNextNav({ docs, currentDoc, onDocChange }: {
  docs: HelpDocMeta[];
  currentDoc: string;
  onDocChange: (name: string) => void;
}) {
  const intl = useIntl();
  const idx = docs.findIndex((d) => d.name === currentDoc);
  if (idx < 0) return null;
  const prev = idx > 0 ? docs[idx - 1] : null;
  const next = idx < docs.length - 1 ? docs[idx + 1] : null;
  if (!prev && !next) return null;
  const item = (d: HelpDocMeta | null, dir: 'prev' | 'next') => {
    if (!d) return <div style={{ flex: 1 }} />;
    const isPrev = dir === 'prev';
    // 键盘可达（fix b4b6a0746dbe）：上下篇两个渲染点共用，role/tabIndex/Enter+Space 激活同 anchorActivate 口径
    return (
      <a
        role="button"
        tabIndex={0}
        onKeyDown={anchorActivate(() => onDocChange(d.name))}
        onClick={(e) => { e.preventDefault(); onDocChange(d.name); }}
        style={{
          flex: 1, cursor: 'pointer', minWidth: 0,
          display: 'flex', flexDirection: 'column', alignItems: isPrev ? 'flex-start' : 'flex-end',
          color: 'var(--ant-color-text)', textAlign: isPrev ? 'left' : 'right',
          padding: '8px 12px', borderRadius: 6, background: 'var(--ant-color-fill-quaternary)',
        }}
      >
        <span style={{ fontSize: 12, color: 'var(--ant-color-text-description)' }}>
          {isPrev ? (
            <><ArrowLeftOutlined /> {intl.formatMessage({ id: 'help.index.prevDoc' })}</>
          ) : (
            <>{intl.formatMessage({ id: 'help.index.nextDoc' })} <ArrowRightOutlined /></>
          )}
        </span>
        <span style={{ fontSize: 13, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', maxWidth: '100%' }}>{(/^en/i.test(intl.locale) && d.title_en) || d.title}</span>
      </a>
    );
  };
  return (
    <div style={{ display: 'flex', gap: 12, marginTop: 32, paddingTop: 16, borderTop: '1px solid var(--ant-color-border-secondary)' }}>
      {item(prev, 'prev')}
      {item(next, 'next')}
    </div>
  );
}

export default function HelpPage() {
  const intl = useIntl(); // hook 订阅 locale 变更（useIntl 全树订阅纪律）
  const isMobile = useIsMobile();
  const [docs, setDocs] = useState<HelpDocMeta[]>([]);
  const [currentDoc, setCurrentDoc] = useState<string>(getDocFromUrl());
  const [docData, setDocData] = useState<(HelpDocItem & { fallback?: boolean }) | null>(null);
  const [loading, setLoading] = useState(true);
  const [docLoading, setDocLoading] = useState(false);
  const [error, setError] = useState('');
  // fix 012586eccad9：文档清单加载失败独立成 docsError（文案区分「文档清单加载失败」
  // 与单篇「文档加载失败」，口径同 activities 页 fix 2ca9c5ff7be6 的失败来源区分）
  const [docsError, setDocsError] = useState('');
  // 清单加载重试序号：递增驱动加载 effect 重跑（保留 cancelled 守卫结构）
  const [docsRetrySeq, setDocsRetrySeq] = useState(0);
  // 单篇文档加载重试序号：递增驱动加载 effect 重跑（同名重选 setCurrentDoc 值不变、
  // 目录仅一篇文档时依赖不变化，须靠此序号触发当前文档重新加载）
  const [docRetrySeq, setDocRetrySeq] = useState(0);
  const [drawerOpen, setDrawerOpen] = useState(false);
  // 本页目录折叠会话态（revise-help-page-layout 1.2/D2）：默认收起、不持久化
  // （localStorage 不落键，刷新回默认收起；切换文档状态保留——按钮仍在，
  // 右栏列随当前文档小节重建）。仅 hasDocToc 时按钮与列渲染，无 h2/h3 文档
  // 两处均不出现
  const [tocOpen, setTocOpen] = useState(false);

  // 跨文档锚点跳转：待滚动锚点暂存，内容就绪后消费（见下方 effect）。
  // 声明前置（code-review item 50dbe62365b5）：文档加载 effect 的错误分支会
  // 写入此 ref，声明与使用顺序倒置易被误读为另一同名变量。
  const pendingAnchorRef = useRef<string | null>(null);

  // 加载文档清单。fix 012586eccad9：失败须显式提示（见 renderContent 的重试 Alert），
  // 不能静默 setDocs([]) 渲染误导性「暂无帮助文档」空态（口径同 activities 页
  // fix df39d8bbc138）；Empty 仅留给接口成功返回的空清单
  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setDocsError('');
    (async () => {
      try {
        const d = await getHelpDocs();
        if (!cancelled) setDocs(d.docs || []);
      } catch (err) {
        if (!cancelled) {
          setDocs([]);
          setDocsError(err instanceof Error ? err.message : intl.formatMessage({ id: 'help.index.docsListLoadFailed' }));
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => { cancelled = true; };
  }, [docsRetrySeq]);

  // URL hash 变更 → 同步文档选择
  useEffect(() => {
    const handler = () => {
      const name = getDocFromUrl();
      if (name !== currentDoc) setCurrentDoc(name);
    };
    window.addEventListener('hashchange', handler);
    return () => window.removeEventListener('hashchange', handler);
  }, [currentDoc]);

  // 加载单篇文档
  useEffect(() => {
    if (!currentDoc || !docs.length) return;
    let cancelled = false;
    (async () => {
      setDocLoading(true);
      setError('');
      try {
        const d = await getHelpDocLocalized(currentDoc, intl.locale);
        if (!cancelled) setDocData(d);
      } catch (err) {
        if (!cancelled) {
          setDocData(null);
          setError(err instanceof Error ? err.message : intl.formatMessage({ id: 'help.index.docLoadFailed' }));
          // 加载失败时丢弃暂存的跨文档锚点，避免残留锚点在后续无关文档上误触发滚动
          pendingAnchorRef.current = null;
        }
      } finally {
        if (!cancelled) setDocLoading(false);
      }
    })();
    return () => { cancelled = true; };
    // docRetrySeq：失败 Alert 重试按钮递增此序号强制重载当前文档；
    // intl.locale：界面语言切换时按新语言重取（bilingual-help-docs）
  }, [currentDoc, docs, docRetrySeq, intl.locale]);

  // 文档目录项点击
  const handleDocChange = useCallback((name: string) => {
    // 改选文档即作废在途跨文档锚点：暂存锚点只对发起跳转的那篇文档生效，否则
    // 前一篇的锚点会在新选文档就绪后被滚动 effect 拿去误定位（GitHub slug 常见
    // 同名小节）。本清除先于 onNavigate 的暂存写入执行，不影响正常跨文档锚点跳转
    pendingAnchorRef.current = null;
    setCurrentDoc(name);
    setDocInUrl(name);
    setDrawerOpen(false);
  }, []);

  // 页内相对链接导航回调（可携带锚点：doc.md#anchor）
  const onNavigate = useCallback((name: string, anchor?: string) => {
    handleDocChange(name);
    if (!anchor) return;
    if (name === currentDoc) {
      // 同文档：等一帧后再等本稿在途 mermaid 渲染全部结束才滚动（口径同跨文档
      // 滚动 effect），否则目标标题位于图中/图后时布局未定，滚动会停在偏上位置
      requestAnimationFrame(() => void waitForMermaidRenders().then(() => scrollToAnchor(anchor)));
    } else {
      // 跨文档：暂存锚点，等新文档加载渲染完成（滚动 effect 消费）
      pendingAnchorRef.current = anchor;
    }
  }, [handleDocChange, currentDoc]);

  // 文档内容就绪后执行待滚动锚点（跨文档锚点跳转）
  useEffect(() => {
    if (docLoading || !docData) return;
    // 归属校验（口径同 renderContent 的陈旧内容守卫）：快速连续跳转时，前一篇
    // 的响应可能在本篇响应之前落地，此刻 docData 仍归属上一篇、本稿渲染的是
    // Skeleton——若照旧消费暂存锚点，会在错误文档语境下滚动（scrollToAnchor
    // 静默找不到目标）并把锚点置空，待正确文档就绪后已无锚点可消费，跳转失效。
    // 归属不匹配时保留锚点，等正确文档就绪（docData 更新为本稿）后再消费
    if (baseDocName(docData.name) !== currentDoc) return;
    const anchor = pendingAnchorRef.current;
    if (!anchor) return;
    pendingAnchorRef.current = null;
    let cancelled = false;
    // mermaid 块异步渲染注入 SVG 会撑开页面：先等一帧，再等本稿在途 mermaid
    // 渲染全部结束后才滚动；否则锚点位于图中/图后时目标标题位置未定，
    // 滚动会停在偏上位置
    requestAnimationFrame(() => {
      void waitForMermaidRenders().then(() => {
        if (!cancelled) scrollToAnchor(anchor);
      });
    });
    return () => { cancelled = true; };
  }, [docData, docLoading, currentDoc]);

  // 依赖 docData：文档内容轮次变化时重建 components（随 content 重建 heading id
  // 预分配表）；content 与 components 同源自 docData，renderContent 的陈旧内容
  // 守卫保证二者归属一致（docData.name === currentDoc 才渲染 Markdown）
  const helpComponents = useMemo(
    () => buildHelpComponents(onNavigate, docs, currentDoc, docData?.name || currentDoc, docData?.content || '', intl.locale, intl.formatMessage),
    [onNavigate, docs, docData, currentDoc, intl.locale, intl.formatMessage],
  );

  const renderContent = () => {
    if (loading) return <Skeleton active paragraph={{ rows: 6 }} />;
    // fix 012586eccad9：清单加载失败显式报错并提供重试（重试序号驱动加载 effect 重跑）
    if (docsError) {
      return (
        <Alert
          type="error"
          message={intl.formatMessage({ id: 'help.index.docsListLoadFailed' })}
          description={docsError}
          action={(
            <Button size="small" onClick={() => setDocsRetrySeq((n) => n + 1)}>
              {intl.formatMessage({ id: 'common.retry' })}
            </Button>
          )}
        />
      );
    }
    if (!docs.length) return <Empty description={intl.formatMessage({ id: 'help.index.empty' })} />;
    if (docLoading) return <Skeleton active paragraph={{ rows: 8 }} />;
    // fix 6ef007e36f2e：单篇失败与清单失败口径对齐，提供重试入口（重试序号驱动
    // 加载 effect 重跑），避免只能切走再切回或整页刷新才能重试
    if (error) {
      return (
        <Alert
          type="error"
          message={intl.formatMessage({ id: 'help.index.docLoadFailed' })}
          description={error}
          action={(
            <Button size="small" onClick={() => setDocRetrySeq((n) => n + 1)}>
              {intl.formatMessage({ id: 'common.retry' })}
            </Button>
          )}
        />
      );
    }
    // docs 就绪但单篇文档尚未开始/完成加载（docData 为空，清单 effect 的 loading=false
    // 与单篇加载 effect 的 docLoading=true 之间隔一帧），或刚切换文档、加载 effect
    // 尚未生效（docData 仍归属上一篇）：一律按加载中渲染，避免闪现
    // 「文档内容为空」空态或上一篇的陈旧内容（docData.name 由后端原样回显请求名）
    if (!docData || baseDocName(docData.name) !== currentDoc) return <Skeleton active paragraph={{ rows: 8 }} />;
    // fix 6c038d5dcf22：接口 200 但 content 为空串时显式渲染空态（口径同空清单
    // 的 Empty），避免正文区域完全空白、无从区分「文档确实为空」与「渲染异常」
    if (!docData.content) return <Empty description={intl.formatMessage({ id: 'help.index.contentEmpty' })} />;
    return (
      <>
        {docData.fallback && /^en/i.test(intl.locale) ? (
          <Alert
            type="info"
            showIcon
            style={{ marginBottom: 16 }}
            message={intl.formatMessage({ id: 'help.index.translationMissing' })}
          />
        ) : null}
        <Markdown remarkPlugins={HELP_REMARK_PLUGINS} components={helpComponents}>
          {docData.content}
        </Markdown>
      </>
    );
  };

  // 移动端布局：正文 + 顶部目录切换 Drawer
  if (isMobile) {
    // 本页正文就绪（docData 归属当前文档且无加载/错误态）才渲染 TOC 与页脚组件
    const contentReady = !!docData && baseDocName(docData.name) === currentDoc && !docLoading && !error;
    const tocNode = contentReady && docData!.content ? (
      <Collapse
        ghost
        size="small"
        style={{ marginBottom: 12 }}
        items={[{
          key: 'toc',
          label: intl.formatMessage({ id: 'help.index.pageToc' }),
          children: <DocToc content={docData!.content} />,
        }]}
      />
    ) : null;
    const footerNode = contentReady && docs.length ? (
      <PrevNextNav docs={docs} currentDoc={currentDoc} onDocChange={handleDocChange} />
    ) : null;
    return (
      <>
        {/* 统一标题栏声明（unified-page-title-bar 2.1）：移动端顶栏纯品牌，
            控件自动落内容区首行行壳位。「文档目录」按钮迁标题栏 filters 槽位
            （2026-11-07 用户指令「放在标题栏中，靠右对齐」）：standalone 落
            顶栏右上角（FiltersSlot 天然右对齐）、embed 行壳位落行右端
            （FiltersNode marginLeft:auto）；内容区不再渲染按钮行，正文卡片
            上移首行。本分支仅移动端渲染，桌面 filters 槽位零改动。 */}
        <PageTitleBar
          title={intl.formatMessage({ id: 'menu.help' })}
          filters={
            <Button size="small" icon={<MenuOutlined />} onClick={() => setDrawerOpen(true)}>
              {intl.formatMessage({ id: 'help.index.docToc' })}
            </Button>
          }
        />
        <PageContainer title={false} breadcrumbRender={false} pageHeaderRender={false}>
        <Drawer
          title={intl.formatMessage({ id: 'help.index.docToc' })}
          placement="left"
          width={260}
          open={drawerOpen}
          onClose={() => setDrawerOpen(false)}
          styles={{ body: { padding: 0 } }}
        >
          <HelpMenu docs={docs} currentDoc={currentDoc} onDocChange={handleDocChange} />
        </Drawer>
        {/* 站内搜索（expand-help-docs-coverage-ux 3.2，D9：搜索框置于帮助页头部） */}
        <div style={{ marginBottom: 8 }}>
          <HelpSearch docs={docs} docsError={docsError} onNavigate={onNavigate} />
        </div>
        <Card style={{ fontSize: 14, lineHeight: 1.65 }} styles={{ body: { padding: '12px 16px' } }}>
          {tocNode}
          {renderContent()}
          {footerNode}
        </Card>
        </PageContainer>
      </>
    );
  }

  // 桌面端布局：目录与正文同处一张圆角白底卡片；卡体随内容自然增高，页面纵向
  // 滚动统一走文档级——滚动条跨标题区域（2026-11-05 用户指令「全站滚动条范围
  // 统一」，同概览/项目/运维记录口径），原 2026-11-04 整卡定高 + 正文 div 自滚
  // 形态整体退役。锚点 scrollIntoView 滚动最近滚动祖先（现为文档），页内锚点
  // 跳转不受影响。目录列外壳撑满列高（右缘分隔线全长），目录本体 sticky 钉在
  // 标题带下缘不随页面滚走（2026-11-05 用户指令「菜单/目录不能滚走」）；
  // 长目录超出视口时目录自滚兜底（overflowY auto 仅此 fallback 生效，正文无内滚）。
  // expand-help-docs-coverage-ux 3.1/3.3：正文列右侧加小节 TOC 列（sticky，
  // revise-help-page-layout 1.3 起默认收起、标题栏按钮切换展开），正文底部
  // 按动线渲染上下篇导航。文档反馈条已移除（revise-help-page-layout 2.3）：
  // 阅读区页脚仅保留上下篇导航；后端 POST /api/help/feedback 端点与
  // .fenix/help_feedback.jsonl 落盘链路保留不动（D4，仅失去页面入口）。
  // 归属判定与移动端/renderContent 同口径：英文覆盖层文档接口回显 name 带 en/
  // 前缀，须经 baseDocName 归一后再比对（否则英文界面下 contentReady 恒 false，
  // 页内目录开关与上下篇导航不渲染）
  const contentReady = !!docData && baseDocName(docData.name) === currentDoc && !docLoading && !error;
  const hasDocToc = contentReady && !!docData!.content && extractTocHeadings(docData!.content).length > 0;
  const footerNode = contentReady && docs.length ? (
    <PrevNextNav docs={docs} currentDoc={currentDoc} onDocChange={handleDocChange} />
  ) : null;
  return (
    <>
      {/* 统一标题栏声明（unified-page-title-bar 2.1）：standalone 顶栏承载，
          embed 自动落内容区首行行壳位。站内搜索框与「本页目录」折叠按钮经
          filters 槽位落位（revise-help-page-layout 1.1/1.2，正文头部独立行退役；
          位于常驻主题切换图标左侧——standalone 顶栏 FiltersSlot 内 filters 先于
          ThemeToggleButton，embed 行壳位本就无主题钮）。tooltip/aria 复用既有
          词条 help.index.pageToc（零新增键，D5），图标钮壳与主题钮同源
          （DshIconButton，原生 title 即 tooltip + aria-label 同源） */}
      <PageTitleBar
        title={intl.formatMessage({ id: 'menu.help' })}
        filters={
          <>
            <HelpSearch docs={docs} docsError={docsError} onNavigate={onNavigate} titlebar />
            {hasDocToc ? (
              <DshIconButton
                testId="help-toc-toggle"
                title={intl.formatMessage({ id: 'help.index.pageToc' })}
                onClick={() => setTocOpen((v) => !v)}
              >
                <UnorderedListOutlined />
              </DshIconButton>
            ) : null}
          </>
        }
      />
      <PageContainer title={false} breadcrumbRender={false} pageHeaderRender={false}>
      <Card styles={{ body: { padding: 0 } }}>
        <div style={{ display: 'flex' }}>
          {/* 左侧目录列 */}
          <div
            style={{
              width: 240,
              flexShrink: 0,
              borderRight: '1px solid var(--ant-color-border-secondary)',
            }}
          >
            <div
              style={{
                position: 'sticky',
                // 2026-12-16 用户裁决「目录四周零间距」：容器 margin/padding 全 0，sticky 紧贴标题栏下缘、
                // 高度撑满到视口底，滚动条顶端贴容器顶、底端贴视口底；菜单内部左右缩进同为 8px（help.css）
                top: HELP_TOC_STICKY_TOP,
                maxHeight: `calc(100vh - ${HELP_TOC_STICKY_TOP}px)`,
                overflowY: 'auto',
              }}
            >
              {/* 「文档目录」标题块已移除（revise-help-page-layout 1.4）：左目录
                  直起分组列表；help.index.docToc 词条仍由移动端按钮/抽屉标题
                  消费，无孤儿词条 */}
              <HelpMenu docs={docs} currentDoc={currentDoc} onDocChange={handleDocChange} />
            </div>
          </div>
          {/* 右侧正文：padding-top 归 0（2026-11-04 用户指令，24 → 0；底部 24 呼吸保留） */}
          <div style={{ flex: 1, minWidth: 0, padding: '0 32px 24px', fontSize: 14, lineHeight: 1.65 }}>
            {renderContent()}
            {footerNode}
          </div>
          {/* 小节 TOC 列（expand-help-docs-coverage-ux 3.1）：默认收起不渲染
              （revise-help-page-layout 1.3——tocOpen 会话态按钮切换），展开形态
              为既有右栏列，正文区宽度随之变化；sticky 钉位同左侧目录列对称 */}
          {tocOpen && hasDocToc ? (
            <div style={{ width: 200, flexShrink: 0, borderLeft: '1px solid var(--ant-color-border-secondary)' }}>
              <div
                style={{
                  position: 'sticky',
                  top: HELP_TOC_STICKY_TOP,
                  maxHeight: `calc(100vh - ${HELP_TOC_STICKY_TOP}px - 16px)`,
                  padding: '16px 8px',
                  overflowY: 'auto',
                }}
              >
                <DocToc content={docData!.content} />
              </div>
            </div>
          ) : null}
        </div>
      </Card>
      </PageContainer>
    </>
  );
}