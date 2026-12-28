// Brings the dashboard to life. HTMX swaps #app when the city changes, and
// start() then wires up the new page.
(() => {
    const calm = matchMedia('(prefers-reduced-motion: reduce)').matches;
    const find = (selector, root = document) => root.querySelector(selector);
    const all = (selector, root = document) => [...root.querySelectorAll(selector)];
    const started = new WeakSet();

    let unit = 'C';
    try { unit = localStorage.getItem('unit') === 'F' ? 'F' : 'C'; } catch { /* Storage can be blocked. */ }
    let lastTemperature = null;   // Count from the previous city's temperature.
    let knownCities = null;       // So only a newly saved city drops in.
    let editing = false;
    let skyObserver, chartObserver;

    // Moving numbers

    function tween(duration, step) {
        if (calm || document.hidden) { step(1); return () => {}; }
        const began = performance.now();
        let frame = requestAnimationFrame(function tick(now) {
            const t = Math.min(1, Math.max(0, (now - began) / duration));
            step(1 - (1 - t) ** 3);
            if (t < 1) frame = requestAnimationFrame(tick);
        });
        return () => cancelAnimationFrame(frame);
    }

    const inUnit = celsius => unit === 'C' ? celsius : celsius * 1.8 + 32;
    const degrees = celsius => `${Math.round(inUnit(celsius))}°`;

    function countTo(element, from, to, format) {
        element.stopCounting?.();
        element.stopCounting = tween(900, t => { element.textContent = format(from + (to - from) * t); });
    }

    function showTemperatures(root) {
        for (const element of all('[data-c]', root)) element.textContent = degrees(+element.dataset.c);
        const button = find('#unit span');
        if (button) button.textContent = `°${unit}`;
    }

    function switchUnit(button) {
        const before = all('[data-c]').map(element => [element, inUnit(+element.dataset.c)]);
        unit = unit === 'C' ? 'F' : 'C';
        try { localStorage.setItem('unit', unit); } catch { /* It just won't be remembered. */ }
        for (const [element, value] of before) {
            countTo(element, value, inUnit(+element.dataset.c), n => `${Math.round(n)}°`);
        }
        find('span', button).textContent = `°${unit}`;
        restart(button, 'flip');
        chart?.label();
    }

    function restart(element, name) {
        element.classList.remove(name);
        void element.offsetWidth;
        element.classList.add(name);
    }

    // Messages

    function notify(text) {
        const box = find('#notices');
        if (!box) return;
        const notice = document.createElement('div'), words = document.createElement('p'), close = document.createElement('button');
        notice.className = 'notice error';
        words.textContent = text;
        close.type = 'button';
        close.dataset.dismiss = '';
        close.setAttribute('aria-label', 'Dismiss');
        close.innerHTML = '<svg><use href="#i-close"/></svg>';
        notice.append(words, close);
        box.replaceChildren(notice);
    }

    // Forms. Our own messages stand in for the browser's popups.

    function showFieldError(input, text) {
        const field = input.closest('.field'), error = document.createElement('p');
        clearFieldError(input);
        error.className = 'error';
        error.id = `${input.id}-error`;
        error.setAttribute('role', 'alert');
        error.textContent = text;
        field.append(error);
        input.setAttribute('aria-invalid', 'true');
        input.setAttribute('aria-describedby', error.id);
    }

    function clearFieldError(input) {
        all('.error', input.closest('.field')).forEach(error => error.remove());
        input.removeAttribute('aria-invalid');
    }

    function reveal(button, show) {
        const input = find('input', button.parentElement);
        input.type = show ? 'text' : 'password';
        button.setAttribute('aria-pressed', show);
        button.setAttribute('aria-label', button.getAttribute('aria-label').replace(/^\w+/, show ? 'Hide' : 'Show'));
    }

    // Runs before HTMX sees the event, so a stopped form is never sent.
    document.addEventListener('submit', event => {
        const form = event.target;
        if (form.id === 'find' && !find('#q').value.trim()) {
            event.preventDefault();
            event.stopImmediatePropagation();
            restart(find('#q'), 'shake');
            find('#q').focus();
            notify('Type a city name first.');
        }
        if (!form.closest('#account')) return;
        const inputs = all('.field input', form);
        for (const input of inputs) {
            clearFieldError(input);
            if (!input.value.trim()) {
                const label = find(`label[for="${input.id}"]`, form).textContent.toLowerCase();
                showFieldError(input, input.name === 'password2' ? 'Type your password again.' : `Enter your ${label}.`);
            }
        }
        const [first, second] = ['password1', 'password2'].map(name => form.elements[name]);
        if (first?.value && second?.value && first.value !== second.value) {
            showFieldError(second, "The two passwords don't match.");
        }
        const wrong = inputs.find(input => input.getAttribute('aria-invalid') === 'true');
        if (wrong) {
            event.preventDefault();
            restart(find('#account'), 'shake');
            wrong.focus();
        } else {
            // Hidden again before sending, so password managers recognise the fields.
            all('[data-reveal]', form).forEach(button => reveal(button, false));
        }
    }, true);

    // Location

    function locate(button) {
        if (!navigator.geolocation) return notify("This browser can't share your location. Search for your city instead.");
        if (button.classList.contains('locating')) return;
        button.classList.add('locating');
        navigator.geolocation.getCurrentPosition(({ coords }) => {
            const form = find('#here');
            if (!form) return;
            form.elements.lat.value = coords.latitude.toFixed(2);
            form.elements.lon.value = coords.longitude.toFixed(2);
            form.requestSubmit();
        }, error => {
            button.classList.remove('locating');
            notify(error.code === error.PERMISSION_DENIED
                ? 'Location is turned off for this site. Search for your city instead.'
                : "We couldn't find your location. Search for your city instead.");
        }, { timeout: 10000, maximumAge: 600000 });
    }

    // Search suggestions

    const showList = show => { const list = find('#list'); if (list) list.hidden = !show; };

    document.addEventListener('focusin', event => {
        if (event.target.id === 'q') showList(true);
        else if (!event.target.closest('#list')) showList(false);
    });
    document.addEventListener('pointerdown', event => { if (!event.target.closest('#find')) showList(false); });
    document.addEventListener('keydown', event => {
        if (!event.target.closest?.('#find')) return;
        if (event.key === 'Escape') { find('#q').focus(); showList(false); return; }
        if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
        const stops = [find('#q'), ...all('#list a')], at = stops.indexOf(event.target);
        if (at < 0) return;
        event.preventDefault();
        showList(true);
        stops[(at + (event.key === 'ArrowDown' ? 1 : stops.length - 1)) % stops.length].focus();
    });
    document.addEventListener('input', event => { if (event.target.id === 'q') showList(true); });

    // Sliding highlight

    function slideTo(group, button) {
        let thumb = find('.thumb', group);
        const isNew = !thumb;
        if (isNew) {
            thumb = document.createElement('span');
            thumb.className = 'thumb';
            thumb.style.transition = 'none';
            group.append(thumb);
        }
        thumb.style.width = `${button.offsetWidth}px`;
        thumb.style.height = `${button.offsetHeight}px`;
        thumb.style.transform = `translate(${button.offsetLeft}px, ${button.offsetTop}px)`;
        if (isNew) requestAnimationFrame(() => { thumb.style.transition = ''; });
        for (const other of all('[aria-pressed]', group)) other.setAttribute('aria-pressed', other === button);
    }

    // The days have no scrollbar, so the edge fades while there are more to see.
    function showMoreDays(days) {
        days.classList.toggle('more', days.scrollWidth - days.clientWidth - days.scrollLeft > 8);
    }

    // Rain ribbon

    function readRibbon() {
        const input = find('#hour'), bubble = find('#bubble');
        if (!input) return;
        const cells = all('#cells i'), at = +input.value, share = at / (cells.length - 1) * 100;
        cells.forEach((cell, i) => cell.classList.toggle('on', i === at));
        bubble.textContent = `${cells[at].dataset.label}: ${cells[at].dataset.chance}%`;
        bubble.style.left = `${share}%`;
        bubble.style.transform = `translateX(-${share}%)`;
        input.setAttribute('aria-valuetext', bubble.textContent);
    }

    // Hourly chart. The line morphs between days and between readings.

    let chart = null;

    function makeChart(data) {
        const svg = find('#chart'), input = find('#chart-hour');
        const clock = hour => `${hour % 12 || 12} ${hour < 12 ? 'AM' : 'PM'}`;
        const kinds = {
            temperature: { low: Math.min(...data.temperature) - 1, high: Math.max(...data.temperature) + 1, text: degrees },
            rain: { low: 0, high: 100, text: value => `${Math.round(value)}% chance` },
            wind: { low: 0, high: Math.max(20, ...data.wind), text: value => `${Math.round(value)} km/h` },
        };
        let day = 0, kind = 'temperature', at = 0, stop = () => {};
        const values = () => data[kind].slice(day * 24, day * 24 + 24);
        const heights = () => values().map(value => (value - kinds[kind].low) / (kinds[kind].high - kinds[kind].low));
        let line = Array(24).fill(0), dot = 0;   // What is on screen now, mid-morph included.

        svg.innerHTML = `${[0, 6, 12, 18, 23].map(hour => `<path class="grid" data-hour="${hour}"/><text data-hour="${hour}">${clock(hour)}</text>`).join('')}
            <path class="area"/><path class="line"/><path class="stem"/><circle class="dot" r="7"/><text class="label" y="17"></text>`;
        const [area, stroke, stem, circle, label] = ['.area', '.line', '.stem', '.dot', '.label'].map(name => find(name, svg));

        function draw() {
            const w = svg.clientWidth, h = svg.clientHeight, base = h - 30;
            const x = hour => 9 + hour * (w - 18) / 23, y = height => base - height * (base - 38);
            for (const mark of all('[data-hour]', svg)) {
                const hour = +mark.dataset.hour;
                if (mark.tagName === 'path') { mark.setAttribute('d', `M${x(hour)} 30V${base}`); continue; }
                mark.setAttribute('x', hour === 0 ? 0 : hour === 23 ? w : x(hour));
                mark.setAttribute('y', h - 8);
                mark.setAttribute('text-anchor', hour === 0 ? 'start' : hour === 23 ? 'end' : 'middle');
            }
            const points = line.map((height, hour) => `${x(hour).toFixed(1)} ${y(height).toFixed(1)}`).join('L');
            stroke.setAttribute('d', `M${points}`);
            area.setAttribute('d', `M${x(0)} ${base}L${points}L${x(23)} ${base}z`);
            const left = Math.floor(dot), right = Math.min(23, left + 1);
            const dotX = x(dot), dotY = y(line[left] + (line[right] - line[left]) * (dot - left));
            circle.setAttribute('cx', dotX);
            circle.setAttribute('cy', dotY);
            stem.setAttribute('d', `M${dotX} 26V${dotY}`);
            const half = label.getComputedTextLength() / 2;
            label.setAttribute('text-anchor', 'middle');
            label.setAttribute('x', Math.min(w - half, Math.max(half, dotX)));
        }

        function writeLabel() {
            const value = values()[at];
            label.textContent = `${clock(at)}: ${kinds[kind].text(value)}`;
            input.value = at;
            input.setAttribute('aria-valuetext', label.textContent);
        }

        function morph(duration) {
            const fromLine = line, fromDot = dot, toLine = heights(), toDot = at;
            writeLabel();
            stop();
            stop = tween(duration, t => {
                line = fromLine.map((height, i) => height + (toLine[i] - height) * t);
                dot = fromDot + (toDot - fromDot) * t;
                draw();
            });
        }

        const toPeak = () => { const list = values(); at = list.indexOf(Math.max(...list)); };
        toPeak();
        dot = at;
        morph(1100);
        return {
            draw,
            label() { writeLabel(); draw(); },
            pickHour(hour) { at = hour; morph(160); },
            pickDay(next) {
                day = next;
                toPeak();
                morph(600);
                const name = find('#chart-day');
                name.textContent = data.days[day];
                restart(name, 'swap');
            },
            pickKind(next) { kind = next; toPeak(); morph(600); },
        };
    }

    // Saved cities

    function startSaved(bar) {
        const cities = new Set(all('.chip', bar).map(chip => chip.dataset.key));
        if (knownCities) {
            for (const chip of all('.chip', bar)) {
                if (!knownCities.has(chip.dataset.key)) chip.classList.add('enter');
            }
        }
        knownCities = cities;
        if (editing) toggleSaved(true);
    }

    function toggleSaved(open) {
        const bar = find('#saved'), button = find('#edit');
        editing = open && !!button;
        if (!button) return;
        bar.classList.toggle('open', open);
        button.setAttribute('aria-expanded', open);
        button.textContent = open ? 'Done' : button.dataset.label;
    }

    function celebrate(save) {
        save.classList.add('pop');
        if (calm || !find('#star.saved', save)) return;
        for (let i = 0; i < 8; i++) {
            const spark = document.createElement('i');
            spark.style.setProperty('--turn', `${i * 45}deg`);
            save.append(spark);
            setTimeout(() => spark.remove(), 750);
        }
    }

    // Taps

    document.addEventListener('click', event => {
        const button = event.target.closest('button');
        if (!button) return;
        if (button.id === 'unit') switchUnit(button);
        else if (button.id === 'edit') toggleSaved(!find('#saved').classList.contains('open'));
        else if ('reveal' in button.dataset) reveal(button, button.getAttribute('aria-pressed') !== 'true');
        else if ('locate' in button.dataset) locate(button);
        else if ('dismiss' in button.dataset) {
            const notice = button.closest('.notice');
            notice.classList.add('leaving');
            setTimeout(() => notice.remove(), calm ? 0 : 200);
        } else if (button.dataset.day) {
            slideTo(find('#days'), button);
            button.scrollIntoView({ behavior: calm ? 'auto' : 'smooth', block: 'nearest', inline: 'nearest' });
            chart?.pickDay(+button.dataset.day);
        } else if (button.dataset.tab) {
            slideTo(find('#tabs'), button);
            chart?.pickKind(button.dataset.tab);
        }
    });
    document.addEventListener('input', event => {
        if (event.target.closest('.field')) clearFieldError(event.target);
        if (event.target.id === 'hour') readRibbon();
        if (event.target.id === 'chart-hour') chart?.pickHour(+event.target.value);
    });

    // Drag anywhere on the ribbon or chart to read an hour.
    function followFinger(area, input, inset) {
        const hours = +input.max;
        const move = event => {
            const box = area.getBoundingClientRect();
            const share = (event.clientX - box.left - inset) / (box.width - inset * 2);
            const hour = Math.min(hours, Math.max(0, inset ? Math.round(share * hours) : Math.floor(share * (hours + 1))));
            if (hour === +input.value) return;
            input.value = hour;
            input.dispatchEvent(new Event('input', { bubbles: true }));
        };
        area.addEventListener('pointerdown', event => {
            area.setPointerCapture?.(event.pointerId);
            move(event);
        });
        area.addEventListener('pointermove', event => { if (event.buttons) move(event); });
    }

    // A new page

    function start(app) {
        if (started.has(app)) return;
        started.add(app);

        const sky = find('#sky', app), art = find('#art', app);
        let painted = '';
        const paint = () => {
            const size = `${sky.clientWidth}x${sky.clientHeight}`;
            if (size === painted) return;
            painted = size;
            window.paintSky(sky, art, app.dataset.scene, app.dataset.falling);
        };
        art.classList.add('arrive');
        setTimeout(() => art.classList.remove('arrive'), 1600);
        paint();
        skyObserver?.disconnect();
        skyObserver = new ResizeObserver(paint);
        skyObserver.observe(sky);

        showTemperatures(app);
        const temperature = find('#temp', app);
        if (temperature) {
            const now = +temperature.dataset.c;
            countTo(temperature, inUnit(lastTemperature ?? now - 9), inUnit(now), n => `${Math.round(n)}°`);
            lastTemperature = now;
        }
        for (const element of all('[data-count]', app)) {
            countTo(element, 0, +element.dataset.count, n => String(Math.round(n)));
        }

        const say = find('#say', app);
        if (say && !calm) {
            const words = say.textContent.trim().split(/\s+/);
            say.replaceChildren(...words.flatMap((word, i) => {
                const span = document.createElement('span');
                span.textContent = word;
                span.style.setProperty('--i', i);
                return i ? [' ', span] : [span];
            }));
        }

        readRibbon();
        const ribbon = find('#cells', app), graph = find('#graph', app);
        if (ribbon) followFinger(ribbon, find('#hour', app), 0);
        if (graph) followFinger(graph, find('#chart-hour', app), 9);
        const days = find('#days', app);
        if (days) {
            days.addEventListener('scroll', () => showMoreDays(days), { passive: true });
            showMoreDays(days);
        }
        const saved = find('#saved', app);
        if (saved) startSaved(saved);

        chart = null;
        chartObserver?.disconnect();
        const data = find('#chart-data', app);
        if (data) {
            chart = makeChart(JSON.parse(data.textContent));
            const settle = () => {
                slideTo(find('#days'), find('#days [aria-pressed=true]'));
                slideTo(find('#tabs'), find('#tabs [aria-pressed=true]'));
                chart.draw();
                showMoreDays(find('#days'));
            };
            chartObserver = new ResizeObserver(settle);
            chartObserver.observe(find('#graph', app));
            document.fonts?.ready.then(() => { if (app.isConnected && chart) settle(); });
        }
    }

    // HTMX

    document.addEventListener('htmx:load', event => {
        const root = event.detail.elt;
        const app = root.id === 'app' ? root : find('#app', root);
        if (app) start(app);
        else if (root.id === 'saved') { showTemperatures(root); startSaved(root); }
        else if (root.id === 'save') celebrate(root);
    });
    document.addEventListener('submit', event => {
        const chip = event.target.closest('.chip');
        if (chip) chip.classList.add('leaving');
    });
    document.addEventListener('htmx:beforeSwap', event => {
        // Signed out in another tab: go and sign in, then come back here.
        if (event.detail.target?.id !== 'app' && event.detail.xhr.responseURL.includes('/accounts/login/')) {
            event.detail.shouldSwap = false;
            location.href = `/accounts/login/?next=${encodeURIComponent(location.pathname + location.search)}`;
        }
    });
    for (const failure of ['htmx:sendError', 'htmx:responseError', 'htmx:timeout']) {
        document.addEventListener(failure, event => {
            all('.leaving').forEach(element => element.classList.remove('leaving'));
            all('.locating').forEach(element => element.classList.remove('locating'));
            if (event.target.id !== 'q') notify("That didn't load. Check your connection and try again.");
        });
    }

    start(find('#app'));   // Works even if HTMX never loads.
})();
