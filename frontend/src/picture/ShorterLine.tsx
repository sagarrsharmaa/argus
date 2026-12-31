import { lineLengths } from "../case/flow";
import type { Case, ShopState } from "../contract";
import { count } from "../format";
import { Marks, placesOf } from "./Marks";
import "./picture.css";

/** How long the line can get now, and how long after the change. Nothing if that is not the offer. */
export function ShorterLine({ found, state }: { found: Case; state: ShopState }) {
  const lengths = lineLengths(found, state);
  if (!lengths) return null;
  const { now, after } = lengths;
  const { unit, places } = placesOf({ queue: now, queue_limit: now });
  return (
    <div className="lengths">
      {[
        { name: "Now", room: now, marks: places },
        { name: "After", room: after, marks: Math.max(1, Math.round(after / unit)) },
      ].map(({ name, room, marks }) => (
        <figure key={name}>
          <figcaption>
            <b>{name}:</b> at most {count(room)} wait
          </figcaption>
          <svg viewBox="0 0 220 88" aria-hidden="true">
            <Marks x={0} y={0} pitch={22} taken={marks} places={places} flat />
          </svg>
        </figure>
      ))}
    </div>
  );
}
