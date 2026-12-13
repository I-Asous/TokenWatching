// stands in for @clerk/chrome-extension: the extension's useApi gets the test user's E2E_TOKEN as its token.
// run.sh points the package at this file when bundling. useApi only calls getToken, so nothing else is needed
export const useAuth = () => ({ getToken: async () => process.env.E2E_TOKEN ?? null, userId: null });
