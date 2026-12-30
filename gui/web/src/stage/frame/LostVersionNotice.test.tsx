import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";
import { registerDawCommands } from "../../commands/register";
import { useDawStore } from "../../state/dawStore";
import { minimalProject } from "../../test/fixtures";
import type { HistoryEntryId, SavedSnapshotView } from "../../types/project";
import { FrameAlerts } from "./FrameAlerts";
import { LostVersionNotice } from "./LostVersionNotice";

const TITLE = "Another version of this episode is in History";

const saved = (over: Partial<SavedSnapshotView> = {}): SavedSnapshotView => ({
  id: "aaaaaaaaaaaa",
  name: "Another version of this episode",
  created_at: "2026-01-02T03:04:05+00:00",
  author: "system:found-in-history",
  entry_id: "aaaaaaaaaaaa" as HistoryEntryId,
  ...over,
});

function open(...snapshots: SavedSnapshotView[]) {
  const project = minimalProject();
  useDawStore.setState({
    projectPath: "/tmp/ep/episode.sharecut",
    guestMode: null,
    openSheet: null,
    project: { ...project, history: { ...project.history, snapshots } },
  });
}

const mount = (guestShare = false) =>
  render(
    <FrameAlerts>
      <LostVersionNotice guestShare={guestShare} />
    </FrameAlerts>,
  );

beforeEach(() => {
  registerDawCommands();
  window.localStorage.clear();
});

describe("LostVersionNotice", () => {
  it("leads to the version that the project file lost", async () => {
    open(saved());
    mount();
    expect(screen.getByText(TITLE)).toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("button", { name: "Show in History" }),
    );
    await waitFor(() =>
      expect(useDawStore.getState().openSheet).toBe("history"),
    );
  });

  it("stays away once dismissed, until another version is lost", async () => {
    open(saved());
    const first = mount();
    await userEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(screen.queryByText(TITLE)).toBeNull();
    first.unmount();

    const second = mount();
    expect(screen.queryByText(TITLE)).toBeNull();
    second.unmount();

    open(saved(), saved({ id: "bbbbbbbbbbbb" }));
    mount();
    expect(screen.getByText(TITLE)).toBeInTheDocument();
  });

  it("says nothing about a snapshot that a person saved, nor to a guest", () => {
    open(saved({ author: null }));
    const host = mount();
    expect(screen.queryByText(TITLE)).toBeNull();
    host.unmount();

    open(saved());
    mount(true);
    expect(screen.queryByText(TITLE)).toBeNull();
  });
});
