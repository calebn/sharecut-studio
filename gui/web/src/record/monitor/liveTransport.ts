/**
 * How the room's live audio and video travel, picked once when the room opens
 * (#6557): browser to browser (`RecordMesh`), or through the host's media
 * server (`RecordSfu`) when the host has one set up. The monitor drives both
 * the same way, so the audio graph, levels and camera tiles never know which.
 * A media server connection that fails is replaced (`sfuTransport`).
 */

import { alsoForVideo, directVideoKeys } from "../e2ee/directVideoKeys";
import { LiveE2ee } from "../e2ee/liveE2ee";
import { MESH_E2EE_ON } from "../e2ee/liveSetup";
import { E2eeRefusedError } from "../e2ee/refused";
import type { LiveVideoWant } from "../keeper/sfuReceivePolicy";
import type { RecordRole } from "../types";
import { subscribeRecordLive } from "./liveBus";
import {
  isLiveTracks,
  LIVE_CLOSED_CODE,
  LiveChannel,
  LiveRequestError,
} from "./liveChannel";
import {
  type LiveE2eeSetup,
  type LiveKeys,
  type LiveKeysDeps,
  type SendE2ee,
  startLiveKeys,
} from "./liveKeys";
import {
  type IceServerRefreshResult,
  type MeshIceDiagnostics,
  type MeshPeerRef,
  type PeerCandidatePath,
  RecordMesh,
} from "./mesh";
import type { LocalLiveVideo, RemoteVideoListener } from "./meshVideo";
import { PairWatch, STALL_RETRY_BASE_MS } from "./pairRecovery";
import { RecordSfu } from "./sfu";
import { type SignalPayload, subscribeRecordSignal } from "./signalBus";

/** `"mesh"`: browser to browser. `"sfu"`: through the host's media server. */
export type LiveMediaMode = "mesh" | "sfu";

export type LiveTransport = {
  /** Starts listening to the room; call once the local camera is set. */
  start(): void;
  setLocalStream(stream: MediaStream | null): void;
  setLocalVideo(video: LocalLiveVideo): void;
  /** Media server only: which cameras this screen shows, at which layer. */
  setVideoWants(wants: ReadonlyMap<string, LiveVideoWant> | null): void;
  setSendEnabled(enabled: boolean): void;
  /** Who else is connected, with each connection's generation. */
  syncPeers(peers: MeshPeerRef[], selfGen?: number): void;
  updateIceServers(
    servers: RTCIceServer[] | undefined,
    expiresAtMs: number | null,
  ): void;
  relink(): boolean;
  /** Mesh only: each pair's route, for the connection details panel. */
  getDiagnostics(): MeshIceDiagnostics | undefined;
  dispose(): void;
};

export type LiveTransportOpts = {
  mode: LiveMediaMode;
  localId: string;
  role: RecordRole;
  localStream: MediaStream | null;
  /** Sends a mesh `Signal`. */
  send: (payload: SignalPayload) => void;
  /** Sends a media server `Live` command; `false` when the socket is down. */
  sendLive?: (payload: Record<string, unknown>) => boolean | undefined;
  onRemoteTrack: (peerId: string, stream: MediaStream) => void;
  onRemoteGone: (peerId: string) => void;
  onRemoteVideo: RemoteVideoListener;
  onError: (err: unknown) => void;
  /** Media server only: a rebuilt connection is working. */
  onRecovered?: () => void;
  iceServers?: RTCIceServer[];
  iceExpiresAtMs?: number | null;
  refreshIceServers?: () => Promise<IceServerRefreshResult | null>;
  onCandidatePath?: (path: PeerCandidatePath) => void;
  /**
   * End-to-end encryption, with `sendE2ee` to carry its keys: through the
   * media server, and browser to browser while `MESH_E2EE_ON` is true. The
   * monitor (`useRecordMonitor`'s `e2eeFor`) starts no transport at all for
   * a room that must be encrypted and has no setup here, so neither path
   * sends or plays plain media in such a room.
   */
  e2ee?: LiveE2eeSetup;
  sendE2ee?: SendE2ee;
  /** The host only: whether each person's link has the room's keys. */
  onLinkKeys?: (participantId: string, ok: boolean) => void;
  /** The host only: a person whose page can't hear the room, and why. */
  onCantHear?: LiveKeysDeps["onCantHear"];
};

export function createLiveTransport(opts: LiveTransportOpts): LiveTransport {
  return opts.mode === "sfu" && opts.sendLive
    ? sfuTransport(opts, opts.sendLive)
    : meshTransport(opts);
}

/** The frame encryption and its key exchange, for a transport that has keys. */
function liveCrypto(opts: LiveTransportOpts, on: boolean) {
  const { e2ee: setup, sendE2ee: send } = opts;
  if (!on || !setup || !send) return null;
  const crypto = new LiveE2ee(opts.localId);
  let keys: LiveKeys | null = null;
  return {
    crypto,
    start: () => {
      keys = startLiveKeys({
        setup,
        localId: opts.localId,
        sink: alsoForVideo(crypto),
        send,
        onError: opts.onError,
        onLinkKeys: opts.onLinkKeys,
        onCantHear: opts.onCantHear,
      });
    },
    syncPeers: (ids: readonly string[]) => keys?.syncPeers(ids),
    hello: () => keys?.hello(),
    stopKeys: () => keys?.stop(),
    dispose: () => {
      crypto.dispose();
      directVideoKeys.clear();
    },
  };
}

function meshTransport(opts: LiveTransportOpts): LiveTransport {
  // Ignored while browser-to-browser encryption is off (`MESH_E2EE_ON`); the
  // monitor then starts nothing in a room that must be encrypted.
  const sealed = liveCrypto(opts, MESH_E2EE_ON);
  const mesh = new RecordMesh({
    e2ee: sealed?.crypto,
    localId: opts.localId,
    role: opts.role,
    localStream: opts.localStream,
    send: opts.send,
    iceServers: opts.iceServers,
    iceExpiresAtMs: opts.iceExpiresAtMs,
    refreshIceServers: () =>
      opts.refreshIceServers?.() ?? Promise.resolve(null),
    onCandidatePath: opts.onCandidatePath,
    onError: opts.onError,
    onRemoteTrack: opts.onRemoteTrack,
    onRemoteGone: opts.onRemoteGone,
    onRemoteVideo: opts.onRemoteVideo,
  });
  let unsubscribe = (): void => undefined;
  return {
    start: () => {
      sealed?.start();
      unsubscribe = subscribeRecordSignal((msg) => {
        void mesh.handleSignal(msg).catch(opts.onError);
      });
    },
    setLocalStream: (stream) => mesh.setLocalStream(stream),
    setLocalVideo: (video) => mesh.setLocalVideo(video),
    // Each mesh pair sends one picture sized for the room plan.
    setVideoWants: () => undefined,
    setSendEnabled: (enabled) => mesh.setSendEnabled(enabled),
    syncPeers: (peers, selfGen) => {
      sealed?.syncPeers(peers.map((peer) => peer.id));
      mesh.syncPeers(peers, selfGen);
    },
    updateIceServers: (servers, expiresAtMs) =>
      mesh.updateIceServers?.(servers, expiresAtMs),
    relink: () => {
      sealed?.hello();
      return false;
    },
    getDiagnostics: () => mesh.getDiagnostics?.(),
    dispose: () => {
      unsubscribe();
      sealed?.stopKeys();
      mesh.dispose();
      sealed?.dispose();
    },
  };
}

/** A retry can't change these answers, so they never rebuild the connection. */
const FINAL_LIVE_CODES = new Set(["live_media_off", "live_media_refused"]);

/**
 * The room through the media server. A connection that fails, or stays down as
 * long as a mesh pair may (`PairWatch`), is replaced by a new one, as on a
 * replaced room socket. Replacing it repeats, ever more slowly, until it
 * connects with its requests answered. The random extra wait keeps a room
 * whose connections dropped together from all asking the host at once.
 */
function sfuTransport(
  opts: LiveTransportOpts,
  sendLive: (payload: Record<string, unknown>) => boolean | undefined,
): LiveTransport {
  let localStream = opts.localStream;
  let localVideo: LocalLiveVideo = null;
  let videoWants: ReadonlyMap<string, LiveVideoWant> | null = null;
  let sendEnabled = true;
  let peerIds: string[] | null = null;
  let iceServers = opts.iceServers;
  const sealed = liveCrypto(opts, true);
  let recovering = false;
  let disposed = false;
  const connect = () => {
    // `started`: its first requests are all answered. `broken`: one failed.
    const state = { started: false, broken: false };
    const channel = new LiveChannel({
      send: (payload) => {
        if (sendLive(payload) === false) {
          throw new Error("The room's connection is down.");
        }
      },
    });
    const sfu = new RecordSfu({
      e2ee: sealed?.crypto,
      localId: opts.localId,
      role: opts.role,
      localStream,
      channel,
      iceServers,
      onRemoteTrack: opts.onRemoteTrack,
      onRemoteGone: opts.onRemoteGone,
      onRemoteVideo: opts.onRemoteVideo,
      onStateChange: () => review(),
      // A request that met a closed socket says nothing new: the room reopens
      // the media connection when it reconnects.
      onError: (err) => {
        const final =
          err instanceof E2eeRefusedError ||
          (err instanceof LiveRequestError && FINAL_LIVE_CODES.has(err.code));
        if (!final) {
          state.broken = true;
          review();
        }
        if (
          !(err instanceof LiveRequestError && err.code === LIVE_CLOSED_CODE)
        ) {
          opts.onError(err);
        }
      },
    });
    return { channel, sfu, state };
  };
  let media = connect();
  const watch = new PairWatch(
    () => onStall(),
    () => Math.random() * STALL_RETRY_BASE_MS,
  );
  const WATCHED = "media";
  const down = () =>
    media.sfu.link === "failed" || media.sfu.link === "disconnected";
  const review = (): void => {
    if (disposed) return;
    const { link } = media.sfu;
    const { started, broken } = media.state;
    const working = link === "connected" || (recovering && link === "idle");
    if (working && !(recovering && (!started || broken))) {
      watch.forget(WATCHED);
      if (recovering) opts.onRecovered?.();
      recovering = false;
    } else if (recovering || down()) {
      watch.arm(WATCHED);
    }
  };
  const begin = () => {
    const { sfu, state } = media;
    void sfu.start().then(() => {
      state.started = true;
      review();
    });
  };
  const close = () => {
    media.channel.dispose();
    media.sfu.dispose();
  };
  const replace = () => {
    close();
    media = connect();
    media.sfu.setSendEnabled(sendEnabled);
    media.sfu.setLocalVideo(localVideo);
    media.sfu.setVideoWants(videoWants);
    if (peerIds) media.sfu.syncPeers(peerIds);
    begin();
    sealed?.hello();
  };
  const onStall = () => {
    const { started, broken } = media.state;
    // Still asking the host, which may be slow: give it longer.
    if (!started && !broken && !down()) {
      watch.arm(WATCHED);
      return;
    }
    recovering = true;
    replace();
    watch.arm(WATCHED);
  };
  let unsubscribe = (): void => undefined;
  return {
    start: () => {
      sealed?.start();
      unsubscribe = subscribeRecordLive((msg) => {
        if (!media.channel.handleFrame(msg) && isLiveTracks(msg)) {
          media.sfu.handleLiveTracks(msg);
        }
      });
      begin();
    },
    setLocalStream: (stream) => {
      localStream = stream;
      media.sfu.setLocalStream(stream);
    },
    setLocalVideo: (video) => {
      localVideo = video;
      media.sfu.setLocalVideo(video);
    },
    setVideoWants: (wants) => {
      videoWants = wants;
      media.sfu.setVideoWants(wants);
    },
    setSendEnabled: (enabled) => {
      sendEnabled = enabled;
      media.sfu.setSendEnabled(enabled);
    },
    syncPeers: (peers) => {
      peerIds = peers.map((peer) => peer.id);
      sealed?.syncPeers(peerIds);
      media.sfu.syncPeers(peerIds);
    },
    // The media server connection keeps the servers it opened with.
    updateIceServers: (servers) => {
      iceServers = servers ?? iceServers;
    },
    relink: () => {
      // The wait belongs to the connection being replaced.
      watch.forget(WATCHED);
      replace();
      review();
      return true;
    },
    getDiagnostics: () => undefined,
    dispose: () => {
      disposed = true;
      watch.forget(WATCHED);
      unsubscribe();
      sealed?.stopKeys();
      close();
      sealed?.dispose();
    },
  };
}
