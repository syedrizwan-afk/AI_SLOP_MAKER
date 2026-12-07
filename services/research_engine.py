import os
import json
import urllib.request
import urllib.parse
from core.config import load_settings

class ResearchEngine:
    """
    Builds a documentary research package through the configured OpenAI API.
    Returned claims and citations still need a human source check.
    """
    def __init__(self):
        self.settings = load_settings()

    def generate_research_package(
        self,
        idea: str,
        language: str = "Hindi",
        duration: str = "3-5 minutes",
        style: str = "Historical documentary",
        aspect_ratio: str = "9:16",
        status_callback=None,
        preview_dir=None,
    ):
        # Settings can be changed while the server is running, so do not keep a
        # stale API key captured at module import time.
        self.settings = load_settings()
        api_key = self.settings.get("openai_api_key", "").strip()
        if not api_key:
            from services.gemini_text_planner import GeminiTextPlanner
            return GeminiTextPlanner().generate_plan(
                idea=idea,
                language=language,
                duration=duration,
                aspect_ratio=aspect_ratio,
                style=style,
                status_callback=status_callback,
                preview_dir=preview_dir,
            )
        
        prompt = f"""
You are a senior documentary researcher, historian, and director.
Research and produce an authoritative, engaging documentary plan for:
TOPIC: {idea}
LANGUAGE: {language}
TARGET DURATION: {duration}
STYLE: {style}

IMPORTANT RESEARCH AND FACTUAL RULES:
- Identify key historical facts verified by historical records, archives, or reputable institutions.
- Provide real source titles and realistic/direct URLs (archives, universities, Wikimedia, government records).
- Distinguish verified facts from uncertain claims or folklore.
- Point out any conflicting historical perspectives.
- Avoid fabricated quotes, false numbers, or artificial sensationalism.

IMPORTANT SCRIPT AND STORYBOARD RULES:
- Write an engaging, natural storytelling script in {language} (using natural conversational tone, not stiff textbook language).
- Divide into 6 to 8 scenes with clear visual descriptions, camera movement, audio cues, and visual prompts for AI video generation (Gemini format).
- Create synchronized SRT subtitles in standard SRT format with proper {language} Unicode text.
- Create a Facebook publishing package (title, retention-focused caption, hashtags, pinned comment, thumbnail text & prompt).

Return ONLY valid JSON matching this schema:
{{
  "research": {{
    "summary": "Detailed research overview...",
    "key_facts": [
      {{"fact": "...", "source_title": "...", "source_url": "...", "verification_status": "Verified | Unconfirmed"}}
    ],
    "conflicting_information": ["..."],
    "historical_context": "..."
  }},
  "script": {{
    "hindi_script": "Full narration text...",
    "english_script": "English translation or guide narration...",
    "hook": "Opening hook...",
    "conclusion": "Final thoughts..."
  }},
  "storyboard": [
    {{
      "scene_number": 1,
      "start_time": "00:00",
      "end_time": "00:25",
      "narration": "Narration snippet for this scene",
      "visual_description": "Historical scene description...",
      "suggested_asset": "Old photograph of bullock carts and mud houses",
      "gemini_prompt": "Cinematic historical documentary footage, 1950s rural India, early morning golden hour, pair of Indian bullocks ploughing fertile black soil, farmer wearing traditional khadi dhoti and turban holding wooden plough, dusty atmospheric mist, wide angle lens, slow panning camera, realistic 8k, authentic period details",
      "camera_movement": "Slow wide pan from left to right",
      "on_screen_text": "ग्रामीण भारत - 1950s",
      "sound_effects": "Wooden plough slicing soil, bullock bells, early morning bird chirps",
      "background_music": "Gentle acoustic flute and sarangi melody",
      "transition": "Dissolve"
    }}
  ],
  "subtitles_srt": "1\\n00:00:00,000 --> 00:00:05,000\\nयह कहानी है हमारे खेतों की...\\n\\n2\\n00:00:05,100 --> 00:00:10,000\\nजब मशीनों का कोई नामोनिशान नहीं था।",
  "facebook_package": {{
    "title": "...",
    "caption": "...",
    "hashtags": "#History #IndianAgriculture #VillageLife #Documentary",
    "pinned_comment": "...",
    "thumbnail_text": "...",
    "thumbnail_prompt": "...",
    "short_description": "..."
  }}
}}
"""
        try:
            return self._call_openai(api_key, prompt)
        except Exception as e:
            raise RuntimeError(f"Research generation failed: {e}") from e

    def _call_openai(self, api_key: str, prompt: str):
        url = "https://api.openai.com/v1/chat/completions"
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}"
        }
        body = {
            "model": "gpt-4o",
            "messages": [
                {"role": "system", "content": "You are a specialized AI documentary automation engine that generates strict JSON output."},
                {"role": "user", "content": prompt}
            ],
            "response_format": {"type": "json_object"},
            "temperature": 0.7
        }
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=90) as response:
            res_data = json.loads(response.read().decode("utf-8"))
            content = res_data["choices"][0]["message"]["content"]
            return json.loads(content)
