import { isShareProjectKey } from "../shareMode";
import { DocumentCommand } from "../types/documentCommands.generated";
import type {
  FeedEdit,
  FieldValue,
  PinAuthor,
  Served,
} from "../types/feedView";
import type {
  GroundedCopyCheckResponse,
  GroundedCopyDecideResponse,
  GroundedCopyList,
} from "../types/groundedCopy";
import { submitDocumentCommand } from "./documentEdits";
import { apiFetch, HOST_KEY } from "./http";

const JSON_HEADERS = { "Content-Type": "application/json" };

/** A share key reaches the listing through the review routes; a project path through the host's. */
function keyOf(projectPath: string): string {
  return isShareProjectKey(projectPath) ? projectPath : HOST_KEY;
}

async function served(res: Response): Promise<Served> {
  return (await res.json()) as Served;
}

function post(body: unknown, signal?: AbortSignal): RequestInit {
  return {
    method: "POST",
    headers: JSON_HEADERS,
    body: JSON.stringify(body),
    signal,
  };
}

export async function loadFeed(
  projectPath: string,
  signal?: AbortSignal,
): Promise<Served> {
  return served(
    await apiFetch(
      keyOf(projectPath),
      {
        host: `/api/feed?path=${encodeURIComponent(projectPath)}`,
        guest: "/feed",
      },
      { signal },
    ),
  );
}

/**
 * Pin or unpin one value. The host edits through the feed route, as `by` when an undo restores
 * another author's value. A guest's episode values are document commands, so they undo like any
 * edit; its show values go through the feed route. A guest command that the queue holds for
 * later has not landed, so the answer is null and the caller keeps its preview.
 *
 * `seen` is the value set by hand when the edit began, or null while it was automatic. The host
 * refuses an episode value with `feed_field_changed` when it is another one by now.
 */
export async function sendFeedEdit(
  projectPath: string,
  edit: FeedEdit,
  by: PinAuthor = "person",
  seen?: FieldValue | null,
): Promise<Served | null> {
  const baseline =
    seen === undefined || !edit.key.startsWith("item.")
      ? {}
      : { expected: { value: seen } };
  if (!isShareProjectKey(projectPath))
    return served(
      await apiFetch(
        HOST_KEY,
        { host: "/api/feed/edit" },
        post({ path: projectPath, edit, by, ...baseline }),
      ),
    );
  if (!edit.key.startsWith("item."))
    return served(
      await apiFetch(projectPath, { guest: "/feed/edit" }, post({ edit })),
    );
  const reply =
    edit.op === "set"
      ? await submitDocumentCommand(projectPath, DocumentCommand.SetFeedField, {
          key: edit.key,
          value: edit.value,
          ...baseline,
        })
      : await submitDocumentCommand(
          projectPath,
          DocumentCommand.ClearFeedField,
          { key: edit.key, ...baseline },
        );
  return reply.queued === true ? null : loadFeed(projectPath);
}

export async function sendFeedWrite(projectPath: string): Promise<Served> {
  return served(
    await apiFetch(
      keyOf(projectPath),
      { host: "/api/feed/write", guest: "/feed/write" },
      post(isShareProjectKey(projectPath) ? {} : { path: projectPath }),
    ),
  );
}

function normalizeGroundedCopyList(raw: unknown): GroundedCopyList {
  if (
    typeof raw !== "object" ||
    raw === null ||
    !Array.isArray((raw as { show_notes?: unknown }).show_notes) ||
    !Array.isArray((raw as { clip_copy?: unknown }).clip_copy)
  ) {
    throw new Error("Unexpected grounded-copy response from server.");
  }
  const obj = raw as Partial<GroundedCopyList>;
  return {
    show_notes: obj.show_notes ?? [],
    clip_copy: obj.clip_copy ?? [],
    link_callouts_detected: Array.isArray(obj.link_callouts_detected)
      ? obj.link_callouts_detected
      : [],
    approved_clips: Array.isArray(obj.approved_clips) ? obj.approved_clips : [],
    notes_pinned: Boolean(obj.notes_pinned),
    intro_pinned: Boolean(obj.intro_pinned),
  };
}

export async function loadGroundedCopy(
  projectPath: string,
  signal?: AbortSignal,
): Promise<GroundedCopyList> {
  const res = await apiFetch(
    HOST_KEY,
    { host: `/api/feed/grounded-copy?path=${encodeURIComponent(projectPath)}` },
    { signal },
  );
  return normalizeGroundedCopyList(await res.json());
}

export async function decideGroundedCopy(
  projectPath: string,
  body: {
    accept_ids?: readonly string[];
    reject_ids?: readonly string[];
    allow_ungrounded?: boolean;
  },
): Promise<GroundedCopyDecideResponse> {
  const res = await apiFetch(
    HOST_KEY,
    { host: "/api/feed/grounded-copy/decide" },
    post({
      path: projectPath,
      accept_ids: body.accept_ids ?? [],
      reject_ids: body.reject_ids ?? [],
      allow_ungrounded: body.allow_ungrounded ?? false,
    }),
  );
  const raw = (await res.json()) as GroundedCopyDecideResponse;
  return {
    ...raw,
    groundedCopy: normalizeGroundedCopyList(raw.groundedCopy),
  };
}

export async function recheckGroundedCopy(
  projectPath: string,
  ids?: readonly string[],
): Promise<GroundedCopyCheckResponse> {
  const res = await apiFetch(
    HOST_KEY,
    { host: "/api/feed/grounded-copy/check" },
    post({
      path: projectPath,
      ...(ids ? { ids } : {}),
    }),
  );
  const raw = (await res.json()) as GroundedCopyCheckResponse;
  return {
    ...raw,
    groundedCopy: normalizeGroundedCopyList(raw.groundedCopy),
  };
}
