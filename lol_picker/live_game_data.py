import warnings

import requests
from urllib3.exceptions import InsecureRequestWarning


LIVE_CLIENT_DATA_URL = "https://127.0.0.1:2999/liveclientdata/allgamedata"


class LiveClientDataError(Exception):
    pass


class LiveClientDataClient:
    def __init__(self, session=None):
        self.session = session or requests.Session()
        self.session.trust_env = False

    def live_game_snapshot(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", InsecureRequestWarning)
            try:
                response = self.session.get(
                    LIVE_CLIENT_DATA_URL,
                    timeout=5,
                    verify=False,
                )
            except requests.RequestException as exc:
                raise LiveClientDataError(
                    "The Live Client Data API is unavailable. "
                    "It is available only while a match is in progress."
                ) from exc

        if not response.ok:
            raise LiveClientDataError(
                f"The Live Client Data API returned HTTP {response.status_code}."
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise LiveClientDataError(
                "The Live Client Data API returned invalid JSON."
            ) from exc

        if not isinstance(data, dict):
            raise LiveClientDataError(
                "The Live Client Data API returned an unexpected response."
            )
        active_player = data.get("activePlayer")
        all_players = data.get("allPlayers")
        if not isinstance(active_player, dict) or not isinstance(all_players, list):
            raise LiveClientDataError(
                "The Live Client Data API response is missing player data."
            )

        active_name = str(active_player.get("summonerName") or "").strip()
        if not active_name:
            raise LiveClientDataError(
                "The active player's identity is missing from live game data."
            )
        own_player = next(
            (
                player for player in all_players
                if isinstance(player, dict)
                and str(player.get("summonerName") or "").strip().casefold()
                == active_name.casefold()
            ),
            None,
        )
        if own_player is None:
            raise LiveClientDataError(
                "Could not match the active player to their own game data."
            )

        champion_stats = active_player.get("championStats")
        if not isinstance(champion_stats, dict):
            champion_stats = {}
        scores = own_player.get("scores")
        if not isinstance(scores, dict):
            scores = {}
        abilities = active_player.get("abilities")
        if not isinstance(abilities, dict):
            abilities = {}
        summoner_spells = (
            active_player.get("summonerSpells")
            or own_player.get("summonerSpells")
            or {}
        )
        if not isinstance(summoner_spells, dict):
            summoner_spells = {}
        items = own_player.get("items")
        if not isinstance(items, list):
            items = []
        game_data = data.get("gameData")
        if not isinstance(game_data, dict):
            game_data = {}

        return {
            "game_time": game_data.get("gameTime"),
            "champion": own_player.get("championName") or "Unknown champion",
            "team": own_player.get("team"),
            "level": active_player.get("level", own_player.get("level")),
            "gold": active_player.get("currentGold"),
            "health": champion_stats.get("currentHealth"),
            "max_health": champion_stats.get("maxHealth"),
            "resource_type": champion_stats.get("resourceType"),
            "resource": champion_stats.get("resourceValue"),
            "max_resource": champion_stats.get("resourceMax"),
            "kills": scores.get("kills"),
            "deaths": scores.get("deaths"),
            "assists": scores.get("assists"),
            "cs": scores.get("creepScore"),
            "items": [
                {
                    "name": item.get("displayName") or str(item.get("itemID", "Item")),
                    "count": item.get("count", 1),
                }
                for item in items
                if isinstance(item, dict)
            ],
            "summoner_spells": [
                spell.get("displayName")
                for spell in summoner_spells.values()
                if isinstance(spell, dict) and spell.get("displayName")
            ],
            "abilities": [
                f"{key}{ability['abilityLevel']}"
                for key in ("Q", "W", "E", "R")
                if isinstance((ability := abilities.get(key)), dict)
                and ability.get("abilityLevel") is not None
            ],
        }


def _display_value(value):
    if value is None:
        return "?"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(int(value))
    return str(value)


def format_live_game_snapshot(snapshot):
    game_time = snapshot.get("game_time")
    if isinstance(game_time, (int, float)) and not isinstance(game_time, bool):
        minutes, seconds = divmod(max(0, int(game_time)), 60)
        game_time_text = f"{minutes:02d}:{seconds:02d}"
    else:
        game_time_text = "??:??"

    health = (
        f"{_display_value(snapshot.get('health'))}/"
        f"{_display_value(snapshot.get('max_health'))}"
    )
    resource_type = snapshot.get("resource_type") or "Resource"
    resource = (
        f"{_display_value(snapshot.get('resource'))}/"
        f"{_display_value(snapshot.get('max_resource'))} {resource_type}"
    )
    kda = "/".join(
        _display_value(snapshot.get(key))
        for key in ("kills", "deaths", "assists")
    )
    items = ", ".join(
        (
            f"{item['name']} x{item['count']}"
            if item.get("count", 1) != 1
            else item["name"]
        )
        for item in snapshot.get("items", [])
    ) or "None"
    spells = ", ".join(snapshot.get("summoner_spells", [])) or "Unknown"
    abilities = " ".join(snapshot.get("abilities", [])) or "Unknown"

    return "\n".join([
        f"Live match {game_time_text}",
        f"{snapshot.get('champion', 'Unknown champion')}, level "
        f"{_display_value(snapshot.get('level'))}",
        f"KDA {kda} | CS {_display_value(snapshot.get('cs'))} | "
        f"Gold {_display_value(snapshot.get('gold'))}",
        f"Health {health} | {resource}",
        f"Items: {items}",
        f"Spells: {spells} | Abilities: {abilities}",
    ])
