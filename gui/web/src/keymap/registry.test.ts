import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { COMMANDS } from "../commands/catalog";
import {
  argsFromKeyEvent,
  ariaKeyShortcutsFor,
  displayShortcutFor,
  displayShortcutKeys,
  formatShortcutKeys,
  ignoresKeyRepeat,
  KEYMAP_CATEGORY_ORDER,
  KEYMAP_COMMANDS,
  keymapByCategory,
  keymapCommandById,
  keysWithDoubtfulRemap,
  matchKeymapCommand,
  matchKeymapCommands,
  remapConflict,
  remapMayNotFire,
  titleWithShortcut,
} from "./registry";
import { _resetKeymapOverridesForTests, setKeymapOverride } from "./remaps";
import { formatChordsInText } from "./shortcutDisplay";

function keyEvent(
  partial: Partial<
    Pick<
      KeyboardEvent,
      "key" | "code" | "metaKey" | "ctrlKey" | "altKey" | "shiftKey"
    >
  >,
) {
  return {
    key: "a",
    code: "KeyA",
    metaKey: false,
    ctrlKey: false,
    altKey: false,
    shiftKey: false,
    ...partial,
  };
}

describe("keymap registry", () => {
  it("ignores key repeat on Export deliverables so a held Mod+E cannot start a full export", () => {
    expect(keymapCommandById("export.deliverables")?.noRepeat).toBe(true);
  });

  it("binds J and L to shuttle, K to Pause and return, and bare Z to zoom to selection", () => {
    expect(matchKeymapCommand(keyEvent({ key: "j", code: "KeyJ" }))?.id).toBe(
      "transport.shuttleBack",
    );
    expect(matchKeymapCommand(keyEvent({ key: "l", code: "KeyL" }))?.id).toBe(
      "transport.shuttleForward",
    );
    expect(keymapCommandById("transport.shuttleBack")?.noRepeat).toBe(true);
    expect(keymapCommandById("transport.shuttleForward")?.noRepeat).toBe(true);
    expect(keymapCommandById("transport.stop")?.label).toBe("Pause and return");
    expect(matchKeymapCommand(keyEvent({ key: "z", code: "KeyZ" }))?.id).toBe(
      "view.zoomToSelection",
    );
    expect(
      matchKeymapCommand(keyEvent({ key: "z", code: "KeyZ", ctrlKey: true }))
        ?.id,
    ).toBe("history.undo");
  });

  it("labels J and L honestly and lets each be remapped on its own", () => {
    expect(keymapCommandById("transport.shuttleBack")).toMatchObject({
      label: "Play in reverse (-1×, -2×, -4×)",
      keys: ["J"],
    });
    expect(keymapCommandById("transport.shuttleForward")).toMatchObject({
      label: "Speed up (your speed, 2×, 4×)",
      keys: ["L"],
    });
  });

  it("F2 edits a focused word while Enter has no global transcript binding", () => {
    expect(matchKeymapCommand(keyEvent({ key: "F2" }))?.id).toBe(
      "transcript.editWordInline",
    );
    expect(
      matchKeymapCommands(keyEvent({ key: "Enter" })).some((cmd) =>
        cmd.id.startsWith("transcript."),
      ),
    ).toBe(false);
  });
  it("includes stable command ids for transport and stages", () => {
    const ids = KEYMAP_COMMANDS.map((c) => c.id);
    expect(ids).toContain("transport.togglePlay");
    expect(ids).toContain("stage.review");
    expect(ids).toContain("history.undo");
  });

  it("gives each command one main row, and a laptop alias only beside it", () => {
    const main = KEYMAP_COMMANDS.filter((c) => !c.laptopAlias).map((c) => c.id);
    expect(new Set(main).size).toBe(main.length);
    const aliases = KEYMAP_COMMANDS.filter((c) => c.laptopAlias);
    expect(aliases.map((c) => c.id)).toEqual([
      "navigation.goToStart",
      "navigation.goToEnd",
    ]);
    for (const { id } of aliases) {
      expect(main).toContain(id);
      expect(keymapCommandById(id)?.laptopAlias, id).toBeUndefined();
    }
  });

  it("shows Home and End, or the Command chords on a Mac", () => {
    expect(displayShortcutFor("navigation.goToStart", false)).toBe("Home");
    expect(displayShortcutFor("navigation.goToEnd", false)).toBe("End");
    expect(displayShortcutFor("navigation.goToStart", true)).toBe("⌘←");
    expect(titleWithShortcut("Go to end", "navigation.goToEnd", true)).toBe(
      "Go to end (⌘→)",
    );
    expect(ariaKeyShortcutsFor("navigation.goToStart", false)).toBe("Home");
    expect(ariaKeyShortcutsFor("navigation.goToEnd", true)).toBe(
      "Meta+ArrowRight",
    );
  });

  it("remaps the main key only and shows it, keeping the laptop chord", () => {
    _resetKeymapOverridesForTests();
    try {
      setKeymapOverride("navigation.goToStart", ["Q"]);
      const id = (event: Parameters<typeof keyEvent>[0]) =>
        matchKeymapCommand(keyEvent(event))?.id;
      expect(id({ key: "q", code: "KeyQ" })).toBe("navigation.goToStart");
      expect(id({ key: "q", code: "KeyQ", metaKey: true })).toBeUndefined();
      expect(id({ key: "Home", code: "Home" })).toBeUndefined();
      expect(id({ key: "ArrowLeft", code: "ArrowLeft", metaKey: true })).toBe(
        "navigation.goToStart",
      );
      for (const apple of [true, false]) {
        expect(displayShortcutFor("navigation.goToStart", apple)).toBe("Q");
      }
    } finally {
      _resetKeymapOverridesForTests();
    }
  });

  it("KEYMAP_CATEGORY_ORDER lists each category once, covers every command, and has no empty category", () => {
    expect(new Set(KEYMAP_CATEGORY_ORDER).size).toBe(
      KEYMAP_CATEGORY_ORDER.length,
    );
    const known = new Set<string>(KEYMAP_CATEGORY_ORDER);
    for (const cmd of KEYMAP_COMMANDS) {
      expect(known.has(cmd.category), cmd.id).toBe(true);
    }
    const byCategory = keymapByCategory();
    for (const category of KEYMAP_CATEGORY_ORDER) {
      expect(byCategory[category].length, category).toBeGreaterThan(0);
    }
  });

  it("formats display keys", () => {
    expect(formatShortcutKeys(keymapCommandById("edit.bladeCut")!)).toBe(
      "Mod+K",
    );
    expect(formatShortcutKeys(keymapCommandById("transport.togglePlay")!)).toBe(
      "Space",
    );
    expect(formatShortcutKeys(keymapCommandById("history.undo")!)).toBe(
      "Mod+Z",
    );
  });

  it("groups by category for cheatsheet consumers", () => {
    const by = keymapByCategory();
    expect(
      by.navigation.filter((c) => c.id.startsWith("stage.")).map((c) => c.id),
    ).toEqual([
      "stage.record",
      "stage.prepare",
      "stage.edit",
      "stage.review",
      "stage.deliver",
      "stage.handoff",
    ]);
  });

  it("binds nothing to V or Mod+Shift+C, and C is Comment now that the tools are gone", () => {
    for (const event of [
      keyEvent({ key: "v", code: "KeyV" }),
      keyEvent({ key: "c", code: "KeyC", metaKey: true, shiftKey: true }),
    ])
      expect(matchKeymapCommands(event)).toEqual([]);
    for (const id of [
      "tool.select",
      "tool.blade",
      "review.toggleCommentMode",
      "review.exitCommentMode",
    ])
      expect(keymapCommandById(id)).toBeUndefined();
  });

  it("binds the Action bar's keys: C, Shift+C, X, I, ., A, B, S, Shift+S, Shift+Space and M", () => {
    const first = (event: Parameters<typeof keyEvent>[0]) =>
      matchKeymapCommands(keyEvent(event)).map((c) => c.id);
    expect(first({ key: "c", code: "KeyC" })).toEqual([
      "record.marker",
      "comment.draftAt",
    ]);
    expect(first({ key: "C", code: "KeyC", shiftKey: true })).toEqual([
      "edit.addChapter",
    ]);
    expect(first({ key: "x", code: "KeyX" })).toEqual(["edit.keep"]);
    expect(first({ key: "i", code: "KeyI" })).toEqual(["edit.inspect"]);
    expect(first({ key: ".", code: "Period" })).toEqual(["edit.more"]);
    expect(first({ key: "a", code: "KeyA" })).toEqual([
      "edit.hearBefore",
      "transport.hearOriginal",
    ]);
    expect(first({ key: "b", code: "KeyB" })).toEqual(["edit.hearAfter"]);
    expect(first({ key: "s", code: "KeyS" })).toEqual(["edit.split"]);
    expect(first({ key: "S", code: "KeyS", shiftKey: true })).toEqual([
      "track.soloToggle",
    ]);
    expect(first({ key: " ", code: "Space", shiftKey: true })).toEqual([
      "edit.hear",
    ]);
    expect(first({ key: " ", code: "Space" })).toEqual([
      "transport.togglePlay",
    ]);
    expect(first({ key: "m", code: "KeyM" })).toContain("edit.mute");
    expect(first({ key: "x", code: "KeyX", metaKey: true })).toEqual([
      "edit.cut",
    ]);
  });

  it("matches Space and Mod+digit layouts", () => {
    expect(matchKeymapCommand(keyEvent({ key: " ", code: "Space" }))?.id).toBe(
      "transport.togglePlay",
    );
    expect(matchKeymapCommand(keyEvent({ key: "1", code: "Digit1" }))?.id).toBe(
      "video.switchAngle",
    );
    expect(
      matchKeymapCommand(keyEvent({ key: "1", code: "Digit1", metaKey: true }))
        ?.id,
    ).toBe("stage.record");
    expect(
      matchKeymapCommand(keyEvent({ key: "2", code: "Digit2", ctrlKey: true }))
        ?.id,
    ).toBe("stage.prepare");
    expect(formatShortcutKeys(keymapCommandById("stage.edit")!)).toBe("Mod+3");
  });

  it("matches Mod+A / Mod+Shift+A for track targeting", () => {
    expect(
      matchKeymapCommand(keyEvent({ key: "a", code: "KeyA", metaKey: true }))
        ?.id,
    ).toBe("track.selectAll");
    expect(
      matchKeymapCommand(
        keyEvent({
          key: "a",
          code: "KeyA",
          metaKey: true,
          shiftKey: true,
        }),
      )?.id,
    ).toBe("track.deselectAll");
  });

  it("matches Mod chords for edit clipboard, not bare tool keys", () => {
    expect(
      matchKeymapCommand(keyEvent({ key: "v", code: "KeyV", ctrlKey: true }))
        ?.id,
    ).toBe("edit.paste");
    expect(
      matchKeymapCommand(keyEvent({ key: "c", code: "KeyC", metaKey: true }))
        ?.id,
    ).toBe("edit.copy");
    expect(
      matchKeymapCommand(keyEvent({ key: "x", code: "KeyX", metaKey: true }))
        ?.id,
    ).toBe("edit.cut");
  });

  it("matches phase-2 P0 chords", () => {
    expect(matchKeymapCommand(keyEvent({ key: "k", code: "KeyK" }))?.id).toBe(
      "transport.stop",
    );
    expect(
      matchKeymapCommand(keyEvent({ key: "k", code: "KeyK", metaKey: true }))
        ?.id,
    ).toBe("edit.bladeCut");
    expect(
      matchKeymapCommand(keyEvent({ key: "Backspace", code: "Backspace" }))?.id,
    ).toBe("track.remove");
    expect(
      matchKeymapCommands(
        keyEvent({ key: "Backspace", code: "Backspace" }),
      ).map((c) => c.id),
    ).toEqual(["track.remove", "edit.delete"]);
    expect(
      matchKeymapCommand(keyEvent({ key: "Delete", code: "Delete" }))?.id,
    ).toBe("track.remove");
    expect(
      matchKeymapCommands(keyEvent({ key: "Delete", code: "Delete" })).map(
        (c) => c.id,
      ),
    ).toEqual(["track.remove", "edit.delete"]);
    expect(
      matchKeymapCommand(
        keyEvent({ key: "Backspace", code: "Backspace", metaKey: true }),
      )?.id,
    ).toBe("edit.rippleDelete");
    expect(
      matchKeymapCommand(keyEvent({ key: "Home", code: "Home" }))?.id,
    ).toBe("navigation.goToStart");
    expect(matchKeymapCommand(keyEvent({ key: "End", code: "End" }))?.id).toBe(
      "navigation.goToEnd",
    );
    expect(
      matchKeymapCommand(
        keyEvent({ key: "ArrowLeft", code: "ArrowLeft", metaKey: true }),
      )?.id,
    ).toBe("navigation.goToStart");
    expect(
      matchKeymapCommand(
        keyEvent({ key: "ArrowRight", code: "ArrowRight", metaKey: true }),
      )?.id,
    ).toBe("navigation.goToEnd");
    expect(
      matchKeymapCommands(keyEvent({ key: "Escape", code: "Escape" })).map(
        (c) => c.id,
      ),
    ).toEqual([
      "history.returnToNow",
      "video.endLivePin",
      "video.endReview",
      "edit.clearSelection",
      "presence.unfollow",
      "feedback.dismiss",
    ]);
    expect(matchKeymapCommand(keyEvent({ key: "m", code: "KeyM" }))?.id).toBe(
      "room.mute",
    );
    expect(
      matchKeymapCommands(keyEvent({ key: "m", code: "KeyM" })).map(
        (c) => c.id,
      ),
    ).toEqual(["room.mute", "edit.mute"]);
    expect(
      matchKeymapCommands(keyEvent({ key: "c", code: "KeyC" })).map(
        (c) => c.id,
      ),
    ).toEqual(["record.marker", "comment.draftAt"]);
    expect(
      matchKeymapCommands(keyEvent({ key: "r", code: "KeyR" })).map(
        (c) => c.id,
      ),
    ).toEqual(["room.take", "room.stop"]);
    expect(
      matchKeymapCommands(keyEvent({ key: "p", code: "KeyP" })).map(
        (c) => c.id,
      ),
    ).toEqual(["room.pause"]);
    expect(matchKeymapCommand(keyEvent({ key: "s", code: "KeyS" }))?.id).toBe(
      "edit.split",
    );
    expect(
      matchKeymapCommand(keyEvent({ key: "S", code: "KeyS", shiftKey: true }))
        ?.id,
    ).toBe("track.soloToggle");
    expect(matchKeymapCommand(keyEvent({ key: "=", code: "Equal" }))?.id).toBe(
      "view.zoomIn",
    );
    expect(
      matchKeymapCommand(keyEvent({ key: "+", code: "NumpadAdd" }))?.id,
    ).toBe("view.zoomIn");
    expect(matchKeymapCommand(keyEvent({ key: "-", code: "Minus" }))?.id).toBe(
      "view.zoomOut",
    );
    expect(
      matchKeymapCommand(keyEvent({ key: "\\", code: "Backslash" }))?.id,
    ).toBe("view.fit");
  });

  it("ignores bare letter shortcuts when Alt is held", () => {
    expect(
      matchKeymapCommand(keyEvent({ key: "s", code: "KeyS", altKey: true })),
    ).toBeNull();
  });

  it("matches Mod+Z undo and Mod+Shift+Z redo", () => {
    expect(
      matchKeymapCommand(keyEvent({ key: "z", code: "KeyZ", metaKey: true }))
        ?.id,
    ).toBe("history.undo");
    expect(
      matchKeymapCommand(
        keyEvent({
          key: "z",
          code: "KeyZ",
          metaKey: true,
          shiftKey: true,
        }),
      )?.id,
    ).toBe("history.redo");
  });

  it("matches focused clip arrows before Shift playhead nudges", () => {
    expect(
      matchKeymapCommands(
        keyEvent({ key: "ArrowLeft", code: "ArrowLeft", shiftKey: true }),
      )
        .map((command) => command.id)
        .slice(0, 2),
    ).toEqual(["edit.setClipFade", "edit.trimClipEdge"]);
    expect(
      matchKeymapCommands(
        keyEvent({ key: "ArrowLeft", code: "ArrowLeft", shiftKey: true }),
      ).map((command) => command.id),
    ).toContain("navigation.nudgePlayheadBack");
  });

  it("honors remap overrides", () => {
    _resetKeymapOverridesForTests();
    setKeymapOverride("track.soloToggle", ["Q"]);
    expect(
      matchKeymapCommand(keyEvent({ key: "Q", code: "KeyQ", shiftKey: true }))
        ?.id,
    ).toBe("track.soloToggle");
    _resetKeymapOverridesForTests();
  });

  it("keeps a remapped Solo key working without Shift", () => {
    _resetKeymapOverridesForTests();
    setKeymapOverride("track.soloToggle", ["Q"]);
    expect(matchKeymapCommand(keyEvent({ key: "q", code: "KeyQ" }))?.id).toBe(
      "track.soloToggle",
    );
    expect(formatShortcutKeys(keymapCommandById("track.soloToggle")!)).toBe(
      "Q",
    );
    _resetKeymapOverridesForTests();
    expect(
      matchKeymapCommand(keyEvent({ key: "s", code: "KeyS" }))?.id,
    ).not.toBe("track.soloToggle");
  });
});

describe("bare transport keys", () => {
  it("ignore Shift and Alt", () => {
    for (const [key, code] of [
      ["j", "KeyJ"],
      ["l", "KeyL"],
      ["z", "KeyZ"],
    ] as const) {
      const ids = (extra: object) =>
        matchKeymapCommands(keyEvent({ key, code, ...extra })).map((c) => c.id);
      expect(ids({ shiftKey: true })).toEqual([]);
      expect(ids({ altKey: true })).toEqual([]);
    }
  });

  it("flags a remap onto a key another command holds", () => {
    _resetKeymapOverridesForTests();
    expect(remapConflict("track.soloToggle", "L")?.id).toBe(
      "transport.shuttleForward",
    );
    expect(remapConflict("track.soloToggle", "z")?.id).toBe(
      "view.zoomToSelection",
    );
    expect(remapConflict("track.soloToggle", "Q")).toBeUndefined();
    expect(remapConflict("transport.shuttleBack", "J")).toBeUndefined();
  });
});

describe("remap checks", () => {
  beforeEach(() => _resetKeymapOverridesForTests());
  afterEach(() => _resetKeymapOverridesForTests());

  it("refuses a key another command holds through a remap, not the one it gave up", () => {
    setKeymapOverride("edit.split", ["Q"]);
    expect(remapConflict("view.fit", "q")?.id).toBe("edit.split");
    expect(remapConflict("edit.keep", "s")?.id).toBeUndefined();
  });

  it("checks F10 on the Create menu under Shift", () => {
    setKeymapOverride("edit.split", ["F10"]);
    expect(remapConflict("create.menu", "F10")?.id).toBeUndefined();
  });

  it.each([
    ["view.trackHeightIncrease", "-", "view.trackHeightDecrease"],
    ["view.trackHeightIncrease", "z", undefined],
    ["view.fit", ">", "transport.cyclePlaybackSpeed"],
    ["edit.split", ">", undefined],
    ["edit.addChapter", "F10", "create.menu"],
    ["edit.split", "F10", undefined],
    ["edit.split", "?", "ui.toggleCommandPalette"],
    ["create.menu", "t", "view.toggleScript"],
    ["create.menu", "F10", undefined],
  ])("checks %s on %j", (id, key, holder) => {
    expect(remapConflict(id, key)?.id).toBe(holder);
  });

  it.each([
    ["transport.cyclePlaybackSpeed", ">", undefined],
    ["track.soloToggle", "Q", "track.soloToggle"],
  ])("a remapped %s holds its new key without Shift", (id, glyph, holder) => {
    setKeymapOverride(id, ["Q"]);
    expect(remapConflict("edit.keep", "q")?.id).toBe(id);
    expect(remapConflict("view.fit", glyph)?.id).toBe(holder);
  });

  it.each([..."0123456789`=[]\\;',."])(
    "warns that %j may not fire on a command that adds Shift",
    (key) => {
      expect(remapMayNotFire("history.redo", key)).toBe(true);
    },
  );

  it.each([
    ["edit.addChapter", "=", true],
    ["edit.copy", "?", true],
    ["history.redo", "x", false],
    ["history.redo", "F2", false],
    ["history.redo", "F10", false],
    ["history.redo", "10", false],
    ["history.redo", "?", false],
    ["history.redo", "-", false],
    ["history.redo", "/", false],
    ["edit.copy", "+", false],
    ["edit.copy", "1", false],
    ["track.soloToggle", "1", false],
    ["view.fit", "?", false],
  ])("says whether %s on %j may not fire", (id, key, warned) => {
    expect(remapMayNotFire(id, key)).toBe(warned);
  });
});

describe("a remap that may not fire", () => {
  beforeEach(() => _resetKeymapOverridesForTests());
  afterEach(() => _resetKeymapOverridesForTests());

  function chordsThatFire(id: string): string[] {
    const fired: string[] = [];
    for (const row of KEYMAP_COMMANDS.filter((c) => c.id === id)) {
      for (const key of row.keys) {
        for (let bits = 0; bits < 8; bits++) {
          const mods = {
            ctrlKey: (bits & 1) !== 0,
            altKey: (bits & 2) !== 0,
            shiftKey: (bits & 4) !== 0,
          };
          const event = keyEvent({
            key: key === "Space" ? " " : key,
            code: key === "Space" || key === " " ? "Space" : "",
            ...mods,
          });
          if (matchKeymapCommands(event, false).some((c) => c.id === id)) {
            fired.push(`${key} ${bits}`);
          }
        }
      }
    }
    return fired;
  }

  const doubtful = [
    ...new Set(
      KEYMAP_COMMANDS.filter(
        (c) => c.keys.length > 0 && c.remappable !== false,
      ).map((c) => c.id),
    ),
  ].flatMap((id) =>
    ["1", "?"]
      .filter((key) => remapMayNotFire(id, key))
      .map((key) => [id, key] as const),
  );

  it("covers commands that add Shift and commands that exclude it", () => {
    expect(doubtful).toEqual(
      expect.arrayContaining([
        ["history.redo", "1"],
        ["edit.hear", "1"],
        ["edit.copy", "?"],
      ]),
    );
  });

  it.each(doubtful)(
    "leaves %s firing on its old chords after adding %j",
    (id, key) => {
      const before = chordsThatFire(id);
      expect(before).not.toEqual([]);
      setKeymapOverride(id, keysWithDoubtfulRemap(id, key));
      expect(chordsThatFire(id)).toEqual(before);
    },
  );

  it("holds both keys against other commands", () => {
    setKeymapOverride(
      "history.redo",
      keysWithDoubtfulRemap("history.redo", "1"),
    );
    expect(remapConflict("track.deselectAll", "z")?.id).toBe("history.redo");
    expect(remapConflict("track.deselectAll", "1")?.id).toBe("history.redo");
  });
});

describe("Alt chords", () => {
  it("matches Alt+= (key or macOS ≠) and Alt+NumpadAdd to track height increase", () => {
    expect(
      matchKeymapCommand(keyEvent({ key: "=", code: "Equal", altKey: true }))
        ?.id,
    ).toBe("view.trackHeightIncrease");
    expect(
      matchKeymapCommand(
        keyEvent({ key: "≠", code: "Equal", altKey: true }),
        true,
      )?.id,
    ).toBe("view.trackHeightIncrease");
    expect(
      matchKeymapCommand(
        keyEvent({ key: "+", code: "NumpadAdd", altKey: true }),
      )?.id,
    ).toBe("view.trackHeightIncrease");
  });

  it("matches Alt+- (key or macOS –) to track height decrease", () => {
    expect(
      matchKeymapCommand(keyEvent({ key: "-", code: "Minus", altKey: true }))
        ?.id,
    ).toBe("view.trackHeightDecrease");
    expect(
      matchKeymapCommand(
        keyEvent({ key: "–", code: "Minus", altKey: true }),
        true,
      )?.id,
    ).toBe("view.trackHeightDecrease");
  });

  it("leaves plain = as zoom, never track height", () => {
    expect(matchKeymapCommand(keyEvent({ key: "=", code: "Equal" }))?.id).toBe(
      "view.zoomIn",
    );
    expect(
      matchKeymapCommands(keyEvent({ key: "=", code: "Equal" })).map(
        (c) => c.id,
      ),
    ).not.toContain("view.trackHeightIncrease");
  });

  it("does not match Mod+Alt+=", () => {
    expect(
      matchKeymapCommand(
        keyEvent({
          key: "=",
          code: "Equal",
          altKey: true,
          metaKey: true,
        }),
      ),
    ).toBeNull();
  });

  it("displays and formats Alt+= / Alt+-", () => {
    const increase = keymapCommandById("view.trackHeightIncrease")!;
    expect(formatShortcutKeys(increase)).toBe("Alt+=");
    expect(displayShortcutKeys(increase, true)).toBe("⌥=");
    expect(displayShortcutKeys(increase, false)).toBe("Alt+=");
    expect(ariaKeyShortcutsFor("view.trackHeightDecrease")).toContain("Alt");
  });

  it("matches a remapped Alt row by physical code on macOS", () => {
    _resetKeymapOverridesForTests();
    setKeymapOverride("view.trackHeightIncrease", ["]"]);
    expect(
      matchKeymapCommand(
        keyEvent({ key: "’", code: "BracketRight", altKey: true }),
        true,
      )?.id,
    ).toBe("view.trackHeightIncrease");
    expect(
      matchKeymapCommand(
        keyEvent({ key: "]", code: "BracketRight", altKey: true }),
        true,
      )?.id,
    ).toBe("view.trackHeightIncrease");
    setKeymapOverride("view.trackHeightIncrease", ["K"]);
    expect(
      matchKeymapCommand(
        keyEvent({ key: "˚", code: "KeyK", altKey: true }),
        true,
      )?.id,
    ).toBe("view.trackHeightIncrease");
    setKeymapOverride("view.trackHeightIncrease", ["["]);
    expect(
      matchKeymapCommand(
        keyEvent({ key: "”", code: "BracketLeft", altKey: true }),
        true,
      )?.id,
    ).toBe("view.trackHeightIncrease");
    _resetKeymapOverridesForTests();
  });

  it("does not add code-derived keys without Alt", () => {
    expect(
      matchKeymapCommands(keyEvent({ key: "≠", code: "Equal" }), true).map(
        (c) => c.id,
      ),
    ).not.toContain("view.zoomIn");
  });

  it("ignores the physical code when Alt types a printable ASCII key", () => {
    _resetKeymapOverridesForTests();
    setKeymapOverride("view.trackHeightIncrease", ["A"]);
    // AZERTY: the physical KeyA key types "q".
    expect(
      matchKeymapCommands(
        keyEvent({ key: "q", code: "KeyA", altKey: true }),
        true,
      ).map((c) => c.id),
    ).not.toContain("view.trackHeightIncrease");
    _resetKeymapOverridesForTests();
    // Windows Dvorak: the physical Equal key types "]".
    expect(
      matchKeymapCommands(
        keyEvent({ key: "]", code: "Equal", altKey: true }),
        true,
      ).map((c) => c.id),
    ).not.toContain("view.trackHeightIncrease");
  });

  it("matches a macOS dead-key Alt chord by physical code", () => {
    _resetKeymapOverridesForTests();
    setKeymapOverride("view.trackHeightIncrease", ["E"]);
    expect(
      matchKeymapCommand(
        keyEvent({ key: "Dead", code: "KeyE", altKey: true }),
        true,
      )?.id,
    ).toBe("view.trackHeightIncrease");
    _resetKeymapOverridesForTests();
  });

  it("never matches Alt rows by physical code off Apple platforms", () => {
    _resetKeymapOverridesForTests();
    // German QWERTZ: the physical Minus key types "ß"; "-" is on Slash.
    expect(
      matchKeymapCommands(
        keyEvent({ key: "ß", code: "Minus", altKey: true }),
        false,
      ).map((c) => c.id),
    ).not.toContain("view.trackHeightDecrease");
    // German dead acute on the physical Equal key.
    expect(
      matchKeymapCommands(
        keyEvent({ key: "Dead", code: "Equal", altKey: true }),
        false,
      ).map((c) => c.id),
    ).not.toContain("view.trackHeightIncrease");
    // Cyrillic: the physical KeyA key types "ф".
    setKeymapOverride("view.trackHeightIncrease", ["A"]);
    expect(
      matchKeymapCommands(
        keyEvent({ key: "ф", code: "KeyA", altKey: true }),
        false,
      ).map((c) => c.id),
    ).not.toContain("view.trackHeightIncrease");
    _resetKeymapOverridesForTests();
    // The layout's own ASCII key still matches.
    expect(
      matchKeymapCommand(
        keyEvent({ key: "-", code: "Slash", altKey: true }),
        false,
      )?.id,
    ).toBe("view.trackHeightDecrease");
  });
});

describe("a layout that types another script", () => {
  const ids = (e: Parameters<typeof keyEvent>[0]) =>
    matchKeymapCommands(keyEvent(e), false).map((c) => c.id);

  it("runs the shortcut on the key's Latin letter", () => {
    expect(ids({ key: "я", code: "KeyZ", ctrlKey: true })).toContain(
      "history.undo",
    );
    expect(
      ids({ key: "Ζ", code: "KeyZ", ctrlKey: true, shiftKey: true }),
    ).toContain("history.redo");
    expect(ids({ key: "ы", code: "KeyS" })).toContain("edit.split");
  });

  it("leaves a Latin layout's own letters alone", () => {
    // AZERTY types "w" on the physical Z key.
    expect(ids({ key: "w", code: "KeyZ", ctrlKey: true })).not.toContain(
      "history.undo",
    );
    expect(ids({ key: "é", code: "KeyZ", ctrlKey: true })).toEqual([]);
    expect(ids({ key: "µ", code: "KeyM" })).toEqual([]);
  });

  it("does nothing for Shift with a letter on a sign's key", () => {
    expect(ids({ key: "Х", code: "BracketLeft", shiftKey: true })).toEqual([]);
  });

  it("keeps a letter that a shortcut was set to", () => {
    setKeymapOverride("edit.split", ["Ф"]);
    expect(ids({ key: "ф", code: "KeyA" })).toEqual(["edit.split"]);
    _resetKeymapOverridesForTests();
  });
});

describe("displayShortcutKeys", () => {
  it("uses platform modifiers instead of Mod", () => {
    const redo = keymapCommandById("history.redo")!;
    expect(displayShortcutKeys(redo, true)).toBe("⌘⇧Z");
    expect(displayShortcutKeys(redo, false)).toBe("Ctrl+Shift+Z");
  });

  it("keeps bare keys and names Space", () => {
    expect(displayShortcutKeys(keymapCommandById("edit.split")!, true)).toBe(
      "S",
    );
    expect(
      displayShortcutKeys(keymapCommandById("track.soloToggle")!, true),
    ).toBe("⇧S");
    expect(displayShortcutKeys(keymapCommandById("edit.hear")!, false)).toBe(
      "Shift+Space",
    );
    expect(
      displayShortcutKeys(keymapCommandById("transport.togglePlay")!, false),
    ).toBe("Space");
  });
});

describe("remapped shortcuts", () => {
  it("replace the key only, so display and matching agree", () => {
    _resetKeymapOverridesForTests();
    setKeymapOverride("history.redo", ["X"]);
    const redo = keymapCommandById("history.redo")!;
    expect(formatShortcutKeys(redo)).toBe("Mod+Shift+X");
    expect(displayShortcutKeys(redo, true)).toBe("⌘⇧X");
    expect(
      matchKeymapCommand(
        keyEvent({ key: "X", code: "KeyX", metaKey: true, shiftKey: true }),
      )?.id,
    ).toBe("history.redo");
    // Bare X alone must not look bound in menus nor fire Redo.
    expect(
      matchKeymapCommand(keyEvent({ key: "x", code: "KeyX" }))?.id,
    ).not.toBe("history.redo");
    _resetKeymapOverridesForTests();
  });

  it("normalize a typed combo to its key", () => {
    _resetKeymapOverridesForTests();
    setKeymapOverride("history.redo", ["Mod+Shift+Y"]);
    expect(displayShortcutFor("history.redo", false)).toBe("Ctrl+Shift+Y");
    expect(
      matchKeymapCommand(
        keyEvent({ key: "Y", code: "KeyY", ctrlKey: true, shiftKey: true }),
      )?.id,
    ).toBe("history.redo");
    _resetKeymapOverridesForTests();
  });
});

describe("shortcut helpers by command id", () => {
  it("titleWithShortcut omits empty parentheses", () => {
    expect(titleWithShortcut("Go to Record", "stage.record", true)).toBe(
      "Go to Record (⌘1)",
    );
    expect(titleWithShortcut("Anything", "not.a.command")).toBe("Anything");
  });

  it("format menu labels and aria-keyshortcuts per platform", () => {
    expect(displayShortcutFor("export.deliverables", true)).toBe("⌘E");
    expect(displayShortcutFor("export.bounce", true)).toBeUndefined();
    expect(displayShortcutFor("not.a.command")).toBeUndefined();
    expect(ariaKeyShortcutsFor("export.deliverables", true)).toBe("Meta+E");
    expect(ariaKeyShortcutsFor("export.deliverables", false)).toBe("Control+E");
    expect(ariaKeyShortcutsFor("transport.togglePlay", true)).toBe("Space");
  });
});

describe("held keys", () => {
  it("don't auto-repeat the M and S toggles", () => {
    const row = (id: string) => {
      const cmd = keymapCommandById(id);
      if (!cmd) {
        throw new Error(id);
      }
      return cmd;
    };
    expect(ignoresKeyRepeat({ repeat: true }, row("edit.mute"))).toBe(true);
    expect(ignoresKeyRepeat({ repeat: true }, row("track.soloToggle"))).toBe(
      true,
    );
    expect(ignoresKeyRepeat({ repeat: false }, row("edit.mute"))).toBe(false);
    expect(
      ignoresKeyRepeat(
        { repeat: true },
        row("navigation.nudgePlayheadForward"),
      ),
    ).toBe(false);
  });

  it("save an edit once, but for the clip edge nudges, which save on release", () => {
    const repeats = KEYMAP_COMMANDS.filter(
      (cmd) => cmd.keys.length && COMMANDS[cmd.id]?.mutates && !cmd.noRepeat,
    ).map((cmd) => cmd.id);
    expect(repeats).toEqual([
      "edit.setClipFade",
      "edit.trimClipEdge",
      // Escape: with the pin ended, the next repeat finds none.
      "video.endLivePin",
    ]);
  });

  it("a held Space toggles Play once", () => {
    const toggle = keymapCommandById("transport.togglePlay");
    if (!toggle) {
      throw new Error("transport.togglePlay");
    }
    expect(ignoresKeyRepeat({ repeat: true }, toggle)).toBe(true);
    expect(ignoresKeyRepeat({ repeat: false }, toggle)).toBe(false);
  });

  it("opens the create menu on Shift+F10 and the Menu key, not on a bare F10 (#1877)", () => {
    expect(
      matchKeymapCommands(keyEvent({ key: "F10", shiftKey: true })).map(
        (cmd) => cmd.id,
      ),
    ).toContain("create.menu");
    expect(
      matchKeymapCommands(keyEvent({ key: "ContextMenu" })).map(
        (cmd) => cmd.id,
      ),
    ).toContain("create.menu");
    expect(
      matchKeymapCommands(keyEvent({ key: "F10" })).map((cmd) => cmd.id),
    ).not.toContain("create.menu");
  });
});

describe("Mod+digit by key position", () => {
  const ids = (e: Parameters<typeof keyEvent>[0], apple = false) =>
    matchKeymapCommands(keyEvent(e), apple).map((c) => c.id);

  it("reaches the stages on AZERTY, whose digit row types signs", () => {
    expect(
      ["&", "\u00e9", '"', "'", "("].flatMap((key, i) =>
        ids({ key, code: `Digit${i + 1}`, ctrlKey: true }),
      ),
    ).toEqual([
      "stage.record",
      "stage.prepare",
      "stage.edit",
      "stage.review",
      "stage.deliver",
    ]);
    expect(ids({ key: "&", code: "Digit1", metaKey: true }, true)).toEqual([
      "stage.record",
    ]);
  });

  it("gives way to a shortcut on the character typed", () => {
    setKeymapOverride("edit.copy", ["&"]);
    try {
      expect(ids({ key: "&", code: "Digit1", ctrlKey: true })).toEqual([
        "edit.copy",
      ]);
    } finally {
      _resetKeymapOverridesForTests();
    }
  });
});

describe("a sign that needs AltGr or Option", () => {
  const ids = (
    e: Parameters<typeof keyEvent>[0],
    { apple = false, altGraph = false } = {},
  ) =>
    matchKeymapCommands(
      {
        ...keyEvent(e),
        getModifierState: (name) => altGraph && name === "AltGraph",
      },
      apple,
    ).map((c) => c.id);
  const altGr = { ctrlKey: true, altKey: true };

  it("runs the bare shortcut with AltGr on German Windows", () => {
    const typed = (key: string, code: string) =>
      ids({ key, code, ...altGr }, { altGraph: true });
    expect(typed("[", "Digit8")).toEqual(["timeline.focusPreviousHandle"]);
    expect(typed("]", "Digit9")).toEqual(["timeline.focusNextHandle"]);
    expect(typed("\\", "Minus")).toEqual(["view.fit"]);
  });

  it("runs it with Option on a German Mac, before the camera on that digit", () => {
    expect(
      ids({ key: "]", code: "Digit6", altKey: true }, { apple: true }),
    ).toEqual(["timeline.focusNextHandle", "video.previewAngle"]);
    expect(
      ids(
        { key: "\\", code: "Digit7", altKey: true, shiftKey: true },
        { apple: true },
      ),
    ).toEqual(["view.fit"]);
  });

  it("leaves chords and unbound signs alone", () => {
    expect(ids({ key: "]", code: "BracketRight", ...altGr })).toEqual([]);
    expect(ids({ key: "]", code: "BracketRight", altKey: true })).toEqual([]);
    expect(
      ids({ key: "|", code: "Digit7", altKey: true }, { apple: true }),
    ).toEqual(["video.previewAngle"]);
    expect(
      ids({ key: "-", code: "Minus", altKey: true }, { apple: true }),
    ).toEqual(["view.trackHeightDecrease"]);
    expect(
      ids({ key: "q", code: "KeyQ", ...altGr }, { altGraph: true }),
    ).toEqual([]);
  });
});

describe("Mod+E export and the retired chords", () => {
  it("binds Mod+E to export.deliverables and not Mod+Shift+E", () => {
    expect(
      matchKeymapCommand(keyEvent({ key: "e", code: "KeyE", ctrlKey: true }))
        ?.id,
    ).toBe("export.deliverables");
    expect(
      matchKeymapCommand(
        keyEvent({ key: "E", code: "KeyE", ctrlKey: true, shiftKey: true }),
      ),
    ).toBeNull();
    expect(
      displayShortcutKeys(keymapCommandById("export.deliverables")!, true),
    ).toBe("⌘E");
  });

  it("ignores a stored remap on a keyless row, so a retired chord stays dead", () => {
    setKeymapOverride("export.bounce", ["B"]);
    expect(
      matchKeymapCommand(
        keyEvent({ key: "B", code: "KeyB", ctrlKey: true, shiftKey: true }),
      ),
    ).toBeNull();
    expect(
      matchKeymapCommands(keyEvent({ key: "B", ctrlKey: true })).map(
        (cmd) => cmd.id,
      ),
    ).not.toContain("export.bounce");
    _resetKeymapOverridesForTests();
  });

  it("shows no shortcut for a keyless row that has a stored remap", () => {
    setKeymapOverride("export.bounce", ["J"]);
    expect(displayShortcutFor("export.bounce", false)).toBeUndefined();
    expect(ariaKeyShortcutsFor("export.bounce", false)).toBeUndefined();
    expect(titleWithShortcut("Bounce", "export.bounce", false)).toBe("Bounce");
    _resetKeymapOverridesForTests();
  });

  it("leaves New project, Refresh mix, New track and Bounce to the palette", () => {
    for (const id of [
      "project.new",
      "render.refreshMix",
      "track.add",
      "export.bounce",
    ]) {
      expect(keymapCommandById(id)?.keys, id).toEqual([]);
      expect(keymapCommandById(id)?.notes, id).toContain(
        "Commands and shortcuts only",
      );
    }
    const chords: [string, boolean][] = [
      ["n", false],
      ["b", false],
      ["t", true],
      ["b", true],
    ];
    for (const [key, shiftKey] of chords) {
      expect(
        matchKeymapCommand(
          keyEvent({
            key,
            code: `Key${key.toUpperCase()}`,
            ctrlKey: true,
            shiftKey,
          }),
        ),
        `${key} ${shiftKey}`,
      ).toBeNull();
    }
  });
});

describe("Shift+. across keyboard layouts", () => {
  const SPEED = "transport.cyclePlaybackSpeed";
  const ids = (e: Partial<KeyboardEvent>) =>
    matchKeymapCommands(keyEvent(e), false).map((c) => c.id);

  it.each([
    ["US Shift+. (>)", { key: ">", code: "Period", shiftKey: true }, [SPEED]],
    ["US bare .", { key: ".", code: "Period" }, ["edit.more"]],
    [
      "AZERTY Shift+Comma types . and opens More",
      { key: ".", code: "Comma", shiftKey: true },
      ["edit.more"],
    ],
    [
      "AZERTY Shift+Period types / and is palette only",
      { key: "/", code: "Period", shiftKey: true },
      ["ui.toggleCommandPalette"],
    ],
    [
      "German Shift+Period types : and falls back to speed",
      { key: ":", code: "Period", shiftKey: true },
      [SPEED],
    ],
    [
      "JIS Shift+Period types > and cycles",
      { key: ">", code: "Period", shiftKey: true },
      [SPEED],
    ],
    [
      "ISO Shift+< (IntlBackslash types >) does not cycle",
      { key: ">", code: "IntlBackslash", shiftKey: true },
      [],
    ],
    [
      "a code-less synthetic Shift+> still cycles",
      { key: ">", code: "", shiftKey: true },
      [SPEED],
    ],
  ])("%s", (_name, e, expected) => {
    const got = ids(e);
    if (expected[0] === "ui.toggleCommandPalette") {
      expect(got).toEqual(["ui.toggleCommandPalette"]);
      expect(got).not.toContain(SPEED);
      expect(got).not.toContain("edit.more");
    } else {
      expect(got).toEqual(expected);
    }
  });

  it("Dvorak: Shift on the physical Period key (types E) never cycles speed", () => {
    const got = ids({ key: "E", code: "Period", shiftKey: true });
    expect(got).not.toContain(SPEED);
    expect(got).not.toContain("edit.more");
    expect(got).toEqual(ids({ key: "E", code: "KeyE", shiftKey: true }));
  });

  it("Dvorak: bare Period key (types e) is not More or speed", () => {
    const got = ids({ key: "e", code: "Period" });
    expect(got).not.toContain(SPEED);
    expect(got).not.toContain("edit.more");
  });

  it("keeps ? help and Shift+E rows unshadowed", () => {
    expect(ids({ key: "?", code: "Slash", shiftKey: true })).not.toContain(
      SPEED,
    );
    expect(ids({ key: "E", code: "KeyE", shiftKey: true })).not.toContain(
      SPEED,
    );
  });

  it("does not fall back with a command modifier held", () => {
    expect(
      ids({ key: ":", code: "Period", shiftKey: true, ctrlKey: true }),
    ).not.toContain(SPEED);
  });
});

describe("Commands and shortcuts (/ and ?)", () => {
  const SPEED = "transport.cyclePlaybackSpeed";
  const matchedIds = (e: Partial<KeyboardEvent>) =>
    matchKeymapCommands(keyEvent(e), false).map((c) => c.id);

  it("matches bare /, ?, and AZERTY Shift+Period to ui.toggleCommandPalette without matching Speed or More", () => {
    for (const event of [
      { key: "/", code: "Slash", shiftKey: false },
      { key: "?", code: "Slash", shiftKey: true },
      { key: "/", code: "Period", shiftKey: true },
    ]) {
      const got = matchedIds(event);
      expect(got).toEqual(["ui.toggleCommandPalette"]);
      expect(got).not.toContain(SPEED);
      expect(got).not.toContain("edit.more");
    }
  });

  it("ignores Mod+/ and Alt+/", () => {
    for (const event of [
      { key: "/", code: "Slash", metaKey: true },
      { key: "/", code: "Slash", ctrlKey: true },
      { key: "/", code: "Slash", altKey: true },
      { key: "/", code: "Slash", metaKey: true, altKey: true },
    ]) {
      expect(matchedIds(event)).toEqual([]);
    }
  });

  it("formats / as the primary shortcut and treats / as a conflict", () => {
    const palette = keymapCommandById("ui.toggleCommandPalette")!;
    expect(formatShortcutKeys(palette)).toBe("/");
    expect(displayShortcutKeys(palette, true)).toBe("/");
    expect(displayShortcutKeys(palette, false)).toBe("/");
    expect(displayShortcutFor("ui.toggleCommandPalette", true)).toBe("/");
    expect(ariaKeyShortcutsFor("ui.toggleCommandPalette", true)).toBe("/");
    expect(remapConflict("edit.split", "/")?.id).toBe(
      "ui.toggleCommandPalette",
    );
    expect(remapConflict("ui.toggleCommandPalette", "/")).toBeUndefined();
  });
});

describe("Program keys", () => {
  const ids = (e: ReturnType<typeof keyEvent>) =>
    matchKeymapCommands(e).map((c) => c.id);

  it("matches the digit row by position on any layout and passes the camera index", () => {
    const azerty = keyEvent({ key: "&", code: "Digit1" });
    expect(ids(azerty)).toEqual(["video.switchAngle"]);
    expect(argsFromKeyEvent(azerty, "video.switchAngle")).toEqual({ index: 0 });
    const shifted = keyEvent({ key: "1", code: "Digit1", shiftKey: true });
    expect(ids(shifted)).toEqual(["video.switchAngle"]);
    const second = keyEvent({ key: "é", code: "Digit2" });
    expect(argsFromKeyEvent(second, "video.switchAngle")).toEqual({ index: 1 });
  });

  it("lets a key's own character beat its digit position on every layout", () => {
    expect(ids(keyEvent({ key: "-", code: "Digit6" }))).toEqual([
      "view.zoomOut",
    ]);
    const azertyShift6 = keyEvent({
      key: "6",
      code: "Digit6",
      shiftKey: true,
    });
    expect(ids(azertyShift6)).toEqual(["video.switchAngle"]);
    expect(argsFromKeyEvent(azertyShift6, "video.switchAngle")).toEqual({
      index: 5,
    });
    expect(ids(keyEvent({ key: "/", code: "Digit7", shiftKey: true }))).toEqual(
      ["ui.toggleCommandPalette"],
    );
    expect(ids(keyEvent({ key: "+", code: "Digit1" }))).toEqual([
      "view.zoomIn",
    ]);
    expect(ids(keyEvent({ key: "[", code: "Digit2" }))).toEqual([
      "timeline.focusPreviousHandle",
    ]);
    expect(ids(keyEvent({ key: "!", code: "Digit1", shiftKey: true }))).toEqual(
      [],
    );
    expect(ids(keyEvent({ key: "&", code: "Digit1" }))).toEqual([
      "video.switchAngle",
    ]);
    expect(ids(keyEvent({ key: "1", code: "Digit1", shiftKey: true }))).toEqual(
      ["video.switchAngle"],
    );
  });

  it("lets a key's own character beat its digit position with Alt held", () => {
    expect(ids(keyEvent({ key: "-", code: "Digit6", altKey: true }))).toEqual([
      "view.trackHeightDecrease",
    ]);
    const mac = keyEvent({ key: "™", code: "Digit2", altKey: true });
    expect(matchKeymapCommands(mac, true).map((c) => c.id)).toEqual([
      "video.previewAngle",
    ]);
    expect(argsFromKeyEvent(mac, "video.previewAngle")).toEqual({ index: 1 });
  });

  it("never gives a digit position to a character a shortcut already binds", () => {
    const codes = [1, 2, 3, 4, 5, 6, 7, 8, 9].map((n) => `Digit${n}`);
    const bound = KEYMAP_COMMANDS.filter(
      (cmd) =>
        !cmd.physical &&
        cmd.bareKey !== false &&
        !cmd.requireMod &&
        !cmd.requireAlt,
    );
    let checked = 0;
    for (const cmd of bound) {
      for (const key of cmd.keys) {
        for (const code of codes) {
          const event = keyEvent({
            key,
            code,
            shiftKey:
              cmd.requireShift === true ||
              cmd.shiftKeys?.includes(key) === true,
          });
          const matched = matchKeymapCommands(event, false);
          expect(
            matched.filter((m) => m.physical).map((m) => m.id),
            `${cmd.id} ${key} on ${code}`,
          ).toEqual([]);
          checked += 1;
        }
      }
    }
    expect(checked).toBeGreaterThan(100);
  });

  it("matches the number pad only while it types a digit", () => {
    const pad = keyEvent({ key: "3", code: "Numpad3" });
    expect(ids(pad)).toEqual(["video.switchAngle"]);
    expect(argsFromKeyEvent(pad, "video.switchAngle")).toEqual({ index: 2 });
    expect(ids(keyEvent({ key: "End", code: "Numpad1" }))).toEqual([
      "navigation.goToEnd",
    ]);
  });

  it("keeps Mod+digit for stages and Ctrl+Alt (AltGr) and Meta away from the cameras", () => {
    expect(ids(keyEvent({ key: "1", code: "Digit1", metaKey: true }))).toEqual([
      "stage.record",
    ]);
    expect(ids(keyEvent({ key: "2", code: "Digit2", ctrlKey: true }))).toEqual([
      "stage.prepare",
    ]);
    expect(
      ids(keyEvent({ key: "&", code: "Digit1", ctrlKey: true, altKey: true })),
    ).toEqual([]);
  });

  it("previews with Alt on Windows AZERTY and on macOS Option", () => {
    const windows = keyEvent({ key: "&", code: "Digit1", altKey: true });
    expect(ids(windows)).toEqual(["video.previewAngle"]);
    const mac = keyEvent({ key: "¡", code: "Digit1", altKey: true });
    expect(matchKeymapCommands(mac, true).map((c) => c.id)).toEqual([
      "video.previewAngle",
    ]);
    expect(argsFromKeyEvent(mac, "video.previewAngle")).toEqual({ index: 0 });
  });

  it("matches W and G by the letter typed, not the key position", () => {
    expect(ids(keyEvent({ key: "w", code: "KeyZ" }))).toEqual(["video.wide"]);
    expect(ids(keyEvent({ key: "z", code: "KeyW" }))).toEqual([
      "view.zoomToSelection",
    ]);
    expect(ids(keyEvent({ key: "g", code: "KeyG" }))).toEqual(["video.grid"]);
    for (const key of ["w", "g"]) {
      expect(ids(keyEvent({ key, code: "KeyW", metaKey: true }))).toEqual([]);
      expect(
        ids(keyEvent({ key: key.toUpperCase(), code: "KeyW", shiftKey: true })),
      ).toEqual([]);
    }
  });

  it("shows the digit families as 1–9 and Alt+1–9 and refuses a remap onto a digit", () => {
    expect(formatShortcutKeys(keymapCommandById("video.switchAngle")!)).toBe(
      "1–9",
    );
    expect(formatShortcutKeys(keymapCommandById("video.previewAngle")!)).toBe(
      "Alt+1–9",
    );
    expect(keymapByCategory().video.map((c) => c.id)).toContain("video.wide");
    expect(remapConflict("edit.inspect", "1")?.id).toBe("video.switchAngle");
    expect(keymapCommandById("video.switchAngle")?.remappable).toBe(false);
  });
});

describe("chords written in prose", () => {
  it.each([
    [true, "⇧S solos; ⌘K splits; ⌘1–5"],
    [false, "Shift+S solos; Ctrl+K splits; Ctrl+1–5"],
  ])("takes the platform form (apple: %s)", (apple, shown) => {
    expect(
      formatChordsInText("Shift+S solos; Mod+K splits; Mod+1–5", apple),
    ).toBe(shown);
  });
});
