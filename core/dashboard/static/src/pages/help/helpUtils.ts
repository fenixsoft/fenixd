/**
 * helpUtils.ts — 帮助中心的标题解析与文本处理单一模块（expand-help-docs-coverage-ux 3.1/3.2）
 *
 * D6 单源约定：heading slug 算法与本目录 index.tsx 渲染管线（githubSlug /
 * allocHeadingId）以及 Python 侧 lint（scripts/docs_lint.py 的 slug 函数）三方
 * 一致——小写化、去除非字母/数字/空格/连字符/下划线字符（Unicode 感知，CJK
 * 保留）、空白转连字符、空结果回退 "section"、重复标题按出现序追加 -1/-2…。
 * 两端一致性由「lint 对全部既有锚点零违规」基线回归兜底。
 */

// ── slug（GitHub 风格，与 index.tsx 渲染管线同一算法）─────────────────

/** GitHub 风格 slug：小写、去标点（保留 Unicode 字母/数字/空格/连字符/下划线）、空格转连字符。 */
export function githubSlug(text: string): string {
  const slug = text
    .trim()
    .toLowerCase()
    .replace(/[^\p{L}\p{N}\s_-]/gu, '')
    .replace(/\s+/g, '-');
  // 纯标点/emoji 标题剔除后为空串：回退 GitHub 同款 "section"，避免产出 id="" 的
  // 无效 HTML 且锚点永远找不到目标；多个此类标题由 allocHeadingId 去重为 section-1…
  return slug || 'section';
}

/** 重复标题 slug 去重计数（GitHub 规则：同名依次追加 -1、-2…）。 */
export function allocHeadingId(counts: Map<string, number>, base: string): string {
  const n = counts.get(base) ?? 0;
  counts.set(base, n + 1);
  return n === 0 ? base : `${base}-${n}`;
}

// ── markdown 标题提取（TOC 与搜索小节定位共用）───────────────────────

export interface HelpHeading {
  /** 标题层级（2 = `##`，3 = `###`；其余层级参与 slug 去重计数但不进 TOC） */
  level: number;
  /** 剥离行内格式后的标题纯文本（与渲染树 nodeText 同口径） */
  text: string;
  /** 渲染管线将注入的 heading id（全层级去重序列分配，与 DOM 严格一致） */
  id: string;
}

/**
 * 从 markdown 源文本剥离行内格式为纯文本：图片整段剔除（渲染侧 img 组件产出
 * 无 children 的 <img>，nodeText 取空串——锚文本若保留，含图片标题两侧 slug
 * 失配、TOC/搜索锚点与 DOM id 错位，code-review item 3a7a34a88b16）、链接取
 * 锚文本、强调与行内代码剥标记保留内容。口径对齐 react-markdown 渲染树
 * nodeText（heading slug 输入）；图片口径与 docs_lint 侧 _inline_plain（仍取
 * 锚文本）仅对无图片标题等价，含图片标题以渲染 DOM 为准。
 */
export function inlinePlainText(md: string): string {
  return md
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, '')
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/\*\*([^*]+)\*\*/g, '$1')
    .replace(/\*([^*]+)\*/g, '$1')
    .replace(/`([^`]+)`/g, '$1');
}

/**
 * 提取 markdown 全部 ATX 标题（#–######）并按渲染管线同款规则分配去重 id。
 *
 * 与渲染一致性要点：
 * - 围栏代码块（```/~~~）内的 `#` 行不参与（渲染管线同样把代码块排除在标题外）；
 * - slug 去重计数覆盖**全部层级**标题（渲染时 h1–h6 共享同一 counts Map，
 *   只提取 h2/h3 也会错位——同名 h2 与 h4 相邻时渲染 id 带 -1 后缀）；
 * - 缩进 4 空格以上的 `#` 行是代码块内容，不参与。
 */
export function extractHeadings(content: string): HelpHeading[] {
  const counts = new Map<string, number>();
  const out: HelpHeading[] = [];
  let inFence = false;
  let fenceMarker = '';
  for (const rawLine of content.split('\n')) {
    const expanded = rawLine.replace(/\t/g, '    ');
    const bare = expanded.replace(/^ +/, '');
    const indent = expanded.length - bare.length;
    if (indent <= 3 && (bare.startsWith('```') || bare.startsWith('~~~'))) {
      const marker = bare.slice(0, 3);
      if (!inFence) {
        inFence = true;
        fenceMarker = marker;
      } else if (marker === fenceMarker) {
        inFence = false;
        fenceMarker = '';
      }
      continue;
    }
    if (inFence || indent >= 4) continue;
    const m = bare.match(/^(#{1,6})\s+(.+?)\s*#*\s*$/);
    if (!m) continue;
    const level = m[1].length;
    const text = inlinePlainText(m[2]);
    if (!text) continue;
    const id = allocHeadingId(counts, githubSlug(text));
    out.push({ level, text, id });
  }
  return out;
}

/** TOC 可见小节：仅 h2/h3（3.1 覆盖要求）。 */
export function extractTocHeadings(content: string): HelpHeading[] {
  return extractHeadings(content).filter((h) => h.level === 2 || h.level === 3);
}

// ── 搜索切词（中文 bigram + 英文 \w+，design D2）──────────────────────

const CJK_RE = /[一-鿿㐀-䶿]/;

/**
 * 按索引口径切词：连续 CJK 字符段产出全部相邻二元组（bigram），其余字符段按
 * \w+ 词边界切分并小写化。查询侧与索引侧必须走同一函数（单调一致）。
 */
export function tokenize(text: string): string[] {
  const tokens: string[] = [];
  // 先按「CJK 连续段 / 非 CJK 段」切块，块内分别出词
  const chunks = text.match(/[一-鿿㐀-䶿]+|[^一-鿿㐀-䶿]+/g) || [];
  for (const chunk of chunks) {
    if (CJK_RE.test(chunk[0])) {
      // 中文 bigram：单字块（孤立 CJK 字符）保留为 unigram，保证单字可命中
      if (chunk.length === 1) {
        tokens.push(chunk);
        continue;
      }
      for (let i = 0; i < chunk.length - 1; i++) tokens.push(chunk.slice(i, i + 2));
    } else {
      const words = chunk.match(/\w+/g) || [];
      for (const w of words) tokens.push(w.toLowerCase());
    }
  }
  return tokens;
}

/** 结果摘录：在文本中定位首个查询 token 的命中位置，取 ±40 字符窗口。 */
export function excerptAround(text: string, tokens: string[], radius = 40): string {
  const plain = text.replace(/\s+/g, ' ').trim();
  if (!plain) return '';
  let hit = -1;
  for (const t of tokens) {
    const idx = plain.toLowerCase().indexOf(t.toLowerCase());
    if (idx >= 0 && (hit < 0 || idx < hit)) hit = idx;
  }
  if (hit < 0) return plain.slice(0, radius * 2) + (plain.length > radius * 2 ? '…' : '');
  const start = Math.max(0, hit - radius);
  const end = Math.min(plain.length, hit + radius);
  return `${start > 0 ? '…' : ''}${plain.slice(start, end)}${end < plain.length ? '…' : ''}`;
}
