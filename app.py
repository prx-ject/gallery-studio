"""
Gallery Studio  v1.4
One queue-based desktop GUI for gallery-dl (bundled), instaloader (bundled, Instagram
profiles) and Cyberdrop-DL (external).

v1.4: Cyberdrop-DL: finds a uv/pipx/pip install by itself, detects v9 vs v10 and uses the
      right command, adds cookies and user-agent settings, and reads Cyberdrop-DL's own
      log after each job so blocked or empty runs no longer show as Completed.

v1.3: Check for updates from GitHub (github.com/prx-ject/gallery-studio): a sidebar button,
      an optional check on startup, and one-click install of the exe attached to a release.

v1.2: instaloader engine for Instagram profiles, with its own Settings section
      (login/session, stories, highlights, tagged, fast update) and Auto routing.

v1.1: Settings > gallery-dl now has an optional external gallery-dl executable,
      an "Update to dev" button (runs: gallery-dl --update-to dev) and a version check.

Run from source:  python app.py
Build an .exe:    build.bat
"""
import os
import sys

# ---------------------------------------------------------------------------
# Worker mode: the exe re-launches itself to run the bundled gallery-dl.
# Must run before any GUI imports.
# ---------------------------------------------------------------------------
if len(sys.argv) > 1 and sys.argv[1] in ("--gdl-worker", "--il-worker"):
    try:
        sys.stdout = os.fdopen(1, "w", encoding="utf-8", errors="replace", buffering=1, closefd=False)
        sys.stderr = os.fdopen(2, "w", encoding="utf-8", errors="replace", buffering=1, closefd=False)
    except OSError:
        pass
    if sys.argv[1] == "--gdl-worker":
        sys.argv = ["gallery-dl"] + sys.argv[2:]
        import gallery_dl
        sys.exit(gallery_dl.main() or 0)
    sys.argv = ["instaloader"] + sys.argv[2:]
    from instaloader.__main__ import main as il_main
    sys.exit(il_main() or 0)

import itertools
import json
import queue
import re
import shlex
import shutil
import subprocess
import threading
import time
import tkinter as tk
import urllib.error
import urllib.request
import webbrowser
from collections import deque
from dataclasses import asdict, dataclass
from tkinter import filedialog, messagebox, ttk
from typing import Optional
from urllib.parse import urlparse

import customtkinter as ctk

APP_NAME = "Gallery Studio"
VERSION = "1.4"
CFG_PATH = os.path.join(os.path.expanduser("~"), ".gallery_studio.json")

# palette (matches the dark / purple look)
BG, SIDEBAR, CARD, FIELD = "#0d0d0f", "#111113", "#131316", "#18181c"
BORDER, TEXT, MUTED, DIM = "#2a2a30", "#f2f2f4", "#a0a0ab", "#6c6c78"
ACCENT, ACCENT_H, ACCENT_SOFT, ACCENT_TXT = "#8b5cf6", "#7c4de6", "#271f47", "#a78bfa"
GREEN, RED, AMBER = "#5fd4a0", "#ef6b6b", "#e5b25d"
BTN, BTN_H = "#1c1c21", "#26262c"

CDL_AUTO = "Auto-detect (recommended)"
CDL_V9 = "v9"
CDL_V10 = "v10"
CDL_PRESETS = {
    CDL_V9: "{exe} --download --ui DISABLED -d {dest} {extra} {url}",
    CDL_V10: "{exe} download --ui disabled -d {dest} {extra} {url}",
}
CDL_OLD_PRESET_NAMES = {"v9 (documented flags)": CDL_V9, "v10 (check --help)": CDL_V10}

DEFAULTS = {
    "dest": os.path.join(os.path.expanduser("~"), "Downloads", "GalleryStudio"),
    "engine": "Auto",
    "prescan": True,
    "cookies": "",
    "gdl_extra": "",
    "gdl_exe": "",
    "il_auto": True,
    "il_login": "",
    "il_session": "",
    "il_stories": False,
    "il_highlights": False,
    "il_tagged": False,
    "il_fast": True,
    "il_novideos": False,
    "il_extra": "",
    "cdl_exe": "cyberdrop-dl",
    "cdl_preset": CDL_AUTO,
    "cdl_template": CDL_PRESETS[CDL_V10],
    "cdl_extra": "",
    "cdl_cookies": "",
    "cdl_ua": "",
    "cdl_domains": "cyberdrop, bunkr, gofile, pixeldrain, saint",
    "upd_auto": True,
    "jobs": [],
}


# ------------------------------- helpers -----------------------------------
def fmt_bytes(n: float) -> str:
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{int(n)} B" if unit == "B" else f"{n:.2f} {unit}"
        n /= 1024


def split_args(text: str) -> list:
    text = (text or "").strip()
    if not text:
        return []
    if os.name == "nt":
        return [a.strip('"') for a in shlex.split(text, posix=False)]
    return shlex.split(text)


def worker_cmd(flag: str = "--gdl-worker") -> list:
    if getattr(sys, "frozen", False):
        return [sys.executable, flag]
    return [sys.executable, os.path.abspath(__file__), flag]


def scan_dir(root: str):
    """-> (total_bytes, finished_file_count, newest .part file or None)"""
    total = n = 0
    part = None
    stack = [root]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                            continue
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    total += st.st_size
                    if e.name.endswith(".part"):
                        if part is None or st.st_mtime > part[2]:
                            part = (e.name, st.st_size, st.st_mtime)
                    else:
                        n += 1
        except OSError:
            pass
    return total, n, part


def kill_proc(p):
    if p is None or p.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            p.terminate()
    except Exception:
        pass


def open_path(p: str):
    try:
        if os.name == "nt":
            os.startfile(p)  # noqa
        elif sys.platform == "darwin":
            subprocess.Popen(["open", p])
        else:
            subprocess.Popen(["xdg-open", p])
    except Exception as e:
        messagebox.showerror(APP_NAME, f"Couldn't open folder:\n{e}")


def same_file(a: str, b: str) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return os.path.abspath(a).lower() == os.path.abspath(b).lower()


# ------------------------------ updates ------------------------------------
UPDATE_REPO = "prx-ject/gallery-studio"
REPO_URL = f"https://github.com/{UPDATE_REPO}"
UPDATE_API = f"https://api.github.com/repos/{UPDATE_REPO}/releases/latest"
UPDATE_RAW = f"https://raw.githubusercontent.com/{UPDATE_REPO}/main/app.py"
TRUSTED_DL_HOSTS = ("github.com", "githubusercontent.com")
EXE_NAME = "GalleryStudio.exe"


def parse_version(v: str) -> tuple:
    nums = [int(x) for x in re.findall(r"\d+", v or "")[:3]]
    return tuple(nums + [0] * (3 - len(nums)))


def http_get(url: str, timeout: int = 20) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": f"GalleryStudio/{VERSION}",
                                               "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def fetch_latest() -> dict:
    """Latest published release on GitHub. Falls back to VERSION in app.py on main when there are no releases."""
    try:
        data = json.loads(http_get(UPDATE_API).decode("utf-8"))
        assets = [a for a in data.get("assets", []) if str(a.get("name", "")).lower().endswith(".exe")]
        assets.sort(key=lambda a: a.get("name") != EXE_NAME)
        a = assets[0] if assets else None
        return {"version": data.get("tag_name") or data.get("name") or "0", "notes": (data.get("body") or "").strip(),
                "page": data.get("html_url") or REPO_URL + "/releases",
                "asset_url": a.get("browser_download_url") if a else None,
                "asset_size": int(a.get("size") or 0) if a else 0, "source": "release"}
    except urllib.error.HTTPError as e:
        if e.code == 403:
            raise RuntimeError("GitHub rate limit reached. Try again in an hour.") from None
        if e.code != 404:
            raise RuntimeError(f"GitHub returned HTTP {e.code}.") from None
    src = http_get(UPDATE_RAW).decode("utf-8", "replace")
    m = re.search(r'^VERSION\s*=\s*"([^"]+)"', src, re.M)
    return {"version": m.group(1) if m else "0", "notes": "", "page": REPO_URL, "asset_url": None,
            "asset_size": 0, "source": "main"}


def trusted_url(url: str) -> bool:
    try:
        u = urlparse(url)
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    return u.scheme == "https" and any(host == h or host.endswith("." + h) for h in TRUSTED_DL_HOSTS)


IG_RESERVED = {"p", "reel", "reels", "tv", "stories", "explore", "accounts", "direct", "about",
               "legal", "developer", "web", "challenge", "ar", "emails", "privacy"}
IL_PROGRESS = re.compile(r"^\[\s*(\d+)/\s*(\d+)\]")


def ig_profile(url: str) -> Optional[str]:
    """Username from an instagram.com profile URL, else None (posts/reels/etc. return None)."""
    try:
        u = urlparse(url)
    except ValueError:
        return None
    host = u.netloc.lower().split(":")[0]
    if host != "instagram.com" and not host.endswith(".instagram.com"):
        return None
    parts = [x for x in u.path.split("/") if x]
    if not parts or parts[0].lower() in IG_RESERVED:
        return None
    return parts[0] if re.fullmatch(r"[A-Za-z0-9._]{1,30}", parts[0]) else None


def build_il_cmd(cfg: dict, dest: str, username: str) -> list:
    cmd = worker_cmd("--il-worker") + ["--dirname-pattern", os.path.join(dest, "instagram", "{target}")]
    if cfg.get("il_login"):
        cmd += ["--login", cfg["il_login"]]
    if cfg.get("il_session"):
        cmd += ["--sessionfile", cfg["il_session"]]
    for key, flag in (("il_stories", "--stories"), ("il_highlights", "--highlights"), ("il_tagged", "--tagged"),
                      ("il_fast", "--fast-update"), ("il_novideos", "--no-videos")):
        if cfg.get(key):
            cmd.append(flag)
    cmd += split_args(cfg.get("il_extra", ""))
    return cmd + ["--", username]


def route_engine(url: str, choice: str, domains: str, ig_auto: bool = True) -> str:
    if choice in ("gallery-dl", "cyberdrop-dl", "instaloader"):
        return choice
    if ig_auto and ig_profile(url):
        return "instaloader"
    host = urlparse(url).netloc.lower()
    keys = [k.strip().lower() for k in domains.split(",") if k.strip()]
    return "cyberdrop-dl" if any(k in host for k in keys) else "gallery-dl"


def cdl_candidates() -> list:
    """Places a Cyberdrop-DL install usually ends up (uv tool, pipx, pip --user, python.org installs)."""
    home = os.path.expanduser("~")
    appdata = os.environ.get("APPDATA", os.path.join(home, "AppData", "Roaming"))
    local = os.environ.get("LOCALAPPDATA", os.path.join(home, "AppData", "Local"))
    exe = "cyberdrop-dl.exe" if os.name == "nt" else "cyberdrop-dl"
    out = [os.path.join(home, ".local", "bin", exe)]
    for tool in ("cyberdrop-dl-patched", "cyberdrop-dl"):
        out.append(os.path.join(appdata, "uv", "tools", tool, "Scripts", exe))
        out.append(os.path.join(home, ".local", "share", "uv", "tools", tool, "bin", exe))
        out.append(os.path.join(home, "pipx", "venvs", tool, "Scripts", exe))
    for base in (os.path.join(appdata, "Python"), os.path.join(local, "Programs", "Python")):
        try:
            for d in sorted(os.listdir(base), reverse=True):
                out.append(os.path.join(base, d, "Scripts", exe))
        except OSError:
            pass
    return out


def find_cdl(configured: str) -> Optional[str]:
    configured = (configured or "").strip().strip('"')
    if configured:
        found = shutil.which(configured) or (configured if os.path.isfile(configured) else None)
        if found or configured != "cyberdrop-dl":
            return found
    found = shutil.which("cyberdrop-dl")
    if found:
        return found
    return next((c for c in cdl_candidates() if os.path.isfile(c)), None)


_CDL_VERSION_CACHE = {}


def cdl_version(path: str) -> Optional[tuple]:
    """(major, minor, patch) from `cyberdrop-dl --version`, cached per file. None if it can't be read."""
    try:
        key = (path, os.path.getmtime(path))
    except OSError:
        key = (path, 0)
    if key in _CDL_VERSION_CACHE:
        return _CDL_VERSION_CACHE[key]
    ver = None
    try:
        kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        r = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=60,
                           encoding="utf-8", errors="replace", **kw)
        m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", (r.stdout or "") + (r.stderr or ""))
        if m:
            ver = (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))
    except Exception:  # noqa
        pass
    _CDL_VERSION_CACHE[key] = ver
    return ver


def build_cdl_cmd(cfg: dict, dest: str, url: str, exe: str, ver: Optional[tuple]) -> list:
    preset = CDL_OLD_PRESET_NAMES.get(cfg.get("cdl_preset"), cfg.get("cdl_preset"))
    v10 = ver is None or ver[0] >= 10
    if preset == CDL_AUTO or preset not in CDL_PRESETS:
        template = CDL_PRESETS[CDL_V10 if v10 else CDL_V9]
    else:
        template = cfg.get("cdl_template") or CDL_PRESETS[preset]
        v10 = preset == CDL_V10
    extra = []
    if cfg.get("cdl_cookies"):
        extra += ["--cookies", cfg["cdl_cookies"]]
    if cfg.get("cdl_ua"):
        extra += ["--network.user-agent" if v10 else "--user-agent", cfg["cdl_ua"]]
    extra += split_args(cfg.get("cdl_extra", ""))
    out = []
    for tok in split_args(template):
        if tok == "{extra}":
            out += extra
        else:
            out.append(tok.replace("{exe}", exe).replace("{dest}", dest).replace("{url}", url))
    return out


CDL_LOG_DIR = os.path.join(os.environ.get("APPDATA", os.path.join(os.path.expanduser("~"), "AppData", "Roaming")),
                           "cyberdrop-dl", "Logs")
CDL_ERROR_HINTS = {
    "ddos-guard": "The site's anti-bot protection (DDoS-Guard) blocked Cyberdrop-DL. Add a cookies file and your "
                  "browser's user agent in Settings > Cyberdrop-DL.",
    "cloudflare": "Cloudflare blocked Cyberdrop-DL. Add a cookies file and your browser's user agent in Settings, "
                  "or set up FlareSolverr.",
    "login": "This site needs you to be logged in. Add a cookies file exported from your browser in Settings.",
    "unsupported": "Cyberdrop-DL doesn't support this link. Try the plain album or thread URL, or use gallery-dl.",
    "429": "The site is rate-limiting you. Wait a while and retry.",
}


def read_cdl_report(started: float) -> Optional[dict]:
    """Parse the Run/Download stats and error sections that Cyberdrop-DL writes to downloader.log.
    Returns None if the log wasn't written during this job."""
    path = os.path.join(CDL_LOG_DIR, "downloader.log")
    try:
        if os.path.getmtime(path) < started - 2:
            return None
        with open(path, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return None

    def stat(label):
        m = re.findall(rf"{re.escape(label)}:\s*(\d+)\s*files", text)
        return int(m[-1]) if m else 0

    def section(title):
        out = {}
        i = text.rfind(title + ":")
        if i < 0:
            return out
        for line in text[i:].splitlines()[1:]:
            line = re.sub(r"^\[[^\]]*\]\s*", "", line).strip()
            line = re.sub(r"^(INFO|WARNING|ERROR|DEBUG)\s+", "", line).strip()
            if not line or line.startswith("---"):
                break
            m = re.match(r"-?\s*(.+?):\s*(\d+)$", line)
            if m:
                out[m.group(1)] = int(m.group(2))
        return out

    return {"downloaded": stat("Downloaded"), "failed": stat("Failed"),
            "skipped_prev": stat("Skipped (previously downloaded)"), "skipped_cfg": stat("Skipped (by config)"),
            "scrape_errors": section("Scrape Errors"), "download_errors": section("Download Errors")}


def cdl_hint(errors: dict) -> Optional[str]:
    names = " ".join(errors).lower()
    for key, hint in CDL_ERROR_HINTS.items():
        if key in names:
            return hint
    return None


def bar_text(frac: Optional[float], width: int = 10) -> str:
    if frac is None:
        return "—"
    frac = max(0.0, min(1.0, frac))
    filled = int(round(frac * width))
    return "█" * filled + "░" * (width - filled) + f" {int(frac * 100)}%"


@dataclass
class Job:
    id: int
    url: str
    engine: str
    status: str = "Queued"
    files: int = 0
    skipped: int = 0
    errors: int = 0
    total: Optional[int] = None
    size: int = 0

    def frac(self) -> Optional[float]:
        if self.status == "Completed":
            return 1.0
        if self.total:
            return (self.files + self.skipped) / self.total
        return None


# --------------------------------- app -------------------------------------
class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")
        self.configure(fg_color=BG)
        self.title(APP_NAME)
        self.geometry("1240x860")
        self.minsize(1040, 720)

        self.cfg = dict(DEFAULTS)
        try:
            with open(CFG_PATH, "r", encoding="utf-8") as f:
                self.cfg.update(json.load(f))
        except Exception:
            pass

        self.jobs = {}
        self._ids = itertools.count(1)
        for d in self.cfg.get("jobs", []):
            try:
                j = Job(**d)
                if j.status in ("Running", "Scanning"):
                    j.status = "Queued"
                self.jobs[j.id] = j
            except TypeError:
                pass
        self._ids = itertools.count(max(self.jobs, default=0) + 1)

        self.q: "queue.Queue" = queue.Queue()
        self.proc = None
        self.running = False
        self.stop_requested = False
        self.active_id = None
        self.run_total = self.run_done = 0
        self.queue_state = "Idle"
        self.cur_part = None
        self.speed_win = deque(maxlen=10)
        self.cur_indet = False
        self.cdl_reports = {}

        self.grid_columnconfigure(2, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self._build_sidebar()
        self.pages = {
            "downloads": self._build_downloads(),
            "log": self._build_log(),
            "settings": self._build_settings(),
        }
        self.show("downloads")
        self._refresh_all()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(200, self._tick)
        self.upd_busy = False
        self.after(4000, self._cleanup_old_exe)
        if self.cfg.get("upd_auto", True):
            self.after(2500, lambda: self.check_updates(manual=False))

    # ------------------------------ widgets --------------------------------
    @staticmethod
    def card(master, **kw):
        return ctk.CTkFrame(master, fg_color=CARD, border_color=BORDER, border_width=1, corner_radius=2, **kw)

    @staticmethod
    def button(master, text, cmd, primary=False, width=None, **kw):
        return ctk.CTkButton(
            master, text=text, command=cmd, width=width or 100, height=36, corner_radius=2,
            fg_color=ACCENT if primary else BTN, hover_color=ACCENT_H if primary else BTN_H,
            text_color=TEXT, font=ctk.CTkFont(size=13, weight="bold" if primary else "normal"), **kw)

    @staticmethod
    def entry(master, var, **kw):
        return ctk.CTkEntry(master, textvariable=var, height=34, corner_radius=2, fg_color=FIELD,
                            border_color=BORDER, border_width=1, text_color=TEXT, **kw)

    # ------------------------------ sidebar --------------------------------
    def _build_sidebar(self):
        sb = ctk.CTkFrame(self, width=200, fg_color=SIDEBAR, corner_radius=0)
        sb.grid(row=0, column=0, sticky="nsw")
        sb.grid_propagate(False)
        sb.grid_rowconfigure(5, weight=1)
        ctk.CTkFrame(self, width=1, fg_color=BORDER, corner_radius=0).grid(row=0, column=1, sticky="ns")

        brand = ctk.CTkFrame(sb, fg_color="transparent")
        brand.grid(row=0, column=0, sticky="ew", padx=18, pady=(22, 18))
        ctk.CTkLabel(brand, text="◆", text_color=ACCENT, font=ctk.CTkFont(size=18)).grid(row=0, column=0, rowspan=2, padx=(0, 10))
        ctk.CTkLabel(brand, text=APP_NAME, font=ctk.CTkFont(size=15, weight="bold"), text_color=TEXT).grid(row=0, column=1, sticky="w")
        ctk.CTkLabel(brand, text="3 download engines", font=ctk.CTkFont(size=11), text_color=DIM).grid(row=1, column=1, sticky="w")

        ctk.CTkLabel(sb, text="WORKSPACE", font=ctk.CTkFont(size=11, weight="bold"), text_color=MUTED
                     ).grid(row=1, column=0, sticky="w", padx=22, pady=(4, 8))
        self.nav = {}
        for i, (key, icon, label) in enumerate((("downloads", "↓", "Downloads"), ("log", "≡", "Activity log"), ("settings", "⚙", "Settings"))):
            b = ctk.CTkButton(sb, text=f"  {icon}   {label}", anchor="w", height=42, corner_radius=2, fg_color="transparent",
                              hover_color="#1a1a1f", text_color=MUTED, font=ctk.CTkFont(size=13),
                              command=lambda k=key: self.show(k))
            b.grid(row=2 + i, column=0, sticky="ew", padx=10, pady=2)
            self.nav[key] = b

        foot = ctk.CTkFrame(sb, fg_color="transparent")
        foot.grid(row=6, column=0, sticky="sew", padx=18, pady=18)
        ctk.CTkFrame(foot, height=1, fg_color=BORDER).pack(fill="x", pady=(0, 12))
        ctk.CTkLabel(foot, text="●  Local workspace", text_color=ACCENT_TXT, font=ctk.CTkFont(size=12)).pack(anchor="w", pady=(0, 10))
        ctk.CTkLabel(foot, text="Obsidian Minimal", text_color=MUTED, font=ctk.CTkFont(size=12)).pack(anchor="w")
        ctk.CTkLabel(foot, text=f"Version {VERSION}", text_color=MUTED, font=ctk.CTkFont(size=12)).pack(anchor="w", pady=(6, 0))
        self.side_upd_btn = ctk.CTkButton(
            foot, text="↻  Check for updates", anchor="w", height=26, width=150, corner_radius=2, fg_color="transparent",
            hover_color="#1a1a1f", text_color=ACCENT_TXT, font=ctk.CTkFont(size=12),
            command=lambda: self.check_updates(manual=True))
        self.side_upd_btn.pack(anchor="w", pady=(6, 0))

    def show(self, name):
        for k, f in self.pages.items():
            f.grid_remove() if k != name else f.grid(row=0, column=2, sticky="nsew")
        for k, b in self.nav.items():
            on = k == name
            b.configure(fg_color=ACCENT_SOFT if on else "transparent", text_color=ACCENT_TXT if on else MUTED)

    # --------------------------- downloads page ----------------------------
    def _build_downloads(self):
        p = ctk.CTkFrame(self, fg_color=BG, corner_radius=0)
        p.grid_columnconfigure(0, weight=1)
        p.grid_rowconfigure(5, weight=1)

        ctk.CTkLabel(p, text="Downloads", font=ctk.CTkFont(size=34, weight="bold"), text_color=TEXT
                     ).grid(row=0, column=0, sticky="w", padx=28, pady=(22, 0))
        ctk.CTkLabel(p, text="Collect, organize and download galleries in one place.", text_color=MUTED,
                     font=ctk.CTkFont(size=13)).grid(row=1, column=0, sticky="w", padx=28, pady=(6, 12))

        row = ctk.CTkFrame(p, fg_color="transparent")
        row.grid(row=2, column=0, sticky="ew", padx=28)
        row.grid_columnconfigure(0, weight=1)
        self.url_box = ctk.CTkTextbox(row, height=84, corner_radius=2, fg_color=FIELD, border_width=1,
                                      border_color=ACCENT, text_color=TEXT, font=ctk.CTkFont(size=13))
        self.url_box.grid(row=0, column=0, sticky="ew", rowspan=2)
        self.button(row, "+  Add URL", self.add_urls, primary=True, width=122).grid(row=0, column=1, padx=(10, 0), sticky="new")
        self.button(row, "Paste clipboard", self.paste_clip, width=122).grid(row=1, column=1, padx=(10, 0), pady=(6, 0), sticky="new")

        hint = ctk.CTkFrame(p, fg_color="transparent")
        hint.grid(row=3, column=0, sticky="ew", padx=28, pady=(6, 10))
        hint.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(hint, text="Paste one or more gallery URLs, one per line.", text_color=MUTED,
                     font=ctk.CTkFont(size=12)).grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(hint, text="Engine", text_color=MUTED, font=ctk.CTkFont(size=12)).grid(row=0, column=1, padx=(0, 8))
        self.engine_seg = ctk.CTkSegmentedButton(
            hint, values=["Auto", "gallery-dl", "instaloader", "cyberdrop-dl"], corner_radius=2, fg_color=FIELD,
            selected_color=ACCENT, selected_hover_color=ACCENT_H, unselected_color=FIELD,
            unselected_hover_color=BTN_H, text_color=TEXT, command=self._engine_changed)
        self.engine_seg.set(self.cfg.get("engine", "Auto"))
        self.engine_seg.grid(row=0, column=2)

        # stat cards
        stats = ctk.CTkFrame(p, fg_color="transparent")
        stats.grid(row=4, column=0, sticky="ew", padx=28, pady=(0, 14))
        self.stat = {}
        for i, (key, title, sub) in enumerate((("dl", "Downloaded", "Across visible queue"),
                                               ("speed", "Transfer speed", "Overall, this run"),
                                               ("active", "Active downloads", "Sequential queue"))):
            stats.grid_columnconfigure(i, weight=1, uniform="st")
            c = self.card(stats)
            c.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 8, 0))
            ctk.CTkLabel(c, text=title, text_color=MUTED, font=ctk.CTkFont(size=13)).pack(anchor="w", padx=18, pady=(14, 0))
            v = ctk.CTkLabel(c, text="—", text_color=TEXT, font=ctk.CTkFont(size=30, weight="bold"))
            v.pack(anchor="w", padx=18, pady=(2, 0))
            ctk.CTkLabel(c, text=sub, text_color=MUTED, font=ctk.CTkFont(size=11)).pack(anchor="w", padx=18, pady=(0, 14))
            self.stat[key] = v

        # queue card
        qc = self.card(p)
        qc.grid(row=5, column=0, sticky="nsew", padx=28, pady=(0, 14))
        qc.grid_columnconfigure(0, weight=1)
        qc.grid_rowconfigure(1, weight=1)
        qh = ctk.CTkFrame(qc, fg_color="transparent")
        qh.grid(row=0, column=0, sticky="ew", padx=18, pady=(14, 8))
        qh.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(qh, text="Download queue", font=ctk.CTkFont(size=18, weight="bold"), text_color=TEXT
                     ).grid(row=0, column=0, sticky="w")
        self.counts_lbl = ctk.CTkLabel(qh, text="", text_color=MUTED, font=ctk.CTkFont(size=11))
        self.counts_lbl.grid(row=1, column=0, sticky="w", pady=(4, 0))
        bf = ctk.CTkFrame(qh, fg_color="transparent")
        bf.grid(row=0, column=1, rowspan=2, sticky="e")
        self.button(bf, "Remove", self.remove_selected, width=86).pack(side="left", padx=3)
        self.button(bf, "Retry selected", self.retry_selected, width=116).pack(side="left", padx=3)
        self.button(bf, "Clear finished", self.clear_finished, width=116).pack(side="left", padx=3)

        tf = ctk.CTkFrame(qc, fg_color=CARD, border_width=1, border_color=BORDER, corner_radius=2)
        tf.grid(row=1, column=0, sticky="nsew", padx=18, pady=(0, 6))
        tf.grid_columnconfigure(0, weight=1)
        tf.grid_rowconfigure(0, weight=1)
        st = ttk.Style(self)
        st.theme_use("clam")
        st.configure("GS.Treeview", background=CARD, fieldbackground=CARD, foreground=TEXT, borderwidth=0,
                     rowheight=32, font=("Segoe UI", 10))
        st.configure("GS.Treeview.Heading", background=FIELD, foreground=TEXT, relief="flat",
                     font=("Segoe UI", 10, "bold"), padding=(8, 8))
        st.map("GS.Treeview", background=[("selected", "#2a2150")], foreground=[("selected", TEXT)])
        st.map("GS.Treeview.Heading", background=[("active", "#1f1f25")])
        cols = ("url", "engine", "status", "files", "progress", "size")
        self.tree = ttk.Treeview(tf, columns=cols, show="headings", style="GS.Treeview", selectmode="extended")
        for c, label, w, anchor, stretch in (("url", "Source URL", 420, "w", True), ("engine", "Engine", 100, "w", False),
                                             ("status", "Status", 120, "w", False), ("files", "Files", 80, "w", False),
                                             ("progress", "Progress", 150, "w", False), ("size", "Size", 90, "w", False)):
            self.tree.heading(c, text=label, anchor="w")
            self.tree.column(c, width=w, anchor=anchor, stretch=stretch, minwidth=60)
        for tag, color in (("completed", GREEN), ("running", ACCENT_TXT), ("failed", RED), ("attention", AMBER),
                           ("stopped", AMBER), ("queued", MUTED)):
            self.tree.tag_configure(tag, foreground=color)
        sb = ctk.CTkScrollbar(tf, command=self.tree.yview, fg_color=CARD, button_color="#33333a", button_hover_color="#44444d")
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.grid(row=0, column=0, sticky="nsew", padx=1, pady=1)
        sb.grid(row=0, column=1, sticky="ns")
        ctk.CTkLabel(qc, text="Progress is per job (needs pre-scan for gallery-dl). Size is measured from the download folder.",
                     text_color=MUTED, font=ctk.CTkFont(size=11)).grid(row=2, column=0, sticky="w", padx=20, pady=(0, 12))

        # progress card
        pc = self.card(p)
        pc.grid(row=6, column=0, sticky="ew", padx=28, pady=(0, 22))
        pc.grid_columnconfigure(0, weight=1)
        r1 = ctk.CTkFrame(pc, fg_color="transparent")
        r1.grid(row=0, column=0, sticky="ew", padx=18, pady=(14, 4))
        r1.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(r1, text="QUEUE PROGRESS", font=ctk.CTkFont(size=11, weight="bold"), text_color=MUTED
                     ).grid(row=0, column=0, sticky="w")
        self.jobs_lbl = ctk.CTkLabel(r1, text="", text_color=MUTED, font=ctk.CTkFont(size=11))
        self.jobs_lbl.grid(row=0, column=1, padx=(0, 12))
        self.qstate_lbl = ctk.CTkLabel(r1, text="Idle", text_color=ACCENT_TXT, font=ctk.CTkFont(size=11))
        self.qstate_lbl.grid(row=0, column=2)
        self.qbar = ctk.CTkProgressBar(pc, height=14, corner_radius=0, fg_color="#1e1a2e", progress_color=ACCENT)
        self.qbar.grid(row=1, column=0, sticky="ew", padx=18, pady=(0, 12))
        self.qbar.set(0)

        r2 = ctk.CTkFrame(pc, fg_color="transparent")
        r2.grid(row=2, column=0, sticky="ew", padx=18)
        r2.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(r2, text="CURRENT FILE", font=ctk.CTkFont(size=11, weight="bold"), text_color=MUTED).grid(row=0, column=0)
        self.cur_state_lbl = ctk.CTkLabel(r2, text="Waiting for a download", text_color=ACCENT_TXT, font=ctk.CTkFont(size=11))
        self.cur_state_lbl.grid(row=0, column=1, sticky="w", padx=10)
        self.total_lbl = ctk.CTkLabel(r2, text="0 B downloaded", text_color=TEXT, font=ctk.CTkFont(size=13, weight="bold"))
        self.total_lbl.grid(row=0, column=2, sticky="e")
        self.cbar = ctk.CTkProgressBar(pc, height=14, corner_radius=0, fg_color="#1e1a2e", progress_color=ACCENT)
        self.cbar.grid(row=3, column=0, sticky="ew", padx=18, pady=(6, 4))
        self.cbar.set(0)
        self.cur_name_lbl = ctk.CTkLabel(pc, text="No active file", text_color=MUTED, font=ctk.CTkFont(size=11), anchor="w")
        self.cur_name_lbl.grid(row=4, column=0, sticky="ew", padx=18)

        r3 = ctk.CTkFrame(pc, fg_color="transparent")
        r3.grid(row=5, column=0, sticky="ew", padx=18, pady=(10, 16))
        r3.grid_columnconfigure(2, weight=1)
        self.button(r3, "Open folder", lambda: self._open_dest(), width=104).grid(row=0, column=0, padx=(0, 8))
        self.button(r3, "View log", lambda: self.show("log"), width=90).grid(row=0, column=1)
        self.stop_btn = self.button(r3, "■  Stop queue", self.stop_queue, width=128)
        self.stop_btn.grid(row=0, column=3, padx=(0, 8))
        self.start_btn = self.button(r3, "►  Start queue", self.start_queue, primary=True, width=140)
        self.start_btn.grid(row=0, column=4)
        return p

    # ----------------------------- log page --------------------------------
    def _build_log(self):
        p = ctk.CTkFrame(self, fg_color=BG, corner_radius=0)
        p.grid_columnconfigure(0, weight=1)
        p.grid_rowconfigure(2, weight=1)
        ctk.CTkLabel(p, text="Activity log", font=ctk.CTkFont(size=34, weight="bold"), text_color=TEXT
                     ).grid(row=0, column=0, sticky="w", padx=28, pady=(22, 0))
        top = ctk.CTkFrame(p, fg_color="transparent")
        top.grid(row=1, column=0, sticky="ew", padx=28, pady=(6, 12))
        top.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(top, text="Output from gallery-dl and Cyberdrop-DL.", text_color=MUTED, font=ctk.CTkFont(size=13)
                     ).grid(row=0, column=0, sticky="w")
        self.button(top, "Save…", self.save_log, width=80).grid(row=0, column=1, padx=4)
        self.button(top, "Clear", self.clear_log, width=80).grid(row=0, column=2)
        c = self.card(p)
        c.grid(row=2, column=0, sticky="nsew", padx=28, pady=(0, 22))
        c.grid_columnconfigure(0, weight=1)
        c.grid_rowconfigure(0, weight=1)
        self.log = ctk.CTkTextbox(c, corner_radius=0, fg_color=CARD, text_color="#c8c8d0", wrap="none",
                                  font=ctk.CTkFont(family="Consolas", size=12))
        self.log.grid(row=0, column=0, sticky="nsew", padx=6, pady=6)
        self.log.configure(state="disabled")
        return p

    # --------------------------- settings page -----------------------------
    def _build_settings(self):
        p = ctk.CTkScrollableFrame(self, fg_color=BG, corner_radius=0)
        p.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(p, text="Settings", font=ctk.CTkFont(size=34, weight="bold"), text_color=TEXT
                     ).grid(row=0, column=0, sticky="w", padx=28, pady=(22, 0))
        ctk.CTkLabel(p, text="Folders, engines and routing.", text_color=MUTED, font=ctk.CTkFont(size=13)
                     ).grid(row=1, column=0, sticky="w", padx=28, pady=(6, 12))

        self.v = {k: tk.StringVar(value=str(self.cfg.get(k, ""))) for k in
                 ("dest", "cookies", "gdl_extra", "gdl_exe", "cdl_exe", "cdl_preset", "cdl_template", "cdl_extra", "cdl_domains",
                  "cdl_cookies", "cdl_ua")}
        _old = self.v["cdl_preset"].get()
        if _old in CDL_OLD_PRESET_NAMES and self.v["cdl_template"].get() == CDL_PRESETS[CDL_OLD_PRESET_NAMES[_old]]:
            self.v["cdl_preset"].set(CDL_AUTO)
        self.v["cdl_preset"].set(CDL_OLD_PRESET_NAMES.get(self.v["cdl_preset"].get(), self.v["cdl_preset"].get()))
        if self.v["cdl_preset"].get() not in (CDL_AUTO, *CDL_PRESETS):
            self.v["cdl_preset"].set(CDL_AUTO)
        self.v_prescan = tk.BooleanVar(value=bool(self.cfg.get("prescan", True)))
        for k in ("il_login", "il_session", "il_extra"):
            self.v[k] = tk.StringVar(value=str(self.cfg.get(k, "")))
        self.v_il = {k: tk.BooleanVar(value=bool(self.cfg.get(k, DEFAULTS[k])))
                     for k in ("il_auto", "il_stories", "il_highlights", "il_tagged", "il_fast", "il_novideos")}
        row = [2]

        def section(title):
            c = self.card(p)
            c.grid(row=row[0], column=0, sticky="ew", padx=28, pady=(0, 14))
            c.grid_columnconfigure(1, weight=1)
            row[0] += 1
            ctk.CTkLabel(c, text=title, font=ctk.CTkFont(size=16, weight="bold"), text_color=TEXT
                         ).grid(row=0, column=0, columnspan=3, sticky="w", padx=18, pady=(14, 6))
            c._r = 1
            return c

        def field(c, label, var, browse=None, hint=None, placeholder=""):
            ctk.CTkLabel(c, text=label, text_color=MUTED, font=ctk.CTkFont(size=12)).grid(row=c._r, column=0, sticky="w", padx=(18, 12), pady=5)
            self.entry(c, var, placeholder_text=placeholder).grid(row=c._r, column=1, sticky="ew", pady=5, padx=(0, 0 if browse else 18))
            if browse:
                self.button(c, "Browse", browse, width=84).grid(row=c._r, column=2, padx=(8, 18), pady=5)
            c._r += 1
            if hint:
                ctk.CTkLabel(c, text=hint, text_color=DIM, font=ctk.CTkFont(size=11), justify="left", wraplength=640
                             ).grid(row=c._r, column=1, sticky="w", pady=(0, 4))
                c._r += 1

        g = section("General")
        field(g, "Download folder", self.v["dest"], browse=lambda: self._browse_dir(self.v["dest"]))
        field(g, "Auto-route to Cyberdrop-DL", self.v["cdl_domains"],
              hint="With Engine set to Auto, URLs whose domain contains any of these (comma-separated) go to Cyberdrop-DL. Instagram profile URLs go to instaloader (if enabled below). Everything else uses gallery-dl.")
        g._r += 0

        gd = section("gallery-dl")
        ctk.CTkCheckBox(gd, text="Pre-scan each URL for an accurate progress bar", variable=self.v_prescan,
                        fg_color=ACCENT, hover_color=ACCENT_H, corner_radius=2, text_color=TEXT
                        ).grid(row=gd._r, column=1, sticky="w", pady=5)
        gd._r += 1
        field(gd, "Cookies file", self.v["cookies"], browse=lambda: self._browse_file(self.v["cookies"]), placeholder="optional (Netscape cookies.txt)")
        field(gd, "Extra arguments", self.v["gdl_extra"], placeholder='e.g. --range 1-50 -o videos=false')
        field(gd, "Executable (optional)", self.v["gdl_exe"], browse=lambda: self._browse_file(self.v["gdl_exe"]),
              hint="Leave blank to use the copy bundled inside this app (it can't update itself). To enable updating, pick a "
                   "standalone gallery-dl.exe here; downloads will then use that file and the button below updates it.")
        ur = ctk.CTkFrame(gd, fg_color="transparent")
        ur.grid(row=gd._r, column=1, sticky="w", pady=(4, 14))
        self.gdl_update_btn = self.button(ur, "Update to dev", lambda: self._gdl_tool("update"), primary=True, width=130)
        self.gdl_update_btn.pack(side="left")
        self.gdl_ver_btn = self.button(ur, "Check version", lambda: self._gdl_tool("version"), width=120)
        self.gdl_ver_btn.pack(side="left", padx=8)
        self.gdl_tool_lbl = ctk.CTkLabel(ur, text="", text_color=MUTED, font=ctk.CTkFont(size=12))
        self.gdl_tool_lbl.pack(side="left", padx=6)

        cd = section("Cyberdrop-DL (external)")
        field(cd, "Executable", self.v["cdl_exe"], browse=lambda: self._browse_file(self.v["cdl_exe"]),
              hint="Install it separately (for example: uv tool install cyberdrop-dl-patched). Leave this as "
                   "cyberdrop-dl and the app looks in the usual uv, pipx and pip install folders by itself.")
        ctk.CTkLabel(cd, text="Command syntax", text_color=MUTED, font=ctk.CTkFont(size=12)).grid(row=cd._r, column=0, sticky="w", padx=(18, 12), pady=5)
        ctk.CTkOptionMenu(cd, values=[CDL_AUTO, *CDL_PRESETS], variable=self.v["cdl_preset"], command=self._preset_changed,
                          fg_color=FIELD, button_color=BTN_H, button_hover_color="#33333a", corner_radius=2, height=34,
                          dropdown_fg_color=FIELD).grid(row=cd._r, column=1, sticky="w", pady=5)
        cd._r += 1
        field(cd, "Command template", self.v["cdl_template"],
              hint="Only used when Command syntax is v9 or v10. Auto-detect checks your Cyberdrop-DL version and picks "
                   "the right command itself. Placeholders: {exe} {dest} {url} {extra}.")
        field(cd, "Cookies file", self.v["cdl_cookies"], browse=lambda: self._browse_file(self.v["cdl_cookies"]),
              placeholder="optional (cookies.txt exported from your browser)",
              hint="Needed for sites behind a login or anti-bot check, like SimpCity. Export cookies while logged in, "
                   "with a browser extension such as \"Get cookies.txt LOCALLY\".")
        field(cd, "User agent", self.v["cdl_ua"], placeholder="optional (your browser's user agent)",
              hint="Use the same browser you exported the cookies from. Anti-bot cookies usually only work with "
                   "that browser's user agent.")
        field(cd, "Extra arguments", self.v["cdl_extra"], placeholder="optional")
        tr = ctk.CTkFrame(cd, fg_color="transparent")
        tr.grid(row=cd._r, column=1, sticky="w", pady=(4, 14))
        self.button(tr, "Test executable", self._test_cdl, width=130).pack(side="left")
        self.cdl_test_lbl = ctk.CTkLabel(tr, text="", text_color=MUTED, font=ctk.CTkFont(size=12))
        self.cdl_test_lbl.pack(side="left", padx=12)

        il = section("instaloader (Instagram profiles)")

        def il_check(text, key):
            ctk.CTkCheckBox(il, text=text, variable=self.v_il[key], fg_color=ACCENT, hover_color=ACCENT_H,
                            corner_radius=2, text_color=TEXT).grid(row=il._r, column=1, sticky="w", pady=4)
            il._r += 1

        il_check("Auto: send Instagram profile URLs to instaloader", "il_auto")
        field(il, "Login username", self.v["il_login"], placeholder="optional",
              hint="Needed for private profiles, stories, highlights and tagged posts. The app can't type a password, so "
                   "log in once in a terminal (instaloader --login yourname). instaloader saves a session that this app reuses.")
        field(il, "Session file", self.v["il_session"], browse=lambda: self._browse_file(self.v["il_session"]),
              placeholder="optional (only if your session file isn't in instaloader's default location)")
        il_check("Fast update (stop at the first post already downloaded)", "il_fast")
        il_check("Also download stories (login required)", "il_stories")
        il_check("Also download highlights (login required)", "il_highlights")
        il_check("Also download tagged posts", "il_tagged")
        il_check("Skip videos", "il_novideos")
        field(il, "Extra arguments", self.v["il_extra"], placeholder="e.g. --no-captions --no-metadata-json",
              hint=r"Files go to <download folder>\instagram\<username>. Post and reel links aren't profiles, so Auto "
                   "sends them to gallery-dl.")
        il._r += 1
        ctk.CTkFrame(il, height=6, fg_color="transparent").grid(row=il._r, column=0)

        up = section("Updates")
        ctk.CTkLabel(up, text="Installed version", text_color=MUTED, font=ctk.CTkFont(size=12)
                     ).grid(row=up._r, column=0, sticky="w", padx=(18, 12), pady=5)
        ctk.CTkLabel(up, text=VERSION, text_color=TEXT, font=ctk.CTkFont(size=13, weight="bold")
                     ).grid(row=up._r, column=1, sticky="w", pady=5)
        up._r += 1
        self.v_upd_auto = tk.BooleanVar(value=bool(self.cfg.get("upd_auto", True)))
        ctk.CTkCheckBox(up, text="Check for updates when Gallery Studio starts", variable=self.v_upd_auto,
                        fg_color=ACCENT, hover_color=ACCENT_H, corner_radius=2, text_color=TEXT
                        ).grid(row=up._r, column=1, sticky="w", pady=5)
        up._r += 1
        ub = ctk.CTkFrame(up, fg_color="transparent")
        ub.grid(row=up._r, column=1, sticky="w", pady=(4, 4))
        self.upd_btn = self.button(ub, "Check for updates", lambda: self.check_updates(manual=True), primary=True, width=150)
        self.upd_btn.pack(side="left")
        self.button(ub, "Open GitHub page", lambda: webbrowser.open(REPO_URL), width=140).pack(side="left", padx=8)
        self.upd_lbl = ctk.CTkLabel(ub, text="", text_color=MUTED, font=ctk.CTkFont(size=12))
        self.upd_lbl.pack(side="left", padx=6)
        up._r += 1
        ctk.CTkLabel(up, text=f"Updates come from the latest release on {REPO_URL}. If that release has "
                              f"{EXE_NAME} attached, it can be downloaded and installed in one click.",
                     text_color=DIM, font=ctk.CTkFont(size=11), justify="left", wraplength=640
                     ).grid(row=up._r, column=1, sticky="w", pady=(0, 14))

        self.button(p, "Save settings", self._save_settings, primary=True, width=140
                    ).grid(row=row[0], column=0, sticky="w", padx=28, pady=(0, 22))
        return p

    # ------------------------------ settings -------------------------------
    def _browse_dir(self, var):
        d = filedialog.askdirectory(initialdir=var.get() or os.path.expanduser("~"))
        if d:
            var.set(d)

    def _browse_file(self, var):
        f = filedialog.askopenfilename()
        if f:
            var.set(f)

    def _preset_changed(self, choice):
        if choice in CDL_PRESETS:
            self.v["cdl_template"].set(CDL_PRESETS[choice])

    def _collect_cfg(self):
        for k, var in self.v.items():
            self.cfg[k] = var.get().strip()
        self.cfg["prescan"] = bool(self.v_prescan.get())
        for k, var in self.v_il.items():
            self.cfg[k] = bool(var.get())
        self.cfg["upd_auto"] = bool(self.v_upd_auto.get())
        self.cfg["engine"] = self.engine_seg.get()

    def _save_settings(self):
        self._collect_cfg()
        self._persist()
        self.cdl_test_lbl.configure(text="Saved.", text_color=GREEN)

    def _persist(self):
        self.cfg["jobs"] = [asdict(j) for j in self.jobs.values()]
        try:
            with open(CFG_PATH, "w", encoding="utf-8") as f:
                json.dump(self.cfg, f, indent=2)
        except OSError:
            pass

    def _engine_changed(self, _=None):
        self.cfg["engine"] = self.engine_seg.get()

    def _test_cdl(self):
        self._collect_cfg()
        exe = self.cfg["cdl_exe"] or "cyberdrop-dl"
        self.cdl_test_lbl.configure(text="Checking… (Cyberdrop-DL can take a while to start)", text_color=MUTED)

        def work():
            found = find_cdl(exe)
            if not found:
                self.q.put(("cdl_test", f"Not found: {exe}. Install it, or pick cyberdrop-dl.exe with Browse.", False))
                return
            ver = cdl_version(found)
            if not ver:
                self.q.put(("cdl_test", f"Found {found}, but couldn't read its version.", False))
                return
            syntax = "v10" if ver[0] >= 10 else "v9"
            self.q.put(("cdl_test", f"Found v{'.'.join(map(str, ver))} ({syntax} commands) at {found}", True))
        threading.Thread(target=work, daemon=True).start()

    def _gdl_tool(self, mode):
        """mode: 'update' -> gallery-dl --update-to dev ; 'version' -> gallery-dl --version"""
        self._collect_cfg()
        exe = self.cfg.get("gdl_exe", "").strip()
        if not exe:
            messagebox.showinfo(
                APP_NAME,
                "The gallery-dl bundled inside this app can't update itself: its updater would overwrite this app.\n\n"
                "To update to the dev build:\n"
                "1. Download a standalone gallery-dl.exe (dev builds: https://github.com/gdl-org/builds/releases).\n"
                "2. Pick it under Settings > gallery-dl > Executable.\n"
                "3. Press Update to dev again.")
            return
        path = shutil.which(exe) or (exe if os.path.isfile(exe) else None)
        if not path:
            self.gdl_tool_lbl.configure(text=f"Not found: {exe}", text_color=RED)
            return
        if same_file(path, sys.executable):
            self.gdl_tool_lbl.configure(text="That's this app. Pick the real gallery-dl.exe.", text_color=RED)
            return
        if mode == "update":
            if self.running:
                messagebox.showinfo(APP_NAME, "Stop the queue before updating gallery-dl.")
                return
            if not messagebox.askyesno(
                    APP_NAME, f"Run this?\n\n{path} --update-to dev\n\n"
                              "It replaces that file with the latest dev build downloaded from GitHub (gdl-org/builds)."):
                return
        self.gdl_update_btn.configure(state="disabled")
        self.gdl_ver_btn.configure(state="disabled")
        self.gdl_tool_lbl.configure(text="Updating…" if mode == "update" else "Checking…", text_color=MUTED)

        def work():
            kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
            rc = 0
            try:
                if mode == "update":
                    self.q.put(("gdl_log", [f"$ {path} --update-to dev"]))
                    p = subprocess.Popen([path, "--update-to", "dev"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                         stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace", **kw)
                    for line in p.stdout:
                        if line.strip():
                            self.q.put(("gdl_log", [line.rstrip()]))
                    rc = p.wait()
                r = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=30, **kw)
                out = (r.stdout or r.stderr or "").strip().splitlines()
                self.q.put(("gdl_done", mode, rc, out[0] if out else "unknown"))
            except Exception as e:  # noqa
                self.q.put(("gdl_done", mode, -1, f"error: {e}"))
        threading.Thread(target=work, daemon=True).start()

    # ------------------------------ queue ops ------------------------------
    def _dest(self):
        return (self.v["dest"].get().strip() or DEFAULTS["dest"])

    def _open_dest(self):
        d = self._dest()
        os.makedirs(d, exist_ok=True)
        open_path(d)

    def paste_clip(self):
        try:
            txt = self.clipboard_get()
        except tk.TclError:
            return
        cur = self.url_box.get("1.0", "end").strip()
        self.url_box.delete("1.0", "end")
        self.url_box.insert("1.0", (cur + "\n" if cur else "") + txt.strip())

    def add_urls(self):
        self._collect_cfg()
        urls = [u for u in self.url_box.get("1.0", "end").split() if u.lower().startswith(("http://", "https://"))]
        if not urls:
            messagebox.showinfo(APP_NAME, "Paste at least one http(s) URL first.")
            return
        existing = {(j.url, j.engine) for j in self.jobs.values()}
        added = 0
        for u in urls:
            eng = route_engine(u, self.cfg["engine"], self.cfg["cdl_domains"], bool(self.cfg.get("il_auto", True)))
            if (u, eng) in existing:
                continue
            j = Job(next(self._ids), u, eng)
            self.jobs[j.id] = j
            existing.add((u, eng))
            added += 1
        self.url_box.delete("1.0", "end")
        self._log(f"Added {added} URL(s) to the queue.")
        self._refresh_all()
        self._persist()

    def _selected(self):
        return [int(i) for i in self.tree.selection() if int(i) in self.jobs]

    def remove_selected(self):
        for jid in self._selected():
            if jid != self.active_id:
                self.jobs.pop(jid, None)
        self._refresh_all()
        self._persist()

    def retry_selected(self):
        n = 0
        for jid in self._selected():
            j = self.jobs[jid]
            if j.status in ("Failed", "Needs attention", "Stopped", "Completed"):
                j.status, j.files, j.skipped, j.errors, j.total, j.size = "Queued", 0, 0, 0, None, 0
                n += 1
        if n:
            self._log(f"Re-queued {n} job(s). Press Start queue to run them.")
        self._refresh_all()
        self._persist()

    def clear_finished(self):
        for jid in [i for i, j in self.jobs.items() if j.status == "Completed"]:
            self.jobs.pop(jid)
        self._refresh_all()
        self._persist()

    def start_queue(self):
        if self.running:
            return
        self._collect_cfg()
        ids = [i for i, j in self.jobs.items() if j.status == "Queued"]
        if not ids:
            messagebox.showinfo(APP_NAME, "Nothing is queued. Add a URL or retry a finished job.")
            return
        dest = self._dest()
        try:
            os.makedirs(dest, exist_ok=True)
        except OSError as e:
            messagebox.showerror(APP_NAME, f"Can't use that download folder:\n{e}")
            return
        self.running, self.stop_requested = True, False
        self.run_total, self.run_done = len(ids), 0
        self.queue_state = "Queue running"
        self.speed_win.clear()
        self._persist()
        self._log(f"Starting queue: {len(ids)} job(s) → {dest}")
        threading.Thread(target=self._worker, args=(ids, dest, dict(self.cfg)), daemon=True).start()
        self._refresh_all()

    def stop_queue(self):
        if not self.running:
            return
        self.stop_requested = True
        self.queue_state = "Stopping…"
        kill_proc(self.proc)

    def _on_close(self):
        if self.running:
            if not messagebox.askyesno(APP_NAME, "The queue is running. Stop it and quit?"):
                return
            self.stop_requested = True
            kill_proc(self.proc)
        self._collect_cfg()
        self._persist()
        self.destroy()

    def _apply_cdl_report(self, j, rep):
        """Cyberdrop-DL exits with code 0 even when everything was blocked, so check its own stats."""
        if rep is None:
            if j.files == 0:
                self._log("[cyberdrop-dl] Finished, but no new files appeared and its log couldn't be read.")
            return
        errors = {**rep["scrape_errors"], **rep["download_errors"]}
        n_err = sum(errors.values()) + rep["failed"]
        j.errors = n_err
        if rep["downloaded"]:
            j.files = max(j.files, rep["downloaded"])
        summary = (f"{rep['downloaded']} downloaded, {rep['skipped_prev']} already downloaded, "
                   f"{rep['skipped_cfg']} skipped by settings, {rep['failed']} failed")
        self._log(f"[cyberdrop-dl] {summary}")
        if errors:
            self._log("[cyberdrop-dl] Errors: " + ", ".join(f"{k} ({v})" for k, v in errors.items()))
        hint = cdl_hint(errors)
        if n_err and rep["downloaded"] == 0:
            j.status = "Failed"
        elif n_err:
            j.status = "Needs attention"
        elif rep["downloaded"] == 0 and rep["skipped_prev"] == 0:
            j.status = "Needs attention"
            hint = hint or "Cyberdrop-DL found nothing to download at this link."
        if hint and j.status != "Completed":
            self._log(f"[cyberdrop-dl] {hint}")
        self._log(f"[cyberdrop-dl] Full details: {os.path.join(CDL_LOG_DIR, 'downloader.log')}")

    # ------------------------------- updates ---------------------------------
    def _upd_status(self, text, color=MUTED):
        self.upd_lbl.configure(text=text, text_color=color)

    def check_updates(self, manual=True):
        if self.upd_busy:
            return
        self.upd_busy = True
        self.upd_btn.configure(state="disabled")
        self._upd_status("Checking…")
        if manual:
            self.side_upd_btn.configure(text="↻  Checking…")

        def work():
            try:
                self.q.put(("upd_result", manual, fetch_latest(), None))
            except Exception as e:  # noqa
                msg = str(e) if isinstance(e, RuntimeError) else "Couldn't reach GitHub. Check your connection."
                self.q.put(("upd_result", manual, None, msg))
        threading.Thread(target=work, daemon=True).start()

    def _on_upd_result(self, manual, info, err):
        self.upd_busy = False
        self.upd_btn.configure(state="normal")
        if err:
            self._upd_status(err, RED)
            self.side_upd_btn.configure(text="↻  Check for updates")
            self._log(f"[update] {err}")
            if manual:
                messagebox.showwarning(APP_NAME, f"Couldn't check for updates.\n\n{err}")
            return
        latest = info["version"].lstrip("vV")
        if parse_version(latest) <= parse_version(VERSION):
            self._upd_status(f"You're on the latest version ({VERSION}).", GREEN)
            self.side_upd_btn.configure(text="↻  Check for updates")
            if manual:
                messagebox.showinfo(APP_NAME, f"You're on the latest version ({VERSION}).")
            return
        self._upd_status(f"Version {latest} is available.", ACCENT_TXT)
        self.side_upd_btn.configure(text=f"●  Update to {latest}")
        self._log(f"[update] Version {latest} is available (installed: {VERSION}).")
        notes = info["notes"]
        if len(notes) > 700:
            notes = notes[:700].rstrip() + "…"
        can_install = bool(getattr(sys, "frozen", False) and info["asset_url"])
        question = ("Download and install it now? Gallery Studio will restart." if can_install
                    else "Open the GitHub page to get it?")
        body = f"Gallery Studio {latest} is available. You have {VERSION}.\n\n"
        if notes:
            body += f"What's new:\n{notes}\n\n"
        if not messagebox.askyesno(APP_NAME, body + question):
            return
        if not can_install:
            if getattr(sys, "frozen", False):
                messagebox.showinfo(APP_NAME, "That version doesn't have an exe attached yet, so the page will open "
                                              "instead. Download it there, or build it with build.bat.")
            webbrowser.open(info["page"])
            return
        self._download_update(info)

    def _download_update(self, info):
        if self.running:
            messagebox.showinfo(APP_NAME, "Stop the queue before installing the update.")
            return
        url = info["asset_url"]
        if not trusted_url(url):
            messagebox.showerror(APP_NAME, "The download link isn't on GitHub, so the update was cancelled.")
            return
        target = sys.executable + ".download"
        self.upd_busy = True
        self.upd_btn.configure(state="disabled")
        self._upd_status("Downloading… 0%")
        self.show("settings")

        def work():
            try:
                req = urllib.request.Request(url, headers={"User-Agent": f"GalleryStudio/{VERSION}"})
                with urllib.request.urlopen(req, timeout=60) as r:
                    if not trusted_url(r.geturl()):
                        raise RuntimeError("Download was redirected away from GitHub.")
                    total = int(r.headers.get("Content-Length") or info["asset_size"] or 0)
                    done, last = 0, 0.0
                    with open(target, "wb") as f:
                        while True:
                            chunk = r.read(1 << 16)
                            if not chunk:
                                break
                            f.write(chunk)
                            done += len(chunk)
                            if time.time() - last > 0.2:
                                self.q.put(("upd_progress", done, total))
                                last = time.time()
                if info["asset_size"] and done != info["asset_size"]:
                    raise RuntimeError("Download was incomplete.")
                with open(target, "rb") as f:
                    if f.read(2) != b"MZ":
                        raise RuntimeError("Downloaded file isn't a Windows program.")
                self.q.put(("upd_ready", target))
            except Exception as e:  # noqa
                try:
                    os.remove(target)
                except OSError:
                    pass
                self.q.put(("upd_failed", str(e)))
        threading.Thread(target=work, daemon=True).start()

    def _install_update(self, new_path):
        cur = sys.executable
        old = cur + ".old"
        try:
            if os.path.exists(old):
                os.remove(old)
            os.replace(cur, old)
            try:
                os.replace(new_path, cur)
            except OSError:
                os.replace(old, cur)
                raise
        except OSError as e:
            self.upd_busy = False
            self.upd_btn.configure(state="normal")
            self._upd_status("Install failed.", RED)
            messagebox.showerror(APP_NAME, f"Couldn't install the update:\n{e}\n\n"
                                           "If the app is in Program Files, move it to a folder you can write to.")
            return
        self._log("[update] Installed. Restarting…")
        self._collect_cfg()
        self._persist()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("_MEI", "_PYI"))}
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
        kw = {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {}
        try:
            subprocess.Popen([cur], env=env, close_fds=True, **kw)
        except OSError as e:
            messagebox.showinfo(APP_NAME, f"Update installed. Start Gallery Studio again to finish.\n\n({e})")
        self.destroy()

    def _cleanup_old_exe(self):
        if not getattr(sys, "frozen", False):
            return
        for ext in (".old", ".download"):
            try:
                if os.path.exists(sys.executable + ext):
                    os.remove(sys.executable + ext)
            except OSError:
                pass

    # --------------------------- background worker -------------------------
    def _popen(self, cmd):
        kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
        return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                text=True, encoding="utf-8", errors="replace", bufsize=1, env=env, **kw)

    def _worker(self, ids, dest, cfg):
        for jid in ids:
            if self.stop_requested:
                break
            job = self.jobs.get(jid)
            if not job:
                continue
            self.q.put(("job_start", jid))
            rc = self._run_one(job, dest, cfg)
            self.q.put(("job_end", jid, rc, self.stop_requested))
        self.q.put(("queue_done",))

    def _run_one(self, job, dest, cfg):
        try:
            if job.engine == "gallery-dl":
                gdl = [cfg["gdl_exe"]] if cfg.get("gdl_exe") else worker_cmd()
                base = ["-d", dest]
                if cfg.get("cookies"):
                    base += ["--cookies", cfg["cookies"]]
                base += split_args(cfg.get("gdl_extra", ""))
                if cfg.get("prescan"):
                    self.q.put(("job_status", job.id, "Scanning"))
                    count = 0
                    self.proc = self._popen(gdl + base + ["-s", job.url])
                    for line in self.proc.stdout:
                        s = line.strip()
                        if s and not s.startswith(("[", "*")):
                            count += 1
                    self.proc.wait()
                    if self.stop_requested:
                        return -2
                    self.q.put(("total", job.id, count))
                    self.q.put(("job_status", job.id, "Running"))
                cmd = gdl + base + [job.url]
            elif job.engine == "instaloader":
                name = ig_profile(job.url)
                if not name:
                    self.q.put(("lines", job.id, ["instaloader only handles Instagram profile URLs, like "
                                                  "https://www.instagram.com/username/. Use gallery-dl for posts and reels."]))
                    return -3
                cmd = build_il_cmd(cfg, dest, name)
            else:
                exe = find_cdl(cfg.get("cdl_exe", ""))
                if not exe:
                    self.q.put(("lines", job.id, ["Couldn't find Cyberdrop-DL. Install it, or set its path in "
                                                  "Settings > Cyberdrop-DL > Executable."]))
                    return -3
                ver = cdl_version(exe)
                cmd = build_cdl_cmd(cfg, dest, job.url, exe, ver)
                self.q.put(("lines", job.id, [f"Cyberdrop-DL {'.'.join(map(str, ver)) if ver else '(unknown version)'}: "
                                              + " ".join(cmd[1:])]))
                cdl_started = time.time()

            b0, f0, _ = scan_dir(dest)
            stop_evt = threading.Event()

            def sizer():
                while True:
                    done = stop_evt.wait(2.0)
                    b, n, part = scan_dir(dest)
                    self.q.put(("scan", job.id, max(0, b - b0), max(0, n - f0), part))
                    if done:
                        return
            t = threading.Thread(target=sizer, daemon=True)
            t.start()
            try:
                self.proc = self._popen(cmd)
            except FileNotFoundError:
                stop_evt.set()
                t.join(timeout=30)
                self.q.put(("lines", job.id, [f"Couldn't start '{cmd[0]}'. Set the executable in Settings."]))
                return -3
            batch, last = [], time.time()
            for line in self.proc.stdout:
                batch.append(line.rstrip())
                if time.time() - last > 0.15 or len(batch) > 40:
                    self.q.put(("lines", job.id, batch))
                    batch, last = [], time.time()
            if batch:
                self.q.put(("lines", job.id, batch))
            rc = self.proc.wait()
            stop_evt.set()
            t.join(timeout=60)
            if job.engine == "cyberdrop-dl" and not self.stop_requested:
                self.q.put(("cdl_report", job.id, read_cdl_report(cdl_started)))
            return -2 if self.stop_requested else rc
        except Exception as e:  # noqa
            self.q.put(("lines", job.id, [f"Error: {e}"]))
            return -1

    # ------------------------------ UI updates ------------------------------
    def _log(self, text):
        self._append_log([f"[{time.strftime('%H:%M:%S')}] {text}"])

    def _append_log(self, lines):
        self.log.configure(state="normal")
        self.log.insert("end", "\n".join(lines) + "\n")
        n = int(self.log.index("end-1c").split(".")[0])
        if n > 5000:
            self.log.delete("1.0", f"{n - 4000}.0")
        self.log.configure(state="disabled")
        self.log.see("end")

    def clear_log(self):
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    def save_log(self):
        f = filedialog.asksaveasfilename(defaultextension=".txt", initialfile="gallery-studio-log.txt")
        if f:
            with open(f, "w", encoding="utf-8") as fh:
                fh.write(self.log.get("1.0", "end"))

    def _tag(self, status):
        return {"Completed": "completed", "Running": "running", "Scanning": "running", "Failed": "failed",
                "Needs attention": "attention", "Stopped": "stopped"}.get(status, "queued")

    def _row_values(self, j):
        done = j.files + j.skipped
        files = f"{done}/{j.total}" if j.total else (str(j.files) if (j.files or j.status != "Queued") else "—")
        return (j.url, j.engine, j.status, files, bar_text(j.frac()), fmt_bytes(j.size) if j.size else "—")

    def _refresh_all(self):
        sel = set(self.tree.selection())
        self.tree.delete(*self.tree.get_children())
        for j in self.jobs.values():
            self.tree.insert("", "end", iid=str(j.id), values=self._row_values(j), tags=(self._tag(j.status),))
        keep = [i for i in sel if self.tree.exists(i)]
        if keep:
            self.tree.selection_set(keep)
        self._refresh_counts()

    def _refresh_row(self, j):
        if self.tree.exists(str(j.id)):
            self.tree.item(str(j.id), values=self._row_values(j), tags=(self._tag(j.status),))

    def _refresh_counts(self):
        js = list(self.jobs.values())
        q = sum(j.status == "Queued" for j in js)
        c = sum(j.status == "Completed" for j in js)
        a = sum(j.status in ("Failed", "Needs attention", "Stopped") for j in js)
        self.counts_lbl.configure(text=f"{q} queued   ·   {c} completed   ·   {a} need attention")
        self.stop_btn.configure(state="normal" if self.running else "disabled",
                                text_color=TEXT if self.running else DIM)
        self.start_btn.configure(state="disabled" if self.running else "normal")

    def _refresh_live(self):
        total = sum(j.size for j in self.jobs.values())
        self.stat["dl"].configure(text=fmt_bytes(total))
        self.total_lbl.configure(text=f"{fmt_bytes(total)} downloaded")
        self.stat["active"].configure(text=f"{1 if self.running and self.active_id else 0:02d}")

        if self.running and len(self.speed_win) >= 2:
            (t0, b0), (t1, b1) = self.speed_win[0], self.speed_win[-1]
            spd = (b1 - b0) / (t1 - t0) if t1 > t0 else 0
            self.stat["speed"].configure(text=f"{fmt_bytes(max(spd, 0))}/s")
        elif not self.running:
            self.stat["speed"].configure(text="0 B/s")

        # queue progress bar
        if self.run_total:
            frac_cur = 0.0
            j = self.jobs.get(self.active_id) if self.active_id else None
            if j and j.frac() is not None:
                frac_cur = j.frac()
            self.qbar.set(min(1.0, (self.run_done + frac_cur) / self.run_total))
            self.jobs_lbl.configure(text=f"{self.run_done} / {self.run_total} jobs processed")
        else:
            self.qbar.set(0)
            self.jobs_lbl.configure(text="")
        self.qstate_lbl.configure(text=self.queue_state)

        # current file
        part = self.cur_part
        active = bool(self.running and part and time.time() - part[2] < 8)
        if active:
            self.cur_state_lbl.configure(text="Downloading")
            self.cur_name_lbl.configure(text=f"{part[0][:-5] if part[0].endswith('.part') else part[0]}  ·  {fmt_bytes(part[1])} so far")
            if not self.cur_indet:
                self.cbar.configure(mode="indeterminate")
                self.cbar.start()
                self.cur_indet = True
        else:
            self.cur_state_lbl.configure(text="Waiting for a download" if not self.running else "Working…")
            self.cur_name_lbl.configure(text="No active file")
            if self.cur_indet:
                self.cbar.stop()
                self.cbar.configure(mode="determinate")
                self.cbar.set(0)
                self.cur_indet = False

    def _handle(self, msg):
        kind = msg[0]
        if kind == "job_start":
            j = self.jobs.get(msg[1])
            if j:
                self.active_id = j.id
                j.status = "Running"
                self._refresh_row(j)
        elif kind == "job_status":
            j = self.jobs.get(msg[1])
            if j:
                j.status = msg[2]
                self._refresh_row(j)
        elif kind == "total":
            j = self.jobs.get(msg[1])
            if j:
                j.total = msg[2] or None
                self._log(f"[{j.engine}] pre-scan found {msg[2]} file(s)")
                self._refresh_row(j)
        elif kind == "lines":
            j = self.jobs.get(msg[1])
            out = []
            for s in msg[2]:
                if not s:
                    continue
                out.append(f"[{j.engine if j else '?'}] {s}")
                if j and j.engine == "gallery-dl":
                    if s.startswith("#"):
                        j.skipped += 1
                    elif s.startswith(("[", "*")):
                        if "[error]" in s.lower():
                            j.errors += 1
                    else:
                        j.files += 1
                elif j and j.engine == "instaloader":
                    m = IL_PROGRESS.match(s)
                    if m:
                        j.files, j.total = int(m.group(1)), int(m.group(2)) or None
                    elif "error" in s.lower() or "fatal" in s.lower():
                        j.errors += 1
            if out:
                self._append_log(out)
            if j:
                self._refresh_row(j)
        elif kind == "scan":
            j = self.jobs.get(msg[1])
            if j:
                j.size = msg[2]
                if j.engine == "cyberdrop-dl":
                    j.files = msg[3]
                self.cur_part = msg[4]
                self.speed_win.append((time.time(), sum(x.size for x in self.jobs.values())))
                self._refresh_row(j)
        elif kind == "cdl_report":
            self.cdl_reports[msg[1]] = msg[2]
        elif kind == "job_end":
            _, jid, rc, stopped = msg
            j = self.jobs.get(jid)
            if j:
                if rc == -2 or stopped:
                    j.status = "Stopped"
                elif rc == 0:
                    j.status = "Completed"
                elif j.files > 0 or j.size > 0:
                    j.status = "Needs attention"
                else:
                    j.status = "Failed"
                if j.engine == "cyberdrop-dl" and j.status == "Completed":
                    self._apply_cdl_report(j, self.cdl_reports.pop(jid, None))
                self._log(f"[{j.engine}] {j.status}: {j.url}  ({j.files} files, {fmt_bytes(j.size)})")
                self._refresh_row(j)
            self.run_done += 1
            self.active_id = None
            self.cur_part = None
            self._persist()
        elif kind == "queue_done":
            self.running = False
            self.proc = None
            self.active_id = None
            failed = any(j.status in ("Failed", "Needs attention") for j in self.jobs.values())
            self.queue_state = "Queue stopped" if self.stop_requested else ("Finished with issues" if failed else "Queue finished")
            self._log(self.queue_state)
            self._refresh_counts()
            self._persist()
        elif kind == "gdl_log":
            self._append_log([f"[gallery-dl] {x}" for x in msg[1]])
        elif kind == "gdl_done":
            _, mode, rc, ver = msg
            self.gdl_update_btn.configure(state="normal")
            self.gdl_ver_btn.configure(state="normal")
            if rc == 0 and not ver.startswith("error"):
                self.gdl_tool_lbl.configure(text=("Update finished — " if mode == "update" else "") + f"version {ver}", text_color=GREEN)
            else:
                self.gdl_tool_lbl.configure(text=f"Failed ({ver}). See Activity log.", text_color=RED)
            self._log(f"[gallery-dl] {'update' if mode == 'update' else 'version check'} done (code {rc}): {ver}")
        elif kind == "upd_result":
            self._on_upd_result(msg[1], msg[2], msg[3])
        elif kind == "upd_progress":
            done, total = msg[1], msg[2]
            self._upd_status(f"Downloading… {int(done * 100 / total)}%" if total else f"Downloading… {fmt_bytes(done)}")
        elif kind == "upd_ready":
            self._upd_status("Installing…")
            self._install_update(msg[1])
        elif kind == "upd_failed":
            self.upd_busy = False
            self.upd_btn.configure(state="normal")
            self._upd_status("Update failed.", RED)
            self._log(f"[update] Failed: {msg[1]}")
            messagebox.showerror(APP_NAME, f"The update didn't download:\n{msg[1]}")
        elif kind == "cdl_test":
            self.cdl_test_lbl.configure(text=msg[1], text_color=GREEN if msg[2] else RED)

    def _tick(self):
        try:
            while True:
                self._handle(self.q.get_nowait())
        except queue.Empty:
            pass
        except Exception as e:  # noqa
            self._log(f"UI error: {e}")
        self._refresh_counts()
        self._refresh_live()
        self.after(250, self._tick)


if __name__ == "__main__":
    App().mainloop()
