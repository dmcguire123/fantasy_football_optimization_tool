"""The live league table: live re-ranking, settled places, and odds."""

import random

from ffopt.live_table import build_live_table, live_result, settled_status


# A six-team league in its final regular-season week, top two make the
# playoffs. Records are as ESPN settled them before this week.
def team(team_id, name, wins, losses, points_for, seed):
    return {
        "id": team_id,
        "name": name,
        "playoffSeed": seed,
        "record": {"overall": {"wins": wins, "losses": losses, "ties": 0,
                               "pointsFor": points_for}},
    }


def side(team_id, points, projected):
    return {"teamId": team_id, "totalPointsLive": points,
            "totalProjectedPointsLive": projected}


def matchup(matchup_id, home, away, week=10, winner="UNDECIDED"):
    return {"id": matchup_id, "matchupPeriodId": week, "playoffTierType": "NONE",
            "winner": winner, "home": home, "away": away}


def payload(scores):
    (a, b), (c, d), (e, f) = scores
    return {
        "scoringPeriodId": 10,
        "status": {"currentMatchupPeriod": 10},
        "settings": {
            "name": "Test League",
            "scheduleSettings": {"matchupPeriodCount": 10, "playoffTeamCount": 2,
                                 "playoffSeedingRule": "TOTAL_POINTS_SCORED"},
        },
        "teams": [
            team(1, "Alpha", 7, 2, 1000.0, 1),
            team(2, "Bravo", 6, 3, 990.0, 2),
            team(3, "Charlie", 6, 3, 980.0, 3),
            team(4, "Delta", 3, 6, 900.0, 4),
            team(5, "Echo", 2, 7, 950.0, 5),
            team(6, "Foxtrot", 2, 7, 940.0, 6),
        ],
        "schedule": [
            matchup(90, side(1, 99, 99), side(6, 99, 99), week=9, winner="HOME"),
            matchup(101, side(1, a, 110.0), side(4, b, 100.0)),
            matchup(102, side(2, c, 110.0), side(3, d, 110.0)),
            matchup(103, side(5, e, 100.0), side(6, f, 100.0)),
        ],
    }


def build(scores, **kwargs):
    return build_live_table(payload(scores), my_team_id=1, simulations=500,
                            rng=random.Random(7), **kwargs)


def row_for(body, team_id):
    return next(r for r in body["standings"] if r["team_id"] == team_id)


def test_live_result_waits_for_kickoff():
    assert live_result(0, 0) is None
    assert live_result(12.5, 3.0) == "W"
    assert live_result(3.0, 12.5) == "L"
    assert live_result(8.0, 8.0) == "T"


def test_before_kickoff_the_table_is_the_settled_standings():
    body = build([(0, 0), (0, 0), (0, 0)])

    assert body["kicked_off"] is False
    assert [r["team_id"] for r in body["standings"]] == [1, 2, 3, 4, 5, 6]
    assert all(r["movement"] == 0 for r in body["standings"])
    assert body["standings"][0]["is_me"] is True


def test_a_live_lead_moves_a_team_into_the_playoff_places():
    # Charlie leads Bravo, so Charlie goes to 7 wins and takes 2nd.
    body = build([(10, 5), (20, 40), (0, 0)])

    charlie = row_for(body, 3)
    bravo = row_for(body, 2)
    assert charlie["position"] == 2 and charlie["zone"] == "playoff"
    assert charlie["movement"] == 1
    assert charlie["record"] == "7-3"
    assert charlie["points_for"] == 1020.0
    assert bravo["position"] == 3 and bravo["zone"] == ""
    assert bravo["live_result"] == "L"


def test_points_break_a_tie_on_wins_in_the_bottom_two():
    # Echo and Foxtrot are both 2-7; Foxtrot leads, goes to 3 wins, and
    # Delta (3-7 if losing) is above Echo but level with Foxtrot on wins.
    body = build([(50, 10), (0, 0), (10, 30)])

    order = [r["team_id"] for r in body["standings"]]
    assert order[-1] == 5
    assert row_for(body, 5)["zone"] == "bottom"
    # Foxtrot 3-7 with 970 points vs Delta 3-7 with 910: Foxtrot is above.
    assert order.index(6) < order.index(4)
    assert row_for(body, 4)["zone"] == "bottom"


def test_settled_places_use_wins_only():
    ranges = {1: [7, 8], 2: [6, 7], 3: [6, 7], 4: [3, 4], 5: [2, 3], 6: [2, 3]}

    assert settled_status(1, ranges, 2)["clinched_playoffs"] is False
    assert settled_status(4, ranges, 2)["eliminated"] is True
    assert settled_status(4, ranges, 2)["safe_from_bottom"] is False
    assert settled_status(2, ranges, 2)["safe_from_bottom"] is True


def test_a_settled_matchup_is_not_counted_twice():
    body = build([(0, 0), (0, 0), (0, 0)])

    assert [m["matchup_id"] for m in body["matchups"]] == [101, 102, 103]
    assert row_for(body, 1)["record"] == "7-2"


def test_odds_add_up_to_the_places_available():
    body = build([(30, 20), (15, 15), (5, 25)])

    total_playoff = sum(r["playoff_odds"] for r in body["standings"])
    total_bottom = sum(r["bottom_odds"] for r in body["standings"])
    assert abs(total_playoff - 2) < 1e-9
    assert abs(total_bottom - 2) < 1e-9
    # Delta cannot reach the top two however its game goes.
    assert row_for(body, 4)["playoff_odds"] == 0


def test_a_finished_game_is_certain():
    # Projections equal to the score mean nothing is left to play.
    data = payload([(0, 0), (0, 0), (0, 0)])
    for raw in data["schedule"][1:]:
        for key in ("home", "away"):
            raw[key]["totalPointsLive"] = raw[key]["totalProjectedPointsLive"]
    data["schedule"][2]["away"]["totalPointsLive"] = 120.0
    data["schedule"][2]["away"]["totalProjectedPointsLive"] = 120.0

    body = build_live_table(data, simulations=200, rng=random.Random(1))

    assert row_for(body, 3)["playoff_odds"] == 1.0
    assert row_for(body, 2)["playoff_odds"] == 0.0
