# Filler and pause cut quality

## Default pipeline status

**`tighten.enabled` defaults to `false`.** The pipeline steps
`analyze_fillers_pauses` and `tighten_from_transcript` do nothing until it is
turned on. Manual `podcast propose-edits` / `podcast apply-edits` still work for
experiments.

**Exception:** the `apply_sound_actions` step applies the suggested actions for
non-speech sounds by default (`tighten.apply_non_speech`; **Decision: Non-speech
sounds get a suggested action**). The owner accepted that on 2026-10-13 ahead of
the gates below, because every action is reversible in one undo and editable one
at a time.

**Why:** On real dialogue (e.g. Shot of Truth — Eladio), auto-tighten applied
~150 cuts (~80% `filler:like`). Selection treated fluent / quotative / comparative
“like” as fillers, but the deeper failure was **edit location**: flow from the
previous kept word to the next almost never sounded continuous (wrong bounds,
leftover L/K onsets, slammed or hollow joins). Leaving fillers in was the better
baseline. Discourse markers (`like`, `you know`, `sort of`, `kind of`) now stay
in the lexicon and become candidates only with a true disfluency/repeat, a pause
bound, or low ASR confidence — see **Discourse-safe selection** below. Join
quality is still the re-enable gate.

**Re-enable only when** (in order):

1. **Join continuity** — blind A/Bs prefer edit vs leave-in for ≥90% of gated-pass cuts; zero leftover-consonant / click fails (`join_quality` / `join_qa_sweep`, `tighten.join_continuity_gate`, golden-ear harness). The harness scores rendered pending previews, whose Suggested side is the edit approved on a snapshot.
2. **Selection** — discourse `like` excluded or rare on a like-heavy fixture
   (`tighten.discourse_markers` + skip counts `discourse:{token}`).
3. **Density** — episode does not feel edited every breath.

A proposal passes the waveform boundary and risk checks, and on the joins they
apply to, the join-continuity gate (`tighten.join_continuity_gate`) and breath
checks described below, before `tighten_from_transcript` may apply it. The code is in `edits/tighten/`, `edits/cut_quality.py`,
`edits/join_continuity.py` and `edits/breath_detect.py`; defaults are in
`.agents/defaults/pipeline.yaml` (`tighten`, `join_continuity`, `inaudible_cuts`,
`render`).

### Cut-safety authority

`edits/cut_safety.py` owns breath protection, peer-speech disposition and the
proposed-join assessment; `edits/cut_placement.py` owns source placement and
original-recording pad eligibility; `edits/cut_policy.py` holds the table that maps
a sound or safety observation, in ripple or mute mode, to an action (a missing row
refuses the operation).
`tests/test_source_remove_geometry.py::test_cut_safety_boundary_owns_remove_placement_and_guard_imports`
limits which modules may call the placement and safety functions. Applying a stored
proposal checks its stored bounds again; it never re-optimizes them. A pause cut's
perceptual join score belongs to the selected edit's track and physical recording:
another recording's score cannot veto its join, and missing or ambiguous identity
keeps the operation on review.

### Decision: Manual cut intent bypasses acoustic vetoes

<!-- decision
id: D-manual-cut-intent
status: accepted
date: 2026-10-16
decided-by: calebn
evidence:
- #1403 owner decision: https://github.com/calebn/sharecut-studio/issues/1403#issuecomment-6221464888
- #1658 owner decision: https://github.com/calebn/sharecut-studio/pull/1658#issuecomment-6221465273
- Approval decision: https://github.com/calebn/sharecut-studio/issues/1403#issuecomment-6222421759
- Approval decision on PR: https://github.com/calebn/sharecut-studio/pull/1658#issuecomment-6222422242
- Observed proposal gap: https://github.com/calebn/sharecut-studio/pull/1658#issuecomment-6222462273
enforced-by:
- tests/test_source_remove_geometry.py::test_completed_effect_acoustics_is_the_only_veto
- tests/test_source_remove_geometry.py::test_completed_structural_policy_is_the_only_veto
- tests/test_source_remove_geometry.py::test_apply_reassesses_real_sabotage_after_offer
- tests/test_selected_range.py::test_only_trusted_context_marks_selected_boundaries_human
- tests/test_selected_range.py::test_payload_cannot_forge_internal_boundary_intent
- tests/test_selected_range.py::test_propose_range_cut_tool_assesses_edges_and_human_approval_overrides
- tests/test_guest_transcript_selection.py::test_suggest_guest_cut_is_a_pending_suggestion_and_direct_edits_are_refused
- tests/test_manual_cut_intent_role.py::test_host_route_intent_follows_the_actor_role
- tests/test_manual_cut_intent_role.py::test_guest_editor_stamps_human_intent
- tests/test_manual_cut_intent_role.py::test_guest_commenter_stays_programmatic
- tests/test_editor_guest_edits.py::test_guest_mcp_editor_cut_stays_programmatic
-->

An intentional manual user edit may apply without acoustic-safety vetoes. Programmatic
and agentic decisions keep those checks. Intent follows the acting role and the route: only
the host `viewer` role and an Editor review link on the browser route are manual users; a
Commenter link, the guest MCP route's own commands, `agent` and `cli` roles are programmatic.
The host route trusts the declared role, so a local process that claims `viewer` is treated
as the host. This decision does not remove finite bounds,
finalized-edge preservation, current-placement validation, structural validity, pad
hull checks, or data-integrity checks. It does not make every approval or every edit
path manual. #1403 defines which trusted entry points establish manual intent and
tests the distinction.

This rejects two alternatives. Keeping acoustic vetoes after a human chooses the
boundaries prevents intentional audible edits. Removing them for every command leaves
automated and agentic edits unprotected. Capability, reason, snap choice, and range
mode do not prove a human action. Only the host and review GUI document routes establish
manual boundaries. Each persisted decision records its proposal origin separately from its
current boundary intent. A programmatic retime resets only the latter, including a snapped resize of a
source-witnessed proposal. A trusted explicit human **Approve** of an automated proposal supplies transient manual
application intent. It does not change the proposal's programmatic origin or claim that
the person selected its edges. Programmatic approval supplies no override. A GUI-started
pipeline still generates programmatic decisions.

The policy has two stages. Agent proposals must receive acoustic assessment before they
are offered. Application must assess the current operation again, except for the acoustic
vetoes a trusted human deliberately overrides. Both stages preserve selected bounds and
structural integrity. A real isolated Lab probe found that `propose_range_cut_tool`
created a pending exact cut inside a frozen word without acoustic assessment. That gap
is an intentional behavior correction required by this decision, not refactor parity.
Trusted GUI approval now supplies that transient override to source, mute and exact-range
application. The production MCP exact-range test measures a cut inside a word, refuses
automatic application, and applies the same pending proposal through trusted human
approval while preserving its programmatic origin. Direct range/delete/trim and live edit-plan applications use the same owner.
The tests below cover actual post-write effects and preserved rejection state.

The required application shape is one unpublished working project. The existing writers
must finish mutes, right-to-left removals, pad selection, final fades, and provisional
archives before policy assesses their complete effects. Acceptance adopts that exact
candidate without another writer or optimizer. Services retain transaction and history
ownership. This replaces checked removal geometry as the intended authority because late
fades and pad tiles change audio outside that geometry. A second predicted writer model
would duplicate rendering and placement rules, so it is not an alternative implementation.

The cut application modules (`edits/cut_*.py`) complete the candidate before `cut_safety.py` applies its four
policies: held breath/onset effects, peer speech, source/pad placement, and
source-qualified archive receipts. The private writer boundary prevents adapters
from calling the mechanical cut writers. Apply-level falsifiers in
`test_source_remove_geometry.py` alter real PCM, late fades, trim extensions, pad
placement and duplicate consumption; each checks preserved state under the normal
policy and harmful publication when only its owning predicate is disabled.

RMS evidence for a track with active processing may use a scoped temporary render.
Cleanup on success and failure is required; durable publication on rejection is forbidden.

#### Decision: Holds are a convenience, and the owner can approve a held cut without the browser

<!-- decision
id: D-holds-do-not-require-browser
status: accepted
date: 2026-10-18
decided-by: calebn
evidence:
- #1741
- owner, 2026-10-18: "it shouldn't be a hard gate that can only be circumnavigated in the browser"
manual-review: calebn reviews any new hold for a route past it from the CLI
-->

Audio-quality and cut-position checks surface unclear cuts; they are not a gate only Studio can pass. The owner can override them from the CLI or MCP ([nl-editing.md](nl-editing.md#audio-checks-and-the-owner-override)). Whether an assistant may approve at all follows the [agent review setting](share-tokens.md#decision-host-agent-edits-wait-for-the-host-by-default).

#### Decision: A fade alone does not decide whether a cut is safe

<!-- decision
id: D-fade-does-not-decide-cut-safety
status: accepted
date: 2026-11-24
decided-by: calebn
evidence:
- #3732
- PR #4332
- owner, 2026-11-24: "UX is the North Star."
enforced-by:
- tests/test_windowed_approve.py::test_a_cut_near_a_long_fade_is_applied_when_it_passes_on_the_unfaded_audio
- tests/test_windowed_approve.py::test_a_cut_unsafe_on_the_unfaded_audio_is_still_held_next_to_a_long_fade
- tests/test_windowed_approve.py::test_a_held_cut_names_the_long_fade_that_reaches_it
-->

A cut beside a long fade is judged on the audio without the fade. If it is held anyway, the reason names the fade.

## Policy

### Decision: Retake detection proposes both adjacent restarts and separated multi-sentence retakes as reviewable pending edits

<!-- decision
id: D-separated-retakes-proposed-for-review
status: accepted
date: 2026-12-05
decided-by: calebn
evidence:
- #4457 (2026-12-05): expand retake detection beyond adjacent restarts and repetitions to propose separated and multi-sentence retakes as reviewable pending edits, guarded against polarity flips, closed-class contrasts, and Q&A pairs so real speech is never silently cut
enforced-by:
- tests/test_retake_detection.py::test_positive_separated_single_sentence_retake_across_pause
- tests/test_retake_detection.py::test_positive_multi_sentence_paragraph_retake_emitted_as_one_cut
- tests/test_retake_detection.py::test_negative_polarity_and_closed_class_contrasts_rejected
- tests/test_retake_detection.py::test_negative_rhetorical_question_and_negative_answer_rejected
- docs-sync: decision-filler-cuts
-->

- **Repetition and restart proposals** (off with `tighten.repetition_candidates: false`, as at `light`). Tighten proposes same-track exact word repeats that are close in time (`repetition:word:*`, gap set by `tighten.repeat_max_gap_sec`, default 0.45 s, at most 2 s), repeated prefixes of up to four words (`restart:phrase:*`), explicitly marked cut-off words (`stor- store`, `restart:partial:*`) and, with `tighten.retake_candidates` (default on), separated and multi-sentence retakes (`restart:retake:*`, up to `tighten.retake_max_gap_sec` apart). A retake pair interrupted by substantial peer speech or unrelated sentences is rejected, and the final take is never cut. A same-track filler, pause, repetition or non-retake restart cut that overlaps a surviving `restart:retake:` cut, or lies inside the words that retake removes, is dropped whole (`retake:overlaps_cut`). Words that are correct twice (one Chinese letter as in 妈妈, except pronouns and the like; French `nous nous` and `vous vous`), suppressed words and filler-lexicon phrases are not exact repeats, and repeats are never compared across tracks. Exact repeats and restarts stay inside the silence around the words they remove and must still cover at least half of those words. All of these are review-only, because emphasis and semantic repairs ("store, no, park") cannot be inferred from text. The rules are in `edits/tighten/repeats.py` and `retakes.py`.
- **Changed words.** A waiting filler, pause or repeated-word cut is dropped when a correction, Replace or a new transcription changes the words it was found by. A changed case or comma keeps it, and so do restarts and cuts somebody asked for (`edits/reworded_cuts.py`).
- **Lexicon matching.** ASR words are compared with `tighten.filler_words`, `tighten.discourse_markers` and `tighten.backchannels` in one form (`util/text.lexicon_form`): lowercase, accents as one letter with its base, leading and trailing punctuation stripped, inner apostrophes and hyphens kept. Whisper's `Um.` and `-huh.` read as `um` and `huh`.
- **Backchannels are speech.** `tighten.backchannels` (default `uh huh`, `uh-huh`, `mm hmm`, `mm-hmm`, `mm hm`, `mm-hm`, `mhm`, `uh-uh`) lists acknowledgments a listener says while someone else talks. They are matched with the fillers, longest phrase first, so Whisper's split `Uh` + `-huh.` is one `uh huh`, including when the audibility pass suppressed the `-huh.` half. A backchannel is never proposed, never counts toward a filler cluster and is never a repetition hit; each is counted as `backchannel:{phrase}`. Split `uh uh` is left out of the defaults because, with the hyphen stripped, it reads the same as a repeated hesitation. `[]` disables the list. Whisper's times on these words can drift by about a second on a gated track; this rule does not address that.
- **Isolated hard fillers.** A lone hard filler (a `filler_words` entry that is not a discourse marker, such as `Um.`) is proposed without a cluster (`tighten.isolated_filler_candidates`, default on), because every hit is a pending proposal the host reviews. With it off, as at `light`, a hard filler needs `tighten.min_filler_cluster` hits (default 2) within `filler_cluster_gap_sec`. A discourse marker always needs the cluster and then the check below.
- **Discourse-safe selection.** Words in `tighten.discourse_markers` (default `like`, `you know`, `sort of`, `kind of`; `[]` disables this rule) are cut only with at least one of: an adjacent hard filler or an immediate repeat; a pause of `tighten.discourse_pause_sec` (0.35 s) on at least one side; ASR confidence under `tighten.discourse_confidence_max` (0.6). `like` is content, and never cut whatever its confidence or pauses, when it follows a linking, comparison or preference word or an indefinite pronoun with no punctuation between ("feels like a bug", "something like that"), or precedes a subject pronoun, article, demonstrative or possessive ("like I'm doing"). A comma-bracketed `like` ("and, like, we went") stays eligible even before those following words, unless the word before it is a linking, comparison or preference word or an indefinite pronoun. The owner confirmed the subject-pronoun rule on the lab recording, where Whisper gave "like I'm doing again now" a confidence of 0.19. Rejected uses are counted as `discourse:{token}`.
- **Other languages.** The shipped English filler, discourse and backchannel words are ignored on non-English tracks (`filler:language_unsupported`), so German `um` is never cut; hits from a custom non-English list need review.
- **Leave risky cuts in.** With `tighten.leave_in_if_risky` (default on), a cut that fails the [risk model](#risk-model) is skipped.
- **Padded cuts are two faded edges, not a splice.** The join is decided once, from the edit mode and the pad (`_CutPlan.for_cut` in `edits/tighten/plan.py`): `splice` (ripple, no pad), `padded` (session ripple with a pad) or `mute`. It selects the edge checks from `CUT_EDGE_CHECKS` in `edits/cut_policy.py`. A peer speaking over a ripple never changes the join; it raises a review flag. With a pad the two edges never meet: the left fades out into the pad and the right fades in after it, so breath protection, the level-jump risk terms and the join continuity gate do not run. Those splice checks rejected all four lab filler cuts the owner approved as rendered, plus two negative controls whose edges ran into neighbouring words. A padded cut instead:
  - **ends before the next word's first phoneme.** `edits/word_onset.py` reads the audio from the filler's tail for the next sound, and the cut ends 10 ms before it (more when `inaudible_cuts.micro_fade_ms` is longer). Word times cannot place this: on the lab tape Whisper and the aligner drift by up to about 1.2 s. A plosive **burst** also caps the fade-in so the ramp ends before it. A **gradual** onset (fricative, glide, nasal, vowel) moves the edge but keeps the full fade-in, because a long ramp over `she` is softer than a 10 ms one (the owner found 10 ms harsh and had approved 112 ms). If this would end the cut more than 40 ms before the filler's own word end, the cut is dropped as `next_onset`. In continuous voice the onset is the foot of the rise, not the bottom of the dip: the owner still heard the end of `uh` with the cut at the dip's trough.
  - **never covers a whole kept word** (`kept_word:{word}`). Grazing a neighbour's tail is allowed.

  Ripple cuts without a pad (acoustic runs, repeats, restarts, a filler with no flanking word) keep every splice check. A pause trim keeps them except breath protection, which its air rule replaces. A mute gets the padded checks and keeps breaths whole, as dialogue-editing best practice does.
- **Filler pacing floor.** A ripple keeps a beat where a filler was. With `tighten.filler_room_tone_replace` (default on) the cut widens to the hesitation between the flanking words, leaving margins on both (when that window is longer than both the cut and `filler_room_tone_max_expand_sec`, the cut stays local), and the ripple inserts a pad. The pad is `filler_gap_retain_fraction` of the span the cut finally removes, or of the flanking-word gap when the cut takes it and it is larger, held between `min_gap_after_filler_sec` and `filler_replace_gap_max_sec` (`edits/filler_pacing.py`).
- **Filler left edge.** A word filler's cut starts at its voice, not its word time: the aligner starts fillers late (both lab `um`s voice 320 to 350 ms before their word start, so a cut from the word start left the head audible). Every join walks back from the word start to the last frame under the track's voice floor and starts 10 ms before the voice (`_start_at_filler_onset` in `edits/tighten/plan.py`). The walk bridges no dips, never passes the previous kept word's end and reaches back at most 2 s. When the voice runs unbroken back to that word, the cut is dropped as `filler_onset` (the owner's rule: skip a filler that cannot be removed without clipping a neighbour), unless the previous word's decay can be waited out first. A word the transcript dropped that runs straight into the filler would be cut with it; no lab case shows one.
- **Kept words keep their voice.** A cut keeps out of the voice of the kept words either side of it, read by level against the voice floor because word times end a word before its voice does (lab `So` ends at 230.78 by word time and voices until 230.98, and a mute from 230.805 cut its second half). A cut without words of its own (an acoustic run or a pause) keeps 51 ms of air from each, except that a run ending in a decay valley before the next word uses the 10 ms onset guard on that side. The walks read level, not pitch, because a breathy vowel can peak at 0.15 to 0.49 on the pitch probe, under the 0.55 a voiced run needs (lab `So`). A word cut reads each neighbour only up to its own words; voice running on between it and a neighbour is left to the onset rules, unless nothing separates the previous word's voice from the whole cut. A wordless cut that cannot be kept clear, a word cut lying inside the previous word's voice, and any cut the move leaves under its minimum length or covering less than half its target are dropped as `kept_voice` (`_between_kept_voices`). A repeat with a dip but no quiet frame between the two words is a known case left with a `voiced_edge` review flag.
- **Voice floor.** The voice walks read quiet against each track's own level, `LevelProfile.voice_floor_db` = `max(S − D, R + 6 dB)` over the whole track: S is the 90th percentile of its live 10 ms frames, R its room level (`estimate_room_and_dynamic_range`, which does not read a gate's plateaus as room), and D is 27 dB plus (the speaker's dynamic range minus 11.5 dB), held between 18 and 36 dB, or 27 dB when the range is not measured ([audio-engineering.md § Detection levels](audio-engineering.md#detection-levels)). Tighten reads raw tracks, so no tighten rule uses a fixed dBFS level; `tests/test_tighten_gain_invariance.py` is the one contract for every detector. Why these numbers: the 27 dB base depth is where the owner-approved -42 dBFS floor sat under the lab speech level (25.3 to 28.6 dB under on the three tracks); 6 dB keeps the floor above a noisy room's flicker and under the 9.5 dB where the breath detector starts, so a kept word's breath never reads as quiet. A dip that misses the floor by at most 3 dB still ends a voice when it is 15 dB deep on both sides (the `ss` of `digress.`); walks started inside 362 host words stopped at dips inside the word 61 times on the floor alone, 73 with 3 dB, 88 with 6 and 105 with any level. With only the gain changed (+12 to -24 dB) every lab voice end and onset stayed within one 10 ms frame. The scan's acoustic active floor sits 40 dB under speech (the deepest lab breath) or 8 dB over the gap's noise estimate, whichever is higher, and the next-onset burst floor 28 dB under the voice floor (room noise there is near -95 dB and flickers by about 10 dB). Level readings that decide audibility report digital silence as -200 dBFS; an -80 dBFS floor once read a gated track's silence as louder than its voice floor.
- **Voice edges do not move with the file start** (`tests/test_tighten_shift_invariance.py`, `tests/test_tighten_approval_agrees.py`). The voice walks and voiced runs read 20 ms frames every 1 ms from the time asked about, not from a grid at file time 0. `next_onset` reads a 10 ms lattice anchored at the filler's end and confirms a rise 20 ms later, so a hum's abrupt end is not a new onset. Pause sounds are read on a grid counted from the recording's first loud sample (a tenth of its own peak), which no edit to words or cuts can move. What still moves, measured on synthetic scenes (examples, not bounds):
  - A change to the loud samples moves the grid: a click or clap in the lead, a DC offset over a tenth of the peak (the file then follows the file-start grid), or a different encoding.
  - The millisecond read of pause sounds needs a decoded recording with no timeline offset and a window of at least three frames; otherwise it falls back to the 10 ms grid. Within 0.5 s of the file's start or end it reads a clipped window. A window widens until a removable sound ends inside it (not past the file's start); any other sound longer than the window has its far edge cut there, 0.4 s or more beyond the query. A sound a cut has clipped on one side is still shortened on its other side.
  - A file stored as `pcm_s16` is re-quantised, which moved pause edges up to about 30 to 70 ms in pinned tests.
  - Whole-recording statistics (level profile, voice floor, room, speech level) stay on the 10 ms grid; a longer lead moves the voice floor by up to 0.96 dB, which can relabel a borderline hit or move a cut by a frame.
  - At 48 kHz a lead that is not a whole number of 16 kHz samples, or at 44.1 kHz one that is not a multiple of 10 ms, decodes a fraction of a sample apart, and a different sample format is a different decode: pause edges moved tens of milliseconds, and one held filler's end 510 ms.
  - A file starting later gives the breath check more context near the start, which can change whether a filler there is skipped as `breath`.
  - Approving a cut shifts the room level by a few hundredths of a dB. A proposal allows for that on collars between words (`PROPOSAL_COLLAR_MARGIN_DB`), not on sound edges or the retained floor, so an approval can still refuse a trim that sits against a sound, or one that keeps exactly the retained floor (0.30 s at `aggressive`).
  - A cut can end a few milliseconds inside a word with a slow attack (1 of 119 filler cuts on a 10-minute scene), and two adjacent fillers with no kept voice between them can become one cut held for review.
  - Approving a whole batch can leave room-tone pad boundaries at different places between leads (up to about 181 ms seen), because the pad sampler reads 10 ms frames from file sample 0. No bound on clip layout is claimed.
- **Padded left edge and breaths.** A padded cut's left edge fades out over `filler_pre_pad_fade_out_ms` (5 ms) with no breath check. Measured on 27 lab left edges (ripple, medium and aggressive, both word timings), none sat inside a complete breath, 20 sat in activity running on into a word and 3 in clear air; the 4 classed breath-shaped were the previous word's release, and the owner approved the 1440.88 one as rendered.
- **Join continuity gate.** With `tighten.join_continuity_gate` (default on), a cut without a pad is scored against the track's own baseline: `fail` skips it, `review` marks `review_required`. The verdict is the worst over edge placements within `join_continuity.edge_tolerance_ms` (3 ms), except that a splice inaudible at the proposed edges passes. A mute is not scored. See [inaudible-cuts.md § Join continuity](inaudible-cuts.md).
- **GUI review loop.** Pending hits are decided in Studio's Review Queue, grouped by kind; **Find more** re-runs the proposal. See [daw-editing.md § Tighten review](daw-editing.md#tighten-review).
- **Waveform boundaries.** With `tighten.inaudible_opt` (default on) proposals snap to quiet points and zero crossings, and a short cut may extend toward the next word, never past `min_word_margin_ms` of it ([inaudible-cuts.md](inaudible-cuts.md)).
- **Adaptive fades.** Each ripple decision gets `crossfade_ms` from `recommend_cut_fade_ms` (a mute stores `filler_pre_pad_fade_out_ms`): it starts from `tighten.crossfade_ms` (25), grows with cut length (fillers up to 50 ms, pauses up to 150 ms) and, across a level jump of `analysis.heuristics.boundary_jump_db` or more, up to 150 ms.
- **Breath co-removal.** With `tighten.breath_handling.enabled` (default on), breath-shaped noise next to a cut is removed with it. A breath is unvoiced noise all the way to the cut, between the track's room tone and speech level, outside every kept word, and 80 to 450 ms long (`edits/breath_detect.py`). A quiet word tail, a word's decay or onset, vocal fry and a sibilant are rejected, because a level band alone cannot tell breath from speech: 82% of such hits on the lab tape were voiced. Some real lab breaths score 0.60 to 0.65 on the pitch probe and stay undetected; the 0.55 gate is kept because quiet voiced speech reaches down to 0.57. Only frames at or above the breath band's floor are probed, because room tone 40 dB under the speech level also scores 0.6 to 0.8 and is not speech to protect. On a splice, both final edges are then kept out of complete breaths, quiet onset and tail included, by shrinking the cut only; an edge in connected activity that is not a complete breath drops the proposal, and so does missing evidence. A pause trim follows its air rule instead. This does not guarantee breath recall or replace listening. Automatic application uses the stored bounds without a second snap.
- **Pause floor.** A long pause keeps original quiet around the cut, starting from `tighten.min_retained_pause_sec` (0.18 s) when another dialogue track speaks in the gap, or `tighten.min_retained_solo_pause_sec` (0.55 s, tagged `:solo`) otherwise. With a current prosody profile the floor is scaled by articulation rate and boundary strength, within 0.10 to 0.90 s. Only quiet that still plays counts: not deleted material, mutes, ignored regions, replays, other media, room-tone beds or pad samples. Ignored words and fully muted speech do not count as a peer's turn; a track muted in the mix still does. If no smaller cut keeps the floor and passes the checks, the pause stays; no pad or silence fills the shortfall.

### Peer speech guard

With `tighten.speech_energy_guard.enabled` (default on),
`edits/speech_energy_guard.py` checks every other dialogue track for speech in the
audio a session ripple would remove (a first look also reads a short pad outside
it), in 10 ms frames, so one short remark can block a long cut. A blocked cut waits
for review (below); with `on_conflict: skip` a blocked word cut is refused, and a
blocked pause trim still waits for review. Peer sound inside a
pause excludes automatic application.

- A peer's speech floor is `max(S − 25 dB, R + 6 dB)` from the audio around the cut, and never under the peer's own audibility floor, so a quiet mic's room flicker is not a voice.
- Which mic is louder (`dominance_db`, so bleed is not taken for a peer) is read on the recordings, each against its own voice level, without balance gains, because a gain is a listening choice. Tracks without a comparable voice level of their own are compared as recorded. Known limitation: the transcription silence check (`SpeechLevels.has_speech`) also leaves the gains out, but does not yet compare against each mic's own voice.
- Where a removed and a retained recording play in the same cell (an overlay), the cell is read from the removed audio alone, so the retained recording's sound does not count as removed and the removed one is not hidden.
- Where the owner's bleed fills a peer's room reference, the peer's own frames decide: a run with no speech pitch and no rise over its quiet is room.
- Where the local audio gives no speech and room contrast, the whole-span level is compared with the peer's voice reach (its audibility floor, no lower than its voice-floor depth, 18 to 36 dB, under its loudest frames). There is no fixed dBFS level.

**Known limit.** Where the owner's bleed fills the reference, a quiet unvoiced peer
sound (a "shh" 28 to 37 dB under the owner's speech) can read as room. Voiced
speech, whispers with any voicing, laughter and inhales still warn, and a steady hum
strong enough to show a pitch peak still blocks.

### Decision: Filler cuts follow the owner's listening rules

<!-- decision
id: D-filler-cuts-by-ear
status: accepted
date: 2026-10-05
decided-by: calebn
evidence:
- 2026-10-16 owner listening rule: judge whether the words sound intact across runs
- #1658 native pad fades and stored pause bounds: https://github.com/calebn/sharecut-studio/pull/1658#issuecomment-6234595553
- #977 owner: uh-huh and mm-hmm are acknowledgments to preserve
- #978 owner: "keep the first phoneme for the word after, plosives will be important to keep all of"
- #978 owner, on a cut that removed all of "we": "not acceptable, just cut the uh"
- #987: a 10 ms fade onto "she" was harsh, so a gradual onset keeps the full fade; the owner judged "like I'm doing again now" one to keep
- #987 lab: filler hits went from 0 to exactly the five the owner approved, none on a kept word or an uh-huh
- #1061, #1075 owner listening check (2026-10-06): starting at the filler's voice approved, removing 330 ms and 310 ms of audible "uh"
enforced-by:
- tests/test_filler_pacing.py::test_apply_auto_edits_preserves_native_pad_edges
- tests/test_source_remove_geometry.py::test_saved_final_bounds_are_not_reoptimized_into_neighboring_media
- tests/test_fillers.py::test_split_uh_huh_is_a_backchannel_skip_not_a_filler
- tests/test_lab_tighten_fixtures.py::test_cut_filler_verdict_gets_filler_hit
- tests/test_fillers.py::test_audio_padded_filler_cut_ends_before_a_plosive_burst
- tests/test_fillers.py::test_gradual_onset_after_a_padded_cut_keeps_the_full_post_pad_fade_in
- tests/test_fillers.py::test_discourse_like_before_subject_pronoun_kept_despite_low_confidence
- tests/test_fillers.py::test_filler_cut_starts_before_the_voice_an_aligner_timed_late
- tests/test_fillers.py::test_filler_pad_is_paced_from_the_span_the_cut_removes
- docs-sync: decision-filler-cuts
-->

Independent runs can choose different edit points. Listen for clipped words
and rough joins. Each run still has to pass the structural and equivalence
checks. Apply the stored bounds and keep the pad's own fades where it meets
the cut. A generic join fade must not overwrite them.

The owner set these rules by listening to the lab tape. Backchannels stay
(**Backchannels are speech**). A real `um` or `uh` goes, alone or not
(**Isolated hard fillers**). The next word keeps its first phoneme, a plosive
stays whole, and a gradual onset gets the full fade-in (**Padded cuts are two
faded edges**). The cut starts at the filler's voice (**Filler left edge**).
A content `like` stays (**Discourse-safe selection**). The pad is paced from
the span the cut finally removes (**Filler pacing floor**, #1074; owner listening
check pending). After #1075 moved the left edge to the filler's voice, the review-only
`like` cut at 16.45 s could still start while `of` was decaying (#1079); `_start_at_filler_onset`
now waits with `recommend_prev_word_lead_out_ms` only when the previous kept word's voice
runs on through the filler word time (`voice_end` finds no break), the proposed left edge
sits in that decay tail, and the filler's own onset is at or after its word time (#1079).
Early acoustic onsets and separated neighbours are unchanged.

### Decision: A guard-blocked filler waits for review

<!-- decision
id: D-guard-blocked-filler-waits-for-review
status: accepted
date: 2026-10-13
decided-by: calebn
evidence:
- #1370 lab (Whisper word times, ripple, light then aggressive apply): one of 20 applied records was a one-track punch, `filler:like:track_local:caleb`, Audra's track only, 1400.01 to 1400.73 (0.72 s), with Caleb speaking over it; aligned word times, ripple: 0 of 43
- Owner trim-mode decision (2026-10-06, #1137): a ripple edit ripples every dialogue track, and cutting another speaker's speech is a warning the user confirms, not a silent local edit
- Operator decision (2026-10-13) on #1370: when the speech guard blocks cutting a filler across all dialogue tracks, it must not auto-apply as a one-track punch; the default `on_conflict` becomes `review`, and `track_local` is deleted because no current product workflow asks for a local punch
- Owner (2026-10-13, amended in place): the editor's own bulk Apply suggested actions and, by default, the pipeline apply a held cut too, rippled across every track, because it is reversible (**Decision: Non-speech sounds get a suggested action**)
- Operator decision (2026-10-13) on #1407, from the same trim-mode decision: approving a guard-blocked filler ripples every dialogue track on a trusted human approval, never as a one-track punch. The suggestion is stored as a session ripple (scope `session`, with the speech it would cut recorded), not as scope `track`
enforced-by:
- tests/test_cut_scope_publication_contract.py::test_an_unknown_conflict_policy_is_rejected_at_load
- tests/test_cut_scope_publication_contract.py::test_the_shipped_and_the_unset_conflict_policy_is_review
- tests/test_cut_scope_publication_contract.py::test_a_guard_blocked_filler_in_ripple_waits_for_review_and_is_never_applied
- tests/test_cut_scope_publication_contract.py::test_mute_mode_ignores_peer_speech_and_needs_no_review
- tests/test_cut_scope_publication_contract.py::test_known_peer_generated_controls_preserve_conflict_policy
- tests/test_speech_energy_guard.py::test_add_remove_decision_over_peer_speech_waits_for_review
- tests/test_filler_pacing.py::test_analyze_candidate_blocked_peer_waits_for_review_as_a_padded_session_ripple
- tests/test_fillers.py::test_a_filler_a_peer_speaks_over_is_a_padded_session_ripple_for_review
- tests/test_approve_guard_blocked_ripple.py::test_programmatic_approval_holds_and_changes_nothing
- tests/test_approve_guard_blocked_ripple.py::test_confirmed_approval_ripples_every_dialogue_track_and_records_no_one_track_cut
- tests/test_approve_guard_blocked_ripple.py::test_programmatic_document_and_mcp_approval_cannot_override_peer_speech
- tests/test_approve_guard_blocked_ripple.py::test_a_mute_a_peer_speaks_over_still_applies_in_place_without_asking
- docs-sync: decision-filler-cuts
-->

The manual-confirmation requirement in this decision is superseded by
[D-manual-cut-intent](filler-cut-quality.md#decision-manual-cut-intent-bypasses-acoustic-vetoes).
Trusted explicit human approval is an acoustic override, including peer speech.
Programmatic calls retain acoustic checks, and both paths retain structural checks.
The complete-effect owner applies this distinction at publication; the structural
checks remain mandatory for both paths.


In ripple mode, a filler that a peer is speaking over is a pending suggestion
marked `review_required` with the reason `:other_speaking:<peers>`. Its intended
operation remains a session ripple, so approval does not silently convert it into
a one-track hole. Programmatic Apply suggested actions and pipeline calls retain
fresh acoustic checks. Trusted interactive Approve or a trusted human gesture can
override acoustic holds, including peer speech, while mandatory structural checks
still apply. MCP and CLI confirmation flags do not establish that intent. The
original programmatic proposal origin remains saved when a human approves it.
`tighten.speech_energy_guard.on_conflict` takes `review` (the default) or `skip`,
which refuses the cut. Any other value, including the removed `track_local`, is
rejected with a `ValueError` when the pipeline config loads. A mute is a track-scope edit by design, so mute mode
never consults peer speech and is unchanged.

### Superseded decision: Pause trims cut only air

<!-- decision
id: D-pause-trims-cut-only-air
status: superseded
date: 2026-10-07
decided-by: calebn
evidence:
- #1055 lab census: 286 of 314 ripple pause trims rejected as breath; 8 of their 572 edges sat in a breath, 147 first edges in air under the breath band, 125 in the previous word's audible tail
- #1179 rounds 1 to 4 each read a track's quiet off one percentile of its frames and drew the line a fixed number of dB over it (3 dB, and a run had to peak 10 dB over). Where sound fills the pause its quiet sits inside that sound, and a fixed margin is right in one room and wrong in every other: a breath 5 to 9 dB over a steady room was cut through, a silent mic with a 40 Hz rumble blocked every trim, a hum or a swinging room lost its air
- Owner rule (#1179): a breath, a voiced decay or any other own sound may be removed whole, but no edge may land inside one, on any track the ripple cuts; thresholds come from each episode's own measurements, never fixed levels, and the lab tape and the test harness are evidence, never tuning targets; losing air is the safe direction; newly allowed pause trims stay review-only
- #1179 round 5 audit (independent lanes): a recording offset by 50 ms, 100 ms or 2 s put an edge 20 ms inside a peer's sound because the peer was read at the trim track's own source seconds; the longest of two shared-pause twins could remove a sound the other track's analysis kept; a room wandering +/-6 dB left 3 of 40 edges inside a breath; a 25 to 110 Hz rumble at -60 dBFS left 13 of 40 edges with breath content above hearing threshold after the render's 80 Hz high-pass; a review filler, a review pause and an auto filler coalesced into one `filler:um:risky` cut
- #1179 round 6 audit: the room was read from the track's own gaps between its words, which in a conversation are mostly its peers' speech bleeding into its mic, and from a 30 s window around each pause, so one stretch read differently under different pauses; the trim track's own lane was read through the trim's source seconds, so a hole, a join, a replayed stretch or a clip from an extra source recording put the edge in a sound it never read; extra-source clips were read from the track's primary file, not the file the render plays; a pad longer than its span lengthened the timeline; nested twins were dropped before the join gate scored the trim that stays, so a trim the gate then rejected took its twin with it; tonal tails at 100 to 130 Hz and beats under the band passed a room read at 160 Hz and up
- #1179 round 7, synthetic scenes with known sounds, 34 scenes with a band or tail or beat sound, 20 trials each (1252 edges; the steady-bed scene `pad:-50` is the named limit, 40 of 40 before and after): edges inside a sound by broadband level 64 before, 0 after; edges audible after the render's 80 Hz high-pass (speech at 80 dB SPL, ISO 226 threshold) 171 before, 13 after, the worst 30.7 dB over threshold before (`tonal_tail:100,1`) and 2.6 dB after (`tonal_tail:130,0.5`); the 38-scene round 5 table: third-octave edges inside excluding the steady bed 37 before, 8 after, and 7 before, 1 after at 6 dB; mean share of the pause kept 0.599 before, 0.548 after (0.663 and 0.638 on the 38-scene table), so round 7 gives up 2.5 to 5 points of air for it
- #1179 round 7, local floor window over the 29 wander, swell and steady scenes (20 trials each): third-octave edges inside a sound 21 at 0.5 s, 11 at 0.35 s, 5 at 0.25 s, 6 at 0.2 s and 5 at 0.15 s, edges audible after the high-pass 15, 7, 3, 4 and 4, at 0.014 less of the air kept from 0.5 s to 0.25 s; with the low band and the sustained-excess rule added, the 0.25 s scenes leave 2 third-octave edges and 1 audible after the high-pass
- #1179 round 7, session fuzz (own-lane holes, joins, replays, offsets, extra sources; 10 classes, 660 cases): 0 edges 30 ms or more inside a placed sound, 0 loud sounds removed, 0 ripple mismatches, 0 asks that landed off the lane. The two classes that replay a stretch of the trim's own lane or play an extra source (180 cases) were the failures in round 6: 21 no-ops, 8 of 159 trims with an edge inside a placed sound, 1 loud sound removed; round 7: 0 of 170, 0 and 0. An extra-source breath at 10.70 s, read from the track's primary file in round 6, now stops the trim at 10.69 s
- #1179 round 7 mutation check (70 single-edit mutants of the room, bands, lane, source, twin, pad and review logic, run against the decision block's test files): the first run left 7 alive; the tests added for them kill 6 (the 7th snaps an edge to the span asked for when the two agree to a microsecond, which changes nothing), and writing the one for the trim track's missing speech level found a crash when nobody in the session has a word
- #1055 lab after round 7, against main at b785b17d6 and round 6: 138 pause decisions at medium (main 8, round 6 120), none auto (light 104, aggressive 160); every non-pause decision identical to main at light, medium, aggressive and mute, and no pause trim is applied by `apply_edits` or Apply eligible (now Apply suggested actions) on either path; 46 candidates dropped as `shared_pause`, each nested exactly in the trim that stays, and no two staying trims overlap (round 6: 8 pairs); R02, the 8.1 dB over threshold peer edge of round 6, is gone, R46 (1010.60 to 1011.07) is 1010.97 to 1011.01, aggressive 83.39 is gone and 87.60 is 87.65 to 87.67; the independent detector (raw stems, a 200 Hz to 4 kHz level over each track's local room) finds 1 edge in a sound of 6 dB or more at medium (round 6: 3), 4.7 dB under the threshold of hearing in every third octave after the high-pass; of the 70 edges any tier flags, 12 stay above threshold after the high-pass, the worst 3.5 dB at 5 kHz (round 6: 8.1 dB)
- #1055 lab turn-taking gaps (the 20 round 5 `other_speaking` candidates that are decisions, 27 in round 6): 0 transcript words inside or straddling a trim, 0 peer onsets inside an edge (round 6: 1); at the 10 turn changes among them the gap the trim leaves between the sounds that bound it is 65 to 520 ms, median 125 ms, 7 under 150 ms (round 6, 12 turn changes: 35 to 1280 ms, median 195, 6 under 150 ms), and between transcript words 340 ms or more, never under 150 ms
superseded-by: D-pause-trims-cut-air-and-apply-when-safe
-->

Superseded on 2026-10-08. This decision held every pause trim for review until the
owner had listened to what it cuts. The owner listened to every round 4 to 7 clip set
and approved them all, and the edges were checked inaudible after the render's 80 Hz
high-pass, so the hold has done its job. What stays: a trim removes only air and no edge
sits inside a sound. What changed: a trim that passes the checks a filler passes now
applies; a trim too small to hear is not proposed; a recording with no words is read from
its own levels; and approving reads what the lanes play now.

### Decision: Pause trims cut only air and apply when they pass the filler checks

<!-- decision
id: D-pause-trims-cut-air-and-apply-when-safe
status: accepted
date: 2026-10-08
decided-by: calebn
supersedes: D-pause-trims-cut-only-air
evidence:
- 2026-10-09 #1212 owner direction: preserve enough of the original pause to keep the beat or leave the trim for review
- Owner listening, rounds 4 to 7 of #1179: every clip set was listened to and approved (round 7: 107 clips), and the edges were checked inaudible after the render's 80 Hz high-pass. The review-only rule of D-pause-trims-cut-only-air held pause trims until then; the owner decided they apply by the rules a filler does
- Owner direction, round 8 of #1179: round 7 proposed 138 trims at medium that removed 62.6 s over about 28 minutes, the median 130 ms, 84 under 200 ms and 102 under a tenth of their pause; "far too many cuts for the time saved", and sound that cannot be told from room tone does not matter. A trim is proposed only when a listener would hear the pause shorten, and audibility after the high-pass (ISO 226, speech at 80 dB SPL), not a detector's flag, is what blocks
- #1179 round 8 audit: a recording that speaks but has no live transcript words took its room from session silence, which holds its own speech. Lab host with his transcript removed in memory: speech-band room -90.7 dBFS and line -83.9 dBFS with the transcript, -84.0 and -67.0 without it in round 7 (low-band line -73.9, then -44.0), -89.8 and -83.0 now (low band -72.6); the mode prior read 4.25 dB of spread for want of a speech level where 1.70 was right. Synthetic conversation scenes with an untranscribed guest, 30 trials, edges audible by the smear-free judge (`gated.py`), round 6, round 7, now: natural speech `guest` 1, 3, 3; `guest:-15` 2, 3, 3; `mid` 1, 8, 1; `nosil` 3, 10, 4; compressed speech 0 in every scene in rounds 6 and 8 and 0 to 9 in round 7. The same scenes with the guest transcribed read 3, 3, 1 and 2 in round 7, so most of what is left is the scene (a third octave at 200 Hz in a word's last 150 ms), not the missing words; `nosil` keeps two more
- #1179 round 8 audit: approving trims one at a time turned many into track-local punches. `approve_edits` re-ran the scope guard, which read the rendered stem (the timeline as it was rendered) at post-ripple seconds, found a peer speaking in what the lanes had made silence, and punched; 50 of 138 flipped in order and each approval still reported one applied. Round 7's 138 trims at medium removed 61.85 s per track together and 30.39, 44.03, 37.93 and 44.46 s one at a time (forward, reverse, two shuffles); read from the lanes, the same 138 remove 61.85 s in all four orders
- #1179 round 8 lab, against round 7: pause trims at light, medium and aggressive 104, 138 and 160 before, 55, 66 and 74 now (49, 72 and 86 dropped as `imperceptible`, a median 70, 60 and 50 ms net of any pad), carrying 90.3%, 88.8% and 88.7% of round 7's seconds (49.97, 54.90 and 58.66 s of 55.36, 61.85 and 66.13); every kept trim has the same id, track, span, pad, scope, fade and boundary mode as in round 7; 55, 65 and 73 apply automatically (49.97, 54.67 and 58.43 s) and 0, 1 and 1 wait for review; every non-pause decision and candidate outcome is identical to main and round 7; the 34-scene synthetic table is identical to round 7 and the 660-case session fuzz has 0 edges inside a placed sound, 0 loud sounds removed and 0 ripple mismatches
- #1179 round 9 audit: at aggressive `approve_edits_tool(apply_all_safe=True)` (the MCP tool has since been removed; the host approves with the Review Queue or `podcast edit approve`) applied nothing and the pipeline held one trim. The trim, 1.08 s of air, never covered a peer's word. A later trim in the same batch needed a 0.3 s pad, and the sampler took its room tone from the nearest quiet run, which lay inside the first trim's span, so the pad replayed that source at the later trim's seam. The first trim then played in two places, mapped to the 11.4 s between them, and the speech guard found a peer's "Uh-huh" in it. Pads now skip source seconds another pending cut still plays. Lab, light, medium and aggressive: `apply_all_safe` and the pipeline each apply every auto pause trim, 55, 65 and 73, with the same seconds lost on every track (49.97, 54.67 and 58.43 s of pause trims); the proposals, and so the kept spans, are unchanged from round 8
enforced-by:
- tests/test_room_model.py::test_a_normal_room_reads_its_median_and_spread
- tests/test_room_model.py::test_what_stands_far_over_the_rooms_median_is_clipped_out_of_the_room_it_is_read_from
- tests/test_room_model.py::test_a_recording_reads_a_spread_no_wider_than_its_own_mode_whatever_its_quiet_holds
- tests/test_room_model.py::test_a_sample_that_is_mostly_sound_reads_the_room_the_tracks_mode_gives_it
- tests/test_room_model.py::test_a_window_of_bleed_with_no_room_in_it_is_one_sound_to_keep_however_tall_it_reads
- tests/test_room_model.py::test_a_room_read_between_the_tracks_own_words_is_bleed_a_room_read_in_the_quiet_is_not
- tests/test_room_model.py::test_a_recording_with_too_little_quiet_falls_back_to_the_low_end_of_its_own_gaps
- tests/test_room_model.py::test_the_conservative_room_stands_at_the_low_percentile_not_the_normals_median
- tests/test_room_model.py::test_runs_of_digital_silence_in_a_live_room_are_not_a_gate_and_do_not_move_the_room
- tests/test_room_model.py::test_a_stretch_gets_the_same_sounds_whatever_surrounds_it
- tests/test_room_model.py::test_a_frame_must_clear_a_line_four_spreads_over_the_rooms_median
- tests/test_room_model.py::test_a_breath_a_few_db_over_a_floor_that_jitters_is_a_sound_the_line_cannot_see
- tests/test_room_model.py::test_a_sustained_sound_with_one_frame_at_the_ceiling_is_kept_whole_though_its_average_is_not
- tests/test_room_model.py::test_a_click_whose_own_frame_reaches_the_ceiling_stays_whole_though_its_average_does_not
- tests/test_room_model.py::test_a_sound_is_traced_out_against_the_room_under_it_not_the_recordings
- tests/test_room_model.py::test_a_mic_that_never_speaks_has_no_speech_to_protect
- tests/test_room_model.py::test_a_narrow_band_reads_a_wider_spread_from_the_steadiest_room
- tests/test_session_air.py::test_a_lane_plays_its_clips_in_timeline_order_and_abutting_clips_are_one
- tests/test_session_air.py::test_a_sound_a_placement_edge_cuts_reaches_a_frame_past_the_edge
- tests/test_session_air.py::test_the_same_stretch_asked_for_in_two_windows_holds_the_same_sounds
- tests/test_session_air.py::test_a_quiet_sound_far_from_the_tracks_speech_is_still_removed_whole
- tests/test_session_air.py::test_a_recording_with_no_duration_in_its_media_is_read_to_where_its_audio_ends
- tests/test_session_air.py::test_a_track_is_read_through_the_decode_the_run_already_holds
- tests/test_pause_air_session.py::test_a_peer_is_read_where_the_ripple_removes_it_when_the_tracks_are_offset
- tests/test_pause_air_session.py::test_material_cut_from_a_peers_lane_contributes_no_sound
- tests/test_pause_air_session.py::test_a_hole_in_the_trim_tracks_own_lane_hides_no_peer_sound
- tests/test_mute_in_place.py::test_apply_prefix_mutes_before_overlapping_remove
- tests/test_source_remove_geometry.py::test_saved_ordinary_remove_leaves_a_replay_of_its_words
- tests/test_pause_reproposal_invariants.py::test_reproposing_over_a_padded_cut_never_double_cuts_or_splits_the_tracks
- tests/test_pause_air_session.py::test_a_replayed_stretch_of_the_trim_tracks_own_lane_is_read_where_it_plays
- tests/test_pause_air_session.py::test_a_clip_from_an_extra_source_recording_is_read_from_that_recording
- tests/test_pause_air_session.py::test_an_extra_source_that_cannot_be_found_is_no_room
- tests/test_pause_air_session.py::test_an_extra_source_is_read_from_its_own_file_not_the_decode_the_run_holds_for_the_track
- tests/test_pause_air_session.py::test_an_extra_source_has_the_speech_level_of_its_own_transcript
- tests/test_pause_air_session.py::test_the_trim_track_needs_a_speech_level_a_peer_without_one_does_not
- tests/test_pause_air_session.py::test_both_tracks_judge_a_shared_pause_the_same
- tests/test_pause_air_session.py::test_a_quiet_sound_is_removed_whole_whichever_pause_asks_about_it
- tests/test_pause_air_session.py::test_the_same_decay_gets_the_same_air_whichever_pause_asks_about_it
- tests/test_pause_air_session.py::test_a_track_whose_gaps_are_its_peers_bleed_still_hears_a_murmur_in_the_quiet
- tests/test_pause_air_session.py::test_a_track_that_speaks_seven_percent_of_the_time_has_a_speech_level_from_its_words
- tests/test_breath_detect.py::test_a_quiet_breath_over_a_steady_room_is_sound_not_air
- tests/test_breath_detect.py::test_a_peers_quiet_breath_over_its_steady_room_is_sound_not_air
- tests/test_breath_detect.py::test_a_slow_decay_into_a_steady_room_is_sound_until_it_reaches_the_room
- tests/test_breath_detect.py::test_room_tone_jittering_over_its_median_is_air_not_sound
- tests/test_breath_detect.py::test_a_breath_whose_fade_crosses_an_edge_stays_whole
- tests/test_breath_detect.py::test_a_quiet_breath_goes_whole_or_stays_whole_never_cut_through
- tests/test_breath_detect.py::test_a_quiet_breath_apart_from_the_words_that_the_trim_starts_in_stays_whole
- tests/test_breath_detect.py::test_a_word_tail_next_to_a_louder_stretch_is_not_cut_partway
- tests/test_breath_detect.py::test_a_dip_of_up_to_30_ms_does_not_end_a_sound
- tests/test_breath_detect.py::test_a_gated_track_keeps_its_word_tails_and_breaths_from_a_pause_trim
- tests/test_breath_detect.py::test_a_pause_trim_keeps_an_untranscribed_voiced_sound_whole
- tests/test_breath_detect.py::test_a_peers_word_inside_the_trim_splits_the_air_as_the_trims_own_would
- tests/test_breath_detect.py::test_a_pause_a_peer_talks_through_is_skipped
- tests/test_breath_detect.py::test_a_peer_breathing_through_the_pause_leaves_no_air_on_its_track
- tests/test_breath_detect.py::test_a_silent_peer_mic_carrying_rumble_never_blocks_a_pause_trim
- tests/test_breath_detect.py::test_a_room_rumble_does_not_hide_a_breath_from_a_pause_trim
- tests/test_breath_detect.py::test_a_rumble_reaching_110_hz_does_not_hide_a_breath_from_a_pause_trim
- tests/test_breath_detect.py::test_a_tail_in_the_low_band_the_speech_band_stops_is_still_a_sound_to_a_pause_trim
- tests/test_breath_detect.py::test_a_breath_over_a_dip_in_a_wandering_room_stays_whole
- tests/test_breath_detect.py::test_a_decay_within_four_db_of_the_room_is_still_its_sound
- tests/test_dsp.py::test_the_band_fades_in_from_100_to_160_hz
- tests/test_dsp.py::test_a_flat_rumble_up_to_110_hz_is_38_db_down_and_frame_levels_never_read_louder_than_raw
- tests/test_dsp.py::test_the_low_band_passes_a_tonal_tail_at_100_to_140_hz_the_speech_band_stops
- tests/test_dsp.py::test_frame_level_noise_is_what_stationary_noise_reads
- tests/test_audio_levels.py::test_band_levels_across_a_block_edge_match_the_levels_of_the_whole_signal
- tests/test_audio_levels.py::test_each_block_of_levels_is_read_once_however_often_it_is_asked_for
- tests/test_shared_pause.py::test_a_trim_nested_in_a_longer_one_on_another_track_is_dropped
- tests/test_shared_pause.py::test_a_ten_millisecond_overlap_does_not_cost_a_trim_its_two_seconds
- tests/test_shared_pause.py::test_a_chain_of_partial_overlaps_keeps_every_trim
- tests/test_shared_pause.py::test_twins_are_compared_on_the_session_clock_not_in_source_seconds
- tests/test_tighten.py::test_two_tracks_quiet_over_the_same_stretch_propose_it_once
- tests/test_tighten.py::test_a_twin_stands_when_the_trim_it_was_dropped_for_fails_the_join_gate
- tests/test_tighten.py::test_a_twin_stands_when_the_trim_it_was_dropped_for_overlaps_an_applied_cut
- tests/test_transcript_cuts.py::test_coalesce_never_absorbs_a_session_pause_into_a_cut_that_is_not_its_own
- tests/test_transcript_cuts.py::test_coalesce_never_chains_a_review_filler_a_pause_and_an_auto_filler_into_one_cut
- tests/test_fillers.py::test_a_pause_trim_that_moved_onto_air_is_labelled_not_held_for_review
- tests/test_pause_policy_public_red.py::test_selected_saved_batch_with_held_pause_restores_bytes_mirrors_and_history
- tests/test_fillers.py::test_only_a_pause_trim_is_cut_down_to_its_air
- tests/test_tighten_hit_flags.py::test_a_pause_trim_that_stays_for_review_is_listened_to_one_by_one_and_never_eligible
- tests/test_tighten_hit_flags.py::test_studio_view_carries_the_same_harsh_and_listen_one_by_one_flags
- tests/test_bulk_pause_review_authority.py::test_bulk_leaves_a_fresh_pause_review_pending_without_writing
- tests/test_benchmark_tighten_smoke.py::test_each_kind_of_decision_stays_within_the_rebuild_bound_alone
- tests/test_fillers.py::test_a_pause_trim_that_fails_a_filler_check_stays_for_review
- tests/test_fillers.py::test_a_pause_trim_is_proposed_only_when_a_listener_would_hear_the_pause_shorten
- tests/test_fillers.py::test_a_pause_trim_is_judged_against_the_silence_a_listener_hears_not_the_tracks_own_gap
- tests/test_pause_policy_bilateral_original_contract.py::test_saved_and_suggested_retain_original_bilateral_air_without_a_pad
- tests/test_tighten.py::test_apply_tighten_decisions_applies_a_pause_trim_that_needs_no_review
- tests/test_tighten.py::test_a_twin_stands_when_the_trim_it_was_dropped_for_went_to_an_acoustic_cut
- tests/test_transcript_cuts.py::test_coalesce_keeps_a_pause_shortfall_pad_apart_from_the_filler_pad
- tests/test_approval_order.py::test_approving_session_cuts_one_at_a_time_removes_what_approving_them_together_does
- tests/test_approval_order.py::test_a_cut_a_peer_now_speaks_through_is_held_not_punched
- tests/test_approval_order.py::test_applying_auto_edits_leaves_a_cut_a_peer_speaks_through_pending
- tests/test_approval_order.py::test_the_approve_tool_refuses_a_held_cut_and_leaves_the_project_as_it_was
- tests/test_decisions.py::test_approve_remove_is_held_when_guard_cannot_resolve
- tests/test_room_model.py::test_a_recording_with_no_words_reads_its_room_where_its_own_levels_pile_up
- tests/test_room_model.py::test_a_recording_that_never_speaks_is_a_room_throughout
- tests/test_room_model.py::test_a_gate_that_holds_a_talker_at_digital_silence_between_its_words_is_its_room
- tests/test_room_model.py::test_a_talker_with_no_room_mode_falls_back_to_the_low_end_of_all_its_frames
- tests/test_session_air.py::test_a_recording_with_no_words_is_not_read_through_the_sessions_silence
- tests/test_session_air.py::test_the_sessions_speech_is_laid_on_the_session_clock_not_the_recordings_seconds
- tests/test_session_air.py::test_a_frame_played_twice_is_silent_only_if_nobody_speaks_at_either_playing
- tests/test_session_air.py::test_a_lane_window_lays_each_placement_where_it_plays_and_is_silent_in_a_hole
- tests/test_session_air.py::test_the_silence_around_a_stretch_runs_from_the_last_word_before_it_to_the_first_after
- tests/test_pause_air_session.py::test_a_trim_says_how_long_nobody_speaks_around_it_and_that_moves_nothing
- tests/test_approval_order.py::test_original_auto_trims_keep_the_intervening_guest_without_replaying_source
- tests/test_approval_order.py::test_the_pipeline_applies_the_same_auto_trims_apply_suggested_actions_does
- tests/test_room_tone.py::test_room_tone_is_not_taken_from_source_a_pending_cut_still_plays
- tests/test_room_model.py::test_a_talker_whose_room_is_a_small_share_of_its_frames_still_reads_the_rooms_mode
- tests/test_room_model.py::test_a_talker_gated_over_a_third_of_its_frames_has_the_gates_silence_for_its_room
- tests/test_room_model.py::test_the_level_of_a_mode_is_the_median_of_its_frames_not_the_middle_of_its_bin
- tests/test_session_air.py::test_a_recording_with_no_words_takes_its_speech_level_from_its_own_levels
- tests/test_pause_reproposal_invariants.py::test_reproposing_over_a_padded_cut_never_double_cuts_or_splits_the_tracks
- tests/test_room_tone.py::test_a_pause_trim_over_source_a_pad_replays_takes_the_pause_not_the_pad
- tests/test_pause_every_stretch.py::test_a_trim_for_every_long_quiet_stretch_and_none_through_a_breath
- tests/test_pause_every_stretch.py::test_the_trims_of_one_pause_can_be_approved_one_at_a_time_in_any_order
- tests/test_pause_every_stretch.py::test_a_listener_does_not_trim_the_talkers_thinking_pauses
- tests/test_pause_every_stretch.py::test_a_listener_stands_in_when_the_talkers_own_trim_is_not_offered
- tests/test_pause_every_stretch.py::test_many_short_quiet_stretches_are_each_trimmed
- tests/test_pause_every_stretch.py::test_a_cut_already_in_the_pause_hides_no_quiet_on_either_side
- tests/test_shared_pause.py::test_a_listeners_trim_goes_when_an_owner_takes_any_of_the_same_air
- tests/test_approve_together.py::test_a_trim_leaves_the_silent_tail_of_another_persons_word
- tests/test_fillers.py::test_a_pause_with_a_source_hole_retains_original_air_or_holds
- tests/test_approve_together.py::test_a_pause_trim_goes_when_a_filler_cut_takes_the_same_silence
- tests/test_approve_together.py::test_a_pause_trim_moves_off_a_filler_cut_that_only_touches_it
- tests/test_approve_together.py::test_an_approval_allows_for_a_sound_edge_that_moved_a_few_milliseconds
-->

A pause trim exists to shorten air, so it removes only air, and no edge of it sits
inside a sound. A trim whose edge sits in sound shrinks to the longest stretch of air
inside it (`pause_air_span` in `edits/breath_detect.py`): a breath, a word's tail, a
voiced decay, a laugh, a word the transcript missed and a peer's onset are each
removed whole or left whole.

Air is a recording's room tone, and the line between room and sound is read from the
recording, never a level chosen in advance, because the right margin belongs to the
room: a dB or two over a steady one, several over one that swings. The module
docstrings of `edits/session_air.py` and `edits/room_model.py` and the band
definitions in `util/dsp.py` describe how it is read. In outline:

- The room is read once per recording, from the frames where nobody in the session speaks, because a track's own gaps are mostly its peers' bleed. The speech level comes from the track's own words, because read over all live frames, a noisy or bleed-filled track would take its floor for speech. A recording with no transcript words is read from its own levels.
- Sounds are read in a speech band (high-passed, so a rumble cannot hide a breath) and a low band around 120 Hz (tonal tails and beats). A sound that reaches 40 dB under the speech level is never removed; a recording whose room line is within 40 dB of its speech holds no air.
- A session ripple cuts every dialogue track, so every track is judged, each through its own lane: holes, offsets, replays and extra source recordings included. A lane that cannot be read is `no_room`.
- A silence belongs to the tracks whose words bound it. A listener's trim only stands in: it keeps the solo floor and yields (`shared_pause`) to any trim of the owner's on the same air.
- Every other quiet stretch of at least `tighten.max_pause_sec` in the same pause that this track's own words bound gets its own trim, marked `:part`. A trim that another track's longer trim covers, within 50 ms, is dropped as `shared_pause`.
- No trim edge sits inside a live word, and a trim keeps off a filler on any track, or another track's repeat, restart, retake or acoustic cut, in the same silence: it keeps the longer side, and is dropped as `replaced_pause` when half of it or less (or no more than the minimum cut length) is left, or what is left fails its checks. On its own track, an acoustic run or a repeat or restart that is not a retake drops the whole trim it overlaps (`acoustic:replaced_pause`), and so does a retake (`retake:overlaps_cut`). This lets the proposals be approved together. Rejecting the other cut does not bring a dropped trim back.
- A trim is proposed only when the time it takes out is at least a tenth of the pause as heard on the session clock (`imperceptible` otherwise; a `:part` trim is exempt from the tenth and held to the minimum cut length alone, since the trims of one pause are heard together). This is a design threshold, not a measured one (`PAUSE_JND_FRACTION` in `edits/filler_pacing.py`).
- A trim that passes the checks a filler passes applies; one that does not stays for review. `:air_edges` only labels an edge that moved more than 10 ms off the paced span. A trim is never merged into a neighbouring cut.
- Approval reads what the lanes play now: the speech guard uses a rendered stem only while it is fresh. It never turns a session cut into a one-track punch. An approval lets an edge reach 10 ms into a sound, because each approved cut moves the room reading a little.
- Narrow the trim to retain enough of the original pause for the minimum beat. If no clean trim can keep that beat, leave it for review. A pause trim inserts no room-tone or silence pad, and `filler_pad_mode` does not change that.

What this means for listening:

- An edge sits inside no sound that rises out of its recording's room in either band, on
  the trim's track or a peer's, and a guard frame clear of the stretch that stays over two
  spreads. What is under that is not seen: the last stretch of a decay within two spreads
  of the room's median (a dB or two in a steady room) is the last thing the rule cannot
  see, and a tonal decay can still be audible in a narrow band under it. In the synthetic
  scenes that is a 160 Hz tonal tail (6 of 20 trims audible after the high-pass, at most 2.1
  dB over threshold) and a slow tail at 120 or 130 Hz decaying half a dB per 10 ms (5 and 2
  of 20, at most 2.6 dB).
- A sound quieter than 40 dB under the speech level may be gone whole (a breath 45 dB
  down between two stretches of air). A sound that reaches that level stays, even
  mid-pause.
- A recording whose room tone sits within 40 dB of its speech (a noisy room, a quiet
  speaker, a busy bleed-filled stretch) gets few or no pause trims. A turn-taking gap
  that a peer talks across gets only the air before and after the talk, never the
  talk: a peer's sound that reaches the ceiling splits the air as the trim's own would.
- Round 7 keeps less air than round 6 for this: 138 pause decisions at medium against 120
  on the lab tape, but the synthetic scenes keep 2.5 to 5 points less of each pause, and
  some trims are shorter or gone (R02). Round 8 proposes fewer still, by dropping the trims
  nobody would hear: 66 at medium, carrying 88.8% of round 7's seconds.

Limits. The rule reads levels, so it can only see what a level shows:

- A bed that is steady under everything the recording shows is the room. The synthetic
  chord 50 dB under the speech (8 dB over the true room, continuous) is air by this
  rule; one within 40 dB of the speech is not (the ceiling). Nothing in a recording's
  levels tells a steady bed from a steady hum.
- Rumble inside the speech band is room. A 100 to 160 Hz rumble at -60 dBFS over a -74 dBFS
  room leaves all 20 of 20 trials with no air (round 6: 17 of 20), none with an edge inside
  a breath; a flat rumble up to 110 Hz is 38.5 dB down and does not reach the speech-band
  levels, though the low band reads what is near 100 Hz.
- A room that wanders gives up air. Its swing over its quarter-second floor is sound, so a
  +/-6 dB wander keeps 0.36 of a pause (round 6: 0.42) and a short pause in one keeps 0.24.
- A room that swings flat through a range, with no peak to read, reads narrow: the upper
  part of the swing is called sound and the air there is given up, which errs toward
  keeping sound.
- Content under 100 Hz that is not tonal, and a tonal sound the low band weights less (80 or
  160 Hz: 7.7 dB down; 60 Hz: 17.4 dB down), reads low. A 100 to 130 Hz tonal tail
  decaying 1 dB per 10 ms left 14 to 20 of 20 trims audible after the high-pass in round 6
  and 0 in round 7; at 160 Hz 11 of 20 became 6. A deep voice's speech level reads 1 to 8
  dB lower in the speech band, so it keeps more sounds whole and reaches the "cannot tell
  air from sound" rule sooner.
- Sounds on a denoised floor. The lab host's floor is denoised: it jitters by 1.7 dB or
  more frame to frame and dips to digital zero. A word's last tail or a breath that stays
  within about four spreads of it and under 80 ms is the floor to any level rule. Six edges
  on five of the 138 trims at medium sit there by the verifier's own-track detector (two
  inside a word's tail, four in a fade), each with the detector's wide-band reading at most
  0.2 dB over the room; measured in real renders (speech at 80 dB SPL, ISO 226 threshold,
  after the render's 80 Hz high-pass) all six are below threshold in every third octave
  (-1.5 to -9.2 dB at the worst band). Over all 70 edges any detector tier flags at medium,
  12 sit above threshold, the worst 3.5 dB at 5 kHz (the end edge of the trim at 12.92 to
  13.00 s, 800 ms after a word and 1.26 s before the next, flagged by the full-band 3 dB
  tier alone) and 1.5, 1.1, 1.0 and 1.0 dB at the next four. Lab detectors also disagree
  about quiet air on that floor, which wanders by 10 dB. A detector flag on an edge that is
  inaudible after the high-pass is not a defect. The round 7 aggressive flag at 1183.60 to
  1183.71 (+5.4 dB at 635 Hz, the host's end edge) sits 170 ms after a decayed word in room tone
  (speech-band levels of -89 to -91 dBFS against a room of -91), with a 20 ms bump 9 dB over
  the room on the removed side: both
  32 ms sides read under the ISO 226 threshold at 635 Hz (about 0 and -10 dB SPL against
  3.0), and that 110 ms trim of a 1.10 s pause removes a tenth of it, so round 8 does not
  propose it.
- A track with its audio unreadable or its extra source missing is skipped as `no_room`,
  not guessed.
- A recording with no words reads its own speech level from all its frames, so a talker
  who speaks under a tenth of the time keeps every sound whole, and one whose room is
  within 40 dB of its speech gives up its air as a transcribed one does. Untranscribed
  speech also bleeds into the other mics' session silence, which a transcribed peer's room
  reads through its 5th percentile; the lab host's peers are gated and read digital zero.
- The pause a trim is judged against is bounded by words. Untranscribed speech does not
  shorten it, so a trim beside an untranscribed talker is judged against a longer pause
  than a listener hears and may be dropped as `imperceptible`; it never makes a trim that
  would be proposed otherwise.

Listened: the owner listened to every #1055 round 4 to 7 clip set and approved them all (round 7: 107 clips); every kept round 8 trim has the span of a round 7 trim.

### Decision: Suggested cuts are placed to avoid bad edges

<!-- decision
id: D-suggested-cuts-avoid-bad-edges
status: accepted
date: 2026-10-18
decided-by: calebn
evidence:
- owner, 2026-10-18: "Shouldn't we suggest cuts that are placed to avoid those issues?"
manual-review: calebn listens to suggested cuts on real recordings
-->

A suggestion moves its edges to a clean place, or is dropped, in preference to being proposed and then held. Some cuts are still held for review, as described above.

## Non-speech sounds

Laughs, breaths, mouth sounds, false starts and short vocalizations sit between
words. Whether to remove one is often an editorial call that no detector can
settle: the same burst can be a laugh or a sharp inhale, and a real laugh can
still be worth trimming. This section sets what the tools suggest for them.

### Decision: Non-speech sounds get a suggested action, not a cut-or-keep verdict

<!-- decision
id: D-non-speech-sound-actions
status: accepted
date: 2026-10-13
decided-by: calebn
evidence:
- #1355 owner listening (2026-10-13): cut mouth sounds, abandoned word starts and short vocalizations; keep laughs and playful vocal phrases such as "boop boop boop boop"
- #1365 owner listening on nine clips the burst-run laugh detector in #1428 read as laughs (2026-10-13): five were laughs; the other four were a retracted word start, a breath between two words, a breath before a word, and a sharp inhale before "um", three of which the owner would cut
- #1365 owner: these are "judgement calls that should just be brought up or flagged during editing", with probably no strict rule that gets them right
- Owner (2026-10-13): keeping laughter is usually good, though at times it can make another speaker hard to hear
- Owner (2026-10-13) accepted common podcast-editing practice as the basis without citations: keep laughter, lower a laugh that covers another speaker on that speaker's own track, lower or shorten breaths rather than remove them all, cut false starts, keep some hesitations for rhythm
- Owner (2026-10-13): a user who wants a quick result applies the suggested actions in bulk instead of reviewing each one, and can change any single decision later; bulk apply is "as low risk as labeling cause it's not permanent"
- Owner (2026-10-13), #1062 scope: a word-like acoustic span is labelled "possible missed word" with default Leave, not rejected, so the label can never hide a proposal
- Owner (2026-10-13): the pipeline applies the suggested actions by default, "it's low risk and could potentially save the user a lot of time"
enforced-by:
- tests/test_sound_actions.py::test_every_row_uses_a_known_action_and_every_case_kind_has_a_row
- tests/test_apply_suggested_actions.py::test_one_step_cuts_lowers_and_leaves_each_by_its_own_action
- tests/test_apply_suggested_actions.py::test_one_sound_can_change_after_the_batch_without_undoing_the_others
- tests/test_apply_sound_actions_step.py::test_the_defaults_apply_sounds_without_turning_tighten_on
- tests/test_apply_sound_actions_step.py::test_the_step_acts_on_sounds_and_leaves_spoken_proposals_pending
- tests/test_apply_sound_actions_step.py::test_with_tighten_off_the_scan_skips_the_word_probe
- tests/test_apply_sound_actions_step.py::test_with_tighten_on_but_analysis_not_run_the_step_ignores_stale_proposals
- tests/test_apply_sound_actions_step.py::test_a_rerun_does_not_relower_a_lower_the_editor_removed
- tests/test_apply_sound_actions_step.py::test_a_rerun_does_not_propose_a_left_sound_again
- tests/test_session_timeline.py::test_same_source_overlaps_count_a_lowered_span_as_audible_but_not_a_mute
- tests/test_acoustic_gap.py::test_coalesce_keeps_a_likely_laugh_apart_from_a_pause_or_filler_beside_it
- tests/test_decided_sounds.py::test_a_proposal_is_decided_only_when_it_and_a_record_cover_each_other
- tests/test_decided_sounds.py::test_the_source_id_matches_the_way_apply_lower_matches_it
- tests/test_decided_sounds.py::test_dropping_decided_sounds_keeps_speech_edits_and_applied_rows_beside_them
- tests/test_apply_suggested_actions.py::test_an_unreadable_peer_check_leaves_the_sound_pending_not_recorded
- tests/test_apply_sound_actions_step.py::test_a_runner_run_does_not_trust_the_analysis_log_of_an_earlier_run
- tests/test_speaker_split.py::test_reopening_a_span_inside_a_lowered_region_keeps_its_gain
- tests/test_acoustic_gap.py::test_a_laugh_like_run_is_proposed_and_flagged
- tests/test_acoustic_gap.py::test_a_likely_laugh_is_held_for_review_and_named_in_the_summary
- tests/test_acoustic_gap.py::test_a_span_the_model_hears_as_a_word_is_flagged_held_and_named_in_the_summary
- tests/test_acoustic_gap.py::test_a_span_the_model_hears_as_a_hesitation_is_proposed_unflagged
-->

Each non-speech sound or disfluency a detector finds is a pending proposal with
a label in plain words (for example "likely laugh" or "breath") and one
suggested action:

| Action | What it does |
| --- | --- |
| **Cut** | Removes the sound under the filler rules above (ripple or mute). |
| **Shorten** | Removes part of a long sound and keeps its start, under the same edge rules. |
| **Lower** | Turns the sound down on its own track for its span and leaves timing alone. |
| **Leave** | Keeps the sound. It stays listed with its label so the editor can choose another action. |

Default action by kind:

| Kind | Default | Note |
| --- | --- | --- |
| False start or abandoned word | Cut | |
| Hard filler (`um`, `uh`) | Cut | The filler rules above apply. The editor keeps some for rhythm. |
| Mouth click or smack in a gap | Cut | Target only: no detector produces it yet, so it has no row in the policy table (`edits/cut_policy.py`). |
| Breath | Leave | Target only: no detector proposes breaths, so there is no policy-table row. A long breath between sentences may be suggested as Shorten. A breath next to a cut can still go with it (**Breath co-removal**), and no edge falls inside a breath. |
| Laugh | Leave | When it overlaps another speaker's words on another track, Lower on the laughing track for the overlap. |
| Backchannel (`mm-hmm`) | Leave | Target only: backchannels are never proposed (they are counted as `backchannel:{phrase}` skips), so there is no policy-table row. Lower when it covers another speaker, as for a laugh. |
| Playful vocal phrase | Leave | Target only: no detector produces it yet, so there is no policy-table row. |
| Possible missed word | Leave | An acoustic span the project's Whisper hears, alone, as a word. Detection is by listening, not by shape (§ Key parameters reference, "A possible missed word is flagged"). A real word is never cut by a default action. |

The rules that follow from it:

1. **Detection labels and suggests. It never hides a proposal.** A wrong label
   then costs one click instead of a missed cut. On the #1365 clips a detector
   that hid laughs would have hidden three sounds the owner wanted cut.
2. **The editor decides, one at a time or all at once.** Each suggestion can
   be reviewed alone. One bulk action, **Apply suggested actions**, applies
   every pending suggestion's own action in one undoable step: cuts and
   shortens are cut, lowers are lowered, and leaves are marked kept.
   Because every applied action is reversible, a bulk apply is as low risk as
   a label, so it includes suggestions the speech guard holds for review: the
   editor asked for them by pressing the button. Such a cut ripples every
   dialogue track, never one, and the result names how many cut over another
   speaker so the editor can check them first. Every applied action stays
   editable afterward: the editor can change one sound's action (for example
   Cut to Leave) without undoing the rest.
3. **The pipeline applies them by default.** A pipeline run proposes the
   non-speech suggestions and applies them as Apply suggested actions would,
   held cuts included, in one undo step, and its summary names what it applied
   and how many cuts went over another speaker. The `apply_sound_actions` step
   does this on `tighten.apply_non_speech` (default `true`), independent of
   `tighten.enabled`; set it `false` to leave the suggestions pending. It acts
   on the non-speech kinds only. Filler, pause, repetition and restart
   proposals keep their own gate: they apply only through the tighten steps,
   behind `tighten.enabled`, and a cut the speech guard holds there still waits
   for review. The step uses the proposals already on the project only when
   `analyze_fillers_pauses` completed earlier in the same run. Otherwise
   (`--from apply_sound_actions`, `--only`, or a skipped analysis) it scans for
   sounds itself, because the proposals left by an earlier run are stale. A
   proposal never merges a laugh or unclear sound with a pause or filler cut
   beside it: review-only proposals stay apart in coalescing
   (`_keeps_independent_review`).
   Apply suggested actions records every sound it lowers or leaves in
   `editorial.sound_actions` (track, source, span, action). Keeping a sound (Keep in the
   Review Queue, or rejecting or dismissing its suggestion) records it as left. Only the
   `apply_sound_actions` step drops decided sounds; `analyze_fillers_pauses`,
   `propose_edits` and Studio still list them as pending. The step drops a
   pending sound when one record and the proposal each cover at least 75% of
   the longer of the two, on the same track and recording (equivalent source
   ids, as Lower matches a clip), so a re-run does not lower a sound again or
   leave one again, and a lower the editor removed by hand stays removed. A
   proposal that reaches well past a record keeps its fresh part. The record
   survives that removal and goes only with History Undo of the batch. A laugh
   whose peer-speech check cannot read audio is held pending and reported, never
   recorded as a leave.
4. **A laugh over someone else is a level problem.** Each speaker has a track,
   so lowering the laugh keeps both the laugh and the other speaker's words.
   Lower reuses the per-track attenuation bleed handling already uses. A lowered
   span still plays, so no later check treats it as silence: the same-source
   overlap check counts it as audible, and only a mute (no `gain_db`) is skipped
   as `already_muted` or counted as muted.
5. **One table, not a detector per sound.** Adding a kind adds a row to the
   table and to its one table-driven test. Owner verdicts on clips are evidence
   for the defaults, never targets to tune a threshold against.

Shipped today: the labels "Likely laugh" (#1365) and "Possible missed word" (#1062), not the table. Hard fillers, backchannels and acoustic gap
runs behave as described elsewhere in this doc. The table of kinds that are
produced today is `_SOUND_ACTIONS` in `edits/cut_policy.py`; rows marked "Target only"
above have no producer and no row.

## Mute vs cut

`tighten.edit_mode` (default **`ripple`**) proposes `REMOVE` edits that apply as a
session ripple. `edit_mode: mute` (config, `podcast propose-edits --edit-mode mute`
or `propose_edits(edit_mode="mute")`) proposes `MUTE` edits instead: the same filler,
repeat and acoustic candidates (no pause trims), but applying one writes a mute region
on the clip and moves nothing. The timeline keeps its length.

### Decision: Ripple by default; mute in place for timing-locked work

<!-- decision
id: D-mute-in-place-opt-in
status: accepted
date: 2026-10-06
decided-by: calebn
evidence:
- #1024 owner: "Mute stays opt-in for timing-locked work."
- #1024 owner: "A mute should honour the existing `tighten.filler_pad_mode`"
- #1065 owner direction: "silence in place is for timing-locked work, with the gap filled the way a cut's gap is"
- #1065 owner listening on 9 A/B clips: 6 approved; 2 started mid-um (fixed by #1075), 1 was bleed (#1071)
enforced-by:
- tests/test_mute_in_place.py::test_approved_mute_is_filled_like_the_ripple_pad
- tests/test_mute_in_place.py::test_approved_mute_fades_like_a_padded_cut
- tests/test_mute_in_place.py::test_invalid_edit_mode_falls_back_to_ripple
- tests/test_fillers.py::test_a_mute_fades_each_edge_against_fill_so_the_join_gate_skips_it
- docs-sync: decision-filler-cuts
-->

Ripple stays the default. Mute keeps the timeline length for work locked to
picture or other timing, and fills its gap the way a ripple pad fills a cut
(**Fill, not hole** below). The fill default is room tone (**Decision: Room tone
is the default fill** below).

**A mute is two faded edges on one track, not a splice.** The clip fades out over `filler_pre_pad_fade_out_ms` up to the cut and, after it, back in over the padded cut's adaptive fade-in, with the padded cut's next-onset rule, so the cut itself is silent end to end; the stored region is the cut widened by those fades. A fixed 5 ms ramp would start the next word abruptly: on the lab tape three of six word fillers resume into sound 10 to 28 dB under speech, where 92 to 120 ms is recommended. In addition to the padded checks:

- **Breaths stay whole.** A mute edge never chops a breath and a mute never removes one (a span at least half breath is dropped as `breath`). Unlike a splice, an edge may sit in other connected sound; the splice rule dropped all six lab word fillers.
- **An acoustic run that runs into a kept word is that word's sound** and is dropped as `voiced_edge` or `kept_voice`. A word filler keeps a `:voiced_edge` review flag, since the transcript says the voice is the filler.
- **A mute must silence something audible.** Audio under the track's voice floor is dropped as `inaudible`.
- **Peers do not matter.** A mute touches one track. The checks for whose voice the audio is (the word's `audibility_status`, read at the pair's [copy lag](transcript-reconcile.md#words-are-judged-at-the-copy-lag-1052), and the acoustic scan's peer test) still run.

**A valley between an untranscribed sound and the next word.** An untranscribed
`uh` can decay into the next kept word through a valley far above the voice floor
(lab 646.89: 13 dB under speech, 19 dB deep, 14 dB over the floor). For an acoustic
run the walk may stop at a valley 10 dB deep on both sides, only when the sound from
the cut start to it is one hum: a single burst of level that does not step up
(`is_one_hum` in `edits/word_onset.py`). A dip alone is not a boundary, since words
dip inside themselves; without the one-hum test the rule proposed cutting `an|to` out of
`antonia`. Limits:

- A sustained first syllable of a word also reads as one hum (caleb 1406.70, `And.`), and no audio-only measure tried told it from an `uh`. It stays review-only, labelled "Possible missed word" when the word probe hears one. Measured by dropping words from the transcript, this admitted 0 of 66 fixture words and 2 spans on one LibriSpeech clip.
- In ripple mode only the two splice checks stand in its way (breath protection where a detector backend confirms it, and the join continuity gate); such a proposal is review-only.
- The mirror case is not covered: a kept word decaying into an untranscribed filler still holds the filler's start as the word's voice.
- The 10 dB depth has not been set by the owner's ear, so there is no decision block.

On the lab tape, before the mute checks, dropping the splice checks alone proposed
222 hits, 203 of them acoustic runs; heard and measured, those were 112 runs into a
kept word, 26 breaths or breath-like noise, 22 quiet sounds, 6 bleed, 9 missed words
or laughs and 28 vocal hesitations. With the checks, mute mode proposed 53.

**No gap to keep.** Pacing shrinks or drops a ripple cut so the flanking words keep
`min_gap_after_filler_sec`. A mute closes nothing, so pacing never shrinks or drops
it (acoustic runs are muted whole). The pad expansion still sets a word filler's
span. Pause candidates are skipped, since muting a pause changes nothing; use ripple
to shorten dead air.

**Fill, not hole.** Dialogue editors fill a gap with matching room tone, because dead
air on a track with a noise floor reads as a dropout. With
`tighten.filler_pad_mode: room_tone` (default), approval picks a sample once and
tiles it under the muted region, crossing the clip's fades. `silence`, or a track
with no usable sample, leaves digital silence. Exact-range mutes stay silent.

**A mute-mode cut whose span is already fully muted is not proposed again**
(`already_muted`). A span only partly muted still is. Approval removes the decision and the word stays in the transcript, so only the clip's mute regions record that it was muted.

After apply, the pending row is archived and the hole lives on the clip. Restoring it
(`revert_applied_edit_tool`, or History undo) is described in
[nl-editing.md § Restore an applied edit](nl-editing.md#restore-an-applied-edit).
Filler mutes are clip-local; Levels automation stays on `mix.automation_envelopes`.

**Where room tone comes from.** A ripple pad, an approved mute and a room-tone fill
all ask one sampler (`engines/room_tone.py`). A recorded `track.room_tone` bed, or
one that `extract_room_tone_beds` cut from the track's own audio, wins when it can be
read, is not digital silence and has a stretch that passes the bed checks, at
least 3 s long or the whole live bed when that is shorter. Otherwise the sample comes from the track's own audio. Word times
are not consulted, because a transcript gap can hold speech the transcript missed.
`fill_with_room_tone_tool` fills gaps between clips. A range fill
that places nothing is refused: `no_source` when a gap found no room tone to
sample (the message names the cause), `nothing_to_fill` when the range holds no
gap between clips wider than the join tolerance. `range_incomplete` means the MCP
tool got only part of `track_id`, `start_sec` and `end_sec`.

A sample from the track's own audio must pass these (`engines/room_tone_floor.py`,
whose docstring gives the reasons):

| Rule | Value |
|---|---|
| Noise floor | 10th percentile of the track's live frames |
| Speech level | 90th percentile of the frames more than 10 dB above the floor |
| Gated track | No room tone when closed-gate frames outnumber live frames within 10 dB of the floor; its gaps already are silence |
| Quiet run | Every frame live and within 10 dB of the floor, less 0.15 s at each end that meets louder audio or gate silence; at least 0.25 s (or the request, if shorter) |
| `above_floor` | Window RMS at most 6 dB over the floor |
| `near_speech` | Window RMS at least 15 dB under the speech level |
| `voiced` | Silero speech probability under 0.5 and no voiced periodicity near speech level |
| Pending cuts | A pad does not replay source that another pending cut still plays, or approving that cut would remove everything between the two places |

It must also not be another speaker's voice reaching this microphone, which sits
near the floor and passes every level check: the sample's level envelope is compared
with each peer's (`engines/room_tone_bleed.py`; music and SFX tracks are not peers).
Among passing windows the nearest one with every peer quiet wins, else the one under
the quietest peer. What the bleed check misses, measured on synthetic scenes
(`scripts/benchmark_room_tone_bleed.py`, 10 seeds): it rejects 64% to 70% of windows
holding audible bleed at 0.25 s, 73% to 80% at 0.5 s, 78% to 86% at 1 s, 83% to 90%
at 2 s, 90% to 96% at 4 s, 85% to 88% at 8 s and 81% to 91% at 15 s. It rejects up
to 9% of clean windows. It cannot catch bleed well behind the peer (at 40 ms, at most
28%), and the figures are optimistic: one stretch of read speech, synthetic scenes
and overlapping windows. A single correlation bar of 0.5 misses most bleed from 2 s up.

A sample shorter than the gap is tiled in equal, crossfaded tiles (a span under
about 0.71 s is butt-spliced); the pad's outer edges fade 10 ms. A recorded sample replays at most twice when the track offers a
longer clean one. When a fill would replay more than 1 s of a **steady** room, noise
synthesised to that room's spectrum and level replaces it (`engines/room_tone_synth.py`),
because listeners hear noise that returns within seconds; a room with swelling levels
or an audible tone keeps the recorded tiles. The 1 s and twice limits are
judgments, not measurements. Spectral flatness is not a check: on the lab tape the
room's flatness overlaps voice and bleed.

A track with no passing window keeps a silent pad or mute. On a live room that is a
digital hole, and the operator accepts it so the cut lands. On the lab tape
a picker without these checks chose 39 of 69 samples within 30 dB of speech; this one's
picks on Caleb's track sit -3.0 to +6.5 dB from his floor. The 0.15 s edge guard matters:
without it 36 of 42 mute fills started or ended within 50 ms of louder audio.

**Room tone is picked once per recording.** Picking live costs tens of seconds per cut
on a long tape, so ingest records a pool of passing samples per dialogue track
(`engines/room_tone_pool.py`), renewed when the recording, a peer or the alignment
changes. A preview and an approval must use the same sample, so while a pool is
missing they wait for it: the host's preview up to 8 s and a guest's not at all
before answering "Measuring room tone…", Approve up to 60 s before refusing. Both
refusals are `room_tone_measuring` (HTTP 503, `Retry-After: 2`). The player asks
again for up to 3 minutes. When Studio can queue an approval, it sends it with
`client_retries=true`, and the server waits 1 s instead. On that refusal Studio keeps
the approval queued, shows it as waiting and resends it after `Retry-After`. Any other
failure ends the waiting state and is reported like any queued command's. The CLI
waits as long as ingest does. A pool that cannot be queued or recorded leaves the pick
live.

### Decision: Room tone is the default fill

<!-- decision
id: D-room-tone-default-fill
status: accepted
date: 2026-10-06
decided-by: calebn
evidence:
- 2026-10-06 owner: room tone is the default pause fill, so `tighten.filler_pad_mode` defaults to `room_tone`
- #1054, #1114 the sampler picks only a steady stretch at the track's floor
- 2026-10-13 #1212, #1369 held a ripple pad over a live room with no sample as `pad_unavailable`
- 2026-10-13 #1393 operator reversed that (amended in place): a cut lands with a silent pad on any track with no room-tone sample, because the operator prefers the cut to land over being held
enforced-by:
- tests/test_filler_pacing.py::test_filler_pad_mode_defaults_to_room_tone
- tests/test_filler_pacing.py::test_shipped_defaults_fill_pads_with_room_tone
- tests/test_room_tone.py::test_a_live_track_with_no_room_tone_gets_a_silent_pad
- tests/test_room_tone.py::test_a_gated_track_keeps_its_silent_pad_while_the_live_track_gets_room_tone
- tests/test_room_tone.py::test_room_tone_is_not_taken_from_source_a_pending_cut_still_plays
- tests/test_pause_reproposal_invariants.py::test_reproposing_over_a_padded_cut_never_double_cuts_or_splits_the_tracks
- tests/test_room_tone.py::test_a_lane_problem_reads_as_a_sentence
- docs-sync: decision-filler-cuts
-->

A ripple pad and an approved mute fill with the track's room, because dead air
on a track with a noise floor reads as a dropout (**Fill, not hole**). The
sampler (**Where room tone comes from**) takes only true room floor. A track
with no such stretch keeps a silent pad, and so does an approved mute. On a
track gated to digital silence, such as a Zoom-gated track, that matches the
room. On a live room it leaves a hole of digital silence that can read as a
dropout; the operator accepted that on 2026-10-13 (#1393) so the cut lands
instead of being held, reversing the #1369 hold. Set
`tighten.filler_pad_mode: silence` for a hard gap on every track. Any other value is rejected
when the config is loaded, with an error naming `silence` and `room_tone`.

### Decision: A cut plays the room tone it was bound to

<!-- decision
id: D-bound-pad-pick
status: accepted
date: 2026-11-24
decided-by: calebn
evidence:
- #3600 item 4, owner: "a cut should sound the same each time"
- Lab (daniela-v2 clone): with 8 neighbouring pads applied first, 196 of 198 pool picks changed, because the pick ranks away from the pads played within 120 s and seeds its tiles from the pad's timeline position
enforced-by:
- tests/test_bound_pad_pick.py::test_a_bound_cut_plays_the_same_pad_whatever_applied_before_it
- tests/test_bound_pad_pick.py::test_a_cut_lays_the_same_tiles_whatever_moved_it_on_the_timeline
- tests/test_bound_pad_pick.py::test_the_preview_copy_and_the_later_approve_play_one_pad
- tests/test_bound_pad_pick.py::test_cuts_bound_together_play_different_samples
- tests/test_pad_settled.py::test_a_pass_that_skips_settled_cuts_binds_what_laying_them_all_binds
- tests/test_project_upgrade.py::test_a_v0_1_2_pending_padded_cut_still_applies_and_binds_fresh
-->

**Bound pad pick.** A padded cut's room tone is picked once and kept on the pending
edit (`EditDecision.bound_pad`, `edits/pad_binding.py`). Each lane keeps the sample it
plays (its own audio, the recorded bed or a synthesised file), the seam and request the
pick answered, the seed that orders its tiles, and a digest of what the pick read (the
track's pool, bed, synthesis parameters and recording). `bind_pending_pad_picks`
(`edits/pad_binder.py`) makes the pick whenever pending cuts are proposed or edited
(`EditService`): it lays the pending padded cuts one after another on a private copy, later
source first as an approve does, so a pad ranks away from the pads the cuts after it already
play and no two nearby pads share a sample. A cut whose binding laying the rest can't change is
not laid again (`edits/pad_settled.py`): its seam is read from the clips around it, and only the
cuts within the 120 s that a fresh pick listens to are laid with it. A preview, which approves the edit on a scratch
copy, and every later approve then play that sample, whatever else was approved before.
A binding is used only while the cut's geometry (track, span, gap, scope, reason) is the one it
was bound for, the lane's seam, request and digest still match, and its own-audio sample is not
source another pending cut plays; anything else picks fresh, as an unbound cut does. Binding
never changes the pick rule, a mute fill (which is source-pure) or the pad's edges.

## Risk model

`assess_cut_risk` in `edits/cut_quality.py` adds to a candidate's score for:

| Signal | Applies to |
|--------|------------|
| Low boundary-optimizer confidence | every cut |
| Within `inaudible_cuts.min_word_margin_ms` of kept words | every cut |
| Low confidence on the cut (under `tighten.min_filler_confidence`) | cuts that carry a confidence (word fillers, repeats, restarts, retakes, acoustic runs) |
| Harsh level jump at either edge | splices only |
| Cut shorter than 20 ms | every cut |

When the score reaches `tighten.max_cut_risk_score` (default `0.65`), the cut is
skipped if `leave_in_if_risky` is true, or else kept as `review_required` with
`:risky`.

## Render joins

Dialogue cuts default to **fade joins** (`join_in_mode=fade`): each clip is placed on
its own with a short fade. Join fades written automatically (`fade_joins`, Smooth
all joins, approve-time joins) are capped by the episode's **Longest automatic join
fade** (default `render.join_fade_max_ms`, 40 ms) and never shorten a longer one;
approve-time pad and pause fades keep their own config bounds, and a fade set by hand
is bounded only by its clip.
The cap is a taste limit, not a length guard: render clamps each fade to its
segment, and a crossfade borrows from the recordings, so a longer fade changes
neither the stem length nor the join timing.

**Placement.** Every clip plays at its timeline start, and a windowed render is
the same span of the stem. A track whose recordings do not share one sample rate,
or run above 192 kHz, keeps float placement with sample-rounded delays, and there
a window and the stem can differ by one sample. When render rules change, bump
`RENDER_SEMANTICS_REV` (`engines/timeline_render.py`) so cached stems and play
segments re-render.

**Crossfade** (`join_in_mode=crossfade`) is opt-in (`set_clip_join_tool`, which also
sets the fades the overlap needs, or `crossfade_joins_tool` for music beds;
`set_join_mode_tool` changes the mode alone). It blends centred on the seam, borrowing
from each recording past the cut, so the timeline does not shorten
(`render.crossfade_curve`, default `tri`). Where there is not enough audio to borrow,
it plays the stored fades. `join_in_mode=cut` is a hard join.

Every gap plays as the silence the timeline shows. A gap of at most 50 ms
(`JOIN_GAP_TOLERANCE_SEC`) still counts as a join for editing, but only clips that
touch are blended, and an edge facing such a gap gets at least a short declick fade.
See [inaudible-cuts.md](inaudible-cuts.md).

### Decision: Edit pads use recorded room tone first, then tone from the quietest part

<!-- decision
id: D-pad-tone-recorded-then-quietest
status: accepted
date: 2026-10-29
decided-by: calebn
evidence:
- #2265
- #2680
- owner, 2026-10-29: recorded room tone first, otherwise "create some from the quietest part of the track"
enforced-by:
- tests/test_room_tone.py::test_recorded_room_tone_bed_is_preferred_over_track_air
- tests/test_room_tone.py::test_unusable_bed_falls_back_to_track_air
-->

A pad is filled from the track's recorded room tone when it has a usable bed. Otherwise the tone is taken from a quiet stretch of the track itself.

## CLI / MCP

- `podcast propose-edits` / `propose_edits` propose cuts with optimized boundaries and `crossfade_ms`; nothing is applied. An agent's apply waits for the host's approval, and so does an agent's propose that would drop existing decisions, unless the host turned agent review off; a propose that replaces nothing runs at once. MCP returns `{operation, edits, skip_counts, summary}`; the CLI prints the summary (`--json` for all of it).
- Re-proposing (CLI, MCP or **Find more**) replaces the pending generated filler, pause, repeat, restart and acoustic hits, including flagged and nudged ones. Manual, NL and focus edits stay, as do applied acoustic, repeat and restart proposals and applied review-flagged filler and pause cuts.
- A generated hit's id comes from its track, kind and target source span, not its cut edges or flags, so an Ask thread stays attached when analysis moves them; an edit that moves the targeted span gives a new id. A hit whose id an existing decision holds is skipped (`same_hit`).
- `podcast apply-edits` / `apply_edits` apply the pending `filler:` and `pause:` cuts that need no review, as the `ApplyAutoEdits` command, which an Editor link may also run. A cut that fails the checks made at apply time, such as one that would now cut other speech, stays pending.

`skip_counts` explains what was not proposed. A rejected candidate is counted under
one reason, the earliest check it fails. Analysis rejections of acoustic runs,
repeats, restarts and retakes are prefixed `acoustic:` (except
`scope_unavailable`).

| Reason | The candidate |
|---|---|
| `discourse:{token}`, `backchannel:{phrase}` | was a content word or an acknowledgment left in |
| `filler:language_unsupported` | used the English word list on another language |
| `kept_word:{word}`, `kept_voice`, `filler_onset`, `next_onset` | could not be removed without taking a kept word |
| `breath`, `voiced_edge`, `unsettled_edges` | had an edge that could not be left in a safe place |
| `too_short`, `bounds`, `reparandum`, `pacing` | was too short, moved off its target, or could not keep the minimum beat |
| `inaudible` | would mute audio already under the voice floor |
| `not_owner` | is a peer's bleed (acoustic: its gap borders a word that is) |
| `scope`, `scope_unavailable` | is a word cut spoken over by a peer (with `on_conflict: skip`), or the peers could not be checked |
| `source_geometry` | has no single continuous placement to cut |
| `no_air`, `no_room`, `pause_not_shorter`, `imperceptible`, `pause_effects`, `shared_pause` | is a pause trim without enough quiet or a measurable room, not audibly shorter, with unbindable fades, or covered by another track's trim |
| `risky`, `join_continuity` | failed the risk model or the join gate |
| `replaced_pause`, `retake:overlaps_cut`, `applied_overlap`, `already_muted`, `same_hit`, `acoustic:overlaps_cut`, `acoustic:replaced_pause` | is already covered by another cut |
| `acoustic:breath`, `acoustic:peer_speaking`, `acoustic:phrase`, `acoustic:edge_margin`, `acoustic:occupied`, `acoustic:no_audio` | is an acoustic run classed as a breath, that a peer voices, part of a phrase, too short between its words, already taken by another candidate, or on audio that could not be decoded |
| `word_probe:unavailable`, `word_probe:failed`, `word_probe:language_unsupported` | (not a rejection) the word probe could not listen, so the hit is unlabelled |

## Tuning guide

Start from defaults, **propose without apply**, listen, then change one setting at a
time.

```bash
podcast propose-edits --project episode.sharecut
# Review edit_decisions; audition with play --compare or processed stems
podcast apply-edits --project episode.sharecut   # when happy
```

For one episode, override keys from `tighten:`, `inaudible_cuts:` or `render:` in
the pipeline working set (Studio's Pipeline tab, or `pipeline_set_config_tool`);
the override lasts as long as that process.

### Symptom → knob

| You hear / see | Turn this | Direction |
|----------------|-----------|-----------|
| Too many isolated ums proposed | `isolated_filler_candidates` | **`false`** (`light`); hard fillers then need `min_filler_cluster` |
| Not enough discourse markers proposed | `min_filler_cluster` | **Down** (`1`, aggressive) |
| Cuts land mid-word / clip consonants | `inaudible_opt` | **On**; widen `inaudible_cuts.search_window_ms` slightly |
| Cuts too close to neighboring words | `inaudible_cuts.min_word_margin_ms` | **Up** (e.g. `10–15`) |
| Obvious clicks or level jumps at joins | `fade_joins_tool` or `recommend_fades_tool` | Run after apply; check the Longest automatic join fade (`list_clips_tool` `join_fade_limit_ms`) |
| Edits sound "scooped" or too soft | `crossfade_ms` / `recommended_fade_ms` | **Down** slightly; avoid accidental `crossfade_joins` |
| Robotic, rushed cadence after tighten | `min_retained_pause_sec` / `min_retained_solo_pause_sec` / `min_gap_after_filler_sec` / `filler_gap_retain_fraction` | **Up** floor or retain fraction |
| Thinking / list-restart pauses feel slammed | `min_retained_solo_pause_sec` | **Up** (e.g. `0.65–0.8`); or leave the pause uncut |
| Words smash after um/uh / you-know cut | `filler_gap_retain_fraction` / `min_gap_after_filler_sec`; keep `filler_room_tone_replace: true` | **Up** retain (e.g. `0.65–0.75`); or leave filler in |
| Dirty air / mouth noise left at filler joins | `filler_room_tone_replace` + `filler_pad_mode` | Replace on; `room_tone` (default) fills with the track's room, or set `silence` for a hard gap |
| Prefer keeping original pause audio over pad | `filler_room_tone_replace` | **`false`** (shrink cut to leave original air) |
| Sampled room tone mismatches the join | `filler_pad_mode` | Set **`silence`**, or record a `track.room_tone` bed. The sampler only takes a steady stretch at the track's floor, so a mismatch means the room itself changes across the episode |
| Mid-word chop when ASR missed a word on another mic | `speech_energy_guard` | Keep **`enabled`**; default `on_conflict: review` holds the cut for review |
| A proposal carries `:interior_speech` | the transcript, not a knob | A track the ripple removes has voice there Whisper dropped; re-transcribe or add the words, then re-propose |
| A `pause:` proposal carries `:interior_audio` | the track's voice floor (`LevelProfile.voice_floor_db`) | Audible but unvoiced material (a fricative, a laugh) on a rippled track; listen before approving |
| A `pause:` proposal carries `:air_edges` | none | An edge of the trim moved more than 10 ms off the span pacing proposed (the air rule), onto the air inside the pause, off a word tail, a breath or a peer's onset at an edge; a label only: it raises no review |
| Cuts carry `:voiced_edge` | the track's voice floor (`LevelProfile.voice_floor_db`) | Voice runs through both sides of the edge with no silence inside the candidate's bounds; listen, or leave the cut in |
| Long dead air remains | `max_pause_sec` | **Down** (e.g. `0.9`) |
| Dangling breaths after filler cuts | `breath_handling.enabled` | **On**; widen `search_before_ms` / `search_after_ms` |
| Good cuts skipped; too conservative | `max_cut_risk_score` | **Up** (e.g. `0.75–0.85`) |
| Bad cuts still applied | `max_cut_risk_score` | **Down** (e.g. `0.45–0.55`) |
| ASR mis-tags real words as fillers | `min_filler_confidence` | **Up**; trim `filler_words` list |
| Fluent / quotative “like” still proposed | `discourse_markers` / `discourse_pause_sec` / `discourse_confidence_max` | Keep markers in the list; raise pause floor or lower confidence max if needed |
| Want `like` treated as a hard filler again | `discourse_markers` | Remove `like` from the list (empty list = no demotion) |
| Want manual review on borderline cuts | `leave_in_if_risky` | **`false`** (marks `:risky`, `review_required`) |

### Intensity presets

`tighten.intensity` selects a named, deterministic overlay on the `tighten` keys. No model calls: the same transcript always yields the same proposals. The source of truth is `TIGHTEN_INTENSITY_PRESETS` in `edits/tighten_intensity.py`.

| Tier | Overrides |
|------|-----------|
| `light` | `filler_words: [um, uh, erm]`, `isolated_filler_candidates: false`, `min_filler_confidence: 0.5`, `max_cut_risk_score: 0.5`, `max_pause_sec: 2.0`, `min_retained_pause_sec: 0.5`, `min_retained_solo_pause_sec: 0.75`, `repetition_candidates: false`, `retake_candidates: false`, `acoustic_gap_filler.enabled: false` (clustered um/uh only; never trim a pause below 0.5 s) |
| `medium` (default) | none: the shipped `tighten` block unchanged |
| `aggressive` | `min_filler_cluster: 1`, `discourse_pause_sec: 0.2`, `discourse_confidence_max: 0.85`, `max_pause_sec: 0.8`, `min_retained_solo_pause_sec: 0.3`, `max_cut_risk_score: 0.8`, `repetition_candidates: true`, `retake_candidates: true`, `acoustic_gap_filler.enabled: true` (isolated and borderline discourse markers, 0.3 s solo pauses) |

- **Precedence:** explicit argument (CLI `--intensity`, MCP `intensity=`, golden-ear `--intensity`) > `tighten.intensity` in config > `medium`. Unknown names raise; blank means `medium`; matching is case-insensitive. Both `propose_tighten_edits` and the single-transcript `analyze_fillers_and_pauses` resolve the tier (`with_tighten_intensity`).
- **Where `tighten.intensity` comes from:** the pipeline working set is held in memory, per process. The Review Queue's **Find more** and GUI pipeline runs read Studio's, which holds what Prepare's **How tight** saved. MCP `propose_edits` and `pipeline_run` (`use_working_set=True` by default) read the one in the MCP server's own process (`pipeline_set_config_tool`, or an earlier `pipeline_run` there), and CLI `podcast propose-edits` reads the shipped `.agents/defaults/pipeline.yaml`. Each takes an explicit `--intensity` / `intensity=` first. A tier picked in Prepare does not reach a separate CLI or MCP process; pass the tier explicitly.
- `light` / `aggressive` override only the keys they name (nested dicts merge), and only where your config still holds the shipped `.agents/defaults/pipeline.yaml` value. A key the working set changed from that file (by hand in the Pipeline tab, or applied by Pipeline Analyze), such as `max_pause_sec` or an extended `filler_words` list, wins over the tier. Editing `.agents/defaults/pipeline.yaml` itself (or the file named by `PODCAST_MCP_PIPELINE_DEFAULTS`) moves the baseline, so the tier still overrides those edits. A key set back to exactly the shipped value cannot be told apart from an untouched one, so the tier applies there. The Pipeline tab shows the base config, not the tier-adjusted values.
- Presets are **propose-only**: they change what is proposed, never auto-apply, and `tighten.enabled` is unchanged. Discourse-marker demotion stays on at every tier.
- Surfaces: `podcast propose-edits --intensity`, MCP `propose_edits(intensity=...)`, Prepare's **How tight** and the Queue's **Find more**, and golden-ear `--intensity`.

### Key parameters reference

The `tighten` keys and defaults are in `.agents/defaults/pipeline.yaml`; the main
ones are tabled in [pipeline.md § Tighten params](pipeline.md#tighten-params).

#### Acoustic gap candidates

With `tighten.acoustic_gap_filler.enabled` (default on), propose also scans for a
short voiced run inside a gap between a track's own words. Every hit is
`filler:acoustic` and review-only, because without a transcript a breath, noise,
laughter, music or a missed word can look like a filler. **Listen before approving.**
The scan is in `edits/acoustic_gap.py` and `edits/tighten/acoustic_scan.py`.

- A gap beside a suppressed, bleed or other-speaker word is not scanned. A run is skipped where another dialogue track has voiced audio at the same moment, measured from that track's audio and not its word times, which can span seconds of silence on a gated track. The cut track's own voice on a peer's mic (at least `analysis.heuristics.bleed_dominance_db` under the cut track, read at the pair's copy lag) is not a peer. A real peer "mm-hm" within a few dB of that margin can read as bleed.
- The gap needs real contrast (flat hum yields nothing), and a run is 0.1 s to `max_run_sec`, at most 80% of the gap, with a speech pitch and not classed as a breath. A long gap is scanned in overlapping windows.
- The cut stays near the run (at most 50 ms past it, 25 ms clear of word times, 51 ms clear of measured voice, or the 10 ms onset guard where the run ends in a decay valley before the next word), and pacing never widens it or pads it.
- It is dropped when it overlaps a word-based filler cut. It replaces a pause trim in the same gap only when it survives analysis. It is never coalesced with neighbouring cuts.
- **A string of hits is an untranscribed phrase, not several fillers** (`edits/acoustic_phrase.py`). Three or more runs spaced within the speaker's usual word silences are proposed as none (`acoustic:phrase`), because muting a hummed "boop boop boop boop" hit by hit would mute the phrase. Speakers whose words abut only chain hits that nearly touch.
- **A likely laugh is flagged, not dropped** (`edits/acoustic_laugh.py`): three or more level bursts in a row (`:likely_laugh`, "Likely laugh"). Its suggested action is Lower when another speaker talks over it and otherwise Leave. It is a hint, not a verdict: the operator found 5 of 9 flagged lab clips were real laughs; the others were a false start, two breaths and a sharp inhale. Level bursts cannot separate those, so the thresholds are not tuned to them. On lab mute runs 8 of 70 (aligned) and 5 of 37 (Whisper) hits were flagged.
- **A possible missed word is flagged, not dropped** (`edits/acoustic_word.py`, `tighten.acoustic_gap_filler.word_probe`, default on). Each surviving run is heard by the project's `transcribe.model` with up to 1.5 s of audio each side, then, if a word was heard, again with the run muted; losing a word that is not a hesitation, laugh, backchannel or breath flags it `:possible_word` ("Possible missed word"). Its suggested action is Leave. A shape test cannot do this: a drawn-out "Then" moves less than several "umm". A missing model or failed decode leaves hits unlabelled and is counted in the summary.

Word probe evidence (lab `daniela-v2`, `large-v3-turbo`, CPU): 0 of 5 synthetic
noise controls and 0 of 5 operator-confirmed non-words flagged, 16 of 16 quiet real
words recalled. An earlier two-model comparison over 131 spans had turbo flag 16 of
24 oracle words and 13 of 107 non-words, `base` 11 and 6; the oracle shares the
probe's prompt, so this is agreement, not accuracy. In the mute variants it added
about 8 to 9 s per span with turbo and 1.5 s with `base` on a 4-core machine. The
default stays `transcribe.model`: the label exists to catch a dropped word, turbo
recalls more, and a probe-only model would need its own download and setting. The
price is that a hard filler flagged by mistake moves from the target Cut to Leave.

### Debug workflow

1. `podcast propose-edits` — inspect `edit_decisions` (note `cut_confidence`, `crossfade_ms`, reasons).
2. `podcast play --compare` or `play_audio_tool` on a window with known fillers before/after apply.
3. If joins still click after apply: `fade_joins_tool` or `recommend_fades_tool` → `apply_fade_recommendations_tool`.
4. One knob per iteration; re-propose and re-listen.

See also: [inaudible-cuts.md](inaudible-cuts.md) (boundary optimizer), `.agents/skills/podcast-tighten-dialogue/SKILL.md` (agent workflow).
## Golden-ear protocol

The owner listening bar in § Default pipeline status is **not** a CI gate. Run the
harness on a relocated copy, never the committed fixture tree or the Shot of Truth
working copy:

```bash
make golden-ear ARGS='build --project /path/to/shot-of-truth --out /tmp/golden-ear --limit 40'
# Listen under listen/pair_NNN/1.wav vs 2.wav. Do not open key.json (owner-only, beside listen/).
# Fill prefer=1|2|tie and leftover_consonant=yes|no in listen/answers.csv.
make golden-ear ARGS='score --dir /tmp/golden-ear --answers listen/answers.csv'
```

To evaluate a preset, add `--intensity`, e.g. `make golden-ear ARGS='build --project … --out /tmp/golden-light --intensity light'`, and score each tier separately.

`build` copies the project (with `artifacts/premix.wav` when present, so the first
preview reads its recorded headroom trim; the copy starts with an empty history),
runs propose without apply (under the same transcript
refine gate as other edits; it never creates or waives a review), and writes a
`current` (leave-in) and `suggested` (the edit approved on a snapshot) WAV per
pending filler, pause, repetition or restart removal that has a Suggested side, with
2 s of context. The shorter
side is padded with trailing silence so length cannot unblind the pair, and which
file is the edit is random, recorded only in `key.json`. Diagnostics of the rendered
WAVs also stay outside `listen/`. `pad_sec` is 0 to 10 seconds and out of range is
refused. Rebuilding a non-empty `--out` needs `--force`. For untrusted argument
strings call `uv run python scripts/golden_ear_harness.py …` instead of `make`.

Pass needs **at least 90% prefer-edit on gated cuts** (`join_quality` verdict
`pass`), at least two gated cuts when `--limit` is 2 or more (one otherwise), and
**zero leftover-consonant failures**. A tie counts against the edit, and a blank or
unknown answer fails closed. In the per-reason and per-speaker rollups,
`prefer_edit` counts an incomplete answer as leave-in and `prefer_edit_answered`
uses only complete ones. `--limit` defaults to 40, at most 500.

Log the `score` JSON, with the episode, git SHA and tighten config, next to the Shot
of Truth session notes. Do not turn on `tighten.enabled` until this bar is green on
that episode. `tests/test_golden_ear_harness.py` is a smoke test on the
`aligned_dialogue` fixture, not a substitute for the owner's listen.

### Retake semantic census (opt-in, #4457)

The census measures the precision of the repetition and restart detector's
*emitted pending proposals*, not recall of every abandoned sentence take. It does
not change the detector, joins, thresholds or
`tighten.enabled`. Use the thin opt-in CLI over the existing golden-ear pair renderer, with both
repetition and restart classes selected automatically:

```bash
uv run python scripts/retake_census_harness.py build \
  --project /path/to/owner-reviewed-project --out /tmp/retakes \
  --limit 500 --seed 4457
```

`retake_census.json` and `retake_answers.csv` are **owner only**, alongside
`key.json`, never in `listen/`. The listener manifest and ordinary build/score
wire shapes are unchanged. The census captures every saved pending
`repetition:` or `restart:` row *before* filtering by REMOVE, preview
eligibility, shuffle or render cap: stable edit ID, reason, track/source bounds
and timebase, applied/review flags, status, and the rendered pair and actual
Suggested WAV hash when available. A non-remove, unavailable, render-failed or
not-rendered row stays in the population. `not_rendered` means the cap stopped
rendering; it is not a negative or a passed preview. A source-specific join is
unknown when the existing track-clock join probe cannot bind it to that source.

The owner rates the whole census, independently of blind A/B preference:

- `true_retake=yes` means the proposed span is an abandoned attempt that the
  speaker replaced. A deliberate repeated word, emphasis, or a legitimate
  kept phrase is `no`. Use `unknown` if the original audio/context is unclear.
- `kept_word_cut=yes` means the actual **Suggested WAV** loses or clips any
  word the speaker intended to keep. `no` means the owner checked that side
  and heard no such loss. Use `unknown` if no Suggested side rendered or the
  owner cannot decide; do not infer it from `true_retake` or from an A/B vote.

Keep the `census_id` and `edit_id` unchanged. Return the filled owner CSV next
to the pack (save it elsewhere before any intentional `--force` rebuild).

```bash
uv run python scripts/retake_census_harness.py score \
  --dir /tmp/retakes --answers /path/to/returned-retake_answers.csv
```

The denominator is the entire census, not the sampled pair count. Precision is
unknown until every nonempty population row has a yes/no semantic label; the
report also shows the true-over-all lower bound while ratings are missing or
unresolved. A zero-size population has no measured precision. Unknown/duplicate
IDs, wrong census IDs and invalid labels are rejected. Kept-word ratings require
a rendered pair whose Suggested file still has the recorded digest; missing,
changed or unrendered evidence never certifies zero kept-word loss. Join metrics
remain the existing candidate QA evidence and are counted pass/nonpass/unknown
across the full population. A known violation fails its check, while missing
pairs or metrics cannot certify all joins. The proposed 95% precision, zero
kept-word cuts and complete passing join evidence are reported separately and
combined only when the nonempty population is completely rated and review-only.
The command exits nonzero for incomplete or below-bar proof. If the population
exceeds the 500-render cap, use a separately designated smaller owner corpus;
do not claim full evidence from a sampled denominator.

The public synthetic control composes repeated speech slices from LibriSpeech
(see `tests/fixtures/word_boundary/README.md`). It exercises real proposals,
unchanged clips/transcripts, one undo, independent proposal editing and real
Suggested pair rendering. It is not a natural retake-precision corpus and no
synthetic semantic ratings are recorded as owner truth. For #4457 the
owner-judged lab and separate holdout remain necessary, along with any broader
retake definition. Record results in the [quality scorecard](quality-scorecard.md).
