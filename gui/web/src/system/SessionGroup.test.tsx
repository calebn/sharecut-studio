import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { expectTip } from "../test/expectTip";
import { SessionGroup, type SessionGroupProps } from "./SessionGroup";

function Group(props: Partial<SessionGroupProps>) {
  return (
    <SessionGroup
      title="Session 1"
      people={3}
      takes={2}
      duration="14:20"
      target="start"
      status="idle"
      handoff={{ stage: "edit", label: "Open in Edit", onActivate: vi.fn() }}
      {...props}
    >
      {props.children === undefined ? <p>Takes here</p> : props.children}
    </SessionGroup>
  );
}

describe("SessionGroup", () => {
  it("says New audio waiting while audio is not processed yet", () => {
    render(<Group status="new" />);
    expect(screen.getByText("New audio waiting")).toBeVisible();
    expect(screen.getByRole("region")).toHaveAttribute("data-status", "new");
    expect(screen.queryByRole("progressbar")).toBeNull();
  });

  it("has a heading, the stats and the target in its header", () => {
    render(<Group />);
    expect(
      screen.getByRole("heading", { level: 3, name: "Session 1" }),
    ).toBeVisible();
    expect(screen.getByText("3 people · 2 takes · 14:20")).toBeVisible();
    expect(
      screen.getByRole("button", {
        name: "Where this session goes: Starts the episode",
      }),
    ).toBeVisible();
    expect(screen.getByText("Takes here")).toBeVisible();
  });

  it("uses the singular", () => {
    render(<Group people={1} takes={1} />);
    expect(screen.getByText("1 person · 1 take · 14:20")).toBeVisible();
  });

  it("is a progressbar with a value and text while it runs", () => {
    render(<Group status="running" progress={0.4} />);
    const bar = screen.getByRole("progressbar");
    expect(bar).toHaveAttribute("aria-valuenow", "40");
    expect(bar).toHaveAttribute("aria-valuemin", "0");
    expect(bar).toHaveAttribute("aria-valuemax", "100");
    expect(bar).toHaveAttribute("aria-valuetext", "Transcribing, 40%");
    expect(screen.getByText("Transcribing, 40%")).toBeVisible();
  });

  it.each([
    ["idle", "Not started"],
    ["done", "Transcribed"],
    ["failed", "Transcription failed"],
  ] as const)("says %s in words and has no progressbar", (status, text) => {
    render(<Group status={status} />);
    expect(screen.getByText(text)).toBeVisible();
    expect(screen.queryByRole("progressbar")).toBeNull();
  });

  it("says when empty", () => {
    render(
      <Group takes={0} people={0}>
        {null}
      </Group>,
    );
    expect(screen.getByText("No takes yet. Add audio to start.")).toBeVisible();
  });

  it("hands off secondary until done, then primary", () => {
    const { rerender } = render(<Group status="running" progress={0.2} />);
    const button = () => screen.getByRole("button", { name: "Open in Edit" });
    expect(button()).not.toHaveClass("primary");
    rerender(<Group status="done" />);
    expect(button()).toHaveClass("primary");
    expect(document.querySelectorAll(".primary")).toHaveLength(1);
  });

  it("keeps the hand-off in the group's footer and gives the reason when blocked", async () => {
    const onActivate = vi.fn();
    render(
      <Group
        status="failed"
        handoff={{
          stage: "edit",
          label: "Open in Edit",
          onActivate,
          disabledReason: "Fix the failed take first.",
        }}
      />,
    );
    const button = screen.getByRole("button", { name: "Open in Edit" });
    expect(screen.getByText("Fix the failed take first.")).toBeVisible();
    expect(button).toHaveAttribute("aria-disabled", "true");
    await userEvent.click(button);
    expect(onActivate).not.toHaveBeenCalled();
    expect(button.closest("footer")).not.toBeNull();
    expect(screen.getByRole("region", { name: "Session 1" })).toContainElement(
      button,
    );
  });

  it("renders no footer or hand-off when the stage owns it", () => {
    render(<Group handoff={undefined} />);
    expect(screen.queryByRole("button", { name: "Open in Edit" })).toBeNull();
    expect(document.querySelector("footer")).toBeNull();
    expect(screen.getByText("Takes here")).toBeVisible();
  });

  it("says Transcribing with no percent and no value when it has no figure", () => {
    render(<Group status="running" progress={undefined} />);
    const bar = screen.getByRole("progressbar");
    expect(bar).not.toHaveAttribute("aria-valuenow");
    expect(bar).toHaveAttribute("aria-valuetext", "Transcribing");
    expect(screen.getByText("Transcribing")).toBeVisible();
    expect(screen.queryByText(/%/)).toBeNull();
  });

  it("draws the empty ring, not a fake arc, when it has no figure", () => {
    const ring = (props: Partial<SessionGroupProps>) => {
      const { container, unmount } = render(<Group {...props} />);
      const html = container.querySelector(".sys-group-status svg")?.innerHTML;
      unmount();
      return html;
    };
    expect(ring({ status: "running", progress: undefined })).toBe(
      ring({ status: "running", progress: 0 }),
    );
  });

  it.each([
    [-0.2, "0", "Transcribing, 0%"],
    [1.4, "100", "Transcribing, 100%"],
    [Number.NaN, "0", "Transcribing, 0%"],
  ])("holds progress %s to 0..100", (progress, now, text) => {
    render(<Group status="running" progress={progress} />);
    const bar = screen.getByRole("progressbar");
    expect(bar).toHaveAttribute("aria-valuenow", now);
    expect(bar).toHaveAttribute("aria-valuetext", text);
  });

  it("hides the ring and the target chip when they are omitted", () => {
    render(<Group status={undefined} target={undefined} />);
    expect(screen.queryByText("Not started")).toBeNull();
    expect(
      screen.queryByRole("button", { name: /Where this session goes/ }),
    ).toBeNull();
    expect(screen.getByRole("region")).not.toHaveAttribute("data-status");
    expect(
      screen.getByRole("region").querySelector(".sys-group-status"),
    ).toBeNull();
    expect(screen.getByText("3 people · 2 takes · 14:20")).toBeVisible();
  });

  it("titles with an h3 by default and an h2 when asked", () => {
    const { rerender } = render(<Group />);
    expect(
      screen.getByRole("heading", { level: 3, name: "Session 1" }),
    ).toBeInTheDocument();
    rerender(<Group headingLevel={2} />);
    expect(
      screen.getByRole("heading", { level: 2, name: "Session 1" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("heading", { level: 3 })).toBeNull();
  });

  it("takes the hand-off variant over the status", () => {
    const { rerender } = render(
      <Group status="idle" handoffVariant="primary" />,
    );
    const button = () => screen.getByRole("button", { name: "Open in Edit" });
    expect(button()).toHaveClass("primary");
    rerender(<Group status="done" handoffVariant="secondary" />);
    expect(button()).not.toHaveClass("primary");
  });

  describe("renaming", () => {
    it("has no Rename without a handler", () => {
      render(<Group />);
      expect(
        screen.queryByRole("button", { name: "Rename session" }),
      ).toBeNull();
    });

    it("opens a focused field with the name and its limit; Enter saves and returns focus", async () => {
      const onRename = vi.fn();
      render(<Group onRename={onRename} name="Cold open" nameMaxLength={80} />);
      await userEvent.click(
        screen.getByRole("button", { name: "Rename session" }),
      );
      const field = screen.getByRole("textbox", { name: "Session name" });
      expect(field).toHaveFocus();
      expect(field).toHaveValue("Cold open");
      expect(field).toHaveAttribute("maxlength", "80");
      await userEvent.clear(field);
      await userEvent.type(field, "Interview{Enter}");
      expect(onRename).toHaveBeenCalledExactlyOnceWith("Interview");
      expect(
        screen.getByRole("button", { name: "Rename session" }),
      ).toHaveFocus();
    });

    it("Escape cancels without saving", async () => {
      const onRename = vi.fn();
      render(<Group onRename={onRename} />);
      await userEvent.click(
        screen.getByRole("button", { name: "Rename session" }),
      );
      await userEvent.type(
        screen.getByRole("textbox", { name: "Session name" }),
        "Draft{Escape}",
      );
      expect(onRename).not.toHaveBeenCalled();
      expect(screen.queryByRole("textbox")).toBeNull();
    });

    it("is shut with a reason", () => {
      render(<Group onRename={vi.fn()} renameDisabledReason="Busy" />);
      const rename = screen.getByRole("button", { name: "Rename session" });
      expect(rename).toBeDisabled();
      expectTip(rename, "Busy");
    });

    function Busy({ onRename }: { onRename: (name: string) => void }) {
      const [busy, setBusy] = useState(false);
      return (
        <>
          <Group
            onRename={(name) => {
              setBusy(true);
              onRename(name);
            }}
            renameDisabledReason={busy ? "Busy" : undefined}
          />
          <button type="button" onClick={() => setBusy(false)}>
            Finish
          </button>
          <button type="button">Elsewhere</button>
        </>
      );
    }

    async function openField() {
      await userEvent.click(
        screen.getByRole("button", { name: "Rename session" }),
      );
      return screen.getByRole("textbox", { name: "Session name" });
    }

    it("returns focus to Rename once a busy commit clears", async () => {
      render(<Busy onRename={vi.fn()} />);
      await userEvent.type(await openField(), "Interview{Enter}");
      const rename = screen.getByRole("button", { name: "Rename session" });
      expect(rename).toBeDisabled();
      expect(rename).not.toHaveFocus();
      act(() => screen.getByRole("button", { name: "Finish" }).click());
      expect(rename).toBeEnabled();
      expect(rename).toHaveFocus();
    });

    it("returns focus to Rename after Escape", async () => {
      render(<Busy onRename={vi.fn()} />);
      await userEvent.type(await openField(), "Draft{Escape}");
      expect(
        screen.getByRole("button", { name: "Rename session" }),
      ).toHaveFocus();
    });

    it("does not take focus when the user moved on during a busy commit", async () => {
      render(<Busy onRename={vi.fn()} />);
      await userEvent.type(await openField(), "Interview{Enter}");
      await userEvent.click(screen.getByRole("button", { name: "Elsewhere" }));
      act(() => screen.getByRole("button", { name: "Finish" }).click());
      expect(
        screen.getByRole("button", { name: "Rename session" }),
      ).not.toHaveFocus();
    });

    it("does not steal focus when the field loses it to another control", async () => {
      render(<Busy onRename={vi.fn()} />);
      await openField();
      await userEvent.click(screen.getByRole("button", { name: "Elsewhere" }));
      expect(screen.queryByRole("textbox")).toBeNull();
      expect(screen.getByRole("button", { name: "Elsewhere" })).toHaveFocus();
    });
  });
});
