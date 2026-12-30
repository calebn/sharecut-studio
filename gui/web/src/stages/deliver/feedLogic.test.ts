import { describe, expect, it } from "vitest";
import { at, first } from "../../test/at";
import type { Finding } from "../../types/feedView";
import {
  CHAPTER_ONE,
  CHECKS,
  CHOOSE_SHOW,
  DRIFTED,
  FIRST_RUN,
  PENDING,
  READY,
  STALE,
  UNREADABLE,
} from "./feedFixture";
import {
  checksSummary,
  colorIndexOf,
  editBlock,
  feedBlockers,
  feedSummary,
  fixBlock,
  fixLabel,
  fixShownInPlace,
  formatDate,
  markOf,
  needsInput,
  previewEdit,
  readiness,
  readinessTitle,
  readinessTone,
  sortFindings,
  textFact,
  writeBlockedReason,
  writeLine,
  xmlLines,
} from "./feedLogic";

describe("readiness", () => {
  it("is ready when only optional findings remain", () => {
    expect(readiness(READY)).toEqual({ kind: "ready" });
    expect(readinessTitle({ kind: "ready" })).toBe("Ready to publish");
  });

  it("counts blockers and warnings and leads with the blocker", () => {
    const state = readiness(CHECKS);
    expect(state).toMatchObject({ kind: "open", left: 2, blockers: 1 });
    expect(state.kind === "open" && state.first.key).toBe("item.enclosure.url");
    expect(readinessTitle(state)).toBe("2 things left");
  });

  it("uses the singular for one thing", () => {
    const one = {
      ...PENDING,
      findings: PENDING.findings.filter((f) => f.key !== "item.intro"),
    };
    expect(readinessTitle(readiness(one))).toBe("1 thing left");
  });

  it("counts a lone untitled chapter as one thing left", () => {
    const state = readiness(CHAPTER_ONE);
    expect(state).toMatchObject({ kind: "open", left: 1, blockers: 0 });
    expect(state.kind === "open" && state.first.key).toBe("item.chapters");
    expect(readinessTitle(state)).toBe("1 thing left");
  });

  it("is not ready while a pin whose auto value changed stands", () => {
    const state = readiness(DRIFTED);
    expect(state.kind).toBe("check");
    expect(readinessTitle(state)).toBe("Check the notes");
  });

  it("leads with a one-click fix over an earlier fix-less warning of the same severity", () => {
    const fixLater = CHECKS.findings.find((f) => f.severity === "warn")!;
    const state = readiness({
      ...READY,
      findings: [
        {
          key: "item.chapters",
          severity: "warn",
          platform: null,
          message: "A chapter at 5:12 has no title",
          fix: null,
        },
        fixLater,
      ],
    });
    expect(state).toMatchObject({ kind: "open", left: 2, blockers: 0 });
    expect(state.kind === "open" && state.first).toEqual(fixLater);
  });

  it("keeps a blocker ahead of a fixable warning even when the blocker has no fix", () => {
    const fixWarn = CHECKS.findings.find((f) => f.severity === "warn")!;
    const manualBlocker: Finding = {
      key: null,
      severity: "blocker",
      platform: null,
      message: "Manual blocker.",
      fix: null,
    };
    const state = readiness({
      ...READY,
      findings: [fixWarn, manualBlocker],
    });
    expect(state.kind === "open" && state.first).toEqual(manualBlocker);
  });
});

describe("sortFindings", () => {
  it("orders blockers, warnings, then info and leaves the input alone", () => {
    const input = [...CHECKS.findings].reverse();
    const before = input.map((f) => f.message);
    expect(sortFindings(input).map((f) => f.severity)).toEqual([
      "blocker",
      "warn",
      "info",
      "info",
      "info",
    ]);
    expect(input.map((f) => f.message)).toEqual(before);
  });

  it("places findings with a fix ahead of fix-less findings within the same severity", () => {
    const fixWarn = CHECKS.findings.find((f) => f.severity === "warn")!;
    const chapterWarn = {
      key: "item.chapters",
      severity: "warn" as const,
      platform: null,
      message: "A chapter at 5:12 has no title",
      fix: null,
    };
    const sorted = sortFindings([chapterWarn, fixWarn]);
    expect(sorted).toEqual([fixWarn, chapterWarn]);
  });
});

describe("writeLine", () => {
  it("offers Write when the file is stale and nothing blocks", () => {
    expect(writeLine({ ...READY, file: "stale" })).toEqual({
      status: "Feed file is out of date.",
      action: "Write",
      writing: false,
      blockedReason: undefined,
    });
  });

  it("offers nothing when the file is current or being written", () => {
    expect(writeLine(READY).action).toBeNull();
    expect(writeLine(READY, "writing")).toMatchObject({
      action: null,
      writing: true,
    });
  });

  it("offers a retry after a failed write", () => {
    expect(writeLine(READY, "failed").action).toBe("Try again");
  });

  it("counts what is needed as the reason", () => {
    expect(writeLine(CHECKS).blockedReason).toBe(
      "1 thing needed before you can write the feed file.",
    );
  });
});

describe("marks and fixes", () => {
  it("marks every kind of source with its own words", () => {
    expect(markOf({ kind: "derived", rule: "x" })).toBe("Auto");
    expect(markOf({ kind: "inherited", from: "channel.image" })).toBe(
      "From your show",
    );
    expect(markOf({ kind: "measured", file: "a.wav" })).toBeNull();
    expect(markOf({ kind: "minted", at: "2026-10-23T09:00:00Z" })).toBeNull();
    expect(markOf({ kind: "pinned", by: "agent", drifted: false })).toBe(
      "Agent",
    );
    expect(markOf({ kind: "pinned", by: "guest", drifted: false })).toBe(
      "Guest",
    );
    expect(markOf({ kind: "pinned", by: "person", drifted: false })).toBe(
      "Edited",
    );
  });

  it("looks button words up from the fix and keeps them off the wire", () => {
    const input = { kind: "input", key: "item.enclosure.url" } as const;
    expect(fixLabel(input)).toBe("Add address");
    expect(needsInput(input)).toBe("item.enclosure.url");
    expect(fixLabel({ kind: "command", command: "export_episode" })).toBe(
      "Export episode",
    );
    expect(
      needsInput({
        kind: "edit",
        edit: { op: "set", key: "item.title", value: "x" },
      }),
    ).toBeNull();
    for (const finding of CHECKS.findings as readonly Finding[])
      expect(JSON.stringify(finding)).not.toMatch(/label/);
  });

  it("reads a value of the wrong type as missing", () => {
    expect(textFact(READY.item, "item.duration").source.kind).toBe("pending");
    expect(textFact(READY.item, "item.title").value).toBe(
      "Nobody asked the river",
    );
  });

  it("derives the avatar hue from the name", () => {
    expect(colorIndexOf("Ana Reyes")).toBe(colorIndexOf("Ana Reyes"));
    expect(colorIndexOf("Ana Reyes")).toBeLessThan(8);
  });
});

describe("readiness tone and checks", () => {
  it("is red only for a blocker", () => {
    expect(readinessTone(readiness(CHECKS))).toBe("blocker");
    expect(readinessTone(readiness(DRIFTED))).toBe("warn");
    expect(readinessTone(readiness(READY))).toBe("ok");
    const warnOnly = {
      ...CHECKS,
      findings: CHECKS.findings.filter((f) => f.severity !== "blocker"),
    };
    expect(readinessTone(readiness(warnOnly))).toBe("warn");
  });

  it("counts what to fix, then what to check", () => {
    expect(checksSummary(CHECKS)).toBe("2 to fix");
    expect(checksSummary(DRIFTED)).toBe("1 to check");
    expect(checksSummary(READY)).toBe("All clear");
  });
});

describe("formatting", () => {
  it("splits xml into markup and content", () => {
    expect(xmlLines("<a>hi</a>\n<b/>")).toEqual([
      {
        id: 0,
        segments: [
          { id: 0, text: "<a>", tag: true },
          { id: 1, text: "hi", tag: false },
          { id: 2, text: "</a>", tag: true },
        ],
      },
      { id: 1, segments: [{ id: 0, text: "<b/>", tag: true }] },
    ]);
  });

  it("keeps markup inside CDATA as content, across lines", () => {
    const lines = xmlLines("<d><![CDATA[<p>hi\n</p>]]></d>");
    const one = first(lines);
    const two = at(lines, 1);
    expect(one.segments.map((s) => [s.text, s.tag])).toEqual([
      ["<d>", true],
      ["<![CDATA[", true],
      ["<p>hi", false],
    ]);
    expect(two.segments.map((s) => [s.text, s.tag])).toEqual([
      ["</p>", false],
      ["]]>", true],
      ["</d>", true],
    ]);
  });
});

describe("what a link may change", () => {
  const set = (key: string, value: string) =>
    ({ op: "set", key, value }) as const;

  it("lets the host change anything", () => {
    expect(
      editBlock("host", set("channel.mediaUrl", "https://x.test/{file}")),
    ).toBeNull();
    expect(
      fixBlock("host", { kind: "command", command: "create_show" }),
    ).toBeNull();
  });

  it("asks an Editor for a hosting address as https only", () => {
    expect(
      editBlock("editor", set("item.enclosure.url", "http://x.test/a.mp3")),
    ).toBe(
      "Episode hosting address must be an https address with no spaces or special characters.",
    );
    expect(
      editBlock("editor", set("item.enclosure.url", "https://x.test/a.mp3")),
    ).toBeNull();
  });

  it("lets an Editor change episode and plain show values", () => {
    expect(editBlock("editor", set("item.title", "A"))).toBeNull();
    expect(editBlock("editor", set("channel.author", "Ana"))).toBeNull();
    expect(
      editBlock("editor", set("channel.person[Ana].role", "host")),
    ).toBeNull();
    expect(editBlock("editor", { op: "unset", key: "item.intro" })).toBeNull();
    expect(
      editBlock(
        "editor",
        set("channel.image", "https://cdn.example.test/a.jpg"),
      ),
    ).toBeNull();
  });

  it("leaves the show, the hosting address and local art with the host", () => {
    for (const edit of [
      set("show", "field-notes"),
      set("channel.mediaUrl", "https://x.test/{file}"),
      set("channel.image", "/Users/ana/cover.jpg"),
      set("guid", "x"),
    ])
      expect(editBlock("editor", edit)).not.toBeNull();
  });

  it("lets a Viewer change nothing", () => {
    expect(editBlock("viewer", set("item.title", "A"))).toBe(
      "This link can read the listing but not change it.",
    );
    expect(
      fixBlock("viewer", { kind: "command", command: "write_feed" }),
    ).not.toBeNull();
  });

  it("lets an Editor write and choose https artwork but not set up the show", () => {
    expect(
      fixBlock("editor", { kind: "command", command: "write_feed" }),
    ).toBeNull();
    expect(
      fixBlock("editor", { kind: "command", command: "choose_art" }),
    ).toBeNull();
    for (const command of [
      "create_show",
      "link_show",
      "export_episode",
    ] as const)
      expect(fixBlock("editor", { kind: "command", command })).toBe(
        "Only the host can change this.",
      );
    expect(
      fixBlock("editor", { kind: "input", key: "channel.mediaUrl" }),
    ).not.toBeNull();
    expect(
      fixBlock("editor", { kind: "input", key: "channel.title" }),
    ).toBeNull();
  });
});

describe("previewEdit", () => {
  const view = {
    item: {},
    channel: {},
  } as unknown as Parameters<typeof previewEdit>[0];

  it("shows a set value as pinned by whoever sent it", () => {
    const next = previewEdit(
      view,
      { op: "set", key: "item.title", value: "A" },
      "guest",
    );
    expect(next.item["item.title"]).toEqual({
      value: "A",
      source: { kind: "pinned", by: "guest", drifted: false },
    });
    expect(
      previewEdit(
        view,
        { op: "set", key: "channel.author", value: "Ana" },
        "person",
      ).channel["channel.author"]?.value,
    ).toBe("Ana");
  });

  it("waits for the service on an unset, a blank, or a key it does not show", () => {
    expect(
      previewEdit(view, { op: "unset", key: "item.title" }, "person"),
    ).toBe(view);
    expect(
      previewEdit(
        view,
        { op: "set", key: "item.title", value: "  " },
        "person",
      ),
    ).toBe(view);
    expect(
      previewEdit(view, { op: "set", key: "show", value: "x" }, "person"),
    ).toBe(view);
  });
});

const blocker = (
  message: string,
  fix: Finding["fix"],
  key: string | null = null,
): Finding => ({ key, severity: "blocker", platform: "RSS", message, fix });

describe("feedBlockers", () => {
  it("leads with the show, then the hosting address with its input", () => {
    expect(feedBlockers(FIRST_RUN)).toEqual([
      { id: "show", label: "Your show", hint: "Set it up above", fix: null },
      {
        id: "key:item.enclosure.url",
        label: "Episode hosting address",
        fix: { kind: "input", key: "item.enclosure.url" },
      },
    ]);
  });

  it("collapses the two export findings into one", () => {
    const exportFix = { kind: "command", command: "export_episode" } as const;
    const view = {
      ...READY,
      findings: [
        blocker("The feed needs the file size.", exportFix, "item.length"),
        blocker("The feed needs the file type.", exportFix, "item.type"),
      ],
    };
    expect(feedBlockers(view)).toEqual([
      {
        id: "command:export_episode",
        label: "An MP3 or M4A export",
        fix: exportFix,
      },
    ]);
  });

  it("groups the show's findings and says where to choose it", () => {
    expect(first(feedBlockers(CHOOSE_SHOW)).hint).toBe("Choose it above");
    const unreadable = feedBlockers(UNREADABLE);
    expect(unreadable.filter((item) => item.id === "show")).toHaveLength(1);
    expect(unreadable.map((item) => item.id)).toEqual([
      "show",
      "key:item.enclosure.url",
    ]);
  });

  it("keeps an unknown blocker's own words and names artwork", () => {
    const art = { kind: "command", command: "choose_art" } as const;
    const view = {
      ...READY,
      findings: [
        blocker("The feed is too large for Apple.", null),
        blocker("Apple needs artwork.", art),
      ],
    };
    expect(feedBlockers(view)).toEqual([
      {
        id: "message:The feed is too large for Apple.",
        label: "The feed is too large for Apple.",
        fix: null,
      },
      { id: "command:choose_art", label: "Show artwork", fix: art },
    ]);
  });

  it("tells an Editor and a Viewer that the host sets the show up", () => {
    for (const access of ["editor", "viewer"] as const)
      expect(first(feedBlockers(FIRST_RUN, access)).hint).toBe(
        "The host sets it up",
      );
  });

  it("groups a show finding without a show command", () => {
    const view = {
      ...FIRST_RUN,
      findings: [blocker("The show is missing.", null, "show")],
    };
    expect(feedBlockers(view)).toEqual([
      { id: "show", label: "Your show", hint: "Set it up above", fix: null },
    ]);
  });

  it("keys a fix that edits a value, and labels show fields", () => {
    const edit = {
      kind: "edit",
      edit: { op: "set", key: "item.title", value: "Episode 1" },
    } as const;
    const about = { kind: "input", key: "channel.description" } as const;
    const view = {
      ...READY,
      findings: [
        blocker("The title is empty.", edit, "item.title"),
        blocker("Apple needs a show description.", about),
      ],
    };
    expect(feedBlockers(view)).toEqual([
      { id: "key:item.title", label: "Episode title", fix: edit },
      { id: "key:channel.description", label: "Show description", fix: about },
    ]);
  });

  it("lists blockers after warnings that came first", () => {
    const art = { kind: "command", command: "choose_art" } as const;
    const view = {
      ...READY,
      findings: [
        { ...blocker("Worth a look.", null), severity: "warn" as const },
        blocker("Apple needs artwork.", art),
      ],
    };
    expect(feedBlockers(view).map((item) => item.id)).toEqual([
      "command:choose_art",
    ]);
  });

  it("never names the feed's internals", () => {
    for (const view of [FIRST_RUN, CHOOSE_SHOW, UNREADABLE, CHECKS, PENDING])
      for (const item of feedBlockers(view))
        expect(item.label).not.toMatch(/guid|CDATA|XML|itunes/i);
  });
});

describe("writeBlockedReason", () => {
  it("counts the grouped items and matches the write line", () => {
    expect(writeBlockedReason([])).toBeUndefined();
    expect(writeBlockedReason(feedBlockers(CHECKS))).toBe(
      "1 thing needed before you can write the feed file.",
    );
    expect(writeBlockedReason(feedBlockers(FIRST_RUN))).toBe(
      "2 things needed before you can write the feed file.",
    );
    for (const view of [FIRST_RUN, CHECKS, PENDING])
      expect(writeLine(view).blockedReason).toBe(
        writeBlockedReason(feedBlockers(view)),
      );
  });
});

describe("fixShownInPlace", () => {
  const create = { kind: "command", command: "create_show" } as const;
  const link = { kind: "command", command: "link_show" } as const;

  it("is true only for the show's own commands while its card is up", () => {
    expect(fixShownInPlace(create, FIRST_RUN)).toBe(true);
    expect(fixShownInPlace(link, CHOOSE_SHOW)).toBe(true);
    expect(fixShownInPlace(create, READY)).toBe(false);
    expect(fixShownInPlace(link, READY)).toBe(false);
    expect(
      fixShownInPlace({ kind: "command", command: "choose_art" }, FIRST_RUN),
    ).toBe(false);
    expect(
      fixShownInPlace({ kind: "input", key: "item.enclosure.url" }, FIRST_RUN),
    ).toBe(false);
  });
});

describe("feedSummary", () => {
  const ready = (view: typeof READY, request?: "writing" | "failed") =>
    feedSummary({ load: "ready", view, request });
  const withFindings = (view: typeof READY, findings: Finding[]) => ({
    ...view,
    findings: [...view.findings, ...findings],
  });
  const warn: Finding = {
    key: null,
    severity: "warn",
    platform: "Apple",
    message: "The art is small.",
    fix: null,
  };
  const need = blocker("Apple needs a show description.", {
    kind: "input",
    key: "channel.description",
  });

  it("loads, fails, and keeps a served view during a reload", () => {
    expect(feedSummary({ load: "loading", view: null })).toMatchObject({
      kind: "loading",
      state: "queued",
      status: "Loading the listing",
    });
    expect(feedSummary({ load: "error", view: null })).toMatchObject({
      kind: "error",
      state: "failed",
      status: "Could not load the listing",
    });
    expect(feedSummary({ load: "loading", view: READY })).toMatchObject({
      kind: "current",
      status: "Feed file is up to date",
    });
  });

  it("lets a write in flight or a failed one win over the file", () => {
    expect(ready(FIRST_RUN, "writing")).toMatchObject({
      kind: "writing",
      state: "running",
      status: "Writing the feed file",
    });
    expect(ready(STALE, "failed")).toMatchObject({
      kind: "write-failed",
      state: "failed",
      status: "Could not write the feed file",
    });
  });

  it("asks for the show before anything else", () => {
    expect(ready(FIRST_RUN)).toMatchObject({
      kind: "no-show",
      state: "queued",
      status: "Optional · name your show once, then it fills in",
      needs: 2,
    });
    expect(ready(CHOOSE_SHOW)).toMatchObject({
      kind: "choose-show",
      status: "Optional · choose which show this episode is in",
    });
  });

  it("says what a stale or unwritten file still needs", () => {
    expect(ready(STALE)).toMatchObject({
      kind: "stale",
      state: "needs-you",
      status: "Feed file is out of date",
    });
    expect(ready(withFindings(STALE, [need]))).toMatchObject({
      status: "Feed file is out of date · 1 thing needed before writing",
    });
    expect(ready(PENDING)).toMatchObject({
      kind: "not-written",
      state: "queued",
      status: "Optional · 1 thing needed before writing",
    });
    expect(ready(withFindings(PENDING, [need]))).toMatchObject({
      status: "Optional · 2 things needed before writing",
    });
    expect(ready({ ...READY, file: "none" })).toMatchObject({
      kind: "not-written",
      status: "Ready to write the feed file",
    });
  });

  it("checks a current file that something now blocks or that drifted", () => {
    expect(ready(withFindings(READY, [need]))).toMatchObject({
      kind: "check",
      state: "needs-you",
      status: "Feed file is up to date · 1 thing needed before writing again",
    });
    expect(ready({ ...DRIFTED, file: "current" })).toMatchObject({
      kind: "check",
      status: "Check the notes",
    });
  });

  it("counts warnings on a current file, never info", () => {
    expect(ready(withFindings(READY, [warn]))).toMatchObject({
      kind: "current",
      state: "done",
      status: "Feed file is up to date · 1 worth fixing",
    });
    expect(ready(READY)).toMatchObject({
      kind: "current",
      status: "Feed file is up to date",
      needs: 0,
    });
  });

  it("counts the same items the checklist shows and knows when notes exist", () => {
    for (const view of [FIRST_RUN, CHECKS, PENDING, UNREADABLE])
      expect(ready(view).needs).toBe(feedBlockers(view).length);
    expect(ready(READY).notes).toBe(true);
    expect(ready({ ...READY, notesHtml: "" }).notes).toBe(false);
  });
});

it("shows the person's own day for an evening export", () => {
  expect(formatDate(new Date(2026, 11, 28, 23, 30).toISOString())).toBe(
    "Dec 28, 2026",
  );
  expect(formatDate(new Date(2026, 11, 28, 0, 30).toISOString())).toBe(
    "Dec 28, 2026",
  );
});

it("shows a date set without a time as that day", () => {
  expect(formatDate("2026-12-28")).toBe("Dec 28, 2026");
});

it("shows midnight UTC with its time, since it can be an afternoon in America", () => {
  const at = new Date("2026-12-28T00:00:00Z");
  const shown = formatDate("2026-12-28T00:00:00Z");
  expect(shown).toContain(`${at.getDate()}, 2026`);
  expect(shown).toMatch(/\d{1,2}:00\s[AP]M\s\S+$/);
});
