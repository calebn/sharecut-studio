import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { submitDocumentCommand } from "../api";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject } from "../test/fixtures";
import { programCamera, programView } from "../test/programFixtures";
import { CameraWideToggle } from "./CameraWideToggle";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  submitDocumentCommand: vi.fn(),
}));

const showCameras = (wide: Readonly<Record<string, boolean>>) =>
  act(() =>
    useDawStore.getState().hydrate(
      "/episodes/ep-wide/episode.sharecut",
      minimalProject({
        video: programView({
          cameras: Object.entries(wide).map(([id, on]) =>
            programCamera(id, { wide: on }),
          ),
        }),
      }),
    ),
  );
const toggle = (name = "Room cam") =>
  screen.getByRole("button", { name: `${name} shows everyone` });
const saves = () =>
  vi.mocked(submitDocumentCommand).mockResolvedValue({
    command: { payload: { result: { changed: true } } },
  } as unknown as Awaited<ReturnType<typeof submitDocumentCommand>>);

describe("CameraWideToggle", () => {
  beforeEach(() => {
    vi.mocked(submitDocumentCommand).mockReset();
    showCameras({ "cam-b": false, "cam-c": false });
  });
  afterEach(() => {
    useDawStore.setState({ project: null, projectPath: "" });
  });

  it("says that a camera shows everyone, and takes it back", async () => {
    saves();
    const view = render(
      <CameraWideToggle
        cameraId="cam-c"
        name="Room cam"
        disabledReason={undefined}
      />,
    );
    expect(toggle()).toHaveAttribute("aria-pressed", "false");
    await expectNoA11yViolations(view.container);

    await userEvent.click(toggle());
    expect(toggle()).toHaveAttribute("aria-pressed", "true");
    showCameras({ "cam-b": false, "cam-c": true });
    await userEvent.click(toggle());

    expect(
      vi.mocked(submitDocumentCommand).mock.calls.map((call) => call.slice(1)),
    ).toEqual([
      ["SetCameraWide", { camera_id: "cam-c", wide: true }],
      ["SetCameraWide", { camera_id: "cam-c", wide: false }],
    ]);
  });

  it("follows the saved show after another camera's switch and after Undo", async () => {
    saves();
    render(
      <>
        <CameraWideToggle
          cameraId="cam-c"
          name="Room cam"
          disabledReason={undefined}
        />
        <CameraWideToggle
          cameraId="cam-b"
          name="Hall cam"
          disabledReason={undefined}
        />
      </>,
    );
    await userEvent.click(toggle());
    showCameras({ "cam-b": false, "cam-c": true });
    await userEvent.click(toggle("Hall cam"));
    showCameras({ "cam-b": true, "cam-c": true });
    expect(toggle()).toHaveAttribute("aria-pressed", "true");
    expect(toggle("Hall cam")).toHaveAttribute("aria-pressed", "true");

    showCameras({ "cam-b": false, "cam-c": true });
    expect(toggle("Hall cam")).toHaveAttribute("aria-pressed", "false");
  });

  it("goes back and says why when it was not saved", async () => {
    vi.mocked(submitDocumentCommand).mockRejectedValue(
      new Error("Host is gone"),
    );
    render(
      <CameraWideToggle
        cameraId="cam-c"
        name="Room cam"
        disabledReason={undefined}
      />,
    );
    await userEvent.click(toggle());
    expect(await screen.findByText("Host is gone")).toBeVisible();
    expect(toggle()).toHaveAttribute("aria-pressed", "false");
    expect(toggle()).toHaveAccessibleDescription(/Host is gone/);
  });
});
