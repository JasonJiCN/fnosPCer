#!/usr/bin/env bash
# 在 macOS 上把 Tauri 版「飞牛云盘」打包为 .app 与 .dmg
# 用法： bash build_macos.sh
set -euo pipefail
cd "$(dirname "$0")"

export PATH="$HOME/.cargo/bin:$PATH"

npm install --no-audit --no-fund
npm run tauri build

BUNDLE="src-tauri/target/release/bundle"
mkdir -p dist
rm -rf "dist/飞牛云盘.app"
cp -R "$BUNDLE/macos/飞牛云盘.app" "dist/飞牛云盘.app"

DMG=$(ls "$BUNDLE"/dmg/*.dmg 2>/dev/null | head -1 || true)
if [ -n "$DMG" ]; then
  rm -f "dist/飞牛云盘.dmg"
  cp "$DMG" "dist/飞牛云盘.dmg"
  echo "磁盘映像：dist/飞牛云盘.dmg"
fi

echo "打包完成：dist/飞牛云盘.app"
