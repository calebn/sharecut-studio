import { readFileSync } from "node:fs";
import { join } from "node:path";
import { renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { minimalProject } from "../test/fixtures";
import { stubMatchMedia } from "../test/matchMedia";
import {
  programOverlay,
  programShot,
  programView,
} from "../test/programFixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import { useShotLaneHeight } from "./useShotLaneHeight";

const wrapper = ({ children }: { children: ReactNode }) => (
  <ModelsContext.Provider
    value={{
      ...modelsApi({ status: modelStatus(registryRows()) }),
      video: true,
    }}
  >
    {children}
  </ModelsContext.Provider>
);
const heightOf = (remPx = 16, shortScreen = false) =>
  renderHook(() => useShotLaneHeight(remPx, shortScreen), { wrapper }).result
    .current;
/** That many overlays at once, each on a line of its own. */
const setLines = (lines: number) =>
  useDawStore.setState({
    project: minimalProject({
      video: programView({
        shots: [programShot("s1", 0, 10, "cam-a")],
        overlays: Array.from({ length: lines }, (_, row) =>
          programOverlay(`o${row}`, row, 6, { row }),
        ),
      }),
    }),
  });

describe("the rows of camera shots and overlays", () => {
  beforeEach(() => {
    useDawStore.setState({
      projectPath: "/tmp/show.sharecut",
      guestMode: null,
      selection: null,
    });
    setLines(2);
  });
  afterEach(() => vi.unstubAllGlobals());

  it("holds the touch floor in every row where a finger is the main pointer, at any text size", () => {
    expect(heightOf()).toBe(40 + 2 * 24);
    stubMatchMedia(true);
    expect(heightOf()).toBe(3 * 48);
    expect(heightOf(32)).toBe(3 * 96);
    expect(heightOf(16, true)).toBe(0);
  });

  it("gives three lines of overlays the room of two under a finger", () => {
    stubMatchMedia(true);
    setLines(3);
    expect(heightOf()).toBe(3 * 48);
  });

  it("keeps the rows as they are when a finger touches a computer with a mouse", () => {
    useDawStore.setState({ pointerKind: "coarse" });
    expect(heightOf()).toBe(40 + 2 * 24);
  });

  it("has the stylesheet draw the same rows", () => {
    const [plain = "", coarse = ""] = readFileSync(
      join(import.meta.dirname, "../styles/partials/shot-lane.css"),
      "utf8",
    ).split("@media (pointer: coarse) {");
    expect(plain).toContain("--shot-row-height: 2.5rem");
    expect(plain).toContain("--overlay-line-height: 1.5rem");
    expect(coarse).toMatch(
      /:has\(\.shot-lane\) \{\s*--shot-row-height: 3rem;\s*--overlay-line-height: 3rem;/,
    );
    expect(coarse).toMatch(
      /\[data-lines="3"\]\) \{\s*--overlay-line-height: 2rem;/,
    );
  });
});
