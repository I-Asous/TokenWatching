import { useEffect, useRef, useState } from "react";
import { DEFAULT_PREFERENCES, loadPreferences, savePreferences, type UserPreferences } from "../settings";
import type { PromptTarget } from "../promptCapture";
import ApiKeySettings from "../components/ApiKeySettings";

export default function Settings() {
  const [preferences, setPreferences] = useState<UserPreferences>(DEFAULT_PREFERENCES);
  const [isLoaded, setIsLoaded] = useState(false);
  const [saveMessage, setSaveMessage] = useState("");
  const [isSaving, setIsSaving] = useState(false);
  const latestPreferences = useRef(DEFAULT_PREFERENCES);
  const savedPreferences = useRef(DEFAULT_PREFERENCES);
  const saveQueue = useRef(Promise.resolve());
  const changeVersion = useRef(0);

  useEffect(() => {
    loadPreferences()
      .then((value) => {
        latestPreferences.current = savedPreferences.current = value;
        setPreferences(value);
      })
      .catch(() => setSaveMessage("Could not load preferences from extension storage."))
      .finally(() => setIsLoaded(true));
  }, []);

  function updatePreferences(changes: Partial<UserPreferences>) {
    // Merge edits against the latest state, including price-field blur before a switch click.
    const next = { ...latestPreferences.current, ...changes };
    latestPreferences.current = next;
    const version = ++changeVersion.current;
    setPreferences(next);
    setIsSaving(true);
    setSaveMessage("");
    // Preserve click order even when the user toggles quickly while storage is busy.
    saveQueue.current = saveQueue.current.then(async () => {
      try {
        await savePreferences(next);
        savedPreferences.current = next;
        if (version === changeVersion.current) setSaveMessage("Preferences saved.");
      } catch {
        if (version === changeVersion.current) {
          latestPreferences.current = savedPreferences.current;
          setPreferences(savedPreferences.current);
          setSaveMessage("Could not save preferences. The previous settings were restored.");
        }
      } finally {
        if (version === changeVersion.current) setIsSaving(false);
      }
    });
    return saveQueue.current;
  }

  return (
    <main className="Board1 settings-page">
      {!isLoaded ? <p role="status">Loading preferences…</p> : <>
        <ApiKeySettings />

        <section className="settings-section">
          <div className="settings-toggle">
            <label id="auto-apply-label" htmlFor="auto-apply-prompt">Automatically fill the LLM prompt box</label>
            <div className="settings-toggle-control">
              <span className="settings-toggle-status" aria-hidden="true">{preferences.autoApplyOptimizedPrompt ? "On" : "Off"}</span>
              <button id="auto-apply-prompt" type="button" role="switch" className="settings-switch"
                aria-checked={preferences.autoApplyOptimizedPrompt} aria-labelledby="auto-apply-label"
                aria-describedby="auto-apply-description"
                onClick={() => void updatePreferences({ autoApplyOptimizedPrompt: !latestPreferences.current.autoApplyOptimizedPrompt })}>
                <span className="settings-switch-thumb" aria-hidden="true" />
              </button>
            </div>
          </div>
          <p id="auto-apply-description">Allow accepted optimized prompts to replace the draft in ChatGPT or Claude. The prompt stays in the input box for you to review and send.</p>
        </section>

        <section className="settings-section">
          <h3>Input-token pricing</h3>
          <p>Enter the rate for the model you use on each site, in USD per 1,000 input tokens. Estimates use these rates and exclude output tokens, subscriptions, and optimization costs.</p>
          {(["chatgpt", "claude"] as PromptTarget[]).map((target) => <div className="settings-price-field" key={target}>
            <label htmlFor={`token-price-${target}`}>{target === "claude" ? "Claude" : "ChatGPT"} model</label>
            <div className="settings-price-input">
              <span aria-hidden="true">$</span>
              <input id={`token-price-${target}`} type="number" min="0" step="any" inputMode="decimal"
                placeholder="Not set" defaultValue={preferences.inputTokenPrices[target] ?? ""}
                aria-label={`${target === "claude" ? "Claude" : "ChatGPT"} cost in USD per 1,000 input tokens`}
                onBlur={(event) => {
                  const raw = event.currentTarget.value;
                  const value = raw === "" ? null : Number(raw);
                  if (!event.currentTarget.validity.valid || (value !== null && (!Number.isFinite(value) || value < 0))) {
                    setSaveMessage("Enter a valid price of zero or more.");
                    return;
                  }
                  void updatePreferences({ inputTokenPrices: { ...latestPreferences.current.inputTokenPrices, [target]: value } });
                }} />
              <span>/ 1,000 tokens</span>
            </div>
          </div>)}
        </section>

        <section className="settings-section">
          <label htmlFor="validator-score">Validator acceptance score</label>
          <p>Choose the minimum score a rewrite must receive to be accepted. Higher scores are stricter.</p>
          <select
            id="validator-score"
            value={preferences.validatorPassScore ?? "auto"}
            onChange={(event) => void updatePreferences({
              validatorPassScore: event.target.value === "auto" ? null : Number(event.target.value),
            })}
          >
            <option value="auto">Automatic by prompt type</option>
            {Array.from({ length: 10 }, (_, index) => index + 1).map((score) => (
              <option value={score} key={score}>{score} / 10</option>
            ))}
          </select>
        </section>

        <section className="settings-section">
          <label htmlFor="rewrite-attempts">Maximum rewrite attempts</label>
          <p id="rewrite-attempts-help">Unavailable until the backend supports this setting. The server currently controls the attempt limit.</p>
          <select
            id="rewrite-attempts"
            disabled
            aria-describedby="rewrite-attempts-help"
            value={preferences.maxOptimizationAttempts}
            onChange={(event) => void updatePreferences({
              maxOptimizationAttempts: Number(event.target.value),
            })}
          >
            {[1, 2, 3, 4, 5].map((attempts) => (
              <option value={attempts} key={attempts}>{attempts} {attempts === 1 ? "attempt" : "attempts"}</option>
            ))}
          </select>
        </section>
        <p className="settings-save-message" role="status">{isSaving ? "Saving preferences…" : saveMessage}</p>
      </>}
    </main>
  );
}
