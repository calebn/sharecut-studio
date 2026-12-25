import type { Meta, StoryObj } from "@storybook/react-vite";
import { type ReactNode, useLayoutEffect, useState } from "react";
import {
  expect,
  fireEvent,
  fn,
  userEvent,
  waitFor,
  within,
} from "storybook/test";
import {
  portaledOverlayParameters,
  viewportStoryParameters,
} from "../storybook/storyLayout";
import type { StageId } from "../types/stage";
import { AppHeader, type AppHeaderProps } from "./AppHeader";
import { StageBar } from "./StageBar";

const meta: Meta<typeof AppHeader> = {
  title: "System/AppHeader",
  component: AppHeader,
  tags: ["autodocs"],
  decorators: [
    (Story) => (
      <main aria-label="Project">
        <Story />
      </main>
    ),
  ],
  parameters: {
    ...viewportStoryParameters,
    ...portaledOverlayParameters,
    docs: {
      ...viewportStoryParameters.docs,
      description: {
        component:
          "Project menu, Save indicator, Undo and Redo on the left; the Stage bar in the center; people, Invite and Commands and shortcuts on the right. On a tablet the Stage bar shows every label when the header can hold all five and a readable project name, and trims the Save text, then labels, then people when it cannot. The Stage bar hides when the header is narrower than 40rem (the phone has the tab bar instead) and people shrink to one avatar and a count. A host can slot its own people control; the Project menu ends with an Appearance row.\n\n**Motion.** None in this slice. Menu opens with `--motion-hover` through `ui/Menu`; the Save check fades with `--motion-state` once the animation pass lands.",
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof AppHeader>;

const people = [
  { name: "Maya Chen", colorIndex: 0 },
  { name: "Rosa Diaz", colorIndex: 1 },
  { name: "Tom Park", colorIndex: 2 },
  { name: "Ines Ortiz", colorIndex: 3 },
  { name: "Lee Kim", colorIndex: 4 },
];

function Header(
  props: Partial<AppHeaderProps> & {
    withStages?: boolean;
    stageIds?: readonly StageId[];
  },
) {
  const { withStages = true, stageIds, ...rest } = props;
  const [active, setActive] = useState<StageId>("edit");
  return (
    <AppHeader
      title="Episode 14 - The long way round"
      save={{ state: "saved" }}
      people={people}
      stage={active}
      stages={
        withStages
          ? {
              active,
              onSelect: setActive,
              stages: stageIds,
              badges: { review: { kind: "needs-you", count: 6 } },
            }
          : undefined
      }
      {...rest}
    />
  );
}

export const ProjectUnavailable: Story = {
  render: () => (
    <Header
      save={{
        state: "failed",
        failure: "project-unavailable",
        reason: "The project file is missing.",
      }}
    />
  ),
  play: async ({ canvasElement }) => {
    await expect(
      canvasElement.querySelector(".sys-app-header"),
    ).toHaveAttribute("data-project-unavailable");
    await expect(
      within(canvasElement).getByRole("heading", { level: 1 }),
    ).toHaveTextContent("Episode 14");
  },
};

export const Host: Story = {
  render: () => <Header />,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    const host = canvasElement.querySelector(".sys-app-header-host");
    const labels = canvasElement.querySelectorAll(
      '[role="tab"][aria-selected="false"] .sys-stage-label',
    );
    const wide = (host?.getBoundingClientRect().width ?? 0) > 1100;
    if (wide) {
      await expect(labels.length).toBeGreaterThan(0);
      for (const label of labels) {
        await expect(label.getBoundingClientRect().width).toBeGreaterThan(24);
      }
    }
    await userEvent.click(canvas.getByRole("button", { name: /Episode 14/ }));
    const body = within(document.body);
    await expect(
      await body.findByRole("menuitem", { name: "All projects" }),
    ).toBeVisible();
  },
};

function AppearanceHeader() {
  const [value, setValue] = useState<"system" | "light" | "dark">("system");
  return <Header appearance={{ value, onChange: setValue }} />;
}

export const Appearance: Story = {
  render: () => <AppearanceHeader />,
  play: async ({ canvasElement }) => {
    await userEvent.click(
      within(canvasElement).getByRole("button", { name: /Episode 14/ }),
    );
    const body = within(document.body);
    await userEvent.click(
      await body.findByRole("menuitemradio", { name: "Dark" }),
    );
    // The menu stays open so the themes can be compared in place.
    await expect(
      body.getByRole("menuitemradio", { name: "Dark" }),
    ).toHaveAttribute("aria-checked", "true");
  },
};

export const PeopleSlot: Story = {
  render: () => (
    <Header
      peopleSlot={
        <button type="button" className="sys-text-btn">
          People here, 3
        </button>
      }
    />
  ),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByRole("button", { name: "People here, 3" }),
    ).toBeVisible();
    await expect(
      canvas.queryByRole("list", { name: "People here" }),
    ).toBeNull();
  },
};

function RenameHeader({
  onRename,
}: {
  onRename: (name: string) => void | Promise<void>;
}) {
  const [title, setTitle] = useState("Episode 14");
  return (
    <Header
      title={title}
      onRename={async (name) => {
        await onRename(name);
        setTitle(name);
      }}
    />
  );
}

async function openRename(canvasElement: HTMLElement) {
  await userEvent.click(
    within(canvasElement).getByRole("button", { name: /Episode 14/ }),
  );
  await userEvent.click(
    await within(document.body).findByRole("menuitem", {
      name: "Rename project",
    }),
  );
  const field = await within(document.body).findByRole("textbox", {
    name: "Project name",
  });
  await waitFor(() => expect(field).toHaveFocus());
  return field;
}

export const Rename: Story = {
  args: { onRename: fn() },
  render: (args) => <RenameHeader onRename={args.onRename ?? fn()} />,
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    const field = await openRename(canvasElement);
    await expect(field).toHaveValue("Episode 14");
    await expect(field).toHaveFocus();
    // Escape cancels and gives focus back to the Project button.
    await userEvent.keyboard("{Escape}");
    await expect(args.onRename).not.toHaveBeenCalled();
    await expect(
      canvas.getByRole("button", { name: /Episode 14/ }),
    ).toHaveFocus();
    // An empty name is refused with a message the field points at.
    const again = await openRename(canvasElement);
    await userEvent.clear(again);
    await userEvent.keyboard("{Enter}");
    await expect(again).toHaveAccessibleDescription("Enter a project name.");
    await expect(again).toBeInvalid();
    // Enter applies the trimmed name and closes the card.
    await userEvent.clear(again);
    await userEvent.type(again, "  Season finale  {Enter}");
    await expect(args.onRename).toHaveBeenCalledWith("Season finale");
    await expect(
      await canvas.findByRole("button", { name: /Season finale/ }),
    ).toHaveFocus();
    await expect(
      within(document.body).queryByRole("textbox", { name: "Project name" }),
    ).toBeNull();
  },
};

export const RenameRefused: Story = {
  args: {
    onRename: fn(async () => {
      throw new Error("project name must be at most 120 characters");
    }),
  },
  render: (args) => <RenameHeader onRename={args.onRename ?? fn()} />,
  play: async ({ canvasElement }) => {
    const field = await openRename(canvasElement);
    await userEvent.type(field, "x{Enter}");
    await expect(
      await within(document.body).findByText(
        "project name must be at most 120 characters",
      ),
    ).toBeVisible();
    await expect(field).toHaveFocus();
    await expect(field).toHaveAccessibleDescription(
      "project name must be at most 120 characters",
    );
  },
};

export const UndoHistory: Story = {
  render: (args) => <Header onHistory={args.onHistory} />,
  args: { onHistory: fn() },
  play: async ({ args, canvasElement }) => {
    await fireEvent.contextMenu(
      within(canvasElement).getByRole("button", { name: "Undo" }),
    );
    await expect(args.onHistory).toHaveBeenCalledOnce();
  },
};

export const Guest: Story = {
  render: () => (
    <Header
      guest={{ version: "v3", role: "commenter" }}
      people={people.slice(0, 2)}
    />
  ),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.queryByRole("button", { name: "Invite" })).toBeNull();
    await expect(canvas.queryByRole("button", { name: "Undo" })).toBeNull();
  },
};

function GuestRoleHintHeader() {
  const [shown, setShown] = useState(true);
  return (
    <Header
      guest={{
        version: "v3",
        role: "commenter",
        hint: {
          text: "You can comment and suggest cuts. The host decides.",
          shown,
          onDismiss: () => setShown(false),
        },
      }}
      withStages={false}
    />
  );
}

export const GuestRoleHint: Story = {
  render: () => <GuestRoleHintHeader />,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByRole("note")).toHaveTextContent(
      "You can comment and suggest cuts. The host decides.",
    );
    const trigger = canvas.getByRole("button", {
      name: "Explain Commenter role",
    });
    await userEvent.click(trigger);
    await expect(canvas.queryByRole("note")).toBeNull();
    await expect(
      within(document.body).queryByRole("dialog", { name: "Commenter role" }),
    ).toBeNull();
    await userEvent.click(trigger);
    const dialog = await within(document.body).findByRole("dialog", {
      name: "Commenter role",
    });
    await expect(dialog).toHaveTextContent(
      "You can comment and suggest cuts. The host decides.",
    );
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(trigger).toHaveFocus());
  },
};

export const GuestFollowing: Story = {
  render: () => (
    <Header
      guest={{
        version: "Rough cut · 25 Oct",
        followsLatest: true,
        role: "commenter",
      }}
      people={people.slice(0, 2)}
    />
  ),
  play: async ({ canvasElement }) => {
    await expect(
      within(canvasElement).getByRole("img", {
        name: "Follows the latest version",
      }),
    ).toBeVisible();
  },
};

export const GuestFrozen: Story = {
  render: () => (
    <Header
      guest={{
        version: "Rough cut · 25 Oct",
        followsLatest: false,
        role: "commenter",
      }}
      people={people.slice(0, 2)}
    />
  ),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByRole("img", { name: "Pinned to this version" }),
    ).toBeVisible();
    await expect(
      canvas.queryByRole("button", { name: /New version/ }),
    ).toBeNull();
  },
};

export const GuestNewVersion: Story = {
  render: () => {
    const onListen = fn();
    return (
      <Header
        guest={{
          version: "Rough cut · 25 Oct",
          followsLatest: true,
          role: "commenter",
          update: { id: "v2", label: "Intro fix", onListen },
        }}
        people={people.slice(0, 2)}
      />
    );
  },
  play: async ({ canvasElement }) => {
    await expect(
      within(canvasElement).getByRole("button", {
        name: /New version: Intro fix/,
      }),
    ).toBeVisible();
  },
};

export const GuestNewVersionPhone: Story = {
  render: () => (
    <div style={{ maxInlineSize: 390 }}>
      <Header
        guest={{
          version: "Rough cut · 25 Oct",
          followsLatest: true,
          role: "commenter",
          update: {
            id: "v2",
            label: "Intro fix with a very long name",
            onListen: fn(),
          },
        }}
        people={people.slice(0, 2)}
        withStages={false}
      />
    </div>
  ),
  play: async ({ canvasElement }) => {
    const pill = within(canvasElement).getByRole("button", {
      name: /New version: Intro fix.*Listen/,
    });
    await expect(pill).toBeVisible();
  },
};

export const GuestEditor: Story = {
  render: () => (
    <Header
      guest={{ version: "v3", role: "editor" }}
      people={people.slice(0, 2)}
      stageIds={["edit", "review"]}
      onPalette={fn()}
    />
  ),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByRole("button", { name: "Commands and shortcuts" }),
    ).toBeVisible();
    // Only the host shares the project, whatever the link's role.
    await expect(canvas.queryByRole("button", { name: "Invite" })).toBeNull();
    await expect(canvas.getByRole("button", { name: "Undo" })).toBeVisible();
  },
};

export const GuestEditorPhone: Story = {
  render: () => (
    <div style={{ maxInlineSize: 390 }}>
      <Header
        guest={{
          version: "Rough cut · 25 Oct",
          followsLatest: true,
          role: "editor",
          compact: true,
          update: {
            id: "v2",
            label: "Intro fix",
            onListen: fn(),
          },
        }}
        people={people.slice(0, 2)}
        onPalette={fn()}
        stageIds={["edit", "review"]}
        withStages={false}
      />
    </div>
  ),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByRole("button", { name: "More" })).toBeVisible();
    await expect(
      canvas.queryByRole("button", { name: "Commands and shortcuts" }),
    ).toBeNull();
    await expect(canvas.getByRole("button", { name: "Undo" })).toBeVisible();
    await expect(canvas.getByRole("button", { name: "Redo" })).toBeVisible();
  },
};

export const GuestEditorNarrow: Story = {
  render: () => (
    <div style={{ maxInlineSize: 320 }}>
      <Header
        guest={{
          version: "Rough cut · 25 Oct",
          followsLatest: true,
          role: "editor",
          compact: true,
        }}
        people={people.slice(0, 2)}
        onPalette={fn()}
        onRedo={fn()}
        stageIds={["edit", "review"]}
        compact
      />
    </div>
  ),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByRole("button", { name: /^Stage menu, / }),
    ).toBeVisible();
    await expect(canvas.getByRole("button", { name: "Undo" })).toBeVisible();
  },
};

export const GuestSavedCopy: Story = {
  render: () => (
    <Header
      guest={{ version: "v3", compact: true }}
      people={people.slice(0, 2)}
    />
  ),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.queryByRole("button", { name: /role/ })).toBeNull();
    await expect(canvas.queryByRole("button", { name: "Undo" })).toBeNull();
  },
};

export const GuestViewer: Story = {
  render: () => (
    <Header guest={{ version: "v3", role: "viewer" }} withStages={false} />
  ),
  play: async ({ canvasElement }) => {
    await expect(
      within(canvasElement).queryByRole("button", { name: "Invite" }),
    ).toBeNull();
  },
};

export const Loading: Story = {
  render: () => <Header loading people={[]} />,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByRole("button", { name: /Episode 14/ }),
    ).toBeVisible();
    const undo = canvas.getByRole("button", { name: "Undo" });
    await expect(undo).toHaveAttribute("aria-disabled", "true");
    undo.focus();
    await expect(undo).toHaveFocus();
    await expect(canvas.queryByRole("status")).toBeNull();
  },
};

export const Offline: Story = {
  render: () => <Header save={{ state: "offline", waiting: 2 }} />,
  play: async ({ canvasElement }) => {
    await expect(within(canvasElement).getByRole("status")).toHaveTextContent(
      "2 waiting",
    );
  },
};

export const Failed: Story = {
  render: () => <Header save={{ state: "failed" }} />,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByRole("status")).toHaveTextContent("Save failed");
    await expect(
      canvas.getByRole("button", { name: "Save failed" }),
    ).toBeVisible();
    await expect(canvas.queryByRole("button", { name: /Retry/ })).toBeNull();
  },
};

export const FailedWithTools: Story = {
  render: () => (
    <Header save={{ state: "failed" }} onInvite={fn()} onPalette={fn()} />
  ),
};

export const SavedWithTools: Story = {
  render: () => (
    <Header save={{ state: "saved" }} onInvite={fn()} onPalette={fn()} />
  ),
};

export const WaitingWithTools: Story = {
  render: () => (
    <Header
      save={{ state: "offline", waiting: 2 }}
      onInvite={fn()}
      onPalette={fn()}
    />
  ),
};

export const FailedGuest: Story = {
  render: () => (
    <Header
      save={{ state: "failed" }}
      guest={{ version: "Room", role: "viewer" }}
      title="Episode 14 recording"
      onPalette={fn()}
    />
  ),
};

function TabletShell({
  width,
  children,
}: {
  width: string;
  children: ReactNode;
}) {
  useLayoutEffect(() => {
    const root = document.documentElement;
    const before = root.dataset.shell;
    root.dataset.shell = "tablet";
    return () => {
      if (before === undefined) delete root.dataset.shell;
      else root.dataset.shell = before;
    };
  }, []);
  return <div style={{ inlineSize: width }}>{children}</div>;
}

export const TabletLabels: Story = {
  tags: ["wide-only"],
  parameters: {
    wideOnlyReason:
      "The frame is a fixed 51.25 rem (820 px) so all five Stage labels show, which is wider than a 360 px phone viewport where the Stage bar gives way to the tab bar.",
  },
  render: () => (
    <TabletShell width="51.25rem">
      <Header title="Episode Eleven" people={[]} />
    </TabletShell>
  ),
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    for (const label of ["Record", "Prepare", "Edit", "Review", "Deliver"]) {
      await expect(
        canvas.getByRole("tab", { name: new RegExp(`^${label}\\b`) }),
      ).toBeInTheDocument();
    }
    await expect(canvas.getAllByText("Episode Eleven").length).toBeGreaterThan(
      0,
    );
  },
};

export const TabletSaveFailed: Story = {
  tags: ["wide-only"],
  parameters: {
    wideOnlyReason:
      "The frame is a fixed 48 rem (768 px) to show the failed save beside the tablet header, which is wider than a 360 px phone viewport; the phone save state is covered by the untagged Failed story.",
  },
  render: () => (
    <TabletShell width="48rem">
      <Header save={{ state: "failed" }} people={[]} />
    </TabletShell>
  ),
  play: async ({ canvasElement }) => {
    await expect(
      within(canvasElement).getByRole("button", { name: "Save failed" }),
    ).toBeVisible();
  },
};

export const Phone: Story = {
  render: () => (
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        minBlockSize: "24rem",
      }}
    >
      <Header withStages={false} />
      <div style={{ flex: 1 }} />
      <StageBar form="tabs" active="edit" onSelect={() => undefined} />
    </div>
  ),
};

export const RecordGuest: Story = {
  render: () => (
    <Header
      withStages={false}
      guest={{ version: "Room", role: "editor" }}
      title="Episode 14 recording"
      people={[]}
    />
  ),
};
