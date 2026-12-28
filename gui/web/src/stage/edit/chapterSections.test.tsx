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

const queue = vi.hoisted(() => ({ count: 0, busy: false }));
vi.mock(
  "../../services/offlineQueue/offlineAttention",
  async (importOriginal) => ({
    ...(await importOriginal<
      typeof import("../../services/offlineQueue/offlineAttention")
    >()),
    queuedCommandCount: () => queue.count,
  }),
);
vi.mock("../../state/documentSendOrder", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../state/documentSendOrder")>()),
  documentActivityBusy: () => queue.busy,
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

function listen() {
  const said: string[] = [];
  const stop = useDawStore.subscribe((state, previous) => {
    if (state.statusAnnouncementSeq !== previous.statusAnnouncementSeq)
      said.push(state.statusAnnouncement);
  });
  return { said, stop };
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
    queue.count = 0;
    queue.busy = false;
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

  it("refuses an empty or invisible-only title and saves nothing to the server", async () => {
    const user = userEvent.setup();
    open();
    const title = screen.getByRole("textbox", { name: "Title" });
    const { said, stop } = listen();
    await user.clear(title);
    await user.tab();
    expect(
      await screen.findByText("A chapter needs a title. Kept Opening"),
    ).not.toHaveAttribute("role");
    await user.clear(title);
    await user.type(title, "\u200b\u2060\u00ad");
    expect(title).toHaveValue("\u200b\u2060\u00ad");
    await user.keyboard("{Enter}");
    expect(said).toEqual([
      "A chapter needs a title. Kept Opening",
      "A chapter needs a title. Kept Opening",
    ]);
    stop();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(updateChapter).not.toHaveBeenCalled();
    expect(title).toHaveValue("Opening");
  });

  it("shows the stored title after a trailing space or invisible char saves nothing", async () => {
    const user = userEvent.setup();
    open();
    const title = screen.getByRole("textbox", { name: "Title" });
    await user.type(title, " {Enter}");
    expect(title).toHaveValue("Opening");
    await user.type(title, "\u200b");
    expect(title).toHaveValue("Opening\u200b");
    await user.keyboard("{Enter}");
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

  it("snaps a typed Time to the 0.1 s grid (#2960)", async () => {
    open();
    await typeScrub("Time", "12.345");
    expect(updateChapter).toHaveBeenCalledExactlyOnceWith(
      "/tmp/p.json",
      5,
      "Opening",
      12.3,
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

  it("says a refusal of the chapter left behind without showing it on the next one", async () => {
    open("host", [
      { time: 5, title: "Opening" },
      { time: 12, title: "Interview" },
    ]);
    fireEvent.keyDown(screen.getByRole("spinbutton", { name: "Time" }), {
      key: "Enter",
    });
    fireEvent.change(screen.getByRole("textbox", { name: "Time" }), {
      target: { value: "12.4" },
    });
    await act(async () => {
      useDawStore.setState({
        selection: { kind: "chapter", id: "Interview", time: 12 },
      });
    });
    const message = "Interview already starts at 0:12";
    expect(updateChapter).not.toHaveBeenCalled();
    expect(useDawStore.getState().statusAnnouncement).toBe(message);
    expect(screen.queryByText(message)).toBeNull();
  });

  it("refuses a retime into a second another chapter starts in", async () => {
    open("host", [
      { time: 5, title: "Opening" },
      { time: 12.2, title: "Interview" },
    ]);
    const { said, stop } = listen();
    await typeScrub("Time", "12.7");
    expect(
      await screen.findByText("Interview already starts at 0:12"),
    ).not.toHaveAttribute("role");
    expect(screen.queryByRole("alert")).toBeNull();
    await typeScrub("Time", "12.4");
    expect(said).toEqual([
      "Interview already starts at 0:12",
      "Interview already starts at 0:12",
    ]);
    stop();
    expect(updateChapter).not.toHaveBeenCalled();
    expect(screen.getByRole("spinbutton", { name: "Time" })).toHaveAttribute(
      "aria-valuetext",
      "0:05.0",
    );
  });

  it.each([
    ["a queued command", { count: 1, busy: false }],
    ["document activity busy", { count: 0, busy: true }],
  ])("lets the server decide a retime with %s", async (_label, state) => {
    queue.count = state.count;
    queue.busy = state.busy;
    vi.mocked(updateChapter).mockRejectedValueOnce(
      new ApiError(
        "Interview already starts at 0:12",
        "chapter_time_taken",
        400,
      ),
    );
    open("host", [
      { time: 5, title: "Opening" },
      { time: 12.2, title: "Interview" },
    ]);
    const { said, stop } = listen();
    await typeScrub("Time", "12.7");
    expect(updateChapter).toHaveBeenCalledExactlyOnceWith(
      "/tmp/p.json",
      5,
      "Opening",
      12.7,
      "Opening",
    );
    expect(
      await screen.findByText("Interview already starts at 0:12"),
    ).not.toHaveAttribute("role");
    expect(said).toEqual(["Interview already starts at 0:12"]);
    stop();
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

  it.each([
    ["Interview already starts at 0:12", "chapter_time_taken"],
    ["A chapter needs a title. Kept Opening", "chapter_title_required"],
  ])("says the server's chapter refusal as is: %s", async (message, code) => {
    vi.mocked(updateChapter).mockRejectedValueOnce(
      new ApiError(message, code, 400),
    );
    const { said, stop } = listen();
    open();
    await typeScrub("Time", "12.5");
    expect(await screen.findByText(message)).not.toHaveAttribute("role");
    expect(said).toEqual([message]);
    stop();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(useDawStore.getState().selection).toEqual({
      kind: "chapter",
      id: "Opening",
      time: 5,
    });
  });

  it("keeps an alert for a save that failed for another reason", async () => {
    vi.mocked(updateChapter).mockRejectedValueOnce(new Error("Save failed"));
    open();
    await typeScrub("Time", "20");
    expect(await screen.findByRole("alert")).toHaveTextContent("Save failed");
  });

  it("finds the selected chapter by title and time when titles repeat", async () => {
    open(
      "host",
      [
        { time: 10.2, title: "Dup" },
        { time: 30, title: "Other" },
        { time: 50, title: "Dup" },
      ],
      { id: "Dup", time: 50 },
    );
    await typeScrub("Time", "50.5");
    expect(updateChapter).toHaveBeenCalledExactlyOnceWith(
      "/tmp/p.json",
      50,
      "Dup",
      50.5,
      "Dup",
    );
  });

  it("names the other same-titled chapter when it holds the second", async () => {
    open(
      "host",
      [
        { time: 10.2, title: "Dup" },
        { time: 30, title: "Other" },
        { time: 50, title: "Dup" },
      ],
      { id: "Dup", time: 50 },
    );
    await typeScrub("Time", "10.5");
    expect(
      await screen.findByText("Dup already starts at 0:10"),
    ).toBeInTheDocument();
    expect(updateChapter).not.toHaveBeenCalled();
  });

  it("shows the time as a clock", () => {
    open("host", [{ time: 12.3, title: "Opening" }], {
      id: "Opening",
      time: 12.3,
    });
    const time = screen.getByRole("spinbutton", { name: "Time" });
    expect(time).toHaveAttribute("aria-valuetext", "0:12.3");
  });

  it("shows Open in Deliver for host and Editor links and hides it for Viewer/Commenter", () => {
    const hostView = open("host");
    expect(
      screen.getByRole("button", { name: "Open in Deliver" }),
    ).toBeInTheDocument();
    hostView.unmount();

    const shareView = open("share");
    expect(
      screen.getByRole("button", { name: "Open in Deliver" }),
    ).toBeInTheDocument();
    shareView.unmount();

    for (const mode of ["view", "comment"] as const) {
      useDawStore
        .getState()
        .hydrate(
          shareProjectKey("tok"),
          { ...minimalProject(), chapters: [{ time: 5, title: "Opening" }] },
          mode,
          [mode],
        );
      useDawStore.setState({
        selection: { kind: "chapter", id: "Opening", time: 5 },
      });
      const view = render(<SectionsBody withRange={false} />);
      expect(
        screen.queryByRole("button", { name: "Open in Deliver" }),
      ).toBeNull();
      view.unmount();
    }
  });
});
