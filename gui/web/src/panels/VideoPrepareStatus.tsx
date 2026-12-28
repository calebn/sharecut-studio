import {
  type HTMLAttributes,
  type RefObject,
  useEffect,
  useLayoutEffect,
  useRef,
} from "react";
import type { VideoCameraPrepareResponse } from "../api";
import type { VideoPrepareModel } from "../hooks/useVideoPrepare";
import { useDawStore } from "../state/dawStore";
import { StatusRow, type StatusRowProps } from "../system/StatusRow";
import { Button, InlineError } from "../ui";
import { openStudioFor } from "../video/programShotActions";

/** Why the host stopped, and what helps, where it can tell. */
const STOPPED: Readonly<Record<string, { title: string; detail: string }>> = {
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

const NAMES_MOST = 3;
const list = new Intl.ListFormat("en", { type: "conjunction" });

/** Files that aren't where they were. Null where none is missing. */
function missingFiles(
  cameras: readonly VideoCameraPrepareResponse[],
): { title: string; detail: string } | null {
  const files = cameras.flatMap((row) => row.missing_file ?? []);
  if (files.length === 0) return null;
  const more = files.length - NAMES_MOST;
  const names = list.format(
    more > 0 ? [...files.slice(0, NAMES_MOST), `${more} more`] : files,
  );
  return files.length === 1
    ? {
        title: "Can't find a camera file",
        detail: `${names} isn't where it was. Connect its drive, then try again, or find it in Cameras.`,
      }
    : {
        title: `Can't find ${files.length} camera files`,
        detail: `${names} aren't where they were. Connect their drive, then try again, or find them in Cameras.`,
      };
}

const CACHE_FULL = "video_cache_full";
const DISK_LOW = "video_disk_low";
const KEPT_TITLE = "Video previews are kept around the playhead";
const KEPT_DETAIL =
  "The video cache is full, so elsewhere the video can look softer or be missing until you go there.";
const DISK_LOW_DETAIL =
  "The disk is almost full, so elsewhere the video can look softer or be missing.";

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
  const cacheFull = cameras.some((row) => row.error_code === CACHE_FULL);
  if (cameras.some((row) => row.state === "building")) {
    const diskLow = cameras.some((row) => row.error_code === DISK_LOW);
    return {
      state: "running",
      ...(cacheFull || diskLow
        ? {
            title: "Preparing video around the playhead",
            detail: `${ready}. ${diskLow ? DISK_LOW_DETAIL : KEPT_DETAIL}`,
          }
        : {
            title: "Preparing video",
            detail: ready,
            progress: done / total,
          }),
      action: {
        label: "Cancel",
        name: "Cancel preparing video",
        onAction: cancel,
      },
    };
  }
  const tryAgain = { label: "Try again", onAction: retry };
  const missing = missingFiles(cameras);
  if (missing) {
    return {
      state: "needs-you",
      title: missing.title,
      detail: `${ready}. ${missing.detail}`,
      action: {
        label: "Open Cameras",
        onAction: () =>
          openStudioFor({ tab: "cameras", shotId: null, cameraId: null }),
      },
      secondaryAction: tryAgain,
    };
  }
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
  if (
    cameras.some(
      (row) => row.state === "failed" && row.error_code !== CACHE_FULL,
    )
  ) {
    return {
      state: "failed",
      title: "Couldn't prepare some of the video",
      detail: ready,
      action: tryAgain,
    };
  }
  if (cacheFull && !cameras.some((row) => row.state === "cancelled")) {
    return {
      state: "done",
      title: KEPT_TITLE,
      detail: `${ready}. ${KEPT_DETAIL}`,
    };
  }
  return {
    state: "queued",
    title: "Video isn't prepared",
    detail: ready,
    action: { label: "Prepare video", onAction: retry },
  };
}

/** Where there is no room for all, the host goes on each time the playhead moves far, and
 * stops again for the same reason, which is news once. */
const SAID_ONCE: readonly (string | undefined)[] = [
  KEPT_TITLE,
  STOPPED[DISK_LOW]?.title,
];

/**
 * Speaks a build that stopped on its own while the user was watching it. *said* holds what
 * is not to be spoken again.
 */
function useStopAnnouncement(
  row: StatusRowProps | null,
  said: RefObject<Set<string>>,
): void {
  const wasRunning = useRef(false);
  const state = row?.state;
  const title = row?.title;
  useEffect(() => {
    const stopped = state === "failed" || state === "needs-you";
    if (
      wasRunning.current &&
      title &&
      (stopped || title === KEPT_TITLE) &&
      !said.current.has(title)
    ) {
      if (SAID_ONCE.includes(title)) said.current.add(title);
      useDawStore.getState().announceStatus(`${title}.`, {
        toast: false,
        ...(stopped && { tone: "error" }),
      });
    }
    wasRunning.current = state === "running";
  }, [state, title, said]);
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
      ?.querySelector<HTMLElement>(
        "button:not(:disabled, [aria-disabled='true'])",
      )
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
  const said = useRef(new Set<string>());
  const retry = () => {
    said.current.clear(); // They want to hear how this try ends.
    model.retry();
  };
  const row = model.error ? null : statusRow({ ...model, retry });
  const focusFallback = useFocusFallback();
  useStopAnnouncement(row, said);
  if (model.error) {
    return (
      <div className="video-monitor-actions" {...focusFallback}>
        <InlineError message={model.error} />
        <Button onClick={retry}>Try again</Button>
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
