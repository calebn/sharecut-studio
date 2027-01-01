import { describe, expect, it, vi } from "vitest";
import { LOOKING_REASON } from "../../stage/frame/invite/inviteLogic";
import { OUTPUT_IDS, type OutputId } from "../../types/stage";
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
  formatListenExportTime,
  type ListenFacts,
  nextOutput,
  OUTPUT_TITLE,
  type OutputFacts,
  type OutputRow,
  outputRows,
  thenTargetOf,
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
    filesLoad: "ready",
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
      status: "Exporting · 40%",
      progress: 0.4,
      attention: "wait",
    });
    expect(
      episode({
        exportState: { phase: "running", progress: 0.67, detail: "Mixing" },
      }).status,
    ).toBe("Exporting · 60%");
    expect(
      episode({
        exportState: { phase: "running", progress: null, detail: "Mixing" },
      }),
    ).toMatchObject({ status: "Exporting", verb: null });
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
      status: "Export failed · Disk full",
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
      state: "queued",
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
      state: "queued",
      status: "Never exported",
      verb: null,
      attention: "act",
    });
    expect(
      episode({
        exportState: { phase: "cancelled", detail: "Stopped" },
        files: files("reveal"),
      }).status,
    ).toBe("Exported 2 h ago");
  });

  it("reads the files a past export left after a reload", () => {
    const never: ExportState = { phase: "never" };
    expect(episode({ exportState: never })).toMatchObject({
      state: "queued",
      status: "Never exported",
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
      verb: null,
      attention: "act",
    });
    expect(
      episode({ exportState: never, files: files("download", false) }).verb,
    ).toBeNull();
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
        filesLoad: "loading",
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
    expect(episode({ exportState: DONE, filesLoad: "loading" }).status).toBe(
      "Exported at 10:40 AM",
    );
  });

  it("holds the Episode row, Next and Listen while the folder loads or fails", () => {
    for (const [filesLoad, status] of [
      ["loading", "Checking the last export"],
      ["error", "Exported files could not be loaded"],
    ] as const) {
      const input = facts({
        exportState: { phase: "never" },
        filesLoad,
        listen: { kind: "none" },
      });
      expect(rowOf(input, "episode")).toMatchObject({
        status,
        verb: null,
        attention: "wait",
      });
      expect(nextOutput(outputRows(input))).toBeNull();
      expect(rowOf(input, "listen").verb).toBeNull();
    }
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
      verb: null,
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
  it("offers Add chapter whether or not there are chapters", () => {
    expect(rowOf(facts({ chapters: 0 }), "chapters")).toMatchObject({
      state: "queued",
      status: "Optional · helps listeners skip around",
      verb: {
        id: "add-chapter",
        label: "Add chapter",
        name: "Add chapter",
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
      verb: {
        id: "retry-links",
        label: "Try again",
        name: "Try again to check your links",
      },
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
      attention: "none",
    });
    expect(listen({ kind: "none" })).toMatchObject({
      state: "queued",
      status: "Optional · a link people can play",
      verb: {
        id: "copy-listen-link",
        label: "Copy link",
        name: "Copy link to the episode",
      },
      attention: "act",
    });
    expect(listen({ ...MADE, networkOnly: true } as ListenFacts)).toMatchObject(
      {
        state: "needs-you",
        status: "Only people on this network can open it",
        verb: { id: "copy-listen-link" },
        attention: "none",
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

  it("has no verb to make a link until the Episode file is current", () => {
    const none: ListenFacts = { kind: "none" };
    for (const exportState of [
      { phase: "never" },
      { ...DONE, phase: "stale", staleReason: "edits" },
      { phase: "running", progress: 0.2, detail: "x" },
      { phase: "failed", cause: "x" },
    ] as ExportState[]) {
      expect(
        rowOf(facts({ exportState, listen: none }), "listen"),
      ).toMatchObject({
        status: "Optional · a link people can play",
        verb: null,
        attention: "none",
      });
    }
    expect(
      rowOf(facts({ exportState: { phase: "never" } }), "listen").verb,
    ).toMatchObject({ id: "copy-listen-link" });
  });

  it("shows Share link instead of Copy link when the OS share sheet is available", () => {
    const shareFacts = (value: ListenFacts) =>
      rowOf(facts({ listen: value, shareLink: true }), "listen");
    expect(shareFacts({ kind: "none" }).verb).toEqual({
      id: "copy-listen-link",
      label: "Share link",
      name: "Share link to the episode",
    });
    expect(shareFacts(MADE).verb).toEqual({
      id: "copy-listen-link",
      label: "Share link",
      name: "Share link to the episode",
    });
    expect(shareFacts({ ...MADE, networkOnly: true }).verb).toEqual({
      id: "copy-listen-link",
      label: "Share link",
      name: "Share link to the episode",
    });
    expect(shareFacts({ kind: "loading" }).verb).toMatchObject({
      id: "copy-listen-link",
      label: "Share link",
      name: "Share link to the episode",
    });
  });
});

describe("the Show notes and feed row", () => {
  const feed = (value: FeedSummary) => rowOf(facts({ feed: value }), "feed");

  it("offers Copy notes once a view is served", () => {
    expect(feed(served(READY)).verb).toEqual({
      id: "copy-notes",
      label: "Copy notes",
      name: "Copy notes",
    });
    expect(feed(served({ ...READY, notesHtml: "" })).verb).toMatchObject({
      id: "copy-notes",
      disabledReason: "Nothing to copy yet.",
    });
    expect(feed(feedSummary({ load: "error", view: null })).verb).toMatchObject(
      {
        id: "retry-feed",
        label: "Try again",
        name: "Try again to load the listing",
      },
    );
    expect(feed(feedSummary({ load: "loading", view: null })).verb).toBeNull();
  });

  it("maps each summary to what Next should do", () => {
    const cases: [FeedSummary, string][] = [
      [feedSummary({ load: "loading", view: null }), "wait"],
      [feedSummary({ load: "error", view: null }), "none"],
      [served(READY, "writing"), "none"],
      [served(READY, "failed"), "act"],
      [served(FIRST_RUN), "none"],
      [served(CHOOSE_SHOW), "none"],
      [served(CHECKS), "none"],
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
  const FIND = { id: "find-clips", label: "Find clips", name: "Find clips" };

  it("counts ideas to decide and clips to export", () => {
    expect(rowOf(facts({ loading: true }), "clips").status).toBe(
      "Loading clips",
    );
    expect(clips({ total: 0, approved: 0, finding: true })).toMatchObject({
      state: "running",
      status: "Finding clips",
      verb: null,
    });
    expect(clips({ total: 0, approved: 0, finding: false })).toMatchObject({
      state: "queued",
      status: "Optional · short clips to share",
      verb: FIND,
      attention: "none",
    });
    expect(clips({ total: 1, approved: 0, finding: false })).toMatchObject({
      status: "1 idea to decide",
      verb: null,
      attention: "act",
    });
    expect(clips({ total: 3, approved: 0, finding: false }).status).toBe(
      "3 ideas to decide",
    );
    expect(clips({ total: 3, approved: 2, finding: false })).toMatchObject({
      state: "done",
      status: "2 clips to export · 1 idea to decide",
      verb: null,
      attention: "act",
    });
    expect(clips({ total: 2, approved: 2, finding: false })).toMatchObject({
      state: "done",
      status: "2 clips to export",
      verb: FIND,
      attention: "none",
    });
    expect(clips({ total: 1, approved: 1, finding: false }).status).toBe(
      "1 clip to export",
    );
  });
});

describe("nextOutput", () => {
  const NONE: ListenFacts = { kind: "none" };
  const noIdeas = { total: 2, approved: 2, finding: false };
  const ideas = { total: 3, approved: 1, finding: false };
  const next = (overrides: Partial<OutputFacts>) =>
    nextOutput(outputRows(facts({ clips: noIdeas, ...overrides })));
  const model: ExportState = {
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
  };

  it("marks the Episode file whenever it needs an export", () => {
    for (const exportState of [
      { phase: "never" },
      { phase: "confirming" },
      model,
      { phase: "failed", cause: "x" },
      { ...DONE, phase: "stale", staleReason: "edits" },
      { phase: "cancelled", detail: "x" },
    ] as ExportState[])
      expect(next({ exportState, listen: NONE, clips: ideas })).toBe("episode");
  });

  it("marks nothing while the whole episode exports, checks or loads", () => {
    const holds: Partial<OutputFacts>[] = [
      { exportState: { phase: "running", progress: null, detail: "x" } },
      { exportState: { ...DONE, phase: "unconfirmed" } },
      { exportState: { phase: "never" }, filesLoad: "loading" },
      { loading: true },
    ];
    for (const hold of holds)
      expect(next({ ...hold, listen: NONE, clips: ideas })).toBeNull();
    const unconfirmedRows = outputRows(
      facts({
        exportState: { ...DONE, phase: "unconfirmed" },
        listen: NONE,
      }),
    );
    expect(unconfirmedRows.find((r) => r.id === "listen")).toMatchObject({
      attention: "none",
    });
  });

  it("shows non-model export blockers on the Episode file row and marks Episode next", () => {
    expect(
      episode({
        exportState: { phase: "never" },
        exportBlocker: "Choose a format first.",
      }),
    ).toMatchObject({
      state: "needs-you",
      status: "Choose a format first",
      attention: "act",
    });
    expect(
      next({
        exportState: DONE,
        exportBlocker: "Remove unavailable formats before exporting.",
        listen: NONE,
      }),
    ).toBe("episode");
    expect(
      episode({
        exportState: { phase: "never" },
        exportBlocker: "Wait for the settings to load.",
      }),
    ).toMatchObject({
      state: "queued",
      status: "Checking export settings",
      attention: "wait",
    });
  });

  it("marks the Listen link once the export is current and no link is live", () => {
    expect(next({ listen: NONE, feed: served(STALE), clips: ideas })).toBe(
      "listen",
    );
    expect(next({ listen: { kind: "loading" }, clips: ideas })).toBeNull();
  });

  it("never marks a link that needs a mix, failed, is off or reaches only this network", () => {
    for (const listen of [
      { kind: "needs-mix" },
      { kind: "failed" },
      { kind: "blocked", reason: "Off." },
      { ...MADE, networkOnly: true },
      MADE,
    ] as ListenFacts[])
      expect(next({ listen })).toBeNull();
  });

  it("marks the feed for a blocker, never while it writes or is optional", () => {
    expect(next({ feed: served(STALE) })).toBe("feed");
    expect(next({ feed: served(READY, "failed") })).toBe("feed");
    expect(next({ feed: served({ ...CHECKS, file: "current" }) })).toBe("feed");
    for (const feed of [
      served(READY, "writing"),
      served(FIRST_RUN),
      served(CHOOSE_SHOW),
      served(CHECKS),
      served(READY),
      feedSummary({ load: "error", view: null }),
    ])
      expect(next({ feed, clips: ideas })).toBe("clips");
  });

  it("does not skip past a feed that is loading", () => {
    expect(
      next({
        listen: MADE,
        feed: feedSummary({ load: "loading", view: null }),
        clips: ideas,
      }),
    ).toBeNull();
  });

  it("marks Clips only while ideas wait", () => {
    expect(next({ clips: ideas })).toBe("clips");
    expect(next({ clips: { total: 2, approved: 0, finding: false } })).toBe(
      "clips",
    );
    expect(next({ clips: { total: 0, approved: 0, finding: false } })).toBe(
      null,
    );
    expect(next({ clips: { ...ideas, finding: true } })).toBeNull();
    expect(next({})).toBeNull();
  });

  it("never marks Chapters", () => {
    const only = outputRows(facts({ chapters: 0 })).filter(
      (r) => r.id === "chapters",
    );
    expect(only[0]?.verb?.id).toBe("add-chapter");
    expect(nextOutput(only)).toBeNull();
    for (const chapters of [0, 3]) expect(next({ chapters })).toBeNull();
  });

  it("marks the export when chapters changed after it", () => {
    const input = stale({
      ...WROTE,
      chapters: retitleChapter(CHAPTERS, "c2", "The mill"),
    });
    expect(nextOutput(outputRows(input))).toBe("episode");
  });

  it("skips absent outputs", () => {
    expect(next({ listen: null, feed: null, clips: ideas })).toBe("clips");
    expect(next({ listen: null, feed: null })).toBeNull();
  });
});

describe("names", () => {
  it("contain each verb's visible label whole", () => {
    const listens: ListenFacts[] = [
      { kind: "loading" },
      { kind: "failed" },
      { kind: "needs-mix" },
      { kind: "none" },
      MADE,
    ];
    const verbs = listens.flatMap((listen, at) =>
      outputRows(
        facts({
          listen,
          chapters: at,
          clips: { total: at, approved: 0, finding: false },
          feed: [
            served(READY),
            feedSummary({ load: "error", view: null }),
            served(STALE),
          ][at % 3] as FeedSummary,
        }),
      ).flatMap((row) => (row.verb ? [row.verb] : [])),
    );
    expect(new Set(verbs.map((v) => v.id)).size).toBe(7);
    for (const verb of verbs) expect(verb.name).toContain(verb.label);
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
  it("never says MP3, blocker, No notes yet or a deferred line, and never ends in a full stop", () => {
    const states: ExportState[] = [
      DONE,
      { phase: "never" },
      { phase: "confirming" },
      { phase: "failed", cause: "x" },
      { phase: "running", progress: 0.5, detail: "x" },
      { phase: "running", progress: null, detail: "x" },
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
    for (const text of texts.filter(Boolean)) {
      expect(text).not.toMatch(/MP3|blocker|No notes yet|\.$/);
      expect(text).not.toMatch(
        /needs redoing|loudness changed|too loud|No audio yet|Plays the|Update link|Share link|Make link|Export first|Skipped|Use clip|Used|approved|Not exported yet|Export cancelled|Copied/,
      );
    }
  });

  it("maps an in-flight save wait blocker to queued without making Episode file Next", () => {
    const rows = outputRows(
      facts({
        exportState: { phase: "never" },
        exportBlocker: "Saving your changes first.",
      }),
    );
    expect(rows[0]).toMatchObject({
      id: "episode",
      state: "queued",
      attention: "wait",
      status: "Saving your changes",
    });
    expect(nextOutput(rows)).not.toBe("episode");
  });
});

describe("deliver skip", () => {
  it("shows a skipped optional output as Skipped for this episode with no verb and excludes it from Next", () => {
    const rows = outputRows(
      facts({
        chapters: 0,
        listen: { kind: "none" },
        feed: served(FIRST_RUN),
        clips: { total: 0, approved: 0, finding: false },
        deliverSkip: ["chapters", "listen", "feed", "clips"],
      }),
    );
    const byId = new Map(rows.map((r) => [r.id, r]));
    expect(byId.get("chapters")).toMatchObject({
      state: "queued",
      attention: "none",
      status: "Skipped for this episode",
      skipped: true,
      holdsNothing: true,
      verb: null,
    });
    expect(byId.get("listen")).toMatchObject({
      state: "queued",
      attention: "none",
      status: "Skipped for this episode",
      skipped: true,
      verb: null,
    });
    expect(byId.get("feed")).toMatchObject({
      state: "queued",
      attention: "none",
      status: "Skipped for this episode",
      skipped: true,
      verb: null,
    });
    expect(byId.get("clips")).toMatchObject({
      state: "queued",
      attention: "none",
      status: "Skipped for this episode",
      skipped: true,
      verb: null,
    });
    expect(nextOutput(rows)).toBeNull();
  });

  it("ignores stale skip when an output actually holds content", () => {
    const rows = outputRows(
      facts({
        chapters: 2,
        deliverSkip: ["chapters"],
      }),
    );
    const chapters = rows.find((r) => r.id === "chapters");
    expect(chapters).toMatchObject({
      skipped: false,
      holdsNothing: false,
      status: "2 chapters",
    });
  });

  it("walks thenTargetOf past skipped and absent outputs and returns null at the end", () => {
    const rows = outputRows(
      facts({
        chapters: 0,
        listen: undefined,
        feed: served(FIRST_RUN),
        clips: { total: 0, approved: 0, finding: false },
        deliverSkip: ["chapters", "clips"],
      }),
    );
    expect(thenTargetOf("episode", rows)).toBe("feed");
    expect(thenTargetOf("feed", rows)).toBeNull();
  });

  it("prefers live client facts over stale deliverEmpty across every optional output", () => {
    const withContent = outputRows(
      facts({
        chapters: 2,
        listen: MADE,
        feed: served(READY),
        clips: { total: 1, approved: 1, finding: false },
        deliverSkip: ["chapters", "listen", "feed", "clips"],
        deliverEmpty: {
          chapters: true,
          listen: true,
          feed: true,
          clips: true,
        },
      }),
    );
    for (const id of ["chapters", "listen", "feed", "clips"] as const) {
      const row = withContent.find((r) => r.id === id);
      expect(row?.holdsNothing).toBe(false);
      expect(row?.skipped).toBe(false);
    }

    const revokedListen = outputRows(
      facts({
        listen: { kind: "none" },
        deliverSkip: ["listen"],
        deliverEmpty: { listen: false },
      }),
    );
    expect(revokedListen.find((r) => r.id === "listen")).toMatchObject({
      holdsNothing: true,
      skipped: true,
      status: "Skipped for this episode",
    });

    const unskippedDraftFeed = outputRows(
      facts({
        feed: served(FIRST_RUN),
        deliverSkip: ["feed"],
        deliverEmpty: { feed: false },
      }),
    );
    expect(unskippedDraftFeed.find((r) => r.id === "feed")).toMatchObject({
      holdsNothing: false,
      skipped: false,
    });

    const emptyFirstRunFeed = outputRows(
      facts({
        feed: served(FIRST_RUN),
        deliverSkip: ["feed"],
        deliverEmpty: { feed: true },
      }),
    );
    expect(emptyFirstRunFeed.find((r) => r.id === "feed")).toMatchObject({
      holdsNothing: true,
      skipped: true,
      status: "Skipped for this episode",
    });
  });

  it("surfaces Slice 7C export currency, peak alerts, loudness delta, and older Listen link Update verb", () => {
    const markerRunning = outputRows(
      facts({
        exportStatus: {
          exporting: false,
          currency: "running",
          marker_only_exporting: true,
          export_id: null,
          finished_at: null,
          applied_settings: null,
          master_qc: null,
        },
      }),
    );
    expect(markerRunning.find((r) => r.id === "episode")).toMatchObject({
      state: "running",
      status: "Exporting",
      attention: "wait",
    });
    expect(
      markerRunning.find((r) => r.id === "episode")?.progress,
    ).toBeUndefined();

    const needsRedo = outputRows(
      facts({
        exportStatus: {
          exporting: false,
          currency: "needs_redoing",
          marker_only_exporting: false,
          export_id: "e1",
          finished_at: "10:40",
          applied_settings: null,
          master_qc: null,
        },
      }),
    );
    expect(needsRedo.find((r) => r.id === "episode")).toMatchObject({
      state: "needs-you",
      status: "Export needs redoing",
      attention: "act",
    });

    const tooLoud = outputRows(
      facts({
        exportState: {
          phase: "done",
          when: "2 h ago",
          exported: WROTE,
        },
        exportStatus: {
          exporting: false,
          currency: "current",
          marker_only_exporting: false,
          export_id: "e1",
          finished_at: "10:40",
          applied_settings: null,
          master_qc: {
            too_loud: true,
            measured_integrated_lufs: -15.8,
            measured_true_peak_db: -0.8,
            target_integrated_lufs: -16.0,
            target_true_peak_db: -1.5,
            qc_true_peak_tolerance_db: 0.3,
            loudness_changed_lufs: null,
          },
        },
      }),
    );
    expect(tooLoud.find((r) => r.id === "episode")).toMatchObject({
      state: "needs-you",
      status: "Exported 2 h ago · too loud in places",
      attention: "act",
    });

    const loudnessChanged = outputRows(
      facts({
        exportState: {
          phase: "stale",
          when: "2 h ago",
          exported: {
            ...WROTE,
            settings: {
              ...WROTE.settings,
              loudness: "streaming",
            },
          },
          staleReason: "other",
        },
        exportStatus: {
          exporting: false,
          currency: "edited",
          marker_only_exporting: false,
          export_id: "e1",
          finished_at: "10:40",
          applied_settings: null,
          master_qc: {
            too_loud: false,
            measured_integrated_lufs: -16.0,
            measured_true_peak_db: -1.6,
            target_integrated_lufs: -16.0,
            target_true_peak_db: -1.5,
            qc_true_peak_tolerance_db: 0.3,
            loudness_changed_lufs: -14.0,
          },
        },
      }),
    );
    expect(loudnessChanged.find((r) => r.id === "episode")?.status).toBe(
      "Export is out of date · loudness changed to −14 LUFS",
    );

    const olderListen = outputRows(
      facts({
        exportState: {
          phase: "done",
          when: "11:05",
          exported: WROTE,
          settingsStatus: "match",
        },
        listen: {
          kind: "made",
          version: "10:40",
          opened: false,
          networkOnly: false,
          tracked: true,
          older: true,
        },
      }),
    );
    expect(olderListen.find((r) => r.id === "listen")).toMatchObject({
      state: "needs-you",
      status: "Plays the 10:40 export",
      attention: "act",
      verb: {
        id: "update-listen-link",
        label: "Update link",
        name: "Update link to the latest export",
      },
    });
  });
});

it("names the day of an export that wasn't made today", () => {
  vi.useFakeTimers();
  try {
    vi.setSystemTime(new Date(2027, 0, 2, 12));
    const yesterday = new Date(2027, 0, 1, 9, 5);
    const lastYear = new Date(2026, 11, 31, 9, 5);
    const time = yesterday.toLocaleTimeString(undefined, {
      hour: "numeric",
      minute: "2-digit",
    });
    const day = { month: "short", day: "numeric" } as const;
    expect(formatListenExportTime(yesterday.toISOString())).toBe(
      `${yesterday.toLocaleDateString(undefined, day)}, ${time}`,
    );
    expect(formatListenExportTime(lastYear.toISOString())).toBe(
      `${lastYear.toLocaleDateString(undefined, { ...day, year: "numeric" })}, ${time}`,
    );
  } finally {
    vi.useRealTimers();
  }
});
