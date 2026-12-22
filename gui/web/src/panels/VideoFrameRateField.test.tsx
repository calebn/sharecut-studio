import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { submitDocumentCommand } from "../api";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject } from "../test/fixtures";
import { programView } from "../test/programFixtures";
import type { ProgramOutputView } from "../types/project.generated";
import { VideoFrameRateField } from "./VideoFrameRateField";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  submitDocumentCommand: vi.fn(),
}));

const PATH = "/episodes/ep-fps/episode.sharecut";
const CAMERA = { num: 25, den: 1, fps: 25 };
const SQUARE = { aspect: "1:1", fps_num: 60, fps_den: 1 } as const;

function openShow(outputs: ProgramOutputView[] = [SQUARE]) {
  useDawStore
    .getState()
    .hydrate(PATH, minimalProject({ video: programView({ outputs }) }));
}

const field = () => screen.getByRole("combobox", { name: "Frame rate" });
const wide = (fps_num: number) =>
  ({ aspect: "16:9", fps_num, fps_den: 1 }) as const;
const answer = (reply: Record<string, unknown>) =>
  reply as Awaited<ReturnType<typeof submitDocumentCommand>>;
const CHANGED = answer({
  command: { payload: { result: { changed: true } } },
});

/** Each send waits here until the test answers it. */
function holdSends() {
  const answers: ((reply: typeof CHANGED) => void)[] = [];
  vi.mocked(submitDocumentCommand).mockImplementation(
    () =>
      new Promise((resolve) => {
        answers.push(resolve);
      }),
  );
  return answers;
}

describe("VideoFrameRateField", () => {
  beforeEach(() => {
    vi.mocked(submitDocumentCommand).mockReset();
    openShow();
  });
  afterEach(() => {
    useDawStore.setState({ project: null, projectPath: "" });
  });

  it("saves only the preset's shape, and shows the pick until the show has it", async () => {
    const answers = holdSends();
    const { container } = render(
      <VideoFrameRateField
        label="Frame rate"
        presetId="youtube_1080p"
        cameraFps={CAMERA}
      />,
    );
    expect(field()).toHaveDisplayValue("30 fps");
    await expectNoA11yViolations(container);

    await userEvent.selectOptions(field(), "25 fps, like your cameras");
    await userEvent.selectOptions(field(), "24 fps");
    expect(
      vi.mocked(submitDocumentCommand).mock.calls.map(([, , sent]) => sent),
    ).toEqual([{ outputs: [wide(25)] }, { outputs: [wide(24)] }]);
    await act(async () => answers[0]?.(CHANGED));
    expect(field()).toHaveDisplayValue("24 fps");
    expect(field()).toHaveAttribute("aria-busy", "true");
    await act(async () => answers[1]?.(CHANGED));
    expect(field()).toHaveDisplayValue("24 fps");
    expect(field()).not.toHaveAttribute("aria-busy");

    act(() => openShow([SQUARE, wide(24)]));
    expect(field()).toHaveDisplayValue("24 fps");
    act(() => openShow([SQUARE])); // Undo
    expect(field()).toHaveDisplayValue("30 fps");
  });

  it("keeps a pick on screen while it waits for a connection", async () => {
    vi.mocked(submitDocumentCommand).mockResolvedValue(
      answer({ queued: true }),
    );
    render(
      <VideoFrameRateField
        label="Frame rate"
        presetId="youtube_4k"
        cameraFps={CAMERA}
      />,
    );
    await userEvent.selectOptions(field(), "50 fps");
    expect(field()).toHaveDisplayValue("50 fps");
  });

  it("says why a rate was not saved", async () => {
    vi.mocked(submitDocumentCommand).mockRejectedValue(
      new Error("Host is gone"),
    );
    render(
      <VideoFrameRateField
        label="Frame rate"
        presetId="social_square"
        cameraFps={null}
      />,
    );
    expect(field()).toHaveDisplayValue("60 fps");
    await userEvent.selectOptions(field(), "24 fps");
    expect(await screen.findByText("Host is gone")).toBeVisible();
    expect(field()).toHaveAccessibleDescription("Host is gone");
    expect(field()).toHaveDisplayValue("60 fps");
  });

  it("stays away where the export takes no rate from the show", () => {
    const { container } = render(
      <VideoFrameRateField
        label="Frame rate"
        presetId="social_portrait"
        cameraFps={CAMERA}
      />,
    );
    expect(container).toBeEmptyDOMElement();
  });
});
