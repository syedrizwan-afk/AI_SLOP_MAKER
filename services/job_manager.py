import asyncio
import threading
import time
from datetime import datetime
from typing import Dict, List, Callable
from core.project_manager import ProjectManager

class VideoJobManager:
    """
    Manages scene-by-scene video generation jobs, retries,
    execution logs, and desktop status alerts.
    """
    def __init__(self):
        self.pm = ProjectManager()
        self.active_jobs = {} # scene_id -> status
        self.logs = []

    def log(self, project_id: str, message: str, level: str = "INFO"):
        entry = {
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "level": level,
            "message": message
        }
        self.logs.append(entry)
        
        proj = self.pm.get_project(project_id)
        if proj:
            if "logs" not in proj:
                proj["logs"] = []
            proj["logs"].append(entry)
            self.pm.save_project(project_id, proj)

    def get_project_jobs(self, project_id: str):
        proj = self.pm.get_project(project_id)
        if not proj:
            return []
        
        # Ensure each storyboard scene has a corresponding generation job record
        jobs = proj.get("generation_jobs", [])
        storyboard = proj.get("storyboard", [])
        
        if not jobs and storyboard:
            for scene in storyboard:
                sc_num = scene.get("scene_number", 1)
                jobs.append({
                    "scene_number": sc_num,
                    "title": f"Scene {sc_num}: {scene.get('on_screen_text', '')}",
                    "prompt": scene.get("gemini_prompt", ""),
                    "status": "Waiting for approval", # Waiting for approval, Approved, Ready, Generating, Completed, Failed
                    "output_file": f"scene_{sc_num:02d}.mp4",
                    "error": None,
                    "retries": 0,
                    "updated_at": datetime.now().isoformat()
                })
            proj["generation_jobs"] = jobs
            self.pm.save_project(project_id, proj)
            
        return jobs

    def update_job_status(self, project_id: str, scene_number: int, status: str, error: str = None):
        proj = self.pm.get_project(project_id)
        if not proj:
            return False
            
        jobs = proj.get("generation_jobs", [])
        for j in jobs:
            if j.get("scene_number") == scene_number:
                j["status"] = status
                j["updated_at"] = datetime.now().isoformat()
                if error:
                    j["error"] = error
                if status == "Generating":
                    j["retries"] = j.get("retries", 0) + 1
                break
                
        proj["generation_jobs"] = jobs
        self.log(project_id, f"Scene {scene_number} status updated to: {status}")
        self.pm.save_project(project_id, proj)
        return True

    def retry_job(self, project_id: str, scene_number: int):
        self.update_job_status(project_id, scene_number, "Ready for generation", error=None)
        self.log(project_id, f"Scene {scene_number} queued for retry.")
        return True
