import { renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../../state/dawStore";
import type { TunnelStatus } from "../../types/tunnel";
import { useVideoBudgetNotice } from "./useVideoBudgetNotice";

const online = (
  video_budget: TunnelStatus["video_budget"],
  state: TunnelStatus["state"] = "online",
): TunnelStatus => ({
  schema: 1,
  state,
  video_budget,
  reason: null,
  reason_kind: null,
  relay_host: "relay.example.test",
  public_base_url: "https://share.example.test",
  share_count: 2,
  retry_at: null,
});

const LOW = "Video in your links will soon pause for guests until next month";
const SPENT = "Video is paused for guests until next month. Sound still plays";

describe("useVideoBudgetNotice", () => {
  const announceStatus = vi.fn();
  const before = useDawStore.getState();

  beforeEach(() => {
    announceStatus.mockClear();
    useDawStore.setState({ announceStatus });
  });

  afterEach(() => {
    useDawStore.setState(before, true);
  });

  it("tells the host once per change, however often the status is read", () => {
    const { rerender } = renderHook(
      ({ tunnel }: { tunnel: TunnelStatus | null }) =>
        useVideoBudgetNotice(tunnel),
      { initialProps: { tunnel: online(null) as TunnelStatus | null } },
    );
    expect(announceStatus).not.toHaveBeenCalled();

    // Leaving Deliver drops the status, and a dropped connection has no budget.
    for (const tunnel of [
      online("low"),
      online("low"),
      null,
      online(null, "reconnecting"),
      online("low"),
    ])
      rerender({ tunnel });
    expect(announceStatus.mock.calls).toEqual([[LOW]]);

    rerender({ tunnel: online("spent") });
    expect(announceStatus.mock.calls).toEqual([[LOW], [SPENT]]);

    // A new month, then low again.
    rerender({ tunnel: online(null) });
    rerender({ tunnel: online("low") });
    expect(announceStatus.mock.calls).toEqual([[LOW], [SPENT], [LOW]]);
  });

  it("also tells a host with too many links, but not one whose links are all paused", () => {
    const { rerender } = renderHook(
      ({ limit }: { limit: TunnelStatus["limit"] }) =>
        useVideoBudgetNotice({ ...online("spent", "limited"), limit }),
      { initialProps: { limit: "bandwidth" as TunnelStatus["limit"] } },
    );
    expect(announceStatus).not.toHaveBeenCalled();
    rerender({ limit: "shares" });
    expect(announceStatus.mock.calls).toEqual([[SPENT]]);
  });

  it("stays quiet while the Invite sheet shows the same words", () => {
    useDawStore.setState({ openSheet: "invite" });
    renderHook(() => useVideoBudgetNotice(online("low")));
    expect(announceStatus).not.toHaveBeenCalled();
  });
});
