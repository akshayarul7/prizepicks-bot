"""
Automated PrizePicks +EV Paper Trading Bot
------------------------------------------
Scans live PrizePicks and FanDuel lines, identifies strictly bet-able, full-game,
standard 1.0x line discrepancies, applies OddsJam de-vigging, and automatically places
optimal 6-Pick Flex paper slips when win rates exceed the target threshold.
"""

import datetime
import json
import logging
import math
import os
import sys
import time
from typing import Any, Dict, List, Optional, Tuple
import requests

# Add local lib
current_dir = os.path.dirname(os.path.abspath(__file__))
lib_path = os.path.join(current_dir, "lib")
if os.path.exists(lib_path) and lib_path not in sys.path:
    sys.path.insert(0, lib_path)

from thefuzz import fuzz
import paper_tracker
import discord_notifier

_last_cf_alert_ts = 0.0

def alert_cf_rate_limit(platform: str, status_code: int, snippet: str = ""):
    global _last_cf_alert_ts
    now = time.time() if "time" in globals() else datetime.datetime.now().timestamp()
    # Throttle alert to at most once per 20 minutes to avoid Discord spam
    if now - _last_cf_alert_ts > 1200:
        _last_cf_alert_ts = now
        logger.warning(f"🚨 TRIGGERING DISCORD ALERT FOR {platform} {status_code} WAF / RATE LIMIT!")
        discord_notifier.notify_cloudflare_blocked(platform, status_code, snippet)


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("AutoBot")

PRIZEPICKS_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://app.prizepicks.com/",
    "Origin": "https://app.prizepicks.com",
    "sec-ch-ua": '"Chromium";v="128", "Not;A=Brand";v="24", "Google Chrome";v="128"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"macOS"',
    "sec-fetch-dest": "empty",
    "sec-fetch-mode": "cors",
    "sec-fetch-site": "same-site",
}

FANDUEL_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://sportsbook.fanduel.com/",
    "Origin": "https://sportsbook.fanduel.com",
}

DEFAULT_HEADERS = PRIZEPICKS_HEADERS
FANDUEL_API_KEY = "FhMFpcPWXMeyZxOx"

# In-memory board cache & backoff timers
_pp_cache_data: Optional[Dict[str, Any]] = None
_pp_cache_ts: float = 0.0
_pp_cooldown_until: float = 0.0
PP_CACHE_TTL = 300.0  # 5 minutes TTL cache

_fd_cache_data: Optional[List[Dict[str, Any]]] = None
_fd_cache_ts: float = 0.0
_fd_cooldown_until: float = 0.0
FD_CACHE_TTL = 300.0  # 5 minutes TTL cache


def american_to_implied(odds: float) -> float:
    if odds > 0:
        return 100.0 / (odds + 100.0)
    elif odds < 0:
        return abs(odds) / (abs(odds) + 100.0)
    return 0.5


def oddsjam_devig(over_odds: float, under_odds: float) -> Tuple[float, float]:
    io = american_to_implied(over_odds)
    iu = american_to_implied(under_odds)
    tot = io + iu
    return round((io / tot) * 100.0, 2), round((iu / tot) * 100.0, 2)


def norm_cdf(x: float, mu: float, sigma: float) -> float:
    return 0.5 * (1.0 + math.erf((x - mu) / (sigma * math.sqrt(2.0))))


def solve_mu(line: float, p_under: float, sigma: float) -> float:
    low = line - 3.0 * sigma
    high = line + 3.0 * sigma
    for _ in range(50):
        mid = (low + high) / 2.0
        val = norm_cdf(line, mid, sigma)
        if val > p_under:
            low = mid
        else:
            high = mid
    return mid


def get_sigma(stat_type: str, line: float) -> float:
    if "Points" == stat_type:
        return max(3.5, line * 0.28)
    elif stat_type in ["Rebounds", "Assists"]:
        return max(1.8, line * 0.35)
    elif "3-PT" in stat_type or "Shots" in stat_type:
        return max(1.1, line * 0.40)
    else:
        return max(4.0, line * 0.25)


def fetch_live_prizepicks() -> Optional[Dict[str, Any]]:
    """
    Fetches live PrizePicks projections filtered strictly by league (NBA league_id=7).
    Includes in-memory TTL caching (5m) and automatic 15-minute backoff on 429/403.
    """
    global _pp_cache_data, _pp_cache_ts, _pp_cooldown_until
    now = time.time()

    # 1. Active Rate Limit Cooldown (Backoff)
    if now < _pp_cooldown_until:
        rem = int(_pp_cooldown_until - now)
        logger.info(f"PrizePicks in rate-limit cooldown ({rem}s remaining). Using local cache.")
        if _pp_cache_data:
            return _pp_cache_data
        if os.path.exists("prizepicks_fresh.json"):
            with open("prizepicks_fresh.json") as f:
                return json.load(f)
        return None

    # 2. In-Memory TTL Cache (prevents duplicate calls within 5 mins)
    if _pp_cache_data and (now - _pp_cache_ts) < PP_CACHE_TTL:
        logger.info(f"Reusing PrizePicks board from in-memory cache ({int(now - _pp_cache_ts)}s old).")
        return _pp_cache_data

    # 3. Live API Fetch
    logger.info("Fetching live PrizePicks NBA projections (league_id=7)...")
    url = "https://partner-api.prizepicks.com/projections?league_id=7"
    try:
        r = requests.get(url, headers=PRIZEPICKS_HEADERS, timeout=15)
        if r.status_code == 200:
            content_type = r.headers.get("Content-Type", "")
            if "application/json" not in content_type and "cf-mitigated" in r.text.lower():
                _pp_cooldown_until = now + 900  # 15 min cooldown
                alert_cf_rate_limit("PrizePicks", 403, "Cloudflare Turnstile/Challenge intercepted HTML")
            else:
                data = r.json()
                _pp_cache_data = data
                _pp_cache_ts = now
                with open("prizepicks_fresh.json", "w") as f:
                    json.dump(data, f)
                try:
                    import player_image_registry
                    player_image_registry.harvest_images_from_data(data)
                except Exception:
                    pass
                logger.info(f"PrizePicks: Ingested {len(data.get('data', []))} live NBA lines.")
                return data
        elif r.status_code in [403, 429]:
            _pp_cooldown_until = now + 900  # 15 min cooldown to clear Cloudflare 1015
            alert_cf_rate_limit("PrizePicks", r.status_code, r.text[:300])
    except Exception as e:
        logger.warning(f"Live PrizePicks fetch error: {e}")

    if _pp_cache_data:
        return _pp_cache_data
    if os.path.exists("prizepicks_fresh.json"):
        logger.info("Loading PrizePicks from fresh local cache.")
        with open("prizepicks_fresh.json") as f:
            return json.load(f)
    return None


def fetch_live_fanduel() -> List[Dict[str, Any]]:
    """
    Fetches live FanDuel NBA odds with in-memory TTL caching (5m) and rate-limit backoff.
    """
    global _fd_cache_data, _fd_cache_ts, _fd_cooldown_until
    now = time.time()

    # 1. Active Rate Limit Cooldown (Backoff)
    if now < _fd_cooldown_until:
        rem = int(_fd_cooldown_until - now)
        logger.info(f"FanDuel in rate-limit cooldown ({rem}s remaining). Using local cache.")
        if _fd_cache_data:
            return _fd_cache_data
        if os.path.exists("fanduel_fresh.json"):
            with open("fanduel_fresh.json") as f:
                return json.load(f)
        return []

    # 2. In-Memory TTL Cache (prevents duplicate calls within 5 mins)
    if _fd_cache_data and (now - _fd_cache_ts) < FD_CACHE_TTL:
        logger.info(f"Reusing FanDuel board from in-memory cache ({int(now - _fd_cache_ts)}s old).")
        return _fd_cache_data

    logger.info("Fetching live FanDuel NBA odds...")
    nba_url = f"https://sbapi.nj.sportsbook.fanduel.com/api/content-managed-page?page=CUSTOM&customPageId=nba&_ak={FANDUEL_API_KEY}"
    live_fd_props = []
    target_suffixes = [
        " - Points", " - Rebounds", " - Assists", " - Made Threes",
        " - Reb + Ast", " - Pts + Ast", " - Pts + Reb", " - Pts + Reb + Ast"
    ]
    tabs = ["player-points", "player-rebounds", "player-assists", "player-threes", "player-combos"]

    try:
        r = requests.get(nba_url, headers=FANDUEL_HEADERS, timeout=15)
        if r.status_code == 200:
            events = r.json().get("attachments", {}).get("events", {})
            for eid, ev in events.items():
                ename = ev.get("name", "")
                if "@" in ename and "(" not in ename:
                    for tab in tabs:
                        try:
                            url = f"https://sbapi.nj.sportsbook.fanduel.com/api/event-page?eventId={eid}&tab={tab}&_ak={FANDUEL_API_KEY}"
                            tr = requests.get(url, headers=FANDUEL_HEADERS, timeout=6)
                            if tr.status_code == 200:
                                markets = tr.json().get("attachments", {}).get("markets", {})
                                for mid, m in markets.items():
                                    mname = m.get("marketName", "")
                                    runners = m.get("runners", [])
                                    if len(runners) == 2 and any(mname.endswith(s) for s in target_suffixes):
                                        parts = mname.split(" - ")
                                        player = parts[0].strip()
                                        stat = parts[1].strip()
                                        r1, r2 = runners[0], runners[1]
                                        h = r1.get("handicap")
                                        o = r1.get("winRunnerOdds", {}).get("americanDisplayOdds", {}).get("americanOdds")
                                        u = r2.get("winRunnerOdds", {}).get("americanDisplayOdds", {}).get("americanOdds")
                                        if h is not None and o is not None and u is not None:
                                            live_fd_props.append({
                                                "Player": player,
                                                "Game": ename,
                                                "Stat": stat,
                                                "Line": float(h),
                                                "Over Odds": int(o),
                                                "Under Odds": int(u),
                                            })
                            elif tr.status_code in [403, 429]:
                                alert_cf_rate_limit("FanDuel Market API", tr.status_code, tr.text[:300])
                        except Exception:
                            pass
            if live_fd_props:
                _fd_cache_data = live_fd_props
                _fd_cache_ts = now
                with open("fanduel_fresh.json", "w") as f:
                    json.dump(live_fd_props, f, indent=2)
                logger.info(f"FanDuel: Scraped {len(live_fd_props)} live props.")
                return live_fd_props
        elif r.status_code in [403, 429]:
            _fd_cooldown_until = now + 900
            alert_cf_rate_limit("FanDuel Root API", r.status_code, r.text[:300])
    except Exception as e:
        logger.warning(f"Live FanDuel fetch error: {e}")

    if _fd_cache_data:
        return _fd_cache_data
    if os.path.exists("fanduel_fresh.json"):
        logger.info("Loading FanDuel from fresh local cache.")
        with open("fanduel_fresh.json") as f:
            return json.load(f)
    return []


def scan_and_evaluate_props(
    pp_raw: Dict[str, Any],
    fd_props: List[Dict[str, Any]],
    min_win_pct: float = 55.5,
) -> List[Dict[str, Any]]:
    included = {
        x["id"]: (x["attributes"].get("name") or x["attributes"].get("display_name"))
        for x in pp_raw.get("included", []) if x["type"] == "new_player"
    }
    leagues = {
        x["id"]: x["attributes"].get("name")
        for x in pp_raw.get("included", []) if x["type"] == "league"
    }

    pp_rows = []
    for p in pp_raw.get("data", []):
        attrs = p["attributes"]
        rels = p["relationships"]
        did = str(rels.get("duration", {}).get("data", {}).get("id", ""))
        # Strictly Full Game (duration 11)
        if did != "11":
            continue

        lid = str(rels.get("league", {}).get("data", {}).get("id", ""))
        league_name = leagues.get(lid, "")
        if league_name != "NBA":
            continue

        # Strictly Standard 1.0x lines (Filter out Goblins, Demons, and altered multiplier props)
        if attrs.get("adjusted_odds") is True:
            continue
        if attrs.get("odds_type") not in [None, "standard"]:
            continue

        pid = str(rels.get("new_player", {}).get("data", {}).get("id", ""))
        if pid in included:
            w_val = attrs.get("allowed_wager_types")
            pp_rows.append({
                "Player": included[pid],
                "Stat": attrs.get("stat_type", ""),
                "PP Line": float(attrs.get("line_score", 0)),
                "Tier": attrs.get("odds_type", "standard"),
                "Wagers": str(w_val).lower() if w_val else "under_or_over",
            })

    stat_map = {
        "Points": "Points",
        "Rebounds": "Rebounds",
        "Assists": "Assists",
        "Made Threes": "3-PT Made",
        "Pts + Reb": "Pts+Rebs",
        "Pts + Ast": "Pts+Asts",
        "Reb + Ast": "Rebs+Asts",
        "Pts + Reb + Ast": "Pts+Rebs+Asts",
    }

    valid_plays = []

    for fd in fd_props:
        pp_stat = stat_map.get(fd["Stat"])
        if not pp_stat:
            continue

        # Standard tier only
        candidates = [
            p for p in pp_rows
            if p["Stat"] == pp_stat and p["Tier"] == "standard"
        ]

        for pp in candidates:
            if fuzz.token_sort_ratio(fd["Player"], pp["Player"]) < 90:
                continue

            to, tu = oddsjam_devig(fd["Over Odds"], fd["Under Odds"])
            pp_line = pp["PP Line"]
            fd_line = fd["Line"]
            wagers = pp["Wagers"]

            can_bet_over = "over" in wagers or "under_or_over" in wagers
            can_bet_under = "under" in wagers or "under_or_over" in wagers

            # 1. Exact Line Match
            if pp_line == fd_line:
                best_side = "OVER" if to > tu else "UNDER"
                win_pct = max(to, tu)
                if (best_side == "UNDER" and can_bet_under) or (best_side == "OVER" and can_bet_over):
                    if win_pct >= min_win_pct:
                        valid_plays.append({
                            "player_name": pp["Player"],
                            "game": fd["Game"],
                            "stat_type": pp["Stat"],
                            "line": pp_line,
                            "choice": best_side,
                            "win_pct": win_pct,
                            "outright_pct": win_pct,
                            "push_pct": 0.0,
                            "fd_line": fd_line,
                            "fd_odds": f"O {fd['Over Odds']} / U {fd['Under Odds']}",
                            "edge_type": "Exact Line Market Juice",
                        })
            # 2. Line Discrepancy
            else:
                sigma = get_sigma(pp_stat, fd_line)
                mu = solve_mu(fd_line, tu / 100.0, sigma)

                if pp_line.is_integer():
                    p_win_under = norm_cdf(pp_line - 0.5, mu, sigma)
                    p_push = norm_cdf(pp_line + 0.5, mu, sigma) - p_win_under
                    p_loss_under = 1.0 - norm_cdf(pp_line + 0.5, mu, sigma)

                    dec_under = p_win_under / (p_win_under + p_loss_under) if (p_win_under + p_loss_under) > 0 else 0
                    dec_over = p_loss_under / (p_win_under + p_loss_under) if (p_win_under + p_loss_under) > 0 else 0

                    if dec_under * 100.0 >= min_win_pct and p_win_under >= 0.40 and can_bet_under:
                        valid_plays.append({
                            "player_name": pp["Player"],
                            "game": fd["Game"],
                            "stat_type": pp["Stat"],
                            "line": pp_line,
                            "choice": "UNDER",
                            "win_pct": round(dec_under * 100.0, 2),
                            "outright_pct": round(p_win_under * 100.0, 2),
                            "push_pct": round(p_push * 100.0, 2),
                            "fd_line": fd_line,
                            "fd_odds": f"O {fd['Over Odds']} / U {fd['Under Odds']}",
                            "edge_type": "Line Discrepancy (Integer Push)",
                        })
                    elif dec_over * 100.0 >= min_win_pct and p_loss_under >= 0.40 and can_bet_over:
                        valid_plays.append({
                            "player_name": pp["Player"],
                            "game": fd["Game"],
                            "stat_type": pp["Stat"],
                            "line": pp_line,
                            "choice": "OVER",
                            "win_pct": round(dec_over * 100.0, 2),
                            "outright_pct": round(p_loss_under * 100.0, 2),
                            "push_pct": round(p_push * 100.0, 2),
                            "fd_line": fd_line,
                            "fd_odds": f"O {fd['Over Odds']} / U {fd['Under Odds']}",
                            "edge_type": "Line Discrepancy (Integer Push)",
                        })
                else:
                    p_pp_under = norm_cdf(pp_line, mu, sigma)
                    p_pp_over = 1.0 - p_pp_under
                    if p_pp_under * 100.0 >= min_win_pct and can_bet_under:
                        valid_plays.append({
                            "player_name": pp["Player"],
                            "game": fd["Game"],
                            "stat_type": pp["Stat"],
                            "line": pp_line,
                            "choice": "UNDER",
                            "win_pct": round(p_pp_under * 100.0, 2),
                            "outright_pct": round(p_pp_under * 100.0, 2),
                            "push_pct": 0.0,
                            "fd_line": fd_line,
                            "fd_odds": f"O {fd['Over Odds']} / U {fd['Under Odds']}",
                            "edge_type": "Line Discrepancy (Half-Point)",
                        })
                    elif p_pp_over * 100.0 >= min_win_pct and can_bet_over:
                        valid_plays.append({
                            "player_name": pp["Player"],
                            "game": fd["Game"],
                            "stat_type": pp["Stat"],
                            "line": pp_line,
                            "choice": "OVER",
                            "win_pct": round(p_pp_over * 100.0, 2),
                            "outright_pct": round(p_pp_over * 100.0, 2),
                            "push_pct": 0.0,
                            "fd_line": fd_line,
                            "fd_odds": f"O {fd['Over Odds']} / U {fd['Under Odds']}",
                            "edge_type": "Line Discrepancy (Half-Point)",
                        })

    # Deduplicate
    unique = {}
    for v in valid_plays:
        k = (v["player_name"], v["stat_type"], v["line"], v["choice"])
        if k not in unique or v["win_pct"] > unique[k]["win_pct"]:
            unique[k] = v

    sorted_plays = sorted(unique.values(), key=lambda x: x["win_pct"], reverse=True)
    return sorted_plays


def select_best_lineup(
    plays: List[Dict[str, Any]],
    target_size: int = 6,
    min_games: int = 2,
) -> Optional[List[Dict[str, Any]]]:
    """
    Selects top unique player picks adhering to PrizePicks multi-game rules.
    Prioritizes highest win % while ensuring at least min_games are represented.
    """
    sorted_plays = sorted(plays, key=lambda x: x.get("win_pct", 0.0), reverse=True)

    unique_player_plays = []
    seen_players = set()
    for p in sorted_plays:
        pname = p["player_name"]
        if pname not in seen_players:
            seen_players.add(pname)
            unique_player_plays.append(p)

    if len(unique_player_plays) < target_size:
        return None

    all_games = set(p.get("game", "") for p in unique_player_plays)
    if len(all_games) < min_games:
        return None

    selected = unique_player_plays[:target_size]
    distinct_games = set(p.get("game", "") for p in selected)

    if len(distinct_games) >= min_games:
        return selected

    for candidate in unique_player_plays[target_size:]:
        if candidate.get("game", "") not in distinct_games:
            selected.pop()
            selected.append(candidate)
            return selected

    return None


def run_pipeline(
    min_threshold: float = 57.0,
    slip_type: str = "flex_6",
    stake: float = 10.0,
    force: bool = False,
) -> Dict[str, Any]:
    """
    Main automated execution cycle.
    1. Checks if a slip was already placed today (unless force=True).
    2. Ingests fresh live boards.
    3. Evaluates all valid +EV candidates.
    4. Automatically places a paper trading slip if quality clears threshold.
    """
    now = datetime.datetime.now()
    today_str = now.strftime("%Y-%m-%d")
    logger.info(f"=== STARTING AUTOMATED +EV CYCLE [{now.strftime('%Y-%m-%d %H:%M:%S')}] ===")

    # 1. Check existing slips in paper database
    db = paper_tracker.load_database()
    slips = db.get("slips", [])

    if not force:
        has_pending = any(s.get("status") == "PENDING" for s in slips)
        has_today_slip = any(s.get("date_placed", "").startswith(today_str) for s in slips)
        if has_pending:
            logger.info("A pending slip is already active. Awaiting settlement before placing new slips.")
            return {"status": "SKIPPED", "reason": "PENDING_SLIP_ACTIVE"}
        if has_today_slip:
            logger.info(f"A slip was already placed today ({today_str}). Use force=True to place multiple.")
            return {"status": "SKIPPED", "reason": "ALREADY_PLACED_TODAY"}

    # 2. Ingest fresh boards
    pp_raw = fetch_live_prizepicks()
    if not pp_raw:
        logger.error("Failed to load PrizePicks board.")
        return {"status": "ERROR", "reason": "NO_PRIZEPICKS_DATA"}

    fd_props = fetch_live_fanduel()
    if not fd_props:
        logger.error("Failed to load FanDuel props.")
        return {"status": "ERROR", "reason": "NO_FANDUEL_DATA"}

    # 3. Evaluate props
    candidates = scan_and_evaluate_props(pp_raw, fd_props, min_win_pct=55.5)
    logger.info(f"Discovered {len(candidates)} bet-able standard +EV candidates.")

    if len(candidates) < 6:
        logger.warning("Fewer than 6 candidates found. Waiting for more market liquidity.")
        return {"status": "WAITING", "reason": "INSUFFICIENT_PROPS", "count": len(candidates)}

    # 4. Form optimal 6-man lineup
    lineup = select_best_lineup(candidates, target_size=6, min_games=2)
    if not lineup:
        logger.warning("Could not assemble a compliant 6-man multi-game slip.")
        return {"status": "WAITING", "reason": "LINEUP_CONSTRAINTS_NOT_MET"}

    avg_win_pct = sum(p["win_pct"] for p in lineup) / 6.0
    logger.info(f"Best Candidate Lineup Average Win Rate: {avg_win_pct:.2f}% (Threshold: {min_threshold}%)")

    if avg_win_pct < min_threshold:
        logger.warning(f"Average win rate {avg_win_pct:.2f}% is below target threshold {min_threshold}%. Holding off.")
        return {
            "status": "THRESHOLD_NOT_MET",
            "avg_win_pct": round(avg_win_pct, 2),
            "threshold": min_threshold,
        }

    # 5. Automatically place slip into paper trading tracker
    clean_legs = []
    for p in lineup:
        clean_legs.append({
            "player_name": p["player_name"],
            "sport": "NBA",
            "game": p["game"],
            "stat_type": p["stat_type"],
            "line": p["line"],
            "choice": p["choice"],
            "edge_percent": p["win_pct"],
        })

    slip = paper_tracker.create_slip(
        legs=clean_legs,
        slip_type=slip_type,
        stake=stake,
        strategy="automated_ev_bot",
        notes=f"Auto-placed at {now.strftime('%H:%M:%S')}. Avg win rate: {avg_win_pct:.2f}%. Threshold: {min_threshold}%.",
    )

    slip["slip_number"] = len(db["slips"]) + 1
    db["slips"].append(slip)
    paper_tracker.save_database(db)

    logger.info(f" AUTO-PLACED PAPER SLIP #{slip['id']} ({slip_type}) with {len(clean_legs)} legs!")
    logger.info(f"Average Win Rate: {avg_win_pct:.2f}% | Expected ROI: ~+30.0%")

    try:
        import discord_notifier
        discord_notifier.notify_new_slip_placed(slip, avg_win_pct)
        logger.info("Sent new slip notification to Discord webhook.")
    except Exception as e:
        logger.warning(f"Discord notification failed: {e}")

    return {
        "status": "PLACED",
        "slip_id": slip["id"],
        "avg_win_pct": round(avg_win_pct, 2),
        "legs": clean_legs,
    }


def run_volume_pipeline(
    min_threshold: float = 56.5,
    target_slips: int = 3,
    slip_type: str = "flex_6",
    stake: float = 10.0,
    db_file: str = "paper_bets_volume.json",
    baseline_db_file: str = "paper_bets.json",
    webhook_url: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Runs the Accelerated High-Volume +EV Cycle (up to 3 non-overlapping slips/day).
    1. Loads paper_bets_volume.json.
    2. Checks how many slips were already placed today.
    3. Strictly excludes ALL players already used in today's Baseline slip AND existing Volume slips
       to ensure 100% unique data collection across both tracks!
    4. Automatically places new non-overlapping slips into paper_bets_volume.json and pushes to Discord.
    """
    target_wh = webhook_url or discord_notifier.DISCORD_VOLUME_WEBHOOK_URL
    from zoneinfo import ZoneInfo
    now = datetime.datetime.now(ZoneInfo("America/Los_Angeles"))
    today_str = now.strftime("%Y-%m-%d")
    logger.info(f"=== STARTING ACCELERATED 3-SLIP +EV CYCLE [{now.strftime('%Y-%m-%d %H:%M:%S')}] ===")

    db = paper_tracker.load_database(db_file)
    existing_slips = db.get("slips", [])
    today_slips = [s for s in existing_slips if s.get("date_placed", "").startswith(today_str)]

    needed_slips = target_slips - len(today_slips)
    if needed_slips <= 0:
        logger.info(f"Target volume reached: {len(today_slips)}/{target_slips} slips already placed today.")
        return {"status": "VOLUME_TARGET_MET", "slips_today": len(today_slips)}

    # Collect already used players from today's volume slips AND today's baseline slips
    used_today_players = set()

    # 1. Strictly exclude all players already selected in today's baseline track
    # This guarantees that the volume track gathers 100% unique, non-redundant legs to test the strategy faster!
    if os.path.exists(baseline_db_file):
        base_db = paper_tracker.load_database(baseline_db_file)
        for s in base_db.get("slips", []):
            if s.get("date_placed", "").startswith(today_str) or s.get("status") == "PENDING":
                for l in s.get("legs", []):
                    pname = l.get("player_name")
                    if pname:
                        used_today_players.add(pname)

    # 2. Exclude all players already selected in today's volume slips
    for s in today_slips:
        for l in s.get("legs", []):
            pname = l.get("player_name")
            if pname:
                used_today_players.add(pname)

    logger.info(f"[Volume Pipeline] Enforcing strict cross-track uniqueness. Excluded {len(used_today_players)} players already active today.")

    pp_raw = fetch_live_prizepicks()
    if not pp_raw:
        return {"status": "ERROR", "reason": "NO_PRIZEPICKS_DATA"}

    fd_props = fetch_live_fanduel()
    if not fd_props:
        return {"status": "ERROR", "reason": "NO_FANDUEL_DATA"}

    candidates = scan_and_evaluate_props(pp_raw, fd_props, min_win_pct=55.0)
    logger.info(f"[Volume Pipeline] Discovered {len(candidates)} total candidates. Filtering out {len(used_today_players)} already used today...")

    available_candidates = [c for c in candidates if c["player_name"] not in used_today_players]

    placed_slips = []
    for slip_idx in range(needed_slips):
        if len(available_candidates) < 6:
            logger.warning(f"Insufficient remaining candidates ({len(available_candidates)}) for next slip.")
            break

        lineup = select_best_lineup(available_candidates, target_size=6, min_games=2)
        if not lineup:
            logger.warning("Could not assemble a compliant 6-man multi-game slip from remaining candidates.")
            break

        avg_win = sum(p["win_pct"] for p in lineup) / 6.0
        if avg_win < min_threshold:
            logger.info(f"Remaining lineup average win rate ({avg_win:.2f}%) below hurdle ({min_threshold}%). Holding off on slip #{len(today_slips) + len(placed_slips) + 1}.")
            break

        clean_legs = []
        for p in lineup:
            clean_legs.append({
                "player_name": p["player_name"],
                "sport": "NBA",
                "game": p["game"],
                "stat_type": p["stat_type"],
                "line": p["line"],
                "choice": p["choice"],
                "edge_percent": p["win_pct"],
            })

        slip = paper_tracker.create_slip(
            legs=clean_legs,
            slip_type=slip_type,
            stake=stake,
            strategy="accelerated_volume_3",
            notes=f"Accelerated Slip #{len(today_slips) + len(placed_slips) + 1} for {today_str}. Avg win rate: {avg_win:.2f}%.",
        )
        slip["slip_number"] = len(db["slips"]) + 1
        db["slips"].append(slip)
        paper_tracker.save_database(db, filepath=db_file)

        logger.info(f"🎯 Placed Accelerated Slip #{slip['id']} ({len(clean_legs)} legs, avg {avg_win:.2f}%) into {db_file}")

        try:
            discord_notifier.notify_new_slip_placed(slip, avg_win, webhook_url=target_wh, db_file=db_file)
        except Exception as e:
            logger.warning(f"Discord notification error: {e}")

        placed_slips.append(slip["id"])

        # Exclude these 6 players from next slip
        chosen_names = set(p["player_name"] for p in lineup)
        available_candidates = [c for c in available_candidates if c["player_name"] not in chosen_names]

    return {
        "status": "SUCCESS" if placed_slips else "NO_NEW_SLIPS",
        "placed_count": len(placed_slips),
        "total_today": len(today_slips) + len(placed_slips),
        "slip_ids": placed_slips,
    }


DYNAMIC_SIZE_TO_TYPE = {
    6: "flex_6",
    5: "flex_5",
    4: "flex_4",
    3: "power_3",
}


def record_daily_board_stats(
    candidates: List[Dict[str, Any]],
    today_str: str,
    scan_time_pt: str,
    stats_file: str = "daily_board_stats.json",
) -> None:
    """Tracks daily unique and peak 57.5%+ / 55.0%+ candidate counts plus scan cadence."""
    try:
        data = {}
        if os.path.exists(stats_file):
            with open(stats_file, "r", encoding="utf-8") as f:
                data = json.load(f) or {}

        day = data.get(today_str, {
            "scans_today": 0,
            "last_scan_time_pt": "",
            "peak_575_count": 0,
            "unique_575_keys": [],
            "peak_550_count": 0,
            "unique_550_keys": [],
        })

        legs_575 = [c for c in candidates if c.get("win_pct", 0.0) >= 57.5]
        legs_550 = [c for c in candidates if c.get("win_pct", 0.0) >= 55.0]

        keys_575 = set(day.get("unique_575_keys", []))
        for c in legs_575:
            keys_575.add(f"{c['player_name']}|{c['stat_type']}|{c['line']}|{c['choice']}")

        keys_550 = set(day.get("unique_550_keys", []))
        for c in legs_550:
            keys_550.add(f"{c['player_name']}|{c['stat_type']}|{c['line']}|{c['choice']}")

        day["scans_today"] = int(day.get("scans_today", 0)) + 1
        day["last_scan_time_pt"] = scan_time_pt
        day["peak_575_count"] = max(int(day.get("peak_575_count", 0)), len(legs_575))
        day["unique_575_keys"] = sorted(keys_575)
        day["unique_575_count"] = len(keys_575)
        day["peak_550_count"] = max(int(day.get("peak_550_count", 0)), len(legs_550))
        day["unique_550_keys"] = sorted(keys_550)
        day["unique_550_count"] = len(keys_550)

        data[today_str] = day
        with open(stats_file, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except Exception as e:
        logger.warning(f"Failed to record daily board stats: {e}")


def select_dynamic_lineup(
    candidates: List[Dict[str, Any]],
    min_games: int = 2,
    allowed_sizes: tuple = (6, 5, 4, 3),
) -> tuple:
    """
    Tries to assemble the largest valid multi-game lineup from the candidate pool
    using allowed_sizes in descending order (6->flex_6, 5->flex_5, 4->flex_4, 3->power_3).
    Returns (lineup, slip_type) or (None, None).
    """
    for size in sorted(allowed_sizes, reverse=True):
        if size not in DYNAMIC_SIZE_TO_TYPE or len(candidates) < size:
            continue
        lineup = select_best_lineup(candidates, target_size=size, min_games=min_games)
        if lineup and len(lineup) == size:
            return lineup, DYNAMIC_SIZE_TO_TYPE[size]
    return None, None


def run_dynamic_pipeline(
    min_leg_win_pct: float = 57.5,
    allowed_sizes: tuple = (6, 5, 4, 3),
    stake: float = 10.0,
    db_file: str = "paper_bets_dynamic.json",
    webhook_url: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Step 1 Dynamic Slip Sizing Track (57.5%+ legs only):
    - Never pads slips with <57.5% filler legs.
    - Dynamically sizes to flex_6 -> flex_5 -> flex_4 -> power_3 based on available legs.
    - Runs independently from General (paper_bets.json) and Volume (paper_bets_volume.json).
    """
    from zoneinfo import ZoneInfo
    now = datetime.datetime.now(ZoneInfo("America/Los_Angeles"))
    today_str = now.strftime("%Y-%m-%d")
    target_wh = webhook_url if webhook_url is not None else discord_notifier.DISCORD_DYNAMIC_WEBHOOK_URL

    db = paper_tracker.load_database(db_file)
    slips = db.get("slips", [])
    if any(s.get("status") == "PENDING" for s in slips):
        return {"status": "SKIPPED", "reason": "PENDING_SLIP_ACTIVE"}
    if any(s.get("date_placed", "").startswith(today_str) for s in slips):
        return {"status": "SKIPPED", "reason": "ALREADY_PLACED_TODAY"}

    pp_raw = fetch_live_prizepicks()
    if not pp_raw:
        return {"status": "ERROR", "reason": "NO_PRIZEPICKS_DATA"}

    fd_props = fetch_live_fanduel()
    if not fd_props:
        return {"status": "ERROR", "reason": "NO_FANDUEL_DATA"}

    all_candidates = scan_and_evaluate_props(pp_raw, fd_props, min_win_pct=55.0)
    record_daily_board_stats(all_candidates, today_str, now.strftime("%I:%M %p PT"))

    elite_candidates = [c for c in all_candidates if c.get("win_pct", 0.0) >= min_leg_win_pct]
    logger.info(
        f"[Dynamic 57.5%+ Track] Found {len(elite_candidates)} legs >= {min_leg_win_pct}% "
        f"(out of {len(all_candidates)} >= 55%). Allowed sizes: {allowed_sizes}"
    )

    lineup, slip_type = select_dynamic_lineup(elite_candidates, min_games=2, allowed_sizes=allowed_sizes)
    if not lineup or not slip_type:
        return {
            "status": "WAITING",
            "reason": "INSUFFICIENT_ELITE_LEGS",
            "elite_count": len(elite_candidates),
        }

    avg_win_pct = sum(p["win_pct"] for p in lineup) / len(lineup)
    clean_legs = [
        {
            "player_name": p["player_name"],
            "sport": "NBA",
            "game": p["game"],
            "stat_type": p["stat_type"],
            "line": p["line"],
            "choice": p["choice"],
            "edge_percent": p["win_pct"],
        }
        for p in lineup
    ]

    slip = paper_tracker.create_slip(
        legs=clean_legs,
        slip_type=slip_type,
        stake=stake,
        strategy="dynamic_575_v1",
        notes=f"Dynamic 57.5%+ ({slip_type}, {len(clean_legs)} legs) placed at {now.strftime('%H:%M:%S')}. Avg win rate: {avg_win_pct:.2f}%.",
    )
    slip["slip_number"] = len(db["slips"]) + 1
    db["slips"].append(slip)
    paper_tracker.save_database(db, filepath=db_file)

    logger.info(f"🎯 [Dynamic 57.5%+] Placed Slip #{slip['id']} ({slip_type}, {len(clean_legs)} legs, avg {avg_win_pct:.2f}%) into {db_file}")

    if target_wh:
        try:
            discord_notifier.notify_new_slip_placed(slip, avg_win_pct, webhook_url=target_wh, db_file=db_file)
        except Exception as e:
            logger.warning(f"Dynamic Discord notification error: {e}")

    return {
        "status": "PLACED",
        "slip_id": slip["id"],
        "slip_type": slip_type,
        "leg_count": len(clean_legs),
        "avg_win_pct": round(avg_win_pct, 2),
    }


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Automated PrizePicks +EV Bot")
    parser.add_argument("--threshold", type=float, default=57.0, help="Minimum average win rate % required to place slip")
    parser.add_argument("--stake", type=float, default=10.0, help="Stake in dollars")
    parser.add_argument("--type", default="flex_6", help="Slip type")
    parser.add_argument("--force", action="store_true", help="Force placement even if slip already exists today")
    args = parser.parse_args()

    result = run_pipeline(
        min_threshold=args.threshold,
        slip_type=args.type,
        stake=args.stake,
        force=args.force,
    )
    print("\nResult:", json.dumps(result, indent=2))
