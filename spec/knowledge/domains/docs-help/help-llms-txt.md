# llms.txt agent 可读文档索引

<!-- knowledge: capability=help-llms-txt rev=1
     sources=spec/changes/expand-help-docs-coverage-ux -->

`docs/help/llms.txt` 是帮助文档集面向 agent 读者的目录通道：为自动化读者提供与人类 README 等价的文档全集入口，每篇一条「相对路径 + 一句话简介」，静态入库，agent 与人都能直接读取。

## 规则

- 产物形态：`docs/help/llms.txt` 为生成器产出的静态产物入库，**勿手工编辑**；文件头部注明生成方式与再生成指令。索引记录数与帮助文档全集篇数恒相等（当前 21 篇）。
- 收录口径：收录 `docs/help/` 文档全集（含根级 README），排除 `images/`、`en/`（英文覆盖层，agent 直接按 `en/<路径>` 读）、`CHANGELOG.md` 与 llms.txt 自身（`docs/install.md` 不在 `docs/help/` 下，自然不收录）；索引记录集合与文档全集**双向一致**——不多收录、不漏收录。
- 简介单源：每篇简介取自 README 分组目录表的一句话描述（生成器解析 README 表格获得），不维护第二份描述；README 自身等表外根级文档由生成器内置固定简介兜底，不因表外条目失败。
- 生成与校验双模式：`scripts/gen_llms_txt.py` 无参数运行按当前文档全集重写 llms.txt；`--check` 模式将现有文件与重新生成内容逐行比对，不一致非零退出并列出差异。
- 门禁接入：覆盖断言用例与 `--check` 用例与 docs lint 同在 `tests/test_docs_lint.py`，随 pytest full-suite 门执行——帮助文档集的增删必须在同一轮重新生成 llms.txt，不存在「红着过门」。

## 关键行为

- 新增/移除帮助文档后的标准动作：运行 `scripts/gen_llms_txt.py`（python3 入口）重新生成并入库；漏跑由 full-suite 门的覆盖断言与 `--check` 双保险拦截，差异输出列出未收录/多收录的文档路径。

## 代码锚点

- 生成器单源：`scripts/gen_llms_txt.py`（collect_docs / parse_readme_descriptions / generate / main）
- 覆盖断言与漂移校验用例：`tests/test_docs_lint.py`（test_llms_txt_covers_all_docs_bidirectionally / test_gen_llms_txt_check_detects_drift / test_llms_txt_fallback_for_off_table_docs）

## 溯源

- 2026-12-03 expand-help-docs-coverage-ux（spec/changes/expand-help-docs-coverage-ux/） — 建立本能力：llms.txt 静态索引产物（全集 21 篇）、生成 + --check 双模式生成器、README 表格简介单源与表外固定简介兜底、覆盖断言随 full-suite 门
