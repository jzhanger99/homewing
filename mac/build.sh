#!/bin/sh
# Builds build/Homewing.app and build/Homewing-mac.zip. Needs uv and Apple's Command Line Tools (xcode-select --install).
set -eu
cd "$(dirname "$0")/.."
VERSION=$(sed -n 's/^version = "\(.*\)"/\1/p' pyproject.toml)
UV=0.13.16
UV_SHA256=6705a3fdf9d789910aeb02bcd0b5aa865c62e7a524c5ef997599f263d98ec94c
APP=build/Homewing.app
rm -rf "$APP" build/Homewing-mac.zip build/wheel
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

uv build --quiet --wheel --out-dir build/wheel
cp build/wheel/*.whl "$APP/Contents/Resources/"

if [ ! -f "build/uv-$UV.tar.gz" ]; then
  curl -fsSL -o "build/uv-$UV.part" "https://github.com/astral-sh/uv/releases/download/$UV/uv-aarch64-apple-darwin.tar.gz"
  mv "build/uv-$UV.part" "build/uv-$UV.tar.gz"
fi
echo "$UV_SHA256  build/uv-$UV.tar.gz" | shasum -a 256 -c - >/dev/null
tar -xzf "build/uv-$UV.tar.gz" -C "$APP/Contents/Resources" --strip-components 1 uv-aarch64-apple-darwin/uv

swiftc -O -swift-version 5 -parse-as-library -target arm64-apple-macosx14.0 mac/Homewing.swift -o "$APP/Contents/MacOS/Homewing"
swift mac/icon.swift build/Homewing.iconset
iconutil -c icns build/Homewing.iconset -o "$APP/Contents/Resources/Homewing.icns"
cp LICENSE NOTICE "$APP/Contents/Resources/"

cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleIdentifier</key><string>io.github.jzhanger99.homewing</string>
<key>CFBundleName</key><string>Homewing</string>
<key>CFBundleExecutable</key><string>Homewing</string>
<key>CFBundleIconFile</key><string>Homewing</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleShortVersionString</key><string>$VERSION</string>
<key>CFBundleVersion</key><string>$VERSION</string>
<key>HomewingEngine</key><string>$(shasum -a 256 build/wheel/*.whl | cut -c1-16)</string>
<key>LSMinimumSystemVersion</key><string>14.0</string>
<key>NSMicrophoneUsageDescription</key><string>Homewing listens when you turn its microphone on, until you turn it off. What you say is written down on this Mac, and no sound is saved or sent.</string>
</dict></plist>
PLIST
codesign --force --sign - "$APP/Contents/Resources/uv"
codesign --force --sign - "$APP"
ditto -c -k --keepParent "$APP" build/Homewing-mac.zip
(cd build && shasum -a 256 Homewing-mac.zip > Homewing-mac.zip.sha256)
echo "Built $APP ($VERSION)"
