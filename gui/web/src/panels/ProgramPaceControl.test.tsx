import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { submitDocumentCommand } from "../api";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject } from "../test/fixtures";
import { programView } from "../test/programFixtures";
import { ProgramPaceControl } from "./ProgramPaceControl";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  submitDocumentCommand: vi.fn(),
}));

const directed = (min: number, max: number, interjection: number) =>
  act(() =>
    useDawStore.getState().hydrate(
      "/episodes/ep-pace/episode.sharecut",
      minimalProject({
        video: programView({
          mode: "auto",
          director: {
            enabled: true,
            min_shot_sec: min,
            max_shot_sec: max,
            interjection_sec: interjection,
            lead_in_sec: 0.2,
          },
        }),
      }),
    ),
  );
const pace = (name: string) => screen.getByRole("button", { name });
const pressed = () =>
  screen
    .getAllByRole("button", { pressed: true })
    .map((button) => button.textContent);

describe("ProgramPaceControl", () => {
  beforeEach(() => {
    vi.mocked(submitDocumentCommand).mockReset();
    directed(2, 12, 0.8);
  });
  afterEach(() => {
    useDawStore.setState({ project: null, projectPath: "" });
  });

  it("saves how often the show switches cameras, and leaves the other settings alone", async () => {
    vi.mocked(submitDocumentCommand).mockResolvedValue({
      command: { payload: { result: { changed: true } } },
    } as unknown as Awaited<ReturnType<typeof submitDocumentCommand>>);
    const { container } = render(<ProgramPaceControl />);
    expect(pressed()).toEqual(["Normal"]);
    await expectNoA11yViolations(container);

    await userEvent.click(pace("Normal"));
    expect(submitDocumentCommand).not.toHaveBeenCalled();
    await userEvent.click(pace("Calm"));
    expect(pressed()).toEqual(["Calm"]);
    expect(
      screen.getByRole("group", {
        name: "How often the show switches cameras",
      }),
    ).toHaveAccessibleDescription(/4 to 20 seconds/);
    expect(useDawStore.getState().feedbackToast?.message).toBe(
      "The show switches cameras at the Calm setting",
    );
    expect(vi.mocked(submitDocumentCommand).mock.calls[0]?.slice(1)).toEqual([
      "SetDirectorParams",
      { min_shot_sec: 4, max_shot_sec: 20, interjection_sec: 1.5 },
    ]);

    directed(1, 7, 0.5);
    expect(pressed()).toEqual(["Quick"]);
  });

  it("presses none for a show with settings of its own", () => {
    directed(3, 9, 0.8);
    render(<ProgramPaceControl />);
    expect(screen.getByText(/settings of its own/)).toBeVisible();
    expect(screen.queryAllByRole("button", { pressed: true })).toEqual([]);
  });

  it("goes back and says why when it was not saved", async () => {
    vi.mocked(submitDocumentCommand).mockRejectedValue(
      new Error("Host is gone"),
    );
    render(<ProgramPaceControl />);
    await userEvent.click(pace("Quick"));
    expect(await screen.findByText("Host is gone")).toBeVisible();
    expect(pressed()).toEqual(["Normal"]);
  });
});
