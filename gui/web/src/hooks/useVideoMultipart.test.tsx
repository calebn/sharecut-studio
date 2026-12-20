import { act, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import * as api from "../api";
import { useVideoMultipart } from "./useVideoMultipart";

const PROJECT_A = "/episodes/ep-a/episode.sharecut";
const PROJECT_B = "/episodes/ep-b/episode.sharecut";

describe("useVideoMultipart", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("issues zero network calls on mount and stays inert when disabled or blank", async () => {
    const planSpy = vi.spyOn(api, "planVideoMultipartUpload");
    const bucketSpy = vi.spyOn(api, "evaluateVideoRecordingBucket");

    const { result: off } = renderHook(() =>
      useVideoMultipart({ enabled: false, projectPath: PROJECT_A }),
    );
    expect(off.current.active).toBe(false);
    await act(async () => {
      await off.current.planUpload();
      await off.current.evaluateBucket();
    });
    expect(planSpy).not.toHaveBeenCalled();
    expect(bucketSpy).not.toHaveBeenCalled();

    const { result: on } = renderHook(() =>
      useVideoMultipart({ enabled: true, projectPath: PROJECT_A }),
    );
    expect(on.current.active).toBe(true);
    expect(planSpy).not.toHaveBeenCalled();
    expect(bucketSpy).not.toHaveBeenCalled();
  });

  it("plans multipart upload and evaluates bucket readiness cleanly on demand", async () => {
    const planSpy = vi
      .spyOn(api, "planVideoMultipartUpload")
      .mockResolvedValue({
        object_key: "rec-uploads/sess-1/participant-1/take-1/seg-0000.mp4",
        media_kind: "video",
        checksum_mode: "sha256",
        total_bytes: 33_554_432,
        part_size_bytes: 16_777_216,
        part_count: 2,
        quota: {
          allowed: true,
          reason: "ok",
          media_kind: "video",
          quota_bytes: 268_435_456,
          used_bytes: 33_554_432,
          candidate_bytes: 33_554_432,
          remaining_bytes: 234_881_024,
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
            part_number: 1,
            start_byte: 0,
            end_byte_inclusive: 16_777_215,
            size_bytes: 16_777_216,
          },
        ],
        ready_to_complete: false,
        complete_manifest: [],
      });

    const bucketSpy = vi
      .spyOn(api, "evaluateVideoRecordingBucket")
      .mockResolvedValue({
        provider: "s3",
        ready: true,
        checksum_mode: "sha256",
        cors_ok: true,
        lifecycle_ok: true,
        part_size_ok: true,
        blockers: [],
        warnings: [],
        lifecycle_status: "up_to_date",
        lifecycle_prefix: "rec-uploads/",
        missing_rule_ids: [],
        drifted_rule_ids: [],
        preserved_rule_count: 0,
        expected_rules: [],
        merged_rule_ids: ["abort-incomplete-3d", "expire-rec-uploads-14d"],
        merged_rules_count: 2,
      });

    const { result } = renderHook(() =>
      useVideoMultipart({ enabled: true, projectPath: PROJECT_A }),
    );

    act(() => {
      result.current.updatePlanDraft({ mediaKind: "audio" });
      result.current.updateBucketDraft({ includeLifecycleRules: true });
    });

    await act(async () => {
      await result.current.planUpload();
    });
    expect(planSpy).toHaveBeenCalledWith(
      expect.objectContaining({
        projectPath: PROJECT_A,
        mediaKind: "audio",
      }),
    );
    expect(result.current.planResult?.part_count).toBe(2);

    await act(async () => {
      await result.current.evaluateBucket();
    });
    expect(bucketSpy).toHaveBeenCalledWith(
      expect.objectContaining({
        projectPath: PROJECT_A,
        provider: "s3",
        corsAllowedMethods: ["GET", "HEAD", "PUT"],
      }),
    );
    expect(result.current.bucketResult?.ready).toBe(true);
  });

  it("isolates drafts and swallows aborted in-flight mutations across project switches", async () => {
    let rejectStale: (err: Error) => void = () => {};
    vi.spyOn(api, "planVideoMultipartUpload").mockImplementation(
      () =>
        new Promise((_, reject) => {
          rejectStale = reject;
        }),
    );

    const { result, rerender } = renderHook(
      (props: { readonly path: string }) =>
        useVideoMultipart({ enabled: true, projectPath: props.path }),
      { initialProps: { path: PROJECT_A } },
    );

    act(() => {
      result.current.updatePlanDraft({ sessionId: "sess-custom-a" });
    });
    expect(result.current.planDraft.sessionId).toBe("sess-custom-a");

    let pendingPlan: Promise<void> | undefined;
    act(() => {
      pendingPlan = result.current.planUpload();
    });
    expect(result.current.busy).toBe(true);

    rerender({ path: PROJECT_B });
    expect(result.current.busy).toBe(false);
    expect(result.current.error).toBeNull();
    expect(result.current.planDraft.sessionId).toBe("sess-1");

    const abortErr = new Error("Aborted");
    abortErr.name = "AbortError";
    rejectStale(abortErr);
    await act(async () => {
      await pendingPlan;
    });
    expect(result.current.error).toBeNull();
  });
});
