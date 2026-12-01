"""Direct YouTube connection (official YouTube Data API v3, free Google Cloud project).

It appears on the Apps page like QuickBooks/Xero (url "builtin://youtube"), signs in with Google OAuth and
uses the same safety rules:
  - reading your channel and videos runs straight away;
  - UPLOAD_VIDEO waits for approval (the CEO or you) unless you set its rule to "Allowed" for full autopilot.

Every upload is marked as AI-made ("altered or synthetic content") unless the agent says otherwise, as YouTube
requires for realistic AI video. Uploads from an unverified Google Cloud project stay private until Google
audits the project; that is Google's rule, not this app's.
"""
from __future__ import annotations

import json
import re
from datetime import datetime

import httpx

API = "https://www.googleapis.com/youtube/v3"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3/videos"
YOUTUBE_DEPTS = ["Marketing", "Executive Leadership"]
PRIVACY = ["private", "unlisted", "public"]


def _obj(props: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props, "required": required or []}


YT_TOOLS = [
    {"name": "GET_CHANNEL", "annotations": {"readOnlyHint": True},
     "description": "Your YouTube channel: name, subscribers, total views and video count.", "input_schema": _obj({})},
    {"name": "LIST_MY_VIDEOS", "annotations": {"readOnlyHint": True},
     "description": "Your latest uploads with title, date, privacy, views and likes. Use it to avoid repeating topics.",
     "input_schema": _obj({"max_results": {"type": "integer", "description": "1-50, default 10"}})},
    {"name": "UPLOAD_VIDEO",
     "description": "Upload an MP4 from this task (file id from list_files, e.g. made with make_video) to the "
                    "YouTube channel. For Shorts use a vertical video under 3 minutes and put #Shorts in the title "
                    "or description. ai_generated must be true for AI-made realistic people/scenes (YouTube rule). "
                    "publish_at (ISO time, e.g. 2026-12-03T15:00:00Z) schedules a private video to go public later.",
     "input_schema": _obj({
         "file_id": {"type": "integer"},
         "title": {"type": "string", "description": "Max 100 characters"},
         "description": {"type": "string", "description": "Max 5000 characters"},
         "tags": {"type": "array", "items": {"type": "string"}},
         "privacy": {"type": "string", "enum": PRIVACY},
         "ai_generated": {"type": "boolean", "description": "Marks the video as altered/synthetic content"},
         "made_for_kids": {"type": "boolean"},
         "category_id": {"type": "string", "description": "27 Education (default), 22 People & Blogs, 28 Science & Tech"},
         "publish_at": {"type": "string", "description": "Optional ISO 8601 time; leave empty to use privacy now"},
     }, ["file_id", "title", "description", "privacy"])},
]


class YouTubeError(Exception):
    pass


def video_body(a: dict) -> dict:
    title = re.sub(r"[<>]", "", str(a.get("title") or "")).strip()[:100]
    if not title:
        raise YouTubeError("Give the video a title.")
    privacy = a.get("privacy") if a.get("privacy") in PRIVACY else "private"
    status = {"privacyStatus": privacy, "selfDeclaredMadeForKids": bool(a.get("made_for_kids", False)),
              "containsSyntheticMedia": bool(a.get("ai_generated", True))}
    publish_at = str(a.get("publish_at") or "").strip()
    if publish_at:
        try:
            datetime.fromisoformat(publish_at.replace("Z", "+00:00"))
        except ValueError:
            raise YouTubeError("publish_at must be an ISO time like 2026-12-03T15:00:00Z")
        status.update(privacyStatus="private", publishAt=publish_at)   # YouTube needs private until then
    tags = [str(t).strip()[:60] for t in (a.get("tags") or []) if str(t).strip()][:30]
    return {"snippet": {"title": title, "description": re.sub(r"[<>]", "", str(a.get("description") or ""))[:5000],
                        "tags": tags, "categoryId": str(a.get("category_id") or "27")},
            "status": status}


async def call(client: httpx.AsyncClient, token: str, tool: str, a: dict, file_data=None) -> httpx.Response:
    """file_data(file_id) -> (name, bytes) for files on the agent's task."""
    hdr = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    if tool == "GET_CHANNEL":
        return await client.get(f"{API}/channels", params={"part": "snippet,statistics", "mine": "true"}, headers=hdr)
    if tool == "LIST_MY_VIDEOS":
        n = max(1, min(50, int(a.get("max_results") or 10)))
        ch = await client.get(f"{API}/channels", params={"part": "contentDetails", "mine": "true"}, headers=hdr)
        if ch.status_code >= 400 or not ch.json().get("items"):
            return ch
        uploads = ch.json()["items"][0]["contentDetails"]["relatedPlaylists"]["uploads"]
        pl = await client.get(f"{API}/playlistItems", params={"part": "contentDetails", "playlistId": uploads,
                                                              "maxResults": n}, headers=hdr)
        if pl.status_code >= 400:
            return pl
        ids = ",".join(i["contentDetails"]["videoId"] for i in pl.json().get("items", []))
        if not ids:
            return httpx.Response(200, json={"items": []})
        return await client.get(f"{API}/videos", params={"part": "snippet,status,statistics", "id": ids,
                                                         "fields": "items(id,snippet(title,publishedAt),"
                                                                   "status(privacyStatus),statistics)"}, headers=hdr)
    if tool == "UPLOAD_VIDEO":
        if file_data is None:
            raise YouTubeError("No task files are available for this upload.")
        name, data = file_data(a.get("file_id"))
        if not name.lower().endswith((".mp4", ".mov", ".webm")):
            raise YouTubeError(f"'{name}' is not a video. Make one with make_video first.")
        body = video_body(a)
        start = await client.post(UPLOAD, params={"uploadType": "resumable", "part": "snippet,status"},
                                  headers={**hdr, "Content-Type": "application/json; charset=UTF-8",
                                           "X-Upload-Content-Type": "video/*",
                                           "X-Upload-Content-Length": str(len(data))},
                                  content=json.dumps(body))
        if start.status_code >= 400 or not start.headers.get("location"):
            return start
        r = await client.put(start.headers["location"], content=data,
                             headers={"Authorization": f"Bearer {token}", "Content-Type": "video/*"}, timeout=900)
        if r.status_code < 400:
            v = r.json()
            return httpx.Response(200, json={"uploaded": True, "video_id": v.get("id"),
                                             "url": f"https://youtu.be/{v.get('id')}",
                                             "privacy": (v.get("status") or {}).get("privacyStatus"),
                                             "publish_at": (v.get("status") or {}).get("publishAt"),
                                             "note": "Google keeps API uploads private until the Cloud project "
                                                     "passes its audit, even if public was asked."})
        return r
    raise YouTubeError(f"Unknown YouTube tool {tool}")
