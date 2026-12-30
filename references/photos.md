# Local Photos procedure

## Scope

The app uses PhotoKit to read one original resource at a time. Start with a small sample to check access, file integrity and available disk space.

The exporter selects by Photos creation date, oldest first. It excludes hidden and undated items. It includes individual burst frames. Shared content visible in the library can appear. The order of equal dates is unspecified. This is a sample of the local Photos view. It cannot prove that cloud sync has finished.

Keep the original images, videos, alternate photos, audio and Live Photo motion files. The sample omits edited renditions and adjustment history. The exporter automatically saves [dates and metadata](metadata.md), including album membership. A different Photos ID can refer to identical bytes.

## Preflight

Use macOS 27 or later, its Swift command line tools and Python 3.9 or later. Check `diskutil list external physical`, `diskutil info "$volume"` and free space on the destination. Confirm the intended external drive is mounted, encrypted, unlocked and writable. The operator selects the destination. If encryption or identity is uncertain, stop before writing.

For a read-only check, use the entry point in SKILL.md. For a new sample only, set the volume and requested count. Run commands from the skill directory.

```bash
volume="/Volumes/Archive"
count=10
build=$(bash scripts/build.sh)
bash scripts/start.sh --check "$build" "$volume" "$count"
```

The build uses a private temporary directory. The check validates the signed app and destination. It saves the volume ID in the private build directory. The launcher checks the ID again. Neither command reads the library. Use one build for one pilot.

## New sample

Only start this step for an authorized new sample.

```bash
bash scripts/start.sh --export-new-pilot "$build" "$volume" "$count"
archive="$volume/Photos Pilot - ${build##*.}"
cat "$build/status.json"
```

The app can request full Photos access and access to the external drive. The user grants access locally. The PhotoKit read/write authorization class permits reading originals. The code makes no library changes. Rebuilding the app can cause a new prompt. Do not interpret launch success as export success.

Check the aggregate status until it shows a final result. Monitor free space and stop on low space, wrong drive or repeated failures. To request a stop after the active item, run `touch "$build/STOP"`. Do not eject the disk until the app exits. Each request has a 15-minute timeout and at most two retries. Five consecutive failed items stop the pilot. The exporter checks only the destination volume. It requires 5 GB of headroom plus the known size of the next resource. Photos manages local downloads.

## Verification

After the app exits, run the independent check.

```bash
python3 -B scripts/plan.py "$archive" --expected "$count" --replay
```

Each resource is written to a temporary file. The app compares the SHA-256 digest of the incoming bytes with a second read before it moves the file into place. The app records each result in manifest.jsonl on the encrypted drive. The audit rereads each file, checks component types, sequence, IDs and dates, and counts untracked files under Originals.

After a successful pilot, save the run records on the encrypted drive.

```bash
python3 -B scripts/history.py "$archive" --run "$count" "$build/status.json" --lock
```

For plan.py, exit 0 means the archive audit passed. Exit 1 indicates missing, damaged, incomplete or unexpected data. Exit 2 indicates a read or format problem. Report comparison counts separately. A successful audit does not establish that a separate snapshot has no differences. Preserve partial files and records for review after an interruption. Never restart the fresh pilot automatically.

If the sample contains no Live Photos, report paired export as untested on live media. The SHA-256 check verifies the bytes received from Photos. It does not verify the source against an independent iCloud checksum.
