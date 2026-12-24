"""The My champions and Ranked progress screens. They only show saved data."""

from datetime import datetime

from rich.console import Group
from rich.layout import Layout
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from lol_picker.dashboard import champion_names
from lol_picker.history import filter_records, opponent_winrates, rune_history
from lol_picker.live_settings import rank_bans, rank_matchups
from lol_picker.models.Api_Request import RiotApiError
from lol_picker.player_stats import (
    LENGTHS, SORTS, champion_stats, ladder_points, ranked_splits, sort_champions, streak,
)
from lol_picker.suggestion_view import evidence_text, reliability_legend
from lol_picker.suggestions import LANE_NAMES, recommend_runes
from lol_picker.tui import first_visible, line, move, row


LANE_CHOICES = (None, *LANE_NAMES)
RANKED_QUEUES = (
    ("solo", "Solo/Duo", "RANKED_SOLO_5x5"),
    ("flex", "Flex", "RANKED_FLEX_SR"),
)
TIER_STYLES = {
    "IRON": "white", "BRONZE": "yellow", "SILVER": "white", "GOLD": "bold yellow",
    "PLATINUM": "cyan", "EMERALD": "bold green", "DIAMOND": "bold blue",
    "MASTER": "bold magenta", "GRANDMASTER": "bold bright_magenta",
    "CHALLENGER": "bold bright_cyan",
}
BACK_KEYS = ("esc", "0", "m", "M")
FORM_GAMES = 20


def _date(seconds):
    return datetime.fromtimestamp(seconds).strftime("%d/%m/%Y") if seconds else "Unknown"


def _result(record):
    return ("WIN ", "green") if record["win"] else ("LOSS", "red")


def _page(title, body, hint, error=""):
    parts = [Layout(line(title, "bold magenta"), size=1), Layout(body)]
    if error:
        parts.append(Layout(line(error, "bold red"), size=1))
    layout = Layout()
    layout.split_column(*parts, Layout(line(hint, "dim"), size=1))
    return layout


class StatsScreen:
    """Redraws when a new match is saved, and lets champion select open over it."""

    def __init__(self, api, display, account, settings, names, auto_live=None):
        self.api = api
        self.display = display
        self.account = account
        self.settings = settings
        self.names = names
        self.auto_live = auto_live
        self.errors = []
        self.version = None

    @property
    def width(self):
        return self.display.console.size.width

    @property
    def height(self):
        return self.display.console.size.height

    def name(self, champion_id):
        return self.names.get(champion_id, f"Champion {champion_id}")

    def load(self, request):
        """Run one request to Riot, and keep the reason if it fails."""
        try:
            request()
        except RiotApiError as exc:
            self.errors.append(exc.message)

    def tick(self):
        if self.version == self.api.history.version:
            return False
        self.version = self.api.history.version
        self.refresh()
        return True

    def counted_records(self):
        records, filters = filter_records(self.api.match_records(self.account), self.settings)
        self.filters = f"{len(records)} games: {filters}"
        return records

    def refresh(self):
        """Work out again what depends on the saved games."""

    def show(self, draw, handle):
        return self.display.run(draw, handle, self.tick, self.auto_live)

    def run(self):
        self.display.show(Panel("Loading..."))
        self.open()
        self.tick()
        self.show(self.draw, self.handle)


# =========================
# MY CHAMPIONS
# =========================
class ChampionsScreen(StatsScreen):
    CONTROLS = 2  # The Sort and Lane rows, above the champions.

    def open(self):
        self.load(lambda: self.api.user_champion_data(self.account))
        if not self.names:
            self.names = champion_names(self.api, self.errors)
        self.sort = 0
        self.lane = 0
        self.index = self.CONTROLS
        self.card = None
        self.rune_names = None

    def refresh(self):
        records = self.counted_records()
        lane = LANE_CHOICES[self.lane]
        selected = self.selected()
        self.champions = sort_champions(
            champion_stats(records, self.account.champion_pool, self.names, lane),
            SORTS[self.sort],
        )
        if selected:
            # Stay on the same champion when a new match changes the order.
            self.index = next(
                (
                    position for position, item in enumerate(self.champions, self.CONTROLS)
                    if item.champion_id == selected.champion_id
                ),
                self.CONTROLS,
            )

    def selected(self):
        position = self.index - self.CONTROLS
        champions = getattr(self, "champions", ())
        return champions[position] if 0 <= position < len(champions) else None

    def change(self, step):
        if self.index == 1:
            self.lane = (self.lane + step) % len(LANE_CHOICES)
        else:
            self.sort = (self.sort + step) % len(SORTS)
            if self.index >= self.CONTROLS:
                self.index = self.CONTROLS
                self.champions = ()  # A new order starts at the top.
        self.refresh()

    def handle(self, key):
        if key in BACK_KEYS:
            return "back"
        if key in ("left", "right"):
            self.change(1 if key == "right" else -1)
        elif key == "enter":
            if self.selected():
                self.open_card()
            else:
                self.change(1)
        else:
            self.index = move(self.index, key, self.CONTROLS + len(self.champions))
        return None

    def open_card(self):
        if self.rune_names is None:
            try:
                self.rune_names = self.api.rune_names()
            except RiotApiError:
                self.rune_names = {}
        self.card = self.selected()
        self.show(self.draw_card, lambda key: "back" if key in (*BACK_KEYS, "enter") else None)
        self.card = None

    # The width decides which columns there is room for.
    def columns(self):
        return [
            (title, size) for title, size, needed in (
                ("Champion", 15, 0), ("Wins", 13, 0), ("KDA", 6, 0), ("CS/min", 7, 0),
                ("Mastery", 16, 62), ("Last played", 12, 76),
            ) if self.width >= needed
        ]

    def cells(self, item):
        played = bool(item.games)
        return {
            "Champion": Text(item.name, style="bold"),
            "Wins": evidence_text(item.winrate, item.games) if played else Text("no games", "dim"),
            "KDA": Text(f"{item.kda:.1f}" if played else "-"),
            "CS/min": Text(f"{item.cs_per_minute:.1f}" if played else "-"),
            "Mastery": Text(
                f"{item.mastery_level:>3}  {item.mastery_points:,}" if item.mastery_points else "-"
            ),
            "Last played": Text(_date(item.last_played)),
        }

    @staticmethod
    def table_row(cells, columns):
        text = Text()
        for title, size in columns:
            cell = cells[title].copy()
            cell.truncate(size - 1, overflow="ellipsis", pad=True)
            text.append_text(cell).append(" ")
        return text

    def draw(self):
        columns = self.columns()
        lane = LANE_NAMES.get(LANE_CHOICES[self.lane], "All")
        lines = [
            row(f"Sort: < {SORTS[self.sort]} >", self.index == 0),
            row(f"Lane: < {lane} >", self.index == 1),
            Text("  ").append_text(self.table_row(
                {title: Text(title, style="bold cyan") for title, _ in columns}, columns,
            )),
        ]
        # Borders, title and hint, the three lines above, and the three notes below.
        room = max(1, self.height - 4 - 3 - 3 - bool(self.errors))
        chosen = max(0, self.index - self.CONTROLS)
        start = first_visible(chosen, len(self.champions), room)
        for position, item in enumerate(self.champions[start:start + room], start):
            label = self.table_row(self.cells(item), columns)
            if item.notices():
                label.append("!", style="bold yellow")
            lines.append(row(label, position + self.CONTROLS == self.index))
        if not self.champions:
            lines.append(line("  No saved games here yet", "dim"))
        selected = self.selected()
        notes = "; ".join(selected.notices()) if selected else ""
        body = Layout()
        body.split_column(
            Layout(Group(*lines)),
            Layout(Group(
                line(f"! {selected.name}: {notes}" if notes else "", "bold yellow"),
                reliability_legend_line(),
                line(self.filters, "dim"),
            ), size=3),
        )
        return _page(
            "LoL Picker · My champions", Panel(body, border_style="magenta"),
            "↑↓ move   ←→ order or lane   ENTER details   ESC back",
            " ".join(self.errors),
        )

    def rune_lines(self, item):
        stats = {item.champion_id: {"runes": {"general": rune_history(item.records)}}}
        template, record = recommend_runes(self.settings, item.champion_id, stats)
        if not template:
            return [line("No rune history yet", "dim")]
        names = [
            self.rune_names.get(int(rune), f"Rune {rune}")
            for rune in template["selectedPerkIds"][:6]
        ]
        source = (
            evidence_text(record["winrate"], record["games"]) if record
            else Text("Your saved page", style="dim")
        )
        return [
            source,
            Text.assemble((names[0], "bold"), ", " + ", ".join(names[1:4])),
            Text("+ " + ", ".join(names[4:])),
        ]

    def rival_lines(self, item, count):
        stats = opponent_winrates(item.records)
        lines = []
        for title, style, found in (
            ("Best", "bold green", rank_matchups(stats, count)),
            ("Worst", "bold red", rank_bans(stats, set(), set(), limit=count)),
        ):
            lines.append(Text(title, style=style))
            lines += [
                _named(self.name(rival), evidence_text(**stats[rival])) for rival in found
            ] or [Text("Not enough games yet", style="dim")]
        return lines

    def match_lines(self, item, count):
        lines = []
        for record in item.records[:count]:
            word, style = _result(record)
            kda = f"{record['kills']}/{record['deaths']}/{record['assists']}"
            rival = f" vs {self.name(record['rival_id'])}" if record["rival_id"] else ""
            lines.append(Text.assemble(
                (word, f"bold {style}"), f" {kda:<8}{rival}", no_wrap=True, overflow="ellipsis",
            ))
        return lines or [Text("No saved games", style="dim")]

    def draw_card(self):
        item = next(
            (found for found in self.champions if found.champion_id == self.card.champion_id),
            self.card,
        )
        summary = Text.assemble((item.name, "bold magenta"), "   ")
        if item.games:
            summary.append_text(evidence_text(item.winrate, item.games))
            summary.append(f"   KDA {item.kda:.1f}   CS/min {item.cs_per_minute:.1f}")
        facts = f"Last played: {_date(item.last_played)}"
        if item.mastery_points:
            facts = f"Mastery {item.mastery_level}, {item.mastery_points:,} points   {facts}"
        head = [summary, line(facts)]
        head += [line(f"! {notice}", "bold yellow") for notice in item.notices()]
        for text in head:
            text.no_wrap, text.overflow = True, "ellipsis"

        room = self.height - len(head) - 4 - bool(self.errors)
        rune_size = min(7, max(5, room // 3))
        body = Layout()
        head_part = Layout(Group(*head), size=len(head))
        rivals = Panel(
            Group(*self.rival_lines(item, max(1, min(5, (room - rune_size - 4) // 2)))),
            title="Lane opponents", border_style="cyan",
        )
        matches = Panel(
            Group(*self.match_lines(item, max(1, room - rune_size - 2))),
            title="Last games", border_style="cyan",
        )
        middle = Layout()
        middle.split_row(Layout(rivals), Layout(matches))
        body.split_column(
            head_part, middle,
            Layout(Panel(
                Group(*self.rune_lines(item)), title="Runes that worked best",
                border_style="cyan",
            ), size=rune_size),
            Layout(Group(reliability_legend_line(), line(self.filters, "dim")), size=2),
        )
        return _page(
            "LoL Picker · My champions", body, "ESC back to the list", " ".join(self.errors),
        )


def reliability_legend_line():
    legend = reliability_legend()
    legend.no_wrap, legend.overflow = True, "ellipsis"
    return legend


def _named(name, evidence):
    """A name and its result on one line, with the result at the right."""
    grid = Table.grid(expand=True, padding=(0, 1))
    grid.add_column(no_wrap=True, overflow="ellipsis", ratio=1)
    grid.add_column(no_wrap=True, justify="right")
    grid.add_row(Text(name), evidence)
    return grid


# =========================
# RANKED PROGRESS
# =========================
def lp_bar(lp, width):
    filled = round(max(0, min(100, lp)) / 100 * width)
    return Text.assemble(("█" * filled, "bold magenta"), ("░" * (width - filled), "dim"))


def lp_chart(points, width, height):
    """Draw the points as columns, the newest at the right. Returns one Text a line."""
    points = points[-width:]
    low, high = min(points), max(points)
    blocks = " ▁▂▃▄▅▆▇█"
    # The lowest point still shows, so that the line never disappears.
    levels = [
        1 + round((point - low) / max(1, high - low) * (height * 8 - 1)) for point in points
    ]
    return [
        Text("".join(blocks[max(0, min(8, level - row_index * 8))] for level in levels),
             style="magenta", no_wrap=True)
        for row_index in reversed(range(height))
    ]


class RankedScreen(StatsScreen):
    def open(self):
        self.load(lambda: self.api.user_ranked_data(self.account, refresh=True))
        saved = self.api.match_records(self.account)
        solo, flex = (len(self.queue_records(saved, key)) for key, _, _ in RANKED_QUEUES)
        self.queue = int(flex > solo)

    @staticmethod
    def queue_records(records, key):
        return filter_records(records, {"queue_filter": key})[0]

    def refresh(self):
        saved = self.api.match_records(self.account)
        self.played = [self.queue_records(saved, key) for key, _, _ in RANKED_QUEUES]
        counted, self.filters = filter_records(saved, {
            **self.settings, "queue_filter": RANKED_QUEUES[self.queue][0],
        })
        self.counted = len(counted)
        self.splits = ranked_splits(counted)

    def handle(self, key):
        if key in BACK_KEYS:
            return "back"
        if key in ("left", "right", "enter"):
            self.queue = 1 - self.queue
            self.refresh()
        return None

    def tier(self, position):
        queue_type = RANKED_QUEUES[position][2]
        return next(
            (item for item in self.account.ranked_tiers if item and item.queue_type == queue_type),
            None,
        )

    def queue_card(self, position, width):
        tier = self.tier(position)
        title = RANKED_QUEUES[position][1]
        style = "magenta" if position == self.queue else "dim"
        if tier is None:
            text = "Rank unavailable" if self.errors else "Unranked"
            return Panel(Text(text, style="dim"), title=title, border_style=style)
        inner = max(8, width - 4)
        if tier.tier.upper() in ("MASTER", "GRANDMASTER", "CHALLENGER"):
            name, progress = tier.tier.title(), line("No divisions", "dim")
        else:
            name = f"{tier.tier.title()} {tier.rank}"
            progress = lp_bar(tier.points, min(30, inner - 9))
            progress.append(f" {max(0, 100 - tier.points)} to go", style="dim")
        won, length = streak(self.played[position])
        now = "No saved games" if won is None else (
            f"Streak: {length} {'win' if won else 'loss'}"
            + ("" if length == 1 else "s" if won else "es")
        )
        return Panel(Group(
            line(f"{name}   {tier.points} LP", TIER_STYLES.get(tier.tier.upper(), "bold")),
            progress,
            line(f"{tier.wins} wins, {tier.losses} losses ({tier.winrate:.0f}%)"),
            line(now, "" if won is None else "green" if won else "red"),
        ), title=title, border_style=style)

    def form_panel(self):
        last = self.played[self.queue][:FORM_GAMES]
        if not last:
            content = [Text("No saved games in this queue yet", style="dim")]
        else:
            wins = sum(record["win"] for record in last)
            letters = Text()
            for record in reversed(last):
                letters.append("W " if record["win"] else "L ",
                               style="bold green" if record["win"] else "bold red")
            recent = f"Last {len(last)}: {wins / len(last):.0%}" + (" wins" if self.width >= 72 else "")
            tier = self.tier(self.queue)
            if tier:
                recent += f", season {tier.winrate:.0f}%"
            content = [letters, line(recent), line("Newest game last", "dim")]
        return Panel(Group(*content), title="Recent form", border_style="cyan")

    def lp_panel(self, width, height):
        log = self.api.history.rank_log(self.account.puuid, RANKED_QUEUES[self.queue][2])
        if len(log) < 2:
            content = [Text("Riot gives no past LP, so this chart fills up as you play.", "dim")]
        else:
            points = [ladder_points(tier, rank, lp) for _, tier, rank, lp in log]
            shown = points[-(width - 4):]
            change = shown[-1] - shown[0]
            since = _date(log[-len(shown)][0])
            content = lp_chart(points, width - 4, max(1, height - 3))
            content.append(line(f"{change:+} LP since {since}", "green" if change >= 0 else "red"))
        return Panel(Group(*content), title="LP history", border_style="cyan")

    def split_lines(self, title, group, order):
        found = self.splits[group]
        lines = [Text(title, style="bold cyan")]
        lines += [
            _named(label, evidence_text(*found[key])) for key, label in order if key in found
        ]
        return lines if len(lines) > 1 else lines + [Text("No games yet", style="dim")]

    def splits_panel(self, room):
        played = self.splits["champion"]
        champions = sorted(played, key=lambda item: (-played[item][1], self.name(item)))
        columns = [
            Group(*self.split_lines("By lane", "lane", LANE_NAMES.items())),
            Group(
                *self.split_lines("By side", "side", [(side, side) for side in ("Blue side", "Red side")]),
                *self.split_lines("By length", "length", [(name, name) for name in LENGTHS]),
            ),
        ]
        if self.width >= 72:
            columns.append(Group(*self.split_lines("Most played", "champion", [
                (champion, self.name(champion)) for champion in champions[:max(1, room - 5)]
            ])))
        grid = Table.grid(expand=True, padding=(0, 2))
        for _ in columns:
            grid.add_column(ratio=1)
        grid.add_row(*columns)
        body = Layout()
        body.split_column(Layout(grid), Layout(Group(
            reliability_legend_line(), line(f"{self.counted} games: {self.filters}", "dim"),
        ), size=2))
        return Panel(body, title="What goes with your wins and losses", border_style="cyan")

    def draw(self):
        half = self.width // 2
        room = self.height - 2 - 6 - bool(self.errors)
        middle = max(5, min(9, room - 13))
        cards, history, body = Layout(size=6), Layout(size=middle), Layout()
        cards.split_row(*(Layout(self.queue_card(position, half)) for position in (0, 1)))
        history.split_row(Layout(self.form_panel()), Layout(self.lp_panel(half, middle)))
        body.split_column(cards, history, Layout(self.splits_panel(room - middle)))
        return _page(
            f"LoL Picker · Ranked progress   Queue: < {RANKED_QUEUES[self.queue][1]} >", body,
            "←→ change queue   ESC back", " ".join(self.errors),
        )
