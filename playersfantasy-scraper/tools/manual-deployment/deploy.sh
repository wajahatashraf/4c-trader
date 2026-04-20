#!/bin/bash
set -e

PROJECT_ID=fourcaster-bet-montreal
COMMIT_SHA=$(git rev-parse HEAD)
ZONE=us-central1-a
VM_NAME=playersfantasy-scraper-server

echo "🚀 Deploying commit $COMMIT_SHA to '$VM_NAME'..."

gcloud compute instances update-container $VM_NAME \
  --project=$PROJECT_ID \
  --zone=$ZONE \
  --container-image=us-central1-docker.pkg.dev/$PROJECT_ID/playersfantasy-scraper-server/$COMMIT_SHA \
  --clear-container-command \
  --clear-container-args

echo "✅ VM '$VM_NAME' updated to image: $COMMIT_SHA"
