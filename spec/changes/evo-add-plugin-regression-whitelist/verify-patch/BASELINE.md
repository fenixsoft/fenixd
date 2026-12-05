# 宿主基线快照（evo-add-plugin-regression-whitelist）

- 记录时刻：2026-12-05T02:00:39Z
- 宿主仓：/root/dsh-plugins（跨仓实现面，gitignored 运行时文件 .fenix/verify.yaml 直改）

## git rev-parse HEAD

```
c24ef131067dc2e2b8a7bfa088b7534ee36746f2
```

## git status --porcelain（改前原样）

```
 M fenix-dsh-dashboard-bridge/src/client/panels.tsx
 M fenix-dsh-dashboard-bridge/tests/panelBootVeil.test.ts
?? spec/changes/add-sidebar-menu-drag-order/.tasks.md.lock
?? spec/changes/add-sidebar-tabs-toggle/.tasks.md.lock
```

宿主 .fenix/verify.yaml 为 gitignored 运行时文件，git diff 拿不到其改动，
镜像以同目录 verify-yaml.before.yaml / verify-yaml.after.yaml 快照对自建，
补丁镜像见 verify-yaml.patch（diff -u 生成）。
