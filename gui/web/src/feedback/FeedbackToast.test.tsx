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
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import { undoHistory } from "../api";
import { clearRegisteredCommands } from "../commands/execute";
import {
  _resetHistoryMovesForTests,
  registerHistoryCommands,
} from "../commands/history";
import { activateDocumentScope } from "../document/authorityState";
import { STAGE_BODY_ID } from "../stage/frame/StageFrameView";
import { useDawStore } from "../state/dawStore";
import {
  noteSaveLanded,
  trackDocumentDrain,
  trackEditSave,
} from "../state/documentSendOrder";
import {
  type InspectorCardProps,
  type InspectorPhoneProps,
  type InspectorSection,
  InspectorSheet,
} from "../system/InspectorSheet";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject } from "../test/fixtures";
import type { PipelineJobSnapshot } from "../types/pipeline";
import type { HistoryEntryId } from "../types/project";
import type { SessionState } from "../types/session";
import { closeOverlay, openOverlay } from "../ui/modalGate";
import { TOAST_CLIPPED_MAX_MS, TOAST_MS, TOAST_UNDO_MS } from "../ui/Toast";
import { ApiError } from "../utils/apiError";
import { FeedbackToast } from "./FeedbackToast";
import * as stories from "./FeedbackToast.stories";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  undoHistory: vi.fn(async () => null),
}));

const entry = (id: string) => id as HistoryEntryId;

/** History as the tab sees it: `cursor` alone cannot tell two entries apart at the cap. */
function atHead(
  headId: string,
  cursor = 399,
  groups?: { before: string; after: string }[],
) {
  const project = useDawStore.getState().project ?? minimalProject();
  useDawStore.setState({
    project: {
      ...project,
      history: {
        ...project.history,
        cursor,
        head_id: entry(headId),
        can_undo: true,
        ...(groups && {
          groups: groups.map((g) => ({
            kind: "mutation",
            before_id: g.before,
            after_id: g.after,
          })),
        }),
      },
    },
  });
}

function peerSession(partial: Partial<SessionState>): SessionState {
  return {
    version: 1,
    server_seq: 1,
    origin: "viewer",
    last_role: "viewer",
    updated_at_ns: 0,
    last_command_id: null,
    playhead_sec: 0,
    is_playing: false,
    audition_mode: "mix",
    region: null,
    source: null,
    track_id: null,
    query: null,
    match_index: null,
    selection: null,
    viewer_mute: {},
    solo_tracks: {},
    tier: null,
    dry_run: false,
    ...partial,
  };
}

let reportVisibility = (_visible: boolean) => {};
const disconnect = vi.fn();

function stubObserverRatio(intersectionRatio: number) {
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      callback: (
        entries: { isIntersecting: boolean; intersectionRatio: number }[],
      ) => void;
      constructor(
        callback: (
          entries: { isIntersecting: boolean; intersectionRatio: number }[],
        ) => void,
      ) {
        this.callback = callback;
      }
      observe() {
        this.callback([{ isIntersecting: true, intersectionRatio }]);
      }
      disconnect() {}
    },
  );
}

describe("FeedbackToast", () => {
  const layers: ReturnType<typeof openOverlay>[] = [];
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    for (const layer of layers.splice(0)) closeOverlay(layer);
    document.body.replaceChildren();
  });

  function compactHost() {
    const panel = document.createElement("div");
    panel.className = "bottom-sheet";
    panel.setAttribute("role", "dialog");
    const close = document.createElement("button");
    close.className = "dialog-close";
    close.textContent = "Close current inspector";
    const host = document.createElement("div");
    panel.append(close, host);
    document.body.append(panel);
    return { panel, close, host };
  }

  const inspectorSections: InspectorSection[] = [
    { id: "fields", rows: [{ id: "field", control: <button>Field</button> }] },
  ];

  function renderCurrentInspector(form: "card" | "phone") {
    const onClose = vi.fn();
    const common = {
      icon: "sliders-horizontal" as const,
      name: "Current Inspector",
      sections: inspectorSections,
      onClose,
    };
    if (form === "card") {
      const props: InspectorCardProps = {
        ...common,
        form,
        anchor: { x: 600, y: 100, width: 80, height: 40 },
        bounds: { width: 1280, height: 720 },
      };
      render(<InspectorSheet {...props} />);
    } else {
      const props: InspectorPhoneProps = {
        ...common,
        form,
        detent: "full",
        onDetentChange: vi.fn(),
        onDismiss: vi.fn(),
      };
      render(
        <div style={{ height: 844 }}>
          <InspectorSheet {...props} />
        </div>,
      );
    }
    const dialog = screen.getByRole("dialog", { name: "Current Inspector" });
    const close = screen.getByRole("button", { name: "Close" });
    expect(dialog).toBeVisible();
    expect(close).toBeVisible();
    return { dialog, close };
  }

  it("shows only its running job, speaks coarse changes and restores focus when its action is removed", () => {
    const path = "/tmp/toast/episode.sharecut";
    const job: PipelineJobSnapshot = {
      id: "bounce-1",
      project_path: path,
      from_step: null,
      only_step: null,
      kind: "bounce",
      status: "running",
      current: 1,
      total: 10,
      message: "Rendering 7 stems…",
      error: null,
      elapsed_sec: 1,
      steps: [],
    };
    act(() => useDawStore.setState({ projectPath: path, activityJob: job }));
    render(
      <>
        <button>Export</button>
        <button>Other control</button>
        <FeedbackToast />
      </>,
    );
    const origin = screen.getByRole("button", { name: "Export" });
    const other = screen.getByRole("button", { name: "Other control" });
    const showProgress = () =>
      useDawStore.getState().announceStatus("Exporting…", {
        action: { label: "Cancel", run: vi.fn() },
        returnFocus: () => origin,
        progressJob: {
          id: job.id,
          projectPath: path,
          projectEpoch: useDawStore.getState().projectEpoch,
        },
      });
    act(showProgress);
    const bar = screen.getByRole("progressbar", { name: "Export progress" });
    expect(bar).toHaveAttribute("aria-valuenow", "10");
    expect(screen.queryByText(/Elapsed/)).toBeNull();
    const sequence = useDawStore.getState().statusAnnouncementSeq;
    act(() =>
      useDawStore.setState({
        activityJob: {
          ...job,
          current: 2,
          message: "Stem 2 (2/7)",
          elapsed_sec: 3,
        },
      }),
    );
    expect(bar).toHaveAttribute("aria-valuenow", "20");
    expect(screen.getByText(/Elapsed 0:03/)).toBeVisible();
    expect(useDawStore.getState().statusAnnouncementSeq).toBe(sequence);
    act(() =>
      useDawStore.setState({
        activityJob: {
          ...job,
          current: 3,
          message: "Stem 3 (3/7)",
          elapsed_sec: 4,
        },
      }),
    );
    expect(useDawStore.getState().statusAnnouncementSeq).toBe(sequence + 1);
    expect(useDawStore.getState().statusAnnouncement).toContain("25%");
    act(() => useDawStore.setState({ activityJob: { ...job, id: "other" } }));
    expect(screen.queryByRole("progressbar")).toBeNull();
    act(() =>
      useDawStore.setState({
        activityJob: { ...job, project_path: "/tmp/other/episode.sharecut" },
      }),
    );
    expect(screen.queryByRole("progressbar")).toBeNull();
    act(() => useDawStore.setState({ activityJob: { ...job, status: "ok" } }));
    expect(screen.queryByRole("progressbar")).toBeNull();
    act(() =>
      useDawStore.setState({
        activityJob: { ...job, current: null, total: null },
      }),
    );
    expect(screen.getByText("Rendering 7 stems…")).toBeVisible();
    expect(screen.queryByRole("progressbar")).toBeNull();
    act(() => useDawStore.setState({ activityJob: job }));
    act(() => screen.getByRole("button", { name: "Cancel" }).focus());
    act(() => useDawStore.getState().announceStatus("Export completed"));
    expect(origin).toHaveFocus();
    expect(screen.queryByRole("progressbar")).toBeNull();
    act(showProgress);
    act(() => screen.getByRole("button", { name: "Cancel" }).focus());
    act(() => other.focus());
    act(() => useDawStore.getState().announceStatus("Export completed"));
    expect(other).toHaveFocus();
    act(() =>
      useDawStore.getState().announceStatus("Exporting…", {
        action: { label: "Cancel", run: vi.fn() },
        returnFocus: () => document.createElement("button"),
        progressJob: {
          id: job.id,
          projectPath: path,
          projectEpoch: useDawStore.getState().projectEpoch,
        },
      }),
    );
    act(() => {
      other.focus();
      screen.getByRole("button", { name: "Cancel" }).focus();
    });
    act(() => useDawStore.getState().announceStatus("Export stopped"));
    expect(other).toHaveFocus();

    const epoch = useDawStore.getState().projectEpoch;
    act(showProgress);
    act(() => screen.getByRole("button", { name: "Cancel" }).focus());
    act(() => useDawStore.setState({ projectEpoch: epoch + 1 }));
    expect(screen.queryByRole("progressbar")).toBeNull();
    act(() => useDawStore.getState().announceStatus("Different project"));
    expect(origin).not.toHaveFocus();
  });

  it.each([false, true])(
    "keeps keyboard focus usable while Export is disabled (modal opens: %s)",
    async (opensModal) => {
      const path = "/tmp/toast/episode.sharecut";
      act(() => useDawStore.setState({ projectPath: path }));
      const view = render(
        <>
          <button>Export</button>
          <FeedbackToast />
        </>,
      );
      const origin = screen.getByRole("button", { name: "Export" });
      act(() =>
        useDawStore.getState().announceStatus("Exporting…", {
          action: { label: "Cancel", run: vi.fn() },
          returnFocus: () => origin,
          progressJob: {
            id: "bounce-1",
            projectPath: path,
            projectEpoch: useDawStore.getState().projectEpoch,
          },
        }),
      );
      act(() => screen.getByRole("button", { name: "Cancel" }).focus());
      view.rerender(
        <>
          <button disabled>Export</button>
          <FeedbackToast />
        </>,
      );
      act(() => useDawStore.getState().announceStatus("Cancelling export…"));
      expect(screen.getByRole("button", { name: "Dismiss" })).toHaveFocus();
      const modalAction = document.createElement("button");
      if (opensModal) {
        document.body.append(modalAction);
        act(() => {
          layers.push(openOverlay(true));
          modalAction.focus();
        });
      }
      act(() => useDawStore.getState().announceStatus("Export cancelled."));
      view.rerender(
        <>
          <button>Export</button>
          <FeedbackToast />
        </>,
      );
      await waitFor(() =>
        expect(opensModal ? modalAction : origin).toHaveFocus(),
      );
    },
  );

  it("is appended to the page body, outside the stage body a sheet makes inert", () => {
    const body = document.createElement("main");
    body.id = STAGE_BODY_ID;
    document.body.append(body);
    render(<FeedbackToast />);
    const region = screen.getByRole("region", { name: "Status messages" });
    expect(region.parentElement).toBe(document.body);
    expect(body.contains(region)).toBe(false);
  });

  it("stays inside a host it is given", () => {
    const body = document.createElement("main");
    body.id = STAGE_BODY_ID;
    document.body.append(body);
    const { host } = compactHost();
    render(<FeedbackToast host={host} />);
    const region = screen.getByRole("region", { name: "Status messages" });
    expect(host.contains(region)).toBe(true);
  });

  it.each(["card", "phone"] as const)(
    "returns invalidated focused Undo to the actual current %s Inspector Close",
    (form) => {
      const { close } = renderCurrentInspector(form);
      render(<FeedbackToast />);
      act(() =>
        useDawStore.getState().announceStatus("Saved envelope level", {
          undo: entry("host-reorder"),
        }),
      );
      const undo = screen.getByRole("button", { name: "Undo" });
      expect(undo).toBeEnabled();
      act(() => undo.focus());
      expect(undo).toHaveFocus();
      act(() => atHead("peer-chapter"));
      expect(screen.getByText("Saved envelope level")).toBeVisible();
      expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
      expect(close).toHaveFocus();
    },
  );

  it.each(["card", "phone"] as const)(
    "does not move outside focus after Undo invalidation on the current %s Inspector",
    (form) => {
      const { close } = renderCurrentInspector(form);
      const elsewhere = document.createElement("button");
      elsewhere.textContent = "Elsewhere";
      document.body.append(elsewhere);
      render(<FeedbackToast />);
      act(() =>
        useDawStore.getState().announceStatus("Saved envelope level", {
          undo: entry("host-reorder"),
        }),
      );
      const undo = screen.getByRole("button", { name: "Undo" });
      expect(undo).toBeEnabled();
      act(() => undo.focus());
      expect(undo).toHaveFocus();
      act(() => elsewhere.focus());
      expect(elsewhere).toHaveFocus();
      act(() => atHead("peer-chapter"));
      expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
      expect(elsewhere).toHaveFocus();
      expect(close).not.toHaveFocus();
      elsewhere.remove();
    },
  );

  it.each(["card", "phone"] as const)(
    "leaves modal focus alone when Undo is invalidated over the current %s Inspector",
    (form) => {
      const { close } = renderCurrentInspector(form);
      const modalFocus = document.createElement("button");
      modalFocus.textContent = "Modal action";
      document.body.append(modalFocus);
      render(<FeedbackToast />);
      act(() =>
        useDawStore.getState().announceStatus("Saved envelope level", {
          undo: entry("host-reorder"),
        }),
      );
      const undo = screen.getByRole("button", { name: "Undo" });
      expect(undo).toBeEnabled();
      act(() => undo.focus());
      expect(undo).toHaveFocus();
      layers.push(openOverlay(true));
      act(() => modalFocus.focus());
      act(() => atHead("peer-chapter"));
      expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
      expect(modalFocus).toHaveFocus();
      expect(close).not.toHaveFocus();
      modalFocus.remove();
    },
  );

  it("hands refused native action restoration to the usable current Close", () => {
    const old = compactHost();
    const current = compactHost();
    const { rerender } = render(<FeedbackToast host={old.host} />);
    act(() => useDawStore.getState().announceStatus("Saved"));
    const dismiss = screen.getByRole("button", { name: "Dismiss" });
    act(() => dismiss.focus());
    vi.spyOn(dismiss, "focus").mockImplementation(() => {});
    old.panel.remove();
    rerender(<FeedbackToast host={current.host} />);
    expect(current.close).toHaveFocus();
    expect(dismiss).not.toHaveAttribute("data-feedback-focus");
  });

  it.each(["modal-covered", "stowed"])(
    "resumes the timer when a %s host refuses the focused action it moved",
    (host) => {
      vi.useFakeTimers();
      const old = compactHost();
      const current = compactHost();
      const { rerender } = render(<FeedbackToast host={old.host} />);
      act(() => useDawStore.getState().announceStatus("Saved"));
      act(() => screen.getByRole("button", { name: "Dismiss" }).focus());
      if (host === "modal-covered") layers.push(openOverlay(true));
      else current.panel.setAttribute("inert", "");
      old.panel.remove();
      rerender(<FeedbackToast host={current.host} />);
      expect(document.body).toHaveFocus();
      act(() => {
        vi.advanceTimersByTime(TOAST_MS);
      });
      expect(screen.queryByText("Saved")).not.toBeInTheDocument();
    },
  );

  it("returns focused Dismiss to the current host Close after a remount", () => {
    const old = compactHost();
    const current = compactHost();
    const { rerender } = render(<FeedbackToast host={old.host} />);
    act(() => useDawStore.getState().announceStatus("Saved"));
    const dismiss = screen.getByRole("button", { name: "Dismiss" });
    act(() => dismiss.focus());
    old.panel.remove();
    rerender(<FeedbackToast host={current.host} />);
    expect(dismiss).toHaveFocus();
    act(() =>
      useDawStore
        .getState()
        .dismissFeedbackToast(useDawStore.getState().feedbackToast!.id),
    );
    expect(current.close).toHaveFocus();
  });

  it("hands a removed focused Undo to Close without disturbing an innermost modal", () => {
    const { host, close } = compactHost();
    render(<FeedbackToast host={host} />);
    act(() =>
      useDawStore
        .getState()
        .announceStatus("Removed Host", { undo: entry("host-reorder") }),
    );
    act(() => screen.getByRole("button", { name: "Undo" }).focus());
    act(() => atHead("agent-cut"));
    expect(close).toHaveFocus();
    act(() =>
      useDawStore
        .getState()
        .announceStatus("Applied hit", { undo: entry("agent-cut") }),
    );
    act(() => screen.getByRole("button", { name: "Undo" }).focus());
    const modal = document.createElement("button");
    document.body.append(modal);
    layers.push(openOverlay(true));
    act(() => modal.focus());
    act(() => atHead("next-cut"));
    expect(modal).toHaveFocus();
  });

  it("keeps a focused action across a render while its torn-down host awaits the next one", () => {
    const old = compactHost();
    const current = compactHost();
    const { rerender } = render(<FeedbackToast host={old.host} />);
    act(() => useDawStore.getState().announceStatus("Saved"));
    const dismiss = screen.getByRole("button", { name: "Dismiss" });
    act(() => dismiss.focus());
    old.panel.remove();
    rerender(<FeedbackToast host={old.host} />);
    rerender(<FeedbackToast host={current.host} />);
    expect(dismiss).toHaveFocus();
    act(() =>
      useDawStore
        .getState()
        .dismissFeedbackToast(useDawStore.getState().feedbackToast!.id),
    );
    expect(current.close).toHaveFocus();
  });

  it("hands a floating toast's removed Undo to the Close of the sheet it floats above", () => {
    const { close } = compactHost();
    render(<FeedbackToast />);
    act(() =>
      useDawStore
        .getState()
        .announceStatus("Removed Host", { undo: entry("host-reorder") }),
    );
    act(() => screen.getByRole("button", { name: "Undo" }).focus());
    act(() => atHead("peer-mute"));
    expect(close).toHaveFocus();
  });

  it("hands a focused Undo to Close when an agent's selection and a peer's edit land together", () => {
    const { host, close } = compactHost();
    render(<FeedbackToast host={host} />);
    act(() =>
      useDawStore
        .getState()
        .announceStatus("Removed Host", { undo: entry("host-reorder") }),
    );
    act(() => screen.getByRole("button", { name: "Undo" }).focus());
    act(() =>
      useDawStore.getState().applyAgentSession(
        peerSession({
          origin: "agent",
          last_role: "agent",
          selection: { kind: "chapter", id: "Intro", time: 3 },
          agent_selection_seq: 1,
        }),
      ),
    );
    expect(useDawStore.getState().selection).toMatchObject({
      kind: "chapter",
    });
    act(() => atHead("peer-mute"));
    expect(close).toHaveFocus();
  });

  it.each(["selection", "project", "pointer"])(
    "cancels remembered feedback on %s navigation even if native focus has not moved",
    (navigation) => {
      const old = compactHost();
      const current = compactHost();
      const { rerender } = render(<FeedbackToast host={old.host} />);
      act(() => useDawStore.getState().announceStatus("Saved"));
      const dismiss = screen.getByRole("button", { name: "Dismiss" });
      act(() => dismiss.focus());
      act(() => {
        if (navigation === "selection") {
          useDawStore
            .getState()
            .setSelection({ kind: "envelope", trackId: "new-track" }, null);
          useDawStore.getState().setSelection(null, null);
        }
        if (navigation === "project")
          useDawStore.setState({
            projectEpoch: useDawStore.getState().projectEpoch + 1,
          });
        if (navigation === "pointer") fireEvent.pointerDown(current.close);
      });
      expect(dismiss).not.toHaveAttribute("data-feedback-focus");
      old.panel.remove();
      rerender(<FeedbackToast host={current.host} />);
      expect(dismiss).not.toHaveFocus();
    },
  );

  it.each(["Time +0.01", "Level +0.01"])(
    "keeps another visible compact control clear after %s by using the flow host",
    async (action) => {
      const host = document.createElement("div");
      document.body.append(host);
      render(<FeedbackToast host={host} />);
      act(() => useDawStore.getState().announceStatus(`${action} saved`));
      const message = screen.getByText(`${action} saved`);
      expect(host).toContainElement(message);
      expect(message.closest(".ui-toast-region")).toHaveClass(
        "ui-toast-region--inspector-flow",
      );
      expect(message.closest(".ui-toast-region")).not.toHaveAttribute("style");
      await expectNoA11yViolations(host);
    },
  );

  it("keeps the card, focus pause and timer across flow, stow and floating transitions", () => {
    vi.useFakeTimers();
    const host = document.createElement("div");
    document.body.append(host);
    const { rerender } = render(<FeedbackToast />);
    act(() =>
      useDawStore
        .getState()
        .announceStatus("Removed Host", { undo: entry("host-reorder") }),
    );
    const card = screen.getByText("Removed Host").closest(".ui-toast");
    const undo = screen.getByRole("button", { name: "Undo" });
    act(() => {
      vi.advanceTimersByTime(3000);
    });
    rerender(<FeedbackToast host={host} />);
    expect(screen.getByText("Removed Host").closest(".ui-toast")).toBe(card);
    act(() => undo.focus());
    act(() => {
      vi.advanceTimersByTime(10000);
    });
    expect(undo).toHaveFocus();
    expect(undo).toBeEnabled();
    host.remove();
    rerender(<FeedbackToast />);
    expect(screen.getByText("Removed Host").closest(".ui-toast")).toBe(card);
    expect(undo).toHaveFocus();
    act(() => {
      vi.advanceTimersByTime(10000);
    });
    expect(screen.getByText("Removed Host")).toBeVisible();
    act(() => screen.getByRole("button", { name: "Dismiss" }).blur());
    act(() => undo.blur());
    act(() => {
      vi.advanceTimersByTime(TOAST_UNDO_MS - 3000);
    });
    expect(screen.queryByText("Removed Host")).not.toBeInTheDocument();
  });

  it("pauses clipped feedback and retains remaining time across host teardown", () => {
    vi.useFakeTimers();
    const host = document.createElement("div");
    document.body.append(host);
    const { rerender } = render(<FeedbackToast host={host} />);
    act(() =>
      useDawStore
        .getState()
        .announceStatus("Saved Time", { undo: entry("host-reorder") }),
    );
    const card = screen.getByText("Saved Time").closest(".ui-toast");
    act(() => {
      vi.advanceTimersByTime(3000);
    });
    act(() => reportVisibility(false));
    act(() => {
      vi.advanceTimersByTime(12000);
    });
    expect(screen.getByRole("button", { name: "Undo" })).toBeEnabled();
    host.remove();
    rerender(<FeedbackToast />);
    expect(disconnect).toHaveBeenCalledOnce();
    expect(screen.getByText("Saved Time").closest(".ui-toast")).toBe(card);
    const undoRemaining = TOAST_UNDO_MS - 3000;
    act(() => {
      vi.advanceTimersByTime(undoRemaining - 1);
    });
    expect(screen.getByText("Saved Time")).toBeVisible();
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(screen.queryByText("Saved Time")).not.toBeInTheDocument();
  });

  it("dismisses a status card the observer keeps reporting as clipped", () => {
    vi.useFakeTimers();
    stubObserverRatio(0.5);
    render(<FeedbackToast />);
    act(() =>
      useDawStore.getState().announceStatus("Refresh failed: bad request"),
    );
    act(() => {
      vi.advanceTimersByTime(TOAST_CLIPPED_MAX_MS);
    });
    act(() => {
      vi.advanceTimersByTime(TOAST_MS - 1);
    });
    expect(screen.getByText("Refresh failed: bad request")).toBeVisible();
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(
      screen.queryByText("Refresh failed: bad request"),
    ).not.toBeInTheDocument();
  });

  it("treats a sub-pixel intersection ratio as fully visible", () => {
    vi.useFakeTimers();
    stubObserverRatio(0.97);
    render(<FeedbackToast />);
    act(() => useDawStore.getState().announceStatus("Saved"));
    act(() => {
      vi.advanceTimersByTime(TOAST_MS - 1);
    });
    expect(screen.getByText("Saved")).toBeVisible();
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(screen.queryByText("Saved")).not.toBeInTheDocument();
  });

  it("keeps a card paused when compact and floating presentations both clip it", () => {
    vi.useFakeTimers();
    vi.stubGlobal(
      "IntersectionObserver",
      class {
        callback: (
          entries: { isIntersecting: boolean; intersectionRatio: number }[],
        ) => void;
        constructor(
          callback: (
            entries: { isIntersecting: boolean; intersectionRatio: number }[],
          ) => void,
        ) {
          this.callback = callback;
        }
        observe() {
          this.callback([{ isIntersecting: true, intersectionRatio: 0.5 }]);
        }
        disconnect() {}
      },
    );
    const host = document.createElement("div");
    document.body.append(host);
    const { rerender } = render(<FeedbackToast host={host} />);
    act(() =>
      useDawStore.getState().announceStatus("Removed long workshop recording", {
        undo: entry("host-reorder"),
      }),
    );
    const card = screen
      .getByText("Removed long workshop recording")
      .closest(".ui-toast");
    act(() => {
      vi.advanceTimersByTime(3000);
    });
    host.remove();
    rerender(<FeedbackToast />);
    act(() => {
      vi.advanceTimersByTime(3000);
    });
    expect(
      screen.getByText("Removed long workshop recording").closest(".ui-toast"),
    ).toBe(card);
    expect(screen.getByRole("button", { name: "Undo" })).toBeEnabled();
    expect(undoHistory).not.toHaveBeenCalled();
  });

  it("does not restart an unpaused timer when the presentation changes", () => {
    vi.useFakeTimers();
    const host = document.createElement("div");
    document.body.append(host);
    const { rerender } = render(<FeedbackToast />);
    act(() => useDawStore.getState().announceStatus("Saved"));
    act(() => {
      vi.advanceTimersByTime(3000);
    });
    rerender(<FeedbackToast host={host} />);
    act(() => {
      vi.advanceTimersByTime(2999);
    });
    expect(screen.getByText("Saved")).toBeVisible();
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(screen.queryByText("Saved")).not.toBeInTheDocument();
  });

  beforeEach(() => {
    vi.stubGlobal(
      "IntersectionObserver",
      class {
        constructor(
          callback: (
            entries: { isIntersecting: boolean; intersectionRatio: number }[],
          ) => void,
        ) {
          reportVisibility = (visible) =>
            callback([
              { isIntersecting: visible, intersectionRatio: visible ? 1 : 0.5 },
            ]);
        }
        observe() {
          reportVisibility(true);
        }
        disconnect = disconnect;
      },
    );
    disconnect.mockClear();
    clearRegisteredCommands();
    registerHistoryCommands();
    _resetHistoryMovesForTests();
    vi.mocked(undoHistory).mockReset();
    vi.mocked(undoHistory).mockResolvedValue(null);
    useDawStore.setState({
      projectPath: "/tmp/ep",
      project: minimalProject(),
      guestMode: null,
      shareCapabilities: [],
      feedbackToast: null,
    });
    atHead("host-reorder");
  });

  it("shows each announcement, and Undo undoes exactly the entry the change recorded", async () => {
    const user = userEvent.setup();
    render(<FeedbackToast />);
    act(() => {
      useDawStore
        .getState()
        .announceStatus("Removed Host", { undo: entry("host-reorder") });
    });
    expect(screen.getByText("Removed Host")).toBeVisible();
    await expectNoA11yViolations(document.body);
    const scopeAtPress = activateDocumentScope("/tmp/ep");
    await user.click(screen.getByRole("button", { name: "Undo" }));
    expect(undoHistory).toHaveBeenCalledWith("/tmp/ep", {
      scope: scopeAtPress,
      expectedHeadId: "host-reorder",
    });
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Undone: Removed Host",
    );
    expect(screen.getByText("Undone: Removed Host")).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "Undo" }),
    ).not.toBeInTheDocument();
  });

  it("Undo all undoes every merged edit, newest first", async () => {
    const user = userEvent.setup();
    render(<FeedbackToast />);
    act(() => {
      const say = useDawStore.getState().announceStatus;
      say("Cut to clipboard", { undo: entry("host-reorder"), kind: "cut" });
    });
    atHead("host-reorder");
    act(() => {
      useDawStore
        .getState()
        .announceStatus("Cut to clipboard", { undo: entry("e2"), kind: "cut" });
    });
    atHead("e2");
    expect(screen.getByText("2 cuts")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
    const scope = activateDocumentScope("/tmp/ep");
    await user.click(screen.getByRole("button", { name: "Undo all" }));
    expect(vi.mocked(undoHistory).mock.calls.map((c) => c[1])).toEqual([
      { scope, expectedHeadId: "e2" },
      { scope, expectedHeadId: "host-reorder" },
    ]);
    expect(screen.getByText("Undone: 2 cuts")).toBeVisible();
  });

  it("keeps Undo all on screen while the head walks back through a 3-edit chain", async () => {
    const user = userEvent.setup();
    render(<FeedbackToast />);
    const say = (id: string) =>
      act(() => {
        useDawStore
          .getState()
          .announceStatus("Cut", { undo: entry(id), kind: "cut" });
      });
    say("host-reorder");
    atHead("host-reorder");
    say("e2");
    atHead("e2");
    say("e3");
    atHead("e3");
    const seen: boolean[] = [];
    vi.mocked(undoHistory).mockImplementation(async (_p, opts) => {
      const walk = { e3: "e2", e2: "host-reorder" } as Record<string, string>;
      act(() => atHead(walk[opts.expectedHeadId as string] ?? "base"));
      seen.push(!!screen.queryByRole("button", { name: "Undo all" }));
      return null;
    });
    await user.click(screen.getByRole("button", { name: "Undo all" }));
    expect(undoHistory).toHaveBeenCalledTimes(3);
    expect(seen.slice(0, 2)).toEqual([true, true]);
  });

  it("merges in the real order: the head moves before the producer announces", async () => {
    render(<FeedbackToast />);
    const say = (id: string) =>
      act(() => {
        useDawStore
          .getState()
          .announceStatus("Deleted clip", { undo: entry(id), kind: "delete" });
      });
    say("host-reorder");
    for (const [head, next] of [
      ["host-reorder", "e2"],
      ["e2", "e3"],
    ] as const) {
      act(() => atHead(next));
      await act(async () => {});
      say(next);
      expect(head).toBeTruthy();
    }
    expect(screen.getByText("3 deletes")).toBeVisible();
    expect(screen.getByRole("button", { name: "Undo all" })).toBeEnabled();
  });

  it("Undo all stops at the first refusal and says how far it got", async () => {
    const user = userEvent.setup();
    render(<FeedbackToast />);
    act(() => {
      useDawStore.getState().announceStatus("Deleted clip", {
        undo: entry("host-reorder"),
        kind: "delete",
      });
    });
    atHead("host-reorder");
    act(() => {
      useDawStore
        .getState()
        .announceStatus("Deleted clip", { undo: entry("e2"), kind: "delete" });
    });
    atHead("e2");
    vi.mocked(undoHistory)
      .mockResolvedValueOnce(null)
      .mockRejectedValueOnce(
        new ApiError("Did not undo", "history_stale", 409),
      );
    await user.click(screen.getByRole("button", { name: "Undo all" }));
    expect(undoHistory).toHaveBeenCalledTimes(2);
    expect(useDawStore.getState().statusAnnouncement).toMatch(
      /^Undid 1 of 2\./,
    );
  });

  describe("while this tab's own edit is still saving", () => {
    const STALE = "Can't undo: the project changed since. Nothing was undone.";
    const refuseAsStale = () =>
      vi
        .mocked(undoHistory)
        .mockRejectedValueOnce(
          new ApiError("Did not undo", "history_stale", 409),
        );
    let finish: () => void = () => {};
    let send: Promise<void> = Promise.resolve();
    let endDrain: () => void = () => {};
    let drain: Promise<void> = Promise.resolve();
    afterEach(async () => {
      finish();
      endDrain();
      await Promise.all([send, drain]);
    });
    const startSave = () => {
      send = new Promise<void>((resolve) => {
        finish = resolve;
      });
      act(() => {
        void trackEditSave("/tmp/ep", send);
      });
    };
    const settleSave = async () => {
      await act(async () => {
        finish();
        await send;
      });
    };
    const announce = () =>
      act(() => {
        useDawStore
          .getState()
          .announceStatus("Applied 6, held 4", { undo: entry("host-reorder") });
      });

    it("says why Undo waits and keeps it pressable", async () => {
      render(<FeedbackToast />);
      announce();
      expect(screen.queryByText("Undo ready after save")).toBeNull();
      startSave();
      const undo = screen.getByRole("button", { name: "Undo" });
      expect(undo).toBeEnabled();
      expect(screen.getByText("Undo ready after save")).toBeVisible();
      await expectNoA11yViolations(document.body);
      await settleSave();
      expect(screen.queryByText("Undo ready after save")).toBeNull();
    });

    it("queues a press and runs it once the save settles on the toast's entry", async () => {
      const user = userEvent.setup();
      render(<FeedbackToast />);
      announce();
      startSave();
      await user.click(screen.getByRole("button", { name: "Undo" }));
      expect(undoHistory).not.toHaveBeenCalled();
      expect(screen.getByText("Undo runs after save")).toBeVisible();
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Undo runs after save",
      );
      await settleSave();
      await vi.waitFor(() =>
        expect(undoHistory).toHaveBeenCalledWith(
          "/tmp/ep",
          expect.objectContaining({ expectedHeadId: "host-reorder" }),
        ),
      );
      await vi.waitFor(() =>
        expect(useDawStore.getState().statusAnnouncement).toBe(
          "Undone: Applied 6, held 4",
        ),
      );
    });

    it("waits for an offline drain the same way, and an unrelated send that leaves history alone does not strand it", async () => {
      const user = userEvent.setup();
      render(<FeedbackToast />);
      announce();
      drain = new Promise<void>((resolve) => {
        endDrain = resolve;
      });
      act(() => trackDocumentDrain("/tmp/ep", drain));
      expect(screen.getByText("Undo ready after save")).toBeVisible();
      await user.click(screen.getByRole("button", { name: "Undo" }));
      expect(undoHistory).not.toHaveBeenCalled();
      await act(async () => {
        endDrain();
        await drain;
      });
      await vi.waitFor(() => expect(undoHistory).toHaveBeenCalledTimes(1));
    });

    it("drops a queued press with the reason when a save lands after the toast's edit", async () => {
      const user = userEvent.setup();
      refuseAsStale();
      render(<FeedbackToast />);
      announce();
      startSave();
      await user.click(screen.getByRole("button", { name: "Undo" }));
      act(() => {
        noteSaveLanded(
          "/tmp/ep",
          entry("later-save"),
          activateDocumentScope("/tmp/ep"),
        );
        atHead("later-save", 400);
      });
      await settleSave();
      await vi.waitFor(() =>
        expect(useDawStore.getState().statusAnnouncement).toBe(STALE),
      );
      expect(undoHistory).toHaveBeenCalledTimes(1);
      expect(screen.getByText(STALE)).toBeVisible();
    });

    it("says why on screen when the server refuses a queued press before this tab has seen the peer's edit", async () => {
      const user = userEvent.setup();
      refuseAsStale();
      render(<FeedbackToast />);
      announce();
      startSave();
      await user.click(screen.getByRole("button", { name: "Undo" }));
      await settleSave();
      await vi.waitFor(() =>
        expect(useDawStore.getState().statusAnnouncement).toBe(STALE),
      );
      expect(undoHistory).toHaveBeenCalledTimes(1);
      expect(useDawStore.getState().feedbackToast?.message).toBe(STALE);
      expect(screen.getByText(STALE)).toBeVisible();
      expect(
        screen.queryByRole("button", { name: "Undo" }),
      ).not.toBeInTheDocument();
    });

    it("keeps one Undo for a whole Approve all: the first part's queued press is dropped, the pass toast's Undo takes both parts", async () => {
      const user = userEvent.setup();
      refuseAsStale();
      render(<FeedbackToast />);
      announce();
      startSave();
      await user.click(screen.getByRole("button", { name: "Undo" }));
      act(() => {
        noteSaveLanded(
          "/tmp/ep",
          entry("cut-anyway"),
          activateDocumentScope("/tmp/ep"),
        );
        atHead("cut-anyway", 400);
        useDawStore.getState().announceStatus("Approved 10 pending edits", {
          undo: entry("cut-anyway"),
        });
      });
      await settleSave();
      await vi.waitFor(() =>
        expect(useDawStore.getState().statusAnnouncement).toBe(STALE),
      );
      expect(undoHistory).toHaveBeenCalledTimes(1);
      expect(undoHistory).toHaveBeenLastCalledWith(
        "/tmp/ep",
        expect.objectContaining({ expectedHeadId: "host-reorder" }),
      );
      expect(screen.getByText("Approved 10 pending edits")).toBeVisible();
      await user.click(screen.getByRole("button", { name: "Undo" }));
      expect(undoHistory).toHaveBeenCalledTimes(2);
      expect(undoHistory).toHaveBeenLastCalledWith(
        "/tmp/ep",
        expect.objectContaining({ expectedHeadId: "cut-anyway" }),
      );
    });
  });

  it("keeps Undo through the moment the change is announced before the project shows its head, and drops it once another edit lands", () => {
    render(<FeedbackToast />);
    act(() => {
      useDawStore
        .getState()
        .announceStatus("Restored selection", { undo: entry("restore-entry") });
    });
    expect(screen.getByRole("button", { name: "Undo" })).toBeEnabled();
    act(() => atHead("restore-entry", 400));
    expect(screen.getByRole("button", { name: "Undo" })).toBeEnabled();
    act(() => atHead("agent-cut", 401));
    expect(
      screen.queryByRole("button", { name: "Undo" }),
    ).not.toBeInTheDocument();
  });

  it("drops Undo when an agent edit replaces the head at the 400-entry cap, though the cursor stays put", () => {
    render(<FeedbackToast />);
    act(() => {
      useDawStore
        .getState()
        .announceStatus("Reordered track", { undo: entry("host-reorder") });
    });
    expect(screen.getByRole("button", { name: "Undo" })).toBeEnabled();
    act(() => atHead("agent-cut", 399));
    expect(
      screen.queryByRole("button", { name: "Undo" }),
    ).not.toBeInTheDocument();
    expect(screen.getByText("Reordered track")).toBeVisible();
    expect(undoHistory).not.toHaveBeenCalled();
  });

  it("says plainly that nothing was undone when an agent edit lands before the click", async () => {
    vi.mocked(undoHistory).mockRejectedValueOnce(
      new ApiError("Did not undo", "history_stale", 409),
    );
    const user = userEvent.setup();
    render(<FeedbackToast />);
    act(() => {
      useDawStore
        .getState()
        .announceStatus("Applied tighten hit", { undo: entry("host-reorder") });
    });
    await user.click(screen.getByRole("button", { name: "Undo" }));
    const refused =
      "Can't undo: the project changed since. Nothing was undone.";
    expect(useDawStore.getState().statusAnnouncement).toBe(refused);
    expect(screen.getByText(refused)).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "Undo" }),
    ).not.toBeInTheDocument();
    await expectNoA11yViolations(document.body);
  });

  it("runs onUndone only after Undo moved the head", async () => {
    const onUndone = vi.fn();
    const user = userEvent.setup();
    render(<FeedbackToast />);
    act(() => {
      useDawStore.getState().announceStatus("Cut 2", {
        undo: entry("host-reorder"),
        onUndone,
      });
    });
    await user.click(screen.getByRole("button", { name: "Undo" }));
    expect(undoHistory).toHaveBeenCalled();
    expect(onUndone).toHaveBeenCalledTimes(1);
  });

  it("does not run onUndone when the head moved past the entry", async () => {
    vi.mocked(undoHistory).mockRejectedValueOnce(
      new ApiError("Did not undo", "history_stale", 409),
    );
    const onUndone = vi.fn();
    const user = userEvent.setup();
    render(<FeedbackToast />);
    act(() => {
      useDawStore.getState().announceStatus("Cut 2", {
        undo: entry("host-reorder"),
        onUndone,
      });
    });
    await user.click(screen.getByRole("button", { name: "Undo" }));
    expect(onUndone).not.toHaveBeenCalled();
  });

  it("does not run onUndone when Undo throws", async () => {
    vi.mocked(undoHistory).mockRejectedValueOnce(new Error("offline"));
    const onUndone = vi.fn();
    const user = userEvent.setup();
    render(<FeedbackToast />);
    act(() => {
      useDawStore.getState().announceStatus("Cut 2", {
        undo: entry("host-reorder"),
        onUndone,
      });
    });
    await user.click(screen.getByRole("button", { name: "Undo" }));
    expect(useDawStore.getState().statusAnnouncement).toMatch(/Undo failed/);
    expect(onUndone).not.toHaveBeenCalled();
  });

  it("speaks a quiet status without replacing the toast", () => {
    render(<FeedbackToast />);
    act(() => {
      useDawStore.getState().announceStatus("Guest link copied");
      useDawStore
        .getState()
        .announceStatus("Pipeline: running", { toast: false });
    });
    expect(useDawStore.getState().statusAnnouncement).toBe("Pipeline: running");
    expect(screen.getByText("Guest link copied")).toBeVisible();
    expect(screen.queryByText("Pipeline: running")).not.toBeInTheDocument();
  });

  it.each(["floating", "flow"])(
    "keeps stale-head Undo guarded in %s",
    async (presentation) => {
      const host = document.createElement("div");
      document.body.append(host);
      const user = userEvent.setup();
      render(<FeedbackToast host={presentation === "flow" ? host : null} />);
      act(() =>
        useDawStore
          .getState()
          .announceStatus("Removed Host", { undo: entry("host-reorder") }),
      );
      act(() => atHead("agent-cut"));
      expect(
        screen.queryByRole("button", { name: "Undo" }),
      ).not.toBeInTheDocument();
      expect(undoHistory).not.toHaveBeenCalled();
      act(() =>
        useDawStore
          .getState()
          .announceStatus("Applied hit", { undo: entry("agent-cut") }),
      );
      vi.mocked(undoHistory).mockRejectedValueOnce(
        new ApiError("Did not undo", "history_stale", 409),
      );
      const scopeAtPress = activateDocumentScope("/tmp/ep");
      await user.click(screen.getByRole("button", { name: "Undo" }));
      expect(undoHistory).toHaveBeenCalledWith("/tmp/ep", {
        scope: scopeAtPress,
        expectedHeadId: "agent-cut",
      });
      expect(
        screen.getByText(
          "Can't undo: the project changed since. Nothing was undone.",
        ),
      ).toBeVisible();
      expect(
        screen.queryByRole("button", { name: "Undo" }),
      ).not.toBeInTheDocument();
    },
  );

  it("closes on Dismiss", async () => {
    const user = userEvent.setup();
    render(<FeedbackToast />);
    act(() => {
      useDawStore.getState().announceStatus("Mix preview refreshed");
    });
    await user.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(useDawStore.getState().feedbackToast).toBeNull();
    expect(screen.queryByText("Mix preview refreshed")).not.toBeInTheDocument();
  });

  it("gives an error its own look, holds no internals, and passes axe", async () => {
    const { container } = render(<FeedbackToast />);
    act(() => {
      useDawStore
        .getState()
        .announceStatus(
          "Refresh failed: set PODCAST_MCP_FFMPEG and PODCAST_MCP_FFPROBE to its bin executables.",
          { tone: "error" },
        );
    });
    const card = container.ownerDocument.querySelector(".ui-toast");
    expect(card).toHaveClass("ui-toast--error");
    expect(
      screen.getByText(
        "Refresh failed. Try again, or report a problem from Commands and shortcuts.",
      ),
    ).toBeVisible();
    expect(useDawStore.getState().statusAnnouncement).not.toMatch(/PODCAST/);
    await expectNoA11yViolations(document.body);
    act(() => {
      useDawStore.getState().announceStatus("Mix preview refreshed");
    });
    expect(container.ownerDocument.querySelector(".ui-toast")).not.toHaveClass(
      "ui-toast--error",
    );
  });

  it("shows a toast action with no Undo entry, runs it once and passes axe", async () => {
    const user = userEvent.setup();
    const run = vi.fn();
    render(<FeedbackToast />);
    act(() => {
      useDawStore.getState().announceStatus("Bounced 1 file", {
        action: { label: "Download", run },
      });
    });
    expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
    await expectNoA11yViolations(document.body);
    await user.click(screen.getByRole("button", { name: "Download" }));
    expect(run).toHaveBeenCalledTimes(1);
  });

  it("returns focus from a no-Undo action when the toast is dismissed", async () => {
    const user = userEvent.setup();
    const elsewhere = document.createElement("button");
    elsewhere.textContent = "Elsewhere";
    document.body.append(elsewhere);
    render(<FeedbackToast />);
    act(() => {
      useDawStore.getState().announceStatus("Bounced 1 file", {
        action: { label: "Download", run: vi.fn() },
        returnFocus: () => elsewhere,
      });
    });
    const download = screen.getByRole("button", { name: "Download" });
    act(() => download.focus());
    expect(download).toHaveFocus();
    await user.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(useDawStore.getState().feedbackToast).toBeNull();
    expect(elsewhere).toHaveFocus();
  });

  describe("a history Undo with a reopen step", () => {
    const say = (reopen: unknown) =>
      act(() => {
        useDawStore.getState().announceStatus("Cut 2", {
          undo: entry("host-reorder"),
          reopen: reopen as never,
        });
      });

    it("runs the reopen only after the history Undo moved the head", async () => {
      const calls: string[] = [];
      vi.mocked(undoHistory).mockImplementation(async () => {
        calls.push("undo");
        return null;
      });
      const run = vi.fn(async () => {
        calls.push("reopen");
        return true;
      });
      const user = userEvent.setup();
      render(<FeedbackToast />);
      say({ run, done: "Transcript check reopened" });
      await user.click(screen.getByRole("button", { name: "Undo" }));
      expect(calls).toEqual(["undo", "reopen"]);
      expect(run).toHaveBeenCalledOnce();
    });

    it("does not run the reopen when the history Undo is refused", async () => {
      vi.mocked(undoHistory).mockRejectedValueOnce(
        new ApiError("Did not undo", "history_stale", 409),
      );
      const run = vi.fn(async () => true);
      const user = userEvent.setup();
      render(<FeedbackToast />);
      say({ run, done: "Transcript check reopened" });
      await user.click(screen.getByRole("button", { name: "Undo" }));
      expect(run).not.toHaveBeenCalled();
      expect(useDawStore.getState().feedbackToast?.tone).toBe("error");
    });

    it("does not run the reopen when the history Undo throws", async () => {
      vi.mocked(undoHistory).mockRejectedValueOnce(new Error("offline"));
      const run = vi.fn(async () => true);
      const user = userEvent.setup();
      render(<FeedbackToast />);
      say({ run, done: "Transcript check reopened" });
      await user.click(screen.getByRole("button", { name: "Undo" }));
      expect(run).not.toHaveBeenCalled();
    });

    it("announces the reopen as done once it succeeds", async () => {
      const user = userEvent.setup();
      render(<FeedbackToast />);
      say({ run: async () => true, done: "Transcript check reopened" });
      await user.click(screen.getByRole("button", { name: "Undo" }));
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Transcript check reopened",
      );
    });

    it("shows the reason a refused reopen gives as an error after the history Undo ran", async () => {
      const user = userEvent.setup();
      render(<FeedbackToast />);
      say({
        run: async () => "The check changed since, so it stays as it is.",
        done: "Transcript check reopened",
      });
      await user.click(screen.getByRole("button", { name: "Undo" }));
      expect(undoHistory).toHaveBeenCalledOnce();
      expect(useDawStore.getState().feedbackToast).toMatchObject({
        message: "The check changed since, so it stays as it is.",
        tone: "error",
      });
    });

    it("names a thrown reopen as an error after the history Undo ran", async () => {
      const user = userEvent.setup();
      render(<FeedbackToast />);
      say({
        run: async () => {
          throw new Error("offline");
        },
        done: "Transcript check reopened",
      });
      await user.click(screen.getByRole("button", { name: "Undo" }));
      expect(undoHistory).toHaveBeenCalledOnce();
      expect(useDawStore.getState().feedbackToast).toMatchObject({
        tone: "error",
      });
      expect(useDawStore.getState().feedbackToast?.message).toMatch(/offline/);
    });

    it("never merges into or with a standing toast of the same kind", () => {
      const store = useDawStore.getState();
      store.announceStatus("Cut", { undo: entry("host-reorder"), kind: "cut" });
      atHead("host-reorder");
      const reopen = { run: async () => true, done: "Reopened" };
      useDawStore.getState().announceStatus("Cut", {
        undo: entry("e2"),
        kind: "cut",
        reopen,
      });
      atHead("e2");
      const standing = useDawStore.getState().feedbackToast;
      expect(standing?.merged).toBeNull();
      expect(standing?.message).toBe("Cut");
      expect(standing?.reopen).toBe(reopen);
      useDawStore.getState().announceStatus("Cut", {
        undo: entry("e3"),
        kind: "cut",
      });
      expect(useDawStore.getState().feedbackToast?.merged).toBeNull();
    });
  });

  it("runs a reverse Undo for a change History does not record, then says it is done", async () => {
    const user = userEvent.setup();
    const run = vi.fn(async () => true);
    render(<FeedbackToast />);
    act(() => {
      useDawStore.getState().announceStatus("Resolved comment at 0:12", {
        reverse: { run, done: "Comment reopened" },
      });
    });
    await user.click(screen.getByRole("button", { name: "Undo" }));
    expect(run).toHaveBeenCalledOnce();
    expect(useDawStore.getState().statusAnnouncement).toBe("Comment reopened");
  });

  it("says nothing was undone when a reverse Undo declines", async () => {
    const user = userEvent.setup();
    render(<FeedbackToast />);
    act(() => {
      useDawStore.getState().announceStatus("Resolved comment at 0:12", {
        reverse: { run: async () => false, done: "Comment reopened" },
      });
    });
    await user.click(screen.getByRole("button", { name: "Undo" }));
    expect(useDawStore.getState().feedbackToast).toMatchObject({
      message: "Can't undo: the project changed since. Nothing was undone.",
      tone: "error",
    });
  });

  it("shows the reason a reverse Undo gives when it is refused", async () => {
    const user = userEvent.setup();
    render(<FeedbackToast />);
    act(() => {
      useDawStore.getState().announceStatus("Link stopped.", {
        reverse: { run: async () => "Too late to undo.", done: "Restored" },
      });
    });
    await user.click(screen.getByRole("button", { name: "Undo" }));
    expect(useDawStore.getState().feedbackToast).toMatchObject({
      message: "Too late to undo.",
      tone: "error",
    });
  });

  it("stays up for the dwell a toast asks for instead of the usual Undo dwell", () => {
    vi.useFakeTimers();
    render(<FeedbackToast />);
    act(() => {
      useDawStore.getState().announceStatus("Link stopped.", {
        dwellMs: 4000,
        reverse: { run: async () => true, done: "Restored" },
      });
    });
    act(() => {
      vi.advanceTimersByTime(3900);
    });
    expect(useDawStore.getState().feedbackToast).not.toBeNull();
    act(() => {
      vi.advanceTimersByTime(200);
    });
    expect(useDawStore.getState().feedbackToast).toBeNull();
  });

  it("names a failed reverse Undo as an error", async () => {
    const user = userEvent.setup();
    render(<FeedbackToast />);
    act(() => {
      useDawStore.getState().announceStatus("Resolved comment at 0:12", {
        reverse: {
          run: async () => {
            throw new Error("Unknown comment");
          },
          done: "Comment reopened",
        },
      });
    });
    await user.click(screen.getByRole("button", { name: "Undo" }));
    expect(useDawStore.getState().feedbackToast).toMatchObject({
      message: "Undo failed: Unknown comment",
      tone: "error",
    });
  });

  it("gives a guest whose Undo fails a step that a guest can take", async () => {
    window.history.replaceState({}, "", "/r/tok");
    try {
      vi.mocked(undoHistory).mockRejectedValueOnce(new Error("internal error"));
      const user = userEvent.setup();
      render(<FeedbackToast />);
      act(() => {
        useDawStore
          .getState()
          .announceStatus("Cut 2", { undo: entry("host-reorder") });
      });
      await user.click(screen.getByRole("button", { name: "Undo" }));
      const said = useDawStore.getState().statusAnnouncement;
      expect(said).toMatch(/Try again in a moment\.$/);
      expect(said).not.toMatch(/Commands and shortcuts/);
    } finally {
      window.history.replaceState({}, "", "/");
    }
  });

  it.each([
    [
      "endGestureFeedback",
      (s: ReturnType<typeof useDawStore.getState>) => s.endGestureFeedback(),
    ],
  ])(
    "a gesture message clears on %s, and a result does not",
    (_name, leave) => {
      const store = useDawStore.getState();
      store.announceStatus("Clip armed: drag sideways to move it", {
        gesture: true,
      });
      expect(useDawStore.getState().feedbackToast?.gesture).toBe(true);
      leave(useDawStore.getState());
      expect(useDawStore.getState().feedbackToast).toBeNull();
      useDawStore.getState().announceStatus("Trim saved");
      leave(useDawStore.getState());
      expect(useDawStore.getState().feedbackToast?.message).toBe("Trim saved");
    },
  );

  describe("returnFocus", () => {
    function panelAndElsewhere() {
      const panel = document.createElement("div");
      panel.tabIndex = -1;
      const elsewhere = document.createElement("button");
      elsewhere.textContent = "Elsewhere";
      document.body.append(panel, elsewhere);
      return { panel, elsewhere };
    }
    const resolved = (
      panel: HTMLElement | null,
      run: () => Promise<boolean> = async () => true,
    ) =>
      useDawStore.getState().announceStatus("Resolved comment", {
        reverse: { run, done: "Comment reopened" },
        returnFocus: () => panel,
      });

    it("focuses the panel after Undo", async () => {
      const { panel } = panelAndElsewhere();
      render(<FeedbackToast />);
      act(() => resolved(panel));
      await userEvent
        .setup()
        .click(screen.getByRole("button", { name: "Undo" }));
      expect(panel).toHaveFocus();
    });

    it("does not steal focus after Undo when the person moved on", async () => {
      const { panel, elsewhere } = panelAndElsewhere();
      let finish: (value: boolean) => void = () => {};
      render(<FeedbackToast />);
      act(() =>
        resolved(
          panel,
          () =>
            new Promise<boolean>((resolve) => {
              finish = resolve;
            }),
        ),
      );
      fireEvent.click(screen.getByRole("button", { name: "Undo" }));
      act(() => elsewhere.focus());
      await act(async () => finish(true));
      expect(elsewhere).toHaveFocus();
    });

    it("focuses the panel when Dismiss closes the toast with focus inside", async () => {
      const { panel } = panelAndElsewhere();
      render(<FeedbackToast />);
      act(() => resolved(panel));
      const dismiss = screen.getByRole("button", { name: "Dismiss" });
      act(() => dismiss.focus());
      await userEvent.setup().keyboard("{Enter}");
      expect(panel).toHaveFocus();
    });

    it("leaves focus alone when Dismiss is pressed from elsewhere", () => {
      const { panel, elsewhere } = panelAndElsewhere();
      render(<FeedbackToast />);
      act(() => resolved(panel));
      act(() => elsewhere.focus());
      fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
      expect(elsewhere).toHaveFocus();
    });

    it("leaves focus alone when the toast expires", () => {
      vi.useFakeTimers();
      const { panel, elsewhere } = panelAndElsewhere();
      render(<FeedbackToast />);
      act(() => resolved(panel));
      act(() => elsewhere.focus());
      act(() => {
        vi.advanceTimersByTime(TOAST_UNDO_MS);
      });
      expect(useDawStore.getState().feedbackToast).toBeNull();
      expect(elsewhere).toHaveFocus();
    });

    it("does not fail when the panel is gone", async () => {
      const detached = document.createElement("div");
      render(<FeedbackToast />);
      act(() => resolved(detached));
      const user = userEvent.setup();
      await user.click(screen.getByRole("button", { name: "Undo" }));
      act(() => resolved(null));
      const dismiss = screen.getByRole("button", { name: "Dismiss" });
      act(() => dismiss.focus());
      await user.keyboard("{Enter}");
      expect(useDawStore.getState().feedbackToast).toBeNull();
    });

    it("forgets the panel once a toast without one replaces it", async () => {
      const { panel } = panelAndElsewhere();
      render(<FeedbackToast />);
      act(() => resolved(panel));
      act(() => useDawStore.getState().announceStatus("Saved"));
      const dismiss = screen.getByRole("button", { name: "Dismiss" });
      act(() => dismiss.focus());
      await userEvent.setup().keyboard("{Enter}");
      expect(panel).not.toHaveFocus();
    });
  });

  describe("after the head steps back on the real history shape", () => {
    const ids = ["s0", "render", "approve"];
    const real = (head: string) => {
      const project = useDawStore.getState().project ?? minimalProject();
      const entries = ids.map((id, index) => ({
        index,
        id: entry(id),
        label: id,
        current: id === head,
      }));
      useDawStore.setState({
        project: {
          ...project,
          history: {
            ...project.history,
            head_id: entry(head),
            can_undo: true,
            entries,
            groups: entries.map((e) => ({
              kind: "snapshot",
              index: e.index,
              id: e.id,
              label: e.label,
            })),
          },
        },
      });
    };

    it("reads Undone on Ctrl+Z, speaks once, and returns on Redo", () => {
      render(<FeedbackToast />);
      real("approve");
      act(() => {
        useDawStore.getState().announceStatus("Approved 1 pending edit", {
          undo: entry("approve"),
        });
      });
      act(() => real("render"));
      expect(screen.getByText("Undone: Approved 1 pending edit")).toBeVisible();
      expect(screen.getByRole("button", { name: "Dismiss" })).toBeVisible();
      expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
      expect(
        useDawStore
          .getState()
          .statusAnnouncement.match(/Undone: Approved 1 pending edit/g),
      ).toHaveLength(1);
      act(() => real("approve"));
      expect(screen.getByText("Approved 1 pending edit")).toBeVisible();
    });

    it("shows and speaks a bare Undone for a message that carries its own instruction", () => {
      render(<FeedbackToast />);
      real("approve");
      act(() => {
        useDawStore
          .getState()
          .announceStatus("Range cut applied. Use Undo to restore it.", {
            undo: entry("approve"),
          });
      });
      act(() => real("render"));
      expect(screen.getByText("Undone.")).toBeVisible();
      expect(useDawStore.getState().statusAnnouncement).toBe("Undone.");
    });

    it("keeps a retired toast readable for a normal dwell after its Undo had lapsed", () => {
      vi.useFakeTimers();
      const longer = ["s0", "render", "approve", "later"];
      const at = (head: string, ids: string[]) => {
        const project = useDawStore.getState().project ?? minimalProject();
        useDawStore.setState({
          project: {
            ...project,
            history: {
              ...project.history,
              head_id: entry(head),
              entries: ids.map((id, index) => ({
                index,
                id: entry(id),
                label: id,
                current: id === head,
              })),
              groups: [],
            },
          },
        });
      };
      render(<FeedbackToast />);
      real("render");
      act(() => {
        useDawStore.getState().announceStatus("Approved 1 pending edit", {
          undo: entry("approve"),
        });
      });
      act(() => real("approve"));
      act(() => at("later", longer));
      expect(useDawStore.getState().feedbackToast?.undo).toBeNull();
      act(() => {
        vi.advanceTimersByTime(TOAST_MS - 1000);
      });
      act(() => at("s0", longer));
      expect(screen.getByText("Undone: Approved 1 pending edit")).toBeVisible();
      act(() => {
        vi.advanceTimersByTime(TOAST_MS - 1000);
      });
      expect(screen.getByText("Undone: Approved 1 pending edit")).toBeVisible();
      act(() => {
        vi.advanceTimersByTime(1000);
      });
      expect(
        screen.queryByText("Undone: Approved 1 pending edit"),
      ).not.toBeInTheDocument();
    });

    it("keeps its text when the entry is missing from entries", () => {
      render(<FeedbackToast />);
      real("approve");
      act(() => {
        useDawStore
          .getState()
          .announceStatus("Approved 1 pending edit", { undo: entry("gone") });
      });
      act(() => real("render"));
      expect(screen.queryByText(/^Undone:/)).toBeNull();
    });
  });

  describe("after the head steps back", () => {
    const one = [{ before: "e0", after: "e1" }];
    const chain = [
      { before: "e0", after: "e1" },
      { before: "e1", after: "e2" },
      { before: "e2", after: "e3" },
    ];
    const approve = (groups = one) => {
      atHead("e1", 399, groups);
      act(() => {
        useDawStore
          .getState()
          .announceStatus("Approved 1 pending edit", { undo: entry("e1") });
      });
    };

    it("reads Undone when Ctrl+Z moved the head back from the toast's entry", () => {
      render(<FeedbackToast />);
      approve();
      expect(screen.getByText("Approved 1 pending edit")).toBeVisible();
      act(() => atHead("e0", 398, one));
      expect(screen.getByText("Undone: Approved 1 pending edit")).toBeVisible();
      expect(screen.getByRole("button", { name: "Dismiss" })).toBeVisible();
      expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
    });

    it("returns to its own text when Redo brings the head back", () => {
      render(<FeedbackToast />);
      approve();
      act(() => atHead("e0", 398, one));
      expect(screen.getByText("Undone: Approved 1 pending edit")).toBeVisible();
      act(() => atHead("e1", 399, one));
      expect(screen.getByText("Approved 1 pending edit")).toBeVisible();
      expect(screen.queryByText(/^Undone:/)).toBeNull();
    });

    it("keeps its text when a new edit lands on top of the entry", () => {
      render(<FeedbackToast />);
      approve();
      act(() => atHead("e2", 400, [...one, { before: "e1", after: "e2" }]));
      expect(screen.getByText("Approved 1 pending edit")).toBeVisible();
      expect(screen.queryByText(/^Undone:/)).toBeNull();
    });

    it("retires a merged toast only once its oldest entry is undone", () => {
      render(<FeedbackToast />);
      const say = (id: string) =>
        act(() => {
          useDawStore.getState().announceStatus("Cut to clipboard", {
            undo: entry(id),
            kind: "cut",
          });
        });
      atHead("e1", 399, chain);
      say("e1");
      atHead("e2", 399, chain);
      say("e2");
      atHead("e3", 399, chain);
      say("e3");
      expect(screen.getByText("3 cuts")).toBeVisible();
      act(() => atHead("e0", 399, chain));
      expect(screen.getByText("Undone: 3 cuts")).toBeVisible();
    });

    it("leaves a toast with no undo alone, error or not", () => {
      render(<FeedbackToast />);
      atHead("e1", 399, one);
      act(() => useDawStore.getState().announceStatus("Saved"));
      act(() => atHead("e0", 398, one));
      expect(screen.getByText("Saved")).toBeVisible();
      act(() =>
        useDawStore
          .getState()
          .announceStatus("Refresh failed", { tone: "error" }),
      );
      const before = document.querySelector(".ui-toast")?.textContent;
      act(() => atHead("e1", 399, one));
      act(() => atHead("e0", 398, one));
      expect(document.querySelector(".ui-toast")?.textContent).toBe(before);
      expect(screen.queryByText(/^Undone:/)).toBeNull();
    });

    it("never guesses when no history group names the entry", () => {
      render(<FeedbackToast />);
      approve([]);
      act(() => atHead("e0", 398, []));
      expect(screen.getByText("Approved 1 pending edit")).toBeVisible();
      expect(screen.queryByText(/^Undone:/)).toBeNull();
    });

    it("speaks Undone once, leaves focus alone and passes axe", async () => {
      const elsewhere = document.createElement("button");
      elsewhere.textContent = "Elsewhere";
      document.body.append(elsewhere);
      const { rerender } = render(<FeedbackToast />);
      approve();
      act(() => elsewhere.focus());
      const seq = useDawStore.getState().statusAnnouncementSeq;
      act(() => atHead("e0", 398, one));
      rerender(<FeedbackToast />);
      act(() => atHead("e0", 397, one));
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Undone: Approved 1 pending edit",
      );
      expect(useDawStore.getState().statusAnnouncementSeq).toBe(seq + 1);
      expect(elsewhere).toHaveFocus();
      await expectNoA11yViolations(document.body);
    });

    it("still ends one Undone toast when the Undo button does the undoing", async () => {
      vi.mocked(undoHistory).mockImplementation(async () => {
        act(() => atHead("e0", 398, one));
        return null;
      });
      const user = userEvent.setup();
      render(<FeedbackToast />);
      approve();
      await user.click(screen.getByRole("button", { name: "Undo" }));
      expect(screen.getByText("Undone: Approved 1 pending edit")).toBeVisible();
      expect(screen.queryByText(/^Undone: Undone:/)).toBeNull();
    });
  });

  describe("on the real history shape, beyond the first Ctrl+Z", () => {
    const real = (head: string, ids: string[]) => {
      const project = useDawStore.getState().project ?? minimalProject();
      const entries = ids.map((id, index) => ({
        index,
        id: entry(id),
        label: id,
        current: id === head,
      }));
      useDawStore.setState({
        project: {
          ...project,
          history: {
            ...project.history,
            head_id: entry(head),
            can_undo: true,
            entries,
            groups: entries.map((e) => ({
              kind: "snapshot",
              index: e.index,
              id: e.id,
              label: e.label,
            })),
          },
        },
      });
    };
    const base = ["s0", "e1"];

    it("offers no Undo after Ctrl+Z when the toast was announced before the head showed its edit", () => {
      render(<FeedbackToast />);
      real("s0", ["s0"]);
      act(() => {
        useDawStore
          .getState()
          .announceStatus("Approved 1 pending edit", { undo: entry("e1") });
      });
      act(() => real("e1", base));
      expect(screen.getByRole("button", { name: "Undo" })).toBeEnabled();
      act(() => real("s0", base));
      expect(screen.getByText("Undone: Approved 1 pending edit")).toBeVisible();
      expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
      expect(screen.getByRole("button", { name: "Dismiss" })).toBeVisible();
    });

    it("offers no action after Ctrl+Z on a retired toast", () => {
      render(<FeedbackToast />);
      real("s0", ["s0"]);
      act(() => {
        useDawStore.getState().announceStatus("Cut all", {
          undo: entry("e1"),
          action: { label: "Cut all", run: vi.fn() },
        });
      });
      act(() => real("e1", base));
      act(() => real("s0", base));
      expect(screen.getByText("Undone: Cut all")).toBeVisible();
      expect(screen.queryByRole("button", { name: "Cut all" })).toBeNull();
    });

    it("stays Undone when a new edit discards the redo branch", () => {
      render(<FeedbackToast />);
      real("e1", base);
      act(() => {
        useDawStore
          .getState()
          .announceStatus("Approved 1 pending edit", { undo: entry("e1") });
      });
      act(() => real("s0", base));
      expect(screen.getByText("Undone: Approved 1 pending edit")).toBeVisible();
      act(() => real("e2", ["s0", "e2"]));
      expect(screen.getByText("Undone: Approved 1 pending edit")).toBeVisible();
    });

    it("stays Undone, and speaks once, while the history is empty", () => {
      render(<FeedbackToast />);
      real("e1", base);
      act(() => {
        useDawStore
          .getState()
          .announceStatus("Approved 1 pending edit", { undo: entry("e1") });
      });
      act(() => real("s0", base));
      const seq = useDawStore.getState().statusAnnouncementSeq;
      act(() => real("s0", []));
      expect(screen.getByText("Undone: Approved 1 pending edit")).toBeVisible();
      act(() => real("s0", base));
      expect(screen.getByText("Undone: Approved 1 pending edit")).toBeVisible();
      expect(useDawStore.getState().statusAnnouncementSeq).toBe(seq);
    });

    it("returns to its own text on Redo after a discarded branch was latched", () => {
      render(<FeedbackToast />);
      real("e1", base);
      act(() => {
        useDawStore
          .getState()
          .announceStatus("Approved 1 pending edit", { undo: entry("e1") });
      });
      act(() => real("s0", base));
      act(() => real("e1", base));
      expect(screen.getByText("Approved 1 pending edit")).toBeVisible();
    });

    it("reads Undone when the head is the root, before every entry", () => {
      render(<FeedbackToast />);
      real("e1", base);
      act(() => {
        useDawStore
          .getState()
          .announceStatus("Approved 1 pending edit", { undo: entry("e1") });
      });
      act(() => real("root", base));
      expect(screen.getByText("Undone: Approved 1 pending edit")).toBeVisible();
    });

    it("drops a merged toast after a partial walk-back instead of offering an Undo all that fails", () => {
      render(<FeedbackToast />);
      const ids = ["s0", "e1", "e2", "e3"];
      real("e1", ids);
      for (const id of ["e1", "e2", "e3"]) {
        real(id, ids);
        act(() => {
          useDawStore.getState().announceStatus("Cut to clipboard", {
            undo: entry(id),
            kind: "cut",
          });
        });
      }
      expect(screen.getByText("3 cuts")).toBeVisible();
      act(() => real("e2", ids));
      expect(screen.queryByText("3 cuts")).toBeNull();
      expect(screen.queryByRole("button", { name: "Undo all" })).toBeNull();
    });

    it("still reads Undone: 3 cuts when the head jumps to before the oldest", () => {
      render(<FeedbackToast />);
      const ids = ["s0", "e1", "e2", "e3"];
      for (const id of ["e1", "e2", "e3"]) {
        real(id, ids);
        act(() => {
          useDawStore.getState().announceStatus("Cut to clipboard", {
            undo: entry(id),
            kind: "cut",
          });
        });
      }
      act(() => real("s0", ids));
      expect(screen.getByText("Undone: 3 cuts")).toBeVisible();
      expect(screen.queryByRole("button", { name: "Undo all" })).toBeNull();
    });
  });
});

setProjectAnnotations(preview);

afterEach(() => {
  for (const canvas of document.querySelectorAll("[data-story-canvas]"))
    canvas.remove();
});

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

const toastStories = composeStories(stories);

describe("FeedbackToast over the stage frame", () => {
  // jsdom has no layout: every observed element counts as fully on screen.
  beforeEach(() =>
    vi.stubGlobal(
      "IntersectionObserver",
      class {
        callback: IntersectionObserverCallback;
        constructor(callback: IntersectionObserverCallback) {
          this.callback = callback;
        }
        observe() {
          this.callback(
            [
              { isIntersecting: true, intersectionRatio: 1 },
            ] as IntersectionObserverEntry[],
            this as unknown as IntersectionObserver,
          );
        }
        disconnect() {}
      },
    ),
  );
  afterEach(() => vi.unstubAllGlobals());

  it.each([
    ["Success", "Cut 3 words from Tomas"],
    ["WithUndo", "Trimmed Mira"],
    ["Failure", "Could not save that edit. Try again."],
    ["PhoneAbovePlayer", "Cut 3 words from Tomas"],
  ] as const)("%s shows its message", async (name, message) => {
    await show(toastStories[name]);
    expect(await screen.findByText(message)).toBeVisible();
  });

  it("offers Undo for a reversible message", async () => {
    await show(toastStories.LinkStopped);
    expect(await screen.findByText("Link stopped.")).toBeVisible();
    expect(
      await screen.findByText("Undo", { selector: "button" }),
    ).toBeVisible();
  });

  it("offers Undo all for merged cuts", async () => {
    await show(toastStories.MergedCuts);
    expect(await screen.findByText("3 cuts")).toBeVisible();
    expect(
      await screen.findByRole("button", { name: "Undo all" }),
    ).toBeVisible();
  });

  it("offers the action and Undo on a cut", async () => {
    await show(toastStories.Cut);
    expect(
      await screen.findByText('Cut "you know" · 0.8 s · 2 more like it'),
    ).toBeVisible();
    expect(
      await screen.findByRole("button", { name: "Cut all" }),
    ).toBeVisible();
    const card = await screen.findByRole("region", {
      name: "Status messages",
    });
    expect(
      await within(card).findByRole("button", { name: "Undo" }),
    ).toBeVisible();
  });

  it.each([
    "WordListOffer",
    "WordListOfferPhone",
    "WordListOfferPhone390",
  ] as const)("%s orders the offer before Undo and Dismiss", async (name) => {
    await show(toastStories[name]);
    expect(await screen.findByText("Text fixed: Wazzu")).toBeVisible();
    const card = await screen.findByRole("region", {
      name: "Status messages",
    });
    expect(
      within(card)
        .getAllByRole("button")
        .map((button) => button.textContent),
    ).toEqual(["Add to word list", "Undo", "Dismiss"]);
  });

  it("names the undo of a word added to the list", async () => {
    await show(toastStories.WordListAdded);
    expect(
      await screen.findByText(
        "Added \u201cWazzu\u201d to this episode's word list",
      ),
    ).toBeVisible();
    expect(
      await screen.findByRole("button", { name: "Undo add to word list" }),
    ).toBeVisible();
  });

  it("offers removing a word that stays listed", async () => {
    await show(toastStories.WordListStillListed);
    expect(
      await screen.findByRole("button", { name: "Remove from word list" }),
    ).toBeVisible();
  });
});
