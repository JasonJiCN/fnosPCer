#!/usr/bin/env bash
# 在 macOS 上打包「飞牛云盘」为 .app（并生成 .dmg）
# 用法： bash build_macos.sh
# 说明：PyInstaller 不支持交叉编译，必须在 macOS 上执行本脚本。

set -euo pipefail
cd "$(dirname "$0")"

PYTHON_BIN="${PYTHON_BIN:-python3}"

if [ ! -d ".venv" ]; then
  echo "创建虚拟环境…"
  "$PYTHON_BIN" -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate

pip install --upgrade pip
pip install -r requirements.txt
pip install pyinstaller

# 生成图标（同时产出 .ico / .iconset，macOS 上会自动生成 .icns）
python tools/make_icon.py

ICON_ARGS=()
DATA_ARGS=()
if [ -f "assets/app.icns" ]; then
  ICON_ARGS=(--icon "assets/app.icns")
  DATA_ARGS=(--add-data "assets/app.icns:assets")
fi

pyinstaller \
  --noconfirm \
  --clean \
  --windowed \
  --name fnosPCer \
  --osx-bundle-identifier com.fnospcer.app \
  ${ICON_ARGS[@]+"${ICON_ARGS[@]}"} \
  ${DATA_ARGS[@]+"${DATA_ARGS[@]}"} \
  --hidden-import fnos_client.backends.webdav \
  --hidden-import fnos_client.backends.sftp \
  main.py

APP="dist/fnosPCer.app"
if [ ! -d "$APP" ]; then
  echo "未生成 .app，请检查上面的日志" >&2
  exit 1
fi

# 显示名改成中文
PLIST="$APP/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleDisplayName 飞牛云盘" "$PLIST" 2>/dev/null || true
/usr/libexec/PlistBuddy -c "Add :CFBundleDisplayName string 飞牛云盘" "$PLIST" 2>/dev/null || true

# 移除隔离属性，避免首次启动被拦
xattr -cr "$APP" 2>/dev/null || true

rm -f "dist/飞牛云盘.dmg"
hdiutil create -volname "飞牛云盘" -srcfolder "$APP" -ov -format UDZO "dist/飞牛云盘.dmg" >/dev/null

echo ""
echo "打包完成：$APP"
echo "磁盘映像：dist/飞牛云盘.dmg"
echo "首次打开若提示「无法验证开发者」，请右键 .app 选择「打开」，或执行 xattr -cr \"$APP\""
