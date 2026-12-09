from corridor import post as POST
from corridor.scripts.post import check, to_markdown


def _post(text):
    return {
        "title": "T",
        "subtitle": "S",
        "sections": [{"heading": "H", "paragraphs": [text]}],
        "chart_captions": {},
    }


def test_numbers_must_come_from_the_fact_sheet():
    facts = {"match": {"xg_for": 0.8, "xg_against": 1.62}, "performance_score": {"elite_score": 16}}
    assert check(_post("United made 0.8 xG to Spurs' 1.62, an elite score of 16."), facts) == []
    problems = check(_post("United made 0.8 xG but 2.4 would have won it."), facts)
    assert problems and "2.4" in problems[0]
    assert check({"title": "no sections"}, facts)


def test_markdown_places_charts_and_the_ai_note():
    post = {
        "title": "T",
        "subtitle": "S",
        "sections": [{"heading": f"H{i}", "paragraphs": ["p"]} for i in range(4)],
        "chart_captions": {"lines": "L", "shots": "Sh", "xg": "X"},
    }
    md = to_markdown(post, {"lines": "lines.png", "shots": "shots.png", "xg": "xg.png"})
    assert md.index("## H0") < md.index("lines.png") < md.index("## H1") < md.index("shots.png")
    assert "AI assistant" in md


def test_standouts_count_ties_so_common_numbers_are_not_notable():
    from corridor.post import standouts

    # 30 full-backs' games: everyone dispossessed 0 times; duels won 1..30.
    pool = [
        {
            "match_id": i,
            "team": "X",
            "name": f"p{i}",
            "role": "FB",
            "minutes": 90,
            "duels_won": i,
            "dispossessed": 0,
        }
        for i in range(1, 31)
    ]
    me = {
        "match_id": 99,
        "team": "Us",
        "name": "Dalot",
        "role": "FB",
        "minutes": 90,
        "duels_won": 31,
        "dispossessed": 0,
    }
    (row,) = standouts(pool + [me], 99, "Us")
    assert [t["stat"] for t in row["best_of_the_season_for_his_role"]] == ["duels won"]
    best = row["best_of_the_season_for_his_role"][0]
    assert best["games_with_better"] == 0 and best["games_with_the_same"] == 0
    assert best["games_compared"] == 30


def test_ucl_view_keeps_league_lines_but_not_for_uefa_running():
    """The distance gap to the opponent is the exception (D-089): both sides of a match are
    measured the same way, so it keeps its league lines."""
    from corridor.post import ucl_view

    line = {"value": 1.0}
    prof = {
        "metrics": [
            {"key": "npxg", "best_line": line, "worst_line": line, "impact": {"tier": "decisive"}},
            {
                "key": "distance_gap_km",
                "best_line": line,
                "worst_line": line,
                "impact": {"tier": "decisive"},
            },
            {
                "key": "distance_km",
                "best_line": line,
                "worst_line": line,
                "impact": {"tier": "helps"},
            },
        ],
        "ucl": {
            "matches": [],
            "metrics": [{"key": "npxg"}, {"key": "distance_gap_km"}, {"key": "distance_km"}],
        },
    }
    by = {m["key"]: m for m in ucl_view(prof)["metrics"]}
    assert by["npxg"]["best_line"] == line and by["npxg"]["impact"]["tier"] == "decisive"
    assert by["distance_gap_km"]["best_line"] == line
    assert by["distance_gap_km"]["impact"]["tier"] == "decisive"
    assert by["distance_km"]["best_line"] is None and by["distance_km"]["impact"] is None


def test_note_numbers_and_chart_values_must_come_from_the_fact_sheet(tmp_path):
    from corridor.post import chart_note
    from corridor.scripts.post import check_notes

    facts = {"match": {"xg_for": 0.92, "xg_against": 1.41}, "set_pieces": 1.187}
    ok = {
        "notes": [
            {
                "text": "Leeds' chances were worth 1.41 goals; ours 0.92.",
                "chart": {
                    "bars": [{"label": "Leeds", "value": 1.41}, {"label": "Us", "value": 0.92}],
                    "reference": None,
                },
            }
        ]
    }
    assert check_notes(ok, facts) == []
    bad = {
        "notes": [
            {"text": "Ours were worth 0.92.", "chart": {"bars": [{"label": "x", "value": 2.7}]}}
        ]
    }
    assert "2.7" in check_notes(bad, facts)[0]
    assert check_notes({"notes": []}, facts)
    chart_note(ok["notes"][0]["chart"] | {"title": "T", "unit": "goals"}, tmp_path / "n.png")
    assert (tmp_path / "n.png").stat().st_size > 1000


def test_seo_puts_home_side_first_and_uses_search_names():
    facts = {
        "team": "Manchester United",
        "competition": "Premier League",
        "match": {
            "opponent": "Leeds United",
            "venue": "away",
            "date": "2026-10-18",
            "score": "2-1",
            "xg_for": 0.92,
            "xg_against": 1.41,
            "possession_pct": 39.0,
        },
        "running_vs_opponent": {"distance_more_than_opponent_km": -4.2},
    }
    s = POST.seo(facts)
    assert s["title"] == "Leeds United 1-2 Man Utd: xG, stats and who stood out"
    assert (
        "18 Oct 2026" in s["description"]
        and "out-run by Leeds United by 4.2 km" in s["description"]
    )
    assert len(s["description"]) <= 160
    assert s["slug"] == "leeds-united-1-2-man-utd-xg-stats"


def test_reddit_check_needs_link_line_and_fact_sheet_numbers():
    from corridor.scripts.post import check_reddit, reddit_markdown

    facts = {"match": {"xg_for": 0.92, "xg_against": 1.41}}
    good = {
        "title": "Leeds 1-1 United",
        "body": "xG 0.92 to 1.41.\n\nMore: {LINK}",
        "comment": "Their chances: 1.41.",
        "chart": "xg",
    }
    assert check_reddit(good, facts) == []
    assert check_reddit(good | {"body": "xG 0.92 to 1.41."}, facts)
    assert check_reddit(good | {"comment": "We ran 7.7 km more."}, facts)
    md = reddit_markdown(good, "https://x.test/p/a", {"xg": "xg.png"})
    assert "More: https://x.test/p/a" in md and "xg.png" in md and "{LINK}" not in md
    assert "old.reddit.com/r/reddevils/submit?selftext=true&title=Leeds+1-1+United" in md


def test_running_vs_role_is_per_90_and_counts_games_with_more():
    pool = [
        {"role": "CM", "minutes": 90, "distance_m": 9000 + 100 * i, "sprints": float(i)}
        for i in range(30)
    ]
    me = {"role": "CM", "minutes": 45, "distance_m": 5000, "sprints": 2.0}
    rows = {r["stat"]: r for r in POST.running_vs_role(me, pool)}
    assert rows["km covered per 90"]["value"] == 10.0  # 5 km in 45 minutes
    assert rows["km covered per 90"]["games_with_more"] == 19  # 10.1 … 11.9 km
    assert rows["sprints per 90"]["games_with_more"] == 25  # 4 per 90; 5 … 29 are more
    assert all("opponent had the ball" not in s for s in rows)  # no data, no row


def _page(first, second, goals):
    """A FotMob page with per-half stats [home, away] and goals (minute, is_home)."""

    def period(xg_home, xg_away, bc_home, bc_away):
        return {
            "stats": [
                {
                    "title": "Top stats",
                    "stats": [
                        {"key": "BallPossesion", "stats": [60, 40]},
                        {"key": "expected_goals", "stats": [str(xg_home), str(xg_away)]},
                        {"key": "big_chance", "stats": [bc_home, bc_away]},
                        {"key": "accurate_passes", "stats": ["174 (78%)", "186 (84%)"]},
                    ],
                },
                {
                    "title": "Expected goals (xG)",
                    "stats": [
                        {"key": "expected_goals", "type": "title", "stats": [None, None]},
                        {
                            "key": "expected_goals_non_penalty",
                            "stats": [str(xg_home), str(xg_away)],
                        },
                    ],
                },
            ]
        }

    return {
        "content": {
            "stats": {
                "Periods": {"All": {}, "FirstHalf": period(*first), "SecondHalf": period(*second)}
            },
            "matchFacts": {
                "events": {
                    "events": [
                        {"type": "Goal", "time": t, "isHome": h, "nameStr": "x"} for t, h in goals
                    ]
                }
            },
        }
    }


def test_half_stats_split_the_match_at_half_time_from_the_teams_side():
    page = _page((0.44, 1.15, 1, 4), (1.78, 0.09, 3, 0), [(45, False), (50, True), (64, True)])
    h = POST.half_stats(page, home=False)  # we are the away side
    assert h["first_half"]["us"] == {
        "possession_pct": 40,
        "xg": 1.15,
        "big_chances": 4,
        "accurate_passes": 186,
        "npxg": 1.15,
        "goals": 1,
    }
    assert h["first_half"]["them"]["big_chances"] == 1
    assert h["first_half"]["npxg_margin"] == 0.71
    assert h["second_half"]["us"]["goals"] == 0
    assert h["second_half"]["them"]["goals"] == 2
    assert h["second_half"]["npxg_margin"] == -1.69
    assert POST.half_stats({"content": {"stats": {"Periods": {"All": {}}}}}, True) is None


def test_season_halves_total_each_half_and_count_the_ones_lost_on_chance_quality():
    a = {
        "opponent": "A",
        "kickoff_utc": "2026-09-01T15:00:00Z",
        "is_home": True,
        "goals_for": 1,
        "goals_against": 0,
    }
    b = {
        "opponent": "B",
        "kickoff_utc": "2026-08-20T15:00:00Z",
        "is_home": False,
        "goals_for": 0,
        "goals_against": 2,
        "competition": "ucl",
    }
    out = POST.season_halves(
        [
            (a, _page((0.2, 0.9, 0, 1), (1.4, 0.3, 2, 0), [(70, True)])),
            (b, _page((0.5, 0.6, 1, 1), (0.1, 0.8, 0, 1), [(10, True), (80, True)])),
        ]
    )
    assert [r["opponent"] for r in out["matches"]] == ["B", "A"]  # date order
    assert out["matches"][0]["first_half"] == {
        "npxg_for": 0.6,
        "npxg_against": 0.5,
        "npxg_margin": 0.1,
        "goals": "0-1",
    }
    t = out["totals"]
    assert t["first_half"]["matches_lost_on_chance_quality"] == 1
    assert t["second_half"]["matches_lost_on_chance_quality"] == 0
    assert t["first_half"]["npxg_margin_total"] == -0.6
    assert t["second_half"]["npxg_margin_total"] == 1.8
    assert t["first_half"]["goals_against_total"] == 1


def test_job_vs_role_places_a_player_on_his_positions_numbers():
    # 40 centre-backs' games: duels won 1..40, all winning half their duels, 5 sprints.
    pool = [
        {"role": "CB", "minutes": 90, "duels_won": i, "duels_lost": i, "sprints": 5.0}
        for i in range(1, 41)
    ]
    me = {"role": "CB", "minutes": 45, "duels_won": 30, "duels_lost": 1, "sprints": 1.0}
    rows = {r["stat"]: r for r in POST.job_vs_role(me, pool)}
    assert rows["duels won per 90"]["value"] == 60.0  # 30 in 45 minutes
    assert rows["duels won per 90"]["standing"] == "top 1%"  # nobody had more
    assert rows["share of his duels won (%)"]["standing"] == "top 1%"
    assert rows["sprints per 90"]["standing"] == "bottom 1%"  # 2 per 90, everyone else 5
    assert "ball recoveries per 90" not in rows  # no data, no row
    # Ties count: a number shared with every other game is not rare.
    same = {"role": "CB", "minutes": 90, "duels_won": 5, "duels_lost": 5, "sprints": 5.0}
    tied = {r["stat"]: r for r in POST.job_vs_role(same, pool)}
    assert tied["sprints per 90"]["standing"] == "top 100%"
    few = {"role": "CB", "minutes": 90, "duels_won": 2, "duels_lost": 1, "sprints": 5.0}
    assert "share of his duels won (%)" not in {r["stat"] for r in POST.job_vs_role(few, pool)}
    assert POST.job_vs_role({"role": "GK", "minutes": 90}, pool) == []
