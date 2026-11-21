import type { Metadata } from "next";
import { Inter, Source_Serif_4 } from "next/font/google";
import Image from "next/image";
import Link from "next/link";
import { NavLink } from "@/components/NavLink";
import "./globals.css";

const inter = Inter({ variable: "--font-inter", subsets: ["latin"] });
const serif = Source_Serif_4({ variable: "--font-source-serif", subsets: ["latin"] });

export const metadata: Metadata = {
  title: "RiskNode",
  description: "The only self-improving due diligence associate you actually need.",
  icons: { icon: "/favicon.ico", apple: "/apple-touch-icon.png" },
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body className={`${inter.variable} ${serif.variable} antialiased`}>
        <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:top-2 focus:left-2 focus:z-50 btn-secondary">
          Skip to content
        </a>
        <header className="sticky top-0 z-40 border-b border-line bg-canvas/85 backdrop-blur-md print:hidden">
          <div className="mx-auto flex h-16 max-w-6xl items-center justify-between px-4 sm:px-6">
            <Link href="/" aria-label="RiskNode home" className="inline-flex rounded">
              <Image src="/logo.png" alt="RiskNode" width={150} height={34} priority />
            </Link>
            <div className="flex items-center gap-5">
              <span className="hidden text-xs font-medium tracking-[0.12em] text-muted uppercase sm:inline">Due diligence workspace</span>
              <nav aria-label="Main">
                <NavLink href="/evals">Evaluations</NavLink>
              </nav>
            </div>
          </div>
        </header>
        <main id="main" className="mx-auto max-w-6xl px-4 py-10 sm:px-6 print:max-w-none print:p-0">
          {children}
        </main>
        <footer className="border-t border-line print:mt-6">
          <div className="mx-auto max-w-6xl px-4 py-6 text-xs text-muted sm:px-6">
            RiskNode prepares a first-pass review for qualified counsel. Not legal advice.
          </div>
        </footer>
      </body>
    </html>
  );
}
