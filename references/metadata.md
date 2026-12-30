# Dates and metadata

## Automatic exports

Use the normal build and export commands. The exporter sets both Finder creation and modification times to the Photos creation time, to the second, on every new component. This includes both files of a Live Photo and a still saved during recovery. It skips the date change if Photos has no creation date. The exporter preserves the original media bytes, including embedded EXIF, GPS and video metadata. It leaves existing complete items alone.

Each successful export creates a dated directory under Metadata on the encrypted archive. A full export that ends with deferred items also catalogs the available originals and recovery files. Preview mode does not create a catalog. Keep earlier versions. Before reporting completion, check the catalog totals, integrity and any missing dates. An interrupted directory starting with .building is not a completed snapshot.

- **assets.jsonl** contains one JSON object per Photos item. The files array links relative archive paths, original filenames, resource types, sizes and SHA-256 digests. The created field uses the original manifest date when available. Recovery records use the Photos creation date. The photosCreated and photosModified fields preserve the live library values at export. Times use UTC. An empty date is unknown.
- **albumIDs** links each item to the named albums in albums.json. The catalog includes accessible albums with archived members. It omits smart albums, folder structure and album ordering.
- **caption**, **keywords**, **favorite**, **hidden**, **edited** and **live** reflect the Photos metadata at export. An absent caption or an empty keyword list means Photos returned no value. The edited flag does not contain the edited image or adjustment history.
- **recoveryOnly** identifies items represented only by recovery files. They remain pending in the working archive.
- **summary.json** records counts and SHA-256 digests for assets.jsonl, albums.json and the working manifest at export time. Compare the manifest hash before adding further items. Also compare each catalog ID, path and digest with the corresponding manifest row or recovery receipt. Check album membership totals and count each item once.

Keep all these records private and on the encrypted volume. Output only aggregate diagnostics. Do not put IDs, filenames, captions, keywords or other user data in the project, logs or chat.

## Refresh metadata without requesting media

Set count to the number of distinct items in the working manifest and recovery records combined. Use the verified volume and archive paths from the local export. Run the commands from the skill directory.

```bash
build=$(bash scripts/build.sh)
bash scripts/start.sh --check "$build" "$volume" "$count"
bash scripts/start.sh --metadata "$build" "$volume" "$count" "$archive" 1
cat "$build/status.json"
```

Wait for metadata-complete. Confirm metadataItems equals count and requests is zero. Verify the new catalog. This mode does not alter original files, the selection or the export status on the drive.

## Repair old Finder dates

Only use this procedure for an authorized date repair. Confirm the original archive checksums and ensure that the export process has exited. Use the current verified snapshot directory as catalog. Do not apply a snapshot with missing dates or unexplained differences. The modification date will be the capture date. The Photos modification time is preserved separately in the catalog.

```bash
volume_id=$(cat "$build/volume-id")
xcrun swiftc -O scripts/Timestamps.swift scripts/RestoreDates.swift -o "$build/dates"
caffeinate -im "$build/dates" --plan "$catalog" "$volume_id"
caffeinate -im "$build/dates" --apply "$catalog" "$volume_id"
caffeinate -im "$build/dates" --verify "$catalog" "$volume_id"
```

Check the result of each command before continuing. The plan records original timestamps and file identities in timestamps-before.jsonl and saves a separate digest. Preserve both files. The tool checks the volume, file identity, size, expected timestamps and saved checksums of the catalog and manifest. It opens the media read-only and sets two filesystem attributes. It stops on a conflict. After resolving an interruption, repeat the apply and verify commands using the same plan. An authorized rollback uses --rollback in place of --apply. Verify the media checksums against the original manifest and recovery records after a repair. The next quick restart can recheck many files because the filesystem change times have advanced.
