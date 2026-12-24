<#
.SYNOPSIS
  Hear the avatar API: plays Unity's role and speaks each sentence with the Windows voice as it streams in.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\voice_test.ps1
  powershell -ExecutionPolicy Bypass -File .\voice_test.ps1 -BaseUrl http://localhost:8040 -NoPassword
  powershell -ExecutionPolicy Bypass -File .\voice_test.ps1 -Questions "What has Accenture announced recently?","Yes, please."

  Type a question and press Enter. Follow-ups ("Yes, please.") stay in the same visitor session.
  Press Enter on an empty line to end the session.
#>
param(
    [string]$BaseUrl = "https://myknowledge-chat-ehq1.onrender.com",
    [switch]$NoPassword,   # for a local server without APP_PASSWORD
    [switch]$Mute,         # print only, no speech
    [string[]]$Questions   # ask these in order instead of typing them
)

$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Speech
$voice = New-Object System.Speech.Synthesis.SpeechSynthesizer
function Say([string]$text) { if (-not $Mute) { [void]$voice.SpeakAsync($text) } }

$auth = $null
if (-not $NoPassword) {
    $cred = Get-Credential -UserName avatar -Message "MyKnowledge app password (APP_PASSWORD on Render)"
    if ($null -eq $cred) { Write-Host "No password entered."; exit 1 }
    $pair = "avatar:" + $cred.GetNetworkCredential().Password
    $auth = "Basic " + [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($pair))
}

function Send([string]$method, [string]$path, [string]$body) {
    $req = [System.Net.HttpWebRequest]::Create("$BaseUrl$path")
    $req.Method = $method
    $req.Timeout = 600000            # specialist turns take 2-3 minutes
    $req.ReadWriteTimeout = 600000
    $req.AllowReadStreamBuffering = $false
    if ($auth) { $req.Headers["Authorization"] = $auth }
    if ($null -ne $body) {
        $bytes = [Text.Encoding]::UTF8.GetBytes($body)
        $req.ContentType = "application/json"
        $req.ContentLength = $bytes.Length
        $s = $req.GetRequestStream(); $s.Write($bytes, 0, $bytes.Length); $s.Close()
    } elseif ($method -eq "POST") { $req.ContentLength = 0 }
    try { return $req.GetResponse() }
    catch [System.Net.WebException] {
        $r = $_.Exception.Response
        if ($r) {
            $msg = (New-Object IO.StreamReader($r.GetResponseStream())).ReadToEnd()
            throw "HTTP $([int]$r.StatusCode): $msg"
        }
        throw
    }
}

Write-Host "Starting a visitor session at $BaseUrl (a sleeping free instance can take ~50 s)..."
$resp = Send "POST" "/api/avatar/sessions" $null
$sessionId = ((New-Object IO.StreamReader($resp.GetResponseStream())).ReadToEnd() | ConvertFrom-Json).sessionId
$resp.Close()
Write-Host "Session started. Try: What are the key trends in obesity market access?"
Write-Host "Or: What has Accenture announced recently?  then  Yes, please."

$queue = [System.Collections.Queue]::new()
foreach ($q in $Questions) { $queue.Enqueue($q) }
while ($true) {
    if ($Questions) {
        if ($queue.Count -eq 0) { break }
        $question = $queue.Dequeue(); Write-Host "`nYou: $question"
    } else {
        $question = Read-Host "`nYou"
    }
    if ([string]::IsNullOrWhiteSpace($question)) { break }
    $body = @{ text = $question } | ConvertTo-Json -Compress
    $t0 = Get-Date
    $first = $null
    $resp = Send "POST" "/api/avatar/sessions/$sessionId/ask" $body
    $reader = New-Object IO.StreamReader($resp.GetResponseStream(), [Text.Encoding]::UTF8)
    $event = ""
    while ($null -ne ($line = $reader.ReadLine())) {
        $t = "{0,6:N1}s" -f ((Get-Date) - $t0).TotalSeconds
        if ($line.StartsWith("event:")) { $event = $line.Substring(6).Trim(); continue }
        if ($line.StartsWith(":")) { Write-Host "[$t] (keep-alive)" -ForegroundColor DarkGray; continue }
        if (-not $line.StartsWith("data:")) { continue }
        $data = $line.Substring(5) | ConvertFrom-Json
        switch ($event) {
            "status" {
                Write-Host "[$t] holding line" -ForegroundColor DarkCyan
                Say "Let me check Z S's knowledge on that."
            }
            "specialist" {
                Write-Host "[$t] specialist: $($data.agent)" -ForegroundColor Yellow
                Say "This one needs a deeper look from one of Z S's specialist agents. It will take a couple of minutes."
            }
            "sentence" {
                if ($null -eq $first) { $first = $t }
                Write-Host "[$t] $($data.text)"
                Say $data.text
            }
            "done" {
                Write-Host "[$t] done: first sentence at $first, specialist=$($data.specialist), server time $($data.seconds)s" -ForegroundColor Green
            }
            "error" {
                Write-Host "[$t] error: $($data.message)" -ForegroundColor Red
                Say "Sorry, something went wrong. Please ask again."
            }
        }
    }
    $reader.Close(); $resp.Close()
}

try { [void](Send "DELETE" "/api/avatar/sessions/$sessionId" $null) } catch {}
while ($voice.State -eq "Speaking") { Start-Sleep -Milliseconds 200 }
Write-Host "Session ended."
