# Nullscape State Detector

A Windows desktop utility that combines three independent signals from Nullscape:

- **Pixel detector:** identifies Regular Round, Collapse, or Collecting Pylons by sampling one configured screen pixel.
- **Final Stand music detector:** watches Roblox CreatorOutput log messages for `FindYourFlame` and `ItDoesntEndHere`.
- **Level detector:** extracts the current numeric level from BloxstrapRPC rich-presence messages, such as `"state":"Level 41"`.
- **Difficulty detector:** extracts the difficulty from BloxstrapRPC `data.details`, such as `"Nullscape - Casual Multiplayer"`.
- **Celestial encounter tracker:** recognizes distinctive dialogue markers for Encounters 1–5, then separately detects the fight start and the opening line of the post-fight dialogue.

The input signals remain independently visible, while the **Current scenario** strip combines the latest valid phase, level, difficulty, Final Stand, and Celestial state into one readable context. Missing level, difficulty, and encounter values stay unknown rather than being guessed; the gameplay phase intentionally defaults to Lobby until a known phase is detected. Scenario transitions are recorded only when a meaningful field changes; repeated identical telemetry does not generate duplicate transitions.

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

## Appearance and keyboard shortcuts

The interface supports a persistent light/dark theme. Use the theme button in the main window or choose **Settings → Appearance**; the selection is saved in `config.json`. The layout uses a consistent palette across the main window, status panels, tables, and themed dialogs. Keyboard shortcuts: **F5** starts/stops detection, **Ctrl+S** saves configuration, **Ctrl+,** opens Settings, and **Ctrl+Shift+D** opens the live debugger.

## First-time setup

1. Start the app and open **Calibrate pixel**.
2. Choose the phase that is currently visible in Nullscape.
3. Click **Pick screen pixel**, then click a stable pixel in the game's phase indicator.
4. Repeat for Regular Round, Collapse, and Collecting Pylons. The coordinate is shared; each phase has its own reference color.
5. If the game uses its alternate-colors setting, calibrate Collapse again while that setting is enabled.
6. Adjust each phase's tolerance if necessary. Tolerance is per RGB channel, not a percentage.

A phase remains **Uncalibrated** until a reference color has been captured. Do not rely on example colors: actual colors vary with game settings, display capture, and UI changes.

## Roblox logs

The parser is matched to the comma-separated Roblox log layout shown in the project's example:

```text
2026-12-24T21:09:35.932Z,13665.932617,9f6c,6,Info [FLog::CreatorOutput] ItDoesntEndHere
```

It extracts the message after the exact `[FLog::CreatorOutput]` marker. Other categories such as `[FLog::CreatorWarning]` and `[DFLog::CreatorOutput]` are ignored. Only the two supplied music identifiers trigger a Final Stand match; ordinary creator output is ignored. Celestial dialogue is tracked independently from music and pixel phases. The tracker recognizes Encounter 1 at `WERE YOU THE ONES TO WAKE ME?`, Encounter 2 at `HAVE YOU NOT GOTTEN YOUR ANSWERS?`, Encounter 3 at `NOTHING BUT INCESSANT NOISE.`, Encounter 4 at `YOU ARE A PLAGUE, LIKE THE REST OF THEM.`, and Encounter 5 at `ENOUGH.`. The first encounter is provisional until its distinctive question appears. Encounters 2 and 3 share several lines, so the Encounter 3 marker—not the repeated dialogue—is used for that transition. The fight starts at `YOU SHALL WILT IN THIS DANCE WITH ME.` and ends when the post-fight dialogue begins with `YOU HOLD WHAT THAT FLOWER ROTTED WITHOUT,`. Dynamic Lua table pointers are stripped before matching. Repeated or earlier dialogue does not move the tracker backwards.

### Level extraction

The app also parses BloxstrapRPC messages in CreatorOutput, for example:

```text
[FLog::CreatorOutput] [BloxstrapRPC] {"command":"SetRichPresence","data":{"details":"Nullscape - Casual Multiplayer","startTime":1798136451,"state":"Level 41"}}
```

Only a valid `SetRichPresence` JSON message is accepted. The level parser requires `data.state` to match `Level N`; the difficulty parser requires `data.details` to match `Nullscape - <difficulty> Multiplayer` (case-insensitive). Malformed JSON, unrelated RPC commands, other log categories, and non-level presence states are ignored. The GUI shows the latest level separately and clears it when the active Roblox log session changes. Repeated updates for the same level do not generate duplicate level events.

The monitor detects same-path log replacement and truncation as new sessions, retries temporary file-access failures, and reports a quiet log without incorrectly declaring Roblox disconnected. Quiet output alone is not treated as proof of disconnection. Each valid repeated level/difficulty RPC refreshes that signal's freshness without creating duplicate transition events. Log reads are bounded to 256 Ki characters and ten complete lines per live poll so large bursts do not monopolize the monitor thread.

### Detection confidence and stale-state handling

The debugger reports a freshness confidence for pixel, Final Stand marker, level, difficulty, and Celestial signals. Confidence is **High**, **Medium**, **Low**, or **Unknown** and is based on the age of the latest valid observation; it is a freshness estimate, not a probability that the game state is correct. Pixel state expires after 5 seconds without a sample. Level, difficulty, and Celestial state expire after 10 minutes without a confirming observation. Final Stand remains active until an explicit level transition or log-session reset because its marker is an event, not a continuously emitted heartbeat. Repeated BloxstrapRPC level/difficulty messages refresh freshness without generating duplicate UI events.

A new Roblox log identity starts a clean detection session. Session identity is visible in the internal state and log-derived values are reset between sessions. When one log line contains both a new level and a Final Stand identifier, the level transition takes priority and the conflicting marker is ignored and recorded in the diagnostic trace.

### Recorded-log replay

Use the **Replay log** button to select a saved Roblox log or text file. Replay runs in a separate worker with an isolated monitor, uses the same parser and event-priority pipeline as live detection, and writes results only to the Debug console. It does not change the active Roblox session, playback rules, or source file. Replay files are limited to 64 MiB; an unterminated final line is reported and not treated as a complete log record. The app checks the standard Roblox log directories under `%LOCALAPPDATA%\Roblox\logs` and `%USERPROFILE%\AppData\Local\Roblox\logs`, selects the most recently modified log, and tails appended lines.

If Roblox is installed in a non-standard configuration, use **Settings → Add log folder**. The app does not modify Roblox files.

## Main-window navigation

The main window is organized into four tabs:

- **Dashboard:** live phase, Final Stand, level, difficulty, Celestial state, Roblox connection, pixel calibration, and log-monitor controls.
- **Music:** current playback status, track position, pause/resume/stop, volume, crossfade duration, preview volume, and direct access to the music-rule manager.
- **Activity:** the live gameplay event timeline and history controls.
- **Tools:** Settings, Music rules, Gameplay sessions, Replay log, Debug console, and Save configuration.

Use **Ctrl+1** through **Ctrl+4** to switch tabs in order. Existing shortcuts remain available: **F5** starts/stops detection, **Ctrl+S** saves configuration, **Ctrl+,** opens Settings, and **Ctrl+Shift+D** opens the debugger.

## Gameplay event timeline

The main window includes a live, filterable event timeline. It records:

- Phase transitions detected by the calibrated pixel.
- Final Stand entry when a recognized music identifier first appears, and exit when a level change ends the detected state.
- Numeric level changes from BloxstrapRPC.
- Difficulty detection and changes from BloxstrapRPC.
- Celestial encounter transitions (1–5), fight start, and post-fight dialogue start.
- Roblox log connection, disconnection, monitoring stop, and log-session changes.

Events are saved automatically to `event_history.json` beside the application. Each Roblox log session receives its own session identifier, including when Roblox rotates or replaces a log file at the same path. The timeline displays a shortened session identifier so events from different runs can be distinguished. History is capped at 2,000 events, displays the newest 500 matching entries, and can be filtered by category or cleared from the GUI. The history file is local and excluded from Git.


- Pixel sampling runs independently from log monitoring.
- A short stability filter reduces phase flicker.
- The GUI displays the latest sampled RGB, coordinate, tolerance match, log file, last recognized Final Stand identifier, and latest parsed level.
- If a source stops updating, its status is marked stale/unavailable rather than silently treated as a new state.
- Settings are saved to `config.json` beside the application. This file is excluded from Git.


## Scenario-based music playback

Use **Music rules** in the main window to make the app play a local soundtrack when a detected scenario becomes active. For example, create a rule with:

- **Final Stand:** In Final Stand
- **Difficulty:** Extreme
- **Gameplay phase:** Any
- **Minimum level / Maximum level:** set an inclusive level range, such as 30 through 45
- **Audio file:** your local copy of the track you want to hear

The rule matches only when all specified conditions are true. Difficulty matching is case-insensitive and exact after trimming whitespace. A blank difficulty and **Any** phase do not constrain the rule. Level bounds are inclusive: the example range matches Levels 30 through 45. Either bound can be left blank to make the range open-ended; leaving both blank allows any level. When a rule has a level bound, playback waits until a valid current level is detected. The minimum cannot be greater than the maximum. Rules are evaluated by **priority** (higher values win); ties preserve their existing list order. If several enabled rules match, the highest-priority rule is selected and the conflict is recorded in playback history and the status line. A rule can use **ALL** logic (every configured positive condition must match) or **ANY** logic (at least one configured positive condition must match). Exclusions are always applied after positive conditions and block playback even when an ANY condition matched. The editor currently supports excluding a difficulty or gameplay phase; the configuration format also supports exclusions for Final Stand and Celestial state. Use **Test selected** to see which conditions currently pass or block a rule. **Playback history** records rule changes, selected tracks, conflicts, stops, and playback errors (bounded to the latest 200 events). A track starts when its selected rule changes, not on every repeated log or pixel update. Tracks loop by default while the scenario remains active. By default, playback stops when the scenario no longer matches; looping and stop-on-exit can each be changed per rule. The music controls provide pause, resume, manual stop, separate **Auto** and **Preview** volume sliders, and a live now-playing readout with elapsed/duration time when the audio backend exposes it. The music-rule manager supports live text search across rule names, conditions, and audio paths, plus sorting by priority, name, or enabled status. The rule editor accepts MP3, WAV, FLAC, OGG, and OPUS files. **Preview selected** plays the selected rule's file once on its own audio stream, so previewing no longer interrupts automatic scenario music. Automatic playback uses two alternating audio decks: the incoming track fades up while the outgoing track fades down, producing a true overlapping crossfade. Fade workers are token-cancelled when a deck is reused or the app closes, and shutdown immediately closes all decks. Manual stop suppresses the currently matching scenario until the detected scenario changes, preventing the next 0.1-second poll from immediately restarting the track. Interrupted scenario tracks can resume from their last saved position when they become the selected rule again.

Audio playback uses **just-playback/miniaudio** rather than Windows MCI, with separate playback instances for two automatic crossfade decks and an isolated preview deck. MP3 and WAV are supported, along with FLAC and OGG formats where enabled by the installed wheel. The player supports seeking, pause/resume, looping, volume, and playback position without launching a media application. If the audio library cannot initialize or decode a file, the optional **Settings → Audio fallback → VLC (minimized)** option can launch VLC instead. VLC is detected from PATH and standard Windows install folders; use the executable picker if it is installed elsewhere. VLC remains a compatibility fallback and does not support app-controlled volume, pause/resume, or crossfades. Rules and audio settings are stored in the existing local config.json, which remains excluded from Git.

## Gameplay session intelligence

The **Gameplay sessions** window stores session summaries separately in `gameplay_sessions.json`. A gameplay session is created only after the app has observed both a valid BloxstrapRPC level and a recognized Nullscape difficulty while connected to a Roblox log. A Roblox log connection by itself is not treated as proof that gameplay has started.

Each session tracks its starting and ending observed level, difficulty changes, the minimum and maximum observed level, level progression, phase detection counts and time spent in each detected phase, Final Stand entries, Celestial encounter progression, Celestial fight counts and observed fight duration, and a compact event history. The session browser displays the observed level range and Celestial statistics alongside the histories. Fight timing begins and ends on recognized dialogue markers; if the log disconnects, the level changes, or the app closes before an end marker, the timer is stopped as **unconfirmed** rather than presenting the incomplete interval as a confirmed fight duration. The session browser supports text search across dates, levels, difficulties, and recorded events. Session data is written atomically and capped at 500 records. If the app closes unexpectedly, a saved active record is recovered as **unconfirmed** rather than silently discarded.

A temporary log disconnect can be joined to the existing session when fresh level and difficulty values both match the previous context within the 120-second reconnect window. The app waits for both fresh values before deciding whether to resume or split a session. A changed context or a longer interruption starts a separate record. This is a best-effort heuristic: the current RPC format does not provide a documented, reliable gameplay-session end signal, so disconnects, log rotation, and application shutdown are explicitly marked as **unconfirmed**. Phase duration totals include only periods for which the pixel detector successfully identified a phase; time while the phase is unknown is not assigned to a category.

### Combined scenario detection

The scenario engine combines the independent inputs without making assumptions about missing data. Its current scenario headline prioritizes **Celestial Fight**, then **Final Stand**, then the detected gameplay phase, with level and difficulty shown as supporting context. A scenario transition is emitted only when connection, phase, level, difficulty, Final Stand, encounter, or fight state actually changes. Identical repeated log and pixel observations do not create extra scenario events. When the log disconnects, the combined scenario becomes **Disconnected**.

Celestial encounters are accepted only in their expected order (1 through 5); repeated markers and out-of-order dialogue do not move the tracker backwards. Fight start and end are tracked separately from encounter progression. Gameplay-session records preserve the encounter history and count each fight once. Fight duration is the observed interval between the recognized start and end markers; if telemetry is lost before an end marker, the interval is retained as unconfirmed observed time.

## Tests

```powershell
py -m unittest discover -s tests -v
```

Tests cover the actual timestamp/thread-prefixed Roblox log line, exact category matching, both music identifiers, BloxstrapRPC level extraction and invalid payload handling, RGB matching, configuration validation, event-history persistence and bounds, clearing/corrupt-history handling, immutable log-session status snapshots, difficulty extraction, quiet-log health reporting, gameplay-session lifecycle, reconnect, phase-duration, level ranges, Celestial encounter and fight tracking, combined scenario priorities and transitions, scenario-music rule matching, looping preferences, and configuration validation. They do not require Roblox or a display capture session.

## Troubleshooting

- **Pixel detector says unconfigured:** calibrate the three phase colors.
- **No Roblox log found:** confirm Roblox is running, then add its log folder in Settings.
- **Wrong phase / flickering:** choose a stable pixel and increase that phase's tolerance slightly. Avoid animated or antialiased edges.
- **Collapse color changed:** recalibrate Collapse after changing Nullscape's alternate-colors setting.
- **Level not shown:** confirm that Roblox is emitting a BloxstrapRPC `SetRichPresence` message whose `data.state` is formatted as `Level N`.


### Dashboard refresh

The dashboard now arranges the six live detection values in a balanced three-column, two-row grid. Music playback has its own panel rather than sharing space with Roblox log controls, and both volume sliders show their current percentage. The default window is larger to give the timeline and controls more room.


## Lobby detection

The gameplay phase defaults to **Lobby** whenever no recognized gameplay phase is currently detected, including before calibration, while a pixel sample is unmatched, and after the pixel signal becomes stale. Lobby is a fallback state, not a pixel color that needs calibration.

Music rules set to **Any** gameplay phase exclude Lobby by default. Enable **Include Lobby when phase is Any** to let that rule match in the lobby, or choose **Lobby** as the explicit phase. The Lobby exclusion is absolute even when a rule uses ANY condition logic.


### Collapse timestamp for music rules

A music rule can optionally define a **Collapse timestamp** in `mm:ss` format (for example, `02:15`). With this setting enabled, the track loops from the beginning up to that timestamp during Regular Round. When Collapse begins, playback seeks to the timestamp and loops the remainder of the track, returning to the timestamp at the end. Leave the field blank to use the rule's normal loop setting. The timestamp must be earlier than the track duration.
