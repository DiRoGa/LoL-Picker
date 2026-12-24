"""Statistical suggestions for champion select.

Everything here only reads. The player picks, bans and sets runes in League.
"""

from dataclasses import dataclass

from lol_picker.history import champion_lane_counts, filter_records, lane_winrates, opponent_winrates
from lol_picker.live_settings import (
    _banned_champion_ids,
    _opponent_champions,
    _own_ban_action,
    _own_pick_action,
    champion_scores,
    rank_bans,
    rank_champions,
)
from lol_picker.models.Api_Request import RiotApiError
from lol_picker.tips import champ_select_tips


LANE_NAMES = {
    "TOP": "Top",
    "JUNGLE": "Jungle",
    "MIDDLE": "Middle",
    "BOTTOM": "Bottom",
    "UTILITY": "Support",
}
SUGGESTION_COUNT = 3

# Stat shards are not part of Riot's public rune list.
STAT_SHARD_NAMES = {
    5001: "Health Scaling",
    5002: "Armor",
    5003: "Magic Resist",
    5005: "Attack Speed",
    5007: "Ability Haste",
    5008: "Adaptive Force",
    5010: "Move Speed",
    5011: "Health",
    5013: "Tenacity and Slow Resist",
}


@dataclass(frozen=True)
class Evidence:
    """A result behind a suggestion, such as 6 wins in 9 games against Zed."""

    winrate: float
    games: int
    context: str = ""

    @property
    def wins(self):
        return round(self.winrate * self.games)


@dataclass(frozen=True)
class Suggestion:
    """``evidence`` holds Evidence, or plain text where there are no games to show."""

    champion: str
    evidence: tuple = ()
    rune_groups: tuple = ()


@dataclass(frozen=True)
class Suggestions:
    title: str
    basis: str
    bans: tuple = ()
    picks: tuple = ()
    runes: tuple = ()
    ban_note: str = ""
    pick_note: str = ""
    rune_note: str = ""
    ban_done: bool = False
    tips: tuple = ()


def _own_player(session):
    local_cell = session.get("localPlayerCellId")
    return next(
        (member for member in session.get("myTeam", []) if member.get("cellId") == local_cell),
        {},
    )


def _session_lane(session):
    """Return the assigned lane, or None in modes that do not assign lanes."""
    lane = str(_own_player(session).get("assignedPosition") or "").upper()
    return lane if lane in LANE_NAMES else None


def _lane_priority(priorities, lane):
    """Return one lane's priority list, or every lane's list joined without a lane."""
    if not isinstance(priorities, dict):
        return []
    if lane:
        return priorities.get(lane, [])
    combined = {}
    for lane_key in LANE_NAMES:
        for item in priorities.get(lane_key, []):
            combined.setdefault(int(item["champion_id"]), item)
    return list(combined.values())


def _lane_opponent(records, session, lane):
    """Return (champion_id, is_guess) for the lane opponent, or (None, False).

    The client may leave enemy lanes blank. Then a visible enemy counts as the
    likely opponent if it mostly appeared in this lane in the player's matches.
    """
    shown = _opponent_champions(session, lane)
    if shown:
        return shown[0], False
    if not lane:
        return None, False
    unplaced = [
        int(player.get("championId") or 0)
        for player in session.get("theirTeam", [])
        if not player.get("assignedPosition") and int(player.get("championId") or 0) > 0
    ]
    if not unplaced:
        return None, False
    lanes_seen = champion_lane_counts(records)
    likely = []
    for champion_id in unplaced:
        counts = lanes_seen.get(champion_id, {})
        if counts.get(lane, 0) * 2 > sum(counts.values()):
            likely.append(champion_id)
    # Two candidates for one lane is not an answer.
    return (likely[0], True) if len(likely) == 1 else (None, False)


def _merge_rune_pages(rune_history):
    """Join results of identical pages, shaped like champion statistics."""
    pages = {}
    for source, rate_key, games_key in (
        ("general", "winrate", "games"),
        ("matchup", "matchup_winrate", "matchup_games"),
    ):
        for record in rune_history.get(source, []):
            template = record["template"]
            key = (
                template["primaryStyleId"],
                template["subStyleId"],
                tuple(template["selectedPerkIds"]),
            )
            page = pages.setdefault(key, {
                "template": template,
                "winrate": 0, "games": 0,
                "matchup_winrate": 0, "matchup_games": 0,
            })
            games = page[games_key] + record["games"]
            page[rate_key] = (
                page[rate_key] * page[games_key] + record["winrate"] * record["games"]
            ) / games
            page[games_key] = games
    return dict(enumerate(pages.values()))


def recommend_runes(settings, champion_id, stats):
    """Return (template, record); record is None for a page saved in Settings."""
    saved = settings.get("runes", {}).get(str(champion_id))
    if saved:
        return saved, None
    pages = _merge_rune_pages(stats.get(champion_id, {}).get("runes", {}))
    if not pages:
        return None, None
    scores = champion_scores(pages, use_matchup=True)
    best = max(pages, key=lambda index: (round(scores[index], 6), pages[index]["games"]))
    return pages[best]["template"], pages[best]


def _champion_name(catalog, champion_id):
    champion = catalog.get(int(champion_id)) or {}
    return champion.get("display_name") or champion.get("name") or f"Champion {champion_id}"


def _rune_names(api, prepared):
    if "rune_names" not in prepared:
        try:
            prepared["rune_names"] = {**STAT_SHARD_NAMES, **api.rune_names()}
        except (RiotApiError, OSError, ValueError):
            prepared["rune_names"] = STAT_SHARD_NAMES
    return prepared["rune_names"]


def _rune_suggestion(settings, champion_id, stats, catalog, names):
    champion = _champion_name(catalog, champion_id)
    template, record = recommend_runes(settings, champion_id, stats)
    if not template:
        return Suggestion(champion, ("No rune history yet",))
    runes = [
        names.get(int(rune_id), f"Rune {rune_id}") for rune_id in template["selectedPerkIds"]
    ]
    source = (
        Evidence(record["winrate"], record["games"], "with this page")
        if record
        else "Your saved page"
    )
    return Suggestion(
        champion, (source,), (tuple(runes[:4]), tuple(runes[4:6]), tuple(runes[6:])),
    )


def _ban_suggestions(records, settings, client, session, lane, catalog):
    unavailable = _banned_champion_ids(session) | {
        int(player.get("championPickIntent") or 0)
        for player in session.get("myTeam", [])
    }
    bannable = client.bannable_champion_ids()
    priority = _lane_priority(settings.get("ban_priority", {}), lane)
    stats = opponent_winrates(records, lane)
    ranked = rank_bans(stats, unavailable, bannable, priority, limit=SUGGESTION_COUNT)
    bans = []
    for champion_id in ranked:
        champion = _champion_name(catalog, champion_id)
        record = stats[champion_id]
        bans.append(Suggestion(
            champion, (Evidence(record["winrate"], record["games"], f"vs {champion}"),),
        ))
    # Too little history: complete the list with the player's own ban list.
    for item in priority:
        champion_id = int(item["champion_id"])
        if (
            len(bans) < SUGGESTION_COUNT
            and champion_id not in ranked
            and champion_id not in unavailable
            and (not bannable or champion_id in bannable)
        ):
            bans.append(Suggestion(_champion_name(catalog, champion_id), ("From your ban list",)))
    return tuple(bans)


def _pick_suggestion(champion_id, record, lane, opponent, catalog):
    evidence = [Evidence(
        record["winrate"], record["games"], f"in {LANE_NAMES[lane]}" if lane else "in any lane",
    )]
    if opponent:
        games = record["matchup_games"]
        evidence.insert(0, (
            Evidence(record["matchup_winrate"], games, f"vs {opponent}")
            if games
            else f"No games vs {opponent}"
        ))
    return Suggestion(_champion_name(catalog, champion_id), tuple(evidence))


def build_suggestions(user, api, settings, client, prepared=None):
    """Return the Suggestions for the current champion select.

    ``prepared`` keeps loaded rune names for one champion select.
    """
    prepared = {} if prepared is None else prepared
    session = client.champ_select_session()
    lane = _session_lane(session)
    lane_name = LANE_NAMES.get(lane, "Any lane")
    catalog = api.champion_catalog()
    saved = api.match_records(user)
    records, filters = filter_records(saved, settings)
    basis = f"{len(records)} of {len(saved)} saved games: {filters}"

    opponent_id, is_guess = None, False
    use_matchup = settings.get("selection_mode", "matchup") == "matchup"
    if use_matchup:
        opponent_id, is_guess = _lane_opponent(saved, session, lane)
    stats = lane_winrates(records, lane, opponent_id)
    names = _rune_names(api, prepared)

    opponent = _champion_name(catalog, opponent_id) if opponent_id is not None else None

    def tips(champion_id):
        return champ_select_tips(
            records, lane,
            (champion_id, _champion_name(catalog, champion_id)) if champion_id else None,
            (opponent_id, opponent) if opponent else None,
        )

    own_player = _own_player(session)
    own_champion = int(own_player.get("championId") or 0)
    if own_champion > 0 and not _own_pick_action(session):
        return Suggestions(
            title=f"{lane_name}: {_champion_name(catalog, own_champion)}",
            basis=basis,
            ban_note="Bans are over.",
            ban_done=True,
            pick_note=f"You picked {_champion_name(catalog, own_champion)}.",
            runes=(_rune_suggestion(settings, own_champion, stats, catalog, names),),
            rune_note="Set this page yourself in League.",
            tips=tips(own_champion),
        )

    if opponent:
        title = f"{lane_name} vs {opponent}"
        if is_guess:
            title += " (likely: League hides enemy lanes)"
    elif lane and use_matchup:
        title = f"{lane_name}, opponent not known yet: general win rate"
    else:
        title = f"{lane_name}, general win rate"

    ranked = rank_champions(
        _lane_priority(settings.get("champion_priority", {}), lane),
        _banned_champion_ids(session, ignore_own_hover=True),
        client.pickable_champion_ids(),
        stats,
        use_matchup=opponent_id is not None,
        limit=SUGGESTION_COUNT,
    )

    bans = ()
    ban_note = "Your ban is done."
    banning = _own_ban_action(session) is not None
    if banning:
        bans = _ban_suggestions(records, settings, client, session, lane, catalog)
        ban_note = "" if bans else "Not enough lost games to suggest a ban."

    # The champion the player is showing comes first in the runes.
    hovered = own_champion or int(own_player.get("championPickIntent") or 0)
    rune_order = [hovered] if hovered > 0 else []
    rune_order += [champion_id for champion_id in ranked if champion_id != hovered]
    return Suggestions(
        title=title,
        basis=basis,
        bans=bans,
        ban_note=ban_note,
        ban_done=not banning,
        picks=tuple(
            _pick_suggestion(champion_id, stats[champion_id], lane, opponent, catalog)
            for champion_id in ranked
        ),
        pick_note="" if ranked else "No available champion has saved games here.",
        runes=tuple(
            _rune_suggestion(settings, champion_id, stats, catalog, names)
            for champion_id in rune_order[:SUGGESTION_COUNT]
        ),
        rune_note="" if rune_order else "Runes appear with your picks.",
        tips=tips(rune_order[0] if rune_order else None),
    )
