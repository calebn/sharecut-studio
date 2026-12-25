import { useId } from "react";
import type { FadeCurve } from "../../types/project";
import { SegmentedControl, ToggleButton } from "../../ui";
import { BUSY_REASON, unavailableReason } from "../../ui/disabledReason";
import {
  FADE_CURVES,
  fadeCurveLabel,
  fadeCurveTitle,
} from "../../utils/fadeCurves";

export function FadeShapePicker({
  name,
  curve,
  disabledReason,
  waitDescription,
  onPick,
}: {
  name: string;
  curve: FadeCurve | null;
  disabledReason: string | undefined;
  waitDescription?: string;
  onPick: (curve: FadeCurve) => void;
}) {
  const reasonId = useId();
  const reason = unavailableReason(disabledReason);
  const visibleReason =
    reason !== undefined && reason !== BUSY_REASON ? reason : undefined;
  const description =
    visibleReason !== undefined
      ? reasonId
      : reason === BUSY_REASON
        ? waitDescription
        : undefined;
  return (
    <div className="fade-shape">
      <SegmentedControl label={name}>
        {FADE_CURVES.map((option) => (
          <ToggleButton
            key={option}
            quiet
            pressed={option === curve}
            tip={
              fadeCurveTitle(option) === fadeCurveLabel(option)
                ? { text: fadeCurveLabel(option), drawnOnly: true }
                : fadeCurveTitle(option)
            }
            aria-label={fadeCurveLabel(option)}
            aria-describedby={description}
            disabledReason={reason}
            onClick={() => onPick(option)}
          >
            {fadeCurveLabel(option)}
          </ToggleButton>
        ))}
      </SegmentedControl>
      {curve === null ? <span className="fade-shape-mixed">Mixed</span> : null}
      {visibleReason === undefined ? null : (
        <span id={reasonId} className="fade-shape-reason">
          {visibleReason}
        </span>
      )}
    </div>
  );
}
