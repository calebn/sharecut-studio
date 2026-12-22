import type { KeyboardEvent } from "react";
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

const MOVES: Record<string, -1 | 1 | "first" | "last"> = {
  ArrowDown: 1,
  ArrowRight: 1,
  ArrowUp: -1,
  ArrowLeft: -1,
  Home: "first",
  End: "last",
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
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    const move = MOVES[event.key];
    if (move === undefined || event.altKey || event.ctrlKey || event.metaKey) {
      return;
    }
    const radios = [
      ...event.currentTarget.querySelectorAll<HTMLElement>('[role="radio"]'),
    ];
    const at = radios.indexOf(event.target as HTMLElement);
    if (at < 0) return;
    event.preventDefault();
    event.stopPropagation();
    const to =
      move === "first"
        ? 0
        : move === "last"
          ? radios.length - 1
          : (at + move + radios.length) % radios.length;
    radios[to]?.focus();
  };
  return (
    <div className="sys-loudness-box" role="presentation" onKeyDown={onKeyDown}>
      <SegmentedControl
        role="radiogroup"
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
            tabIndex={value === option.id ? 0 : -1}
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
