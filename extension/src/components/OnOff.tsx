export default function OnOff({ label, value, onChange }: {
  label: string;
  value: boolean;
  onChange: (value: boolean) => void;
}) {
  return <div className="seg" role="group" aria-label={label}>
    <button type="button" aria-pressed={value} onClick={() => onChange(true)}>On</button>
    <button type="button" aria-pressed={!value} onClick={() => onChange(false)}>Off</button>
  </div>;
}
