import { render } from "@testing-library/react";
import { StrictMode } from "react";
import { describe, expect, it } from "vitest";
import { useTriggerEffect, useTriggerLayoutEffect } from "./useTriggerEffect";

describe.each([
  ["useTriggerEffect", useTriggerEffect],
  ["useTriggerLayoutEffect", useTriggerLayoutEffect],
] as const)("%s", (_name, useHook) => {
  it("runs on mount and cleans up on unmount", () => {
    const events: string[] = [];

    function Probe({ trigger }: { trigger: number }) {
      useHook(() => {
        events.push(`run:${trigger}`);
        return () => {
          events.push(`cleanup:${trigger}`);
        };
      }, [trigger]);
      return null;
    }

    const { unmount } = render(<Probe trigger={1} />);
    expect(events).toEqual(["run:1"]);
    unmount();
    expect(events).toEqual(["run:1", "cleanup:1"]);
  });

  it("does not re-run when triggers are identical by Object.is (including NaN)", () => {
    const events: string[] = [];

    function Probe({ trigger, extra }: { trigger: number; extra: string }) {
      useHook(() => {
        events.push(`run:${String(trigger)}:${extra}`);
        return () => {
          events.push(`cleanup:${String(trigger)}:${extra}`);
        };
      }, [trigger]);
      return null;
    }

    const { rerender, unmount } = render(
      <Probe trigger={Number.NaN} extra="a" />,
    );
    expect(events).toEqual(["run:NaN:a"]);

    rerender(<Probe trigger={Number.NaN} extra="b" />);
    expect(events).toEqual(["run:NaN:a"]);

    unmount();
    expect(events).toEqual(["run:NaN:a", "cleanup:NaN:a"]);
  });

  it("runs previous cleanup before next effect with latest closure values", () => {
    const events: string[] = [];

    function Probe({
      trigger,
      label,
      onEvent,
    }: {
      trigger: number;
      label: string;
      onEvent: (msg: string) => void;
    }) {
      useHook(() => {
        onEvent(`run:${trigger}:${label}`);
        return () => onEvent(`cleanup:${trigger}:${label}`);
      }, [trigger]);
      return null;
    }

    const { rerender, unmount } = render(
      <Probe
        trigger={1}
        label="first"
        onEvent={(msg) => events.push(`cb1:${msg}`)}
      />,
    );
    expect(events).toEqual(["cb1:run:1:first"]);

    rerender(
      <Probe
        trigger={1}
        label="ignored-while-same-trigger"
        onEvent={(msg) => events.push(`cb2:${msg}`)}
      />,
    );
    expect(events).toEqual(["cb1:run:1:first"]);

    rerender(
      <Probe
        trigger={2}
        label="second"
        onEvent={(msg) => events.push(`cb3:${msg}`)}
      />,
    );
    expect(events).toEqual([
      "cb1:run:1:first",
      "cb1:cleanup:1:first",
      "cb3:run:2:second",
    ]);

    unmount();
    expect(events).toEqual([
      "cb1:run:1:first",
      "cb1:cleanup:1:first",
      "cb3:run:2:second",
      "cb3:cleanup:2:second",
    ]);
  });

  it("re-runs when trigger array length changes", () => {
    const events: string[] = [];

    function Probe({ triggers }: { triggers: readonly unknown[] }) {
      useHook(() => {
        const key = triggers.join(",");
        events.push(`run:${key}`);
        return () => {
          events.push(`cleanup:${key}`);
        };
      }, triggers);
      return null;
    }

    const { rerender, unmount } = render(<Probe triggers={[1]} />);
    expect(events).toEqual(["run:1"]);

    rerender(<Probe triggers={[1, 2]} />);
    expect(events).toEqual(["run:1", "cleanup:1", "run:1,2"]);

    rerender(<Probe triggers={[1]} />);
    expect(events).toEqual([
      "run:1",
      "cleanup:1",
      "run:1,2",
      "cleanup:1,2",
      "run:1",
    ]);

    unmount();
    expect(events).toEqual([
      "run:1",
      "cleanup:1",
      "run:1,2",
      "cleanup:1,2",
      "run:1",
      "cleanup:1",
    ]);
  });

  it("re-runs effect and cleanup cleanly under StrictMode double-mount", () => {
    const events: string[] = [];

    function Probe({ trigger }: { trigger: number }) {
      useHook(() => {
        events.push(`run:${trigger}`);
        return () => {
          events.push(`cleanup:${trigger}`);
        };
      }, [trigger]);
      return null;
    }

    const { rerender, unmount } = render(
      <StrictMode>
        <Probe trigger={1} />
      </StrictMode>,
    );
    expect(events).toEqual(["run:1", "cleanup:1", "run:1"]);

    rerender(
      <StrictMode>
        <Probe trigger={2} />
      </StrictMode>,
    );
    expect(events).toEqual([
      "run:1",
      "cleanup:1",
      "run:1",
      "cleanup:1",
      "run:2",
    ]);

    unmount();
    expect(events).toEqual([
      "run:1",
      "cleanup:1",
      "run:1",
      "cleanup:1",
      "run:2",
      "cleanup:2",
    ]);
  });

  it("does not double-invoke stale cleanup on unmount if effect throws mid-run", () => {
    const cleanups: number[] = [];

    function Probe({
      trigger,
      shouldThrow,
    }: {
      trigger: number;
      shouldThrow: boolean;
    }) {
      useHook(() => {
        if (shouldThrow) throw new Error("boom");
        return () => {
          cleanups.push(trigger);
        };
      }, [trigger]);
      return null;
    }

    const { rerender, unmount } = render(
      <Probe trigger={1} shouldThrow={false} />,
    );
    expect(() => rerender(<Probe trigger={2} shouldThrow={true} />)).toThrow(
      "boom",
    );
    expect(cleanups).toEqual([1]);

    unmount();
    expect(cleanups).toEqual([1]);
  });
});

describe("useTriggerLayoutEffect timing", () => {
  it("runs synchronously during layout commit before passive useTriggerEffect", () => {
    const order: string[] = [];

    function Probe({ trigger }: { trigger: number }) {
      useTriggerEffect(() => {
        order.push(`passive:${trigger}`);
      }, [trigger]);
      useTriggerLayoutEffect(() => {
        order.push(`layout:${trigger}`);
      }, [trigger]);
      return null;
    }

    render(<Probe trigger={1} />);
    expect(order).toEqual(["layout:1", "passive:1"]);
  });
});
