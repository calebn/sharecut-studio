import { type CSSProperties, useEffect, useId, useRef } from "react";
import { useVideoColors } from "../hooks/useVideoColors";
import { Button, InlineError } from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";
import {
  readableOnBox,
  sameVideoColors,
  USUAL_VIDEO_COLORS,
  type VideoColorPart,
} from "../video/videoColors";

const PARTS: readonly {
  readonly id: VideoColorPart;
  readonly label: string;
}[] = [
  { id: "text", label: "Text" },
  { id: "box", label: "Box behind it" },
  { id: "highlight", label: "Word being said" },
];

/** One color. Every shade of a drag is shown, and the one it ends on is picked. */
function ColorInput({
  label,
  color,
  onShow,
  onPick,
}: {
  readonly label: string;
  readonly color: string;
  readonly onShow: (color: string) => void;
  readonly onPick: (color: string) => void;
}) {
  const id = useId();
  const input = useRef<HTMLInputElement>(null);
  const pick = useRef(onPick);
  useEffect(() => {
    pick.current = onPick;
  }, [onPick]);
  // React's onChange follows the drag. The browser's own change event comes at its end.
  useEffect(() => {
    const element = input.current;
    if (!element) return;
    const done = () => pick.current(element.value.toUpperCase());
    element.addEventListener("change", done);
    return () => element.removeEventListener("change", done);
  }, []);
  return (
    <label className="video-colors-field" htmlFor={id}>
      <input
        ref={input}
        id={id}
        className="video-colors-input"
        type="color"
        value={color.toLowerCase()}
        onChange={(event) => onShow(event.target.value.toUpperCase())}
      />
      <span>{label}</span>
    </label>
  );
}

/** The show's own colors for name titles and captions, kept in the project. */
export function VideoColorsField() {
  const { colors, busy, error, show, pick } = useVideoColors();
  if (!colors) return null;
  return (
    <div
      className="video-colors"
      role="group"
      aria-label="Colors for name titles and captions"
      aria-busy={busy || undefined}
    >
      <span
        className="video-colors-sample"
        style={
          {
            "--sample-text": colors.text,
            "--sample-box": colors.box,
            "--sample-highlight": colors.highlight,
          } as CSSProperties
        }
        aria-hidden="true"
      >
        Titles and <b>captions</b>
      </span>
      {PARTS.map(({ id, label }) => (
        <ColorInput
          key={id}
          label={label}
          color={colors[id]}
          onShow={(color) => show({ [id]: color })}
          onPick={(color) => pick({ [id]: color })}
        />
      ))}
      <Button
        disabledReason={
          busy
            ? BUSY_REASON
            : sameVideoColors(colors, USUAL_VIDEO_COLORS)
              ? "These are the usual colors."
              : undefined
        }
        onClick={() => pick(USUAL_VIDEO_COLORS)}
      >
        Use the usual colors
      </Button>
      <p className="video-colors-note" role="status">
        {readableOnBox(colors) ? "" : "This text is hard to read on this box."}
      </p>
      <InlineError message={error} />
    </div>
  );
}
