// this file opens a tab so that users can sign in thru google

import { useEffect } from 'react';
import { useAuth, useClerk } from '@clerk/chrome-extension';

// when we are are done with google login, we go back to the extension
const doneUrl = chrome.runtime.getURL('index.html?google=done');

export default function GoogleTab() {
  const clerk = useClerk();
  const { isLoaded } = useAuth();

  useEffect(() => {
    if (!isLoaded || !clerk.client) return;

    const { signIn, signUp } = clerk.client;

    (async () => {
      // we tell clerk to sign in thru google and when google is done, we use a special address that chrome watches for to know when the user is done signing in
      const attempt = await signIn.create({
        strategy: 'oauth_google',
        redirectUrl: chrome.identity.getRedirectURL(),
        oidcPrompt: 'select_account',
      });
      
      // opens the google login, and when user is done, we get sent back to the tab which sends us back to the extension
      const result = await chrome.identity.launchWebAuthFlow({
        url: attempt.firstFactorVerification.externalVerificationRedirectURL!.toString(),
        interactive: true,
      });

      // we get the token from url and give it to clerk to see if login was successful
      const rotatingTokenNonce = new URL(result!).searchParams.get('rotating_token_nonce') ?? '';
      await attempt.reload({ rotatingTokenNonce });

      // this means user never made an acc so they have to sign up
      let sessionId = attempt.createdSessionId;
      if (attempt.firstFactorVerification.status === 'transferable') {
        sessionId = (await signUp.create({ transfer: true })).createdSessionId;
      }
      // saves session so we know the user is logged in
      if (sessionId) await clerk.setActive({ session: sessionId });
    })()
      .catch(console.error)
      // close the tab and reopen the extension
      .finally(() => window.location.replace(doneUrl));
  }, [isLoaded, clerk]);

  // runs logic so we don't need to display anything
  return null;
}
