#!/bin/bash
set -e

PROJECT_ID=fourcaster-bet-montreal
ZONE=us-central1-a
REGION=us-central1
VM_NAME=Playersfantasy-betting-server
REPO_NAME=Playersfantasy-betting-server
COMMIT_SHA=$(git rev-parse HEAD)

echo "🔧 One-time setup for Playersfantasy-betting-server"
echo "Project: $PROJECT_ID | Zone: $ZONE"
echo ""

# Make sure you've run this once:
# gcloud auth configure-docker us-central1-docker.pkg.dev

echo "📦 Creating Artifact Registry repository '$REPO_NAME'..."
gcloud artifacts repositories create $REPO_NAME \
  --project=$PROJECT_ID \
  --repository-format=docker \
  --location=$REGION \
  --description="paradise Betting Server images"
echo "✅ Artifact Registry repo created"

echo ""
echo "🖥️ Creating VM '$VM_NAME'..."
gcloud compute instances create-with-container $VM_NAME \
  --project=$PROJECT_ID \
  --zone=$ZONE \
  --machine-type=e2-medium \
  --container-image=us-central1-docker.pkg.dev/$PROJECT_ID/$REPO_NAME/$COMMIT_SHA \
  --container-env=BET_MODE=PROD \
  --container-env=PROD_USERNAME=pw880 \
  --container-env=PROD_PASSWORD={rYm128t \
  --container-env=TELEGRAM_BOT_TOKEN=8558614844:AAE40HrWbswm3FzxBoQ6kQPaFrv9HmGq07M \
  --container-env=TELEGRAM_CHAT_ID=-4945911662 \
  --tags=Playersfantasy-betting-server \
  --boot-disk-size=30GB \
  --boot-disk-type=pd-balanced \
  --scopes=default
echo "✅ VM '$VM_NAME' created"

echo ""
echo "🔓 Creating firewall rule for port 5013..."
gcloud compute firewall-rules create allow-Playersfantasy-betting-server-5013 \
  --project=$PROJECT_ID \
  --direction=INGRESS \
  --priority=1000 \
  --network=default \
  --action=ALLOW \
  --rules=tcp:5013 \
  --target-tags=Playersfantasy-betting-server \
  --source-ranges=0.0.0.0/0
echo "✅ Firewall rule created"

echo ""
echo "🌐 VM External IP:"
gcloud compute instances describe $VM_NAME \
  --project=$PROJECT_ID \
  --zone=$ZONE \
  --format='get(networkInterfaces[0].accessConfigs[0].natIP)'

echo ""
echo "✅ Setup complete! Run template.sh to build and push your first image."
