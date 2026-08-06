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

      <section className="hero" id="top">
        <span className="floating-note note-one" aria-hidden="true">♪</span>
        <span className="floating-note note-two" aria-hidden="true">♫</span>
        <span className="floating-note note-three" aria-hidden="true">♩</span>
        <span className="floating-note note-four" aria-hidden="true">♬</span>
        <div className="record-halo" aria-hidden="true">
          <span className="record-label">{branding.initials}</span>
        </div>
        <div className="hero-copy">
          <div className="hero-tag">{branding.tagline}</div>
          <h1>
            {wordmark.lead ? `${wordmark.lead} ` : ""}
            <span>{wordmark.accent}</span>
          </h1>
          <p>{branding.description}</p>
          <a className="hero-cta" href="#listen">
            <span className="pulse-dot" aria-hidden="true" />
            Tune in now
          </a>
        </div>
      </section>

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

      <section className="about-section public-section" id="about">
        <div className="public-container">
          <p className="section-label">Welcome</p>
          <h2 className="section-title">
            A little <em>{wordmark.accent.toLowerCase()}</em>
          </h2>
          <div className="about-copy">
            <p>
              There&apos;s something magical about the way a saxophone
              breathes, the way a bassline walks, the way a soul vocal lingers
              in the air long after the last note.{" "}
              <em>That&apos;s what we&apos;re about.</em>
            </p>
            <p>
              {branding.name} is your home for {branding.genre}, a warm
              corner of the internet for grown folks, dreamers, and anyone
              who appreciates a good groove.
            </p>
            <div className="music-divider" aria-hidden="true">
              <span />
              ♪
              <span />
            </div>
            <p className="closing-line">
              Pour something nice. Settle in. Let the music do the rest.
            </p>
          </div>
        </div>
      </section>

      <section className="sound-section public-section" id="sound">
        <div className="public-container">
          <p className="section-label">The Sound</p>
          <h2 className="section-title">
            What you&apos;ll <em>hear</em>
          </h2>
          <div className="vibes-grid">
            <article className="vibe-card">
              <span className="vibe-icon" aria-hidden="true">♪</span>
              <h3>Classic Jazz</h3>
              <p>
                From bebop to cool jazz, the masters and modern voices keeping
                the tradition alive.
              </p>
            </article>
            <article className="vibe-card">
              <span className="vibe-icon" aria-hidden="true">♫</span>
              <h3>Smooth Soul</h3>
              <p>
                Motown, Philly, neo-soul, and every silky groove in between—
                straight from the heart.
              </p>
            </article>
            <article className="vibe-card">
              <span className="vibe-icon" aria-hidden="true">♩</span>
              <h3>Late Night R&amp;B</h3>
              <p>
                Slow jams and after-hours rhythms for the moments that deserve
                a soundtrack.
              </p>
            </article>
          </div>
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
