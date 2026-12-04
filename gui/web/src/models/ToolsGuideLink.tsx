import { TOOLS_GUIDE_LABEL } from "./unsupported";

/** Setup guide link rendered beneath the audio-tools StatusRow on Home and Models. */
export function ToolsGuideLink({ url }: { url: string | null }) {
  if (!url) return null;
  return (
    <p className="sys-setup-line">
      <a className="sys-text-btn" href={url} target="_blank" rel="noreferrer">
        {TOOLS_GUIDE_LABEL}
      </a>
    </p>
  );
}
