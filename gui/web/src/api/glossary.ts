import type {
  GlossaryAddResponse,
  GlossaryListResponse,
  GlossaryRemoveResponse,
  GlossarySuggestionResponse,
} from "../types/api.generated";
import { apiFetch, isHostProjectKey } from "./http";

function requireHost(projectPath: string): void {
  if (!isHostProjectKey(projectPath))
    throw new Error("The word list is only available to the host.");
}

async function postPair<T>(
  route: string,
  projectPath: string,
  heard: string,
  corrected: string,
  signal?: AbortSignal,
): Promise<T> {
  requireHost(projectPath);
  const response = await apiFetch(
    projectPath,
    { host: route },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: projectPath, heard, corrected }),
      signal,
    },
  );
  return response.json() as Promise<T>;
}

export function suggestGlossaryEntry(
  projectPath: string,
  heard: string,
  corrected: string,
  signal?: AbortSignal,
): Promise<GlossarySuggestionResponse> {
  return postPair(
    "/api/transcript/glossary/suggest",
    projectPath,
    heard,
    corrected,
    signal,
  );
}

export function addGlossaryEntry(
  projectPath: string,
  heard: string,
  corrected: string,
): Promise<GlossaryAddResponse> {
  return postPair("/api/transcript/glossary", projectPath, heard, corrected);
}

export async function removeGlossaryEntry(
  projectPath: string,
  entryId: string,
): Promise<GlossaryRemoveResponse> {
  requireHost(projectPath);
  const response = await apiFetch(
    projectPath,
    {
      host: `/api/transcript/glossary/${encodeURIComponent(entryId)}?path=${encodeURIComponent(projectPath)}`,
    },
    { method: "DELETE" },
  );
  return response.json() as Promise<GlossaryRemoveResponse>;
}

export async function listGlossaryEntries(
  projectPath: string,
  signal?: AbortSignal,
): Promise<GlossaryListResponse> {
  requireHost(projectPath);
  const response = await apiFetch(
    projectPath,
    {
      host: `/api/transcript/glossary?path=${encodeURIComponent(projectPath)}`,
    },
    { signal },
  );
  return response.json() as Promise<GlossaryListResponse>;
}
