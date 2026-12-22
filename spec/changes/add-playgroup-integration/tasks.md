## Deliverables

```yaml
- path: core/dashboard/data/playgroup.py
  kind: new
- path: core/dashboard/routes/playgroup_routes.py
  kind: new
- path: core/dashboard/server.py
  kind: modify
- path: core/dashboard/static/src/pages/overview/components/PlaygroupPanel.tsx
  kind: new
- path: core/dashboard/static/src/pages/overview/index.tsx
  kind: modify
- path: core/dashboard/static/src/locales/zh-CN.ts
  kind: modify
- path: core/dashboard/static/src/locales/en-US.ts
  kind: modify
- path: skills/fenix-playgroup/SKILL.md
  kind: new
- path: docs/help/guides/21-playgroup-workstation.md
  kind: new
- path: docs/help/guides/08-dashboard.md
  kind: modify
- path: tests/test_dashboard_playgroup.py
  kind: new
- path: tests/test_core_playgroup_decoupling_guard.py
  kind: new
- path: core/dashboard/static/dist/index.html
  kind: reference
```

## 1. 后端数据面（探测 + 日志）

- [x] 1.1 新建 `core/dashboard/data/playgroup.py`：registry 探测（`~/.fenix-playgroup/registry.json` 存在性+解析）、`python3 -m playgroup describe --json` 子进程封装（cwd=`/root/fenixd-playgroup`，5s 超时；超时/installed:false/文件缺失统一映射"未安装"语义）、进程内 TTL 60s 缓存、JSONL 尾部读取（默认 50 条倒序，坏行跳过并计 skipped，纯只读不写不截断）
- [x] 1.2 新建 `core/dashboard/routes/playgroup_routes.py`：`GET /api/playgroup/summary`、`GET /api/playgroup/logs/<endpoint>`、viewer 同源反代 `/api/playgroup/viewer/<endpoint>/`（仅转发 registry 登记的 viewer 地址，非登记地址返回 4xx 防 SSRF；noVNC websocket 透传尽力实现，受阻则按 design D3 回退并在代码注释与 docs 注明）；在 `core/dashboard/server.py` 注册路由（沿既有 routes 惯例与鉴权）
- [x] 1.3 新建 `tests/test_dashboard_playgroup.py`：探测双面语义（缺失/损坏/超时/installed:false→未安装）、TTL 缓存、JSONL 坏行容忍与 skipped 计数、API 未安装返回 200+空载荷、反代 SSRF 拒绝；探测路径以参数注入便于测试隔离

## 2. 前端条件面板

- [x] 2.1 新建 `core/dashboard/static/src/pages/overview/components/PlaygroupPanel.tsx`：条件挂载（summary 未安装→渲染 null 整块隐藏）、工位状态卡（healthy/unreachable 降级样式、端点形态与 viewer 信息）、healthy 端点 viewer iframe（src 走同源反代路径）、JSONL 日志时间线（倒序、skipped 提示）；视觉对齐仓库根 `DESIGN.md` 宪法与 overview 既有组件风格
- [x] 2.2 在 `core/dashboard/static/src/pages/overview/index.tsx` 挂载 PlaygroupPanel；`src/locales/zh-CN.ts` 与 `en-US.ts` 成对登记全部双语键（无硬编码文案直出）

## 3. fenix-playgroup skill

- [x] 3.1 新建 `skills/fenix-playgroup/SKILL.md`：合法 frontmatter（name: fenix-playgroup + description 触发语义）；内容含探测首步（registry + describe 双面）、统一接口用法（describe/exec/drive、`--dump-dir` 留痕纪律、drive 默认 `--text-only`）、未命中回退 win-vm 基线车道指引（不报错终止）、凭据纪律（凭据只进 gitignored `.env`(0600)，不进日志/转录）；验证 frontmatter 可被解析
- [x] 3.2 注册用户级软链：`ln -sfn /root/fenix-harness/skills/fenix-playgroup ~/.claude/skills/fenix-playgroup`（指向主树最终路径；worktree 实现期内为悬空软链属预期，合并后解析），以 `readlink ~/.claude/skills/fenix-playgroup` 校验指向正确；docs 步骤中写明 install.sh 重跑为等效回退

## 4. 文档

- [x] 4.1 新建 `docs/help/guides/21-playgroup-workstation.md`：playgroup 消费方式（skill 用法与统一 CLI 接口）、dashboard 面板语义（状态卡/实况/时间线、未安装隐藏）、软链注册人工步骤与 install.sh 回退、远程访问 viewer 的 frp 透传注记（D3 回退场景）、凭据纪律；页面沿 docs/help 内容契约（元信息头「最后更新/适用版本」引言行、guides 组内序号顺延至 21、站内链接相对路径——full-suite 帮助文档机械检查器门检项）；在 `core/dashboard/server.py` 的 `HELP_DOC_ORDER` 登记新页（沿既有 guides 条目形态 `guides/21-playgroup-workstation.md`，递归注册守卫）；`docs/help/guides/08-dashboard.md` 增补 playgroup 条件面板小节

## 5. 解耦守卫与回归

- [x] 5.1 新建 `tests/test_core_playgroup_decoupling_guard.py`：扫描核心模块树（daemon/派发/验证车道）断言无对 playgroup 集成模块（data/playgroup、routes/playgroup_routes）的 import；含"模拟 playgroup 缺席环境"下核心测试抽样全绿用例（探测路径注入为不存在）
- [x] 5.2 运行新增测试套件与受影响核心测试抽样，确认全绿；确认 playgroup 缺席机器语义（未安装→200 空载荷+面板隐藏）无核心车道失败

## 6. 真工位验证场景接线

- [x] 6.1 冒烟预演 spec 场景命令：在 `/root/fenixd-playgroup` 下执行 `python3 -m playgroup exec win11 -- hostname` 与 `python3 -m playgroup drive win11 -- get_desktop_state`（只读操作），确认 JSONL 留痕生成、`GET /api/playgroup/logs/win11` 可见这两条记录、dashboard 面板渲染时间线；win11 不可用时按 spec 场景走 env 豁免留痕路径并记录（不计失败）
