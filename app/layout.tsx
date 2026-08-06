import type { Metadata } from "next";
import "./globals.css";
import { getStationBranding } from "./lib/branding";

const branding = getStationBranding();

export const metadata: Metadata = {
  metadataBase: new URL(`https://${branding.domain}`),
  title: {
    default: branding.name,
    template: `%s · ${branding.name}`,
  },
  description: branding.description,
  openGraph: {
    title: branding.name,
    description: branding.description,
    type: "website",
    siteName: branding.name,
    images: [
      {
        url: "/og.png",
        width: 1731,
        height: 909,
        alt: `${branding.name} — ${branding.tagline}`,
      },
    ],
  },
  twitter: {
    card: "summary_large_image",
    title: branding.name,
    description: branding.description,
    images: ["/og.png"],
  },
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
