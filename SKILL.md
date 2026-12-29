---
name: icloud-export
description: Export original iCloud Photos and videos from a trusted Mac to an encrypted local drive. Verify an archive, preview matches, add new items, or resume an interrupted export.
---

# iCloud export

Only the Photos module is available. Run local commands from the skill directory.

- **Check files offline**. Run `python3 -B scripts/plan.py "$archive" --expected "$count"` with the expected total. Add `--replay` for a simulation based on saved records. This does not check the live library.
- **Compare with Photos**. Follow [Incremental export](references/additive.md) in preview mode. The app checks the local files and reads PhotoKit metadata. It does not request original data.
- **Extend or resume**. Follow [Incremental export](references/additive.md) with the authorized initial count and target total. Keep the same target after an interruption. Stop if an archive or identity check fails. Never use a fresh pilot to resume.
- **Start a new archive**. Follow [Photos procedure](references/photos.md) for a new sample only. It exports up to 1,000 of the earliest visible dated items to a new directory.

All items share one Originals directory. Preserve the working manifest, recovery records and dated manifests. Run the independent audit and seal the run after a successful export.

Keep media, names, capture dates, IDs, raw diagnostics, manifests and private paths on the user's device. Return only aggregate counts, sizes, error codes and requested output paths. Keep passphrases in the macOS interface. Never add archive data to the skill or Git.

Keep the Photos library, drive format, synchronization and account security settings unchanged. A local export can download originals from iCloud through PhotoKit.
