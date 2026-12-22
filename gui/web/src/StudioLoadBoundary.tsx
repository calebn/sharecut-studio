import type { ReactNode } from "react";
import { NOT_LOADED_TITLE } from "./guestLoadFailure";
import {
  type CoverCopy,
  LoadBoundary,
  type LoadFailure,
  ReloadCover,
} from "./LoadBoundary";
import { ErrorScreen } from "./ui";

const GUEST_COPY: Record<LoadFailure, CoverCopy> = {
  chunk: {
    glyph: "cloud-off",
    title: NOT_LOADED_TITLE,
    children:
      "Check your internet connection, then try again. If it keeps happening, tell the person who sent it.",
  },
  error: {
    glyph: "triangle-alert",
    title: "Something went wrong with this page",
    children:
      "Reload the page to try again. If it keeps happening, tell the person who sent the link.",
  },
};

const HOST_COPY: Record<LoadFailure, { message: string; hint: string }> = {
  chunk: {
    message: "ShareCut couldn't open this episode.",
    hint: "Check that ShareCut is still running on this computer.",
  },
  error: {
    message: "Something went wrong in ShareCut.",
    hint: "If it keeps happening, restart ShareCut.",
  },
};

/** The page's last resort: a cover with Reload where a failed load or a crash would leave it blank. */
export function StudioLoadBoundary({
  guest,
  children,
}: {
  guest: boolean;
  children: ReactNode;
}) {
  return (
    <LoadBoundary
      cover={(failure) =>
        guest ? (
          <ReloadCover copy={GUEST_COPY[failure]} />
        ) : (
          <ErrorScreen
            {...HOST_COPY[failure]}
            action={{
              label: "Reload",
              onClick: () => window.location.reload(),
            }}
          />
        )
      }
    >
      {children}
    </LoadBoundary>
  );
}
