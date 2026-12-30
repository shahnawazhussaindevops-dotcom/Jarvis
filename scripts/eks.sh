#!/usr/bin/env bash
# Build, push and deploy Jarvis to Amazon EKS lk-tech-infra-02-eks (ap-south-1).
#
#   scripts/eks.sh stg  <image-tag>
#   scripts/eks.sh prod <image-tag>   (asks for confirmation; production changes need an approved CCB)
set -euo pipefail

ENV_NAME="${1:?usage: scripts/eks.sh <stg|prod> <image-tag>}"
TAG="${2:?image tag is required, for example the git short SHA}"

REGION="ap-south-1"
ACCOUNT="964059510816"
CLUSTER="lk-tech-infra-02-eks"
REGISTRY="${ACCOUNT}.dkr.ecr.${REGION}.amazonaws.com"

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

case "$ENV_NAME" in
  stg)
    NAMESPACE="devx-stg"
    VALUES="deploy/helm/jarvis/values-stg.yaml"
    ;;
  prod)
    NAMESPACE="devx-prod"
    VALUES="deploy/helm/jarvis/values-prod.yaml"
    read -r -p "Deploying to PRODUCTION. Type 'prod' to continue: " answer
    [[ "$answer" == "prod" ]] || { echo "Cancelled."; exit 1; }
    ;;
  *)
    echo "Unknown environment: $ENV_NAME (use stg or prod)" >&2
    exit 1
    ;;
esac

echo "==> kube context"
aws eks update-kubeconfig --region "$REGION" --name "$CLUSTER"

echo "==> ECR login"
aws ecr get-login-password --region "$REGION" | docker login --username AWS --password-stdin "$REGISTRY"

echo "==> build and push (linux/amd64)"
for svc in frontend backend; do
  docker buildx build --platform linux/amd64 -t "${REGISTRY}/jarvis-${svc}:${TAG}" --push "./${svc}"
done

echo "==> helm upgrade ($NAMESPACE)"
helm upgrade --install jarvis deploy/helm/jarvis \
  --namespace "$NAMESPACE" --create-namespace \
  -f "$VALUES" \
  --set "global.imageTag=${TAG}" \
  --atomic --wait --timeout 5m

kubectl -n "$NAMESPACE" rollout status deploy/jarvis-backend --timeout=3m
kubectl -n "$NAMESPACE" rollout status deploy/jarvis-frontend --timeout=3m

echo "==> deployed ${TAG} to ${NAMESPACE}"
