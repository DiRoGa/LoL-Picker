import json
import os
from pathlib import Path


LANES = {
    "1": ("TOP", "Top"),
    "2": ("JUNGLE", "Jungle"),
    "3": ("MIDDLE", "Middle"),
    "4": ("BOTTOM", "Bottom"),
    "5": ("UTILITY", "Support"),
}

# Champion ranking. Raw win rates over a few games are mostly luck, so each
# champion starts with SAMPLE_WEIGHT imaginary games at slightly below your
# lane average, and real games gradually outweigh them.
SAMPLE_WEIGHT = 20
UNPROVEN_PENALTY = 0.05


def default_settings():
    # Older files may still hold auto_accept, auto_pick, use_champion_priority or
    # replace_rune_page_when_full. Nothing reads them any more.
    return {
        "selection_mode": "matchup",
        "queue_filter": "all",
        "patch_filter": "all",
        "champion_priority": {},
        "ban_priority": {},
        "runes": {},
    }


def settings_path():
    root = Path(os.getenv("LOCALAPPDATA", Path.home()))
    return root / "LoLPicker" / "live_settings.json"


def account_path():
    return settings_path().with_name("account.json")


def load_account():
    """Return the remembered (region, name, tag), or None. The API key is not saved."""
    try:
        saved = json.loads(account_path().read_text(encoding="utf-8"))
        account = tuple(str(saved[key]).strip() for key in ("region", "name", "tag"))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return account if all(account) else None


def save_account(user):
    path = account_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {"region": user.region, "name": user.name, "tag": user.extension},
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def load_settings(path=None):
    config_path = Path(path) if path else settings_path()
    if not config_path.exists():
        return default_settings()
    try:
        settings = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Could not read live game settings: {exc}") from exc
    if not isinstance(settings, dict):
        raise ValueError("Live game settings must be a JSON object.")
    for key, value in default_settings().items():
        settings.setdefault(key, value)
    return settings


def save_settings(settings, path=None):
    config_path = Path(path) if path else settings_path()
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(
        json.dumps(settings, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def resolve_champions(names, catalog):
    by_name = {}
    for champion_id, details in catalog.items():
        by_name[str(champion_id).casefold()] = (int(champion_id), details["name"])
        by_name[details["name"].casefold()] = (int(champion_id), details["name"])
        display_name = details.get("display_name")
        if display_name:
            by_name[display_name.casefold()] = (int(champion_id), details["name"])

    resolved = []
    seen = set()
    unknown = []
    for name in names:
        key = name.strip().casefold()
        match = by_name.get(key)
        if not match:
            unknown.append(name.strip())
            continue
        if match[0] not in seen:
            resolved.append({"champion_id": match[0], "name": match[1]})
            seen.add(match[0])
    return resolved, unknown


def _adjusted_winrate(winrate, games, starting_rate):
    return (winrate * games + starting_rate * SAMPLE_WEIGHT) / (games + SAMPLE_WEIGHT)


def _average_winrate(records):
    """Average win rate over (winrate, games) pairs, pulled to 50% if few games."""
    total_games = sum(games for _, games in records)
    total_wins = sum(winrate * games for winrate, games in records)
    return _adjusted_winrate(
        total_wins / total_games if total_games else 0,
        total_games,
        0.5,
    )


def champion_scores(lane_stats, use_matchup=False):
    """Return {champion_id: score from 0 to 1}, adjusted for games played."""
    # The statistics may hold win rates as 0-1 or as 0-100.
    rates = [
        record.get(key) or 0
        for record in lane_stats.values()
        for key in ("winrate", "matchup_winrate")
    ]
    scale = 100 if max(rates, default=0) > 1 else 1

    general = {
        int(champion_id): (
            (record.get("winrate") or 0) / scale,
            record.get("games") or 0,
        )
        for champion_id, record in lane_stats.items()
    }
    lane_average = _average_winrate(general.values())

    scores = {}
    for champion_id, record in lane_stats.items():
        winrate, games = general[int(champion_id)]
        score = _adjusted_winrate(winrate, games, lane_average - UNPROVEN_PENALTY)
        if use_matchup:
            # Games against this opponent move the general score up or down.
            score = _adjusted_winrate(
                (record.get("matchup_winrate") or 0) / scale,
                record.get("matchup_games") or 0,
                score,
            )
        scores[int(champion_id)] = score
    return scores


def _priority_order(priority):
    return {
        int(champion["champion_id"]): index
        for index, champion in enumerate(priority)
    }


def rank_champions(priority, banned_ids, pickable_ids, lane_stats, use_matchup=False, limit=3):
    """Return the best available champion ids, best first."""
    banned = {int(champion_id) for champion_id in banned_ids}
    pickable = {int(champion_id) for champion_id in pickable_ids}
    # An empty list means that the client has not said what is pickable yet.
    available = [
        (int(champion_id), record)
        for champion_id, record in lane_stats.items()
        if int(champion_id) not in banned
        and (not pickable or int(champion_id) in pickable)
    ]
    order = _priority_order(priority)
    scores = champion_scores(lane_stats, use_matchup=use_matchup)
    available.sort(key=lambda item: (
        -round(scores[item[0]], 6),
        order.get(item[0], len(order)),
        -(item[1].get("games") or 0),
        item[0],
    ))
    return [champion_id for champion_id, _ in available[:limit]]


def rank_bans(opponent_stats, unavailable_ids, bannable_ids, priority=(), limit=3):
    """Return the opponents the player does worst against, worst first.

    Only opponents below the player's average count. With few games, a result
    is pulled towards slightly above average, so one loss proves little.
    """
    average = _average_winrate(
        [(record["winrate"], record["games"]) for record in opponent_stats.values()]
    )
    order = _priority_order(priority)
    candidates = []
    for champion_id, record in opponent_stats.items():
        champion_id = int(champion_id)
        if (
            champion_id in unavailable_ids
            or (bannable_ids and champion_id not in bannable_ids)
            or record["winrate"] >= average
        ):
            continue
        score = _adjusted_winrate(
            record["winrate"], record["games"], average + UNPROVEN_PENALTY
        )
        candidates.append((
            round(score, 6),
            order.get(champion_id, len(order)),
            -record["games"],
            champion_id,
        ))
    return [candidate[-1] for candidate in sorted(candidates)[:limit]]


def rank_matchups(opponent_stats, limit=5):
    """Return the opponents the player does best against, best first."""
    average = _average_winrate(
        [(record["winrate"], record["games"]) for record in opponent_stats.values()]
    )
    good = [
        champion_id for champion_id, record in opponent_stats.items()
        if record["winrate"] >= average
    ]
    good.sort(key=lambda champion_id: (
        -round(_adjusted_winrate(
            opponent_stats[champion_id]["winrate"],
            opponent_stats[champion_id]["games"],
            average - UNPROVEN_PENALTY,
        ), 6),
        -opponent_stats[champion_id]["games"],
        champion_id,
    ))
    return good[:limit]


def _banned_champion_ids(session, ignore_own_hover=False):
    """Return champions that are banned or shown on either team.

    The client also puts the local player's own hover in ``championId``. Pass
    ``ignore_own_hover=True`` when picking so that hover does not block itself.
    """
    local_cell = session.get("localPlayerCellId")
    bans = session.get("bans", {})
    result = set()
    for side in ("myTeamBans", "theirTeamBans"):
        for ban in bans.get(side, []):
            champion_id = ban.get("championId", 0) if isinstance(ban, dict) else ban
            if champion_id and int(champion_id) > 0:
                result.add(int(champion_id))
    for team in ("myTeam", "theirTeam"):
        for player in session.get(team, []):
            if (
                ignore_own_hover
                and team == "myTeam"
                and player.get("cellId") == local_cell
            ):
                continue
            champion_id = int(player.get("championId", 0) or 0)
            if champion_id > 0:
                result.add(champion_id)
    return result


def _opponent_champions(session, lane):
    champions = []
    if not lane:
        return champions
    for player in session.get("theirTeam", []):
        if str(player.get("assignedPosition") or "").upper() != lane:
            continue
        champion_id = int(player.get("championId", 0) or 0)
        if champion_id > 0:
            champions.append(champion_id)
    return champions


def _own_pick_action(session):
    local_cell = session.get("localPlayerCellId")
    for group in session.get("actions", []):
        for action in group:
            if (
                action.get("actorCellId") == local_cell
                and action.get("type") == "pick"
                and not action.get("completed")
            ):
                return action
    return None


def _own_ban_action(session):
    local_cell = session.get("localPlayerCellId")
    for group in session.get("actions", []):
        for action in group:
            if (
                action.get("actorCellId") == local_cell
                and action.get("type") == "ban"
                and not action.get("completed")
            ):
                return action
    return None
