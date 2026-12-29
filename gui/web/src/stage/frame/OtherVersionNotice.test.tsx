import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { loadOtherVersions, type OtherVersion, revealProject } from "../../api";
import { useDawStore } from "../../state/dawStore";
import { minimalProject } from "../../test/fixtures";
import { FrameAlerts } from "./FrameAlerts";
import { OtherVersionNotice } from "./OtherVersionNotice";

vi.mock("../../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api")>()),
  loadOtherVersions: vi.fn(),
  revealProject: vi.fn(),
}));

const PATH = "/tmp/ep/episode.sharecut";
const TITLE = "Another saved version is in this episode's folder";
const copy: OtherVersion = {
  name: "episode (Ana's conflicted copy).sharecut",
  saved_at: "2026-01-02T03:04:05+00:00",
};

function open(path = PATH, epoch = 1) {
  useDawStore.setState({
    projectPath: path,
    projectEpoch: epoch,
    guestMode: null,
    project: minimalProject(),
  });
}

const mount = (guestShare = false) =>
  render(
    <FrameAlerts>
      <OtherVersionNotice guestShare={guestShare} />
    </FrameAlerts>,
  );

beforeEach(() => {
  vi.resetAllMocks();
  window.localStorage.clear();
  open();
  vi.mocked(loadOtherVersions).mockResolvedValue([copy]);
  vi.mocked(revealProject).mockResolvedValue(undefined);
});

describe("OtherVersionNotice", () => {
  it("names the other version and shows its folder", async () => {
    mount();
    expect(await screen.findByText(TITLE)).toBeInTheDocument();
    expect(screen.getByText(/Ana's conflicted copy/)).toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("button", { name: "Show in folder" }),
    );
    expect(revealProject).toHaveBeenCalledWith(PATH);
  });

  it("stays away once dismissed, until the other version changes", async () => {
    const first = mount();
    await userEvent.click(
      await screen.findByRole("button", { name: "Dismiss" }),
    );
    expect(screen.queryByText(TITLE)).toBeNull();
    first.unmount();

    mount();
    await waitFor(() => expect(loadOtherVersions).toHaveBeenCalledTimes(2));
    expect(screen.queryByText(TITLE)).toBeNull();

    vi.mocked(loadOtherVersions).mockResolvedValue([
      { ...copy, saved_at: "2026-01-03T03:04:05+00:00" },
    ]);
    act(() => void window.dispatchEvent(new Event("focus")));
    expect(await screen.findByText(TITLE)).toBeInTheDocument();
  });

  it("says nothing about an episode that was closed", async () => {
    mount();
    await screen.findByText(TITLE);
    vi.mocked(loadOtherVersions).mockResolvedValue([]);
    act(() => open("/tmp/next/episode.sharecut", 2));
    await waitFor(() => expect(screen.queryByText(TITLE)).toBeNull());
  });

  it("names only a version that was not dismissed", async () => {
    const other = { ...copy, name: "episode 2.sharecut" };
    vi.mocked(loadOtherVersions).mockResolvedValue([copy, other]);
    mount();
    await userEvent.click(
      await screen.findByRole("button", { name: "Dismiss" }),
    );
    vi.mocked(loadOtherVersions).mockResolvedValue([other]);
    act(() => void window.dispatchEvent(new Event("focus")));
    await waitFor(() => expect(loadOtherVersions).toHaveBeenCalledTimes(2));
    expect(screen.queryByText(TITLE)).toBeNull();

    vi.mocked(loadOtherVersions).mockResolvedValue([
      { ...copy, name: "episode 3.sharecut" },
      other,
    ]);
    act(() => void window.dispatchEvent(new Event("focus")));
    expect(await screen.findByText(TITLE)).toBeInTheDocument();
    expect(screen.getByText(/episode 3\.sharecut/)).toBeInTheDocument();
  });

  it("counts several versions", async () => {
    vi.mocked(loadOtherVersions).mockResolvedValue([
      copy,
      { ...copy, name: "episode 2.sharecut" },
    ]);
    mount();
    expect(
      await screen.findByText(
        "2 other saved versions are in this episode's folder",
      ),
    ).toBeInTheDocument();
  });

  it("asks nothing for a guest", () => {
    mount(true);
    expect(loadOtherVersions).not.toHaveBeenCalled();
  });
});
