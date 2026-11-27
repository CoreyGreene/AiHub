#!/bin/bash
# Builds "AI Hub.app" (in mac/build) from Sources/, for this AiHub folder. Needs Xcode's command line tools.
#   ./mac/build.sh             build it
#   ./mac/build.sh --install   build it and copy it to ~/Applications (for Spotlight, Launchpad and Open at Login)
set -euo pipefail
cd "$(dirname "$0")"
ROOT="$(cd .. && pwd)"
APP="build/AI Hub.app"

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources" build/icon.iconset
xcrun swiftc -O -swift-version 5 -target arm64-apple-macos14.0 Sources/*.swift -o "$APP/Contents/MacOS/AI Hub"
sed "s|__AIHUB_FOLDER__|$ROOT|" Info.plist > "$APP/Contents/Info.plist"

# the icon: drawn once, then every size macOS wants
if [ ! -f build/AppIcon.icns ] || [ MakeIcon.swift -nt build/AppIcon.icns ]; then
  xcrun swift MakeIcon.swift build/icon-1024.png
  for s in 16 32 128 256 512; do
    sips -z $s $s build/icon-1024.png --out build/icon.iconset/icon_${s}x${s}.png >/dev/null
    sips -z $((s * 2)) $((s * 2)) build/icon-1024.png --out build/icon.iconset/icon_${s}x${s}@2x.png >/dev/null
  done
  iconutil -c icns build/icon.iconset -o build/AppIcon.icns
fi
cp build/AppIcon.icns "$APP/Contents/Resources/AppIcon.icns"

# Signed with your Apple Development certificate if there is one, so macOS remembers the mic and Bluetooth
# permissions from one build to the next; otherwise signed just for this Mac (it asks again after a rebuild).
IDENTITY="$(security find-identity -v -p codesigning 2>/dev/null | awk -F'"' '/Apple Development/ {print $2; exit}')"
codesign --force --sign "${IDENTITY:--}" "$APP" >/dev/null 2>&1
echo "Built $PWD/$APP (signed: $([ -n "$IDENTITY" ] && echo "your Apple Development certificate" || echo "just for this Mac"))"

if [ "${1:-}" = "--install" ]; then
  mkdir -p ~/Applications
  rm -rf ~/Applications/"AI Hub.app"
  cp -R "$APP" ~/Applications/
  echo "Installed ~/Applications/AI Hub.app"
fi
