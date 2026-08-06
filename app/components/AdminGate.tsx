"use client";

import { useCallback, useEffect, useState } from "react";
import { AdminConsole } from "./AdminConsole";
import { AdminLogin } from "./AdminLogin";

const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "/api";

type AdminGateProps = {
  stationName: string;
  initials: string;
};

export function AdminGate({ stationName, initials }: AdminGateProps) {
  // Defaults to the login view: it's what a signed-out visitor should see,
  // and it's the only variant that's meaningful to server-render, since
  // proving an existing session is valid always requires a client fetch.
  const [authenticated, setAuthenticated] = useState(false);

  const checkSession = useCallback(async () => {
    try {
      const response = await fetch(`${API_URL}/admin/me`, { cache: "no-store" });
      if (response.ok) setAuthenticated(true);
    } catch {
      // Stay on the login view; the visitor can retry by signing in.
    }
  }, []);

  useEffect(() => {
    const timer = window.setTimeout(() => void checkSession(), 0);
    return () => window.clearTimeout(timer);
  }, [checkSession]);

  if (!authenticated) {
    return (
      <AdminLogin stationName={stationName} onSuccess={() => setAuthenticated(true)} />
    );
  }
  return (
    <AdminConsole
      stationName={stationName}
      initials={initials}
      onLogout={() => setAuthenticated(false)}
    />
  );
}
