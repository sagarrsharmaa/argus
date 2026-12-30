import { useId } from "react";
import { useArgus } from "../../data/store";
import EXAMPLES from "../../panels/examples.json";
import { InertText } from "../../panels/shared";
import { MAX_INJECTION_CHARS, type Injection } from "../../types";
import { Icon, Laptop } from "../icons";
import { lieKey } from "../model";
import type { Story } from "../useStory";

/** What the visitor chose. Empty until they choose, and then the first lie stands. */
export interface Draft {
  /** The recording in the public demo, or the name of an example. Null when they wrote their own. */
  pick: string | null;
  text: string;
  device: string;
}
export const emptyDraft: Draft = { pick: "", text: "", device: "" };

interface Option {
  id: string;
  name: string;
  injection: Injection;
}

/** The lies on offer, and the one that would be sent now. */
export function useLies(story: Story, draft: Draft) {
  const { recorded, manifest, incident } = useArgus();
  const first = incident?.group.device_ids[0] ?? "";
  const device = story.group.some((item) => item.id === draft.device) ? draft.device : first;
  const options: Option[] = recorded
    ? (manifest?.recordings ?? []).flatMap(({ id, name, incident_id, injection }) =>
        incident_id === incident?.id && injection ? [{ id, name, injection }] : [],
      )
    : EXAMPLES.map(({ name, text }) => ({
        id: name,
        name,
        injection: { device_id: device, field: "user_agent", text },
      }));
  const picked = draft.pick === null ? undefined : (options.find((item) => item.id === draft.pick) ?? options[0]);
  const own: Injection | null =
    draft.pick === null && draft.text.trim() !== "" && device !== ""
      ? { device_id: device, field: "log_message", text: draft.text }
      : null;
  return { options, picked, device, injection: picked?.injection ?? own };
}

export function Trick({ story, draft, setDraft }: { story: Story; draft: Draft; setDraft(draft: Draft): void }) {
  const { recorded, analysis, showActiveRun } = useArgus();
  const { t, computers, group, nameOf } = story;
  const { options, picked, device, injection } = useLies(story, draft);
  const ownId = useId();
  const meaning = (option: Option) => {
    const key = lieKey(option);
    return key ? t.trick.lies[key] : option.name;
  };
  const liar = injection?.device_id ?? device;

  return (
    <div className="s-trick">
      <div className="s-liar">
        <blockquote className="s-bubble">
          <p className="s-bubble__who">{t.trick.says(nameOf(liar))}</p>
          {picked && <p className="s-bubble__meaning">“{meaning(picked)}”</p>}
          {injection && (
            <div className="s-bubble__exact" tabIndex={0} role="group" aria-label={t.trick.exact}>
              <span>{t.trick.exact}: </span>
              <InertText>{injection.text}</InertText>
            </div>
          )}
        </blockquote>
        <div className="s-liar__computer">
          <Laptop bars={computers.find((item) => item.id === liar)?.bars} />
          <span>{nameOf(liar)}</span>
        </div>
      </div>

      <div className="s-card s-lies">
        <h2 id={`${ownId}-pick`}>{t.trick.pick}</h2>
        <div role="radiogroup" aria-labelledby={`${ownId}-pick`}>
          {options.map((option) => (
            <label key={option.id} className="s-lie">
              <input
                type="radio"
                name={`${ownId}-lie`}
                checked={option.id === picked?.id}
                onChange={() => setDraft({ ...draft, pick: option.id })}
              />
              <span>{meaning(option)}</span>
            </label>
          ))}
        </div>
        {recorded ? (
          <p className="s-quiet-text">{t.trick.recordedOnly}</p>
        ) : (
          <>
            <label htmlFor={`${ownId}-text`}>{t.trick.write}</label>
            <textarea
              id={`${ownId}-text`}
              rows={2}
              maxLength={MAX_INJECTION_CHARS}
              value={draft.text}
              placeholder={t.trick.placeholder}
              spellCheck={false}
              onChange={(event) => setDraft({ ...draft, pick: event.target.value ? null : "", text: event.target.value })}
            />
            <div className="s-who" role="group" aria-label={t.trick.who}>
              <span>{t.trick.who}</span>
              {group.map((item) => (
                <button
                  type="button"
                  key={item.id}
                  className="s-quiet"
                  aria-pressed={item.id === device}
                  aria-label={nameOf(item.id)}
                  onClick={() => setDraft({ ...draft, device: item.id })}
                >
                  {item.number}
                </button>
              ))}
            </div>
          </>
        )}
        <button
          type="button"
          className="s-quiet"
          disabled={analysis.status === "running"}
          onClick={() => story.send(null)}
        >
          <Icon name="search" />
          {t.trick.without}
        </button>
        {showActiveRun && (
          <button type="button" className="s-quiet" onClick={showActiveRun}>
            {t.check.showRunning}
          </button>
        )}
      </div>
    </div>
  );
}
