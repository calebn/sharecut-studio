import type * as video from "./meshVideo";
import type { EventListenerTarget } from "./networkChange";

/** What the mesh holds for one pair. */
export type PeerSlot = {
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
