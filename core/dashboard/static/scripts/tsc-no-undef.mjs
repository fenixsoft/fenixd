#!/usr/bin/env node
// tsc-no-undef.mjs — dashboard 静态工程「未定义标识符」门禁（TS2304 / TS2552）。
//
// 背景（2026-12-22 v0.2.33 实证）：add-dashboard-shell-first-loading 退役面板级 Spin
// 时把 Spin 从 antd import 摘掉，却留下了更新进行态分支里的 <Spin size="small" />
// （UpdatePanel.tsx）。tsc 本可报 TS2304「Cannot find name 'Spin'」，但发布门禁只跑
// 源码扫描单测（node --test），构建器（umi/max）对自由变量只警告不失败 → v0.2.33
// 用户点「一键更新」时前端 ReferenceError 崩溃「Something went wrong. Spin is not
// defined」，而后端编排不受影响照常进行——更误导。
//
// 口径：全量 `tsc --noEmit` 当前有 130 处存量类型债（TS2305/TS2322 为主，多为 umi
// 生成类型未就绪的误报），本门禁只拦「未定义标识符」这一类会**直接**变成运行时
// ReferenceError 的错误；存量债清零后再升级为全量 typecheck（见 README 备注）。
// tsc 自身无法执行 / 被信号终止 → exit 2（门禁 fail-closed，不静默放行）。
import { spawnSync } from 'node:child_process';

const r = spawnSync('npx', ['tsc', '--noEmit', '--pretty', 'false'], {
  encoding: 'utf8',
  shell: process.platform === 'win32',
});
if (r.error || r.status === null) {
  console.error(`[typecheck:undef] tsc 无法执行：${r.error ? r.error.message : '被信号终止'}`);
  process.exit(2);
}
const out = `${r.stdout || ''}\n${r.stderr || ''}`;
const errorLines = out.split(/\r?\n/).filter((l) => /error TS\d+:/.test(l));
const undef = errorLines.filter((l) => /error TS(2304|2552):/.test(l));
if (undef.length) {
  console.error(`[typecheck:undef] 发现 ${undef.length} 处未定义标识符（会变成运行时 ReferenceError）：`);
  for (const l of undef) console.error(`  ${l}`);
  console.error('[typecheck:undef] 失败——补 import / 修正拼写后重跑。');
  process.exit(1);
}
console.log(`[typecheck:undef] 通过：0 处未定义标识符（其它存量类型错误 ${errorLines.length} 处不在本门禁范围）`);
