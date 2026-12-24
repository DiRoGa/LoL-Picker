from rich.console import Group
from rich.layout import Layout
from rich.panel import Panel
from rich.text import Text

from lol_picker.history import PATCH_FILTERS, QUEUE_FILTERS
from lol_picker.lcu_client import LCUClient, LCUClientError
from lol_picker.live_settings import LANES, load_settings, save_settings
from lol_picker.models.Api_Request import RiotApiError
from lol_picker.tui import first_visible, keyboard, line, move, row


RETURN_TO_MAIN = "main_menu"
BACK = "back"
RUNE_STYLES = {
    8000: "Precision", 8100: "Domination", 8200: "Sorcery", 8300: "Inspiration", 8400: "Resolve",
}
FILTERS = {
    "6": ("queue_filter", QUEUE_FILTERS),
    "7": ("patch_filter", PATCH_FILTERS),
}


def _next_filter(options, value, step=1):
    keys = list(options)
    return keys[(keys.index(value) + step) % len(keys)] if value in keys else keys[0]


def _sorted_champions(catalog):
    return sorted(
        catalog.items(),
        key=lambda item: item[1]["display_name"].casefold(),
    )


def _plain(text):
    return "".join(character for character in text.casefold() if character.isalnum())


def search_champions(champions, query):
    """Return the matching champions: names that start with the text come first.

    Spaces and punctuation do not matter, so "kaisa" finds Kai'Sa.
    """
    wanted = _plain(query)
    if not wanted:
        return list(champions)
    ranked = []
    for champion in champions:
        name = champion[1]["display_name"]
        if _plain(name).startswith(wanted):
            ranked.append((0, champion))
        elif any(_plain(word).startswith(wanted) for word in name.split()):
            ranked.append((1, champion))
        elif wanted in _plain(name) or wanted in _plain(champion[1]["name"]):
            ranked.append((2, champion))
    return [champion for _, champion in sorted(ranked, key=lambda item: item[0])]


def _names(champions):
    return " > ".join(champion.get("name", "Unknown") for champion in champions)


class SettingsScreens:
    """Every change is saved at once, so leaving at any moment loses nothing."""

    def __init__(self, api, display, settings, interrupt=None):
        self.api = api
        self.display = display
        self.settings = settings
        self.interrupt = interrupt
        self.message = Text()

    # ----- shared parts -----
    def _run(self, draw, handle):
        def handle_key(key):
            self.message = Text()
            return handle(key)

        return self.display.run(draw, handle_key, interrupt=self.interrupt)

    def _draw(self, title, lines, hint):
        layout = Layout()
        layout.split_column(
            Layout(Panel(Group(*lines), title=title, border_style="magenta"), name="content"),
            Layout(self.message or Text(" "), size=1),
            Layout(line(hint, "dim"), size=1),
        )
        return layout

    def _say(self, message):
        self.message = line(message, "bold green")

    def _fail(self, message):
        self.message = line(message, "bold red")

    def _save(self, message):
        try:
            save_settings(self.settings)
        except OSError as exc:
            self._fail(f"Not saved: {exc}")
        else:
            self._say(message)

    def _priorities(self, key):
        priorities = self.settings.get(key)
        if not isinstance(priorities, dict):
            priorities = self.settings[key] = {}
        return priorities

    def _choose(self, title, rows, choose, hint, back=BACK, change=None):
        """Show a numbered list. ``rows`` returns [(shortcut, label, heading)] on every draw."""
        index = 0

        def draw():
            lines = []
            selected = 0
            for position, (shortcut, label, heading) in enumerate(rows()):
                if heading:
                    lines.append(line(heading, "bold cyan"))
                if position == index:
                    selected = len(lines)
                lines.append(row(f"{shortcut}. {label}", position == index))
            room = max(1, self.display.console.size.height - 4)
            start = first_visible(selected, len(lines), room)
            return self._draw(title, lines[start:start + room], hint)

        def handle(key):
            nonlocal index
            shortcuts = [item[0] for item in rows()]
            if key in ("esc", "0"):
                keyboard.shortcut_used()
                return back
            if key in ("m", "M"):
                return RETURN_TO_MAIN
            if key in shortcuts:
                keyboard.shortcut_used()
                index = shortcuts.index(key)
                return choose(key)
            if key == "enter":
                return back if shortcuts[index] == "0" else choose(shortcuts[index])
            if key in ("left", "right") and change:
                change(shortcuts[index], 1 if key == "right" else -1)
            else:
                index = move(index, key, len(shortcuts))
            return None

        return self._run(draw, handle)

    # ----- main settings screen -----
    def _main_rows(self):
        mode = self.settings.get("selection_mode", "matchup")

        def summary(key):
            priorities = self._priorities(key)
            return "; ".join(
                f"{lane_name}: {_names(priorities[lane])}"
                for lane, lane_name in LANES.values() if priorities.get(lane)
            ) or "none yet"

        def filter_label(key, options):
            return options.get(self.settings.get(key), options["all"])[0]

        def mark(name):
            return "(x)" if mode == name else "( )"

        return [
            ("1", f"{mark('matchup')} Win rate vs. lane opponent", "Pick suggestions"),
            ("2", f"{mark('general')} General win rate", ""),
            ("3", f"Champion priorities, to break ties | {summary('champion_priority')}", ""),
            ("4", f"Rune page for a champion | {len(self.settings.get('runes', {}))} saved",
             "Rune suggestions"),
            ("5", f"Ban list, when history is short | {summary('ban_priority')}",
             "Ban suggestions"),
            ("6", f"Queue: < {filter_label('queue_filter', QUEUE_FILTERS)} >",
             "Games that count"),
            ("7", f"Patch: < {filter_label('patch_filter', PATCH_FILTERS)} >", ""),
            ("0", "Return to main menu", " "),
        ]

    def _change_filter(self, shortcut, step):
        if shortcut in FILTERS:
            key, options = FILTERS[shortcut]
            self.settings[key] = _next_filter(options, self.settings.get(key), step)
            self._save(f"Saved: {options[self.settings[key]][0]}")

    def _main_choice(self, choice):
        result = None
        try:
            if choice in ("1", "2"):
                self.settings["selection_mode"] = "matchup" if choice == "1" else "general"
                self._save("Saved")
            elif choice == "3":
                result = self.lanes("champion_priority", "Champion priorities")
            elif choice == "4":
                result = self.runes()
            elif choice == "5":
                result = self.lanes("ban_priority", "Ban list")
            else:
                self._change_filter(choice, 1)
        except (RiotApiError, LCUClientError, OSError, ValueError) as exc:
            self._fail(f"Error: {exc}")
        return RETURN_TO_MAIN if result == RETURN_TO_MAIN else None

    def main(self):
        return self._choose(
            "Settings: LoL Picker only suggests, you act in League",
            self._main_rows,
            self._main_choice,
            "↑↓ move   ENTER or number choose   ←→ change queue/patch   ESC back",
            back=RETURN_TO_MAIN,
            change=self._change_filter,
        )

    # ----- champions -----
    def champions(self, title, choose, mark, intro=lambda: ""):
        """Search a champion by typing. ``choose(id, details)`` returns None to stay."""
        champions = _sorted_champions(self.api.champion_catalog())
        query = ""
        index = 0

        def visible():
            matches = search_champions(champions, query)
            rows = max(1, self.display.console.size.height - 7)
            return matches, first_visible(index, len(matches), rows), rows

        def draw():
            matches, start, rows = visible()
            lines = [
                line(intro(), "bold"),
                Text.assemble(("Search: ", "bold cyan"), (query, "bold"), ("_", "blink")),
                line(f"{len(matches)} champions", "dim"),
            ]
            for offset, (champion_id, details) in enumerate(matches[start:start + rows]):
                number = f"{offset + 1}." if offset < 9 else "  "
                marked = mark(int(champion_id))
                lines.append(row(
                    f"{number} {details['display_name']}{f'  [{marked}]' if marked else ''}",
                    start + offset == index,
                    "bold green" if marked else "",
                ))
            if not matches:
                lines.append(line("  No champion has that name.", "yellow"))
            return self._draw(
                title, lines, "Type a name   ↑↓ move   ENTER or 1-9 choose   ESC clear/back",
            )

        def handle(key):
            nonlocal query, index
            matches, start, rows = visible()
            position = None
            if key == "0" or (key == "esc" and not query):
                keyboard.shortcut_used()
                return BACK
            if key == "esc":
                query, index = "", 0
            elif key == "backspace":
                query, index = query[:-1], 0
            elif key == "enter":
                position = index
            elif len(key) == 1 and key in "123456789":
                keyboard.shortcut_used()
                position = start + int(key) - 1
                if int(key) > rows:
                    position = None
            elif len(key) == 1 and key.isprintable():
                query, index = query + key, 0
            else:
                index = move(index, key, len(matches), rows)
            if position is None or position >= len(matches):
                return None
            champion_id, details = matches[position]
            # Back to the whole list, with the chosen champion still selected.
            query = ""
            index = champions.index(matches[position])
            return choose(int(champion_id), details)

        return self._run(draw, handle)

    # ----- priorities -----
    def lanes(self, key, title):
        def rows():
            priorities = self._priorities(key)
            return [
                (shortcut, f"{lane_name}: {_names(priorities.get(lane, [])) or 'none yet'}", "")
                for shortcut, (lane, lane_name) in LANES.items()
            ] + [("0", "Back", " ")]

        return self._choose(
            title, rows, lambda choice: self.edit_lane(key, title, *LANES[choice]),
            "↑↓ move   ENTER or number choose   ESC back   M main menu",
        )

    def edit_lane(self, key, title, lane, lane_name):
        def current():
            return self._priorities(key).setdefault(lane, [])

        def mark(champion_id):
            return next((
                f"{index}" for index, champion in enumerate(current(), start=1)
                if int(champion["champion_id"]) == champion_id
            ), "")

        def toggle(champion_id, details):
            priority = current()
            position = mark(champion_id)
            if position:
                priority.pop(int(position) - 1)
                self._save(f"Removed {details['display_name']}")
            else:
                priority.append({"champion_id": champion_id, "name": details["name"]})
                self._save(f"Added {details['display_name']}")

        self.champions(
            f"{title}: {lane_name}", toggle, mark,
            lambda: f"Your order: {_names(current()) or 'nobody yet'}",
        )
        # None keeps the lane list open.

    # ----- runes -----
    def runes(self):
        def mark(champion_id):
            return "saved page" if str(champion_id) in self.settings["runes"] else ""

        return self.champions(
            "Rune page for a champion", self.choose_page, mark,
            lambda: "Choose the champion, then one of your pages from League.",
        )

    def choose_page(self, champion_id, details):
        name = details["display_name"]
        try:
            client = LCUClient()
            try:
                pages = client.rune_pages()
            finally:
                client.session.close()
        except (LCUClientError, OSError, ValueError) as exc:
            self._fail(f"Error: {exc}")
            return None
        if not pages:
            self._fail("There are no editable rune pages in League.")
            return None

        def rows():
            return [
                (
                    str(number),
                    f"{page.get('name', 'Unnamed')} ("
                    + " + ".join(
                        RUNE_STYLES.get(page.get(style), "Unknown")
                        for style in ("primaryStyleId", "subStyleId")
                    ) + ")",
                    "",
                )
                for number, page in enumerate(pages, start=1)
            ] + [("0", "Back", " ")]

        def save(choice):
            page = pages[int(choice) - 1]
            self.settings["runes"][str(champion_id)] = {
                "primaryStyleId": int(page["primaryStyleId"]),
                "subStyleId": int(page["subStyleId"]),
                "selectedPerkIds": [int(perk_id) for perk_id in page["selectedPerkIds"]],
            }
            self._save(f"Saved. This page will be suggested for {name}.")
            return BACK

        result = self._choose(
            f"Page for {name}", rows, save,
            "↑↓ move   ENTER or number choose   ESC back   M main menu",
        )
        return RETURN_TO_MAIN if result == RETURN_TO_MAIN else None


def settings_menu(api, display, errors=None, interrupt=None):
    try:
        settings = load_settings()
    except ValueError as exc:
        if errors is not None:
            errors.append(str(exc))
        return
    SettingsScreens(api, display, settings, interrupt).main()
