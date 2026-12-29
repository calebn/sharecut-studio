import { clipFadeBaseline, setClipsFade, setClipsGain } from "../../api";
import { CLIP_HANDLE_STEPS } from "../../edit/clipHandleSteps";
import { cancelClipPlacement, sayClipsChanged } from "../../edit/clipPlacement";
import { clampClipFades, maxFadeMs } from "../../edit/fadeLimits";
import {
  blendsIn,
  clipIdsBeforeBlend,
  clipIdsBeforeCut,
  isCutJoin,
} from "../../edit/joinRender";
import type { InspectorSection } from "../../system/InspectorSheet";
import { ScrubField } from "../../system/ScrubField";
import type { ClipRow, FadeCurve, ProjectView } from "../../types/project";
import {
  BUSY_REASON,
  type useDisabledReasonNote,
} from "../../ui/disabledReason";
import {
  CLIP_GAIN_MAX_DB,
  CLIP_GAIN_MIN_DB,
  CLIP_GAIN_STEP_DB,
  clampClipGainDb,
  clipGainDb,
} from "../../utils/audio";
import { clipEdgeCurve, type FadeEdge } from "../../utils/fadeCurves";
import { CLIP_READ_ONLY_REASON } from "./clipReadOnly";
import { fadeCurveRows } from "./fadeCurveRows";
import { note } from "./sheetNote";

type Edge = FadeEdge;

const fadeOf = (clip: ClipRow, edge: Edge) =>
  edge === "in" ? clip.fade_in_ms : clip.fade_out_ms;

/** The values that a change is counted from: it means something else once one of them moves. */
const basisOf = (
  clips: readonly ClipRow[],
  valueOf: (clip: ClipRow) => number,
) =>
  clips
    .map((clip) => `${clip.id} ${valueOf(clip)}`)
    .sort()
    .join();

export function multiClipSections({
  project,
  clipIds,
  projectPath,
  locked,
  readOnly,
  wait,
  error,
  run,
}: {
  project: ProjectView | null;
  clipIds: readonly string[];
  projectPath: string;
  locked: boolean;
  readOnly: boolean;
  wait: ReturnType<typeof useDisabledReasonNote>;
  error: string | null;
  run: (fn: () => Promise<unknown>) => Promise<unknown>;
}): readonly InspectorSection[] {
  const waitDescription = wait.describedBy["aria-describedby"];
  const wanted = new Set(clipIds);
  const clips = Object.values(project?.clips.tracks ?? {})
    .flat()
    .filter((clip) => wanted.has(clip.id));
  if (clips.length === 0)
    return [
      { id: "gone", rows: [{ id: "gone", control: note("Clips not found") }] },
    ];
  const cutOut = new Set(
    Object.values(project?.clips.tracks ?? {}).flatMap((lane) => [
      ...clipIdsBeforeCut(lane),
    ]),
  );
  const blendedOut = new Set(
    Object.values(project?.clips.tracks ?? {}).flatMap((lane) => [
      ...clipIdsBeforeBlend(lane),
    ]),
  );
  const secOf = (clip: ClipRow) => clip.source_end - clip.source_start;

  const field = (edge: Edge) => {
    const reach = clips.filter((clip) =>
      edge === "in" ? !isCutJoin(clip) : !cutOut.has(clip.id),
    );
    const values = new Set(reach.map((clip) => fadeOf(clip, edge)));
    const common = values.size === 1 ? ([...values][0] ?? null) : null;
    const ceiling = Math.max(0, ...reach.map((clip) => maxFadeMs(secOf(clip))));
    const apply = (value: number) => {
      const delta = value - (common ?? 0);
      const fades = reach.flatMap((clip) => {
        const next = clampClipFades(
          clip.fade_in_ms + (edge === "in" ? delta : 0),
          clip.fade_out_ms + (edge === "out" ? delta : 0),
          secOf(clip),
        );
        return next.inMs === clip.fade_in_ms && next.outMs === clip.fade_out_ms
          ? []
          : [
              {
                clip_id: clip.id,
                fade_in_ms: next.inMs,
                fade_out_ms: next.outMs,
                expected: clipFadeBaseline(clip),
              },
            ];
      });
      if (fades.length === 0) return;
      cancelClipPlacement();
      void run(() => setClipsFade(projectPath, fades));
    };
    return (
      <ScrubField
        subject={clipIds.join()}
        label={edge === "in" ? "Fade in" : "Fade out"}
        value={common}
        emptyText="Mixed"
        defaultValue={common === null ? 0 : undefined}
        unit="ms"
        step={CLIP_HANDLE_STEPS.fade.small}
        decimals={0}
        integerOnly
        min={common === null ? -ceiling : 0}
        max={ceiling}
        readOnly={locked || reach.length === 0}
        describedBy={reach.length > 0 ? waitDescription : undefined}
        basis={basisOf(reach, (clip) => fadeOf(clip, edge))}
        onBasisMoved={sayClipsChanged}
        onCommit={apply}
      />
    );
  };

  const curveRows = (edge: Edge) => {
    const reach = clips.filter((clip) =>
      edge === "in"
        ? !isCutJoin(clip) && !blendsIn(clip)
        : !cutOut.has(clip.id) && !blendedOut.has(clip.id),
    );
    const shapes = new Set(
      (reach.length > 0 ? reach : clips).map((clip) =>
        clipEdgeCurve(clip, edge),
      ),
    );
    const apply = (curve: FadeCurve) => {
      const fades = reach.flatMap((clip) =>
        clipEdgeCurve(clip, edge) === curve
          ? []
          : [
              {
                clip_id: clip.id,
                fade_in_ms: clip.fade_in_ms,
                fade_out_ms: clip.fade_out_ms,
                ...(edge === "in"
                  ? { fade_in_curve: curve }
                  : { fade_out_curve: curve }),
                expected: clipFadeBaseline(clip),
              },
            ],
      );
      if (fades.length === 0) return;
      cancelClipPlacement();
      void run(() => setClipsFade(projectPath, fades));
    };
    return fadeCurveRows({
      edge,
      curve: shapes.size === 1 ? [...shapes][0]! : null,
      editable: !readOnly,
      disabledReason:
        reach.length === 0
          ? "Shape ignored: every selected clip's join here is a cut or a crossfade"
          : locked
            ? BUSY_REASON
            : undefined,
      waitDescription,
      onPick: apply,
    });
  };

  const gainValues = new Set(clips.map(clipGainDb));
  const commonGain = gainValues.size === 1 ? [...gainValues][0]! : null;
  const gainSpan = CLIP_GAIN_MAX_DB - CLIP_GAIN_MIN_DB;
  const applyGain = (value: number) => {
    const delta = value - (commonGain ?? 0);
    if (delta === 0) return;
    const gains = clips.flatMap((clip) => {
      const current = clipGainDb(clip);
      const next = clampClipGainDb(Math.round((current + delta) * 100) / 100);
      return next === current
        ? []
        : [
            {
              clip_id: clip.id,
              gain_db: next,
              expected: { gain_db: current },
            },
          ];
    });
    if (gains.length === 0) return;
    cancelClipPlacement();
    void run(() => setClipsGain(projectPath, gains));
  };
  const resetGain = () => {
    const gains = clips.flatMap((clip) => {
      const current = clipGainDb(clip);
      return current === 0
        ? []
        : [
            {
              clip_id: clip.id,
              gain_db: 0,
              expected: { gain_db: current },
            },
          ];
    });
    if (gains.length === 0) return;
    cancelClipPlacement();
    void run(() => setClipsGain(projectPath, gains));
  };
  const gainField = (
    <ScrubField
      subject={clipIds.join()}
      variant="level"
      label="Gain"
      value={commonGain}
      emptyText="Mixed"
      unit="dB"
      min={commonGain === null ? -gainSpan : CLIP_GAIN_MIN_DB}
      max={commonGain === null ? gainSpan : CLIP_GAIN_MAX_DB}
      step={CLIP_GAIN_STEP_DB}
      defaultValue={0}
      readOnly={locked}
      describedBy={waitDescription}
      basis={basisOf(clips, clipGainDb)}
      onBasisMoved={sayClipsChanged}
      onCommit={applyGain}
      onReset={resetGain}
    />
  );

  return [
    {
      id: "clip",
      rows: [
        { id: "fadeIn", label: "Fade in", control: field("in") },
        { id: "fadeOut", label: "Fade out", control: field("out") },
        ...(readOnly
          ? [
              {
                id: "readOnlyNote",
                control: note(CLIP_READ_ONLY_REASON, "status"),
              },
            ]
          : []),
        ...curveRows("in"),
        ...curveRows("out"),
        { id: "gain", label: "Gain", control: gainField },
        ...(!readOnly ? [{ id: "multi-clip-wait", control: wait.note }] : []),
        ...(locked
          ? []
          : [
              {
                id: "fadeNote",
                control: note(
                  "A fade or Gain changes by the amount you scrub, and a shape skips clips whose join there is a cut or a crossfade.",
                  "status",
                ),
              },
            ]),
        ...(error ? [{ id: "error", control: note(error, "alert") }] : []),
      ],
    },
  ];
}
