import { useEffect, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';

const RULES = [
  (password: string) => password.length >= 12,
  (password: string) => /[a-z]/.test(password),
  (password: string) => /[A-Z]/.test(password),
  (password: string) => /[^A-Za-z0-9\s]/.test(password),
];

function PasswordStrength({ children }: { children: ReactNode }) {
  const formArea = useRef<HTMLDivElement>(null);
  const [barSpot] = useState(() => document.createElement('div'));
  const [password, setPassword] = useState<string | null>(null);

  useEffect(() => {
    const area = formArea.current;
    if (!area) return;

    const readPassword = () => {
      const field = area.querySelector('.cl-formField__password');
      const input = field?.querySelector<HTMLInputElement>('input[name="password"]');
      const row = field?.closest('.cl-formFieldRow') ?? field;
      if (row && row.nextElementSibling !== barSpot) row.after(barSpot);
      setPassword(input ? input.value : null);
    };
    const observer = new MutationObserver(readPassword);
    observer.observe(area, { childList: true, subtree: true });
    area.addEventListener('input', readPassword);
    readPassword();

    return () => {
      observer.disconnect();
      area.removeEventListener('input', readPassword);
      barSpot.remove();
    };
  }, [barSpot]);

  const hasSpace = password !== null && /\s/.test(password);
  const rulesMet = password === null || hasSpace ? 0 : RULES.filter((rule) => rule(password)).length;
  const strength = rulesMet / RULES.length;
  const level = strength === 1 ? 'strong' : strength >= 0.5 ? 'medium' : 'weak';

  const bar = (
    <div className="password-strength">
      <div className="password-strength-track">
        <div className={`password-strength-fill ${level}`} style={{ width: `${strength * 100}%` }} />
      </div>
      <div className="password-strength-labels">
        <span>Weak</span>
        <span>Strong</span>
      </div>
      <small>
        {hasSpace
          ? 'Spaces and tabs are not allowed.'
          : '12+ characters, with an uppercase letter, a lowercase letter and a special character.'}
      </small>
    </div>
  );

  return (
    <>
      <div ref={formArea}>{children}</div>
      {password !== null && createPortal(bar, barSpot)}
    </>
  );
}

export default PasswordStrength;
