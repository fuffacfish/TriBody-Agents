"""Regression checks for production dispatch guidance and sanitized telemetry."""

from __future__ import annotations

import datetime as dt
import tempfile
import unittest
from pathlib import Path

from tribody.config import update_config
from tribody.routing import evaluate_routing, reserve_advisor_gate
from tribody.server import scheduler_recent
from tribody.store import TriBodyStore


class PolicyTests(unittest.TestCase):
    def test_hub_switch_requires_authorization_and_records_override(self) -> None:
        now = dt.datetime.now(dt.timezone.utc)
        stamp = now.isoformat()
        quotas = {name: {"remaining_pct": pct, "synced_at": stamp}
                  for name, pct in (("hub", 20), ("executor", 70), ("advisor", 10))}
        config = {"hub_switch": {"gemini_model": "Gemini 4 Neon"},
                  "routing": {"must_consult_projects": ["critical-work"]}}
        result = evaluate_routing(quotas, [], config, now=now,
                                  priority="critical", project="critical-work")
        self.assertFalse(result["must_consult"])
        self.assertFalse(result["override"])
        self.assertIsNone(result["consult_target"])
        self.assertEqual(result["recommended_hub"], "hub")
        self.assertEqual(result["tier"], "hub_thin")
        self.assertEqual(result["gate_budget"]["mode"], "unlimited")
        self.assertIn("无次数与额度限制", result["summary_zh"])
        self.assertIn("不会自动调用", result["summary_zh"])
        self.assertIn("simple/normal/complex/expert", result["summary_en"])
        self.assertTrue(result["dispatch_policy"]["advisor_requires_user_authorization"])
        self.assertIsNone(result["dispatch_policy"]["advisor_summary_below_pct"])
        self.assertIsNone(result["dispatch_policy"]["advisor_breaker_below_pct"])
        with tempfile.TemporaryDirectory() as tmp:
            store = TriBodyStore(Path(tmp))
            update_config(Path(tmp), config)
            store.set_quota("advisor", remaining_pct=10)
            recorded = reserve_advisor_gate(store, "event-1", "major_plan_fork", override=True)
            self.assertTrue(recorded["allowed"])
            self.assertEqual(recorded["code"], "reserved_override")
            self.assertTrue(recorded["record"]["override"])
            self.assertEqual(store.get_gates(), [recorded["record"]])

    def test_legacy_override_remains_compatible(self) -> None:
        result = evaluate_routing({}, [], {}, priority="critical")
        self.assertTrue(result["must_consult"])
        self.assertTrue(result["override"])
        self.assertTrue(result["dispatch_policy"]["advisor_requires_user_authorization"])
        self.assertIn("ask the user to authorize", result["summary_en"])

    def test_scheduler_history_whitelist_and_unknown_estimate(self) -> None:
        rows = [
            {"phase": "after", "complexity": "normal", "model": "gpt-6.2-sol",
             "effort": "medium", "window": "5h", "cost_pct": 2.5,
             "attribution": "isolated", "prompt": "private brief"},
            {"phase": "before", "complexity": "normal", "model": "gpt-6.2-sol",
             "effort": "medium", "window": "5h", "notes": "secret"},
            {"phase": "before", "complexity": "expert", "model": "gpt-6.3-astra",
             "effort": "high", "window": "5h", "prompt": "hidden"},
        ]
        recent = scheduler_recent(rows)
        self.assertEqual(len(recent), 3)
        self.assertIsNone(recent[0]["estimate_pct"])
        self.assertIsNone(recent[1]["estimate_pct"])
        self.assertNotIn("prompt", str(recent))
        self.assertNotIn("notes", str(recent))
        self.assertEqual(scheduler_recent([]), [])


if __name__ == "__main__":
    unittest.main()
