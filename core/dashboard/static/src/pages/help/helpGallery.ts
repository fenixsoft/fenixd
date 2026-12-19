/**
 * 帮助文档连续截图图库判定（2026-12-19 用户指令，参照 dev.icyfenix.cn 首页
 * FIG. 7/8/9 缩略卡控件）。
 *
 * 零依赖纯函数模块（node:test 可直载 .ts）：文档内两张及以上**独立成行**的截图
 * （相邻图片行之间只隔空行，或直接相邻）归并为一个图库，由帮助页 `p` 组件渲染为
 * 一行 2–4 张并排缩略卡，替代连续垂直平铺。
 *
 * 归并口径（与网站 build_site.py 的行扫描同构，两端必须一致）：
 * - 「独立成行」= 整行恰为一张 Markdown 图片，且下一行为空行 / 文件尾 / 另一独立
 *   图片行——保证该图片所在段落只含图片（react-markdown 以段落为单位渲染，段落里
 *   混有正文时不能整段替换成图库）；
 * - 围栏代码块内的图片行不计（复用 helpUtils 的行扫描器）；
 * - 相邻图片行之间允许任意多个空行；遇到其它内容（文字 / 标题 / 表格等）即截断；
 * - 语义 SVG 门面图（diagrams/*.svg，resolveDiagramSrc 单源判定）不参与归并并截断
 *   归并段：门面图以 80% 宽度内联可读为首要职责，缩略化会使其文字不可读。
 */

// 带 .ts 扩展名的相对导入：tsconfig allowImportingTsExtensions + moduleResolution bundler，
// 使 node:test 可直载本模块（同 mermaidInit.ts 的 theme.ts 导入口径）
import { createHelpLineScanner } from './helpUtils.ts';
import { resolveDiagramSrc } from './helpDiagram.ts';

export interface GalleryItem {
  /** 图片所在源行（1 基），图注编号按此行查表。 */
  line: number;
  src: string;
  alt: string;
}

export interface ImageGallery {
  startLine: number;
  endLine: number;
  items: GalleryItem[];
}

export interface HelpGalleries {
  galleries: ImageGallery[];
  /** 图库首行 → 图库（`p` 组件按段落起始行查表，命中即渲染整座图库）。 */
  byStartLine: Map<number, ImageGallery>;
  /** 归属任一图库的图片行（含首行）：非首行的图片段落渲染为 null（已并入图库）。 */
  memberLines: Set<number>;
}

/** 整行恰为一张 Markdown 图片（行首不缩进；列表项 / 引用块内的图片不命中）。 */
const IMAGE_LINE_RE = /^!\[([^\]]*)\]\(([^)\s]+)\)\s*$/;

/**
 * 扫描文档正文，找出全部连续截图图库。
 * docDir 为实际取到的文档所在目录（英文稿可能带 en/ 前缀），门面图判定以此为基。
 */
export function findImageGalleries(content: string, docDir: string): HelpGalleries {
  const lines = content.split('\n');
  const n = lines.length;
  const scanLine = createHelpLineScanner();
  // 围栏开合行与围栏内的行都不是散文行
  const inCode = lines.map((ln) => {
    const s = scanLine(ln);
    return s.inFence || s.isFence;
  });
  // 独立图片行：自底向上递推——本行是图片行，且下一行为空行 / 文件尾 / 另一独立图片行
  const standalone: boolean[] = new Array(n).fill(false);
  for (let i = n - 1; i >= 0; i -= 1) {
    if (inCode[i] || !IMAGE_LINE_RE.test(lines[i])) continue;
    const next = i + 1;
    standalone[i] = next >= n || lines[next].trim() === '' || standalone[next];
  }

  const galleries: ImageGallery[] = [];
  const byStartLine = new Map<number, ImageGallery>();
  const memberLines = new Set<number>();
  let run: GalleryItem[] = [];
  let runStart = -1;
  const flush = () => {
    if (run.length >= 2) {
      const g: ImageGallery = { startLine: runStart + 1, endLine: run[run.length - 1].line, items: run };
      galleries.push(g);
      byStartLine.set(g.startLine, g);
      for (const it of run) memberLines.add(it.line);
    }
    run = [];
    runStart = -1;
  };
  for (let i = 0; i < n; i += 1) {
    if (standalone[i]) {
      const m = IMAGE_LINE_RE.exec(lines[i])!;
      if (resolveDiagramSrc(m[2], docDir).inline) {
        // 门面图截断归并段：其前的图片成库，自身维持独立内联展示
        flush();
        continue;
      }
      if (!run.length) runStart = i;
      run.push({ line: i + 1, src: m[2], alt: m[1] });
      continue;
    }
    if (lines[i].trim() === '' && run.length) continue; // 图片行之间的空行不打断归并
    flush();
  }
  flush();
  return { galleries, byStartLine, memberLines };
}

/**
 * 图库列数：一行 2–4 张。≤4 张每张一列；>4 张按「每行 ≤4」均衡分行
 * （5 张 3+2、6 张 3+3、7 张 4+3、9 张 3+3+3），避免末行只剩一张孤图。
 * colsNarrow 为 ≤768px 视口的列数（收为 2 列）。
 */
export function galleryColumns(count: number): { cols: number; colsNarrow: number } {
  const c = Math.max(1, Math.floor(count) || 1);
  const cols = c <= 4 ? c : Math.ceil(c / Math.ceil(c / 4));
  return { cols, colsNarrow: Math.min(cols, 2) };
}
