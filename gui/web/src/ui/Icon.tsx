import type { ReactElement, SVGProps } from "react";

export type IconName =
  | "play"
  | "pause"
  | "stop"
  | "fit"
  | "menu"
  | "agent"
  | "layers"
  | "close"
  | "listen"
  | "timeline"
  | "text"
  | "more"
  | "maximize"
  | "restore"
  | "fitHeight"
  | "check"
  | "refresh"
  | "search"
  | "seek"
  | "undo"
  | "redo"
  | "zoomIn"
  | "zoomOut"
  | "range"
  | "snap"
  | "warning"
  | "ripple"
  | "flatline"
  | "bookmark"
  | "camera";

type Props = {
  name: IconName;
  /** Accessible name. Without it the icon is decorative (`aria-hidden`). */
  label?: string;
  className?: string;
  size?: number;
} & Omit<SVGProps<SVGSVGElement>, "children" | "ref">;

/** Transport glyphs are filled by convention; the rest of the set is stroked. */
const FILLED = { fill: "currentColor" } as const;

const PATHS: Record<IconName, ReactElement> = {
  camera: (
    <>
      <rect x="2.75" y="5.75" width="10" height="8.5" rx="1.5" />
      <path d="m12.75 9 4.5-2.5v7l-4.5-2.5" />
    </>
  ),
  bookmark: <path d="M6 3.5h8v13l-4-3-4 3Z" />,
  search: (
    <>
      <circle cx="8.5" cy="8.5" r="5" />
      <path d="m12.25 12.25 4.25 4.25" />
    </>
  ),
  play: <path {...FILLED} d="m6.5 4.5 9 5.5-9 5.5Z" />,
  pause: (
    <>
      <rect {...FILLED} x="5.5" y="4.5" width="3" height="11" rx="0.75" />
      <rect {...FILLED} x="11.5" y="4.5" width="3" height="11" rx="0.75" />
    </>
  ),
  stop: <rect {...FILLED} x="5.5" y="5.5" width="9" height="9" rx="1" />,
  fit: (
    <>
      <path d="M4 8V4.5h3.5" />
      <path d="M16 8V4.5h-3.5" />
      <path d="M4 12v3.5h3.5" />
      <path d="M16 12v3.5h-3.5" />
      <rect x="7" y="7" width="6" height="6" rx="0.5" />
    </>
  ),
  menu: (
    <>
      <path d="M4 6.5h12" />
      <path d="M4 10h12" />
      <path d="M4 13.5h12" />
    </>
  ),
  agent: (
    <>
      <rect x="4.5" y="6.5" width="11" height="9" rx="2" />
      <circle cx="8" cy="11" r="0.9" fill="currentColor" stroke="none" />
      <circle cx="12" cy="11" r="0.9" fill="currentColor" stroke="none" />
      <path d="M7.5 14h5" />
      <path d="M10 3.5v3" />
      <path d="M7 5.5h6" />
    </>
  ),
  layers: (
    <>
      <path d="m10 3.5 6.5 3.25L10 10 3.5 6.75Z" />
      <path d="m3.5 10.25 6.5 3.25 6.5-3.25" />
      <path d="m3.5 13.75 6.5 3.25 6.5-3.25" />
    </>
  ),
  close: (
    <>
      <path d="m5.5 5.5 9 9" />
      <path d="m14.5 5.5-9 9" />
    </>
  ),
  listen: (
    <>
      <path d="M4 12.5V10a6 6 0 0 1 12 0v2.5" />
      <rect x="3.5" y="11.5" width="3.5" height="5" rx="1.25" />
      <rect x="13" y="11.5" width="3.5" height="5" rx="1.25" />
    </>
  ),
  timeline: (
    <>
      <path d="M3.5 6.5h8" />
      <path d="M6.5 10h10" />
      <path d="M3.5 13.5h6" />
      <path d="M13 3.5v13" />
    </>
  ),
  text: (
    <>
      <path d="M4 5.5h12" />
      <path d="M4 9h12" />
      <path d="M4 12.5h12" />
      <path d="M4 16h7" />
    </>
  ),
  maximize: (
    <>
      <path d="M11.5 3.5h5v5" />
      <path d="M16.5 3.5 11 9" />
      <path d="M8.5 16.5h-5v-5" />
      <path d="M3.5 16.5 9 11" />
    </>
  ),
  restore: (
    <>
      <path d="M15.5 8.5h-4v-4" />
      <path d="M16.5 3.5 11.5 8.5" />
      <path d="M4.5 11.5h4v4" />
      <path d="M3.5 16.5 8.5 11.5" />
    </>
  ),
  more: (
    <>
      <circle {...FILLED} cx="5" cy="10" r="1.25" stroke="none" />
      <circle {...FILLED} cx="10" cy="10" r="1.25" stroke="none" />
      <circle {...FILLED} cx="15" cy="10" r="1.25" stroke="none" />
    </>
  ),
  fitHeight: (
    <>
      <path d="M3.5 3.5h13" />
      <path d="M3.5 16.5h13" />
      <path d="M10 6v8" />
      <path d="M7.5 8 10 5.5 12.5 8" />
      <path d="M7.5 12 10 14.5 12.5 12" />
    </>
  ),
  check: <path d="m4.5 10.5 3.5 3.5 7.5-8" />,
  refresh: (
    <>
      <path d="M4.5 8.5a5.75 5.75 0 0 1 10.2-2.8" />
      <path d="M15.5 11.5a5.75 5.75 0 0 1-10.2 2.8" />
      <path d="M14.7 3.5v3.2h-3.2" />
      <path d="M5.3 16.5v-3.2h3.2" />
    </>
  ),
  warning: (
    <>
      <path d="m10 3 8 14H2L10 3Z" />
      <path d="M10 8v4" />
      <path d="M10 14h.01" />
    </>
  ),
  // Trim mode Option A (#1135): a wave, sound carrying on past the edit.
  ripple: <path d="M2.5 10c1.5-4 3.5-4 5 0s3.5 4 5 0 3.5-4 5 0" />,
  flatline: (
    <>
      <path d="M2.5 10h4.5" />
      <path d="M13 10h4.5" />
    </>
  ),
  undo: (
    <>
      <path d="M7.5 5 4 8.5 7.5 12" />
      <path d="M4 8.5h7.5a4.5 4.5 0 0 1 0 9H9" />
    </>
  ),
  redo: (
    <>
      <path d="M12.5 5 16 8.5 12.5 12" />
      <path d="M16 8.5H8.5a4.5 4.5 0 0 0 0 9H11" />
    </>
  ),
  zoomIn: (
    <>
      <circle cx="8.5" cy="8.5" r="5" />
      <path d="m12.25 12.25 4.25 4.25" />
      <path d="M6.25 8.5h4.5" />
      <path d="M8.5 6.25v4.5" />
    </>
  ),
  zoomOut: (
    <>
      <circle cx="8.5" cy="8.5" r="5" />
      <path d="m12.25 12.25 4.25 4.25" />
      <path d="M6.25 8.5h4.5" />
    </>
  ),
  snap: (
    <>
      <path d="M5 3.5V10a5 5 0 0 0 10 0V3.5" />
      <path d="M5 7h3.5" />
      <path d="M11.5 7H15" />
    </>
  ),
  range: (
    <rect
      x="3.5"
      y="5.5"
      width="13"
      height="9"
      rx="1"
      strokeDasharray="2.5 2.5"
    />
  ),
  seek: (
    <>
      <path d="M15.5 4v12" />
      <path d="M4 10h8.5" />
      <path d="m9.5 6.5 3.5 3.5-3.5 3.5" />
    </>
  ),
};

/** Compact 16px stroke icons for transport / tool chrome (`currentColor`). */
export function Icon({ name, label, className, size = 16, ...rest }: Props) {
  return (
    <svg
      {...rest}
      className={className ? `ui-icon ${className}` : "ui-icon"}
      width={size}
      height={size}
      viewBox="0 0 20 20"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.75}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden={label ? undefined : true}
      role={label ? "img" : undefined}
      aria-label={label}
    >
      {PATHS[name]}
    </svg>
  );
}
