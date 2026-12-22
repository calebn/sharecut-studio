import type { ReactNode } from "react";
import { LoadBoundary, ReloadCover } from "../LoadBoundary";
import { NETWORK_COVER_COPY, ROOM_ERROR_COVER_COPY } from "./bootCopy";

export function RoomLoadBoundary({ children }: { children: ReactNode }) {
  return (
    <LoadBoundary
      cover={(failure) => (
        <ReloadCover
          copy={
            failure === "chunk" ? NETWORK_COVER_COPY : ROOM_ERROR_COVER_COPY
          }
        />
      )}
    >
      {children}
    </LoadBoundary>
  );
}
