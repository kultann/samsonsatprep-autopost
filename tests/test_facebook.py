"""Offline tests for Facebook Page Reels (repo variable FB_PAGE). Fakes every API.

python3 -m unittest discover tests
"""
import importlib
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

PAGE_TOKEN = "EAAPAGESECRET123"
EXCHANGED = "EAAEXCHANGEDPAGE456"
SHORT = {
    "id": "2026-10-13_desmos-systems", "publish_at": "2026-10-13T17:00:00-05:00", "type": "short",
    "video": "video.mp4", "platforms": ["instagram", "youtube"],
    "caption": "Stop solving systems by hand.", "hashtags_instagram": ["#SAT", "#Desmos"],
    "youtube": {"title": "Solve SAT Systems in Desmos", "description": "Graph both.", "hashtags": ["#SAT"]},
}


class Resp:
    def __init__(self, data=None, status=200):
        self._d, self.status_code = data or {}, status
        self.headers = {"content-type": "application/json"}
        self.content = b"x"; self.text = json.dumps(self._d)

    def json(self):
        return self._d


class FakeFB:
    """graph.facebook.com + rupload.facebook.com"""
    def __init__(self, me_id="999", fail_upload=0, publish_error=None, system_user=False):
        self.calls, self.me_id, self.fail_upload, self.publish_error = [], me_id, fail_upload, publish_error
        self.system_user = system_user

    def request(self, method, url, timeout=None, data=None, params=None, headers=None):
        self.calls.append((method, url, data if not isinstance(data, bytes) else len(data), params, headers))
        assert PAGE_TOKEN not in url and EXCHANGED not in url, "tokens must never be in a URL"
        auth = headers.get("Authorization") if headers else None
        if self.system_user:      # the secret is a system user token; only /me and the exchange may use it
            if auth == f"OAuth {PAGE_TOKEN}":
                if url.endswith("/me"):
                    return Resp({"id": "555", "name": "autopost"})
                if url.endswith("/999") and "access_token" in (params or {}).get("fields", ""):
                    return Resp({"id": "999", "name": "Samsonsatprep", "access_token": EXCHANGED})
                raise AssertionError(f"system user token used for {url}")
            assert auth == f"OAuth {EXCHANGED}"
            if url.endswith("/me"):
                return Resp({"id": "999", "name": "Samsonsatprep"})
        else:
            assert auth == f"OAuth {PAGE_TOKEN}"
        if url.endswith("/me"):
            return Resp({"id": self.me_id, "name": "Samsonsatprep" if self.me_id == "999" else "Samson Watson"})
        if url.endswith("/999") and self.me_id != "999":   # a person without access to the Page
            return Resp({"error": {"message": "(#10) Permission denied"}}, status=400)
        if url.endswith("/999/video_reels") and data.get("upload_phase") == "start":
            return Resp({"video_id": "FBVID", "upload_url": "https://rupload.facebook.com/video-upload/FBVID"})
        if "rupload.facebook.com" in url:
            if self.fail_upload:
                self.fail_upload -= 1
                return Resp({"error": {"message": f"boom {PAGE_TOKEN}"}}, status=500)
            assert headers["offset"] == "0" and headers["file_size"] == "1000"
            return Resp({"success": True})
        if url.endswith("/999/video_reels") and data.get("upload_phase") == "finish":
            assert data["video_state"] == "PUBLISHED" and data["video_id"] == "FBVID"
            return Resp({"success": True})
        if url.endswith("/999/photos"):
            assert data["published"] == "false"
            self.photos = getattr(self, "photos", []) + [data["url"]]
            if getattr(self, "fail_photo", None) == len(self.photos):
                return Resp({"error": {"message": "bad image"}}, status=400)
            return Resp({"id": f"PH{len(self.photos)}"})
        if url.endswith("/999/feed"):
            return Resp({"id": "999_77"})
        if url.endswith("/FBVID"):
            if self.publish_error:
                return Resp({"status": {"processing_phase": {"status": "error", "error": {"message": self.publish_error}}}})
            return Resp({"status": {"video_status": "ready", "publishing_phase": {"status": "complete"}}})
        raise AssertionError(f"unexpected {method} {url}")


class FacebookTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        d = Path(self.tmp) / "posts" / SHORT["id"]
        d.mkdir(parents=True)
        (d / "post.json").write_text(json.dumps(SHORT))
        (d / "video.mp4").write_bytes(b"\x00" * 1000)
        self.cwd = os.getcwd(); os.chdir(self.tmp)
        self.state_file = Path(self.tmp) / "posted.json"
        self.env = {"PUBLIC_BASE_URL": "https://example.github.io/x", "POSTS_DIR": "posts",
                    "STATE_FILE": str(self.state_file), "DRY_RUN": "0", "FB_PAGE_ID": "999", "FB_PAGE_TOKEN": PAGE_TOKEN,
                    "PRUNE_VIDEOS_AFTER_HOURS": "0"}
        # the reel is already on Instagram and YouTube, so only Facebook can be due
        self.state_file.write_text(json.dumps({SHORT["id"]: {
            "instagram": {"id": "IGREEL", "at": "2026-10-13T22:07:00+00:00"},
            "youtube": {"id": "YTVID", "at": "2026-10-13T22:08:00+00:00"}}}))
        self.now = datetime(2026, 10, 14, 10, 7, tzinfo=timezone.utc)
        mock.patch("time.sleep", lambda s: None).start()

    def tearDown(self):
        mock.patch.stopall(); os.chdir(self.cwd)

    def runner(self, mode, fake):
        mock.patch.dict(os.environ, {**self.env, "FB_PAGE": mode}).start()
        import autopost.config, autopost.facebook, autopost.runner
        for m in (autopost.config, autopost.facebook, autopost.runner):
            importlib.reload(m)
        mock.patch("requests.request", fake.request).start()
        return autopost.runner

    def state(self):
        return json.loads(self.state_file.read_text())

    def test_off_by_default(self):
        fake = FakeFB()
        r = self.runner("0", fake)
        self.assertEqual(r.run(now=self.now), 0)
        self.assertEqual(fake.calls, [])
        self.assertNotIn("facebook", self.state()[SHORT["id"]])

    def test_test_mode_posts_once_with_instagram_caption(self):
        fake = FakeFB()
        r = self.runner("test", fake)
        self.assertEqual(r.run(now=self.now), 0)
        st = self.state()
        self.assertEqual(st[SHORT["id"]]["facebook"]["id"], "FBVID")
        self.assertEqual(st["_facebook"]["test"]["post"], SHORT["id"])
        fin = [c for c in fake.calls if isinstance(c[2], dict) and c[2].get("upload_phase") == "finish"][0]
        self.assertEqual(fin[2]["description"], "Stop solving systems by hand.\n\n#SAT #Desmos")
        n = len(fake.calls)
        r.run(now=self.now)                      # second run: test already done, nothing more is posted
        self.assertEqual(len(fake.calls), n)

    def test_mode_1_does_not_backfill_and_posts_new_reels(self):
        fake = FakeFB()
        r = self.runner("1", fake)
        r.run(now=self.now)                      # first run starts the clock; the old reel stays off Facebook
        self.assertNotIn("facebook", self.state()[SHORT["id"]])
        self.assertIn("since", self.state()["_facebook"])
        st = self.state()                        # a reel that reaches Instagram after FB_PAGE=1 gets posted
        st[SHORT["id"]]["instagram"]["at"] = "2026-10-14T11:00:00+00:00"
        self.state_file.write_text(json.dumps(st))
        r.run(now=datetime(2026, 10, 14, 11, 7, tzinfo=timezone.utc))
        self.assertEqual(self.state()[SHORT["id"]]["facebook"]["id"], "FBVID")

    def test_failure_is_logged_retried_and_never_blocks(self):
        fake = FakeFB(fail_upload=1)
        r = self.runner("test", fake)
        with mock.patch("builtins.print") as pr:
            self.assertEqual(r.run(now=self.now), 0)         # Facebook failing doesn't fail the run
        out = " ".join(str(c.args[0]) for c in pr.call_args_list)
        self.assertIn("FAILED", out); self.assertIn("retrying next run", out)
        self.assertNotIn(PAGE_TOKEN, out)                    # the token never reaches the log
        self.assertNotIn("facebook", self.state()[SHORT["id"]])
        self.assertEqual(self.state()["_facebook"]["tries"][SHORT["id"]], 1)
        r.run(now=self.now)                                  # next run retries and succeeds, once
        self.assertEqual(self.state()[SHORT["id"]]["facebook"]["id"], "FBVID")
        self.assertNotIn(SHORT["id"], self.state()["_facebook"]["tries"])

    def test_processing_error_is_not_recorded_as_posted(self):
        fake = FakeFB(publish_error="Resolution too low")
        r = self.runner("test", fake)
        r.run(now=self.now)
        self.assertNotIn("facebook", self.state()[SHORT["id"]])

    def test_system_user_token_is_exchanged_for_the_page_token(self):
        fake = FakeFB(system_user=True)
        r = self.runner("test", fake)
        with mock.patch("builtins.print") as pr:
            r.run(now=self.now)
        out = " ".join(str(c.args[0]) for c in pr.call_args_list)
        self.assertNotIn(PAGE_TOKEN, out); self.assertNotIn(EXCHANGED, out)
        self.assertEqual(self.state()[SHORT["id"]]["facebook"]["id"], "FBVID")

    def test_refuses_a_personal_token(self):
        fake = FakeFB(me_id="111")                           # /me is a person with no access to the Page
        r = self.runner("test", fake)
        with mock.patch("builtins.print") as pr:
            r.run(now=self.now)
        out = " ".join(str(c.args[0]) for c in pr.call_args_list)
        self.assertIn("can't get Page 999's token", out)
        self.assertFalse([c for c in fake.calls if "video_reels" in c[1]])
        self.assertNotIn("facebook", self.state()[SHORT["id"]])

    def add_carousel(self, ig_at):
        p = {"id": "2026-10-14_slides", "publish_at": "2026-10-14T07:00:00-05:00", "type": "carousel",
             "slides": ["s1.jpg", "s2.jpg", "s3.jpg"], "platforms": ["instagram"], "caption": "send this to a friend"}
        d = Path(self.tmp) / "posts" / p["id"]
        d.mkdir()
        (d / "post.json").write_text(json.dumps(p))
        for s in p["slides"]:
            (d / s).write_bytes(b"x")
        st = self.state()
        st["_facebook"] = {"since": "2026-10-01T00:00:00+00:00", "feed_since": "2026-10-14T00:00:00+00:00"}
        st[SHORT["id"]]["facebook"] = {"id": "old", "at": "2026-10-13T22:09:00+00:00"}
        st[p["id"]] = {"instagram": ig_at}
        self.state_file.write_text(json.dumps(st))
        return p["id"]

    def test_slides_go_to_the_page_as_one_post_in_order_and_once(self):
        pid = self.add_carousel({"id": "IG", "at": "2026-10-14T09:00:00+00:00"})
        fake = FakeFB(system_user=True)
        r = self.runner("1", fake)
        r.run(now=self.now)
        self.assertEqual(self.state()[pid]["facebook"]["id"], "999_77")
        self.assertEqual([u.rsplit("/", 1)[1] for u in fake.photos], ["s1.jpg", "s2.jpg", "s3.jpg"])
        feed = [c[2] for c in fake.calls if c[1].endswith("/999/feed")]
        self.assertEqual(feed, [{"message": "send this to a friend", "attached_media[0]": '{"media_fbid": "PH1"}',
                                 "attached_media[1]": '{"media_fbid": "PH2"}',
                                 "attached_media[2]": '{"media_fbid": "PH3"}'}])
        n = len(fake.calls)
        r.run(now=self.now)
        self.assertEqual(len(fake.calls), n)

    def test_old_and_skipped_slides_stay_off_the_page(self):
        for ig in ({"id": "IG", "at": "2026-10-13T09:00:00+00:00"},
                   {"skipped": "daily feed cap", "on": "2026-10-14T09:00:00+00:00"}):
            with self.subTest(ig=ig):
                pid = self.add_carousel(ig)
                fake = FakeFB()
                self.runner("1", fake).run(now=self.now)
                self.assertEqual(fake.calls, [])
                self.assertNotIn("facebook", self.state()[pid])
                import shutil; shutil.rmtree(Path(self.tmp) / "posts" / pid)

    def test_first_run_after_the_update_does_not_backfill_slides(self):
        pid = self.add_carousel({"id": "IG", "at": "2026-10-14T09:00:00+00:00"})
        st = self.state(); del st["_facebook"]["feed_since"]; self.state_file.write_text(json.dumps(st))
        fake = FakeFB()
        self.runner("1", fake).run(now=self.now)
        self.assertEqual(fake.calls, [])
        self.assertIn("feed_since", self.state()["_facebook"])
        self.assertNotIn("facebook", self.state()[pid])

    def test_failed_slide_upload_publishes_nothing_and_retries(self):
        pid = self.add_carousel({"id": "IG", "at": "2026-10-14T09:00:00+00:00"})
        fake = FakeFB(); fake.fail_photo = 2
        r = self.runner("1", fake)
        self.assertEqual(r.run(now=self.now), 0)
        self.assertFalse([c for c in fake.calls if c[1].endswith("/feed")])
        self.assertEqual(self.state()["_facebook"]["tries"][pid], 1)


if __name__ == "__main__":
    unittest.main()
