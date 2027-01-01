# iCloud Mail

Use a recent, static copy of the Apple Mail store on a trusted Mac. The tested format is V10 with an Envelope Index. Use the same account and Mac on subsequent runs. Only the account with an exact iCloud account ID match is eligible. Confirm the snapshot time and report newer messages separately. The snapshot controls the scope. Do not change Mail settings or mark messages as read.

## Before the sample

- Find the directory containing the account folders and MailData/Envelope Index. A repeated copy may produce another Mail directory inside the first one. Keep the matching SQLite transaction log. Do not combine different snapshots.
- Compare the iCloud count in Mail with the copied index and check for missing local message files. Do not count all accounts together. Confirm the intended external APFS volume, encryption, free space and volume ID. Allow space for the native copy, EML files, previous versions, temporary EML files and 5 GB of free space.
- Use the shell wrapper. It sends the account ID and exceptional source data only through local pipes. It requires permission to query Apple Mail. Mail may contact iCloud when asked for message source. Do not invoke internal requests directly or enable shell tracing. Do not record pipe contents or raw exceptions.

## Commands

Run from the skill root with Python 3.9 or later on macOS. Substitute the actual snapshot, volume and expected message count. The count is the number of local iCloud index rows with the deleted flag cleared. Mail still in Trash can have that flag cleared.

```bash
volume="/Volumes/Archive"
dest="$volume/Backup/mail"
base="$HOME/Downloads/MailSnapshot/V10"
diskutil info "$volume"
volume_id=$(diskutil info -plist "$volume" | plutil -extract VolumeUUID raw -)
options=(--base "$base" --dest "$dest" --volume-id "$volume_id" --expected 100)
caffeinate -im /bin/bash scripts/mail.sh sample "${options[@]}"
caffeinate -im /bin/bash scripts/mail.sh export "${options[@]}"
caffeinate -im /bin/bash scripts/mail.sh verify "${options[@]}"
```

Run sample first. Check the result before export. It tests representative messages and each indexed attachment without a matching file. It does not create an archive. Export repeats the sample and verifies the saved files. The verify command repeats verification without fetching message source. It still uses Mail to select the account. Keep the source snapshot available.

## Reconstruction and verification

- Leave complete messages intact after removing the EMLX length line and Apple metadata trailer. Detect empty MIME parts by part number and restore their payloads from local attachment files. Check every reconstructed leaf against the original or its separate file. Keep the MIME headers and compare decoded content after encoding.
- Never substitute a file on the basis of a filename or size alone. For an unresolved reference, compare its message ID and SHA-256 against the raw source from Mail. A complete alternate message from Mail must match the message ID, date and indexed attachment contents. The pilot and export stop on unconfirmed data. The live comparison is limited to 20 exceptional messages per run.
- Native contains the account directory, including unindexed files. Exclude other accounts and the global Envelope Index. This directory can contain private remnants. The archive is not an importable copy of the complete Apple Mail application database.
- EML preserves the mailbox tree. Local numeric message IDs keep file names independent of message subjects. Each EML has the received date as its creation and modification date, with the sent date as a fallback. Headers retain the sender's date.
- Metadata contains the scoped message list, mailbox names, server and local identifiers, flags, sent and received dates, SHA-256 values and evidence for exceptional attachments. Check nativeOnly in attachment-evidence.json for files that had no match in the server message. Keep these files on the encrypted drive.
- The hidden .icloud-export directory holds the ledger, dated manifests, previous versions and mail-verification.json. Incremental runs compare current bytes and dates. Matching files are skipped. Changed files are versioned. Files no longer in the snapshot are retained. The current messages.jsonl determines the active set. Use a new destination after a full account reset or change of account.
- Verify counts, pending items, unexpected files, dated manifests, SHA-256 values, and the number of messages recovered directly from Mail. Report scope differences and files preserved only in Native. Checksum verification covers this archive and the supplied snapshot. It cannot establish that the server supplied its entire historical mailbox.

Use one writer per archive. Keep passphrases in macOS. Never include mail, addresses, subjects, identifiers, manifests, snapshot paths or filenames in Git or a chat response. For tests run `python3 -B -m unittest discover -s tests` with synthetic messages.
