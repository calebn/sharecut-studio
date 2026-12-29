import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { expectNoA11yViolations } from "../test/a11y";
import { first } from "../test/at";
import {
  InspectorSeekFooterView,
  type InspectorSeekFooterViewProps,
} from "./InspectorSeekFooterView";

describe("InspectorSeekFooterView", () => {
  it("renders seek and play actions and calls back", async () => {
    const onSeek = vi.fn();
    const onPlay = vi.fn();
    const { container } = render(
      <InspectorSeekFooterView onSeek={onSeek} onPlay={onPlay} />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Seek" }));
    expect(onSeek).toHaveBeenCalledOnce();
    fireEvent.click(screen.getByRole("button", { name: "Play around" }));
    expect(onPlay).toHaveBeenCalledOnce();
    await expectNoA11yViolations(container);
  });

  it("shows a pulse and the seconds elapsed while play is preparing", async () => {
    const { container } = render(
      <InspectorSeekFooterView
        onSeek={vi.fn()}
        onPlay={vi.fn()}
        playBusySec={7}
        playDisabledReason="Preparing full mix preview"
      />,
    );
    const play = screen.getByRole("button", {
      name: "Preparing this preview… 7s",
    });
    expect(play).toHaveAttribute("aria-busy", "true");
    expect(container.querySelector(".pipeline-pulse")).not.toBeNull();
    await expectNoA11yViolations(container);
  });

  it("hides play when showPlay is false and uses custom labels", () => {
    render(
      <InspectorSeekFooterView
        onSeek={vi.fn()}
        onPlay={vi.fn()}
        showPlay={false}
        seekLabel="Seek to start"
      />,
    );
    expect(
      screen.getByRole("button", { name: "Seek to start" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Play around" })).toBeNull();
  });

  it("renders preview modes and reports changes", async () => {
    const onMode = vi.fn();
    const { container } = render(
      <InspectorSeekFooterView
        onSeek={vi.fn()}
        onPlay={vi.fn()}
        previewMode="suggested"
        onPreviewModeChange={onMode}
      />,
    );
    const previewGroup = screen.getByRole("group", { name: "Preview mode" });
    expect(previewGroup.classList.contains("ui-segmented")).toBe(true);
    expect(screen.getByRole("button", { name: "Suggested" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    fireEvent.click(screen.getByRole("button", { name: "A/B" }));
    expect(onMode).toHaveBeenCalledWith("ab");
    await expectNoA11yViolations(container);
  });

  it("blocks Suggested and A/B with a described reason", () => {
    const reason = "A split does not change the mix until you delete a side.";
    render(
      <InspectorSeekFooterView
        onSeek={vi.fn()}
        onPlay={vi.fn()}
        previewMode="current"
        onPreviewModeChange={vi.fn()}
        suggestDisabledReason={reason}
      />,
    );
    const suggested = screen.getByRole("button", { name: "Suggested" });
    const ab = screen.getByRole("button", { name: "A/B" });
    expect(suggested).toHaveAttribute("aria-disabled", "true");
    expect(ab).toHaveAttribute("aria-disabled", "true");
    expect(suggested).not.toBeDisabled();
    expect(ab).not.toBeDisabled();
    expect(suggested).toHaveAccessibleDescription(reason);
    expect(ab).toHaveAccessibleDescription(reason);
    expect(suggested).not.toHaveAttribute("data-tip");
    expect(ab).not.toHaveAttribute("data-tip");
    expect(screen.getByRole("button", { name: "Current" })).not.toHaveAttribute(
      "aria-disabled",
    );
    const note = screen.getByText(reason, { selector: "p" });
    expect(note).toBeVisible();
    expect(suggested).toHaveAttribute("aria-describedby", note.id);
    expect(ab).toHaveAttribute("aria-describedby", note.id);
    expect(screen.getByRole("button", { name: "Current" })).not.toHaveAttribute(
      "aria-describedby",
    );
  });

  it("shows no mode note when Suggested and A/B are available", () => {
    const { container } = render(
      <InspectorSeekFooterView
        onSeek={vi.fn()}
        onPlay={vi.fn()}
        previewMode="current"
        onPreviewModeChange={vi.fn()}
        suggestDisabledReason={null}
      />,
    );
    expect(container.querySelector("p")).toBeNull();
    expect(screen.getByRole("button", { name: "A/B" })).toBeEnabled();
  });

  it.each([
    ["an empty", ""],
    ["a whitespace-only", "   "],
  ])("leaves both modes enabled with no note for %s reason", (_name, blank) => {
    const { container } = render(
      <InspectorSeekFooterView
        onSeek={vi.fn()}
        onPlay={vi.fn()}
        previewMode="current"
        onPreviewModeChange={vi.fn()}
        suggestDisabledReason={blank}
      />,
    );
    expect(screen.getByRole("button", { name: "Suggested" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "A/B" })).toBeEnabled();
    expect(container.querySelector("p")).toBeNull();
  });

  it("keeps a blocked mode focusable and ignores click, Enter and Space", async () => {
    const onMode = vi.fn();
    const reason = "A split does not change the mix until you delete a side.";
    const { container } = render(
      <InspectorSeekFooterView
        onSeek={vi.fn()}
        onPlay={vi.fn()}
        previewMode="current"
        onPreviewModeChange={onMode}
        suggestDisabledReason={reason}
      />,
    );
    const suggested = screen.getByRole("button", { name: "Suggested" });
    suggested.focus();
    expect(suggested).toHaveFocus();
    await userEvent.keyboard("{Enter}");
    await userEvent.keyboard(" ");
    await userEvent.click(suggested);
    expect(onMode).not.toHaveBeenCalled();
    expect(screen.getByText(reason)).toBeVisible();
    await expectNoA11yViolations(container);
  });

  it("shows one note when the modes reason differs only by padding", () => {
    render(
      <InspectorSeekFooterView
        onSeek={vi.fn()}
        onPlay={vi.fn()}
        previewMode="current"
        onPreviewModeChange={vi.fn()}
        playDisabledReason="Guests hear the full mix."
        suggestDisabledReason="  Guests hear the full mix.  "
      />,
    );
    expect(
      screen.getAllByText("Guests hear the full mix.", { selector: "p" }),
    ).toHaveLength(1);
  });

  it("gives the modes their own note while play is preparing", () => {
    const reason = "Guests hear the full mix.";
    render(
      <InspectorSeekFooterView
        onSeek={vi.fn()}
        onPlay={vi.fn()}
        previewMode="current"
        onPreviewModeChange={vi.fn()}
        playBusySec={2}
        playDisabledReason={reason}
        suggestDisabledReason={reason}
      />,
    );
    const note = screen.getByText(reason, { selector: "p" });
    expect(screen.getByRole("button", { name: "A/B" })).toHaveAttribute(
      "aria-describedby",
      note.id,
    );
  });

  it("shows one note when play and the modes give the same reason", () => {
    const reason = "Guests hear the full mix.";
    render(
      <InspectorSeekFooterView
        onSeek={vi.fn()}
        onPlay={vi.fn()}
        previewMode="current"
        onPreviewModeChange={vi.fn()}
        playDisabledReason={reason}
        suggestDisabledReason={reason}
      />,
    );
    const notes = screen.getAllByText(reason, { selector: "p" });
    expect(notes).toHaveLength(1);
    expect(screen.getByRole("button", { name: "A/B" })).toHaveAttribute(
      "aria-describedby",
      first(notes).id,
    );
    expect(screen.getByRole("button", { name: "Play around" })).toHaveAttribute(
      "aria-describedby",
      first(notes).id,
    );
  });

  it("keeps an unavailable play focusable and says why, on touch and by key", async () => {
    const reason = "Guests hear the full mix. Ask the host for editor access.";
    const onPlay = vi.fn();
    const { container } = render(
      <InspectorSeekFooterView
        onSeek={vi.fn()}
        onPlay={onPlay}
        playLabel="Preview effects at track start"
        playDisabledReason={reason}
      />,
    );
    const play = screen.getByRole("button", {
      name: "Preview effects at track start",
    });
    expect(play).toBeGated();
    expect(play).not.toHaveAttribute("data-tip");
    expect(play).toHaveAccessibleDescription(reason);
    expect(screen.getByText(reason)).toBeVisible();
    play.focus();
    expect(play).toHaveFocus();
    fireEvent.click(play);
    expect(onPlay).not.toHaveBeenCalled();
    await expectNoA11yViolations(container);
  });

  it("refuses a second press and shows no note before the seconds appear", () => {
    const onPlay = vi.fn();
    render(
      <InspectorSeekFooterView
        onSeek={vi.fn()}
        onPlay={onPlay}
        playPreparing
      />,
    );
    const play = screen.getByRole("button", { name: "Play around" });
    expect(play).toHaveAttribute("aria-busy", "true");
    expect(play).toHaveAttribute("aria-disabled", "true");
    fireEvent.click(play);
    expect(onPlay).not.toHaveBeenCalled();
    expect(document.querySelector(".export-dialog-note")).toBeNull();
  });

  it("shows no note while play is preparing, even with a reason, and refuses a press", () => {
    const onPlay = vi.fn();
    render(
      <InspectorSeekFooterView
        onSeek={vi.fn()}
        onPlay={onPlay}
        playBusySec={3}
        playDisabledReason="Guests hear the full mix."
      />,
    );
    const play = screen.getByRole("button", {
      name: "Preparing this preview… 3s",
    });
    expect(play).toHaveAttribute("aria-disabled", "true");
    expect(play).not.toHaveAttribute("aria-describedby");
    fireEvent.click(play);
    expect(onPlay).not.toHaveBeenCalled();
    expect(screen.queryByText("Guests hear the full mix.")).toBeNull();
  });

  it("plays again once the reason is removed", () => {
    const onPlay = vi.fn();
    const { rerender } = render(
      <InspectorSeekFooterView
        onSeek={vi.fn()}
        onPlay={onPlay}
        playDisabledReason="Guests hear the full mix."
      />,
    );
    const play = screen.getByRole("button", { name: "Play around" });
    fireEvent.click(play);
    expect(onPlay).not.toHaveBeenCalled();
    rerender(<InspectorSeekFooterView onSeek={vi.fn()} onPlay={onPlay} />);
    expect(play).not.toHaveAttribute("aria-disabled");
    expect(screen.queryByText("Guests hear the full mix.")).toBeNull();
    fireEvent.click(play);
    expect(onPlay).toHaveBeenCalledOnce();
  });

  it("gives each disabled preview mode its reason", async () => {
    const reason = "A split does not change the mix until you delete a side.";
    const props: InspectorSeekFooterViewProps = {
      onSeek: vi.fn(),
      onPlay: vi.fn(),
      previewMode: "current",
      onPreviewModeChange: vi.fn(),
      suggestDisabledReason: reason,
    };
    const { container } = render(
      <>
        <InspectorSeekFooterView {...props} />
        <InspectorSeekFooterView {...props} />
      </>,
    );
    const suggested = screen.getAllByRole("button", { name: "Suggested" });
    expect(suggested[0]).toHaveAccessibleDescription(reason);
    expect(suggested[1]).toHaveAccessibleDescription(reason);
    await expectNoA11yViolations(container);
  });

  it("omits the reason and preview group without onPreviewModeChange", () => {
    render(
      <InspectorSeekFooterView
        onSeek={vi.fn()}
        onPlay={vi.fn()}
        suggestDisabledReason="A split does not change the mix until you delete a side."
      />,
    );
    expect(screen.queryByRole("group")).toBeNull();
    expect(
      screen.queryByText(
        "A split does not change the mix until you delete a side.",
      ),
    ).toBeNull();
  });

  it("renders seek and play as buttons with icons", () => {
    const props: InspectorSeekFooterViewProps = {
      onSeek: vi.fn(),
      onPlay: vi.fn(),
    };
    render(<InspectorSeekFooterView {...props} />);
    for (const name of ["Seek", "Play around"]) {
      const button = screen.getByRole("button", { name });
      expect(button).not.toHaveClass("linkish");
      expect(button).toHaveClass("modifier-action");
      expect(
        button.querySelector("svg.ui-icon[aria-hidden='true']"),
      ).not.toBeNull();
    }
  });

  it("makes Play unavailable with a described reason but leaves Seek enabled", () => {
    render(
      <InspectorSeekFooterView
        onSeek={vi.fn()}
        onPlay={vi.fn()}
        playDisabledReason="Guests listen in Mix"
      />,
    );
    const play = screen.getByRole("button", { name: "Play around" });
    expect(play).toHaveAttribute("aria-disabled", "true");
    expect(play).toHaveAccessibleDescription("Guests listen in Mix");
    expect(screen.getByRole("button", { name: "Seek" })).not.toBeDisabled();
  });
});

it("tabs through blocked preview modes, which ignore presses while Current reports", async () => {
  const onMode = vi.fn();
  const reason = "A split does not change the mix until you delete a side.";
  render(
    <InspectorSeekFooterView
      onSeek={vi.fn()}
      onPlay={vi.fn()}
      previewMode="current"
      onPreviewModeChange={onMode}
      suggestDisabledReason={reason}
    />,
  );
  const current = screen.getByRole("button", { name: "Current" });
  current.focus();
  for (const name of ["Suggested", "A/B"]) {
    const mode = screen.getByRole("button", { name });
    await userEvent.tab();
    expect(mode).toHaveFocus();
    await userEvent.keyboard("{Enter}");
    await userEvent.keyboard("[Space]");
    await userEvent.click(mode);
    expect(onMode).not.toHaveBeenCalled();
  }
  expect(current).toHaveAttribute("aria-pressed", "true");
  await userEvent.click(current);
  expect(onMode).toHaveBeenCalledExactlyOnceWith("current");
});
