#!/usr/bin/env bash
# Install private configuration only after confirming the management target.
set -euo pipefail
if [[ $# != 2 && $# != 3 ]]; then
  echo "usage: $0 MANAGEMENT_KUBECTL_CONTEXT /private/path/settings.json [development|staging|production]" >&2
  exit 2
fi
ctx=$1
settings=$2
case "${3-development}" in
  development) target=dev; secret=environment-settings ;;
  staging) target=staging; secret=environment-settings-staging ;;
  production) target=prod; secret=environment-settings-prod ;;
  *) echo "Unsupported environment" >&2; exit 2 ;;
esac
cd "$(dirname "$0")/.."
[[ "$settings" == /* && -f "$settings" && -r "$settings" ]]
python3 apps/files/plan.py check "$settings" --environment "apps/files/$target.json"
kubectl --context "$ctx" get namespace environments >/dev/null
kubectl --context "$ctx" -n argocd get application management-root >/dev/null
kubectl --context "$ctx" -n environments create secret generic "$secret" \
  --from-file="settings.json=$settings" --dry-run=client -o yaml |
  kubectl --context "$ctx" -n environments apply --server-side --field-manager=platform-settings -f -
