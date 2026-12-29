import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import preview from "../../../.storybook/preview";
import { stubViewportShell } from "../../test/viewportShell";
import * as stories from "./GuestReview.stories";

setProjectAnnotations(preview);

async function show(story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  canvasElement.dataset.storyCanvas = "";
  await story.run({ canvasElement });
  return canvasElement;
}

afterEach(() => {
  for (const canvas of document.querySelectorAll("[data-story-canvas]"))
    canvas.remove();
});

const S = composeStories({
  ...stories,
  Conflict: { ...stories.Conflict, play: undefined },
});

/** The red "Couldn't reach the server" line and the beige "Needs attention" bar are gone. */
function expectNoBanner(canvas: HTMLElement) {
  expect(canvas.querySelector('[class*="banner"]')).toBeNull();
  expect(within(canvas).queryByRole("alert")).toBeNull();
  expect(within(canvas).queryByText(/reach the server/i)).toBeNull();
}

const commentButton = () =>
  screen.findByRole("button", { name: /^Comment at/ });
const commentsRow = () =>
  screen.findByRole("button", { name: /^Show\b.*\bcomments?/ });
const commentField = () => screen.findByRole("textbox", { name: "Comment" });
const nameFieldNow = () => screen.queryByRole("textbox", { name: "Your name" });
const review = () => screen.findByRole("main", { name: "Review" });
const overview = () =>
  screen.findByRole("slider", { name: "Episode overview" });
const play = () => screen.getByRole("button", { name: "Play" });

describe("guest review queue", () => {
  it("says an offline edit waits, with no banner", async () => {
    const canvas = await show(S.Offline);
    expect(screen.getByText("1 waiting")).toBeInTheDocument();
    expectNoBanner(canvas);
  });

  it("counts queued edits and clocks each unsent comment", async () => {
    const canvas = await show(S.OfflineQueued);
    expect(screen.getByText("2 waiting")).toBeInTheDocument();
    expect(screen.getByText("2 edits waiting to send")).toBeInTheDocument();
    expect(
      screen.getAllByRole("img", { name: "Waiting to send" }),
    ).toHaveLength(2);
    expectNoBanner(canvas);
  });

  it("offers Hear, Suggest again and Drop it in Tab order on a conflict", async () => {
    const canvas = await show(S.Conflict);
    expect(
      screen.getByRole("group", { name: "Needs attention. 1 conflict" }),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Your cut at 12:04 overlaps a newer edit"),
    ).toBeInTheDocument();
    const hear = screen.getByRole("button", { name: "Hear your cut at 12:04" });
    const again = screen.getByRole("button", {
      name: "Suggest again here, your cut at 12:04",
    });
    const drop = screen.getByRole("button", {
      name: "Drop it, your cut at 12:04",
    });
    screen.getByRole("button", { name: "Dismiss all" }).focus();
    for (const button of [hear, again, drop]) {
      await userEvent.tab();
      expect(button).toHaveFocus();
    }
    expectNoBanner(canvas);
    await userEvent.click(drop);
    const actions = S.Conflict.args.queue?.attention?.suggestionActions;
    expect(actions?.onDrop).toHaveBeenCalledOnce();
    expect(actions?.onHear).not.toHaveBeenCalled();
    expect(actions?.onSuggestAgain).not.toHaveBeenCalled();
  });

  it("drops the clocks after reconnecting and keeps the conflict", async () => {
    const canvas = await show(S.Reconnected);
    expect(screen.queryByRole("img", { name: "Waiting to send" })).toBeNull();
    expect(screen.queryByText(/waiting/)).toBeNull();
    expect(
      screen.getByRole("button", { name: "Hear your cut at 12:04" }),
    ).toBeInTheDocument();
    expectNoBanner(canvas);
  });
});

describe("guest phone share", () => {
  beforeEach(() => {
    stubViewportShell("phone");
    // jsdom cannot scroll; the Listen list scrolls to its current line.
    Element.prototype.scrollIntoView = vi.fn();
  });
  afterEach(() => vi.unstubAllGlobals());

  it("gives a commenter the Listen layout with no field open", async () => {
    await show(S.CommenterPhone);
    expect(await review()).toBeVisible();
    expect(await commentButton()).toBeVisible();
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(await overview()).toBeVisible();
    expect(await commentsRow()).toBeVisible();
    expect(play()).toBeVisible();
  });

  it("focuses the comment field, asks no known name and returns focus on Close", async () => {
    await show(S.CommenterPhoneComposing);
    expect(await commentField()).toHaveFocus();
    expect(nameFieldNow()).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Close" }));
    await waitFor(() =>
      expect(screen.queryByRole("textbox", { name: "Comment" })).toBeNull(),
    );
    expect(await commentButton()).toHaveFocus();
  });

  it("asks an unnamed commenter for a name with the comment field focused", async () => {
    await show(S.CommenterFirstComment);
    expect(
      await screen.findByRole("textbox", { name: "Your name" }),
    ).toBeVisible();
    expect(await commentField()).toHaveFocus();
  });

  it("opens the comments in a sheet", async () => {
    await show(S.CommenterPhoneComments);
    const sheet = await screen.findByRole("dialog", { name: "Comments" });
    expect(sheet).toBeVisible();
    expect(
      within(sheet).getByRole("region", { name: "Review queue" }),
    ).toBeVisible();
  });

  it("keeps the scrubber and Comment in the folded dock", async () => {
    await show(S.CommenterPhoneFolded);
    expect(await overview()).toBeVisible();
    expect(await commentButton()).toBeVisible();
  });

  it("gives a viewer a read-only player with Chapters", async () => {
    await show(S.ViewerPhone);
    expect(await overview()).toBeVisible();
    expect(await screen.findByText("Read only")).toBeVisible();
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(screen.queryByRole("button", { name: /^Comment at/ })).toBeNull();
    expect(play()).toBeVisible();
    expect(screen.getByRole("button", { name: "Chapters" })).toBeVisible();
  });

  it("lists the chapters for a link with no words, with no Chapters button", async () => {
    await show(S.ViewerPhoneChapters);
    expect(await screen.findByRole("list", { name: "Chapters" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Chapters" })).toBeNull();
    expect(play()).toBeVisible();
  });

  it("gives an editor the player and a focused comment field", async () => {
    await show(S.EditorPhone);
    expect(await screen.findByRole("group", { name: "Player" })).toBeVisible();
    expect(await commentField()).toHaveFocus();
  });

  it("tells a first visit what the role can do until dismissed", async () => {
    await show(S.FirstVisitRoleHint);
    expect(await screen.findByRole("note")).toHaveTextContent(
      "You can comment and suggest cuts. The host decides.",
    );
    expect(
      screen.getByRole("img", { name: "Commenter: can comment" }),
    ).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Dismiss hint" }));
    expect(screen.queryByRole("note")).toBeNull();
  });
});
