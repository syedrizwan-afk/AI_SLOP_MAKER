"""
gemini_dispatcher.py  —  Standalone Playwright script
=====================================================
Launched as a subprocess by the backend server.
Receives arguments via a JSON "task file" written by the backend.

Flow:
  1. Open visible Chrome with the persistent gemini_profile (already logged in)
  2. Navigate to https://gemini.google.com/app
  3. Enable the "Videos" tool and set 9:16 aspect ratio
  4. Paste the scene prompt and click Send
  5. Wait for the generation spinner to disappear (up to 360 s)
  6. Click the Download button, intercept the download, save to project/video/
  7. Crop watermark (6 %) and delete raw file
  8. Write final status back to the task JSON file (success/error)

Usage (called by backend):
    python services/gemini_dispatcher.py <task_file.json>

Notes:
  * On Windows we launch the installed Google Chrome via channel="chrome"
    instead of Playwright's bundled Chromium. This avoids "Executable doesn't
    exist" crashes when the Playwright package and browser revisions differ.
  * All scene dispatchers share one persistent profile, so a lock file keeps
    them from opening the same profile concurrently.
"""

import os
import sys
import json
import time
import shutil
import subprocess
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

TASK_FILE = sys.argv[1] if len(sys.argv) > 1 else None
LOCK_TIMEOUT = 30 * 60  # max time a scene waits for the shared browser profile


def update_status(task: dict, status: str, message: str, extra: dict = None, log_stdout: bool = True):
    task["status"] = status
    task["message"] = message
    if extra:
        task.update(extra)
    if TASK_FILE:
        tmp_path = Path(TASK_FILE).with_suffix(".tmp")
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(task, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, TASK_FILE)
    if log_stdout:
        print(f"[gemini_dispatcher] [{status}] {message}", flush=True)


def _capture_preview(page, output_dir: Path):
    """Save an atomic live screenshot of the Gemini page for UI visual feedback."""
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        final_png = output_dir / "gemini_live_preview.png"
        tmp_png = output_dir / f".gemini_live_preview.{os.getpid()}.tmp.png"
        page.screenshot(path=str(tmp_png), timeout=5000)
        os.replace(tmp_png, final_png)
    except Exception:
        pass


def _pid_alive(pid: int) -> bool:
    """Check whether a process is alive without signalling it (safe on Windows)."""
    if os.name == "nt":
        try:
            out = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}"],
                capture_output=True, text=True, timeout=10,
            ).stdout
            return str(pid) in out
        except Exception:
            return True  # assume alive; never break a valid lock
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True


def acquire_profile_lock(profile_dir: Path, task: dict) -> Path:
    """Serialise dispatchers that share the same Gemini Chrome profile."""
    profile_dir.mkdir(parents=True, exist_ok=True)
    lock_path = profile_dir / ".dispatcher.lock"
    start = time.time()
    waiting_announced = False

    while True:
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, str(os.getpid()).encode("ascii"))
            finally:
                os.close(fd)
            return lock_path
        except FileExistsError:
            try:
                owner_pid = int(lock_path.read_text(encoding="ascii").strip())
            except Exception:
                owner_pid = 0
            if owner_pid == 0 or not _pid_alive(owner_pid):
                # Stale lock left behind by a killed or crashed dispatcher.
                try:
                    lock_path.unlink()
                except OSError:
                    pass
                continue

            if not waiting_announced:
                update_status(
                    task, "queued",
                    "Another scene is using the Gemini browser. Waiting for it to finish…"
                )
                waiting_announced = True

            if time.time() - start > LOCK_TIMEOUT:
                raise RuntimeError(
                    f"Timed out after {LOCK_TIMEOUT // 60} min waiting for the Gemini browser."
                )
            time.sleep(3)


def release_profile_lock(lock_path: Path):
    try:
        owner_pid = int(lock_path.read_text(encoding="ascii").strip())
    except Exception:
        owner_pid = -1
    if owner_pid == os.getpid():
        try:
            lock_path.unlink()
        except OSError:
            pass


def crop_video(raw_path: str, clean_path: str):
    """Crop the bottom 6 % watermark using the project's shared cropper."""
    from services.watermark_cropper import VideoWatermarkCropper

    result = VideoWatermarkCropper().crop_watermark(
        input_path=str(raw_path),
        output_path=str(clean_path),
        crop_position="bottom",
        crop_percent=6.0,
        delete_original=False,
    )
    if not result.get("success"):
        raise RuntimeError(result.get("error", "Watermark crop failed."))
    Path(raw_path).unlink(missing_ok=True)


def _place_gemini_on_smaller_display():
    """Place Gemini Chrome on the smaller display without stealing focus or cursor."""
    try:
        from services.gemini_browser import place_gemini_on_smaller_display
        place_gemini_on_smaller_display()
    except Exception:
        pass


def _dismiss_overlays(page):
    """Close any blocking Material CDK overlay / onboarding Lottie modal."""
    for sel in (
        "button:has-text('Try it')",
        "button:has-text('Got it')",
        "button:has-text('No thanks')",
        "button[aria-label='Close']",
        "button[aria-label='Dismiss']",
    ):
        try:
            btn = page.locator(sel).first
            if btn.count() > 0 and btn.is_visible(timeout=400):
                btn.click()
                page.wait_for_timeout(400)
        except Exception:
            pass
    try:
        if page.locator(".cdk-overlay-container svg, .cdk-overlay-backdrop").count() > 0:
            page.keyboard.press("Escape")
            page.wait_for_timeout(300)
    except Exception:
        pass


def run():
    if not TASK_FILE or not Path(TASK_FILE).exists():
        print("ERROR: No task file provided or found.", flush=True)
        sys.exit(1)

    with open(TASK_FILE, "r", encoding="utf-8") as f:
        task = json.load(f)

    prompt        = task.get("prompt", "")
    project_id    = task.get("project_id", "")
    scene_number  = int(task.get("scene_number", 1))
    aspect_ratio  = task.get("aspect_ratio", "9:16")
    chat_url      = (task.get("chat_url") or "").strip()
    output_dir    = Path(task.get("output_dir", "."))
    profile_dir   = Path(task.get("profile_dir", "."))

    output_dir.mkdir(parents=True, exist_ok=True)
    raw_out   = output_dir / f"raw_scene_{scene_number:02d}.mp4"
    clean_out = output_dir / f"scene_{scene_number:02d}.mp4"

    update_status(task, "launching", "Opening Gemini in Chrome with saved login profile…")

    ctx = None
    page = None
    lock_path = None

    try:
        from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout  # noqa: F401

        lock_path = acquire_profile_lock(profile_dir, task)

        with sync_playwright() as p:
            # Chrome is launched independently with a persistent profile and
            # CDP enabled. Disconnecting this short-lived worker no longer
            # closes the user's Gemini window.
            from services.gemini_browser import ensure_gemini_browser, DEBUG_PORT
            ensure_gemini_browser(profile_dir)
            browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{DEBUG_PORT}", timeout=30000)
            if not browser.contexts:
                raise RuntimeError("Gemini Chrome has no available browser context.")
            ctx = browser.contexts[0]
            pages = ctx.pages
            page = next((candidate for candidate in pages if "gemini.google.com" in candidate.url), None)
            if page is None:
                page = pages[0] if pages else ctx.new_page()

            # ── STEP 1: Navigate to project's dedicated Gemini video chat ─
            _place_gemini_on_smaller_display()
            target_url = chat_url if (chat_url and "/app/" in chat_url) else "https://gemini.google.com/app"
            already_on_chat = bool(chat_url and "/app/" in chat_url and chat_url.rstrip("/") in page.url)
            if already_on_chat:
                update_status(task, "navigating", "Reusing project's dedicated Gemini video chat…")
                page.wait_for_timeout(800)
            else:
                update_status(task, "navigating", f"Opening Gemini video chat ({target_url}) on smaller display…")
                page.goto(target_url, wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(2500)
            _place_gemini_on_smaller_display()

            # ── STEP 2: Check login ───────────────────────────────────────
            def login_required():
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
                update_status(task, "waiting_for_login", "Sign in to Google in the open Gemini window; automation will resume when sign-in finishes.")
                login_deadline = time.time() + 10 * 60
                while time.time() < login_deadline and login_required():
                    page.wait_for_timeout(2000)
                if login_required():
                    raise RuntimeError("Gemini sign-in was not completed within 10 minutes.")

            # Wait for prompt bar hydration
            try:
                page.locator("rich-textarea div[contenteditable='true'], div[contenteditable='true']").first.wait_for(
                    state="visible", timeout=20000
                )
            except Exception:
                pass
            update_status(task, "ready", "Gemini loaded and logged in.", {"dispatcher_step": "ready"})
            page.wait_for_timeout(1200)
            _dismiss_overlays(page)
            _capture_preview(page, output_dir)

            # Switch off 'Neon' if active to avoid transient Gemini errors
            try:
                mode_btn = page.locator("button[aria-label*='Open mode picker']").first
                if mode_btn.count() > 0 and mode_btn.is_visible(timeout=1500):
                    if "neon" in (mode_btn.inner_text() or "").lower():
                        mode_btn.click()
                        page.wait_for_timeout(500)
                        for target in ("Everyday help", "Hydrogen", "Auto"):
                            opt = page.locator(f"text='{target}'").first
                            if opt.count() > 0 and opt.is_visible(timeout=1000):
                                opt.click()
                                page.wait_for_timeout(500)
                                break
            except Exception:
                pass

            # ── STEP 3: Open '+' ('Upload & tools') -> 'More tools' -> 'Create video' ──
            update_status(task, "enabling_video", "Enabling Video generation tool…", {"dispatcher_step": "enabling_video"})

            video_already_selected = False
            try:
                if page.locator("button[aria-label='Deselect Videos']").first.is_visible(timeout=800):
                    video_already_selected = True
            except Exception:
                pass

            if not video_already_selected:
                opened = False
                for plus_sel in (
                    "button[aria-label='Upload & tools']",
                    "button:has-text('Tools')",
                    "button[aria-label*='Tools']",
                    "button[jsname='bQeVPb']",
                ):
                    try:
                        pbtn = page.locator(plus_sel).first
                        if pbtn.is_visible(timeout=2000):
                            pbtn.click()
                            page.wait_for_timeout(700)
                            opened = True
                            break
                    except Exception:
                        pass

                if opened:
                    # Hover 'More tools' if present to expand submenu
                    try:
                        mt = page.locator("[role='menuitem']:has-text('More tools')").first
                        if mt.is_visible(timeout=2000):
                            mt.hover()
                            page.wait_for_timeout(800)
                    except Exception:
                        pass

                    for v_sel in (
                        "[role='menuitemcheckbox']:has-text('Create video')",
                        "[role='menuitem']:has-text('Create video')",
                        "button:has-text('Create videos')",
                        "[role='menuitem']:has-text('Create videos')",
                        "text='Create video'",
                        "button:has-text('Videos')",
                    ):
                        try:
                            opt = page.locator(v_sel).first
                            if opt.is_visible(timeout=2000):
                                opt.click()
                                page.wait_for_timeout(1000)
                                break
                        except Exception:
                            pass

            # Dismiss onboarding modal ('Create videos With Gemini Omni' -> 'Try it') if shown
            try:
                try_btn = page.locator("button:has-text('Try it')").first
                if try_btn.is_visible(timeout=1500):
                    try_btn.click()
                    page.wait_for_timeout(800)
            except Exception:
                pass

            # ── STEP 4: Set requested aspect ratio ('Portrait (9:16)' / 'Landscape (16:9)') ──
            desired_option = "Portrait (9:16)" if aspect_ratio == "9:16" else "Landscape (16:9)"
            try:
                ar_btn = page.locator("button[aria-label^='Aspect ratio']").first
                if ar_btn.is_visible(timeout=2000):
                    current_ar = (ar_btn.get_attribute("aria-label") or "") + " " + (ar_btn.inner_text() or "")
                    if aspect_ratio not in current_ar:
                        ar_btn.click()
                        page.wait_for_timeout(500)
                        for opt_sel in (
                            f"[role='menuitemradio']:has-text('{desired_option}')",
                            f"gem-menu-item:has-text('{desired_option}')",
                            f"text='{desired_option}'",
                            f"text='{aspect_ratio}'",
                        ):
                            opt = page.locator(opt_sel).first
                            if opt.count() > 0 and opt.is_visible(timeout=1500):
                                opt.click()
                                page.wait_for_timeout(600)
                                break
            except Exception:
                pass

            # Record pre-submit counts so we only wait for the NEW response
            initial_video_count = page.locator("video").count()
            initial_resp_count = page.locator("model-response").count()
            download_btn_selectors = [
                "button[aria-label*='Download']",
                "button[aria-label*='download']",
                "a[download]",
                "button:has-text('Download')",
                "[jsname*='download']",
                "button[data-action='download']",
            ]
            initial_dl_count = sum(page.locator(s).count() for s in download_btn_selectors)

            # ── STEP 5: Type / paste prompt into input box ────────────────
            update_status(task, "typing_prompt", f"Typing scene {scene_number} prompt into Gemini…", {"dispatcher_step": "typing_prompt"})
            try:
                page.keyboard.press("Escape")
                page.wait_for_timeout(200)
            except Exception:
                pass

            input_selectors = [
                "rich-textarea div[contenteditable='true']",
                "div[contenteditable='true']",
                "rich-textarea",
                "textarea",
                ".ql-editor",
                "[aria-label*='Gemini']",
                "p.ql-align-justify",
            ]
            clean_prompt = " ".join(prompt.split())
            input_found = False
            for sel in input_selectors:
                try:
                    inp = page.locator(sel).first
                    if inp.is_visible(timeout=3000):
                        try:
                            inp.click(timeout=4000)
                        except Exception:
                            inp.click(force=True)
                        page.wait_for_timeout(400)
                        page.keyboard.press("Control+a")
                        page.keyboard.press("Delete")
                        page.wait_for_timeout(200)
                        page.keyboard.insert_text(clean_prompt)
                        input_found = True
                        break
                except Exception:
                    pass

            if not input_found:
                clip_proc = subprocess.Popen(
                    ["clip.exe"], stdin=subprocess.PIPE, text=True, encoding="utf-8"
                )
                clip_proc.communicate(input=clean_prompt)
                page.keyboard.press("Control+v")
                page.wait_for_timeout(800)

            page.wait_for_timeout(800)
            _capture_preview(page, output_dir)

            # ── STEP 6: Click Send ────────────────────────────────────────
            update_status(task, "sending", "Submitting prompt to Gemini…", {"dispatcher_step": "sending"})
            send_selectors = [
                "button[aria-label='Send message']",
                "button[aria-label='Submit']",
                "button[jsname='Qxaajb']",
                "button.send-button",
                "button[type='submit']",
                "mat-icon:has-text('send')",
            ]
            sent = False
            for sel in send_selectors:
                try:
                    sb = page.locator(sel).first
                    if sb.is_visible(timeout=1500) and sb.is_enabled(timeout=1500):
                        sb.click()
                        sent = True
                        break
                except Exception:
                    pass

            if not sent:
                page.keyboard.press("Enter")

            prompted_at = time.strftime("%H:%M:%S")
            page.wait_for_timeout(2000)
            _capture_preview(page, output_dir)
            current_gemini_url = page.url
            saved_chat_url = current_gemini_url if ("/app/" in current_gemini_url and len(current_gemini_url.split("/app/")[-1].strip("/")) >= 6) else chat_url
            print(f"[gemini_dispatcher] Scene {scene_number} PROMPTED at {prompted_at} -> {current_gemini_url}", flush=True)
            update_status(
                task, "generating",
                f"Scene {scene_number} prompt received by Gemini at {prompted_at}! Rendering video…",
                {
                    "elapsed_seconds": 0,
                    "prompted_at": prompted_at,
                    "dispatcher_step": "prompt_sent",
                    "gemini_url": current_gemini_url,
                    "chat_url": saved_chat_url,
                    "gemini_text": "Prompt submitted to Gemini, starting render…",
                }
            )

            # ── STEP 7: Wait for generation to finish ─────────────────────
            generation_timeout = 420
            start = time.time()
            generation_done = False

            transient_capacity_phrases = (
                "high traffic",
                "at full capacity",
                "try again later",
                "something went wrong",
                "encountering an error",
                "encountered an error",
                "too many requests",
            )
            hard_limit_phrases = (
                "you've reached your limit",
                "reached your limit",
                "reached the limit",
                "limit reached",
                "limit reset",
                "limit resets",
                "wait for your limit",
                "until your limit",
                "video generation limit",
                "daily limit",
                "try again tomorrow",
                "come back tomorrow",
                "can't generate that video",
                "can't generate more videos",
                "unable to generate",
                "cannot generate videos",
                "can't create that video",
                "hard time fulfilling",
            )

            last_logged_text = ""
            last_heartbeat = -20
            last_preview_ts = 0.0
            while time.time() - start < generation_timeout:
                if page.url != current_gemini_url and "/app/" in page.url:
                    current_gemini_url = page.url
                    task["chat_url"] = current_gemini_url
                    print(f"[gemini_dispatcher] Scene {scene_number} chat URL: {current_gemini_url}", flush=True)

                current_dl_count = sum(page.locator(s).count() for s in download_btn_selectors)
                if current_dl_count > initial_dl_count:
                    generation_done = True
                    break

                if page.locator("video").count() > initial_video_count:
                    try:
                        vid_ready = page.evaluate("""() => {
                            const vids = Array.from(document.querySelectorAll('video'));
                            if (!vids.length) return false;
                            const v = vids[vids.length - 1];
                            return v.readyState >= 1 && Number.isFinite(v.duration) && v.duration >= 2.0;
                        }""")
                        if vid_ready:
                            generation_done = True
                            break
                    except Exception:
                        pass

                # Read live Gemini response/status text & fast-fail on capacity/refusal
                # Only inspect a NEW model-response (index >= initial_resp_count) so an old
                # error message from a prior attempt in the same chat never triggers a false fail.
                live_gemini_text = ""
                try:
                    resp_locator = page.locator("model-response")
                    resp_count = resp_locator.count()
                    last_resp = None
                    if resp_count > initial_resp_count:
                        last_resp = resp_locator.last
                    elif initial_resp_count == 0:
                        mc_locator = page.locator("message-content")
                        if mc_locator.count() > 0:
                            last_resp = mc_locator.last
                    if last_resp is not None and last_resp.is_visible(timeout=300):
                        raw_resp = last_resp.inner_text().strip()
                        if raw_resp.lower().startswith("gemini said"):
                            raw_resp = raw_resp[len("gemini said"):].strip()
                        live_gemini_text = " ".join(raw_resp.split())[:220]
                        resp_text = raw_resp.lower()
                        for err_phrase in transient_capacity_phrases:
                            if err_phrase in resp_text:
                                try:
                                    from services.quota_tracker import GeminiQuotaTracker
                                    GeminiQuotaTracker().record_limit_event(raw_resp, is_hard_limit=False)
                                except Exception:
                                    pass
                                raise RuntimeError(f"Gemini reported: {raw_resp[:250]}")
                        for err_phrase in hard_limit_phrases:
                            if err_phrase in resp_text:
                                try:
                                    from services.quota_tracker import GeminiQuotaTracker
                                    qt = GeminiQuotaTracker()
                                    qt.record_limit_event(
                                        raw_resp,
                                        is_hard_limit=True,
                                        reset_at_ts=qt.parse_reset_timestamp(raw_resp),
                                    )
                                except Exception:
                                    pass
                                raise RuntimeError(f"Gemini reported: {raw_resp[:250]}")
                except RuntimeError:
                    raise
                except Exception:
                    pass

                elapsed = int(time.time() - start)
                if time.time() - last_preview_ts >= 8.0:
                    _capture_preview(page, output_dir)
                    last_preview_ts = time.time()
                status_changed = bool(live_gemini_text and live_gemini_text != last_logged_text)
                should_log = status_changed or (elapsed - last_heartbeat >= 20)
                if status_changed:
                    last_logged_text = live_gemini_text
                if should_log:
                    last_heartbeat = elapsed
                display_msg = (
                    f"Generating Scene {scene_number} ({elapsed}s) — Gemini: {live_gemini_text}"
                    if live_gemini_text
                    else f"Generating Scene {scene_number} in Gemini… ({elapsed}s elapsed)"
                )
                update_status(
                    task,
                    "generating",
                    display_msg,
                    {
                        "elapsed_seconds": elapsed,
                        "dispatcher_step": "generating",
                        "gemini_url": current_gemini_url,
                        "gemini_text": live_gemini_text or task.get("gemini_text", ""),
                    },
                    log_stdout=should_log,
                )
                time.sleep(4)

            if not generation_done:
                _capture_preview(page, output_dir)
                raise RuntimeError(
                    f"Generation timed out after {generation_timeout}s. "
                    "The video may still be rendering; check Gemini manually."
                )

            _capture_preview(page, output_dir)
            update_status(task, "downloading", f"Scene {scene_number} ready! Downloading video…", {"dispatcher_step": "downloading"})
            page.wait_for_timeout(2000)

            # Hover over the latest video container so overlay download buttons appear
            try:
                latest_vid = page.locator("video").last
                if latest_vid.count() > 0:
                    latest_vid.scroll_into_view_if_needed()
                    latest_vid.hover()
                    page.wait_for_timeout(800)
            except Exception:
                pass

            # ── STEP 8: Click Download and capture file ───────────────────
            downloaded_ok = False
            try:
                with page.expect_download(timeout=45000) as dl_info:
                    download_captured = False
                    for sel in download_btn_selectors:
                        try:
                            loc = page.locator(sel)
                            if loc.count() > 0:
                                db = loc.last
                                if db.is_visible(timeout=2000):
                                    db.click()
                                    download_captured = True
                                    break
                        except Exception:
                            pass

                    if not download_captured:
                        raise RuntimeError("No visible download button found")

                dl = dl_info.value
                if dl:
                    suggested = dl.suggested_filename or f"gemini_scene_{scene_number:02d}.mp4"
                    dl.save_as(str(raw_out))
                    downloaded_ok = raw_out.exists() and raw_out.stat().st_size > 10000
                    update_status(
                        task, "processing",
                        f"Downloaded: {suggested} → cropping watermark…"
                    )
            except Exception:
                downloaded_ok = False

            # Fallback: fetch <video> src directly using authenticated browser context
            if not downloaded_ok:
                vid_src = None
                try:
                    vid_src = page.evaluate("""() => {
                        const vids = Array.from(document.querySelectorAll('video'));
                        if (!vids.length) return null;
                        const v = vids[vids.length - 1];
                        if (v.currentSrc) return v.currentSrc;
                        if (v.src) return v.src;
                        const srcEl = v.querySelector('source');
                        return srcEl ? srcEl.src : null;
                    }""")
                except Exception:
                    vid_src = None

                if vid_src and vid_src.startswith("http"):
                    resp = ctx.request.get(vid_src, timeout=120000)
                    if resp.ok:
                        data_bytes = resp.body()
                        if len(data_bytes) > 10000:
                            raw_out.write_bytes(data_bytes)
                            downloaded_ok = True
                elif vid_src and vid_src.startswith("blob:"):
                    import base64
                    b64_data = page.evaluate("""async (url) => {
                        const r = await fetch(url);
                        const buf = await r.arrayBuffer();
                        const bytes = new Uint8Array(buf);
                        let bin = '';
                        for (let i = 0; i < bytes.byteLength; i += 8192) {
                            bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 8192));
                        }
                        return btoa(bin);
                    }""", vid_src)
                    if b64_data:
                        raw_out.write_bytes(base64.b64decode(b64_data))
                        downloaded_ok = raw_out.exists() and raw_out.stat().st_size > 10000

            if not downloaded_ok:
                raise RuntimeError("Could not capture the generated video download from Gemini.")

            update_status(task, "processing", f"Scene {scene_number} downloaded → cropping watermark…", {"dispatcher_step": "cropping"})

            # ── STEP 9: Crop watermark & verify real video duration ──────
            crop_video(str(raw_out), str(clean_out))
            from services.voiceover_engine import VoiceoverEngine
            target_check = clean_out if clean_out.exists() else raw_out
            clip_dur = VoiceoverEngine().get_media_duration(str(target_check))
            if clip_dur < 2.0:
                target_check.unlink(missing_ok=True)
                raise RuntimeError(
                    f"Downloaded file was only {clip_dur:.2f}s (loading animation instead of full video). Retry scene."
                )

            try:
                from services.quota_tracker import GeminiQuotaTracker
                GeminiQuotaTracker().record_generation(project_id, scene_number)
            except Exception:
                pass

            if clean_out.exists():
                update_status(
                    task, "completed",
                    f"Scene {scene_number} complete ({clip_dur:.1f}s)! Saved to {clean_out}",
                    {"output_path": str(clean_out), "scene_number": scene_number, "dispatcher_step": "completed", "clip_duration": round(clip_dur, 2)},
                )
            else:
                update_status(
                    task, "completed_raw",
                    f"Scene {scene_number} downloaded ({clip_dur:.1f}s, no crop). Check {raw_out}",
                    {"output_path": str(raw_out), "scene_number": scene_number, "dispatcher_step": "completed", "clip_duration": round(clip_dur, 2)},
                )

    except Exception as e:
        if page is not None:
            _capture_preview(page, output_dir)
        update_status(task, "error", f"Dispatcher error: {e}", {"dispatcher_step": "error"})

    finally:
        if page is not None:
            try:
                # Leave the window open briefly so the user can inspect it.
                page.wait_for_timeout(5000)
            except Exception:
                pass
        # Do not close a remote CDP context: Chrome must remain open for the
        # next queued scene and for user account prompts if they appear.
        if lock_path is not None:
            release_profile_lock(lock_path)


def sync_quota_from_open_gemini() -> dict:
    """Inspect any open Gemini tab via CDP (port 9222) for visible video limit/reset notices."""
    from playwright.sync_api import sync_playwright
    from services.quota_tracker import GeminiQuotaTracker

    qt = GeminiQuotaTracker()
    limit_keywords = (
        "limit reset",
        "limit resets",
        "wait for your limit",
        "until your limit",
        "video generation limit",
        "you've reached your limit",
        "reached your limit",
        "reached the limit",
        "limit reached",
        "try again tomorrow",
        "come back tomorrow",
        "can't generate more videos",
    )
    try:
        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp("http://127.0.0.1:9222", timeout=3000)
            for ctx in browser.contexts:
                for pg in ctx.pages:
                    if "gemini.google.com" not in (pg.url or ""):
                        continue
                    try:
                        body_text = pg.locator("body").inner_text(timeout=2000)
                    except Exception:
                        continue
                    for line in body_text.splitlines():
                        clean = " ".join(line.split()).strip()
                        low = clean.lower()
                        if len(clean) >= 12 and any(k in low for k in limit_keywords):
                            qt.record_limit_event(
                                clean,
                                is_hard_limit=True,
                                reset_at_ts=qt.parse_reset_timestamp(clean),
                            )
                            return {"synced": True, "limit_detected": True, "message": clean, "quota": qt.get_summary()}
        return {"synced": True, "limit_detected": False, "quota": qt.get_summary()}
    except Exception as e:
        return {"synced": False, "limit_detected": False, "error": str(e), "quota": qt.get_summary()}


if __name__ == "__main__":
    run()
