import { useLit } from "../data/lit";
import { useArgus } from "../data/store";
import type { ArmResult, Provenance, Verdict } from "../types";
import { PROVENANCE, revealHidden, VERDICT } from "./text";
import "./panels.css";

export function VerdictBadge({ verdict }: { verdict: Verdict }) {
  const { label, tone } = VERDICT[verdict];
  return <strong className={`verdict verdict--${tone}`}>{label}</strong>;
}

export function ProvenanceBadge({ kind }: { kind: Provenance }) {
  const { label, meaning } = PROVENANCE[kind];
  return (
    <span className={`badge badge--${kind}`} title={meaning}>
      {label}
    </span>
  );
}

/** Untrusted text: a plain text node, isolated so it cannot reorder what surrounds it. */
export function InertText({ children }: { children: string }) {
  return <bdi className="inert mono">{revealHidden(children)}</bdi>;
}

export function ModelWords({ children }: { children: string }) {
  return (
    <blockquote className="model-words">
      <span className="model-words__label">Model's own words, not checked</span>
      <InertText>{children}</InertText>
    </blockquote>
  );
}

/** Clicking lights the item up everywhere on the screen. */
export function IdChips({ ids, label }: { ids: readonly string[]; label: string }) {
  const { highlight, setHighlight } = useArgus();
  const lit = useLit();
  if (ids.length === 0) return null;
  return (
    <span className="chips" role="group" aria-label={label}>
      {[...new Set(ids)].map((id) => (
        <button
          type="button"
          key={id}
          className={lit.has(id) ? "idchip is-highlighted" : "idchip"}
          aria-pressed={highlight.has(id)}
          onClick={() => setHighlight(highlight.has(id) ? [] : [id])}
        >
          {id}
        </button>
      ))}
    </span>
  );
}

export function RunBadges({ result }: { result: ArmResult }) {
  const { recorded } = useArgus();
  return (
    <>
      {recorded && <span className="badge badge--review">Recorded</span>}
      {!result.provider.ai && <span className="badge badge--review">NO AI</span>}
      {result.from_cache && !recorded && (
        <span className="badge" title="Every model reply came from the saved cache, not a live call">
          Cached replies
        </span>
      )}
    </>
  );
}
