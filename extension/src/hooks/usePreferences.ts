import { useEffect, useState } from "react";
import { loadPreferences, type UserPreferences } from "../settings";

export function usePreferences() {
  const [preferences, setPreferences] = useState<UserPreferences | null>(null);
  useEffect(() => {
    let active = true;
    function refresh() {
      loadPreferences().then((value) => { if (active) setPreferences(value); }).catch(() => {});
    }
    function onChange(_changes: Record<string, chrome.storage.StorageChange>, area: string) {
      if (area === "local") refresh();
    }
    refresh();
    chrome.storage.onChanged.addListener(onChange);
    return () => {
      active = false;
      chrome.storage.onChanged.removeListener(onChange);
    };
  }, []);
  return preferences;
}
