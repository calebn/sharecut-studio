import type { VideoProgramModel } from "../hooks/useVideoProgram";
import { SPACE_PLAYS } from "../keymap/typing";
import { useDaw } from "../state/useDaw";
import { Pill, ToggleButton } from "../ui";
import { camerasFitting, notInSync } from "../video/cameraSync";
import { angleTiles, pressAngle } from "./angleTiles";

/** One button for each camera, Wide and Grid, with their keys, on a computer. */
export function ProgramAngleStrip({
  model,
}: {
  readonly model: Pick<VideoProgramModel, "angleStrip" | "cameras">;
}) {
  const outOfSync = notInSync(useDaw(camerasFitting), "Video");
  if (!model.angleStrip.visible) return null;
  return (
    <div
      className="video-program-angle-strip"
      role="group"
      aria-label="Camera angle strip"
    >
      {angleTiles(model, outOfSync).map(({ item, label, refused }) => (
        <ToggleButton
          key={item.id}
          pressed={item.isActive}
          disabledReason={refused}
          {...SPACE_PLAYS}
          aria-label={item.ariaLabel}
          onClick={() => pressAngle(item)}
        >
          <span className="video-program-tile-content">
            {item.hotkeyHint ? (
              <span className="video-program-hotkey">{item.hotkeyHint}</span>
            ) : null}
            <span>{label}</span>
            {item.isLivePinned ? (
              <Pill tone="warning">Live pin</Pill>
            ) : item.isPreviewing ? (
              <Pill tone="audition">Preview</Pill>
            ) : item.statusLabel ? (
              <Pill tone="neutral">{item.statusLabel}</Pill>
            ) : null}
          </span>
        </ToggleButton>
      ))}
    </div>
  );
}
