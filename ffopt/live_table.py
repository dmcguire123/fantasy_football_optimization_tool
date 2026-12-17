"""
Live league table.

Takes the standings as ESPN last settled them and lays this week's live
scores on top: whoever is ahead right now is counted as winning, and the
points scored so far are added to each team's points for. The table is then
re-ranked the way the league seeds its playoffs (wins, then total points), so
teams move in and out of the playoff places and the bottom two as the games
go on.

It also reports, for each team:

- Playoff and bottom-two odds, from simulating the rest of this week (each
  side's live projection, with a spread that shrinks as the week is played)
  and any regular-season weeks after it.
- Whether a playoff place, or a bottom-two finish, is already settled. These
  come from best and worst cases on wins alone, so they are never claimed
  early; a place that only points can still decide is left open.
"""

import math
import random

from .winprob import WEEKLY_SCORE_STDDEV


# How many simulated finishes the odds are based on. 4,000 keeps each
# percentage within about a point and a half, and runs in well under a second.
SIMULATIONS = 4000

# The league's bottom group. Fixed at two because that is what this league
# tracks; ESPN has no setting for it.
BOTTOM_COUNT = 2

# What a team scores in a week it has not started, when nothing better is
# known: its season average, with the league-typical spread.
DEFAULT_WEEKLY_POINTS = 110.0


# ---------- Reading ESPN's payload ----------


# The team's display name, falling back to location + nickname on older
# leagues.
def team_name(raw_team):
    name = raw_team.get("name")
    if name:
        return name
    parts = [raw_team.get("location") or "", raw_team.get("nickname") or ""]
    joined = " ".join(p for p in parts if p).strip()
    return joined or f"Team {raw_team.get('id')}"


# Owner display names for a team, from the league's member list.
def owner_names(raw_team, members_by_id):
    names = []
    for owner_id in raw_team.get("owners") or []:
        member = members_by_id.get(owner_id) or {}
        first = member.get("firstName") or ""
        last = member.get("lastName") or ""
        full = f"{first} {last}".strip()
        if full:
            names.append(full)
        elif member.get("displayName"):
            names.append(member["displayName"])
    return names


# One side of a matchup: score so far, live projection, and ESPN's own win
# probability.
def read_side(raw_side):
    live = raw_side.get("totalPointsLive")
    if live is None:
        live = raw_side.get("totalPoints")
    projected = raw_side.get("totalProjectedPointsLive")
    if projected is None:
        projected = raw_side.get("totalProjectedPoints")

    return {
        "team_id": int(raw_side.get("teamId") or 0),
        "points": float(live or 0.0),
        "projected": float(projected) if projected is not None else None,
        "espn_win_probability": raw_side.get("winProbability"),
    }


# The league's regular-season length, playoff size and seeding rule.
def read_rules(payload):
    settings = payload.get("settings") or {}
    schedule = settings.get("scheduleSettings") or {}
    status = payload.get("status") or {}

    return {
        "league_name": settings.get("name") or "League",
        "regular_season_weeks": int(schedule.get("matchupPeriodCount") or 14),
        "playoff_team_count": int(schedule.get("playoffTeamCount") or 4),
        "seeding_rule": schedule.get("playoffSeedingRule") or "TOTAL_POINTS_SCORED",
        "current_period": int(
            status.get("currentMatchupPeriod") or payload.get("scoringPeriodId") or 1
        ),
    }


# Every regular-season matchup ESPN has not settled yet, current week first.
# A settled matchup is already in the teams' records, so it is skipped here.
def open_matchups(payload, rules):
    current = rules["current_period"]
    last_week = rules["regular_season_weeks"]

    matchups = []
    for raw in payload.get("schedule") or []:
        week = int(raw.get("matchupPeriodId") or 0)
        if week < current or week > last_week:
            continue
        if (raw.get("playoffTierType") or "NONE") != "NONE":
            continue
        if (raw.get("winner") or "UNDECIDED") != "UNDECIDED":
            continue
        if not raw.get("home") or not raw.get("away"):
            continue

        matchups.append(
            {
                "week": week,
                "matchup_id": int(raw.get("id") or 0),
                "home": read_side(raw["home"]),
                "away": read_side(raw["away"]),
            }
        )

    matchups.sort(key=lambda m: (m["week"], m["matchup_id"]))
    return matchups


# The settled standings: each team's record and points before this week's
# live scores are counted.
def read_teams(payload):
    members_by_id = {}
    for member in payload.get("members") or []:
        members_by_id[member.get("id")] = member

    teams = {}
    for raw_team in payload.get("teams") or []:
        record = (raw_team.get("record") or {}).get("overall") or {}
        games = (
            int(record.get("wins") or 0)
            + int(record.get("losses") or 0)
            + int(record.get("ties") or 0)
        )
        points_for = float(record.get("pointsFor") or 0.0)

        team_id = int(raw_team.get("id") or 0)
        teams[team_id] = {
            "team_id": team_id,
            "name": team_name(raw_team),
            "abbrev": raw_team.get("abbrev") or "",
            "owner_names": owner_names(raw_team, members_by_id),
            "wins": int(record.get("wins") or 0),
            "losses": int(record.get("losses") or 0),
            "ties": int(record.get("ties") or 0),
            "points_for": points_for,
            "points_per_game": points_for / games if games else DEFAULT_WEEKLY_POINTS,
            "settled_seed": int(raw_team.get("playoffSeed") or 0),
        }
    return teams


# ---------- The live table ----------


# The live result of one side of a matchup: W, L or T if anyone has scored,
# or None before kickoff.
def live_result(points_for, points_against):
    if points_for == 0 and points_against == 0:
        return None
    if points_for > points_against:
        return "W"
    if points_for < points_against:
        return "L"
    return "T"


# Sort key for a standings row: most wins (a tie is half), then most points.
def ranking_key(row):
    return (-(row["wins"] + 0.5 * row["ties"]), -row["points_for"])


# Settled records plus this week's live results and points.
def apply_live_week(teams, this_week):
    rows = {}
    for team_id, team in teams.items():
        rows[team_id] = dict(team)
        rows[team_id]["live_points"] = 0.0
        rows[team_id]["live_projected"] = None
        rows[team_id]["live_result"] = None
        rows[team_id]["opponent_id"] = None

    for matchup in this_week:
        sides = [(matchup["home"], matchup["away"]), (matchup["away"], matchup["home"])]
        for side, other in sides:
            row = rows.get(side["team_id"])
            if row is None:
                continue
            result = live_result(side["points"], other["points"])

            row["live_points"] = side["points"]
            row["live_projected"] = side["projected"]
            row["live_result"] = result
            row["opponent_id"] = other["team_id"]
            row["points_for"] += side["points"]
            if result == "W":
                row["wins"] += 1
            elif result == "L":
                row["losses"] += 1
            elif result == "T":
                row["ties"] += 1

    return rows


# Which zone a live position falls in.
def zone_for(position, team_count, playoff_count):
    if position <= playoff_count:
        return "playoff"
    if position > team_count - BOTTOM_COUNT:
        return "bottom"
    return ""


# ---------- What is already settled ----------


# Fewest and most wins each team can finish the regular season with, from
# the settled records and the matchups still open.
def win_ranges(teams, matchups):
    ranges = {}
    for team_id, team in teams.items():
        ranges[team_id] = [team["wins"], team["wins"]]

    for matchup in matchups:
        for side in (matchup["home"], matchup["away"]):
            if side["team_id"] in ranges:
                ranges[side["team_id"]][1] += 1
    return ranges


# Settled outcomes for one team. A team is sure to finish above another only
# if its fewest possible wins beat the other's most; level on wins goes to
# points, which stay open until the week is over, so those are not counted.
def settled_status(team_id, ranges, playoff_count):
    low, high = ranges[team_id]
    others = [r for other_id, r in ranges.items() if other_id != team_id]
    team_count = len(ranges)

    surely_above_me = sum(1 for o_low, _ in others if o_low > high)
    could_be_above_me = sum(1 for _, o_high in others if o_high >= low)
    surely_below_me = sum(1 for _, o_high in others if o_high < low)

    return {
        "clinched_playoffs": could_be_above_me < playoff_count,
        "eliminated": surely_above_me >= playoff_count,
        "safe_from_bottom": surely_below_me >= BOTTOM_COUNT,
        "locked_in_bottom": surely_above_me >= team_count - BOTTOM_COUNT,
    }


# ---------- Odds ----------


# Mean and spread of a side's final score for the rest of a matchup. A week
# under way uses ESPN's live projection; the spread shrinks with the share of
# the projection still to be scored. A week not yet started uses the team's
# season average.
def final_score_distribution(side, team, is_current_week):
    if is_current_week and side["projected"] is not None:
        mean = max(side["projected"], side["points"])
        remaining = max(0.0, mean - side["points"])
        share = remaining / mean if mean > 0 else 0.0
        return mean, WEEKLY_SCORE_STDDEV * math.sqrt(share)

    return team["points_per_game"], WEEKLY_SCORE_STDDEV


# Playoff and bottom-two odds from simulating every open matchup.
def simulate_odds(teams, matchups, rules, simulations=SIMULATIONS, rng=None):
    rng = rng or random.Random()
    playoff_count = rules["playoff_team_count"]
    team_count = len(teams)

    # Each side's final-score distribution never changes between runs.
    plans = []
    for matchup in matchups:
        is_current = matchup["week"] == rules["current_period"]
        home, away = matchup["home"], matchup["away"]
        if home["team_id"] not in teams or away["team_id"] not in teams:
            continue
        home_dist = final_score_distribution(home, teams[home["team_id"]], is_current)
        away_dist = final_score_distribution(away, teams[away["team_id"]], is_current)
        plans.append((home["team_id"], home_dist, home["points"],
                      away["team_id"], away_dist, away["points"]))

    playoff_hits = {team_id: 0 for team_id in teams}
    bottom_hits = {team_id: 0 for team_id in teams}

    for _ in range(simulations):
        wins = {team_id: t["wins"] + 0.5 * t["ties"] for team_id, t in teams.items()}
        points = {team_id: t["points_for"] for team_id, t in teams.items()}

        for home_id, (h_mean, h_sd), h_floor, away_id, (a_mean, a_sd), a_floor in plans:
            home_score = max(h_floor, rng.gauss(h_mean, h_sd))
            away_score = max(a_floor, rng.gauss(a_mean, a_sd))
            points[home_id] += home_score
            points[away_id] += away_score
            if home_score > away_score:
                wins[home_id] += 1
            elif away_score > home_score:
                wins[away_id] += 1
            else:
                wins[home_id] += 0.5
                wins[away_id] += 0.5

        order = sorted(teams, key=lambda t: (-wins[t], -points[t]))
        for position, team_id in enumerate(order, start=1):
            if position <= playoff_count:
                playoff_hits[team_id] += 1
            if position > team_count - BOTTOM_COUNT:
                bottom_hits[team_id] += 1

    odds = {}
    for team_id in teams:
        odds[team_id] = {
            "playoff_odds": playoff_hits[team_id] / simulations if simulations else None,
            "bottom_odds": bottom_hits[team_id] / simulations if simulations else None,
        }
    return odds


# ---------- Putting it together ----------


# A matchup as the page shows it, with names attached.
def matchup_view(matchup, teams):
    view = {"week": matchup["week"], "matchup_id": matchup["matchup_id"]}
    for key in ("home", "away"):
        side = dict(matchup[key])
        team = teams.get(side["team_id"]) or {}
        side["name"] = team.get("name", f"Team {side['team_id']}")
        side["points"] = round(side["points"], 2)
        if side["projected"] is not None:
            side["projected"] = round(side["projected"], 2)
        view[key] = side
    return view


# The whole live table from one ESPN payload (views mTeam, mSettings,
# mMatchupScore and mScoreboard).
def build_live_table(payload, my_team_id=None, simulations=SIMULATIONS, rng=None):
    rules = read_rules(payload)
    teams = read_teams(payload)
    matchups = open_matchups(payload, rules)
    this_week = [m for m in matchups if m["week"] == rules["current_period"]]

    playoff_count = rules["playoff_team_count"]
    team_count = len(teams)

    rows = apply_live_week(teams, this_week)
    ordered = sorted(rows.values(), key=ranking_key)

    # Where everyone sat before this week, by the same rule, for the arrows.
    settled_order = sorted(teams.values(), key=ranking_key)
    settled_position = {t["team_id"]: i for i, t in enumerate(settled_order, start=1)}

    ranges = win_ranges(teams, matchups)
    odds = simulate_odds(teams, matchups, rules, simulations=simulations, rng=rng)

    standings = []
    for position, row in enumerate(ordered, start=1):
        team_id = row["team_id"]
        opponent = rows.get(row["opponent_id"]) if row["opponent_id"] else None
        standings.append(
            {
                "position": position,
                "settled_position": settled_position[team_id],
                "movement": settled_position[team_id] - position,
                "zone": zone_for(position, team_count, playoff_count),
                "team_id": team_id,
                "name": row["name"],
                "abbrev": row["abbrev"],
                "owner_names": row["owner_names"],
                "is_me": team_id == my_team_id,
                "wins": row["wins"],
                "losses": row["losses"],
                "ties": row["ties"],
                "record": f"{row['wins']}-{row['losses']}"
                + (f"-{row['ties']}" if row["ties"] else ""),
                "points_for": round(row["points_for"], 2),
                "live_points": round(row["live_points"], 2),
                "live_projected": (
                    round(row["live_projected"], 2)
                    if row["live_projected"] is not None
                    else None
                ),
                "live_result": row["live_result"],
                "opponent_name": opponent["name"] if opponent else None,
                "opponent_points": round(opponent["live_points"], 2) if opponent else None,
                **odds[team_id],
                **settled_status(team_id, ranges, playoff_count),
            }
        )

    weeks_left = sorted({m["week"] for m in matchups})
    return {
        "league_name": rules["league_name"],
        "week": rules["current_period"],
        "regular_season_weeks": rules["regular_season_weeks"],
        "is_regular_season": rules["current_period"] <= rules["regular_season_weeks"],
        "is_final_regular_week": rules["current_period"] == rules["regular_season_weeks"],
        "weeks_left": weeks_left,
        "playoff_team_count": playoff_count,
        "bottom_count": BOTTOM_COUNT,
        "seeding_rule": rules["seeding_rule"],
        "kicked_off": any(r["live_result"] is not None for r in rows.values()),
        "simulations": simulations,
        "standings": standings,
        "matchups": [matchup_view(m, teams) for m in this_week],
    }


# The ESPN views the live table needs, in one request.
LIVE_VIEWS = ["mTeam", "mSettings", "mMatchupScore", "mScoreboard"]


# Fetch fresh from ESPN (no app cache) and build the table.
def fetch_live_table(client, my_team_id=None):
    payload = client.get_league(LIVE_VIEWS)
    return build_live_table(payload, my_team_id=my_team_id)
