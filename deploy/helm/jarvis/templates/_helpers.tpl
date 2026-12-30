{{- define "jarvis.labels" -}}
app.kubernetes.io/part-of: jarvis
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
{{- end -}}

{{- define "jarvis.selector" -}}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "jarvis.image" -}}
{{- printf "%s/%s:%s" .registry .repository .tag -}}
{{- end -}}

{{- define "jarvis.backendHost" -}}
{{- printf "%s-backend" .Release.Name -}}
{{- end -}}

{{- define "jarvis.scheduling" -}}
nodeSelector:
  {{- toYaml .Values.scheduling.nodeSelector | nindent 2 }}
tolerations:
  {{- toYaml .Values.scheduling.tolerations | nindent 2 }}
{{- end -}}
