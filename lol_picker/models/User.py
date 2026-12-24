from dataclasses import dataclass

class User:
    def __init__(self, *args):
        self.region = args[0]
        self.name = args[1]
        self.extension = args[2]
        self.puuid = ""
        self.level = args[4]
        self.icon = args[3]
        self.champion_pool = list()
        self.ranked_tiers = tuple()
        self.in_games = list()

    def __str__(self):
        return f"{self.name}#{self.extension} ({self.region})"

    def is_logged(self):
        return bool(self.puuid)

    def set_puuid(self, puuid):
        self.puuid = puuid


    def set_champion_pool(self, id, champion, mastery_points, mastery_data=None):
        mastery_data = mastery_data or {}
        self.champion_pool.append(Champion(
            champion["version"],
            id,
            champion["name"],
            champion["title"],
            champion["description"],
            champion["info"],
            champion["image"],
            champion["tags"],
            champion["partype"],
            champion["stats"],
            mastery_points,
            int(mastery_data.get("championLevel", 0)),
            int(mastery_data.get("championPointsSinceLastLevel", 0)),
            int(mastery_data.get("championPointsUntilNextLevel", 0)),
            int(mastery_data.get("tokensEarned", 0)),
            bool(mastery_data.get("chestGranted", False)),
            int(mastery_data.get("lastPlayTime", 0)),
        ))


    def set_ranked_tiers(self, soloq_data, flexq_data):
        self.ranked_tiers = (soloq_data, flexq_data)


@dataclass
class RankedTier:
    queue_type: str
    tier: str
    rank: str
    points: int
    wins: int
    losses: int

    @property
    def winrate(self):
        total = self.wins + self.losses
        return (self.wins / total * 100) if total else 0.0

    @classmethod
    def from_api(cls, is_inactive, data: dict):
        if is_inactive:
            return None

        return cls(
            queue_type=data["queueType"],
            tier=data["tier"],
            rank=data["rank"],
            points=data["leaguePoints"],
            wins=data["wins"],
            losses=data["losses"]
        )


@dataclass
class Champion:
        version: str
        id: str
        name: str
        title: str
        description: str
        info: str
        image: str
        tags: str
        partype: str
        stats: str
        mastery_points: int
        mastery_level: int = 0
        points_since_last_level: int = 0
        points_until_next_level: int = 0
        tokens_earned: int = 0
        chest_granted: bool = False
        last_play_time: int = 0


class Match:
    def __init__(self, id, players):
        self.id = id
        self.teams = self.__set_team(players)


    def __set_team(self, players):
        blue_side = Team(players[5:], "blue_side")
        red_side = Team(*players[:5], "red_side")

        return {
            "blue_side" : blue_side,
            "red_side" : red_side
        }


class Team:
    def __init__(self, players, team_side):
        self.players = players
        self.team_side = team_side
