// 模型分配编辑器的值模型与纯工具函数。
// 抽到独立 .ts（非 .tsx）以便 node --test 直接加载做单元测试。

// 注意（code-review item c0afb2885437）：下方 cloneRoleValue 对 rows 逐字段拷贝
// （显式列举本接口字段），本接口新增字段时须同步维护该拷贝清单，否则剪贴板
// 复制/粘贴回的卡片会静默丢失新字段且无编译期报错。
export interface ChainRow {
  provider: string;
  model: string;
}

// ── add-agent-model-quick-assign 4.2：快速分配纯函数（零 React 依赖，
// 保持可被 node --test 直接加载）──

/** 快速分配目标：与 services/dashboard.ts 的 QuickAssignTarget 同形
 * （此处结构化最小形态，避免 utils 反向依赖 services 层）。 */
export type QuickAssignTarget = { scope: 'user' } | { scope: 'project'; project: string };

export interface QuickAssignAssignment {
  model?: string;
  provider: { provider: string; model?: string }[];
}

/** 弹窗模板编辑器状态 → 请求 assignment：trim 输入；丢弃 provider 为空的行；
 * 角色级 model 留空则省略该字段；数组保持行序。 */
export function buildQuickAssignAssignment(
  roleModel: string,
  rows: ChainRow[],
): QuickAssignAssignment {
  const model = (roleModel || '').trim();
  const provider = (rows || [])
    .map((r) => ({ provider: (r?.provider || '').trim(), model: (r?.model || '').trim() }))
    .filter((r) => r.provider);
  const assignment: QuickAssignAssignment = { provider };
  if (model) assignment.model = model;
  return assignment;
}

/** 弹窗作用域选择 → 请求 targets：本作用域按当前项目有无展开为 user/project
 * 目标（includeCurrent）；指定项目去重并剔除空串。本作用域目标在前。 */
export function buildQuickAssignTargets(
  includeCurrent: boolean,
  project: string | undefined,
  selectedProjects: string[],
): QuickAssignTarget[] {
  const targets: QuickAssignTarget[] = [];
  // project 先 trim 再入 targets（code-review item d4ac7b3c5da5）：去重集合
  // 以 target 内值播种，带空白原值入 targets 会让 selectedProjects 侧的
  // trim 值比对不命中，产出两个语义相同的目标。
  const currentProject = (project || '').trim();
  if (includeCurrent) {
    if (currentProject) targets.push({ scope: 'project', project: currentProject });
    else targets.push({ scope: 'user' });
  }
  const seen = new Set<string>(targets.map((t) => (t.scope === 'project' ? t.project : '')));
  for (const name of selectedProjects || []) {
    const trimmed = (name || '').trim();
    if (!trimmed || seen.has(trimmed)) continue;
    seen.add(trimmed);
    targets.push({ scope: 'project', project: trimmed });
  }
  return targets;
}

export interface RoleValue {
  /** 后端角色 key（agents.models 键）：表单行与后端键按此映射，不依赖下标
   * （code-review item 042e1dc46cb4——顺序/长度漂移时下标映射会静默写错键）。 */
  roleKey?: string;
  roleModel: string;
  rows: ChainRow[];
}

// 深拷贝一份角色配置：复制到剪贴板、从剪贴板粘贴回卡片都经此归一。
// 深拷贝保证之后编辑卡片（含 rows 增删改）不会引用串改已复制的内容。
// roleKey 仅在源上有值时携带（避免 undefined 键改变既有 deepEqual 语义）；
// 显式真值判定同时排除 null——剪贴板 JSON.parse 回的数据或后端 models 键
// 映射异常携带的 null 不写入 copy.roleKey（code-review item 5898a65eb4c5）。
export function cloneRoleValue(value?: RoleValue): RoleValue {
  const copy: RoleValue = {
    roleModel: value?.roleModel ?? '',
    // rows 元素级同样设防：剪贴板 JSON.parse 回的数据可能携带 null/残缺行，
    // 与 buildQuickAssignAssignment 的 r?. 口径对齐，缺字段补空串而非抛 TypeError。
    rows: (value?.rows ?? []).map((r) => ({ provider: r?.provider ?? '', model: r?.model ?? '' })),
  };
  if (value?.roleKey) copy.roleKey = value.roleKey;
  return copy;
}
