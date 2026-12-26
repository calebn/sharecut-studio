/**
 * One direct video connection (#6041), on either page: data only, made with
 * STUN servers alone, its offer, answer and candidates carried by the record
 * socket as `Signal` frames with the purpose `video`. It tells its owner when
 * the channel opens, what arrives, and once when the other page is gone.
 */
import { settledDirectChannel } from "../keeper/directChannelGuard";
import { flushPendingIce } from "../monitor/earlySignals";
import type { RecordSignal, SignalPayload } from "../monitor/signalBus";
import {
  DIRECT_VIDEO_LABEL,
  parseVideoFrame,
  stunOnlyConfig,
  type VideoFrame,
} from "./wire";

export const PING_MS = 5_000;
/** Pings in a row with nothing heard: the other page is gone. */
const SILENT_PINGS = 3;

export type CreatePeer = (config: RTCConfiguration) => RTCPeerConnection;

export type LinkSignals = {
  readonly iceServers: () => readonly RTCIceServer[] | undefined;
  /** Sends a `Signal`; false when the record socket is down. */
  readonly send: (payload: SignalPayload) => boolean | undefined;
  readonly createPeer?: CreatePeer;
};

export type LinkEvents = {
  readonly onOpen?: () => void;
  readonly onFrame: (frame: VideoFrame) => void;
  readonly onData?: (data: ArrayBuffer) => void;
  readonly onLost: () => void;
};

const newPeer: CreatePeer = (config) => new RTCPeerConnection(config);

export class DirectVideoLink {
  readonly pc: RTCPeerConnection;
  readonly pendingIce: RTCIceCandidateInit[] = [];
  /** Named by the offer; the answer and every candidate carry it back. */
  readonly connectionId: string;
  channel: RTCDataChannel | null = null;
  dead = false;
  /** The other page has answered, or offered: it is there. */
  heard = false;
  private readonly remoteId: string;
  private readonly signals: LinkSignals;
  private readonly events: LinkEvents;
  private queue: Promise<void> = Promise.resolve();
  private ping: ReturnType<typeof setInterval> | undefined;
  private silent = 0;

  constructor(
    remoteId: string,
    connectionId: string,
    signals: LinkSignals,
    events: LinkEvents,
  ) {
    this.remoteId = remoteId;
    this.connectionId = connectionId;
    this.signals = signals;
    this.events = events;
    this.pc = (signals.createPeer ?? newPeer)(
      stunOnlyConfig(signals.iceServers()),
    );
    this.pc.onicecandidate = ({ candidate }) => {
      if (candidate?.candidate) {
        this.signal({ candidate: candidate.toJSON() });
      }
    };
    const onState = () => {
      if (
        this.pc.connectionState === "failed" ||
        this.pc.iceConnectionState === "failed"
      ) {
        this.lose();
      }
    };
    this.pc.onconnectionstatechange = onState;
    this.pc.oniceconnectionstatechange = onState;
    this.pc.ondatachannel = ({ channel }) => {
      if (channel.label === DIRECT_VIDEO_LABEL && !this.channel) {
        this.attach(channel);
      } else {
        channel.close();
      }
    };
  }

  /** The guest's side: opens the channel and offers. Throws when the offer can't be sent. */
  async offer(): Promise<void> {
    this.attach(
      this.pc.createDataChannel(DIRECT_VIDEO_LABEL, { ordered: true }),
    );
    await this.pc.setLocalDescription(await this.pc.createOffer());
    if (!this.describe() && !this.dead) {
      throw new Error("The room's connection is down.");
    }
  }

  /** Applies the other page's offer, answer or candidate, in the order they came; one for another connection is dropped. */
  handleSignal(msg: RecordSignal): Promise<void> {
    if (msg.connection_id !== this.connectionId) return Promise.resolve();
    this.queue = this.queue
      .then(() => this.apply(msg))
      .catch(() => {
        // A description this browser can't use never leads to a connection.
        if (msg.description) this.lose();
      });
    return this.queue;
  }

  say(frame: VideoFrame): boolean {
    if (this.dead || this.channel?.readyState !== "open") return false;
    try {
      this.channel.send(JSON.stringify(frame));
      return true;
    } catch {
      return false;
    }
  }

  close(): void {
    if (this.dead) return;
    this.dead = true;
    clearInterval(this.ping);
    this.pendingIce.length = 0;
    this.pc.onicecandidate = null;
    this.pc.onconnectionstatechange = null;
    this.pc.oniceconnectionstatechange = null;
    this.pc.ondatachannel = null;
    if (this.channel) {
      this.channel.onopen = null;
      this.channel.onmessage = null;
      this.channel.onclose = null;
      this.channel.close();
    }
    this.pc.close();
  }

  private async apply(msg: RecordSignal): Promise<void> {
    if (this.dead) return;
    if (msg.candidate) {
      this.pendingIce.push(msg.candidate);
      await flushPendingIce(this);
      return;
    }
    const { description } = msg;
    if (!description) return;
    if (
      description.type === "answer" &&
      this.pc.signalingState !== "have-local-offer"
    ) {
      return;
    }
    await this.pc.setRemoteDescription(description);
    this.heard = true;
    await flushPendingIce(this);
    if (description.type !== "offer" || this.dead) return;
    await this.pc.setLocalDescription(await this.pc.createAnswer());
    this.describe();
  }

  private describe(): boolean {
    const description = this.pc.localDescription;
    if (!description || this.dead) return false;
    return this.signal({
      description: { type: description.type, sdp: description.sdp },
    });
  }

  private signal(
    rest: Pick<SignalPayload, "description" | "candidate">,
  ): boolean {
    const sent = this.signals.send({
      to: this.remoteId,
      purpose: "video",
      connection_id: this.connectionId,
      ...rest,
    });
    return sent !== false;
  }

  private attach(channel: RTCDataChannel): void {
    this.channel = channel;
    // Firefox hands over Blobs unless asked for buffers.
    channel.binaryType = "arraybuffer";
    // An engine can hand over a channel that is open already and say so again.
    const opened = () => {
      if (this.ping !== undefined) return;
      this.startPinging();
      this.events.onOpen?.();
    };
    channel.onopen = opened;
    channel.onclose = () => this.lose();
    channel.onmessage = ({ data }: MessageEvent<unknown>) => {
      this.silent = 0;
      if (data instanceof ArrayBuffer) {
        this.events.onData?.(data);
        return;
      }
      const frame = typeof data === "string" ? parseVideoFrame(data) : null;
      if (frame?.t === "ping") this.say({ t: "pong" });
      else if (frame && frame.t !== "pong") this.events.onFrame(frame);
    };
    if (channel.readyState === "open") opened();
  }

  private startPinging(): void {
    this.ping = setInterval(() => {
      this.silent += 1;
      if (this.silent >= SILENT_PINGS) this.lose();
      else this.say({ t: "ping" });
    }, PING_MS);
  }

  private lose(): void {
    if (this.dead) return;
    this.close();
    this.events.onLost();
  }
}

export type VideoPath = "direct" | "relay" | "unknown";

/** How this connection's data travels, once that has settled. */
export async function pathOf(link: DirectVideoLink): Promise<VideoPath> {
  const check = await settledDirectChannel(link.pc);
  if (check.allowed) return "direct";
  return check.reason === "relay_candidate" ? "relay" : "unknown";
}
