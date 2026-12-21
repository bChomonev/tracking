"""Stage 4: pre-match predictions (D-023).

Every Premier League team carries a rolling rating, updated after each of its matches from
Understat (12 seasons of history): exponentially weighted non-penalty xG created and
conceded, goals, and the share of the core elite / worst lines it reached (the lines are
built from the previous season, as in corridor.proof). For a fixture, the two teams'
ratings *before kickoff* become a few features and a multinomial logistic model turns them
into home / draw / away probabilities.

Nothing a match produces is used to predict it: ratings are updated only after a match is
scored, and the model for season S is trained only on seasons before S. Parameters (rating
half-life, how much of a rating carries into a new season, feature set) are tuned on the
early test seasons and then frozen for the later ones, which are reported separately.

Scoring: ranked probability score (RPS, lower is better; the standard for football because
it respects that a draw sits between a home and an away win), log loss and hit rate,
against two baselines: base rates (home/draw/away frequencies) and the bookmakers (average
pre-match odds and Pinnacle's closing odds, margin removed).
"""

import json
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

import numpy as np
from sklearn.linear_model import LogisticRegression

from corridor import proof
from corridor.best_line import build_line, hits_line
from corridor.ingest import fotmob
from corridor.ingest import odds as odds_src
from corridor.leagues import League, processed_dir

OUTCOMES = ("H", "D", "A")
# Rated per team: chance quality and goals for/against, the two line shares, and the
# shot-quality stats (D-080): post-shot xG, big chances, shots on target, shot volume.
STATS = ("npxg", "npxga", "gf", "ga", "elite", "danger", *proof.SHOT_KEYS)
BASE_FEATS = ("xg_diff", "xg_total", "goal_diff", "elite_diff", "danger_diff")
FEATURE_SETS: dict[str, tuple[str, ...]] = {
    "xg": ("xg_diff", "xg_total"),
    "xg+goals": ("xg_diff", "xg_total", "goal_diff"),
    "xg+lines": ("xg_diff", "xg_total", "elite_diff", "danger_diff"),
    "xg+goals+lines": ("xg_diff", "xg_total", "goal_diff", "elite_diff", "danger_diff"),
    # Form (task 1 of the trend work): the same ratings over a much shorter half-life, as
    # "recent minus level". Needs Params.form_half_life.
    "xg+goals+lines+form": (*BASE_FEATS, "form_diff"),
    # Shot quality (D-080), each on its own and together, with and without form.
    **{
        f"xg+goals+lines+{k}": (*BASE_FEATS, f"{k}_diff")
        for k in ("xgot", "big_chances", "shots_on_target", "shot_quality")
    },
    **{
        f"xg+goals+lines+form+{k}": (*BASE_FEATS, "form_diff", f"{k}_diff")
        for k in ("xgot", "big_chances", "shots_on_target", "shot_quality")
    },
    "xg+goals+lines+shots": (*BASE_FEATS, "xgot_diff", "big_chances_diff"),
    "xg+goals+lines+form+shots": (*BASE_FEATS, "form_diff", "xgot_diff", "big_chances_diff"),
    "xg+goals+lines+form2": (
        "xg_diff",
        "xg_total",
        "goal_diff",
        "elite_diff",
        "danger_diff",
        "form_diff",
        "form_goal_diff",
    ),
}
# Rest and congestion (D-067): days since each side's last match in any competition
# (capped at 10) and whether it played in Europe in the last four days, home minus away.
# Need a calendar (corridor.calendar) passed to walk().
for _base in ("xg+goals+lines", "xg+goals+lines+form"):
    FEATURE_SETS[_base + "+rest"] = FEATURE_SETS[_base] + ("rest_diff",)
    FEATURE_SETS[_base + "+europe"] = FEATURE_SETS[_base] + ("europe_diff",)
    FEATURE_SETS[_base + "+rest+europe"] = FEATURE_SETS[_base] + ("rest_diff", "europe_diff")
REST_FEATURES = ("rest_diff", "europe_diff")
# Squad continuity as a feature (D-071): the share of last season's minutes still at the
# club, home minus away. Needs ``continuity`` passed to walk().
for _base in ("xg+goals+lines", "xg+goals+lines+form"):
    FEATURE_SETS[_base + "+continuity"] = FEATURE_SETS[_base] + ("continuity_diff",)


@dataclass(frozen=True)
class Params:
    half_life: float = 8.0  # matches
    carry: float = 0.7  # share of a rating's distance from the league mean kept over summer
    features: str = "xg+lines"
    C: float = 1.0  # inverse L2 strength of the logistic model
    adjust: bool = True  # opponent-adjust each match before it updates a rating
    # Half-life of the short "form" ratings (matches); None = no form ratings. The form
    # features are the form ratings' differences minus the level ratings' differences.
    form_half_life: float | None = None
    # Alternative form twin: the plain mean of each team's last N matches (the page's
    # "recent", D-061) instead of an EWMA. Takes precedence over form_half_life when set.
    form_window: int | None = None
    # Blend (D-068): weight on the goals model's own win/draw/loss chances (unshrunk
    # Poisson + Dixon-Coles on the same ratings), the rest on the logistic model. 0 = off.
    goals_weight: float = 0.0
    # Surprise gain (D-072): the update step grows with the size of the surprise,
    # alpha × (1 + surprise_gain × min(|x − s|, 3)) on the chance-quality and goal stats,
    # so a team whose matches keep disagreeing with its rating is re-rated faster. 0 = off.
    surprise_gain: float = 0.0
    # Squad continuity (D-071): at a season start a team keeps carry × continuity ** power
    # of its rating's distance from the mean, continuity being the share of last season's
    # minutes still at the club. 0 = off (every team keeps the full carry).
    churn_power: float = 0.0


# ---------------------------------------------------------------------------- data


def season_matches(
    season: int, league: League, *, fixtures: list[dict] | None = None
) -> list[dict]:
    """One FotMob season of ``league`` (D-079): every finished match in the processed rows
    (build_season) with both teams' core stats, plus, when ``fixtures`` (the FotMob fixture
    list) is given, the matches still to play. Ids are FotMob match ids as strings."""
    path = processed_dir(season, league) / "team_matches.json"
    rows = json.loads(path.read_text()) if path.exists() else []
    sides: dict[str, dict[str, dict]] = defaultdict(dict)
    for r in rows:
        if r.get("npxg") is not None:
            sides[str(r["match_id"])]["home" if r["is_home"] else "away"] = proof.core_row(r)
    out = []
    for mid, rs in sides.items():
        if "home" not in rs or "away" not in rs:
            continue
        h, a = rs["home"], rs["away"]
        hg, ag = h["goals_for"], h["goals_against"]
        out.append(
            {
                "id": mid,
                "season": season,
                "kickoff": h["kickoff"],
                "home": h["team"],
                "away": a["team"],
                "played": True,
                "hg": hg,
                "ag": ag,
                "result": "H" if hg > ag else "D" if hg == ag else "A",
                "rows": {"home": h, "away": a},
            }
        )
    for f in fixtures or []:
        st = f["status"]
        if str(f["id"]) in sides or st.get("finished") or st.get("cancelled"):
            continue
        out.append(
            {
                "id": str(f["id"]),
                "season": season,
                "kickoff": st["utcTime"][:19].replace("T", " "),
                "home": f["home"]["name"],
                "away": f["away"]["name"],
                "played": False,
            }
        )
    return sorted(out, key=lambda m: m["kickoff"])


def load_history(first: int, last: int, league: League) -> list[dict]:
    """Seasons ``first``..``last`` of ``league``; the last one also carries its fixtures still
    to play (one FotMob request)."""
    out: list[dict] = []
    for s in range(first, last + 1):
        fx = fotmob.league_matches(f"{s}/{s + 1}", league.fotmob_id) if s == last else None
        out += season_matches(s, league, fixtures=fx)
    return out


def _core_lines(history: list[dict]) -> dict[int, dict]:
    """Core elite / worst lines per season, built from the season before (D-019/D-020)."""
    by_season: dict[int, list[dict]] = defaultdict(list)
    for m in history:
        if m["played"]:
            for side in ("home", "away"):
                by_season[m["season"]].append(m["rows"][side])
    lines = {}
    for s in sorted(by_season):
        if s - 1 in by_season:
            prev = by_season[s - 1]
            lines[s] = {
                side: build_line(prev, str(s - 1), None, side, proof.CORE_METRICS, derived=True)
                for side in ("best", "worst")
            }
    return lines


def _team_stats(row: dict, lines: dict | None) -> dict[str, float]:
    r = row
    out = {
        "npxg": row["npxg"],
        "npxga": row["npxg_conceded"],
        "gf": row["goals_for"],
        "ga": row["goals_against"],
        **{k: row.get(k) for k in proof.SHOT_KEYS},
    }
    for side, key in (("best", "elite"), ("worst", "danger")):
        if lines:
            ln = lines[side]["metrics"]
            hits = [
                hits_line(r[m.key], ln[m.key]["value"], m.direction, side)
                for m in proof.CORE_METRICS
                if m.key in ln
            ]
            hits = [h for h in hits if h is not None]
            out[key] = sum(hits) / len(hits) if hits else None
        else:
            out[key] = None
    return out


# ---------------------------------------------------------------------------- ratings


def _per_shot(xg: float, shots: float) -> float:
    return xg / shots if shots else 0.0


class Ratings:
    """Rolling per-team ratings, updated strictly after each match."""

    def __init__(self, p: Params, half_life: float | None = None):
        self.alpha = 1 - 0.5 ** (1 / (half_life or p.half_life))
        self.carry = p.carry
        self.churn_power = p.churn_power
        self.surprise_gain = p.surprise_gain
        self.state: dict[str, dict[str, float]] = {}
        self.season: int | None = None
        self.form: Ratings | None = None  # the short-half-life twin, when Params asks for one

    def start_season(
        self, season: int, teams: set[str], continuity: dict[str, float] | None = None
    ) -> None:
        if self.state:
            mean = {k: float(np.mean([s[k] for s in self.state.values()])) for k in STATS}
            old = {t: s for t, s in self.state.items() if t in teams}
            gone = [s for t, s in self.state.items() if t not in teams]
            # Promoted teams start where the relegated teams they replace finished.
            prior = {k: float(np.mean([s[k] for s in gone])) for k in STATS} if gone else dict(mean)
            keep = {
                t: self.carry * ((continuity or {}).get(t, 1.0) ** self.churn_power) for t in teams
            }
            self.state = {
                t: (
                    {k: mean[k] + keep[t] * (old[t][k] - mean[k]) for k in STATS}
                    if t in old
                    else dict(prior)
                )
                for t in teams
            }
        self.season = season

    def update(self, team: str, x: dict[str, float | None]) -> None:
        s = self.state.get(team)
        if s is None:
            self.state[team] = {k: (x.get(k) if x.get(k) is not None else 0.0) for k in STATS}
            return
        for k in STATS:
            if x.get(k) is not None:
                step = self.alpha
                if self.surprise_gain and k in ("npxg", "npxga", "gf", "ga"):
                    step *= 1 + self.surprise_gain * min(abs(x[k] - s[k]), 3.0)
                s[k] += min(step, 1.0) * (x[k] - s[k])

    def opponent_adjusted(self, home: str, away: str, xs: dict[str, dict]) -> dict[str, dict]:
        """Credit chances and goals relative to the opponent: 1.5 npxG against a side that
        usually concedes 2.0 counts as below par. Uses ratings from before the match."""
        h, a = self.state.get(home), self.state.get(away)
        if not h or not a or len(self.state) < 2:
            return xs
        mean = {k: float(np.mean([s[k] for s in self.state.values()])) for k in STATS}
        out = {}
        for side, opp in (("home", a), ("away", h)):
            x = dict(xs[side])
            for k, ok in (("npxg", "npxga"), ("npxga", "npxg"), ("gf", "ga"), ("ga", "gf")):
                x[k] = x[k] - (opp[ok] - mean[ok])
            out[side] = x
        return out

    def features(self, home: str, away: str) -> dict[str, float]:
        h, a = self.state[home], self.state[away]
        xh, xa = (h["npxg"] + a["npxga"]) / 2, (a["npxg"] + h["npxga"]) / 2
        out = {
            "xg_diff": xh - xa,
            "xg_total": xh + xa,
            "goal_diff": (h["gf"] - h["ga"]) - (a["gf"] - a["ga"]),
            "elite_diff": h["elite"] - a["elite"],
            "danger_diff": h["danger"] - a["danger"],
            # Shot quality (D-080): each side's expected output on a stat is the mean of what
            # it makes and what the opponent allows, like xg_diff.
            **{
                f"{k}_diff": (h[k] + a[f"{k}_conceded"]) / 2 - (a[k] + h[f"{k}_conceded"]) / 2
                for k in ("xgot", "big_chances", "shots_on_target")
            },
            "shot_quality_diff": (
                _per_shot(h["npxg"], h["np_shots"]) - _per_shot(a["npxg"], a["np_shots"])
            )
            - (
                _per_shot(h["npxga"], h["np_shots_conceded"])
                - _per_shot(a["npxga"], a["np_shots_conceded"])
            ),
            "exp_home": xh,
            "exp_away": xa,
            **{f"h_{k}": h[k] for k in ("npxg", "npxga", "gf", "ga")},
            **{f"a_{k}": a[k] for k in ("npxg", "npxga", "gf", "ga")},
        }
        if self.form is not None and home in self.form.state and away in self.form.state:
            f = self.form.features(home, away)
            out |= {
                "form_diff": f["xg_diff"] - out["xg_diff"],
                "form_goal_diff": f["goal_diff"] - out["goal_diff"],
                **{f"h_form_{k}": f[f"h_{k}"] for k in ("npxg", "npxga", "gf", "ga")},
                **{f"a_form_{k}": f[f"a_{k}"] for k in ("npxg", "npxga", "gf", "ga")},
            }
        return out

    def update_all(self, team: str, x: dict[str, float | None]) -> None:
        """Update the level ratings and, if present, the form ratings."""
        self.update(team, x)
        if self.form is not None:
            self.form.update(team, x)

    def start_all(
        self, season: int, teams: set[str], continuity: dict[str, float] | None = None
    ) -> None:
        self.start_season(season, teams, continuity)
        if self.form is not None:
            self.form.start_season(season, teams, continuity)


class WindowRatings(Ratings):
    """A form twin that is the plain mean of a team's last ``window`` matches (opponent-
    adjusted like the level ratings), so the model's "recent" is the page's "recent". The
    window runs across a season boundary (a team's last N matches are its last N matches);
    a promoted side starts from the relegated sides' mean as one pseudo-match."""

    def __init__(self, p: Params, window: int):
        super().__init__(p)
        self.window = window
        self.hist: dict[str, dict[str, list[float]]] = {}

    def start_season(
        self, season: int, teams: set[str], continuity: dict[str, float] | None = None
    ) -> None:
        if self.state:
            gone = [s for t, s in self.state.items() if t not in teams]
            mean = {k: float(np.mean([s[k] for s in self.state.values()])) for k in STATS}
            prior = {k: float(np.mean([s[k] for s in gone])) for k in STATS} if gone else mean
            self.hist = {t: h for t, h in self.hist.items() if t in teams}
            for t in teams:
                if t not in self.hist:
                    self.hist[t] = {k: [prior[k]] for k in STATS}
            self.state = {
                t: {k: float(np.mean(v[k])) if v[k] else 0.0 for k in STATS}
                for t, v in self.hist.items()
            }
        self.season = season

    def update(self, team: str, x: dict[str, float | None]) -> None:
        h = self.hist.setdefault(team, {k: [] for k in STATS})
        for k in STATS:
            if x.get(k) is not None:
                h[k] = (h[k] + [float(x[k])])[-self.window :]
        self.state[team] = {k: float(np.mean(v)) if v else 0.0 for k, v in h.items()}


REST_CAP = 10.0  # days; a fortnight off is no better than ten days


def rest_features(calendar: dict, team: str, kickoff: str) -> tuple[float, int]:
    """(days since the team's last match in any competition, capped at REST_CAP; 1 if that
    last match was in Europe within the last 4 days). ``calendar``: team → sorted
    [(kickoff 'YYYY-MM-DD HH:MM', kind)] from corridor.calendar.build. Before the team's
    first known match: the cap, 0."""
    when = kickoff[:16]
    last = next(((w, k) for w, k in reversed(calendar.get(team, [])) if w < when), None)
    if last is None:
        return REST_CAP, 0
    days = (datetime.fromisoformat(when) - datetime.fromisoformat(last[0])).total_seconds()
    days /= 86400
    return min(days, REST_CAP), int(last[1] == "europe" and days <= 4)


def _rest(calendar: dict | None, m: dict) -> dict[str, float]:
    """Rest-and-congestion features for a fixture (D-067), zeros without a calendar."""
    if not calendar:
        return {"rest_diff": 0.0, "europe_diff": 0.0, "h_rest": REST_CAP, "a_rest": REST_CAP}
    rh, eh = rest_features(calendar, m["home"], m["kickoff"])
    ra, ea = rest_features(calendar, m["away"], m["kickoff"])
    return {
        "rest_diff": rh - ra,
        "europe_diff": float(eh - ea),
        "h_rest": rh,
        "a_rest": ra,
        "h_europe": eh,
        "a_europe": ea,
    }


def walk(
    history: list[dict],
    p: Params,
    calendar: dict | None = None,
    continuity: dict[int, dict[str, float]] | None = None,
) -> tuple[list[dict], Ratings]:
    """Run the ratings through history. Returns each match with its pre-kickoff features
    (unplayed fixtures get features from the latest ratings) and the final ratings.
    ``calendar`` (corridor.calendar.build) adds the rest features; without it they are 0.
    ``continuity`` (season → team → share of last season's minutes kept) scales the summer
    carry when ``p.churn_power`` is set."""
    lines = _core_lines(history)
    R = Ratings(p)
    if p.form_window:
        R.form = WindowRatings(p, p.form_window)
    elif p.form_half_life:
        R.form = Ratings(p, half_life=p.form_half_life)
    out = []
    by_season: dict[int, list[dict]] = defaultdict(list)
    for m in history:
        by_season[m["season"]].append(m)
    for s in sorted(by_season):
        ms = by_season[s]
        R.start_all(s, {t for m in ms for t in (m["home"], m["away"])}, (continuity or {}).get(s))
        for m in ms:  # chronological
            if R.state.get(m["home"]) and R.state.get(m["away"]):
                cs = (continuity or {}).get(s, {})
                typical = float(np.mean(list(cs.values()))) if cs else 1.0  # promoted: typical
                cont = {
                    "h_continuity": cs.get(m["home"], typical),
                    "a_continuity": cs.get(m["away"], typical),
                }
                cont["continuity_diff"] = cont["h_continuity"] - cont["a_continuity"]
                out.append(m | {"x": R.features(m["home"], m["away"]) | _rest(calendar, m) | cont})
            if m["played"]:
                xs = {side: _team_stats(m["rows"][side], lines.get(s)) for side in ("home", "away")}
                if p.adjust:
                    # Opponent strength is the *level* rating, for both the level and the
                    # form update: form measures recent output against usual opponents.
                    xs = R.opponent_adjusted(m["home"], m["away"], xs)
                for side in ("home", "away"):
                    R.update_all(m[side], xs[side])
    # Unplayed fixtures must see the ratings after *every* played match.
    for m in out:
        if not m["played"]:
            keep = {k: m["x"][k] for k in ("h_continuity", "a_continuity", "continuity_diff")}
            m["x"] = R.features(m["home"], m["away"]) | _rest(calendar, m) | keep
    return out, R


# ---------------------------------------------------------------------------- model


def _X(ms: Sequence[dict], feats: Sequence[str]) -> np.ndarray:
    return np.array([[m["x"][f] for f in feats] for m in ms], dtype=float)


class Model:
    def __init__(self, p: Params):
        self.p = p
        self.feats = FEATURE_SETS[p.features]

    def fit(self, ms: Sequence[dict]) -> "Model":
        X = _X(ms, self.feats)
        self.mu, self.sd = X.mean(0), X.std(0) + 1e-9
        y = [m["result"] for m in ms]
        self.lr = LogisticRegression(C=self.p.C, max_iter=1000).fit((X - self.mu) / self.sd, y)
        self.order = [list(self.lr.classes_).index(o) for o in OUTCOMES]
        # The second opinion (D-068): the goals model's own 1X2, from the same ratings. Its
        # unshrunk rates are over-confident on totals but good at who wins; the two models
        # disagree by ~4 points on a typical home win, and the average beats either.
        self.goals = GoalsModel(shrink=1.0).fit(ms) if self.p.goals_weight else None
        return self

    def predict(self, ms: Sequence[dict]) -> np.ndarray:
        X = (_X(ms, self.feats) - self.mu) / self.sd
        pl = self.lr.predict_proba(X)[:, self.order]
        if not self.goals:
            return pl
        lh, la = self.goals.rates(ms)
        pg = np.array(
            [
                markets(self.goals.matrix(float(x), float(y)))["p"]
                for x, y in zip(lh, la, strict=True)
            ]
        )
        return (1 - self.p.goals_weight) * pl + self.p.goals_weight * pg

    def contributions(self, m: dict) -> dict[str, float]:
        """Each feature's push towards a home win (log-odds of H vs A), for explanations."""
        x = (np.array([m["x"][f] for f in self.feats]) - self.mu) / self.sd
        coef = self.lr.coef_
        h, a = list(self.lr.classes_).index("H"), list(self.lr.classes_).index("A")
        return {f: float((coef[h][i] - coef[a][i]) * x[i]) for i, f in enumerate(self.feats)}


# ---------------------------------------------------------------------------- goals


MAX_GOALS = 10
HOME_FEATS = ("h_npxg", "a_npxga", "h_gf", "a_ga")
AWAY_FEATS = ("a_npxg", "h_npxga", "a_gf", "h_ga")


def _pois(lam: float) -> np.ndarray:
    k = np.arange(MAX_GOALS + 1)
    from math import lgamma

    return np.exp(k * np.log(max(lam, 1e-9)) - lam - np.array([lgamma(i + 1) for i in k]))


def _dc(rho: float, lh: float, la: float) -> np.ndarray:
    """Dixon–Coles low-score correction (0-0, 1-0, 0-1, 1-1)."""
    t = np.ones((MAX_GOALS + 1, MAX_GOALS + 1))
    t[0, 0] = 1 - lh * la * rho
    t[0, 1] = 1 + lh * rho
    t[1, 0] = 1 + la * rho
    t[1, 1] = 1 - rho
    return t


GOALS_SHRINK = 0.7  # rates pulled towards the league mean; chosen on 2016-17…2019-20


class GoalsModel:
    """Poisson goals for each side from the same pre-match ratings, with a Dixon–Coles
    correction; gives a full scoreline matrix (D-027). Raw rates were over-confident (big
    totals predicted too often), so each rate is shrunk towards the league mean in log
    space: λ = mean · (λ_raw / mean)^GOALS_SHRINK."""

    def __init__(self, shrink: float = GOALS_SHRINK):
        self.shrink = shrink

    def fit(self, ms: Sequence[dict]) -> "GoalsModel":
        from sklearn.linear_model import PoissonRegressor

        Xh, Xa = _X(ms, HOME_FEATS), _X(ms, AWAY_FEATS)
        self.h = PoissonRegressor(alpha=1e-3, max_iter=1000).fit(Xh, [m["hg"] for m in ms])
        self.a = PoissonRegressor(alpha=1e-3, max_iter=1000).fit(Xa, [m["ag"] for m in ms])
        self.mean_h = float(np.mean([m["hg"] for m in ms]))
        self.mean_a = float(np.mean([m["ag"] for m in ms]))
        lh, la = self.rates(ms)
        # Dixon-Coles rho by maximum likelihood on a grid. The correction only touches the
        # four low scores and is linear in rho (tau = a + b·rho), so the whole grid is one
        # vector operation: log-likelihood(rho) = Σ log(p_ij) + Σ log(a + b·rho).
        hg = np.minimum([m["hg"] for m in ms], MAX_GOALS)
        ag = np.minimum([m["ag"] for m in ms], MAX_GOALS)
        a = np.ones(len(ms))
        b = np.zeros(len(ms))
        b[(hg == 0) & (ag == 0)] = -(lh * la)[(hg == 0) & (ag == 0)]
        b[(hg == 0) & (ag == 1)] = lh[(hg == 0) & (ag == 1)]
        b[(hg == 1) & (ag == 0)] = la[(hg == 1) & (ag == 0)]
        b[(hg == 1) & (ag == 1)] = -1.0
        rhos = np.linspace(-0.2, 0.1, 31)
        ll = np.log(np.maximum(1e-12, a[None, :] + b[None, :] * rhos[:, None])).sum(1)
        self.rho = float(rhos[int(np.argmax(ll))])
        return self

    def rates(self, ms: Sequence[dict]) -> tuple[np.ndarray, np.ndarray]:
        lh, la = self.h.predict(_X(ms, HOME_FEATS)), self.a.predict(_X(ms, AWAY_FEATS))
        return (
            self.mean_h * (lh / self.mean_h) ** self.shrink,
            self.mean_a * (la / self.mean_a) ** self.shrink,
        )

    def matrix(self, lh: float, la: float) -> np.ndarray:
        mx = np.outer(_pois(lh), _pois(la)) * _dc(self.rho, lh, la)
        return mx / mx.sum()


def align(goals: "GoalsModel", lh: float, la: float, p: Sequence[float]) -> tuple[float, float]:
    """Keep the goals model's expected total (lh + la) but split it between the sides so the
    scoreline matrix's home-win minus away-win chance equals the main prediction's ``p``.
    Scorelines then add up to the published win/draw/loss chances (D-027)."""
    total, target = lh + la, p[0] - p[2]

    def edge(share: float) -> float:
        mk = markets(goals.matrix(total * share, total * (1 - share)))
        return mk["p"][0] - mk["p"][2]

    lo, hi = 0.02, 0.98  # edge() rises with the home share
    for _ in range(50):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if edge(mid) < target else (lo, mid)
    share = (lo + hi) / 2
    return total * share, total * (1 - share)


def reconcile(mx: np.ndarray, p: Sequence[float]) -> np.ndarray:
    """Rescale home-win, draw and away-win scorelines separately so they sum exactly to the
    published chances ``p``; the shape within each result is kept."""
    out = mx.copy()
    for mask, target in (
        (np.tril(np.ones_like(mx, bool), -1), p[0]),
        (np.eye(mx.shape[0], dtype=bool), p[1]),
        (np.triu(np.ones_like(mx, bool), 1), p[2]),
    ):
        tot = out[mask].sum()
        if tot > 0:
            out[mask] *= target / tot
    return out / out.sum()


def markets(mx: np.ndarray) -> dict[str, Any]:
    """Everything the page shows from one scoreline matrix."""
    n = mx.shape[0]
    tot = np.add.outer(np.arange(n), np.arange(n))
    top = np.dstack(np.unravel_index(np.argsort(mx, axis=None)[::-1][:6], mx.shape))[0]
    return {
        "p": [float(np.tril(mx, -1).sum()), float(np.trace(mx)), float(np.triu(mx, 1).sum())],
        "over_1_5": float(mx[tot > 1.5].sum()),
        "over_2_5": float(mx[tot > 2.5].sum()),
        "over_3_5": float(mx[tot > 3.5].sum()),
        "btts": float(mx[1:, 1:].sum()),
        "clean_sheet_home": float(mx[:, 0].sum()),
        "clean_sheet_away": float(mx[0, :].sum()),
        "scores": [{"home": int(i), "away": int(j), "p": float(mx[i, j])} for i, j in top],
    }


def evaluate_goals(
    scored: list[dict],
    seasons: Sequence[int],
    first_train: int,
    published: "dict[str, Sequence[float]] | None" = None,
) -> dict:
    """Walk-forward test of the goals model: 1X2 RPS, over 2.5 and both-teams-to-score
    (Brier, vs base rate and, for over 2.5, the bookmakers), exact-score log loss, and for
    every goals market the Picks tab can call (D-090) a calibration table, its Brier score
    against the training base rate, and that base rate.
    ``published``: match id → the win/draw/loss chances as published (walk-forward), to
    align the scorelines with, as the live page does."""
    rows: dict[str, list] = defaultdict(list)
    calib: dict[str, list] = defaultdict(list)
    brier: dict[str, list] = defaultdict(list)
    for s in seasons:
        train = [m for m in scored if first_train <= m["season"] < s and m["played"]]
        test = [m for m in scored if m["season"] == s and m["played"]]
        if published is not None:
            test = [m for m in test if m["id"] in published]
        if not train or not test:
            continue
        g = GoalsModel().fit(train)
        lh, la = g.rates(test)
        if published is not None:  # align the split with the main model, as published
            pm = [published[m["id"]] for m in test]
            pairs = [align(g, float(x), float(y), p) for x, y, p in zip(lh, la, pm, strict=True)]
            lh, la = np.array([a for a, _ in pairs]), np.array([b for _, b in pairs])
        else:
            pm = [None] * len(test)
        base_over = np.mean([m["hg"] + m["ag"] > 2.5 for m in train])
        base_btts = np.mean([m["hg"] > 0 and m["ag"] > 0 for m in train])
        train_rates = _goal_rates(train)
        for m, x, y, pp in zip(test, lh, la, pm, strict=True):
            mx = g.matrix(x, y) if pp is None else reconcile(g.matrix(x, y), pp)
            mk = markets(mx)
            over = m["hg"] + m["ag"] > 2.5
            btts = m["hg"] > 0 and m["ag"] > 0
            rows["rps"].append(rps(mk["p"], m["result"]))
            rows["over"].append((mk["over_2_5"] - over) ** 2)
            rows["over_base"].append((base_over - over) ** 2)
            rows["btts"].append((mk["btts"] - btts) ** 2)
            rows["btts_base"].append((base_btts - btts) ** 2)
            i, j = min(m["hg"], MAX_GOALS), min(m["ag"], MAX_GOALS)
            rows["score_ll"].append(-np.log(max(mx[i, j], 1e-12)))
            rows["calib_over"].append((mk["over_2_5"], over))
            for k, p_k, hit, base in _goal_calls(mk, m["hg"], m["ag"], train_rates):
                calib[k].append((p_k, hit))
                brier[k].append(((p_k - hit) ** 2, (base - hit) ** 2))
            ou = m.get("odds", {}).get("ou25")
            if ou:
                rows["over_book"].append((ou[0] - over) ** 2)
                rows["over_model_on_book"].append((mk["over_2_5"] - over) ** 2)
    out: dict[str, Any] = {k: float(np.mean(v)) for k, v in rows.items() if k != "calib_over" and v}
    out["n"] = len(rows["rps"])
    out["n_book"] = len(rows["over_book"])
    out["calibration_over"] = _calibration(rows["calib_over"])
    out["markets"] = {
        k: {
            "n": len(brier[k]),
            "brier": float(np.mean([a for a, _ in brier[k]])),
            "brier_base": float(np.mean([b for _, b in brier[k]])),
            "rate": float(np.mean([h for _, h in calib[k]])),
            "calibration": _calibration(calib[k]),
        }
        for k in GOAL_MARKETS
        if brier[k]
    }
    return out


# The goals markets the Picks tab can call (D-090): key -> (chance key, did it happen).
# A clean sheet is pooled over both sides: "this side kept a clean sheet".
GOAL_MARKETS = ("over_1_5", "over_2_5", "over_3_5", "btts", "clean_sheet")


def _goal_hits(hg: int, ag: int) -> dict[str, bool]:
    return {
        "over_1_5": hg + ag > 1.5,
        "over_2_5": hg + ag > 2.5,
        "over_3_5": hg + ag > 3.5,
        "btts": hg > 0 and ag > 0,
        "clean_sheet_home": ag == 0,
        "clean_sheet_away": hg == 0,
    }


def _goal_rates(played: list[dict]) -> dict[str, float]:
    """How often each market happened in these matches (the naive guess)."""
    hits = [_goal_hits(m["hg"], m["ag"]) for m in played]
    rates = {k: float(np.mean([h[k] for h in hits])) for k in hits[0]}
    rates["clean_sheet"] = (rates.pop("clean_sheet_home") + rates.pop("clean_sheet_away")) / 2
    return rates


def _goal_calls(mk: dict, hg: int, ag: int, rates: dict[str, float]):
    """(market, chance, happened, base rate) for one match; clean sheets once per side."""
    hits = _goal_hits(hg, ag)
    for k in GOAL_MARKETS:
        if k == "clean_sheet":
            for side in ("home", "away"):
                yield k, mk[f"clean_sheet_{side}"], hits[f"clean_sheet_{side}"], rates[k]
        else:
            yield k, mk[k], hits[k], rates[k]


def _calibration(pairs: list[tuple[float, bool]], min_n: int = 20) -> list[dict]:
    """Tenth-wide bins of (chance, happened): n, mean chance, how often it happened."""
    bins = defaultdict(list)
    for p, o in pairs:
        bins[min(int(p * 10), 9)].append((p, o))
    return [
        {
            "from": b / 10,
            "n": len(v),
            "predicted": float(np.mean([p for p, _ in v])),
            "observed": float(np.mean([o for _, o in v])),
        }
        for b, v in sorted(bins.items())
        if len(v) >= min_n
    ]


# ---------------------------------------------------------------------------- scoring


def rps(p: Sequence[float], result: str) -> float:
    o = [1.0 if r == result else 0.0 for r in OUTCOMES]
    c1, c2 = p[0] - o[0], p[0] + p[1] - o[0] - o[1]
    return (c1 * c1 + c2 * c2) / 2


# A "surprise" (D-057): a side we gave this chance or less won. About half of all matches
# have an underdog this unlikely, and those underdogs win about as often as we say.
SURPRISE_AT = 0.25


def score(probs: np.ndarray, results: Sequence[str]) -> dict[str, float]:
    idx = [OUTCOMES.index(r) for r in results]
    n = len(idx)
    home_fav = probs[:, 0] >= probs[:, 2]
    dog = np.where(home_fav, probs[:, 2], probs[:, 0])
    fav_lost = np.where(home_fav, 2, 0) == np.array(idx)
    long = dog <= SURPRISE_AT
    return {
        "n": n,
        "rps": float(np.mean([rps(p, r) for p, r in zip(probs, results, strict=True)])),
        "log_loss": float(-np.mean(np.log(np.clip(probs[np.arange(n), idx], 1e-12, 1)))),
        "hit_rate": float(np.mean(np.argmax(probs, 1) == np.array(idx))),
        # The double-chance view (1X / X2): the favourite is whichever side we gave the bigger
        # chance of winning; it "lost" only when the other side won, a draw is a near miss.
        "fav_lost": float(np.mean(fav_lost)),
        # Of the matches with an underdog at SURPRISE_AT or less: how many it won, and how
        # many our chances said it would.
        "long_shots": int(long.sum()),
        "surprises": int((fav_lost & long).sum()),
        "surprises_expected": float(dog[long].sum()),
    }


def base_rates(ms: Iterable[dict]) -> np.ndarray:
    rs = [m["result"] for m in ms]
    return np.array([rs.count(o) / len(rs) for o in OUTCOMES])


def attach_odds(
    ms: list[dict], seasons: Iterable[int], current: int | None = None, code: str = "E0"
) -> None:
    """Add bookmaker probabilities (margin removed) to played matches, where available."""
    for s in seasons:
        try:
            rows = odds_src.season_odds(s, current=s == current, code=code)
        except Exception:  # noqa: BLE001 — the benchmark is optional
            continue
        ours = {t for m in ms if m["season"] == s for t in (m["home"], m["away"])}
        names = odds_src.name_map({r["home"] for r in rows} | {r["away"] for r in rows}, ours)
        idx = {
            (names[r["home"]], names[r["away"]]): r
            for r in rows
            if r["home"] in names and r["away"] in names
        }
        for m in ms:
            if m["season"] != s:
                continue
            r = idx.get((m["home"], m["away"]))
            ko = datetime.fromisoformat(m["kickoff"]).date()
            if r and abs((r["date"] - ko).days) <= 1 and r["odds"]:
                m["odds"] = r["odds"]


def walk_forward(
    scored: list[dict], p: Params, seasons: Iterable[int], first_train: int
) -> dict[int, tuple[list[dict], np.ndarray]]:
    """For each season S: its played matches and raw predictions from a model fitted on
    seasons [first_train, S) only."""
    out = {}
    for s in seasons:
        train = [m for m in scored if first_train <= m["season"] < s and m["played"]]
        test = [m for m in scored if m["season"] == s and m["played"]]
        if train and test:
            out[s] = (test, Model(p).fit(train).predict(test))
    return out


# ---------------------------------------------------------------------------- calibration

TEMPERATURES = np.round(np.arange(0.8, 1.605, 0.01), 2)


def temper(probs: np.ndarray, t: float) -> np.ndarray:
    """Temperature scaling: t > 1 pulls probabilities towards each other (less confident),
    t < 1 pushes them apart; the order of the three outcomes never changes."""
    lg = np.log(np.clip(np.asarray(probs, float), 1e-12, 1)) / t
    e = np.exp(lg - lg.max(1, keepdims=True))
    return e / e.sum(1, keepdims=True)


def _rps_mean(probs: np.ndarray, results: Sequence[str]) -> float:
    o = np.array([[r == x for x in OUTCOMES] for r in results], float)
    c = np.cumsum(probs, 1)[:, :2] - np.cumsum(o, 1)[:, :2]
    return float(np.mean((c**2).sum(1) / 2))


def fit_temperature(probs: np.ndarray, results: Sequence[str]) -> float:
    """The temperature with the lowest RPS on out-of-sample predictions (D-036)."""
    return float(min(TEMPERATURES, key=lambda t: _rps_mean(temper(probs, t), results)))


def temperature_for(wf: dict[int, tuple[list[dict], np.ndarray]], season: int, first: int) -> float:
    """Season ``season``'s temperature: fitted on the raw walk-forward predictions of seasons
    [first, season) only; 1 (no change) when there is no earlier season."""
    prior = [s for s in wf if first <= s < season]
    if not prior:
        return 1.0
    return fit_temperature(
        np.vstack([wf[s][1] for s in prior]), [m["result"] for s in prior for m in wf[s][0]]
    )


def calibrate(
    wf: dict[int, tuple[list[dict], np.ndarray]], first: int
) -> dict[int, tuple[list[dict], np.ndarray, np.ndarray, float]]:
    """Rolling calibration (D-036): each season's predictions are tempered with the
    temperature fitted on the seasons before it, never on itself.
    Returns {S: (matches, raw, calibrated, t)}."""
    out = {}
    for s, (test, raw) in sorted(wf.items()):
        t = temperature_for(wf, s, first)
        out[s] = (test, raw, temper(raw, t), t)
    return out


def evaluate(
    scored: list[dict],
    p: Params,
    seasons: Sequence[int],
    first_train: int,
    cal: dict[int, tuple] | None = None,
) -> dict:
    """Walk-forward: for each test season S, fit on seasons [first_train, S) and score S.
    With ``cal`` (from ``calibrate``), the calibrated predictions are scored as the model
    and the raw ones are reported alongside."""
    per_season = []
    pooled: dict[str, list] = defaultdict(list)
    for s in seasons:
        train = [m for m in scored if first_train <= m["season"] < s and m["played"]]
        if cal is not None:
            if s not in cal:
                continue
            test, raw, pm, t = cal[s]
        else:
            test = [m for m in scored if m["season"] == s and m["played"]]
            if not train or not test:
                continue
            pm = Model(p).fit(train).predict(test)
        pb = np.tile(base_rates(train), (len(test), 1))
        res = [m["result"] for m in test]
        row = {"season": s, "model": score(pm, res), "base": score(pb, res)}
        if cal is not None:
            row |= {"temperature": t, "model_raw": score(raw, res)}
            pooled["model_raw"] += list(zip(raw, res, strict=True))
        for book in ("avg", "closing"):
            with_odds = [i for i, m in enumerate(test) if book in m.get("odds", {})]
            if len(with_odds) >= 0.8 * len(test):
                po = np.array([test[i]["odds"][book] for i in with_odds])
                rr = [res[i] for i in with_odds]
                row[book] = score(po, rr)
                row[f"model_on_{book}_matches"] = score(pm[with_odds], rr)
                pooled[book] += [(po[j], rr[j], pm[i]) for j, i in enumerate(with_odds)]
        pooled["model"] += list(zip(pm, res, strict=True))
        pooled["base"] += list(zip(pb, res, strict=True))
        pooled["calibration"] += list(zip(pm, res, strict=True))
        per_season.append(row)
    summary = {}
    for k in ("model", "base", "model_raw"):
        if pooled[k]:
            summary[k] = score(np.array([p for p, _ in pooled[k]]), [r for _, r in pooled[k]])
    for book in ("avg", "closing"):
        if pooled[book]:
            summary[book] = score(
                np.array([x[0] for x in pooled[book]]), [x[1] for x in pooled[book]]
            )
            summary[f"model_on_{book}_matches"] = score(
                np.array([x[2] for x in pooled[book]]), [x[1] for x in pooled[book]]
            )
    return {
        "seasons": per_season,
        "pooled": summary,
        "calibration": calibration(pooled["calibration"]),
    }


def calibration(pairs: list) -> list[dict]:
    """Predicted vs observed frequency, all three outcomes pooled, in 10% bins."""
    bins = [[] for _ in range(10)]
    for p, r in pairs:
        for i, o in enumerate(OUTCOMES):
            bins[min(int(p[i] * 10), 9)].append((p[i], r == o))
    return [
        {
            "from": i / 10,
            "n": len(b),
            "predicted": float(np.mean([x for x, _ in b])),
            "observed": float(np.mean([y for _, y in b])),
        }
        for i, b in enumerate(bins)
        if len(b) >= 20
    ]


# ---------------------------------------------------------------------------- tuning


GRID = {
    "half_life": (8.0, 12.0, 16.0, 24.0, 32.0, 48.0),
    "carry": (0.7, 0.85, 1.0),
    "features": tuple(FEATURE_SETS),
    "adjust": (False, True),
    "C": (0.05, 1.0),
}


def tune(history: list[dict], tune_seasons: Sequence[int], first_train: int) -> tuple[Params, list]:
    """Pick parameters by pooled RPS on the tuning seasons only."""
    trials = []
    for hl in GRID["half_life"]:
        for carry in GRID["carry"]:
            for adj in GRID["adjust"]:
                scored, _ = walk(history, Params(hl, carry, adjust=adj))
                for f in GRID["features"]:
                    for c in GRID["C"]:
                        p = Params(hl, carry, f, c, adj)
                        ev = evaluate(scored, p, tune_seasons, first_train)
                        trials.append((ev["pooled"]["model"]["rps"], p))
    trials.sort(key=lambda t: t[0])
    return trials[0][1], [{"rps": r, **vars(p)} for r, p in trials[:10]]


# ---------------------------------------------------------------------------- season sim


def simulate(
    table: dict[str, dict], fixtures: list[dict], probs: np.ndarray, n: int = 20000, seed: int = 42
) -> dict[str, dict]:
    """Monte Carlo of the rest of the season from fixed probabilities. ``table``: team →
    {points, gd}. Returns per team: mean points and P(title / top 4 / relegation)."""
    rng = np.random.default_rng(seed)
    teams = sorted(table)
    ix = {t: i for i, t in enumerate(teams)}
    pts = np.tile(np.array([table[t]["points"] for t in teams], float), (n, 1))
    gd = np.array([table[t]["gd"] for t in teams], float)
    u = rng.random((n, len(fixtures)))
    for j, (m, p) in enumerate(zip(fixtures, probs, strict=True)):
        h, a = ix[m["home"]], ix[m["away"]]
        home = u[:, j] < p[0]
        draw = (u[:, j] >= p[0]) & (u[:, j] < p[0] + p[1])
        pts[:, h] += 3 * home + draw
        pts[:, a] += 3 * (~home & ~draw) + draw
    # Rank by points, then current goal difference, then a random tiebreak.
    key = pts + gd[None, :] * 1e-3 + rng.random(pts.shape) * 1e-6
    rank = (-key).argsort(1).argsort(1) + 1
    nt = len(teams)
    return {
        t: {
            "points": float(pts[:, i].mean()),
            "points_p10": float(np.percentile(pts[:, i], 10)),
            "points_p90": float(np.percentile(pts[:, i], 90)),
            "title": float((rank[:, i] == 1).mean()),
            "top4": float((rank[:, i] <= 4).mean()),
            "relegation": float((rank[:, i] > nt - 3).mean()),
            "position": float(rank[:, i].mean()),
        }
        for t, i in ix.items()
    }


def next_round(
    fixtures: list[dict], now: datetime, days: int = 8, rounds: dict | None = None
) -> list[dict]:
    """The next round: upcoming fixtures from the next kickoff.

    With ``rounds`` ((home, away) → matchday, from FotMob) it is the first matchday that still
    has at least half its games to play, plus any leftovers of earlier matchdays (a Monday
    game, a rearranged midweek one) kicking off before that matchday ends. Without it, the
    window stops when a team would appear twice (the following round) or after ``days``."""
    ahead = sorted(
        (m for m in fixtures if not m["played"] and datetime.fromisoformat(m["kickoff"]) > now),
        key=lambda m: m["kickoff"],
    )
    if not ahead:
        return []
    rnd = {m["id"]: (rounds or {}).get((m["home"], m["away"])) for m in ahead}
    if rounds and all(r is not None for r in rnd.values()):
        teams = {t for m in fixtures for t in (m["home"], m["away"])}
        per_round: dict[int, int] = {}
        for r in rnd.values():
            per_round[r] = per_round.get(r, 0) + 1
        main = min((r for r, n in per_round.items() if 4 * n >= len(teams)), default=None)
        if main is not None:
            end = max(m["kickoff"] for m in ahead if rnd[m["id"]] == main)
            return [
                m
                for m in ahead
                if rnd[m["id"]] == main or (rnd[m["id"]] < main and m["kickoff"] <= end)
            ]
    first = datetime.fromisoformat(ahead[0]["kickoff"])
    out, seen = [], set()
    for m in ahead:
        if datetime.fromisoformat(m["kickoff"]) >= first + timedelta(days=days):
            break
        if m["home"] in seen or m["away"] in seen:
            break  # a team playing again = the next round has started
        seen |= {m["home"], m["away"]}
        out.append(m)
    return out


def today() -> date:
    return datetime.now().date()
