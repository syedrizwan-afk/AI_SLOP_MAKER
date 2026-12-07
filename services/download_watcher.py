import os
import shutil
import time
from pathlib import Path
from core.project_manager import ProjectManager
from services.watermark_cropper import VideoWatermarkCropper

class AutoDownloadWatcher:
    """
    Monitors the user's Downloads directory (and common alternate locations)
    for newly downloaded Gemini video files, moves them to the project's
    scene video directory, watermark-crops them, and cleans up.
    """

    def __init__(self):
        self.downloads_dir = Path.home() / "Downloads"
        self.alternate_dirs = [
            Path.home() / "Videos",
            Path.home() / "Desktop",
        ]
        self.pm = ProjectManager()
        self.cropper = VideoWatermarkCropper()

    def _find_recent_video(self, search_window_seconds: int = 600):
        """
        Scan Downloads folder (and alternates) for the most recently modified
        mp4/webm file within `search_window_seconds`.
        Returns the Path or None.
        """
        now = time.time()
        candidates = []

        search_dirs = [self.downloads_dir] + self.alternate_dirs
        for d in search_dirs:
            if not d.exists():
                continue
            for pattern in ("*.mp4", "*.webm", "*.MP4", "*.WEBM"):
                for f in d.glob(pattern):
                    try:
                        mtime = f.stat().st_mtime
                        if now - mtime < search_window_seconds:
                            candidates.append((mtime, f))
                    except Exception:
                        pass

        if not candidates:
            return None
        candidates.sort(key=lambda x: x[0], reverse=True)
        return candidates[0][1]

    def process_new_download(self, project_id: str, scene_number: int = 1,
                             search_window_seconds: int = 600) -> dict:
        """
        Find the latest recent video download, move it to the project
        video folder as scene_{scene_number:02d}.mp4, and crop watermark.
        """
        latest_file = self._find_recent_video(search_window_seconds)
        if not latest_file:
            return {
                "success": False,
                "error": (
                    f"No video file found in Downloads (or Desktop/Videos) "
                    f"within the last {search_window_seconds // 60} minutes. "
                    "Please download the video from Gemini first, then click this button."
                )
            }

        target_dir = self.pm.base_dir / project_id / "video"
        target_dir.mkdir(parents=True, exist_ok=True)
        dest_raw   = target_dir / f"raw_scene_{scene_number:02d}.mp4"
        dest_clean = target_dir / f"scene_{scene_number:02d}.mp4"

        try:
            shutil.move(str(latest_file), str(dest_raw))

            crop_res = self.cropper.crop_watermark(
                input_path=str(dest_raw),
                output_path=str(dest_clean),
                crop_percent=6.0,
                delete_original=False
            )
            if not crop_res.get("success"):
                return {"success": False, "error": crop_res.get("error", "Watermark crop failed.")}

            # The cropper renames the clean file back onto the source path when
            # delete_original=True, which would leave no scene_XX.mp4 for the
            # video assembler. Delete the raw file ourselves instead.
            dest_raw.unlink(missing_ok=True)

            return {
                "success": True,
                "scene_number": scene_number,
                "source_file": str(latest_file),
                "file_path": str(dest_clean),
                "message": (
                    f"Scene {scene_number} imported from {latest_file.name}, "
                    "watermark cropped, raw file deleted!"
                )
            }
        except Exception as e:
            return {"success": False, "error": str(e)}
