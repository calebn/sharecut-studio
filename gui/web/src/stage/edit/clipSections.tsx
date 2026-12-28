import { useEffect, useId, useState } from "react";
import {
  clipFadeBaseline,
  setClipAutoReduction,
  setClipFade,
  setClipGain,
} from "../../api";
import { commandLabel } from "../../commands/labels";
import { executePointerCommand } from "../../commands/pointer";
import { saveClipEdge, TRIM_MODE } from "../../edit/clipEdgeSave";
import { CLIP_HANDLE_STEPS } from "../../edit/clipHandleSteps";
import { cancelClipPlacement, sayClipMoved } from "../../edit/clipPlacement";
import { edgeFadeMaxMs, maxFadeMs } from "../../edit/fadeLimits";
import {
  blendsIn,
  clipIdsBeforeBlend,
  clipIdsBeforeCut,
  curveIgnoredReason,
  cutFadeHint,
  isCutJoin,
  JOIN_AUDITION_PAD_SEC,
} from "../../edit/joinRender";
import { muteRegionsOverlapping } from "../../edit/muteRegions";
import { seamsOnTrack } from "../../edit/seam";
import { useProjectMutation } from "../../hooks/useProjectMutation";
import {
  canApplyPass12,
  canSuggestStructural,
  isGuestSession,
} from "../../shareMode";
import { useDawStore } from "../../state/dawStore";
import { selectedClipIdsOf } from "../../state/selection";
import { useDaw } from "../../state/useDaw";
import type { InspectorSection } from "../../system/InspectorSheet";
import { ScrubField } from "../../system/ScrubField";
import { nudgeDriver } from "../../timeline/precision/precisionDrivers";
import type { ClipRow, FadeCurve, Selection } from "../../types/project";
import { Button, InspectorSeekFooter } from "../../ui";
import { BUSY_REASON, useDisabledReasonNote } from "../../ui/disabledReason";
import {
  CLIP_GAIN_MAX_DB,
  CLIP_GAIN_MIN_DB,
  CLIP_GAIN_STEP_DB,
  clipGainDb,
} from "../../utils/audio";
import { clipTimeScale } from "../../utils/clipTiming";
import { clipEdgeCurve, type FadeEdge } from "../../utils/fadeCurves";
import { hasTrimRange, trimEdgeLimits } from "../../utils/trimLimits";
import { ClipAutoReductionRow } from "./ClipAutoReductionRow";
import { ClipSourceMiniMap } from "./ClipSourceMiniMap";
import {
  endClipGainPreview,
  previewBaselineDb,
  showClipGainPreview,
} from "./clipGainPreview";
import { ClipStartField, ClipTrackRow } from "./clipPlacementFields";
import { CLIP_READ_ONLY_REASON } from "./clipReadOnly";
import { fadeCurveRows } from "./fadeCurveRows";
import { multiClipSections } from "./multiClipSections";
import {
  joinLengthRows,
  joinOffsetRows,
  joinTypeRows,
  type SeamJoinFields,
  useSeamJoinFields,
} from "./seamJoinFields";
import { note } from "./sheetNote";
import { sourceMiniMapMetrics } from "./sourceMiniMapMetrics";

function joinRows(
  fields: SeamJoinFields | null,
  waitDescription: string | undefined,
) {
  if (!fields?.seam.abuts) return [];
  return [
    ...joinTypeRows(fields, waitDescription),
    ...joinLengthRows(fields, waitDescription),
    ...joinOffsetRows(fields, waitDescription),
  ];
}

/** Names the fade that already takes all the room its clip leaves it; an edge at a cut is skipped. */
function fadeAtClipBound(
  clip: ClipRow,
  clipSec: number,
  cutIn: boolean,
  cutOut: boolean,
): string | null {
  const full = (ms: number, other: number) =>
    ms > 0 && ms >= edgeFadeMaxMs(clipSec, other);
  const inFull = !cutIn && full(clip.fade_in_ms, clip.fade_out_ms);
  const outFull = !cutOut && full(clip.fade_out_ms, clip.fade_in_ms);
  if (inFull && outFull) return "Both fades are as long as this clip allows";
  if (inFull) return "Fade in is as long as this clip allows";
  if (outFull) return "Fade out is as long as this clip allows";
  return null;
}

export function useClipSections(
  selection: Selection,
): readonly InspectorSection[] | null {
  const {
    project,
    projectPath,
    projectEpoch,
    guestMode,
    shareCapabilities,
    joinBusy,
  } = useDaw((s) => ({
    joinBusy: s.joinMutationInFlight,
    project: s.project,
    projectPath: s.projectPath,
    projectEpoch: s.projectEpoch,
    guestMode: s.guestMode,
    shareCapabilities: s.shareCapabilities,
  }));
  const selectedIds = selectedClipIdsOf(selection);
  const { busy, error, setError, run } = useProjectMutation(selectedIds.join());
  const readOnlyId = useId();
  const editable = canApplyPass12(projectPath, guestMode, shareCapabilities);
  const wait = useDisabledReasonNote(
    editable && (busy || (selectedIds.length <= 1 && joinBusy))
      ? BUSY_REASON
      : undefined,
    "sys-inspector-note clip-save-wait",
    true,
  );
  const waitDescription = wait.describedBy["aria-describedby"];
  const [gainDraft, setGainDraft] = useState<{
    clipId: string;
    db: number;
  } | null>(null);
  const id = selection?.kind === "clip" ? selection.id : null;
  const clip =
    id === null
      ? undefined
      : Object.values(project?.clips.tracks ?? {})
          .flat()
          .find((candidate) => candidate.id === id);
  const savedGainDb = clip
    ? previewBaselineDb(clip.id, clipGainDb(clip))
    : undefined;
  const joinHost = {
    busy,
    onEdit: cancelClipPlacement,
    resetKey: JSON.stringify([
      projectPath,
      projectEpoch,
      selectedIds,
      clip?.id,
      clip?.track_id,
      clip?.source_start,
      clip?.source_end,
      clip?.fade_in_ms,
      clip?.fade_out_ms,
      savedGainDb,
    ]),
  };
  const seams =
    project && clip && selectedIds.length <= 1
      ? seamsOnTrack(project, clip.track_id)
      : [];
  const leading = useSeamJoinFields(
    seams.find((seam) => seam.right.id === clip?.id)?.id ?? null,
    "start",
    joinHost,
  );
  const trailing = useSeamJoinFields(
    seams.find((seam) => seam.left.id === clip?.id)?.id ?? null,
    "end",
    joinHost,
  );
  useEffect(() => {
    setError(null);
  }, [
    projectPath,
    projectEpoch,
    selectedIds,
    clip?.id,
    clip?.track_id,
    clip?.source_start,
    clip?.source_end,
    clip?.fade_in_ms,
    clip?.fade_out_ms,
    clip?.fade_in_curve,
    clip?.fade_out_curve,
    clip?.auto_reduction,
    savedGainDb,
    setError,
  ]);
  if (id === null) return null;
  if (selectedIds.length > 1)
    return multiClipSections({
      project,
      clipIds: selectedIds,
      projectPath,
      locked: !editable || busy,
      readOnly: !editable,
      wait,
      error,
      run,
    });
  if (!clip)
    return [
      { id: "gone", rows: [{ id: "gone", control: note("Clip not found") }] },
    ];

  const autoReductionEnabled = clip.auto_reduction !== false;
  const host = !isGuestSession(projectPath, guestMode);
  const clipLabel =
    project?.tracks.find((track) => track.id === clip.track_id)?.label ||
    clip.track_id;

  const toggleAutoReduction = async (next: boolean) => {
    if (locked || autoReductionEnabled === next) return;
    cancelClipPlacement();
    await run(() =>
      setClipAutoReduction(projectPath, clip.id, next, {
        auto_reduction: autoReductionEnabled,
      }),
    );
  };
  const lane = project?.clips.tracks[clip.track_id] ?? [];
  const index = lane.findIndex((item) => item.id === clip.id);
  const clipSec = clip.source_end - clip.source_start;
  const cutIn = isCutJoin(clip);
  const cutOut = clipIdsBeforeCut(lane).has(clip.id);
  const blendIn = blendsIn(clip);
  const blendOut = clipIdsBeforeBlend(lane).has(clip.id);
  const played = muteRegionsOverlapping(
    clip.mute_regions,
    clip.source_start,
    clip.source_end,
  );
  const locked = !editable || busy || joinBusy;

  const trim = async (edge: "in" | "out", value: number) => {
    if (locked) return;
    const fresh = () => {
      const state = useDawStore.getState();
      const latest = state.project?.clips.tracks[clip.track_id]?.find(
        (item) => item.id === clip.id,
      );
      return (
        state.projectPath === projectPath &&
        state.projectEpoch === projectEpoch &&
        latest?.source_start === clip.source_start &&
        latest.source_end === clip.source_end
      );
    };
    if (!fresh()) {
      setError("This clip changed. Reload its source bounds before trimming.");
      return;
    }
    cancelClipPlacement();
    await run(() =>
      saveClipEdge(
        projectPath,
        clip,
        { kind: "trim", edge, mode: TRIM_MODE, sourceSec: value },
        fresh,
      ),
    );
  };

  const fade = async (edge: "in" | "out", value: number) => {
    if (locked) return;
    cancelClipPlacement();
    await run(async () => {
      const driver = nudgeDriver(
        { kind: "fade", trackId: clip.track_id, clipId: clip.id, edge },
        edge === "in" ? "Fade in" : "Fade out",
      );
      if (!driver.begin()) return;
      driver.show(value);
      await driver.commit();
    });
  };

  const gain = async (db: number) => {
    if (locked) return;
    const baseline = previewBaselineDb(clip.id, clipGainDb(clip));
    cancelClipPlacement();
    const saved = await run(async () => {
      await setClipGain(projectPath, clip.id, db, { gain_db: baseline });
      return true;
    });
    endClipGainPreview(clip.id, saved !== true);
  };

  const ripple = async () => {
    if (busy) return;
    cancelClipPlacement();
    await run(async () => {
      const result = await executePointerCommand("edit.rippleDelete", {
        clipId: clip.id,
      });
      if (result.status !== "ok")
        throw new Error(
          result.status === "disabled"
            ? result.reason
            : "Delete command unknown",
        );
    });
  };

  const edge = (which: "in" | "out") => {
    const limits =
      index < 0 ? null : trimEdgeLimits(lane, index, which, TRIM_MODE);
    // No legal range (`lo > hi`): the field shows the edge and takes no value.
    const stuck = limits != null && !hasTrimRange(limits);
    return (
      <ScrubField
        subject={clip.id}
        label={`Source ${which === "in" ? "start" : "end"}`}
        value={which === "in" ? clip.source_start : clip.source_end}
        unit="s"
        step={CLIP_HANDLE_STEPS.trim.small}
        decimals={3}
        min={stuck ? undefined : limits?.lo}
        max={stuck ? undefined : limits?.hi}
        readOnly={locked || stuck}
        describedBy={stuck ? undefined : waitDescription}
        onCommit={(value) => void trim(which, value)}
      />
    );
  };

  const outLimits =
    index < 0 ? null : trimEdgeLimits(lane, index, "out", TRIM_MODE);
  const outRange = outLimits == null || hasTrimRange(outLimits);
  const timed = (clip.timing?.steps.length ?? 0) > 0;
  const timelineLength = clip.timeline_end - clip.timeline_start;
  // A drifting clip's timeline seconds are `scale` times its source seconds.
  const scale = clipTimeScale(clip);
  const outEdgeField = (
    label: string,
    value: number,
    offset: number,
    toLength: (value: number) => number,
    basis?: number,
  ) => (
    <ScrubField
      subject={clip.id}
      label={label}
      value={value}
      unit="s"
      step={CLIP_HANDLE_STEPS.trim.small}
      decimals={3}
      min={
        outLimits && outRange
          ? scale === 1
            ? offset + outLimits.lo - clip.source_start
            : offset + (outLimits.lo - clip.source_start) * scale
          : undefined
      }
      max={
        outLimits && outRange
          ? scale === 1
            ? offset + outLimits.hi - clip.source_start
            : offset + (outLimits.hi - clip.source_start) * scale
          : undefined
      }
      readOnly={locked || timed || !outRange}
      describedBy={timed || !outRange ? undefined : waitDescription}
      basis={basis}
      onBasisMoved={sayClipMoved}
      onCommit={(next) =>
        void trim("out", clip.source_start + toLength(next) / scale)
      }
    />
  );
  const endField = outEdgeField(
    "End",
    clip.timeline_end,
    clip.timeline_start,
    (value) => value - clip.timeline_start,
    // Where the recording lies in the show: a cut before the clip moves it.
    clip.timeline_start - clip.source_start * scale,
  );
  const lengthField = outEdgeField(
    "Length",
    timelineLength,
    0,
    (value) => value,
  );

  const fadeField = (which: "in" | "out") => {
    const atCut = which === "in" ? cutIn : cutOut;
    return (
      <ScrubField
        subject={clip.id}
        label={which === "in" ? "Fade in" : "Fade out"}
        value={which === "in" ? clip.fade_in_ms : clip.fade_out_ms}
        unit="ms"
        step={CLIP_HANDLE_STEPS.fade.small}
        decimals={0}
        integerOnly
        min={0}
        max={edgeFadeMaxMs(
          clipSec,
          which === "in" ? clip.fade_out_ms : clip.fade_in_ms,
        )}
        readOnly={locked || atCut}
        describedBy={atCut ? undefined : waitDescription}
        onCommit={(value) => void fade(which, value)}
      />
    );
  };

  const fadeCurve = async (which: FadeEdge, curve: FadeCurve) => {
    if (locked || clipEdgeCurve(clip, which) === curve) return;
    cancelClipPlacement();
    await run(() =>
      setClipFade(
        projectPath,
        clip.id,
        clip.fade_in_ms,
        clip.fade_out_ms,
        clipFadeBaseline(clip),
        which === "in" ? { fade_in_curve: curve } : { fade_out_curve: curve },
      ),
    );
  };

  const curveRows = (which: FadeEdge) =>
    fadeCurveRows({
      edge: which,
      curve: clipEdgeCurve(clip, which),
      editable,
      disabledReason:
        curveIgnoredReason(
          which,
          which === "in" ? cutIn : cutOut,
          which === "in" ? blendIn : blendOut,
        ) ?? (busy || joinBusy ? BUSY_REASON : undefined),
      onPick: (curve) => void fadeCurve(which, curve),
    });

  const gainField = (
    <ScrubField
      subject={clip.id}
      variant="level"
      label="Gain"
      unit="dB"
      min={CLIP_GAIN_MIN_DB}
      max={CLIP_GAIN_MAX_DB}
      step={CLIP_GAIN_STEP_DB}
      defaultValue={0}
      value={gainDraft?.clipId === clip.id ? gainDraft.db : clipGainDb(clip)}
      readOnly={locked}
      describedBy={waitDescription}
      onPreview={(db) => {
        setGainDraft({ clipId: clip.id, db });
        if (!locked) showClipGainPreview(clip.id, clipGainDb(clip), db);
      }}
      onCancel={() => {
        setGainDraft(null);
        endClipGainPreview(clip.id, true);
      }}
      onCommit={(db) => {
        setGainDraft(null);
        void gain(db);
      }}
    />
  );

  const canStructural = canSuggestStructural(
    projectPath,
    guestMode,
    shareCapabilities,
  );
  const fadeHint = cutFadeHint(cutIn, cutOut);
  const joinSec = clip.timeline_start;
  const joins = [
    ...joinRows(leading, waitDescription),
    ...joinRows(trailing, waitDescription),
  ];
  const waitRows = editable ? [{ id: "clip-wait", control: wait.note }] : [];
  return [
    {
      id: "clip",
      rows: [
        {
          id: "start",
          label: "Start",
          control: (
            <ClipStartField
              clip={clip}
              disabled={locked}
              describedBy={waitDescription}
            />
          ),
        },
        { id: "end", label: "End", control: endField },
        { id: "length", label: "Length", control: lengthField },
        { id: "in", label: "Source start", control: edge("in") },
        { id: "out", label: "Source end", control: edge("out") },
        ...(sourceMiniMapMetrics(clip)
          ? [{ id: "sourceMap", control: <ClipSourceMiniMap clip={clip} /> }]
          : []),
        { id: "fadeIn", label: "Fade in", control: fadeField("in") },
        { id: "fadeOut", label: "Fade out", control: fadeField("out") },
        ...curveRows("in"),
        ...curveRows("out"),
        { id: "gain", label: "Gain", control: gainField },
        ...(joins.length === 0 ? waitRows : []),
        {
          id: "track",
          label: "Track",
          control: (
            <ClipTrackRow
              clip={clip}
              tracks={(project?.tracks ?? []).map((t) => ({
                id: t.id,
                label: t.label || t.id,
              }))}
              disabled={locked}
              reasonId={editable ? waitDescription : readOnlyId}
            />
          ),
        },
        ...(editable
          ? [
              {
                id: "fadeNote",
                control: note(
                  [
                    fadeHint,
                    `max ${maxFadeMs(clipSec)} ms`,
                    fadeAtClipBound(clip, clipSec, cutIn, cutOut),
                  ]
                    .filter(Boolean)
                    .join(" · "),
                  "status",
                ),
              },
            ]
          : [
              {
                id: "readOnlyNote",
                control: note(CLIP_READ_ONLY_REASON, "status", readOnlyId),
              },
            ]),
        ...joins,
        ...(joins.length > 0 ? waitRows : []),
        ...(played.length === 0
          ? []
          : [
              {
                id: "mutes",
                label: "Mute regions",
                control: played
                  .map(
                    (region) =>
                      `${region.start_s.toFixed(3)}–${region.end_s.toFixed(3)} s${region.gain_db ? ` (${region.gain_db} dB)` : ""}`,
                  )
                  .join(", "),
              },
            ]),
        ...(clip.timing_summary
          ? [
              {
                id: "timing",
                label: "Timing",
                control: clip.timing_summary,
              },
            ]
          : []),
        {
          id: "bleed",
          label: "Auto reduction",
          control: (
            <ClipAutoReductionRow
              clipId={clip.id}
              trackId={clip.track_id}
              clipLabel={clipLabel}
              enabled={autoReductionEnabled}
              editable={editable}
              host={host}
              locked={locked}
              busy={busy || joinBusy}
              waitDescribedBy={wait.describedBy}
              onToggle={(next) => void toggleAutoReduction(next)}
            />
          ),
        },
        ...(
          [
            ["error", error],
            ["error-start", leading?.error],
            ["error-end", trailing?.error],
          ] as const
        ).flatMap(([id, message]) =>
          message ? [{ id, control: note(message, "alert") }] : [],
        ),
      ],
    },
    {
      id: "more",
      title: "More",
      rows: [
        {
          id: "seek",
          control: (
            <InspectorSeekFooter
              seekSec={joinSec}
              playStart={joinSec}
              playEnd={joinSec}
              padSec={JOIN_AUDITION_PAD_SEC}
              seekLabel="Seek join"
              playLabel="Play across join"
            />
          ),
        },
        ...(canStructural
          ? [
              {
                id: "ripple",
                control: (
                  <Button
                    disabledReason={busy || joinBusy ? BUSY_REASON : undefined}
                    onClick={() => void ripple()}
                  >
                    {commandLabel("edit.rippleDelete", "short")}
                  </Button>
                ),
              },
              {
                id: "ripple-note",
                control: note(
                  "Cut on the bar leaves a gap. Ripple delete closes it on every dialogue track.",
                ),
              },
            ]
          : []),
      ],
    },
  ];
}
