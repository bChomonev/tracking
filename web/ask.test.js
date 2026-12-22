// The page chat's searches (D-092), on a small made-up season. Run: node --test web/ask.test.js
const test = require("node:test");
const assert = require("node:assert/strict");
const { makeAsk } = require("./ask.js");

const flip = { W: "L", L: "W", D: "D" };
// [day, home, away, home goals, away goals]
const GAMES = [
  [1, "Alpha", "Beta", 2, 0], [2, "Gamma", "Real Delta", 1, 1], [3, "Gamma", "Beta", 3, 1], [4, "Beta", "Alpha", 0, 0],
  [5, "Real Delta", "Beta", 4, 3], [6, "Beta", "Gamma", 2, 0], [7, "Alpha", "Gamma", 1, 0], [8, "Real Delta", "Alpha", 0, 1],
];
const site = () => {
  const teams = {};
  for (const t of ["Alpha", "Beta", "Gamma", "Real Delta"]) teams[t] = { matches: [], metrics: [{ key: "npxg", label: "Chance quality", direction: 1, unit: "", decimals: 2, value: t.length, rank: 1, of: 4, league_avg: 5, season_average: 5, explain: "" }], players: [], shooting: { players: [] } };
  GAMES.forEach(([d, h, a, hg, ag], i) => {
    const res = hg > ag ? "W" : hg < ag ? "L" : "D";
    const m = (opponent, is_home, f, g, result) => ({ match_id: i, kickoff_utc: `2026-09-0${d}T15:00:00.000Z`, round: "1", opponent, is_home, goals_for: f, goals_against: g, result, xg: 1.5, xg_conceded: 1, opponent_league_position: 2 });
    teams[h].matches.push(m(a, true, hg, ag, res));
    teams[a].matches.push(m(h, false, ag, hg, flip[res]));
  });
  teams.Alpha.players = [{ name: "José Núñez", position: "ST", apps: 4, minutes: 360, top_speed_kmh: 33, effort_percentile: 50, metrics: { xg_xa: { value: 0.5, percentile: 80 } }, trend: { composite: { recent: 70, before: 50, call: "up" } } }];
  teams.Alpha.shooting.players = [{ name: "José Núñez", goals: 3, shots: 10, shots_per90: 2.5, npxg: 2, npxg_per_shot: 0.2, on_target_pct: 40 }];
  const fx = (id, home, away, p) => ({ id, kickoff: "2026-09-12 15:00:00", home, away, p, goals: { over_2_5: 0.72, btts: 0.5, exp_home: 1.6, exp_away: 1.2 } });
  const past = (p, result, score) => ({ id: "9", kickoff: "2026-09-05 15:00:00", home: "Alpha", away: "Beta", p, result, score, round: 1 });
  return {
    generated_at: "2026-09-09T10:00:00Z",
    leagues: { pl: {
      competition: "Premier League", teams, table: Object.keys(teams).map((team, i) => ({ team, position: i + 1, points: 5, deserved_points: 3.5 })),
      predictions: { next_round: [fx("1", "Alpha", "Beta", [0.8, 0.1496, 0.0504]), fx("2", "Gamma", "Real Delta", [0.3, 0.3, 0.4])], record: { matches: [past([0.8, 0.0996, 0.1004], "A", "0-1"), past([0.8, 0.11, 0.09], "H", "1-0")] } },
    } },
    picks: { double_chance: [{ from: 0.9, to: 1, label: "90%+", picks: [], backtest: { n: 100, said: 0.93, happened: 0.91 }, season: { n: 1, hit: 1 } }], goals: { backtest: { over: { n: 50, said: 0.73, happened: 0.7 } }, season: { over: { n: 0, hit: 0 } }, picks: [] } },
  };
};
const ask = () => { const seen = [], a = makeAsk(site(), new Date("2026-09-10T00:00:00Z")), ts = a.tools((s) => seen.push(s)); return { a, seen, run: (n, i) => ts.find((t) => t.name === n).execute(i) }; };
const names = (r) => r.rows.map((x) => x.team);

test("teams away next that lost their last three away games", () => {
  const { run, seen } = ask();
  const r = run("find_teams", { venue: "away", next_match: "away", filters: [{ stat: "losing_streak", op: ">=", value: 3 }] });
  assert.deepEqual(names(r), ["Beta"]);
  assert.equal(r.rows[0].next, "away at Alpha, 2026-09-12: win 5% / draw 15% / lose 80%");
  assert.ok(!("_href" in r.rows[0])); // links are for the page only
  assert.equal(seen[0].rows[0]._href, "#pl/team/beta");
});

test("last N, streaks and sorting", () => {
  const { run } = ask();
  assert.deepEqual(names(run("find_teams", { filters: [{ stat: "unbeaten_streak", op: ">=", value: 4 }] })), ["Alpha"]);
  assert.equal(run("find_teams", { teams: ["Beta"], last_matches: 2, sort_by: "goals_for" }).rows[0].goals_for, 5);
  assert.equal(run("find_teams", { venue: "home", last_matches: 3 }).left_out_too_few_matches, 4);
});

test("a match is counted once when no team is asked for", () => {
  const { run } = ask();
  const all = run("find_matches", {});
  assert.equal(all.total, 8);
  assert.deepEqual([all.totals.home_wins, all.totals.draws, all.totals.away_wins], [5, 2, 1]);
  assert.equal(run("find_matches", { filters: [{ stat: "total_goals", op: ">=", value: 7 }] }).total, 1);
  const lost = run("find_matches", { team: "beta", venue: "away", result: "loss" });
  assert.deepEqual(lost.rows.map((x) => x.score), ["3-4", "1-3", "0-2"]);
});

test("chances are filtered before rounding, as the Picks tiers are", () => {
  const { run } = ask();
  const at = (stat, value) => [{ stat, op: ">=", value }];
  assert.equal(run("find_fixtures", { filters: at("favourite_or_draw", 95) }).total, 0); // 94.96
  assert.equal(run("find_fixtures", { filters: at("favourite_or_draw", 94) }).rows[0].favourite_or_draw, 95);
  const p = run("past_predictions", { filters: at("favourite_or_draw", 90) }); // 89.96 is out
  assert.deepEqual(p.all_that_fit_the_filters, { predictions: 1, favourite_won: 1, favourite_drew: 0, favourite_lost: 0 });
  assert.match(run("find_fixtures", { filters: at("over_2_5", 70) }).rows[0].over_2_5_record, /happened 70% of 50/);
});

test("names are read loosely, but never guessed", () => {
  const { run } = ask();
  assert.equal(run("find_players", { name: "nunez" }).rows[0].goals_no_penalties, 3);
  assert.equal(run("find_teams", { teams: ["delta"] }).total, 1);
  assert.throws(() => run("find_teams", { teams: ["Omega"] }), /no team called/);
  assert.throws(() => run("find_teams", { filters: [{ stat: "luck", op: ">", value: 1 }] }), /unknown stat/);
  assert.throws(() => run("find_teams", { venue: "sideways" }), /venue must be/);
});

test("what Claude is sent stays inside the page API's limits", () => {
  const { a } = ask();
  for (const t of a.tools()) {
    assert.ok(t.description.length <= 1000, t.name);
    assert.ok(JSON.stringify(t.inputSchema).length <= 4000, t.name);
  }
  assert.match(a.instructions("the Picks tab"), /The reader is looking at: the Picks tab/);
});
