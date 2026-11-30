import { useEffect } from "react";

export default function DetailsHeader({ onBack, title }: { onBack: () => void; title: string }) {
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
      <h2 className="details-title">{title}</h2>
    </header>
  );
}
