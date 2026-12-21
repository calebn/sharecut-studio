import { SPACE_PLAYS } from "../../keymap/typing";
import type {
  ProgramCameraView,
  ProgramShotView,
} from "../../types/project.generated";
import { CommandButton } from "../../ui/CommandButton";
import {
  type PickRefusal,
  type PickWant,
  resolvePick,
} from "../../video/programPayloads";

const SAVING = "Saving…";
const REFUSAL: Readonly<Record<PickRefusal, string>> = {
  camera_unsynced: "Still syncing",
  no_wide_camera: "No wide camera is set",
  too_few_cameras: "Needs more synced cameras",
};
const GRIDS = [2, 3, 4] as const;

type Chip = {
  readonly id: string;
  readonly label: string;
  readonly want: PickWant;
};

function chipsOf(cameras: readonly ProgramCameraView[]): readonly Chip[] {
  return [
    ...cameras.map((cam, index) => ({
      id: cam.id,
      label: cam.label.trim() || `Camera ${String(index + 1)}`,
      want: { kind: "camera", index } as const,
    })),
    { id: "wide", label: "Wide", want: { kind: "wide" } as const },
    ...GRIDS.map((size) => ({
      id: `grid-${String(size)}`,
      label: `${String(size)}-up`,
      want: { kind: "grid", size } as const,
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
      {chipsOf(cameras).map((chip) => {
        const pick = resolvePick(cameras, chip.want, shot.cam);
        const refused = typeof pick === "string" ? REFUSAL[pick] : undefined;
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
