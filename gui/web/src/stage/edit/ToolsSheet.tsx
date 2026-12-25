import { useContext } from "react";
import { useShallow } from "zustand/react/shallow";
import { runPointerCommand } from "../../commands/pointer";
import { useViewportClass } from "../../hooks/useViewportClass";
import { canEditMix } from "../../shareMode";
import { useDawStore } from "../../state/dawStore";
import { SystemIcon } from "../../system/SystemIcon";
import { Button } from "../../ui";
import { CompactTrackActions } from "./compactTrackActions";
import { EditActionBar } from "./EditActionBar";
import { EditCorner } from "./EditCorner";
import { EditSurfaceSwitch } from "./PhoneEditSurfaceView";

/**
 * The Edit controls behind the header's Tools button, for a frame too short for
 * their rows: on a phone the Timeline and Script switch, then the corner (zoom,
 * the eye, the Script toggle and, on touch, the range toggle, which a short
 * frame takes off the lanes), Mix and, on a phone, the Action bar the dock
 * would otherwise spend the lanes' height on. The bar ends with Clear
 * selection unless the Script surface is up and its header already clears.
 */
export function ToolsSheet() {
  const { surface, setOpenSheet, mixAllowed, headerClear } = useDawStore(
    useShallow((s) => ({
      surface: s.editSurface,
      setOpenSheet: s.setOpenSheet,
      mixAllowed: canEditMix(s.projectPath, s.guestMode, s.shareCapabilities),
      headerClear: s.scriptHeaderClear,
    })),
  );
  const phone = useViewportClass() === "phone";
  const {
    inTools: trackActions,
    initialMoreRequest,
    onInitialMoreHandled,
  } = useContext(CompactTrackActions);
  return (
    <div className="tools-sheet">
      {phone ? (
        <EditSurfaceSwitch
          surface={surface}
          onSurfaceChange={(next) =>
            runPointerCommand("stage.edit", { surface: next })
          }
        />
      ) : null}
      {phone || trackActions ? (
        <EditActionBar
          form="dock"
          wrap
          root={null}
          moreOnMount={
            trackActions && initialMoreRequest !== null && onInitialMoreHandled
              ? { request: initialMoreRequest, onHandled: onInitialMoreHandled }
              : undefined
          }
          clear={!(surface === "text" && headerClear)}
          onRan={() => setOpenSheet(null)}
          onCleared={() => setOpenSheet(null)}
        />
      ) : null}
      {surface === "lanes" || !phone ? (
        <EditCorner showScript={!phone} />
      ) : null}
      {mixAllowed ? (
        <Button
          tip={{ text: "Mix", drawnOnly: true }}
          onClick={() => setOpenSheet("mix")}
        >
          <SystemIcon name="sliders-vertical" size={20} />
          Mix
        </Button>
      ) : null}
    </div>
  );
}
