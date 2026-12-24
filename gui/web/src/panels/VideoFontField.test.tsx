import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { submitDocumentCommand } from "../api";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject } from "../test/fixtures";
import { programView } from "../test/programFixtures";
import type { ProgramView } from "../types/project.generated";
import { VideoFontField } from "./VideoFontField";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  submitDocumentCommand: vi.fn(),
}));

const PATH = "/episodes/ep-font/episode.sharecut";
const OTHER = "/episodes/other/episode.sharecut";

function openShow(font: ProgramView["font"] = "inter", path = PATH) {
  useDawStore
    .getState()
    .hydrate(path, minimalProject({ video: programView({ font }) }));
}

const field = () =>
  screen.getByRole("combobox", { name: "Font for name titles and captions" });
const answer = (reply: Record<string, unknown>) =>
  reply as Awaited<ReturnType<typeof submitDocumentCommand>>;
const CHANGED = answer({
  command: { payload: { result: { changed: true } } },
});

describe("VideoFontField", () => {
  beforeEach(() => {
    vi.mocked(submitDocumentCommand).mockReset();
    openShow();
  });
  afterEach(() => {
    useDawStore.setState({ project: null, projectPath: "" });
  });

  it("saves the font, and shows the pick until the show has it", async () => {
    vi.mocked(submitDocumentCommand).mockResolvedValue(CHANGED);
    const { container } = render(<VideoFontField />);
    expect(field()).toHaveDisplayValue("Inter");
    await expectNoA11yViolations(container);

    await userEvent.selectOptions(field(), "Nunito (round)");
    expect(vi.mocked(submitDocumentCommand).mock.calls[0]?.slice(1)).toEqual([
      "SetVideoFont",
      { font: "nunito" },
    ]);
    expect(field()).toHaveDisplayValue("Nunito (round)");
    act(() => openShow("nunito"));
    expect(field()).toHaveDisplayValue("Nunito (round)");
    act(() => openShow("inter")); // Undo
    expect(field()).toHaveDisplayValue("Inter");
  });

  it("goes back to the saved font and says why when it was not saved", async () => {
    vi.mocked(submitDocumentCommand).mockRejectedValue(
      new Error("Host is gone"),
    );
    render(<VideoFontField />);
    await userEvent.selectOptions(field(), "Bebas Neue (tall capitals)");
    expect(await screen.findByText("Host is gone")).toBeVisible();
    expect(field()).toHaveAccessibleDescription("Host is gone");
    expect(field()).toHaveDisplayValue("Inter");
  });

  it("does not carry a waiting pick over to another show", async () => {
    vi.mocked(submitDocumentCommand).mockResolvedValue(
      answer({ queued: true }),
    );
    render(<VideoFontField />);
    await userEvent.selectOptions(field(), "Nunito (round)");
    expect(field()).toHaveDisplayValue("Nunito (round)");
    act(() => openShow("inter", OTHER));
    expect(field()).toHaveDisplayValue("Inter");
  });

  it("shows the saved font again once the show changes without a waiting pick", async () => {
    vi.mocked(submitDocumentCommand).mockResolvedValue(
      answer({ queued: true }),
    );
    render(<VideoFontField />);
    await userEvent.selectOptions(field(), "Nunito (round)");
    act(() => openShow());
    expect(field()).toHaveDisplayValue("Inter");
  });

  it("keeps an answer that comes after a switch out of the other show", async () => {
    const answers: ((reply?: typeof CHANGED) => void)[] = [];
    vi.mocked(submitDocumentCommand).mockImplementation(
      () =>
        new Promise((resolve, reject) => {
          answers.push((reply) =>
            reply ? resolve(reply) : reject(new Error("Host is gone")),
          );
        }),
    );
    const announceStatus = vi.spyOn(useDawStore.getState(), "announceStatus");
    render(<VideoFontField />);
    await userEvent.selectOptions(field(), "Nunito (round)");
    await userEvent.selectOptions(field(), "Bebas Neue (tall capitals)");
    act(() => openShow("inter", OTHER));
    await act(async () => answers[0]?.(CHANGED));
    await act(async () => answers[1]?.());
    expect(announceStatus).not.toHaveBeenCalled();
    expect(screen.queryByText("Host is gone")).toBeNull();
    expect(field()).toHaveDisplayValue("Inter");
    act(() => openShow());
    expect(screen.getByText("Host is gone")).toBeVisible();
  });

  it("is not there without video", () => {
    useDawStore.getState().hydrate(PATH, minimalProject());
    render(<VideoFontField />);
    expect(screen.queryByRole("combobox")).toBeNull();
  });
});
