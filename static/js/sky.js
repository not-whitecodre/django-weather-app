// Paints the sky, sun or moon, weather and rooftops behind the page.
// Colours come from the CSS variables, and all movement is in the CSS.
window.paintSky = function (sky, svg, scene, falling) {
    const w = sky.clientWidth, h = sky.clientHeight;
    if (!w || !h) return;
    const wide = w > 760, ground = h - 90;
    const cx = w * (wide ? 0.8 : 0.82), size = wide ? 62 : 36;
    const cy = scene === 'dawn' ? ground - 60 : h * (wide ? 0.36 : 0.42);
    svg.setAttribute('viewBox', `0 0 ${w} ${h}`);

    const cloud = (x, y, scale, opacity) =>
        `<g transform="translate(${x} ${y}) scale(${scale})" opacity="${opacity}"><path class="drift" fill="#fff" d="M0 40a22 22 0 0 1 6-43 34 34 0 0 1 64-8 26 26 0 0 1 40 18 17 17 0 0 1-2 33z"/></g>`;

    let art = '';
    if (scene === 'night' && !falling) {
        for (let i = 0; i < 46; i++) {
            art += `<circle${i % 4 ? '' : ` class="twinkle" style="animation-delay:-${(i % 7) * 0.6}s"`} cx="${(i * 197 + 31) % w}" cy="${(i * 83 + 17) % (h * 0.6)}" r="${i % 5 ? 1 : 1.8}" fill="#fff" opacity=".6"/>`;
        }
        art += `<g class="orb"><circle cx="${cx}" cy="${cy}" r="${size}" fill="var(--sun)"/><circle cx="${cx - size * 0.42}" cy="${cy - size * 0.2}" r="${size * 0.86}" fill="var(--sky2)"/></g>`;
    } else if (scene === 'day' || scene === 'dawn') {
        art += `<g class="orb"><circle cx="${cx}" cy="${cy}" r="${size * 1.7}" fill="var(--sun)" opacity=".2"/><circle cx="${cx}" cy="${cy}" r="${size}" fill="var(--sun)"/></g>`;
        art += cloud(cx - size * 0.7, cy + size * 0.35, wide ? 0.95 : 0.55, 0.92);
    } else {
        art += cloud(w * 0.5, h * 0.3, wide ? 1.9 : 1.1, 0.2) + cloud(w * 0.68, h * 0.38, wide ? 2.2 : 1.05, 0.28);
    }

    if (falling) {
        // Two stacked copies of one tile, so the loop has no visible seam.
        const snow = falling === 'snow', tile = 320;
        let drops = '';
        for (let i = 0; i < Math.min(110, w / 9); i++) {
            const x = (i * 67) % (w + 40), y = (i * 41) % tile;
            for (let copy = -1; copy <= Math.ceil(h / tile); copy++) {
                const top = y + copy * tile;
                drops += snow ? `M${x} ${top}h.1` : `M${x} ${top}l-5 18`;
            }
        }
        art += `<path class="fall" style="--tile:${tile}px;--slant:${snow ? 0 : -89}px;--fall:${snow ? 7 : 0.75}s" d="${drops}" stroke="#fff" stroke-width="${snow ? 4 : 1.6}" stroke-linecap="round" opacity="${snow ? 0.6 : 0.3}"/>`;
    }

    let hills = `M0 ${ground - 34}`;
    for (let x = 0; x <= w + 80; x += 80) {
        hills += `Q${x + 40} ${ground - 34 - 22 * (1 + Math.sin(x * 0.013))} ${x + 80} ${ground - 34}`;
    }
    art += `<path d="${hills}V${h}H0z" fill="var(--far)"/>`;

    // Rooftops, with a water tank or a palm between some of them.
    let town = '';
    for (let x = -20, i = 0; x < w; i++) {
        const width = 54 + (i * 37) % 46, top = ground - 6 - (i * 29) % 26, right = x + width;
        town += `<path d="M${x} ${h}V${top}h${width}V${h}zM${x - 6} ${top + 1}L${x + width / 2} ${top - 17}L${right + 6} ${top + 1}z"/>`;
        const tank = i % 3 === 1, palm = i % 4 === 2;
        if (tank) {
            town += `<path d="M${right + 8} ${h}V${top - 26}m16 ${h - top + 26}V${top - 26}" stroke="var(--near)" stroke-width="3"/><rect x="${right + 3}" y="${top - 46}" width="26" height="22" rx="4"/>`;
        }
        if (palm) {
            const px = right + 14, py = top - 46;
            const fronds = [[-30, 8], [-24, -12], [0, -22], [24, -12], [30, 8]]
                .map(([a, b]) => `M${px} ${py}q${a * 0.6} ${b - 12} ${a} ${b + 6}q${-a * 0.5} -6 ${-a} ${-b - 6}z`).join('');
            town += `<path d="M${px} ${h}Q${px - 5} ${top} ${px} ${py}" stroke="var(--near)" stroke-width="5" fill="none"/><path class="sway" d="${fronds}"/>`;
        }
        x = right + (tank || palm ? 34 : 4);
    }
    art += `<g fill="var(--near)">${town}</g><rect y="${h - 52}" width="${w}" height="60" fill="var(--land)"/>`;
    svg.innerHTML = art;
};
