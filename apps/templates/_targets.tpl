{{/*
Every files/<folder>.json is one environment, and there is no other list of them. plan.py checks
each file in full. This repeats only what decides a name in this chart.
*/}}
{{- define "management.folders" -}}
{{- $folders := list -}}
{{- range $path, $_ := .Files.Glob "files/*.json" -}}
  {{- $folder := base $path | trimSuffix ".json" -}}
  {{- if or (not (regexMatch "^[a-z][a-z0-9]{0,16}$" $folder)) (has $folder (list "images" "scripts" "mgmt" "y" "n" "yes" "no" "on" "off" "true" "false" "null")) -}}
    {{- fail (printf "%s cannot name an environment" $path) -}}
  {{- end -}}
  {{- $folders = append $folders $folder -}}
{{- end -}}
{{- if not $folders }}{{ fail "no environment is declared" }}{{ end -}}
{{- toJson $folders -}}
{{- end -}}

{{/* Only explicit bootstrap requests render hooks or installer read permissions. */}}
{{- define "management.bootstraps" -}}
{{- $active := list -}}
{{- $names := dict -}}
{{- range $slug := include "management.folders" . | mustFromJson -}}
  {{- $env := $.Files.Get (printf "files/%s.json" $slug) | mustFromJson -}}
  {{- if or (not (kindIs "bool" $env.enabled)) (not (kindIs "bool" $env.bootstrap)) -}}
    {{- fail (printf "%s enabled and bootstrap must be booleans" $slug) -}}
  {{- end -}}
  {{- $name := required (printf "%s environment missing" $slug) $env.environment -}}
  {{- if or (hasKey $names $name) (ne $env.cluster (printf "%s-primary" $slug)) -}}
    {{- fail (printf "%s target mismatch" $slug) -}}
  {{- end -}}
  {{- $_ := set $names $name true -}}
  {{- $target := "" -}}
  {{- if hasKey $env "managementTarget" -}}
    {{- if or (not (kindIs "string" $env.managementTarget)) (not (regexMatch "^[a-f0-9]{64}$" $env.managementTarget)) -}}
      {{- fail "invalid management target" -}}
    {{- end -}}
    {{- $target = $env.managementTarget -}}
  {{- end -}}
  {{- if and $env.bootstrap (or (eq $target "") (eq $target (sha256sum $.Values.managementProject))) -}}
    {{- if or (not (regexMatch "^[a-z]([a-z0-9]*(-[a-z0-9]+)*)?$" $.Values.gitOwner)) (gt (len $.Values.gitOwner) 39) -}}
      {{- fail "gitOwner required for active requests" -}}
    {{- end -}}
    {{- if not $env.enabled }}{{ fail "bootstrap requested for disabled environment" }}{{ end -}}
    {{- if or (not (regexMatch "^[0-9a-f]{40}$" (default "" $env.domainRevision))) (not (regexMatch "^[0-9a-f]{64}$" (default "" $env.registryDigest))) -}}
      {{- fail "environment requires approved registry revision and digest" -}}
    {{- end -}}
    {{- $secret := ternary "environment-settings" (printf "environment-settings-%s" $slug) (eq $slug "dev") -}}
    {{- $active = append $active (dict "name" $name "slug" $slug "cluster" $env.cluster "secret" $secret) -}}
  {{- end -}}
{{- end -}}
{{- toJson $active -}}
{{- end -}}
