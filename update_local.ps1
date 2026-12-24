# Run the Bursa collector from this PC and push any new data. Bursa's firewall challenges GitHub's cloud runners
# (HTTP 202), but serves a normal connection, so scheduled GitHub runs stay blocked and this fills the gap.
# Same polite collector (0.6 s between requests, honest User-Agent). If Bursa ever challenges this machine too,
# the collector stops and records the block; it never retries around it.
#   Manual:    powershell -ExecutionPolicy Bypass -File update_local.ps1
#   Scheduled: see README ("Local updates")
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
git pull --rebase --autostash origin main
if ($LASTEXITCODE -ne 0) { throw 'git pull failed' }
python -m scraper.collect
$code = $LASTEXITCODE
git add data
git diff --cached --quiet
if ($LASTEXITCODE -eq 0) { Write-Host 'no data changes'; exit $code }
$stamp = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mmZ')
git commit -m "data: update notices (local run $stamp)"
git push origin main
if ($LASTEXITCODE -ne 0) { throw 'git push failed' }
exit $code
