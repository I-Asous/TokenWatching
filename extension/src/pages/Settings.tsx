import { useEffect, useRef, useState } from "react";
import { useClerk, useUser } from "@clerk/chrome-extension";
import { DEFAULT_PREFERENCES, STRICTNESS_SCORES, loadPreferences, savePreferences, strictnessFor, type Strictness, type UserPreferences } from "../settings";
import ApiKeySettings from "../components/ApiKeySettings";
import OnOff from "../components/OnOff";

const STRICTNESS_LABELS: Record<Strictness, string> = { auto: "Auto", lenient: "Lenient", standard: "Standard", strict: "Strict" };
const STRICTNESS: Strictness[] = ["auto", "lenient", "standard", "strict"];

type SaveState = { field: keyof UserPreferences; status: "saving" | "saved" | "failed" } | null;

// Frame 12: a ruled list grouped by job. Every change saves on its own, and a ✓ appears beside the control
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
          setTimeout(() => setSave((current) => current?.field === field && current.status === "saved" ? null : current), 1200);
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
    ? <span role="status" className={save.status === "failed" ? "b" : "meta"}>{save.status === "saved" ? "✓" : save.status === "failed" ? "Not saved" : "…"}</span>
    : null;
  const strictness = strictnessFor(preferences.validatorPassScore);
  const email = user?.primaryEmailAddress?.emailAddress ?? "";

  return (
    <main className="view">
      {!isLoaded ? <p className="row" role="status">Loading…</p> : <>
        {loadError && <p className="row b" role="alert">{loadError}</p>}

        <p className="row row-grey cap">Insertion</p>
        <div className="row">
          <div className="split">
            <span id="auto-apply-label">Insert result into chat automatically</span>
            <span className="split">{mark("autoApplyOptimizedPrompt")}
              <OnOff label="Insert result into chat automatically" value={preferences.autoApplyOptimizedPrompt}
                onChange={(value) => void update("autoApplyOptimizedPrompt", { autoApplyOptimizedPrompt: value })} /></span>
          </div>
          <p className="meta">Accepted results replace the draft in CHATGPT or CLAUDE. Nothing is sent: you review and send it.</p>
        </div>
        <div className="row">
          <div className="split">
            <span>Token chip on chat pages</span>
            <span className="split">{mark("showTokenChip")}
              <OnOff label="Token chip on chat pages" value={preferences.showTokenChip}
                onChange={(value) => void update("showTokenChip", { showTokenChip: value })} /></span>
          </div>
          <p className="meta">A token count and a Clean button on the chat box itself.</p>
        </div>

        <p className="row row-grey cap">Quality</p>
        <div className="row">
          <div className="split"><span>Rewrite strictness</span>{mark("validatorPassScore")}</div>
          <div className="seg" role="group" aria-label="Rewrite strictness">
            {STRICTNESS.map((option) => <button type="button" key={option} aria-pressed={strictness === option}
              onClick={() => void update("validatorPassScore", { validatorPassScore: STRICTNESS_SCORES[option] })}>{STRICTNESS_LABELS[option]}</button>)}
          </div>
          <p className="meta">
            {strictness === "auto" ? "Auto accepts at 6/10, or 7/10 for code and security prompts."
              : `A rewrite needs ${preferences.validatorPassScore}/10 from the Validator to be accepted.`}
          </p>
        </div>

        <p className="row row-grey cap">AI pass</p>
        <ApiKeySettings />

        <p className="row row-grey cap">Account</p>
        <div className="row"><div className="split">
          <span className="li-text">{email || "Signed in"}</span>
          <button type="button" className="link" onClick={() => void signOut()}>Sign out</button>
        </div></div>
      </>}
    </main>
  );
}
