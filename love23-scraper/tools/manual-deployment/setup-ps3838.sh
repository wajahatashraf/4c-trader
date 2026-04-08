#!/bin/bash
set -e

# === One-time VM for second Love23 scraper (test001 → 4casters ps3838-l23) ===
PROJECT_ID=fourcaster-bet-montreal
ZONE=us-central1-a
REGION=us-central1
VM_NAME=love23-scraper-ps3838
REPO_NAME=love23-scraper

echo "🔧 One-time setup for $VM_NAME"
echo "Project: $PROJECT_ID | Zone: $ZONE"
echo ""

# Make sure you've run this once:
# gcloud auth configure-docker us-central1-docker.pkg.dev

echo "📦 Ensuring Artifact Registry repository '$REPO_NAME' exists..."
gcloud artifacts repositories create $REPO_NAME \
  --project=$PROJECT_ID \
  --repository-format=docker \
  --location=$REGION \
  --description="love23 scraper images" \
  || true

echo "✅ Artifact Registry repo ready"
echo ""

echo "🖥️ Creating VM '$VM_NAME'..."
gcloud compute instances create-with-container $VM_NAME \
  --project=$PROJECT_ID \
  --zone=$ZONE \
  --machine-type=e2-medium \
  --container-image=python:3.11-slim \
  --container-command="sleep" \
  --container-arg="infinity" \
  --container-env=BET_MODE=PROD \
  --container-env=LOVE23_USERNAME=test001 \
  --container-env=LOVE23_PASSWORD=77889900 \
  --container-env=FOURCASTERS_USERNAME=ps3838-l23 \
  --container-env=FOURCASTERS_PASSWORD='c#|%19£2,Q4m' \
  --container-env=SCRAPER_STATE_DIR=love23_states_ps3838 \
  --container-env=SCRAPER_FAILED_QUEUE=failed_queue_ps3838.json \
  --tags=love23-scraper-ps3838 \
  --boot-disk-size=30GB \
  --boot-disk-type=pd-balanced \
  --scopes=default

echo "✅ VM '$VM_NAME' created"
echo ""
echo "⚠️  VM is running a placeholder container. Run these to deploy your app:"
echo "   ./tools/manual-deployment/template.sh"
echo "   ./tools/manual-deployment/deploy-ps3838.sh"
echo ""
echo "🌐 VM External IP:"
gcloud compute instances describe $VM_NAME \
  --project=$PROJECT_ID \
  --zone=$ZONE \
  --format='get(networkInterfaces[0].accessConfigs[0].natIP)'
echo ""
echo "✅ Setup complete!"
