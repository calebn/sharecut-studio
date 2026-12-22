import type { PhoneVideoControlsModel } from "../hooks/usePhoneVideoControls";
import { useVideoProgram } from "../hooks/useVideoProgram";
import { useDawStore } from "../state/dawStore";
import { Pill, SegmentedControl, ToggleButton } from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";
import { PICK_REFUSED } from "../video/programPayloads";
import { angleTiles, pressAngle } from "./angleTiles";

/**
 * The phone's camera, wide and grid buttons. They switch the Program with the
 * same targets as the digits, W and G on a computer: live while playing, to the
 * next cut when paused, or over the selected range or shot.
 */
export function PhoneProgramTiles({
  onSwitch,
}: {
  /** A press switched the Program, so the preview shows the show again. */
  readonly onSwitch: () => void;
}) {
  const program = useDawStore((s) => s.project?.video);
  const hostPath = useDawStore((s) => s.programSession?.hostPath ?? "");
  const model = useVideoProgram({
    enabled: true,
    projectPath: hostPath,
    program,
  });
  const tiles = angleTiles(model);
  return (
    <>
      <div
        className="phone-video-angles-grid"
        role="group"
        aria-label="Switch camera"
      >
        {tiles.map(({ item, label, refused }) => (
          <ToggleButton
            key={item.id}
            className="phone-video-angle-tile"
            pressed={item.isActive}
            disabledReason={refused}
            onClick={() => {
              pressAngle(item);
              if (refused === undefined) onSwitch();
            }}
          >
            {label}
            {item.isLivePinned ? (
              <>
                {" "}
                <Pill tone="warning">Live</Pill>
              </>
            ) : null}
          </ToggleButton>
        ))}
      </div>
      {tiles.map(({ item, refused }) =>
        refused === undefined ? null : (
          // Touch has no hover, and the button already carries this for a
          // screen reader.
          <p key={item.id} className="phone-video-meta" aria-hidden="true">
            {`${item.label}: ${refused}`}
          </p>
        ),
      )}
    </>
  );
}

/** Previews and reframes the camera the show has on screen, or a picked one. */
export function PhoneFramedCamera({
  model,
}: {
  readonly model: PhoneVideoControlsModel;
}) {
  return (
    <SegmentedControl label="Camera to reframe" role="radiogroup">
      <ToggleButton
        quiet
        role="radio"
        aria-checked={model.followsShow}
        pressed={model.followsShow}
        disabledReason={model.busy ? BUSY_REASON : undefined}
        onClick={model.followShow}
      >
        Show
      </ToggleButton>
      {model.angleSheet.tiles.map((tile) => (
        <ToggleButton
          key={tile.tileId}
          quiet
          role="radio"
          aria-checked={tile.active}
          pressed={tile.active}
          disabledReason={
            model.busy
              ? BUSY_REASON
              : tile.disabled
                ? PICK_REFUSED.camera_unsynced
                : undefined
          }
          onClick={() => model.selectCamera(tile.cameraId)}
        >
          {tile.label}
        </ToggleButton>
      ))}
    </SegmentedControl>
  );
}
