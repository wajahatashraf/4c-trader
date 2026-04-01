# state_manager.py
import json
import os
from datetime import datetime
from typing import Dict, List, Optional, Set, Tuple

# Odds/numeric fields that should be zeroed out when a game is removed
ZERO_OUT_FIELDS = [
    "VSpread", "VSpreadOdds",
    "HSpread", "HSpreadOdds",
    "VMoneyline", "HMoneyline",
    "Total", "OverOdds", "UnderOdds",
    "SpreadLimit", "MoneyLineLimit", "TotalLimit",
]

# Boolean/circle fields that should be False when a game is removed
FALSE_FIELDS = [
    "VSpreadCircle", "HSpreadCircle",
    "VMoneylineCircle", "HMoneylineCircle",
    "OverOddsCircle", "UnderOddsCircle",
]


def build_zeroed_game(game: dict) -> dict:
    """Return a copy of game with all odds/numeric fields set to 0."""
    zeroed = game.copy()
    for field in ZERO_OUT_FIELDS:
        zeroed[field] = 0
    for field in FALSE_FIELDS:
        zeroed[field] = False
    return zeroed


class StateManager:
    """Manages league state files and detects changes between iterations."""

    def __init__(self, state_dir="league_states"):
        self.state_dir = state_dir
        os.makedirs(state_dir, exist_ok=True)

        # In-memory set of match IDs that have already had their
        # zeroed-out removal notice sent. Keyed by sport_name.
        # Structure: { sport_name: set(match_id, ...) }
        self._zeroed_sent: Dict[str, Set[str]] = {}

    def get_state_file(self, sport_name: str) -> str:
        """Get the state file path for a sport."""
        return os.path.join(self.state_dir, f"{sport_name.lower()}_state.json")

    def load_previous_state(self, sport_name: str) -> Dict[str, dict]:
        """
        Load previous state for a sport.
        Returns dict: {match_id: game_data}
        """
        state_file = self.get_state_file(sport_name)
        if not os.path.exists(state_file):
            return {}

        try:
            with open(state_file, 'r', encoding='utf-8') as f:
                data = json.load(f)
                return data.get("games", {})
        except:
            return {}

    def save_current_state(self, sport_name: str, games: Dict[str, dict]):
        """
        Save current state for a sport.
        games: {match_id: game_data}
        """
        state_file = self.get_state_file(sport_name)

        state_data = {
            "sport": sport_name,
            "timestamp": datetime.now().isoformat(),
            "game_count": len(games),
            "games": games
        }

        with open(state_file, 'w', encoding='utf-8') as f:
            json.dump(state_data, f, indent=2, ensure_ascii=False)

    def compare_games(self, old_game: dict, new_game: dict) -> bool:
        """
        Compare two game dictionaries to detect meaningful changes.
        Returns True if games are different (send update), False if same.
        """
        compare_fields = [
            "offline",
            "VSpread", "VSpreadOdds", "VSpreadCircle",
            "HSpread", "HSpreadOdds", "HSpreadCircle",
            "VMoneyline", "VMoneylineCircle",
            "HMoneyline", "HMoneylineCircle",
            "Total", "OverOdds", "OverOddsCircle",
            "UnderOdds", "UnderOddsCircle",
            "SpreadLimit", "MoneyLineLimit", "TotalLimit",
            "gameDate"
        ]

        for field in compare_fields:
            old_val = old_game.get(field)
            new_val = new_game.get(field)

            # Normalize empty values
            if old_val in ("", None, 0, "0"):
                old_val = None
            if new_val in ("", None, 0, "0"):
                new_val = None

            if old_val != new_val:
                return True

        return False

    def detect_changes(
        self,
        sport_name: str,
        current_games: Dict[str, dict]
    ) -> Tuple[List[dict], Set[str], Set[str]]:
        """
        Detect what changed between previous and current iteration.

        Removal behaviour:
          - 1st iteration a game is missing → send it with all odds = 0 (once only)
          - 2nd+ iteration it is still missing → skip it entirely

        Returns:
            - games_to_send: List of game dicts that need API update
            - new_game_ids: Set of match IDs that are new
            - removed_game_ids: Set of match IDs that were removed
        """
        previous_games = self.load_previous_state(sport_name)

        previous_ids = set(previous_games.keys())
        current_ids = set(current_games.keys())

        new_game_ids = current_ids - previous_ids
        removed_game_ids = previous_ids - current_ids
        potentially_updated_ids = current_ids & previous_ids

        # Ensure per-sport tracking set exists
        if sport_name not in self._zeroed_sent:
            self._zeroed_sent[sport_name] = set()

        games_to_send = []

        # --- New games: always send ---
        for match_id in new_game_ids:
            games_to_send.append(current_games[match_id])
            # If a game re-appears, allow zeroing again in a future removal
            self._zeroed_sent[sport_name].discard(match_id)

        # --- Removed games: send zeroed data ONCE, then never again ---
        for match_id in removed_game_ids:
            if match_id not in self._zeroed_sent[sport_name]:
                # First time we notice it's gone → send zeroed copy
                zeroed = build_zeroed_game(previous_games[match_id])
                games_to_send.append(zeroed)
                # Mark so we don't send again next iteration
                self._zeroed_sent[sport_name].add(match_id)
            # else: already sent the zeroed notice, silently skip

        # --- Updated games: send only if data changed ---
        for match_id in potentially_updated_ids:
            old_game = previous_games[match_id]
            new_game = current_games[match_id]

            if self.compare_games(old_game, new_game):
                games_to_send.append(new_game)

        return games_to_send, new_game_ids, removed_game_ids

    def get_change_summary(
        self,
        games_to_send: List[dict],
        new_ids: Set[str],
        removed_ids: Set[str]
    ) -> str:
        """Generate a human-readable summary of changes."""
        total_updates = len(games_to_send) - len(new_ids) - len(removed_ids)

        parts = []
        if new_ids:
            parts.append(f"{len(new_ids)} new")
        if removed_ids:
            parts.append(f"{len(removed_ids)} removed")
        if total_updates > 0:
            parts.append(f"{total_updates} updated")

        if not parts:
            return "no changes"

        return ", ".join(parts)