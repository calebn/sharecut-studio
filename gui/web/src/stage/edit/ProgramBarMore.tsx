import { useState } from "react";
import { Button, Menu } from "../../ui";
import { CommandMenuItem } from "../../ui/CommandMenuItem";

export function ProgramBarMore({ commandId }: { readonly commandId: string }) {
  const [open, setOpen] = useState(false);
  return (
    <Menu
      open={open}
      onOpenChange={setOpen}
      label="More Program actions"
      trigger={(props) => <Button {...props}>More</Button>}
    >
      <CommandMenuItem commandId={commandId} onSelect={() => setOpen(false)} />
    </Menu>
  );
}
