from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import UserCreationForm
from django.http import HttpResponse, HttpResponseBadRequest
from django.shortcuts import render, redirect
from django.template.loader import render_to_string
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from .dashboard import build
from .models import FavoriteCity, SearchHistory
from .weather import WeatherError, get_weather, saved_weather, suggest_cities

SAVED_SHOWN = 3


def _requested_location(request):
    """What the visitor asked for, or None on a plain page load."""
    if 'lat' in request.GET and 'lon' in request.GET:
        try:
            lat, lon = float(request.GET['lat']), float(request.GET['lon'])
        except ValueError:
            return None
        if -90 <= lat <= 90 and -180 <= lon <= 180:
            # About 1 km: close enough for weather, and vaguer about where someone is.
            return {'lat': round(lat, 2), 'lon': round(lon, 2)}
        return None
    city = request.GET.get('city', '').strip()[:100]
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


def _favorite_context(user, city, country, cached_only=False):
    """The saved cities bar and save button. `city` is the one on screen."""
    favorites = list(FavoriteCity.objects.filter(user=user))
    glances = saved_weather([f'{fav.city},{fav.country_code}' for fav in favorites], cached_only)
    saved = [
        {
            'city': fav.city,
            'country': fav.country_code,
            'here': fav.city.lower() == city.lower() and fav.country_code == country,
            'glance': glances.get(f'{fav.city},{fav.country_code}'),
        }
        for fav in favorites
    ]
    return {
        'saved': saved,
        'saved_hidden': max(0, len(saved) - SAVED_SHOWN),
        'saved_waiting': cached_only and len(glances) < len(saved),
        'city': city,
        'country': country,
        'is_favorite': any(item['here'] for item in saved),
    }


def _starting_location(request):
    """Where to open for someone who hasn't searched: their last city, or a saved one."""
    if 'last_location' in request.session:
        return request.session['last_location']
    if request.user.is_authenticated:
        favorite = FavoriteCity.objects.filter(user=request.user).first()
        if favorite:
            return {'q': f'{favorite.city},{favorite.country_code}'}
    return None


def weather_view(request):
    requested = _requested_location(request)
    location = requested or _starting_location(request)
    weather = None
    if location:
        try:
            weather = get_weather(location)
        except WeatherError as error:
            messages.error(request, str(error))
            # Keep showing the last result that worked.
            last = request.session.get('last_location')
            if last and last != location:
                try:
                    weather = get_weather(last)
                except WeatherError:
                    pass
        else:
            if requested:
                request.session['last_location'] = requested
                # A point without a country has no name worth remembering.
                if request.user.is_authenticated and weather['current']['country']:
                    _record_search(request.user, weather['current'])

    context = {'scene': 'day', 'city': '', 'country': ''}
    if weather:
        context.update(build(weather))
        context.update(city=weather['current']['city'], country=weather['current']['country'])
    if request.user.is_authenticated:
        context.update(_favorite_context(request.user, context['city'], context['country'], cached_only=True))
        context['recent_searches'] = _recent_searches(request.user)
    return render(request, 'weather.html', context)


@require_GET
def suggestions(request):
    """Cities for the search box, or recent searches while it's empty."""
    text = request.GET.get('city', '').strip()
    context = {'text': text}
    if text:
        context['cities'] = suggest_cities(text)
    elif request.user.is_authenticated:
        context['recent_searches'] = _recent_searches(request.user)
    return render(request, 'partials/suggestions.html', context)


@login_required
@require_GET
def saved_cities(request):
    """The saved cities bar with temperatures, loaded after the page."""
    context = _favorite_context(request.user, request.GET.get('city', ''), request.GET.get('country', ''))
    return render(request, 'partials/saved.html', context)


def _favorite_response(request):
    """Return the save button, plus the saved cities bar updated in place."""
    context = _favorite_context(
        request.user, request.POST.get('current_city', ''), request.POST.get('current_country', ''))
    html = render_to_string('partials/save_button.html', context, request)
    html += render_to_string('partials/saved.html', {**context, 'oob': True}, request)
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
    return _favorite_response(request)


@login_required
@require_POST
def remove_favorite(request):
    posted = _posted_city(request)
    if not posted:
        return HttpResponseBadRequest('City and country are required.')
    city, country = posted
    FavoriteCity.objects.filter(user=request.user, city__iexact=city, country_code=country).delete()
    return _favorite_response(request)


def signup(request):
    if request.method == 'POST':
        form = UserCreationForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, 'Account created. Sign in to save your cities.')
            return redirect('login')
    else:
        form = UserCreationForm()
    return render(request, 'registration/signup.html', {'form': form})
