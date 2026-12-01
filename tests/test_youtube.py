"""YouTube auto-posting: sign-in, reading, approval-gated uploads, the daily video duty and animated make_video."""
import asyncio
import json
import subprocess
from datetime import datetime, timezone

import httpx
import pytest

from app.db import DB
from app.roster import seed
from app.runtime import Runtime
from app.worker import Scheduler
from test_company import FakeLLM, tu

REDIRECT = "http://localhost:8080/api/oauth/callback"


def _yt_transport(seen: list):
    def handler(req):
        u = str(req.url)
        seen.append((req.method, u, req.content if req.method in ("POST", "PUT") else b"", dict(req.headers)))
        if u.startswith("https://oauth2.googleapis.com/token"):
            return httpx.Response(200, json={"access_token": "AT", "refresh_token": "RT", "expires_in": 3600})
        if "/youtube/v3/channels" in u and "contentDetails" in u:
            return httpx.Response(200, json={"items": [{"contentDetails": {"relatedPlaylists": {"uploads": "UU1"}}}]})
        if "/youtube/v3/channels" in u:
            return httpx.Response(200, json={"items": [{"snippet": {"title": "My Channel"}, "statistics": {}}]})
        if "/youtube/v3/playlistItems" in u:
            return httpx.Response(200, json={"items": [{"contentDetails": {"videoId": "v1"}}]})
        if "/youtube/v3/videos" in u and req.method == "GET":
            return httpx.Response(200, json={"items": [{"id": "v1", "snippet": {"title": "Old tip"}}]})
        if u.startswith("https://www.googleapis.com/upload/youtube/v3/videos") and req.method == "POST":
            return httpx.Response(200, headers={"Location": "https://upload.example/session1"})
        if u == "https://upload.example/session1" and req.method == "PUT":
            return httpx.Response(200, json={"id": "NEW123", "status": {"privacyStatus": "private"}})
        return httpx.Response(404, json={"error": "unexpected " + u})
    return httpx.MockTransport(handler)


def _yt_setup(tmp_path, seen, script=lambda a, m: []):
    from app.accounting import tools_for
    from app.youtube import YOUTUBE_DEPTS
    db = DB(tmp_path / "t.db")
    seed(db)
    db.set_setting("ceo_handles", "false")
    rt = Runtime(db, FakeLLM(script), mcp_transport=_yt_transport(seen))
    cid = rt.conns.create("YouTube", "builtin://youtube", {"client_id": "cid", "client_secret": "cs"})
    rt.conns.store_tools(cid, tools_for("youtube"), first_time=True)
    rt.conns.update(cid, departments=list(YOUTUBE_DEPTS))
    link = rt.accounting.auth_link(rt.conns.get(cid), REDIRECT)
    assert "access_type=offline" in link and "youtube.upload" in link
    state = link.split("state=")[1].split("&")[0]
    asyncio.run(rt.accounting.finish_connect(rt.accounting.conn_for_state(state), "CODE", REDIRECT))
    return db, rt, cid


def test_youtube_read_runs_and_upload_needs_approval(tmp_path):
    seen = []
    db, rt, cid = _yt_setup(tmp_path, seen)
    assert rt.conns.get(cid)["headers"]["tenant_name"] == "My Channel"
    rules = rt.conns.get(cid)["tool_rules"]
    assert rules["LIST_MY_VIDEOS"] == "allowed" and rules["UPLOAD_VIDEO"] == "approval"
    tid = db.create_task(21, "Daily YouTube video", "make and post")
    vid = rt.files.save("tip.mp4", b"FAKEVIDEOBYTES", source="agent", task_id=tid, agent_id=21)
    tools = {t["_tool"]: t["name"] for t in rt.external_tools(db.agent(21)).values()}
    script = iter([
        [tu(tools["LIST_MY_VIDEOS"], max_results=5)],
        [tu(tools["UPLOAD_VIDEO"], file_id=vid["id"], title="3 tax tips #Shorts", description="Tips",
            tags=["tax"], privacy="public", ai_generated=True)],
        [tu("complete_task", summary="posted", deliverable="https://youtu.be/NEW123")],
    ])
    rt.llm = FakeLLM(lambda a, m: next(script))
    asyncio.run(rt.run(tid))
    assert db.task(tid)["status"] == "waiting_approval"
    assert not any("upload" in u for _, u, _, _ in seen)                 # nothing posted before approval
    a = db.one("SELECT * FROM actions WHERE task_id=?", (tid,))
    asyncio.run(rt.approve_action(a["id"]))
    start = next(s for s in seen if s[0] == "POST" and "/upload/youtube/v3/videos" in s[1])
    meta = json.loads(start[2])
    assert meta["status"]["containsSyntheticMedia"] is True and meta["snippet"]["title"] == "3 tax tips #Shorts"
    assert start[3]["x-upload-content-length"] == str(len(b"FAKEVIDEOBYTES"))
    put = next(s for s in seen if s[0] == "PUT")
    assert put[2] == b"FAKEVIDEOBYTES"
    assert db.one("SELECT * FROM actions WHERE id=?", (a["id"],))["status"] == "done"
    assert "youtu.be/NEW123" in db.one("SELECT result FROM actions WHERE id=?", (a["id"],))["result"]
    asyncio.run(rt.run(tid))
    assert db.task(tid)["status"] == "done"


def test_youtube_upload_only_uses_files_on_the_task(tmp_path):
    seen = []
    db, rt, cid = _yt_setup(tmp_path, seen)
    other = db.create_task(21, "Other", "x")
    f = rt.files.save("secret.mp4", b"X", source="owner", task_id=other)
    tid = db.create_task(21, "Mine", "x")
    out, err = asyncio.run(rt.call_external(cid, "UPLOAD_VIDEO", {"file_id": f["id"], "title": "t", "description": "",
                                                                   "privacy": "private"}, tid))
    assert err and "No file" in out
    assert not any(s[0] == "PUT" for s in seen)


def test_video_body_rules():
    from app.youtube import YouTubeError, video_body
    b = video_body({"title": "Hi <b>", "privacy": "public", "publish_at": "2026-12-03T15:00:00Z"})
    assert b["status"]["privacyStatus"] == "private" and b["status"]["publishAt"] == "2026-12-03T15:00:00Z"
    assert b["status"]["containsSyntheticMedia"] is True and b["snippet"]["title"] == "Hi b"
    with pytest.raises(YouTubeError):
        video_body({"title": "  "})
    with pytest.raises(YouTubeError):
        video_body({"title": "x", "publish_at": "tomorrow"})


def test_youtube_alone_does_not_force_claude_for_marketing(tmp_path):
    db, rt, _ = _yt_setup(tmp_path, [])
    assert not rt.touches_client_data(db.create_task(21, "Video", "x"))


def test_daily_youtube_video_duty(tmp_path):
    db, rt, cid = _yt_setup(tmp_path, [])
    db.set_setting("timezone", "Asia/Kolkata")
    db.set_setting("daily_work", "false")
    db.set_setting("autopilot", "true")
    db.set_setting("autopilot_since", datetime(2026, 12, 1, 0, tzinfo=timezone.utc).isoformat())
    db.set_setting("youtube_time", "09:00")                       # 03:30 UTC
    db.set_setting("youtube_topic", "Money tips for freelancers")
    s = Scheduler(db)
    yt = lambda ids: [t for t in ids if db.task(t)["title"] == "Daily YouTube video"]
    at = datetime(2026, 12, 1, 4, tzinfo=timezone.utc)
    assert yt(s.tick(at)) == []                                    # off by default
    db.set_setting("youtube_daily", "true")
    made = yt(s.tick(at))
    assert len(made) == 1 and db.task(made[0])["agent_id"] == 21
    text = db.task(made[0])["instructions"]
    assert "Money tips for freelancers" in text and "#Shorts" in text and "UPLOAD_VIDEO" in text
    assert yt(s.tick(datetime(2026, 12, 1, 9, tzinfo=timezone.utc))) == []          # once a day
    db.x("UPDATE tasks SET status='done' WHERE id=?", (made[0],))
    rt.conns.update(cid, headers={"client_id": "cid", "client_secret": "cs"})        # signed out
    assert yt(s.tick(datetime(2026, 12, 2, 4, tzinfo=timezone.utc))) == []


def test_motion_and_transitions_filters():
    from app.media import motion_expr, xfade_chain
    assert "z='1+0.15*on/119'" in motion_expr("zoom_in", 0, 120)
    assert motion_expr("auto", 1, 120) != motion_expr("auto", 0, 120)
    chain = xfade_chain(3, 4.0, 0.6)
    assert chain.startswith("[0:v][1:v]xfade=transition=fade:duration=0.6:offset=3.400[x1]")
    assert chain.endswith("offset=6.800[v]")


def test_make_video_animates_with_transitions(tmp_path):
    from app.files import FileStore
    from app.media import Media, _duration, find_ffmpeg
    ff = find_ffmpeg()
    if not ff:
        pytest.skip("FFmpeg not installed")
    db = DB(tmp_path / "t.db")
    store = FileStore(db, tmp_path / "files")
    imgs = []
    for n, color in enumerate(["red", "blue", "green"]):
        p = tmp_path / f"i{n}.png"
        subprocess.run([ff, "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"color={color}:s=320x240",
                        "-frames:v", "1", str(p)], check=True)
        imgs.append(store.save(p.name, p.read_bytes(), source="agent"))
    saved = {}
    out = asyncio.run(Media(db, store).call("make_video", {
        "image_file_ids": [f["id"] for f in imgs], "audio_file_id": 0, "subtitles_file_id": 0, "caption": "",
        "format": "landscape", "seconds_per_image": 2, "motion": "auto", "transitions": True, "file_name": "clip"},
        allowed={f["id"]: f for f in imgs}, save=lambda n, d: saved.update({n: d}) or f"Created {n}"))
    assert out == "Created clip.mp4", out
    mp4 = tmp_path / "clip.mp4"
    mp4.write_bytes(saved["clip.mp4"])
    assert _duration(ff, mp4) == pytest.approx(3 * 2 - 2 * 0.6, abs=0.25)
