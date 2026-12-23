import { useSyncExternalStore } from "react";
import { type LiveVideoWant, sameVideoWants } from "../keeper/sfuReceivePolicy";
import type { LocalLiveVideo } from "./meshVideo";

/**
 * Hands live room video between the camera panel and the monitor mesh
 * (`VID-16`). The panel owns the camera and the room plan; the mesh owns the
 * peer connections. A page holds one Record room, so one bridge serves it.
 */

type Listener = () => void;

let localVideo: LocalLiveVideo = null;
const localListeners = new Set<Listener>();

let videoWants: ReadonlyMap<string, LiveVideoWant> | null = null;
const wantListeners = new Set<Listener>();

let remoteVideo: ReadonlyMap<string, MediaStream> = new Map();
const remoteListeners = new Set<Listener>();

function notify(listeners: Set<Listener>): void {
  for (const listener of [...listeners]) listener();
}

/** The camera the panel offers to peers, or `null` for audio only. */
export function setLocalLiveVideo(next: LocalLiveVideo): void {
  if (localVideo === next) return;
  localVideo = next;
  notify(localListeners);
}

export function getLocalLiveVideo(): LocalLiveVideo {
  return localVideo;
}

export function subscribeLocalLiveVideo(listener: Listener): () => void {
  localListeners.add(listener);
  return () => {
    localListeners.delete(listener);
  };
}

/**
 * Which layer of each person's camera this screen shows through the media
 * server (`null`: every camera, full size). The mesh ignores it.
 */
export function setLiveVideoWants(
  next: ReadonlyMap<string, LiveVideoWant> | null,
): void {
  if (sameVideoWants(videoWants, next)) return;
  videoWants = next;
  notify(wantListeners);
}

export function getLiveVideoWants(): ReadonlyMap<string, LiveVideoWant> | null {
  return videoWants;
}

export function subscribeLiveVideoWants(listener: Listener): () => void {
  wantListeners.add(listener);
  return () => {
    wantListeners.delete(listener);
  };
}

/** A peer's camera stream as the mesh reports it (`null`: none showing). */
export function setRemoteLiveVideo(
  peerId: string,
  stream: MediaStream | null,
): void {
  if ((remoteVideo.get(peerId) ?? null) === stream) return;
  const next = new Map(remoteVideo);
  if (stream) next.set(peerId, stream);
  else next.delete(peerId);
  remoteVideo = next;
  notify(remoteListeners);
}

/** Forgets every peer's camera, as when the monitor stops. */
export function clearRemoteLiveVideo(): void {
  if (remoteVideo.size === 0) return;
  remoteVideo = new Map();
  notify(remoteListeners);
}

function subscribeRemote(listener: Listener): () => void {
  remoteListeners.add(listener);
  return () => {
    remoteListeners.delete(listener);
  };
}

function remoteSnapshot(): ReadonlyMap<string, MediaStream> {
  return remoteVideo;
}

/** Peers' camera streams by participant id. */
export function useRemoteLiveVideo(): ReadonlyMap<string, MediaStream> {
  return useSyncExternalStore(subscribeRemote, remoteSnapshot, remoteSnapshot);
}

/** Test reset: drops the camera offer and every peer's stream. */
export function resetLiveVideoBridge(): void {
  localVideo = null;
  videoWants = null;
  remoteVideo = new Map();
  notify(localListeners);
  notify(wantListeners);
  notify(remoteListeners);
}
