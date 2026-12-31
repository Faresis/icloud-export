#!/bin/bash
# Build outside the repository. No Photos access and no export.
set -euo pipefail
cd "$(dirname "$0")"
base=$(mktemp -d /private/tmp/icloud-export.XXXXXXXX)
app="$base/Photos Export.app"
mkdir -p "$app/Contents/MacOS"
cp Info.plist "$app/Contents/Info.plist"
cp Pilot.swift "$base/main.swift"
xcrun swiftc -swift-version 5 -module-cache-path "$base/modules" "$base/main.swift" Archive.swift Edited.swift Metadata.swift Timestamps.swift -o "$app/Contents/MacOS/Pilot"
codesign --force --sign - "$app"
codesign --verify "$app"
printf '%s\n' "$base"
