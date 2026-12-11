"""Solar truck trip: route, stops, and solar energy, with three graphs.

SETUP:  python -m pip install requests matplotlib numpy cartopy
RUN:    python main.py
Keep these files in the same folder: main.py, route_map.py,
solar_route_simple.py, temperature.py, reefer.py, us_cities.csv.

You enter a start and destination (a city name or "latitude, longitude").
The program then
  1. gets the exact truck route from openrouteservice,
  2. plans charging stops every 400-500 miles in major towns plus a rest
     period every 12 hours,
  3. runs the solar model along that route and schedule, and
  4. shows three graphs: the route map with stops, and cumulative solar energy
     against time and distance.

PVWatts uses typical-year weather, NOT a forecast for the selected date.
"""
import os
from datetime import datetime, timezone

import matplotlib.pyplot as plt
import requests

import route_map
import solar_route_simple as solar
import temperature


# ----------------------- SETTINGS TO CHANGE -----------------------
# Paste your keys here, or set the environment variables ORS_API_KEY and
# PVWATTS_API_KEY. Get keys at https://account.heigit.org and
# https://developer.nlr.gov/signup/
ORS_API_KEY = "eyJvcmciOiI1YjNjZTM1OTc4NTExMTAwMDFjZjYyNDgiLCJpZCI6IjI1MGE5OTQ1MGE1OTQ2ZjZhZThlYjFkZTkwZGY0MmM1IiwiaCI6Im11cm11cjY0In0="
PVWATTS_API_KEY = "twbnwPkTpgqLkQmNrLHjzPfPmFrfqKKFmhDgCqTM"

DEPARTURE = "2026-06-15T06:00:00-07:00"  # include the UTC offset for your starting location
SPEED_MPH = 65
USE_TEMPERATURE_DATA = True  # False skips the temperature download and uses a flat 2.6 kW reefer
                             # with a monthly adjustment (see reefer.py)

CHARGE_MIN_MILES = 300       # a charging stop every CHARGE_MIN_MILES to CHARGE_MAX_MILES,
CHARGE_MAX_MILES = 400       # in the biggest town found in that window
CHARGE_HOURS = 0.75           # time spent at each charging stop
REST_EVERY_HOURS = 12        # rest after this many hours since departure or the last rest
REST_HOURS = 10              # length of each rest period
MAX_DETOUR_MILES = 15        # a town must be within this distance of the route to be used
CITIES_FILE = "us_cities.csv"  # towns for charging stops (name, state, latitude, longitude,
                               # population_thousands); a plain name is looked up next to main.py

MAP_FILE = "truck_route_map.png"
ENERGY_FILE = "cumulative_solar_energy.png"
USAGE_FILE = "cumulative_energy_used.png"


def main():
    if SPEED_MPH <= 0 or CHARGE_HOURS < 0 or REST_HOURS < 0:
        raise ValueError("Speed must be positive; stop durations cannot be negative.")
    if not 0 < CHARGE_MIN_MILES < CHARGE_MAX_MILES:
        raise ValueError("CHARGE_MIN_MILES must be positive and less than CHARGE_MAX_MILES.")
    if REST_EVERY_HOURS <= CHARGE_HOURS:
        raise ValueError("REST_EVERY_HOURS must be longer than CHARGE_HOURS.")
    departure = datetime.fromisoformat(DEPARTURE)
    if departure.utcoffset() is None:
        raise ValueError("DEPARTURE needs a UTC offset, such as -07:00.")
    departure = departure.astimezone(timezone.utc)

    ors_key = (ORS_API_KEY or os.environ.get("ORS_API_KEY", "")).strip()
    pvwatts_key = (PVWATTS_API_KEY or os.environ.get("PVWATTS_API_KEY", "")).strip()
    if not ors_key or not pvwatts_key:
        raise ValueError("Both API keys are required. Paste them into ORS_API_KEY and "
                         "PVWATTS_API_KEY at the top of main.py, or set them as "
                         "environment variables.")

    # Load the towns first, so a problem with the CSV shows up before any prompts.
    cities_path = CITIES_FILE
    if not os.path.isabs(cities_path):
        cities_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), cities_path)
    cities = route_map.load_cities(cities_path)
    print(f"Loaded {len(cities)} towns from {os.path.basename(cities_path)}.")

    # 1. Locations and the exact route.
    start_location, start_label = route_map.get_location("starting location", ors_key)
    destination, end_label = route_map.get_location("destination", ors_key)
    if start_location == destination:
        raise ValueError("Choose different starting and destination locations.")
    print("\nGetting the truck route...")
    road_points, road_miles, total_miles = route_map.get_route(ors_key, start_location, destination)

    # 2. Stops and schedule.
    print("Planning stops...")
    stops = route_map.plan_stops(
        road_points, road_miles, total_miles, ors_key, cities=cities, speed_mph=SPEED_MPH,
        charge_min_miles=CHARGE_MIN_MILES, charge_max_miles=CHARGE_MAX_MILES,
        charge_hours=CHARGE_HOURS, rest_every_hours=REST_EVERY_HOURS,
        rest_hours=REST_HOURS, max_detour_miles=MAX_DETOUR_MILES)
    schedule = solar.make_schedule(
        total_miles, departure, [[s["mile"], s["hours"], s["kind"]] for s in stops], SPEED_MPH)
    parked_periods = [p for p in schedule if p["status"] == "Parked"]
    for stop, period in zip(stops, parked_periods):
        stop["elapsed_hours"] = (period["start_utc"] - departure).total_seconds() / 3600

    print(f"\nRoute: {start_label} to {end_label}, {total_miles:.1f} miles, "
          f"{len(road_points):,} road points")
    print(f"{'#':>3} {'Type':<14} {'Mile':>8} {'Hours in':>9} {'Stopped':>8}   Location")
    for s in stops:
        print(f"{s['number']:>3} {route_map.STOP_NAMES[s['kind']]:<14} {s['mile']:>8.1f} "
              f"{s['elapsed_hours']:>9.2f} {s['hours']:>7.1f}h   {s['city']}")
    if not stops:
        print("  (no stops needed for this trip)")

    # 3. Solar energy along the route.
    print()
    coordinates = solar.sample_coordinates(road_points, road_miles, total_miles)
    solar_data = solar.get_solar_data(coordinates, pvwatts_key)
    hill_profile = solar.build_hill_profile(road_points, road_miles, total_miles)
    temperature_data = temperature.get_temperature_data(coordinates) if USE_TEMPERATURE_DATA else None
    results = solar.calculate_energy(coordinates, solar_data, schedule, hill_profile, temperature_data)
    solar.show_results(coordinates, schedule, results, hill_profile)

    # 4. Three graphs, shown together.
    route_map.draw_map(road_points, stops, total_miles, MAP_FILE, start_label, end_label)
    solar.plot_energy(results, stops, route_map.STOP_STYLES, ENERGY_FILE)
    solar.plot_usage(results, hill_profile, stops, route_map.STOP_STYLES, USAGE_FILE)
    plt.show()


if __name__ == "__main__":
    try:
        main()
    except requests.RequestException as error:
        print("Network request failed:", error)
    except (ValueError, KeyError, IndexError) as error:
        print("Could not finish:", error)
