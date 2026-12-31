---
name: podcast-speaker-attribution
description: >-
  FOSS speaker embedding enrollment and bleed-window attribution. Use when
  reconcile tags bleed but cross-track text differs, or to debug attribution
  with podcast speaker CLI/MCP tools — not the acoustic stem gate
  (podcast-mute-bleed) or reconcile flags alone (podcast-transcript-reconcile).
---

# Speaker attribution

## Same-room bleed vs RMS reconcile

Reconcile tags bleed by **which mic is louder** (RMS dominance). Same-room recording needs **who is speaking** via enrolled ECAPA profiles. Use `speaker_gate_track_tool` (the host's CLI: `gate-track`) + bleed-mute to cut each stem down to the home speaker — not unsupervised diarization.

## When precorrect runs speaker pass

- `analysis.speaker_id.mode: auto` (default) when reconciled bleed count/ratio (`audibility_status == "bleed"`, whether `suppressed` is true or false) exceeds thresholds **or** cross-track sync produces `low_similarity` deferrals
- `mode: always` forces the pass
- `mode: never` — skip entirely; precorrect emits a skip message
- Effective `pipeline.yaml` `analysis.speaker_id` settings are honored unless overridden by `show_glossary.yaml` / `transcript_context.yaml`; when embeddings confirm high-confidence `role == "own"` on a reconciled `"bleed"` word (not `ignored` or `audibility_locked`), attribution unsuppresses it and sets `audibility_status: "audible"` and `dominant_track: null`

## Ask for speaker count (interactive)

Before enroll/compare on a new episode, ask how many distinct speakers (and names if easy). Persist with MCP `speaker_set_count_tool` (the host may run `podcast speaker set-speaker-count`). While agent review is `required`, an agent's `speaker_set_count_tool` call is held for the host (`pending_host_approval`; stop and wait, do not retry); at `off` it applies. It is one History step and is recorded as an agent count (`speaker_count_source: agent`), which `speaker_split_tool` does not trust: pass `speaker_count` to the split yourself. A count the host sets is trusted. The CLI forms (`podcast transcript glossary add|remove`, `podcast transcript context set`, `podcast speaker set-speaker-count`) wait for the host from your terminal while agent review is `required`, as the MCP tools do; `context set` is refused if it would change more than terms and guest names. Never set `PODCAST_ACTOR=host` or unset your agent's variables to get past a refusal. Batch pipeline infers from dialogue track count when unset — never block overnight runs.

## Standalone vs precorrect

| Situation | Action |
|-----------|--------|
| Normal episode pipeline | Let `precorrect_transcript` gate speaker pass |
| Same-room bleed cleanup | `enroll` → `speaker_gate_track_tool` apply (the host's CLI: `gate-track --apply`) → [podcast-mute-bleed](../podcast-mute-bleed/SKILL.md) |
| Compare all tracks at one moment | `podcast speaker compare --start X --end Y` |
| Several people on one recording, want a lane each | `speaker_split_tool` dry run, then apply (below; the host's CLI: `split --track T --speakers N`). The host can do it in Studio from Prepare's **Getting ready** entry card, any unsplit dialogue Source card, or track inspector → **Split speakers…**, using the inline **Split speakers** panel: required speaker count (`2` to `8`, never guessed), optional names and source-second **Voice sample** bounds (**Hear sample**), **Find voices** (`dry_run: true`) preview surfacing per-voice **Hear**, confidence %, **Low confidence**, and **Overlapping speech**, and 1-undo **Apply split** (owner crosstalk mode only; CLI/MCP also offer `--crosstalk both|lane`) |
| Two people on one mic, keep one lane | `enroll --speaker A --track T --start … --end …` (repeat per person) |
| Debug one window | `podcast speaker score` or `speaker_score_tool` |
| Re-build profiles after source media change | `podcast speaker enroll` then `speaker_gate_track_tool` dry run |
| Speaker model not downloaded | Skip; precorrect continues with glossary + cross-track. Download it with `podcast bootstrap --component speaker-ecapa` or **Get** on the Models sheet (or the **Split speakers** panel's inline model row) in Studio |

## Commands

Host CLI (while agent review is `required`, `set-speaker-count`, `move-lane-span`, `merge-lane` and the `--apply` forms of `gate-track`, `attribute` and `split` wait for the host from your terminal; an agent uses `speaker_set_count_tool`, `speaker_gate_track_tool`, `speaker_attribute_tool`, `speaker_split_tool`, `speaker_move_lane_span_tool` and `speaker_merge_lane_tool`):

```bash
podcast speaker doctor
podcast speaker enroll --project PATH [--track ID]
podcast speaker enroll --project PATH --speaker NAME --track T --start S --end E
podcast speaker compare --project PATH --start S --end E
podcast speaker gate-track --project PATH --dry-run
podcast speaker gate-track --project PATH --apply
podcast speaker label --project PATH --track T --start S --end E --dry-run
podcast speaker label --project PATH --track T --start S --end E --apply
podcast speaker set-speaker-count --project PATH --speakers N
podcast speaker attribute --project PATH --dry-run
podcast speaker split --project PATH --track T --speakers N --dry-run
podcast speaker split --project PATH --track T --enroll "NAME=START:END" … --apply [--crosstalk owner|both|lane]
```

## Split one recording into a lane per speaker

Studio's **Split speakers** panel (Prepare stage) opens from **Getting ready**, any unsplit dialogue Source card, or **Split speakers…**, requires `2` to `8` speakers, accepts optional speaker names and source-second **Voice sample** enrollment spans, and runs a `dry_run: true` **Find voices** preview before committing **Apply split** in one undo step; the host's CLI splits at once; an agent uses `speaker_split_tool`, whose apply (`dry_run=false`) is held for the host at agent review `required` (`pending_host_approval`; stop and wait, do not retry) and applies at once at agent review `off`.

1. Ask how many people talk and their names. The count is required; never guess it.
2. Ask the user to confirm a few seconds of only each speaker (source seconds) and pass them as `enrollment={"Name": [[s, e]]}` (host CLI `--enroll NAME=START:END`). Enrollment names the lanes and keeps clustering from splitting one voice.
3. Dry-run first and read `seconds_by_speaker`, `crosstalk_sec` and `low_confidence_sec` back to the user. Offer the `preview` clips (source seconds; each names the voices heard in it, first heard first) so the user can hear each voice and confirm the speaker count before the apply. Pass the dry run's `plan_token` back with `dry_run=false` to split with exactly the voices heard. If the recording file changed meanwhile the split is `speaker_plan_stale`: dry-run again. An apply is refused with the same code when the recording is not a file inside the project folder: import it into the project first.
4. The apply makes one undo step: the original lane becomes the first speaker's, each other speaker gets a copy that plays the same media, and each lane is muted where another owns the audio.
5. Crosstalk flags from speaker embeddings are unreliable on real voices (5% precision on the lab tape), so the default `--crosstalk owner` plays a flagged stretch once, on its likeliest speaker, and keeps the flag on the turn. `--crosstalk both` plays it on two lanes (twice in the mix; doctor reports it as a stacked copy); `--crosstalk lane` moves it to a shared lane. Short backchannels (under 1 s) are the main attribution errors: listen at hand-overs. Hand-overs land in pauses measured on the recording's own levels, and a short reply keeps its whole voiced run when its voice points to its speaker; a hand-over left inside a voiced run (two people with no pause between them) is flagged as crosstalk, so review flagged turns.
6. Nothing flags a count that is too high (one voice on two lanes). If two lanes carry the same person, undo and rerun with the right count. Enrolling only the speakers you are sure of is fine; the rest are clustered.
7. Known limitation: a short reply (under about a second) can land on the wrong speaker's lane; listen at hand-overs. Select the span on the wrong lane and move it to the sibling with **Move to {speaker}** / `speaker_move_lane_span_tool` (the host's CLI: `podcast speaker move-lane-span`; one undo). Range mute alone does not reopen the right lane. When one person got two lanes, merge them with `speaker_merge_lane_tool` (Studio: **Merge {speaker} into {speaker}** on the Source card; the host's CLI: `podcast speaker merge-lane`; one undo, and every edit since the split stays). To try more enrollment instead, undo the split (at agent review `off` an agent may `history_undo` it only while it is that agent's own head step; at `required` the host undoes it) and rerun `speaker_split_tool` with `enrollment` (the host's CLI: `podcast speaker split --enroll NAME=START:END`, repeatable per speaker), dry-run first ([speaker split limitations](../../../docs/multitrack-ingest.md#known-limitations), #1204).
8. Then run the pipeline as for any multitrack episode. Details: [multitrack-ingest.md § Split one recording by speaker](../../../docs/multitrack-ingest.md#split-one-recording-by-speaker).

Progress is automatic on MCP/CLI (relay tool headlines; do not invent status). Spec: [docs/progress.md](../../../docs/progress.md). Long CLI attribute/gate passes: `--json-progress`.

## MCP

`speaker_enroll_tool`, `speaker_compare_window_tool`, `speaker_compare_pair_tool`, `speaker_gate_track_tool`, `speaker_label_tool`, `speaker_set_count_tool`, `speaker_attribute_tool`, `speaker_split_tool`, `speaker_move_lane_span_tool`, `speaker_merge_lane_tool`, `speaker_score_tool`, `speaker_profiles_tool`, `speaker_doctor_tool`

`speaker_enroll_tool` writes only the voiceprint cache and applies at once, for an agent too, except that an agent is refused when it would replace a voiceprint made from a chosen range; a profile it replaces changes later attribution, not existing labels.

`speaker_gate_track_tool` and `speaker_attribute_tool` compute a plan first: the dry run returns the words an apply would change and, when there are any, `plan_token`, and an apply (`dry_run=false`, optionally with that `plan_token`) is held for the host at agent review `required` (`pending_host_approval`; stop and wait, do not retry) and applies at once at agent review `off`. The host approves the words you saw; if the words, a recording or a voiceprint changed meanwhile the plan is `speaker_plan_stale`: compute it again. A plan that changes nothing is answered without holding. On a project folder that cannot be written, a dry run returns a null `plan_token` and an apply that would change something is refused (`project_write_failed`). `speaker_move_lane_span_tool` is held the same way, and the move is worked out again when the host approves.

`speaker_label_tool` with `dry_run` off (or `podcast speaker label --apply`) saves the labels as one undo step that an open Studio sees. A host agent's apply is held for the host at agent review `required` and applies at once at agent review `off`.

## Hand off to audition

When margin is below `min_margin` or text remains ambiguous after attribution, add items to the precorrect deferred queue and use [podcast-transcript-audition](../podcast-transcript-audition/SKILL.md).

After the gate is applied, run [podcast-mute-bleed](../podcast-mute-bleed/SKILL.md) so stems gate acoustically; speaker gap protection keeps owner speech across short holes between words.
