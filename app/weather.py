"""All calls to the weather services: Open-Meteo first, OpenWeather as backup.

Errors raised from here are safe to show to visitors. The raw exceptions are
never shown or logged, because their text can contain the OpenWeather API key.
"""
import hashlib
import json
import logging
import os
from datetime import date, datetime, timedelta, timezone

import requests
from django.core.cache import cache

logger = logging.getLogger(__name__)

SEARCH_URL = 'https://geocoding-api.open-meteo.com/v1/search'
FORECAST_URL = 'https://api.open-meteo.com/v1/forecast'
OPENWEATHER_URL = 'https://api.openweathermap.org/data/2.5/'

TIMEOUT_SECONDS = 5
WEATHER_CACHE_SECONDS = 10 * 60
PLACE_CACHE_SECONDS = 30 * 24 * 60 * 60  # Cities don't move.
FORECAST_DAYS = 5

NOT_FOUND = "We couldn't find that city. Check the spelling and try again."
UNAVAILABLE = 'Weather is unavailable right now. Try again in a few minutes.'

# Open-Meteo's weather codes: (description, icon name without day or night).
WEATHER_CODES = {
    0: ('clear sky', '01'),
    1: ('mainly clear', '02'),
    2: ('partly cloudy', '03'),
    3: ('overcast', '04'),
    45: ('fog', '50'),
    48: ('freezing fog', '50'),
    51: ('light drizzle', '09'),
    53: ('drizzle', '09'),
    55: ('heavy drizzle', '09'),
    56: ('light freezing drizzle', '09'),
    57: ('freezing drizzle', '09'),
    61: ('light rain', '10'),
    63: ('rain', '10'),
    65: ('heavy rain', '10'),
    66: ('light freezing rain', '10'),
    67: ('freezing rain', '10'),
    71: ('light snow', '13'),
    73: ('snow', '13'),
    75: ('heavy snow', '13'),
    77: ('snow grains', '13'),
    80: ('light showers', '09'),
    81: ('showers', '09'),
    82: ('heavy showers', '09'),
    85: ('light snow showers', '13'),
    86: ('snow showers', '13'),
    95: ('thunderstorm', '11'),
    96: ('thunderstorm with hail', '11'),
    99: ('thunderstorm with heavy hail', '11'),
}


class WeatherError(Exception):
    def __init__(self, message=UNAVAILABLE):
        super().__init__(message)


class CityNotFound(WeatherError):
    def __init__(self):
        super().__init__(NOT_FOUND)


def _fetch(url, params):
    # Only the address without its parameters is logged: they can hold the key.
    try:
        response = requests.get(url, params=params, timeout=TIMEOUT_SECONDS)
        if response.status_code == 404:
            raise CityNotFound
        if response.status_code != 200:
            logger.error('%s returned status %s', url, response.status_code)
            raise WeatherError
        return response.json()
    except (requests.RequestException, ValueError) as error:
        logger.error('%s failed: %s', url, type(error).__name__)
        raise WeatherError from None


def _cache_key(kind, params):
    normalised = json.dumps({k: str(v).strip().lower() for k, v in params.items()}, sort_keys=True)
    return f'{kind}:{hashlib.sha256(normalised.encode()).hexdigest()}'


# Open-Meteo

def _search_city(text):
    name, _, country = (part.strip() for part in text.rpartition(','))
    searches = [{'name': text}]
    if name and len(country) == 2 and country.isalpha():
        country = {'UK': 'GB'}.get(country.upper(), country.upper())
        searches.insert(0, {'name': name, 'countryCode': country})
    for search in searches:
        results = _fetch(SEARCH_URL, {**search, 'count': 1, 'language': 'en'}).get('results')
        if results:
            return results[0]
    raise CityNotFound


def _find_place(params):
    """Turn what the visitor asked for into a named place with coordinates."""
    key = _cache_key('place', params)
    place = cache.get(key)
    if place:
        return place
    if 'q' in params:
        found = _search_city(params['q'])
        place = {
            'city': found['name'],
            'country': found.get('country_code', ''),
            'latitude': found['latitude'],
            'longitude': found['longitude'],
        }
    else:
        # Open-Meteo can't name a point, so OpenWeather does.
        found = _fetch(OPENWEATHER_URL + 'weather', _openweather_query(params))
        place = {
            'city': found['name'],
            'country': found['sys']['country'],
            'latitude': params['lat'],
            'longitude': params['lon'],
        }
    cache.set(key, place, PLACE_CACHE_SECONDS)
    return place


def _describe(code, is_day=True):
    description, icon = WEATHER_CODES.get(code, ('conditions unknown', '03'))
    return {'conditions': description, 'icon': icon + ('d' if is_day else 'n')}


def _from_open_meteo(params):
    place = _find_place(params)
    # Keyed by place, so "London" and "London,GB" share one result.
    key = _cache_key('weather', {'lat': place['latitude'], 'lon': place['longitude']})
    weather = cache.get(key)
    if not weather:
        data = _fetch(FORECAST_URL, {
            'latitude': place['latitude'],
            'longitude': place['longitude'],
            'current': 'temperature_2m,relative_humidity_2m,is_day,weather_code,wind_speed_10m,pressure_msl',
            'daily': 'weather_code,temperature_2m_max,temperature_2m_min',
            'timezone': 'auto',
            'forecast_days': FORECAST_DAYS,
        })
        current, daily = data['current'], data['daily']
        weather = {
            'current': {
                'temperature': float(current['temperature_2m']),
                'humidity': current['relative_humidity_2m'],
                'wind_speed': current['wind_speed_10m'],
                'pressure': round(current['pressure_msl']),
                'date': datetime.fromisoformat(current['time']).date(),
                **_describe(current['weather_code'], current['is_day']),
            },
            'forecast': [
                {
                    'date': date.fromisoformat(day),
                    'temp_max': float(high),
                    'temp_min': float(low),
                    **_describe(code),
                }
                for day, high, low, code in zip(
                    daily['time'], daily['temperature_2m_max'],
                    daily['temperature_2m_min'], daily['weather_code'], strict=True)
            ],
            'source': {'name': 'Open-Meteo', 'url': 'https://open-meteo.com/'},
        }
        cache.set(key, weather, WEATHER_CACHE_SECONDS)
    names = {'city': place['city'], 'country': place['country']}
    return {**weather, 'current': {**weather['current'], **names}}


# OpenWeather

def _openweather_query(params):
    return {**params, 'appid': os.getenv('WEATHER_API_KEY'), 'units': 'metric'}


def _group_by_day(slots, zone, current_temperature):
    """Group three-hour readings into days, using the city's own time zone.

    OpenWeather has no true daily high and low, so these are close estimates.
    """
    days = {}
    for slot in slots:
        moment = datetime.fromtimestamp(slot['dt'], zone)
        days.setdefault(moment.date(), []).append((moment, slot))

    today = datetime.now(zone).date()
    forecast = []
    for day, readings in sorted(days.items())[:FORECAST_DAYS]:
        highs = [slot['main']['temp_max'] for _, slot in readings]
        lows = [slot['main']['temp_min'] for _, slot in readings]
        if day == today:
            highs.append(current_temperature)
            lows.append(current_temperature)
        # The reading nearest early afternoon stands for the whole day.
        _, midday = min(readings, key=lambda reading: abs(reading[0].hour - 13))
        weather = midday['weather'][0]
        forecast.append({
            'date': day,
            'temp_max': max(highs),
            'temp_min': min(lows),
            'icon': weather['icon'].replace('n', 'd'),
            'conditions': weather['description'],
        })
    return forecast


def _from_openweather(params):
    query = _openweather_query(params)
    current = _fetch(OPENWEATHER_URL + 'weather', query)
    forecast = _fetch(OPENWEATHER_URL + 'forecast', query)
    zone = timezone(timedelta(seconds=current['timezone']))
    temperature = current['main']['temp']
    return {
        'current': {
            'city': current['name'],
            'country': current['sys']['country'],
            'temperature': temperature,
            'conditions': current['weather'][0]['description'],
            'icon': current['weather'][0]['icon'],
            'humidity': current['main']['humidity'],
            # OpenWeather sends metres per second.
            'wind_speed': round(current['wind']['speed'] * 3.6, 1),
            'pressure': current['main']['pressure'],
            'date': datetime.now(zone).date(),
        },
        'forecast': _group_by_day(forecast['list'], zone, temperature),
        'source': {'name': 'OpenWeather', 'url': 'https://openweathermap.org/'},
    }


def _ask(service, params):
    try:
        return service(params)
    except (KeyError, IndexError, TypeError, ValueError) as error:
        logger.error('%s got data in an unexpected shape: %s', service.__name__, type(error).__name__)
        raise WeatherError from None


def get_weather(params):
    """Return current weather and forecast for {'q': city} or {'lat': .., 'lon': ..}."""
    backup_key = _cache_key('backup', params)
    # While the backup is in use, don't wait on Open-Meteo at every visit.
    backup = cache.get(backup_key)
    if backup:
        return backup

    try:
        return _ask(_from_open_meteo, params)
    except WeatherError as error:
        first_error = error

    try:
        backup = _ask(_from_openweather, params)
    except WeatherError as error:
        # "Not found" from either service helps the visitor more than "unavailable".
        raise first_error if isinstance(first_error, CityNotFound) else error from None
    cache.set(backup_key, backup, WEATHER_CACHE_SECONDS)
    return backup
