# Nullscape State Detector

A Windows desktop utility that combines two independent signals from Nullscape:

- **Pixel detector:** identifies Regular Round, Collapse, or Collecting Pylons by sampling one configured screen pixel.
- **Roblox log detector:** watches the active Roblox session log for the Final Stand music identifiers `FindYourFlame` and `ItDoesntEndHere`.

The two signals are displayed separately. A Final Stand music identifier does not overwrite the pixel-detected phase.

## Requirements

- Windows 10/11
- Python 3.10 or newer
- Roblox running with Nullscape

## Run

```powershell
py -m pip install -r requirements.txt
py main.py
```

Tkinter is included with most standard Windows Python installations. If the GUI cannot open, rerun the Python installer and ensure **tcl/tk and IDLE** is selected.

## First-time setup

1. Start the app and open **Calibrate pixel**.
2. Choose the phase that is currently visible in Nullscape.
3. Click **Pick screen pixel**, then click a stable pixel in the game's phase indicator.
4. Repeat for Regular Round, Collapse, and Collecting Pylons. The coordinate is shared; each phase has its own reference color.
5. If the game uses its alternate-colors setting, calibrate Collapse again while that setting is enabled.
6. Adjust each phase's tolerance if necessary. Tolerance is per RGB channel, not a percentage.

A phase remains **Uncalibrated** until a reference color has been captured. Do not rely on example colors: actual colors vary with game settings, display capture, and UI changes.

## Roblox logs

The app checks the standard Roblox log directories under `%LOCALAPPDATA%\Roblox\logs` and `%USERPROFILE%\AppData\Local\Roblox\logs`, selects the most recently modified log, and tails appended lines. It recognizes the two supplied identifiers only when they appear in a `FLog::CreatorOutput` line.

If Roblox is installed in a non-standard configuration, use **Settings → Add log folder**. The app does not modify Roblox files.

## Detection behavior

- Pixel sampling runs independently from log monitoring.
- A short stability filter reduces phase flicker.
- The GUI displays the latest sampled RGB, coordinate, tolerance match, log file, and last recognized Final Stand identifier.
- If a source stops updating, its status is marked stale/unavailable rather than silently treated as a new state.
- Settings are saved to `config.json` beside the application. This file is excluded from Git.

## Tests

```powershell
py -m unittest discover -s tests -v
```

Tests cover log parsing, RGB matching, configuration validation, and the combined state model. They do not require Roblox or a display capture session.

## Troubleshooting

- **Pixel detector says unconfigured:** calibrate the three phase colors.
- **No Roblox log found:** confirm Roblox is running, then add its log folder in Settings.
- **Wrong phase / flickering:** choose a stable pixel and increase that phase's tolerance slightly. Avoid animated or antialiased edges.
- **Collapse color changed:** recalibrate Collapse after changing Nullscape's alternate-colors setting.
