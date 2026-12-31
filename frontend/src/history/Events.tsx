import type { ShopEvent } from "../contract";
import { clock } from "../format";

/** What happened, newest first. */
export function Events({ events }: { events: ShopEvent[] }) {
  return (
    <section className="events" aria-labelledby="events-title">
      <h2 id="events-title">What happened</h2>
      {events.length === 0 ? (
        <p>Nothing yet. Break something to see what follows.</p>
      ) : (
        <ol tabIndex={0} aria-labelledby="events-title">
          {events.toReversed().map((event) => (
            <li key={event.id}>
              <time>{clock(event.t_s)}</time>
              <span>{event.text}</span>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}
