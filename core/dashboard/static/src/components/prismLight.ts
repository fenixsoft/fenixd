/**
 * PrismLight 共享注册表（代码高亮单源）。
 *
 * 选型沿用 ProjectCodeBlock 的既定调研结论：react-syntax-highlighter 的 PrismLight 轻量构建 +
 * 显式注册常用语言集（本库已在依赖树，claude-msg 视觉基线同源 oneLight）；主题按档切换
 * oneLight / oneDark。原注册表内联在 ProjectCodeBlock.tsx，2026-12-16 抽到本模块供 Markdown
 * 共享层（markdown-shared.tsx pre 组件）复用：帮助文档、SPEC 文档弹窗、知识页签等围栏代码块
 * 与项目首页文件查看共用同一语言集与同一套主题。
 *
 * 注册是对 PrismLight 单例的全局副作用（registerLanguage 幂等），任何消费方 import 本模块即完成
 * 注册；语言 id 集合与 markdownCodeLang.ts 的 PRISM_LANGUAGE_IDS 必须一致（启动期断言）。
 */
import { PrismLight as SyntaxHighlighter } from 'react-syntax-highlighter';
import { oneDark, oneLight } from 'react-syntax-highlighter/dist/esm/styles/prism';

import { PRISM_LANGUAGE_IDS } from './markdownCodeLang';

import bash from 'react-syntax-highlighter/dist/esm/languages/prism/bash';
import batch from 'react-syntax-highlighter/dist/esm/languages/prism/batch';
import c from 'react-syntax-highlighter/dist/esm/languages/prism/c';
import cmake from 'react-syntax-highlighter/dist/esm/languages/prism/cmake';
import cpp from 'react-syntax-highlighter/dist/esm/languages/prism/cpp';
import csharp from 'react-syntax-highlighter/dist/esm/languages/prism/csharp';
import css from 'react-syntax-highlighter/dist/esm/languages/prism/css';
import dart from 'react-syntax-highlighter/dist/esm/languages/prism/dart';
import diff from 'react-syntax-highlighter/dist/esm/languages/prism/diff';
import docker from 'react-syntax-highlighter/dist/esm/languages/prism/docker';
import go from 'react-syntax-highlighter/dist/esm/languages/prism/go';
import graphql from 'react-syntax-highlighter/dist/esm/languages/prism/graphql';
import ini from 'react-syntax-highlighter/dist/esm/languages/prism/ini';
import java from 'react-syntax-highlighter/dist/esm/languages/prism/java';
import javascript from 'react-syntax-highlighter/dist/esm/languages/prism/javascript';
import json from 'react-syntax-highlighter/dist/esm/languages/prism/json';
import jsx from 'react-syntax-highlighter/dist/esm/languages/prism/jsx';
import kotlin from 'react-syntax-highlighter/dist/esm/languages/prism/kotlin';
import less from 'react-syntax-highlighter/dist/esm/languages/prism/less';
import lua from 'react-syntax-highlighter/dist/esm/languages/prism/lua';
import makefile from 'react-syntax-highlighter/dist/esm/languages/prism/makefile';
import markdown from 'react-syntax-highlighter/dist/esm/languages/prism/markdown';
import markup from 'react-syntax-highlighter/dist/esm/languages/prism/markup';
import perl from 'react-syntax-highlighter/dist/esm/languages/prism/perl';
import php from 'react-syntax-highlighter/dist/esm/languages/prism/php';
import powershell from 'react-syntax-highlighter/dist/esm/languages/prism/powershell';
import protobuf from 'react-syntax-highlighter/dist/esm/languages/prism/protobuf';
import python from 'react-syntax-highlighter/dist/esm/languages/prism/python';
import r from 'react-syntax-highlighter/dist/esm/languages/prism/r';
import ruby from 'react-syntax-highlighter/dist/esm/languages/prism/ruby';
import rust from 'react-syntax-highlighter/dist/esm/languages/prism/rust';
import sass from 'react-syntax-highlighter/dist/esm/languages/prism/sass';
import scss from 'react-syntax-highlighter/dist/esm/languages/prism/scss';
import sql from 'react-syntax-highlighter/dist/esm/languages/prism/sql';
import swift from 'react-syntax-highlighter/dist/esm/languages/prism/swift';
import toml from 'react-syntax-highlighter/dist/esm/languages/prism/toml';
import tsx from 'react-syntax-highlighter/dist/esm/languages/prism/tsx';
import typescript from 'react-syntax-highlighter/dist/esm/languages/prism/typescript';
import yaml from 'react-syntax-highlighter/dist/esm/languages/prism/yaml';

const REGISTERED: Array<[string, unknown]> = [
  ['bash', bash],
  ['batch', batch],
  ['c', c],
  ['cmake', cmake],
  ['cpp', cpp],
  ['csharp', csharp],
  ['css', css],
  ['dart', dart],
  ['diff', diff],
  ['docker', docker],
  ['go', go],
  ['graphql', graphql],
  ['ini', ini],
  ['java', java],
  ['javascript', javascript],
  ['json', json],
  ['jsx', jsx],
  ['kotlin', kotlin],
  ['less', less],
  ['lua', lua],
  ['makefile', makefile],
  ['markdown', markdown],
  ['markup', markup],
  ['perl', perl],
  ['php', php],
  ['powershell', powershell],
  ['protobuf', protobuf],
  ['python', python],
  ['r', r],
  ['ruby', ruby],
  ['rust', rust],
  ['sass', sass],
  ['scss', scss],
  ['sql', sql],
  ['swift', swift],
  ['toml', toml],
  ['tsx', tsx],
  ['typescript', typescript],
  ['yaml', yaml],
];

for (const [name, grammar] of REGISTERED) {
  SyntaxHighlighter.registerLanguage(name, grammar);
}

// 注册键集合与映射表单源一致（多注册无害、少注册会让映射命中后 refractor 短路成纯文本）
if (process.env.NODE_ENV !== 'production') {
  const registeredIds = new Set(REGISTERED.map(([name]) => name));
  for (const id of PRISM_LANGUAGE_IDS) {
    if (!registeredIds.has(id)) {
      // eslint-disable-next-line no-console
      console.warn(`[prismLight] 语言 ${id} 在映射表中但未注册语法`);
    }
  }
}

/** 已注册语言的 PrismLight 实例（各消费方共用）。 */
export const CodeHighlighter = SyntaxHighlighter;

/** 语法高亮主题按档：浅档 oneLight、深档 oneDark（与 claude-msg、项目首页文件查看同源）。 */
export function codeHighlightStyle(scheme: string) {
  return scheme === 'dark' ? oneDark : oneLight;
}
