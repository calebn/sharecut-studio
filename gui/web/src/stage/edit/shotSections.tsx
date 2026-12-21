import { useMemo } from "react";
import { useDawStore } from "../../state/dawStore";
import type { InspectorSection } from "../../system/InspectorSheet";
import type { Selection } from "../../types/project";
import type {
  ProgramCameraView,
  ProgramShotView,
} from "../../types/project.generated";
import { Button, Pill } from "../../ui";
import { CommandButton } from "../../ui/CommandButton";
import { formatTimeShort } from "../../utils/time";
import {
  type PickRefusal,
  type PickWant,
  resolvePick,
} from "../../video/programPayloads";
import {
  markShotReviewed,
  openStudioFor,
} from "../../video/programShotActions";
import { buildShotInspectorModel } from "../../video/videoProgramViewModel";
import { note } from "./sheetNote";

const SAVING = "Saving…";
const REFUSAL: Readonly<Record<PickRefusal, string>> = {
  camera_unsynced: "Still syncing",
  no_wide_camera: "No wide camera is set",
  too_few_cameras: "Needs more synced cameras",
};
const OVERLAY_COPY =
  "Lower thirds and logos over this shot are edited in Overlays.";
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

function holdLine(model: ReturnType<typeof buildShotInspectorModel>): string {
  if (model.pinned) return "Pinned by you";
  if (model.reviewed) return "Reviewed";
  if (model.lockedBy === "comment") return "Held by a comment";
  return "The director may re-cut this after an edit nearby";
}

function isActiveChip(chip: Chip, shot: ProgramShotView): boolean {
  if (chip.want.kind === "camera")
    return shot.cam === chip.id && shot.layout === 1;
  if (chip.want.kind === "grid") return shot.layout === chip.want.size;
  return false;
}

export type ShotHandlers = {
  readonly onReframe?: (shot: ProgramShotView) => void;
};

export function buildShotSections(input: {
  readonly handlers?: ShotHandlers;
  readonly shot: ProgramShotView;
  readonly cameras: readonly ProgramCameraView[];
  readonly speakerName: string | null;
  readonly saving: boolean;
}): readonly InspectorSection[] {
  const { shot, cameras, saving } = input;
  const model = buildShotInspectorModel({
    hasVideo: true,
    cameras,
    shot,
    ...(input.speakerName
      ? { extras: { speakerName: input.speakerName } }
      : {}),
  });
  const chips = chipsOf(cameras).map((chip) => {
    const pick = resolvePick(cameras, chip.want, shot.cam);
    return { chip, pick };
  });
  const busy = saving ? SAVING : undefined;
  const cameraIndex = new Map(cameras.map((c, i) => [c.id, i + 1]));
  return [
    {
      id: "shot",
      rows: [
        {
          id: "span",
          control: note(
            `${formatTimeShort(shot.start)} to ${formatTimeShort(shot.end)} · ${model.durationLabel}`,
          ),
        },
      ],
    },
    {
      id: "angle",
      title: "Angle",
      rows: [
        {
          id: "chips",
          control: (
            <div className="shot-angle-chips" role="group" aria-label="Angle">
              {chips.map(({ chip, pick }) => {
                const refused =
                  typeof pick === "string" ? REFUSAL[pick] : undefined;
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
                    disabledReason={refused ?? busy}
                  >
                    {chip.want.kind === "camera" && key !== undefined
                      ? `${chip.label} (${String(key)})`
                      : chip.label}
                  </CommandButton>
                );
              })}
            </div>
          ),
        },
      ],
    },
    {
      id: "why",
      title: "Why this angle",
      rows: [
        { id: "reason", control: note(model.explanation) },
        {
          id: "hold",
          control: (
            <span className="shot-hold">
              {holdLine(model)}
              {model.reviewed && model.pinned ? (
                <Pill tone="ok">Reviewed</Pill>
              ) : null}
            </span>
          ),
        },
        {
          id: "actions",
          control: (
            <div className="shot-actions">
              <CommandButton
                commandId="video.togglePin"
                args={{ shotId: shot.id }}
                disabledReason={busy}
              >
                {model.canUnpin ? "Unpin shot" : "Pin shot"}
              </CommandButton>
              {model.canMarkReviewed ? (
                <Button
                  disabledReason={busy}
                  onClick={() => void markShotReviewed(shot.id)}
                >
                  Mark reviewed
                </Button>
              ) : null}
              <Button
                onClick={() =>
                  input.handlers?.onReframe
                    ? input.handlers.onReframe(shot)
                    : openStudioFor({
                        tab: "reframe",
                        shotId: shot.id,
                        cameraId: shot.cam,
                      })
                }
              >
                Reframe…
              </Button>
            </div>
          ),
        },
      ],
    },
    {
      id: "overlay",
      title: "Overlay",
      rows: [
        { id: "overlay-copy", control: note(OVERLAY_COPY) },
        {
          id: "overlay-open",
          control: (
            <Button
              onClick={() =>
                openStudioFor(
                  { tab: "overlays", shotId: shot.id, cameraId: null },
                  shot.start,
                )
              }
            >
              Open Overlays
            </Button>
          ),
        },
      ],
    },
  ];
}

export function useShotSectionsFor(
  shotId: string | null,
  handlers?: ShotHandlers,
): readonly InspectorSection[] | null {
  const video = useDawStore((s) => s.project?.video);
  const tracks = useDawStore((s) => s.project?.tracks);
  const inFlight = useDawStore((s) => s.programSession?.inFlightShotId ?? null);
  return useMemo(() => {
    if (shotId === null) return null;
    const shot = video?.shots.find((entry) => entry.id === shotId);
    if (!video || !shot) {
      return [
        { id: "gone", rows: [{ id: "gone", control: note("Shot not found") }] },
      ];
    }
    const cam = video.cameras.find((c) => c.id === shot.cam);
    const track = tracks?.find((t) => t.id === cam?.follows_track_id);
    return buildShotSections({
      handlers,
      shot,
      cameras: video.cameras,
      speakerName: track?.speaker?.trim() || track?.label?.trim() || null,
      saving: inFlight === shot.id,
    });
  }, [handlers, inFlight, shotId, tracks, video]);
}

export function useShotSections(
  selection: Selection,
): readonly InspectorSection[] | null {
  const sections = useShotSectionsFor(
    selection?.kind === "shot" ? selection.id : null,
  );
  return selection?.kind === "shot" ? sections : null;
}
