import { PageContainer } from '@ant-design/pro-components';
import { Alert, Button, Space } from 'antd';
import { useCallback, useEffect, useRef, useState } from 'react';
// 文案经 useIntl（add-framework-i18n-zh-en 3.4：本页自有静态中文文案迁 i18n 目录）
import { useIntl, useModel } from '@umijs/max';
import { PageTitleBar, TitleBarNum } from '@/components/PageTitleBar';
import { getOverview } from '@/services/dashboard';
import type { OverviewData } from '@/services/dashboard';
import IntroduceRow from './components/IntroduceRow';
// 项目清单改台账表格（2026-11-06 用户指令：呈现对齐 v2 overview 台账磁贴；
// 行为契约不变——乐观删除/菜单同步/错误态语义/跳转本产项目页）
import ProjectTable from './components/ProjectTable';

// dashboard-sse-refresh 3.3：overview 轮询 2s → 30s 心跳校准 + visibilitychange 补刷
// 心跳常量与 spec 列表/详情页共用单源（code-review item 0f1ca17ed327）
import { HEARTBEAT_MS } from '@/utils/refreshPolicy';

export default function OverviewPage() {
  const intl = useIntl();
  const [data, setData] = useState<OverviewData | null>(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  // 侧边栏「项目」子菜单数据源自启动时 getInitialState（此后永不自更新），
  // overview 是项目全集的最新来源——用 setInitialState 保持菜单与列表一致
  const { setInitialState } = useModel('@@initialState');
  // 在飞删除的项目名（ref：load 回调闭包读取，不进依赖避免重建 load→重挂 effect）
  const deletingRef = useRef<Set<string>>(new Set());
  // item 370293e2857d: load 自增请求序号——30s 心跳、visibilitychange 补刷、
  // ProjectCards onChanged 多处触发的 load 可并发在飞，响应到达顺序不保证，较早
  // 发出的响应后到会把旧 projects/totals 与 setInitialState 菜单写回覆盖新数据。
  // 仿 activities 页（fix 01635701025b）loadSeqRef：
  // 仅最新一次请求允许落状态，过期响应（含其失败与收尾置位）直接丢弃
  const loadSeqRef = useRef(0);

  const load = useCallback(async () => {
    const seq = ++loadSeqRef.current;
    try {
      const d = await getOverview();
      // 写回前复核序号：过期请求不改写任何状态（data 与菜单均不覆盖）
      if (seq !== loadSeqRef.current) return;
      // item 39c82428bd37: 契约漂移守卫（对齐 OrgGrid zones / shared.isSpecInList
      // 既有 Array.isArray 口径）：200 但缺 projects 或漂移为非数组时，空归一会经
      // setInitialState 把全局侧边栏「项目」子菜单整体清空（菜单是全局消费者，
      // 影响面溢出本页）——不推进 data 与菜单，保留既有展示，等下次合法响应自愈
      if (!Array.isArray(d.projects)) {
        setError('');
        return;
      }
      // 删除在飞期间（后端 stop_daemon 轮询可达 30s）overview 仍返回该项目，
      // 心跳/visibilitychange 补刷会把它刷回列表——过滤在飞删除项，
      // 直到删除落定（settleProjectLocal）后才恢复采用服务端真值
      const projects = d.projects.filter((p) => !deletingRef.current.has(p.name));
      // [fenix-ignore:1a02afbcf833] 在飞删除窗口内 totals/token_usage 仍含被删项目：无可靠 per-project 分解可扣减（spec_updated_today/week 只进 totals 不进摘要，降级项目不进 totals），近似扣减反会引入错数；轮询落定后自愈，属乐观 UI 已知瞬态折衷
      setData({ ...d, projects });
      // 菜单校准：自动发现/他端删除后，侧边栏子菜单跟随最新项目全集
      const names = projects.map((p) => p.name);
      // 项目全集与上次完全相同时返回 prev，避免 30s 心跳/visibilitychange 补刷
      // 以新对象触发 @@initialState 消费者（布局/菜单）周期性无效重渲染
      // 显式注解 prev：.umi 生成类型缺失时该回调参数无法获得上下文类型（避免新增 TS7006）
      setInitialState((prev: { projects?: string[] } | undefined) => {
        const prevProjects = prev?.projects;
        if (
          prevProjects &&
          prevProjects.length === names.length &&
          prevProjects.every((n, i) => n === names[i])
        ) {
          return prev;
        }
        return { ...(prev || { projects: [] }), projects: names };
      });
      setError('');
    } catch (e) {
      // 过期请求的失败同样不落状态，防旧错误提示覆盖新请求结果
      if (seq !== loadSeqRef.current) return;
      // fix-dashboard-fault-isolation 3.1：请求失败 MUST NOT 清空已成功加载的
      // data——错误提示叠加在既有数据之上，刷新失败不清空已展示的项目卡片与 totals
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      // 收尾置 false 同样纳入序号守卫（对齐 activities 页 fix 9fc948945fc7）：
      // 旧请求后完成时不抢在并发中的新请求之前撤掉加载指示
      if (seq === loadSeqRef.current) setLoading(false);
    }
  }, [setInitialState]);

  // 乐观摘除：删除确认后立即从列表与侧边栏菜单移除该项目，
  // 不等后端 stop_daemon 轮询收尾（失败由 load() 重拉回滚）
  const removeProjectLocal = useCallback(
    (name: string) => {
      deletingRef.current.add(name);
      setData((prev) => (prev ? { ...prev, projects: prev.projects.filter((p) => p.name !== name) } : prev));
      setInitialState((prev) => ({
        ...(prev || { projects: [] }),
        projects: (prev?.projects || []).filter((n) => n !== name),
      }));
    },
    [setInitialState],
  );

  // 删除落定（成功或失败）：解除在飞标记，随后的 load() 重新采用服务端真值
  const settleProjectLocal = useCallback((name: string) => {
    deletingRef.current.delete(name);
  }, []);

  useEffect(() => {
    void load();
    // 30s 心跳校准：overview 仍作为本地统计的校准源（SSE 断线时心跳兜底）。
    // SSE 增量事件（state/refresh/run_meta）不再逐事件重拉 overview（2s→30s）。
    // item 2056f1d0624f：心跳受可见性门控——页面隐藏时 clearInterval 暂停，
    // 恢复可见时重启定时器并立即补刷，避免长驻后台标签持续消耗 daemon。
    // consolidate-alerts-to-ops-page 4.3：告警横幅整面退役——本页不再订阅
    // SSE / 不再拉取 /api/alerts（告警感知面收敛到运维菜单徽标 + 运维页，
    // 见 hooks/useOpsAlertBadge），仅保留 30s 心跳 + 可见性门控。
    // item 46343b1e351d / ebbe928def9a：挂载即处于隐藏态（后台标签中直接打开）
    // 时不建心跳定时器，仅注册事件监听——visibilitychange 永不到达的初态下
    // 无条件建表会让 30s 轮询从挂载起空转；恢复可见由 onVisible 重启并补刷，
    // 与 useOpsAlertBadge.startFallback 的可见性初判口径对齐。
    let hb: ReturnType<typeof setInterval> | undefined;
    if (document.visibilityState === 'visible') {
      hb = setInterval(() => void load(), HEARTBEAT_MS);
    }
    const onVisible = () => {
      if (document.visibilityState === 'visible') {
        clearInterval(hb);
        hb = setInterval(() => void load(), HEARTBEAT_MS);
        void load();
      } else {
        clearInterval(hb);
      }
    };
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      clearInterval(hb);
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, [load]);

  // 主体分支按 if/else 返回（code-review item 0f1b0be7332c 先例）：「壳先出、
  // 数据后填」（add-dashboard-shell-first-loading 4.1 / D2）——占位判定唯一键
  // data === null，原 `if (loading && !data)` 整卡 Spin 分支退役（页面框架
  // KPI 卡位与台账表头首帧渲染，loading 只作 ProjectTable 内联覆盖层）。
  const renderBody = () => {
    if (data === null) {
      // 首载失败（error && data === null）：数据区由上方错误 Alert（含重试）
      // 承载，不再渲染占位表体（原 Spin 卡位；30s 心跳/重试随数据恢复自愈）
      if (error) return null;
      return (
        <Space direction="vertical" size={16} style={{ width: '100%' }}>
          {/* totals=null：KPI 数值缺口显「—」（null 口径红线，IntroduceRow
              可空改造见 components/IntroduceRow.tsx） */}
          <IntroduceRow totals={null} tokenRecent={[]} />
          {/* playgroup 常驻面板已整体移除（add-integration-verify playgroup-panel
              REMOVED：工位观察职责收敛到集成验证时间轴节点与弹窗），本页不再
              渲染任何 playgroup 区块（含空态占位） */}
          <ProjectTable
            projects={[]}
            loading={loading}
            onChanged={() => void load()}
            onProjectRemoved={removeProjectLocal}
            onProjectSettle={settleProjectLocal}
          />
        </Space>
      );
    }
    return (
      <Space direction="vertical" size={16} style={{ width: '100%' }}>
        <IntroduceRow totals={data.totals} tokenRecent={data.token_usage?.recent ?? []} />
        <ProjectTable
          projects={data.projects}
          onChanged={() => void load()}
          onProjectRemoved={removeProjectLocal}
          onProjectSettle={settleProjectLocal}
        />
      </Space>
    );
  };

  return (
    // overview-page 标记类：页级 chrome 作用域挂点（settings-page 同族模式），
    // global.less 借 :has() 定向 ant-layout-content 顶衬（2026-11-05 顶呼吸带）
    <div className="overview-page">
      {/* 统一标题栏声明（unified-page-title-bar 2.1）：standalone 顶栏承载、
          embed/移动端自动落内容区首行；PageContainer 只留容器本体（留白单源），
          页头全站退役 */}
      <PageTitleBar
        title={intl.formatMessage({ id: 'overview.title' })}
        subtitle={
          data ? (
            <>
              {intl.formatMessage({ id: 'overview.subtitle.monitoringPrefix' })}
              <TitleBarNum>{data.projects.length}</TitleBarNum>
              {intl.formatMessage({ id: 'overview.subtitle.monitoringSuffix' })}
            </>
          ) : undefined
        }
      />
      <PageContainer title={false} breadcrumbRender={false} pageHeaderRender={false}>
      {error ? (
        <Alert
          type="error"
          showIcon
          style={{ marginBottom: 16 }}
          message={intl.formatMessage({ id: 'overview.error.loadFailed' })}
          description={error}
          action={
            <Button size="small" onClick={() => void load()}>
              {intl.formatMessage({ id: 'common.retry' })}
            </Button>
          }
        />
      ) : null}

      {renderBody()}
      </PageContainer>
    </div>
  );
}
