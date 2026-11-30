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
    <div className="settings-key">
      {savedKey ? (
        <div className="settings-inline">
          <span className="num">Saved · sk-ant-…{savedKey.slice(-4)}</span>
          <button type="button" className="settings-button" onClick={() => void remove()}>Remove key</button>
        </div>
      ) : <>
        <label className="sr-only" htmlFor="anthropic-api-key">Anthropic API key</label>
        <div className="settings-inline">
          <input id="anthropic-api-key" className="settings-key-input" type="password" autoComplete="off" placeholder="sk-ant-..."
            value={draft} onChange={(event) => setDraft(event.target.value)}
            onKeyDown={(event) => { if (event.key === "Enter") void save(); }} />
          <button type="button" className="settings-button settings-button-primary" onClick={() => void save()}>Save key</button>
        </div>
      </>}
      <p>Enables AI rewrites. The key is stored in this browser. Get one at console.anthropic.com.</p>
      {message && <p role="alert" className="settings-error">{message}</p>}
    </div>
  );
}
