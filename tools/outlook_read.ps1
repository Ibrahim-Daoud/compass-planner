# Read-only look at the classic Outlook inbox for Compass (V3-DESIGN 4.4). Prints one JSON object on stdout.
#
#   powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File tools\outlook_read.ps1 -Days 3 -Max 200
#   ... -Days 1 -Max 5 -CountOnly      prints only how many messages and their dates (no subjects, no text): the probe
#
# It reads the Inbox and nothing else: no message is changed, moved or sent, and no property of a message is set. A test
# (tests/test_outlookmail.py) fails if this file ever names an action that changes mail.
#
# Exit codes: 0 done, 2 bad arguments, 10 classic Outlook is not installed, 11 no mail profile,
#             12 access refused, 13 the mailbox was still catching up after 60 seconds.
param(
    [int]$Days = 3,
    [int]$Max = 200,
    [switch]$CountOnly
)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
if ($Days -lt 1 -or $Days -gt 14 -or $Max -lt 1 -or $Max -gt 500) { exit 2 }

$wasRunning = [bool](Get-Process -Name OUTLOOK -ErrorAction SilentlyContinue)
try {
    $outlook = New-Object -ComObject Outlook.Application
} catch {
    [Console]::Error.WriteLine('Classic Outlook is not installed or cannot be started.')
    exit 10
}
try {
    $namespace = $outlook.GetNamespace('MAPI')
    $inbox = $namespace.GetDefaultFolder(6)
} catch {
    $text = $_.Exception.Message
    if ($text -match 'denied|refus|permission|security|blocked') { [Console]::Error.WriteLine('Outlook refused access.'); exit 12 }
    [Console]::Error.WriteLine('Classic Outlook has no mail profile yet.')
    exit 11
}

function Get-Newest($folder) {
    $all = $folder.Items
    $all.Sort('[ReceivedTime]', $true)
    $first = $all.GetFirst()
    if ($first -and $first.ReceivedTime) { return $first.ReceivedTime.ToString('s') }
    return ''
}

try {
    if (-not $wasRunning) {
        # Outlook was started for this read and may still be catching up: wait until the newest message stops changing.
        $last = Get-Newest $inbox
        $stable = 0
        for ($i = 0; $i -lt 12 -and $stable -lt 2; $i++) {
            Start-Sleep -Seconds 5
            $now = Get-Newest $inbox
            if ($now -eq $last) { $stable++ } else { $stable = 0; $last = $now }
        }
        if ($stable -lt 2) { [Console]::Error.WriteLine('The mailbox was still catching up.'); exit 13 }
    }

    # The date is compared in the loop below, not in an Items.Restrict filter: Restrict needs the date written in the
    # machine's own locale (US order breaks everywhere else).
    $cutoff = (Get-Date).AddDays(-$Days)
    $items = $inbox.Items
    $items.Sort('[ReceivedTime]', $true)
    $found = $items

    $list = New-Object System.Collections.ArrayList
    $message = $found.GetFirst()
    while ($message -and $list.Count -lt $Max) {
        if ($message.Class -eq 43 -and $message.ReceivedTime -lt $cutoff) { break }   # newest first, so everything after this is older too
        if ($message.Class -eq 43) {
            $address = [string]$message.SenderEmailAddress
            if ($message.SenderEmailType -eq 'EX') {
                try {
                    $user = $message.Sender.GetExchangeUser()
                    if ($user) { $address = [string]$user.PrimarySmtpAddress }
                } catch { }
            }
            if ($CountOnly) {
                [void]$list.Add([ordered]@{ received = $message.ReceivedTime.ToString('s') })
            } else {
                $body = [string]$message.Body
                if ($body.Length -gt 1500) { $body = $body.Substring(0, 1500) }
                [void]$list.Add([ordered]@{
                    entry_id     = [string]$message.EntryID
                    subject      = [string]$message.Subject
                    sender_name  = [string]$message.SenderName
                    sender_email = $address
                    received     = $message.ReceivedTime.ToString('s')
                    body         = $body
                })
            }
        }
        $message = $found.GetNext()
    }
    if ($CountOnly) {
        $dates = @($list | ForEach-Object { $_.received })
        $result = [ordered]@{ count = $list.Count; newest = ($dates | Select-Object -First 1); oldest = ($dates | Select-Object -Last 1) }
    } else {
        $result = [ordered]@{ count = $list.Count; messages = @($list) }
    }
    [Console]::Out.Write(($result | ConvertTo-Json -Compress -Depth 4))
} finally {
    foreach ($com in @($found, $items, $inbox, $namespace, $outlook)) {
        if ($com) { [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($com) }
    }
}
