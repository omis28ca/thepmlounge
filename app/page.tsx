import { PublicPlayer } from "./components/PublicPlayer";
import { getStationBranding, splitBrandWordmark } from "./lib/branding";

export default function Home() {
  const adminUrl = process.env.NEXT_PUBLIC_ADMIN_URL ?? "/admin";
  const branding = getStationBranding();
  const wordmark = splitBrandWordmark(branding.name);
  const streamUrl = process.env.PUBLIC_STREAM_URL || "/stream";

  return (
    <main className="public-site">
      <nav className="public-nav" aria-label="Primary navigation">
        <a
          className="brand-lockup"
          href="#top"
          aria-label={`${branding.name} home`}
        >
          {wordmark.lead ? `${wordmark.lead} ` : ""}
          <span>{wordmark.accent}</span>
        </a>
        <div className="public-nav-actions">
          <a className="owner-link" href={adminUrl}>
            Owner login
          </a>
          <a className="nav-cta" href="#listen">
            Tune in now
          </a>
        </div>
      </nav>


      <section className="player-section public-section" id="listen">
        <div className="public-container">
          <p className="section-label">Now Playing</p>
          <h2 className="section-title">
            Live <em>on the air</em>
          </h2>
          <PublicPlayer
            stationName={branding.name}
            genreTag={branding.genre}
            initialStreamUrl={streamUrl}
          />
        </div>
      </section>

   

      <footer className="public-footer">
        <a className="footer-logo" href="#top">
          {wordmark.lead ? `${wordmark.lead} ` : ""}
          <em>{wordmark.accent}</em>
        </a>
        <p>{branding.genre}</p>
        <small>
          © {new Date().getFullYear()} {branding.name} Radio
        </small>
      </footer>
    </main>
  );
}
