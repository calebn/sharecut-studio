/**
 * How the connections the host's page receives on are doing, for the host's computer to slow
 * the video it downloads when the live call suffers (#6521).
 */

/** One receiving connection and its statistics. */
export type LinkStats = {
  readonly id: string;
  readonly report: RTCStatsReport;
};

/** Running totals of a connection; a health report is the difference of two. */
export type LinkTotals = {
  readonly rttMs: number | null;
  readonly jitterDelaySec: number;
  readonly jitterEmitted: number;
  readonly lost: number;
  readonly received: number;
  readonly concealed: number;
  readonly samples: number;
};

export type LinkHealth = {
  readonly id: string;
  readonly delay_ms: number | null;
  /** Shares of the audio packets and samples, 0 to 1. */
  readonly lost: number;
  readonly concealed: number;
};

/** The statistics of each of these connections. */
export async function readLinkStats(
  links: readonly (readonly [string, RTCPeerConnection])[],
): Promise<LinkStats[]> {
  const read = links.map(async ([id, pc]) =>
    typeof pc.getStats === "function"
      ? [{ id, report: await pc.getStats() }]
      : [],
  );
  return (await Promise.all(read)).flat();
}

type Stat = Record<string, unknown>;

const num = (stat: Stat, key: string): number =>
  typeof stat[key] === "number" ? (stat[key] as number) : 0;

export function linkTotals(report: RTCStatsReport): LinkTotals {
  const stats: Stat[] = [];
  report.forEach((stat: Stat) => {
    stats.push(stat);
  });
  const selected = new Set(
    stats
      .filter((stat) => stat.type === "transport")
      .map((stat) => stat.selectedCandidatePairId),
  );
  const pair =
    stats.find((stat) => selected.has(stat.id)) ??
    stats.find(
      (stat) =>
        stat.type === "candidate-pair" &&
        stat.nominated === true &&
        stat.state === "succeeded",
    );
  const audio = stats.filter(
    (stat) => stat.type === "inbound-rtp" && stat.kind === "audio",
  );
  const sum = (key: string) =>
    audio.reduce((total, stat) => total + num(stat, key), 0);
  return {
    rttMs:
      typeof pair?.currentRoundTripTime === "number"
        ? pair.currentRoundTripTime * 1000
        : null,
    jitterDelaySec: sum("jitterBufferDelay"),
    jitterEmitted: sum("jitterBufferEmittedCount"),
    lost: sum("packetsLost"),
    received: sum("packetsReceived"),
    // Silence filled in for someone muted is not heard as a fault.
    concealed: sum("concealedSamples") - sum("silentConcealedSamples"),
    samples: sum("totalSamplesReceived"),
  };
}

const share = (part: number, whole: number): number =>
  whole > 0 ? Math.min(1, Math.max(0, part / whole)) : 0;

/** What happened on a connection between two readings. */
export function linkHealth(
  id: string,
  before: LinkTotals,
  after: LinkTotals,
): LinkHealth {
  const emitted = after.jitterEmitted - before.jitterEmitted;
  const waited = after.jitterDelaySec - before.jitterDelaySec;
  const lost = after.lost - before.lost;
  return {
    id,
    // Both parts or none: the least delay is what a link is judged against.
    delay_ms:
      after.rttMs === null || emitted <= 0 || waited <= 0
        ? null
        : after.rttMs + (waited / emitted) * 1000,
    lost: share(lost, lost + (after.received - before.received)),
    concealed: share(
      after.concealed - before.concealed,
      after.samples - before.samples,
    ),
  };
}
