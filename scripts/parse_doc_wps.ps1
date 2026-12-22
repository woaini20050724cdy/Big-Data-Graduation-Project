param([int]$Limit = 0)
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
$dir = Join-Path $root "data\raw\files"
$files = Get-ChildItem -LiteralPath $dir -Filter *.doc -File
if ($Limit -gt 0) { $files = $files | Select-Object -First $Limit }
Write-Output "files=$($files.Count)"
$w = New-Object -ComObject KWPS.Application
$w.Visible = $false
$w.DisplayAlerts = 0
$ok = 0; $fail = 0; $chars = 0
foreach ($f in $files) {
    $txt = $f.FullName + ".txt"
    $skip = $false
    if (Test-Path -LiteralPath $txt) {
        $c = Get-Content -LiteralPath $txt -Raw -Encoding UTF8 -ErrorAction SilentlyContinue
        if ($c -and $c.Length -ge 50 -and -not $c.StartsWith("[")) { $skip = $true }
    }
    if ($skip) { continue }
    try {
        $d = $w.Documents.Open($f.FullName, $false, $true)
        $t = $d.Content.Text
        $d.Close(0)
        if ($t -and $t.Length -ge 50) {
            if (Test-Path -LiteralPath $txt) { Copy-Item -LiteralPath $txt -Destination ($txt + ".bak") -Force }
            $t = $t -replace "`r", "`n"
            [System.IO.File]::WriteAllText($txt, $t, (New-Object System.Text.UTF8Encoding($false)))
            $ok++; $chars += $t.Length
            Write-Output "OK $($f.Name) $($t.Length)"
        } else {
            $fail++; Write-Output "EMPTY $($f.Name)"
        }
    } catch {
        $fail++; Write-Output "FAIL $($f.Name) $($_.Exception.Message)"
    }
}
try { $w.Quit() } catch {}
Write-Output "done ok=$ok fail=$fail chars=$chars"
