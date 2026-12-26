import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { OpenedCopy, VideoCopy, VideoCopyList } from "../record";
import { expectNoA11yViolations } from "../test/a11y";
import { type ExportOutcome, shareOrSave } from "../utils/shareOrSave";
import { VideoCopies, type VideoCopiesProps } from "./VideoCopies";

vi.mock("../utils/shareOrSave", () => ({ shareOrSave: vi.fn() }));

const MIB = 1_048_576;
const blob = new Blob(["mp4"], { type: "video/mp4" });

const INTRO = "Save a copy in case the host needs it. The copy has no sound.";
const SPACE = "Each copy needs its own free space on this device.";
const LIST_FAILED = "We couldn't read all the video on this device.";

function copyOf(over: Partial<VideoCopy> = {}) {
  const release = vi.fn();
  const open = vi.fn<() => Promise<OpenedCopy>>(async () => ({
    kind: "ready",
    blob,
    holdMs: 1234,
    release,
  }));
  const copy: VideoCopy = {
    key: "1:0",
    take: 1,
    segment: 0,
    bytes: 357.6 * MIB,
    span: { startSec: 0, durationSec: 300 },
    writing: false,
    open,
    ...over,
  };
  return { copy, release, open };
}

const second = () =>
  copyOf({ key: "1:1", segment: 1, bytes: 157.3 * MIB, span: null });

const listOf = (
  copies: readonly VideoCopy[],
  over: Partial<VideoCopyList> = {},
): VideoCopyList => ({ copies, sent: new Set(), complete: true, ...over });

const loading = (list: VideoCopyList) => vi.fn(async () => list);

async function mount(over: Partial<VideoCopiesProps> = {}) {
  const props: VideoCopiesProps = {
    load: loading(listOf([copyOf().copy])),
    version: "v1",
    place: "cover",
    ...over,
  };
  const view = render(<VideoCopies {...props} />);
  await act(async () => {});
  const change = async (next: Partial<VideoCopiesProps>) => {
    view.rerender(<VideoCopies {...props} {...next} />);
    await act(async () => {});
  };
  return { ...view, change };
}

const rows = () =>
  screen
    .getAllByRole("listitem")
    .map((item) => item.querySelector(".video-copies-part")?.textContent);
const saveButton = (name = "Save a copy of take 2, part 1") =>
  screen.getByRole("button", { name });
const spoken = () => screen.getByRole("status").textContent;

const outcome = (result: ExportOutcome) =>
  vi.mocked(shareOrSave).mockResolvedValue(result);

beforeEach(() => {
  vi.mocked(shareOrSave).mockReset();
  outcome({ kind: "downloaded", filename: "f", afterShare: false });
});

afterEach(() => {
  vi.useRealTimers();
});

describe("VideoCopies", () => {
  it("says a sent piece the host could not add is not in the project", async () => {
    await mount({
      load: loading(listOf([copyOf({ unplaced: true }).copy])),
    });
    expect(screen.getByRole("heading")).toHaveTextContent(
      "Video to save from this device (1 part)",
    );
    expect(rows()).toEqual([
      "Take 2, part 1 · 0:00 to 5:00 · 357.6 MiB · sent, not in the project yet",
    ]);
  });

  it("shows the heading, the two lines and a row a piece", async () => {
    const view = await mount({
      load: loading(listOf([copyOf().copy, second().copy])),
    });

    expect(
      screen.getByRole("heading", {
        name: "Unsent video on this device (2 parts)",
      }),
    ).toBeInTheDocument();
    expect(screen.getByText(INTRO)).toBeInTheDocument();
    expect(screen.getByText(SPACE)).toBeInTheDocument();
    expect(rows()).toEqual([
      "Take 2, part 1 · 0:00 to 5:00 · 357.6 MiB",
      "Take 2, part 2 · 157.3 MiB · may end early",
    ]);
    expect(saveButton()).toHaveTextContent("Save a copy");
    expect(view.container.textContent).not.toMatch(/saved/i);
    await expectNoA11yViolations(view.container);
  });

  it("counts one part", async () => {
    await mount();

    expect(
      screen.getByRole("heading", {
        name: "Unsent video on this device (1 part)",
      }),
    ).toBeInTheDocument();
  });

  it("renders nothing for an empty, complete list", async () => {
    const view = await mount({ load: loading(listOf([])) });

    expect(view.container.textContent).toBe("");
    expect(screen.queryByRole("heading")).toBeNull();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("fills a live region that was already there when the first read fails", async () => {
    let fail: (error: Error) => void = () => undefined;
    const view = await mount({
      load: () => new Promise<VideoCopyList>((_, reject) => (fail = reject)),
    });
    const region = view.container.querySelector('[aria-live="polite"]');
    expect(region).toBeInTheDocument();
    expect(region).toHaveTextContent("");

    await act(async () => fail(new Error("unreadable")));

    expect(view.container.querySelector('[aria-live="polite"]')).toBe(region);
    expect(region).toHaveTextContent(LIST_FAILED);
  });

  it.each([
    ["rejects", () => vi.fn(async () => Promise.reject(new Error("disk")))],
    [
      "is incomplete",
      () => loading(listOf([copyOf().copy], { complete: false })),
    ],
  ])("says so and reads again when the list %s", async (name, make) => {
    const load = make();
    await mount({ load });

    expect(screen.getByText(LIST_FAILED)).toBeInTheDocument();
    expect(screen.queryAllByRole("listitem")).toHaveLength(
      name === "rejects" ? 0 : 1,
    );
    await userEvent.click(screen.getByRole("button", { name: "Check again" }));
    expect(load).toHaveBeenCalledTimes(2);
  });

  const liveLine = () =>
    screen.getByText(LIST_FAILED).closest('[aria-live="polite"]');
  const checkAgain = () => screen.getByRole("button", { name: "Check again" });
  const incompleteThen = (next: VideoCopyList) =>
    vi
      .fn<() => Promise<VideoCopyList>>()
      .mockResolvedValueOnce(listOf([copyOf().copy], { complete: false }))
      .mockResolvedValue(next);

  it("says the unread line again, once, when Check again still fails", async () => {
    const load = incompleteThen(listOf([copyOf().copy], { complete: false }));
    const view = await mount({ load });
    const region = liveLine();
    const first = screen.getByText(LIST_FAILED);
    expect(region).not.toBeNull();

    await userEvent.click(checkAgain());

    expect(liveLine()).toBe(region);
    const again = screen.getByText(LIST_FAILED);
    expect(again).not.toBe(first);
    expect(checkAgain()).toHaveFocus();

    await view.change({ version: "v2", load });
    expect(screen.getByText(LIST_FAILED)).toBe(again);
  });

  it.each([
    ["cover", () => screen.getByRole("heading")],
    ["room", () => document.querySelector("summary")],
  ] as const)(
    "moves focus to the heading after Check again reads the list in the %s",
    async (place, heading) => {
      await mount({
        place,
        load: incompleteThen(listOf([copyOf().copy])),
      });

      await userEvent.click(checkAgain());

      expect(screen.queryByText(LIST_FAILED)).toBeNull();
      expect(heading()).toHaveFocus();
    },
  );

  it("says there is nothing to save when Check again finds none", async () => {
    const load = vi
      .fn<() => Promise<VideoCopyList>>()
      .mockRejectedValueOnce(new Error("disk"))
      .mockResolvedValue(listOf([]));
    await mount({ load });

    await userEvent.click(checkAgain());

    expect(
      screen.getByText("There's no video to save from this device."),
    ).toHaveFocus();
  });

  it("leaves focus alone when a reread succeeds by itself", async () => {
    const view = await mount({
      load: incompleteThen(listOf([copyOf().copy])),
    });

    await view.change({
      version: "v2",
      load: loading(listOf([copyOf().copy])),
    });

    expect(screen.queryByText(LIST_FAILED)).toBeNull();
    expect(document.body).toHaveFocus();
  });

  it.each(["the next read", "the press"] as const)(
    "drops the not-in-project words once %s says the host has the piece",
    async (when) => {
      const h = copyOf({ unplaced: true });
      if (when === "the press") h.open.mockResolvedValue({ kind: "sent" });
      const view = await mount({
        place: "room",
        load: loading(listOf([h.copy])),
      });
      await userEvent.click(saveButton());

      if (when === "the next read") {
        await view.change({
          version: "v2",
          load: loading(listOf([], { sent: new Set(["1:0"]) })),
        });
      }

      expect(rows()).toEqual(["Take 2, part 1 · 0:00 to 5:00 · 357.6 MiB"]);
      expect(spoken()).toBe("This part has been sent.");
    },
  );

  it("hands the copy over with its type, name and hold", async () => {
    const h = copyOf();
    await mount({ load: loading(listOf([h.copy])) });

    await userEvent.click(saveButton());

    expect(shareOrSave).toHaveBeenCalledWith({
      blob,
      filename: "video-take-2-part-1-from-00m00s.mp4",
      type: "video/mp4",
      revokeAfterMs: 1234,
    });
    expect(h.release).not.toHaveBeenCalled();
  });

  it.each([
    [
      { kind: "downloaded", filename: "f", afterShare: false },
      "Check your downloads. Keep this page open until the video has finished downloading.",
    ],
    [
      { kind: "shared" },
      "Check that the video is in Photos or Files before you close this page.",
    ],
  ] as const)("says what came of a %o", async (result, message) => {
    outcome(result);
    const view = await mount();

    await userEvent.click(saveButton());

    expect(spoken()).toBe(message);
    const again = saveButton("Save again: take 2, part 1");
    expect(again).toHaveTextContent("Save again");
    expect(view.container.textContent).not.toMatch(/saved/i);
  });

  it("goes back to idle and lets go when the share sheet is closed", async () => {
    outcome({ kind: "cancelled" });
    const h = copyOf();
    await mount({ load: loading(listOf([h.copy])) });

    await userEvent.click(saveButton());

    expect(h.release).toHaveBeenCalledOnce();
    expect(spoken()).toBe("");
    expect(saveButton()).toHaveTextContent("Save a copy");
  });

  it.each([
    ["busy", "This part is in use. Try again in a moment."],
    ["sent", "This part has been sent."],
    ["gone", "This part is no longer on this device."],
  ] as const)("says the piece is %s", async (kind, message) => {
    const h = copyOf();
    h.open.mockResolvedValue({ kind });
    await mount({ load: loading(listOf([h.copy])) });

    await userEvent.click(saveButton());

    expect(spoken()).toBe(message);
    expect(shareOrSave).not.toHaveBeenCalled();
  });

  it.each(["open", "share"])("says so when the %s fails", async (step) => {
    const h = copyOf();
    if (step === "open") h.open.mockRejectedValue(new Error("read"));
    else vi.mocked(shareOrSave).mockRejectedValue(new Error("share"));
    await mount({ load: loading(listOf([h.copy])) });

    await userEvent.click(saveButton());

    expect(spoken()).toBe("We couldn't read this part. Try again.");
    expect(h.release).toHaveBeenCalledTimes(step === "share" ? 1 : 0);
  });

  it("holds every button while one prepares, keeping focus", async () => {
    let finish: (opened: OpenedCopy) => void = () => undefined;
    const first = copyOf();
    first.open.mockReturnValue(new Promise((done) => (finish = done)));
    const other = second();
    await mount({ load: loading(listOf([first.copy, other.copy])) });

    await userEvent.click(saveButton());

    const pressed = screen.getByRole("button", { name: "Preparing…" });
    expect(pressed).toHaveFocus();
    for (const button of screen.getAllByRole("button")) {
      expect(button).toHaveAttribute("aria-disabled", "true");
      expect(button).toHaveAttribute("aria-busy", "true");
      expect(button).not.toBeDisabled();
    }
    await userEvent.click(saveButton("Save a copy of take 2, part 2"));
    await userEvent.click(pressed);
    expect(other.open).not.toHaveBeenCalled();
    expect(first.open).toHaveBeenCalledOnce();

    await act(async () => finish({ kind: "busy" }));
    expect(saveButton()).toHaveFocus();
    expect(saveButton()).not.toHaveAttribute("aria-disabled");
  });

  it("keeps a pressed row once its piece is sent, and drops the others", async () => {
    const first = copyOf();
    const other = second();
    const view = await mount({
      load: loading(listOf([first.copy, other.copy])),
    });
    await userEvent.click(saveButton());

    await view.change({
      version: "v2",
      load: loading(listOf([], { sent: new Set(["1:0", "1:1"]) })),
    });

    const [row, ...rest] = screen.getAllByRole("listitem");
    expect(rest).toEqual([]);
    expect(
      within(row!).getByText("This part has been sent."),
    ).toBeInTheDocument();
    expect(within(row!).getByRole("button")).toHaveAttribute(
      "aria-disabled",
      "true",
    );
    expect(first.release).not.toHaveBeenCalled();
  });

  it.each(["sent", "gone"] as const)(
    "drops the count once the only row kept is %s",
    async (kind) => {
      const h = copyOf();
      h.open.mockResolvedValue({ kind });
      await mount({ load: loading(listOf([h.copy])) });

      await userEvent.click(saveButton());

      expect(
        screen.getByRole("heading", { name: "Video parts" }),
      ).toBeInTheDocument();
      expect(screen.getAllByRole("listitem")).toHaveLength(1);
      expect(screen.queryByText(/Unsent video/)).toBeNull();
    },
  );

  it.each(["sent", "gone"] as const)(
    "offers a row again when its piece is unsent after reading %s",
    async (kind) => {
      const message =
        kind === "sent"
          ? "This part has been sent."
          : "This part is no longer on this device.";
      const h = copyOf();
      h.open.mockResolvedValueOnce({ kind });
      const view = await mount({ load: loading(listOf([h.copy])) });
      await userEvent.click(saveButton());

      await view.change({ version: "v2", load: loading(listOf([])) });
      expect(spoken()).toBe(message);

      await view.change({ version: "v3", load: loading(listOf([h.copy])) });
      expect(spoken()).toBe("");
      expect(screen.queryByText(message)).toBeNull();
      expect(saveButton()).not.toHaveAttribute("aria-disabled");

      await userEvent.click(saveButton());
      expect(h.open).toHaveBeenCalledTimes(2);
    },
  );

  it("keeps Save again when a later share is cancelled", async () => {
    const h = copyOf();
    await mount({ load: loading(listOf([h.copy])) });
    await userEvent.click(saveButton());
    outcome({ kind: "cancelled" });

    await userEvent.click(saveButton("Save again: take 2, part 1"));

    expect(saveButton("Save again: take 2, part 1")).toHaveTextContent(
      "Save again",
    );
    expect(spoken()).toBe("");
  });

  it("ignores a read that lands after a newer one replaced it", async () => {
    let finish: (list: VideoCopyList) => void = () => undefined;
    const view = await mount({
      load: () => new Promise<VideoCopyList>((done) => (finish = done)),
    });
    await view.change({ version: "v2", load: loading(listOf([])) });

    await act(async () => finish(listOf([copyOf().copy])));

    expect(view.container.textContent).toBe("");
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("does not release a hold when it unmounts", async () => {
    const h = copyOf();
    const view = await mount({ load: loading(listOf([h.copy])) });
    await userEvent.click(saveButton());

    view.unmount();

    expect(h.release).not.toHaveBeenCalled();
  });

  it("offers no button while a part is being written, and reads again", async () => {
    vi.useFakeTimers();
    const load = vi
      .fn()
      .mockResolvedValueOnce(
        listOf([copyOf({ writing: true, span: null }).copy]),
      )
      .mockResolvedValue(listOf([copyOf().copy]));
    await mount({ load });

    expect(screen.getByText("Finishing this part…")).toBeInTheDocument();
    expect(screen.queryByRole("button")).toBeNull();
    expect(rows()).toEqual(["Take 2, part 1 · 357.6 MiB"]);

    await act(() => vi.advanceTimersByTimeAsync(2000));
    expect(saveButton()).toBeInTheDocument();
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    expect(load).toHaveBeenCalledTimes(2);
  });

  it("aborts its read when it unmounts", async () => {
    let signal: AbortSignal | null = null;
    const view = await mount({
      load: (given) => {
        signal = given;
        return new Promise(() => undefined);
      },
    });

    view.unmount();

    expect(signal!.aborted).toBe(true);
  });
});

describe("VideoCopies in the room", () => {
  const details = () => document.querySelector("details")!;
  const summary = () =>
    screen.getByText("Unsent video on this device (1 part)");

  it("starts closed, opens once when asked to, then stays as left", async () => {
    const view = await mount({ place: "room" });
    expect(details()).not.toHaveAttribute("open");

    await view.change({ startOpen: true });
    expect(details()).toHaveAttribute("open");

    await userEvent.click(summary());
    expect(details()).not.toHaveAttribute("open");
    await view.change({ startOpen: false });
    await view.change({ startOpen: true });
    expect(details()).not.toHaveAttribute("open");
  });

  it("keeps one status line outside the list's disclosure", async () => {
    await mount({ place: "room", startOpen: true });

    expect(screen.getByRole("status").closest("details")).toBeNull();
  });
});
