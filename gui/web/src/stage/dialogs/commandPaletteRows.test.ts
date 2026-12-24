import { beforeEach, describe, expect, it } from "vitest";
import type { RecentProject } from "../../api";
import { COMMANDS, listCatalogIds } from "../../commands/catalog";
import { buildCommandContext } from "../../commands/context";
import { registerDawCommands } from "../../commands/register";
import {
  NO_STAGE_HANDOFF_REASON,
  offerStageHandoff,
} from "../../commands/stageHandoff";
import { KEYMAP_COMMANDS, keymapCommandById } from "../../keymap/registry";
import { shareProjectKey } from "../../shareMode";
import { useDawStore } from "../../state/dawStore";
import { minimalProject } from "../../test/fixtures";
import paletteStoryMeta from "./CommandPaletteView.stories";
import { paletteCommands, paletteEntries } from "./commandPaletteRows";
import { searchPaletteCommands } from "./paletteSearch";

const rowsNow = () => paletteCommands(buildCommandContext());

describe("paletteCommands on Home", () => {
  beforeEach(() => {
    registerDawCommands();
    useDawStore.setState({ project: null, projectPath: "" });
  });

  it("lists only the catalog commands marked for Home, all runnable with no project", () => {
    const rows = paletteCommands(buildCommandContext(), "home");
    expect(rows.map((r) => r.id).sort()).toEqual(
      [
        "help.diagnosticsBundle",
        "help.guides",
        "mcp.connect",
        "models.open",
        "project.open",
        "segment.library",
        "settings.open",
      ].sort(),
    );
    expect(rows.filter((r) => r.disabledReason != null)).toEqual([]);
    expect(rows.filter((r) => r.group === "help").map((r) => r.id)).toEqual([
      "help.diagnosticsBundle",
      "help.guides",
    ]);
  });
});

describe("paletteCommands", () => {
  beforeEach(() => {
    registerDawCommands();
    useDawStore.getState().hydrate("/tmp/p.json", minimalProject());
  });

  it("lists every runnable catalog command once, keyed or not", () => {
    const expected = listCatalogIds().filter(
      (id) =>
        COMMANDS[id]?.paletteRunnable !== false &&
        !id.startsWith("video.") &&
        id !== "ui.toggleCommandPalette",
    );
    expect(
      rowsNow()
        .map((r) => r.id)
        .sort(),
    ).toEqual([...expected].sort());
  });

  it("describes every row in its own words, apart from the reason it is greyed", () => {
    const rows = rowsNow();
    expect(rows.filter((r) => !r.description).map((r) => r.id)).toEqual([]);
    expect(rows.filter((r) => r.description === r.label)).toEqual([]);
    const reveal = rows.find((r) => r.id === "view.revealSelection");
    expect(reveal?.description).toBe("Scrolls the timeline to the selection");
    expect(reveal?.disabledReason).toBe("Nothing selected");
    expect(rows.find((r) => r.id === "range.play")?.description).toBe(
      "Plays only the selected range, once",
    );
  });

  it("names no key in a description, since keys can be remapped", () => {
    const keys = [...new Set(KEYMAP_COMMANDS.flatMap((c) => c.keys))];
    const escape = (key: string) =>
      key.replace(/[\\^$.*+?()[\]{}|/-]/g, "\\$&");
    const named = rowsNow().filter((r) => {
      const text = r.description ?? "";
      return (
        /\b(Ctrl|Cmd|Mod|Shift|Alt|Option|Esc|Escape|Enter|Space|Backspace|Tab|F\d+)\b|\(\S{1,2}\)/.test(
          text,
        ) ||
        keys.some((key) =>
          key.length > 1
            ? new RegExp(`\\b${escape(key)}\\b`).test(text)
            : !/\d/.test(key) &&
              new RegExp(`(^|[\\s(])${escape(key)}([\\s).,;]|$)`).test(text),
        )
      );
    });
    expect(named.map((r) => `${r.id}: ${r.description}`)).toEqual([]);
  });

  it("lists J and L with honest labels, found by search and keyed apart", () => {
    const rows = rowsNow();
    expect(rows.find((r) => r.id === "transport.shuttleBack")).toMatchObject({
      label: "Play in reverse (-1×, -2×, -4×)",
      shortcut: expect.stringMatching(/J$/),
      defaultKey: "J",
      disabledReason: null,
    });
    expect(rows.find((r) => r.id === "transport.shuttleForward")).toMatchObject(
      {
        label: "Speed up (your speed, 2×, 4×)",
        shortcut: expect.stringMatching(/L$/),
        defaultKey: "L",
        disabledReason: null,
      },
    );
    expect(searchPaletteCommands(rows, "shuttle").map((r) => r.id)).toEqual(
      expect.arrayContaining([
        "transport.shuttleBack",
        "transport.shuttleForward",
      ]),
    );
  });

  it("carries the keymap shortcut, default key and collision note", () => {
    const blade = rowsNow().find((r) => r.id === "edit.bladeCut");
    expect(blade).toMatchObject({
      label: "Split at playhead",
      category: "edit",
      shortcut: expect.stringMatching(/K$/),
      defaultKey: keymapCommandById("edit.bladeCut")?.keys[0],
      note: "Ctrl+K splits; K alone pauses and returns",
    });
    const showCut = rowsNow().find((r) => r.id === "view.showCutAway");
    expect(showCut?.shortcut).toBeNull();
    expect(showCut?.defaultKey).toBeUndefined();
  });

  it.each([
    ["mp3", "export.deliverables"],
    ["wav", "export.deliverables"],
    ["loudness", "export.deliverables"],
    ["razor", "edit.bladeCut"],
    ["invite", "share.manage"],
    ["reverses", "history.undo"],
    ["countdown", "record.setPreRoll"],
    ["visibility", "record.setGuestsSeeNotes"],
  ])("finds what people call it: %s → %s", (query, id) => {
    expect(searchPaletteCommands(rowsNow(), query).map((r) => r.id)).toContain(
      id,
    );
  });

  it("ranks Hear (keyword match) ahead of description-only matches for the play query", () => {
    const orderedIds = searchPaletteCommands(rowsNow(), "play").map(
      (r) => r.id,
    );
    const hearIdx = orderedIds.indexOf("edit.hear");
    expect(hearIdx).toBeGreaterThanOrEqual(0);
    expect(orderedIds.indexOf("range.arm")).toBeGreaterThan(hearIdx);
    expect(orderedIds.indexOf("edit.hearBefore")).toBeGreaterThan(hearIdx);
  });

  it("excludes Set session target from the palette so it cannot reset a staged target", () => {
    expect(rowsNow().find((r) => r.id === "record.setTarget")).toBeUndefined();
  });

  it("mirrors the open Prepare hand-off state on Take the hand-off", () => {
    const handoffReason = () =>
      rowsNow().find((r) => r.id === "stage.handoff")?.disabledReason;
    expect(handoffReason()).toBe(NO_STAGE_HANDOFF_REASON);

    const withdrawBlocked = offerStageHandoff({
      run: () => undefined,
      disabledReason: "Still getting ready",
    });
    expect(handoffReason()).toBe("Still getting ready");
    withdrawBlocked();

    const withdrawReady = offerStageHandoff({ run: () => undefined });
    expect(handoffReason()).toBeNull();
    withdrawReady();
  });

  it("treats focus-only gates as met, as a pointer click does", () => {
    useDawStore.setState({ timelineFocused: false, stage: "review" });
    const play = rowsNow().find((r) => r.id === "transport.togglePlay");
    expect(play?.disabledReason).toBeNull();
  });

  it("leaves host-only commands out of a review link and keeps their reason for the host", () => {
    expect(
      rowsNow().find((r) => r.id === "transport.shuttleBack")?.disabledReason,
    ).toBeNull();
    useDawStore.setState({ projectPath: "/tmp/empty.json", project: null });
    expect(
      rowsNow().find((r) => r.id === "export.deliverables")?.disabledReason,
    ).toBe("No project loaded");
    useDawStore
      .getState()
      .hydrate(shareProjectKey("tok"), minimalProject(), "view", ["play"]);
    expect(
      rowsNow().find((r) => r.id === "export.deliverables"),
    ).toBeUndefined();
  });

  it("puts the five stage commands and the hand-off in Stages, with the stage icons, and help.* in Help", () => {
    const rows = rowsNow();
    const stages = rows.filter((r) => r.group === "stages");
    expect(stages.map((r) => r.id).sort()).toEqual(
      ["deliver", "edit", "handoff", "prepare", "record", "review"].map(
        (id) => `stage.${id}`,
      ),
    );
    expect(stages.filter((r) => r.icon === undefined).map((r) => r.id)).toEqual(
      ["stage.handoff"],
    );
    expect(stages.find((r) => r.id === "stage.record")?.icon).toBe("record");
    expect(rows.filter((r) => r.group === "help").map((r) => r.id)).toEqual([
      "help.diagnosticsBundle",
      "help.guides",
    ]);
    expect(rows.find((r) => r.id === "edit.bladeCut")?.group).toBeUndefined();
  });

  it("gives verb-table commands their verb icon and leaves others without", () => {
    const rows = new Map(rowsNow().map((r) => [r.id, r]));
    expect(rows.get("transport.togglePlay")?.icon).toBe("play");
    expect(rows.get("view.showCutAway")?.icon).toBeUndefined();
  });

  it("leaves out the stages a guest link cannot enter", () => {
    useDawStore
      .getState()
      .hydrate(shareProjectKey("tok"), minimalProject(), "view", ["play"]);
    const rows = new Map(rowsNow().map((r) => [r.id, r]));
    expect(rows.has("stage.deliver")).toBe(false);
    expect(rows.has("stage.edit")).toBe(false);
    expect(rows.get("stage.review")?.disabledReason).toBeNull();
  });

  it("keeps the story fixture in step with the catalog and keymap", () => {
    const live = new Map(rowsNow().map((r) => [r.id, r]));
    for (const row of paletteStoryMeta.args?.commands ?? []) {
      const actual = live.get(row.id);
      expect(actual, row.id).toBeDefined();
      expect({
        label: row.label,
        category: row.category,
        defaultKey: row.defaultKey,
      }).toEqual({
        label: actual?.label,
        category: actual?.category,
        defaultKey: actual?.defaultKey,
      });
    }
  });
});

describe("paletteEntries", () => {
  const recentProject = (path: string, extra: Partial<RecentProject> = {}) =>
    ({
      path,
      name: path.split("/").at(-1) ?? path,
      opened_at: "",
      edited_at: null,
      duration_sec: null,
      stage: "edit",
      chip: { text: "Ready", state: "ready" },
      peaks: [],
      folder_missing: false,
      ...extra,
    }) satisfies RecentProject;
  const sources = {
    chapters: [
      { time: 90, title: "Outro" },
      { time: 5, title: "Intro" },
    ],
    projects: [
      recentProject("/p/a"),
      recentProject("/p/b", { folder_missing: true }),
      recentProject("/tmp/p.json"),
    ],
    people: [
      {
        clientId: "c1",
        name: "Ana",
        srName: "Ana",
        roleLabel: "Editor",
        following: true,
      },
    ],
    projectPath: "/tmp/p.json",
  };

  beforeEach(() => {
    registerDawCommands();
    useDawStore.getState().hydrate("/tmp/p.json", minimalProject());
  });

  it("builds chapters by time, people and other projects, each on a registry command", () => {
    const entries = paletteEntries(buildCommandContext(), sources);
    expect(entries.map((e) => [e.group, e.label, e.commandId, e.args])).toEqual(
      [
        ["projects", "a", "project.open", { path: "/p/a" }],
        ["people", "Ana", "presence.follow", { clientId: "c1" }],
        ["chapters", "Intro", "transport.seek", { sec: 5 }],
        ["chapters", "Outro", "transport.seek", { sec: 90 }],
      ],
    );
    expect(entries.find((e) => e.group === "people")?.verb).toBe(
      "Stop following",
    );
    for (const e of entries) {
      expect(COMMANDS[e.commandId], e.id).toBeDefined();
    }
  });

  it("labels whitespace-only and invisible-only chapters as Untitled chapter", () => {
    const rows = paletteEntries(buildCommandContext(), {
      ...sources,
      chapters: [
        { time: 5, title: "   " },
        { time: 15, title: "\u200b\u2060\u00ad" },
        { time: 30, title: "\u200bWrapped\u00ad" },
      ],
    })
      .filter((e) => e.group === "chapters")
      .map((e) => e.label);
    expect(rows).toEqual(["Untitled chapter", "Untitled chapter", "Wrapped"]);
  });

  it("shows the link role as the context, and says when they are followed", () => {
    const people = (following: boolean, roleLabel: string | null) => ({
      ...sources,
      people: [
        {
          clientId: "g3",
          name: "Guest ·3",
          srName: "Guest 3",
          roleLabel,
          following,
          goTo: true,
        },
      ],
    });
    const rows = (src: ReturnType<typeof people>) =>
      paletteEntries(buildCommandContext(), src)
        .filter((e) => e.group === "people")
        .map((e) => [e.label, e.srLabel, e.context, e.verb]);
    expect(rows(people(false, "Commenter"))).toEqual([
      ["Guest ·3", "Guest 3", "Commenter", "Follow"],
      ["Guest ·3", "Guest 3", "Commenter", "Go to"],
    ]);
    expect(rows(people(true, "Commenter"))[0]).toEqual([
      "Guest ·3",
      "Guest 3",
      "Commenter, following",
      "Stop following",
    ]);
    expect(rows(people(true, null))[0]?.[2]).toBe("following");
    expect(rows(people(false, null))[0]?.[2]).toBe("");
  });

  it("adds a Go to row only for a person there is somewhere to go to", () => {
    const entries = paletteEntries(buildCommandContext(), {
      ...sources,
      people: [
        {
          clientId: "c1",
          name: "Ana",
          srName: "Ana",
          roleLabel: "Editor",
          following: false,
          goTo: true,
        },
        {
          clientId: "c2",
          name: "Bo",
          srName: "Bo",
          roleLabel: "Viewer",
          following: false,
        },
      ],
    });
    expect(
      entries
        .filter((e) => e.commandId === "presence.goTo")
        .map((e) => [e.id, e.verb, e.args]),
    ).toEqual([["person:goTo:c1", "Go to", { clientId: "c1" }]]);
  });

  it("gives chapters that share a time and title distinct, stable ids", () => {
    const build = () =>
      paletteEntries(buildCommandContext(), {
        ...sources,
        chapters: [
          { time: 5, title: "" },
          { time: 5, title: "" },
          { time: 5, title: "Intro" },
        ],
      })
        .filter((e) => e.group === "chapters")
        .map((e) => e.id);
    const ids = build();
    expect(new Set(ids).size).toBe(3);
    expect(build()).toEqual(ids);
  });

  it("leaves Projects out on a guest link but keeps chapters and people", () => {
    useDawStore
      .getState()
      .hydrate(shareProjectKey("tok"), minimalProject(), "view", ["play"]);
    const groups = new Set(
      paletteEntries(buildCommandContext(), sources).map((e) => e.group),
    );
    expect([...groups].sort()).toEqual(["chapters", "people"]);
  });

  it("returns nothing for an empty project with no people", () => {
    expect(
      paletteEntries(buildCommandContext(), {
        ...sources,
        chapters: [],
        projects: [],
        people: [],
      }),
    ).toEqual([]);
  });
});

describe("palette search over the live catalog", () => {
  beforeEach(() => {
    registerDawCommands();
    useDawStore.getState().hydrate("/tmp/p.json", minimalProject());
  });

  const found = (query: string) =>
    searchPaletteCommands(rowsNow(), query).map((r) => r.id);

  it.each(["level", "levels"])("finds what sets a level for %s", (query) => {
    expect(found(query).sort()).toEqual([
      "edit.inspect",
      "export.deliverables",
      "track.duckUnderSpeech",
    ]);
  });

  it.each(["shortcut", "shortcuts", "keyboard shortcuts"])(
    "finds where shortcuts are for %s",
    (query) => {
      expect(found(query).sort()).toEqual(["help.guides", "settings.open"]);
    },
  );
});
