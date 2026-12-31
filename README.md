# Prose Voice

A focused, local macOS alternative for hearing Claude Code's completed answers. It skips common code and command forms and reads remaining prose with the built-in `say` command. It is not the first speech plugin, and its filter is heuristic, not a guarantee. No model downloads, API keys, or Python packages are needed.

## Install

Requires macOS, Python 3.9+ and Claude Code with plugin support. In Claude Code, run:

```text
/plugin marketplace add Chhavi07-arch/prose-voice
/plugin install prose-voice@prose-voice-local
```

Restart Claude Code. Narration is enabled by default. Alternatively launch a temporary session with `claude --plugin-dir /absolute/path/to/prose-voice`. To uninstall use `/plugin uninstall prose-voice@prose-voice-local` and optionally `/plugin marketplace remove prose-voice-local`. Restart afterward. To remove saved preferences after stopping playback, delete `~/.prose-voice`.

## Controls

For terminal controls, first clone this repository locally. Run these in Terminal, replacing the path with the cloned project location (not in Claude Code's prompt):

```sh
python3 /absolute/path/to/prose-voice/src/prose_voice.py status
python3 /absolute/path/to/prose-voice/src/prose_voice.py off
python3 /absolute/path/to/prose-voice/src/prose_voice.py on
python3 /absolute/path/to/prose-voice/src/prose_voice.py stop
python3 /absolute/path/to/prose-voice/src/prose_voice.py voices
python3 /absolute/path/to/prose-voice/src/prose_voice.py voice "Samantha"
python3 /absolute/path/to/prose-voice/src/prose_voice.py rate 190
```

`stop` cancels current and queued speech without disabling future answers. `off` also disables future narration. Rates range from 80 to 400 words per minute. The default is Samantha when installed, otherwise the system default voice; voice quality is subjective and depends on installed macOS voices. In System Settings → Accessibility → Spoken Content → System voice → Manage Voices, download a preferred voice, then select its exact name via `voices` and `voice` above. Voice downloads are handled by macOS.

## Controller

For buttons instead of commands, double-click `Prose Voice Controller.command` in the cloned folder (or run `python3 src/controller.py`). A small always-on-top window that follows you across desktop Spaces offers:

- **Stop**: cancel the current and queued speech. **Pause / Resume**: suspend and continue the current sentence mid-way.
- **Narration On / Off**: toggle automatic reading of new answers; Off also stops playback.
- **Speak clipboard**: copy any text, including a paragraph already on screen, and hear it. The same code filter applies, and it works even when narration is Off.
- Voice picker and speed slider, saved immediately. Shortcuts while the window is focused: Space pauses or resumes, Esc stops, ⌘⇧V speaks the clipboard.

The controller talks to the same local state directory as the plugin, so it needs no plugin reload. Pause uses SIGSTOP on the worker's own `say` process only. The same actions are available as `pause`, `resume`, and `speak-clipboard` commands.

## Behavior and privacy

The asynchronous Stop hook reads `last_assistant_message`, not tool output or intermediate commentary. It strips fenced and indented code, inline code, many command lines, URLs, and Markdown formatting. Plain text commands and prose are inherently ambiguous: some code may be spoken or prose omitted. Avoid displaying sensitive text where others can hear it. Speech stays local and text is passed to `say` over stdin, not command-line arguments. Preferences and a local control socket live in `~/.prose-voice`; response text is not written there or intentionally logged. Other plugins and macOS itself have independent privacy behavior.

Playback is serialized: responses wait their turn rather than interrupting one another. Pending response text stays in memory rather than being persisted to the state directory. `stop` cancels current and pending speech; `off` does the same and disables future narration until `on` is used. Neither command kills unrelated `say` processes.

`status` shows the saved enabled, voice, and rate settings and a `last_event` diagnostic, such as `queued`, `playing`, `completed`, or `backend_failed`. It is the most recently recorded event, not a live queue or playback guarantee; concurrent workers may update it. The local `status.json` stores only a fixed event code, not response text, exception messages, or paths. Preferences and text-free queue/control files also remain locally in `~/.prose-voice`.

If there is no audio, check `status`, system volume, `python3 --version`, installed voices, and `/usr/bin/say 'Test'`. Hook errors are intentionally silent. Restart Claude Code to reload the plugin after installation or changes to the installed plugin; controls and saved preferences do not require a restart. Very long responses are capped at 12,000 characters. The plugin targets macOS only.

## Development

Run `python3 -m unittest discover -s tests -v` and `claude plugin validate .`. For a demo, enable the plugin, ask for prose with a fenced code example, and verify only the prose is spoken; record audio or screenshots only with permission. Related projects include [Claude Code Narrator](https://github.com/shreyas-s-rao/claude-code-narrator) and [claude-voice](https://github.com/Null-Phnix/claude-voice). Documentation includes [Claude Code hooks](https://code.claude.com/docs/en/hooks) and [Claude Code plugins](https://code.claude.com/docs/en/plugins); this is a small alternative in an existing ecosystem.
