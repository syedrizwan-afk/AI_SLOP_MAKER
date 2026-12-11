import os
import sys
import json
import webbrowser
import subprocess
import threading
import time
from pathlib import Path
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
import urllib.parse

from core.config import load_settings, save_settings, PROFILES_DIR
from core.project_manager import ProjectManager
from services.research_engine import ResearchEngine
from services.archival_checker import ArchivalChecker
from services.subtitle_generator import SubtitleGenerator
from services.browser_automation import BrowserAutomationManager
from services.job_manager import VideoJobManager
from services.watermark_cropper import VideoWatermarkCropper
from services.desktop_bridge import DesktopAppBridge
from services.video_assembler import VideoAssembler
from services.voiceover_engine import VoiceoverEngine
from services.download_watcher import AutoDownloadWatcher
from services.quota_tracker import GeminiQuotaTracker
from services.queue_manager import PromptQueueManager

DISPATCHER_SCRIPT = Path(__file__).resolve().parent / "services" / "gemini_dispatcher.py"
GEMINI_PROFILE_DIR = Path(PROFILES_DIR) / "gemini_profile"

# Track running dispatcher subprocesses {project_id_sceneN: Popen}
_dispatcher_procs: dict = {}
_production_threads: dict = {}
_production_lock = threading.Lock()

BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"

pm = ProjectManager()
researcher = ResearchEngine()
archival_checker = ArchivalChecker()
subtitle_gen = SubtitleGenerator()
browser_mgr = BrowserAutomationManager()
job_mgr = VideoJobManager()
watermark_cropper = VideoWatermarkCropper()
desktop_bridge = DesktopAppBridge()
video_assembler = VideoAssembler()
voiceover_engine = VoiceoverEngine()
download_watcher = AutoDownloadWatcher()
quota_tracker = GeminiQuotaTracker()
queue_mgr = PromptQueueManager()
queue_mgr.recover_interrupted_running()
_queue_lock = threading.Lock()
_queue_worker_thread = None
_queue_paused = False


DEFAULT_SCENE_EST_SECONDS = 120.0
DEFAULT_RESEARCH_EST_SECONDS = 35.0
DEFAULT_FINALIZE_EST_SECONDS = 35.0
SCENE_COUNT_EST_BY_DURATION = {
    "1-3 minutes": 7,
    "3-5 minutes": 9,
    "5-10 minutes": 13,
}


def _compute_production_snapshot(project: dict, check_live_thread: bool = False) -> dict:
    """Compute live ETA, progress percent, and current scene metadata."""
    prod = dict(project.get("production") or {})
    status = prod.get("status", "idle")
    now = time.time()
    proj_id = project.get("id", "")

    if check_live_thread and status in ("queued", "researching", "generating", "waiting_for_login", "assembling", "voiceover", "muxing", "finalizing"):
        active_thread = _production_threads.get(proj_id)
        if not (active_thread and active_thread.is_alive()):
            status = "error"
            prod["message"] = "Paused because the server restarted — click Resume Production to continue cleanly from the next unfinished scene."

    started_at = prod.get("started_at") or now
    scene_started_at = prod.get("scene_started_at") or started_at
    storyboard = [s for s in (project.get("storyboard") or []) if isinstance(s, dict)]
    total_scenes = prod.get("total_scenes") or len(storyboard) or SCENE_COUNT_EST_BY_DURATION.get(project.get("duration", "3-5 minutes"), 8)
    completed_scenes = int(prod.get("completed_scenes") or 0)
    current_scene = prod.get("current_scene") or prod.get("scene_number")
    avg_scene_sec = float(prod.get("avg_scene_seconds") or DEFAULT_SCENE_EST_SECONDS)

    vid_dir = pm.base_dir / proj_id / "video"
    final_video = vid_dir / "final_documentary_with_audio.mp4"
    final_exists = final_video.exists() and final_video.stat().st_size > 0

    if status != "completed" and storyboard:
        disk_completed = 0
        for idx, sc in enumerate(storyboard, start=1):
            sc_num = int(sc.get("scene_number") or idx)
            cand = vid_dir / f"scene_{sc_num:02d}.mp4"
            if not cand.exists():
                cand = vid_dir / f"scene_{sc_num}.mp4"
            if cand.exists() and cand.stat().st_size > 100_000:
                disk_completed += 1
        completed_scenes = max(completed_scenes, disk_completed)

    eta = None
    progress_pct = prod.get("progress_percent", 0)
    elapsed_total = max(0, int(now - started_at)) if prod.get("started_at") else 0

    if status in ("queued", "researching"):
        research_elapsed = max(0.0, now - started_at)
        research_rem = max(5.0, DEFAULT_RESEARCH_EST_SECONDS - research_elapsed)
        eta = int(research_rem + total_scenes * avg_scene_sec + DEFAULT_FINALIZE_EST_SECONDS)
        progress_pct = min(12, max(3, int(3 + (research_elapsed / DEFAULT_RESEARCH_EST_SECONDS) * 9)))
    elif status == "generating":
        scene_elapsed = max(0.0, now - scene_started_at)
        current_rem = max(10.0, avg_scene_sec - scene_elapsed)
        remaining_after = max(0, total_scenes - completed_scenes - 1)
        eta = int(current_rem + remaining_after * avg_scene_sec + DEFAULT_FINALIZE_EST_SECONDS)
        scene_fraction = min(0.95, scene_elapsed / max(avg_scene_sec, 1.0))
        # Scene generation covers 15% .. 88%
        progress_pct = min(88, int(15 + ((completed_scenes + scene_fraction) / max(total_scenes, 1)) * 73))
    elif status in ("assembling", "voiceover", "muxing", "finalizing"):
        fin_started = prod.get("finalize_started_at") or now
        fin_elapsed = max(0.0, now - fin_started)
        eta = int(max(5.0, DEFAULT_FINALIZE_EST_SECONDS - fin_elapsed))
        progress_pct = 90 if status == "assembling" else 94 if status == "voiceover" else 97
    elif status == "waiting_for_login":
        eta = None
    elif status == "completed":
        eta = 0
        progress_pct = 100
    elif status == "error":
        eta = None
        if total_scenes > 0 and completed_scenes > 0:
            progress_pct = max(int(progress_pct or 0), min(88, int(15 + (completed_scenes / total_scenes) * 73)))

    preview_file = vid_dir / "gemini_live_preview.png"
    has_preview = preview_file.exists() and preview_file.stat().st_size > 0
    preview_ts = int(preview_file.stat().st_mtime * 1000) if has_preview else None

    prod.update({
        "status": status,
        "current_scene": current_scene,
        "scene_number": current_scene,
        "total_scenes": total_scenes,
        "completed_scenes": completed_scenes,
        "avg_scene_seconds": round(avg_scene_sec, 1),
        "elapsed_seconds": elapsed_total,
        "estimated_seconds_remaining": eta,
        "progress_percent": progress_pct,
        "final_video_path": str(final_video) if final_exists else None,
        "final_video_filename": final_video.name if final_exists else None,
        "video_folder": str(vid_dir),
        "has_preview": has_preview,
        "preview_ts": preview_ts,
    })
    return prod


def _build_scenes_progress(project: dict) -> list:
    """Return per-scene live telemetry combining storyboard, jobs, task JSON, and video files."""
    proj_id = project.get("id", "")
    vid_dir = pm.base_dir / proj_id / "video"
    storyboard = [s for s in (project.get("storyboard") or []) if isinstance(s, dict)]
    jobs_by_num = {
        int(j.get("scene_number", idx + 1)): j
        for idx, j in enumerate(project.get("generation_jobs") or [])
        if isinstance(j, dict)
    }
    prod = project.get("production") or {}
    active_scene = prod.get("current_scene")
    prod_status = prod.get("status")

    items = []
    for idx, sc in enumerate(storyboard, start=1):
        sc_num = int(sc.get("scene_number") or idx)
        job = jobs_by_num.get(sc_num) or {}
        vid_file = vid_dir / f"scene_{sc_num:02d}.mp4"
        if not vid_file.exists():
            alt_vid = vid_dir / f"scene_{sc_num}.mp4"
            if alt_vid.exists():
                vid_file = alt_vid
        has_video = vid_file.exists() and vid_file.stat().st_size > 100_000
        size_mb = round(vid_file.stat().st_size / (1024 * 1024), 2) if has_video else 0.0

        task_file = vid_dir / f"gemini_task_scene_{sc_num:02d}.json"
        task_data = {}
        if task_file.exists():
            try:
                with open(task_file, "r", encoding="utf-8") as f:
                    task_data = json.load(f)
            except (OSError, json.JSONDecodeError):
                task_data = {}

        if has_video:
            dispatcher_step = "completed"
            job_status = "Completed (Clean)"
            task_status = "completed"
            msg = task_data.get("message") or ""
            if task_data.get("status") == "error" or not msg:
                msg = "Video file detected in folder (ready for assembly)."
        else:
            dispatcher_step = task_data.get("dispatcher_step") or "queued"
            job_status = job.get("status") or "Waiting"
            task_status = task_data.get("status") or "queued"
            msg = task_data.get("message") or ""

        items.append({
            "scene_number": sc_num,
            "title": sc.get("on_screen_text") or f"Scene {sc_num}",
            "prompt_preview": (sc.get("gemini_prompt") or "")[:140],
            "job_status": job_status,
            "task_status": task_status,
            "dispatcher_step": dispatcher_step,
            "prompted_at": task_data.get("prompted_at"),
            "elapsed_seconds": task_data.get("elapsed_seconds"),
            "gemini_url": task_data.get("gemini_url"),
            "gemini_text": task_data.get("gemini_text"),
            "message": msg,
            "has_video": has_video,
            "video_size_mb": size_mb,
            "video_filename": vid_file.name if has_video else None,
            "is_active": (not has_video) and (active_scene == sc_num and prod_status in ("generating", "waiting_for_login")),
        })
    return items


def _write_production_state(
    project_id: str,
    status: str,
    message: str,
    scene_number: int = None,
    extra: dict = None,
    log_entry: bool = True,
):
    project = pm.get_project(project_id)
    if not project:
        return
    prev = dict(project.get("production") or {})
    now = time.time()
    prev["status"] = status
    prev["message"] = message
    if scene_number is not None:
        prev["scene_number"] = scene_number
        prev["current_scene"] = scene_number
    if not prev.get("started_at"):
        prev["started_at"] = now
    prev["updated_at_ts"] = now
    prev["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    if extra:
        prev.update(extra)
    project["production"] = prev
    project["production"] = _compute_production_snapshot(project)
    pm.save_project(project_id, project)
    if log_entry:
        job_mgr.log(project_id, message)


def _run_full_production(project_id: str):
    project = pm.get_project(project_id)
    if not project:
        return
    video_dir = pm.base_dir / project_id / "video"
    video_dir.mkdir(parents=True, exist_ok=True)
    completed_durations = []

    try:
        # ── STAGE 1: Research, Script, Storyboard & Prompts ───────────────
        scenes = [scene for scene in (project.get("storyboard") or []) if isinstance(scene, dict)]
        if not scenes:
            def on_plan_status(st: str, msg: str):
                _write_production_state(project_id, st, msg)

            _write_production_state(
                project_id,
                "researching",
                "Researching topic, writing Hindi script, and planning scenes via Gemini...",
                extra={"started_at": time.time(), "completed_scenes": 0},
            )
            ai_data = researcher.generate_research_package(
                idea=project.get("idea", ""),
                language=project.get("language", "Hindi"),
                duration=project.get("duration", "3-5 minutes"),
                style=project.get("style", "Historical documentary"),
                aspect_ratio=project.get("aspect_ratio", "9:16"),
                status_callback=on_plan_status,
                preview_dir=video_dir,
            )
            if not isinstance(ai_data, dict) or not isinstance(ai_data.get("storyboard"), list):
                raise RuntimeError("Research planner returned an invalid storyboard package.")

            project = pm.get_project(project_id) or project
            project["research"] = ai_data.get("research", {})
            project["script"] = ai_data.get("script", {})
            project["storyboard"] = ai_data.get("storyboard", [])
            project["subtitles_srt"] = ai_data.get("subtitles_srt") or subtitle_gen.generate_srt_from_storyboard(project["storyboard"])
            project["facebook_package"] = ai_data.get("facebook_package", {})
            project["assets"] = archival_checker.find_assets_for_topic(project.get("idea", ""), project["storyboard"])
            project["prompts"] = [
                {
                    "scene_number": sc.get("scene_number"),
                    "prompt": sc.get("gemini_prompt"),
                    "duration": f"{sc.get('start_time', '')} to {sc.get('end_time', '')}",
                }
                for sc in project["storyboard"]
                if isinstance(sc, dict)
            ]
            pm.save_project(project_id, project)
            job_mgr.get_project_jobs(project_id)
            scenes = [scene for scene in project["storyboard"] if isinstance(scene, dict)]

        if not scenes:
            raise RuntimeError("This project has no storyboard scenes to generate.")

        total_scenes = len(scenes)
        aspect_ratio = project.get("aspect_ratio", "9:16")

        # ── STAGE 2: Generate Each Scene Video via Gemini + Crop Watermark ──
        already_done = 0
        for index, scene in enumerate(scenes, start=1):
            scene_number = int(scene.get("scene_number", index))
            existing_video = video_dir / f"scene_{scene_number:02d}.mp4"
            alt_video = video_dir / f"scene_{scene_number}.mp4"
            if not existing_video.exists() and alt_video.exists():
                alt_video.replace(existing_video)
            if existing_video.exists() and existing_video.stat().st_size > 100_000:
                if voiceover_engine.get_media_duration(str(existing_video)) >= 2.0:
                    already_done += 1
                    job_mgr.update_job_status(project_id, scene_number, "Completed (Clean)")
                    task_file = video_dir / f"gemini_task_scene_{scene_number:02d}.json"
                    try:
                        tdata = {}
                        if task_file.exists():
                            with open(task_file, "r", encoding="utf-8") as f:
                                tdata = json.load(f)
                        if tdata.get("status") != "completed":
                            tdata.update({
                                "project_id": project_id,
                                "scene_number": scene_number,
                                "status": "completed",
                                "dispatcher_step": "completed",
                                "output_path": str(existing_video),
                                "message": f"Detected valid {existing_video.name} in folder — skipped regeneration.",
                            })
                            with open(task_file, "w", encoding="utf-8") as f:
                                json.dump(tdata, f, ensure_ascii=False, indent=2)
                    except (OSError, json.JSONDecodeError):
                        pass
                    continue
            if existing_video.exists():
                existing_video.unlink(missing_ok=True)

            prompt = (scene.get("gemini_prompt") or "").strip()
            if not prompt:
                raise RuntimeError(f"Scene {scene_number} has no Gemini prompt.")

            scene_t0 = time.time()
            latest_proj = pm.get_project(project_id) or {}
            dedicated_chat_url = (latest_proj.get("gemini_chat_url") or "").strip()
            task_file = video_dir / f"gemini_task_scene_{scene_number:02d}.json"
            task = {
                "project_id": project_id,
                "scene_number": scene_number,
                "aspect_ratio": aspect_ratio,
                "chat_url": dedicated_chat_url,
                "prompt": prompt,
                "output_dir": str(video_dir),
                "profile_dir": str(GEMINI_PROFILE_DIR),
                "status": "queued",
                "message": "Queued by full production.",
            }
            task_file.parent.mkdir(parents=True, exist_ok=True)
            with open(task_file, "w", encoding="utf-8") as f:
                json.dump(task, f, ensure_ascii=False, indent=2)

            job_mgr.update_job_status(project_id, scene_number, "Generating")
            _write_production_state(
                project_id,
                "generating",
                f"Processing Scene {index} of {total_scenes}: Opening Gemini…",
                scene_number=scene_number,
                extra={
                    "total_scenes": total_scenes,
                    "completed_scenes": already_done,
                    "scene_started_at": scene_t0,
                    "scene_title": scene.get("on_screen_text") or f"Scene {scene_number}",
                },
            )

            max_scene_attempts = 3
            task_data = {}
            for scene_attempt in range(max_scene_attempts):
                latest_proj = pm.get_project(project_id) or {}
                if latest_proj.get("gemini_chat_url"):
                    task["chat_url"] = latest_proj["gemini_chat_url"]
                with open(task_file, "w", encoding="utf-8") as f:
                    json.dump(task, f, ensure_ascii=False, indent=2)

                flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
                proc = subprocess.Popen(
                    [sys.executable, str(DISPATCHER_SCRIPT), str(task_file)],
                    creationflags=flags,
                )
                _dispatcher_procs[f"{project_id}_scene{scene_number}"] = proc
                deadline = time.monotonic() + 15 * 60
                task_data = {}
                last_dispatcher_status = None
                last_gemini_url = None
                last_gemini_text = None
                while time.monotonic() < deadline:
                    try:
                        with open(task_file, "r", encoding="utf-8") as f:
                            task_data = json.load(f)
                    except (OSError, json.JSONDecodeError):
                        task_data = {}
                    task_status = task_data.get("status")
                    cur_url = task_data.get("chat_url") or task_data.get("gemini_url")
                    cur_text = task_data.get("gemini_text") or ""
                    cur_step = task_data.get("dispatcher_step") or ""
                    cur_prompted_at = task_data.get("prompted_at") or ""
                    if cur_url and "/app/" in cur_url and len(cur_url.split("/app/")[-1].strip("/")) >= 6:
                        p_obj = pm.get_project(project_id)
                        if p_obj and p_obj.get("gemini_chat_url") != cur_url:
                            p_obj["gemini_chat_url"] = cur_url
                            pm.save_project(project_id, p_obj)
                    if (
                        task_status != last_dispatcher_status
                        or (cur_url and cur_url != last_gemini_url)
                        or (cur_text and cur_text != last_gemini_text)
                    ):
                        extra_fields = {}
                        if cur_url:
                            extra_fields["gemini_url"] = cur_url
                        if cur_text:
                            extra_fields["gemini_text"] = cur_text
                        if cur_step:
                            extra_fields["dispatcher_step"] = cur_step
                        if cur_prompted_at:
                            extra_fields["prompted_at"] = cur_prompted_at
                        extra_fields = extra_fields or None
                        if task_status == "waiting_for_login":
                            _write_production_state(
                                project_id,
                                "waiting_for_login",
                                task_data.get("message", "Permission / Sign-In Needed: Sign in to Google in the open Gemini Chrome window; automation will resume automatically."),
                                scene_number=scene_number,
                                extra=extra_fields,
                            )
                        elif task_status in ("launching", "navigating", "ready", "enabling_video", "typing_prompt", "sending", "generating", "downloading", "processing"):
                            _write_production_state(
                                project_id,
                                "generating",
                                f"Scene {index}/{total_scenes} ({scene.get('on_screen_text', '')}): {task_data.get('message', task_status)}",
                                scene_number=scene_number,
                                extra=extra_fields,
                                log_entry=(task_status in ("sending", "downloading")),
                            )
                        last_dispatcher_status = task_status
                        last_gemini_url = cur_url
                        last_gemini_text = cur_text
                    if task_status in ("completed", "completed_raw", "error"):
                        break
                    if proc.poll() is not None:
                        break
                    time.sleep(2)
                else:
                    proc.terminate()
                    raise RuntimeError(f"Scene {scene_number} timed out after 15 minutes.")

                err_msg = (task_data.get("message") or "").lower()
                is_transient_capacity = task_data.get("status") == "error" and any(
                    p in err_msg for p in ("high traffic", "at full capacity", "try again later", "encountering an error", "encountered an error")
                )
                if is_transient_capacity and scene_attempt < max_scene_attempts - 1:
                    cooldown = 30 if scene_attempt == 0 else 60
                    _write_production_state(
                        project_id,
                        "generating",
                        f"Scene {index}/{total_scenes}: Gemini is busy (high traffic). Waiting {cooldown}s and retrying automatically (attempt {scene_attempt + 2}/{max_scene_attempts})…",
                        scene_number=scene_number,
                    )
                    time.sleep(cooldown)
                    continue
                break

            if task_data.get("status") == "error":
                raise RuntimeError(f"Scene {scene_number}: {task_data.get('message', 'Gemini automation failed.')}")
            if task_data.get("status") not in ("completed", "completed_raw"):
                raise RuntimeError(f"Scene {scene_number} dispatcher exited early (code {proc.poll()}).")

            output_path = Path(task_data.get("output_path", video_dir / f"scene_{scene_number:02d}.mp4"))
            if task_data.get("status") == "completed_raw":
                clean_path = video_dir / f"scene_{scene_number:02d}.mp4"
                cropped = watermark_cropper.crop_watermark(str(output_path), str(clean_path), crop_percent=6.0, delete_original=True)
                if not cropped.get("success"):
                    raise RuntimeError(f"Scene {scene_number} downloaded, but automatic watermark cropping failed: {cropped.get('error')}")
                output_path = clean_path
            if not output_path.exists() or output_path.stat().st_size == 0:
                raise RuntimeError(f"Scene {scene_number} completed without a usable video file.")

            completed_durations.append(max(20.0, time.time() - scene_t0))
            already_done += 1
            avg_sec = sum(completed_durations) / len(completed_durations)
            job_mgr.update_job_status(project_id, scene_number, "Completed (Clean)")
            _write_production_state(
                project_id,
                "generating",
                f"Scene {index} of {total_scenes} completed & watermark cropped.",
                scene_number=scene_number,
                extra={
                    "completed_scenes": already_done,
                    "avg_scene_seconds": avg_sec,
                },
            )

        # ── STAGE 3: Synced Voiceover + Subtitles + Combined Video ────────
        project = pm.get_project(project_id) or {}
        storyboard = [s for s in (project.get("storyboard") or []) if isinstance(s, dict)]
        language = project.get("language", "Hindi")

        _write_production_state(
            project_id,
            "muxing",
            f"Generating {language} voiceover, syncing subtitles, and combining all {total_scenes} scenes…",
            scene_number=None,
            extra={
                "completed_scenes": total_scenes,
                "finalize_started_at": time.time(),
            },
        )
        sub_lang = project.get("selected_subtitle_language") or language
        final_res = video_assembler.produce_synced_documentary(
            str(pm.base_dir / project_id),
            storyboard=storyboard,
            language=language,
            subtitle_language=sub_lang,
        )
        if not final_res.get("success"):
            raise RuntimeError(final_res.get("error", "Final documentary assembly failed."))

        custom_name = pm.build_final_video_filename(project_id, language, sub_lang)
        custom_out = video_dir / custom_name
        try:
            src_out = Path(final_res["output_video"])
            if src_out.exists() and src_out != custom_out:
                custom_out.write_bytes(src_out.read_bytes())
        except OSError:
            pass

        project = pm.get_project(project_id) or {}
        if final_res.get("subtitles_srt"):
            project["subtitles_srt"] = final_res["subtitles_srt"]
        from services.gemini_text_planner import ensure_positive_seo_facebook
        project["facebook_package"] = ensure_positive_seo_facebook(project)
        if isinstance(project.get("checkpoints"), dict):
            for key in project["checkpoints"]:
                project["checkpoints"][key] = True
            project["current_checkpoint"] = 5
        pm.save_project(project_id, project)

        _write_production_state(
            project_id,
            "completed",
            f"Finished! Combined video saved to {final_res['output_video']}",
            scene_number=None,
            extra={
                "completed_scenes": total_scenes,
                "total_scenes": total_scenes,
                "final_video_path": final_res["output_video"],
                "total_duration_seconds": final_res.get("total_duration_seconds"),
            },
        )
    except Exception as e:
        _write_production_state(project_id, "error", str(e))


def _start_full_production(project_id: str, force_retry: bool = False):
    with _production_lock:
        current = _production_threads.get(project_id)
        if current and current.is_alive():
            return False
        project = pm.get_project(project_id)
        if not project:
            return False
        if (project.get("production") or {}).get("status") == "completed" and not force_retry:
            return False
        storyboard = [s for s in (project.get("storyboard") or []) if isinstance(s, dict)]
        total_scenes = len(storyboard) or SCENE_COUNT_EST_BY_DURATION.get(project.get("duration", "3-5 minutes"), 8)
        now = time.time()
        project["production"] = {
            "status": "researching" if not storyboard else "queued",
            "message": "Starting automated documentary pipeline…" if not storyboard else "Resuming automated video generation…",
            "scene_number": None,
            "current_scene": None,
            "total_scenes": total_scenes,
            "completed_scenes": 0,
            "started_at": now,
            "scene_started_at": now,
            "avg_scene_seconds": DEFAULT_SCENE_EST_SECONDS,
        }
        project["production"] = _compute_production_snapshot(project)
        if isinstance(project.get("checkpoints"), dict):
            for key in project["checkpoints"]:
                project["checkpoints"][key] = True
            project["current_checkpoint"] = 5
        pm.save_project(project_id, project)
        worker = threading.Thread(target=_run_full_production, args=(project_id,), daemon=True)
        _production_threads[project_id] = worker
        worker.start()
        return True


def _any_production_alive() -> bool:
    return any(t and t.is_alive() for t in list(_production_threads.values()))


def _queue_worker_loop():
    while not _queue_paused:
        if _any_production_alive():
            time.sleep(2)
            continue
        item = queue_mgr.next_queued_item()
        if not item:
            break
        if _queue_paused:
            break

        proj = pm.create_project(
            idea=item["prompt"],
            language=item.get("voiceover_language", "Hindi"),
            duration=item.get("duration", "3-5 minutes"),
            aspect_ratio=item.get("aspect_ratio", "9:16"),
            style=item.get("style", "Historical documentary"),
        )
        proj["selected_voiceover_language"] = item.get("voiceover_language", "Hindi")
        proj["selected_subtitle_language"] = item.get("subtitle_language", proj["selected_voiceover_language"])
        pm.save_project(proj["id"], proj)

        queue_mgr.update_item(
            item["id"],
            status="running",
            project_id=proj["id"],
            message="Running automated documentary pipeline…",
        )
        _start_full_production(proj["id"])
        worker = _production_threads.get(proj["id"])
        if worker:
            worker.join()

        final_proj = pm.get_project(proj["id"]) or {}
        final_prod = final_proj.get("production") or {}
        if final_prod.get("status") == "completed":
            queue_mgr.update_item(
                item["id"],
                status="completed",
                message=final_prod.get("message") or "Completed!",
            )
        else:
            queue_mgr.update_item(
                item["id"],
                status="error",
                message=final_prod.get("message") or "Stopped with error.",
            )


def _ensure_queue_worker():
    global _queue_worker_thread
    if _queue_paused:
        return False
    with _queue_lock:
        if _queue_worker_thread and _queue_worker_thread.is_alive():
            return False
        if not queue_mgr.next_queued_item():
            return False
        _queue_worker_thread = threading.Thread(target=_queue_worker_loop, daemon=True)
        _queue_worker_thread.start()
        return True

class StudioAPIHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(WEB_DIR), **kwargs)

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        path = url.path

        if path == "/" or path == "/index.html":
            self.serve_file(WEB_DIR / "templates" / "index.html", "text/html")
        elif path.startswith("/static/"):
            file_path = WEB_DIR / path.lstrip("/")
            self.serve_static(file_path)
        elif path == "/api/projects":
            projects = pm.list_projects()
            for p in projects:
                vid_dir = pm.base_dir / p["id"] / "video"
                p["video_count"] = len(list(vid_dir.glob("scene_*.mp4"))) if vid_dir.exists() else 0
                final_vid = vid_dir / "final_documentary_with_audio.mp4"
                p["has_final_video"] = final_vid.exists() and final_vid.stat().st_size > 0
            self.send_json(projects)
        elif path.startswith("/api/projects/") and path.endswith("/jobs"):
            proj_id = path.split("/")[3]
            jobs = job_mgr.get_project_jobs(proj_id)
            self.send_json(jobs)
        elif path.startswith("/api/projects/") and path.endswith("/production-status"):
            proj_id = path.split("/")[3]
            proj = pm.get_project(proj_id)
            if not proj:
                self.send_json({"error": "Project not found"}, 404)
            else:
                self.send_json({
                    "production": _compute_production_snapshot(proj, check_live_thread=True),
                    "generation_jobs": proj.get("generation_jobs", []),
                    "scenes_progress": _build_scenes_progress(proj),
                    "storyboard_count": len(proj.get("storyboard") or []),
                    "gemini_quota": quota_tracker.get_summary(),
                })
        elif path.startswith("/api/projects/") and path.endswith("/gemini-preview"):
            proj_id = path.split("/")[3]
            proj = pm.get_project(proj_id)
            if not proj:
                self.send_error(404, "Project not found")
                return
            preview_path = (pm.base_dir / proj_id / "video" / "gemini_live_preview.png").resolve()
            if not preview_path.exists():
                self.send_error(404, "Preview not captured yet")
                return
            with open(preview_path, "rb") as f:
                data = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.end_headers()
            self.wfile.write(data)
        elif path.startswith("/api/projects/") and "/video/" in path:
            parts = path.split("/")
            proj_id = parts[3] if len(parts) > 3 else ""
            filename = parts[5] if len(parts) > 5 else ""
            vid_dir = (pm.base_dir / proj_id / "video").resolve()
            target = (vid_dir / filename).resolve()
            try:
                target.relative_to(vid_dir)
            except ValueError:
                self.send_error(403, "Invalid video path")
                return
            self.serve_video_file(target)
        elif path.startswith("/api/projects/"):
            proj_id = path.split("/")[3]
            proj = pm.get_project(proj_id)
            if proj:
                self.send_json(proj)
            else:
                self.send_json({"error": "Project not found"}, 404)
        elif path == "/api/browser/status":
            status = browser_mgr.check_connection_status()
            self.send_json(status)
        elif path == "/api/gemini/quota":
            self.send_json(quota_tracker.get_summary())
        elif path == "/api/queue":
            self.send_json({
                "items": queue_mgr.list_items(),
                "paused": _queue_paused,
                "worker_running": bool(_queue_worker_thread and _queue_worker_thread.is_alive()),
            })
        elif path == "/api/settings":
            self.send_json(load_settings())
        else:
            super().do_GET()

    def do_POST(self):
        url = urllib.parse.urlparse(self.path)
        path = url.path
        body = self.read_body()

        if path.startswith("/api/projects/") and path != "/api/projects/generate":
            parts = path.split("/")
            if len(parts) < 4 or not pm.get_project(parts[3]):
                self.send_json({"error": "Project not found"}, 404)
                return

        if path == "/api/projects/generate":
            idea = body.get("idea", "")
            if not isinstance(idea, str) or not idea.strip():
                self.send_json({"error": "Please enter a documentary topic."}, 400)
                return
            idea = idea.strip()
            language = body.get("language", "Hindi")
            duration = body.get("duration", "3-5 minutes")
            aspect_ratio = body.get("aspect_ratio", "9:16")
            style = body.get("style", "Historical documentary")

            project = pm.create_project(
                idea=idea, language=language, duration=duration,
                aspect_ratio=aspect_ratio, style=style
            )
            proj_id = project["id"]
            job_mgr.log(proj_id, "Project created. Starting full automated pipeline (research -> video scenes -> voiceover -> subtitles -> final render).")
            _start_full_production(proj_id)
            project = pm.get_project(proj_id) or project

            self.send_json(project)

        elif path.startswith("/api/projects/") and path.endswith("/run-production"):
            proj_id = path.split("/")[3]
            force_retry = bool(body.get("force_retry", True))
            if _start_full_production(proj_id, force_retry=force_retry):
                self.send_json({"success": True, "message": "Full production pipeline running."})
            else:
                self.send_json({"success": False, "error": "Production is already running or the project is unavailable."}, 409)

        elif path.startswith("/api/projects/") and path.endswith("/open-output-folder"):
            proj_id = path.split("/")[3]
            vid_dir = (pm.base_dir / proj_id / "video").resolve()
            vid_dir.mkdir(parents=True, exist_ok=True)
            final_vid = vid_dir / "final_documentary_with_audio.mp4"
            try:
                if os.name == "nt":
                    if final_vid.exists():
                        subprocess.Popen(["explorer.exe", f"/select,{final_vid}"])
                    else:
                        subprocess.Popen(["explorer.exe", str(vid_dir)])
                self.send_json({"success": True, "folder": str(vid_dir), "final_video": str(final_vid) if final_vid.exists() else None})
            except Exception as e:
                self.send_json({"success": False, "error": str(e)}, 500)

        elif path.startswith("/api/projects/") and (path.endswith("/open-gemini-chrome") or path.endswith("/focus-gemini-window")):
            try:
                from services.gemini_browser import ensure_gemini_browser, focus_gemini_window
                res = ensure_gemini_browser(GEMINI_PROFILE_DIR)
                focused = focus_gemini_window()
                self.send_json({"success": True, **res, "focused": focused, "message": "Gemini Chrome window brought to the front."})
            except Exception as e:
                self.send_json({"success": False, "error": str(e)}, 500)

        elif path.startswith("/api/projects/") and path.endswith("/auto-import-download"):
            parts = path.split("/")
            proj_id = parts[3]
            scene_num = int(body.get("scene_number", 1))
            res = download_watcher.process_new_download(proj_id, scene_num)
            if res.get("success"):
                job_mgr.update_job_status(proj_id, scene_num, "Completed (Clean)")
                job_mgr.log(proj_id, f"Scene {scene_num}: Auto-download detected, imported, and watermark cropped.")
            self.send_json(res)

        elif path.startswith("/api/projects/") and path.endswith("/scan-assets"):
            proj_id = path.split("/")[3]
            proj = pm.get_project(proj_id)
            if not proj:
                self.send_json({"error": "Project not found"}, 404)
                return
            proj["assets"] = archival_checker.find_assets_for_topic(proj.get("idea", ""), proj.get("storyboard", []))
            pm.save_project(proj_id, proj)
            self.send_json({"assets": proj["assets"], "message": "No live archival source search is configured. Add verified asset records manually before use."})

        elif path.startswith("/api/projects/") and path.endswith("/generate-voiceover"):
            from services.translator import normalize_language, language_slug, translate_text, translate_storyboard_texts
            parts = path.split("/")
            proj_id = parts[3]
            proj = pm.get_project(proj_id)
            if not proj:
                self.send_json({"success": False, "error": "Project not found"}, 404)
                return

            source_lang = normalize_language(proj.get("language", "Hindi"))
            vo_lang = normalize_language(body.get("voiceover_language") or proj.get("selected_voiceover_language") or source_lang)
            vo_slug = language_slug(vo_lang)

            storyboard = [s for s in (proj.get("storyboard") or []) if isinstance(s, dict)]
            translations = dict(proj.get("translations") or {})
            if storyboard:
                if vo_lang != source_lang and vo_lang not in translations:
                    translations[vo_lang] = translate_storyboard_texts(storyboard, vo_lang, source_lang)
                    proj["translations"] = translations
                target_scenes = translations.get(vo_lang, storyboard) if vo_lang != source_lang else storyboard
                narration_text = " ".join((s.get("narration") or "").strip() for s in target_scenes if s.get("narration")).strip()
            else:
                raw_script = (proj.get("script") or {}).get("hindi_script", "")
                narration_text = translate_text(raw_script, vo_lang) if (raw_script and vo_lang != source_lang) else raw_script

            if not narration_text:
                self.send_json({"success": False, "error": "No script text found to synthesize."})
                return

            vid_dir = pm.base_dir / proj_id / "video"
            lang_audio = vid_dir / f"voiceover_{vo_slug}.mp3"
            active_audio = vid_dir / "voiceover.mp3"
            res = voiceover_engine.generate_scene_voiceover(narration_text, str(lang_audio), language=vo_lang)
            if res.get("success"):
                active_audio.write_bytes(lang_audio.read_bytes())
                proj["selected_voiceover_language"] = vo_lang
                pm.save_project(proj_id, proj)
                res["voiceover_language"] = vo_lang
                res["audio_filename"] = lang_audio.name
                job_mgr.log(proj_id, f"Generated human-paced {vo_lang} neural voiceover ({lang_audio.name}).")
            self.send_json(res)

        elif path.startswith("/api/projects/") and path.endswith("/burn-voice-subtitles"):
            from services.translator import normalize_language, language_slug, translate_text, translate_storyboard_texts
            parts = path.split("/")
            proj_id = parts[3]
            proj = pm.get_project(proj_id)
            if not proj:
                self.send_json({"success": False, "error": "Project not found"}, 404)
                return

            proj_dir = pm.base_dir / proj_id
            vid_dir = proj_dir / "video"
            sub_dir = proj_dir / "subtitles"
            sub_dir.mkdir(parents=True, exist_ok=True)

            source_lang = normalize_language(proj.get("language", "Hindi"))
            vo_lang = normalize_language(body.get("voiceover_language") or proj.get("selected_voiceover_language") or source_lang)
            sub_lang = normalize_language(body.get("subtitle_language") or proj.get("selected_subtitle_language") or vo_lang)
            vo_slug = language_slug(vo_lang)
            sub_slug = language_slug(sub_lang)

            # Use final_documentary.mp4 or first scene
            in_vid = vid_dir / "final_documentary.mp4"
            if not in_vid.exists():
                scenes = sorted(list(vid_dir.glob("scene_*.mp4")))
                in_vid = scenes[0] if scenes else None

            if not in_vid or not in_vid.exists():
                self.send_json({"success": False, "error": "No video file found to mux."})
                return

            aud_file = vid_dir / f"voiceover_{vo_slug}.mp3"
            storyboard = [s for s in (proj.get("storyboard") or []) if isinstance(s, dict)]
            translations = dict(proj.get("translations") or {})

            # Ensure voiceover exists in requested vo_lang
            if not aud_file.exists():
                if storyboard:
                    if vo_lang != source_lang and vo_lang not in translations:
                        translations[vo_lang] = translate_storyboard_texts(storyboard, vo_lang, source_lang)
                    target_scenes = translations.get(vo_lang, storyboard) if vo_lang != source_lang else storyboard
                    vo_text = " ".join((s.get("narration") or "").strip() for s in target_scenes if s.get("narration")).strip()
                else:
                    raw_script = (proj.get("script") or {}).get("hindi_script", "")
                    vo_text = translate_text(raw_script, vo_lang) if (raw_script and vo_lang != source_lang) else raw_script
                if vo_text:
                    voiceover_engine.generate_scene_voiceover(vo_text, str(aud_file), language=vo_lang)

            # Build or translate SRT in requested sub_lang
            srt_file = sub_dir / f"subtitles_{sub_slug}.srt"
            if storyboard:
                if sub_lang != source_lang and sub_lang not in translations:
                    translations[sub_lang] = translate_storyboard_texts(storyboard, sub_lang, source_lang)
                sub_scenes = translations.get(sub_lang, storyboard) if sub_lang != source_lang else storyboard
                # Align SRT timings to actual scene video durations if available
                scene_files = sorted(list(vid_dir.glob("scene_*.mp4")))
                if scene_files and len(scene_files) == len(sub_scenes):
                    timed = []
                    cum = 0.0
                    for sc_path, sc_meta in zip(scene_files, sub_scenes):
                        dur = max(voiceover_engine.get_media_duration(str(sc_path)), 2.0)
                        timed.append({
                            "scene_number": sc_meta.get("scene_number"),
                            "start_time": f"{int(cum // 60):02d}:{cum % 60:06.3f}",
                            "end_time": f"{int((cum + dur) // 60):02d}:{(cum + dur) % 60:06.3f}",
                            "narration": sc_meta.get("narration", ""),
                        })
                        cum += dur
                    srt_text = subtitle_gen.generate_srt_from_storyboard(timed)
                else:
                    srt_text = subtitle_gen.generate_srt_from_storyboard(sub_scenes)
                srt_file.write_text(srt_text, encoding="utf-8")
            else:
                base_srt = sub_dir / "subtitles.srt"
                if base_srt.exists() and not srt_file.exists():
                    srt_file.write_text(base_srt.read_text(encoding="utf-8"), encoding="utf-8")

            custom_name = pm.build_final_video_filename(proj_id, vo_lang, sub_lang)
            archive_vid = vid_dir / custom_name
            out_vid = vid_dir / "final_documentary_with_audio.mp4"

            res = voiceover_engine.mux_voiceover_and_subtitles(
                video_path=str(in_vid),
                audio_path=str(aud_file),
                srt_path=str(srt_file),
                output_path=str(archive_vid),
                subtitle_language=sub_lang,
            )
            if res.get("success"):
                out_vid.write_bytes(archive_vid.read_bytes())
                proj["translations"] = translations
                proj["selected_voiceover_language"] = vo_lang
                proj["selected_subtitle_language"] = sub_lang
                pm.save_project(proj_id, proj)
                res["voiceover_language"] = vo_lang
                res["subtitle_language"] = sub_lang
                res["archive_filename"] = archive_vid.name
                res["output_filename"] = out_vid.name
                res["message"] = f"Burned {vo_lang} voiceover + {sub_lang} subtitles -> {archive_vid.name}"
                job_mgr.log(proj_id, res["message"])
            self.send_json(res)

        elif path.startswith("/api/projects/") and path.endswith("/assemble-final-video"):
            parts = path.split("/")
            proj_id = parts[3]
            proj_dir = pm.base_dir / proj_id
            
            res = video_assembler.assemble_documentary(str(proj_dir))
            if res.get("success"):
                job_mgr.log(proj_id, "Successfully merged scenes into full-length final_documentary.mp4")
            self.send_json(res)

        elif path.startswith("/api/projects/") and path.endswith("/crop-watermark"):
            parts = path.split("/")
            proj_id = parts[3]
            scene_num = body.get("scene_number", 1)
            crop_position = body.get("crop_position", "bottom")
            try:
                crop_percent = float(body.get("crop_percent", 6.0))
                scene_num = int(scene_num)
            except (TypeError, ValueError):
                self.send_json({"success": False, "error": "Scene number and crop percentage must be numeric."}, 400)
                return
            if scene_num < 1 or not 0 < crop_percent <= 25:
                self.send_json({"success": False, "error": "Scene number must be positive and crop percentage must be between 0 and 25."}, 400)
                return
            if crop_position not in ("bottom", "bottom_right", "scale_zoom"):
                self.send_json({"success": False, "error": "Unsupported crop position."}, 400)
                return
            delete_original = body.get("delete_original", True)
            
            proj = pm.get_project(proj_id)
            if not proj:
                self.send_json({"success": False, "error": "Project not found"}, 404)
                return

            video_dir = pm.base_dir / proj_id / "video"
            video_dir.mkdir(parents=True, exist_ok=True)
            target_scene_file = video_dir / f"scene_{int(scene_num):02d}.mp4"

            # If input file or custom url/path provided
            custom_input = body.get("input_path")
            input_file = Path(custom_input) if custom_input else target_scene_file

            # The endpoint must never delete an arbitrary path supplied by a
            # request. Custom inputs are accepted only from this project's video folder.
            if custom_input:
                try:
                    input_file.resolve().relative_to(video_dir.resolve())
                except ValueError:
                    self.send_json({"success": False, "error": "Input video must be inside this project's video folder."}, 400)
                    return

            if not input_file.exists():
                # If target video doesn't exist yet, we can create a sample generated video or return error
                self.send_json({"success": False, "error": f"Video file not found at {input_file}. Please generate or provide the scene video first."})
                return

            # Perform watermark crop and original deletion
            res = watermark_cropper.crop_watermark(
                input_path=str(input_file),
                output_path=str(target_scene_file),
                crop_position=crop_position,
                crop_percent=crop_percent,
                delete_original=delete_original
            )
            
            if res.get("success"):
                job_mgr.log(proj_id, f"Scene {scene_num}: Watermark cropped ({crop_percent}%), previous watermarked video deleted.")
                job_mgr.update_job_status(proj_id, int(scene_num), "Completed (Clean)")
            
            self.send_json(res)

        elif path.startswith("/api/projects/") and "/checkpoint/" in path and path.endswith("/approve"):
            parts = path.split("/")
            proj_id = parts[3]
            try:
                cp_num = int(parts[5])
            except (IndexError, ValueError):
                self.send_json({"error": "Invalid checkpoint number"}, 400)
                return
            if cp_num not in range(1, 6):
                self.send_json({"error": "Checkpoint number must be between 1 and 5"}, 400)
                return
            proj = pm.get_project(proj_id)
            if proj:
                cp_key = f"checkpoint_{cp_num}_research_approved" if cp_num == 1 else \
                         f"checkpoint_{cp_num}_script_approved" if cp_num == 2 else \
                         f"checkpoint_{cp_num}_assets_approved" if cp_num == 3 else \
                         f"checkpoint_{cp_num}_storyboard_approved" if cp_num == 4 else \
                         f"checkpoint_{cp_num}_generation_approved"
                
                proj["checkpoints"][cp_key] = True
                proj["current_checkpoint"] = min(5, cp_num + 1)
                job_mgr.log(proj_id, f"Human Checkpoint {cp_num} approved.")
                pm.save_project(proj_id, proj)
                self.send_json(proj)
            else:
                self.send_json({"error": "Project not found"}, 404)

        elif path.startswith("/api/projects/") and path.endswith("/send-scene-to-gemini"):
            # ── Automated Gemini Scene Dispatch ──────────────────────────
            # Launches gemini_dispatcher.py as a visible subprocess with the saved
            # Gemini login profile so it can inject the prompt, wait, download & crop.
            parts = path.split("/")
            proj_id = parts[3]
            scene_num = int(body.get("scene_number", 1))
            proj = pm.get_project(proj_id)
            if not proj:
                self.send_json({"success": False, "error": "Project not found"}, 404)
                return

            # Find prompt for this scene
            storyboard = proj.get("storyboard", [])
            sc = next((s for s in storyboard if s.get("scene_number") == scene_num), None)
            if not sc:
                sc = storyboard[scene_num - 1] if len(storyboard) >= scene_num else None
            prompt = (sc or {}).get("gemini_prompt", "")
            if not prompt:
                self.send_json({"success": False, "error": f"No prompt found for scene {scene_num}"})
                return

            # Build task JSON file for the dispatcher
            task_dir = pm.base_dir / proj_id / "video"
            task_dir.mkdir(parents=True, exist_ok=True)
            task_file = task_dir / f"gemini_task_scene_{scene_num:02d}.json"
            task = {
                "project_id": proj_id,
                "scene_number": scene_num,
                "aspect_ratio": proj.get("aspect_ratio", "9:16"),
                "chat_url": (proj.get("gemini_chat_url") or "").strip(),
                "prompt": prompt,
                "output_dir": str(task_dir),
                "profile_dir": str(GEMINI_PROFILE_DIR),
                "status": "queued",
                "message": "Dispatcher queued."
            }
            with open(task_file, "w", encoding="utf-8") as f:
                json.dump(task, f, ensure_ascii=False, indent=2)

            # Kill any existing dispatcher for this scene
            proc_key = f"{proj_id}_scene{scene_num}"
            old_proc = _dispatcher_procs.get(proc_key)
            if old_proc and old_proc.poll() is None:
                old_proc.terminate()

            # Launch dispatcher as a NEW CONSOLE (visible) subprocess
            proc = subprocess.Popen(
                [sys.executable, str(DISPATCHER_SCRIPT), str(task_file)],
                creationflags=subprocess.CREATE_NEW_CONSOLE if os.name == "nt" else 0
            )
            _dispatcher_procs[proc_key] = proc
            job_mgr.update_job_status(proj_id, scene_num, "Generating…")
            job_mgr.log(proj_id, f"Scene {scene_num}: Gemini dispatcher launched (PID {proc.pid}).")

            self.send_json({
                "success": True,
                "pid": proc.pid,
                "scene_number": scene_num,
                "task_file": str(task_file),
                "message": f"Scene {scene_num} dispatcher started! Gemini will open automatically in a Chrome window. Watch the progress there."
            })

        elif path.startswith("/api/projects/") and "/scene/" in path and path.endswith("/generation-status"):
            # ── Poll status of a running Gemini dispatcher ────────────────
            parts = path.split("/")
            proj_id = parts[3]
            scene_num = int(parts[5])
            task_file = pm.base_dir / proj_id / "video" / f"gemini_task_scene_{scene_num:02d}.json"
            if task_file.exists():
                with open(task_file, "r", encoding="utf-8") as f:
                    task_data = json.load(f)
                # If dispatcher just completed, update job status
                if task_data.get("status") in ("completed", "completed_raw"):
                    job_mgr.update_job_status(proj_id, scene_num, "Completed (Clean)")
                    job_mgr.log(proj_id, f"Scene {scene_num}: Generation complete. {task_data.get('output_path','')}")
                self.send_json(task_data)
            else:
                self.send_json({"status": "not_started", "message": "No task file found for this scene."})

        elif path.startswith("/api/projects/") and "/auto-import-scene/" in path:
            # ── Import a manually downloaded video from Downloads folder ──
            parts = path.split("/")
            proj_id = parts[3]
            scene_num = int(parts[5])
            search_window = int(body.get("search_window_seconds", 600))
            res = download_watcher.process_new_download(proj_id, scene_num, search_window_seconds=search_window)
            if res.get("success"):
                job_mgr.update_job_status(proj_id, scene_num, "Completed (Clean)")
                job_mgr.log(proj_id, f"Scene {scene_num}: Manually downloaded video imported and watermark cropped.")
            self.send_json(res)

        elif path.startswith("/api/projects/") and path.endswith("/generate-seo-facebook"):
            proj_id = path.split("/")[3]
            proj = pm.get_project(proj_id)
            if not proj:
                self.send_json({"error": "Project not found"}, 404)
                return
            from services.gemini_text_planner import ensure_positive_seo_facebook
            proj["facebook_package"] = ensure_positive_seo_facebook(proj)
            pm.save_project(proj_id, proj)
            self.send_json({"success": True, "facebook_package": proj["facebook_package"]})

        elif path == "/api/desktop-bridge/launch":
            target = body.get("target", "chatgpt")
            prompt_text = body.get("prompt_text", "")
            auto_submit = body.get("auto_submit", True)
            
            if target == "chatgpt":
                res = desktop_bridge.open_chatgpt_desktop(prompt_text, auto_submit=auto_submit)
            else:
                res = desktop_bridge.open_gemini_desktop(prompt_text, auto_submit=auto_submit)
            self.send_json(res)

        elif path == "/api/desktop-bridge/focus":
            target = body.get("target", "chatgpt")
            res = desktop_bridge.focus_app_window(target)
            self.send_json(res)

        elif path == "/api/browser/login":
            target = body.get("target", "chatgpt")
            res = browser_mgr.launch_browser_for_login(target)
            self.send_json(res)

        elif path == "/api/gemini/quota/sync":
            from services.gemini_dispatcher import sync_quota_from_open_gemini
            res = sync_quota_from_open_gemini()
            self.send_json(res)

        elif path == "/api/gemini/quota/mark-limit":
            if body.get("clear"):
                quota_tracker.clear_limit()
                self.send_json({"success": True, "cleared": True, "quota": quota_tracker.get_summary()})
                return
            msg = (body.get("message") or "Gemini video limit reached (marked from app).").strip()
            hours = body.get("reset_hours")
            reset_ts = (time.time() + float(hours) * 3600) if hours else quota_tracker.parse_reset_timestamp(msg)
            quota_tracker.record_limit_event(msg, is_hard_limit=True, reset_at_ts=reset_ts)
            self.send_json({"success": True, "quota": quota_tracker.get_summary()})

        elif path == "/api/queue/add":
            raw_items = body.get("items")
            if not isinstance(raw_items, list):
                raw_items = [body]
            added = []
            for entry in raw_items:
                if not isinstance(entry, dict):
                    continue
                prompt_text = (entry.get("prompt") or entry.get("idea") or "").strip()
                if not prompt_text:
                    continue
                added.append(queue_mgr.add_item(
                    prompt=prompt_text,
                    voiceover_language=entry.get("voiceover_language") or "Hindi",
                    subtitle_language=entry.get("subtitle_language") or entry.get("voiceover_language") or "Hindi",
                    duration=entry.get("duration") or "3-5 minutes",
                    aspect_ratio=entry.get("aspect_ratio") or "9:16",
                    style=entry.get("style") or "Historical documentary",
                ))
            if not added:
                self.send_json({"success": False, "error": "Please enter at least one prompt."}, 400)
                return
            _ensure_queue_worker()
            self.send_json({"success": True, "added": added, "items": queue_mgr.list_items()})

        elif path == "/api/queue/reorder":
            ordered_ids = body.get("ordered_ids") or []
            if not isinstance(ordered_ids, list):
                self.send_json({"success": False, "error": "ordered_ids must be a list."}, 400)
                return
            items = queue_mgr.reorder_items([str(x) for x in ordered_ids])
            self.send_json({"success": True, "items": items})

        elif path == "/api/queue/pause":
            global _queue_paused
            _queue_paused = True
            self.send_json({"success": True, "paused": True, "items": queue_mgr.list_items()})

        elif path == "/api/queue/resume":
            _queue_paused = False
            _ensure_queue_worker()
            self.send_json({"success": True, "paused": False, "items": queue_mgr.list_items()})

        elif path == "/api/queue/clear-finished":
            removed = queue_mgr.clear_finished()
            self.send_json({"success": True, "removed": removed, "items": queue_mgr.list_items()})

        elif path == "/api/settings":
            try:
                saved = save_settings(body)
                output_dir = Path(saved.get("output_folder", pm.base_dir)).expanduser()
                if not output_dir.is_absolute():
                    output_dir = BASE_DIR / output_dir
                output_dir.mkdir(parents=True, exist_ok=True)
                for manager in (pm, job_mgr.pm, download_watcher.pm):
                    manager.base_dir = output_dir
            except (OSError, ValueError) as e:
                self.send_json({"error": f"Could not save settings: {e}"}, 400)
                return
            self.send_json(saved)

        else:
            self.send_json({"error": "Endpoint not found"}, 404)

    def do_PUT(self):
        url = urllib.parse.urlparse(self.path)
        path = url.path
        body = self.read_body()

        if path.startswith("/api/projects/") and len(path.split("/")) == 4:
            proj_id = path.split("/")[3]
            if not pm.get_project(proj_id):
                self.send_json({"error": "Project not found"}, 404)
                return
            if not isinstance(body, dict) or body.get("id") != proj_id:
                self.send_json({"error": "Project update must be a complete project object with a matching ID."}, 400)
                return
            saved = pm.save_project(proj_id, body)
            self.send_json(saved)
        else:
            self.send_json({"error": "Endpoint not found"}, 404)

    def do_DELETE(self):
        url = urllib.parse.urlparse(self.path)
        path = url.path
        if path.startswith("/api/projects/") and len(path.split("/")) == 4:
            proj_id = path.split("/")[3]
            active_thread = _production_threads.get(proj_id)
            if active_thread and active_thread.is_alive():
                self.send_json({"error": "Cannot delete a project while production is running."}, 409)
                return
            if pm.delete_project(proj_id):
                self.send_json({"success": True, "deleted": proj_id})
            else:
                self.send_json({"error": "Project not found"}, 404)
        elif path.startswith("/api/queue/") and len(path.split("/")) == 4:
            item_id = path.split("/")[3]
            if queue_mgr.remove_item(item_id):
                self.send_json({"success": True, "removed": item_id, "items": queue_mgr.list_items()})
            else:
                self.send_json({"success": False, "error": "Item not found or currently running."}, 404)
        else:
            self.send_json({"error": "Endpoint not found"}, 404)

    def read_body(self):
        length = int(self.headers.get('Content-Length', 0))
        if length > 0:
            raw = self.rfile.read(length).decode('utf-8')
            try:
                return json.loads(raw)
            except Exception:
                return {}
        return {}

    def send_json(self, data, code=200):
        res = json.dumps(data, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(res)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(res)

    def serve_file(self, path: Path, content_type: str):
        if path.exists():
            with open(path, "rb") as f:
                content = f.read()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
        else:
            self.send_error(404, "File not found")

    def serve_video_file(self, path: Path):
        if not path.exists() or not path.is_file():
            self.send_error(404, "Video not found")
            return
        file_size = path.stat().st_size
        range_header = self.headers.get("Range")
        if range_header and range_header.startswith("bytes="):
            byte_range = range_header.replace("bytes=", "").split(",")[0].strip()
            start_s, end_s = (byte_range.split("-") + [""])[:2]
            start = int(start_s) if start_s else 0
            end = int(end_s) if end_s else file_size - 1
            end = min(end, file_size - 1)
            if start > end or start >= file_size:
                self.send_error(416, "Requested Range Not Satisfiable")
                return
            chunk_len = end - start + 1
            with open(path, "rb") as f:
                f.seek(start)
                data = f.read(chunk_len)
            self.send_response(206)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
            self.send_header("Content-Length", str(chunk_len))
            self.end_headers()
            self.wfile.write(data)
        else:
            with open(path, "rb") as f:
                content = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

    def serve_static(self, path: Path):
        try:
            path.resolve().relative_to(WEB_DIR.resolve())
        except ValueError:
            self.send_error(404, "File not found")
            return
        content_type = "text/plain"
        if path.suffix == ".css":
            content_type = "text/css"
        elif path.suffix == ".js":
            content_type = "application/javascript"
        elif path.suffix == ".svg":
            content_type = "image/svg+xml"
        self.serve_file(path, content_type)

def run_server(port=8505):
    server = ThreadingHTTPServer(("127.0.0.1", port), StudioAPIHandler)
    print(f"🎬 AI Documentary Automation Studio running at http://127.0.0.1:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()

if __name__ == "__main__":
    run_server()
