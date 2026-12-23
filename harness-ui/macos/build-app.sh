#!/bin/bash
# Build "AI Harness.app" from source (nothing prebuilt is kept in the repo).
#
#   harness-ui/macos/build-app.sh            -> build/AI Harness.app
#   harness-ui/macos/build-app.sh --install  -> also installs it to /Applications. If a version is already
#                                               installed in /Applications or ~/Applications, asks before
#                                               removing it (answer y; anything else cancels the install).
#
# Needs the Xcode Command Line Tools (swiftc, /usr/bin/python3). The app bundles harness-ui/ plus the
# harness/, inference/ and client/ folders it syncs to the inference host.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
OUT="$REPO/build"
APP="$OUT/AI Harness.app"
RES="$APP/Contents/Resources/harness"

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$RES"

swiftc -O -o "$APP/Contents/MacOS/AI Harness" "$HERE/main.swift" "$HERE/Voice.swift" -framework Cocoa -framework WebKit

# App icon: drawn by icon.swift at build time (no image files in the repo).
ICONTMP="$(mktemp -d)"
swift "$HERE/icon.swift" "$ICONTMP/icon.png" >/dev/null
mkdir -p "$ICONTMP/AppIcon.iconset"
for s in 16 32 128 256 512; do
  sips -z $s $s "$ICONTMP/icon.png" --out "$ICONTMP/AppIcon.iconset/icon_${s}x${s}.png" >/dev/null
  sips -z $((s * 2)) $((s * 2)) "$ICONTMP/icon.png" --out "$ICONTMP/AppIcon.iconset/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$ICONTMP/AppIcon.iconset" -o "$APP/Contents/Resources/AppIcon.icns"
rm -rf "$ICONTMP"

rsync -a --exclude '__pycache__' --exclude '*.pyc' --exclude '.DS_Store' --exclude 'settings.json' --exclude 'chats.json' --exclude 'strata-overrides.json' \
  --exclude 'macos' "$REPO/harness-ui" "$RES/"
rsync -a --exclude '__pycache__' --exclude '*.pyc' --exclude '.DS_Store' --exclude '*.local.env' \
  "$REPO/harness" "$REPO/inference" "$REPO/client" "$RES/"

# The app copies its harness to the host only if the host's git checkout does not already contain this commit.
if [ -z "$(git -C "$REPO" status --porcelain --untracked-files=no 2>/dev/null)" ]; then
  git -C "$REPO" rev-parse HEAD > "$RES/BUILD_COMMIT" 2>/dev/null || rm -f "$RES/BUILD_COMMIT"
fi

VERSION="$(git -C "$REPO" describe --always --dirty 2>/dev/null || echo dev)"
cat > "$APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>AI Harness</string>
  <key>CFBundleDisplayName</key><string>AI Harness</string>
  <key>CFBundleExecutable</key><string>AI Harness</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundleIdentifier</key><string>ai.harness.ui</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>CFBundleVersion</key><string>$VERSION</string>
  <key>LSMinimumSystemVersion</key><string>12.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSMicrophoneUsageDescription</key><string>Used to dictate messages in the chat. Speech is recognized on this Mac.</string>
  <key>NSSpeechRecognitionUsageDescription</key><string>Used to turn dictated messages into text on this Mac.</string>
  <key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
</dict>
</plist>
EOF

# Sign with your Apple Development certificate when there is one, so macOS keeps the microphone permission across
# rebuilds. An ad-hoc signature (the fallback) works too, but macOS asks for the microphone again after every build.
# AIH_SIGN_IDENTITY picks another certificate; "-" forces ad-hoc.
IDENTITY="${AIH_SIGN_IDENTITY:-$(security find-identity -v -p codesigning 2>/dev/null | awk '/Apple Development/ {print $2; exit}')}"
if [ -n "$IDENTITY" ] && [ "$IDENTITY" != "-" ] && codesign --force --deep --sign "$IDENTITY" "$APP" >/dev/null 2>&1; then
  echo "Signed with $(codesign -dvv "$APP" 2>&1 | sed -n 's/^Authority=//p' | head -1)"
else
  codesign --force --deep --sign - "$APP" >/dev/null 2>&1 || true
  echo "Signed ad-hoc: macOS will ask for the microphone again after each build."
fi
echo "Built: $APP"

if [ "${1:-}" = "--install" ]; then
  DEST="/Applications"
  BUNDLE_ID="ai.harness.ui"
  LSREGISTER=/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister

  # Previously installed versions, in either Applications folder.
  OLD=()
  for d in "$DEST/AI Harness.app" "$HOME/Applications/AI Harness.app"; do
    [ -d "$d" ] && OLD+=("$d")
  done

  if [ ${#OLD[@]} -gt 0 ]; then
    echo "Previously installed version(s):"
    printf '  %s\n' "${OLD[@]}"
    read -r -p "Remove them before installing? [y/N] " answer || answer=""
    if [ "$answer" != "y" ] && [ "$answer" != "Y" ]; then
      echo "Not removed. Installation cancelled (built app is in $APP)."
      exit 1
    fi

    # Quit a running copy first (it stops its server on quit), so it can be deleted.
    if pgrep -f "AI Harness.app/Contents/MacOS/AI Harness" >/dev/null; then
      osascript -e "tell application id \"$BUNDLE_ID\" to quit" >/dev/null 2>&1 || true
      for _ in $(seq 1 20); do pgrep -f "AI Harness.app/Contents/MacOS/AI Harness" >/dev/null || break; sleep 0.5; done
      pkill -f "AI Harness.app/Contents/MacOS/AI Harness" 2>/dev/null || true
      echo "Quit the running AI Harness."
    fi

    for d in "${OLD[@]}"; do
      "$LSREGISTER" -u "$d" >/dev/null 2>&1 || true
      if rm -rf "$d"; then
        echo "Removed: $d"
      else
        echo "Could not remove $d (permissions?). Delete it by hand and run again." >&2
        exit 1
      fi
    done
  fi

  if ! cp -R "$APP" "$DEST/"; then
    echo "Could not copy to $DEST (permissions?)." >&2
    exit 1
  fi
  "$LSREGISTER" -f "$DEST/AI Harness.app" >/dev/null 2>&1 || true
  echo "Installed: $DEST/AI Harness.app"
fi
