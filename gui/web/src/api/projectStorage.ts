import type {
  StorageBucketCheckResponse,
  StorageBucketRemovedResponse,
  StorageBucketResponse,
  StorageBucketSavedResponse,
  StorageJobStartedResponse,
  StorageModeResponse,
  StoragePanelResponse,
} from "../types/api.generated";
import { apiFetch, HOST_KEY } from "./http";

export type { StorageBucketResponse, StoragePanelResponse };

export type BucketInput = {
  name: string;
  endpoint_url: string;
  region: string;
  bucket: string;
  access_key_id: string;
  secret_access_key: string;
  replace?: boolean;
};

async function send<T>(
  url: string,
  method: "POST" | "DELETE",
  body?: unknown,
): Promise<T> {
  const res = await apiFetch(
    HOST_KEY,
    { host: url },
    body === undefined
      ? { method }
      : {
          method,
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
          cache: "no-store",
        },
  );
  return (await res.json()) as T;
}

const bucketPath = (name: string) =>
  `/api/storage/buckets/${encodeURIComponent(name)}`;

export async function fetchProjectStorage(
  projectPath: string,
  signal?: AbortSignal,
): Promise<StoragePanelResponse> {
  const res = await apiFetch(
    HOST_KEY,
    { host: `/api/project/storage?path=${encodeURIComponent(projectPath)}` },
    { signal, cache: "no-store" },
  );
  return (await res.json()) as StoragePanelResponse;
}

export function setProjectStorageMode(
  path: string,
  mode: "local" | "hybrid",
  byoProfile?: string,
): Promise<StorageModeResponse> {
  return send("/api/project/storage/mode", "POST", {
    path,
    mode,
    byo_profile: byoProfile ?? null,
  });
}

export function startStorageCopy(
  path: string,
  verifyOnly: boolean,
): Promise<StorageJobStartedResponse> {
  return send("/api/project/storage/copy", "POST", {
    path,
    verify_only: verifyOnly,
  });
}

export function startStorageFetch(
  path: string,
): Promise<StorageJobStartedResponse> {
  return send("/api/project/storage/fetch", "POST", { path });
}

export function startStorageFree(
  path: string,
): Promise<StorageJobStartedResponse> {
  return send("/api/project/storage/free", "POST", { path });
}

/** The key goes in this one request body: never queue, cache or log it. */
export function saveStorageBucket(
  input: BucketInput,
): Promise<StorageBucketSavedResponse> {
  return send("/api/storage/buckets", "POST", input);
}

/** `path` is the open episode, which may have originals only in this bucket. */
export function removeStorageBucket(
  name: string,
  path: string,
): Promise<StorageBucketRemovedResponse> {
  return send(`${bucketPath(name)}?path=${encodeURIComponent(path)}`, "DELETE");
}

export function checkStorageBucket(
  name: string,
): Promise<StorageBucketCheckResponse> {
  return send(`${bucketPath(name)}/check`, "POST");
}
