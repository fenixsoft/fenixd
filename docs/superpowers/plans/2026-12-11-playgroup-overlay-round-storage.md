# playgroup 轮次工位 overlay 存储 + slim 重接 + 车道护栏 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 集成验证轮次工位从「每轮把 32GiB 烘焙盘整盘播种进匿名卷（8–14 分钟）」改为「只读 qcow2 金盘 + 每轮瞬时 overlay + bind mount（~20s 到 SSH 就绪）」，金盘取自 slim（lean11）烘焙包，并补 create 护栏与触发探测瘦身。

**Architecture:** playgroup CLI 新增 `gold` 子命令制作金盘（`~/.fenix-playgroup/gold/<digest>/gold.qcow2` + dockur `windows.*` 状态文件，`current` 软链激活）；`create --project` 为每轮建 `~/.fenix-playgroup/rounds/<endpoint>/data.qcow2`（backing 指向金盘）并经 compose env 注入 bind mount，`destroy`/`prune` 清理该目录。运行时基座镜像只需 dockurr/windows（不再承载磁盘）。Fenix Harness 车道契约不变（仍只调 `create/destroy/describe`，ADR-392），仅把探测改为 `describe --shallow`、缺省基座改为 dockurr/windows、台账补计时字段。

**Tech Stack:** Python 3.10 stdlib（subprocess/fcntl/concurrent.futures）、qemu-img、docker compose、pytest。

**Spec:** 本文件即设计真相源（round 28 计时与 PoC 证据见 fenixd-playgroup `.history/iv-timing/REPORT.md`）。

## 背景事实（已实测，2026-12-11）

- round 28：`volume create → container create` 865s 全部是 Docker 把镜像 `VOLUME /storage` 下的 32GiB `data.img` 拷进匿名卷；干净段 147–186 MB/s；Windows 引导到 SSH 横幅仅 ~16s。
- 并发两份播种拷贝时各自从 186 MB/s 塌到 ~20 MB/s。
- PoC：金盘（`qemu-img convert -f raw -O qcow2 -S 4k`，一次性）+ overlay（`qemu-img create -f qcow2 -b … -F qcow2`，0.011s）+ bind mount → `docker run -d` 0.67s → SSH 横幅 18.2s。
- slim 烘焙包 `build-slim/storage.tar.gz`（摘要 `4d533f555890`）缺 `windows.boot` 且留有 `setup.img`；dockur `skipInstall` 要求 `windows.boot` + `data.img` 同在才跳过装机，`markWindowsBooted` 装完会 `touch windows.boot` 并删 `setup.img`；`disk.sh` 的 `addMedia` 在 `setup.img` 存在时会把它当 USB 介质挂载。→ 这是当时 slim「被判无已有安装、进全新装机模式」的直接原因。

## Global Constraints

- 凭据只进 gitignored `.env`（0600），MUST NOT 出现在日志/转录/提交；缺失 fail-loud 报键名。
- Fenix Harness 侧容器编排仅经 playgroup CLI（ADR-392），不直操 docker/compose；Fenix Harness 运行时不改 playgroup 仓文件（ADR-390）。
- 金盘只读（0444 + ro 挂载），永不被 VM 写入；overlay 的 backing 路径必须等于容器内可见的同名绝对路径（宿主侧先 `resolve()`）。
- 不重启 dockerd；不动 `playgroup-windows` 生产工位；任何轮次容器名不得为 `playgroup-windows`。
- 临时文件/截图进 `.history`。
- playgroup 测试：`python3 -m pytest tests -q`（须 `python -m`，否则 `playgroup` 不在 sys.path）。
- Fenix Harness 相关测试：`python3 -m pytest tests/test_integration_verify.py tests/test_dashboard_integration_verify.py tests/test_core_playgroup_decoupling_guard.py -q`。

## Review Focus

1. CLI 在「overlay 已建、容器未建」窗口被 SIGKILL → 轮次存储目录成孤儿：prune 必须按龄（无同名容器且 mtime > max_age）清除，且不误删秒龄新轮（Task 3 测试）。
2. 金盘缺失/损坏时 create 必须 fail-loud（退出码 2），且不调用 compose、不落 registry（Task 3 测试）。
3. 家目录经软链（`/root → /mnt/docker-nvme/root`）：overlay argv 与 compose env 必须用 resolve 后的路径（Task 1 测试）。
4. 两进程并发 create：后者在锁上等待，持锁者被杀后锁自动释放（Task 3 测试）。
5. 非法端点名（含路径分隔符/`..`）不得让存储目录逃出 `rounds/` 根（Task 1 测试）。

---

### Task 1: `playgroup/gold.py` —— 金盘与轮次 overlay 存储

**Files:**
- Create: `playgroup/gold.py`
- Test: `tests/test_gold.py`

**Interfaces:**
- Produces:
  - 常量：`GOLD_DISK = "gold.qcow2"`、`GOLD_MANIFEST = "gold.json"`、`ROUND_DISK = "data.qcow2"`、`GOLD_ACTIVE = "current"`、`GOLD_ENV = "PLAYGROUP_GOLD_DIR"`、`STATE_FILES = ("windows.base","windows.boot","windows.mac","windows.rom","windows.vars","windows.ver")`。
  - `class GoldError(RuntimeError)`：`.exit_code`（缺省 2）。
  - `gold_root() -> Path`、`rounds_root() -> Path`（均在 `playgroup_home()` 下）。
  - `resolve_gold_dir(override: str | None = None) -> Path`：override → 环境变量 `PLAYGROUP_GOLD_DIR` → `gold_root()/current`；返回 `resolve()` 后路径。
  - `verify_gold(path) -> dict`：目录/金盘/manifest/状态文件齐备则返回 manifest（附 `"path"`），否则 `GoldError`（报缺项名）。
  - `create_gold(source: Path, *, kind: str, out_root: Path | None = None, activate: bool = True) -> dict`：`kind ∈ {"tar","disk"}`；tar = `make bake` 的 `storage.tar.gz`（整包解到临时目录），disk = 裸 `data.img`（状态文件取同目录，不改源目录）。
  - `prepare_round_storage(endpoint_id: str, gold_dir: Path) -> Path`。
  - `remove_round_storage(endpoint_id: str) -> bool`、`list_round_storages() -> list[str]`。
  - 测试注入点：模块级 `gold._run(argv: list[str], timeout: float = 7200.0) -> str`（qemu-img/tar 子进程，调用时按名查找）。

- [ ] **Step 1: 写失败测试** `tests/test_gold.py`（fixture：`PLAYGROUP_HOME` 指向 tmp；`fake_run` 桩记录 argv，并对 `qemu-img convert/create` 写出目标文件）：
  - `test_create_gold_from_tar_digest_dir_and_activation`：tmp 内用 `tar` 打一个含 `data.img`（1KiB 字节）、`windows.base/mac/rom/vars/ver`、`setup.img` 的小包；断言输出目录名 == `sha256(tar)[:12]`、`current` 软链指向该目录、`gold.json` 含 `digest/source.kind="tar"/virtual_size/created_at`、`windows.boot` 被创建、`setup.img` 未被复制、`gold.qcow2` 权限 0444、convert argv == `["qemu-img","convert","-f","raw","-O","qcow2","-S","4k","-m","8","-W",<tmp data.img>,<part>]`。
  - `test_create_gold_is_idempotent`：二次调用复用已存在目录，不再调用 convert。
  - `test_create_gold_from_disk_does_not_mutate_source_dir`：源目录无 `windows.boot`、有 `setup.img`；调用后源目录不变，金盘目录有 `windows.boot`、无 `setup.img`。
  - `test_create_gold_no_activate_leaves_no_current`。
  - `test_verify_gold_reports_missing_piece`（缺 gold.qcow2 / gold.json / windows.boot 三种）。
  - `test_prepare_round_storage_argv_and_fresh_dir`：预置陈旧文件后调用 → 目录被重建；create argv == `["qemu-img","create","-f","qcow2","-b",<gold>/gold.qcow2,"-F","qcow2",<dir>/data.qcow2]`；状态文件齐备。
  - `test_prepare_round_storage_uses_resolved_paths`：`PLAYGROUP_HOME` 经软链目录进入 → argv 中路径为 resolve 后路径。
  - `test_round_storage_path_rejects_unsafe_ids`（`"../x"`、`"a/b"`、`""` 抛 GoldError）且 `remove_round_storage("../x")` 不删除 rounds 根之外的任何东西。
  - `test_list_and_remove_round_storages`。
- [ ] **Step 2: 跑测试确认失败**：`python3 -m pytest tests/test_gold.py -q` → 收集期 `ModuleNotFoundError: playgroup.gold`。
- [ ] **Step 3: 实现 `playgroup/gold.py`**（按 Interfaces；规范化规则：只复制 `STATE_FILES`，缺 `windows.boot` 则创建，永不复制 `setup.img`；digest = tar 取包文件 sha256，disk 取裸盘文件 sha256；manifest 原子写；激活 = 临时软链 + `os.replace`）。
- [ ] **Step 4: 跑测试通过**：`python3 -m pytest tests/test_gold.py -q` → all passed。
- [ ] **Step 5: 提交**：`git commit -m "feat: golden qcow2 + per-round overlay storage (round workbench without volume seeding)"`。

### Task 2: CLI `gold` 子命令 + `describe --shallow` + 并行活性探测

**Files:**
- Modify: `playgroup/cli.py`（parser、`cmd_describe`、`cmd_list`、新增 `cmd_gold_create`/`cmd_gold_info`）
- Modify: `playgroup/endpoint.py`（`describe(..., shallow=False)`、新增 `_probe_reachable(endpoints, probe) -> list[bool]`）
- Test: `tests/test_cli.py`

**Interfaces:**
- Produces: `playgroup gold create (--from-tar <path> | --from-disk <path>) [--no-activate]`（成功 stdout 打印 manifest JSON，退出 0；失败退出 2 且 stderr 说明）；`playgroup gold info`（打印当前金盘 manifest JSON）。
- `describe --shallow`：只读 registry，不做任何探测，`health="unknown"`、`driver_daemon=null`。
- 非 shallow 的 `describe`/`list`：TCP 探测并行（线程池），端点顺序不变。

- [ ] **Step 1: 写失败测试**（tests/test_cli.py）：
  - `test_gold_create_from_tar_cli_prints_manifest`、`test_gold_create_missing_source_exit_2`、`test_gold_info_without_gold_exit_2`。
  - `test_describe_shallow_never_probes`：registry 两个端点，`probe` 桩被调用次数 == 0，`health == "unknown"`。
  - `test_describe_deep_probes_concurrently_in_order`：注入会阻塞 0.3s 的 probe 桩，3 个端点总耗时 < 0.7s 且输出顺序与 registry 一致。
- [ ] **Step 2: 确认失败** → `python3 -m pytest tests/test_cli.py -q -k "gold or shallow or concurrently"`。
- [ ] **Step 3: 实现**（`endpoint.describe` 增加 `shallow` 形参与并行探测；CLI 新增子命令与 `--shallow`）。
- [ ] **Step 4: 全量通过**：`python3 -m pytest tests -q` → 127+ passed。
- [ ] **Step 5: 提交**：`git commit -m "feat: playgroup gold command; describe --shallow and concurrent health probes"`。

### Task 3: 轮次 create/destroy/prune 走 overlay 存储 + 护栏

**Files:**
- Modify: `playgroup/cli.py`（`cmd_create` 项目模式、`cmd_destroy` 项目模式、`cmd_prune`、新增 `_create_lock`/`_wait_io_pressure`/`_read_io_pressure`、`DEFAULT_ROUND_BASE_IMAGE = "dockurr/windows:latest"`）
- Modify: `compose/iv-round.yml`（bind mount + `DISK_FMT: qcow2`）
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: Task 1 的 `resolve_gold_dir/verify_gold/prepare_round_storage/remove_round_storage/list_round_storages/GoldError`。
- Produces: `create --project [--gold-dir <path>] [--base-image <image>]`：缺省金盘 = `resolve_gold_dir(None)`；缺省基座 = `--base-image` → `.env` 的 `PLAYGROUP_BASE_IMAGE` → `dockurr/windows:latest`；compose env 必含 `PLAYGROUP_STORAGE_DIR`、`PLAYGROUP_GOLD_DIR`（均为 resolve 后绝对路径）。
- `_create_lock(timeout: float)`：上下文管理器，`flock(LOCK_EX)` 排它锁 `<playgroup_home>/.create.lock`，NB 轮询直到超时抛 `CliError(exit_code=124)`；超时取环境变量 `PLAYGROUP_CREATE_LOCK_TIMEOUT`（缺省 900）。
- `_read_io_pressure(path="/proc/pressure/io") -> float | None`（PSI `some avg10`）；`_wait_io_pressure(reader=None) -> float`（阈值 `PLAYGROUP_IO_PRESSURE_THRESHOLD` 缺省 30，最长等待 `PLAYGROUP_IO_PRESSURE_WAIT` 缺省 60s，返回等待秒数）。
- `destroy <id> --project`：`down -v` 后清轮次存储目录；`prune` summary 新增 `storages_removed`。

- [ ] **Step 1: 写失败测试**（更新既有项目模式用例：新增 `fake_gold` fixture——tmp 家目录下造合法金盘目录并桩掉 `gold._run`）：
  - `test_create_project_mode_overlay_env`：env 含 `PLAYGROUP_STORAGE_DIR == <home>/rounds/iv-demo-1`、`PLAYGROUP_GOLD_DIR`、缺省 `PLAYGROUP_BASE_IMAGE == "dockurr/windows:latest"`。
  - `test_create_project_mode_gold_missing_fails_loud`：无金盘 → 退出 2、`fake_compose == []`、registry 无条目。
  - `test_create_project_mode_gold_dir_override`。
  - `test_create_waits_for_cross_process_lock`：测试进程先 `flock` 住锁文件，CLI 以 `PLAYGROUP_CREATE_LOCK_TIMEOUT=1` 运行 → 退出 124、未调 compose。
  - `test_create_lock_released_when_holder_dies`：子进程持锁后被杀 → 主进程非阻塞加锁成功。
  - `test_create_waits_on_io_pressure`：reader 桩先回 80 后回 1（环境变量等待上限 5、阈值 30）→ 返回等待秒数 > 0 且 compose 仍被调用；日志 extra 含 `io_wait_s`。
  - `test_destroy_project_mode_removes_round_storage`。
  - `test_prune_removes_storage_of_expired_project`、`test_prune_removes_stale_orphan_storage_keeps_young`（无同名容器：超龄目录删、秒龄目录留；dry-run 只列）。
  - 既有 `test_destroy_project_mode_unregistered`、`TestPrune` 全部保持通过。
- [ ] **Step 2: 确认失败** → `python3 -m pytest tests/test_cli.py -q`。
- [ ] **Step 3: 实现** + 重写 `compose/iv-round.yml`（`volumes: ["${PLAYGROUP_STORAGE_DIR:?…}:/storage", "${PLAYGROUP_GOLD_DIR:?…}:${PLAYGROUP_GOLD_DIR}:ro"]`，`DISK_FMT: "qcow2"`，头注释说明免播种）。
- [ ] **Step 4: 全量通过**：`python3 -m pytest tests -q`。
- [ ] **Step 5: 提交**：`git commit -m "feat: round workbench boots from qcow2 overlay via bind mount; create lock and IO-pressure guard"`。

### Task 4: bake 标记规范化 + 构建/文档面

**Files:**
- Modify: `Dockerfile.bake`（解包后 `touch /storage/windows.boot && rm -f /storage/setup.img`，注释说明 dockur 语义）
- Modify: `Makefile`（`bake-check` 增标记规则校验；新增 `gold` / `gold-info` 目标与 help 行）
- Modify: `compose/env.example`（`PLAYGROUP_GOLD_DIR` 说明）
- Modify: `README.md`（新增「轮次工位：金盘 + overlay 直引导」节；更新快速开始、镜像跨机部署、孤儿自动销毁）
- Modify: `docs/help/manual-steps.md`（金盘制作步骤）
- Test: `make bake-check`（离线校验）

- [ ] **Step 1: 更新 `make bake-check` 规则并确认先失败**（`grep -q 'touch /storage/windows.boot'` 与 `grep -q 'rm -f /storage/setup.img'` 对旧 Dockerfile 失败）。
- [ ] **Step 2: 改 Dockerfile.bake → `make bake-check` 通过。**
- [ ] **Step 3: 文档与 Makefile/env.example。**
- [ ] **Step 4: 提交**：`git commit -m "docs+bake: normalize dockur install markers; document gold/overlay round mode"`。

### Task 5: Fenix Harness 车道——探测瘦身、运行时基座、台账计时字段

**Files:**
- Modify: `core/integration_verify.py`
- Test: `tests/test_integration_verify.py`

**Interfaces:**
- `describe_workstation(repo_dir=None)` 改调 `["describe", "--shallow"]`（双面探测语义不变：registry 可解析 + `installed:true`）。
- `DEFAULT_IV_BASE_IMAGE = "dockurr/windows:latest"`；相关注释改为当前事实（金盘 + overlay、slim 以金盘形态接入、slim 镜像已不在本机）。
- 台账新增字段（向后兼容、纯增量）：`requested_at`（触发信号的 `requested_at`，自动轮为 None）、`phase_at`（`{"creating": iso, "agent": iso}`）。`create_round(..., requested_at=None)`、`start_round(spec, trigger, requested_at=None)` 透传。

- [ ] **Step 1: 写失败测试**：`test_describe_workstation_uses_shallow`（捕获 `_cli_run` argv）、`test_default_base_image_is_dockur_runtime`、`test_round_ledger_records_phase_at_and_requested_at`（fake create/destroy/spawn 跑完一轮后断言）。
- [ ] **Step 2: 确认失败**。
- [ ] **Step 3: 实现 + 注释修正**（`:110-116`、`_launch` 处「播种/引导 5-15 分钟」、`CONTAINER_CREATE_TIMEOUT_SECONDS`、`_prune_orphans_async` 提及 overlay 存储目录）。
- [ ] **Step 4: 通过**：`python3 -m pytest tests/test_integration_verify.py tests/test_dashboard_integration_verify.py tests/test_core_playgroup_decoupling_guard.py -q`。
- [ ] **Step 5: 提交**：`git commit -m "fix(iv): shallow workstation probe, dockurr runtime base, phase timestamps in round ledger"`。

### Task 6: 知识库过期表述修正 + 本计划入库

**Files:**
- Modify: `spec/knowledge/_inbox/pending/integration-verify-container-ops.md`
- Create: `spec/knowledge/_inbox/pending/integration-verify-round-storage-overlay.md`
- Create: `docs/superpowers/plans/2026-12-11-playgroup-overlay-round-storage.md`（本文件）

- [ ] **Step 1: 修正收件箱旧条目**：拷贝归因（整 rootfs/46GB → 仅 `VOLUME /storage` 下 data.img 32GiB 写入匿名卷）、slim 状态（镜像已删，资产为烘焙包/ISO）、slim 问题②根因（缺 `windows.boot`）、现行基座与 round 存储形态。
- [ ] **Step 2: 投递新条目**（背景/结论/证据三段）：round 28 计时归因、overlay 架构与实测、护栏、windows.boot 规则。
- [ ] **Step 3: 提交**：`git commit -m "docs(knowledge): correct IV container ops facts; add overlay round storage conclusions"`。

### Task 7: 运维落地与计时验证（真机）

- [ ] 销毁 `slimbake-windows`（`python3 -m playgroup destroy slimbake-windows --project slimbake`，复核容器/卷/网络清零）。
- [ ] 用 worktree 代码制作 slim 金盘：`python3 -m playgroup gold create --from-tar <主检出>/build-slim/storage.tar.gz`；`gold info`。
- [ ] worktree 内直连验证：`create --project`（计时）→ `exec hostname` → `drive … get_desktop_state` → `destroy`；再并发起两轮验证共享只读金盘。
- [ ] 合并 playgroup `overlay-round-storage` → `master`（ff）。
- [ ] 合并 Fenix Harness `playgroup-overlay-round-storage` → `main`（ff），确认 daemon 重启后车道生效。
- [ ] 正式计时轮：经 dashboard 触发同一 SPEC 的追加轮，phase 进入 `agent` 立即终止；采集 `requested_at/phase_at`、playgroup `create` 日志、docker events，出对比表。
