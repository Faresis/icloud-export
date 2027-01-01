#!/bin/bash
# Account IDs and Mail sources flow only through anonymous pipes.
set -euo pipefail
umask 077
cd "$(dirname "$0")"
mode="${1:?choose sample, export or verify}"
shift
case "$mode" in sample|export|verify) ;; *) exit 2 ;; esac
account() {
/usr/bin/osascript <<'APPLESCRIPT'
with timeout of 120 seconds
try
 tell application "Mail"
  set matches to {}
  repeat with acct in accounts
   set isCloud to (account type of acct is iCloud)
   if not isCloud then
    try
     set host to server name of acct as text
     set isCloud to (host is "imap.mail.me.com" or host ends with ".imap.mail.me.com" or host ends with ".imap.mail.icloud.com" or host is "imap.mail.icloud.com")
    end try
   end if
   if isCloud then set end of matches to contents of acct
  end repeat
  set summary to "iCloud accounts " & (count matches)
  if (count matches) is 1 then
   set targetAccount to item 1 of matches
   set summary to id of targetAccount
  end if
  return summary
 end tell
on error errText number errNum
 return "Mail access error " & errNum
end try
end timeout
APPLESCRIPT
}
fetch() {
/usr/bin/osascript -e 'use framework "Foundation"
use scripting additions
with timeout of 180 seconds
 try
  set req to (current application'\''s NSFileHandle'\''s fileHandleWithStandardInput()'\''s readDataToEndOfFile())
  set ids to paragraphs of ((current application'\''s NSString'\''s alloc()'\''s initWithData:req encoding:4) as text)
  set response to (item 1 of ids) & linefeed
  tell application "Mail"
   set acc to first account whose id is (item 1 of ids)
   repeat with r in rest of ids
    if r is not "" then
     set wanted to r as integer
     repeat with b in mailboxes of acc
      if (id of messages of b) contains wanted then
       set msg to first message of b whose id is wanted
       set raw to source of msg
       set coded to (((current application'\''s NSString'\''s stringWithString:raw)'\''s dataUsingEncoding:4)'\''s base64EncodedStringWithOptions:0) as text
       set response to response & r & " " & coded & linefeed
       exit repeat
      end if
     end repeat
    end if
   end repeat
  end tell
  return response
 on error errText number errNum
  return "ERROR " & errNum
 end try
end timeout' 2>/dev/null
}
if [[ "$mode" == verify ]]; then
    account | python3 -Bu mail_export.py verify "$@"
else
    if [[ "$mode" == export ]]; then set -- --full "$@"; fi
    account | python3 -Bu mail_export.py requests "$@" | fetch | python3 -Bu mail_export.py "$mode" "$@"
fi
