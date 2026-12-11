import json
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional
from core.config import BASE_DIR

QUEUE_FILE = BASE_DIR / "storage" / "prompt_queue.json"
_QUEUE_LOCK = threading.RLock()


class PromptQueueManager:
    """Thread-safe persistent FIFO/reorderable queue of documentary prompts with dub & sub languages."""

    def __init__(self, queue_file: Path = QUEUE_FILE):
        self.queue_file = Path(queue_file)
        self.queue_file.parent.mkdir(parents=True, exist_ok=True)

    def _load(self) -> List[Dict]:
        with _QUEUE_LOCK:
            if not self.queue_file.exists():
                return []
            try:
                data = json.loads(self.queue_file.read_text(encoding="utf-8"))
                return data if isinstance(data, list) else []
            except Exception:
                return []

    def _save(self, items: List[Dict]):
        with _QUEUE_LOCK:
            tmp = self.queue_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.queue_file)

    def list_items(self) -> List[Dict]:
        with _QUEUE_LOCK:
            return self._load()

    def add_item(
        self,
        prompt: str,
        voiceover_language: str = "Hindi",
        subtitle_language: str = "Hindi",
        duration: str = "3-5 minutes",
        aspect_ratio: str = "9:16",
        style: str = "Historical documentary",
    ) -> Dict:
        now = datetime.now().isoformat()
        item = {
            "id": f"q_{uuid.uuid4().hex[:10]}",
            "prompt": (prompt or "").strip(),
            "voiceover_language": voiceover_language or "Hindi",
            "subtitle_language": subtitle_language or voiceover_language or "Hindi",
            "duration": duration or "3-5 minutes",
            "aspect_ratio": aspect_ratio or "9:16",
            "style": style or "Historical documentary",
            "status": "queued",
            "project_id": None,
            "message": "Waiting in queue…",
            "created_at": now,
            "updated_at": now,
        }
        with _QUEUE_LOCK:
            items = self._load()
            items.append(item)
            self._save(items)
        return item

    def update_item(self, item_id: str, **fields) -> Optional[Dict]:
        with _QUEUE_LOCK:
            items = self._load()
            updated = None
            for it in items:
                if it.get("id") == item_id:
                    it.update(fields)
                    it["updated_at"] = datetime.now().isoformat()
                    updated = dict(it)
                    break
            if updated is not None:
                self._save(items)
            return updated

    def remove_item(self, item_id: str) -> bool:
        with _QUEUE_LOCK:
            items = self._load()
            new_items = [it for it in items if not (it.get("id") == item_id and it.get("status") != "running")]
            if len(new_items) == len(items):
                return False
            self._save(new_items)
            return True

    def clear_finished(self) -> int:
        with _QUEUE_LOCK:
            items = self._load()
            kept = [it for it in items if it.get("status") in ("queued", "running")]
            removed = len(items) - len(kept)
            if removed > 0:
                self._save(kept)
            return removed

    def reorder_items(self, ordered_ids: List[str]) -> List[Dict]:
        """Reorder queued/non-running items according to ordered_ids while preserving any unknown items."""
        with _QUEUE_LOCK:
            items = self._load()
            by_id = {it.get("id"): it for it in items}
            reordered = []
            seen = set()
            for qid in ordered_ids:
                if qid in by_id and qid not in seen:
                    reordered.append(by_id[qid])
                    seen.add(qid)
            for it in items:
                if it.get("id") not in seen:
                    reordered.append(it)
            self._save(reordered)
            return reordered

    def next_queued_item(self) -> Optional[Dict]:
        with _QUEUE_LOCK:
            items = self._load()
            for it in items:
                if it.get("status") == "queued":
                    return dict(it)
            return None

    def recover_interrupted_running(self):
        """On server startup, reset any stale 'running' item back to 'queued' if its thread died."""
        with _QUEUE_LOCK:
            items = self._load()
            changed = False
            for it in items:
                if it.get("status") == "running":
                    it["status"] = "queued"
                    it["message"] = "Re-queued after server restart."
                    it["updated_at"] = datetime.now().isoformat()
                    changed = True
            if changed:
                self._save(items)
