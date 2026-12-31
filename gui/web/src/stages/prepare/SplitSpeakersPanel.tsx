import { useCallback, useEffect, useRef, useState } from "react";
import { ModelNeedRow, type NeedTarget } from "../../models";
import { useDawStore } from "../../state/dawStore";
import { Card } from "../../system/Card";
import { StatusRow } from "../../system/StatusRow";
import { SystemIcon } from "../../system/SystemIcon";
import type { TrackView } from "../../types/project";
import { Button, Field, SegmentedControl, ToggleButton } from "../../ui";
import { useDisabledReasonNote } from "../../ui/disabledReason";
import type { SplitSpeakersPreviewResult } from "../../utils/speakerSplit";
import { formatTimeShort, parseTimecode } from "../../utils/time";
import { trackLabel } from "./prepareSessions";
import { startSoloSpanPreview, stopSoloSpanPreview } from "./soloSpanPreview";
import {
  defaultSpeakerName,
  MAX_SPEAKER_NAME_LENGTH,
  MAX_SPLIT_SPEAKERS,
  MIN_SPLIT_SPEAKERS,
  mapSourceSpanToTimeline,
  namedPreview,
  parseSpeakerCountInput,
  resolveSplitDraft,
  type SpeakerDraftRow,
  splitDraftSignature,
  syncSpeakerDraftRows,
} from "./splitSpeakersModel";
import type {
  ActiveSplitProgress,
  StoredSplitPreview,
} from "./usePrepareSources";

export type SplitSpeakersEntryProps = {
  tracks: readonly TrackView[];
  open: boolean;
  activeTrackId: string | null;
  focusRequestCount: number;
  splitting: Readonly<Record<string, ActiveSplitProgress>>;
  splitFailed: Readonly<Record<string, string>>;
  splitNeeds: Readonly<Record<string, NeedTarget>>;
  previews: Readonly<Record<string, StoredSplitPreview>>;
  pipelineBusy: boolean;
  onSelectTrack: (trackId: string) => void;
  onOpen: (trackId?: string) => void;
  onClose: () => void;
  onRun: (opts: {
    trackId: string;
    speakerCount: number;
    names: string[] | null;
    enrollment: Record<string, Array<[number, number]>> | null;
    mode: "preview" | "apply";
  }) => void;
  onCancel: (trackId: string) => void;
};

type TrackDraft = {
  countText: string;
  rows: SpeakerDraftRow[];
};

function mediaBaseName(track: TrackView): string {
  const path = track.media_path;
  if (!path) return track.id;
  return path.split(/[\\/]/).at(-1) || track.id;
}

function formatDurationSeconds(sec: number): string {
  if (sec < 60) return `${Math.round(sec)} s`;
  return formatTimeShort(sec);
}

function ActionWithReason({
  label,
  variant = "default",
  disabledReason,
  onClick,
}: {
  label: string;
  variant?: "primary" | "default";
  disabledReason?: string;
  onClick: () => void;
}) {
  const note = useDisabledReasonNote(
    disabledReason,
    "sys-topology-action-note",
  );
  return (
    <div className="sys-topology-action">
      <Button
        variant={variant}
        disabledReason={disabledReason}
        {...note.describedBy}
        onClick={onClick}
      >
        {label}
      </Button>
      {note.note}
    </div>
  );
}

/**
 * Getting ready (Analyze) entry + in-place Split speakers workflow (#5840).
 * Never detects or pre-fills speaker count; requires explicit count 2..8,
 * optional names/voice samples, pre-apply confidence/overlapping preview, and Apply.
 */
export function SplitSpeakersPanel({
  tracks,
  open,
  activeTrackId,
  focusRequestCount,
  splitting,
  splitFailed,
  splitNeeds,
  previews,
  pipelineBusy,
  onSelectTrack,
  onOpen,
  onClose,
  onRun,
  onCancel,
}: SplitSpeakersEntryProps) {
  const [drafts, setDrafts] = useState<Readonly<Record<string, TrackDraft>>>(
    {},
  );
  const [turnFilter, setTurnFilter] = useState<"all" | "attention">("all");
  const [playingSpanId, setPlayingSpanId] = useState<string | null>(null);
  const previewToken = useRef<number | null>(null);
  const countInputRef = useRef<HTMLInputElement>(null);
  const isPlaying = useDawStore((s) => s.isPlaying);
  const projectClips = useDawStore((s) => s.project?.clips);
  const track =
    tracks.find((candidate) => candidate.id === activeTrackId) ?? tracks[0];
  const trackClips = track ? (projectClips?.tracks[track.id] ?? []) : [];

  const stopPreview = useCallback(() => {
    const token = previewToken.current;
    if (token === null) return;
    stopSoloSpanPreview(token);
  }, []);

  useEffect(() => {
    if (!isPlaying && playingSpanId !== null) {
      stopPreview();
    }
  }, [isPlaying, playingSpanId, stopPreview]);

  useEffect(() => () => stopPreview(), [stopPreview]);

  useEffect(() => {
    if (open && focusRequestCount > 0) {
      countInputRef.current?.focus();
    }
  }, [open, focusRequestCount]);

  const togglePlay = useCallback(
    (spanId: string, trackId: string, start: number, end: number) => {
      const store = useDawStore.getState();
      if (playingSpanId === spanId && store.isPlaying) {
        store.setIsPlaying(false);
        return;
      }
      const started = startSoloSpanPreview({
        trackId,
        start,
        end,
        onStop: () => {
          previewToken.current = null;
          setPlayingSpanId(null);
        },
      });
      if (started.status === "disabled") {
        store.announceStatus(started.reason, { tone: "error" });
        return;
      }
      previewToken.current = started.token;
      setPlayingSpanId(spanId);
    },
    [playingSpanId],
  );

  if (tracks.length === 0) return null;

  const activeJobTrack = tracks.find((candidate) => splitting[candidate.id]);
  if (!open) {
    return (
      <div className="sys-split-entry" data-split-entry>
        <Card tone="hint" title="Several voices on one track?">
          <p className="sys-split-note">
            Enter how many people are talking, optionally mark a voice sample
            for each, and preview turns before splitting.
          </p>
          <div className="sys-split-actions">
            <Button onClick={() => onOpen(activeJobTrack?.id)}>
              <SystemIcon name="split" size={14} />
              {activeJobTrack ? "Show split progress" : "Split speakers"}
            </Button>
          </div>
        </Card>
      </div>
    );
  }

  if (!track) return null;

  const draft = drafts[track.id] ?? { countText: "", rows: [] };
  const parsedCount = parseSpeakerCountInput(draft.countText);
  const countInvalid =
    draft.countText.trim() !== "" && parsedCount === null
      ? `Enter a whole number from ${MIN_SPLIT_SPEAKERS} to ${MAX_SPLIT_SPEAKERS}.`
      : undefined;
  const rows =
    parsedCount !== null ? syncSpeakerDraftRows(draft.rows, parsedCount) : [];
  const resolved =
    parsedCount !== null
      ? resolveSplitDraft(rows, track.duration_sec)
      : {
          names: null,
          enrollment: null,
          rowErrors: {},
          hasError: false,
          hasValidSample: false,
        };
  const signature = splitDraftSignature(
    track.id,
    parsedCount,
    resolved.names,
    resolved.enrollment,
  );
  const storedPreview: StoredSplitPreview | undefined = previews[track.id];
  const previewStale =
    storedPreview !== undefined &&
    (storedPreview.signature !== signature ||
      resolved.hasError ||
      parsedCount === null);
  const preview: SplitSpeakersPreviewResult | undefined =
    storedPreview && !previewStale
      ? namedPreview(storedPreview.result, resolved.names)
      : storedPreview?.result;

  const splitProgress = splitting[track.id];
  const anySplitBusy = Object.keys(splitting).length > 0;
  const busy = Boolean(splitProgress) || anySplitBusy || pipelineBusy;
  const needModel = splitNeeds[track.id];
  const failure = splitFailed[track.id];

  const updateDraft = (updater: (current: TrackDraft) => TrackDraft) => {
    setDrafts((current) => ({
      ...current,
      [track.id]: updater(current[track.id] ?? { countText: "", rows: [] }),
    }));
  };

  const findVoicesReason =
    parsedCount === null
      ? `Enter how many people are on this recording (${MIN_SPLIT_SPEAKERS} to ${MAX_SPLIT_SPEAKERS}).`
      : resolved.hasError
        ? "Fix the highlighted voice sample or name fields first."
        : busy
          ? "Wait for the running job to finish before previewing."
          : undefined;

  const applyReason =
    parsedCount === null
      ? `Enter how many people are on this recording (${MIN_SPLIT_SPEAKERS} to ${MAX_SPLIT_SPEAKERS}).`
      : resolved.hasError
        ? "Fix the highlighted voice sample or name fields first."
        : previewStale
          ? "The number of people or a sample changed. Run Find voices again before applying."
          : busy
            ? "Wait for the running job to finish before applying."
            : undefined;

  const flaggedTurns =
    preview?.turn_details.filter((turn) => turn.unsure || turn.overlapping) ??
    [];
  const shownTurns =
    turnFilter === "attention" ? flaggedTurns : (preview?.turn_details ?? []);

  return (
    <div className="sys-split-panel" data-split-panel>
      <Card tone="hint" title="Split speakers">
        <div className="sys-split-head">
          <p className="sys-split-note">
            {tracks.length === 1
              ? `Recording: ${trackLabel(track)} (${mediaBaseName(track)})`
              : "Choose a track, state how many people are on it, and preview turns before applying."}
          </p>
          <Button onClick={onClose} aria-label="Close Split speakers">
            Close
          </Button>
        </div>

        {tracks.length > 1 ? (
          <Field label="Track to split">
            {(control) => (
              <select
                {...control}
                value={track.id}
                disabled={busy}
                onChange={(event) => onSelectTrack(event.target.value)}
              >
                {tracks.map((candidate) => (
                  <option key={candidate.id} value={candidate.id}>
                    {`${trackLabel(candidate)} (${mediaBaseName(candidate)})`}
                  </option>
                ))}
              </select>
            )}
          </Field>
        ) : null}

        <Field
          label="Number of people"
          hint={`Required (${MIN_SPLIT_SPEAKERS} to ${MAX_SPLIT_SPEAKERS}). ShareCut does not count speakers automatically.`}
          error={countInvalid}
        >
          {(control) => (
            <input
              {...control}
              ref={countInputRef}
              className="sys-split-count-input"
              type="number"
              inputMode="numeric"
              min={MIN_SPLIT_SPEAKERS}
              max={MAX_SPLIT_SPEAKERS}
              step={1}
              placeholder="2 to 8"
              required
              value={draft.countText}
              disabled={busy}
              onChange={(event) => {
                const nextText = event.target.value;
                const nextCount = parseSpeakerCountInput(nextText);
                updateDraft((current) => ({
                  countText: nextText,
                  rows:
                    nextCount !== null
                      ? syncSpeakerDraftRows(current.rows, nextCount)
                      : current.rows,
                }));
              }}
            />
          )}
        </Field>

        <p className="sys-split-note">
          Works best for 2 clear voices; for 3 or more voices or a distant mic,
          marking a short voice sample for each person helps. Voices talking at
          once are not pulled apart: overlapping speech plays once, on one
          track.
        </p>

        {parsedCount !== null ? (
          <div
            className="sys-split-rows"
            role="group"
            aria-label="Voice names and samples"
          >
            {rows.map((row, index) => {
              const who = row.name.trim() || defaultSpeakerName(index);
              const startSec = parseTimecode(row.sampleFrom);
              const endSec = parseTimecode(row.sampleTo);
              const mapped =
                startSec !== null && endSec !== null && endSec > startSec
                  ? mapSourceSpanToTimeline(trackClips, startSec, endSec)
                  : null;
              const sampleId = `sample-${track.id}-${index}`;
              const samplePlaying = playingSpanId === sampleId && isPlaying;
              const rowError = resolved.rowErrors[index];
              return (
                <div key={index} className="sys-split-person">
                  <div className="sys-split-person-fields">
                    <Field
                      label={`Voice ${index + 1} name`}
                      className="sys-split-name-field"
                    >
                      {(control) => (
                        <input
                          {...control}
                          type="text"
                          placeholder={defaultSpeakerName(index)}
                          maxLength={MAX_SPEAKER_NAME_LENGTH}
                          value={row.name}
                          disabled={busy}
                          onChange={(event) => {
                            const value = event.target.value;
                            updateDraft((current) => {
                              const synced = syncSpeakerDraftRows(
                                current.rows,
                                parsedCount,
                              );
                              synced[index] = {
                                ...synced[index]!,
                                name: value,
                              };
                              return { ...current, rows: synced };
                            });
                          }}
                        />
                      )}
                    </Field>
                    <Field
                      label={`Sample from (${who})`}
                      className="sys-split-sample-field"
                    >
                      {(control) => (
                        <input
                          {...control}
                          type="text"
                          placeholder="0:05"
                          value={row.sampleFrom}
                          disabled={busy}
                          onChange={(event) => {
                            const value = event.target.value;
                            updateDraft((current) => {
                              const synced = syncSpeakerDraftRows(
                                current.rows,
                                parsedCount,
                              );
                              synced[index] = {
                                ...synced[index]!,
                                sampleFrom: value,
                              };
                              return { ...current, rows: synced };
                            });
                          }}
                        />
                      )}
                    </Field>
                    <Field
                      label={`Sample to (${who})`}
                      className="sys-split-sample-field"
                    >
                      {(control) => (
                        <input
                          {...control}
                          type="text"
                          placeholder="0:10"
                          value={row.sampleTo}
                          disabled={busy}
                          onChange={(event) => {
                            const value = event.target.value;
                            updateDraft((current) => {
                              const synced = syncSpeakerDraftRows(
                                current.rows,
                                parsedCount,
                              );
                              synced[index] = {
                                ...synced[index]!,
                                sampleTo: value,
                              };
                              return { ...current, rows: synced };
                            });
                          }}
                        />
                      )}
                    </Field>
                  </div>
                  {row.sampleFrom.trim() || row.sampleTo.trim() ? (
                    <div className="sys-split-sample-actions">
                      {mapped ? (
                        <Button
                          className="ui-control--quiet"
                          aria-pressed={samplePlaying}
                          onClick={() =>
                            togglePlay(
                              sampleId,
                              track.id,
                              mapped.start,
                              mapped.end,
                            )
                          }
                        >
                          <SystemIcon
                            name={samplePlaying ? "pause" : "play"}
                            size={14}
                          />
                          {samplePlaying
                            ? `Stop ${who} sample`
                            : `Hear sample for ${who}`}
                        </Button>
                      ) : null}
                      <Button
                        className="ui-control--quiet"
                        disabledReason={busy ? "Split in progress" : undefined}
                        onClick={() => {
                          if (busy) return;
                          updateDraft((current) => {
                            const synced = syncSpeakerDraftRows(
                              current.rows,
                              parsedCount,
                            );
                            synced[index] = {
                              ...synced[index]!,
                              sampleFrom: "",
                              sampleTo: "",
                            };
                            return { ...current, rows: synced };
                          });
                        }}
                      >
                        {`Clear sample for ${who}`}
                      </Button>
                    </div>
                  ) : null}
                  {rowError ? (
                    <p className="sys-split-row-error" role="alert">
                      {rowError}
                    </p>
                  ) : null}
                </div>
              );
            })}
          </div>
        ) : null}

        {splitProgress ? (
          <StatusRow
            density="inline"
            state="running"
            title={
              splitProgress.mode === "apply"
                ? "Applying split"
                : "Finding voices"
            }
            detail={splitProgress.detail}
            progress={splitProgress.progress ?? 0}
            action={{
              label: "Cancel",
              name: "Cancel splitting",
              onAction: () => onCancel(track.id),
            }}
          />
        ) : null}

        {needModel ? <ModelNeedRow model={needModel} /> : null}

        {failure && !needModel ? (
          <StatusRow density="inline" state="failed" title={failure} />
        ) : null}

        {!splitProgress ? (
          <div className="sys-split-actions">
            <ActionWithReason
              label={preview ? "Find voices again" : "Find voices"}
              variant={preview && !previewStale ? "default" : "primary"}
              disabledReason={findVoicesReason}
              onClick={() => {
                if (parsedCount === null || resolved.hasError || busy) return;
                onRun({
                  trackId: track.id,
                  speakerCount: parsedCount,
                  names: resolved.names,
                  enrollment: resolved.enrollment,
                  mode: "preview",
                });
              }}
            />
          </div>
        ) : null}

        {preview ? (
          <div className="sys-split-rows" data-split-preview>
            {previewStale && !resolved.hasError ? (
              <p className="sys-split-row-error">
                The number of people or a sample changed since this preview. Run
                Find voices again to update the turns before applying.
              </p>
            ) : null}
            <p className="sys-split-note">
              {`${preview.turns} ${preview.turns === 1 ? "turn" : "turns"} found · ${formatDurationSeconds(preview.crosstalk_sec)} overlapping speech · ${formatDurationSeconds(preview.low_confidence_sec)} low confidence`}
            </p>

            <ul className="sys-split-voices" aria-label="Voices found">
              {preview.speakers.map((speaker, index) => {
                const clip = preview.voice_clips.find(
                  (candidate) => candidate.speaker === speaker,
                );
                const span = clip?.timeline_spans[0];
                const voiceSpanId = `voice-${track.id}-${index}`;
                const active = playingSpanId === voiceSpanId && isPlaying;
                const spokenSec = preview.seconds_by_speaker[speaker] ?? 0;
                return (
                  <li key={speaker} className="sys-split-voice">
                    <span>
                      <strong>{speaker}</strong>
                      {` · ${formatDurationSeconds(spokenSec)}`}
                    </span>
                    {span ? (
                      <Button
                        aria-pressed={active}
                        onClick={() =>
                          togglePlay(
                            voiceSpanId,
                            track.id,
                            span.start_s,
                            span.end_s,
                          )
                        }
                      >
                        <SystemIcon
                          name={active ? "pause" : "play"}
                          size={14}
                        />
                        {active ? `Stop ${speaker}` : `Hear ${speaker}`}
                      </Button>
                    ) : (
                      <span className="sys-split-note">No solo stretch</span>
                    )}
                  </li>
                );
              })}
            </ul>

            <div className="sys-split-turns-head">
              <SegmentedControl label="Show turns">
                <ToggleButton
                  quiet
                  pressed={turnFilter === "all"}
                  onClick={() => setTurnFilter("all")}
                >
                  {`All turns (${preview.turn_details.length})`}
                </ToggleButton>
                <ToggleButton
                  quiet
                  pressed={turnFilter === "attention"}
                  onClick={() => setTurnFilter("attention")}
                >
                  {`Needs attention (${flaggedTurns.length})`}
                </ToggleButton>
              </SegmentedControl>
            </div>

            {shownTurns.length === 0 ? (
              <p className="sys-split-note">
                No low-confidence or overlapping turns in this preview.
              </p>
            ) : (
              <ul className="sys-split-turns" aria-label="Speaker turns">
                {shownTurns.map((turn, index) => {
                  const span = turn.timeline_spans[0];
                  const turnSpanId = `turn-${track.id}-${turn.start_sec}-${index}`;
                  const active = playingSpanId === turnSpanId && isPlaying;
                  const pct = `${Math.round(turn.confidence * 100)}% confidence`;
                  return (
                    <li key={turnSpanId} className="sys-split-turn">
                      <div className="sys-split-turn-meta">
                        <span className="sys-split-turn-time">
                          {`${formatTimeShort(turn.start_sec)}–${formatTimeShort(turn.end_sec)}`}
                        </span>
                        <span className="sys-split-turn-who">
                          {turn.speakers.join(" + ")}
                        </span>
                        <span className="sys-split-turn-confidence">{pct}</span>
                        {turn.unsure ? (
                          <span className="sys-split-badge">
                            Low confidence
                          </span>
                        ) : null}
                        {turn.overlapping ? (
                          <span className="sys-split-badge">
                            Overlapping speech
                          </span>
                        ) : null}
                      </div>
                      {span ? (
                        <Button
                          className="ui-control--quiet"
                          aria-pressed={active}
                          aria-label={
                            active
                              ? `Stop turn ${formatTimeShort(turn.start_sec)}`
                              : `Hear turn ${formatTimeShort(turn.start_sec)} (${turn.speakers.join(" and ")})`
                          }
                          onClick={() =>
                            togglePlay(
                              turnSpanId,
                              track.id,
                              span.start_s,
                              span.end_s,
                            )
                          }
                        >
                          <SystemIcon
                            name={active ? "pause" : "play"}
                            size={14}
                          />
                          {active ? "Stop" : "Hear"}
                        </Button>
                      ) : null}
                    </li>
                  );
                })}
              </ul>
            )}

            {!splitProgress ? (
              <div className="sys-split-actions">
                <ActionWithReason
                  label="Apply split"
                  variant="primary"
                  disabledReason={applyReason}
                  onClick={() => {
                    if (
                      parsedCount === null ||
                      resolved.hasError ||
                      previewStale ||
                      busy
                    )
                      return;
                    onRun({
                      trackId: track.id,
                      speakerCount: parsedCount,
                      names: resolved.names,
                      enrollment: resolved.enrollment,
                      mode: "apply",
                    });
                  }}
                />
              </div>
            ) : null}
          </div>
        ) : null}
      </Card>
    </div>
  );
}
