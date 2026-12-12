#!/usr/bin/env node

/**
 * Fenix Tier 2 Verifier — Chrome Extension Launch Script
 *
 * 启动 Chromium 并加载 dist/ 目录中的 Chrome 扩展，收集网络请求日志，
 * 自动检测异常状态码，输出结构化 JSON 结果。
 *
 * 用法:
 *   node .fenix/bin/launch-chrome-extension.js [options]
 *
 * 选项:
 *   --dist-path <path>    扩展目录路径 (默认: ./dist)
 *   --timeout <ms>        采集+UI 测试段总超时，超时后提前收卷并标注 timedOut (默认: 60000)
 *   --debug               保留 Chromium profile 用于调试
 *   --headless            无头模式 (默认: 有头)
 *   --output <path>       输出 JSON 文件路径 (默认: stdout)
 *   --detect <spec-dir>   仅检测 SPEC 是否需要 Tier 2 验证后退出，不启动浏览器
 *
 * 输出 JSON（与 launchChromeExtension 返回的 result 单源同步，异常路径为 catch 分支形态）:
 *   {
 *     "success": true/false,
 *     "extensionLoaded": true/false/null,  // null = 扩展加载未经任何验证的不确定态（非 false）：
 *                                          //   成功路径 = 超时收卷且一条 UI 测试都未跑；
 *                                          //   异常路径 = 浏览器已启动后才发生的采集/测试异常
 *                                          //   （浏览器未启动成功的异常才断言 false）
 *     "extensionId": "<扩展 ID，异常路径为 null>",
 *     "manifestPath": "<manifest.json 路径>",
 *     "userDataDir": "<--debug 时保留的 Chromium profile 路径，否则 null；异常路径无此字段>",
 *     "networkLog": [...],
 *     "anomalies": [...],
 *     "uiTests": [...],  // UI 用例明细，每项含 status: pass/fail/error；fail/error 计入 success 判定
 *     "duration": <ms>,
 *     "timedOut": true/false,
 *     "summary": {...},  // 分档统计：anomalies 按 severity 分档 + uiTestFailures 等 UI 用例汇总
 *     "error": "<message if success=false>"
 *   }
 */

import { chromium } from 'playwright';
import path from 'path';
import fs from 'fs';
import { fileURLToPath } from 'url';
import { execFileSync } from 'child_process';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

// ============================================================================
// 命令行参数解析
// ============================================================================

function parseArgs() {
  const args = process.argv.slice(2);
  const opts = {
    distPath: './dist',
    timeout: 60000,
    debug: false,
    headless: false,
    output: null,
    detect: null,
  };

  // --timeout 取值非纯数字时的原始值（code-review item 5cf06a69bf55），null 表示无此情况
  let invalidTimeoutValue = null;

  // --flag=value 连写形态不被支持：整体不匹配任何 case 会落入 default 仅告警、取值静默不生效，
  // 故单独收集后与其它非法项一并报错退出（code-review item ed42fdb736b8）
  const equalsFormOptions = [];

  for (let i = 0; i < args.length; i++) {
    switch (args[i]) {
      case '--':
        // POSIX 选项结束符：其后参数按位置实参对待，本工具不支持位置实参（非 --
        // 开头的位置参数见 default 注释本就静默忽略），故停止选项解析并忽略剩余
        // 参数，避免 '--' 自身落入 default 触发「未识别的命令行选项」告警噪声
        //（code-review item bd45f866a04a）
        i = args.length;
        break;
      case '--dist-path':
        opts.distPath = args[++i];
        break;
      case '--timeout': {
        const raw = args[++i];
        if (raw !== undefined && !/^\d+$/.test(raw)) {
          // 取值非纯数字（如 "60s"、"60000ms"）时 parseInt 会按前缀解析出 60、60000
          // 并通过正数校验，调用方口径被静默改变（--timeout 60s 实际只等 60 毫秒），
          // 故记录原始值，统一走下方 invalidReason 通道报错退出（code-review item 5cf06a69bf55）
          invalidTimeoutValue = raw;
        } else {
          // 缺值（undefined）→ parseInt 得 NaN，落入下方「--timeout 需要正数参数」既有校验
          opts.timeout = parseInt(raw, 10);
        }
        break;
      }
      case '--debug':
        opts.debug = true;
        break;
      case '--headless':
        opts.headless = true;
        break;
      case '--output':
        opts.output = args[++i];
        break;
      case '--detect':
        opts.detect = args[++i];
        break;
      default:
        // 对未匹配任何 case 且以 -- 开头的参数告警：拼写错误的选项（如 --timeut）若被静默忽略，
        // 调用方难以察觉参数未生效，验证口径会静默漂移；仅告警不退出，兼容调用方传入的新合法选项。
        // 非 -- 开头的位置参数不在此列（可能作为独立占位实参，不属于选项拼写错误）。
        if (String(args[i]).startsWith('--')) {
          // --flag=value 连写形态（如 --timeout=60000）不支持，仅告警会让取值静默不生效，
          // 故单列收集，循环结束后统一报错退出（code-review item ed42fdb736b8）
          if (/^--[a-z0-9-]+=/.test(String(args[i]))) {
            equalsFormOptions.push(args[i]);
          } else {
            console.error(`警告: 未识别的命令行选项 "${args[i]}"，已忽略`);
          }
        }
        break;
    }
  }

  // 校验参数取值：--timeout 缺值/非数字会得 NaN、0 或负数会使剩余预算恒为 0 立即超时收卷，
  // 造成零验证假通过，故须为正数；带值选项缺值时静默得 undefined，空串取值（如 `--detect ""`）
  // 则会通过缺值校验后在 main 里按假值分支走（--detect 空串跳过检测、--output 空串放弃落盘），
  // 调用方预期被静默改变，故空串与 undefined 同列报错；取值以 -- 开头（如 `--dist-path --debug`
  // 漏给值）会把下一个选项名当作路径静默通过——--dist-path 报「dist 目录不存在: …/--debug」误导
  // 排障，--output 更会在 cwd 落出错误命名的结果文件，故以 -- 开头的取值一并报错（code-review item 6075c3ad88f7）
  const usage = '用法: node launch-chrome-extension.js [--dist-path <path>] [--timeout <ms>] [--debug] [--headless] [--output <path>] [--detect <spec-dir>]';
  // 收集全部非法项而非单变量顺序覆盖：多个选项同时非法时一次性全部报出，
  // 避免使用者先修最后一个再逐轮撞出下一个错误（code-review item d31e4045be7c）
  const invalidReasons = [];
  // --flag=value 连写形态不支持（仅支持空格分隔的 --flag value），与其它非法项一并报错，
  // 避免取值被 default 分支告警后静默忽略（code-review item ed42fdb736b8）
  for (const opt of equalsFormOptions) {
    invalidReasons.push(`不支持 --flag=value 连写形态 "${opt}"，请改用空格分隔（如 --timeout 60000）`);
  }
  // --timeout 取值带单位后缀等非纯数字形态（code-review item 5cf06a69bf55）优先报错：
  // 文案明示须为纯数字毫秒数，避免 parseInt 前缀解析静默改变调用方口径
  if (invalidTimeoutValue !== null) invalidReasons.push(`--timeout 需要纯数字毫秒数（如 60000，不支持 60s/60000ms 等带单位后缀），得到: "${invalidTimeoutValue}"`);
  else if (!Number.isFinite(opts.timeout) || opts.timeout <= 0) invalidReasons.push('--timeout 需要正数参数（毫秒，须大于 0）');
  // 超过 2147483647（2^31-1）的 delay 会使下方 setTimeout 按 1ms 立即触发（Node 32 位
  // 有符号整数上限），总预算失效恒超时收卷、uiResults 为空整轮判不确定态，故设上界报错
  else if (opts.timeout > 2147483647) invalidReasons.push('--timeout 过大（毫秒，须不超过 2147483647）');
  // startsWith 前 String() 归一：--output/--detect 未传时默认值为 null，
  // 直接对 null 调 startsWith 会在任何未带这两个选项的调用下 TypeError 崩溃
  if (opts.distPath === undefined || opts.distPath === '' || String(opts.distPath).startsWith('--')) invalidReasons.push('--dist-path 缺少取值');
  if (opts.output === undefined || opts.output === '' || String(opts.output).startsWith('--')) invalidReasons.push('--output 缺少取值');
  if (opts.detect === undefined || opts.detect === '' || String(opts.detect).startsWith('--')) invalidReasons.push('--detect 缺少取值');
  if (invalidReasons.length > 0) {
    console.error(`错误: ${invalidReasons.join('\n')}\n${usage}`);
    process.exit(1);
  }

  return opts;
}

// ============================================================================
// 工具函数
// ============================================================================

/**
 * 判断主机名是否为本机/回环地址（localhost、127.x、[::1]、0.0.0.0、*.local 等）
 * 按精确主机名匹配，而非对整条 URL 做子串匹配
 */
function isLocalHostname(hostname) {
  // URL 的 hostname 对 IPv6 自带方括号；去掉首尾括号与结尾的 FQDN 点号后归一化比较
  const host = String(hostname || '').toLowerCase().replace(/^\[/, '').replace(/\]$/, '').replace(/\.$/, '');
  return (
    host === 'localhost' ||
    host.endsWith('.localhost') ||
    // 127/8 须整体为四段点分数字且各段数值 ≤255，否则 127.0.0.1.<公网域名> 这类可公网
    // 解析的子域（DNS rebinding 常用形态）会被误判为本机而漏采进 networkLog/anomalies；
    // 127.999.999.999 等非法 IPv4 形态不满足段上限，按外部主机保守采集
    // （code-review item abfc9a59b7a5）
    (/^127(\.\d{1,3}){3}$/.test(host) && host.split('.').every((seg) => Number(seg) <= 255)) ||
    host === '::1' ||
    host === '::' ||
    host === '0.0.0.0' ||
    host.endsWith('.local')
  );
}

/**
 * 判断 URL 是否为外部 URL（非本机/回环主机 / 非扩展内部资源）
 * URL 解析失败时按外部处理，保持采集保守性
 */
function isExternalUrl(url) {
  if (!url || typeof url !== 'string') return false;
  // 放行 ws://、wss://：外部 WebSocket 连接同样进 networkLog 与异常检测，
  // 否则其连接失败对 hasCriticalAnomalies 不可见，验证结论漏报该类故障（code-review item 90f2565d2d1e）
  if (!/^(https?|wss?):\/\//i.test(url)) return false;
  try {
    if (isLocalHostname(new URL(url).hostname)) return false;
  } catch {
    return true;
  }
  return true;
}

/**
 * 检测已知 API 域名所需的请求头
 * 返回缺失的必需头列表
 *
 * 域名→必需头规则表默认为空：原内置的 hq.sinajs.cn/sina.com.cn Referer 检查是
 * stock-panel 扩展的项目特化遗留规则，对其他被验证扩展无作用，且按整条 URL 子串
 * 匹配会误伤查询串中恰含该域名的请求，已移除。需要域名级头检查时由调用方在
 * 此注入规则，并按 URL 解析后的 hostname 匹配（勿用整条 URL 子串匹配）。
 */
function checkRequiredHeaders(url, headers) {
  // 规则表默认为空（见上），当前无可检查规则；保留签名作为调用方注入规则的落点
  return [];
}

/**
 * 根据状态码确定异常严重级别
 * 唯一调用点（detectAnomalies 的 status >= 400 分支）已保证 status >= 400，
 * 故不设更低区间的分支（原 return 'low' 死分支已移除，口径同 26d37b169a48 删除 critical 死分支）
 */
function severityFromStatus(status) {
  if (status >= 500) return 'external-service';  // 外部服务异常，不计为代码缺陷
  // 429 限流是对端容量/风控决策，与 5xx 同属外部服务行为，不计为代码缺陷
  //（否则目标站点限流会让功能完好的扩展被误判验证失败）；402 需付费多为
  // 账户/配额配置问题，仍指向可修原因，保留 high
  if (status === 429) return 'external-service';
  // 408（外部服务端请求超时）/410（资源已在外部服务侧下线）同为外部服务
  // 自身行为，扩展代码无缺陷也会命中，并入 external-service 档（item
  // bc94dd251ca6）；其余未列举 4xx 维持默认 high 保守判代码缺陷
  if (status === 408 || status === 410) return 'external-service';
  if (status === 403) return 'high';              // 403 通常是配置问题
  if (status === 401) return 'high';
  if (status === 404) return 'medium';
  return 'high';
}

/**
 * 检测网络异常
 */
function detectAnomalies(networkLog) {
  const anomalies = [];

  for (const entry of networkLog) {
    if (entry.type === 'response') {
      const status = entry.status;
      if (status >= 400) {
        const severity = severityFromStatus(status);
        anomalies.push({
          type: severity === 'external-service' ? 'external-service-error' : 'http-error',
          severity,
          url: entry.url,
          method: entry.method || 'GET',
          statusCode: status,
          statusText: entry.statusText || '',
          timestamp: entry.timestamp,
          description: severity === 'external-service'
            ? `外部服务返回 ${status} — 非代码缺陷`
            : `HTTP ${status} ${entry.statusText || ''}`,
          suggestion: status === 403
            ? '检查请求头（Referer、Origin 等）是否正确设置'
            : status === 404
              ? '检查 API 端点是否正确'
              : '检查请求参数和 API 可用性',
        });
      }
    }

    if (entry.type === 'failure') {
      const errorMsg = (entry.error || '').toLowerCase();
      const isCors = errorMsg.includes('cors') || errorMsg.includes('cross-origin');
      // 取消/拦截类失败并非被验证扩展的代码缺陷：ERR_ABORTED 是导航取消或页面侧 abort，
      // ERR_BLOCKED_BY_CLIENT/ADMINPOLICY 是被浏览器或其它扩展拦截，降为 medium（category
      // 单列 cancelled/blocked）不入 hasCriticalAnomalies 的 high 档，避免功能完好的扩展
      // 因取消类失败被误判 success=false；仅真实网络层错误（ERR_CONNECTION_*/
      // ERR_NAME_NOT_RESOLVED 等）保持 high
      const isCancelled = errorMsg.includes('err_aborted');
      const isBlocked = errorMsg.includes('err_blocked_by_client') || errorMsg.includes('err_blocked_by_adminpolicy');
      const isBenign = isCancelled || isBlocked;
      const severity = isBenign ? 'medium' : 'high';

      anomalies.push({
        type: 'request-failure',
        severity,
        url: entry.url,
        method: entry.method || 'GET',
        error: entry.error,
        timestamp: entry.timestamp,
        category: isBenign ? (isCancelled ? 'cancelled' : 'blocked') : (isCors ? 'cors' : 'network'),
        description: isCancelled
          ? `请求被取消/中止（${entry.error}）— 导航取消或页面侧 abort，非代码缺陷`
          : isBlocked
            ? `请求被拦截（${entry.error}）— 被浏览器或其它扩展拦截，非代码缺陷`
            : isCors
              ? 'CORS 错误 — 浏览器拦截了跨域请求'
              : `请求失败: ${entry.error}`,
        suggestion: isCancelled || isBlocked
          ? '若该请求为预期行为可忽略；否则检查导航/abort 逻辑或拦截来源（其它扩展、浏览器策略）'
          : isCors
            ? '检查 manifest.json 中的 host_permissions 是否包含该域名'
            : '检查网络连接和目标服务器状态',
      });
    }

    // 检查请求头完整性
    // 规则表当前为空（见 checkRequiredHeaders 函数注释），missingHeaders 恒为 []，
    // 此分支现阶段不会产出任何异常；保留为调用方注入域名级头规则的消费落点
    // （code-review item 00cb5edb45b0）
    if (entry.type === 'request' && entry.url) {
      const missingHeaders = checkRequiredHeaders(entry.url, entry.headers);
      for (const mh of missingHeaders) {
        anomalies.push({
          type: 'missing-header',
          severity: mh.severity,
          url: entry.url,
          method: entry.method || 'GET',
          header: mh.header,
          timestamp: entry.timestamp,
          description: `缺少 ${mh.header} 请求头`,
          suggestion: mh.suggestion,
        });
      }
    }
  }

  return anomalies;
}

// ============================================================================
// 主逻辑
// ============================================================================

async function launchChromeExtension(distPath, opts = {}) {
  const {
    timeout = 60000,
    debug = false,
    headless = false,
  } = opts;

  const startTime = Date.now();
  const networkLog = [];

  // 解析 dist 路径为绝对路径
  const absoluteDist = path.resolve(distPath);

  // 验证 dist 目录存在
  if (!fs.existsSync(absoluteDist)) {
    // 提前返回与 catch 分支同一形态（补齐 extensionId/manifestPath/uiTests/
    // timedOut/summary，缺失形态置 null/空，code-review item 4daf35e9db41）：
    // 下游按头部契约统一 schema 读 result.summary/uiTests 时，早失败路径不再
    // 得到 undefined 产生第三种更瘦形态
    return {
      success: false,
      extensionLoaded: false,
      extensionId: null,
      manifestPath: null,
      networkLog: [],
      anomalies: [],
      uiTests: [],
      timedOut: false,
      duration: Date.now() - startTime,
      summary: buildSummary([]),
      error: `dist 目录不存在: ${absoluteDist}`,
    };
  }

  // 验证 manifest.json 存在
  const manifestPath = path.join(absoluteDist, 'manifest.json');
  if (!fs.existsSync(manifestPath)) {
    // 形态与 dist 缺失分支对齐（catch 分支同款 schema，manifestPath 缺失形态
    // 置 null，manifest 路径本身已在 error 文本中，code-review item 4daf35e9db41）
    return {
      success: false,
      extensionLoaded: false,
      extensionId: null,
      manifestPath: null,
      networkLog: [],
      anomalies: [],
      uiTests: [],
      timedOut: false,
      duration: Date.now() - startTime,
      summary: buildSummary([]),
      error: `manifest.json 不存在: ${manifestPath}`,
    };
  }

  // manifest.json 单次读取解析（code-review item 928cd2a4e0cf）：getExtensionId/
  // manifestOverridesNewtab/manifestParseError 原各持一份 readFileSync +
  // JSON.parse，成功路径一轮验证最多重复解析 3 次；入口存在性检查通过后解析
  // 一次，对象与错误信息下发各消费方。解析失败 manifest=null、manifestError
  // 记错误文本（与原 manifestParseError 的 catch 口径一致，manifestPath 存在
  // 性已在上分支校验，落到 catch 的必然是内容非法）。
  let manifest = null;
  let manifestError = null;
  try {
    manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf-8'));
  } catch (e) {
    manifestError = e.message || String(e);
  }

  // mkdtemp 生成含随机后缀的临时 profile 目录，避免 Date.now() 可预测命名在共享主机上的符号链接占位风险
  const userDataDir = fs.mkdtempSync('/tmp/fenix-ext-profile-');
  let browserContext = null;

  try {
    // 启动 Chromium 并加载扩展
    browserContext = await chromium.launchPersistentContext(userDataDir, {
      // [fenix-ignore:e6ec04e0f23d] 实测环境 Playwright（全局 1.59.1、tests/v2 1.62.1）均 ≥1.49，headless:true 默认即 new headless，可加载 MV3 扩展，旧 headless 前提不成立
      headless: headless,
      args: [
        `--disable-extensions-except=${absoluteDist}`,
        `--load-extension=${absoluteDist}`,
        // 验证机常以 root/容器身份运行，Chromium 在 root 下无法启用内核沙箱，故保留 --no-sandbox（仅加载本地 dist 扩展，验证场景风险可控）
        '--no-sandbox',
        '--disable-gpu',
        '--disable-dev-shm-usage',
      ],
      timeout: 30000, // 30s 启动超时
    });

    // ========================================================================
    // 网络日志收集
    // ========================================================================

    // 在 context 级设置网络监听 — 必须在任何等待/开页之前挂载，
    // 否则扩展初始加载窗口内的请求（最关键的外部 API 调用）会漏采。
    // Playwright 的 page 级事件不携带 MV3 service worker 发起的请求
    // （SW 请求只在 browserContext 上发出），而扩展后台抓取恰跑在 SW 里；
    // context 级同时覆盖所有页面与 SW，故不再另挂 page 级监听，避免同请求双计 anomalies
    setupNetworkLogging(browserContext, networkLog);

    // ========================================================================
    // Console 错误收集 — 与 networkLog 同一时序约束（code-review item 1d71de532203）
    // ========================================================================

    // console 错误监听必须在任何等待/开页之前挂载，否则扩展初始页（newtab 接管页）
    // 初始化窗口——下方 collectAndTest 睡眠 3 秒等扩展加载正是该窗口——内的控制台
    // 错误会漏采，测试 5 判「无控制台错误」假通过。监听统一挂到 context 上全部
    // 页面（含启动自带初始页，code-review item f566f47045b9）；consoleErrors 数组
    // 经参数传入 runUITests，测试 5 只读取累计结果
    const consoleErrors = [];
    const onConsoleError = msg => {
      if (msg.type() === 'error') {
        consoleErrors.push(msg.text());
      }
    };
    for (const p of browserContext.pages()) {
      p.on('console', onConsoleError);
    }
    // 此后（含 collectAndTest 的兜底页/newtabPage 与 UI 测试期间新开的页面）
    // 统一挂同一监听（code-review item 58f4e5c2bbc7）：'page' 事件只对新创建的
    // 页面触发，与上方既有页循环不重叠，不会重复挂载双计
    browserContext.on('page', p => p.on('console', onConsoleError));

    // ========================================================================
    // 网络采集 + UI 测试 — 受 --timeout 总预算约束，超时后提前收卷已有 networkLog
    // ========================================================================

    let timedOut = false;
    // 可取消睡眠（code-review item ddb452cde2a2）：超时收卷后 collectAndTest
    // 仍在后台挂起，其内部的裸 setTimeout 睡眠会让进程在结果已输出后继续
    // 空等至定时器到期（管道捕获 stdout 的调用方感知为 EOF 前空等）；登记到
    // pendingSleeps 后由超时收卷处统一清除，进程随结果输出自然退出。
    const pendingSleeps = new Set();
    const cancellableSleep = ms => new Promise(resolve => {
      const t = setTimeout(() => {
        pendingSleeps.delete(t);
        resolve();
      }, ms);
      pendingSleeps.add(t);
    });
    const collectAndTest = async () => {
      // 等待扩展加载 — 扩展接管 newtab 后会自动打开一个新标签页
      // 给扩展一些时间加载
      await cancellableSleep(3000);

      // 无已有页面时兜底开一页（网络监听挂于 context 级，开页时序不影响采集覆盖）
      const pages = browserContext.pages();
      if (pages.length === 0) {
        await browserContext.newPage();
      }

      // 打开新标签页 — 应该由扩展接管
      const newtabPage = await browserContext.newPage();
      // console 错误监听已在浏览器启动后立即挂到 context 级（覆盖扩展初始页
      // 加载窗口与全部既有页，新开页面经 'page' 事件同样被覆盖，见上方
      // Console 错误收集段，code-review item 1d71de532203），此处直接复用
      // 累计结果，不再重复挂载

      // 等待页面加载
      await newtabPage.waitForLoadState('domcontentloaded', { timeout: 15000 }).catch(() => {
        // 超时不算致命错误
      });

      // 等待一段时间让页面完成初始网络请求
      await cancellableSleep(5000);

      // ======================================================================
      // UI 交互测试
      // ======================================================================

      // manifest.json 解析失败（存在但内容非法）时 Chromium 不会加载扩展，
      // newtabPage 恒停留 about:blank：UI 判据会全部走 blankUnclaimed 降级 warn
      // 且 networkLog 为空无 anomaly，success 将乐观判 true（假通过）；把解析
      // 错误作为独立 UI 测试 error 传入，阻止 success 判 true
      //（code-review item 011fd29ae6e6）
      return runUITests(browserContext, newtabPage, consoleErrors, manifestOverridesNewtab(manifest), manifestError);
    };

    // 用剩余预算作总超时；超时后用已采集到的 networkLog 提前收卷
    const remaining = Math.max(0, timeout - (Date.now() - startTime));
    let timeoutTimer;
    const timeoutPromise = new Promise(resolve => {
      timeoutTimer = setTimeout(() => { timedOut = true; resolve(null); }, remaining);
    });

    // 超时收卷后 collectAndTest 仍在后台执行，finally 中 browserContext.close() 会使其内部
    // 未兜底的 await（如 newPage）以 Target closed 拒绝；附加 catch 分支吞掉迟到失败，
    // 避免 unhandledRejection 使进程崩溃（race 本身仍监听原 Promise，失败时照常进外层 catch）
    const collectPromise = collectAndTest();
    collectPromise.catch(() => {});
    let raced;
    // 定时器清理须走 finally：race 除超时落定外还可能以异常收尾（上方 Target
    // closed 拒绝先于 timeoutPromise 落定时，race 监听原 Promise 会直接 reject
    // 跳入外层 catch），若清理只在正常路径执行，异常路径会漏释放——已挂起的
    // timeoutTimer（最长 remaining，默认可达 60s）与 pendingSleeps 会让进程在
    // 结果 JSON 已输出后仍悬挂至定时器到期（code-review item 80c881768150）
    try {
      raced = await Promise.race([collectPromise, timeoutPromise]);
    } finally {
      clearTimeout(timeoutTimer);
      // 超时收卷后清除 collectAndTest 残留的睡眠定时器（code-review item
      // ddb452cde2a2）：挂起句柄会让进程在结果输出后延迟退出；被清除的睡眠
      // 永不再恢复，后台协程随 finally 的 browserContext.close() 以 Target
      // closed 拒绝收尾（已由 collectPromise.catch 吞掉，不产生 unhandledRejection）。
      for (const t of pendingSleeps) clearTimeout(t);
      pendingSleeps.clear();
    }
    const uiResults = raced === null ? [] : raced;

    // ========================================================================
    // 收集结果
    // ========================================================================

    const endTime = Date.now();
    const anomalies = detectAnomalies(networkLog);
    // 判定范围只含实际会产生的 severity（high）；'critical' 无任何产生来源，已移除死分支（code-review item 26d37b169a48）
    const hasCriticalAnomalies = anomalies.some(a => a.severity === 'high');

    // UI 测试 fail/error（面板未渲染、Console 报错等，与 buildSummary.uiTestFailures 同口径）
    // 纳入 success，防止页面功能全挂时仅凭网络无异常即假通过；超时收卷时 uiResults 为空不受影响
    const hasUiTestFailures = uiResults.some(t => t.status === 'fail' || t.status === 'error');

    const result = {
      // 超时收卷时 UI 段未经完整验证，无论 networkLog 是否非空都不判通过——含
      // 一条 UI 测试都未跑（完全未执行）与只完成部分用例（半程验证）两种形态，
      // 与 extensionLoaded=null 的不确定态语义对齐，防止下游只看 success 字段把
      // UI 功能未经验证的扩展当验证通过（零用例口径见 code-review item
      // e3c30d895e01；部分完成形态收敛为任意超时不判通过：code-review item
      // 28fb04531033）
      success: !hasCriticalAnomalies && !hasUiTestFailures && !timedOut,
      // 超时收卷且一条 UI 测试都未跑时，扩展加载未经任何验证，置 null 表示不确定而非乐观通过
      extensionLoaded: timedOut && uiResults.length === 0 ? null : true,
      extensionId: await getExtensionId(browserContext, manifest),
      manifestPath,
      userDataDir: debug ? userDataDir : null,
      networkLog,
      anomalies,
      uiTests: uiResults,
      timedOut,
      duration: endTime - startTime,
      summary: buildSummary(anomalies, uiResults),
    };

    return result;

  } catch (error) {
    const endTime = Date.now();
    const anomalies = detectAnomalies(networkLog);
    return {
      success: false,
      // 加载态区分（code-review item 46ca31b453cd）：浏览器尚未成功启动
      // （browserContext 未建立）才可断言未加载置 false；启动成功后才发生的
      // 采集/测试异常（newPage、页面求值等）时扩展可能已实际加载，按头部
      // 契约置 null（不确定态，非 false），下游统计不低估真实加载情况。
      extensionLoaded: browserContext ? null : false,
      extensionId: null,
      manifestPath,
      networkLog,
      anomalies,
      uiTests: [],
      timedOut: false,
      duration: endTime - startTime,
      summary: buildSummary(anomalies),
      error: error.message || String(error),
    };
  } finally {
    // 清理
    if (browserContext) {
      try {
        await browserContext.close();
      } catch (_) { /* ignore */ }
    }

    // 清理临时 profile（除非 debug 模式）
    if (!debug && fs.existsSync(userDataDir)) {
      try {
        fs.rmSync(userDataDir, { recursive: true, force: true });
      } catch (_) { /* ignore */ }
    }
  }
}

// ============================================================================
// 网络日志设置
// ============================================================================

// 敏感键名词表：认证/Cookie/令牌/密钥/凭据/口令/会话类，请求头与 URL 查询串脱敏共用同一口径
// （key 子串已覆盖 apikey/access_key，token 已覆盖 access_token；
//   pwd/pass/sig(nature)/jwt/sid 用字符类边界避免误伤 passenger/consider 等普通词形，
//   补齐外部 API 常见的 ?pass= / ?signature= / ?jwt= / ?sid= 等凭据参数名
//   ——code-review item 804c85c50519）
const SENSITIVE_KEY_PATTERN = /auth|cookie|token|key|secret|credential|password|passwd|session|(?:^|[^a-z0-9])(?:pwd|pass|sig(?:nature)?|jwt|sid)(?:[^a-z0-9]|$)/;

/**
 * 脱敏请求/响应头：保留键名，敏感键（认证/Cookie/密钥类）的值替换为固定占位符；
 * URL 形态的值（Referer/Origin 及 ws(s):// 地址等）额外过 sanitizeUrl 脱敏其查询串
 * networkLog 会随验证产物落盘（--output 文件或 stdout），不落盘密钥；
 * 头检测（checkRequiredHeaders）只判断键名存在性，脱敏不影响
 */
function sanitizeHeaders(headers) {
  if (!headers || typeof headers !== 'object') return headers;
  const sanitized = {};
  for (const [name, value] of Object.entries(headers)) {
    if (SENSITIVE_KEY_PATTERN.test(name.toLowerCase())) {
      sanitized[name] = '[REDACTED]';
    } else if (typeof value === 'string' && /^(https?|wss?):\/\//i.test(value)) {
      // 值本身是 URL 的头：其查询串可能携带 token/key 等敏感参数，
      // 与 sanitizeUrl 同口径脱敏后再落盘，避免经 networkLog 明文泄露（code-review item 1f3f7b7c7a29）；
      // 协议白名单与 isExternalUrl 对齐，WebSocket 地址（ws(s)://）的查询串同样脱敏
      // （code-review item eb3e1d1d682f）
      sanitized[name] = sanitizeUrl(value);
    } else {
      sanitized[name] = value;
    }
  }
  return sanitized;
}

/**
 * 脱敏 URL 查询串与 userinfo 凭据段：保留路径与非敏感参数，键名命中敏感词的参数值
 * 与 URL 自带的 userinfo 凭据（https://user:pass@host/ 形态）替换为占位符
 * 外部 API 常把凭据放在 query（如 ?key=...、?access_token=...），与请求头同口径在落盘前脱敏；
 * userinfo 凭据内嵌在 authority 段、不经过查询串键名匹配，须单独脱敏
 * （code-review item 0b12842a90f9）；
 * 解析失败时原样返回（采集侧 isExternalUrl 已按原始 URL 判定，脱敏不影响过滤结果）
 */
function sanitizeUrl(url) {
  if (!url || typeof url !== 'string') return url;
  let parsed;
  try {
    parsed = new URL(url);
  } catch {
    return url;
  }
  // userinfo 凭据（https://token@api.example.com/ 的 Basic 凭据等）在 authority 段，
  // SENSITIVE_KEY_PATTERN 只覆盖查询串键名与请求头名，不单独脱敏会明文落盘
  // （code-review item 0b12842a90f9）；仅替换非空字段，保持「只有 username」形态不引入假冒号。
  // 改写落在 parsed 上：下方各提前返回分支凡发生过改写必须用 parsed.toString() 重新序列化，
  // 无 userinfo 的 URL 仍返回原始字符串（行为不变）；序列化时 userinfo 段按 URL 规范
  // 百分号编码，占位符落盘形态为 %5BREDACTED%5D，与查询串/请求头的 [REDACTED] 同口径
  const hadUserinfo = Boolean(parsed.username || parsed.password);
  if (hadUserinfo) {
    if (parsed.username) parsed.username = '[REDACTED]';
    if (parsed.password) parsed.password = '[REDACTED]';
  }
  if (!parsed.search) return hadUserinfo ? parsed.toString() : url;
  const params = new URLSearchParams(parsed.search);
  // 同名多值参数（如 ?a=1&a=2）会让 keys() 迭代出重复键名，若对命中键用 set（先删后插）
  // 会把多值折叠成单值，脱敏后落盘的 URL 丢失参数个数信息，排查网关行为时误读请求形态
  // （code-review item 8b0227b84e1d）。故先收集命中键集合，再重建查询串：
  // 非命中键逐值原样 append 复制，命中键按原值个数逐个 append 占位符，保持多值结构
  const redactedKeys = new Set();
  for (const name of params.keys()) {
    if (SENSITIVE_KEY_PATTERN.test(name.toLowerCase())) redactedKeys.add(name);
  }
  if (redactedKeys.size === 0) return hadUserinfo ? parsed.toString() : url;
  const rebuilt = new URLSearchParams();
  // entries() 按原查询串出现序逐对迭代：命中键的每个原值位置 append 占位符、
  // 非命中键原值原样 append——同名多值个数与跨键交错顺序（?a=1&b=2&a=3）均原样保留
  for (const [name, value] of params.entries()) {
    rebuilt.append(name, redactedKeys.has(name) ? '[REDACTED]' : value);
  }
  parsed.search = rebuilt.toString();
  return parsed.toString();
}

/**
 * 在 BrowserContext 级挂载 request/response/requestfailed 监听：
 * page 级事件收不到 MV3 service worker 发起的请求（扩展后台轮询/刷新恰跑在 SW 里），
 * 漏采会使 hasCriticalAnomalies 对后台网络行为失明；context 级事件覆盖全部页面与 SW。
 */
function setupNetworkLogging(context, networkLog) {
  context.on('request', (req) => {
    if (isExternalUrl(req.url())) {
      networkLog.push({
        type: 'request',
        url: sanitizeUrl(req.url()),
        method: req.method(),
        headers: sanitizeHeaders(req.headers()),
        timestamp: Date.now(),
      });
    }
  });

  context.on('response', (res) => {
    if (isExternalUrl(res.url())) {
      networkLog.push({
        type: 'response',
        url: sanitizeUrl(res.url()),
        // 直接从 response 关联的 request 对象取 method：同 URL 并发时按 url 扫描会取错条目，且长采集下为 O(n^2)
        method: res.request().method() || 'GET',
        status: res.status(),
        statusText: res.statusText(),
        headers: sanitizeHeaders(res.headers()),
        timestamp: Date.now(),
      });
    }
  });

  context.on('requestfailed', (req) => {
    if (isExternalUrl(req.url())) {
      networkLog.push({
        type: 'failure',
        url: sanitizeUrl(req.url()),
        method: req.method(),
        error: req.failure()?.errorText || 'Unknown error',
        timestamp: Date.now(),
      });
    }
  });
}

// ============================================================================
// 扩展 ID 获取
// ============================================================================

async function getExtensionId(context, manifest) {
  try {
    const extName = manifest?.name || 'unknown';

    // 尝试从 service worker 获取扩展 ID
    const workers = context.serviceWorkers();
    if (workers.length > 0) {
      const swUrl = workers[0].url();
      const match = swUrl.match(/chrome-extension:\/\/([^/]+)\//);
      if (match) return match[1];
    }

    // 回退：从 background pages 获取
    const bgPages = context.backgroundPages();
    if (bgPages.length > 0) {
      const bgUrl = bgPages[0].url();
      const match = bgUrl.match(/chrome-extension:\/\/([^/]+)\//);
      if (match) return match[1];
    }

    return `unknown (${extName})`;
  } catch {
    return 'unknown';
  }
}

// ============================================================================
// UI 交互测试
// ============================================================================

// manifest 是否声明接管 newtab（chrome_url_overrides.newtab）。不接管 newtab 的
// 扩展形态（popup/选项页等）下 newtabPage 恒停留 about:blank 空页，依赖页面内容
// 的 UI 判据在此形态不适用（code-review item 76c6793dbf48）
function manifestOverridesNewtab(manifest) {
  // manifest 为 null（入口单次解析失败）时按未接管 newtab 处理（与原 catch
  // 回退 false 同向）：解析失败形态下 Chromium 不会加载扩展，UI 判据本就
  // 依赖 manifestError 独立拦截 success
  return Boolean(manifest?.chrome_url_overrides?.newtab);
}

async function runUITests(context, page, consoleErrors = [], overridesNewtab = false, manifestError = null) {
  const results = [];

  // manifest.json 解析失败先行计入 error（'error' 进 hasUiTestFailures 阻止
  // success 判 true）：该形态下扩展未被 Chromium 加载，后续用例即使全部降级
  // warn 也不代表构建产物完好（code-review item 011fd29ae6e6）
  if (manifestError) {
    results.push({
      test: 'manifest.json 解析',
      status: 'error',
      detail: `manifest.json 解析失败，Chromium 不会加载该扩展: ${manifestError}`,
    });
  }

  // about:blank 无内容形态统一降级（code-review item 76c6793dbf48）：扩展未声明
  // 接管 newtab 且 newtabPage 仍停留 about:blank 时，页面无内容属形态预期而非加载
  // 失败，测试 1/2/4 的 fail 分支统一落 warn 并标注形态局限（不进 hasUiTestFailures，
  // 同测试 1 的「不作为失败依据」口径，否则单用例放宽被其余用例的 fail 抵消、
  // success 判定依旧恒 false）；已声明接管但页面仍空白则不降级，真加载失败照常 fail。
  const blankUnclaimed = !overridesNewtab && page.url() === 'about:blank';

  try {
    // 测试 1: 页面标题
    // 裸 title 判定对不接管 newtab 的扩展形态（popup/选项页等）恒以 about:blank
    // 空标题 fail，网络与功能证据再好也判失败（code-review item c53d2943201d）。
    // 复用测试 2 的替代命中面：title 为空但页面已有实质内容（URL 非 about:blank
    // 或元素/shadow root/文本非零）时降级为 warn（不进 hasUiTestFailures/uiTestFailures，
    // 同口径见测试 3），detail 标注启发式局限；title 为空且 about:blank 无内容
    // 仍 fail（真加载失败不放松），但扩展未声明接管 newtab（popup/选项页形态，
    // 见 blankUnclaimed）时统一降级 warn——该形态下 newtab 页无内容属预期，
    // 不作为失败依据（code-review item 76c6793dbf48）。
    try {
      const title = await page.title();
      if (title) {
        results.push({ test: '页面加载', status: 'pass', detail: `页面标题: ${title}` });
      } else {
        const alt = await page.evaluate(() => {
          let shadowRoots = 0;
          for (const el of document.querySelectorAll('*')) {
            if (el.shadowRoot) shadowRoots++;
          }
          const body = document.body;
          const textLen = body && body.textContent ? body.textContent.trim().length : 0;
          return {
            isBlank: location.href === 'about:blank',
            shadowRoots,
            elementCount: document.querySelectorAll('body *').length,
            textLen,
          };
        });
        if (!alt.isBlank || alt.elementCount > 0 || alt.shadowRoots > 0 || alt.textLen > 0) {
          results.push({
            test: '页面加载',
            status: 'warn',
            detail: `页面无标题，但页面已有实质内容（URL ${alt.isBlank ? '仍为 about:blank' : '非 about:blank'}、元素 ${alt.elementCount} 个、shadow root ${alt.shadowRoots} 个、文本 ${alt.textLen} 字符）；标题判据对不接管 newtab 的扩展形态（popup/选项页）不适用，不作为失败依据`,
          });
        } else if (blankUnclaimed) {
          results.push({
            test: '页面加载',
            status: 'warn',
            detail: '页面无标题且停留 about:blank 空页；扩展未声明接管 newtab（popup/选项页形态），newtab 页无内容属形态预期，不作为失败依据',
          });
        } else {
          results.push({
            test: '页面加载',
            status: 'fail',
            detail: '页面无标题且无实质内容（about:blank 空页，页面疑似未加载）',
          });
        }
      }
    } catch (e) {
      results.push({ test: '页面加载', status: 'error', detail: e.message });
    }

    // 测试 2: 面板渲染
    // panel/widget 类名选择器是 stock-panel 时代沿用的启发式：以 shadow DOM、canvas 或
    // 无此类命名的 UI 形态（列表页、全屏 newtab 等）承载功能的扩展会命中 0 而恒 fail，
    // 给功能完好的扩展假阴性结论。主选择器未命中时改查替代命中面（页面实质内容：
    // 元素数、shadow root、文本量），仍未命中才 fail，且 detail 标注启发式局限，
    // 供上游区分真缺陷与 UI 形态不匹配（code-review item d731fddbf7c3）
    try {
      const panels = await page.$$('[class*="panel"], [class*="widget"], [data-panel]');
      if (panels.length > 0) {
        results.push({
          test: '面板渲染',
          status: 'pass',
          detail: `发现 ${panels.length} 个面板`,
        });
      } else {
        const alt = await page.evaluate(() => {
          let shadowRoots = 0;
          for (const el of document.querySelectorAll('*')) {
            if (el.shadowRoot) shadowRoots++;
          }
          const body = document.body;
          const textLen = body && body.textContent ? body.textContent.trim().length : 0;
          return {
            shadowRoots,
            elementCount: document.querySelectorAll('body *').length,
            textLen,
          };
        });
        if (alt.elementCount > 0 || alt.shadowRoots > 0 || alt.textLen > 0) {
          results.push({
            test: '面板渲染',
            status: 'pass',
            detail: `未命中 panel/widget 类名启发式，但页面已有实质内容（元素 ${alt.elementCount} 个、shadow root ${alt.shadowRoots} 个、文本 ${alt.textLen} 字符）`,
          });
        } else if (blankUnclaimed) {
          results.push({
            test: '面板渲染',
            status: 'warn',
            detail: '未命中 panel/widget 类名启发式且页面无实质内容（about:blank 空页）；扩展未声明接管 newtab（popup/选项页形态），newtab 页本就无内容，不作为失败依据',
          });
        } else {
          results.push({
            test: '面板渲染',
            status: 'fail',
            detail: '未发现面板元素（panel/widget 类名启发式未命中且页面无实质内容；可能为 UI 形态不匹配，也可能确实渲染失败）',
          });
        }
      }
    } catch (e) {
      results.push({ test: '面板渲染', status: 'error', detail: e.message });
    }

    // 测试 3: 按钮可见性（仅检测可见性，未实际点击，避免测试产生副作用）
    try {
      const buttons = await page.$$('button');
      const sampledButtons = buttons.slice(0, 10);
      let clickableCount = 0;
      for (const btn of sampledButtons) {
        const isVisible = await btn.isVisible();
        if (isVisible) clickableCount++;
      }
      results.push({
        test: '按钮可见性',
        // 有按钮但 0 个可见（渲染失败、display:none 等）时降为 warn：只看 buttons.length
        // 会把整页按钮全隐藏的渲染故障判 pass（code-review item e20468598ece），与用例名
        // 「可见性」判据语义对齐；同其余 warn 分支口径不进 hasUiTestFailures/uiTestFailures
        status: buttons.length > 0 && clickableCount > 0 ? 'pass' : 'warn',
        detail: buttons.length > 0
          ? `${buttons.length} 个按钮 (抽查前 ${sampledButtons.length} 个，其中 ${clickableCount} 个可见；仅检测可见性，未点击${clickableCount === 0 ? `；抽查的前 ${sampledButtons.length} 个全部不可见，可能渲染失败` : ''})`
          : '未发现按钮',
      });
    } catch (e) {
      results.push({ test: '按钮可见性', status: 'error', detail: e.message });
    }

    // 测试 4: localStorage 可用
    try {
      const hasStorage = await page.evaluate(() => {
        try {
          localStorage.setItem('__fenix_test__', '1');
          const val = localStorage.getItem('__fenix_test__');
          localStorage.removeItem('__fenix_test__');
          return val === '1';
        } catch {
          return false;
        }
      });
      if (hasStorage) {
        results.push({
          test: 'localStorage',
          status: 'pass',
          detail: 'localStorage 可用',
        });
      } else if (blankUnclaimed) {
        // about:blank 无有效 origin，localStorage 访问被浏览器拒绝（SecurityError 被
        // evaluate 内部 catch 成 false）属形态预期，不作为失败依据（code-review item 76c6793dbf48）
        results.push({
          test: 'localStorage',
          status: 'warn',
          detail: 'localStorage 不可用（about:blank 无有效 origin）；扩展未声明接管 newtab（popup/选项页形态），该判据在此形态不适用，不作为失败依据',
        });
      } else {
        results.push({
          test: 'localStorage',
          status: 'fail',
          detail: 'localStorage 不可用',
        });
      }
    } catch (e) {
      results.push({ test: 'localStorage', status: 'error', detail: e.message });
    }

    // 测试 5: Console 错误检查 — consoleErrors 自浏览器启动即挂监听累计
    // （含扩展初始页加载窗口），此处只读取
    try {
      results.push({
        test: 'Console 错误',
        status: consoleErrors.length === 0 ? 'pass' : 'fail',
        detail: consoleErrors.length === 0
          ? '无控制台错误'
          : `${consoleErrors.length} 个错误: ${consoleErrors.slice(0, 3).join('; ')}`,
      });
    } catch (e) {
      results.push({ test: 'Console 错误', status: 'error', detail: e.message });
    }

  } catch (e) {
    results.push({ test: 'UI 测试', status: 'error', detail: e.message });
  }

  return results;
}

// ============================================================================
// 结果汇总
// ============================================================================

function buildSummary(anomalies, uiTests = []) {
  // codeDefects 与 success 判定同口径：只计 high（即 hasCriticalAnomalies 的判定范围）
  const codeAnomalies = anomalies.filter(a => a.severity === 'high');
  // warning 级问题单列，不混入 codeDefects。当前唯一产生源 missing-header 依赖
  // checkRequiredHeaders 的规则表（现为空，见其函数注释），故 warnings 现阶段恒 0；
  // medium（HTTP 404，以及取消/拦截类请求失败，见 detectAnomalies）异常不入任何分档，
  // 仅计入 totalAnomalies，分档之和可与 totalAnomalies 不一致（预期口径，needsAttention
  // 与 success 判定不依赖分档）
  const warningAnomalies = anomalies.filter(a => a.severity === 'warning');
  const serviceAnomalies = anomalies.filter(a => a.severity === 'external-service');
  const uiFailures = uiTests.filter(t => t.status === 'fail' || t.status === 'error');

  return {
    totalAnomalies: anomalies.length,
    codeDefects: codeAnomalies.length,
    warnings: warningAnomalies.length,
    externalServiceIssues: serviceAnomalies.length,
    uiTestFailures: uiFailures.length,
    uiTestTotal: uiTests.length,
    // needsAttention 保持原口径：所有非 external-service 异常或 UI 失败都提示关注
    needsAttention: anomalies.some(a => a.severity !== 'external-service') || uiFailures.length > 0,
  };
}

// ============================================================================
// Tier 2 触发条件检测
// ============================================================================

/**
 * 检测 SPEC 是否需要 Tier 2 验证
 * @param {string} specDir - SPEC 目录路径 (如 spec/changes/stock-panel/)
 * @param {string} projectRoot - 项目根目录
 * @param {string|null} [distManifestPath=null] - 构建产物 manifest 首选探测位
 *   （由调用方 --dist-path 解析得出，与 launch 侧加载的扩展目录同源）；
 *   缺省时回退 <projectRoot>/dist/manifest.json 旧口径
 * @returns {{ triggered: boolean, reasons: string[] }}
 */
export function detectTier2Trigger(specDir, projectRoot, distManifestPath = null) {
  const reasons = [];

  // specDir 归一化为绝对路径：相对路径以 projectRoot 为基准解析（与本函数内 src/、dist
  // 的查找基准一致）。若按进程 cwd 解析，调用方 cwd 与项目根不一致时 .spec.yaml 查找会
  // 静默 miss，requiresTier2 手动标记失效致 Tier 2 验证被静默跳过（code-review item
  // 046316689e6c）；cwd==projectRoot 时解析结果与原行为一致
  specDir = path.isAbsolute(specDir) ? specDir : path.resolve(projectRoot, specDir);

  // 1. 检查 .spec.yaml 中的 requiresTier2 标记
  const specYamlPath = path.join(specDir, '.spec.yaml');
  if (fs.existsSync(specYamlPath)) {
    try {
      const content = fs.readFileSync(specYamlPath, 'utf-8');
      if (/requiresTier2:\s*true/.test(content)) {
        reasons.push('manual: .spec.yaml requiresTier2=true');
      }
    } catch (_) { /* ignore */ }
  }

  // 2. 检查 src/ 中是否有 fetch() 调用
  const srcDir = path.join(projectRoot, 'src');
  if (fs.existsSync(srcDir)) {
    try {
      // 使用 grep 搜索 fetch( 调用（排除 node_modules 目录；代码注释行不排除，接受该误报口径）
      // 数组形式绕开 shell，避免含空格/元字符的路径被拆词或注入
      const result = execFileSync(
        'grep',
        // POSIX ERE 写法（[[:space:]] 而非 GNU 扩展 \s），BSD/macOS grep 下同样生效；
        // 与原 BRE fetch\s*( 在 GNU grep 下匹配行为等价
        ['-rl', '-E', 'fetch[[:space:]]*\\(', srcDir, '--include=*.ts', '--include=*.tsx', '--include=*.js', '--include=*.jsx', '--exclude-dir=node_modules'],
        { encoding: 'utf-8', timeout: 5000 }
      ).trim();
      if (result) {
        const files = result.split('\n').filter(Boolean);
        reasons.push(`fetch: 在 ${files.length} 个文件中发现 fetch() 调用`);
      }
    } catch (err) {
      // grep 无匹配时以退出码 1 正常结束，而 execFileSync 对非零退出码抛 Error：
      // status===1 是「src/ 存在但确认无 fetch 调用」的正常结论而非探测失败，
      // 等同 result 为空的正常路径，静默不触发（code-review item 8965f8c1c42c）。
      // 其余情况——src 较大超 5s 超时、命中行超默认 1MB maxBuffer、运行环境无
      // grep 二进制 ENOENT、grep 自身错误 exit 2 或被信号终止（status 为 2 或
      // null/undefined，旧版 Node 可能无 status）——才是真实探测失败，不静默吞掉：
      // fetch 是 Tier 2 触发条件之一，静默失效会让仅靠该信号触发的 SPEC 判
      // triggered=false、Tier 2 验证被无声跳过且日志无任何线索可查
      // （code-review item 153a5e6e69a0）。按保守方向（多验不漏验，同
      // checkManifestHostPermissions 口径）附一条降级理由计入触发，--detect
      // 输出中可见该信号未参与判定
      if (err.status !== 1) {
        reasons.push(`fetch: 信号探测失败（${err.message || err}），该信号未参与判定，按保守方向计入触发`);
      }
    }
  }

  // 3. 检查 manifest.json 中的 host_permissions
  // 首选探测位取调用方 --dist-path 解析出的 manifest（与 launch 侧加载的扩展目录同源）：
  // --dist-path 指向非 dist 命名目录（如 ./build）时，<root>/dist/manifest.json 不存在，
  // 下方 altPaths（根目录、public/）也都不命中，host_permissions 信号会静默失效，
  // Tier 2 可能因缺该信号而 triggered=false、验证被跳过（code-review item 7507866cc878）
  const manifestPath = distManifestPath || path.join(projectRoot, 'dist', 'manifest.json');
  if (!fs.existsSync(manifestPath)) {
    // 兼容回退：项目根目录与 public/ 下的 manifest
    const altPaths = [
      path.join(projectRoot, 'manifest.json'),
      path.join(projectRoot, 'public', 'manifest.json'),
    ];
    for (const p of altPaths) {
      if (fs.existsSync(p)) {
        checkManifestHostPermissions(p, reasons);
        break;
      }
    }
  } else {
    checkManifestHostPermissions(manifestPath, reasons);
  }

  return {
    triggered: reasons.length > 0,
    reasons,
  };
}

function checkManifestHostPermissions(manifestPath, reasons) {
  try {
    const manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf-8'));
    const hostPermissions = manifest.host_permissions || [];
    // 过滤掉通配符域名（如 <all_urls>），只检查具体的外部域名；
    // 回环豁免与采集侧 isLocalHostname 收敛为同一口径（code-review item
    // 5f5e0e726788）：解析 match pattern 的 host 段（scheme://host/path，去端口）
    // 后判定，避免 http://127.0.0.1/*、http://[::1]/* 这类纯本机权限被判为外部域名
    const externalHosts = hostPermissions.filter(h => {
      if (!h.includes('://') || h.includes('<all_urls>')) return false;
      // 非 http(s)/ws(s) scheme（file:、chrome-extension:、urn: 等）不指向外部域名；
      // scheme 为 * 的 match pattern（*://host/path，等价 http/https）仍按域名判定
      const scheme = h.split('://')[0].toLowerCase();
      if (scheme !== '*' && !/^(https?|wss?)$/.test(scheme)) return false;
      let host = (h.split('://')[1] || '').split('/')[0];
      if (host.startsWith('[')) {
        // [::1]:8080 形态取方括号内主机（isLocalHostname 自行去括号归一化）
        const end = host.indexOf(']');
        if (end >= 0) host = host.slice(0, end + 1);
      } else if (host.includes(':')) {
        // 普通主机去端口后再判定（localhost:8080、127.0.0.1:9944 等）
        host = host.slice(0, host.lastIndexOf(':'));
      }
      // 通配 host 段（file:///*、http://*/*、*://*/* 解析出的 *）不指向具体外部域名，
      // 显式排除，避免纯本地文件类扩展被落进 Tier 2 触发理由；*.example.com 等
      // 子域通配仍计为外部域名（方向保守，多验不漏验）
      if (host === '*') return false;
      return host.length > 0 && !isLocalHostname(host);
    });
    if (externalHosts.length > 0) {
      reasons.push(`host_permissions: ${externalHosts.join(', ')}`);
    }
  } catch (_) { /* ignore */ }
}

// ============================================================================
// 入口
// ============================================================================

async function main() {
  const opts = parseArgs();

  // 处理特殊命令（--detect 已在 parseArgs 注册并完成缺值校验，specDir 取自 opts.detect）
  if (opts.detect) {
    const absoluteDist = opts.distPath ? path.resolve(opts.distPath) : null;
    const projectRoot = absoluteDist ? path.dirname(absoluteDist) : process.cwd();
    // manifest 首选探测位与 launch 侧加载的扩展目录同源（同用 path.resolve(distPath) 解析）
    const result = detectTier2Trigger(
      opts.detect,
      projectRoot,
      absoluteDist ? path.join(absoluteDist, 'manifest.json') : null
    );
    console.log(JSON.stringify(result, null, 2));
    return;
  }

  const result = await launchChromeExtension(opts.distPath, opts);

  // 输出
  const jsonOutput = JSON.stringify(result, null, 2);
  if (opts.output) {
    const outputPath = path.resolve(opts.output);
    const outputDir = path.dirname(outputPath);
    try {
      if (!fs.existsSync(outputDir)) {
        fs.mkdirSync(outputDir, { recursive: true });
      }
      fs.writeFileSync(outputPath, jsonOutput, 'utf-8');
      console.log(`结果已写入: ${outputPath}`);
    } catch (err) {
      // 写盘失败（目录只读、磁盘满、权限不足等）不丢弃本轮采集证据：
      // 此时浏览器验证已完整跑完，回退 stdout 输出完整 result JSON 并在
      // stderr 提示回退原因，避免整轮重跑（code-review item 28c438924c1e）
      console.error(`写盘失败已回退 stdout 输出（${outputPath}）: ${err.message || err}`);
      console.log(jsonOutput);
    }
  } else {
    console.log(jsonOutput);
  }

  // 用 process.exitCode 而非 process.exit：stdout 为管道时写入是异步的，process.exit
  // 不等待待写缓冲排空即终止进程，大体积 JSON（含 networkLog）可能被截断致下游解析失败；
  // 设 exitCode 让进程自然排空缓冲后退出，退出码语义不变（--output 落盘分支是同步写入，不受影响）
  process.exitCode = result.success ? 0 : 1;
}

// 直接运行时执行 main（realpath 对比，兼容经改名软链调用）
let isMainModule = false;
if (process.argv[1]) {
  try {
    isMainModule = fs.realpathSync(process.argv[1]) === fs.realpathSync(__filename);
  } catch {
    isMainModule = false;
  }
}

if (isMainModule) {
  main().catch(err => {
    console.error(JSON.stringify({
      success: false,
      extensionLoaded: false,
      networkLog: [],
      anomalies: [],
      duration: 0,
      error: err.message || String(err),
    }, null, 2));
    // 与正常路径同口径（code-review item 3b5b28e0c649）：stderr 在 Windows
    // 管道等场景写入也是异步的，process.exit 可能截断上方错误 JSON；设
    // exitCode 自然排空缓冲后退出，退出码语义不变。
    process.exitCode = 1;
  });
}
