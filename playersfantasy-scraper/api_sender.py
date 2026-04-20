# api_sender.py
import json
import requests
from typing import List, Optional
from datetime import datetime
import time
from concurrent.futures import ThreadPoolExecutor, as_completed


class APIQueue:
    """Manages API queue with smart retry logic."""

    def __init__(
            self,
            api_url: str,
            username: str,
            password: str,
            max_retries: int = 3,
            batch_size: int = 10,
            timeout: int = 3  # Reduced timeout for faster failures
    ):
        self.api_url = api_url
        self.username = username
        self.password = password
        self.max_retries = max_retries
        self.batch_size = batch_size
        self.timeout = timeout
        self.failed_queue: List[dict] = []

    def send_single(self, game_data: dict, retry_count: int = 0) -> bool:
        """
        Send a single game update to the API.
        Returns True if successful, False otherwise.
        """
        payload = {
            "username": self.username,
            "password": self.password,
            "data": game_data
        }

        try:
            response = requests.post(
                self.api_url,
                json=payload,
                headers={"Content-Type": "application/json"},
                timeout=self.timeout
            )

            if response.status_code == 200:
                return True
            else:
                print(f"⚠️  API returned {response.status_code} for {game_data.get('Match id')}")
                return False

        except requests.exceptions.Timeout:
            print(f"⏱️  Timeout sending {game_data.get('Match id')}")
            return False
        except Exception as e:
            print(f"❌ Error sending {game_data.get('Match id')}: {str(e)[:50]}")
            return False

    def send_batch(self, games: List[dict], max_workers: int = 10) -> dict:
        """
        Send multiple games in parallel using ThreadPoolExecutor.

        Args:
            games: List of game data dictionaries
            max_workers: Number of parallel workers (default: 10)

        Returns:
            {
                "sent": int,
                "failed": int,
                "total": int
            }
        """
        if not games:
            return {"sent": 0, "failed": 0, "total": 0}

        sent = 0
        failed = 0

        # Use ThreadPoolExecutor for parallel API calls
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            # Submit all tasks
            future_to_game = {
                executor.submit(self.send_single, game): game
                for game in games
            }

            # Process completed tasks as they finish
            for future in as_completed(future_to_game):
                game = future_to_game[future]
                try:
                    success = future.result()
                    if success:
                        sent += 1
                        sport = game.get("Sport", "UNK")
                        v_team = game.get("VTeamName", "")
                        h_team = game.get("HTeamName", "")
                        print(f"✅ {sport} | {v_team} vs {h_team}")
                    else:
                        failed += 1
                        self.failed_queue.append(game)
                except Exception as e:
                    print(f"❌ Error processing {game.get('Match id')}: {str(e)[:50]}")
                    failed += 1
                    self.failed_queue.append(game)

        return {
            "sent": sent,
            "failed": failed,
            "total": len(games)
        }

    def retry_failed(self) -> dict:
        """
        Retry sending failed items from the queue.
        Returns stats about retry results.
        """
        if not self.failed_queue:
            return {"sent": 0, "failed": 0, "total": 0}

        print(f"🔄 Retrying {len(self.failed_queue)} failed items...")

        # Try to send failed items
        retry_queue = self.failed_queue.copy()
        self.failed_queue = []

        sent = 0
        still_failed = 0

        for game in retry_queue:
            if self.send_single(game):
                sent += 1
                print(f"✅ Retry success: {game.get('Match id')}")
            else:
                still_failed += 1
                self.failed_queue.append(game)

        return {
            "sent": sent,
            "failed": still_failed,
            "total": len(retry_queue)
        }

    def get_queue_size(self) -> int:
        """Return number of items waiting to be sent."""
        return len(self.failed_queue)

    def clear_queue(self):
        """Clear the failed queue."""
        self.failed_queue = []

    def save_queue_to_file(self, filepath: str = "failed_queue.json"):
        """Persist failed queue to disk."""
        if not self.failed_queue:
            return

        data = {
            "timestamp": datetime.now().isoformat(),
            "count": len(self.failed_queue),
            "items": self.failed_queue
        }

        with open(filepath, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

        print(f"💾 Saved {len(self.failed_queue)} failed items to {filepath}")

    def load_queue_from_file(self, filepath: str = "failed_queue.json"):
        """Load failed queue from disk."""
        try:
            with open(filepath, 'r', encoding='utf-8') as f:
                data = json.load(f)
                self.failed_queue = data.get("items", [])
                print(f"📂 Loaded {len(self.failed_queue)} items from {filepath}")
        except FileNotFoundError:
            pass
        except Exception as e:
            print(f"⚠️  Error loading queue: {e}")