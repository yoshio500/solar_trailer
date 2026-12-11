"""Typical air temperature along the route, from the Open-Meteo Historical Weather API.

Called by main.py. Run main.py, not this file.

For every solar sampling site (one every 100 route miles) this downloads the
daily high and low air temperature (2 m, ERA5 reanalysis) for the last
TEMP_YEARS full calendar years, then averages each calendar day across those
years. The result is a typical high and low for every day of the year at every
site, which matches the "typical year" idea PVWatts uses for solar.
Within a day, the temperature follows a smooth curve from the low (about 6 am)
to the high (about 3 pm).

API: https://archive-api.open-meteo.com/v1/archive
  - No key needed. The free API is for NON-COMMERCIAL use only, with
    fair-use limits of 10,000 calls/day, 5,000/hour and 600/minute.
    Commercial use needs an Open-Meteo subscription.
  - Long requests count as several "calls":
    weight = locations x (days / 14) x (variables / 10).
    Sites are therefore sent in small groups with a pause in between, and every
    result is saved in temperature_cache.json, so a rerun of the same route
    costs nothing.
"""
import json
import math
import os
import time
from bisect import bisect_right
from datetime import date, datetime, timedelta, timezone

import requests

ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
TEMP_YEARS = 5                 # full calendar years to average (more = smoother, more quota)
SITES_PER_REQUEST = 5          # sites per request; with 5 years each request weighs ~130 calls
PAUSE_SECONDS = 15             # pause between requests (keeps under 600 weighted calls/minute)
SMOOTH_DAYS = 3                # average each calendar day with +/- this many neighbours
HOUR_OF_LOW, HOUR_OF_HIGH = 6, 15
CACHE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "temperature_cache.json")
USAGE = {"requests": 0, "weighted_calls": 0.0, "from_cache": 0}


def _day_index(day):
    """Day of a non-leap year, 0..364 (February 29 counts as February 28)."""
    if day.month == 2 and day.day == 29:
        day = day.replace(day=28)
    return (date(2001, day.month, day.day) - date(2001, 1, 1)).days


def _load_cache():
    try:
        with open(CACHE_FILE, encoding="utf-8") as file:
            return json.load(file)
    except (FileNotFoundError, ValueError):
        return {}


def _save_cache(cache):
    try:
        with open(CACHE_FILE, "w", encoding="utf-8") as file:
            json.dump(cache, file)
    except OSError as error:
        print("Could not save the temperature cache:", error)


def _climatology(times, highs, lows):
    """Average each calendar day across years, then smooth. Returns (highs, lows), 365 each."""
    sums = {"high": [0.0] * 365, "low": [0.0] * 365}
    counts = {"high": [0] * 365, "low": [0] * 365}
    for day_text, high, low in zip(times, highs, lows):
        index = _day_index(date.fromisoformat(day_text[:10]))
        for key, value in (("high", high), ("low", low)):
            if value is not None:
                sums[key][index] += value
                counts[key][index] += 1
    result = {}
    for key in ("high", "low"):
        if not any(counts[key]):
            raise ValueError("Open-Meteo returned no temperatures for a site.")
        result[key] = []
        for index in range(365):
            total = n = 0
            for offset in range(-SMOOTH_DAYS, SMOOTH_DAYS + 1):
                j = (index + offset) % 365
                total += sums[key][j]
                n += counts[key][j]
            result[key].append(round(total / n, 2) if n else None)
    return result["high"], result["low"]


def fetch_climatology(coordinates):
    """Typical daily high/low for each site. Returns a list of {"high": [...], "low": [...]}."""
    last_year = date.today().year - 1
    start, end = f"{last_year - TEMP_YEARS + 1}-01-01", f"{last_year}-12-31"
    days = (date.fromisoformat(end) - date.fromisoformat(start)).days + 1
    sites = [(round(c["latitude"], 2), round(c["longitude"], 2)) for c in coordinates]
    keys = [f"{lat:.2f},{lon:.2f}|{start}|{end}" for lat, lon in sites]
    cache = _load_cache()
    missing = [i for i, key in enumerate(keys) if key not in cache]
    USAGE["from_cache"] += len(sites) - len(missing)
    if missing:
        weight = len(missing) * days / 14 * 2 / 10
        print(f"Getting typical temperatures for {len(missing)} sites from Open-Meteo "
              f"({TEMP_YEARS} years, about {weight:.0f} weighted API calls)...")
    for group_start in range(0, len(missing), SITES_PER_REQUEST):
        group = missing[group_start:group_start + SITES_PER_REQUEST]
        if group_start:
            time.sleep(PAUSE_SECONDS)
        params = {"latitude": ",".join(str(sites[i][0]) for i in group),
                  "longitude": ",".join(str(sites[i][1]) for i in group),
                  "start_date": start, "end_date": end,
                  "daily": "temperature_2m_max,temperature_2m_min", "timezone": "auto"}
        response = requests.get(ARCHIVE_URL, params=params, timeout=120)
        USAGE["requests"] += 1
        USAGE["weighted_calls"] += len(group) * days / 14 * 2 / 10
        if response.status_code != 200:
            raise requests.HTTPError(f"Open-Meteo error {response.status_code}: {response.text[:200]}")
        data = response.json()
        if isinstance(data, dict):
            data = [data]
        if len(data) != len(group):
            raise ValueError("Open-Meteo returned a different number of locations than requested.")
        for i, site_data in zip(group, data):
            daily = site_data["daily"]
            high, low = _climatology(daily["time"], daily["temperature_2m_max"],
                                     daily["temperature_2m_min"])
            cache[keys[i]] = {"high": high, "low": low}
        _save_cache(cache)
        print(f"  temperatures: {min(group_start + SITES_PER_REQUEST, len(missing))} of {len(missing)} sites")
    return [cache[key] for key in keys]


def temperature_at(site, local_time):
    """Typical air temperature (C) at a site for a local date and time."""
    index = _day_index(local_time.date())
    high, low = site["high"][index], site["low"][index]
    hour = local_time.hour + local_time.minute / 60
    if HOUR_OF_LOW <= hour <= HOUR_OF_HIGH:            # warming through the morning
        fraction = (1 - math.cos(math.pi * (hour - HOUR_OF_LOW) / (HOUR_OF_HIGH - HOUR_OF_LOW))) / 2
    else:                                               # cooling through the night
        since_high = (hour - HOUR_OF_HIGH) % 24
        fraction = (1 + math.cos(math.pi * since_high / (24 - HOUR_OF_HIGH + HOUR_OF_LOW))) / 2
    return low + (high - low) * fraction


def _local(time_utc, utc_offset_hours):
    return time_utc.astimezone(timezone(timedelta(hours=utc_offset_hours)))


def add_temperatures(results, coordinates, climate, solar_data):
    """Add an "ambient_c" column to each solar result row (interpolated between sites)."""
    miles = [c["mile"] for c in coordinates]
    for row in results:
        time_utc = datetime.fromisoformat(row["midpoint_utc"])
        i = max(0, min(bisect_right(miles, row["route_mile"]) - 1, len(miles) - 2))
        span = miles[i + 1] - miles[i]
        fraction = 0.0 if span <= 0 else min(1.0, max(0.0, (row["route_mile"] - miles[i]) / span))
        left = temperature_at(climate[i], _local(time_utc, solar_data[i]["utc_offset"]))
        right = temperature_at(climate[i + 1], _local(time_utc, solar_data[i + 1]["utc_offset"]))
        row["ambient_c"] = round((1 - fraction) * left + fraction * right, 2)


def endpoint_rows(solar_data, climate):
    """Hourly typical-year solar (kW) and temperature at the start and end of the route.

    Used by the payback scripts for time spent at the depot and the receiver.
    Hours are local standard time, as in PVWatts.
    """
    rows = []
    origin, destination = solar_data[0], solar_data[-1]
    for hour in range(8760):
        local = datetime(2001, 1, 1) + timedelta(hours=hour)
        row = {"hour_of_year": hour,
               "origin_kw": origin["hourly_kw"][hour],
               "destination_kw": destination["hourly_kw"][hour],
               "origin_utc_offset": origin["utc_offset"],
               "destination_utc_offset": destination["utc_offset"],
               "origin_temp_c": "", "destination_temp_c": ""}
        if climate:
            row["origin_temp_c"] = round(temperature_at(climate[0], local), 2)
            row["destination_temp_c"] = round(temperature_at(climate[-1], local), 2)
        rows.append(row)
    return rows


def usage_text():
    return (f"Open-Meteo this run: {USAGE['requests']} requests (~{USAGE['weighted_calls']:.0f} "
            f"weighted calls); {USAGE['from_cache']} sites from {os.path.basename(CACHE_FILE)}")


if __name__ == "__main__":
    print("This file is a helper module. Run main.py instead.")
