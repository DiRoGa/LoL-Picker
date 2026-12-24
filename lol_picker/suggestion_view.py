"""Draws the champion select screen: bans, picks and runes side by side."""

from rich.console import Group
from rich.layout import Layout
from rich.panel import Panel
from rich.text import Text

from lol_picker.suggestions import Evidence


# (minimum games, mark, style, meaning). The marks differ so colour is not the only cue.
# Red is kept for errors and bad results: few games is neither.
RELIABILITY = (
    (20, "●", "bold green", "20+ games"),
    (10, "○", "yellow", "10-19"),
    (0, "·", "white", "under 10: a hint at most"),
)
COLUMN_MIN_WIDTH = 72
FINISHED_WIDTH = 18  # A column with nothing left to decide.
FIRST_PICK_STYLE = "bold reverse bright_magenta"


def reliability(games):
    return next(level for level in RELIABILITY if games >= level[0])


def evidence_text(winrate, games, context="", long=False):
    _, mark, style, _ = reliability(games)
    wins = round(winrate * games)
    if long:
        text = f"{mark} Won {wins} of {games} {context} ({winrate:.0%})"
    else:
        text = f"{mark} {winrate:.0%} {wins}/{games} {context}".rstrip()
    return Text(text, style=style)


def reliability_legend():
    legend = Text("Wins/games  ", style="dim")
    for _, mark, style, meaning in RELIABILITY:
        legend.append(f"{mark} {meaning}  ", style=style)
    return legend


def _evidence_lines(suggestion, width):
    return [
        evidence_text(item.winrate, item.games, item.context, long=width >= 36)
        if isinstance(item, Evidence)
        else Text(item, style="dim")
        for item in suggestion.evidence
    ]


def _champion_lines(suggestions, note, width, highlight_first=False):
    lines = []
    for index, suggestion in enumerate(suggestions, start=1):
        name = f"{index}. {suggestion.champion}"
        if highlight_first and index == 1:
            # A solid bar with a label, so it stands out without colour too.
            label = " BEST" if len(name) + 7 <= width else ""
            name = f" {name}{label.rjust(width - len(name) - 2)} "
            lines.append(Text(name, style=FIRST_PICK_STYLE, no_wrap=True, overflow="crop"))
        else:
            lines.append(Text(name, style="bold"))
        lines += _evidence_lines(suggestion, width)
    if note:
        lines.append(Text(note, style="dim"))
    return lines


def _rune_lines(suggestion, width, full):
    lines = [Text(suggestion.champion, style="bold")]
    if not suggestion.rune_groups:
        return lines + _evidence_lines(suggestion, width)
    main, secondary, shards = suggestion.rune_groups
    if not full:
        return lines + [Text(main[0], style="bold")]
    return lines + _evidence_lines(suggestion, width) + [
        Text.assemble((main[0], "bold"), ", " + ", ".join(main[1:])),
        Text("+ " + ", ".join(secondary)),
        Text("+ " + ", ".join(shards), style="dim"),
    ]


def _height(console, lines, width):
    return sum(len(line.wrap(console, max(1, width))) for line in lines)


def _rune_column(console, suggestions, width, height):
    """Show whole pages while they fit, and only the keystone of the others."""
    short = [_rune_lines(item, width, full=False) for item in suggestions.runes]
    result = []
    for index, item in enumerate(suggestions.runes):
        full = _rune_lines(item, width, full=True)
        rest = [line for lines in short[index + 1:] for line in lines]
        fits = _height(console, result + full + rest, width) <= height
        result += full if fits else short[index]
    if suggestions.rune_note:
        result.append(Text(suggestions.rune_note, style="dim"))
    return result


def render_suggestions(console, suggestions, width, height):
    """Return the champion select content for an area of the given size."""
    layout = Layout(name="suggestions")
    head = [
        Text(suggestions.title, style="bold white", no_wrap=True, overflow="ellipsis"),
        Text(suggestions.basis, style="dim", no_wrap=True, overflow="ellipsis"),
    ]
    legend = reliability_legend()
    legend.no_wrap = True
    legend.overflow = "ellipsis"
    layout.split_column(
        Layout(Group(*head), name="head", size=2),
        Layout(name="columns"),
        Layout(legend, name="legend", size=1),
    )
    body_height = max(1, height - 3)

    if width < COLUMN_MIN_WIDTH:
        # Too narrow for columns: one list, without a ban section once it is over.
        inner = max(1, width - 4)
        lines = []
        if suggestions.bans:
            lines.append(Text("BANS", style="bold cyan"))
            lines += _champion_lines(suggestions.bans, "", inner)
        if suggestions.picks or suggestions.pick_note:
            lines.append(Text("PICKS", style="bold cyan"))
            lines += _champion_lines(
                suggestions.picks, suggestions.pick_note, inner, highlight_first=True,
            )
        lines.append(Text("RUNES", style="bold cyan"))
        room = body_height - 2 - _height(console, lines, inner)
        lines += _rune_column(console, suggestions, inner, room)
        layout["columns"].update(Panel(Group(*lines), border_style="cyan"))
        return layout

    # A finished column shrinks, and the others get its space.
    ban_width = FINISHED_WIDTH if suggestions.ban_done else width * 3 // 10
    picked = suggestions.ban_done and not suggestions.picks
    pick_width = FINISHED_WIDTH + 4 if picked else (width - ban_width) * 45 // 100
    rune_width = width - ban_width - pick_width

    def column(name, lines, size, active):
        return Layout(
            Panel(Group(*lines), title=name, border_style="cyan" if active else "dim"),
            name=name.lower(), size=size,
        )

    layout["columns"].split_row(
        column(
            "Bans", _champion_lines(suggestions.bans, suggestions.ban_note, ban_width - 4),
            ban_width, suggestions.bans,
        ),
        column(
            "Picks",
            _champion_lines(
                suggestions.picks, suggestions.pick_note, pick_width - 4, highlight_first=True,
            ),
            pick_width, suggestions.picks,
        ),
        column(
            "Runes", _rune_column(console, suggestions, rune_width - 4, body_height - 2),
            rune_width, suggestions.runes,
        ),
    )
    return layout
