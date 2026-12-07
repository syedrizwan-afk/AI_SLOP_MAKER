import os
import json
import logging
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
PROJECTS_DIR = BASE_DIR / "Documentary_Projects"
PROFILES_DIR = BASE_DIR / "browser_profiles"
CONFIG_FILE = BASE_DIR / "storage" / "app_settings.json"

DEFAULT_SETTINGS = {
    "openai_api_key": "",
    "search_provider_api_key": "",
    "google_api_key": "",
    "default_language": "Hindi",
    "default_duration": "3-5 minutes",
    "default_aspect_ratio": "9:16",
    "default_style": "Historical documentary",
    "default_platform": "Facebook",
    "output_folder": str(PROJECTS_DIR),
    "use_chatgpt_web": True,
    "use_gemini_web": True,
    "headless_browser": False,
    "notification_sound": True,
    "gemini_daily_video_limit": 10
}

def load_settings():
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                merged = DEFAULT_SETTINGS.copy()
                merged.update(data)
                return merged
        except Exception as e:
            logging.error(f"Error loading settings: {e}")
    return DEFAULT_SETTINGS.copy()

def save_settings(new_settings):
    if not isinstance(new_settings, dict):
        raise ValueError("Settings must be provided as a JSON object.")
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    settings = DEFAULT_SETTINGS.copy()
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                existing = json.load(f)
            if isinstance(existing, dict):
                settings.update(existing)
        except (OSError, json.JSONDecodeError):
            pass
    settings.update(new_settings)
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=2, ensure_ascii=False)
    return settings
