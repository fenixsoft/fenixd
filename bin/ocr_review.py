#!/usr/bin/env python3
"""bin/ocr_review.py — ocr 的 HOME 重定向包装器（add-impl-code-review-gate）。

用法：bin/ocr_review.py <args...>  ↔  等价于 ocr <args...>，但 HOME 被替换为
run 级隔离目录（环境变量 FENIX_OCR_HOME），底层 ocr 可执行文件路径由
FENIX_OCR_BIN 指定（缺省 "ocr"，经 PATH 搜索）。

为何必须重定向 HOME（design D2，实测证据）：
- ocr 的 LLM 端点解析优先级为：~/.opencodereview/config.json 配置文件 >
  OCR_LLM_* 环境变量 > ANTHROPIC_* 环境变量 > shell rc。只要
  $HOME/.opencodereview/config.json 存在，OCR_LLM_URL/TOKEN/MODEL 即被静默
  压制（实测：全局配置有效 + OCR_LLM_* 指向不存在模型，审查仍以全局配置成功
  执行）。因此纯环境变量方案在任何装过 ocr 的机器上必然静默走错 provider。
- OCR_CONFIG_PATH 环境变量对 `ocr review` 无效（review 只读硬编码的
  $HOME/.opencodereview/config.json，只有只读的 `ocr llm test` 认该变量）。
- run 级 HOME 是唯一能确定性覆盖配置文件的手段，且天然满足并发隔离
  （每 run 一个目录）与「不触碰用户全局配置」。

行为：
- FENIX_OCR_HOME 非空且为绝对路径 → 把子进程 HOME 设为它（其下
  .opencodereview/config.json 由 runner 在派发时写入），然后以
  os.execvp（带 PATH 搜索）替换为底层 ocr，透传全部 argv 与退出码。
  MUST 用 execvp 而非 execv：execv 不搜索 PATH，FENIX_OCR_BIN 取缺省裸名
  "ocr" 时必然抛 FileNotFoundError（本机实测：os.execv("ocr",...) →
  [Errno 2] No such file or directory，而 shutil.which("ocr") →
  /usr/bin/ocr）——那会把「ocr 已装」误判成「环境不可用」并静默降级放行。
- FENIX_OCR_HOME 非空但非绝对路径（相对路径，strip 判空后的纯空白串按
  上一条空值语义透传）→ 形态非法，向 stderr 报一行错误并以退出码 2 退出。
  相对路径会把 HOME 指向相对进程 cwd 的目录，ocr 读不到 run 级
  config.json 后不报错而是按既有优先级静默回落 OCR_LLM_*/ANTHROPIC_*/
  全局配置——正是 HOME 重定向要防的「静默走错 provider」；非零退出让
  runner 侧按 status: "unavailable" + 非空 reason 显式降级。
- FENIX_OCR_HOME 为空（含纯空白，strip 判空）→ 直接透传执行（不设 HOME），
  使包装器在无注入环境下仍可用（行为等价于直接调 ocr）。
- 包装器不创建 HOME 目录也不落任何日志：HOME 不存在时底层 ocr 自身报错
  退出，由实现者按 status: "unavailable" + 非空 reason 降级（路径不存在
  类兜底；形态非法由包装器按上一条前置拦截，该兜底覆盖不到）。
"""

import errno
import os
import sys


def main() -> None:
    ocr_home = os.environ.get("FENIX_OCR_HOME", "").strip()
    ocr_bin = os.environ.get("FENIX_OCR_BIN", "") or "ocr"
    argv = [ocr_bin] + sys.argv[1:]
    if ocr_home and not os.path.isabs(ocr_home):
        # code-review item 8ee84c25092c：仅判非空放行相对路径时，HOME 指向
        # 相对进程 cwd 的目录，ocr 读不到 run 级 config.json 不会报错退出，
        # 而是按既有优先级静默回落 OCR_LLM_*/ANTHROPIC_*/全局配置——恰是
        # 本包装器（design D2）要防的「静默走错 provider」，路径不存在类
        # 的「ocr 自身报错」兜底对形态非法不生效。故此处以退出码 2 失败，
        # runner 侧（maintenance_runs 对非零退出落「ocr 非零退出（rc=…）」
        # reason）折算 status: "unavailable" 显式降级。
        print(
            f"ocr wrapper: FENIX_OCR_HOME must be an absolute path, "
            f"got: {ocr_home!r}",
            file=sys.stderr,
        )
        sys.exit(2)
    if ocr_home:
        # 在 exec 前把 HOME 指向 run 级目录（ocr 只读
        # $HOME/.opencodereview/config.json 一个硬编码路径）。
        os.environ["HOME"] = ocr_home
    try:
        os.execvp(ocr_bin, argv)
    except OSError as e:
        # 输出一行错误而非裸 traceback。退出码对齐 shell 语义：126 = 找到但
        # 无法执行（权限/格式/路径非目录类，如 EACCES/EPERM/EISDIR/ENOEXEC/
        # ENOTDIR），127 = command not found（其余，如 PATH 搜索落空、
        # FENIX_OCR_BIN 配错路径）。exec 成功不返回，走到这里必然是失败路径。
        print(f"ocr wrapper: cannot exec {ocr_bin}: {e}", file=sys.stderr)
        if e.errno in (
            errno.EACCES,
            errno.EPERM,
            errno.EISDIR,
            errno.ENOEXEC,
            errno.ENOTDIR,
        ):
            sys.exit(126)
        sys.exit(127)


if __name__ == "__main__":
    main()
