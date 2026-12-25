import {
  useCallback,
  useEffect,
  useInsertionEffect,
  useRef,
  useState,
} from "react";
import {
  listDeviceVideo,
  pageVideoCopy,
  type VideoCopiesSource,
  type VideoCopy,
  type VideoCopyList,
} from "./keeper/videoCopies";
import type {
  SealedSegmentDescriptor,
  VideoWriterSink,
} from "./keeper/videoKeeperRuntime";
import {
  createSegmentSource,
  openOpfsRoot,
  type SegmentOutcomeRecord,
} from "./keeper/videoKeeperWriterHelpers";
import { resumeVideoSegments } from "./keeper/videoSegmentResume";
import {
  createVideoSendQueue,
  offersCopy,
  type SendEntry,
  type VideoSendQueue,
  videoSendKey,
} from "./keeper/videoSendQueue";
import type { VideoUploadPacer } from "./keeper/videoUploadPacer";
import type {
  GuestVideoUploader,
  UploadSource,
} from "./upload/videoSegmentUpload";
import type { VideoSendView } from "./videoSendStatus";

const RECHECK_MS = 60_000;
const NO_ENTRIES: readonly SendEntry[] = [];

export type TrackedSegments = {
  opened(segmentIndex: number): void;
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
  const [scannedScope, setScannedScope] = useState<string | null>(null);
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
    setScannedScope(null);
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
      }));
    if (complete && !signal.aborted && round === scanRound.current) {
      setScannedScope(scope);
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
  const checking = scannedScope !== scopeKey;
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
    (takeIndex: number, durable: boolean): TrackedSegments => {
      const queue = ensureQueue();
      const keys = new Set<string>();
      return {
        opened: (segmentIndex) => {
          keys.add(videoSendKey(takeIndex, segmentIndex));
          queue?.opened(takeIndex, segmentIndex, durable);
        },
        stopped: (bytesUnsealed) => {
          if (!queue || queue !== queueRef.current) return;
          const onDisk = durable && latest.current.scansDisk;
          const left = queue.runtimeStopped(keys, bytesUnsealed && !onDisk);
          if (!left || !onDisk) return;
          if (bytesUnsealed) {
            scanRound.current += 1;
            setScannedScope(null);
          }
          if (latest.current.ready) chain(scan);
        },
      };
    },
    [ensureQueue, chain, scan],
  );

  const sealed = useCallback(
    (
      segment: SealedSegmentDescriptor,
      writer: VideoWriterSink,
      inFlightReads: Set<Promise<unknown>> | null,
      uploadSignal: AbortSignal,
      record: SegmentOutcomeRecord | null,
    ) => {
      if (uploadSignal.aborted) return;
      ensureQueue()?.add(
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
    },
    [ensureQueue],
  );

  const retry = useCallback(() => queueRef.current?.retry(), []);

  const pageCopies = useRef(new WeakMap<UploadSource, VideoCopy>());
  const loadCopies = useCallback(
    async (signal: AbortSignal): Promise<VideoCopyList> => {
      const {
        scansDisk,
        opfsRoot,
        sessionId: session,
        participantId: person,
      } = latest.current;
      const queue = queueRef.current;
      const all = queue?.entries() ?? [];
      const onDisk = new Set(
        all.filter((e) => e.durable && offersCopy(e)).map((e) => e.key),
      );
      const sent = new Set(
        all.filter((e) => e.state === "sent").map((e) => e.key),
      );
      const inPage = all.flatMap((e) => {
        const source = queue?.pageSource(e.key);
        if (!source) return [];
        const copy = pageCopies.current.get(source) ?? pageVideoCopy(source);
        pageCopies.current.set(source, copy);
        return [copy];
      });
      const root =
        scansDisk && onDisk.size > 0 ? await openOpfsRoot(opfsRoot) : null;
      if (!root || session === null || person === null) {
        return { copies: inPage, sent, complete: true };
      }
      const disk = await listDeviceVideo({
        root,
        sessionId: session,
        participantId: person,
        locks: navigator.locks ?? null,
        signal,
      });
      return {
        copies: [
          ...disk.copies.filter((copy) => onDisk.has(copy.key)),
          ...inPage,
        ],
        sent: new Set([...disk.sent, ...sent]),
        complete: disk.complete,
      };
    },
    [],
  );
  const copies: VideoCopiesSource = {
    version: entries
      .filter(offersCopy)
      .map((e) => e.key)
      .sort()
      .join(","),
    load: loadCopies,
  };

  const send: VideoSendView | null =
    enabled && params.uploader ? { entries, checking } : null;

  return { send, copies, signal, trackSegments, sealed, retry, reset };
}
