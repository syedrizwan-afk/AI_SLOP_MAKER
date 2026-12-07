"""
gemini_text_planner.py
======================
Uses the user's persistent Google Gemini web session (via CDP Chrome on port 9222,
zero paid API keys required) to research a documentary topic and produce the
structured JSON production package: research, narration script, scene-by-scene
storyboard with detailed Gemini video prompts, and Facebook metadata.
"""

import json
import re
import time
from pathlib import Path
from typing import Callable, Optional

from core.config import PROFILES_DIR
from services.gemini_browser import DEBUG_PORT, ensure_gemini_browser, place_gemini_on_smaller_display
from services.gemini_dispatcher import _capture_preview, acquire_profile_lock, release_profile_lock


SCENE_COUNT_BY_DURATION = {
    "1-3 minutes": "6 to 7",
    "3-5 minutes": "8 to 9",
    "5-10 minutes": "12 to 14",
}


def _condense_topic(idea: str) -> str:
    """Trim redundant workflow directives from pasted multi-page prompts."""
    lines = []
    skip_section = False
    for raw_line in (idea or "").splitlines():
        stripped = raw_line.strip()
        upper = stripped.upper()
        if upper.startswith("## APPROVAL WORKFLOW") or upper.startswith("## FINAL DELIVERABLES"):
            skip_section = True
            continue
        if skip_section and stripped.startswith("## "):
            skip_section = False
        if not skip_section and stripped:
            lines.append(stripped)
    condensed = "\n".join(lines).strip() or (idea or "").strip()
    if len(condensed) > 2200:
        condensed = condensed[:2200].rsplit("\n", 1)[0]
    return condensed


def build_planning_prompt(
    idea: str,
    language: str = "Hindi",
    duration: str = "3-5 minutes",
    aspect_ratio: str = "9:16",
    style: str = "Historical documentary",
) -> str:
    scene_range = SCENE_COUNT_BY_DURATION.get(duration, "7 to 9")
    topic_brief = _condense_topic(idea)
    return f"""Create a complete {style} plan in valid JSON ONLY for this topic:
{topic_brief}

Settings:
- Narration language: {language} (natural storytelling tone)
- Target duration: {duration} ({scene_range} scenes)
- Video aspect ratio: {aspect_ratio}

Rules:
1. Each scene narration must be 1 to 2 natural sentences in {language} (~18-28 words, ~8-10 seconds when spoken).
2. Each scene gemini_prompt must be written in clear English describing the visual shot, period details, lighting, camera movement, "{aspect_ratio} aspect ratio", and NO text or subtitles in the video.
3. Return ONLY a single valid JSON object (no commentary outside JSON) with this exact structure:
{{
  "research": {{
    "summary": "Concise factual overview of the topic...",
    "key_facts": [
      {{"fact": "...", "source_title": "Institutional or archive name", "source_url": "https://...", "verification_status": "Needs review"}}
    ],
    "conflicting_information": [],
    "historical_context": "..."
  }},
  "script": {{
    "hindi_script": "Full combined narration across all scenes...",
    "english_script": "English translation summary...",
    "hook": "Opening hook line...",
    "conclusion": "Closing reflection line..."
  }},
  "storyboard": [
    {{
      "scene_number": 1,
      "on_screen_text": "Short scene title",
      "narration": "1-2 sentences in {language}...",
      "visual_description": "Visual overview...",
      "gemini_prompt": "Cinematic documentary shot, ..., {aspect_ratio} aspect ratio, photorealistic, no text overlays",
      "camera_movement": "Slow tracking shot",
      "sound_effects": "Natural ambient audio",
      "background_music": "Subtle documentary score"
    }}
  ],
  "facebook_package": {{
    "title": "High-retention, positive, SEO-friendly video title...",
    "seo_description": "Positive, uplifting, SEO-optimized Facebook Page video description with an engaging hook, story summary, inspiring takeaway, natural search keywords, and friendly call-to-action...",
    "seo_keywords": "comma-separated searchable Facebook keywords",
    "caption": "Ready-to-paste Facebook post caption...",
    "hashtags": "#Documentary #History #Inspiration",
    "pinned_comment": "Positive question inviting viewers to share their thoughts...",
    "thumbnail_text": "...",
    "thumbnail_prompt": "..."
  }}
}}"""


def _extract_json_object(raw_text: str) -> dict:
    """Extract and parse the first valid JSON object from Gemini's response text."""
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("Gemini returned an empty response.")

    fenced_blocks = re.findall(r"```(?:json)?\s*([\s\S]*?)```", text, flags=re.IGNORECASE)
    candidates = list(fenced_blocks) + [text]

    for candidate in candidates:
        candidate = candidate.strip()
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict) and "storyboard" in parsed:
                return parsed
        except json.JSONDecodeError:
            pass

        start = candidate.find("{")
        end = candidate.rfind("}")
        if start != -1 and end > start:
            snippet = candidate[start : end + 1]
            try:
                parsed = json.loads(snippet)
                if isinstance(parsed, dict) and "storyboard" in parsed:
                    return parsed
            except json.JSONDecodeError:
                pass

    raise ValueError(f"Could not parse valid JSON documentary plan from Gemini's response: {text[:180]}")


def _ensure_reliable_gemini_model(page):
    """Switch off 'Neon' if active because 4 Neon currently throws transient Gemini web errors."""
    try:
        mode_btn = page.locator("button[aria-label*='Open mode picker']").first
        if mode_btn.count() == 0 or not mode_btn.is_visible(timeout=2000):
            return
        current_label = (mode_btn.inner_text() or "").strip().lower()
        if "neon" in current_label:
            mode_btn.click()
            page.wait_for_timeout(600)
            for target in ("Everyday help", "Hydrogen", "Auto"):
                opt = page.locator(f"text='{target}'").first
                if opt.count() > 0 and opt.is_visible(timeout=1000):
                    opt.click()
                    page.wait_for_timeout(600)
                    return
            page.keyboard.press("Escape")
    except Exception:
        pass


class GeminiTextPlanner:
    """Runs documentary research & storyboard planning via Gemini Web chat."""

    def __init__(self, profile_dir: Optional[Path] = None):
        self.profile_dir = Path(profile_dir or (Path(PROFILES_DIR) / "gemini_profile"))

    def generate_plan(
        self,
        idea: str,
        language: str = "Hindi",
        duration: str = "3-5 minutes",
        aspect_ratio: str = "9:16",
        style: str = "Historical documentary",
        status_callback: Optional[Callable[[str, str], None]] = None,
        preview_dir: Optional[Path] = None,
    ) -> dict:
        from playwright.sync_api import sync_playwright

        def notify(status: str, message: str):
            if status_callback:
                status_callback(status, message)

        prompt = build_planning_prompt(idea, language, duration, aspect_ratio, style)
        lock_state = {"status": "queued", "message": "Waiting for Gemini browser profile..."}
        lock_path = acquire_profile_lock(self.profile_dir, lock_state)

        try:
            with sync_playwright() as p:
                notify("researching", "Opening Gemini to research topic, write script, and plan scenes...")
                ensure_gemini_browser(self.profile_dir)
                place_gemini_on_smaller_display()
                browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{DEBUG_PORT}", timeout=30000)
                if not browser.contexts:
                    raise RuntimeError("Gemini Chrome has no available browser context.")
                ctx = browser.contexts[0]
                page = next((c for c in ctx.pages if "gemini.google.com" in c.url), None)
                if page is None:
                    page = ctx.pages[0] if ctx.pages else ctx.new_page()

                last_error = None
                for attempt in range(3):
                    page.goto("https://gemini.google.com/app", wait_until="domcontentloaded", timeout=60000)
                    inp_ready = page.locator("rich-textarea div[contenteditable='true'], div[contenteditable='true']").first
                    try:
                        inp_ready.wait_for(state="visible", timeout=20000)
                    except Exception:
                        pass
                    page.wait_for_timeout(1500)

                    def login_required() -> bool:
                        if "accounts.google.com" in page.url or "signin" in page.url.lower():
                            return True
                        for selector in ("a:has-text('Sign in')", "button:has-text('Sign in')", "[aria-label='Sign in']"):
                            try:
                                if page.locator(selector).first.is_visible(timeout=500):
                                    return True
                            except Exception:
                                pass
                        return False

                    if login_required():
                        notify(
                            "waiting_for_login",
                            "Permission / Sign-In Needed: Please sign in to your Google account in the open Gemini Chrome window; automation will resume automatically.",
                        )
                        deadline = time.time() + 10 * 60
                        while time.time() < deadline and login_required():
                            page.wait_for_timeout(2000)
                        if login_required():
                            raise RuntimeError("Gemini sign-in was not completed within 10 minutes.")

                    _ensure_reliable_gemini_model(page)

                    notify("researching", "Sending documentary planning prompt to Gemini...")

                    input_selectors = [
                        "rich-textarea div[contenteditable='true']",
                        "div[contenteditable='true']",
                        "rich-textarea",
                        "textarea",
                        ".ql-editor",
                    ]
                    inp = None
                    for sel in input_selectors:
                        try:
                            loc = page.locator(sel).first
                            if loc.is_visible(timeout=3000):
                                inp = loc
                                break
                        except Exception:
                            pass
                    if inp is None:
                        raise RuntimeError("Could not find the Gemini prompt input box.")

                    response_selectors = (
                        "model-response message-content",
                        "message-content",
                        ".model-response-text",
                        "model-response",
                    )
                    initial_count = 0
                    for rsel in response_selectors:
                        cnt = page.locator(rsel).count()
                        if cnt > 0:
                            initial_count = cnt
                            break

                    inp.wait_for(state="visible", timeout=5000)
                    try:
                        page.keyboard.press("Escape")
                        page.wait_for_timeout(200)
                    except Exception:
                        pass
                    try:
                        inp.click(timeout=4000)
                    except Exception:
                        inp.click(force=True)
                    page.wait_for_timeout(300)
                    page.keyboard.press("Control+a")
                    page.keyboard.press("Delete")
                    page.wait_for_timeout(200)
                    page.keyboard.insert_text(prompt)
                    page.wait_for_timeout(600)

                    sent = False
                    for ssel in (
                        "button[aria-label='Send message']",
                        "button[aria-label='Submit']",
                        "button.send-button",
                        "button[jsname='Qxaajb']",
                    ):
                        try:
                            sb = page.locator(ssel).first
                            if sb.is_visible(timeout=1500) and sb.is_enabled(timeout=1500):
                                sb.click()
                                sent = True
                                break
                        except Exception:
                            pass
                    if not sent:
                        page.keyboard.press("Enter")

                    if preview_dir:
                        page.wait_for_timeout(1200)
                        _capture_preview(page, Path(preview_dir))

                    notify("researching", "Gemini is writing research, script, and scene storyboard...")

                    wait_deadline = time.time() + 180
                    last_text = ""
                    stable_ticks = 0
                    chosen_selector = None

                    while time.time() < wait_deadline:
                        for rsel in response_selectors:
                            loc = page.locator(rsel)
                            cnt = loc.count()
                            if cnt > initial_count or (initial_count == 0 and cnt > 0):
                                chosen_selector = rsel
                                break

                        if chosen_selector:
                            current_text = page.locator(chosen_selector).last.inner_text().strip()
                            stop_visible = False
                            for stop_sel in ("button[aria-label*='Stop']", "button:has-text('Stop generating')"):
                                try:
                                    if page.locator(stop_sel).first.is_visible(timeout=300):
                                        stop_visible = True
                                        break
                                except Exception:
                                    pass

                            if current_text and not stop_visible and current_text == last_text:
                                stable_ticks += 1
                                if stable_ticks >= 2:
                                    break
                            else:
                                stable_ticks = 0
                                last_text = current_text

                        time.sleep(2)

                    if not last_text:
                        last_error = RuntimeError("Timed out waiting for Gemini's research & script response.")
                        continue

                    try:
                        plan = _extract_json_object(last_text)
                        return _normalize_plan(plan, idea)
                    except ValueError as e:
                        last_error = e
                        if attempt < 2:
                            notify("researching", "Retrying research plan in a fresh Gemini chat...")
                            continue
                raise last_error
        finally:
            release_profile_lock(lock_path)


def _normalize_plan(plan: dict, idea: str) -> dict:
    research = plan.get("research") if isinstance(plan.get("research"), dict) else {}
    if not research.get("summary") and plan.get("research_summary"):
        research["summary"] = plan.get("research_summary")
    research.setdefault("summary", f"Historical documentary research for: {idea}")
    research.setdefault("key_facts", [])
    research.setdefault("conflicting_information", [])
    research.setdefault("historical_context", "")

    if not research.get("sources") and isinstance(research.get("key_facts"), list):
        research["sources"] = [
            {
                "title": item.get("source_title") or item.get("fact", "Reference"),
                "source_url": item.get("source_url", ""),
                "verification_status": item.get("verification_status", "Needs review"),
            }
            for item in research["key_facts"]
            if isinstance(item, dict)
        ]

    storyboard = plan.get("storyboard") if isinstance(plan.get("storyboard"), list) else []
    normalized_scenes = []
    for idx, sc in enumerate(storyboard, start=1):
        if not isinstance(sc, dict):
            continue
        start_sec = (idx - 1) * 10
        end_sec = idx * 10
        normalized_scenes.append({
            "scene_number": int(sc.get("scene_number") or idx),
            "start_time": sc.get("start_time") or f"{start_sec // 60:02d}:{start_sec % 60:02d}",
            "end_time": sc.get("end_time") or f"{end_sec // 60:02d}:{end_sec % 60:02d}",
            "narration": (sc.get("narration") or "").strip(),
            "visual_description": sc.get("visual_description", ""),
            "suggested_asset": sc.get("suggested_asset", ""),
            "gemini_prompt": (sc.get("gemini_prompt") or sc.get("visual_description") or idea).strip(),
            "camera_movement": sc.get("camera_movement", "Slow cinematic pan"),
            "on_screen_text": sc.get("on_screen_text", f"Scene {idx}"),
            "sound_effects": sc.get("sound_effects", ""),
            "background_music": sc.get("background_music", ""),
            "transition": sc.get("transition", "Dissolve"),
        })

    if not normalized_scenes:
        raise ValueError("Documentary plan returned zero storyboard scenes.")

    script = plan.get("script") if isinstance(plan.get("script"), dict) else {}
    if not script.get("hindi_script") and plan.get("hindi_script"):
        script["hindi_script"] = plan.get("hindi_script")
    if not script.get("hindi_script"):
        script["hindi_script"] = "\n\n".join(s["narration"] for s in normalized_scenes if s["narration"])
    script.setdefault("english_script", "")
    script.setdefault("hook", normalized_scenes[0]["narration"])
    script.setdefault("conclusion", normalized_scenes[-1]["narration"])

    fb = plan.get("facebook_package") if isinstance(plan.get("facebook_package"), dict) else {}
    fb.setdefault("title", plan.get("facebook_title") or idea[:80])
    fb.setdefault("caption", plan.get("facebook_caption") or script["hindi_script"][:400])
    fb.setdefault("hashtags", plan.get("hashtags") or "#Documentary #History")
    fb.setdefault("seo_keywords", plan.get("seo_keywords") or "")
    fb.setdefault("seo_description", plan.get("seo_description") or "")
    fb.setdefault("pinned_comment", "")
    fb.setdefault("thumbnail_text", "")
    fb.setdefault("thumbnail_prompt", "")
    fb = ensure_positive_seo_facebook({"title": fb["title"], "language": "Hindi", "script": script, "storyboard": normalized_scenes, "facebook_package": fb})

    return {
        "research": research,
        "script": script,
        "storyboard": normalized_scenes,
        "subtitles_srt": plan.get("subtitles_srt", ""),
        "facebook_package": fb,
    }


def ensure_positive_seo_facebook(project: dict) -> dict:
    """Build or enrich a positive, SEO-optimized Facebook Page video description."""
    fb = dict(project.get("facebook_package") or {})
    script = project.get("script") or {}
    storyboard = [s for s in (project.get("storyboard") or []) if isinstance(s, dict)]

    title = (fb.get("title") or project.get("title") or "Documentary Story").strip()
    hook = (script.get("hook") or (storyboard[0].get("narration") if storyboard else "") or "").strip()
    conclusion = (script.get("conclusion") or (storyboard[-1].get("narration") if storyboard else "") or "").strip()
    hashtags = (fb.get("hashtags") or "#Documentary #IndianHeritage #Inspiration #Storytelling").strip()

    if not fb.get("seo_keywords"):
        scene_topics = [s.get("on_screen_text", "").strip() for s in storyboard[:5] if s.get("on_screen_text")]
        base_kw = [title[:50], "Hindi Documentary", "Historical Story", "Cultural Heritage", "Inspiring Documentary"]
        fb["seo_keywords"] = ", ".join(dict.fromkeys([k for k in scene_topics + base_kw if k]))

    if not fb.get("seo_description"):
        highlights = "\n".join(
            f"✨ {s.get('on_screen_text')}" for s in storyboard[:6] if s.get("on_screen_text")
        )
        parts = [
            f"🌟 {title}",
            "",
            hook if hook else "",
            "",
            highlights if highlights else "",
            "",
            conclusion if conclusion else "यह कहानी हमें अपने इतिहास, मेहनत और जड़ों से जुड़ने की प्रेरणा देती है।",
            "",
            "💬 अपनी राय और अपने परिवार की यादें कमेंट में जरूर साझा करें! वीडियो पसंद आए तो लाइक, शेयर और पेज को फॉलो करें।",
            "",
            f"🔍 Topics: {fb['seo_keywords']}",
            hashtags,
        ]
        fb["seo_description"] = "\n".join(p for p in parts if p is not None).strip()

    if not fb.get("caption"):
        fb["caption"] = fb["seo_description"]

    return fb
