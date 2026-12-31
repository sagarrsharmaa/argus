import { STEPS, type StepId } from "../case/flow";

const NAMES: Record<StepId, string> = {
  break: "Break",
  why: "Why",
  fixes: "Fixes",
  approve: "Approve",
  prove: "Result",
};

interface Props {
  shown: StepId;
  /** Whether the person has been there. The other steps are opened by the main button. */
  isOpened(step: StepId): boolean;
  onShow(step: StepId): void;
}

/** The whole idea in five steps, and where the person is. */
export function Loop({ shown, isOpened, onShow }: Props) {
  return (
    <nav aria-label="Steps">
      <ol className="rail">
        {STEPS.map((step) => (
          <li key={step}>
            <button
              type="button"
              disabled={!isOpened(step)}
              aria-current={step === shown ? "step" : undefined}
              onClick={() => onShow(step)}
            >
              <span>{NAMES[step]}</span>
            </button>
          </li>
        ))}
      </ol>
      <p className="rail__now" aria-hidden="true">
        Step {STEPS.indexOf(shown) + 1} of {STEPS.length}: <b>{NAMES[shown]}</b>
      </p>
    </nav>
  );
}
