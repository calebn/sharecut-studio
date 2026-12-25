---
name: podcast-setup
description: >-
  Onboard a new machine or contributor to Podcast MCP. Use when setting up the
  repo, installing FFmpeg, registering MCP, or verifying podcast doctor passes.
---

# Podcast MCP setup

## Prerequisites

- Python 3.11+
- Matching FFmpeg and FFprobe 9.0.2 or later 9.x from a supported system package,
  or acquire the pinned prebuilt pair with `python scripts/ffmpeg_payload.py --output <directory>` (a source checkout needs `PODCAST_OWNER_CDN_BASE`, `--cdn-base` or `--archive`; see docs/setup.md) and set the existing executable overrides
- After explicit overrides and a declared bundle, source discovery prefers the
  native Homebrew keg on macOS. See the tested release policy in [docs/setup.md](../../../docs/setup.md#ffmpeg-version-and-pair-policy).
- [uv](https://github.com/astral-sh/uv) (recommended — `pip install uv` if not already on PATH)
- Node.js 24+ only if building the Sharecut Studio viewer (`gui/web`)

## Steps

1. From the repo root:

```bash
./install.sh
# Optional smaller model: ./install.sh --whisper-model small.en
source .venv/bin/activate   # or: uv run …
```

`./install.sh` runs `uv sync --extra dev --extra gui --extra relay --extra prosody`
(or the same extras via pip without `uv`). Details:
[docs/setup.md](../../../docs/setup.md#full-local-install).

For a **maximal** install (every extra):

```bash
uv sync --all-extras
source .venv/bin/activate
podcast bootstrap
podcast doctor
```

See [docs/setup.md § Maximal install](../../../docs/setup.md#maximal-install-all-extras) and the README.

2. Verify:

```bash
podcast doctor
make test
```

CI and local pytest enforce **95% minimum coverage** (see `docs/testing.md`).

2b. Acquire the pinned FFmpeg pair.

The production catalog pins hosted archives for all supported desktop targets.
Offline validation uses `--catalog <path> --archive <path>` with the same importer.
Sidecar tooling forwards `PODCAST_FFMPEG_CATALOG` and `PODCAST_FFMPEG_ARCHIVE`.

```bash
# needs PODCAST_OWNER_CDN_BASE, --cdn-base or --archive (see docs/setup.md)
python scripts/ffmpeg_payload.py --output /absolute/path/sharecut-ffmpeg
export PODCAST_MCP_FFMPEG=/absolute/path/sharecut-ffmpeg/bin/ffmpeg
export PODCAST_MCP_FFPROBE=/absolute/path/sharecut-ffmpeg/bin/ffprobe
```

See [docs/setup.md](../../../docs/setup.md#optional-downloads-and-extras) for
pip extras, bootstrap components, and npm.
Pair selection reuses successful validation only while effective selectors and
candidate binaries remain unchanged within the process; failed admission is
not cached. See [the FFmpeg pair policy](../../../docs/setup.md#ffmpeg-version-and-pair-policy).
Explicit health checks rerun bounded version probes even when admission is cached.

3. MCP and agent config: clients load [.agents/mcp.json](../../mcp.json),
[rules/engineering-standards.md](../../rules/engineering-standards.md),
[Poteto Git policy](../sharecut-poteto/references/git-workflow.md), and [skills](../../skills/)
from this repo. Use the venv’s `podcast-mcp` if the IDE does not see `.venv/bin`.
Reload MCP after install if your IDE was already open.

4. Optional global skills:

```bash
podcast setup --global-skills
```

5. Optional Sharecut Studio UI:

```bash
cd gui/web && npm ci && npm run build && cd ../..
podcast gui --project /path/to/episode.sharecut
```

On first open of the host home screen (no project), Sharecut Studio checks audio
tools and can download Whisper via the Setup card on Home (`/api/bootstrap/*`) — same as
`podcast bootstrap`, without a terminal. Default speech model is **large-v3-turbo**;
the Models sheet (and `./install.sh --whisper-model` / `podcast setup --whisper-model`)
can pick a smaller size.

Optional native window: see `gui/desktop/` and `docs/desktop-packaging.md`.

6. Create a first episode workspace:

```bash
podcast episode init --dir /path/to/my_episode
podcast track add --project /path/to/my_episode/episode.sharecut \
  --id host --file /path/to/host.wav --role dialogue --speaker Host
```

## Optional downloads

| Kind | What | Required for core CLI? |
|------|------|------------------------|
| FFmpeg pair | Matching FFmpeg/FFprobe 9.0.2 or later 9.x | Source installs; desktop includes exact 9.0.2 |
| `bootstrap` whisper / rnnoise (a bare `podcast bootstrap` installs both plus word-aligner and speaker-ecapa, and video-faces when video is on; `podcast setup` prints each model as ready or missing with its fix command) | Model cache (`large-v3-turbo` default) | Whisper required before pipeline/transcribe Run (no silent download); catalog Whisper sizes are pinned by revision + per-file sha256; a mismatch fails closed (`podcast doctor` `[fail]`, also for a rnnoise or speaker-ecapa pin mismatch); re-download with `podcast bootstrap --component whisper --whisper-model <id> --upgrade` (a plain bootstrap or Studio **Download** also re-fetches it) |
| `bootstrap` word-aligner | Forced-aligner ONNX snapshot (recommended: a bare bootstrap or by name; English). Once downloaded, forced alignment is **on by default** (`transcribe.forced_alignment.enabled` unset, #780); without it unset remains unavailable and an explicit `true` fails the run with this command. Studio lets a person turn off that blocked saved request; word times remain Whisper's. A sha256 mismatch in any snapshot file (`vocab.json`, configs, ONNX) fails closed (keeps Whisper's times) — re-download with `--upgrade`, or **Update** in the Word timing row’s **More** menu in Studio’s Models sheet; `podcast doctor` reports `[fail]` | No |
| npm `gui/web` | `node_modules` + `dist` | No — only for Sharecut Studio HTML UI |

## Code standards

When changing this repository’s Python code, follow [AGENTS.md](../../../AGENTS.md),
[rules/engineering-standards.md](../../rules/engineering-standards.md), and
[Poteto Git policy](../sharecut-poteto/references/git-workflow.md) (SOLID/DRY, tests with every
change, feature branch → PR → the base branch (`config/branches.json`), keep README/docs/skills in sync,
`make test` ≥95% coverage).

## Agent skills (natural language)

After MCP is connected, these skills guide LLM clients:

- `podcast-edit-natural-language` — transcript search, cuts (the host approves by default), preview
- `podcast-timeline-comments` — review comments + action items (MCP/CLI work queue)
- `podcast-open-gui` — start the DAW viewer via `open_gui_tool`
- `podcast-social-clips` — propose/export short clips (audio, or video when there are cameras)
- `podcast-tighten-dialogue`, `podcast-pipeline-run`, `podcast-history`, etc.

`PODCAST_ACTOR` sets who a CLI command runs as: `host` (the default, a person at the terminal), `agent` or `agent:<name>`. Set `agent:<name>` for a coding agent that drives the CLI. Only some of its CLI edits are held: a held one waits for the host to approve by default, or applies at once when the host lets assistants apply directly (`Held for host review:` is a success, exit 0), and is credited `agent:<name>`. Writers that are not held yet apply at once even with `PODCAST_ACTOR=agent`, including the gate stamps (`transcript refine-done`/`refine-waive`, `align done`/`waive`), the speaker writers (`speaker gate-track --apply`, `speaker attribute --apply`, `speaker split --apply`, `speaker move-lane-span`, `speaker set-speaker-count`), `edit debleed`, `edit set-debleed`, `transcript context set`, `transcript glossary add`/`remove`, `episode add-track` and `episode mark-streams-current`, so an agent edits through the MCP tools. Commands that edit nothing, such as `podcast doctor`, still run. The MCP server always runs as the host agent.

See `docs/nl-editing.md`, `docs/timeline-comments.md`, `docs/inaudible-cuts.md`, and `docs/social-clips.md`.

## Defaults

Pipeline thresholds live in `.agents/defaults/pipeline.yaml`. Skills reference those values; change them to tune behavior repo-wide.

CI and sidecar builds acquire the same catalog-pinned prebuilt pair. Consumers
verify archive and manifest digests before extraction or execution. Sources,
notices and rebuild materials remain inside the admitted archive. Compilation
belongs only to producing a new dependency release when its inputs change.

## Troubleshooting

See `docs/setup.md`. If `podcast` is not found, activate `.venv` or use `uv run`.
If transcription fails, confirm `faster-whisper` is installed and the cache dir is
writable (`~/.cache/podcast_mcp`). For bug reports, `podcast doctor --bundle`
(or Home → ShareCut app menu → Help → Report a problem → Export) writes a sanitized zip — nothing is uploaded.
