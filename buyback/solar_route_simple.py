"""Estimate solar energy generated during a truck trip.

This is the solar model, now used as a helper module by main.py. The route and
the stop schedule come from route_map.py; this file turns them into energy.
Run main.py, not this file.

PVWatts uses typical-year weather, NOT a forecast for the selected date.
This model assumes horizontal roof panels and constant driving speed.
Get a PVWatts key at https://developer.nlr.gov/signup/
"""

import csv
import math
from datetime import datetime, timedelta, timezone

import matplotlib.pyplot as plt
import numpy as np
import requests


# ----------------------- SETTINGS TO CHANGE -----------------------
SPACING_MILES = 100          # distance between PVWatts sampling locations
TIME_STEP_MINUTES = 5
SYSTEM_SIZE_KW = 9.0
SYSTEM_LOSSES_PERCENT = 20.6
INVERTER_EFFICIENCY_PERCENT = 97
DC_AC_RATIO = 1.1
PARKED_FACTOR = 1.0          # 1 = normal output; 0 = fully covered


# ==================== 1. SAMPLE THE ROUTE FOR PVWATTS ====================
def sample_coordinates(road_points, road_miles, total_miles):
    """Pick a sampling location every SPACING_MILES along the road geometry."""
    if total_miles <= 0:
        raise ValueError("The route must have a positive length.")

    sample_miles = []
    mile = 0
    while mile < total_miles:
        sample_miles.append(mile)
        mile += SPACING_MILES
    sample_miles.append(total_miles)

    coordinates = []
    road_index = 0
    for mile in sample_miles:
        while road_index < len(road_points) - 2 and road_miles[road_index + 1] <= mile:
            road_index += 1
        length = road_miles[road_index + 1] - road_miles[road_index]
        fraction = 0
        if length > 0:
            fraction = (mile - road_miles[road_index]) / length
        start = road_points[road_index]
        end = road_points[road_index + 1]
        # Short longitude difference also handles crossing longitude +/-180.
        longitude_change = (end[0] - start[0] + 180) % 360 - 180
        longitude = (start[0] + fraction * longitude_change + 180) % 360 - 180
        latitude = start[1] + fraction * (end[1] - start[1])
        coordinates.append({"mile": mile, "latitude": latitude, "longitude": longitude})
    return coordinates


# ==================== 2. GET AND STORE PVWATTS DATA ====================
def get_solar_data(coordinates, api_key):
    solar_data = []
    for i in range(len(coordinates)):
        print(f"Getting solar data for location {i + 1} of {len(coordinates)}...")
        location = coordinates[i]
        parameters = {
            "lat": location["latitude"], "lon": location["longitude"],
            "system_capacity": SYSTEM_SIZE_KW, "losses": SYSTEM_LOSSES_PERCENT,
            "module_type": 1, "array_type": 1, "tilt": 0, "azimuth": 180,
            "inv_eff": INVERTER_EFFICIENCY_PERCENT, "dc_ac_ratio": DC_AC_RATIO,
            "dataset": "nsrdb", "timeframe": "hourly"
        }
        response = requests.get("https://developer.nlr.gov/api/pvwatts/v8.json",
                                params=parameters, headers={"X-Api-Key": api_key}, timeout=90)
        if response.status_code != 200:
            raise ValueError(f"PVWatts API error {response.status_code} at location {i + 1}. Check key, inputs, or quota.")
        data = response.json()
        if data.get("errors"):
            raise ValueError(f"PVWatts could not calculate location {i + 1}.")
        for warning in data.get("warnings", []):
            print("PVWatts warning:", warning)

        # The API returns watts. Convert each hourly value to kilowatts.
        hourly_kw = []
        for watts in data["outputs"]["ac"]:
            if not isinstance(watts, (int, float)) or not math.isfinite(watts) or watts < 0:
                raise ValueError("PVWatts returned an invalid power value.")
            hourly_kw.append(watts / 1000)
        if len(hourly_kw) != 8760:
            raise ValueError("Expected 8,760 hourly power values per location.")
        solar_data.append({"hourly_kw": hourly_kw, "utc_offset": data["station_info"]["tz"]})
    return solar_data


# ==================== 3. SCHEDULE AND RIEMANN SUM ====================
def make_schedule(total_miles, departure, stops, speed_mph):
    """Turn a stop list into driving and parked periods.

    stops is a list of [route mile, hours stopped] or [route mile, hours stopped,
    kind], in mile order. The kind (such as "charge" or "rest") is carried along
    on each parked period.
    """
    # Each dictionary describes one uninterrupted driving or parked period.
    schedule = []
    current_mile = 0
    current_time = departure
    for stop in list(stops) + [[total_miles, 0]]:
        stop_mile, stop_hours = stop[0], stop[1]
        kind = stop[2] if len(stop) > 2 else "stop"
        if not current_mile <= stop_mile <= total_miles or stop_hours < 0:
            raise ValueError("Stops must be in mile order, within the route, with nonnegative durations.")
        driving_hours = (stop_mile - current_mile) / speed_mph
        if driving_hours > 0:
            schedule.append({"status": "Driving", "start_utc": current_time,
                             "start_mile": current_mile, "hours": driving_hours, "speed": speed_mph})
            current_time += timedelta(hours=driving_hours)
        if stop_hours > 0:
            schedule.append({"status": "Parked", "start_utc": current_time,
                             "start_mile": stop_mile, "hours": stop_hours, "speed": 0,
                             "kind": kind})
            current_time += timedelta(hours=stop_hours)
        current_mile = stop_mile
    return schedule


def power_at_time(location_data, time_utc):
    # Each site's weather uses local STANDARD time, with no daylight saving.
    offset = timezone(timedelta(hours=location_data["utc_offset"]))
    local_time = time_utc.astimezone(offset)
    if local_time.month == 2 and local_time.day == 29:
        raise ValueError("PVWatts typical-year data has no February 29. Choose another trip date.")
    # Use a non-leap year so March onward stays aligned even in a leap year.
    date = datetime(2001, local_time.month, local_time.day)
    day_number = (date - datetime(2001, 1, 1)).days
    hour_index = day_number * 24 + local_time.hour
    return location_data["hourly_kw"][hour_index]


def calculate_energy(coordinates, solar_data, schedule):
    results = []
    total_kwh = 0
    station = 0
    trip_start = schedule[0]["start_utc"]
    for period in schedule:
        elapsed = 0
        while elapsed < period["hours"] - 0.000000001:
            # End the interval at a stop/arrival if less than a full step remains.
            dt_hours = min(TIME_STEP_MINUTES / 60, period["hours"] - elapsed)
            # Also end at a weather-hour boundary so one rectangle does not
            # span two different hourly power values. Sites can have different clocks.
            interval_start = period["start_utc"] + timedelta(hours=elapsed)
            for location_data in solar_data:
                offset = timezone(timedelta(hours=location_data["utc_offset"]))
                local_time = interval_start.astimezone(offset)
                next_hour = local_time.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
                hours_to_boundary = (next_hour - local_time).total_seconds() / 3600
                dt_hours = min(dt_hours, hours_to_boundary)
            midpoint = elapsed + dt_hours / 2
            time_utc = period["start_utc"] + timedelta(hours=midpoint)
            mile = period["start_mile"] + period["speed"] * midpoint

            # Find the two sampling locations surrounding the truck.
            while station < len(coordinates) - 2 and mile > coordinates[station + 1]["mile"]:
                station += 1
            left_mile = coordinates[station]["mile"]
            right_mile = coordinates[station + 1]["mile"]
            fraction = (mile - left_mile) / (right_mile - left_mile)
            left_kw = power_at_time(solar_data[station], time_utc)
            right_kw = power_at_time(solar_data[station + 1], time_utc)
            power_kw = (1 - fraction) * left_kw + fraction * right_kw
            if period["status"] == "Parked":
                power_kw *= PARKED_FACTOR

            # MIDPOINT RIEMANN SUM: rectangle area = power (kW) * time (h).
            energy_kwh = power_kw * dt_hours
            total_kwh += energy_kwh
            # end_elapsed_hours and end_mile mark the END of this interval, which is
            # where cumulative_kwh applies. They are used for the energy graph.
            end_elapsed_hours = ((period["start_utc"] - trip_start).total_seconds() / 3600
                                 + elapsed + dt_hours)
            end_mile = period["start_mile"] + period["speed"] * (elapsed + dt_hours)
            results.append({"midpoint_utc": time_utc.isoformat(), "route_mile": mile,
                            "status": period["status"], "duration_hours": dt_hours,
                            "power_kw": power_kw, "energy_kwh": energy_kwh,
                            "cumulative_kwh": total_kwh,
                            "end_elapsed_hours": end_elapsed_hours, "end_mile": end_mile})
            elapsed += dt_hours
    return results


# ==================== 4. PRINT AND SAVE USEFUL RESULTS ====================
def show_results(coordinates, schedule, results):
    driving_kwh = 0
    parked_kwh = 0
    driving_hours = 0
    parked_hours = 0
    for row in results:
        if row["status"] == "Driving":
            driving_kwh += row["energy_kwh"]
            driving_hours += row["duration_hours"]
        else:
            parked_kwh += row["energy_kwh"]
            parked_hours += row["duration_hours"]
    total_kwh = driving_kwh + parked_kwh
    total_miles = coordinates[-1]["mile"]
    arrival = schedule[-1]["start_utc"] + timedelta(hours=schedule[-1]["hours"])
    print("\nTRIP RESULTS (typical-year weather; AC energy)")
    print(f"Route distance:       {total_miles:.1f} miles")
    print(f"Sampling locations:   {len(coordinates)}")
    print(f"Driving / parked:     {driving_hours:.2f} / {parked_hours:.2f} hours")
    print(f"Total trip time:      {driving_hours + parked_hours:.2f} hours")
    print(f"End time (UTC):       {arrival.isoformat()}")
    print(f"Solar while driving:  {driving_kwh:.2f} kWh")
    print(f"Solar while parked:   {parked_kwh:.2f} kWh")
    print(f"TOTAL SOLAR ENERGY:   {total_kwh:.2f} kWh")
    print(f"Solar per route mile: {total_kwh / total_miles:.4f} kWh/mile")

    # These output files open in Excel. No extra input files are required.
    for filename, rows in [("route_coordinates.csv", coordinates), ("solar_trip_results.csv", results)]:
        with open(filename, "w", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(file, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
        print("Saved:", filename)


# ==================== 5. CUMULATIVE ENERGY GRAPH ====================
def plot_energy(results, stops, stop_styles, output_file):
    """Cumulative solar energy against time (left) and against distance (right).

    On the distance graph, the vertical jumps are energy collected while the truck
    is parked: the miles stay the same but the energy keeps adding up.
    Returns the figure (main.py shows it).
    """
    hours = np.array([0.0] + [r["end_elapsed_hours"] for r in results])
    miles = np.array([0.0] + [r["end_mile"] for r in results])
    kwh = np.array([0.0] + [r["cumulative_kwh"] for r in results])
    driving_kwh = sum(r["energy_kwh"] for r in results if r["status"] == "Driving")
    parked_kwh = sum(r["energy_kwh"] for r in results if r["status"] == "Parked")

    fig, (ax_time, ax_dist) = plt.subplots(1, 2, figsize=(15, 6.5), sharey=True,
                                           constrained_layout=True)
    line_color = "#1f5fbf"
    ax_time.plot(hours, kwh, color=line_color, linewidth=2.4)
    ax_dist.plot(miles, kwh, color=line_color, linewidth=2.4)

    # Shade parked periods on the time graph; mark each stop on both graphs.
    used_kinds = []
    for stop in stops:
        style = stop_styles[stop["kind"]]
        if stop["kind"] not in used_kinds:
            used_kinds.append(stop["kind"])
        start = stop["elapsed_hours"]
        ax_time.axvspan(start, start + stop["hours"], color=style["color"], alpha=0.22, lw=0)
        energy_at_stop = float(np.interp(start, hours, kwh))
        for ax, x in ((ax_time, start), (ax_dist, stop["mile"])):
            ax.scatter([x], [energy_at_stop], s=90, c=style["color"], marker=style["marker"],
                       edgecolors="black", linewidths=0.9, zorder=6)
            ax.annotate(str(stop["number"]), (x, energy_at_stop), textcoords="offset points",
                        xytext=(-4, 8), fontsize=8, fontweight="bold")

    total = kwh[-1]
    ax_time.annotate(f"{total:.1f} kWh", (hours[-1], total), textcoords="offset points",
                     xytext=(-8, -16), ha="right", fontsize=10, fontweight="bold")
    ax_dist.annotate(f"{total:.1f} kWh", (miles[-1], total), textcoords="offset points",
                     xytext=(-8, -16), ha="right", fontsize=10, fontweight="bold")

    ax_time.set_title("Cumulative energy vs. time")
    ax_time.set_xlabel("Hours since departure")
    ax_time.set_ylabel("Cumulative solar energy (kWh, AC)")
    ax_dist.set_title("Cumulative energy vs. distance")
    ax_dist.set_xlabel("Route mile")
    for ax in (ax_time, ax_dist):
        ax.grid(True, alpha=0.3)
        ax.set_xlim(left=0)
        ax.set_ylim(bottom=0)

    handles = [plt.Line2D([], [], color=line_color, linewidth=2.4, label="Cumulative solar energy")]
    for kind in used_kinds:
        style = stop_styles[kind]
        handles.append(plt.Line2D([], [], marker=style["marker"], color="w", markerfacecolor=style["color"],
                                  markeredgecolor="black", markersize=9, label=style["label"]))
    ax_time.legend(handles=handles, loc="upper left", fontsize=9, framealpha=0.95)

    fig.suptitle(f"Solar energy over {miles[-1]:,.0f} miles and {hours[-1]:.1f} hours: "
                 f"{total:.1f} kWh ({driving_kwh:.1f} driving, {parked_kwh:.1f} parked)",
                 fontsize=14, fontweight="bold")
    fig.savefig(output_file, dpi=200, bbox_inches="tight")
    print("Saved:", output_file)
    return fig


if __name__ == "__main__":
    print("This file is a helper module. Run main.py instead.")

# Model notes:
# - Reduce TIME_STEP_MINUTES to check Riemann-sum convergence. A smaller step
#   improves numerical integration; the weather data is still only hourly.
# - Stops occur at calculated road miles, not verified truck-stop facilities.
# - AC output already includes system losses and inverter behavior. Do not
#   apply the same losses again. This is gross generation, not usable battery
#   energy or net savings after refrigeration demand, added mass, and drag.
# - This version makes fresh API requests each run (no caching).
# API reference: https://developer.nlr.gov/docs/solar/pvwatts/v8/

# ==================== 6. TRUCK ENERGY CONSUMPTION GRAPH ====================
def plot_truck_energy(schedule, stops, stop_styles, consumption_kwh_per_mile, output_file):
    """Plot cumulative traction energy used by the truck against time and distance.

    Energy is consumed while driving at the specified kWh/mile rate. During
    parked periods, traction energy remains constant. This is a route-energy
    estimate, not a complete vehicle battery simulation.
    """
    if consumption_kwh_per_mile <= 0:
        raise ValueError("Truck energy consumption must be greater than zero.")
    if not schedule:
        raise ValueError("The trip schedule is empty.")

    trip_start = schedule[0]["start_utc"]
    hours = [0.0]
    miles = [0.0]
    energy = [0.0]
    total_energy = 0.0

    for period in schedule:
        elapsed_start = (period["start_utc"] - trip_start).total_seconds() / 3600
        elapsed_end = elapsed_start + period["hours"]
        start_mile = period["start_mile"]

        if period["status"] == "Driving":
            end_mile = start_mile + period["speed"] * period["hours"]
            total_energy += (end_mile - start_mile) * consumption_kwh_per_mile
        else:
            end_mile = start_mile

        hours.append(elapsed_end)
        miles.append(end_mile)
        energy.append(total_energy)

    hours = np.asarray(hours, dtype=float)
    miles = np.asarray(miles, dtype=float)
    energy = np.asarray(energy, dtype=float)

    fig, (ax_time, ax_dist) = plt.subplots(
        1, 2, figsize=(15, 6.5), sharey=True, constrained_layout=True
    )
    line_color = "#c05a24"
    ax_time.plot(hours, energy, color=line_color, linewidth=2.4)
    ax_dist.plot(miles, energy, color=line_color, linewidth=2.4)

    used_kinds = []
    for stop in stops:
        style = stop_styles[stop["kind"]]
        if stop["kind"] not in used_kinds:
            used_kinds.append(stop["kind"])
        stop_time = stop["elapsed_hours"]
        energy_at_stop = float(np.interp(stop_time, hours, energy))
        for ax, x in ((ax_time, stop_time), (ax_dist, stop["mile"])):
            ax.scatter([x], [energy_at_stop], s=90, c=style["color"],
                       marker=style["marker"], edgecolors="black",
                       linewidths=0.9, zorder=6)
            ax.annotate(str(stop["number"]), (x, energy_at_stop),
                        textcoords="offset points", xytext=(-4, 8),
                        fontsize=8, fontweight="bold")

    total_miles = miles[-1]
    total_hours = hours[-1]
    total_kwh = energy[-1]
    for ax, x in ((ax_time, total_hours), (ax_dist, total_miles)):
        ax.annotate(f"{total_kwh:,.1f} kWh", (x, total_kwh),
                    textcoords="offset points", xytext=(-8, -16),
                    ha="right", fontsize=10, fontweight="bold")

    ax_time.set_title("Cumulative truck energy consumption vs. time")
    ax_time.set_xlabel("Hours since departure")
    ax_time.set_ylabel("Cumulative truck energy consumed (kWh)")
    ax_dist.set_title("Cumulative truck energy consumption vs. distance")
    ax_dist.set_xlabel("Route mile")

    for ax in (ax_time, ax_dist):
        ax.grid(True, alpha=0.3)
        ax.set_xlim(left=0)
        ax.set_ylim(bottom=0)

    handles = [plt.Line2D([], [], color=line_color, linewidth=2.4,
                          label=f"Truck consumption ({consumption_kwh_per_mile:.2f} kWh/mile)")]
    for kind in used_kinds:
        style = stop_styles[kind]
        handles.append(plt.Line2D([], [], marker=style["marker"], color="w",
                                  markerfacecolor=style["color"], markeredgecolor="black",
                                  markersize=9, label=style["label"]))
    ax_time.legend(handles=handles, loc="upper left", fontsize=9, framealpha=0.95)

    fig.suptitle(
        f"Tesla Semi estimated energy use over {total_miles:,.0f} miles "
        f"and {total_hours:.1f} hours: {total_kwh:,.1f} kWh",
        fontsize=14, fontweight="bold"
    )
    fig.savefig(output_file, dpi=200, bbox_inches="tight")
    print("Saved:", output_file)
    return fig

