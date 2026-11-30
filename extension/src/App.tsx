import { useEffect, useState, type MouseEvent } from 'react';
import { Show, SignIn, SignUp, useAuth } from '@clerk/chrome-extension';
import Chatbox from './pages/Chatbox';
import Activity from './pages/Activity';
import Settings from './pages/Settings';
import PasswordStrength from './components/PasswordStrength';
import Shortcuts from './components/Shortcuts';
import TodayStats from './components/TodayStats';
import GoogleTab from './GoogleTab';
import { useHistoryData } from './hooks/useHistoryData';
import type { PromptActivity } from './types';
import { hasOpenPopover, isEditing, viewForShortcut } from './shortcutKeys';
import extensionLogo from '../../Logo.png';

type View = 'home' | 'activity' | 'settings';
const VIEWS: View[] = ['home', 'activity', 'settings'];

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

function Workspace({ userId, view, setView, shortcutsOpen, setShortcutsOpen }: {
  userId: string; view: View; setView: (view: View) => void;
  shortcutsOpen: boolean; setShortcutsOpen: (open: boolean) => void;
}) {
  const history = useHistoryData(userId);
  const [historyRuns, setHistoryRuns] = useState<PromptActivity[]>([]);
  const [resultsActionTarget, setResultsActionTarget] = useState<HTMLDivElement | null>(null);

  function reoptimizeInHome(item: PromptActivity) {
    setHistoryRuns((current) => [...current, { ...item }]);
    setView('home');
  }

  return <>
    <header className="topbar workspace-topbar">
      <img className="extension-logo-icon" src={extensionLogo} alt="Token Watching" />
      <nav className="workspace-nav" aria-label="Views">
        {VIEWS.map((item) => (
          <button type="button" key={item} className="nav-item" aria-current={view === item ? 'page' : undefined}
            onClick={() => setView(item)}>{item}</button>
        ))}
      </nav>
      <button type="button" className="shortcut-trigger"
        aria-label="Keyboard shortcuts" title="Keyboard shortcuts (?)" onClick={() => setShortcutsOpen(true)}>
        <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.7"
          strokeLinecap="round" aria-hidden="true">
          <rect x="2.5" y="5" width="19" height="14" rx="2" />
          <path d="M6.5 9h.01m3.65 0h.01m3.66 0h.01m3.65 0h.01M6.5 12h.01m3.65 0h.01m3.66 0h.01m3.65 0h.01M8 15.5h8" />
        </svg>
        <span>Shortcuts</span>
      </button>
      <div className="workspace-result-action" ref={setResultsActionTarget} />
    </header>
    <div className="view" hidden={view !== 'home'}><Chatbox active={view === 'home' && !shortcutsOpen}
      resultsActionTarget={view === 'home' ? resultsActionTarget : null}
      historyPrompt={historyRuns[0]} onHistoryPromptStarted={() => setHistoryRuns((current) => current.slice(1))}>
      {view === 'home' && <TodayStats userId={userId} history={history} />}
    </Chatbox></div>
    {view === 'activity' && <Activity userId={userId} history={history} onReoptimize={reoptimizeInHome} />}
    <div className="view" hidden={view !== 'settings'}><Settings /></div>
    {shortcutsOpen && <Shortcuts onClose={() => setShortcutsOpen(false)} />}
  </>;
}

function App() {
  const { userId } = useAuth();
  const [mode, setMode] = useState<'sign-in' | 'sign-up'>('sign-in');
  const [view, setView] = useState<View>('home');
  const [shortcutsOpen, setShortcutsOpen] = useState(false);

  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (!userId || event.defaultPrevented || event.isComposing || event.repeat) return;
      if (event.key === 'Escape') {
        setShortcutsOpen(false);
        return;
      }
      if (hasOpenPopover() || isEditing(event.target)) return;
      const next = viewForShortcut(event);
      if (next) {
        event.preventDefault();
        setShortcutsOpen(false);
        setView(next);
      } else if (event.key === '?' && !event.ctrlKey && !event.metaKey && !event.altKey) {
        event.preventDefault();
        setShortcutsOpen((open) => !open);
      }
    }
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [userId]);

  useEffect(() => {
    function onMessage(message: { action?: string }) {
      if (message?.action === 'auth-changed') window.location.reload();
    }
    chrome.runtime?.onMessage?.addListener(onMessage);
    return () => chrome.runtime?.onMessage?.removeListener(onMessage);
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
        <header className="topbar"><img className="extension-logo-icon" src={extensionLogo} alt="" /><span>Token Watching</span></header>
        <main className="view signin">
          <div className="row"><p className="huge">count.<br />clean.<br />send.</p></div>
          <div className="row"><p>See what a prompt costs in ChatGPT and Claude, and cut its filler for free.</p></div>
          <div className="row signin-clerk" onClickCapture={openWebAppSignIn}>
            {mode === 'sign-in' ? <SignIn routing="hash" /> : (
              <PasswordStrength>
                <SignUp routing="hash" />
              </PasswordStrength>
            )}
          </div>
          <div className="row">
            <button type="button" className="btn" onClick={() => setMode(mode === 'sign-in' ? 'sign-up' : 'sign-in')}>
              {mode === 'sign-in' ? 'sign up instead' : 'sign in instead'}
            </button>
          </div>
          <p className="row row-end meta">terms · privacy</p>
        </main>
      </Show>

      <Show when="signed-in">
        {userId && <Workspace key={userId} userId={userId} view={view} setView={setView}
          shortcutsOpen={shortcutsOpen} setShortcutsOpen={setShortcutsOpen} />}
      </Show>
    </>
  );
}

export default App;
