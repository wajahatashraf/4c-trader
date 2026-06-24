#!/usr/bin/env bash
# One-time GCP setup + per-deploy build/push/update for the nightly-report job.
# Idempotent — safe to re-run; resource creation is guarded with `|| true`.
#
# Usage:
#   ./deploy.sh setup     # one-time IAM / repo / scheduler creation
#   ./deploy.sh deploy    # build, push, and update the Cloud Run job
#   ./deploy.sh run-now   # trigger the job manually for today
#   ./deploy.sh run-may31 # trigger the job for May 31, 2026 (dry first run)

set -euo pipefail

PROJECT_ID="${PROJECT_ID:-fourcaster-bet-montreal}"
REGION="${REGION:-us-central1}"
REPO="nightly-report"
IMAGE="us-central1-docker.pkg.dev/${PROJECT_ID}/${REPO}/nightly-report:latest"
JOB_NAME="nightly-report"
SA_NAME="nightly-report-sa"
SA_EMAIL="${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"
SCHEDULER_NAME="nightly-report-trigger"
# 23:05 CT every day; cron in CT timezone removes the DST math:
SCHEDULE="5 23 * * *"
TIMEZONE="America/Chicago"

# Bot token is baked into main.py the same way it is in the betting bots'
# config.py — no Secret Manager dependency.
BONE_CHAT_ID="${BONE_CHAT_ID:--4987353242}"
PARADISE_CHAT_ID="${PARADISE_CHAT_ID:--4945911662}"
AMAPOLA_CHAT_ID="${AMAPOLA_CHAT_ID:--4821594350}"
LOVE23_CHAT_ID="${LOVE23_CHAT_ID:--4648079496}"

setup() {
    echo "==> Enabling APIs"
    gcloud services enable \
        run.googleapis.com \
        cloudscheduler.googleapis.com \
        artifactregistry.googleapis.com \
        logging.googleapis.com \
        --project="${PROJECT_ID}"

    echo "==> Creating Artifact Registry repo (idempotent)"
    gcloud artifacts repositories create "${REPO}" \
        --repository-format=docker \
        --location="${REGION}" \
        --project="${PROJECT_ID}" || true

    echo "==> Creating service account (idempotent)"
    gcloud iam service-accounts create "${SA_NAME}" \
        --display-name="Nightly bet report" \
        --project="${PROJECT_ID}" || true

    echo "==> Granting roles"
    gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
        --member="serviceAccount:${SA_EMAIL}" --role="roles/logging.viewer" --condition=None
    gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
        --member="serviceAccount:${SA_EMAIL}" --role="roles/run.invoker" --condition=None
}

deploy() {
    echo "==> Building image with Cloud Build"
    gcloud builds submit . --tag "${IMAGE}" --project="${PROJECT_ID}"

    # Use create-or-update pattern. `jobs describe` returns 0 if it exists.
    if gcloud run jobs describe "${JOB_NAME}" --region="${REGION}" --project="${PROJECT_ID}" >/dev/null 2>&1; then
        VERB="update"
        VERB_HUMAN="Updating"
    else
        VERB="create"
        VERB_HUMAN="Creating"
    fi

    echo "==> ${VERB_HUMAN} Cloud Run job"
    gcloud run jobs "${VERB}" "${JOB_NAME}" \
        --image="${IMAGE}" \
        --region="${REGION}" \
        --project="${PROJECT_ID}" \
        --service-account="${SA_EMAIL}" \
        --set-env-vars="REPORT_PROJECT=${PROJECT_ID},BONE_CHAT_ID=${BONE_CHAT_ID},PARADISE_CHAT_ID=${PARADISE_CHAT_ID},AMAPOLA_CHAT_ID=${AMAPOLA_CHAT_ID},LOVE23_CHAT_ID=${LOVE23_CHAT_ID}" \
        --max-retries=1 \
        --task-timeout=10m \
        --memory=512Mi

    echo "==> Ensuring Cloud Scheduler trigger (${SCHEDULE} ${TIMEZONE})"
    if gcloud scheduler jobs describe "${SCHEDULER_NAME}" --location="${REGION}" --project="${PROJECT_ID}" >/dev/null 2>&1; then
        gcloud scheduler jobs update http "${SCHEDULER_NAME}" \
            --location="${REGION}" \
            --project="${PROJECT_ID}" \
            --schedule="${SCHEDULE}" \
            --time-zone="${TIMEZONE}" \
            --uri="https://${REGION}-run.googleapis.com/apis/run.googleapis.com/v1/namespaces/${PROJECT_ID}/jobs/${JOB_NAME}:run" \
            --http-method=POST \
            --oauth-service-account-email="${SA_EMAIL}"
    else
        gcloud scheduler jobs create http "${SCHEDULER_NAME}" \
            --location="${REGION}" \
            --project="${PROJECT_ID}" \
            --schedule="${SCHEDULE}" \
            --time-zone="${TIMEZONE}" \
            --uri="https://${REGION}-run.googleapis.com/apis/run.googleapis.com/v1/namespaces/${PROJECT_ID}/jobs/${JOB_NAME}:run" \
            --http-method=POST \
            --oauth-service-account-email="${SA_EMAIL}"
    fi
}

run_now() {
    gcloud run jobs execute "${JOB_NAME}" --region="${REGION}" --project="${PROJECT_ID}" --wait
}

run_may31() {
    gcloud run jobs execute "${JOB_NAME}" --region="${REGION}" --project="${PROJECT_ID}" --wait \
        --args="--date=2026-05-31,--server=Bone,--dry-run"
}

case "${1:-}" in
    setup)     setup ;;
    deploy)    deploy ;;
    run-now)   run_now ;;
    run-may31) run_may31 ;;
    *)         echo "usage: $0 {setup|deploy|run-now|run-may31}"; exit 1 ;;
esac
