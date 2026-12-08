import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../../state/dawStore";
import { PendingTargetNote } from "./PendingTargetNote";

describe("PendingTargetNote live region", () => {
  beforeEach(() => {
    useDawStore.getState().setPendingRecordTarget({
      kind: "insert",
      at_sec: 724,
      source_map: [],
    });
  });

  it("puts the status container in the document before it holds any text", () => {
    const seen: string[] = [];
    const original = Node.prototype.appendChild;
    const spy = vi
      .spyOn(Node.prototype, "appendChild")
      .mockImplementation(function <T extends Node>(this: Node, node: T): T {
        if (node instanceof Element && node.matches('[role="status"]')) {
          seen.push(node.textContent ?? "");
        }
        return original.call(this, node) as T;
      });
    render(<PendingTargetNote />);
    spy.mockRestore();
    expect(seen).toEqual([""]);
  });

  it("fills the container after it is in the document", async () => {
    render(<PendingTargetNote />);
    expect(await screen.findByRole("status")).toHaveTextContent(
      "The audio at that spot changed. Pick the spot again in Edit.",
    );
  });
});
