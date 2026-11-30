import { useEffect, useState } from 'react';
import { VIEW_SHORTCUTS } from '../shortcutKeys';
import extensionLogo from '../../../Logo.png';

const CHROME_COMMANDS = [
  { name: "open-panel", action: "Open the panel" },
  { name: "clean-draft", action: "Clean the draft on ChatGPT or Claude" },
];
const PANEL_SHORTCUTS = [
  ...Object.values(VIEW_SHORTCUTS).map(({ view, label }) => ({ key: label, action: `Go to ${view}` })),
  { key: "?", action: "Show or close shortcuts" },
  { key: "Enter", action: "Optimize from the prompt box" },
  { key: "Shift+Enter", action: "Add a new line in the prompt box" },
  { key: "I", action: "Insert the latest result into chat" },
  { key: "C", action: "Copy the latest result" },
  { key: "D", action: "Toggle changes for the latest rewrite" },
  { key: "W", action: "Toggle prompt details" },
  { key: "X", action: "Clear the latest finished run" },
  { key: "1–4", action: "Pick an option for the open question" },
  { key: "R", action: "Retry after a connection error" },
  { key: "Esc", action: "Close shortcuts or stop a running AI pass" },
];

export default function Shortcuts({ onClose }: { onClose: () => void }) {
  const [commands, setCommands] = useState<chrome.commands.Command[] | "unavailable" | null>(null);
  useEffect(() => {
    let active = true;
    void chrome.commands.getAll()
      .then((items) => { if (active) setCommands(items); })
      .catch(() => { if (active) setCommands("unavailable"); });
    return () => { active = false; };
  }, []);

  const shortcuts = [
    ...CHROME_COMMANDS.map(({ name, action }) => ({
      key: Array.isArray(commands) ? commands.find((command) => command.name === name)?.shortcut || "Unassigned"
        : commands === null ? "Checking…" : "Unavailable",
      action,
    })),
    ...PANEL_SHORTCUTS,
  ];
  return <div className="overlay" role="dialog" aria-modal="true" aria-label="Keyboard shortcuts">
    <div className="topbar">
      <img className="extension-logo-icon" src={extensionLogo} alt="Token Watching" />
      <span className="nav-item" aria-current="page">Keyboard shortcuts</span>
      <span className="spacer" />
      <button type="button" className="nav-item" onClick={onClose} autoFocus>Close</button>
    </div>
    <ul>
      {shortcuts.map(({ key, action }) => <li className="li" key={action}>
        <span className="kbd-col"><kbd className="kbd">{key}</kbd></span>
        <span className="li-text">{action}</span>
      </li>)}
    </ul>
    <p className="row row-end meta">Use panel navigation and result shortcuts outside text fields. For browser shortcuts, assign or change keys at chrome://extensions/shortcuts.</p>
  </div>;
}
