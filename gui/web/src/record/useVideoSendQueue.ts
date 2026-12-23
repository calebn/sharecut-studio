import {
  useCallback,
  useEffect,
  useInsertionEffect,
  useRef,
  useState,
} from "react";
import type {
  SealedSegmentDescriptor,
  VideoWriterSink,
} from "./keeper/videoKeeperRuntime";
import {
  createSegmentSource,
  type SegmentOutcomeRecord,
} from "./keeper/videoKeeperWriterHelpers";
import { resumeVideoSegments } from "./keeper/videoSegmentResume";
import {
  createVideoSendQueue,
  type SendEntry,
  type VideoSendQueue,
  videoSendKey,
} from "./keeper/videoSendQueue";
import type { VideoUploadPacer } from "./keeper/videoUploadPacer";
import type { GuestVideoUploader } from "./upload/videoSegmentUpload";
import type { VideoSendView } from "./videoSendStatus";

const RECHECK_MS = 60_000;
const NO_ENTRIES: readonly SendEntry[] = [];

export type TrackedSegments = {
  opened(segmentIndex: number): void;
  stopped(): void;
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
    const queue = queueRef.current;
    queueRef.current = null;
    queue?.reset();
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
    try {
      if (scansDisk) {
        const root = opfsRoot ?? (await navigator.storage.getDirectory());
        if (signal.aborted) return;
        await resumeVideoSegments({
          root,
          sessionId: session,
          participantId: person,
          queue,
          locks: navigator.locks ?? null,
          signal,
        });
      }
    } finally {
      if (!signal.aborted) setScannedScope(scope);
    }
  }, [ensureQueue]);

  const reconcile = useCallback(async () => {
    const { signal } = abortRef.current;
    const queue = queueRef.current;
    const { uploader, ready: canCheck } = latest.current;
    if (!queue || !uploader || !canCheck) return;
    try {
      const before = queue.entries();
      const { segments } = await uploader.status(signal);
      if (!signal.aborted) await queue.reconcile(segments, before);
    } finally {
      if (!signal.aborted) setChecks((count) => count + 1);
    }
  }, []);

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
  const unlanded = entries.some(
    (entry) => entry.state === "sent" && !entry.landed,
  );
  useEffect(() => {
    if (!ready || !unlanded) return;
    const timer = setTimeout(() => chain(reconcile), RECHECK_MS);
    return () => clearTimeout(timer);
  }, [ready, unlanded, checks, chain, reconcile]);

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
        stopped: () => {
          if (!queue || queue !== queueRef.current) return;
          if (queue.runtimeStopped(keys) && latest.current.ready) chain(scan);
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

  const send: VideoSendView | null =
    enabled && params.uploader
      ? { entries, checking: scannedScope !== scopeKey }
      : null;

  return { send, signal, trackSegments, sealed, retry, reset };
}
