# LifePositioningSystem
LPS - Determine where you are in life

# Setup

## Libraries

```
sudo apt install -y ffmpeg python3-gi gir1.2-gtk-3.0 gir1.2-gst-plugins-base-1.0 gstreamer1.0-plugins-{base,good,bad,ugly} gstreamer1.0-libav gstreamer1.0-gtk3
```

### Extras for Raspberry Pi 4

```
sudo apt install gstreamer1.0-tools
sudo apt install gstreamer1.0-gl gstreamer1.0-gtk3
```

## Keyboard modes

Press **V** while `c18/lps-rpi4.py` is running to toggle Voyage mode. While
enabled, scheduled actions and regular videos are suspended. The application
cycles through the PNG files in
`/home/tme520/Videos/LPS/lps-basepack/slideshow/mystery/` every 10 seconds and
plays the MP3 files in `/home/tme520/Music/LPS/` sequentially. Both lists loop
back to their first item after reaching the end.

Press **1**-**9** or **0** on the top row of the keyboard (not the numeric
keypad) to start `ACT_JOURNEY1`-`ACT_JOURNEY9` or `ACT_JOURNEY0`. These
actions are defined in `script.json` and start immediately. Pressing a
journey key while a journey is already running cancels it (step chain,
current clip, and play queue) and starts the new one. Pressing the same
key again restarts that journey after a one-second debounce; a press
within that second is ignored. **A** or **B** also cancel a running
journey and then start their usual action. A journey key pressed while
**A** or **B** is running does not cancel them. A scheduled action that
falls during a journey is skipped for the rest of the day (it is neither
played nor deferred). Journey keys are ignored while Voyage or Proverbs
mode is enabled. After editing `script.json`, restart the player; **R**
reloads only the schedule.
