import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { setAgentReviewCommand } from "../api";
import { executePointerCommand } from "../commands/pointer";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { setChrome } from "../test/chrome";
import { deferred } from "../test/deferred";
import { waitForDialogFocus } from "../test/dialogFocus";
import { minimalProject, pendingEditView } from "../test/fixtures";
import type { AgentReviewChanged, ProjectView } from "../types/project";
import { ApiError } from "../utils/apiError";
import { SettingsHost } from "./SettingsHost";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  setAgentReviewCommand: vi.fn(async () => ({})),
  fetchOpenH264Status: vi.fn(),
  fetchVideoStorage: vi.fn(async () => ({ visible: false })),
  fetchActiveVideoQuickFps: vi.fn(async () => []),
  listRecentProjects: vi.fn(async () => []),
}));
vi.mock("../commands/pointer", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../commands/pointer")>()),
  executePointerCommand: vi.fn(async () => ({ status: "ok" })),
}));

const PROJECT_PATH = "/Users/ada/Episodes/ep-12/episode.sharecut";
const LABEL = "Let AI assistants apply edits without asking";

function withReview(
  mode: "off" | "required" | undefined,
  extra: Partial<ProjectView["meta"]> = {},
  overrides: Partial<ProjectView> = {},
) {
  const project = minimalProject(overrides);
  useDawStore.getState().hydrate(PROJECT_PATH, {
    ...project,
    meta: {
      ...project.meta,
      ...(mode ? { agent_review: mode } : {}),
      ...extra,
    },
  });
}

async function openSettings() {
  act(() => useDawStore.getState().setSettingsSheetOpen(true));
  const sheet = await screen.findByRole("dialog", { name: "Settings" });
  await waitForDialogFocus(sheet);
  return sheet;
}

const assistantSwitch = (sheet: HTMLElement) =>
  within(sheet).getByRole("switch", { name: LABEL });

beforeEach(() => {
  vi.mocked(setAgentReviewCommand).mockReset().mockResolvedValue({});
  vi.mocked(executePointerCommand)
    .mockReset()
    .mockResolvedValue({ status: "ok" });
  useDawStore.setState({ project: null, projectPath: "", guestMode: null });
  setChrome({ settingsSheetOpen: false });
});

describe("AI assistants in Settings", () => {
  it("shows the switch, off by default, with the waiting copy and the always copy", async () => {
    withReview("required");
    render(<SettingsHost />);
    const sheet = await openSettings();
    const toggle = assistantSwitch(sheet);
    expect(toggle).not.toBeChecked();
    expect(
      within(sheet).getByRole("heading", { name: "AI assistants", level: 3 }),
    ).toBeVisible();
    expect(toggle).toHaveAccessibleDescription(
      "Most edits from connected assistants wait in the Review Queue until you approve them. Assistants can still ask for your review, and they can't approve, reject or undo edits you or a guest made in the Review Queue or History.",
    );
    await expectNoA11yViolations(sheet);
  });

  it("describes the applying state in its own words", async () => {
    withReview("off");
    render(<SettingsHost />);
    const sheet = await openSettings();
    expect(assistantSwitch(sheet)).toBeChecked();
    expect(assistantSwitch(sheet)).toHaveAccessibleDescription(
      /^Edits from connected assistants take effect right away and show who made them\. You can undo them in History\. Anything already waiting in the Review Queue stays there until you decide it\. Assistants can still ask/,
    );
    await expectNoA11yViolations(sheet);
  });

  it("is absent for a guest, whose view carries no value, and on Home", async () => {
    withReview(undefined);
    useDawStore.setState({
      projectPath: "share:ep",
      guestMode: "editor",
      shareCapabilities: ["view", "comment", "edit"],
    });
    render(<SettingsHost />);
    let sheet = await openSettings();
    expect(within(sheet).queryByRole("switch", { name: LABEL })).toBeNull();
    expect(within(sheet).queryByText("AI assistants")).toBeNull();
    act(() => {
      useDawStore.getState().setSettingsSheetOpen(false);
      useDawStore.setState({ project: null, projectPath: "", guestMode: null });
    });
    sheet = await openSettings();
    expect(within(sheet).queryByRole("switch", { name: LABEL })).toBeNull();
  });

  it("sends SetAgentReview with the mode in both directions", async () => {
    withReview("required");
    render(<SettingsHost />);
    const sheet = await openSettings();
    await userEvent.click(assistantSwitch(sheet));
    expect(setAgentReviewCommand).toHaveBeenLastCalledWith(PROJECT_PATH, "off");
    act(() => {
      const project = useDawStore.getState().project as ProjectView;
      useDawStore.setState({
        project: {
          ...project,
          meta: { ...project.meta, agent_review: "off" },
        },
      });
    });
    expect(assistantSwitch(sheet)).toBeChecked();
    await userEvent.click(assistantSwitch(sheet));
    expect(setAgentReviewCommand).toHaveBeenLastCalledWith(
      PROJECT_PATH,
      "required",
    );
  });

  it("disables the switch while the change is saving", async () => {
    const pending = deferred<Record<string, unknown>>();
    vi.mocked(setAgentReviewCommand).mockReturnValue(pending.promise);
    withReview("required");
    render(<SettingsHost />);
    const sheet = await openSettings();
    await userEvent.click(assistantSwitch(sheet));
    expect(assistantSwitch(sheet)).toBeDisabled();
    expect(assistantSwitch(sheet)).toHaveAttribute("aria-busy", "true");
    expect(assistantSwitch(sheet)).toBeChecked();
    await act(async () => pending.resolve({}));
    expect(assistantSwitch(sheet)).toBeEnabled();
  });

  it("puts the switch back and says so when the change is only queued", async () => {
    vi.mocked(setAgentReviewCommand).mockResolvedValue({
      ok: true,
      queued: true,
    });
    withReview("off");
    render(<SettingsHost />);
    const sheet = await openSettings();
    await userEvent.click(assistantSwitch(sheet));
    expect(await within(sheet).findByText(/Not saved yet/)).toBeVisible();
    expect(assistantSwitch(sheet)).toBeChecked();
    expect(assistantSwitch(sheet)).toBeEnabled();
  });

  it("does not carry an unsaved change to another episode", async () => {
    const pending = deferred<Record<string, unknown>>();
    vi.mocked(setAgentReviewCommand).mockReturnValue(pending.promise);
    withReview("off");
    render(<SettingsHost />);
    const sheet = await openSettings();
    await userEvent.click(assistantSwitch(sheet));
    expect(assistantSwitch(sheet)).not.toBeChecked();
    act(() => {
      const project = useDawStore.getState().project as ProjectView;
      useDawStore.setState({
        projectPath: "/Users/ada/Episodes/ep-13/episode.sharecut",
        project: { ...project, meta: { ...project.meta, agent_review: "off" } },
      });
    });
    expect(assistantSwitch(sheet)).toBeChecked();
    await act(async () => pending.resolve({}));
  });

  it("shows the refusal under the row and puts the switch back", async () => {
    vi.mocked(setAgentReviewCommand).mockRejectedValue(
      new ApiError(
        "Only the host person changes this.",
        "share_capability_required",
        403,
      ),
    );
    withReview("required");
    render(<SettingsHost />);
    const sheet = await openSettings();
    await userEvent.click(assistantSwitch(sheet));
    expect(
      await within(sheet).findByText(/Only the host person changes this/),
    ).toBeVisible();
    expect(assistantSwitch(sheet)).not.toBeChecked();
    expect(assistantSwitch(sheet)).toBeEnabled();
  });

  describe("waiting count", () => {
    const heldBy = (id: string, author: string) =>
      pendingEditView({ id, author, reason: "agent:suggest" });

    it("counts the edits assistants left in the Review Queue and links to them", async () => {
      withReview(
        "off",
        {},
        {
          pending_edits: [
            heldBy("e1", "agent:claude-code"),
            heldBy("e2", "agent"),
            pendingEditView({ id: "e3", author: "share:abc" }),
            pendingEditView({ id: "e4", author: "host" }),
            { ...heldBy("e5", "agent:cursor"), applied: true },
          ],
        },
      );
      render(<SettingsHost />);
      const sheet = await openSettings();
      expect(
        within(sheet).getByText(
          "2 edits from assistants are waiting for your review.",
        ),
      ).toBeVisible();
      await userEvent.click(
        within(sheet).getByRole("button", { name: "Open Review Queue" }),
      );
      expect(executePointerCommand).toHaveBeenCalledWith("stage.review", {
        section: "queue",
      });
      expect(useDawStore.getState().pendingReviewItem).toBe("edit:e1");
      expect(useDawStore.getState().chrome.settingsSheetOpen).toBe(false);
    });

    it("says one edit in the singular and shows nothing when none wait", async () => {
      withReview(
        "required",
        {},
        { pending_edits: [heldBy("e1", "agent:cursor")] },
      );
      render(<SettingsHost />);
      const sheet = await openSettings();
      expect(
        within(sheet).getByText(
          "1 edit from an assistant is waiting for your review.",
        ),
      ).toBeVisible();
      act(() => {
        const project = useDawStore.getState().project as ProjectView;
        useDawStore.setState({ project: { ...project, pending_edits: [] } });
      });
      expect(within(sheet).queryByText(/waiting for your review/)).toBeNull();
      expect(
        within(sheet).queryByRole("button", { name: "Open Review Queue" }),
      ).toBeNull();
    });
  });

  describe("last changed", () => {
    const line = async (changed: AgentReviewChanged) => {
      withReview("off", { agent_review_changed: changed });
      render(<SettingsHost />);
      return openSettings();
    };

    it("names the command line, not who sent it", async () => {
      const sheet = await line({
        at: "2026-12-18T14:02:00+00:00",
        actor_kind: "host_person",
        surface: "cli",
      });
      expect(
        within(sheet).getByText(/^Last changed from the command line, .*\.$/),
      ).toBeVisible();
    });

    it("names Studio or another app, since the client reports its own surface", async () => {
      const sheet = await line({
        at: "2026-12-18T14:02:00+00:00",
        actor_kind: "host_person",
        surface: "studio",
      });
      expect(
        within(sheet).getByText(
          /^Last changed from Studio or another app, .*\.$/,
        ),
      ).toBeVisible();
    });

    it("says a rewritten project file changed it outside ShareCut, with no time", async () => {
      const sheet = await line({
        at: null,
        actor_kind: "unknown",
        surface: "file",
      });
      expect(
        within(sheet).getByText("Last changed outside ShareCut."),
      ).toBeVisible();
    });

    it("shows no line while the value was never changed", async () => {
      withReview("required");
      render(<SettingsHost />);
      const sheet = await openSettings();
      expect(within(sheet).queryByText(/^Last changed/)).toBeNull();
    });
  });
});
