"""Trailer battery experiment: solar charging a battery on a diesel truck's trailer.

RUN:    python trailer_main.py
Keep these files in the same folder: trailer_main.py, trailer_battery.py, main.py,
route_map.py, solar_route_simple.py, temperature.py, reefer.py, us_cities.csv.

The trip settings (API keys, departure, speed, stop spacing, USE_TEMPERATURE_DATA)
are shared with main.py, so change them there. The battery size and the loads are
at the top of trailer_battery.py (BATTERY_KWH, HVAC_LIGHTS_WHILE_DRIVING). Stops are planned the same way as in
main.py; for a diesel truck, read the "charging" stops as fuel stops.

Output: total solar generation, battery energy left, and a graph of the battery
percentage over the whole trip.
"""
import os
from datetime import datetime, timezone

import matplotlib.pyplot as plt
import requests

import route_map
import solar_route_simple as solar
import temperature
import trailer_battery
from main import (ORS_API_KEY, PVWATTS_API_KEY, DEPARTURE, SPEED_MPH, CHARGE_MIN_MILES,
                  CHARGE_MAX_MILES, CHARGE_HOURS, REST_EVERY_HOURS, REST_HOURS,
                  MAX_DETOUR_MILES, CITIES_FILE, USE_TEMPERATURE_DATA)

BATTERY_FILE = "trailer_battery_charge.png"


def main():
    if SPEED_MPH <= 0 or CHARGE_HOURS < 0 or REST_HOURS < 0:
        raise ValueError("Speed must be positive; stop durations cannot be negative.")
    departure = datetime.fromisoformat(DEPARTURE)
    if departure.utcoffset() is None:
        raise ValueError("DEPARTURE needs a UTC offset, such as -07:00.")
    departure = departure.astimezone(timezone.utc)

    ors_key = (ORS_API_KEY or os.environ.get("ORS_API_KEY", "")).strip()
    pvwatts_key = (PVWATTS_API_KEY or os.environ.get("PVWATTS_API_KEY", "")).strip()
    if not ors_key or not pvwatts_key:
        raise ValueError("Both API keys are required. Set them at the top of main.py, "
                         "or as environment variables.")

    cities_path = CITIES_FILE
    if not os.path.isabs(cities_path):
        cities_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), cities_path)
    cities = route_map.load_cities(cities_path)

    # 1. Route.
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

    print(f"\nRoute: {start_label} to {end_label}, {total_miles:.1f} miles")
    print(f"{'#':>3} {'Type':<14} {'Mile':>8} {'Hours in':>9} {'Stopped':>8}   Location")
    for s in stops:
        print(f"{s['number']:>3} {route_map.STOP_NAMES[s['kind']]:<14} {s['mile']:>8.1f} "
              f"{s['elapsed_hours']:>9.2f} {s['hours']:>7.1f}h   {s['city']}")
    if not stops:
        print("  (no stops needed for this trip)")

    # 3. Solar and temperature along the route, then the battery.
    print()
    coordinates = solar.sample_coordinates(road_points, road_miles, total_miles)
    solar_data = solar.get_solar_data(coordinates, pvwatts_key)
    temperature_data = temperature.get_temperature_data(coordinates) if USE_TEMPERATURE_DATA else None
    battery = trailer_battery.simulate_battery(coordinates, solar_data, temperature_data, schedule)
    trailer_battery.show_results(battery)

    # 4. Battery graph.
    trailer_battery.plot_battery(battery, stops, route_map.STOP_STYLES, BATTERY_FILE)
    plt.show()


if __name__ == "__main__":
    try:
        main()
    except requests.RequestException as error:
        print("Network request failed:", error)
    except (ValueError, KeyError, IndexError) as error:
        print("Could not finish:", error)
