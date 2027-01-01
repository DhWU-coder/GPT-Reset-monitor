#!/bin/sh
# 在仓库的虚拟环境安装后端，前端只在安装或升级时需要 Node。
set -eu
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
    python3 -m venv .venv
fi
.venv/bin/python -m pip install -e .
npm --prefix web ci --no-audit --no-fund
npm --prefix web run build
mkdir -p "$HOME/.local/bin"
target="$HOME/.local/bin/codex-reset-monitor"
source="$PWD/.venv/bin/codex-reset-monitor"
# 重复安装时只复用项目自己的入口。
if [ "$(readlink "$target" || true)" != "$source" ]; then
    ln -s "$source" "$target"
fi
echo "已安装 $target"
case ":$PATH:" in
    *":$HOME/.local/bin:"*) ;;
    *) echo '请将 $HOME/.local/bin 加入 PATH' ;;
esac
