import { useEffect, useState } from "react";
import { loadPreferences, type UserPreferences } from "../settings";

type ValidationScoreProps = {
  score: number | null;
  passed: boolean | undefined;
  promptTypes?: string[];
};

// The Validator's score as ten square cells, filled up to the score, with the acceptance score it was judged against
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
  const status = value === null ? "not scored"
    : preferenceError ? "preference unavailable"
    : preferences === null ? "loading…"
    : threshold === null ? (passed ? "passed validation" : "did not pass validation")
    : meetsScore ? "meets acceptance score" : "below acceptance score";
  const thresholdLabel = preferences === null ? null
    : threshold !== null ? `acceptance ${threshold}/10${preferences.validatorPassScore === null ? " (auto)" : ""}`
    : "auto · recorded result";

  return (
    <div className="validator-score" role="img" aria-label={value === null
      ? "No validation score available"
      : `Validation score ${value} out of 10. ${status}.${thresholdLabel ? ` ${thresholdLabel}.` : ""}`}>
      <div className="split"><span className="b num">{value === null ? "—" : `${value}/10`}</span><span>{status}</span></div>
      <div className="validator-score-bar" aria-hidden="true">
        {Array.from({ length: 10 }, (_, index) => <span key={index} className={value !== null && index < value ? "on" : ""} />)}
      </div>
      {thresholdLabel && <span className="meta">{thresholdLabel}</span>}
    </div>
  );
}
