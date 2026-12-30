#!/usr/bin/env bash
# Full local gate: install, typecheck and build both services, then lint the Helm chart when helm is present.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

echo "==> install"
npm run install:all

echo "==> typecheck (backend and frontend)"
npm run typecheck

echo "==> build (backend and frontend)"
npm run build

if command -v helm >/dev/null 2>&1; then
  echo "==> helm lint"
  helm lint deploy/helm/jarvis -f deploy/helm/jarvis/values-stg.yaml
  helm lint deploy/helm/jarvis -f deploy/helm/jarvis/values-prod.yaml
else
  echo "==> helm not installed; skipping chart lint"
fi

echo "==> check passed"
