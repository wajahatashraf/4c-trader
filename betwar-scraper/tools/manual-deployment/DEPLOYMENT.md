# GCP Deployment Guide: Betwar Scraper

Deploys the betwar-scraper Docker container to a Google Cloud VM using Artifact Registry and Container-Optimized OS.

## Architecture

```
Local machine                    GCP
┌─────────────────┐             ┌──────────────────────────────────────┐
│ build-and-push  │─── push ───►│ Artifact Registry (Docker images)     │
│ (Docker build)  │             │ us-central1-docker.pkg.dev/.../...   │
└─────────────────┘             └──────────────────────────────────────┘
        │                                        │
        │              update-container          │
        │                                        ▼
┌─────────────────┐             ┌──────────────────────────────────────┐
│ deploy.sh       │────────────►│ Compute Engine VM (betwar-scraper)    │
│ (gcloud update) │             │ Runs container from Artifact Registry │
└─────────────────┘             └──────────────────────────────────────┘
```

## Prerequisites

- `gcloud` CLI installed and authenticated (`gcloud auth login`)
- Docker installed
- One-time Docker config for Artifact Registry:
  ```bash
  gcloud auth configure-docker us-central1-docker.pkg.dev
  ```

## Scripts

| Script | Purpose |
|--------|---------|
| `setup.sh` | One-time: create Artifact Registry repo, VM, placeholder container |
| `build-and-push.sh` | Build Docker image, push to Artifact Registry (tagged by commit SHA) |
| `deploy.sh` | Update VM to run the image for the current commit |

## Typical Workflow

### First time only

1. Edit `setup.sh` and set `PROD_USERNAME` and `PROD_PASSWORD` (Betwar credentials).
2. Run:
   ```bash
   ./tools/manual-deployment/setup.sh
   ```
3. Then deploy your app:
   ```bash
   ./tools/manual-deployment/build-and-push.sh
   ./tools/manual-deployment/deploy.sh
   ```

### On each deploy

```bash
./tools/manual-deployment/build-and-push.sh   # Build + push image
./tools/manual-deployment/deploy.sh           # Update VM to new image
```

## Variables to Customize

| Variable | Purpose |
|----------|---------|
| `PROJECT_ID` | GCP project ID |
| `REPO_NAME` | Artifact Registry repository name |
| `VM_NAME` | Compute Engine VM name |
| `ZONE` | GCP zone (e.g. `us-central1-a`) |
| `REGION` | GCP region (e.g. `us-central1`) |
| `PROD_USERNAME` / `PROD_PASSWORD` | Betwar login (in `setup.sh`) |

## Notes

- **4casters credentials**: Currently hardcoded in `main.py` (`FOURCASTERS_USERNAME`, `FOURCASTERS_PASSWORD`). Consider moving to env vars for production.
- **No exposed port**: This app is a headless scraper (no web server), so no firewall rules are needed.
- **Setup order**: `setup.sh` creates the VM with a placeholder container (`sleep infinity`). Run `build-and-push.sh` and `deploy.sh` afterward to switch to the app image.
