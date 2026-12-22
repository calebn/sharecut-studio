import { useMemo } from "react";
import { seekTransport } from "../../commands/seek";
import { useDawStore } from "../../state/dawStore";
import type { InspectorSection } from "../../system/InspectorSheet";
import { selectCommentOnTimeline } from "../../timeline/selectOnTimeline";
import type { Selection, TimelineComment } from "../../types/project";
import type {
  ProgramCameraView,
  ProgramShotView,
} from "../../types/project.generated";
import { Button, Pill } from "../../ui";
import { CommandButton } from "../../ui/CommandButton";
import { formatTimeShort } from "../../utils/time";
import { openStudioFor } from "../../video/programShotActions";
import { buildShotInspectorModel } from "../../video/videoProgramViewModel";
import { ShotAngleChips } from "./ShotAngleChips";
import { note } from "./sheetNote";

const SAVING = "Saving…";
const OVERLAY_COPY =
  "Lower thirds and logos over this shot are edited in Overlays.";
const COMMENT_EXCERPT_CHARS = 40;

function commentLine(comment: TimelineComment): string {
  const body = comment.body.trim();
  const cut = body.length > COMMENT_EXCERPT_CHARS;
  const excerpt = cut ? body.slice(0, COMMENT_EXCERPT_CHARS).trimEnd() : body;
  return `Held by a comment: "${excerpt}${cut ? "…" : ""}"`;
}

function holdLine(model: ReturnType<typeof buildShotInspectorModel>): string {
  if (model.pinned) return "Pinned by you";
  if (model.reviewed) return "Reviewed";
  if (model.lockedBy === "comment") return "Held by a comment";
  return "The director may re-cut this after an edit nearby";
}

export type ShotHandlers = {
  readonly onReframe?: (shot: ProgramShotView) => void;
};

function buildShotSections(input: {
  readonly handlers?: ShotHandlers;
  readonly shot: ProgramShotView;
  readonly cameras: readonly ProgramCameraView[];
  readonly speakerName: string | null;
  readonly comment: TimelineComment | null;
  readonly saving: boolean;
}): readonly InspectorSection[] {
  const { shot, cameras, saving, comment } = input;
  const model = buildShotInspectorModel({
    hasVideo: true,
    cameras,
    shot,
    ...(input.speakerName
      ? { extras: { speakerName: input.speakerName } }
      : {}),
  });
  const busy = saving ? SAVING : undefined;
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
            <ShotAngleChips shot={shot} cameras={cameras} saving={saving} />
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
              {model.lockedBy === "comment" && comment ? (
                <Button
                  variant="link"
                  onClick={() => selectCommentOnTimeline(comment)}
                >
                  {commentLine(comment)}
                </Button>
              ) : (
                holdLine(model)
              )}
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
                <CommandButton
                  commandId="video.markReviewed"
                  args={{ shotId: shot.id }}
                  disabledReason={busy}
                >
                  Mark reviewed
                </CommandButton>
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
              onClick={() => {
                openStudioFor({
                  tab: "overlays",
                  shotId: shot.id,
                  cameraId: null,
                });
                void seekTransport(shot.start, null);
              }}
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
  const comments = useDawStore((s) => s.project?.comments);
  const saving = useDawStore(
    (s) =>
      shotId !== null &&
      (s.programSession?.inFlightShotIds.includes(shotId) ?? false),
  );
  return useMemo(() => {
    if (shotId === null) return null;
    const shot = video?.shots.find((entry) => entry.id === shotId);
    if (!video || !shot) {
      return [
        {
          id: "gone",
          rows: [{ id: "gone", control: note("That shot can't be found") }],
        },
      ];
    }
    const cam = video.cameras.find((c) => c.id === shot.cam);
    const track = tracks?.find((t) => t.id === cam?.follows_track_id);
    return buildShotSections({
      handlers,
      shot,
      cameras: video.cameras,
      speakerName: track?.speaker?.trim() || track?.label?.trim() || null,
      comment: comments?.find((c) => c.id === shot.held_by_comment) ?? null,
      saving,
    });
  }, [comments, handlers, saving, shotId, tracks, video]);
}

export function useShotSections(
  selection: Selection,
): readonly InspectorSection[] | null {
  const sections = useShotSectionsFor(
    selection?.kind === "shot" ? selection.id : null,
  );
  return selection?.kind === "shot" ? sections : null;
}
