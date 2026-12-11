"""
quota_tracker.py
================
Tracks Gemini video generations over a rolling 24-hour window so the user
can see how many scenes have been generated recently, an honest estimate of
remaining daily quota, and any limit/capacity messages returned by Gemini.

Note: Gemini Web (gemini.google.com/app) does not expose a live server-side
remaining-video counter in its DOM. Counts are tracked locally from actual
completed generations and observed Gemini limit responses.
"""

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Optional

from core.config import BASE_DIR, PROJECTS_DIR, load_settings

QUOTA_FILE = BASE_DIR / "storage" / "gemini_quota.json"
_QUOTA_LOCK = threading.RLock()
WINDOW_SECONDS = 24 * 3600


class GeminiQuotaTracker:
    def __init__(self, quota_file: Path = QUOTA_FILE):
        self.quota_file = Path(quota_file)
        self.quota_file.parent.mkdir(parents=True, exist_ok=True)
        self._bootstrap_if_missing()

    def _bootstrap_if_missing(self):
        with _QUOTA_LOCK:
            if self.quota_file.exists():
                return
            events = []
            now = time.time()
            proj_root = Path(load_settings().get("output_folder", str(PROJECTS_DIR)))
            if proj_root.exists():
                for clip in proj_root.glob("*/video/scene_*.mp4"):
                    try:
                        st = clip.stat()
                        if st.st_size > 200_000 and (now - st.st_mtime) < WINDOW_SECONDS:
                            m = re.search(r"scene_(\d+)", clip.stem)
                            events.append({
                                "ts": st.st_mtime,
                                "project_id": clip.parent.parent.name,
                                "scene_number": int(m.group(1)) if m else 1,
                                "status": "completed",
                            })
                    except OSError:
                        pass
            events.sort(key=lambda e: e["ts"])
            self._write({"events": events, "last_limit": None})

    def _read(self) -> dict:
        with _QUOTA_LOCK:
            if not self.quota_file.exists():
                return {"events": [], "last_limit": None}
            try:
                with open(self.quota_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if not isinstance(data, dict):
                    return {"events": [], "last_limit": None}
                data.setdefault("events", [])
                data.setdefault("last_limit", None)
                return data
            except (OSError, json.JSONDecodeError):
                return {"events": [], "last_limit": None}

    def _write(self, data: dict):
        with _QUOTA_LOCK:
            self.quota_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.quota_file.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.quota_file)

    def record_generation(self, project_id: str, scene_number: int):
        """Record a successfully generated Gemini scene video."""
        with _QUOTA_LOCK:
            data = self._read()
            now = time.time()
            cutoff = now - WINDOW_SECONDS
            events = [e for e in data.get("events", []) if e.get("ts", 0) >= cutoff]
            events.append({
                "ts": now,
                "project_id": project_id,
                "scene_number": int(scene_number),
                "status": "completed",
            })
            data["events"] = events
            self._write(data)

    def record_limit_event(self, message: str, is_hard_limit: bool = True, reset_at_ts: Optional[float] = None):
        """Record an observed Gemini quota/capacity message (with optional parsed reset timestamp)."""
        with _QUOTA_LOCK:
            data = self._read()
            now = time.time()
            data["last_limit"] = {
                "ts": now,
                "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "message": (message or "")[:240],
                "is_hard_limit": bool(is_hard_limit),
                "reset_at_ts": float(reset_at_ts) if reset_at_ts and reset_at_ts > now else None,
            }
            self._write(data)

    def clear_limit(self):
        """Clear a manually/previously recorded hard limit."""
        with _QUOTA_LOCK:
            data = self._read()
            data["last_limit"] = None
            self._write(data)

    @staticmethod
    def parse_reset_timestamp(text: str, now: Optional[float] = None) -> Optional[float]:
        """Best-effort parse of Gemini reset phrasing like 'in 4 hours', 'in 30 minutes', or 'at 5:30 PM'."""
        if not text:
            return None
        now_ts = now or time.time()
        low = text.lower()
        m_hr = re.search(r"in\s+(\d+)\s*(?:hour|hours|hr|hrs)\b", low)
        m_min = re.search(r"in\s+(\d+)\s*(?:minute|minutes|min|mins)\b", low)
        if m_hr or m_min:
            hrs = int(m_hr.group(1)) if m_hr else 0
            mins = int(m_min.group(1)) if m_min else 0
            delta = hrs * 3600 + mins * 60
            if delta > 0:
                return now_ts + delta
        m_time = re.search(r"(?:at|until)\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", low)
        if m_time:
            hr = int(m_time.group(1)) % 12
            mn = int(m_time.group(2) or 0)
            if m_time.group(3) == "pm":
                hr += 12
            lt = time.localtime(now_ts)
            cand = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, hr, mn, 0, lt.tm_wday, lt.tm_yday, lt.tm_isdst))
            if cand <= now_ts:
                cand += 86400
            return cand
        return None

    def get_summary(self, daily_limit: Optional[int] = None) -> dict:
        with _QUOTA_LOCK:
            settings = load_settings()
            configured_limit = daily_limit if daily_limit is not None else int(settings.get("gemini_daily_video_limit", 10) or 10)
            configured_limit = max(1, configured_limit)

            data = self._read()
            now = time.time()
            cutoff = now - WINDOW_SECONDS
            recent = [e for e in data.get("events", []) if e.get("ts", 0) >= cutoff and e.get("status") == "completed"]
            used = len(recent)

            last_limit = data.get("last_limit")
            limit_hit_recently = False
            limit_reset_sec = 0
            if isinstance(last_limit, dict) and last_limit.get("is_hard_limit"):
                explicit_reset = last_limit.get("reset_at_ts")
                if explicit_reset:
                    if float(explicit_reset) > now:
                        limit_hit_recently = True
                        limit_reset_sec = int(float(explicit_reset) - now)
                elif (now - float(last_limit.get("ts", 0))) < WINDOW_SECONDS:
                    limit_hit_recently = True
                    limit_reset_sec = int(max(0, (float(last_limit.get("ts", 0)) + WINDOW_SECONDS) - now))

            remaining = 0 if limit_hit_recently else max(0, configured_limit - used)
            oldest_ts = min((e["ts"] for e in recent), default=None)
            next_slot_in_sec = int(max(0, (oldest_ts + WINDOW_SECONDS) - now)) if oldest_ts else 0
            reset_in_sec = limit_reset_sec if (limit_hit_recently and limit_reset_sec > 0) else next_slot_in_sec

            return {
                "used_last_24h": used,
                "daily_limit": configured_limit,
                "estimated_remaining": remaining,
                "limit_hit_recently": limit_hit_recently,
                "last_limit": last_limit,
                "next_slot_in_seconds": next_slot_in_sec,
                "reset_in_seconds": reset_in_sec,
                "source_note": "Tracked locally over rolling 24h window (Gemini Web does not expose a live server counter).",
            }
