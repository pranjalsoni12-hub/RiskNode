"use client";

import type { MatterProfile } from "@/lib/api/client";
import { formatAmount } from "@/lib/format";
import { DEAL_TYPES, FORMATS, PROFILE_FLAGS } from "@/lib/labels";

export const DEFAULT_PROFILE: MatterProfile = {
  deal_type: null,
  side: "buy",
  stake: null,
  process: null,
  report_format: "full",
  materiality_amount: null,
  currency: null,
  lookback_years: 3,
  listed_target: false,
  foreign_investment: false,
  regulated_sector: false,
  manufacturing: false,
  government_business: false,
  export_unit: false,
  wi_insurance: false,
};

function Select<T extends string>({ id, label, value, options, onChange, blank }: {
  id: string; label: string; value: T | null | undefined; options: Record<T, string>;
  onChange: (v: T | null) => void; blank?: string;
}) {
  return (
    <div>
      <label htmlFor={id} className="label">{label}</label>
      <select id={id} className="field" value={value ?? ""} onChange={(e) => onChange((e.target.value || null) as T | null)}>
        {blank !== undefined && <option value="">{blank}</option>}
        {(Object.entries(options) as [T, string][]).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
      </select>
    </div>
  );
}

/** The deal profile from scoping: it decides which checklist items apply and frames requisitions. */
export function ProfileFields({ value, onChange, idPrefix = "profile" }: {
  value: MatterProfile; onChange: (p: MatterProfile) => void; idPrefix?: string;
}) {
  const set = <K extends keyof MatterProfile>(key: K, v: MatterProfile[K]) => onChange({ ...value, [key]: v });
  return (
    <div className="grid gap-5">
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Select id={`${idPrefix}-deal`} label="Deal type" value={value.deal_type} options={DEAL_TYPES} blank="From the agreement"
                onChange={(v) => set("deal_type", v)} />
        <Select id={`${idPrefix}-side`} label="Side" value={value.side} options={{ buy: "Buy-side", vendor: "Vendor DD" }}
                onChange={(v) => set("side", v ?? "buy")} />
        <Select id={`${idPrefix}-stake`} label="Stake" value={value.stake} options={{ minority: "Minority", majority: "Majority" }}
                blank="Not set" onChange={(v) => set("stake", v)} />
        <Select id={`${idPrefix}-process`} label="Process" value={value.process} options={{ bid: "Competitive bid", exclusive: "Exclusive" }}
                blank="Not set" onChange={(v) => set("process", v)} />
      </div>
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <div>
          <label htmlFor={`${idPrefix}-materiality`} className="label">Materiality threshold</label>
          <input id={`${idPrefix}-materiality`} className="field tabular-nums" type="number" min={0} inputMode="decimal" placeholder="e.g. 5000000"
                 aria-describedby={`${idPrefix}-materiality-hint`} value={value.materiality_amount ?? ""}
                 onChange={(e) => set("materiality_amount", e.target.value === "" ? null : Number(e.target.value))} />
          <p id={`${idPrefix}-materiality-hint`} className="mt-1.5 text-xs text-muted tabular-nums" aria-live="polite">
            {formatAmount(value.materiality_amount, value.currency) ?? "Named in the material-contracts request"}
          </p>
        </div>
        <div>
          <label htmlFor={`${idPrefix}-currency`} className="label">Currency</label>
          <input id={`${idPrefix}-currency`} className="field uppercase" maxLength={3} placeholder="INR" value={value.currency ?? ""}
                 onChange={(e) => set("currency", e.target.value.toUpperCase() || null)} />
        </div>
        <div>
          <label htmlFor={`${idPrefix}-lookback`} className="label">Look-back (years)</label>
          <input id={`${idPrefix}-lookback`} className="field" type="number" min={1} max={30} value={value.lookback_years ?? 3}
                 onChange={(e) => set("lookback_years", Math.max(1, Number(e.target.value) || 3))} />
        </div>
        <Select id={`${idPrefix}-format`} label="Report format" value={value.report_format} options={FORMATS}
                onChange={(v) => set("report_format", v ?? "full")} />
      </div>
      <fieldset>
        <legend className="label">Applies to this target</legend>
        <div className="flex flex-wrap gap-2">
          {(Object.entries(PROFILE_FLAGS) as [keyof typeof PROFILE_FLAGS, string][]).map(([key, label]) => (
            <label key={key} className={`inline-flex cursor-pointer items-center gap-2 rounded-md border px-3 py-1.5 text-sm transition-colors ${
              value[key] ? "border-accent/70 bg-accent/10 text-ink" : "border-line-strong bg-raised text-muted hover:border-line-hover hover:text-ink"}`}>
              <input type="checkbox" className="size-4 accent-accent" checked={Boolean(value[key])}
                     onChange={(e) => set(key, e.target.checked)} />
              {label}
            </label>
          ))}
        </div>
      </fieldset>
    </div>
  );
}
