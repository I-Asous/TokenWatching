type ValidationScoreProps = {
  score: number | null;
  passed: boolean | undefined;
};

// The Validator's score as ten square cells, filled up to the score
export default function ValidationScore({ score, passed }: ValidationScoreProps) {
  const value = score !== null && Number.isFinite(score) && score >= 0 && score <= 10 ? score : null;
  const status = value === null ? "not scored" : passed ? "passed validation" : "did not pass validation";

  return (
    <div className="validator-score" role="img" aria-label={value === null
      ? "No validation score available"
      : `Validation score ${value} out of 10. ${status}.`}>
      <div className="split"><span className="b num">{value === null ? "—" : `${value}/10`}</span><span>{status}</span></div>
      <div className="validator-score-bar" aria-hidden="true">
        {Array.from({ length: 10 }, (_, index) => <span key={index} className={value !== null && index < value ? "on" : ""} />)}
      </div>
    </div>
  );
}
