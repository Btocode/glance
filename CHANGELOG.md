# Changelog

All notable changes to Glance are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and Glance uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html) (0.x: anything may still change).

Releases before 0.4.0 were not tagged; their sections summarise the main branch at that point.
The grammar engine `glance_core` is versioned and released on its own (`core-v*` tags).

## [Unreleased]

## [0.6.4] - 2026-12-03

### Added
- `GLANCE_GRAMMAR_SLEEP_MIN` (environment, as `GLANCE_GRAMMAR`): overrides
  `[general] grammar_sleep_min`, e.g. 0 to keep the grammar checker running from the start.

### Changed
- glance-capture is lighter (about 20 MB less): on X11 it follows the active window through
  the window manager's own properties instead of Wnck and GDK, and it no longer loads the
  config writer it never uses.
- With `checker = "ai"` (the default) and an AI that answers, the local grammar checker
  is not run at all, since its findings would only be hidden behind the AI's: its process
  is not even started (about 165 MB) until it is needed: no AI, an AI that gave no
  corrected text, Fix grammar, the editor. It starts on that first use (~0.7 s).
- Glance Shot reads text in a short-lived process: the OCR models and buffers (55 MB on
  the first read, more after each) no longer stay in glanced. About 70 ms more per read.

### Fixed
- The end-to-end tests for Fix all and its undo check the field first (since 0.5 a field
  is checked when asked) and use a sentence whose fix is safe.

## [0.6.3] - 2026-12-02

### Added
- `[general] grammar_sleep_min` (default 5): minutes without a check before the local
  grammar checker is stopped to give its memory back; 0 keeps it running inside Glance.
  `glance status` shows `grammar_asleep`.

### Changed
- Lighter on memory: the local grammar checker runs as its own process (harper-ls) and is
  stopped after 5 minutes without a check (`[general] grammar_sleep_min`, 0 keeps it in
  Glance's process as before): about 170 MB back while you are not writing; the next check
  starts it again in about 0.7 s, off the main loop. `glance status` says `grammar_asleep`.
- One spare AI process per focused field instead of two: the check's. A rewrite's spare
  starts once you ask for a rewrite (so the next tone is quick), and spares stop after 2
  idle minutes instead of 10. Each spare holds about 195 MB.
- Fewer wake-ups (battery): glanced looks at its child processes once a second instead of
  ten times (a crash of glance-capture is still seen at once), and its stall watch beats
  twice a second.

## [0.6.2] - 2026-12-02

The first release with these changes: v0.6.1 was tagged but its build failed, so it was
never published.

### Added
- glanced logs `main_loop_stall` (where, as code locations) when something blocks its main
  loop for over half a second, so a late reaction can be traced.

### Changed
- While a check waits for the AI, the strip shows one Glance mark, breathing, beside
  "Checking with Claude…" (a second, smaller mark used to appear there and go away).
- Copy shows that it copied: the answer panel's Copy (with a copy icon now) turns into
  "✓ Copied" on a soft green for a moment, then the panel closes (it closed at once before,
  so nothing seemed to happen). Glance Shot's Copy and Copy text say "✓ Copied" too
  (instead of an "Image copied to the clipboard" line), and its card stays open.

### Fixed
- After you deselect text (a click or touchpad tap that moves the pointer a little), the
  selection mark no longer comes back: Chromium and Electron apps announce a selection again
  on that release, and a quick short jiggle is now taken as a click, not a drag.
- A click anywhere outside Glance closes the answer panel of a selection action (Explain,
  Translate…), as it already hid the mark and the bar; clicks on the panel or its follow-up
  entry do not. Why the mark hid is logged (the reason only).
- The selection mark no longer shows up after a mere click (some apps take the selection
  on a click, e.g. an address bar selecting all of itself) or a double-clicked single word
  on X11: it needs text dragged over, or a triple-clicked line. A double-click counts as one
  word, so `[selection] min_words = 1` (Settings ▸ Features ▸ Smallest selection) brings it
  back. Only the mouse gesture decides; nothing is read. `glance doctor --last` says
  "that was a click, not a selection".

## [0.6.0] - 2026-11-30

### Added
- Tell Glance: press Super+Alt+T (⌃⌥T on macOS) and type what you want ("formal",
  "shorter", "translate to Spanish", "explain", "fix grammar", "reply politely declining",
  or any instruction). It acts on the selected text, or on the field you are typing in;
  suggestion chips under the entry show what you can ask.
- Formal and Diplomatic tones: in the icon's toolbar, the Glance Assistant, the selection
  bar's ⋯ row and `glance rewrite --tone`. The Super+Alt+1-4 tones are unchanged.
- Your voice: a short note on how you write (Settings ▸ AI ▸ Your writing, or
  `glance voice set …`); every tone rewrite and drafted reply follows it. Glance never
  learns it from what you type.
- Saved tones: after "Rewrite as…", "Save as a tone" keeps the instruction under a short
  name. It shows after the built-in tones in the Glance Assistant, on the icon toolbar and
  in the selection bar's ⋯ row. Remove it in Settings or with `glance tones delete NAME`.
- Selection bar ⋯ ▸ Reply…: drafts a reply to the selected message, with an optional hint
  of what to say.
- Local AI: `glance backend use local` (or `ollama`) runs Glance on a model on your own
  computer through Ollama or LM Studio, with no key; your text never leaves the machine.
  It picks one of your installed models (`glance backend model local <name>` to choose);
  Glance Shot images go to it only if the model can read them. See docs/local-ai.md.
- Other languages: text in Spanish, French, German, Portuguese, Italian, Dutch, Bangla,
  Hindi, Arabic, Urdu, Russian, Chinese, Japanese, Korean and more is detected locally and
  checked by the AI in its own language (never translated), instead of being marked up by
  the English-only local checker. Without an AI, Glance says so. `[general]
  check_languages = "english"` (Settings ▸ Other languages) checks everything as English.
- `glance doctor --last [--json]` explains why the typing icon or the selection mark did
  not show up in the app you just used (keyboard selection, terminal, private field,
  paused, no AI, an app hiding its text fields…) and what to do about it. Reason codes
  only, never any text.
- A welcome tour on the first start (a notification on GNOME Wayland); the tray's
  "How to use Glance…" opens it again, with the keyboard shortcuts.
- `glance start` starts Glance again after Quit in the tray (systemd user unit on Linux, the
  login agent on macOS) and waits until it answers.
- Glance Shot ▸ Translate ▸ Other…: the language is typed in the card, not in a window of
  its own.
- One Glance window beside a field at a time: right-clicking the icon closes the suggestion
  strip or panel before its toolbar opens, and a suggestion that comes up closes the toolbar.
- Glance Shot ▸ Mark: draw on a shot (pen, box, arrow, highlighter, undo) before it is
  copied, saved or sent to the AI.
- Glance Shot ▸ Text ▸ Exact text (AI): the image read word for word by a vision AI, on
  that click (the local reading stays the instant, private one).
- Translate offers the popular languages as one-click choices (and Other…), in Glance Shot
  and in the selection bar's Translate to….

### Changed
- Glance Shot starts as a slim floating toolbar beside the region, like the selection bar;
  it grows into the card under that toolbar only when there is something to show, and the
  toolbar never moves. Ask is typed in the card itself instead of a window of its own.
- The selection bar is shorter: Explain, Summarize, Translate, Copy and ⋯ (Translate to…,
  Reply…, tones). Fix grammar and Rewrite… are gone from it (Super+Alt+A still rewrites).

### Fixed
- On GNOME, a Super+<one key> shortcut (Super+S) is refused with a clear reason: GNOME opens
  the Activities overview when Super is let go, over the picker. Use Super+Alt+…, or a GNOME
  custom shortcut that runs `glance shot`.
- The selection mark never showed in Chrome, Slack or Discord on X11: the mouse button's
  release went unreported while the app held the pointer (Glance now asks for XInput 2.2
  and checks the button's state itself).
- Selection actions never appeared in Chrome, Electron apps and Firefox on X11: their
  selection is owned by a hidden helper window the privacy gate could not tie to the app.

## [0.5.0] - 2026-11-27

### Added
- Settings ▸ General ▸ Checked by: "AI (fast model)" (default) or "Local + AI"
  (`[general] checker`).
- Glance Shot outlines the captured region while its card is up.

### Changed
- The check is the AI's (`[general] checker = "ai"`, the new default): with an AI connected
  the strip shows the loader until the fast model answers, and the local checker's findings
  show only when no AI answers. `checker = "local"` (Settings ▸ General ▸ Checked by) keeps
  the old local-first behaviour.
- Glance Shot is one card beside the captured region, which stays outlined: Copy image and
  Save in its header, then Text · Explain · Translate · Ask… as tabs, and the result in the
  same card. Nothing closes and reopens elsewhere; going back to a tab shows its result
  again without asking again. Explain without a vision AI explains the text read locally.
- Selection actions' answer (Explain, Translate…) opens under the selected line instead of
  over it, and stays in place for follow-ups.
- The status icon's toolbar opens on right-click only, not on hover.

### Fixed
- A dark band around Glance's floating windows on X11: their shadow was larger than the room
  left for it and was cut off at the window's edge.

## [0.4.0] - 2026-11-27

The first tagged release.

### Added
- A Settings window (tray → Settings…, or `glance settings`): check mode, correction
  strength, features, AI choice, API key, monthly cost limit, shortcuts (click to change,
  with conflict checks), per-app on/off, privacy and About.
- Correction strength: `[general] correction = "minimal"` (default, never rewords) or
  `"fluent"` (also fixes awkward grammar with a small rephrase).
- An accuracy test bank (362 cases) and `scripts/eval-accuracy.py`; local-only accuracy is
  checked in CI.
- The icon toolbar: hover or right-click the Glance icon for Check, tones, Rewrite and ⋯.
- Versions: `glance --version`; the version is shown by `glance doctor`, `glance status` and
  the tray menu.
- Releases: each `v*` tag builds Glance's wheel and source archive and publishes them on
  GitHub Releases with SHA-256 sums and these notes.
- `glance update` installs the latest release; `glance update --main` follows the main
  branch. The update check compares against the latest release ("Glance 0.4.0 → 0.5.0").
- The installer takes `--ref latest|main|vX.Y.Z` (or `GLANCE_REF`). The default, `latest`,
  installs the newest release, or the main branch while none exists.
- `glance setup` (and `glance setup --undo`): the per-user part of an install, for Glance
  installed from a package.
- Packaging recipes for the AUR (`glance-writing-assistant`), Homebrew (`Btocode/glance`
  tap) and a `.deb` that installs into `/opt/glance`.
- `glance report`: a diagnostics file to attach to an issue. It holds versions, the system,
  doctor results, AI sign-in states, feature switches, the redacted config and a filtered log
  tail. It never holds typed text, the clipboard, window titles, URLs, keys or user names.
- A demo GIF in the README.

### Changed
- AI checks answer in about 1.5 s instead of about 6 s (low-effort model calls, a ready
  claude process, streamed results). The corrected text fills in as it arrives.
- Better corrections: AI exact matches on the test bank 87% → 98%, no false corrections of
  correct, protected or Banglish text; local fixes stay where the AI left the text unchanged.
- The local checker leaves style suggestions, chat words, British spellings and code alone.
- Glance Shot can capture any region of the screen; nothing is off limits.

## [0.3.0] - 2026-11-26

### Added
- Shortcut mode: check the focused field on Super+Alt+G (⌃⌥G on macOS), with a hover menu
  and conflict-free default shortcuts.
- Selection actions: a mark beside selected text with Explain, Summarize, Translate (and
  Translate to…), Fix grammar, Rewrite…, Reply… and Copy, on X11, GNOME Wayland and macOS.
- Glance Shot (Super+Alt+C / ⌃⌥C): pick a screen region, read its text with local OCR, copy,
  save, or ask the AI about it. An image goes to a vision AI only on Explain or Ask, after a
  one-time notice.
- `glance features` and a tray Features submenu: one switch per feature, applied live.

### Changed
- A new look on every desktop: slate and emerald, light and dark. Tones are picked with a
  click (or 1–4) and applied with Apply. The logo is the loader.
- The status icon's toolbar replaces its vertical hover menu.
- An explicit check asks the AI first, and its analysis no longer times out.
- glanced quits within 3 s, never holds a logout and never leaves a key held down.
- First run on macOS asks for Accessibility itself, and an AI is chosen automatically.
- The installer gives up on a stalled download instead of hanging.

## [0.2.0] - 2026-11-26

### Added
- GNOME on Wayland (GNOME Shell 46–50) through Glance's own shell extension: overlay,
  hotkeys, typing and clipboard.
- macOS 13 and later: Accessibility capture, AppKit overlay, menu-bar icon, Keychain and a
  LaunchAgent; `install.sh` hands off to a macOS installer.
- `glance update` and a daily update check with a tray "Update now" item.
- `glance usage` and a tray submenu: AI calls, tokens and cost, with a monthly cost limit.
- The in-process grammar engine (glance_core: Harper in Rust) with pinned prebuilt wheels;
  harper-ls remains the fallback. Secret detection runs there too.
- Python 3.14 support.
- Brand: logo, app icons and tray icon.

### Changed
- The suggestion strip: the default sentence only corrects, every change is highlighted and
  counted, and suggestions cover the whole text. `[ai] max_words` caps what the AI reads.
- The status icon sits by the field and the strip opens on click (`[ui] suggestions`).
- The overlay appears only beside an editable field; setup never opens by itself.
- AI command-line tools are found where the login shell would find them.

## [0.1.0] - 2026-11-26

The first public version, for Linux on X11.

### Added
- Grammar and spelling checks as you type in any app, with harper-ls running locally.
- An inline suggestion strip with tone rewrites (friendlier, more direct, shorter,
  professional), a streamed preview, and an in-place apply that one Ctrl+Z undoes.
- Autocomplete as ghost text, accepted with Tab or one word at a time.
- Select-anything rewrite and the Ctrl+G edit window for Claude Code (an opt-in `claude`
  wrapper; `$EDITOR` is never changed).
- AI backends: the Claude, Codex, Gemini and OpenCode command-line tools, or an API key kept
  in the system keyring. The fastest, cheapest model is chosen per backend.
- Privacy: a capture gate for password fields, terminals and denied apps; secrets are
  redacted before any text reaches an AI; logs never hold text.
- `glance doctor` (with `--fix` and `--undo`), `glance status`, `pause`/`resume`, `backend`,
  `rewrite` and `profile`.
- An installer and uninstaller that record and reverse exactly what they change, and a
  systemd user unit.
- MIT licence, contributing guide, code of conduct and security policy.

[Unreleased]: https://github.com/Btocode/glance/compare/v0.6.4...HEAD
[0.6.4]: https://github.com/Btocode/glance/releases/tag/v0.6.4
[0.6.3]: https://github.com/Btocode/glance/releases/tag/v0.6.3
[0.6.2]: https://github.com/Btocode/glance/releases/tag/v0.6.2
[0.6.0]: https://github.com/Btocode/glance/releases/tag/v0.6.0
[0.5.0]: https://github.com/Btocode/glance/releases/tag/v0.5.0
[0.4.0]: https://github.com/Btocode/glance/releases/tag/v0.4.0
[0.3.0]: https://github.com/Btocode/glance/commit/597c07d
[0.2.0]: https://github.com/Btocode/glance/commit/68f756f
[0.1.0]: https://github.com/Btocode/glance/commit/27fab6d
