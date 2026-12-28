import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { submitDocumentCommand } from "../api";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject } from "../test/fixtures";
import { programCamera, programView } from "../test/programFixtures";
import { CameraNameField } from "./CameraNameField";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  submitDocumentCommand: vi.fn(),
}));

const call = (label: string) =>
  act(() =>
    useDawStore.getState().hydrate(
      "/episodes/ep-names/episode.sharecut",
      minimalProject({
        video: programView({ cameras: [programCamera("cam-b", { label })] }),
      }),
    ),
  );
const field = (name = "Ann") => (
  <CameraNameField cameraId="cam-b" name={name} label="Ann" />
);
const box = (name = "Ann") =>
  screen.getByRole("textbox", { name: `Name of ${name}` });
const sent = () =>
  vi.mocked(submitDocumentCommand).mock.calls.map((args) => args.slice(1));
type Reply = Awaited<ReturnType<typeof submitDocumentCommand>>;
const CHANGED = {
  command: { payload: { result: { changed: true } } },
} as unknown as Reply;

describe("CameraNameField", () => {
  beforeEach(() => {
    vi.mocked(submitDocumentCommand).mockReset().mockResolvedValue(CHANGED);
    call("Ann");
  });
  afterEach(() => {
    useDawStore.setState({ project: null, projectPath: "" });
  });

  it("renames the camera on Enter, trimmed, says so once and follows Undo", async () => {
    const announceStatus = vi.spyOn(useDawStore.getState(), "announceStatus");
    const view = render(field());
    expect(box()).toHaveValue("Ann");
    await expectNoA11yViolations(view.container);

    await userEvent.clear(box());
    await userEvent.type(box(), " Side cam {Enter}");
    expect(sent()).toEqual([
      ["SetCameraLabel", { camera_id: "cam-b", label: "Side cam" }],
    ]);
    expect(box()).toHaveValue("Side cam");
    expect(announceStatus).toHaveBeenCalledExactlyOnceWith(
      "Renamed Ann to Side cam",
      expect.anything(),
    );
    await userEvent.tab();
    expect(sent()).toHaveLength(1);
    call("Side cam");
    expect(box()).toHaveValue("Side cam");
    call("Ann"); // Undo
    expect(box()).toHaveValue("Ann");
  });

  it("saves on leaving the field, and Escape puts the name back", async () => {
    render(field());
    await userEvent.type(box(), "a{Escape}");
    expect(box()).toHaveValue("Ann");
    await userEvent.tab();
    expect(sent()).toEqual([]);
    await userEvent.type(box(), "a");
    await userEvent.tab();
    expect(sent()).toEqual([
      ["SetCameraLabel", { camera_id: "cam-b", label: "Anna" }],
    ]);
  });

  it("keeps the name when it is left empty, and says so", async () => {
    render(field());
    await userEvent.clear(box());
    await userEvent.type(box(), "  {Enter}");
    expect(sent()).toEqual([]);
    expect(box()).toHaveValue("Ann");
    expect(box()).toHaveAccessibleDescription(
      "A camera needs a name, so this one is still called Ann.",
    );
    await userEvent.type(box(), "a{Enter}");
    expect(box()).not.toHaveAccessibleDescription();
  });

  it("goes back and says why when it was not saved", async () => {
    vi.mocked(submitDocumentCommand).mockRejectedValue(
      new Error("Host is gone"),
    );
    render(field());
    await userEvent.type(box(), "a{Enter}");
    expect(await screen.findByText("Host is gone")).toBeVisible();
    expect(box()).toHaveValue("Ann");
  });

  it("shows what a camera without a name is called", () => {
    call("");
    render(field("Camera 2"));
    expect(box("Camera 2")).toHaveValue("");
    expect(box("Camera 2")).toHaveAttribute("placeholder", "Camera 2");
  });
});
