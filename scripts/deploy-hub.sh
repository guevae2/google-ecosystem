#!/usr/bin/env bash
set -euo pipefail

# Guided one-command deployment script for ecosystem-hub-mcp (Unified Hub MCP).
# Reads all configuration from environment variables so zero personal IDs live in the repo.

usage() {
  cat <<'EOF'
Usage:
  PROJECT_ID=<gcp-project-id> \
  ALLOWED_EMAIL=<you@example.com> \
  OAUTH_CLIENT_ID=<web-oauth-client-id> \
  [OAUTH_CLIENT_SECRET_FILE=/path/to/secret.txt] \
  [REGION=us-central1] \
  [SERVICE_NAME=ecosystem-hub-mcp] \
  [BUCKET=agy-handoff-${PROJECT_ID}] \
  [SERVICE_ACCOUNT=<runtime-sa-email>] \
  [BASE_URL=https://<service-url>] \
  ./scripts/deploy-hub.sh [--dry-run]

Options:
  --dry-run   Validate arguments and print commands without mutating GCP resources.
  -h, --help  Show this help message.
EOF
}

DRY_RUN=false
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=true ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown argument: $arg" >&2; usage >&2; exit 2 ;;
  esac
done

PROJECT_ID="${PROJECT_ID:-}"
REGION="${REGION:-us-central1}"
SERVICE_NAME="${SERVICE_NAME:-ecosystem-hub-mcp}"
BUCKET="${BUCKET:-}"
ALLOWED_EMAIL="${ALLOWED_EMAIL:-}"
OAUTH_CLIENT_ID="${OAUTH_CLIENT_ID:-}"
OAUTH_CLIENT_SECRET_FILE="${OAUTH_CLIENT_SECRET_FILE:-}"
SERVICE_ACCOUNT="${SERVICE_ACCOUNT:-}"
BASE_URL="${BASE_URL:-}"

if [[ -z "$PROJECT_ID" || -z "$ALLOWED_EMAIL" || -z "$OAUTH_CLIENT_ID" ]]; then
  echo "error: PROJECT_ID, ALLOWED_EMAIL, and OAUTH_CLIENT_ID are required." >&2
  usage >&2
  exit 2
fi

if [[ -z "$BUCKET" ]]; then
  BUCKET="agy-handoff-${PROJECT_ID}"
fi

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
MCP_SOURCE="${REPO_ROOT}/ecosystem-hub-mcp"

if [[ ! -d "$MCP_SOURCE" ]]; then
  echo "error: Missing ecosystem-hub-mcp directory at ${MCP_SOURCE}" >&2
  exit 2
fi

run_cmd() {
  if [[ "$DRY_RUN" == "true" ]]; then
    printf '[dry-run]'
    printf ' %q' "$@"
    printf '\n'
  else
    "$@"
  fi
}

echo "==> Step 1/5: Enabling required Google Cloud APIs on ${PROJECT_ID}"
run_cmd gcloud services enable \
  run.googleapis.com artifactregistry.googleapis.com cloudbuild.googleapis.com \
  storage.googleapis.com secretmanager.googleapis.com iam.googleapis.com \
  --project="${PROJECT_ID}" --quiet

echo "==> Step 2/5: Ensuring private GCS bucket gs://${BUCKET} (${REGION})"
if [[ "$DRY_RUN" == "true" ]]; then
  echo "[dry-run] check gs://${BUCKET}; create with UBLA + PAP if missing"
else
  if ! gcloud storage buckets describe "gs://${BUCKET}" --project="${PROJECT_ID}" >/dev/null 2>&1; then
    gcloud storage buckets create "gs://${BUCKET}" \
      --project="${PROJECT_ID}" \
      --location="${REGION}" \
      --uniform-bucket-level-access \
      --public-access-prevention \
      --quiet
  fi
fi

echo "==> Step 3/5: Ensuring Secret Manager secrets (jwt-signing-key, oauth-client-secret)"
if [[ "$DRY_RUN" == "true" ]]; then
  echo "[dry-run] create jwt-signing-key and oauth-client-secret if missing"
else
  if ! gcloud secrets describe jwt-signing-key --project="${PROJECT_ID}" >/dev/null 2>&1; then
    openssl rand -hex 32 | gcloud secrets create jwt-signing-key --data-file=- --project="${PROJECT_ID}" --quiet
  fi
  if ! gcloud secrets describe oauth-client-secret --project="${PROJECT_ID}" >/dev/null 2>&1; then
    if [[ -z "$OAUTH_CLIENT_SECRET_FILE" || ! -f "$OAUTH_CLIENT_SECRET_FILE" ]]; then
      echo "error: oauth-client-secret does not exist yet; set OAUTH_CLIENT_SECRET_FILE to create it." >&2
      exit 2
    fi
    gcloud secrets create oauth-client-secret --data-file="${OAUTH_CLIENT_SECRET_FILE}" --project="${PROJECT_ID}" --quiet
  fi
fi

echo "==> Step 3b/5: Ensuring dedicated runtime SA and granting least-privilege IAM"
DEFAULT_SA_NAME="ecosystem-hub-mcp"
RUNTIME_SA="$SERVICE_ACCOUNT"
CREATED_DEFAULT_SA=false
if [[ -z "$RUNTIME_SA" ]]; then
  RUNTIME_SA="${DEFAULT_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
  CREATED_DEFAULT_SA=true
fi

if [[ "$DRY_RUN" == "true" ]]; then
  if [[ "$CREATED_DEFAULT_SA" == "true" ]]; then
    echo "[dry-run] ensure dedicated service account ${RUNTIME_SA} exists:"
    run_cmd gcloud iam service-accounts create "${DEFAULT_SA_NAME}" \
      --project="${PROJECT_ID}" \
      --display-name="Ecosystem Hub MCP Runtime" \
      --quiet
  fi
  for secret_name in jwt-signing-key oauth-client-secret; do
    run_cmd gcloud secrets add-iam-policy-binding "${secret_name}" \
      --project="${PROJECT_ID}" \
      --member="serviceAccount:${RUNTIME_SA}" \
      --role="roles/secretmanager.secretAccessor" \
      --quiet
  done
  run_cmd gcloud storage buckets add-iam-policy-binding "gs://${BUCKET}" \
    --member="serviceAccount:${RUNTIME_SA}" \
    --role="roles/storage.objectUser" \
    --quiet
else
  if [[ "$CREATED_DEFAULT_SA" == "true" ]]; then
    if ! gcloud iam service-accounts describe "${RUNTIME_SA}" --project="${PROJECT_ID}" >/dev/null 2>&1; then
      gcloud iam service-accounts create "${DEFAULT_SA_NAME}" \
        --project="${PROJECT_ID}" \
        --display-name="Ecosystem Hub MCP Runtime" \
        --quiet
    fi
  fi
  for secret_name in jwt-signing-key oauth-client-secret; do
    gcloud secrets add-iam-policy-binding "${secret_name}" \
      --project="${PROJECT_ID}" \
      --member="serviceAccount:${RUNTIME_SA}" \
      --role="roles/secretmanager.secretAccessor" \
      --quiet >/dev/null
  done
  gcloud storage buckets add-iam-policy-binding "gs://${BUCKET}" \
    --member="serviceAccount:${RUNTIME_SA}" \
    --role="roles/storage.objectUser" \
    --quiet >/dev/null
fi

echo "==> Step 4/5: Deploying ${SERVICE_NAME} to Cloud Run (${REGION}, min-instances=0)"
DEPLOY_BASE_URL="$BASE_URL"
NEEDS_BASE_URL_UPDATE=false
if [[ -z "$DEPLOY_BASE_URL" ]]; then
  if [[ "$DRY_RUN" == "true" ]]; then
    DEPLOY_BASE_URL="https://bootstrap.invalid"
    NEEDS_BASE_URL_UPDATE=true
  else
    EXISTING_URL="$(gcloud run services describe "${SERVICE_NAME}" --project="${PROJECT_ID}" --region="${REGION}" --format='value(status.url)' 2>/dev/null || true)"
    if [[ -n "$EXISTING_URL" ]]; then
      DEPLOY_BASE_URL="$EXISTING_URL"
    else
      DEPLOY_BASE_URL="https://bootstrap.invalid"
      NEEDS_BASE_URL_UPDATE=true
    fi
  fi
fi

ENV_VARS="AUTH_MODE=google,HANDOFF_GCS_BUCKET=${BUCKET},HANDOFF_GCS_PREFIX=_Handoff,HANDOFF_OAUTH_PREFIX=_oauth,ALLOWED_EMAIL=${ALLOWED_EMAIL},OAUTH_CLIENT_ID=${OAUTH_CLIENT_ID},BASE_URL=${DEPLOY_BASE_URL}"

DEPLOY_ARGS=(
  gcloud run deploy "${SERVICE_NAME}"
  --source="${MCP_SOURCE}"
  --project="${PROJECT_ID}"
  --region="${REGION}"
  --service-account="${RUNTIME_SA}"
  --allow-unauthenticated
  --min-instances=0
  --max-instances=2
  --memory=512Mi
  --cpu=1
  --set-env-vars="${ENV_VARS}"
  --set-secrets="OAUTH_CLIENT_SECRET=oauth-client-secret:latest,JWT_SIGNING_KEY=jwt-signing-key:latest"
  --quiet
)
run_cmd "${DEPLOY_ARGS[@]}"

if [[ "$NEEDS_BASE_URL_UPDATE" == "true" ]]; then
  if [[ "$DRY_RUN" == "true" ]]; then
    SERVICE_URL="<discovered-service-url>"
  else
    SERVICE_URL="$(gcloud run services describe "${SERVICE_NAME}" --project="${PROJECT_ID}" --region="${REGION}" --format='value(status.url)')"
  fi
  run_cmd gcloud run services update "${SERVICE_NAME}" \
    --project="${PROJECT_ID}" \
    --region="${REGION}" \
    --update-env-vars="BASE_URL=${SERVICE_URL}" \
    --quiet
fi

echo "==> Step 5/5: Health check"
if [[ "$DRY_RUN" == "true" ]]; then
  echo "[dry-run] resolve service URL and verify GET /health returns 200"
else
  SERVICE_URL="$(gcloud run services describe "${SERVICE_NAME}" --project="${PROJECT_ID}" --region="${REGION}" --format='value(status.url)')"
  echo "Service URL: ${SERVICE_URL}"
  curl -fsS "${SERVICE_URL}/health"
  echo
  echo "Ensure OAuth Authorized Redirect URI includes: ${SERVICE_URL}/auth/callback"
fi
