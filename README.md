# Gesture Control

Control your computer with your hand and a webcam. Scroll, move the mouse, click, swipe between
tabs or slides, and give every app its own gesture shortcuts, with no extra hardware.

<!-- Add a short demo GIF here:  ![demo](assets/demo.gif) -->

Built with Python, [MediaPipe](https://ai.google.dev/edge/mediapipe) hand landmarks, OpenCV and PyAutoGUI.

## Features

| Gesture | What it does |
|---|---|
| Index finger up | Move the mouse cursor (air mouse) |
| Pinch thumb + index | Left click (hold the pinch to drag) |
| Pinch thumb + middle | Right click |
| Two fingers up | Scroll up, speeds up the longer you hold it |
| Three fingers up (held still) | Scroll down, speeds up the longer you hold it |
| Open hand, quick sweep left / right | Previous / next tab (or slide, or back / forward) |
| Open hand, quick sweep up / down | Whatever the current app's profile says |
| Open hand held still | Play / pause |
| Thumbs up / thumbs down (hold) | Volume up / down, speeds up the longer you hold it |
| Fist swept quickly left / right | Previous / next track |
| Fist held for 1 s | Whatever the current app's profile says |
| Middle finger | Easter egg: plays a video fullscreen (you choose the file) |

**Per-app profiles.** The app notices which window is in front and applies that app's gesture
map from `gesture_profiles.json`. For example, a swipe right skips 10 s on YouTube, goes to the next
slide in a PowerPoint slideshow, skips a track in Spotify, and switches tabs in a normal browser tab.
Edit the file while the app is running and the changes apply within a couple of seconds.

**Runs in the system tray.** Turn tracking on or off (the camera is released when off), show or hide
the preview, edit profiles, or open the Settings window with sliders for scroll speed, cursor
smoothing, pinch distance and swipe distance.

## Install

Requires Python 3.10+ and a webcam.

```bash
git clone https://github.com/MridulVerma29/gesture-control.git
cd gesture-control
pip install -r requirements.txt
python gesture_control.py
```

The hand model (about 8 MB) is downloaded automatically on first run. If you are offline, download
`hand_landmarker.task` from the MediaPipe model page and put it next to the script.

Add `--no-tray` to run with just the preview window (no tray icon or settings window).

### Keys in the preview window

| Key | Action |
|---|---|
| `q` | Quit |
| `p` | Pause / resume gestures |
| `1` `2` `3` `4` `5` | Toggle scroll, pointer, swipe, middle-finger easter egg, media gestures |
| `t` | Teach the middle-finger gesture your way |
| `d` | Show finger numbers (debug) |

## Per-app profiles

On first run `gesture_profiles.json` is created next to the script. Each profile has a `match`
(program names and/or words in the window title) and `actions`. The first matching profile wins, and
gestures a profile does not mention use the defaults. Set a gesture to `null` to switch it off in
that app.

```json
{
  "name": "Spotify",
  "match": { "process": ["spotify.exe"] },
  "actions": {
    "palm_hold":   { "keys": ["space"], "label": "Play / pause" },
    "swipe_right": { "keys": ["ctrl", "right"], "label": "Next track" },
    "swipe_left":  { "keys": ["ctrl", "left"],  "label": "Previous track" },
    "scroll_up":   { "keys": ["ctrl", "up"], "label": "Volume up", "repeat": 0.2 }
  }
}
```

Gestures you can map: `swipe_left`, `swipe_right`, `swipe_up`, `swipe_down`, `palm_hold`,
`fist_hold`, `scroll_up`, `scroll_down`, `thumb_up`, `thumb_down`, `fist_swipe_left`,
`fist_swipe_right`. Add `"ramp": true` to an action that repeats (like volume) to make it speed up
while you hold the gesture. In Settings you can also pick a recently used app from a
list and add a starter profile for it.

The shipped profiles (YouTube, Netflix / Prime Video, browsers, PowerPoint, Spotify, Zoom, Teams,
VS Code, PDF readers) use each app's usual shortcuts. Check them against your own setup and edit the
file if an app differs.

## How it works

1. **Hand landmarks.** MediaPipe's `HandLandmarker` gives 21 3D points per frame.
2. **Finger state.** A finger counts as up when its tip is far enough from the wrist compared with its
   knuckle, using depth as well so a finger pointing at the camera still counts. Hysteresis and a
   majority vote over the last few frames stop flicker.
3. **Poses.** The finger states plus thumb pinch distances give the pose: pointer, two or three
   fingers, open palm, fist, middle finger.
4. **Media gestures.** A thumbs up or down is a fist whose thumb points straight up or down; it
   sends the system volume keys, faster the longer you hold. Palm hold sends play / pause, and a fist
   swept sideways (only movement made while it was a fist counts) sends previous / next track.
   Profiles can remap or switch off each of these.
5. **Swipes.** A sliding window of the palm centre is checked for a fast, straight sweep. The return
   stroke after a swipe is ignored, so swiping right never triggers a left swipe.
6. **Middle finger.** Judged over the last 0.4 s of frames, using either a rule (the middle finger is
   clearly straighter than the others) or a shape you teach with `t`. The taught shape is a
   position-, size- and rotation-independent signature of the 21 landmarks, so it also works when
   you show it from the back of your hand.
7. **Active window.** The foreground program and title are read through the Win32 API (program name
   only on macOS) and matched against the profiles.

## Platform notes

- Developed and used on Windows. Active-window detection (per-app profiles) works best there.
- macOS: gestures work, profiles match by program name only. Linux: gestures work, profiles are not
  matched to apps.
- Scroll goes to the window under the mouse cursor, like a normal mouse wheel.
- Volume, play / pause and track gestures send the keyboard media keys through PyAutoGUI. They are
  built for Windows; on macOS and Linux they depend on PyAutoGUI's media-key support.
- Works best with good, even lighting and your hand about an arm's length from the camera.

## Project layout

```
gesture_control.py   the whole app (tracking, gestures, tray, settings window, profiles)
requirements.txt
```

Files created at runtime and ignored by git: `hand_landmarker.task`, `gesture_settings.json`,
`gesture_profiles.json`, `middle_template.json`, `gesture_video.html`, `gesture_message.html`.

## The middle-finger easter egg

When enabled, showing a middle finger plays a video fullscreen in Chrome or Edge and closes the
window when the video ends. Put your video next to the script as `middle_video.mp4`, or pick any file
in Settings. If the video is missing it shows a message instead. Turn it off with `4` in the preview
or in Settings. It is a joke feature, so switch it off when you are screen sharing.

## Ideas for next steps

- A volume dial (thumb-to-index distance)
- Two-hand zoom and rotate
- A trainer for fully custom gestures
- Packaging as a single `.exe` with PyInstaller

## License

MIT, see [LICENSE](LICENSE).