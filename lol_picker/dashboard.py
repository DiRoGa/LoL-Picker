import textwrap
from datetime import datetime, timezone

from rich.columns import Columns
from rich.console import Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from lol_picker.history import filter_records, opponent_winrates
from lol_picker.lcu_client import account_identity_match
from lol_picker.live_settings import rank_bans, rank_matchups
from lol_picker.models.Api_Request import RiotApiError
from lol_picker.suggestion_view import evidence_text, reliability_legend


MATCHUP_ROWS = 5
MAX_MATCHUP_ROWS = 15


def _matchup_table(title, title_style, champion_ids, records, names):
    table = Table(expand=True, box=None, padding=(0, 1, 0, 0), pad_edge=False)
    table.add_column(title, header_style=title_style, no_wrap=True, overflow="ellipsis")
    table.add_column("Wins", justify="right", no_wrap=True)
    for champion_id in champion_ids:
        record = records[champion_id]
        table.add_row(
            Text(names.get(champion_id, f"Champion {champion_id}"), style="bold"),
            evidence_text(record["winrate"], record["games"]),
        )
    if not champion_ids:
        table.add_row(Text("Not enough games yet", style="dim"), "")
    return table


class MatchupsPanel:
    """The matchups panel with as many rows as fit in the space it is given."""

    def __init__(self, records, names, basis):
        self.contents = (records, names, basis)

    def __rich_console__(self, console, options):
        limit = MATCHUP_ROWS
        if options.height:
            inner = max(1, options.max_width - 4)
            notes = (reliability_legend(), Text(self.contents[2]))
            used = 4 + sum(len(note.wrap(console, inner)) for note in notes)
            limit = max(1, min(MAX_MATCHUP_ROWS, options.height - used))
            if used + limit > options.height:
                yield render_matchups_panel(*self.contents, limit, short_legend=True)
                return
        yield render_matchups_panel(*self.contents, limit)


def render_matchups_panel(records, names, basis, limit=MATCHUP_ROWS, short_legend=False):
    """Show the lane opponents the player does best and worst against."""
    legend = reliability_legend()
    if short_legend:
        legend.no_wrap, legend.overflow = True, "ellipsis"
    stats = opponent_winrates(records)
    tables = Table.grid(expand=True, padding=(0, 2))
    tables.add_column(ratio=1)
    tables.add_column(ratio=1)
    tables.add_row(
        _matchup_table(
            "Best", "bold green", rank_matchups(stats, limit), stats, names,
        ),
        _matchup_table(
            "Worst", "bold red",
            rank_bans(stats, set(), set(), limit=limit), stats, names,
        ),
    )
    return Panel(
        Group(tables, Text(""), legend, Text(basis, style="dim")),
        title="Your matchups",
        border_style="cyan",
    )


def render_recent_matches_panel(matches):
    if not matches:
        return Panel("No recent matches available.", title="Recent matches")

    cards = []
    for match in matches:
        victory = match["win"]
        result = "WIN" if victory else "LOSS"
        kda = f"{match['kills']}/{match['deaths']}/{match['assists']}"
        cards.append(Panel(
            Text(f"{result}\nKDA {kda}", style="bold green" if victory else "bold red"),
            title=match["champion"],
            border_style="green" if victory else "red",
        ))
    return Panel(
        Columns(cards, equal=True, expand=True),
        title="Recent matches",
        border_style="yellow",
    )


def render_last_match_panel(matches):
    if not matches:
        return Panel("No recent matches available.", title="Last match")

    match = matches[0]
    duration = int(match.get("game_duration", 0))
    result = "WIN" if match["win"] else "LOSS"
    result_style = "bold green" if match["win"] else "bold red"
    game_creation = match.get("game_creation")
    played_at = (
        datetime.fromtimestamp(game_creation / 1000, tz=timezone.utc)
        .astimezone()
        .strftime("%d/%m/%Y %H:%M")
        if game_creation
        else "Unavailable"
    )
    participation = f"{match.get('kill_participation', 0) * 100:.0f}%"

    metrics = Table.grid(expand=True, padding=(0, 2))
    metrics.add_column()
    metrics.add_column()
    metrics.add_column()
    metrics.add_row(
        Panel(
            Text(result, style=result_style),
            title="Result",
            border_style=result_style,
        ),
        Panel(
            Text(f"{match['kills']}/{match['deaths']}/{match['assists']}", style="bold cyan"),
            title="KDA",
            border_style="cyan",
        ),
        Panel(
            Text(participation, style="bold yellow"),
            title="Kill participation",
            border_style="yellow",
        ),
    )

    details = Table.grid(expand=True, padding=(0, 2))
    details.add_column(style="dim")
    details.add_column(style="bold")
    details.add_column(style="dim")
    details.add_column(style="bold")
    details.add_row(
        "Lane", str(match.get("position", "Unknown")).title(),
        "Duration", f"{duration // 60}:{duration % 60:02d}",
    )
    details.add_row(
        "CS", str(match.get("cs", 0)),
        "Gold", f"{match.get('gold', 0):,}",
    )
    details.add_row(
        "Level", str(match.get("champion_level", 0)),
        "Played", played_at,
    )
    return Panel(
        Group(
            Text(match["champion"], style="bold magenta"),
            metrics,
            details,
        ),
        title="Last match summary",
        border_style="yellow",
        padding=(1, 2),
    )


def render_mastery_panel(champions, limit=5):
    if not champions:
        return Panel("No champion mastery data available.", title="Champion mastery")

    top_champions = sorted(
        champions,
        key=lambda champion: champion.mastery_points,
        reverse=True,
    )[:limit]
    rows = []
    for champion in top_champions:
        level = champion.mastery_level or "Unknown"
        points_required = (
            champion.points_since_last_level + champion.points_until_next_level
        )
        progress = (
            f"{champion.points_since_last_level / points_required:.0%}"
            if points_required > 0
            else "N/A"
        )
        last_played = (
            datetime.fromtimestamp(
                champion.last_play_time / 1000,
                tz=timezone.utc,
            ).astimezone().strftime("%Y-%m-%d")
            if champion.last_play_time > 0
            else "Never"
        )
        rows.extend([
            Text(
                f"{champion.name}  |  Level {level}  |  "
                f"{champion.mastery_points:,} mastery points",
                style="bold magenta",
            ),
            Text(
                f"Level progress: {progress}  |  Tokens: {champion.tokens_earned}  |  "
                f"Chest: {'Earned' if champion.chest_granted else 'Not earned'}  |  "
                f"Last played: {last_played}",
                style="dim",
            ),
        ])
    return Panel(
        Group(*rows),
        title="Champion mastery - top champions",
        border_style="magenta",
    )


def champion_names(api, errors):
    """Return {champion_id: name}; empty if the champion list cannot be loaded."""
    try:
        return {
            champion_id: champion["display_name"]
            for champion_id, champion in api.champion_catalog().items()
        }
    except RiotApiError as exc:
        errors.append(f"Champion names: {exc.message}")
        return {}


def load_mastery_panel(user, api, errors):
    try:
        api.user_champion_data(user)
    except RiotApiError as exc:
        errors.append(f"Champion mastery: {exc.message}")
        return Panel("Champion mastery data unavailable.", title="Champion mastery")
    return render_mastery_panel(user.champion_pool)


def build_dashboard_panels(records, settings, names, mastery_panel):
    """Build the rotating panels from the saved matches, without using the network."""
    counted, filters = filter_records(records, settings)
    return [
        MatchupsPanel(counted, names, f"{len(counted)} games: {filters}"),
        render_last_match_panel(records),
        mastery_panel,
    ]


def tip_pages(tips, width):
    """Return [(title, lines)] to show one after another, two lines at most each.

    A tip that does not fit whole takes two pages: the advice and then its figure.
    """
    pages = []
    for tip in tips:
        title = "Tip from your games" if tip.from_games else "Tip"
        advice = [Text(text, style="bold") for text in textwrap.wrap(tip.advice, width)]
        figure = [Text(text, style="dim") for text in textwrap.wrap(tip.figure, width)]
        if len(advice) + len(figure) <= 2:
            pages.append((title, advice + figure))
        else:
            pages += [(title, advice), (title, figure)]
    return pages


def render_tips_panel(tips, width, turn=0):
    """Show one tip. The next ``turn`` shows the next one."""
    pages = tip_pages(tips, max(10, width - 4))
    title, lines = pages[turn % len(pages)]
    return Panel(Group(*lines), title=title, border_style="magenta")


def render_friends_panel(friends, width, offset=0):
    if isinstance(friends, str):
        message = friends
    elif not friends:
        message = "No friends online"
    else:
        message = "   |   ".join(friends)

    message = f"Online: {message}"
    if len(message) > width:
        scroll_text = f"{message}     |     "
        start = offset % len(scroll_text)
        visible = (scroll_text + scroll_text)[start:start + width]
    else:
        visible = message.center(width)
    return Panel(
        Text(visible, style="bold green"),
        title="Online friends",
        border_style="green",
        padding=(0, 1),
    )


def get_connected_friend_names(client, user, status_messages=None):
    current_summoner = client.current_summoner()
    identity_match = account_identity_match(user, current_summoner)
    if identity_match is None:
        client_name = current_summoner.get("gameName")
        client_tag = current_summoner.get("tagLine") or current_summoner.get("gameTag")
        client_account = (
            f"{client_name}#{client_tag}"
            if client_name and client_tag
            else "Unknown"
        )
        raise ValueError(
            "The League client is signed in to a different account. "
            f"League client: {client_account}; "
            f"LoL Picker: {user.name}#{user.extension}."
        )
    if identity_match == "riot_id":
        warning = (
            "Account identity warning: Riot IDs match, but PUUIDs differ. "
            "Friends and live game mode are using the full Riot ID match."
        )
        if status_messages is not None and warning not in status_messages:
            status_messages.append(warning)

    names = []
    for friend in client.friends():
        availability = str(friend.get("availability", "")).casefold()
        if availability in ("", "offline", "mobile"):
            continue
        game_name = friend.get("gameName")
        game_tag = friend.get("gameTag")
        if game_name and game_tag:
            names.append(f"{game_name}#{game_tag}")
        else:
            names.append(friend.get("name") or friend.get("displayName") or "Player")
    return sorted(names, key=str.casefold)
