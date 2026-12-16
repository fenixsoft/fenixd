# ADR-406：交付物 YAML 程序化写改行级插入字节保全

date: 2026-12-16
status: accepted

## Context

`.spec.yaml` 等随 change 目录入库的交付物 YAML，其键序、注释与引号形态是写入者有意留下的形态：晋升 lint 与 diff 评审都按既有形态阅读。双语元数据补全类需求（项目 `description_en`、SPEC `title_en` 存量回填）要对存量文件逐个补一行字段；若经 `yaml.safe_load` → `yaml.safe_dump` 往返改写，会重排键序、丢弃注释、改写引号风格，产生与语义无关的大面积 diff。

## Decision

对交付物 YAML 的程序化写改一律走行级插入、字节保全：定位目标键所在行、在其后插入新行（无该行则文件尾追加），文件其余字节原样写回；禁止任何 yaml safe_dump 整文件重排路径。写入值的安全性以「`yaml.safe_load` 能读回同一字符串」为机械关卡，不满足即拒绝退出非零且不落盘。先例：`scripts/add_project_description_en.py`（description_en）、`scripts/backfill_spec_title_en.py`（title_en）。

## Consequences

- 补全类改动 diff 恒为「一文件一行」，评审与 lint 零噪音；注释、键序、既有引号形态永不被工具破坏。
- 值形态受 plain scalar 约束（含 `: `、引号开头等易碎形态被读回关卡拒绝），复杂值需改用引号书写纪律或放弃该通道。
- 需要整文件结构重组的场景（键序规范化等）不适用本裁定，须另行显式立项并全量评审 diff。
