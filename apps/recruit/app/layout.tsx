import type { Metadata } from "next";
import { Plus_Jakarta_Sans, Space_Grotesk } from "next/font/google";
import "./globals.css";

// The PYFAC site's own type: Plus Jakarta Sans for reading, Space Grotesk for titles and numbers.
const jakartaSans = Plus_Jakarta_Sans({ variable: "--font-jakarta-sans", subsets: ["latin"] });
const spaceGrotesk = Space_Grotesk({ variable: "--font-space-grotesk", subsets: ["latin"] });

export const metadata: Metadata = {
  title: "PYFAC 12 · Talent",
  robots: { index: false, follow: false },
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html className={`${jakartaSans.variable} ${spaceGrotesk.variable}`} lang="en">
      <body className="antialiased">{children}</body>
    </html>
  );
}
