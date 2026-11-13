import { useEffect, useState } from "react";
import { loadApiKey, removeApiKey, saveApiKey } from "../settings";

export default function ApiKeySettings() {
  const [savedKey, setSavedKey] = useState("");
  const [draft, setDraft] = useState("");
  const [message, setMessage] = useState("");

  useEffect(() => {
    loadApiKey().then(setSavedKey).catch(() => setMessage("Could not load your API key."));
  }, []);

  async function save() {
    const key = draft.trim();
    if (!key.startsWith("sk-ant-") || /\s/.test(key)) {
      setMessage("That doesn't look like an Anthropic API key.");
      return;
    }
    try {
      await saveApiKey(key);
      setSavedKey(key);
      setDraft("");
      setMessage("");
    } catch {
      setMessage("Could not save your API key.");
    }
  }

  async function remove() {
    try {
      await removeApiKey();
      setSavedKey("");
      setMessage("");
    } catch {
      setMessage("Could not remove your API key.");
    }
  }

  return (
    <section className="settings-section">
      <label htmlFor="anthropic-api-key">Anthropic API key</label>
      <p>
        Add your key to let AI rewrite your prompts. You can get one at console.anthropic.com. It's saved only in
        this browser.
      </p>

      {savedKey ? (
        <div className="api-key-row">
          <span>Key saved (ends in …{savedKey.slice(-4)})</span>
          <button type="button" className="app-button" onClick={() => void remove()}>Remove</button>
        </div>
      ) : (
        <div className="api-key-row">
          <input id="anthropic-api-key" type="password" autoComplete="off" placeholder="sk-ant-..."
            value={draft} onChange={(event) => setDraft(event.target.value)} />
          <button type="button" className="app-button" onClick={() => void save()}>Save</button>
        </div>
      )}

      {message && <p role="alert">{message}</p>}
    </section>
  );
}
