import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ModelsContext } from "../../models/useModels";
import { useDawStore } from "../../state/dawStore";
import { DawProvider } from "../../state/store";
import { setChrome } from "../../test/chrome";
import { minimalProject } from "../../test/fixtures";
import { programCamera, programView } from "../../test/programFixtures";
import {
  modelStatus,
  modelsApi,
  registryRows,
} from "../../test/renderWithModels";
import { ANY_COARSE_QUERY } from "../../utils/pointerCapability";
import { CommandPalette } from "./CommandPalette";

vi.mock("../../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api")>()),
  listRecentProjects: async () => [],
}));

const SHOT = "Double-tap a camera shot or overlay";

/** Whether the palette tells of the double-tap; `short` is a phone held sideways. */
function tellsOfShots({ cameras = 1, short = false } = {}): boolean {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches:
      query === ANY_COARSE_QUERY || (short && query.includes("max-height")),
    media: query,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
  const video = programView({
    cameras: cameras > 0 ? [programCamera("cam-a")] : [],
  });
  render(
    <ModelsContext.Provider
      value={{
        ...modelsApi({ status: modelStatus(registryRows()) }),
        video: true,
      }}
    >
      <DawProvider
        projectPath="/ep/p.json"
        initialProject={minimalProject({ video })}
      >
        <CommandPalette />
      </DawProvider>
    </ModelsContext.Provider>,
  );
  expect(screen.getByText("Double-tap a word")).toBeInTheDocument();
  const told = screen.queryByText(SHOT) !== null;
  cleanup();
  return told;
}

describe("the double-tap on a camera shot among the gestures", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    useDawStore.setState({ project: null, projectPath: "" });
  });

  it("is told of where the timeline has the row of shots", () => {
    setChrome({ commandPaletteOpen: true });
    expect(tellsOfShots()).toBe(true);
    setChrome({ commandPaletteOpen: true });
    expect(tellsOfShots({ cameras: 0 })).toBe(false);
    setChrome({ commandPaletteOpen: true });
    expect(tellsOfShots({ short: true })).toBe(false);
  });
});
