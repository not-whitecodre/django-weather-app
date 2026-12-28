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


def fake_service(city='Lagos', offset=3600):
    current = {
        'name': city,
        'sys': {'country': 'NG'},
        'timezone': offset,
        'main': {'temp': 27, 'humidity': 80, 'pressure': 1010},
        'weather': [{'icon': '01d', 'description': 'clear sky'}],
        'wind': {'speed': 10},
    }
    forecast = {'list': [slot(1, 9, 22, 24), slot(1, 12, 25, 31), slot(1, 23, 19, 20), slot(2, 12, 23, 29)]}

    def get(url, **kwargs):
        return reply(current if url.endswith('/weather') else forecast)

    return get


class Base(TestCase):
    def setUp(self):
        cache.clear()
        patcher = patch('app.weather.requests.get', side_effect=fake_service())
        self.get = patcher.start()
        self.addCleanup(patcher.stop)


class WeatherDataTests(Base):
    def test_days_use_city_time_zone_with_real_high_and_low(self):
        forecast = get_weather({'q': 'Lagos'})['forecast']
        # 23:00 UTC on the 1st is already the 2nd in a UTC+1 city.
        self.assertEqual([day['date'] for day in forecast], [date(2030, 1, 1), date(2030, 1, 2)])
        self.assertEqual((forecast[0]['temp_min'], forecast[0]['temp_max']), (22, 31))
        self.assertEqual((forecast[1]['temp_min'], forecast[1]['temp_max']), (19, 29))

    def test_wind_is_converted_to_kilometres_per_hour(self):
        self.assertEqual(get_weather({'q': 'Lagos'})['current']['wind_speed'], 36.0)

    def test_calls_use_https_and_a_timeout(self):
        get_weather({'q': 'Lagos'})
        for call in self.get.call_args_list:
            self.assertTrue(call.args[0].startswith('https://'))
            self.assertEqual(call.kwargs['timeout'], 5)

    def test_results_are_reused(self):
        get_weather({'q': 'Lagos'})
        get_weather({'q': ' lagos '})
        self.assertEqual(self.get.call_count, 2)  # one current and one forecast call

    def test_errors_never_contain_the_key(self):
        self.get.side_effect = requests.ConnectionError(f'https://example.invalid/?appid={FAKE_KEY}')
        with self.assertLogs('app.weather') as logs, self.assertRaises(WeatherError) as raised:
            get_weather({'q': 'Lagos'})
        self.assertEqual(str(raised.exception), UNAVAILABLE)
        self.assertNotIn(FAKE_KEY, ' '.join(logs.output))


@override_settings(STORAGES=PLAIN_STORAGE)
class PageTests(Base):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user('ada', password='test-pass-123')

    def test_failed_search_keeps_last_good_result(self):
        self.client.get('/', {'city': 'Lagos'})
        cache.clear()
        working = fake_service()
        self.get.side_effect = lambda url, **kw: (
            reply({}, 404) if kw['params'].get('q') == 'Nowhere' else working(url))
        response = self.client.get('/', {'city': 'Nowhere'})
        self.assertContains(response, NOT_FOUND.split('.')[0].replace("'", '&#x27;'))
        self.assertContains(response, 'Lagos, NG')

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
        self.get.side_effect = fake_service('Rio de Janeiro')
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
