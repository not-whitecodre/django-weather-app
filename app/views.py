from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import UserCreationForm
from django.http import HttpResponse, HttpResponseBadRequest
from django.shortcuts import render, redirect
from django.template.loader import render_to_string
from django.utils import timezone
from django.views.decorators.http import require_POST

from .models import FavoriteCity, SearchHistory
from .weather import WeatherError, get_weather

DEFAULT_LOCATION = {'q': 'London,UK'}


def _requested_location(request):
    """What the visitor asked for, or None on a plain page load."""
    if 'lat' in request.GET and 'lon' in request.GET:
        try:
            lat, lon = float(request.GET['lat']), float(request.GET['lon'])
        except ValueError:
            return None
        if -90 <= lat <= 90 and -180 <= lon <= 180:
            return {'lat': lat, 'lon': lon}
        return None
    city = request.GET.get('city', '').strip()
    return {'q': city} if city else None


def _record_search(user, current):
    """Keep one up-to-date row for each city the user searches."""
    name = f"{current['city']},{current['country']}"
    search = SearchHistory.objects.filter(user=user, city__iexact=name).first()
    search = search or SearchHistory(user=user)
    search.city = name
    for field in ('temperature', 'conditions', 'icon', 'humidity', 'wind_speed', 'pressure'):
        setattr(search, field, current[field])
    search.save()
    # searched_at is only set automatically when a row is first created.
    SearchHistory.objects.filter(pk=search.pk).update(searched_at=timezone.now())


def _recent_searches(user, limit=5):
    recent = {}
    for city in SearchHistory.objects.filter(user=user).values_list('city', flat=True).iterator():
        recent.setdefault(city.lower(), city)
        if len(recent) == limit:
            break
    return list(recent.values())


def _favorite_context(user, city, country):
    favorites = FavoriteCity.objects.filter(user=user)
    return {
        'favorites': favorites,
        'city': city,
        'country': country,
        'is_favorite': favorites.filter(city__iexact=city, country_code=country).exists(),
    }


def weather_view(request):
    requested = _requested_location(request)
    weather = None
    try:
        weather = get_weather(requested or DEFAULT_LOCATION)
    except WeatherError as error:
        messages.error(request, str(error))
        # Keep showing the last result that worked.
        try:
            weather = get_weather(request.session.get('last_location', DEFAULT_LOCATION))
        except WeatherError:
            pass
    else:
        if requested:
            request.session['last_location'] = requested
            if request.user.is_authenticated:
                _record_search(request.user, weather['current'])

    context = {'current': None, 'forecast': []}
    if weather:
        context.update(weather)
        if request.user.is_authenticated:
            current = weather['current']
            context.update(_favorite_context(request.user, current['city'], current['country']))
            context['recent_searches'] = _recent_searches(request.user)

    return render(request, 'weather.html', context)


def _favorite_response(request, main_target):
    """Return the part the visitor clicked, plus the other part updated in place."""
    context = _favorite_context(
        request.user,
        request.POST.get('current_city', ''),
        request.POST.get('current_country', ''),
    )
    other = 'favorites' if main_target == 'save_button' else 'save_button'
    html = render_to_string(f'partials/{main_target}.html', context, request)
    html += render_to_string(f'partials/{other}.html', {**context, 'oob': True}, request)
    return HttpResponse(html)


def _posted_city(request):
    city = request.POST.get('city', '').strip()
    country = request.POST.get('country', '').strip().upper()
    if city and len(city) <= 100 and country and len(country) <= 10:
        return city, country
    return None


@login_required
@require_POST
def save_favorite(request):
    posted = _posted_city(request)
    if not posted:
        return HttpResponseBadRequest('City and country are required.')
    city, country = posted
    saved = FavoriteCity.objects.filter(user=request.user, city__iexact=city, country_code=country)
    if not saved.exists():
        FavoriteCity.objects.create(user=request.user, city=city, country_code=country)
    return _favorite_response(request, 'save_button')


@login_required
@require_POST
def remove_favorite(request):
    posted = _posted_city(request)
    if not posted:
        return HttpResponseBadRequest('City and country are required.')
    city, country = posted
    FavoriteCity.objects.filter(user=request.user, city__iexact=city, country_code=country).delete()
    from_list = request.headers.get('HX-Target') == 'favorites-section'
    return _favorite_response(request, 'favorites' if from_list else 'save_button')


def signup(request):
    if request.method == 'POST':
        form = UserCreationForm(request.POST)
        if form.is_valid():
            form.save()
            return redirect('login')
    else:
        form = UserCreationForm()
    return render(request, 'registration/signup.html', {'form': form})
