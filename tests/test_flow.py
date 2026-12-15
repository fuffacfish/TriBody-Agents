"""Regression tests for orbit handoff lifetimes. No service or worker is started."""

import datetime as dt
import unittest
from pathlib import Path

from tribody.orbit import project_orbit


def stamp(seconds_ago=0):
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=seconds_ago)).isoformat()


def dispatch(run, task, age=30):
    return {"event_id": run, "source": "hub", "target": "executor", "kind": "dispatch",
            "status": "active", "summary": f"[{run}] work", "task_id": task, "at": stamp(age)}


def receipt(run, task, status, age=0):
    return {"event_id": f"receipt-{run}-{status}", "source": "executor", "target": "hub",
            "kind": "receipt", "status": status, "summary": f"[{run}] result",
            "task_id": task, "at": stamp(age)}


def session(run, task, status="running", age=0):
    return {"session_id": run, "task_id": task, "role": "executor", "status": status,
            "updated_at": stamp(age)}


def project(events, sessions=(), tasks=(), demo=False):
    return project_orbit({"config": {}, "quotas": {}, "is_demo": demo,
                          "dispatches": list(events), "sessions": list(sessions), "tasks": list(tasks)})


def flowing(orbit, source="hub", target="executor"):
    return any(link["source"] == source and link["target"] == target and link["active"]
               for link in orbit["links"])


class FlowTests(unittest.TestCase):
    def test_running_run_outlives_old_900_second_limit(self):
        run = "RUN-AAAA1111"
        result = project([dispatch(run, "T-1", 3600)], [session(run, "T-1", age=3601)])
        self.assertTrue(flowing(result))

    def test_each_terminal_receipt_stops_its_run_and_keeps_history(self):
        for status in ("done_unverified", "verified", "failed", "timeout", "done"):
            with self.subTest(status=status):
                run = "RUN-AAAA1111"
                result = project([receipt(run, "T-1", status, 20), dispatch(run, "T-1", 30)],
                                 [session(run, "T-1", age=30)])
                self.assertFalse(flowing(result))
                self.assertEqual(len(result["events"]), 2)
                self.assertFalse(result["events"][1]["active"])

    def test_session_end_and_task_fallback(self):
        run = "RUN-AAAA1111"
        self.assertFalse(flowing(project([dispatch(run, "T-1", 30)],
                                         [session(run, "T-1", "done", 20)])))
        task = {"task_id": "T-1", "status": "review", "updated_at": stamp(20)}
        self.assertFalse(flowing(project([dispatch(run, "T-1", 30)], tasks=[task])))
        self.assertFalse(flowing(project([dispatch(run, "T-1", 30)],
                                         [session(run, "T-1", age=30)], [task])))
        task["updated_at"] = stamp(40)  # stale status from a preceding run
        self.assertTrue(flowing(project([dispatch(run, "T-1", 30)], tasks=[task])))

    def test_new_run_and_concurrent_run_are_independent(self):
        old = "RUN-AAAA1111"
        new = "RUN-BBBB2222"
        other = "RUN-CCCC3333"
        events = [dispatch(other, "T-2", 5), dispatch(new, "T-1", 10),
                  receipt(old, "T-1", "verified", 20), dispatch(old, "T-1", 30)]
        result = project(events, [session(other, "T-2", age=5),
                                  session(new, "T-1", age=10), session(old, "T-1", "done", 20)])
        self.assertTrue(flowing(result))
        self.assertEqual([ev["active"] for ev in result["events"]], [True, True, False, False])
        self.assertFalse(flowing(project([events[2], events[3]], [session(old, "T-1", "done", 20)])))

    def test_task_fallback_does_not_close_another_concurrent_run(self):
        first, second = "RUN-AAAA1111", "RUN-BBBB2222"
        task = {"task_id": "T-1", "status": "review", "updated_at": stamp(5)}
        result = project([dispatch(second, "T-1", 20), dispatch(first, "T-1", 30)],
                         [session(second, "T-1", age=20), session(first, "T-1", "done", 5)],
                         [task])
        self.assertTrue(result["events"][0]["active"])
        self.assertFalse(result["events"][1]["active"])

    def test_completion_receipt_briefly_returns_then_verified_is_silent(self):
        run = "RUN-AAAA1111"
        pending = receipt(run, "T-1", "done_unverified", 2)
        events = [pending, dispatch(run, "T-1", 30)]
        self.assertTrue(flowing(project(events), "executor", "hub"))
        verified = receipt(run, "T-1", "verified", 0)
        self.assertFalse(flowing(project([verified, *events]), "executor", "hub"))
        pending["at"] = stamp(10)
        self.assertFalse(flowing(project(events), "executor", "hub"))

    def test_advisor_consultation_closes_and_receipt_flows_for_eight_seconds(self):
        consult = dict(event_id="EV-CONSULT", source="hub", target="advisor", kind="consult", at=stamp(30))
        reply = dict(event_id="EV-REPLY", source="advisor", target="hub", kind="receipt",
                     status="done", at=stamp(2))
        for status in ("active", "running"):
            with self.subTest(status=status):
                request = dict(consult, status=status)
                self.assertTrue(flowing(project([request]), "hub", "advisor"))
                result = project([reply, request])
                self.assertFalse(flowing(result, "hub", "advisor"))
                self.assertTrue(flowing(result, "advisor", "hub"))

        request = dict(consult, status="active")
        self.assertFalse(flowing(project([dict(request, at=stamp(900))]), "hub", "advisor"))
        self.assertFalse(flowing(project([dict(reply, at=stamp(8)), request]), "advisor", "hub"))
        older = dict(reply, at=stamp(45))
        self.assertTrue(flowing(project([older, request]), "hub", "advisor"))
        self.assertFalse(flowing(project([dict(older, summary="[EV-CONSULT] reviewed"), request]),
                                 "hub", "advisor"))
        self.assertTrue(flowing(project([dict(reply, status="verified"), request]), "advisor", "hub"))

    def test_zombie_and_legacy_and_demo(self):
        run = "RUN-AAAA1111"
        self.assertFalse(flowing(project([dispatch(run, "T-1", 90000)],
                                         [session(run, "T-1", age=90000)])))
        legacy = dispatch(run, "T-1", 901)
        legacy["summary"] = "legacy dispatch"
        self.assertFalse(flowing(project([legacy])))
        self.assertTrue(flowing(project([legacy], demo=True)))

    def test_immediate_acceptance_suppresses_inflight_receipt(self):
        events = [receipt("RUN-1234","T-1","done_unverified",1),dispatch("RUN-1234","T-1")]
        result = project(events, tasks=[{"task_id":"T-1","status":"done","updated_at":stamp()}])
        self.assertFalse(any(link["active"] for link in result["links"]))

    def test_live_renderer_has_no_idle_handoff_trace(self):
        js = (Path(__file__).resolve().parents[1] / "web" / "orbit.js").read_text(encoding="utf-8")
        self.assertIn("if (state?.is_demo) {\n          drawCurve(tracks.dispatch", js)
        self.assertIn("if (!linkActive(src, tgt)) return false;", js)


if __name__ == "__main__":
    unittest.main()
