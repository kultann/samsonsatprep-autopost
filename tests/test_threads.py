"""Offline tests for the daily Threads question. Fakes the API.

python3 -m unittest discover tests
"""
import contextlib
import io
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import requests

from autopost import config, threads

TOKEN = "THSECRET123"
FIVE_PM = datetime(2026, 12, 29, 23, 5, tzinfo=timezone.utc)   # 5:05 PM Central


class Resp:
    def __init__(self, data, status=200):
        self._d, self.status_code = data, status

    def json(self):
        return self._d


class Fake:
    def __init__(self, username="samsonsatprep", publish=None):
        self.calls, self.username, self.publish = [], username, publish

    def request(self, method, url, timeout=None, params=None, data=None):
        self.calls.append((method, url, params or data))
        if url.endswith("/me"):
            return Resp({"id": "7", "username": self.username})
        if url.endswith("/me/threads"):
            return Resp({"id": "box1"})
        if url.endswith("/box1"):
            return Resp({"status": "FINISHED"})
        if url.endswith("/me/threads_publish"):
            if isinstance(self.publish, Exception):
                raise self.publish
            return self.publish or Resp({"id": "post1"})
        raise AssertionError(url)

    def published(self):
        return sum(url.endswith("threads_publish") for _, url, _ in self.calls)


class ThreadsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "questions.json"
        self.file.write_text(json.dumps([{"id": "q1", "text": "one?"}, {"id": "q2", "text": "two?"}]))
        for k, v in {"THREADS": "1", "THREADS_ACCESS_TOKEN": TOKEN, "THREADS_FILE": str(self.file),
                     "DRY_RUN": False}.items():
            p = mock.patch.object(config, k, v)
            p.start()
            self.addCleanup(p.stop)
        self.state, self.cool, self.saves = {}, {}, 0

    def go(self, now=FIVE_PM, api=None, notify=None):
        api = api or Fake()
        out = io.StringIO()

        def save(_):
            self.saves += 1
        with mock.patch.object(requests, "request", api.request), contextlib.redirect_stdout(out):
            failed = threads.run(now, self.state, save, self.cool, notify=notify)
        self.assertNotIn(TOKEN, out.getvalue())
        return failed, api, out.getvalue()

    def test_one_a_day_in_order(self):
        self.assertEqual(self.go()[0], 0)
        self.assertEqual(self.state["threads"]["q1"]["id"], "post1")
        self.assertEqual(self.go(FIVE_PM + timedelta(hours=2))[1].calls, [])   # same day (UTC date rolled over)
        self.go(FIVE_PM + timedelta(days=1))
        self.assertEqual(list(self.state["threads"]), ["q1", "q2"])
        self.assertEqual(self.go(FIVE_PM + timedelta(days=2))[1].calls, [])    # list used up
        self.assertEqual(self.saves, 2)

    def test_only_in_the_evening_window(self):
        for h in (-2, 6):
            self.assertEqual(self.go(FIVE_PM + timedelta(hours=h))[1].calls, [])

    def test_off_by_default(self):
        with mock.patch.object(config, "THREADS", "0"):
            self.assertEqual(self.go()[1].calls, [])

    def test_test_mode_posts_once_any_time(self):
        with mock.patch.object(config, "THREADS", "test"):
            self.assertEqual(self.go(FIVE_PM - timedelta(hours=8))[1].published(), 1)
            self.assertEqual(self.go(FIVE_PM + timedelta(days=1))[1].calls, [])

    def test_dry_run_posts_nothing(self):
        with mock.patch.object(config, "DRY_RUN", True):
            self.assertEqual(self.go()[1].calls, [])
        self.assertEqual(self.state, {})

    def test_wrong_account_never_posts(self):
        failed, api, _ = self.go(api=Fake(username="someone_else"))
        self.assertEqual((failed, api.published()), (1, 0))
        self.assertNotIn("threads", self.state)

    def test_lost_publish_answer_is_not_retried(self):
        for bad in (requests.ConnectionError(f"reset {TOKEN}"), Resp({"error": "x"}, 503)):
            self.state, self.cool = {}, {}
            self.assertEqual(self.go(api=Fake(publish=bad))[0], 1)
            self.assertIn("unsure", self.state["threads"]["q1"])
            self.assertEqual(self.go()[1].calls, [])
            self.go(FIVE_PM + timedelta(days=1))
            self.assertEqual(self.state["threads"]["q2"]["id"], "post1")

    def test_refused_publish_pauses_then_retries(self):
        no = Fake(publish=Resp({"error": {"message": "no"}}, 400))
        self.assertEqual(self.go(api=no)[0], 1)
        self.assertNotIn("threads", self.state)
        self.assertEqual(self.go(FIVE_PM + timedelta(minutes=15))[1].calls, [])
        self.assertEqual(self.go(FIVE_PM + timedelta(hours=1, minutes=5), api=no)[0], 0)   # still red once only
        self.go(FIVE_PM + timedelta(hours=3))
        self.assertEqual(self.state["threads"]["q1"]["id"], "post1")
        self.assertEqual(self.cool, {})

    def test_low_queue_push(self):
        self.file.write_text(json.dumps([{"id": f"q{i}", "text": "?"} for i in range(4)]))
        push = mock.Mock()
        self.go(notify=push)
        push.assert_called_once()

    def test_bad_list_posts_nothing(self):
        self.file.write_text(json.dumps([{"id": "q1", "text": "a"}, {"id": "q1", "text": "x" * 501}]))
        failed, api, _ = self.go()
        self.assertEqual((failed, api.calls), (1, []))

    def test_text_and_image_posts_are_tagged(self):
        (self.file.parent / "images").mkdir()
        (self.file.parent / "images" / "q2.jpg").write_bytes(b"x")
        self.file.write_text(json.dumps([{"id": "q1", "text": "one?"},
                                         {"id": "q2", "text": "two?", "image": "q2.jpg", "alt": "a card"}]))
        with mock.patch.object(config, "PUBLIC_BASE_URL", "https://x.io/r"):
            sent = [self.go(FIVE_PM + timedelta(days=d))[1].calls[1][2] for d in (0, 1)]
        self.assertEqual([s["topic_tag"] for s in sent], ["SAT", "SAT"])
        self.assertEqual(sent[0]["media_type"], "TEXT")
        self.assertNotIn("image_url", sent[0])
        self.assertEqual((sent[1]["media_type"], sent[1]["image_url"], sent[1]["alt_text"]),
                         ("IMAGE", "https://x.io/r/threads/images/q2.jpg", "a card"))

    def test_missing_image_posts_nothing(self):
        self.file.write_text(json.dumps([{"id": "q1", "text": "one?", "image": "no.jpg", "alt": "a"}]))
        failed, api, _ = self.go()
        self.assertEqual((failed, api.calls), (1, []))

    def test_real_list_is_valid(self):
        real = Path(__file__).resolve().parent.parent / "threads" / "questions.json"
        with mock.patch.object(config, "THREADS_FILE", str(real)):
            self.assertEqual(threads.errors(threads.load()), [])


if __name__ == "__main__":
    unittest.main()
