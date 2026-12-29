import { act, render, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import * as api from "../../api";
import { useDawStore } from "../../state/dawStore";
import { EXPORT_PRESETS } from "../../test/exportPresets";
import { EXPORT_PATH } from "../../test/fakeExportServer";
import { minimalProject } from "../../test/fixtures";
import { pipelineConfig } from "../../test/pipelineConfigFixture";
import { exportOptionsOf } from "./deliverExport";
import { ExportFlowProvider } from "./exportFlow";
import { type ExportFlow, useExportFlow } from "./exportFlowContext";

vi.mock("../../api", async (o) => ({
  ...(await o<typeof import("../../api")>()),
  loadPipelineConfig: vi.fn(),
}));
let flow: ExportFlow;
const Probe = () => {
  flow = useExportFlow();
  return null;
};
const cfg = (lufs: number) => ({
  ...pipelineConfig({
    config: {
      master: { integrated_lufs: lufs, true_peak_db: -1.5 },
      export: {},
    },
  }),
  export_presets: EXPORT_PRESETS,
});

it("shows the loudness the export will use after another window changed it", async () => {
  useDawStore.setState({
    projectPath: EXPORT_PATH,
    project: minimalProject(),
    guestMode: null,
    stage: "deliver",
  });
  vi.mocked(api.loadPipelineConfig).mockResolvedValue(cfg(-16) as never);
  render(
    <ExportFlowProvider>
      <Probe />
    </ExportFlowProvider>,
  );
  await waitFor(() => expect(flow.settings?.master.lufs).toBe(-16));
  vi.mocked(api.loadPipelineConfig).mockResolvedValue(cfg(-14) as never);
  act(() => {
    window.dispatchEvent(new Event("focus"));
  });
  expect(flow.settings?.master.lufs).toBe(-16);
  await waitFor(() => expect(flow.settings?.master.lufs).toBe(-14));
  expect(exportOptionsOf(flow).loudnessNote).toBe(
    "Project target preview is −14.0 LUFS, peaks under −1.5 dB.",
  );
  // An answer that comes after a newer one doesn't bring the old target back.
  let late: (value: never) => void = () => {};
  vi.mocked(api.loadPipelineConfig)
    .mockReturnValueOnce(
      new Promise((resolve) => {
        late = resolve;
      }),
    )
    .mockResolvedValueOnce(cfg(-19) as never);
  act(() => {
    window.dispatchEvent(new Event("focus"));
    window.dispatchEvent(new Event("focus"));
  });
  await waitFor(() => expect(flow.settings?.master.lufs).toBe(-19));
  await act(async () => late(cfg(-14) as never));
  expect(flow.settings?.master.lufs).toBe(-19);
});
