// 无 jsdom 的组件 SSR 测试脚手架（先例 specTimelineChainNodes.test.mjs 的
// 抽取，供其后新增的组件测试复用；先例文件保持自包含不回改）。
//
// 做法：经 esbuild 把入口 tsx（连同依赖链）打包为临时 ESM——react /
// react-dom / antd / dayjs / @ant-design/icons / react-markdown / remark-gfm
// 保持 external（由测试进程的 node_modules 解析），services/dashboard 与
// @umijs/max 以桩模块顶替（SSR 不跑 effect，桩只为模块链完整），构建期生成
// 的 css（claude-msg 的 './tailwind.gen.css'）以空模块顶替。
//
// 用法：
//   import { ROOT, loadSsrBundle, SERVICES_STUB, UMI_MAX_STUB } from './fixtures/ssrBundle.mjs';
//   const mod = await loadSsrBundle({ entry: 'src/pages/projects/components/Foo.tsx', tmpName: 'foo' });
import { mkdirSync, rmSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const esbuild = require('esbuild');

export const ROOT = join(dirname(fileURLToPath(import.meta.url)), '..', '..');

// services/dashboard 桩：具名导出 = 页面组件依赖链上被作值消费的名字
//（类型 import 由 esbuild 擦除）。新增消费名时在此补桩——缺导出会让打包
// 当场失败，不会静默漏测。
export const SERVICES_STUB = `
export class ApiError extends Error {
  constructor(message, code, status) { super(message); this.code = code; this.status = status; }
}
export const request = async () => ({});
export const STREAM_URL = '/api/stream';
export const statusMeta = (status) => ({ label: status || '未知', tone: 'muted' });
export const getSpecDoc = async () => ({ content: '', missing: true });
// 详情页依赖链消费名（add-dashboard-shell-first-loading 3.4 SSR 直测补桩）：
// detail.tsx 主链 + SpecTimeline/HookManager/Modals 等子组件链
export const getSpecDetail = async () => ({ name: 'demo-spec', status: 'implementing' });
export const getSpecs = async () => ({ project: 'demo-project', specs: [] });
export const getAlerts = async () => ({ alerts: [], total_unhandled: 0 });
export const getConfig = async () => ({});
export const getHookAudit = async () => ({ audit: [] });
export const markAlertHandled = async () => ({ ok: true });
export const clearSpecError = async () => ({ ok: true });
export const saveConfig = async () => ({ ok: true });
export const resolveAlert = async () => ({ ok: true });
export const blockedPhaseMeta = () => ({ label: '阻塞', tone: 'critical' });
export const HOOK_ACTION_LABELS = {};
export const cancelRun = async () => ({ ok: true });
export const getRunTail = async () => ({ events: [], total: 0 });
export const getPlaygroupSummary = async () => ({ installed: true, endpoints: [] });
export const getRunPrompt = async () => ({ run_id: '', prompt: null, recorded_at: null, project: '' });
export const registerRunWatch = () => () => {};
export const fixRegression = async () => ({ ok: true });
export const getRegressionFixResult = async () => ({ status: 'none' });
export const getRegressionResult = async () => ({ status: 'never_run' });
export const getIntegrationVerifyRounds = async () => ({ installed: true, rounds: [] });
export const triggerIntegrationVerify = async () => ({ ok: true });
export const stopIntegrationVerifyRound = async () => ({ ok: true });

export const IV_ROUND_STATUS_META = {
  queued: { color: 'default', key: 'projects.iv.round.status.queued' },
  running: { color: 'processing', key: 'projects.iv.round.status.running' },
  passed: { color: 'success', key: 'projects.iv.round.status.passed' },
  failed: { color: 'error', key: 'projects.iv.round.status.failed' },
  stopped: { color: 'warning', key: 'projects.iv.round.status.stopped' },
};
`;

// @umijs/max 桩：useIntl 最小实现——从唯一中文目录 src/locales/zh-CN 取值
// + {name} 文本插值（仅测试桩，非完整 ICU）。组件经 intl id 接线，SSR
// 断言即可命中中文文案 = 端到端钉住 id → 目录 → zh 的接线链。
export const UMI_MAX_STUB = `
import zhCN from '../../src/locales/zh-CN';
const catalog = zhCN as Record<string, string>;
export function useIntl() {
  return {
    locale: 'zh-CN',
    formatMessage: (desc: { id: string }, values?: Record<string, unknown>) => {
      let text = catalog[desc.id] ?? desc.id;
      if (values) {
        for (const [k, v] of Object.entries(values)) text = text.replaceAll('{' + k + '}', String(v));
      }
      return text;
    },
  };
}
export const getIntl = useIntl;
// umi history 单例桩（add-dashboard-shell-first-loading 5.1/5.2）：非组件纯函数
// 模块（useSpecsPrefetch）经捆绑直测时模块链顶层的具名导入需要桩补齐；纯函数
// 直测不触达路由监听，最小 listen 通道只为模块链完整（契约由生产实现与 web
// 场景承载）。
export const history = { listen: () => () => {} };
// 路由参数/位置桩（add-dashboard-shell-first-loading 3.4：detail=null SSR 直测
// 渲染详情页组件）：useParams 返回 demo 路由段（详情页标题栏 name/spec 取自
// 路由——壳先出形态首帧即可见），useLocation 返回 default key（返回列表的
// back 分支不触达，SSR 不跑交互）。现消费面仅 detail.tsx。
export function useParams() {
  return { name: 'demo-project', spec: 'demo-spec' };
}
export function useLocation() {
  return { key: 'default', pathname: '/projects/demo-project/demo-spec' };
}
`;

const cache = new Map();

export async function loadSsrBundle({ entry, tmpName }) {
  const key = `${tmpName}:${entry}`;
  if (cache.has(key)) return cache.get(key);
  const outdir = join(ROOT, 'node_modules', `.tmp-${tmpName}-test`);
  const stubPath = join(outdir, 'services-stub.mjs');
  const umiMaxStubPath = join(outdir, 'umiMaxStub.ts');
  rmSync(outdir, { recursive: true, force: true });
  mkdirSync(outdir, { recursive: true });
  writeFileSync(stubPath, SERVICES_STUB, 'utf-8');
  writeFileSync(umiMaxStubPath, UMI_MAX_STUB, 'utf-8');
  const outfile = join(outdir, 'bundle.mjs');
  const servicesStubPlugin = {
    name: 'stub-services-dashboard',
    setup(build) {
      build.onResolve({ filter: /services[\\/]dashboard$/ }, () => ({ path: stubPath }));
    },
  };
  const umiMaxStubPlugin = {
    name: 'stub-umi-max',
    setup(build) {
      build.onResolve({ filter: /^@umijs[\\/]max$/ }, () => ({ path: umiMaxStubPath }));
    },
  };
  const generatedCssStubPlugin = {
    name: 'stub-generated-css',
    setup(build) {
      build.onResolve({ filter: /\.gen\.css$/ }, (args) => ({ path: args.path, namespace: 'css-stub' }));
      build.onLoad({ filter: /.*/, namespace: 'css-stub' }, () => ({ contents: '', loader: 'css' }));
    },
  };
  await esbuild.build({
    entryPoints: [join(ROOT, entry)],
    outfile,
    bundle: true,
    format: 'esm',
    banner: {
      js: "import { createRequire as __cr } from 'node:module'; const require = __cr(import.meta.url);",
    },
    jsx: 'automatic',
    platform: 'node',
    external: ['react', 'react-dom', 'antd', 'dayjs', '@ant-design/icons', 'react-markdown', 'remark-gfm'],
    alias: { '@': join(ROOT, 'src'), '@@': join(ROOT, 'src/.umi'), '@umijs/max': join(ROOT, 'tests', 'fixtures', 'umi-max-stub.mjs') },
    plugins: [servicesStubPlugin, generatedCssStubPlugin, umiMaxStubPlugin],
    logLevel: 'silent',
  });
  const promise = import(pathToFileURL(outfile).href);
  cache.set(key, promise);
  return promise;
}
