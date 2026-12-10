import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import "./ExpandableText.css";

export default function ExpandableText({ children }: { children: ReactNode }) {
  const box = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const [long, setLong] = useState(false);

  useLayoutEffect(() => {
    const element = box.current;
    if (element && !open) setLong(element.scrollHeight > element.clientHeight + 1);
  }, [children, open]);

  return <div className="expandable">
    <div ref={box} className={open ? undefined : long ? "expandable-clamp expandable-fade" : "expandable-clamp"}>{children}</div>
    {long && <button type="button" className="link" aria-expanded={open} onClick={() => setOpen((value) => !value)}>
      {open ? "show less" : "show more"}
    </button>}
  </div>;
}
