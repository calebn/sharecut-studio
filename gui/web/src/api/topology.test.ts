import { afterEach, describe, expect, it, vi } from "vitest";
import type { TrackTopologyReport } from "./topology";
import { loadProjectTopology } from "./topology";

describe("loadProjectTopology", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("returns null without fetching for empty or share keys", async () => {
    const spy = vi.fn();
    vi.stubGlobal("fetch", spy);
    expect(await loadProjectTopology("")).toBeNull();
    expect(await loadProjectTopology("share:token-1")).toBeNull();
    expect(spy).not.toHaveBeenCalled();
  });

  it("requests GET /api/project/topology with path and optional bounds", async () => {
    const report: TrackTopologyReport = {
      schema: "track_topology.v1",
      window: { clock: "timeline", start: 5, end: 15, truncated: false },
      pairs: [],
      findings: [],
      summary: { pair_count: 0, finding_count: 0 },
    };
    const fetchSpy = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => report,
    });
    vi.stubGlobal("fetch", fetchSpy);
    const controller = new AbortController();

    const got = await loadProjectTopology("/tmp/ep/episode.sharecut", {
      start: 5,
      end: 15,
      signal: controller.signal,
    });

    expect(got).toEqual(report);
    const [url, init] = fetchSpy.mock.calls[0] as [string, RequestInit];
    expect(url).toBe(
      "/api/project/topology?path=%2Ftmp%2Fep%2Fepisode.sharecut&start=5&end=15",
    );
    expect(init.signal).toBe(controller.signal);
  });

  it("returns null on a non-ok HTTP status", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({ ok: false, status: 404 }),
    );
    expect(await loadProjectTopology("/tmp/ep/episode.sharecut")).toBeNull();
  });
});
