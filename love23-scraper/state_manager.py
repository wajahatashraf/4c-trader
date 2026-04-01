# state_manager.py
import json
import os
from datetime import datetime, timezone
from typing import Dict, List, Optional, Set, Tuple

# Odds/numeric fields that should be zeroed out when a game is removed
ZERO_OUT_FIELDS = [
    "VSpread", "VSpreadOdds",
    "HSpread", "HSpreadOdds",
    "VMoneyline", "HMoneyline",
    "Total", "OverOdds", "UnderOdds",
    "VSpreadLimit", "HSpreadLimit",
    "VMoneyLineLimit", "HMoneyLineLimit",
    "VTotalLimit", "HTotalLimit",
]



def build_zeroed_game(game: dict) -> dict:
    """Return a copy of game with all odds/numeric fields set to 0."""
    zeroed = game.copy()
    for field in ZERO_OUT_FIELDS:
        zeroed[field] = 0
    return zeroed


# Fields to nudge by $1 for the 2-hour reseed trigger
RESEED_NUDGE_FIELDS = [
    "VSpreadOdds", "HSpreadOdds",
    "VMoneyline", "HMoneyline",
    "OverOdds", "UnderOdds",
]

RESEED_WINDOW_SECONDS = 2 * 60 * 60  # 2 hours


def build_reseed_game(game: dict) -> dict:
    """
    Return a copy of the game with all odds decreased by 1.
    This small change triggers the downstream bot to reseed the game
    when we cross the 2-hour-to-kickoff threshold.
    """
    nudged = game.copy()
    for field in RESEED_NUDGE_FIELDS:
        val = nudged.get(field)
        if val not in ("", None, 0):
            try:
                nudged[field] = int(val) - 1
            except (ValueError, TypeError):
                pass
    return nudged


def _is_within_reseed_window(game_date_str: str) -> bool:
    """
    Check if gameDate is less than RESEED_WINDOW_SECONDS from now (UTC).
    gameDate format: "YYYY-MM-DD HH:MM"
    """
    if not game_date_str:
        return False
    try:
        kickoff = datetime.strptime(game_date_str, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
        now = datetime.now(timezone.utc)
        diff = (kickoff - now).total_seconds()
        # Game is within window if: 0 < diff <= 2 hours
        # (negative means game already started — don't reseed those)
        return 0 < diff <= RESEED_WINDOW_SECONDS
    except (ValueError, TypeError):
        return False


class StateManager:
    """Manages league state files and detects changes between iterations."""

    def __init__(self, state_dir="league_states"):
        self.state_dir = state_dir
        os.makedirs(state_dir, exist_ok=True)

        # In-memory set of match IDs that have already had their
        # zeroed-out removal notice sent. Keyed by sport_name.
        # Structure: { sport_name: set(match_id, ...) }
        self._zeroed_sent: Dict[str, Set[str]] = {}

        # In-memory set of match IDs that have already had their
        # 2-hour reseed nudge sent. Keyed by sport_name.
        # Structure: { sport_name: set(match_id, ...) }
        self._reseed_sent: Dict[str, Set[str]] = {}

    def get_state_file(self, sport_name: str) -> str:
        """Get the state file path for a sport. Sanitizes name for filesystem safety."""
        import re
        safe_name = re.sub(r'[^\w\-. ]', '_', sport_name.lower()).strip()
        safe_name = re.sub(r'_+', '_', safe_name)  # collapse multiple underscores
        return os.path.join(self.state_dir, f"{safe_name}_state.json")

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
            "VSpread", "VSpreadOdds",
            "HSpread", "HSpreadOdds",
            "VMoneyline",
            "HMoneyline",
            "Total", "OverOdds",
            "UnderOdds",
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

        # --- 2-hour reseed: first time a game crosses into the 2hr window ---
        # Send a nudged copy (odds -$1) to make the downstream bot reseed.
        # Only fires ONCE per game.
        if sport_name not in self._reseed_sent:
            self._reseed_sent[sport_name] = set()

        reseed_ids_already_queued = set(g.get("Match id") for g in games_to_send)
        reseed_count = 0

        for match_id in current_ids:
            if match_id in self._reseed_sent[sport_name]:
                continue  # Already sent the reseed for this game

            game = current_games[match_id]
            game_date = game.get("gameDate", "")

            if _is_within_reseed_window(game_date):
                self._reseed_sent[sport_name].add(match_id)
                reseed_count += 1

                if match_id in reseed_ids_already_queued:
                    # Game is already being sent this iteration (new or changed).
                    # Replace it with the nudged version so the reseed triggers.
                    for i, g in enumerate(games_to_send):
                        if g.get("Match id") == match_id:
                            games_to_send[i] = build_reseed_game(game)
                            break
                else:
                    # Game wasn't going to be sent — add the nudged copy
                    games_to_send.append(build_reseed_game(game))

                print(f"⏰ 2hr reseed: {game.get('VTeamName','')} @ {game.get('HTeamName','')} "
                      f"(kickoff {game_date}, id={match_id})")

        if reseed_count:
            print(f"⏰ {sport_name}: {reseed_count} game(s) triggered 2-hour reseed")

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