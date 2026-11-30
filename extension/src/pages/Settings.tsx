import { useEffect, useRef, useState } from "react";
import { useClerk, useUser } from "@clerk/chrome-extension";
import { DEFAULT_PREFERENCES, STRICTNESS_SCORES, loadPreferences, savePreferences, strictnessFor, type Strictness, type UserPreferences } from "../settings";
import ApiKeySettings from "../components/ApiKeySettings";

const STRICTNESS: Strictness[] = ["auto", "lenient", "standard", "strict"];

type SaveState = { field: keyof UserPreferences; status: "saving" | "saved" | "failed" } | null;

function PreferenceSwitch({ label, value, onChange }: { label: string; value: boolean; onChange: (value: boolean) => void }) {
  return <button type="button" className="settings-switch" role="switch" aria-labelledby={label}
    aria-checked={value} onClick={() => onChange(!value)} />;
}

export default function Settings() {
  const { signOut } = useClerk();
  const { user } = useUser();
  const [preferences, setPreferences] = useState<UserPreferences>(DEFAULT_PREFERENCES);
  const [isLoaded, setIsLoaded] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [save, setSave] = useState<SaveState>(null);
  const latestPreferences = useRef(DEFAULT_PREFERENCES);
  const savedPreferences = useRef(DEFAULT_PREFERENCES);
  const saveQueue = useRef(Promise.resolve());
  const changeVersion = useRef(0);

  useEffect(() => {
    let active = true;
    void loadPreferences().then((value) => {
      if (!active) return;
      latestPreferences.current = savedPreferences.current = value;
      setPreferences(value);
    }).catch(() => {
      if (active) setLoadError("Could not load preferences from extension storage.");
    }).finally(() => { if (active) setIsLoaded(true); });
    return () => { active = false; };
  }, []);

  function update(field: keyof UserPreferences, changes: Partial<UserPreferences>) {
    // Merge edits against the latest state, including queued changes.
    const next = { ...latestPreferences.current, ...changes };
    latestPreferences.current = next;
    const version = ++changeVersion.current;
    setPreferences(next);
    setSave({ field, status: "saving" });
    // Preserve click order even when the user toggles quickly while storage is busy.
    saveQueue.current = saveQueue.current.then(async () => {
      try {
        await savePreferences(next);
        savedPreferences.current = next;
        if (version === changeVersion.current) {
          setSave({ field, status: "saved" });
          setTimeout(() => {
            if (version === changeVersion.current) setSave(null);
          }, 1200);
        }
      } catch {
        if (version === changeVersion.current) {
          latestPreferences.current = savedPreferences.current;
          setPreferences(savedPreferences.current);
          setSave({ field, status: "failed" });
        }
      }
    });
    return saveQueue.current;
  }

  const mark = (field: keyof UserPreferences) => save?.field === field
    ? <span role="status" className={`settings-save-status settings-save-${save.status}`}>
      {save.status === "saved" ? "Saved" : save.status === "failed" ? "Couldn’t save" : "Saving…"}
    </span>
    : null;
  const strictness = strictnessFor(preferences.validatorPassScore);
  const email = user?.primaryEmailAddress?.emailAddress ?? "";

  return (
    <main className="view settings-page">
      {!isLoaded ? <p role="status">Loading settings…</p> : <>
        {loadError && <p className="settings-error" role="alert">{loadError}</p>}

        <section className="settings-card" aria-labelledby="chat-settings-heading">
          <h2 id="chat-settings-heading">Chat integration</h2>
          <div className="settings-switch-row">
            <div>
              <h3 id="auto-apply-label">Auto-insert results</h3>
              <p>Replace the draft in ChatGPT or Claude so you can review and send it.</p>
              {mark("autoApplyOptimizedPrompt")}
            </div>
            <PreferenceSwitch label="auto-apply-label" value={preferences.autoApplyOptimizedPrompt}
              onChange={(value) => void update("autoApplyOptimizedPrompt", { autoApplyOptimizedPrompt: value })} />
          </div>
          <div className="settings-switch-row">
            <div>
              <h3 id="token-chip-label">Token chip</h3>
              <p>Show a live token count and Clean button beside the input on ChatGPT and Claude.</p>
              {mark("showTokenChip")}
            </div>
            <PreferenceSwitch label="token-chip-label" value={preferences.showTokenChip}
              onChange={(value) => void update("showTokenChip", { showTokenChip: value })} />
          </div>
        </section>

        <section className="settings-card" aria-labelledby="quality-settings-heading">
          <h2 id="quality-settings-heading">Rewrite strictness</h2>
          <div className="settings-strictness" role="group" aria-labelledby="quality-settings-heading">
            {STRICTNESS.map((option) => <button type="button" key={option} aria-pressed={strictness === option}
              onClick={() => void update("validatorPassScore", { validatorPassScore: STRICTNESS_SCORES[option] })}>{option}</button>)}
          </div>
          <p>
            {strictness === "auto" ? "Auto accepts at 6/10, or 7/10 for code and security prompts."
              : `A rewrite needs ${preferences.validatorPassScore}/10 from the Validator to be accepted.`}
          </p>
          {mark("validatorPassScore")}
        </section>

        <section className="settings-card" aria-labelledby="api-settings-heading">
          <h2 id="api-settings-heading">Anthropic API key</h2>
          <ApiKeySettings />
        </section>

        <section className="settings-card" aria-labelledby="account-settings-heading">
          <h2 id="account-settings-heading">Account</h2>
          <div className="settings-inline">
            <p>{email || "Signed in"}</p>
            <button type="button" className="settings-button" onClick={() => void signOut()}>Sign out</button>
          </div>
        </section>
      </>}
    </main>
  );
}
