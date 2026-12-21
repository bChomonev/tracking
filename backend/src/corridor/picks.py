"""The round at a glance, every league together (D-073): the calls the models are surest
of, each tier next to its own track record, so the page audits itself.

Four lists, from what the league files already hold (nothing is recomputed):

* **Favourite to win or draw** (1X / X2) in tiers from 90%+ down to 70%, each with the
  held-out band record (D-060's "when we say it, does it happen?", pooled across leagues)
  and this season's running count from the prediction record.
* **Goals**: over or under 2.5 only when the scoreline model is at 70%+, with the pooled
  held-out calibration for that band and this season's running count.
  Both teams to score joins it at 70%+ "yes" only, in leagues where it beats the base rate
  (D-090).
* **Shooters**: the starters most likely to have two or more shots, with the held-out rate
  for players given that chance.
* **Scorers** and **clean sheets** (D-090): the likeliest of each, ranked rather than
  called, every row next to the record for that chance.
* **Cards**: the side likelier to draw more yellows when the cards model is at 60%+; the
  only cards call the backtest supports (D-030).

No "value against the bookmakers": the record shows the model a few thousandths of RPS
behind them, so a disagreement is not an edge.
"""

from typing import Any

# Goal chances frozen with each logged prediction, for the season records (D-073, D-090).
GOAL_LOG_KEYS = ("over_1_5", "over_2_5", "over_3_5", "btts", "clean_sheet_home", "clean_sheet_away")
TIERS = ((0.90, 1.01), (0.85, 0.90), (0.80, 0.85), (0.75, 0.80), (0.70, 0.75))
GOALS_MIN = 0.70
BTTS_MIN = 0.70  # "yes" only: low BTTS chances run far too low in La Liga / Serie A (D-090)
CS_MIN, CS_TOP = 0.40, 10
SCORERS_TOP = 12
CARDS_MIN = 0.60
SHOOTERS_TOP = 12
OUTCOMES = ("H", "D", "A")


def _r(v: float | None, d: int = 3) -> float | None:
    return None if v is None else round(float(v), d)


def _dc(p: list[float]) -> tuple[int, float]:
    """(favourite index 0/2, chance to win or draw)."""
    fav = 0 if p[0] >= p[2] else 2
    return fav, p[fav] + p[1]


def _tier(x: float) -> int | None:
    for i, (lo, hi) in enumerate(TIERS):
        if lo <= x < hi:
            return i
    return None


def _pool(bins: list[dict], lo: float, hi: float, k_from: str, k_said: str, k_hit: str):
    """Pool calibration bins that start inside [lo, hi): n, mean said, mean happened."""
    sel = [b for b in bins if lo - 1e-9 <= b[k_from] < hi - 1e-9 and b.get("n")]
    n = sum(b["n"] for b in sel)
    if not n:
        return {"n": 0, "said": None, "happened": None}
    return {
        "n": n,
        "said": _r(sum(b[k_said] * b["n"] for b in sel) / n),
        "happened": _r(sum(b[k_hit] * b["n"] for b in sel) / n),
    }


def _band(bins: list[dict], p: float) -> dict:
    """The record for the tenth-wide band a chance falls in."""
    lo = min(int(p * 10), 9) / 10
    return _pool(bins, lo, lo + 0.1, "from", "predicted", "observed")


def _ord(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def why(matchup: dict | None, fav_home: bool, home: str, away: str) -> str | None:
    """Plain numbers behind a favourite, from the match page's pairings — and only the
    ones that support the call: the favourite's attack when it is in the league's top
    third, the opponent's defence when it is in the bottom half, the opponent's attack
    when it is in the bottom third, the favourite's defence when it is in the top third,
    and a form call ("trending up" / "down", D-061) when it points the same way. Nothing
    is said when nothing supports it."""
    if not matchup:
        return None
    fav, opp = (home, away) if fav_home else (away, home)
    pr = matchup.get("pairings") or {}
    h_att, a_att = "home_attack_v_away_defence", "away_attack_v_home_defence"
    fav_att = (pr.get(h_att if fav_home else a_att) or [{}])[0]
    opp_att = (pr.get(a_att if fav_home else h_att) or [{}])[0]
    parts = []
    a, d = fav_att.get("attack") or {}, fav_att.get("defence") or {}
    if a.get("rank") and a["rank"] <= a["of"] / 3:
        line = f"{fav} create {a['value']:.1f} npxG a match ({_ord(a['rank'])} of {a['of']})"
        if d.get("rank") and d["rank"] > d["of"] / 2:
            line += f"; {opp} concede {d['value']:.1f} ({_ord(d['rank'])})"
        parts.append(line)
    elif d.get("rank") and d["rank"] > d["of"] / 2:
        parts.append(
            f"{opp} concede {d['value']:.1f} npxG a match ({_ord(d['rank'])} of {d['of']})"
        )
    a, d = opp_att.get("attack") or {}, opp_att.get("defence") or {}
    if a.get("rank") and a["rank"] > 2 * a["of"] / 3:
        line = f"{opp} create {a['value']:.1f} ({_ord(a['rank'])} of {a['of']})"
        if d.get("rank") and d["rank"] <= d["of"] / 3:
            line += f"; {fav} concede {d['value']:.1f} ({_ord(d['rank'])})"
        parts.append(line)
    elif d.get("rank") and d["rank"] <= d["of"] / 3:
        parts.append(
            f"{fav} concede {d['value']:.1f} npxG a match ({_ord(d['rank'])} of {d['of']})"
        )
    shape = matchup.get("shape") or {}
    for team, good in ((fav, "up"), (opp, "down")):
        rf = ((shape.get(team) or {}).get("recent_form") or {}).get("xg_diff") or {}
        if rf.get("call") == good:
            parts.append(
                f"{team} trending {good}: {rf['recent']:+.2f} a match over the last "
                f"{shape[team]['recent_form']['last_matches']} against {rf['before']:+.2f} before"
            )
    return "; ".join(parts[:3]) + "." if parts else None  # three clauses read; five don't


def double_chance(leagues: dict[str, dict]) -> list[dict]:
    tiers: list[dict] = []
    for lo, hi in TIERS:
        tiers.append(
            {
                "from": lo,
                "to": min(hi, 1.0),
                "label": "90%+" if lo >= 0.9 else f"{round(lo * 100)}–{round(hi * 100)}%",
                "picks": [],
                "backtest": {"n": 0, "said": None, "happened": None},
                "season": {"n": 0, "hit": 0},
            }
        )
    bt_bins: list[dict] = []
    for key, lg in leagues.items():
        P = lg.get("predictions") or {}
        fixtures = (lg.get("previews") or {}).get("fixtures") or {}
        for f in P.get("next_round") or []:
            fav, p = _dc(f["p"])
            t = _tier(p)
            if t is None:
                continue
            matchup = (fixtures.get(str(f["id"])) or {}).get("matchup")
            tiers[t]["picks"].append(
                {
                    "league": key,
                    "competition": lg.get("competition"),
                    "id": f["id"],
                    "kickoff": f["kickoff"],
                    "home": f["home"],
                    "away": f["away"],
                    "favourite": f["home"] if fav == 0 else f["away"],
                    "call": "1X" if fav == 0 else "X2",
                    "p": _r(p),
                    "chances": [_r(x, 4) for x in f["p"]],
                    "why": why(matchup, fav == 0, f["home"], f["away"]),
                }
            )
        bt_bins += ((P.get("mistakes") or {}).get("bands") or {}).get("win_or_draw") or []
        for e in (P.get("record") or {}).get("matches") or []:
            if "result" not in e:
                continue
            fav, p = _dc(e["p"])
            t = _tier(p)
            if t is None:
                continue
            tiers[t]["season"]["n"] += 1
            tiers[t]["season"]["hit"] += e["result"] != ("A" if fav == 0 else "H")
    for t in tiers:
        t["backtest"] = _pool(bt_bins, t["from"], t["to"] + 1e-6, "from", "said", "happened")
        t["picks"].sort(key=lambda x: (-x["p"], x["kickoff"]))
    return tiers


def _fx(key: str, lg: dict, f: dict) -> dict:
    """The fixture fields every pick row carries."""
    return {
        "league": key,
        "competition": lg.get("competition"),
        "id": f["id"],
        "kickoff": f["kickoff"],
        "home": f["home"],
        "away": f["away"],
    }


def _market(P: dict, key: str) -> dict:
    return ((P.get("backtest_goals") or {}).get("markets") or {}).get(key) or {}


def _btts_ok(P: dict) -> bool:
    """Both teams to score is called only where it beats the base rate (D-073's rule)."""
    m = _market(P, "btts")
    return bool(m.get("n")) and m["brier"] < m["brier_base"]


def goals(leagues: dict[str, dict]) -> dict:
    picks: list[dict] = []
    bins: list[dict] = []
    btts_bins: list[dict] = []
    btts_from: list[str] = []
    season = {"over": {"n": 0, "hit": 0}, "under": {"n": 0, "hit": 0}, "btts": {"n": 0, "hit": 0}}
    for key, lg in leagues.items():
        P = lg.get("predictions") or {}
        if _btts_ok(P):
            btts_bins += _market(P, "btts").get("calibration") or []
            btts_from.append(key)
            for f in P.get("next_round") or []:
                b = (f.get("goals") or {}).get("btts")
                if b is not None and b >= BTTS_MIN:
                    picks.append(
                        _fx(key, lg, f) | {"call": "Both teams score", "p": _r(b), "market": "btts"}
                    )
            for e in (P.get("record") or {}).get("matches") or []:
                b = e.get("btts")
                if b is not None and b >= BTTS_MIN and "score" in e:
                    hg, ag = (int(x) for x in e["score"].split("-"))
                    season["btts"]["n"] += 1
                    season["btts"]["hit"] += hg > 0 and ag > 0
        for f in P.get("next_round") or []:
            g = f.get("goals") or {}
            over = g.get("over_2_5")
            if over is None:
                continue
            if over >= GOALS_MIN or over <= 1 - GOALS_MIN:
                picks.append(
                    _fx(key, lg, f)
                    | {
                        "call": "Over 2.5" if over >= GOALS_MIN else "Under 2.5",
                        "p": _r(over if over >= GOALS_MIN else 1 - over),
                        "market": "over" if over >= GOALS_MIN else "under",
                    }
                )
        bins += (P.get("backtest_goals") or {}).get("calibration_over") or []
        for e in (P.get("record") or {}).get("matches") or []:
            over = e.get("over_2_5")
            if over is None or "score" not in e:
                continue
            hg, ag = (int(x) for x in e["score"].split("-"))
            if over >= GOALS_MIN:
                season["over"]["n"] += 1
                season["over"]["hit"] += hg + ag > 2.5
            elif over <= 1 - GOALS_MIN:
                season["under"]["n"] += 1
                season["under"]["hit"] += hg + ag < 2.5
    over_bt = _pool(bins, GOALS_MIN, 1.01, "from", "predicted", "observed")
    under_bins = [
        b | {"predicted": 1 - b["predicted"], "observed": 1 - b["observed"]} for b in bins
    ]
    under_bt = _pool(under_bins, 0.0, 1 - GOALS_MIN, "from", "predicted", "observed")
    btts_bt = _pool(btts_bins, BTTS_MIN, 1.01, "from", "predicted", "observed")
    exp = {
        (k, f["id"]): _r(
            (f.get("goals") or {}).get("exp_home", 0) + (f.get("goals") or {}).get("exp_away", 0), 2
        )
        for k, lg in leagues.items()
        for f in (lg.get("predictions") or {}).get("next_round") or []
    }
    for x in picks:
        x["expected_goals"] = exp.get((x["league"], x["id"]))
        if x["market"] == "btts":
            x["band"] = _band(btts_bins, x["p"])
        elif x["market"] == "over":
            x["band"] = _band(bins, x["p"])
        else:  # an under call at p sits in the over band at 1 - p (bins already flipped)
            x["band"] = _band(under_bins, 1 - x["p"])
    picks.sort(key=lambda x: (-x["p"], x["kickoff"]))
    return {
        "min": GOALS_MIN,
        "btts_min": BTTS_MIN,
        "btts_leagues": btts_from,
        "picks": picks,
        "backtest": {"over": over_bt, "under": under_bt, "btts": btts_bt},
        "season": season,
    }


def _starters(leagues: dict[str, dict]) -> list[dict]:
    """Every expected starter of the round with his shot and scoring chances."""
    rows: list[dict] = []
    for key, lg in leagues.items():
        V = lg.get("previews") or {}
        P = {f["id"]: f for f in (lg.get("predictions") or {}).get("next_round") or []}
        for fid, fx in (V.get("fixtures") or {}).items():
            f = P.get(str(fid))
            if not f:
                continue
            for side in ("home", "away"):
                s = (fx.get("sides") or {}).get(side) or {}
                for sh in s.get("shooters") or []:
                    if sh.get("p_shot2") is None:
                        continue
                    rows.append(
                        {
                            "league": key,
                            "competition": lg.get("competition"),
                            "id": f["id"],
                            "kickoff": f["kickoff"],
                            "name": sh["name"],
                            "role": sh.get("role"),
                            "team": s.get("team"),
                            "opponent": f["away"] if side == "home" else f["home"],
                            "p_shot2": _r(sh["p_shot2"]),
                            "exp_shots": _r(sh.get("exp_shots"), 2),
                            "p_goal": _r(sh.get("p_goal")),
                        }
                    )
    return rows


def _shooter_bins(leagues: dict[str, dict], key: str) -> list[dict]:
    return [
        b
        for lg in leagues.values()
        for bt in (
            ((lg.get("previews") or {}).get("backtest") or {}).get("shooters") or {}
        ).values()
        for b in bt.get(key) or []
    ]


def shooters(leagues: dict[str, dict]) -> dict:
    rows = _starters(leagues)
    bins = _shooter_bins(leagues, "calibration_shot2")
    rows.sort(key=lambda x: (-x["p_shot2"], x["name"]))
    top = rows[:SHOOTERS_TOP]
    for r in top:
        lo = int(r["p_shot2"] * 10) / 10
        r["band"] = _pool(bins, lo, lo + 0.1, "from", "predicted", "observed")
    return {"top": top, "n_starters": len(rows)}


def scorers(leagues: dict[str, dict]) -> dict:
    """The starters likeliest to score a goal that isn't a penalty (D-090), each next to how
    often players given that chance did on past matches."""
    rows = [r for r in _starters(leagues) if r["p_goal"] is not None]
    bins = _shooter_bins(leagues, "calibration_goal")
    rows.sort(key=lambda x: (-x["p_goal"], x["name"]))
    top = rows[:SCORERS_TOP]
    for r in top:
        r["band"] = _band(bins, r["p_goal"])
    return {"top": top, "n_starters": len(rows)}


def clean_sheets(leagues: dict[str, dict]) -> dict:
    """The sides likeliest to keep a clean sheet (D-090): ranked, not called — a side keeps
    one about a quarter of the time — each next to the record for that chance."""
    rows: list[dict] = []
    bins: list[dict] = []
    n = rate = 0.0
    season = {"n": 0, "hit": 0}
    for key, lg in leagues.items():
        P = lg.get("predictions") or {}
        m = _market(P, "clean_sheet")
        bins += m.get("calibration") or []
        if m.get("n"):
            n += m["n"]
            rate += m["n"] * m["rate"]
        for f in P.get("next_round") or []:
            g = f.get("goals") or {}
            for side, other in (("home", "away"), ("away", "home")):
                p = g.get(f"clean_sheet_{side}")
                if p is not None and p >= CS_MIN:
                    rows.append(
                        _fx(key, lg, f)
                        | {
                            "team": f[side],
                            "opponent": f[other],
                            "p": _r(p),
                            "exp_against": _r(g.get(f"exp_{other}"), 2),
                        }
                    )
        for e in (P.get("record") or {}).get("matches") or []:
            if "score" not in e:
                continue
            hg, ag = (int(x) for x in e["score"].split("-"))
            for side, conceded in (("home", ag), ("away", hg)):
                p = e.get(f"clean_sheet_{side}")
                if p is not None and p >= CS_MIN:
                    season["n"] += 1
                    season["hit"] += conceded == 0
    rows.sort(key=lambda x: (-x["p"], x["kickoff"]))
    top = rows[:CS_TOP]
    for r in top:
        r["band"] = _band(bins, r["p"])
    return {
        "min": CS_MIN,
        "top": top,
        "rate": _r(rate / n) if n else None,
        "backtest": _pool(bins, CS_MIN, 1.01, "from", "predicted", "observed"),
        "season": season,
    }


def cards(leagues: dict[str, dict]) -> dict:
    picks: list[dict] = []
    n = hit = 0.0
    for key, lg in leagues.items():
        V = lg.get("previews") or {}
        P = {f["id"]: f for f in (lg.get("predictions") or {}).get("next_round") or []}
        for fid, fx in (V.get("fixtures") or {}).items():
            f, c = P.get(str(fid)), fx.get("cards") or {}
            if not f or not c:
                continue
            for side, p in (("home", c.get("p_home_more")), ("away", c.get("p_away_more"))):
                if p is not None and p >= CARDS_MIN:
                    picks.append(
                        {
                            "league": key,
                            "competition": lg.get("competition"),
                            "id": f["id"],
                            "kickoff": f["kickoff"],
                            "home": f["home"],
                            "away": f["away"],
                            "call": f"{f[side]} more yellows",
                            "p": _r(p),
                            "expected": [_r(c.get("exp_home"), 1), _r(c.get("exp_away"), 1)],
                        }
                    )
        bt = (V.get("backtest") or {}).get("cards") or {}
        if bt.get("matches") and bt.get("more_cards_side") is not None:
            n += bt["matches"]
            hit += bt["matches"] * bt["more_cards_side"]
    picks.sort(key=lambda x: (-x["p"], x["kickoff"]))
    return {
        "min": CARDS_MIN,
        "picks": picks,
        "backtest": {"n": int(n), "happened": _r(hit / n) if n else None},
    }


def build(leagues: dict[str, dict]) -> dict[str, Any]:
    """Everything the Picks tab shows, from the leagues' predictions and previews."""
    return {
        "double_chance": double_chance(leagues),
        "goals": goals(leagues),
        "shooters": shooters(leagues),
        "scorers": scorers(leagues),
        "clean_sheets": clean_sheets(leagues),
        "cards": cards(leagues),
        "leagues": {k: lg.get("competition") for k, lg in leagues.items()},
    }
