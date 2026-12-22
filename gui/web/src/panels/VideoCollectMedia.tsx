import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  collectVideoMedia,
  type VideoCameraResponse,
  type VideoCollectResponse,
} from "../api";
import { formatBytes } from "../models";
import { Button, InlineError } from "../ui";
import { BUSY_REASON } from "../ui/disabledReason";
import { errorMessage } from "../utils/apiError";

const COLLECT_FAILED = "Couldn't collect media. Try again.";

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

function countStatus(result: VideoCollectResponse, status: string): number {
  return result.items.filter((item) => item.status === status).length;
}

/** Why files will not (or did not) copy, in one sentence, or "". */
function skippedLine(result: VideoCollectResponse): string {
  const offline = countStatus(result, "offline");
  const noSpace = countStatus(result, "no_space");
  const changed = countStatus(result, "changed");
  const other = Math.max(0, result.failures - offline - noSpace - changed);
  const parts: string[] = [];
  if (offline > 0) parts.push(`${filesLabel(offline)} offline (relink first)`);
  if (noSpace > 0) {
    parts.push(`${filesLabel(noSpace)} too big for the free disk space`);
  }
  if (changed > 0) parts.push(`${filesLabel(changed)} changed since import`);
  if (other > 0) parts.push(`${filesLabel(other)} could not be read or copied`);
  return parts.length > 0 ? `Skipped: ${parts.join(", ")}.` : "";
}

function planLine(plan: VideoCollectResponse): string {
  const skipped = skippedLine(plan);
  if (plan.would_collect === 0) {
    return skipped || "Every file is already inside the project folder.";
  }
  const ask = `Copy ${filesLabel(plan.would_collect)} (${formatBytes(plan.bytes_to_copy)}) into the project? Originals stay where they are.`;
  return skipped ? `${ask} ${skipped}` : ask;
}

function resultLine(result: VideoCollectResponse): string {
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
  readonly response: VideoCollectResponse;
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
 * the copy runs on the host's confirm, and only if that plan still holds.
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
  const [working, setWorking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const shownPlan =
    plan !== null && plan.basis === basis ? plan.response : null;

  // The parent keys this component on the project, so a new project starts clean.
  useEffect(() => () => abortRef.current?.abort(), []);

  const run = useCallback(
    async (expected: VideoCollectResponse | null) => {
      if (abortRef.current !== null) return;
      const controller = new AbortController();
      abortRef.current = controller;
      setWorking(true);
      onWorkingChange(true);
      setError(null);
      setMessage("");
      try {
        const body = await collectVideoMedia({
          projectPath,
          apply: expected !== null,
          expectFiles: expected?.would_collect,
          expectBytes: expected?.bytes_to_copy,
          signal: controller.signal,
        });
        if (controller.signal.aborted) return;
        if (expected === null) {
          setPlan({ response: body, basis });
        } else {
          setPlan(null);
          setMessage(resultLine(body));
          await onCollected();
        }
      } catch (failure) {
        if (!controller.signal.aborted) {
          setPlan(null);
          setError(errorMessage(failure, COLLECT_FAILED));
        }
      } finally {
        abortRef.current = null;
        // Always tell the panel, also when an unmount aborted the request.
        onWorkingChange(false);
        if (!controller.signal.aborted) setWorking(false);
      }
    },
    [basis, onCollected, onWorkingChange, projectPath],
  );

  if (outside.length === 0 && message === "" && error === null) {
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
      {shownPlan === null ? (
        outside.length > 0 ? (
          <div className="video-ingest-row">
            <span className="video-ingest-meta">
              {`${filesLabel(outside.length)} kept outside the project folder.`}
            </span>
            <Button
              disabledReason={disabledReason}
              onClick={() => void run(null)}
            >
              Collect media
            </Button>
          </div>
        ) : null
      ) : (
        <div className="video-ingest-row">
          <span className="video-ingest-meta">{planLine(shownPlan)}</span>
          {shownPlan.would_collect > 0 ? (
            <Button
              variant="primary"
              disabledReason={disabledReason}
              onClick={() => void run(shownPlan)}
            >
              Copy into project
            </Button>
          ) : null}
          <Button
            disabledReason={working ? BUSY_REASON : undefined}
            onClick={() => setPlan(null)}
          >
            {shownPlan.would_collect > 0 ? "Cancel" : "Close"}
          </Button>
        </div>
      )}
      <p className="video-ingest-meta" role="status">
        {message}
      </p>
      <InlineError message={error} />
    </div>
  );
}
