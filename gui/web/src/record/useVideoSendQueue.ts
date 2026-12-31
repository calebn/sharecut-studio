import {
  useCallback,
  useEffect,
  useInsertionEffect,
  useRef,
  useState,
} from "react";
import { raceTimeout } from "../utils/raceTimeout";
import {
  audioReserveHeld,
  audioReservePath,
  rebuildAudioReserve,
} from "./keeper/audioReserve";
import {
  listDeviceVideo,
  type VideoCopiesSource,
  type VideoCopyList,
} from "./keeper/videoCopies";
import type {
  DurableSegmentProgress,
  OpenedSegment,
  SealedSegmentDescriptor,
  VideoWriterSink,
} from "./keeper/videoKeeperRuntime";
import {
  createOpenSegmentSource,
  createSegmentSource,
  type OpenSegmentSourceController,
  openOpfsRoot,
  type SegmentOutcomeRecord,
} from "./keeper/videoKeeperWriterHelpers";
import {
  type AskedForSec,
  resumeVideoSegments,
} from "./keeper/videoSegmentResume";
import {
  createVideoSendQueue,
  offersCopy,
  type SendEntry,
  type VideoSendQueue,
  videoSendKey,
} from "./keeper/videoSendQueue";
import type { VideoUploadPacer } from "./keeper/videoUploadPacer";
import type { GuestVideoUploader } from "./upload/videoSegmentUpload";
import type { VideoSendView } from "./videoSendStatus";

const RECHECK_MS = 60_000;
/** A write waits for the host's answer, while the camera's next pictures wait in memory. */
const ROOM_ASK_MS = 15_000;
/** A part is far more than audio has written since, unless something else is filling the disk. */
const REBUILD_FREES_AT_MOST = 3;
const NO_ENTRIES: readonly SendEntry[] = [];

export type TrackedSegments = {
  opened(segment: OpenedSegment): void;
  durable(progress: DurableSegmentProgress): void;
  sealed(
    segment: SealedSegmentDescriptor,
    record: SegmentOutcomeRecord | null,
  ): void;
  stopped(bytesUnsealed: boolean): void;
};

export function useVideoSendQueue(params: {
  readonly enabled: boolean;
  readonly uploader: GuestVideoUploader;
  readonly ensurePacer: () => VideoUploadPacer | null;
  readonly scopeKey: string;
  readonly sessionId: string | null;
  readonly participantId: string | null;
  readonly opfsRoot: FileSystemDirectoryHandle | undefined;
  readonly scansDisk: boolean;
  readonly roomStopped: boolean;
  readonly askedForSec: AskedForSec | undefined;
}) {
  const { enabled, scopeKey, roomStopped, participantId, sessionId } = params;
  const wakeKey = params.uploader?.wakeKey ?? null;
  const ready =
    enabled &&
    wakeKey !== null &&
    sessionId !== null &&
    participantId !== null &&
    participantId !== "local";

  const latest = useRef({ ...params, ready });
  useInsertionEffect(() => {
    latest.current = { ...params, ready };
  });

  const [store, setStore] = useState({ scopeKey, entries: NO_ENTRIES });
  const [scanned, setScanned] = useState<{
    readonly scope: string;
    readonly readDisk: boolean;
  } | null>(null);
  const [checks, setChecks] = useState(0);
  const queueRef = useRef<VideoSendQueue | null>(null);
  const abortRef = useRef(new AbortController());
  const chainRef = useRef<Promise<void>>(Promise.resolve());
  const scanRound = useRef(0);
  const reclaimRef = useRef<Promise<void>>(Promise.resolve());

  const chain = useCallback((work: () => Promise<void>) => {
    chainRef.current = chainRef.current.then(work).catch(() => undefined);
  }, []);

  const ensureQueue = useCallback((): VideoSendQueue | null => {
    if (!latest.current.uploader) return null;
    if (queueRef.current) return queueRef.current;
    const queue: VideoSendQueue = createVideoSendQueue({
      pacer: () => latest.current.ensurePacer(),
      uploader: () => latest.current.uploader,
      onChange: () => {
        if (queueRef.current !== queue) return;
        setStore({
          scopeKey: latest.current.scopeKey,
          entries: queue.entries(),
        });
      },
    });
    queueRef.current = queue;
    return queue;
  }, []);

  const reset = useCallback(() => {
    abortRef.current.abort();
    abortRef.current = new AbortController();
    chainRef.current = Promise.resolve();
    reclaimRef.current = Promise.resolve();
    const queue = queueRef.current;
    queueRef.current = null;
    if (queue) {
      queue.reset();
      setStore({ scopeKey: latest.current.scopeKey, entries: NO_ENTRIES });
    }
    setScanned(null);
  }, []);

  const scan = useCallback(async () => {
    const { signal } = abortRef.current;
    const {
      scansDisk,
      opfsRoot,
      scopeKey: scope,
      sessionId: session,
      participantId: person,
    } = latest.current;
    const queue = ensureQueue();
    if (!queue || session === null || person === null) return;
    const round = scanRound.current;
    const root = scansDisk ? await openOpfsRoot(opfsRoot) : null;
    if (signal.aborted) return;
    const complete =
      !root ||
      (await resumeVideoSegments({
        root,
        sessionId: session,
        participantId: person,
        queue,
        locks: navigator.locks ?? null,
        signal,
        askedForSec: latest.current.askedForSec,
      }));
    if (complete && !signal.aborted && round === scanRound.current) {
      setScanned({ scope, readDisk: root !== null });
    }
  }, [ensureQueue]);

  const runReclaim = useCallback(() => {
    const run = async () => {
      const queue = queueRef.current;
      const { signal } = abortRef.current;
      if (!queue) return;
      const mayRun = () => latest.current.roomStopped;
      const rows = async () => {
        const { uploader } = latest.current;
        if (!uploader) throw new Error("no video uploader");
        return (await uploader.status(signal)).segments;
      };
      for (const { key } of queue.reclaimable()) {
        if (signal.aborted || !mayRun()) return;
        await queue.reclaim(key, { rows, mayRun, signal });
      }
    };
    reclaimRef.current = reclaimRef.current.then(run).catch(() => undefined);
  }, []);

  /**
   * For a video write that found no room: frees one copy that the host holds.
   * Where audio took the room that was kept for it, no video is written until
   * that room is kept again. It is written again first; a copy is freed only
   * where that finds no room, one at a time.
   */
  const makeRoom = useCallback((): Promise<boolean> => {
    const { signal } = abortRef.current;
    const free = async (): Promise<boolean> => {
      const queue = queueRef.current;
      const { uploader, ready: canCheck } = latest.current;
      if (!queue || signal.aborted) return false;
      // Only the host can say what is safe to free. Audio's room needs no host.
      const freeOne = async () => {
        if (!uploader || !canCheck) return false;
        const rows = async () => {
          const answer = await raceTimeout(
            uploader.status(signal),
            ROOM_ASK_MS,
            () => null,
          );
          if (!answer) throw new Error("The host did not answer in time");
          return answer.segments;
        };
        return queue.freeOldest({ rows, signal });
      };
      if (await audioReserveHeld()) return freeOne();
      for (let freed = 0; ; freed += 1) {
        const room = await rebuildAudioReserve();
        if (room === "kept") return true;
        if (
          room !== "no_room" ||
          freed === REBUILD_FREES_AT_MOST ||
          // The camera went off meanwhile: no copy goes for nothing.
          audioReservePath() === undefined ||
          !(await freeOne())
        ) {
          return false;
        }
      }
    };
    const turn = reclaimRef.current.then(free).catch(() => false);
    reclaimRef.current = turn.then(() => undefined);
    return turn;
  }, []);

  const reconcile = useCallback(async () => {
    const { signal } = abortRef.current;
    const queue = queueRef.current;
    const { uploader, ready: canCheck } = latest.current;
    if (!queue || !uploader || !canCheck) return;
    try {
      const before = queue.entries();
      const { segments } = await uploader.status(signal);
      if (!signal.aborted) await queue.reconcile(segments, before);
      if (!signal.aborted) runReclaim();
    } finally {
      if (!signal.aborted) setChecks((count) => count + 1);
    }
  }, [runReclaim]);

  const previousScope = useRef(scopeKey);
  useEffect(() => {
    if (previousScope.current === scopeKey) return;
    previousScope.current = scopeKey;
    if (enabled) reset();
  }, [enabled, scopeKey, reset]);

  useEffect(() => {
    if (!ready) return;
    ensureQueue()?.retry();
    chain(scan);
    chain(reconcile);
  }, [ready, wakeKey, scopeKey, ensureQueue, chain, scan, reconcile]);

  const wasStopped = useRef(roomStopped);
  useEffect(() => {
    if (roomStopped && !wasStopped.current) chain(reconcile);
    wasStopped.current = roomStopped;
  }, [roomStopped, chain, reconcile]);

  const entries = store.scopeKey === scopeKey ? store.entries : NO_ENTRIES;
  const unsettled = entries.some(
    (entry) =>
      entry.state === "sent" &&
      (!entry.landed ||
        (roomStopped && (!entry.kept || entry.device === "held"))),
  );
  const checking = scanned?.scope !== scopeKey;
  useEffect(() => {
    if (!ready || !(unsettled || checking)) return;
    const timer = setTimeout(() => {
      if (checking) chain(scan);
      chain(reconcile);
    }, RECHECK_MS);
    return () => clearTimeout(timer);
  }, [ready, unsettled, checking, checks, chain, scan, reconcile]);

  const signal = useCallback(() => abortRef.current.signal, []);

  const trackSegments = useCallback(
    (
      takeIndex: number,
      writer: VideoWriterSink,
      inFlightReads: Set<Promise<unknown>> | null,
      uploadSignal: AbortSignal,
    ): TrackedSegments => {
      const queue = ensureQueue();
      const durable = writer.durable !== false;
      const keys = new Set<string>();
      const openSources = new Map<number, OpenSegmentSourceController>();
      return {
        opened: (segment) => {
          const key = videoSendKey(takeIndex, segment.segmentIndex);
          keys.add(key);
          if (!queue || queue !== queueRef.current || uploadSignal.aborted) {
            return;
          }
          let controller = openSources.get(segment.segmentIndex);
          if (controller) {
            controller.updateOpened(segment);
          } else {
            controller = createOpenSegmentSource({
              takeIndex,
              opened: segment,
              writer,
              inFlightReads,
              signal: uploadSignal,
            });
            openSources.set(segment.segmentIndex, controller);
          }
          queue.opened(takeIndex, segment.segmentIndex, durable, {
            source: controller.source,
            record: null,
            signal: uploadSignal,
            inFlightReads,
          });
        },
        durable: (progress) => {
          if (!queue || queue !== queueRef.current || uploadSignal.aborted) {
            return;
          }
          openSources.get(progress.segmentIndex)?.updateDurable(progress);
          queue.durable(
            progress.takeIndex,
            progress.segmentIndex,
            progress.durableLenBytes,
            progress.durableDurationSec,
          );
        },
        sealed: (segment, record) => {
          if (!queue || queue !== queueRef.current || uploadSignal.aborted) {
            return;
          }
          const controller = openSources.get(segment.segmentIndex);
          openSources.delete(segment.segmentIndex);
          if (controller) {
            controller.seal(segment);
            queue.add(controller.source, record, uploadSignal, inFlightReads);
          } else {
            queue.add(
              createSegmentSource({
                segment,
                writer,
                inFlightReads,
                signal: uploadSignal,
              }),
              record,
              uploadSignal,
              inFlightReads,
            );
          }
        },
        stopped: (bytesUnsealed) => {
          openSources.clear();
          if (!queue || queue !== queueRef.current) return;
          const onDisk = durable && latest.current.scansDisk;
          const left = queue.runtimeStopped(keys, bytesUnsealed && !onDisk);
          if (!left || !onDisk) return;
          if (bytesUnsealed) {
            scanRound.current += 1;
            setScanned(null);
          }
          if (latest.current.ready) chain(scan);
        },
      };
    },
    [ensureQueue, chain, scan],
  );

  const retry = useCallback(() => queueRef.current?.retry(), []);

  const loadCopies = useCallback(
    async (signal: AbortSignal): Promise<VideoCopyList> => {
      const {
        scansDisk,
        opfsRoot,
        sessionId: session,
        participantId: person,
      } = latest.current;
      const all = queueRef.current?.entries() ?? [];
      const onDisk = new Set(
        all.filter((e) => e.durable && offersCopy(e)).map((e) => e.key),
      );
      const sent = new Set(
        all
          .filter((e) => e.state === "sent" && !offersCopy(e))
          .map((e) => e.key),
      );
      if (
        !scansDisk ||
        onDisk.size === 0 ||
        session === null ||
        person === null
      ) {
        return { copies: [], sent, complete: true };
      }
      const root = await openOpfsRoot(opfsRoot);
      if (!root) return { copies: [], sent, complete: false };
      const disk = await listDeviceVideo({
        root,
        sessionId: session,
        participantId: person,
        locks: navigator.locks ?? null,
        signal,
      });
      return {
        copies: disk.copies.filter((copy) => onDisk.has(copy.key)),
        sent: new Set([...disk.sent, ...sent]),
        complete: disk.complete,
      };
    },
    [],
  );
  const copies: VideoCopiesSource = {
    version: entries
      .filter((e) => e.durable && offersCopy(e))
      .map((e) => (e.state === "sent" ? `${e.key}:unplaced` : e.key))
      .sort()
      .join(","),
    load: loadCopies,
  };

  const send: VideoSendView | null =
    enabled && params.uploader
      ? { entries, checking, readDisk: !checking && scanned.readDisk }
      : null;

  return { send, copies, signal, trackSegments, retry, reset, makeRoom };
}
