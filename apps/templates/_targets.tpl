{{/* Only explicit bootstrap requests render hooks or installer read permissions. */}}
{{- define "management.bootstraps" -}}
{{- $domain := .Files.Get "files/orders.yaml" | fromYaml -}}
{{- $active := list -}}
{{- range $slug, $name := dict "dev" "development" "staging" "staging" -}}
  {{- $env := $.Files.Get (printf "files/%s.json" $slug) | mustFromJson -}}
  {{- if or (not (kindIs "bool" $env.enabled)) (not (kindIs "bool" $env.bootstrap)) -}}
    {{- fail (printf "%s enabled and bootstrap must be booleans" $slug) -}}
  {{- end -}}
  {{- if or (ne $env.environment $name) (ne $env.cluster (printf "%s-primary" $slug)) -}}
    {{- fail (printf "%s target mismatch" $slug) -}}
  {{- end -}}
  {{- if $env.bootstrap -}}
    {{- if not $env.enabled }}{{ fail "bootstrap requested for disabled environment" }}{{ end -}}
    {{- if not (has $name $domain.environments) }}{{ fail "Orders not approved for environment" }}{{ end -}}
    {{- $secret := ternary "environment-settings" "environment-settings-staging" (eq $slug "dev") -}}
    {{- $active = append $active (dict "name" $name "slug" $slug "cluster" $env.cluster "secret" $secret) -}}
  {{- end -}}
{{- end -}}
{{- toJson $active -}}
{{- end -}}
