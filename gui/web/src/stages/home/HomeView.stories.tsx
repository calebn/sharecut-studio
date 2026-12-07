import type { Meta, StoryObj } from "@storybook/react-vite";
import { expect, fn, userEvent, within } from "storybook/test";
import { LIBRARY } from "../../segments/fixtures";
import { SegmentLibrary } from "../../segments/SegmentLibrary";
import {
  studioViewports,
  viewportStoryParameters,
} from "../../storybook/storyLayout";
import { HomeView } from "./HomeView";
import { RECENTS, RECENTS_MOVED } from "./homeFixture";

const meta: Meta<typeof HomeView> = {
  title: "Stages/Home/Home",
  component: HomeView,
  tags: ["autodocs"],
  args: {
    phase: "ready",
    projects: RECENTS,
    setup: null,
    showInstallHint: false,
    dropActive: false,
    onOpenProject: fn(),
    onFindProject: fn(),
    onRevealProject: fn(),
    onDuplicateProject: fn(),
    onRemoveProject: fn(),
    onImport: fn(),
    onRecord: fn(),
    onOpenOther: fn(),
    onGetReady: fn(),
    onChooseModels: fn(),
    onCancelSetup: fn(),
    onRetrySetup: fn(),
    onDismissSetup: fn(),
    onReopenSetup: fn(),
    onDismissHint: fn(),
    onSettings: fn(),
    onConnectAgent: fn(),
    onHelp: fn(),
    onRetryLoad: fn(),
  },
  parameters: {
    ...viewportStoryParameters,
    docs: {
      ...viewportStoryParameters.docs,
      description: {
        component:
          "Home: the Import audio and Record tiles over the recent episodes, with the Setup card between them and Recent when models are missing, and the Add to Home Screen hint at the top of Recent. Below 40rem the tiles become a 72 px bar in the thumb zone and the cards become 72 px rows. On an empty Home Import audio is the filled primary tile, centred in the page. Presentational: data in, callbacks out.\n\nA card opens a menu on right-click, long-press or the Menu key: Open, Reveal in folder, Duplicate, Remove from list. On the phone a healthy row also swipes left to show Remove from list; a card whose folder moved shows Find… and a visible Remove from list button instead (no swipe). Home binds Mod+I (Import), R (Record), Mod+O (Open other) and ? (Commands and shortcuts).\n\nThe wordmark is the app menu: Settings, Connect agent and Help, the rows the Project menu ends with in a project.\n\n**Motion.** Hover and drag-hover use `--motion-hover`; the Setup card leaves with `--motion-panel` when dismissed. After Not now, an episode that waits for setup keeps one line above Recent with Show setup, which brings the card back; the line has no motion.",
      },
    },
  },
};

export default meta;
type Story = StoryObj<typeof HomeView>;

const importIsPrimary: Story["play"] = async ({ canvasElement }) => {
  const canvas = within(canvasElement);
  await expect(
    canvas.getByRole("button", { name: /^Import audio/ }),
  ).toHaveClass("sys-start--primary");
  await expect(canvas.getByRole("button", { name: /^Record/ })).not.toHaveClass(
    "sys-start--primary",
  );
};
export const Empty: Story = {
  args: { phase: "empty", projects: [] },
  play: importIsPrimary,
};
export const SetupDismissedWaiting: Story = {
  args: { setupLine: { count: 2 } },
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByText("2 episodes are waiting for setup."),
    ).toBeVisible();
    await userEvent.click(canvas.getByRole("button", { name: "Show setup" }));
    await expect(args.onReopenSetup).toHaveBeenCalledOnce();
  },
};
export const EmptySetupNeeded: Story = {
  args: {
    phase: "empty",
    projects: [],
    setup: { state: "needed", sizeLabel: "about 2 GB" },
  },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByRole("button", { name: /^Import audio/ }),
    ).toHaveClass("sys-start--primary");
    await expect(
      canvas.getByRole("button", { name: "Get ready" }),
    ).not.toHaveClass("primary");
  },
};
export const WithRecents: Story = {
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(
      canvas.getByRole("button", { name: /^Rosa and Maya, week 42/ }),
    );
    await expect(args.onOpenProject).toHaveBeenCalledWith("rosa", "review");
  },
};
export const SetupNeeded: Story = {
  args: { setup: { state: "needed", sizeLabel: "about 2 GB" } },
};
export const SetupToolsMissing: Story = {
  args: { setup: { state: "tools-missing", sizeLabel: "" } },
};
export const SetupToolsUnsupported: Story = {
  args: {
    setup: {
      state: "tools-unsupported",
      sizeLabel: "",
      detail: "ShareCut can't process audio on this device yet.",
    },
  },
};
export const SetupDownloading: Story = {
  args: {
    setup: {
      state: "downloading",
      sizeLabel: "about 2 GB",
      progress: 0.55,
      detail: "1.1 of 2.0 GB · about 3 min",
    },
  },
};
const firstRecent = RECENTS[0];
if (!firstRecent) throw new Error("Expected recent project fixture");

export const Opening: Story = {
  args: { working: "Opening…", busyId: firstRecent.id },
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(canvas.getByText("Opening…")).toBeVisible();
    await expect(
      canvas.getByRole("button", { name: /^Rosa and Maya, week 42/ }),
    ).toHaveAttribute("aria-busy", "true");
  },
};
export const CardMenu: Story = {
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    const card = canvas.getByRole("button", {
      name: /^Rosa and Maya, week 42/,
    });
    await userEvent.pointer({ keys: "[MouseRight]", target: card });
    await expect(
      await within(document.body).findByRole("menuitem", { name: "Open" }),
    ).toBeVisible();
    for (const name of ["Reveal in folder", "Duplicate", "Remove from list"]) {
      await expect(
        within(document.body).getByRole("menuitem", { name }),
      ).toBeVisible();
    }
    await userEvent.click(
      within(document.body).getByRole("menuitem", { name: "Remove from list" }),
    );
    await expect(args.onRemoveProject).toHaveBeenCalledWith(firstRecent.id);
  },
};
export const AppMenu: Story = {
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(
      canvas.getByRole("button", { name: "ShareCut app menu" }),
    );
    const menu = within(canvas.getByRole("menu", { name: "App menu" }));
    await expect(
      menu.getAllByRole("menuitem").map((row) => row.textContent),
    ).toEqual(["Settings", "Connect agent", "Help"]);
    await userEvent.click(menu.getByRole("menuitem", { name: "Help" }));
    await expect(args.onHelp).toHaveBeenCalledOnce();
  },
};
export const FolderMoved: Story = {
  args: { projects: RECENTS_MOVED },
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(
      canvas.getByRole("button", { name: /^Remove from list, Listener/ }),
    );
    await expect(args.onRemoveProject).toHaveBeenCalledWith("audit");
    await expect(args.onOpenProject).not.toHaveBeenCalled();
  },
};
export const PhoneFolderMoved: Story = {
  args: { projects: RECENTS_MOVED },
  globals: { viewport: { value: "mobile390", isRotated: false } },
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(
      canvas.getByRole("button", { name: /^Remove from list, Listener/ }),
    );
    await expect(args.onRemoveProject).toHaveBeenCalledWith("audit");
  },
};
export const DropHover: Story = { args: { dropActive: true, dropCount: 3 } };
export const Loading: Story = {
  args: { phase: "loading", projects: [], loadingElapsedMs: 1000 },
  tags: ["wide-only"],
  parameters: {
    wideOnlyReason:
      "Home holds the Start tiles back, mounted but inert, only off the phone; a phone draws no tiles while loading, so only the wide width can assert the held tile.",
    viewport: { options: studioViewports },
  },
  globals: { viewport: { value: "desktop", isRotated: false } },
  play: async ({ canvasElement }) => {
    const importTile = canvasElement.querySelector(".sys-start--import");
    await expect(importTile).not.toBeNull();
    await expect(importTile?.closest("[inert]")).not.toBeNull();
  },
};
export const LoadingSlow: Story = {
  args: { phase: "loading", projects: [], loadingElapsedMs: 5000 },
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      await canvas.findByRole("button", { name: /^Import audio/ }),
    ).toBeVisible();
    await userEvent.click(canvas.getByRole("button", { name: "Retry" }));
    await expect(args.onRetryLoad).toHaveBeenCalledOnce();
  },
};
export const LoadFailed: Story = {
  args: { phase: "error", projects: [] },
  play: async ({ args, canvasElement }) => {
    const canvas = within(canvasElement);
    await userEvent.click(canvas.getByRole("button", { name: "Try again" }));
    await expect(args.onRetryLoad).toHaveBeenCalledOnce();
  },
};
const libraryState = {
  rows: LIBRARY,
  error: null,
  highlightId: null,
  reload: fn(),
  reveal: fn(),
  remove: fn(async () => null),
};
const withLibrary: Story["args"] = {
  library: (layout) => (
    <SegmentLibrary library={libraryState} layout={layout} />
  ),
};
export const WithSegmentLibrary: Story = {
  args: withLibrary,
  play: async ({ canvasElement }) => {
    const canvas = within(canvasElement);
    await expect(
      canvas.getByRole("heading", { name: "Segment library" }),
    ).toBeVisible();
    await expect(
      canvas.getByRole("button", { name: "Play Cold open" }),
    ).toBeVisible();
  },
};
export const PhoneWithSegmentLibrary: Story = {
  args: withLibrary,
  globals: { viewport: { value: "mobile390", isRotated: false } },
};
export const Phone: Story = {};
export const PhoneEmpty: Story = {
  args: { phase: "empty", projects: [] },
  play: importIsPrimary,
};
export const PhoneInstallHint: Story = { args: { showInstallHint: true } };
