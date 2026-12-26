/**
 * Injectable browser video keeper runtime controller (`VID-13` Slice 3, `#6040`;
 * `VID-14` direct path, `#6041`).
 *
 * Composes the pure keeper modules behind one controller. Every effect (clock,
 * probe, writer, wake lock, storage persist, digest, pacer, peer connection)
 * arrives through `deps`; this file touches no browser global.
 */

import {
  checkPeerDirectChannel,
  type DataChannelLike,
  type PeerConnectionLike,
  sendGuardedDirectBytes,
} from "./directChannelGuard";
import { concatBytes } from "./fmp4";
import * as Ladder from "./pressureLadder";
import * as Capabilities from "./videoCapabilities";
import * as Journal from "./videoKeeperJournal";
import type { SegmentRotationReason } from "./videoSegmentPolicy";
import type { UploadTaskHandle, VideoUploadPacer } from "./videoUploadPacer";

export const TURN_DECISION_ID = "D-video-keepers-never-transit-turn";
const SHA256_HEX = /^[0-9a-f]{64}$/;
const noop = () => undefined;
const MAX_INT = Number.MAX_SAFE_INTEGER;
const COMPUTE_LEVELS = ["nominal", "fair", "serious", "critical"];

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
};

export type WakeLockHandle = { readonly release: () => Promise<void> | void };

export type VideoKeeperProbe = Omit<
  Capabilities.KeeperEnvironmentInput,
  "mediaRecorderMp4MimeType"
> & {
  readonly mediaRecorderMp4MimeType?: string | null;
  readonly isMediaRecorderTypeSupported?: (mime: string) => boolean;
};

export type SealedSegmentDescriptor = Journal.SealedSegmentRecord & {
  readonly takeIndex: number;
  readonly durationSec: number;
  readonly sha256: string;
};

export type KeeperNotice = {
  readonly code: string;
  readonly audience: "guest" | "host";
  readonly message: string;
  readonly decision?: string;
};

export type OpenedSegment = {
  readonly segmentIndex: number;
  readonly startSec: number;
  readonly rung: Journal.ActiveVideoRungId;
};

export type VideoKeeperRuntimeDeps = {
  readonly cameraId: string;
  readonly takeIndex: number;
  readonly initialSegmentIndex?: number;
  readonly initialTotalDurableBytes?: number;
  readonly bucketConfigured: boolean;
  readonly rungInput: Omit<Capabilities.InitialRungInput, "capabilities">;
  readonly probeCapabilities: () => Promise<VideoKeeperProbe>;
  readonly nowMs: () => number;
  readonly audioClockSec?: () => number;
  readonly takeClockSec?: () => number;
  readonly writer: VideoWriterSink;
  readonly digestSha256: (
    segmentIndex: number,
    durableLenBytes: number,
  ) => Promise<string>;
  readonly requestWakeLock: () => Promise<WakeLockHandle>;
  readonly requestStoragePersist: () => Promise<boolean>;
  readonly pacer: VideoUploadPacer;
  readonly rotateSec?: number;
  readonly peer?: PeerConnectionLike;
  readonly channel?: DataChannelLike;
  readonly onSegmentOpened?: (segment: OpenedSegment) => void;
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

function parseSignals(raw: unknown): Ladder.PressureTelemetry {
  if (!isRecord(raw)) return fail("signals must be an object");
  const num = (key: string, max: number, int: boolean) =>
    raw[key] == null ? undefined : checkNumber(raw[key], key, max, int);
  const level = raw.computePressure ?? null;
  const charging = raw.batteryCharging ?? null;
  if (level !== null && !COMPUTE_LEVELS.includes(level as string)) {
    fail("computePressure is not a known level");
  }
  if (charging !== null && typeof charging !== "boolean") {
    fail("batteryCharging must be boolean");
  }
  return {
    freeBytes: num("freeBytes", MAX_INT, true) ?? null,
    encodeQueueDepth: num("encodeQueueDepth", MAX_INT, true),
    droppedFrameRatio: num("droppedFrameRatio", 1, false),
    computePressure: level as Ladder.ComputePressureLevel | null,
    batteryLevel: num("batteryLevel", 1, false) ?? null,
    batteryCharging: charging,
  };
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
  if (typeof raw.bucketConfigured !== "boolean") {
    fail("bucketConfigured must be boolean");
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
  private ladder: Ladder.PressureLadderState | null = null;
  private videoStopped = false;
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
  }

  /** Runs async work one step at a time so a flush never races a rotation. */
  private serial<R>(fn: () => Promise<R>): Promise<R> {
    const run = this.tail.then(fn);
    this.tail = run.then(noop, noop);
    return run;
  }

  private notify(
    code: string,
    audience: KeeperNotice["audience"],
    message: string,
    decision?: string,
  ): void {
    const notice = { code, audience, message, decision };
    this.notices = [...this.notices, notice];
    this.deps.onNotice?.(notice);
  }

  status() {
    const j = this.journal;
    return {
      phase: this.phase,
      tier: this.caps?.tier ?? null,
      rung: this.videoStopped
        ? "audio-only"
        : (this.ladder?.currentRung ?? null),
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
    const rung = Capabilities.selectInitialVideoRung({
      ...this.deps.rungInput,
      capabilities: caps,
    }).rung.id;
    this.caps = caps;
    this.ladder = Ladder.createPressureLadderState(caps.tier, rung);
    this.phase = "recording";
    if (caps.tier === "K4" || rung === "audio-only") {
      this.videoStopped = true;
      const message = caps.k4Message ?? "Only audio is recording.";
      this.notify("audio_only_fallback", "guest", message);
      return this.status();
    }
    try {
      this.wake = await this.deps.requestWakeLock();
    } catch {
      const message = "Keep this screen awake while recording video.";
      this.notify("wake_lock_unavailable", "guest", message);
    }
    try {
      await this.openFirstSegment(caps, rung as Journal.ActiveVideoRungId);
      this.takeBaseSec = checkNumber(
        this.deps.takeClockSec?.() ?? 0,
        "takeClockSec",
        MAX_INT,
        false,
      );
      this.announceSegment();
    } catch (error) {
      this.journal = null;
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
      this.notify("reduced_recovery", "guest", message);
    }
  }

  private async openSegment(
    journal: Journal.KeeperJournalState,
  ): Promise<Journal.KeeperJournalState> {
    const { writer } = this.deps;
    const opened = await writer.open(journal.segmentIndex, journal.codec);
    return { ...journal, segmentIndex: opened ?? journal.segmentIndex };
  }

  private announceSegment(): void {
    const journal = this.journal;
    if (!journal) return;
    this.deps.onSegmentOpened?.({
      segmentIndex: journal.segmentIndex,
      startSec: this.takeBaseSec + journal.segmentStartedSec,
      rung: journal.rung,
    });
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
      await this.deps.writer.append(journal.segmentIndex, stored);
      this.journal = next;
      if (next.pendingDurationSec >= Journal.FRAGMENT_DURATION_SEC - 1e-9) {
        await this.flushNow();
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

  /** Commits pending fragments only after the writer's flush resolves. */
  private async commitPending(): Promise<void> {
    const journal = this.journal;
    if (!journal || journal.pendingFragments.length === 0) return;
    await this.deps.writer.flush(journal.segmentIndex);
    this.journal = Journal.commitFlush(journal, {
      fragmentCount: journal.pendingFragments.length,
    });
    this.emitLedger();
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

  /** Seals the open segment after its pending bytes are durable. */
  private async seal(
    reason: Exclude<SegmentRotationReason, "crash_recovery">,
    nextRung: Journal.ActiveVideoRungId,
    openNext: boolean,
  ): Promise<void> {
    await this.commitPending();
    if (!this.journal) return;
    const rotated = Journal.rotateSegment(this.journal, {
      reason,
      nextRung,
      flushPending: false,
    });
    const rec = rotated.sealedSegments[rotated.sealedSegments.length - 1];
    if (!rec) return fail("rotation did not seal a segment");
    const { segmentIndex, durableLenBytes: size } = rec;
    const digest =
      size > 0 ? await this.deps.digestSha256(segmentIndex, size) : "";
    const sha256 = size > 0 ? parseDigest(digest) : null;
    this.journal = openNext ? await this.openSegment(rotated) : rotated;
    if (openNext) this.announceSegment();
    if (sha256 === null) return;
    const sealed = {
      ...rec,
      segmentStartedSec: this.takeBaseSec + rec.segmentStartedSec,
      segmentEndedSec: this.takeBaseSec + rec.segmentEndedSec,
      takeIndex: this.deps.takeIndex,
      durationSec: rec.durableDurationSec,
      sha256,
    };
    this.sealed = [...this.sealed, sealed];
    this.deps.onSegmentSealed?.(sealed);
  }

  reportSignals(signals: Ladder.PressureTelemetry) {
    return this.serial(async () => {
      const telemetry = parseSignals(signals);
      const { journal, ladder } = this;
      if (this.phase !== "recording") throw new Error("Not recording");
      if (this.videoStopped || !journal || !ladder) return this.status();
      const step = Ladder.evaluatePressureStep(
        ladder,
        telemetry,
        this.deps.nowMs(),
      );
      if (!step.changed) return this.status();
      const stopVideo = step.nextRung === "audio-only";
      const nextRung = stopVideo
        ? journal.rung
        : (step.nextRung as Journal.ActiveVideoRungId);
      let sealed = false;
      try {
        await this.seal("rung_change", nextRung, !stopVideo);
        sealed = true;
      } finally {
        // Audio is never put at risk: video stops even when sealing fails.
        if (stopVideo) this.videoStopped = true;
        if (stopVideo || sealed) {
          this.ladder = step.state;
          const code = stopVideo ? "video_stopped" : "rung_step_down";
          this.notify(
            code,
            "guest",
            step.visibleNotice ?? "Video was lowered.",
          );
        }
      }
      return this.status();
    });
  }

  stop() {
    return this.serial(async () => {
      if (this.phase === "stopped") return this.status();
      try {
        if (this.journal && !this.videoStopped) {
          await this.seal("stop", this.journal.rung, false);
        }
        this.phase = "stopped";
      } finally {
        const left = this.journal;
        this.deps.onStopped?.(
          left !== null &&
            left.durableLenBytes + left.pendingFragments.length > 0,
        );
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

  async sendSealedSegmentDirect(index: number) {
    const done = this.sealedOrThrow(index);
    const held = (reason: string, bytesSent = 0) => ({
      sent: false,
      bytesSent,
      reason,
    });
    const { peer, channel, writer } = this.deps;
    if (this.deps.bucketConfigured) return held("bucket_configured");
    if (!peer || !channel) return held("no_peer");
    // Gate every byte: a relayed pair means nothing is read or sent.
    if (!(await checkPeerDirectChannel(peer)).allowed) {
      this.refuseDirect();
      return held("guard_refused");
    }
    const bytes = await writer.read(index, 0, done.durableLenBytes);
    const result = await sendGuardedDirectBytes({ channel, peer, bytes });
    if (result.ok)
      return { sent: true, bytesSent: result.bytesSent, reason: "sent" };
    if (result.reason === "guard_refused") this.refuseDirect();
    return held(result.reason, result.bytesSent);
  }

  private refuseDirect(): void {
    const code = "direct_path_refused";
    const guest =
      this.deps.writer.durable === false
        ? "Keep this page open. Your video is not saved on this device, and it uploads once a direct connection to the host is available."
        : "Your video is safe on this device. It uploads once a direct connection to the host is available.";
    const host =
      "A guest's video is held on their device because their connection goes through a relay. It uploads when a direct connection or a storage bucket is available.";
    this.notify(code, "guest", guest, TURN_DECISION_ID);
    this.notify(code, "host", host, TURN_DECISION_ID);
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
