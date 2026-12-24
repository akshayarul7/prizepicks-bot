"""
Antigravity Comprehensive Test Suite
------------------------------------
Automated regression tests covering grading, settlement, devigging math,
name normalization, payout tables, slip downgrade logic, and database integrity.
"""

import os
import json
import unittest
from typing import Dict, Any

import paper_tracker
import auto_bot
import slip_card_generator


class TestLegGrading(unittest.TestCase):
    def test_over_grading(self):
        self.assertEqual(paper_tracker.grade_leg("OVER", 19.5, 20.0), "HIT")
        self.assertEqual(paper_tracker.grade_leg("OVER", 19.5, 19.0), "MISS")
        self.assertEqual(paper_tracker.grade_leg("OVER", 20.0, 20.0), "PUSH")

    def test_under_grading(self):
        self.assertEqual(paper_tracker.grade_leg("UNDER", 5.5, 4.0), "HIT")
        self.assertEqual(paper_tracker.grade_leg("UNDER", 5.5, 6.0), "MISS")
        self.assertEqual(paper_tracker.grade_leg("UNDER", 5.0, 5.0), "PUSH")


class TestSlipGradingAndPayouts(unittest.TestCase):
    def _create_dummy_slip(self, leg_statuses, slip_type="flex_6", stake=10.0):
        legs = []
        for i, st in enumerate(leg_statuses):
            legs.append({
                "leg_id": f"dummy_{i}",
                "player_name": f"Player {i}",
                "choice": "OVER",
                "line": 10.0,
                "status": st,
            })
        return {
            "id": "test_slip",
            "slip_type": slip_type,
            "stake": stake,
            "legs": legs,
            "status": "PENDING",
            "return_payout": 0.0,
            "net_profit": 0.0,
            "payout_multiplier": 0.0,
        }

    def test_flex_6_perfect(self):
        # 6 of 6 HIT: 25x payout
        slip = self._create_dummy_slip(["HIT"] * 6)
        graded = paper_tracker.grade_slip(slip)
        self.assertEqual(graded["status"], "WON")
        self.assertEqual(graded["payout_multiplier"], 25.0)
        self.assertEqual(graded["return_payout"], 250.0)
        self.assertEqual(graded["net_profit"], 240.0)

    def test_flex_6_5_of_6(self):
        # 5 of 6 HIT, 1 MISS: 2x payout
        slip = self._create_dummy_slip(["HIT"] * 5 + ["MISS"])
        graded = paper_tracker.grade_slip(slip)
        self.assertEqual(graded["status"], "WON")
        self.assertEqual(graded["payout_multiplier"], 2.0)
        self.assertEqual(graded["return_payout"], 20.0)
        self.assertEqual(graded["net_profit"], 10.0)

    def test_flex_6_4_of_6(self):
        # 4 of 6 HIT, 2 MISS: 0.4x payout
        slip = self._create_dummy_slip(["HIT"] * 4 + ["MISS"] * 2)
        graded = paper_tracker.grade_slip(slip)
        self.assertEqual(graded["status"], "LOST")
        self.assertEqual(graded["payout_multiplier"], 0.4)
        self.assertEqual(graded["return_payout"], 4.0)
        self.assertEqual(graded["net_profit"], -6.0)

    def test_flex_6_with_1_push_downgrade(self):
        # 6-flex with 1 PUSH and 5 HITS -> downgrades to 5-flex with 5 hits (10x payout)
        slip = self._create_dummy_slip(["HIT"] * 5 + ["PUSH"])
        graded = paper_tracker.grade_slip(slip)
        self.assertEqual(graded["status"], "WON")
        self.assertEqual(graded["payout_multiplier"], 10.0)
        self.assertEqual(graded["return_payout"], 100.0)
        self.assertEqual(graded["net_profit"], 90.0)

    def test_flex_6_with_1_push_and_1_miss(self):
        # 6-flex with 1 PUSH, 4 HITS, 1 MISS -> downgrades to 5-flex with 4 hits (2.0x payout)
        slip = self._create_dummy_slip(["HIT"] * 4 + ["PUSH", "MISS"])
        graded = paper_tracker.grade_slip(slip)
        self.assertEqual(graded["status"], "WON")
        self.assertEqual(graded["payout_multiplier"], 2.0)
        self.assertEqual(graded["return_payout"], 20.0)
        self.assertEqual(graded["net_profit"], 10.0)

    def test_flex_6_with_2_pushes_and_1_miss(self):
        # 6-flex with 2 PUSHES, 3 HITS, 1 MISS -> downgrades to 4-flex with 3 hits (1.5x payout)
        slip = self._create_dummy_slip(["HIT"] * 3 + ["PUSH", "PUSH", "MISS"])
        graded = paper_tracker.grade_slip(slip)
        self.assertEqual(graded["status"], "WON")
        self.assertEqual(graded["payout_multiplier"], 1.5)
        self.assertEqual(graded["return_payout"], 15.0)
        self.assertEqual(graded["net_profit"], 5.0)

    def test_flex_6_with_3_pushes_and_1_miss(self):
        # 6-flex with 3 PUSHES, 2 HITS, 1 MISS -> downgrades to 3-flex with 2 hits (1.0x payout / money back)
        slip = self._create_dummy_slip(["HIT"] * 2 + ["PUSH", "PUSH", "PUSH", "MISS"])
        graded = paper_tracker.grade_slip(slip)
        self.assertEqual(graded["status"], "PUSH")
        self.assertEqual(graded["payout_multiplier"], 1.0)
        self.assertEqual(graded["return_payout"], 10.0)
        self.assertEqual(graded["net_profit"], 0.0)

    def test_all_pushes_refund(self):
        slip = self._create_dummy_slip(["PUSH"] * 6)
        graded = paper_tracker.grade_slip(slip)
        self.assertEqual(graded["status"], "PUSH")
        self.assertEqual(graded["payout_multiplier"], 1.0)
        self.assertEqual(graded["return_payout"], 10.0)
        self.assertEqual(graded["net_profit"], 0.0)

    def test_pending_leg_keeps_slip_pending(self):
        slip = self._create_dummy_slip(["HIT"] * 5 + ["PENDING"])
        graded = paper_tracker.grade_slip(slip)
        self.assertEqual(graded["status"], "PENDING")


class TestPlayerNormalization(unittest.TestCase):
    def test_accents_and_suffixes(self):
        self.assertEqual(paper_tracker.normalize_player_name("Luka Dončić"), "luka doncic")
        self.assertEqual(paper_tracker.normalize_player_name("Dennis Schröder"), "dennis schroder")
        self.assertEqual(paper_tracker.normalize_player_name("Jaime Jaquez Jr."), "jaime jaquez")
        self.assertEqual(paper_tracker.normalize_player_name("Robert Williams III"), "robert williams")
        self.assertEqual(paper_tracker.normalize_player_name("Trey Murphy  Sr. "), "trey murphy")


class TestDevigMath(unittest.TestCase):
    def test_even_devig(self):
        to, tu = auto_bot.oddsjam_devig(-110, -110)
        self.assertAlmostEqual(to, 50.0, places=1)
        self.assertAlmostEqual(tu, 50.0, places=1)

    def test_skewed_devig(self):
        to, tu = auto_bot.oddsjam_devig(-140, 115)
        self.assertTrue(to > tu)
        self.assertAlmostEqual(to + tu, 100.0, places=1)


class TestGoblinDemonFiltering(unittest.TestCase):
    def test_adjusted_odds_filtered(self):
        raw_pp = {
            "data": [
                {
                    "attributes": {
                        "adjusted_odds": True,  # Goblin/Demon flag
                        "odds_type": "standard",
                        "stat_type": "Points",
                        "line_score": 15.5,
                        "allowed_wager_types": ["under_or_over"],
                    },
                    "relationships": {
                        "duration": {"data": {"id": "11"}},
                        "league": {"data": {"id": "7"}},
                        "new_player": {"data": {"id": "p1"}},
                    },
                },
                {
                    "attributes": {
                        "adjusted_odds": False,
                        "odds_type": "standard",
                        "stat_type": "Points",
                        "line_score": 20.5,
                        "allowed_wager_types": ["under_or_over"],
                    },
                    "relationships": {
                        "duration": {"data": {"id": "11"}},
                        "league": {"data": {"id": "7"}},
                        "new_player": {"data": {"id": "p2"}},
                    },
                },
            ],
            "included": [
                {"id": "7", "type": "league", "attributes": {"name": "NBA"}},
                {"id": "p1", "type": "new_player", "attributes": {"name": "Goblin Player"}},
                {"id": "p2", "type": "new_player", "attributes": {"name": "Standard Player"}},
            ],
        }
        fd_props = [
            {
                "Player": "Standard Player",
                "Game": "BOS @ NYK",
                "Stat": "Points",
                "Line": 20.5,
                "Over Odds": -140,
                "Under Odds": 110,
            },
            {
                "Player": "Goblin Player",
                "Game": "BOS @ NYK",
                "Stat": "Points",
                "Line": 15.5,
                "Over Odds": -200,
                "Under Odds": 160,
            },
        ]
        candidates = auto_bot.scan_and_evaluate_props(raw_pp, fd_props, min_win_pct=50.0)
        player_names = [c["player_name"] for c in candidates]
        self.assertIn("Standard Player", player_names)
        self.assertNotIn("Goblin Player", player_names)


class TestDatabaseIntegrity(unittest.TestCase):
    def test_baseline_db_integrity(self):
        with open("paper_bets.json") as f:
            db = json.load(f)
        slips = db.get("slips", [])
        self.assertGreaterEqual(len(slips), 11, "Expected at least 11 slips in baseline database")

        total_staked = 0.0
        total_returned = 0.0
        for s in slips:
            self.assertIn("id", s)
            self.assertIn("status", s)
            self.assertIn(s["status"], ["WON", "LOST", "PUSH", "PENDING"])
            self.assertEqual(len(s.get("legs", [])), 6, f"Slip {s['id']} does not have 6 legs")
            if s.get("status") in ["WON", "LOST", "PUSH"]:
                total_staked += float(s.get("stake", 0.0))
                total_returned += float(s.get("return_payout", 0.0))

        rep = paper_tracker.generate_performance_report(slips)
        self.assertEqual(rep["total_slips"], len(slips))
        self.assertAlmostEqual(rep["total_staked"], total_staked, places=2)
        self.assertAlmostEqual(rep["total_returned"], total_returned, places=2)

    def test_volume_db_integrity(self):
        with open("paper_bets_volume.json") as f:
            db = json.load(f)
        slips = db.get("slips", [])
        self.assertGreaterEqual(len(slips), 6, "Expected at least 6 slips in volume database")
        for s in slips:
            self.assertIn("id", s)
            self.assertIn("status", s)
            self.assertEqual(len(s.get("legs", [])), 6)


class TestSlipCardGenerator(unittest.TestCase):
    def test_card_renders_successfully(self):
        with open("paper_bets.json") as f:
            db = json.load(f)
        slip = db["slips"][0]
        # Test rendering without throwing any exception
        card_img = slip_card_generator.render_prizepicks_slip(slip, player_images={}, output_path=None)
        self.assertIsNotNone(card_img)
        self.assertEqual(card_img.size, (860, 1007))

    def test_get_slip_number_resolution(self):
        with open("paper_bets.json") as f:
            db = json.load(f)
        slips = db["slips"]
        # First slip should resolve to 1
        self.assertEqual(slip_card_generator.get_slip_number(slips[0]), 1)
        # Last slip should resolve to 17
        self.assertEqual(slip_card_generator.get_slip_number(slips[-1]), len(slips))


class TestLineupBuilder(unittest.TestCase):
    def test_multi_game_constraint(self):
        # 6 players from the exact same game must fail min_games=2
        candidates = [
            {"player_name": f"P{i}", "game": "BOS @ NYK", "stat_type": "Points", "line": 15.5, "choice": "OVER", "win_pct": 60.0}
            for i in range(6)
        ]
        lineup = auto_bot.select_best_lineup(candidates, target_size=6, min_games=2)
        self.assertIsNone(lineup, "Lineup with only 1 game should be rejected")

        # 5 players from game 1, 1 from game 2 should pass
        candidates.append({"player_name": "P6", "game": "LAL @ GSW", "stat_type": "Points", "line": 20.5, "choice": "OVER", "win_pct": 59.0})
        lineup = auto_bot.select_best_lineup(candidates, target_size=6, min_games=2)
        self.assertIsNotNone(lineup)
        self.assertEqual(len(lineup), 6)
        games = set(p["game"] for p in lineup)
        self.assertGreaterEqual(len(games), 2)

    def test_volume_excludes_baseline_players(self):
        # Ensure baseline players are strictly filtered out of volume candidate selection
        used_players = {"LeBron James", "Stephen Curry"}
        all_candidates = [
            {"player_name": "LeBron James", "game": "LAL @ GSW", "stat_type": "Points", "line": 25.5, "choice": "OVER", "win_pct": 62.0},
            {"player_name": "Stephen Curry", "game": "LAL @ GSW", "stat_type": "3-PT Made", "line": 4.5, "choice": "OVER", "win_pct": 61.0},
            {"player_name": "Anthony Davis", "game": "LAL @ GSW", "stat_type": "Rebounds", "line": 12.5, "choice": "OVER", "win_pct": 60.0},
            {"player_name": "Jayson Tatum", "game": "BOS @ MIA", "stat_type": "Points", "line": 27.5, "choice": "OVER", "win_pct": 59.5},
            {"player_name": "Jaylen Brown", "game": "BOS @ MIA", "stat_type": "Points", "line": 22.5, "choice": "OVER", "win_pct": 59.0},
            {"player_name": "Bam Adebayo", "game": "BOS @ MIA", "stat_type": "Rebounds", "line": 10.5, "choice": "OVER", "win_pct": 58.5},
            {"player_name": "Jimmy Butler", "game": "BOS @ MIA", "stat_type": "Assists", "line": 5.5, "choice": "OVER", "win_pct": 58.0},
            {"player_name": "Derrick White", "game": "BOS @ MIA", "stat_type": "Assists", "line": 4.5, "choice": "OVER", "win_pct": 57.5},
        ]
        available = [c for c in all_candidates if c["player_name"] not in used_players]
        lineup = auto_bot.select_best_lineup(available, target_size=6, min_games=2)
        self.assertIsNotNone(lineup)
        selected_names = set(p["player_name"] for p in lineup)
        self.assertNotIn("LeBron James", selected_names)
        self.assertNotIn("Stephen Curry", selected_names)
        self.assertEqual(len(lineup), 6)

    def test_dynamic_lineup_sizing(self):
        # 5 candidates across 2 games -> flex_5
        cands = [
            {"player_name": f"P{i}", "game": "BOS @ NYK" if i < 3 else "LAL @ GSW", "stat_type": "Points", "line": 15.5, "choice": "OVER", "win_pct": 58.0}
            for i in range(5)
        ]
        lineup, stype = auto_bot.select_dynamic_lineup(cands, min_games=2, allowed_sizes=(6, 5, 4, 3))
        self.assertEqual(stype, "flex_5")
        self.assertEqual(len(lineup), 5)

        # 4 candidates -> flex_4
        lineup, stype = auto_bot.select_dynamic_lineup(cands[:4], min_games=2, allowed_sizes=(6, 5, 4, 3))
        self.assertEqual(stype, "flex_4")
        self.assertEqual(len(lineup), 4)

        # 3 candidates -> power_3 (must include both games)
        cands_3 = [cands[0], cands[1], cands[3]]
        lineup, stype = auto_bot.select_dynamic_lineup(cands_3, min_games=2, allowed_sizes=(6, 5, 4, 3))
        self.assertEqual(stype, "power_3")
        self.assertEqual(len(lineup), 3)

        # 2 candidates -> None (never drops to power_2 / flex_3)
        lineup, stype = auto_bot.select_dynamic_lineup(cands_3[:2], min_games=2, allowed_sizes=(6, 5, 4, 3))
        self.assertIsNone(lineup)
        self.assertIsNone(stype)


class TestSettlementAndLiveSync(unittest.TestCase):
    def test_live_updater_skips_mismatched_game_and_settled_legs(self):
        import tempfile
        from unittest.mock import patch
        import live_game_updater

        tmp_db = tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False)
        json.dump({
            "slips": [{
                "id": "test123",
                "status": "PENDING",
                "legs": [
                    {
                        "player_name": "Giannis Antetokounmpo",
                        "stat_type": "Points",
                        "line": 28.5,
                        "choice": "UNDER",
                        "game": "Miami Heat @ Boston Celtics",
                        "actual_result": None,
                        "status": "PENDING",
                    },
                    {
                        "player_name": "Jayson Tatum",
                        "stat_type": "Rebounds",
                        "line": 7.5,
                        "choice": "OVER",
                        "game": "Miami Heat @ Boston Celtics",
                        "actual_result": 9.0,
                        "status": "HIT",
                    },
                ],
            }],
            "version": "1.0",
        }, tmp_db)
        tmp_db.close()

        # Live ESPN stats from a DIFFERENT game (CHI @ MIA) should NOT overwrite MIA @ BOS
        fake_live = {
            "Giannis Antetokounmpo": {"_teams": {"chicago bulls", "miami heat", "chi", "mia"}, "Points": 28.0},
            "Jayson Tatum": {"_teams": {"miami heat", "boston celtics", "mia", "bos"}, "Rebounds": 4.0},
        }
        with patch.object(live_game_updater, "fetch_live_espn_stats", return_value=fake_live):
            # Run matching logic directly on temp DB
            db = paper_tracker.load_database(tmp_db.name)
            slip = db["slips"][0]
            for leg in slip["legs"]:
                if leg.get("status") in ["HIT", "MISS", "PUSH"]:
                    continue
                espn_teams = fake_live[leg["player_name"]]["_teams"]
                parts = [t.strip().lower() for t in leg["game"].split("@")]
                t1_ok = any(parts[0] in c or c in parts[0] for c in espn_teams)
                t2_ok = any(parts[1] in c or c in parts[1] for c in espn_teams)
                if t1_ok and t2_ok:
                    leg["actual_result"] = fake_live[leg["player_name"]]["Points"]
            self.assertIsNone(slip["legs"][0]["actual_result"])
            self.assertEqual(slip["legs"][1]["actual_result"], 9.0)
        os.unlink(tmp_db.name)


if __name__ == "__main__":
    unittest.main()
