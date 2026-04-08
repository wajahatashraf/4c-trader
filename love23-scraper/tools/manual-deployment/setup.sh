#!/bin/bash
set -e

# === CUSTOMIZE THESE ===
PROJECT_ID=fourcaster-bet-montreal
ZONE=us-central1-a
REGION=us-central1
VM_NAME=love23-scraper
REPO_NAME=love23-scraper

echo "🔧 One-time setup for $VM_NAME"
echo "Project: $PROJECT_ID | Zone: $ZONE"
echo ""

# Make sure you've run this once:
# gcloud auth configure-docker us-central1-docker.pkg.dev

echo "📦 Creating Artifact Registry repository '$REPO_NAME'..."
gcloud artifacts repositories create $REPO_NAME \
  --project=$PROJECT_ID \
  --repository-format=docker \
  --location=$REGION \
  --description="love23 scraper images" \
  || true  # Ignore if repo already exists

echo "✅ Artifact Registry repo ready"
echo ""

echo "🖥️ Creating VM '$VM_NAME'..."
# Use base image for initial create (Option B) - run template.sh + deploy.sh after to switch to app image
gcloud compute instances create-with-container $VM_NAME \
  --project=$PROJECT_ID \
  --zone=$ZONE \
  --machine-type=e2-medium \
  --container-image=python:3.11-slim \
  --container-command="sleep" \
  --container-arg="infinity" \
  --container-env=BET_MODE=PROD \
  --container-env=LOVE23_USERNAME=db5999 \
  --container-env=LOVE23_PASSWORD=paigow \
  --tags=love23-scraper \
  --boot-disk-size=30GB \
  --boot-disk-type=pd-balanced \
  --scopes=default

echo "✅ VM '$VM_NAME' created"
echo ""
echo "⚠️  VM is running a placeholder container. Run these to deploy your app:"
echo "   ./tools/manual-deployment/template.sh"
echo "   ./tools/manual-deployment/deploy.sh"
echo ""
echo "🌐 VM External IP:"
gcloud compute instances describe $VM_NAME \
  --project=$PROJECT_ID \
  --zone=$ZONE \
  --format='get(networkInterfaces[0].accessConfigs[0].natIP)'
echo ""
echo "✅ Setup complete!"
