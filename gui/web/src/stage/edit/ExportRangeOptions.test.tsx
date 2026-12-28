import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { EXPORT_RANGE_STORAGE_KEY } from "../../edit/exportRange";
import { makeRangeTarget } from "../../edit/rangeSelection";
import { useDawStore } from "../../state/dawStore";
import { SplitRunContext } from "../../system/splitRun";
import { expectTip } from "../../test/expectTip";
import { EXPORT_PRESETS } from "../../test/exportPresets";
import { clipRow, minimalProject, sampleTrack } from "../../test/fixtures";
import {
  type ExportFlow,
  ExportPresetContext,
  Flow,
} from "../hosts/exportFlowContext";
import { ExportRangeOptions } from "./ExportRangeOptions";

const tracks = [sampleTrack({ id: "host" }), sampleTrack({ id: "guest" })];
const project = minimalProject({
  tracks,
  clips: {
    tracks: Object.fromEntries(
      tracks.map((t) => [t.id, [clipRow({ id: `${t.id}-1`, track_id: t.id })]]),
    ),
    clip_count: 2,
  },
});

function selectRange() {
  useDawStore.setState({
    project,
    selection: {
      kind: "range",
      target: makeRangeTarget(project, [{ start: 1, end: 5 }], ["host"])!,
    },
  });
}

const stored = () => localStorage.getItem(EXPORT_RANGE_STORAGE_KEY);

function renderOptions(catalogue = EXPORT_PRESETS) {
  return render(
    <ExportPresetContext.Provider
      value={{
        catalogue,
        projectPath: "/tmp/episode.sharecut",
        projectEpoch: 0,
      }}
    >
      <ExportRangeOptions />
    </ExportPresetContext.Provider>,
  );
}

describe("ExportRangeOptions", () => {
  beforeEach(() => {
    localStorage.clear();
    useDawStore.setState({ project, selection: null, soloTracks: {} });
  });

  it("shows the full mix and no MP3 by default", () => {
    selectRange();
    renderOptions();
    expect(screen.getByRole("button", { name: "Full mix" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(
      screen.getByRole("button", { name: "MP3 · 192 kbps" }),
    ).toHaveAttribute("aria-pressed", "false");
  });

  it("has an Export button only where the sheet can run it", async () => {
    selectRange();
    const { unmount } = renderOptions();
    expect(screen.queryByRole("button", { name: "Export" })).toBeNull();
    unmount();
    const run = vi.fn();
    render(
      <SplitRunContext.Provider value={run}>
        <ExportRangeOptions />
      </SplitRunContext.Provider>,
    );
    await userEvent.click(screen.getByRole("button", { name: "Export" }));
    expect(run).toHaveBeenCalledTimes(1);
  });

  it("saves each change as it is made", async () => {
    selectRange();
    renderOptions();
    await userEvent.click(
      screen.getByRole("button", { name: "Selected tracks" }),
    );
    expect(stored()).toBe('{"source":"selected","formats":["wav"]}');
    await userEvent.click(
      screen.getByRole("button", { name: "MP3 · 192 kbps" }),
    );
    expect(stored()).toBe('{"source":"selected","formats":["wav","mp3"]}');
    expect(
      screen.getByRole("button", { name: "Selected tracks" }),
    ).toHaveAttribute("aria-pressed", "true");
  });

  it("does not silently select a missing preset and preserves the last format", async () => {
    selectRange();
    const catalogue = structuredClone(EXPORT_PRESETS);
    const missing = catalogue.bounce.find((row) => row.key === "m4a")!;
    missing.available = false;
    missing.unavailable_reason = "This FFmpeg build cannot write M4A.";
    renderOptions(catalogue);
    const m4a = screen.getByRole("button", { name: /M4A.*AAC/ });
    const wav = screen.getByRole("button", { name: "WAV" });
    expect(m4a).toBeGated();
    expect(
      screen.getByText(/This FFmpeg build cannot write M4A/),
    ).toBeVisible();
    expect(wav).toBeGated();
    await userEvent.click(screen.getByRole("button", { name: /MP3/ }));
    await userEvent.click(wav);
    expect(stored()).toBe('{"source":"mix","formats":["mp3"]}');
    expect(screen.getByRole("button", { name: /MP3/ })).toBeGated();
  });

  it("disables Soloed with its reason until a track is soloed", () => {
    selectRange();
    renderOptions();
    const soloed = screen.getByRole("button", { name: "Soloed" });
    expect(soloed).toBeGated();
    expectTip(soloed, "Solo one or more tracks first.");
    expect(
      screen.getByText("Soloed: Solo one or more tracks first."),
    ).toBeVisible();
  });

  it("enables Soloed once a track is soloed", () => {
    selectRange();
    useDawStore.setState({ soloTracks: { guest: true } });
    renderOptions();
    expect(screen.getByRole("button", { name: "Soloed" })).toBeEnabled();
  });

  it("shows the full mix when the saved source has no tracks", () => {
    localStorage.setItem(
      EXPORT_RANGE_STORAGE_KEY,
      '{"source":"soloed","includeMp3":false}',
    );
    selectRange();
    renderOptions();
    expect(screen.getByRole("button", { name: "Full mix" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });

  it("exports the selected tracks and disables the full mix with a track selection", () => {
    useDawStore.setState({
      selection: { kind: "track", trackId: "host" },
    });
    renderOptions();
    const mix = screen.getByRole("button", { name: "Full mix" });
    expect(mix).toBeGated();
    expectTip(mix, "Deselect the tracks to export the full mix.");
    expect(
      screen.getByRole("button", { name: "Selected tracks" }),
    ).toHaveAttribute("aria-pressed", "true");
  });

  it("shows a loading note before export formats arrive", () => {
    selectRange();
    render(
      <Flow.Provider value={{ settingsError: null } as ExportFlow}>
        <ExportPresetContext.Provider value={null}>
          <ExportRangeOptions />
        </ExportPresetContext.Provider>
      </Flow.Provider>,
    );
    expect(screen.getByRole("status")).toHaveTextContent(
      "Loading export formats…",
    );
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  });

  it("shows the load error and a Retry button that reloads export formats", async () => {
    selectRange();
    const reload = vi.fn(() => 1);
    render(
      <Flow.Provider
        value={
          { settingsError: "network down", reload } as unknown as ExportFlow
        }
      >
        <ExportPresetContext.Provider value={null}>
          <ExportRangeOptions />
        </ExportPresetContext.Provider>
      </Flow.Provider>,
    );
    expect(screen.getByRole("status")).toHaveTextContent(
      "Export formats did not load. network down",
    );
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("omits Retry when a partial export flow stub lacks reload", () => {
    selectRange();
    render(
      <Flow.Provider value={{ settingsError: "network down" } as ExportFlow}>
        <ExportPresetContext.Provider value={null}>
          <ExportRangeOptions />
        </ExportPresetContext.Provider>
      </Flow.Provider>,
    );
    expect(screen.getByRole("status")).toHaveTextContent(
      "Export formats did not load. network down",
    );
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
  });
});
