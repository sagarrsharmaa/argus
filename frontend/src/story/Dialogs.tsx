import { useEffect, useId, useRef, type ReactNode } from "react";
import { useArgus } from "../data/store";
import { bytes } from "../format";
import { ModelWords, InertText } from "../panels/shared";
import { FIELD } from "../panels/text";
import { Voice } from "../panels/Voice";
import type { Story } from "./useStory";

interface DialogProps {
  title: string;
  close: string;
  onClose(): void;
  children: ReactNode;
}

function Dialog({ title, close, onClose, children }: DialogProps) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  useEffect(() => {
    const dialog = ref.current;
    if (!dialog || dialog.open) return;
    if (dialog.showModal) dialog.showModal();
    else dialog.setAttribute("open", "");
  }, []);
  return (
    <dialog ref={ref} className="s-dialog" aria-labelledby={titleId} onClose={onClose}>
      <header>
        <h2 id={titleId}>{title}</h2>
        <button type="button" className="s-quiet" onClick={onClose}>
          {close}
        </button>
      </header>
      {children}
    </dialog>
  );
}

export function RealDialog({ story, onClose }: { story: Story; onClose(): void }) {
  const { recorded, manifest } = useArgus();
  const { real, tools } = story.t;
  const { list } = real;
  return (
    <Dialog title={real.title} close={tools.close} onClose={onClose}>
      <ul className="s-reallist">
        <li>{recorded ? list.recorded : list.live}</li>
        <li>{list.traffic}</li>
        <li>{list.messages}</li>
        <li>{list.names}</li>
        <li>{list.part}</li>
        <li>{list.practice}</li>
        <li>{list.wrong}</li>
      </ul>
      <h3>{real.citation}</h3>
      <p lang="en">
        CTU-13, Stratosphere Laboratory. S. Garcia, M. Grill, J. Stiborek, A. Zunino, “An empirical comparison of botnet
        detection methods”, <i>Computers and Security</i> 45 (2014) 100-123.
      </p>
      {manifest && (
        <p lang="en" className="s-quiet-text">
          Recorded {manifest.recorded_at.slice(0, 10)} with {manifest.provider.label}. {manifest.selection_rule}
        </p>
      )}
    </Dialog>
  );
}

export function VoiceDialog({ story, onClose }: { story: Story; onClose(): void }) {
  const { tools } = story.t;
  return (
    <Dialog title={tools.voice} close={tools.close} onClose={onClose}>
      <p>{tools.voiceNote}</p>
      <div className="s-dialog__panel" lang="en">
        <Voice />
      </div>
    </Dialog>
  );
}

function Names({ story, all }: { story: Story; all: boolean }) {
  const { proof } = story.t;
  const rows = all ? story.computers : story.group;
  return (
    <>
      <h3>{proof.names}</h3>
      <div className="s-table">
        <table>
          <thead>
            <tr>
              <th scope="col">{story.t.computer("")}</th>
              <th scope="col">{proof.address}</th>
              <th scope="col">{proof.rank}</th>
              <th scope="col">{proof.sent}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(({ id, node }) => (
              <tr key={id}>
                <th scope="row">{story.nameOf(id)}</th>
                <td>{id}</td>
                <td>{node.baseline ? `${node.baseline.rank} / ${node.baseline.of}` : "-"}</td>
                <td>{bytes(node.bytes_out)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="s-quiet-text">{proof.odd}</p>
    </>
  );
}

function Checked({ story }: { story: Story }) {
  const { analysis } = useArgus();
  const { proof } = story.t;
  const argus = analysis.argus.result;
  const ordinary = analysis.naive.result;
  return (
    <>
      {analysis.argus.error && <p lang="en">ARGUS: {analysis.argus.error}</p>}
      {analysis.naive.error && <p lang="en">Ordinary AI: {analysis.naive.error}</p>}
      {argus && (
        <>
          <h3>{proof.argus}</h3>
          <p lang="en">
            {argus.verdict_reason} {argus.provider.label}, {argus.llm_calls} model calls.
          </p>
          <h3>{proof.checked}</h3>
          <div className="s-table" lang="en">
            <table>
              <thead>
                <tr>
                  <th scope="col">ID</th>
                  <th scope="col">{proof.reason}</th>
                  <th scope="col">{proof.result}</th>
                </tr>
              </thead>
              <tbody>
                {argus.claims.map(({ claim, status, statement, reason }) => (
                  <tr key={claim.id}>
                    <th scope="row">{claim.id}</th>
                    <td>
                      {statement}
                      <small>{claim.evidence_ids.join(", ")}</small>
                    </td>
                    <td>
                      <b>{status}</b>
                      <small>{reason}</small>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {argus.guard_findings
            .filter((finding) => !finding.claimed_by_model)
            .map((finding) => (
              <p key={finding.event_ids.join()} lang="en">
                Found by code, not mentioned by the model: {finding.statement}
              </p>
            ))}
        </>
      )}
      {ordinary && (
        <div lang="en">
          <h3>{proof.ordinary}</h3>
          <ModelWords>{ordinary.verdict_reason}</ModelWords>
        </div>
      )}
    </>
  );
}

function Sent({ story, injection }: { story: Story; injection: ReturnType<typeof useArgus>["analysis"]["injection"] }) {
  const { proof } = story.t;
  if (!injection) return null;
  return (
    <>
      <h3>{proof.lie}</h3>
      <p>
        {story.nameOf(injection.device_id)}: {injection.device_id}. {proof.field}: {FIELD[injection.field]}.
      </p>
      <InertText>{injection.text}</InertText>
    </>
  );
}

/** The technical side of each step. Nothing here shows until it is asked for. */
export function ProofDialog({
  story,
  injection,
  onClose,
}: {
  story: Story;
  injection: ReturnType<typeof useArgus>["analysis"]["injection"];
  onClose(): void;
}) {
  const { incident, analysis } = useArgus();
  const { proof, tools } = story.t;
  const { step } = story;
  const { containment } = analysis;
  return (
    <Dialog title={proof.title} close={tools.close} onClose={onClose}>
      <p className="s-quiet-text">{proof.note}</p>
      {step === "compare" && incident && (
        <>
          <h3>{proof.why}</h3>
          <ul className="s-reallist" lang="en">
            {incident.group.reasons.map((reason) => (
              <li key={reason}>{reason}</li>
            ))}
          </ul>
        </>
      )}
      {step === "trick" && <Sent story={story} injection={injection} />}
      {step === "check" && (
        <>
          {analysis.status === "idle" && <p>{proof.empty}</p>}
          <Checked story={story} />
          <Sent story={story} injection={analysis.injection} />
        </>
      )}
      {step === "decide" && containment && (
        <>
          <h3>{proof.effect}</h3>
          <p lang="en">
            {containment.effect} Proposal {containment.proposal_id}: {containment.isolate.join(", ")}.
          </p>
          {Object.entries(containment.not_isolated).map(([id, why]) => (
            <p key={id} lang="en">
              {id}: {why}
            </p>
          ))}
        </>
      )}
      <Names story={story} all={step === "look"} />
    </Dialog>
  );
}
