import { useEffect, useRef, useState } from "react";
import {
  auditIosPrivacyManifest,
  evaluateNativeCaptureSession,
  fetchNativeCaptureBackend,
  type IosPrivacyAuditResponse,
  type NativeCaptureBackendSnapshot,
  type NativeCaptureRung,
  type NativeCaptureSessionDecisionResponse,
  type NativeHostFamily,
  type NativeThermalState,
} from "../api";
import { errorMessage, isAbortError } from "../utils/apiError";
import { useProjectMutation } from "./useProjectMutation";

const LOAD_FAILED = "Couldn't load native capture status. Try again.";
const MAX_MULTIPART_PARTS = 10_000;
const PRIVACY_SUFFIXES = new Set<string>([".json", ".plist", ".xcprivacy"]);

export type NativeCaptureSessionDraft = {
  readonly participantId: string;
  readonly currentRung: NativeCaptureRung;
  readonly thermalState: NativeThermalState;
  readonly audioActive: boolean;
  readonly appInForeground: boolean;
  readonly isCapturingVideo: boolean;
  readonly isFinalizingFlush: boolean;
  readonly networkAvailable: boolean;
  readonly lowPowerMode: boolean;
  readonly allowsCellular: boolean;
  readonly isCellular: boolean;
  readonly remainingPartsText: string;
  readonly presignedAtSecText: string;
  readonly nowSecText: string;
};

export type IosPrivacyAuditDraft = {
  readonly infoPlistPath: string;
  readonly privacyManifestPath: string;
};

export type UseVideoNativeCaptureOptions = {
  readonly enabled: boolean;
  readonly projectPath: string;
};

export type VideoNativeCaptureModel = {
  readonly visible: boolean;
  readonly loading: boolean;
  readonly busy: boolean;
  readonly error: string | null;
  readonly backend: NativeCaptureBackendSnapshot | null;
  readonly hostFamilyOverride: NativeHostFamily | null;
  readonly sessionDraft: NativeCaptureSessionDraft;
  readonly sessionValidationError: string | null;
  readonly sessionDecision: NativeCaptureSessionDecisionResponse | null;
  readonly privacyDraft: IosPrivacyAuditDraft;
  readonly privacyValidationError: string | null;
  readonly privacyAudit: IosPrivacyAuditResponse | null;
  readonly setHostFamilyOverride: (family: NativeHostFamily | null) => void;
  readonly updateSessionDraft: (
    patch: Partial<NativeCaptureSessionDraft>,
  ) => void;
  readonly updatePrivacyDraft: (patch: Partial<IosPrivacyAuditDraft>) => void;
  readonly refresh: () => Promise<void>;
  readonly evaluateSession: () => Promise<void>;
  readonly runPrivacyAudit: () => Promise<void>;
};

type BackendEnvelope = {
  readonly projectPath: string;
  readonly scopeKey: string;
  readonly snapshot: NativeCaptureBackendSnapshot;
};

const DEFAULT_SESSION_DRAFT: NativeCaptureSessionDraft = {
  participantId: "participant-1",
  currentRung: "4k30",
  thermalState: "nominal",
  audioActive: true,
  appInForeground: true,
  isCapturingVideo: true,
  isFinalizingFlush: false,
  networkAvailable: true,
  lowPowerMode: false,
  allowsCellular: true,
  isCellular: false,
  remainingPartsText: "1, 2",
  presignedAtSecText: "0",
  nowSecText: "600",
};

const DEFAULT_PRIVACY_DRAFT: IosPrivacyAuditDraft = {
  infoPlistPath: "ios/Info.plist",
  privacyManifestPath: "ios/PrivacyInfo.xcprivacy",
};

function ownGet<V>(record: Readonly<Record<string, V>>, key: string): V | null {
  return Object.hasOwn(record, key) ? (record[key] ?? null) : null;
}

function scopeKey(
  projectPath: string,
  hostFamily: NativeHostFamily | null,
): string {
  return `${projectPath}::${hostFamily ?? "auto"}`;
}

function hasControlChars(value: string): boolean {
  for (let i = 0; i < value.length; i += 1) {
    const code = value.charCodeAt(i);
    if (code <= 0x1f || (code >= 0x7f && code <= 0x9f)) {
      return true;
    }
  }
  return false;
}

function parsePartNumbers(
  text: string,
):
  | { readonly ok: true; readonly parts: readonly number[] }
  | { readonly ok: false; readonly reason: string } {
  const trimmed = text.trim();
  if (trimmed === "") {
    return { ok: true, parts: [] };
  }
  const tokens = trimmed.split(/[\s,]+/).filter((t) => t !== "");
  const parts: number[] = [];
  const seen = new Set<number>();
  for (const token of tokens) {
    if (!/^\d+$/.test(token)) {
      return {
        ok: false,
        reason: "Remaining parts must be comma-separated whole numbers.",
      };
    }
    const parsed = Number(token);
    if (
      !Number.isSafeInteger(parsed) ||
      parsed < 1 ||
      parsed > MAX_MULTIPART_PARTS
    ) {
      return {
        ok: false,
        reason: `Part numbers must be between 1 and ${MAX_MULTIPART_PARTS}.`,
      };
    }
    if (seen.has(parsed)) {
      return { ok: false, reason: `Duplicate part number ${parsed}.` };
    }
    seen.add(parsed);
    parts.push(parsed);
  }
  return { ok: true, parts };
}

function parseFiniteNonNegText(value: string): number | null {
  const trimmed = value.trim();
  if (trimmed === "") return null;
  const parsed = Number(trimmed);
  return Number.isFinite(parsed) && parsed >= 0 ? parsed : null;
}

function validateSessionDraft(draft: NativeCaptureSessionDraft):
  | {
      readonly ok: true;
      readonly participantId: string;
      readonly remainingParts: readonly number[];
      readonly presignedAtSec: number;
      readonly nowSec: number;
    }
  | { readonly ok: false; readonly reason: string } {
  const pid = draft.participantId.trim();
  if (
    !pid ||
    hasControlChars(pid) ||
    pid.includes("/") ||
    pid.includes("\\") ||
    pid.includes("..") ||
    pid.toLowerCase().startsWith("file:")
  ) {
    return {
      ok: false,
      reason: "Enter a clean participant ID without slashes or '..'.",
    };
  }
  const partsCheck = parsePartNumbers(draft.remainingPartsText);
  if (!partsCheck.ok) {
    return partsCheck;
  }
  const presignedAtSec = parseFiniteNonNegText(draft.presignedAtSecText);
  if (presignedAtSec === null) {
    return {
      ok: false,
      reason: "Presigned time must be zero or a positive number.",
    };
  }
  const nowSec = parseFiniteNonNegText(draft.nowSecText);
  if (nowSec === null || nowSec < presignedAtSec) {
    return {
      ok: false,
      reason: "Current time must be greater than or equal to presigned time.",
    };
  }
  return {
    ok: true,
    participantId: pid,
    remainingParts: partsCheck.parts,
    presignedAtSec,
    nowSec,
  };
}

function validateRelativeManifestPath(
  value: string,
  label: string,
):
  | { readonly ok: true; readonly path: string }
  | { readonly ok: false; readonly reason: string } {
  const clean = value.trim();
  if (
    !clean ||
    hasControlChars(clean) ||
    clean.startsWith("/") ||
    clean.startsWith("\\") ||
    clean.includes("\\") ||
    clean.toLowerCase().startsWith("file:") ||
    clean.split("/").includes("..")
  ) {
    return { ok: false, reason: `${label} must be a workspace-relative path.` };
  }
  const dotIdx = clean.lastIndexOf(".");
  const suffix = dotIdx >= 0 ? clean.slice(dotIdx).toLowerCase() : "";
  if (!PRIVACY_SUFFIXES.has(suffix)) {
    return {
      ok: false,
      reason: `${label} must end with .xcprivacy, .plist, or .json.`,
    };
  }
  return { ok: true, path: clean };
}

function validatePrivacyDraft(draft: IosPrivacyAuditDraft):
  | {
      readonly ok: true;
      readonly infoPlistPath: string;
      readonly privacyManifestPath: string;
    }
  | { readonly ok: false; readonly reason: string } {
  const infoCheck = validateRelativeManifestPath(
    draft.infoPlistPath,
    "Info.plist path",
  );
  if (!infoCheck.ok) return infoCheck;
  const manifestCheck = validateRelativeManifestPath(
    draft.privacyManifestPath,
    "Privacy manifest path",
  );
  if (!manifestCheck.ok) return manifestCheck;
  return {
    ok: true,
    infoPlistPath: infoCheck.path,
    privacyManifestPath: manifestCheck.path,
  };
}

/**
 * Host-only `PODCAST_VIDEO`-gated hook for Native Video Capture & iOS Privacy
 * Audit (`VID-15` Slice 4): loads backend capabilities only when enabled on a
 * host episode, isolates drafts and results per project via `Object.hasOwn`,
 * cancels stale async work cleanly, and honors `visible === false`.
 */
export function useVideoNativeCapture(
  options: UseVideoNativeCaptureOptions,
): VideoNativeCaptureModel {
  const { enabled, projectPath } = options;

  const [envelope, setEnvelope] = useState<BackendEnvelope | null>(null);
  const [hostFamilyByPath, setHostFamilyByPath] = useState<
    Readonly<Record<string, NativeHostFamily | null>>
  >({});
  const [settledKey, setSettledKey] = useState<string | null>(null);
  const [loadingKey, setLoadingKey] = useState<string | null>(null);
  const [errorOwner, setErrorOwner] = useState<string | null>(null);
  const [busyPath, setBusyPath] = useState<string | null>(null);
  const [sessionDraftByPath, setSessionDraftByPath] = useState<
    Readonly<Record<string, NativeCaptureSessionDraft>>
  >({});
  const [sessionDecisionByPath, setSessionDecisionByPath] = useState<
    Readonly<Record<string, NativeCaptureSessionDecisionResponse>>
  >({});
  const [privacyDraftByPath, setPrivacyDraftByPath] = useState<
    Readonly<Record<string, IosPrivacyAuditDraft>>
  >({});
  const [privacyAuditByPath, setPrivacyAuditByPath] = useState<
    Readonly<Record<string, IosPrivacyAuditResponse>>
  >({});

  const {
    run: runMutation,
    setError,
    error,
  } = useProjectMutation("video-native-capture");

  const mountedRef = useRef(true);
  const requestIdRef = useRef(0);
  const loadControllerRef = useRef<AbortController | null>(null);
  const mutationControllerRef = useRef<AbortController | null>(null);
  const projectPathRef = useRef(projectPath);

  const cleanPath = projectPath.trim();
  const active =
    enabled &&
    cleanPath !== "" &&
    !cleanPath.startsWith("share:") &&
    !cleanPath.startsWith("record:");
  const hostFamilyOverride = active
    ? ownGet(hostFamilyByPath, projectPath)
    : null;
  const activeScopeKey = scopeKey(projectPath, hostFamilyOverride);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      requestIdRef.current += 1;
      loadControllerRef.current?.abort();
      loadControllerRef.current = null;
      mutationControllerRef.current?.abort();
      mutationControllerRef.current = null;
    };
  }, []);

  useEffect(() => {
    projectPathRef.current = projectPath;
    mutationControllerRef.current?.abort();
    mutationControllerRef.current = null;
    if (!active) {
      requestIdRef.current += 1;
      loadControllerRef.current?.abort();
      loadControllerRef.current = null;
      return;
    }

    loadControllerRef.current?.abort();
    const controller = new AbortController();
    loadControllerRef.current = controller;
    requestIdRef.current += 1;
    const requestId = requestIdRef.current;

    const isCurrent = () =>
      mountedRef.current &&
      requestIdRef.current === requestId &&
      !controller.signal.aborted &&
      projectPathRef.current === projectPath;

    fetchNativeCaptureBackend({
      projectPath,
      hostFamily: hostFamilyOverride,
      signal: controller.signal,
    })
      .then((snapshot) => {
        if (!isCurrent()) return;
        setEnvelope({ projectPath, scopeKey: activeScopeKey, snapshot });
        setSettledKey(activeScopeKey);
        setErrorOwner(null);
        setError(null);
      })
      .catch((failure: unknown) => {
        if (!isCurrent() || isAbortError(failure)) return;
        setSettledKey(activeScopeKey);
        setErrorOwner(projectPath);
        setError(errorMessage(failure, LOAD_FAILED));
      })
      .finally(() => {
        if (loadControllerRef.current === controller) {
          loadControllerRef.current = null;
        }
        if (mountedRef.current) {
          setLoadingKey((cur) => (cur === activeScopeKey ? null : cur));
        }
      });

    return () => {
      requestIdRef.current += 1;
      controller.abort();
      if (loadControllerRef.current === controller) {
        loadControllerRef.current = null;
      }
    };
  }, [active, activeScopeKey, hostFamilyOverride, projectPath, setError]);

  const owned =
    active &&
    envelope !== null &&
    envelope.projectPath === projectPath &&
    envelope.scopeKey === activeScopeKey;
  const backend = owned ? envelope.snapshot : null;
  const visible = owned && backend !== null && backend.visible;

  const sessionDraft = active
    ? (ownGet(sessionDraftByPath, projectPath) ?? DEFAULT_SESSION_DRAFT)
    : DEFAULT_SESSION_DRAFT;
  const sessionValidation = validateSessionDraft(sessionDraft);
  const sessionDecision = visible
    ? ownGet(sessionDecisionByPath, projectPath)
    : null;

  const privacyDraft = active
    ? (ownGet(privacyDraftByPath, projectPath) ?? DEFAULT_PRIVACY_DRAFT)
    : DEFAULT_PRIVACY_DRAFT;
  const privacyValidation = validatePrivacyDraft(privacyDraft);
  const privacyAudit = visible ? ownGet(privacyAuditByPath, projectPath) : null;

  const setHostFamilyOverride = (family: NativeHostFamily | null) => {
    if (!active) return;
    setHostFamilyByPath((prev) => ({ ...prev, [projectPath]: family }));
  };

  const updateSessionDraft = (patch: Partial<NativeCaptureSessionDraft>) => {
    if (!active) return;
    setSessionDraftByPath((prev) => {
      const base = ownGet(prev, projectPath) ?? DEFAULT_SESSION_DRAFT;
      return { ...prev, [projectPath]: { ...base, ...patch } };
    });
  };

  const updatePrivacyDraft = (patch: Partial<IosPrivacyAuditDraft>) => {
    if (!active) return;
    setPrivacyDraftByPath((prev) => {
      const base = ownGet(prev, projectPath) ?? DEFAULT_PRIVACY_DRAFT;
      return { ...prev, [projectPath]: { ...base, ...patch } };
    });
  };

  const refresh = async (): Promise<void> => {
    if (!active) return;
    loadControllerRef.current?.abort();
    const controller = new AbortController();
    loadControllerRef.current = controller;
    requestIdRef.current += 1;
    const requestId = requestIdRef.current;
    const targetPath = projectPath;
    const targetFamily = hostFamilyOverride;
    const targetKey = activeScopeKey;
    setLoadingKey(targetKey);

    const isCurrent = () =>
      mountedRef.current &&
      requestIdRef.current === requestId &&
      !controller.signal.aborted &&
      projectPathRef.current === targetPath;

    try {
      const snapshot = await fetchNativeCaptureBackend({
        projectPath: targetPath,
        hostFamily: targetFamily,
        signal: controller.signal,
      });
      if (!isCurrent()) return;
      setEnvelope({ projectPath: targetPath, scopeKey: targetKey, snapshot });
      setSettledKey(targetKey);
      setErrorOwner(null);
      setError(null);
    } catch (failure: unknown) {
      if (!isCurrent() || isAbortError(failure)) return;
      setSettledKey(targetKey);
      setErrorOwner(targetPath);
      setError(errorMessage(failure, LOAD_FAILED));
    } finally {
      if (loadControllerRef.current === controller) {
        loadControllerRef.current = null;
      }
      if (mountedRef.current) {
        setLoadingKey((cur) => (cur === targetKey ? null : cur));
      }
    }
  };

  const runAction = async <T>(
    action: (targetPath: string, signal: AbortSignal) => Promise<T>,
    onSuccess: (targetPath: string, result: T) => void,
  ): Promise<void> => {
    if (!active || mutationControllerRef.current !== null) return;
    const controller = new AbortController();
    mutationControllerRef.current = controller;
    const targetPath = projectPath;
    setBusyPath(targetPath);
    try {
      let settledNormally = true;
      const outcome = await runMutation(async () => {
        try {
          const result = await action(targetPath, controller.signal);
          if (
            mountedRef.current &&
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
        !controller.signal.aborted &&
        projectPathRef.current === targetPath
      ) {
        setErrorOwner(outcome === undefined ? targetPath : null);
      }
    } finally {
      if (mutationControllerRef.current === controller) {
        mutationControllerRef.current = null;
      }
      if (mountedRef.current) {
        setBusyPath((cur) => (cur === targetPath ? null : cur));
      }
    }
  };

  const evaluateSession = async (): Promise<void> => {
    if (!active || !visible) return;
    if (!sessionValidation.ok) {
      setErrorOwner(projectPath);
      setError(sessionValidation.reason);
      return;
    }
    const draft = sessionDraft;
    const { participantId, remainingParts, presignedAtSec, nowSec } =
      sessionValidation;
    await runAction(
      (targetPath, signal) =>
        evaluateNativeCaptureSession({
          projectPath: targetPath,
          participantId,
          currentRung: draft.currentRung,
          thermalState: draft.thermalState,
          audioActive: draft.audioActive,
          appInForeground: draft.appInForeground,
          isCapturingVideo: draft.isCapturingVideo,
          isFinalizingFlush: draft.isFinalizingFlush,
          remainingPartNumbers: remainingParts,
          presignedAtSec,
          nowSec,
          networkAvailable: draft.networkAvailable,
          lowPowerMode: draft.lowPowerMode,
          allowsCellular: draft.allowsCellular,
          isCellular: draft.isCellular,
          signal,
        }),
      (targetPath, resp) => {
        setSessionDecisionByPath((prev) => ({ ...prev, [targetPath]: resp }));
      },
    );
  };

  const runPrivacyAudit = async (): Promise<void> => {
    if (!active || !visible) return;
    if (!privacyValidation.ok) {
      setErrorOwner(projectPath);
      setError(privacyValidation.reason);
      return;
    }
    const { infoPlistPath, privacyManifestPath } = privacyValidation;
    await runAction(
      (targetPath, signal) =>
        auditIosPrivacyManifest({
          projectPath: targetPath,
          infoPlistPath,
          privacyManifestPath,
          signal,
        }),
      (targetPath, resp) => {
        setPrivacyAuditByPath((prev) => ({ ...prev, [targetPath]: resp }));
      },
    );
  };

  const busy = active && busyPath === projectPath;
  const loading =
    active && (loadingKey === activeScopeKey || settledKey !== activeScopeKey);
  const visibleError = active && errorOwner === projectPath ? error : null;

  return {
    visible,
    loading,
    busy,
    error: visibleError,
    backend,
    hostFamilyOverride,
    sessionDraft,
    sessionValidationError: sessionValidation.ok
      ? null
      : sessionValidation.reason,
    sessionDecision,
    privacyDraft,
    privacyValidationError: privacyValidation.ok
      ? null
      : privacyValidation.reason,
    privacyAudit,
    setHostFamilyOverride,
    updateSessionDraft,
    updatePrivacyDraft,
    refresh,
    evaluateSession,
    runPrivacyAudit,
  };
}
