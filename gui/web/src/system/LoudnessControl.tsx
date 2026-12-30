import { SegmentedControl, ToggleButton } from "../ui";
import { LOUDNESS, type LoudnessId, lufsText } from "../utils/loudness";

type Props = {
  /** `null` is "Project default", offered only with `projectDefault`. */
  value: LoudnessId | null;
  onChange: (value: LoudnessId | null) => void;
  projectDefault?: boolean;
  describedBy?: string;
  /** Why no loudness can be picked yet; every option is disabled with it. */
  disabledReason?: string;
};

/**
 * Arrows only move focus (click, Space or Enter picks), because picking closes
 * Deliver's Change disclosure and saves Prepare's setting.
 */
export function LoudnessControl({
  value,
  onChange,
  projectDefault = false,
  describedBy,
  disabledReason,
}: Props) {
  const options = [
    ...(projectDefault
      ? [{ id: null, label: "Project default", lufs: undefined }]
      : []),
    ...LOUDNESS,
  ];
  return (
    <div className="sys-loudness-box">
      <SegmentedControl
        role="radiogroup"
        arrows="focus"
        label="Loudness"
        className="sys-loudness"
        describedBy={describedBy}
      >
        {options.map((option) => (
          <ToggleButton
            key={option.id ?? "default"}
            quiet
            role="radio"
            aria-checked={value === option.id}
            pressed={value === option.id}
            disabledReason={disabledReason}
            onClick={() => onChange(option.id)}
          >
            {option.label}
            {option.lufs === undefined ? null : (
              <>
                {" "}
                <span className="sys-mono">{lufsText(option.lufs)}</span>{" "}
                <span className="sr-only">LUFS</span>
              </>
            )}
          </ToggleButton>
        ))}
      </SegmentedControl>
    </div>
  );
}
