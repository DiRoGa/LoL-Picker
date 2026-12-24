from dotenv import load_dotenv
import logging
import os
import sqlite3
import threading
import time
from collections import deque

import requests

from lol_picker.history import HistoryStore, compact_match, compact_timeline
from lol_picker.models.User import User, RankedTier


class RiotApiError(Exception):
    def __init__(self, status_code, message):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


PLATFORM_TO_ACCOUNT_REGION = {
    "br1": "americas", "la1": "americas", "la2": "americas", "na1": "americas",
    "euw1": "europe", "eun1": "europe", "tr1": "europe", "ru": "europe",
    "kr": "asia", "jp1": "asia",
    "oc1": "sea", "ph2": "sea", "sg2": "sea", "th2": "sea", "tw2": "sea", "vn2": "sea",
}


class RateLimiter:
    """Stays under the limits of a personal Riot key: 20 calls a second, 100 in 2 minutes."""

    WINDOWS = ((1, 18), (120, 95))
    # Background downloads leave the rest free for what the player opens.
    BACKGROUND_SHARE = 0.7

    def __init__(self, clock=time.monotonic, sleep=time.sleep):
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._calls = deque()

    def acquire(self, background=False):
        while True:
            with self._lock:
                now = self._clock()
                while self._calls and self._calls[0] <= now - self.WINDOWS[-1][0]:
                    self._calls.popleft()
                wait = 0
                for seconds, limit in self.WINDOWS:
                    if background:
                        limit = int(limit * self.BACKGROUND_SHARE)
                    recent = [call for call in self._calls if call > now - seconds]
                    if len(recent) >= limit:
                        wait = max(wait, recent[-limit] + seconds - now)
                if wait <= 0:
                    self._calls.append(now)
                    return
            self._sleep(wait + 0.01)


class Api_Requests:
    def __init__(self, timeout=10, max_retries=3, history_path=None):
        self.api_key = self.__load_api_key()
        self.region = ""
        self.timeout = timeout
        self.max_retries = max_retries
        self._champion_cache = None
        self._history_path = history_path
        self._history = None
        self._history_lock = threading.Lock()
        self._limiter = RateLimiter()
        self._rune_names_cache = None
        self._logger = logging.getLogger("lol_picker")


    def __load_api_key(self, override=False):
        load_dotenv(override=override)
        return os.getenv("API_KEY")

    def reload_api_key(self):
        """Read .env again, so a renewed key works without restarting."""
        self.api_key = self.__load_api_key(override=True)

    def validate_api_key(self):
        if not self.api_key:
            raise RiotApiError(0, "API_KEY is not configured.")
        if not self.api_key.startswith("RGAPI-") or len(self.api_key) < 20:
            raise RiotApiError(0, "API_KEY has an invalid format.")

    def __response_manager(self, url, background=False):
        self.validate_api_key()
        headers = {"X-Riot-Token": self.api_key}

        for attempt in range(self.max_retries):
            self._limiter.acquire(background)
            try:
                response = requests.get(url, headers=headers, timeout=self.timeout)
            except requests.Timeout as exc:
                if attempt == self.max_retries - 1:
                    raise RiotApiError(408, "The Riot API request timed out.") from exc
                continue
            except requests.RequestException as exc:
                self._logger.error("Riot API network error")
                raise RiotApiError(0, "Could not connect to the Riot API.") from exc

            if response.status_code == 200:
                return response.json()
            if response.status_code == 429:
                retry_after = int(response.headers.get("Retry-After", 2))
                if attempt < self.max_retries - 1:
                    time.sleep(retry_after)
                    continue
            if response.status_code == 404:
                raise RiotApiError(404, "Player or resource not found.")
            if response.status_code in (401, 403):
                raise RiotApiError(
                    response.status_code,
                    "Riot rejected the API key. Development keys expire after 24 hours: "
                    "put a new one in .env.",
                )

            try:
                detail = response.json().get("status", {}).get("message")
            except ValueError:
                detail = response.reason
            raise RiotApiError(
                response.status_code,
                detail or f"Error HTTP {response.status_code}",
            )

        raise RiotApiError(429, "The Riot API request limit was reached.")

    def __public_response_manager(self, url):
        try:
            response = requests.get(url, timeout=self.timeout)
            response.raise_for_status()
            return response.json()
        except requests.RequestException as exc:
            self._logger.error("Data Dragon request failed")
            raise RiotApiError(0, "Could not load champion data.") from exc


    def user_account_data(self, region, name, extension):
        region = region.lower()
        if region not in PLATFORM_TO_ACCOUNT_REGION:
            raise RiotApiError(400, "Invalid platform or region.")

        self.region = region
        account_region = PLATFORM_TO_ACCOUNT_REGION[region]
        url = (
            f"https://{account_region}.api.riotgames.com/riot/account/v1/accounts/by-riot-id/"
            f"{requests.utils.quote(name.strip())}/{requests.utils.quote(extension.strip())}"
        )
        response = self.__response_manager(url)
        if not response or "puuid" not in response:
            raise RiotApiError(404, "Account not found.")

        summoner_url = (
            f"https://{region}.api.riotgames.com/lol/summoner/v4/summoners/by-puuid/"
            f"{response['puuid']}"
        )
        additional = self.__response_manager(summoner_url)

        user = User(
            region,
            response.get("gameName", name),
            response.get("tagLine", extension),
            additional["profileIconId"],
            additional["summonerLevel"],
        )
        user.set_puuid(response["puuid"])
        return user


    def __map_champion_data(self):
        if self._champion_cache is not None:
            return self._champion_cache

        version_url = "https://ddragon.leagueoflegends.com/api/versions.json"
        versions = self.__public_response_manager(version_url)
        latest_version = versions[0]
        url = f"https://ddragon.leagueoflegends.com/cdn/{latest_version}/data/en_US/champion.json"
        response = self.__public_response_manager(url)["data"]

        sorted_champions = dict()
        for key, value in response.items():
            sorted_champions[int(value["key"])] = {
                "version" : value["version"],
                "name" : value["id"],
                "display_name": value["name"],
                "title" : value["title"],
                "description" : value["blurb"],
                "info" : value["info"],
                "image" : value["image"],
                "tags" : value["tags"],
                "partype" : value["partype"],
                "stats" : value["stats"]
            }

        self._champion_cache = sorted_champions
        return sorted_champions

    def champion_catalog(self):
        return {
            champion_id: {
                "name": champion["name"],
                "display_name": champion["display_name"],
            }
            for champion_id, champion in self.__map_champion_data().items()
        }


    def user_champion_data(self, user, top_n=None):
        if user.champion_pool:
            return

        url = ("https://" + user.region + ".api.riotgames.com/lol/champion-mastery/v4/champion-masteries/by-puuid/" +
                user.puuid)

        response = self.__response_manager(url)
        if not isinstance(response, list):
            raise RiotApiError(200, "Invalid champion data response.")

        mapped_champions = self.__map_champion_data()
        user.champion_pool.clear()
        for item in sorted(response, key=lambda entry: entry["championPoints"], reverse=True)[:top_n]:
            champion = mapped_champions.get(int(item["championId"]))
            if champion:
                user.set_champion_pool(
                    int(item["championId"]),
                    champion,
                    item["championPoints"],
                    item,
                )


    def user_ranked_data(self, user, refresh=False, background=False):
        if user.ranked_tiers and not refresh:
            return

        url = (
            f"https://{user.region}.api.riotgames.com/lol/league/v4/entries/by-puuid/"
            f"{user.puuid}"
        )
        response = self.__response_manager(url, background)
        if not isinstance(response, list):
            raise RiotApiError(200, "Invalid ranked data response.")

        ranked_by_queue = {}
        for entry in response:
            if entry.get("queueType") in ("RANKED_SOLO_5x5", "RANKED_FLEX_SR"):
                ranked_by_queue[entry["queueType"]] = RankedTier.from_api(
                    entry.get("inactive", False),
                    entry,
                )

        user.set_ranked_tiers(
            ranked_by_queue.get("RANKED_SOLO_5x5"),
            ranked_by_queue.get("RANKED_FLEX_SR"),
        )
        try:
            for ranked in filter(None, user.ranked_tiers):
                self.history.log_rank(
                    user.puuid, ranked.queue_type, ranked.tier, ranked.rank, ranked.points,
                )
        except sqlite3.Error as exc:
            raise RiotApiError(0, f"Could not save the LP history: {exc}") from exc


    def user_match_history(self, user, count=20, start=0, background=False):
        account_region = PLATFORM_TO_ACCOUNT_REGION.get(user.region)
        if not account_region:
            raise RiotApiError(400, "Invalid platform or region.")
        count = max(1, min(int(count), 100))

        url = (
            f"https://{account_region}.api.riotgames.com/lol/match/v5/matches/by-puuid/"
            f"{user.puuid}/ids?start={int(start)}&count={count}"
        )
        match_ids = self.__response_manager(url, background)
        if not isinstance(match_ids, list):
            raise RiotApiError(200, "Invalid match history response.")
        return match_ids

    @property
    def history(self):
        with self._history_lock:
            if self._history is None:
                self._history = HistoryStore(self._history_path)
            return self._history

    def match_records(self, user):
        """Return the matches saved on this PC, newest first. Never uses the network."""
        return self.history.records(user.puuid)

    def sync_history(self, user, depth, background=False, should_stop=None):
        """Download the matches among the last ``depth`` that are not saved yet."""
        account_region = PLATFORM_TO_ACCOUNT_REGION.get(user.region)
        try:
            saved = self.history.match_ids(user.puuid)
            for start in range(0, depth, 100):
                count = min(100, depth - start)
                match_ids = self.user_match_history(user, count, start, background)
                for match_id in match_ids:
                    if should_stop is not None and should_stop():
                        return
                    if match_id in saved:
                        continue
                    url = (
                        f"https://{account_region}.api.riotgames.com/lol/match/v5/matches/"
                        f"{requests.utils.quote(match_id)}"
                    )
                    try:
                        match = self.__response_manager(url, background)
                    except RiotApiError as exc:
                        if exc.status_code == 404:
                            self.history.add(user.puuid, match_id, None)
                            continue
                        if exc.status_code >= 500:
                            continue  # Try this one again on the next download.
                        raise
                    self.history.add(user.puuid, match_id, compact_match(match, user.puuid))
                if len(match_ids) < count:
                    break
        except sqlite3.Error as exc:
            raise RiotApiError(0, f"Could not save the match history: {exc}") from exc

    def sync_timelines(self, user, depth, background=False, should_stop=None):
        """Download the lane phase of the last ``depth`` games that do not have it yet."""
        account_region = PLATFORM_TO_ACCOUNT_REGION.get(user.region)
        try:
            for match_id, record in self.history.missing_timelines(user.puuid, depth):
                if should_stop is not None and should_stop():
                    return
                url = (
                    f"https://{account_region}.api.riotgames.com/lol/match/v5/matches/"
                    f"{requests.utils.quote(match_id)}/timeline"
                )
                try:
                    timeline = compact_timeline(
                        self.__response_manager(url, background), record, user.puuid,
                    )
                except RiotApiError as exc:
                    if exc.status_code >= 500:
                        continue  # Try this one again on the next download.
                    if exc.status_code != 404:
                        raise
                    timeline = None
                self.history.add_timeline(user.puuid, match_id, timeline)
        except sqlite3.Error as exc:
            raise RiotApiError(0, f"Could not save the match history: {exc}") from exc

    def user_recent_matches(self, user, count=5):
        self.sync_history(user, count)
        return self.match_records(user)[:count]

    def rune_names(self):
        if self._rune_names_cache is None:
            versions = self.__public_response_manager(
                "https://ddragon.leagueoflegends.com/api/versions.json"
            )
            styles = self.__public_response_manager(
                f"https://ddragon.leagueoflegends.com/cdn/{versions[0]}"
                "/data/en_US/runesReforged.json"
            )
            self._rune_names_cache = {
                int(rune["id"]): rune["name"]
                for style in styles
                for slot in style["slots"]
                for rune in slot["runes"]
            }
        return self._rune_names_cache
