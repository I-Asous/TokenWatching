const SHORTCUTS: Array<[string, string]> = [
  ["⌥⇧O", "Open the panel"],
  ["⌥⇧K", "Clean the chat draft"],
  ["↵", "Clean · free"],
  ["⌘↵", "make clearer · ai"],
  ["I", "Insert result into chat from Home"],
  ["C", "Copy result"],
  ["D", "Diff or clean view"],
  ["W", "Why this result"],
  ["X", "Clear the result"],
  ["1–4", "Pick an answer to the open question"],
  ["Esc", "Stop the AI pass, close"],
  ["/", "Search activity"],
  ["J K", "Move selection"],
  ["⌘1 ⌘2", "Home · Activity"],
  ["⌘,", "Settings"],
];

// Every key in one ruled list (frame 15). Replaces the per-tab help popovers
export default function Shortcuts({ onClose }: { onClose: () => void }) {
  return <div className="overlay" role="dialog" aria-modal="true" aria-label="Keyboard shortcuts">
    <div className="topbar">
      <span className="logo">[tw]</span>
      <span className="nav-item" aria-current="page">shortcuts</span>
      <span className="spacer" />
      <button type="button" className="nav-item" onClick={onClose} autoFocus>esc</button>
    </div>
    <ul>
      {SHORTCUTS.map(([keys, action]) => <li className="li" key={keys}>
        <span className="kbd-col">{keys.split(" ").map((key) => <span className="kbd" key={key}>{key}</span>)}</span>
        <span className="li-text">{action}</span>
      </li>)}
    </ul>
    <p className="row row-end meta">Single keys work when you're not typing in a box. Chrome lets you change ⌥⇧O and ⌥⇧K at chrome://extensions/shortcuts.</p>
  </div>;
}
