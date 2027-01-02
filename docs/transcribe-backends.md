# Transcription backends benchmark

Podcast MCP transcribes with **faster-whisper** (CTranslate2) by default. A **whisper.cpp** adapter also exists: a subprocess adapter on a desktop (for comparison; benchmark-only there), and the in-process transcription engine on an iPhone host (see [iPhone models](#iphone-models) for the model files).

## Setup (whisper.cpp)

```bash
brew install whisper-cpp
mkdir -p ~/.cache/podcast_mcp/whisper-cpp/models
curl -L -o ~/.cache/podcast_mcp/whisper-cpp/models/ggml-base.en.bin \
  https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.en.bin
```

Override paths with `WHISPER_CPP_BIN` and `WHISPER_CPP_MODEL` if needed.

## Run benchmark

Uses the short `tests/fixtures/aligned_dialogue` clips (~60s per track):

```bash
python scripts/benchmark_transcribe_backends.py
```

Report: `tests/fixtures/aligned_dialogue/artifacts/transcribe_benchmark.json` (gitignored).

## Results (2026-06-09, Apple Silicon, `base` / `ggml-base.en.bin`)

| Track     | faster-whisper | whisper.cpp |
|-----------|----------------|-------------|
| reference | 7.25s          | 1.34s       |
| guest     | 1.19s          | 0.67s       |
| **Total** | **8.44s**      | **2.02s**   |

**~4.2× faster** with whisper.cpp on this fixture (Metal, cold run, no warmup).

Measured before #801 on the old tone fixture; word counts there are not meaningful.

### Decision: Loose word times do not rule a backend out

<!-- decision
id: D-cut-timing-not-from-transcription
status: accepted
date: 2026-10-31
decided-by: calebn
evidence:
- #2248
- owner, 2026-10-31: "We can never really cut from the transcription alone"
manual-review: calebn reviews a backend choice; cut quality is judged by listening
-->

Cut placement is not meant to rest on transcription times, so forced alignment and the audio supply them and a backend is not rejected for loose word times. Where no word aligner runs, including on iPhone, words keep Whisper's times.

## Accuracy (WER)

The benchmark script also computes **word error rate** when ground truth is available:

```bash
# Real speech: use the fixture project's transcripts as reference (90s clip)
python scripts/benchmark_transcribe_backends.py \
  --fixture /path/to/test_fixture_5min \
  --ground-truth-from-fixture \
  --max-duration 90
```

WER is measured on words inside speech time windows from the reference transcript (filters out-of-window hallucinations).

**Note:** Since #801 the fixture audio speaks `canned_transcript_aligned.json` at its word times, so WER against it is meaningful. The 2026-06-09 tables above predate that and were not re-measured.

### Results (2026-06-09, first 90s of `test_fixture_5min`, `base` / `ggml-base.en.bin`)

| Track  | faster-whisper WER | whisper.cpp WER |
|--------|--------------------|-----------------|
| rehana | 8.7%               | 35.9%           |
| vicky  | 2.7%               | 181.6%          |
| **Aggregate** | **5.2%**      | **121.6%**      |

Cross-backend agreement (mean symmetric WER): **93%** overall (rehana 33%, vicky 153%).

**Takeaway:** whisper.cpp is much faster on Apple Silicon but `ggml-base.en.bin` over-transcribes on this dialogue (especially vicky: 428 words vs 147 reference in 90s). faster-whisper `base` is far more accurate against the existing reference transcripts. A larger whisper.cpp model or tuning may close the gap; speed alone is not enough to swap backends.

## Apple Silicon quality check (2026-12-14)

On Apple Silicon, desktop uses faster-whisper on the CPU. The whisper.cpp desktop
adapter remains available for comparison. The latest comparison on develop
`a7814a28ee` used the same `large-v3-turbo` model family on an Apple Silicon
Mac, with English, four CPU threads, the production faster-whisper options,
and the whisper.cpp adapter with whisper-cli 1.9.6. Each backend ran once per
input. Full-track WER counts words outside reference speech windows as well
as words inside them.

| Public reference | faster-whisper CPU | whisper.cpp Metal |
|---|---:|---:|
| LibriSpeech `asr_gold`, three separate utterances | 0%, 0%, 0% | 0%, 3.2%, 0% |
| `aligned_dialogue` reference track | 0% | 4.8% |
| `aligned_dialogue` guest track | 50% | 0% |
| AMI ES2002a headset 0, speaker A, 280–370 s | 17.1% | 24.4% |

The `aligned_dialogue` audio repeats each utterance twice. The CPU run omitted
one entire guest utterance, so its 50% WER reflects 12 deleted reference words.
This remains an observed baseline issue. The AMI interval had 82 annotated
words and came from the densest 90-second window on a 30-second grid. It is a
single meeting headset, so its result does not establish accuracy across
podcast recordings. Its reference uses the [AMI manual annotations, version
1.6.2](https://groups.inf.ed.ac.uk/ami/download/). The LibriSpeech fixtures
document their corpus and label provenance in their READMEs.

The installed word aligner re-timed each backend transcript for both
`aligned_dialogue` tracks. After alignment, windowed WER for the reference track was 0% on CPU and
7.1% with whisper.cpp. On the guest track it was 50% on CPU and 41.7% with
whisper.cpp. Windowed WER uses word timing and can discard recognized words
outside reference windows. The whisper.cpp guest text was complete, but only
14 of its 24 words received accepted alignment spans. The earlier 10% target
applies only to `test_fixture_5min`. The experiment and commands are recorded on
[#2248](https://github.com/calebn/sharecut-studio/issues/2248).

## Shipped-default accuracy scorecard

Use the opt-in scorecard to run the production transcription step twice on the same whole-track WAVs, with forced word alignment explicitly off and on. It uses the bundled pipeline defaults (not machine-specific pipeline tuning); the current desktop ASR model is `large-v3-turbo`. Install the shipped Whisper and word-aligner models and supported FFmpeg pair through [Setup](setup.md).

For a public development smoke using the composed LibriSpeech fixture:

```bash
uv run python scripts/benchmark_transcribe_backends.py --scorecard \
  --fixture tests/fixtures/aligned_dialogue \
  --ground-truth tests/fixtures/canned_transcript_aligned.json \
  --reference-label "LibriSpeech corpus text; composed dialogue, MFA-derived timing; development smoke" \
  --output /tmp/transcription-scorecard.json
```

For a hand-checked podcast excerpt, supply the fixture (one WAV per track in `raw/`) and a matching reference JSON with timed words for every track. Alternatively, explicitly choose `--ground-truth-from-fixture` to read the transcripts in its `episode.sharecut`. Describe the reference's provenance in `--reference-label`; a reference taken from ASR output is not independent ground truth. [`tests/fixtures/transcript_reference`](../tests/fixtures/transcript_reference/README.md) holds the owner-proofread lab reference; the separate real-world holdout recording is still open (#4455).

The scorecard requires an explicit report path outside the fixture; it creates and removes fresh temporary episode workspaces and does not reuse the fixture's transcripts or caches. It copies the fixture's show glossary and episode vocabulary context when present. The JSON report records the source, provenance label, track audio hashes, bundled transcription options, backend and forced-alignment job results. Per track, it reports:

- **Full-track WER:** compares every recognized token against the reference, including hallucinations outside speech windows.
- **Windowed WER:** the existing benchmark's time-windowed metric, useful for comparison but not a substitute for full-track WER.
- **Vocabulary:** normalized phrase occurrence counts for configured terms and guest names in the reference and hypothesis. An absent reference term is distinct from a missed occurrence.

WER is a fraction, so 0.1 represents 10%; there is no pass/fail accuracy threshold. An incomplete run (including missing transcripts, model failure, or a requested alignment that did not successfully align any words on a track) reports the error and exits nonzero, rather than scoring Whisper's fallback as forced alignment. Reports contain transcript text; keep private lab inputs and reports outside the repository. The existing side-by-side backend benchmark and its flags remain unchanged.

### Decision: Accuracy is judged against an owner-proofread reference

<!-- decision
id: D-transcript-accuracy-proofread-reference
status: accepted
date: 2026-12-17
decided-by: calebn
evidence:
- #4455
- owner, 2026-12-17: "Ok, we should do this then"; he also chose a 5-minute proofread reference to pick the short-word voice-detector setting
enforced-by:
- tests/test_transcript_reference_fixture.py::test_reference_words_are_the_proofread_text
-->

Transcript accuracy and the voice-detector setting for short words are judged against a reference the owner proofread. The accuracy target itself is not set yet.

## Silence hallucinations

On any host the whisper.cpp adapter (benchmark-only on a desktop, the pipeline's engine on an iPhone) does not use the VAD / decode options of `transcribe.vad` / `transcribe.decode` (faster-whisper only, #521); whisper-cli's VAD needs a separate ggml VAD model. With the shipped defaults (VAD on, temperatures `[0, 0.2, 0.4]`) the faster-whisper ASR cache key changes, and only input-keyed `{track}_{audio}_{inputs}.json` caches are read. The legacy unkeyed cache fallback is removed. The first ASR after upgrading therefore re-runs Whisper once per track.

## Code

- `src/podcast_mcp/engines/whisper_cpp.py` — `whisper-cli` wrapper + JSON parser
- `scripts/benchmark_transcribe_backends.py` — side-by-side timings + WER
- `scripts/benchmark_transcription_scorecard.py` — shipped-default production-path accuracy scorecard
- `src/podcast_mcp/util/wer.py` — shared token and WER helpers
- `tests/test_wer.py` — WER unit tests
- `tests/test_whisper_cpp.py` — parser unit test + optional slow integration

Desktop pipelines still use `TranscriptionEngine` with faster-whisper; whisper.cpp stays a benchmark adapter there. On the iPhone host row (`transcription: whisper_cpp`) the engine picks whisper.cpp from the host row, in-process.

## iPhone models

On that host the `whisper` model row reports and installs whisper.cpp files instead of faster-whisper weights, under `<cache>/whisper-cpp/models/`:

| Variant | File | Size | Note |
|---|---|---|---|
| `small.en-q5_1` (default) | `ggml-small.en-q5_1.bin` | 190,098,681 bytes | Recommended |
| `base.en-q5_1` | `ggml-base.en-q5_1.bin` | 59,721,011 bytes | Less accurate; expect more errors on fast or overlapping speech |

Both are English only and pinned by sha256 and size in `contracts/bootstrap-assets.json` (`whisper-cpp-small-en-q5_1`, `whisper-cpp-base-en-q5_1`), fetched straight from Hugging Face (one redirect to its CDN host). Installing a variant downloads only its file and saves it as the machine choice; removing one deletes only its file. With no saved choice the default follows what is on disk: `small.en-q5_1`, or `base.en-q5_1` when that is the only one installed. `GET /api/bootstrap/status` lists these two in `whisper_models` on that host.

A step whose model names one of these variants reads that variant's file; any other model name reads the machine choice. `WHISPER_CPP_MODEL` (a file path) replaces the file in both cases, and the transcript cache key follows the file name plus that path, so changing either starts a new transcript instead of reusing an old one.
