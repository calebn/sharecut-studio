import { THEME_OPTIONS, type ThemePreference } from "../hooks/useTheme";
import { SegmentedControl, ToggleButton } from "../ui";

export type AppearanceValue = {
  value: ThemePreference;
  onChange: (preference: ThemePreference) => void;
};

/**
 * System / Light / Dark as one segmented control. `menu` renders the segments
 * as `menuitemradio` rows for the Project menu; `radio` renders a `radiogroup`
 * with arrow-key selection for the Settings sheet.
 */
export function AppearanceControl({
  value,
  onChange,
  variant,
}: AppearanceValue & { variant: "menu" | "radio" }) {
  if (variant === "menu") {
    return (
      <SegmentedControl role="none">
        {THEME_OPTIONS.map((option) => (
          <ToggleButton
            key={option.id}
            quiet
            role="menuitemradio"
            tabIndex={-1}
            pressed={value === option.id}
            aria-checked={value === option.id}
            onClick={() => onChange(option.id)}
          >
            {option.label}
          </ToggleButton>
        ))}
      </SegmentedControl>
    );
  }
  return (
    <SegmentedControl role="radiogroup" label="Appearance">
      {THEME_OPTIONS.map((option) => (
        <ToggleButton
          key={option.id}
          quiet
          role="radio"
          aria-checked={value === option.id}
          pressed={value === option.id}
          onClick={() => onChange(option.id)}
        >
          {option.label}
        </ToggleButton>
      ))}
    </SegmentedControl>
  );
}
