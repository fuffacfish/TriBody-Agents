"""Quota clocks and selection tests, entirely offline."""
import datetime as dt
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from tribody import quota_policy as q, antigravity as agy, codex_quota as cx
from tribody.config import _atomic_write_json
from tribody.store import TriBodyStore, utc_now
from tribody.providers import plan
from tribody.scheduler import estimate


def iso(t):
    return dt.datetime.fromtimestamp(t,dt.timezone.utc).isoformat()


class QuotaPolicyTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.store = TriBodyStore(self.root)
        self.cfg = self.store.get_config()
        self.cfg["collectors"]["antigravity"] = {"enabled":True}
        self.now = int(time.time())
        self.path = self.root / cx.CACHE
        self.sample = {"status":"ok", "checked_at":self.now, "windows":{
            "300":{"remaining_pct":38, "resets_at":self.now+3600}}}

    def test_intervals_and_reset_wakeup(self):
        _atomic_write_json(self.path, dict(self.sample,attempt_at=self.now))
        self.assertEqual(q.delay(self.path,now=self.now),180)
        self.store.upsert_session("COL-EXE-1","executor","external","running")
        self.assertEqual(q.delay(self.path,now=self.now),180)
        self.store.upsert_session("RUN-X","executor","test","running")
        self.assertEqual(q.delay(self.path,now=self.now),60)
        self.store.upsert_session("RUN-X","executor","test","done")
        self.assertEqual(q.delay(self.path,now=self.now+60),120)
        self.sample["windows"]["300"]["resets_at"]=self.now+20
        _atomic_write_json(self.path, dict(self.sample,attempt_at=self.now))
        self.assertEqual(q.delay(self.path,now=self.now),20)
        self.assertEqual(q.delay(self.path,now=self.now+21),0)

    def test_poll_refreshes_at_interval(self):
        for status, interval in [("running", 60), ("done", 180)]:
            with self.subTest(status=status):
                self.store.upsert_session("RUN-X", "executor", "test", status)
                _atomic_write_json(self.path, dict(self.sample, attempt_at=self.now))
                fetch = Mock(return_value=self.sample)
                with patch("time.time", return_value=self.now + interval - 1):
                    q.refresh(self.path, fetch)
                fetch.assert_not_called()
                with patch("time.time", return_value=self.now + interval):
                    q.refresh(self.path, fetch)
                fetch.assert_called_once()

    def test_timeout_does_not_extend_ttl(self):
        _atomic_write_json(self.path,self.sample)
        for seconds, state in [(10,"cached"),(301,"estimate"),(900,"stale"),(1799,"stale"),(1800,"unknown")]:
            with patch("time.time",return_value=self.now+seconds):
                q.refresh(self.path,lambda:{"status":"timeout"},force=True)
                quota = cx.executor_quota(self.root)
                self.assertEqual(quota["cache_state"],state)
                self.assertEqual(quota["remaining_pct"],None if seconds>=1800 else 38)
                self.assertEqual(q.stamp(quota["last_success_at"]),self.now)

    def test_aged_window_never_crosses_reset(self):
        self.sample["windows"]["300"]["resets_at"]=self.now-1
        _atomic_write_json(self.path,self.sample)
        q.refresh(self.path,lambda:{"status":"network_error"},force=True)
        self.assertIsNone(cx.executor_quota(self.root)["remaining_pct"])

    def test_gemini_cache_and_expiry(self):
        path = self.root/agy.CACHE
        for seconds, state in [(40,"cached"),(310,"estimate"),(950,"stale"),(1900,None)]:
            row={"remaining_pct":73,"synced_at":iso(self.now-seconds),"source":"agy_usage"}
            _atomic_write_json(path,{"status":"ok","quotas":{"gemini":row}})
            q.refresh(path,lambda:{"status":"timeout","quotas":{}},force=True)
            quota = agy.usage_snapshot(self.root,self.cfg,{})[0]["hub"]
            self.assertEqual(quota.get("cache_state"),state)
            self.assertEqual(quota["remaining_pct"],73 if state else None)

    def test_preflight_only_if_needed_and_deduplicated(self):
        self.sample["checked_at"]-=310
        _atomic_write_json(self.path,self.sample)
        with patch.object(cx,"fetch_codex_quota",return_value={"status":"timeout"}) as fetch:
            fresh={"Codex":{"source":cx.SOURCE,"synced_at":utc_now()}}
            q.refresh_for_dispatch(self.store,self.cfg,"Codex",fresh)
            fetch.assert_not_called()
            for _ in range(2):
                q.refresh_for_dispatch(self.store,self.cfg,"Codex",{"Codex":cx.executor_quota(self.root)})
            self.assertEqual(fetch.call_count,1)

    @patch("tribody.providers.codex_binary", return_value="codex")
    @patch("tribody.providers.agy_path", return_value="agy")
    def test_preserves_capability_and_gate(self, agy_cli, codex_cli):
        for provider in ("Codex","Gemini"):
            for pct in (4,5,14,15,25,30,65):
                data={provider:{"remaining_pct":pct,"synced_at":utc_now()}}
                pick=plan(self.cfg,data,[],"hard",provider,"expert")
                self.assertEqual(pick["effort"],"high" if provider=="Codex" else "xhigh")
                self.assertEqual(pick["allowed"],pct>=5)
                self.assertTrue(plan(self.cfg,data,[],"hard",provider,"expert",confirm=True)["allowed"])
        agy_cli.return_value = codex_cli.return_value = None
        for provider in ("Codex", "Gemini"):
            pick = plan(self.cfg, {provider: {}}, [], "hard", provider, "expert", confirm=True)
            self.assertTrue(pick["unavailable"])
            self.assertFalse(pick["allowed"])

    @patch("tribody.providers.codex_binary", return_value="codex")
    def test_five_distinct_samples_and_pending_work(self, codex_cli):
        data={"Codex":{"remaining_pct":11,"window_label":"5h","synced_at":iso(self.now-400),"cache_state":"estimate"}}
        base=dict(window="5h",phase="after",complexity="simple",model="gpt-6.2-sol",effort="medium",
                  provider="Codex",cost_pct=4,result="done_unverified",attribution="isolated")
        rows=[dict(base,run_id=str(i)) for i in range(5)]
        pending=dict(base,phase="before",estimate_pct=4,at=utc_now(),run_id="x")
        def choice(history):
            return plan(self.cfg,data,history,"fix","Codex","simple")
        self.assertIsNone(choice(rows[:4]+[rows[0]])["estimate_pct"]["5h"])
        self.assertEqual(choice(rows)["estimate_pct"]["5h"],4)
        self.assertEqual(choice(rows+[pending,pending])["projected_pct"],3)
        self.assertTrue(choice(rows)["allowed"])
        self.assertFalse(choice(rows+[pending])["allowed"])
