import { Component, type ReactNode } from "react";
import { useDocumentTitle } from "./hooks/useDocumentTitle";
import { GuestCovers } from "./record/GuestCovers";
import type { SystemIconName } from "./system/icons";
import { isChunkLoadError } from "./utils/isChunkLoadError";

export type LoadFailure = "chunk" | "error";

export type CoverCopy = {
  glyph: SystemIconName;
  title: string;
  children: string;
};

type Props = {
  /** What to show instead of the children once they throw. */
  cover: (failure: LoadFailure) => ReactNode;
  children: ReactNode;
};
type State = { failure: LoadFailure | null };

/** Catches a lazy screen whose code did not load, and any error thrown while rendering. */
export class LoadBoundary extends Component<Props, State> {
  state: State = { failure: null };

  static getDerivedStateFromError(error: unknown): State {
    return { failure: isChunkLoadError(error) ? "chunk" : "error" };
  }

  render() {
    const { failure } = this.state;
    return failure ? this.props.cover(failure) : this.props.children;
  }
}

/** A guest's full-page cover for a failed load; only a reload fetches the code again. */
export function ReloadCover({ copy }: { copy: CoverCopy }) {
  useDocumentTitle(`${copy.title} | ShareCut Studio`);
  return (
    <GuestCovers
      cover={{
        size: "page",
        ...copy,
        primary: { label: "Reload", onClick: () => window.location.reload() },
      }}
    />
  );
}
