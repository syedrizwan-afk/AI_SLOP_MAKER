import re
from typing import List, Dict

class SubtitleGenerator:
    """
    Generates standard, strictly formatted, unicode-compliant SRT subtitles
    synchronized with scene narration timings.
    """
    
    @staticmethod
    def format_timestamp(seconds: float) -> str:
        hrs = int(seconds // 3600)
        mins = int((seconds % 3600) // 60)
        secs = int(seconds % 60)
        millis = int((seconds - int(seconds)) * 1000)
        return f"{hrs:02d}:{mins:02d}:{secs:02d},{millis:03d}"

    @staticmethod
    def parse_time_str(time_str: str) -> float:
        parts = time_str.split(":")
        if len(parts) == 2:
            return int(parts[0]) * 60 + float(parts[1])
        elif len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
        return 0.0

    def generate_srt_from_storyboard(self, storyboard: List[Dict]) -> str:
        """
        Builds standard SRT segments divided into readable lines with accurate timings.
        """
        srt_entries = []
        entry_idx = 1
        
        for scene in storyboard:
            start_sec = self.parse_time_str(scene.get("start_time", "00:00"))
            end_sec = self.parse_time_str(scene.get("end_time", "00:10"))
            narration = scene.get("narration", "").strip()
            
            if not narration:
                continue

            # Split narration into readable chunks (approx 8-12 words or by punctuation)
            sentences = re.split(r'([।!?\.\n]+)', narration)
            chunks = []
            current = ""
            for s in sentences:
                if re.match(r'[।!?\.\n]+', s):
                    current += s
                    if current.strip():
                        chunks.append(current.strip())
                    current = ""
                else:
                    current += s
            if current.strip():
                chunks.append(current.strip())

            if not chunks:
                chunks = [narration]

            duration = max(end_sec - start_sec, 2.0)
            chunk_duration = duration / len(chunks)

            for i, chunk in enumerate(chunks):
                chunk_start = start_sec + (i * chunk_duration)
                chunk_end = min(chunk_start + chunk_duration, end_sec)
                
                start_ts = self.format_timestamp(chunk_start)
                end_ts = self.format_timestamp(chunk_end)
                
                srt_entries.append(f"{entry_idx}\n{start_ts} --> {end_ts}\n{chunk}\n")
                entry_idx += 1

        return "\n".join(srt_entries)

    def resynchronize(self, srt_content: str, time_shift_seconds: float) -> str:
        """
        Resynchronizes subtitles by shifting timestamps forward or backward.
        """
        pattern = r'(\d{2}:\d{2}:\d{2},\d{3}) --> (\d{2}:\d{2}:\d{2},\d{3})'
        
        def shift_ts(ts_str):
            h, m, s_ms = ts_str.split(':')
            s, ms = s_ms.split(',')
            total = int(h)*3600 + int(m)*60 + int(s) + int(ms)/1000.0 + time_shift_seconds
            total = max(0.0, total)
            return self.format_timestamp(total)

        def replace_match(match):
            return f"{shift_ts(match.group(1))} --> {shift_ts(match.group(2))}"

        return re.sub(pattern, replace_match, srt_content)
