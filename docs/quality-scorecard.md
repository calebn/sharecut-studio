# Quality scorecard

ShareCut-only quality evidence for [#4454](https://github.com/calebn/sharecut-studio/issues/4454).
The bars below are the proposed issue bars, not new product decisions. Each row
records a release measurement only after the specified proof is run on the
required corpus or hardware; a release never lowers a row without an owner
decision. Public development controls are listed separately and do not establish
owner acceptance. No comparative vendor tests or generative media work are implied.

| Child issue | Proposed bar | Last release | Current acceptance measurement | Development evidence |
| --- | --- | --- | --- | --- |
| [#4455](https://github.com/calebn/sharecut-studio/issues/4455) Transcript accuracy | Fixed per-track WER threshold (owner to tune from lab and holdout baseline); every vocabulary term/name spelled correctly | Not measured | Not measured | [Shipped-default runner](transcribe-backends.md#shipped-default-accuracy-scorecard), PR #5365: two unrepeated public utterances, 33 words, zero WER with alignment off/on; all 33 aligned, both expected vocabulary terms recognized. Separate repeated-utterance control: 50% WER due to omitted repeated utterances. Neither is the hand-checked lab/holdout. |
| [#4456](https://github.com/calebn/sharecut-studio/issues/4456) Cleanup | Clean null below −60 dB apart from staging gain; cleaned preferred on at least 8/10 blind lab/holdout pairs; no processed artifacts | Not measured | Not measured | [Cleanup runner](audio-engineering.md#cleanup-quality-scorecard-opt-in): one public clean utterance, 66,240 samples at 16 kHz, pre-staging residual −31.68 dBFS / −6.76 dB relative RMS; same-scalar compensation still −6.76 dB relative (does not meet proposed null). One noisy development control, no listener ratings. |
| [#4457](https://github.com/calebn/sharecut-studio/issues/4457) Retakes | At least 95% precision on owner-judged lab/holdout; no kept-word cuts, pending proposals and join-quality gate | Not measured | Not measured | [Owner census runner](filler-cut-quality.md#retake-semantic-census-opt-in-4457): public synthetic repeated speech (7.32 s) yielded one phrase restart and one word repetition, both review-only; one Undo removed the pass, one edit changed independently and clips/transcript/raw stayed unchanged. Cap 1 retained both census rows with one rendered pair; cap 2 rendered both, with passing candidate join metrics. No owner ratings, precision and kept-word acceptance unknown. |
| [#4458](https://github.com/calebn/sharecut-studio/issues/4458) Long recording | 2-hour session drift ≤10 ms target, 20 ms hard ceiling; no audio lost on early departure/rejoin | Not measured | Not measured | [Opt-in local proof](recording-session.md#opt-in-two-hour-recording-proof-4458): synthetic 7,200 recording seconds, four one-hour keeper files (1,382,401,134 bytes), guest resumed 60/120 remaining final-segment parts and all four source/clip hashes verified. Duration hint 154.98 ms, final marker residual +154.94 ms at landing and −45.06 ms after transcript-free gap alignment (no speech evidence, misses 20 ms ceiling; max 224.96 ms). 141 s local elapsed, about 2.7 GiB observed scratch. Real public-relay/device and browser long-session proof still outstanding. |
| [#4459](https://github.com/calebn/sharecut-studio/issues/4459) Show notes and clips (v1) | Transcript-grounded proposals; on five episodes owner keeps ≥4/5 bullets and approves ≥3/5 clips | Not measured | Not measured | Deferred to v1. |
| [#4461](https://github.com/calebn/sharecut-studio/issues/4461) Long-episode editor | Proposed hardware floor; p95 seek <100 ms, apply 100 ms target/200 ms ceiling, no crash in 30-minute editing session on 3-hour/4-track project | Not measured | Not measured | Hardware floor calibration and owner UI check outstanding. |
| [#4462](https://github.com/calebn/sharecut-studio/issues/4462) MCP profiles (v1) | Each profile below the proposed client tool cap; J8 lab session passes with edit profile alone | Not measured | Not measured | Deferred to v1. |
| [#4463](https://github.com/calebn/sharecut-studio/issues/4463) Agent edit eval | ≥18/20 correct first-try natural-language requests, no project change without review | Not measured | Not measured | Full eval and pending-operation review semantics outstanding. |

When recording a proof, retain the measured counts, corpus provenance, release
or exact tested commit, and evidence link. Do not substitute ASR-generated labels,
synthetic listening votes, or a cloud CPU for an owner acceptance measurement.
