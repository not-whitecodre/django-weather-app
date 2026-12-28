"""All calls to the weather service.

Errors raised from here are safe to show to visitors. The raw exceptions are
never shown or logged, because their text contains the request URL and API key.
"""
import hashlib
import json
import logging
import os
from datetime import datetime, timedelta, timezone

import requests
from django.core.cache import cache

logger = logging.getLogger(__name__)

BASE_URL = 'https://api.openweathermap.org/data/2.5/'
TIMEOUT_SECONDS = 5
CACHE_SECONDS = 10 * 60

NOT_FOUND = "We couldn't find that city. Check the spelling and try again."
UNAVAILABLE = 'Weather is unavailable right now. Try again in a few minutes.'


class WeatherError(Exception):
    pass


def _fetch(endpoint, params):
    query = {**params, 'appid': os.getenv('WEATHER_API_KEY'), 'units': 'metric'}
    try:
        response = requests.get(BASE_URL + endpoint, params=query, timeout=TIMEOUT_SECONDS)
        if response.status_code == 404:
            raise WeatherError(NOT_FOUND)
        if response.status_code != 200:
            logger.error('Weather %s call returned status %s', endpoint, response.status_code)
            raise WeatherError(UNAVAILABLE)
        return response.json()
    except (requests.RequestException, ValueError) as error:
        logger.error('Weather %s call failed: %s', endpoint, type(error).__name__)
        raise WeatherError(UNAVAILABLE) from None


def _daily_forecast(slots, zone, current_temperature):
    """Group three-hour readings into days, using the city's own time zone."""
    days = {}
    for slot in slots:
        moment = datetime.fromtimestamp(slot['dt'], zone)
        days.setdefault(moment.date(), []).append((moment, slot))

    today = datetime.now(zone).date()
    forecast = []
    for date, readings in sorted(days.items())[:5]:
        highs = [slot['main']['temp_max'] for _, slot in readings]
        lows = [slot['main']['temp_min'] for _, slot in readings]
        if date == today:
            highs.append(current_temperature)
            lows.append(current_temperature)
        # The reading nearest early afternoon stands for the whole day.
        _, midday = min(readings, key=lambda reading: abs(reading[0].hour - 13))
        weather = midday['weather'][0]
        forecast.append({
            'date': date,
            'temp_max': max(highs),
            'temp_min': min(lows),
            'icon': weather['icon'].replace('n', 'd'),
            'conditions': weather['description'],
        })
    return forecast


def get_weather(params):
    """Return current weather and forecast for {'q': city} or {'lat': .., 'lon': ..}."""
    normalised = json.dumps({k: str(v).strip().lower() for k, v in params.items()}, sort_keys=True)
    cache_key = 'weather:' + hashlib.sha256(normalised.encode()).hexdigest()
    cached = cache.get(cache_key)
    if cached:
        return cached

    current = _fetch('weather', params)
    forecast = _fetch('forecast', params)
    try:
        zone = timezone(timedelta(seconds=current['timezone']))
        temperature = current['main']['temp']
        data = {
            'current': {
                'city': current['name'],
                'country': current['sys']['country'],
                'temperature': temperature,
                'conditions': current['weather'][0]['description'],
                'icon': current['weather'][0]['icon'],
                'humidity': current['main']['humidity'],
                # The service sends metres per second.
                'wind_speed': round(current['wind']['speed'] * 3.6, 1),
                'pressure': current['main']['pressure'],
                'date': datetime.now(zone).date(),
            },
            'forecast': _daily_forecast(forecast['list'], zone, temperature),
        }
    except (KeyError, IndexError, TypeError):
        logger.error('Weather service sent data in an unexpected shape')
        raise WeatherError(UNAVAILABLE) from None

    cache.set(cache_key, data, CACHE_SECONDS)
    return data
