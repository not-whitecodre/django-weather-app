from datetime import date, datetime, timezone
from unittest.mock import Mock, patch

import requests
from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from .models import FavoriteCity, SearchHistory
from .weather import NOT_FOUND, UNAVAILABLE, WeatherError, get_weather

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
                {'name': self.city, 'country_code': 'NG', 'latitude': 6.45, 'longitude': 3.39}]})
        if service == 'open-meteo':
            return reply({
                'current': {
                    'time': '2030-01-01T00:30', 'temperature_2m': 27.6, 'relative_humidity_2m': 80,
                    'is_day': 0, 'weather_code': 61, 'wind_speed_10m': 12.2, 'pressure_msl': 1010.6},
                'daily': {
                    'time': ['2030-01-01', '2030-01-02'], 'weather_code': [0, 95],
                    'temperature_2m_max': [33.0, 31.5], 'temperature_2m_min': [24.1, 23.0]},
            })
        if params.get('q') in self.unknown:
            return reply({}, 404)
        if url.endswith('/weather'):
            return reply({
                'name': self.city, 'sys': {'country': 'NG'}, 'timezone': 3600,
                'main': {'temp': 27, 'humidity': 80, 'pressure': 1010},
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


@override_settings(STORAGES=PLAIN_STORAGE)
class PageTests(Base):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user('ada', password='test-pass-123')

    def test_failed_search_keeps_last_good_result(self):
        self.client.get('/', {'city': 'Lagos'})
        self.services.unknown.add('Nowhere')
        response = self.client.get('/', {'city': 'Nowhere'})
        self.assertContains(response, NOT_FOUND.split('.')[0].replace("'", '&#x27;'))
        self.assertContains(response, 'Lagos, NG')

    def test_page_works_and_credits_the_service_in_use(self):
        self.assertContains(self.client.get('/'), 'https://open-meteo.com/')
        cache.clear()
        self.services.down.add('open-meteo')
        with self.assertLogs('app.weather'):
            response = self.client.get('/')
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
        self.assertContains(saved, '★ Saved')
        self.assertContains(saved, 'id="favorites-section" hx-swap-oob="true"')
        removed = self.client.post(reverse('remove_favorite'), data, headers={'HX-Target': 'favorites-section'})
        self.assertContains(removed, 'No favorites yet')
        self.assertContains(removed, 'id="save-button" hx-swap-oob="true"')
        self.assertContains(removed, 'Save Location')

    def test_typed_text_cannot_inject_html(self):
        self.client.force_login(self.user)
        response = self.client.post(reverse('save_favorite'), {'city': '"><script>x</script>', 'country': 'NG'})
        self.assertNotContains(response, '<script>')
