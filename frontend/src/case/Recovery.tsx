import type { Recovery as Watch, ShopState, SystemInfo } from "../contract";
import { seconds, shareOfTen } from "../format";
import { TenOrders } from "../picture/Parcel";
import { ShopPicture } from "../picture/ShopPicture";
import { comparison, type Comparison, type Storm, type Verdict } from "./live";

const NOT_MEASURED: Partial<Record<Verdict["tone"], string>> = {
  watching: "not yet",
  late: "too late",
  not_recovered: "not in time",
};

/** Below this, "within seconds" is true for both, and nobody needs the numbers. */
const SOON_S = 10;

/** The prediction from the copy against the live shop. The numbers are in the details. */
function kept({ predicted_s, actual_s }: Watch, tone: Verdict["tone"]): string {
  if (predicted_s < SOON_S && actual_s !== null && actual_s < SOON_S) return "After your fix: back within seconds, as predicted.";
  const after = (value: number) => (value < SOON_S ? "within seconds" : `after ${seconds(value)} of shop time`);
  return `Back again, predicted: ${after(predicted_s)}. Measured: ${
    actual_s !== null ? after(actual_s) : (NOT_MEASURED[tone] ?? "not known")
  }.`;
}

interface Props {
  /** Whether a hidden weakness can be looked for on this page. */
  canSearch: boolean;
  recovery: Watch;
  verdict: Verdict;
  state: ShopState;
  system: SystemInfo;
  storms: readonly Storm[];
}

/** What came of the fix: the live shop, or the first storm next to the second one. */
export function Recovery({ recovery, verdict, state, system, storms, canSearch }: Props) {
  const { healthy_for_s, needed_s } = recovery;
  const both = comparison(state, storms);
  const healthy = Math.floor(healthy_for_s);
  return (
    <section className="recovery" aria-label="What came of the fix">
      {both ? (
        <Compare {...both} />
      ) : (
        <ShopPicture state={state} system={system} />
      )}
      {verdict.tone === "watching" && (
        <div
          className="ticks"
          role="progressbar"
          aria-label="Seconds in a row that went well"
          aria-valuemin={0}
          aria-valuemax={needed_s}
          aria-valuenow={healthy}
        >
          {Array.from({ length: needed_s }, (_, i) => (
            <i key={i} className={i < healthy ? "is-lit" : undefined} />
          ))}
        </div>
      )}
      {!both && <p className="proof">{kept(recovery, verdict.tone)}</p>}
      {both?.over && (
        <p className="small">
          That’s the whole story. Try a different problem under More{canSearch && ", or find a hidden weakness"}.
        </p>
      )}
    </section>
  );
}

const failedOf = (share: number) => {
  const failed = 10 - shareOfTen(share).through;
  return failed === 0 ? "Almost no" : `${failed} of 10`;
};

/** Both at their worst moment, so that they can be compared. */
function Compare({ first, now, over }: Comparison) {
  const rows = [
    { name: "First time", share: first, rest: "failed, and it stayed down." },
    {
      name: "Same problems, with your fix",
      share: now,
      rest: over ? "failed at the worst moment, and it came back by itself." : "failed at the worst moment so far.",
    },
  ];
  return (
    <div className="compare">
      {rows.map(({ name, share, rest }) => (
        <section key={name}>
          <h2>{name}</h2>
          <TenOrders through={shareOfTen(share).through} />
          <p>
            <b>{failedOf(share)} orders</b> {rest}
          </p>
        </section>
      ))}
    </div>
  );
}

/** The numbers of the check. */
export function RecoveryDetails({ recovery, state }: { recovery: Watch; state: ShopState }) {
  const { applied_at_s, deadline_s, needed_s, predicted_s, actual_s, healthy_for_s } = recovery;
  const left = Math.ceil(applied_at_s + deadline_s - state.t_s);
  return (
    <section>
      <h2>The check after your fix, in shop time</h2>
      <p>
        Orders had to get through for {needed_s} seconds in a row, within {Math.round(deadline_s)} seconds.{" "}
        {recovery.status === "watching" && left > 0 && `So far it is ${Math.floor(healthy_for_s)}, with ${left} seconds left.`}
      </p>
      <p>
        Predicted on a copy: back after {seconds(predicted_s)}. Measured here:{" "}
        {actual_s === null ? "no time yet" : seconds(actual_s)}.
      </p>
      <p>
        When you break it again, both times are compared at their worst moment. That it would have stayed down without the
        fix was tested on a copy that nobody touched.
      </p>
    </section>
  );
}
