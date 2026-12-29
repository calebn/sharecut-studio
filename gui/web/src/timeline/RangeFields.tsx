import {
  commitRangeField,
  selectRangeOccurrence,
} from "../commands/rangeFields";
import {
  defaultScope,
  makeRangeTarget,
  SPAN_STEP_SEC,
} from "../edit/rangeSelection";
import { TrackToggleRow } from "../inspector/TrackToggleRow";
import { useDaw } from "../state/useDaw";
import { ScrubField } from "../system/ScrubField";
import { Button } from "../ui";
import { toastCopy } from "../utils/toastCatalog";
import { planRangeFields } from "./rangeFieldPlan";

const SCOPE_HINT = "Pick a track in Scope to apply this range.";

export function RangeFields({
  sheet = false,
  always = false,
  numeric: showNumeric = true,
}: {
  sheet?: boolean;
  numeric?: boolean;
  always?: boolean;
}) {
  const state = useDaw((s) => ({
    project: s.project,
    selection: s.selection,
    rangeArmed: s.rangeArmed,
    rangeBusy: s.rangeBusy,
    sessionRegion: s.sessionRegion,
    rangeDraft: s.rangeDraft,
    announceStatus: s.announceStatus,
    setRangeDraft: s.setRangeDraft,
    agentRangeScope: s.agentRangeScope,
    setAgentRangeScope: s.setAgentRangeScope,
  }));
  const plan = planRangeFields(state, { sheet, always, showNumeric });
  if (!plan.show) return null;
  const {
    project,
    selection,
    sessionRegion,
    resolution,
    target,
    chooser,
    timelineEnd,
    drafting,
    draftSpan,
    single,
    inSec,
    outSec,
    scope,
    editable,
    agent,
    unresolved,
  } = plan;
  const tracks = project.tracks.map((track) => ({
    id: track.id,
    label: track.label,
  }));
  const commitSpan = (start: number, end: number) => {
    const next = makeRangeTarget(project, [{ start, end }], scope);
    if (!next) {
      if (drafting) state.setRangeDraft({ start, end, trackIds: scope });
      state.announceStatus(toastCopy("timeline.chooseTrack"), {
        tone: "error",
      });
      return;
    }
    commitRangeField(next);
    if (!target)
      state.announceStatus(toastCopy("timeline.rangeSelected", start, end));
  };
  const commitScope = (ids: string[]) => {
    const spans = target?.intervals ?? (draftSpan ? [draftSpan] : null);
    if (!spans) {
      state.setAgentRangeScope(ids);
      return;
    }
    const next = makeRangeTarget(project, spans, ids);
    if (next) {
      commitRangeField(next);
      return;
    }
    if (draftSpan) state.setRangeDraft({ ...draftSpan, trackIds: ids });
    state.announceStatus(toastCopy("timeline.chooseTrack"), { tone: "error" });
  };
  const field = (
    label: string,
    value: number,
    commit: (value: number) => void,
    bounds: { min: number; max?: number },
  ) => (
    <label className="range-field">
      <span>{label}</span>
      <ScrubField
        label={label}
        value={value}
        unit="s"
        step={SPAN_STEP_SEC}
        decimals={3}
        // A number typed for one range is dropped, not put on the one picked since.
        basis={`${inSec}:${outSec}`}
        skipUnchanged={!drafting}
        commitUnchanged={drafting}
        readOnly={!single}
        min={bounds.min}
        max={bounds.max}
        onCommit={commit}
      />
    </label>
  );
  return (
    <section
      className={`range-actions${sheet ? " range-actions--sheet" : ""}`}
      aria-label="Range fields"
    >
      {chooser ? (
        <div>
          <p>Choose the audible occurrence.</p>
          {resolution.targets.map((choice, index) => (
            <Button
              type="button"
              className="ui-control--compact"
              key={`${choice.intervals[0]!.start}:${index}`}
              onClick={() => selectRangeOccurrence(choice)}
            >
              Occurrence {index + 1} ·{" "}
              {choice.intervals
                .map((r) => `${r.start.toFixed(2)}–${r.end.toFixed(2)} s`)
                .join(" · ")}{" "}
              · {choice.track_ids.join(", ")}
            </Button>
          ))}
        </div>
      ) : null}
      {editable || agent ? (
        <div className="range-numeric">
          {editable ? (
            <>
              {field("In", inSec, (v) => commitSpan(v, outSec), {
                min: 0,
                max: outSec - SPAN_STEP_SEC,
              })}
              {field("Out", outSec, (v) => commitSpan(inSec, v), {
                min: inSec + SPAN_STEP_SEC,
                max: timelineEnd,
              })}
              {field(
                "Length",
                outSec - inSec,
                (v) => commitSpan(inSec, inSec + v),
                { min: SPAN_STEP_SEC, max: timelineEnd - inSec },
              )}
            </>
          ) : null}
          <TrackToggleRow
            label="Scope"
            tracks={tracks}
            value={scope}
            onChange={commitScope}
          />
          {drafting && scope.length === 0 ? (
            <p className="range-scope-hint">{SCOPE_HINT}</p>
          ) : null}
          {agent ? (
            <Button
              type="button"
              className="ui-control--compact"
              onClick={() => {
                const next = makeRangeTarget(
                  project,
                  [
                    {
                      start: sessionRegion!.start_sec,
                      end: sessionRegion!.end_sec,
                    },
                  ],
                  scope.length ? scope : defaultScope(project, selection),
                );
                if (next) commitRangeField(next);
                else
                  state.announceStatus(toastCopy("timeline.chooseTrack"), {
                    tone: "error",
                  });
              }}
            >
              Use agent range on selected tracks
            </Button>
          ) : null}
        </div>
      ) : null}
      {unresolved ? <p>{resolution.reason}</p> : null}
      {sheet && state.rangeBusy ? <p>Preparing range action…</p> : null}
    </section>
  );
}
