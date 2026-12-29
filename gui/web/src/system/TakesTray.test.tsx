import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentType } from "react";
import { describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import { TakesTray } from "./TakesTray";
import * as stories from "./TakesTray.stories";
import type { TakeInput } from "./takesTrayModel";

const JON = { name: "Jon", colorIndex: 3 };
const MAYA = { name: "Maya Okafor", colorIndex: 0 };

const TAKES: TakeInput[] = [
  {
    id: "t1",
    number: 1,
    lengthSec: 600,
    people: [
      { person: MAYA, line: { kind: "saved" } },
      { person: JON, line: { kind: "saved" }, clipTimes: ["02:14"] },
    ],
  },
  {
    id: "t2",
    number: 2,
    lengthSec: 300,
    people: [
      { person: MAYA, line: { kind: "saved" } },
      { person: JON, line: { kind: "land-failed" } },
    ],
  },
];

describe("TakesTray", () => {
  it("says so when there are no takes", () => {
    render(<TakesTray takes={[]} />);
    expect(screen.getByText(/No takes yet/)).toBeInTheDocument();
    expect(screen.queryByRole("list")).toBeNull();
  });

  it("lists one row per take in a named list", () => {
    render(<TakesTray takes={TAKES} />);
    const list = screen.getByRole("list", { name: "Takes" });
    expect(within(list).getByText("Take 1")).toBeInTheDocument();
    expect(within(list).getByText("Take 2")).toBeInTheDocument();
  });

  it("expands a take to its per-person lines and collapses it again", async () => {
    render(<TakesTray takes={TAKES} />);
    expect(screen.queryByText("Saved · Clipped 1 time · 02:14")).toBeNull();
    const toggle = screen.getByRole("button", { name: /Take 1/ });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(
      screen.getByText("Saved · Clipped 1 time · 02:14"),
    ).toBeInTheDocument();
    await userEvent.click(toggle);
    expect(screen.queryByText("Saved · Clipped 1 time · 02:14")).toBeNull();
  });

  it("prints who clipped on the take row without expanding it", () => {
    render(<TakesTray takes={TAKES} />);
    expect(
      screen.getByText("10:00 · 2 people · Jon clipped 1 time"),
    ).toBeInTheDocument();
    expect(screen.getByText("5:00 · 2 people")).toBeInTheDocument();
  });

  it("starts with the named takes expanded", () => {
    render(<TakesTray takes={TAKES} defaultExpanded={["t2"]} />);
    expect(
      screen.getByText("Couldn't add to the timeline"),
    ).toBeInTheDocument();
  });

  it("offers Hear for a landed take and Retry for a failed line", async () => {
    const onHear = vi.fn();
    const onRetry = vi.fn();
    render(
      <TakesTray
        takes={TAKES}
        defaultExpanded={["t2"]}
        onHear={onHear}
        onRetry={onRetry}
      />,
    );
    expect(screen.getAllByRole("button", { name: /^Hear/ })).toHaveLength(1);
    await userEvent.click(screen.getByRole("button", { name: "Hear Take 1" }));
    expect(onHear).toHaveBeenCalledWith("t1");
    await userEvent.click(
      screen.getByRole("button", { name: "Retry Jon, Take 2" }),
    );
    expect(onRetry).toHaveBeenCalledWith("t2", "Jon");
  });

  it("shows no actions without handlers", () => {
    render(<TakesTray takes={TAKES} defaultExpanded={["t2"]} />);
    expect(screen.queryByRole("button", { name: /^Hear|^Retry/ })).toBeNull();
  });
});

setProjectAnnotations(preview);

const {
  Empty,
  Saved,
  LiveTake,
  Saving,
  MultipleSegments,
  LandFailed,
  WithClipping,
  ClippingTruncated,
  GuestOwnClipping,
  TwelveTakes,
  LongNamesPhone,
} = composeStories(stories);

async function runStory(story: object) {
  const Story = story as ComponentType & {
    args: object;
    play?: (context: object) => unknown;
  };
  for (const arg of Object.values(Story.args))
    (arg as { mockClear?: () => void } | undefined)?.mockClear?.();
  const { container } = render(<Story />);
  await Story.play?.({ canvasElement: container, args: Story.args });
  return container;
}

describe("TakesTray stories", () => {
  it("says there are no takes yet", async () => {
    const canvasElement = await runStory(Empty);
    expect(within(canvasElement).getByText(/No takes yet/)).toBeInTheDocument();
  });

  it("offers Hear on a saved take", async () => {
    const canvasElement = await runStory(Saved);
    const canvas = within(canvasElement);
    expect(canvas.getByText("Take 1")).toBeInTheDocument();
    expect(
      canvas.getByRole("button", { name: "Hear Take 1" }),
    ).toBeInTheDocument();
  });

  it("offers no Hear on the live take", async () => {
    const canvasElement = await runStory(LiveTake);
    const canvas = within(canvasElement);
    expect(canvas.getByText("Recording · 3:11 · 3 people")).toBeInTheDocument();
    expect(canvas.getAllByRole("button", { name: /^Hear/ })).toHaveLength(1);
  });

  it("shows each saving percentage and no Hear", async () => {
    const canvasElement = await runStory(Saving);
    const canvas = within(canvasElement);
    expect(canvas.getByText("Saving 40%")).toBeInTheDocument();
    expect(canvas.getByText("Saving 90%")).toBeInTheDocument();
    expect(
      canvas.queryByRole("button", { name: /^Hear/ }),
    ).not.toBeInTheDocument();
  });

  it("names who it is waiting for", async () => {
    const canvasElement = await runStory(MultipleSegments);
    const canvas = within(canvasElement);
    expect(
      canvas.getByText("Waiting for Jon to come back online"),
    ).toBeInTheDocument();
    expect(canvas.getAllByRole("button", { name: /^Hear/ })).toHaveLength(2);
  });

  it("keeps Retry on a take that failed to land", async () => {
    const canvasElement = await runStory(LandFailed);
    const canvas = within(canvasElement);
    expect(
      canvas.getByText("Couldn't add to the timeline"),
    ).toBeInTheDocument();
    await userEvent.click(
      canvas.getByRole("button", { name: "Retry Jon, Take 2" }),
    );
    expect(
      canvas.getByRole("button", { name: "Retry Jon, Take 2" }),
    ).toBeInTheDocument();
  });

  it("words the clipping on each take", async () => {
    const canvasElement = await runStory(WithClipping);
    const canvas = within(canvasElement);
    expect(
      canvas.getByText(
        "14:32 · 3 people · Jon clipped 3 times, Anneke de Vries clipped 1 time",
      ),
    ).toBeInTheDocument();
    expect(
      canvas.getByText("Saved · Clipped 3 times · 02:14, 05:40, 09:02"),
    ).toBeInTheDocument();
    expect(canvas.getByText("5:00 · 3 people")).toBeInTheDocument();
  });

  it("says later clipping was not recorded", async () => {
    const canvasElement = await runStory(ClippingTruncated);
    expect(
      within(canvasElement).getByText(
        "Saved · Clipped 3 times · 02:14, 05:40, 09:02 · later clipping not recorded",
      ),
    ).toBeInTheDocument();
  });

  it("shows a guest their own clipping and no Hear", async () => {
    const canvasElement = await runStory(GuestOwnClipping);
    const canvas = within(canvasElement);
    expect(
      canvas.getByText("7:01 · 1 person · Jon clipped 2 times"),
    ).toBeInTheDocument();
    expect(canvas.queryByRole("button", { name: /Hear/ })).toBeNull();
  });

  it("offers Hear on all twelve takes", async () => {
    const canvasElement = await runStory(TwelveTakes);
    expect(
      within(canvasElement).getAllByRole("button", { name: /^Hear/ }),
    ).toHaveLength(12);
  });

  it("keeps long names and long durations", async () => {
    const canvasElement = await runStory(LongNamesPhone);
    expect(
      within(canvasElement).getByText(
        "Waiting for Bartholomew Featherstonehaugh-Wellington to come back online",
      ),
    ).toBeInTheDocument();
    expect(
      within(canvasElement).getByText("1:02:05 · 3 people"),
    ).toBeInTheDocument();
  });
});
