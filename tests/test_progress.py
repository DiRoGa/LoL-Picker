"""My champions, Ranked progress, tips and lane phases, all with made-up games."""

import os
import re
import sqlite3
import tempfile
import json
import unittest
import unittest.mock
from pathlib import Path

from rich.console import Console

from test_suggestions import (
    AHRI, DARIUS, DOWN, ENTER, ESC, FIORA, GAREN, GRAGAS, GRASP, HEIMER, LEFT, NAMES, RIGHT, SION,
    TEEMO, UP, ChampSelectCase, InteractiveCase, ScreenTests, champ_select, make_match,
)

import menu
from lol_picker import tui
from lol_picker.dashboard import MatchupsPanel, tip_pages
from lol_picker.history import HistoryStore, HistorySync, compact_match, record_side
from lol_picker.live_settings import default_settings
from lol_picker.player_stats import (
    ChampionStats, champion_stats, ladder_points, ranked_splits, sort_champions, streak,
)
from lol_picker.stats_screens import (
    ChampionsScreen, RankedScreen, lp_chart,
)
from lol_picker.tips import champ_select_tips, general_tips

LANES = ("TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY")
START = 1_766_000_000_000
SIZES = ScreenTests.SIZES
del ScreenTests  # Otherwise its tests would run again from this file.


def full_match(champion=SION, rival=DARIUS, won=True, number=0, red=False, minutes=30,
               deaths=4, cs=180, **options):
    """A match with ten players. A higher number is a later game, one a day."""
    match = make_match(champion, rival, won, **options)
    info = match["info"]
    info["gameDuration"] = minutes * 60
    info["gameCreation"] = START + number * 86_400_000
    me = info["participants"][0]
    me.update(kills=5, deaths=deaths, assists=6, totalMinionsKilled=cs, teamId=200 if red else 100)
    lane = me["teamPosition"]
    teams = []
    for team in (100, 200):
        for index, position in enumerate(LANES):
            teams.append({
                "puuid": f"p{team}{index}", "teamId": team, "teamPosition": position,
                "championId": 200 + index, "win": won == (team == me["teamId"]), "kills": 3,
            })
    mine = LANES.index(lane) + (5 if red else 0)
    other = LANES.index(lane) + (0 if red else 5)
    teams[mine] = me
    teams[other]["championId"] = rival
    info["participants"] = teams
    return match


def timeline(player=1, kills=(), wards=(), gold=(5000, 5600), rival=6):
    """``kills`` holds (minute, victim, killer, assistants)."""
    events = [
        {"type": "CHAMPION_KILL", "timestamp": int(minute * 60000), "victimId": victim,
         "killerId": killer, "assistingParticipantIds": list(helpers)}
        for minute, victim, killer, helpers in kills
    ] + [
        {"type": "WARD_PLACED", "timestamp": int(minute * 60000), "creatorId": player,
         "wardType": kind}
        for minute, kind in wards
    ]
    frames = [{"timestamp": 0, "events": events, "participantFrames": {}}]
    frames.append({"timestamp": 14 * 60000 + 120, "events": [], "participantFrames": {
        str(player): {"totalGold": gold[0]}, str(rival): {"totalGold": gold[1]},
    }})
    return {"info": {"frames": frames, "participants": [
        {"participantId": number, "puuid": "me" if number == player else f"p{number}"}
        for number in range(1, 11)
    ]}}


def record(number=0, lane_phase=None, **options):
    saved = compact_match(full_match(number=number, **options), "me")
    saved["timeline"] = lane_phase
    return saved


def phase(deaths=0, jungle=0, wards=5, gold=0):
    return {"deaths": deaths, "jungle_deaths": jungle, "wards": wards, "gold_diff": gold}


def newest_first(records):
    return sorted(records, key=lambda item: -item["game_creation"])


class LanePhaseTests(ChampSelectCase):
    def sync(self, matches, timelines):
        self.use_history(matches)
        self.riot.timelines = timelines
        self.api.sync_timelines(self.user, 100)
        return self.api.match_records(self.user)

    def test_deaths_wards_and_gold_before_fourteen_minutes(self):
        kills = [
            (3, 1, 7, ()),      # The enemy jungler killed the player.
            (6, 1, 6, (7,)),    # The enemy jungler helped.
            (9, 1, 6, ()),      # Only the rival.
            (10, 1, 0, ()),     # A tower.
            (15, 1, 7, ()),     # After the lane phase.
            (5, 2, 7, ()),      # Someone else died.
        ]
        wards = [(2, "YELLOW_TRINKET"), (4, "CONTROL_WARD"), (5, "UNDEFINED"), (20, "SIGHT_WARD")]
        saved = self.sync([full_match()], {0: timeline(kills=kills, wards=wards)})
        self.assertEqual(
            saved[0]["timeline"],
            {"deaths": 4, "jungle_deaths": 2, "wards": 2, "gold_diff": -600},
        )

    def test_the_red_side_has_the_other_jungler(self):
        saved = self.sync([full_match(red=True)], {0: timeline(
            player=6, rival=1, kills=[(3, 6, 2, ()), (4, 6, 7, ())], gold=(6000, 5000),
        )})
        self.assertEqual(saved[0]["timeline"]["jungle_deaths"], 1)
        self.assertEqual(saved[0]["timeline"]["gold_diff"], 1000)

    def test_an_uncertain_jungler_is_not_guessed(self):
        # The short made-up match has three players, so the numbers cannot be matched.
        saved = self.sync([make_match(SION, DARIUS, True)], {0: timeline(kills=[(3, 1, 7, ())])})
        self.assertIsNone(saved[0]["timeline"]["jungle_deaths"])
        self.assertIsNone(saved[0]["timeline"]["gold_diff"])
        self.assertEqual(saved[0]["timeline"]["deaths"], 1)

    def test_each_timeline_is_asked_for_once_and_only_for_recent_lane_games(self):
        matches = [full_match(number=5 - index) for index in range(4)]
        matches.append(full_match(number=9, remake=True))
        self.use_history(matches)
        self.riot.timelines = {0: timeline(), 1: timeline()}
        self.riot.errors = {"M_1/timeline": 503}

        def asked():
            return [url.split("/")[-2] for url in self.riot.urls if url.endswith("/timeline")]

        self.api.sync_timelines(self.user, 3)
        self.assertEqual(asked(), ["M_0", "M_1", "M_2"])
        self.riot.errors = {}
        self.api.sync_timelines(self.user, 3)  # M_2 does not exist; only M_1 is tried again.
        self.assertEqual(asked()[3:], ["M_1"])

    def test_an_older_database_keeps_everything(self):
        path = Path(tempfile.mkdtemp(prefix="lol_picker_old_")) / "history.sqlite3"
        old = compact_match(full_match(), "me")
        del old["side"]
        database = sqlite3.connect(path)
        database.execute(
            "CREATE TABLE matches (account TEXT NOT NULL, match_id TEXT NOT NULL, "
            "played_at INTEGER NOT NULL, data TEXT, PRIMARY KEY (account, match_id))"
        )
        database.execute("INSERT INTO matches VALUES ('me', 'M_0', 1, ?)", (json.dumps(old),))
        database.commit()
        before = database.execute("SELECT * FROM matches").fetchall()
        store = HistoryStore(path)
        self.addCleanup(store.close)
        self.assertIsNone(store.warning)
        self.assertEqual(store.records("me"), [{**old, "timeline": None}])
        self.assertEqual(record_side(store.records("me")[0]), 100)
        store.add_timeline("me", "M_0", phase())
        # The version of the app from before this change still reads and writes it.
        self.assertEqual(database.execute("SELECT * FROM matches").fetchall(), before)
        with database:
            database.execute("INSERT INTO matches VALUES ('me', 'M_1', 2, NULL)")
        database.close()

    def test_side_of_older_matches(self):
        for red in (False, True):
            saved = record(red=red)
            self.assertEqual(record_side(saved), 200 if red else 100)
            del saved["side"]
            self.assertEqual(record_side(saved), 200 if red else 100)
        short = compact_match(make_match(SION, DARIUS, True), "me")
        del short["side"]
        self.assertIsNone(record_side(short))

    def test_the_background_download_brings_lane_phases_and_lp(self):
        self.use_history([])
        self.riot.history = [full_match()]
        self.riot.timelines = {0: timeline()}
        self.riot.ranked = [ranked_entry()]
        sync = HistorySync(self.api, self.user)
        sync._wake.wait = lambda _seconds: sync.stop()
        sync.run()
        self.assertIsNone(sync.error)
        self.assertTrue(self.api.match_records(self.user)[0]["timeline"])
        self.assertEqual(len(self.api.history.rank_log("me", "RANKED_SOLO_5x5")), 1)


def ranked_entry(queue="RANKED_SOLO_5x5", tier="GOLD", rank="II", lp=45, wins=60, losses=50):
    return {"queueType": queue, "tier": tier, "rank": rank, "leaguePoints": lp,
            "wins": wins, "losses": losses}


class GeneralTipTests(unittest.TestCase):
    def test_deaths_to_the_jungler_come_first_with_their_figure(self):
        games = newest_first([
            record(number, phase(deaths=1, jungle=int(number % 5 < 4)), cs=240, won=number % 2 == 0)
            for number in range(20)
        ])
        first = general_tips(games)[0]
        self.assertIn("Ward the river", first.advice)
        self.assertIn("in 16 of 20 games", first.figure)
        self.assertTrue(first.from_games)

    def test_few_games_never_point_to_a_habit(self):
        tips = general_tips([record(number, phase(deaths=9, jungle=9)) for number in range(9)])
        self.assertFalse([tip for tip in tips if tip.from_games])
        self.assertFalse([tip for tip in tips if tip.figure])
        self.assertTrue(general_tips([]))  # Habits for any game are always there.

    def test_junglers_have_no_lane_to_die_in(self):
        tips = general_tips([
            record(number, phase(deaths=5, jungle=5), lane="JUNGLE", rival=DARIUS)
            for number in range(20)
        ])
        self.assertFalse([tip for tip in tips if tip.from_games and "14:00" in tip.figure])

    def test_two_losses_count_only_in_one_sitting(self):
        def day(number, spread):
            games = [record(number, won=False), record(number, won=False), record(number, won=False)]
            for index, game in enumerate(games):
                game["game_creation"] += index * spread * 60_000
            return games

        def tip(spread):
            games = [game for number in range(12) for game in day(number, spread)]
            games += [record(20 + number) for number in range(20)]
            return next(item for item in general_tips(newest_first(games)) if "break" in item.advice)

        self.assertIn("won 0 of 12 games", tip(40).figure)
        self.assertTrue(tip(40).from_games)
        self.assertFalse(tip(300).from_games)

    def test_general_tips_name_no_champion(self):
        games = [record(number, phase(3, 3, 0, -900), deaths=9, cs=90) for number in range(30)]
        text = str(general_tips(games))
        for name in NAMES.values():
            self.assertNotIn(name, text)


class ChampSelectTipTests(ChampSelectCase):
    def test_tips_fit_the_opponent_the_pick_and_the_lane(self):
        games = [record(number, phase(2, 1)) for number in range(4)]
        games += [
            record(10 + number, phase(), rival=GAREN, minutes=25, won=True) for number in range(6)
        ] + [record(20 + number, phase(), rival=GAREN, minutes=40, won=False) for number in range(6)]
        opponent, pick, lane = champ_select_tips(
            newest_first(games), "TOP", (SION, "Sion"), (DARIUS, "Darius"),
        )
        self.assertIn("vs Darius", opponent.advice)
        self.assertIn("in 4 of 4 games, few games", opponent.figure)
        self.assertIn("Sion", pick.advice)
        self.assertIn("Won 6 of 6 under 30 minutes and 4 of 10 longer games", pick.figure)
        self.assertNotIn("jungler", lane.figure)  # The first tip already says it.

    def test_gold_at_fourteen_minutes(self):
        for gold, word in ((900, "ahead"), (-900, "behind")):
            games = [record(number, phase(gold=gold)) for number in range(5)]
            tip = champ_select_tips(games, "TOP", None, (DARIUS, "Darius"))[0]
            self.assertIn(f"900 gold {word} at 14:00", tip.figure)

    def test_without_games_there_is_only_a_lane_habit(self):
        tips = champ_select_tips([], "TOP", (SION, "Sion"), (DARIUS, "Darius"))
        self.assertEqual([tip.figure for tip in tips], [""])
        self.assertEqual(champ_select_tips([], None), ())

    def test_champion_select_carries_the_tips(self):
        self.use_history([full_match(number=number) for number in range(4)])
        self.riot.timelines = {
            number: timeline(kills=[(3, 1, 7, ())]) for number in range(4)
        }
        self.api.sync_timelines(self.user, 100)
        enemy = [{"assignedPosition": "top", "championId": DARIUS}]
        for session in (
            champ_select(enemies=enemy), champ_select(enemies=enemy, pick_done=True, champion=SION),
        ):
            self.assertIn("vs Darius: ward", self.suggest(session).tips[0].advice)


class PlayerStatsTests(ChampSelectCase):
    def test_games_and_mastery_are_joined(self):
        games = [record(number, minutes=30, cs=180) for number in range(3)]
        self.riot.masteries = [
            {"championId": SION, "championPoints": 60000, "championLevel": 9, "lastPlayTime": 5000},
            {"championId": AHRI, "championPoints": 900, "championLevel": 2, "lastPlayTime": 9000},
        ]
        self.api.user_champion_data(self.user)
        sion, ahri = sort_champions(champion_stats(games, self.user.champion_pool, NAMES), "Games")
        self.assertEqual((sion.name, sion.games, sion.mastery_points), ("Sion", 3, 60000))
        self.assertAlmostEqual(sion.kda, 33 / 12)
        self.assertAlmostEqual(sion.cs_per_minute, 6)
        self.assertEqual((ahri.name, ahri.games), ("Ahri", 0))
        self.assertEqual(len(champion_stats(games, self.user.champion_pool, NAMES, "MIDDLE")), 0)

    def test_one_lucky_win_does_not_lead_the_win_rate_order(self):
        games = [record(number, won=number < 13) for number in range(20)]
        games.append(record(30, champion=TEEMO))
        order = sort_champions(champion_stats(games, [], NAMES), "Win rate")
        self.assertEqual([item.name for item in order], ["Sion", "Teemo"])

    def test_notices(self):
        now = START / 1000
        losing = ChampionStats(
            SION, "Sion", [record(won=number < 4) for number in range(10)], 10, 90000, now,
        )
        self.assertEqual(losing.notices(now), ["High mastery, but 40% wins"])
        self.assertEqual(losing.notices(now + 95 * 86400)[1], "Not played for 3 months")
        self.assertEqual(ChampionStats(AHRI, "Ahri", [], 1, 100, now).notices(now * 2), [])

    def test_streak_ladder_and_splits(self):
        games = [record(won=False), record(won=False, red=True), record(minutes=20)]
        self.assertEqual(streak(games), (False, 2))
        self.assertEqual(streak([]), (None, 0))
        self.assertEqual(ladder_points("GOLD", "I", 100), ladder_points("PLATINUM", "IV", 0))
        self.assertEqual(ladder_points("DIAMOND", "I", 100), ladder_points("MASTER", "I", 0))
        splits = ranked_splits(games)
        self.assertEqual(splits["side"], {"Blue side": (0.5, 2), "Red side": (0, 1)})
        self.assertEqual(splits["length"], {"30+ min": (0, 2), "Under 25 min": (1, 1)})

    def test_lp_is_saved_only_when_it_changes(self):
        for lp in (45, 45, 63, 45):
            self.riot.ranked = [ranked_entry(lp=lp)]
            self.api.user_ranked_data(self.user, refresh=True)
        log = self.new_api().history.rank_log("me", "RANKED_SOLO_5x5")
        self.assertEqual([entry[3] for entry in log], [45, 63, 45])

    def test_chart_shows_the_highest_and_the_lowest_point(self):
        top, bottom = (line.plain for line in lp_chart([10, 50, 90], 10, 2))
        self.assertEqual((top[2], bottom[0]), ("█", "▁"))
        self.assertEqual(len(lp_chart([5] * 99, 10, 1)[0].plain), 10)


def demo_games():
    """Enough made-up games to fill every part of the screens."""
    pool = ((SION, GRASP), (GRAGAS, GRASP), (HEIMER, GRASP), (TEEMO, GRASP), (GAREN, GRASP))
    rivals = (DARIUS, FIORA, HEIMER, GAREN, TEEMO, GRAGAS)
    return [
        full_match(
            pool[index % 9 % 5][0], rivals[index % 7 % 6], index * 7 % 12 < 7, 60 - index,
            red=index % 3 == 0, minutes=20 + index * 5 % 22, deaths=3 + index % 6,
            cs=130 + index * 11 % 90, queue=440 if index % 6 == 5 else 420,
            lane=LANES[0] if index % 4 else "MIDDLE",
        )
        for index in range(60)
    ]


def demo_timelines():
    result = {}
    for index in range(60):
        red, middle = index % 3 == 0, index % 4 == 0
        player = (3 if middle else 1) + (5 if red else 0)
        jungler, rival = (2 if red else 7), player + (-5 if red else 5)
        kills = [(4 + index % 8, player, jungler if index % 5 < 3 else rival, ())]
        result[index] = timeline(
            player, kills, [(2, "YELLOW_TRINKET")] * (2 + index % 3),
            (5200, 5000 + index * 97 % 900), rival,
        )
    return result


class NewScreenTests(ChampSelectCase):
    def prepare(self):
        self.use_history(demo_games())
        self.riot.timelines = demo_timelines()
        self.api.sync_timelines(self.user, 100)
        self.riot.masteries = [
            {"championId": champion, "championPoints": 91000 - index * 11000,
             "championLevel": 12 - index, "lastPlayTime": START}
            for index, champion in enumerate(NAMES)
        ]
        for lp in (12, 30, 55, 38, 61, 80, 45):
            self.riot.ranked = [
                ranked_entry(lp=lp), ranked_entry("RANKED_FLEX_SR", "MASTER", "I", 120),
            ]
            self.api.user_ranked_data(self.user, refresh=True)

    def draw(self, screen_type, width, height, *keys, names=NAMES, card=False):
        with open(os.devnull, "w", encoding="utf-8") as sink:
            console = Console(width=width, height=height, record=True, file=sink)
            screen = screen_type(
                self.api, tui.Display(console), self.user, default_settings(), names,
            )
            screen.open()
            screen.tick()
            screen.draw()
            for key in keys:
                screen.handle(key)
            if card:
                screen.rune_names = self.api.rune_names()
                screen.card = screen.selected()
            console.print(screen.draw_card() if card else screen.draw())
            if "SCREENS_SVG" in os.environ:
                name = f"{screen_type.__name__}{'Card' if card else ''}_{width}x{height}"
                console.save_svg(
                    f"{os.environ['SCREENS_SVG']}/{name}.svg", title="LoL Picker", clear=False,
                )
            output = console.export_text()
        if "SHOW_SCREENS" in os.environ:
            print(f"--- {screen_type.__name__} {width}x{height}\n{output}")
        self.assertLessEqual(len(output.rstrip("\n").split("\n")), height)
        self.assertNotRegex(output, r"\(\d+ x \d+\)")
        self.assertIn("ESC back", output)
        return output

    def test_my_champions_fits(self):
        self.prepare()
        for width, height in SIZES:
            with self.subTest(size=(width, height)):
                output = self.draw(ChampionsScreen, width, height)
                for text in ("Sort: < Win rate >", "Lane: < All >", "Sion", "Ahri", "KDA", "60"):
                    self.assertIn(text, output)
                self.assertRegex(output, "> (Sion|Gragas|Heimerdinger|Teemo|Garen)")
                card = self.draw(ChampionsScreen, width, height, card=True)
                for text in ("Best", "Worst", "Last games", "Grasp", "Mastery"):
                    self.assertIn(text, card)

    def test_order_and_lane_change_with_the_arrows(self):
        self.prepare()
        self.assertIn("Sort: < Games >", self.draw(ChampionsScreen, 100, 30, "right"))
        output = self.draw(ChampionsScreen, 100, 30, "up", "right")
        self.assertIn("> Lane: < Top >", output)
        self.assertNotIn("Ahri", output)
        self.assertIn(
            "No saved games here", self.draw(ChampionsScreen, 100, 30, "up", "right", "right"),
        )

    def test_ranked_progress_fits(self):
        self.prepare()
        for width, height in SIZES:
            with self.subTest(size=(width, height)):
                output = self.draw(RankedScreen, width, height)
                for text in ("Gold II", "45 LP", "55 to go", "Master", "Streak", "Last 20",
                             "+33 LP since", "Blue side", "Red side", "30+ min", "Top", "Middle"):
                    self.assertIn(text, output)
                self.assertEqual(len(re.findall(r"\b[WL]\b", output)), 20)
                if width >= 72:
                    self.assertIn("Most played", output)
                self.assertIn("Queue: < Flex >", self.draw(RankedScreen, width, height, "right"))

    def test_empty_accounts_and_failed_requests(self):
        self.use_history([])
        for screen in (ChampionsScreen, RankedScreen):
            for width, height in SIZES:
                self.draw(screen, width, height)
        self.riot.errors = {"/me": 403}
        self.assertIn("Development keys expire", self.draw(RankedScreen, 100, 30))
        self.assertIn("Development keys expire", self.draw(ChampionsScreen, 100, 30))

    def test_every_tip_fits_in_the_menu(self):
        self.prepare()
        # Low CS and many deaths as well, so that nearly every rule has a figure.
        bad = [record(number, phase(3, 3, 0), deaths=9, cs=90) for number in range(30)]
        for tips in (general_tips(self.api.match_records(self.user)), general_tips(bad)):
            for width, height in SIZES:
                with open(os.devnull, "w", encoding="utf-8") as sink:
                    console = Console(width=width, height=height, record=True, file=sink)
                    shown = ""
                    with unittest.mock.patch("menu.console", console):
                        for turn in range(2 * len(tips)):
                            console.print(menu._main_layout(
                                "stats", ["Friend#EUW"], [], self.user, tips=tips, tip_turn=turn,
                            ))
                            output = console.export_text()
                            self.assertLessEqual(len(output.rstrip("\n").split("\n")), height)
                            for text in ("Friend#EUW", "6. Change account", "0. Exit", "stats"):
                                self.assertIn(text, output)
                            self.assertEqual("LoL Picker" in output, height >= 30)
                            shown += " " + output
                    words = " ".join(re.sub("[│╭╮╰╯┌┐└┘─]", " ", shown).split())
                    for tip in tips:
                        for sentence in filter(None, (tip.advice, tip.figure)):
                            for word in sentence.split():
                                self.assertIn(word, words)
                        self.assertNotIn("…", words)

    def test_errors_take_the_place_of_the_tips_in_a_small_window(self):
        for (width, height), expected in (((80, 24), False), ((100, 30), True)):
            with open(os.devnull, "w", encoding="utf-8") as sink:
                console = Console(width=width, height=height, record=True, file=sink)
                with unittest.mock.patch("menu.console", console):
                    console.print(menu._main_layout(
                        "stats", [], ["Something failed"], self.user, tips=general_tips([]),
                    ))
                output = console.export_text()
            self.assertIn("Something failed", output)
            self.assertEqual("Ward the river" in output, expected)

    def test_matchups_keep_their_border_next_to_the_tips(self):
        self.prepare()
        records = self.api.match_records(self.user)
        for width, height in SIZES:
            with open(os.devnull, "w", encoding="utf-8") as sink:
                console = Console(width=width, height=height, record=True, file=sink)
                with unittest.mock.patch("menu.console", console):
                    console.print(menu._main_layout(
                        MatchupsPanel(records, NAMES, "60 games"), [], [], self.user,
                        tips=general_tips(records),
                    ))
                output = console.export_text()
            # Tips, menu, status, matchups and friends, and the title if there is space.
            titled = height >= 30
            self.assertEqual(len(re.findall("[╯┘]", output)), 5 + titled)

    def test_pages_have_two_lines_at_most(self):
        bad = [record(number, phase(3, 3, 0), deaths=9, cs=90) for number in range(30)]
        for width in (56, 80, 150):
            for _title, lines in tip_pages(general_tips(bad), width):
                self.assertIn(len(lines), (1, 2))

    def test_tips_never_hide_the_suggestions(self):
        self.prepare()
        enemy = [{"assignedPosition": "top", "championId": DARIUS}]
        for width, height in SIZES:
            for session in (
                champ_select(ban_done=False, enemies=enemy), champ_select(enemies=enemy),
                champ_select(enemies=enemy, pick_done=True, champion=SION),
            ):
                result = self.suggest(session)
                with open(os.devnull, "w", encoding="utf-8") as sink:
                    console = Console(width=width, height=height, record=True, file=sink)
                    with unittest.mock.patch("menu.console", console):
                        console.print(menu._live_game_layout(
                            self.user, default_settings(), [], None, [], "ESC", result, "60 games",
                        ))
                    if "SCREENS_SVG" in os.environ:
                        console.save_svg(
                            f"{os.environ['SCREENS_SVG']}/Select_{len(result.bans)}_"
                            f"{len(result.picks)}_{width}x{height}.svg", clear=False,
                        )
                    output = console.export_text()
                if "SHOW_SCREENS" in os.environ:
                    print(output)
                if width >= 72 or not result.picks:
                    self.assertIn("Tip", output)
                for item in result.bans + result.picks + result.runes:
                    self.assertIn(item.champion, output)
                self.assertIn("under 10", output)


class NewMenuTests(InteractiveCase):
    def test_the_new_screens_open_and_return(self):
        self.use_history(demo_games())
        with unittest.mock.patch("menu.api", self.api):
            self.assertFalse(self.play(
                "2", self.sees("Sort: < Win rate >"), RIGHT, self.sees("Sort: < Games >"),
                DOWN, ENTER, self.sees("Last games"), ESC, self.sees("Sort: < Games >"), ESC,
                "3", self.sees("Queue: < Solo/Duo >"), LEFT, self.sees("Queue: < Flex >"), ESC,
                self.sees("Ward the river"), self.sees("─ Tip "), "0",
            ))

    def test_champion_select_opens_over_a_champion_card(self):
        self.play(
            "2", ENTER, self.sees("Last games"), self.start_champ_select, lambda: self.drawn, 1.1,
            ESC, self.sees("Last games"), ESC, ESC, "0",
        )

    def test_nothing_new_is_said_during_a_match(self):
        self.league.phase = "InProgress"
        self.play("1", self.sees("InProgress"), ESC, "0")
        self.assertFalse(self.drawn)


if __name__ == "__main__":
    unittest.main()
