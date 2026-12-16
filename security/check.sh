#!/usr/bin/env bash
# Run from sibling local checkouts. No cluster, cloud or paging credentials.
set -euo pipefail
cd "$(dirname "$0")"
python3 -B -m unittest discover -s tests -v
python3 -B exercise.py
tmp=$(mktemp -d "$PWD/.checks-XXXXXXXX")
trap 'rm -rf "$tmp"' EXIT
(cd ../../platform-domains && python3 -B -m registry.trial) > "$tmp/bindings.json"
python3 -B alerts.py "$tmp/bindings.json" development --extensions examples/extensions.json > "$tmp/rules.yml"
socket=${DOCKER_HOST:-$(docker context inspect --format '{{.Endpoints.docker.Host}}')}
[[ "$socket" == unix:///* && -S "${socket#unix://}" ]]
docker run --rm --network none --read-only --tmpfs /tmp:rw,nosuid,nodev,mode=1777,size=64m --cap-drop ALL --security-opt no-new-privileges \
  -v "$tmp/rules.yml:/rules.yml:ro" --entrypoint /bin/promtool \
  prom/prometheus@sha256:63805ebb8d2b3920190daf1cb14a60871b16fd38bed42b857a3182bc621f4996 \
  check rules /rules.yml
python3 -B ingest.py "$tmp/rules.yml"
docker run --rm --network none --read-only --tmpfs /tmp:rw,nosuid,nodev,mode=1777,size=64m --cap-drop ALL --security-opt no-new-privileges \
  -v "$tmp/rules.yml:/rules.yml:ro" -v "$PWD/examples/alert-tests.yml:/suite.yml:ro" \
  --entrypoint /bin/promtool \
  prom/prometheus@sha256:63805ebb8d2b3920190daf1cb14a60871b16fd38bed42b857a3182bc621f4996 \
  test rules /suite.yml
