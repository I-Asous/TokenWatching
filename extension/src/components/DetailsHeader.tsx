import { useEffect } from "react";

export default function DetailsHeader({ onBack }: { onBack: () => void }) {
  useEffect(() => {
    function closeOnEscape(event: KeyboardEvent) {
      if (event.key === "Escape") onBack();
    }
    document.addEventListener("keydown", closeOnEscape);
    return () => document.removeEventListener("keydown", closeOnEscape);
  }, [onBack]);

  return (
    <header className="details-toolbar">
      <button type="button" className="details-back-button" onClick={onBack}>Back</button>
    </header>
  );
}
