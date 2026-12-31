# iCloud Drive

Use a trusted Mac, Python 3.9 or later with the macOS command line tools, and a writable external APFS volume with encryption enabled. Keep the drive mounted and unlocked. Use an empty destination for the first copy. Always select the same archive on subsequent runs.

## Scope

Inventory the iCloud Drive root. Resolve the special Desktop and Documents links only if they point to the matching home folders. Confirm these folders sync to iCloud. Include the complete folder trees, packages, empty directories, dotfiles and local files inside the selected trees. The data visible on this Mac can differ from the account storage figure. Exclude Finder .DS_Store files, trash and transient system directories. Stop if there are legacy .icloud placeholders or ambiguous paths.

Some apps keep their visible documents in separate containers. Use --app for each selected app. Supported names are Pages, Numbers, Keynote, GarageBand and Shortcuts. The script reads only the Documents folder of those containers. Review differences from Finder before stating that the archive is complete. Do not add arbitrary app databases or previously excluded categories.

## Procedure

Run from the skill directory. Replace the example paths. Check the volume identity against the intended device. Use the same app selection on each run.

```bash
volume="/Volumes/Archive"
dest="$volume/Backup/icloud drive"
diskutil info "$volume"
volume_id=$(diskutil info -plist "$volume" | plutil -extract VolumeUUID raw -)
options=(--dest "$dest" --volume-id "$volume_id" --app Pages --app Numbers --app Keynote --app GarageBand --app Shortcuts)
python3 -B scripts/drive.py inventory "${options[@]}"
work=$(mktemp -d)
xcrun swiftc -O scripts/DownloadDrive.swift -o "$work/download"
caffeinate -im python3 -Bu scripts/drive.py download "${options[@]}" --helper "$work/download"
caffeinate -im python3 -Bu scripts/drive.py copy "${options[@]}"
caffeinate -im python3 -Bu scripts/drive.py verify "${options[@]}"
```

The inventory reads metadata only. Download uses the Mac's normal iCloud cache. No cloud-only placeholder counts as an archived file. The copy can begin during downloads. Repeat download and copy if files are still offline. Keep the source stable during the final pass. A STOP file in .icloud-export requests a stop at a checkpoint. Avoid simultaneous writers. Do not change sync settings or evict cached files.

## Incremental behavior

The copy verifies file bytes with SHA-256 and compares names, modes, creation and modification times and portable extended attributes. The native macOS copy includes ACLs and resource forks when available. It uses the destination volume's security and storage settings. OS-managed provenance, synchronization and access metadata can differ. The encrypted records include the original quarantine value when present. Never weaken quarantine controls.

Skip matches. Keep changed files under .icloud-export/versions before installing the new copies. Retain files removed from the source. A destination conflict requires investigation. Do not overwrite a damaged file, erase pending files or truncate records. Internal relative links keep their targets within the copy. Absolute, external or unresolved links have a record only. Report those exceptions. External cache contents are outside the export.

The hidden .icloud-export folder contains a running ledger, dated manifests, SHA-256 checksums, issue records, versions and the latest verification report. Keep it on the encrypted drive. The final verification compares the source and destination and checks the internal links. Check missing, extra, pending, external link and retained counts. A nonzero exit requires review. Never include names, paths, links, extended attribute values or raw errors in public reports.
