/**
 * The one-time Role chip hint a guest sees on a shared link (#2298): what the
 * link's role allows, until it is dismissed in that browser. Kept per browser
 * and role, like the other `sharecut.*` conveniences, so a Commenter who is
 * later given an Editor link sees the new sentence once. A Commenter on a link
 * that plays a published copy has its own sentence and its own memory.
 */

import type { ReviewRole } from "../types/roles.generated";
import { readLocal, writeLocal } from "./storage";

export type RoleHintRole = ReviewRole;

export type RoleHint = RoleHintRole | "publishedCommenter";

export const ROLE_HINT_TEXT: Record<RoleHint, string> = {
  viewer: "You can listen along. The host decides.",
  commenter: "You can comment and suggest cuts. The host decides.",
  editor: "Edit and comment. The host publishes.",
  publishedCommenter:
    "You can comment on this published copy. The host decides.",
};

export function roleHintOf(
  role: RoleHintRole,
  frozenReview: boolean,
): RoleHint {
  return role === "commenter" && frozenReview ? "publishedCommenter" : role;
}

const key = (role: RoleHint) => `sharecut.roleHintSeen.${role}`;

export function roleHintSeen(role: RoleHint): boolean {
  return readLocal(key(role)) === "1";
}

export function markRoleHintSeen(role: RoleHint): boolean {
  return writeLocal(key(role), "1");
}
