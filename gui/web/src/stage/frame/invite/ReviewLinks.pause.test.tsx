import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { shareOptionsFixture } from "../../../stages/deliver/shareFixture";
import { expectNoA11yViolations } from "../../../test/a11y";
import { hostShareRow } from "../../../test/fixtures";
import { ASSISTANT_LINK_MARK } from "./inviteLogic";
import { ReviewLinks } from "./ReviewLinks";

describe("ReviewLinks pause sharing", () => {
  it("shows Pause sharing / Resume sharing for unpinned live links and hides it on pinned/listen links", async () => {
    const onPause = vi.fn();
    const unpinnedLive = hostShareRow({
      token: "live-commenter-tok",
      url: "http://127.0.0.1:8765/r/live-commenter-tok",
      docs_role: "commenter",
      follow_latest: true,
      paused: false,
      review_version_label: "Share mix",
    });
    const unpinnedPaused = hostShareRow({
      token: "paused-viewer-tok",
      url: "http://127.0.0.1:8765/r/paused-viewer-tok",
      docs_role: "viewer",
      follow_latest: true,
      paused: true,
      review_version_label: "Share mix",
    });
    const pinnedRow = hostShareRow({
      token: "pinned-viewer-tok",
      url: "http://127.0.0.1:8765/r/pinned-viewer-tok",
      docs_role: "viewer",
      follow_latest: false,
      review_version_label: "Rough cut",
    });

    const { container } = render(
      <>
        <h2 id="rev-heading">Review links</h2>
        <ReviewLinks
          labelledBy="rev-heading"
          options={shareOptionsFixture({
            rows: [unpinnedLive, unpinnedPaused, pinnedRow],
            onPause,
          })}
          onStop={vi.fn()}
        />
      </>,
    );

    expect(
      screen.getByText(/Updates paused · Follows latest: Share mix/),
    ).toBeInTheDocument();

    await expectNoA11yViolations(container);

    const moreButtons = screen.getAllByRole("button", { name: /^More for / });
    await userEvent.click(moreButtons[0]!);
    const pauseItem = screen.getByRole("menuitemradio", {
      name: "Pause sharing",
    });
    expect(pauseItem).toHaveAttribute("aria-checked", "false");
    await userEvent.click(pauseItem);
    expect(onPause).toHaveBeenCalledWith("live-commenter-tok", true);

    await userEvent.click(moreButtons[1]!);
    const resumeItem = screen.getByRole("menuitemradio", {
      name: "Resume sharing",
    });
    expect(resumeItem).toHaveAttribute("aria-checked", "true");
    await userEvent.click(resumeItem);
    expect(onPause).toHaveBeenCalledWith("paused-viewer-tok", false);

    await userEvent.click(moreButtons[2]!);
    expect(
      screen.queryByRole("menuitemradio", {
        name: /Pause sharing|Resume sharing/,
      }),
    ).toBeNull();
  });
});

describe("ReviewLinks made by an assistant", () => {
  it("says which link carries the assistant's limits", () => {
    render(
      <ReviewLinks
        labelledBy="rev-heading"
        options={shareOptionsFixture({
          rows: [
            hostShareRow({ token: "mine", docs_role: "editor" }),
            hostShareRow({
              token: "theirs",
              docs_role: "commenter",
              minted_by: "agent:agent",
            }),
          ],
        })}
        onStop={vi.fn()}
      />,
    );

    const marks = screen.getAllByText(ASSISTANT_LINK_MARK);
    expect(marks).toHaveLength(1);
    // Its own line: the note after it truncates, and the mark must not.
    expect(marks[0]).not.toHaveClass("sys-link-note");
  });
});
