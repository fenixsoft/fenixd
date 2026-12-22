# CLAUDE.md — Fenix Harness 项目约定

## 临时文件与测试截图

测试生成的截图和其他临时文件，放到 `.history` 目录（已在 .gitignore 中排除，不提交）。

## 知识消费纪律（index-first）

- 接手排查 / 立项 / 实现类任务时，先读 `spec/knowledge/index.md`（知识真相源总目录，按能力域组织）判断相关能力域；命中相关域则下钻 `spec/knowledge/domains/<域>/_domain.md` 与相关能力页后再动手；未命中可跳过，不要为走流程而全量阅读。项目尚无 `spec/knowledge/` 目录时静默跳过。
- 值得沉淀的排查 / 立项结论投递 `spec/knowledge/_inbox/`（回填纪律预告：该目录与消费链路由 SPEC `add-knowledge-inbox-pipeline` 提供）——目录尚不存在时先不投递，也不要自行创建。

## 发布与打 tag（Release 正文 = tag 附注）

`.github/workflows/release.yml` 把 **tag 的附注（annotated tag message）原样作为 GitHub Release 正文**发布，GitHub 自动生成的 What's Changed 与对比链接只追加在其后；官网 community「近期动态」读的也是这份 Release。**轻量 tag（无附注）会被 publish 作业拒绝发布**——打 tag 的那一刻就是写版本说明的时刻，不要先推一个空 tag 再补。

- **只打附注 tag**：`git tag -a vX.Y.Z -F <说明文件> --cleanup=whitespace`（短说明可 `-m`），禁止 `git tag vX.Y.Z` 轻量 tag。版本号规则不变（`v*`；release.yml 以 tag 名为制品版本号）。`--cleanup=whitespace` 不能省：`git tag` 默认的 `strip` 清理模式会把以 `#` 开头的行当注释删掉，Markdown 的 `## 变更` 标题会在 Release 正文里消失。
- **说明写给升级的用户看，中英双语**（Markdown）：中文段在前，单独一行 `---` 分隔，英文段在后，两段结构相同；官网 community「近期动态」按界面语言取对应段（没有英文段时英文界面回落中文）。每段建议 3–10 行：
  1. 首行一句话定位本版：功能版 / 修复版 / 适配版 / 联调版，冒号衔接（`vX.Y.Z：修复版：…` / `vX.Y.Z: Fix release: …`）；
  2. `## 变更` / `## Changes` 列表：用户可感知的变化 + 影响（命令 / 面板 / 行为），一条一行；纯内部重构、测试、文档、知识库回写类提交不列；
  3. `## 兼容` / `## Compatibility`：破坏性变更、最低配套版本（DSH / dsh-plugins）、需要用户动作的迁移步骤；没有就写「无」/ `No breaking changes`。
  **不用破折号「——」**：定位句用冒号，句内用逗号或括号（官网与帮助文档同一口径）。写不出第 2 条往往说明这一版没必要发：先回答"用户为什么要升级"。
- **已发布后修正说明**：只改正文用 `gh release edit vX.Y.Z --notes-file <文件>`；改附注要删 tag 重打（`git tag -d` → `git push origin :refs/tags/vX.Y.Z` → 重打重推），会重跑整条流水线，非必要不走。
- 发版前确认 main 全绿、`install.sh` / `install.ps1` 路径未被本版改动波及（pack-smoke 作业会拦，但提前看省一轮）。
