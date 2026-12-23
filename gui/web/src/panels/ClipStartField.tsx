import { useId } from "react";

/** The second of its clip that b-roll starts at, in the add form and in the edit form. */
export function ClipStartField({
  value,
  onChange,
}: {
  readonly value: string;
  readonly onChange: (value: string) => void;
}) {
  const id = useId();
  return (
    <label className="video-overlays-field" htmlFor={id}>
      <span>Start in clip (s)</span>
      <input
        id={id}
        className="video-overlays-input"
        type="number"
        min="0"
        step="any"
        value={value}
        onChange={(event) => onChange(event.target.value)}
      />
    </label>
  );
}
