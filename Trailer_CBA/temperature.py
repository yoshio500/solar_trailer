"""Typical outside temperature along the route, from Open-Meteo (ERA5 data).

Used by solar_route_simple.py, which needs the temperature to size the reefer load.
No API key is needed. Open-Meteo's free service is for non-commercial use.

1. For each sampling point, download daily high and low air temperatures for the
   last 5 full calendar years.
2. Average each calendar day across those years, then smooth over +/- 3 days.
   That gives a typical high and low for every point and every day of the year.
3. Turn the daily high and low into an hour-by-hour curve (low at 6 am, high at 3 pm):
     6 am to 3 pm:   T = low + (high - low) * (1 - cos(pi * (h - 6) / 9)) / 2
     3 pm to 6 am:   T = low + (high - low) * (1 + cos(pi * s / 15)) / 2,
                     where s = hours since 3 pm
"""
import math
import time
from datetime import date, timedelta, timezone

import numpy as np
import requests

YEARS = 5
SMOOTH_DAYS = 3
URL = "https://archive-api.open-meteo.com/v1/archive"


def _day_index(month, day):
    """Day of year in a non-leap year (0 to 364). February 29 is not used."""
    return (date(2001, month, day) - date(2001, 1, 1)).days


def _smooth(values):
    """Moving average over +/- SMOOTH_DAYS days, wrapping around the year end."""
    window = 2 * SMOOTH_DAYS + 1
    padded = np.concatenate([values[-SMOOTH_DAYS:], values, values[:SMOOTH_DAYS]])
    return np.convolve(padded, np.ones(window) / window, mode="valid")


def _download_point(location, start_year, end_year):
    parameters = {"latitude": location["latitude"], "longitude": location["longitude"],
                  "start_date": f"{start_year}-01-01", "end_date": f"{end_year}-12-31",
                  "daily": "temperature_2m_max,temperature_2m_min", "timezone": "auto"}
    for attempt in range(4):
        response = requests.get(URL, params=parameters, timeout=90)
        if response.status_code == 429 and attempt < 3:   # too many requests: wait and retry
            time.sleep(30)
            continue
        break
    if response.status_code != 200:
        raise ValueError(f"Open-Meteo error {response.status_code} for temperature data.")
    daily = response.json()["daily"]

    sums = {"high": np.zeros(365), "low": np.zeros(365)}
    counts = np.zeros(365)
    for day, high, low in zip(daily["time"], daily["temperature_2m_max"], daily["temperature_2m_min"]):
        month, day_of_month = int(day[5:7]), int(day[8:10])
        if (month == 2 and day_of_month == 29) or high is None or low is None:
            continue
        index = _day_index(month, day_of_month)
        sums["high"][index] += high
        sums["low"][index] += low
        counts[index] += 1
    if (counts == 0).any():
        raise ValueError("Open-Meteo temperature data had missing days.")
    return {"high": _smooth(sums["high"] / counts), "low": _smooth(sums["low"] / counts)}


def get_temperature_data(coordinates):
    """One typical-year temperature record for each sampling coordinate."""
    end_year = date.today().year - 1
    start_year = end_year - YEARS + 1
    temperature_data = []
    for i, location in enumerate(coordinates):
        print(f"Getting temperature data for location {i + 1} of {len(coordinates)}...")
        temperature_data.append(_download_point(location, start_year, end_year))
        time.sleep(0.5)       # be gentle with the free service
    return temperature_data


def temperature_at_time(point_data, time_utc, utc_offset):
    """Outside temperature (degrees C) at this moment, using the point's local time."""
    local_time = time_utc.astimezone(timezone(timedelta(hours=utc_offset)))
    if local_time.month == 2 and local_time.day == 29:
        raise ValueError("Temperature data has no February 29. Choose another trip date.")
    index = _day_index(local_time.month, local_time.day)
    high, low = point_data["high"][index], point_data["low"][index]
    hour = local_time.hour + local_time.minute / 60 + local_time.second / 3600
    if 6 <= hour < 15:
        return low + (high - low) * (1 - math.cos(math.pi * (hour - 6) / 9)) / 2
    hours_since_3pm = hour - 15 if hour >= 15 else hour + 9
    return low + (high - low) * (1 + math.cos(math.pi * hours_since_3pm / 15)) / 2
