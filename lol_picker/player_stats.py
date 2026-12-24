"""Statistics behind the My champions and Ranked progress screens."""

from dataclasses import dataclass, field
from datetime import datetime

from lol_picker.history import record_side
from lol_picker.live_settings import champion_scores
from lol_picker.tips import LONG_GAME_MINUTES, MIN_GAMES, cs_per_minute, minutes, winrate


HIGH_MASTERY_POINTS = 50_000
LOW_WINRATE = 0.45
LONG_AGO_DAYS = 90
SORTS = ("Win rate", "Games", "Mastery", "Last played")
LENGTHS = ("Under 25 min", "25-30 min", "30+ min")
TIERS = ("IRON", "BRONZE", "SILVER", "GOLD", "PLATINUM", "EMERALD", "DIAMOND")
DIVISIONS = ("IV", "III", "II", "I")


@dataclass
class ChampionStats:
    champion_id: int
    name: str
    records: list = field(default_factory=list)
    mastery_level: int = 0
    mastery_points: int = 0
    last_played: float = 0  # Seconds, or 0 if it is not known.

    @property
    def games(self):
        return len(self.records)

    @property
    def winrate(self):
        return winrate(self.records) if self.records else 0

    @property
    def kda(self):
        deaths = sum(record["deaths"] for record in self.records)
        return sum(record["kills"] + record["assists"] for record in self.records) / max(1, deaths)

    @property
    def cs_per_minute(self):
        return cs_per_minute(self.records)

    def days_away(self, now=None):
        if not self.last_played:
            return None
        return int(((now or datetime.now().timestamp()) - self.last_played) // 86400)

    def notices(self, now=None):
        found = []
        if (
            self.mastery_points >= HIGH_MASTERY_POINTS
            and self.games >= MIN_GAMES and self.winrate < LOW_WINRATE
        ):
            found.append(f"High mastery, but {self.winrate:.0%} wins")
        days = self.days_away(now)
        if days is not None and days >= LONG_AGO_DAYS and (
            self.games or self.mastery_points >= HIGH_MASTERY_POINTS
        ):
            found.append(f"Not played for {days // 30} months")
        return found


def champion_stats(records, champion_pool, names, lane=None):
    """Join saved games and mastery. With a lane, only champions played there count."""
    result = {}
    for record in records:
        if lane and record["lane"] != lane:
            continue
        champion_id = record["champion_id"]
        stats = result.setdefault(champion_id, ChampionStats(
            champion_id, names.get(champion_id, record["champion"]),
        ))
        stats.records.append(record)
        stats.last_played = max(stats.last_played, (record["game_creation"] or 0) / 1000)
    for champion in champion_pool:
        champion_id = int(champion.id)
        if champion_id not in result:
            if lane:
                continue
            result[champion_id] = ChampionStats(
                champion_id, names.get(champion_id, champion.name),
            )
        stats = result[champion_id]
        stats.mastery_level = champion.mastery_level
        stats.mastery_points = champion.mastery_points
        stats.last_played = max(stats.last_played, champion.last_play_time / 1000)
    return list(result.values())


def sort_champions(champions, order):
    """Return the champions, best first. Few games weigh less in the win rate order."""
    scores = champion_scores({
        item.champion_id: {"winrate": item.winrate, "games": item.games}
        for item in champions if item.games
    })
    key = {
        "Win rate": lambda item: (scores.get(item.champion_id, -1), item.games),
        "Games": lambda item: (item.games, item.mastery_points),
        "Mastery": lambda item: (item.mastery_points, item.games),
        "Last played": lambda item: (item.last_played, item.games),
    }[order]
    return sorted(champions, key=lambda item: (*(-value for value in key(item)), item.name))


# =========================
# RANKED
# =========================
def streak(records):
    """Return (won, length) of the current streak, or (None, 0) without games."""
    if not records:
        return None, 0
    won = records[0]["win"]
    length = next(
        (index for index, record in enumerate(records) if record["win"] != won), len(records),
    )
    return won, length


def ladder_points(tier, rank, lp):
    """Return LP counted from Iron IV, so that ranks can share one chart."""
    if tier.upper() not in TIERS:
        return len(TIERS) * 400 + lp  # Master and above share one ladder.
    return TIERS.index(tier.upper()) * 400 + DIVISIONS.index(rank) * 100 + lp


def _length(record):
    played = minutes(record)
    return LENGTHS[0] if played < 25 else LENGTHS[1] if played < LONG_GAME_MINUTES else LENGTHS[2]


def _grouped(records, key):
    groups = {}
    for record in records:
        groups.setdefault(key(record), []).append(record)
    groups.pop(None, None)
    return {name: (winrate(played), len(played)) for name, played in groups.items()}


def ranked_splits(records):
    """Return {group: {name: (win rate, games)}} for what goes with wins and losses."""
    sides = {100: "Blue side", 200: "Red side"}
    return {
        "lane": _grouped(records, lambda record: record["lane"]),
        "side": _grouped(records, lambda record: sides.get(record_side(record))),
        "length": _grouped(records, _length),
        "champion": _grouped(records, lambda record: record["champion_id"]),
    }
