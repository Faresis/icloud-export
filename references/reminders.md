# Reminders

Use a static copy of the macOS Reminders group container. Confirm the iCloud account and the number of lists, top-level items, subtasks and completed items before exporting. A snapshot can contain more rows than the app shows because the list view can omit subtasks. Check for rows marked for deletion. Keep the entire snapshot private. It can contain historical information, shared items and location metadata.

## Procedure

1. Select the directory containing Container_v1/Stores. Keep the SQLite databases and their matching transaction logs together. Use a fresh, consistent copy for each update. The program requires one populated reminder store and stops if the scope is ambiguous.
2. Use an unlocked encrypted external APFS volume and an existing parent directory. Confirm the device identity. Start in a new destination and keep that destination for future exports. Run one writer at a time.
3. Run from the skill directory on macOS with Python 3.9 or later. Replace the example paths and count. The expected count includes subtasks. Omit the count only for the initial preview if unknown. Compare the preview with the app before proceeding.

```bash
volume="/Volumes/Archive"
dest="$volume/Backup/reminders"
src="$HOME/Downloads/RemindersSnapshot"
diskutil info "$volume"
volume_id=$(diskutil info -plist "$volume" | plutil -extract VolumeUUID raw -)
options=(--source "$src" --dest "$dest" --volume-id "$volume_id" --expected 25)
caffeinate -im python3 -B scripts/reminders.py preview "${options[@]}"
caffeinate -im python3 -B scripts/reminders.py export "${options[@]}"
caffeinate -im python3 -B scripts/reminders.py verify "${options[@]}"
```

Preview uses temporary space on the encrypted volume. It creates no archive files. Export automatically runs the audit. Verify repeats the checks against the same snapshot. Compare two export runs on identical input to confirm that existing files are skipped. Check verified counts, exceptions, missing paths and pending files. Report only totals, error codes and requested output paths.

## Archive

- Native preserves the original store, including journals and internal Apple data. The scanner skips Finder .DS_Store files and transient system directories. External or unresolved links are recorded without following them. A native copy is not a guarantee of future iCloud restoration.
- JSON contains one UTF-8 file per nondeleted reminder, including subtasks. Each file uses the source creation and modification dates. UTC timestamps and raw Apple reference seconds preserve the original values. Tasks link to parents and lists by unique identifier. lists.json describes regular and smart lists, order data and sections. Encrypted storage is essential because these files include reminder text and notes.
- iCalendar contains a VTODO calendar for each regular list. Standard fields include due dates, completion status, categories, supported recurrence rules and timed alarms. The container file spans the earliest creation date and latest modification date in its list. If the original start is at or after the due time, X-APPLE-START preserves that value. Time zone labels and flags have custom fields. Vehicle triggers, Apple-specific relative alerts, advanced recurrence selectors and smart-list behavior can require JSON or the native store. Check totals for calendarRules and calendarAlarms. Different clients support different fields. Keep the entire folder tree together for relative image links.
- Attachments contains the original image bytes checked against database sizes and SHA-512 values. Web links are preserved without fetching remote resources.
- Manifests/current.json lists the current source and portable files with SHA-256 digests and dates. The hidden .icloud-export directory contains the running ledger, dated manifests, previous versions, and reminders-verification.json. The audit covers the current manifest too.

Later exports compare hashes and dates, skip unchanged files, preserve old versions before updating changed paths and retain removed paths. Use the current manifest to identify the active file set. Stop on a damaged destination, unexpected count, unsupported schema, missing file or checksum error. Do not delete recovery files or change sync settings.

Run synthetic tests with `python3 -B -m unittest discover -s tests`. The calendar format follows [RFC 5545](https://www.rfc-editor.org/rfc/rfc5545.html).
