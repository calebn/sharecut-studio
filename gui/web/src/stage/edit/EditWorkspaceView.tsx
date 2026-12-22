import type { CSSProperties, ReactNode, Ref } from "react";

/**
 * Side by side from 1000 px, stacked on a narrower tablet, one surface at a
 * time on a phone (spec-edit, main surface).
 */
export type EditArrangement = "side" | "stacked" | "phone";

export type EditWorkspaceState = "loading" | "ingest" | "arrange";

export interface EditWorkspaceViewProps {
  arrangement: EditArrangement;
  state: EditWorkspaceState;
  guest?: boolean;
  /** T hides the Script pane. */
  scriptHidden: boolean;
  /** Shift+T gives the Script the whole stage. */
  scriptFocus: boolean;
  /** A folded stacked frame cannot hold the Script under the lanes: it is not drawn. */
  scriptNoRoom?: boolean;
  /** The lanes are all whole under their floor: they keep it, and the Script is clipped. */
  lanesFirst?: boolean;
  scriptWidthRem: number;
  /** In and Out, the occurrence choice and the word handles, when the selection sheet does not carry them. */
  rangeFields?: ReactNode;
  actionBar?: ReactNode;
  dockBand?: { block: number; foot: number };
  /** The headers and lanes, or the empty-session drop target. */
  timeline: ReactNode;
  /** Zoom, eye and Script toggle over the lanes. */
  corner: ReactNode;
  divider: ReactNode;
  script: ReactNode;
  /** The whole-episode strip: on a phone inside `phone`, in Script focus above the Script. */
  overview?: ReactNode;
  /** Replaces everything on a phone. */
  phone?: ReactNode;
  /** The Inspector, a card beside the selection or the phone's bottom sheet. */
  sheet?: ReactNode;
  bindings?: {
    root?: Ref<HTMLDivElement>;
    timeline?: Ref<HTMLDivElement>;
    divider?: Ref<HTMLDivElement>;
    script?: Ref<HTMLDivElement>;
    inspector?: Ref<HTMLDivElement>;
  };
}

/** Pure layout of the Edit stage's regions; the adapter owns the store and the focus regions. */
export function EditWorkspaceView({
  arrangement,
  state,
  guest = false,
  scriptHidden,
  scriptFocus,
  scriptNoRoom = false,
  lanesFirst = false,
  scriptWidthRem,
  rangeFields,
  actionBar,
  dockBand,
  timeline,
  corner,
  divider,
  script,
  overview,
  phone,
  sheet,
  bindings,
}: EditWorkspaceViewProps) {
  if (state === "ingest") {
    return (
      <div
        ref={bindings?.root}
        className={`edit-workspace edit-workspace--${arrangement} edit-workspace--ingest`}
        data-arrangement={arrangement}
        data-state={state}
      >
        <div ref={bindings?.timeline} className="edit-timeline-col">
          <div className="edit-timeline-main" data-state={state}>
            {timeline}
          </div>
        </div>
      </div>
    );
  }
  if (arrangement === "phone") {
    return (
      <div
        className="edit-workspace edit-workspace--phone"
        data-arrangement="phone"
        data-state={state}
      >
        {phone}
        {rangeFields}
        <div className="edit-dock">{actionBar}</div>
        {sheet}
      </div>
    );
  }
  const scriptShown = !scriptHidden || scriptFocus;
  return (
    <div
      ref={bindings?.root}
      className={[
        "edit-workspace",
        `edit-workspace--${arrangement}`,
        guest ? "edit-workspace--guest" : "",
        scriptFocus ? "edit-workspace--script-focus" : "",
        scriptShown && !scriptNoRoom ? "" : "edit-workspace--script-hidden",
        lanesFirst ? "edit-workspace--lanes-first" : "",
      ]
        .filter(Boolean)
        .join(" ")}
      data-arrangement={arrangement}
      data-state={state}
      data-bar-form={dockBand === undefined ? undefined : "dock"}
      style={
        {
          "--script-width": `${scriptWidthRem}rem`,
          "--bar-dock-block":
            dockBand === undefined ? undefined : `${dockBand.block}px`,
          "--bar-foot":
            dockBand === undefined ? undefined : `${dockBand.foot}px`,
        } as CSSProperties
      }
    >
      <div
        ref={bindings?.timeline}
        className="edit-timeline-col"
        hidden={scriptFocus}
      >
        {rangeFields}
        <div className="edit-timeline-main" data-state={state}>
          {timeline}
        </div>
        {corner}
      </div>
      {scriptShown && !scriptFocus && arrangement === "side" ? (
        <div ref={bindings?.divider} className="edit-divider-slot">
          {divider}
        </div>
      ) : null}
      {scriptShown ? (
        <div
          ref={bindings?.script}
          className="edit-script"
          hidden={scriptNoRoom}
          tabIndex={-1}
        >
          {scriptFocus ? overview : null}
          {script}
        </div>
      ) : null}
      {actionBar}
      {sheet}
    </div>
  );
}
