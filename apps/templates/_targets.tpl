{{/* Only explicit bootstrap requests render hooks or installer read permissions. */}}
{{- define "management.bootstraps" -}}
{{- $prod := .Files.Get "files/prod.json" | mustFromJson -}}
{{- if or (ne $prod.bootstrap false) (ne $prod.planOnly true) -}}
  {{- fail "production supports planning only" -}}
{{- end -}}
{{- $active := list -}}
{{- range $slug, $name := dict "dev" "development" "staging" "staging" -}}
  {{- $env := $.Files.Get (printf "files/%s.json" $slug) | mustFromJson -}}
  {{- if or (not (kindIs "bool" $env.enabled)) (not (kindIs "bool" $env.bootstrap)) -}}
    {{- fail (printf "%s enabled and bootstrap must be booleans" $slug) -}}
  {{- end -}}
  {{- if or (ne $env.environment $name) (ne $env.cluster (printf "%s-primary" $slug)) -}}
    {{- fail (printf "%s target mismatch" $slug) -}}
  {{- end -}}
  {{- $target := "" -}}
  {{- if hasKey $env "managementTarget" -}}
    {{- if or (not (kindIs "string" $env.managementTarget)) (not (regexMatch "^[a-f0-9]{64}$" $env.managementTarget)) -}}
      {{- fail "invalid management target" -}}
    {{- end -}}
    {{- $target = $env.managementTarget -}}
  {{- end -}}
  {{- if and $env.bootstrap (or (eq $target "") (eq $target (sha256sum $.Values.managementProject))) -}}
    {{- if or (not (regexMatch "^[a-z]([a-z0-9]*(-[a-z0-9]+)*)?$" $.Values.gitOwner)) (gt (len $.Values.gitOwner) 39) (eq $.Values.gitOwner "platform-factory") -}}
      {{- fail "adopter gitOwner required for active requests" -}}
    {{- end -}}
    {{- if not $env.enabled }}{{ fail "bootstrap requested for disabled environment" }}{{ end -}}
    {{- if or (not (regexMatch "^[0-9a-f]{40}$" (default "" $env.domainRevision))) (not (regexMatch "^[0-9a-f]{64}$" (default "" $env.registryDigest))) -}}
      {{- fail "environment requires approved registry revision and digest" -}}
    {{- end -}}
    {{- $secret := ternary "environment-settings" "environment-settings-staging" (eq $slug "dev") -}}
    {{- $active = append $active (dict "name" $name "slug" $slug "cluster" $env.cluster "secret" $secret) -}}
  {{- end -}}
{{- end -}}
{{- toJson $active -}}
{{- end -}}
