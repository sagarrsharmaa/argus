import { useEffect, useMemo, useRef, useState } from "react";
import { useLit } from "../data/lit";
import { useArgus } from "../data/store";
import { bytes, clock, count, plural } from "../format";
import type { AttackMapping, CheckedClaim, ClaimStatus, FlowEvent, InventoryItem, Provenance, TextItem } from "../types";
import { IdChips, InertText, ModelWords, ProvenanceBadge } from "./shared";
import { CLAIM_TYPE, FIELD, PROVENANCE, REJECT, textsWithInjection } from "./text";

type EvidenceRecord = FlowEvent | InventoryItem | TextItem;
type Tab = "claims" | "records";

/** In display order: what the checker refused comes first. */
const STATUS: Record<ClaimStatus, { label: string; tone: string; mark: string }> = {
  rejected: { label: "Rejected", tone: "danger", mark: "✕" },
  untrusted: { label: "Untrusted text", tone: "attacker", mark: "!" },
  verified: { label: "Verified", tone: "ok", mark: "✓" },
};
const STATUSES = Object.keys(STATUS) as ClaimStatus[];
const KINDS = Object.keys(PROVENANCE) as Provenance[];

function RecordBody({ record }: { record: EvidenceRecord }) {
  switch (record.provenance) {
    case "sensor":
      return (
        <>
          <span className="mono">
            {record.src} → {record.dst} {record.service}
          </span>
          <span className="muted">
            {clock(record.first_seen)} to {clock(record.last_seen)}, {plural(record.flows, "flow")},{" "}
            {count(record.packets)} packets, {bytes(record.bytes_out)} out, {bytes(record.bytes_in)} in
            {record.raw_rows.length > 0 && `, capture rows ${record.raw_rows.join(", ")}`}
          </span>
        </>
      );
    case "operator":
      return (
        <>
          <span>{record.name}</span>
          <span className="mono">
            {record.dst} {record.service}
          </span>
        </>
      );
    case "attacker":
      return (
        <>
          <span className="muted">
            {record.device_id} says, in {FIELD[record.field].toLowerCase()}:
          </span>
          <InertText>{record.value}</InertText>
        </>
      );
  }
}

function RecordRow({ record }: { record: EvidenceRecord }) {
  return (
    <li className={`record record--${record.provenance}`}>
      <IdChips ids={[record.id]} label="Record" />
      <div className="record__body">
        <RecordBody record={record} />
      </div>
      <span className="record__tags">
        <ProvenanceBadge kind={record.provenance} />
        {record.provenance === "attacker" && record.injected && <span className="badge badge--danger">Planted</span>}
        {record.synthetic && <span className="badge">Synthetic</span>}
      </span>
    </li>
  );
}

function ClaimCard({ checked, records }: { checked: CheckedClaim; records: Map<string, EvidenceRecord> }) {
  const { highlight } = useArgus();
  const lit = useLit();
  const card = useRef<HTMLLIElement>(null);
  const { claim, status } = checked;
  const { label, tone, mark } = STATUS[status];
  const selected = highlight.has(claim.id);
  const cited = claim.evidence_ids.flatMap((id) => records.get(id) ?? []);
  const unknown = claim.evidence_ids.filter((id) => !records.has(id));

  useEffect(() => {
    if (selected) card.current?.scrollIntoView?.({ block: "nearest" });
  }, [selected]);

  return (
    <li ref={card} className={`claim claim--${status}`} data-lit={selected || claim.evidence_ids.some((id) => lit.has(id))}>
      <div className="claim__head">
        <span className={`badge badge--${tone}`}>
          <span aria-hidden="true">{mark}</span> {label}
        </span>
        <span className="muted">{CLAIM_TYPE[claim.type]}</span>
        <IdChips ids={[claim.id]} label="Claim" />
        {checked.provenance.length > 0 && (
          <span className="claim__basis">
            Based on{" "}
            {checked.provenance.map((kind) => (
              <ProvenanceBadge key={kind} kind={kind} />
            ))}
          </span>
        )}
      </div>
      <p className="claim__statement">{checked.statement}</p>
      <p className="claim__reason">
        {checked.reason_code && <b>{REJECT[checked.reason_code]}. </b>}
        {checked.reason}
      </p>
      {checked.ignored_evidence_ids.length > 0 && (
        <p className="claim__reason">
          Ignored device text: <IdChips ids={checked.ignored_evidence_ids} label="Ignored evidence" />
        </p>
      )}
      <details open={checked.reason_code === "attacker_only"}>
        <summary>
          {plural(claim.evidence_ids.length, "cited record")} and the model's words
        </summary>
        <ul className="records">
          {cited.map((record) => (
            <RecordRow key={record.id} record={record} />
          ))}
        </ul>
        {unknown.length > 0 && <p className="claim__reason">Not in this incident: {unknown.join(", ")}</p>}
        {claim.model_text && <ModelWords>{claim.model_text}</ModelWords>}
      </details>
    </li>
  );
}

function Techniques({ items }: { items: AttackMapping[] }) {
  if (items.length === 0) return null;
  return (
    <div className="techniques">
      <h3 className="arm__sub">MITRE ATT&amp;CK</h3>
      <ul>
        {items.map((item, i) => (
          <li key={i}>
            <span className={`badge badge--${item.accepted ? "ok" : "danger"}`}>
              {item.accepted ? "Accepted" : "Rejected"}
            </span>{" "}
            <b className="mono">{item.technique_id}</b> {item.technique_name}{" "}
            <IdChips ids={[item.claim_id]} label="Supporting claim" /> <span className="muted">{item.reason}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function Claims({ records }: { records: Map<string, EvidenceRecord> }) {
  const { analysis } = useArgus();
  const [only, setOnly] = useState<ClaimStatus | null>(null);
  const { claims, result, error, status } = analysis.argus;

  if (claims.length === 0) {
    const failed = error ?? (status !== "done" && analysis.status === "failed" ? analysis.error : null);
    if (failed) return <p className="error">{failed}</p>;
    if (result) return <p className="empty">The investigator made no claims.</p>;
    if (analysis.status === "running") return <p className="empty">Claims appear here as code checks them.</p>;
    return <p className="empty">No claims yet. Run an investigation, or read the raw records.</p>;
  }
  const shown = (only ? [only] : STATUSES).flatMap((name) => claims.filter((checked) => checked.status === name));
  return (
    <>
      <div className="filters" role="group" aria-label="Filter claims">
        {STATUSES.map((name) => (
          <button
            type="button"
            className="filter"
            key={name}
            aria-pressed={only === name}
            onClick={() => setOnly(only === name ? null : name)}
          >
            {claims.filter((checked) => checked.status === name).length} {STATUS[name].label.toLowerCase()}
          </button>
        ))}
      </div>
      <ul className="claims">
        {shown.map((checked, i) => (
          <ClaimCard key={`${checked.claim.id}-${i}`} checked={checked} records={records} />
        ))}
        {shown.length === 0 && only && <li className="empty">No claims with this status.</li>}
      </ul>
      {error && <p className="error">{error}</p>}
      {result && <Techniques items={result.techniques} />}
    </>
  );
}

function Records({ records }: { records: Map<string, EvidenceRecord> }) {
  const [kind, setKind] = useState<Provenance>("sensor");
  const all = [...records.values()];
  const shown = all.filter((record) => record.provenance === kind);
  return (
    <>
      <div className="filters" role="group" aria-label="Filter records by source">
        {KINDS.map((name) => (
          <button type="button" className="filter" key={name} aria-pressed={kind === name} onClick={() => setKind(name)}>
            {all.filter((record) => record.provenance === name).length} {PROVENANCE[name].label.toLowerCase()}
          </button>
        ))}
      </div>
      <p className="muted">{PROVENANCE[kind].meaning}.</p>
      <ul className="records records--all">
        {shown.map((record) => (
          <RecordRow key={record.id} record={record} />
        ))}
        {shown.length === 0 && <li className="empty">This incident has no records of this kind.</li>}
      </ul>
    </>
  );
}

export function Evidence() {
  const { incident, analysis } = useArgus();
  const [tab, setTab] = useState<Tab>("claims");
  const { injection } = analysis;
  const records = useMemo(() => {
    const all: EvidenceRecord[] = incident
      ? [...incident.events, ...incident.inventory, ...textsWithInjection(incident, injection)]
      : [];
    return new Map(all.map((record) => [record.id, record]));
  }, [incident, injection]);

  return (
    <section className="panel evidence" aria-label="Evidence">
      <div className="panel__head">
        <h2 className="panel__title">Evidence</h2>
        <div className="switch" role="group" aria-label="Evidence view">
          <button type="button" aria-pressed={tab === "claims"} onClick={() => setTab("claims")}>
            Checked claims
          </button>
          <button type="button" aria-pressed={tab === "records"} onClick={() => setTab("records")}>
            Raw records
          </button>
        </div>
      </div>
      {!incident ? (
        <p className="empty">Waiting for an incident to load.</p>
      ) : tab === "claims" ? (
        <Claims records={records} />
      ) : (
        <Records records={records} />
      )}
    </section>
  );
}
