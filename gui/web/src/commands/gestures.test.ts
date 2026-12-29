import { describe, expect, it } from "vitest";
import { shareProjectKey } from "../shareMode";
import { minimalProject } from "../test/fixtures";
import { COMMANDS } from "./catalog";
import {
  type GestureNeed,
  gestureNeeds,
  gesturesFor,
  MOBILE_GESTURES,
  referencedGestureCommandIds,
  twoFingerUndoAvailable,
} from "./gestures";

const NEEDS: GestureNeed[] = [
  "edit",
  "timeline",
  "phoneUndo",
  "create",
  "selectWords",
  "shots",
  "decide",
  "decidePhone",
  "homeRowLayout",
];
const allNeeds = (value: boolean) =>
  Object.fromEntries(NEEDS.map((need) => [need, value])) as Record<
    GestureNeed,
    boolean
  >;
const pairs = (scope: "project" | "home", can = allNeeds(true)) =>
  gesturesFor(scope, can).map((g) => [g.gesture, g.result]);

describe("MOBILE_GESTURES", () => {
  it("lists the project rows in order, gesture first", () => {
    expect(pairs("project")).toEqual([
      ["Two-finger tap", "Undo"],
      ["Pinch", "Zoom the timeline"],
      ["Hold a clip or handle, then drag", "Move, trim or fade it"],
      ["Hold where items overlap", "Choose which one"],
      ["Hold empty timeline", "Open the Create menu"],
      ["Hold a word, then drag", "Select a range of words"],
      ["Double-tap a word", "Fix its text"],
      ["Double-tap a camera shot or overlay", "Open its details"],
      ["Swipe right on a comment", "Resolve it"],
      ["Swipe right on a suggestion", "Do its main action"],
      ["Swipe left on a suggestion", "Keep or skip it"],
      ["Swipe up on a Review card", "Later"],
    ]);
  });

  it("lists the Home rows", () => {
    expect(pairs("home")).toEqual([
      ["Hold a project", "Open its menu"],
      ["Swipe left on a project", "Show Remove from list"],
    ]);
  });

  it("has unique ids", () => {
    const ids = MOBILE_GESTURES.map((g) => g.id);
    expect(new Set(ids).size).toBe(ids.length);
  });

  it("references only commands from the shared catalog", () => {
    for (const id of referencedGestureCommandIds()) {
      expect(COMMANDS[id], id).toBeDefined();
    }
  });

  it("never mentions the inspector or a swipe left on a comment", () => {
    for (const g of MOBILE_GESTURES) {
      const text = `${g.gesture} ${g.result} ${g.keywords?.join(" ") ?? ""}`;
      expect(text).not.toMatch(/inspector/i);
      expect(text).not.toMatch(/swipe left on a comment/i);
    }
  });

  it("keeps the Resolve row", () => {
    expect(
      MOBILE_GESTURES.some(
        (g) =>
          g.gesture === "Swipe right on a comment" && g.result === "Resolve it",
      ),
    ).toBe(true);
  });
});

describe("gesturesFor", () => {
  it("is empty in a project and holds one Home row when no need holds", () => {
    expect(gesturesFor("project", allNeeds(false))).toEqual([]);
    expect(pairs("home", allNeeds(false))).toEqual([
      ["Hold a project", "Open its menu"],
    ]);
  });

  it("lists all 12 project rows when every need holds", () => {
    expect(gesturesFor("project", allNeeds(true))).toHaveLength(12);
  });
});

describe("gestureNeeds and twoFingerUndoAvailable", () => {
  const host = {
    project: minimalProject(),
    projectPath: "/episodes/a",
    guestMode: null,
    shareCapabilities: null,
    frozenReview: false,
    handheld: false,
    shotRow: false,
  };

  it("offers Undo on a phone with an edit-capable project, not on a tablet", () => {
    expect(twoFingerUndoAvailable("phone", host)).toBe(true);
    expect(twoFingerUndoAvailable("tablet", host)).toBe(false);
    expect(twoFingerUndoAvailable("phone", { ...host, project: null })).toBe(
      false,
    );
  });

  it("gives a host on a phone every project need and a tablet host no phone-only ones", () => {
    expect(gestureNeeds("phone", host, false)).toMatchObject({
      edit: true,
      timeline: true,
      phoneUndo: true,
      create: true,
      selectWords: true,
      decide: true,
      decidePhone: true,
      homeRowLayout: false,
    });
    expect(gestureNeeds("tablet", host, true)).toMatchObject({
      phoneUndo: false,
      decidePhone: false,
      decide: true,
      homeRowLayout: true,
    });
  });

  it("tells of the double-tap on a shot only where Edit has the row of shots", () => {
    expect(gestureNeeds("phone", host, false).shots).toBe(false);
    expect(gestureNeeds("phone", { ...host, shotRow: true }, false).shots).toBe(
      true,
    );
  });

  const guest = (
    capabilities: string[],
    frozenReview = false,
    guestMode = "comment",
  ) => ({
    ...host,
    projectPath: shareProjectKey("tok"),
    guestMode,
    shareCapabilities: capabilities,
    frozenReview,
  });

  it("gives an Editor link the edit rows but no Review decisions", () => {
    expect(
      gestureNeeds(
        "phone",
        guest(["play", "view", "comment", "suggest", "edit"]),
        false,
      ),
    ).toMatchObject({
      edit: true,
      phoneUndo: true,
      create: true,
      decide: false,
      decidePhone: false,
    });
  });

  it("gives a Commenter on a phone no timeline rows and words unless the review is frozen against it", () => {
    const commenter = ["play", "view", "comment", "reply", "action", "suggest"];
    expect(gestureNeeds("phone", guest(commenter), false)).toMatchObject({
      edit: false,
      timeline: false,
      create: false,
      phoneUndo: false,
      selectWords: true,
    });
    expect(
      gestureNeeds("phone", guest(["play", "view", "comment"], true), false)
        .selectWords,
    ).toBe(true);
  });

  it("gives a Viewer no words", () => {
    expect(
      gestureNeeds("phone", guest(["play", "view"]), false).selectWords,
    ).toBe(false);
  });

  it("gives a Commenter on a handheld phone held sideways no timeline rows, and a host all of them", () => {
    const commenter = ["play", "view", "comment", "reply", "action", "suggest"];
    const sideways = { ...guest(commenter), handheld: true };
    expect(gestureNeeds("tablet", sideways, false)).toMatchObject({
      timeline: false,
      create: false,
    });
    expect(gestureNeeds("tablet", guest(commenter), false).timeline).toBe(true);
    expect(
      gestureNeeds("tablet", { ...host, handheld: true }, false),
    ).toMatchObject({ timeline: true, create: true, edit: true });
  });

  it("lists no project-scope row when no project is loaded, whoever the link is", () => {
    for (const session of [
      { ...host, project: null },
      {
        ...guest(["play", "view", "comment", "reply", "action", "suggest"]),
        project: null,
      },
      {
        ...guest(["play", "view", "comment", "suggest", "edit"], false, "edit"),
        project: null,
      },
    ]) {
      for (const shell of ["phone", "tablet", "desktop"] as const) {
        expect(
          gesturesFor("project", gestureNeeds(shell, session, false)),
        ).toEqual([]);
      }
    }
  });

  it("keeps Hold where items overlap for a read-only link with a timeline, since the chooser selects", () => {
    const commenter = ["play", "view", "comment", "reply", "action", "suggest"];
    const rows = (shell: "phone" | "tablet") =>
      gesturesFor("project", gestureNeeds(shell, guest(commenter), false)).map(
        (g) => g.id,
      );
    expect(rows("tablet")).toContain("hold-overlap");
    expect(rows("tablet")).not.toContain("hold-drag");
    expect(rows("phone")).not.toContain("hold-overlap");
  });
});
