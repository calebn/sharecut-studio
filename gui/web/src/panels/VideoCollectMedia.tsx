import { useCallback, useEffect, useRef, useState } from "react";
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

/** Camera files the project only points at (storage mode `reference`). */
function countKeptInPlace(cameras: readonly VideoCameraResponse[]): number {
  return cameras.reduce(
    (sum, cam) =>
      sum + cam.media.filter((m) => m.storage_mode === "reference").length,
    0,
  );
}

function resultLine(result: VideoCollectResponse): string {
  const parts: string[] = [];
  if (result.collected > 0) {
    parts.push(
      `Copied ${filesLabel(result.collected)} (${formatBytes(result.bytes_copied)}) into the project.`,
    );
  }
  if (result.offline > 0) {
    parts.push(
      `${filesLabel(result.offline)} offline: relink, then collect again.`,
    );
  }
  const other = result.failures - result.offline;
  if (other > 0) {
    parts.push(`${filesLabel(other)} not copied.`);
  }
  return parts.join(" ") || "Every file is already inside the project.";
}

type Props = {
  readonly projectPath: string;
  readonly cameras: readonly VideoCameraResponse[];
  readonly busy: boolean;
  /** Reload the cameras after files were copied. */
  readonly onCollected: () => Promise<void>;
};

/**
 * Collect media (#6033): copy camera files kept in place into the project so it
 * moves as one folder. The first press only plans the copy and shows what it
 * would take; nothing is written until the host confirms.
 */
export function VideoCollectMedia({
  projectPath,
  cameras,
  busy,
  onCollected,
}: Props) {
  const kept = countKeptInPlace(cameras);
  const [plan, setPlan] = useState<VideoCollectResponse | null>(null);
  const [result, setResult] = useState<VideoCollectResponse | null>(null);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  // The parent keys this component on the project, so a new project starts clean.
  useEffect(() => () => abortRef.current?.abort(), []);

  const run = useCallback(
    async (apply: boolean) => {
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      setWorking(true);
      setError(null);
      try {
        const body = await collectVideoMedia({
          projectPath,
          apply,
          signal: controller.signal,
        });
        if (controller.signal.aborted) return;
        if (apply) {
          setPlan(null);
          setResult(body);
          await onCollected();
        } else {
          setResult(null);
          setPlan(body);
        }
      } catch (failure) {
        if (!controller.signal.aborted) {
          setError(errorMessage(failure, COLLECT_FAILED));
        }
      } finally {
        if (abortRef.current === controller) {
          abortRef.current = null;
          setWorking(false);
        }
      }
    },
    [onCollected, projectPath],
  );

  if (kept === 0 && plan === null && result === null && error === null) {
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
      {plan === null ? (
        <div className="video-ingest-row">
          <span className="video-ingest-meta">
            {kept > 0
              ? `${filesLabel(kept)} kept outside the project folder.`
              : "Every camera file is inside the project folder."}
          </span>
          {kept > 0 ? (
            <Button
              disabledReason={disabledReason}
              onClick={() => void run(false)}
            >
              Collect media
            </Button>
          ) : null}
        </div>
      ) : plan.would_collect > 0 ? (
        <div className="video-ingest-row">
          <span className="video-ingest-meta">
            {`Copy ${filesLabel(plan.would_collect)} (${formatBytes(plan.bytes_to_copy)}) into the project? Originals stay where they are.`}
          </span>
          <Button
            variant="primary"
            disabledReason={disabledReason}
            onClick={() => void run(true)}
          >
            Copy into project
          </Button>
          <Button
            disabledReason={working ? BUSY_REASON : undefined}
            onClick={() => setPlan(null)}
          >
            Cancel
          </Button>
        </div>
      ) : (
        <div className="video-ingest-row">
          <span className="video-ingest-meta" role="status">
            {resultLine(plan)}
          </span>
          <Button onClick={() => setPlan(null)}>Close</Button>
        </div>
      )}
      {result !== null ? (
        <p className="video-ingest-meta" role="status">
          {resultLine(result)}
        </p>
      ) : null}
      <InlineError message={error} />
    </div>
  );
}
