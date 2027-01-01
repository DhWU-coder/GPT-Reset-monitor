"""采集公开帖子。把网页、第三方标注和 X 原文分开处理。"""

import html
import re
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import urlsplit

import httpx

from .storage import now

FEED = "https://codex-reset.com/api/feed"
NEXT = "https://nextreset.org/api/v1/events.json"
HANDLE = "thsottiaux"
BASE = f"https://x.com/{HANDLE}/status/"


def timestamp(value):
    if not value:
        return None
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise ValueError("缺少时区")
    return int(dt.timestamp())


def post_id(url):
    parts = urlsplit(url.strip())
    match = re.fullmatch(r"/thsottiaux/status/(\d{15,19})/?", parts.path, re.IGNORECASE)
    if (
        parts.scheme != "https"
        or parts.netloc.lower() not in {"x.com", "www.x.com", "twitter.com", "www.twitter.com"}
        or not match
    ):
        raise ValueError("请输入 Tibo 的 X 帖子链接")
    return match[1]


def post_time(ident):
    # 雪花 ID 包含发帖时间，自动核验前即可跳过过期帖子。
    return ((int(ident) >> 22) + 1288834974657) // 1000


def post(ident, text, source, parent=None, verified=False):
    # 保留字符串 ID，避免 JavaScript 对 19 位数字的舍入。
    ident = post_id(BASE + str(ident))
    at = post_time(ident)
    if at > now() + 300 or not isinstance(text, str) or not text.strip():
        raise ValueError("帖子时间或正文异常")
    return {
        "id": ident,
        "at": at,
        "text": text.strip()[:12000],
        "source": source,
        "parent": parent,
        "verified": verified,
    }


class Paragraph(HTMLParser):
    """只读取嵌入块的正文，绝不执行远端 HTML。"""

    def __init__(self):
        super().__init__()
        self.inside = False
        self.text = ""

    def handle_starttag(self, tag, attrs):
        if tag == "p":
            self.inside = True
        if tag == "br" and self.inside:
            self.text += "\n"

    def handle_endtag(self, tag):
        if tag == "p":
            self.inside = False

    def handle_data(self, data):
        if self.inside:
            self.text += data


async def read_post(client: httpx.AsyncClient, ident):
    reply = await client.get(
        "https://publish.x.com/oembed", params={"url": BASE + ident, "omit_script": "true"}
    )
    data = reply.raise_for_status().json()
    if post_id(data["url"]) != ident or data["author_url"].lower().rstrip("/") not in (
        f"https://x.com/{HANDLE}",
        f"https://twitter.com/{HANDLE}",
    ):
        raise ValueError("无法确认发帖人")
    parser = Paragraph()
    parser.feed(data["html"])
    return post(ident, parser.text, "oEmbed", verified=True)


async def timeline(client):
    data = (await client.get(FEED)).raise_for_status().json()
    if data["profile"]["handle"].lower() != HANDLE:
        raise ValueError("来源账号已变更")
    posts = []
    # 报时常常单独出现在上下文中，例如没有 reset 关键词的 5pm PST。
    for item in data["tweets"] + data.get("radar_context", []):
        try:
            if post_id(item["url"]) == str(item["id"]):
                posts.append(post(item["id"], item["text"], "feed", item.get("in_reply_to_tweet_id")))
        except (KeyError, ValueError, TypeError):
            continue
    if not posts:
        raise ValueError("时间线为空")
    return posts, timestamp(data["fetched_at"]), bool(data.get("stale"))


async def history(client):
    data = (await client.get(NEXT)).raise_for_status().json()
    events = []
    for row in data["events"]:
        if row["resetType"] not in ("automatic_global", "banked"):
            continue
        url = row.get("sourceUrl", "")
        try:
            ident = post_id(url)
        except ValueError:
            ident = None
        # 仅允许跳转到可信的原帖或证据页面。
        proof = url if url.startswith("https://nextreset.org/") else "https://nextreset.org/"
        events.append(
            {
                "id": row["eventId"],
                "post_id": ident,
                "url": BASE + ident if ident else proof,
                "kind": "banked" if row["resetType"] == "banked" else "completed",
                "state": row["lifecycle"],
                "at": timestamp(row.get("confirmedAt")),
                "expected": timestamp(row.get("expectedAt")),
                "published": timestamp(row.get("announcementAt") or row.get("lastSupportingEvidenceAt")),
                "window": row.get("targetWindowText"),
                "scope": row.get("affectedPlans") or [],
            }
        )
    if not events:
        raise ValueError("重置记录为空")
    return events, timestamp(data["dataAsOf"])


async def official(client, token, user_id=None, since=None):
    """可选的付费渠道，只排除纯转发。完整翻页成功后才保存游标。"""
    headers = {"Authorization": f"Bearer {token}"}
    if not user_id:
        result = await client.get(f"https://api.x.com/2/users/by/username/{HANDLE}", headers=headers)
        user_id = result.raise_for_status().json()["data"]["id"]
    params = {
        "max_results": 100 if since else 10,
        "exclude": "retweets",
        "post.fields": "author_id,referenced_posts,note_post",
    }
    if since:
        params["since_id"] = since
    posts = []
    while True:
        res = await client.get(
            f"https://api.x.com/2/users/{user_id}/tweets", params=params, headers=headers
        )
        # 兼容仍使用原字段名称的 X API v2 部署。
        if res.status_code == 400 and "post.fields" in params:
            params.pop("post.fields")
            params["tweet.fields"] = "author_id,referenced_tweets,note_tweet"
            continue
        data = res.raise_for_status().json()
        if data.get("errors"):
            raise ValueError("X 接口返回异常")
        for row in data.get("data", []):
            if row["author_id"] == user_id:
                refs = row.get("referenced_posts") or row.get("referenced_tweets", [])
                parent = next((r["id"] for r in refs if r["type"] in ("replied_to", "quoted")), None)
                note = row.get("note_post") or row.get("note_tweet") or {}
                text = note.get("text") or row["text"]
                posts.append(post(row["id"], html.unescape(text), "X API", parent, True))
        token_next = data["meta"].get("next_token")
        if not since or not token_next:
            break
        params["pagination_token"] = token_next
    return posts, user_id, max((p["id"] for p in posts), key=int, default=since)
