import type { Metadata } from "next";

export const metadata: Metadata = { title: "Evaluations · RiskNode" };

export default function EvalsLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return children;
}
