# Contacts

Use a consistent offline copy of the Contacts address book. Include the Sources directory, SQLite databases, matching transaction logs and image files. The exporter selects every synchronized store in Sources. It excludes the separate top-level local database and local profile. Confirm that the user wants all selected stores. CardDAV paths and image hosts alone cannot establish the primary account. Count contact cards separately from people because a person can have a card in several stores.

## Procedure

1. Check the encrypted external APFS volume and the existing parent directory. Keep the snapshot unchanged throughout the run. The preview creates temporary files only on the encrypted volume. Use the same archive path for later runs.
2. From the skill directory on macOS, replace the example paths and counts. Inspect the preview before export. Run one writer at a time. The exporter depends on the local drive and reminders modules and Python 3.9 or later.
3. Run the export. It verifies the archive automatically. Repeat it on the same input to test that all matches are skipped. Use verify to repeat the audit without exporting. Verify writes an audit report.

```bash
volume="/Volumes/Archive"
dest="$volume/Backup/contacts"
src="$HOME/Downloads/ContactSnapshot"
diskutil info "$volume"
volume_id=$(diskutil info -plist "$volume" | plutil -extract VolumeUUID raw -)
options=(--source "$src" --dest "$dest" --volume-id "$volume_id")
caffeinate -im python3 -B scripts/contacts.py preview "${options[@]}"
options+=(--stores 1 --expected 25)
caffeinate -im python3 -B scripts/contacts.py export "${options[@]}"
caffeinate -im python3 -B scripts/contacts.py verify "${options[@]}"
```

## Archive and limits

- Native contains the source store directories. The exporter checks the SQLite logs and opens temporary database copies. It stops on incomplete or invalid logs, unexpected counts and missing required metadata. The native data can include private history. A native copy does not guarantee restoration to iCloud.
- vCards contains a vCard 3.0 file per contact, with embedded photos when available. A card without a name uses the organization, nickname, phone number or email address as a display name. The final fallback is Contact. Import support for custom fields and categories varies by app.
- JSON preserves per-card identifiers, dates, property rows, labels, group links, raw Apple metadata and image status. Groups contains separate JSON records for group membership, including the automatic all-contacts groups. The exporter uses stable names derived from source store and record identifiers.
- Photos and Thumbnails contain local image data. The exporter does not request remote images. It reports unavailable photos and HTML error responses. It stops on unresolved local image references. Card and group file dates come from the original database. Photo and thumbnail files use the parent card dates because separate capture dates are unavailable. Native files retain their own dates.
- Manifests/current.json identifies the current files, dates and SHA-256 checksums. The hidden .icloud-export directory contains dated reports, the ledger, previous versions and contacts-verification.json. Changed files receive a new version. Removed files remain in the archive. Use the current manifest to distinguish active records. The audit checks dates, SHA-256 values, JSON, memberships, vCard identifiers, property counts and embedded photos.

Report only aggregate counts, exceptions and requested archive paths. Keep the full snapshot, manifests and private metadata outside the repository. Run synthetic tests with `python3 -B -m unittest discover -s tests -p test_contacts.py`.
