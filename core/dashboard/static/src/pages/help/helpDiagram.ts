/**
 * 语义 SVG 图内联判定（rewrite-help-docs-for-users 2.3，design D4/D5）。
 *
 * 零依赖纯函数模块（node:test 可直载 .ts）：判断一个 Markdown 图片 src 解析后
 * 是否落在 docs/help/diagrams/ 且扩展名为 .svg——命中者由帮助页 `img` 组件
 * 经图片端点取回文本、DOMParser 白名单净化后以内联 `<svg class="fenix-diagram">`
 * 渲染；其余图片维持 `<img>`。
 */

export interface DiagramSrcResolution {
  inline: boolean;
  /** 解析后相对 docs/help/ 根的 POSIX 路径（仅 inline 时给出）。 */
  name?: string;
}

/** 归一化 POSIX 相对路径：消解 `.` / `..` 与重复斜杠；越出根返回 null。 */
function normalizePosix(p: string): string | null {
  const out: string[] = [];
  for (const seg of p.split('/')) {
    if (!seg || seg === '.') continue;
    if (seg === '..') {
      if (!out.length) return null;
      out.pop();
      continue;
    }
    out.push(seg);
  }
  return out.join('/');
}

/** 判定图片 src（以当前文档所在目录 docDir 为基解析）是否按语义 SVG 内联。 */
export function resolveDiagramSrc(src: string, docDir: string): DiagramSrcResolution {
  if (!src) return { inline: false };
  // 外链 / data URI 等带 scheme 的 src 一律不内联
  if (/^[a-z][a-z0-9+.-]*:/i.test(src)) return { inline: false };
  const base = (docDir || '').replace(/^\/+|\/+$/g, '');
  const joined = src.startsWith('/') ? src.slice(1) : base ? `${base}/${src}` : src;
  const normalized = normalizePosix(joined);
  if (!normalized || normalized.startsWith('..')) return { inline: false };
  if (/^diagrams\/(?:[^/]+\/)*[^/]+\.svg$/i.test(normalized)) {
    return { inline: true, name: normalized };
  }
  return { inline: false };
}
