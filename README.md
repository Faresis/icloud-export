# iCloud Export

Export original photos and videos from Apple Photos on a Mac to an encrypted external drive. Run it again to add new items while keeping existing files in place.

The exporter uses Apple's PhotoKit on your Mac. It can download originals from iCloud when the Mac has only a preview. It processes one resource at a time, verifies the saved bytes with SHA-256 and records each completed item. You can use the terminal or an agent that reads [SKILL.md](SKILL.md).

This project supports iCloud Photos only. It does not export iCloud Drive, device backups or other iCloud services.

## Before you start

- Use a Mac with macOS 27 or later, the matching Xcode Command Line Tools and Python 3.9 or later.
- Check that your System Photo Library has finished syncing with iCloud. Use the same Mac and library for later runs.
- Connect and unlock a writable, encrypted external APFS volume. The app does not format the drive. It checks only the destination and keeps a 5 GB margin there. Photos manages its own local cache.
- Keep the archive outside the repository. Manifests and metadata can contain private filenames, dates, Photos identifiers, captions, keywords and album names. Keep them off GitHub. Share only aggregate counts or error codes when reporting an issue.

## Try a small export

### 1. Build and check the destination

Replace `/Volumes/Archive` with the mount point of your encrypted drive. Keep the same terminal session for the following steps.

```bash
git clone https://github.com/Faresis/icloud-export.git
cd icloud-export
volume="/Volumes/Archive"
count=10
build=$(bash scripts/build.sh)
bash scripts/start.sh --check "$build" "$volume" "$count"
```

The build creates a locally signed app in a temporary directory. The check confirms the app signature and records the volume ID. Neither step requests photos. Continue only if the check passes.

### 2. Export the oldest 10 visible items

```bash
bash scripts/start.sh --export-new-pilot "$build" "$volume" "$count"
archive="$volume/Photos Pilot - ${build##*.}"
printf 'Archive: %s\n' "$archive"
```

If macOS asks, grant **Photos Export** full Photos access and access to the external drive. The app reads originals and does not edit the library. It runs in the background. Check progress with this command.

```bash
cat "$build/status.json"
```

Wait for `"stage":"complete"` and zero failures. If the app stops, keep the output and check the [Photos procedure](references/photos.md). To request a stop after the current item, run `touch "$build/STOP"`. Wait for the app to exit before disconnecting the drive.

### 3. Verify the files and save a dated record

```bash
python3 -B scripts/history.py "$archive" --run "$count" "$build/status.json" --lock
```

This command checks the files and saves a manifest and summary for the run. The optional `--lock` flag protects these two files from accidental changes. The drive owner can remove the lock. Save the records before the temporary build directory is cleared.

## Add more items

**Use the [incremental procedure](references/additive.md) for every later run.** Starting another pilot creates a separate archive.

Set the target to the total number of items you want. For example, if the archive has 10 items, a target of 25 adds 15. A repeat at 25 should request zero originals. After an interruption, keep the original start and target counts. The exporter checks the files and matches Photos IDs before it downloads anything. It stops if an existing item is missing or ambiguous.

### Export the full library

Start with a verified pilot archive. Use full mode only if you want to include hidden and undated items. With no pending selection, set `start` to the number of complete items in the archive. Photos supplies the full target during the check.

```bash
build=$(bash scripts/build.sh)
bash scripts/start.sh --check "$build" "$volume" "$start"
bash scripts/start.sh --full "$build" "$volume" "$start" "$archive" "$start"
cat "$build/status.json"
```

Wait for `ready`. Confirm that `skipped` equals the starting count, `requests` is zero and `skipped + total` equals the displayed target. Use that target with [the release and verification steps](references/additive.md#preview-or-extend). If the exporter stops, follow [the restart instructions](references/additive.md#full-library-restart). Keep the pending records for any [incomplete Live Photos](references/additive.md#additional-items-and-incomplete-live-photos).

## Export edited versions

Follow [Edited versions](references/edited.md) to add current photos and videos to an existing archive. This separate operation preserves originals, skips verified versions, keeps earlier edits and saves a dated metadata catalog.

## Archive layout

```text
Photos Pilot - …/
├── Originals/       Original media from all runs
├── Edited/          Optional edited media, metadata and history
├── manifest.jsonl   One record per completed Photos item
├── Manifests/       Dated records and summaries
├── Metadata/        Dated JSON catalogs with file and album links
├── Live Photo Recovery/   Optional copies of available components
└── .pending/        Recovery data for an active or interrupted run
```

Keep these entries together. You can move the entire folder after the app exits. Use the new path as `archive` on the next run.

- **Included** — visible photos and videos with creation dates, individual burst frames and available original components. A Live Photo can produce a still image and a video.
- **Metadata** — the app sets both Finder dates from the Photos creation date of each new item. It keeps embedded metadata intact and saves a [portable catalog](references/metadata.md) with captions, keywords, favorites and album membership.
- **Excluded from the pilot** — hidden or undated items, edited versions and edit history.
- **Verification** — checksums verify the saved bytes against the bytes received from Photos. Only the live comparison checks the current library. Two Photos IDs can refer to identical content.
- **Portability** — files retain their original formats. Reading an encrypted APFS drive requires compatible software.

## Use with an agent

Point the agent to [SKILL.md](SKILL.md). For local Codex discovery, you can clone this repository into `~/.codex/skills/icloud-export`. For example, you can ask the agent to preview an export.

> Use $icloud-export to preview an extension from 10 to 25 items. Report only counts. Do not download any originals.

## Development

Run the offline tests from the repository root. They use synthetic files and require no access to Photos.

```bash
python3 -B -m unittest discover -s tests -v
work=$(mktemp -d)
xcrun swiftc scripts/Timestamps.swift tests/TestTimestamps.swift -o "$work/test-dates"
"$work/test-dates" "$work"
```

## License

[MIT](LICENSE)
