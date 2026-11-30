// 文案经 useIntl（i18n 修复轮 batch-S：本文件静态中文文案迁 i18n 目录）
import { useIntl } from '@umijs/max';
import { App, Button, Modal } from 'antd';
import { useRef, useState } from 'react';
import { syncConfigFromUser } from '@/services/dashboard';
import type { ConfigData } from '@/services/dashboard';

// 页标识 → 页签名：单一来源在无依赖共享模块 pageLabels.ts
// （code-review item e0b8f3aefec7：旧实现是手工副本，页签增删/改名会漂移；
// 且 `?? page` 回退会把内部 key 暴露到用户可见弹窗）。回退分支给出可控提示
// 而非裸 key。（code-review item 6df16f377728：改从共享模块导入——旧
// `from '../index'` 是 index → panels → button → index 模块循环的一环。）
import { PAGE_LABELS } from '../pageLabels';
import type { PageKey } from '../pageLabels';

interface SyncFromUserButtonProps {
  /** 当前项目名（项目级作用域才渲染本按钮） */
  project: string;
  /** 当前页签标识（决定只操作该页对应的设置键） */
  page: string;
  /** 同步/清空成功后回调（父组件用它回填表单） */
  onSynced: (config: ConfigData) => void;
}

/**
 * 「同步用户级设置」按钮（白色底，保存按钮左侧）：把用户级 config.yaml 中
 * 当前页签对应的设置值覆盖写入项目级。确认弹窗提供两个互斥操作——
 * · 覆盖：用户级值写入项目级（同步）；
 * · 清空：删除项目级该页签受管键，此后本项目直接沿用用户级配置/默认值
 *   （项目级不再显式覆盖，sources 回 "user"）。
 * 只影响当前页签的设置值（后端 _SYNC_PAGE_KEYS 白名单），其它页签不受影响。
 *
 * 用受控 Modal 而非 modal.confirm（本组件需同弹窗三按钮 + 独立 loading；
 * 且 JSX 渲染天然消费 <AntdApp> 上下文——code-review item 633923ee6b0b）。
 */
export default function SyncFromUserButton({ project, page, onSynced }: SyncFromUserButtonProps) {
  const { message } = App.useApp();
  const intl = useIntl();
  // 回退不再直接暴露内部 key（code-review item e0b8f3aefec7）。page 是运行时
  // 字符串，as PageKey 收窄后索引（code-review item 32ab875ddc2e）：未知 key
  // 索引结果为 undefined，仍走「当前页签」回退，运行时语义与直索引一致。
  const pageLabel = intl.formatMessage({
    id: PAGE_LABELS[page as PageKey] ?? 'settings.sync.currentTab',
  });
  const [open, setOpen] = useState(false);
  // 当前进行中的操作（互斥 loading；null = 空闲）
  const [busy, setBusy] = useState<null | 'sync' | 'clear'>(null);
  // 重入守卫（比照 useGatedFormPanel savingRef 口径，code-review item
  // 6fdb239a6d85）：setBusy 渲染生效存在 React 调度间隙，同帧内双击同一
  // 按钮、或先点「覆盖」再点「清空」可让写值与删键两个互斥动作并发在飞，
  // 落盘结果取决于到达顺序——经 ref 写读同帧原子短路，state 只负责视觉态。
  const inFlight = useRef(false);

  const runAction = async (action: 'sync' | 'clear') => {
    if (inFlight.current) return;
    inFlight.current = true;
    setBusy(action);
    try {
      const config = await syncConfigFromUser(project, page, action);
      if (action === 'sync') {
        message.success(
          intl.formatMessage(
            { id: 'settings.sync.done' },
            { label: pageLabel, project },
          ),
        );
      } else if (config.cleared == null || Object.keys(config.cleared).length === 0) {
        // cleared=null = 项目级 config.yaml 不存在；cleared={} = 文件存在但
        // 本页签没有可删受管键（后端 config_admin.py 特意区分两态）——都该
        // 提示「无需清空」而非「已清空」（code-review item f63f075c9262）。
        message.info(intl.formatMessage({ id: 'settings.sync.nothingToClear' }, { label: pageLabel }));
      } else {
        message.success(intl.formatMessage({ id: 'settings.sync.cleared' }, { label: pageLabel }));
      }
      setOpen(false);
      // 后端已写盘成功，回填回调失败不误报为「操作失败」（对齐 code-review
      // item 689fe8681e9a：写盘成功与前端刷新分开报告）
      try {
        onSynced(config);
      } catch (e) {
        message.warning(
          intl.formatMessage(
            { id: 'settings.sync.refreshFailed' },
            { msg: e instanceof Error ? e.message : String(e) },
          ),
        );
      }
    } catch {
      // 失败不关弹窗，用户可直接重试（对齐旧 confirm 行为）。toast 只给
      // 通用消息（code-review item 654c992e806a）：services/dashboard 抛出的
      // 错误文本含传输/后端细节（「响应不是合法 JSON（HTTP 500）」、proxy
      // HTML body、类栈文本等），原样上 toast 不友好且可能泄露内部信息。
      // 不落 console（曾留 console.error 供诊断，code-review item
      // 997b23216892 移除）：本按钮挂在全部设置面板上，settings 页 web
      // 场景默认携带 no_console_error 断言，失败路径一落 console 即确定性
      // 误报——与 PromptsPanel/SelfReviewPanel/useGatedFormPanel 同族口径。
      message.error(
        intl.formatMessage({
          id: action === 'sync' ? 'settings.sync.syncFailed' : 'settings.sync.clearFailed',
        }),
      );
    } finally {
      inFlight.current = false;
      setBusy(null);
    }
  };

  return (
    <>
      <Button onClick={() => setOpen(true)} data-testid={`sync-from-user-btn-${page}`}>
        {intl.formatMessage({ id: 'settings.sync.button' })}
      </Button>
      <Modal
        title={intl.formatMessage({ id: 'settings.sync.title' })}
        open={open}
        onCancel={() => setOpen(false)}
        // busy 中同步禁用右上角 X 与 ESC 收起，关闭口径与 maskClosable、
        // 页脚「取消」按钮一致（否则在飞操作的防关闭防护被旁路，用户会
        // 误以为操作已取消）
        closable={!busy}
        keyboard={busy === null}
        maskClosable={busy === null}
        footer={[
          <Button key="cancel" disabled={busy !== null} onClick={() => setOpen(false)}>
            {intl.formatMessage({ id: 'common.cancel' })}
          </Button>,
          <Button
            key="clear"
            data-testid={`clear-page-config-${page}`}
            loading={busy === 'clear'}
            disabled={busy !== null && busy !== 'clear'}
            onClick={() => runAction('clear')}
          >
            {intl.formatMessage({ id: 'settings.sync.clear' })}
          </Button>,
          <Button
            key="sync"
            type="primary"
            danger
            loading={busy === 'sync'}
            disabled={busy !== null && busy !== 'sync'}
            onClick={() => runAction('sync')}
          >
            {intl.formatMessage({ id: 'settings.sync.overwrite' })}
          </Button>,
        ]}
      >
        <div style={{ whiteSpace: 'pre-wrap' }}>
          {intl.formatMessage({ id: 'settings.sync.body' }, { label: pageLabel, project })}
        </div>
      </Modal>
    </>
  );
}
