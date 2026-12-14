// 集成验证工位形态选择器纯函数单测（add-iv-workstation-flavors 2.2）。
//
// 覆盖：capability→形态映射（顺序与 windows 恒在）、仅 windows → 无选择器、
// 配置缺省选中、配置越界/非法回退 windows。
// 运行：cd core/dashboard/static && node --test tests/ivFlavorSelector.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  ivFlavorOptions,
  selectIvFlavor,
  isIvFlavor,
  IV_FLAVOR_VALUES,
} from '../src/utils/ivFlavor.ts';

test('形态常量与合法值集合', () => {
  assert.deepEqual([...IV_FLAVOR_VALUES], ['windows', 'windows-ssh', 'linux-ssh', 'android']);
  assert.equal(isIvFlavor('android'), true);
  assert.equal(isIvFlavor('macos'), false);
  assert.equal(isIvFlavor(null), false);
});

test('capabilities → 可用形态：windows 恒在首位，能力键为真才追加', () => {
  assert.deepEqual(ivFlavorOptions(null), ['windows']);
  assert.deepEqual(ivFlavorOptions(undefined), ['windows']);
  assert.deepEqual(ivFlavorOptions({}), ['windows']);
  assert.deepEqual(
    ivFlavorOptions({ windows_ssh: true }),
    ['windows', 'windows-ssh'],
  );
  assert.deepEqual(
    ivFlavorOptions({ windows_ssh: false, linux_ssh: true, android: true }),
    ['windows', 'linux-ssh', 'android'],
  );
  assert.deepEqual(
    ivFlavorOptions({ windows_ssh: true, linux_ssh: true, android: true }),
    ['windows', 'windows-ssh', 'linux-ssh', 'android'],
  );
});

test('仅 windows 可用时选项长度为 1（确认层不渲染选择器）', () => {
  assert.equal(ivFlavorOptions(null).length, 1);
  assert.equal(ivFlavorOptions({ linux_ssh: false }).length, 1);
});

test('配置缺省选中：配置值在可用选项内则取配置', () => {
  const options = ivFlavorOptions({ linux_ssh: true });
  assert.equal(selectIvFlavor(options, 'linux-ssh'), 'linux-ssh');
  assert.equal(selectIvFlavor(options, 'windows'), 'windows');
});

test('配置越界/非法回退 windows', () => {
  const options = ivFlavorOptions({ linux_ssh: true });
  assert.equal(selectIvFlavor(options, 'android'), 'windows'); // 未就绪形态
  assert.equal(selectIvFlavor(options, 'macos'), 'windows');
  assert.equal(selectIvFlavor(options, undefined), 'windows');
  assert.equal(selectIvFlavor(['windows'], 'linux-ssh'), 'windows');
});
