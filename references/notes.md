# Apple Notes

Use a static copy on a trusted Mac. Keep the data on the Mac and the encrypted external volume. Never send titles, paths, text, filenames, identifiers or database contents to an agent or a public repository. Return only aggregate counts and the requested archive path.

## Source

1. Compare the iCloud account count, locked count and folder count in Notes with the offline inventory. Check that synchronization has finished. Do not change iCloud settings. Use a fresh snapshot for each new export. A previous copy in Downloads does not update when Notes changes.
2. Use the copied group.com.apple.notes folder containing NoteStore.sqlite, its matching transaction log if present, and Accounts. A repeated Finder or shell copy can nest a second store. Select the complete directory explicitly. Never mix a database and transaction log from separate copies. Keep the original snapshot unchanged.
3. Check the device identity and the destination. Use an unlocked external encrypted APFS volume. Start with a new notes folder under an existing backup folder. On later runs use that same destination. Use one writer at a time. Keep 5 GB free in addition to the archive and temporary conversion files.

## Commands

Run from the skill root with Python 3.9 or later on macOS. Replace the example paths and count. The expected count is for unprotected notes only. Omit the count on a first preview if unknown. Compare the reported count with the authorized scope before export.

```bash
src="$HOME/Downloads/NotesSnapshot/group.com.apple.notes"
volume="/Volumes/Archive"
dest="$volume/Backup/notes"
diskutil info "$volume"
volume_id=$(diskutil info -plist "$volume" | plutil -extract VolumeUUID raw -)
options=(--source "$src" --dest "$dest" --volume-id "$volume_id" --expected 25)
python3 -B scripts/notes.py preview "${options[@]}"
caffeinate -im python3 -Bu scripts/notes.py export "${options[@]}"
caffeinate -im python3 -Bu scripts/notes.py verify "${options[@]}"
```

Preview uses temporary space on the encrypted drive and does not add files to the archive. Export automatically runs verification. The separate verify command repeats it against the same snapshot. It regenerates expected Markdown and metadata in temporary storage. A different snapshot can cause a source mismatch.

## Archive layout

- Native contains the copied store including encrypted records and account data. The scanner excludes Finder .DS_Store files and transient system directories. It rejects symlinks and placeholders. The copy preserves the database, transaction log and media together. No supported restore into iCloud is assumed.
- Markdown contains unprotected notes in the source folder hierarchy. Filenames use sanitized titles and a stable suffix on collision. Each file includes a JSON-compatible YAML header with the original title, identifier, UTC dates, pinned status and sharing indicator. The exporter sets filesystem creation and modification times from the note records.
- Attachments contains original files and available PDF and image versions from unprotected notes. Relative links work offline. Keep Markdown and Attachments together. Gallery order, rich text, interactive elements and collaboration history may differ from Notes. The native store retains the original representation.
- Metadata/notes.json lists original folder names, hierarchy, note metadata, file mappings, hashes and warnings. It can contain private data. missingRendering counts placeholders for embedded items with no usable representation. differentRecordedSizes counts differences from database size fields. Verify those files against the actual source bytes.
- .icloud-export holds the ledger, dated manifests, verification results, prior versions and notes-verification.json. A checksum proves byte integrity for the selected source. It cannot prove that iCloud supplied every item or that Markdown preserves all visual detail.

## Incremental runs

The exporter rebuilds its comparison data on the encrypted drive. It skips matching saved files, versions changed paths, and retains removed or renamed paths. Use the latest catalog to identify the current set. A previously unprotected note can remain in history after it becomes locked. Keep the whole archive private. Do not open the archived database in Notes or modify its journals.

Stop on a failed audit, changed source, unknown schema or destination conflict. Do not overwrite damaged copies or delete unknown files. Check protected counts, attachment warnings, table counts, pending files, retained files and version counts. Verify that a repeat export of an identical snapshot skips all existing files.

## Scope and format

This module supports a single account with the tested modern Notes schema. It reads note bodies only for eligible unprotected records. It does not unlock notes, remove passwords or contact iCloud. The folder count can include empty and internal database folders. Native files retain available source metadata through the Drive copy module. Folder dates for generated output are deterministic and do not represent original folder creation dates.

Format references include the [Notes protobuf schema](https://github.com/threeplanetssoftware/apple_cloud_notes_parser/blob/master/proto/notestore.proto) and the [Obsidian table converter](https://github.com/obsidianmd/obsidian-importer/blob/master/src/formats/apple-notes/convert-table.ts). Run offline tests with `python3 -B -m unittest discover -s tests`.
