import type { Meta, StoryObj } from "@storybook/react-vite";
import { useState } from "react";
import { expect, fn, within } from "storybook/test";
import { useDawStore } from "../../state/dawStore";
import { viewportStoryParameters } from "../../storybook/storyLayout";
import {
  type InspectorSection,
  InspectorSheet,
} from "../../system/InspectorSheet";
import { AnchorMark, Framed } from "../../system/inspectorSheetFixtures";
import {
  DIRECTED,
  sessionWith,
  withVideo,
} from "../../test/programStoryFixtures";
import { episodeBeforeEach, withEpisode } from "../../test/withEpisode";
import type { Selection } from "../../types/project";
import type { ProgramView } from "../../types/project.generated";
import { inspectorHeading } from "./inspectorHeading";
import { useShotSections } from "./shotSections";

const SHOT: Selection = { kind: "shot", id: "shot-2" };

function ShotCard({ phone = false }: { phone?: boolean }) {
  const selection = useDawStore((s) => s.selection);
  const project = useDawStore((s) => s.project);
  const sections: readonly InspectorSection[] =
    useShotSections(selection) ?? [];
  const [detent, setDetent] = useState<"half" | "full" | "dock">("half");
  const heading = inspectorHeading(selection, project);
  return (
    <Framed>
      {(bounds) => {
        const anchor = { x: bounds.width * 0.4, y: 72, width: 160, height: 40 };
        return phone ? (
          <InspectorSheet
            form="phone"
            icon={heading.icon}
            name={heading.name}
            sections={sections}
            detent={detent}
            onDetentChange={setDetent}
            onDismiss={fn()}
            onClose={fn()}
          />
        ) : (
          <>
            <AnchorMark anchor={anchor} />
            <InspectorSheet
              form="card"
              icon={heading.icon}
              name={heading.name}
              sections={sections}
              anchor={anchor}
              bounds={bounds}
              onClose={fn()}
            />
          </>
        );
      }}
    </Framed>
  );
}

function shotOverrides(
  overrides: Partial<ProgramView["shots"][number]>,
): ProgramView {
  return {
    ...DIRECTED,
    shots: DIRECTED.shots.map((shot) =>
      shot.id === "shot-2" ? { ...shot, ...overrides } : shot,
    ),
  };
}

const meta: Meta = {
  title: "Stages/Edit/ShotInspector",
  beforeEach: episodeBeforeEach,
  decorators: [withEpisode],
  render: () => <ShotCard />,
  parameters: {
    ...viewportStoryParameters,
    episode: {
      project: withVideo(DIRECTED),
      selection: SHOT,
      state: { stage: "edit", programSession: sessionWith() },
    },
    docs: {
      ...viewportStoryParameters.docs,
      description: {
        component:
          "A selected shot in the Inspector (`useShotSections`): its span, the angle chips, why the director chose this angle and what holds it, the Pin and Mark reviewed actions, and the Overlay section.",
      },
    },
  },
};

export default meta;
type Story = StoryObj;

export const Shot: Story = {
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByText("Why this angle")).toBeVisible();
    await expect(
      canvas.getByRole("button", { name: "Pin shot" }),
    ).toBeVisible();
    await expect(
      canvas.getByRole("button", { name: "Mark reviewed" }),
    ).toBeVisible();
  },
};

export const ShotPinned: Story = {
  parameters: {
    episode: {
      project: withVideo(
        shotOverrides({ source: "pinned", locked_by: "pin", reason: null }),
      ),
      selection: SHOT,
      state: { stage: "edit", programSession: sessionWith() },
    },
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(await canvas.findByText("Pinned by you")).toBeVisible();
    await expect(
      canvas.getByRole("button", { name: "Unpin shot" }),
    ).toBeVisible();
  },
};

export const ShotHeldByComment: Story = {
  parameters: {
    episode: {
      project: {
        ...withVideo(
          shotOverrides({ locked_by: "comment", held_by_comment: "c-held" }),
        ),
        comments: [
          {
            id: "c-held",
            body: "Stay on Tomas here, the laugh is the moment",
            author: "Mira",
            created_at: "2026-12-01T00:00:00Z",
            timeline_start: 9,
            timeline_end: 12,
            resolved: false,
          } as never,
        ],
      },
      selection: SHOT,
      state: { stage: "edit", programSession: sessionWith() },
    },
  },
  play: async ({ canvasElement }) => {
    await expect(
      await within(canvasElement).findByRole("button", {
        name: 'Held by a comment: "Stay on Tomas here, the laugh is the mom…"',
      }),
    ).toBeVisible();
  },
};

export const ShotSaving: Story = {
  parameters: {
    episode: {
      project: withVideo(DIRECTED),
      selection: SHOT,
      state: {
        stage: "edit",
        programSession: sessionWith({ inFlightShotIds: ["shot-2"] }),
      },
    },
  },
  play: async ({ canvasElement }) => {
    await expect(
      await within(canvasElement).findByRole("button", { name: "Pin shot" }),
    ).toHaveAttribute("data-tip", "Saving…");
  },
};

export const ShotPhone: Story = {
  render: () => <ShotCard phone />,
  parameters: {
    episode: {
      project: withVideo(DIRECTED),
      selection: SHOT,
      state: {
        stage: "edit",
        shellBreakpoint: "phone",
        programSession: sessionWith(),
      },
    },
  },
  play: async ({ canvasElement }) => {
    await expect(
      await within(canvasElement).findByText("Why this angle"),
    ).toBeVisible();
  },
};
