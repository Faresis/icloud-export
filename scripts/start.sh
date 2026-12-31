#!/bin/bash
# Check the encrypted external drive and launch the requested Photos mode.
set -euo pipefail
if [[ $# == 5 && "$1" == --edited ]]; then set -- "$@" 1; fi
if [[ $# == 6 && ( "$1" == --preview || "$1" == --extend || "$1" == --full || "$1" == --metadata || "$1" == --edited ) ]]; then
    [[ "$5" == "$3/"* && -d "$5" && ! -L "$5" && "$6" =~ ^[1-9][0-9]{0,7}$ ]]
elif [[ $# != 4 || ( "$1" != --export-new-pilot && "$1" != --check ) ]]; then
    echo 'Usage: bash start.sh (--check|--export-new-pilot) BUILD_DIR /Volumes/NAME COUNT' >&2
    echo '       bash start.sh (--preview|--extend|--full|--metadata) BUILD_DIR /Volumes/NAME TARGET ARCHIVE START' >&2
    echo '       bash start.sh --edited BUILD_DIR /Volumes/NAME EXPECTED_EDITED_COUNT ARCHIVE' >&2
    exit 2
fi
base=$2
mount=$3
count=$4
[[ "$base" =~ ^/private/tmp/icloud-export\.[[:alnum:]]{8}$ && -d "$base" && ! -L "$base" ]]
[[ "$mount" =~ ^/Volumes/[^/]+$ && -d "$mount" && ! -L "$mount" ]]
[[ "$count" =~ ^[1-9][0-9]{0,7}$ ]]
if [[ "$1" == --export-new-pilot ]]; then [[ "$count" -le 1000 ]]; fi
app="$base/Photos Export.app"
codesign --verify "$app"
# Read only the local volume identity. Never store it in project files.
volume_id=$(diskutil info -plist "$mount" | python3 -B -c '
import sys, plistlib, uuid
d=plistlib.loads(sys.stdin.buffer.read())
if not (d.get("MountPoint")==sys.argv[1] and d.get("Internal") is False
        and d.get("FileVault") is True and d.get("FilesystemType")=="apfs"
        and d.get("Writable") is True and d.get("WritableVolume") is True):
    sys.exit("Expected a writable external APFS volume with FileVault enabled.")
print(uuid.UUID(d["VolumeUUID"]))
' "$mount")
pin="$base/volume-id"
if [[ "$1" == --check && ! -e "$pin" ]]; then
    (umask 077; set -C; echo "$volume_id" > "$pin")
fi
if [[ ! -f "$pin" || -L "$pin" || "$(<"$pin")" != "$volume_id" ]]; then
    echo "Missing preflight or volume changed. Stop and verify the drive." >&2
    exit 1
fi
if [[ "$1" == --check ]]; then echo "Preflight passed."; exit 0; fi
if [[ "$1" == --preview || "$1" == --extend || "$1" == --full || "$1" == --metadata || "$1" == --edited ]]; then
    if [[ "$1" == --preview && -d "$base/started" ]]; then
        # Preserve the completed run before a read-only live repeat on the same signed app.
        python3 -B - "$base" <<'PYTHON'
import json, pathlib, sys
base = pathlib.Path(sys.argv[1])
status = base / "status.json"
data = json.loads(status.read_bytes())
if data["stage"] != "complete" or (base / "export-status.json").exists():
    sys.exit("Only one follow-up preview of a completed export is allowed.")
status.rename(base / "export-status.json")
PYTHON
    else
        [[ ! -e "$base/GO" && ! -e "$base/STOP" ]]
        mkdir "$base/started"
    fi
    open -n "$app" --args "$1" "$mount" "$volume_id" "$count" "$5" "$6"
    exit
fi
mkdir "$base/started"
open -n "$app" --args --export-new-pilot "$mount" "$volume_id" "$count"
