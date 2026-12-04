"""
PinhOS MODERN Free Weather Client — Open-Meteo (linux/modern_shell/weather.py)
Strictly isolated under linux/modern_shell/ (zero MCU firmware/SRAM footprint).
Uses Open-Meteo's free, open-source geocoding & forecast APIs (no API key required)
with in-memory caching and graceful offline/unconfigured fallback.
"""

import datetime
import json
import time
import urllib.parse
import urllib.request

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

# WMO Weather Interpretation Codes -> (human_label, inline_svg_icon_key)
WMO_CODE_MAP = {
    0: ("Clear Sky", "sun"),
    1: ("Mainly Clear", "sun"),
    2: ("Partly Cloudy", "cloud_sun"),
    3: ("Overcast", "cloud"),
    45: ("Fog", "fog"),
    48: ("Rime Fog", "fog"),
    51: ("Light Drizzle", "rain"),
    53: ("Drizzle", "rain"),
    55: ("Dense Drizzle", "rain"),
    61: ("Light Rain", "rain"),
    63: ("Rain", "rain"),
    65: ("Heavy Rain", "rain"),
    71: ("Light Snow", "snow"),
    73: ("Snow", "snow"),
    75: ("Heavy Snow", "snow"),
    80: ("Rain Showers", "rain"),
    81: ("Showers", "rain"),
    82: ("Heavy Showers", "rain"),
    95: ("Thunderstorm", "storm"),
    96: ("Thunderstorm + Hail", "storm"),
    99: ("Severe Storm", "storm"),
}


def decode_wmo_code(code):
    try:
        c = int(code)
    except Exception:
        return ("Unknown", "cloud_sun")
    return WMO_CODE_MAP.get(c, ("Cloudy", "cloud"))


def parse_open_meteo_response(payload, city="Local", units="C"):
    """
    Parse an Open-Meteo /v1/forecast JSON dict into a normalized PinhOS weather dict.
    Pure function (easily unit-tested without network access).
    """
    u = "F" if str(units or "C").strip().upper() == "F" else "C"
    if not isinstance(payload, dict):
        return offline_weather(city=city, units=u, reason="Invalid response")
    cur = payload.get("current")
    if not isinstance(cur, dict) or "temperature_2m" not in cur:
        return offline_weather(city=city, units=u, reason="No current weather data")

    cond_label, icon_key = decode_wmo_code(cur.get("weather_code", 2))
    try:
        temp = round(float(cur["temperature_2m"]), 1)
    except Exception:
        temp = None
    try:
        humidity = int(round(float(cur.get("relative_humidity_2m", 0))))
    except Exception:
        humidity = None
    try:
        wind = round(float(cur.get("wind_speed_10m", 0.0)), 1)
    except Exception:
        wind = None

    forecast = []
    daily = payload.get("daily")
    if isinstance(daily, dict):
        dates = daily.get("time") or []
        codes = daily.get("weather_code") or []
        tmaxs = daily.get("temperature_2m_max") or []
        tmins = daily.get("temperature_2m_min") or []
        precs = daily.get("precipitation_probability_max") or []
        for idx in range(min(len(dates), 6)):
            ds = str(dates[idx])
            day_lbl = "Today" if idx == 0 else ("Tmrw" if idx == 1 else ds[-5:])
            if idx >= 2:
                try:
                    dt = datetime.date.fromisoformat(ds)
                    day_lbl = dt.strftime("%a")
                except Exception:
                    pass
            dc_lbl, dc_ico = decode_wmo_code(codes[idx] if idx < len(codes) else 2)
            try:
                hi = round(float(tmaxs[idx]), 0) if idx < len(tmaxs) and tmaxs[idx] is not None else None
            except Exception:
                hi = None
            try:
                lo = round(float(tmins[idx]), 0) if idx < len(tmins) and tmins[idx] is not None else None
            except Exception:
                lo = None
            try:
                pp = int(round(float(precs[idx]))) if idx < len(precs) and precs[idx] is not None else None
            except Exception:
                pp = None
            forecast.append({
                "date": ds,
                "day": day_lbl,
                "condition": dc_lbl,
                "icon": dc_ico,
                "temp_max": int(hi) if hi is not None else None,
                "temp_min": int(lo) if lo is not None else None,
                "precip_pct": pp,
            })

    return {
        "city": str(city or "Local"),
        "units": u,
        "configured": True,
        "online": True,
        "temp": temp,
        "humidity": humidity,
        "wind_kmh": wind,
        "condition": cond_label,
        "icon": icon_key,
        "forecast": forecast,
        "source": "Open-Meteo",
        "hint": "",
    }


def offline_weather(city="Local", units="C", reason="Offline / Set City"):
    u = "F" if str(units or "C").strip().upper() == "F" else "C"
    c = str(city or "Local").strip() or "Local"
    return {
        "city": c,
        "units": u,
        "configured": c.lower() != "local",
        "online": False,
        "temp": None,
        "humidity": None,
        "wind_kmh": None,
        "condition": str(reason),
        "icon": "cloud_sun",
        "forecast": [],
        "source": "Open-Meteo",
        "hint": "Configure city in Settings -> Weather",
    }


class OpenMeteoClient:
    """Cached Open-Meteo client with zero API keys and graceful offline fallback."""

    def __init__(self, cache_ttl_s=600, timeout_s=4.0, opener=None):
        self.cache_ttl_s = int(cache_ttl_s)
        self.timeout_s = float(timeout_s)
        self._opener = opener
        self._cache_key = None
        self._cache_ts = 0.0
        self._cache_val = None

    def _fetch_json(self, url):
        if self._opener is not None:
            return self._opener(url)
        req = urllib.request.Request(url, headers={"User-Agent": "PinhOS-Modern/1.1.0"})
        with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def geocode(self, city):
        q = urllib.parse.urlencode({"name": str(city).strip(), "count": 1, "format": "json"})
        data = self._fetch_json(f"{GEOCODE_URL}?{q}")
        results = data.get("results") if isinstance(data, dict) else None
        if isinstance(results, list) and results:
            r0 = results[0]
            return float(r0["latitude"]), float(r0["longitude"]), str(r0.get("name") or city)
        return None

    def get_weather(self, city="Local", units="C", lat=None, lon=None, force=False):
        c = str(city or "Local").strip() or "Local"
        u = "F" if str(units or "C").strip().upper() == "F" else "C"
        if c.lower() == "local" and (lat is None or lon is None):
            return offline_weather(city=c, units=u, reason="Set city in Settings")

        key = (c.lower(), u, lat, lon)
        now = time.monotonic()
        if (not force) and self._cache_key == key and self._cache_val is not None:
            if (now - self._cache_ts) < self.cache_ttl_s:
                return dict(self._cache_val)

        try:
            resolved_name = c
            if lat is None or lon is None:
                geo = self.geocode(c)
                if geo is None:
                    return offline_weather(city=c, units=u, reason="City not found")
                lat, lon, resolved_name = geo
            temp_unit = "fahrenheit" if u == "F" else "celsius"
            q = urllib.parse.urlencode({
                "latitude": f"{float(lat):.4f}",
                "longitude": f"{float(lon):.4f}",
                "current": "temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m",
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                "forecast_days": 6,
                "timezone": "auto",
                "temperature_unit": temp_unit,
            })
            payload = self._fetch_json(f"{FORECAST_URL}?{q}")
            res = parse_open_meteo_response(payload, city=resolved_name, units=u)
            self._cache_key = key
            self._cache_ts = now
            self._cache_val = dict(res)
            return res
        except Exception:
            return offline_weather(city=c, units=u, reason="Offline (no network)")
