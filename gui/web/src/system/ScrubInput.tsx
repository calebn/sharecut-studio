import { type KeyboardEvent, useEffect, useRef } from "react";

type ScrubInputProps = {
  label: string;
  draft: string;
  readOnly: boolean;
  busy: boolean;
  invalid: boolean;
  describedBy?: string;
  onChange: (text: string) => void;
  onKeyDown: (event: KeyboardEvent<HTMLInputElement>) => void;
  onBlur: () => void;
};

/** The text box of a `ScrubField` that is being typed in, focused with its number selected. */
export function ScrubInput({
  label,
  draft,
  readOnly,
  busy,
  invalid,
  describedBy,
  onChange,
  onKeyDown,
  onBlur,
}: ScrubInputProps) {
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => {
    input.current?.focus();
    input.current?.select();
  }, []);
  return (
    <input
      ref={input}
      className="sys-scrub-input"
      type="text"
      inputMode="decimal"
      autoComplete="off"
      spellCheck={false}
      aria-label={label}
      readOnly={readOnly}
      aria-busy={busy || undefined}
      aria-invalid={invalid || undefined}
      aria-describedby={describedBy}
      value={draft}
      onChange={(event) => onChange(event.target.value)}
      onKeyDown={onKeyDown}
      onBlur={onBlur}
    />
  );
}
