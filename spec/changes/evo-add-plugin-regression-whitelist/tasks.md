## Deliverables

```yaml
- path: spec/changes/evo-add-plugin-regression-whitelist/verify-patch/BASELINE.md
  kind: new
- path: spec/changes/evo-add-plugin-regression-whitelist/verify-patch/verify-yaml.patch
  kind: new
```

> 跨仓交付形态见 design.md「跨仓交付形态」：实现面在 `/root/dsh-plugins/.fenix/verify.yaml`（宿主主树直改的 gitignored 运行时文件）；本仓（Fenix Harness）同名路径 `.fenix/verify.yaml` 是 Fenix Harness 自己的 pytest 契约、非本 SPEC 对象，MUST NOT 改。本仓交付物为宿主基线快照 + 补丁镜像——绝对路径不可进声明段（等同未声明），故以本段注记与 design.md/proposal.md 落点声明为准。

## 0. 基线快照（跨仓只读，最先执行）

- [x] 0.1 记录宿主基线：`git -C /root/dsh-plugins rev-parse HEAD` 与 `git -C /root/dsh-plugins status --porcelain` 原样写入 `verify-patch/BASELINE.md`；同时抄录宿主 verify.yaml 改前全文为 `verify-patch/verify-yaml.before.yaml`（.fenix 为 gitignored 运行时文件，git diff 拿不到改动，镜像须以 before/after 快照自建）

## 1. 宿主半实现（宿主主树直改 /root/dsh-plugins/.fenix/verify.yaml）

- [x] 1.1 prepare 段（现 26-51 行）补 fenix-dsh-session-grouper 装配块：`pnpm --dir fenix-dsh-session-grouper install --frozen-lockfile --prefer-offline` + `pnpm --dir fenix-dsh-session-grouper run build`（置于 47-50 行 resume 块之后、`verify-web-bridge.sh prepare` 步骤之前；与 39-42 行 session-advanced-search 条目同型）
- [x] 1.2 regression.cmd 段（现 66-74 行）按 69-72 行 cc-import/bridge 条目同型补三条 install+test：fenix-dsh-session-advanced-search、fenix-dsh-session-grouper、fenix-dsh-session-resume（resume 系 2026-12-03 扩入 prepare 的「只装不测」缺口，不收编则 WARNING 清零不可达）；各条 `exec vitest run --reporter=junit --outputFile="$PWD/.fenix/regression/junit-<pkg 短名>.xml"`（junit-advanced-search / junit-session-grouper / junit-session-resume），MUST NOT 复用声明为 regression.output 的 junit.xml
- [x] 1.3 regression 段头（`regression:` 行下、`cmd:` 前）补收编一致性注记——prepare 新装配包必须同步注册 regression install+test 条目（对齐 Fenix Harness 仓 core/verify_contract_template.yaml【收编一致性】注记口径）

## 2. 镜像与校验

- [x] 2.1 宿主改动后抄录全文为 `verify-patch/verify-yaml.after.yaml`，`diff -u verify-patch/verify-yaml.before.yaml verify-patch/verify-yaml.after.yaml > verify-patch/verify-yaml.patch`（补丁镜像是本仓唯一落地交付物之一）
- [x] 2.2 以 dsh-plugins 为项目根跑检查器探针：`core.verify_contract.load_verify_contract(Path('/root/dsh-plugins'))`（Fenix Harness 仓 core/verify_contract.py:559，regression_coverage_gap 检查挂装载路径），断言装载不再产出 regression_coverage_gap（prepare∩¬regression 为空）——MUST NOT 以本仓 /root/fenix-harness 为项目根跑（Fenix Harness 自有契约从无该 WARNING，空转假通过）
- [x] 2.3 以检查器解析输出与宿主 verify.yaml 契约装载佐证新条目可被框架消费（回归轮执行由 dsh-plugins 验证链车道负责，不在实现者交付范围）
