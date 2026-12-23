import { isTauri } from "@tauri-apps/api/core";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { dropInboxFile, fetchInboxFile } from "../../api";
import {
  drainOpenBundleQueue,
  finishOpenBundle,
  OPEN_BUNDLE_EVENT,
  type OpenBundleItem,
  waitingOpenBundles,
} from "../../desktop/openBundleQueue";
import { desktopCloseGuardArmed } from "../../desktop/useDesktopCloseGuard";
import type { KitLibraryState } from "../../kits/useKitLibrary";
import { announceLibraryChanged } from "../../segments/libraryChanged";
import type { SegmentLibraryState } from "../../segments/useSegmentLibrary";
import { useDawStore } from "../../state/dawStore";
import { ApiError } from "../../utils/apiError";
import { useBundleImport } from "./BundleImportContext";
import { BundleImportHost } from "./BundleImportHost";
import {
  OPEN_FILE_FAILED,
  OPEN_FILE_GONE,
  OPEN_FILE_TOO_LARGE,
} from "./bundleCopy";
import { openImportBusy, useOpenImportBusy } from "./openImportSignal";

/** A received file becomes one in-memory Blob; larger than this is refused rather than risking the WebView. */
export const MAX_RECEIVED_BYTES = 256 * 1024 * 1024;

export const FINISH_THE_TAKE = "Finish the take, then your file will open.";

const RETRY_MS = 1000;

/** A read that has not finished by now is a failure, so one hung request cannot block every later file. */
export const FETCH_TIMEOUT_MS = 120_000;

function refuse(message: string): void {
  useDawStore.getState().announceStatus(message, { tone: "error" });
}

/** The library lists on screen own their rows; this host only tells them to read again. */
const SEGMENTS: SegmentLibraryState = {
  rows: null,
  error: null,
  highlightId: null,
  reload: () => announceLibraryChanged(),
  reveal: (id) => announceLibraryChanged(id),
  remove: async () => null,
};
const KITS: KitLibraryState = {
  rows: null,
  error: null,
  highlightId: null,
  reload: () => announceLibraryChanged(),
  reveal: () => announceLibraryChanged(),
};

function dropQuietly(id: string): void {
  void dropInboxFile(id).catch(() => {});
}

function holdActive(): boolean {
  return openImportBusy() || desktopCloseGuardArmed();
}

function shouldDropAfterFailure(failure: unknown): boolean {
  if (!(failure instanceof ApiError) || !failure.status) return false;
  return (
    failure.status >= 400 &&
    failure.status < 500 &&
    failure.status !== 404 &&
    failure.status !== 408 &&
    failure.status !== 429
  );
}

/**
 * Reads one received file and drops the inbox copy once any hold clears and the file is handed
 * off. The holds are checked again after the read, which can take a while; a file that meets
 * one stays in `pending` (keeping its inbox copy) and is reported as not done, so the feeder
 * offers it again when the hold clears.
 */
async function receive(
  item: OpenBundleItem,
  choose: (file: File) => void,
  pending: Map<string, File>,
  signal: AbortSignal,
): Promise<boolean> {
  if (item.size > MAX_RECEIVED_BYTES) {
    refuse(OPEN_FILE_TOO_LARGE);
    dropQuietly(item.id);
    return true;
  }
  let file = pending.get(item.id);
  if (!file) {
    const limited = new AbortController();
    const forward = () => limited.abort();
    signal.addEventListener("abort", forward);
    const timer = window.setTimeout(forward, FETCH_TIMEOUT_MS);
    try {
      file = await fetchInboxFile(item.id, item.name, limited.signal);
    } catch (failure) {
      if (signal.aborted) return false;
      const gone = failure instanceof ApiError && failure.status === 404;
      refuse(gone ? OPEN_FILE_GONE : OPEN_FILE_FAILED);
      if (shouldDropAfterFailure(failure)) dropQuietly(item.id);
      return true;
    } finally {
      window.clearTimeout(timer);
      signal.removeEventListener("abort", forward);
    }
    if (signal.aborted) return false;
    pending.set(item.id, file);
  }
  if (holdActive()) return false;
  pending.delete(item.id);
  dropQuietly(item.id);
  try {
    choose(file);
  } catch {
    refuse(OPEN_FILE_FAILED);
  }
  return true;
}

function Feeder({
  items,
  onTaken,
}: {
  items: readonly OpenBundleItem[];
  onTaken: (id: string) => void;
}) {
  const bundle = useBundleImport();
  const busy = useOpenImportBusy();
  const working = useRef(false);
  const told = useRef<string | null>(null);
  const pending = useRef(new Map<string, File>());
  const inflight = useRef<AbortController | null>(null);
  const [tick, setTick] = useState(0);
  const head = items[0];

  useEffect(() => {
    const held = pending.current;
    return () => {
      inflight.current?.abort();
      inflight.current = null;
      working.current = false;
      held.clear();
    };
  }, []);

  useEffect(() => {
    if (!head || !bundle || working.current || openImportBusy()) return;
    if (desktopCloseGuardArmed()) {
      if (told.current !== head.id) {
        told.current = head.id;
        useDawStore.getState().announceStatus(FINISH_THE_TAKE);
      }
      const timer = window.setTimeout(() => setTick((n) => n + 1), RETRY_MS);
      return () => window.clearTimeout(timer);
    }
    working.current = true;
    const controller = new AbortController();
    inflight.current = controller;
    void receive(head, bundle.choose, pending.current, controller.signal).then(
      (done) => {
        // A file handed over just before an unmount must not be offered to the next mount.
        if (done) finishOpenBundle(head.id);
        if (controller.signal.aborted) return;
        working.current = false;
        if (done) onTaken(head.id);
        else setTick((n) => n + 1);
      },
    );
  }, [head, bundle, busy, tick, onTaken]);

  return null;
}

/** Files this page took but had not finished survive an unmount, so a remount picks them up again. */
function ReceivedBundles() {
  const [items, setItems] =
    useState<readonly OpenBundleItem[]>(waitingOpenBundles);

  useEffect(() => {
    const drain = () => {
      if (drainOpenBundleQueue().length > 0) setItems(waitingOpenBundles());
    };
    drain();
    window.addEventListener(OPEN_BUNDLE_EVENT, drain);
    return () => window.removeEventListener(OPEN_BUNDLE_EVENT, drain);
  }, []);

  const onTaken = useCallback((id: string) => {
    finishOpenBundle(id);
    setItems(waitingOpenBundles());
  }, []);
  const feeder = useMemo(
    () => <Feeder items={items} onTaken={onTaken} />,
    [items, onTaken],
  );

  return (
    <BundleImportHost segments={SEGMENTS} kits={KITS} listening={false}>
      {feeder}
    </BundleImportHost>
  );
}

/**
 * Stages the segment or kit file the iOS app received from the share sheet: the sheet opens
 * over whatever screen is showing, one file at a time, and never navigates. The file waits
 * while another import sheet is open or a take is armed. Not for a guest, nor outside the app.
 */
export function OpenBundleHost() {
  const hosted = useDawStore((s) => s.guestMode === null);
  if (!hosted || !isTauri()) return null;
  return <ReceivedBundles />;
}
