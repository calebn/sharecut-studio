import { useEffect, useRef, useState } from "react";
import {
  evaluateVideoRecordingBucket,
  type MultipartMediaKind,
  type ObjectStoreProviderKind,
  planVideoMultipartUpload,
  type RecordingBucketEvaluationResponse,
  type RecordingMultipartPlanResponse,
} from "../api";
import { isAbortError } from "../utils/apiError";
import { useProjectMutation } from "./useProjectMutation";

export type MultipartPlanDraft = {
  readonly sessionId: string;
  readonly participantId: string;
  readonly takeId: string;
  readonly segmentIndexText: string;
  readonly totalBytesText: string;
  readonly projectedSessionBytesText: string;
  readonly mediaKind: MultipartMediaKind;
  readonly bucketSupportsSha256: boolean;
  readonly enforceQuota: boolean;
};

export type BucketEvaluateDraft = {
  readonly provider: ObjectStoreProviderKind;
  readonly supportsMultipart: boolean;
  readonly supportsSha256Checksum: boolean;
  readonly supportsContentMd5: boolean;
  readonly corsExposeEtag: boolean;
  readonly includeLifecycleRules: boolean;
  readonly prefix: string;
  readonly abortIncompleteDaysText: string;
  readonly expireDaysText: string;
};

export type UseVideoMultipartOptions = {
  readonly enabled: boolean;
  readonly projectPath: string;
};

export type VideoMultipartModel = {
  readonly active: boolean;
  readonly busy: boolean;
  readonly error: string | null;
  readonly planDraft: MultipartPlanDraft;
  readonly planValidationError: string | null;
  readonly planResult: RecordingMultipartPlanResponse | null;
  readonly bucketDraft: BucketEvaluateDraft;
  readonly bucketValidationError: string | null;
  readonly bucketResult: RecordingBucketEvaluationResponse | null;
  readonly updatePlanDraft: (patch: Partial<MultipartPlanDraft>) => void;
  readonly updateBucketDraft: (patch: Partial<BucketEvaluateDraft>) => void;
  readonly planUpload: () => Promise<void>;
  readonly evaluateBucket: () => Promise<void>;
};

const DEFAULT_PLAN_DRAFT: MultipartPlanDraft = {
  sessionId: "sess-1",
  participantId: "participant-1",
  takeId: "take-1",
  segmentIndexText: "0",
  totalBytesText: "33554432",
  projectedSessionBytesText: "134217728",
  mediaKind: "video",
  bucketSupportsSha256: true,
  enforceQuota: false,
};

const DEFAULT_BUCKET_DRAFT: BucketEvaluateDraft = {
  provider: "s3",
  supportsMultipart: true,
  supportsSha256Checksum: true,
  supportsContentMd5: true,
  corsExposeEtag: true,
  includeLifecycleRules: false,
  prefix: "rec-uploads/",
  abortIncompleteDaysText: "3",
  expireDaysText: "14",
};

function ownGet<V>(record: Readonly<Record<string, V>>, key: string): V | null {
  return Object.hasOwn(record, key) ? (record[key] ?? null) : null;
}

function parseIntText(value: string, min: number): number | null {
  const trimmed = value.trim();
  if (!/^\d+$/.test(trimmed)) return null;
  const parsed = Number(trimmed);
  return Number.isSafeInteger(parsed) && parsed >= min ? parsed : null;
}

function validatePlanDraft(draft: MultipartPlanDraft):
  | {
      readonly ok: true;
      readonly sessionId: string;
      readonly participantId: string;
      readonly takeId: string;
      readonly segmentIndex: number;
      readonly totalBytes: number;
      readonly projectedSessionBytes: number;
    }
  | { readonly ok: false; readonly reason: string } {
  const sessionId = draft.sessionId.trim();
  const participantId = draft.participantId.trim();
  const takeId = draft.takeId.trim();
  if (!sessionId || !participantId || !takeId) {
    return {
      ok: false,
      reason: "Enter session, participant, and take IDs.",
    };
  }
  const segmentIndex = parseIntText(draft.segmentIndexText, 0);
  if (segmentIndex === null) {
    return {
      ok: false,
      reason: "Segment index must be zero or a positive whole number.",
    };
  }
  const totalBytes = parseIntText(draft.totalBytesText, 1);
  if (totalBytes === null) {
    return {
      ok: false,
      reason: "Segment bytes must be a positive whole number.",
    };
  }
  const projectedMin = draft.mediaKind === "video" ? 1 : 0;
  const projectedSessionBytes = parseIntText(
    draft.projectedSessionBytesText,
    projectedMin,
  );
  if (projectedSessionBytes === null) {
    return {
      ok: false,
      reason:
        draft.mediaKind === "video"
          ? "Projected video session bytes must be a positive whole number."
          : "Projected session bytes must be zero or a positive whole number.",
    };
  }
  return {
    ok: true,
    sessionId,
    participantId,
    takeId,
    segmentIndex,
    totalBytes,
    projectedSessionBytes,
  };
}

function validateBucketDraft(draft: BucketEvaluateDraft):
  | {
      readonly ok: true;
      readonly prefix: string;
      readonly abortIncompleteDays: number;
      readonly expireDays: number;
    }
  | { readonly ok: false; readonly reason: string } {
  const prefix = draft.prefix.trim();
  if (!prefix || prefix.startsWith("/") || !prefix.endsWith("/")) {
    return {
      ok: false,
      reason:
        "Enter a relative slash-terminated bucket prefix (e.g. rec-uploads/).",
    };
  }
  const abortIncompleteDays = parseIntText(draft.abortIncompleteDaysText, 1);
  if (abortIncompleteDays === null) {
    return {
      ok: false,
      reason: "Abort incomplete days must be a positive whole number.",
    };
  }
  const expireDays = parseIntText(draft.expireDaysText, 1);
  if (expireDays === null) {
    return {
      ok: false,
      reason: "Expire days must be a positive whole number.",
    };
  }
  if (expireDays < abortIncompleteDays) {
    return {
      ok: false,
      reason: "Expire days must be greater than or equal to abort days.",
    };
  }
  return { ok: true, prefix, abortIncompleteDays, expireDays };
}

/**
 * Host-only Video Multipart Upload & Bucket Readiness hook (`VID-05` Slice 4):
 * issues zero requests on mount, isolates draft/result/error/busy state per
 * `projectPath`, aborts in-flight checks cleanly across project switches or
 * unmount, and swallows aborted/stale rejections before `useProjectMutation`
 * error reporting.
 */
export function useVideoMultipart(
  options: UseVideoMultipartOptions,
): VideoMultipartModel {
  const { enabled, projectPath } = options;

  const [planDraftByPath, setPlanDraftByPath] = useState<
    Readonly<Record<string, MultipartPlanDraft>>
  >({});
  const [planByPath, setPlanByPath] = useState<
    Readonly<Record<string, RecordingMultipartPlanResponse>>
  >({});
  const [bucketDraftByPath, setBucketDraftByPath] = useState<
    Readonly<Record<string, BucketEvaluateDraft>>
  >({});
  const [bucketByPath, setBucketByPath] = useState<
    Readonly<Record<string, RecordingBucketEvaluationResponse>>
  >({});
  const [errorOwner, setErrorOwner] = useState<string | null>(null);
  const [busyPath, setBusyPath] = useState<string | null>(null);

  const {
    run: runMutation,
    setError,
    error,
  } = useProjectMutation("video-multipart");

  const mountedRef = useRef(true);
  const requestIdRef = useRef(0);
  const controllerRef = useRef<AbortController | null>(null);
  const projectPathRef = useRef(projectPath);

  const active = enabled && projectPath.trim() !== "";

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      requestIdRef.current += 1;
      controllerRef.current?.abort();
      controllerRef.current = null;
    };
  }, []);

  useEffect(() => {
    projectPathRef.current = projectPath;
    requestIdRef.current += 1;
    controllerRef.current?.abort();
    controllerRef.current = null;
  }, [active, projectPath]);

  const planDraft = ownGet(planDraftByPath, projectPath) ?? DEFAULT_PLAN_DRAFT;
  const bucketDraft =
    ownGet(bucketDraftByPath, projectPath) ?? DEFAULT_BUCKET_DRAFT;
  const planValidation = validatePlanDraft(planDraft);
  const bucketValidation = validateBucketDraft(bucketDraft);

  const updatePlanDraft = (patch: Partial<MultipartPlanDraft>) => {
    if (!active) return;
    setPlanDraftByPath((prev) => {
      const base = ownGet(prev, projectPath) ?? DEFAULT_PLAN_DRAFT;
      return { ...prev, [projectPath]: { ...base, ...patch } };
    });
  };

  const updateBucketDraft = (patch: Partial<BucketEvaluateDraft>) => {
    if (!active) return;
    setBucketDraftByPath((prev) => {
      const base = ownGet(prev, projectPath) ?? DEFAULT_BUCKET_DRAFT;
      return { ...prev, [projectPath]: { ...base, ...patch } };
    });
  };

  const runAction = async <T>(
    action: (targetPath: string, signal: AbortSignal) => Promise<T>,
    onSuccess: (targetPath: string, result: T) => void,
  ): Promise<void> => {
    if (!active || controllerRef.current !== null) return;
    const controller = new AbortController();
    controllerRef.current = controller;
    requestIdRef.current += 1;
    const requestId = requestIdRef.current;
    const targetPath = projectPath;
    setBusyPath(targetPath);
    try {
      let settledNormally = true;
      const outcome = await runMutation(async () => {
        try {
          const result = await action(targetPath, controller.signal);
          if (
            mountedRef.current &&
            requestIdRef.current === requestId &&
            !controller.signal.aborted &&
            projectPathRef.current === targetPath
          ) {
            onSuccess(targetPath, result);
          }
          return result;
        } catch (failure: unknown) {
          if (
            isAbortError(failure) ||
            controller.signal.aborted ||
            requestIdRef.current !== requestId ||
            projectPathRef.current !== targetPath
          ) {
            settledNormally = false;
            return null;
          }
          throw failure;
        }
      });
      if (
        settledNormally &&
        mountedRef.current &&
        requestIdRef.current === requestId &&
        !controller.signal.aborted &&
        projectPathRef.current === targetPath
      ) {
        setErrorOwner(outcome === undefined ? targetPath : null);
      }
    } finally {
      if (controllerRef.current === controller) {
        controllerRef.current = null;
      }
      if (mountedRef.current) {
        setBusyPath((cur) => (cur === targetPath ? null : cur));
      }
    }
  };

  const planUpload = async (): Promise<void> => {
    if (!active) return;
    if (!planValidation.ok) {
      setErrorOwner(projectPath);
      setError(planValidation.reason);
      return;
    }
    const {
      sessionId,
      participantId,
      takeId,
      segmentIndex,
      totalBytes,
      projectedSessionBytes,
    } = planValidation;
    const draft = planDraft;
    await runAction(
      (targetPath, signal) =>
        planVideoMultipartUpload({
          projectPath: targetPath,
          sessionId,
          participantId,
          takeId,
          segmentIndex,
          totalBytes,
          projectedSessionBytes,
          mediaKind: draft.mediaKind,
          bucketSupportsSha256: draft.bucketSupportsSha256,
          enforceQuota: draft.enforceQuota,
          signal,
        }),
      (targetPath, resp) => {
        setPlanByPath((prev) => ({ ...prev, [targetPath]: resp }));
      },
    );
  };

  const evaluateBucket = async (): Promise<void> => {
    if (!active) return;
    if (!bucketValidation.ok) {
      setErrorOwner(projectPath);
      setError(bucketValidation.reason);
      return;
    }
    const { prefix, abortIncompleteDays, expireDays } = bucketValidation;
    const draft = bucketDraft;
    await runAction(
      (targetPath, signal) =>
        evaluateVideoRecordingBucket({
          projectPath: targetPath,
          provider: draft.provider,
          supportsMultipart: draft.supportsMultipart,
          supportsSha256Checksum: draft.supportsSha256Checksum,
          supportsContentMd5: draft.supportsContentMd5,
          corsAllowedMethods: ["GET", "HEAD", "PUT"],
          corsExposeHeaders: draft.corsExposeEtag ? ["ETag"] : [],
          corsAllowedOrigins: ["https://studio.sharecut.example"],
          existingLifecycleRules: draft.includeLifecycleRules
            ? [
                {
                  ID: "sharecut-abort-incomplete-multipart",
                  Status: "Enabled",
                  Filter: { Prefix: prefix },
                  AbortIncompleteMultipartUpload: {
                    DaysAfterInitiation: abortIncompleteDays,
                  },
                },
                {
                  ID: "sharecut-expire-rec-uploads",
                  Status: "Enabled",
                  Filter: { Prefix: prefix },
                  Expiration: { Days: expireDays },
                },
              ]
            : null,
          prefix,
          abortIncompleteDays,
          expireDays,
          signal,
        }),
      (targetPath, resp) => {
        setBucketByPath((prev) => ({ ...prev, [targetPath]: resp }));
      },
    );
  };

  const busy = active && busyPath === projectPath;
  const visibleError = active && errorOwner === projectPath ? error : null;

  return {
    active,
    busy,
    error: visibleError,
    planDraft,
    planValidationError: planValidation.ok ? null : planValidation.reason,
    planResult: active ? ownGet(planByPath, projectPath) : null,
    bucketDraft,
    bucketValidationError: bucketValidation.ok ? null : bucketValidation.reason,
    bucketResult: active ? ownGet(bucketByPath, projectPath) : null,
    updatePlanDraft,
    updateBucketDraft,
    planUpload,
    evaluateBucket,
  };
}
