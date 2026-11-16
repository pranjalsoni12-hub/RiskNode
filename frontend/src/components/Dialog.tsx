"use client";

import { type ReactNode, useEffect, useRef } from "react";

/** A modal on the native <dialog>: focus trapping, Escape to close and inert background for free. */
export function Dialog({ open, onClose, title, children }: {
  open: boolean; onClose: () => void; title: string; children: ReactNode;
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
            className="m-auto w-[min(34rem,calc(100vw-2rem))] rounded-xl border border-line bg-surface p-0 text-ink shadow-pop backdrop:bg-black/70 backdrop:backdrop-blur-[2px]">
      <h2 className="border-b border-line px-5 py-4 font-serif text-lg font-semibold tracking-tight">{title}</h2>
      <div className="grid gap-4 p-5">{children}</div>
    </dialog>
  );
}
