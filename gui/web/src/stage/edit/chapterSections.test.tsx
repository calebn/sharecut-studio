import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { updateChapter } from "../../api";
import { shareProjectKey } from "../../shareMode";
import { useDawStore } from "../../state/dawStore";
import { expectNoA11yViolations } from "../../test/a11y";
import { minimalProject } from "../../test/fixtures";
import type { ChapterMarker } from "../../types/project";
import { ApiError } from "../../utils/apiError";
import { SectionsBody } from "./SectionsBody";

vi.mock("../../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api")>()),
  updateChapter: vi.fn(async () => undefined),
}));

function open(
  hydrateAs: "host" | "share" = "host",
  chapters: ChapterMarker[] = [{ time: 5, title: "Opening" }],
  selected: { id: string; time: number } = { id: "Opening", time: 5 },
) {
  const project = { ...minimalProject(), chapters };
  if (hydrateAs === "share")
    useDawStore
      .getState()
      .hydrate(shareProjectKey("tok"), project, "edit", ["edit"]);
  else useDawStore.getState().hydrate("/tmp/p.json", project);
  useDawStore.setState({
    selection: { kind: "chapter", ...selected },
  });
  return render(<SectionsBody withRange={false} />);
}

async function typeScrub(name: string, value: string) {
  await act(async () => {
    fireEvent.keyDown(screen.getByRole("spinbutton", { name }), {
      key: "Enter",
    });
  });
  const input = screen.getByRole("textbox", { name });
  fireEvent.change(input, { target: { value } });
  await act(async () => {
    fireEvent.keyDown(input, { key: "Enter" });
  });
}

describe("chapter content", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("saves a retitle once on blur and explains why Time edits must wait", async () => {
    let settle: () => void = () => undefined;
    vi.mocked(updateChapter).mockImplementationOnce(
      () => new Promise<void>((resolve) => (settle = resolve)),
    );
    const user = userEvent.setup();
    const { container } = open();
    const title = screen.getByRole("textbox", { name: "Title" });
    const time = screen.getByRole("spinbutton", { name: "Time" });
    expect(title).toHaveValue("Opening");
    expect(time).toBeVisible();
    await expectNoA11yViolations(container);
    await user.clear(title);
    await user.type(title, "Interview");
    expect(updateChapter).not.toHaveBeenCalled();
    await user.tab();
    expect(updateChapter).toHaveBeenCalledTimes(1);
    expect(updateChapter).toHaveBeenCalledWith(
      "/tmp/p.json",
      5,
      "Opening",
      5,
      "Interview",
    );
    const pending = "Saving chapter. Try again when it finishes.";
    expect(screen.getByText(pending)).toBeVisible();
    expect(title).toHaveAccessibleDescription(pending);
    expect(time).toHaveAccessibleDescription(pending);
    fireEvent.keyDown(time, { key: "ArrowUp" });
    expect(updateChapter).toHaveBeenCalledTimes(1);
    await act(async () => settle());
    expect(screen.queryByText(pending)).toBeNull();
    expect(time).not.toHaveAccessibleDescription();
    expect(useDawStore.getState().selection).toEqual({
      kind: "chapter",
      id: "Interview",
      time: 5,
    });
  });

  it("saves a retitle on Enter", async () => {
    const user = userEvent.setup();
    open();
    const title = screen.getByRole("textbox", { name: "Title" });
    await user.clear(title);
    await user.type(title, "Interview{Enter}");
    expect(updateChapter).toHaveBeenCalledTimes(1);
  });

  it("does not save an unchanged title", async () => {
    const user = userEvent.setup();
    open();
    await user.click(screen.getByRole("textbox", { name: "Title" }));
    await user.tab();
    expect(updateChapter).not.toHaveBeenCalled();
  });

  it("refuses an empty title and restores nothing to the server", async () => {
    const user = userEvent.setup();
    open();
    const title = screen.getByRole("textbox", { name: "Title" });
    await user.clear(title);
    await user.tab();
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "A chapter needs a title. Kept Opening",
    );
    expect(updateChapter).not.toHaveBeenCalled();
    expect(title).toHaveValue("Opening");
  });

  it("shows the stored title after a trailing space saves nothing", async () => {
    const user = userEvent.setup();
    open();
    const title = screen.getByRole("textbox", { name: "Title" });
    await user.type(title, " {Enter}");
    expect(title).toHaveValue("Opening");
    expect(updateChapter).not.toHaveBeenCalled();
  });

  it("saves a new time through the Scrub field with the old identity", async () => {
    open();
    await typeScrub("Time", "12.5");
    expect(updateChapter).toHaveBeenCalledTimes(1);
    expect(updateChapter).toHaveBeenCalledWith(
      "/tmp/p.json",
      5,
      "Opening",
      12.5,
      "Opening",
    );
    expect(useDawStore.getState().selection).toEqual({
      kind: "chapter",
      id: "Opening",
      time: 12.5,
    });
  });

  it("keeps the Inspector open on the renamed chapter", async () => {
    const user = userEvent.setup();
    open();
    useDawStore.setState({ inspectorKey: "chapter:Opening" });
    const title = screen.getByRole("textbox", { name: "Title" });
    await user.clear(title);
    await user.type(title, "Interview{Enter}");
    expect(updateChapter).toHaveBeenCalledExactlyOnceWith(
      "/tmp/p.json",
      5,
      "Opening",
      5,
      "Interview",
    );
    expect(useDawStore.getState().selection).toEqual({
      kind: "chapter",
      id: "Interview",
      time: 5,
    });
    expect(useDawStore.getState().inspectorKey).toBe("chapter:Interview");
  });

  it("leaves a newer selection alone when a slow rename finishes", async () => {
    let finish: () => void = () => undefined;
    vi.mocked(updateChapter).mockImplementationOnce(
      () => new Promise<void>((resolve) => (finish = resolve)),
    );
    const user = userEvent.setup();
    open();
    const title = screen.getByRole("textbox", { name: "Title" });
    await user.clear(title);
    await user.type(title, "Interview{Enter}");
    act(() => useDawStore.setState({ selection: { kind: "social", id: "x" } }));
    await act(async () => finish());
    expect(useDawStore.getState().selection).toEqual({
      kind: "social",
      id: "x",
    });
  });

  it("puts the title back on Escape and lets a second Escape through", async () => {
    const user = userEvent.setup();
    open();
    const title = screen.getByRole("textbox", { name: "Title" });
    await user.clear(title);
    await user.type(title, "Interview");
    await user.keyboard("{Escape}");
    expect(title).toHaveValue("Opening");
    expect(updateChapter).not.toHaveBeenCalled();
    expect(fireEvent.keyDown(title, { key: "Escape" })).toBe(true);
  });

  it("holds the title read-only while a save is in flight", async () => {
    let settle: () => void = () => undefined;
    vi.mocked(updateChapter).mockImplementationOnce(
      () =>
        new Promise<undefined>(
          (resolve) => (settle = () => resolve(undefined)),
        ),
    );
    const user = userEvent.setup();
    open();
    await typeScrub("Time", "6");
    const title = screen.getByRole("textbox", { name: "Title" });
    expect(title).toHaveAttribute("readonly");
    expect(title).toHaveAttribute("aria-busy", "true");
    expect(screen.getByRole("spinbutton", { name: "Time" })).toHaveAttribute(
      "aria-busy",
      "true",
    );
    await user.type(title, "X");
    expect(title).toHaveValue("Opening");
    await act(async () => settle());
    expect(title).not.toHaveAttribute("readonly");
    await user.type(title, "!");
    expect(title).toHaveValue("Opening!");
  });

  it("refuses a time outside the episode", async () => {
    open();
    await typeScrub("Time", "4000");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Enter a number from 0 to 60 s",
    );
    expect(updateChapter).not.toHaveBeenCalled();
  });

  it("saves a time inside the episode", async () => {
    open();
    await typeScrub("Time", "12");
    expect(updateChapter).toHaveBeenCalledExactlyOnceWith(
      "/tmp/p.json",
      5,
      "Opening",
      12,
      "Opening",
    );
  });

  it("offers neither Apply nor Seek", () => {
    open();
    expect(screen.getByRole("textbox", { name: "Title" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Apply" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Seek" })).toBeNull();
  });

  it("keeps the typed title and reports a failed save as an alert", async () => {
    vi.mocked(updateChapter).mockRejectedValueOnce(new Error("Save failed"));
    const user = userEvent.setup();
    open();
    const title = screen.getByRole("textbox", { name: "Title" });
    await user.clear(title);
    await user.type(title, "Interview");
    await user.tab();
    expect(await screen.findByRole("alert")).toHaveTextContent("Save failed");
    expect(title).toHaveValue("Interview");
  });

  it("keeps chapter mutation unavailable on shares, including edit shares", async () => {
    const { container } = open("share");
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(screen.getByText("Opening")).toBeVisible();
    expect(screen.getByRole("spinbutton", { name: "Time" })).toHaveAttribute(
      "aria-readonly",
      "true",
    );
    expect(updateChapter).not.toHaveBeenCalled();
    await expectNoA11yViolations(container);
  });

  it("sends one save for two Enters while the first is pending", async () => {
    const user = userEvent.setup();
    let settle: () => void = () => undefined;
    vi.mocked(updateChapter).mockImplementationOnce(
      () =>
        new Promise<undefined>((resolve) => {
          settle = () => resolve(undefined);
        }),
    );
    open();
    const title = screen.getByRole("textbox", { name: "Title" });
    await user.clear(title);
    await user.type(title, "Interview");
    fireEvent.keyDown(title, { key: "Enter" });
    fireEvent.keyDown(title, { key: "Enter" });
    expect(updateChapter).toHaveBeenCalledTimes(1);
    await act(async () => settle());
  });

  it("sends nothing on blur while a save is pending", async () => {
    const user = userEvent.setup();
    let settle: () => void = () => undefined;
    vi.mocked(updateChapter).mockImplementationOnce(
      () =>
        new Promise<undefined>((resolve) => {
          settle = () => resolve(undefined);
        }),
    );
    open();
    const title = screen.getByRole("textbox", { name: "Title" });
    await user.clear(title);
    await user.type(title, "Interview");
    await act(async () => {
      fireEvent.keyDown(screen.getByRole("spinbutton", { name: "Time" }), {
        key: "ArrowUp",
      });
    });
    await user.tab();
    expect(updateChapter).toHaveBeenCalledTimes(1);
    await act(async () => settle());
  });

  it("commits a title draft held during a Time save after it settles", async () => {
    const user = userEvent.setup();
    let settle: () => void = () => undefined;
    vi.mocked(updateChapter).mockImplementationOnce(
      () =>
        new Promise<undefined>((resolve) => {
          settle = () => resolve(undefined);
        }),
    );
    open();
    const title = screen.getByRole("textbox", { name: "Title" });
    await user.clear(title);
    await user.type(title, "Interview");
    await act(async () => {
      fireEvent.keyDown(screen.getByRole("spinbutton", { name: "Time" }), {
        key: "ArrowUp",
      });
    });
    fireEvent.keyDown(title, { key: "Enter" });
    expect(updateChapter).toHaveBeenCalledTimes(1);
    await act(async () => settle());
    fireEvent.keyDown(screen.getByRole("textbox", { name: "Title" }), {
      key: "Enter",
    });
    expect(updateChapter).toHaveBeenCalledTimes(2);
    expect(updateChapter).toHaveBeenLastCalledWith(
      "/tmp/p.json",
      5.1,
      "Opening",
      5.1,
      "Interview",
    );
  });

  it("leaves a newly selected chapter editable while another save is pending", async () => {
    let settle: () => void = () => undefined;
    vi.mocked(updateChapter).mockImplementationOnce(
      () =>
        new Promise<undefined>((resolve) => {
          settle = () => resolve(undefined);
        }),
    );
    open();
    await typeScrub("Time", "6");
    expect(screen.getByRole("textbox", { name: "Title" })).toHaveAttribute(
      "readonly",
    );
    act(() =>
      useDawStore.setState({
        selection: { kind: "chapter", id: "Closing", time: 30 },
      }),
    );
    const title = screen.getByRole("textbox", { name: "Title" });
    expect(title).toHaveValue("Closing");
    expect(title).not.toHaveAttribute("readonly");
    expect(
      screen.getByRole("spinbutton", { name: "Time" }),
    ).not.toHaveAttribute("aria-busy", "true");
    await act(async () => settle());
  });

  it("does not show a failed save on the chapter selected afterwards", async () => {
    let fail: (e: Error) => void = () => undefined;
    vi.mocked(updateChapter).mockImplementationOnce(
      () =>
        new Promise<undefined>((_, reject) => {
          fail = reject;
        }),
    );
    open();
    await typeScrub("Time", "6");
    act(() =>
      useDawStore.setState({
        selection: { kind: "chapter", id: "Closing", time: 30 },
      }),
    );
    await act(async () => fail(new Error("Save failed")));
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("refuses a retime into a second another chapter starts in", async () => {
    open("host", [
      { time: 5, title: "Opening" },
      { time: 12.2, title: "Interview" },
    ]);
    await typeScrub("Time", "12.7");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Interview already starts at 0:12",
    );
    expect(updateChapter).not.toHaveBeenCalled();
    expect(screen.getByRole("spinbutton", { name: "Time" })).toHaveAttribute(
      "aria-valuetext",
      "0:05.0",
    );
  });

  it("moves a chapter inside its own second", async () => {
    open("host", [
      { time: 5, title: "Opening" },
      { time: 12.2, title: "Interview" },
    ]);
    await typeScrub("Time", "5.4");
    expect(updateChapter).toHaveBeenCalledExactlyOnceWith(
      "/tmp/p.json",
      5,
      "Opening",
      5.4,
      "Opening",
    );
  });

  it("shows the server's chapter refusal as is", async () => {
    vi.mocked(updateChapter).mockRejectedValueOnce(
      new ApiError(
        "Interview already starts at 0:12",
        "chapter_time_taken",
        400,
      ),
    );
    open();
    await typeScrub("Time", "12.5");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Interview already starts at 0:12",
    );
  });

  it("shows the time as a clock", () => {
    open("host", [{ time: 12.3, title: "Opening" }], {
      id: "Opening",
      time: 12.3,
    });
    const time = screen.getByRole("spinbutton", { name: "Time" });
    expect(time).toHaveAttribute("aria-valuetext", "0:12.3");
  });
});
