import textwrap
import time

from rich.console import Console, Group
from rich.table import Table
from rich.panel import Panel
from rich.text import Text
from rich.layout import Layout

from lol_picker.models.Api_Request import Api_Requests, RiotApiError
from lol_picker.client_watcher import ClientWatcher
from lol_picker.dashboard import (
    build_dashboard_panels,
    champion_names,
    get_connected_friend_names,
    load_mastery_panel,
    render_friends_panel,
    render_recent_matches_panel,
)
from lol_picker.history import HistorySync
from lol_picker.lcu_client import LCUClient, LCUClientError
from lol_picker.live_mode import run_live_mode
from lol_picker.live_settings import (
    default_settings,
    load_account,
    load_settings,
    save_account,
)
from lol_picker.settings_menu import settings_menu
from lol_picker.suggestion_view import render_suggestions
from lol_picker.tui import Display, first_visible, keyboard, line, move, row

api = Api_Requests()
console = Console()

MENU_ITEMS = (
    ("1", "Live game"),
    ("2", "Champion mastery"),
    ("3", "Ranked statistics"),
    ("4", "Recent matches"),
    ("5", "Settings"),
    ("6", "Change account"),
    ("0", "Exit"),
)
MENU_HINT = "↑↓ move   ENTER or number open   ESC overview"
REGIONS = (
    "euw1", "eun1", "na1", "br1", "la1", "la2", "kr", "jp1", "tr1", "ru",
    "oc1", "ph2", "sg2", "th2", "tw2", "vn2",
)


def render_header():
    return Panel("[bold magenta]LoL Picker[/]", border_style="magenta", padding=(0, 2))


# =========================
# ACCOUNT SETUP
# =========================
def sign_in(region, name, tag):
    """Connect to the account and remember it for the next launch."""
    with console.status("Connecting to the Riot API..."):
        user = api.user_account_data(region, name, tag)
    try:
        save_account(user)
    except OSError as exc:
        console.print(f"Could not remember this account: {exc}", style="bold yellow")
    return user


def _choose_from_list(title, intro, options, back):
    """Return the position of the chosen option, or None for ``back``.

    The list may have more than nine options, so a number only moves to its row.
    """
    index = 0
    typed = ""
    labels = [f"{number}. {option}" for number, option in enumerate(options, start=1)]
    if back:
        labels.append(f"0. {back}")

    def draw():
        # Borders, the two lines of help and the introduction, which may wrap.
        intro_lines = textwrap.wrap(intro, max(10, console.size.width - 4)) or [""]
        room = max(1, console.size.height - 3 - len(intro_lines))
        start = first_visible(index, len(labels), room)
        rows = [
            row(label, position == index)
            for position, label in enumerate(labels[start:start + room], start=start)
        ]
        layout = Layout()
        layout.split_column(
            Layout(Panel(
                Group(*(line(text) for text in intro_lines), *rows),
                title=title, border_style="magenta",
            )),
            Layout(line("↑↓ or number move   ENTER choose   ESC back", "dim"), size=1),
        )
        return layout

    def handle(key):
        nonlocal index, typed
        if key == "esc" and back:
            return -1
        if key == "enter":
            return index if index < len(options) else -1
        if len(key) == 1 and key in "0123456789":
            for number in (typed + key, key):
                if number == "0" and back:
                    index, typed = len(options), ""
                    break
                if 1 <= int(number) <= len(options):
                    index, typed = int(number) - 1, number
                    break
        else:
            index, typed = move(index, key, len(labels)), ""
        return None

    chosen = Display(console).run(draw, handle)
    return None if chosen == -1 else chosen


def sign_in_remembered_account():
    """Return the account used last time, or None to ask for one."""
    saved = load_account()
    while saved:
        console.clear()
        region, name, tag = saved
        console.print(f"Signing in as [bold green]{name}#{tag}[/] ({region.upper()})")
        try:
            return sign_in(region, name, tag)
        except RiotApiError as exc:
            choice = _choose_from_list(
                "Connection failed", exc.message, ("Try again", "Use another account"), None,
            )
        if choice == 1:
            break
        api.reload_api_key()
    return None


def account_setup_menu(exit_label="Exit"):
    while True:
        choice = _choose_from_list(
            "LoL Picker: sign in",
            "Choose the region of your Riot account.",
            [region.upper() for region in REGIONS],
            exit_label,
        )
        if choice is None:
            return None

        region = REGIONS[choice]
        console.clear()
        console.print(f"Region: [bold green]{region.upper()}[/]")
        while True:
            riot_id = input("Riot ID (GameName#Tag, 0 to change region): ").strip()
            if riot_id == "0":
                break
            summoner_name, separator, summoner_extension = riot_id.partition("#")
            if not separator or not summoner_name.strip() or not summoner_extension.strip():
                console.print("Enter the full Riot ID in GameName#Tag format.", style="bold red")
                continue

            try:
                return sign_in(region, summoner_name.strip(), summoner_extension.strip())
            except RiotApiError as exc:
                api.reload_api_key()
                console.print(Panel(
                    exc.message,
                    title="Connection failed",
                    border_style="red",
                ))


# =========================
# MAIN MENU
# =========================
def render_main_menu(selected=0, in_champ_select=False):
    rows = []
    for index, (shortcut, label) in enumerate(MENU_ITEMS):
        style = ""
        if shortcut == "1":
            style = "bold bright_magenta"
            if in_champ_select:
                label += " (pick now)"
        rows.append(row(f"{shortcut}. {label}", index == selected, style))
    return Panel(Group(*rows), title="Menu", border_style="magenta")


def _append_status_error(errors, message):
    if message not in errors:
        errors.append(message)
        del errors[:-50]


def _read_friends(account, errors):
    """Return (state of the League client, friends or a text that explains their absence)."""
    client = None
    try:
        client = LCUClient()
        errors[:] = [
            error for error in errors
            if not error.startswith((
                "League client:",
                "Account identity warning:",
                "The League client is signed in to a different account.",
            ))
        ]
        return "Connected", get_connected_friend_names(client, account, errors)
    except LCUClientError as exc:
        if "lockfile not found" in str(exc).casefold():
            # League is simply closed most of the time, so this is not an error.
            return "Not found", "Open the League client to see your friends"
        _append_status_error(errors, f"League client: {exc}")
        return "Unavailable", "League client unavailable"
    except ValueError as exc:
        _append_status_error(errors, str(exc))
        return "Other account", "The League client uses another account"
    finally:
        if client:
            client.session.close()


def render_status_panel(account, client_status, history_status):
    client_style = {
        "Connected": "green", "Unavailable": "bold red", "Other account": "bold red",
    }.get(client_status, "")
    return Panel(
        Group(
            line(f"{account.name}#{account.extension} ({account.region.upper()})", "bold"),
            line(f"League client: {client_status}", client_style),
            line(f"History: {history_status or 'not loaded'}"),
        ),
        title="Status",
        border_style="cyan",
    )


def _render_error_panel(errors, width):
    line_width = max(20, width - 8)
    lines = []
    for error in errors[-2:]:
        wrapped = textwrap.wrap(str(error), width=line_width) or [""]
        for index, value in enumerate(wrapped):
            prefix = "- " if index == 0 else "  "
            lines.append(Text(f"{prefix}{value}", style="bold red"))
    return Panel(
        Group(*lines),
        title=f"Errors ({len(errors)})",
        border_style="red",
        padding=(0, 1),
    )


def _error_panel_height(errors, width):
    """The panel takes no space at all while there are no errors."""
    if not errors:
        return 0
    line_width = max(20, width - 8)
    return 2 + sum(
        max(1, len(textwrap.wrap(str(error), width=line_width)))
        for error in errors[-2:]
    )


def _main_layout(
    dashboard_panel,
    friends,
    errors,
    account,
    client_status="Connected",
    history_status=None,
    selected=0,
    scroll_offset=0,
    in_champ_select=False,
):
    width = console.size.width
    height = console.size.height
    error_height = _error_panel_height(errors, width)
    menu_height = len(MENU_ITEMS) + 2
    parts = [
        Layout(render_header(), size=3),
        Layout(name="body"),
        Layout(line(MENU_HINT, "dim"), size=1),
        Layout(
            render_friends_panel(friends, max(10, width - 4), scroll_offset), size=3,
        ),
    ]
    if error_height:
        parts.append(Layout(_render_error_panel(errors, width), size=error_height))
    if height < 30:
        # The window title says the same, and the space is worth more.
        parts.pop(0)
    layout = Layout(name="root")
    layout.split_column(*parts)

    menu = Layout(render_main_menu(selected, in_champ_select), name="menu", size=menu_height)
    status = Layout(render_status_panel(account, client_status, history_status), name="status", size=5)
    dashboard = Layout(dashboard_panel, name="dashboard")
    if width >= 72:
        sidebar = Layout(name="sidebar", size=max(28, min(40, width // 3)))
        sidebar.split_column(menu, status, Layout(Text(" ")))
        layout["body"].split_row(sidebar, dashboard)
    else:
        # Narrow: menu and status side by side, and the statistics below them.
        top = Layout(name="top", size=menu_height)
        menu.size = status.size = None
        top.split_row(menu, status)
        layout["body"].split_column(top, dashboard)
    return layout


def _event_style(event):
    lowered = event.casefold()
    if "error" in lowered or "retrying" in lowered:
        return "bold red"
    if "warning" in lowered:
        return "bold yellow"
    return ""


def _champ_select_layout(suggestions, errors, prompt_message, history_status):
    """Give champion select the whole window: bans, picks and runes in columns."""
    width = console.size.width
    height = console.size.height
    error_height = _error_panel_height(errors, width)
    content_height = max(3, height - 2 - error_height)
    header = line("LoL Picker · Champion select", "bold magenta")
    if history_status:
        header.append(f"  |  {history_status}", style="dim")
    parts = [
        Layout(header, size=1),
        Layout(
            render_suggestions(console, suggestions, width, content_height),
            size=content_height,
        ),
        Layout(line(f"You decide in League. {prompt_message}", "bold"), size=1),
    ]
    if errors:
        parts.append(Layout(_render_error_panel(errors, width), size=error_height))
    layout = Layout(name="champ_select")
    layout.split_column(*parts)
    return layout


def _live_game_layout(
    account,
    settings,
    events,
    match_data,
    errors,
    prompt_message,
    suggestions=None,
    history_status=None,
):
    if suggestions:
        return _champ_select_layout(
            suggestions, errors, prompt_message, history_status,
        )

    width = console.size.width
    height = console.size.height
    header_height = 3
    error_height = _error_panel_height(errors, width)
    body_height = max(3, height - header_height - error_height - 1)
    parts = [
        Layout(Panel(
            "[bold magenta]LoL Picker · Live game[/]", border_style="magenta", padding=(0, 2),
        ), size=header_height),
        Layout(name="live_body", size=body_height),
        Layout(line(prompt_message, "bold"), size=1),
    ]
    if errors:
        parts.append(Layout(_render_error_panel(errors, width), size=error_height))
    layout = Layout(name="live_root")
    layout.split_column(*parts)
    status = Layout(name="live_status")
    match = Layout(name="live_match")
    if width >= 72:
        status.size = max(28, min(38, width // 3))
        layout["live_body"].split_row(status, match)
    else:
        status.size = max(4, body_height // 2)
        layout["live_body"].split_column(status, match)

    ranking = "matchup" if settings.get("selection_mode", "matchup") == "matchup" else "general"
    status_lines = [
        Text(f"{account.name}#{account.extension} ({account.region.upper()})", style="bold"),
        Text(f"Suggestions only | Ranking: {ranking}"),
        Text(f"History: {history_status or 'not loaded'}"),
        Text("Recent updates", style="bold cyan"),
    ]
    status_lines += [Text(event, style=_event_style(event)) for event in events[-5:]]
    status.update(Panel(Group(*status_lines), title="Live status", border_style="cyan"))

    if match_data:
        title = "Your match"
        lines = [
            Text(text, style="bold" if index < 2 else "")
            for index, text in enumerate(str(match_data).splitlines())
        ]
    else:
        title = "Waiting"
        lines = [Text("Bans, picks and runes appear here when champion select starts.")]
    match.update(Panel(Group(*lines), title=title, border_style="cyan"))
    return layout


class LiveGameScreen:
    """Live game, opened from the menu or by itself when champion select starts."""

    OPENING_GRACE_SECONDS = 1
    ERROR_SECONDS = 35  # An error that persists is reported again every 30 seconds.

    def __init__(self, display, account, settings, history_sync, opened_by_itself=False):
        self.display = display
        self.account = account
        self.settings = settings
        self.history_sync = history_sync
        self.events = []
        self.errors = []
        self.error_at = 0
        self.match_data = None
        self.suggestions = None
        self.leaving = False
        self.size = None
        # Keys meant for the screen that was open must not close this one.
        self.keys_count_from = time.monotonic() + (
            self.OPENING_GRACE_SECONDS if opened_by_itself else 0
        )

    def draw(self):
        self.size = console.size
        self.display.show(_live_game_layout(
            self.account,
            self.settings,
            self.events,
            self.match_data,
            self.errors,
            "ESC or M: back to the menu" if self.display.interactive
            else "Ctrl+C: back to the menu",
            self.suggestions,
            self.history_sync.status_text(),
        ))

    def report(self, message):
        message = str(message)
        if message.startswith("Live match "):
            self.match_data = message
        else:
            self.events.append(message)
            del self.events[:-8]
        self.draw()

    def report_suggestions(self, current):
        self.suggestions = current
        if current:
            self.match_data = None
        self.draw()

    def report_error(self, message):
        self.errors[:] = [message]
        self.error_at = time.monotonic()
        self.events.append("Error occurred; retrying. See the bottom panel.")
        del self.events[:-8]
        self.draw()

    def should_stop(self):
        if self.display.interactive:
            while not self.leaving and (key := keyboard.read()):
                if key in ("esc", "m", "M") and time.monotonic() >= self.keys_count_from:
                    self.leaving = True
        return self.leaving

    def wait(self, seconds):
        """Wait without ignoring the keyboard or a change of window size."""
        end = time.monotonic() + seconds
        while not self.should_stop() and time.monotonic() < end:
            if self.size != console.size:
                self.draw()
            time.sleep(0.03)
        if self.errors and time.monotonic() - self.error_at > self.ERROR_SECONDS:
            self.errors.clear()
            self.draw()

    def run(self):
        with self.display:
            self.report("Live game screen opened.")
            try:
                run_live_mode(
                    self.account,
                    api,
                    self.settings,
                    report=self.report,
                    report_error=self.report_error,
                    should_stop=self.should_stop,
                    sleep=self.wait,
                    report_suggestions=self.report_suggestions,
                    request_sync=self.history_sync.poke,
                )
            except (LCUClientError, RiotApiError, OSError, ValueError) as exc:
                self.errors[:] = [f"Could not start live game mode: {exc}"]
                self.draw()
                if not self.display.interactive:
                    input("Press ENTER to return to the main menu...")
                while self.display.interactive and not self.should_stop():
                    if self.size != console.size:
                        self.draw()
                    time.sleep(0.03)


class AutoLiveGame:
    """Opens Live game over any menu, once per champion select."""

    def __init__(self, display, account, history_sync, watcher):
        self.display = display
        self.account = account
        self.history_sync = history_sync
        self.watcher = watcher

    def pending(self):
        return self.display.interactive and self.watcher.pending()

    def open(self, by_itself=True):
        try:
            settings = load_settings()
        except ValueError:
            settings = default_settings()  # The menu already shows this error.
        try:
            LiveGameScreen(
                self.display, self.account, settings, self.history_sync, by_itself,
            ).run()
        finally:
            self.watcher.mark_seen()


def render_match_history_panel(account, errors):
    try:
        matches = api.user_recent_matches(account, count=10)
    except RiotApiError as exc:
        errors.append(exc.message)
        return Panel("Match history unavailable.", title="Recent matches")
    return render_recent_matches_panel(matches)


def main_menu(account):
    """Run the menu. Return True to change account, or False to exit."""
    errors = []
    with console.status("Loading your latest matches..."):
        try:
            api.sync_history(account, depth=5)
        except RiotApiError as exc:
            errors.append(f"Match history: {exc.message}")
        if api.history.warning:
            errors.append(api.history.warning)
        names = champion_names(api, errors)
        mastery_panel = load_mastery_panel(account, api, errors)
    history_sync = HistorySync(api, account)
    watcher = ClientWatcher(account)
    history_sync.start()
    watcher.start()
    try:
        with Display(console) as display:
            auto_live = AutoLiveGame(display, account, history_sync, watcher)
            return MainMenu(
                display, account, names, mastery_panel, history_sync, auto_live, errors,
            ).run()
    finally:
        watcher.stop()
        history_sync.stop()


class MainMenu:
    FRIENDS_SECONDS = 15
    REDRAW_SECONDS = 0.4
    SLIDE_SECONDS = 8

    def __init__(self, display, account, names, mastery_panel, history_sync, auto_live, errors):
        self.display = display
        self.account = account
        self.names = names
        self.mastery_panel = mastery_panel
        self.history_sync = history_sync
        self.auto_live = auto_live
        self.errors = errors  # Lasting problems.
        self.action_errors = []  # Problems of the last chosen option only.
        self.settings = default_settings()
        self.load_settings()
        self.selected = 0
        self.action_panel = None
        self.client_status = "Connecting"
        self.friends = "Connecting to the League client..."
        self.started = time.monotonic()
        self.next_friends = 0
        self.next_redraw = 0
        self.built = {}

    def load_settings(self):
        self.errors[:] = [
            error for error in self.errors if "live game settings" not in error.casefold()
        ]
        try:
            self.settings = load_settings()
        except ValueError as exc:
            self.errors.append(str(exc))
            self.settings = default_settings()

    def dashboard(self):
        # Rebuild only after a new match was saved or a filter was changed.
        key = (
            api.history.version,
            self.settings.get("queue_filter"), self.settings.get("patch_filter"),
        )
        if key not in self.built:
            self.built = {key: build_dashboard_panels(
                api.match_records(self.account), self.settings, self.names, self.mastery_panel,
            )}
        slides = self.built[key]
        return slides[int((time.monotonic() - self.started) // self.SLIDE_SECONDS) % len(slides)]

    def draw(self):
        sync_error = self.history_sync.error
        if sync_error or self.history_sync.state == "ready":
            # Newer than what the first download reported.
            self.errors[:] = [
                error for error in self.errors if not error.startswith("Match history:")
            ]
        errors = self.errors + ([sync_error] if sync_error else [])
        return _main_layout(
            self.action_panel or self.dashboard(),
            self.friends,
            errors + self.action_errors,
            self.account,
            self.client_status,
            self.history_sync.status_text(),
            self.selected,
            int((time.monotonic() - self.started) * 2),
            self.auto_live.watcher.in_champ_select(),
        )

    def tick(self):
        now = time.monotonic()
        if now >= self.next_friends:
            self.client_status, self.friends = _read_friends(self.account, self.errors)
            self.next_friends = time.monotonic() + self.FRIENDS_SECONDS
        if now >= self.next_redraw:
            self.next_redraw = now + self.REDRAW_SECONDS
            return True
        return False

    def handle(self, key):
        shortcuts = [shortcut for shortcut, _ in MENU_ITEMS]
        if key == "esc":
            self.action_panel = None
            self.action_errors.clear()
        elif key == "enter":
            return self.choose(shortcuts[self.selected])
        elif key in shortcuts:
            keyboard.shortcut_used()
            self.selected = shortcuts.index(key)
            return self.choose(key)
        else:
            self.selected = move(self.selected, key, len(shortcuts))
        return None

    def choose(self, choice):
        """Return True to change account, False to exit, or None to stay."""
        if choice in "06":
            return choice == "6"
        self.action_errors.clear()
        self.action_panel = None
        if choice == "1":
            self.auto_live.open(by_itself=False)
        elif choice == "5":
            settings_menu(api, self.display, self.action_errors, self.auto_live)
            self.action_errors.clear()  # load_settings reports the same problem.
            self.load_settings()
        else:
            self.action_panel = Panel("Loading...", title=MENU_ITEMS[int(choice) - 1][1])
            self.display.show(self.draw())
            self.action_panel = {
                "2": render_most_played_champions,
                "3": render_ranked_stats,
                "4": render_match_history_panel,
            }[choice](self.account, self.action_errors)
        return None

    def run(self):
        return self.display.run(self.draw, self.handle, self.tick, self.auto_live)


# =========================
# MENU OPTIONS
# =========================
def render_most_played_champions(account, errors=None):
    try:
        api.user_champion_data(account, top_n=10)
    except RiotApiError as exc:
        if errors is not None:
            errors.append(exc.message)
            return Panel("Champion mastery data unavailable.", title="Champion mastery")
        return Panel(f"[bold red]{exc.message}[/]", title="Error", border_style="red")

    if not account.champion_pool:
        return Panel(
            "[italic red]No champion mastery data available[/]",
            title="Error",
            border_style="red"
        )

    champions = sorted(
        account.champion_pool,
        key=lambda c: c.mastery_points,
        reverse=True
    )

    table = Table(
        show_header=True,
        header_style="bold cyan",
        expand=True,
        show_lines=False
    )

    table.add_column(
        "Champion",
        style="bold magenta",
        no_wrap=True
    )
    table.add_column(
        "Description",
        overflow="fold",
        ratio=3
    )
    table.add_column(
        "Mastery Points",
        justify="right",
        style="bold green",
        no_wrap=True
    )

    for champ in champions:
        champion_name = Text.assemble(
            (champ.name, "bold"),
            (" — ", "dim"),
            (champ.title, "italic")
        )

        table.add_row(
            champion_name,
            f"{champ.description}\n",
            f"{champ.mastery_points:,}"
        )

    return Panel(
        table,
        title="🏆 Champion mastery",
        border_style="magenta",
        padding=(1, 1)
    )


def render_ranked_stats(user, errors=None):
    try:
        api.user_ranked_data(user)
    except RiotApiError as exc:
        if errors is not None:
            errors.append(exc.message)
            return Panel("Ranked statistics unavailable.", title="Ranked statistics")
        return Panel(f"[bold red]{exc.message}[/]", title="Error", border_style="red")

    table = Table(show_header=True, header_style="bold cyan", expand=True)
    table.add_column("Queue")
    table.add_column("Tier")
    table.add_column("LP", justify="right")
    table.add_column("Win rate", justify="right")

    for ranked in user.ranked_tiers:
        if ranked is None:
            continue

        winrate = f"{ranked.winrate:.1f}%"
        tier_styles = {
            "IRON": "dim white",
            "BRONZE": "yellow",
            "SILVER": "white",
            "GOLD": "bold yellow",
            "PLATINUM": "cyan",
            "EMERALD": "bold green",
            "DIAMOND": "bold blue",
            "MASTER": "bold magenta",
            "GRANDMASTER": "bold bright_magenta",
            "CHALLENGER": "bold bright_cyan",
        }
        tier_text = Text(
            f"{ranked.tier} {ranked.rank}",
            style=tier_styles.get(ranked.tier.upper(), "bold"),
        )
        queue_name = "Solo/Duo" if ranked.queue_type == "RANKED_SOLO_5x5" else "Flex"

        table.add_row(
            queue_name,
            tier_text,
            str(ranked.points),
            winrate
        )

    return Panel(
        table,
        title="📊 Ranked statistics",
        border_style="cyan"
    )


# =========================
# ENTRY POINT
# =========================
def main():
    console.clear()
    account = sign_in_remembered_account() or account_setup_menu()
    while account:
        console.clear()
        if not main_menu(account):
            break
        account = account_setup_menu(exit_label="Back") or account
    console.clear()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass  # Ctrl+C is a normal way to leave.
