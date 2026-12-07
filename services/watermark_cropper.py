import os
import sys
import subprocess
import json
import logging
import uuid
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
LOCAL_FFMPEG = BASE_DIR / "core" / "ffmpeg.exe"

class VideoWatermarkCropper:
    """
    Detects dimensions, downloads/receives raw Gemini-generated video,
    crops out the bottom watermark bar or corner watermark badge cleanly,
    saves the cropped video, and securely deletes the previous watermarked source.
    """
    def __init__(self):
        if LOCAL_FFMPEG.exists():
            self.ffmpeg_bin = str(LOCAL_FFMPEG)
        else:
            self.ffmpeg_bin = "ffmpeg"

    def get_video_dimensions(self, input_video: str):
        """
        Uses ffmpeg to probe video resolution (width, height).
        """
        cmd = [
            self.ffmpeg_bin,
            "-i", str(input_video)
        ]
        proc = subprocess.run(cmd, stderr=subprocess.PIPE, stdout=subprocess.PIPE, text=True, errors="replace")
        output = proc.stderr
        
        # Look for Stream #... Video: ... 1080x1920 or 720x1280
        import re
        match = re.search(r'Stream #.*Video:.* ([0-9]{3,4})x([0-9]{3,4})', output)
        if match:
            w = int(match.group(1))
            h = int(match.group(2))
            return w, h
        # Default fallback standard vertical 9:16
        return 1080, 1920

    def crop_watermark(self, input_path: str, output_path: str = None, 
                       crop_position: str = "bottom", crop_percent: float = 6.0,
                       delete_original: bool = True) -> dict:
        """
        Crops the watermark from the video.
        - crop_position: 'bottom' (removes bottom footer bar), 'bottom_right' (removes corner watermark), or 'scale_zoom'
        - crop_percent: percentage of height/width to remove (e.g. 5-8% bottom slice)
        - delete_original: if True, immediately removes the original watermarked file after success.
        """
        in_file = Path(input_path).resolve()
        if not in_file.exists():
            return {"success": False, "error": f"Input video file not found: {input_path}"}
        if not isinstance(crop_percent, (int, float)) or not 0 < crop_percent <= 25:
            return {"success": False, "error": "Crop percentage must be greater than 0 and no more than 25."}

        if output_path is None:
            # Generate a clean output name
            out_file = in_file.parent / f"{in_file.stem}_clean{in_file.suffix}"
        else:
            out_file = Path(output_path).resolve()

        out_file.parent.mkdir(parents=True, exist_ok=True)
        same_file = in_file == out_file
        render_file = out_file.with_name(f"{out_file.stem}.{uuid.uuid4().hex}.tmp{out_file.suffix}") if same_file else out_file

        w, h = self.get_video_dimensions(str(in_file))
        
        # Calculate crop filter based on position
        # For standard Gemini / AI video watermarks placed at bottom or bottom-right corner:
        if crop_position == "bottom":
            # Crop away bottom N percent (e.g., 6-7% height) and keep top
            crop_h = int(h * (1.0 - (crop_percent / 100.0)))
            # Ensure even number for h264/yuv420p
            crop_h = crop_h - (crop_h % 2)
            crop_w = w - (w % 2)
            # We crop the top part: crop=w:crop_h:0:0, then optionally re-scale back to target aspect or keep crisp
            filter_str = f"crop={crop_w}:{crop_h}:0:0"
        elif crop_position == "bottom_right":
            # Subtle crop & zoom or corner delogo
            filter_str = f"crop=in_w-10:in_h-50:0:0"
        else:
            # Default slight bottom trim
            crop_h = int(h * 0.94)
            crop_h = crop_h - (crop_h % 2)
            filter_str = f"crop={w}:{crop_h}:0:0"

        cmd = [
            self.ffmpeg_bin,
            "-y", # Overwrite output if exists
            "-i", str(in_file),
            "-vf", filter_str,
            "-c:v", "libx264",
            "-preset", "fast",
            "-crf", "18", # High visual quality
            "-c:a", "copy", # Copy audio track without re-encoding
            str(render_file)
        ]

        try:
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace")
            if res.returncode != 0:
                if render_file != out_file:
                    render_file.unlink(missing_ok=True)
                return {
                    "success": False,
                    "error": f"FFmpeg error (code {res.returncode}): {res.stderr[-500:]}"
                }

            if not render_file.exists() or render_file.stat().st_size == 0:
                if render_file != out_file:
                    render_file.unlink(missing_ok=True)
                return {"success": False, "error": "Cropped output file was not created or is empty."}

            if same_file:
                render_file.replace(out_file)
            elif delete_original:
                in_file.unlink()

            return {
                "success": True,
                "output_video": str(out_file),
                "original_deleted": delete_original and not same_file,
                "original_dimensions": f"{w}x{h}",
                "crop_filter": filter_str,
                "message": f"Successfully cropped watermark and deleted previous watermarked video."
            }

        except Exception as e:
            if render_file != out_file:
                render_file.unlink(missing_ok=True)
            return {"success": False, "error": f"Exception during crop: {str(e)}"}
