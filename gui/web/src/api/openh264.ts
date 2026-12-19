import type {
  OpenH264MutationResponse,
  OpenH264StatusResponse,
  OpenH264ViewPayload,
} from "../types/api.generated";
import { apiFetch, HOST_KEY } from "./http";

export type {
  OpenH264MutationResponse,
  OpenH264StatusResponse,
  OpenH264ViewPayload,
};

const STATUS_PATH = "/api/video/openh264/status";

function isStatus(body: unknown): body is OpenH264StatusResponse {
  if (typeof body !== "object" || body === null) return false;
  const view = (body as { view?: unknown }).view;
  return (
    typeof view === "object" &&
    view !== null &&
    typeof (view as { visible?: unknown }).visible === "boolean"
  );
}

async function readStatus(res: Response): Promise<OpenH264StatusResponse> {
  const body: unknown = await res.json();
  if (!isStatus(body))
    throw new Error("The video encoder status was unreadable.");
  return body;
}

async function mutate(
  action: "enable" | "disable" | "uninstall",
  body?: Record<string, unknown>,
): Promise<OpenH264StatusResponse> {
  const res = await apiFetch(
    HOST_KEY,
    { host: `/api/video/openh264/${action}` },
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body ?? {}),
    },
  );
  const reply = (await res.json()) as Partial<OpenH264MutationResponse>;
  if (!isStatus(reply.status)) {
    throw new Error("The video encoder status was unreadable.");
  }
  return reply.status;
}

/** The Cisco OpenH264 opt-in as the host sees it: what to show and what the switch may do. */
export async function fetchOpenH264Status(
  signal?: AbortSignal,
): Promise<OpenH264StatusResponse> {
  const res = await apiFetch(
    HOST_KEY,
    { host: STATUS_PATH },
    { signal, cache: "no-store" },
  );
  return readStatus(res);
}

/** Turn the encoder on. The host downloads Cisco's binary, and refuses unless the notice was acknowledged. */
export function enableOpenH264(options: {
  acknowledgedCiscoNotice: boolean;
}): Promise<OpenH264StatusResponse> {
  return mutate("enable", {
    acknowledged_cisco_notice: options.acknowledgedCiscoNotice,
  });
}

/** Turn the encoder off and keep the downloaded binary. */
export function disableOpenH264(): Promise<OpenH264StatusResponse> {
  return mutate("disable");
}

/** Turn the encoder off and delete the downloaded binary. */
export function uninstallOpenH264(): Promise<OpenH264StatusResponse> {
  return mutate("uninstall");
}
