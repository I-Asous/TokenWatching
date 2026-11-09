import "chart.js/auto";
import { useEffect, useState } from "react";
import { Doughnut } from "react-chartjs-2";
import { loadPreferences, type UserPreferences } from "../settings";

type ValidationScoreProps = {
  score: number | null;
  passed: boolean | undefined;
  promptTypes?: string[];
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
  const color = value === null || preferences === null ? "#94a3b8" : meetsScore ? "#25834a" : "#b77916";
  const status = value === null ? "Not scored"
    : preferenceError ? "Preference unavailable"
    : preferences === null ? "Loading preference…"
    : threshold === null ? (passed ? "Passed validation" : "Did not pass validation")
    : meetsScore ? "Meets acceptance score" : "Below acceptance score";
  const thresholdLabel = preferences === null ? null
    : preferences.validatorPassScore !== null ? `Current acceptance score: ${threshold} / 10`
    : threshold !== null ? `Automatic acceptance score: ${threshold} / 10`
    : "Automatic · recorded validation result";

  return (
    <div className={`validator-score${meetsScore ? " validator-score-met" : ""}`}>
      <div className="validator-score-chart" role="img" aria-label={value === null
        ? "No validation score available"
        : `Validation score ${value} out of 10. ${status}.${thresholdLabel ? ` ${thresholdLabel}.` : ""}`}>
        <Doughnut
          aria-hidden="true"
          data={{ datasets: [{
            data: value === null ? [0, 10] : [value, 10 - value],
            backgroundColor: [color, "#e8edf0"],
            borderWidth: 0,
            borderRadius: 4,
          }] }}
          options={{
            cutout: "80%",
            responsive: true,
            maintainAspectRatio: false,
            plugins: { legend: { display: false }, tooltip: { enabled: false } },
          }}
        />
        <div className="validator-score-value" aria-hidden="true">
          <strong style={{ color }}>{value ?? "—"}</strong>
          <span>{value === null ? "No score" : "/ 10"}</span>
        </div>
      </div>
      <div className="validator-score-copy">
        <span className="validator-score-label">Quality score</span>
        <strong>{status}</strong>
        {thresholdLabel && <span>{thresholdLabel}</span>}
      </div>
    </div>
  );
}
