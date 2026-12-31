import { isCalm, isSearching, lastSearch, searchNote } from "../case/weakness";
import type { ShopState } from "../contract";
import type { Api } from "../data/api";
import type { Action } from "../data/useAction";
import { count } from "../format";

interface Props {
  api: Api;
  action: Action;
  state: ShopState;
  live: boolean;
}

/**
 * The second, quieter choice: look for small problems that take the shop down together. What it finds
 * is told by the title of the page, and the main button runs it.
 */
export function Discover({ api, action, state, live }: Props) {
  const { discovery } = state;
  const searching = isSearching(discovery);
  if (!api.canDiscover || discovery === undefined || (!searching && !isCalm(state))) return null;
  const asked = lastSearch(state);
  const again = asked && !asked.result?.ran;
  return (
    <div className="discover">
      {discovery && searching && (
        <div className="discover__now">
          {/* While the shop is well, the title of the page already says it. */}
          {!isCalm(state) && <p>{discovery.text}</p>}
          {/* Without a value it shows that something goes on, but not how much is left. */}
          <progress
            aria-label="Tests on copies of the shop"
            max={discovery.total ?? undefined}
            value={discovery.status === "searching" && discovery.total ? discovery.tested : undefined}
          />
        </div>
      )}
      <p role="status">{searchNote(state)}</p>
      {/* One button that is not switched off while it works, so that the keyboard stays on it. */}
      <button
        type="button"
        className="link"
        disabled={!live}
        onClick={() => void action.run("discover", () => api.discover(searching ? "stop" : "start"))}
      >
        {searching ? "Stop" : again ? "Search again" : "Find a hidden weakness"}
      </button>
    </div>
  );
}

/** How the last search was done, and what speaks for its result. */
export function DiscoverDetails({ state }: { state: ShopState }) {
  const search = lastSearch(state);
  if (!search || (search.status !== "found" && search.status !== "none")) return null;
  const { result } = search;
  const all = search.total === null || search.tested >= search.total;
  return (
    <section>
      <h2>How the weakness was searched</h2>
      <p>
        Combinations of up to three small problems from a fixed list were tried on copies of the shop:{" "}
        {all ? `all ${count(search.tested)}` : `${count(search.tested)} of ${count(search.total!)}`} tests.
      </p>
      <p>
        A problem counts as harmless if under 1% of orders fail, the wait stays under twice the usual one, and the shop
        comes back.
        {result &&
          ` Each of these was harmless alone, also at 1.5 times its strength.${
            result.parts.length > 2 ? " So was each pair of them." : ""
          }`}
      </p>
      {search.left_out && search.problems ? (
        <p>
          {search.left_out} of the {search.problems} problems on the list {search.left_out === 1 ? "was" : "were"} not
          combined, because each does harm alone when it is a bit stronger.
        </p>
      ) : null}
      {result && (
        <>
          <ul className="discover__parts">
            {result.parts.map((part) => (
              <li key={part}>{part}</li>
            ))}
          </ul>
          <p>{result.text}</p>
          <p>
            With slightly changed settings it stayed down in {result.variations_down} of {result.variations} tests.
            {result.still_down_at < 1 && ` ${Math.round(result.still_down_at * 100)}% of the strength is enough.`}{" "}
            {result.checked === "confirmed"
              ? "A second simulation came to the same result."
              : "The second simulation does not know these problems, so it could not check them."}
          </p>
          {result.others > 0 && (
            <p>
              {count(result.others)} other {result.others === 1 ? "combination" : "combinations"} also kept the shop down.
              Many of them are close relatives of each other.
            </p>
          )}
        </>
      )}
      {search.also_known && <p>The three problems of “Break it” were found again too.</p>}
    </section>
  );
}
