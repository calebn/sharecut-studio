import { useState } from "react";
import { SPACE_PLAYS } from "../../keymap/typing";
import { useDawStore } from "../../state/dawStore";
import { Button, Pill } from "../../ui";
import { CommandButton } from "../../ui/CommandButton";
import {
  allReviewedText,
  reviewPosition,
  reviewTotals,
} from "../../utils/programReview";
import { formatTimeShort } from "../../utils/time";
import {
  directorStateText,
  reviewLine,
  summaryText,
} from "../../video/programBarCopy";
import { dismissCard, isCardDismissed } from "../../video/programCardDismissal";
import {
  canDirect,
  hasUnreviewed,
  isFirstRun,
  programShown,
  syncedCameraCount,
} from "../../video/videoProgramViewModel";
import { ProgramBarMore } from "./ProgramBarMore";
import { ShotAngleChips } from "./ShotAngleChips";

const SAVING = "Saving…";
const NOT_NOW_NOTICE = "Direct the show is in Commands and shortcuts any time.";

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
  const tracks = useDawStore((s) => s.project?.tracks);
  const [dismissedHere, setDismissedHere] = useState<Readonly<
    Record<string, boolean>
  > | null>(null);
  if (!session || !programShown(video) || !video) return null;

  const path = session.hostPath;
  const dismissed = dismissedHere?.[path] ?? isCardDismissed(path);
  const saving = session.inFlightShotIds.length > 0;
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
  if (pin) {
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
  } else if (isFirstRun(video) && !dismissed) {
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
  } else if (review) {
    const held = session.inFlightShotIds.includes(review.id);
    const cam = cams.find((c) => c.id === review.cam);
    const track = tracks?.find((t) => t.id === cam?.follows_track_id);
    body = (
      <>
        <span className="program-bar-text" aria-live="polite">
          {reviewLine(
            video,
            review,
            reviewPosition(video, review.id, session.reviewRoster),
            track?.speaker?.trim() || track?.label?.trim() || null,
          )}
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
        <span className="program-bar-text">{summaryText(totals.total)}</span>
        <CommandButton commandId="video.review" variant="primary">
          Review switches
        </CommandButton>
        <ProgramBarMore commandId="video.markAllReviewed" />
      </>
    );
  } else if (totals.total > 0) {
    body = (
      <span className="program-bar-text">{allReviewedText(totals.total)}</span>
    );
  } else {
    body = (
      <>
        <span className="program-bar-text">{directorStateText(video)}</span>
        {canDirect(video) ? (
          <ProgramBarMore commandId="video.directTheShow" />
        ) : null}
      </>
    );
  }

  return (
    <section
      className="program-bar"
      aria-label={withPlay ? `${label} in Video studio` : label}
      data-state={pin ? "live" : review ? "review" : "idle"}
    >
      {play}
      {body}
    </section>
  );
}
