# nightly-report

Cloud Run job that pulls the day's structured `bet_*` events from Cloud Logging
and posts a per-bot Telegram report listing **missed** bets and **slow** bets
(default >5s).

## How it works

1. Each betting bot emits JSON-line events via `report_log.py` to stdout (which
   becomes `jsonPayload` in Cloud Logging because the COS host sends container
   stdout/stderr to `cos_containers`).
2. This job queries Cloud Logging for the day's window
   (09:00–23:05 CT by default), filtered to `jsonPayload.report_log="v1"` so it
   only sees lifecycle events.
3. Events are reduced per `req_id` into a `BetRequest` and rendered as a
   Telegram message per server.

The Telegram bot token is baked into `main.py` (same hard-coded default the
betting bots use in their `config.py`). Override with `TELEGRAM_BOT_TOKEN` env
var if you ever need to test with a different bot.

## Local dry-run

```bash
gcloud auth application-default login    # ADC for logging client

# Dry-run for May 31 2026, both bots, prints to stdout:
python main.py --date 2026-05-31 --dry-run

# Just bone:
python main.py --server Bone --date 2026-05-31 --dry-run
```

## Container

```bash
docker build -t nightly-report .
docker run --rm \
    -e GOOGLE_APPLICATION_CREDENTIALS=/key.json \
    -v $HOME/.config/gcloud/application_default_credentials.json:/key.json:ro \
    nightly-report --dry-run --date 2026-05-31
```

## Adding a new bot

1. Drop `report_log.py` into the new bot (set `BOT_NAME`).
2. Wire `bet_requested` / `bet_placed` / `bet_missed` / `slow_step` emit calls
   into its main + bet placer (mirror `bone-betting/main.py`).
3. Append a row to `SERVERS` in `main.py`:

   ```python
   {"name": "Foo", "instance_id": "<GCE numeric id>", "chat_id": "<telegram chat id>"},
   ```

4. Redeploy this job. No scheduler change needed.
