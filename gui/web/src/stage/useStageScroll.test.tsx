import { act, fireEvent, render } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../state/dawStore";
import { minimalProject } from "../test/fixtures";
import { FakeResizeObserver, stubResizeObserver } from "../test/resizeObserver";
import { useStageScroll } from "./useStageScroll";

function Pane({ selector }: { selector?: string }) {
  const ref = useStageScroll("edit", "script", selector);
  return (
    <div ref={ref} data-testid="wrapper">
      <div className="list" data-testid="list" />
    </div>
  );
}

function scroller(el: HTMLElement) {
  let top = 0;
  Object.defineProperty(el, "scrollTop", {
    configurable: true,
    get: () => top,
    set: (v: number) => {
      top = v;
    },
  });
  return el;
}

beforeEach(() => {
  useDawStore.getState().hydrate("/tmp/scroll/p.json", minimalProject());
  useDawStore.setState({ stage: "edit" });
});

describe("useStageScroll", () => {
  it("saves the offset once, when the pane unmounts", () => {
    const { getByTestId, unmount } = render(<Pane selector=".list" />);
    const list = scroller(getByTestId("list"));
    list.scrollTop = 340;
    fireEvent.scroll(list);
    expect(useDawStore.getState().stageViews.edit).toBeUndefined();
    unmount();
    expect(useDawStore.getState().stageViews.edit?.panelScroll.script).toBe(
      340,
    );
  });

  it("restores the saved offset on mount", () => {
    useDawStore.getState().setPanelScroll("edit", "script", 220);
    const original = Object.getOwnPropertyDescriptor(
      HTMLElement.prototype,
      "scrollTop",
    );
    let top = 0;
    Object.defineProperty(HTMLElement.prototype, "scrollTop", {
      configurable: true,
      get: () => top,
      set: (v: number) => {
        top = v;
      },
    });
    try {
      render(<Pane />);
      expect(top).toBe(220);
    } finally {
      if (original) {
        Object.defineProperty(HTMLElement.prototype, "scrollTop", original);
      } else {
        delete (HTMLElement.prototype as { scrollTop?: number }).scrollTop;
      }
    }
  });

  it("survives a stage switch: the unmount after openStage keeps the zoom snapshot", () => {
    useDawStore.setState({
      zoomPxPerSec: 180,
      scrollLeft: 90,
      userZoomed: true,
    });
    const { getByTestId, unmount } = render(<Pane selector=".list" />);
    const list = scroller(getByTestId("list"));
    list.scrollTop = 75;
    fireEvent.scroll(list);
    act(() => useDawStore.getState().openStage("review"));
    unmount();
    const view = useDawStore.getState().stageViews.edit;
    expect(view?.panelScroll.script).toBe(75);
    expect(view?.zoomPxPerSec).toBe(180);
    expect(view?.scrollLeft).toBe(90);
    expect(view?.userZoomed).toBe(true);
  });

  it("sets the offset to 0 when the key changes on the same node with nothing saved", () => {
    useDawStore.getState().setPanelScroll("edit", "a", 300);
    function Keyed({ name }: { name: string }) {
      const ref = useStageScroll("edit", name);
      return <div ref={ref} data-testid="wrapper" />;
    }
    const { getByTestId, rerender } = render(<Keyed name="a" />);
    const node = scroller(getByTestId("wrapper"));
    node.scrollTop = 300;
    rerender(<Keyed name="b" />);
    expect(node.scrollTop).toBe(0);
  });

  it("does not save a stale offset across a project switch and rebinds the node", () => {
    const { getByTestId, unmount } = render(<Pane selector=".list" />);
    const list = scroller(getByTestId("list"));
    list.scrollTop = 340;
    fireEvent.scroll(list);

    act(() => {
      useDawStore.getState().hydrate("/tmp/scroll/next.json", minimalProject());
      useDawStore.getState().setPanelScroll("edit", "script", 125);
    });

    // The hook's epoch-bound ref is rebound on the same wrapper/list node and
    // restores the new project's saved offset, rather than the old 340 px.
    expect(list.scrollTop).toBe(125);
    expect(useDawStore.getState().stageViews.edit?.panelScroll.script).toBe(
      125,
    );
    unmount();
    expect(useDawStore.getState().stageViews.edit?.panelScroll.script).toBe(
      125,
    );
  });

  it("clears the old offset for a new project with no saved view", () => {
    const { getByTestId, unmount } = render(<Pane selector=".list" />);
    const list = scroller(getByTestId("list"));
    list.scrollTop = 340;
    fireEvent.scroll(list);
    act(() => {
      useDawStore
        .getState()
        .hydrate("/tmp/scroll/fresh.json", minimalProject());
    });
    expect(list.scrollTop).toBe(0);
    unmount();
    expect(useDawStore.getState().stageViews.edit).toBeUndefined();
  });

  it("keeps an active pane offset during a same-project refresh", () => {
    const { getByTestId, unmount } = render(<Pane selector=".list" />);
    const list = scroller(getByTestId("list"));
    list.scrollTop = 340;
    fireEvent.scroll(list);
    act(() => {
      useDawStore.getState().hydrate("/tmp/scroll/p.json", minimalProject());
    });
    expect(list.scrollTop).toBe(340);
    unmount();
    expect(useDawStore.getState().stageViews.edit?.panelScroll.script).toBe(
      340,
    );
  });
  it("retains an inactive host's offset through clamping and restores on activation", () => {
    stubResizeObserver();
    function Responsive() {
      const ref = useStageScroll("edit", "responsive", undefined, true);
      return <div ref={ref} data-testid="host" style={{ overflowY: "auto" }} />;
    }
    try {
      const { getByTestId, unmount } = render(<Responsive />);
      const host = scroller(getByTestId("host"));
      host.scrollTop = 240;
      fireEvent.scroll(host);
      host.style.overflowY = "visible";
      act(() => FakeResizeObserver.of(host).fire());
      host.scrollTop = 0;
      fireEvent.scroll(host);
      host.style.overflowY = "auto";
      // A clamped event queued by the layout change can arrive before the
      // observer detects reactivation. It must not erase the prior position.
      fireEvent.scroll(host);
      act(() => FakeResizeObserver.of(host).fire());
      expect(host.scrollTop).toBe(240);
      unmount();
      expect(
        useDawStore.getState().stageViews.edit?.panelScroll.responsive,
      ).toBe(240);
    } finally {
      vi.unstubAllGlobals();
    }
  });
  it("restores a late or replaced active selector and disconnects on cleanup", () => {
    stubResizeObserver();
    useDawStore.getState().setPanelScroll("edit", "responsive", 170);
    function Responsive({ child }: { child: string | null }) {
      const ref = useStageScroll("edit", "responsive", ".list", true);
      return (
        <div ref={ref} data-testid="host">
          {child && (
            <div
              key={child}
              className="list"
              data-testid="list"
              style={{ overflowY: "auto" }}
            />
          )}
        </div>
      );
    }
    try {
      const { getByTestId, rerender, unmount } = render(
        <Responsive child={null} />,
      );
      rerender(<Responsive child="first" />);
      const first = getByTestId("list");
      expect(first.scrollTop).toBe(170);
      expect(FakeResizeObserver.of(first).targets).toContain(
        getByTestId("host"),
      );
      first.scrollTop = 230;
      fireEvent.scroll(first);
      rerender(<Responsive child="second" />);
      const second = getByTestId("list");
      expect(second).not.toBe(first);
      expect(second.scrollTop).toBe(230);
      const observer = FakeResizeObserver.of(second);
      unmount();
      expect(observer.disconnected).toBe(true);
      expect(
        useDawStore.getState().stageViews.edit?.panelScroll.responsive,
      ).toBe(230);
    } finally {
      vi.unstubAllGlobals();
    }
  });
  it("cancels a pending restore when its active child disappears", () => {
    stubResizeObserver();
    useDawStore.getState().setPanelScroll("edit", "responsive", 170);
    const request = vi
      .spyOn(globalThis, "requestAnimationFrame")
      .mockReturnValue(42);
    const cancel = vi
      .spyOn(globalThis, "cancelAnimationFrame")
      .mockImplementation(() => {});
    const original = Object.getOwnPropertyDescriptor(
      HTMLElement.prototype,
      "scrollTop",
    );
    Object.defineProperty(HTMLElement.prototype, "scrollTop", {
      configurable: true,
      get: () => 0,
      set: () => {},
    });
    function Responsive({ show }: { show: boolean }) {
      const ref = useStageScroll("edit", "responsive", ".list", true);
      return (
        <div ref={ref}>
          {show && <div className="list" style={{ overflowY: "auto" }} />}
        </div>
      );
    }
    try {
      const { rerender, unmount } = render(<Responsive show />);
      expect(request).toHaveBeenCalled();
      cancel.mockClear();
      rerender(<Responsive show={false} />);
      expect(cancel).toHaveBeenCalledWith(42);
      unmount();
    } finally {
      if (original)
        Object.defineProperty(HTMLElement.prototype, "scrollTop", original);
      else delete (HTMLElement.prototype as { scrollTop?: number }).scrollTop;
      request.mockRestore();
      cancel.mockRestore();
      vi.unstubAllGlobals();
    }
  });
});
