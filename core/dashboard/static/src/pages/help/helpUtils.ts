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
 * 从 markdown 源文本剥离行内格式为纯文本：行内代码 span 先占位保护
 * （code-review item fc23ee6043ce：CommonMark 中代码 span 内的 `*`/`_` 均
 * 为字面量，渲染 DOM 的 nodeText 保留原文——强调剥离若先于代码 span 处理，
 * 「## `_foo_`」提取 slug 会算成 foo 而 DOM id 为 _foo_，锚点错位；占位符
 * 为 NUL 包裹的十进制序号，散文/标题不出现控制字符，不被后续图片/链接/强调
 * 正则改写，末尾按序还原）、图片整段剔除（渲染侧 img 组件产出无 children 的
 * <img>，nodeText 取空串——锚文本若保留，含图片标题两侧 slug 失配、TOC/搜索
 * 锚点与 DOM id 错位，code-review item 3a7a34a88b16）、链接取锚文本、强调
 * （`*` 系与 `_` 系）剥标记保留内容。口径对齐 react-markdown 渲染树 nodeText
 * （heading slug 输入）；图片口径与 docs_lint 侧 _inline_plain（仍取锚文本）
 * 仅对无图片标题等价，含图片标题以渲染 DOM 为准。lint 侧尚未同步代码 span
 * 先保护口径（既有文档未命中该形态，零违规基线不受影响）。
 */
export function inlinePlainText(md: string): string {
  // 行内代码 span 先占位（fc23ee6043ce，见上方函数说明）：span 内 `*`/`_`
  // 为字面量，后续强调剥离不得触达 span 内部内容
  const codeSpans: string[] = [];
  const guarded = md.replace(/`([^`]+)`/g, (_m, code: string) => {
    codeSpans.push(code);
    return `\u0000${codeSpans.length - 1}\u0000`;
  });
  return guarded
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, '')
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/\*\*([^*]+)\*\*/g, '$1')
    .replace(/\*([^*]+)\*/g, '$1')
    // 下划线强调剥离（code-review item 3669a02127f2 / 100b0d421c8a）：渲染侧
    // `_x_`/`__x__` 同样产出 <em>/<strong>（标记剥除），此前只处理 * 系会让
    // 「## _foo_」提取出 id=_foo_ 而 DOM 实际 id=foo。开/合侧边界用 Unicode
    // 感知的 (?<![\p{L}\p{N}])…(?![\p{L}\p{N}]) 而非 ASCII \w——CommonMark
    // 词内 _ 不构成强调（开/合侧紧邻字母/数字即失格，含 CJK 紧邻：装_x_指
    // 渲染保持字面；JS \w 不含 CJK 会误剥造成反向失配），紧邻标点/空白/行首尾
    // 仍剥；__ 强形式先于 _ 剥。
    // 内容原子允许词内 _ 串（100b0d421c8a）：两侧紧邻字母/数字的 _ run 在
    // CommonMark 下既不能开也不能合（渲染侧 __a_b__ → <strong>a_b</strong>、
    // _a_b_ → <em>a_b</em>），旧正则内容禁 _ 会剥不出标记，slug 保留包裹符
    // （__a_b__）与 DOM id（a_b）失配。弱形式开侧另加 (?<!_) 保证开标记是
    // 完整 run——__a__x 渲染保持字面（中段 __ 两侧紧邻字母/数字为惰性），
    // 若允许 _ 的 run 中位开弱形式会把 __ 对当 _ 对误剥成 a_x；强形式不加
    // 此限：___x___ 渲染 <strong><em>x</em></strong>，靠 run 中段对齐
    // （__…__ 吃掉内侧 4 个，余两侧 _ 交弱形式）仍正确剥离。
    .replace(/(?<![\p{L}\p{N}])__((?:[^_]|(?<=[\p{L}\p{N}])_+(?=[\p{L}\p{N}]))+)__(?![\p{L}\p{N}])/gu, '$1')
    .replace(/(?<!_)(?<![\p{L}\p{N}])_((?:[^_]|(?<=[\p{L}\p{N}])_+(?=[\p{L}\p{N}]))+)_(?![\p{L}\p{N}])/gu, '$1')
    .replace(/\u0000(\d+)\u0000/g, (_m, i: string) => codeSpans[Number(i)] ?? '');
}

// ── 行级围栏/标题扫描（extractHeadings 与 index.tsx sliceSections 单一共用）──

/** 单行扫描结果：围栏开合状态与 ATX 标题匹配（围栏行/围栏内行 heading 恒为 null）。 */
export interface HelpLineScan {
  /** 本行是围栏开/合行（开合行不作标题分界） */
  isFence: boolean;
  /** 消费本行后是否处于围栏内（围栏内代码行 heading 恒为 null） */
  inFence: boolean;
  /** 非围栏行且缩进≤3 时的 ATX 标题匹配；text 已过 inlinePlainText（可能为空串） */
  heading: { level: number; text: string } | null;
}

/**
 * 行级围栏/标题扫描器工厂：TOC/锚点提取（extractHeadings）与搜索小节切片
 * （index.tsx sliceSections）共用的单一扫描函数（code-review item 0439bb2be1ce
 * 收敛两处复制粘贴的双份维护）。围栏判定为 CommonMark 口径（96bd0bbdcafe）：
 * 开启行为缩进≤3、同一字符连续 ≥3 个；闭合行须同一字符、长度≥开启长度且其后
 * 只有空白——此前「取前 3 字符等值判定」会把 4+ 反引号围栏内的 ``` 行提前闭合、
 * 把「```bash」带 info string 行误判为闭合，围栏内 `#` 行被误提为标题、锚点与
 * DOM 错位。注意：Python lint 侧 docs_lint._iter_prose_lines 仍为旧口径（既有
 * docs 无病态围栏、基线零违规不受影响），不得把旧判定同步回本函数。
 */
export function createHelpLineScanner(): (rawLine: string) => HelpLineScan {
  let inFence = false;
  let fenceChar = '';
  let fenceLen = 0;
  return (rawLine) => {
    const expanded = rawLine.replace(/\t/g, '    ');
    const bare = expanded.replace(/^ +/, '');
    const indent = expanded.length - bare.length;
    const fenceMatch = indent <= 3 ? bare.match(/^(`{3,}|~{3,})(.*)$/) : null;
    if (fenceMatch) {
      const ch = fenceMatch[1][0];
      const len = fenceMatch[1].length;
      if (!inFence) {
        inFence = true;
        fenceChar = ch;
        fenceLen = len;
        return { isFence: true, inFence: true, heading: null };
      }
      if (ch === fenceChar && len >= fenceLen && !fenceMatch[2].trim()) {
        inFence = false;
        fenceChar = '';
        fenceLen = 0;
        return { isFence: true, inFence: false, heading: null };
      }
      // 围栏内伪围栏行（字符不同/长度不足/带 info string）：代码内容，仍在围栏内
      return { isFence: false, inFence: true, heading: null };
    }
    if (inFence) {
      return { isFence: false, inFence: true, heading: null };
    }
    if (indent >= 4) {
      // 缩进 ≥4 的代码块行（不在围栏内）：同样不是散文/标题行，inFence 保持 false
      return { isFence: false, inFence: false, heading: null };
    }
    const m = bare.match(/^(#{1,6})\s+(.+?)\s*#*\s*$/);
    return {
      isFence: false,
      inFence: false,
      heading: m ? { level: m[1].length, text: inlinePlainText(m[2]) } : null,
    };
  };
}

/** 单条已分配 id 的标题（allocHeadings 条目；含空文本标题的占位条目）。 */
interface AllocatedHeading {
  level: number;
  text: string;
  id: string;
  /** 标题行 1 基行号（与 hast node.position.start.line 同基准，渲染侧查表键） */
  line: number;
}

/**
 * heading id 分配单一纯函数源：逐行扫描（createHelpLineScanner 围栏/缩进口径）
 * 按文档序对全部层级标题分配去重 id（allocHeadingId，同名依次追加 -1/-2…），
 * 空文本标题同样占一个去重槽位（与渲染管线序列一致）。无共享可变状态、每次
 * 调用内部自建 counts——重复调用幂等，StrictMode/并发渲染双跑不产生漂移。
 *
 * 消费方：
 * - extractHeadings（→ extractTocHeadings / sliceSections）：TOC/搜索锚点 id；
 * - allocHeadingIdByLine（→ index.tsx 渲染管线）：渲染组件按标题源行号查表取
 *   id、渲染期零分配副作用——此前渲染侧在 useState 惰性初始化器里写共享
 *   slugCounts 计数表，dev StrictMode 对初始化器双调用使重复标题计数翻倍，
 *   DOM id 序列与提取侧错位、TOC/页内锚点失靶（code-review item 4eecebfb3d14）；
 *   查表后任何挂载次数/渲染轮次下两侧序列恒一致。
 */
function allocHeadings(content: string): AllocatedHeading[] {
  const counts = new Map<string, number>();
  const out: AllocatedHeading[] = [];
  const scanLine = createHelpLineScanner();
  const lines = content.split('\n');
  for (let i = 0; i < lines.length; i++) {
    const { inFence, heading } = scanLine(lines[i]);
    if (inFence || !heading) continue;
    const id = allocHeadingId(counts, githubSlug(heading.text));
    out.push({ level: heading.level, text: heading.text, id, line: i + 1 });
  }
  return out;
}

/** 渲染管线查表：1 基行号 → 已分配 heading id（与 extractTocHeadings 同一分配源）。 */
export function allocHeadingIdByLine(content: string): Map<number, string> {
  const byLine = new Map<number, string>();
  for (const h of allocHeadings(content)) byLine.set(h.line, h.id);
  return byLine;
}

/**
 * 提取 markdown 全部 ATX 标题（#–######）并按渲染管线同款规则分配去重 id。
 *
 * 与渲染一致性要点：
 * - 围栏代码块（```/~~~）内的 `#` 行不参与（渲染管线同样把代码块排除在标题外；
 *   围栏开合判定经 createHelpLineScanner 单一函数，CommonMark 口径）；
 * - slug 去重计数覆盖**全部层级**标题（h1–h6 共享同一去重序列，渲染侧查表
 *   消费同一分配源；只提取 h2/h3 也会错位——同名 h2 与 h4 相邻时渲染 id 带
 *   -1 后缀）；
 * - 缩进 4 空格以上的 `#` 行是代码块内容，不参与；
 * - 空文本标题（纯符号/纯图片剥离后为空串）不进返回列表，但仍计入去重序列
 *   （d7c2fab31f52）——渲染管线对空文本标题同样分配 id（nodeText 为空串 →
 *   githubSlug 回退 section），漏计会让其后 base=section 标题的提取 id 少一个
 *   -1 后缀，TOC/搜索锚点与 DOM 错位；不收录则维持 TOC 不列空标题及
 *   index.tsx sliceSections「空标题不作分界」的收录序对应。
 */
export function extractHeadings(content: string): HelpHeading[] {
  // 分配单源 allocHeadings：空文本标题已占去重槽位，此处仅按收录口径过滤
  // （输出与此前本地扫描逐字节一致：同一 scanner、同一分配序）
  return allocHeadings(content)
    .filter((h) => !!h.text)
    .map(({ level, text, id }) => ({ level, text, id }));
}

/** TOC 可见小节：仅 h2/h3（3.1 覆盖要求）。 */
export function extractTocHeadings(content: string): HelpHeading[] {
  return extractHeadings(content).filter((h) => h.level === 2 || h.level === 3);
}

// ── 搜索切词（中文 bigram + 英文 \w+，design D2）──────────────────────

// Han 覆盖口径：\p{Script=Han} 含 U+4E00–9FFF、U+3400–4DBF，并额外覆盖扩展
// B–F 区生僻字（U+20000+，JS 中为代理对）及兼容表意区，窄区间枚举会漏掉生僻字
// 导致含此类字的文档/查询无法命中（索引与查询两侧共用本函数，改齐即保一致）。
const CJK_RE = /\p{Script=Han}/u;

/**
 * 按索引口径切词：连续 CJK 字符段产出全部相邻二元组（bigram），其余字符段按
 * \w+ 词边界切分并小写化。查询侧与索引侧必须走同一函数（单调一致）。
 *
 * CJK 段按 Unicode 码点（而非 UTF-16 码元）判 unigram 与组 bigram：扩展 B 区
 * 以上字符占两个码元，码元口径会把代理对拆碎产出无效 token。
 */
export function tokenize(text: string): string[] {
  const tokens: string[] = [];
  // 先按「CJK 连续段 / 非 CJK 段」切块，块内分别出词（块内字符同类，判块等效于判块首）
  const chunks = text.match(/\p{Script=Han}+|[^\p{Script=Han}]+/gu) || [];
  for (const chunk of chunks) {
    if (CJK_RE.test(chunk)) {
      // 中文 bigram：单字块（孤立 CJK 字符）保留为 unigram，保证单字可命中
      const cps = Array.from(chunk);
      if (cps.length === 1) {
        tokens.push(chunk);
        continue;
      }
      for (let i = 0; i < cps.length - 1; i++) tokens.push(cps[i] + cps[i + 1]);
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
  const lower = plain.toLowerCase();
  let hit = -1;
  for (const t of tokens) {
    const idx = lower.indexOf(t.toLowerCase());
    if (idx >= 0 && (hit < 0 || idx < hit)) hit = idx;
  }
  if (hit < 0) return plain.slice(0, radius * 2) + (plain.length > radius * 2 ? '…' : '');
  const start = Math.max(0, hit - radius);
  const end = Math.min(plain.length, hit + radius);
  return `${start > 0 ? '…' : ''}${plain.slice(start, end)}${end < plain.length ? '…' : ''}`;
}
