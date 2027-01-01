---
name: icloud-export
description: Export Contacts, Calendar, Safari bookmarks and Reading List, Reminders, iCloud Mail, Notes, iCloud Drive, and original or edited Photos media from a trusted Mac to an encrypted local drive. Verify the archive and incrementally add changes.
---

# iCloud export

Run local commands from the skill directory. Use only the categories the user selected.

## Contacts, Calendar and Safari

Use a fresh local snapshot for each category. Check access, account scope and item counts before writing. Keep database files together with their transaction logs. Do not follow links out of the snapshot. Use a separate folder for each category on the verified encrypted volume. Independent exports can run in parallel. Use only one writer per destination.

If the user has supplied snapshots, work from those copies. If a new snapshot is needed, wait for sync to finish, quit the app and copy the following source with its timestamps to a new private folder. Keep snapshots outside synced folders and the repository. Check the paths on the current Mac. If macOS blocks access, request access only to the required source.

| Category | Source on macOS | Suggested archive folder |
|---|---|---|
| Contacts | `~/Library/Application Support/AddressBook` | `contacts` |
| Calendar | `~/Library/Group Containers/group.com.apple.calendar` | `calendar` |
| Safari | `~/Library/Safari/Bookmarks.plist` | `safari` |

- **[Contacts](references/contacts.md)**. Confirm which synchronized stores the user wants. Count cards by store. Preserve groups, memberships, available photos and original dates. Keep separate cards even if they refer to the same person. Report unavailable images.
- **[Calendar](references/calendar.md)**. Identify iCloud calendars separately from other accounts. Count recurring series and modified occurrences separately. Check exceptions, alarms, dates and attachments. Keep unrelated calendars out of the archive.
- **[Safari](references/safari.md)**. Use only the bookmarks property list. Preserve the folder hierarchy, Favorites and Reading List metadata. Exclude browser history, passwords and cookies.

Compare the export with the snapshot. Check SHA-256, dates and record counts. Report missing source data separately from copy errors. Test incremental behavior by repeating the export with the same snapshot. Confirm that the second run skips every unchanged file. For later updates, use the same destinations and check the new snapshot counts before exporting.

## Reminders

Follow [Reminders export and verification](references/reminders.md). Use a fresh offline snapshot. Count top-level reminders and subtasks separately. Preserve the native files, original dates, structured JSON, iCalendar lists and attachments. Compare the archive to the source and report unsupported calendar fields and link exceptions.

## iCloud Mail

Follow [Mail reconstruction and verification](references/mail.md). Limit the inventory to the matching iCloud account. Test the unresolved attachment references before exporting. Use the native snapshot and self-contained EML files. Verify dated manifests, message counts and SHA-256 checksums. Report any newer messages and any parts available only in the native archive.

## Apple Notes

Follow [Notes export and verification](references/notes.md) for a fresh offline Notes snapshot. Confirm account scope, protected counts, destination identity and attachment availability. Preserve the native store, convert only unprotected notes to Markdown and verify the archive against the source. Review missing representations and size differences before reporting completion. Never change locks or sync settings.

## iCloud Drive

Follow [Drive export and verification](references/drive.md). Confirm the mounted destination, inventory the synced folders and selected app document folders, request any cloud-only files, copy incrementally and verify against the source. Keep version history and records on the encrypted volume. Never follow an external link or delete source data.

## Photos

- **Check files offline**. Run `python3 -B scripts/plan.py "$archive" --expected "$count"` with the expected total. Add `--replay` for a simulation based on saved records. This does not check the live library.
- **Compare with Photos**. Follow [Incremental export](references/additive.md) in preview mode. The app checks the local files and reads PhotoKit metadata. It does not request original data.
- **Full library**. Follow [Full-library restart](references/additive.md#full-library-restart) for a saved full-library queue. Only the external archive volume controls the free-space check. Do not change macOS storage settings.
- **Edited photos and videos**. For an authorized export of current edits, follow [Edited versions](references/edited.md). Use the existing archive as the argument. Keep the independent Edited directory, dated metadata and previous versions. Verify the result with scripts/edited.py.
- **Extend or resume**. Follow [Incremental export](references/additive.md) with the authorized initial count and target total. Keep the same target after an interruption. Stop if an archive or identity check fails. Never use a fresh pilot to resume.
- **Start a new archive**. Follow [Photos procedure](references/photos.md) for a new sample only. It exports up to 1,000 of the earliest visible dated items to a new directory.

The app automatically sets creation and modification times on new media, including both Live Photo components and recovered stills. It saves a dated JSON catalog on each export. Follow [Dates and metadata](references/metadata.md) to verify the catalog, refresh it independently, or restore dates in a preexisting archive. Leave the original media bytes and embedded metadata intact.

Completed items share one Originals directory. Preserve the working manifest, recovery records, metadata and dated manifests. Run the independent audit and seal the run after a successful export.

Keep media, names, capture dates, IDs, raw diagnostics, manifests and private paths on the user's device. Return only aggregate counts, sizes, error codes and requested output paths. Keep passphrases in the macOS interface. Never add archive data to the skill or Git.

Keep the Photos library, drive format, synchronization and account security settings unchanged. A local export can download originals through PhotoKit or request document contents through macOS.
