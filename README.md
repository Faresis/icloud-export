# iCloud Export

Export original photos and videos from Apple Photos on a Mac to an encrypted external drive. Run it again to add new items while keeping existing files in place.

The exporter uses Apple's PhotoKit on your Mac. It can download originals from iCloud when the Mac has only a preview. It processes one resource at a time, verifies the saved bytes with SHA-256 and records each completed item. You can use the terminal or an agent that reads [SKILL.md](SKILL.md).

This project supports iCloud Photos only. It does not export iCloud Drive, device backups or other iCloud services.

## Before you start

- Use a Mac with macOS 27 or later, the matching Xcode Command Line Tools and Python 3.9 or later.
- Check that your System Photo Library has finished syncing with iCloud. Use the same Mac and library for later runs.
- Connect and unlock a writable, encrypted external APFS volume. The app does not format the drive. It checks for more than 20 GB free on the Mac and 5 GB on the destination. Allow additional space for your media.
- Keep the archive outside the repository. Manifests contain private filenames, dates and Photos identifiers. Never attach them to a public issue.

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

## Archive layout

```text
Photos Pilot - …/
├── Originals/       Original media from all runs
├── manifest.jsonl   One record per completed Photos item
├── Manifests/       Dated records and summaries
└── .pending/        Recovery data for an active or interrupted run
```

Keep these entries together. You can move the entire folder after the app exits. Use the new path as `archive` on the next run.

- **Included** — visible photos and videos with creation dates, individual burst frames and available original components. A Live Photo can produce a still image and a video.
- **Excluded** — hidden or undated items, edited versions, album membership and edit history.
- **Verification** — checksums verify the saved bytes against the bytes received from Photos. Only the live comparison checks the current library. Two Photos IDs can refer to identical content.
- **Portability** — files retain their original formats. Reading an encrypted APFS drive requires compatible software.

## Use with an agent

Point the agent to [SKILL.md](SKILL.md). For local Codex discovery, you can clone this repository into `~/.codex/skills/icloud-export`. For example, you can ask the agent to preview an export.

> Use $icloud-export to preview an extension from 10 to 25 items. Report only counts. Do not download any originals.

## Development

Run the offline tests from the repository root. They use synthetic files and require no access to Photos.

```bash
python3 -B -m unittest discover -s tests -v
```

## License

[MIT](LICENSE)
