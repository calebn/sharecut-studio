import {
  DEFAULT_ICE_SERVERS,
  extractSelectedCandidatePair,
  type MeshIceDiagnostics,
  nextRelayProbeDelayMs,
  type PeerCandidatePath,
  resolveEffectiveIceServers,
  shouldRefreshIceServers,
} from "../../utils/icePolicy";
import type { LinkStats } from "../callHealth";
import type { FrameE2ee } from "../e2ee/liveE2ee";
import type { RecordRole } from "../types";
import { EarlySignals, flushPendingIce } from "./earlySignals";
import { watchIceTransports } from "./iceTransports";
import { carry, MeshSeal, meshSeal, opens, setLocal } from "./meshE2ee";
import * as video from "./meshVideo";
import { type EventListenerTarget, watchNetworkChange } from "./networkChange";
import { isFromReplacedPc, isPairUp, PairWatch } from "./pairRecovery";
import type { RecordSignal, SignalPayload } from "./signalBus";

export { DEFAULT_ICE_SERVERS, type MeshIceDiagnostics, type PeerCandidatePath };

const PENDING_ICE_MAX = 64;

export type PeerFactory = (config: RTCConfiguration) => RTCPeerConnection;

export type MeshPeerRef = {
  id: string;
  gen: number;
};

export type IceServerRefreshResult = {
  iceServers: RTCIceServer[];
  expiresAtMs: number | null;
  ok?: boolean;
};

export type IceRestartReason =
  "relay-promote" | "ice-state" | "network-change" | "manual";

export type RecordMeshOpts = {
  localId: string;
  role: RecordRole;
  localStream: MediaStream | null;
  send: (payload: SignalPayload) => void;
  onRemoteTrack: (peerId: string, stream: MediaStream) => void;
  onRemoteGone: (peerId: string) => void;
  onRemoteVideo?: video.RemoteVideoListener;
  onError?: (err: unknown) => void;
  iceServers?: RTCIceServer[];
  iceExpiresAtMs?: number | null;
  refreshIceServers?: () => Promise<IceServerRefreshResult | null>;
  onCandidatePath?: (path: PeerCandidatePath) => void;
  now?: () => number;
  random?: () => number;
  /** Test-only option; never pass `"relay"` in production code. */
  iceTransportPolicy?: RTCIceTransportPolicy;
  createPeer?: PeerFactory;
  /** Encrypts each pair's frames end to end (`meshE2ee.ts`). */
  e2ee?: FrameE2ee;
};

type PeerSlot = {
  pc: RTCPeerConnection;
  polite: boolean;
  makingOffer: boolean;
  ignoreOffer: boolean;
  pendingIce: RTCIceCandidateInit[];
  chain: Promise<void>;
  dead: boolean;
  relayAttempts: number;
  relayTimer: ReturnType<typeof setTimeout> | null;
  iceTransports: Set<EventListenerTarget>;
  onPairChange: () => void;
} & video.VideoSlot;

export class RecordMesh {
  private readonly localId: string;
  private readonly role: RecordRole;
  private readonly send: (payload: SignalPayload) => void;
  private readonly onRemoteTrack: (peerId: string, stream: MediaStream) => void;
  private readonly onRemoteGone: (peerId: string) => void;
  private readonly onRemoteVideo?: video.RemoteVideoListener;
  private readonly onError?: (err: unknown) => void;
  private readonly refreshIceServers?: () => Promise<IceServerRefreshResult | null>;
  private readonly onCandidatePath?: (path: PeerCandidatePath) => void;
  private readonly now: () => number;
  private readonly random: () => number;
  private readonly iceTransportPolicy?: RTCIceTransportPolicy;
  private readonly createPeer: PeerFactory;
  private readonly seal: MeshSeal | null;
  private iceServers: RTCIceServer[];
  private iceExpiresAtMs: number | null;
  private refreshInFlight: Promise<void> | null = null;
  private localStream: MediaStream | null;
  private localVideo: video.LocalLiveVideo = null;
  private localVideoStream: MediaStream | null = null;
  private sendEnabled = true;
  private readonly peers = new Map<string, PeerSlot>();
  private readonly wanted = new Set<string>();
  private readonly early = new EarlySignals(PENDING_ICE_MAX);
  private readonly gens = new Map<string, number>();
  private localGen: number | undefined;
  private readonly reconnecting = new Set<string>();
  private readonly restarting = new Set<string>();
  private readonly dirtyGens = new Set<string>();
  private readonly flightGen = new Map<string, number | undefined>();
  private readonly paths = new Map<string, PeerCandidatePath>();
  private restartCount = 0;
  private readonly unwatchNetwork: () => void;
  private readonly watch = new PairWatch((id) => this.recoverPair(id));
  private closed = false;

  constructor(opts: RecordMeshOpts) {
    this.localId = opts.localId;
    this.role = opts.role;
    this.localStream = opts.localStream;
    this.send = opts.send;
    this.onRemoteTrack = opts.onRemoteTrack;
    this.onRemoteGone = opts.onRemoteGone;
    this.onRemoteVideo = opts.onRemoteVideo;
    this.onError = opts.onError;
    this.refreshIceServers = opts.refreshIceServers;
    this.onCandidatePath = opts.onCandidatePath;
    this.now = opts.now ?? (() => Date.now());
    this.random = opts.random ?? (() => Math.random());
    this.iceTransportPolicy = opts.iceTransportPolicy;
    this.iceExpiresAtMs = opts.iceExpiresAtMs ?? null;
    this.iceServers = resolveEffectiveIceServers(
      opts.iceServers,
      this.iceExpiresAtMs,
      this.now(),
    );
    this.createPeer =
      opts.createPeer ?? ((config) => new RTCPeerConnection(config));
    this.seal = meshSeal(opts.e2ee, (err) => this.onError?.(err));
    this.unwatchNetwork = watchNetworkChange(this.onNetworkChange);
  }

  setLocalStream(stream: MediaStream | null): void {
    this.localStream = stream;
    for (const [peerId, slot] of this.peers) {
      void this.attachAndMaybeOffer(peerId, slot);
    }
    this.applySendEnabled();
  }

  /** Offers a camera to every peer at the plan's caps (`null`: audio only). */
  setLocalVideo(next: video.LocalLiveVideo): void {
    const usable = next && video.capsAllowVideo(next.caps) ? next : null;
    if (video.sameLocalVideo(this.localVideo, usable)) return;
    this.localVideo = usable;
    if (usable && this.localVideoStream?.getVideoTracks()[0] !== usable.track) {
      this.localVideoStream = new MediaStream([usable.track]);
    }
    for (const [peerId, slot] of this.peers) {
      void this.attachAndMaybeOffer(peerId, slot);
    }
  }

  setSendEnabled(enabled: boolean): void {
    this.sendEnabled = enabled;
    this.applySendEnabled();
  }

  updateIceServers(
    servers: RTCIceServer[] | undefined,
    expiresAtMs: number | null = null,
  ): void {
    if (this.closed) return;
    this.iceExpiresAtMs = expiresAtMs;
    this.iceServers = resolveEffectiveIceServers(
      servers,
      expiresAtMs,
      this.now(),
    );
    const config = this.buildPeerConfig();
    for (const slot of this.peers.values()) {
      if (slot.dead) continue;
      try {
        slot.pc.setConfiguration?.(config);
      } catch {
        // Keep active connections intact if setConfiguration rejects.
      }
    }
  }

  async restartPeerIce(
    peerId: string,
    _reason: IceRestartReason = "manual",
  ): Promise<boolean> {
    if (this.closed || this.restarting.has(peerId)) return false;
    const slot = this.peers.get(peerId);
    if (!slot || slot.dead || !this.mayOffer(slot)) return false;
    this.restarting.add(peerId);
    try {
      await this.maybeRefreshIceServers();
      if (!this.isActiveSlot(peerId, slot)) return false;
      let restarted = false;
      await this.enqueue(slot, async () => {
        if (this.closed || slot.dead || slot.pc.signalingState !== "stable") {
          return;
        }
        this.restartCount += 1;
        slot.makingOffer = true;
        try {
          slot.pc.restartIce?.();
          const offer = await slot.pc.createOffer({ iceRestart: true });
          await setLocal(this.seal, slot.pc, offer);
          restarted = this.sendLocalDescription(peerId, slot);
          if (restarted) video.noteVideoOffered(slot);
        } catch (err) {
          if (!this.closed && !slot.dead) this.onError?.(err);
          restarted = false;
        } finally {
          slot.makingOffer = false;
        }
      });
      return restarted;
    } finally {
      this.restarting.delete(peerId);
    }
  }

  /** Each pair's statistics. */
  async linkStats(): Promise<LinkStats[]> {
    return (
      await Promise.all(
        [...this.peers].map(async ([id, slot]) =>
          typeof slot.pc.getStats === "function"
            ? [{ id, report: await slot.pc.getStats() }]
            : [],
        ),
      )
    ).flat();
  }

  getDiagnostics(): MeshIceDiagnostics {
    const peers: Record<string, PeerCandidatePath> = {};
    let viaRelay = false;
    for (const [peerId, path] of this.paths) {
      peers[peerId] = { ...path };
      viaRelay ||= path.viaRelay;
    }
    return { peers, viaRelay, restartCount: this.restartCount };
  }

  refreshDiagnostics(): void {
    if (this.closed) return;
    for (const [id, slot] of this.peers) {
      if (!slot.dead && this.isIceConnected(slot)) {
        void this.inspectPeerPath(id, slot, false);
      }
    }
  }

  syncPeers(peers: Array<string | MeshPeerRef>, localGen?: number): void {
    this.localGen = localGen;
    const refs = peers
      .map((peer) => (typeof peer === "string" ? { id: peer, gen: 0 } : peer))
      .filter((peer) => peer.id && peer.id !== this.localId);
    this.wanted.clear();
    const incoming = new Map<string, number>();
    for (const peer of refs) {
      this.wanted.add(peer.id);
      incoming.set(peer.id, peer.gen);
    }
    for (const id of [...this.peers.keys()]) {
      if (!this.wanted.has(id)) this.closePeer(id);
    }
    for (const id of this.wanted) {
      const gen = incoming.get(id) ?? 0;
      const prev = this.gens.get(id);
      this.gens.set(id, gen);
      if (!this.peers.has(id)) this.openPeer(id);
      else if (prev !== undefined && prev !== gen) this.reconnectPeer(id);
      this.replayEarly(id);
    }
  }

  hasPeer(peerId: string): boolean {
    return this.peers.has(peerId);
  }

  reconnectPeer(peerId: string): void {
    if (this.closed || !this.wanted.has(peerId)) {
      this.reconnecting.delete(peerId);
      this.dirtyGens.delete(peerId);
      this.flightGen.delete(peerId);
      return;
    }
    if (this.reconnecting.has(peerId)) {
      const flight = this.flightGen.get(peerId);
      const current = this.gens.get(peerId);
      if (current !== undefined && current !== flight) {
        this.dirtyGens.add(peerId);
      }
      return;
    }
    this.reconnecting.add(peerId);
    this.flightGen.set(peerId, this.gens.get(peerId));
    this.closePeer(peerId);
    this.openPeer(peerId);
    const slot = this.peers.get(peerId);
    const finish = (): void => {
      this.reconnecting.delete(peerId);
      this.flightGen.delete(peerId);
      if (this.closed) {
        return;
      }
      if (this.dirtyGens.delete(peerId) && this.wanted.has(peerId)) {
        this.reconnectPeer(peerId);
      }
    };
    if (!slot) {
      finish();
      return;
    }
    void this.enqueue(slot, async () => undefined).finally(finish);
  }

  handleSignal(msg: RecordSignal): Promise<void> {
    if (msg.to !== this.localId || msg.from === this.localId || this.closed) {
      return Promise.resolve();
    }
    if (
      msg.connected_wall_ms != null &&
      this.localGen != null &&
      msg.connected_wall_ms < this.localGen
    ) {
      return Promise.resolve();
    }
    let slot = this.peers.get(msg.from);
    if (slot && msg.description && isFromReplacedPc(slot.pc, msg.description)) {
      slot = this.rebuildPeer(msg.from);
      if (msg.description.type === "answer") return Promise.resolve();
    }
    if (!slot) {
      if (!this.wanted.has(msg.from)) {
        this.early.hold(msg);
        return Promise.resolve();
      }
      slot = this.openPeer(msg.from);
    }
    return this.enqueue(slot, () => this.applySignal(slot, msg));
  }

  private replayEarly(peerId: string): void {
    for (const msg of this.early.take(peerId)) {
      void this.handleSignal(msg).catch((err: unknown) => this.onError?.(err));
    }
  }

  dispose(): void {
    this.closed = true;
    this.early.clear();
    this.unwatchNetwork();
    this.wanted.clear();
    this.reconnecting.clear();
    this.restarting.clear();
    this.dirtyGens.clear();
    this.flightGen.clear();
    this.gens.clear();
    for (const id of [...this.peers.keys()]) {
      this.closePeer(id);
    }
    this.paths.clear();
  }

  private buildPeerConfig(): RTCConfiguration {
    const iceServers = resolveEffectiveIceServers(
      this.iceServers,
      this.iceExpiresAtMs,
      this.now(),
    );
    const config: RTCConfiguration = { ...this.seal?.peerConfig, iceServers };
    if (this.iceTransportPolicy) {
      config.iceTransportPolicy = this.iceTransportPolicy;
    }
    return config;
  }

  private async maybeRefreshIceServers(): Promise<void> {
    if (!shouldRefreshIceServers(this.iceExpiresAtMs, this.now())) return;
    if (this.refreshInFlight) {
      await this.refreshInFlight;
      return;
    }
    const run = (async () => {
      if (this.refreshIceServers) {
        try {
          const refreshed = await this.refreshIceServers();
          if (refreshed && refreshed.ok !== false && !this.closed) {
            this.updateIceServers(refreshed.iceServers, refreshed.expiresAtMs);
            return;
          }
        } catch {
          // Fall through to local expiry enforcement (STUN-only if expired).
        }
      }
      if (
        !this.closed &&
        this.iceExpiresAtMs != null &&
        this.now() >= this.iceExpiresAtMs
      ) {
        this.updateIceServers(this.iceServers, this.iceExpiresAtMs);
      }
    })();
    this.refreshInFlight = run;
    try {
      await run;
    } finally {
      if (this.refreshInFlight === run) this.refreshInFlight = null;
    }
  }

  private readonly onNetworkChange = (): void => {
    if (this.closed) return;
    for (const [peerId, slot] of this.peers) {
      if (slot.dead) continue;
      this.clearRelayTimer(slot);
      slot.relayAttempts = 0;
      void this.restartPeerIce(peerId, "network-change");
    }
  };

  private clearRelayTimer(slot: PeerSlot): void {
    if (slot.relayTimer !== null) {
      clearTimeout(slot.relayTimer);
      slot.relayTimer = null;
    }
  }

  private isActiveSlot(peerId: string, slot: PeerSlot): boolean {
    return !this.closed && !slot.dead && this.peers.get(peerId) === slot;
  }

  private isIceConnected(slot: PeerSlot): boolean {
    const state = slot.pc.iceConnectionState;
    return state === "connected" || state === "completed";
  }

  private bindIceTransports(slot: PeerSlot): void {
    if (this.closed || slot.dead) return;
    watchIceTransports(slot.pc, slot.iceTransports, slot.onPairChange);
  }

  // Only the impolite side makes a pair's first offer, so neither side rolls one back.
  // In Chromium, rolling one back left pairs that never connected.
  private mayOffer(slot: PeerSlot): boolean {
    return !slot.polite || Boolean(slot.pc.remoteDescription);
  }

  private rebuildPeer(peerId: string): PeerSlot {
    this.closePeer(peerId);
    return this.openPeer(peerId);
  }

  private recoverPair(peerId: string): void {
    const slot = this.peers.get(peerId);
    if (this.closed || !slot || slot.dead) return;
    if (!slot.polite && !isPairUp(slot.pc)) {
      this.rebuildPeer(peerId);
      return;
    }
    if (slot.pc.signalingState === "have-local-offer") {
      this.sendLocalDescription(peerId, slot);
    }
    this.watch.note(peerId, slot.pc);
  }

  private scheduleRelayProbe(peerId: string, slot: PeerSlot): void {
    if (this.closed || slot.dead || slot.relayTimer !== null) return;
    const delayMs = nextRelayProbeDelayMs(slot.relayAttempts, this.random);
    slot.relayAttempts += 1;
    slot.relayTimer = setTimeout(() => {
      slot.relayTimer = null;
      void this.runRelayProbe(peerId, slot);
    }, delayMs);
  }

  private async runRelayProbe(peerId: string, slot: PeerSlot): Promise<void> {
    if (!this.isActiveSlot(peerId, slot)) return;
    await this.inspectPeerPath(peerId, slot, false);
    if (!this.isActiveSlot(peerId, slot) || !this.paths.get(peerId)?.viaRelay) {
      return;
    }
    await this.restartPeerIce(peerId, "relay-promote");
    if (this.isActiveSlot(peerId, slot) && this.paths.get(peerId)?.viaRelay) {
      this.scheduleRelayProbe(peerId, slot);
    }
  }

  private async inspectPeerPath(
    peerId: string,
    slot: PeerSlot,
    armRelayTimer = true,
  ): Promise<void> {
    if (this.closed || slot.dead || typeof slot.pc.getStats !== "function") {
      return;
    }
    let stats: RTCStatsReport;
    try {
      stats = await slot.pc.getStats();
    } catch {
      return;
    }
    if (!this.isActiveSlot(peerId, slot)) return;
    const path = extractSelectedCandidatePair(peerId, stats, this.now());
    if (!path) return;
    this.paths.set(peerId, path);
    this.onCandidatePath?.(path);
    if (path.viaRelay) {
      if (armRelayTimer) this.scheduleRelayProbe(peerId, slot);
    } else {
      this.clearRelayTimer(slot);
      slot.relayAttempts = 0;
    }
  }

  private openPeer(peerId: string): PeerSlot {
    const pc = this.createPeer(this.buildPeerConfig());
    const slot: PeerSlot = {
      pc,
      polite: this.localId > peerId,
      makingOffer: false,
      ignoreOffer: false,
      pendingIce: [],
      chain: Promise.resolve(),
      dead: false,
      relayAttempts: 0,
      relayTimer: null,
      iceTransports: new Set(),
      ...video.newVideoSlotFields(),
      onPairChange: () => {
        if (this.isActiveSlot(peerId, slot)) {
          void this.inspectPeerPath(peerId, slot);
        }
      },
    };
    this.peers.set(peerId, slot);
    pc.onicecandidate = (ev) => {
      if (this.closed || slot.dead) return;
      this.send(
        this.outbound(peerId, {
          candidate: ev.candidate ? ev.candidate.toJSON() : { candidate: "" },
        }),
      );
    };
    pc.ontrack = (ev) => {
      if (this.closed || slot.dead || !opens(this.seal, ev, peerId)) return;
      if (ev.track?.kind === "video") {
        const emit = (v: MediaStream | null) => this.onRemoteVideo?.(peerId, v);
        video.watchRemoteVideo(slot, ev.track, () => !this.closed, emit);
        return;
      }
      const stream =
        ev.streams[0] ?? new MediaStream(ev.track ? [ev.track] : []);
      this.onRemoteTrack(peerId, stream);
    };
    pc.onnegotiationneeded = () => {
      void this.attachAndMaybeOffer(peerId, slot);
    };
    const noteProgress = () => {
      if (!this.closed && !slot.dead) this.watch.note(peerId, pc);
    };
    pc.onconnectionstatechange = noteProgress;
    pc.onsignalingstatechange = noteProgress;
    pc.oniceconnectionstatechange = () => {
      if (this.closed || slot.dead) return;
      noteProgress();
      const state = pc.iceConnectionState;
      if (state === "connected" || state === "completed") {
        this.bindIceTransports(slot);
        void this.inspectPeerPath(peerId, slot);
      } else if (state === "disconnected" || state === "failed") {
        void this.restartPeerIce(peerId, "ice-state");
      }
    };
    if (this.role === "producer") {
      pc.addTransceiver("audio", { direction: "recvonly" });
    } else {
      void this.attachAndMaybeOffer(peerId, slot);
    }
    this.bindIceTransports(slot);
    this.watch.arm(peerId);
    return slot;
  }

  private enqueue(slot: PeerSlot, work: () => Promise<void>): Promise<void> {
    if (this.closed || slot.dead) return Promise.resolve();
    const next = slot.chain.then(async () => {
      if (this.closed || slot.dead) return;
      await work();
    });
    slot.chain = next.catch((err: unknown) => {
      this.onError?.(err);
    });
    return next;
  }

  private async ensureSenders(slot: PeerSlot): Promise<boolean> {
    if (this.role === "producer" || !this.localStream || slot.dead) {
      return false;
    }
    const track = this.localStream.getAudioTracks()[0];
    if (!track) return false;
    let attachedNew = false;
    const sender = video.audioSender(slot);
    if (sender) {
      if (
        sender.track !== track &&
        (await carry(this.seal, slot.pc, sender, "audio"))
      ) {
        attachedNew = sender.track == null;
        await sender.replaceTrack(track);
        this.applySendEnabled();
      }
      if (video.setSending(slot, sender, true)) attachedNew = true;
    } else {
      const added = slot.pc.addTrack(track, this.localStream);
      await carry(this.seal, slot.pc, added, "audio");
      this.applySendEnabled();
      attachedNew = true;
    }
    const camera = await video.syncVideoSender(
      slot,
      this.localVideo,
      this.localVideoStream,
      this.seal?.videoSealer(slot.pc),
    );
    return attachedNew || camera;
  }

  /** Mic mute and producer silence act on audio senders only. */
  private applySendEnabled(): void {
    const enabled = this.sendEnabled && this.role !== "producer";
    for (const slot of this.peers.values()) {
      if (slot.dead) continue;
      for (const sender of slot.pc.getSenders()) {
        if (sender === slot.videoSender) continue;
        if (sender.track) sender.track.enabled = enabled;
      }
    }
  }

  private hasSendTrack(): boolean {
    return Boolean(this.localStream?.getAudioTracks()[0]);
  }

  private shouldOffer(slot: PeerSlot): boolean {
    if (this.closed || !this.mayOffer(slot)) return false;
    if (!slot.pc.remoteDescription) return true;
    return this.role === "producer" || this.hasSendTrack();
  }

  private async attachAndMaybeOffer(
    peerId: string,
    slot: PeerSlot,
  ): Promise<void> {
    return this.enqueue(slot, () => this.offerIfNeeded(peerId, slot));
  }

  private async offerIfNeeded(peerId: string, slot: PeerSlot): Promise<void> {
    if (this.closed || slot.dead) return;
    const alreadyNegotiated = Boolean(slot.pc.remoteDescription);
    slot.makingOffer = true;
    try {
      const attachedNew = await this.ensureSenders(slot);
      if (
        this.closed ||
        slot.dead ||
        !this.shouldOffer(slot) ||
        slot.pc.signalingState !== "stable"
      ) {
        return;
      }
      if (alreadyNegotiated && !attachedNew && !video.offerOwed(slot)) return;
      if (shouldRefreshIceServers(this.iceExpiresAtMs, this.now())) {
        await this.maybeRefreshIceServers();
        if (this.closed || slot.dead || slot.pc.signalingState !== "stable") {
          return;
        }
      }
      if (!alreadyNegotiated) this.ensureAudioLine(slot);
      const offer = await slot.pc.createOffer();
      await setLocal(this.seal, slot.pc, offer);
      if (this.sendLocalDescription(peerId, slot)) video.noteVideoOffered(slot);
    } catch (err) {
      if (!this.closed && !slot.dead) this.onError?.(err);
    } finally {
      slot.makingOffer = false;
    }
  }

  private ensureAudioLine(slot: PeerSlot): void {
    if (this.role === "producer" || video.audioSender(slot)) return;
    const added = slot.pc.addTransceiver("audio", { direction: "sendrecv" });
    this.seal?.seal(slot.pc, added.sender, "audio", added);
  }

  private async applySignal(slot: PeerSlot, msg: RecordSignal): Promise<void> {
    if (this.closed || slot.dead) return;
    if (msg.description) {
      const offerCollision =
        msg.description.type === "offer" &&
        (slot.makingOffer || slot.pc.signalingState !== "stable");
      slot.ignoreOffer = !slot.polite && offerCollision;
      if (slot.ignoreOffer) return;
      if (
        msg.description.type === "answer" &&
        slot.pc.signalingState !== "have-local-offer"
      ) {
        return;
      }
      if (
        msg.description.type === "offer" &&
        shouldRefreshIceServers(this.iceExpiresAtMs, this.now())
      ) {
        await this.maybeRefreshIceServers();
        if (this.closed || slot.dead) return;
      }
      await slot.pc.setRemoteDescription(msg.description);
      await flushPendingIce(slot);
      if (msg.description.type === "offer") {
        await this.ensureSenders(slot);
        const answer = await slot.pc.createAnswer();
        await setLocal(this.seal, slot.pc, answer);
        this.sendLocalDescription(msg.from, slot);
      } else {
        video.noteVideoAnswered(slot);
        await this.ensureSenders(slot);
      }
      await this.seal?.checkAgreed(slot.pc);
      if (video.offerOwed(slot)) void this.attachAndMaybeOffer(msg.from, slot);
      if (!this.closed && !slot.dead) {
        this.bindIceTransports(slot);
        if (this.isIceConnected(slot)) {
          void this.inspectPeerPath(msg.from, slot);
        }
      }
      return;
    }
    if (msg.candidate) {
      slot.pendingIce.push(msg.candidate);
      while (slot.pendingIce.length > PENDING_ICE_MAX) slot.pendingIce.shift();
      const flushed = await flushPendingIce(slot);
      if (flushed && !this.closed && !slot.dead && this.isIceConnected(slot)) {
        void this.inspectPeerPath(msg.from, slot);
      }
    }
  }

  private sendLocalDescription(peerId: string, slot: PeerSlot): boolean {
    const description = slot.pc.localDescription;
    if (!description || slot.dead || this.closed) return false;
    this.bindIceTransports(slot);
    this.send(
      this.outbound(peerId, {
        description: { type: description.type, sdp: description.sdp ?? "" },
      }),
    );
    return true;
  }

  private outbound(
    peerId: string,
    rest: Omit<SignalPayload, "to" | "connected_wall_ms">,
  ): SignalPayload {
    const gen = this.gens.get(peerId);
    return gen === undefined
      ? { to: peerId, ...rest }
      : { to: peerId, connected_wall_ms: gen, ...rest };
  }

  private closePeer(peerId: string): void {
    if (!this.wanted.has(peerId)) {
      this.reconnecting.delete(peerId);
      this.dirtyGens.delete(peerId);
      this.flightGen.delete(peerId);
      this.gens.delete(peerId);
      this.early.drop(peerId);
    }
    if (this.wanted.has(peerId)) this.watch.stop(peerId);
    else this.watch.forget(peerId);
    this.restarting.delete(peerId);
    this.paths.delete(peerId);
    const slot = this.peers.get(peerId);
    if (!slot) {
      return;
    }
    slot.dead = true;
    this.clearRelayTimer(slot);
    for (const transport of slot.iceTransports) {
      transport.removeEventListener?.(
        "selectedcandidatepairchange",
        slot.onPairChange,
      );
    }
    slot.iceTransports.clear();
    slot.pendingIce.length = 0;
    this.peers.delete(peerId);
    slot.pc.onicecandidate = null;
    slot.pc.ontrack = null;
    slot.pc.onnegotiationneeded = null;
    slot.pc.oniceconnectionstatechange = null;
    slot.pc.onconnectionstatechange = null;
    slot.pc.onsignalingstatechange = null;
    slot.pc.close();
    if (video.dropRemoteVideo(slot)) this.onRemoteVideo?.(peerId, null);
    this.onRemoteGone(peerId);
  }
}
