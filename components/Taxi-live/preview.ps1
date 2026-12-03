param(
    [string]$Month = '2026-02',
    [string]$Start = '15T08:00',
    [string]$End = '15T08:01',
    [switch]$Publish
)

$ErrorActionPreference = 'Stop'
$template = kubectl -n bd-gr-02 create job taxi-preview --image=emilslotsvang/taxi-replay:0.1.0 --dry-run=client -o json
if ($LASTEXITCODE) { exit $LASTEXITCODE }
$job = $template | ConvertFrom-Json
$job.metadata.PSObject.Properties.Remove('name')
$jobPrefix = if ($Publish) { 'taxi-publish-' } else { 'taxi-preview-' }
$job.metadata | Add-Member generateName $jobPrefix
$job.spec | Add-Member backoffLimit 0
$job.spec.template.spec | Add-Member serviceAccountName taxi-replay
$replayArgs = @('--month', $Month, '--start', $Start, '--end', $End, '--speed', '10')
if (-not $Publish) { $replayArgs += '--preview' }
$job.spec.template.spec.containers[0] | Add-Member args $replayArgs

$resource = $job | ConvertTo-Json -Depth 15 | kubectl -n bd-gr-02 create -f - -o name
if ($LASTEXITCODE) { exit $LASTEXITCODE }
Write-Host $resource
kubectl -n bd-gr-02 logs -f $resource --pod-running-timeout=2m
exit $LASTEXITCODE
