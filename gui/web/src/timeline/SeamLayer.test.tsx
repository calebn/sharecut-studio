import { composeStory, setProjectAnnotations } from "@storybook/react-vite";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { userEvent as storyUser } from "storybook/test";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import * as api from "../api";
import { clearRegisteredCommands } from "../commands/execute";
import { registerDawCommands } from "../commands/register";
import { EditActionBar } from "../stage/edit/EditActionBar";
import { useDawStore } from "../state/dawStore";
import { Seam } from "../system/Seam";
import { expectNoA11yViolations } from "../test/a11y";
import {
  clipRow,
  editBoundaries,
  minimalProject,
  sampleTrack,
} from "../test/fixtures";
import { replayPointer } from "./hitReplay";
import { SeamLayer } from "./SeamLayer";
import * as stories from "./SeamLayer.stories";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  loadBoundaryContext: vi.fn(async () => ({ token: "ctx-token" })),
  rollClipJoin: vi.fn(async () => ({ queued: false })),
}));

const TRACK = "mira-voice";
const left = clipRow({
  id: "L",
  source_start: 0,
  source_end: 4,
  timeline_start: 0,
  timeline_end: 4,
  source_duration_sec: 60,
});
const right = clipRow({
  id: "R",
  source_start: 4,
  source_end: 9,
  timeline_start: 4,
  timeline_end: 9,
  source_duration_sec: 60,
});

function load(lane = [left, right]) {
  useDawStore.setState({
    project: minimalProject({
      tracks: [sampleTrack({ id: TRACK })],
      clips: { tracks: { [TRACK]: lane }, clip_count: lane.length },
      edit_boundaries: editBoundaries(lane),
    }),
    projectPath: "/tmp/episode",
    guestMode: null,
    shareCapabilities: null,
    joinMutationInFlight: false,
    selection: null,
  });
}

function mount(props: Partial<React.ComponentProps<typeof SeamLayer>> = {}) {
  const onRollPreview = vi.fn();
  const onSelectSeam = vi.fn();
  const view = render(
    <SeamLayer
      trackId={TRACK}
      zoomPxPerSec={100}
      rollPreview={null}
      onRollPreview={onRollPreview}
      isMoving={() => false}
      onSelectSeam={onSelectSeam}
      {...props}
    />,
  );
  return { ...view, onRollPreview, onSelectSeam };
}

beforeEach(() => {
  vi.mocked(api.rollClipJoin).mockClear();
  load();
});
afterEach(() => useDawStore.setState({ project: null, projectPath: "" }));

describe("SeamLayer", () => {
  it("draws a hollow diamond per touching pair at the seam's time", () => {
    const { container } = mount();
    const marks = container.querySelectorAll<HTMLElement>(".seam-mark");
    expect(marks).toHaveLength(1);
    expect(marks[0]?.style.left).toBe("400px");
    expect(container.querySelector(".sys-seam")).toHaveAttribute(
      "data-kind",
      "split",
    );
  });

  it("keeps a short-gap seam selectable and fixes its roll handle", () => {
    load([left, { ...right, timeline_start: 4.03, timeline_end: 9.03 }]);
    const { onSelectSeam } = mount();
    const hit = screen.getByRole("button", { name: /^Split at 0:04\.0/ });
    expect(hit).toHaveAttribute("data-hit-fixed", "true");
    fireEvent.click(hit);
    expect(onSelectSeam).toHaveBeenCalledWith("eb:L:R");
  });

  it("draws a filled diamond where a cut took time out", () => {
    load([left, { ...right, source_start: 7 }]);
    const { container } = mount();
    expect(container.querySelector(".sys-seam")).toHaveAttribute(
      "data-kind",
      "cut",
    );
    expect(
      screen.getByRole("button", { name: /^Cut at 0:04\.0, .*3\.0 s cut/ }),
    ).toBeInTheDocument();
  });

  it("selects the seam on press, and marks the selected one", () => {
    const { onSelectSeam } = mount();
    fireEvent.click(screen.getByRole("button", { name: /^Split at 0:04\.0/ }));
    expect(onSelectSeam).toHaveBeenCalledExactlyOnceWith("eb:L:R");
  });

  it("shows aria-pressed for the selected seam", () => {
    useDawStore.setState({
      selection: { kind: "seam", id: "eb:L:R", trackId: TRACK },
    });
    mount();
    expect(
      screen.getByRole("button", { name: /^Split at 0:04\.0/ }),
    ).toHaveAttribute("aria-pressed", "true");
  });

  it("hands focus back to the diamond it was selected from when the bar clears it", async () => {
    clearRegisteredCommands();
    registerDawCommands();
    useDawStore.setState({
      selection: { kind: "seam", id: "eb:L:R", trackId: TRACK },
    });
    function Stage() {
      const [root, setRoot] = useState<HTMLElement | null>(null);
      return (
        <div ref={setRoot}>
          <SeamLayer
            trackId={TRACK}
            zoomPxPerSec={100}
            rollPreview={null}
            onRollPreview={() => undefined}
            isMoving={() => false}
            onSelectSeam={() => undefined}
          />
          <EditActionBar form="dock" root={root} clear />
        </div>
      );
    }
    render(<Stage />);
    const bar = screen.getByRole("toolbar", { name: "Edit actions" });
    await userEvent.click(
      within(bar).getByRole("button", { name: "Clear selection" }),
    );
    await act(async () => {});
    expect(useDawStore.getState().selection).toBeNull();
    expect(
      screen.getByRole("button", { name: /^Split at 0:04\.0/ }),
    ).toHaveFocus();
  });

  it("registers as the roll hit target of its right clip for touch", () => {
    mount();
    const hit = screen.getByRole("button", { name: /^Split at 0:04\.0/ });
    expect(hit).toHaveAttribute("data-hit-kind", "roll");
    expect(hit).toHaveAttribute("data-hit-id", "R");
  });

  it("skips a seam beside a moving clip", () => {
    const { container } = mount({ isMoving: (id) => id === "R" });
    expect(container.querySelector(".seam-mark")).toBeNull();
  });

  it("follows a live roll of its own clips only", () => {
    const { container } = mount({
      rollPreview: { leftClipId: "L", rightClipId: "R", deltaSec: 0.5 },
    });
    expect(container.querySelector<HTMLElement>(".seam-mark")?.style.left).toBe(
      "450px",
    );
  });

  it("previews a drag on the lane's clips and saves one roll through the sheet's command on release", async () => {
    const { onRollPreview } = mount();
    const hit = screen.getByRole("button", { name: /^Split at 0:04\.0/ });
    fireEvent.pointerDown(hit, { pointerId: 1, button: 0, clientX: 100 });
    fireEvent.pointerMove(hit, { pointerId: 1, clientX: 120 });
    expect(onRollPreview).toHaveBeenLastCalledWith({
      leftClipId: "L",
      rightClipId: "R",
      deltaSec: 0.2,
    });
    fireEvent.pointerUp(hit, { pointerId: 1 });
    await vi.waitFor(() => expect(api.rollClipJoin).toHaveBeenCalledTimes(1));
    const [path, l, r, deltaSec, token] =
      vi.mocked(api.rollClipJoin).mock.calls[0] ?? [];
    expect([path, l, r, token]).toEqual([
      "/tmp/episode",
      "L",
      "R",
      "ctx-token",
    ]);
    expect(deltaSec).toBeCloseTo(0.2, 9);
    await vi.waitFor(() =>
      expect(onRollPreview).toHaveBeenLastCalledWith(null),
    );
  });

  it("preserves 0.1 ms fine Alt-roll precision and readout through getPxPerSec", async () => {
    const { container, onRollPreview } = mount({ zoomPxPerSec: 1000 });
    const hit = screen.getByRole("button", { name: /^Split at 0:04\.0/ });
    fireEvent.pointerDown(hit, {
      pointerId: 1,
      button: 0,
      clientX: 100,
      altKey: true,
    });
    fireEvent.pointerMove(hit, { pointerId: 1, clientX: 105, altKey: true });
    expect(container.querySelector(".sys-seam-readout")).toHaveTextContent(
      "+0.4 ms",
    );
    expect(onRollPreview).toHaveBeenLastCalledWith({
      leftClipId: "L",
      rightClipId: "R",
      deltaSec: 0.0004,
    });
    fireEvent.pointerUp(hit, { pointerId: 1, altKey: true });
    await vi.waitFor(() => expect(api.rollClipJoin).toHaveBeenCalledTimes(1));
    const [, , , deltaSec] = vi.mocked(api.rollClipJoin).mock.calls[0] ?? [];
    expect(deltaSec).toBeCloseTo(0.0004, 9);
  });

  it("takes no roll from an unarmed touch drag and rolls once the long press has armed it", () => {
    const { onRollPreview } = mount();
    const hit = screen.getByRole("button", { name: /^Split at 0:04\.0/ });
    fireEvent.pointerDown(hit, {
      pointerId: 3,
      pointerType: "touch",
      button: 0,
      clientX: 100,
    });
    fireEvent.pointerMove(hit, {
      pointerId: 3,
      pointerType: "touch",
      clientX: 160,
    });
    expect(onRollPreview).not.toHaveBeenCalled();
    fireEvent.pointerUp(hit, { pointerId: 3, pointerType: "touch" });

    const press = (type: "pointerdown" | "pointermove", x: number) =>
      replayPointer(
        type,
        hit,
        new PointerEvent(type, {
          pointerId: 4,
          pointerType: "touch",
          isPrimary: true,
          clientX: x,
        }),
      );
    press("pointerdown", 100);
    press("pointermove", 120);
    expect(onRollPreview).toHaveBeenLastCalledWith({
      leftClipId: "L",
      rightClipId: "R",
      deltaSec: 0.2,
    });
  });

  it("marks a seam on a view-only link fixed: it selects but never rolls", () => {
    useDawStore.setState({
      projectPath: "share:token",
      shareCapabilities: ["view"],
    });
    const { onRollPreview, onSelectSeam } = mount();
    const hit = screen.getByRole("button", { name: /^Split at 0:04\.0/ });
    expect(hit).toHaveAttribute("data-hit-fixed", "true");
    fireEvent.pointerDown(hit, { pointerId: 1, button: 0, clientX: 100 });
    fireEvent.pointerMove(hit, { pointerId: 1, clientX: 160 });
    fireEvent.pointerUp(hit, { pointerId: 1 });
    expect(onRollPreview).not.toHaveBeenCalled();
    expect(api.rollClipJoin).not.toHaveBeenCalled();
    fireEvent.click(hit);
    expect(onSelectSeam).toHaveBeenCalledExactlyOnceWith("eb:L:R");
  });

  it("does not mark a seam fixed for an editor", () => {
    mount();
    expect(
      screen.getByRole("button", { name: /^Split at 0:04\.0/ }),
    ).not.toHaveAttribute("data-hit-fixed");
  });

  it("has no axe violations", async () => {
    const { container } = mount();
    await expectNoA11yViolations(container);
  });
});

setProjectAnnotations(preview);

async function show(
  story: (typeof stories)[Exclude<keyof typeof stories, "default">],
) {
  const Story = composeStory({ ...story, play: undefined }, stories.default);
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  await Story.run({ canvasElement });
  return {
    canvasElement,
    args: Story.args as NonNullable<typeof stories.default.args> &
      Record<string, unknown>,
  };
}

describe("SeamLayer stories", () => {
  it("seam kinds story", async () => {
    const { canvasElement } = await show(stories.SeamKinds);
    const canvas = within(canvasElement);
    expect(
      canvas.getByRole("button", { name: /^Split at 0:04\.0/ }),
    ).toBeVisible();
    expect(
      canvas.getByRole("button", { name: /^Cut at 0:09\.0/ }),
    ).toBeVisible();
  });

  it("select by seam story", async () => {
    const { canvasElement, args } = await show(stories.SelectBySeam);
    await storyUser.click(
      within(canvasElement).getByRole("button", { name: /^Split at 0:04\.0/ }),
    );
    expect(args.onSelect).toHaveBeenCalledWith("eb:a:b");
  });

  it("rolling story", async () => {
    const { canvasElement } = await show(stories.Rolling);
    const hit = within(canvasElement).getByRole("button", {
      name: /^Split at 0:04\.0/,
    });
    fireEvent.pointerDown(hit, { pointerId: 1, button: 0, clientX: 160 });
    fireEvent.pointerMove(hit, { pointerId: 1, clientX: 180 });
    await waitFor(() =>
      expect(
        canvasElement.querySelector(".sys-seam-readout"),
      ).toHaveTextContent("+500 ms"),
    );
    fireEvent.pointerCancel(hit, { pointerId: 1 });
  });

  it("dense seams story", async () => {
    const { canvasElement } = await show(stories.DenseSeams);
    expect(
      within(canvasElement).getAllByRole("button", { name: /^Split at/ }),
    ).toHaveLength(7);
  });

  it("ignores right-click on a diamond seam and wakes roll controls only on primary press", () => {
    const { container, onRollPreview } = mount();
    const hit = container.querySelector(".sys-seam-hit") as HTMLButtonElement;
    fireEvent.pointerDown(hit, { pointerId: 1, button: 2, clientX: 400 });
    fireEvent.pointerMove(hit, { pointerId: 1, clientX: 420 });
    expect(onRollPreview).not.toHaveBeenCalled();

    fireEvent.pointerDown(hit, { pointerId: 2, button: 0, clientX: 400 });
    fireEvent.pointerMove(hit, { pointerId: 2, clientX: 420 });
    expect(onRollPreview).toHaveBeenCalled();
    fireEvent.pointerCancel(hit, { pointerId: 2 });
  });

  it("does not double-fire onPreview or onCommit when dragging a pill seam edge", async () => {
    const onPreview = vi.fn();
    const onCommit = vi.fn();
    const { container } = render(
      <Seam
        form="pill"
        removed="2.0 s"
        roll={{
          limits: () => ({ minMs: -200, maxMs: 200 }),
          onPreview,
          onCommit,
        }}
        onSelect={vi.fn()}
      />,
    );
    const edge = container.querySelector(
      '.sys-seam-edge[data-side="right"]',
    ) as HTMLElement;
    fireEvent.pointerDown(edge, { pointerId: 1, button: 0, clientX: 100 });
    fireEvent.pointerMove(edge, { pointerId: 1, clientX: 112 });
    expect(onPreview).toHaveBeenCalledTimes(1);
    fireEvent.pointerUp(edge, { pointerId: 1, clientX: 112 });
    expect(onCommit).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(onPreview).toHaveBeenCalledTimes(2));
  });
});
