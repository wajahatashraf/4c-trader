# queue_store.py
import json
import os
import requests

QUEUE_FILE = "fourcasters_queue.json"
FOURCASTERS_URL = "https://api.4casters.io/lines/json/saveLine"


def load_queue():
    if not os.path.exists(QUEUE_FILE):
        return []
    with open(QUEUE_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def save_queue(queue):
    with open(QUEUE_FILE, "w", encoding="utf-8") as f:
        json.dump(queue, f, indent=2)


def enqueue(payload):
    queue = load_queue()
    queue.append(payload)
    save_queue(queue)
    print(f"📦 Queued: {payload['data']['VTeamName']} vs {payload['data']['HTeamName']}")


def try_send(payload):
    try:
        r = requests.post(
            FOURCASTERS_URL,
            json=payload,
            headers={"Content-Type": "application/json"},
            timeout=10
        )
        return r.status_code == 200
    except:
        return False


def flush_queue():
    queue = load_queue()
    if not queue:
        return

    print(f"🔁 Flushing {len(queue)} queued items...")
    remaining = []

    for payload in queue:
        if not try_send(payload):
            remaining.append(payload)
        else:
            print("✅ Sent queued item")

    save_queue(remaining)