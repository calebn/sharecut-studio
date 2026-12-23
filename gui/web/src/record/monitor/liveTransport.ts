/**
 * How the room's live audio and video travel, picked once when the room opens
 * (#6557): browser to browser (`RecordMesh`), or through the host's media
 * server (`RecordSfu`) when the host has one set up. The monitor drives both
 * the same way, so the audio graph, levels and camera tiles never know which.
 */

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
  type IceServerRefreshResult,
  type MeshIceDiagnostics,
  type MeshPeerRef,
  type PeerCandidatePath,
  RecordMesh,
} from "./mesh";
import type { LocalLiveVideo, RemoteVideoListener } from "./meshVideo";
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
  iceServers?: RTCIceServer[];
  iceExpiresAtMs?: number | null;
  refreshIceServers?: () => Promise<IceServerRefreshResult | null>;
  onCandidatePath?: (path: PeerCandidatePath) => void;
};

export function createLiveTransport(opts: LiveTransportOpts): LiveTransport {
  return opts.mode === "sfu" && opts.sendLive
    ? sfuTransport(opts, opts.sendLive)
    : meshTransport(opts);
}

function meshTransport(opts: LiveTransportOpts): LiveTransport {
  const mesh = new RecordMesh({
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
      unsubscribe = subscribeRecordSignal((msg) => {
        void mesh.handleSignal(msg).catch(opts.onError);
      });
    },
    setLocalStream: (stream) => mesh.setLocalStream(stream),
    setLocalVideo: (video) => mesh.setLocalVideo(video),
    // Each mesh pair sends one picture sized for the room plan.
    setVideoWants: () => undefined,
    setSendEnabled: (enabled) => mesh.setSendEnabled(enabled),
    syncPeers: (peers, selfGen) => mesh.syncPeers(peers, selfGen),
    updateIceServers: (servers, expiresAtMs) =>
      mesh.updateIceServers?.(servers, expiresAtMs),
    getDiagnostics: () => mesh.getDiagnostics?.(),
    dispose: () => {
      unsubscribe();
      mesh.dispose();
    },
  };
}

function sfuTransport(
  opts: LiveTransportOpts,
  sendLive: (payload: Record<string, unknown>) => boolean | undefined,
): LiveTransport {
  const channel = new LiveChannel({
    send: (payload) => {
      if (sendLive(payload) === false) {
        throw new Error("The room's connection is down.");
      }
    },
  });
  const sfu = new RecordSfu({
    localId: opts.localId,
    role: opts.role,
    localStream: opts.localStream,
    channel,
    iceServers: opts.iceServers,
    onRemoteTrack: opts.onRemoteTrack,
    onRemoteGone: opts.onRemoteGone,
    onRemoteVideo: opts.onRemoteVideo,
    // A request that met a closed socket says nothing new: the room reopens
    // the media connection when it reconnects.
    onError: (err) => {
      if (!(err instanceof LiveRequestError && err.code === LIVE_CLOSED_CODE)) {
        opts.onError(err);
      }
    },
  });
  let unsubscribe = (): void => undefined;
  return {
    start: () => {
      unsubscribe = subscribeRecordLive((msg) => {
        if (!channel.handleFrame(msg) && isLiveTracks(msg)) {
          sfu.handleLiveTracks(msg);
        }
      });
      void sfu.start();
    },
    setLocalStream: (stream) => sfu.setLocalStream(stream),
    setLocalVideo: (video) => sfu.setLocalVideo(video),
    setVideoWants: (wants) => sfu.setVideoWants(wants),
    setSendEnabled: (enabled) => sfu.setSendEnabled(enabled),
    syncPeers: (peers) => sfu.syncPeers(peers.map((peer) => peer.id)),
    // The media server connection keeps the servers it opened with.
    updateIceServers: () => undefined,
    getDiagnostics: () => undefined,
    dispose: () => {
      unsubscribe();
      channel.dispose();
      sfu.dispose();
    },
  };
}
