/**
 * modelConfig.ts — 模型显式配置契约（OpenAI 兼容端点三要素）。
 *
 * 设计决策 4：模型配置采用「配置文件渲染」而非 env 传递——SPEC-3 的 dsh_adapter
 * 把 Fenix Harness provider 链（name/baseurl/apikey/model）渲染为本插件 config 的 model
 * 段；本插件启动时按形态划界处置（add-dispatch-precheck-true-fallback D1，
 * 2026-11-08 用户裁定 dsh+fenix 走真对称回落）：
 * - config.model 整体缺席（键不存在 / 无 config）→ 回落形态（mode: "fallback"），
 *   agent-default-model 由 dsh-base 原生行（本 bundle 零触碰）以 dsh 自身配置
 *   供数（真对称回落，零硬编码），插件跳过显式覆盖并 WARN 留痕；
 * - config.model 在场但残缺（null/空串/缺要素对象）→ 保持「模型未显式配置」
 *   fail-fast（笔误防护，承袭 narrative 网关别名事故：部分链不是回落理由）。
 *
 * 渲染产物：
 * - providers —— 挂到 dsh-base 的 llm-pi-ai 条目 config.providers
 *   （OpenAI 兼容端点：api=openai-completions + baseURL + apiKeyEnv + models 目录；
 *   回落形态插值 undefined → schema 缺省 {}，dsh 零路由的原生休眠形态）；
 * - provider / model —— 显式链形态由 spawn 侧 --patch 渲染为 agent-default-model
 *   的 config 覆盖（dsh_adapter.render_model_patch_yaml 静态渲染，应用序最后），
 *   本 bundle 不再触碰 agent-default-model 行（机理注记见 cordis.patch.yml：
 *   disabled !!js 求值先于 inject 服务绑定，形态分流不可放在 disabled 表达式上）。
 *
 * fail-fast 通道：残缺形态校验失败在本插件 apply 内抛错 → fenixModelConfig
 * 服务缺失 → 依赖它的 llm-pi-ai / headless-runner（dsh required 启动条目，
 * cordis.patch.yml 已追加注入）一起失败 → StartupError exit 1。回落形态服务
 * 恒提供（headless-runner 正常激活），agentDefaultModel 由 dsh-base 原生行
 * 两形态常开供数。
 *
 * 纯逻辑（校验与渲染段构造）与 dsh 装配分离：单测零 dsh 依赖。
 */

import { assertDshCompatible } from "./version.ts";

// ── 纯逻辑：三要素校验与渲染 ───────────────────────────────────────────────

/** SPEC-3 渲染的模型配置段（Fenix Harness provider 链的 dsh 投影）。 */
export interface FenixModelSegment {
  /** provider 路由名（Fenix Harness provider 链 name）。 */
  provider: string;
  /** OpenAI 兼容端点根（如 http://127.0.0.1:18787/v1）。 */
  baseURL: string;
  /** 携带 API key 的环境变量名（dsh credentials 服务按名解析；不传值本身）。 */
  apiKeyEnv: string;
  /** 模型 id——MUST 显式存在，缺失/为空即 fail-fast。 */
  model: string;
  /** 线协议；缺省 openai-completions。 */
  api?: string;
  /** 模型目录元数据（可选项，缺省注入 DEFAULT_MODEL_CONTEXT_WINDOW=262144，不省略字段）。 */
  contextWindow?: number;
  maxTokens?: number;
  /** 附加请求头（可选）。 */
  headers?: Record<string, string>;
}

export const DEFAULT_MODEL_CONTEXT_WINDOW = 262144;
export const DEFAULT_MODEL_MAX_TOKENS = 32768;

/**
 * baseURL 校验失败时的脱敏回显：端点 URL 可能以 userinfo（user:pass@host）或
 * query 参数形态内嵌 token/key，整串回显会随启动诊断落入 daemon 日志扩散——
 * 故仅保留 protocol+host（host 不含 userinfo 与 query）；输入无法解析时回退占位符，
 * 本函数自身绝不抛异常（与 headers 值只回显类型的脱敏口径对齐）。
 */
function redactBaseURLForError(raw: string): string {
  try {
    const parsed = new URL(raw.trim());
    return `${parsed.protocol}//${parsed.host}`;
  } catch {
    return "<unparsable-url>";
  }
}

/**
 * 校验 model 段显式存在且三要素齐备；残缺形态抛「模型未显式配置」。
 *
 * 形态划界：``undefined``（config.model 整体缺席）返回 ``null`` 作为回落形态
 * 标记——agent-default-model 由 dsh-base 原生默认档配置供数（真对称回落）；
 * ``null``/空串/缺要素对象属显式在场但残缺的笔误形态，保持 fail-fast 不走回落。
 */
export function assertModelExplicit(segment: unknown): FenixModelSegment | null {
  if (segment === undefined) {
    return null;
  }
  if (typeof segment !== "object" || segment === null || Array.isArray(segment)) {
    throw new Error(
      "模型未显式配置：fenix-dsh-bundle 要求 config.model 显式给出 OpenAI 兼容端点三要素" +
        "（provider/baseURL/apiKeyEnv）与模型 id（model）；绝不回退 dsh 默认档。",
    );
  }
  const seg = segment as Record<string, unknown>;
  for (const key of ["provider", "baseURL", "apiKeyEnv"] as const) {
    if (typeof seg[key] !== "string" || (seg[key] as string).trim() === "") {
      throw new Error(
        `模型未显式配置：config.model.${key} 缺失或为空——Fenix Harness provider 链渲染必须给出完整端点三要素` +
          `（provider/baseURL/apiKeyEnv）与模型 id（model），绝不回退 dsh 默认档。`,
      );
    }
  }
  if (typeof seg.model !== "string" || seg.model.trim() === "") {
    throw new Error(
      "模型未显式配置：config.model.model 缺失或为空——模型必须显式指定，绝不回退 dsh 默认档" +
        "（铁律，承袭 narrative 网关别名事故）。",
    );
  }
  // baseURL 形态守卫（与下方可选字段守卫同型，收口在校验期）：缺 scheme
  // （如 "127.0.0.1:18787/v1"）或含空格等畸形值若放行，会经 buildProviderSegment
  // 原样透传进 providers 配置、首个 LLM 请求期才失败——定位成本远高于启动期拦截。
  // 校验与透传同用规范化后的值：WHATWG URL 解析会剥离入参首尾空白与内嵌
  // tab/LF/CR，而 trim 只去首尾空白、不剥离内嵌控制符——先剥离内嵌 tab/LF/CR
  // 再 trim，确保校验所用形态与透传给下游的一致，带空白端点收口在校验期，
  // 不再以含内嵌换行的原值写进 providers 配置、推迟到首个 LLM 请求期才暴露。
  const normalizedBaseURL = (seg.baseURL as string).replace(/[\t\n\r]/g, "").trim();
  let parsedBaseURL: URL;
  try {
    parsedBaseURL = new URL(normalizedBaseURL);
  } catch {
    throw new Error(
      `模型配置非法：config.model.baseURL 必须是可解析的 http(s) URL——当前值脱敏形态「${redactBaseURLForError(seg.baseURL as string)}」无法解析为 URL（原值已省略，防内嵌凭据落日志）。`,
    );
  }
  if (parsedBaseURL.protocol !== "http:" && parsedBaseURL.protocol !== "https:") {
    throw new Error(
      `模型配置非法：config.model.baseURL 的协议必须是 http/https——当前值脱敏形态「${redactBaseURLForError(seg.baseURL as string)}」协议为 ${parsedBaseURL.protocol} 非法（原值已省略，防内嵌凭据落日志）。`,
    );
  }
  // 可选字段类型守卫：字段存在但形态非法即在校验期 fail-fast（缺省路径行为不变），
  // 避免异常值经 buildProviderSegment 原样透传进 dsh providers 配置、推迟到请求期才暴露。
  for (const key of ["contextWindow", "maxTokens"] as const) {
    const val = seg[key];
    if (val !== undefined && (typeof val !== "number" || !Number.isInteger(val) || val <= 0)) {
      throw new Error(
        `模型配置非法：config.model.${key} 必须是正整数——当前值类型 ${typeof val}（${String(val)}）非法。`,
      );
    }
  }
  const api = seg.api;
  if (api !== undefined && typeof api !== "string") {
    throw new Error(
      `模型配置非法：config.model.api 必须是字符串（线协议名，如 openai-completions）——` +
        `当前值类型 ${typeof api}（${String(api)}）非法。`,
    );
  }
  // 与其余三要素同口径的 trim 判空：空串/全空白通过上面的类型守卫，而
  // buildProviderSegment 用 `seg.api ?? "openai-completions"`——空串非 nullish
  // 故保留为空字符串，providers[provider].api 变成 "" 非法线协议、推迟到首个
  // LLM 请求期才失败。缺省语义应删去该字段，而非显式给空。
  if (typeof api === "string" && api.trim() === "") {
    throw new Error(
      `模型配置非法：config.model.api 不能为空串——线协议名空白形态会原样透传进 providers 配置` +
        `（空串非 nullish 不走缺省 openai-completions）、推迟到首个 LLM 请求期才失败；缺省请删去该字段。`,
    );
  }
  const headers = seg.headers;
  if (headers !== undefined) {
    if (typeof headers !== "object" || headers === null || Array.isArray(headers)) {
      throw new Error(
        `模型配置非法：config.model.headers 必须是 string→string 的纯对象——当前值类型 ` +
          `${Array.isArray(headers) ? "array" : typeof headers} 非法。`,
      );
    }
    for (const [headerKey, headerVal] of Object.entries(headers)) {
      if (typeof headerVal !== "string") {
        throw new Error(
          `模型配置非法：config.model.headers.${headerKey} 的值必须是字符串——当前值类型 ${typeof headerVal}（${String(headerVal)}）非法。`,
        );
      }
    }
  }
  // 四要素与 api 以 trim 后的规范化值返回（校验值 == 透传值）：provider/apiKeyEnv
  // 只按 trim 判空，原样透传会把带空白形态带进 providers 配置与 agent-default-model
  // 路由；model 同口径——OpenAI 兼容端点按字面 id 匹配，「 gpt-x 」这类带空白形态
  // 通过判空却原样进 models 目录与 agent-default-model 路由，必然推迟到首个 LLM
  // 请求期才失败（与 baseURL 形态守卫同型，收口在校验期）；api 同口径——
  // 「 openai-completions 」带空白形态通过上方判空，却因非空格串非 nullish 不走
  // `seg.api ?? "openai-completions"` 缺省、原样写进 providers 配置，同样推迟到
  // 首个 LLM 请求期才失败；其余字段（headers 等）保持原样。
  return {
    ...seg,
    provider: (seg.provider as string).trim(),
    baseURL: normalizedBaseURL,
    apiKeyEnv: (seg.apiKeyEnv as string).trim(),
    model: (seg.model as string).trim(),
    ...(api !== undefined ? { api: (api as string).trim() } : {}),
  } as unknown as FenixModelSegment;
}

/** 构造 llm-pi-ai 的 providers 配置段（OpenAI 兼容端点路由）。 */
export function buildProviderSegment(seg: FenixModelSegment): Record<string, unknown> {
  return {
    [seg.provider]: {
      displayName: seg.provider,
      api: seg.api ?? "openai-completions",
      baseURL: seg.baseURL,
      apiKeyEnv: seg.apiKeyEnv,
      ...(seg.headers ? { headers: seg.headers } : {}),
      models: [
        {
          id: seg.model,
          name: seg.model,
          contextWindow: seg.contextWindow ?? DEFAULT_MODEL_CONTEXT_WINDOW,
          maxTokens: seg.maxTokens ?? DEFAULT_MODEL_MAX_TOKENS,
          input: ["text"],
        },
      ],
    },
  };
}

/** 构造 agent-default-model 的配置段。 */
export function buildDefaultModelSegment(seg: FenixModelSegment): { provider: string; model: string } {
  return { provider: seg.provider, model: seg.model };
}

/** fenixModelConfig 服务形态：显式链（三要素渲染产物）或回落（整体缺席）。 */
export type FenixModelConfigService =
  | {
      mode: "explicit";
      providers: Record<string, unknown>;
      provider: string;
      model: string;
    }
  | { mode: "fallback" };

/**
 * 由 config.model 构造 fenixModelConfig 服务对象。
 * config.model 整体缺席（含 config 本身缺席）→ 回落形态服务；残缺形态抛错。
 */
export function createModelConfigService(config: unknown): FenixModelConfigService {
  const seg = assertModelExplicit((config as { model?: unknown } | undefined)?.model);
  if (seg === null) {
    return { mode: "fallback" };
  }
  return {
    mode: "explicit",
    providers: buildProviderSegment(seg),
    ...buildDefaultModelSegment(seg),
  };
}

// ── dsh 装配：fenix-model-config 插件 ──────────────────────────────────────

export const name = "fenix-model-config";

/**
 * 插件入口：校验版本钉扎与模型三要素，provide `fenixModelConfig` 服务供
 * llm-pi-ai / agent-default-model / headless-runner 经 inject + !!js 取值。
 * 无 Config schema（cordis 原样传 config）——三要素校验由 assertModelExplicit
 * 以确切中文错误信息执行；config.model 整体缺席时提供回落形态服务并 WARN
 * 留痕（agent-default-model 由 dsh-base 原生行零触碰常开供数，机理注记见
 * cordis.patch.yml），残缺形态仍 fail-fast（服务缺失 → StartupError）。
 */
export function apply(
  ctx: {
    reflect: { provide(name: string, value: unknown): unknown };
    logger?: { warn(message: string, ...args: unknown[]): void };
  },
  config: unknown,
): void {
  assertDshCompatible();
  const service = createModelConfigService(config);
  if (service.mode === "fallback") {
    ctx.logger?.warn(
      "fenix-model-config: config.model 缺席，回落 dsh 默认档" +
        "（无分配 provider 链的对称回落形态：agent-default-model 由 dsh-base 原生配置供数）",
    );
  }
  ctx.reflect.provide("fenixModelConfig", service);
}
