# Safari bookmarks and Reading List

Use only a local, static copy of Bookmarks.plist. Preserve its file dates when you make the copy. Do not read browsing history, cookies, passwords or other Safari files. The copy describes the local bookmark tree at the time of capture. It cannot confirm iCloud sync status. Keep the archive private because URLs, titles and sync data may contain personal information.

## Procedure

1. Confirm the identity of the unlocked external encrypted APFS volume. Select an existing parent directory and a new archive directory for the first run. Reuse the same archive directory for later runs.
2. Run the preview from the skill directory on macOS with Python 3.9 or later. Replace the example paths. Compare the totals with Safari. Favorites are included in bookmarks. The total is the sum of bookmarks and Reading List entries. Built-in folders and proxy shortcuts do not count as bookmarks.
3. Replace the example count with the confirmed total. Run export. Each export automatically checks the files against the snapshot. Run verify to repeat the checks separately. Use the same unchanged snapshot and one writer at a time.

```bash
volume="/Volumes/Archive"
dest="$volume/Backup/safari"
src="$HOME/Downloads/SafariSnapshot/Bookmarks.plist"
diskutil info "$volume"
volume_id=$(diskutil info -plist "$volume" | plutil -extract VolumeUUID raw -)
options=(--source "$src" --dest "$dest" --volume-id "$volume_id")
python3 -B scripts/safari.py preview "${options[@]}"
expected=25
python3 -B scripts/safari.py export "${options[@]}" --expected "$expected"
python3 -B scripts/safari.py verify "${options[@]}" --expected "$expected"
```

## Files and verification

- Bookmarks.plist preserves the original file and metadata.
- Bookmarks.json contains an ordered entry list with folder paths and a separate copy of the entire plist tree. Binary fields use base64. Dates use UTC. Sync record creation and modification dates are optional. These dates may differ from the dates when the user added bookmarks.
- Bookmarks.html contains an importable Netscape bookmark tree. Reading List items are regular links in a separate folder. The HTML includes only valid HTTP and HTTPS links. It uses explicit Reading List addition dates when available. Check htmlOmitted and retain the other formats for omitted links and Safari-specific information.
- All three files use the creation and modification dates of the source snapshot. Each run compares SHA-256 checksums, dates and metadata, verifies the JSON structure and checks the HTML links in order. Report counts only. Stop on count differences, unexpected records or verification errors.
- The hidden .icloud-export folder contains dated manifests, previous versions and safari-verification.json. Changes apply to whole files. Repeat export with the same snapshot to confirm all three files are skipped. No remote pages are fetched.

Run synthetic tests with `python3 -B -m unittest discover -s tests -p 'test_safari.py'`.
