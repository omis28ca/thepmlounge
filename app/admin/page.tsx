import type { Metadata } from "next";
import { AdminGate } from "../components/AdminGate";

export const metadata: Metadata = {
  title: "Studio Console",
  description: "Private owner console for Zoom Black Magic Radio.",
  robots: {
    index: false,
    follow: false,
  },
};

export default function AdminPage() {
  return <AdminGate />;
}
