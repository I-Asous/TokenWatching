export type Tab = 'stats' | 'prompt' | 'history' | 'settings';

type NavbarProps = {
  active: Tab;
  onChange: (tab: Tab) => void;
};

const TABS: { id: Tab; label: string }[] = [
  { id: 'stats', label: 'Stats' },
  { id: 'prompt', label: 'Optimize' },
  { id: 'history', label: 'History' },
  { id: 'settings', label: 'Settings' },
];

function Navbar({ active, onChange }: NavbarProps) {
  return (
    <nav className="navbar">
      {TABS.map((tab) => (
        <button
          type="button"
          key={tab.id}
          className={`nav-item${tab.id === 'prompt' ? ' nav-item-optimize' : ''}${active === tab.id ? ' active' : ''}`}
          aria-current={active === tab.id ? 'page' : undefined}
          onClick={() => onChange(tab.id)}
        >
          {tab.id === 'prompt' && <svg width="14" height="14" viewBox="0 0 24 24" fill="none"
            stroke="currentColor" strokeWidth="2" strokeLinejoin="round" aria-hidden="true" focusable="false">
            <path d="M12 3l2.4 6.6L21 12l-6.6 2.4L12 21l-2.4-6.6L3 12l6.6-2.4L12 3Z" />
          </svg>}
          {tab.label}
        </button>
      ))}
    </nav>
  );
}

export default Navbar;
