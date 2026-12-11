"""
Gesture Control - hands-free scrolling, air mouse, clicks and swipes.

GESTURES (all with one hand, in front of the webcam)
  Pointer      index finger up, other fingers folded   -> move the mouse cursor
  Left click   pinch thumb + index fingertip           -> click (hold the pinch to drag)
  Right click  pinch thumb + middle fingertip          -> right click
  Scroll up    two fingers up (index + middle)         -> scroll up, speeds up while held
  Scroll down  three fingers up (index + middle + ring)-> scroll down, speeds up while held
  Swipe        open hand (3-4 fingers up), quick sweep left or right
                                                       -> next/previous tab (or slide / back-forward)
               The hand coming back after a swipe is ignored, so it never swipes the other way.
  Middle finger (shown for about 0.3 s, from the front or the back of the hand)
               -> plays a video fullscreen (put it next to this script as middle_video.mp4,
                  or pick any file in Settings). If the video is missing it shows a big message.
                  Not recognised well? Press t in the preview (or Settings -> "Teach my middle
                  finger") and show it the way YOU show it: the app learns your hand shape.
  Hold palm    open hand held still for 0.8 s          -> play / pause the music or video
  Hold fist    fist held for 1 s                        -> only if the current app's profile maps it
  Thumbs up / down  fist with the thumb straight up or down, held
                                                       -> volume up / down (speeds up the longer you hold)
  Fist sweep   fist moved quickly left or right        -> previous / next track
  Lock         thumb + pinky out, other fingers folded, held 1 s -> locks / unlocks ALL gestures
  Screenshot   both hands make a frame (two L shapes facing each other), held ~0.5 s
                                                       -> saves a screenshot (whole screen or the framed area)
  Either hand works. With both hands in view, 'Main hand' in Settings (or Auto = the hand held
  highest) decides which one controls the mouse and gestures.
  Swipe up/down  open hand, quick sweep up or down      -> only if the current app's profile maps it
  Anything else does nothing.

PER-APP PROFILES (gesture_profiles.json, created on first run, edit it any time - no restart needed)
  The app looks at which window is in front (program name + window title) and picks the first
  matching profile. A profile can give each gesture a different action. Example: in YouTube a
  swipe right skips 10 s, in PowerPoint it goes to the next slide, in Spotify it plays the next
  track, in a normal browser tab it switches tabs. Gestures a profile does not mention fall back to
  the defaults. Set a gesture to null to switch it off in that app. Tray menu -> "Edit app profiles".
  Gestures you can map: swipe_left, swipe_right, swipe_up, swipe_down, palm_hold, fist_hold,
  scroll_up (two fingers), scroll_down (three fingers), thumb_up, thumb_down (held),
  fist_swipe_left, fist_swipe_right.
  Window detection works on Windows (best), and by program name on macOS.

ON-SCREEN FEEDBACK (Windows)
  A small badge shows the gesture the app sees, how far along a hold gesture is (palm hold, lock,
  swipe, screenshot frame), what an action did ("Next tab"), the volume, and a red LOCKED label.
  A ring follows your cursor while you point: it shrinks while you drag, turns purple for a right
  click, and pulses on every click. Screenshots flash the screen. All of it is click-through, never
  takes focus, and can be switched off in Settings, from the tray menu, or with o in the preview.

TRAY APP
  Runs in the system tray: toggle tracking (turns the camera off when disabled),
  show/hide the camera preview, open the Settings window (sliders), or quit.
  Settings are saved to gesture_settings.json next to this script.

KEYS in the preview window
  q = quit, p = pause/resume gestures, 1 = scroll, 2 = pointer, 3 = swipe, 4 = middle-finger easter egg, 5 = media gestures, 6 = screenshot (on/off), l = lock / unlock, o = on-screen feedback
  t = teach the middle-finger gesture, d = show finger numbers (debug)

Install:
  pip install opencv-python mediapipe pyautogui pystray pillow
  (without pystray the app still works: preview window only, no tray/settings UI)

Run:  python gesture_control.py          (add --no-tray to skip the tray/settings UI)
"""

import ctypes
import html
import json
import math
import os
import pathlib
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.request
import webbrowser
from collections import Counter, deque
from dataclasses import dataclass, fields

import cv2
import mediapipe as mp
import pyautogui
from mediapipe.tasks import python as mp_python
from mediapipe.tasks.python import vision

# Make Windows report real screen pixels when display scaling is on.
try:
    ctypes.windll.user32.SetProcessDPIAware()
except Exception:
    pass

# ---------------- Fixed constants (rarely need changing) ----------------
TICK = 0.03             # seconds between scroll events
MAX_STEP = 80           # absolute max scroll clicks per tick
LOST_GRACE = 0.4        # seconds before a lost hand releases buttons / resets state
PINCH_MIN_REACH = 1.3   # fingertip must be this far from the wrist (in palm lengths)
                        # for a pinch to count - stops a plain fist from clicking
SWIPE_WINDOW = 0.6          # look at hand movement over the last this-many seconds
SWIPE_MIN_SPEED = 0.6       # sweep must be at least this fast (frame widths per second)
SWIPE_COOLDOWN = 0.5        # minimum gap between two swipes
SWIPE_OPPOSITE_LOCK = 1.0   # after a swipe, ignore the opposite direction this long
                            # (this is the hand coming back - it is not a new swipe)
SWIPE_OPEN_GRACE = 0.3      # the hand only needs to be "open" (3+ fingers) this recently
SWIPE_QUIET = 0.5           # no scrolling right after a swipe
MIDDLE_WINDOW = 0.4         # the middle finger is judged over the last 0.4 s of frames...
MIDDLE_SPAN = 0.25          # ...it must have been seen for at least this long...
MIDDLE_FRAC = 0.7           # ...in at least this share of those frames (tolerates flicker)
VIDEO_PROFILE_NAME = "gesture_control_video_profile"   # browser profile folder used only for the video
VIDEO_HANDOFF_GRACE = 3.0   # if the browser process ends sooner than this, it just handed over to
                            # an already-open window - then only the timer decides
THUMB_MIN_LEN = 0.55        # thumb (knuckle to tip) at least this long, in palm lengths...
THUMB_VERTICAL = 0.8        # ...and pointing mostly straight up or down
THUMB_HOLD = 0.25           # a thumbs up/down must be held this long before it acts
THUMB_MAX_RAMP = 3          # volume keys per tick grow by up to this many while you keep holding
LOCK_HOLD = 1.0             # hold thumb + pinky this long to lock / unlock
FRAME_WINDOW = 0.6          # the two-hand frame is judged over the last 0.6 s...
FRAME_SPAN = 0.45           # ...it must have been held at least this long...
FRAME_FRAC = 0.7            # ...in at least this share of those frames
FRAME_MIN_SIZE = 0.18       # the two corners must be at least this far apart (share of frame diagonal)
SCREENSHOT_COOLDOWN = 3.0
TEACH_COUNTDOWN = 3.0       # seconds to get ready when teaching the gesture
TEACH_SECONDS = 3.0         # seconds of recording
TEACH_MIN_FRAMES = 20       # need at least this many frames with a hand
MIDDLE_COOLDOWN = 10.0      # seconds before it can fire again (longer if the video is longer)
THREE_HOLD = 0.3            # hold 3 fingers this long before scroll-down starts
THREE_MAX_HSPEED = 0.45     # ...and keep the hand this still sideways
RIGHT_CLICK_COOLDOWN = 0.4
PALM_HOLD = 0.8             # open hand held still this long -> palm_hold
FIST_HOLD = 1.0             # fist held this long -> fist_hold
STILL_SPEED = 0.25          # slower than this (frame sizes per second) counts as "still"
VERTICAL_WARMUP = 0.8       # ignore up/down swipes right after the hand appears (raising your hand)
APP_POLL = 0.4              # how often to check which app is in front (seconds)
# -----------------------------------------------------------------------

HERE = os.path.dirname(os.path.abspath(__file__))
MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/hand_landmarker/"
    "hand_landmarker/float16/1/hand_landmarker.task"
)
MODEL_PATH = os.path.join(HERE, "hand_landmarker.task")
SETTINGS_PATH = os.path.join(HERE, "gesture_settings.json")
PROFILES_PATH = os.path.join(HERE, "gesture_profiles.json")
TEMPLATE_PATH = os.path.join(HERE, "middle_template.json")

# Where screenshots are saved. Change this line to use another folder. A folder chosen in the
# Settings window (or "screenshot_folder" in gesture_settings.json) overrides it.
DEFAULT_SCREENSHOT_FOLDER = r"C:\Users\admin\OneDrive\Pictures\Screenshots 1"

pyautogui.PAUSE = 0
pyautogui.FAILSAFE = False

# (knuckle, fingertip) landmark ids for index, middle, ring, pinky
FINGER_IDS = [(5, 8), (9, 12), (13, 16), (17, 20)]
FINGER_UP = 1.5          # fingertip this far (x knuckle distance) from the wrist -> finger is UP
FINGER_DOWN = 1.3        # ...and has to drop below this to count as folded again (hysteresis)
FINGER_DOMINANCE = 0.35  # if index+middle are both up but one is clearly higher, the
                         # lower one is treated as folded (pointer vs middle-finger vs two-finger)
VOTE_FRAMES = 5          # the pose is the majority of the last few frames (stops flicker)

HAND_CONNECTIONS = [
    (0, 1), (1, 2), (2, 3), (3, 4),
    (0, 5), (5, 6), (6, 7), (7, 8),
    (5, 9), (9, 10), (10, 11), (11, 12),
    (9, 13), (13, 14), (14, 15), (15, 16),
    (13, 17), (17, 18), (18, 19), (19, 20),
    (0, 17),
]


# ============================ Settings & state ============================
@dataclass
class Settings:
    camera_index: int = 0
    enable_scroll: bool = True
    enable_pointer: bool = True
    enable_swipe: bool = True
    enable_media: bool = True        # thumbs = volume, palm hold = play/pause, fist sweep = tracks
    enable_lock: bool = True         # thumb + pinky pose locks / unlocks every gesture
    enable_screenshot: bool = True   # both hands make a frame -> screenshot
    screenshot_mode: str = "full"    # "full" screen, or "frame" = only the area your hands frame
    screenshot_clipboard: bool = True
    screenshot_folder: str = ""      # empty = DEFAULT_SCREENSHOT_FOLDER (near the top of the file)
    main_hand: str = "auto"          # "auto", "right" or "left": which hand controls things
    swap_hand_labels: bool = False   # tick if your camera reports left/right the wrong way round
    overlay_enabled: bool = True     # on-screen feedback: badge, cursor ring, flashes (Windows)
    overlay_badge: bool = True
    overlay_ring: bool = True
    overlay_flash: bool = True
    overlay_position: str = "bottom"  # where the badge sits: "bottom" or "top"
    overlay_opacity: float = 0.9
    enable_middle: bool = True       # middle-finger easter egg
    middle_action: str = "video"     # "video" (fullscreen) or "message"
    middle_video: str = "middle_video.mp4"   # file name next to this script, or a full path
    middle_message: str = "Fuck you"         # shown if action is "message" or the video is missing
    show_preview: bool = True
    use_profiles: bool = True        # per-app profiles (gesture_profiles.json)
    # scrolling
    scroll_min_speed: int = 2
    scroll_max_speed: int = 40
    ramp_time: float = 2.5
    invert_scroll: bool = False
    # pointer
    pointer_smoothing: float = 0.5   # 0 = raw/fast, 0.9 = very smooth/slow
    pointer_margin: float = 0.15     # edge of the camera frame that is ignored
    pointer_landmark: int = 5        # 5 = index knuckle (steady clicks), 8 = fingertip
    pinch_threshold: float = 0.28    # how close the fingertips must be to click
    # swipe
    swipe_reach: float = 0.22        # sweep distance (fraction of frame width); smaller = easier
    swipe_action: str = "tabs"       # "tabs", "slides" or "history"

    def load(self):
        try:
            with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return
        for fld in fields(self):
            if fld.name in data:
                try:
                    setattr(self, fld.name, type(getattr(self, fld.name))(data[fld.name]))
                except Exception:
                    pass

    def save(self):
        try:
            with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
                json.dump({fld.name: getattr(self, fld.name) for fld in fields(self)}, f, indent=2)
        except Exception as e:
            print(f"Could not save settings: {e}")


class RunState:
    def __init__(self):
        self.enabled = True     # False = camera released (tray "Tracking" unchecked)
        self.paused = False     # True = camera on, gestures ignored
        self.quit = False
        self.has_tray = False
        self.error = None
        self.app_name = ""
        self.app_title = ""
        self.recent_apps = []   # [(program, window title)], newest first
        self.teach_request = False
        self.forget_template = False
        self.locked = False     # all gestures ignored (thumb + pinky, key l, or the tray menu)


# ============================ Helpers ============================
def ensure_model():
    if not os.path.exists(MODEL_PATH):
        print("Downloading hand landmark model (one time)...")
        try:
            urllib.request.urlretrieve(MODEL_URL, MODEL_PATH)
        except Exception as e:
            sys.exit(
                f"Could not download the model: {e}\n"
                f"Download it manually from:\n{MODEL_URL}\n"
                f"and save it as: {MODEL_PATH}"
            )


def dist(a, b, w, h):
    return math.hypot((a.x - b.x) * w, (a.y - b.y) * h)


def d3(a, b, w, h):
    """Distance between two landmarks in pixel-like units, including depth (z)."""
    dz = (getattr(a, "z", 0.0) - getattr(b, "z", 0.0)) * w
    return math.sqrt(((a.x - b.x) * w) ** 2 + ((a.y - b.y) * h) ** 2 + dz ** 2)


def finger_ext(lm, mcp, tip, w, h):
    """How far the fingertip is from the wrist compared with the knuckle (~2 = straight,
    ~1 = folded). Uses depth too, so a finger pointing at the camera still counts as up."""
    base = d3(lm[mcp], lm[0], w, h)
    return d3(lm[tip], lm[0], w, h) / base if base > 1e-6 else 0.0


def hand_signature(lm, w, h):
    """Shape of the hand independent of where it is, how big it is and how it is turned in the
    image: 21 points (across, along, depth) with the wrist at the origin, the wrist->middle
    knuckle direction pointing up, and that distance as 1."""
    z = lambda p: getattr(p, "z", 0.0) * w
    wx, wy, wz = lm[0].x * w, lm[0].y * h, z(lm[0])
    pts = [(p.x * w - wx, p.y * h - wy, z(p) - wz) for p in lm]
    ax, ay = pts[9][0], pts[9][1]
    n2 = math.hypot(ax, ay) or 1e-6
    ux, uy = ax / n2, ay / n2
    scale = math.sqrt(pts[9][0] ** 2 + pts[9][1] ** 2 + pts[9][2] ** 2) or 1e-6
    return [((-x * uy + y * ux) / scale, -(x * ux + y * uy) / scale, dz / scale) for x, y, dz in pts]


def signature_distance(a, b):
    tot = 0.0
    for p, q in zip(a, b):
        tot += (p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2 + (0.3 * (p[2] - q[2])) ** 2
    return math.sqrt(tot / max(1, len(a)))


def build_template(samples):
    n = len(samples)
    mean = [[sum(sm[k][c] for sm in samples) / n for c in range(3)] for k in range(len(samples[0]))]
    spreads = sorted(signature_distance(sm, mean) for sm in samples)
    p90 = spreads[int(0.9 * (n - 1))]
    return {"signature": mean, "threshold": min(0.25, max(0.12, 1.8 * p90 + 0.04)), "samples": n}


def load_template():
    try:
        with open(TEMPLATE_PATH, "r", encoding="utf-8") as f:
            t = json.load(f)
        if len(t["signature"]) == 21 and float(t["threshold"]) > 0:
            return t
    except Exception:
        pass
    return None


def save_template(template):
    try:
        with open(TEMPLATE_PATH, "w", encoding="utf-8") as f:
            json.dump(template, f)
    except Exception as e:
        print(f"Could not save the learned gesture: {e}")


def mirror_signature(sig):
    """The same hand shape as seen on the other hand."""
    return [(-a, b, c) for a, b, c in sig]


def simple_fingers(lm, w, h):
    """[index, middle, ring, pinky] up? (no memory - used for the second hand)"""
    return [finger_ext(lm, mcp, tip, w, h) > (FINGER_UP + FINGER_DOWN) / 2 for mcp, tip in FINGER_IDS]


def l_shape(lm, w, h):
    """If the hand makes an 'L' (index finger and thumb out, the other fingers folded) return
    (corner, index direction, thumb direction) in pixels, else None."""
    i, m, r, p = simple_fingers(lm, w, h)
    if not i or m or r or p:
        return None
    hs = max(dist(lm[0], lm[9], w, h), 1e-6)
    if dist(lm[4], lm[5], w, h) < 0.7 * hs:                       # thumb must stick out
        return None
    ix, iy = (lm[8].x - lm[5].x) * w, (lm[8].y - lm[5].y) * h
    tx, ty = (lm[4].x - lm[2].x) * w, (lm[4].y - lm[2].y) * h
    ni, nt = math.hypot(ix, iy), math.hypot(tx, ty)
    if ni < 1e-6 or nt < 1e-6:
        return None
    iv, tv = (ix / ni, iy / ni), (tx / nt, ty / nt)
    if abs(iv[0] * tv[0] + iv[1] * tv[1]) > 0.6:                  # roughly a right angle
        return None
    return (lm[5].x * w, lm[5].y * h), iv, tv


def frame_corners(hand_a, hand_b, w, h):
    """Two L-shaped hands whose arms face each other like the corners of a photo frame.
    Returns the two corner points (pixels) or None."""
    a, b = l_shape(hand_a, w, h), l_shape(hand_b, w, h)
    if a is None or b is None:
        return None
    (ca, ia, ta), (cb, ib, tb) = a, b
    dx, dy = cb[0] - ca[0], cb[1] - ca[1]
    d = math.hypot(dx, dy)
    if d < FRAME_MIN_SIZE * math.hypot(w, h):
        return None
    ux, uy = dx / d, dy / d
    toward = lambda v, sign: sign * (v[0] * ux + v[1] * uy) > 0.25
    if not (toward(ia, 1) and toward(ta, 1) and toward(ib, -1) and toward(tb, -1)):
        return None                                               # the L's must open towards each other
    dot = lambda p, q: p[0] * q[0] + p[1] * q[1]
    if not ((dot(ia, ib) < -0.6 and dot(ta, tb) < -0.6) or (dot(ia, tb) < -0.6 and dot(ta, ib) < -0.6)):
        return None                                               # and be parallel to each other's edges
    return ca, cb


def screenshots_folder(settings):
    return settings.screenshot_folder or DEFAULT_SCREENSHOT_FOLDER


def copy_image_to_clipboard(path):
    """Windows only: put the screenshot on the clipboard so you can paste it straight away."""
    if sys.platform != "win32":
        return False
    safe = path.replace("'", "''")
    script = ("Add-Type -AssemblyName System.Windows.Forms,System.Drawing; "
              f"$img = [System.Drawing.Image]::FromFile('{safe}'); "
              "[System.Windows.Forms.Clipboard]::SetImage($img); $img.Dispose()")
    try:
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Sta", "-Command", script],
                       capture_output=True, timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return True
    except Exception:
        return False


def post_screenshot(path, clipboard):
    """Shutter sound + clipboard, off the main loop."""
    try:
        import winsound
        winsound.Beep(1100, 60)
    except Exception:
        pass
    if clipboard:
        copy_image_to_clipboard(path)


MESSAGE_PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>Hey!</title>
<style>html,body{height:100%;margin:0}body{display:flex;align-items:center;justify-content:center;
background:#111;color:#fff;font-family:Arial Black,Segoe UI,sans-serif}
b{font-size:9vw;font-weight:900;text-align:center;padding:2rem}</style></head>
<body><b>{{MSG}}</b></body></html>"""


def find_chrome():
    candidates = [
        os.path.join(os.environ.get("ProgramFiles", ""), "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(os.environ.get("ProgramFiles(x86)", ""), "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Chrome", "Application", "chrome.exe"),
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    ]
    for c in candidates:
        if c and os.path.exists(c):
            return c
    for name in ("google-chrome", "chrome", "chromium"):
        found = shutil.which(name)
        if found:
            return found
    return None


def open_message_page(message):
    """Open Chrome (or the default browser) with the message in big bold text."""
    try:
        page = os.path.join(HERE, "gesture_message.html")
        with open(page, "w", encoding="utf-8") as f:
            f.write(MESSAGE_PAGE.replace("{{MSG}}", html.escape(message)))
        url = pathlib.Path(page).as_uri()
        chrome = find_chrome()
        if chrome:
            subprocess.Popen([chrome, "--new-window", url])
        else:
            webbrowser.open(url)
    except Exception as e:
        print(f"Could not open the browser: {e}")


VIDEO_PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>Video</title>
<style>html,body{margin:0;height:100%;background:#000;overflow:hidden;cursor:none}
video{width:100%;height:100%;object-fit:contain}</style></head>
<body><video id="v" src="{{SRC}}" autoplay playsinline></video>
<script>var v=document.getElementById('v');v.play().catch(function(){});
v.addEventListener('ended',function(){
  document.title='VIDEO_ENDED';           /* the app watches for this and shuts the window */
  v.pause();v.removeAttribute('src');v.load();   /* no media session left for play/pause keys */
  try{window.close();}catch(e){}
});</script></body></html>"""


def find_chromium():
    """Chrome, or Edge (same engine, same switches), for the fullscreen video window."""
    chrome = find_chrome()
    if chrome:
        return chrome
    candidates = [
        os.path.join(os.environ.get("ProgramFiles(x86)", ""), "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(os.environ.get("ProgramFiles", ""), "Microsoft", "Edge", "Application", "msedge.exe"),
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    ]
    for c in candidates:
        if c and os.path.exists(c):
            return c
    return shutil.which("microsoft-edge") or shutil.which("msedge")


def resolve_video_path(path):
    """Full path of the video if the file exists, else None. Relative names are looked up
    in the folder of this script."""
    if not path:
        return None
    full = path if os.path.isabs(path) else os.path.join(HERE, path)
    return full if os.path.isfile(full) else None


def video_duration(path):
    """Length of the video in seconds, or None if it cannot be read."""
    try:
        cap = cv2.VideoCapture(path)
        fps = cap.get(cv2.CAP_PROP_FPS)
        frames = cap.get(cv2.CAP_PROP_FRAME_COUNT)
        cap.release()
        if fps and fps > 0 and frames and frames > 0:
            return frames / fps
    except Exception:
        pass
    return None


def kill_process_tree(proc):
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True, timeout=5)
        else:
            proc.terminate()
    except Exception:
        pass


def stale_video_players_script():
    """PowerShell that stops every browser process started for the video (found by its profile
    folder name). The name is split so this command never matches itself, and the command uses
    single quotes only, so Windows command-line quoting cannot mangle it."""
    half = len(VIDEO_PROFILE_NAME) // 2
    a, b = VIDEO_PROFILE_NAME[:half], VIDEO_PROFILE_NAME[half:]
    return (f"$n = '{a}' + '{b}'; "
            "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like ('*' + $n + '*') "
            "-and $_.ProcessId -ne $PID } "
            "| ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }")


def kill_stale_video_players():
    """Close any leftover Chrome/Edge started for the video. A forgotten one can answer the
    Play/Pause media key and start the video's audio again."""
    try:
        if sys.platform == "win32":
            subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                            stale_video_players_script()],
                           capture_output=True, timeout=10,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            subprocess.run(["pkill", "-f", VIDEO_PROFILE_NAME], capture_output=True, timeout=5)
    except Exception:
        pass


def sweep_video_players_async():
    threading.Thread(target=kill_stale_video_players, daemon=True).start()


def play_video_fullscreen(video_path):
    """Play the video fullscreen with sound in its own Chrome/Edge window that closes itself
    when the video ends. Returns (video length in seconds or None, browser process or None)."""
    duration = video_duration(video_path)
    proc = None
    page = os.path.join(HERE, "gesture_video.html")
    with open(page, "w", encoding="utf-8") as f:
        f.write(VIDEO_PAGE.replace("{{SRC}}", html.escape(pathlib.Path(video_path).as_uri())))
    url = pathlib.Path(page).as_uri()
    browser = find_chromium()
    if browser:
        profile = os.path.join(tempfile.gettempdir(), VIDEO_PROFILE_NAME)
        proc = subprocess.Popen([
            browser, "--kiosk", "--autoplay-policy=no-user-gesture-required",
            f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check",
            "--disable-features=HardwareMediaKeyHandling",   # this window must not react to Play/Pause keys
            "--disable-background-mode",                      # and must not keep running after it is closed
            url])
        # backup: if the page could not close itself, close the window well after the video ended
        timer = threading.Timer((duration or 60.0) + 20.0, kill_process_tree, args=(proc,))
        timer.daemon = True
        timer.start()
    elif sys.platform == "win32" and hasattr(os, "startfile"):
        os.startfile(video_path)          # default player (cannot force fullscreen)
    else:
        webbrowser.open(pathlib.Path(video_path).as_uri())
    return duration, proc


def run_middle_action(settings):
    """What the middle finger does. Returns (seconds to pause gesture handling at most,
    the browser process playing the video or None)."""
    try:
        if settings.middle_action == "video":
            video = resolve_video_path(settings.middle_video)
            if video:
                duration, proc = play_video_fullscreen(video)
                return (duration or 5.0), proc
            print(f"Video not found: '{settings.middle_video}'. Put it next to the script "
                  f"({HERE}) or choose it in Settings. Showing the message instead.")
        open_message_page(settings.middle_message)
    except Exception as e:
        print(f"Middle-finger action failed: {e}")
    return 2.0, None


def draw_hand(frame, lm, primary=True):
    """The hand that controls things is drawn bright, the other hand dim."""
    h, w, _ = frame.shape
    pts = [(int(p.x * w), int(p.y * h)) for p in lm]
    line, dot = ((255, 255, 255), (0, 120, 255)) if primary else ((150, 150, 150), (110, 110, 110))
    for a, b in HAND_CONNECTIONS:
        cv2.line(frame, pts[a], pts[b], line, 2)
    for p in pts:
        cv2.circle(frame, p, 4, dot, -1)


# ============================ Active window + profiles ============================
GESTURES = ("swipe_left", "swipe_right", "swipe_up", "swipe_down",
            "palm_hold", "fist_hold", "scroll_up", "scroll_down",
            "thumb_up", "thumb_down", "fist_swipe_left", "fist_swipe_right")
OPPOSITE = {"swipe_left": "swipe_right", "swipe_right": "swipe_left",
            "swipe_up": "swipe_down", "swipe_down": "swipe_up",
            "fist_swipe_left": "fist_swipe_right", "fist_swipe_right": "fist_swipe_left"}
MISSING = object()   # "this profile does not mention that gesture"

BROWSERS = ["chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe"]

# Shortcuts below are the usual defaults of each app - check them against your own setup
# and edit gesture_profiles.json if an app uses something different.
DEFAULT_PROFILES = {
    "_help": ("Each profile: 'match' (program names and/or words in the window title; all given "
              "conditions must match; first matching profile wins) and 'actions'. An action is "
              "{\"keys\": [\"ctrl\", \"tab\"], \"label\": \"Next tab\"} - key names as used by pyautogui. "
              "Scroll actions can add \"repeat\": seconds between key presses. null switches a "
              "gesture off in that app; leaving it out uses the default. Gestures: "
              + ", ".join(GESTURES) + ". Saved changes apply within a couple of seconds."),
    "profiles": [
        {"name": "YouTube (browser)",
         "match": {"process": BROWSERS, "title_contains": ["YouTube"]},
         "actions": {
             "palm_hold": {"keys": ["k"], "label": "Play / pause"},
             "swipe_right": {"keys": ["l"], "label": "Forward 10 s"},
             "swipe_left": {"keys": ["j"], "label": "Back 10 s"},
             "swipe_up": {"keys": ["up"], "label": "Volume up"},
             "swipe_down": {"keys": ["down"], "label": "Volume down"},
             "fist_hold": {"keys": ["m"], "label": "Mute"}}},
        {"name": "Netflix / Prime Video (browser)",
         "match": {"process": BROWSERS, "title_contains": ["Netflix", "Prime Video"]},
         "actions": {
             "palm_hold": {"keys": ["space"], "label": "Play / pause"},
             "swipe_right": {"keys": ["right"], "label": "Forward 10 s"},
             "swipe_left": {"keys": ["left"], "label": "Back 10 s"},
             "swipe_up": {"keys": ["up"], "label": "Volume up"},
             "swipe_down": {"keys": ["down"], "label": "Volume down"},
             "fist_hold": {"keys": ["m"], "label": "Mute"}}},
        {"name": "Browser",
         "match": {"process": BROWSERS},
         "actions": {
             "swipe_left": {"keys": ["ctrl", "shift", "tab"], "label": "Previous tab"},
             "swipe_right": {"keys": ["ctrl", "tab"], "label": "Next tab"},
             "swipe_up": {"keys": ["ctrl", "r"], "label": "Refresh"}}},
        {"name": "PowerPoint slideshow",
         "match": {"process": ["powerpnt.exe"], "title_contains": ["Slide Show", "Slideshow"]},
         "actions": {
             "swipe_right": {"keys": ["right"], "label": "Next slide"},
             "swipe_left": {"keys": ["left"], "label": "Previous slide"},
             "swipe_down": {"keys": ["esc"], "label": "End slideshow"},
             "palm_hold": {"keys": ["b"], "label": "Black screen on/off"}}},
        {"name": "PowerPoint (editing)",
         "match": {"process": ["powerpnt.exe"]},
         "actions": {
             "swipe_up": {"keys": ["f5"], "label": "Start slideshow"},
             "swipe_left": None, "swipe_right": None}},
        {"name": "Spotify",
         "match": {"process": ["spotify.exe"]},
         "actions": {
             "palm_hold": {"keys": ["space"], "label": "Play / pause"},
             "swipe_right": {"keys": ["ctrl", "right"], "label": "Next track"},
             "swipe_left": {"keys": ["ctrl", "left"], "label": "Previous track"},
             "scroll_up": {"keys": ["ctrl", "up"], "label": "Volume up", "repeat": 0.2},
             "scroll_down": {"keys": ["ctrl", "down"], "label": "Volume down", "repeat": 0.2}}},
        {"name": "Zoom",
         "match": {"process": ["zoom.exe"]},
         "actions": {
             "fist_hold": {"keys": ["alt", "a"], "label": "Mute / unmute"},
             "swipe_left": None, "swipe_right": None}},
        {"name": "Microsoft Teams",
         "match": {"process": ["ms-teams.exe", "teams.exe"]},
         "actions": {
             "fist_hold": {"keys": ["ctrl", "shift", "m"], "label": "Mute / unmute"},
             "swipe_left": None, "swipe_right": None}},
        {"name": "VS Code",
         "match": {"process": ["code.exe"]},
         "actions": {
             "swipe_left": {"keys": ["ctrl", "pageup"], "label": "Previous editor tab"},
             "swipe_right": {"keys": ["ctrl", "pagedown"], "label": "Next editor tab"}}},
        {"name": "PDF reader",
         "match": {"process": ["acrord32.exe", "acrobat.exe", "sumatrapdf.exe", "foxitpdfreader.exe"]},
         "actions": {
             "swipe_left": {"keys": ["pageup"], "label": "Previous page"},
             "swipe_right": {"keys": ["pagedown"], "label": "Next page"}}},
    ],
}

_win_api_ready = False


def get_active_window():
    """(program name lower-case, window title, process id) of the window in front. Best effort."""
    global _win_api_ready
    try:
        if sys.platform == "win32":
            user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
            if not _win_api_ready:
                user32.GetForegroundWindow.restype = ctypes.c_void_p
                user32.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
                user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
                user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
                kernel32.OpenProcess.restype = ctypes.c_void_p
                kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
                kernel32.QueryFullProcessImageNameW.argtypes = [
                    ctypes.c_void_p, ctypes.c_ulong, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_ulong)]
                kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
                _win_api_ready = True
            hwnd = user32.GetForegroundWindow()
            if not hwnd:
                return "", "", 0
            n = user32.GetWindowTextLengthW(hwnd)
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            pid = ctypes.c_ulong(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            name = ""
            handle = kernel32.OpenProcess(0x1000, 0, pid.value)   # PROCESS_QUERY_LIMITED_INFORMATION
            if handle:
                size = ctypes.c_ulong(1024)
                pbuf = ctypes.create_unicode_buffer(1024)
                if kernel32.QueryFullProcessImageNameW(handle, 0, pbuf, ctypes.byref(size)):
                    name = os.path.basename(pbuf.value)
                kernel32.CloseHandle(handle)
            return name.lower(), buf.value, pid.value
        if sys.platform == "darwin":
            out = subprocess.run(
                ["osascript", "-e",
                 'tell application "System Events" to get name of first application process '
                 'whose frontmost is true'],
                capture_output=True, text=True, timeout=1)
            return out.stdout.strip().lower(), "", -1
    except Exception:
        pass
    return "", "", 0


def normalize_action(a):
    """JSON action -> {"keys": [...], "label": str, "repeat": float}, or None (= switched off)."""
    if a is None:
        return None
    if isinstance(a, str):
        a = {"keys": a}
    if not isinstance(a, dict):
        return None
    keys = a.get("keys", [])
    if isinstance(keys, str):
        keys = [k.strip().lower() for k in keys.split("+") if k.strip()]
    else:
        keys = [str(k).strip().lower() for k in keys]
    if not keys:
        return None
    try:
        repeat = max(0.05, float(a.get("repeat", 0.25)))
    except (TypeError, ValueError):
        repeat = 0.25
    return {"keys": keys, "label": str(a.get("label") or "+".join(keys)), "repeat": repeat,
            "ramp": bool(a.get("ramp", False))}


# Built-in media gestures (system-wide media keys). Profiles can override or switch them off.
MEDIA_DEFAULTS = {
    "thumb_up": {"keys": ["volumeup"], "label": "Volume up", "repeat": 0.12, "ramp": True},
    "thumb_down": {"keys": ["volumedown"], "label": "Volume down", "repeat": 0.12, "ramp": True},
    "palm_hold": {"keys": ["playpause"], "label": "Play / pause", "repeat": 0.25, "ramp": False},
    "fist_swipe_right": {"keys": ["nexttrack"], "label": "Next track", "repeat": 0.25, "ramp": False},
    "fist_swipe_left": {"keys": ["prevtrack"], "label": "Previous track", "repeat": 0.25, "ramp": False},
}


def default_action(gesture, settings):
    """What a gesture does when the current app's profile does not mention it."""
    if gesture in MEDIA_DEFAULTS:
        return dict(MEDIA_DEFAULTS[gesture]) if settings.enable_media else None
    if gesture not in ("swipe_left", "swipe_right"):
        return None
    table = {
        "tabs": (["ctrl", "shift", "tab"], "Previous tab", ["ctrl", "tab"], "Next tab"),
        "slides": (["left"], "Previous slide", ["right"], "Next slide"),
        "history": (["alt", "left"], "Back", ["alt", "right"], "Forward"),
    }
    prev_keys, prev_label, next_keys, next_label = table.get(settings.swipe_action, table["tabs"])
    if gesture == "swipe_left":
        return {"keys": prev_keys, "label": prev_label, "repeat": 0.25}
    return {"keys": next_keys, "label": next_label, "repeat": 0.25}


class ProfileManager:
    """Loads gesture_profiles.json, hot-reloads it when you save changes, picks the profile
    for the window in front."""

    def __init__(self, path=None, autowrite=True):
        self.path = path or PROFILES_PATH
        self.profiles = []
        self.mtime = None
        self.messages = []
        if autowrite and not os.path.exists(self.path):
            self._write(DEFAULT_PROFILES)
        self.reload()

    def _write(self, data):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)

    def take_messages(self):
        msgs, self.messages = self.messages, []
        return msgs

    def reload(self):
        try:
            mtime = os.path.getmtime(self.path)
        except OSError:
            self.profiles, self.mtime = [], None
            return
        self.mtime = mtime
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            parsed = []
            for prof in data.get("profiles", []):
                actions = {}
                for gesture, raw in (prof.get("actions") or {}).items():
                    if gesture in GESTURES:
                        actions[gesture] = normalize_action(raw)
                    else:
                        self.messages.append(f"Profile '{prof.get('name', '?')}': unknown gesture '{gesture}'")
                parsed.append({"name": str(prof.get("name", "unnamed")),
                               "match": prof.get("match") or {}, "actions": actions})
            self.profiles = parsed
        except Exception as e:
            self.messages.append(f"gesture_profiles.json has a problem ({e}). Keeping the previous profiles.")

    def maybe_reload(self):
        try:
            mtime = os.path.getmtime(self.path)
        except OSError:
            return
        if mtime != self.mtime:
            self.reload()

    def match(self, process, title):
        p, t = (process or "").lower(), (title or "").lower()
        for prof in self.profiles:
            m = prof["match"]
            procs = [str(x).lower() for x in m.get("process", [])]
            words = [str(x).lower() for x in m.get("title_contains", [])]
            if not procs and not words:
                continue
            if procs and p not in procs:
                continue
            if words and not any(w in t for w in words):
                continue
            return prof
        return None

    def add_profile(self, process):
        """Append a starter profile for a program (used by the Settings window)."""
        process = process.lower()
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            data = {"profiles": []}
        for prof in data.get("profiles", []):
            if process in [str(x).lower() for x in (prof.get("match") or {}).get("process", [])]:
                return f"'{process}' already has a profile ('{prof.get('name', '?')}')."
        data.setdefault("profiles", []).append({
            "name": process,
            "match": {"process": [process]},
            "actions": {
                "swipe_left": {"keys": ["ctrl", "shift", "tab"], "label": "Previous tab"},
                "swipe_right": {"keys": ["ctrl", "tab"], "label": "Next tab"},
                "palm_hold": {"keys": ["space"], "label": "Play / pause"}}})
        self._write(data)
        self.reload()
        return f"Added a starter profile for '{process}'. Edit the file to change its actions."


def open_folder(path):
    try:
        os.makedirs(path, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(path)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
    except Exception as e:
        print(f"Could not open the folder: {e}")


def open_in_editor(path):
    try:
        if sys.platform == "win32":
            subprocess.Popen(["notepad.exe", path])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-t", path])
        else:
            subprocess.Popen(["xdg-open", path])
    except Exception as e:
        print(f"Could not open the editor: {e}")


# ============================ Tracker ============================
class Tracker(threading.Thread):
    def __init__(self, settings, state, profiles=None):
        super().__init__(daemon=True)
        self.s = settings
        self.state = state
        self.profiles = profiles if profiles is not None else ProfileManager()
        self.app_name = ""
        self.app_title = ""
        self.last_poll = 0.0
        self.hand_since = None
        self.hold_fired = False
        self.still_since = 0.0
        self.sw, self.sh = pyautogui.size()

        self.left_down = False
        self.right_active = False
        self.last_right_click = 0.0
        self.last_middle = -100.0
        self.middle_cooldown = MIDDLE_COOLDOWN
        self.template = load_template()      # your own middle-finger shape, if you taught it
        self.teach = None
        self.mid_hist = deque()              # (time, middle-finger-seen) of recent frames
        self.mid_score = None
        self.exts = [0.0, 0.0, 0.0, 0.0]
        self.debug = False
        self.fist_since = None       # when the current fist started (for fist sweeps)
        self.last_fist = -10.0
        self.last_thumb_tick = 0.0
        self.frame_hist = deque()    # (time, both hands are making a frame)
        self.frame_corners = None
        self.frame_until = 0.0
        self.last_shot = -100.0
        self.last_seen = 0.0
        self.hand_labels = []
        self.events = deque(maxlen=50)   # (kind, payload, time) for the on-screen feedback
        self.last_status = ""
        self.last_scrolling = False
        self.hold_progress = 0.0         # how far along the current hold gesture is (0..1)
        self.frame_progress = 0.0
        self.pointer_until = 0.0         # the pointer was active until this time
        self.volume_time = -10.0
        self.volume_delta = 0
        self.primary_pos = None
        self.primary_time = 0.0
        self.suspend_until = 0.0     # gestures paused while the video is playing
        self.video_proc = None       # the browser process playing it (to notice when you close it)
        self.video_started = 0.0
        self.fstate = [False, False, False, False]   # index, middle, ring, pinky up?
        self.votes = deque(maxlen=VOTE_FRAMES)
        self.last_tick = 0.0
        self.last_swipe = -10.0
        self.hold_start = None
        self.hold_dir = 0
        self.cx = None
        self.cy = None
        self.hist = deque()           # recent palm-centre positions (t, x, y)
        self.open_until = 0.0         # hand counts as "open" until this time
        self.last_swipe_name = ""
        self.last_pose = None
        self.pose_since = 0.0
        self.swipe_progress = 0.0
        self.notice = ("", 0.0)
        self.pose = "-"

    # ---- state helpers ----
    def release_buttons(self):
        if self.left_down:
            try:
                pyautogui.mouseUp()
            except Exception:
                pass
            self.left_down = False
        self.right_active = False

    def on_hand_lost(self):
        self.release_buttons()
        self.cx = self.cy = None
        self.hold_start = None
        self.hist.clear()
        self.open_until = 0.0
        self.last_pose = None
        self.pose = "-"
        self.fstate = [False, False, False, False]
        self.votes.clear()
        self.hand_since = None
        self.hold_fired = False
        self.still_since = 0.0
        self.mid_hist.clear()
        self.fist_since = None
        self.hold_progress = 0.0
        self.swipe_progress = 0.0
        self.pointer_until = 0.0

    def emit(self, kind, payload=None):
        """Tell the on-screen feedback that something happened."""
        self.events.append((kind, payload, time.time()))

    def flash(self, text, now, secs=1.0):
        self.notice = (text, now + secs)

    # ---- actions ----
    def move_cursor(self, lm):
        s = self.s
        pt = lm[s.pointer_landmark]
        mg = s.pointer_margin
        span = max(0.1, 1 - 2 * mg)
        nx = min(1.0, max(0.0, (pt.x - mg) / span))
        ny = min(1.0, max(0.0, (pt.y - mg) / span))
        tx, ty = nx * (self.sw - 1), ny * (self.sh - 1)
        if self.cx is None:
            self.cx, self.cy = tx, ty
        else:
            d = math.hypot(tx - self.cx, ty - self.cy)
            # slow movements are smoothed more (steady aim), fast ones follow closely
            alpha = (1 - s.pointer_smoothing) * min(1.0, 0.25 + d / 250)
            alpha = min(1.0, max(0.05, alpha))
            self.cx += alpha * (tx - self.cx)
            self.cy += alpha * (ty - self.cy)
        pyautogui.moveTo(int(self.cx), int(self.cy))

    def do_scroll(self, direction, amount):
        sign = direction * (-1 if self.s.invert_scroll else 1)
        pyautogui.scroll(sign * amount)

    # ---- the fullscreen video ----
    def stop_video(self, now):
        """Make sure the video window is really gone (so its audio can never answer a later
        play/pause key press) and start paying attention to the hand again."""
        proc = self.video_proc
        if proc is not None:
            try:
                if proc.poll() is None:
                    kill_process_tree(proc)
            except Exception:
                pass
        self.video_proc = None
        self.suspend_until = 0.0
        self.last_middle = now
        self.middle_cooldown = 3.0
        self.on_hand_lost()
        if proc is not None:
            sweep_video_players_async()      # make sure no leftover browser process survives

    def video_watch(self, now):
        """Runs a few times a second, with or without a hand in view."""
        proc = self.video_proc
        if proc is None:
            return
        ended = "video_ended" in (self.app_title or "").lower()   # the page sets this title at the end
        closed = now - self.video_started > VIDEO_HANDOFF_GRACE and proc.poll() is not None
        if ended or closed or now >= self.suspend_until:
            self.stop_video(now)

    # ---- profiles & actions ----
    def current_profile(self):
        if not self.s.use_profiles:
            return None
        return self.profiles.match(self.app_name, self.app_title)

    def lookup(self, gesture):
        """The current app's action for a gesture: a dict, None (switched off in this app),
        or MISSING (the profile does not mention it)."""
        prof = self.current_profile()
        if prof is not None and gesture in prof["actions"]:
            return prof["actions"][gesture]
        return MISSING

    def action_for(self, gesture):
        found = self.lookup(gesture)
        return default_action(gesture, self.s) if found is MISSING else found

    def send_keys(self, keys):
        try:
            if len(keys) == 1:
                pyautogui.press(keys[0])
            else:
                pyautogui.hotkey(*keys)
        except Exception as e:
            print(f"Could not press {'+'.join(keys)}: {e}")

    def run_action(self, gesture, now):
        act = self.action_for(gesture)
        if act is None:
            return False
        self.send_keys(act["keys"])
        self.flash(act["label"], now)
        return True

    def poll_app(self, now):
        """Every APP_POLL seconds: reload edited profiles and see which app is in front."""
        if now - self.last_poll < APP_POLL:
            return
        self.last_poll = now
        self.profiles.maybe_reload()
        for msg in self.profiles.take_messages():
            print(msg)
            self.state.error = msg
        name, title, pid = get_active_window()
        self.app_name, self.app_title = name, title
        self.state.app_name, self.state.app_title = name, title
        self.video_watch(now)
        if name and title and pid != os.getpid():          # remember apps for the Settings list
            others = [r for r in self.state.recent_apps if r[0] != name]
            self.state.recent_apps = [(name, title)] + others[:7]

    # ---- per-frame logic ----
    def update_fingers(self, lm, w, h):
        """Finger up/down with hysteresis so a borderline finger does not flicker."""
        exts = [finger_ext(lm, mcp, tip, w, h) for mcp, tip in FINGER_IDS]
        for k, e in enumerate(exts):
            if self.fstate[k]:
                if e < FINGER_DOWN:
                    self.fstate[k] = False
            elif e > FINGER_UP:
                self.fstate[k] = True
        return exts

    def thumb_direction(self, lm, w, h, hs):
        """'thumb_up' / 'thumb_down' if the thumb sticks out straight up or down, else None."""
        mcp, tip, idx = lm[2], lm[4], lm[5]
        vx, vy = (tip.x - mcp.x) * w, (tip.y - mcp.y) * h
        length = math.hypot(vx, vy)
        if length < THUMB_MIN_LEN * hs or abs(vy) < THUMB_VERTICAL * length:
            return None
        if dist(tip, idx, w, h) < 0.6 * hs:                  # tucked against the fist
            return None
        return "thumb_up" if vy < 0 else "thumb_down"

    def middle_match(self, lm, w, h, exts):
        """Is this frame a middle finger? Either it looks like the shape you taught, or the middle
        finger is clearly straighter than the other three (works from the front or the back)."""
        e_i, e_m, e_r, e_p = exts
        by_shape = False
        self.mid_score = None
        if self.template is not None:
            sig = hand_signature(lm, w, h)
            self.mid_score = min(signature_distance(sig, self.template["signature"]),
                                 signature_distance(mirror_signature(sig), self.template["signature"]))
            by_shape = self.mid_score < self.template["threshold"] and e_m >= 1.3
        by_rule = e_m >= 1.5 and e_m - max(e_i, e_r, e_p) >= 0.4
        return by_shape or by_rule

    def start_teach(self, now):
        self.teach = {"start": now, "samples": []}
        print("Teaching: show your middle finger the way you normally do (and move your hand around a little).")

    def teach_step(self, now, lm, w, h):
        """Runs every frame. Returns a message while teaching, None otherwise."""
        t = self.teach
        if t is None:
            return None
        el = now - t["start"]
        if el < TEACH_COUNTDOWN:
            return f"Get ready... {int(TEACH_COUNTDOWN - el) + 1}  (middle finger up)"
        if el < TEACH_COUNTDOWN + TEACH_SECONDS:
            if lm is not None:
                t["samples"].append(hand_signature(lm, w, h))
            return f"Recording ({len(t['samples'])})... hold it, move your hand a little"
        self.teach = None
        if len(t["samples"]) < TEACH_MIN_FRAMES:
            self.flash("Not enough hand frames - try again (press t)", now, 4.0)
            print("Teaching failed: the hand was not visible long enough.")
        else:
            self.template = build_template(t["samples"])
            save_template(self.template)
            self.flash(f"Learned! ({self.template['samples']} frames)", now, 3.0)
            print(f"Learned your middle finger from {self.template['samples']} frames.")
        return None

    def check_swipe(self, now, fist=False):
        """Look at the last ~0.6 s of palm movement. Returns progress 0..1 and runs the
        swipe action of the current app when a fast, straight sweep is complete."""
        pts = list(self.hist)
        if fist:                       # only the movement made while the hand was a fist
            pts = [q for q in pts if self.fist_since is not None and q[0] >= self.fist_since]
        if len(pts) < 3 or now - self.last_swipe < SWIPE_COOLDOWN:
            return 0.0
        last = pts[-1]
        vertical_ok = self.hand_since is not None and now - self.hand_since > VERTICAL_WARMUP
        progress, cand = 0.0, None
        for q in pts[:-1]:
            dx, dy, dt = last[1] - q[1], last[2] - q[2], last[0] - q[0]
            if abs(dy) <= 0.6 * abs(dx):                      # mostly sideways
                prefix = "fist_swipe_" if fist else "swipe_"
                mag, name = abs(dx), prefix + ("right" if dx > 0 else "left")
            elif abs(dx) <= 0.6 * abs(dy) and vertical_ok and not fist:   # up/down (y grows downwards)
                mag, name = abs(dy), ("swipe_down" if dy > 0 else "swipe_up")
            else:
                continue
            if mag / max(dt, 0.05) < SWIPE_MIN_SPEED:         # must be a quick sweep
                continue
            frac = mag / self.s.swipe_reach
            if frac > progress:
                progress, cand = frac, name
        if cand is None or self.action_for(cand) is None:     # nothing mapped for it here
            return 0.0
        if OPPOSITE[cand] == self.last_swipe_name and now - self.last_swipe < SWIPE_OPPOSITE_LOCK:
            return 0.0                                        # that was just the hand returning
        if progress >= 1.0:
            self.run_action(cand, now)
            self.last_swipe, self.last_swipe_name = now, cand
            self.hist.clear()
            return 1.0
        return progress

    # ---- which hand, two hands, screenshot ----
    @staticmethod
    def palm_center(lm):
        return (sum(lm[k].x for k in (0, 5, 9, 13, 17)) / 5, sum(lm[k].y for k in (0, 5, 9, 13, 17)) / 5)

    def pick_primary(self, result, now):
        """Which of the visible hands controls things? Returns (index or None, labels)."""
        hands = list(result.hand_landmarks or [])
        labels = []
        for k in range(len(hands)):
            label = "?"
            try:
                label = result.handedness[k][0].category_name
            except Exception:
                pass
            if self.s.swap_hand_labels and label in ("Left", "Right"):
                label = "Left" if label == "Right" else "Right"
            labels.append(label)
        if not hands:
            return None, labels
        want = (self.s.main_hand or "auto").lower()
        if want in ("left", "right"):
            for k, label in enumerate(labels):
                if label.lower() == want:
                    self.primary_pos, self.primary_time = self.palm_center(hands[k]), now
                    return k, labels
            return None, labels                       # the chosen hand is not in view
        centers = [self.palm_center(lm) for lm in hands]
        idx = min(range(len(hands)), key=lambda k: centers[k][1])           # the hand held highest
        if self.primary_pos is not None and now - self.primary_time < 0.6:   # keep following the same hand
            near = min(range(len(hands)), key=lambda k: math.hypot(
                centers[k][0] - self.primary_pos[0], centers[k][1] - self.primary_pos[1]))
            if math.hypot(centers[near][0] - self.primary_pos[0], centers[near][1] - self.primary_pos[1]) < 0.25:
                idx = near
        self.primary_pos, self.primary_time = centers[idx], now
        return idx, labels

    def check_frame(self, hands, w, h, now):
        """Both hands making a frame -> screenshot. Returns a status text while framing, else None."""
        raw, corners = False, None
        if self.s.enable_screenshot and len(hands) >= 2:
            corners = frame_corners(hands[0], hands[1], w, h)
            raw = corners is not None
        self.frame_hist.append((now, raw))
        while self.frame_hist and now - self.frame_hist[0][0] > FRAME_WINDOW:
            self.frame_hist.popleft()
        if raw:
            self.frame_corners = corners
            self.frame_until = now + 0.3
        n = len(self.frame_hist)
        frac = sum(1 for _, r in self.frame_hist if r) / n
        ready = (n >= 5 and self.frame_hist[-1][0] - self.frame_hist[0][0] >= FRAME_SPAN
                 and frac >= FRAME_FRAC)
        self.frame_progress = (min(1.0, (self.frame_hist[-1][0] - self.frame_hist[0][0]) / FRAME_SPAN)
                               if frac >= 0.5 and now < self.frame_until else 0.0)
        if ready and now - self.last_shot > SCREENSHOT_COOLDOWN and self.frame_corners is not None:
            self.last_shot = now
            self.frame_hist.clear()
            self.take_screenshot(now, self.frame_corners, w, h)
        if now < self.frame_until:                    # hands are busy framing: no pointer / clicks
            return "Frame - hold still..." if now - self.last_shot > SCREENSHOT_COOLDOWN else "Screenshot taken"
        return None

    def screen_region(self, corners, w, h):
        """The part of the screen your framed hands cover (same mapping as the air mouse)."""
        mg = self.s.pointer_margin
        span = max(0.1, 1 - 2 * mg)

        def to_screen(px, py):
            nx = min(1.0, max(0.0, (px / w - mg) / span))
            ny = min(1.0, max(0.0, (py / h - mg) / span))
            return nx * (self.sw - 1), ny * (self.sh - 1)

        (ax, ay), (bx, by) = corners
        x0, y0 = to_screen(min(ax, bx), min(ay, by))
        x1, y1 = to_screen(max(ax, bx), max(ay, by))
        width, height = int(x1 - x0), int(y1 - y0)
        if width < 80 or height < 80:
            return None
        return (int(x0), int(y0), width, height)

    def take_screenshot(self, now, corners, w, h):
        s = self.s
        try:
            folder = screenshots_folder(s)
            os.makedirs(folder, exist_ok=True)
            path = os.path.join(folder, time.strftime("screenshot_%Y%m%d_%H%M%S.png"))
            region = self.screen_region(corners, w, h) if s.screenshot_mode == "frame" else None
            img = pyautogui.screenshot(region=region) if region else pyautogui.screenshot()
            img.save(path)
            self.emit("shot", region)
            threading.Thread(target=post_screenshot, args=(path, s.screenshot_clipboard), daemon=True).start()
            self.flash("Screenshot saved", now, 2.0)
            print(f"Screenshot saved: {path}")
        except Exception as e:
            print(f"Could not take the screenshot: {e}")
            self.flash("Screenshot failed (see terminal)", now, 3.0)

    def process(self, result, w, h, now):
        """One camera frame of hand results -> (status text, is_scrolling, [(landmarks, is_main_hand)])."""
        if self.state.forget_template:
            self.state.forget_template = False
            self.template = None
            try:
                os.remove(TEMPLATE_PATH)
            except OSError:
                pass
            self.flash("Forgot the taught gesture", now, 2.0)
        if self.state.teach_request:
            self.state.teach_request = False
            self.s.show_preview = True               # you need to see the countdown
            self.start_teach(now)
        hands = list(result.hand_landmarks or [])
        idx, self.hand_labels = self.pick_primary(result, now)
        primary = hands[idx] if idx is not None else None
        teach_msg = self.teach_step(now, primary, w, h)
        frame_msg = None
        if not self.state.paused and not self.state.locked and teach_msg is None:
            frame_msg = self.check_frame(hands, w, h, now)
        else:
            self.frame_hist.clear()
        draw = [(lm, k == idx) for k, lm in enumerate(hands)]

        status, scrolling = "No hand detected", False
        if primary is not None:
            self.last_seen = now
            if self.state.paused:
                status = "PAUSED (press p)"
                self.on_hand_lost()
            elif teach_msg is not None:
                status = teach_msg
                self.release_buttons()
            elif frame_msg is not None:
                status = frame_msg
                self.release_buttons()
            else:
                status, scrolling = self.handle_hand(primary, w, h, now)
        else:
            if self.state.paused:
                status = "PAUSED (press p)"
            elif teach_msg is not None:
                status = teach_msg
            elif hands and (self.s.main_hand or "auto").lower() in ("left", "right"):
                status = f"Show your {self.s.main_hand} hand (Main hand setting)"
            if now - self.last_seen > LOST_GRACE:
                self.on_hand_lost()
        self.last_status, self.last_scrolling = status, scrolling
        return status, scrolling, draw

    def handle_hand(self, lm, w, h, now):
        """Returns (status text, is_scrolling)."""
        s = self.s
        if now < self.suspend_until:                      # a video is playing - ignore the hand...
            proc = self.video_proc
            closed = (proc is not None and now - self.video_started > VIDEO_HANDOFF_GRACE
                      and proc.poll() is not None)
            if not closed:
                self.release_buttons()
                return "Playing video...", False
            # ...unless its window was closed (Alt+F4, or it ended): carry on straight away
            self.stop_video(now)
        if self.hand_since is None:
            self.hand_since = now
        exts = self.update_fingers(lm, w, h)
        i, m, r, p = self.fstate
        if i and m and not r and not p:                  # which one did you really mean?
            if exts[1] - exts[0] > FINGER_DOMINANCE:
                i = False                                # middle clearly higher
            elif exts[0] - exts[1] > FINGER_DOMINANCE:
                m = False                                # index clearly higher
        up = [i, m, r, p]
        self.exts = exts
        mid_raw = self.middle_match(lm, w, h, exts)
        hs = max(dist(lm[0], lm[9], w, h), 1e-6)         # palm length in pixels
        thumb_pose = self.thumb_direction(lm, w, h, hs)
        thumb_out = dist(lm[4], lm[5], w, h) > 0.8 * hs      # thumb sticking out to the side
        d_ii = dist(lm[4], lm[8], w, h) / hs             # thumb-index tip gap
        d_im = dist(lm[4], lm[12], w, h) / hs            # thumb-middle tip gap
        reach_i = dist(lm[8], lm[0], w, h) / hs
        reach_m = dist(lm[12], lm[0], w, h) / hs
        thr = s.pinch_threshold
        folded = (not r) and (not p)

        left_pinch = (
            folded and reach_i > PINCH_MIN_REACH
            and d_ii < (thr * 1.5 if self.left_down else thr)
        )
        right_pinch = (
            folded and not left_pinch and reach_m > PINCH_MIN_REACH
            and d_im < (thr * 1.5 if self.right_active else thr)
        )

        if mid_raw:
            pose = "middle"
        elif folded and (left_pinch or right_pinch or (i and not m)):
            pose = "pointer"
        elif i and m and not r and not p:
            pose = "two"
        elif i and m and r and not p:
            pose = "three"
        elif i and m and r and p:
            pose = "palm"
        elif m and not i and not r and not p:
            pose = "middle"
        elif not (i or m or r or p):
            pose = thumb_pose or "fist"
        elif p and not (i or m or r) and thumb_out:
            pose = "shaka"                                   # thumb + pinky: lock / unlock
        else:
            pose = "other"
        # use the majority pose of the last few frames, so one bad frame changes nothing
        self.votes.append(pose)
        if len(self.votes) >= 3:
            top, n = Counter(self.votes).most_common(1)[0]
            pose = top if n >= 3 else (self.pose if self.pose != "-" else pose)
        # middle finger: judged over the last few tenths of a second, so a flickering frame
        # neither delays it nor turns it into a pointer
        self.mid_hist.append((now, mid_raw))
        while self.mid_hist and now - self.mid_hist[0][0] > MIDDLE_WINDOW:
            self.mid_hist.popleft()
        mid_n = len(self.mid_hist)
        mid_frac = sum(1 for _, seen in self.mid_hist if seen) / mid_n
        mid_ready = (mid_n >= 5 and self.mid_hist[-1][0] - self.mid_hist[0][0] >= MIDDLE_SPAN
                     and mid_frac >= MIDDLE_FRAC)
        if s.enable_middle and mid_n >= 3 and mid_frac >= 0.5:
            pose = "middle"
        self.pose = pose
        if pose != self.last_pose:
            self.last_pose, self.pose_since = pose, now
            self.hold_fired = False

        # ---- progress of "hold" gestures, shown on the on-screen badge ----
        prog = 0.0
        if not self.hold_fired:
            if pose == "palm" and self.action_for("palm_hold") is not None:
                prog = (now - max(self.pose_since, self.still_since)) / PALM_HOLD
            elif pose == "fist" and self.action_for("fist_hold") is not None:
                prog = (now - self.pose_since) / FIST_HOLD
            elif pose == "shaka" and s.enable_lock:
                prog = (now - self.pose_since) / LOCK_HOLD
        self.hold_progress = max(0.0, min(1.0, prog))

        # ---- lock / unlock: thumb + pinky held for a second (the only gesture that works while locked) ----
        if s.enable_lock and pose == "shaka" and not self.hold_fired and now - self.pose_since >= LOCK_HOLD:
            self.hold_fired = True                           # no toggling back while you keep holding it
            self.state.locked = not self.state.locked
            self.release_buttons()
            self.hist.clear()
            self.hold_start = None
            self.flash("Gestures LOCKED" if self.state.locked else "Gestures UNLOCKED", now, 2.0)
        if self.state.locked:
            self.release_buttons()
            return ("LOCKED - hold thumb + pinky to unlock" if s.enable_lock
                    else "LOCKED - unlock from the tray menu or press l"), False

        # ---- palm movement history (used for swipes) ----
        px = sum(lm[k].x for k in (0, 5, 9, 13, 17)) / 5
        py = sum(lm[k].y for k in (0, 5, 9, 13, 17)) / 5
        self.hist.append((now, px, py))
        while self.hist and now - self.hist[0][0] > SWIPE_WINDOW:
            self.hist.popleft()
        if not (i or m or r or p):            # all four fingers folded: a fist (thumb free)
            self.open_until = 0.0
            if self.fist_since is None or now - self.last_fist > 0.2:
                self.fist_since = now
            self.last_fist = now
        elif sum(up) >= 3:                    # open hand; a flickering finger is tolerated
            self.open_until = now + SWIPE_OPEN_GRACE
        recent = [q for q in self.hist if now - q[0] <= 0.25]
        hspeed = mspeed = 0.0
        if len(recent) >= 2:
            dt_r = max(recent[-1][0] - recent[0][0], 1e-3)
            hspeed = abs(recent[-1][1] - recent[0][1]) / dt_r
            mspeed = math.hypot(recent[-1][1] - recent[0][1], recent[-1][2] - recent[0][2]) / dt_r
        if mspeed > STILL_SPEED:
            self.still_since = now

        self.swipe_progress = 0.0
        if s.enable_swipe and now <= self.open_until:
            self.swipe_progress = self.check_swipe(now)
        elif s.enable_swipe and now - self.last_fist <= SWIPE_OPEN_GRACE:
            self.swipe_progress = self.check_swipe(now, fist=True)
        just_swiped = now - self.last_swipe < SWIPE_QUIET

        # ---- hold gestures: they do something only if this app's profile maps them ----
        if not self.hold_fired:
            if pose == "palm" and now - max(self.pose_since, self.still_since) >= PALM_HOLD:
                self.hold_fired = True
                self.run_action("palm_hold", now)
            elif pose == "fist" and now - self.pose_since >= FIST_HOLD:
                self.hold_fired = True
                self.run_action("fist_hold", now)

        # ---- reset things that only make sense inside their own pose ----
        if not (pose == "pointer" and s.enable_pointer):
            self.release_buttons()
            if pose != "pointer":
                self.cx = self.cy = None
        if pose not in ("two", "three") or not s.enable_scroll:
            self.hold_start = None

        status, scrolling = "Waiting for a gesture", False

        if pose == "pointer":
            if not s.enable_pointer:
                return "Pointer disabled (press 2)", False
            if not right_pinch:
                self.move_cursor(lm)
            self.pointer_until = now + 0.3
            # left button: press on pinch, release when the pinch opens (drag supported)
            if left_pinch and not self.left_down:
                pyautogui.mouseDown()
                self.left_down = True
                self.emit("click")
            elif not left_pinch and self.left_down:
                pyautogui.mouseUp()
                self.left_down = False
            # right click: once per pinch
            if right_pinch and not self.right_active:
                self.right_active = True
                if now - self.last_right_click > RIGHT_CLICK_COOLDOWN:
                    pyautogui.click(button="right")
                    self.last_right_click = now
                    self.emit("rclick")
                    self.flash("Right click", now)
            elif not right_pinch:
                self.right_active = False
            if self.left_down:
                status = "Left button DOWN (drag)"
            elif right_pinch:
                status = "Right click"
            else:
                status = "Pointer"

        elif pose in ("two", "three"):
            if not s.enable_scroll:
                return "Scroll disabled (press 1)", False
            # an open hand swiping sideways can look like "three fingers" - don't scroll then
            if pose == "three" and s.enable_swipe and (
                just_swiped or now - self.pose_since < THREE_HOLD or hspeed > THREE_MAX_HSPEED
            ):
                self.hold_start = None
                return "Hold 3 fingers still to scroll down", False
            direction = 1 if pose == "two" else -1
            found = self.lookup("scroll_up" if direction > 0 else "scroll_down")
            if found is None:                       # switched off in this app
                self.hold_start = None
                return "Scroll gesture is off in this app", False
            if found is not MISSING:                # this app wants key presses instead of the wheel
                if now - self.last_tick >= found["repeat"]:
                    self.send_keys(found["keys"])
                    self.last_tick = now
                    self.flash(found["label"], now, 0.5)
                return found["label"], True
            if self.hold_start is None or direction != self.hold_dir:
                self.hold_start, self.hold_dir = now, direction
            t = min(1.0, (now - self.hold_start) / max(0.1, s.ramp_time))
            speed = int(s.scroll_min_speed + (s.scroll_max_speed - s.scroll_min_speed) * t ** 1.5)
            speed = max(1, min(MAX_STEP, speed))
            status = f"Scrolling {'UP' if direction > 0 else 'DOWN'}  speed {speed}"
            scrolling = True
            if now - self.last_tick >= TICK:
                self.do_scroll(direction, speed)
                self.last_tick = now

        elif pose in ("thumb_up", "thumb_down"):
            found = self.lookup(pose)
            act = default_action(pose, s) if found is MISSING else found
            if act is None:
                status = "Thumb gesture is off here"
            else:
                held = now - self.pose_since
                status = act["label"]
                # the thumb must be up/down in THIS frame too, so the volume stops the moment you drop it
                still_thumb = thumb_pose == pose and not (i or m or r or p)
                if held >= THUMB_HOLD and still_thumb:
                    scrolling = True
                    if now - self.last_thumb_tick >= act["repeat"]:
                        n = 1
                        if act.get("ramp"):                 # hold longer -> faster
                            n += min(THUMB_MAX_RAMP, int((held - THUMB_HOLD) / 1.0))
                        for _ in range(n):
                            self.send_keys(act["keys"])
                        self.last_thumb_tick = now
                        if act["keys"][0] in ("volumeup", "volumedown"):     # for the volume display
                            if now - self.volume_time > 1.5:
                                self.volume_delta = 0
                            self.volume_delta += (2 if act["keys"][0] == "volumeup" else -2) * n
                            self.volume_time = now
                        self.flash(act["label"], now, 0.5)

        elif pose == "middle":
            if not s.enable_middle:
                return "Middle finger (fun feature off, press 4)", False
            status = "Middle finger detected..."
            if mid_ready and now - self.last_middle > self.middle_cooldown:
                secs, self.video_proc = run_middle_action(s)
                self.video_started = now
                self.last_middle = now
                self.middle_cooldown = max(MIDDLE_COOLDOWN, secs + 3.0)
                self.suspend_until = now + secs + 2.0
                self.flash("Playing video" if s.middle_action == "video" else "Showing message", now, 2.0)
                status = "Middle finger!"

        if not scrolling and pose not in ("pointer", "middle"):
            if not s.enable_swipe and pose == "palm":
                status = "Swipe disabled (press 3)"
            elif s.enable_swipe and just_swiped:
                status = "Swiped!"
            elif s.enable_swipe and now <= self.open_until:
                status = "Open hand - swipe left/right"

        return status, scrolling

    # ---- main loop ----
    def run(self):
        try:
            if os.path.isdir(os.path.join(tempfile.gettempdir(), VIDEO_PROFILE_NAME)):
                sweep_video_players_async()  # clear leftovers from an earlier run
            self._run()
        except Exception:
            traceback.print_exc()
            self.state.error = "Gesture Control crashed - see the terminal."
            self.state.quit = True
        finally:
            self.release_buttons()
            if self.video_proc is not None:
                self.stop_video(time.time())

    def _run(self):
        options = vision.HandLandmarkerOptions(
            base_options=mp_python.BaseOptions(model_asset_path=MODEL_PATH),
            running_mode=vision.RunningMode.VIDEO,
            num_hands=2,
            min_hand_detection_confidence=0.6,
            min_hand_presence_confidence=0.5,
            min_tracking_confidence=0.5,
        )
        landmarker = vision.HandLandmarker.create_from_options(options)
        cap = None
        window_open = False
        start = time.time()
        title = "Gesture Control  (q quit, p pause, l lock, 1-6 toggle, t teach, d debug)"

        try:
            while not self.state.quit:
                if not self.state.enabled:
                    if cap is not None:
                        cap.release()
                        cap = None
                    if window_open:
                        cv2.destroyAllWindows()
                        window_open = False
                    self.on_hand_lost()
                    time.sleep(0.1)
                    continue

                if cap is None:
                    cap = cv2.VideoCapture(self.s.camera_index)
                    if not cap.isOpened():
                        cap = None
                        self.state.error = "Could not open the camera. Try another camera_index."
                        print(self.state.error)
                        self.state.enabled = False
                        if not self.state.has_tray:
                            self.state.quit = True
                        continue

                ok, frame = cap.read()
                if not ok:
                    time.sleep(0.05)
                    continue
                frame = cv2.flip(frame, 1)  # mirror view
                h, w, _ = frame.shape

                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
                result = landmarker.detect_for_video(mp_image, int((time.time() - start) * 1000))
                now = time.time()
                self.poll_app(now)

                status, scrolling, draw = self.process(result, w, h, now)
                for k, (hand_lm, is_primary) in enumerate(draw):
                    draw_hand(frame, hand_lm, is_primary)
                    if self.debug and k < len(self.hand_labels):
                        wr = hand_lm[0]
                        cv2.putText(frame, self.hand_labels[k], (int(wr.x * w), int(wr.y * h) + 22),
                                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 1)
                if now < self.frame_until and self.frame_corners is not None:
                    (ax, ay), (bx, by) = self.frame_corners
                    cv2.rectangle(frame, (int(ax), int(ay)), (int(bx), int(by)), (255, 255, 0), 2)

                if self.s.show_preview:
                    s = self.s
                    if s.enable_pointer:
                        mg = s.pointer_margin
                        cv2.rectangle(frame, (int(mg * w), int(mg * h)),
                                      (int((1 - mg) * w), int((1 - mg) * h)), (255, 200, 0), 1)
                    color = (0, 255, 0) if scrolling or self.left_down else (0, 200, 255)
                    cv2.putText(frame, status, (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.65, color, 2)
                    flags = (f"pose={self.pose}  [1]scroll {'ON' if s.enable_scroll else 'off'}  "
                             f"[2]pointer {'ON' if s.enable_pointer else 'off'}  "
                             f"[3]swipe {'ON' if s.enable_swipe else 'off'}  "
                             f"[4]fun {'ON' if s.enable_middle else 'off'}  "
                             f"[5]media {'ON' if s.enable_media else 'off'}  "
                             f"[6]shot {'ON' if s.enable_screenshot else 'off'}")
                    cv2.putText(frame, flags, (10, 58), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (255, 255, 255), 1)
                    prof = self.current_profile()
                    cv2.putText(frame, f"app: {self.app_name or '?'}   profile: {prof['name'] if prof else 'default'}",
                                (10, 82), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (200, 255, 200), 1)
                    if self.debug:
                        e = self.exts
                        sc = "-" if self.mid_score is None else f"{self.mid_score:.2f}/{self.template['threshold']:.2f}"
                        cv2.putText(frame, f"ext idx/mid/ring/pinky = {e[0]:.2f} {e[1]:.2f} {e[2]:.2f} {e[3]:.2f}   "
                                           f"shape match = {sc}", (10, 106), cv2.FONT_HERSHEY_SIMPLEX, 0.5,
                                    (255, 200, 200), 1)
                    if self.teach is not None:
                        cv2.putText(frame, status, (10, h // 2), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 255, 255), 2)
                    if s.enable_swipe and self.swipe_progress > 0.05:
                        cv2.rectangle(frame, (10, h - 58), (10 + int(200 * self.swipe_progress), h - 48),
                                      (0, 255, 255), -1)
                        cv2.rectangle(frame, (10, h - 58), (210, h - 48), (255, 255, 255), 1)
                    if now < self.notice[1]:
                        cv2.putText(frame, self.notice[0], (10, h - 20),
                                    cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 255, 255), 2)
                    if self.state.locked:
                        cv2.putText(frame, "LOCKED", (w - 190, 42), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 0, 255), 3)
                    cv2.imshow(title, frame)
                    window_open = True
                    key = cv2.waitKey(1) & 0xFF
                    if key == ord("q"):
                        self.state.quit = True
                    elif key == ord("p"):
                        self.state.paused = not self.state.paused
                        self.on_hand_lost()
                    elif key == ord("1"):
                        s.enable_scroll = not s.enable_scroll
                    elif key == ord("2"):
                        s.enable_pointer = not s.enable_pointer
                    elif key == ord("3"):
                        s.enable_swipe = not s.enable_swipe
                    elif key == ord("4"):
                        s.enable_middle = not s.enable_middle
                    elif key == ord("5"):
                        s.enable_media = not s.enable_media
                    elif key == ord("6"):
                        s.enable_screenshot = not s.enable_screenshot
                    elif key == ord("o"):
                        s.overlay_enabled = not s.overlay_enabled
                    elif key == ord("l"):
                        self.state.locked = not self.state.locked
                        self.release_buttons()
                    elif key == ord("t"):
                        self.state.teach_request = True
                    elif key == ord("d"):
                        self.debug = not self.debug
                elif window_open:
                    cv2.destroyAllWindows()
                    window_open = False
        finally:
            if cap is not None:
                cap.release()
            cv2.destroyAllWindows()
            landmarker.close()


# ============================ Tray + settings UI ============================
def make_tray_icon(Image, ImageDraw):
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((4, 4, 60, 60), radius=14, fill=(40, 110, 220, 255))
    d.rounded_rectangle((20, 12, 28, 38), radius=4, fill=(255, 255, 255, 255))   # two fingers
    d.rounded_rectangle((34, 12, 42, 38), radius=4, fill=(255, 255, 255, 255))
    d.rounded_rectangle((16, 32, 46, 52), radius=8, fill=(255, 255, 255, 255))   # palm
    return img


def build_settings_window(root, settings, state, profiles):
    import tkinter as tk
    from tkinter import ttk

    win = tk.Toplevel(root)
    win.title("Gesture Control - Settings")
    win.resizable(False, False)
    frm = ttk.Frame(win, padding=14)
    frm.grid()
    row = [0]

    def header(text):
        ttk.Label(frm, text=text, font=("Segoe UI", 10, "bold")).grid(
            row=row[0], column=0, columnspan=3, sticky="w", pady=(10 if row[0] else 0, 2))
        row[0] += 1

    def check(label, attr):
        var = tk.BooleanVar(value=getattr(settings, attr))
        ttk.Checkbutton(frm, text=label, variable=var,
                        command=lambda: setattr(settings, attr, var.get())
                        ).grid(row=row[0], column=0, columnspan=3, sticky="w")
        row[0] += 1
        return var

    def slider(label, attr, lo, hi, is_int=False):
        ttk.Label(frm, text=label).grid(row=row[0], column=0, sticky="w", padx=(0, 10))
        val_lbl = ttk.Label(frm, width=6)

        def on_change(v):
            v = float(v)
            v = int(round(v)) if is_int else round(v, 2)
            setattr(settings, attr, v)
            val_lbl.config(text=str(v))

        sc = ttk.Scale(frm, from_=lo, to=hi, orient="horizontal", length=220, command=on_change)
        sc.set(getattr(settings, attr))
        sc.grid(row=row[0], column=1)
        val_lbl.grid(row=row[0], column=2, sticky="w", padx=(6, 0))
        val_lbl.config(text=str(getattr(settings, attr)))
        row[0] += 1

    def radio(label, attr, options, cast):
        ttk.Label(frm, text=label).grid(row=row[0], column=0, sticky="w", padx=(0, 10))
        var = tk.StringVar(value=str(getattr(settings, attr)))
        box = ttk.Frame(frm)
        box.grid(row=row[0], column=1, columnspan=2, sticky="w")
        for text, value in options:
            ttk.Radiobutton(box, text=text, value=str(value), variable=var,
                            command=lambda: setattr(settings, attr, cast(var.get()))
                            ).pack(side="left", padx=(0, 8))
        row[0] += 1

    header("Features")
    check("Scroll gestures (two / three fingers)", "enable_scroll")
    check("Air mouse + pinch clicks", "enable_pointer")
    check("Swipe gestures (open palm)", "enable_swipe")
    check("Media gestures (thumbs = volume, palm hold = play/pause, fist sweep = tracks)", "enable_media")
    check("Middle-finger easter egg", "enable_middle")
    check("Show camera preview window", "show_preview")
    check("Per-app profiles (different actions per app)", "use_profiles")

    radio("Middle finger shows", "middle_action",
          [("Fullscreen video", "video"), ("Message", "message")], str)

    ttk.Label(frm, text="Video file").grid(row=row[0], column=0, sticky="w", padx=(0, 10))
    vid_var = tk.StringVar(value=settings.middle_video)
    vid_var.trace_add("write", lambda *_: setattr(settings, "middle_video", vid_var.get()))
    ttk.Entry(frm, textvariable=vid_var, width=28).grid(row=row[0], column=1, sticky="w")

    def browse():
        from tkinter import filedialog
        f = filedialog.askopenfilename(
            title="Choose a video (mp4 / webm work best)",
            filetypes=[("Video", "*.mp4 *.webm *.mov *.m4v"), ("All files", "*.*")])
        if f:
            vid_var.set(f)

    ttk.Button(frm, text="Browse...", command=browse).grid(row=row[0], column=2, padx=(6, 0))
    row[0] += 1
    ttk.Label(frm, text="Default: middle_video.mp4 in the same folder as gesture_control.py",
              foreground="gray").grid(row=row[0], column=0, columnspan=3, sticky="w")
    row[0] += 1

    ttk.Label(frm, text="Message (fallback)").grid(row=row[0], column=0, sticky="w", padx=(0, 10))
    msg_var = tk.StringVar(value=settings.middle_message)
    msg_var.trace_add("write", lambda *_: setattr(settings, "middle_message", msg_var.get()))
    ttk.Entry(frm, textvariable=msg_var, width=28).grid(row=row[0], column=1, sticky="w")
    ttk.Button(frm, text="Test now", command=lambda: run_middle_action(settings)
               ).grid(row=row[0], column=2, padx=(6, 0))
    row[0] += 1

    def teach():
        state.teach_request = True
        teach_note.config(text="Look at the camera window: 3 s countdown, then show it.")

    def forget():
        state.forget_template = True
        teach_note.config(text="Forgot the taught gesture (using the built-in rule).")

    tbox = ttk.Frame(frm)
    tbox.grid(row=row[0], column=0, columnspan=3, sticky="w", pady=(4, 0))
    ttk.Button(tbox, text="Teach my middle finger", command=teach).pack(side="left")
    ttk.Button(tbox, text="Forget it", command=forget).pack(side="left", padx=6)
    row[0] += 1
    teach_note = ttk.Label(frm, text="Not recognised well? Teach it your way (works from the back of the hand too).",
                           foreground="gray")
    teach_note.grid(row=row[0], column=0, columnspan=3, sticky="w")
    row[0] += 1

    header("Scrolling")
    slider("Start speed", "scroll_min_speed", 1, 20, is_int=True)
    slider("Top speed", "scroll_max_speed", 5, 80, is_int=True)
    slider("Seconds to top speed", "ramp_time", 0.5, 6.0)
    check("Reverse scroll direction", "invert_scroll")

    header("Air mouse")
    slider("Smoothing", "pointer_smoothing", 0.0, 0.9)
    slider("Ignored frame edge", "pointer_margin", 0.05, 0.30)
    slider("Pinch distance", "pinch_threshold", 0.15, 0.45)
    radio("Cursor follows", "pointer_landmark", [("Knuckle", 5), ("Fingertip", 8)], int)

    header("Swipe")
    slider("Swipe distance (less = easier)", "swipe_reach", 0.10, 0.50)
    radio("Default swipe does", "swipe_action",
          [("Next/prev tab", "tabs"), ("Slides", "slides"), ("Back/forward", "history")], str)

    header("Hands, lock and screenshot")
    radio("Main hand", "main_hand", [("Auto (highest)", "auto"), ("Right", "right"), ("Left", "left")], str)
    check("Left / right look swapped (tick if the main hand is wrong)", "swap_hand_labels")
    check("Lock gestures with thumb + pinky (hold 1 s)", "enable_lock")
    check("Screenshot when both hands make a frame", "enable_screenshot")
    radio("Screenshot of", "screenshot_mode", [("Whole screen", "full"), ("Framed area", "frame")], str)
    check("Also copy the screenshot to the clipboard", "screenshot_clipboard")
    ttk.Label(frm, text="Screenshot folder").grid(row=row[0], column=0, sticky="w", padx=(0, 10))
    shot_var = tk.StringVar(value=screenshots_folder(settings))
    shot_var.trace_add("write", lambda *_: setattr(settings, "screenshot_folder", shot_var.get().strip()))
    ttk.Entry(frm, textvariable=shot_var, width=28).grid(row=row[0], column=1, sticky="w")

    def browse_folder():
        from tkinter import filedialog
        d = filedialog.askdirectory(title="Where should screenshots be saved?",
                                    initialdir=screenshots_folder(settings))
        if d:
            shot_var.set(os.path.normpath(d))

    ttk.Button(frm, text="Browse...", command=browse_folder).grid(row=row[0], column=2, padx=(6, 0))
    row[0] += 1
    ttk.Button(frm, text="Open screenshots folder", command=lambda: open_folder(screenshots_folder(settings))
               ).grid(row=row[0], column=0, columnspan=3, sticky="w", pady=(2, 0))
    row[0] += 1

    header("On-screen feedback (Windows)")
    check("Show on-screen feedback", "overlay_enabled")
    check("Gesture badge (gesture, hold progress, LOCKED, volume)", "overlay_badge")
    check("Ring around the cursor + click animation", "overlay_ring")
    check("Screen flash when a screenshot is taken", "overlay_flash")
    radio("Badge position", "overlay_position", [("Bottom", "bottom"), ("Top", "top")], str)
    slider("Opacity", "overlay_opacity", 0.3, 1.0)

    header("Per-app profiles")
    ttk.Label(frm, text="Apps seen recently").grid(row=row[0], column=0, sticky="w", padx=(0, 10))
    shown = []
    combo = ttk.Combobox(frm, state="readonly", width=38)

    def refresh_apps():
        shown[:] = list(state.recent_apps)
        combo["values"] = [f"{n}  -  {t[:40]}" for n, t in shown]

    combo.configure(postcommand=refresh_apps)
    refresh_apps()
    combo.grid(row=row[0], column=1, columnspan=2, sticky="w")
    row[0] += 1
    note = ttk.Label(frm, text="Switch to the app for a second, then pick it here.", foreground="gray")
    note.grid(row=row[0], column=0, columnspan=3, sticky="w")
    row[0] += 1

    def add_selected():
        idx = combo.current()
        if idx < 0 or idx >= len(shown):
            note.config(text="Pick an app from the list first.")
            return
        note.config(text=profiles.add_profile(shown[idx][0]))

    btns = ttk.Frame(frm)
    btns.grid(row=row[0], column=0, columnspan=3, sticky="w", pady=(4, 0))
    ttk.Button(btns, text="Add profile for selected app", command=add_selected).pack(side="left")
    ttk.Button(btns, text="Edit profiles file", command=lambda: open_in_editor(profiles.path)
               ).pack(side="left", padx=6)
    row[0] += 1

    def on_close():
        settings.save()
        win.destroy()

    ttk.Button(frm, text="Save & close", command=on_close).grid(
        row=row[0], column=0, columnspan=3, pady=(14, 0))
    win.protocol("WM_DELETE_WINDOW", on_close)
    return win


# ============================ On-screen feedback ============================
OV_KEY = "#010203"                 # this colour is see-through (Windows colour key)
OV_BG, OV_TEXT, OV_GRAY, OV_TRACK = "#202124", "#ffffff", "#9aa0a6", "#3c4043"
OV_BLUE, OV_GREEN, OV_ORANGE = "#4fc3f7", "#66bb6a", "#ffa726"
OV_RED, OV_PURPLE, OV_YELLOW = "#ef5350", "#ab47bc", "#ffd54f"
IDLE_STATUSES = ("No hand detected", "Waiting for a gesture", "")


def overlay_supported():
    return sys.platform == "win32"


def make_click_through(win):
    """Windows: mouse clicks pass through this window, it never takes focus and stays out of
    Alt+Tab. Returns True if that worked."""
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.user32
        win.update_idletasks()
        hwnd = user32.GetParent(win.winfo_id()) or win.winfo_id()
        style = user32.GetWindowLongW(hwnd, -20)                    # GWL_EXSTYLE
        # LAYERED | TRANSPARENT | TOOLWINDOW | NOACTIVATE
        user32.SetWindowLongW(hwnd, -20, style | 0x80000 | 0x20 | 0x80 | 0x08000000)
        return bool(user32.GetWindowLongW(hwnd, -20) & 0x20)
    except Exception:
        return False


_vol_iface = None


def get_system_volume():
    """Master volume 0-100, or None. Needs `pip install pycaw` (Windows only)."""
    global _vol_iface
    if sys.platform != "win32" or _vol_iface is False:
        return None
    try:
        if _vol_iface is None:
            from pycaw.pycaw import AudioUtilities
            dev = AudioUtilities.GetSpeakers()
            iface = getattr(dev, "EndpointVolume", None)
            if iface is None:                                       # older pycaw
                from ctypes import POINTER, cast
                from comtypes import CLSCTX_ALL
                from pycaw.pycaw import IAudioEndpointVolume
                raw = dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
                iface = cast(raw, POINTER(IAudioEndpointVolume))
            _vol_iface = iface
        return int(round(_vol_iface.GetMasterVolumeLevelScalar() * 100))
    except Exception:
        _vol_iface = False                                          # do not retry every frame
        return None


def rounded_rect(cv, x0, y0, x1, y1, r, **kw):
    pts = [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1, x1 - r, y1,
           x0 + r, y1, x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]
    return cv.create_polygon(pts, smooth=True, **kw)


class OverlayModel:
    """Decides WHAT the on-screen feedback shows (no drawing here, so it can be tested)."""

    def __init__(self, tracker, settings, state):
        self.t, self.s, self.state = tracker, settings, state

    def events(self):
        out = []
        while True:
            try:
                out.append(self.t.events.popleft())
            except IndexError:
                return out

    def sub_text(self):
        prof = self.t.current_profile()
        return prof["name"] if prof else (self.t.app_name or "")

    def volume(self, now):
        t = self.t
        if now - t.volume_time > 1.2:
            return None
        d = t.volume_delta
        return {"delta": d, "title": f"Volume {'up' if d >= 0 else 'down'}  {d:+d}%"}

    def badge(self, now):
        """What the badge says right now, or None to hide it."""
        t, s, st = self.t, self.s, self.state
        if st.locked:
            hint = "thumb + pinky for 1 s to unlock" if s.enable_lock else "unlock from the tray menu or key l"
            return {"title": "LOCKED", "sub": hint, "color": OV_RED, "progress": t.hold_progress, "volume": None}
        if st.paused:
            return {"title": "Paused", "sub": "press p in the preview to resume", "color": OV_GRAY,
                    "progress": 0.0, "volume": None}
        vol = self.volume(now)
        if vol is not None:
            return {"title": vol["title"], "sub": "", "color": OV_ORANGE, "progress": 0.0, "volume": vol}
        if now < t.notice[1] and t.notice[0]:
            return {"title": t.notice[0], "sub": self.sub_text(), "color": OV_GREEN, "progress": 0.0, "volume": None}
        if now - t.last_seen < 0.6 and t.last_status not in IDLE_STATUSES:
            active = t.last_scrolling or t.left_down
            prog = max(t.hold_progress, t.swipe_progress, t.frame_progress)
            return {"title": t.last_status, "sub": self.sub_text(), "color": OV_ORANGE if active else OV_BLUE,
                    "progress": prog, "volume": None}
        return None

    def ring(self, now):
        """The cursor ring, or None to hide it."""
        t, s = self.t, self.s
        if not s.overlay_ring or self.state.locked or self.state.paused or now >= t.pointer_until:
            return None
        if t.left_down:
            return {"state": "drag", "color": OV_ORANGE}
        if t.right_active:
            return {"state": "right", "color": OV_PURPLE}
        return {"state": "move", "color": OV_BLUE}


class Overlay:
    """Draws the on-screen feedback with tkinter: a badge, a cursor ring and screen flashes. Runs in
    the main (tkinter) thread and only reads what the tracker thread publishes."""
    BW, BH, RS = 330, 72, 96

    def __init__(self, root, tracker, settings, state):
        import tkinter as tk
        self.tk, self.root, self.s, self.state = tk, root, settings, state
        self.model = OverlayModel(tracker, settings, state)
        self.badge = self._make(self.BW, self.BH)
        self.ring = self._make(self.RS, self.RS)
        self.pulses = []
        self.badge_key = self.ring_key = None
        self.vol_cache = (0.0, None)
        self.err_printed = False
        self.root.after(100, self.tick)

    # ---- windows ----
    def _make(self, w, h):
        tk = self.tk
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg=OV_KEY)
        try:
            win.attributes("-transparentcolor", OV_KEY)
        except tk.TclError:
            pass
        win.attributes("-alpha", 0.0)
        win.geometry(f"{w}x{h}+0+0")
        cv = tk.Canvas(win, width=w, height=h, bg=OV_KEY, highlightthickness=0, bd=0)
        cv.pack()
        win.update_idletasks()
        ct = make_click_through(win)
        if not ct:
            win.withdraw()          # never leave an invisible window that could swallow clicks
        return {"win": win, "cv": cv, "ct": ct, "shown": False, "w": w, "h": h, "pos": None, "alpha": None}

    def _show(self, p):
        if not p["shown"]:
            if not p["ct"]:
                p["win"].deiconify()
            p["shown"] = True
        if p["alpha"] != self.s.overlay_opacity:
            p["win"].attributes("-alpha", self.s.overlay_opacity)
            p["alpha"] = self.s.overlay_opacity

    def _hide(self, p):
        if not p["shown"]:
            return
        if p["ct"]:
            p["win"].attributes("-alpha", 0.0)
        else:
            p["win"].withdraw()
        p["shown"], p["alpha"] = False, None

    def _move(self, p, x, y):
        if p["pos"] != (x, y):
            p["win"].geometry(f"+{x}+{y}")
            p["pos"] = (x, y)

    # ---- the loop ----
    def tick(self):
        delay = 33
        try:
            delay = self._tick()
        except Exception as e:
            if not self.err_printed:
                print(f"On-screen feedback problem: {e}")
                self.err_printed = True
        self.root.after(delay, self.tick)

    def _tick(self):
        now, s = time.time(), self.s
        events = self.model.events()                 # always take them, so they never pile up
        if not (s.overlay_enabled and self.state.enabled):
            self._hide(self.badge)
            self._hide(self.ring)
            self.badge_key = self.ring_key = None
            return 200
        for kind, payload, _t in events:
            if kind == "shot" and s.overlay_flash:
                self.flash_screen(payload)
            elif kind in ("click", "rclick") and s.overlay_ring:
                self.pulses.append((kind, now))
        self.pulses = [(k, t0) for k, t0 in self.pulses if now - t0 < 0.28]
        self._update_badge(now)
        self._update_ring(now)
        return 33

    # ---- badge ----
    def _update_badge(self, now):
        s, p = self.s, self.badge
        info = self.model.badge(now) if s.overlay_badge else None
        if info is None:
            self._hide(p)
            self.badge_key = None
            return
        level = None
        if info.get("volume") is not None:
            if now - self.vol_cache[0] > 0.2:
                self.vol_cache = (now, get_system_volume())
            level = self.vol_cache[1]
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        self._move(p, (sw - p["w"]) // 2, 28 if s.overlay_position == "top" else sh - p["h"] - 110)
        self._show(p)
        key = (info["title"], info["sub"], info["color"], round(info["progress"], 2), level)
        if key == self.badge_key:
            return
        self.badge_key = key
        self._draw_badge(p, info, level)

    def _draw_badge(self, p, info, level):
        cv, W, H = p["cv"], p["w"], p["h"]
        cv.delete("all")
        rounded_rect(cv, 2, 2, W - 2, H - 2, 18, fill=OV_BG, outline="")
        cv.create_oval(18, 18, 32, 32, fill=info["color"], outline="")
        title = f"Volume  {level}%" if (info.get("volume") is not None and level is not None) else info["title"]
        cv.create_text(44, 25, text=title[:36], anchor="w", fill=OV_TEXT, font=("Segoe UI", 12, "bold"))
        if info.get("volume") is not None and level is not None:
            cv.create_rectangle(18, 46, W - 18, 54, fill=OV_TRACK, outline="")
            cv.create_rectangle(18, 46, 18 + (W - 36) * level / 100, 54, fill=OV_ORANGE, outline="")
        elif info["sub"]:
            cv.create_text(44, 48, text=info["sub"][:46], anchor="w", fill=OV_GRAY, font=("Segoe UI", 9))
        if info["progress"] > 0.03:
            cv.create_rectangle(18, H - 14, W - 18, H - 9, fill=OV_TRACK, outline="")
            cv.create_rectangle(18, H - 14, 18 + (W - 36) * info["progress"], H - 9, fill=OV_YELLOW, outline="")

    # ---- cursor ring ----
    def _update_ring(self, now):
        p, info = self.ring, self.model.ring(now)
        if info is None and not self.pulses:
            self._hide(p)
            self.ring_key = None
            return
        px, py = self.root.winfo_pointerxy()
        self._move(p, px - p["w"] // 2, py - p["h"] // 2)
        self._show(p)
        key = (info["state"] if info else None, tuple((k, int((now - t0) * 100)) for k, t0 in self.pulses))
        if key == self.ring_key:
            return
        self.ring_key = key
        cv, c = p["cv"], p["w"] // 2
        cv.delete("all")
        if info:
            r = {"move": 24, "drag": 17, "right": 24}[info["state"]]
            width = {"move": 3, "drag": 6, "right": 4}[info["state"]]
            cv.create_oval(c - r, c - r, c + r, c + r, outline=info["color"], width=width)
        for kind, t0 in self.pulses:
            f = min(1.0, (now - t0) / 0.28)
            r = 18 + 24 * f
            cv.create_oval(c - r, c - r, c + r, c + r, outline=OV_GREEN if kind == "click" else OV_PURPLE,
                           width=max(1, int(5 - 4 * f)))

    # ---- screenshot flash ----
    def flash_screen(self, region):
        tk = self.tk
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        x, y, w, h = region if region else (0, 0, sw, sh)
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg="white")
        win.attributes("-alpha", 0.35)
        win.geometry(f"{w}x{h}+{x}+{y}")
        win.update_idletasks()
        make_click_through(win)
        win.after(150, win.destroy)


def run_with_tray(settings, state, tracker):
    import tkinter as tk

    import pystray
    from PIL import Image, ImageDraw

    cmds = queue.Queue()
    root = tk.Tk()
    root.withdraw()
    overlay = None
    if overlay_supported():
        try:
            overlay = Overlay(root, tracker, settings, state)
        except Exception as e:
            print(f"On-screen feedback unavailable: {e}")

    def toggle_tracking(icon, item):
        state.enabled = not state.enabled

    def toggle_preview(icon, item):
        settings.show_preview = not settings.show_preview
        settings.save()

    menu = pystray.Menu(
        pystray.MenuItem("Tracking (camera on)", toggle_tracking, checked=lambda item: state.enabled),
        pystray.MenuItem("Show camera preview", toggle_preview, checked=lambda item: settings.show_preview),
        pystray.MenuItem("Lock gestures", lambda icon, item: setattr(state, "locked", not state.locked),
                         checked=lambda item: state.locked),
        pystray.MenuItem("On-screen feedback",
                         lambda icon, item: setattr(settings, "overlay_enabled", not settings.overlay_enabled),
                         checked=lambda item: settings.overlay_enabled),
        pystray.MenuItem("Settings...", lambda icon, item: cmds.put("settings"), default=True),
        pystray.MenuItem("Edit app profiles...", lambda icon, item: open_in_editor(tracker.profiles.path)),
        pystray.MenuItem("Teach middle finger...", lambda icon, item: setattr(state, "teach_request", True)),
        pystray.MenuItem("Quit", lambda icon, item: cmds.put("quit")),
    )
    icon = pystray.Icon("gesture_control", make_tray_icon(Image, ImageDraw), "Gesture Control", menu)
    settings_win = [None]

    def poll():
        try:
            while True:
                cmd = cmds.get_nowait()
                if cmd == "settings":
                    w = settings_win[0]
                    if w is None or not w.winfo_exists():
                        settings_win[0] = build_settings_window(root, settings, state, tracker.profiles)
                    else:
                        w.lift()
                elif cmd == "quit":
                    state.quit = True
        except queue.Empty:
            pass
        if state.error:
            try:
                icon.notify(state.error, "Gesture Control")
            except Exception:
                pass
            state.error = None
        if state.quit:
            settings.save()
            icon.stop()
            root.quit()
            return
        root.after(150, poll)

    state.has_tray = True
    tracker.start()
    icon.run_detached()
    root.after(150, poll)
    root.mainloop()
    tracker.join(timeout=3)
    try:
        root.destroy()
    except Exception:
        pass


def main():
    ensure_model()
    settings = Settings()
    settings.load()
    state = RunState()
    tracker = Tracker(settings, state)

    use_tray = "--no-tray" not in sys.argv
    if use_tray:
        try:
            import pystray  # noqa: F401
            import tkinter  # noqa: F401
            from PIL import Image  # noqa: F401
        except Exception as e:
            print(f"Tray/settings UI unavailable ({e}).\n"
                  "Install with: pip install pystray pillow\nRunning with the preview window only.")
            use_tray = False

    if use_tray:
        run_with_tray(settings, state, tracker)
    else:
        tracker.run()  # runs in this thread; press q in the preview to quit
    settings.save()


if __name__ == "__main__":
    main()