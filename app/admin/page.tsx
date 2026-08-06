import type { Metadata } from "next";
import { AdminGate } from "../components/AdminGate";
import { getStationBranding } from "../lib/branding";

const branding = getStationBranding();

export const metadata: Metadata = {
  title: "Studio Console",
  description: `Private owner console for ${branding.name} Radio.`,
  robots: {
    index: false,
    follow: false,
  },
};

export default function AdminPage() {
  return <AdminGate stationName={branding.name} initials={branding.initials} />;
}
