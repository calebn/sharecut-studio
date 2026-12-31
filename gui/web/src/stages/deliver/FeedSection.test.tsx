import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useEffect, useState } from "react";
import { describe, expect, it, vi } from "vitest";
import preview from "../../../.storybook/preview";
import { useDawStore } from "../../state/dawStore";
import { expectNoA11yViolations } from "../../test/a11y";
import { first } from "../../test/at";
import { expectTip } from "../../test/expectTip";
import { getByTip } from "../../test/tipQueries";
import type { FeedView, WriteRequest } from "../../types/feedView";
import { FeedSection } from "./FeedSection";
import * as storyModule from "./FeedSection.stories";
import {
  AGENT_PIN,
  CHAPTER_ONE,
  CHAPTER_TROUBLE,
  CHECKS,
  CHOOSE_SHOW,
  DRIFTED,
  FIRST_RUN,
  PENDING,
  READY,
  STALE,
  serve,
} from "./feedFixture";
import { FeedLive } from "./feedLiveStoryHost";
import { type FeedAccess, feedAccessOf } from "./feedLogic";
import { useFocusRecovery } from "./useFocusRecovery";

function setup(
  first: FeedView = READY,
  extra: {
    request?: WriteRequest;
    state?: "ready" | "loading" | "error";
    access?: FeedAccess;
    problem?: string;
  } = {},
) {
  const onAction = vi.fn();
  const onOpenSource = vi.fn();
  const announce = vi.fn();
  useDawStore.setState({ announceStatus: announce });
  const user = userEvent.setup();
  const utils = render(
    <FeedLive
      view={first}
      {...extra}
      onAction={onAction}
      onOpenSource={onOpenSource}
    />,
  );
  return { ...utils, user, onAction, onOpenSource, announce };
}

const edit = (op: "set" | "unset", key: string, value?: string | boolean) => ({
  kind: "edit",
  edit: op === "set" ? { op, key, value } : { op, key },
});

const NEEDS_EXPORT: FeedView = {
  ...CHECKS,
  findings: [
    ...CHECKS.findings,
    {
      key: "item.enclosure.length",
      severity: "blocker",
      platform: "RSS",
      message: "The feed needs an export to measure the file.",
      fix: { kind: "command", command: "export_episode" },
    },
  ],
};

const title = () =>
  screen.getByRole("button", { name: "Nobody asked the river" });

describe("FeedSection", () => {
  it("has no a11y violations in each state", async () => {
    for (const view of [
      READY,
      PENDING,
      CHECKS,
      DRIFTED,
      FIRST_RUN,
      CHOOSE_SHOW,
      AGENT_PIN,
    ]) {
      const { container, unmount } = setup(view);
      await expectNoA11yViolations(container);
      unmount();
    }
  });

  it("Enter commits a pin and swaps the Auto mark for Edited", async () => {
    const { user, onAction } = setup();
    expect(screen.getByText("Auto")).toBeInTheDocument();
    await user.click(title());
    await user.keyboard("{End} live{Enter}");
    expect(onAction).toHaveBeenCalledExactlyOnceWith(
      edit("set", "item.title", "Nobody asked the river live"),
    );
    expect(
      screen.getByRole("button", { name: "Nobody asked the river live" }),
    ).toHaveFocus();
    expect(screen.queryByText("Auto")).toBeNull();
    expect(screen.getAllByText("Edited").length).toBeGreaterThan(0);
  });

  it("Escape cancels without an edit and returns focus", async () => {
    const { user, onAction } = setup();
    await user.click(title());
    await user.keyboard("zzz{Escape}");
    expect(onAction).not.toHaveBeenCalled();
    expect(title()).toHaveFocus();
  });

  it("Use auto hands the title back and Undo puts the typed text back", async () => {
    const { user, onAction, announce } = setup();
    await user.click(title());
    await user.keyboard("{End} live{Enter}");
    await user.click(
      screen.getByRole("button", { name: "Nobody asked the river live" }),
    );
    await user.click(screen.getByRole("button", { name: "Use auto" }));
    expect(onAction).toHaveBeenLastCalledWith(edit("unset", "item.title"));
    expect(onAction).toHaveBeenCalledTimes(2);
    expect(screen.getByText("Auto")).toBeInTheDocument();
    expect(
      screen.getByText("Your episode title is back to auto."),
    ).toBeInTheDocument();
    expect(announce).toHaveBeenCalledWith(
      "Your episode title is back to auto.",
      { toast: false },
    );
    await user.click(screen.getByRole("button", { name: "Undo" }));
    expect(onAction).toHaveBeenLastCalledWith({
      ...edit("set", "item.title", "Nobody asked the river live"),
      by: "person",
    });
    expect(
      screen.getByRole("button", { name: "Nobody asked the river live" }),
    ).toBeInTheDocument();
  });

  it("emptying a pinned value hands it back with Undo", async () => {
    const { user, onAction } = setup();
    await user.click(
      screen.getByRole("button", { name: /^Ana walks the old mill/ }),
    );
    await user.clear(
      screen.getByRole("textbox", { name: "Edit episode intro" }),
    );
    await user.keyboard("{Enter}");
    expect(onAction).toHaveBeenCalledWith(edit("unset", "item.intro"));
    expect(screen.getByText("Cleared the episode intro.")).toBeInTheDocument();
  });

  it("Done commits and closes the editor", async () => {
    const { user, onAction } = setup();
    await user.click(title());
    await user.keyboard("!");
    await user.click(screen.getByRole("button", { name: "Done" }));
    expect(onAction).toHaveBeenCalledWith(
      edit("set", "item.title", "Nobody asked the river!"),
    );
    expect(
      screen.queryByRole("textbox", { name: "Edit episode title" }),
    ).toBeNull();
  });

  it("keeps a draft while tabbing among edit actions and saves only on Done", async () => {
    const { user, onAction } = setup();
    await user.click(title());
    await user.keyboard("{End} pinned{Enter}");
    const pinned = screen.getByRole("button", {
      name: "Nobody asked the river pinned",
    });
    await user.click(pinned);
    const field = screen.getByRole("textbox", { name: "Edit episode title" });
    const reset = screen.getByRole("button", { name: "Use auto" });
    const done = screen.getByRole("button", { name: "Done" });
    await user.keyboard("{End} draft");
    await user.tab();
    expect(reset).toHaveFocus();
    await user.tab();
    expect(done).toHaveFocus();
    await user.tab({ shift: true });
    expect(reset).toHaveFocus();
    await user.tab({ shift: true });
    expect(field).toHaveFocus();
    expect(field).toHaveValue("Nobody asked the river pinned draft");
    expect(onAction).toHaveBeenCalledTimes(1);
    await user.keyboard("{Escape}");
    expect(
      screen.queryByRole("textbox", { name: "Edit episode title" }),
    ).toBeNull();
    const reopened = screen.getByRole("button", {
      name: "Nobody asked the river pinned",
    });
    expect(reopened).toHaveFocus();
    expect(onAction).toHaveBeenCalledTimes(1);
    await user.click(reopened);
    await user.keyboard("{End} draft");
    await user.tab();
    await user.tab();
    await user.keyboard("{Enter}");
    expect(onAction).toHaveBeenNthCalledWith(
      2,
      edit("set", "item.title", "Nobody asked the river pinned draft"),
    );
    expect(onAction).toHaveBeenCalledTimes(2);
    expect(
      screen.getByRole("button", {
        name: "Nobody asked the river pinned draft",
      }),
    ).toHaveFocus();
  });

  it("Use auto discards a dirty draft on keyboard activation", async () => {
    const { user, onAction } = setup();
    await user.click(title());
    await user.keyboard("{End} pinned{Enter}");
    await user.click(
      screen.getByRole("button", { name: "Nobody asked the river pinned" }),
    );
    await user.keyboard("draft");
    await user.tab();
    expect(screen.getByRole("button", { name: "Use auto" })).toHaveFocus();
    await user.keyboard(" ");
    expect(onAction.mock.calls).toEqual([
      [edit("set", "item.title", "Nobody asked the river pinned")],
      [edit("unset", "item.title")],
    ]);
    expect(title()).toHaveFocus();
  });

  it("commits on leaving the edit group without taking focus back", async () => {
    const { user, onAction } = setup();
    await user.click(title());
    await user.keyboard("{End} draft");
    await user.tab();
    expect(screen.getByRole("button", { name: "Done" })).toHaveFocus();
    await user.tab();
    expect(onAction).toHaveBeenCalledExactlyOnceWith(
      edit("set", "item.title", "Nobody asked the river draft"),
    );
    expect(
      screen.queryByRole("textbox", { name: "Edit episode title" }),
    ).toBeNull();
    expect(
      screen.getByRole("button", { name: "Nobody asked the river draft" }),
    ).not.toHaveFocus();
    expect(
      screen.getByRole("button", {
        name: "Transcript SRT · VTT. Open transcript",
      }),
    ).toHaveFocus();
    await user.click(
      screen.getByRole("button", { name: "Nobody asked the river draft" }),
    );
    await user.keyboard("{End} again");
    await user.tab({ shift: true });
    expect(
      screen.getByRole("button", { name: "More for Show notes and feed" }),
    ).toHaveFocus();
    expect(onAction).toHaveBeenCalledTimes(2);
    expect(onAction).toHaveBeenLastCalledWith(
      edit("set", "item.title", "Nobody asked the river draft again"),
    );
  });

  it("the strip button is the one fix button and it opens the value", async () => {
    const { user, onAction } = setup(PENDING);
    expect(screen.getByText("2 things left")).toBeInTheDocument();
    const buttons = screen.getAllByRole("button", { name: "Add address" });
    expect(buttons).toHaveLength(1);
    expect(
      screen.queryAllByRole("button", { name: "Export episode" }),
    ).toHaveLength(0);
    await user.click(first(buttons));
    expect(
      screen.getByRole("textbox", { name: "Edit episode hosting address" }),
    ).toHaveFocus();
    await user.keyboard("https://cdn.example.test/a.mp3{Enter}");
    expect(onAction).toHaveBeenCalledExactlyOnceWith(
      edit("set", "item.enclosure.url", "https://cdn.example.test/a.mp3"),
    );
    expect(screen.getByText("1 thing left")).toBeInTheDocument();
  });

  it("returns from XML to the inline address correction without saving", async () => {
    const { user, onAction } = setup(PENDING);
    await user.click(
      screen.getByRole("button", { name: "More for Show notes and feed" }),
    );
    await user.click(await screen.findByRole("menuitem", { name: "XML" }));
    await user.click(screen.getByRole("button", { name: /^Add address$/ }));
    expect(
      screen.getByRole("textbox", { name: "Edit episode hosting address" }),
    ).toHaveFocus();
    expect(onAction).not.toHaveBeenCalled();
  });

  it("returns from XML to a correction opened from Checks", async () => {
    const { user, onAction } = setup(PENDING);
    await user.click(
      screen.getByRole("button", { name: "More for Show notes and feed" }),
    );
    await user.click(await screen.findByRole("menuitem", { name: "XML" }));
    await user.click(
      screen.getByRole("button", { name: "More for Show notes and feed" }),
    );
    await user.click(
      await screen.findByRole("menuitem", { name: /^Checks \(/ }),
    );
    await user.click(
      screen.getByRole("button", { name: /^Add address: The feed needs/ }),
    );
    expect(
      screen.getByRole("textbox", { name: "Edit episode hosting address" }),
    ).toHaveFocus();
    expect(onAction).not.toHaveBeenCalled();
  });

  it("returns from XML to the existing notes review without saving", async () => {
    const { user, onAction } = setup(DRIFTED);
    await user.click(
      screen.getByRole("button", { name: "More for Show notes and feed" }),
    );
    await user.click(await screen.findByRole("menuitem", { name: "XML" }));
    await user.click(screen.getByRole("button", { name: /^Review$/ }));
    expect(screen.getByRole("button", { name: "Keep mine" })).toHaveFocus();
    expect(onAction).not.toHaveBeenCalled();
  });

  it("the pending sentence is itself a way in to the value", async () => {
    const { user } = setup(PENDING);
    await user.click(
      screen.getByRole("button", { name: "Where will this be hosted?" }),
    );
    expect(
      screen.getByRole("textbox", { name: "Edit episode hosting address" }),
    ).toHaveFocus();
  });

  it("hands commands and source jumps to the host", async () => {
    const { user, onAction, onOpenSource } = setup(CHECKS);
    await user.click(
      screen.getByRole("button", { name: "More for Show notes and feed" }),
    );
    await user.click(
      await screen.findByRole("menuitem", { name: /^Checks \(/ }),
    );
    await user.click(screen.getByRole("button", { name: /^Choose artwork:/ }));
    expect(onAction).not.toHaveBeenCalled();
    await user.type(
      screen.getByRole("textbox", { name: "artwork address" }),
      "https://cdn.example.test/cover.jpg",
    );
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(onAction).toHaveBeenCalledWith(
      edit("set", "channel.image", "https://cdn.example.test/cover.jpg"),
    );
    await user.click(screen.getByRole("button", { name: "Edit chapters" }));
    expect(onOpenSource).toHaveBeenCalledWith("chapters");
    await user.click(
      screen.getByRole("button", { name: "2 soundbites. Open clips" }),
    );
    expect(onOpenSource).toHaveBeenCalledWith("clips");
    expect(
      screen.getByRole("button", {
        name: "Transcript SRT · VTT. Open transcript",
      }),
    ).toBeInTheDocument();
  });

  it("lists the plain-text transcript after the captions and opens Transcript", async () => {
    const view: FeedView = {
      ...READY,
      sections: {
        ...READY.sections,
        transcripts: {
          source: { kind: "derived", rule: "the exported transcripts" },
          value: [
            { format: "VTT", language: "en-US" },
            { format: "SRT", language: "en-US" },
            { format: "TXT", language: "en-US" },
          ],
        },
      },
    };
    const { user, onOpenSource } = setup(view);

    await user.click(
      screen.getByRole("button", {
        name: "Transcript VTT · SRT · TXT. Open transcript",
      }),
    );

    expect(onOpenSource).toHaveBeenCalledWith("transcript");
    expect(serve(view).itemXml).toContain(
      'ep-12.txt" type="text/plain" language="en-US"',
    );
  });

  it("Keep mine re-pins the same text and clears the drift", async () => {
    const { user, onAction } = setup(DRIFTED);
    expect(screen.queryByText("Ready to publish")).toBeNull();
    expect(screen.getByText("Check the notes")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Keep mine" }));
    const [call] = first(onAction.mock.calls);
    expect(call).toMatchObject({
      kind: "edit",
      edit: { op: "set", key: "item.notes" },
    });
    expect(call.edit.value).toContain("19:40 Listener mail");
    expect(screen.queryByText(/changed since you edited/)).toBeNull();
    expect(screen.getByText("Ready to publish")).toBeInTheDocument();
  });

  it("says what changed when the view supplies it", () => {
    setup(DRIFTED);
    expect(
      screen.getByText(/Listener mail.{1,4}is now.{1,4}What the river wanted/),
    ).toBeInTheDocument();
  });

  it("Use new hands the pin back, shows the live notes, and Undo restores it", async () => {
    const { user, onAction } = setup(DRIFTED);
    await user.click(screen.getByRole("button", { name: "Use new" }));
    expect(onAction).toHaveBeenCalledWith(edit("unset", "item.notes"));
    expect(screen.getByText("What the river wanted")).toBeInTheDocument();
    expect(
      screen.getByText("Your notes are back to auto."),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Undo" }));
    expect(onAction).toHaveBeenLastCalledWith(
      expect.objectContaining({
        edit: expect.objectContaining({ op: "set", key: "item.notes" }),
      }),
    );
    expect(screen.getByText(/19:40 Listener mail/)).toBeInTheDocument();
  });

  it("creates the show from the name alone with one command", async () => {
    const { user, onAction } = setup(FIRST_RUN);
    expect(screen.getByRole("button", { name: "Create" })).toBeGated();
    expect(screen.getByText("Name your show to create it.")).toBeVisible();
    await user.type(
      screen.getByLabelText("Show name"),
      "The Long River{Enter}",
    );
    expect(onAction).toHaveBeenCalledExactlyOnceWith({
      kind: "command",
      command: "create_show",
      args: { title: "The Long River" },
    });
  });

  it("has one show entry point", async () => {
    const { user } = setup(FIRST_RUN);
    expect(
      screen.getAllByRole("heading", { name: "Set up your show" }),
    ).toHaveLength(1);
    screen
      .getByRole("button", { name: "More for Show notes and feed" })
      .focus();
    await user.tab();
    expect(
      screen.getByRole("button", {
        name: "Add address: Episode hosting address",
      }),
    ).toHaveFocus();
    await user.click(
      screen.getByRole("button", { name: "More for Show notes and feed" }),
    );
    await user.click(
      await screen.findByRole("menuitem", { name: /^Checks \(/ }),
    );
    expect(
      screen.queryAllByRole("button", { name: /Set up your show/ }),
    ).toHaveLength(0);
  });

  it("moves focus into the name field when New show opens", async () => {
    const { user } = setup(CHOOSE_SHOW);
    await user.click(screen.getByRole("button", { name: "New show" }));
    expect(screen.getByLabelText("Show name")).toHaveFocus();
  });

  it("offers Review only for a drift it can show", () => {
    const titleDrift: FeedView = {
      ...READY,
      item: {
        ...READY.item,
        "item.title": {
          value: "Mine",
          source: { kind: "pinned", by: "person", drifted: true },
        },
      },
      findings: [
        {
          key: "item.title",
          severity: "info",
          platform: null,
          message: "The auto value changed.",
          fix: null,
        },
      ],
    };
    setup(titleDrift);
    expect(screen.getByText("Check the episode title")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Review" })).toBeNull();
  });

  it("offers Review for drifted notes and it focuses Keep mine", async () => {
    const { user } = setup(DRIFTED);
    await user.click(screen.getByRole("button", { name: "Review" }));
    expect(screen.getByRole("button", { name: "Keep mine" })).toHaveFocus();
  });

  it("an undo of an agent's value goes back as the agent's", async () => {
    const { user, onAction } = setup(AGENT_PIN);
    await user.click(screen.getByRole("button", { name: /^A walk along/ }));
    await user.click(screen.getByRole("button", { name: "Clear" }));
    await user.click(screen.getByRole("button", { name: "Undo" }));
    expect(onAction).toHaveBeenLastCalledWith(
      expect.objectContaining({ kind: "edit", by: "agent" }),
    );
  });

  it("links one of the shows you have", async () => {
    const { user, onAction } = setup(CHOOSE_SHOW);
    await user.click(screen.getByRole("button", { name: "Field Notes" }));
    expect(onAction).toHaveBeenCalledExactlyOnceWith({
      kind: "command",
      command: "link_show",
      args: { id: "field-notes" },
    });
  });

  it("blocks Copy feed item and Write and says why in view", () => {
    setup(CHECKS);
    const copy = screen.getByRole("button", { name: "Copy feed item" });
    const write = screen.getByRole("button", { name: "Write feed file" });
    expect(copy).toBeGated();
    expect(write).toBeGated();
    const why = "1 thing needed before you can write the feed file.";
    const note = screen.getByText(why, { selector: "p" });
    expect(note).toBeVisible();
    expect(copy).toHaveAccessibleDescription(why);
  });

  it("writes a stale file through one command", async () => {
    const { user, onAction } = setup(STALE);
    expect(screen.getByText("Feed file is out of date.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Write" }));
    expect(onAction).toHaveBeenCalledExactlyOnceWith({
      kind: "command",
      command: "write_feed",
    });
    expect(screen.getByText("Feed file is up to date.")).toBeInTheDocument();
  });

  it("shows a write in progress and a failed write with a way to retry", () => {
    const first = setup(STALE, { request: "writing" });
    expect(screen.getByText("Writing the feed file.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Write" })).toBeNull();
    first.unmount();
    setup(STALE, { request: "failed" });
    expect(
      screen.getByText("Could not write the feed file."),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Try again" })).toBeEnabled();
  });

  it("copies the notes the service rendered and confirms it", async () => {
    const { user, announce } = setup();
    await user.click(screen.getByRole("button", { name: "Copy show notes" }));
    expect(await navigator.clipboard.readText()).toBe(READY.notesHtml);
    expect(await screen.findByText("Copied notes")).toBeInTheDocument();
    expect(announce).toHaveBeenCalledWith("Copied notes", { toast: false });
  });

  it("shows the item XML with CDATA text left as content", async () => {
    const { user } = setup();
    await user.click(
      screen.getByRole("button", { name: "More for Show notes and feed" }),
    );
    await user.click(await screen.findByRole("menuitem", { name: "XML" }));
    const xml = screen.getByLabelText("Item XML");
    expect(xml).toHaveTextContent(
      '<enclosure url="https://cdn.example.test/long-river/ep-12.mp3"',
    );
    const inCdata = screen.getByText(/^<p>Ana walks/);
    expect(inCdata).not.toHaveClass("fd-xml-tag");
    expect(screen.queryByRole("article")).toBeNull();
  });

  it("an agent pin says Agent until a person edits it", async () => {
    const { user } = setup(AGENT_PIN);
    expect(screen.getByText("Agent")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /^A walk along/ }));
    await user.keyboard(" Listen.{Enter}");
    expect(screen.queryByText("Agent")).toBeNull();
  });

  it("marks inherited art and a minted id, and a measured length carries no mark", () => {
    setup();
    expect(screen.getByText("From your show")).toBeInTheDocument();
    expect(
      screen.getByText("Assigned Oct 23, 2026. It never changes."),
    ).toBeInTheDocument();
    expect(screen.getByText("52m 0s").nextElementSibling).toBeNull();
  });

  it("has no a11y violations while writing or after a failed write", async () => {
    for (const request of ["writing", "failed"] as const) {
      const { container, unmount } = setup(STALE, { request });
      await expectNoA11yViolations(container);
      unmount();
    }
  });

  it("says Enter and Esc beside an open editor and ties it to the field", async () => {
    const { user } = setup();
    await user.click(title());
    expect(
      screen.getByRole("textbox", { name: "Edit episode title" }),
    ).toHaveAccessibleDescription("Enter to save, Esc to cancel");
  });

  it("keeps focus on the edited value after Keep mine", async () => {
    const { user } = setup(DRIFTED);
    await user.click(screen.getByRole("button", { name: "Keep mine" }));
    expect(
      screen.getByRole("button", { name: /^Ana walks the old mill/ }),
    ).toHaveFocus();
  });

  it("moves focus to Undo after Use new, then to the restored notes after Undo", async () => {
    const { user } = setup(DRIFTED);
    await user.click(screen.getByRole("button", { name: "Use new" }));
    const undo = screen.getByRole("button", { name: "Undo" });
    expect(undo).toHaveFocus();
    await user.click(undo);
    expect(
      screen.getByRole("button", { name: /^Ana walks the old mill/ }),
    ).toHaveFocus();
  });

  it("an edit shows in the XML pane and in the notes Copy show notes sends", async () => {
    const { user } = setup(DRIFTED);
    await user.click(screen.getByRole("button", { name: "Keep mine" }));
    await user.click(screen.getByRole("button", { name: "Copy show notes" }));
    expect(await navigator.clipboard.readText()).toContain(
      "19:40 Listener mail",
    );
    await user.click(
      screen.getByRole("button", { name: "More for Show notes and feed" }),
    );
    await user.click(await screen.findByRole("menuitem", { name: "XML" }));
    expect(screen.getByLabelText("Item XML")).toHaveTextContent(
      "19:40 Listener mail",
    );
  });

  it("names the show beside the episode from the channel", () => {
    setup();
    expect(screen.getByText("The Long River")).toBeInTheDocument();
  });

  it("says it is loading while the skeleton shows", () => {
    const { container } = setup(READY, { state: "loading" });
    expect(screen.getByText("Loading the listing")).toHaveAttribute(
      "role",
      "status",
    );
    expect(container.querySelector(".sys-skeleton")).not.toBeNull();
  });

  describe("by access", () => {
    it("lets the host see no access note", () => {
      setup(READY);
      expect(screen.queryByText(/You can edit this listing/)).toBeNull();
      expect(screen.queryByText(/can read the listing/)).toBeNull();
    });

    it("lets an Editor edit and write, and leaves the show to the host", async () => {
      const { user } = setup(CHOOSE_SHOW, { access: "editor" });
      expect(screen.getByText(/You can edit this listing/)).toBeInTheDocument();
      expect(
        screen.queryByRole("heading", {
          name: "Which show is this episode in?",
        }),
      ).toBeNull();
      expect(
        screen.getByText("The host picks which show this episode is in."),
      ).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "New show" })).toBeNull();
      await user.click(title());
      expect(
        screen.getByRole("textbox", { name: "Edit episode title" }),
      ).toBeInTheDocument();
      await user.keyboard("{Escape}");
    });

    it("lets an Editor set the episode's own hosting address", async () => {
      const { user, onAction } = setup(PENDING, { access: "editor" });
      await user.click(screen.getByRole("button", { name: "Add address" }));
      await user.keyboard("https://cdn.example.test/ep.mp3{Enter}");
      expect(onAction).toHaveBeenCalledWith(
        edit("set", "item.enclosure.url", "https://cdn.example.test/ep.mp3"),
      );
    });

    it("lets an Editor write the feed file", async () => {
      const { user, onAction } = setup(STALE, { access: "editor" });
      await user.click(screen.getByRole("button", { name: "Write" }));
      expect(onAction).toHaveBeenCalledWith({
        kind: "command",
        command: "write_feed",
      });
    });

    it("leaves the show to the host's card for an Editor", async () => {
      const { user, onAction } = setup(FIRST_RUN, { access: "editor" });
      await user.click(
        screen.getByRole("button", { name: "More for Show notes and feed" }),
      );
      await user.click(
        await screen.findByRole("menuitem", { name: /^Checks \(/ }),
      );
      expect(
        screen.queryAllByRole("button", { name: /^Set up your show:/ }),
      ).toHaveLength(0);
      expect(screen.getByText(/The show is not set up yet/)).toBeVisible();
      expect(onAction).not.toHaveBeenCalled();
    });

    it("keeps host-only fixes disabled with the reason for an Editor", async () => {
      const { user, onAction } = setup(NEEDS_EXPORT, { access: "editor" });
      await user.click(
        screen.getByRole("button", { name: "More for Show notes and feed" }),
      );
      await user.click(
        await screen.findByRole("menuitem", { name: /^Checks \(/ }),
      );
      const run = screen.getByRole("button", {
        name: /^Export episode: The feed needs an export/,
      });
      expect(run).toBeGated();
      expectTip(run, "Only the host can change this.");
      const needs = within(
        screen.getByRole("list", { name: "Needed for the feed file" }),
      );
      expect(
        needs.queryByRole("button", {
          name: "Export episode: An MP3 or M4A export",
        }),
      ).toBeNull();
      expect(needs.getByText("Only the host can change this")).toBeVisible();
      expect(onAction).not.toHaveBeenCalled();
    });

    it("asks for a yes or no with a choice and the field's label", async () => {
      const { user, onAction } = setup(
        {
          ...CHECKS,
          findings: [
            {
              key: "channel.explicit",
              severity: "warn",
              platform: "Apple",
              message: "Apple needs to know if the show is explicit.",
              fix: { kind: "input", key: "channel.explicit" },
            },
          ],
        },
        { access: "host" },
      );
      await user.click(
        screen.getByRole("button", { name: "More for Show notes and feed" }),
      );
      await user.click(
        await screen.findByRole("menuitem", { name: /^Checks \(/ }),
      );
      await user.click(
        screen.getByRole("button", { name: /^Say if it is explicit:/ }),
      );
      await user.selectOptions(
        screen.getByRole("combobox", { name: "explicit content" }),
        "yes",
      );
      await user.click(screen.getByRole("button", { name: "Save" }));
      expect(onAction).toHaveBeenCalledWith(
        edit("set", "channel.explicit", true),
      );
    });

    it("offers only Yes for a flag the service accepts only switched on", async () => {
      const { user } = setup(
        {
          ...CHECKS,
          findings: [
            {
              key: "channel.block",
              severity: "warn",
              platform: "Apple",
              message: "Choose whether to hide the show.",
              fix: { kind: "input", key: "channel.block" },
            },
          ],
        },
        { access: "editor" },
      );
      await user.click(
        screen.getByRole("button", { name: "More for Show notes and feed" }),
      );
      await user.click(
        await screen.findByRole("menuitem", { name: /^Checks \(/ }),
      );
      await user.click(
        screen.getByRole("button", {
          name: /^Choose whether to hide the show:/,
        }),
      );
      const choice = screen.getByRole("combobox", {
        name: "hide from directories",
      });
      expect(
        within(choice)
          .getAllByRole("option")
          .map((o) => o.textContent),
      ).toEqual(["Choose", "Yes"]);
    });

    it("asks an Editor for artwork as an https address only", async () => {
      const { user, onAction } = setup(CHECKS, { access: "editor" });
      await user.click(
        screen.getByRole("button", { name: "More for Show notes and feed" }),
      );
      await user.click(
        await screen.findByRole("menuitem", { name: /^Checks \(/ }),
      );
      await user.click(
        screen.getByRole("button", { name: /^Choose artwork:/ }),
      );
      const field = screen.getByRole("textbox", { name: "artwork address" });
      await user.type(field, "/Users/ana/cover.jpg");
      expect(screen.getByRole("button", { name: "Save" })).toBeGated();
      expect(
        screen.getAllByText(
          "An edit link can set artwork only as an https address.",
        ).length,
      ).toBeGreaterThan(0);
      await user.clear(field);
      await user.type(field, "https://cdn.example.test/cover.jpg");
      await user.click(screen.getByRole("button", { name: "Save" }));
      expect(onAction).toHaveBeenCalledWith(
        edit("set", "channel.image", "https://cdn.example.test/cover.jpg"),
      );
    });

    it("gives the Guest mark its explanation as text, not a focus stop", () => {
      const guest: FeedView = {
        ...READY,
        item: {
          ...READY.item,
          "item.title": {
            value: "Guest title",
            source: { kind: "pinned", by: "guest", drifted: false },
          },
        },
      };
      setup(guest, { access: "editor" });
      const mark = getByTip(document.body, "Set with an edit link");
      expect(mark).not.toHaveAttribute("tabindex");
      expect(mark).toHaveTextContent("Guest, Set with an edit link");
    });

    it("marks a value a guest wrote", () => {
      const guest: FeedView = {
        ...READY,
        item: {
          ...READY.item,
          "item.title": {
            value: "Guest title",
            source: { kind: "pinned", by: "guest", drifted: false },
          },
        },
      };
      setup(guest, { access: "editor" });
      expect(
        getByTip(document.body, "Set with an edit link"),
      ).toHaveTextContent(/^Guest/);
    });

    it("reads only for a Viewer link and hides Edit chapters for a Commenter link", async () => {
      const { user, onAction } = setup(
        { ...DRIFTED, file: "stale" },
        { access: "viewer" },
      );
      expect(screen.getByText(/can read the listing/)).toBeInTheDocument();
      expect(
        screen.queryByRole("button", { name: "Nobody asked the river" }),
      ).toBeNull();
      expect(screen.queryByRole("button", { name: "Keep mine" })).toBeNull();
      expect(screen.queryByRole("button", { name: "Use new" })).toBeNull();
      expect(screen.queryByRole("button", { name: "Write" })).toBeNull();
      expect(
        screen.queryByRole("button", { name: "Edit chapters" }),
      ).toBeNull();
      expect(
        screen.getByRole("button", { name: "Copy show notes" }),
      ).toBeInTheDocument();
      await user.click(
        screen.getByRole("button", { name: "More for Show notes and feed" }),
      );
      await user.click(
        await screen.findByRole("menuitem", { name: /^Checks \(/ }),
      );
      expect(screen.queryByRole("button", { name: /^Choose/ })).toBeNull();
      expect(onAction).not.toHaveBeenCalled();

      setup(READY, { access: feedAccessOf("commenter") });
      expect(
        screen.queryByRole("button", { name: "Edit chapters" }),
      ).toBeNull();
    });

    it("says why the listing did not load and offers another try", async () => {
      const onRetry = vi.fn();
      const user = userEvent.setup();
      render(
        <FeedSection
          view={READY}
          itemXml=""
          state="error"
          problem="Couldn't reach the server. Check your connection and try again."
          onRetry={onRetry}
          onAction={vi.fn()}
          onOpenSource={vi.fn()}
        />,
      );
      expect(screen.getByText(/Couldn't reach the server/)).toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "Try again" }));
      expect(onRetry).toHaveBeenCalled();
    });

    it("announces that the listing did not load", () => {
      const announce = vi.fn();
      useDawStore.setState({ announceStatus: announce });
      render(
        <FeedSection
          view={READY}
          itemXml=""
          state="error"
          problem="Couldn't reach the server."
          onAction={vi.fn()}
          onOpenSource={vi.fn()}
        />,
      );
      expect(announce).toHaveBeenCalledWith(
        "Could not load the listing. Couldn't reach the server.",
        { toast: false, tone: "error" },
      );
    });

    it("shows typed text that a newer value kept out, to save after all or dismiss", async () => {
      const onAction = vi.fn();
      const onDropKept = vi.fn();
      const user = userEvent.setup();
      render(
        <FeedSection
          view={READY}
          itemXml=""
          kept={[{ key: "item.notes", text: "My notes", reason: "Changed." }]}
          onDropKept={onDropKept}
          onAction={onAction}
          onOpenSource={vi.fn()}
        />,
      );
      const alert = screen.getByRole("alert");
      expect(alert).toHaveTextContent("Not saved: your notes");
      expect(alert).toHaveTextContent("My notes");
      await user.click(
        screen.getByRole("button", { name: "Save mine as the notes" }),
      );
      expect(onAction).toHaveBeenCalledWith({
        kind: "edit",
        edit: { op: "set", key: "item.notes", value: "My notes" },
      });
      await user.click(
        screen.getByRole("button", { name: "Dismiss your notes" }),
      );
      expect(onDropKept).toHaveBeenCalledWith("item.notes");
    });

    it("shows a refused action in plain words and lets it be dismissed", async () => {
      const onDismiss = vi.fn();
      const user = userEvent.setup();
      render(
        <FeedSection
          view={READY}
          itemXml=""
          problem="That setting is changed by the host."
          onDismissProblem={onDismiss}
          onAction={vi.fn()}
          onOpenSource={vi.fn()}
        />,
      );
      expect(screen.getByRole("alert")).toHaveTextContent(
        "That setting is changed by the host.",
      );
      await user.click(screen.getByRole("button", { name: "Dismiss" }));
      expect(onDismiss).toHaveBeenCalled();
    });

    it("says the feed file was written once the write comes back", () => {
      const { rerender } = render(
        <FeedSection
          view={STALE}
          itemXml=""
          request="writing"
          onAction={vi.fn()}
          onOpenSource={vi.fn()}
        />,
      );
      rerender(
        <FeedSection
          view={READY}
          itemXml=""
          onAction={vi.fn()}
          onOpenSource={vi.fn()}
        />,
      );
      expect(screen.getByText("Wrote the feed file.")).toBeInTheDocument();
    });
  });

  describe("the feed file row", () => {
    const feedFile = {
      id: "ep.feed.xml",
      name: "ep.feed.xml",
      kind: "feed",
      label: "Feed file",
      bytes: 2048,
      current: true,
    } as const;

    it("shows the feed file the folder holds, as a download", () => {
      render(
        <FeedSection
          view={READY}
          itemXml=""
          files={{
            files: [{ ...feedFile, href: "/api/export/files/ep.feed.xml" }],
            access: "download",
            running: false,
          }}
          onAction={vi.fn()}
          onOpenSource={vi.fn()}
        />,
      );
      const link = screen.getByRole("link", {
        name: /^Download ep\.feed\.xml/,
      });
      expect(link).toHaveAttribute("href", "/api/export/files/ep.feed.xml");
    });

    it("shows no row without the host's files", () => {
      render(
        <FeedSection
          view={READY}
          itemXml=""
          onAction={vi.fn()}
          onOpenSource={vi.fn()}
        />,
      );
      expect(screen.queryByText("ep.feed.xml")).toBeNull();
    });
  });
});

let reload: (view: FeedView) => void = () => {};

function LoadedFeed({ first }: { first: FeedView }) {
  const [view, setView] = useState(first);
  useEffect(() => {
    reload = setView;
  }, []);
  return (
    <FeedSection
      view={view}
      itemXml=""
      onAction={vi.fn()}
      onOpenSource={vi.fn()}
    />
  );
}

function Stage({ first }: { first: FeedView }) {
  const [root, setRoot] = useState<HTMLDivElement | null>(null);
  useFocusRecovery(root);
  return (
    <div ref={setRoot} tabIndex={-1} data-testid="stage">
      <LoadedFeed first={first} />
    </div>
  );
}

const DESCRIBE_SHOW: FeedView["findings"][number] = {
  key: "channel.description",
  severity: "blocker",
  platform: "Apple",
  message: "Apple needs a show description.",
  fix: { kind: "input", key: "channel.description" },
};

const without = (view: FeedView, key: string): FeedView => ({
  ...view,
  findings: view.findings.filter((f) => f.key !== key),
});

describe("what the feed file still needs", () => {
  const list = () =>
    screen.queryByRole("list", { name: "Needed for the feed file" });

  it("names each thing under Write feed file, with its fix", () => {
    setup(FIRST_RUN);
    const needs = within(list() as HTMLElement);
    const items = needs.getAllByRole("listitem");
    expect(items.map((item) => item.textContent)).toEqual([
      "Your showSet it up above",
      "Episode hosting addressAdd address",
    ]);
    expect(needs.getAllByRole("button")).toHaveLength(1);
    expect(
      needs.getByRole("button", {
        name: "Add address: Episode hosting address",
      }),
    ).toBeEnabled();
    expect(
      screen.getByRole("button", { name: "Write feed file" }),
    ).toHaveAccessibleDescription(
      "2 things needed before you can write the feed file.",
    );
  });

  it("shows no list when nothing blocks the file", () => {
    for (const view of [READY, STALE]) {
      const { unmount } = setup(view);
      expect(list()).toBeNull();
      unmount();
    }
  });

  it("shows a Viewer the list without buttons", () => {
    setup(FIRST_RUN, { access: "viewer" });
    const needs = within(list() as HTMLElement);
    expect(needs.getAllByRole("listitem")).toHaveLength(2);
    expect(needs.queryAllByRole("button")).toHaveLength(0);
    expect(needs.getByText("The host sets it up")).toBeVisible();
  });

  it("opens the hosting address editor from the list", async () => {
    const { user, onAction } = setup(FIRST_RUN);
    await user.click(
      screen.getByRole("button", {
        name: "Add address: Episode hosting address",
      }),
    );
    expect(
      screen.getByRole("textbox", { name: "Edit episode hosting address" }),
    ).toHaveFocus();
    expect(onAction).not.toHaveBeenCalled();
  });

  it("moves focus to the next item, then to Write, when the feed reloads", () => {
    const announce = vi.fn();
    useDawStore.setState({ announceStatus: announce });
    const two: FeedView = {
      ...PENDING,
      findings: [...PENDING.findings, DESCRIBE_SHOW],
    };
    render(<Stage first={two} />);
    act(() =>
      screen
        .getByRole("button", { name: "Add address: Episode hosting address" })
        .focus(),
    );
    const one = without(two, "item.enclosure.url");
    act(() => reload(one));
    expect(
      screen.getByRole("button", {
        name: "Describe the show: Show description",
      }),
    ).toHaveFocus();
    expect(announce).not.toHaveBeenCalled();
    act(() => reload(without(one, "channel.description")));
    expect(
      screen.getByRole("button", { name: "Write feed file" }),
    ).toHaveFocus();
    expect(announce).toHaveBeenCalledExactlyOnceWith(
      "Ready to write the feed file.",
      { toast: false },
    );
  });

  it("sends focus from the last item to Write, not back up the list", () => {
    const two: FeedView = {
      ...PENDING,
      findings: [...PENDING.findings, DESCRIBE_SHOW],
    };
    render(<Stage first={two} />);
    const last = screen.getByRole("button", {
      name: "Describe the show: Show description",
    });
    expect(last).toHaveAttribute(
      "data-focus-then",
      "feed:write feed:need:key:item.enclosure.url",
    );
    act(() => last.focus());
    act(() =>
      reload(
        without(without(two, "channel.description"), "item.enclosure.url"),
      ),
    );
    expect(
      screen.getByRole("button", { name: "Write feed file" }),
    ).toHaveFocus();
  });

  it("keeps focus in the list while Write still waits", () => {
    const two: FeedView = {
      ...PENDING,
      findings: [...PENDING.findings, DESCRIBE_SHOW],
    };
    render(<Stage first={two} />);
    act(() =>
      screen
        .getByRole("button", { name: "Describe the show: Show description" })
        .focus(),
    );
    act(() => reload(without(two, "channel.description")));
    expect(
      screen.getByRole("button", {
        name: "Add address: Episode hosting address",
      }),
    ).toHaveFocus();
  });

  it("says it is ready to write only where Write is", () => {
    const announce = vi.fn();
    useDawStore.setState({ announceStatus: announce });
    const current: FeedView = {
      ...READY,
      file: "current",
      findings: [...READY.findings, DESCRIBE_SHOW],
    };
    render(<Stage first={current} />);
    act(() => reload({ ...current, findings: READY.findings }));
    expect(screen.queryByRole("button", { name: /^Write/ })).toBeNull();
    expect(announce).not.toHaveBeenCalled();
  });
});

describe("chapter trouble leads the strip", () => {
  const strip = () => {
    const node = document.querySelector<HTMLElement>(".fd-strip");
    if (!node) throw new Error("no strip");
    return within(node);
  };

  it("counts both warnings and names the first one", () => {
    setup(CHAPTER_TROUBLE);
    expect(strip().getByText("2 things left")).toBeInTheDocument();
    expect(
      strip().getByText("A chapter at 5:12 has no title"),
    ).toBeInTheDocument();
  });

  it("offers Edit chapters on the strip and opens the Chapters list once", async () => {
    const { user, onOpenSource } = setup(CHAPTER_TROUBLE);
    await user.click(
      strip().getByRole("button", {
        name: "Edit chapters, A chapter at 5:12 has no title",
      }),
    );
    expect(onOpenSource).toHaveBeenCalledTimes(1);
    expect(onOpenSource).toHaveBeenCalledWith("chapters");
  });

  it("passes the singleton's exact position from the strip", async () => {
    const view = {
      ...CHAPTER_ONE,
      findings: CHAPTER_ONE.findings.map((finding) => ({
        ...finding,
        chapterAt: 312.4,
      })),
    };
    const { user, onOpenSource } = setup(view);
    await user.click(strip().getByRole("button", { name: /Edit chapters/ }));
    expect(onOpenSource).toHaveBeenCalledWith("chapters", 312.4);
  });

  it("says 1 thing left for a single untitled chapter", () => {
    setup(CHAPTER_ONE);
    expect(strip().getByText("1 thing left")).toBeInTheDocument();
  });

  it("gives a viewer no button on the strip", () => {
    setup(CHAPTER_TROUBLE, { access: "viewer" });
    expect(strip().queryByRole("button")).toBeNull();
  });

  it("lets a blocker lead with its own fix", () => {
    setup({
      ...CHAPTER_TROUBLE,
      findings: [
        ...CHAPTER_TROUBLE.findings,
        {
          key: "item.enclosure.length",
          severity: "blocker",
          platform: "RSS",
          message: "The feed needs an export to measure the file.",
          fix: { kind: "command", command: "export_episode" },
        },
      ],
    });
    expect(
      strip().getByText("The feed needs an export to measure the file."),
    ).toBeInTheDocument();
    expect(
      strip().getByRole("button", { name: "Export episode" }),
    ).toBeInTheDocument();
    expect(
      strip().queryByRole("button", { name: /^Edit chapters/ }),
    ).toBeNull();
  });

  it("lets a later warning with a one-click fix lead ahead of chapter warnings (#5620 F17)", () => {
    setup({
      ...CHAPTER_TROUBLE,
      findings: [
        ...CHAPTER_TROUBLE.findings,
        {
          key: "item.title",
          severity: "warn",
          platform: "Apple",
          message: "Give the episode a title.",
          fix: { kind: "input", key: "item.title" },
        },
      ],
    });
    expect(strip().getByText("3 things left")).toBeInTheDocument();
    expect(strip().getByText("Give the episode a title.")).toBeInTheDocument();
    expect(
      strip().getByRole("button", { name: "Add a title" }),
    ).toBeInTheDocument();
    expect(
      strip().queryByRole("button", { name: /^Edit chapters/ }),
    ).toBeNull();
  });

  it("keys listing rows apart when two chapters share an exact time", () => {
    const error = vi.spyOn(console, "error").mockImplementation(() => {});
    const view: FeedView = {
      ...READY,
      sections: {
        ...READY.sections,
        chapters: {
          value: [
            { at: 600.1, title: "A" },
            { at: 600.1, title: "B" },
          ],
          source: { kind: "derived", rule: "2 chapters" },
        },
      },
    };
    setup(view);
    expect(screen.getByText("A")).toBeInTheDocument();
    expect(screen.getByText("B")).toBeInTheDocument();
    expect(screen.getAllByText("10:00")).toHaveLength(2);
    const keyWarnings = error.mock.calls.filter((call) =>
      /same key/.test(String(call[0])),
    );
    expect(keyWarnings).toHaveLength(0);
    error.mockRestore();
  });

  it("labels untitled and invisible-only chapters in the podcast listing", async () => {
    const view: FeedView = {
      ...READY,
      sections: {
        ...READY.sections,
        chapters: {
          value: [
            { at: 0, title: "Opening" },
            { at: 15, title: "" },
            { at: 30, title: "\u200b" },
          ],
          source: { kind: "derived", rule: "3 chapters" },
        },
      },
    };
    const { container } = setup(view);
    expect(screen.getByText("Opening")).toBeInTheDocument();
    expect(screen.getAllByText("Untitled chapter")).toHaveLength(2);
    await expectNoA11yViolations(container);
  });

  it("separates heading and Auto badge text with whitespace for AT", async () => {
    const { container } = setup(READY);
    const heading = screen.getByRole("heading", {
      level: 3,
      name: /Nobody asked the river/,
    });
    expect(heading.textContent).toContain("Nobody asked the river Auto");
    expect(heading.textContent).not.toContain("riverAuto");
    await expectNoA11yViolations(container);
  });

  it("syncs More checks label when Checks summary is collapsed directly", async () => {
    const { user } = setup(CHECKS);
    await user.click(
      screen.getByRole("button", { name: "More for Show notes and feed" }),
    );
    await user.click(screen.getByRole("menuitem", { name: /^Checks \(/ }));
    const summary = screen.getByText("Checks", { selector: "summary span" });
    await user.click(summary);
    await user.click(
      screen.getByRole("button", { name: "More for Show notes and feed" }),
    );
    expect(
      screen.getByRole("menuitem", { name: /^Checks \(/ }),
    ).toBeInTheDocument();
  });
});

setProjectAnnotations(preview);
const composed = composeStories(storyModule);

async function runStory(Story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  await Story.run({ canvasElement });
  return canvasElement;
}

describe("FeedSection stories", () => {
  it("says a pinned value changed underneath", async () => {
    const view = within(await runStory(composed.DriftedPin));
    expect(
      view.getByText(/This changed since you edited it\./),
    ).toBeInTheDocument();
  });

  it("groups the checks by app", async () => {
    const view = within(await runStory(composed.Checks));
    expect(view.getAllByText("Apple")).toHaveLength(2);
    expect(view.getByText("Spotify")).toBeInTheDocument();
  });

  it.each(["ChapterTrouble", "ChapterTroublePhone"] as const)(
    "%s lists both chapter problems and jumps to Chapters",
    async (name) => {
      const Story = composed[name];
      const view = within(await runStory(Story));
      expect(
        view.getByRole("button", {
          name: "Edit chapters, A chapter at 5:12 has no title",
        }),
      ).toBeVisible();
      expect(view.getByText("2 chapters start at 10:00")).toBeVisible();
      await userEvent.click(
        view.getByRole("button", {
          name: "Edit chapters: A chapter at 5:12 has no title",
        }),
      );
      expect(Story.args.onOpenSource).toHaveBeenCalledWith("chapters");
    },
  );

  it("shows the item XML from the more menu", async () => {
    const view = within(await runStory(composed.XmlView));
    expect(view.getByLabelText("Item XML")).toHaveTextContent(
      "<itunes:duration>3120</itunes:duration>",
    );
  });

  it("names an unreadable show file in Checks", async () => {
    const view = within(await runStory(composed.UnreadableShow));
    expect(
      view.getAllByText("The show file the-long-river.yaml cannot be used.")
        .length,
    ).toBeGreaterThan(0);
  });
});
