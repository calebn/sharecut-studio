import { useCallback, useEffect, useInsertionEffect, useState } from "react";
import { MIX_MINUS_RAMP_S, MixMinusGraph } from "../../audio/mixMinus";
import { errorMessage } from "../../utils/apiError";
import { audioContextCtor } from "../../utils/audio";
import type { LinkStats } from "../callHealth";
import { liveE2eeKey, MESH_E2EE_ON } from "../e2ee/liveSetup";
import { E2eeRefusedError } from "../e2ee/refused";
import type { RecordRole, RecordSnapshot } from "../types";
import { attachRemoteSource } from "./attachRemoteSource";
import type { CantHearReason } from "./e2eeBus";
import { detachE2eRemote, injectE2eRemote, recordE2eEnabled } from "./e2eHook";
import type { LiveE2eeSetup, SendE2ee } from "./liveKeys";
import {
  createLiveTransport,
  type LiveMediaMode,
  type LiveTransport,
} from "./liveTransport";
import {
  clearRemoteLiveVideo,
  getLiveVideoWants,
  getLocalLiveVideo,
  setRemoteLiveVideo,
  subscribeLiveVideoWants,
  subscribeLocalLiveVideo,
} from "./liveVideoBridge";
import type { IceServerRefreshResult, MeshIceDiagnostics } from "./mesh";
import {
  createPeerLevelTap,
  PEER_LEVEL_INTERVAL_MS,
  type PeerLevelTap,
  readPeerLevels,
  sameLevels,
} from "./peerLevels";
import { holdRemoteStream } from "./remoteSink";
import type { SignalPayload } from "./signalBus";

type Args = {
  enabled: boolean;
  localId: string | null;
  role: RecordRole;
  snapshot: RecordSnapshot | null;
  localStream: MediaStream | null;
  muted: boolean;
  send: (payload: SignalPayload) => void;
  /** How live media travels; `"sfu"` needs `sendLive`. Default `"mesh"`. */
  liveMedia?: LiveMediaMode;
  /** Sends a media server `Live` command; `false` when the socket is down. */
  sendLive?: (payload: Record<string, unknown>) => boolean | undefined;
  /**
   * End-to-end encryption, with `sendE2ee` to carry its keys: through the
   * media server, and browser to browser while `MESH_E2EE_ON` is on (`e2eeFor`).
   */
  e2ee?: LiveE2eeSetup | null;
  sendE2ee?: SendE2ee;
  /** The room is encrypted: it never starts without the setup it was keyed for. */
  e2eeRequired?: boolean;
  iceServers?: RTCIceServer[];
  iceExpiresAtMs?: number | null;
  refreshIceServers?: () => Promise<IceServerRefreshResult | null>;
  relinks?: number;
};

const EMPTY_ICE_DIAGNOSTICS: MeshIceDiagnostics = {
  peers: {},
  viaRelay: false,
  restartCount: 0,
};

// lib.dom types setSinkId on HTMLMediaElement only, not on AudioContext.
type SinkContext = { setSinkId?: (deviceId: string) => Promise<void> };

const NO_IDS: readonly string[] = [];

/** Who says their page can't hear the room, and why, by participant id. */
export type CantHearMarks = Readonly<Record<string, CantHearReason>>;
const NO_MARKS: CantHearMarks = {};

const DIAGNOSTICS_POLL_INTERVAL_MS = 2_000;

/**
 * How long the host keeps an `encrypt-failed` mark that isn't said again:
 * three of the page's reports (`HELLO_KEEPALIVE_MS`, every 5 seconds while it
 * holds). That page still says hello (its keys are fine), so a hello can't
 * clear it; silence does.
 */
export const CANT_HEAR_LAPSE_MS = 20_000;

/** True when the browser's AudioContext can route to a chosen speaker. */
export function outputSelectable(): boolean {
  const Ctor = audioContextCtor();
  return Ctor !== undefined && "setSinkId" in Ctor.prototype;
}

export function peerMuted(
  snapshot: RecordSnapshot | null,
  peerId: string,
): boolean {
  return Boolean(
    snapshot?.participants.find((person) => person.participant_id === peerId)
      ?.muted,
  );
}

function connectionGen(person: RecordSnapshot["participants"][number]): number {
  return person.connected_wall_ms ?? person.joined_wall_ms ?? 0;
}

type MonitorInputs = Pick<
  Args,
  | "send"
  | "sendLive"
  | "e2ee"
  | "sendE2ee"
  | "localStream"
  | "snapshot"
  | "localId"
  | "iceServers"
  | "iceExpiresAtMs"
  | "refreshIceServers"
>;
type Acquisition = Pick<Args, "enabled" | "localId" | "role"> & {
  sessionId: string | null;
  liveMedia: LiveMediaMode;
  /** Changes with the encryption setup, so a new one starts the room again. */
  e2eeKey: string;
  e2eeRequired: boolean;
  /** Which senders `e2eeFor` can use, so one that appears starts the room again. */
  wired: string;
};
type MonitorObservation =
  | { kind: "inactive" }
  | { kind: "context-opened" }
  | { kind: "peer-count"; count: number }
  | { kind: "peer-levels"; levels: Record<string, number> }
  | { kind: "ice-diagnostics"; diagnostics: MeshIceDiagnostics }
  | { kind: "stale-links"; ids: readonly string[] }
  | { kind: "cant-hear"; marks: CantHearMarks }
  | { kind: "refused"; refused: boolean }
  | { kind: "failure"; message: string }
  | { kind: "recovered"; message: string };

class MonitorResources {
  private inputs: MonitorInputs;
  private readonly observe: (event: MonitorObservation) => void;
  private graph: MixMinusGraph | null = null;
  private readonly sources = new Map<string, AudioNode>();
  private readonly oscillators = new Map<string, OscillatorNode>();
  private readonly taps = new Map<string, PeerLevelTap>();
  private readonly sinks = new Map<string, () => void>();
  private ctx: AudioContext | null = null;
  private mesh: LiveTransport | null = null;
  private relinks = 0;
  private readonly goneTimers = new Map<string, number>();
  private readonly sourceGens = new Map<string, number>();
  /** The host only: people whose link is out of date: its keys are for another copy of the room (#6557). */
  private readonly staleLinks = new Set<string>();
  /** The host only: people whose page says it can't hear the room, and why (#6557). */
  private readonly cantHear = new Map<string, CantHearReason>();
  /** The host only: when each `encrypt-failed` mark lapses, unless said again. */
  private readonly cantHearLapse = new Map<string, number>();

  constructor(
    inputs: MonitorInputs,
    observe: (event: MonitorObservation) => void,
  ) {
    this.inputs = inputs;
    this.observe = observe;
  }

  relink(relinks: number): boolean {
    if (relinks === this.relinks) {
      return false;
    }
    this.relinks = relinks;
    return this.mesh?.relink() ?? false;
  }

  commitInputs(inputs: MonitorInputs): void {
    this.inputs = inputs;
  }

  private markLinkKeys(participantId: string, ok: boolean): void {
    // A hello says their page has keys and a browser that can encrypt: no
    // longer "can't", unless its browser refused a track since (it still
    // says hello then).
    if (this.cantHear.get(participantId) !== "encrypt-failed") {
      this.forgetCantHear([participantId]);
    }
    if (ok !== this.staleLinks.has(participantId)) return;
    if (ok) this.staleLinks.delete(participantId);
    else this.staleLinks.add(participantId);
    this.observe({ kind: "stale-links", ids: [...this.staleLinks] });
  }

  private markCantHear(participantId: string, reason: CantHearReason): void {
    // A refusal in the room comes from a page that has keys, so it says
    // nothing about the link; its own hello keeps the stale-link mark honest.
    if (reason !== "encrypt-failed" && this.staleLinks.delete(participantId)) {
      this.observe({ kind: "stale-links", ids: [...this.staleLinks] });
    }
    this.lapseCantHear(participantId, reason);
    if (this.cantHear.get(participantId) === reason) return;
    this.cantHear.set(participantId, reason);
    this.observe({
      kind: "cant-hear",
      marks: Object.fromEntries(this.cantHear),
    });
  }

  /** An `encrypt-failed` mark goes once its page stops saying it. */
  private lapseCantHear(participantId: string, reason: CantHearReason): void {
    window.clearTimeout(this.cantHearLapse.get(participantId));
    this.cantHearLapse.delete(participantId);
    if (reason !== "encrypt-failed") return;
    const timer = window.setTimeout(() => {
      this.cantHearLapse.delete(participantId);
      this.forgetCantHear([participantId]);
    }, CANT_HEAR_LAPSE_MS);
    this.cantHearLapse.set(participantId, timer);
  }

  private forgetCantHear(ids: Iterable<string>): void {
    let changed = false;
    for (const id of ids) {
      window.clearTimeout(this.cantHearLapse.get(id));
      this.cantHearLapse.delete(id);
      changed = this.cantHear.delete(id) || changed;
    }
    if (changed) {
      this.observe({
        kind: "cant-hear",
        marks: Object.fromEntries(this.cantHear),
      });
    }
  }

  /** Forgets everyone's link and why they can't hear, or only who is gone from the room. */
  private keepLinkKeys(present: ReadonlySet<string> = new Set()): void {
    this.forgetCantHear(
      [...this.cantHear.keys()].filter((id) => !present.has(id)),
    );
    const gone = [...this.staleLinks].filter((id) => !present.has(id));
    if (gone.length === 0) return;
    for (const id of gone) this.staleLinks.delete(id);
    this.observe({ kind: "stale-links", ids: [...this.staleLinks] });
  }

  syncRoster(): void {
    const { localId } = this.inputs;
    const mesh = this.mesh;
    const graph = this.graph;
    const snap = this.inputs.snapshot;
    if (!mesh || !snap || !localId) {
      return;
    }
    const peers = snap.participants.filter(
      (person) => person.connected && person.participant_id !== localId,
    );
    const self = snap.participants.find(
      (person) => person.participant_id === localId,
    );
    mesh.syncPeers(
      peers.map((person) => ({
        id: person.participant_id,
        gen: connectionGen(person),
      })),
      self && connectionGen(self),
    );
    this.keepLinkKeys(new Set(peers.map((person) => person.participant_id)));
    const ctx = this.ctx;
    const sources = this.sources;
    const oscillators = this.oscillators;
    for (const person of peers) {
      graph?.setRemoteMuted(person.participant_id, person.muted);
      if (recordE2eEnabled() && ctx && graph) {
        const injected = injectE2eRemote(
          ctx,
          graph,
          sources,
          oscillators,
          person.participant_id,
          person.muted,
        );
        if (injected) {
          this.observe({ kind: "peer-count", count: sources.size });
        }
      }
    }
  }

  /**
   * The encryption setup for a new transport, only the one this start is for.
   * Null when the room must be encrypted and this start can't encrypt it (no
   * setup for it, no way to send its keys, or browser to browser while the
   * mesh's encryption is off), so nothing starts rather than plain media.
   */
  private e2eeFor(
    liveMedia: LiveMediaMode,
    e2eeKey: string,
    required: boolean,
  ): { e2ee?: LiveE2eeSetup; sendE2ee?: SendE2ee } | null {
    const { e2ee, sendE2ee, sendLive } = this.inputs;
    // Without `sendLive` a media server room falls back to the mesh.
    const sealable = (liveMedia === "sfu" && !!sendLive) || MESH_E2EE_ON;
    if (!sealable || !e2ee || !sendE2ee || liveE2eeKey(e2ee) !== e2eeKey) {
      return required ? null : {};
    }
    return { e2ee, sendE2ee: (payload) => this.inputs.sendE2ee?.(payload) };
  }

  acquire({
    enabled,
    localId,
    role,
    sessionId,
    liveMedia,
    e2eeKey,
    e2eeRequired,
  }: Acquisition): (() => void) | undefined {
    const sources = this.sources;
    const oscillators = this.oscillators;
    const taps = this.taps;
    const sinks = this.sinks;
    const dropTap = (peerId: string) => {
      taps.get(peerId)?.dispose();
      taps.delete(peerId);
    };
    const dropSink = (peerId: string) => {
      sinks.get(peerId)?.();
      sinks.delete(peerId);
    };
    const encryption = this.e2eeFor(liveMedia, e2eeKey, e2eeRequired);
    if (!enabled || !localId || !sessionId || !encryption) {
      this.mesh?.dispose();
      this.mesh = null;
      this.graph?.dispose();
      this.graph = null;
      for (const timer of this.goneTimers.values()) {
        window.clearTimeout(timer);
      }
      this.goneTimers.clear();
      this.sourceGens.clear();
      this.keepLinkKeys();
      for (const id of [...sources.keys()]) {
        detachE2eRemote(sources, oscillators, id);
      }
      for (const id of [...taps.keys()]) {
        dropTap(id);
      }
      for (const id of [...sinks.keys()]) {
        dropSink(id);
      }
      const ctx = this.ctx;
      this.ctx = null;
      if (ctx) {
        void ctx.close();
      }
      this.observe({ kind: "inactive" });
      return;
    }
    const Ctor = audioContextCtor();
    if (!Ctor) {
      this.observe({ kind: "failure", message: "AudioContext unavailable" });
      return;
    }
    let cancelled = false;
    const ctx = new Ctor();
    this.ctx = ctx;
    this.observe({ kind: "context-opened" });
    this.observe({ kind: "refused", refused: false });
    const graph = new MixMinusGraph(ctx, { localId });
    this.graph = graph;
    const gone = this.goneTimers;
    const gens = this.sourceGens;
    const mesh = createLiveTransport({
      mode: liveMedia,
      localId,
      role,
      localStream: this.inputs.localStream,
      send: (payload) => this.inputs.send(payload),
      sendLive: this.inputs.sendLive
        ? (payload) => this.inputs.sendLive?.(payload) ?? false
        : undefined,
      ...encryption,
      iceServers: this.inputs.iceServers,
      iceExpiresAtMs: this.inputs.iceExpiresAtMs,
      refreshIceServers: () =>
        this.inputs.refreshIceServers?.() ?? Promise.resolve(null),
      onCandidatePath: () => {
        if (cancelled) {
          return;
        }
        const diagnostics = this.mesh?.getDiagnostics();
        if (diagnostics) {
          this.observe({ kind: "ice-diagnostics", diagnostics });
        }
      },
      onError: (err) => {
        // A track encryption refused: still neither sent nor played (#6557).
        if (!cancelled && err instanceof E2eeRefusedError) {
          this.observe({ kind: "refused", refused: true });
        }
        this.observe({
          kind: "failure",
          message: errorMessage(err, "signal failed"),
        });
      },
      onRecovered: (err) => {
        if (cancelled) return;
        const message = errorMessage(err, "signal failed");
        this.observe({ kind: "recovered", message });
      },
      onLinkKeys: (id, ok) => {
        if (!cancelled) this.markLinkKeys(id, ok);
      },
      onCantHear: (id, reason) => {
        if (!cancelled) this.markCantHear(id, reason);
      },
      onRemoteVideo: (peerId, stream) => {
        if (!cancelled) setRemoteLiveVideo(peerId, stream);
      },
      onRemoteTrack: (peerId, stream) => {
        if (cancelled) {
          return;
        }
        const previous = gone.get(peerId);
        if (previous !== undefined) {
          window.clearTimeout(previous);
          gone.delete(peerId);
        }
        const gen = (gens.get(peerId) ?? 0) + 1;
        gens.set(peerId, gen);
        dropSink(peerId);
        sinks.set(peerId, holdRemoteStream(stream));
        const source = ctx.createMediaStreamSource(stream);
        attachRemoteSource(
          graph,
          sources,
          peerId,
          source,
          peerMuted(this.inputs.snapshot, peerId),
        );
        dropTap(peerId);
        const tap = createPeerLevelTap(ctx, source);
        if (tap) {
          taps.set(peerId, tap);
        }
        this.observe({ kind: "peer-count", count: sources.size });
      },
      onRemoteGone: (peerId) => {
        if (cancelled) {
          return;
        }
        const diagnostics = this.mesh?.getDiagnostics();
        if (diagnostics) {
          this.observe({ kind: "ice-diagnostics", diagnostics });
        }
        const previous = gone.get(peerId);
        if (previous !== undefined) {
          window.clearTimeout(previous);
        }
        graph.removeRemote(peerId);
        const holdMs = MIX_MINUS_RAMP_S * 1000 + 5;
        const heldGen = gens.get(peerId);
        const timer = window.setTimeout(() => {
          gone.delete(peerId);
          if (gens.get(peerId) !== heldGen) {
            return;
          }
          detachE2eRemote(sources, oscillators, peerId);
          dropTap(peerId);
          dropSink(peerId);
          this.observe({ kind: "peer-count", count: sources.size });
        }, holdMs);
        gone.set(peerId, timer);
      },
    });
    this.mesh = mesh;
    mesh.setLocalVideo(getLocalLiveVideo());
    const unsubVideo = subscribeLocalLiveVideo(() => {
      mesh.setLocalVideo(getLocalLiveVideo());
    });
    mesh.setVideoWants(getLiveVideoWants());
    const unsubWants = subscribeLiveVideoWants(() => {
      mesh.setVideoWants(getLiveVideoWants());
    });
    void ctx.resume().catch(() => undefined);
    mesh.start();
    this.syncRoster();
    return () => {
      cancelled = true;
      unsubVideo();
      unsubWants();
      mesh.dispose();
      clearRemoteLiveVideo();
      this.keepLinkKeys();
      this.mesh = null;
      graph.dispose();
      this.graph = null;
      for (const timer of gone.values()) {
        window.clearTimeout(timer);
      }
      gone.clear();
      gens.clear();
      for (const id of [...sources.keys()]) {
        detachE2eRemote(sources, oscillators, id);
      }
      for (const id of [...taps.keys()]) {
        dropTap(id);
      }
      for (const id of [...sinks.keys()]) {
        dropSink(id);
      }
      this.ctx = null;
      void ctx.close();
    };
  }

  watchLevels(remoteCount: number): (() => void) | undefined {
    if (remoteCount === 0) return;
    const taps = this.taps;
    const levelsTimer = window.setInterval(() => {
      this.observe({ kind: "peer-levels", levels: readPeerLevels(taps) });
    }, PEER_LEVEL_INTERVAL_MS);
    const statsTimer = window.setInterval(() => {
      this.mesh?.refreshDiagnostics?.();
    }, DIAGNOSTICS_POLL_INTERVAL_MS);
    return () => {
      window.clearInterval(levelsTimer);
      window.clearInterval(statsTimer);
    };
  }

  connectLocal(localStream: MediaStream | null, role: RecordRole): void {
    this.mesh?.setLocalStream(localStream);
    const graph = this.graph;
    const ctx = this.ctx;
    if (!graph || !ctx) {
      return;
    }
    graph.disconnectLocal();
    if (localStream && role !== "producer") {
      const source = ctx.createMediaStreamSource(localStream);
      graph.connectLocal(source);
    }
  }

  setSendEnabled(enabled: boolean): void {
    this.mesh?.setSendEnabled(enabled);
  }

  updateIceServers(
    servers: RTCIceServer[] | undefined,
    expiresAtMs: number | null | undefined,
  ): void {
    if (servers === undefined && expiresAtMs === undefined) {
      return;
    }
    this.mesh?.updateIceServers(servers, expiresAtMs ?? null);
  }

  readonly linkStats = async (): Promise<LinkStats[]> =>
    (await this.mesh?.linkStats()) ?? [];

  readonly setSinkId = async (deviceId: string): Promise<boolean> => {
    const ctx = this.ctx as SinkContext | null;
    if (!ctx?.setSinkId) {
      return false;
    }
    await ctx.setSinkId(deviceId);
    return true;
  };
}

export function useRecordMonitor({
  enabled,
  localId,
  role,
  snapshot,
  localStream,
  muted,
  send,
  liveMedia = "mesh",
  sendLive,
  e2ee,
  sendE2ee,
  e2eeRequired = false,
  iceServers,
  iceExpiresAtMs,
  refreshIceServers,
  relinks = 0,
}: Args): {
  hearing: boolean;
  remoteCount: number;
  error: string | null;
  /** Each remote peer's level, 0 to 1, from an analyser on their audio. Client-side only. */
  levels: Record<string, number>;
  /** True when at least one active monitor peer is currently routed over a TURN relay. */
  viaRelay: boolean;
  /** Sanitized candidate-type and quality diagnostics per peer (never credentials or IPs). */
  iceDiagnostics: MeshIceDiagnostics;
  /** The host only, in an encrypted room: people whose link is out of date (its keys are for another copy of the room), so they can't hear it. */
  staleLinks: readonly string[];
  /** The host only, in an encrypted room: people whose page says it can't hear the room, and why. */
  cantHear: CantHearMarks;
  /** This browser refused to encrypt a track since the room last started (nothing of it sent or played). */
  refused: boolean;
  outputSupported: boolean;
  /** Counts each AudioContext opened, so the speaker pick is applied to a new one. */
  contextGeneration: number;
  /** Route the room's audio to a speaker ("" is the default). False, and nothing done, without a context. */
  setSinkId: (deviceId: string) => Promise<boolean>;
  /** The statistics of each connection this page receives on. */
  linkStats: () => Promise<LinkStats[]>;
  /** Clears the failure and opens a fresh mesh and audio context. */
  retry: () => void;
} {
  const [remoteCount, setRemoteCount] = useState(0);
  const [levels, setLevels] = useState<Record<string, number>>({});
  if (remoteCount === 0 && Object.keys(levels).length > 0) {
    setLevels({});
  }
  const [iceDiagnostics, setIceDiagnostics] = useState<MeshIceDiagnostics>(
    EMPTY_ICE_DIAGNOSTICS,
  );
  const [staleLinks, setStaleLinks] = useState<readonly string[]>(NO_IDS);
  const [cantHear, setCantHear] = useState<CantHearMarks>(NO_MARKS);
  const [refused, setRefused] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [contextGeneration, setContextGeneration] = useState(0);
  const [attempt, setAttempt] = useState(0);
  const sessionId = snapshot?.session_id ?? null;
  const e2eeKey = liveE2eeKey(e2ee);
  const wired = `${Boolean(sendLive)}:${Boolean(sendE2ee)}`;
  const [monitor] = useState(
    () =>
      new MonitorResources(
        {
          send,
          sendLive,
          e2ee,
          sendE2ee,
          localStream,
          snapshot,
          localId,
          iceServers,
          iceExpiresAtMs,
          refreshIceServers,
        },
        (event) => {
          switch (event.kind) {
            case "inactive":
              setRemoteCount(0);
              setRefused(false);
              setLevels((prev) => (Object.keys(prev).length === 0 ? prev : {}));
              setIceDiagnostics((prev) =>
                prev.viaRelay ||
                prev.restartCount > 0 ||
                Object.keys(prev.peers).length > 0
                  ? EMPTY_ICE_DIAGNOSTICS
                  : prev,
              );
              break;
            case "context-opened":
              setContextGeneration((n) => n + 1);
              break;
            case "peer-count":
              setRemoteCount(event.count);
              break;
            case "peer-levels":
              setLevels((prev) =>
                sameLevels(prev, event.levels) ? prev : event.levels,
              );
              break;
            case "ice-diagnostics":
              setIceDiagnostics(event.diagnostics);
              break;
            case "stale-links":
              setStaleLinks(event.ids.length === 0 ? NO_IDS : event.ids);
              break;
            case "cant-hear":
              setCantHear(
                Object.keys(event.marks).length === 0 ? NO_MARKS : event.marks,
              );
              break;
            case "refused":
              setRefused(event.refused);
              break;
            case "failure":
              setError(event.message);
              break;
            case "recovered":
              // Only the media's own error: a key error since then stays up.
              setError((shown) => (shown === event.message ? null : shown));
              break;
          }
        },
      ),
  );
  const rosterKey =
    snapshot?.participants
      .map(
        (person) =>
          `${person.participant_id}:${Number(person.connected)}:${Number(person.muted)}:${person.connected_wall_ms ?? ""}`,
      )
      .join("|") ?? "";

  useInsertionEffect(() => {
    monitor.commitInputs({
      send,
      sendLive,
      e2ee,
      sendE2ee,
      localStream,
      snapshot,
      localId,
      iceServers,
      iceExpiresAtMs,
      refreshIceServers,
    });
  }, [
    monitor,
    send,
    sendLive,
    e2ee,
    sendE2ee,
    localStream,
    snapshot,
    localId,
    iceServers,
    iceExpiresAtMs,
    refreshIceServers,
  ]);

  useEffect(
    () =>
      monitor.acquire({
        enabled,
        localId,
        role,
        sessionId,
        liveMedia,
        e2eeKey,
        e2eeRequired,
        wired,
      }),
    [
      monitor,
      enabled,
      localId,
      role,
      sessionId,
      liveMedia,
      e2eeKey,
      e2eeRequired,
      wired,
      attempt,
    ],
  );
  useEffect(() => {
    if (monitor.relink(relinks)) {
      setError(null);
    }
  }, [monitor, relinks]);
  const retry = useCallback(() => {
    setError(null);
    setAttempt((n) => n + 1);
  }, []);
  useEffect(() => monitor.watchLevels(remoteCount), [monitor, remoteCount]);
  useEffect(() => {
    monitor.connectLocal(localStream, role);
  }, [monitor, localStream, role]);
  useEffect(() => {
    monitor.setSendEnabled(!muted && role !== "producer");
  }, [monitor, muted, role]);
  useEffect(() => {
    monitor.updateIceServers(iceServers, iceExpiresAtMs);
  }, [monitor, iceServers, iceExpiresAtMs]);
  useEffect(() => {
    monitor.syncRoster();
  }, [monitor, localId, rosterKey]);

  return {
    hearing: remoteCount > 0,
    remoteCount,
    error,
    levels,
    viaRelay: iceDiagnostics.viaRelay,
    iceDiagnostics,
    staleLinks,
    cantHear,
    refused,
    outputSupported: outputSelectable(),
    contextGeneration,
    setSinkId: monitor.setSinkId,
    linkStats: monitor.linkStats,
    retry,
  };
}
