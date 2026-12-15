"""Directed tests for model-company token attribution and analytics."""

from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from tribody.demo import build_demo_tokens
from tribody.executor import extract_token_company
from tribody.server import TriBodyApp, make_handler
from tribody.store import COMPANY_IDS, TriBodyStore, classify_company, utc_now


class TokenCompanyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self.store = TriBodyStore(self.data_dir)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_company_mapping_is_case_insensitive_and_strict(self) -> None:
        cases = [
            ({"provider": "OpenAI"}, "gpt"),
            ({"provider": "Codex"}, "gpt"),
            ({"model": "GPT-6.2-Sol"}, "gpt"),
            ({"provider": "Gemini"}, "gemini"),
            ({"model": "gemini-4-neon-low"}, "gemini"),
            ({"provider": "DeepSeek"}, "deepseek"),
            ({"model": "DEEPSEEK-V4.1-Flash"}, "deepseek"),
            ({"provider": "Anthropic"}, "claude"),
            ({"provider": "Claude"}, "claude"),
            ({"model": "CLAUDE-OPUS"}, "claude"),
            ({"provider": "SomeVendor", "model": "mystery-1"}, "unknown"),
            ({"provider": "Codex", "model": "gpt-6.3-astra"}, "gpt"),
            ({"provider": "Codex", "model": "deepseek-chat"}, "unknown"),
            ({"provider": "", "model": ""}, "unknown"),
            ({"company": "Gemini"}, "gemini"),
            ({"company": "openai"}, "unknown"),
        ]
        for kwargs, expected in cases:
            with self.subTest(kwargs=kwargs):
                self.assertEqual(classify_company(**kwargs), expected)
        self.assertEqual(classify_company("Codex", "gpt-6.2-sol"), "gpt")

    def test_extract_token_company_reads_only_structured_markers(self) -> None:
        self.assertEqual(
            extract_token_company("OpenAI Codex v0.50.0\nmodel: gpt-6.2-sol\ntokens used\n10"),
            "gpt",
        )
        self.assertEqual(
            extract_token_company('{"provider":"deepseek-official","model":"DeepSeek-V4.1-Flash"}'),
            "deepseek",
        )
        self.assertEqual(extract_token_company('{"model":"gemini-4-neon-low"}'), "gemini")
        self.assertEqual(extract_token_company('{"model":"claude-opus-4"}'), "claude")
        self.assertEqual(extract_token_company("chat mentions Gemini and Claude only"), "unknown")
        self.assertEqual(
            extract_token_company("model: gpt-5\nprovider: deepseek-official"),
            "unknown",
        )

    def test_add_tokens_company_aggregation_and_unknown_default(self) -> None:
        day = dt.date.today().isoformat()
        self.assertTrue(self.store.add_tokens(day, "executor", 100, company="Gemini")["recorded"])
        self.store.add_tokens(day, "executor", 50)
        self.store.add_tokens(day, "advisor", 25, company="claude")
        row = self.store.add_tokens(day, "executor", 10, event_key="RUN-C1", company="gpt")["row"]
        self.assertEqual(
            row["companies"],
            {"gemini": 100, "deepseek": 0, "gpt": 10, "claude": 25, "unknown": 50},
        )
        self.assertEqual(sum(row["companies"].values()), row["total"])
        self.assertEqual((row["hub"], row["executor"], row["advisor"], row["total"]), (0, 160, 25, 185))
        self.assertFalse(
            self.store.add_tokens(day, "executor", 999, event_key="RUN-C1", company="deepseek")["recorded"]
        )
        saved = json.loads(self.store.tokens_path.read_text(encoding="utf-8"))["series"][0]
        self.assertEqual(saved["companies"], row["companies"])
        self.assertEqual(saved["total"], 185)
        for invalid in ("openai", "other"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.store.add_tokens(day, "executor", 1, company=invalid)

    def test_record_token_day_backward_compatible_and_company_inputs(self) -> None:
        day = dt.date.today().isoformat()
        row = self.store.record_token_day(day, 20, 30, 40)
        self.assertEqual(
            row["companies"],
            {"gemini": 0, "deepseek": 0, "gpt": 0, "claude": 0, "unknown": 90},
        )
        self.assertEqual((row["hub"], row["executor"], row["advisor"], row["total"]), (20, 30, 40, 90))
        row = self.store.record_token_day(day, 0, 0, 50, provider="Anthropic", model="Claude Opus")
        self.assertEqual(row["companies"]["claude"], 50)
        self.assertEqual(sum(row["companies"].values()), 50)
        row = self.store.record_token_day(
            day, 0, 100, 0,
            companies={"gemini": 20, "deepseek": 30, "gpt": 40, "claude": 5},
        )
        self.assertEqual(
            row["companies"],
            {"gemini": 20, "deepseek": 30, "gpt": 40, "claude": 5, "unknown": 5},
        )
        with self.assertRaises(ValueError):
            self.store.record_token_day(day, 0, 10, 0, companies={"gpt": 11})
        with self.assertRaises(ValueError):
            self.store.record_token_day(day, 0, 10, 0, companies={"bad": 10})
        row = self.store.record_token_day(day, 0, 60, 0)
        self.assertEqual(row["companies"]["unknown"], 60)

    def test_get_tokens_company_summary_and_daily_shape(self) -> None:
        today = dt.date.today()
        day = today.isoformat()
        yesterday = (today - dt.timedelta(days=1)).isoformat()
        two_days = (today - dt.timedelta(days=2)).isoformat()
        three_days = (today - dt.timedelta(days=3)).isoformat()
        self.store.add_tokens(day, "executor", 100, company="gpt")
        self.store.add_tokens(day, "advisor", 10, company="claude")
        self.store.add_tokens(yesterday, "executor", 50, company="gemini")
        raw = json.loads(self.store.tokens_path.read_text(encoding="utf-8"))
        raw["series"].insert(0, {
            "date": two_days, "label": two_days[5:], "hub": 0, "executor": 10,
            "advisor": 0, "total": 10, "companies": {"gpt": 10},
        })
        raw["series"].insert(0, {
            "date": three_days, "label": three_days[5:], "hub": 0, "executor": 7,
            "advisor": 0, "total": 7,
        })
        self.store.tokens_path.write_text(json.dumps(raw, indent=2), encoding="utf-8")
        result = self.store.get_tokens(7)
        self.assertEqual(
            result["totals"],
            {"hub": 0, "executor": 167, "advisor": 10, "total": 177},
        )
        self.assertAlmostEqual(result["shares"]["executor"], 167 / 177, places=6)
        self.assertAlmostEqual(result["shares"]["advisor"], 10 / 177, places=6)
        self.assertEqual(
            result["companies"],
            {"gemini": 50, "deepseek": 0, "gpt": 110, "claude": 10, "unknown": 7},
        )
        self.assertEqual(sum(result["companies"].values()), result["totals"]["total"])
        by_date = {row["date"]: row for row in result["series"]}
        for row in result["series"]:
            self.assertEqual(set(row["companies"].keys()), set(COMPANY_IDS))
            self.assertEqual(sum(row["companies"].values()), row["total"])
        self.assertEqual(
            by_date[two_days]["companies"],
            {"gemini": 0, "deepseek": 0, "gpt": 10, "claude": 0, "unknown": 0},
        )
        self.assertEqual(by_date[three_days]["companies"]["unknown"], 7)

    def test_demo_tokens_include_reconciled_companies(self) -> None:
        data = build_demo_tokens(14)
        self.assertEqual(len(data["series"]), 14)
        self.assertEqual(set(data["companies"].keys()), set(COMPANY_IDS))
        self.assertEqual(sum(data["companies"].values()), data["totals"]["total"])
        for company in COMPANY_IDS:
            self.assertEqual(
                data["companies"][company],
                sum(row["companies"][company] for row in data["series"]),
            )
        for row in data["series"]:
            self.assertEqual(set(row["companies"].keys()), set(COMPANY_IDS))
            self.assertEqual(sum(row["companies"].values()), row["total"])
        for company in ("gemini", "deepseek", "gpt", "claude"):
            self.assertGreater(data["companies"][company], 0)

    def test_api_tokens_live_demo_and_post_include_companies(self) -> None:
        day = dt.date.today().isoformat()
        self.store.add_tokens(day, "executor", 120, company="deepseek")
        app = TriBodyApp(self.data_dir, demo_mode=False)
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            with urllib.request.urlopen(f"{base}/api/tokens?days=7", timeout=5) as resp:
                live = json.loads(resp.read().decode("utf-8"))
            self.assertFalse(live["is_demo"])
            self.assertEqual(set(live["companies"].keys()), set(COMPANY_IDS))
            self.assertEqual(live["companies"]["deepseek"], 120)
            self.assertEqual(sum(live["companies"].values()), live["totals"]["total"])
            self.assertEqual(live["series"][0]["companies"]["deepseek"], 120)
            self.assertIn("activity", live)

            request = urllib.request.Request(
                f"{base}/api/tokens",
                data=json.dumps({
                    "date": day, "hub": 0, "executor": 50, "advisor": 0,
                    "provider": "Codex", "model": "gpt-6.2-sol",
                }).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=5) as resp:
                posted = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(posted["row"]["companies"]["gpt"], 50)
            self.assertEqual(sum(posted["row"]["companies"].values()), 50)

            with urllib.request.urlopen(f"{base}/api/tokens?days=7&demo=1", timeout=5) as resp:
                demo = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(demo["is_demo"])
            self.assertEqual(set(demo["companies"].keys()), set(COMPANY_IDS))
            self.assertEqual(sum(demo["companies"].values()), demo["totals"]["total"])
            self.assertTrue(all("companies" in row for row in demo["series"]))
        finally:
            server.shutdown()
            server.server_close()

    def test_cli_tokens_add_company(self) -> None:
        day = dt.date.today().isoformat()
        command = [
            sys.executable, "-m", "tribody", "--data-dir", str(self.data_dir),
            "tokens", "add", "--role", "executor", "--tokens", "40",
            "--company", "deepseek", "--key", "RUN-CLI",
        ]
        result = json.loads(subprocess.check_output(command, encoding="utf-8"))
        self.assertTrue(result["recorded"])
        self.assertEqual(result["row"]["companies"]["deepseek"], 40)
        self.assertEqual(result["row"]["total"], 40)

    def test_migrate_companies_idempotent_reconciles_and_preserves_totals(self) -> None:
        today = dt.date.today()
        day = today.isoformat()
        yesterday = (today - dt.timedelta(days=1)).isoformat()
        at = utc_now()
        yesterday_at = (
            dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=1)
        ).isoformat().replace("+00:00", "Z")
        keys = ["RUN-GPT", "RUN-DS", "RUN-TASK", "RUN-DISP", "RUN-UNKNOWN", "EV-MANUAL", "RUN-OVER"]
        self.store.tokens_path.write_text(json.dumps({
            "recorded_keys": keys,
            "series": [
                {
                    "date": yesterday, "label": yesterday[5:],
                    "hub": 4, "executor": 100, "advisor": 6, "total": 110,
                },
                {
                    "date": day, "label": day[5:],
                    "hub": 5, "executor": 1000, "advisor": 7, "total": 1012,
                },
            ],
        }, indent=2), encoding="utf-8")
        scheduler_rows = [
            {"run_id": "RUN-GPT", "task_id": "T-GPT", "phase": "after", "provider": "Codex",
             "model": "gpt-6.2-sol", "window": "300", "tokens": 300, "at": at},
            {"run_id": "RUN-GPT", "task_id": "T-GPT", "phase": "after", "provider": "Codex",
             "model": "gpt-6.2-sol", "window": "10080", "tokens": 300, "at": at},
            {"run_id": "RUN-DS", "phase": "after", "window": "unknown", "at": at},
            {"run_id": "RUN-TASK", "task_id": "T-GEM", "phase": "after", "window": "300",
             "tokens": 70, "at": at},
            {"run_id": "RUN-DISP", "phase": "after", "window": "300", "tokens": 30, "at": at},
            {"run_id": "RUN-UNRECORDED", "phase": "after", "provider": "Codex",
             "model": "gpt-6.2-sol", "tokens": 999, "at": at},
            {"run_id": "RUN-OVER", "phase": "after", "provider": "Codex",
             "model": "gpt-6.2-sol", "tokens": 150, "at": yesterday_at},
        ]
        self.store.scheduler_path.write_text(
            "\n".join(json.dumps(row) for row in scheduler_rows) + "\n",
            encoding="utf-8",
        )
        self.store.tasks_path.write_text(json.dumps([
            {"task_id": "T-GPT", "executor_mode": "Codex"},
            {"task_id": "T-GEM", "executor_mode": "Gemini"},
        ]), encoding="utf-8")
        self.store.dispatches_path.write_text(json.dumps({
            "event_id": "EV-DISP", "source": "hub", "target": "executor",
            "kind": "dispatch", "status": "active",
            "summary": "[RUN-DISP] synthetic dispatch", "task_id": None,
            "provider": "Anthropic", "model": "Claude Opus", "at": at,
        }) + "\n", encoding="utf-8")
        runs = self.data_dir / "runs"
        runs.mkdir()
        secret = "PRIVATE_CHAT_MARKER_DO_NOT_LEAK"
        (runs / "RUN-GPT.log").write_text(
            f"OpenAI Codex v0.50.0\nmodel: gpt-6.2-sol\n{secret}\ntokens used\n300\n",
            encoding="utf-8",
        )
        (runs / "RUN-DS.log").write_text(
            '{"type":"step","provider":"deepseek-official","model":"DeepSeek-V4.1-Flash",'
            '"usage":{"totalTokens":120}}\n'
            '{"type":"step","provider":"deepseek-official","model":"DeepSeek-V4.1-Flash",'
            '"usage":{"totalTokens":80}}\n',
            encoding="utf-8",
        )
        (runs / "RUN-UNKNOWN.log").write_text("tokens used\n50\n", encoding="utf-8")
        (runs / "RUN-UNRECORDED.log").write_text(
            "OpenAI Codex v0.50.0\nmodel: gpt-6.2-sol\ntokens used\n999\n",
            encoding="utf-8",
        )
        command = [
            sys.executable, "-m", "tribody", "--data-dir", str(self.data_dir),
            "tokens", "migrate-companies",
        ]
        first = json.loads(subprocess.check_output(command, encoding="utf-8"))
        self.assertTrue(first["ok"])
        self.assertEqual(first["days"], 2)
        self.assertEqual(first["updated"], 2)
        self.assertEqual(first["unchanged"], 0)
        content = self.store.tokens_path.read_text(encoding="utf-8")
        self.assertNotIn(secret, content)
        self.assertNotIn(secret, json.dumps(first, ensure_ascii=False))
        raw = json.loads(content)
        self.assertEqual(raw["recorded_keys"], keys)
        by_date = {row["date"]: row for row in raw["series"]}
        day_row = by_date[day]
        self.assertEqual(
            (day_row["hub"], day_row["executor"], day_row["advisor"], day_row["total"]),
            (5, 1000, 7, 1012),
        )
        self.assertEqual(
            day_row["companies"],
            {"gemini": 70, "deepseek": 200, "gpt": 300, "claude": 30, "unknown": 412},
        )
        self.assertEqual(sum(day_row["companies"].values()), day_row["total"])
        y_row = by_date[yesterday]
        self.assertEqual(
            (y_row["hub"], y_row["executor"], y_row["advisor"], y_row["total"]),
            (4, 100, 6, 110),
        )
        self.assertEqual(
            y_row["companies"],
            {"gemini": 0, "deepseek": 0, "gpt": 100, "claude": 0, "unknown": 10},
        )
        self.assertEqual(day_row.get("companies_version"), 1)
        self.assertEqual(y_row.get("companies_version"), 1)
        second = json.loads(subprocess.check_output(command, encoding="utf-8"))
        self.assertTrue(second["ok"])
        self.assertEqual(second["updated"], 0)
        self.assertEqual(second["unchanged"], 2)
        self.assertEqual(self.store.tokens_path.read_text(encoding="utf-8"), content)

    def test_unmarked_historical_row_touched_by_add_tokens_is_migrated(self) -> None:
        day = dt.date.today().isoformat()
        at = utc_now()
        self.store.tokens_path.write_text(json.dumps({
            "recorded_keys": ["RUN-OLD"],
            "series": [
                {
                    "date": day, "label": day[5:],
                    "hub": 4, "executor": 1000, "advisor": 6, "total": 1010,
                }
            ],
        }, indent=2), encoding="utf-8")
        added = self.store.add_tokens(day, "executor", 200, event_key="RUN-NEW", company="deepseek")
        self.assertTrue(added["recorded"])
        touched = added["row"]
        self.assertNotIn("companies_version", touched)
        self.assertEqual(
            touched["companies"],
            {"gemini": 0, "deepseek": 200, "gpt": 0, "claude": 0, "unknown": 1010},
        )
        self.assertEqual((touched["hub"], touched["executor"], touched["advisor"], touched["total"]),
                         (4, 1200, 6, 1210))
        self.store.scheduler_path.write_text(
            json.dumps({
                "run_id": "RUN-OLD", "phase": "after", "provider": "Codex",
                "model": "gpt-6.2-sol", "window": "300", "tokens": 700, "at": at,
            }) + "\n" + json.dumps({
                "run_id": "RUN-NEW", "phase": "after", "provider": "deepseek-official",
                "model": "DeepSeek-V4.1-Flash", "window": "300", "tokens": 200, "at": at,
            }) + "\n",
            encoding="utf-8",
        )
        result = self.store.migrate_token_companies()
        self.assertTrue(result["ok"])
        self.assertEqual(result["updated"], 1)
        raw = json.loads(self.store.tokens_path.read_text(encoding="utf-8"))
        row = raw["series"][0]
        self.assertEqual(row.get("companies_version"), 1)
        self.assertEqual((row["hub"], row["executor"], row["advisor"], row["total"]),
                         (4, 1200, 6, 1210))
        self.assertEqual(
            row["companies"],
            {"gemini": 0, "deepseek": 200, "gpt": 700, "claude": 0, "unknown": 310},
        )
        self.assertEqual(sum(row["companies"].values()), row["total"])

    def test_marked_complete_row_add_tokens_accumulates_and_migration_skips(self) -> None:
        day = dt.date.today().isoformat()
        initial = self.store.record_token_day(day, 0, 100, 0, companies={"deepseek": 60})
        self.assertEqual(initial.get("companies_version"), 1)
        added = self.store.add_tokens(day, "executor", 25, company="gpt")
        row = added["row"]
        self.assertEqual(row.get("companies_version"), 1)
        self.assertEqual(
            row["companies"],
            {"gemini": 0, "deepseek": 60, "gpt": 25, "claude": 0, "unknown": 40},
        )
        self.assertEqual((row["executor"], row["total"]), (125, 125))
        before = self.store.tokens_path.read_text(encoding="utf-8")
        result = self.store.migrate_token_companies()
        self.assertEqual(result["updated"], 0)
        self.assertEqual(result["unchanged"], 1)
        self.assertEqual(self.store.tokens_path.read_text(encoding="utf-8"), before)

    def test_migration_keeps_manual_ev_rows_unknown(self) -> None:
        day = dt.date.today().isoformat()
        self.store.tokens_path.write_text(json.dumps({
            "recorded_keys": ["EV-MANUAL"],
            "series": [
                {
                    "date": day, "label": day[5:],
                    "hub": 0, "executor": 100, "advisor": 0, "total": 100,
                }
            ],
        }, indent=2), encoding="utf-8")
        runs = self.data_dir / "runs"
        runs.mkdir()
        (runs / "RUN-NOT-RECORDED.log").write_text(
            "OpenAI Codex v0.50.0\nmodel: gpt-6.2-sol\ntokens used\n100\n",
            encoding="utf-8",
        )
        self.store.scheduler_path.write_text(json.dumps({
            "run_id": "RUN-NOT-RECORDED", "phase": "after", "provider": "Codex",
            "model": "gpt-6.2-sol", "tokens": 100, "at": utc_now(),
        }) + "\n", encoding="utf-8")
        result = self.store.migrate_token_companies()
        self.assertEqual(result["updated"], 1)
        raw = json.loads(self.store.tokens_path.read_text(encoding="utf-8"))
        row = raw["series"][0]
        self.assertEqual(row["total"], 100)
        self.assertEqual(
            row["companies"],
            {"gemini": 0, "deepseek": 0, "gpt": 0, "claude": 0, "unknown": 100},
        )

    def test_migration_prefers_trusted_scheduler_tokens_over_log_evidence(self) -> None:
        day = dt.date.today().isoformat()
        self.store.tokens_path.write_text(json.dumps({
            "recorded_keys": ["RUN-TRUSTED", "RUN-LOG"],
            "series": [
                {
                    "date": day, "label": day[5:],
                    "hub": 4, "executor": 100, "advisor": 6, "total": 110,
                }
            ],
        }, indent=2), encoding="utf-8")
        self.store.scheduler_path.write_text(json.dumps({
            "run_id": "RUN-TRUSTED", "phase": "after", "provider": "Codex",
            "model": "gpt-6.2-sol", "window": "300", "tokens": 60, "at": utc_now(),
        }) + "\n", encoding="utf-8")
        runs = self.data_dir / "runs"
        runs.mkdir()
        (runs / "RUN-LOG.log").write_text(
            '{"type":"step","provider":"gemini","model":"gemini-4-neon-low",'
            '"usage":{"totalTokens":80}}\n',
            encoding="utf-8",
        )
        result = self.store.migrate_token_companies()
        self.assertTrue(result["ok"])
        self.assertEqual(result["updated"], 1)
        raw = json.loads(self.store.tokens_path.read_text(encoding="utf-8"))
        row = raw["series"][0]
        self.assertEqual((row["hub"], row["executor"], row["advisor"], row["total"]), (4, 100, 6, 110))
        # Trusted scheduler tokens fit (60 <= 100); trusted + log (140) exceeds
        # budget, so the untrusted log evidence is ignored instead of losing the day.
        self.assertEqual(
            row["companies"],
            {"gemini": 0, "deepseek": 0, "gpt": 60, "claude": 0, "unknown": 50},
        )
        self.assertEqual(sum(row["companies"].values()), row["total"])


if __name__ == "__main__":
    unittest.main()
