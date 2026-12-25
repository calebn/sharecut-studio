import type { Meta, StoryObj } from "@storybook/react-vite";
import type { ReactNode } from "react";
import { expect, fn, userEvent, within } from "storybook/test";
import { makeRangeTarget } from "../../edit/rangeSelection";
import { viewportStoryParameters } from "../../storybook/storyLayout";
import { episode, MIRA, TOMAS } from "../../test/episodeFixture";
import { EXPORT_PRESETS } from "../../test/exportPresets";
import { episodeBeforeEach, withEpisode } from "../../test/withEpisode";
import type { Selection } from "../../types/project";
import {
  type ExportFlow,
  ExportPresetContext,
  Flow,
} from "../hosts/exportFlowContext";
import { ExportRangeOptions } from "./ExportRangeOptions";

const project = episode();
const range = makeRangeTarget(project, [{ start: 1, end: 5 }], [MIRA, TOMAS]);
const rangeSelection: Selection = {
  kind: "range",
  target: range!,
};
const tracksSelection: Selection = {
  kind: "track",
  trackId: MIRA,
  trackIds: [MIRA, TOMAS],
};

function Frame({ children }: { children: ReactNode }) {
  return (
    <div
      style={{
        display: "grid",
        gap: "var(--space-3)",
        padding: "var(--space-4)",
        maxWidth: "20rem",
      }}
    >
      {children}
    </div>
  );
}

const meta: Meta = {
  title: "Stages/Edit/ExportRangeOptions",
  beforeEach: episodeBeforeEach,
  decorators: [withEpisode],
  render: () => (
    <Frame>
      <ExportPresetContext.Provider
        value={{
          catalogue: EXPORT_PRESETS,
          projectPath: "/tmp/episode.sharecut",
          projectEpoch: 0,
        }}
      >
        <ExportRangeOptions />
      </ExportPresetContext.Provider>
    </Frame>
  ),
  parameters: {
    ...viewportStoryParameters,
    docs: {
      ...viewportStoryParameters.docs,
      description: {
        component:
          "The content of the Export options popover beside the Export verb: which tracks the export mixes (Full mix, Selected tracks, Soloed) and WAV, MP3 or M4A (AAC). Each change is saved as it is made and applies to the next Export. A choice with nothing to export is disabled with its reason. On the phone the same content opens from the More row.",
      },
    },
  },
};

export default meta;
type Story = StoryObj;

export const Range: Story = {
  parameters: {
    episode: { project, role: "host", selection: rangeSelection },
  },
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await expect(
      await view.findByRole("button", { name: "Full mix" }),
    ).toHaveAttribute("aria-pressed", "true");
    await expect(
      view.getByRole("button", { name: "MP3 · 192 kbps" }),
    ).toHaveAttribute("aria-pressed", "false");
  },
};

export const NoSoloedTrack: Story = {
  parameters: {
    episode: { project, role: "host", selection: rangeSelection },
  },
  play: async ({ canvasElement }) => {
    const soloed = await within(canvasElement).findByRole("button", {
      name: "Soloed",
    });
    await expect(soloed).toBeDisabled();
    await expect(soloed).toHaveAttribute(
      "data-tip",
      "Solo one or more tracks first.",
    );
  },
};

export const SoloedTrack: Story = {
  parameters: {
    episode: {
      project,
      role: "host",
      selection: rangeSelection,
      state: { soloTracks: { [TOMAS]: true } },
    },
  },
  play: async ({ canvasElement }) => {
    await expect(
      await within(canvasElement).findByRole("button", { name: "Soloed" }),
    ).toBeEnabled();
  },
};

export const SelectedTracks: Story = {
  parameters: {
    episode: { project, role: "host", selection: tracksSelection },
  },
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await expect(
      await view.findByRole("button", { name: "Selected tracks" }),
    ).toHaveAttribute("aria-pressed", "true");
    await expect(view.getByRole("button", { name: "Full mix" })).toBeDisabled();
  },
};

export const FormatsLoading: Story = {
  parameters: {
    episode: { project, role: "host", selection: rangeSelection },
  },
  render: () => (
    <Frame>
      <ExportPresetContext.Provider value={null}>
        <ExportRangeOptions />
      </ExportPresetContext.Provider>
    </Frame>
  ),
  play: async ({ canvasElement }) => {
    await expect(
      await within(canvasElement).findByRole("status"),
    ).toHaveTextContent("Loading export formats…");
  },
};

const reloadSpy = fn(() => 1);

export const FormatsFailed: Story = {
  parameters: {
    episode: { project, role: "host", selection: rangeSelection },
  },
  render: () => (
    <Frame>
      <Flow.Provider
        value={
          {
            settingsError: "The server did not answer.",
            reload: reloadSpy,
          } as unknown as ExportFlow
        }
      >
        <ExportPresetContext.Provider value={null}>
          <ExportRangeOptions />
        </ExportPresetContext.Provider>
      </Flow.Provider>
    </Frame>
  ),
  play: async ({ canvasElement }) => {
    const view = within(canvasElement);
    await expect(await view.findByRole("status")).toHaveTextContent(
      "Export formats did not load. The server did not answer.",
    );
    const retry = view.getByRole("button", { name: "Retry" });
    await userEvent.click(retry);
    await expect(reloadSpy).toHaveBeenCalled();
  },
};
