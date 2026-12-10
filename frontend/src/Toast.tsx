import { useEffect } from "react";
import { createPortal } from "react-dom";

export function Toast({ message, onDismiss, className }: {
  message: string;
  onDismiss: () => void;
  className?: string;
}) {
  useEffect(() => {
    if (!message) return;
    const timeout = window.setTimeout(onDismiss, 2500);
    return () => window.clearTimeout(timeout);
  }, [message, onDismiss]);

  if (typeof document === "undefined") return null;
  return createPortal(<div className={className ? `toast ${className}` : "toast"} role="status">{message}</div>, document.body);
}
