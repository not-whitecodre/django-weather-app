# WeatherGo

A Django weather app: search a city, see current conditions and a five-day forecast, and save favourite places. Weather data comes from [OpenWeather](https://openweathermap.org/).

## Run it locally

Needs Python 3.14 and a free OpenWeather API key.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # then fill in SECRET_KEY and WEATHER_API_KEY
python manage.py migrate
python manage.py runserver
```

Leave `DATABASE_URL` empty to use a local SQLite database.

## Tests

```bash
python manage.py test app
```

The tests use a stand-in weather service, so they need no API key or network.

## How it works

- `app/weather.py` makes every weather call, groups the three-hour forecast into days and reuses each result for 10 minutes.
- `app/views.py` builds the page. HTMX updates the saved cities without reloading it.
- Daily highs and lows are taken from three-hour readings, so they are close estimates.

## Before you commit

Turn on the hook that blocks secrets (needs [gitleaks](https://github.com/gitleaks/gitleaks)):

```bash
git config core.hooksPath .githooks
```
