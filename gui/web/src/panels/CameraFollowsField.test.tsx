import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { submitDocumentCommand } from "../api";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject } from "../test/fixtures";
import { programCamera, programView } from "../test/programFixtures";
import { CameraFollowsField } from "./CameraFollowsField";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  submitDocumentCommand: vi.fn(),
}));

const ANN = { id: "room", label: "Ann", speaker: "Ann" };
const BEN = { id: "room_ben", label: "Ben", speaker: "Ben" };

const follow = (trackId: string) =>
  act(() =>
    useDawStore.getState().hydrate(
      "/episodes/ep-follows/episode.sharecut",
      minimalProject({
        video: programView({
          cameras: [programCamera("cam-b", { follows_track_id: trackId })],
        }),
      }),
    ),
  );
const field = (trackOptions = [ANN, BEN], disabledReason?: string) => (
  <CameraFollowsField
    cameraId="cam-b"
    name="Side cam"
    followsTrackId="room"
    trackOptions={trackOptions}
    disabledReason={disabledReason}
  />
);
const picker = () => screen.getByRole("combobox", { name: "Side cam follows" });
type Reply = Awaited<ReturnType<typeof submitDocumentCommand>>;
const CHANGED = {
  command: { payload: { result: { changed: true } } },
} as unknown as Reply;

describe("CameraFollowsField", () => {
  beforeEach(() => {
    vi.mocked(submitDocumentCommand).mockReset();
    follow("room");
  });
  afterEach(() => {
    useDawStore.setState({ project: null, projectPath: "" });
  });

  it("gives the camera another person, busy until it is saved, and follows Undo", async () => {
    let answer: (reply: Reply) => void = () => undefined;
    vi.mocked(submitDocumentCommand).mockReturnValue(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );
    const announceStatus = vi.spyOn(useDawStore.getState(), "announceStatus");
    const view = render(field());
    expect(picker()).toHaveDisplayValue("Ann");
    await expectNoA11yViolations(view.container);

    await userEvent.selectOptions(picker(), "Ben");
    expect(picker()).toHaveDisplayValue("Ben");
    expect(picker()).toHaveAttribute("aria-busy", "true");
    await act(async () => answer(CHANGED));

    expect(picker()).not.toHaveAttribute("aria-busy");
    expect(vi.mocked(submitDocumentCommand).mock.calls[0]?.slice(1)).toEqual([
      "SetCameraFollows",
      { camera_id: "cam-b", track_id: "room_ben" },
    ]);
    expect(announceStatus).toHaveBeenCalledWith(
      "Side cam follows Ben",
      expect.anything(),
    );
    follow("room_ben");
    expect(picker()).toHaveDisplayValue("Ben");
    follow("room"); // Undo
    expect(picker()).toHaveDisplayValue("Ann");
  });

  it("goes back and says why when it was not saved", async () => {
    vi.mocked(submitDocumentCommand).mockRejectedValue(
      new Error("Host is gone"),
    );
    render(field());
    await userEvent.selectOptions(picker(), "Ben");
    expect(await screen.findByText("Host is gone")).toBeVisible();
    expect(picker()).toHaveDisplayValue("Ann");
    expect(picker()).toHaveAccessibleDescription("Host is gone");
  });

  it("is still described by the error while cameras are busy", async () => {
    vi.mocked(submitDocumentCommand).mockRejectedValue(
      new Error("Host is gone"),
    );
    const { rerender } = render(field());
    await userEvent.selectOptions(picker(), "Ben");
    await screen.findByText("Host is gone");
    rerender(field([ANN, BEN], "Wait"));
    expect(picker()).toBeDisabled();
    expect(picker()).toHaveAccessibleDescription("Host is gone");
  });

  it("is plain text with nobody else to pick, and waits while cameras are busy", () => {
    const { rerender } = render(field([ANN]));
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(screen.getByText("Follows Ann")).toBeVisible();
    rerender(field([ANN, BEN], "Wait"));
    expect(picker()).toBeDisabled();
  });

  it("never shows another person for a track that isn't dialogue any more", () => {
    follow("music");
    render(field([ANN]));
    expect(picker()).toHaveDisplayValue("No one");
  });
});
