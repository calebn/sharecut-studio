import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../../state/dawStore";
import { clipRow, minimalProject } from "../../test/fixtures";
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

describe("PendingTargetNote script line", () => {
  const replace = (source_map: never[]) => ({
    kind: "replace" as const,
    from_sec: 20,
    to_sec: 30,
    track_ids: ["t1"],
    script: "…a line…",
    source_map,
  });

  it("shows the line to read while the target holds", () => {
    useDawStore.getState().setPendingRecordTarget({
      kind: "replace",
      from_sec: 20,
      to_sec: 30,
      track_ids: ["t1"],
      script: "…a line…",
    });
    useDawStore.setState({
      project: minimalProject({
        timeline_duration_sec: 100,
        clips: { clip_count: 1, tracks: { t1: [clipRow({ track_id: "t1" })] } },
      }),
    });
    render(<PendingTargetNote />);
    expect(screen.getByText("…a line…")).toBeVisible();
  });

  it("hides the line once the words changed", async () => {
    useDawStore.getState().setPendingRecordTarget(replace([]));
    useDawStore.setState({
      project: minimalProject({
        timeline_duration_sec: 100,
        clips: {
          clip_count: 1,
          tracks: {
            t1: [
              clipRow({
                track_id: "t1",
                timeline_start: 0,
                timeline_end: 100,
                source_end: 100,
              }),
            ],
          },
        },
      }),
    });
    render(<PendingTargetNote />);
    expect(await screen.findByText(/^Those words changed/)).toBeVisible();
    expect(screen.queryByText("…a line…")).toBeNull();
  });
});
