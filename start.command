#!/bin/bash
cd "$(dirname "$0")" || exit 1

echo "正在启动 Stock Trader AI 本地界面..."

if [ -x "./venv/bin/python" ]; then
  PY="./venv/bin/python"
else
  PY="python3"
fi

echo "首次使用请先安装依赖：$PY -m pip install -r requirements.txt"
echo

"$PY" -m app.cli web || {
  echo
  echo "启动失败。请确认依赖已安装后重试。"
  read -r -p "按回车键关闭..."
}
