import { useEffect, useState } from "react";
import { loadPreferences, type UserPreferences } from "../settings";

type ValidationScoreProps = {
  score: number | null;
  passed: boolean | undefined;
  promptTypes?: string[] | undefined;
};

export default function ValidationScore({ score, passed, promptTypes }: ValidationScoreProps) {
  const [preferences, setPreferences] = useState<UserPreferences | null>(null);
  const [preferenceError, setPreferenceError] = useState(false);

  useEffect(() => {
    let active = true;
    loadPreferences()
      .then((value) => { if (active) setPreferences(value); })
      .catch(() => { if (active) setPreferenceError(true); });
    return () => { active = false; };
  }, []);

  const value = score !== null && Number.isFinite(score) && score >= 0 && score <= 10 ? score : null;
  const automaticScore = promptTypes?.length
    ? (promptTypes.some((type) => type === "code" || type === "security") ? 7 : 6)
    : null;
  const threshold = preferences?.validatorPassScore ?? automaticScore;
  const meetsScore = value !== null && preferences !== null
    && (threshold === null ? passed === true : value >= threshold);
  const color = value === null || preferences === null ? "#64748b" : meetsScore ? "#25834a" : "#9a6211";
  const recordedOutcome = passed === undefined ? null : passed ? "Passed" : "Did not pass";
  const status = value === null ? "Not scored"
    : preferenceError ? "Preference unavailable"
    : preferences === null ? "Loading preference…"
    : threshold === null ? recordedOutcome ?? "No recorded outcome"
    : meetsScore ? "Meets acceptance score" : "Below acceptance score";
  const thresholdLabel = preferences === null ? null
    : threshold !== null ? `Acceptance ${threshold}/10${preferences.validatorPassScore === null ? " (auto)" : ""}`
    : null;
  const showRecordedOutcome = recordedOutcome !== null && status !== recordedOutcome;

  return (
    <div className="validator-score" role="img" aria-label={[
      value === null ? "No validation score available" : `Validation score ${value} out of 10`,
      status, showRecordedOutcome ? `Recorded outcome: ${recordedOutcome}` : null, thresholdLabel,
    ].filter(Boolean).join(". ")}>
      <div className="validator-score-ring" aria-hidden="true"
        style={{ color, background: `conic-gradient(${color} ${(value ?? 0) * 10}%, #dce7e0 0)` }}>
        <span><strong>{value ?? "—"}</strong>{value !== null && <small>/10</small>}</span>
      </div>
      <div className="validator-score-copy">
        <span>Quality score{showRecordedOutcome && ` · ${recordedOutcome}`}</span>
        <strong>{status}</strong>
        {thresholdLabel && <span>{thresholdLabel}</span>}
      </div>
    </div>
  );
}
