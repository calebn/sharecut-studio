import { describe, expect, it } from "vitest";
import { LOOKING_REASON } from "../../stage/frame/invite/inviteLogic";
import type { DeliverFiles } from "./deliverFiles";
import { CHAPTERS, CLIPS, SETTINGS } from "./deliverFixture";
import {
  addChapterAt,
  type ExportRequest,
  type ExportState,
  exportRequest,
  retimeChapter,
  retitleChapter,
} from "./deliverLogic";
import type { ExportedFile } from "./exportedFileModel";
import { CHECKS, CHOOSE_SHOW, FIRST_RUN, READY, STALE } from "./feedFixture";
import { type FeedSummary, feedSummary } from "./feedLogic";
import {
  type ListenFacts,
  nextOutput,
  OUTPUT_IDS,
  OUTPUT_TITLE,
  type OutputFacts,
  type OutputId,
  type OutputRow,
  outputRows,
} from "./outputLogic";

function deepFreeze<T>(value: T): T {
  if (value && typeof value === "object" && !Object.isFrozen(value)) {
    Object.freeze(value);
    for (const inner of Object.values(value)) deepFreeze(inner);
  }
  return value;
}

const NOW = Date.parse("2026-12-07T10:00:00Z");
const WROTE = exportRequest(SETTINGS, CLIPS, CHAPTERS, null, "h1", null);
const DONE: ExportState = {
  phase: "done",
  when: "at 10:40 AM",
  exported: WROTE,
};

const served = (view: typeof READY, request?: "writing" | "failed") =>
  feedSummary({ load: "ready", view, request });

const MADE: ListenFacts = {
  kind: "made",
  version: "Mix 3",
  opened: true,
  networkOnly: false,
};

function facts(overrides: Partial<OutputFacts> = {}): OutputFacts {
  return deepFreeze({
    loading: false,
    exportState: DONE,
    request: WROTE,
    staleContext: { namedFiles: false },
    filesLoading: false,
    nowMs: NOW,
    chapters: 4,
    clips: { total: 3, approved: 1, finding: false },
    listen: MADE,
    feed: served(READY),
    ...overrides,
  });
}

const audio = (current: boolean): ExportedFile => ({
  id: "episode.mp3",
  name: "episode.mp3",
  kind: "audio",
  label: "Listening file",
  bytes: 1000,
  current,
});

const files = (
  access: DeliverFiles["access"],
  current = true,
): DeliverFiles => ({
  files: [audio(current)],
  archive: null,
  lastExportedAt: "2026-12-07T08:00:00Z",
  access,
});

const rowOf = (input: OutputFacts, id: OutputId): OutputRow => {
  const row = outputRows(input).find((r) => r.id === id);
  if (!row) throw new Error(`no ${id} row`);
  return row;
};

const episode = (overrides: Partial<OutputFacts>) =>
  rowOf(facts(overrides), "episode");

const stale = (now: ExportRequest, context = { namedFiles: false }) =>
  facts({
    exportState: {
      ...DONE,
      phase: "stale",
      staleReason: "edits",
    } as ExportState,
    request: now,
    staleContext: context,
    files: files("reveal", false),
  });

describe("outputRows order", () => {
  it("gives the five outputs in order with their titles", () => {
    const rows = outputRows(facts());
    expect(rows.map((r) => r.id)).toEqual([...OUTPUT_IDS]);
    expect(rows.map((r) => r.title)).toEqual(
      OUTPUT_IDS.map((id) => OUTPUT_TITLE[id]),
    );
    expect(rows.map((r) => r.title)).toEqual([
      "Episode file",
      "Chapters",
      "Listen link",
      "Show notes and feed",
      "Clips",
    ]);
    expect(rows.map((r) => r.need)).toEqual([
      "required",
      "optional",
      "optional",
      "optional",
      "optional",
    ]);
  });

  it("leaves out the listen link and the feed when they are not offered", () => {
    expect(outputRows(facts({ listen: null })).map((r) => r.id)).toEqual([
      "episode",
      "chapters",
      "feed",
      "clips",
    ]);
    expect(outputRows(facts({ feed: null })).map((r) => r.id)).toEqual([
      "episode",
      "chapters",
      "listen",
      "clips",
    ]);
  });

  it("waits on every row while the page loads", () => {
    for (const row of outputRows(facts({ loading: true }))) {
      expect(row).toMatchObject({
        state: "queued",
        verb: null,
        attention: "wait",
      });
    }
    expect(outputRows(facts({ loading: true })).map((r) => r.status)).toEqual([
      "Checking the last export",
      "Loading chapters",
      "Checking your links",
      "Loading the listing",
      "Loading clips",
    ]);
  });
});

describe("the Episode file row", () => {
  it("follows each export phase", () => {
    expect(
      episode({
        exportState: { phase: "running", progress: 0.4, detail: "Mixing" },
      }),
    ).toMatchObject({
      state: "running",
      status: "Exporting",
      progress: 0.4,
      attention: "wait",
    });
    expect(episode({ exportState: { phase: "confirming" } })).toMatchObject({
      state: "needs-you",
      status: "Answer the replacement question",
      attention: "act",
    });
    expect(
      episode({
        exportState: {
          phase: "needs-model",
          model: {
            id: "whisper",
            variant: null,
            label: "Speech model",
            purpose: "",
            size: "",
            sizeBytes: null,
            state: "missing",
          },
        },
        exportBlocker: "Needs the speech model.",
      }),
    ).toMatchObject({
      state: "needs-you",
      status: "Needs the speech model",
      attention: "act",
    });
    expect(
      episode({ exportState: { phase: "failed", cause: "Disk full" } }),
    ).toMatchObject({
      state: "failed",
      status: "Export failed · try Export again",
      attention: "act",
    });
    expect(episode({})).toMatchObject({
      state: "done",
      status: "Exported at 10:40 AM",
      verb: null,
      attention: "none",
    });
    expect(
      episode({ exportState: { ...DONE, phase: "unconfirmed" } }),
    ).toMatchObject({
      state: "done",
      status: "Current export settings could not be checked",
      attention: "wait",
    });
    expect(
      episode({
        exportState: {
          phase: "cancelled",
          detail: "Cancel came too late",
          when: "at 9:00 AM",
          exported: WROTE,
        },
      }),
    ).toMatchObject({
      state: "done",
      status: "Exported at 9:00 AM · last run cancelled",
      attention: "none",
    });
    expect(
      episode({ exportState: { phase: "cancelled", detail: "Stopped" } }),
    ).toMatchObject({
      state: "needs-you",
      status: "Export cancelled",
      attention: "act",
    });
  });

  it("reads the files a past export left after a reload", () => {
    const never: ExportState = { phase: "never" };
    expect(episode({ exportState: never })).toMatchObject({
      state: "queued",
      status: "Not exported yet",
      verb: null,
      attention: "act",
    });
    expect(
      episode({ exportState: never, files: files("reveal") }),
    ).toMatchObject({
      state: "done",
      status: "Exported 2 h ago",
      verb: null,
      attention: "none",
    });
    expect(
      episode({ exportState: never, files: files("reveal", false) }),
    ).toMatchObject({
      state: "needs-you",
      status: "Edited since export",
      verb: { id: "reveal", label: "Reveal" },
      attention: "act",
    });
    expect(
      episode({ exportState: never, files: files("download", false) }).verb,
    ).toMatchObject({ id: "download", label: "Download" });
    expect(
      episode({
        exportState: { phase: "part-done", summary: "Part written" },
        files: files("download"),
      }),
    ).toMatchObject({ state: "done", status: "Exported 2 h ago" });
  });

  it("waits while the exported files load after a reload", () => {
    for (const exportState of [
      { phase: "never" },
      { phase: "part-done", summary: "Part written" },
    ] as ExportState[]) {
      const input = facts({
        exportState,
        filesLoading: true,
        listen: { kind: "none" },
      });
      expect(rowOf(input, "episode")).toMatchObject({
        state: "queued",
        status: "Checking the last export",
        verb: null,
        attention: "wait",
      });
      expect(nextOutput(outputRows(input))).toBeNull();
    }
    expect(episode({ exportState: DONE, filesLoading: true }).status).toBe(
      "Exported at 10:40 AM",
    );
  });

  it("names what is needed when the blocker text is missing", () => {
    expect(
      episode({
        exportState: {
          phase: "needs-model",
          model: {
            id: "whisper",
            variant: null,
            label: "Speech model",
            purpose: "",
            size: "",
            sizeBytes: null,
            state: "missing",
          },
        },
      }).status,
    ).toMatch(/^Needs \S/);
  });
});

describe("stale by chapters", () => {
  it("names the chapters and keeps the Chapters row done", () => {
    const now = {
      ...WROTE,
      chapters: retitleChapter(CHAPTERS, "c2", "The mill"),
    };
    const input = stale(now);
    expect(rowOf(input, "episode")).toMatchObject({
      state: "needs-you",
      status: "Edited since export · chapters changed",
      verb: { id: "reveal", name: "Reveal the last export" },
      attention: "act",
    });
    expect(rowOf(input, "chapters")).toMatchObject({
      state: "done",
      status: "4 chapters",
    });
  });

  it("reads the same after a retime, a first chapter, or the save race", () => {
    const line = (now: ExportRequest) => rowOf(stale(now), "episode").status;
    const expected = "Edited since export · chapters changed";
    expect(
      line({ ...WROTE, chapters: retimeChapter(CHAPTERS, "c2", 400) }),
    ).toBe(expected);
    const none = { ...WROTE, chapters: [] };
    expect(
      rowOf(
        facts({
          exportState: {
            phase: "stale",
            when: "at 10:40 AM",
            exported: none,
            staleReason: "edits",
          },
          request: { ...none, chapters: addChapterAt([], 12, "n") },
        }),
        "episode",
      ).status,
    ).toBe(expected);
    expect(
      line({
        ...WROTE,
        edits: "h2",
        chapters: retitleChapter(CHAPTERS, "c2", "The mill"),
      }),
    ).toBe(expected);
  });

  it("names clips, both, or nothing for an edit alone", () => {
    const clips = WROTE.clips.map((c) => ({ ...c, end: c.end + 2 }));
    const chapters = retitleChapter(CHAPTERS, "c1", "Open");
    const line = (now: ExportRequest) => rowOf(stale(now), "episode").status;
    expect(line({ ...WROTE, clips })).toBe(
      "Edited since export · clips changed",
    );
    expect(line({ ...WROTE, clips, chapters })).toBe(
      "Edited since export · chapters and clips changed",
    );
    expect(line({ ...WROTE, edits: "h2" })).toBe("Edited since export");
  });

  it("says the export is out of date for settings, named files and loudness", () => {
    const outOfDate = "Export is out of date";
    const formats = {
      ...WROTE,
      settings: { ...SETTINGS, formats: ["flac"] },
    };
    expect(
      rowOf(
        facts({
          exportState: {
            ...DONE,
            phase: "stale",
            staleReason: "other",
          } as ExportState,
          request: formats,
        }),
        "episode",
      ).status,
    ).toBe(outOfDate);
    expect(
      rowOf(stale({ ...WROTE, edits: "h2" }, { namedFiles: true }), "episode")
        .status,
    ).toBe(outOfDate);
    expect(
      rowOf(
        facts({
          exportState: {
            ...DONE,
            phase: "stale",
            staleReason: "edits",
          } as ExportState,
          request: { ...WROTE, edits: "h2" },
          staleContext: { namedFiles: false, loudnessChoice: "broadcast" },
        }),
        "episode",
      ).status,
    ).toBe(outOfDate);
    expect(
      rowOf(
        facts({
          exportState: {
            ...DONE,
            phase: "stale",
            staleReason: "other",
          } as ExportState,
          request: { ...formats, chapters: [] },
        }),
        "episode",
      ).status,
    ).toBe(outOfDate);
  });
});

describe("the Chapters row", () => {
  it("offers Add whether or not there are chapters", () => {
    expect(rowOf(facts({ chapters: 0 }), "chapters")).toMatchObject({
      state: "queued",
      status: "Optional · helps listeners skip around",
      verb: {
        id: "add-chapter",
        label: "Add",
        name: "Add chapter at playhead",
      },
      attention: "none",
    });
    expect(rowOf(facts({ chapters: 3 }), "chapters")).toMatchObject({
      state: "done",
      status: "3 chapters",
    });
    expect(rowOf(facts({ chapters: 1 }), "chapters").status).toBe("1 chapter");
    expect(rowOf(facts({ loading: true }), "chapters").status).toBe(
      "Loading chapters",
    );
  });
});

describe("the Listen link row", () => {
  const listen = (value: ListenFacts) =>
    rowOf(facts({ listen: value }), "listen");

  it("reads every kind of listen fact", () => {
    expect(listen({ kind: "loading" })).toMatchObject({
      state: "queued",
      status: "Checking your links",
      verb: { id: "copy-listen-link", disabledReason: LOOKING_REASON },
      attention: "wait",
    });
    expect(listen({ kind: "failed" })).toMatchObject({
      state: "failed",
      status: "Could not check your links",
      verb: { id: "retry-links", label: "Try again" },
      attention: "none",
    });
    expect(
      listen({ kind: "blocked", reason: "Sharing is off on this build." }),
    ).toMatchObject({
      state: "unavailable",
      status: "Sharing is off on this build",
      verb: null,
      attention: "none",
    });
    expect(listen({ kind: "needs-mix" })).toMatchObject({
      state: "needs-you",
      status: "Make a mix to share",
      verb: { id: "refresh-mix", label: "Refresh mix" },
      attention: "act",
    });
    expect(listen({ kind: "none" })).toMatchObject({
      state: "queued",
      status: "Optional · a link people can play",
      verb: {
        id: "copy-listen-link",
        label: "Copy link",
        name: "Copy listen link",
      },
      attention: "offer",
    });
    expect(listen({ ...MADE, networkOnly: true } as ListenFacts)).toMatchObject(
      {
        state: "needs-you",
        status: "Only people on this network can open it",
        attention: "act",
      },
    );
    expect(listen(MADE)).toMatchObject({
      state: "done",
      status: "Pinned to Mix 3 · opened",
      attention: "none",
    });
    expect(
      listen({ kind: "made", version: null, opened: false, networkOnly: false })
        .status,
    ).toBe("Link made · not opened yet");
  });
});

describe("the Show notes and feed row", () => {
  const feed = (value: FeedSummary) => rowOf(facts({ feed: value }), "feed");

  it("offers Copy notes once a view is served", () => {
    expect(feed(served(READY)).verb).toEqual({
      id: "copy-notes",
      label: "Copy notes",
      name: "Copy show notes",
    });
    expect(feed(served({ ...READY, notesHtml: "" })).verb).toMatchObject({
      id: "copy-notes",
      disabledReason: "Nothing to copy yet.",
    });
    expect(feed(feedSummary({ load: "error", view: null })).verb).toMatchObject(
      { id: "retry-feed", label: "Try again" },
    );
    expect(feed(feedSummary({ load: "loading", view: null })).verb).toBeNull();
  });

  it("maps each summary to what Next should do", () => {
    const cases: [FeedSummary, string][] = [
      [feedSummary({ load: "loading", view: null }), "wait"],
      [feedSummary({ load: "error", view: null }), "none"],
      [served(READY, "writing"), "wait"],
      [served(READY, "failed"), "act"],
      [served(FIRST_RUN), "offer"],
      [served(CHECKS), "offer"],
      [served(STALE), "act"],
      [served({ ...CHECKS, file: "current" }), "act"],
      [served(READY), "none"],
    ];
    for (const [summary, attention] of cases)
      expect(feed(summary)).toMatchObject({
        status: summary.status,
        state: summary.state,
        attention,
      });
  });
});

describe("the Clips row", () => {
  const clips = (value: OutputFacts["clips"]) =>
    rowOf(facts({ clips: value }), "clips");

  it("says what is found and approved", () => {
    expect(rowOf(facts({ loading: true }), "clips").status).toBe(
      "Loading clips",
    );
    expect(clips({ total: 0, approved: 0, finding: true })).toMatchObject({
      state: "running",
      status: "Finding clips",
    });
    expect(clips({ total: 0, approved: 0, finding: false })).toMatchObject({
      state: "queued",
      status: "Optional · short clips to share",
      verb: { id: "find-clips", label: "Find", name: "Find clips" },
      attention: "offer",
    });
    expect(clips({ total: 3, approved: 0, finding: false })).toMatchObject({
      state: "queued",
      status: "3 clips found · none approved yet",
      verb: null,
      attention: "offer",
    });
    expect(clips({ total: 5, approved: 2, finding: false })).toMatchObject({
      state: "done",
      status: "2 approved · 3 to decide",
      attention: "none",
    });
    expect(clips({ total: 2, approved: 2, finding: false }).status).toBe(
      "2 approved",
    );
  });
});

describe("nextOutput", () => {
  const NONE: ListenFacts = { kind: "none" };
  const next = (overrides: Partial<OutputFacts>) =>
    nextOutput(outputRows(facts(overrides)));
  const allDone = {
    clips: { total: 2, approved: 2, finding: false },
  };

  it("marks the export first", () => {
    expect(next({ exportState: { phase: "never" } })).toBe("episode");
  });

  it("holds on a running export, even while the link loads", () => {
    const running: ExportState = {
      phase: "running",
      progress: null,
      detail: "Mixing",
    };
    expect(next({ exportState: running })).toBe("episode");
    expect(next({ exportState: running, listen: { kind: "loading" } })).toBe(
      "episode",
    );
  });

  it("marks nothing until the settings are checked", () => {
    expect(next({ exportState: { ...DONE, phase: "unconfirmed" } })).toBeNull();
  });

  it("walks the outputs in order once the export is done", () => {
    expect(next({ listen: NONE, feed: served(CHECKS) })).toBe("listen");
    expect(next({ feed: served(CHECKS) })).toBe("feed");
    expect(next({ clips: { total: 0, approved: 0, finding: false } })).toBe(
      "clips",
    );
    expect(next(allDone)).toBeNull();
  });

  it("puts an act ahead of an offer and keeps the order among acts", () => {
    expect(next({ listen: NONE, feed: served(STALE) })).toBe("feed");
    expect(next({ listen: { kind: "needs-mix" }, feed: served(STALE) })).toBe(
      "listen",
    );
  });

  it("does not skip past a feed that is loading", () => {
    expect(
      next({
        listen: NONE,
        feed: feedSummary({ load: "loading", view: null }),
        clips: { total: 0, approved: 0, finding: false },
      }),
    ).toBeNull();
  });

  it("never marks Chapters", () => {
    const only = outputRows(facts({ chapters: 0 })).filter(
      (r) => r.id === "chapters",
    );
    expect(only[0]?.verb?.id).toBe("add-chapter");
    expect(nextOutput(only)).toBeNull();
    for (const chapters of [0, 3])
      expect(next({ ...allDone, chapters })).not.toBe("chapters");
  });

  it("marks the export when chapters changed after it", () => {
    const input = stale({
      ...WROTE,
      chapters: retitleChapter(CHAPTERS, "c2", "The mill"),
    });
    expect(nextOutput(outputRows(input))).toBe("episode");
  });

  it("never marks a feed file while it is written", () => {
    expect(
      next({
        feed: served(READY, "writing"),
        clips: { total: 0, approved: 0, finding: false },
      }),
    ).toBeNull();
  });

  it("offers the feed before clips, and a show still to choose", () => {
    const noClips = { total: 0, approved: 0, finding: false };
    expect(next({ feed: served(FIRST_RUN), clips: noClips })).toBe("feed");
    expect(next({ feed: served(CHOOSE_SHOW), ...allDone })).toBe("feed");
    expect(
      next({
        feed: served(FIRST_RUN),
        clips: { ...noClips, finding: true },
      }),
    ).toBe("feed");
  });

  it("marks a failed export, and never a link that failed or is off", () => {
    expect(next({ exportState: { phase: "failed", cause: "x" } })).toBe(
      "episode",
    );
    expect(next({ listen: { kind: "failed" }, ...allDone })).toBeNull();
    expect(
      next({ listen: { kind: "blocked", reason: "Off." }, ...allDone }),
    ).toBeNull();
  });

  it("walks correctly without the listen link and the feed", () => {
    expect(
      next({
        listen: null,
        feed: null,
        clips: { total: 0, approved: 0, finding: false },
      }),
    ).toBe("clips");
    expect(next({ listen: null, feed: null, ...allDone })).toBeNull();
  });
});

describe("marks, never navigates", () => {
  it("is pure and returns plain data", () => {
    const input = facts({ listen: { kind: "none" } });
    const rows = deepFreeze(outputRows(input));
    expect(nextOutput(rows)).toBe(nextOutput(rows));
    expect(outputRows(input)).toEqual(rows);
    const id = nextOutput(rows);
    expect(id === null || typeof id === "string").toBe(true);
    for (const row of rows) {
      for (const value of [
        ...Object.values(row),
        ...Object.values(row.verb ?? {}),
      ])
        expect(typeof value).not.toBe("function");
    }
  });
});

describe("copy guard", () => {
  it("never says MP3, blocker or No notes yet, and never ends in a full stop", () => {
    const states: ExportState[] = [
      DONE,
      { phase: "never" },
      { phase: "confirming" },
      { phase: "failed", cause: "x" },
      { phase: "running", progress: 0.5, detail: "x" },
      { ...DONE, phase: "unconfirmed" },
      { ...DONE, phase: "stale", staleReason: "edits" } as ExportState,
      { phase: "cancelled", detail: "x" },
    ];
    const listens: ListenFacts[] = [
      { kind: "loading" },
      { kind: "failed" },
      { kind: "blocked", reason: "Sharing is off." },
      { kind: "needs-mix" },
      { kind: "none" },
      MADE,
    ];
    const feeds = [READY, STALE, CHECKS, FIRST_RUN].map((v) => served(v));
    const texts: string[] = [];
    for (const exportState of states)
      for (const [at, listen] of listens.entries())
        for (const row of outputRows(
          facts({
            exportState,
            listen,
            feed: feeds[at % feeds.length] ?? null,
            files: files("reveal", false),
            chapters: at,
            clips: { total: at, approved: at % 2, finding: false },
          }),
        ))
          texts.push(row.status, row.verb?.label ?? "", row.verb?.name ?? "");
    for (const text of texts.filter(Boolean))
      expect(text).not.toMatch(/MP3|blocker|No notes yet|\.$/);
  });
});
