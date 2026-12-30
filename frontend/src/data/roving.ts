import { useState, type FocusEvent, type KeyboardEvent } from "react";

const STEP: Record<string, number> = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 };

/**
 * One Tab stop for a set of controls. Arrow keys, Home and End move inside it.
 * Spread `group` on the container and `item(key)` on each control. Keys are in screen order.
 */
export function useRoving(keys: readonly string[]) {
  const [last, setLast] = useState<string | null>(null);
  const stop = last !== null && keys.includes(last) ? last : keys[0];

  const group = {
    onFocus: (event: FocusEvent) => {
      const key = event.target.closest("[data-rove]")?.getAttribute("data-rove");
      if (key) setLast(key);
    },
    onKeyDown: (event: KeyboardEvent) => {
      if (event.altKey || event.ctrlKey || event.metaKey) return;
      const items = [...event.currentTarget.querySelectorAll<HTMLElement | SVGElement>("[data-rove]")];
      const from = items.findIndex((item) => item === document.activeElement);
      const step = STEP[event.key];
      const to =
        step !== undefined ? from + step : event.key === "Home" ? 0 : event.key === "End" ? items.length - 1 : null;
      if (from < 0 || to === null) return;
      event.preventDefault();
      items[Math.min(Math.max(to, 0), items.length - 1)]?.focus();
    },
  };
  const item = (key: string) => ({ "data-rove": key, tabIndex: key === stop ? 0 : -1 });
  return { group, item };
}
