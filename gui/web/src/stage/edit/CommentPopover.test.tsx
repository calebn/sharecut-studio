import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useEffect, useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import preview from "../../../.storybook/preview";
import { clearRegisteredCommands, execute } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { useDawStore } from "../../state/dawStore";
import { expectNoA11yViolations } from "../../test/a11y";
import {
  minimalProject,
  pendingEditView,
  sampleComment,
  sampleTrack,
} from "../../test/fixtures";
import { stubViewportShell } from "../../test/viewportShell";
import { HISTORY_ROOT_ID } from "../../types/project";
import { Dialog } from "../../ui/Dialog";
import { claimTopLayerFloor } from "../../ui/topLayerFloor";
import { CommentPopover } from "./CommentPopover";
import * as stories from "./CommentPopover.stories";
import { EditWorkspace } from "./EditWorkspace";

const patchComment = vi.fn();
const addCommentReply = vi.fn();

vi.mock("../../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api")>()),
  patchComment: (...args: unknown[]) => patchComment(...args),
  addCommentReply: (...args: unknown[]) => addCommentReply(...args),
}));

type Hydrate = [string, ...unknown[]];

function openComment(
  comment = sampleComment(),
  hydrateArgs: Hydrate = ["/tmp/p.json"],
  extra: Parameters<typeof minimalProject>[0] = {},
) {
  const [path, mode, caps] = hydrateArgs as [string, never, never];
  useDawStore.getState().hydrate(
    path,
    minimalProject({
      comments: [comment],
      tracks: [sampleTrack()],
      ...extra,
    }),
    mode,
    caps,
  );
  useDawStore.setState({
    stage: "edit",
    openSheet: null,
    selection: { kind: "comment", id: comment.id },
    inspectorKey: null,
    rangeArmed: false,
  });
}

const inspect = () =>
  act(async () => {
    await execute("edit.inspect", {}, { skipWhen: true });
  });

beforeEach(() => {
  clearRegisteredCommands();
  registerDawCommands();
  patchComment.mockReset().mockResolvedValue(null);
  addCommentReply.mockReset().mockResolvedValue(null);
  vi.stubGlobal("IntersectionObserver", undefined);
});

afterEach(() => {
  vi.unstubAllGlobals();
  clearRegisteredCommands();
  useDawStore.getState().setSelection(null, null);
});

describe("the comment popover on the desktop and the tablet", () => {
  it.each(["desktop", "tablet"] as const)(
    "opens the thread on Inspect on the %s shell, in place of the Inspector card",
    async (shell) => {
      stubViewportShell(shell);
      openComment(
        sampleComment({
          replies: [{ id: "r1", author: "ana", body: "On it" } as never],
        }),
      );
      render(<EditWorkspace />);
      expect(screen.queryByRole("dialog", { name: "Comment" })).toBeNull();
      await inspect();
      const popover = screen.getByRole("dialog", { name: "Comment" });
      expect(screen.queryByRole("dialog", { name: "Inspector" })).toBeNull();
      expect(within(popover).getByText("Needs a tighter open")).toBeVisible();
      expect(within(popover).getByText("On it")).toBeVisible();
      expect(
        within(popover).getByRole("textbox", { name: "Reply to caleb" }),
      ).toBeVisible();
      expect(within(popover).queryByText("Tracks")).toBeNull();
      await expectNoA11yViolations(popover);
    },
  );

  it("offers no Resolve on an open comment: the Action bar owns it", async () => {
    stubViewportShell("desktop");
    openComment();
    render(<EditWorkspace />);
    await inspect();
    const popover = screen.getByRole("dialog", { name: "Comment" });
    expect(
      within(popover).queryByRole("button", { name: "Resolve" }),
    ).toBeNull();
    expect(
      within(popover).queryByRole("button", { name: "Reopen" }),
    ).toBeNull();
  });

  it("reopens a resolved comment from the popover", async () => {
    stubViewportShell("desktop");
    openComment(sampleComment({ resolved: true, resolved_by: "Mira" }));
    render(<EditWorkspace />);
    await inspect();
    const popover = screen.getByRole("dialog", { name: "Comment" });
    expect(within(popover).getByText("Resolved by Mira")).toBeVisible();
    patchComment.mockImplementation(async () => {
      const { project } = useDawStore.getState();
      useDawStore.setState({
        project: { ...project!, comments: [sampleComment()] },
      });
      return null;
    });
    within(popover).getByRole("button", { name: "Reopen" }).focus();
    await userEvent.keyboard("{Enter}");
    expect(
      within(popover).queryByRole("button", { name: "Reopen" }),
    ).toBeNull();
    expect(
      within(popover).getByRole("button", { name: /Needs a tighter open/ }),
    ).toHaveFocus();
    expect(useDawStore.getState().statusAnnouncement).toBe("Comment reopened");
    expect(patchComment).toHaveBeenCalledWith(
      "/tmp/p.json",
      "c1",
      expect.objectContaining({ resolved: false }),
    );
  });

  it("keeps Reopen from a share link and Reply from a link without reply permission", async () => {
    stubViewportShell("desktop");
    openComment(sampleComment({ resolved: true, resolved_by: "Mira" }), [
      "share:token",
      "view",
      ["view"],
    ]);
    render(<EditWorkspace />);
    await inspect();
    const popover = screen.getByRole("dialog", { name: "Comment" });
    expect(
      within(popover).queryByRole("button", { name: "Reopen" }),
    ).toBeNull();
    expect(within(popover).queryByRole("textbox")).toBeNull();
  });

  it("lets a commenter link reply but never reopen", async () => {
    stubViewportShell("desktop");
    openComment(sampleComment({ resolved: true }), [
      "share:token",
      "comment",
      ["comment"],
    ]);
    render(<EditWorkspace />);
    await inspect();
    const popover = screen.getByRole("dialog", { name: "Comment" });
    expect(
      within(popover).getByRole("textbox", { name: "Reply to caleb" }),
    ).toBeVisible();
    expect(
      within(popover).queryByRole("button", { name: "Reopen" }),
    ).toBeNull();
  });

  it("sends a reply on Enter", async () => {
    stubViewportShell("desktop");
    openComment();
    render(<EditWorkspace />);
    await inspect();
    const field = screen.getByRole("textbox", { name: "Reply to caleb" });
    await userEvent.type(field, "Keep this{Enter}");
    expect(addCommentReply).toHaveBeenCalledWith("/tmp/p.json", "c1", {
      body: "Keep this",
      author: expect.any(String),
      postKey: expect.any(String),
      timesHeadId: HISTORY_ROOT_ID,
    });
  });

  it("closes on Escape and returns focus to the opener", async () => {
    stubViewportShell("desktop");
    openComment();
    const from = document.createElement("button");
    from.textContent = "Opener";
    document.body.append(from);
    from.focus();
    render(<EditWorkspace />);
    await inspect();
    const popover = screen.getByRole("dialog", { name: "Comment" });
    expect(popover).toContainElement(document.activeElement as HTMLElement);
    fireEvent.keyDown(document.activeElement as HTMLElement, { key: "Escape" });
    expect(screen.queryByRole("dialog", { name: "Comment" })).toBeNull();
    expect(useDawStore.getState().inspectorKey).toBeNull();
    expect(from).toHaveFocus();
    from.remove();
  });

  it("puts focus in the Reply field on open", async () => {
    stubViewportShell("desktop");
    openComment();
    render(<EditWorkspace />);
    await inspect();
    expect(
      screen.getByRole("textbox", { name: "Reply to caleb" }),
    ).toHaveFocus();
  });

  it("puts focus on Close when the link cannot reply", async () => {
    stubViewportShell("desktop");
    openComment(sampleComment(), ["share:token", "view", ["view"]]);
    render(<EditWorkspace />);
    await inspect();
    expect(screen.getByRole("button", { name: "Close" })).toHaveFocus();
  });

  it("keeps a typed reply on the first Escape and closes on the second", async () => {
    stubViewportShell("desktop");
    openComment();
    render(<EditWorkspace />);
    await inspect();
    const field = screen.getByRole("textbox", { name: "Reply to caleb" });
    await userEvent.type(field, "Half a thought");
    await userEvent.keyboard("{Escape}");
    expect(screen.getByRole("dialog", { name: "Comment" })).toBeVisible();
    expect(field).toHaveValue("Half a thought");
    expect(screen.getByRole("button", { name: "Close" })).toHaveFocus();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog", { name: "Comment" })).toBeNull();
  });

  it("stays mounted with its draft while the pin is off screen", async () => {
    stubViewportShell("desktop");
    openComment();
    render(<EditWorkspace />);
    await inspect();
    await userEvent.type(
      screen.getByRole("textbox", { name: "Reply to caleb" }),
      "Still typing",
    );
    const panel = screen.getByRole("dialog", { name: "Comment" });
    act(() => panel.setAttribute("data-away", ""));
    expect(panel).toBeInTheDocument();
    expect(
      within(panel).getByRole("textbox", {
        name: "Reply to caleb",
        hidden: true,
      }),
    ).toHaveValue("Still typing");
  });

  it("hides the top-layer panel and releases topLayerFloor while a modal Dialog is open without losing drafts", async () => {
    stubViewportShell("desktop");
    openComment();
    const toast = document.createElement("div");
    document.body.append(toast);
    const releaseFloor = claimTopLayerFloor(toast);
    const showPopover = vi.spyOn(HTMLElement.prototype, "showPopover");
    const hidePopover = vi.spyOn(HTMLElement.prototype, "hidePopover");

    function Harness() {
      const [modalOpen, setModalOpen] = useState(false);
      return (
        <>
          <button type="button" onClick={() => setModalOpen(true)}>
            Open modal
          </button>
          <EditWorkspace />
          <Dialog
            open={modalOpen}
            onClose={() => setModalOpen(false)}
            title="Command palette"
          >
            <p>Modal body</p>
          </Dialog>
        </>
      );
    }

    try {
      render(<Harness />);
      await inspect();
      const panel = screen.getByRole("dialog", { name: "Comment" });
      expect(panel).not.toHaveAttribute("data-away");
      expect(panel).not.toHaveAttribute("inert");
      expect(showPopover.mock.contexts).toContain(panel);
      expect(showPopover.mock.contexts).toContain(toast);

      await userEvent.type(
        within(panel).getByRole("textbox", { name: "Reply to caleb" }),
        "Half a reply",
      );

      const showCountBeforeModal = showPopover.mock.contexts.filter(
        (ctx) => ctx === panel,
      ).length;
      const toastShowCountBeforeModal = showPopover.mock.contexts.filter(
        (ctx) => ctx === toast,
      ).length;

      await userEvent.click(screen.getByRole("button", { name: "Open modal" }));

      const modal = screen.getByRole("dialog", { name: "Command palette" });
      expect(modal).toBeVisible();
      expect(hidePopover.mock.contexts).toContain(panel);
      expect(hidePopover.mock.contexts).toContain(toast);
      expect(toast).not.toHaveAttribute("popover");
      expect(panel).toHaveAttribute("data-away");
      expect(panel).toHaveAttribute("inert");
      expect(panel).toBeInTheDocument();
      expect(
        within(panel).getByRole("textbox", {
          name: "Reply to caleb",
          hidden: true,
        }),
      ).toHaveValue("Half a reply");
      await expectNoA11yViolations(modal);

      await userEvent.click(
        within(modal).getByRole("button", { name: "Close" }),
      );

      expect(
        screen.queryByRole("dialog", { name: "Command palette" }),
      ).toBeNull();
      expect(
        showPopover.mock.contexts.filter((ctx) => ctx === panel).length,
      ).toBeGreaterThan(showCountBeforeModal);
      expect(
        showPopover.mock.contexts.filter((ctx) => ctx === toast).length,
      ).toBeGreaterThan(toastShowCountBeforeModal);
      expect(panel).not.toHaveAttribute("data-away");
      expect(panel).not.toHaveAttribute("inert");
      expect(
        within(panel).getByRole("textbox", { name: "Reply to caleb" }),
      ).toHaveValue("Half a reply");
      expect(screen.getByRole("button", { name: "Open modal" })).toHaveFocus();
      await expectNoA11yViolations(panel);
    } finally {
      showPopover.mockRestore();
      hidePopover.mockRestore();
      releaseFloor();
      toast.remove();
    }
  });

  it("restores focus inside CommentPanel when a modal opens from within it and closes", async () => {
    stubViewportShell("desktop");
    openComment();
    const controls = { setModalOpen: (_open: boolean) => {} };

    function Harness() {
      const [modalOpen, setModalOpen] = useState(false);
      useEffect(() => {
        controls.setModalOpen = setModalOpen;
      }, []);
      return (
        <>
          <EditWorkspace />
          <Dialog
            open={modalOpen}
            onClose={() => setModalOpen(false)}
            title="Shortcuts"
          >
            <p>Modal body</p>
          </Dialog>
        </>
      );
    }

    render(<Harness />);
    await inspect();
    const panel = screen.getByRole("dialog", { name: "Comment" });
    const replyField = within(panel).getByRole("textbox", {
      name: "Reply to caleb",
    });
    await userEvent.type(replyField, "Draft before modal");
    await userEvent.keyboard("{Escape}");
    const panelClose = within(panel).getByRole("button", { name: "Close" });
    expect(panelClose).toHaveFocus();

    act(() => controls.setModalOpen(true));
    const modal = screen.getByRole("dialog", { name: "Shortcuts" });
    const modalClose = within(modal).getByRole("button", { name: "Close" });
    await waitFor(() => expect(modalClose).toHaveFocus());
    expect(panel).toHaveAttribute("data-away");
    expect(panel).toHaveAttribute("inert");

    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog", { name: "Shortcuts" })).toBeNull();
    expect(panel).not.toHaveAttribute("data-away");
    expect(panel).not.toHaveAttribute("inert");
    expect(panelClose).toHaveFocus();

    replyField.focus();
    expect(replyField).toHaveFocus();
    act(() => controls.setModalOpen(true));
    await waitFor(() =>
      expect(
        within(screen.getByRole("dialog", { name: "Shortcuts" })).getByRole(
          "button",
          { name: "Close" },
        ),
      ).toHaveFocus(),
    );

    act(() => controls.setModalOpen(false));
    expect(screen.queryByRole("dialog", { name: "Shortcuts" })).toBeNull();
    expect(replyField).toHaveFocus();
  });

  it("falls back to Reply or Close when the previously focused control inside CommentPanel unmounts during a modal", async () => {
    stubViewportShell("desktop");
    openComment(sampleComment({ resolved: true, resolved_by: "Mira" }));
    const controls = { setModalOpen: (_open: boolean) => {} };

    function Harness() {
      const [modalOpen, setModalOpen] = useState(false);
      useEffect(() => {
        controls.setModalOpen = setModalOpen;
      }, []);
      return (
        <>
          <EditWorkspace />
          <Dialog
            open={modalOpen}
            onClose={() => setModalOpen(false)}
            title="Shortcuts"
          >
            <p>Modal body</p>
          </Dialog>
        </>
      );
    }

    render(<Harness />);
    await inspect();
    const panel = screen.getByRole("dialog", { name: "Comment" });
    const reopen = within(panel).getByRole("button", { name: "Reopen" });
    reopen.focus();
    expect(reopen).toHaveFocus();

    act(() => controls.setModalOpen(true));
    await waitFor(() =>
      expect(
        within(screen.getByRole("dialog", { name: "Shortcuts" })).getByRole(
          "button",
          { name: "Close" },
        ),
      ).toHaveFocus(),
    );

    act(() => {
      const { project } = useDawStore.getState();
      if (project) {
        useDawStore.setState({
          project: { ...project, comments: [sampleComment()] },
        });
      }
    });

    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog", { name: "Shortcuts" })).toBeNull();
    expect(
      within(panel).getByRole("textbox", { name: "Reply to caleb" }),
    ).toHaveFocus();
  });

  it("defers initial CommentPopover focus while a modal Dialog is open and focuses once it closes", async () => {
    stubViewportShell("desktop");
    openComment();
    const showPopover = vi.spyOn(HTMLElement.prototype, "showPopover");

    function Harness() {
      const [modalOpen, setModalOpen] = useState(true);
      return (
        <>
          <EditWorkspace />
          <Dialog
            open={modalOpen}
            onClose={() => setModalOpen(false)}
            title="Settings"
          >
            <p>Modal body</p>
          </Dialog>
        </>
      );
    }

    try {
      render(<Harness />);
      const modal = screen.getByRole("dialog", { name: "Settings" });
      const modalClose = within(modal).getByRole("button", { name: "Close" });
      await waitFor(() => expect(modalClose).toHaveFocus());

      await inspect();
      const panel = screen.getByLabelText("Comment", { selector: "section" });
      expect(panel).toHaveAttribute("data-away");
      expect(panel).toHaveAttribute("inert");
      expect(showPopover.mock.contexts).not.toContain(panel);
      expect(modalClose).toHaveFocus();

      await userEvent.click(modalClose);
      expect(screen.queryByRole("dialog", { name: "Settings" })).toBeNull();
      expect(panel).not.toHaveAttribute("data-away");
      expect(panel).not.toHaveAttribute("inert");
      expect(showPopover.mock.contexts).toContain(panel);
      expect(
        within(panel).getByRole("textbox", { name: "Reply to caleb" }),
      ).toHaveFocus();
    } finally {
      showPopover.mockRestore();
    }
  });

  it("hides and restores CommentPanel via data-away and inert without Popover API", async () => {
    stubViewportShell("desktop");
    openComment();
    const proto = HTMLElement.prototype as Partial<HTMLElement>;
    const { showPopover, hidePopover } = proto;
    delete proto.showPopover;
    delete proto.hidePopover;

    function Harness() {
      const [modalOpen, setModalOpen] = useState(false);
      return (
        <>
          <button type="button" onClick={() => setModalOpen(true)}>
            Open modal
          </button>
          <EditWorkspace />
          <Dialog
            open={modalOpen}
            onClose={() => setModalOpen(false)}
            title="Settings"
          >
            <p>Modal body</p>
          </Dialog>
        </>
      );
    }

    try {
      render(<Harness />);
      await inspect();
      const panel = screen.getByRole("dialog", { name: "Comment" });
      expect(panel).not.toHaveAttribute("popover");
      expect(panel).not.toHaveAttribute("data-away");
      expect(panel).not.toHaveAttribute("inert");

      await userEvent.type(
        within(panel).getByRole("textbox", { name: "Reply to caleb" }),
        "Fallback draft",
      );

      await userEvent.click(screen.getByRole("button", { name: "Open modal" }));
      expect(panel).toHaveAttribute("data-away");
      expect(panel).toHaveAttribute("inert");
      expect(
        within(panel).getByRole("textbox", {
          name: "Reply to caleb",
          hidden: true,
        }),
      ).toHaveValue("Fallback draft");

      await userEvent.click(
        within(screen.getByRole("dialog", { name: "Settings" })).getByRole(
          "button",
          { name: "Close" },
        ),
      );
      expect(panel).not.toHaveAttribute("data-away");
      expect(panel).not.toHaveAttribute("inert");
      expect(
        within(panel).getByRole("textbox", { name: "Reply to caleb" }),
      ).toHaveValue("Fallback draft");
    } finally {
      proto.showPopover = showPopover;
      proto.hidePopover = hidePopover;
    }
  });

  it("moves focus into the card when the comment is deleted while open", async () => {
    stubViewportShell("desktop");
    openComment();
    render(<EditWorkspace />);
    await inspect();
    act(() => {
      const state = useDawStore.getState();
      if (state.project)
        useDawStore.setState({ project: { ...state.project, comments: [] } });
    });
    expect(screen.getByText("Comment not found")).toBeVisible();
    expect(document.activeElement).not.toBe(document.body);
  });

  it("closes from its Close button", async () => {
    stubViewportShell("desktop");
    openComment();
    render(<EditWorkspace />);
    await inspect();
    await userEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog", { name: "Comment" })).toBeNull();
  });

  it("leaves a comment on a pending edit to the Suggestion card", async () => {
    stubViewportShell("desktop");
    openComment(sampleComment({ edit_decision_id: "pe1" }), ["/tmp/p.json"], {
      pending_edits: [pendingEditView({ id: "pe1" })],
    });
    render(<EditWorkspace />);
    await inspect();
    expect(screen.queryByRole("dialog", { name: "Comment" })).toBeNull();
    expect(screen.getByRole("dialog", { name: "Inspector" })).toBeVisible();
  });
});

describe("the comment sheet on the phone", () => {
  it("keeps the thread, Reply included, in the bottom sheet", async () => {
    stubViewportShell("phone");
    openComment();
    render(<EditWorkspace />);
    await inspect();
    const sheet = screen.getByRole("dialog", { name: "Inspector" });
    expect(within(sheet).getByText("Needs a tighter open")).toBeVisible();
    expect(
      within(sheet).getByRole("textbox", { name: "Reply to caleb" }),
    ).toBeVisible();
    expect(screen.queryByRole("dialog", { name: "Comment" })).toBeNull();
  });

  it("shows Reopen on a resolved comment and not to a share link", async () => {
    stubViewportShell("phone");
    openComment(sampleComment({ resolved: true }));
    const { unmount } = render(<EditWorkspace />);
    await inspect();
    expect(screen.getByRole("button", { name: "Reopen" })).toBeVisible();
    unmount();
    openComment(sampleComment({ resolved: true }), [
      "share:token",
      "comment",
      ["comment"],
    ]);
    render(<EditWorkspace />);
    await inspect();
    expect(screen.queryByRole("button", { name: "Reopen" })).toBeNull();
    expect(
      screen.getByRole("textbox", { name: "Reply to caleb" }),
    ).toBeVisible();
  });
});

describe("the comment popover placement", () => {
  function place(clearTop: number) {
    openComment();
    const pin = document.createElement("div");
    pin.getBoundingClientRect = () => new DOMRect(300, 10, 16, 16);
    document.body.append(pin);
    const panelRef = { current: null as HTMLDivElement | null };
    render(
      <CommentPopover
        commentId="c1"
        anchor={{
          ref: { current: pin },
          moves: [],
          clearTop: () => clearTop,
        }}
        root={null}
        panelRef={panelRef}
        away={false}
        onClose={vi.fn()}
      />,
    );
    pin.remove();
    return screen.getByLabelText("Comment", { selector: "section" });
  }

  it("hides while the chrome above the lanes would cover it, as the Action bar does", () => {
    expect(place(400).style.visibility).toBe("hidden");
  });

  it("shows beside the pin when nothing covers it", () => {
    const popover = place(0);
    expect(popover.style.visibility).toBe("");
    expect(popover.style.top).toBe("34px");
  });

  it("renders Audio removed badge and live time chip inside the comment popover", async () => {
    stubViewportShell("desktop");
    openComment(
      sampleComment({
        body: "Jump to 0:25 here",
        timeline_start: 20,
        audio_removed: true,
        time_mentions: [
          {
            char_start: 8,
            char_end: 12,
            original_text: "0:25",
            reply_id: null,
            timeline_sec: 22,
            audio_removed: false,
          },
        ],
      }),
    );
    render(<EditWorkspace />);
    await inspect();
    const popover = screen.getByRole("dialog", { name: "Comment" });
    expect(within(popover).getByText("Audio removed")).toBeVisible();
    const chip = within(popover).getByRole("button", { name: "Jump to 0:22" });
    await userEvent.click(chip);
    expect(useDawStore.getState().playheadSec).toBe(22);
    await expectNoA11yViolations(popover);
  });
});

describe("CommentPopover stories", () => {
  setProjectAnnotations(preview);
  const composed = composeStories(stories);
  const canvases: HTMLElement[] = [];

  afterEach(() => {
    for (const canvas of canvases.splice(0)) canvas.remove();
  });

  async function show(name: keyof typeof composed) {
    const canvasElement = document.body.appendChild(
      document.createElement("div"),
    );
    canvases.push(canvasElement);
    await composed[name].run({ canvasElement });
    return { canvasElement, canvas: within(canvasElement) };
  }

  it("lists the action items beside the thread", async () => {
    await show("WithReplies");
    expect(
      await screen.findByText("Can we trim the pause before this answer?"),
    ).toBeVisible();
    expect(
      screen.getByRole("checkbox", { name: "Review the cut" }),
    ).toBeVisible();
  });

  it("shows a viewer link who resolved the comment, with no Reopen or Reply", async () => {
    await show("ViewerLink");
    expect(await screen.findByText("Resolved by Mira")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Reopen" })).toBeNull();
    expect(screen.queryByRole("textbox")).toBeNull();
  });

  it.each([
    ["Phone", "textbox", "Reply to Ines"],
    ["PhoneResolved", "button", "Reopen"],
  ] as const)(
    "%s keeps the thread's %s in the bottom sheet",
    async (story, role, name) => {
      const { canvas } = await show(story);
      expect(await canvas.findByRole(role, { name })).toBeVisible();
    },
  );
});
