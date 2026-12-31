import { useMemo, useState } from "react";
import type { Case, CausalNode, Evidence } from "../contract";
import { clock } from "../format";
import { useMedia } from "../useMedia";
import { arrow, graphLayout, halfLoop } from "./graphLayout";

/** What was measured for a node. A log line is a claim, so it is not here. */
export function measurements(found: Case, node: CausalNode): Evidence[] {
  const cited = (role: "trigger" | "sustaining") =>
    found.hypotheses
      .filter((hypothesis) => hypothesis.role === role && hypothesis.target === node.target)
      .flatMap((hypothesis) => hypothesis.evidence_ids);
  const trusted = found.evidence.filter((item) => item.trusted);
  const here = trusted.filter((item) => item.target === node.target);
  if (node.kind === "trigger" || node.kind === "loop") {
    const ids = cited(node.kind === "trigger" ? "trigger" : "sustaining");
    const own = trusted.filter((item) => ids.includes(item.id));
    return own.length > 0 ? own : here;
  }
  if (node.kind === "users") return here.filter((item) => !cited("trigger").includes(item.id));
  return here;
}

/** `focused` are the services that the voice talks about. */
export function CauseGraph({ found, focused }: { found: Case; focused: readonly string[] }) {
  const [picked, setPicked] = useState<string | null>(null);
  const tall = !useMedia("(min-width: 700px)");
  const layout = useMemo(() => graphLayout(found.nodes, found.edges, tall), [found.nodes, found.edges, tall]);
  const node = found.nodes.find((item) => item.id === picked);
  const labelOf = (id: string) => found.nodes.find((item) => item.id === id)?.label ?? id;
  const measured = node ? measurements(found, node) : [];

  return (
    <div className="chain">
      <h3>How it happened</h3>
      <svg className="chain__svg" viewBox={`-3 -3 ${layout.width + 6} ${layout.height + 6}`} role="group" aria-label="Chain of events">
        <defs>
          {["", "-loop"].map((kind) => (
            <marker key={kind} id={`tip${kind}`} viewBox="0 0 10 10" refX="8" refY="5" markerWidth="11" markerHeight="11" markerUnits="userSpaceOnUse" orient="auto">
              <path className={`chain__tip${kind}`} d="M0 0 10 5 0 10z" />
            </marker>
          ))}
        </defs>
        <g aria-hidden="true">
          {found.edges.map((edge) => {
            const from = layout.boxes[edge.source];
            const to = layout.boxes[edge.target];
            if (!from || !to) return null;
            return (
              <path
                key={`${edge.source} ${edge.target}`}
                className={`chain__edge${edge.loop ? " chain__edge--loop" : ""}${edge.proven ? "" : " chain__edge--order"}`}
                d={(edge.loop ? halfLoop : arrow)(from, to, layout.tall)}
                markerEnd={`url(#tip${edge.loop ? "-loop" : ""})`}
              />
            );
          })}
        </g>
        {found.nodes.map((item) => (
          <foreignObject key={item.id} {...layout.boxes[item.id]} className="holder">
            <button
              type="button"
              className={`event event--${item.kind}${item.id === picked || focused.includes(item.target) ? " is-picked" : ""}`}
              aria-pressed={item.id === picked}
              onFocus={() => setPicked(item.id)}
              onClick={() => setPicked(item.id)}
            >
              <b>{item.label}</b>
              {item.onset_s !== null && <span>from {clock(item.onset_s)}</span>}
            </button>
          </foreignObject>
        ))}
      </svg>
      <ul className="sr-only" aria-label="Links in the chain">
        {found.edges.map((edge) => (
          <li key={`${edge.source} ${edge.target}`}>
            {labelOf(edge.source)} to {labelOf(edge.target)}: {edge.text}. {edge.proven ? "Proved by an experiment" : "Only the order in time"}.
          </li>
        ))}
      </ul>
      <p className="legend" aria-hidden="true">
        <span>
          <i className="rule" /> Proved by an experiment
        </span>
        <span>
          <i className="rule rule--order" /> Only the order in time
        </span>
        <span>
          <i className="rule rule--loop" /> Feeds itself
        </span>
      </p>
      <div className="chain__detail" role="status">
        {node ? (
          <>
            <b>{node.label}, measured:</b>{" "}
            {measured.length > 0 ? measured.map((item) => item.text).join(" ") : "no single number. See the links next to it."}{" "}
            {found.edges
              .filter((edge) => edge.target === node.id)
              .map((edge) => `${edge.text.charAt(0).toUpperCase()}${edge.text.slice(1)}.`)
              .join(" ")}
          </>
        ) : (
          <>
            {found.explanation && found.explanation !== found.summary && (
              <>
                <b>Built from the test results{found.explanation_by === "ai" && ", and the AI chose which ones to show"}.</b>{" "}
                {found.explanation}{" "}
              </>
            )}
            Pick a box to see the measurement behind it.
          </>
        )}
      </div>
    </div>
  );
}
