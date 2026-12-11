import re
import subprocess
from pathlib import Path
from typing import Dict, List

from core.config import BASE_DIR
from services.subtitle_generator import SubtitleGenerator
from services.voiceover_engine import VoiceoverEngine

LOCAL_FFMPEG = BASE_DIR / "core" / "ffmpeg.exe"


class VideoAssembler:
    """
    Concatenates individual scene clips, synchronizes per-scene voiceover audio
    with scene durations, generates matching SRT subtitles, and produces the
    final broadcast-ready documentary video.
    """
    def __init__(self):
        if LOCAL_FFMPEG.exists():
            self.ffmpeg_bin = str(LOCAL_FFMPEG)
        else:
            self.ffmpeg_bin = "ffmpeg"

    def _get_dimensions(self, video_path: Path):
        proc = subprocess.run(
            [self.ffmpeg_bin, "-i", str(video_path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
        )
        m = re.search(r"Stream #.*Video:.* ([0-9]{3,4})x([0-9]{3,4})", proc.stderr or "")
        if m:
            w, h = int(m.group(1)), int(m.group(2))
            return w - (w % 2), h - (h % 2)
        return 720, 1280

    def assemble_documentary(self, project_dir: str, target_duration_seconds: int = 90) -> dict:
        """
        Gathers all clean scene mp4 files in project_dir/video/,
        normalizes streams, and concatenates into project_dir/video/final_documentary.mp4.
        """
        p_dir = Path(project_dir)
        vid_dir = p_dir / "video"
        vid_dir.mkdir(parents=True, exist_ok=True)

        scene_files = sorted(list(vid_dir.glob("scene_*.mp4")))
        if not scene_files:
            return {"success": False, "error": "No scene videos found in project video directory."}

        target_w, target_h = self._get_dimensions(scene_files[0])
        concat_file = vid_dir / "concat_list.txt"
        final_output = vid_dir / "final_documentary.mp4"

        norm_files = []
        try:
            for idx, sc in enumerate(scene_files, start=1):
                norm = vid_dir / f"_norm_{idx:02d}.mp4"
                cmd_norm = [
                    self.ffmpeg_bin, "-y", "-i", str(sc),
                    "-vf", f"scale={target_w}:{target_h}:force_original_aspect_ratio=decrease,pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2,fps=30,format=yuv420p",
                    "-an", "-c:v", "libx264", "-preset", "fast", "-crf", "18",
                    str(norm),
                ]
                res = subprocess.run(cmd_norm, capture_output=True, text=True, errors="replace")
                if res.returncode != 0 or not norm.exists():
                    return {"success": False, "error": f"Failed normalizing {sc.name}: {res.stderr[-300:]}"}
                norm_files.append(norm)

            with open(concat_file, "w", encoding="utf-8") as f:
                for sc in norm_files:
                    escaped_path = str(sc.resolve()).replace("\\", "/")
                    f.write(f"file '{escaped_path}'\n")

            cmd = [
                self.ffmpeg_bin, "-y",
                "-f", "concat", "-safe", "0",
                "-i", str(concat_file),
                "-c:v", "libx264", "-preset", "fast", "-crf", "18",
                "-pix_fmt", "yuv420p",
                str(final_output),
            ]
            res = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
            if res.returncode != 0:
                return {"success": False, "error": f"FFmpeg concat failed: {res.stderr[-400:]}"}

            if not final_output.exists() or final_output.stat().st_size == 0:
                return {"success": False, "error": "Assembled documentary file not created or empty."}

            return {
                "success": True,
                "output_file": str(final_output),
                "scenes_merged": len(scene_files),
                "message": f"Successfully assembled {len(scene_files)} scenes into final_documentary.mp4",
            }
        except Exception as e:
            return {"success": False, "error": str(e)}
        finally:
            for nf in norm_files:
                nf.unlink(missing_ok=True)
            concat_file.unlink(missing_ok=True)

    def produce_synced_documentary(
        self,
        project_dir: str,
        storyboard: List[Dict],
        language: str = "Hindi",
        subtitle_language: str = None,
    ) -> dict:
        """
        End-to-end audio + video + subtitle sync per scene:
        1. Synthesize neural voiceover per scene narration
        2. Adjust each scene clip length cleanly to match its voiceover duration
        3. Generate timestamp-accurate SRT subtitles from real measured audio durations
        4. Concatenate synced scenes into final_documentary.mp4
        5. Burn synchronized Devanagari/Unicode subtitles -> final_documentary_with_audio.mp4
        """
        p_dir = Path(project_dir)
        vid_dir = p_dir / "video"
        sub_dir = p_dir / "subtitles"
        vid_dir.mkdir(parents=True, exist_ok=True)
        sub_dir.mkdir(parents=True, exist_ok=True)

        scene_files = sorted(list(vid_dir.glob("scene_*.mp4")))
        if not scene_files:
            return {"success": False, "error": "No scene videos found to assemble."}

        voice_engine = VoiceoverEngine()
        sub_gen = SubtitleGenerator()
        target_w, target_h = self._get_dimensions(scene_files[0])

        scene_by_num = {
            int(s.get("scene_number", idx + 1)): s
            for idx, s in enumerate(storyboard)
            if isinstance(s, dict)
        }

        synced_clips = []
        timed_storyboard = []
        cumulative_sec = 0.0
        temp_files = []

        try:
            for idx, sc_path in enumerate(scene_files, start=1):
                m_num = re.search(r"scene_(\d+)", sc_path.stem)
                sc_num = int(m_num.group(1)) if m_num else idx
                sc_meta = scene_by_num.get(sc_num) or (storyboard[idx - 1] if idx - 1 < len(storyboard) else {})
                narration = (sc_meta.get("narration") or "").strip()

                vid_dur = max(voice_engine.get_media_duration(str(sc_path)), 1.0)
                aud_path = vid_dir / f"_voice_scene_{sc_num:02d}.mp3"
                synced_clip = vid_dir / f"_synced_scene_{sc_num:02d}.mp4"
                temp_files.extend([aud_path, synced_clip])

                has_audio = False
                target_dur = vid_dur
                if narration:
                    vres = voice_engine.generate_scene_voiceover(
                        narration, str(aud_path), language=language
                    )
                    if not vres.get("success"):
                        return {"success": False, "error": f"Scene {sc_num} voiceover failed: {vres.get('error')}"}
                    has_audio = True
                    aud_dur = max(float(vres.get("duration") or voice_engine.get_media_duration(str(aud_path))), 1.0)
                    target_dur = max(vid_dur, aud_dur + 0.35)

                # Build video filter to match target_dur smoothly without cutting off narration
                scale_pad = (
                    f"scale={target_w}:{target_h}:force_original_aspect_ratio=decrease,"
                    f"pad={target_w}:{target_h}:(ow-iw)/2:(oh-ih)/2,fps=30,format=yuv420p"
                )
                if target_dur > vid_dur + 0.05:
                    # Gentle slowdown up to 1.35x, then freeze-frame hold for remaining fraction
                    slow_factor = min(target_dur / vid_dur, 1.35)
                    slowed_dur = vid_dur * slow_factor
                    extra_pad = max(0.0, target_dur - slowed_dur)
                    vf = f"{scale_pad},setpts={slow_factor:.4f}*PTS"
                    if extra_pad > 0.05:
                        vf += f",tpad=stop_mode=clone:stop_duration={extra_pad:.3f}"
                else:
                    vf = scale_pad

                if has_audio:
                    cmd = [
                        self.ffmpeg_bin, "-y",
                        "-i", str(sc_path),
                        "-i", str(aud_path),
                        "-vf", vf,
                        "-map", "0:v", "-map", "1:a",
                        "-t", f"{target_dur:.3f}",
                        "-c:v", "libx264", "-preset", "fast", "-crf", "18",
                        "-c:a", "aac", "-ar", "44100", "-ac", "2", "-b:a", "192k",
                        str(synced_clip),
                    ]
                else:
                    # Silent fallback track so concat demuxer has identical audio streams
                    cmd = [
                        self.ffmpeg_bin, "-y",
                        "-i", str(sc_path),
                        "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
                        "-vf", vf,
                        "-map", "0:v", "-map", "1:a",
                        "-t", f"{target_dur:.3f}",
                        "-c:v", "libx264", "-preset", "fast", "-crf", "18",
                        "-c:a", "aac", "-b:a", "192k",
                        str(synced_clip),
                    ]

                res = subprocess.run(cmd, capture_output=True, text=True, errors="replace")
                if res.returncode != 0 or not synced_clip.exists():
                    return {"success": False, "error": f"Failed syncing scene {sc_num}: {res.stderr[-400:]}"}

                synced_clips.append(synced_clip)
                actual_dur = max(voice_engine.get_media_duration(str(synced_clip)), target_dur)

                # Record real cumulative timestamps for exact subtitle alignment
                timed_storyboard.append({
                    "scene_number": sc_num,
                    "start_time": f"{int(cumulative_sec // 60):02d}:{cumulative_sec % 60:06.3f}",
                    "end_time": f"{int((cumulative_sec + actual_dur) // 60):02d}:{(cumulative_sec + actual_dur) % 60:06.3f}",
                    "narration": narration,
                })
                cumulative_sec += actual_dur

            # Generate exact SRT subtitles synchronized to the real clip durations (translated if subtitle_language != language)
            from services.translator import normalize_language, translate_storyboard_texts
            sub_lang = normalize_language(subtitle_language or language)
            vo_lang = normalize_language(language)
            srt_storyboard = timed_storyboard
            if sub_lang != vo_lang:
                srt_storyboard = translate_storyboard_texts(timed_storyboard, sub_lang, vo_lang)
            srt_content = sub_gen.generate_srt_from_storyboard(srt_storyboard)
            srt_path = sub_dir / "subtitles.srt"
            srt_path.write_text(srt_content, encoding="utf-8")

            # Concatenate synced clips -> final_documentary.mp4 (already has synced audio!)
            concat_file = vid_dir / "concat_synced_list.txt"
            temp_files.append(concat_file)
            with open(concat_file, "w", encoding="utf-8") as f:
                for clip in synced_clips:
                    escaped = str(clip.resolve()).replace("\\", "/")
                    f.write(f"file '{escaped}'\n")

            final_doc = vid_dir / "final_documentary.mp4"
            cmd_concat = [
                self.ffmpeg_bin, "-y",
                "-f", "concat", "-safe", "0",
                "-i", str(concat_file),
                "-c", "copy",
                str(final_doc),
            ]
            res_concat = subprocess.run(cmd_concat, capture_output=True, text=True, errors="replace")
            if res_concat.returncode != 0 or not final_doc.exists():
                return {"success": False, "error": f"Concat failed: {res_concat.stderr[-400:]}"}

            # Also extract voiceover.mp3 for convenience
            voiceover_mp3 = vid_dir / "voiceover.mp3"
            subprocess.run(
                [self.ffmpeg_bin, "-y", "-i", str(final_doc), "-vn", "-c:a", "libmp3lame", "-q:a", "2", str(voiceover_mp3)],
                capture_output=True, text=True, errors="replace",
            )

            # Burn synchronized subtitles onto final video -> final_documentary_with_audio.mp4
            from services.voiceover_engine import SUBTITLE_FONT_BY_LANGUAGE
            sub_lang = subtitle_language or language
            font_name = SUBTITLE_FONT_BY_LANGUAGE.get(sub_lang, "Nirmala UI")
            final_with_subs = vid_dir / "final_documentary_with_audio.mp4"
            escaped_srt = str(srt_path.resolve()).replace("\\", "/").replace(":", "\\:")
            sub_style = (
                "subtitles='" + escaped_srt
                + f"':force_style='FontName={font_name},FontSize=18,PrimaryColour=&H00FFFFFF,"
                + "OutlineColour=&H00000000,BackColour=&H80000000,BorderStyle=4,Outline=1,Shadow=0,Alignment=2,MarginV=36'"
            )
            cmd_burn = [
                self.ffmpeg_bin, "-y",
                "-i", str(final_doc),
                "-vf", sub_style,
                "-c:v", "libx264", "-preset", "fast", "-crf", "18",
                "-pix_fmt", "yuv420p",
                "-c:a", "copy",
                str(final_with_subs),
            ]
            res_burn = subprocess.run(cmd_burn, capture_output=True, text=True, errors="replace")
            if res_burn.returncode != 0 or not final_with_subs.exists():
                return {"success": False, "error": f"Subtitle burn failed: {res_burn.stderr[-400:]}"}

            return {
                "success": True,
                "output_video": str(final_with_subs),
                "assembled_video": str(final_doc),
                "subtitles_srt": srt_content,
                "scenes_merged": len(synced_clips),
                "total_duration_seconds": round(cumulative_sec, 1),
                "message": f"Completed! {len(synced_clips)} scenes merged ({round(cumulative_sec)}s) with voiceover and subtitles.",
            }
        except Exception as e:
            return {"success": False, "error": str(e)}
        finally:
            for tf in temp_files:
                tf.unlink(missing_ok=True)
