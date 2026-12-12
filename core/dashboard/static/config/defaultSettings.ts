import type { ProLayoutProps } from '@ant-design/pro-components';
// 宿主对齐单源（DESIGN.md「宿主对齐基线」）：dsh web 黑系主色直接取 theme.ts
// DSH_PRIMARY，ProLayout 侧选中态/主色与 ConfigProvider token 由代码单源保证
// 一致（theme.ts 零运行时依赖，构建期 config 链可安全加载；先例同 config/routes.ts）。
import { DSH_PRIMARY } from '../src/theme';

const Settings: ProLayoutProps = {
  navTheme: 'light',
  colorPrimary: DSH_PRIMARY,
  // mix：上部标题栏 + 左侧菜单 + 右侧内容区
  layout: 'mix',
  contentWidth: 'Fluid',
  fixedHeader: true,
  fixSiderbar: true,
  title: 'Fenix Dashboard',
};

export default Settings;
