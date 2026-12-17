import { describe, expect, it } from "vitest";
import type { HostShareRow } from "../../types/shares";
import { CHAPTERS, CLIPS, DONE, RUNNING, SETTINGS } from "./deliverFixture";
import type { ExportState } from "./deliverLogic";
import { READY } from "./feedFixture";
import { feedSummary } from "./feedLogic";
import {
  listenFactsOf,
  outputFactsOf,
  resolveOpen,
  wholeEpisodeFacts,
} from "./outputFacts";
import { nextOutput, outputRows } from "./outputLogic";
import { shareOptionsFixture } from "./shareFixture";

const listenRow = (over: Partial<HostShareRow> = {}): HostShareRow => ({
  token: "tok",
  url: "https://share.example.app/l/tok",
  kind: "review",
  docs_role: "viewer",
  mcp_url: null,
  usable: true,
  invite_closed: null,
  follow_latest: false,
  review_version_label: "Mix 3",
  last_used_at: null,
  ...over,
});

describe("listenFactsOf", () => {
  it("hides the row when the host offers no sharing", () => {
    expect(listenFactsOf(null)).toBeNull();
  });

  it("reads loading, failed, blocked and needs a mix", () => {
    expect(listenFactsOf(shareOptionsFixture({ loaded: false }))).toEqual({
      kind: "loading",
    });
    expect(listenFactsOf(shareOptionsFixture({ listFailed: true }))).toEqual({
      kind: "failed",
    });
    expect(
      listenFactsOf(shareOptionsFixture({ blockedReason: "Sharing is off." })),
    ).toEqual({ kind: "blocked", reason: "Sharing is off." });
    expect(
      listenFactsOf(
        shareOptionsFixture({
          recovery: { kind: "needs_refresh", message: "m", refreshError: null },
          refreshFor: {
            choices: shareOptionsFixture().choices,
            listen: true,
          },
        }),
      ),
    ).toEqual({ kind: "needs-mix" });
  });

  it("reads no live link, and a made link with its version, use and reach", () => {
    expect(listenFactsOf(shareOptionsFixture())).toEqual({ kind: "none" });
    expect(
      listenFactsOf(
        shareOptionsFixture({ rows: [listenRow({ usable: false })] }),
      ),
    ).toEqual({ kind: "none" });
    expect(listenFactsOf(shareOptionsFixture({ rows: [listenRow()] }))).toEqual(
      { kind: "made", version: "Mix 3", opened: false, networkOnly: false },
    );
    expect(
      listenFactsOf(
        shareOptionsFixture({
          rows: [
            listenRow({
              review_version_label: null,
              last_used_at: "2026-12-07T09:00:00Z",
              url: "http://192.168.1.4:8000/l/tok",
            }),
          ],
        }),
      ),
    ).toEqual({ kind: "made", version: null, opened: true, networkOnly: true });
  });
});

const PART_RUNNING: ExportState = {
  phase: "running",
  progress: 0.3,
  detail: "Part 2",
};

describe("wholeEpisodeFacts", () => {
  const base = {
    exportState: DONE,
    settings: SETTINGS,
    clips: CLIPS,
    chapters: CHAPTERS,
  };
  const episodeAndNext = (whole: ReturnType<typeof wholeEpisodeFacts>) => {
    const rows = outputRows(
      outputFactsOf({
        loading: false,
        whole,
        filesLoad: "ready",
        nowMs: 0,
        chapters: CHAPTERS.length,
        clips: CLIPS,
        findingClips: false,
        listen: null,
        feed: null,
      }),
    );
    return [rows[0]?.status, nextOutput(rows)];
  };
  const current = episodeAndNext(wholeEpisodeFacts(base));

  it("reads a current whole export", () => {
    expect(current).toEqual(["Exported 2 h ago", "clips"]);
  });

  it("leaves the row and Next alone while a Part runs", () => {
    expect(
      episodeAndNext(
        wholeEpisodeFacts({
          ...base,
          exportState: PART_RUNNING,
          exportScope: { current: "part", previousWhole: DONE },
        }),
      ),
    ).toEqual(current);
  });

  it("leaves the row and Next alone once a Part is done", () => {
    expect(
      episodeAndNext(
        wholeEpisodeFacts({
          ...base,
          exportState: {
            ...DONE,
            exported: { ...DONE.exported, range: { start: 10, end: 20 } },
          },
          exportScope: { current: "part", previousWhole: DONE },
        }),
      ),
    ).toEqual(current);
  });

  it("leaves the row and Next alone when Range is set to a Part", () => {
    expect(
      episodeAndNext(
        wholeEpisodeFacts({
          ...base,
          settings: { ...SETTINGS, part: { mode: "part", start: 10, end: 20 } },
          exportScope: { current: "whole" },
        }),
      ),
    ).toEqual(current);
  });

  it("follows a whole export that runs", () => {
    expect(
      episodeAndNext(
        wholeEpisodeFacts({
          ...base,
          exportState: RUNNING,
          exportScope: { current: "whole" },
        }),
      )[1],
    ).toBeNull();
  });

  it("turns stale when chapters change after the export", () => {
    const facts = wholeEpisodeFacts({ ...base, chapters: CHAPTERS.slice(1) });
    expect(facts.exportState.phase).toBe("stale");
    expect(facts.request.range).toBeNull();
    expect(facts.staleContext).toEqual({ namedFiles: false });
  });

  it("carries named files and the loudness choice", () => {
    expect(
      wholeEpisodeFacts({
        ...base,
        loudnessChoice: "broadcast",
        wholeNamedFiles: { state: "unpublished" },
      }).staleContext,
    ).toEqual({ namedFiles: true, loudnessChoice: "broadcast" });
  });
});

describe("outputFactsOf", () => {
  it("counts clips and their used ones", () => {
    const facts = outputFactsOf({
      loading: false,
      whole: wholeEpisodeFacts({
        exportState: DONE,
        settings: SETTINGS,
        clips: CLIPS,
        chapters: CHAPTERS,
      }),
      exportBlocker: "Needs the speech model.",
      filesLoad: "loading",
      nowMs: 5,
      chapters: 2,
      clips: CLIPS,
      findingClips: true,
      listen: { kind: "none" },
      feed: feedSummary({ load: "ready", view: READY }),
    });
    expect(facts).toMatchObject({
      exportBlocker: "Needs the speech model.",
      filesLoad: "loading",
      nowMs: 5,
      chapters: 2,
      clips: { total: 3, approved: 1, finding: true },
      listen: { kind: "none" },
    });
    expect(facts.feed?.kind).toBe("current");
  });
});

describe("resolveOpen", () => {
  const ALL = ["episode", "chapters", "listen", "feed", "clips"] as const;
  const open = (over: Partial<Parameters<typeof resolveOpen>[0]>) =>
    resolveOpen({
      view: null,
      stored: null,
      visible: ALL,
      next: null,
      loading: false,
      ...over,
    });

  it("keeps the open output first, then the stored pick", () => {
    expect(open({ view: "clips", stored: "feed", next: "listen" })).toBe(
      "clips",
    );
    expect(open({ stored: "feed", next: "listen" })).toBe("feed");
  });

  it("falls through outputs this role cannot see", () => {
    const visible = ["episode", "chapters", "clips"] as const;
    expect(open({ view: "listen", stored: "feed", visible })).toBe("episode");
    expect(open({ view: "listen", stored: "clips", visible })).toBe("clips");
    expect(open({ stored: "feed", next: "listen", visible })).toBe("episode");
  });

  it("waits while rows load, then takes Next, then the Episode file", () => {
    expect(open({ loading: true, next: "clips" })).toBeNull();
    expect(open({ loading: true, stored: "chapters" })).toBe("chapters");
    expect(open({ next: "clips" })).toBe("clips");
    expect(open({})).toBe("episode");
  });

  it("lets stored win over an auto-latched view once stored becomes visible", () => {
    expect(
      open({
        view: "episode",
        stored: "listen",
        personOpened: false,
      }),
    ).toBe("listen");
    expect(
      open({
        view: "episode",
        stored: "listen",
        personOpened: true,
      }),
    ).toBe("episode");
  });
});
