import { useEffect, useState, type MouseEvent } from 'react';
import { Show, SignIn, SignUp, useAuth } from '@clerk/chrome-extension';
import Chatbox from './pages/Chatbox';
import Activity from './pages/Activity';
import Settings from './pages/Settings';
import PasswordStrength from './components/PasswordStrength';
import Shortcuts from './components/Shortcuts';
import GoogleTab from './GoogleTab';
import type { PromptActivity } from './types';

type View = 'home' | 'activity' | 'settings';
const VIEWS: View[] = ['home', 'activity', 'settings'];
const VIEW_LABELS: Record<View, string> = { home: 'Home', activity: 'Activity', settings: 'Settings' };

// Google sign-in runs in its own tab (GoogleTab). When it's done that tab tells the side panel to reload with the
// new session, then closes itself and goes back to the tab the person came from
const googleDone = new URLSearchParams(window.location.search).get('google') === 'done';
const googleTab = new URLSearchParams(window.location.search).get('google') === '1';
if (googleDone) {
  void chrome.runtime.sendMessage({ action: 'auth-changed' }).catch(() => {});
  chrome.tabs.getCurrent(async (tab) => {
    if (!tab?.id) return;
    const [prev] = (await chrome.tabs.query({ windowId: tab.windowId, active: false })).sort((a, b) => (b.lastAccessed ?? 0) - (a.lastAccessed ?? 0));
    if (prev?.id) await chrome.tabs.update(prev.id, { active: true });
    chrome.tabs.remove(tab.id);
  });
}

function isTyping(target: EventTarget | null): boolean {
  const element = target as HTMLElement | null;
  return Boolean(element && (element.tagName === 'TEXTAREA' || element.tagName === 'INPUT' || element.isContentEditable));
}

function Workspace({ view, setView, shortcutsOpen, setShortcutsOpen }: {
  view: View;
  setView: (view: View) => void;
  shortcutsOpen: boolean;
  setShortcutsOpen: (open: boolean) => void;
}) {
  const [historyRuns, setHistoryRuns] = useState<PromptActivity[]>([]);

  function rerunHistory(item: PromptActivity) {
    setHistoryRuns((current) => [...current, { ...item }]);
    setView('home');
  }

  return <>
    <header className="topbar">
      <span className="logo">[tw]</span>
      <nav className="split" aria-label="Views" style={{ gap: 18 }}>
        {VIEWS.map((item) => (
          <button type="button" key={item} className="nav-item" aria-current={view === item ? 'page' : undefined}
            onClick={() => setView(item)}>{VIEW_LABELS[item]}</button>
        ))}
      </nav>
      <span className="spacer" />
      <button type="button" className="icon-btn" aria-label="Keyboard shortcuts" title="Keyboard shortcuts (?)"
        onClick={() => setShortcutsOpen(true)}>?</button>
    </header>
    {/* Home stays mounted so a run in progress keeps going while the person looks at Activity or Settings. */}
    <div className="view" hidden={view !== 'home'}>
      <Chatbox active={view === 'home' && !shortcutsOpen} historyPrompt={historyRuns[0]}
        onHistoryPromptStarted={() => setHistoryRuns((current) => current.slice(1))} />
    </div>
    {view === 'activity' && <Activity onRerun={rerunHistory} />}
    {view === 'settings' && <Settings />}
    {shortcutsOpen && <Shortcuts onClose={() => setShortcutsOpen(false)} />}
  </>;
}

function App() {
  const { userId } = useAuth();
  const [mode, setMode] = useState<'sign-in' | 'sign-up'>('sign-in');
  const [view, setView] = useState<View>('home');
  const [shortcutsOpen, setShortcutsOpen] = useState(false);

  // ⌘1 home, ⌘2 activity, ⌘, settings, ? shortcuts, Esc closes the overlay
  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      const mod = event.metaKey || event.ctrlKey;
      if (mod && event.key === '1') { event.preventDefault(); setView('home'); }
      else if (mod && event.key === '2') { event.preventDefault(); setView('activity'); }
      else if (mod && event.key === ',') { event.preventDefault(); setView('settings'); }
      else if (event.key === 'Escape') setShortcutsOpen(false);
      else if (event.key === '?' && !mod && !isTyping(event.target)) { event.preventDefault(); setShortcutsOpen((open) => !open); }
    }
    function onMessage(message: { action?: string }) {
      if (message?.action === 'auth-changed') window.location.reload();
    }
    window.addEventListener('keydown', onKey);
    chrome.runtime?.onMessage?.addListener(onMessage);
    return () => {
      window.removeEventListener('keydown', onKey);
      chrome.runtime?.onMessage?.removeListener(onMessage);
    };
  }, []);

  if (googleDone) return null;
  if (googleTab) return <GoogleTab />;

  // Google sign-in opens its own tab (a side panel can't host Google's OAuth window)
  const openWebAppSignIn = (e: MouseEvent) => {
    if (!(e.target as HTMLElement).closest('.cl-socialButtonsBlockButton__google')) return;
    e.stopPropagation();
    chrome.tabs.create({ url: chrome.runtime.getURL('index.html?google=1') });
  };

  return (
    <>
      <Show when="signed-out">
        <header className="topbar"><span className="logo">[tw]</span><span>Token Watching</span></header>
        <main className="view signin">
          <div className="row"><p className="huge">Count.<br />Clean.<br />Send.</p></div>
          <div className="row"><p>See what a prompt costs in CHATGPT and CLAUDE, and cut its filler for free.</p></div>
          <div className="row signin-clerk" onClickCapture={openWebAppSignIn}>
            {mode === 'sign-in' ? <SignIn routing="hash" /> : (
              <PasswordStrength>
                <SignUp routing="hash" />
              </PasswordStrength>
            )}
          </div>
          <div className="row">
            <button type="button" className="btn" onClick={() => setMode(mode === 'sign-in' ? 'sign-up' : 'sign-in')}>
              {mode === 'sign-in' ? 'Sign up instead' : 'Sign in instead'}
            </button>
          </div>
          <p className="row row-end meta">Terms · Privacy</p>
        </main>
      </Show>

      <Show when="signed-in">
        {userId && <Workspace key={userId} view={view} setView={setView}
          shortcutsOpen={shortcutsOpen} setShortcutsOpen={setShortcutsOpen} />}
      </Show>
    </>
  );
}

export default App;
