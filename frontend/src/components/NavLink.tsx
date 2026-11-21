"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

/** A header link that marks the current page. */
export function NavLink({ href, children }: { href: string; children: React.ReactNode }) {
  const active = usePathname() === href;
  return (
    <Link href={href} aria-current={active ? "page" : undefined}
          className={`rounded px-1 text-sm font-medium underline-offset-4 hover:text-ink hover:underline ${active ? "text-ink" : "text-muted"}`}>
      {children}
    </Link>
  );
}
