import { SPACE_PLAYS } from "../../keymap/typing";
import type {
  ProgramCameraView,
  ProgramShotView,
} from "../../types/project.generated";
import { CommandButton } from "../../ui/CommandButton";
import { cameraName } from "../../video/cameraNames";
import { gridLabel, gridSize, gridsFor } from "../../video/programGrids";
import {
  PICK_REFUSED,
  type PickWant,
  resolvePick,
} from "../../video/programPayloads";

const SAVING = "Saving…";

type Chip = {
  readonly id: string;
  readonly label: string;
  readonly want: PickWant;
};

function chipsOf(
  cameras: readonly ProgramCameraView[],
  shot: ProgramShotView,
): readonly Chip[] {
  const synced = cameras.filter((cam) => cam.synced).length;
  return [
    ...cameras.map((cam, index) => ({
      id: cam.id,
      label: cameraName(cam, cameras),
      want: { kind: "camera", index } as const,
    })),
    { id: "wide", label: "Wide", want: { kind: "wide" } as const },
    ...gridsFor(Math.max(synced, shot.layout)).map((grid) => ({
      id: grid,
      label: gridLabel(grid),
      want: { kind: "grid", size: gridSize(grid) } as const,
    })),
  ];
}

function isActiveChip(chip: Chip, shot: ProgramShotView): boolean {
  if (chip.want.kind === "camera")
    return shot.cam === chip.id && shot.layout === 1;
  if (chip.want.kind === "grid") return shot.layout === chip.want.size;
  return false;
}

export function ShotAngleChips({
  shot,
  cameras,
  saving,
}: {
  readonly shot: ProgramShotView;
  readonly cameras: readonly ProgramCameraView[];
  readonly saving: boolean;
}) {
  const cameraIndex = new Map(cameras.map((c, i) => [c.id, i + 1]));
  return (
    <div className="shot-angle-chips" role="group" aria-label="Angle">
      {chipsOf(cameras, shot).map((chip) => {
        const pick = resolvePick(cameras, chip.want, shot.cam);
        const refused =
          typeof pick === "string" ? PICK_REFUSED[pick] : undefined;
        const key = cameraIndex.get(chip.id);
        return (
          <CommandButton
            key={chip.id}
            commandId="video.setShotAngle"
            args={
              typeof pick === "string"
                ? undefined
                : { shotId: shot.id, cam: pick.cam, also: pick.also }
            }
            aria-pressed={isActiveChip(chip, shot)}
            {...SPACE_PLAYS}
            disabledReason={refused ?? (saving ? SAVING : undefined)}
          >
            {chip.want.kind === "camera" && key !== undefined
              ? `${chip.label} (${String(key)})`
              : chip.label}
          </CommandButton>
        );
      })}
    </div>
  );
}
