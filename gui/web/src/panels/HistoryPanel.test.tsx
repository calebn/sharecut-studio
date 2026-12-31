import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { StrictMode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import { loadCorrectionReport, loadHistoryDiff } from "../api";
import { executePointerCommand } from "../commands/pointer";
import { useDawStore } from "../state/dawStore";
import { DawProvider } from "../state/store";
import { expectNoA11yViolations } from "../test/a11y";
import { expectTip } from "../test/expectTip";
import { minimalProject, sampleTrack } from "../test/fixtures";
import {
  HISTORY_ROOT_ID,
  type HistoryDiff,
  type HistoryEntryId,
  type HistoryEntryView,
  type HistoryGroup,
} from "../types/project";
import { historyGroupKey } from "../utils/historyGroupKey";
import { HistoryPanel } from "./HistoryPanel";
import * as stories from "./HistoryPanel.stories";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  loadHistoryDiff: vi.fn(),
  loadCorrectionReport: vi.fn(),
}));

vi.mock("../commands/pointer", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../commands/pointer")>()),
  executePointerCommand: vi.fn(),
}));

function historyProject(count: number) {
  const groups: HistoryGroup[] = Array.from({ length: count }, (_, i) => ({
    kind: "mutation",
    label: `edit ${i}`,
    title: `edit ${i}`,
    before_index: 2 * i,
    after_index: 2 * i + 1,
    before_id: `before-${i}`,
    after_id: `after-${i}`,
  }));
  return minimalProject({
    history: {
      cursor: 0,
      head_id: HISTORY_ROOT_ID,
      can_undo: true,
      can_redo: false,
      groups,
    },
  });
}

const rowAt = (container: HTMLElement, index: number) =>
  container.querySelector<HTMLElement>(`[data-history-index="${index}"]`);

describe("historyGroupKey", () => {
  it("keys on entry ids and falls back to indexes", () => {
    expect(
      historyGroupKey(
        { kind: "mutation", before_index: 0, after_index: 1, after_id: "x" },
        0,
      ),
    ).toBe("m-x");
    expect(
      historyGroupKey({ kind: "mutation", before_index: 0, after_index: 1 }, 0),
    ).toBe("m-0-1");
    expect(historyGroupKey({ kind: "snapshot", index: 3, id: "s1" }, 0)).toBe(
      "s-s1",
    );
    expect(historyGroupKey({ kind: "snapshot", index: 3 }, 0)).toBe("s-3");
    expect(historyGroupKey({ kind: "snapshot" }, 7)).toBe("s-7");
  });
});

describe("HistoryPanel", () => {
  beforeEach(() => {
    useDawStore.getState().hydrate("/tmp/p.json", null);
  });

  it("hides the step count and marks the list busy until groups hydrate", () => {
    const project = minimalProject({
      meta: {
        name: "Test Episode",
        workspace_dir: "/tmp/test",
        hydration: { transcript_words: false, history_groups: false },
      },
    });
    render(
      <DawProvider projectPath="/tmp/p.json" initialProject={project}>
        <HistoryPanel />
      </DawProvider>,
    );
    expect(screen.getByText("Loading history…")).toBeTruthy();
    expect(
      screen.getByText("Loading history…").closest(".history-list"),
    ).toBeNull();
    expect(screen.queryByText(/0 steps/)).toBeNull();
    expect(document.querySelector(".history-list")).toHaveAttribute(
      "aria-busy",
      "true",
    );
  });
});

describe("HistoryPanel authors", () => {
  beforeEach(() => {
    useDawStore.getState().hydrate("/tmp/p.json", null);
  });

  it("names the guest, and the assistant on a guest's link, that made a step", () => {
    const project = historyProject(4);
    const writers = [
      { agent: null, guest: "Maya" },
      { agent: null, guest: "a guest" },
      { agent: "agent", guest: "Maya" },
      { agent: null, guest: null },
    ];
    const groups = project.history.groups.map((g, i) => ({
      ...g,
      ...writers[i],
    }));
    render(
      <DawProvider
        projectPath="/tmp/p.json"
        initialProject={{ ...project, history: { ...project.history, groups } }}
      >
        <HistoryPanel />
      </DawProvider>,
    );
    expect(screen.getAllByText(/^by /).map((tag) => tag.textContent)).toEqual([
      "by Maya",
      "by a guest",
      "by AI assistant for Maya",
    ]);
  });

  it("names the agent that wrote a step and leaves a person's step unlabelled", () => {
    const project = historyProject(4);
    const groups = project.history.groups.map((g, i) => ({
      ...g,
      agent: ["claude-code", "windsurf", "agent", null][i],
    }));
    render(
      <DawProvider
        projectPath="/tmp/p.json"
        initialProject={{ ...project, history: { ...project.history, groups } }}
      >
        <HistoryPanel />
      </DawProvider>,
    );
    expect(screen.getByText("by Claude Code")).toBeTruthy();
    expect(screen.getByText("by AI assistant (windsurf)")).toBeTruthy();
    expect(screen.getByText("by AI assistant")).toBeTruthy();
    expect(screen.getAllByText(/^by /)).toHaveLength(3);
  });
});

describe("HistoryPanel list", () => {
  beforeEach(() => {
    useDawStore.getState().hydrate("/tmp/p.json", null);
  });

  afterEach(() => {
    vi.mocked(loadHistoryDiff).mockReset();
    vi.mocked(loadCorrectionReport).mockReset();
    vi.mocked(executePointerCommand).mockReset();
  });

  function deferredDiffs() {
    const resolvers: ((d: HistoryDiff) => void)[] = [];
    vi.mocked(loadHistoryDiff).mockImplementation(
      () => new Promise<HistoryDiff>((resolve) => resolvers.push(resolve)),
    );
    return resolvers;
  }
  const diffOf = (line: string) =>
    ({ summary: [line], diff: {}, to_label: `after step of ${line}` }) as never;
  const renderList = () =>
    render(
      <DawProvider projectPath="/tmp/p.json" initialProject={historyProject(5)}>
        <HistoryPanel />
      </DawProvider>,
    );

  const replaceGroupAfterId = (index: number, afterId: string) =>
    act(() => {
      const project = useDawStore.getState().project!;
      const groups = project.history.groups.map((g, i) =>
        i === index ? { ...g, after_id: afterId } : g,
      );
      useDawStore
        .getState()
        .setProject({ ...project, history: { ...project.history, groups } });
    });

  it("loads the report for the selected correction step only on request", async () => {
    const project = historyProject(2);
    project.history.groups = project.history.groups.map((group, index) => ({
      ...group,
      operation: "precorrect_transcript",
      params: { command_id: `edit-${index}` },
    }));
    vi.mocked(loadHistoryDiff).mockResolvedValue(diffOf("corrected"));
    vi.mocked(loadCorrectionReport).mockResolvedValue({
      report_status: "available",
      report: { glossary: { count: 7 } },
    });
    const { container } = render(
      <DawProvider projectPath="/tmp/p.json" initialProject={project}>
        <HistoryPanel />
      </DawProvider>,
    );
    fireEvent.click(rowAt(container, 0)!);
    await screen.findByText("corrected");
    expect(loadCorrectionReport).not.toHaveBeenCalled();
    fireEvent.click(
      screen.getByRole("button", { name: "Show correction report" }),
    );
    await screen.findByRole("button", { name: "Hide correction report" });
    expect(loadCorrectionReport).toHaveBeenCalledWith("/tmp/p.json", "edit-0");
    fireEvent.click(rowAt(container, 1)!);
    await screen.findByRole("button", { name: "Show correction report" });
    expect(loadCorrectionReport).toHaveBeenCalledTimes(1);
    expect(screen.queryByText(/glossary/)).toBeNull();
    fireEvent.click(
      screen.getByRole("button", { name: "Show correction report" }),
    );
    await screen.findByRole("button", { name: "Hide correction report" });
    expect(loadCorrectionReport).toHaveBeenLastCalledWith(
      "/tmp/p.json",
      "edit-1",
    );
  });

  it("ignores a pending diff failure after unmount in StrictMode", async () => {
    let rejectDiff!: (error: Error) => void;
    vi.mocked(loadHistoryDiff)
      .mockImplementationOnce(
        () =>
          new Promise<HistoryDiff>((_resolve, reject) => {
            rejectDiff = reject;
          }),
      )
      .mockResolvedValueOnce(diffOf("fresh change"));
    const renderStrictPanel = () =>
      render(
        <StrictMode>
          <DawProvider
            projectPath="/tmp/p.json"
            initialProject={historyProject(5)}
          >
            <HistoryPanel />
          </DawProvider>
        </StrictMode>,
      );

    const original = renderStrictPanel();
    fireEvent.click(rowAt(original.container, 0)!);
    expect(screen.getByText("Loading…")).toBeVisible();
    expect(loadHistoryDiff).toHaveBeenCalledTimes(1);
    original.unmount();

    const reopened = renderStrictPanel();
    const error = new Error();
    // React discards a write after unmount. Observe the error formatting instead
    // so the test also fails if the stale callback reaches the write.
    const readMessage = vi.fn(() => "closed panel failure");
    Object.defineProperty(error, "message", { get: readMessage });
    await act(async () => rejectDiff(error));
    expect(readMessage).not.toHaveBeenCalled();
    expect(screen.queryByText("closed panel failure")).toBeNull();

    fireEvent.click(rowAt(reopened.container, 0)!);
    expect(await screen.findByText("fresh change")).toBeVisible();
    expect(loadHistoryDiff).toHaveBeenCalledTimes(2);
  });

  it("ignores an older diff that resolves after the latest one", async () => {
    const resolvers = deferredDiffs();
    const { container } = renderList();
    fireEvent.click(rowAt(container, 0)!);
    fireEvent.click(rowAt(container, 1)!);
    await waitFor(() => expect(resolvers).toHaveLength(2));
    await act(async () => resolvers[1]!(diffOf("second")));
    expect(await screen.findByText("second")).toBeTruthy();
    await act(async () => resolvers[0]!(diffOf("first")));
    expect(screen.queryByText("first")).toBeNull();
    expect(screen.getByText("second")).toBeTruthy();
    expect(rowAt(container, 1)!.classList.contains("selected")).toBe(true);
  });

  it("stays loading until the latest diff resolves", async () => {
    const resolvers = deferredDiffs();
    const { container } = renderList();
    fireEvent.click(rowAt(container, 0)!);
    fireEvent.click(rowAt(container, 1)!);
    await waitFor(() => expect(resolvers).toHaveLength(2));
    await act(async () => resolvers[0]!(diffOf("first")));
    expect(screen.getByText("Loading…")).toBeTruthy();
    expect(screen.queryByText("first")).toBeNull();
    await act(async () => resolvers[1]!(diffOf("second")));
    expect(await screen.findByText("second")).toBeTruthy();
    expect(screen.queryByText("Loading…")).toBeNull();
  });

  it("switches between Details and Summary for the same diff", async () => {
    vi.mocked(loadHistoryDiff).mockResolvedValueOnce(diffOf("fade changed"));
    const { container } = renderList();
    fireEvent.click(rowAt(container, 0)!);
    expect(await screen.findByText("fade changed")).toBeVisible();

    fireEvent.click(screen.getByRole("button", { name: "Details" }));
    expect(container.querySelector("pre.history-raw")).toHaveTextContent("{}");
    expect(screen.queryByText("fade changed")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Summary" }));
    expect(screen.getByText("fade changed")).toBeVisible();
    expect(container.querySelector("pre.history-raw")).toBeNull();
  });

  it("starts a different resolved diff in Summary after viewing Details", async () => {
    vi.mocked(loadHistoryDiff)
      .mockResolvedValueOnce(diffOf("first change"))
      .mockResolvedValueOnce(diffOf("second change"));
    const { container } = renderList();
    fireEvent.click(rowAt(container, 0)!);
    expect(await screen.findByText("first change")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Details" }));
    expect(screen.getByRole("button", { name: "Summary" })).toBeVisible();

    fireEvent.click(rowAt(container, 1)!);
    expect(await screen.findByText("second change")).toBeVisible();
    expect(screen.queryByText("first change")).toBeNull();
    expect(screen.getByRole("button", { name: "Details" })).toBeVisible();
    expect(container.querySelector("pre.history-raw")).toBeNull();
  });

  it("shows a failed diff load as an inline error", async () => {
    vi.mocked(loadHistoryDiff).mockRejectedValueOnce(
      new Error("diff exploded"),
    );
    const { container } = renderList();
    fireEvent.click(rowAt(container, 0)!);
    expect(await screen.findByText("diff exploded")).toBeTruthy();
    expect(container.querySelector(".history-diff")).toBeNull();
  });

  it("removes a diff alert when its selected step leaves History", async () => {
    vi.mocked(loadHistoryDiff).mockRejectedValueOnce(new Error("diff failed"));
    const { container } = renderList();
    fireEvent.click(rowAt(container, 2)!);
    expect(await screen.findByRole("alert")).toHaveTextContent("diff failed");

    replaceGroupAfterId(2, "replaced");
    expect(screen.queryByRole("alert")).toBeNull();
    replaceGroupAfterId(2, "after-2");
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it.each(["diff", "undo"] as const)(
    "shows the later failure when %s fails first during concurrent history work",
    async (first) => {
      const failures = new Map<"diff" | "undo", (error: Error) => void>();
      vi.mocked(loadHistoryDiff).mockImplementationOnce(
        () =>
          new Promise<HistoryDiff>((_resolve, reject) => {
            failures.set("diff", reject);
          }),
      );
      vi.mocked(executePointerCommand).mockImplementationOnce(
        () =>
          new Promise<never>((_resolve, reject) => {
            failures.set("undo", reject);
          }),
      );
      const { container } = renderList();
      fireEvent.click(rowAt(container, 2)!);
      act(() => useDawStore.getState().setHistoryPreview(null));
      fireEvent.click(screen.getByRole("button", { name: "Undo" }));
      await waitFor(() => expect(failures.size).toBe(2));
      const second = first === "diff" ? "undo" : "diff";
      await act(async () => failures.get(first)!(new Error(`${first} failed`)));
      expect(screen.getByText(`${first} failed`)).toBeVisible();
      await act(async () =>
        failures.get(second)!(new Error(`${second} failed`)),
      );
      expect(screen.getByText(`${second} failed`)).toBeVisible();
      expect(screen.queryByText(`${first} failed`)).toBeNull();

      replaceGroupAfterId(2, "replaced");
      expect(screen.queryByRole("alert")?.textContent ?? null).toBe(
        second === "undo" ? "undo failed" : null,
      );
    },
  );

  it.each([
    ["viewer", "view", ["play", "view"]],
    ["commenter", "comment", ["play", "view", "comment"]],
  ])("keeps Undo and Redo unavailable to a %s", (_role, guestMode, caps) => {
    renderList();
    act(() =>
      useDawStore.setState({
        projectPath: "share:tok",
        guestMode,
        shareCapabilities: caps,
      }),
    );
    for (const name of ["Undo", "Redo"]) {
      fireEvent.click(screen.getByRole("button", { name }));
    }
    expect(executePointerCommand).not.toHaveBeenCalled();
    for (const name of ["Undo", "Redo"]) {
      expect(screen.getByRole("button", { name })).toBeGated();
    }
  });

  it("shows the shared availability reason when host Undo and Redo are disabled", () => {
    renderList();
    act(() => {
      const project = useDawStore.getState().project!;
      useDawStore.getState().setProject({
        ...project,
        history: { ...project.history, can_undo: false, can_redo: false },
      });
    });
    const undo = screen.getByRole("button", { name: "Undo" });
    const redo = screen.getByRole("button", { name: "Redo" });
    expect(undo).toBeGated();
    expect(redo).toBeGated();
    expectTip(undo, "Nothing to undo");
    expectTip(redo, "Nothing to redo");
  });

  it("runs Undo for an Editor", async () => {
    useDawStore.setState({
      projectPath: "share:tok",
      guestMode: "edit",
      shareCapabilities: ["play", "view", "comment", "edit"],
    });
    vi.mocked(executePointerCommand).mockResolvedValue({
      status: "ok",
    } as never);
    renderList();
    fireEvent.click(screen.getByRole("button", { name: "Undo" }));
    await waitFor(() =>
      expect(executePointerCommand).toHaveBeenCalledWith("history.undo"),
    );
  });

  it("drops the diff when the selected step leaves the history", async () => {
    vi.mocked(loadHistoryDiff).mockResolvedValue(diffOf("fade changed"));
    const { container } = renderList();
    fireEvent.click(rowAt(container, 2)!);
    await screen.findByText("fade changed");
    act(() => {
      const project = useDawStore.getState().project!;
      const groups = project.history.groups.map((g, i) =>
        i === 2 ? { ...g, after_id: "replaced", title: "new edit" } : g,
      );
      useDawStore
        .getState()
        .setProject({ ...project, history: { ...project.history, groups } });
    });
    expect(screen.queryByText("fade changed")).toBeNull();
    expect(container.querySelector(".history-row.selected")).toBeNull();
    expect(container.querySelector(".history-diff")).toBeNull();
  });

  it("keeps the selection cleared when the stale step's key comes back", async () => {
    vi.mocked(loadHistoryDiff).mockResolvedValue(diffOf("fade changed"));
    const { container } = renderList();
    fireEvent.click(rowAt(container, 2)!);
    await screen.findByText("fade changed");
    replaceGroupAfterId(2, "replaced");
    replaceGroupAfterId(2, "after-2");
    expect(container.querySelector(".history-row.selected")).toBeNull();
    expect(screen.queryByText("fade changed")).toBeNull();
    expect(container.querySelector(".history-diff")).toBeNull();
  });

  it("drops an in-flight diff whose step left the history", async () => {
    const resolvers = deferredDiffs();
    const { container } = renderList();
    fireEvent.click(rowAt(container, 2)!);
    await waitFor(() => expect(resolvers).toHaveLength(1));
    replaceGroupAfterId(2, "replaced");
    await act(async () => resolvers[0]!(diffOf("late diff")));
    replaceGroupAfterId(2, "after-2");
    expect(screen.queryByText("late diff")).toBeNull();
    expect(screen.queryByText("Loading…")).toBeNull();
    expect(container.querySelector(".history-row.selected")).toBeNull();
    expect(container.querySelector(".history-diff")).toBeNull();
  });

  it("ignores a failed retired request after its history key returns", async () => {
    const failures: ((error: Error) => void)[] = [];
    vi.mocked(loadHistoryDiff).mockImplementation(
      () =>
        new Promise<HistoryDiff>((_resolve, reject) => failures.push(reject)),
    );
    const { container } = renderList();
    fireEvent.click(rowAt(container, 2)!);
    await waitFor(() => expect(failures).toHaveLength(1));
    replaceGroupAfterId(2, "replaced");
    replaceGroupAfterId(2, "after-2");
    await act(async () => failures[0]!(new Error("retired failure")));
    expect(screen.queryByText("retired failure")).toBeNull();
    expect(screen.queryByText("Loading…")).toBeNull();
    expect(container.querySelector(".history-row.selected")).toBeNull();
    expect(container.querySelector(".history-diff")).toBeNull();
  });

  it("renders a short list flat", () => {
    const { container } = render(
      <DawProvider projectPath="/tmp/p.json" initialProject={historyProject(5)}>
        <HistoryPanel />
      </DawProvider>,
    );
    expect(container.querySelectorAll(".history-row")).toHaveLength(6);
    expect(container.querySelectorAll("[data-history-index]")).toHaveLength(5);
    expect(screen.getByText("5 steps")).toBeInTheDocument();
    expect(container.querySelector(".is-virtualized")).toBeNull();
    expect(container.querySelector(".history-row-slot")).toBeNull();
  });
});

describe("HistoryPanel virtualization", () => {
  let scrollTop = 0;

  beforeEach(() => {
    scrollTop = 0;
    useDawStore.getState().hydrate("/tmp/p.json", null);
    // virtual-core reads offset*/client* sizes; list = 600px, rows = 36px.
    const size = function (this: HTMLElement) {
      return this.classList.contains("history-list") ? 600 : 36;
    };
    vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockImplementation(
      size,
    );
    vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockImplementation(
      size,
    );
    vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockReturnValue(400);
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(
      function (this: HTMLElement) {
        if (this.classList.contains("history-list")) {
          return DOMRect.fromRect({ width: 400, height: 600 });
        }
        return DOMRect.fromRect({ width: 400, height: 36 });
      },
    );
    vi.spyOn(HTMLElement.prototype, "scrollTop", "get").mockImplementation(
      () => scrollTop,
    );
    vi.spyOn(HTMLElement.prototype, "scrollTop", "set").mockImplementation(
      function (this: HTMLElement, v: number) {
        scrollTop = v;
        this.dispatchEvent(new Event("scroll"));
      },
    );
    vi.mocked(loadHistoryDiff).mockResolvedValue({
      summary: ["fade changed"],
      diff: {},
      to_label: "after edit 0",
    } as never);
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  const renderPanel = () =>
    render(
      <DawProvider
        projectPath="/tmp/p.json"
        initialProject={historyProject(1000)}
      >
        <HistoryPanel />
      </DawProvider>,
    );

  it("renders a bounded, labelled list of steps", async () => {
    const { container } = renderPanel();
    expect(container.querySelectorAll(".history-row").length).toBeLessThan(
      1000,
    );
    expect(rowAt(container, 0)).toBeTruthy();
    expect(rowAt(container, 999)).toBeNull();
    const list = container.querySelector(".history-list.is-virtualized");
    expect(list?.tagName).toBe("OL");
    expect(list?.getAttribute("aria-label")).toBe("History, 1001 items");
    const slot = container.querySelector(".history-row-slot");
    expect(slot?.getAttribute("role")).toBe("listitem");
    expect(slot?.getAttribute("aria-setsize")).toBe("1001");
    expect(slot?.getAttribute("aria-posinset")).toBe("1");
    await expectNoA11yViolations(container);
  });

  it("keeps the focused row mounted and focused when groups shift", async () => {
    const { container } = renderPanel();
    act(() => rowAt(container, 0)!.focus());
    act(() => {
      container.querySelector<HTMLElement>(".history-list")!.scrollTop =
        36 * 1000;
    });
    await waitFor(() => expect(rowAt(container, 999)).toBeTruthy());
    expect(rowAt(container, 0)).toBe(document.activeElement);
    act(() => {
      const project = useDawStore.getState().project!;
      const added: HistoryGroup = {
        kind: "mutation",
        title: "new edit",
        before_index: 2000,
        after_index: 2001,
        after_id: "after-new",
      };
      useDawStore.getState().setProject({
        ...project,
        history: {
          ...project.history,
          groups: [added, ...project.history.groups],
        },
      });
    });
    await waitFor(() => expect(rowAt(container, 1)).toBeTruthy());
    expect(document.activeElement?.textContent).toContain("Edit 0");
    expect(document.activeElement?.getAttribute("data-history-index")).toBe(
      "1",
    );
  });

  it("keeps the selected row mounted after scrolling away", async () => {
    const { container } = renderPanel();
    fireEvent.click(rowAt(container, 0)!);
    await waitFor(() => expect(loadHistoryDiff).toHaveBeenCalled());
    await screen.findByText("fade changed");
    act(() => {
      const list = container.querySelector<HTMLElement>(".history-list")!;
      list.scrollTop = 36 * 1000;
    });
    await waitFor(() => expect(rowAt(container, 999)).toBeTruthy());
    expect(rowAt(container, 0)).toBeTruthy();
  });
});

describe("HistoryPanel in plain words", () => {
  const T0 = "2026-10-14T10:00:00Z";
  const groups: HistoryGroup[] = [
    {
      kind: "snapshot",
      label: "initial",
      id: "e0",
      index: 0,
      created_at: T0,
    },
    {
      kind: "mutation",
      label: "after mute track ref",
      operation: "set_track_mute",
      params: { track_id: "ref", muted: true },
      title: "set track mute on ref",
      before_id: "e0",
      after_id: "e2",
      before_index: 0,
      after_index: 2,
      created_at: T0,
    },
    {
      kind: "mutation",
      label: "after render preview",
      operation: "render_preview",
      title: "render preview",
      before_id: "e2",
      after_id: "e3",
      before_index: 2,
      after_index: 3,
      created_at: T0,
    },
    {
      kind: "mutation",
      label: "after selected range",
      operation: "edit_selected_range",
      params: { action: "cut", excerpt: "uncle" },
      title: "edit selected range",
      before_id: "e3",
      after_id: "e5",
      before_index: 3,
      after_index: 5,
      created_at: T0,
    },
  ];

  function show(head: string, extra: Partial<HistoryGroup>[] = []) {
    const project = minimalProject({
      tracks: [sampleTrack({ id: "ref", label: "Reference" })],
      history: {
        cursor: 0,
        head_id: head as HistoryEntryId,
        can_undo: true,
        can_redo: false,
        groups: groups.map((g, i) => ({ ...g, ...extra[i] })),
        entries: [0, 2, 3, 5].map((index) => ({
          id: `e${index}` as HistoryEntryId,
          index,
        })) as HistoryEntryView[],
      },
    });
    useDawStore.getState().hydrate("/tmp/p.json", project);
    return render(
      <DawProvider projectPath="/tmp/p.json" initialProject={project}>
        <HistoryPanel />
      </DawProvider>,
    );
  }

  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-10-14T10:05:00Z"));
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  it("names each step in plain words and leaves the render out of the list and the count", () => {
    const { container } = show("e5");
    const rows = [...container.querySelectorAll(".history-label")].map(
      (el) => el.textContent,
    );
    expect(rows).toEqual([
      "Started the episode",
      "Muted track Reference",
      'Cut "uncle"',
    ]);
    expect(screen.getByText("2 steps")).toBeInTheDocument();
    expect(container.textContent).not.toMatch(/render|pipeline:/i);
  });

  it("shows the time ago with the full local time as its title", () => {
    const { container } = show("e5");
    const time = container.querySelector("time");
    expect(time?.textContent).toBe("5 min ago");
    expect(time?.getAttribute("datetime")).toBe("2026-10-14T10:00:00.000Z");
    expect(time?.getAttribute("data-tip")).toMatch(/2026/);
  });

  it("marks the newest step You are here and no row as Undone", () => {
    const { container } = show("e5");
    const current = container.querySelectorAll('[aria-current="step"]');
    expect(current).toHaveLength(1);
    expect(current[0]?.textContent).toContain("Cut");
    expect(current[0]?.textContent).toContain("You are here");
    expect(screen.queryByText("Undone")).toBeNull();
  });

  it("marks steps after the head as Undone and puts You are here on the last step still done", () => {
    const { container } = show("e2");
    const current = container.querySelector('[aria-current="step"]');
    expect(current?.textContent).toContain("Muted track Reference");
    expect(current?.textContent).toContain("You are here");
    const undone = container.querySelector(".history-row--undone");
    expect(undone?.textContent).toContain('Cut "uncle"');
    expect(undone?.textContent).toContain("Undone");
    expect(screen.getAllByText("Undone")).toHaveLength(1);
  });

  it("shows the start as its own row when the history has none, and marks it at the very start", () => {
    const project = historyProject(2);
    useDawStore.getState().hydrate("/tmp/p.json", project);
    const { container } = render(
      <DawProvider projectPath="/tmp/p.json" initialProject={project}>
        <HistoryPanel />
      </DawProvider>,
    );
    const labels = [...container.querySelectorAll(".history-label")].map(
      (el) => el.textContent,
    );
    expect(labels).toEqual(["Started the episode", "Edit 0", "Edit 1"]);
    expect(
      container.querySelector('[aria-current="step"]')?.textContent,
    ).toContain("You are here");
  });

  it("puts You are here on the first row at the very start", () => {
    const { container } = show(HISTORY_ROOT_ID);
    const current = container.querySelector('[aria-current="step"]');
    expect(current?.textContent).toContain("Started the episode");
    expect(screen.getAllByText("Undone")).toHaveLength(3 - 1);
  });

  it("passes axe with the markers on", async () => {
    const { container } = show("e2");
    await expectNoA11yViolations(container);
  });
});

describe("HistoryPanel stories", () => {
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

  it("counts the steps and offers Undo but not Redo", async () => {
    const { canvas } = await show("Populated");
    expect(await canvas.findByText("3 steps")).toBeVisible();
    expect(canvas.getByRole("button", { name: "Undo" })).toBeEnabled();
    expect(canvas.getByRole("button", { name: "Redo" })).toBeGated();
  });

  it("says there are no edits yet", async () => {
    const { canvas } = await show("Empty");
    expect(await canvas.findByText("No edits yet")).toBeVisible();
  });

  it("marks the previewed step pressed and holds Undo", async () => {
    vi.mocked(loadHistoryDiff).mockResolvedValue({
      summary: ["Removed 0.8 s from Mira"],
      diff: {},
      to_label: "after Cut 20.4 to 21.2 s on Mira",
    } as never);
    const { canvas } = await show("Previewing");
    expect(
      canvas.getByRole("button", { name: /Cut "the false start"/ }),
    ).toHaveAttribute("aria-pressed", "true");
    await waitFor(() =>
      expect(canvas.getByRole("button", { name: "Undo" })).toBeGated(),
    );
  });

  it("lists named snapshots", async () => {
    const { canvas } = await show("Snapshots");
    expect(await canvas.findByText("Rough cut")).toBeVisible();
    expect(canvas.getByText("Before the cuts")).toBeVisible();
  });
});
