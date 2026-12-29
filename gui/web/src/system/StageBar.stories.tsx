import type { Meta, StoryObj } from "@storybook/react-vite";
import { useState } from "react";
import { userEvent, within } from "storybook/test";
import { viewportStoryParameters } from "../storybook/storyLayout";
import type { StageId } from "../types/stage";
import { StageBar, type StageBarProps } from "./StageBar";

const meta: Meta<typeof StageBar> = {
  title: "System/StageBar",
  component: StageBar,
  tags: ["autodocs"],
  parameters: {
    ...viewportStoryParameters,
    docs: {
      ...viewportStoryParameters.docs,
      description: {
        component:
          "Five stages in one tab list. Standing alone, a container under 1100 px shows the inactive segments as icons only (a container query, so the same story fits 360 and 1280). In the App header the segments show every label when the header can hold all five and a readable project name, and the active one only when it cannot. The phone form is a tab bar: a 24 px icon over an 11 px label. Record says nothing when idle (or a quiet Mic on circle while the host mic is live in an open room and you are on another stage, with a small camera beside whatever it says while the host's camera is on), then a count while people wait, the red take clock while live, Paused, a ring while saving, the offline glyph while reconnecting and an amber dot for any alert.\n\n**Motion.** The active segment moves with `--motion-panel` once the animation pass lands; nothing animates in this slice.",
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof StageBar>;

function Bar(props: Partial<StageBarProps>) {
  const [active, setActive] = useState<StageId>(props.active ?? "edit");
  return (
    <div style={{ padding: "var(--space-5)" }}>
      <StageBar {...props} active={active} onSelect={setActive} />
    </div>
  );
}

export const Desktop: Story = {
  render: () => <Bar />,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const edit = canvas.getByRole("tab", { name: /Edit/ });
    edit.focus();
    await userEvent.keyboard("{ArrowRight}");

    await userEvent.keyboard("{Home}");
  },
};

export const Narrow: Story = {
  render: () => (
    <div style={{ maxInlineSize: "30rem" }}>
      <Bar active="prepare" />
    </div>
  ),
  play: async ({ canvasElement }) => {
    await userEvent.click(
      within(canvasElement).getByRole("tab", { name: /Review/ }),
    );
  },
};

export const Phone: Story = {
  render: () => <Bar form="tabs" active="review" />,
};

export const AllBadges: Story = {
  render: () => (
    <Bar
      badges={{
        record: { kind: "offline", count: 2 },
        prepare: { kind: "running" },
        edit: { kind: "not-yet" },
        review: { kind: "needs-you", count: 6 },
        deliver: { kind: "failed" },
      }}
    />
  ),
};

export const DoneBadge: Story = {
  render: () => <Bar active="deliver" badges={{ prepare: { kind: "done" } }} />,
};

const live = { kind: "live", clockMs: 724000, receivedAtMs: null } as const;

export const RecordIdle: Story = {
  render: () => <Bar record={{ kind: "idle" }} />,
};

export const RecordMicOn: Story = {
  render: () => <Bar active="edit" record={{ kind: "mic" }} />,
};

export const RecordPeopleWaiting: Story = {
  render: () => <Bar record={{ kind: "waiting", count: 2 }} />,
};

export const RecordLive: Story = {
  render: () => <Bar record={live} />,
};

export const RecordLivePhone: Story = {
  render: () => <Bar form="tabs" active="review" record={live} />,
};

export const RecordLivePhoneHour: Story = {
  render: () => (
    <Bar form="tabs" active="review" record={{ ...live, clockMs: 3723000 }} />
  ),
};

export const RecordPausedPhone: Story = {
  render: () => <Bar form="tabs" active="review" record={{ kind: "paused" }} />,
};

export const RecordPaused: Story = {
  render: () => <Bar record={{ kind: "paused" }} />,
};

export const RecordSaving: Story = {
  render: () => <Bar record={{ kind: "saving", progress: 0.4 }} />,
};

export const RecordReconnecting: Story = {
  render: () => <Bar record={{ kind: "reconnecting" }} />,
};

export const RecordAlert: Story = {
  render: () => <Bar record={{ kind: "alert" }} />,
};

export const GuestEditor: Story = {
  render: () => <Bar stages={["edit", "review"]} />,
};
