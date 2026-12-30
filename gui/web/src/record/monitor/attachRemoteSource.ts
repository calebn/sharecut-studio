import type { MixMinusGraph } from "../../audio/mixMinus";

export function attachRemoteSource(
  graph: MixMinusGraph,
  sources: Map<string, AudioNode>,
  peerId: string,
  source: AudioNode,
  muted: boolean,
): void {
  const prior = sources.get(peerId);
  if (prior && prior !== source) {
    try {
      prior.disconnect();
    } catch {
      // already disconnected
    }
  }
  sources.set(peerId, source);
  graph.addRemote(peerId, source);
  graph.setRemoteMuted(peerId, muted);
}
