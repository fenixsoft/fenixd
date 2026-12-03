# Spec Delta: help-llms-txt

## ADDED Requirements

### Requirement: llms.txt 静态文档索引

仓库 MUST 维护 `docs/help/llms.txt` 作为 agent 可读的文档通道，内容为帮助文档全集的目录索引：每篇文档一条记录，含相对路径与一句话简介（取自 README 分组目录表）。

`scripts/gen_llms_txt.py` MUST 提供两种模式：无参数生成（按 docs/help 当前文档全集重写 llms.txt）与 `--check` 校验（llms.txt 与文档全集不一致时非零退出并列出差异）。

#### Scenario: 生成覆盖全集
- **WHEN** 帮助文档全集为 N 篇时运行 `python3 scripts/gen_llms_txt.py`
- **THEN** `docs/help/llms.txt` 恰含 N 篇文档的索引记录且每条含相对路径与简介

#### Scenario: check 模式拦截漂移
- **WHEN** 新增帮助文档但未重新生成 llms.txt 后运行 `python3 scripts/gen_llms_txt.py --check`
- **THEN** 退出码非 0 且差异输出列出未收录的文档路径

### Requirement: llms.txt 覆盖断言

`tests/test_docs_lint.py` MUST 包含覆盖断言用例：`docs/help/llms.txt` 的索引记录集合与 `docs/help/` 文档全集（含根级 README 与 install.md，排除 images/、CHANGELOG.md 与 llms.txt 自身）双向一致；该断言随 pytest full-suite 门执行。

#### Scenario: 覆盖断言通过
- **WHEN** llms.txt 与文档全集一致时运行覆盖断言用例
- **THEN** 用例通过

#### Scenario: 覆盖断言拦截未收录文档
- **WHEN** 文档全集含 llms.txt 未收录的文档时运行覆盖断言用例
- **THEN** 用例失败并列出未收录路径
