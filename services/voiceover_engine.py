import asyncio
import logging
import re
import subprocess
import tempfile
from pathlib import Path
from core.config import BASE_DIR

LOCAL_FFMPEG = BASE_DIR / "core" / "ffmpeg.exe"

VOICE_BY_LANGUAGE = {
    "Hindi": "hi-IN-MadhurNeural",
    "Hinglish": "hi-IN-MadhurNeural",
    "English": "en-US-AndrewMultilingualNeural",
    "Arabic": "ar-SA-HamedNeural",
    "Tamil": "ta-IN-ValluvarNeural",
}

VOICE_PROFILES = {
    "Hindi": {
        "voice": "hi-IN-MadhurNeural",
        "rate": "+22%",
        "emphasis_rate": "+12%",
        "pitch": "-2Hz",
        "emphasis_pitch": "+1Hz",
        "sentence_pause_ms": 360,
        "comma": ",",
        "transitions": ("लेकिन", "परंतु", "क्योंकि", "हालांकि", "फिर भी", "और फिर", "अचानक", "दरअसल"),
        "stress_words": ("रहस्य", "रहस्यमयी", "असंभव", "अचानक", "खोज", "इतिहास", "अंतरिक्ष", "पहली बार", "कभी नहीं", "सिर्फ", "आखिरकार"),
    },
    "Hinglish": {
        "voice": "hi-IN-MadhurNeural",
        "rate": "+24%",
        "emphasis_rate": "+14%",
        "pitch": "-1Hz",
        "emphasis_pitch": "+2Hz",
        "sentence_pause_ms": 340,
        "comma": ",",
        "transitions": ("lekin", "magar", "kyunki", "halanki", "aur phir", "achanak", "actually", "however", "but"),
        "stress_words": ("mystery", "rahasya", "impossible", "achanak", "suddenly", "discovery", "khoj", "pehli baar", "kabhi nahi", "secret", "signal"),
    },
    "English": {
        "voice": "en-US-AndrewMultilingualNeural",
        "rate": "+24%",
        "emphasis_rate": "+14%",
        "pitch": "-2Hz",
        "emphasis_pitch": "+1Hz",
        "sentence_pause_ms": 340,
        "comma": ",",
        "transitions": ("however", "but", "because", "although", "meanwhile", "suddenly", "yet", "in fact"),
        "stress_words": ("mystery", "mysterious", "impossible", "suddenly", "discovery", "unknown", "secret", "never", "first", "extraordinary", "signal"),
    },
    "Arabic": {
        "voice": "ar-SA-HamedNeural",
        "rate": "+18%",
        "emphasis_rate": "+10%",
        "pitch": "-2Hz",
        "emphasis_pitch": "+1Hz",
        "sentence_pause_ms": 400,
        "comma": "،",
        "transitions": ("ولكن", "لكن", "لأن", "بينما", "فجأة", "ومع ذلك", "في الواقع"),
        "stress_words": ("لغز", "غريب", "مستحيل", "فجأة", "اكتشاف", "مجهول", "سر", "أبدا", "لأول مرة", "إشارة"),
    },
}

SUBTITLE_FONT_BY_LANGUAGE = {
    "Arabic": "Tahoma",
    "Hindi": "Nirmala UI",
    "English": "Segoe UI",
    "Hinglish": "Segoe UI",
    "Tamil": "Nirmala UI",
}


class VoiceoverEngine:
    """
    Synthesizes natural, emotive neural voiceovers using Microsoft Edge TTS
    and burns/synchronizes voiceover + Unicode subtitles directly onto video.
    """
    def __init__(self):
        if LOCAL_FFMPEG.exists():
            self.ffmpeg_bin = str(LOCAL_FFMPEG)
        else:
            self.ffmpeg_bin = "ffmpeg"
        self.default_voice = "hi-IN-MadhurNeural"

    def voice_for_language(self, language: str = "Hindi") -> str:
        return VOICE_BY_LANGUAGE.get(language, self.default_voice)

    def _split_sentences(self, text: str) -> list:
        """Split narration into natural sentences while preserving decimals/abbreviations."""
        normalized = re.sub(r"\s+", " ", (text or "").strip())
        if not normalized:
            return []
        parts = re.split(r"(?<=[।.!?؟])\s+|\n+", normalized)
        return [p.strip() for p in parts if p and p.strip()]

    def _humanize_sentence(self, sentence: str, language: str = "Hindi") -> str:
        """
        Shape punctuation for human breath pauses between clauses and subtle
        vocal stress on dedicated documentary keywords and numbers.
        """
        prof = VOICE_PROFILES.get(language, VOICE_PROFILES["Hindi"])
        comma = prof["comma"]
        s = re.sub(r"\s+", " ", sentence).strip()

        # Add natural clause breath pause before transition words when unpunctuated
        for trans in prof["transitions"]:
            pattern = rf"(?<![,،.!?;:—\-])\s+({re.escape(trans)}\b)"
            s = re.sub(pattern, rf"{comma} \1", s, flags=re.IGNORECASE)

        # Add subtle micro-pause before dedicated stress words & standalone key numbers
        for word in prof["stress_words"]:
            pattern = rf"(?<![,،.!?;:—\-])\s+({re.escape(word)})"
            s = re.sub(pattern, rf"{comma} \1", s, flags=re.IGNORECASE)

        s = re.sub(r"(?<![,،.!?;:—\-\d])\s+(\d{3,4})\b", rf"{comma} \1", s)
        s = re.sub(r"([,،])\s*([,،])+", r"\1", s)
        return s.strip()

    def _concat_mp3_with_pauses(self, chunk_paths: list, out_path: Path, pause_ms: int) -> bool:
        """Concatenate synthesized sentence MP3s with natural silence gaps between sentences."""
        if len(chunk_paths) == 1:
            chunk_paths[0].replace(out_path)
            return out_path.exists() and out_path.stat().st_size > 0

        silence_path = out_path.parent / f"_silence_{out_path.stem}.mp3"
        pause_sec = max(0.15, pause_ms / 1000.0)
        sil_cmd = [
            self.ffmpeg_bin, "-y",
            "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono",
            "-t", f"{pause_sec:.3f}",
            "-c:a", "libmp3lame", "-b:a", "96k",
            str(silence_path),
        ]
        sil_res = subprocess.run(sil_cmd, capture_output=True, text=True, errors="replace")
        use_silence = sil_res.returncode == 0 and silence_path.exists()

        concat_list = out_path.parent / f"_concat_{out_path.stem}.txt"
        lines = []
        for idx, cp in enumerate(chunk_paths):
            safe_p = str(cp.resolve()).replace("'", "'\\''")
            lines.append(f"file '{safe_p}'")
            if use_silence and idx < len(chunk_paths) - 1:
                safe_s = str(silence_path.resolve()).replace("'", "'\\''")
                lines.append(f"file '{safe_s}'")
        concat_list.write_text("\n".join(lines), encoding="utf-8")

        cmd = [
            self.ffmpeg_bin, "-y",
            "-f", "concat", "-safe", "0",
            "-i", str(concat_list),
            "-c:a", "libmp3lame", "-b:a", "128k",
            str(out_path),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
        concat_list.unlink(missing_ok=True)
        silence_path.unlink(missing_ok=True)
        return res.returncode == 0 and out_path.exists() and out_path.stat().st_size > 0

    def get_media_duration(self, media_path: str) -> float:
        """Return media duration in seconds using ffmpeg stderr output."""
        proc = subprocess.run(
            [self.ffmpeg_bin, "-i", str(media_path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
        )
        m = re.search(r"Duration:\s*(\d{2}):(\d{2}):(\d{2}(?:\.\d+)?)", proc.stderr or "")
        if not m:
            return 0.0
        hrs, mins, secs = int(m.group(1)), int(m.group(2)), float(m.group(3))
        return hrs * 3600 + mins * 60 + secs

    def generate_scene_voiceover(
        self,
        text: str,
        output_audio_path: str,
        voice: str = None,
        language: str = "Hindi",
    ) -> dict:
        """Synthesizes natural, human-paced narration into MP3 audio with sentence pauses & word stress."""
        import edge_tts
        clean_text = (text or "").strip()
        if not clean_text:
            return {"success": False, "error": "Voiceover text is empty."}

        out_p = Path(output_audio_path).resolve()
        out_p.parent.mkdir(parents=True, exist_ok=True)
        prof = VOICE_PROFILES.get(language, VOICE_PROFILES["Hindi"])
        chosen_voice = voice or prof.get("voice") or self.voice_for_language(language)
        sentences = self._split_sentences(clean_text) or [clean_text]

        async def _speak_all():
            chunk_paths = []
            with tempfile.TemporaryDirectory(dir=str(out_p.parent)) as tmp_dir:
                tmp_root = Path(tmp_dir)
                for idx, sent in enumerate(sentences):
                    human_sent = self._humanize_sentence(sent, language)
                    words_count = len(human_sent.split())
                    is_dramatic = words_count <= 6 or human_sent.endswith(("!", "?", "؟"))
                    rate = prof["emphasis_rate"] if is_dramatic else prof["rate"]
                    pitch = prof["emphasis_pitch"] if is_dramatic else prof["pitch"]
                    chunk_file = tmp_root / f"chunk_{idx:03d}.mp3"
                    communicate = edge_tts.Communicate(human_sent, chosen_voice, rate=rate, pitch=pitch)
                    await communicate.save(str(chunk_file))
                    if chunk_file.exists() and chunk_file.stat().st_size > 0:
                        chunk_paths.append(chunk_file)

                if not chunk_paths:
                    return False
                if len(chunk_paths) == 1:
                    out_p.write_bytes(chunk_paths[0].read_bytes())
                    return True
                return self._concat_mp3_with_pauses(chunk_paths, out_p, prof["sentence_pause_ms"])

        try:
            ok = asyncio.run(_speak_all())
            if ok and out_p.exists() and out_p.stat().st_size > 0:
                return {
                    "success": True,
                    "audio_file": str(out_p),
                    "duration": self.get_media_duration(str(out_p)),
                    "voice": chosen_voice,
                    "language": language,
                }
            return {"success": False, "error": "Generated audio file is empty."}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def mux_voiceover_and_subtitles(
        self,
        video_path: str,
        audio_path: str,
        srt_path: str,
        output_path: str,
        subtitle_language: str = "Hindi",
    ) -> dict:
        """
        Mixes voiceover audio and burns synchronized Unicode subtitles onto video.
        Selects a language-appropriate font (Tahoma for Arabic, Nirmala UI for Hindi, Segoe UI for English/Hinglish).
        """
        vid = Path(video_path).resolve()
        aud = Path(audio_path).resolve()
        srt = Path(srt_path).resolve()
        out = Path(output_path).resolve()
        out.parent.mkdir(parents=True, exist_ok=True)

        if not vid.exists():
            return {"success": False, "error": f"Video not found: {video_path}"}
        if not aud.exists():
            return {"success": False, "error": f"Voiceover audio not found: {audio_path}"}
        if not srt.exists():
            return {"success": False, "error": f"Subtitle file not found: {srt_path}"}

        font_name = SUBTITLE_FONT_BY_LANGUAGE.get(subtitle_language, "Nirmala UI")
        escaped_srt = str(srt).replace("\\", "/").replace(":", "\\:")
        sub_style = (
            "subtitles='" + escaped_srt
            + f"':force_style='FontName={font_name},FontSize=18,PrimaryColour=&H00FFFFFF,"
            + "OutlineColour=&H00000000,BackColour=&H80000000,BorderStyle=4,Outline=1,Shadow=0,Alignment=2,MarginV=36'"
        )

        vid_dur = self.get_media_duration(str(vid))
        aud_dur = self.get_media_duration(str(aud))
        vf_chain = f"[0:v]{sub_style}"
        if aud_dur > vid_dur > 0:
            pad = round(aud_dur - vid_dur + 0.3, 3)
            vf_chain = f"[0:v]tpad=stop_mode=clone:stop_duration={pad},{sub_style}"

        cmd = [
            self.ffmpeg_bin,
            "-y",
            "-i", str(vid),
            "-i", str(aud),
            "-filter_complex", f"{vf_chain}[v]",
            "-map", "[v]",
            "-map", "1:a",
            "-c:v", "libx264",
            "-preset", "fast",
            "-crf", "18",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac",
            "-b:a", "192k",
            "-shortest",
            str(out),
        ]

        try:
            res = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
            if res.returncode != 0:
                return {"success": False, "error": f"FFmpeg could not burn audio and subtitles: {res.stderr[-500:]}"}

            if not out.exists() or out.stat().st_size == 0:
                return {"success": False, "error": "Muxed video was not created or is empty."}

            return {
                "success": True,
                "output_video": str(out),
                "message": "Voiceover and synchronized subtitles burned successfully into video!",
            }
        except Exception as e:
            return {"success": False, "error": str(e)}
