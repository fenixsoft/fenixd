/**
 * ProjectCodeBlock — 项目首页文件查看的代码高亮块（project-home-tab 增强）。
 *
 * 选型（已上网调研 + 本地验证）：react-syntax-highlighter 的 PrismLight
 * 轻量构建 + 显式注册常用语言集（注册表与主题 2026-12-16 抽至
 * `@/components/prismLight`，与 Markdown 共享层围栏代码块高亮同源）。
 * 未知语言经 refractor 分支安全回退纯文本，不崩。
 */
import { theme } from 'antd';

import { useThemeScheme } from '@/utils/themeHooks';

import { CodeHighlighter as SyntaxHighlighter, codeHighlightStyle } from '@/components/prismLight';

import { prismLanguageFor } from './projectHomeShared';

interface ProjectCodeBlockProps {
  path: string;
  content: string;
}

export function ProjectCodeBlock({ path, content }: ProjectCodeBlockProps) {
  // 颜色经 theme token 引用（project-home-tab 界面形态规则；SpecTimeline/
  // detail 同款 useToken 用法，只能在组件内调用）。
  const { token } = theme.useToken();
  // 语法高亮主题按档切换（对齐 claude-msg/Markdown.tsx item 039795f5a72c 口径）：
  // oneLight 是浅色主题配色，深档下 customStyle 背景随 token.colorBgContainer
  // 翻深，浅色系语法字色落深底对比度不足；深档切 oneDark，背景保持 token 联动。
  const scheme = useThemeScheme();
  return (
    <SyntaxHighlighter
      // ?? 'text'：PrismLight 的 language 类型不接受 null；'text' 非注册语言
      // 时 refractor 分支安全短路纯文本（ProjectHomeTab 仅在 code 分支挂载，
      // 实际不会命中，类型层兜底）。
      language={prismLanguageFor(path) ?? 'text'}
      style={codeHighlightStyle(scheme)}
      showLineNumbers
      wrapLongLines={false}
      customStyle={{
        margin: 0,
        borderRadius: 0,
        background: token.colorBgContainer,
        fontSize: 13,
        lineHeight: 1.6,
      }}
      codeTagProps={{
        style: { fontFamily: 'inherit', background: 'transparent' },
      }}
    >
      {content}
    </SyntaxHighlighter>
  );
}
