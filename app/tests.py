from datetime import date, datetime, timedelta, timezone
from unittest.mock import Mock, patch

import requests
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from .dashboard import facts, icon_name, rain_sentence, scene
from .models import FavoriteCity, SearchHistory
from .weather import NOT_FOUND, UNAVAILABLE, WeatherError, get_weather, saved_weather, suggest_cities

FAKE_KEY = 'not-a-real-key'
# Tests have no collected static files, so skip the manifest.
PLAIN_STORAGE = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
}


def reply(data, status=200):
    return Mock(status_code=status, json=Mock(return_value=data))


def slot(day, hour, low, high):
    moment = datetime(2030, 1, day, hour, tzinfo=timezone.utc)
    return {
        'dt': int(moment.timestamp()),
        'main': {'temp_min': low, 'temp_max': high},
        'weather': [{'icon': '01n', 'description': 'clear sky'}],
    }


class FakeServices:
    """Stands in for both weather services. Add to `down` to switch one off."""

    def __init__(self):
        self.city = 'Lagos'
        self.code = 0
        self.unknown = set()
        self.down = set()
        self.calls = []

    def called(self, text):
        return [params for url, params in self.calls if text in url]

    def get(self, url, params, timeout):
        self.calls.append((url, params))
        service = 'openweather' if 'openweathermap' in url else 'open-meteo'
        if service in self.down:
            raise requests.ConnectionError(f'{url}?appid={FAKE_KEY}')
        if 'geocoding' in url:
            if params['name'] in self.unknown:
                return reply({'generationtime_ms': 1})
            return reply({'results': [
                {'name': self.city, 'country_code': 'NG', 'latitude': 6.45, 'longitude': 3.39,
                 'admin1': 'Lagos State', 'country': 'Nigeria'},
                {'name': self.city, 'country_code': 'NG', 'latitude': 9.1, 'longitude': 7.2}]})
        if service == 'open-meteo' and 'forecast_hours' in params:
            places = params['latitude'].split(',')
            items = [
                {'current': {'temperature_2m': 20 + i}, 'hourly': {'precipitation_probability': [0, 60 * i, None]}}
                for i in range(len(places))]
            return reply(items if len(items) > 1 else items[0])
        if service == 'open-meteo':
            days = [f'2030-01-0{day}' for day in range(1, 8)]
            return reply({
                'current': {
                    'time': '2030-01-01T00:30', 'temperature_2m': 27.6, 'apparent_temperature': 34.2,
                    'relative_humidity_2m': 80, 'is_day': 0, 'weather_code': self.code,
                    'wind_speed_10m': 12.2, 'pressure_msl': 1010.6},
                'hourly': {
                    'time': [f'{day}T{hour:02}:00' for day in days for hour in range(24)],
                    'temperature_2m': [25] * 168, 'wind_speed_10m': [10] * 168, 'uv_index': [0] * 168,
                    'precipitation_probability': [70 if hour == 16 else 0 for hour in range(168)]},
                'daily': {
                    'time': days, 'weather_code': [0, 95, 0, 0, 0, 0, 0],
                    'temperature_2m_max': [33.0, 31.5, 30, 30, 30, 30, 30],
                    'temperature_2m_min': [24.1, 23.0, 22, 22, 22, 22, 22],
                    'precipitation_probability_max': [70, 0, 0, 0, 0, 0, None],
                    'sunrise': [f'{day}T06:54' for day in days], 'sunset': [f'{day}T18:32' for day in days]},
            })
        if params.get('q') in self.unknown:
            return reply({}, 404)
        if url.endswith('/weather'):
            return reply({
                'name': self.city, 'timezone': 3600,
                'sys': {'country': 'NG', 'sunrise': 1893477240, 'sunset': 1893519120},
                'main': {'temp': 27, 'feels_like': 30, 'humidity': 80, 'pressure': 1010},
                'weather': [{'icon': '01d', 'description': 'clear sky'}], 'wind': {'speed': 10}})
        return reply({'list': [
            slot(1, 9, 22, 24), slot(1, 12, 25, 31), slot(1, 23, 19, 20), slot(2, 12, 23, 29)]})


class Base(TestCase):
    def setUp(self):
        cache.clear()
        self.services = FakeServices()
        patcher = patch('app.weather.requests.get', side_effect=self.services.get)
        self.get = patcher.start()
        self.addCleanup(patcher.stop)


class OpenMeteoTests(Base):
    def test_uses_true_daily_high_and_low(self):
        weather = get_weather({'q': 'Lagos'})
        self.assertEqual(weather['source']['name'], 'Open-Meteo')
        first = weather['forecast'][0]
        self.assertEqual((first['date'], first['temp_max'], first['temp_min']), (date(2030, 1, 1), 33.0, 24.1))
        self.assertEqual(self.services.called('openweathermap'), [])

    def test_codes_become_descriptions_and_icons(self):
        self.services.code = 61
        weather = get_weather({'q': 'Lagos'})
        self.assertEqual((weather['current']['conditions'], weather['current']['icon']), ('light rain', '10n'))
        self.assertEqual(weather['forecast'][1]['icon'], '11d')

    def test_wind_is_already_in_kilometres_per_hour(self):
        self.assertEqual(get_weather({'q': 'Lagos'})['current']['wind_speed'], 12.2)

    def test_two_visits_make_one_weather_call(self):
        first = get_weather({'q': 'Lagos'})
        calls = len(self.services.calls)
        self.assertEqual(get_weather({'q': ' lagos '}), first)
        self.assertEqual(len(self.services.calls), calls)
        # Another way of writing the same city reuses the weather too.
        get_weather({'q': 'Lagos,NG'})
        self.assertEqual(len(self.services.called('/v1/forecast')), 1)

    def test_country_is_sent_separately_and_uk_is_understood(self):
        get_weather({'q': 'London,UK'})
        search = self.services.called('geocoding')[0]
        self.assertEqual((search['name'], search['countryCode']), ('London', 'GB'))

    def test_coordinates_are_named_by_openweather(self):
        weather = get_weather({'lat': 6.45, 'lon': 3.39})
        self.assertEqual((weather['current']['city'], weather['source']['name']), ('Lagos', 'Open-Meteo'))

    def test_coordinates_work_without_a_name(self):
        self.services.down.add('openweather')
        with self.assertLogs('app.weather'):
            weather = get_weather({'lat': 6.45, 'lon': 3.39})
        self.assertEqual((weather['current']['city'], weather['current']['country']), ('Your location', ''))

    def test_rain_starts_from_the_current_hour(self):
        rain = get_weather({'q': 'Lagos'})['rain']
        self.assertEqual((len(rain), rain[0]['time'], rain[16]['chance']), (24, datetime(2030, 1, 1), 70))

    def test_suggestions_list_each_city_and_country_once(self):
        self.assertEqual(suggest_cities('Lag'), [
            {'name': 'Lagos', 'country_code': 'NG', 'region': 'Lagos State, Nigeria'}])
        suggest_cities('lag')
        self.assertEqual(len(self.services.called('geocoding')), 1)
        self.assertEqual(suggest_cities('L'), [])

    def test_suggestions_are_empty_when_search_is_down(self):
        self.services.down.add('open-meteo')
        with self.assertLogs('app.weather'):
            self.assertEqual(suggest_cities('Lagos'), [])

    def test_saved_cities_share_one_weather_call(self):
        names = ['Lagos,NG', 'Abuja,NG', 'Nowhere,NG']
        self.services.unknown.update({'Nowhere', 'Nowhere,NG'})
        self.assertEqual(saved_weather(names, cached_only=True), {})
        glances = saved_weather(names)
        self.assertEqual(glances, {
            'Lagos,NG': {'temperature': 20.0, 'rain_close': False},
            'Abuja,NG': {'temperature': 21.0, 'rain_close': True}})
        self.assertEqual(len(self.services.called('/v1/forecast')), 1)
        self.assertEqual(saved_weather(names[:2], cached_only=True), glances)

    def test_calls_use_https_and_a_timeout(self):
        get_weather({'q': 'Lagos'})
        for call in self.get.call_args_list:
            self.assertTrue(call.args[0].startswith('https://'))
            self.assertEqual(call.kwargs['timeout'], 5)


class BackupTests(Base):
    def setUp(self):
        super().setUp()
        self.services.down.add('open-meteo')

    def get_backup(self):
        with self.assertLogs('app.weather'):
            return get_weather({'q': 'Lagos'})

    def test_openweather_takes_over(self):
        weather = self.get_backup()
        self.assertEqual(weather['source']['name'], 'OpenWeather')
        self.assertEqual(weather['current']['wind_speed'], 36.0)  # from 10 m/s

    def test_backup_is_used_when_the_answer_makes_no_sense(self):
        self.services.down.clear()
        real = self.services.get
        self.get.side_effect = lambda url, **kwargs: (
            reply({'current': {}}) if '/v1/forecast' in url else real(url, **kwargs))
        self.assertEqual(self.get_backup()['source']['name'], 'OpenWeather')

    def test_backup_results_are_reused(self):
        self.get_backup()
        calls = len(self.services.calls)
        get_weather({'q': 'Lagos'})
        self.assertEqual(len(self.services.calls), calls)

    def test_backup_days_use_city_time_zone(self):
        forecast = self.get_backup()['forecast']
        # 23:00 UTC on the 1st is already the 2nd in a UTC+1 city.
        self.assertEqual([day['date'] for day in forecast], [date(2030, 1, 1), date(2030, 1, 2)])
        self.assertEqual((forecast[0]['temp_min'], forecast[0]['temp_max']), (22, 31))
        self.assertEqual((forecast[1]['temp_min'], forecast[1]['temp_max']), (19, 29))

    def test_errors_never_contain_the_key(self):
        self.services.down.add('openweather')
        with self.assertLogs('app.weather') as logs, self.assertRaises(WeatherError) as raised:
            get_weather({'q': 'Lagos'})
        self.assertEqual(str(raised.exception), UNAVAILABLE)
        self.assertNotIn(FAKE_KEY, ' '.join(logs.output))

    def test_unknown_city_is_reported_even_if_the_backup_is_down(self):
        self.services.down = {'openweather'}
        self.services.unknown.add('Nowhere')
        with self.assertLogs('app.weather'), self.assertRaisesMessage(WeatherError, NOT_FOUND):
            get_weather({'q': 'Nowhere'})


class SentenceTests(TestCase):
    def current(self, hour=12, minute=0, icon='01d', **extra):
        return {
            'time': datetime(2030, 1, 1, hour, minute), 'icon': icon, 'temperature': 30, 'feels_like': 30,
            'humidity': 50, 'wind_speed': 10, 'sunrise': datetime(2030, 1, 1, 6, 54),
            'sunset': datetime(2030, 1, 1, 18, 32), **extra}

    def slots(self, wet=(), chance=70, start=12, temperature=25):
        first = datetime(2030, 1, 1, start)
        return [
            {'time': first + timedelta(hours=i), 'chance': chance if i in wet else 0, 'temperature': temperature}
            for i in range(24)]

    def say(self, *args, icon='01d', **kwargs):
        return rain_sentence('Ilorin', self.current(icon=icon), self.slots(*args, **kwargs))

    def test_sentences(self):
        for said, expected in [
            (self.say(), 'No rain expected in Ilorin for the next 24 hours'),
            (self.say({4, 5}), 'Rain likely in Ilorin from 4 PM'),
            (self.say({14}), 'Rain likely in Ilorin from 2 AM tomorrow'),
            (self.say({0}), 'Rain likely in Ilorin within the hour'),
            (self.say({4}, chance=35), 'A small chance of rain in Ilorin around 4 PM'),
            (self.say({4}, temperature=-2), 'Snow likely in Ilorin from 4 PM'),
            (self.say({0, 1, 2}, icon='10d'), 'Raining in Ilorin, easing around 3 PM'),
            (self.say(icon='10d'), 'Raining in Ilorin right now'),
            (self.say(set(range(24)), icon='10d'), 'Raining in Ilorin, on and off for the next 24 hours'),
        ]:
            self.assertEqual(said, expected)

    def test_scene_follows_the_hour_and_the_weather(self):
        for current, expected in [
            (self.current(), 'day'), (self.current(icon='04d'), 'cloud'), (self.current(icon='10d'), 'rain'),
            (self.current(hour=22, icon='01n'), 'night'), (self.current(hour=22, icon='10n'), 'night'),
            (self.current(hour=6, minute=30, icon='01n'), 'dawn'), (self.current(hour=18, icon='02d'), 'dawn'),
        ]:
            self.assertEqual(scene(current), expected)
        self.assertEqual((icon_name('01n'), icon_name('04n')), ('clear-night', 'cloud'))

    def cards(self, uv=None, **extra):
        hours = {'uv': (uv or [0] * 24) * 7}
        cards = facts({'current': self.current(**extra), 'hours': hours, 'rain': self.slots()})
        return {card['kind']: card for card in cards}

    def test_advice_matches_the_reading(self):
        strong = [9 if 11 <= hour <= 14 else 0 for hour in range(24)]
        self.assertEqual(self.cards(strong)['uv']['advice'], 'Cover up from 11 AM to 3 PM.')
        self.assertTrue(self.cards(strong)['uv']['hot'])
        self.assertEqual(self.cards(strong, hour=16)['uv']['advice'], 'No strong sun for the rest of today.')
        self.assertTrue(self.cards(feels_like=36)['feels']['hot'])
        self.assertEqual(self.cards()['sun']['title'], 'Sunset')

    def test_no_sun_card_where_the_sun_does_not_rise(self):
        midnight = datetime(2030, 1, 1)
        self.assertNotIn('sun', self.cards(sunrise=midnight, sunset=midnight))


@override_settings(STORAGES=PLAIN_STORAGE)
class PageTests(Base):
    @classmethod
    def setUpTestData(cls):
        # Once for the whole class: hashing a password is slow.
        cls.user = User.objects.create_user('ada', password='test-pass-123')

    def test_failed_search_keeps_last_good_result(self):
        self.client.get('/', {'city': 'Lagos'})
        self.services.unknown.add('Nowhere')
        response = self.client.get('/', {'city': 'Nowhere'})
        self.assertContains(response, NOT_FOUND.split('.')[0].replace("'", '&#x27;'))
        self.assertContains(response, 'Lagos, NG')

    def test_first_visit_asks_for_a_city_without_calling_the_weather(self):
        response = self.client.get('/')
        self.assertContains(response, 'When will it rain where you are?')
        self.assertEqual(self.services.calls, [])

    def test_shared_links_point_to_an_image_with_its_full_address(self):
        response = self.client.get('/', secure=True)
        self.assertContains(response, 'property="og:image" content="https://testserver/static/og.png"')

    def test_a_plain_visit_opens_the_last_city_or_a_saved_one(self):
        FavoriteCity.objects.create(user=self.user, city='Lagos', country_code='NG')
        self.client.force_login(self.user)
        self.assertContains(self.client.get('/'), 'Lagos, NG')

    def test_dashboard_shows_every_part(self):
        response = self.client.get('/', {'city': 'Lagos'})
        for text in ['Rain likely in Lagos from 4 PM', 'Next 7 days', 'id="chart-data"', 'id="cells"',
                     'Feels like', 'UV now', 'Wind', 'Humidity', 'Sunrise']:
            self.assertContains(response, text)

    def test_backup_leaves_out_what_it_cannot_supply(self):
        self.services.down.add('open-meteo')
        with self.assertLogs('app.weather'):
            response = self.client.get('/', {'city': 'Lagos'})
        self.assertContains(response, 'Next 2 days')
        for text in ['id="chart-data"', 'id="cells"', 'UV now', 'data-day']:
            self.assertNotContains(response, text)

    def test_suggestions_link_to_cities(self):
        self.assertContains(self.client.get(reverse('suggestions'), {'city': 'Lag'}), '?city=Lagos,NG')

    def test_empty_search_offers_recent_searches(self):
        self.client.force_login(self.user)
        self.client.get('/', {'city': 'Lagos'})
        self.assertContains(self.client.get(reverse('suggestions')), 'Recent searches')

    def test_saved_cities_load_after_the_page(self):
        for city in ['Lagos', 'Abuja', 'Kano', 'Jos', 'Ibadan']:
            FavoriteCity.objects.create(user=self.user, city=city, country_code='NG')
        self.client.force_login(self.user)
        page = self.client.get('/', {'city': 'Lagos'})
        self.assertContains(page, 'hx-trigger="load"')
        self.assertContains(page, '+2 more')
        bar = self.client.get(reverse('saved_cities'), {'city': 'Lagos', 'country': 'NG'})
        self.assertNotContains(bar, 'hx-trigger="load"')
        self.assertContains(bar, 'Rain is close')

    def test_account_pages_open(self):
        for name in ['login', 'signup']:
            page = self.client.get(reverse(name))
            self.assertContains(page, 'novalidate')
            self.assertContains(page, 'data-reveal', count=1 if name == 'login' else 2)

    def test_page_works_and_credits_the_service_in_use(self):
        self.assertContains(self.client.get('/', {'city': 'Lagos'}), 'https://open-meteo.com/')
        cache.clear()
        self.services.down.add('open-meteo')
        with self.assertLogs('app.weather'):
            response = self.client.get('/', {'city': 'Lagos'})
        self.assertContains(response, 'Lagos, NG')
        self.assertContains(response, 'https://openweathermap.org/"')

    def test_only_searches_are_recorded_once_per_city(self):
        self.client.force_login(self.user)
        self.client.get('/')
        self.assertEqual(SearchHistory.objects.count(), 0)
        self.client.get('/', {'city': 'Lagos'})
        response = self.client.get('/', {'city': 'lagos'})
        self.assertEqual(SearchHistory.objects.count(), 1)
        self.assertEqual(response.context['recent_searches'], ['Lagos,NG'])

    def test_saved_city_keeps_its_spelling(self):
        self.client.force_login(self.user)
        self.client.post(reverse('save_favorite'), {'city': 'Rio de Janeiro', 'country': 'br'})
        self.assertEqual(FavoriteCity.objects.get().city, 'Rio de Janeiro')

    def test_older_title_cased_city_still_counts_as_saved(self):
        FavoriteCity.objects.create(user=self.user, city='Rio De Janeiro', country_code='NG')
        self.services.city = 'Rio de Janeiro'
        self.client.force_login(self.user)
        self.assertTrue(self.client.get('/', {'city': 'Rio'}).context['is_favorite'])

    def test_save_and_remove_update_button_and_list_together(self):
        self.client.force_login(self.user)
        data = {'city': 'Lagos', 'country': 'NG', 'current_city': 'Lagos', 'current_country': 'NG'}
        saved = self.client.post(reverse('save_favorite'), data)
        self.assertContains(saved, 'Saved')
        self.assertContains(saved, 'id="saved" hx-swap-oob="true"')
        self.assertContains(saved, 'data-key="Lagos,NG"')
        removed = self.client.post(reverse('remove_favorite'), data)
        self.assertContains(removed, 'Save city')
        self.assertNotContains(removed, 'data-key')

    def test_typed_text_cannot_inject_html(self):
        self.client.force_login(self.user)
        response = self.client.post(reverse('save_favorite'), {'city': '"><script>x</script>', 'country': 'NG'})
        self.assertNotContains(response, '<script>')
