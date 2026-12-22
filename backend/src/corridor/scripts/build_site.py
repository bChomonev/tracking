"""Render the static site: the Premier League overview plus every team's breakdown, with
the analyst's read for the focus team.

    uv run python -m corridor.scripts.build_site [--season 2026]

Reads data/site/{season}/league.json (+ predictions.json, previews.json and analysis.json
if present) and writes data/site/{season}/index.html (gitignored).
"""

import argparse
import base64
import gzip
import json
from datetime import UTC, datetime
from pathlib import Path

from corridor import cup, picks
from corridor.ingest import fotmob
from corridor.ingest.http import DATA_DIR
from corridor.leagues import LEAGUES, site_dir
from corridor.picks import GOAL_LOG_KEYS

PAGE_LIMIT = 16 * 1024 * 1024  # artifact content cap
TEMPLATE = Path(__file__).resolve().parents[4] / "web" / "united.html"
ASK = TEMPLATE.with_name("ask.js")  # the page chat's searches (D-092)


def add_next_cup(leagues: dict, season: int, now: str) -> None:
    """Each focus team's next Champions League game, fixture and numbers only (D-049)."""
    rows_path = DATA_DIR / "processed" / str(season) / "ucl" / "team_matches.json"
    if not rows_path.exists():
        return
    rows = json.loads(rows_path.read_text())
    teams = {r["team"] for r in rows}
    if not any(lg.get("focus_team") in teams for lg in leagues.values()):
        return
    try:
        fixtures = fotmob.league_matches(f"{season}/{season + 1}", fotmob.CHAMPIONS_LEAGUE)
    except Exception as e:  # noqa: BLE001 — no fixture list → no card, the site still builds
        print(f"next Champions League game skipped: {e}")
        return
    for lg in leagues.values():
        if lg.get("focus_team") in teams:
            lg["next_cup"] = cup.next_cup_match(lg["focus_team"], fixtures, leagues, rows, now)


def _trim(obj: object, places: int = 4) -> object:
    """The same data with every float rounded: the page shows at most 4 decimals, and the
    full-precision floats were a sixth of a page that sits at the artifact size limit.
    Four places, not five, since D-090: the page had reached the limit again (~260 KB)."""
    if isinstance(obj, float):
        return round(obj, places)
    if isinstance(obj, dict):
        return {k: _trim(v, places) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_trim(v, places) for v in obj]
    return obj


def embed(obj: object) -> str:
    """The data as gzip-compressed JSON in base64 (D-091): about a fifth of the plain JSON,
    which had outgrown the artifact size limit. The page unpacks it with
    DecompressionStream. Base64 has no "<", so it is safe inside a <script> element;
    mtime=0 keeps the output identical for identical data."""
    raw = json.dumps(_trim(obj), separators=(",", ":"), ensure_ascii=False).encode()
    return base64.b64encode(gzip.compress(raw, compresslevel=9, mtime=0)).decode("ascii")


def _drop_picks_inputs(leagues: dict) -> None:
    """What only Picks reads (D-090): the goal chances frozen in each record entry and the
    per-market goals backtest. Picks has summarised them; the page sits at the artifact
    size limit, so they are not embedded a second time."""
    for lg in leagues.values():
        P = lg.get("predictions") or {}
        (P.get("backtest_goals") or {}).pop("markets", None)
        for e in (P.get("record") or {}).get("matches") or []:
            for k in GOAL_LOG_KEYS:
                e.pop(k, None)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--season", type=int, default=2026)
    args = ap.parse_args()
    out = DATA_DIR / "site" / str(args.season)
    leagues = {}
    for key, lg in LEAGUES.items():
        d = site_dir(args.season, lg)
        if not (d / "league.json").exists():
            continue  # league not built yet
        league = json.loads((d / "league.json").read_text())
        for name in ("predictions", "previews"):
            if (d / f"{name}.json").exists():
                league[name] = json.loads((d / f"{name}.json").read_text())
        leagues[key] = league
    now = datetime.now(UTC)
    add_next_cup(leagues, args.season, now.isoformat())
    site = {"generated_at": now.isoformat(), "leagues": leagues, "picks": picks.build(leagues)}
    _drop_picks_inputs(leagues)
    analysis_path = out / "analysis.json"
    analysis = json.loads(analysis_path.read_text()) if analysis_path.exists() else None

    html = (
        TEMPLATE.read_text()
        .replace("/*__PROFILE__*/null", embed(site))
        .replace("/*__ANALYSIS__*/null", embed(analysis))
        .replace("/*__ASK__*/", ASK.read_text())
    )
    (out / "index.html").write_text(html)
    print(f"wrote {out / 'index.html'} ({len(html) // 1024} KB; leagues: {', '.join(leagues)})")
    if len(html.encode()) > PAGE_LIMIT:
        raise SystemExit(f"page is {len(html.encode())} bytes, over the {PAGE_LIMIT} limit")


if __name__ == "__main__":
    main()
