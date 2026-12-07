import json
import os
import re
import shutil
import threading
import uuid
from pathlib import Path
from datetime import datetime
from core.config import PROJECTS_DIR, load_settings

_PROJECT_IO_LOCK = threading.RLock()

def sanitize_slug(text: str) -> str:
    slug = re.sub(r'[^a-zA-Z0-9_\-\s]', '', text)
    slug = re.sub(r'[\s\-]+', '_', slug).strip('_')
    if not slug:
        slug = f"project_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    return slug[:40]


def _project_dir(base_dir: Path, project_id: str) -> Path:
    """Resolve a project ID without allowing it to escape the output folder."""
    if not isinstance(project_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", project_id):
        raise ValueError("Invalid project ID")
    return base_dir / project_id

class ProjectManager:
    def __init__(self):
        settings = load_settings()
        self.base_dir = Path(settings.get("output_folder", str(PROJECTS_DIR)))
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def list_projects(self):
        projects = []
        if not self.base_dir.exists():
            return projects
        
        for item in self.base_dir.iterdir():
            if item.is_dir():
                meta_file = item / "project.json"
                if meta_file.exists():
                    try:
                        with open(meta_file, "r", encoding="utf-8") as f:
                            data = json.load(f)
                            projects.append(data)
                    except Exception:
                        pass
        projects.sort(key=lambda x: x.get("updated_at", ""), reverse=True)
        return projects

    def get_project(self, project_id: str):
        with _PROJECT_IO_LOCK:
            try:
                proj_dir = _project_dir(self.base_dir, project_id)
            except ValueError:
                return None
            meta_file = proj_dir / "project.json"
            if meta_file.exists():
                with open(meta_file, "r", encoding="utf-8") as f:
                    return json.load(f)
            return None

    def create_project(self, idea: str, language="Hindi", duration="3-5 minutes", 
                       aspect_ratio="9:16", style="Historical documentary", platform="Facebook"):
        slug = sanitize_slug(idea)
        proj_dir = self.base_dir / slug
        counter = 1
        orig_slug = slug
        while proj_dir.exists():
            slug = f"{orig_slug}_{counter}"
            proj_dir = self.base_dir / slug
            counter += 1

        # Create structured folders as specified in requirement #11
        subdirs = ["research", "script", "storyboard", "assets", "prompts", "subtitles", "video", "metadata"]
        for sd in subdirs:
            (proj_dir / sd).mkdir(parents=True, exist_ok=True)

        now_str = datetime.now().isoformat()
        existing_nums = [
            int(p.get("production_number") or 0)
            for p in self.list_projects()
            if isinstance(p, dict)
        ]
        next_prod_num = max(existing_nums, default=len(existing_nums)) + 1
        project_data = {
            "id": slug,
            "production_number": next_prod_num,
            "title": idea[:60],
            "idea": idea,
            "language": language,
            "duration": duration,
            "aspect_ratio": aspect_ratio,
            "style": style,
            "platform": platform,
            "created_at": now_str,
            "updated_at": now_str,
            "status": "created",
            "current_checkpoint": 1, # 1: Research, 2: Script, 3: Assets, 4: Storyboard/Prompts, 5: Generation
            "checkpoints": {
                "checkpoint_1_research_approved": False,
                "checkpoint_2_script_approved": False,
                "checkpoint_3_assets_approved": False,
                "checkpoint_4_storyboard_approved": False,
                "checkpoint_5_generation_approved": False
            },
            "research": {
                "summary": "",
                "key_facts": [],
                "sources": [],
                "conflicting_information": [],
                "raw_response": ""
            },
            "script": {
                "hindi_script": "",
                "english_script": "",
                "scenes": []
            },
            "storyboard": [],
            "assets": [],
            "prompts": [],
            "subtitles_srt": "",
            "generation_jobs": [],
            "facebook_package": {
                "title": "",
                "caption": "",
                "hashtags": "",
                "pinned_comment": "",
                "thumbnail_text": "",
                "thumbnail_prompt": "",
                "short_description": ""
            },
            "logs": [
                {"timestamp": now_str, "message": "Project workspace initialized successfully."}
            ]
        }

        self.save_project(slug, project_data)
        return project_data

    def get_production_number(self, project_id: str) -> int:
        proj = self.get_project(project_id)
        if proj and isinstance(proj.get("production_number"), int) and proj["production_number"] > 0:
            return proj["production_number"]
        all_projs = sorted(self.list_projects(), key=lambda x: x.get("created_at", ""))
        num = 1
        for idx, p in enumerate(all_projs, start=1):
            if p.get("id") == project_id:
                num = idx
                break
        if proj:
            proj["production_number"] = num
            self.save_project(project_id, proj)
        return num

    def build_final_video_filename(self, project_id: str, voiceover_language: str, subtitle_language: str) -> str:
        """Build `{production_number}-{three_word_title}-{language}-sub_{subtitle_language}.mp4` (Windows-safe, no ':')."""
        proj = self.get_project(project_id) or {}
        prod_num = self.get_production_number(project_id)
        raw_title = (proj.get("title") or proj.get("idea") or project_id).strip()
        # Strip markdown headers, boilerplate prefixes, and illegal Windows filename chars
        clean_title = re.sub(r"^[#\s]*(?:DOCUMENTARY\s+PROJECT\s*:?|CORE\s+IDEA\s*:?)\s*", "", raw_title, flags=re.IGNORECASE)
        clean_title = re.sub(r'[<>:"/\\|?*#]+', " ", clean_title)
        words = [w.strip("._-,!?;:'\"()[]{}") for w in clean_title.split()]
        words = [w for w in words if w][:3]
        if not words:
            fallback = re.sub(r"[^a-zA-Z0-9]+", " ", project_id).split()[:3]
            words = fallback or ["documentary"]
        three_word_title = "_".join(words)
        vo_slug = re.sub(r"[^a-z0-9_]+", "", (voiceover_language or "hindi").strip().lower()) or "hindi"
        sub_slug = re.sub(r"[^a-z0-9_]+", "", (subtitle_language or vo_slug).strip().lower()) or vo_slug
        return f"{prod_num}-{three_word_title}-{vo_slug}-sub_{sub_slug}.mp4"

    def save_project(self, project_id: str, data: dict):
        if not isinstance(data, dict):
            raise ValueError("Project data must be a JSON object")
        with _PROJECT_IO_LOCK:
            proj_dir = _project_dir(self.base_dir, project_id)
            proj_dir.mkdir(parents=True, exist_ok=True)
            data["updated_at"] = datetime.now().isoformat()
            
            meta_file = proj_dir / "project.json"
            tmp_file = proj_dir / f"project.{uuid.uuid4().hex}.tmp"
            with open(tmp_file, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            os.replace(tmp_file, meta_file)

        # Sync files to structured project folders according to requirement #11
        if data.get("research"):
            res_dir = proj_dir / "research"
            res_dir.mkdir(parents=True, exist_ok=True)
            with open(res_dir / "research_report.md", "w", encoding="utf-8") as f:
                f.write(data["research"].get("summary", ""))
            with open(res_dir / "sources.json", "w", encoding="utf-8") as f:
                json.dump(data["research"].get("sources", []), f, indent=2, ensure_ascii=False)

        if data.get("script"):
            sc_dir = proj_dir / "script"
            sc_dir.mkdir(parents=True, exist_ok=True)
            with open(sc_dir / "hindi_script.md", "w", encoding="utf-8") as f:
                f.write(data["script"].get("hindi_script", ""))

        if data.get("storyboard"):
            sb_dir = proj_dir / "storyboard"
            sb_dir.mkdir(parents=True, exist_ok=True)
            with open(sb_dir / "storyboard.json", "w", encoding="utf-8") as f:
                json.dump(data["storyboard"], f, indent=2, ensure_ascii=False)

        if data.get("assets"):
            as_dir = proj_dir / "assets"
            as_dir.mkdir(parents=True, exist_ok=True)
            with open(as_dir / "approved_assets.json", "w", encoding="utf-8") as f:
                json.dump(data["assets"], f, indent=2, ensure_ascii=False)

        if data.get("prompts"):
            pr_dir = proj_dir / "prompts"
            pr_dir.mkdir(parents=True, exist_ok=True)
            with open(pr_dir / "scene_prompts.json", "w", encoding="utf-8") as f:
                json.dump(data["prompts"], f, indent=2, ensure_ascii=False)

        if data.get("subtitles_srt"):
            sub_dir = proj_dir / "subtitles"
            sub_dir.mkdir(parents=True, exist_ok=True)
            with open(sub_dir / "subtitles.srt", "w", encoding="utf-8") as f:
                f.write(data["subtitles_srt"])

        if data.get("facebook_package"):
            meta_dir = proj_dir / "metadata"
            meta_dir.mkdir(parents=True, exist_ok=True)
            fb = data["facebook_package"]
            with open(meta_dir / "facebook_caption.md", "w", encoding="utf-8") as f:
                seo_desc = fb.get("seo_description") or fb.get("caption") or ""
                seo_kw = fb.get("seo_keywords") or ""
                f.write(
                    f"# {fb.get('title', '')}\n\n"
                    f"## Positive SEO-Optimized Facebook Page Description\n{seo_desc}\n\n"
                    f"**SEO Keywords:** {seo_kw}\n\n"
                    f"**Hashtags:** {fb.get('hashtags', '')}\n\n"
                    f"---\nPinned Comment:\n{fb.get('pinned_comment', '')}"
                )
            with open(meta_dir / "thumbnail_prompt.md", "w", encoding="utf-8") as f:
                f.write(f"Thumbnail Text: {fb.get('thumbnail_text')}\nPrompt:\n{fb.get('thumbnail_prompt')}")

        return data

    def delete_project(self, project_id: str):
        proj_dir = _project_dir(self.base_dir, project_id)
        if proj_dir.exists():
            shutil.rmtree(proj_dir)
            return True
        return False
