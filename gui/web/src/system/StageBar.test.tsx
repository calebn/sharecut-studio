import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearRegisteredCommands } from "../commands/execute";
import { registerDawCommands } from "../commands/register";
import { takeUserStageSwitch } from "../commands/userStageSwitch";
import { useStageBarProps } from "../stage/frame/useStageBarProps";
import { useDawStore } from "../state/dawStore";
import { playheadScrollRegistry } from "../state/playheadScrollRegistry";
import { minimalProject } from "../test/fixtures";
import type { StageId } from "../types/stage";
import { StageBar, type StageBarProps } from "./StageBar";
import { StageMenu } from "./StageMenu";

const iconRenders = vi.hoisted(() => vi.fn());

vi.mock("./SystemIcon", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./SystemIcon")>();
  return {
    ...actual,
    SystemIcon: (props: Parameters<typeof actual.SystemIcon>[0]) => {
      if (props.size === 24) iconRenders();
      return actual.SystemIcon(props);
    },
  };
});

// ui.css scales a pressed `.ui-control`. A tab shares its edges with its
// neighbours, so a scale would move its hit edge and lose the click; the tabs
// keep a colour-only press by not being `.ui-control`s at all.
it.each(["bar", "tabs"] as const)(
  "the %s form's tabs are not press-scaled controls",
  (form) => {
    render(<StageBar active="edit" onSelect={vi.fn()} form={form} />);
    const tabs = screen.getAllByRole("tab");
    expect(tabs).toHaveLength(5);
    for (const tab of tabs) {
      expect(tab.classList.contains("ui-control")).toBe(false);
      expect(tab.closest(".ui-control")).toBeNull();
    }
  },
);

describe("clicking the active stage", () => {
  function Wired() {
    const props = useStageBarProps();
    return props ? <StageBar {...props} /> : null;
  }

  it("scrolls Edit to the playhead and leaves the other tabs alone", async () => {
    clearRegisteredCommands();
    registerDawCommands();
    useDawStore.getState().hydrate("/tmp/stage-bar.json", minimalProject());
    useDawStore.setState({ stage: "edit" });
    const scroll = vi.fn(() => true);
    const off = playheadScrollRegistry.register("timeline", scroll);
    render(<Wired />);
    const edit = screen.getByRole("tab", { name: /^Edit/ });
    await userEvent.click(edit);
    expect(scroll).toHaveBeenCalledTimes(1);
    await userEvent.click(screen.getByRole("tab", { name: /^Review/ }));
    await userEvent.click(screen.getByRole("tab", { name: /^Review/ }));
    expect(scroll).toHaveBeenCalledTimes(1);
    expect(useDawStore.getState().stage).toBe("review");
    off();
  });
});

it("distinguishes a stage tab from a stage menu selection", async () => {
  clearRegisteredCommands();
  registerDawCommands();
  useDawStore.getState().hydrate("/tmp/stage-source.json", minimalProject());
  useDawStore.setState({ stage: "edit" });
  function Wired() {
    const props = useStageBarProps();
    return props ? (
      <>
        <StageBar {...props} />
        <StageMenu {...props} />
      </>
    ) : null;
  }

  try {
    render(<Wired />);
    await userEvent.click(screen.getByRole("tab", { name: /^Review/ }));
    expect(takeUserStageSwitch()).toBe("tab");
    await userEvent.click(
      screen.getByRole("button", { name: "Stage menu, Review" }),
    );
    await userEvent.click(screen.getByRole("menuitem", { name: "Edit" }));
    expect(takeUserStageSwitch()).toBe("command");
  } finally {
    takeUserStageSwitch();
    clearRegisteredCommands();
  }
});

it("returns stage-list padding focus to the active stage", async () => {
  const onSelect = vi.fn();
  render(<StageBar active="edit" onSelect={onSelect} />);
  await userEvent.click(screen.getByRole("tablist", { name: "Stages" }));
  expect(screen.getByRole("tab", { name: "Edit" })).toHaveFocus();
  expect(onSelect).not.toHaveBeenCalled();
  await userEvent.keyboard("{ArrowRight}");
  expect(onSelect).toHaveBeenCalledWith("review");
});

describe("the Record badge", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  const record = (badge: StageBarProps["record"], form?: "bar" | "tabs") =>
    render(
      <StageBar active="edit" onSelect={vi.fn()} record={badge} form={form} />,
    );

  it.each([
    [{ kind: "idle" } as const, "Record"],
    [{ kind: "waiting", count: 2 } as const, "Record 2 waiting"],
    [{ kind: "live", clockMs: 0, receivedAtMs: null } as const, "Record Live"],
    [
      { kind: "live", clockMs: 0, receivedAtMs: null, alert: true } as const,
      "Record Live, needs attention",
    ],
    [{ kind: "mic" } as const, "Record Mic on"],
    [{ kind: "mic", camera: true } as const, "Record Mic and camera on"],
    [{ kind: "idle", camera: true } as const, "Record Camera on"],
    [
      { kind: "live", clockMs: 0, receivedAtMs: null, camera: true } as const,
      "Record Live, camera on",
    ],
    [{ kind: "paused" } as const, "Record Paused"],
    [{ kind: "saving", progress: 0.5 } as const, "Record Saving"],
    [{ kind: "alert" } as const, "Record Needs attention"],
    [{ kind: "reconnecting" } as const, "Record Reconnecting"],
    [
      { kind: "reconnecting", alert: true } as const,
      "Record Reconnecting, needs attention",
    ],
  ])("names %j without the clock", (badge, name) => {
    record(badge);
    expect(screen.getByRole("tab", { name })).toBeInTheDocument();
  });

  it("shows the take clock from the snapshot and ticks it by the second", () => {
    vi.useFakeTimers();
    record({
      kind: "live",
      clockMs: 724000,
      receivedAtMs: performance.now(),
    });
    expect(screen.getByText("12:04")).toBeInTheDocument();
    act(() => {
      vi.advanceTimersByTime(3000);
    });
    expect(screen.getByText("12:07")).toBeInTheDocument();
    expect(
      screen.getByRole("tab", { name: "Record Live" }),
    ).toBeInTheDocument();
  });

  it("draws a saving ring with nothing saved as an empty ring", () => {
    record({ kind: "saving", progress: 0 });
    const arc = document.querySelectorAll(".sys-stage-badge circle")[1];
    expect(arc).toHaveAttribute(
      "stroke-dasharray",
      expect.stringMatching(/^0 /),
    );
  });

  it("draws a camera while the host's is on", () => {
    record({ kind: "mic", camera: true });
    expect(document.querySelectorAll(".sys-stage-badge svg")).toHaveLength(2);
  });

  it("shows Paused in words", () => {
    record({ kind: "paused" });
    expect(document.querySelector(".sys-pill-text")).toHaveTextContent(
      "Paused",
    );
  });

  it("keeps the failed badge over the room badge", () => {
    render(
      <StageBar
        active="edit"
        onSelect={vi.fn()}
        badges={{ record: { kind: "failed" } }}
        record={{ kind: "live", clockMs: 0, receivedAtMs: null }}
      />,
    );
    expect(
      screen.getByRole("tab", { name: "Record Failed" }),
    ).toBeInTheDocument();
  });

  it("re-renders only the clock when it ticks", () => {
    vi.useFakeTimers();
    iconRenders.mockClear();
    record(
      { kind: "live", clockMs: 0, receivedAtMs: performance.now() },
      "tabs",
    );
    const mounted = iconRenders.mock.calls.length;
    act(() => {
      vi.advanceTimersByTime(3000);
    });
    expect(screen.getByText("0:03")).toBeInTheDocument();
    expect(iconRenders).toHaveBeenCalledTimes(mounted);
  });
});

describe("stage keys on the tabs (#6510 ONB-06)", () => {
  it("names each tab's key in its tooltip and for assistive tech", () => {
    render(<StageBar active="edit" onSelect={() => {}} />);
    const prepare = screen.getByRole("tab", { name: /^Prepare/ });
    expect(prepare.getAttribute("data-tip")).toMatch(
      /^Prepare \((Ctrl\+2|⌘2)\)$/,
    );
    expect(prepare.getAttribute("aria-keyshortcuts")).toMatch(
      /^(Control|Meta)\+2$/,
    );
  });
});

describe("the phone tab bar paints a tap before it switches", () => {
  const current = () =>
    screen
      .getAllByRole("tab")
      .filter((tab) => tab.hasAttribute("data-current"))
      .map((tab) => tab.querySelector(".sys-stage-label")?.textContent);
  const tap = (name: string) => {
    const tab = screen.getByRole("tab", { name });
    fireEvent.pointerDown(tab);
    fireEvent.click(tab);
  };
  const drain = () => act(() => void vi.advanceTimersByTime(2000));
  const frame = () => act(() => void vi.advanceTimersByTime(20));

  function bar(onTabSelect = vi.fn(), active: StageId = "edit") {
    const view = render(
      <StageBar
        active={active}
        onSelect={vi.fn()}
        onTabSelect={onTabSelect}
        form="tabs"
      />,
    );
    return { ...view, onTabSelect };
  }

  function storeBar() {
    const onTabSelect = vi.fn((stage: StageId) =>
      useDawStore.setState({ stage }),
    );
    function Wired() {
      const active = useDawStore((s) => s.stage);
      return (
        <StageBar
          active={active}
          onSelect={vi.fn()}
          onTabSelect={onTabSelect}
          form="tabs"
        />
      );
    }
    return { ...render(<Wired />), onTabSelect };
  }

  beforeEach(() => {
    vi.useFakeTimers();
    useDawStore.setState({ stage: "edit", projectPath: "/tmp/a.json" });
  });
  afterEach(() => {
    drain();
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("highlights the tapped tab, then runs the command once", () => {
    const { onTabSelect } = bar();
    expect(current()).toEqual(["Edit"]);
    tap("Review");
    expect(current()).toEqual(["Review"]);
    expect(screen.getByRole("tab", { name: "Edit" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(screen.getByRole("tab", { name: "Review" })).toHaveAttribute(
      "tabindex",
      "-1",
    );
    expect(onTabSelect).not.toHaveBeenCalled();
    frame();
    act(() => void vi.advanceTimersByTime(500));
    expect(onTabSelect.mock.calls).toEqual([["review"]]);
  });

  it("runs quick taps in order", () => {
    const { onTabSelect } = storeBar();
    tap("Prepare");
    tap("Review");
    tap("Deliver");
    expect(current()).toEqual(["Deliver"]);
    drain();
    expect(onTabSelect.mock.calls).toEqual([
      ["prepare"],
      ["review"],
      ["deliver"],
    ]);
  });

  it("does not take the tap's own click or arrow key as the next input", () => {
    const { onTabSelect } = bar();
    tap("Review");
    expect(onTabSelect).not.toHaveBeenCalled();
    drain();
    onTabSelect.mockClear();
    const edit = screen.getByRole("tab", { name: "Edit" });
    act(() => edit.focus());
    fireEvent.keyDown(edit, { key: "ArrowRight" });
    expect(current()).toEqual(["Review"]);
    expect(onTabSelect).not.toHaveBeenCalled();
  });

  const elsewhere = {
    stage: { stage: "deliver" as const },
    project: { projectPath: "/tmp/b.json" },
  };

  it.each(["stage", "project"] as const)(
    "drops the pick when the %s changes during the wait",
    (what) => {
      const { onTabSelect } = storeBar();
      tap("Review");
      act(() => useDawStore.setState(elsewhere[what]));
      drain();
      expect(onTabSelect).not.toHaveBeenCalled();
      expect(current()).toEqual([what === "stage" ? "Deliver" : "Edit"]);
    },
  );

  it("highlights the new stage at once when it changes during the wait", () => {
    storeBar();
    tap("Review");
    act(() => useDawStore.setState(elsewhere.stage));
    expect(current()).toEqual(["Deliver"]);
  });

  it.each(["stage", "project"] as const)(
    "drops the pick when the %s changes after the bar unmounts",
    (what) => {
      const { onTabSelect, unmount } = storeBar();
      tap("Review");
      unmount();
      act(() => useDawStore.setState(elsewhere[what]));
      drain();
      expect(onTabSelect).not.toHaveBeenCalled();
    },
  );

  it("keeps the tap when the bar unmounts before the switch", () => {
    const { onTabSelect, unmount } = bar();
    tap("Review");
    unmount();
    act(() => void vi.advanceTimersByTime(500));
    expect(onTabSelect.mock.calls).toEqual([["review"]]);
  });

  it("returns the highlight to the real stage when the switch is refused", () => {
    const { onTabSelect } = bar();
    tap("Review");
    frame();
    expect(onTabSelect).toHaveBeenCalledTimes(1);
    expect(current()).toEqual(["Edit"]);
  });

  it("runs the active tab's command at once", () => {
    const { onTabSelect } = bar();
    tap("Edit");
    expect(onTabSelect.mock.calls).toEqual([["edit"]]);
  });

  it("runs both commands in order when the active tab is tapped next", () => {
    const { onTabSelect } = bar();
    tap("Review");
    tap("Edit");
    expect(onTabSelect.mock.calls).toEqual([["review"], ["edit"]]);
    expect(current()).toEqual(["Edit"]);
  });

  it("switches without an animation frame, as in a hidden tab", () => {
    vi.spyOn(window, "requestAnimationFrame").mockReturnValue(0);
    const { onTabSelect } = bar();
    tap("Review");
    act(() => void vi.advanceTimersByTime(999));
    expect(onTabSelect).not.toHaveBeenCalled();
    act(() => void vi.advanceTimersByTime(1));
    expect(onTabSelect.mock.calls).toEqual([["review"]]);
  });

  it("switches at once in the header form", () => {
    const onTabSelect = vi.fn();
    render(
      <StageBar active="edit" onSelect={vi.fn()} onTabSelect={onTabSelect} />,
    );
    tap("Review");
    expect(onTabSelect.mock.calls).toEqual([["review"]]);
    expect(current()).toEqual([]);
  });
});
