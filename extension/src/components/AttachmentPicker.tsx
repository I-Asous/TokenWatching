import { useRef, type ChangeEvent } from "react";

function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

// "PDF" for meeting-notes.pdf; "File" when the name has no short extension
function fileKind(name: string): string {
  const dot = name.lastIndexOf(".");
  const ext = dot > 0 ? name.slice(dot + 1) : "";
  return ext && ext.length <= 5 ? ext.toUpperCase() : "File";
}

// The paperclip in the composer's footer that opens the file picker
export function AttachButton({ disabled, onPick }: { disabled: boolean; onPick: (picked: File[]) => void }) {
  const input = useRef<HTMLInputElement>(null);

  function picked(event: ChangeEvent<HTMLInputElement>) {
    const chosen = Array.from(event.target.files ?? []);
    // cleared so picking the same file again after removing it still fires a change
    event.target.value = "";
    if (chosen.length) onPick(chosen);
  }

  return <>
    <input ref={input} type="file" multiple hidden onChange={picked} />
    <button type="button" className="composer-attach" disabled={disabled}
      aria-label="Attach files" title="Attach files. The optimizer sees their names; attach them in your chat too."
      onClick={() => input.current?.click()}>
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <path d="M21 11.5l-8.6 8.6a5 5 0 01-7.1-7.1l8.6-8.6a3.3 3.3 0 014.7 4.7l-8.6 8.6a1.7 1.7 0 01-2.4-2.4l7.9-7.9" />
      </svg>
    </button>
  </>;
}

type AttachmentChipsProps = {
  files: File[];
  // the backend's reason a file was refused, by its index in files
  errors: Record<number, string>;
  disabled: boolean;
  onRemove: (index: number) => void;
};

// The files attached to the next prompt, shown at the top of the composer, each removable, with the reason any
// one was refused under it. Files are uploaded when the prompt is sent, so removing one never leaves it in storage
export default function AttachmentChips({ files, errors, disabled, onRemove }: AttachmentChipsProps) {
  if (!files.length) return null;
  return <ul className="attachment-list">
    {files.map((file, index) => (
      <li key={`${file.name}-${file.size}-${file.lastModified}`}
        className={errors[index] ? "attachment has-error" : "attachment"}>
        <svg className="attachment-icon" viewBox="0 0 24 24" aria-hidden="true">
          <path d="M14 3H7a2 2 0 00-2 2v14a2 2 0 002 2h10a2 2 0 002-2V8z" />
          <path d="M14 3v5h5" />
        </svg>
        <span className="attachment-text">
          <span className="attachment-name" title={file.name}>{file.name}</span>
          <span className="attachment-meta">{fileKind(file.name)} · {formatSize(file.size)}</span>
        </span>
        <button type="button" className="attachment-remove" disabled={disabled} aria-label={`Remove ${file.name}`}
          onClick={() => onRemove(index)}>
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18" /></svg>
        </button>
        {errors[index] && <small className="attachment-error" role="alert">{errors[index]}</small>}
      </li>
    ))}
  </ul>;
}
