import { useId } from "react";
import { useVideoPick } from "../hooks/useVideoPick";
import { useDaw } from "../state/useDaw";
import {
  DocumentCommand,
  type SetVideoFontPayload,
} from "../types/documentCommands.generated";
import { InlineError } from "../ui";
import { toastCopy } from "../utils/toastCatalog";
import { sendVideoEdit } from "../video/videoEdits";

type VideoFont = SetVideoFontPayload["font"];

const FONTS: readonly { readonly id: VideoFont; readonly label: string }[] = [
  { id: "inter", label: "Inter" },
  { id: "nunito", label: "Nunito (round)" },
  { id: "source_serif", label: "Source Serif (with serifs)" },
  { id: "bebas_neue", label: "Bebas Neue (tall capitals)" },
];

/** The show's font for name titles and captions, saved as soon as one is picked. */
export function VideoFontField() {
  const id = useId();
  const errorId = useId();
  const saved = useDaw((state) => state.project?.video?.font);
  const { picked, pick, busy, error, projectPath } =
    useVideoPick<VideoFont>("video-font");
  if (!saved) return null;

  return (
    <div className="video-export-field">
      <label htmlFor={id}>Font for name titles and captions</label>
      <select
        id={id}
        className="video-export-input"
        value={picked ?? saved}
        aria-busy={busy || undefined}
        aria-describedby={error ? errorId : undefined}
        onChange={(event) => {
          const font = FONTS.find(({ id }) => id === event.target.value)?.id;
          if (!font) return;
          void pick(
            font,
            () =>
              sendVideoEdit(projectPath, DocumentCommand.SetVideoFont, {
                font,
              }),
            {
              done: toastCopy("videoFont.saved"),
              queued: toastCopy("videoFont.queued"),
            },
          );
        }}
      >
        {FONTS.map(({ id: font, label }) => (
          <option key={font} value={font}>
            {label}
          </option>
        ))}
      </select>
      <InlineError id={errorId} message={error} />
    </div>
  );
}
