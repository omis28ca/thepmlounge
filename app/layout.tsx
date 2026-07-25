import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  metadataBase: new URL("https://zoomblackmagic.com"),
  title: {
    default: "Zoom Black Magic",
    template: "%s · Zoom Black Magic",
  },
  description:
    "Soulful sounds, smooth grooves, and timeless jazz—streaming straight from the heart of the late-night hour.",
  openGraph: {
    title: "Zoom Black Magic",
    description:
      "Handpicked jazz, soul, and the smooth in-between. On air all night long.",
    type: "website",
    siteName: "Zoom Black Magic",
    images: [
      {
        url: "/og.png",
        width: 1731,
        height: 909,
        alt: "Zoom Black Magic — on air all night long",
      },
    ],
  },
  twitter: {
    card: "summary_large_image",
    title: "Zoom Black Magic",
    description:
      "Handpicked jazz, soul, and the smooth in-between. On air all night long.",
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
