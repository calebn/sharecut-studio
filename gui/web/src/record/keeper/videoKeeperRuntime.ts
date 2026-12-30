/**
 * Injectable browser video keeper runtime controller (`VID-13` Slice 3, `#6040`).
 *
 * Composes the pure keeper modules behind one controller. Every effect (clock,
 * probe, writer, wake lock, storage persist, digest, pacer) arrives through
 * `deps`; this file touches no browser global.
 */

import { MAX_START_DELAY_SEC, VIDEO_NOT_SAVED } from "./browserVideoCapture";
import { concatBytes } from "./fmp4";
import * as Ladder from "./pressureLadder";
import { isOutOfRoom } from "./syncWriterProtocol";
import * as Capabilities from "./videoCapabilities";
import * as Journal from "./videoKeeperJournal";
import type { SegmentRotationReason } from "./videoSegmentPolicy";
import type { UploadTaskHandle, VideoUploadPacer } from "./videoUploadPacer";

const SHA256_HEX = /^[0-9a-f]{64}$/;
const noop = () => undefined;
const MAX_INT = Number.MAX_SAFE_INTEGER;
const VIDEO_NO_ROOM =
  "Stopped video to protect your audio recording, because this device is almost out of space. Free some space before the next take to record video again.";

export type OpenedSegment = {
  readonly segmentIndex: number;
  readonly startSec: number;
  /** Where the room's clock was when the recorder began; pauses are measured from it. */
  readonly clockSec: number;
  /** How long the recorder had run by then: more than 0 for a segment cut from an earlier one. */
  readonly atSec: number;
  readonly rung: Journal.ActiveVideoRungId;
};

export type VideoWriterSink = {
  readonly durable?: boolean;
  readonly open: (
    segmentIndex: number,
    codec: string,
  ) => Promise<number | void>;
  readonly append: (
    segmentIndex: number,
    data: Uint8Array,
  ) => Promise<void> | void;
  /** Resolves only once every appended byte of the segment is on disk. */
  readonly flush: (segmentIndex: number) => Promise<void>;
  readonly read: (
    segmentIndex: number,
    startBytes: number,
    endBytes: number,
  ) => Promise<Uint8Array>;
  /** Cuts a flushed segment back to its first bytes. */
  readonly truncate?: (segmentIndex: number, bytes: number) => Promise<void>;
  /** Lets go of the segment's file until the next append. */
  readonly close?: (segmentIndex: number) => Promise<void>;
  /** The SHA-256 of the segment's first durable bytes. */
  readonly digest?: (
    segmentIndex: number,
    durableLenBytes: number,
  ) => Promise<string>;
  /**
   * Tells where on the take's clock the segment that `open` made starts, right
   * before its first bytes: only the first picture says when recording began.
   */
  readonly opened?: (takeIndex: number, segment: OpenedSegment) => void;
  /**
   * Ends a segment, also an empty one, at `bytes`, which can be fewer than it was
   * given. A writer that has this takes the video where it stays, so it isn't read
   * back for a digest to upload it with.
   */
  readonly finish?: (segmentIndex: number, bytes: number) => void;
};

export type WakeLockHandle = { readonly release: () => Promise<void> | void };

export type VideoKeeperProbe = Omit<
  Capabilities.KeeperEnvironmentInput,
  "mediaRecorderMp4MimeType"
> & {
  readonly mediaRecorderMp4MimeType?: string | null;
  readonly isMediaRecorderTypeSupported?: (mime: string) => boolean;
};

export type DurableSegmentProgress = {
  readonly takeIndex: number;
  readonly segmentIndex: number;
  readonly rung: Journal.ActiveVideoRungId;
  readonly segmentStartedSec: number;
  readonly durableLenBytes: number;
  readonly durableDurationSec: number;
};

export type SealedSegmentDescriptor = Journal.SealedSegmentRecord & {
  readonly takeIndex: number;
  readonly durationSec: number;
  readonly sha256: string;
};

export type KeeperNotice = {
  readonly code: string;
  readonly message: string;
};

export type VideoKeeperRuntimeDeps = {
  readonly cameraId: string;
  readonly takeIndex: number;
  readonly initialSegmentIndex?: number;
  readonly initialTotalDurableBytes?: number;
  /** How far this take's video already went down: it never goes up again in a take. */
  readonly load?: Ladder.VideoLoad | null;
  readonly rungInput: Omit<Capabilities.InitialRungInput, "capabilities">;
  readonly probeCapabilities: () => Promise<VideoKeeperProbe>;
  readonly nowMs: () => number;
  readonly audioClockSec?: () => number;
  readonly takeClockSec?: () => number;
  /**
   * How much the room asked for of a recording that began at `clockSec` of the
   * take's clock and is `lengthSec` long: less when this page heard late of a
   * pause, of Stop or that the person is not recorded any more.
   */
  readonly askedForSec?: (clockSec: number, lengthSec: number) => number;
  readonly writer: VideoWriterSink;
  readonly digestSha256: (
    segmentIndex: number,
    durableLenBytes: number,
  ) => Promise<string>;
  readonly requestWakeLock: () => Promise<WakeLockHandle>;
  readonly requestStoragePersist: () => Promise<boolean>;
  readonly pacer: VideoUploadPacer;
  readonly rotateSec?: number;
  /** Told once more when the first picture says that the segment starts later. */
  readonly onSegmentOpened?: (segment: OpenedSegment) => void;
  /** Told after pending fragments become durable (or shrink during a late-end cut). */
  readonly onSegmentDurable?: (segment: DurableSegmentProgress) => void;
  readonly onSegmentSealed?: (segment: SealedSegmentDescriptor) => void;
  readonly onStopped?: (bytesUnsealed: boolean) => void;
  readonly onNotice?: (notice: KeeperNotice) => void;
};

function fail(message: string): never {
  throw new RangeError(message);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function checkNumber(
  value: unknown,
  label: string,
  max: number,
  integer: boolean,
): number {
  const ok =
    typeof value === "number" &&
    value >= 0 &&
    value <= max &&
    (integer ? Number.isSafeInteger(value) : Number.isFinite(value));
  return ok ? value || 0 : fail(`${label} is out of range`);
}

function parseDeps(raw: unknown): VideoKeeperRuntimeDeps {
  if (!isRecord(raw)) return fail("deps must be an object");
  if (typeof raw.cameraId !== "string" || raw.cameraId.trim() === "") {
    fail("cameraId must be a non-empty string");
  }
  checkNumber(raw.takeIndex, "takeIndex", MAX_INT, true);
  if (raw.initialSegmentIndex !== undefined) {
    checkNumber(raw.initialSegmentIndex, "initialSegmentIndex", MAX_INT, true);
  }
  if (raw.initialTotalDurableBytes !== undefined) {
    checkNumber(
      raw.initialTotalDurableBytes,
      "initialTotalDurableBytes",
      MAX_INT,
      true,
    );
  }
  if (
    !isRecord(raw.rungInput) ||
    !isRecord(raw.pacer) ||
    !isRecord(raw.writer)
  ) {
    fail("rungInput, pacer and writer must be objects");
  }
  const fns = ["probeCapabilities", "nowMs", "digestSha256"];
  fns.push("requestWakeLock", "requestStoragePersist");
  for (const key of fns) {
    if (typeof raw[key] !== "function") fail(`${key} must be a function`);
  }
  return raw as VideoKeeperRuntimeDeps;
}

function parseDigest(value: unknown): string {
  return typeof value === "string" && SHA256_HEX.test(value)
    ? value
    : fail("sha256 must be 64 lowercase hex characters");
}

class VideoKeeperRuntimeImpl {
  private phase: "idle" | "recording" | "stopped" = "idle";
  private caps: Capabilities.VideoKeeperCapabilityReport | null = null;
  private journal: Journal.KeeperJournalState | null = null;
  private takeBaseSec = 0;
  private clockBaseSec = 0;
  /** What the camera took to its first picture, as far as `clockBaseSec` leaves it out. */
  private startDelaySec: number | null = null;
  /** The writer was told where the open segment starts. */
  private announced = false;
  private rung: Capabilities.VideoRungId | null = null;
  private load: Ladder.VideoLoad | null;
  private videoStopped = false;
  /** No video of this take is written from then on. */
  private outOfRoom = false;
  /** The journal's segment has a file that is not sealed yet. */
  private segmentOpen = false;
  private wake: WakeLockHandle | null = null;
  private persisted: boolean | null = null;
  private notices: KeeperNotice[] = [];
  private sealed: SealedSegmentDescriptor[] = [];
  private samples: readonly Journal.SyncLedgerSample[] = [];
  private lastLedgerPts: number | null = null;
  private tail: Promise<unknown> = Promise.resolve();

  private readonly deps: VideoKeeperRuntimeDeps;

  constructor(deps: VideoKeeperRuntimeDeps) {
    this.deps = deps;
    this.load = deps.load ?? null;
  }

  /** Runs async work one step at a time so a flush never races a rotation. */
  private serial<R>(fn: () => Promise<R>): Promise<R> {
    const run = this.tail.then(fn);
    this.tail = run.then(noop, noop);
    return run;
  }

  /** Says a failed file step in the guest's words, with the reason as its cause. */
  private async saving<T>(step: () => Promise<T> | T): Promise<T> {
    try {
      return await step();
    } catch (cause) {
      this.outOfRoom ||= isOutOfRoom(cause);
      throw new Error(this.outOfRoom ? VIDEO_NO_ROOM : VIDEO_NOT_SAVED, {
        cause,
      });
    }
  }

  private notify(code: string, message: string): void {
    const notice = { code, message };
    this.notices = [...this.notices, notice];
    this.deps.onNotice?.(notice);
  }

  status() {
    const j = this.journal;
    return {
      phase: this.phase,
      takeIndex: this.deps.takeIndex,
      tier: this.caps?.tier ?? null,
      rung: this.videoStopped ? "audio-only" : this.rung,
      load: this.load,
      reducedRecoveryBadge: this.caps?.badge === "Reduced recovery",
      videoStopped: this.videoStopped,
      segmentIndex: j?.segmentIndex ?? this.deps.initialSegmentIndex ?? 0,
      durableLenBytes: j?.durableLenBytes ?? 0,
      totalDurableBytes:
        (this.deps.initialTotalDurableBytes ?? 0) + (j?.totalDurableBytes ?? 0),
      pendingBytes: j?.pendingBytes ?? 0,
      pausedReason: this.deps.pacer.snapshot().videoPausedReason,
      wakeLockHeld: this.wake !== null,
      storagePersisted: this.persisted,
      notices:
        this.phase === "stopped"
          ? this.notices.filter((n) => n.code !== "wake_lock_unavailable")
          : this.notices,
    };
  }

  /** Whether the device had no room for this take's video. */
  stoppedForRoom(): boolean {
    return this.outOfRoom;
  }

  start() {
    return this.serial(() => this.startNow());
  }

  private async startNow() {
    if (this.phase !== "idle") throw new Error("Video keeper already started");
    const probe = await this.deps.probeCapabilities();
    const isSupported = probe.isMediaRecorderTypeSupported;
    const caps = Capabilities.detectVideoKeeperCapabilities({
      ...probe,
      mediaRecorderMp4MimeType:
        probe.mediaRecorderMp4MimeType ??
        (isSupported
          ? Capabilities.pickSupportedMediaRecorderMp4Mime(isSupported)
          : null),
    });
    if (caps.tier === "K1") fail("The browser keeper does not run native K1");
    const chosen = Capabilities.selectInitialVideoRung({
      ...this.deps.rungInput,
      capabilities: caps,
    }).rung.id;
    const rung = caps.tier === "K4" ? chosen : (this.load?.rung ?? chosen);
    this.caps = caps;
    this.rung = rung;
    this.phase = "recording";
    if (caps.tier === "K4" || rung === "audio-only") {
      this.videoStopped = true;
      const message = caps.k4Message ?? "Only audio is recording.";
      this.notify("audio_only_fallback", message);
      return this.status();
    }
    try {
      this.wake = await this.deps.requestWakeLock();
    } catch {
      const message = "Keep this screen awake while recording video.";
      this.notify("wake_lock_unavailable", message);
    }
    try {
      await this.openFirstSegment(caps, rung as Journal.ActiveVideoRungId);
      this.clockBaseSec = checkNumber(
        this.deps.takeClockSec?.() ?? 0,
        "takeClockSec",
        MAX_INT,
        false,
      );
      this.takeBaseSec = this.clockBaseSec;
      this.deps.onSegmentOpened?.(this.openedSegment(this.journal));
    } catch (error) {
      this.deps.writer.finish?.(this.deps.initialSegmentIndex ?? 0, 0);
      this.journal = null;
      this.segmentOpen = false;
      this.phase = "idle";
      await this.releaseWakeLock();
      throw error;
    }
    return this.status();
  }

  private async openFirstSegment(
    caps: Capabilities.VideoKeeperCapabilityReport,
    initialRung: Journal.ActiveVideoRungId,
  ): Promise<void> {
    this.persisted = await this.deps.requestStoragePersist().catch(() => false);
    const journal = Journal.createKeeperJournal({
      cameraId: this.deps.cameraId,
      takeIndex: this.deps.takeIndex,
      tier: caps.tier as Journal.BrowserKeeperTier,
      initialRung,
      segmentIndex: this.deps.initialSegmentIndex ?? 0,
    });
    this.journal = await this.openSegment(journal);
    if (caps.badge) {
      const message =
        "Reduced recovery: a crash could lose about the last 10 seconds.";
      this.notify("reduced_recovery", message);
    }
  }

  private async openSegment(
    journal: Journal.KeeperJournalState,
  ): Promise<Journal.KeeperJournalState> {
    const { writer } = this.deps;
    const opened = await this.saving(() =>
      writer.open(journal.segmentIndex, journal.codec),
    );
    this.segmentOpen = true;
    return { ...journal, segmentIndex: opened ?? journal.segmentIndex };
  }

  private openedSegment(
    journal: Journal.KeeperJournalState | null,
  ): OpenedSegment {
    const { segmentIndex, segmentStartedSec, rung } =
      journal ?? fail("no video segment is open");
    return {
      segmentIndex,
      startSec: this.takeBaseSec + segmentStartedSec,
      clockSec: this.clockBaseSec,
      atSec: segmentStartedSec,
      rung,
    };
  }

  /** The recorder needs a while for its first picture, which the clock at `start` leaves out. */
  private announceToWriter(
    journal: Journal.KeeperJournalState,
    startDelaySec: number,
  ): void {
    if (this.announced) return;
    this.announced = true;
    this.takeBaseSec += startDelaySec;
    // The first can be read too high by this much, and a cutoff must not come too early.
    const unsureSec =
      this.startDelaySec === null
        ? Math.min(startDelaySec, MAX_START_DELAY_SEC)
        : 0;
    this.startDelaySec ??= unsureSec;
    this.clockBaseSec += startDelaySec - unsureSec;
    const segment = this.openedSegment(journal);
    this.deps.writer.opened?.(this.deps.takeIndex, segment);
    if (startDelaySec > 0) this.deps.onSegmentOpened?.(segment);
  }

  private async releaseWakeLock(): Promise<void> {
    const handle = this.wake;
    this.wake = null;
    // A release that throws must never mask the error that got us here.
    await Promise.resolve()
      .then(() => handle?.release())
      .catch(noop);
  }

  pushFragment(input: {
    readonly data: Uint8Array;
    readonly initData?: Uint8Array;
    readonly bytes?: number;
    readonly durationSec?: number;
    readonly ptsSec: number;
    readonly startDelaySec?: number;
  }) {
    return this.serial(async () => {
      const f = isRecord(input) ? input : fail("fragment must be an object");
      const { data, bytes } = f;
      if (
        !(data instanceof Uint8Array) ||
        (bytes ?? data.length) !== data.length
      ) {
        fail("fragment data must be a Uint8Array matching bytes");
      }
      if (this.phase !== "recording") throw new Error("Not recording");
      const journal = this.journal;
      if (this.videoStopped || !journal) return { accepted: false };
      const empty = journal.durableLenBytes + journal.pendingBytes === 0;
      const stored = empty && f.initData ? concatBytes(f.initData, data) : data;
      const next = Journal.appendPendingFragment(journal, {
        bytes: stored.length,
        ptsSec: f.ptsSec as number,
        durationSec: f.durationSec as number | undefined,
      });
      this.announceToWriter(
        journal,
        checkNumber(f.startDelaySec ?? 0, "startDelaySec", MAX_INT, false),
      );
      try {
        await this.saving(() =>
          this.deps.writer.append(journal.segmentIndex, stored),
        );
        this.journal = next;
        if (next.pendingDurationSec >= Journal.FRAGMENT_DURATION_SEC - 1e-9) {
          await this.flushNow();
        }
      } catch (error) {
        this.videoStopped = true;
        await this.sealLast().catch(noop);
        throw error;
      }
      return { accepted: true };
    });
  }

  flush() {
    return this.serial(async () => {
      await this.flushNow();
      return this.status();
    });
  }

  private emitDurable(journal: Journal.KeeperJournalState): void {
    this.deps.onSegmentDurable?.({
      takeIndex: this.deps.takeIndex,
      segmentIndex: journal.segmentIndex,
      rung: journal.rung,
      segmentStartedSec: this.takeBaseSec + journal.segmentStartedSec,
      durableLenBytes: journal.durableLenBytes,
      durableDurationSec: journal.durableDurationSec,
    });
  }

  /** Commits pending fragments only after the writer's flush resolves. */
  private async commitPending(): Promise<void> {
    const journal = this.journal;
    if (!journal || journal.pendingFragments.length === 0) return;
    await this.saving(() => this.deps.writer.flush(journal.segmentIndex));
    const committed = Journal.commitFlush(journal, {
      fragmentCount: journal.pendingFragments.length,
    });
    this.journal = committed;
    this.emitLedger();
    this.emitDurable(committed);
  }

  private async flushNow(): Promise<void> {
    await this.commitPending();
    const journal = this.journal;
    const rotateSec = this.deps.rotateSec ?? Journal.SEGMENT_ROTATE_SEC;
    if (journal && journal.durableDurationSec >= rotateSec) {
      await this.seal("duration_cap", journal.rung, true);
    }
  }

  private emitLedger(): void {
    const j = this.journal;
    if (!j || j.lastCommittedSeq === null) return;
    const pts = j.lastCommittedPtsSec;
    if (!Journal.shouldEmitLedgerSample(this.lastLedgerPts, pts)) return;
    this.samples = Journal.recordLedgerSample(this.samples, {
      mediaPtsSec: pts,
      audioClockSec: this.deps.audioClockSec?.() ?? pts,
      wallClockMs: this.deps.nowMs(),
      segmentIndex: j.segmentIndex,
      durableLenBytes: j.durableLenBytes,
      rung: j.rung,
    });
    this.lastLedgerPts = pts;
  }

  /** The segment's sha256: null for an empty one, "" where nothing is uploaded. */
  private async digest(index: number, bytes: number): Promise<string | null> {
    if (bytes === 0) return null;
    if (this.deps.writer.finish) return "";
    return parseDigest(
      await this.saving(() => this.deps.digestSha256(index, bytes)),
    );
  }

  private async closeFile(index: number): Promise<void> {
    await this.saving(() => this.deps.writer.close?.(index));
  }

  /**
   * Drops the fragments that began after the room stopped asking for them, and
   * gives where on the recording that was.
   */
  private async cutLateEnd(): Promise<number> {
    const { journal, clockBaseSec, startDelaySec, deps } = this;
    if (!journal) return 0;
    const lengthSec = journal.lastCommittedPtsSec;
    const askedSec = deps.askedForSec?.(clockBaseSec, lengthSec) ?? lengthSec;
    if (askedSec >= lengthSec) return lengthSec;
    const cut = Journal.dropFragmentsFrom(journal, askedSec);
    if (cut !== journal) {
      this.journal = cut;
      this.emitDurable(cut);
      // The digest and the upload go by the journal, also where the file stays longer.
      await deps.writer
        .truncate?.(cut.segmentIndex, cut.durableLenBytes)
        .catch(noop);
    }
    return Math.max(0, askedSec - (startDelaySec ?? 0));
  }

  /** Seals the open segment after its pending bytes are durable. */
  private async seal(
    reason: Exclude<SegmentRotationReason, "crash_recovery">,
    nextRung: Journal.ActiveVideoRungId,
    openNext: boolean,
  ): Promise<void> {
    await this.commitPending();
    const endSec = reason === "stop" ? await this.cutLateEnd() : Infinity;
    if (!this.journal) return;
    const rotated = Journal.rotateSegment(this.journal, {
      reason,
      nextRung,
      flushPending: false,
    });
    const rec = rotated.sealedSegments[rotated.sealedSegments.length - 1];
    if (!rec) return fail("rotation did not seal a segment");
    const { segmentIndex, durableLenBytes: size } = rec;
    await this.closeFile(segmentIndex);
    const sha256 = await this.digest(segmentIndex, size);
    this.deps.writer.finish?.(segmentIndex, size);
    this.journal = openNext ? await this.openSegment(rotated) : rotated;
    this.segmentOpen = openNext;
    this.announced = false;
    if (openNext) this.deps.onSegmentOpened?.(this.openedSegment(this.journal));
    if (sha256 === null) return;
    const sealed = {
      ...rec,
      segmentStartedSec: this.takeBaseSec + rec.segmentStartedSec,
      segmentEndedSec: this.takeBaseSec + Math.min(rec.segmentEndedSec, endSec),
      takeIndex: this.deps.takeIndex,
      durationSec: rec.durableDurationSec,
      sha256,
    };
    this.sealed = [...this.sealed, sealed];
    this.deps.onSegmentSealed?.(sealed);
  }

  /** The next smaller picture for a camera of *cameraLines*; "audio-only" below the smallest. */
  nextRung(cameraLines: number | null): Capabilities.VideoRungId {
    const { caps, rung } = this;
    if (!caps || !rung) return "audio-only";
    return Ladder.lowerRung(caps.tier, rung, cameraLines);
  }

  /** Ends the open file, with all that came so far, and goes on in one of *rung*. */
  lowerTo(rung: Journal.ActiveVideoRungId, reason: Ladder.PressureReason) {
    return this.serial(async () => {
      if (this.phase !== "recording" || this.videoStopped) return;
      try {
        const { journal } = this;
        if (journal && journal.durableLenBytes + journal.pendingBytes === 0) {
          // Nothing is in the open file yet, as right after a change of files.
          this.journal = Journal.withRung(journal, rung);
          this.deps.onSegmentOpened?.(this.openedSegment(this.journal));
        } else {
          await this.seal("rung_change", rung, true);
        }
      } catch (error) {
        this.videoStopped = true;
        await this.sealLast().catch(noop);
        throw error;
      }
      this.rung = rung;
      this.load = { rung, reason };
    });
  }

  /** Ends the video of this take, so that the computer has room for the audio. */
  stopVideo(reason: Ladder.PressureReason) {
    return this.serial(async () => {
      if (this.phase !== "recording" || this.videoStopped) return;
      this.videoStopped = true;
      this.load = { rung: "audio-only", reason };
      await this.sealLast();
    });
  }

  /** Seals the segment still open, if any, and says when bytes stay unsealed. */
  private async sealLast(): Promise<void> {
    try {
      if (this.journal && this.segmentOpen) {
        await this.seal("stop", this.journal.rung, false);
      }
    } finally {
      const left = this.journal;
      if (left && this.segmentOpen) {
        await this.closeFile(left.segmentIndex);
      }
      this.deps.onStopped?.(
        left !== null &&
          left.durableLenBytes + left.pendingFragments.length > 0,
      );
    }
  }

  stop() {
    return this.serial(async () => {
      if (this.phase === "stopped" && !this.segmentOpen) return this.status();
      try {
        await this.sealLast();
      } finally {
        this.phase = "stopped";
        await this.releaseWakeLock();
      }
      return this.status();
    });
  }

  ledger(): readonly Journal.SyncLedgerSample[] {
    return this.samples;
  }

  private sealedOrThrow(segmentIndex: number): SealedSegmentDescriptor {
    const found = this.sealed.find((s) => s.segmentIndex === segmentIndex);
    return found ?? fail("segmentIndex is not a sealed segment");
  }

  /** Reads only inside `[offset, durableLenBytes)`; pending bytes stay hidden. */
  async readDurableChunk(offset: number, maxBytes: number, index?: number) {
    const open = this.journal ?? fail("no video segments were recorded");
    const view =
      index === undefined || index === open.segmentIndex
        ? open
        : {
            ...open,
            segmentIndex: index,
            durableLenBytes: this.sealedOrThrow(index).durableLenBytes,
            pendingBytes: 0,
          };
    const plan = Journal.planDurableUploadRead(view, offset, maxBytes);
    if (plan.byteLength === 0) return { plan, bytes: new Uint8Array(0) };
    const { segmentIndex, startBytes, endBytes } = plan;
    const bytes = await this.deps.writer.read(
      segmentIndex,
      startBytes,
      endBytes,
    );
    if (bytes.byteLength !== plan.byteLength) {
      throw new Error("Writer returned bytes outside the durable range");
    }
    return { plan, bytes };
  }

  enqueueSealedSegmentUpload<R>(
    segmentIndex: number,
    run: (signal: AbortSignal, attempt: number) => Promise<R>,
  ): UploadTaskHandle<R> {
    const { durableLenBytes: byteLength } = this.sealedOrThrow(segmentIndex);
    return this.deps.pacer.enqueue({
      lane: "video",
      id: `video-segment-${String(segmentIndex)}`,
      tag: "video-segment",
      byteLength,
      run,
    });
  }

  recoverAfterCrash(
    input: Parameters<typeof Journal.recoverJournalAfterCrash>[0],
  ) {
    return Journal.recoverJournalAfterCrash(input);
  }

  /** The committed journal a crash-recovery pass reads. */
  snapshot(): Journal.KeeperJournalState {
    return this.journal ?? fail("no video segments were recorded");
  }
}

export type VideoKeeperRuntime = Omit<VideoKeeperRuntimeImpl, never>;
export type VideoKeeperStatus = ReturnType<VideoKeeperRuntime["status"]>;

export function createVideoKeeperRuntime(
  deps: VideoKeeperRuntimeDeps,
): VideoKeeperRuntime {
  return new VideoKeeperRuntimeImpl(parseDeps(deps));
}
