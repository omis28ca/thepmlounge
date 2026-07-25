import type { Metadata } from "next";
import { AdminConsole } from "../components/AdminConsole";

export const metadata: Metadata = {
  title: "Studio Console",
  description: "Private owner console for Zoom Black Magic Radio.",
  robots: {
    index: false,
    follow: false,
  },
};

export default function AdminPage() {
  return <AdminConsole />;
}
