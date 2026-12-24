import time

from lol_picker.lcu_client import LCUClient, LCUClientError, account_identity_match
from lol_picker.live_game_data import (
    LiveClientDataClient,
    LiveClientDataError,
    format_live_game_snapshot,
)
from lol_picker.models.Api_Request import RiotApiError
from lol_picker.suggestions import build_suggestions


LIVE_DATA_POLL_INTERVAL = 5
SUGGESTION_POLL_INTERVAL = 2


def run_live_mode(
    user,
    api,
    settings,
    client=None,
    report=print,
    sleep=time.sleep,
    live_data_client=None,
    report_error=None,
    should_stop=None,
    report_suggestions=None,
    request_sync=None,
):
    """Follow the League client and report suggestions. Never acts in the client.

    ``report_suggestions`` gets the current Suggestions, or None to clear them.
    ``request_sync`` is called when newly finished matches should be downloaded.
    """
    if not user.is_logged():
        raise LCUClientError("Sign in to your Riot account before using live game mode.")
    if client is None:
        client = LCUClient()

    current_summoner = client.current_summoner()
    identity_match = account_identity_match(user, current_summoner)
    if identity_match is None:
        raise LCUClientError(
            "The account in the League client does not match the account signed in to LoL Picker."
        )
    if identity_match == "riot_id":
        report(
            "Account identity warning: Riot IDs match, but PUUIDs differ. "
            "Live game mode is continuing with the full Riot ID match."
        )

    report("Live game mode is active.")
    previous_phase = None
    last_error = None
    last_error_at = 0
    next_live_data_poll = 0
    next_suggestion_check = 0
    last_suggestion = None
    prepared = {}

    def show_suggestions(suggestions):
        nonlocal last_suggestion
        if suggestions == last_suggestion:
            return
        last_suggestion = suggestions
        if report_suggestions is not None:
            report_suggestions(suggestions)
        elif suggestions:
            report(str(suggestions))

    def report_retryable_error(error):
        nonlocal last_error, last_error_at
        message = str(error)
        now = time.monotonic()
        if message != last_error or now - last_error_at >= 30:
            error_message = (
                f"Live game is still active; retrying after error: {message}"
            )
            if report_error is None:
                report(error_message)
            else:
                report_error(error_message)
            last_error = message
            last_error_at = now

    try:
        while True:
            try:
                if should_stop is not None and should_stop():
                    report("Live game mode stopped.")
                    break

                phase = client.gameflow_phase()
                if phase != previous_phase:
                    report(f"Client status: {phase or 'Idle'}")
                    previous_phase = phase
                    if phase != "InProgress":
                        next_live_data_poll = 0
                    if phase == "ReadyCheck":
                        report("Match found. Accept it in the League client.")
                    if phase == "ChampSelect":
                        if request_sync is not None:
                            request_sync()
                    else:
                        prepared.clear()
                        next_suggestion_check = 0
                        show_suggestions(None)

                if phase == "ChampSelect" and time.monotonic() >= next_suggestion_check:
                    try:
                        show_suggestions(
                            build_suggestions(user, api, settings, client, prepared)
                        )
                    except (LCUClientError, RiotApiError, OSError, ValueError) as exc:
                        report_retryable_error(exc)
                        next_suggestion_check = time.monotonic() + 5
                    else:
                        next_suggestion_check = (
                            time.monotonic() + SUGGESTION_POLL_INTERVAL
                        )

                if phase == "InProgress" and time.monotonic() >= next_live_data_poll:
                    if live_data_client is None:
                        live_data_client = LiveClientDataClient()
                    try:
                        snapshot = live_data_client.live_game_snapshot()
                    except LiveClientDataError as exc:
                        report_retryable_error(exc)
                    else:
                        report(format_live_game_snapshot(snapshot))
                    next_live_data_poll = (
                        time.monotonic() + LIVE_DATA_POLL_INTERVAL
                    )
            except (LCUClientError, RiotApiError, OSError, ValueError) as exc:
                report_retryable_error(exc)
            sleep(1)
    except KeyboardInterrupt:
        report("Live game mode stopped.")
