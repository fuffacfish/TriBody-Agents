"""Regression checks for production dispatch guidance and sanitized telemetry."""

from __future__ import annotations

import datetime as dt
import tempfile
import unittest
from pathlib import Path

from tribody.routing import evaluate_routing, reserve_advisor_gate
from tribody.server import scheduler_recent
from tribody.store import TriBodyStore


class PolicyTests(unittest.TestCase):
    def test_hub_switch_disables_forced_advisor_and_override(self) -> None:
        now = dt.datetime.now(dt.timezone.utc)
        stamp = now.isoformat()
        quotas = {name: {"remaining_pct": pct, "synced_at": stamp}
                  for name, pct in (("hub", 20), ("executor", 70), ("advisor", 15))}
        config = {"hub_switch": {"gemini_model": "Gemini 4 Neon"},
                  "routing": {"must_consult_projects": ["critical-work"]}}
        result = evaluate_routing(quotas, [], config, now=now,
                                  priority="critical", project="critical-work")
        self.assertFalse(result["must_consult"])
        self.assertFalse(result["override"])
        self.assertIsNone(result["consult_target"])
        self.assertEqual(result["recommended_hub"], "hub")
        self.assertEqual(result["gate_budget"]["mode"], "circuit_breaker")
        self.assertIn("不会自动调用", result["summary_zh"])
        self.assertIn("simple/normal/complex/expert", result["summary_en"])
        self.assertTrue(result["dispatch_policy"]["advisor_requires_user_authorization"])
        with tempfile.TemporaryDirectory() as tmp:
            store = TriBodyStore(Path(tmp))
            store.set_quota("advisor", remaining_pct=15)
            # Store config is independent of evaluate_routing's in-memory config.
            from tribody.config import update_config
            update_config(Path(tmp), config)
            denied = reserve_advisor_gate(store, "event-1", "major_plan_fork", override=True)
            self.assertEqual(denied["code"], "override_disabled")
            self.assertEqual(store.get_gates(), [])

    def test_legacy_override_remains_compatible(self) -> None:
        result = evaluate_routing({}, [], {}, priority="critical")
        self.assertTrue(result["must_consult"])
        self.assertTrue(result["override"])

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
