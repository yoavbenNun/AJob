# Private iPhone dashboard

This is a Windows-hosted web app, not a public service or native app. The
desktop listener remains on loopback port 8001. The separate mobile receiver
binds exclusively to loopback port 8002.

1. Set up the Windows dashboard with its virtual environment and current-user
   protected PostgreSQL credential. Start the desktop once to initialize its
   local notes store.
2. Save an untracked local JSON file with exactly two fields: **host** (the
   Windows machine's Tailscale DNS name) and **owner_login** (the authorized
   Tailscale login). Do not commit that file, any database, or credential.
3. Run **scripts/start_private_mobile.ps1** in Windows PowerShell with
   **-DesktopRoot** set to the desktop workspace, **-SettingsPath** set to that
   JSON file, and optionally **-UseDesktopResume** to use the active profile.
4. Configure private Tailscale Serve HTTPS to proxy loopback port 8002. Do not
   use Funnel or expose this port directly. Verify a different tailnet identity
   cannot access the dashboard.
5. On the iPhone use the same tailnet and choose **Add to Home Screen** from
   Safari after opening the private Serve URL.

Use the same PostgreSQL job store and desktop data directory on both surfaces.
Notes and manual review choices stay on Windows. The launcher does not
configure Tailscale or install a background task.

Run **python scripts/create_portfolio_screenshots.py** in the project
environment with Playwright Chromium to regenerate the README images offline.
