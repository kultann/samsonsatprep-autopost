"""One question a day on Threads (@samsonsatprep), from the list in threads/questions.json.

Off unless the repo variable THREADS=1 (test = post one question once, then stop). Needs the secret
THREADS_ACCESS_TOKEN (60 days, renewed every Monday by the refresh-ig-token workflow). See SETUP.md section 10.

A question is {"id", "text"} plus, for an image post, "image" (a file in threads/images, served by GitHub Pages)
and "alt" (what the image says). Every post gets the topic tag THREADS_TOPIC.

The list is a queue: on each Central day, the first run inside THREADS_HOURS posts the next question that
hasn't been posted. There are no dates, so a day without a run just moves the queue back a day.

Publishing: POST /me/threads makes a container, GET /{container} waits for it, POST /me/threads_publish posts it.
If the publish call itself fails without a clear answer, the question is logged as "unsure" and never retried:
a skipped question is better than the same one twice.
"""
import json
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from . import config

CT = ZoneInfo("America/Chicago")
KEY = "threads"


class ThreadsError(RuntimeError):
    pass


class NoAnswer(ThreadsError):
    """A network error or a 5xx: the call may or may not have worked."""


class Unsure(ThreadsError):
    """The publish call got no clear answer, so the post may be live."""


def _scrub(text):
    tok = config.THREADS_ACCESS_TOKEN
    return str(text).replace(tok, "***") if tok else str(text)


def _call(method, path, **params):
    url = f"{config.THREADS_GRAPH}/{path}"
    params["access_token"] = config.THREADS_ACCESS_TOKEN
    kw = {"params": params} if method == "GET" else {"data": params}
    try:
        r = requests.request(method, url, timeout=60, **kw)
        data = r.json()
    except (requests.RequestException, ValueError) as e:
        raise NoAnswer(_scrub(f"{method} {path} failed: {e}")) from None
    if r.status_code >= 500:
        raise NoAnswer(_scrub(f"{method} {path} -> {r.status_code}: {data}"))
    if r.status_code >= 400 or not isinstance(data, dict) or "error" in data:
        raise ThreadsError(_scrub(f"{method} {path} -> {r.status_code}: {data}"))
    return data


def verify():
    """The account behind the token. Raises if it isn't @THREADS_USERNAME."""
    me = _call("GET", "me", fields="id,username")
    if me.get("username") != config.THREADS_USERNAME:
        raise ThreadsError(f"token belongs to @{me.get('username')}, not @{config.THREADS_USERNAME}")
    return me


def publish(q, tries=12, delay=5):
    """Post a question. Returns the new post's id."""
    if q.get("image"):
        media = {"media_type": "IMAGE", "alt_text": q["alt"],
                 "image_url": f"{config.PUBLIC_BASE_URL}/threads/images/{q['image']}"}
    else:
        media = {"media_type": "TEXT"}
    box = _call("POST", "me/threads", text=q["text"], topic_tag=config.THREADS_TOPIC, **media)["id"]
    for _ in range(tries):
        status = _call("GET", box, fields="status,error_message")
        if status.get("status") == "FINISHED":
            break
        if status.get("status") in ("ERROR", "EXPIRED"):
            raise ThreadsError(f"container {status}")
        time.sleep(delay)
    else:
        raise ThreadsError("container never finished processing")
    try:
        return _call("POST", "me/threads_publish", creation_id=box)["id"]
    except (NoAnswer, KeyError) as e:
        raise Unsure(f"publish gave no clear answer: {e}") from None


def refresh_token():
    """Swap the current long-lived token (60 days, at least a day old) for a fresh one."""
    try:
        r = requests.get("https://graph.threads.com/refresh_access_token", timeout=60,
                         params={"grant_type": "th_refresh_token", "access_token": config.THREADS_ACCESS_TOKEN})
        data = r.json()
    except (requests.RequestException, ValueError) as e:
        raise ThreadsError(_scrub(f"token refresh failed: {e}")) from None
    if "access_token" not in data:
        raise ThreadsError(_scrub(f"token refresh failed: {data}"))
    return data["access_token"]


def load():
    path = Path(config.THREADS_FILE)
    return json.loads(path.read_text()) if path.exists() else []


def errors(questions):
    errs, seen = [], set()
    for i, q in enumerate(questions):
        qid, text = q.get("id"), q.get("text", "")
        if not qid or qid in seen:
            errs.append(f"question {i + 1}: missing or repeated id {qid!r}")
        seen.add(qid)
        if not text.strip() or len(text.encode()) > 500:   # Threads' limit is 500; bytes is the strict reading
            errs.append(f"{qid}: text must be 1 to 500 characters")
        if q.get("image"):
            if not (Path(config.THREADS_FILE).parent / "images" / q["image"]).exists():
                errs.append(f"{qid}: threads/images/{q['image']} is missing")
            if not q.get("alt"):
                errs.append(f"{qid}: an image needs alt text")
    return errs


def run(now, state, save, cool, notify=None):
    """Post today's question if it's time. Returns the number of failures (0 or 1)."""
    if config.THREADS not in ("1", "test"):
        return 0
    if not config.THREADS_ACCESS_TOKEN:
        print("Threads: THREADS is on but THREADS_ACCESS_TOKEN isn't set")
        return 1
    questions = load()
    errs = errors(questions)
    if errs:
        print("Threads: fix threads/questions.json: " + "; ".join(errs))
        return 1
    log = state.get(KEY, {})
    local = now.astimezone(CT)
    start, end = config.THREADS_HOURS
    if config.THREADS == "test":
        if log:
            return 0
    elif not start <= local.hour < end:
        return 0
    if any(datetime.fromisoformat(v["at"]).astimezone(CT).date() == local.date() for v in log.values()):
        return 0
    left = [q for q in questions if q["id"] not in log]
    if not left:
        print("Threads: no questions left in threads/questions.json")
        return 0
    pause = cool.get(KEY)
    if pause and datetime.fromisoformat(pause["until"]) > now:
        return 0
    q = left[0]
    if config.DRY_RUN:
        print(f"[dry-run] Threads would post {q['id']}: {q['text']}")
        return 0
    at = now.isoformat(timespec="seconds")
    try:
        verify()
        rec = {"id": publish(q), "at": at}
        print(f"POSTED {q['id']} -> threads ({rec['id']})")
        failed = 0
    except Unsure as e:
        rec, failed = {"unsure": str(e)[:300], "at": at}, 1
        print(f"UNSURE {q['id']} -> threads, won't retry: {e}")
    except (ThreadsError, KeyError) as e:   # nothing was published yet: a later run tries again
        print(f"FAILED {q['id']} -> threads, trying again in an hour: {e}")
        cool[KEY] = {"until": (now + timedelta(hours=1)).isoformat(timespec="seconds"), "reason": str(e)[:200],
                     "since": pause["since"] if pause else at}
        return 0 if pause else 1   # only the first failure of a streak turns the run red
    cool.pop(KEY, None)
    state.setdefault(KEY, {})[q["id"]] = rec
    save(state)
    if notify and len(left) - 1 == 3:
        notify("Threads: 3 questions left", "Ask Claude for the next batch.")
    return failed
