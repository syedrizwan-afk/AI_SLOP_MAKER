import os
import sys
import subprocess
import webbrowser
import logging
import time
import threading
from pathlib import Path

class DesktopAppBridge:
    """
    Manages opening and interacting with the native ChatGPT and Gemini desktop apps
    or standalone web-app instances on the user's computer without requiring API subscriptions.
    Supports auto-pasting and auto-submitting prompts directly into active app windows.
    """
    def __init__(self):
        pass

    def get_app_urls(self):
        return {
            "chatgpt_app": "chatgpt://",
            "chatgpt_web": "https://chatgpt.com/",
            "gemini_app": "https://gemini.google.com/app"
        }

    def open_chatgpt_desktop(self, prompt_text: str = None, auto_submit: bool = True) -> dict:
        """
        Copies prompt to clipboard, attempts desktop launch via os.startfile/subprocess,
        and returns fallback URLs so frontend window.open also opens the visible window directly!
        """
        if prompt_text:
            self._copy_to_clipboard(prompt_text)

        method = "Desktop App / Browser Window"
        try:
            os.startfile("chatgpt://")
            method = "chatgpt:// Protocol"
        except Exception:
            try:
                subprocess.Popen(["cmd.exe", "/c", "start", "chrome", "--app=https://chatgpt.com/"], shell=True)
                method = "Chrome App Mode"
            except Exception:
                try:
                    subprocess.Popen(["cmd.exe", "/c", "start", "https://chatgpt.com/"], shell=True)
                    method = "Default Browser"
                except Exception:
                    pass

        # Trigger auto-paste & enter in background
        if prompt_text and auto_submit:
            threading.Thread(target=self._auto_paste_and_submit_windows, args=("ChatGPT", 3.0), daemon=True).start()

        return {
            "success": True,
            "method": method,
            "target_url": "https://chatgpt.com/",
            "app_protocol": "chatgpt://",
            "clipboard_copied": bool(prompt_text),
            "auto_submitted": auto_submit,
            "message": "ChatGPT opened! Prompt copied to your clipboard (Ctrl+V) and auto-injected."
        }

    def open_gemini_desktop(self, prompt_text: str = None, auto_submit: bool = True) -> dict:
        """
        Copies video prompt to clipboard, attempts desktop launch via subprocess,
        and returns fallback URLs so frontend window.open also opens the visible window directly!
        """
        if prompt_text:
            self._copy_to_clipboard(prompt_text)

        method = "Gemini Standalone Window"
        try:
            subprocess.Popen(["cmd.exe", "/c", "start", "chrome", "--app=https://gemini.google.com/app"], shell=True)
            method = "Chrome Standalone App"
        except Exception:
            try:
                subprocess.Popen(["cmd.exe", "/c", "start", "https://gemini.google.com/app"], shell=True)
                method = "Default Browser"
            except Exception:
                pass

        if prompt_text and auto_submit:
            threading.Thread(target=self._auto_paste_and_submit_windows, args=("Gemini", 3.0), daemon=True).start()

        return {
            "success": True,
            "method": method,
            "target_url": "https://gemini.google.com/app",
            "clipboard_copied": bool(prompt_text),
            "auto_submitted": auto_submit,
            "message": "Gemini opened! Scene prompt copied to your clipboard (Ctrl+V) and auto-injected."
        }

    def focus_app_window(self, target: str) -> dict:
        """
        Brings the ChatGPT or Gemini app window to the front so the user can inspect progress.
        """
        window_title = "ChatGPT" if target.lower() == "chatgpt" else "Gemini"
        ps_script = f'''
        $wshell = New-Object -ComObject wscript.shell;
        $found = $wshell.AppActivate("{window_title}");
        if (-not $found) {{
            $wshell.AppActivate("Google Chrome");
        }}
        '''
        try:
            subprocess.run(["powershell", "-Command", ps_script], capture_output=True, text=True, timeout=5)
            return {"success": True, "message": f"Switched focus to {window_title}."}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def _auto_paste_and_submit_windows(self, window_title: str, delay_seconds: float = 3.5):
        """
        Uses Windows WScript.Shell and SendKeys to focus the target app window,
        paste the clipboard contents (Ctrl+V), and press Enter to trigger generation.
        """
        time.sleep(delay_seconds)
        ps_script = f'''
        Add-Type -AssemblyName System.Windows.Forms;
        $wshell = New-Object -ComObject wscript.shell;
        $activated = $wshell.AppActivate("{window_title}");
        if (-not $activated) {{
            $wshell.AppActivate("Google Chrome");
        }}
        Start-Sleep -Milliseconds 600;
        # Paste from clipboard
        [System.Windows.Forms.SendKeys]::SendWait("^{{v}}");
        Start-Sleep -Milliseconds 600;
        # Send Enter to start generation
        [System.Windows.Forms.SendKeys]::SendWait("~");
        '''
        try:
            subprocess.run(["powershell", "-Command", ps_script], capture_output=True, text=True, timeout=10)
        except Exception as e:
            logging.warning(f"Error during auto-paste: {e}")

    def _copy_to_clipboard(self, text: str):
        """
        Copies text to Windows clipboard using clip.exe
        """
        try:
            p = subprocess.Popen(["clip.exe"], stdin=subprocess.PIPE, text=True, encoding="utf-8")
            p.communicate(input=text)
        except Exception as e:
            logging.warning(f"Clipboard copy error: {e}")

