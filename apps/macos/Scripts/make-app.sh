#!/usr/bin/env bash
# Builds the release binary and assembles an unsigned ImmersiveAIStudio.app in apps/macos/.build/app/.
# Usage: apps/macos/Scripts/make-app.sh   (works from any folder; paths with spaces are fine)
set -euo pipefail

PACKAGE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PACKAGE_DIR"

PRODUCT="ImmersiveAIStudio"
RESOURCE_BUNDLE="${PRODUCT}_${PRODUCT}.bundle"
VERSION="${IAS_APP_VERSION:-0.1.0}"

# A stale resource bundle (for example with an old Resources/ folder inside) hides the localized
# strings, so the bundle is always rebuilt from scratch.
BIN_DIR="$(swift build -c release --show-bin-path)"
rm -rf "${BIN_DIR:?}/${RESOURCE_BUNDLE}"
swift build -c release --product "$PRODUCT"

APP_DIR="$PACKAGE_DIR/.build/app/${PRODUCT}.app"
rm -rf "$APP_DIR"
mkdir -p "$APP_DIR/Contents/MacOS" "$APP_DIR/Contents/Resources"
cp "$BIN_DIR/$PRODUCT" "$APP_DIR/Contents/MacOS/$PRODUCT"
# SwiftPM's generated Bundle.module looks next to Bundle.main.bundleURL, i.e. the .app folder itself.
cp -R "$BIN_DIR/$RESOURCE_BUNDLE" "$APP_DIR/$RESOURCE_BUNDLE"

cat > "$APP_DIR/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleDevelopmentRegion</key>
    <string>it</string>
    <key>CFBundleExecutable</key>
    <string>${PRODUCT}</string>
    <key>CFBundleIdentifier</key>
    <string>studio.immersive.ai.mac</string>
    <key>CFBundleInfoDictionaryVersion</key>
    <string>6.0</string>
    <key>CFBundleName</key>
    <string>Immersive AI Studio</string>
    <key>CFBundleDisplayName</key>
    <string>Immersive AI Studio</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleShortVersionString</key>
    <string>${VERSION}</string>
    <key>CFBundleVersion</key>
    <string>${VERSION}</string>
    <key>LSMinimumSystemVersion</key>
    <string>15.0</string>
    <key>LSApplicationCategoryType</key>
    <string>public.app-category.video</string>
    <key>NSHighResolutionCapable</key>
    <true/>
    <key>NSPrincipalClass</key>
    <string>NSApplication</string>
</dict>
</plist>
PLIST

plutil -lint "$APP_DIR/Contents/Info.plist" >/dev/null

# The strings must be inside the .app (Bundle.module would otherwise fall back to the build folder).
test -f "$APP_DIR/$RESOURCE_BUNDLE/it.lproj/Localizable.strings"
test -f "$APP_DIR/$RESOURCE_BUNDLE/it.lproj/Localizable.stringsdict"
# Check that the packaged binary finds the Italian strings.
"$APP_DIR/Contents/MacOS/$PRODUCT" --self-check-localization >/dev/null

echo "Built: $APP_DIR (unsigned)"
