"""定时采集、模型任务和面板数据。各来源独立失败，保留上次成功的快照。"""

import asyncio
import logging
import sys
from contextlib import suppress

import httpx
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from . import intelligence, sources
from .storage import Store, now

LOG = logging.getLogger(__name__)
LABELS = {
    "hint": "重置暗示",
    "announced": "重置预告",
    "scheduled": "时间已定",
    "completed": "重置公告",
    "banked": "重置卡",
    "cancelled": "延期或取消",
}


def describe(exc):
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return "请求超时"
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    if isinstance(exc, httpx.RequestError):
        return "网络连接失败"
    if isinstance(exc, FileNotFoundError):
        return "找不到本机命令"
    if isinstance(exc, RuntimeError):
        return str(exc)[:80]
    return "数据格式异常"


async def notify(title, message):
    # 始终按参数传入文本，避免帖子内容成为脚本的一部分。
    script = "on run argv\n display notification (item 2 of argv) with title (item 1 of argv)\nend run"
    proc = await asyncio.create_subprocess_exec(
        "/usr/bin/osascript", "-e", script, title, message, stderr=asyncio.subprocess.DEVNULL
    )
    if await proc.wait():
        raise RuntimeError("通知失败")


def overview(events, posts, clock):
    """只统计确认记录。预告倒计时结束时等待新证据，不自动晋级。"""
    history = [row for row in events if row["state"] == "confirmed" and row["at"]]
    seen = {row["post_id"] for row in history if row["post_id"]}
    latest = max((row["at"] for row in history if row["kind"] == "completed"), default=0)
    signals = []
    for row in events:
        if row["state"] == "announced" and row["kind"] == "completed" and row["published"]:
            signals.append(
                {
                    "at": row["published"],
                    "expected": row["expected"],
                    "id": row["post_id"],
                    "kind": "scheduled" if row["expected"] else "announced",
                    "summary": row["window"] or "已发布预告，等待具体时间",
                    "verified": False,
                }
            )
    for row in posts:
        ai = row["analysis"]
        if not ai or ai["kind"] == "other":
            continue
        if ai["kind"] in ("completed", "banked"):
            # 已收录的历史以核对后的事件为准，防止重复算入同一轮的多条回复。
            if (
                row["verified"]
                and row["id"] not in seen
                and row["at"] > latest
                and not any(e["kind"] == ai["kind"] and abs(e["at"] - row["at"]) < 1800 for e in history)
            ):
                history.append(
                    {
                        "id": row["id"],
                        "post_id": row["id"],
                        "url": sources.BASE + row["id"],
                        "kind": ai["kind"],
                        "at": row["at"],
                        "inferred": True,
                    }
                )
            continue
        signals.append(dict(**ai, at=row["at"], id=row["id"], verified=bool(row["verified"])))
    history.sort(key=lambda e: e["at"], reverse=True)
    last = next((e for e in history if e["kind"] == "completed"), None)
    cutoff = last["at"] if last else 0
    active = [
        s
        for s in signals
        if s["at"] > cutoff
        and s["id"] not in seen
        and ((s["expected"] or s["at"]) >= clock - (86400 if s["expected"] else 3 * 86400))
    ]
    # 同一帖子有模型解读时优先采用；后续泛泛暗示不覆盖已确定时间。
    active.sort(key=lambda s: (s["at"], s["verified"]), reverse=True)
    upcoming = next((s for s in active if s["kind"] != "hint"), active[0] if active else None)
    return {"history": history, "latest": last, "upcoming": upcoming}


class Monitor:
    def __init__(self, store: Store):
        self.store = store
        self.client = httpx.AsyncClient(headers={"User-Agent": "CodexResetMonitor/0.1"}, timeout=12)
        self.scheduler = AsyncIOScheduler()
        self.worker = None
        self.model_worker = None
        self.health = store.get("health", {})

    def status(self, name, error=None, **details):
        state = self.health.setdefault(name, {})
        state.update(at=now(), error=error)
        if not error:
            state.update(ok=now(), **details)
        else:
            LOG.warning("%s: %s", name, error)
        self.store.put("health", self.health)

    def schedule(self):
        self.scheduler.add_job(
            self.tick,
            "interval",
            seconds=self.store.settings.interval,
            replace_existing=True,
            id="poll",
            coalesce=True,
            misfire_grace_time=None,
        )

    async def start(self):
        self.schedule()
        self.scheduler.start()
        self.refresh()

    async def close(self):
        self.scheduler.shutdown(wait=False)
        for task in (self.worker, self.model_worker):
            if task and not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
        await self.client.aclose()
        self.store.db.close()

    @staticmethod
    def running(task):
        return task is not None and not task.done()

    async def tick(self):
        self.refresh()

    def refresh(self):
        if not self.running(self.worker):
            self.worker = asyncio.create_task(self.collect())

    def kick_model(self):
        if self.store.settings.provider != "off" and not self.running(self.model_worker):
            self.model_worker = asyncio.create_task(self.classify())

    async def collect(self):
        settings = self.store.settings
        jobs = {"feed": sources.timeline(self.client), "history": sources.history(self.client)}
        if settings.x_enabled:
            jobs["x"] = sources.official(
                self.client, settings.x_token, self.store.get("uid"), self.store.get("cursor")
            )
        if settings.quota:
            jobs["quota"] = intelligence.quota()
        results = await asyncio.gather(*jobs.values(), return_exceptions=True)
        found = {}
        previous = self.store.get("last_sync")
        for name, result in zip(jobs, results):
            if isinstance(result, Exception):
                self.status(name, describe(result))
                continue
            if name == "quota":
                # 只提示观测到的增加，不能仅凭余额变化认定为额外重置。
                old = self.store.get("quota", {})
                for window in result["windows"]:
                    prev = next(
                        (w for w in old.get("windows", []) if w["minutes"] == window["minutes"]), None
                    )
                    if prev and prev["used"] > window["used"]:
                        window["increased"] = now()
                    elif prev and prev.get("increased"):
                        window["increased"] = prev["increased"]
                self.store.put("quota", result)
                self.status(name)
            elif name == "history":
                events, data_at = result
                self.store.put("events", events)
                self.status(name, data_at=data_at)
            elif name == "feed":
                rows, data_at, stale = result
                found.update({p["id"]: p for p in rows})
                self.status(name, data_at=data_at, stale=stale)
            else:
                rows, uid, cursor = result
                found.update({p["id"]: p for p in rows})
                self.store.put("uid", uid)
                self.status(name)
        # 首次只分析最近的 12 条，历史从事件源回填，避免无上限调用。
        selected = sorted(found.values(), key=lambda p: p["at"], reverse=True)
        if not previous:
            selected = selected[:12]
        for row in selected:
            if not previous or row["at"] >= self.store.get("first_at", 0):
                self.store.insert(row, bool(previous and row["at"] >= previous - 1800))
        if found:
            if not previous:
                self.store.put("first_at", min(p["at"] for p in selected))
            self.store.put("last_sync", now())
        if "x" in jobs and not self.health["x"].get("error"):
            self.store.put("cursor", cursor)
        # 若时间线出现缺口，补查另一来源中近期的原帖。
        candidates = {r["id"] for r in self.store.posts("verified=0 AND checked<?", (now() - 1800,), 12)}
        for event in self.store.get("events", [])[:5]:
            ident = event["post_id"]
            if (
                ident
                and (event["at"] or event["published"] or 0) > now() - 86400
                and not self.store.posts("id=?", (ident,))
            ):
                candidates.add(ident)
        if candidates:
            sem = asyncio.Semaphore(3)

            async def verify(ident):
                async with sem:
                    try:
                        result = await sources.read_post(self.client, ident)
                        self.store.insert(result, bool(previous and result["at"] >= previous - 1800))
                        return True
                    except (httpx.HTTPError, ValueError, KeyError, TypeError):
                        with self.store.db:
                            self.store.db.execute(
                                "UPDATE posts SET checked=? WHERE id=?", (now(), ident)
                            )
                        return False

            checks = await asyncio.gather(*(verify(i) for i in candidates))
            self.status("oembed", None if all(checks) else f"{checks.count(False)} 条未核验")
        self.store.put("checked", now())
        await self.send_pending()
        self.kick_model()

    async def classify(self):
        settings = self.store.settings
        targets = self.store.posts("analysis IS NULL AND retry<=?", (now(),), 12)
        if not targets:
            return
        ids = {p["id"] for p in targets}
        newest = max(t["at"] for t in targets)
        context = [
            p
            for p in self.store.posts("at <= ?", (newest,), limit=40)
            if p["id"] not in ids and p["at"] >= min(t["at"] for t in targets) - 3 * 86400
        ]
        # 尽量补全被回复或引用的原帖，包括较早的父帖。
        for p in targets:
            if p["parent"] and p["parent"] not in ids:
                context = self.store.posts("id=?", (p["parent"],)) + context
        context = list({p["id"]: p for p in context}.values())[:14]
        try:
            decisions = await intelligence.analyze(self.client, settings, targets, context)
        except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            self.store.retry(ids)
            self.status("model", describe(exc))
            return
        self.status("model", provider=settings.provider)
        for target in targets:
            result = decisions[target["id"]]
            # 推理期间可能已经补全长帖；过时的结论不能覆盖完整正文。
            latest = self.store.posts("id=?", (target["id"],), 1)[0]
            if latest["text"] == target["text"]:
                self.store.done(target["id"], {**result, "provider": settings.provider})
        await self.send_pending()
        # 手动导入可能与正在进行的推理重叠。
        if self.store.posts("analysis IS NULL AND retry<=?", (now(),), 1):
            asyncio.get_running_loop().call_soon(self.kick_model)

    async def send_pending(self):
        # 处理原帖核验晚于模型完成的情况；订阅通知只针对近期新帖。
        for target in self.store.posts("notify=1 AND verified=1 AND analysis IS NOT NULL"):
            result = target["analysis"]
            with self.store.db:
                claimed = self.store.db.execute(
                    "UPDATE posts SET notify=0 WHERE id=? AND notify=1", (target["id"],)
                )
            if (
                claimed.rowcount
                and result["kind"] in LABELS
                and self.store.settings.notifications
                and sys.platform == "darwin"
                and target["at"] > now() - 6 * 3600
            ):
                try:
                    await notify("Codex · " + LABELS[result["kind"]], result["summary"])
                    self.status("notify")
                except (OSError, RuntimeError):
                    self.status("notify", "系统通知发送失败")

    def snapshot(self):
        rows = self.store.posts()
        data = overview(self.store.get("events", []), rows, now())
        return {
            **data,
            "posts": rows,
            "health": self.health,
            "checked": self.store.get("checked"),
            "quota": self.store.get("quota") if self.store.settings.quota else None,
            "refreshing": self.running(self.worker),
            "analyzing": self.running(self.model_worker),
            "settings": self.store.settings.public(),
        }
