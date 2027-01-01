# Calendar

Use this procedure on a trusted Mac. Keep the offline Calendar snapshot and the exported files private. Never publish database contents, account identifiers, titles, attendee details, dates, or logs.

## Scope and preparation

1. Use a fresh, consistent, offline copy of the Calendar group container. Include Calendar.sqlitedb, its matching transaction log and the attachment tree. Do not use the live database. The script validates the log frames and checks database integrity. It stops for a partial log, an unsupported schema or an ambiguous account.
2. Identify the correct unlocked encrypted external APFS volume. Confirm the volume identifier. Select an existing parent directory and a separate Calendar destination. Use the same destination for later runs.
3. Run from the skill directory with Python 3.9 or later. Replace sample paths and counts. Preview can omit the counts for an initial inventory. Check the calendar and event counts before export. Count each modified occurrence as a separate record. Do not count generated occurrences.

```bash
volume="/Volumes/Archive"
dest="$volume/Backup/calendar"
src="$HOME/Downloads/CalendarSnapshot"
diskutil info "$volume"
volume_id=$(diskutil info -plist "$volume" | plutil -extract VolumeUUID raw -)
options=(--source "$src" --dest "$dest" --volume-id "$volume_id")
caffeinate -im python3 -B scripts/calendar_export.py preview "${options[@]}"
options+=(--calendars 2 --expected 25)
caffeinate -im python3 -B scripts/calendar_export.py export "${options[@]}"
caffeinate -im python3 -B scripts/calendar_export.py verify "${options[@]}"
```

All modes use temporary space on the encrypted destination volume for a database snapshot and conversion checks. The temporary database includes other accounts. The script removes it when the command exits normally. Preview creates no archive files. Export includes an automatic audit. Verify checks the same source snapshot again. Use one writer at a time.

## Contents and limits

- The account filter requires exactly one enabled iCloud store with type 2 and the name iCloud. Compare the inventory to the app. Other stores, change logs, occurrence caches, unrelated files and external links are excluded. No mixed native database is archived. This is a local snapshot. It cannot prove server completeness or restore an entire iCloud account.
- JSON/calendars.json stores calendar details, including empty calendars. Each event has its own JSON file with source fields and related records. Binary fields use Base64. Original Apple date values remain in the source fields. Additional UTC timestamps use the reference date of January 1, 2001. Interpret floating times and all-day dates using the original time zone flags. File dates use the original creation and modification times. If creation time is missing, the file uses the modification time and JSON keeps the original null value.
- iCalendar contains one .ics file per calendar. Modified instances use their master UID and RECURRENCE-ID. Exclusions use EXDATE. Calendar exports inclusive all-day end times, which the script converts to exclusive end dates. Named time zones include explicit transitions over the event range. For open recurring events the time zone data spans 100 years from the start. Fixed offsets use UTC. Calendar applications may ignore empty calendars or custom fields.
- Recurrence conversion supports daily, weekly, monthly and yearly rules, weekday selectors and set positions. The converter interprets week start as 1 for Monday through 7 for Sunday. Keep the source numbers in JSON. Check multiweek rules that specify multiple weekdays against the app. An end before the start produces X-APPLE-ORIGINAL-RRULE and a warning count instead of a standard rule. Check invalidRanges.
- Only supported explicit timed alarms become display alarms. Default alarms without times, participants, sharing, and other Apple fields remain in JSON. Keep the whole tree together for relative attachment links. Each attachment must match the local path, identifier, filename and size. Unresolved references stay in JSON. No downloads occur. Check unresolved before declaring attachments complete.
- Manifests/current.json lists the active source-derived files with SHA-256 and dates. The hidden .icloud-export directory contains dated records, history and calendar-verification.json. The audit checks SHA-256, file dates, event JSON, event identifiers, recurrence counts, alarm counts and attachment references. It does not test imports in a calendar app.

Repeat export on the unchanged snapshot. Confirm that all files are skipped and verified. Changed files keep their previous versions. Removed paths remain in the archive. Check the current manifest for the active set. Report aggregate totals and exceptions only. Run synthetic tests with `python3 -B -m unittest discover -s tests -p test_calendar_export.py`.
