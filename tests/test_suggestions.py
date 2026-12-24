"""Simulated champion selects. No test talks to Riot or to a real League client.

Run from the LoL-Picker folder:
    .venv\\Scripts\\python.exe -m unittest discover -s tests
"""

import json
import os
import re
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from rich.console import Console

# Nothing here may touch the player's real files.
os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="lol_picker_tests_")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import menu
from lol_picker import tui
from lol_picker.client_watcher import ClientWatcher
from lol_picker.lcu_client import LCUClient, LCUClientError
from lol_picker.live_mode import run_live_mode
from lol_picker.live_settings import (
    account_path, default_settings, load_account, load_settings, rank_bans, rank_champions,
    save_account,
)
from lol_picker.dashboard import build_dashboard_panels
from lol_picker.history import HistoryStore, HistorySync, compact_match, filter_records
from lol_picker.live_game_data import LiveClientDataClient, format_live_game_snapshot
from lol_picker.models.Api_Request import Api_Requests, RateLimiter
from lol_picker.models.User import User
from lol_picker.settings_menu import SettingsScreens, search_champions, settings_menu
from lol_picker.suggestion_view import RELIABILITY
from lol_picker.suggestions import build_suggestions, recommend_runes

SION, GRAGAS, HEIMER, TEEMO = 14, 79, 74, 17
DARIUS, GAREN, FIORA, AHRI = 122, 86, 114, 103
NAMES = {
    SION: "Sion", GRAGAS: "Gragas", HEIMER: "Heimerdinger", TEEMO: "Teemo",
    DARIUS: "Darius", GAREN: "Garen", FIORA: "Fiora", AHRI: "Ahri",
}
GRASP = [8437, 8446, 8444, 8451, 8345, 8347, 5008, 5008, 5001]
COMET = [8229, 8226, 8210, 8237, 8345, 8347, 5008, 5008, 5001]
OLD_AUTOMATION = {
    "auto_accept": True,
    "auto_pick": True,
    "use_champion_priority": True,
    "replace_rune_page_when_full": True,
}


class FakeResponse:
    ok = True
    status_code = 200
    content = b"x"
    headers = {}

    def __init__(self, data, status_code=200):
        self.data = data
        self.status_code = status_code
        self.ok = status_code == 200
        self.reason = "error"

    def json(self):
        return self.data

    def raise_for_status(self):
        pass


def make_match(
    champion, opponent, won, runes=GRASP, lane="TOP", queue=420, patch="15.24", remake=False,
):
    return {"info": {"queueId": queue, "gameVersion": f"{patch}.1.2", "gameDuration": 1800,
                     "gameCreation": 1766000000000, "participants": [
        {
            "puuid": "me", "teamId": 100, "teamPosition": lane,
            "championId": champion, "championName": NAMES[champion], "win": won,
            "gameEndedInEarlySurrender": remake, "riotIdGameName": "Tester",
            "perks": {
                "statPerks": {"offense": runes[6], "flex": runes[7], "defense": runes[8]},
                "styles": [
                    {"description": "primaryStyle", "style": 8400,
                     "selections": [{"perk": rune} for rune in runes[:4]]},
                    {"description": "subStyle", "style": 8300,
                     "selections": [{"perk": rune} for rune in runes[4:6]]},
                ],
            },
        },
        {"puuid": "x", "teamId": 200, "teamPosition": lane,
         "championId": opponent, "win": not won, "riotIdGameName": "HiddenPlayer"},
        {"puuid": "y", "teamId": 200, "teamPosition": "MIDDLE",
         "championId": AHRI, "win": not won},
    ]}}


KEY = "RGAPI-" + "0" * 30
SHOW_SCREENS = "SHOW_SCREENS" in os.environ
HISTORY = (
    [make_match(SION, DARIUS, False)] * 5
    + [make_match(SION, GAREN, True)] * 9
    + [make_match(GRAGAS, DARIUS, True)] * 4
    + [make_match(GRAGAS, GAREN, False)] * 4
    + [make_match(HEIMER, FIORA, False)]
    + [make_match(TEEMO, GAREN, True)]
)


class FakeRiot:
    """Stands in for requests.get."""

    def __init__(self, history):
        self.history = history
        self.urls = []
        self.errors = {}
        self.ranked = []
        self.masteries = []
        self.timelines = {}

    def __call__(self, url, **_kwargs):
        self.urls.append(url)
        for ending, status_code in self.errors.items():
            if url.endswith(ending):
                return FakeResponse({}, status_code)
        if url.endswith("versions.json"):
            return FakeResponse(["1.1.1"])
        if url.endswith("champion.json"):
            return FakeResponse({"data": {name: {
                "key": str(key), "id": name, "name": name, "version": "1", "title": "",
                "blurb": "", "info": {}, "image": {}, "tags": [], "partype": "", "stats": {},
            } for key, name in NAMES.items()}})
        if url.endswith("runesReforged.json"):
            return FakeResponse([{"slots": [{"runes": [
                {"id": 8437, "name": "Grasp of the Undying"},
                {"id": 8446, "name": "Demolish"},
                {"id": 8444, "name": "Second Wind"},
                {"id": 8451, "name": "Overgrowth"},
                {"id": 8345, "name": "Biscuit Delivery"},
                {"id": 8347, "name": "Cosmic Insight"},
                {"id": 8229, "name": "Arcane Comet"},
            ]}]}])
        if "/ids?" in url:
            start, count = (int(part.split("=")[1]) for part in url.split("?")[1].split("&"))
            ids = [f"M_{index}" for index in range(len(self.history))]
            return FakeResponse(ids[start:start + count])
        if "/by-riot-id/" in url:
            return FakeResponse({"puuid": "me", "gameName": "Tester", "tagLine": "EUW"})
        if "/summoners/" in url:
            return FakeResponse({"profileIconId": 1, "summonerLevel": 30})
        if "/champion-masteries/" in url:
            return FakeResponse(self.masteries)
        if "/entries/" in url:
            return FakeResponse(self.ranked)
        if url.endswith("/timeline"):
            timeline = self.timelines.get(int(url.split("_")[-1].split("/")[0]))
            return FakeResponse(timeline or {}, 200 if timeline else 404)
        return FakeResponse(self.history[int(url.rsplit("_", 1)[1])])


class FakeLeagueSession:
    """Stands in for the HTTP session of the real LCUClient and logs every call."""

    def __init__(self):
        self.calls = []
        self.phase = "ChampSelect"
        self.champ_select = {}

    def close(self):
        pass

    def request(self, method, url, **_kwargs):
        endpoint = "/" + url.split("/", 3)[3]
        self.calls.append((method, endpoint))
        return FakeResponse({
            "/lol-gameflow/v1/gameflow-phase": self.phase,
            "/lol-summoner/v1/current-summoner": {"puuid": "me"},
            "/lol-champ-select/v1/session": self.champ_select,
            "/lol-champ-select/v1/pickable-champion-ids": list(NAMES),
            "/lol-champ-select/v1/bannable-champion-ids": list(NAMES),
        }[endpoint])


def champ_select(ban_done=True, pick_done=False, champion=0, enemies=(), lane="top", **extra):
    return {
        "localPlayerCellId": 0,
        "myTeam": [
            {"cellId": 0, "assignedPosition": lane, "championId": champion},
            {"cellId": 1, "assignedPosition": "middle", "championId": 0,
             "gameName": "HiddenPlayer", **extra},
        ],
        "theirTeam": list(enemies),
        "bans": {"myTeamBans": [], "theirTeamBans": []},
        "actions": [
            [{"id": 1, "actorCellId": 0, "type": "ban", "completed": ban_done,
              "isInProgress": not ban_done}],
            [{"id": 2, "actorCellId": 0, "type": "pick", "completed": pick_done,
              "isInProgress": ban_done and not pick_done}],
        ],
    }


class ChampSelectCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        lockfile = Path(folder.name) / "lockfile"
        lockfile.write_text("LeagueClient:1:2999:pass:https", encoding="utf-8")
        self.client = LCUClient(lockfile)
        self.league = self.client.session = FakeLeagueSession()
        self.user = User("euw1", "Tester", "EUW", 1, 30)
        self.user.set_puuid("me")
        self.use_history(HISTORY)

    def use_history(self, history):
        self.riot = FakeRiot(history)
        patcher = patch("lol_picker.models.Api_Request.requests.get", self.riot)
        patcher.start()
        self.addCleanup(patcher.stop)
        folder = tempfile.mkdtemp(prefix="lol_picker_history_")
        self.path = Path(folder) / "history.sqlite3"
        self.api = self.new_api()
        self.api.sync_history(self.user, 500)

    def new_api(self):
        """A fresh start of the app with the same saved history."""
        api = Api_Requests(history_path=self.path)
        api.api_key = KEY
        api._limiter = RateLimiter(sleep=lambda seconds: None, clock=iter(range(0, 10**9, 60)).__next__)
        self.addCleanup(lambda: api.history.close())
        return api

    def suggest(self, session, settings=None):
        self.league.champ_select = session
        return build_suggestions(self.user, self.api, settings or {}, self.client)


def rows(suggestions):
    """Flatten a column to [(champion, "wins/games context" or text, ...)]."""
    return [
        (item.champion, *(
            entry if isinstance(entry, str) else f"{entry.wins}/{entry.games} {entry.context}"
            for entry in item.evidence
        ))
        for item in suggestions
    ]


class SuggestionTests(ChampSelectCase):
    def test_unknown_opponent_uses_general_win_rate_and_says_so(self):
        result = self.suggest(champ_select())
        self.assertIn("opponent not known yet", result.title)
        self.assertEqual(rows(result.picks)[0], ("Sion", "9/14 in Top"))
        self.assertIn(("Teemo", "1/1 in Top"), rows(result.picks))
        self.assertEqual(len(result.picks), 3)

    def test_picks_change_when_the_lane_opponent_appears(self):
        result = self.suggest(champ_select(
            enemies=[{"assignedPosition": "top", "championId": DARIUS}],
        ))
        self.assertEqual(result.title, "Top vs Darius")
        self.assertEqual(rows(result.picks)[0], ("Gragas", "4/4 vs Darius", "4/8 in Top"))
        self.assertIn(("Teemo", "No games vs Darius", "1/1 in Top"), rows(result.picks))

    def test_blank_enemy_lane_gives_a_guess_that_is_labelled(self):
        result = self.suggest(champ_select(enemies=[
            {"assignedPosition": "", "championId": AHRI},
            {"assignedPosition": "", "championId": DARIUS},
        ]))
        self.assertIn("Top vs Darius (likely", result.title)

    def test_two_possible_opponents_are_not_guessed(self):
        result = self.suggest(champ_select(enemies=[
            {"assignedPosition": "", "championId": GAREN},
            {"assignedPosition": "", "championId": DARIUS},
        ]))
        self.assertIn("general win rate", result.title)

    def test_ban_phase_shows_the_three_columns(self):
        result = self.suggest(champ_select(ban_done=False))
        self.assertEqual(rows(result.bans)[0], ("Darius", "4/9 vs Darius"))
        self.assertIn(("Fiora", "0/1 vs Fiora"), rows(result.bans))
        self.assertNotIn("Garen", [item.champion for item in result.bans])
        self.assertEqual(len(result.picks), 3)
        self.assertEqual(len(result.runes), 3)
        self.assertEqual(self.suggest(champ_select()).bans, ())

    def test_ban_is_not_suggested_if_a_teammate_wants_the_champion(self):
        result = self.suggest(champ_select(ban_done=False, championPickIntent=DARIUS))
        self.assertNotIn("Darius", [item.champion for item in result.bans])

    def test_ban_list_completes_missing_history(self):
        settings = {"ban_priority": {"TOP": [{"champion_id": AHRI, "name": "Ahri"}]}}
        result = self.suggest(champ_select(ban_done=False), settings)
        self.assertEqual(rows(result.bans)[2], ("Ahri", "From your ban list"))

    def test_runes_follow_the_picks_the_hover_and_the_locked_champion(self):
        result = self.suggest(champ_select())
        self.assertEqual(
            [item.champion for item in result.runes], [item.champion for item in result.picks],
        )
        self.assertEqual(result.runes[0].rune_groups[0][0], "Grasp of the Undying")
        self.assertIn("Adaptive Force", result.runes[0].rune_groups[2])

        hovering = self.suggest(champ_select(champion=HEIMER))
        self.assertEqual(hovering.runes[0].champion, "Heimerdinger")
        self.assertEqual(len(hovering.runes), 3)

        locked = self.suggest(champ_select(pick_done=True, champion=HEIMER))
        self.assertEqual([item.champion for item in locked.runes], ["Heimerdinger"])
        self.assertEqual((locked.bans, locked.picks), ((), ()))

    def test_saved_rune_page_is_labelled(self):
        page = {"primaryStyleId": 8200, "subStyleId": 8300, "selectedPerkIds": COMET}
        sion = self.suggest(champ_select(), {"runes": {str(SION): page}}).runes[0]
        self.assertEqual(sion.evidence, ("Your saved page",))
        self.assertEqual(sion.rune_groups[0][0], "Arcane Comet")

    def test_no_history_and_no_lane_are_handled(self):
        self.assertEqual(self.suggest(champ_select(lane="")).picks[0].champion, "Sion")
        self.use_history([])
        result = self.suggest(champ_select(ban_done=False))
        self.assertIn("Not enough lost games", result.ban_note)
        self.assertIn("No available champion", result.pick_note)
        self.assertIn("0 of 0 saved games", result.basis)

    def test_player_names_are_never_shown(self):
        for ban_done in (True, False):
            self.assertNotIn("HiddenPlayer", str(self.suggest(champ_select(ban_done=ban_done))))


class HistoryTests(ChampSelectCase):
    def downloads(self):
        return [url for url in self.riot.urls if "/matches/M_" in url]

    def test_matches_accumulate_and_are_downloaded_once(self):
        self.assertEqual(len(self.downloads()), len(HISTORY))
        restarted = self.new_api()
        self.assertEqual(len(restarted.match_records(self.user)), len(HISTORY))
        restarted.sync_history(self.user, 500)
        self.assertEqual(len(self.downloads()), len(HISTORY))
        # Matches that Riot no longer lists stay counted.
        self.riot.history = []
        restarted.sync_history(self.user, 500)
        self.assertEqual(len(restarted.match_records(self.user)), len(HISTORY))

    def test_more_than_one_page_is_downloaded(self):
        self.use_history([make_match(SION, GAREN, True)] * 230)
        self.assertEqual(len(self.api.match_records(self.user)), 230)

    def test_other_players_and_the_key_are_not_saved(self):
        save_account(self.user)
        content = self.path.read_bytes() + account_path().read_bytes()
        for secret in (b"HiddenPlayer", b"RGAPI", b'"x"', b'"y"'):
            self.assertNotIn(secret, content)
        self.assertEqual(
            set(json.loads(account_path().read_text(encoding="utf-8"))),
            {"region", "name", "tag"},
        )

    def test_a_failed_match_does_not_block_the_others(self):
        self.use_history([])
        self.riot.history = HISTORY
        self.riot.errors = {"M_0": 503, "M_1": 404}
        self.api.sync_history(self.user, 500)
        self.assertEqual(len(self.api.match_records(self.user)), len(HISTORY) - 2)
        self.riot.errors = {}
        self.api.sync_history(self.user, 500)  # M_1 does not exist, so only M_0 is retried.
        self.assertEqual(len(self.api.match_records(self.user)), len(HISTORY) - 1)

    def test_expired_key_pauses_the_download_and_says_why(self):
        self.riot.errors = {"count=100": 403}
        sync = HistorySync(self.api, self.user)
        sync._wake.wait = lambda _seconds: sync.stop()
        sync.run()
        self.assertIn("Development keys expire", sync.error)
        self.assertIn("paused", sync.status_text())

    def test_unusable_file_falls_back_to_memory(self):
        folder = tempfile.mkdtemp(prefix="lol_picker_broken_")
        path = Path(folder) / "history.sqlite3"
        path.write_bytes(b"this is not a database" * 100)
        store = HistoryStore(path)
        self.addCleanup(store.close)
        self.assertIn("cannot be saved", store.warning)
        store.add("me", "M", compact_match(HISTORY[0], "me"))
        self.assertEqual(len(store.records("me")), 1)

    def test_filters_by_queue_and_patch(self):
        self.use_history(
            [make_match(SION, DARIUS, True, queue=420, patch="15.24")] * 2
            + [make_match(SION, DARIUS, False, queue=400, patch="15.9")] * 3
            + [make_match(SION, DARIUS, False, queue=440, patch="15.23")]
            + [make_match(SION, DARIUS, False, queue=420, remake=True)]
            + [make_match(SION, DARIUS, False, queue=450, lane="")]
        )
        records = self.api.match_records(self.user)
        for settings, expected in (
            ({}, 6),
            ({"queue_filter": "ranked"}, 3),
            ({"queue_filter": "normal"}, 3),
            ({"queue_filter": "solo"}, 2),
            ({"patch_filter": "latest"}, 2),
            ({"queue_filter": "flex", "patch_filter": "latest"}, 1),
            ({"queue_filter": "nonsense"}, 6),
        ):
            with self.subTest(settings):
                self.assertEqual(len(filter_records(records, settings)[0]), expected)
        result = self.suggest(champ_select(), {"queue_filter": "solo"})
        self.assertEqual(rows(result.picks), [("Sion", "2/2 in Top")])
        self.assertIn("2 of 8 saved games: Solo/Duo", result.basis)

    def test_rate_limiter_stays_under_riots_limits(self):
        for background, most in ((False, 95), (True, 66)):
            now, calls = [0.0], []

            def sleep(seconds):
                now[0] += seconds

            limiter = RateLimiter(clock=lambda: now[0], sleep=sleep)
            for _ in range(400):
                limiter.acquire(background)
                calls.append(now[0])
            for start in calls:
                self.assertLessEqual(sum(start <= call < start + 1 for call in calls), 18)
                self.assertLessEqual(sum(start <= call < start + 120 for call in calls), most)


class AccountTests(ChampSelectCase):
    def setUp(self):
        super().setUp()
        account_path().unlink(missing_ok=True)
        for name, value in (
            ("menu.api", self.api), ("menu.console", Console(quiet=True)), ("lol_picker.tui.msvcrt", None),
        ):
            patcher = patch(name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_account_is_remembered(self):
        self.assertIsNone(menu.sign_in_remembered_account())
        menu.sign_in("euw1", "Tester", "EUW")
        self.assertEqual(load_account(), ("euw1", "Tester", "EUW"))
        with patch("builtins.input", side_effect=AssertionError("must not ask")):
            self.assertEqual(menu.sign_in_remembered_account().name, "Tester")

    def test_failed_sign_in_can_be_retried_or_replaced(self):
        save_account(self.user)
        self.riot.errors = {"/EUW": 403}

        def renew():
            self.riot.errors = {}

        with patch("builtins.input", return_value=""), patch.object(
            self.api, "reload_api_key", side_effect=renew
        ):
            self.assertEqual(menu.sign_in_remembered_account().name, "Tester")
        self.riot.errors = {"/EUW": 403}
        with patch("builtins.input", side_effect=["2", ""]):
            self.assertIsNone(menu.sign_in_remembered_account())

    def test_broken_account_file_is_ignored(self):
        for content in ("{", "[]", '{"region": "euw1"}', '{"region":"euw1","name":"","tag":"x"}'):
            account_path().parent.mkdir(parents=True, exist_ok=True)
            account_path().write_text(content, encoding="utf-8")
            self.assertIsNone(load_account())

    def test_menu_runs_changes_account_and_exits(self):
        with patch("builtins.input", side_effect=["2", "0", "3", "0", "4", "6"]), patch(
            "menu._read_friends", return_value=("Connected", [])
        ):
            self.assertTrue(menu.main_menu(self.user))
        with patch("builtins.input", side_effect=["0"]), patch(
            "menu._read_friends", return_value=("Connected", [])
        ):
            self.assertFalse(menu.main_menu(self.user))


class RankingTests(unittest.TestCase):
    def test_one_lucky_game_does_not_beat_a_solid_record(self):
        stats = {
            1: {"winrate": 1.0, "games": 1},
            2: {"winrate": 0.65, "games": 20},
        }
        self.assertEqual(rank_champions([], [], {1, 2}, stats), [2, 1])

        def page(runes, winrate, games):
            return {
                "template": {"primaryStyleId": 1, "subStyleId": 2, "selectedPerkIds": runes},
                "winrate": winrate, "games": games,
            }

        history = {7: {"runes": {"general": [page(COMET, 1.0, 1), page(GRASP, 0.65, 20)]}}}
        template, record = recommend_runes({}, 7, history)
        self.assertEqual(template["selectedPerkIds"], GRASP)
        self.assertEqual(record["games"], 20)

    def test_one_lost_game_does_not_beat_a_long_bad_record(self):
        stats = {
            1: {"winrate": 0.0, "games": 1},
            2: {"winrate": 0.2, "games": 10},
            3: {"winrate": 0.9, "games": 10},
        }
        self.assertEqual(rank_bans(stats, set(), {1, 2, 3}), [2, 1])


class NeverActsTests(ChampSelectCase):
    def test_a_whole_champion_select_only_reads_even_with_old_automation_on(self):
        darius = [{"assignedPosition": "top", "championId": DARIUS}]
        steps = iter([
            ("ReadyCheck", {}),
            ("ReadyCheck", {}),
            ("ChampSelect", champ_select(ban_done=False)),
            ("ChampSelect", champ_select()),
            ("ChampSelect", champ_select(enemies=darius)),
            ("ChampSelect", champ_select(pick_done=True, champion=SION, enemies=darius)),
            ("Lobby", {}),
        ])
        shown, reports, errors, synced = [], [], [], []

        def advance(_seconds=0):
            try:
                self.league.phase, self.league.champ_select = next(steps)
            except StopIteration:
                raise KeyboardInterrupt from None

        advance()
        with patch("lol_picker.live_mode.SUGGESTION_POLL_INTERVAL", 0):
            run_live_mode(
                self.user, self.api, dict(OLD_AUTOMATION), client=self.client,
                report=reports.append, report_error=errors.append, sleep=advance,
                report_suggestions=shown.append,
                request_sync=lambda: synced.append(True),
            )

        self.assertEqual(errors, [])
        self.assertEqual({method for method, _ in self.league.calls}, {"GET"})
        self.assertIn("Match found. Accept it in the League client.", reports)
        self.assertEqual(
            [item and item.title for item in shown],
            [
                "Top, opponent not known yet: general win rate",
                "Top, opponent not known yet: general win rate",
                "Top vs Darius", "Top: Sion", None,
            ],
        )
        self.assertTrue(shown[0].bans)
        self.assertEqual(synced, [True])

    def test_client_refuses_anything_but_reading(self):
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            with self.assertRaises(LCUClientError):
                self.client.request(method, "/lol-matchmaking/v1/ready-check/accept")
        self.assertEqual(self.league.calls, [])

    def test_settings_offer_no_automation(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            path.write_text(json.dumps(OLD_AUTOMATION), encoding="utf-8")
            settings = load_settings(path)
        with patch("lol_picker.settings_menu.load_settings", return_value=settings), patch(
            "lol_picker.settings_menu.save_settings"
        ), patch("lol_picker.tui.msvcrt", None), patch("builtins.input", side_effect=["2", "6", "7", "9", "0"]):
            console = Console(width=100, height=30, record=True, file=open(os.devnull, "w", encoding="utf-8"))
            self.addCleanup(console.file.close)
            settings_menu(None, tui.Display(console))
        text = console.export_text().casefold()
        self.assertIn("general win rate", text)
        for word in ("auto", "replac", "accept"):
            self.assertNotIn(word, text)
        self.assertEqual(settings["selection_mode"], "general")
        self.assertEqual(settings["queue_filter"], "ranked")
        self.assertEqual(settings["patch_filter"], "latest")


UP, DOWN, LEFT, RIGHT = "\xe0H", "\xe0P", "\xe0K", "\xe0M"
ESC, ENTER = "\x1b", "\r"


class FakeKeyboard:
    """Stands in for msvcrt. A number in ``keys`` waits that many seconds, and a
    function runs and holds the keyboard until it returns something true."""

    def __init__(self, *keys):
        self.keys = []
        for key in keys:
            self.keys += list(key) if isinstance(key, str) else [key]
        self.checks = 0
        self.wait_until = 0
        self.give_up = 0

    def kbhit(self):
        self.checks += 1
        if self.checks % 3 or time.monotonic() < self.wait_until:
            return False
        if not self.keys:
            raise AssertionError("The app still waits for a key")
        if callable(self.keys[0]):
            self.give_up = self.give_up or time.monotonic() + 8
            if self.keys[0]():
                self.keys.pop(0)
                self.give_up = 0
            elif time.monotonic() > self.give_up:
                raise AssertionError(f"Did not happen; {len(self.keys)} keys left")
            return False
        if not isinstance(self.keys[0], str):
            self.wait_until = time.monotonic() + self.keys.pop(0)
            return False
        return True

    def getwch(self):
        return self.keys.pop(0)


class InteractiveCase(ChampSelectCase):
    def setUp(self):
        super().setUp()
        settings_file = account_path().with_name("live_settings.json")
        settings_file.unlink(missing_ok=True)
        self.addCleanup(lambda: settings_file.unlink(missing_ok=True))
        self.league.phase = "Lobby"
        sink = open(os.devnull, "w", encoding="utf-8")
        self.addCleanup(sink.close)
        self.console = Console(width=100, height=30, force_terminal=True, file=sink)
        self.drawn = []
        draw = menu._champ_select_layout

        def record(suggestions, *args):
            self.drawn.append(suggestions)
            return draw(suggestions, *args)

        self.shown = []
        show = tui.Display.show

        def record_show(display, renderable):
            self.shown.append(renderable)
            show(display, renderable)

        for patcher in (
            patch("menu._champ_select_layout", record),
            patch.object(tui.Display, "show", record_show),
            patch("menu.console", self.console),
            patch("menu.api", self.api),
            patch("menu.LCUClient", return_value=self.client),
            patch("lol_picker.live_mode.LCUClient", return_value=self.client),
            patch("lol_picker.client_watcher.LCUClient", return_value=self.client),
            patch("lol_picker.settings_menu.LCUClient", return_value=self.client),
            patch.object(ClientWatcher, "POLL_SECONDS", 0.05),
            patch.object(self.client, "friends", return_value=[]),
            patch.object(tui, "keyboard", tui.Keyboard()),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def screen(self):
        """Return the text of what is on screen now."""
        with open(os.devnull, "w", encoding="utf-8") as sink:
            console = Console(width=100, height=30, record=True, file=sink)
            console.print(self.shown[-1])
            return console.export_text()

    def play(self, *keys):
        with patch("lol_picker.tui.msvcrt", FakeKeyboard(*keys)):
            return menu.main_menu(self.user)

    def start_champ_select(self):
        self.league.champ_select = champ_select(ban_done=False)
        self.league.phase = "ChampSelect"
        return True

    def end_champ_select(self):
        self.league.phase = "Lobby"
        return True

    def sees(self, text):
        return lambda: text in self.screen()


class InteractiveTests(InteractiveCase):
    def test_arrows_and_enter(self):
        # Down to My champions, wrap up to Exit, and up again to Change account.
        self.assertTrue(self.play(
            DOWN, ENTER, self.sees("Sort: < Win rate"), ESC, self.sees("> 2. My champions"),
            UP, UP, UP, ENTER,
        ))
        self.assertFalse(self.play(UP, ENTER))

    def test_numbers_work_with_and_without_enter(self):
        # The old habit of ENTER after the number must not choose anything in Settings.
        self.assertFalse(self.play("5\r", self.sees("(x) Win rate"), "0", "0"))
        self.assertFalse(self.play("2", ESC, "4\r", "0"))
        self.assertTrue(self.play("6\r"))

    def test_settings_change_at_once_and_stay_open(self):
        self.play(
            "52", self.sees("(x) General"), DOWN, DOWN, DOWN, DOWN, RIGHT,
            self.sees("Queue: < Ranked"), LEFT, LEFT, self.sees("Queue: < Normal"), ESC, "0",
        )
        self.assertEqual(load_settings()["selection_mode"], "general")
        self.assertEqual(load_settings()["queue_filter"], "normal")

    def test_priorities_are_found_by_typing(self):
        self.play(
            "5", "3", "1", "dar\r", self.sees("Added Darius"), "gar", self.sees("1. Garen"), "1",
            self.sees("Darius > Garen"), "dar\r", self.sees("Removed Darius"), "zzz",
            self.sees("No champion has"), ESC, self.sees("8 champions"), ESC,
            self.sees("Top: Garen"), "m", "0",
        )
        self.assertEqual(
            load_settings()["champion_priority"], {"TOP": [{"champion_id": GAREN, "name": "Garen"}]},
        )

    def test_rune_page_is_saved_with_the_client_closed_or_open(self):
        page = {"name": "My page", "primaryStyleId": 8400, "subStyleId": 8300,
                "selectedPerkIds": GRASP}
        with patch.object(
            self.client, "rune_pages",
            side_effect=[LCUClientError("closed"), [page] * 12],
        ):
            self.play(
                "54", "sion\r", self.sees("Error: closed"), "sion\r",
                self.sees("12. My page (Resolve + Inspiration)"), ENTER,
                self.sees("[saved page]"), ESC, self.sees("1 saved"), "00",
            )
        self.assertEqual(load_settings()["runes"][str(SION)]["selectedPerkIds"], GRASP)

    def test_champion_select_opens_by_itself_once(self):
        self.assertTrue(self.play(
            self.start_champ_select, lambda: self.drawn, 1.1, ESC,
            self.sees("1. Live game (pick now)"), 0.5, "2", self.sees("My champions"),
            # A later champion select opens again.
            lambda: self.drawn.clear() or True, self.end_champ_select, 0.3,
            self.start_champ_select, lambda: self.drawn, 1.1, "m", ESC, "6",
        ))
        self.assertEqual(self.drawn[0].bans[0].champion, "Darius")
        self.assertEqual({method for method, _ in self.league.calls}, {"GET"})

    def test_champion_select_opened_by_hand_does_not_open_again(self):
        with patch.object(ClientWatcher, "POLL_SECONDS", 60):  # The watcher is late.
            self.assertFalse(self.play(
                1, self.start_champ_select, "1", lambda: self.drawn, ESC,
                self.sees("pick now"), 0.3, "0",
            ))

    def test_champion_select_returns_to_the_same_place_in_settings(self):
        self.play(
            "531", "gar\r", self.sees("Added Garen"), "da", self.sees("Search: da"),
            self.start_champ_select, "m", lambda: self.drawn, 1.1, "m",
            self.sees("Search: da"), "r\r", self.sees("Garen > Darius"), ESC, ESC, ESC, "0",
        )
        self.assertEqual(len(load_settings()["champion_priority"]["TOP"]), 2)

    def test_another_account_in_the_client_opens_nothing(self):
        self.user.set_puuid("someone else")
        self.start_champ_select()
        self.assertFalse(self.play(0.5, "0"))
        self.assertEqual(self.drawn, [])

    def test_a_connection_hiccup_is_not_a_new_champion_select(self):
        self.start_champ_select()
        watcher = ClientWatcher(self.user)
        watcher.check()
        self.assertTrue(watcher.pending())
        watcher.mark_seen()
        with patch.object(self.client, "gameflow_phase", side_effect=LCUClientError("x")):
            watcher.check()
        self.assertFalse(watcher.in_champ_select())
        watcher.check()
        self.assertTrue(watcher.in_champ_select())
        self.assertFalse(watcher.pending())


class SearchTests(unittest.TestCase):
    def test_search_ignores_punctuation_and_prefers_the_start(self):
        champions = [
            (number, {"display_name": shown, "name": name}) for number, (shown, name) in enumerate([
                ("Aurelion Sol", "AurelionSol"), ("Dr. Mundo", "DrMundo"), ("Kai'Sa", "Kaisa"),
                ("Solo", "Solo"), ("Wukong", "MonkeyKing"),
            ])
        ]

        def found(query):
            return [details["display_name"] for _, details in search_champions(champions, query)]

        self.assertEqual(found("sol"), ["Solo", "Aurelion Sol"])
        self.assertEqual(found("KAIS"), ["Kai'Sa"])
        self.assertEqual(found("dr m"), ["Dr. Mundo"])
        self.assertEqual(found("monkey"), ["Wukong"])
        self.assertEqual(len(found("")), 5)


class ScreenTests(ChampSelectCase):
    SIZES = ((60, 24), (80, 24), (100, 30), (120, 30), (160, 45))

    def draw(self, width, height, build):
        with open(os.devnull, "w", encoding="utf-8") as sink:
            console = Console(width=width, height=height, record=True, file=sink)
            with patch("menu.console", console):
                console.print(build())
            if "SCREENS_SVG" in os.environ:
                name = f"{self.id().rsplit('.', 1)[1]}_{width}x{height}_{len(os.listdir(os.environ['SCREENS_SVG']))}"
                console.save_svg(
                    f"{os.environ['SCREENS_SVG']}/{name}.svg", title="LoL Picker", clear=False,
                )
            output = console.export_text()
        if SHOW_SCREENS:
            print(f"--- {width}x{height}\n{output}")
        self.assertLessEqual(len(output.rstrip("\n").split("\n")), height)
        self.assertNotRegex(output, r"\(\d+ x \d+\)")  # Shown by Rich in an empty area.
        return output

    def test_champion_select_fits_with_the_longest_names(self):
        # Heimerdinger as opponent makes the longest evidence lines.
        self.use_history(
            [make_match(SION, HEIMER, True)] * 13 + [make_match(SION, HEIMER, False)] * 12
            + [make_match(GRAGAS, HEIMER, True, COMET)] * 7 + [make_match(GRAGAS, GAREN, False)] * 4
            + [make_match(TEEMO, DARIUS, False)] * 6 + [make_match(TEEMO, HEIMER, True)] * 2
            + [make_match(TEEMO, FIORA, False)] * 2
        )
        enemy = [{"assignedPosition": "", "championId": HEIMER}]
        for width, height in self.SIZES:
            for ban_done in (False, True):
                with self.subTest(size=(width, height), ban_done=ban_done):
                    result = self.suggest(champ_select(ban_done=ban_done, enemies=enemy))
                    output = self.draw(width, height, lambda: menu._live_game_layout(
                        self.user, default_settings(), ["Client status: ChampSelect"],
                        None, [], "Press M", result, "36 games saved",
                    ))
                    for item in result.bans + result.picks:
                        self.assertIn(item.champion, output)
                    self.assertIn("3. ", output)
                    self.assertRegex(output, "13/25|Won 13 of 25")
                    self.assertIn("under 10", output)
                    self.assertIn("You decide", output)
                    if width >= 72:
                        self.assertEqual(
                            sum(output.count(f"│ {item.champion}") for item in result.runes), 3,
                        )

    def test_locked_champion_shows_the_whole_page(self):
        result = self.suggest(champ_select(pick_done=True, champion=SION))
        for width, height in self.SIZES:
            output = self.draw(width, height, lambda: menu._live_game_layout(
                self.user, default_settings(), [], None, [], "Press M", result,
            ))
            for word in ("Grasp", "Cosmic", "Scaling"):
                self.assertIn(word, output)

    def test_menu_keeps_friends_and_drops_the_technical_lines(self):
        panels = build_dashboard_panels(
            self.api.match_records(self.user), default_settings(), NAMES, "mastery",
        )
        for width, height in self.SIZES:
            for panel in panels[:2]:
                output = self.draw(width, height, lambda: menu._main_layout(
                    panel, ["Friend#EUW"], [], self.user, history_status="24 games saved",
                ))
                self.assertIn("Friend#EUW", output)
                self.assertIn("6. Change account", output)
                self.assertIn("24 games saved"[:8], output)
                for word in ("Python", "Console:", "Monthly", "Errors", "Priorities"):
                    self.assertNotIn(word, output)
            if width >= 80:
                output = self.draw(width, height, lambda: menu._main_layout(
                    panels[0], [], [], self.user,
                ))
                self.assertIn("Best", output)
                self.assertIn("10/14", output)
                self.assertIn("Worst", output)

    def test_errors_appear_only_when_there_are_some(self):
        for width, height in self.SIZES:
            output = self.draw(width, height, lambda: menu._main_layout(
                "stats", ["Friend#EUW"], ["Something failed"], self.user,
            ))
            for text in ("Errors (1)", "Something failed", "Friend#EUW", "0. Exit"):
                self.assertIn(text, output)

    def test_matchups_use_the_free_space(self):
        self.use_history([
            make_match(SION, rival, won) for won in (True, False)
            for rival in (GAREN, DARIUS, FIORA, TEEMO, GRAGAS, HEIMER, AHRI)
        ])
        panel = build_dashboard_panels(
            self.api.match_records(self.user), default_settings(), NAMES, "mastery",
        )[0]
        tall = self.draw(120, 40, lambda: menu._main_layout(panel, [], [], self.user))
        self.assertEqual(tall.count("1/2"), 7)

    def test_first_pick_stands_out_and_the_ban_column_shrinks(self):
        for width, height in self.SIZES[1:]:
            size = {}
            for ban_done in (False, True):
                result = self.suggest(champ_select(ban_done=ban_done))
                output = self.draw(width, height, lambda: menu._live_game_layout(
                    self.user, default_settings(), [], None, [], "ESC", result,
                ))
                self.assertRegex(output, r"1\. Sion +BEST")
                top = next(text for text in output.splitlines() if " Bans " in text)
                size[ban_done] = re.search("[╮┐]", top).start()
            self.assertLess(size[True], size[False])

    def test_reliability_uses_marks_and_no_red(self):
        self.assertEqual(len({level[1] for level in RELIABILITY}), 3)
        self.assertFalse([level for level in RELIABILITY if "red" in level[2]])

    def test_region_list_fits_and_accepts_two_digits(self):
        for width, height in self.SIZES:
            for keys, expected in ((["16", ""], 15), (["0", ""], None), (["2", "", ], 1)):
                screens = []
                with open(os.devnull, "w", encoding="utf-8") as sink, patch(
                    "menu.console", Console(width=width, height=height, file=sink)
                ), patch("lol_picker.tui.msvcrt", None), patch("builtins.input", side_effect=keys), patch.object(
                    tui.Display, "show", lambda _display, item: screens.append(item)
                ):
                    chosen = menu._choose_from_list("Sign in", "Region", menu.REGIONS, "Exit")
                self.assertEqual(chosen, expected)
                output = self.draw(width, height, lambda: screens[-1])
                self.assertIn({15: "> 16. vn2", None: "> 0. Exit", 1: "> 2. eun1"}[expected], output)

    def test_settings_fit(self):
        with patch("lol_picker.tui.msvcrt", None), patch("lol_picker.settings_menu.save_settings"):
            for width, height in self.SIZES:
                with open(os.devnull, "w", encoding="utf-8") as sink:
                    console = Console(width=width, height=height, record=True, file=sink)
                    display = tui.Display(console)
                    settings = default_settings()
                    settings["champion_priority"]["TOP"] = [{"champion_id": GAREN, "name": "Garen"}]
                    screens = []
                    show = display.show
                    display.show = lambda item: (screens.append(item), show(item))
                    with patch("builtins.input", side_effect=["3", "1", "ga", "0", "0", "0"]):
                        SettingsScreens(self.api, display, settings).main()
                for screen, text in zip(screens, (
                    "Return to main menu", "Support: none yet", "Garen  [1]", "Search: ga",
                )):
                    self.assertIn(text, self.draw(width, height, lambda: screen))

    def test_during_a_match_only_the_players_own_line_is_shown(self):
        class Session:
            trust_env = True

            def get(self, *_args, **_kwargs):
                return FakeResponse({
                    "activePlayer": {"summonerName": "Tester", "level": 7, "currentGold": 900.5},
                    "allPlayers": [
                        {"summonerName": "Tester", "championName": "Sion", "team": "ORDER",
                         "scores": {"kills": 1, "deaths": 2, "assists": 3, "creepScore": 80}},
                        {"summonerName": "HiddenPlayer", "championName": "Darius",
                         "team": "CHAOS"},
                    ],
                    "gameData": {"gameTime": 754},
                })

        text = format_live_game_snapshot(LiveClientDataClient(Session()).live_game_snapshot())
        self.assertIn("KDA 1/2/3 | CS 80 | Gold 900", text)
        for width, height in self.SIZES:
            for match in (text, None):
                output = self.draw(width, height, lambda: menu._live_game_layout(
                    self.user, default_settings(), ["Client status: InProgress"], match, [],
                    "Press M", None, "24 games saved",
                ))
                self.assertIn("Sion, level 7" if match else "Bans, picks", output)
                for word in ("Darius", "HiddenPlayer", "ALLIES"):
                    self.assertNotIn(word, output)


if __name__ == "__main__":
    unittest.main()
