/**
 * version.ts — Bundle dsh 运行时兼容下限（2026-11-26 用户指令：钉扎改下限制）。
 *
 * 语义：**只拒下限之下**——等于下限或更高（含更高 rc 与正式版）一律接手；
 * 与 dsh_adapter 侧 DSH_MIN_VERSION（core/agent_runner/harness/dsh_adapter.py）
 * 同一下限口径，双侧漂移由测试钉住（见 dsh-bundle/tests/version.test.ts）。
 *
 * 双层防线：
 * 1. package.json peerDependencies `>=<下限>` —— dsh 的 bundle 兼容检查
 *    （dsh-app-boot evaluatePluginCompatibility）在安装期拒绝低于下限的宿主；
 * 2. 本模块的 assertDshCompatible 在插件 apply 内再校验一次运行时版本 ——
 *    低于下限抛错即 fenix-model-config fiber 失败 → 依赖链上的 headless-runner
 *    （required 条目）一起失败 → StartupError exit 1（对「peer 检查被豁免/绕过」
 *    的场景兜底）。
 *
 * 历史注记：add-fenix-dsh-bundle 最初为逐字精确钉扎（=0.2.2-rc.1）；实测 dsh
 * rc 线迭代快（rc.1 之后即有 rc.5），精确钉扎导致每次 dsh 升级都全链拒绝，
 * 2026-11-26 起改为下限制（升级仍走独立 SPEC 评估，但运行时不逐字拒新）。
 */

import { getDshRuntimeVersion } from "@deepseek-ai/dsh-app-boot";

/** 最低兼容的 dsh 运行时版本（peerDependencies `>=` 该值；下限及以上一律接手）。 */
export const MIN_DSH_VERSION = "0.2.2-rc.1";

/**
 * semver 前序比较（含 `-` 预发布段；遵循 semver：同主.min.patch 下正式版 >
 * 预发布，预发布段按 `.` 分段比较——纯数字段按数值、其余按 ASCII，数值段 <
 * 字符串段，前缀全等时字段多者 > 字段少者）。返回负数/0/正数。
 *
 * 预发布段解析按 semver 规则放宽，不再仅认 `X.Y.Z-rc.N`；build 元数据
 * （`+` 后缀）按 semver 不参与优先级比较、先剥离。放宽依据：本函数被
 * assertDshCompatible 用于校验运行时当前版本，dsh 预发布命名一旦变化（如
 * `0.3.0-beta.1`、`+build` 后缀）即落入旧词表之外，会把「高于下限但形态新」
 * 的运行时按解析失败 fail-fast 拒绝，熔断装配链（fenix-model-config fiber
 * 连带 required 依赖链 exit 1），与模块头「只拒下限之下、更高一律接手」的
 * 对外契约相悖。放宽后语义仍是只拒下限之下；彻底非版本号的垃圾输入（如
 * `latest`、缺段）保持解析失败抛错的 fail-fast 语义不变。
 */
export function compareDshVersion(a: string, b: string): number {
  // 预发布段：null = 正式版（无 `-` 段）；元素为数值段（纯数字）或字符串段
  type Pre = readonly (number | string)[] | null;
  const parse = (v: string) => {
    // build 元数据（`+` 后缀）按 semver 不参与优先级比较，先剥离
    const stripped = v.replace(/\+.*$/, "");
    const dash = stripped.indexOf("-");
    const core = dash === -1 ? stripped : stripped.slice(0, dash);
    const m = /^(\d+)\.(\d+)\.(\d+)$/.exec(core);
    if (!m) throw new Error(`无法解析的 dsh 版本号形态：${v}`);
    return {
      triple: [Number(m[1]), Number(m[2]), Number(m[3])] as const,
      pre:
        dash === -1
          ? null
          : stripped
              .slice(dash + 1)
              .split(".")
              .map((id) => (/^\d+$/.test(id) ? Number(id) : id)),
    };
  };
  // 单个预发布标识符比较（semver §11.4）：数值段按数值、字符串段按 ASCII、
  // 数值段 < 字符串段
  const cmpId = (x: number | string, y: number | string): number => {
    if (typeof x === "number" && typeof y === "number") {
      return x === y ? 0 : x < y ? -1 : 1;
    }
    if (typeof x === "string" && typeof y === "string") {
      return x === y ? 0 : x < y ? -1 : 1;
    }
    return typeof x === "number" ? -1 : 1;
  };
  // 预发布段整体比较：正式版（null）> 任意预发布；前缀全等时字段多者 > 少者
  // （纯结构化比较，无相减路径，不存在 NaN 风险）
  const cmpPre = (x: Pre, y: Pre): number => {
    if (x === null || y === null) return (x === null ? 1 : 0) - (y === null ? 1 : 0);
    for (let i = 0; i < Math.max(x.length, y.length); i++) {
      const xi = x[i];
      const yi = y[i];
      if (xi === undefined || yi === undefined) {
        return (xi === undefined ? 0 : 1) - (yi === undefined ? 0 : 1);
      }
      const c = cmpId(xi, yi);
      if (c !== 0) return c;
    }
    return 0;
  };
  const pa = parse(a);
  const pb = parse(b);
  for (let i = 0; i < 3; i++) {
    if (pa.triple[i] !== pb.triple[i]) return pa.triple[i] - pb.triple[i];
  }
  // 三段一致：按 semver 预发布规则分出高下
  return cmpPre(pa.pre, pb.pre);
}

/**
 * 断言当前 dsh 运行时版本不低于兼容下限；低于下限抛明确版本错误（fail-fast，
 * 不静默降级）。等于下限或更高（含更高 rc 与正式版）通过并返回当前版本。
 *
 * 运行时版本读取本身抛错（如宿主 API 变更）时同样 fail-fast，但错误信息
 * 会带上期望下限，便于排障时定位到本 Bundle 的版本防线。
 */
export function assertDshCompatible(runtimeVersion?: string): string {
  const current = runtimeVersion ?? readDshRuntimeVersion();
  if (compareDshVersion(current, MIN_DSH_VERSION) < 0) {
    throw new Error(
      `fenix-dsh-bundle 版本下限不满足：要求 dsh >= ${MIN_DSH_VERSION}，当前运行时 ${current}。` +
        `请升级 dsh 至下限及以上（下限之上含更高 rc 与正式版均接手），或走独立 SPEC 降级适配（不静默降级）。`,
    );
  }
  return current;
}

/** 读取 dsh 运行时版本；宿主 API 抛错时转译为带期望下限的明确错误。 */
function readDshRuntimeVersion(): string {
  try {
    return getDshRuntimeVersion();
  } catch (error) {
    const reason = error instanceof Error ? error.message : String(error);
    throw new Error(
      `fenix-dsh-bundle 版本下限防线无法读取 dsh 运行时版本（期望下限 ${MIN_DSH_VERSION}）：${reason}`,
    );
  }
}
