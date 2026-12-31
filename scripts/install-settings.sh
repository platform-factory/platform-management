#!/usr/bin/env bash
# Install private configuration only after confirming the management target.
set -euo pipefail
if [[ $# != 2 && $# != 3 ]]; then
  echo "usage: $0 MANAGEMENT_KUBECTL_CONTEXT /private/path/settings.json [ENVIRONMENT, or development]" >&2
  exit 2
fi
ctx=$1
settings=$2
cd "$(dirname "$0")/.."
# The file that declares this environment, such as dev.json for development.
target=$(python3 -B -c '
import sys
sys.path.insert(0, "apps/files")
import plan
print(plan.TARGETS.get(sys.argv[1], ""))' "${3-development}")
[[ -n $target ]] || { echo "Unsupported environment" >&2; exit 2; }
# The first environment came before the others, so its secret has no ending.
secret=environment-settings
[[ $target == dev ]] || secret+=-$target
[[ "$settings" == /* && -f "$settings" && -r "$settings" ]]
python3 apps/files/plan.py check "$settings" --environment "apps/files/$target.json"
kubectl --context "$ctx" get namespace environments >/dev/null
kubectl --context "$ctx" -n argocd get application management-root >/dev/null
kubectl --context "$ctx" -n environments create secret generic "$secret" \
  --from-file="settings.json=$settings" --dry-run=client -o yaml |
  kubectl --context "$ctx" -n environments apply --server-side --field-manager=platform-settings -f -
