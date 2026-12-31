import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useEffect, useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const wire = vi.hoisted(() => ({
  post: vi.fn(),
  kept: vi.fn(),
  rows: [] as { command_id: string }[],
}));
vi.mock("../../api/documentTransport", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/documentTransport")>()),
  postHostDocumentCommand: wire.post,
}));

vi.mock("../../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api")>();
  return {
    ...actual,
    createComment: (...args: Parameters<typeof actual.createComment>) =>
      wire.kept.getMockImplementation()
        ? wire.kept(...args)
        : actual.createComment(...args),
  };
});

vi.mock("../../services/offlineQueue/offlineStore", async (importOriginal) => ({
  ...(await importOriginal<
    typeof import("../../services/offlineQueue/offlineStore")
  >()),
  enqueueHostCommand: async (_path: string, cmd: { command_id: string }) => {
    const hadPredecessor = wire.rows.length > 0;
    wire.rows.push(cmd);
    return { persisted: true, hadPredecessor };
  },
  loadHostCommandQueue: async () => [...wire.rows],
  loadHostAttention: async () => ({ pending: wire.rows.length, conflicts: [] }),
  settleHostCommandOutcome: async (
    _path: string,
    id: string,
    _outcome: unknown,
    remove: boolean,
  ) => {
    if (remove) wire.rows = wire.rows.filter((r) => r.command_id !== id);
  },
  removeHostQueuedCommands: async (_path: string, ids: string[]) => {
    wire.rows = wire.rows.filter((r) => !ids.includes(r.command_id));
  },
}));

import { dispatchComposer } from "../../commands/composer";
import { clearRegisteredCommands } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { useDawKeymapListener } from "../../keymap/listener";
import { useDawStore } from "../../state/dawStore";
import { commandLocks } from "../../test/commandLocks";
import { noComposer } from "../../test/composerStore";
import {
  minimalProject,
  sampleComment,
  sampleTrack,
} from "../../test/fixtures";
import { stubViewportShell } from "../../test/viewportShell";
import { Dialog } from "../../ui/Dialog";
import { ApiError } from "../../utils/apiError";
import { StageFrame } from "../frame/StageFrame";
import "../../test/allStages";
import { StageHost } from "../hosts/StageHost";
import { EditComposer } from "./EditComposer";
import { EDIT_SHEETS } from "./editSheets";

let runs = 0;

function Keys() {
  useDawKeymapListener();
  return null;
}

const answer = (body: { payload: Record<string, unknown> }) => ({
  ok: true,
  data: {
    history_head_id: "h0",
    command: {
      payload: {
        result: sampleComment({
          id: "new0",
          body: body.payload.body as string,
          author: body.payload.author as string,
          timeline_start: body.payload.timeline_start as number,
        }),
      },
    },
    snapshot: {
      server_seq: 1000 + runs,
      project: minimalProject({
        tracks: [sampleTrack()],
        timeline_duration_sec: 600,
      }),
    },
  },
});

function mount(
  shell: "desktop" | "phone" = "desktop",
  link: "host" | "editor" = "host",
) {
  stubViewportShell(shell);
  const project = minimalProject({
    tracks: [sampleTrack()],
    timeline_duration_sec: 600,
  });
  if (link === "editor")
    useDawStore
      .getState()
      .hydrate("share:tok", project, "edit", ["view", "comment", "edit"]);
  else
    useDawStore
      .getState()
      .hydrate(`/tmp/edit-composer/${runs}/episode.sharecut`, project);
  useDawStore.setState({
    stage: "edit",
    guestMode: link === "editor" ? "edit" : null,
    ...noComposer,
    selection: null,
    playheadSec: 12,
  });
  return render(
    <>
      <Keys />
      <StageFrame sheets={EDIT_SHEETS}>
        {(viewAnchor) => <StageHost viewAnchor={viewAnchor} />}
      </StageFrame>
    </>,
  );
}

const player = () => screen.getByRole("group", { name: "Player" });
const commentButton = () =>
  within(player()).getByRole("button", { name: /^Comment/ });
const dialog = () => screen.getByRole("dialog", { name: "New comment" });
const field = () => within(dialog()).getByRole("textbox", { name: "Comment" });
const tab = (name: RegExp) => screen.getByRole("tab", { name });

beforeEach(() => {
  runs += 1;
  vi.clearAllMocks();
  wire.kept.mockReset();
  wire.rows = [];
  Object.defineProperty(navigator, "locks", {
    configurable: true,
    value: commandLocks(),
  });
  wire.post.mockImplementation(async (_path: string, body) => answer(body));
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response("{}", { status: 404 })),
  );
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
  vi.spyOn(HTMLElement.prototype, "getClientRects").mockReturnValue([
    new DOMRect(0, 0, 1, 1),
  ] as unknown as DOMRectList);
  clearRegisteredCommands();
  registerDawCommands();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("EditComposer", () => {
  it("draws nothing while no comment is being drafted", () => {
    render(<EditComposer />);
    expect(screen.queryByRole("dialog", { name: "New comment" })).toBeNull();
  });

  it("opens from the Player's Comment with the field focused and Edit still current", async () => {
    mount();
    await userEvent.click(commentButton());
    await waitFor(() => expect(field()).toHaveFocus());
    expect(tab(/Edit/)).toHaveAttribute("aria-selected", "true");
    expect(useDawStore.getState().stage).toBe("edit");
  });

  it("keeps the typed text on Escape and returns focus to Comment", async () => {
    mount();
    await userEvent.click(commentButton());
    await waitFor(() => expect(field()).toHaveFocus());
    await userEvent.keyboard("Tighten this");
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog", { name: "New comment" })).toBeNull();
    expect(commentButton()).toHaveFocus();
    await userEvent.click(commentButton());
    await waitFor(() => expect(field()).toHaveValue("Tighten this"));
  });

  it("returns focus to the timeline region after C and Escape", async () => {
    mount();
    const region = document.querySelector<HTMLElement>(".timeline-scroll");
    region?.focus();
    await userEvent.keyboard("c");
    await waitFor(() => expect(field()).toHaveFocus());
    await userEvent.keyboard("{Escape}");
    expect(region).toHaveFocus();
  });

  it("posts at the pinned time, announces it and returns focus to Comment", async () => {
    mount();
    await userEvent.click(commentButton());
    await waitFor(() => expect(field()).toHaveFocus());
    await userEvent.keyboard("Cut the cough{Enter}");
    await waitFor(() =>
      expect(
        wire.post.mock.calls.some(
          ([, body]) =>
            body.type === "AddComment" && body.payload.timeline_start === 12,
        ),
      ).toBe(true),
    );
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toMatch(
        /Comment posted at 0:12/,
      ),
    );
    expect(commentButton()).toHaveFocus();
    expect(useDawStore.getState().stage).toBe("edit");
  });

  it("keeps the text and the focus in the field when Post fails", async () => {
    wire.post.mockImplementation(async () => ({
      ok: false,
      status: 422,
      failure: new ApiError("No", null, 422),
    }));
    mount();
    await userEvent.click(commentButton());
    await waitFor(() => expect(field()).toHaveFocus());
    await userEvent.keyboard("Will fail{Enter}");
    await waitFor(() =>
      expect(within(dialog()).getByRole("alert")).toBeVisible(),
    );
    expect(field()).toHaveValue("Will fail");
    expect(field()).toHaveFocus();
  });

  it("docks above the Player on a phone, with no popover", async () => {
    mount("phone");
    act(() => {
      useDawStore.getState().openStage("edit", {});
    });
    await userEvent.click(commentButton());
    await waitFor(() =>
      expect(
        document.querySelector(".edit-compose[data-docked]"),
      ).not.toBeNull(),
    );
    expect(screen.queryByRole("dialog", { name: "New comment" })).toBeNull();
    expect(useDawStore.getState().stage).toBe("edit");
  });

  it("gives an Editor link the name line, no action items and the kept line", async () => {
    wire.kept.mockResolvedValue({ kept: true, id: "k0" });
    mount("desktop", "editor");
    await userEvent.click(commentButton());
    await waitFor(() => expect(field()).toHaveFocus());
    expect(
      within(dialog()).getByRole("textbox", { name: "Your name" }),
    ).toBeVisible();
    expect(within(dialog()).queryByText("Add action item")).toBeNull();
    await userEvent.keyboard("Hold this{Enter}");
    await waitFor(() => expect(wire.kept).toHaveBeenCalled());
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toMatch(
        /Comment kept\. It sends/,
      ),
    );
    expect(useDawStore.getState().stage).toBe("edit");
  });

  it("offers a host action items and no name line", async () => {
    mount();
    await userEvent.click(commentButton());
    await waitFor(() => expect(field()).toHaveFocus());
    expect(within(dialog()).getByText("Add action item")).toBeVisible();
    expect(
      within(dialog()).queryByRole("textbox", { name: "Your name" }),
    ).toBeNull();
  });

  it("leaves focus alone when a Post finishes after the person moved on", async () => {
    let finish: (value: unknown) => void = () => {};
    wire.post.mockImplementation(
      (_path: string, body) =>
        new Promise((resolve) => {
          finish = () => resolve(answer(body));
        }),
    );
    mount();
    await userEvent.click(commentButton());
    await waitFor(() => expect(field()).toHaveFocus());
    await userEvent.keyboard("Slow one{Enter}");
    await waitFor(() => expect(wire.post).toHaveBeenCalled());
    const elsewhere = document.createElement("input");
    document.body.append(elsewhere);
    elsewhere.focus();
    await act(async () => {
      finish(null);
    });
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "New comment" })).toBeNull(),
    );
    expect(elsewhere).toHaveFocus();
    elsewhere.remove();
  });

  it("names the phone dock as a region", async () => {
    mount("phone");
    act(() => {
      useDawStore.getState().openStage("edit", {});
    });
    await userEvent.click(commentButton());
    expect(
      await screen.findByRole("region", { name: "New comment" }),
    ).toHaveClass("edit-compose");
  });

  it("does not count a hidden opener as rendered when the browser cannot say", async () => {
    mount();
    const region = document.querySelector<HTMLElement>(".timeline-scroll");
    region?.focus();
    vi.spyOn(HTMLElement.prototype, "getClientRects").mockImplementation(
      function (this: HTMLElement) {
        return (this.classList.contains("sys-player-comment")
          ? []
          : [new DOMRect(0, 0, 1, 1)]) as unknown as DOMRectList;
      },
    );
    await userEvent.click(commentButton());
    await waitFor(() => expect(field()).toHaveFocus());
    await userEvent.keyboard("{Escape}");
    expect(commentButton()).not.toHaveFocus();
  });

  it("hides the floating CommentPanel while a modal Dialog is open without losing the draft", async () => {
    const showPopover = vi.spyOn(HTMLElement.prototype, "showPopover");
    const hidePopover = vi.spyOn(HTMLElement.prototype, "hidePopover");

    function ModalTrigger() {
      const [modalOpen, setModalOpen] = useState(false);
      return (
        <>
          <button type="button" onClick={() => setModalOpen(true)}>
            Open modal
          </button>
          <Dialog
            open={modalOpen}
            onClose={() => setModalOpen(false)}
            title="Ask"
          >
            <p>Ask body</p>
          </Dialog>
        </>
      );
    }

    mount();
    const { container } = render(<ModalTrigger />);
    await userEvent.click(commentButton());
    await waitFor(() => expect(field()).toHaveFocus());
    await userEvent.keyboard("Half a new comment");

    const panel = dialog();
    expect(showPopover.mock.contexts).toContain(panel);
    const showCountBeforeModal = showPopover.mock.contexts.filter(
      (ctx) => ctx === panel,
    ).length;

    await userEvent.click(
      within(container).getByRole("button", { name: "Open modal" }),
    );
    const modal = screen.getByRole("dialog", { name: "Ask" });
    expect(modal).toBeVisible();
    expect(hidePopover.mock.contexts).toContain(panel);
    expect(panel).toHaveAttribute("data-away");
    expect(panel).toHaveAttribute("inert");
    expect(panel).toBeInTheDocument();
    expect(
      within(panel).getByRole("textbox", { name: "Comment", hidden: true }),
    ).toHaveValue("Half a new comment");

    await userEvent.click(within(modal).getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog", { name: "Ask" })).toBeNull();
    expect(
      showPopover.mock.contexts.filter((ctx) => ctx === panel).length,
    ).toBeGreaterThan(showCountBeforeModal);
    expect(panel).not.toHaveAttribute("data-away");
    expect(panel).not.toHaveAttribute("inert");
    expect(field()).toHaveValue("Half a new comment");
    expect(
      within(container).getByRole("button", { name: "Open modal" }),
    ).toHaveFocus();
  });

  it("restores focus to the composer field when a modal opens from inside CommentPanel and closes", async () => {
    const controls = { setModalOpen: (_open: boolean) => {} };

    function ModalHost() {
      const [modalOpen, setModalOpen] = useState(false);
      useEffect(() => {
        controls.setModalOpen = setModalOpen;
      }, []);
      return (
        <Dialog
          open={modalOpen}
          onClose={() => setModalOpen(false)}
          title="Shortcuts"
        >
          <p>Shortcut list</p>
        </Dialog>
      );
    }

    mount();
    render(<ModalHost />);
    await userEvent.click(commentButton());
    await waitFor(() => expect(field()).toHaveFocus());
    await userEvent.keyboard("In-progress draft");

    const panel = dialog();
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
    expect(field()).toHaveFocus();
    expect(field()).toHaveValue("In-progress draft");
  });

  it("defers initial EditComposer focus while a modal Dialog is open and focuses once it closes", async () => {
    const showPopover = vi.spyOn(HTMLElement.prototype, "showPopover");

    function ModalHost() {
      const [modalOpen, setModalOpen] = useState(true);
      return (
        <Dialog
          open={modalOpen}
          onClose={() => setModalOpen(false)}
          title="Command palette"
        >
          <p>Palette body</p>
        </Dialog>
      );
    }

    mount();
    render(<ModalHost />);
    const modal = screen.getByRole("dialog", { name: "Command palette" });
    const modalClose = within(modal).getByRole("button", { name: "Close" });
    await waitFor(() => expect(modalClose).toHaveFocus());

    act(() => {
      dispatchComposer({
        type: "open",
        anchor: { startSec: 12, endSec: null },
        replacePin: false,
        listen: false,
      });
    });

    const panel = screen.getByLabelText("New comment", { selector: "section" });
    expect(panel).toHaveAttribute("data-away");
    expect(panel).toHaveAttribute("inert");
    expect(showPopover.mock.contexts).not.toContain(panel);
    expect(modalClose).toHaveFocus();

    await userEvent.click(modalClose);
    expect(
      screen.queryByRole("dialog", { name: "Command palette" }),
    ).toBeNull();
    expect(panel).not.toHaveAttribute("data-away");
    expect(panel).not.toHaveAttribute("inert");
    expect(showPopover.mock.contexts).toContain(panel);
    await waitFor(() => expect(field()).toHaveFocus());
  });
});
