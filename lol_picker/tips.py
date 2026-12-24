"""Tips worked out from the player's own games.

General tips are habits for any game. Champion select tips fit the lane, the pick
or the opponent. A tip shows the figure behind it, which tells what happens
together in the player's games and not what causes a win.
"""

from dataclasses import dataclass

from lol_picker.history import LANE_PHASE_MINUTES


RECENT_GAMES = 50
MIN_GAMES = 10  # Fewer games say too little about a habit.
MIN_OPPONENT_GAMES = 3
SESSION_GAP_SECONDS = 2 * 60 * 60
LONG_GAME_MINUTES = 30
PHASE = f"before {LANE_PHASE_MINUTES}:00"

# When a figure makes its tip stand out. These are judgement calls, not Riot data.
JUNGLE_DEATH_SHARE = 0.4
LANE_DEATHS = 1.5
CS_PER_MINUTE = 6.5
DEATHS = 7
WARDS = 3.5
KILL_PARTICIPATION = 0.45
CHAMPIONS_IN_20 = 8
WINRATE_DROP = 0.1
CHAMPION_LENGTH_GAP = 0.2
GOLD_GAP = 300

FARM_LANES = ("TOP", "MIDDLE", "BOTTOM")
LANE_HABITS = {
    "TOP": "Top: ward the river bush before you push the wave.",
    "JUNGLE": "Jungle: look at the lanes before each camp to plan your next gank.",
    "MIDDLE": "Middle: ward one side of the river and stay near that side.",
    "BOTTOM": "Bottom: agree with your support on when to trade and when to farm.",
    "UTILITY": "Support: keep the river and the dragon bushes warded.",
}


@dataclass(frozen=True)
class Tip:
    """``from_games`` is True if the player's figures are the reason to show it."""

    advice: str
    figure: str = ""
    from_games: bool = False


def _mean(values):
    return sum(values) / len(values)


def winrate(records):
    return sum(record["win"] for record in records) / len(records)


def minutes(record):
    return record["game_duration"] / 60


def cs_per_minute(records):
    played = sum(minutes(record) for record in records)
    return sum(record["cs"] for record in records) / played if played else 0


def _with_timeline(records):
    """Games with a known lane phase. Junglers have no lane, so theirs do not count."""
    return [record for record in records if record.get("timeline") and record["lane"] != "JUNGLE"]


def _jungle_deaths(records):
    """Return (games with a death to the enemy jungler, games where that is known)."""
    known = [
        record["timeline"]["jungle_deaths"] for record in _with_timeline(records)
        if record["timeline"]["jungle_deaths"] is not None
    ]
    return sum(deaths > 0 for deaths in known), len(known)


def _in_wins_and_losses(records, value):
    wins = [value(record) for record in records if record["win"]]
    losses = [value(record) for record in records if not record["win"]]
    if not wins or not losses:
        return ""
    return f" ({_mean(wins):.1f} in wins, {_mean(losses):.1f} in losses)"


# =========================
# GENERAL HABITS
# =========================
# Each rule returns (games, figure, how far past the limit). 1 or more stands out.
def _jungle_rule(records):
    hit, games = _jungle_deaths(records)
    if not games:
        return 0, "", 0
    return (
        games,
        f"The enemy jungler took part in your death {PHASE} in {hit} of {games} games",
        hit / games / JUNGLE_DEATH_SHARE,
    )


def _lane_deaths_rule(records):
    played = _with_timeline(records)
    if not played:
        return 0, "", 0

    def deaths(record):
        return record["timeline"]["deaths"]

    average = _mean([deaths(record) for record in played])
    return (
        len(played),
        f"{average:.1f} deaths {PHASE} per game{_in_wins_and_losses(played, deaths)}",
        average / LANE_DEATHS,
    )


def _wards_rule(records):
    played = [record for record in _with_timeline(records) if record["lane"] != "UTILITY"]
    if not played:
        return 0, "", 0
    average = _mean([record["timeline"]["wards"] for record in played])
    return (
        len(played), f"{average:.1f} wards placed {PHASE} per game",
        WARDS / average if average else 2,
    )


def _farm_rule(records):
    played = [record for record in records if record["lane"] in FARM_LANES]
    farm = cs_per_minute(played)
    if not farm:
        return 0, "", 0
    return len(played), f"{farm:.1f} CS per minute in lane roles", CS_PER_MINUTE / farm


def _deaths_rule(records):
    if not records:
        return 0, "", 0

    def deaths(record):
        return record["deaths"]

    average = _mean([deaths(record) for record in records])
    return (
        len(records), f"{average:.1f} deaths per game{_in_wins_and_losses(records, deaths)}",
        average / DEATHS,
    )


def _participation_rule(records):
    played = [record for record in records if record["lane"] != "TOP"]
    if not played:
        return 0, "", 0
    average = _mean([record["kill_participation"] for record in played])
    return (
        len(played), f"You take part in {average:.0%} of your team's kills",
        KILL_PARTICIPATION / average if average else 2,
    )


def _pool_rule(records):
    last = records[:20]
    champions = len({record["champion_id"] for record in last})
    if len(last) < 20:
        return 0, "", 0
    return 20, f"{champions} different champions in your last 20 games", champions / CHAMPIONS_IN_20


def _after_two_losses(records):
    """Return the games started soon after two losses in a row."""
    ordered = [record for record in reversed(records) if record.get("game_creation")]
    result = []
    for first, second, game in zip(ordered, ordered[1:], ordered[2:]):
        together = all(
            later["game_creation"] / 1000
            - (earlier["game_creation"] / 1000 + earlier["game_duration"])
            <= SESSION_GAP_SECONDS
            for earlier, later in ((first, second), (second, game))
        )
        if together and not first["win"] and not second["win"]:
            result.append(game)
    return result


def _break_rule(records):
    after = _after_two_losses(records)
    if not after:
        return 0, "", 0
    drop = winrate(records) - winrate(after)
    return (
        len(after),
        f"Right after two losses you won {sum(record['win'] for record in after)} of "
        f"{len(after)} games ({winrate(records):.0%} overall)",
        drop / WINRATE_DROP,
    )


def _split_by_length(records):
    return (
        [record for record in records if minutes(record) < LONG_GAME_MINUTES],
        [record for record in records if minutes(record) >= LONG_GAME_MINUTES],
    )


def _long_games_rule(records):
    short, long = _split_by_length(records)
    if not short or not long:
        return 0, "", 0
    return (
        min(len(short), len(long)),
        f"{winrate(long):.0%} wins from {LONG_GAME_MINUTES} minutes on "
        f"({len(long)} games), {winrate(short):.0%} before ({len(short)})",
        (winrate(short) - winrate(long)) / WINRATE_DROP,
    )


# (advice, rule, number of recent games it looks at)
GENERAL_RULES = (
    ("Ward the river and side bushes more often, above all before you push.", _jungle_rule, RECENT_GAMES),
    ("Play safer in lane: give up a few minions sooner than a death.", _lane_deaths_rule, RECENT_GAMES),
    ("Use your trinket as soon as it is ready.", _wards_rule, RECENT_GAMES),
    ("Collect side waves between fights to raise your CS.", _farm_rule, RECENT_GAMES),
    ("Before each fight, check who is missing on the map.", _deaths_rule, RECENT_GAMES),
    (
        "Join your team when a dragon or a tower is about to be fought over.",
        _participation_rule, RECENT_GAMES,
    ),
    ("Play fewer champions, so you can think about the game instead.", _pool_rule, RECENT_GAMES),
    # Both need more games to say something.
    ("Take a break after two losses in a row.", _break_rule, 500),
    ("When you are ahead, take towers and Baron before the game gets long.", _long_games_rule, 200),
)
PLAIN_HABITS = (
    "After a won fight, take a tower, a dragon or Baron before going back to base.",
    "After a loss, watch one of your deaths again and look for what you could see before it.",
)


def general_tips(records):
    """Return every general tip: first the ones that the player's games point to.

    Only those carry a figure. The others are good habits for anyone.
    """
    pointed, others = [], []
    for advice, rule, depth in GENERAL_RULES:
        games, figure, strength = rule(records[:depth])
        if " games" not in figure:
            figure += f", over {games} games"
        if games >= MIN_GAMES and strength >= 1:
            pointed.append((strength, Tip(advice, figure, True)))
        else:
            others.append(Tip(advice))
    pointed.sort(key=lambda item: -item[0])
    return [tip for _, tip in pointed] + others + [Tip(advice) for advice in PLAIN_HABITS]


# =========================
# CHAMPION SELECT
# =========================
def _few(games):
    return ", few games" if games < MIN_GAMES else ""


def _opponent_tip(records, opponent_id, opponent):
    played = _with_timeline(
        [record for record in records if record["rival_id"] == opponent_id]
    )
    if len(played) < MIN_OPPONENT_GAMES:
        return None
    games = len(played)
    hit, known = _jungle_deaths(played)
    if known >= MIN_OPPONENT_GAMES and hit / known >= JUNGLE_DEATH_SHARE:
        return Tip(
            f"vs {opponent}: ward the bushes early.",
            f"The enemy jungler took part in your death {PHASE} in {hit} of {known} games"
            f"{_few(known)}", True,
        )
    deaths = _mean([record["timeline"]["deaths"] for record in played])
    if deaths >= LANE_DEATHS:
        return Tip(
            f"vs {opponent}: play the first levels safer.",
            f"{deaths:.1f} deaths {PHASE} per game, over {games} games{_few(games)}", True,
        )
    gold = [
        record["timeline"]["gold_diff"] for record in played
        if record["timeline"]["gold_diff"] is not None
    ]
    if len(gold) >= MIN_OPPONENT_GAMES and abs(_mean(gold)) >= GOLD_GAP:
        ahead = _mean(gold) > 0
        return Tip(
            f"vs {opponent}: " + (
                "you often get ahead, so look for plays on the map."
                if ahead else "expect a hard lane, so farm safely and ask for help."
            ),
            f"{abs(_mean(gold)):.0f} gold {'ahead' if ahead else 'behind'} at "
            f"{LANE_PHASE_MINUTES}:00 on average, over {len(gold)} games{_few(len(gold))}", True,
        )
    return None


def _champion_tip(records, champion_id, champion):
    played = [record for record in records if record["champion_id"] == champion_id]
    short, long = _split_by_length(played)
    if min(len(short), len(long)) >= 5:
        gap = winrate(short) - winrate(long)
        if abs(gap) >= CHAMPION_LENGTH_GAP:
            return Tip(
                f"{champion}: " + (
                    "try to use your lead early." if gap > 0
                    else "be patient, your long games go better."
                ),
                f"Won {sum(record['win'] for record in short)} of {len(short)} under "
                f"{LONG_GAME_MINUTES} minutes and {sum(record['win'] for record in long)} of "
                f"{len(long)} longer games", True,
            )
    if len(played) >= MIN_GAMES:
        deaths = _mean([record["deaths"] for record in played])
        if deaths >= DEATHS:
            return Tip(
                f"{champion}: pick your fights with more care.",
                f"{deaths:.1f} deaths per game, over {len(played)} games", True,
            )
    return None


def _lane_tip(records, lane, jungle_said):
    """``jungle_said`` is True if another tip already warns about the enemy jungler."""
    played = [record for record in records if record["lane"] == lane][:RECENT_GAMES]
    hit, known = _jungle_deaths(played)
    if not jungle_said and known >= MIN_GAMES and hit / known >= JUNGLE_DEATH_SHARE:
        return Tip(
            LANE_HABITS[lane],
            f"The enemy jungler took part in your death {PHASE} in {hit} of {known} games", True,
        )
    if lane in FARM_LANES and len(played) >= MIN_GAMES:
        farm = cs_per_minute(played)
        if farm < CS_PER_MINUTE:
            return Tip(
                "Take the side waves when nothing else is happening.",
                f"{farm:.1f} CS per minute in this lane, over {len(played)} games", True,
            )
    return Tip(LANE_HABITS[lane])


def champ_select_tips(records, lane, champion=None, opponent=None):
    """Return up to three tips. ``champion`` and ``opponent`` are (id, name) or None."""
    in_lane = [record for record in records if not lane or record["lane"] == lane]
    rival_tip = _opponent_tip(in_lane, *opponent) if opponent else None
    jungle_said = rival_tip is not None and "jungler" in rival_tip.figure
    tips = [
        rival_tip,
        _champion_tip(in_lane, *champion) if champion else None,
        _lane_tip(records, lane, jungle_said) if lane else None,
    ]
    return tuple(tip for tip in tips if tip)
