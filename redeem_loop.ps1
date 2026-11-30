param(
    [string]$cn = '',
    [int]$maxAttempts = 30,
    [double]$interval = 0.5,
    [double]$submitDelay = 0.8,
    [string]$sn = '',
    [string]$model = '',
    [string]$couponMatch = 'Gemini|Google[_\s-]*AI[_\s-]*(Pro|Plus)',
    [int]$maxMissingTarget = 20,
    [double]$maxBackoff = 15.0
)
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

if ([string]::IsNullOrWhiteSpace($cn)) { Write-Error 'cn is required'; exit 1 }

$logPath = Join-Path $PSScriptRoot 'redeem_loop.log'
$stopFile = Join-Path $PSScriptRoot 'redeem.stop'
$pidFile = Join-Path $PSScriptRoot 'redeem.pid'
$configPath = Join-Path $PSScriptRoot 'daemon_config.json'
$sleepMs = [Math]::Max(100, [int]($interval * 1000))
$maxBackoffMs = if ($maxBackoff -gt 0) { [Math]::Max($sleepMs, [int]($maxBackoff * 1000)) } else { $sleepMs }
$infinite = ($maxAttempts -le 0)
$asusLogDir = Join-Path $env:LOCALAPPDATA 'Packages\B9ECED6F.ASUSPCAssistant_qmba6cd70vzyy\LocalState\log'

function Write-Log([string]$msg) {
    $line = '[{0}] {1}' -f (Get-Date -Format 'HH:mm:ss'), $msg
    try {
        if (Test-Path $logPath) {
            if ((Get-Item $logPath).Length -gt 2MB) {
                Remove-Item -Force ($logPath + '.old') -ErrorAction SilentlyContinue
                Move-Item -Force $logPath ($logPath + '.old')
            }
        }
    } catch {}
    Add-Content -Path $logPath -Value $line -Encoding UTF8
    Write-Host $line
}

function Get-MyAsusWindow {
    $p = Get-Process AsusMyASUS -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $p) { return $null }
    return [System.Windows.Automation.AutomationElement]::FromHandle($p.MainWindowHandle)
}

function Find-ById($win, [string]$id) {
    if (-not $win) { return $null }
    $cond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::AutomationIdProperty, $id)
    return $win.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cond)
}

function Find-ByName($win, [string]$name) {
    if (-not $win) { return $null }
    $cond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::NameProperty, $name)
    return $win.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $cond)
}

function Invoke-El($el) {
    $el.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
}

function Find-All-ByControlType($win, $controlType) {
    $result = @()
    if (-not $win) { return $result }
    $cond = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty, $controlType)
    $all = $win.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
    for ($i = 0; $i -lt $all.Count; $i++) {
        $result += $all.Item($i)
    }
    return $result
}

function Find-TargetCouponItem($win, [string]$pattern) {
    $items = Find-All-ByControlType $win ([System.Windows.Automation.ControlType]::ListItem)
    foreach ($it in $items) {
        $n = $it.Current.Name
        if (-not $n) { continue }
        if ($n -match $pattern -and $n -notmatch 'Premium Care|APCHOLIDAYS|WEP') {
            return $it
        }
    }
    return $null
}

function Get-CouponListNames($win) {
    $names = @()
    $items = Find-All-ByControlType $win ([System.Windows.Automation.ControlType]::ListItem)
    foreach ($it in $items) {
        $n = $it.Current.Name
        if ($n) { $names += $n }
    }
    return ,$names
}

function Select-El($el) {
    if (-not $el) { return $false }
    try {
        $sel = $el.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern)
        $sel.Select()
        return $true
    } catch {}
    try { Invoke-El $el; return $true } catch { return $false }
}

function Get-VisibleNames($win) {
    $names = @()
    if (-not $win) { return $names }
    $all = $win.FindAll([System.Windows.Automation.TreeScope]::Descendants,
        [System.Windows.Automation.Condition]::TrueCondition)
    for ($i = 0; $i -lt $all.Count; $i++) {
        $n = $all.Item($i).Current.Name
        if ($n) { $names += $n }
    }
    return $names
}

function Sleep-Stoppable([int]$ms) {
    $left = [Math]::Max(0, $ms)
    while ($left -gt 0) {
        if (Test-Path $stopFile) { return $false }
        $step = [Math]::Min(200, $left)
        Start-Sleep -Milliseconds $step
        $left -= $step
    }
    return -not (Test-Path $stopFile)
}

function Get-RecentApiHint([datetime]$since) {
    try {
        if (-not (Test-Path $asusLogDir)) { return '' }
        $alog = Get-ChildItem -Path $asusLogDir -Filter 'AsusApi_*.log' -File -ErrorAction SilentlyContinue |
            Sort-Object LastWriteTime -Descending | Select-Object -First 1
        if (-not $alog) { return '' }
        $cutoff = $since.AddSeconds(-2)
        $tail = Get-Content -LiteralPath $alog.FullName -Tail 30 -ErrorAction SilentlyContinue
        $hint = ''
        foreach ($line in $tail) {
            if ($line -match '^\[(\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2})(?:\.\d+)?') {
                try {
                    $ts = [datetime]::ParseExact($Matches[1], 'yyyy/MM/dd HH:mm:ss', $null)
                    if ($ts -lt $cutoff) { continue }
                } catch {}
            }
            if ($line -match 'MemberToken.*(429|Rate limit)') {
                $hint = 'MemberToken 429 rate-limit'
            } elseif ($line -match 'MemberToken\s*:.*(未找到 JSON|GetMemberToken failed|Unknown error|Exception|error|failed)') {
                if (-not $hint) { $hint = 'MemberToken non-JSON/rate-limit' }
            } elseif ($line -match 'CommonRedeem.*(429|Rate limit)') {
                if (-not $hint) { $hint = 'CommonRedeem 429 rate-limit' }
            } elseif ($line -match 'CommonRedeem\s*:.*(未找到 JSON|GetMemberToken failed|Exception)') {
                if (-not $hint) { $hint = 'CommonRedeem backend non-JSON' }
            }
        }
        return $hint
    } catch {
        return ''
    }
}

[IO.File]::WriteAllText($pidFile, "$PID")
if (Test-Path $stopFile) { Remove-Item $stopFile -Force -ErrorAction SilentlyContinue }
Write-Log "=== redeem loop start sn=$sn model=$model cn=$cn interval=${interval}s submit=${submitDelay}s max=$maxAttempts ==="

$success = $false
$missingTarget = 0
$consecFail = 0
try {
    for ($attempt = 1; $infinite -or $attempt -le $maxAttempts; $attempt++) {
        if (Test-Path $stopFile) { Write-Log 'stop flag detected'; break }

        if ($sn -or $model -or $cn) {
            try {
                if (Test-Path $configPath) {
                    $cfg = Get-Content $configPath -Raw | ConvertFrom-Json
                    if ($sn -and $cfg.sn -ne $sn) { Write-Log "config SN changed to $($cfg.sn); stop"; break }
                    if ($model -and $cfg.model -ne $model) { Write-Log "config MODEL changed to $($cfg.model); stop"; break }
                    if ($cn -and $cfg.cn -ne $cn) { Write-Log "config CN changed to $($cfg.cn); stop"; break }
                }
            } catch {}
        }

        $win = Get-MyAsusWindow
        if (-not $win) { Write-Log 'MyASUS not running; stop'; break }

        $ok = Find-ById $win 'OKBtn'
        if ($ok) {
            try { Invoke-El $ok; Write-Log 'dismissed previous dialog' } catch {}
            Start-Sleep -Milliseconds 200
            $win = Get-MyAsusWindow
        }

        $target = Find-TargetCouponItem $win $couponMatch
        if (-not $target) {
            Write-Log 'target coupon missing, navigating to User Center -> coupons'
            $uc = Find-ByName $win 'User Center'
            if ($uc) { try { Invoke-El $uc } catch {} }
            Start-Sleep -Milliseconds 600
            $win = Get-MyAsusWindow
            $coupon = Find-ByName $win 'Member exclusive coupons'
            if ($coupon) { try { Invoke-El $coupon } catch {} }
            Start-Sleep -Milliseconds 1800
            $win = Get-MyAsusWindow
            $target = Find-TargetCouponItem $win $couponMatch
        }
        if (-not $target) {
            $visible = Get-CouponListNames $win
            Write-Log ("attempt {0}: target coupon not found (match={1}); visible=[{2}]" -f $attempt, $couponMatch, ($visible -join ' | '))
            $missingTarget++
            if ($maxMissingTarget -gt 0 -and $missingTarget -ge $maxMissingTarget) {
                Write-Log "target coupon missing $missingTarget times; stopping (no Gemini/Google AI coupon)"
                break
            }
            Start-Sleep -Milliseconds $sleepMs
            continue
        }

        $missingTarget = 0
        try {
            if (-not (Select-El $target)) { throw 'selection pattern rejected' }
            Write-Log "attempt ${attempt}: selected coupon $($target.Current.Name)"
        } catch {
            Write-Log "attempt ${attempt}: coupon select failed: $($_.Exception.Message)"
            Start-Sleep -Milliseconds $sleepMs
            continue
        }
        Start-Sleep -Milliseconds 600
        $win = Get-MyAsusWindow
        $redeem = Find-ById $win 'RedeemItemButton'
        if (-not $redeem) {
            Write-Log "attempt ${attempt}: detail redeem button missing; wait"
            Start-Sleep -Milliseconds $sleepMs
            continue
        }
        $redeemName = $redeem.Current.Name
        if ($redeemName -notmatch 'Redeem') {
            Write-Log "attempt ${attempt}: detail button is '$redeemName', not Redeem NOW; wait"
            Start-Sleep -Milliseconds $sleepMs
            continue
        }

        Write-Log "attempt ${attempt}: click $redeemName"
        try { Invoke-El $redeem } catch {
            Write-Log "attempt ${attempt}: redeem click failed: $($_.Exception.Message)"
            Start-Sleep -Milliseconds $sleepMs
            continue
        }

        $edit = $null
        for ($i = 0; $i -lt 50; $i++) {
            $win = Get-MyAsusWindow
            $edit = Find-ById $win 'CnTF'
            if ($edit) { break }
            Start-Sleep -Milliseconds 100
        }
        if (-not $edit) {
            Write-Log "attempt ${attempt}: CN dialog not found"
            Start-Sleep -Milliseconds $sleepMs
            continue
        }

        try {
            $edit.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).SetValue($cn)
            Start-Sleep -Milliseconds ([Math]::Max(100, [int]($submitDelay * 1000)))
            $readback = $edit.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value
            Write-Log "attempt ${attempt}: CN field readback='$readback'"
        } catch {
            Write-Log "attempt ${attempt}: set/read CN failed: $($_.Exception.Message)"
        }
        Start-Sleep -Milliseconds 100
        $win = Get-MyAsusWindow
        $send = Find-ById $win 'SubmitBtn'
        if (-not $send) {
            Write-Log "attempt ${attempt}: Send button not found"
            Start-Sleep -Milliseconds $sleepMs
            continue
        }
        try {
            Write-Log "attempt ${attempt}: send enabled=$($send.Current.IsEnabled)"
            $submitAt = Get-Date
            Invoke-El $send
            Write-Log "attempt ${attempt}: submitted CN=$cn"
        } catch {
            Write-Log "attempt ${attempt}: Send failed: $($_.Exception.Message)"
            if (-not (Sleep-Stoppable $sleepMs)) { Write-Log 'stop flag detected'; break }
            continue
        }

        $result = 'timeout'
        for ($i = 0; $i -lt 60; $i++) {
            if (Test-Path $stopFile) { $result = 'stopped'; break }
            Start-Sleep -Milliseconds 100
            $win = Get-MyAsusWindow
            if (-not $win) { $result = 'process-gone'; break }
            $names = Get-VisibleNames $win
            $successHits = @($names | Where-Object { $_ -match 'successful|Success!|Success |Redeem code|redeem code|Congratulations|Open Google|Redemption complete' })
            if ($successHits.Count -gt 0) {
                $success = $true
                $result = 'SUCCESS: ' + ($successHits -join ' | ')
                break
            }
            $ok = Find-ById $win 'OKBtn'
            if ($ok) {
                $errHits = @($names | Where-Object { $_ -match 'Redemption failed|backend|Error message|Please try again' } | ForEach-Object { ($_ -replace '\s+', ' ').Trim() })
                $result = 'failed: ' + (($errHits | Select-Object -First 3) -join ' | ')
                try { Invoke-El $ok; Write-Log "attempt ${attempt}: dismissed failure dialog" } catch {}
                Start-Sleep -Milliseconds 150
                break
            }
        }
        Write-Log "attempt ${attempt}: $result"
        if ($success) {
            try {
                $actLink = $null
                for ($k = 0; $k -lt 12; $k++) {
                    try {
                        $clip = Get-Clipboard -Raw
                        if ($clip -and ($clip -match 'https?://[^\s]+')) { $actLink = $Matches[0]; break }
                    } catch {}
                    Start-Sleep -Milliseconds 300
                }
                if ($actLink) {
                    Write-Log "ACTIVATION_LINK=$actLink"
                    $safe = ($sn -replace '[^A-Za-z0-9_-]', '_')
                    if (-not $safe) { $safe = 'unknown' }
                    $linkFile = Join-Path $PSScriptRoot "activation_link_${safe}.txt"
                    [IO.File]::WriteAllText($linkFile, $actLink)
                    Write-Log "saved activation link to $linkFile"
                } else {
                    Write-Log 'ACTIVATION_LINK not found in clipboard'
                }
            } catch {
                Write-Log "clipboard read failed: $($_.Exception.Message)"
            }
            Write-Log '=== SUCCESS detected; dumping UI and stopping ==='
            $win = Get-MyAsusWindow
            Get-VisibleNames $win | Where-Object { $_ -match 'Google|Redeem|Code|code|Link|link|Open|Success|success' } | ForEach-Object { Write-Log "  UI: $_" }
            break
        }
        if ($result -eq 'stopped') { break }
        $waitMs = $sleepMs
        if ($result -like 'failed:*' -or $result -eq 'timeout') {
            $consecFail++
            $apiHint = Get-RecentApiHint $submitAt
            if ($apiHint) {
                Write-Log "attempt ${attempt}: api_hint=$apiHint"
            }
            if ($maxBackoff -gt 0 -and $consecFail -ge 2) {
                if ($apiHint -match 'MemberToken|429|rate-limit') {
                    $mult = [Math]::Pow(2, [Math]::Min($consecFail - 1, 4))
                    $waitMs = [Math]::Min($maxBackoffMs, [Math]::Max(3000, [int]($sleepMs * $mult)))
                } else {
                    $waitMs = [Math]::Min($maxBackoffMs, [int]($sleepMs * (1 + 0.5 * ($consecFail - 1))))
                }
                if ($waitMs -gt $sleepMs) {
                    Write-Log ("attempt {0}: backoff {1:N1}s (consec_fail={2})" -f $attempt, ($waitMs / 1000.0), $consecFail)
                }
            }
        } else {
            $consecFail = 0
        }
        if (-not (Sleep-Stoppable $waitMs)) { Write-Log 'stop flag detected'; break }
    }
} finally {
    Remove-Item $pidFile -Force -ErrorAction SilentlyContinue
    Write-Log '=== redeem loop end ==='
}
