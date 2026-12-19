import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  disableOpenH264,
  enableOpenH264,
  fetchOpenH264Status,
  uninstallOpenH264,
} from "../api";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import { expectNoA11yViolations } from "../test/a11y";
import { deferred } from "../test/deferred";
import {
  CISCO_LICENSE_URL,
  DISABLED_CACHED_VIEW,
  ENABLED_VIEW,
  openH264Status,
} from "../test/openh264Fixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import { ApiError } from "../utils/apiError";
import { OpenH264Section } from "./OpenH264Section";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  fetchOpenH264Status: vi.fn(),
  enableOpenH264: vi.fn(),
  disableOpenH264: vi.fn(),
  uninstallOpenH264: vi.fn(),
}));

function models(video: boolean): ModelsApi {
  return {
    ...modelsApi({ status: modelStatus(registryRows()) }),
    video,
  };
}

function renderSection(video = true) {
  return render(
    <ModelsContext.Provider value={models(video)}>
      <OpenH264Section />
    </ModelsContext.Provider>,
  );
}

function theSwitch(): HTMLInputElement {
  return screen.getByRole("switch", {
    name: "Use Cisco OpenH264 for video export",
  });
}

beforeEach(() => {
  vi.resetAllMocks();
});

describe("OpenH264Section", () => {
  it("renders nothing and asks the host nothing while video is off", async () => {
    const { container } = renderSection(false);
    await Promise.resolve();
    expect(container).toBeEmptyDOMElement();
    expect(fetchOpenH264Status).not.toHaveBeenCalled();
  });

  it("renders nothing when the host says the section is not visible", async () => {
    vi.mocked(fetchOpenH264Status).mockResolvedValue(
      openH264Status({ visible: false }),
    );
    const { container } = renderSection();
    await waitFor(() => expect(fetchOpenH264Status).toHaveBeenCalledTimes(1));
    await Promise.resolve();
    expect(container).toBeEmptyDOMElement();
  });

  it("shows the status, Cisco's attribution and a safe license link", async () => {
    vi.mocked(fetchOpenH264Status).mockResolvedValue(openH264Status());
    renderSection();
    const section = await screen.findByRole("region", {
      name: "Video encoder",
    });
    expect(within(section).getByText("Not installed.")).toBeInTheDocument();
    expect(
      within(section).getByText(/provided by Cisco Systems, Inc\./),
    ).toBeInTheDocument();
    const link = within(section).getByRole("link", {
      name: "Cisco's binary license",
    });
    expect(link).toHaveAttribute("href", CISCO_LICENSE_URL);
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
    expect(theSwitch()).not.toBeChecked();
    expect(
      screen.queryByRole("button", { name: "Uninstall" }),
    ).not.toBeInTheDocument();
    await expectNoA11yViolations(section);
  });

  it("asks before the Cisco download, then enables, disables, re-enables offline and uninstalls", async () => {
    const user = userEvent.setup();
    vi.mocked(fetchOpenH264Status).mockResolvedValue(openH264Status());
    renderSection();
    await screen.findByRole("region", { name: "Video encoder" });

    await user.click(theSwitch());
    const confirm = screen.getByRole("group", { name: /Turn on OpenH264\?/ });
    expect(confirm).toHaveTextContent(/download Cisco's OpenH264 binary/);
    expect(confirm).toHaveTextContent(/Cisco's binary license applies/);
    expect(enableOpenH264).not.toHaveBeenCalled();
    expect(theSwitch()).not.toBeChecked();

    const downloading = deferred<ReturnType<typeof openH264Status>>();
    vi.mocked(enableOpenH264).mockReturnValue(downloading.promise);
    await user.click(
      within(confirm).getByRole("button", { name: "Download and turn on" }),
    );
    expect(enableOpenH264).toHaveBeenCalledWith({
      acknowledgedCiscoNotice: true,
    });
    expect(screen.queryByRole("group")).not.toBeInTheDocument();
    expect(
      screen.getByRole("region", { name: "Video encoder" }),
    ).toHaveAttribute("aria-busy", "true");
    expect(theSwitch()).toBeDisabled();
    expect(screen.getByRole("status")).toHaveTextContent(/Downloading/);
    downloading.resolve(openH264Status(ENABLED_VIEW));
    await waitFor(() => expect(theSwitch()).toBeChecked());
    expect(theSwitch()).toBeEnabled();
    expect(screen.getByText("Enabled.")).toBeInTheDocument();
    expect(
      screen.getByRole("region", { name: "Video encoder" }),
    ).not.toHaveAttribute("aria-busy");

    vi.mocked(disableOpenH264).mockResolvedValue(
      openH264Status(DISABLED_CACHED_VIEW),
    );
    await user.click(theSwitch());
    await waitFor(() => expect(theSwitch()).not.toBeChecked());
    expect(disableOpenH264).toHaveBeenCalledTimes(1);
    expect(screen.getByText("Disabled (cached).")).toBeInTheDocument();

    vi.mocked(enableOpenH264).mockResolvedValue(openH264Status(ENABLED_VIEW));
    await user.click(theSwitch());
    expect(screen.queryByRole("group")).not.toBeInTheDocument();
    await waitFor(() => expect(theSwitch()).toBeChecked());
    expect(enableOpenH264).toHaveBeenLastCalledWith({
      acknowledgedCiscoNotice: false,
    });

    vi.mocked(uninstallOpenH264).mockResolvedValue(openH264Status());
    await user.click(screen.getByRole("button", { name: "Uninstall" }));
    await waitFor(() =>
      expect(screen.getByText("Not installed.")).toBeInTheDocument(),
    );
    expect(uninstallOpenH264).toHaveBeenCalledTimes(1);
    expect(theSwitch()).not.toBeChecked();
    expect(
      screen.queryByRole("button", { name: "Uninstall" }),
    ).not.toBeInTheDocument();
  });

  it("leaves everything as it was when the person keeps it off", async () => {
    const user = userEvent.setup();
    vi.mocked(fetchOpenH264Status).mockResolvedValue(openH264Status());
    renderSection();
    await screen.findByRole("region", { name: "Video encoder" });
    await user.click(theSwitch());
    await user.click(screen.getByRole("button", { name: "Not now" }));
    expect(screen.queryByRole("group")).not.toBeInTheDocument();
    expect(enableOpenH264).not.toHaveBeenCalled();
    expect(theSwitch()).not.toBeChecked();
    await waitFor(() => expect(theSwitch()).toHaveFocus());
  });

  it("shows a refused enable inline and keeps the previous state", async () => {
    const user = userEvent.setup();
    vi.mocked(fetchOpenH264Status).mockResolvedValue(openH264Status());
    vi.mocked(enableOpenH264).mockRejectedValue(
      new ApiError(
        "Cisco's download could not be reached.",
        "openh264_download_failed",
        502,
      ),
    );
    renderSection();
    await screen.findByRole("region", { name: "Video encoder" });
    await user.click(theSwitch());
    await user.click(
      screen.getByRole("button", { name: "Download and turn on" }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Cisco's download could not be reached.",
    );
    expect(theSwitch()).not.toBeChecked();
    expect(theSwitch()).toBeEnabled();
    expect(screen.getByText("Not installed.")).toBeInTheDocument();
  });

  it("shows a failed disable and keeps the encoder on", async () => {
    const user = userEvent.setup();
    vi.mocked(fetchOpenH264Status).mockResolvedValue(
      openH264Status(ENABLED_VIEW),
    );
    vi.mocked(disableOpenH264).mockRejectedValue(new Error("boom"));
    renderSection();
    await screen.findByRole("region", { name: "Video encoder" });
    await user.click(theSwitch());
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(theSwitch()).toBeChecked();
  });

  it("says when the status could not be read", async () => {
    vi.mocked(fetchOpenH264Status).mockRejectedValue(
      new ApiError("Video editing is disabled", "video_disabled", 403),
    );
    renderSection();
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Video editing is disabled",
    );
    expect(screen.queryByRole("switch")).not.toBeInTheDocument();
  });

  it("holds the switch while the host cannot take a change", async () => {
    vi.mocked(fetchOpenH264Status).mockResolvedValue(
      openH264Status({ ...ENABLED_VIEW, toggle_enabled: false }),
    );
    renderSection();
    await screen.findByRole("region", { name: "Video encoder" });
    expect(theSwitch()).toBeDisabled();
  });

  it("works from the keyboard", async () => {
    const user = userEvent.setup();
    vi.mocked(fetchOpenH264Status).mockResolvedValue(openH264Status());
    vi.mocked(enableOpenH264).mockResolvedValue(openH264Status(ENABLED_VIEW));
    renderSection();
    await screen.findByRole("region", { name: "Video encoder" });
    theSwitch().focus();
    await user.keyboard(" ");
    expect(screen.getByRole("button", { name: "Not now" })).toHaveFocus();
    await user.tab();
    expect(
      screen.getByRole("button", { name: "Download and turn on" }),
    ).toHaveFocus();
    await user.keyboard("{Enter}");
    await waitFor(() => expect(theSwitch()).toBeChecked());
    await waitFor(() => expect(theSwitch()).toHaveFocus());
    expect(enableOpenH264).toHaveBeenCalledWith({
      acknowledgedCiscoNotice: true,
    });
  });
});
