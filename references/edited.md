# Edited versions

Use this mode when the user requests edited photos and videos. Run it against an existing encrypted original archive. Keep the archive outside Git. The app reads Photos and writes only to the Edited subdirectory on the archive volume. Use the same Mac and Photos library on subsequent runs. Keep the drive connected and unlocked. The app prevents idle system sleep while it runs.

## Select the current edits

Set volume and archive to the verified absolute paths. Set expected to the number of adjusted assets in the current inventory. Count each Live Photo once. The app counts photos and videos with PhotoKit adjustments, including hidden items and burst frames. It stops before writing if the expected count differs. Review the aggregate counts before restarting with the live count. Review any items without archived originals.

```bash
build=$(bash scripts/build.sh)
bash scripts/start.sh --check "$build" "$volume" "$expected"
bash scripts/start.sh --edited "$build" "$volume" "$expected" "$archive"
cat "$build/status.json"
```

macOS can request Photos and removable drive access. The app holds the archive lock and verifies the size, date and SHA-256 digest of every previously recorded edit. It stops on conflicts. A large archive can take time to verify. Wait for edited-ready. Check total, target, editStats, zero failures and zero media requests. Only release the authorized selection. The ready stage waits up to 20 minutes.

```bash
python3 -B scripts/edited.py --release "$build" --expected "$expected"
cat "$archive/Edited/export-status.json"
```

The archive status is periodic. The build status updates for each item. To stop after the active item, create an empty STOP file in the build directory. Wait for the process to exit. To resume, use a fresh build and the same archive. Do not remove pending receipts. A restart scans current edits again and reuses verified files from previous runs, including partially completed Live Photos.

## Files, dates and metadata

All renditions are in Edited. The app requests the stored full-size adjusted photo, video and available adjusted Live Photo motion component. When a primary rendition is unavailable, it can request the current image or render the current video composition at high quality. The source field records the method. A rendered video can require transcoding. It does not substitute original media for missing edits. If a Live Photo has no separately adjusted video, keep its original motion component in Originals.

The file key combines the local Photos identifier and adjustment timestamp, with modification time as a fallback. A suffix identifies the component. A later edit gets a new key. Old versions remain in place, even if the user reverts or removes the edit from Photos. Do not edit items during the run. This process cannot recover previous edits that were never exported.

Both Finder dates use the creation date from the original manifest or Photos. Embedded metadata remains as supplied by the rendition. The camera and Photos can provide different metadata. Keep the original archive and the JSON records together. Each dated directory in Edited/Manifests contains items.jsonl, albums.json and a summary after completion. The item records link relative paths to original names and files, Photos dates, captions, keywords, favorites, album membership, available coordinates and version identifiers. Metadata changes can appear in a new catalog without a new media file. Keep all records private.

## Verify

Wait for complete or incomplete. Check the saved media, recorded dates, metadata and album links with the offline audit. It reads all recorded versions and checks the latest run. It outputs aggregate counts only.

```bash
caffeinate -im python3 -B scripts/edited.py --audit "$archive" --expected "$expected"
```

Report any failures, unavailable or undated items, file errors or unexplained differences. On a stopped run preserve the ledger, partial history and receipts for investigation. Never truncate a partial row or overwrite a conflicting rendition. The edited manifest is independent of the original manifest. Do not mark incomplete original Live Photos as recovered based on an edited rendition.
