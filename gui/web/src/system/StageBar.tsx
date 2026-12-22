import { useLayoutEffect, useRef, useState } from "react";
import type { StageId } from "../types/stage";
import { afterPaint } from "../ui/afterPaint";
import { TabList } from "../ui/Tabs";
import type { RecordBadge, StageBadge } from "./StageBadgeViews";
import { SystemIcon } from "./SystemIcon";
import { stageBadge } from "./stageBadge";
import { ariaChordOf, chordLabel } from "./verbDisplay";
import { STAGES } from "./verbs";

export type StageBarProps = {
  active: StageId;
  onSelect: (stage: StageId) => void;
  onTabSelect?: (stage: StageId) => void;
  /** Stages shown, in order. A guest Editor sees two. */
  stages?: readonly StageId[];
  badges?: Partial<Record<StageId, StageBadge>>;
  /** `bar`: header segments. `tabs`: the phone tab bar, an icon over a label. */
  form?: "bar" | "tabs";
  /** What the Record item says about the room; a `failed` badge for Record outranks it. */
  record?: RecordBadge;
  label?: string;
  /** Id of the stage content, for `aria-controls`. */
  panelId?: string;
};

/**
 * The five stages as one tab list; `ui/Tabs` owns the roving keys. In the App
 * header every segment shows its label when the header can hold all five and a
 * readable project name (`useStageLabelFit` writes `data-stage-labels` on the
 * header); when it cannot, the inactive segments show the icon only and keep
 * the label in the accessible name. Under 1100 px (68.75rem) the segments size
 * to their content. Standing alone, the bar's own width decides: icons only
 * under 1100 px.
 */
export function StageBar({
  active,
  onSelect,
  onTabSelect = onSelect,
  stages,
  badges,
  form = "bar",
  record,
  label = "Stages",
  panelId,
}: StageBarProps) {
  const shown = STAGES.filter((stage) =>
    stages ? stages.includes(stage.id) : true,
  );
  // The phone tab bar highlights a tap, lets that paint, then switches. Never
  // defer the switch itself (startTransition): the playhead updates every frame
  // during playback and would starve it. Unmounting keeps the waiting tap.
  const [pick, setPick] = useState<{ id: StageId | null; on: StageId }>({
    id: null,
    on: active,
  });
  // A stage that changed by another route is newer than the waiting tap.
  if (pick.on !== active) setPick({ id: null, on: active });
  const picked = pick.on === active ? pick.id : null;
  const cancelPick = useRef<(() => void) | null>(null);
  const dropPick = () => {
    const waiting = cancelPick.current !== null;
    cancelPick.current?.();
    cancelPick.current = null;
    setPick({ id: null, on: active });
    return waiting;
  };
  useLayoutEffect(() => {
    cancelPick.current?.();
    cancelPick.current = null;
  }, [active]);
  const select = (id: StageId) => {
    if (form !== "tabs") return onTabSelect(id);
    const waiting = dropPick();
    if (id === active) {
      if (!waiting) onTabSelect(id);
      return;
    }
    setPick({ id, on: active });
    cancelPick.current = afterPaint(() => {
      cancelPick.current = null;
      setPick({ id: null, on: active });
      onTabSelect(id);
    });
  };
  const tabs = shown.map((stage) => {
    const selected = stage.id === active;
    const badge = stageBadge(stage.id, badges, record);
    return (
      <button
        key={stage.id}
        type="button"
        role="tab"
        aria-selected={selected}
        aria-controls={panelId}
        tabIndex={selected ? 0 : -1}
        data-current={
          form === "tabs" && stage.id === (picked ?? active) ? "" : undefined
        }
        className="sys-stage-tab"
        title={`${stage.label} (${chordLabel(stage.key)})`}
        aria-keyshortcuts={ariaChordOf(stage.key)}
        onClick={() => select(stage.id)}
      >
        <SystemIcon name={stage.icon} size={form === "tabs" ? 24 : 16} />
        <span className="sys-stage-label">{stage.label}</span>
        {/* A text node between the label and the badge keeps the words apart in the accessible name. */}
        {badge ? " " : null}
        {badge}
      </button>
    );
  });
  return (
    <div className={`sys-stage-bar sys-stage-bar--${form}`}>
      <TabList label={label} className="sys-stage-list">
        {tabs}
      </TabList>
    </div>
  );
}
