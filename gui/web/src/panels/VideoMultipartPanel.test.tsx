import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../api";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import { VideoMultipartPanel } from "./VideoMultipartPanel";

const PROJECT_PATH = "/episodes/ep-14/episode.sharecut";

function models(video: boolean): ModelsApi {
  return {
    ...modelsApi({ status: modelStatus(registryRows()) }),
    video,
  };
}

function setHostProject() {
  useDawStore.getState().hydrate(
    PROJECT_PATH,
    minimalProject({
      tracks: [sampleTrack({ id: "track-1", label: "Host" })],
    }),
  );
  useDawStore.setState({ guestMode: null });
}

function clearHostProject() {
  useDawStore.setState({ guestMode: null, project: null, projectPath: "" });
}

function renderPanel(video: boolean) {
  return render(
    <ModelsContext.Provider value={models(video)}>
      <VideoMultipartPanel />
    </ModelsContext.Provider>,
  );
}

describe("VideoMultipartPanel", () => {
  beforeEach(() => {
    clearHostProject();
  });

  afterEach(() => {
    clearHostProject();
    vi.restoreAllMocks();
  });

  it("renders null with zero network calls when video disabled, guest, or Home", () => {
    const planSpy = vi.spyOn(api, "planVideoMultipartUpload");
    const bucketSpy = vi.spyOn(api, "evaluateVideoRecordingBucket");

    setHostProject();
    const { container: off } = renderPanel(false);
    expect(off.firstChild).toBeNull();

    useDawStore.setState({ guestMode: "tok" });
    const { container: guest } = renderPanel(true);
    expect(guest.firstChild).toBeNull();

    clearHostProject();
    const { container: home } = renderPanel(true);
    expect(home.firstChild).toBeNull();

    expect(planSpy).not.toHaveBeenCalled();
    expect(bucketSpy).not.toHaveBeenCalled();
  });

  it("plans multipart upload, evaluates bucket readiness with zero credentials, and passes axe", async () => {
    const user = userEvent.setup();
    setHostProject();

    vi.spyOn(api, "planVideoMultipartUpload").mockResolvedValue({
      object_key: "rec-uploads/sess-1/participant-1/take-1/seg-0000.mp4",
      media_kind: "video",
      checksum_mode: "sha256",
      total_bytes: 33_554_432,
      part_size_bytes: 16_777_216,
      part_count: 2,
      quota: {
        allowed: false,
        reason: "session_quota_exceeded",
        media_kind: "video",
        quota_bytes: 67_108_864,
        used_bytes: 50_000_000,
        candidate_bytes: 33_554_432,
        remaining_bytes: 17_108_864,
      },
      parts: [
        {
          part_number: 1,
          start_byte: 0,
          end_byte_inclusive: 16_777_215,
          size_bytes: 16_777_216,
        },
        {
          part_number: 2,
          start_byte: 16_777_216,
          end_byte_inclusive: 33_554_431,
          size_bytes: 16_777_216,
        },
      ],
      missing_parts: [
        {
          part_number: 2,
          start_byte: 16_777_216,
          end_byte_inclusive: 33_554_431,
          size_bytes: 16_777_216,
        },
      ],
      ready_to_complete: false,
      complete_manifest: [],
    });

    vi.spyOn(api, "evaluateVideoRecordingBucket").mockResolvedValue({
      provider: "r2",
      ready: false,
      checksum_mode: "content_md5",
      cors_ok: false,
      lifecycle_ok: false,
      part_size_ok: true,
      blockers: ["CORS ExposeHeaders must include ETag"],
      warnings: [],
      lifecycle_status: "needs_update",
      lifecycle_prefix: "rec-uploads/",
      missing_rule_ids: ["abort-incomplete-3d"],
      drifted_rule_ids: ["expire-rec-uploads-14d"],
      preserved_rule_count: 0,
      expected_rules: [
        {
          rule_id: "abort-incomplete-3d",
          status: "Enabled",
          prefix: "rec-uploads/",
          days_after_initiation: 3,
          expiration_days: null,
        },
      ],
      merged_rule_ids: ["abort-incomplete-3d", "expire-rec-uploads-14d"],
      merged_rules_count: 2,
    });

    const { container } = renderPanel(true);
    expect(
      screen.getByText("Multipart upload & bucket readiness"),
    ).toBeTruthy();

    await user.click(
      screen.getByRole("button", { name: "Plan multipart upload" }),
    );
    expect(await screen.findByText("Over quota")).toBeTruthy();
    expect(screen.getByText("Checksum: SHA-256")).toBeTruthy();
    expect(
      screen.getByText(/2 parts · 16\.0 MiB per part · 1 missing · 0 complete/),
    ).toBeTruthy();
    expect(
      screen.getByText("rec-uploads/sess-1/participant-1/take-1/seg-0000.mp4"),
    ).toBeTruthy();

    await user.click(screen.getByRole("radio", { name: "R2" }));
    await user.click(screen.getByRole("button", { name: "Check bucket" }));
    expect(await screen.findByText("Bucket needs setup")).toBeTruthy();
    expect(screen.getByText("Needs lifecycle update")).toBeTruthy();
    expect(
      screen.getByText("CORS ExposeHeaders must include ETag"),
    ).toBeTruthy();
    expect(screen.getByText("Create abort-incomplete-3d")).toBeTruthy();
    expect(screen.getByText("Update expire-rec-uploads-14d")).toBeTruthy();

    await expectNoA11yViolations(container);
  });
});
