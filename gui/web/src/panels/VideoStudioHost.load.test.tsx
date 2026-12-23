import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { minimalProject } from "../test/fixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import { VideoStudioHost } from "./VideoStudioHost";

const failure = vi.hoisted(() => ({ message: "" }));

vi.mock("./VideoStudio", () => ({
  VideoStudio: () => {
    throw new TypeError(failure.message);
  },
}));

it.each([
  [
    "Failed to fetch dynamically imported module: /assets/VideoStudio-1.js",
    "Video didn't load. Reload",
  ],
  ["x is not a function", "Video stopped working. Reload"],
])(
  "after %j offers %j in the Video button's place and leaves the studio up",
  async (message, button) => {
    failure.message = message;
    vi.spyOn(console, "error").mockImplementation(() => {});
    useDawStore
      .getState()
      .hydrate("/episodes/ep-19/episode.sharecut", minimalProject());
    render(
      <ModelsContext.Provider
        value={{
          ...modelsApi({ status: modelStatus(registryRows()) }),
          video: true,
        }}
      >
        <p>Episode content</p>
        <VideoStudioHost />
      </ModelsContext.Provider>,
    );
    expect(
      await screen.findByRole("button", { name: button }),
    ).toBeInTheDocument();
    expect(screen.getByText("Episode content")).toBeInTheDocument();
    vi.restoreAllMocks();
  },
);
