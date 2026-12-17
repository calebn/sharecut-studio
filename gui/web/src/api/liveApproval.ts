import type {
  GuestLiveApprovalResponse,
  HostLiveApprovalResponse,
  LiveApprovalChangedBand,
} from "../types/api.generated";
import { apiFetch } from "./http";

export type {
  GuestLiveApprovalResponse,
  HostLiveApprovalResponse,
  LiveApprovalChangedBand,
};

export async function getHostLiveApprovals(
  projectPath: string,
  signal?: AbortSignal,
): Promise<HostLiveApprovalResponse> {
  const query = new URLSearchParams({ path: projectPath });
  const res = await apiFetch(
    projectPath,
    { host: `/api/review-approvals?${query.toString()}` },
    { signal },
  );
  return (await res.json()) as HostLiveApprovalResponse;
}

export async function clearHostLiveApprovals(
  projectPath: string,
  shareId?: string,
): Promise<HostLiveApprovalResponse> {
  const query = new URLSearchParams({ path: projectPath });
  if (shareId) query.set("share_id", shareId);
  const res = await apiFetch(
    projectPath,
    { host: `/api/review-approvals?${query.toString()}` },
    { method: "DELETE" },
  );
  return (await res.json()) as HostLiveApprovalResponse;
}

export async function getGuestLiveApproval(
  projectKey: string,
  signal?: AbortSignal,
): Promise<GuestLiveApprovalResponse> {
  const res = await apiFetch(projectKey, { guest: "/approval" }, { signal });
  return (await res.json()) as GuestLiveApprovalResponse;
}

export async function approveGuestLiveReview(
  projectKey: string,
  reviewerName = "",
): Promise<GuestLiveApprovalResponse> {
  const res = await apiFetch(
    projectKey,
    { guest: "/approval" },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ reviewer_name: reviewerName }),
    },
  );
  return (await res.json()) as GuestLiveApprovalResponse;
}

export async function clearGuestLiveApproval(
  projectKey: string,
): Promise<GuestLiveApprovalResponse> {
  const res = await apiFetch(
    projectKey,
    { guest: "/approval" },
    { method: "DELETE" },
  );
  return (await res.json()) as GuestLiveApprovalResponse;
}
