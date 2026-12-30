import { describe, expect, it } from "vitest";
import type {
  TunnelLimit,
  TunnelReasonCode,
  TunnelReasonKind,
  TunnelState,
  TunnelStatus,
} from "../../types/tunnel";
import {
  retryAtClock,
  retryCountdown,
  tunnelStatusCopy,
} from "./tunnelStatusCopy";

function status(
  state: TunnelState,
  reasonKind: TunnelReasonKind | null = null,
  limit: TunnelLimit | null = null,
  reasonCode?: TunnelReasonCode,
): TunnelStatus {
  return {
    schema: 1,
    limit,
    ...(reasonCode ? { reason_code: reasonCode } : {}),
    state,
    reason: reasonKind ? `${reasonKind}: detail` : null,
    reason_kind: reasonKind,
    relay_host: "relay.example.test",
    public_base_url: "https://share.example.test",
    share_count: 2,
    retry_at: null,
  };
}

const NOT_REACHABLE =
  "Not reachable online: guests can't open links until you're back online";

describe("tunnelStatusCopy", () => {
  it.each([
    [
      "online",
      status("online"),
      { tone: "ok", headline: "Guests can open your links" },
    ],
    [
      "online with little video left this month",
      { ...status("online"), video_budget: "low" as const },
      {
        tone: "caution",
        headline: "Guests can open your links, but video will soon pause",
        fix: {
          summary: "What you can do",
          body: "Your links have used most of this month's video allowance. When it runs out, video pauses for guests until next month. They can still listen and comment. To make it last, turn off links you no longer need.",
        },
      },
    ],
    [
      "online with no video left this month",
      { ...status("online"), video_budget: "spent" as const },
      {
        tone: "caution",
        headline: "Video is paused for guests until next month",
        fix: {
          summary: "Why this happens",
          body: "Your links have used this month's video allowance. The rest is kept for sound, so guests can still listen and comment.",
        },
      },
    ],
    [
      "connecting",
      status("connecting"),
      {
        tone: "pending",
        headline: "Connecting… guests can open your links once you're online",
      },
    ],
    [
      "reconnecting",
      status("reconnecting", "network"),
      {
        tone: "pending",
        headline: "Reconnecting… guests may see a brief interruption",
      },
    ],
    [
      "offline after a dropped connection",
      status("offline", "network"),
      {
        tone: "problem",
        headline: NOT_REACHABLE,
        fix: {
          summary: "How to fix",
          body: "Check that this computer is awake and connected to the internet. If online sharing stopped, start it again.",
        },
      },
    ],
    [
      "offline after it stopped responding",
      status("offline"),
      {
        tone: "problem",
        headline: NOT_REACHABLE,
        fix: {
          summary: "How to fix",
          body: "Check that this computer is awake and connected to the internet. If online sharing stopped, start it again.",
        },
      },
    ],
    [
      "offline with a refused access key",
      status("offline", "auth"),
      {
        tone: "problem",
        headline: NOT_REACHABLE,
        fix: {
          summary: "How to fix",
          body: "Your sharing service refused this computer's access key. Get a new key from whoever runs the service, then start online sharing again.",
        },
      },
    ],
    [
      "offline with a wrong address",
      status("offline", "config"),
      {
        tone: "problem",
        headline: NOT_REACHABLE,
        fix: {
          summary: "How to fix",
          body: "The sharing service address in your settings looks wrong. Correct it, then start online sharing again.",
        },
      },
    ],
    [
      "offline with an older sharing service",
      status("offline", "config", null, "relay_older"),
      {
        tone: "problem",
        headline: NOT_REACHABLE,
        fix: {
          summary: "How to fix",
          body: "Your sharing service looks older than this version of ShareCut. Ask whoever runs it to update it, or check the address in your settings.",
        },
      },
    ],
    [
      "limited by the number of links",
      status("limited", null, "shares"),
      {
        tone: "caution",
        headline:
          "Online sharing is limited: some links may not open for guests",
        fix: {
          summary: "How to fix",
          body: "Only a few links can be open online at once. Turn off links you no longer need, then start online sharing again.",
        },
      },
    ],
    [
      "limited by the number of links with no video left this month",
      { ...status("limited", null, "shares"), video_budget: "spent" as const },
      {
        tone: "caution",
        headline:
          "Online sharing is limited: some links may not open for guests",
        fix: {
          summary: "How to fix",
          body: "Only a few links can be open online at once. Turn off links you no longer need, then start online sharing again. Your links have used this month's video allowance. The rest is kept for sound, so guests can still listen and comment.",
        },
      },
    ],
    [
      "limited by the whole month's allowance, whatever video had left",
      {
        ...status("limited", null, "bandwidth"),
        video_budget: "spent" as const,
      },
      {
        tone: "caution",
        headline:
          "Online sharing is limited: some links may not open for guests",
        fix: {
          summary: "How to fix",
          body: "Your links have used this month's online sharing allowance. Recording still works. Guests can open your other links again next month.",
        },
      },
    ],
    [
      "limited by this month's allowance",
      status("limited", null, "bandwidth"),
      {
        tone: "caution",
        headline:
          "Online sharing is limited: some links may not open for guests",
        fix: {
          summary: "How to fix",
          body: "Your links have used this month's online sharing allowance. Recording still works. Guests can open your other links again next month.",
        },
      },
    ],
    [
      "unavailable for this computer",
      status("offline", "unavailable"),
      {
        tone: "problem",
        headline: "Online sharing is unavailable right now.",
        contact: true,
      },
    ],
    [
      "off",
      status("off"),
      {
        tone: "neutral",
        headline: "Online sharing is off",
        fix: {
          summary: "Turn on online sharing",
          body: "Start online sharing on this computer and keep it running while guests use your links.",
        },
      },
    ],
  ])("words the %s state for the host", (_name, input, expected) => {
    expect(tunnelStatusCopy(input)).toEqual(expected);
  });

  it("says nothing to a local-only host", () => {
    expect(tunnelStatusCopy(status("not_set_up"))).toBeNull();
  });

  it("ignores unknown server limit and video_budget values safely", () => {
    const copy = tunnelStatusCopy({
      ...status("limited"),
      limit: "future_limit",
      video_budget: "future_budget",
    });
    expect(copy?.fix?.body).toContain("Only a few links can be open");
    expect(
      tunnelStatusCopy({
        ...status("online"),
        video_budget: "future_budget",
      }),
    ).toEqual({ tone: "ok", headline: "Guests can open your links" });
  });

  it("never shows mechanism words or commands", () => {
    const states: TunnelState[] = [
      "online",
      "limited",
      "connecting",
      "reconnecting",
      "offline",
      "off",
    ];
    const kinds: (TunnelReasonKind | null)[] = [
      null,
      "auth",
      "config",
      "unavailable",
    ];
    const text = states
      .flatMap((s) =>
        kinds.map((k) => JSON.stringify(tunnelStatusCopy(status(s, k)))),
      )
      .concat(
        JSON.stringify(
          tunnelStatusCopy(status("offline", "config", null, "relay_older")),
        ),
      )
      .join(" ");
    for (const banned of [
      /relay/i,
      /host token/i,
      /relay_url/,
      /podcast tunnel/,
      /tunnel/i,
      /Host offline/,
    ]) {
      expect(text).not.toMatch(banned);
    }
  });
});

describe("retry wording", () => {
  const retryAt = 1_000;

  it("counts down in seconds, then says it is trying now", () => {
    expect(retryCountdown(retryAt, 995_000)).toBe("Trying again in 5 s");
    expect(retryCountdown(retryAt, 999_200)).toBe("Trying again in 1 s");
    expect(retryCountdown(retryAt, 1_000_000)).toBe("Trying again now");
    expect(retryCountdown(retryAt, 1_003_000)).toBe("Trying again now");
  });

  it("keeps seconds through the longest backoff, then rounds to minutes", () => {
    expect(retryCountdown(retryAt, 925_000)).toBe("Trying again in 75 s");
    expect(retryCountdown(retryAt, 820_000)).toBe("Trying again in 3 min");
  });

  it("gives a clock time for reduced motion", () => {
    expect(retryAtClock(retryAt)).toMatch(/^Next try at \d{1,2}:\d{2}:\d{2}/);
  });
});
