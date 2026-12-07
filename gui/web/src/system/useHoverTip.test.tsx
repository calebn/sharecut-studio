import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { HoverTip } from "./HoverTip";
import { useHoverTip } from "./useHoverTip";

function Probe({
  delayMs,
  label,
  drawn = true,
}: {
  delayMs?: number;
  label: string;
  drawn?: boolean;
}) {
  const tip = useHoverTip<HTMLButtonElement>(
    delayMs === undefined ? undefined : { delayMs },
  );
  return (
    <div>
      <button
        type="button"
        ref={tip.setAnchor}
        {...tip.handlers}
        onPointerDown={tip.dismiss}
      >
        {label}
        {tip.open && drawn ? (
          <HoverTip
            id={tip.id}
            anchor={tip.anchor}
            onDismiss={tip.dismiss}
            onShown={tip.onShown}
          >
            tip of {label}
          </HoverTip>
        ) : null}
      </button>
      <output aria-label={`${label} state`}>
        {tip.open ? "open" : "closed"}
      </output>
    </div>
  );
}

const native = (label: string, type: string, init: PointerEventInit = {}) =>
  screen
    .getByText(label, { selector: "button" })
    .dispatchEvent(
      new PointerEvent(type, { bubbles: true, pointerType: "mouse", ...init }),
    );

const state = (label: string) => screen.getByLabelText(`${label} state`);
const enter = (label: string) =>
  fireEvent.pointerEnter(screen.getByText(label), { pointerType: "mouse" });
const leave = (label: string) =>
  fireEvent.pointerLeave(screen.getByText(label));
const wait = (ms: number) => {
  act(() => {
    vi.advanceTimersByTime(ms);
  });
};

let clock = 1_000_000;

beforeEach(() => {
  vi.useFakeTimers();
  clock += 100_000;
  vi.setSystemTime(clock);
  vi.spyOn(performance, "now").mockImplementation(() => Date.now());
});

afterEach(() => {
  cleanup();
  vi.advanceTimersByTime(1000);
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("useHoverTip delay", () => {
  it("opens at 400 ms and not before", () => {
    render(<Probe delayMs={400} label="a" />);
    enter("a");
    wait(399);
    expect(state("a")).toHaveTextContent("closed");
    wait(1);
    expect(state("a")).toHaveTextContent("open");
  });

  it("never opens when the pointer leaves first", () => {
    render(<Probe delayMs={400} label="a" />);
    enter("a");
    wait(200);
    leave("a");
    wait(1000);
    expect(state("a")).toHaveTextContent("closed");
  });

  it("opens at once on keyboard focus", () => {
    render(<Probe delayMs={400} label="a" />);
    const button = screen.getByText("a");
    vi.spyOn(button, "matches").mockReturnValue(true);
    fireEvent.focus(button);
    expect(state("a")).toHaveTextContent("open");
  });

  it("skips the delay within 300 ms of another delayed tip closing", () => {
    render(
      <>
        <Probe delayMs={400} label="a" />
        <Probe delayMs={400} label="b" />
      </>,
    );
    enter("a");
    wait(400);
    expect(state("a")).toHaveTextContent("open");
    leave("a");
    wait(200);
    enter("b");
    expect(state("b")).toHaveTextContent("open");
  });

  it("waits the full delay again after 300 ms", () => {
    render(
      <>
        <Probe delayMs={400} label="a" />
        <Probe delayMs={400} label="b" />
      </>,
    );
    enter("a");
    wait(400);
    leave("a");
    wait(300);
    enter("b");
    expect(state("b")).toHaveTextContent("closed");
    wait(400);
    expect(state("b")).toHaveTextContent("open");
  });

  it("cancels a pending open on dismiss and stays closed until leave", () => {
    render(<Probe delayMs={400} label="a" />);
    enter("a");
    wait(200);
    fireEvent.pointerDown(screen.getByText("a"));
    wait(1000);
    expect(state("a")).toHaveTextContent("closed");
    leave("a");
    enter("a");
    wait(400);
    expect(state("a")).toHaveTextContent("open");
  });

  it("does not warm the next tip after a focus-opened tip closes", () => {
    render(
      <>
        <Probe delayMs={400} label="a" />
        <Probe delayMs={400} label="b" />
      </>,
    );
    const a = screen.getByText("a", { selector: "button" });
    vi.spyOn(a, "matches").mockReturnValue(true);
    fireEvent.focus(a);
    expect(state("a")).toHaveTextContent("open");
    fireEvent.blur(a);
    enter("b");
    expect(state("b")).toHaveTextContent("closed");
  });

  it("does not warm the next tip after an open that drew nothing", () => {
    render(
      <>
        <Probe delayMs={400} label="a" drawn={false} />
        <Probe delayMs={400} label="b" />
      </>,
    );
    enter("a");
    wait(400);
    expect(state("a")).toHaveTextContent("open");
    leave("a");
    enter("b");
    expect(state("b")).toHaveTextContent("closed");
  });

  it("does not warm the next tip after a press dismissed the tip", () => {
    render(
      <>
        <Probe delayMs={400} label="a" />
        <Probe delayMs={400} label="b" />
      </>,
    );
    enter("a");
    wait(400);
    fireEvent.pointerDown(screen.getByText("a", { selector: "button" }));
    leave("a");
    enter("b");
    expect(state("b")).toHaveTextContent("closed");
  });

  it("does not warm the next tip after Escape dismissed the tip", () => {
    render(
      <>
        <Probe delayMs={400} label="a" />
        <Probe delayMs={400} label="b" />
      </>,
    );
    enter("a");
    wait(400);
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(state("a")).toHaveTextContent("closed");
    leave("a");
    enter("b");
    expect(state("b")).toHaveTextContent("closed");
  });

  it("opens the next tip at once when it is entered in the same task as the leave", () => {
    render(
      <>
        <Probe delayMs={400} label="a" />
        <Probe delayMs={400} label="b" />
      </>,
    );
    enter("a");
    wait(400);
    act(() => {
      native("a", "pointerout");
      native("b", "pointerover");
    });
    expect(state("b")).toHaveTextContent("open");
  });

  it("opens the next tip at once without act between the leave and the enter", async () => {
    render(
      <>
        <Probe delayMs={400} label="a" />
        <Probe delayMs={400} label="b" />
      </>,
    );
    enter("a");
    wait(400);
    native("a", "pointerout");
    native("b", "pointerover");
    await vi.waitFor(() => expect(state("b")).toHaveTextContent("open"), {
      timeout: 100,
      interval: 1,
    });
  });

  it("closes a drawn tip on a document Escape", () => {
    render(<Probe delayMs={400} label="a" />);
    enter("a");
    wait(400);
    expect(screen.getByRole("tooltip")).toBeInTheDocument();
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  it("opens at once without a delay option", () => {
    render(<Probe label="a" />);
    enter("a");
    expect(state("a")).toHaveTextContent("open");
  });

  it("does not open on touch", () => {
    render(<Probe delayMs={400} label="a" />);
    fireEvent.pointerEnter(screen.getByText("a"), { pointerType: "touch" });
    wait(1000);
    expect(state("a")).toHaveTextContent("closed");
  });
});
