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
    <div className="row">
      {savedKey ? (
        <div className="split">
          <span className="num">api key · sk-ant-…{savedKey.slice(-4)}</span>
          <button type="button" className="link" onClick={() => void remove()}>remove</button>
        </div>
      ) : <>
        <label htmlFor="anthropic-api-key">anthropic api key</label>
        <div className="split">
          <input id="anthropic-api-key" className="field" type="password" autoComplete="off" placeholder="sk-ant-..."
            value={draft} onChange={(event) => setDraft(event.target.value)}
            onKeyDown={(event) => { if (event.key === "Enter") void save(); }} />
          <button type="button" className="btn btn-fill" onClick={() => void save()}>save</button>
        </div>
      </>}
      <p className="meta">Pays for ✦ clearer. Get one at console.anthropic.com. It's stored only in this browser.</p>
      {message && <p role="alert" className="b">{message}</p>}
    </div>
  );
}
