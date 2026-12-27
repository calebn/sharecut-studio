import type { ReactNode } from "react";

/** The Comments bar, beside a stage row when the room has one to share its row with. */
export function RoomFoot({
  footer,
  children,
}: {
  footer?: ReactNode;
  children: ReactNode;
}) {
  return footer ? (
    <div className="sys-room-view-foot">
      {children}
      {footer}
    </div>
  ) : (
    children
  );
}
