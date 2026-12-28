import type { Meta, StoryObj } from "@storybook/react-vite";
import { expect, fn, userEvent, waitFor, within } from "storybook/test";
import { useDawStore } from "../../state/dawStore";
import { inspectKeyOf } from "../../state/selection";
import { largeText } from "../../storybook/largeText";
import {
  portaledOverlayParameters,
  studioViewports,
  viewportStoryParameters,
} from "../../storybook/storyLayout";
import { episode, selections } from "../../test/episodeFixture";
import { episodeBeforeEach, withEpisode } from "../../test/withEpisode";
import type { HistoryEntryId } from "../../types/project";
import { StageFrame } from "../frame/StageFrame";
import { EditWorkspace, type EditWorkspaceProps } from "./EditWorkspace";
import { EDIT_SHEETS } from "./editSheets";

type Args = EditWorkspaceProps & { guestShare?: boolean };

/** Stands in for the stage hosts: Edit mounts only while Edit is the stage. */
function Host(props: EditWorkspaceProps) {
  const stage = useDawStore((s) => s.stage);
  return stage === "edit" ? (
    <EditWorkspace {...props} />
  ) : (
    <p style={{ padding: "var(--space-5)" }}>The {stage} stage goes here.</p>
  );
}

const meta: Meta<Args> = {
  title: "Stages/Edit/Workspace",
  component: EditWorkspace,
  beforeEach: episodeBeforeEach,
  render: ({ guestShare, ...props }) => (
    <StageFrame guestShare={guestShare} sheets={EDIT_SHEETS}>
      {() => (
        <>
          <Host guestShare={guestShare} {...props} />
        </>
      )}
    </StageFrame>
  ),
  decorators: [
    withEpisode,
    (Story) => (
      <div data-daw-app-chrome>
        <Story />
      </div>
    ),
  ],
  parameters: {
    ...viewportStoryParameters,
    ...portaledOverlayParameters,
    viewport: { options: studioViewports },
    episode: {},
    docs: {
      description: {
        component:
          "The Edit stage host: the timeline with its track headers, the Script pane, the Inspector and the sheets that hang off them. The corner holds fit, zoom and the Script toggle; the eye opens the View popover and the + row under the last track adds audio, a track or a chapter.\n\n**Motion.** Nothing in the workspace animates: the Script pane and the divider change width in one frame, and the Inspector card floats over the lanes without moving them. The Mix sheet uses the system Sheet's own motion (`--motion-hover`, the phone detents); the View popover appears in place.\n\n**Per-stage view.** Zoom and scroll belong to the stage: leaving Edit saves them, coming back restores them. The Script pane's scroll position is saved when the pane unmounts.",
      },
    },
  },
  globals: { viewport: { value: "desktop", isRotated: false } },
};

export default meta;
type Story = StoryObj<Args>;

const WIDE_ONLY_REASON =
  "The play needs the side-by-side desktop workspace and a 360 px viewport selects the phone one.";

const phone = {
  globals: { viewport: { value: "mobile360", isRotated: false } },
} as const;

export const Desktop: Story = {
  tags: ["wide-only"],
  parameters: { wideOnlyReason: WIDE_ONLY_REASON },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      await canvas.findByRole("group", { name: "Tracks" }),
    ).toBeVisible();
    await expect(canvas.getByRole("region", { name: "Script" })).toBeVisible();
    await expect(
      canvas.getByRole("separator", { name: "Resize Script" }),
    ).toBeVisible();
    await expect(
      canvas.getByRole("group", { name: "Timeline view" }),
    ).toBeVisible();
  },
};

export const LargeTextCornerBelowLanes: Story = {
  tags: ["wide-only"],
  parameters: { wideOnlyReason: WIDE_ONLY_REASON },
  beforeEach: largeText,
};

export const SwitchAndReturn: Story = {
  tags: ["wide-only"],
  parameters: { wideOnlyReason: WIDE_ONLY_REASON },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(
      await canvas.findByRole("button", { name: "Zoom in" }),
    );
    const zoomed = useDawStore.getState().zoomPxPerSec;
    const stages = canvas.getAllByRole("tablist", { name: "Stages" })[0];
    if (!stages) throw new Error("Expected Stages tablist");
    await userEvent.click(within(stages).getByRole("tab", { name: /Review/ }));
    await waitFor(() =>
      expect(canvasElement.querySelector(".timeline-scroll")).toBeNull(),
    );
    await userEvent.click(within(stages).getByRole("tab", { name: /Edit/ }));
    await waitFor(() =>
      expect(canvasElement.querySelector(".timeline-scroll")).not.toBeNull(),
    );
    await expect(useDawStore.getState().zoomPxPerSec).toBe(zoomed);
    await expect(useDawStore.getState().userZoomed).toBe(true);
  },
};

export const EyePopover: Story = {
  tags: ["wide-only"],
  parameters: { wideOnlyReason: WIDE_ONLY_REASON },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(
      await canvas.findByRole("button", { name: "View options" }),
    );
    const popover = await within(document.body).findByRole("dialog", {
      name: "View options",
    });
    await expect(useDawStore.getState().openSheet).toBeNull();
    await waitFor(() =>
      expect(
        within(popover).getByRole("group", { name: "Display options" }),
      ).toBeVisible(),
    );
    await waitFor(() =>
      expect(
        within(popover).getByRole("group", { name: "Waveform scale" }),
      ).toBeVisible(),
    );
  },
};

export const InspectorClosed: Story = {
  tags: ["wide-only"],
  parameters: {
    wideOnlyReason: WIDE_ONLY_REASON,
    episode: { selection: selections.clip },
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      await canvas.findByRole("toolbar", { name: "Selection actions" }),
    ).toBeVisible();
    await expect(canvas.queryByRole("dialog")).toBeNull();
  },
};

export const InspectorOnClip: Story = {
  tags: ["wide-only"],
  parameters: {
    wideOnlyReason: WIDE_ONLY_REASON,
    episode: {
      selection: selections.clip,
      state: { inspectorKey: inspectKeyOf(selections.clip) },
    },
  },
  play: async ({ canvasElement }) => {
    const card = await within(canvasElement).findByRole("dialog", {
      name: "Inspector",
    });
    await expect(
      within(card).getByRole("heading", {
        name: /^Mira · \d\d:\d\d\.\d{3} to \d\d:\d\d\.\d{3}$/,
        level: 2,
      }),
    ).toBeVisible();
    await expect(card).toBeVisible();
    await expect(
      within(card).getByRole("button", { name: "Close" }),
    ).toBeVisible();
  },
};

export const InspectorPhone: Story = {
  ...phone,
  parameters: {
    episode: {
      selection: selections.track,
      state: { inspectorKey: inspectKeyOf(selections.track) },
    },
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      await canvas.findByRole("group", { name: "Tracks" }),
    ).toBeVisible();
    if (!onPhone(canvasElement)) return;
    const sheet = await canvas.findByRole("dialog");
    await expect(
      within(sheet).getByRole("slider", { name: "Sheet height" }),
    ).toHaveAttribute("aria-valuetext", "Half height");
    await expect(
      within(sheet).getByRole("toolbar", { name: "Edit actions" }),
    ).toBeVisible();
    await expect(
      within(sheet).queryByRole("button", { name: "Inspect" }),
    ).toBeNull();
  },
};

export const WithActionBar: Story = {
  tags: ["wide-only"],
  parameters: {
    wideOnlyReason: WIDE_ONLY_REASON,
    episode: { selection: selections.exactRange },
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const bar = await canvas.findByRole("toolbar", {
      name: "Selection actions",
    });
    await expect(bar).toBeVisible();
    await expect(
      within(bar).getByRole("button", { name: "Cut" }),
    ).toBeVisible();
    await expect(canvas.queryByRole("dialog")).toBeNull();
  },
};

function blockedKeepProject() {
  const base = episode();
  return {
    ...base,
    applied_edits: {
      ...base.applied_edits,
      records: base.applied_edits.records.map((record) => ({
        ...record,
        restore: {
          state: "blocked" as const,
          code: "overlaps" as const,
          message: "Restore the later cut first",
          blocked_by: ["later-edit"],
        },
      })),
    },
  };
}

export const SeamKeepBlocked: Story = {
  tags: ["wide-only"],
  parameters: {
    wideOnlyReason: WIDE_ONLY_REASON,
    episode: { project: blockedKeepProject(), selection: selections.seam },
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const bar = await canvas.findByRole("toolbar", {
      name: "Selection actions",
    });
    await expect(
      within(bar).getByRole("button", { name: "Keep" }),
    ).toHaveAccessibleDescription("Restore the later cut first");
    await expect(
      within(bar).getByText("Restore the later cut first"),
    ).toBeVisible();
  },
};

export const ScriptCollapsed: Story = {
  tags: ["wide-only"],
  parameters: {
    wideOnlyReason: WIDE_ONLY_REASON,
    episode: { state: { scriptCollapsed: true } },
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      await canvas.findByRole("group", { name: "Tracks" }),
    ).toBeVisible();
    await expect(canvas.queryByRole("region", { name: "Script" })).toBeNull();
    await expect(
      canvas.getByRole("button", { name: "Show or hide Script" }),
    ).toHaveAttribute("aria-pressed", "false");
  },
};

export const ScriptFocus: Story = {
  tags: ["wide-only"],
  parameters: {
    wideOnlyReason: WIDE_ONLY_REASON,
    episode: { state: { scriptFocus: true } },
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      await canvas.findByRole("region", { name: "Script" }),
    ).toBeVisible();
    await expect(
      canvasElement.querySelector<HTMLElement>(".edit-timeline-col")?.hidden,
    ).toBe(true);
    await expect(
      canvas.getByRole("slider", { name: "Episode overview" }),
    ).toHaveClass("sys-overview--32");
  },
};

export const TabletStacked: Story = {
  globals: { viewport: { value: "tablet", isRotated: false } },
  play: async ({ canvasElement }) => {
    await expect(
      await within(canvasElement).findByRole("group", { name: "Tracks" }),
    ).toBeVisible();
  },
};

export const Empty: Story = {
  parameters: {
    episode: {
      project: episode({
        tracks: [],
        clips: { tracks: {}, clip_count: 0 },
        timeline_duration_sec: 0,
        transcript: { utterances: [] },
      }),
    },
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      await canvas.findByRole("button", { name: /^Import audio/ }),
    ).toBeVisible();
    await expect(canvas.getByRole("button", { name: "Record" })).toBeVisible();
  },
};

export const Loading: Story = {
  tags: ["storybook-only"],
  parameters: { episode: { state: { project: null, editSurface: "lanes" } } },
  play: async ({ canvasElement }) => {
    await expect(
      await within(canvasElement).findByRole("group", { name: "Tracks" }),
    ).toHaveAttribute("aria-busy", "true");
  },
};

export const LoadError: Story = {
  args: {
    loadFailure: {
      source: "shell",
      cause: { audience: "host", kind: "not-answering" },
      name: "Rosa and Maya",
      onRetry: fn(),
    },
  },
  // On a phone with the Script collapsed the cover is still the stage body.
  parameters: {
    episode: {
      state: { project: null, editSurface: "lanes", scriptCollapsed: true },
    },
  },
  play: async ({ args, canvasElement }) => {
    const cover = await within(canvasElement).findByRole("alert");
    await userEvent.click(
      within(cover).getByRole("button", { name: "Try again" }),
    );
    await expect(args.loadFailure?.onRetry).toHaveBeenCalledOnce();
  },
};

// jsdom has no media queries, so only a real phone viewport mounts the phone surface.
const onPhone = (el: HTMLElement) =>
  el.querySelector(".edit-workspace--phone") !== null;

export const PhoneTimeline: Story = {
  ...phone,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      await canvas.findByRole("group", { name: "Tracks" }),
    ).toBeVisible();
    if (!onPhone(canvasElement)) return;
    await expect(
      canvas.getByRole("group", { name: "Edit surface" }),
    ).toBeVisible();
    await expect(
      canvas.getByRole("group", { name: "Timeline view" }),
    ).toBeVisible();
    await expect(
      canvas.getByRole("button", { name: "Timeline" }),
    ).toHaveAttribute("aria-pressed", "true");
    await expect(
      canvas.getByRole("slider", { name: "Episode overview" }),
    ).toHaveClass("sys-overview--16");
  },
};

export const PhoneScript: Story = {
  ...phone,
  parameters: { episode: { state: { editSurface: "text" } } },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      await canvas.findByRole("region", { name: "Script" }),
    ).toBeVisible();
    if (!onPhone(canvasElement)) return;
    await expect(
      canvas.getByRole("button", { name: "Script" }),
    ).toHaveAttribute("aria-pressed", "true");
    await expect(
      canvas.getByRole("slider", { name: "Episode overview" }),
    ).toHaveClass("sys-overview--16");
    await userEvent.click(canvas.getByRole("button", { name: "Timeline" }));
    await waitFor(() =>
      expect(useDawStore.getState().editSurface).toBe("lanes"),
    );
  },
};

export const PhoneMix: Story = {
  ...phone,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      await canvas.findByRole("group", { name: "Tracks" }),
    ).toBeVisible();
    if (!onPhone(canvasElement)) return;
    const mix = canvas.getByRole("button", { name: "Mix" });
    await userEvent.click(mix);
    await waitFor(() => expect(useDawStore.getState().openSheet).toBe("mix"));
  },
};

const phoneCoachState = {
  pointerKind: "coarse",
  editSurface: "lanes",
} as const;

/** The Undo tip raised by a cut, under the real phone header and above the surface switch. */
export const PhoneUndoHint: Story = {
  ...phone,
  parameters: { episode: { state: phoneCoachState } },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      await canvas.findByRole("group", { name: "Tracks" }),
    ).toBeVisible();
    if (!onPhone(canvasElement)) return;
    useDawStore
      .getState()
      .announceStatus("Cut to clipboard", { undo: "h1" as HistoryEntryId });
    await expect(
      await canvas.findByText("Two-finger tap to undo"),
    ).toBeVisible();
  },
};

/** Arming opens the docked Range sheet over the corner, so no tip is raised to be hidden by it. */
export const PhoneRangeHint: Story = {
  ...phone,
  parameters: { episode: { state: phoneCoachState } },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      await canvas.findByRole("group", { name: "Tracks" }),
    ).toBeVisible();
    if (!onPhone(canvasElement)) return;
    await userEvent.click(canvas.getByRole("button", { name: "Select range" }));
    await expect(canvas.queryByText("Drag across a lane to select")).toBeNull();
  },
};

/** The range tip on a tablet, where arming opens no sheet over the corner. e2e-storybook/coach-tip.spec.ts checks the tip at a tablet width; the sweep's own viewport may be a phone. */
export const TabletRangeHint: Story = {
  globals: { viewport: { value: "tablet", isRotated: false } },
  parameters: { episode: { state: phoneCoachState } },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      await canvas.findByRole("group", { name: "Tracks" }),
    ).toBeVisible();
    const selectRange = canvas.getAllByRole("button", {
      name: "Select range",
    })[0];
    if (!selectRange) throw new Error("Expected Select range button");
    await userEvent.click(selectRange);
  },
};

export const GuestEditor: Story = {
  args: { guestShare: true },
  parameters: { episode: { role: "editor" } },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      await canvas.findByRole("group", { name: "Tracks" }),
    ).toBeVisible();
    await expect(
      canvas.getByRole("button", { name: "Fit session width" }),
    ).toBeEnabled();
  },
};

export const GuestViewer: Story = {
  args: { guestShare: true },
  parameters: {
    episode: { role: "viewer" },
    docs: {
      description: {
        story:
          "A view link reaches Edit only by a deep link, which the stage host will turn into the cover. The workspace itself stays read-only: no + row, and Alt-click shows no split guide.",
      },
    },
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      await canvas.findByRole("group", { name: "Tracks" }),
    ).toBeVisible();
    await expect(canvas.queryByRole("button", { name: "+" })).toBeNull();
  },
};
