import {
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  JobCancelledError,
  planVideoCollect,
  type VideoCameraResponse,
  type VideoCollectCountsResponse,
} from "../api";
import { JobProgressRow } from "../feedback/JobProgressRow";
import { useProjectMutation } from "../hooks/useProjectMutation";
import { focusWasDropped } from "../hooks/useRestoreButtonFocus";
import { formatBytes } from "../models";
import { Button, InlineError } from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";
import { useStableCallback } from "../utils/useStableCallback";
import { runVideoCollect } from "../video/runVideoFilesJob";
import { useRunningVideoJob } from "../video/useRunningVideoJob";

function filesLabel(count: number): string {
  return count === 1 ? "1 file" : `${count} files`;
}

/** Source files kept in place outside the project folder: what Collect media copies. */
function keptOutside(cameras: readonly VideoCameraResponse[]): string[] {
  const ids = new Set<string>();
  for (const cam of cameras) {
    for (const media of cam.media) {
      if (media.outside_project) ids.add(media.source_id);
    }
  }
  return [...ids].sort();
}

/** Why files will not (or did not) copy, in one sentence, or "". */
function skippedLine(result: VideoCollectCountsResponse): string {
  const { offline, no_space: noSpace, changed } = result;
  const other = result.failures - offline - noSpace - changed;
  const parts: string[] = [];
  if (offline > 0)
    parts.push(
      `${filesLabel(offline)} missing (find ${offline === 1 ? "it" : "them"} first)`,
    );
  if (noSpace > 0) {
    parts.push(`${filesLabel(noSpace)} too big for the free disk space`);
  }
  if (changed > 0) parts.push(`${filesLabel(changed)} changed since import`);
  if (other > 0) parts.push(`${filesLabel(other)} could not be read or copied`);
  return parts.length > 0 ? `Skipped: ${parts.join(", ")}.` : "";
}

function planLine(plan: VideoCollectCountsResponse): string {
  const skipped = skippedLine(plan);
  if (plan.would_collect === 0) {
    return skipped || "Every file is already inside the project folder.";
  }
  const ask = `Copy ${filesLabel(plan.would_collect)} (${formatBytes(plan.bytes_to_copy)}) into the project? Originals stay where they are.`;
  return skipped ? `${ask} ${skipped}` : ask;
}

function resultLine(result: VideoCollectCountsResponse): string {
  const copied =
    result.collected > 0
      ? `Copied ${filesLabel(result.collected)} (${formatBytes(result.bytes_copied)}) into the project.`
      : "";
  return (
    [copied, skippedLine(result)].filter(Boolean).join(" ") ||
    "Every file is already inside the project folder."
  );
}

type Plan = {
  readonly response: VideoCollectCountsResponse;
  readonly basis: string;
};

type Props = {
  readonly projectPath: string;
  readonly cameras: readonly VideoCameraResponse[];
  /** Another camera action is running. */
  readonly busy: boolean;
  /** Tells the panel a collect is running, so its other actions wait. */
  readonly onWorkingChange: (working: boolean) => void;
  /** Reload the cameras after files were copied. */
  readonly onCollected: () => Promise<void>;
};

/**
 * Collect media (#6033): copy camera files kept outside the project folder into
 * it, so the project moves as one folder. The first press only plans the copy;
 * the copy runs on the host's confirm, and only if that plan still holds. It is a
 * job, so it goes on when the panel closes, and shows here again when it opens.
 */
export function VideoCollectMedia({
  projectPath,
  cameras,
  busy,
  onWorkingChange,
  onCollected,
}: Props) {
  const outside = useMemo(() => keptOutside(cameras), [cameras]);
  // A plan is for the files it was made from; any change to them drops it.
  const basis = outside.join("\n");
  const [plan, setPlan] = useState<Plan | null>(null);
  const [message, setMessage] = useState("");
  const [cancelFailed, setCancelFailed] = useState<string | null>(null);
  const {
    busy: asking,
    error,
    setError,
    run: runMutation,
  } = useProjectMutation("video-collect");
  const abortRef = useRef<AbortController | null>(null);
  const shownPlan =
    plan !== null && plan.basis === basis ? plan.response : null;
  const reloadCameras = useStableCallback(onCollected);
  // Once its files are in the project the cameras read differently.
  const job = useRunningVideoJob(
    "video_collect",
    projectPath,
    () => void reloadCameras(),
  );
  const working = asking || job !== null;

  // The parent keys this component on the project, so a new project starts clean.
  useEffect(() => () => abortRef.current?.abort(), []);

  const tellWorking = useStableCallback(onWorkingChange);
  // The panel's other actions wait, also for a copy that an earlier visit started.
  useEffect(() => {
    if (!working) return undefined;
    tellWorking(true);
    return () => tellWorking(false);
  }, [tellWorking, working]);

  // What a copy said is old once another camera action runs.
  useEffect(() => {
    if (!busy) return;
    setMessage("");
    setError(null);
  }, [busy, setError]);

  // The plan takes the place of the button that asked for it, and Cancel the other way round.
  const collectButton = useRef<HTMLButtonElement>(null);
  const planCard = useRef<HTMLDivElement>(null);
  const planText = useId();
  const cancelled = useRef(false);
  const planShown = shownPlan !== null;
  useLayoutEffect(() => {
    if (planShown) {
      if (focusWasDropped()) planCard.current?.focus();
    } else if (cancelled.current) {
      collectButton.current?.focus();
    }
    cancelled.current = false;
  }, [planShown]);

  const look = async () => {
    const controller = new AbortController();
    abortRef.current = controller;
    setMessage("");
    setCancelFailed(null);
    const response = await runMutation(() =>
      planVideoCollect(projectPath, controller.signal),
    );
    if (response && !controller.signal.aborted) setPlan({ response, basis });
  };

  const copy = async (confirmed: VideoCollectCountsResponse) => {
    setPlan(null);
    const result = await runMutation(async () => {
      try {
        return resultLine(
          await runVideoCollect(
            {
              projectPath,
              expectFiles: confirmed.would_collect,
              expectBytes: confirmed.bytes_to_copy,
            },
            resultLine,
          ),
        );
      } catch (failure) {
        if (failure instanceof JobCancelledError) {
          return "Cancelled. Nothing was copied into the project.";
        }
        throw failure;
      }
    });
    if (result === undefined) return;
    setMessage(result);
    void reloadCameras();
  };

  if (outside.length === 0 && !working && message === "" && error === null) {
    return null;
  }
  const disabledReason = busy || working ? BUSY_REASON : undefined;
  return (
    <div
      className="video-ingest-form"
      role="group"
      aria-label="Collect media"
      aria-busy={working || undefined}
    >
      {job ? (
        <JobProgressRow
          title="Copying media into the project"
          job={job}
          startingCopy="Starting…"
          cancellingCopy="Cancelling…"
          onCancelFailed={setCancelFailed}
        />
      ) : shownPlan === null ? (
        outside.length > 0 ? (
          <div className="video-ingest-row">
            <span className="video-ingest-meta">
              {`${filesLabel(outside.length)} kept outside the project folder.`}
            </span>
            <Button
              ref={collectButton}
              disabledReason={disabledReason}
              onClick={() => void look()}
            >
              Collect media
            </Button>
          </div>
        ) : null
      ) : (
        <div
          key="plan"
          ref={planCard}
          className="video-ingest-row"
          role="group"
          aria-label="Check before copying"
          aria-describedby={planText}
          tabIndex={-1}
        >
          <span id={planText} className="video-ingest-meta">
            {planLine(shownPlan)}
          </span>
          {shownPlan.would_collect > 0 ? (
            <Button
              variant="primary"
              disabledReason={disabledReason}
              onClick={() => void copy(shownPlan)}
            >
              Copy into project
            </Button>
          ) : null}
          <Button
            disabledReason={working ? BUSY_REASON : undefined}
            onClick={() => {
              cancelled.current = true;
              setPlan(null);
            }}
          >
            {shownPlan.would_collect > 0 ? "Cancel" : "Close"}
          </Button>
        </div>
      )}
      <p className="video-ingest-meta" role="status">
        {message}
      </p>
      <InlineError message={job ? cancelFailed : error} />
    </div>
  );
}
