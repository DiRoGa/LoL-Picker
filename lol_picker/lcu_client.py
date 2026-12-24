import base64
import os
import warnings
from pathlib import Path

import requests
from dotenv import load_dotenv
from urllib3.exceptions import InsecureRequestWarning


class LCUClientError(Exception):
    pass


def account_identity_match(user, summoner):
    if user.puuid and summoner.get("puuid") == user.puuid:
        return "puuid"

    client_riot_id = (
        str(summoner.get("gameName") or "").strip().casefold(),
        str(summoner.get("tagLine") or summoner.get("gameTag") or "").strip().casefold(),
    )
    picker_riot_id = (
        str(user.name or "").strip().casefold(),
        str(user.extension or "").strip().casefold(),
    )
    if all(client_riot_id) and client_riot_id == picker_riot_id:
        return "riot_id"
    return None


def find_lockfile():
    load_dotenv()
    configured_path = os.getenv("LEAGUE_CLIENT_PATH")
    candidates = []
    if configured_path:
        configured = Path(configured_path)
        candidates.append(configured if configured.name.lower() == "lockfile" else configured / "lockfile")
    for root in (
        Path(os.getenv("ProgramFiles", "C:\\Program Files")),
        Path(os.getenv("ProgramFiles(x86)", "C:\\Program Files (x86)")),
        Path("C:\\Riot Games"),
    ):
        candidates.append(root / "Riot Games" / "League of Legends" / "lockfile")
        candidates.append(root / "League of Legends" / "lockfile")

    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise LCUClientError(
        "League client lockfile not found. Set LEAGUE_CLIENT_PATH in .env to the "
        "folder containing the running client's lockfile."
    )


class LCUClient:
    def __init__(self, lockfile_path=None):
        lockfile = Path(lockfile_path) if lockfile_path else find_lockfile()
        try:
            parts = lockfile.read_text(encoding="utf-8").strip().split(":")
        except OSError as exc:
            raise LCUClientError("Could not read the League client lockfile.") from exc
        if len(parts) != 5:
            raise LCUClientError("The League client lockfile has an unexpected format.")

        self.port = parts[2]
        self.protocol = parts[4]
        token = base64.b64encode(f"riot:{parts[3]}".encode("utf-8")).decode("ascii")
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers.update({
            "Authorization": f"Basic {token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        })

    def request(self, method, endpoint):
        """Read from the League client. This app never changes anything in it."""
        if method != "GET":
            raise LCUClientError("LoL Picker only reads from the League client.")
        url = f"{self.protocol}://127.0.0.1:{self.port}{endpoint}"
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", InsecureRequestWarning)
            try:
                response = self.session.request(
                    method,
                    url,
                    timeout=5,
                    verify=False,
                )
            except requests.RequestException as exc:
                raise LCUClientError(
                    "Could not connect to the League client. Check that it is still running."
                ) from exc

        if not response.ok:
            raise LCUClientError(f"The League client rejected the request (HTTP {response.status_code}).")
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError as exc:
            raise LCUClientError("The League client returned an invalid response.") from exc

    def gameflow_phase(self):
        return self.request("GET", "/lol-gameflow/v1/gameflow-phase")

    def current_summoner(self):
        return self.request("GET", "/lol-summoner/v1/current-summoner")

    def friends(self):
        friends = self.request("GET", "/lol-chat/v1/friends")
        if not isinstance(friends, list):
            raise LCUClientError("The League client returned an invalid friends list.")
        return friends

    def champ_select_session(self):
        return self.request("GET", "/lol-champ-select/v1/session")

    def pickable_champion_ids(self):
        ids = self.request("GET", "/lol-champ-select/v1/pickable-champion-ids")
        return {int(champion_id) for champion_id in ids}

    def bannable_champion_ids(self):
        ids = self.request("GET", "/lol-champ-select/v1/bannable-champion-ids")
        return {int(champion_id) for champion_id in ids}

    def rune_pages(self):
        pages = self.request("GET", "/lol-perks/v1/pages")
        return [
            page for page in pages
            if page.get("isEditable", True)
            and len(page.get("selectedPerkIds", [])) == 9
        ]
