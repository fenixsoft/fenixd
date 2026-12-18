// 文案经 useIntl（i18n 修复轮 batch-S：本文件静态中文文案迁 i18n 目录）
import { useIntl } from '@umijs/max';
import { Alert, App, Button, Card, Input, Popconfirm, Typography } from 'antd';
import { useState, useEffect, useRef } from 'react';
import type { ConfigData } from '@/services/dashboard';
// 切页签/作用域丢弃确认的判脏登记（code-review item 8a3eb01dc2b9）
import { usePanelDirty } from '../panelDirty';
import {
  autodraftVerifyYaml,
  getVerifyYaml,
  getVerifyYamlTemplate,
  regenerateProjectDescription,
  saveVerifyYaml,
} from '@/services/dashboard';

const { TextArea } = Input;
const { Text } = Typography;

interface ProjectProfilePanelProps {
  config: ConfigData;
  /** 父级 handleSave 契约：保存失败时 toast 错误后返回 false（不抛异常），
   *  true 才算落盘成功——调用方必须按返回值分支，不得当作必然成功。 */
  onSave: (values: Partial<ConfigData>) => Promise<boolean>;
  project?: string;
  /** 聚焦信号（时间戳）：质量页签「手工编辑」跳转过来时 >0，滚动定位到
   *  verify.yaml 卡片并聚焦编辑框；常规切页签传 0 不触发 */
  focusVerifySignal?: number;
  /** 聚焦信号消费回调：聚焦落地（或面板提前卸载）后由父级把信号复位为 0。
   *  用后不复位会在面板卸载重挂载时拿旧时间戳重触发聚焦（code-review item
   *  ff9fbfa71d51） */
  onConsumed?: () => void;
}

export default function ProjectProfilePanel({ config, onSave, project, focusVerifySignal, onConsumed }: ProjectProfilePanelProps) {
  // 经 App.useApp() 取 message 实例（code-review item 1432cb8853fe）：设置页
  // 主链路（index 页壳与 useGatedFormPanel 各面板）现已统一此口径（code-review
  // item 4afc8dbb7bd0 / ceed3c01bf6e），静态 message 不经过 App/ConfigProvider
  // 上下文
  const { message } = App.useApp();
  const intl = useIntl();
  // 简介双语草稿（project-description-bilingual）：description=中文
  // （project.description）、descriptionEn=英文（project.description_en），两键独立
  // 编辑、同一次保存一并提交；基线/归属/判脏口径两语言同构（见下方 ref 注释）
  const [description, setDescription] = useState(config.description || '');
  const [descriptionEn, setDescriptionEn] = useState(config.description_en || '');
  const [loading, setLoading] = useState(false);
  // 简介保存重入守卫：保存请求在飞期间置位，按钮 loading/disabled 阻止连点
  // 并发发多个写同一配置文件的保存请求（对齐 verify.yaml 保存的 yamlSaving 口径）
  const [saving, setSaving] = useState(false);
  // 简介保存/重新生成的同帧重入锁（code-review item d6fe81eb894e）：
  // setSaving/setLoading 渲染生效存在 React 调度间隙（实证 100ms 内双击穿透，
  // 见下方 autodraftInFlight 注释），useRef 写读同帧原子补上该窗口；
  // saving/loading state 仅作按钮视觉反馈。
  // 两入口共用同一把锁（比照 HooksPanel savingRef 口径）：保存与 AI 重新生成
  // 最终都经 onSave 写同一段 description 配置，各持独立锁时保存在飞仍可点
  // 「AI 自动生成」（或反之），两个写盘请求并发到达、落盘结果取决于到达顺序
  // （code-review item 44d1fc0fef6a）
  const descWriteInFlight = useRef(false);
  // 「手工编辑」跳转定位：ref 指向本实例渲染的卡片/编辑框（不用
  // querySelector——设置页切作用域曾出现双 DOM 实例并存，选择器会命中隐藏实例）
  const verifySectionRef = useRef<HTMLDivElement>(null);
  const yamlTextareaRef = useRef<HTMLTextAreaElement>(null);
  // 简介草稿基线与归属（code-review items b1e4d7434e0e / 30aaaac87fce）：比照
  // yaml 侧 yamlLoadedContentRef/yamlDraftSourceRef 口径——baseline 记录草稿对
  // 应的已保存值（外部回填前比对，防静默覆盖未保存修改），project 记录草稿
  // 归属项目（保存前比对，防切项目窗口把上一项目简介以当前项目名写盘）。
  const descriptionSourceRef = useRef<{
    project: string | undefined;
    baseline: string;
    baselineEn: string;
  }>({
    project,
    baseline: config.description || '',
    baselineEn: config.description_en || '',
  });

  useEffect(() => {
    const next = config.description || '';
    const nextEn = config.description_en || '';
    const src = descriptionSourceRef.current;
    if (src.project !== project) {
      // 切项目后新 config 到达：显式切换动作，直接覆盖上一项目残留草稿
      //（比照 yaml 非静默加载口径），归属随之推进到当前项目
      setDescription(next);
      setDescriptionEn(nextEn);
    } else if (
      (description !== next && description !== src.baseline) ||
      (descriptionEn !== nextEn && descriptionEn !== src.baselineEn)
    ) {
      // 同项目外部刷新（「同步用户级设置」回填、其它面板保存触发的父级
      // setConfig）遇未保存草稿（既不等于服务器新值也不等于基线）：保留
      // 用户编辑不覆盖，仅同步基线并提示（比照 yaml 静默回写保护口径）。
      message.warning(intl.formatMessage({ id: 'settings.project.descRefreshKept' }));
    } else {
      setDescription(next);
      setDescriptionEn(nextEn);
    }
    descriptionSourceRef.current = { project, baseline: next, baselineEn: nextEn };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 依赖刻意只有 config：
    // effect 仅在父级 setConfig（config 对象更替）时触发，此刻闭包里的
    // description/project 必与该份 config 配套；补 project 会在切项目首渲染
    //（config 仍是上一项目）用旧值抢跑回填，补 description 则每次键入都重跑
  }, [config]);

  // 切项目「视图先复位」（code-review item 6969025eb388，比照 yaml 侧
  // 2eca4895de00 同口径）：上方回填 effect 依赖刻意只有 config，切项目后、
  // 新项目 config 到达前 description 仍显示上一项目简介而标题已是新项目名，
  // 编辑框不禁用可编辑。独立 effect 监听 project 边沿清空视图；基线一并清空
  // 使判脏探针（620661f0e2ff）不把复位误报为未保存修改（切页签误弹丢弃确认）；
  // 归属刻意不推进——加载往返窗口内 handleSave 的草稿归属守卫（30aaaac87fce）
  // 仍须拦截跨项目写盘，新项目归属随上方回填 effect 的显式切换分支推进。
  const prevProjectForResetRef = useRef(project);
  useEffect(() => {
    const prev = prevProjectForResetRef.current;
    prevProjectForResetRef.current = project;
    if (prev === project) return; // 首挂载/未切项目：初始简介即来自当前 config，不复位
    setDescription('');
    setDescriptionEn('');
    descriptionSourceRef.current = { ...descriptionSourceRef.current, baseline: '', baselineEn: '' };
  }, [project]);

  // onConsumed 的 ref 镜像：聚焦 effect 的依赖只保留信号本身，父级内联
  // 箭头每渲染换新身份也不会重跑聚焦。写 ref 须落 effect、渲染保持纯净
  // （比照 list.tsx specMapRef：渲染期写 ref 在并发渲染/StrictMode 下可能
  // 带上被丢弃渲染的值）（code-review item 2ff25e77442c）
  const onConsumedRef = useRef(onConsumed);
  useEffect(() => {
    onConsumedRef.current = onConsumed;
  }, [onConsumed]);

  // 聚焦信号待消费镜像（写 ref 落 effect、渲染保持纯净，同 onConsumedRef
  // 纪律 code-review item 2ff25e77442c）：记录最新信号值（含复位后的 0），
  // 供下方卸载清理判断是否仍有未消费信号
  const pendingFocusSignalRef = useRef(0);

  // 聚焦信号到达：滚到 verify.yaml 卡片并把光标送入编辑框（延迟等待页签
  // 切换后本面板真正挂载渲染完成）
  useEffect(() => {
    pendingFocusSignalRef.current = focusVerifySignal ?? 0;
    if (!focusVerifySignal) return;
    // 信号一次性消费（code-review item ff9fbfa71d51）：复位必须安排在聚焦
    // 落地之后——父级提前置 0 会令本 effect 因依赖变更走清理路径、取消尚未
    // 执行的聚焦定时器；消费置于聚焦定时器回调与下方卸载清理两处
    const consume = () => onConsumedRef.current?.();
    verifySectionRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    const t = setTimeout(() => {
      const el = yamlTextareaRef.current;
      if (el) {
        el.focus();
        const len = el.value.length;
        try {
          el.setSelectionRange(len, len);
        } catch {
          /* setSelectionRange 对特定 type 可能抛错，聚焦已达成即可 */
        }
      }
      // 先摘待消费标记再通知父级：随后到达的卸载清理不再重复复位
      pendingFocusSignalRef.current = 0;
      consume();
    }, 300);
    // 依赖变更的清理只取消本实例定时器、不复位信号（code-review item
    // ec0e0b195b6d）：依赖变更含「新信号顶替旧信号」，此处 consume 会把
    // 父级信号复位为 0，复位引发的下一轮提交依赖变 0 再次清理，新信号刚
    // 排下的聚焦定时器被清掉——信号被消费、聚焦却永不落地。卸载消费由
    // 下方独立 effect 凭待消费镜像承担
    return () => {
      clearTimeout(t);
    };
  }, [focusVerifySignal]);

  // 卸载消费（code-review item ff9fbfa71d51）：信号已不可能再被本实例消费，
  // 复位后重挂载不会拿旧时间戳重放聚焦；信号已被定时器回调消费或被父级
  // 显式复位时镜像已归零，此处不再重复通知
  useEffect(
    () => () => {
      if (pendingFocusSignalRef.current) onConsumedRef.current?.();
    },
    [],
  );

  const handleSave = async () => {
    if (saving) return; // 渲染生效后的连点短路（视觉反馈层，非重入守卫）
    if (descWriteInFlight.current) return; // 同帧重入锁：拦截穿透 setState 调度间隙的双击
    descWriteInFlight.current = true;
    // 草稿归属守卫（code-review item 30aaaac87fce）：比照 yaml 侧
    // yamlDraftSourceRef 口径——切项目的 config 加载往返窗口内草稿仍是上一个
    // 项目的简介，此时以当前项目名写盘会覆盖新项目的既有简介——拒绝并提示。
    if (descriptionSourceRef.current.project !== project) {
      descWriteInFlight.current = false; // 未进入在飞段，就地释放锁
      message.warning(intl.formatMessage({ id: 'settings.project.descNotLoaded' }));
      return;
    }
    setSaving(true);
    try {
      // 父级保存失败时返回 false（错误 toast 已由父级呈现）；成功提示由父级
      // handleSave 统一呈现（本设置页各面板的 onSave 均依赖该统一提示），
      // 面板侧不再重复弹「保存成功」（code-review item 7614592202c7）。
      // 两种语言一并提交（project-description-bilingual）：两键同批落盘，
      // 保存一种语言时另一种语言的草稿同步生效（面板只有一个保存入口）
      const ok = await onSave({ description, description_en: descriptionEn });
      if (ok) {
        // 保存往返的二次对账（code-review item 4a5d0a7466a5，比照
        // handleYamlSave 的 projectRef 对账 916d9186a619）：保存期间用户已
        // 切换项目时，迟到回包的基线/归属推进只属于发起时刻的旧项目——归属
        // 停在旧项目会令新项目的保存被上方守卫持续拦截（提示「请稍候再
        // 保存」）。静默跳过推进，视图与归属让给切项目后的 config 回填。
        if (projectRef.current !== project) return;
        // 已落盘内容即新基线（比照 yaml 侧 d9f2bd1097f0）：保存触发的父级重载
        // 回填到来时，草稿不会误入「未保存修改」保护分支
        descriptionSourceRef.current = { project, baseline: description, baselineEn: descriptionEn };
      }
    } catch (error) {
      const errorMessage = error instanceof Error ? error.message : String(error);
      message.error(intl.formatMessage({ id: 'settings.project.saveFailed' }, { msg: errorMessage }));
    } finally {
      setSaving(false);
      descWriteInFlight.current = false;
    }
  };

  const handleRegenerate = async () => {
    if (!project) {
      message.error(intl.formatMessage({ id: 'settings.project.noProject' }));
      return;
    }
    if (descWriteInFlight.current) return; // 同帧重入锁：拦截穿透 setState 调度间隙的双击
    descWriteInFlight.current = true;
    setLoading(true);
    try {
      const result = await regenerateProjectDescription(project);
      // 在飞切项目归属对账（code-review item 49e4dcb57ead，比照 handleYamlSave
      // 的 projectRef 对账 916d9186a619 / PromptsPanel 的 loadedForRef 对账
      // f0be525a11f2）：生成请求在飞期间用户已切换项目时，结果只属于发起时刻
      // 的旧项目——继续 onSave 写盘与 setDescription 会把旧项目简介串显进新
      // 项目视图。静默放弃，视图让给切项目后的 config 回填（保存守卫可拦跨
      // 项目错写，此处守视图与守卫口径对齐）。
      if (projectRef.current !== project) return;
      // description 为可选字段：空值（undefined/null/空串）一律视为失败阻断保存，
      // 不得以空值回填草稿覆盖既有简介（比照 PromptsPanel 跨项目错写防护的
      // data 判空口径；后端空输出已走 {error} 分支，真值判断兼防契约漂移）。
      // description_en 缺键（契约漂移/旧后端）时沿用本地英文草稿，不以空值
      // 覆盖既有英文简介；空串则是后端回包的落盘生效值（英文确为空），照用
      if (result.ok && result.description) {
        const nextEn = result.description_en ?? descriptionEn;
        // 先落盘再改本地状态：保存失败（父级返回 false，已由父级 toast）时
        // 不得 setDescription，否则本地简介与服务器漂移且用户无从察觉。
        const saved = await onSave({ description: result.description, description_en: nextEn });
        if (saved) {
          // 保存往返的二次对账（code-review item 4a5d0a7466a5，比照
          // handleYamlSave 的二次对账 9214c24a5464）：上方首次对账只覆盖生成
          // 往返，覆盖不到本窗口——onSave 往返期间用户已切换项目时，
          // setDescription 与归属推进会把发起时刻旧项目的简介盖回新项目视图，
          // 归属停在旧项目还会令新项目的保存被守卫持续拦截。静默跳过，
          // 视图与归属让给切项目后的 config 回填。
          if (projectRef.current !== project) return;
          setDescription(result.description);
          setDescriptionEn(nextEn);
          // 已落盘内容即新基线（与 handleSave 同口径）：保存触发的父级重载
          // 回填到来时，草稿不会误入「未保存修改」保护分支
          descriptionSourceRef.current = {
            project,
            baseline: result.description,
            baselineEn: nextEn,
          };
          // 生成成功与保存落盘是两个独立结果，分开提示
          message.success(intl.formatMessage({ id: 'settings.project.regenDone' }));
          message.success(intl.formatMessage({ id: 'settings.project.savedToConfig' }));
        } else {
          message.warning(intl.formatMessage({ id: 'settings.project.regenSaveFailed' }));
        }
      } else {
        message.error(result.error || intl.formatMessage({ id: 'settings.project.regenFailed' }));
      }
    } catch (error) {
      const errorMessage = error instanceof Error ? error.message : String(error);
      message.error(intl.formatMessage({ id: 'settings.project.regenFailedWith' }, { msg: errorMessage }));
    } finally {
      setLoading(false);
      descWriteInFlight.current = false;
    }
  };

  // ── verify.yaml 查看与编辑（项目级文件）──
  const [yamlDraft, setYamlDraft] = useState<string>('');
  const [yamlExists, setYamlExists] = useState<boolean>(false);
  // 加载失败独立标记：yamlExists 只在加载成功时更新，失败时保持旧值 false 会把
  // 「加载失败」误呈现为「确认不存在」，诱导用户插入模板→保存覆盖已有契约；
  // 失败期间不渲染「尚无 verify.yaml」提示，改显失败提示与重试入口。
  const [yamlLoadError, setYamlLoadError] = useState(false);
  const [yamlLoading, setYamlLoading] = useState(false);
  const [yamlSaving, setYamlSaving] = useState(false);
  const [autodraftLoading, setAutodraftLoading] = useState(false);
  // fix-verify-contract-signal-semantics D3：同步防重入锁——setAutodraftLoading 的
  // loading 渲染生效存在 React 调度间隙（实证 100ms 内双击穿透），useRef 写读同帧
  // 原子、无渲染依赖，在途期间重复触发直接 return 不发网络请求。
  const autodraftInFlight = useRef(false);
  // verify.yaml 保存的同帧重入锁（code-review item d6fe81eb894e）：与
  // autodraftInFlight 同口径，yamlSaving 穿透后果是并发发两个 saveVerifyYaml
  // 写同一文件，落盘结果取决于到达顺序
  const yamlSavingInFlight = useRef(false);
  const [templateLoading, setTemplateLoading] = useState(false);
  const templateInFlight = useRef(false);
  // 过期响应守卫：每次发起加载自增序号，响应回来时序号已不是最新（期间切换了
  // 项目或发起了新加载）则丢弃——防止慢响应乱序把旧项目的契约内容写进当前
  // 项目草稿，进而被「保存 verify.yaml」以当前项目名写盘造成跨项目覆盖。
  const yamlLoadSeq = useRef(0);
  // 草稿归属守卫：记录草稿内容对应的（项目, 加载序号），保存前比对——
  // 首次加载未完成（草稿还是空串）或期间已切换项目（草稿仍是上一个项目的
  // 内容）时拒绝保存，防止以当前项目名把旧契约/空串写盘覆盖既有契约。
  const yamlDraftSourceRef = useRef<{ project: string; seq: number } | null>(null);
  // project prop 的镜像（比照 onConsumedRef 口径）：保存往返期间用户切换
  // 项目时，保存回调闭包里的 project 已过期，handleYamlSave 据此判定是否跳过
  // 保存成功后的视图对账（code-review item 916d9186a619）。写 ref 落在 effect
  // 内、渲染保持纯净（与 list.tsx specMapRef 同一纪律，
  // code-review item 2ff25e77442c）
  const projectRef = useRef(project);
  useEffect(() => {
    projectRef.current = project;
  }, [project]);
  // 草稿保护：镜像当前草稿值（加载回调是异步闭包，读不到最新 state）+
  // 最近一次服务器返回内容基线。静默回写（保存后重载）前比对——草稿既不
  // 等于基线也不等于服务器新内容，说明有未保存的用户修改，保留草稿并提示，
  // 防止用户输入被回写静默覆盖丢失。
  const yamlDraftRef = useRef('');
  const yamlLoadedContentRef = useRef('');

  // 页签/作用域切换丢弃确认（code-review item 8a3eb01dc2b9）：本面板自持
  // 简介/verify.yaml 两份独立草稿（非 antd Form），切页签/切作用域前由 index
  // 统一判脏弹确认。判脏采用探针实时比对两份草稿与各自基线（code-review
  // item 4815d4896312）：单一脏布尔会让「保存其一」连带清掉另一份草稿的未
  // 保存标记（简介保存走父级 handleSave 的统一复位、yaml 保存走本面板的
  // setDirty(false)），另一份草稿的丢弃确认随之失效；探针按各草稿自身落盘
  // 状态归零——简介保存成功后父级重载回填 config，yaml 保存成功后
  // loadVerifyYaml(true) 重打基线，任一草稿仍有未保存改动即脏。
  // 内联箭头的引用稳定性由 usePanelDirty 的 probeRef 每渲染镜像保证
  // （注册效果只跑一次，探针读到最新闭包），置于两份基线声明之后避免
  // 引用未初始化的 ref。
  usePanelDirty(
    () =>
      // 简介比对已保存基线而非 config prop（code-review item 620661f0e2ff）：
      // config 要等保存触发的父级重载回填才更新，比对基线（保存成功与 effect
      // 回填两处均已同步）消除回填窗口内的误报脏（切页签误弹丢弃确认），
      // 与 yaml 侧 yamlDraftRef/yamlLoadedContentRef 同口径
      description !== descriptionSourceRef.current.baseline ||
      descriptionEn !== descriptionSourceRef.current.baselineEn ||
      yamlDraftRef.current !== yamlLoadedContentRef.current,
  );

  // 草稿统一写入口：同步 ref 镜像（编辑 onChange 与「插入模板」共用）。
  // 置脏无需显式登记：探针按 yamlDraftRef 与基线实时比对（上方
  // usePanelDirty）；加载回填直接 setYamlDraft 并同步基线，同样不会误报脏。
  const applyYamlDraft = (value: string) => {
    yamlDraftRef.current = value;
    setYamlDraft(value);
  };

  const loadVerifyYaml = async (silent = false) => {
    const seq = ++yamlLoadSeq.current;
    if (!project) return;
    if (!silent) setYamlLoading(true);
    try {
      const d = await getVerifyYaml(project);
      if (seq !== yamlLoadSeq.current) return; // 过期响应：丢弃，不回写草稿
      setYamlLoadError(false); // 加载成功：清除失败标记
      if (
        silent &&
        yamlDraftRef.current !== d.content &&
        yamlDraftRef.current !== yamlLoadedContentRef.current
      ) {
        // 静默回写遇未保存草稿（既不等于刚保存/上次加载内容，也不等于服务
        // 器新内容）：保留用户编辑不覆盖，仅同步存在性/归属/基线并提示。
        // 非静默加载（「重新加载」按钮/切项目）是显式动作，维持直接覆盖。
        setYamlExists(d.exists);
        yamlLoadedContentRef.current = d.content;
        yamlDraftSourceRef.current = { project, seq };
        message.warning(
          intl.formatMessage({ id: 'settings.project.yamlReloadKept' })
        );
        return;
      }
      setYamlDraft(d.content);
      yamlDraftRef.current = d.content;
      setYamlExists(d.exists);
      yamlLoadedContentRef.current = d.content;
      yamlDraftSourceRef.current = { project, seq };
    } catch (e) {
      if (seq !== yamlLoadSeq.current) return; // 过期请求的失败也不打扰当前项目
      setYamlLoadError(true); // 失败时不让 yamlExists 的旧值冒充「确认不存在」
      message.error(intl.formatMessage({ id: 'settings.project.yamlLoadFailed' }, { msg: e instanceof Error ? e.message : String(e) }));
    } finally {
      // 非 silent 是 yamlLoading 的置位者，无条件清理自身锁——即使响应已过期
      // （保存触发的静默重载会自增 seq 令并发「重新加载」的响应过期），否则
      // 置位者的清理被跳过后 yamlLoading 永久悬挂为 true（编辑区整体禁用且
      // 无超时兜底）；提前清掉并发的另一把非 silent 加载锁也只是提前解禁
      // 编辑区，无害。silent 未置位该锁，仅当仍是最新加载时才顺带清理
      // （code-review item 5e9ba75a5074：原注释把两侧条件写反，此版与代码对齐）。
      if (!silent || seq === yamlLoadSeq.current) setYamlLoading(false);
    }
  };

  useEffect(() => {
    // 切项目：清草稿保护基线，草稿归属随加载切到新项目（回写按既有行为
    // 直接覆盖），防止上一项目残留基线把新项目内容误判为「覆盖未保存修改」
    yamlDraftRef.current = '';
    yamlLoadedContentRef.current = '';
    // 视图随切换先复位（code-review item 2eca4895de00，与详情页 proposalWhy /
    // SPEC 列表的「切换先复位」同口径，0947e28834f6）：只清基线不清草稿时，
    // 新项目加载返回前 textarea 仍显示上一项目契约内容（disabled 只禁编辑
    // 不禁查看）；写盘侧 yamlDraftSourceRef 归属守卫不受影响
    setYamlDraft('');
    setYamlLoadError(false); // 清上一个项目残留的失败标记
    // 存在性标记同复位：yamlExists 残留会让加载完成前的「AI 自动生成」按钮
    // 按上一项目的存在性决定 overwrite 语义（false=起草 / true=覆盖既有契约）
    setYamlExists(false);
    loadVerifyYaml();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [project]);

  const handleYamlSave = async () => {
    if (!project) return;
    if (yamlSavingInFlight.current) return; // 同帧重入锁：拦截穿透 setState 调度间隙的双击
    yamlSavingInFlight.current = true;
    // 过期草稿守卫：加载未完成或草稿仍属于上一个项目（切项目的加载往返
    // 窗口内残留）时，以当前项目名写盘会覆盖既有契约——放弃保存并提示。
    const src = yamlDraftSourceRef.current;
    if (!src || src.project !== project || src.seq !== yamlLoadSeq.current) {
      yamlSavingInFlight.current = false; // 未进入在飞段，就地释放锁
      message.warning(intl.formatMessage({ id: 'settings.project.yamlNotLoaded' }));
      return;
    }
    setYamlSaving(true);
    try {
      await saveVerifyYaml(project, yamlDraft);
      message.success(intl.formatMessage({ id: 'settings.project.yamlSaved' }));
      // 跨项目视图串扰守卫（code-review item 916d9186a619）：保存往返期间用户
      // 已切换项目时，保存成功后的视图对账只属于点击时刻的旧项目——以过期闭包
      // project 发起静默重载会自增 seq，把切项目 effect 已发出的新项目加载响应
      // 顶成过期丢弃，旧项目契约内容与归属随之写进当前项目的草稿视图（写盘侧
      // 归属守卫保证不会跨项目落盘，但视图须手动「重新加载」才能纠正）。跳过
      // 存在性标记/基线同步/静默重载与归属推进，把视图让给切项目 effect 的加载。
      if (projectRef.current !== project) return;
      setYamlExists(true);
      // 已落盘草稿不再是「未保存改动」（code-review item 4815d4896312）：
      // 无需（也不能）手动清整面板脏标记——简介草稿的脏态须保留。先把基线
      // 同步为本次已保存内容（code-review item d9f2bd1097f0），静默重载仅用于
      // 对账服务端归一化差异：重载失败时基线不停留在保存前旧内容，已落盘
      // 草稿不会被探针误判为脏（切页签误弹丢弃确认）；归属随推进到当前加载
      // 序号，重载失败后也无需先「重新加载」即可再次保存。
      yamlLoadedContentRef.current = yamlDraft;
      await loadVerifyYaml(true);
      // 静默重载往返期间用户已切换项目时（code-review item 9214c24a5464），
      // 本次静默响应已被切项目加载的 seq 自增顶成过期丢弃，此时推进归属会把
      // 旧项目名盖掉新项目已认领的 yamlDraftSourceRef（seq 仍最新但 project
      // 不符），新项目的保存被上方守卫误拦须手动「重新加载」解锁——比照保存
      // 往返前的 projectRef 对账，await 恢复后二次对账不匹配则静默跳过推进。
      if (projectRef.current !== project) return;
      yamlDraftSourceRef.current = { project, seq: yamlLoadSeq.current };
    } catch (e) {
      const errorMessage = e instanceof Error ? e.message : String(e);
      message.error(intl.formatMessage({ id: 'settings.project.saveFailed' }, { msg: errorMessage }));
    } finally {
      setYamlSaving(false);
      yamlSavingInFlight.current = false;
    }
  };

  const handleInsertTemplate = async () => {
    if (templateInFlight.current) return; // 同帧重入锁：拦截穿透 setState 调度间隙的重复触发
    templateInFlight.current = true;
    const seq = yamlLoadSeq.current;
    setTemplateLoading(true);
    try {
      const d = await getVerifyYamlTemplate();
      // 归属/序号守卫（与 loadVerifyYaml 过期响应口径一致）：在飞切项目或重载后静默丢弃
      if (projectRef.current !== project || seq !== yamlLoadSeq.current) return;
      // 走统一写入口：模板内容与已加载基线不同即视为未保存修改，
      // 在途静默回写不会把模板覆盖掉
      applyYamlDraft(d.template);
      message.info(intl.formatMessage({ id: 'settings.project.templateInserted' }));
    } catch (e) {
      const errorMessage = e instanceof Error ? e.message : String(e);
      message.error(intl.formatMessage({ id: 'settings.project.templateLoadFailed' }, { msg: errorMessage }));
    } finally {
      setTemplateLoading(false);
      templateInFlight.current = false;
    }
  };

  const handleAutodraft = async (overwrite: boolean) => {
    if (!project) return;
    if (autodraftInFlight.current) return; // 竞态窗口内重复触发：同步锁拦截
    autodraftInFlight.current = true;
    // 存在性守卫（比照 handleYamlSave 的草稿归属守卫口径）：加载失败、草稿
    // 归属不指向当前项目（切项目的加载往返窗口内残留）、或归属序号落后于当前
    // 加载序号（重载/保存后静默重载在飞，yamlExists 尚未对账到最新一次加载）
    // 时，overwrite 依据的 yamlExists 可能是残留值——拒绝触发并提示先重试加载
    // 确认。
    const src = yamlDraftSourceRef.current;
    if (yamlLoadError || !src || src.project !== project || src.seq !== yamlLoadSeq.current) {
      autodraftInFlight.current = false; // 未进入在飞段，就地释放锁
      message.warning(intl.formatMessage({ id: 'settings.project.yamlNotConfirmed' }));
      return;
    }
    setAutodraftLoading(true);
    try {
      const result = await autodraftVerifyYaml(project, overwrite);
      // 在飞切项目归属对账（code-review item a7e6087e48eb，比照 handleRegenerate
      // 的 projectRef 对账 49e4dcb57ead）：自动起草是同步长请求（HTTP 线程内数
      // 分钟），await 恢复期间用户已切换项目时，旧项目的「已生成 regression 段」
      // 等结果提示会直接落在新项目视图上且无项目名限定。结果只播提示不回写任何
      // state/草稿（无数据错写面），静默跳过提示，finally 仍释放锁与 loading 态。
      if (projectRef.current !== project) return;
      // [fenix-ignore:06171bc90845] 自动起草端点只落 AdminStore 信号即回 dispatched（契约数分钟后由 Administrator 后台生成写盘），此刻重载取回的仍是生成前旧内容、对「后台完成后的陈旧草稿覆盖」窗口无防护——该窗口由端点文案引导的「重新加载」承担
      if (result.ok) {
        if (result.status === 'dispatched') {
          message.success(result.message);
        } else {
          message.info(result.message);
        }
      } else {
        message.error(result.message || intl.formatMessage({ id: 'settings.project.autodraftFailed' }));
      }
    } catch (e) {
      const errorMessage = e instanceof Error ? e.message : String(e);
      message.error(intl.formatMessage({ id: 'settings.project.autodraftFailedWith' }, { msg: errorMessage }));
    } finally {
      setAutodraftLoading(false);
      autodraftInFlight.current = false;
    }
  };

  // AI 自动生成按钮（code-review item fea8e2e7e184）：旧实现以两层嵌套三元
  // 表达「起草确认 / 覆盖确认 / 加载中不渲染」三分支，违反前端禁止嵌套三元
  // 规则，比照同族 QualityPanel renderOcrStatus 抽 helper 以 if/else 表达。
  // 确认弹窗+按钮的公共 JSX 收敛为单份渲染、两分支只给参数（code-review item
  // 74b93b8f589c，比照 index.tsx createStackedTabSave 工厂收敛口径）
  const renderAutodraftConfirmButton = (confirm: {
    title: string;
    description: string;
    okText: string;
    overwrite: boolean;
  }) => (
    <Popconfirm
      title={confirm.title}
      description={confirm.description}
      okText={confirm.okText}
      cancelText={intl.formatMessage({ id: 'common.cancel' })}
      onConfirm={() => handleAutodraft(confirm.overwrite)}
    >
      <Button
        style={{ marginLeft: 8 }}
        loading={autodraftLoading}
        // 在飞加载/保存期间禁用（与同区「插入模板」「重新加载」「保存」
        // 同口径）：起草/覆盖决定须基于最新一次加载的对账结果
        disabled={yamlLoading || yamlSaving}
        data-testid="verify-yaml-autodraft"
      >
        {intl.formatMessage({ id: 'settings.project.autodraftBtn' })}
      </Button>
    </Popconfirm>
  );

  const renderAutodraftButton = () => {
    // 加载失败态不渲染（code-review item 44158c6b9fc0）：与错误 Alert「重试
    // 成功前请勿插入模板保存」引导及 handleAutodraft 的 yamlLoadError 守卫
    // 同口径——失败态下确认弹窗点了必然被 warning 拦下，先渲染可点按钮只是
    // 多一步无效确认交互（yamlLoading 在飞时仍按下方分支以 disabled 呈现）
    if (yamlLoadError && !yamlLoading) {
      return null;
    }
    if (!yamlExists && !yamlLoading) {
      return renderAutodraftConfirmButton({
        title: intl.formatMessage({ id: 'settings.project.draftTitle' }),
        description: intl.formatMessage({ id: 'settings.project.draftDesc' }),
        okText: intl.formatMessage({ id: 'settings.project.draftOk' }),
        overwrite: false,
      });
    }
    if (yamlExists) {
      return renderAutodraftConfirmButton({
        title: intl.formatMessage({ id: 'settings.project.overwriteTitle' }),
        description: intl.formatMessage({ id: 'settings.project.overwriteDesc' }),
        okText: intl.formatMessage({ id: 'settings.project.overwriteOk' }),
        overwrite: true,
      });
    }
    return null;
  };

  return (
    <div>
      <h3>{intl.formatMessage({ id: 'settings.project.title' }, { name: project })}</h3>
      <Text type="secondary">{intl.formatMessage({ id: 'settings.project.desc' })}</Text>
      <Card style={{ marginTop: 12 }}>
        <h3 style={{ marginTop: 0 }}>{intl.formatMessage({ id: 'settings.project.profileTitle' })}</h3>
        <Text type="secondary">
          {intl.formatMessage({ id: 'settings.project.profileDesc' })}
        </Text>
        {/* 中英双编辑区（project-description-bilingual）：展示侧按界面语言档选择
            所填语言，另一语言留空时回退显示对方——回退提示只在「本语言空、对方
            有值」时出现，两语言皆空不提示（面板占位符已表达） */}
        <Text type="secondary" style={{ display: 'block', marginTop: 12 }}>
          {intl.formatMessage({ id: 'settings.project.profileTitleZh' })}
        </Text>
        <TextArea
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          placeholder={intl.formatMessage({ id: 'settings.project.profilePlaceholder' })}
          autoSize={{ minRows: 4, maxRows: 8 }}
          // AI 重新生成在飞期间禁止编辑（code-review item 7c0c84106f76，与
          // PromptsPanel cbd7e62160ec / SelfReviewPanel 5a7bb5de4335 同口径）：
          // 生成成功落盘后 setDescription(result.description) 无条件覆盖草稿，
          // 在飞键入的内容不在提交载荷里，会被静默丢失。
          disabled={loading}
          style={{ marginTop: 4 }}
        />
        {!description.trim() && descriptionEn.trim() ? (
          <Text type="secondary" style={{ display: 'block', fontSize: 12, marginTop: 4 }}>
            {intl.formatMessage({ id: 'settings.project.profileZhMissing' })}
          </Text>
        ) : null}
        <Text type="secondary" style={{ display: 'block', marginTop: 12 }}>
          {intl.formatMessage({ id: 'settings.project.profileTitleEn' })}
        </Text>
        <TextArea
          value={descriptionEn}
          onChange={(e) => setDescriptionEn(e.target.value)}
          placeholder={intl.formatMessage({ id: 'settings.project.profilePlaceholderEn' })}
          autoSize={{ minRows: 4, maxRows: 8 }}
          disabled={loading}
          style={{ marginTop: 4, marginBottom: 16 }}
        />
        {!descriptionEn.trim() && description.trim() ? (
          <Text type="secondary" style={{ display: 'block', fontSize: 12, marginTop: -12, marginBottom: 16 }}>
            {intl.formatMessage({ id: 'settings.project.profileEnMissing' })}
          </Text>
        ) : null}
        <div style={{ display: 'flex', justifyContent: 'space-between' }}>
          {/* 比照「插入模板」口径（code-review item ebece58414b8）：简介草稿与已
              保存值不一致时，AI 生成会覆盖未保存的手工修改并直接落盘，先弹确认；
              草稿与已保存一致时行为不变。判脏口径与 usePanelDirty 探针一致
              （任一语言有未保存改动即脏） */}
          {/* 两入口互斥禁用（code-review item 74966bf8a784）：AI 生成与保存共用
              descWriteInFlight 同帧锁（44d1fc0fef6a），任一方向在飞期间另一按钮
              仍可点、点击会在 handleSave/handleRegenerate 入口被锁静默吞掉（无
              请求也无提示，用户无从区分「已提交」与「被忽略」）——比照 yaml 侧
              自动起草按钮 disabled={yamlLoading || yamlSaving} 口径互禁，被拦
              动作在视觉层即不可发起 */}
          {description !== descriptionSourceRef.current.baseline ||
          descriptionEn !== descriptionSourceRef.current.baselineEn ? (
            <Popconfirm
              title={intl.formatMessage({ id: 'settings.project.regenConfirmTitle' })}
              description={intl.formatMessage({ id: 'settings.project.regenConfirmDesc' })}
              okText={intl.formatMessage({ id: 'settings.project.overwrite' })}
              cancelText={intl.formatMessage({ id: 'common.cancel' })}
              onConfirm={handleRegenerate}
            >
              <Button loading={loading} disabled={saving || loading}>
                {intl.formatMessage({ id: 'settings.project.autodraftBtn' })}
              </Button>
            </Popconfirm>
          ) : (
            <Button onClick={handleRegenerate} loading={loading} disabled={saving || loading}>
              {intl.formatMessage({ id: 'settings.project.autodraftBtn' })}
            </Button>
          )}
          <Button type="primary" onClick={handleSave} loading={saving} disabled={saving || loading}>
            {intl.formatMessage({ id: 'common.save' })}
          </Button>
        </div>
      </Card>

      {/* verify.yaml 为项目级文件：验证契约查看与编辑 */}
      {project ? (
        <div ref={verifySectionRef}>
        <Card style={{ marginTop: 16 }} data-testid="verify-yaml-section">
          <h3 style={{ marginTop: 0 }}>{intl.formatMessage({ id: 'settings.project.verifyTitle' })}</h3>
          <Text type="secondary">
            {intl.formatMessage({ id: 'settings.project.verifyDescA' })}
            <code>.fenix/verify.yaml</code>
            {intl.formatMessage({ id: 'settings.project.verifyDescB' })}
            {intl.formatMessage({ id: 'settings.project.verifyDescC' })}
          </Text>
          {!yamlExists && !yamlLoading && !yamlLoadError && (
            <Alert
              style={{ marginTop: 8 }}
              type="info"
              showIcon
              message={intl.formatMessage({ id: 'settings.project.yamlMissing' })}
              data-testid="verify-yaml-missing-alert"
            />
          )}
          {yamlLoadError && !yamlLoading && (
            <Alert
              style={{ marginTop: 8 }}
              type="warning"
              showIcon
              message={intl.formatMessage({ id: 'settings.project.yamlLoadErrorAlert' })}
              action={
                <Button size="small" type="link" onClick={() => loadVerifyYaml()}>
                  {intl.formatMessage({ id: 'common.retry' })}
                </Button>
              }
              data-testid="verify-yaml-load-error-alert"
            />
          )}
          <TextArea
            ref={yamlTextareaRef}
            data-testid="verify-yaml-textarea"
            value={yamlDraft}
            onChange={(e) => applyYamlDraft(e.target.value)}
            // 保存/加载在飞期间禁止编辑（code-review item c7bebaae7eb7，与
            // PromptsPanel cbd7e62160ec / SelfReviewPanel 5a7bb5de4335 同口径）：
            // 在飞键入的内容不在本次提交里，静默回写仅靠草稿保护分支兜底，
            // 会多出一条「已保留您的编辑」提示。
            disabled={yamlLoading || yamlSaving || templateLoading}
            placeholder={intl.formatMessage({ id: 'settings.project.yamlPlaceholder' })}
            autoSize={{ minRows: 12, maxRows: 28 }}
            style={{ marginTop: 12, fontFamily: 'monospace' }}
          />
          <div style={{ marginTop: 12, display: 'flex', justifyContent: 'space-between' }}>
            <div>
              {yamlDraft.trim() ? (
                <Popconfirm
                  title={intl.formatMessage({ id: 'settings.project.templateOverwriteTitle' })}
                  description={intl.formatMessage({ id: 'settings.project.templateOverwriteDesc' })}
                  okText={intl.formatMessage({ id: 'settings.project.overwrite' })}
                  cancelText={intl.formatMessage({ id: 'common.cancel' })}
                  onConfirm={handleInsertTemplate}
                >
                  <Button data-testid="verify-yaml-template" disabled={yamlLoading || yamlSaving || templateLoading}>
                    {intl.formatMessage({ id: 'settings.project.insertTemplate' })}
                  </Button>
                </Popconfirm>
              ) : (
                <Button
                  onClick={handleInsertTemplate}
                  disabled={yamlLoading || yamlSaving || templateLoading}
                  data-testid="verify-yaml-template"
                >
                  {intl.formatMessage({ id: 'settings.project.insertTemplate' })}
                </Button>
              )}
              {/* AI 自动生成按钮（渲染逻辑抽 renderAutodraftButton，见其注释） */}
              {renderAutodraftButton()}
              <Button
                style={{ marginLeft: 8 }}
                onClick={() => loadVerifyYaml()}
                // 加载/保存在飞期间禁用（code-review item c7bebaae7eb7）：在飞
                // 重复加载会自增 yamlLoadSeq 使并发响应互相过期，与保存触发的
                // 静默重载竞态；与同族面板在飞禁输口径对齐
                disabled={yamlLoading || yamlSaving}
                data-testid="verify-yaml-reload"
              >
                {intl.formatMessage({ id: 'settings.project.reload' })}
              </Button>
            </div>
            <Button
              type="primary"
              loading={yamlSaving}
              disabled={yamlLoading || yamlSaving || !project}
              onClick={handleYamlSave}
              data-testid="verify-yaml-save"
            >
              {intl.formatMessage({ id: 'settings.project.yamlSaveBtn' })}
            </Button>
          </div>
        </Card>
        </div>
      ) : (
        <Card style={{ marginTop: 16 }}>
          <Text type="secondary">
            {intl.formatMessage({ id: 'settings.project.projectScopeA' })}
            <code>.fenix/verify.yaml</code>
            {intl.formatMessage({ id: 'settings.project.projectScopeB' })}
          </Text>
        </Card>
      )}
    </div>
  );
}
