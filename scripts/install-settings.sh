#!/usr/bin/env bash
# Install private configuration only after confirming the management target.
set -euo pipefail
if [[ $# != 2 ]]; then
  echo "usage: $0 MANAGEMENT_KUBECTL_CONTEXT /private/path/settings.json" >&2
  exit 2
fi
ctx=$1
settings=$2
cd "$(dirname "$0")/.."
test -r "$settings"
kubectl --context "$ctx" get namespace environments >/dev/null
kubectl --context "$ctx" -n argocd get application management-root >/dev/null
python3 apps/files/plan.py check "$settings"
kubectl --context "$ctx" -n environments create secret generic environment-settings \
  --from-file="settings.json=$settings" --dry-run=client -o yaml |
  kubectl --context "$ctx" -n environments apply --server-side --field-manager=platform-settings -f -
