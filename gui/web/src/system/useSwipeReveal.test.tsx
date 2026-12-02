import { act, fireEvent, render, screen } from "@testing-library/react";
import { useRef } from "react";
import { describe, expect, it } from "vitest";
import { useSwipeReveal } from "./useSwipeReveal";

function Probe({ enabled }: { enabled: boolean }) {
  const card = useRef<HTMLDivElement>(null);
  const swipe = useSwipeReveal(enabled, card);
  return (
    <div ref={card}>
      <div
        data-testid="slide"
        onPointerDown={swipe.handlers.onPointerDown}
        onPointerMove={swipe.handlers.onPointerMove}
        onPointerUp={swipe.handlers.onPointerUp}
      >
        <span data-testid="state">{String(swipe.revealed)}</span>
      </div>
      <span className="sys-project-remove" />
    </div>
  );
}

describe("useSwipeReveal", () => {
  it("closes a revealed row when it stops being enabled", () => {
    const { rerender } = render(<Probe enabled />);
    const remove = document.querySelector(".sys-project-remove") as HTMLElement;
    Object.defineProperty(remove, "offsetWidth", { value: 96 });
    const slide = screen.getByTestId("slide");
    const at = (x: number) => ({
      pointerId: 1,
      pointerType: "touch",
      isPrimary: true,
      clientX: x,
      clientY: 10,
    });
    fireEvent.pointerDown(slide, at(200));
    fireEvent.pointerMove(slide, at(100));
    fireEvent.pointerUp(slide, at(100));
    expect(screen.getByTestId("state")).toHaveTextContent("true");
    act(() => {
      rerender(<Probe enabled={false} />);
    });
    expect(screen.getByTestId("state")).toHaveTextContent("false");
  });
});
