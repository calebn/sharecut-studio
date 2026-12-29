import { describe, expect, it } from "vitest";
import { MOBILE_GESTURES } from "../../commands/gestures";
import { at as indexAt } from "../../test/at";
import {
  groupPaletteCommands,
  groupPaletteEntries,
  PALETTE_GESTURES,
  PALETTE_HOME_GESTURES,
  type PaletteCommand,
  type PaletteEntry,
  searchPaletteCommands,
  searchPaletteEntries,
  searchPaletteGestures,
} from "./paletteSearch";

function cmd(
  id: string,
  label: string,
  category: PaletteCommand["category"],
  extra: Partial<PaletteCommand> = {},
): PaletteCommand {
  return {
    id,
    label,
    category,
    shortcut: null,
    disabledReason: null,
    ...extra,
  };
}

const COMMANDS: PaletteCommand[] = [
  cmd("transport.togglePlay", "Play / pause", "transport", {
    shortcut: "Space",
  }),
  cmd("view.fitTracksHeight", "Fit tracks to window height", "view"),
  cmd("export.bounce", "Bounce…", "ui"),
  cmd("export.deliverables", "Export deliverables…", "ui", {
    shortcut: "⌘E",
    keywords: ["mp3", "master"],
  }),
  cmd("help.diagnosticsBundle", "Export diagnostics…", "ui", {
    disabledReason: "Project create/open is host-only",
  }),
  cmd("daw.transcript.findReplace", "Transcript find and replace", "view"),
];

const ids = (rows: PaletteCommand[]) => rows.map((r) => r.id);

describe("searchPaletteCommands", () => {
  it("returns every command for an empty query", () => {
    expect(ids(searchPaletteCommands(COMMANDS, "   "))).toEqual(ids(COMMANDS));
  });

  it("ranks label prefixes first and runnable before unavailable", () => {
    expect(ids(searchPaletteCommands(COMMANDS, "export"))).toEqual([
      "export.deliverables",
      "help.diagnosticsBundle",
    ]);
  });

  it("matches words in any order across label, category and shortcut", () => {
    expect(ids(searchPaletteCommands(COMMANDS, "height fit"))).toEqual([
      "view.fitTracksHeight",
    ]);
    expect(ids(searchPaletteCommands(COMMANDS, "app bounce"))).toEqual([
      "export.bounce",
    ]);
    expect(ids(searchPaletteCommands(COMMANDS, "space"))).toEqual([
      "transport.togglePlay",
    ]);
  });

  it("reads a plural as its singular only when the plural matches nothing", () => {
    expect(ids(searchPaletteCommands(COMMANDS, "heights"))).toEqual([
      "view.fitTracksHeight",
    ]);
    expect(ids(searchPaletteCommands(COMMANDS, "diagnostics"))).toEqual([
      "help.diagnosticsBundle",
    ]);
    expect(ids(searchPaletteCommands(COMMANDS, "deliverables"))).toEqual([
      "export.deliverables",
    ]);
    expect(searchPaletteCommands(COMMANDS, "gas")).toEqual([]);
  });

  it("ranks a label word match above a category match", () => {
    expect(ids(searchPaletteCommands(COMMANDS, "tran"))).toEqual([
      "daw.transcript.findReplace",
      "transport.togglePlay",
    ]);
  });

  it("matches catalog keywords, below label matches", () => {
    expect(ids(searchPaletteCommands(COMMANDS, "mp3"))).toEqual([
      "export.deliverables",
    ]);
    expect(
      ids(
        searchPaletteCommands(
          [cmd("view.master", "Master meter", "view"), ...COMMANDS],
          "master",
        ),
      ),
    ).toEqual(["view.master", "export.deliverables"]);
  });

  it("matches command description words below label matches", () => {
    const described = [
      cmd("view.reversePrefix", "Reverse clip list", "view"),
      cmd("history.undo", "Undo", "history", {
        description: "Reverses your last change",
      }),
    ];
    expect(ids(searchPaletteCommands(described, "reverse last"))).toEqual([
      "history.undo",
    ]);
    expect(ids(searchPaletteCommands(described, "reverse"))).toEqual([
      "view.reversePrefix",
      "history.undo",
    ]);
  });

  it("ranks a description-only match below title and keyword matches", () => {
    const list = [
      cmd("a.described", "Alpha", "view", { description: "Reverses it" }),
      cmd("b.keyword", "Beta", "view", { keywords: ["reverse"] }),
      cmd("c.title", "Reverse gamma", "view"),
    ];
    expect(ids(searchPaletteCommands(list, "reverse"))).toEqual([
      "c.title",
      "b.keyword",
      "a.described",
    ]);
  });

  it("keeps a query whose words are split between title and description in its title tier", () => {
    const list = [
      cmd("a.described", "Alpha", "view", {
        description: "Sends the export range elsewhere",
      }),
      cmd("b.title", "Export selected range", "view"),
      cmd("c.partial", "Export deliverables", "view", {
        description: "Sends the range",
      }),
    ];
    expect(ids(searchPaletteCommands(list, "export range"))).toEqual([
      "b.title",
      "c.partial",
      "a.described",
    ]);
  });

  it("finds nothing for a word no command has", () => {
    expect(searchPaletteCommands(COMMANDS, "xylophone")).toEqual([]);
  });

  it.each(["", "   "])(
    "ranks blank disabledReason %j as unavailable after runnable commands",
    (blank) => {
      const list = [
        cmd("a.blocked", "Export blocked", "ui", { disabledReason: blank }),
        cmd("b.ready", "Export ready", "ui"),
      ];
      expect(ids(searchPaletteCommands(list, "export"))).toEqual([
        "b.ready",
        "a.blocked",
      ]);
    },
  );
});

describe("groupPaletteCommands", () => {
  it("groups consecutive rows by category in the order given", () => {
    expect(
      groupPaletteCommands(COMMANDS).map((g) => [g.category, ids(g.rows)]),
    ).toEqual([
      ["transport", ["transport.togglePlay"]],
      ["view", ["view.fitTracksHeight"]],
      [
        "ui",
        ["export.bounce", "export.deliverables", "help.diagnosticsBundle"],
      ],
      ["view", ["daw.transcript.findReplace"]],
    ]);
  });
});

describe("palette entries", () => {
  const entries: PaletteEntry[] = [
    {
      id: "chapter:0:Intro",
      group: "chapters",
      label: "Intro",
      context: "0:00",
      verb: "Go to",
      commandId: "transport.seek",
      args: { sec: 0 },
    },
    {
      id: "person:a",
      group: "people",
      label: "Ana",
      context: "editor",
      verb: "Follow",
      commandId: "presence.follow",
      args: { clientId: "a" },
    },
    {
      id: "project:/x",
      group: "projects",
      label: "Intro show",
      verb: "Open",
      commandId: "project.open",
      args: { path: "/x" },
    },
  ];

  it("groups in Projects, People, Chapters order and drops empty groups", () => {
    expect(groupPaletteEntries(entries).map((g) => g.group)).toEqual([
      "projects",
      "people",
      "chapters",
    ]);
    expect(groupPaletteEntries([])).toEqual([]);
  });

  it("matches every word in label, context or group name, label prefixes first", () => {
    expect(searchPaletteEntries(entries, "").length).toBe(3);
    expect(
      searchPaletteEntries(entries, "editor ana").map((e) => e.id),
    ).toEqual(["person:a"]);
    expect(searchPaletteEntries(entries, "chapters").map((e) => e.id)).toEqual([
      "chapter:0:Intro",
    ]);
    expect(
      searchPaletteEntries(entries, "show intro").map((e) => e.id),
    ).toEqual(["project:/x"]);
    expect(searchPaletteEntries(entries, "zzz")).toEqual([]);
  });
});

describe("group names in search", () => {
  const stage = {
    ...cmd("stage.edit", "Go to Edit", "navigation"),
    group: "stages",
  } as PaletteCommand;
  const help = {
    ...cmd("help.x", "Export diagnostics…", "ui"),
    group: "help",
  } as PaletteCommand;
  it("matches a grouped command by its group name", () => {
    expect(ids(searchPaletteCommands([stage, help], "stages"))).toEqual([
      "stage.edit",
    ]);
    expect(ids(searchPaletteCommands([stage, help], "help"))).toEqual([
      "help.x",
    ]);
  });
});

describe("PALETTE_GESTURES", () => {
  it("has one row per project-scope gesture, the first being Undo", () => {
    expect(PALETTE_GESTURES).toHaveLength(
      MOBILE_GESTURES.filter((g) => g.scope === "project").length,
    );
    expect(PALETTE_GESTURES[0]).toEqual({
      id: "gesture:two-finger-tap",
      gesture: "Two-finger tap",
      result: "Undo",
      keywords: ["undo"],
    });
  });

  it("keeps the Home rows apart", () => {
    expect(PALETTE_HOME_GESTURES.map((g) => g.gesture)).toEqual([
      "Hold a project",
      "Swipe left on a project",
    ]);
  });
});

describe("searchPaletteGestures", () => {
  const names = (q: string) =>
    searchPaletteGestures(PALETTE_GESTURES, q).map((g) => g.gesture);
  const at = (...rows: number[]) =>
    rows.map((n) => indexAt(PALETTE_GESTURES, n - 1).gesture);
  it("returns every gesture for an empty query, the group name or touch", () => {
    expect(names("")).toHaveLength(12);
    expect(names("  ")).toHaveLength(12);
    expect(names("gestures")).toHaveLength(12);
    expect(names("touch")).toHaveLength(12);
  });
  it("finds a gesture by its name, result or keyword", () => {
    expect(names("Pinch")).toEqual(["Pinch"]);
    expect(names("zoom")).toEqual(["Pinch"]);
    expect(names("two-finger tap")).toEqual(["Two-finger tap"]);
    expect(names("resolve")).toEqual(at(9));
    expect(names("create")).toEqual(at(5));
  });
  it("finds the holds by long press and the swipes by swipe", () => {
    expect(names("long press")).toEqual(at(3, 4, 5, 6));
    expect(names("swipe")).toEqual(at(9, 10, 11, 12));
  });
  it("ranks a gesture name that starts with the query before a result that does", () => {
    const rows = [
      { id: "a", gesture: "Hold", result: "Open", keywords: [] },
      { id: "b", gesture: "Open", result: "Hold", keywords: [] },
      { id: "c", gesture: "Tap", result: "Hold it", keywords: ["x"] },
    ];
    expect(searchPaletteGestures(rows, "hold").map((r) => r.id)).toEqual([
      "a",
      "b",
      "c",
    ]);
    expect(searchPaletteGestures(rows, "open").map((r) => r.id)).toEqual([
      "b",
      "a",
    ]);
  });
  it("rejects a word no gesture, result or keyword contains", () => {
    expect(names("blade")).toEqual([]);
    expect(names("pinch blade")).toEqual([]);
    expect(names("inspect")).toEqual([]);
  });
});
