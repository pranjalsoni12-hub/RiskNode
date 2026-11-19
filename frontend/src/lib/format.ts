/** "INR 50,00,000" (lakh grouping for rupees) or "USD 5,000,000": the same format the requisitions use. */
export function formatAmount(amount: number | null | undefined, currency: string | null | undefined): string | null {
  if (amount === null || amount === undefined || !Number.isFinite(amount)) return null;
  const code = (currency ?? "").toUpperCase();
  const digits = new Intl.NumberFormat(code === "INR" ? "en-IN" : "en-US", {
    maximumFractionDigits: 2, minimumFractionDigits: Number.isInteger(amount) ? 0 : 2,
  }).format(amount);
  return code ? `${code} ${digits}` : digits;
}
