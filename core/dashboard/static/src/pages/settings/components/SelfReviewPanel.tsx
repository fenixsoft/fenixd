// 文案经 useIntl（i18n 修复轮 batch-S：本文件静态中文文案迁 i18n 目录）
import { useIntl } from '@umijs/max';
import { Alert, App, Button, Card, Form, Input, Switch, Tabs, TimePicker, Typography } from 'antd';
import dayjs from 'dayjs';
import type { Dayjs } from 'dayjs';
import { useEffect, useRef, useState } from 'react';
import Markdown from 'react-markdown';
import remarkBreaks from 'remark-breaks';
import remarkGfm from 'remark-gfm';
import { getTodo, saveTodo } from '@/services/dashboard';
import type { ConfigData } from '@/services/dashboard';
import { markdownComponents } from '@/pages/projects/components/SpecDocModal';
// 界面色取宿主对齐单源（theme.ts；DESIGN.md「配色单源」红线）
// dashboard-dark-theme 4.2：theme.ts 常量消费改引 global.less 主题 CSS 变量
// （值源 theme.ts 档位镜像：浅档与原字面值逐字节一致、深档=D2 映射；var()
// 形态使切档零 React 参与即时生效，同名局部常量保持既有消费点字面不变）。
const DSH_BG_ELEVATED = 'var(--fenix-bg-elevated)';
const DSH_BORDER_SECONDARY = 'var(--fenix-border-secondary)';
import { usePanelDirty } from '../panelDirty';

// SELF_REVIEW_REMARK_PLUGINS 提为模块级常量（code-review item 9b49da329ef7，比照
// PromptsPanel PROMPTS_REMARK_PLUGINS 先例）：数组引用每渲染新建会让 react-markdown
// 对内容未变化的全文重新 parse，todo.md 夜间自省持续追加体量随时间增长。
const SELF_REVIEW_REMARK_PLUGINS = [remarkGfm, remarkBreaks];

const { Text } = Typography;
const { TextArea } = Input;

// 自省 run_at 缺省与后端 ConfigLoader.SELF_REVIEW_DEFAULT_RUN_AT 一致（凌晨两点）
const DEFAULT_RUN_AT = '02:00';

interface SelfReviewPanelProps {
  config: ConfigData;
  /** 返回保存是否成功：false 时不再连带提交 todo.md（配置失败不连带覆写） */
  onSave: (values: Partial<ConfigData>) => Promise<boolean>;
  /** 项目名；undefined = 用户级作用域（todo.md 为项目级文件，不显示编辑区） */
  project?: string;
}

export default function SelfReviewPanel({ config, onSave, project }: SelfReviewPanelProps) {
  const intl = useIntl();
  // 提示经 App.useApp() 取上下文实例（code-review item 8ec702fc6b4a）：antd v5
  // 静态 message 不消费 App/ConfigProvider 上下文，与同族面板口径统一
  const { message } = App.useApp();
  const [form] = Form.useForm();
  // 用户编辑置脏：切页签/作用域前由 index 经 anyPanelDirty 弹丢弃确认
  // （code-review item 8a3eb01dc2b9）。自省表单与 todo.md 草稿两路编辑都置脏；
  // 保存经父级 handleSave 成功后统一复位，todo.md 段失败时在本地重新置脏
  const { setDirty } = usePanelDirty();
  const selfReview = config.self_review;

  // ── todo.md 草稿状态：保存并入本页签右下角主保存按钮
  //    （2026-09-07 用户决策：移除独立的重新加载/保存 todo 按钮）；
  //    project 变化（作用域切换）时重新加载磁盘内容 ──
  const [todoDraft, setTodoDraft] = useState('');
  const [todoExists, setTodoExists] = useState(false);
  const [todoLoading, setTodoLoading] = useState(false);
  // 加载失败标志（code-review item e092a8069ea2）：失败路径不回填、草稿保持
  // 空态，此时提交保存会以空串整文件覆写磁盘上真实存在的 todo.md（夜间自省
  // 追加的历史回顾静默丢失）——失败态须与在飞态同样拦截保存；作用域变化
  // 重新加载时复位（见下方加载 effect）
  const [todoLoadFailed, setTodoLoadFailed] = useState(false);
  // todoDraft 内容归属的 project（code-review item 9b004f2237fc）：作用域切换
  // 的提交与「清空草稿/置加载中」effect 执行之间存在旧渲染快照窗口，此刻
  // handleSave 闭包里 project 已是新项目而 todoDraft/todoLoading 仍是旧快照，
  // todoLoading=false 守卫放行，且 projectAtStart 取到新 project 使 projectRef
  // 对账也判等通过，await 后 saveTodo(新项目, 旧项目草稿) 造成跨项目整文件
  // 覆写。与 savingRef 同口径以 ref 同帧写读为权威：草稿归属在加载成功回填时
  // 才认领、清空即摘除，归属未认领到当前作用域一律拦截 todo.md 提交
  const todoDraftOwnerRef = useRef<string | undefined>(undefined);
  // 加载失败态的「重试」触发器：自增使下方加载 effect 重跑（加载逻辑单源留在
  // effect 内，cancelled 守卫与失败态复位随之复用，与 QualityPanel ocrProbeTick
  // 同形态；code-review item 154ea5696ff7）
  const [todoReloadTick, setTodoReloadTick] = useState(0);

  // todo.md 视图页签：预览在前且为默认（先看渲染效果，需要改动再切编辑）；
  // 切换纯前端状态，两页签共享草稿无损
  const [todoView, setTodoView] = useState<'edit' | 'preview'>('preview');

  // 保存重入守卫（code-review item c8b75672cecb，与 ApprovalModePanel
  // item 589c1c98c5a4 同形态）：handleSave 是异步双段提交（配置 + todo.md），
  // 期间按钮可继续点击会发出重叠保存请求（并发写同一 config/todo 文件，
  // 结果取决于响应到达顺序）——saving 期间置 loading/disabled 并在入口短路。
  // 拦截以 savingRef 同帧写读为权威（code-review item d5a9c299b87c，与
  // PromptsPanel item 6e35a8c1d5cd / QualityPanel useGatedFormPanel 的
  // savingRef 同口径）：setSaving 渲染生效存在调度间隙，state 短路拦不住
  // 同帧双击——本面板双段提交恰是重入后果最重的路径。state 仅留按钮视觉反馈。
  const [saving, setSaving] = useState(false);
  const savingRef = useRef(false);
  // 当前 project prop 镜像 ref（code-review item 522b3bd7ae53，与父组件
  // scopeRef/projectRef 同形态）：handleSave 的 todo.md 覆写/回读续段在
  // await onSave 期间执行，用户可能已把作用域切到别的项目，闭包捕获的
  // project 已过期——续段动文件/回填前须与发起时快照比对币值。
  const projectRef = useRef(project);
  useEffect(() => {
    projectRef.current = project;
  }, [project]);
  // 保存发起帧的草稿快照（code-review item d1a83d92adf1，比照 PromptsPanel
  // ea3dc8b8bd53 口径）：以 ref 同帧固化本次提交的 todoDraft。TextArea 的
  // disabled={todoLoading || saving} 是 state 口径、setSaving 渲染生效有调度
  // 间隙（同上方 savingRef 条目结论），点击保存同帧内键入的字符会进草稿却不
  // 在已提交的 saveTodo 载荷里；回读回填前与快照对账，不一致则保留现值不回
  // 填，避免这几个字符被磁盘值静默覆盖。
  const savedDraftRef = useRef<string>('');
  // 上次回填的 self_review 序列化值（配合下方 effect 的回填门控）
  const lastSelfReviewBackfillRef = useRef('');

  useEffect(() => {
    // 作用域变化即先清失败标志（code-review item e092a8069ea2）：含切到用户级
    // 作用域（下方直接 return 不加载）——若残留失败态会误拦用户级的配置保存；
    // 是否失败由本次重新加载重新裁决
    setTodoLoadFailed(false);
    // 在飞态同在此收口（code-review item db793923d78a）：切到用户级作用域时
    // 上一项目的 getTodo 若仍在飞，cleanup 已把 cancelled 置真、其 finally 的
    // setTodoLoading(false) 被跳过，下方直接 return 后再无人复位——todoLoading
    // 永久滞留 true，保存按钮恒禁用且 handleSave 恒短路，而用户级作用域不渲染
    // todo.md 编辑区、无任何加载提示可见。项目级路径随下方 load() 同步置回
    // true（同一 effect 内连续置值合并渲染），无闪烁副作用
    setTodoLoading(false);
    if (!project) return;
    let cancelled = false;
    // 作用域切换即先清空上一项目残留草稿（code-review item 6bf8170c023d，
    // 与 PromptsPanel item 96880454231c 同口径）：加载在飞或失败期间，残留的
    // 旧项目内容若被「保存」提交，会整文件覆写进当前项目的 todo.md（跨项目
    // 静默数据破坏）；加载失败路径不回填，保持已复位的空状态
    setTodoDraft('');
    setTodoExists(false);
    // 清空即摘除草稿归属（code-review item 9b004f2237fc）：归属在下方加载
    // 成功回填时才重新认领，加载在飞/失败/切换窗口期内保存一律拦截
    todoDraftOwnerRef.current = undefined;
    const load = async () => {
      setTodoLoading(true);
      try {
        const d = await getTodo(project);
        if (!cancelled) {
          setTodoDraft(d.content);
          setTodoExists(d.exists);
          // 回填即认领归属（code-review item 9b004f2237fc）：此刻草稿才真正
          // 属于本作用域，保存放行以该 ref 对账为准
          todoDraftOwnerRef.current = project;
        }
      } catch (e) {
        // 不落 console，避免触发验证场景的 no_console_error 断言（同族面板口径）
        if (!cancelled) {
          // 置失败标志：保存入口与「尚无 todo.md」引导文案此后均按失败态短路，
          // 不再以空草稿放行整文件覆写
          setTodoLoadFailed(true);
          message.error(intl.formatMessage({ id: 'settings.selfReview.loadTodoFailed' }, { msg: e instanceof Error ? e.message : String(e) }));
        }
      } finally {
        if (!cancelled) setTodoLoading(false);
      }
    };
    load();
    return () => { cancelled = true; };
  }, [project, todoReloadTick]);

  // 自省字段（self_review.*）：TimePicker 值为 dayjs 对象（结构性保证
  // HH:mm 合法），保存时转回字符串。
  // 注意：下方 dayjs(str, 'HH:mm') 双参解析依赖 app.tsx 全局注册的
  // customParseFormat 插件（code-review item e5732f6a7667）——未注册时
  // 得 Invalid Date，TimePicker 空显且保存提交 'Invalid Date' 被后端拒绝
  const initialValues = {
    enabled: selfReview?.enabled ?? false,
    run_at: dayjs(selfReview?.run_at ?? DEFAULT_RUN_AT, 'HH:mm'),
    read_todo: selfReview?.read_todo ?? false,
  };

  useEffect(() => {
    // 回填门控（code-review item a8786c075c4f，与 ApprovalModePanel 同形态）：
    // config.self_review 引用变化但内容相同时（本面板或其它面板保存后父组件
    // setConfig 重载）不无条件 setFieldsValue——否则会静默丢弃用户尚未保存的
    // 开关/时间修改。「同步用户级设置」等显式操作带来的是真正内容变化，
    // 序列化值不同，仍会回填覆盖。
    // 门控键只由配置内容决定（code-review item f112a7c0c231）：run_at 是 dayjs
    // 实例，直接 stringify 经其 toJSON() 序列化为含当日日期的完整 ISO 时刻——
    // 面板带着未保存编辑跨零点后，同内容刷新的键值必然与上次记账不同，门控
    // 误判为「内容真变化」执行 setFieldsValue，恰好覆盖本守卫要保护的未保存
    // 编辑。故仅对键的序列化输入把 dayjs 归一为与配置同构的 'HH:mm' 字符串
    // （空值归 null 保持键形态稳定），使键与求值时刻的墙钟日期无关；回填
    // 数据本身仍用原 initialValues（dayjs 值），不受影响。
    const key = JSON.stringify({
      ...initialValues,
      run_at: initialValues.run_at?.format('HH:mm') ?? null,
    });
    if (key === lastSelfReviewBackfillRef.current) return;
    form.setFieldsValue(initialValues);
    // ref 记账在回填成功之后（code-review item 51e106646c29，与 useGatedFormPanel
    // 同口径）：setFieldsValue 抛异常时 key 不落 ref，同样的配置内容在依赖下次
    // 变化时仍会重试回填；先写 ref 会把失败的那次变更因 key 相等永久跳过
    lastSelfReviewBackfillRef.current = key;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [config.self_review, form]);

  const handleSave = async () => {
    // ref 写读同帧原子拦截（code-review item d5a9c299b87c）：state 短路拦不住同帧双击
    if (savingRef.current) return;
    // todo.md 加载在飞时短路（code-review item 6bf8170c023d）：此刻 todoDraft
    // 尚未回填为新作用域内容（或因加载失败保持空），提交会把残留/空草稿整文件
    // 覆写进当前项目的 todo.md
    if (todoLoading) {
      return;
    }
    // 草稿归属对账（code-review item 9b004f2237fc）：作用域切换的提交与清空/
    // 置位 effect 执行之间，闭包里 project 已是新项目而 todoDraft/todoLoading
    // 仍是旧渲染快照，上方 todoLoading 守卫放行，且 projectAtStart 取到新
    // project 使下方 projectRef 对账也判等通过——按 ref 同帧拦截：草稿归属
    // 尚未认领到当前作用域（切换窗口/加载在飞/加载失败）即不得提交 todo.md。
    // 仅项目级作用域对账：用户级不提交 todo.md（下方 !project 短路），不拦截
    // 纯配置保存
    if (project && todoDraftOwnerRef.current !== project) {
      return;
    }
    // 加载失败态已由上方归属对账覆盖（code-review item e092a8069ea2）：失败路径
    // 不认领草稿归属（todoDraftOwnerRef 保持 undefined），恒被上方归属对账守卫拦截；
    // 「已阻止保存」的用户说明由页面上的 todo-load-error-alert Alert 承担
    savingRef.current = true;
    // 固化提交快照（code-review item d1a83d92adf1）：与下方 saveTodo 载荷读
    // 同一个闭包 todoDraft，同帧原子记录，供保存成功后的回读回填前对账（见
    // 回填处注释）。
    savedDraftRef.current = todoDraft;
    setSaving(true);
    // 发起时的作用域快照（code-review item 522b3bd7ae53）：下方 todo.md
    // 覆写/回读续段执行前与 projectRef 比对，作用域已切换即中止——否则
    // 续段按过期 project 调 saveTodo/getTodo，迟到的旧项目回读会覆写
    // 新作用域面板的编辑框，用户再点「保存」即跨项目整文件覆写 todo.md
    const projectAtStart = project;
    try {
      // 校验与持久化分离（code-review item f139c66daa4f，与 useGatedFormPanel
      // 同口径）：校验失败 antd 已在表单内渲染 explain-error 提示，静默返回；
      // onSave 的 rejection 单独兜底——父级当前自带失败 toast 并以 resolve(false)
      // 结束（子层观察不到拒绝），此 catch 保证父级反馈路径调整（onSave 改为
      // reject）时保存失败不退化为无声失败
      let values;
      try {
        values = await form.validateFields();
      } catch {
        return;
      }
      let ok = false;
      try {
        ok = await onSave({
          self_review: {
            enabled: values.enabled,
            run_at: values.run_at.format('HH:mm'),
            read_todo: values.read_todo,
          },
        });
      } catch (error) {
        message.error(intl.formatMessage({ id: 'settings.selfReview.saveFailed' }, { msg: error instanceof Error ? error.message : String(error) }));
        return;
      }
      // 配置保存成功后连调 /api/todo 保存 todo.md（同一「保存」动作的两段提交；
      // 配置失败不连带覆写 todo.md）。成功后回读磁盘，兼作原「重新加载」语义。
      // 覆写与回读拆成独立错误分支：覆写成功而回读偶发失败（网络抖动）时
      // 文件已落盘，不能误报「保存失败」误导用户重试或怀疑丢失编辑
      if (!project || !ok) return;
      // 作用域已在 await onSave 期间切换：中止本段 todo.md 覆写/回读，
      // 不再以过期 project 调 saveTodo/getTodo（新作用域面板由其自身的
      // 加载 effect 负责，见上方 cancelled 守卫）
      if (projectRef.current !== projectAtStart) return;
      // await 期间草稿归属已失效（作用域切换重载摘除归属）同样中止：
      // 不以过期草稿覆写 todo.md（code-review item 9b004f2237fc）
      if (todoDraftOwnerRef.current !== project) return;
      try {
        await saveTodo(project, todoDraft);
      } catch (e) {
        const errorMessage = e instanceof Error ? e.message : String(e);
        message.error(intl.formatMessage({ id: 'settings.selfReview.saveTodoFailed' }, { msg: errorMessage }));
        // 不落 console，避免触发验证场景的 no_console_error 断言（同族面板口径）
        // 配置段成功已触发父级统一复位判脏，但 todo.md 段未落盘、草稿仍是
        // 未保存改动：重新置脏，切页签/作用域时丢弃确认不可缺席
        setDirty(true);
        return;
      }
      // 回读失败单独提示；保留编辑框现有草稿不回填（覆写内容即用户刚提交的草稿）
      try {
        const d = await getTodo(project);
        // saveTodo await 期间作用域再切换：丢弃迟到的旧项目回读，
        // 不回填新作用域面板（code-review item 522b3bd7ae53）
        if (projectRef.current !== projectAtStart) return;
        // 回填前与提交快照对账（code-review item d1a83d92adf1，比照 PromptsPanel
        // ea3dc8b8bd53）：TextArea 的 disabled={todoLoading || saving} 是 state
        // 口径、setSaving 渲染生效有调度间隙（同上方 savingRef 条目结论），点击
        // 保存同帧内键入的字符已进草稿却不在已提交的 saveTodo 载荷里，无条件
        // 回填会将其静默覆盖。故函数式更新读取回填时刻的最新草稿，仍与快照一致
        // 才回填磁盘内容，否则保留现值。
        setTodoDraft((prev) => (prev === savedDraftRef.current ? d.content : prev));
        setTodoExists(d.exists);
      } catch (e) {
        const errorMessage = e instanceof Error ? e.message : String(e);
        message.error(intl.formatMessage({ id: 'settings.selfReview.rereadFailed' }, { msg: errorMessage }));
        // 不落 console，避免触发验证场景的 no_console_error 断言（同族面板口径）
      }
    } finally {
      savingRef.current = false;
      setSaving(false);
    }
  };

  return (
    <div data-testid="self-review-panel">
      <Form form={form} initialValues={initialValues} layout="vertical" onValuesChange={() => setDirty(true)}>
        <h3>{intl.formatMessage({ id: 'settings.selfReview.title' })}</h3>
        <Text type="secondary">
          {intl.formatMessage({ id: 'settings.selfReview.desc' })}
        </Text>
        <Card style={{ marginTop: 12 }}>
          <div className="switch-inline-row">
            <Form.Item name="enabled" valuePropName="checked" noStyle>
              <Switch data-testid="self-review-control-enabled" />
            </Form.Item>
            <span className="switch-inline-label">
              {intl.formatMessage({ id: 'settings.selfReview.enabled.label' })}
              <span className="label-note">（admin.self_review.enabled）</span>
            </span>
          </div>
          <Text type="secondary">
            {intl.formatMessage({ id: 'settings.selfReview.enabled.desc' })}
          </Text>

          <Form.Item
            name="run_at"
            label={
              <>
                {intl.formatMessage({ id: 'settings.selfReview.runAt.label' })}
                <span className="label-note">（admin.self_review.run_at，HH:MM）</span>
              </>
            }
            style={{ marginTop: 24 }}
            rules={[
              { required: true, message: intl.formatMessage({ id: 'settings.selfReview.runAt.required' }) },
              // code-review item 6776d3257695：run_at 兜底校验（比照 QualityPanel
              // runAtRule 先例，item 72ff7b80044d）——admin.self_review.run_at 被
              // 手工改坏（如 "25:99"）时 dayjs 双参解析产出 Invalid Date，仅
              // required 规则放行、保存把 "Invalid Date" 串写进配置被后端拒绝。
              // null 值仍由上方 required 规则承担，不重复报错
              {
                validator: (_: unknown, v: Dayjs | undefined | null) =>
                  v == null || v.isValid()
                    ? Promise.resolve()
                    : Promise.reject(new Error(intl.formatMessage({ id: 'settings.quality.rules.runAt' }))),
              },
            ]}
            data-testid="self-review-field-run_at"
          >
            <TimePicker format="HH:mm" allowClear={false} style={{ width: 160 }} />
          </Form.Item>
          <Text type="secondary">
            {intl.formatMessage({ id: 'settings.selfReview.runAt.desc' })}
          </Text>

          <div className="switch-inline-row" style={{ marginTop: 24 }}>
            <Form.Item name="read_todo" valuePropName="checked" noStyle>
              <Switch data-testid="self-review-control-read_todo" />
            </Form.Item>
            <span className="switch-inline-label">
              {intl.formatMessage({ id: 'settings.selfReview.readTodo.label' })}
              <span className="label-note">（admin.self_review.read_todo）</span>
            </span>
          </div>
          <Text type="secondary">
            {intl.formatMessage({ id: 'settings.selfReview.readTodo.desc' })}
          </Text>
        </Card>

        {/* todo.md 为项目级文件：仅项目级作用域提供查看与编辑 */}
        {project ? (
          <Card style={{ marginTop: 16 }} data-testid="todo-section">
            <h3 style={{ marginTop: 0 }}>todo.md</h3>
            <Text type="secondary">
              {intl.formatMessage({ id: 'settings.selfReview.todoDesc' })}
            </Text>
            {!todoExists && !todoLoading && !todoLoadFailed && (
              <Alert
                style={{ marginTop: 8 }}
                type="info"
                showIcon
                message={intl.formatMessage({ id: 'settings.selfReview.todoMissing' })}
                data-testid="todo-missing-alert"
              />
            )}
            {/* 加载失败态不再渲染「尚无 todo.md 可提前创建」的误导引导
                （code-review item e092a8069ea2）：失败即内容未回填，保存已被拦 */}
            {todoLoadFailed && !todoLoading && (
              <Alert
                style={{ marginTop: 8 }}
                type="warning"
                showIcon
                message={intl.formatMessage({ id: 'settings.selfReview.todoLoadError' })}
                action={
                  <Button size="small" type="link" onClick={() => setTodoReloadTick((tick) => tick + 1)}>
                    {intl.formatMessage({ id: 'common.retry' })}
                  </Button>
                }
                data-testid="todo-load-error-alert"
              />
            )}
            <Tabs
              type="card"
              className="todo-md-tabs"
              activeKey={todoView}
              onChange={(k) => setTodoView(k as 'edit' | 'preview')}
              style={{ marginTop: 12 }}
              items={[
                {
                  key: 'preview',
                  label: intl.formatMessage({ id: 'settings.selfReview.tab.preview' }),
                  children: (
                    <div
                      data-testid="todo-preview"
                      style={{
                        minHeight: 120, maxHeight: 600, overflow: 'auto',
                        background: DSH_BG_ELEVATED, border: `1px solid ${DSH_BORDER_SECONDARY}`,
                        borderTop: 0, borderRadius: 0, padding: 12,
                      }}
                    >
                      {todoDraft ? (
                        <Markdown remarkPlugins={SELF_REVIEW_REMARK_PLUGINS} components={markdownComponents}>
                          {todoDraft}
                        </Markdown>
                      ) : (
                        <Text type="secondary">{intl.formatMessage({ id: 'settings.selfReview.previewEmpty' })}</Text>
                      )}
                    </div>
                  ),
                },
                {
                  key: 'edit',
                  label: intl.formatMessage({ id: 'settings.selfReview.tab.edit' }),
                  children: (
                    <TextArea
                      data-testid="todo-textarea"
                      value={todoDraft}
                      onChange={(e) => {
                        setDirty(true);
                        setTodoDraft(e.target.value);
                      }}
                      // 保存进行中禁止编辑（code-review item 5a7bb5de4335，与
                      // PromptsPanel item cbd7e62160ec 同口径）：handleSave 双段
                      // 提交后在飞期间键入的内容不在已提交的 todoDraft 里，
                      // 回读回填会用磁盘值无条件覆盖（静默丢失）。
                      disabled={todoLoading || saving}
                      placeholder={intl.formatMessage({ id: 'settings.selfReview.todoPlaceholder' })}
                      autoSize={{ minRows: 10, maxRows: 24 }}
                      style={{
                        fontFamily: 'monospace', borderTop: 0, borderRadius: 0,
                        // 边框颜色钉死与预览容器一致：内联样式压制 antd 默认深灰
                        // 与 hover/focus 态的蓝色边框；焦点外发光一并压掉
                        borderColor: DSH_BORDER_SECONDARY, boxShadow: 'none',
                      }}
                    />
                  ),
                },
              ]}
            />
          </Card>
        ) : (
          <Card style={{ marginTop: 16 }}>
            <Text type="secondary">
              {intl.formatMessage({ id: 'settings.selfReview.userScopeA' })}
              <code>.fenix/todo.md</code>
              {intl.formatMessage({ id: 'settings.selfReview.userScopeB' })}
            </Text>
          </Card>
        )}
      </Form>
      <div style={{ textAlign: 'right', marginTop: 24 }}>
        <Button type="primary" onClick={handleSave} loading={saving} disabled={saving || todoLoading} data-testid="self-review-save-btn">
          {intl.formatMessage({ id: 'common.save' })}
        </Button>
      </div>
    </div>
  );
}
