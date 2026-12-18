import { App as AntdApp, Badge, Space, theme } from 'antd';
import {
  ControlOutlined,
  DashboardOutlined,
  HistoryOutlined,
  ProjectOutlined,
  QuestionCircleOutlined,
  SettingOutlined,
} from '@ant-design/icons';
import type { RunTimeLayoutConfig } from '@umijs/max';
import { Link } from '@umijs/max';
import { getIntl, getLocale, setLocale, useModel } from '@umijs/max';
import { ConfigProvider } from 'antd';
import zhCN from 'antd/locale/zh_CN';
import enUS from 'antd/locale/en_US';
import type { ReactNode } from 'react';
import { Fragment, useEffect, useLayoutEffect, useState } from 'react';
import dayjs from 'dayjs';
import customParseFormat from 'dayjs/plugin/customParseFormat';
import 'dayjs/locale/zh-cn';
import 'dayjs/locale/en';
import logoUrl from './assets/logo-64.png';
import defaultSettings from '../config/defaultSettings';
import { getOverview } from './services/dashboard';
import { useOpsAlertBadge } from './hooks/useOpsAlertBadge';
import { startSpecsPrefetch } from './hooks/useSpecsPrefetch';
import { isEmbedMode } from './utils/embedMount';
import { projectPathTitle } from './utils/tabTitle';
import { initThemePreference, getCurrentScheme } from './utils/themePreference';
import { startThemeChannel } from './utils/themeChannel';
import { startLocaleChannel } from './utils/localeChannel';
import { useThemeScheme } from './utils/themeHooks';
import { LOCKUP } from './assets/brandLockup';
import {
  initLocalePreference,
  registerLocaleApplier,
  LOCALE_APPLIED_EVENT,
  UMI_LOCALE_STORAGE_KEY,
} from './utils/localePreference';
import { PageTitleBarFiltersSlot, PageTitleBarHeaderSlot } from './components/PageTitleBar';
import { dshLayoutTokenFor, dshThemeConfig, DSH_PRIMARY_DARK } from './theme';

// 自省/演进面板的 TimePicker 以 dayjs(str, 'HH:mm') 回填配置字符串，
// 该双参解析必须注册 customParseFormat 插件才生效（缺省解析得 Invalid Date，
// TimePicker 空显且保存产出 'Invalid Date' 被后端 400）。统一在此全局注册。
dayjs.extend(customParseFormat);
// 顶层缺省 dayjs locale 按首帧生效档初始化（code-review a81fe98b8062）：防闪烁
// 内联脚本（config.ts FIRST_FRAME_LOCALE_SCRIPT）先于本模块求值写 umi_locale，
// 直读同源键即首帧生效档。此处不可用 umi getLocale()——本模块经 core/plugin.ts
// 以 runtime plugin 形态随 entry import 求值，早于 render() 内
// createPluginManager()，getLocale 首行 getPluginManager().applyPlugins 对
// null 取属性必抛（整站加载失败）。键缺失/存储异常/node 环境回退 zh-cn，
// 映射口径与 ThemeRoot 的 antdLocaleFor / useEffect([locale]) 一致
// （'en-US'→en，其余→zh-cn；后者挂载后仍负责档位热切换纠正）。
let firstFrameLocale: string | null = null;
if (typeof window !== 'undefined') {
  try {
    firstFrameLocale = window.localStorage.getItem(UMI_LOCALE_STORAGE_KEY);
  } catch {
    // 隐私模式等读取异常：按缺省 zh-cn
  }
}
dayjs.locale(firstFrameLocale === 'en-US' ? 'en' : 'zh-cn');

/**
 * 全局初始数据：项目列表（侧边栏「项目」二级菜单、运维页项目选择器、
 * /projects 裸路径重定向三个消费面）
 *
 * dashboard-shell-first-loading 2.1 / D1「壳层启动不阻塞」：**同步**返回空
 * 项目集——umi 在 initialState 未决时不挂载路由树，原 `await getOverview()`
 * 会让整站冷加载只有 loading.tsx 启动环（frp ~0.5s 内容区框架全空）。
 * 项目列表改由布局层组件 OverviewProjectsSync 后台拉取后 setInitialState
 * 填充（挂载点 MUST 在布局层组件内——rootContainer 位处 umi model provider
 * 之外拿不到 setInitialState；childrenRender 渲染于插件 Layout 包裹组件树内，
 * dataflowProvider 之内，embed=1 下 ProLayout 的 header/menu 关闭也不影响其
 * 挂载）。三个消费面均为「稍后填充」可接受（D1 影响面已列明）；拉取失败
 * 降级保持空列表并 console.warn（原 getInitialState 口径延续）。
 */
// [fenix-ignore:a16233978ed2] 界面内无创建/接入项目入口（注册经页面外 /fenix-dashboard 完成），且概览页已在加载/30s 心跳时用 setInitialState 校准菜单项目全集，访问概览即同步，无需整页刷新。
export function getInitialState(): { projects: string[] } {
  return { projects: [] };
}

// 会话期一次性标记：ThemeRoot 按档 key 重挂 children（ui-theme 既有语义）会
// 连带重挂本组件，后台拉取只做一次防止每次切档重复请求 /api/overview
let overviewProjectsSynced = false;

/**
 * 布局层项目列表后台填充组件（dashboard-shell-first-loading 2.1 / D1）：
 * 经 childrenRender 挂进 ProLayout 内容区（Router/dataflow 上下文内），
 * 挂载后异步拉取 /api/overview 并 setInitialState 填充项目全集。自身渲染
 * null，不产生任何 DOM。
 */
function OverviewProjectsSync() {
  const { setInitialState } = useModel('@@initialState');
  useEffect(() => {
    if (overviewProjectsSynced) return;
    overviewProjectsSynced = true;
    let cancelled = false;
    getOverview()
      .then((d) => {
        if (!cancelled) setInitialState({ projects: (d.projects || []).map((p) => p.name) });
      })
      .catch((e) => {
        // 降级保持空列表，但记录失败原因，便于区分「确实没有项目」与「接口故障」
        // （原 getInitialState catch 口径逐字延续）
        console.warn('Failed to load projects:', e);
      });
    return () => {
      cancelled = true;
    };
  }, [setInitialState]);
  return null;
}

/**
 * 主题根组件（dashboard-dark-theme 1.4）：订阅 themePreference 状态机的
 * effective scheme，ConfigProvider 按档切换 ThemeConfig（浅档=既有
 * dshAlignedTheme 行为逐字节不变；深档=darkAlgorithm + D2 显式覆写）。启动/
 * 清理对称（layout effect 于首帧 paint 前完成偏好解析：config.ts headScripts
 * 防闪烁脚本先写 data-fenix-theme，本 effect 把 React 档位与文档根对齐）。
 * node/SSR 测试环境（无 window）退回普通 effect（PageTitleBar 同款判定）。
 */
const useIsomorphicLayoutEffect = typeof window !== 'undefined' ? useLayoutEffect : useEffect;

/**
 * 换装残留兜底（fenix-auto-update 0.2.19）：自动更新 swap 后旧 SPA 还开着，
 * 其按需加载的旧 hash chunk（SCRIPT/LINK 标签或 import() rejection）在新
 * bundle 下必然 404，React 边界一崩组件树连同一切轮询定时器全死——刷新
 * 逻辑必须挂在组件树之外的模块顶层才能在崩溃后仍然存活。捕获阶段监听
 * （资源 error 不冒泡）；unhandledrejection 兜 import() 的 ChunkLoadError。
 * sessionStorage 标志防循环：刷新一次后新 bundle 若仍缺 chunk（异常发布）
 * 不再反复 reload。挂在模块加载最前，先于任何组件渲染。
 */
const CHUNK_RELOAD_FLAG = '__fenix_chunk_reload__';
if (typeof window !== 'undefined' && !(window as { __fenixChunkReloadHooked__?: boolean }).__fenixChunkReloadHooked__) {
  (window as { __fenixChunkReloadHooked__?: boolean }).__fenixChunkReloadHooked__ = true;
  const looksLikeChunk = (url: string) =>
    /(\.async\.|chunk|vendors|p__|t__)/.test(url || '');
  /**
   * reload 前先确认失败资源确实已被新部署移除（code-review 9385d6dded58）：
   * error 事件上「弱网/离线等瞬时加载失败」与「自动更新后旧 hash chunk
   * 404」不可区分，前者整页 reload 会丢弃页面内未保存状态。fetch 同一 URL
   * 只看状态码：dashboard 服务端对 dist/ 下缺失文件直接答 404（无 SPA
   * fallback），404/410 才算真过期；200（资源其实还在）或 fetch 自身网络
   * 层失败按瞬时故障处理不刷新。瞬时失败也因此不再消耗下面的 sessionStorage
   * 一次性标志，同一标签页后续真正的过期 chunk 仍能自动恢复。
   */
  const isChunkReallyGone = (url: string) =>
    fetch(url, { cache: 'no-store' })
      .then((resp) => resp.status === 404 || resp.status === 410)
      .catch(() => false);
  const reloadForStaleChunk = (chunkUrl?: string) => {
    const doReload = () => {
      try {
        if (sessionStorage.getItem(CHUNK_RELOAD_FLAG)) return;
        sessionStorage.setItem(CHUNK_RELOAD_FLAG, '1');
      } catch {
        /* 隐私模式等 storage 异常：仍刷新，接受极小概率循环 */
      }
      window.location.reload();
    };
    // 拿不到可探测的资源地址时维持原直刷兜底；有地址则先探测确认真 404
    // 再刷，瞬时失败零副作用。
    if (!chunkUrl) {
      doReload();
      return;
    }
    void isChunkReallyGone(chunkUrl).then((gone) => {
      if (gone) doReload();
    });
  };
  window.addEventListener(
    'error',
    (ev) => {
      const t = ev.target as (HTMLElement & { src?: string; href?: string }) | null;
      if (t && (t.tagName === 'SCRIPT' || t.tagName === 'LINK')) {
        const url = t.src || t.href || '';
        if (looksLikeChunk(url)) reloadForStaleChunk(url);
      }
    },
    true,
  );
  window.addEventListener('unhandledrejection', (ev) => {
    const reason = (ev as PromiseRejectionEvent)?.reason as
      | { name?: string; message?: string }
      | string
      | undefined;
    const text =
      typeof reason === 'string' ? reason : `${reason?.name || ''} ${reason?.message || ''}`;
    if (/ChunkLoadError|Loading chunk/i.test(text)) {
      // ChunkLoadError 消息通常带出失败请求的完整 URL，能提取则与 error
      // 路径同样先探测；提取不到则对齐 error 路径「无地址不刷」口径放弃
      // 刷新（a18295233fac：文案碰巧含 'Loading chunk' 的业务异常不再被
      // 误判成 stale chunk 触发整页 reload 丢未保存状态）。
      // 排除尾随 ')'：webpack ChunkLoadError 消息形如 "... (error: <url>)"，
      // 带括号地址探测必 404 会被误判真过期触发无谓 reload。
      const urlMatch = text.match(/https?:\/\/[^\s'")]+/);
      if (urlMatch) reloadForStaleChunk(urlMatch[0]);
    }
  });
}

/** antd locale 按生效语言档选择（add-framework-i18n-zh-en 1.1 D1 退化路径
 * 单点：umi locale.antd 联动生成的 ConfigProvider 在应用最外层，本侧
 * ThemeRoot 内层 ConfigProvider 内层覆盖外层——语言联动行为由本动态选择
 * 单点确定，antd 6 兼容性不再依赖 umi 侧实现）。 */
function antdLocaleFor(locale: string) {
  return locale === 'en-US' ? enUS : zhCN;
}

function ThemeRoot({ children }: { children: ReactNode }) {
  const scheme = useThemeScheme();
  // 语言档位订阅（add-framework-i18n-zh-en 修正；2026-11-25 冷启动白屏实证）：
  // rootContainer 位处 umi locale 插件 i18nProvider 外层（renderer 合成序
  // innerProvider→…→rootContainer，插件 provider 恒在内层），本层 useIntl
  // 无 IntlProvider 祖先必抛 [React Intl] Could not find required intl
  // object 且无错误边界时整树卸载。消息面文案由内层 provider 自订阅
  // LANG_CHANGE_EVENT 更新 context 值传播（页面内 useIntl 消费点不依赖
  // 本层），本层只为 antd ConfigProvider locale / dayjs 同步翻档——经
  // localePreference 的 window 事件（LOCALE_APPLIED_EVENT）订阅档位变化。
  const [locale, setLocaleState] = useState<string>(() => getLocale());
  useEffect(() => {
    const onLocaleApplied = () => setLocaleState(getLocale());
    window.addEventListener(LOCALE_APPLIED_EVENT, onLocaleApplied);
    return () => window.removeEventListener(LOCALE_APPLIED_EVENT, onLocaleApplied);
  }, []);
  useIsomorphicLayoutEffect(() => {
    const disposeTheme = initThemePreference();
    const disposeChannel = startThemeChannel();
    const disposeLocaleChannel = startLocaleChannel();
    // SPEC 列表页路由级数据预取（fix-dashboard-page-load-performance D4）：
    // 壳级 umi history 单例订阅（rootContainer 位处 Router 上下文外，hook
    // 形态的 useLocation 在该层整树崩溃；原生 hashchange 不随 umi4
    // pushState 导航发射——验证 BUG-03 修复改订阅路由器自身 listen 通道）。
    // 跨域进入 /projects/:name 时发射 getSpecs 与路由 chunk 下载并行。
    const disposePrefetch = startSpecsPrefetch();
    // 语言偏好 bootstrap（add-framework-i18n-zh-en 1.3）：umi setLocale 应用
    // 接线注册（不刷新页面）→ 读 fenix.locale 偏好按档应用生效语言。防闪烁
    // 脚本已在首帧前写 umi_locale，本调用幂等兜底（umi updater 对等值零动作）。
    registerLocaleApplier((target) => setLocale(target, false));
    initLocalePreference();
    // 首启对齐：initLocalePreference 的应用发生在本 layout effect 内，早于
    // 事件监听（useEffect）挂载——boot 期应用结果此处直接同步，运行期切换
    // 才走 LOCALE_APPLIED_EVENT 事件（防闪烁脚本已提前写 umi_locale 时本
    // 同步为零动作）。
    setLocaleState(getLocale());
    return () => {
      disposePrefetch();
      disposeChannel();
      disposeLocaleChannel();
      disposeTheme();
      registerLocaleApplier(null);
    };
  }, []);
  // dayjs locale 随语言档（TimePicker/DatePicker 日期格式与周首日联动；
  // 'en' 为 dayjs 英文 locale 键，与 antd en_US 对应）。
  useEffect(() => {
    dayjs.locale(locale === 'en-US' ? 'en' : 'zh-cn');
  }, [locale]);
  return (
    // 宿主对齐主题（theme.ts 单源）：dsh web 面板桥 iframe 嵌入时与宿主同语言，
    // 独立访问时也保持同一套黑主色 + 深寻蓝链接的视觉；深色档对齐 dsh web
    // 深色调色板（dashboard-dark-theme，theme.ts dshThemeConfig 按档取值）。
    // antd locale 按生效语言动态挂（add-framework-i18n-zh-en 1.1 D1 退化路径，
    // 见 antdLocaleFor 注）。
    <ConfigProvider locale={antdLocaleFor(locale)} theme={dshThemeConfig(scheme, theme.darkAlgorithm)}>
      <AntdApp>
        {/* 档位热切换全量生效键（2026-11-25 用户验收 3「切换会部分改、部分没改，
            刷新才完全改」根因修复）：umi 插件 Layout 的运行时布局配置（本文件
            layout()：navTheme/colorPrimary/token）只在 route/initialState 变化时
            重跑，toggle 翻档不触发其重渲染——ProLayout 内层 ConfigProvider scope
            停在旧档（内容区浅色组件 tokens 未换），而根 ConfigProvider 直接消费
            面已翻档 = 半明半暗混合态。按档 key 重挂 children（含插件 Layout），
            运行时布局配置以新档整跑一遍，语义等价「免刷新的完整重载」：档位
            切换瞬间的页面级状态（滚动位/表单未提交态）随重挂重置，换取全站
            一次到位。浅档启动路径 key='light' 仅静态值，行为不变。 */}
        <Fragment key={scheme}>{children}</Fragment>
      </AntdApp>
    </ConfigProvider>
  );
}

/**
 * 全局 antd 中文 locale（未启用 umi i18n 插件，直接挂 ConfigProvider）
 */
export function rootContainer(container: ReactNode) {
  // 文档级 embed 标记（unified-page-title-bar 行壳位 sticky 前置，2026-11-05）：
  // isEmbedMode() 是 JS 常量，CSS 侧无法经 :has() 探测查询参数——落
  // <html data-embed-mode> 供样式作用域取用（global.less overview 呼吸带豁免）。
  // embed 档滚动口顶须让给 sticky 标题栏：上游任何顶垫都会变成起滚位移。
  if (typeof document !== 'undefined' && isEmbedMode()) {
    document.documentElement.setAttribute('data-embed-mode', '1');
  }
  return (
    <ThemeRoot>
      {container}
    </ThemeRoot>
  );
}

/**
 * 顶栏右侧全局面包屑已随 unified-page-title-bar 全局退役（用户裁决：位置信息
 * 由顶栏页面标题表达，避免右上角拥挤）——HeaderCrumb 组件、crumbItems 映射与
 * global-header-crumb 样式锚点一并移除；actionsRender 槽位改由统一标题栏控件
 * 的过滤项插槽接管（无过滤项页右上角为空）。
 */

// 顶栏标题：logo + 自绘 SVG lockup（2026-11-07 用户指令：与 dsh web 侧栏品牌
// 同步）。2026-12-18 定稿：与官网 dev.icyfenix.cn 页头同源的 Fenix Harness 锁定标
// （assets/brandLockup.ts 的 LOCKUP，由 fenixd-website/design/logo/tools/
// emit_lockup_js.py 生成，三端同源）：左半 FENIX 科技体连字字形（按设计稿逐像素
// 测量矢量化：F–E 共用顶横、E 底横接 N 竖笔、45° 切口、F 左上圆角、X 断臂），
// 右列上 HARNESS 胶囊（Archivo 700 大写）、下 AI-NATIVE SDLC（IBM Plex Mono 500，
// 与胶囊等宽对齐）。文字均为字形轮廓 path（不依赖字体加载），几何 95.37×24 与
// dsh web 侧栏插件逐参数同源；配色走 antd token（theme.ts 单源零新色）：
// FENIX/胶囊 = colorText，HARNESS = 明暗反色（浅 #ffffff / 深 #353638，与 dsh
// 官方 --dsw-alias-label-primary-inverted 两档值逐字相同，随 useThemeScheme 切档），
// 副标 = colorTextTertiary。icon 尺寸沿用本侧 22px 惯例。
// useToken/useThemeScheme 须在组件内调用，故单独成组件（同 HeaderCrumb 模式）。
function HeaderTitle() {
  const { token } = theme.useToken();
  const scheme = useThemeScheme();
  const glyph = (g: { x: number; y: number; scale: number; paths: string[] }, fill: string) => (
    <g transform={`translate(${g.x},${g.y}) scale(${g.scale})`} fill={fill}>
      {g.paths.map((d) => (
        <path key={d} d={d} />
      ))}
    </g>
  );
  return (
    <Space size={10} align="center">
      <img src={logoUrl} alt="logo" style={{ width: 22, height: 22, display: 'block' }} />
      <svg
        width={LOCKUP.width}
        height={LOCKUP.height}
        viewBox={`0 0 ${LOCKUP.width} ${LOCKUP.height}`}
        role="img"
        aria-label="Fenix Harness — AI-Native SDLC"
        style={{ display: 'block', overflow: 'visible' }}
      >
        <rect
          x={LOCKUP.pill.x}
          y={LOCKUP.pill.y}
          width={LOCKUP.pill.w}
          height={LOCKUP.pill.h}
          rx={LOCKUP.pill.rx}
          fill={token.colorText}
        />
        {glyph(LOCKUP.fenix, token.colorText)}
        {glyph(LOCKUP.harness, scheme === 'dark' ? '#353638' : '#ffffff')}
        {glyph(LOCKUP.tagline, token.colorTextTertiary)}
      </svg>
    </Space>
  );
}

// ProLayout 支持的 api https://procomponents.ant.design/components/layout

/**
 * 运维菜单名（consolidate-alerts-to-ops-page 4.2 起管；2026-12-04 用户指令
 * 改口径）：处置链人工队列数（queue 内 choices 非空子集，与处置链页
 * 「人工队列」磁贴同源同值）以红点数字徽标挂在菜单项上。计数 hook 挂在本
 * 独立组件（menuDataRender 是数据回调不能调 hook，组件形态 = 合法挂载点）；
 * embed=1（dsh 面板桥）时 menuRender:false 无菜单 → 本组件不挂载 → hook
 * 不运行（零请求零 SSE 连接）。
 */
function OpsMenuName() {
  const badgeCount = useOpsAlertBadge();
  // 运维菜单名经目录（add-framework-i18n-zh-en 3.1；渲染期 getIntl 取当前档）
  const opsName = getIntl().formatMessage({ id: 'menu.ops' });
  // 徽标必须走行内流（style 内联压掉 .ant-badge-count 的 position:absolute /
  // translate(50%,-50%) 角标定位）：ProLayout 菜单项文本容器
  // ant-pro-base-menu-inline-item-text 为 overflow:hidden（文本省略号裁剪），
  // 角标 sup 悬出文本框顶缘/右缘的部分被裁剪——2026-11-13 用户实测徽标只剩
  // 一条红色小弧、数字不可读。sup 内联化后随文字参与排版，落在文本容器内部
  // 不触裁剪；count=0 时 antd 不渲染 sup，行内形态自然隐匿（零告警隐匿语义不变）。
  return (
    <Badge
      count={badgeCount}
      size="small"
      overflowCount={99}
      style={{
        position: 'static',
        transform: 'none',
        display: 'inline-block',
        marginInlineStart: 5,
        verticalAlign: 'top',
      }}
    >
      {opsName}
    </Badge>
  );
}

// 页题目录键按 pathname 映射（add-framework-i18n-zh-en 3.1：document.title
// 链路与菜单单源同键——pageTitleRender 每次渲染求值，语言切换即时生效；
// 二级详情路径（/projects/<name>[/<spec>]）先经 utils/tabTitle projectPathTitle
// 组合项目/spec 名（2026-12-15 用户需求「网页 title 显示项目名与 spec」），
// 不命中该形态再回落到「项目」页题键。
function pageTitleKeyForPath(pathname: string): string | null {
  if (pathname.startsWith('/overview')) return 'menu.overview';
  if (pathname.startsWith('/projects')) return 'menu.projects';
  if (pathname.startsWith('/settings')) return 'menu.settings';
  if (pathname.startsWith('/activities') || pathname.startsWith('/chain')) return 'menu.ops';
  if (pathname.startsWith('/command-center')) return 'menu.commandCenter';
  if (pathname.startsWith('/help')) return 'menu.help';
  return null;
}

export const layout: RunTimeLayoutConfig = ({ initialState }) => {
  // 主色族根因层（fix-dashboard-dark-theme-ui-defects 1.1）：ProLayout 外层
  // ConfigProvider 以 settings.colorPrimary 重播种内部 ConfigProvider scope
  // （pro-components ProLayout.js：theme={token:{colorPrimary}}），浅档种子
  // #0f1115 恒定不随档 → 深档下 scope 主色族（页签选中态/墨条/复选框/进度条
  // 等派生消费面）取 muddy 深色阶。深档覆写 colorPrimary=DSH_PRIMARY_DARK
  // （#f9fafb）+ navTheme='realDark'（ProConfigProvider dark 通道）；浅档不增
  // 键、路径与现状逐字节一致。布局 token 通道（theme.ts dshLayoutTokenDark
  // top-level colorPrimary/colorLink）为双保险兜底；保险层组件级显式 token
  // （theme.ts components.Tabs/Progress/Radio/Checkbox）把用户最大感知缺陷与
  // 派生链解耦。热切档窗口：ThemeRoot Fragment 按档重挂只覆盖根 Provider 的
  // 内容树；插件 Layout 的 theme scope（侧栏药丸派生族、.ant-pro-layout-bg-list
  // 背景渐变等）只在整页加载时按档求值（2026-11-25 取证：切档/路由变化后
  // bg-list 渐变仍停留首载档位），该窗口由 global.less 深档 CSS 兜底层
  // （毛玻璃/药丸/bg-list 渐变 !important 压内联，值同源镜像）恒一致。
  const scheme = getCurrentScheme();
  return {
    ...defaultSettings,
    ...(scheme === 'dark'
      ? { navTheme: 'realDark' as const, colorPrimary: DSH_PRIMARY_DARK }
      : {}),
    // ProLayout 布局 token（theme.ts 单源）：PageContainer 内容区左右留白 40px
    // 压缩为 15px（页头标题行同 token 自动对齐）；窄屏 12px 由 global.less 覆盖。
    // 深色档 chrome 染色（顶栏玻璃/侧栏底）双通道：dshLayoutTokenFor 运行时
    // 按档取值（插件 Layout 在 route/initialState 变化重渲染时重跑本配置）+
    // global.less 深档 CSS 覆写层兜底（档位切换不触发本配置重跑的窗口，
    // 值同源镜像恒一致，dashboard-dark-theme 1.4）。
    token: dshLayoutTokenFor(getCurrentScheme()),
    // 左上角标题对齐 v1 brand；headerTitleRender 会整体覆盖 ProLayout 默认「logo+title」组合。
    // 不把节点放进 title——umi 插件会用 title 拼 document.title，节点会变成 "[object Object]"。
    headerTitleRender: () => <HeaderTitle />,
    logo: logoUrl,
    menuItemRender: (item, dom) =>
      item.path ? <Link to={item.path}>{dom}</Link> : dom,
    // 菜单数据：基础四项 + 「项目」下动态二级菜单（各项目名）。菜单名经目录
    // （add-framework-i18n-zh-en 3.1：渲染期 getIntl 取当前档，语言切换即时
    // 生效——@@intl model 更新带动 ProLayout 重渲染）；menu 配置 locale:false
    // 关闭插件内置翻译，name 字符串即所给文本。
    menuDataRender: () => {
      const intl = getIntl();
      return [
        { path: '/overview', name: intl.formatMessage({ id: 'menu.overview' }), icon: <DashboardOutlined /> },
        {
          path: '/projects',
          name: intl.formatMessage({ id: 'menu.projects' }),
          icon: <ProjectOutlined />,
          children: (initialState?.projects || []).map((n) => ({
            path: `/projects/${encodeURIComponent(n)}`,
            name: n,
          })),
        },
        // 菜单名「配置」（2026-11-05 用户指令）：避免与 dsh web 既有「设置」菜单重名
        { path: '/settings', name: intl.formatMessage({ id: 'menu.settings' }), icon: <SettingOutlined /> },
        // 告警徽标挂运维菜单项（consolidate-alerts-to-ops-page 4.2）：name 为
        // 独立组件节点，计数经 useOpsAlertBadge SSE 合帧 + 降级轮询驱动
        { path: '/activities', name: <OpsMenuName />, icon: <HistoryOutlined /> },
        // 管理指挥中心（add-command-center 3.2；2026-11-04 去脱壳改内容区常规页）
        { path: '/command-center', name: intl.formatMessage({ id: 'menu.commandCenter' }), icon: <ControlOutlined /> },
        // 处置链菜单项已并入运维页三页签（2026-11-05 用户指令），路由 /chain 保留重定向
        { path: '/help', name: intl.formatMessage({ id: 'menu.help' }), icon: <QuestionCircleOutlined /> },
      ];
    },
    // document.title 链路（add-framework-i18n-zh-en 3.1）：routes.ts 静态 name
    // 为构建期快照（构建期 Node 环境不可用 umi 运行时 API，改从目录单源取
    // 中文——见 routes.ts 注），运行时页题由本渲染期 pageTitleRender 按当前
    // 语言求值，语言切换即时更新标签页标题；项目/SPEC 深链组合 tab 题见
    // utils/tabTitle（2026-12-15 用户需求）。
    pageTitleRender: (props, defaultPageTitle) => {
      const pathname = props?.location?.pathname ?? '';
      const key = pageTitleKeyForPath(pathname);
      if (!key) return defaultPageTitle;
      const word = getIntl().formatMessage({ id: key });
      // 项目/SPEC 深链组合 tab 题：命中返回组合串，不命中（/projects 根等）
      // 维持原页题单词。
      return projectPathTitle(pathname, word) ?? word;
    },
    // 「项目」二级菜单默认展开：defaultOpenAll + ignoreFlatMenu 组合下 BaseMenu
    // 会在路由变化时重设为全展开；openKeys:false 使 pathname effect 不覆盖该行为，
    // 用户点击标题仍可临时收起。不能用受控 openKeys（会被 pathname effect 覆盖）。
    openKeys: false,
    menu: { defaultOpenAll: true, ignoreFlatMenu: true },
    // 品牌区之后的标题区（unified-page-title-bar 1.2）：各页经 PageTitleBar 声明
    // 的 back+title+subtitle 由注册单源桥接到本插槽渲染；无注册（豁免页/切换
    // 瞬间）渲染空。插槽是组件形态——useSyncExternalStore 须在组件内调用
    // （同 HeaderTitle 的 useToken 模式）。
    headerContentRender: () => <PageTitleBarHeaderSlot />,
    // 顶栏右侧：该页过滤项（原全局面包屑槽位；unified-page-title-bar D3 面包屑
    // 退役）。无过滤项页右上角为空。
    actionsRender: () => [<PageTitleBarFiltersSlot key="filters" />],
    // embed=1（dsh 面板桥 iframe 挂载，add-dashboard-embed-mode 2.1）：隐藏
    // ProLayout 全局侧栏与全局顶栏（D4 标准关闭属性），导航由 dsh 侧栏承担。
    // 页面标识由统一标题栏控件承担（unified-page-title-bar：PageContainer 页头
    // 全站摘除、面包屑退役后，控件在 embed/移动端自动落内容区首行 48px 行壳位）。
    // 非 embed 分支不增键，布局配置与现状逐字节一致。
    ...(isEmbedMode() ? { menuRender: false, headerRender: false } : {}),
    // 壳层项目列表后台填充（dashboard-shell-first-loading 2.1 / D1）：
    // childrenRender 渲染于插件 Layout 包裹组件树内（useModel('@@initialState')
    // 可用的最外层——rootContainer 位处 model provider 之外），header/menu
    // 关闭的 embed 档下内容区包裹层恒渲染，OverviewProjectsSync 在该层后台
    // 拉取 /api/overview 后 setInitialState 填充侧栏「项目」子菜单等项目消费面。
    childrenRender: (dom) => (
      <>
        <OverviewProjectsSync />
        {dom}
      </>
    ),
  };
};
