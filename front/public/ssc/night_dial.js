// Tonight's night dial: a 24-hour face, midnight up, with the sky overhead inside it.
// Three rings run round the sky: the plan outermost, then how dark the sky is, then the
// roof against the dome it covers. The hand is now. Dragging round the rings, hovering,
// or the arrow keys read any other minute, and everything inside turns to it.
//
// The server sends the night as data (roof/sky_chart.py, _dial) inside #t-night, which
// polls morph. This draws it into #t-dial beside it, which nothing else touches. Every
// clock shown is the site's, from the server. Design: front/DESIGN.md, "Night dial".
(function () {
  const section = document.getElementById("t-sky");
  const host = document.getElementById("t-dial");
  const source = document.getElementById("t-night");
  if (!section || !host || !source) return;

  const RAD = Math.PI / 180;
  // The brightest stars: name, RA in hours, Dec in degrees, magnitude. Enough to know
  // the sky by, and to match what the pier camera shows.
  const STARS = [["Polaris",2.53,89.26,2.0],["Vega",18.62,38.78,0.0],["Deneb",20.69,45.28,1.3],["Altair",19.85,8.87,0.8],["Capella",5.28,46.0,0.1],["Aldebaran",4.60,16.51,0.9],["Sirius",6.75,-16.72,-1.5],["Rigel",5.24,-8.2,0.1],["Betelgeuse",5.92,7.41,0.5],["Procyon",7.65,5.22,0.4],["Fomalhaut",22.96,-29.62,1.2],["Pollux",7.76,28.03,1.1],["Castor",7.58,31.89,1.6],["Arcturus",14.26,19.18,0.0],["Regulus",10.14,11.97,1.4],["Spica",13.42,-11.16,1.0],["Antares",16.49,-26.43,1.1],["Bellatrix",5.42,6.35,1.6],["Alnilam",5.60,-1.2,1.7],["Alnitak",5.68,-1.94,1.8],["Mintaka",5.53,-0.3,2.2],["Saiph",5.80,-9.67,2.1],["Elnath",5.44,28.61,1.7],["Alpheratz",0.14,29.09,2.1],["Mirfak",3.41,49.86,1.8],["Dubhe",11.06,61.75,1.8],["Merak",11.03,56.38,2.4],["Phecda",11.90,53.69,2.4],["Megrez",12.26,57.03,3.3],["Alioth",12.90,55.96,1.8],["Mizar",13.40,54.93,2.2],["Alkaid",13.79,49.31,1.9],["Schedar",0.675,56.54,2.2],["Caph",0.153,59.15,2.3],["Navi",0.945,60.72,2.4],["Ruchbah",1.43,60.24,2.7],["Segin",1.91,63.67,3.4],["Hamal",2.12,23.46,2.0],["Algol",3.14,40.96,2.1],["Almach",2.065,42.33,2.2],["Mirach",1.16,35.62,2.1],["Diphda",0.73,-17.99,2.0],["Enif",21.74,9.88,2.4],["Markab",23.08,15.21,2.5],["Scheat",23.06,28.08,2.4],["Algenib",0.22,15.18,2.8],["Sadr",20.37,40.26,2.2],["Albireo",19.51,27.96,3.1],["Gienah",20.77,33.97,2.5],["Fawaris",19.75,45.13,2.9],["Kochab",14.85,74.16,2.1],["Alhena",6.63,16.4,1.9],["Menkalinan",6.0,44.95,1.9],["Eltanin",17.94,51.49,2.2],["Alderamin",21.31,62.59,2.5],["Rasalhague",17.58,12.56,2.1],["Tarazed",19.77,10.61,2.7],["Sulafat",18.98,32.69,3.2],["Sheliak",18.83,33.36,3.5],["Menkar",3.04,4.09,2.5],["Alcyone",3.79,24.1,2.9],["Errai",23.66,77.63,3.2],["Alfirk",21.48,70.56,3.2],["Denebola",11.82,14.57,2.1],["Alphard",9.46,-8.66,2.0]];
  const LINES = "Deneb-Sadr Sadr-Albireo Gienah-Sadr Sadr-Fawaris Caph-Schedar Schedar-Navi Navi-Ruchbah Ruchbah-Segin Dubhe-Merak Merak-Phecda Phecda-Megrez Megrez-Dubhe Megrez-Alioth Alioth-Mizar Mizar-Alkaid Betelgeuse-Bellatrix Betelgeuse-Alnitak Bellatrix-Mintaka Mintaka-Alnilam Alnilam-Alnitak Alnitak-Saiph Mintaka-Rigel Saiph-Rigel Markab-Scheat Scheat-Alpheratz Alpheratz-Algenib Algenib-Markab Alpheratz-Mirach Mirach-Almach Vega-Sheliak Sheliak-Sulafat Sulafat-Vega Alderamin-Alfirk Alfirk-Errai Altair-Tarazed Castor-Pollux Capella-Menkalinan Capella-Elnath"
    .split(" ").map((pair) => pair.split("-").map((name) => STARS.findIndex((s) => s[0] === name)));
  const NAMED = new Set(["Polaris", "Vega", "Deneb", "Altair", "Capella", "Aldebaran", "Sirius", "Rigel", "Betelgeuse", "Fomalhaut", "Procyon", "Arcturus"]);
  const ROOF = { open: "Open", closed: "Closed", unknown: "No record", "fc-open": "Likely open", "fc-maybe": "Might open", "fc-closed": "Likely closed" };
  const ROOF_SENTENCE = { closed: "Roof closed", "fc-closed": "Roof likely closed", "fc-maybe": "Roof might open" };

  host.innerHTML = '<div class="ssc-dial__face"><div class="ssc-dial__draw"></div><svg class="ssc-dial__hit" aria-hidden="true"><circle class="ssc-dial__grab" fill="none"/></svg></div><div class="ssc-dial__side"></div>';
  const face = host.querySelector(".ssc-dial__face");
  const draw = host.querySelector(".ssc-dial__draw");
  const hit = host.querySelector(".ssc-dial__hit");
  const grab = host.querySelector(".ssc-dial__grab");
  const side = host.querySelector(".ssc-dial__side");

  let at = null; // the minute being read, as a percentage of the span; null is now
  let byKey = false;
  let cached = { text: null, data: null };

  function data() {
    const el = source.querySelector(".ssc-dial__data");
    if (!el) return null;
    if (el.textContent !== cached.text) {
      try { cached = { text: el.textContent, data: JSON.parse(el.textContent) }; } catch (_) { cached = { text: el.textContent, data: null }; }
    }
    return cached.data;
  }
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
  const theme = () => document.documentElement.dataset.theme || "night";
  const azMix = (a, b, f) => (a + (((b - a + 540) % 360) - 180) * f + 360) % 360;

  // Where a percentage falls between two samples. The last step can be a short one.
  function seat(d, p) {
    const S = d.samples, n = S.length - 1;
    let i = Math.max(0, Math.min(n - 1, Math.floor((p / 100) * n)));
    while (i > 0 && S[i][0] > p) i--;
    while (i < n - 1 && S[i + 1][0] < p) i++;
    const w = S[i + 1][0] - S[i][0];
    return { i, f: w > 0 ? Math.max(0, Math.min(1, (p - S[i][0]) / w)) : 0 };
  }
  function sample(d, p) {
    const { i, f } = seat(d, p), a = d.samples[i], b = d.samples[i + 1], mix = (k) => a[k] + (b[k] - a[k]) * f;
    return { sun: mix(1), sunAz: azMix(a[2], b[2], f), moon: mix(3), moonAz: azMix(a[4], b[4], f), lit: mix(5) };
  }
  function trackAt(d, target, p) {
    if (!target.track) return null;
    const { i, f } = seat(d, p), a = target.track[i], b = target.track[i + 1];
    return [a[0] + (b[0] - a[0]) * f, azMix(a[1], b[1], f)];
  }
  // The site's clock at a percentage, in minutes of the day, from the clocks either side.
  function minutesAt(d, p) {
    const { i, f } = seat(d, p), m = (text) => parseInt(text.slice(0, 2), 10) * 60 + parseInt(text.slice(3, 5), 10);
    const a = m(d.clocks[i]);
    let b = m(d.clocks[i + 1]);
    if (b < a) b += 1440;
    return (a + (b - a) * f) % 1440;
  }
  function clockAt(d, p) {
    const m = Math.round(minutesAt(d, p)) % 1440;
    return String(Math.floor(m / 60)).padStart(2, "0") + ":" + String(m % 60).padStart(2, "0");
  }
  function crossings(d, k, level) {
    const out = [], S = d.samples;
    for (let i = 1; i < S.length; i++) {
      const a = S[i - 1][k] - level, b = S[i][k] - level;
      if ((a < 0) !== (b < 0) && a !== b) out.push({ p: S[i - 1][0] + ((0 - a) / (b - a)) * (S[i][0] - S[i - 1][0]), up: b >= 0 });
    }
    return out;
  }
  const twilightOf = (sun) => (sun >= 0 ? 1 : Math.max(0, (sun + 18) / 18));
  // How much the moon lights the sky: its phase times its height, once the sun is out of it.
  const washOf = (q) => (q.lit / 100) * Math.max(0, Math.sin(q.moon * RAD)) * (1 - twilightOf(q.sun));
  function skyWords(q) {
    const wash = washOf(q);
    if (q.sun >= -0.833) return "Daylight";
    if (q.sun >= -6) return "Civil twilight";
    if (q.sun >= -12) return "Nautical twilight";
    if (q.sun >= -18) return "Astronomical twilight";
    return wash > 0.45 ? "Dark, bright moonlight" : wash > 0.12 ? "Dark, some moonlight" : "Dark sky";
  }
  function phaseName(lit, waxing) {
    if (lit < 3) return "New moon";
    if (lit > 97) return "Full moon";
    if (lit >= 45 && lit <= 55) return waxing ? "First quarter" : "Last quarter";
    return (waxing ? "Waxing " : "Waning ") + (lit < 50 ? "crescent" : "gibbous");
  }
  const compass = (az) => ["N", "NE", "E", "SE", "S", "SW", "W", "NW"][Math.round(az / 45) % 8];

  // The sky's colour from the sun's depth, the moon's wash and the height above the
  // horizon (0 to 1). This is the one place colour is worked out rather than taken from
  // a token, because it is the data. Night dims it; Red keeps only its brightness.
  function ramp(v, stops) {
    for (let i = 1; i < stops.length; i++) {
      if (v <= stops[i][0]) {
        const a = stops[i - 1], b = stops[i], f = (v - a[0]) / (b[0] - a[0]);
        return a[1].map((c, j) => c + (b[1][j] - c) * f);
      }
    }
    return stops[stops.length - 1][1];
  }
  function skyRGB(sun, wash, height) {
    const tw = twilightOf(sun), day = Math.max(0, Math.min(1, sun / 12));
    let zenith = ramp(tw, [[0, [4, 6, 13]], [0.34, [9, 17, 42]], [0.67, [22, 44, 88]], [1, [52, 88, 142]]]);
    let horizon = ramp(tw, [[0, [9, 12, 24]], [0.34, [32, 30, 64]], [0.67, [124, 72, 74]], [0.9, [214, 128, 70]], [1, [236, 172, 98]]]);
    zenith = zenith.map((c, j) => c + ([78, 128, 190][j] - c) * day);
    horizon = horizon.map((c, j) => c + ([196, 208, 224][j] - c) * day);
    const f = Math.pow(height, 0.55), moonlight = [26, 34, 58];
    return zenith.map((c, j) => horizon[j] + (c - horizon[j]) * f + wash * moonlight[j]);
  }
  function paint(c) {
    const mode = theme();
    if (mode === "red") c = [Math.min(70, 0.3 * c[0] + 0.59 * c[1] + 0.11 * c[2]), 0, 0];
    else if (mode === "night") c = c.map((v) => v * 0.9);
    return "rgb(" + c.map((v) => Math.round(v)).join(",") + ")";
  }
  function starAltAz(d, raHours, dec, p) {
    const H = (d.lst0 + (p / 100) * d.span_h * 1.0027379 - raHours) * 15 * RAD, de = dec * RAD, la = d.lat * RAD;
    const alt = Math.asin(Math.sin(de) * Math.sin(la) + Math.cos(de) * Math.cos(la) * Math.cos(H));
    const az = Math.atan2(-Math.cos(de) * Math.sin(H), Math.sin(de) * Math.cos(la) - Math.cos(de) * Math.sin(la) * Math.cos(H));
    return [alt / RAD, (az / RAD + 360) % 360];
  }
  // A moon disc showing its phase. Waxing is lit on the right as seen from the north.
  function moonDisc(x, y, r, lit, waxing) {
    const rx = (Math.abs(1 - (2 * lit) / 100) * r).toFixed(2);
    return `<g transform="translate(${x.toFixed(1)} ${y.toFixed(1)})${waxing ? "" : " scale(-1 1)"}"><circle r="${r}" class="ssc-dial__shade"/><path class="f-ink" d="M0-${r}A${r} ${r} 0 0 1 0 ${r}A${rx} ${r} 0 0 ${lit < 50 ? 0 : 1} 0-${r}Z"/></g>`;
  }
  const roofAt = (d, p) => d.roof.find((r) => p >= r[0] && p <= r[1]);
  const reasonAt = (d, p) => (d.reasons.find((r) => p >= r[0] && p <= r[1]) || [])[2];

  const DEFS =
    '<pattern id="ssc-dial-h4" width="5" height="5" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="1.6" height="5" class="f-red"/></pattern>' +
    '<pattern id="ssc-dial-h6" width="8" height="8" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="1.5" height="8" class="f-red"/></pattern>' +
    '<pattern id="ssc-dial-dots" width="8" height="8" patternUnits="userSpaceOnUse"><circle cx="2" cy="2" r="1.2" class="f-orange"/></pattern>' +
    '<pattern id="ssc-dial-slats" width="14" height="14" patternUnits="userSpaceOnUse"><rect width="14" height="14" class="ssc-dial__cover"/><rect width="1" height="14" class="f-ink2" opacity=".28"/></pattern>';

  // The sky overhead at one minute: north up, east left, the zenith in the middle.
  function dome(d, p, c, R) {
    const q = sample(d, p), wash = washOf(q), tw = twilightOf(q.sun), dark = Math.pow(1 - tw, 1.3) * (1 - 0.55 * wash);
    const P = (alt, az, k) => { const r = ((R * (90 - alt)) / 90) * (k || 1); return [c - r * Math.sin(az * RAD), c - r * Math.cos(az * RAD)]; };
    const pt = (alt, az) => P(alt, az).map((v) => v.toFixed(1)).join(",");
    const sunRim = P(0, q.sunAz), moonXY = P(Math.max(q.moon, 0), q.moonAz), glow = paint(skyRGB(q.sun, 0, 0)), halo = paint([150, 170, 215]);
    let o = `<defs><clipPath id="ssc-dial-disc"><circle cx="${c}" cy="${c}" r="${R}"/></clipPath>
      <radialGradient id="ssc-dial-sky" cx="${c}" cy="${c}" r="${R}" gradientUnits="userSpaceOnUse"><stop offset="0" stop-color="${paint(skyRGB(q.sun, wash, 1))}"/><stop offset=".6" stop-color="${paint(skyRGB(q.sun, wash, 0.45))}"/><stop offset="1" stop-color="${paint(skyRGB(q.sun, wash, 0))}"/></radialGradient>
      <radialGradient id="ssc-dial-sun" cx="${sunRim[0].toFixed(1)}" cy="${sunRim[1].toFixed(1)}" r="${(R * 1.25).toFixed(1)}" gradientUnits="userSpaceOnUse"><stop offset="0" stop-color="${glow}" stop-opacity="${(tw * 0.95).toFixed(2)}"/><stop offset="1" stop-color="${glow}" stop-opacity="0"/></radialGradient>
      <radialGradient id="ssc-dial-moon" cx="${moonXY[0].toFixed(1)}" cy="${moonXY[1].toFixed(1)}" r="${(R * 0.55).toFixed(1)}" gradientUnits="userSpaceOnUse"><stop offset="0" stop-color="${halo}" stop-opacity="${(q.moon > 0 ? (q.lit / 100) * 0.4 * (1 - tw) : 0).toFixed(2)}"/><stop offset="1" stop-color="${halo}" stop-opacity="0"/></radialGradient></defs>`;
    o += `<circle cx="${c}" cy="${c}" r="${R}" fill="url(#ssc-dial-sky)"/><g clip-path="url(#ssc-dial-disc)"><circle cx="${c}" cy="${c}" r="${R}" fill="url(#ssc-dial-sun)"/><circle cx="${c}" cy="${c}" r="${R}" fill="url(#ssc-dial-moon)"/>`;

    // Stars and their figures, as bright as the sky is dark.
    if (dark > 0.04) {
      const pos = STARS.map((s) => starAltAz(d, s[1], s[2], p)), xy = pos.map((a) => P(a[0], a[1]));
      for (const [a, b] of LINES) {
        if (pos[a][0] > 0 && pos[b][0] > 0) o += `<line x1="${xy[a][0].toFixed(1)}" y1="${xy[a][1].toFixed(1)}" x2="${xy[b][0].toFixed(1)}" y2="${xy[b][1].toFixed(1)}" class="s-ink" opacity="${(0.2 * dark).toFixed(2)}"/>`;
      }
      STARS.forEach(function (s, i) {
        if (pos[i][0] <= 0) return;
        const op = Math.min(1, dark * Math.max(0.4, 1.1 - s[3] * 0.2) * (0.5 + (0.5 * pos[i][0]) / 40));
        o += `<circle cx="${xy[i][0].toFixed(1)}" cy="${xy[i][1].toFixed(1)}" r="${Math.max(0.8, ((2.5 - s[3] * 0.55) * R) / 150).toFixed(2)}" class="f-ink" opacity="${op.toFixed(2)}"/>`;
        if (NAMED.has(s[0]) && R > 110 && pos[i][0] > 8) o += `<text x="${(xy[i][0] + 6).toFixed(1)}" y="${(xy[i][1] + 3.5).toFixed(1)}" class="f-ink2" opacity="${(op * 0.7).toFixed(2)}">${s[0]}</text>`;
      });
    }

    // Height rings, and the sky below the planner's altitude limit shaded out.
    const ringAt = (alt) => (R * (90 - alt)) / 90;
    if (d.min_alt > 0) {
      const r = ringAt(d.min_alt);
      o += `<path fill-rule="evenodd" class="ssc-dial__low" d="M${c - R},${c}a${R},${R} 0 1 0 ${2 * R},0a${R},${R} 0 1 0 ${-2 * R},0ZM${c - r},${c}a${r},${r} 0 1 0 ${2 * r},0a${r},${r} 0 1 0 ${-2 * r},0Z"/><circle cx="${c}" cy="${c}" r="${r}" class="s-ink" fill="none" opacity=".28" stroke-dasharray="2 4"/><text x="${c + 3}" y="${(c + r - 3).toFixed(1)}" class="f-ink2" opacity=".6">${Math.round(d.min_alt)}°</text>`;
    }
    for (const alt of [30, 60]) {
      o += `<circle cx="${c}" cy="${c}" r="${ringAt(alt)}" class="s-ink" fill="none" opacity=".1"/>`;
      if (Math.abs(alt - d.min_alt) > 8) o += `<text x="${c + 3}" y="${(c + ringAt(alt) - 3).toFixed(1)}" class="f-ink2" opacity=".6">${alt}°</text>`;
    }

    // The moon's road across the night.
    const road = d.samples.filter((r) => r[3] > 0).map((r) => pt(r[3], r[4]));
    if (road.length > 1) o += `<path d="M${road.join(" L")}" fill="none" class="s-ink" opacity=".35" stroke-dasharray="1 5" stroke-linecap="round" stroke-width="1.5"/>`;

    // Each target: the path it takes while it's imaged, and the scope on it at this minute.
    let pointing = null;
    for (const t of d.targets) {
      const on = p >= t.start && p <= t.end;
      if (on) pointing = t;
      if (!t.track) continue;
      const seg = d.samples.map((r, i) => [r[0], t.track[i]]).filter(([sp, a]) => sp >= t.start - 0.6 && sp <= t.end + 0.6 && a[0] > 0).map(([, a]) => pt(a[0], a[1]));
      const first = trackAt(d, t, t.start), last = trackAt(d, t, t.end);
      if (first[0] > 0) seg.unshift(pt(first[0], first[1]));
      if (last[0] > 0) seg.push(pt(last[0], last[1]));
      if (seg.length > 1) o += `<path d="M${seg.join(" L")}" fill="none" class="s-sky-accent" stroke-width="${on ? 3.5 : 2}" stroke-linecap="round" stroke-linejoin="round" opacity="${on ? 1 : t.progress === "done" ? 0.35 : 0.6}"${on || t.progress === "now" ? "" : ' stroke-dasharray="1 6"'}/>`;
      if (first[0] > 0) { const e = P(first[0], first[1]); o += `<circle cx="${e[0].toFixed(1)}" cy="${e[1].toFixed(1)}" r="2.5" class="f-sky-accent" opacity="${on ? 1 : 0.6}"/>`; }
      if (!on) {
        const mid = trackAt(d, t, (t.start + t.end) / 2);
        if (mid[0] > 0) { const m = P(mid[0], mid[1]), left = m[0] < c; o += `<text x="${(m[0] + (left ? -9 : 9)).toFixed(1)}" y="${(m[1] - 7).toFixed(1)}" text-anchor="${left ? "end" : "start"}" class="f-ink2" opacity=".9">${esc(t.name)}</text>`; }
      }
    }
    if (q.moon > 0) o += moonDisc(moonXY[0], moonXY[1], Math.max(7, R / 17), q.lit, d.waxing);
    if (q.sun > 0) { const s = P(q.sun, q.sunAz); o += `<circle cx="${s[0].toFixed(1)}" cy="${s[1].toFixed(1)}" r="${(R / 14).toFixed(1)}" class="f-orange"/>`; }

    const roof = roofAt(d, p), state = roof ? roof[2] : "unknown", here = pointing && trackAt(d, pointing, p);
    if (here && here[0] > 0) {
      const xy = P(here[0], here[1]), left = xy[0] > c + R * 0.15, r = Math.max(8, R / 15), x = xy[0].toFixed(1), y = xy[1].toFixed(1);
      o += `<g opacity="${state === "closed" ? 0.5 : 1}"><circle cx="${x}" cy="${y}" r="${r}" fill="none" class="s-ink" stroke-width="2"/><path d="M${xy[0] - r - 5},${y}h5M${xy[0] + r},${y}h5M${x},${xy[1] - r - 5}v5M${x},${xy[1] + r}v5" class="s-ink" stroke-width="2"/><circle cx="${x}" cy="${y}" r="2.5" class="f-sky-accent"/><text x="${(xy[0] + (left ? -(r + 9) : r + 9)).toFixed(1)}" y="${(xy[1] - r - 2).toFixed(1)}" text-anchor="${left ? "end" : "start"}" class="f-ink ssc-dial__name">${esc(pointing.name)}</text></g>`;
    }

    // The roof over it: shut, likely shut, or in doubt, with the forecast's reason.
    const box = `x="${c - R}" y="${c - R}" width="${2 * R}" height="${2 * R}"`;
    if (state === "closed") o += `<rect ${box} fill="url(#ssc-dial-slats)" opacity=".93"/><rect ${box} fill="url(#ssc-dial-h4)" opacity=".3"/>`;
    if (state === "fc-closed") o += `<rect ${box} fill="url(#ssc-dial-slats)" opacity=".62"/><rect ${box} fill="url(#ssc-dial-h6)" opacity=".45"/>`;
    if (state === "fc-maybe") o += `<rect ${box} fill="url(#ssc-dial-slats)" opacity=".25"/><rect ${box} fill="url(#ssc-dial-dots)" opacity=".7"/>`;
    if (ROOF_SENTENCE[state]) {
      const why = reasonAt(d, p), words = ROOF_SENTENCE[state], w = Math.min(2 * R - 24, 16 + 7.4 * Math.max(words.length, (why || "").length)), h = why ? 46 : 28;
      o += `<rect x="${c - w / 2}" y="${c - h / 2}" width="${w}" height="${h}" rx="8" class="ssc-dial__plate"/><text x="${c}" y="${c + (why ? -4 : 5)}" text-anchor="middle" class="f-ink ssc-dial__name">${words}</text>` + (why ? `<text x="${c}" y="${c + 14}" text-anchor="middle" class="f-ink2">${esc(why)}</text>` : "");
    }
    o += "</g>";
    if (q.sun <= 0 && q.sun > -18) o += `<circle cx="${sunRim[0].toFixed(1)}" cy="${sunRim[1].toFixed(1)}" r="5" class="f-orange"/>`;
    // The rim is the roof at this minute: solid for the record, broken for a forecast.
    o += `<circle cx="${c}" cy="${c}" r="${R + 1.5}" fill="none" class="ssc-dial__rim" data-roof="${state}" stroke-width="3"${state.startsWith("fc-") ? ' stroke-dasharray="' + (state === "fc-open" ? "10 5" : "2 5") + '"' : ""}/>`;
    for (const [letter, az] of [["N", 0], ["E", 90], ["S", 180], ["W", 270]]) { const xy = P(0, az, 1 - 11 / R); o += `<text x="${xy[0].toFixed(1)}" y="${(xy[1] + 4).toFixed(1)}" text-anchor="middle" class="f-ink2 ssc-dial__strong" opacity=".8">${letter}</text>`; }
    return o;
  }

  function geometry(D) {
    const c = D / 2, k = D / 540, rPlan = c - 34 * k, wPlan = 22 * k, wSky = 16 * k, wRoof = 8 * k;
    const rSky = rPlan - wPlan / 2 - 4 * k - wSky / 2, rRoof = rSky - wSky / 2 - 4 * k - wRoof / 2;
    return { c, k, rPlan, wPlan, rSky, wSky, rRoof, wRoof, R: rRoof - wRoof / 2 - 9 * k };
  }

  function dial(d, p, D, live) {
    const g = geometry(D), c = g.c, k = g.k;
    const angle = (v) => minutesAt(d, v) / 4, xy = (r, a) => [c + r * Math.sin(a * RAD), c - r * Math.cos(a * RAD)];
    const arc = function (r, p0, p1) {
      const a0 = angle(p0);
      let a1 = angle(p1);
      if (a1 <= a0) a1 += 360;
      const A = xy(r, a0), B = xy(r, a1);
      return `M${A[0].toFixed(2)},${A[1].toFixed(2)}A${r.toFixed(2)},${r.toFixed(2)} 0 ${a1 - a0 > 180 ? 1 : 0} 1 ${B[0].toFixed(2)},${B[1].toFixed(2)}`;
    };
    let o = `<svg class="ssc-dial__svg" width="${D}" height="${D}" viewBox="0 0 ${D} ${D}" role="img" aria-label="${esc(d.label || "Tonight's sky")}"><defs>${DEFS}</defs>`;
    o += `<circle cx="${c}" cy="${c}" r="${g.rSky}" fill="none" class="ssc-dial__track" stroke-width="${g.wSky}"/><circle cx="${c}" cy="${c}" r="${g.rPlan}" fill="none" class="ssc-dial__track" stroke-width="${g.wPlan}"/>`;
    // How dark the sky is, minute by minute.
    const S = d.samples;
    for (let i = 0; i + 1 < S.length; i++) {
      const a = S[i], b = S[i + 1];
      o += `<path d="${arc(g.rSky, a[0], Math.min(100, b[0] + 0.15))}" fill="none" stroke="${paint(skyRGB((a[1] + b[1]) / 2, washOf({ sun: a[1], moon: a[3], lit: a[5] }), 0.75))}" stroke-width="${g.wSky}"/>`;
    }
    // The roof: its record, then the forecast, drawn so the states read without colour.
    for (const [s, e, state] of d.roof) {
      if (e - s < 0.2) continue;
      const pad = Math.min(0.25, (e - s) / 4);
      o += `<path d="${arc(g.rRoof, s + pad, e - pad)}" fill="none" class="ssc-dial__roof" data-roof="${state}" stroke-width="${g.wRoof}"/>`;
    }
    // The plan, with each name set on its block where there's room.
    d.targets.forEach(function (t, i) {
      if (t.end - t.start < 0.8) return;
      // The name keeps clear of the hand: it takes the longer side of now.
      let from = t.start, to = t.end;
      if (d.now !== null && d.now > t.start && d.now < t.end) {
        if (d.now - t.start > t.end - d.now) to = d.now - 0.8;
        else from = d.now + 0.8;
      }
      o += `<path d="${arc(g.rPlan, t.start + 0.3, t.end - 0.3)}" fill="none" class="ssc-dial__block" data-state="${t.progress}" stroke-width="${g.wPlan}"/><path id="ssc-dial-name-${i}" d="${arc(g.rPlan - 4 * k, from, to)}" fill="none"/>`;
      const room = (((angle(to) - angle(from) + 360) % 360) * RAD) * g.rPlan;
      if (room > t.name.length * 7.5 + 12) o += `<text class="ssc-dial__blockname" data-state="${t.progress}"><textPath href="#ssc-dial-name-${i}" startOffset="50%" text-anchor="middle">${esc(t.name)}</textPath></text>`;
    });
    for (let h = 0; h < 24; h += 2) {
      const A = xy(c - 13 * k, h * 15), night = h >= 18 || h <= 8;
      o += `<text x="${A[0].toFixed(1)}" y="${(A[1] + 4).toFixed(1)}" text-anchor="middle" class="${night ? "f-t2" : "f-t3"}" opacity="${night ? 1 : 0.55}">${String(h).padStart(2, "0")}</text>`;
    }
    for (const cr of crossings(d, 1, -0.833)) { const A = xy(g.rSky, angle(cr.p)); o += `<circle cx="${A[0].toFixed(1)}" cy="${A[1].toFixed(1)}" r="${(5 * k + 1).toFixed(1)}" class="ssc-dial__sunmark"/>`; }
    o += dome(d, p, c, g.R);
    const hand = function (v, main) {
      const A = xy(g.R + 5 * k, angle(v)), B = xy(c - 22 * k, angle(v));
      return `<line x1="${A[0].toFixed(1)}" y1="${A[1].toFixed(1)}" x2="${B[0].toFixed(1)}" y2="${B[1].toFixed(1)}" class="ssc-dial__hand" stroke-width="${main ? 2.5 : 1.5}" stroke-linecap="round"${main ? "" : ' stroke-dasharray="3 3"'}/><circle cx="${B[0].toFixed(1)}" cy="${B[1].toFixed(1)}" r="${main ? 4 : 3}" class="f-t1"/>`;
    };
    if (d.now !== null) o += hand(d.now, true);
    if (!live && (d.now === null || Math.abs(p - d.now) > 0.01)) o += hand(p, false);
    return o + "</svg>";
  }

  // One minute of the night in words. It stands where a tooltip would, always on screen.
  function readout(d, p, live) {
    const q = sample(d, p), roof = roofAt(d, p), why = reasonAt(d, p);
    let state = roof ? roof[2] : "unknown", roofNote = why || (state.startsWith("fc-") ? "Forecast" : state === "unknown" ? "" : "From the roof record");
    if (live && d.roof_now !== null) { state = d.roof_now ? "open" : "closed"; roofNote = d.building ? "Building " + d.building + ", now" : "Now"; }
    const t = d.targets.find((x) => p >= x.start && p <= x.end), where = t && trackAt(d, t, p);
    const badge = live ? "Now" : d.now === null ? "Tonight" : p < d.now ? "Earlier" : "Later";
    const fact = (label, value, note, extra) => `<div><dt>${label}</dt><dd${extra || ""}>${value}${note ? `<small>${note}</small>` : ""}</dd></div>`;
    return `<div class="ssc-dial__read"${byKey && !live ? ' aria-live="polite"' : ""}>
      <p class="ssc-dial__time">${clockAt(d, p)}<span class="ssc-dial__badge"${live ? " data-live" : ""}>${badge}</span>${live || d.now === null ? "" : '<button type="button" class="ssc-button ssc-dial__back" data-kind="plain" data-dial-now>Back to now</button>'}</p>
      <p class="ssc-dial__sky">${skyWords(q)}</p>
      <dl class="ssc-dial__facts">
        ${fact("Roof", ROOF[state], esc(roofNote), ` class="ssc-dial__roofword" data-roof="${state}"`)}
        ${fact("Target", t ? esc(t.name) : "None", t ? (where ? Math.round(where[0]) + "° up, " + compass(where[1]) : esc(t.state)) : "Nothing planned")}
        ${fact("Moon", q.moon > 0 ? Math.round(q.moon) + "° up, " + compass(q.moonAz) : "Down", phaseName(Math.round(q.lit), d.waxing) + ", " + Math.round(q.lit) + "%")}
        ${fact("Sun", q.sun > 0 ? Math.round(q.sun) + "° up" : Math.round(-q.sun) + "° below", compass(q.sunAz))}
      </dl></div>`;
  }
  function rows(d) {
    const sun = crossings(d, 1, -0.833), dark = crossings(d, 1, -18), moon = crossings(d, 3, 0);
    const set = sun.find((x) => !x.up), rise = sun.find((x) => x.up), from = dark.find((x) => !x.up), until = dark.find((x) => x.up);
    const row = (name, value) => `<li><b>${name}</b><span>${value}</span></li>`;
    return `<ul class="ssc-dial__rows">
      ${row("Dark", from && until ? clockAt(d, from.p) + " to " + clockAt(d, until.p) : "Not tonight")}
      ${row("Sun", (set ? "Sets " + clockAt(d, set.p) : "") + (set && rise ? ", " : "") + (rise ? (set ? "rises " : "Rises ") + clockAt(d, rise.p) : ""))}
      ${row("Moon", moon.length ? moon.map((x, i) => (x.up ? (i ? "rises " : "Rises ") : i ? "sets " : "Sets ") + clockAt(d, x.p)).join(", ") : d.samples[0][3] > 0 ? "Up all night" : "Down all night")}
    </ul>`;
  }

  let size = 0;
  function render() {
    const d = data();
    host.hidden = !d;
    if (!d) return;
    const live = at === null && d.now !== null;
    let p = at;
    if (p === null) p = d.now;
    if (p === null) { const dusk = crossings(d, 1, -18).find((x) => !x.up); p = dusk ? dusk.p : 50; }
    size = Math.round(Math.min(540, Math.max(260, face.clientWidth)));
    draw.innerHTML = dial(d, p, size, live);
    const g = geometry(size), band = size / 2 - (g.R + 2);
    hit.setAttribute("width", size); hit.setAttribute("height", size); hit.setAttribute("viewBox", `0 0 ${size} ${size}`);
    grab.setAttribute("cx", g.c); grab.setAttribute("cy", g.c); grab.setAttribute("r", g.R + 2 + band / 2); grab.setAttribute("stroke-width", band);
    side.innerHTML = readout(d, p, live) + rows(d);
  }
  let frame = 0;
  function redraw() { cancelAnimationFrame(frame); frame = requestAnimationFrame(render); }

  // The minute under a pointer, by its angle round the face. Outside the night is now.
  function fromPointer(event) {
    const d = data();
    if (!d) return undefined;
    const r = draw.getBoundingClientRect(), dx = event.clientX - (r.left + r.width / 2), dy = event.clientY - (r.top + r.height / 2);
    if (Math.hypot(dx, dy) < r.width * 0.18) return undefined;
    const minutes = (((Math.atan2(dx, -dy) / RAD) + 360) % 360) * 4, start = minutesAt(d, 0), span = d.span_h * 60;
    const into = (minutes - start + 1440) % 1440;
    if (into > span) return null;
    // Minutes into the night to a percentage: samples are even in time, bar the last.
    return Math.max(0, Math.min(100, (into / span) * 100));
  }
  function scrub(event) {
    const p = fromPointer(event);
    if (p === undefined) return;
    stopIntro();
    byKey = false;
    at = p;
    redraw();
  }
  function reset() { at = null; byKey = false; redraw(); }

  // A mouse reads wherever it hovers. A finger drags the rings, and the sky inside them
  // is left alone so the page still scrolls past.
  face.addEventListener("pointermove", function (event) { if (event.pointerType === "mouse") scrub(event); });
  face.addEventListener("pointerleave", function (event) { if (event.pointerType === "mouse" && !byKey) reset(); });
  let dragging = false;
  grab.addEventListener("pointerdown", function (event) {
    if (event.pointerType === "mouse") return;
    dragging = true;
    grab.setPointerCapture(event.pointerId);
    scrub(event);
  });
  grab.addEventListener("pointermove", function (event) { if (dragging) scrub(event); });
  const release = function () { dragging = false; };
  grab.addEventListener("pointerup", release);
  grab.addEventListener("pointercancel", release);
  host.addEventListener("click", function (event) { if (event.target.closest("[data-dial-now]")) reset(); });

  section.addEventListener("keydown", function (event) {
    const d = data();
    if (!d) return;
    if (event.key === "Escape" && at !== null) { reset(); return; }
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    if (event.target.closest("button, a, input")) return;
    event.preventDefault();
    stopIntro();
    const step = 100 / (d.span_h * 6), from = at !== null ? at : d.now !== null ? d.now : 50; // ten minutes
    byKey = true;
    at = Math.max(0, Math.min(100, from + (event.key === "ArrowLeft" ? -step : step)));
    redraw();
  });

  // The intro, once per page load: the hand sweeps from dusk to now and the sky turns
  // with it. Red and reduced motion set the time to 0, and it never repeats.
  let intro = 0;
  function stopIntro() { if (intro) { cancelAnimationFrame(intro); intro = 0; } }
  function playIntro() {
    const d = data(), duration = parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--ssc-motion-sky")) || 0;
    if (!d || d.now === null || !duration || document.hidden) return;
    const began = performance.now(), to = d.now, time = Math.max(400, duration * Math.min(1, to / 50));
    const tick = function (now) {
      const f = Math.min(1, (now - began) / time), eased = f < 0.5 ? 2 * f * f : 1 - Math.pow(-2 * f + 2, 2) / 2;
      if (f >= 1) { intro = 0; at = null; render(); return; }
      at = to * eased;
      render();
      intro = requestAnimationFrame(tick);
    };
    intro = requestAnimationFrame(tick);
  }

  // A poll's morph brings new data; a theme change repaints the sky.
  source.addEventListener("ssc:morphed", redraw);
  document.body.addEventListener("htmx:afterSettle", function (event) { if (event.detail.target === source) redraw(); });
  new MutationObserver(redraw).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  if (typeof ResizeObserver === "function") new ResizeObserver(function () { if (Math.round(Math.min(540, Math.max(260, face.clientWidth))) !== size) redraw(); }).observe(face);
  else window.addEventListener("resize", redraw);

  render();
  playIntro();
})();
