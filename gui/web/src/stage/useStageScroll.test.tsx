import { act, fireEvent, render } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { useDawStore } from "../state/dawStore";
import { minimalProject } from "../test/fixtures";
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
    let notify: ResizeObserverCallback = () => {};
    const original = globalThis.ResizeObserver;
    globalThis.ResizeObserver = class {
      constructor(callback: ResizeObserverCallback) {
        notify = callback;
      }
      observe() {}
      unobserve() {}
      disconnect() {}
    } as unknown as typeof ResizeObserver;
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
      act(() => notify([], {} as ResizeObserver));
      host.scrollTop = 0;
      fireEvent.scroll(host);
      host.style.overflowY = "auto";
      // A clamped event queued by the layout change can arrive before the
      // observer detects reactivation. It must not erase the prior position.
      fireEvent.scroll(host);
      act(() => notify([], {} as ResizeObserver));
      expect(host.scrollTop).toBe(240);
      unmount();
      expect(
        useDawStore.getState().stageViews.edit?.panelScroll.responsive,
      ).toBe(240);
    } finally {
      globalThis.ResizeObserver = original;
    }
  });
});
