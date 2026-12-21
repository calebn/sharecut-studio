import { useState } from "react";
import { SPACE_PLAYS } from "../../keymap/typing";
import { useDawStore } from "../../state/dawStore";
import { Button, Pill } from "../../ui";
import { CommandButton } from "../../ui/CommandButton";
import { formatTimeShort } from "../../utils/time";
import { dismissCard, isCardDismissed } from "../../video/programCardDismissal";
import {
  allReviewedText,
  reviewPosition,
  reviewTotals,
} from "../../video/programReview";
import {
  canDirect,
  hasUnreviewed,
  programShown,
  syncedCameraCount,
} from "../../video/videoProgramViewModel";
import { ShotAngleChips } from "./ShotAngleChips";

const SAVING = "Saving…";
const NOT_NOW_NOTICE = "Direct the show is in Commands and shortcuts any time.";

const plural = (n: number, one: string, many: string) =>
  `${String(n)} ${n === 1 ? one : many}`;

function Cap({ keys }: { readonly keys: string }) {
  const phone = useDawStore((s) => s.shellBreakpoint === "phone");
  return phone ? null : (
    <kbd className="program-bar-cap" aria-hidden="true">
      {keys}
    </kbd>
  );
}

export function ProgramBar({
  withPlay = false,
}: {
  readonly withPlay?: boolean;
}) {
  const session = useDawStore((s) => s.programSession);
  const video = useDawStore((s) => s.project?.video);
  const isPlaying = useDawStore((s) => s.isPlaying);
  const [dismissedHere, setDismissedHere] = useState<Readonly<
    Record<string, boolean>
  > | null>(null);
  if (!session || !programShown(video) || !video) return null;

  const path = session.hostPath;
  const dismissed = dismissedHere?.[path] ?? isCardDismissed(path);
  const saving = session.inFlightShotId !== null;
  const review = session.reviewShotId
    ? video.shots.find((shot) => shot.id === session.reviewShotId)
    : undefined;
  const totals = reviewTotals(video);
  const cams = video.cameras;
  const pin = session.livePin;

  const play = withPlay ? (
    <CommandButton
      commandId="transport.togglePlay"
      args={{ episodeOnly: true }}
      aria-pressed={isPlaying}
    >
      {isPlaying ? "Pause" : "Play"}
    </CommandButton>
  ) : null;

  let body: React.ReactNode;
  let label = "Program";
  if (canDirect(video) && !dismissed) {
    label = "Direct the show";
    body = (
      <div className="program-bar-card">
        <h4 className="program-bar-card-title">Direct the show</h4>
        <p className="program-bar-card-copy">
          {`ShareCut can cut between your ${String(syncedCameraCount(video))} cameras as people talk. Every switch stays editable, and Undo takes it all back.`}
        </p>
        <div className="program-bar-actions">
          <CommandButton
            commandId="video.directTheShow"
            variant="primary"
            disabledReason={saving ? SAVING : undefined}
          >
            Direct the show
          </CommandButton>
          <Button
            onClick={() => {
              dismissCard(path);
              setDismissedHere((prev) => ({ ...prev, [path]: true }));
              useDawStore.getState().announceStatus(NOT_NOW_NOTICE, {
                toast: false,
              });
            }}
          >
            Not now
          </Button>
        </div>
      </div>
    );
  } else if (pin) {
    const cam = cams.find((c) => c.id === pin.pick.cam);
    body = (
      <>
        <Pill tone="warning">
          {`Live · ${cam?.label.trim() || "camera"} since ${formatTimeShort(pin.startedAtSec)}`}
        </Pill>
        <CommandButton commandId="video.endLivePin" {...SPACE_PLAYS}>
          End <Cap keys="Esc" />
        </CommandButton>
      </>
    );
  } else if (review) {
    const position = reviewPosition(video, review.id);
    const cam = cams.find((c) => c.id === review.cam);
    const held = saving && session.inFlightShotId === review.id;
    body = (
      <>
        <span className="program-bar-text" aria-live="polite">
          {`Switch ${String((position?.index ?? 0) + 1)} of ${String(position?.total ?? totals.total)} · ${formatTimeShort(review.start)} · ${cam?.label.trim() || "Camera"}${review.reason ? ` · ${review.reason.replaceAll("_", " ")}` : ""}`}
        </span>
        <CommandButton commandId="video.reviewPrev" {...SPACE_PLAYS}>
          Previous switch <Cap keys="←" />
        </CommandButton>
        <CommandButton commandId="video.reviewNext" {...SPACE_PLAYS}>
          Next switch <Cap keys="→" />
        </CommandButton>
        <ShotAngleChips shot={review} cameras={cams} saving={held} />
        {withPlay ? (
          <Button
            onClick={() =>
              useDawStore.getState().patchProgramSession({
                studioIntent: {
                  tab: "program",
                  shotId: review.id,
                  cameraId: null,
                },
              })
            }
            {...SPACE_PLAYS}
          >
            Inspect
          </Button>
        ) : (
          <CommandButton
            commandId="edit.inspect"
            args={{ open: true }}
            {...SPACE_PLAYS}
          >
            Inspect <Cap keys="I" />
          </CommandButton>
        )}
        <CommandButton
          commandId="video.markReviewed"
          variant="primary"
          disabledReason={held ? SAVING : undefined}
          autoFocus
          {...SPACE_PLAYS}
        >
          Mark reviewed <Cap keys="Enter" />
        </CommandButton>
        <CommandButton commandId="video.endReview" {...SPACE_PLAYS}>
          Done <Cap keys="Esc" />
        </CommandButton>
      </>
    );
  } else if (hasUnreviewed(video)) {
    body = (
      <>
        <span className="program-bar-text">
          {`Director made ${plural(totals.left, "switch", "switches")}`}
        </span>
        <CommandButton commandId="video.review" variant="primary">
          Review switches
        </CommandButton>
        <CommandButton commandId="video.markAllReviewed">
          Mark all reviewed
        </CommandButton>
      </>
    );
  } else if (totals.total > 0) {
    body = (
      <span className="program-bar-text">{allReviewedText(totals.total)}</span>
    );
  } else {
    const pinned = video.shots.filter((s) => s.source === "pinned").length;
    body = (
      <>
        <span className="program-bar-text">
          {pinned > 0
            ? `Director off · ${plural(pinned, "pinned shot", "pinned shots")}`
            : "Director off"}
        </span>
        {canDirect(video) ? (
          <CommandButton commandId="video.directTheShow">
            Direct the show
          </CommandButton>
        ) : null}
      </>
    );
  }

  return (
    <section
      className="program-bar"
      aria-label={label}
      data-state={review ? "review" : pin ? "live" : "idle"}
    >
      {play}
      {body}
    </section>
  );
}
