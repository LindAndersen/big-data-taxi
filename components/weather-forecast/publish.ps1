param([switch]$Schedule)

$ErrorActionPreference = 'Stop'
$script = Join-Path $PSScriptRoot 'forecast.py'
$manifest = kubectl -n bd-gr-02 create configmap central-park-forecast-script "--from-file=forecast.py=$script" --dry-run=client -o yaml
if ($LASTEXITCODE) { exit $LASTEXITCODE }
$manifest | kubectl -n bd-gr-02 apply -f -
if ($LASTEXITCODE) { exit $LASTEXITCODE }
$cronJobFile = Join-Path $PSScriptRoot 'cronjob.yaml'
if ($Schedule) {
    kubectl -n bd-gr-02 apply -f $cronJobFile
    exit $LASTEXITCODE
}
$cronJobJson = kubectl -n bd-gr-02 create --dry-run=client -f $cronJobFile -o json
if ($LASTEXITCODE) { exit $LASTEXITCODE }
$cronJob = $cronJobJson | ConvertFrom-Json
$jobManifest = @{
    apiVersion = 'batch/v1'
    kind = 'Job'
    metadata = @{generateName = 'weather-forecast-'}
    spec = $cronJob.spec.jobTemplate.spec
}
$job = $jobManifest | ConvertTo-Json -Depth 30 | kubectl -n bd-gr-02 create -f - -o name
if ($LASTEXITCODE) { exit $LASTEXITCODE }
Write-Host $job
kubectl -n bd-gr-02 wait --for=condition=complete $job --timeout=5m
if ($LASTEXITCODE) { exit $LASTEXITCODE }
kubectl -n bd-gr-02 logs $job -c publish
exit $LASTEXITCODE
