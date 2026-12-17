/**
 * Markdown 围栏代码块语言映射（纯函数、零依赖，node:test 可直载）。
 *
 * react-markdown 不带 rehype-highlight 时，围栏块落为 `<pre><code class="language-xxx">`；
 * 共享层 pre 组件按 className 取语言 id 交给 PrismLight 高亮。本模块只做"类名 → 已注册
 * 语言 id"的映射与别名归一，不 import 任何 React / refractor 模块——注册表单源见
 * `prismLight.ts`（其注册键集合与本文件 PRISM_LANGUAGE_IDS 一致，启动期断言兜底）。
 */

/** 显式注册的 Prism 语言 id（与 prismLight.ts 注册表一一对应）。 */
export const PRISM_LANGUAGE_IDS = [
  'bash', 'batch', 'c', 'cmake', 'cpp', 'csharp', 'css', 'dart', 'diff', 'docker', 'go',
  'graphql', 'ini', 'java', 'javascript', 'json', 'jsx', 'kotlin', 'less', 'lua', 'makefile',
  'markdown', 'markup', 'perl', 'php', 'powershell', 'protobuf', 'python', 'r', 'ruby', 'rust',
  'sass', 'scss', 'sql', 'swift', 'toml', 'tsx', 'typescript', 'yaml',
] as const;

const REGISTERED = new Set<string>(PRISM_LANGUAGE_IDS);

/** 围栏语言别名 → 注册 id；空串表示"显式纯文本"（不高亮）。 */
const ALIASES: Record<string, string> = {
  sh: 'bash', shell: 'bash', zsh: 'bash', console: 'bash',
  ps1: 'powershell', ps: 'powershell', pwsh: 'powershell',
  yml: 'yaml',
  md: 'markdown',
  js: 'javascript', mjs: 'javascript', cjs: 'javascript',
  ts: 'typescript',
  py: 'python',
  'c++': 'cpp', h: 'c',
  gyp: 'python',
  text: '', plaintext: '', txt: '', plain: '', none: '', '': '',
  html: 'markup', xml: 'markup', svg: 'markup', vue: 'markup',
};

/** 从 hast `properties.className`（字符串或字符串数组）里取 language-xxx 并归一。
 *  返回注册语言 id；无 language 类名、显式纯文本或未知语言返回 null（调用方渲染纯文本 pre）。 */
export function languageFromCodeClassName(className: unknown): string | null {
  let list: unknown[];
  if (Array.isArray(className)) {
    list = className;
  } else if (typeof className === 'string') {
    list = className.split(/\s+/);
  } else {
    list = [];
  }
  for (const raw of list) {
    if (typeof raw !== 'string' || !raw.startsWith('language-')) continue;
    const name = raw.slice('language-'.length).toLowerCase();
    if (!name) return null;
    // 自有键判定（code-review item c518c9837914，同 toolClassOf 先例）：裸方括号
    // 取值沿原型链，'constructor' 等继承键名会命中 Object.prototype 函数；虽经
    // 下方 REGISTERED.has 判否无害，仍与全仓「自有键判定防继承键命中」同口径。
    const mapped = Object.hasOwn(ALIASES, name) ? ALIASES[name] : name;
    if (mapped === '') return null;
    return REGISTERED.has(mapped) ? mapped : null;
  }
  return null;
}
