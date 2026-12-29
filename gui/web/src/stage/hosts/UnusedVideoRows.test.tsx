import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { UnusedGroup } from "../../record";
import { expectNoA11yViolations } from "../../test/a11y";
import { UnusedVideoRow } from "./UnusedVideoRows";

const group = (over: Partial<UnusedGroup> = {}): UnusedGroup => ({
  kind: "not_added",
  time: "12:04",
  sizeBytes: 900_000_000,
  segments: [{ take_index: 0, segment_index: 0 }],
  line: "12:04 of camera video is saved on this computer but isn't on the timeline.",
  ...over,
});

function mount(over: Partial<UnusedGroup> = {}) {
  const actions = { onAdd: vi.fn(), onDelete: vi.fn(), onShow: vi.fn() };
  const view = render(
    <section tabIndex={-1} aria-label="Session 1">
      <UnusedVideoRow
        name="Ava"
        group={group(over)}
        busy={false}
        {...actions}
      />
    </section>,
  );
  return { ...actions, ...view };
}

const add = () =>
  screen.queryByRole("button", {
    name: "Add to timeline: 12:04 of Ava's camera video",
  });
const del = () =>
  screen.getByRole("button", { name: "Delete 12:04 of Ava's camera video" });

describe("UnusedVideoRow", () => {
  it("adds and shows the group's segments", async () => {
    const { onAdd, onShow, container } = mount();
    await expectNoA11yViolations(container);
    await userEvent.click(add() as HTMLElement);
    expect(onAdd).toHaveBeenCalledWith(group().segments);
    await userEvent.click(
      screen.getByRole("button", {
        name: "Show in folder: 12:04 of Ava's camera video",
      }),
    );
    expect(onShow).toHaveBeenCalledWith(group().segments);
  });

  it("deletes only after saying what and that it can't be undone", async () => {
    const { onDelete, container } = mount();
    await userEvent.click(del());
    expect(onDelete).not.toHaveBeenCalled();
    expect(
      screen.getByText(
        "Delete 12:04 of Ava's camera video (900 MB)? This may be the only copy. It can't be undone.",
      ),
    ).toBeInTheDocument();
    await expectNoA11yViolations(container);
    await userEvent.click(screen.getByRole("button", { name: "Keep video" }));
    expect(del()).toHaveFocus();
    await userEvent.click(del());
    await userEvent.click(screen.getByRole("button", { name: "Delete video" }));
    expect(onDelete).toHaveBeenCalledWith(group().segments);
  });

  it.each(["discarded", "damaged", "unreadable"] as const)(
    "offers no Add for %s video",
    (kind) => {
      mount({ kind });
      expect(add()).not.toBeInTheDocument();
      expect(del()).toBeInTheDocument();
    },
  );

  it("keeps focus on the row when an action leaves it in place", async () => {
    mount();
    await userEvent.click(add() as HTMLElement);
    expect(document.activeElement).toBe(add());
    await userEvent.click(del());
    await userEvent.click(screen.getByRole("button", { name: "Delete video" }));
    expect(document.activeElement).toBe(del());
  });

  const card = (row: boolean, ours: boolean) => (
    <div data-stage-host>
      <h2 id="record-room">Recording room</h2>
      {ours ? (
        <div className="stage-host-record-empty">
          <section tabIndex={-1} aria-label="Session 1">
            {row ? (
              <UnusedVideoRow
                name="Ava"
                group={group()}
                busy={false}
                onDelete={vi.fn()}
              />
            ) : null}
          </section>
        </div>
      ) : null}
    </div>
  );

  it("moves focus to the card when its row leaves", async () => {
    const view = render(card(true, true));
    del().focus();
    view.rerender(card(false, true));
    await Promise.resolve();
    expect(document.activeElement).toBe(screen.getByRole("region"));
  });

  it("moves focus past the card when the card leaves too", async () => {
    const view = render(card(true, true));
    del().focus();
    view.rerender(card(false, false));
    await Promise.resolve();
    expect(document.activeElement).toBe(screen.getByRole("heading"));
  });
});
