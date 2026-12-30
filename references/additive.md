# Incremental Photos export

## Inputs and safety

Use a trusted Mac with macOS 27 or later, Swift command line tools and Python 3.9 or later. The source is the local system Photos library. Use the same Mac and library as the first export. The destination must be an unlocked, encrypted external APFS volume.

Confirm the drive, archive path and free space. Read the requested scope first. An archive has one Originals directory, one append-only manifest.jsonl, one hidden .pending directory during processing and a Manifests directory for completed runs. Keep them together. The program never deletes an original in response to an iCloud deletion.

Use the original count at the start of the requested operation and an absolute target total. A single operation adds up to 1,000 assets. A Live Photo counts as one asset but has two or more files. This example extends a 10-item sample to 25 items. Set the volume and archive paths to the ones you use.

```bash
volume="/Volumes/Archive"
archive="$volume/Photos Pilot - REPLACE_ME"
start=10
target=25
build=$(bash scripts/build.sh)
bash scripts/start.sh --check "$build" "$volume" "$target"
```

## Preview or extend

For a live comparison only, run the following command. Use a target equal to the current count to check an unchanged archive.

```bash
bash scripts/start.sh --preview "$build" "$volume" "$target" "$archive" "$start"
```

For an authorized export, use a fresh build and the volume check above. The extension includes its own preview before any download.

```bash
bash scripts/start.sh --extend "$build" "$volume" "$target" "$archive" "$start"
cat "$build/status.json"
```

The operator grants Photos and removable drive access locally. Full Photos access allows reading the library. The exporter issues no library edits. Monitor the status until ready, complete, stopped or access-unavailable. The app holds an exclusive lock on the working manifest. It verifies each SHA-256 digest and matches every archived asset with the live library. It stops if any file, ID or component is missing or ambiguous.

When the stage is `ready`, check that requests and failed are zero. Check that skipped equals the verified archive count and total is the authorized remainder. The writer waits up to 10 minutes. Release it only within the user's authorization.

```bash
python3 -B scripts/proceed.py "$build" "$start" "$target"
```

If the target is already complete the app exits without a ready stage or any media request. No release is necessary. During export, monitor progress and disk space. To stop after an item use `touch "$build/STOP"`. Allow the process to exit before disconnecting the drive.

## Verify and save history

On completion, run the independent audit and save the dated records. Do this before a live repeat. Use the same build directory as the export. If a prior pilot has no history, supply its original status too. Each --run argument identifies the final count and the completed status for that range, oldest first.

```bash
python3 -B scripts/history.py "$archive" --run "$target" "$build/status.json" --lock
```

For the first migration of an existing pilot, use this form instead.

```bash
python3 -B scripts/history.py "$archive" --run "$start" "$pilot_status" --run "$target" "$build/status.json" --lock
```

History checks the working manifest and every archived file. It verifies the prior snapshots against the working rows. Each dated JSONL contains only newly added rows. Its JSON summary includes counts, timestamps, byte totals and the snapshot digest. Files are read-only. The optional --lock flag sets the macOS user immutable flag. This is local protection against accidental changes. The owner can remove it. For a resumed run, matched and skipped include earlier completed items. The summary reports these items separately. Never invent missing status data.

Optional live repeat after a completed export, on the same signed build:

```bash
bash scripts/start.sh --preview "$build" "$volume" "$target" "$archive" "$target"
```

The launcher preserves the last completion status in export-status.json. Check the new status for complete, skipped equal to the target, zero remaining items and zero requests.

## Matching and recovery

- The program rebuilds an in-memory index from the manifest. It scans visible, dated photos and videos by creation date until it matches all previous IDs and selects the requested number of unseen IDs. An older import is eligible. Order among equal dates is unspecified.
- On this Mac a local asset ID identifies the Photos item. Type, content type and size must also match for each original resource. When PhotoKit omits the size, the program requires a matching nonempty original name and reports the number of such matches. Metadata does not prove that source bytes are unchanged. Two IDs with identical content remain separate assets.
- The writer records the selection under .pending on the encrypted volume. It checks each new resource before installing it at an unused path, then appends and synchronizes the completed asset record. It uses per-file receipts to recognize a verified component if interrupted before the asset record is complete.
- To resume, use a fresh build with the original start and target. Do not increase the target. The app checks the saved selection and already committed records. Missing IDs, changed resources, unexpected files and incomplete manifest lines require investigation. Do not truncate a torn record or discard files automatically.
- The live writer stops on an error after at most two transfer retries. Report the stage and error code. A stopped run has no completed snapshot. Keep all earlier records. Do not assume a stopped run exported zero items.
- The offline planner accepts an optional same-library JSONL snapshot with --inventory. Each line needs id, kind, live and files. Each file needs type, contentType and bytes. A known checksum can be supplied as sha256. Null sizes require review in offline comparisons. An offline replay is not a live sync check.

## Full-library restart

Use this mode for an explicitly authorized full export. The 1,000-item limit applies only to bounded extensions and pilots. Full mode selects all accessible photos and videos, including hidden and undated items where available. A restart keeps the saved selection, even if other photos have since arrived.

First confirm the old exporter exited. On the encrypted archive read only aggregate fields from the existing .pending/selection.json. Set start to its start field and target to its target field. Never use the current row count as the original start. Confirm that the saved volume UUID matches the intended drive. Check the manifest prefix, the unique ID count and the remaining ID count locally. Never output IDs.

```bash
build=$(bash scripts/build.sh)
bash scripts/start.sh --check "$build" "$volume" "$target"
bash scripts/start.sh --full "$build" "$volume" "$target" "$archive" "$start"
```

For a quick restart of a recorded stopped run, create an empty RESUME file in the new build directory before the --full command. Only use this if the last stopped status matches the manifest count. This checks paths, sizes and modification times, reuses prior checksums for unchanged files and rehashes recent or modified files. Omit RESUME for a full reread.

If the last stop was `cancel-timeout`, a quick restart can move the first unfinished item to the end of the queue. This requires another item in the queue, no pending receipt for the first item and no prior deferral of that item. During a full export, a timeout on the first component also postpones the item. The app ignores late data from a canceled request. It stops if two cancellations remain unconfirmed or if it cannot safely postpone a partially saved item. Keep the pending files for recovery.

Check the ready status before using proceed.py as above. Confirm that skipped equals the saved row count, requests is zero and skipped plus total equals the saved target. The exporter checks capacity on the selected external volume only. It verifies new resources on write. It postpones unavailable originals and retries them at the end. If items remain unavailable, preserve the queue and report the incomplete result. Check export-status.json in the archive for progress. Only seal the full run after completion and an independent audit.

## Additional items and incomplete Live Photos

Use a new signed build. An incomplete run with detail `unavailable-originals` also supports RESUME if its checkpoint matches the working manifest.

For an explicitly authorized addition after the previous selection has finished both passes, confirm that every outstanding ID is in deferred.json and that there are no unresolved component receipts. Check the new item count and sizes separately. Before launching the full-library command, write the authorized number of new items (1 to 1000) to `$build/FOLLOWUP`. Launch with the **previous** start and target. This is a new selection, separate from a normal restart. The exporter matches existing items and pending IDs before selecting the earliest unseen additions. Confirm the ready counts, addedItems, addedLive, addedVideos and addedBytes against the inventory. Release with proceed.py using the original start and **new** target. After release the exporter preserves the old selection, pending reasons and status under .pending before installing the expanded queue. On any subsequent restart read the active selection again and omit FOLLOWUP.

For authorized Live Photo recovery, create an empty `$build/RECOVER` before launch. On the second pass the app saves the original still of each Live Photo that lacks a paired video. It also checks for an alternate video and can request the original Live Photo from Photos. Files go into `Live Photo Recovery` on the encrypted volume, with per-file records in its Records directory. Alternate motion files can be modified renditions. These copies do not complete a Live Photo in the main manifest. Keep the missing items in the pending queue. Never replace a verified recovery file or the original library asset.

Check recoveredStills, recoveredMotion and recoveryErrors separately from the complete asset count. Verify each recovery record against its asset ID, recorded type, file size and SHA-256 digest. Verify new manifest rows independently. Report any missing components. Do not seal a run that is still incomplete.
