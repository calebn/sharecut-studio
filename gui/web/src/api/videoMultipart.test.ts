import { afterEach, describe, expect, it, vi } from "vitest";
import {
  evaluateVideoRecordingBucket,
  planVideoMultipartUpload,
} from "./videoMultipart";

const PROJECT_PATH = "/episodes/ep-14/episode.sharecut";
const PATH_QUERY = `path=${encodeURIComponent(PROJECT_PATH)}`;

function reply(body: unknown, init?: ResponseInit) {
  return vi.spyOn(globalThis, "fetch").mockResolvedValue(
    new Response(JSON.stringify(body), {
      status: 200,
      headers: { "Content-Type": "application/json" },
      ...init,
    }),
  );
}

describe("videoMultipart API client", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("refuses blank or guest share paths before sending any request", async () => {
    const spy = reply({});
    await expect(
      planVideoMultipartUpload({
        projectPath: "   ",
        sessionId: "sess-1",
        participantId: "p-1",
        takeId: "take-1",
        segmentIndex: 0,
        totalBytes: 32_000_000,
        projectedSessionBytes: 128_000_000,
      }),
    ).rejects.toThrow(/episode path/i);
    await expect(
      planVideoMultipartUpload({
        projectPath: "share:guest-tok",
        sessionId: "sess-1",
        participantId: "p-1",
        takeId: "take-1",
        segmentIndex: 0,
        totalBytes: 32_000_000,
        projectedSessionBytes: 128_000_000,
      }),
    ).rejects.toThrow(/shared view/i);
    await expect(
      evaluateVideoRecordingBucket({
        projectPath: "share:guest-tok",
        provider: "s3",
        supportsMultipart: true,
        supportsSha256Checksum: true,
        supportsContentMd5: true,
        corsAllowedMethods: ["PUT"],
        corsExposeHeaders: ["ETag"],
        corsAllowedOrigins: ["https://sharecut.example"],
      }),
    ).rejects.toThrow(/shared view/i);
    expect(spy).not.toHaveBeenCalled();
  });

  it("rejects non-canonical expected_checksums keys before calling fetch", async () => {
    const spy = reply({});
    for (const badKey of ["0", "01", "abc", "\u00b2", "1234567"]) {
      await expect(
        planVideoMultipartUpload({
          projectPath: PROJECT_PATH,
          sessionId: "sess-1",
          participantId: "p-1",
          takeId: "take-1",
          segmentIndex: 0,
          totalBytes: 16_777_216,
          projectedSessionBytes: 16_777_216,
          expectedChecksums: { [badKey]: "abcd" },
        }),
      ).rejects.toThrow(/canonical positive ASCII/i);
    }
    expect(spy).not.toHaveBeenCalled();
  });

  it("posts multipart upload plan with strict schema and rejects malformed payloads", async () => {
    const spy = reply({
      object_key: "rec-uploads/sess-1/p-1/take-1/seg-0000.mp4",
      media_kind: "video",
      checksum_mode: "sha256",
      total_bytes: 33_554_432,
      part_size_bytes: 16_777_216,
      part_count: 2,
      quota: {
        allowed: true,
        reason: "ok",
        media_kind: "video",
        quota_bytes: 256_000_000,
        used_bytes: 33_554_432,
        candidate_bytes: 33_554_432,
        remaining_bytes: 222_445_568,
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

    const plan = await planVideoMultipartUpload({
      projectPath: PROJECT_PATH,
      sessionId: "sess-1",
      participantId: "p-1",
      takeId: "take-1",
      segmentIndex: 0,
      totalBytes: 33_554_432,
      projectedSessionBytes: 128_000_000,
      expectedChecksums: { "1": "sha-part-1", "2": "sha-part-2" },
      enforceQuota: false,
    });

    expect(plan.part_count).toBe(2);
    expect(plan.checksum_mode).toBe("sha256");
    expect(plan.missing_parts).toHaveLength(1);
    const [url, init] = spy.mock.calls[0]!;
    expect(url).toBe(`/api/video/multipart/plan?${PATH_QUERY}`);
    expect(init?.method).toBe("POST");

    reply({ object_key: "missing-fields" });
    await expect(
      planVideoMultipartUpload({
        projectPath: PROJECT_PATH,
        sessionId: "sess-1",
        participantId: "p-1",
        takeId: "take-1",
        segmentIndex: 0,
        totalBytes: 16_777_216,
        projectedSessionBytes: 16_777_216,
      }),
    ).rejects.toThrow(/unreadable/i);
  });

  it("evaluates recording bucket readiness and lifecycle diff without credentials", async () => {
    const spy = reply({
      provider: "r2",
      ready: false,
      checksum_mode: "content_md5",
      cors_ok: false,
      lifecycle_ok: false,
      part_size_ok: true,
      blockers: ["CORS ExposeHeaders must include ETag"],
      warnings: [
        "Bucket lacks SHA-256 per-part checksums; falling back to Content-MD5",
      ],
      lifecycle_status: "needs_update",
      lifecycle_prefix: "rec-uploads/",
      missing_rule_ids: ["abort-incomplete-3d", "expire-rec-uploads-14d"],
      drifted_rule_ids: [],
      preserved_rule_count: 1,
      expected_rules: [
        {
          rule_id: "abort-incomplete-3d",
          status: "Enabled",
          prefix: "rec-uploads/",
          days_after_initiation: 3,
          expiration_days: null,
        },
      ],
      merged_rule_ids: ["existing-archive", "abort-incomplete-3d"],
      merged_rules_count: 2,
    });

    const evalResp = await evaluateVideoRecordingBucket({
      projectPath: PROJECT_PATH,
      provider: "r2",
      supportsMultipart: true,
      supportsSha256Checksum: false,
      supportsContentMd5: true,
      corsAllowedMethods: ["GET", "HEAD", "PUT"],
      corsExposeHeaders: [],
      corsAllowedOrigins: ["https://studio.sharecut.example"],
      abortIncompleteDays: 3,
      expireDays: 14,
    });

    expect(evalResp.ready).toBe(false);
    expect(evalResp.checksum_mode).toBe("content_md5");
    expect(evalResp.missing_rule_ids).toHaveLength(2);
    const [url, init] = spy.mock.calls[0]!;
    expect(url).toBe(`/api/video/multipart/bucket/evaluate?${PATH_QUERY}`);
    expect(init?.method).toBe("POST");
  });
});
