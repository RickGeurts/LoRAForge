import type { Metadata } from "next";
import { DM_Mono, Inter, Manrope } from "next/font/google";
import "./globals.css";
import { Sidebar } from "@/components/sidebar";
import { ThemeSwitch } from "@/components/theme-switch";
import { THEME_INIT_SCRIPT } from "@/lib/theme";
import { getProjectScope } from "@/lib/active-project";

// Clearwater type: Inter for body text, Manrope for headings, DM Mono for
// hashes, identifiers and figures.
const inter = Inter({
  variable: "--font-inter",
  subsets: ["latin"],
});

const manrope = Manrope({
  variable: "--font-manrope",
  subsets: ["latin"],
});

const dmMono = DM_Mono({
  variable: "--font-dm-mono",
  subsets: ["latin"],
  weight: ["400", "500"],
});

export const metadata: Metadata = {
  title: "LoRA Forge",
  description:
    "Local-first regulatory AI workflow builder for bank resolution use cases.",
};

export default async function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  const { projects, active } = await getProjectScope();
  return (
    <html
      lang="en"
      className={`${inter.variable} ${manrope.variable} ${dmMono.variable} h-full antialiased`}
      // The theme script adds "dark" before React hydrates.
      suppressHydrationWarning
    >
      <head>
        <script dangerouslySetInnerHTML={{ __html: THEME_INIT_SCRIPT }} />
      </head>
      <body className="min-h-full flex">
        <Sidebar projects={projects} activeProjectId={active?.id ?? null} />
        <main className="flex-1 min-h-screen overflow-y-auto">{children}</main>
        <ThemeSwitch />
      </body>
    </html>
  );
}
