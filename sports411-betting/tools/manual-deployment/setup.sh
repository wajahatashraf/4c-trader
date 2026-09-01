#!/bin/bash
set -e

PROJECT_ID=fourcaster-bet-montreal
ZONE=us-central1-a
REGION=us-central1
VM_NAME=sports411-betting-server
REPO_NAME=sports411-betting-server
COMMIT_SHA=$(git rev-parse HEAD)

echo "🔧 One-time setup for sports411-betting-server"
echo "Project: $PROJECT_ID | Zone: $ZONE"
echo ""

# Make sure you've run this once:
# gcloud auth configure-docker us-central1-docker.pkg.dev

echo "📦 Creating Artifact Registry repository '$REPO_NAME'..."
gcloud artifacts repositories create $REPO_NAME \
  --project=$PROJECT_ID \
  --repository-format=docker \
  --location=$REGION \
  --description="Sports411 Betting Server images"
echo "✅ Artifact Registry repo created"

echo ""
# The password contains a literal double quote, which left this script
# unparseable by bash (and is why the VM was never created) — the values are
# single-quoted now. PROD_USERNAME/PROD_PASSWORD are passed for symmetry with
# the other bots, but config.py does not read them: it hardcodes the account.
#
# The catalogue's league ids live on a HOST path, not in the container. Each id
# costs a page load to discover (208 of them), and a container is replaced on
# every deploy — the first run of this lost the whole catalogue that way.
#
# NOTE: BET_MODE is cosmetic. config.py uses the same URLs, account and
# credentials for DEV and PROD — only the startup banner differs, so "DEV"
# places real money bets too. The gate that actually stops bets is upstream:
# seeder-ex only POSTs here when SPORTS411_LAYOFF_DRY_RUN=false.
echo "🖥️ Creating VM '$VM_NAME'..."
gcloud compute instances create-with-container $VM_NAME \
  --project=$PROJECT_ID \
  --zone=$ZONE \
  --machine-type=e2-medium \
  --container-image=us-central1-docker.pkg.dev/$PROJECT_ID/$REPO_NAME/$COMMIT_SHA \
  --container-env=BET_MODE=PROD \
  --container-env=SPORTS411_CATALOG_FILE=/data/league_ids.json \
  --container-mount-host-path=mount-path=/data,host-path=/var/lib/sports411,mode=rw \
  --container-env='PROD_USERNAME=95863' \
  --container-env='PROD_PASSWORD=#f#cPH3JQStigY' \
  --container-env='TELEGRAM_BOT_TOKEN=8558614844:AAE40HrWbswm3FzxBoQ6kQPaFrv9HmGq07M' \
  --tags=sports411-betting-server \
  --boot-disk-size=30GB \
  --boot-disk-type=pd-balanced \
  --scopes=default
echo "✅ VM '$VM_NAME' created"

echo ""
# Port 5013 is an UNAUTHENTICATED bet-placing endpoint. Every other betting
# server is locked to the office /32 and reached by the seeder over the VPC
# (default-allow-internal, 10.128.0.0/9) — this used to say 0.0.0.0/0, which
# would have published it to the internet.
echo "🔓 Creating firewall rule for port 5013..."
gcloud compute firewall-rules create allow-sports411-betting-server-5013 \
  --project=$PROJECT_ID \
  --direction=INGRESS \
  --priority=1000 \
  --network=default \
  --action=ALLOW \
  --rules=tcp:5013 \
  --target-tags=sports411-betting-server \
  --source-ranges=104.153.229.90/32
echo "✅ Firewall rule created"

echo ""
echo "🌐 VM External IP:"
gcloud compute instances describe $VM_NAME \
  --project=$PROJECT_ID \
  --zone=$ZONE \
  --format='get(networkInterfaces[0].accessConfigs[0].natIP)'

echo ""
echo "✅ Setup complete! Run template.sh to build and push your first image."