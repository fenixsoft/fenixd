#!/usr/bin/env node
/**
 * 生成 ProjectFileIcon 的 simple-icons vendored 子集（fix-dashboard-page-load-
 * performance D3 / task 4.1）。
 *
 * 背景：ProjectFileIcon.tsx 曾从 `simple-icons` barrel 具名导入 ~31 个品牌
 * 图标，注释假设「构建期仅打包被选项」——实测 v16 不 tree-shake，整库 3470
 * 图标（5.3MB raw / 2.2MB gzip）整体进入 projects 路由 chunk。本脚本把实际
 * 消费的图标 `{path, hex, title}` 提取为本地模块
 * `src/pages/projects/components/projectFileIcons.ts`，`ProjectFileIcon.tsx`
 * 改引本地模块，依赖从该 chunk 彻底消失。
 *
 * 许可：simple-icons 图标数据以 CC0-1.0 发布（见
 * `node_modules/simple-icons/DISCLAIMER.md` 与仓库 LICENSE）；本脚本仅做数据
 * 提取转写，不改变许可与图形语义。vendored 子集随 simple-icons 升级可能漂移
 * ——再生成方式（static/ 目录下执行）：
 *
 *   node scripts/gen-project-file-icons.mjs
 *
 * 新增图标：把 slug 加进下方 SLUGS 再跑一次（消费侧 EXT_TO_SI/NAME_TO_SI
 * 同步登记映射）。
 */
import { readFileSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

// ProjectFileIcon.tsx EXT_TO_SI/NAME_TO_SI 实际引用的 slug 全集（升序，纯
// 数据清单；新增消费点须同步此处）。
const SLUGS = [
  'c',
  'cplusplus',
  'css',
  'dart',
  'docker',
  'git',
  'gnubash',
  'go',
  'graphql',
  'html5',
  'javascript',
  'json',
  'kotlin',
  'less',
  'lua',
  'npm',
  'php',
  'pnpm',
  'python',
  'r',
  'react',
  'ruby',
  'rust',
  'sass',
  'shell',
  'swift',
  'toml',
  'typescript',
  'vuedotjs',
  'webassembly',
  'yaml',
];

const here = dirname(fileURLToPath(import.meta.url)); // static/scripts/
const staticRoot = join(here, '..'); // static/
const siPkg = join(staticRoot, 'node_modules', 'simple-icons');

const meta = JSON.parse(
  readFileSync(join(siPkg, 'data', 'simple-icons.json'), 'utf8'),
);
const bySlug = new Map(meta.map((m) => [m.slug, m]));

const entries = SLUGS.map((slug) => {
  const svgPath = join(siPkg, 'icons', `${slug}.svg`);
  const svg = readFileSync(svgPath, 'utf8');
  const m = svg.match(/<path d="([^"]+)"/);
  if (!m) throw new Error(`no <path d="..."> in ${svgPath}`);
  const info = bySlug.get(slug);
  if (!info) throw new Error(`no metadata for slug ${slug}`);
  if (!info.hex || !info.title) throw new Error(`incomplete metadata for ${slug}`);
  return { slug, path: m[1], hex: info.hex, title: info.title };
});

const banner = `/**
 * simple-icons vendored 子集 —— 由 scripts/gen-project-file-icons.mjs 生成，
 * 生成时间 ${new Date().toISOString().slice(0, 10)}，来源 simple-icons@
 * ${JSON.parse(readFileSync(join(siPkg, 'package.json'), 'utf8')).version}。
 * DO NOT EDIT：再生成方式与许可（CC0-1.0）见脚本头注。
 * slug → { path, hex, title }；仅含 ProjectFileIcon 实际消费的 ${
   entries.length
 } 个图标
 * （fix-dashboard-page-load-performance D3：整库不入产物）。
 */
export type SiIcon = { path: string; hex: string; title: string };

export const PROJECT_FILE_ICONS: Record<string, SiIcon> = {
`;

const body = entries
  .map(
    (e) =>
      `  '${e.slug}': {\n    path: ${JSON.stringify(e.path)},\n    hex: ${JSON.stringify(e.hex)},\n    title: ${JSON.stringify(e.title)},\n  },`,
  )
  .join('\n');

const out = `${banner}${body}\n};\n`;
const target = join(
  staticRoot,
  'src',
  'pages',
  'projects',
  'components',
  'projectFileIcons.ts',
);
writeFileSync(target, out);
console.log(`wrote ${entries.length} icons -> ${target}`);
