#!/bin/bash
set -e

PROJECT_ID=fourcaster-bet-montreal
COMMIT_SHA=$(git rev-parse HEAD)

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
BUILD_DIR="$SCRIPT_DIR/../.."

# Make sure you've run this once:
# gcloud auth configure-docker us-central1-docker.pkg.dev

echo "🚧 Building Docker image..."
# --platform is required: the VM is x86_64 and a Mac builds arm64 by default,
# which produces an image the VM cannot run ("exec format error").
docker build \
  --platform linux/amd64 \
  -t us-central1-docker.pkg.dev/$PROJECT_ID/sports411-betting-server/$COMMIT_SHA \
  $BUILD_DIR
echo "✅ Build complete"

echo "📤 Pushing Docker image..."
docker push us-central1-docker.pkg.dev/$PROJECT_ID/sports411-betting-server/$COMMIT_SHA
echo "✅ Push complete"

echo ""
echo "Image: us-central1-docker.pkg.dev/$PROJECT_ID/sports411-betting-server/$COMMIT_SHA"
echo "Run deploy.sh to update the VM to this image."