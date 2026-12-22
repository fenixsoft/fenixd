#!/usr/bin/env bash
# =============================================================================
# Fenix Harness 安装程序
# =============================================================================
# 将 Fenix Harness 框架安装到本机：
#   1. 检查依赖（Python 3.10+ / git / Claude Code CLI / PyYAML）
#   2. 将 Claude Code skills 软链到 ~/.claude/skills/
#   3. 将 fenix-init 软链到 PATH（优先 ~/.local/bin，其次 /usr/local/bin）
#   4. 生成用户级默认配置 ~/.fenix/config.yaml（幂等：已存在则跳过不覆盖）
#
# 用法: bash install.sh
# 可重复执行（幂等）。
# =============================================================================
set -euo pipefail

# 框架根目录 = 本脚本所在目录
FENIX_HARNESS_HOME="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "================================================================"
echo "  Fenix Harness 安装程序"
echo "  框架目录: ${FENIX_HARNESS_HOME}"
echo "================================================================"

# ── 1. 依赖检查 ──────────────────────────────────────────────────
fail=0
check() {
  local name="$1"; shift
  if "$@" >/dev/null 2>&1; then
    echo "  ✅ ${name}"
  else
    echo "  ❌ 缺少依赖: ${name}"
    fail=1
  fi
}

echo "── 依赖检查 ──"
# Python 3.10+
if python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)' 2>/dev/null; then
  echo "  ✅ python3 ($(python3 --version 2>&1))"
else
  echo "  ❌ 缺少依赖: python3 3.10+ (当前: $(python3 --version 2>&1 || echo 无))"
  fail=1
fi
check "git" git --version
check "claude CLI" claude --version
if python3 -c "import yaml" 2>/dev/null; then
  echo "  ✅ PyYAML ($(python3 -c 'import yaml; print(yaml.__version__)' 2>/dev/null))"
else
  echo "  ⚠️  PyYAML 未安装，正在安装..."
  pip3 install pyyaml -q && echo "  ✅ PyYAML 安装完成" || { echo "  ❌ PyYAML 安装失败，请手动执行: pip3 install pyyaml"; fail=1; }
fi
# ApiRunner 硬依赖（add-verify-multi-kind-runner PR2）：缺失时 api 场景
# 验证在 Runner setup 报环境错误打回，不判 bug-found。
if python3 -c "import httpx" 2>/dev/null; then
  echo "  ✅ httpx ($(python3 -c 'import httpx; print(httpx.__version__)' 2>/dev/null))"
else
  echo "  ⚠️  httpx 未安装，正在安装..."
  pip3 install httpx -q && echo "  ✅ httpx 安装完成" || { echo "  ❌ httpx 安装失败，请手动执行: pip3 install httpx"; fail=1; }
fi
# json_schema 断言依赖（可选：缺失仅 json_schema 断言在验收期打回）
if python3 -c "import jsonschema" 2>/dev/null; then
  echo "  ✅ jsonschema ($(python3 -c 'import jsonschema; print(jsonschema.__version__)' 2>/dev/null))"
else
  echo "  ⚠️  jsonschema 未安装（可选：api json_schema 断言需要），正在安装..."
  pip3 install jsonschema -q && echo "  ✅ jsonschema 安装完成" || { echo "  ⚠️ jsonschema 安装失败（可稍后手动执行: pip3 install jsonschema）"; }
fi

if [ "$fail" -ne 0 ]; then
  echo ""
  echo "存在缺失依赖，请先安装后再运行本脚本。"
  exit 1
fi

# ── 2. 安装 Claude Code skills ───────────────────────────────────
echo "── 安装 Claude Code skills ──"
SKILLS_DIR="${HOME}/.claude/skills"
mkdir -p "${SKILLS_DIR}"
for skill_dir in "${FENIX_HARNESS_HOME}"/skills/*/; do
  skill_name="$(basename "${skill_dir}")"
  target="${SKILLS_DIR}/${skill_name}"
  if [ -L "${target}" ] && [ "$(readlink "${target}")" = "${skill_dir%/}" ]; then
    echo "  ✓ ${skill_name}（已软链）"
  elif [ -e "${target}" ] || [ -L "${target}" ]; then
    echo "  ⚠️  ${skill_name} 已存在且非框架软链，跳过（请手动处理）"
  else
    ln -s "${skill_dir%/}" "${target}"
    echo "  ✅ ${skill_name} → ${target}"
  fi
done

# ── 3. 将 fenix-init 放入 PATH ────────────────────────────────────
echo "── 安装 fenix-init 命令 ──"
BIN_DIR="${HOME}/.local/bin"
if [ ! -d "${BIN_DIR}" ]; then
  if [ -w /usr/local/bin ]; then
    BIN_DIR="/usr/local/bin"
  else
    mkdir -p "${HOME}/.local/bin"
  fi
fi
ln -sfn "${FENIX_HARNESS_HOME}/fenix-init" "${BIN_DIR}/fenix-init"
echo "  ✅ fenix-init → ${BIN_DIR}/fenix-init"

# 若 ~/.local/bin 尚不在 PATH，给出提示
if ! echo "${PATH}" | tr ':' '\n' | grep -qx "${BIN_DIR}"; then
  echo "  ⚠️  ${BIN_DIR} 不在 PATH 中，请将以下行加入 ~/.zshrc / ~/.bashrc："
  echo "       export PATH=\"${BIN_DIR}:\$PATH\""
fi

# ── 4. 生成用户级默认配置 ────────────────────────────────────────
# 全新安装后 Dashboard 设置页（用户级模式）不再提示「配置文件不存在」；
# 幂等：已存在则跳过（绝不覆盖——存量文件含 apikey 等用户数据）。
# 模板只含注释文档、不固化默认值：未写出的键由框架代码默认值兜底，
# 升级自动跟随新默认（与「缺失按空配置兜底」的解析口径语义等价）。
echo "── 生成用户级默认配置 ──"
USER_CONFIG="${HOME}/.fenix/config.yaml"
USER_CONFIG_TEMPLATE="${FENIX_HARNESS_HOME}/.fenix/config.user.template.yaml"
if [ -e "${USER_CONFIG}" ] || [ -L "${USER_CONFIG}" ]; then
  echo "  ⏭  ${USER_CONFIG} 已存在，跳过（不覆盖既有配置）"
elif [ ! -f "${USER_CONFIG_TEMPLATE}" ]; then
  echo "  ⚠️  模板缺失（${USER_CONFIG_TEMPLATE}），跳过生成；"
  echo "      可从 Dashboard 设置页（用户级模式）保存任意页签创建该文件"
else
  mkdir -p "${HOME}/.fenix"
  cp "${USER_CONFIG_TEMPLATE}" "${USER_CONFIG}"
  chmod 600 "${USER_CONFIG}"
  echo "  ✅ ${USER_CONFIG}（用户级默认配置已生成）"
fi

echo ""
echo "================================================================"
echo "  安装完成！"
echo "================================================================"
echo "  下一步："
echo "    1. 进入你的项目目录，运行: fenix-init"
echo "    2. 启动框架: /fenix-setup"
echo "    3. 创建需求: /fenix-new \"你的想法\""
echo ""
echo "  🐉 新能力 — Web Dashboard："
echo "     在任意 Fenix Harness 项目内运行 /fenix-dashboard，即可在浏览器查看"
echo "     跨项目 SPEC 状态 / 任务进度 / 验证报告 / 失败截图 / 运行中 Agent 对话。"
echo "     （skill 已自动软链至 ~/.claude/skills/fenix-dashboard）"
if [ ! -f "${FENIX_HARNESS_HOME}/core/dashboard/static/dist/index.html" ]; then
  echo ""
  echo "  ⚠️  未检出 dashboard 构建产物（dist 不入 git，release 包内置预构建版）："
  echo "     源码使用者请先执行："
  echo "       cd ${FENIX_HARNESS_HOME}/core/dashboard/static && npm install --no-audit --no-fund && npm run build"
fi
echo "================================================================"
