#!/bin/bash
set -e

# === CUSTOMIZE THESE ===
PROJECT_ID=fourcaster-bet-montreal
REPO_NAME=love23-scraper
ZONE=us-central1-a
VM_NAME=love23-scraper

COMMIT_SHA=$(git rev-parse HEAD)

echo "🚀 Deploying commit $COMMIT_SHA to '$VM_NAME'..."
gcloud compute instances update-container $VM_NAME \
  --project=$PROJECT_ID \
  --zone=$ZONE \
  --container-image=us-central1-docker.pkg.dev/$PROJECT_ID/$REPO_NAME/$COMMIT_SHA \
  --clear-container-command \
  --clear-container-args

echo "✅ VM '$VM_NAME' updated to image: $COMMIT_SHA"
