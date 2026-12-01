import { describe, expect, it } from "vitest";

import type { ShellBreakpoint } from "../../state/types";
import type { StageId, StageRole } from "../../types/stage";
import { type PlayerPlacement, playerPlacementOf } from "./playerPlacement";

type Row = [
  stage: StageId,
  shell: ShellBreakpoint,
  role: StageRole,
  short: boolean,
  placement: PlayerPlacement,
];

const TABLE: Row[] = [
  ["review", "phone", "commenter", false, "dock"],
  ["review", "phone", "commenter", true, "dock"],
  ["review", "phone", "viewer", false, "dock"],
  ["review", "phone", "viewer", true, "dock"],
  ["review", "phone", "editor", false, "bar"],
  ["review", "phone", "editor", true, "bar"],
  ["review", "phone", "host", false, "bar"],
  ["review", "tablet", "commenter", false, "card"],
  ["review", "tablet", "commenter", true, "bar"],
  ["review", "tablet", "viewer", false, "card"],
  ["review", "tablet", "editor", false, "card"],
  ["review", "tablet", "host", false, "bar"],
  ["review", "desktop", "commenter", false, "card"],
  ["review", "desktop", "commenter", true, "bar"],
  ["review", "desktop", "host", false, "bar"],
  ["edit", "phone", "editor", false, "bar"],
  ["edit", "phone", "host", false, "bar"],
  ["deliver", "phone", "editor", false, "bar"],
  ["deliver", "desktop", "host", false, "bar"],
  ["record", "phone", "commenter", false, "none"],
  ["record", "desktop", "host", false, "none"],
];

const HANDHELD: Row[] = [
  ["review", "tablet", "commenter", false, "dock"],
  ["review", "tablet", "commenter", true, "dock"],
  ["review", "tablet", "viewer", false, "dock"],
  ["review", "tablet", "editor", false, "card"],
  ["review", "tablet", "host", false, "bar"],
  ["review", "tablet", "host", true, "bar"],
  ["review", "phone", "host", false, "bar"],
  ["review", "phone", "commenter", false, "dock"],
  ["edit", "tablet", "editor", false, "bar"],
  ["record", "tablet", "commenter", false, "none"],
];

describe("playerPlacementOf on a handheld held sideways", () => {
  it.each(HANDHELD)(
    "%s on a %s shell for a %s (short %s) gives %s",
    (stage, shell, role, short, placement) => {
      expect(
        playerPlacementOf({
          stage,
          shell,
          role,
          short,
          handheld: true,
          hasAudio: true,
        }),
      ).toBe(placement);
    },
  );
});

describe("playerPlacementOf", () => {
  it.each(TABLE)(
    "%s on a %s shell for a %s (short %s) gives %s",
    (stage, shell, role, short, placement) => {
      expect(
        playerPlacementOf({
          stage,
          shell,
          role,
          short,
          handheld: false,
          hasAudio: true,
        }),
      ).toBe(placement);
    },
  );
});

describe("playerPlacementOf with nothing to play", () => {
  const silent = (
    stage: StageId,
    shell: ShellBreakpoint,
    role: StageRole,
    short = false,
    handheld = false,
  ) =>
    playerPlacementOf({
      stage,
      shell,
      role,
      short,
      handheld,
      hasAudio: false,
    });

  it.each([
    ["edit", "desktop", "host"],
    ["edit", "tablet", "host"],
    ["edit", "phone", "host"],
    ["edit", "phone", "editor"],
    ["prepare", "desktop", "host"],
    ["prepare", "phone", "host"],
    ["deliver", "desktop", "host"],
  ] as const)(
    "hides the %s bar on a %s shell for a %s",
    (stage, shell, role) => {
      expect(silent(stage, shell, role)).toBe("none");
    },
  );

  it("leaves Record at none", () => {
    expect(silent("record", "desktop", "host")).toBe("none");
  });

  it.each([
    ["review", "phone", "commenter", false, "dock"],
    ["review", "tablet", "commenter", false, "card"],
    ["review", "desktop", "viewer", false, "card"],
    ["review", "desktop", "host", false, "bar"],
    ["review", "phone", "host", false, "bar"],
    ["review", "tablet", "commenter", true, "bar"],
  ] as const)(
    "leaves Review %s %s %s (short %s) at %s",
    (stage, shell, role, short, placement) => {
      expect(silent(stage, shell, role, short)).toBe(placement);
    },
  );

  it("keeps Review dock on a handheld held sideways", () => {
    expect(silent("review", "tablet", "viewer", false, true)).toBe("dock");
  });
});
