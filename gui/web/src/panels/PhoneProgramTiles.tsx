import type { VideoCameraResponse } from "../api";
import type { PhoneVideoControlsModel } from "../hooks/usePhoneVideoControls";
import { useShotLanePictures } from "../hooks/useShotLanePictures";
import { useVideoProgram } from "../hooks/useVideoProgram";
import { useDawStore } from "../state/dawStore";
import { SegmentedControl, ToggleButton } from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";
import { angleTiles, pressAngle } from "./angleTiles";
import { CameraFace, GridDrawing, PhoneAngleTile } from "./PhoneAngleTile";

/**
 * Why a button is refused, for the eye: touch has no hover, and the button
 * already carries this for a screen reader.
 */
function PhoneRefusal({
  label,
  reason,
}: {
  readonly label: string;
  readonly reason: string;
}) {
  return (
    <p className="phone-video-meta" aria-hidden="true">
      {`${label}: ${reason}`}
    </p>
  );
}

type PhoneTilesProps = {
  readonly projectPath: string;
  readonly cameras: readonly VideoCameraResponse[];
  /** What to say of a camera that isn't in sync. */
  readonly outOfSync: string;
};

/**
 * The phone's camera, wide and grid buttons. They switch the Program with the
 * same targets as the digits, W and G on a computer: live while playing, to the
 * next cut when paused, or over the selected range or shot.
 */
export function PhoneProgramTiles({
  projectPath,
  cameras,
  onSwitch,
  outOfSync,
}: PhoneTilesProps & {
  /** A press switched the Program, so the preview shows the show again. */
  readonly onSwitch: () => void;
}) {
  const program = useDawStore((s) => s.project?.video);
  const model = useVideoProgram({ enabled: true, projectPath, program });
  const pictures = useShotLanePictures(projectPath);
  const tiles = angleTiles(model, outOfSync);
  const wideId = model.cameras.find((cam) => cam.wide && cam.synced)?.id;
  return (
    <>
      <div
        className="phone-video-angles-grid"
        role="group"
        aria-label="Switch camera"
      >
        {tiles.map(({ item, label, refused }) => (
          <PhoneAngleTile
            key={item.id}
            label={label}
            pressed={item.isActive}
            live={item.isLivePinned}
            disabledReason={refused}
            onClick={() => {
              pressAngle(item);
              if (refused === undefined) onSwitch();
            }}
          >
            {item.gridLayout ? (
              <GridDrawing layout={item.gridLayout} />
            ) : (
              <CameraFace
                cameraId={item.tileKind === "wide" ? wideId : item.cameraId}
                cameras={cameras}
                pictures={pictures}
              />
            )}
          </PhoneAngleTile>
        ))}
      </div>
      {tiles.map(({ item, refused }) =>
        refused === undefined ? null : (
          <PhoneRefusal key={item.id} label={item.label} reason={refused} />
        ),
      )}
    </>
  );
}

/** One button for each camera while the show has no shots: a press picks the one to look at. */
export function PhoneCameraTiles({
  projectPath,
  model,
  outOfSync,
}: Omit<PhoneTilesProps, "cameras"> & {
  readonly model: PhoneVideoControlsModel;
}) {
  const pictures = useShotLanePictures(projectPath);
  return (
    <>
      <div className="phone-video-angles-grid">
        {model.angleTiles.map((tile) => (
          <PhoneAngleTile
            key={tile.cameraId}
            label={tile.label}
            aria-label={tile.ariaLabel}
            pressed={tile.active}
            disabledReason={
              model.busy ? BUSY_REASON : tile.synced ? undefined : outOfSync
            }
            onClick={() => model.selectCamera(tile.cameraId)}
          >
            <CameraFace
              cameraId={tile.cameraId}
              cameras={model.cameras}
              pictures={pictures}
            />
          </PhoneAngleTile>
        ))}
      </div>
      {model.angleTiles.map((tile) =>
        tile.synced ? null : (
          <PhoneRefusal
            key={tile.cameraId}
            label={tile.label}
            reason={outOfSync}
          />
        ),
      )}
    </>
  );
}

/** Previews and reframes the camera the show has on screen, or a picked one. */
export function PhoneFramedCamera({
  model,
  outOfSync,
}: {
  readonly model: PhoneVideoControlsModel;
  readonly outOfSync: string;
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
      {model.angleTiles.map((tile) => (
        <ToggleButton
          key={tile.cameraId}
          quiet
          role="radio"
          aria-checked={tile.active}
          pressed={tile.active}
          disabledReason={
            model.busy ? BUSY_REASON : tile.synced ? undefined : outOfSync
          }
          onClick={() => model.selectCamera(tile.cameraId)}
        >
          {tile.label}
        </ToggleButton>
      ))}
    </SegmentedControl>
  );
}
