param([switch]$Schedule)

$ErrorActionPreference = 'Stop'
$script = Join-Path $PSScriptRoot 'forecast.py'
$manifest = kubectl -n bd-gr-02 create configmap central-park-forecast-script "--from-file=forecast.py=$script" --dry-run=client -o yaml
if ($LASTEXITCODE) { exit $LASTEXITCODE }
$manifest | kubectl -n bd-gr-02 apply -f -
if ($LASTEXITCODE) { exit $LASTEXITCODE }
$jobFile = Join-Path $PSScriptRoot 'job.yaml'
if ($Schedule) {
    $jobJson = kubectl -n bd-gr-02 create --dry-run=client -f $jobFile -o json
    if ($LASTEXITCODE) { exit $LASTEXITCODE }
    $template = $jobJson | ConvertFrom-Json
    $cronJob = @{
        apiVersion = 'batch/v1'
        kind = 'CronJob'
        metadata = @{name = 'central-park-forecast'}
        spec = @{
            schedule = '0 18 * * *'
            timeZone = 'America/New_York'
            concurrencyPolicy = 'Forbid'
            startingDeadlineSeconds = 14400
            jobTemplate = @{spec = $template.spec}
        }
    }
    $cronJob | ConvertTo-Json -Depth 30 | kubectl -n bd-gr-02 apply -f -
    exit $LASTEXITCODE
}
$job = kubectl -n bd-gr-02 create -f $jobFile -o name
if ($LASTEXITCODE) { exit $LASTEXITCODE }
Write-Host $job
kubectl -n bd-gr-02 wait --for=condition=complete $job --timeout=5m
if ($LASTEXITCODE) { exit $LASTEXITCODE }
kubectl -n bd-gr-02 logs $job -c publish
exit $LASTEXITCODE
