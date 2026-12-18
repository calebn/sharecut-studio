# Transcript reference fixtures

Owner-proofread reference transcripts for two 25-second windows of the pinned
Sharecut Podcast Lab recording. They score the shipped transcription defaults
(see the scorecard section of [`docs/transcribe-backends.md`](../../../docs/transcribe-backends.md)).
Each file is a `per_track` word list with timings. No audio is stored here.

The windows are the public [`lab_tighten`](../lab_tighten/README.md) fixtures,
which the repository owner authorized as test fixtures on 2026-10-05.

| File | Case | Source interval (s) | Tracks |
| --- | --- | --- | --- |
| `lab_window_a.json` | `caleb_um_pause` | 608 to 633 | caleb |
| `lab_window_b.json` | `lana_uh_cluster` | 1108 to 1133 | audra, caleb, lana |

## How the reference was made

The shipped-default Whisper `large-v3-turbo` transcript of each window was
proofread by the owner (Caleb) on 2026-12-17 and edited to his text. Words and
timings come from that transcript. The rules:

- Only what the track owner says is in the reference. Audra's voice leaking
  onto Caleb's microphone in window B is excluded from Caleb's track.
- A tongue click is not a word.
- The aborted phrase reads "it's got".
- Lana says two "mm hmm".

The reference derives from a model draft. An error the model made and the
proofreader did not notice stays in it, so the scores below are a floor on the
true error.

## First scores

Shipped defaults, scored over the full tracks. Pooled WER is 18 errors in 99
reference words (18.2 percent), identical with forced alignment off and on.

| Window | Track | Reference words | Errors | Full-track WER |
| --- | --- | --- | --- | --- |
| A | caleb | 27 | 1 | 3.7 percent |
| B | audra | 24 | 0 | 0 percent |
| B | caleb | 44 | 17 (1 substitution, 15 insertions, 1 deletion) | 38.6 percent (6.8 percent windowed) |
| B | lana | 4 | 0 | 0 percent |

The 15 insertions are Audra's voice transcribed on Caleb's microphone. They
appear only because each 25 second clip is scored on its own. In a 5 minute
stretch of the same recording the leak is not transcribed on Caleb's track, so
read the 18.2 percent as a clip-size artifact, not as the accuracy of a real
episode. Caleb's window B before the reconcile step is 6 errors in 44 words
(13.6 percent). Score a 5 minute or longer stretch for a number that reflects
real use.

No WER threshold is set. The owner sets it from this baseline, per the
2026-12-05 decision.

## Rerun

The audio is not committed. Rebuild it in a scratch folder outside the
repository: convert the `lab_tighten` FLAC tracks to WAV into `raw/`. For
window A, keep only the caleb track. Then run the command below. `<scratch>` is the folder that holds `raw/`, and
`<window>` is `a` or `b`:

```bash
uv run python scripts/benchmark_transcribe_backends.py --scorecard \
  --fixture <scratch> \
  --ground-truth tests/fixtures/transcript_reference/lab_window_<window>.json \
  --reference-label "Owner-proofread large-v3-turbo transcript, lab window <window>" \
  --output /tmp/transcription-scorecard.json
```
