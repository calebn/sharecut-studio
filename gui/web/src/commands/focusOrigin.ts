let lastInput: "pointer" | "keyboard" = "pointer";
let keyboardFocus: EventTarget | null = null;
let installed = false;

export function installFocusOrigin(): void {
  if (installed || typeof document === "undefined") {
    return;
  }
  installed = true;
  window.addEventListener(
    "pointerdown",
    () => {
      lastInput = "pointer";
      keyboardFocus = null;
    },
    true,
  );
  window.addEventListener(
    "keydown",
    () => {
      lastInput = "keyboard";
    },
    true,
  );
  window.addEventListener(
    "focusin",
    (event) => {
      keyboardFocus = lastInput === "keyboard" ? event.target : null;
    },
    true,
  );
  window.addEventListener(
    "focusout",
    (event) => {
      if (event.target === keyboardFocus) {
        keyboardFocus = null;
      }
    },
    true,
  );
}

export function keyboardFocusedElement(): Element | null {
  const active = document.activeElement;
  return active && active === keyboardFocus ? active : null;
}

installFocusOrigin();
