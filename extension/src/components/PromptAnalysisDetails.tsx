import ValidationScore from "./ValidationScore";

type OptimizerDetailsProps = {
  selected?: boolean;
  originalTokens?: number | null | undefined;
  optimizedTokens?: number | null | undefined;
  savedTokens?: number | null | undefined;
  savedPercent?: number | null | undefined;
  changes?: string[] | undefined;
  requirements?: string[] | undefined;
  questions?: string[] | undefined;
  promptTypes?: string[] | undefined;
};

export function OptimizerDetails({ selected, originalTokens, optimizedTokens, savedTokens, savedPercent,
  changes, requirements, questions, promptTypes }: OptimizerDetailsProps) {
  const notes = [
    { title: "Changes made", items: changes },
    { title: "Requirements preserved", items: requirements },
    { title: "Clarification needed", items: questions },
  ].filter(({ items }) => items?.length);

  if (!selected && originalTokens == null && optimizedTokens == null && savedTokens == null
    && !notes.length && !promptTypes?.length) return null;

  return <section className="details-section details-section-optimizer">
    <div className="optimizer-section-heading">
      <h3>Optimizer</h3>
      {selected && <span className="optimizer-selection">Selected result</span>}
    </div>
    {savedTokens != null && <div className="optimizer-savings">
      <span><strong>{savedTokens.toLocaleString()}</strong> tokens saved</span>
      {savedPercent != null && <span className="optimizer-reduction">{savedPercent.toFixed(1)}% reduction</span>}
    </div>}
    {(originalTokens != null || optimizedTokens != null) && <div className="optimizer-token-comparison" role="group" aria-label="Token comparison">
      {originalTokens != null && <dl><dt>Original</dt><dd>{originalTokens.toLocaleString()} <small>tokens</small></dd></dl>}
      {originalTokens != null && optimizedTokens != null && <span aria-hidden="true">→</span>}
      {optimizedTokens != null && <dl><dt>Optimized</dt><dd>{optimizedTokens.toLocaleString()} <small>tokens</small></dd></dl>}
    </div>}
    {notes.map(({ title, items }) => <div className="optimizer-notes" key={title}>
      <h4>{title}</h4>
      <ul>{items?.map((item, index) => <li key={index}>{item}</li>)}</ul>
    </div>)}
    {Boolean(promptTypes?.length) && <div className="optimizer-types">
      <span>Prompt type</span>{promptTypes?.map((type, index) => <span className="optimizer-type" key={index}>{type}</span>)}
    </div>}
  </section>;
}

type Validation = { score: number; passed: boolean | undefined; reasoning: string };

export function ValidatorDetails({ validations, promptTypes, error }: {
  validations: Validation[] | null;
  promptTypes?: string[] | undefined;
  error?: string | null | undefined;
}) {
  if (validations?.length === 0 && !error) return null;

  return <section className="details-section details-section-validator">
    <h3>Validator</h3>
    {validations?.map(({ score, passed, reasoning }, index) => (
      <div className="details-attempt" key={index}>
        <ValidationScore score={score} passed={passed} promptTypes={promptTypes} />
        {reasoning && <p>{reasoning}</p>}
      </div>
    ))}
    {validations === null && <p role="status">Loading validation findings…</p>}
    {error && <p role="alert">{error}</p>}
  </section>;
}
