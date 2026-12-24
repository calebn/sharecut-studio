import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { QueueRowProps } from "../system/QueueRow";
import { type ReviewContent, ReviewQueue } from "./ReviewQueue";
import type { ReviewItem } from "./reviewQueueModel";

const { drawn } = vi.hoisted(() => ({ drawn: [] as unknown[] }));
vi.mock("../system/QueueRow", async (importOriginal) => {
  const real = await importOriginal<typeof import("../system/QueueRow")>();
  return {
    ...real,
    QueueRow: (props: QueueRowProps) => {
      drawn.push(props.snippet);
      return <real.QueueRow {...props} />;
    },
  };
});

const items: ReviewItem[] = Array.from({ length: 40 }, (_, i) => ({
  id: `s${i}`,
  kind: "filler",
  at: i * 10,
  savedSeconds: 1,
}));
/** Fresh objects with the same words each time, as a saved edit makes them. */
const content = (item: ReviewItem): ReviewContent => ({
  row: { snippet: `Cut ${item.id}`, time: `0:${item.at}` },
  card: { title: `Cut ${item.id}`, time: `0:${item.at}` },
});

function queue(props: Partial<Parameters<typeof ReviewQueue>[0]> = {}) {
  return (
    <ReviewQueue
      items={items}
      content={content}
      selectedId="s1"
      filter="all"
      onFilter={() => undefined}
      onSelect={() => undefined}
      {...props}
    />
  );
}

describe("ReviewQueue rows", () => {
  beforeEach(() => {
    drawn.length = 0;
  });

  it("draws only the rows that change when the selection moves", () => {
    const { rerender } = render(queue());
    expect(drawn).toHaveLength(items.length);
    drawn.length = 0;
    rerender(queue({ selectedId: "s2" }));
    expect(drawn).toEqual(["Cut s1", "Cut s2"]);
  });

  it("draws a row again when its own words, value or state change", () => {
    const { rerender } = render(queue());
    drawn.length = 0;
    const next = (item: ReviewItem): ReviewContent => {
      const { row, card } = content(item);
      if (item.id === "s3") return { row: { ...row, value: "0.8 s" }, card };
      if (item.id === "s4") return { row: { ...row, snippet: "New" }, card };
      return { row, card };
    };
    rerender(queue({ content: next }));
    expect(drawn).toEqual(["Cut s3", "New"]);
    expect(screen.getByText("0.8 s")).toBeVisible();
    drawn.length = 0;
    rerender(
      queue({
        content: next,
        items: items.map((item) =>
          item.id === "s5" ? { ...item, blocked: true } : item,
        ),
      }),
    );
    expect(drawn).toEqual(["Cut s5"]);
  });

  it("draws none of the others when one leaves the queue", () => {
    const { rerender } = render(queue());
    drawn.length = 0;
    rerender(queue({ items: items.filter((item) => item.id !== "s1") }));
    expect(drawn).toEqual([]);
    expect(screen.queryByText("Cut s1")).toBeNull();
    expect(screen.getByText("Cut s2")).toBeVisible();
  });

  it("calls the handler of the latest render from a row it did not redraw", async () => {
    const before = vi.fn();
    const after = vi.fn();
    const { rerender } = render(queue({ onSelect: before }));
    drawn.length = 0;
    rerender(queue({ onSelect: after }));
    expect(drawn).toEqual([]);
    await userEvent.click(screen.getByText("Cut s7"));
    expect(before).not.toHaveBeenCalled();
    expect(after).toHaveBeenCalledExactlyOnceWith("s7");
  });
});
