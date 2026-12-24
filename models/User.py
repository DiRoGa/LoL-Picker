from dataclasses import dataclass
from models import Api_Request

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


    def set_puuid(self, puuid):
        self.puuid = puuid


    def set_champion_pool(self, id, champion, mastery_points):
        self.champion_pool.append(Champion(champion["version"], id, champion["name"], champion["title"], champion["description"],
                                  champion["info"],champion["image"],champion["tags"],champion["partype"], champion["stats"], mastery_points))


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
        mastery_points: str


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
