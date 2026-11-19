import type { ReactNode } from "react";
import type { Rating } from "@/lib/api/client";

const RATING_STYLE: Record<Rating, string> = {
  Red: "border-red/70 bg-red-bg text-red",
  Amber: "border-amber/70 bg-amber-bg text-amber",
  Green: "border-green/70 bg-green-bg text-green",
};

/** The left rule of a card tied to a rating: reinforcement only, the chip carries the word. */
export const RATING_RULE: Record<Rating, string> = {
  Red: "before:bg-red",
  Amber: "before:bg-amber",
  Green: "before:bg-green",
};

/** The rating always shows its word; colour only reinforces it. */
export function RatingChip({ rating }: { rating: Rating }) {
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-md border px-2 py-0.5 text-xs font-bold tracking-wide uppercase ${RATING_STYLE[rating]}`}>
      <span aria-hidden className="size-1.5 rounded-full bg-current" />
      {rating}
    </span>
  );
}

type Tone = "neutral" | "accent" | "good" | "warn" | "bad";

const TONE_STYLE: Record<Tone, string> = {
  neutral: "border-line-strong/70 bg-raised text-muted",
  accent: "border-accent/50 bg-accent/10 text-accent",
  good: "border-green/50 bg-green-bg text-green",
  warn: "border-amber/50 bg-amber-bg text-amber",
  bad: "border-red/50 bg-red-bg text-red",
};

export function Badge({ children, tone = "neutral", title }: { children: ReactNode; tone?: Tone; title?: string }) {
  return (
    <span title={title} className={`inline-flex items-center rounded-md border px-2 py-0.5 text-xs font-medium whitespace-nowrap print:whitespace-normal ${TONE_STYLE[tone]}`}>
      {children}
    </span>
  );
}

export function ErrorNote({ message }: { message: string | null }) {
  if (!message) return null;
  return (
    <p role="alert" className="flex gap-2 rounded-md border border-red/50 bg-red-bg px-3 py-2 text-sm text-red">
      <span aria-hidden className="font-bold">!</span>
      <span>{message}</span>
    </p>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="rounded-xl border border-dashed border-line-strong/70 bg-surface/50 px-4 py-10 text-center text-sm text-muted">{children}</p>;
}

export function Spinner({ label }: { label: string }) {
  return (
    <span role="status" className="inline-flex items-center gap-2 text-sm text-muted">
      <span aria-hidden className="size-3.5 animate-spin rounded-full border-2 border-muted border-t-transparent" />
      {label}
    </span>
  );
}

export function SectionTitle({ children, aside, description }: { children: ReactNode; aside?: ReactNode; description?: ReactNode }) {
  return (
    <div className="mb-4 flex flex-wrap items-end justify-between gap-3">
      <div className="grid gap-1">
        <h2 className="font-serif text-2xl font-semibold tracking-tight">{children}</h2>
        {description && <p className="text-sm text-muted">{description}</p>}
      </div>
      {aside}
    </div>
  );
}

/** A small decorative chevron for disclosures and list rows. */
export function Chevron({ className = "" }: { className?: string }) {
  return (
    <svg aria-hidden viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round"
         strokeLinejoin="round" className={`size-4 shrink-0 ${className}`}>
      <path d="m6 4 4 4-4 4" />
    </svg>
  );
}
