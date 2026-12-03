import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

const wire = vi.hoisted(() => ({
  post: vi.fn(),
  rows: [] as { command_id: string }[],
}));
vi.mock("../../api/documentTransport", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/documentTransport")>()),
  postHostDocumentCommand: wire.post,
}));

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
import { ApiError } from "../../utils/apiError";
import { StageFrame } from "../frame/StageFrame";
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

function mount(shell: "desktop" | "phone" = "desktop") {
  stubViewportShell(shell);
  useDawStore.getState().hydrate(
    `/tmp/edit-composer/${runs}/episode.sharecut`,
    minimalProject({
      tracks: [sampleTrack()],
      timeline_duration_sec: 600,
    }),
  );
  useDawStore.setState({
    stage: "edit",
    guestMode: null,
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
  clearRegisteredCommands();
  registerDawCommands();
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
});
