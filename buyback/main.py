"""Solar truck trip: route, stops, solar generation, and truck energy use.

SETUP:  python -m pip install requests matplotlib numpy cartopy
RUN:    python main.py
Keep these files in the same folder: main.py, route_map.py,
solar_route_simple.py, us_cities.csv.

You enter a start and destination (a city name or "latitude, longitude").
The program then
  1. gets the exact truck route from openrouteservice,
  2. plans charging stops every 400-500 miles in major towns plus a rest
     period every 12 hours,
  3. runs the solar model along that route and schedule, and
  4. saves and shows three figures: route map, cumulative solar generation,
     and cumulative Tesla Semi energy consumption against time and distance, and
  5. (MONTHLY_RUNS) repeats the solar calculation for the same trip leaving in
     each of the 12 months, reusing the PVWatts data it already downloaded
     (no extra API calls). The payback scripts use these to cover the full year.
     With RETURN_TRIP it also runs the trip back for every month.
  6. (USE_TEMPERATURE) gets a typical daily high/low air temperature for every
     sampling site from the Open-Meteo Historical Weather API (free, no key,
     non-commercial use) and adds the temperature to every 5-minute step. The
     payback scripts use it to work out how hard the reefer has to work.

PVWatts uses typical-year weather, NOT a forecast for the selected date.
"""
import csv
import os
import time
from datetime import datetime, timedelta, timezone

import matplotlib.pyplot as plt
import requests

import route_map
import temperature
import solar_route_simple as solar


# ----------------------- SETTINGS TO CHANGE -----------------------
# Paste your keys here, or set the environment variables ORS_API_KEY and
# PVWATTS_API_KEY. Get keys at https://account.heigit.org and
# https://developer.nlr.gov/signup/
ORS_API_KEY = "eyJvcmciOiI1YjNjZTM1OTc4NTExMTAwMDFjZjYyNDgiLCJpZCI6IjI1MGE5OTQ1MGE1OTQ2ZjZhZThlYjFkZTkwZGY0MmM1IiwiaCI6Im11cm11cjY0In0="
PVWATTS_API_KEY = "twbnwPkTpgqLkQmNrLHjzPfPmFrfqKKFmhDgCqTM"

DEPARTURE = "2026-06-15T06:00:00-07:00"  # include the UTC offset for your starting location
SPEED_MPH = 65

CHARGE_MIN_MILES = 400       # a charging stop every CHARGE_MIN_MILES to CHARGE_MAX_MILES,
CHARGE_MAX_MILES = 500       # in the biggest town found in that window
CHARGE_HOURS = 1.0           # time spent at each charging stop
REST_EVERY_HOURS = 12        # rest after this many hours since departure or the last rest
REST_HOURS = 10              # length of each rest period
MAX_DETOUR_MILES = 15        # a town must be within this distance of the route to be used
CITIES_FILE = "us_cities.csv"  # towns for charging stops (name, state, latitude, longitude,
                               # population_thousands); a plain name is looked up next to main.py

MAP_FILE = "truck_route_map.png"
ENERGY_FILE = "cumulative_solar_energy.png"
TRUCK_ENERGY_FILE = "cumulative_truck_energy_consumption.png"
TESLA_SEMI_KWH_PER_MILE = 1.7  # user-specified traction-energy assumption
OUTPUT_DIR = os.path.dirname(os.path.abspath(__file__))

# Repeat the trip in every month (same route, stops, day of month and clock time)
# and save each month's solar results in MONTHLY_FOLDER beside main.py.
MONTHLY_RUNS = True
MONTHLY_FOLDER = "monthly_solar"
# Typical air temperature along the route (Open-Meteo, cached in temperature_cache.json).
USE_TEMPERATURE = True
# Also model the trip back (needs MONTHLY_RUNS). Same road reversed, so no extra
# routing, PVWatts or Open-Meteo calls. The return leaves RETURN_GAP_HOURS after
# arriving: unloading (about 3 h) plus the driver's 10 hours off duty.
RETURN_TRIP = True
RETURN_GAP_HOURS = 13


# Retry dropped connections and busy servers instead of stopping the whole run.
# Applies to every web request (openrouteservice, PVWatts, Open-Meteo, EIA).
RETRY_WAITS_SECONDS = (5, 15, 45)   # wait before the 1st, 2nd and 3rd retry
RETRY_STATUS_CODES = (429, 500, 502, 503, 504)


def _with_retries(send):
    def call(*args, **kwargs):
        for attempt, wait in enumerate((0,) + RETRY_WAITS_SECONDS):
            if wait:
                print(f"  Connection problem; retrying in {wait} s (attempt {attempt + 1} of "
                      f"{len(RETRY_WAITS_SECONDS) + 1})...")
                time.sleep(wait)
            try:
                response = send(*args, **kwargs)
            except (requests.ConnectionError, requests.Timeout) as error:
                if attempt == len(RETRY_WAITS_SECONDS):
                    raise
                print(f"  Network error: {error}")
                continue
            if response.status_code in RETRY_STATUS_CODES and attempt < len(RETRY_WAITS_SECONDS):
                print(f"  Server replied {response.status_code} (busy or rate-limited).")
                continue
            return response
    return call


requests.get = _with_retries(requests.get)
requests.post = _with_retries(requests.post)


def add_stop_kinds(results, schedule):
    """Label each parked 5-minute step with its stop type (charge, rest, charge_rest).

    The EV payback needs this to know where the Semi can recharge.
    """
    stops = [(p["start_utc"], p["start_utc"] + timedelta(hours=p["hours"]), p.get("kind", "stop"))
             for p in schedule if p["status"] == "Parked"]
    for row in results:
        row["stop_kind"] = ""
        if row["status"] == "Parked":
            time_utc = datetime.fromisoformat(row["midpoint_utc"])
            for start, end, kind in stops:
                if start <= time_utc < end:
                    row["stop_kind"] = kind
                    break


def write_csv(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def build_return_trip(road_points, road_miles, total_miles, ors_key, cities,
                      coordinates, solar_data, climate):
    """The trip back: the same road in reverse, with its own stops and rests.

    No new API calls for the route, solar or temperature: the outbound road is
    reversed, and every return sampling site reuses the PVWatts and temperature
    data of the outbound site at the same place on the road. Only the names of
    any new rest-stop towns are looked up (and cached).
    """
    rev_points = road_points[::-1]
    rev_miles = [total_miles - m for m in reversed(road_miles)]
    print("\nPlanning stops for the return trip...")
    stops = route_map.plan_stops(
        rev_points, rev_miles, total_miles, ors_key, cities=cities, speed_mph=SPEED_MPH,
        charge_min_miles=CHARGE_MIN_MILES, charge_max_miles=CHARGE_MAX_MILES,
        charge_hours=CHARGE_HOURS, rest_every_hours=REST_EVERY_HOURS,
        rest_hours=REST_HOURS, max_detour_miles=MAX_DETOUR_MILES)
    return_coordinates = solar.sample_coordinates(rev_points, rev_miles, total_miles)
    outbound_miles = [c["mile"] for c in coordinates]
    same_place = [min(range(len(outbound_miles)),
                      key=lambda i: abs(outbound_miles[i] - (total_miles - c["mile"])))
                  for c in return_coordinates]
    print(f"{'#':>3} {'Type':<14} {'Mile':>8} {'Stopped':>8}   Location")
    for s in stops:
        print(f"{s['number']:>3} {route_map.STOP_NAMES[s['kind']]:<14} {s['mile']:>8.1f} "
              f"{s['hours']:>7.1f}h   {s['city']}")
    return {"stops": stops, "coordinates": return_coordinates,
            "solar_data": [solar_data[i] for i in same_place],
            "climate": [climate[i] for i in same_place] if climate else None}


def save_monthly_runs(total_miles, stops, coordinates, solar_data, start_label, end_label,
                      climate=None, return_trip=None):
    """Run the solar model for a departure in each month and save one CSV per month.

    PVWatts already returned all 8,760 hours of a typical year for every site,
    so this only re-runs the time-stepping. The UTC offset in DEPARTURE is kept
    for every month, so in winter the local clock time can be an hour different
    where daylight saving time applies. With return_trip, the trip back is also
    run for every month, leaving RETURN_GAP_HOURS after the outbound arrival.
    """
    folder = os.path.join(OUTPUT_DIR, MONTHLY_FOLDER)
    os.makedirs(folder, exist_ok=True)
    for old in os.listdir(folder):  # clear an earlier route's files
        if (old.startswith("solar_trip_results_") or old.startswith("return_trip_results_")
                or old == "return_route_coordinates.csv") and old.endswith(".csv"):
            os.remove(os.path.join(folder, old))
    local_departure = datetime.fromisoformat(DEPARTURE)
    day = min(local_departure.day, 28)   # every month has a 28th
    stop_list = [[s["mile"], s["hours"], s["kind"]] for s in stops]
    if return_trip:
        return_stop_list = [[s["mile"], s["hours"], s["kind"]] for s in return_trip["stops"]]

    def mean_air(results):
        if not climate:
            return float("nan")
        return (sum(r["ambient_c"] * r["duration_hours"] for r in results)
                / sum(r["duration_hours"] for r in results))

    print(f"\nSolar for the same trip leaving on day {day} of each month:")
    header = f"{'Month':<6} {'Departure (local)':<20} {'Solar kWh':>10} {'Avg air C':>10}"
    if return_trip:
        header += f"   {'Return leaves (UTC)':<19} {'Solar kWh':>10} {'Avg air C':>10}"
    print(header)
    saved = 0
    for month in range(1, 13):
        start = local_departure.replace(month=month, day=day)
        try:
            schedule = solar.make_schedule(total_miles, start.astimezone(timezone.utc),
                                           stop_list, SPEED_MPH)
            results = solar.calculate_energy(coordinates, solar_data, schedule)
            add_stop_kinds(results, schedule)
            if climate:
                temperature.add_temperatures(results, coordinates, climate, solar_data)
            if return_trip:
                arrival = schedule[-1]["start_utc"] + timedelta(hours=schedule[-1]["hours"])
                leave = arrival + timedelta(hours=RETURN_GAP_HOURS)
                return_schedule = solar.make_schedule(total_miles, leave, return_stop_list, SPEED_MPH)
                return_results = solar.calculate_energy(return_trip["coordinates"],
                                                        return_trip["solar_data"], return_schedule)
                add_stop_kinds(return_results, return_schedule)
                if climate:
                    temperature.add_temperatures(return_results, return_trip["coordinates"],
                                                 return_trip["climate"], return_trip["solar_data"])
        except ValueError as error:   # e.g. a trip that crosses February 29
            print(f"{month:<6} skipped: {error}")
            continue
        write_csv(os.path.join(folder, f"solar_trip_results_{month:02d}.csv"), results)
        line = (f"{month:<6} {start.strftime('%Y-%m-%d %H:%M'):<20} "
                f"{results[-1]['cumulative_kwh']:>10.1f} {mean_air(results):>10.1f}")
        if return_trip:
            write_csv(os.path.join(folder, f"return_trip_results_{month:02d}.csv"), return_results)
            line += (f"   {leave.strftime('%Y-%m-%d %H:%M'):<19} "
                     f"{return_results[-1]['cumulative_kwh']:>10.1f} {mean_air(return_results):>10.1f}")
        saved += 1
        print(line)
    write_csv(os.path.join(folder, "route_coordinates.csv"), coordinates)
    if return_trip:
        write_csv(os.path.join(folder, "return_route_coordinates.csv"), return_trip["coordinates"])
    # Hourly solar and temperature at the depot and the receiver, for time spent
    # there (loading, unloading, parked between trips).
    write_csv(os.path.join(folder, "endpoints_hourly.csv"),
              temperature.endpoint_rows(solar_data, climate))
    with open(os.path.join(folder, "run_info.txt"), "w", encoding="utf-8") as file:
        file.write(f"Route: {start_label} to {end_label}, {total_miles:.1f} miles\n"
                   f"Departure template: {DEPARTURE} (day {day} of each month)\n"
                   + (f"Return trip: leaves {RETURN_GAP_HOURS} h after arrival\n" if return_trip else "")
                   + f"Created: {datetime.now().isoformat(timespec='seconds')}\n")
    print(f"Saved {saved} monthly solar files in {folder}"
          + (" (outbound and return)" if return_trip else ""))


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
    climate = None
    if USE_TEMPERATURE:
        try:
            climate = temperature.fetch_climatology(coordinates)
        except (requests.RequestException, ValueError, KeyError) as error:
            print(f"Could not get temperatures ({error}). Continuing without them; the "
                  "payback scripts will fall back to REEFER_MONTHLY_FACTOR.")
    results = solar.calculate_energy(coordinates, solar_data, schedule)
    add_stop_kinds(results, schedule)
    if climate:
        temperature.add_temperatures(results, coordinates, climate, solar_data)
    solar.show_results(coordinates, schedule, results)
    if MONTHLY_RUNS:
        return_trip = None
        if RETURN_TRIP:
            return_trip = build_return_trip(road_points, road_miles, total_miles, ors_key, cities,
                                            coordinates, solar_data, climate)
        save_monthly_runs(total_miles, stops, coordinates, solar_data, start_label, end_label,
                          climate, return_trip)

    # 4. Save all figures beside main.py: route map, solar generation, and truck use.
    map_path = os.path.join(OUTPUT_DIR, MAP_FILE)
    solar_path = os.path.join(OUTPUT_DIR, ENERGY_FILE)
    truck_energy_path = os.path.join(OUTPUT_DIR, TRUCK_ENERGY_FILE)

    route_map.draw_map(road_points, stops, total_miles, map_path, start_label, end_label)
    solar.plot_energy(results, stops, route_map.STOP_STYLES, solar_path)
    solar.plot_truck_energy(
        schedule, stops, route_map.STOP_STYLES,
        TESLA_SEMI_KWH_PER_MILE, truck_energy_path
    )
    estimated_truck_kwh = total_miles * TESLA_SEMI_KWH_PER_MILE
    print(f"\nEstimated Tesla Semi traction energy: {estimated_truck_kwh:,.1f} kWh "
          f"({TESLA_SEMI_KWH_PER_MILE:.2f} kWh/mile)")
    print("All graph files saved beside main.py.")
    if hasattr(route_map, "api_usage_text"):   # older route_map.py files don't have it
        print(route_map.api_usage_text())
    if USE_TEMPERATURE:
        print(temperature.usage_text())
    plt.show()


if __name__ == "__main__":
    try:
        main()
    except requests.RequestException as error:
        print("Network request failed:", error)
    except (ValueError, KeyError, IndexError) as error:
        print("Could not finish:", error)
