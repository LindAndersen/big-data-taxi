#!/usr/bin/env bash
set -euo pipefail

usage() {
    cat <<'HELP'
Usage: IMAGE_REPOSITORY_PREFIX=<registry>/<account-or-project> ./deploy/redeploy.sh

Builds and publishes the local application code, then upgrades taxi-platform and
applies streaming, weather, and taxi replay in Kubernetes namespace bd-gr-02.

KUBE_CONTEXT defaults to bd-gr-02-context.
HELM_TIMEOUT defaults to 10m.
HELP
}

if [[ "${1:-}" == "--help" ]]; then
    usage
    exit 0
fi
if [[ $# != 0 || -z "${IMAGE_REPOSITORY_PREFIX:-}" ]]; then
    usage >&2
    exit 2
fi
for tool in docker helm kubectl python3 shasum; do
    command -v "$tool" >/dev/null || { echo "Required command: $tool" >&2; exit 1; }
done

cd "$(dirname "${BASH_SOURCE[0]}")/.."
prefix=${IMAGE_REPOSITORY_PREFIX%/}
context=${KUBE_CONTEXT:-bd-gr-02-context}
namespace=bd-gr-02
timeout=${HELM_TIMEOUT:-10m}
kube=(kubectl --context "$context" --namespace "$namespace")
work_dir=$(mktemp -d)
trap 'rm -rf "$work_dir"' EXIT
build_tag="redeploy-$(date -u +%Y%m%d%H%M%S)-${work_dir##*.}"

# Fail on a missing context or unreachable cluster before publishing images.
"${kube[@]}" get deployment taxi-platform-frontend --ignore-not-found -o name >/dev/null

build_image() {
    local component=$1
    local build_context=$2
    shift 2
    local repository="$prefix/taxi-$component"
    local metadata="$work_dir/$component.json"

    echo "Building $repository:$build_tag" >&2
    docker buildx build --platform linux/amd64 --provenance=false --push \
        --tag "$repository:$build_tag" --metadata-file "$metadata" \
        "$@" "$build_context" >&2 || return
    python3 - "$repository" "$metadata" <<'PY'
import json
import sys

repository, metadata = sys.argv[1:]
with open(metadata) as file:
    digest = json.load(file)["containerimage.digest"]
print(f"{repository}@{digest}")
PY
}

frontend_image=$(build_image frontend components/frontend)
spark_sql_image=$(build_image spark-sql components/spark-sql)
ml_image=$(build_image ml components/spark-ml)
replay_base=$(build_image replay components/Taxi-live)
replay_image=$(build_image continuous components/Taxi-live \
    --file components/Taxi-live/continuous.Dockerfile \
    --build-arg "TAXI_REPLAY_IMAGE=$replay_base")

echo "Upgrading Helm release taxi-platform on $context/$namespace"
helm upgrade --install taxi-platform deploy/helm/taxi-platform \
    --kube-context "$context" --namespace "$namespace" \
    --reset-then-reuse-values --wait --timeout "$timeout" \
    --set-string "frontend.image.repository=${frontend_image%@*}" \
    --set-string "frontend.image.digest=${frontend_image#*@}" \
    --set-string "sparkSql.image=$spark_sql_image" \
    --set-string "ml.image=$ml_image"

apply_script() {
    "${kube[@]}" create configmap "$1" --from-file="$2" --dry-run=client -o yaml |
        "${kube[@]}" apply -f -
}

# Only restart streaming when the mounted code or its environment changes.
pipeline_config=$("${kube[@]}" get configmap taxi-platform-pipeline-config -o jsonpath='{.data}')
stream_script=components/live-streaming/stream_to_postgres.py
stream_checksum=$({ cat "$stream_script"; printf '\n%s' "$pipeline_config"; } | shasum -a 256)
stream_checksum=${stream_checksum%% *}

apply_script live-streaming-script "$stream_script"
kubectl patch --local --type merge -f components/live-streaming/live-streaming-deployment.yaml \
    -p "{\"spec\":{\"template\":{\"metadata\":{\"annotations\":{\"taxi-platform/input-checksum\":\"$stream_checksum\"}}}}}" \
    -o yaml | "${kube[@]}" apply -f -
"${kube[@]}" rollout status deployment/live-streaming --timeout="$timeout"

apply_script central-park-forecast-script components/weather-forecast/forecast.py
"${kube[@]}" apply -f components/weather-forecast/cronjob.yaml

# The pod template of a Job is immutable. Replace the Job only when its input
# changes and wait for its pod to stop before starting a new checkpoint writer.
replay_manifest=components/Taxi-live/pod/continuous.yaml
kubectl set image --local -f "$replay_manifest" "producer=$replay_image" \
    -o yaml > "$work_dir/replay.yaml"
replay_checksum=$({ cat "$work_dir/replay.yaml"; printf '\n%s' "$pipeline_config"; } | shasum -a 256)
replay_checksum=${replay_checksum%% *}
current_replay=$("${kube[@]}" get job taxi-continuous --ignore-not-found \
    -o 'jsonpath={.metadata.name}{" "}{.metadata.annotations.taxi-platform/input-checksum}{range .status.conditions[?(@.type=="Failed")]}{.status}{end}')

"${kube[@]}" apply -f components/Taxi-live/pod/continuous-state.yaml
if [[ "$current_replay" == "taxi-continuous $replay_checksum" ]]; then
    echo "Taxi replay inputs are unchanged"
else
    if [[ -n "$current_replay" ]]; then
        "${kube[@]}" delete job taxi-continuous --cascade=foreground --wait=true --timeout="$timeout"
    fi
    kubectl annotate --local -f "$work_dir/replay.yaml" \
        "taxi-platform/input-checksum=$replay_checksum" -o yaml |
        "${kube[@]}" apply -f -
fi

echo "Deployed to $context/$namespace"
