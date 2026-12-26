import { type HTMLAttributes, useEffect, useLayoutEffect, useRef } from "react";
import type { VideoCameraPrepareResponse } from "../api";
import type { VideoPrepareModel } from "../hooks/useVideoPrepare";
import { useDawStore } from "../state/dawStore";
import { StatusRow, type StatusRowProps } from "../system/StatusRow";
import { Button, InlineError } from "../ui";

/** Why the host stopped, and what helps, where it can tell. */
const STOPPED: Readonly<Record<string, { title: string; detail: string }>> = {
  video_cache_full: {
    title: "Video previews have used all their disk space",
    detail: "Video plays where a preview is ready.",
  },
  video_disk_low: {
    title: "The disk is too full to prepare more video",
    detail: "Free up space on it, then try again.",
  },
  source_released: {
    title: "A camera file is only in your bucket",
    detail: "Get originals back in Storage to prepare its video.",
  },
  video_file_changed: {
    title: "A camera file changed since it was imported",
    detail:
      "Press Use changed file in Cameras if it is the same recording, or find the original there.",
  },
};

function sum(
  cameras: readonly VideoCameraPrepareResponse[],
  field: "done" | "total",
): number {
  return cameras.reduce((total, row) => total + row[field], 0);
}

function statusRow({
  cameras,
  retry,
  cancel,
}: VideoPrepareModel): StatusRowProps | null {
  const done = sum(cameras, "done");
  const total = sum(cameras, "total");
  if (done >= total) return null;
  const ready = `${done} of ${total} previews ready`;
  if (cameras.some((row) => row.state === "building")) {
    return {
      state: "running",
      title: "Preparing video",
      detail: ready,
      progress: done / total,
      action: {
        label: "Cancel",
        name: "Cancel preparing video",
        onAction: cancel,
      },
    };
  }
  const tryAgain = { label: "Try again", onAction: retry };
  const stopped = cameras
    .map((row) => STOPPED[row.error_code ?? ""])
    .find((copy) => copy !== undefined);
  if (stopped) {
    const inBucket = stopped === STOPPED.source_released;
    return {
      state: "needs-you",
      title: stopped.title,
      detail: `${ready}. ${stopped.detail}`,
      action: inBucket
        ? {
            label: "Open Storage",
            onAction: () => useDawStore.getState().setStorageSheetOpen(true),
          }
        : tryAgain,
    };
  }
  if (cameras.some((row) => row.state === "failed")) {
    return {
      state: "failed",
      title: "Couldn't prepare some of the video",
      detail: ready,
      action: tryAgain,
    };
  }
  return {
    state: "queued",
    title: "Video isn't prepared",
    detail: ready,
    action: { label: "Prepare video", onAction: retry },
  };
}

/** Speaks a build that stopped on its own while the user was watching it. */
function useStopAnnouncement(row: StatusRowProps | null): void {
  const wasRunning = useRef(false);
  const state = row?.state;
  const title = row?.title;
  useEffect(() => {
    if (wasRunning.current && (state === "failed" || state === "needs-you")) {
      useDawStore
        .getState()
        .announceStatus(`${title}.`, { tone: "error", toast: false });
    }
    wasRunning.current = state === "running";
  }, [state, title]);
}

/** Moves focus to the surface's first button when the focused one goes away. */
function useFocusFallback(): Pick<
  HTMLAttributes<HTMLElement>,
  "onFocus" | "onBlur"
> {
  const held = useRef<{
    button: HTMLElement;
    surface: HTMLElement | null;
  } | null>(null);
  useLayoutEffect(() => {
    if (!held.current || held.current.button.isConnected) return;
    const { surface } = held.current;
    held.current = null;
    surface
      ?.querySelector<HTMLElement>("button:not(:disabled)")
      ?.focus({ preventScroll: true });
  });
  return {
    onFocus: ({ target }) => {
      held.current = {
        button: target,
        surface: target.closest("section, main"),
      };
    },
    // React sends no blur for an element it removes. A window that loses focus sends
    // one too, but keeps the button as its active element.
    onBlur: ({ target }) => {
      if (target.ownerDocument.activeElement !== target) held.current = null;
    },
  };
}

/**
 * The one line about building video previews: progress with Cancel while it
 * runs, what to do when it stopped, and nothing once every preview is there.
 */
export function VideoPrepareStatus({
  model,
}: {
  readonly model: VideoPrepareModel;
}) {
  const row = model.error ? null : statusRow(model);
  const focusFallback = useFocusFallback();
  useStopAnnouncement(row);
  if (model.error) {
    return (
      <div className="video-monitor-actions" {...focusFallback}>
        <InlineError message={model.error} />
        <Button onClick={model.retry}>Try again</Button>
      </div>
    );
  }
  if (!row) return null;
  return (
    <div {...focusFallback}>
      <StatusRow {...row} density="inline" />
    </div>
  );
}
