#!/bin/bash
set -e

PROJECT_ID=fourcaster-bet-montreal
COMMIT_SHA=$(git rev-parse HEAD)
ZONE=us-central1-a
VM_NAME=sports411-betting-server

echo "🚀 Deploying commit $COMMIT_SHA to '$VM_NAME'..."

# update-container REPLACES the container declaration, so the mount and env
# have to be restated every time or the catalogue reverts to container-local
# /tmp and is wiped on the next deploy.
gcloud compute instances update-container $VM_NAME \
  --project=$PROJECT_ID \
  --zone=$ZONE \
  --container-image=us-central1-docker.pkg.dev/$PROJECT_ID/sports411-betting-server/$COMMIT_SHA \
  --container-env=BET_MODE=PROD,SPORTS411_CATALOG_FILE=/data/league_ids.json \
  --container-mount-host-path=mount-path=/data,host-path=/var/lib/sports411,mode=rw

echo "✅ VM '$VM_NAME' updated to image: $COMMIT_SHA"