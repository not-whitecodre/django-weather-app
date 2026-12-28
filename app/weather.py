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
SUGGESTION_CACHE_SECONDS = 24 * 60 * 60
PLACE_CACHE_SECONDS = 30 * 24 * 60 * 60  # Cities don't move.
OPEN_METEO_DAYS = 7
OPENWEATHER_DAYS = 5
MAX_SAVED_LOOKUPS = 30

UNNAMED_PLACE = 'Your location'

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


def _name_point(params):
    found = _fetch(OPENWEATHER_URL + 'weather', _openweather_query(params))
    return {'city': found['name'] or UNNAMED_PLACE, 'country': found['sys'].get('country', '')}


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
        place = {'city': UNNAMED_PLACE, 'country': '', 'latitude': params['lat'], 'longitude': params['lon']}
        # Open-Meteo can't name a point, so OpenWeather does. The forecast works without a name.
        try:
            found = _ask(_name_point, params)
        except WeatherError:
            return place
        place.update(found)
    cache.set(key, place, PLACE_CACHE_SECONDS)
    return place


def _describe(code, is_day=True):
    description, icon = WEATHER_CODES.get(code, ('conditions unknown', '03'))
    return {'conditions': description, 'icon': icon + ('d' if is_day else 'n')}


def _hours(hourly):
    """Hourly readings from midnight today, as equal-length lists."""
    hours = {
        'time': hourly['time'],
        'temperature': [float(value) for value in hourly['temperature_2m']],
        'rain': [value or 0 for value in hourly['precipitation_probability']],
        'wind': [value or 0 for value in hourly['wind_speed_10m']],
        'uv': [value or 0 for value in hourly['uv_index']],
    }
    if any(len(values) != OPEN_METEO_DAYS * 24 for values in hours.values()):
        raise ValueError('Expected a reading for every hour')
    return hours


def _from_open_meteo(params):
    place = _find_place(params)
    # Keyed by place, so "London" and "London,GB" share one result.
    key = _cache_key('weather-v2', {'lat': place['latitude'], 'lon': place['longitude']})
    weather = cache.get(key)
    if not weather:
        data = _fetch(FORECAST_URL, {
            'latitude': place['latitude'],
            'longitude': place['longitude'],
            'current': 'temperature_2m,apparent_temperature,relative_humidity_2m,is_day,weather_code,'
                       'wind_speed_10m,pressure_msl',
            'hourly': 'temperature_2m,precipitation_probability,wind_speed_10m,uv_index',
            'daily': 'weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,'
                     'sunrise,sunset',
            'timezone': 'auto',
            'forecast_days': OPEN_METEO_DAYS,
        })
        current, daily = data['current'], data['daily']
        hours = _hours(data['hourly'])
        now = datetime.fromisoformat(current['time'])
        first = hours['time'].index(now.strftime('%Y-%m-%dT%H:00'))
        weather = {
            'current': {
                'temperature': float(current['temperature_2m']),
                'feels_like': float(current['apparent_temperature']),
                'humidity': current['relative_humidity_2m'],
                'wind_speed': current['wind_speed_10m'],
                'pressure': round(current['pressure_msl']),
                'time': now,
                'sunrise': datetime.fromisoformat(daily['sunrise'][0]),
                'sunset': datetime.fromisoformat(daily['sunset'][0]),
                **_describe(current['weather_code'], current['is_day']),
            },
            'forecast': [
                {
                    'date': date.fromisoformat(day),
                    'temp_max': float(high),
                    'temp_min': float(low),
                    'rain': rain or 0,
                    **_describe(code),
                }
                for day, high, low, code, rain in zip(
                    daily['time'], daily['temperature_2m_max'], daily['temperature_2m_min'],
                    daily['weather_code'], daily['precipitation_probability_max'], strict=True)
            ],
            'hours': hours,
            'rain': [
                {'time': datetime.fromisoformat(time), 'chance': chance, 'temperature': temperature}
                for time, chance, temperature in zip(
                    hours['time'][first:first + 24], hours['rain'][first:], hours['temperature'][first:])
            ],
            'source': {'name': 'Open-Meteo', 'url': 'https://open-meteo.com/'},
        }
        cache.set(key, weather, WEATHER_CACHE_SECONDS)
    names = {'city': place['city'], 'country': place['country']}
    return {**weather, 'current': {**weather['current'], **names}}


def suggest_cities(text):
    """Cities whose names start like `text`. Returns nothing when the search is down."""
    text = text.strip()
    if not 2 <= len(text) <= 100:
        return []
    key = _cache_key('suggest', {'text': text})
    cities = cache.get(key)
    if cities is None:
        try:
            results = _fetch(SEARCH_URL, {'name': text, 'count': 10, 'language': 'en'}).get('results', [])
        except WeatherError:
            return []
        # A link holds a name and a country, so list only the first match for each pair.
        unique = {}
        for found in results:
            if found.get('country_code'):
                unique.setdefault((found['name'], found['country_code']), {
                    'name': found['name'],
                    'country_code': found['country_code'],
                    'region': ', '.join(filter(None, [found.get('admin1'), found.get('country')])),
                })
        cities = list(unique.values())[:6]
        cache.set(key, cities, SUGGESTION_CACHE_SECONDS)
    return cities


def saved_weather(names, cached_only=False):
    """Map each "City,CC" to its temperature and whether rain is close.

    Cities without a result are left out, so callers must cope with gaps.
    """
    names = names[:MAX_SAVED_LOOKUPS]
    keys = {name: _cache_key('glance', {'q': name}) for name in names}
    found = cache.get_many(keys.values())
    glances = {name: found[key] for name, key in keys.items() if key in found}
    missing = [name for name in names if name not in glances]
    if cached_only or not missing:
        return glances

    places = {}
    try:
        for name in missing:
            try:
                places[name] = _ask(_find_place, {'q': name})
            except CityNotFound:
                continue
        if places:
            glances.update(_ask(_fetch_glances, places))
    except WeatherError:
        return glances
    cache.set_many({keys[name]: glances[name] for name in places if name in glances}, WEATHER_CACHE_SECONDS)
    return glances


def _fetch_glances(places):
    data = _fetch(FORECAST_URL, {
        'latitude': ','.join(str(place['latitude']) for place in places.values()),
        'longitude': ','.join(str(place['longitude']) for place in places.values()),
        'current': 'temperature_2m',
        'hourly': 'precipitation_probability',
        'forecast_hours': 3,
        'timezone': 'auto',
    })
    data = data if isinstance(data, list) else [data]
    return {
        name: {
            'temperature': float(item['current']['temperature_2m']),
            'rain_close': any((chance or 0) >= 50 for chance in item['hourly']['precipitation_probability']),
        }
        for name, item in zip(places, data, strict=True)
    }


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
    for day, readings in sorted(days.items())[:OPENWEATHER_DAYS]:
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
            'rain': round(max(slot.get('pop', 0) for _, slot in readings) * 100),
            'icon': weather['icon'].replace('n', 'd'),
            'conditions': weather['description'],
        })
    return forecast


def _local_time(timestamp, zone):
    return datetime.fromtimestamp(timestamp, zone).replace(tzinfo=None)


def _from_openweather(params):
    query = _openweather_query(params)
    current = _fetch(OPENWEATHER_URL + 'weather', query)
    forecast = _fetch(OPENWEATHER_URL + 'forecast', query)
    zone = timezone(timedelta(seconds=current['timezone']))
    temperature = current['main']['temp']
    now = datetime.now(zone)
    return {
        'current': {
            'city': current['name'],
            'country': current['sys']['country'],
            'temperature': temperature,
            'feels_like': current['main']['feels_like'],
            'conditions': current['weather'][0]['description'],
            'icon': current['weather'][0]['icon'],
            'humidity': current['main']['humidity'],
            # OpenWeather sends metres per second.
            'wind_speed': round(current['wind']['speed'] * 3.6, 1),
            'pressure': current['main']['pressure'],
            'time': now.replace(tzinfo=None),
            'sunrise': _local_time(current['sys']['sunrise'], zone),
            'sunset': _local_time(current['sys']['sunset'], zone),
        },
        'forecast': _group_by_day(forecast['list'], zone, temperature),
        # OpenWeather has no hourly readings, so the page leaves out what needs them.
        'hours': None,
        'rain': [
            {
                'time': _local_time(slot['dt'], zone),
                'chance': round(slot.get('pop', 0) * 100),
                'temperature': slot['main']['temp_max'],
            }
            for slot in forecast['list'][:8]
        ],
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
    backup_key = _cache_key('backup-v2', params)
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
