#!/usr/bin/env python3
"""evo-add-plugin-regression-whitelist 验证探针（可重跑）。

以 dsh-plugins（宿主）为项目根装载 verify_contract，断言：
- 基线快照（verify-yaml.before.yaml）装载产出恰好 1 条 regression_coverage_gap；
- 宿主现行 .fenix/verify.yaml 装载产出 0 条，且 prepare 含三会话插件、
  regression 引用三包、outputFile 互异；
- 宿主现行契约与 after 快照逐字一致（镜像完整性）。

退出码 0=PASS，非 0=FAIL。证据输出可直接比对（output_match）。
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[3]  # <repo>/spec/changes/<spec>/verify-patch -> <repo>
sys.path.insert(0, str(REPO_ROOT))

from core.verify_contract import (  # noqa: E402
    REGRESSION_COVERAGE_GAP_RULE_ID,
    load_verify_contract,
)

BEFORE = HERE / "verify-yaml.before.yaml"
AFTER = HERE / "verify-yaml.after.yaml"
HOST = Path("/root/dsh-plugins")

PKGS = [
    "fenix-dsh-session-advanced-search",
    "fenix-dsh-session-grouper",
    "fenix-dsh-session-resume",
]
OUTPUT_FILES = [
    "junit-advanced-search.xml",
    "junit-session-grouper.xml",
    "junit-session-resume.xml",
]


def _probe(root: Path, label: str):
    logger = MagicMock()
    contract = load_verify_contract(root, logger)
    warnings = [
        " ".join(str(a) for a in call.args) for call in logger.warning.call_args_list
    ]
    gaps = [w for w in warnings if REGRESSION_COVERAGE_GAP_RULE_ID in w]
    print(f"[{label}] contract_loaded={contract is not None}")
    if contract is None:
        return None, gaps, warnings
    prepare_pkgs = []
    for step in contract.prepare or []:
        for token in str(step.run).split():
            if token == "cc-import" or token.startswith("fenix-dsh-"):
                if token not in prepare_pkgs:
                    prepare_pkgs.append(token)
    print(f"[{label}] prepare_pkgs={prepare_pkgs}")
    cmd = contract.regression.cmd if contract.regression else ""
    reg_text = cmd if isinstance(cmd, str) else " ".join(cmd or [])
    for pkg in PKGS:
        print(f"[{label}] reg_refs[{pkg}]={pkg in reg_text}")
    for name in OUTPUT_FILES:
        print(f"[{label}] outputFile[{name}]={name in reg_text}")
    print(f"[{label}] gap_warnings={len(gaps)} other_warnings={len(warnings) - len(gaps)}")
    for gap in gaps:
        print(f"[{label}] GAP: {gap}")
    return contract, gaps, warnings


def main() -> int:
    failures: list[str] = []

    tmp = Path(tempfile.mkdtemp(prefix="evo-regr-before-"))
    try:
        (tmp / ".fenix").mkdir()
        shutil.copyfile(BEFORE, tmp / ".fenix/verify.yaml")
        before_contract, before_gaps, _ = _probe(tmp, "BEFORE")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    host_contract, host_gaps, host_warnings = _probe(HOST, "AFTER")

    if before_contract is None:
        failures.append("基线快照契约装载失败")
    if len(before_gaps) != 1:
        failures.append(f"基线 gap 数应为 1，实际 {len(before_gaps)}")
    if host_contract is None:
        failures.append("宿主契约装载失败")
        print("PROBE FAIL: " + "; ".join(failures))
        return 1

    prepare_pkgs = []
    for step in host_contract.prepare or []:
        for token in str(step.run).split():
            if token == "cc-import" or token.startswith("fenix-dsh-"):
                if token not in prepare_pkgs:
                    prepare_pkgs.append(token)
    cmd = host_contract.regression.cmd if host_contract.regression else ""
    reg_text = cmd if isinstance(cmd, str) else " ".join(cmd or "")

    if host_gaps:
        failures.append(f"宿主 gap 数应为 0，实际 {len(host_gaps)}")
    if host_warnings:
        failures.append(f"宿主应零告警，实际 {len(host_warnings)}")
    for pkg in PKGS:
        if pkg not in prepare_pkgs:
            failures.append(f"prepare 缺包 {pkg}")
        if pkg not in reg_text:
            failures.append(f"regression 未引用 {pkg}")
    for name in OUTPUT_FILES:
        if name not in reg_text:
            failures.append(f"regression 缺 outputFile {name}")
    if "junit-advanced-search.xml" not in reg_text:
        failures.append("advanced-search outputFile 缺失")

    host_text = (HOST / ".fenix/verify.yaml").read_text(encoding="utf-8")
    after_text = AFTER.read_text(encoding="utf-8")
    matches = host_text == after_text
    print(f"HOST_MATCHES_AFTER_SNAPSHOT= {matches}")
    if not matches:
        failures.append("宿主现行契约与 after 快照不一致")

    if failures:
        print("PROBE FAIL: " + "; ".join(failures))
        return 1
    print("PROBE PASS: 基线有 gap → 改后 gap 清零,契约装载有效")
    return 0


if __name__ == "__main__":
    sys.exit(main())
