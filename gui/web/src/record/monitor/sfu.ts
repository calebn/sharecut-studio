/**
 * The room's live audio and video through the host's media server (#6557).
 *
 * One peer connection to the media server carries everything: this person's
 * microphone and camera go up once, and each other person's tracks come down.
 * The host makes every media server call for this browser through
 * `LiveChannel`, so the browser never holds a server credential or another
 * person's session. The mesh (`mesh.ts`) stays the room's transport when no
 * media server is configured; the room picks one when it opens.
 *
 * Publishing: add a send-only transceiver, offer, `publish`, take the answer.
 * Receiving: `pull` the tracks someone published, take the server's offer,
 * answer, then `answer` so the server applies it. A `LiveTracks` event says
 * when someone's published tracks change, so their tracks are pulled or
 * dropped. All negotiation runs one step at a time.
 *
 * Receiving video follows what this screen shows (`setVideoWants`): a camera
 * comes in on the layer its tile needs, small tiles take the small picture,
 * and a camera the screen doesn't show is never pulled.
 */

import type { LinkStats } from "../callHealth";
import {
  type FrameE2ee,
  hideAudioLevels,
  preferE2eeCodecs,
  sealsWhatWasAgreed,
  withoutAudioLevels,
} from "../e2ee/liveE2ee";
import { E2eeRefusedError } from "../e2ee/refused";
import { SFU_SMALL_LAYER_DIVISOR } from "../keeper/liveVideoPolicy";
import type { LiveVideoWant } from "../keeper/sfuReceivePolicy";
import type { RecordRole } from "../types";
import {
  type LiveChannel,
  type LiveReply,
  LiveRequestError,
  type LiveRevisions,
  type LiveTrack,
  type LiveTracksEvent,
} from "./liveChannel";
import type { LocalLiveVideo, RemoteVideoListener } from "./meshVideo";
import { scaleDownFor } from "./meshVideo";

export const MIC_TRACK = "mic";
export const CAMERA_TRACK = "cam";
/** Camera layers: the full picture and a quarter-size one for small tiles. */
export const LAYER_FULL = "f";
export const LAYER_SMALL = "s";
export const GONE_CODE = "live_track_gone";

export type SfuPeerFactory = (config: RTCConfiguration) => RTCPeerConnection;

export type RecordSfuOpts = {
  localId: string;
  role: RecordRole;
  localStream: MediaStream | null;
  channel: Pick<LiveChannel, "request">;
  onRemoteTrack: (peerId: string, stream: MediaStream) => void;
  onRemoteGone: (peerId: string) => void;
  onRemoteVideo?: RemoteVideoListener;
  onError?: (err: unknown) => void;
  /** The connection's state changed; read `link`. */
  onStateChange?: () => void;
  iceServers?: RTCIceServer[];
  createPeer?: SfuPeerFactory;
  /**
   * End-to-end encryption for every track sent and received. A track it can't
   * be put on is neither sent nor played.
   */
  e2ee?: SfuE2ee;
  /** Test seam: browsers build a `MediaStream`. */
  makeStream?: (tracks: MediaStreamTrack[]) => MediaStream;
};

type Received = { peerId: string; name: string; revision?: number };

/** What the connection needs of `LiveE2ee`. */
export type SfuE2ee = FrameE2ee;

export class RecordSfu {
  private readonly localId: string;
  private readonly role: RecordRole;
  private readonly channel: Pick<LiveChannel, "request">;
  private readonly onRemoteTrack: RecordSfuOpts["onRemoteTrack"];
  private readonly onRemoteGone: RecordSfuOpts["onRemoteGone"];
  private readonly onRemoteVideo?: RemoteVideoListener;
  private readonly onError?: (err: unknown) => void;
  private readonly makeStream: (tracks: MediaStreamTrack[]) => MediaStream;
  private readonly e2ee: SfuE2ee | null;
  /** Encrypted, on an engine that couldn't leave the audio level header out by itself. */
  private stripLevels = false;
  private readonly pc: RTCPeerConnection;
  private chain: Promise<void> = Promise.resolve();
  private closed = false;
  private localStream: MediaStream | null;
  private localVideo: LocalLiveVideo = null;
  private sendEnabled = true;
  /** This person's tracks on the server, by short name. */
  private readonly sending = new Map<string, RTCRtpTransceiver>();
  /** Tracks received from others, by transceiver mid. */
  private readonly received = new Map<string, Received>();
  /** Mids whose receiver already carries the decrypting transform. */
  private readonly sealed = new Set<string>();
  /** Tracks the server agreed a codec for that encryption can't seal. */
  private readonly refusedCodec = new Set<string>();
  /** What each other person publishes, as the room last said. */
  private readonly offered = new Map<string, Map<string, number>>();
  /** Who is in the room; tracks of anyone else are never pulled. */
  private roster: Set<string> | null = null;
  private readonly audioOf = new Set<string>();
  private readonly videoOf = new Set<string>();
  /** Which cameras this screen shows, at which layer (`null`: all, full). */
  private wants: ReadonlyMap<string, LiveVideoWant> | null = null;
  /** The layer each received camera was last asked for, by person. */
  private readonly layerOf = new Map<string, string>();

  constructor(opts: RecordSfuOpts) {
    this.localId = opts.localId;
    this.role = opts.role;
    this.channel = opts.channel;
    this.localStream = opts.localStream;
    this.onRemoteTrack = opts.onRemoteTrack;
    this.onRemoteGone = opts.onRemoteGone;
    this.onRemoteVideo = opts.onRemoteVideo;
    this.onError = opts.onError;
    this.makeStream = opts.makeStream ?? ((tracks) => new MediaStream(tracks));
    this.e2ee = opts.e2ee ?? null;
    const createPeer =
      opts.createPeer ?? ((config) => new RTCPeerConnection(config));
    this.pc = createPeer({
      iceServers: opts.iceServers ?? [],
      bundlePolicy: "max-bundle",
      ...this.e2ee?.peerConfig,
    });
    this.pc.ontrack = (ev) => this.onTrack(ev);
    this.pc.onconnectionstatechange = () => {
      if (!this.closed) opts.onStateChange?.();
    };
  }

  /** The connection's state, or `"idle"` while there is nothing to connect. */
  get link(): RTCPeerConnectionState | "idle" {
    if (!this.pc.localDescription) return "idle";
    const state = this.pc.connectionState;
    return state === "new" ? "connecting" : state;
  }

  /** The one connection's statistics, or none while it isn't connected. */
  async linkStats(): Promise<LinkStats[]> {
    if (this.link !== "connected") return [];
    return [{ id: "media", report: await this.pc.getStats() }];
  }

  /** Publishes what this person has and pulls what the room already publishes. */
  start(): Promise<void> {
    this.publishLocal();
    return this.enqueue(async () => {
      const reply = await this.channel.request("list");
      for (const [peerId, tracks] of Object.entries(reply.published ?? {})) {
        if (peerId !== this.localId) this.offer(peerId, tracks);
      }
      // Each on its own, so one person who can't be pulled leaves the rest on.
      for (const peerId of this.offered.keys()) {
        await this.syncPeer(peerId).catch((err) => this.report(err));
      }
    });
  }

  setLocalStream(stream: MediaStream | null): void {
    this.localStream = stream;
    this.publishLocal();
  }

  /** Sends a camera (`null`: audio only) at the plan's caps. */
  setLocalVideo(next: LocalLiveVideo): void {
    this.localVideo = next;
    this.publishLocal();
  }

  /** Mutes this person's microphone on the server without renegotiating. */
  setSendEnabled(enabled: boolean): void {
    this.sendEnabled = enabled;
    this.applySendEnabled();
  }

  /** Who is in the room: anyone gone is dropped at once. */
  syncPeers(peerIds: string[]): void {
    this.roster = new Set(peerIds.filter((id) => id !== this.localId));
    for (const peerId of [...this.offered.keys()]) {
      if (!this.roster.has(peerId)) {
        this.offered.delete(peerId);
        void this.enqueue(() => this.syncPeer(peerId));
      }
    }
    for (const peerId of this.roster) {
      if (this.offered.has(peerId)) {
        void this.enqueue(() => this.syncPeer(peerId));
      }
    }
  }

  /** Someone's published tracks changed. */
  handleLiveTracks(event: LiveTracksEvent): void {
    if (this.closed || event.participant_id === this.localId) return;
    this.offer(event.participant_id, event.tracks);
    void this.enqueue(() => this.syncPeer(event.participant_id));
  }

  private offer(peerId: string, tracks: LiveRevisions): void {
    this.offered.set(peerId, new Map(Object.entries(tracks)));
  }

  /**
   * Which cameras this screen shows and at which layer. Someone it leaves out
   * is off: their camera is dropped, or never pulled. `null` takes every
   * camera at full size.
   */
  setVideoWants(wants: ReadonlyMap<string, LiveVideoWant> | null): void {
    this.wants = wants;
    for (const peerId of this.offered.keys()) {
      void this.enqueue(() => this.syncPeer(peerId));
    }
  }

  /** Switches a person's camera to the full or the small layer. */
  setLayer(peerId: string, rid: string): Promise<void> {
    return this.enqueue(() => this.applyLayer(peerId, rid));
  }

  dispose(): void {
    if (this.closed) return;
    this.closed = true;
    for (const peerId of this.audioOf) this.onRemoteGone(peerId);
    for (const peerId of this.videoOf) this.onRemoteVideo?.(peerId, null);
    this.audioOf.clear();
    this.videoOf.clear();
    this.received.clear();
    this.sealed.clear();
    this.layerOf.clear();
    try {
      this.pc.close();
    } catch {
      // already closed
    }
  }

  // --- negotiation -----------------------------------------------------------------

  private enqueue(step: () => Promise<void>): Promise<void> {
    const run = this.chain.then(async () => {
      if (this.closed) return;
      await step().catch((err) => this.report(err));
    });
    this.chain = run;
    return run;
  }

  private report(err: unknown): void {
    if (!this.closed) this.onError?.(err);
  }

  private publishLocal(): void {
    if (this.role === "producer") return; // producers only watch and listen
    void this.enqueue(async () => {
      // Each on its own, so a refused microphone doesn't keep the camera off.
      const mic = this.localStream?.getAudioTracks()[0] ?? null;
      await this.sendReporting(MIC_TRACK, mic);
      const camera = this.localVideo?.track ?? null;
      await this.sendReporting(CAMERA_TRACK, camera);
      this.applySendEnabled();
    });
  }

  private async sendReporting(
    name: string,
    track: MediaStreamTrack | null,
  ): Promise<void> {
    await this.send(name, track).catch((err) => this.report(err));
  }

  private async send(
    name: string,
    track: MediaStreamTrack | null,
  ): Promise<void> {
    const held = this.sending.get(name);
    if (held && !track && name === CAMERA_TRACK) {
      // The camera went off: stop publishing it, so the room hears it stopped.
      await this.unpublish(name, held);
      return;
    }
    if (held) {
      // A new microphone or camera: the same track on the server, no negotiation.
      if (held.sender.track !== track) await held.sender.replaceTrack(track);
      if (track && name === CAMERA_TRACK) await this.applyCameraCaps(held);
      return;
    }
    if (!track) return;
    // Refused once on this connection: publishing again would only flicker.
    if (this.refusedCodec.has(name)) return;
    const transceiver = this.pc.addTransceiver(track, {
      direction: "sendonly",
      sendEncodings:
        name === CAMERA_TRACK ? this.cameraLayers(track) : undefined,
    });
    const media = name === CAMERA_TRACK ? "video" : "audio";
    let pinned = false;
    try {
      if (this.e2ee) pinned = preferE2eeCodecs(transceiver, media);
      if (this.e2ee && media === "audio" && !hideAudioLevels(transceiver)) {
        // No control over the extensions: every offer from now on drops them.
        this.stripLevels = true;
      }
      if (
        this.e2ee &&
        !this.e2ee.attachSender(transceiver.sender, media, pinned)
      ) {
        throw new E2eeRefusedError("encryption could not be put on the track");
      }
      await this.setLocal(await this.pc.createOffer());
      const mid = transceiver.mid;
      const sdp = this.pc.localDescription?.sdp;
      if (!mid || !sdp) throw new Error("the browser gave the track no mid");
      const reply = await this.channel.request("publish", {
        offer: sdp,
        tracks: [{ mid, name }],
      });
      if (reply.sdp_type !== "answer" || !reply.sdp) {
        throw new Error("the media server sent no answer");
      }
      await this.pc.setRemoteDescription({ type: "answer", sdp: reply.sdp });
    } catch (err) {
      // Back to a stable connection without the half-made track; the next change retries.
      await this.rollback();
      stopQuietly(transceiver);
      throw err;
    }
    if (this.e2ee && !sealsWhatWasAgreed(transceiver.sender, media, pinned)) {
      // Every frame would be dropped: say so rather than send silence.
      this.refusedCodec.add(name);
      await this.unpublish(name, transceiver);
      throw new E2eeRefusedError(
        "the media server agreed a codec encryption can't seal",
      );
    }
    this.sending.set(name, transceiver);
  }

  private async unpublish(
    name: string,
    transceiver: RTCRtpTransceiver,
  ): Promise<void> {
    this.sending.delete(name);
    const mid = transceiver.mid;
    stopQuietly(transceiver);
    if (!mid) return;
    try {
      await this.channel.request("close", { mids: [mid] });
    } catch (err) {
      if (!(err instanceof LiveRequestError)) throw err;
    }
  }

  /**
   * Sets an offer or an answer, without the audio level header on the audio
   * sent where the engine couldn't leave it out itself (an answer too: the
   * engine doesn't remember an earlier edit, and the server's offer may
   * describe the microphone again). An engine that refuses the edit takes
   * its own description.
   */
  private async setLocal(desc: RTCSessionDescriptionInit): Promise<void> {
    if (this.stripLevels && desc.sdp && desc.type !== "rollback") {
      try {
        await this.pc.setLocalDescription({
          type: desc.type,
          sdp: withoutAudioLevels(desc.sdp),
        });
        return;
      } catch {
        // Refused: the level header goes out as before (docs/record-sfu.md).
      }
    }
    await this.pc.setLocalDescription(desc);
  }

  private async rollback(): Promise<void> {
    if (this.closed || this.pc.signalingState === "stable") return;
    try {
      await this.pc.setLocalDescription({ type: "rollback" });
    } catch {
      // Nothing to roll back.
    }
  }

  private cameraLayers(track: MediaStreamTrack): RTCRtpEncodingParameters[] {
    const caps = this.localVideo?.caps;
    const full = caps ? scaleDownFor(track, caps.maxHeight) : 1;
    const rate = caps
      ? {
          maxBitrate: Math.floor(caps.maxBitrateBps),
          maxFramerate: caps.maxFramerate,
        }
      : null;
    const small = caps
      ? {
          maxBitrate: Math.floor(caps.maxBitrateBps / SFU_SMALL_LAYER_DIVISOR),
          maxFramerate: caps.maxFramerate,
        }
      : null;
    return [
      { rid: LAYER_FULL, scaleResolutionDownBy: full, ...rate },
      { rid: LAYER_SMALL, scaleResolutionDownBy: full * 2, ...small },
    ];
  }

  private async applyCameraCaps(transceiver: RTCRtpTransceiver): Promise<void> {
    const sender = transceiver.sender;
    const track = sender.track;
    if (!track || typeof sender.getParameters !== "function") return;
    const params = sender.getParameters();
    const wanted = this.cameraLayers(track);
    params.encodings = (params.encodings ?? []).map((enc, i) => ({
      ...enc,
      ...(wanted[i] ?? {}),
    }));
    try {
      await sender.setParameters(params);
    } catch {
      // An engine that refuses new caps keeps sending at the old ones.
    }
  }

  private applySendEnabled(): void {
    const enabled = this.sendEnabled && this.role !== "producer";
    const mic = this.sending.get(MIC_TRACK)?.sender.track;
    if (mic) mic.enabled = enabled;
  }

  /** The camera layer this screen wants of `peerId`, or `null` for none. */
  private cameraRid(peerId: string): string | null {
    if (this.wants === null) return LAYER_FULL;
    const want = this.wants.get(peerId) ?? "off";
    if (want === "off") return null;
    return want === "small" ? LAYER_SMALL : LAYER_FULL;
  }

  private async applyLayer(peerId: string, rid: string): Promise<void> {
    if (this.layerOf.get(peerId) === rid) return;
    for (const [mid, got] of this.received) {
      if (got.peerId === peerId && got.name === CAMERA_TRACK) {
        try {
          await this.channel.request("layer", { mid, rid });
        } catch (err) {
          // Their camera ended before the room said so: its LiveTracks drops it.
          if (err instanceof LiveRequestError) return;
          throw err;
        }
        this.layerOf.set(peerId, rid);
      }
    }
  }

  /** Pulls what this person publishes and isn't received yet; drops what stopped. */
  private async syncPeer(peerId: string): Promise<void> {
    const inRoom = this.roster === null || this.roster.has(peerId);
    const rid = this.cameraRid(peerId);
    const wanted = new Map(inRoom ? this.offered.get(peerId) : []);
    if (rid === null) wanted.delete(CAMERA_TRACK);
    const have = new Map<string, string>(); // name -> mid
    const stopped: Array<[string, string]> = [];
    for (const [mid, got] of this.received) {
      if (got.peerId !== peerId) continue;
      if (wanted.get(got.name) === got.revision) have.set(got.name, mid);
      else stopped.push([got.name, mid]);
    }
    if (stopped.length > 0) await this.stopReceiving(peerId, stopped);
    const missing = [...wanted.keys()].filter((name) => !have.has(name));
    if (this.wants === null) {
      // Nothing says which layer: everything in one pull, at the server's default.
      if (missing.length > 0) await this.receive(peerId, missing);
      // A camera a small tile took goes back to the full picture.
      if (have.has(CAMERA_TRACK) && this.layerOf.has(peerId)) {
        await this.applyLayer(peerId, LAYER_FULL);
      }
      return;
    }
    const sound = missing.filter((name) => name !== CAMERA_TRACK);
    if (sound.length > 0) await this.receive(peerId, sound);
    if (rid === null) return;
    if (missing.includes(CAMERA_TRACK)) {
      // The camera comes on its own, already on the layer its tile needs.
      if (await this.receive(peerId, [CAMERA_TRACK], rid)) {
        this.layerOf.set(peerId, rid);
      }
    } else if (have.has(CAMERA_TRACK)) {
      await this.applyLayer(peerId, rid);
    }
  }

  /** True once the server holds the pulled tracks for this browser. */
  private async receive(
    peerId: string,
    names: string[],
    rid?: string,
  ): Promise<boolean> {
    let reply: LiveReply;
    const revisions = this.offered.get(peerId);
    try {
      reply = await this.channel.request("pull", {
        tracks: names.map((name) => ({ participant_id: peerId, name })),
        ...(rid ? { rid } : {}),
      });
    } catch (err) {
      // They stopped between the room's word and this request: nothing to do.
      if (err instanceof LiveRequestError && err.code === GONE_CODE) {
        return false;
      }
      throw err;
    }
    // Known before the offer lands, so each arriving track finds its person.
    const mids = (reply.tracks ?? []).map((track) =>
      this.noteReceived(track, peerId, revisions?.get(track.name)),
    );
    if (reply.sdp_type !== "offer" || !reply.sdp) return mids.length > 0;
    try {
      await this.pc.setRemoteDescription({ type: "offer", sdp: reply.sdp });
      await this.setLocal(await this.pc.createAnswer());
      const sdp = this.pc.localDescription?.sdp;
      if (!sdp) throw new Error("the browser made no answer");
      await this.channel.request("answer", { answer: sdp });
    } catch (err) {
      // Forget them, so the next word from the room pulls them again.
      const held = mids.filter((mid): mid is string => mid !== null);
      for (const mid of held) {
        this.received.delete(mid);
        this.sealed.delete(mid);
      }
      await this.rollback();
      if (held.length > 0) {
        await this.channel
          .request("close", { mids: held })
          .catch(() => undefined);
      }
      throw err;
    }
    return true;
  }

  private noteReceived(
    track: LiveTrack,
    peerId: string,
    revision: number | undefined,
  ): string | null {
    if (!track.mid) return null;
    this.received.set(track.mid, {
      peerId: track.participant_id ?? peerId,
      name: track.name,
      revision,
    });
    return track.mid;
  }

  private async stopReceiving(
    peerId: string,
    stopped: Array<[string, string]>,
  ): Promise<void> {
    const mids = stopped.map(([, mid]) => mid);
    for (const mid of mids) {
      this.received.delete(mid);
      this.sealed.delete(mid);
      // The server closes them without renegotiating, so stop them here too.
      const transceiver = this.pc
        .getTransceivers?.()
        .find((t) => t.mid === mid);
      if (transceiver) stopQuietly(transceiver);
    }
    for (const [name] of stopped) {
      if (name === MIC_TRACK && this.audioOf.delete(peerId)) {
        this.onRemoteGone(peerId);
      }
      if (name === CAMERA_TRACK) {
        this.layerOf.delete(peerId);
        if (this.videoOf.delete(peerId)) this.onRemoteVideo?.(peerId, null);
      }
    }
    try {
      await this.channel.request("close", { mids });
    } catch (err) {
      // The server already let go of them (they left): nothing more to close.
      if (!(err instanceof LiveRequestError)) throw err;
    }
  }

  private attachReceiver(
    ev: RTCTrackEvent,
    peerId: string,
    kind: "audio" | "video",
  ): boolean {
    try {
      return this.e2ee?.attachReceiver(ev.receiver, peerId, kind) ?? true;
    } catch {
      return false;
    }
  }

  private onTrack(ev: RTCTrackEvent): void {
    if (this.closed) return;
    const mid = ev.transceiver?.mid;
    const got = mid ? this.received.get(mid) : undefined;
    if (!mid || !got) return;
    const kind = ev.track.kind === "video" ? "video" : "audio";
    if (this.e2ee && !this.sealed.has(mid)) {
      if (!this.attachReceiver(ev, got.peerId, kind)) {
        // Never played; forgotten, so the next word from the room pulls it again.
        this.received.delete(mid);
        if (ev.transceiver) stopQuietly(ev.transceiver);
        // After the answer this arrived inside, so the server sees them in order.
        void this.enqueue(() =>
          this.channel.request("close", { mids: [mid] }).then(
            () => undefined,
            () => undefined,
          ),
        );
        this.onError?.(
          new E2eeRefusedError("encryption could not be put on a track"),
        );
        return;
      }
      this.sealed.add(mid);
    }
    const stream = this.makeStream([ev.track]);
    if (ev.track.kind === "audio") {
      this.audioOf.add(got.peerId);
      this.onRemoteTrack(got.peerId, stream);
    } else if (ev.track.kind === "video") {
      this.videoOf.add(got.peerId);
      this.onRemoteVideo?.(got.peerId, stream);
    }
  }
}

function stopQuietly(transceiver: RTCRtpTransceiver): void {
  try {
    transceiver.stop?.();
  } catch {
    // Already stopped, or the connection closed.
  }
}
