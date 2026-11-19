"use client";

import { type ReactNode, useEffect, useRef } from "react";

/** A side panel on the native <dialog>, like Dialog: focus trapping, Escape to close, inert background. */
export function Drawer({ open, onClose, title, description, children, footer }: {
  open: boolean; onClose: () => void; title: string; description?: ReactNode; children: ReactNode; footer?: ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    if (open && !dialog.open) dialog.showModal();
    if (!open && dialog.open) dialog.close();
  }, [open]);
  return (
    <dialog ref={ref} onClose={onClose} aria-label={title}
            className="mt-0 mr-0 mb-0 ml-auto h-dvh max-h-dvh w-[min(44rem,100vw)] max-w-none border-l border-line bg-surface p-0 text-ink shadow-pop backdrop:bg-black/70 backdrop:backdrop-blur-[2px]">
      <div className="flex h-full flex-col">
        <header className="flex items-start justify-between gap-4 border-b border-line px-5 py-4">
          <div className="grid gap-1">
            <h2 className="font-serif text-xl font-semibold tracking-tight">{title}</h2>
            {description && <p className="text-sm text-muted">{description}</p>}
          </div>
          <button type="button" className="btn-secondary h-8 px-3" onClick={onClose}>Close</button>
        </header>
        <div className="grid flex-1 content-start gap-5 overflow-y-auto p-5">{children}</div>
        {footer && <footer className="flex flex-wrap items-center justify-end gap-2 border-t border-line px-5 py-3.5">{footer}</footer>}
      </div>
    </dialog>
  );
}
