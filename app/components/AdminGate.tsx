"use client";

import { useCallback, useEffect, useState } from "react";
import { AdminConsole } from "./AdminConsole";
import { AdminLogin } from "./AdminLogin";

const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "/api";

export function AdminGate() {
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
    return <AdminLogin onSuccess={() => setAuthenticated(true)} />;
  }
  return <AdminConsole onLogout={() => setAuthenticated(false)} />;
}
