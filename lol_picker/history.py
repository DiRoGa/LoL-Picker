"""Match history kept on this PC, and the statistics worked out from it.

Only what the suggestions need is saved. Names and ids of other players, and the
Riot API key, are never written here.
"""

import json
import os
import sqlite3
import threading
import time
from pathlib import Path


QUEUE_FILTERS = {
    "all": ("All queues", None),
    "ranked": ("Ranked (Solo/Duo and Flex)", {420, 440}),
    "solo": ("Solo/Duo", {420}),
    "flex": ("Flex", {440}),
    "normal": ("Normal games", {400, 430, 480, 490}),
}
PATCH_FILTERS = {
    "all": ("All patches", None),
    "latest": ("Latest patch you played", 1),
    "last3": ("Last 3 patches you played", 3),
}


def history_path():
    root = Path(os.getenv("LOCALAPPDATA", Path.home()))
    return root / "LoLPicker" / "match_history.sqlite3"


# =========================
# ONE MATCH
# =========================
def _participant_rune_page(participant):
    perks = participant.get("perks")
    if not isinstance(perks, dict):
        return None
    styles = perks.get("styles")
    if not isinstance(styles, list):
        return None

    by_description = {
        style.get("description"): style for style in styles if isinstance(style, dict)
    }
    primary = by_description.get("primaryStyle")
    secondary = by_description.get("subStyle")
    if not primary or not secondary:
        return None

    try:
        primary_style_id = int(primary["style"])
        sub_style_id = int(secondary["style"])
        selected_perks = [
            int(selection["perk"])
            for style in (primary, secondary)
            for selection in style["selections"]
        ]
        if len(primary["selections"]) != 4 or len(secondary["selections"]) != 2:
            return None
        selected_perks.extend(
            int(perks["statPerks"][key]) for key in ("offense", "flex", "defense")
        )
    except (KeyError, TypeError, ValueError):
        return None

    if primary_style_id <= 0 or sub_style_id <= 0 or min(selected_perks) <= 0:
        return None
    return {
        "primaryStyleId": primary_style_id,
        "subStyleId": sub_style_id,
        "selectedPerkIds": selected_perks,
    }


# The usual end of the lane phase.
LANE_PHASE_MINUTES = 14


def _lane(participant):
    return str(participant.get("teamPosition") or "").upper()


def compact_match(match, puuid):
    """Return what is worth keeping of a Riot match, or None if the player is not in it."""
    info = match.get("info", {})
    participants = info.get("participants", [])
    player = next((item for item in participants if item.get("puuid") == puuid), None)
    if player is None:
        return None

    lane = _lane(player)
    team_id = player.get("teamId")
    rival = next(
        (
            item for item in participants
            if lane and item.get("teamId") != team_id and _lane(item) == lane
        ),
        None,
    )
    team_kills = sum(
        int(item.get("kills", 0)) for item in participants if item.get("teamId") == team_id
    )
    kills = int(player.get("kills", 0))
    assists = int(player.get("assists", 0))
    duration = int(info.get("gameDuration", 0))
    if duration > 86400:
        duration //= 1000
    return {
        "champion_id": int(player["championId"]),
        "champion": player.get("championName", "Unknown"),
        "lane": lane,
        "side": team_id,
        "win": bool(player.get("win")),
        "rival_id": int(rival["championId"]) if rival else None,
        "queue": int(info.get("queueId") or 0),
        "patch": ".".join(str(info.get("gameVersion") or "").split(".")[:2]),
        "remake": bool(player.get("gameEndedInEarlySurrender")),
        "runes": _participant_rune_page(player),
        "lanes_seen": [
            [int(item["championId"]), _lane(item)] for item in participants if _lane(item)
        ],
        "kills": kills,
        "deaths": int(player.get("deaths", 0)),
        "assists": assists,
        "game_creation": info.get("gameCreation"),
        "game_duration": duration,
        "position": lane or player.get("individualPosition") or "Unknown",
        "cs": (
            int(player.get("totalMinionsKilled", 0))
            + int(player.get("neutralMinionsKilled", 0))
        ),
        "gold": int(player.get("goldEarned", 0)),
        "champion_level": int(player.get("champLevel", 0)),
        "kill_participation": (kills + assists) / team_kills if team_kills else 0,
    }


def record_side(record):
    """Return 100 (blue), 200 (red) or None. Older saved matches do not hold the side."""
    if record.get("side"):
        return record["side"]
    seen = record["lanes_seen"]
    me = [record["champion_id"], record["lane"]]
    # Riot lists the five players of the blue side first.
    if len(seen) != 10 or seen.count(me) != 1:
        return None
    return 100 if seen.index(me) < 5 else 200


def _enemy_id(record, player_id, lane):
    """Return the participant id of the enemy in a lane, or None if it is not certain."""
    seen = record["lanes_seen"]
    if len(seen) != 10 or not 1 <= player_id <= 10:
        return None
    if seen[player_id - 1] != [record["champion_id"], record["lane"]]:
        return None
    enemies = range(6, 11) if player_id <= 5 else range(1, 6)
    found = [number for number in enemies if seen[number - 1][1] == lane]
    return found[0] if len(found) == 1 else None


def compact_timeline(timeline, record, puuid):
    """Return the player's lane phase, or None if the timeline cannot be used.

    Values that Riot's data does not make certain are None. Nothing about other
    players is kept, except whether the enemy jungler took part in a death.
    """
    info = timeline.get("info", {})
    player_id = next(
        (
            int(item["participantId"]) for item in info.get("participants", [])
            if item.get("puuid") == puuid
        ),
        None,
    )
    frames = info.get("frames", [])
    if player_id is None or not frames:
        return None

    jungler = _enemy_id(record, player_id, "JUNGLE")
    rival = _enemy_id(record, player_id, record["lane"])
    end = LANE_PHASE_MINUTES * 60 * 1000
    deaths = jungle_deaths = wards = 0
    for frame in frames:
        for event in frame.get("events", []):
            if event.get("timestamp", end) >= end:
                continue
            if event.get("type") == "CHAMPION_KILL" and event.get("victimId") == player_id:
                deaths += 1
                attackers = [event.get("killerId"), *(event.get("assistingParticipantIds") or [])]
                jungle_deaths += jungler in attackers
            elif (
                event.get("type") == "WARD_PLACED"
                and event.get("creatorId") == player_id
                and event.get("wardType") != "UNDEFINED"
            ):
                wards += 1

    # Riot saves one frame a minute, a few milliseconds late.
    at_end = next(
        (
            frame.get("participantFrames", {}) for frame in frames
            if end <= frame.get("timestamp", 0) < end + 60000
        ),
        {},
    )
    mine = at_end.get(str(player_id))
    other = at_end.get(str(rival)) if rival else None
    return {
        "deaths": deaths,
        "jungle_deaths": jungle_deaths if jungler else None,
        "wards": wards,
        "gold_diff": int(mine["totalGold"]) - int(other["totalGold"]) if mine and other else None,
    }


# =========================
# STORAGE
# =========================
class HistoryStore:
    """Saved matches by account. The menu and the download thread share one store."""

    def __init__(self, path=None):
        self.warning = None
        self.version = 0
        self._lock = threading.RLock()
        self._records = {}
        try:
            path = Path(path) if path else history_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            self._db = self._open(str(path))
        except (OSError, sqlite3.Error) as exc:
            self.warning = f"Match history cannot be saved on this PC: {exc}"
            self._db = self._open(":memory:")

    @staticmethod
    def _open(path):
        database = sqlite3.connect(path, timeout=10, check_same_thread=False)
        try:
            with database:
                database.execute(
                    "CREATE TABLE IF NOT EXISTS matches ("
                    "account TEXT NOT NULL, match_id TEXT NOT NULL, played_at INTEGER NOT NULL, "
                    "data TEXT, PRIMARY KEY (account, match_id))"
                )
                database.execute(
                    "CREATE TABLE IF NOT EXISTS timelines ("
                    "account TEXT NOT NULL, match_id TEXT NOT NULL, data TEXT, "
                    "PRIMARY KEY (account, match_id))"
                )
                database.execute(
                    "CREATE TABLE IF NOT EXISTS ranked_log ("
                    "account TEXT NOT NULL, queue TEXT NOT NULL, seen_at INTEGER NOT NULL, "
                    "tier TEXT NOT NULL, rank TEXT NOT NULL, lp INTEGER NOT NULL)"
                )
        except sqlite3.Error:
            database.close()
            raise
        return database

    def close(self):
        with self._lock:
            self._db.close()

    def match_ids(self, account):
        with self._lock:
            return {
                row[0] for row in self._db.execute(
                    "SELECT match_id FROM matches WHERE account = ?", (account,)
                )
            }

    def add(self, account, match_id, record):
        """Save one match. A None record marks a match that must not be asked for again."""
        with self._lock:
            with self._db:
                self._db.execute(
                    "INSERT OR REPLACE INTO matches VALUES (?, ?, ?, ?)",
                    (
                        account,
                        match_id,
                        int((record or {}).get("game_creation") or 0),
                        json.dumps(record) if record else None,
                    ),
                )
            self._records.pop(account, None)
            self.version += 1

    def records(self, account):
        """Return the account's saved matches, newest first.

        ``timeline`` holds the lane phase of a match, or None if there is none.
        """
        with self._lock:
            if account not in self._records:
                self._records[account] = [
                    {**json.loads(data), "timeline": json.loads(timeline) if timeline else None}
                    for data, timeline in self._db.execute(
                        "SELECT matches.data, timelines.data FROM matches "
                        "LEFT JOIN timelines USING (account, match_id) "
                        "WHERE account = ? AND matches.data IS NOT NULL "
                        "ORDER BY played_at DESC, match_id DESC",
                        (account,),
                    )
                ]
            return list(self._records[account])

    def missing_timelines(self, account, depth):
        """Return [(match_id, record)] without a timeline among the last games with lanes."""
        with self._lock:
            rows = self._db.execute(
                "SELECT match_id, matches.data, timelines.match_id IS NOT NULL FROM matches "
                "LEFT JOIN timelines USING (account, match_id) "
                "WHERE account = ? AND matches.data IS NOT NULL "
                "ORDER BY played_at DESC, match_id DESC",
                (account,),
            ).fetchall()
        games = [(match_id, json.loads(data), done) for match_id, data, done in rows]
        games = [game for game in games if game[1]["lane"] and not game[1]["remake"]]
        return [(match_id, record) for match_id, record, done in games[:depth] if not done]

    def add_timeline(self, account, match_id, timeline):
        """Save a lane phase. None marks a timeline that must not be asked for again."""
        with self._lock:
            with self._db:
                self._db.execute(
                    "INSERT OR REPLACE INTO timelines VALUES (?, ?, ?)",
                    (account, match_id, json.dumps(timeline) if timeline else None),
                )
            self._records.pop(account, None)
            self.version += 1

    def log_rank(self, account, queue, tier, rank, lp):
        """Remember a rank, because Riot only gives the current one."""
        entry = (tier, rank, int(lp))
        with self._lock:
            last = self._db.execute(
                "SELECT tier, rank, lp FROM ranked_log WHERE account = ? AND queue = ? "
                "ORDER BY rowid DESC LIMIT 1",
                (account, queue),
            ).fetchone()
            if last == entry:
                return
            with self._db:
                self._db.execute(
                    "INSERT INTO ranked_log VALUES (?, ?, ?, ?, ?, ?)",
                    (account, queue, int(time.time()), *entry),
                )
            self.version += 1

    def rank_log(self, account, queue):
        """Return [(seconds, tier, rank, lp)], oldest first."""
        with self._lock:
            return self._db.execute(
                "SELECT seen_at, tier, rank, lp FROM ranked_log "
                "WHERE account = ? AND queue = ? ORDER BY rowid",
                (account, queue),
            ).fetchall()


# =========================
# FILTERS
# =========================
def _patch_key(patch):
    try:
        return tuple(int(part) for part in patch.split("."))
    except ValueError:
        return ()


def filter_records(records, settings):
    """Return (records that count, description of the filters).

    Remakes and modes without lanes never count.
    """
    queue_label, queues = QUEUE_FILTERS.get(
        settings.get("queue_filter"), QUEUE_FILTERS["all"]
    )
    patch_label, patch_count = PATCH_FILTERS.get(
        settings.get("patch_filter"), PATCH_FILTERS["all"]
    )
    kept = [
        record for record in records
        if record["lane"]
        and not record["remake"]
        and (queues is None or record["queue"] in queues)
    ]
    if patch_count:
        patches = sorted({record["patch"] for record in kept}, key=_patch_key, reverse=True)
        patches = patches[:patch_count]
        kept = [record for record in kept if record["patch"] in patches]
        if patches:
            patch_label = f"Patch {', '.join(patches)}"
    return kept, f"{queue_label}, {patch_label.lower()}"


# =========================
# STATISTICS
# =========================
def _rates(results):
    return {
        key: {"winrate": wins / games, "games": games}
        for key, (wins, games) in results.items()
    }


def _count(results, key, won):
    result = results.setdefault(key, [0, 0])
    result[0] += bool(won)
    result[1] += 1


def rune_history(records):
    results = {}
    for record in records:
        page = record["runes"]
        if page:
            key = (page["primaryStyleId"], page["subStyleId"], tuple(page["selectedPerkIds"]))
            _count(results, key, record["win"])
    return [
        {
            "template": {
                "primaryStyleId": primary,
                "subStyleId": secondary,
                "selectedPerkIds": list(perks),
            },
            **rate,
        }
        for (primary, secondary, perks), rate in _rates(results).items()
    ]


def lane_winrates(records, lane=None, opponent_id=None):
    """Return the player's results by champion. Without a lane, every lane counts."""
    by_champion = {}
    for record in records:
        if not lane or record["lane"] == lane:
            by_champion.setdefault(record["champion_id"], []).append(record)

    stats = {}
    for champion_id, played in by_champion.items():
        matchup = [
            record for record in played
            if opponent_id is not None and record["rival_id"] == opponent_id
        ]
        stats[champion_id] = {
            "winrate": sum(record["win"] for record in played) / len(played),
            "games": len(played),
            "matchup_winrate": (
                sum(record["win"] for record in matchup) / len(matchup) if matchup else None
            ),
            "matchup_games": len(matchup),
            "runes": {"general": rune_history(played), "matchup": rune_history(matchup)},
        }
    return stats


def opponent_winrates(records, lane=None):
    """Return the player's results against each direct lane opponent."""
    results = {}
    for record in records:
        if record["rival_id"] and (not lane or record["lane"] == lane):
            _count(results, record["rival_id"], record["win"])
    return _rates(results)


def champion_lane_counts(records):
    """Return {champion_id: {lane: times seen}} over the saved matches."""
    lanes = {}
    for record in records:
        for champion_id, lane in record["lanes_seen"]:
            counts = lanes.setdefault(champion_id, {})
            counts[lane] = counts.get(lane, 0) + 1
    return lanes


# =========================
# BACKGROUND DOWNLOAD
# =========================
class HistorySync(threading.Thread):
    """Keeps the saved history up to date without blocking the screens."""

    FULL_DEPTH = 500
    REFRESH_DEPTH = 100
    TIMELINE_DEPTH = 100  # One more request for each game, so only the recent ones.
    REFRESH_SECONDS = 300
    RETRY_SECONDS = 60

    def __init__(self, api, user):
        super().__init__(name="history-sync", daemon=True)
        self.api = api
        self.user = user
        self.state = "updating"
        self.error = None
        self._wake = threading.Event()
        self._stopped = threading.Event()

    def poke(self):
        """Look for new matches now."""
        self._wake.set()

    def stop(self):
        self._stopped.set()
        self._wake.set()

    def status_text(self):
        count = len(self.api.match_records(self.user))
        return f"{count} games saved" + {
            "updating": " (downloading)",
            "paused": " (download paused)",
        }.get(self.state, "")

    def run(self):
        # The recent games first, so that tips do not wait for the whole history.
        depths = (self.REFRESH_DEPTH, self.FULL_DEPTH)
        while not self._stopped.is_set():
            self._wake.clear()
            self.state = "updating"
            try:
                options = {"background": True, "should_stop": self._stopped.is_set}
                for depth in depths:
                    self.api.sync_history(self.user, depth, **options)
                    self.api.sync_timelines(self.user, self.TIMELINE_DEPTH, **options)
                self.api.user_ranked_data(self.user, refresh=True, background=True)
            except Exception as exc:  # A failed download must not end the thread.
                self.state = "paused"
                self.error = f"Match history: {exc}"
                pause = self.RETRY_SECONDS
            else:
                self.state = "ready"
                self.error = None
                depths = (self.REFRESH_DEPTH,)
                pause = self.REFRESH_SECONDS
            self._wake.wait(pause)
