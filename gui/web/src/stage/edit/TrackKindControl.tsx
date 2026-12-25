import { SystemIcon } from "../../system/SystemIcon";
import { SegmentedControl, ToggleButton } from "../../ui";
import { kindOf, TRACK_KINDS, type TrackKind } from "./trackKind";

export function TrackKindControl({
  role,
  onPick,
  disabledReason,
  describedBy,
}: {
  role: string;
  onPick: (kind: TrackKind) => void;
  disabledReason?: string;
  describedBy?: string;
}) {
  const current = kindOf(role);
  return (
    <SegmentedControl label="Kind">
      {TRACK_KINDS.map(({ kind, label, icon }) => (
        <ToggleButton
          key={kind}
          quiet
          pressed={current === kind}
          aria-label={label}
          tip={{ text: label, drawnOnly: true }}
          disabledReason={disabledReason}
          aria-describedby={describedBy}
          onClick={() => onPick(kind)}
        >
          <SystemIcon name={icon} size={16} />
        </ToggleButton>
      ))}
    </SegmentedControl>
  );
}
