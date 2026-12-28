"""Turns weather data into what the dashboard says: plain sentences and advice."""
from datetime import datetime, timedelta

LIKELY = 50
POSSIBLE = 30

ICONS = {
    '01': 'clear', '02': 'partly', '03': 'cloud', '04': 'cloud', '09': 'rain',
    '10': 'rain', '11': 'storm', '13': 'snow', '50': 'fog',
}


def clock(time):
    return f"{time.hour % 12 or 12} {'AM' if time.hour < 12 else 'PM'}"


def clock_minutes(time):
    return f"{time.hour % 12 or 12}:{time.minute:02} {'AM' if time.hour < 12 else 'PM'}"


def icon_name(icon):
    name = ICONS.get(icon[:2], 'cloud')
    return f'{name}-night' if icon.endswith('n') and name in ('clear', 'partly') else name


def falling(icon):
    """What is coming down right now: 'rain', 'snow' or nothing."""
    name = icon_name(icon)
    return {'rain': 'rain', 'storm': 'rain', 'snow': 'snow'}.get(name, '')


def scene(current):
    """Which sky to paint."""
    near = timedelta(minutes=45)
    if falling(current['icon']):
        return 'night' if current['icon'].endswith('n') else 'rain'
    if current['sunrise'] < current['sunset'] and (
            abs(current['time'] - current['sunrise']) <= near or abs(current['time'] - current['sunset']) <= near):
        return 'dawn'
    if current['icon'].endswith('n'):
        return 'night'
    return 'cloud' if icon_name(current['icon']) in ('cloud', 'fog') else 'day'


def rain_sentence(city, current, slots):
    """One sentence that answers: when will it rain?"""
    now = current['time']

    def when(time):
        return clock(time) + (' tomorrow' if time.date() > now.date() else '')

    def word(slot):
        return 'Snow' if slot['temperature'] <= 0 else 'Rain'

    coming_down = falling(current['icon'])
    if coming_down:
        verb = 'Snowing' if coming_down == 'snow' else 'Raining'
        if slots and slots[0]['chance'] >= LIKELY:
            dry = next((slot for slot in slots if slot['chance'] < LIKELY), None)
            if dry:
                return f"{verb} in {city}, easing around {when(dry['time'])}"
            return f'{verb} in {city}, on and off for the next 24 hours'
        return f'{verb} in {city} right now'

    likely = next((slot for slot in slots if slot['chance'] >= LIKELY), None)
    if likely:
        if likely['time'] <= now:
            return f'{word(likely)} likely in {city} within the hour'
        return f"{word(likely)} likely in {city} from {when(likely['time'])}"
    wettest = max(slots, key=lambda slot: slot['chance'], default=None)
    if wettest and wettest['chance'] >= POSSIBLE:
        moment = 'now' if wettest['time'] <= now else f"around {when(wettest['time'])}"
        return f'A small chance of {word(wettest).lower()} in {city} {moment}'
    return f'No rain expected in {city} for the next 24 hours'


def _feels_like(current):
    feels = current['feels_like']
    if feels >= 33:
        advice = 'Drink water often and rest in the shade.'
    elif feels >= 24:
        advice = 'Warm. Light clothes are enough.'
    elif feels >= 14:
        advice = 'Comfortable for being outside.'
    elif feels >= 5:
        advice = 'Take a warm jacket.'
    else:
        advice = 'Wrap up well. It is very cold.'
    return {'kind': 'feels', 'title': 'Feels like', 'temperature': feels, 'advice': advice, 'hot': feels >= 33}


def _uv(current, hours):
    now = current['time']
    today = hours['uv'][:24]
    strong = [hour for hour, value in enumerate(today) if value >= 6]
    ahead = max(today[now.hour:])
    if strong and now.hour <= strong[-1]:
        start, end = datetime.min.replace(hour=strong[0]), datetime.min.replace(hour=(strong[-1] + 1) % 24)
        advice = f'Cover up from {clock(start)} to {clock(end)}.'
    elif ahead >= 3:
        advice = 'Wear a hat if you stay out long.'
    elif ahead >= 0.5:
        advice = 'Low. No protection needed.'
    else:
        advice = 'No strong sun for the rest of today.'
    value = round(today[now.hour])
    return {'kind': 'uv', 'title': 'UV now', 'value': value, 'level': min(100, value * 9),
            'advice': advice, 'hot': value >= 8}


def _wind(current, rain_soon):
    speed = round(current['wind_speed'])
    if speed >= 40:
        advice = 'Strong. Tie down anything loose outside.'
    elif speed >= 20:
        advice = 'Breezy. Peg clothes down well.'
    elif rain_soon:
        advice = 'Light, but rain is close. Dry clothes indoors.'
    else:
        advice = 'Light. Fine for drying clothes.'
    # The turbine turns faster as the wind picks up.
    return {'kind': 'wind', 'title': 'Wind', 'value': speed, 'suffix': ' km/h', 'advice': advice,
            'spin': round(max(0.8, 40 / max(speed, 4)), 1)}


def _humidity(current):
    value = round(current['humidity'])
    if value >= 75:
        advice = 'Sticky. Clothes will dry slowly.'
    elif value < 35:
        advice = 'Dry air. Drink more and moisturise.'
    else:
        advice = 'Comfortable air.'
    return {'kind': 'humidity', 'title': 'Humidity', 'value': value, 'suffix': '%', 'level': value,
            'advice': advice}


def _sun(current):
    sunrise, sunset, now = current['sunrise'], current['sunset'], current['time']
    if sunrise >= sunset:  # The sun doesn't rise or doesn't set today.
        return None
    minutes = round((sunset - sunrise).total_seconds() / 60)
    progress = (now - sunrise) / (sunset - sunrise)
    if now < sunrise:
        title, time = 'Sunrise', sunrise
    elif now < sunset:
        title, time = 'Sunset', sunset
    else:
        title, time = 'Sun set at', sunset
    return {'kind': 'sun', 'title': title, 'text': clock_minutes(time),
            'progress': round(min(1, max(0, progress)), 3),
            'advice': f'{minutes // 60} h {minutes % 60} min of daylight today, from {clock_minutes(sunrise)}.'}


def facts(weather):
    """The small cards. Anything the service in use can't supply is left out."""
    current = weather['current']
    rain_soon = bool(falling(current['icon'])) or any(slot['chance'] >= LIKELY for slot in weather['rain'][:3])
    cards = [
        _feels_like(current),
        _uv(current, weather['hours']) if weather['hours'] else None,
        _wind(current, rain_soon),
        _humidity(current),
        _sun(current),
    ]
    return [card for card in cards if card]


def _day_name(day, today, long=False):
    if day == today:
        return 'Today'
    return day.strftime('%A' if long else '%a')


def build(weather):
    """Everything the dashboard template needs for one city."""
    current, hours = weather['current'], weather['hours']
    today = current['time'].date()
    days = [
        {
            **day,
            'name': _day_name(day['date'], today),
            'long_name': _day_name(day['date'], today, long=True),
            'icon_name': icon_name(day['icon']),
        }
        for day in weather['forecast']
    ]
    ribbon = [
        {
            'chance': slot['chance'],
            'label': 'Now' if index == 0 else clock(slot['time']) + (
                ' tomorrow' if slot['time'].date() > today else ''),
        }
        for index, slot in enumerate(weather['rain'])
    ] if hours else []
    return {
        'current': current,
        'days': days,
        'sentence': rain_sentence(current['city'], current, weather['rain']),
        'scene': scene(current),
        'falling': falling(current['icon']),
        'facts': facts(weather),
        'ribbon': ribbon,
        'ticks': ['Now'] + [clock(weather['rain'][i]['time']) for i in (6, 12, 18, 23)] if ribbon else [],
        'chart': {
            'days': [day['long_name'] for day in days],
            'temperature': hours['temperature'],
            'rain': hours['rain'],
            'wind': hours['wind'],
        } if hours else None,
        'source': weather['source'],
    }
