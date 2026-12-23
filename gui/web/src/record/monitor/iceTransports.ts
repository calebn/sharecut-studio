import type { EventListenerTarget } from "./networkChange";

type TransportCarrier = {
  transport?: { iceTransport?: EventListenerTarget | null } | null;
};

type PeerWithTransports = RTCPeerConnection & {
  sctp?: TransportCarrier | null;
  getTransceivers?: () => Array<{
    sender?: TransportCarrier | null;
    receiver?: TransportCarrier | null;
  }>;
  getReceivers?: () => TransportCarrier[];
};

export function watchIceTransports(
  peer: RTCPeerConnection,
  watched: Set<EventListenerTarget>,
  onPairChange: () => void,
): void {
  const pc = peer as PeerWithTransports;
  const carriers: Array<TransportCarrier | null | undefined> = [
    pc.sctp,
    ...((pc.getSenders?.() ?? []) as TransportCarrier[]),
    ...(pc.getReceivers?.() ?? []),
    ...(pc.getTransceivers?.() ?? []).flatMap((t) => [t.sender, t.receiver]),
  ];
  for (const carrier of carriers) {
    const transport = carrier?.transport?.iceTransport;
    if (transport?.addEventListener && !watched.has(transport)) {
      transport.addEventListener("selectedcandidatepairchange", onPairChange);
      watched.add(transport);
    }
  }
}
