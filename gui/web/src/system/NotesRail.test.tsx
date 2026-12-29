import { readFileSync } from "node:fs";
import { join } from "node:path";
import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import { expectNoA11yViolations } from "../test/a11y";
import { expectTip } from "../test/expectTip";
import { FakeResizeObserver, stubResizeObserver } from "../test/resizeObserver";
import { SRC_ROOT } from "../test/sourceFiles";
import { getByTip } from "../test/tipQueries";
import { UNAVAILABLE_REASON } from "../utils/disabledReason";
import { NotesRail, type NotesRailProps } from "./NotesRail";
import * as railStories from "./NotesRail.stories";
import type { NoteItem } from "./notesRailModel";

const ITEMS: NoteItem[] = [
  {
    id: "m1",
    kind: "marker",
    author: { id: "p_rosa", name: "Rosa Diaz", colorIndex: 2 },
    time: "12:01",
  },
  {
    id: "n1",
    kind: "note",
    author: { id: "p_maya", name: "Maya Chen" },
    text: "Keep the laugh",
    time: "12:04",
    visibility: "everyone",
  },
  {
    id: "n2",
    kind: "note",
    author: { id: "p_rosa", name: "Rosa Diaz" },
    text: "Jon's level is low",
    time: "12:06",
    visibility: "hosts",
  },
  {
    id: "n3",
    kind: "note",
    author: { id: "p_maya", name: "Maya Chen" },
    text: "Cold open first",
    time: null,
    visibility: "everyone",
  },
];

function setup(over: Partial<NotesRailProps> = {}) {
  const props: NotesRailProps = {
    items: ITEMS,
    viewer: "host",
    selfId: "p_maya",
    draft: "",
    onDraftChange: vi.fn(),
    draftTime: "12:08",
    onClearTime: vi.fn(),
    everyone: false,
    onEveryoneChange: vi.fn(),
    onSend: vi.fn(),
    ...over,
  };
  const utils = render(<NotesRail {...props} />);
  return { ...utils, props };
}

const field = () => screen.getByRole("textbox", { name: "Add a comment" });
const send = () => screen.getByRole("button", { name: "Post" });

describe("NotesRail", () => {
  it("is a labelled Comments landmark", () => {
    setup();
    expect(
      screen.getByRole("region", { name: "Comments" }),
    ).toBeInTheDocument();
  });

  it("lists markers and notes chronologically as rows, with no live region", () => {
    setup();
    const list = screen.getByRole("list");
    expect(list).not.toHaveAttribute("aria-live");
    const rows = within(list).getAllByRole("listitem");
    expect(rows).toHaveLength(4);
    // The session-level note lands first.
    expect(rows[0]).toHaveTextContent("Cold open first");
    expect(rows[1]).toHaveTextContent("Marker");
    expect(rows[3]).toHaveTextContent("Jon's level is low");
  });

  it("gives a session-level note no time and reads it as one", () => {
    setup();
    expect(
      screen.getByRole("button", { name: /Cold open first.*session comment/ }),
    ).toBeInTheDocument();
  });

  it("marks a hosts-only note as restricted in its row name", () => {
    setup();
    expect(
      screen.getByRole("button", {
        name: /Jon's level is low.*Host and producers only/,
      }),
    ).toBeInTheDocument();
  });

  it("gives the full note text as the row button's title, not an inner span", () => {
    setup();
    const row = screen.getByRole("button", { name: /Keep the laugh/ });
    expectTip(row, "Keep the laugh");
    expect(getByTip(document.body, "Keep the laugh")).toBe(row);
  });

  it("gives a marker row no title", () => {
    setup();
    const markers = screen
      .getAllByRole("button")
      .filter((b) => /Marker/.test(b.textContent ?? ""));
    expect(markers.length).toBeGreaterThan(0);
    for (const m of markers) expect(m).not.toHaveAttribute("data-tip");
  });

  it("shows the empty line when a guest sees nothing", () => {
    setup({ items: [], viewer: "guest" });
    expect(
      screen.getByText("No comments yet. Comments pin to the recording time."),
    ).toBeVisible();
    expect(screen.queryByRole("list")).toBeNull();
  });

  it("hides a hosts-only note from a guest who did not write it", () => {
    setup({ viewer: "guest", selfId: "p_sam" });
    expect(screen.queryByText("Jon's level is low")).toBeNull();
    expect(screen.getByText("Keep the laugh")).toBeVisible();
  });

  it("shows the paused line under the list and keeps the composer", () => {
    setup({ paused: true });
    expect(
      screen.getByText("Paused. Comments land at the pause."),
    ).toBeVisible();
    expect(field()).toBeEnabled();
  });

  it("sends the trimmed text, the pinned time and the everyone choice on Enter", async () => {
    const user = userEvent.setup();
    const onSend = vi.fn();
    setup({ draft: "  Is this dead air?  ", everyone: true, onSend });
    field().focus();
    await user.keyboard("{Enter}");
    expect(onSend).toHaveBeenCalledWith({
      text: "Is this dead air?",
      time: "12:08",
      everyone: true,
    });
  });

  it("keeps Shift+Enter as a newline and does not send", async () => {
    const user = userEvent.setup();
    const onSend = vi.fn();
    setup({ draft: "a", onSend });
    field().focus();
    await user.keyboard("{Shift>}{Enter}{/Shift}");
    expect(onSend).not.toHaveBeenCalled();
  });

  it("does not send during IME composition", () => {
    const onSend = vi.fn();
    setup({ draft: "ni", onSend });
    fireEvent.keyDown(field(), { key: "Enter", isComposing: true });
    expect(onSend).not.toHaveBeenCalled();
  });

  it("does not send on keyCode 229, the IME's own keydown", () => {
    const onSend = vi.fn();
    setup({ draft: "ni", onSend });
    fireEvent.keyDown(field(), { key: "Enter", keyCode: 229 });
    expect(onSend).not.toHaveBeenCalled();
  });

  it("ignores a held Enter: auto-repeat neither sends nor adds a newline", () => {
    const onSend = vi.fn();
    setup({ draft: "a", onSend });
    const held = fireEvent.keyDown(field(), { key: "Enter", repeat: true });
    expect(onSend).not.toHaveBeenCalled();
    expect(held).toBe(false);
    fireEvent.keyDown(field(), { key: "Enter" });
    expect(onSend).toHaveBeenCalledOnce();
  });

  it("sends from the button when the draft has words", async () => {
    const user = userEvent.setup();
    const onSend = vi.fn();
    setup({ draft: "Keep it", draftTime: null, onSend });
    expectTip(send(), "Post");
    expect(send().querySelector("svg.lucide-arrow-up")).not.toBeNull();
    await user.click(send());
    expect(onSend).toHaveBeenCalledWith({
      text: "Keep it",
      time: null,
      everyone: false,
    });
  });

  it("keeps an empty send off and says why, without sending", async () => {
    const user = userEvent.setup();
    const onSend = vi.fn();
    setup({ draft: "   ", onSend });
    expect(send()).toHaveAttribute("aria-disabled", "true");
    expectTip(send(), "Write a comment to post.");
    expect(screen.getByText("Write a comment to post.")).toBeVisible();
    await user.click(send());
    field().focus();
    await user.keyboard("{Enter}");
    expect(onSend).not.toHaveBeenCalled();
  });

  it("clears the pinned time through a labelled button", async () => {
    const user = userEvent.setup();
    const onClearTime = vi.fn();
    setup({ onClearTime });
    expect(screen.getByText("12:08")).toBeVisible();
    await user.click(
      screen.getByRole("button", {
        name: "12:08, clear time to make this a session comment",
      }),
    );
    expect(onClearTime).toHaveBeenCalledOnce();
    // The chip unmounts once the time is gone, so focus lands in the field.
    expect(field()).toHaveFocus();
  });

  it("shows no time chip when the draft is a session-level note", () => {
    setup({ draftTime: null });
    expect(screen.queryByRole("button", { name: /clear time/ })).toBeNull();
  });

  it("shows the Everyone toggle only when the caller can widen a note", async () => {
    const user = userEvent.setup();
    const onEveryoneChange = vi.fn();
    const { unmount } = setup({ onEveryoneChange, everyone: false });
    const toggle = screen.getByRole("button", { name: "Everyone" });
    expect(toggle).toHaveAttribute("aria-pressed", "false");
    await user.click(toggle);
    expect(onEveryoneChange).toHaveBeenCalledWith(true);
    unmount();
    setup({ onEveryoneChange: undefined });
    expect(screen.queryByRole("button", { name: "Everyone" })).toBeNull();
  });

  it("disables the composer and names the reason when comments cannot be posted", async () => {
    const user = userEvent.setup();
    const { props } = setup({
      draft: "A real note",
      disabledReason: "Comments open when the take starts.",
    });
    expect(field()).toBeDisabled();
    expect(field()).toHaveAccessibleDescription(
      "Comments open when the take starts.",
    );
    expect(send()).toHaveAttribute("aria-disabled", "true");
    expectTip(send(), "Comments open when the take starts.");
    await user.click(send());
    expect(props.onSend).not.toHaveBeenCalled();
  });

  it.each(["", "   "])(
    "disables the composer with UNAVAILABLE_REASON for blank disabledReason %j",
    async (blank) => {
      const user = userEvent.setup();
      const { props } = setup({
        draft: "A real note",
        disabledReason: blank,
      });
      expect(field()).toBeDisabled();
      expect(field()).toHaveAccessibleDescription(UNAVAILABLE_REASON);
      expect(send()).toHaveAttribute("aria-disabled", "true");
      expectTip(send(), UNAVAILABLE_REASON);
      const note = screen.getByText(UNAVAILABLE_REASON);
      expect(send()).toHaveAttribute("aria-describedby", note.id);
      await user.click(send());
      expect(props.onSend).not.toHaveBeenCalled();
    },
  );

  it("keeps the composer label and placeholder on one field", () => {
    setup();
    expect(field()).toHaveAttribute("placeholder", "Add a comment");
  });

  describe("Guests see comments setting", () => {
    it("is hidden unless onGuestsSeeNotesChange is provided", () => {
      setup();
      expect(
        screen.queryByRole("button", { name: "Guests see comments" }),
      ).toBeNull();
    });

    it("renders toggle, toggles value, respects busy state, shows inline status error, and passes axe", async () => {
      const user = userEvent.setup();
      const onGuestsSeeNotesChange = vi.fn();
      const { container, rerender, props } = setup({
        guestsSeeNotes: false,
        onGuestsSeeNotesChange,
      });
      const toggle = () =>
        screen.getByRole("button", { name: "Guests see comments" });
      expect(toggle()).toHaveAttribute("aria-pressed", "false");
      expect(toggle()).toHaveAccessibleDescription(
        "Off: guests see their own comments and everyone’s markers.",
      );
      await expectNoA11yViolations(container);

      await user.click(toggle());
      expect(onGuestsSeeNotesChange).toHaveBeenCalledWith(true);

      rerender(
        <NotesRail
          {...props}
          guestsSeeNotes={true}
          onGuestsSeeNotesChange={onGuestsSeeNotesChange}
          guestsSeeNotesBusy={true}
        />,
      );
      expect(toggle()).toHaveAttribute("aria-pressed", "true");
      expect(toggle()).toHaveAttribute("aria-disabled", "true");
      expect(toggle()).toHaveAccessibleDescription(
        "Wait for the current action to finish.",
      );
      await user.click(toggle());
      expect(onGuestsSeeNotesChange).toHaveBeenCalledTimes(1);

      rerender(
        <NotesRail
          {...props}
          guestsSeeNotes={false}
          onGuestsSeeNotesChange={onGuestsSeeNotesChange}
          guestsSeeNotesBusy={false}
          guestsSeeNotesError="The host's room doesn't allow that action."
        />,
      );
      expect(screen.getByRole("status")).toHaveTextContent(
        "The host's room doesn't allow that action.",
      );
      await expectNoA11yViolations(container);
    });
  });

  describe("growing field", () => {
    afterEach(() => {
      vi.restoreAllMocks();
      vi.unstubAllGlobals();
    });

    const tallness = (px: number) =>
      vi
        .spyOn(HTMLTextAreaElement.prototype, "scrollHeight", "get")
        .mockReturnValue(px);

    it("sizes the field to its text, so a wrapped comment shows every line", () => {
      const tall = tallness(72);
      const { rerender, props } = setup({
        draft: "A comment long enough to wrap",
      });
      expect(field().style.height).toBe("72px");
      tall.mockReturnValue(36);
      rerender(<NotesRail {...props} draft="Short" />);
      expect(field().style.height).toBe("36px");
    });

    it("measures without a scrollbar and leaves the composer's height alone", () => {
      const seen: string[] = [];
      vi.spyOn(
        HTMLTextAreaElement.prototype,
        "scrollHeight",
        "get",
      ).mockImplementation(function (this: HTMLTextAreaElement) {
        seen.push(
          `${this.style.overflowY}|${this.parentElement?.style.minHeight ?? ""}`,
        );
        return 54;
      });
      setup({ draft: "Two lines of comment" });
      expect(seen.at(-1)).toMatch(/^hidden\|\d+px$/);
      expect(field().style.overflowY).toBe("");
      expect(field().parentElement?.style.minHeight).toBe("");
    });

    it("measures again on the next frame when the field's width changes, not when it stays", async () => {
      stubResizeObserver();
      const tall = tallness(54);
      setup({ draft: "A comment that wraps" });
      const ro = FakeResizeObserver.of(field());
      act(() =>
        ro.fire(field(), { contentRect: { width: 200 } as DOMRectReadOnly }),
      );
      await act(() => new Promise(requestAnimationFrame));
      tall.mockReturnValue(90);
      act(() =>
        ro.fire(field(), { contentRect: { width: 200 } as DOMRectReadOnly }),
      );
      await act(() => new Promise(requestAnimationFrame));
      expect(field().style.height).toBe("54px");
      act(() =>
        ro.fire(field(), { contentRect: { width: 120 } as DOMRectReadOnly }),
      );
      // Not inside the observer callback: that would be a ResizeObserver loop.
      expect(field().style.height).toBe("54px");
      await act(() => new Promise(requestAnimationFrame));
      expect(field().style.height).toBe("90px");
    });
  });

  it("caps the growing field and scrolls past the cap, with the controls on its last line", () => {
    const css = readFileSync(
      join(SRC_ROOT, "styles/partials/system-notes.css"),
      "utf8",
    );
    const rule = (name: string) =>
      css.match(new RegExp(`\\.${name}\\s*\\{([^}]*)\\}`))?.[1] ?? "";
    expect(rule("sys-notes-input")).toMatch(/max-block-size:\s*calc\(6lh/);
    expect(rule("sys-notes-input")).toMatch(/overflow-y:\s*auto/);
    expect(rule("sys-notes-field")).toMatch(/align-items:\s*flex-end/);
  });

  it("keeps the send rule in the notes stylesheet and the lock rule in the review one", () => {
    const record = readFileSync(
      join(SRC_ROOT, "styles/partials/system-notes.css"),
      "utf8",
    );
    const review = readFileSync(
      join(SRC_ROOT, "styles/partials/system-review.css"),
      "utf8",
    );
    expect(record).toMatch(/\.sys-notes-send\b/);
    expect(review).toMatch(/\.sys-queue-restricted\s*\{/);
  });
});

describe("NotesRail takes", () => {
  const base: NoteItem = {
    id: "x",
    kind: "note",
    author: { name: "Maya Chen" },
    text: "Keep the laugh",
    time: "0:00",
    visibility: "everyone",
  };

  it("shows a divider per take and names each row's take to a screen reader", () => {
    const items: NoteItem[] = [
      { ...base, id: "b", time: "0:10", take: 2 },
      { ...base, id: "a", time: "0:42", take: 1 },
    ];
    const { container } = setup({ items });
    const dividers = container.querySelectorAll(".sys-notes-take");
    expect([...dividers].map((d) => d.textContent)).toEqual([
      "Take 1",
      "Take 2",
    ]);
    expect(dividers[0]?.getAttribute("aria-hidden")).toBe("true");
    expect(screen.getAllByRole("listitem")).toHaveLength(2);
    expect(screen.getByRole("button", { name: /Take 2, 0:10$/ })).toBeTruthy();
  });

  it("keeps a focused row focused when a second take adds dividers", () => {
    const one: NoteItem = { ...base, id: "a", time: "0:42" };
    const { rerender, props } = setup({ items: [one] });
    const row = screen.getByRole("button", { name: /Keep the laugh/ });
    row.focus();
    rerender(<NotesRail {...props} items={[{ ...one, take: 1 }]} />);
    expect(document.activeElement).toBe(row);
    expect(screen.getByRole("button", { name: /Take 1, 0:42$/ })).toBe(row);
  });

  it("guard: shows no divider when no row names a take", () => {
    const { container } = setup();
    expect(container.querySelector(".sys-notes-take")).toBeNull();
  });
});

setProjectAnnotations(preview);

const mounted: HTMLElement[] = [];
afterEach(() => {
  for (const el of mounted.splice(0)) el.remove();
});

async function show(story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  mounted.push(canvasElement);
  await story.run({ canvasElement });
  return { canvasElement, canvas: within(canvasElement) };
}

const { GuestViewerSettingOff } = composeStories(railStories);

describe("NotesRail stories", () => {
  it("keeps a guest's own hosts-only note and hides another's", async () => {
    const { canvas } = await show(GuestViewerSettingOff);
    expect(
      canvas.getByRole("button", { name: /Jon's mic drops out here/ }),
    ).toBeVisible();
    expect(canvas.getByRole("button", { name: /Marker/ })).toBeVisible();
    expect(canvas.queryByText(/Jon's level is low/)).toBeNull();
  });
});
