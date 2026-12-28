# WeatherGo

- Never commit, print or hard-code a secret. Real values live only in `.env` and the host's settings; `.env.example` holds names only.
- Run local `manage.py` commands with `DATABASE_URL` empty, so they use SQLite.
- Add files to git by name, not `git add .`.
- After cloning: `git config core.hooksPath .githooks` (needs `gitleaks`).
