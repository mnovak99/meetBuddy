# Decisions and findings

Technical findings that are not obvious from the code. Product decisions live in `CLAUDE.md`.

## Step 1: detection (2026-10-14)

### Window titles
- `CGWindowListCopyWindowInfo` (not deprecated in the macOS 26.5 SDK) lists windows of all apps,
  including minimized ones and windows on other Spaces (`.optionAll`).
- `kCGWindowName` (the title) is only filled in with the **Screen Recording** permission. Verified:
  without it the list still contains the windows (PID, layer, on-screen flag), just without titles.
- State: `CGPreflightScreenCaptureAccess()`, prompt: `CGRequestScreenCaptureAccess()`. A permission
  granted while the app runs takes effect only after a restart.
- `CGWindowID` equals `SCWindow.windowID`, so step 2 can pick the detected window for ScreenCaptureKit.
- ScreenCaptureKit's `SCShareableContent` is not used for polling: async, heavier, same permission.

### Core Audio process objects
- `kAudioHardwarePropertyProcessObjectList` + `kAudioProcessProperty{PID,BundleID,IsRunningOutput,IsRunningInput}`
  (CoreAudio/AudioHardware.h). Reading them needs no permission.
- The audio is played by **helper processes**, matched by bundle ID prefix:
  - Brave: `com.brave.Browser.helper`
  - Discord: `com.hnc.Discord.helper`
  - Teams: `com.microsoft.teams2.modulehost` (output and input active during a call)
- `IsRunningOutput` means "an output stream is open", not "something is audible". Real silence
  detection needs the audio itself (process tap, step 2).

### Detection rules (to be calibrated from logs)
- Teams, Discord: app running + audio output of the app (prefix match) active.
  Meeting window = newest titled window of the app (heuristic, window IDs grow).
- Google Meet: Brave running + window titled `Meet – …` + Brave audio output active.
  Brave's window title is the active tab's title: a Meet tab in the background is not visible.
- Signals must hold `detectionConfirmSeconds` (9 s) before asking.
- Probable end: app quit, or no signal for 30 s, or the primary signal (Meet window for Meet,
  audio for Teams/Discord) missing for `endSilenceMinutes`.

### Notifications
- Categories with actions: "Ano"/"Ne" and "Ukončit"/"Pokračovat". The delegate may be called on a
  background thread; the app hops to the main actor.
- The banner vs. alert style is the user's choice (`UNNotificationSettings.alertStyle` is read-only).
  `NSUserNotificationAlertStyle = alert` in Info.plist is set, but not confirmed to work with
  UserNotifications. The menu shows a tip when the style is "banner".
- No time-sensitive notifications: they need an entitlement with a provisioning profile.

### Tooling
- XcodeBuildMCP 2.x exposes only simulator tools by default; `.mcp.json` sets
  `XCODEBUILDMCP_ENABLED_WORKFLOWS=macos,project-discovery,logging,utilities`.
- The project uses Swift 6 with `SWIFT_DEFAULT_ACTOR_ISOLATION = MainActor`: everything runs on the
  main thread unless marked `nonisolated`. Value types used from tests and pure logic are `nonisolated`.

## Step 2: recording (2026-10-14)

### Minimum macOS 26
- `CATapDescription.bundleIDs` and `processRestoreEnabled` exist only since macOS 26. The tap is
  defined by bundle IDs (the app and all its helper processes seen by Core Audio) and keeps
  tapping processes that restart. The current process object IDs are set as well.
- The only Mac running the app has macOS 26, so the deployment target was raised (agreed).

### Audio
- Swift Core Audio API (`AudioHardwareSystem.shared.makeProcessTap`, `makeAggregateDevice`,
  available since macOS 15) instead of the C calls; the IOProc is still the C block API.
- Private aggregate device: the tap as input, an **output-only** device as clock/main sub-device.
  Found in the first test: with the default output (Arctis headset with a microphone) in the
  aggregate device, coreaudiod asked TCC for `kTCCServiceMicrophone` for our app, the request was
  refused (no usage description) and the IOProc never got data (0 samples). Now the default output
  is used only if it has no input stream, otherwise the built-in speakers. Then TCC asks only for
  `kTCCServiceAudioCapture` ("Nahrávání systémového zvuku"). Integration test
  `AudioTapRecorderTests` taps the test process's own (muted) tone end to end.
- If no audio buffer arrives within 10 s, the menu and a notification report it right away.
  No `tapautostart`: it would delay the start until the first sound and shift the timeline
  against the frames. The device runs continuously, so silence is recorded as silence and
  `offsetSeconds` of frames match positions in audio.m4a.
- Known risk: if the default output device disappears during a meeting (headphones unplugged),
  the aggregate device may stop. Not handled yet; the silence warning would show it.
- Permission: `NSAudioCaptureUsageDescription`; prompt "Nahrávání systémového zvuku" on the first
  device start. There is no API to read the state; a denied tap delivers silence, so the app warns
  after 2 min of digital silence while the app has an active output stream.
- AAC mono 32 kbps at the tap's sample rate (48 kHz) via AVAssetWriter with
  `movieFragmentInterval` 10 s. Unit test: a copy taken in the middle of writing (simulated crash)
  is playable. On the next launch, recordings without `endedAt` are closed (`endReason: recovered`).

### Frames
- `SCScreenshotManager.captureImage` with `SCContentFilter(desktopIndependentWindow:)` every
  `frameIntervalSeconds`, scaled to `frameMaxDimension`.
- Perceptual hash: dHash 17×16 (256 bits). A frame is saved when the content is still
  (≤ 3 % of bits changed since the previous capture) and ≥ `frameChangeThreshold` (8 %) differs
  from the last saved frame. Found in the first test: without the "still" rule a playing video
  produced a frame on almost every capture (26 in 78 s). Camera tiles and video are skipped now;
  a new slide is saved one capture after it appears.
- A uniform image (no gradients) or two failed captures in a row = window not capturable
  (minimized/closed) → one notification; audio keeps recording.

### Calendar
- EventKit full access; the event is chosen at the start of the recording: running now
  (10 min early start, 15 min overrun tolerated), events with attendees first, then closest start.

### Short recordings
- Shorter than `minDurationMinutes` → notification "Zahodit / Ponechat" (also in the menu).
  "Zahodit" moves the folder to the Trash; no answer keeps it.

## Step 2b: microphone (2026-10-14)

- Changed decision (user): the user's microphone is recorded too, as a separate track `mic.m4a`.
  Fixed device by name (`microphoneName`, default "Arctis Nova 7"); muting is done on the headset.
- The microphone device is a sub-device (and the clock) of the same aggregate device as the tap,
  so one IOProc delivers both streams and the files share one timeline. Verified stream layout on
  this Mac (device inspected without starting IO): input streams = [microphone (terminal "micr"),
  tap (terminal 0)]. `AudioStreamLayout` maps streams to buffers by terminal type.
- The Microphone permission is requested at launch. Without it (or without the device) the
  microphone is left out of the aggregate device; otherwise macOS would refuse the whole device.
- The output stream of the headset is part of the aggregate device; the IOProc writes silence to it.

## Step 3: pipeline (2026-10-14)

### Transcription (3a)
- Audio is decoded with macOS `afconvert` to 16 kHz mono and passed to both models as NumPy arrays
  (no file decoding inside the models). ffmpeg is installed only because torchcodec (pyannote) wants it.
- Diarization: `pyannote/speaker-diarization-community-1` (pyannote.audio 4), runs locally (MPS when
  available), telemetry off (`PYANNOTE_METRICS_ENABLED=0`). Uses `exclusive_speaker_diarization`
  (no overlapping turns, meant for transcription). Gated model: HF token from the Keychain
  (service "MeetingAssistant HF token") and accepted model conditions.
- Whisper `mlx-community/whisper-large-v3-turbo` per speaker chunk, so Czech and Slovak speakers
  get their own detected language. Chunks < 3 s take the speaker's (or meeting's) language;
  languages outside cs/sk/en are redone as Czech. Verified with macOS voices: Zuzana → cs,
  Laura → sk, both transcribed exactly. ~1.7 s per short chunk on the M4 after the model is cached.
- mic.m4a: energy-based speech regions (headset mic, digital silence when muted), speaker "USER".
- Cached in the recording folder: diarization.json, transcript.json (+ transcript.txt to read).

### Claude and the note (3b)
- `claude -p --output-format json --json-schema … --no-session-persistence`, prompt on stdin,
  ANTHROPIC_API_KEY removed, Bash/Edit/Write/Web disallowed; the answer is in `structured_output`.
- Two calls: clean (speaker names from calendar + content, term corrections, hallucinations to
  drop; no tools) and summary (note content; Read tool to look at frames). Cached in cleaned.json
  and summary.json. One retry per call; on failure the note has the transcript only and status
  `needs_summary`, replaced by the full note on a re-run.
- Verified end to end with real Whisper + Claude (fake diarization): names, the user's task with
  its deadline, open questions marked as unanswered, nothing invented. 26 s for a short meeting.

### App integration (3c)
- After a recording (or "Ponechat" for a short one) the app writes status.json `queued` and runs
  `/usr/sbin/taskpolicy -b <uv> run --project <pipelinePath> meeting-pipeline <folder>`, one
  recording at a time; output goes to pipeline.log in the recording folder.
- GUI apps do not get the shell PATH: `uvPath` and `pipelinePath` are in config.json, PATH gets
  ~/.local/bin and /opt/homebrew/bin (claude, ffmpeg).
- At launch: queued, interrupted and needs_summary recordings are resumed; recordings without
  status.json (made before step 3) are left alone; failed ones are retried from the menu.
- On quit the pipeline is terminated (it is idempotent and continues on the next launch).
- After `done`, frames not chosen for the note go to the Trash.

## Step 4: GUI (2026-10-14)

- The app is called **Meeting Buddy** (MeetingBuddy.app); bundle ID, data folder, logs and the Swift
  module keep MeetingAssistant, so permissions and data carried over. Icon: a ghost with headphones
  quietly listening, drawn in code (GhostDrawing) for the app icon and the menu bar.
- Window: `Window` scene with `defaultLaunchBehavior(.suppressed)`, opened from the menu; while
  open the app switches to `.regular` activation policy (Dock, ⌘Tab), back to `.accessory` on close.
- Vocabulary, modeled on custom vocabularies of speech-to-text services (AWS Transcribe table,
  AssemblyAI keyterms / custom spelling, OpenAI Whisper prompting guide):
  - `inPrompt` = keyterm boosting via Whisper's `initial_prompt`, as a Czech glossary sentence
    (Whisper imitates the prompt's style, ignores instructions, keeps the last 224 tokens; the
    pipeline uses ≤ 200, counted with Whisper's tokenizer; the GUI estimates 2.3 chars/token).
  - `aliases` + `autoReplace` = custom spelling: whole-word, case-insensitive replacement right
    after transcription; off for aliases that are also common words.
  - `description` = context for the Claude cleanup only.
  - Review queue: the Claude cleanup proposes unknown terms (`vocabulary-suggestions.json`);
    Přijmout / Upravit / Zamítnout; rejected terms never come back.
  - CSV import/export: semicolon-separated (Czech Excel), UTF-8 with BOM, Czech or English headers.
  - Occurrences in transcripts of the last 30 days, to prune unused terms.
- Přehled: "Zpracovat znovu" continues, "Přepsat znovu od začátku" runs the pipeline with
  `--force` (clears diarization, transcript, cleaned and summary caches).
- Úložiště: old audio and whole recordings go to the Trash after a confirmation; notes older than
  N months move to Meetings/Archiv/YYYY/MM with their attachments (links keep working).
- Text retention (security research H6): the app only trashes audio, so the transcript,
  cleaned transcript, summary, diarization, meta.json and frames stayed forever (and in the
  Trash). `meeting-pipeline-purge --older-than N [--yes]` (pipeline/retention.py) deletes old
  recording folders for good, skipping folders being processed or still holding audio; without
  `--yes` it only lists. Next step, not done yet: a "Trvale smazat přepisy starší než N dní"
  action in Úložiště that shows the list (the command's output), asks for confirmation and runs
  the command with `--yes`, plus a `textRetentionDays` setting. Kept out of the app for now:
  it needs a new setting, a confirmation dialog and a Swift test, more than a small change.
- Start at login: `SMAppService.mainApp` with the "requires approval" state handled.
- The HF token can be replaced from Nastavení (stored with the `security` tool, like the pipeline
  reads it).

## Pipeline hardening (2026-10-29)

Based on a read-only audit of the Python pipeline (12 findings). The new settings
(`transcriptLanguages`, `whisperModel`, `claudeModel`, `pipelineThreads`, `notesFolder`,
`noteIncludeTranscript`, `appendTasksToList`, `debugLogging`) are read by `Config` and wired
through `stages.default_components(config)`.

- Heartbeat: `StatusReporter` rewrites status.json with the last state every 60 s from a daemon
  thread while a stage runs, so the app's 30-minute watchdog only kills runs that are really
  stuck (diarization of a 2-hour meeting, the first model download and one Claude call all report
  nothing for longer). It is a context manager: the thread stops before the final status is
  written, so a late heartbeat can never overwrite `done` or `failed`.
- SIGTERM (the app quits or deletes the recording): a handler terminates a running `claude`
  child (tracked with `Popen`) and raises `SystemExit(143)`. No final status is written on
  purpose: the folder stays in progress and the app resumes it at the next launch, reusing the
  finished stages from their caches. Python signal handlers run between bytecodes, so a SIGTERM
  inside a long native call (one diarization batch) takes effect when the call returns.
- Any other exception ends as `failed` with `Type: message` and a traceback in pipeline.log,
  instead of a run that looks stuck at `transcribing`. Model inference errors are `ModelError`.
- Cache files (diarization.json, transcript.json, cleaned.json, summary.json, note.json), the
  note, `Moje úkoly.md` and vocabulary-suggestions.json are written atomically (temporary file +
  rename, `files.py`); a damaged cache is logged and rebuilt. cleaned.json stores `userName` and
  a hash of the vocabulary: when either changes, the cleanup and the summary built on it are
  redone on the next run.
- The note is written with `status: processing` and flipped to `done` / `needs_summary` only
  after status.json is final. A run stopped in between leaves a note that the next run replaces
  (the same rule as `needs_summary`) instead of a second copy "(2).md". The task list dedupes on
  task text + meeting (note name without the "(n)" suffix), ticked off or not.
- When only the summary call fails, the cleaned lines (names, corrections) are kept for the
  `needs_summary` note. Only frames that exist on disk are offered to Claude and copied: after
  `done` the app trashes the unselected ones without rewriting meta.json.
- Claude calls: only an allowlist of environment variables is passed (HOME, USER, PATH, locale,
  TMPDIR), so no `ANTHROPIC_*` / `CLAUDE_CODE_*` or other tokens; tools are an allowlist
  (`--tools`: none for the cleanup, Read for the summary) confined to the recording folder
  (`--restricted`), `--strict-mcp-config` keeps the user's MCP servers from starting for each call
  and `--model` comes from `claudeModel`. Answers are checked: a name for the label USER or a blank
  name is ignored, a non-object JSON answer counts as a failed attempt.
- vocabulary-suggestions.json: the read-modify-write runs under an advisory `flock` on
  `vocabulary-suggestions.json.lock`, so a pipeline started by hand cannot race the app's run.
  The Swift app does not take the lock; it only ever sees whole files (atomic writes).

## Public repository (2026-10-14)

- Sources are public under MIT; the app is shared only as a build from source (the release zips are
  signed with the author's self-signed identity and not notarized).
- No GitHub Actions and no self-hosted runner: on a public repository a fork pull request could
  run code on the Mac. Releases are made locally with `scripts/release.sh`; the signing key never
  goes to GitHub Secrets.
- Neutral defaults instead of the author's values; empty fields are resolved at runtime:
  - `userName` → first word of the macOS account's full name (`NSFullUserName`, `id -F` in Python),
  - `microphoneName` → the system default input; `recordMicrophone` turns the track off,
  - `uvPath` → `~/.local/bin`, `~/.cargo/bin`, `/opt/homebrew/bin`, `/usr/local/bin`,
  - `pipelinePath` → `MBPipelinePath` in Info.plist = `$(SRCROOT)/../pipeline` of the build.
  An existing `config.json` keeps its explicit values.
- History rewritten to the GitHub noreply e-mail before publishing.

## Revamp: core fixes (2026-10-29)

### A declined meeting must not hide the next one
- An unanswered or declined session used to live until its end timers fired; the next call only
  refreshed them, so it was never offered. Now `MeetingDetector.isNewMeeting` closes such a
  session (`closed`, reason `primaryGone`: its own primary signal went away first) and lets
  `detectNewMeeting` run again:
  - Google Meet: another Meet window (ID or title) is the meeting window for `confirmSeconds`.
    The new meeting is a stable candidate by then and is detected in the same poll. A short look
    at another Meet tab does not count. Known limit: a tab opened early for the next meeting and
    then left again (both longer than `confirmSeconds`) asks about the declined meeting once more.
  - Teams, Discord: window titles do not identify a call (chats and pop-outs open windows too),
    so the audio decides: missing for `newMeetingGapSeconds` (15 s) and back, or missing at all
    and a window newer than the session's exists (a new call window). A new window with
    uninterrupted audio is not a new meeting. The candidate timer restarted during the gap, so the
    new call is confirmed like any other.
  - `EndReason` got no new case because `NotificationManager` switches over it exhaustively.

### Audio stream layout (`AudioStreamLayout`)
- Streams are told apart by terminal type: a tap has none (0), a microphone reports "micr" or
  another type. When more than one stream reports 0 (virtual devices, some USB microphones), the
  tap is the one with the tap's format (mono at the tap's sample rate); when that is not unique
  either, the microphone is refused (`Mikrofon nejde rozlišit od zvuku meetingu…`) and the
  aggregate device is rebuilt without it, so audio.m4a is always right.
- mic.m4a is always mono (at 32 kbps one clean channel beats two thin ones): a non-interleaved
  multi-channel microphone contributes channel 0 (its first buffer), an interleaved one is
  averaged into a preallocated scratch buffer on the audio queue (no allocation in the IOProc).
- Dropped IOProc buffers are counted (`Stats.droppedBuffers`, first one logged). After the
  first minute `RecordingController.audioWarning` reports more than 1 % of them (gaps in the files).

### Stopping the pipeline
- `taskpolicy` execs `uv`; `uv` runs Python as a child. SIGTERM to `uv` alone need not reach
  Python. `ProcessTree.terminate` signals the children first (libproc `proc_listchildpids`, the
  same list as `pgrep -P`, without starting a process), then the parent, and sends SIGKILL to
  survivors after 5 s. On quit the fallback only runs while the app is still alive; the recording
  is resumed on the next launch anyway.

### Vocabulary
- `VocabularyStore.upsert` merges a new entry into an existing one with the same name (any case):
  the id stays, new spelling/category win, aliases are merged, an empty description keeps the old
  one, `inPrompt`/`autoReplace` stay on. Accepting a known suggestion no longer duplicates it.
- Occurrences are counted in a detached task (files read off the main thread); the result of an
  older refresh still running is dropped.

## Revamp: UI and settings (2026-10-29)

- Menu bar: `MenuBarExtra` with `.menuBarExtraStyle(.window)` shows a SwiftUI panel (340 pt) instead of a
  native menu. Keyboard shortcuts (⌘, and ⌘Q) work while the panel is key. The panel re-renders on every
  poll, so its views only read model state (no file system work in `body`).
- Windows are opened from the model (`AppModel+Windows`): the menu bar label view exists for the whole life
  of the app, so it registers SwiftUI's `openWindow` / `openSettings` actions in `onAppear` and the model
  stores them as closures. Any window root calls `windowAppeared()` / `windowDisappeared()`: while a
  window is open the app is `.regular` (Dock icon, ⌘Tab), otherwise `.accessory`.
- Settings: a `Settings` scene with a `TabView` (7 tabs). No Save button: every control writes through
  `AppModel.updateConfig`, which sanitises, writes config.json atomically and applies the change (detector
  settings, pipeline, notification preferences, verbose logging, microphone permission request).
  Text fields commit on Return or focus loss, so clamping does not fight typing.
- The Meet browser is configurable: `SourceBundleIDs` is captured into every `SystemSnapshot` and the
  session stores its `appBundleID`, so detector, recorder and tests agree on the bundle IDs. Only
  Chromium browsers are offered (their audio comes from `<bundleID>.helper`); Safari and Firefox play
  audio from processes with unrelated bundle IDs.
- Pipeline gate: `PipelineRunner.gate` returns why the queue must wait (recording in progress when
  `pauseProcessingWhileRecording`, Mac in use when `idleBeforeProcessingMinutes` > 0, measured with
  `CGEventSource.secondsSinceLastEventType(.combinedSessionState, kCGAnyInputEventType)`); the queue is
  retried on every poll.
- Health checklist (`AppModel.healthItems`): permissions, vault, Hugging Face token, `claude`, `uv` and
  the pipeline folder, login item. Tool and token checks run off the main thread (`EnvironmentStatus`)
  and are refreshed when a window opens or paths change, not on every poll. A permission that was never
  asked for gets "Povolit…" (the system prompt); a denied one opens System Settings.
- `#Preview` blocks exist for the panel, Přehled, Nahrávky and Nastavení; they use a plain `AppModel()`
  (nothing is started) and read the real Application Support folder, which is handy for layout checks
  with Xcode's preview canvas or the Xcode MCP `RenderPreview` tool.
