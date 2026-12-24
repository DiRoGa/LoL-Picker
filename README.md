# LoL Picker

A terminal app for League of Legends that suggests picks, bans and runes from **your own match history**. It only suggests: you make every decision in the League client.

![Champion select: picks and runes against the lane opponent](docs/images/champ-select-pick.png)

> [!NOTE]
> Work in progress. The app has been tested with simulated data, but not yet in a real champion select. All the screenshots here use made-up data.

## Features

- **Champion select suggestions**: up to three picks, bans and rune pages, each with the wins and games behind it.
- **Opens by itself**: when champion select starts, the suggestions replace whatever menu you were in.
- **Honest about small samples**: a champion with one lucky win does not beat one with a solid record, and every result is marked by how many games it has.
- **Your matchups**: the lane opponents you do best and worst against.
- **Account overview**: last match, recent matches, ranked statistics and champion mastery.
- **Online friends**: a bar with the friends connected in the League client.
- **Read-only**: it never accepts a match, picks, bans or changes your runes. The code that talks to the client refuses anything but read requests.

## Screenshots

### Main menu

The panel on the right rotates between your matchups, your last match and your champion mastery.

![Main menu with the matchups panel](docs/images/main-menu.png)

### Ban phase

While it is your turn to ban, you see bans, picks and runes side by side.

![Champion select during the ban phase](docs/images/champ-select-ban.png)

### During a match

Only your own data is shown: no information about the other players.

![Live match panel](docs/images/live-match.png)

### Settings

![Settings menu](docs/images/settings.png)

## Requirements

- Windows
- Python 3.10 or newer
- A [Riot API key](https://developer.riotgames.com/)
- The League client, signed in to the same account, for live suggestions and the friends bar. Statistics work without it.

## Installation

Run these commands in PowerShell:

```powershell
git clone https://github.com/DiRoGa/LoL-Picker.git
cd LoL-Picker\lol_picker
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
notepad .env
```

In `.env`, write your key after `API_KEY=` and save the file:

| Variable | Required | Value |
| --- | --- | --- |
| `API_KEY` | Yes | Your Riot API key. Development keys expire after 24 hours. |
| `LEAGUE_CLIENT_PATH` | No | The League of Legends folder, if it is not in a standard place. |

Never share or commit your `.env` file.

## Usage

From the `lol_picker` folder:

```powershell
.venv\Scripts\python.exe menu.py
```

The first time, choose your region and enter your Riot ID as `GameName#Tag`. The app remembers the account and downloads up to your last 500 matches in the background, so suggestions improve during the first minutes.

| Key | Action |
| --- | --- |
| `↑` `↓` | Move |
| `Enter` or a number | Open or choose |
| `←` `→` | Change the queue or patch filter in Settings |
| `Esc` | Go back |
| `M` | Return to the main menu from Live game and most Settings screens |

### Settings

| Option | What it does |
| --- | --- |
| Win rate vs. lane opponent / General win rate | How picks are ranked |
| Champion priorities | Your order for each lane, used to break ties |
| Rune page for a champion | Always suggest one of your League rune pages for that champion |
| Ban list | Completes the ban suggestions when your history is short |
| Queue and Patch | Which games count |

## How suggestions work

- **Picks** are the available champions with the best results in your lane. Once the lane opponent is known, your games against that champion move the ranking up or down.
- **Bans** are the lane opponents you do worst against, leaving out champions your teammates want to play.
- **Runes** are the page that has worked best for you on each champion, unless you saved one in Settings.

Win rates over a few games are mostly luck, so they are adjusted before ranking: the fewer the games, the closer a result stays to your average. The screen always shows the real wins and games, with a mark:

| Mark | Games |
| --- | --- |
| `●` | 20 or more |
| `○` | 10 to 19 |
| `·` | Fewer than 10: a hint at most |

If the client does not show enemy lanes, the app may guess your opponent from the lanes seen in your past matches. The guess is labelled as likely.

Suggestions come only from champions you have already played, so a new account has little to show.

## Privacy

- Your settings, remembered account and match history stay on your PC, in `%LOCALAPPDATA%\LoLPicker`.
- The names of other players are not saved, and neither is your API key.
- The app connects only to the Riot API, Riot's public champion data and the League client on your own PC.

## Tests

The tests use simulated data and never contact Riot or a real client. From the `lol_picker` folder:

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests
```

## Project structure

The current app is in [`lol_picker`](lol_picker). The Python files outside that folder belong to an earlier version, which worked differently.

| File | Purpose |
| --- | --- |
| [`menu.py`](lol_picker/menu.py) | Entry point, main menu and Live game screen |
| [`suggestions.py`](lol_picker/suggestions.py) | Pick, ban and rune suggestions |
| [`live_settings.py`](lol_picker/live_settings.py) | Saved settings and ranking formulas |
| [`history.py`](lol_picker/history.py) | Local match history and statistics |
| [`lcu_client.py`](lol_picker/lcu_client.py) | Read-only access to the League client |
| [`models/Api_Request.py`](lol_picker/models/Api_Request.py) | Riot API requests |

## Legal

LoL Picker is an unofficial project. It is not endorsed by or affiliated with Riot Games. League of Legends and Riot Games are trademarks of Riot Games, Inc.
