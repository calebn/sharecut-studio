# Minimal episode example

```bash
# From repo root after install
podcast episode init --dir ./examples/minimal_episode/workspace
# Add your WAV files to workspace/raw/ then (the host runs add-track; a coding agent's
# terminal is refused it while agent review is `required`):
podcast episode add-track --project ./examples/minimal_episode/workspace/episode.sharecut \
  --id host --file ./examples/minimal_episode/workspace/raw/host.wav
podcast pipeline run --project ./examples/minimal_episode/workspace/episode.sharecut
```
