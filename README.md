# WeatherGo

A Django weather app: search a city, see current conditions and a five-day forecast, and save favourite places. Weather data comes from [Open-Meteo](https://open-meteo.com/), with [OpenWeather](https://openweathermap.org/) as the backup.

## Run it locally

Needs Python 3.14. A free OpenWeather API key turns on the backup.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # then fill in SECRET_KEY and WEATHER_API_KEY
python manage.py migrate
python manage.py createcachetable
python manage.py runserver
```

Leave `DATABASE_URL` empty to use a local SQLite database.

## Tests

```bash
python manage.py test app
```

The tests use a stand-in weather service, so they need no API key or network.

## How it works

- `app/weather.py` makes every weather call. It asks Open-Meteo first and OpenWeather if that fails, and keeps each result in the database for 10 minutes.
- `app/views.py` builds the page. HTMX updates the saved cities without reloading it.
- Daily highs and lows are Open-Meteo's own. When the backup is in use they come from three-hour readings, so they are close estimates.

## Deploy to Vercel

Uses a Neon Postgres database, with both Vercel and Neon in London.

1. Import the repository in Vercel. It detects Django and collects static files itself.
2. Add these environment variables: `SECRET_KEY` (a new one), `WEATHER_API_KEY`, `DATABASE_URL` (Neon's **pooled** address), `ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS`.
3. Apply migrations from your computer with Neon's **direct** address. This is a separate step and never runs when the app starts:

```bash
read -rsp "Direct database address: " DIRECT_URL; echo
DATABASE_URL="$DIRECT_URL" python manage.py migrate
DATABASE_URL="$DIRECT_URL" python manage.py createcachetable
unset DIRECT_URL
```

## Before you commit

Turn on the hook that blocks secrets (needs [gitleaks](https://github.com/gitleaks/gitleaks)):

```bash
git config core.hooksPath .githooks
```
