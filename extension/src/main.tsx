import React from 'react';
import ReactDOM from 'react-dom/client';
import { ClerkProvider } from '@clerk/chrome-extension';
import App from './App';
import './style.css';
import '@fontsource/inter/400.css';
import '@fontsource/inter/500.css';
import '@fontsource/inter/600.css';
import '@fontsource/inter/700.css';

const PUBLISHABLE_KEY = import.meta.env.VITE_CLERK_PUBLISHABLE_KEY;

if (!PUBLISHABLE_KEY) {
  throw new Error('Missing VITE_CLERK_PUBLISHABLE_KEY - add it to .env');
}

const indexUrl = chrome.runtime.getURL('index.html');

// Clerk's sign-in follows the panel: black on near-white, square corners, Helvetica, outline pills for buttons.
// Matches the panel: black on white
const clerkAppearance = {
  options: {
    socialButtonsPlacement: 'top' as const,
  },
  variables: {
    colorPrimary: '#0A0A0A',
    colorPrimaryForeground: '#FFFFFF',
    colorBackground: '#FFFFFF',
    colorForeground: '#0A0A0A',
    colorMutedForeground: '#4A4A4A',
    colorInput: '#FFFFFF',
    colorInputForeground: '#0A0A0A',
    colorBorder: '#0A0A0A',
    borderRadius: '0px',
    fontFamily: '"Helvetica Neue", Helvetica, Arial, sans-serif',
    fontSize: '16px',
  },
  elements: {
    rootBox: { width: '100%' },
    cardBox: { width: '100%', margin: 0, boxShadow: 'none', border: 'none', borderRadius: 0 },
    card: { width: '100%', margin: 0, boxShadow: 'none', border: 'none', borderRadius: 0, backgroundColor: '#FFFFFF' },
    header: { display: 'none' },
    // App supplies its own sign-in/sign-up switch; keep recovery/help actions visible.
    footerAction__signIn: { display: 'none' },
    footerAction__signUp: { display: 'none' },
    footer: { backgroundColor: 'transparent', background: 'transparent' },
    footerItem: { backgroundColor: 'transparent' },
    socialButtonsBlockButton: { backgroundColor: '#0A0A0A', borderColor: '#0A0A0A', color: '#FFFFFF', borderRadius: '999px' },
    socialButtonsBlockButtonText: { color: '#FFFFFF', fontWeight: 400, textTransform: 'lowercase' as const },
    formButtonPrimary: { borderRadius: '999px', boxShadow: 'none', textTransform: 'lowercase' as const },
    formFieldInput: { borderRadius: 0, boxShadow: 'none' },
  },
};


ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <ClerkProvider
      publishableKey={PUBLISHABLE_KEY}
      afterSignOutUrl={indexUrl}
      signInFallbackRedirectUrl={indexUrl}
      signUpFallbackRedirectUrl={indexUrl}
      appearance={clerkAppearance}
    >
      <App />
    </ClerkProvider>
  </React.StrictMode>
);
