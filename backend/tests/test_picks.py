"""The round at a glance (corridor.picks): tiers with their own records."""

from corridor import picks


def _league(key, comp, fixtures, record=(), bands=(), over_bins=(), previews=None):
    return {
        "competition": comp,
        "predictions": {
            "next_round": fixtures,
            "record": {"matches": list(record)},
            "mistakes": {"bands": {"win_or_draw": list(bands)}},
            "backtest_goals": {"calibration_over": list(over_bins)},
        },
        "previews": previews or {"fixtures": {}, "backtest": {}},
    }


def _fx(i, home, away, p, over=0.5):
    return {
        "id": str(i),
        "kickoff": f"2026-11-0{i} 15:00:00",
        "home": home,
        "away": away,
        "p": p,
        "goals": {"over_2_5": over, "exp_home": 1.5, "exp_away": 1.2},
    }


def test_double_chance_tiers_pick_the_favourite_and_pool_the_records():
    pl = _league(
        "pl",
        "Premier League",
        [
            _fx(1, "A", "B", [0.70, 0.22, 0.08]),
            _fx(2, "C", "D", [0.10, 0.25, 0.65]),
            _fx(3, "E", "F", [0.40, 0.30, 0.30]),
        ],
        record=[
            {"result": "H", "p": [0.72, 0.20, 0.08]},  # 92%: came in
            {"result": "A", "p": [0.72, 0.20, 0.08]},  # 92%: did not
            {"result": "D", "p": [0.10, 0.25, 0.65]},  # 90% X2: came in
        ],
        bands=[{"from": 0.9, "to": 1.0, "n": 100, "said": 0.93, "happened": 0.91}],
    )
    de = _league(
        "bundesliga",
        "Bundesliga",
        [_fx(4, "G", "H", [0.55, 0.25, 0.20])],
        bands=[{"from": 0.9, "to": 1.0, "n": 100, "said": 0.95, "happened": 0.89}],
    )
    tiers = picks.double_chance({"pl": pl, "bundesliga": de})
    top = tiers[0]
    assert top["label"] == "90%+" and [x["call"] for x in top["picks"]] == ["1X", "X2"]
    assert top["picks"][0]["favourite"] == "A" and top["picks"][0]["p"] == 0.92
    assert top["backtest"] == {"n": 200, "said": 0.94, "happened": 0.9}
    assert top["season"] == {"n": 3, "hit": 2}
    assert tiers[2]["picks"][0]["home"] == "G" and tiers[2]["label"] == "80–85%"  # 0.55 + 0.25
    assert sum(len(t["picks"]) for t in tiers) == 4  # E v F at exactly 70% is in


def test_goals_shooters_and_cards_apply_their_floors():
    previews = {
        "fixtures": {
            "1": {
                "sides": {
                    "home": {
                        "team": "A",
                        "shooters": [
                            {
                                "name": "S1",
                                "role": "ST",
                                "p_shot2": 0.62,
                                "exp_shots": 2.1,
                                "p_goal": 0.3,
                            }
                        ],
                    },
                    "away": {
                        "team": "B",
                        "shooters": [
                            {
                                "name": "S2",
                                "role": "W",
                                "p_shot2": 0.31,
                                "exp_shots": 1.2,
                                "p_goal": 0.1,
                            }
                        ],
                    },
                },
                "cards": {
                    "p_home_more": 0.70,
                    "p_away_more": 0.15,
                    "exp_home": 2.6,
                    "exp_away": 1.4,
                },
            }
        },
        "backtest": {
            "shooters": {
                "2025": {
                    "calibration_shot2": [
                        {"from": 0.6, "n": 50, "predicted": 0.64, "observed": 0.6}
                    ]
                }
            },
            "cards": {"matches": 400, "more_cards_side": 0.61},
        },
    }
    lg = _league(
        "pl",
        "Premier League",
        [
            _fx(1, "A", "B", [0.5, 0.3, 0.2], over=0.74),
            _fx(2, "C", "D", [0.5, 0.3, 0.2], over=0.25),
        ],
        record=[{"result": "H", "p": [0.5, 0.3, 0.2], "score": "3-1", "over_2_5": 0.75}],
        over_bins=[
            {"from": 0.7, "n": 100, "predicted": 0.74, "observed": 0.70},
            {"from": 0.2, "n": 100, "predicted": 0.25, "observed": 0.28},
        ],
        previews=previews,
    )
    g = picks.goals({"pl": lg})
    assert [x["call"] for x in g["picks"]] == ["Under 2.5", "Over 2.5"] and g["picks"][0][
        "p"
    ] == 0.75
    assert g["backtest"]["over"] == {"n": 100, "said": 0.74, "happened": 0.7}
    assert g["backtest"]["under"]["happened"] == 0.72 and g["season"]["over"] == {"n": 1, "hit": 1}
    sh = picks.shooters({"pl": lg})
    assert [x["name"] for x in sh["top"]] == ["S1", "S2"] and sh["top"][0]["band"][
        "happened"
    ] == 0.6
    c = picks.cards({"pl": lg})
    assert c["picks"] == [
        {
            "league": "pl",
            "competition": "Premier League",
            "id": "1",
            "kickoff": "2026-11-01 15:00:00",
            "home": "A",
            "away": "B",
            "call": "A more yellows",
            "p": 0.7,
            "expected": [2.6, 1.4],
        }
    ]
    assert c["backtest"] == {"n": 400, "happened": 0.61}


def test_why_says_only_the_numbers_that_support_the_call():
    att = lambda v, r, of=20: {"value": v, "rank": r, "of": of}  # noqa: E731
    pairings = {
        "home_attack_v_away_defence": [{"attack": att(3.3, 1), "defence": att(0.8, 3)}],
        "away_attack_v_home_defence": [{"attack": att(0.9, 18), "defence": att(1.0, 5)}],
    }
    shape = {
        "A": {"recent_form": {"last_matches": 5, "xg_diff": {"call": "steady"}}},
        "B": {
            "recent_form": {
                "last_matches": 5,
                "xg_diff": {"call": "down", "recent": -0.3, "before": 0.5},
            }
        },
    }
    w = picks.why({"pairings": pairings, "shape": shape}, True, "A", "B")
    # A's attack is 1st (said), B's defence is 3rd (good: not said); B's attack is 18th (said),
    # A's defence 5th (top third: said); B trending down (said).
    assert w == (
        "A create 3.3 npxG a match (1st of 20); B create 0.9 (18th of 20); A concede 1.0 (5th); "
        "B trending down: -0.30 a match over the last 5 against +0.50 before."
    )
    # A fourth clause (the favourite also trending up) is dropped: three read, five don't.
    shape["A"]["recent_form"]["xg_diff"] = {"call": "up", "recent": 1.0, "before": 0.2}
    w = picks.why({"pairings": pairings, "shape": shape}, True, "A", "B")
    assert w.endswith("A trending up: +1.00 a match over the last 5 against +0.20 before.")
    assert "B trending" not in w
    # Nothing supports the call → nothing said.
    mid = {
        "home_attack_v_away_defence": [{"attack": att(1.2, 10), "defence": att(1.2, 9)}],
        "away_attack_v_home_defence": [{"attack": att(1.2, 11), "defence": att(1.2, 10)}],
    }
    assert picks.why({"pairings": mid, "shape": {}}, True, "A", "B") is None
    assert picks.why(None, True, "A", "B") is None


def _goals_league(comp, fixtures, record=(), btts_beats_base=True, cs_bins=(), btts_bins=()):
    lg = _league("x", comp, fixtures, record=record)
    lg["predictions"]["backtest_goals"]["markets"] = {
        "btts": {
            "n": 500,
            "brier": 0.24 if btts_beats_base else 0.26,
            "brier_base": 0.25,
            "rate": 0.55,
            "calibration": list(btts_bins),
        },
        "clean_sheet": {
            "n": 1000,
            "brier": 0.17,
            "brier_base": 0.18,
            "rate": 0.25,
            "calibration": list(cs_bins),
        },
    }
    return lg


def _gfx(i, home, away, btts=0.5, cs=(0.2, 0.2)):
    f = _fx(i, home, away, [0.4, 0.3, 0.3])
    f["goals"] |= {"btts": btts, "clean_sheet_home": cs[0], "clean_sheet_away": cs[1]}
    return f


def test_btts_is_called_yes_only_and_only_where_it_beats_the_base_rate():
    bins = [{"from": 0.7, "n": 40, "predicted": 0.73, "observed": 0.76}]
    de = _goals_league(
        "Bundesliga",
        [_gfx(1, "A", "B", btts=0.72), _gfx(2, "C", "D", btts=0.2)],  # a "no" is never called
        record=[
            {"p": [0.4, 0.3, 0.3], "btts": 0.71, "score": "2-1"},
            {"p": [0.4, 0.3, 0.3], "btts": 0.75, "score": "0-1"},
            {"p": [0.4, 0.3, 0.3], "btts": 0.5, "score": "1-1"},  # under the floor
        ],
        btts_bins=bins,
    )
    es = _goals_league("La Liga", [_gfx(3, "E", "F", btts=0.8)], btts_beats_base=False)
    g = picks.goals({"bundesliga": de, "laliga": es})
    calls = [(x["home"], x["call"]) for x in g["picks"]]
    assert calls == [("A", "Both teams score")]
    assert g["btts_leagues"] == ["bundesliga"]
    assert g["picks"][0]["band"] == {"n": 40, "said": 0.73, "happened": 0.76}
    assert g["season"]["btts"] == {"n": 2, "hit": 1}


def test_under_call_carries_the_under_record():
    lg = _league(
        "pl",
        "Premier League",
        [_fx(1, "A", "B", [0.4, 0.3, 0.3], over=0.25)],
        over_bins=[{"from": 0.2, "n": 50, "predicted": 0.26, "observed": 0.3}],
    )
    (x,) = picks.goals({"pl": lg})["picks"]
    assert x["call"] == "Under 2.5" and x["p"] == 0.75
    assert x["band"] == {"n": 50, "said": 0.74, "happened": 0.7}


def test_clean_sheets_rank_sides_over_the_floor_with_their_band():
    bins = [
        {"from": 0.4, "n": 300, "predicted": 0.44, "observed": 0.41},
        {"from": 0.5, "n": 100, "predicted": 0.54, "observed": 0.45},
    ]
    lg = _goals_league(
        "Premier League",
        [_gfx(1, "A", "B", cs=(0.55, 0.05)), _gfx(2, "C", "D", cs=(0.1, 0.42))],
        record=[
            {"p": [0.4, 0.3, 0.3], "clean_sheet_home": 0.5, "score": "1-0"},  # kept
            {"p": [0.4, 0.3, 0.3], "clean_sheet_away": 0.45, "score": "2-0"},  # didn't
        ],
        cs_bins=bins,
    )
    cs = picks.clean_sheets({"pl": lg})
    assert [(x["team"], x["opponent"], x["p"]) for x in cs["top"]] == [
        ("A", "B", 0.55),
        ("D", "C", 0.42),
    ]
    assert cs["top"][0]["band"]["happened"] == 0.45 and cs["top"][1]["band"]["n"] == 300
    assert cs["top"][1]["exp_against"] == 1.5
    assert cs["season"] == {"n": 2, "hit": 1} and cs["rate"] == 0.25
    assert cs["backtest"]["n"] == 400


def test_scorers_rank_starters_by_goal_chance():
    def sh(name, p_goal):
        return {"name": name, "role": "ST", "p_shot2": 0.5, "exp_shots": 2.0, "p_goal": p_goal}

    previews = {
        "fixtures": {
            "1": {
                "sides": {
                    "home": {"team": "A", "shooters": [sh("S1", 0.31), sh("S2", 0.44)]},
                    "away": {"team": "B", "shooters": [sh("S3", None)]},
                }
            }
        },
        "backtest": {
            "shooters": {
                "2025": {
                    "calibration_goal": [
                        {"from": 0.3, "n": 200, "predicted": 0.33, "observed": 0.3},
                        {"from": 0.4, "n": 30, "predicted": 0.44, "observed": 0.43},
                    ]
                }
            }
        },
    }
    lg = _league("pl", "Premier League", [_fx(1, "A", "B", [0.4, 0.3, 0.3])], previews=previews)
    sc = picks.scorers({"pl": lg})
    assert [x["name"] for x in sc["top"]] == ["S2", "S1"] and sc["n_starters"] == 2
    assert sc["top"][0]["band"] == {"n": 30, "said": 0.44, "happened": 0.43}
    assert sc["top"][1]["opponent"] == "B"


def test_goal_market_rates_and_calibration():
    from corridor import predict as P

    played = [{"hg": 2, "ag": 1}, {"hg": 0, "ag": 0}, {"hg": 3, "ag": 0}, {"hg": 1, "ag": 3}]
    r = P._goal_rates(played)
    assert r["over_2_5"] == 0.75 and r["btts"] == 0.5 and r["clean_sheet"] == 0.375
    mk = {"over_1_5": 0.8, "over_2_5": 0.6, "over_3_5": 0.3, "btts": 0.5}
    mk |= {"clean_sheet_home": 0.4, "clean_sheet_away": 0.1}
    calls = list(P._goal_calls(mk, 1, 0, r))
    assert ("clean_sheet", 0.4, True, 0.375) in calls and ("btts", 0.5, False, 0.5) in calls
    assert len(calls) == 6
    cal = P._calibration([(0.35, True)] * 20 + [(0.31, False)] * 20 + [(0.9, True)] * 5)
    assert len(cal) == 1 and cal[0]["from"] == 0.3 and cal[0]["n"] == 40  # 0.9 bin too thin
    assert round(cal[0]["predicted"], 6) == 0.33 and cal[0]["observed"] == 0.5
