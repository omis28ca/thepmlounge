// Server-only: reads plain (non-NEXT_PUBLIC_) env vars, so station text stays
// configurable per deployment via docker-compose `environment:` and a
// container restart - no rebuild needed. Client components never import this
// directly; a server component reads it and passes the result down as props.

export type StationBranding = {
  name: string;
  genre: string;
  description: string;
  tagline: string;
  domain: string;
  initials: string;
};

function deriveInitials(name: string): string {
  const words = name.split(/\s+/).filter(Boolean);
  const initials = words.map((word) => word[0]?.toUpperCase() ?? "").join("");
  return (initials || name.slice(0, 3).toUpperCase()).slice(0, 4);
}

export function getStationBranding(): StationBranding {
  const name = process.env.STATION_NAME || "Zoom Black Magic";
  return {
    name,
    genre: process.env.STATION_GENRE || "Jazz Soul R&B",
    description: process.env.STATION_DESCRIPTION || "Zoom Black Magic Radio",
    tagline: process.env.STATION_TAGLINE || "On Air. All Night Long.",
    domain: process.env.PUBLIC_DOMAIN || "zoomblackmagic.com",
    initials: process.env.STATION_INITIALS || deriveInitials(name),
  };
}

// Splits "The PM Lounge" into { lead: "The PM", accent: "Lounge" } so the
// last word can be styled distinctly, matching the original two-tone
// wordmark treatment without hardcoding any particular station's name.
export function splitBrandWordmark(name: string): { lead: string; accent: string } {
  const words = name.split(/\s+/).filter(Boolean);
  if (words.length <= 1) return { lead: "", accent: name };
  return { lead: words.slice(0, -1).join(" "), accent: words[words.length - 1] };
}
