import { useEffect, useRef, useState } from "react";
import type { Message, StepId } from "../case/flow";
import type { ShopState } from "../contract";
import type { Connection } from "../data/useShop";
import { clock } from "../format";

/** Shortest time between two spoken updates, so that a screen reader can finish. */
export const ANNOUNCE_MS = 6000;

/** The text to read out: a new sentence, but not the same sentence with other numbers. */
export function useAnnouncement(text: string): string {
  const [said, setSaid] = useState(text);
  const saidAt = useRef(0);
  const shape = (words: string) => words.replace(/[\d.,]+/g, "#");
  useEffect(() => {
    if (shape(text) === shape(said)) return;
    const wait = Math.max(0, saidAt.current + ANNOUNCE_MS - Date.now());
    const timer = setTimeout(() => {
      saidAt.current = Date.now();
      setSaid(text);
    }, wait);
    return () => clearTimeout(timer);
  }, [text, said]);
  return said;
}

/** What the page says while there is no live picture. Null when there is one. */
export function withoutPicture(state: ShopState | null, connection: Connection): Message | null {
  if (connection === "lost") {
    return state
      ? {
          title: "The live picture stopped.",
          text: `This is the shop as it was at ${clock(state.t_s)}. Trying to reconnect.`,
        }
      : {
          title: "The simulated shop is not running.",
          text: "Start the BLACKBOX server on this computer. This page keeps trying and connects by itself.",
        };
  }
  return state ? null : { title: "Connecting to the simulated shop.", text: "" };
}

/** After a press the title of the new step gets the focus, or only when the pressed button is gone. */
export type TakeFocus = "always" | "if lost" | null;

interface Props {
  message: Message;
  step: StepId;
  takeFocus: React.RefObject<TakeFocus>;
}

/** The one title and the one sentence of a step. */
export function Headline({ message: { title, text, button }, step, takeFocus }: Props) {
  const heading = useRef<HTMLHeadingElement>(null);
  const announced = useAnnouncement(`${title} ${text}`.trim());
  // Every step begins at its top, also on a phone where the last one was scrolled.
  useEffect(() => {
    document.documentElement.scrollTop = 0;
  }, [step]);
  useEffect(() => {
    // Someone who has moved on in the meantime stays where they are.
    const lost = document.activeElement === document.body;
    if (takeFocus.current === "always" || (takeFocus.current && lost)) heading.current?.focus();
    takeFocus.current = null;
    // The button can go away while the title stays, as when a paused shop goes on.
  }, [title, step, button?.label, takeFocus]);
  return (
    <div className="say">
      <h1 ref={heading} tabIndex={-1}>
        {title}
      </h1>
      {text && <p>{text}</p>}
      <p className="sr-only" role="status">
        {announced}
      </p>
    </div>
  );
}
