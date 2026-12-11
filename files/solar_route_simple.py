"""Estimate solar energy generated during a truck trip.

This is the solar model, now used as a helper module by main.py. The route and
the stop schedule come from route_map.py; this file turns them into energy.
Run main.py, not this file.

PVWatts uses typical-year weather, NOT a forecast for the selected date.
This model assumes horizontal roof panels and constant driving speed.
Get a PVWatts key at https://developer.nlr.gov/signup/
"""

import math
import os
import sys
from datetime import datetime, timedelta, timezone

import matplotlib.pyplot as plt
import numpy as np
import requests

import reefer
import temperature


# ----------------------- SETTINGS TO CHANGE -----------------------
SPACING_MILES = 100          # distance between PVWatts sampling locations
TIME_STEP_MINUTES = 5
TRAILER_ROOF_SA = 40
PERCENT_COVERAGE = 0.9
PANEL_AREA_M2 = TRAILER_ROOF_SA*PERCENT_COVERAGE
MODULE_EFFICIENCY = 0.25
SYSTEM_SIZE_KW = PANEL_AREA_M2 * MODULE_EFFICIENCY #9.00kW system
SYSTEM_LOSSES_PERCENT = 20.6
INVERTER_EFFICIENCY_PERCENT = 97
DC_AC_RATIO = 1.1
PARKED_FACTOR = 1.0          # 1 = normal output; 0 = fully covered

# Truck energy use. Hills use the simple potential-energy model:
#   climbing:   battery kWh = m*g*dh / 3.6e6 / DRIVE_EFFICIENCY
#   descending: battery kWh = m*g*dh / 3.6e6 * REGEN_EFFICIENCY   (negative = energy gained)
KWH_PER_MILE_FLAT = 1.7      # flat-road consumption; hills are added on top of this
TRUCK_MASS_KG = 36300        # tractor + trailer + cargo (about 80,000 lb)
DRIVE_EFFICIENCY = 0.90      # battery to wheels
REGEN_EFFICIENCY = 0.65      # wheels to battery while braking downhill
ELEVATION_GRID_MILES = 0.25  # the elevation profile is resampled at this spacing
ELEVATION_SMOOTH_MILES = 0.75  # moving-average window that removes elevation jitter
GRAVITY = 9.81

# Other loads. Each is an average: power when on x duty cycle.
# The reefer is handled separately in reefer.py and temperature.py.
HVAC_KW = 2.71 * 0.50                            # cab HVAC compressor
ELECTRONICS_KW = 0.5                             # baseline electrical load, always on
OTHER_AUX_KW = 2.19 * 0.05 + 5.49 * 0.04 + 0.16  # air-brake pump, cooling fan, motor cooling
                                                 # pump; counted while driving only
HVAC_PARKED_KINDS = ("rest", "charge_rest")      # parked stops where the cab HVAC runs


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


# ==================== 2B. HILL ENERGY PROFILE ====================
def build_hill_profile(road_points, road_miles, total_miles):
    """Smooth the elevation along the route and total up the hill energy.

    Returns a dictionary with, for each grid mile: the smoothed elevation (m) and
    the cumulative battery energy (kWh) caused by hills. Climbs cost energy;
    descents give some back. Using the grid (not the 5-minute steps) to decide
    what is a climb and what is a descent keeps small hills from cancelling out.
    """
    if any(len(point) < 3 for point in road_points):
        raise ValueError("The route has no elevation data. Make sure get_route() in "
                         "route_map.py sends \"elevation\": True.")
    miles = np.array(road_miles, dtype=float)
    elevations = np.array([point[2] for point in road_points], dtype=float)

    grid = np.arange(0, total_miles, ELEVATION_GRID_MILES)
    grid = np.append(grid, total_miles)
    grid_elev = np.interp(grid, miles, elevations)

    # Moving average (edges padded with the end values so the ends are not pulled to zero).
    window = max(1, int(round(ELEVATION_SMOOTH_MILES / ELEVATION_GRID_MILES)))
    if window > 1:
        padded = np.pad(grid_elev, (window // 2, window - 1 - window // 2), mode="edge")
        grid_elev = np.convolve(padded, np.ones(window) / window, mode="valid")

    delta_h = np.diff(grid_elev)                                   # metres per grid step
    wheel_kwh = TRUCK_MASS_KG * GRAVITY * delta_h / 3.6e6          # E_grav at the wheels
    battery_kwh = np.where(wheel_kwh > 0, wheel_kwh / DRIVE_EFFICIENCY,
                           wheel_kwh * REGEN_EFFICIENCY)
    cumulative = np.concatenate([[0.0], np.cumsum(battery_kwh)])
    return {"miles": grid, "elevation_m": grid_elev, "hill_cum_kwh": cumulative,
            "climb_m": float(delta_h[delta_h > 0].sum()),
            "descent_m": float(-delta_h[delta_h < 0].sum())}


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


def calculate_energy(coordinates, solar_data, schedule, hill_profile, temperature_data=None):
    results = []
    total_kwh = 0
    total_used_kwh = 0
    total_flat_kwh = 0
    total_hill_kwh = 0
    total_reefer_kwh = 0
    total_aux_kwh = 0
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

            # Reefer power from the outside temperature at the truck (the two nearest
            # sampling points blended by mileage, each on its own local time).
            if temperature_data is None:
                temperature_c = math.nan
                reefer_kw = reefer.no_temperature_kw(time_utc.month) / reefer.EPTO_EFFICIENCY
            else:
                left_c = temperature.temperature_at_time(
                    temperature_data[station], time_utc, solar_data[station]["utc_offset"])
                right_c = temperature.temperature_at_time(
                    temperature_data[station + 1], time_utc, solar_data[station + 1]["utc_offset"])
                temperature_c = (1 - fraction) * left_c + fraction * right_c
                reefer_kw = reefer.reefer_kw(temperature_c) / reefer.EPTO_EFFICIENCY

            # Energy USED: driving (flat road + hills, negative on net downhill = regen),
            # the reefer, and the other loads.
            if period["status"] == "Driving":
                start_mile = period["start_mile"] + period["speed"] * elapsed
                flat_kwh = KWH_PER_MILE_FLAT * (end_mile - start_mile)
                hill_kwh = float(np.interp(end_mile, hill_profile["miles"], hill_profile["hill_cum_kwh"])
                                 - np.interp(start_mile, hill_profile["miles"], hill_profile["hill_cum_kwh"]))
                aux_kw = HVAC_KW + ELECTRONICS_KW + OTHER_AUX_KW
            else:
                flat_kwh = 0.0
                hill_kwh = 0.0
                aux_kw = ELECTRONICS_KW
                if period.get("kind") in HVAC_PARKED_KINDS:
                    aux_kw += HVAC_KW
            reefer_kwh = reefer_kw * dt_hours
            aux_kwh = aux_kw * dt_hours
            used_kwh = flat_kwh + hill_kwh + reefer_kwh + aux_kwh
            total_used_kwh += used_kwh
            total_flat_kwh += flat_kwh
            total_hill_kwh += hill_kwh
            total_reefer_kwh += reefer_kwh
            total_aux_kwh += aux_kwh
            elevation_m = float(np.interp(end_mile, hill_profile["miles"], hill_profile["elevation_m"]))
            results.append({"midpoint_utc": time_utc.isoformat(), "route_mile": mile,
                            "status": period["status"], "duration_hours": dt_hours,
                            "power_kw": power_kw, "energy_kwh": energy_kwh,
                            "cumulative_kwh": total_kwh,
                            "end_elapsed_hours": end_elapsed_hours, "end_mile": end_mile,
                            "temperature_c": temperature_c, "reefer_kw": reefer_kw,
                            "used_kwh": used_kwh, "cumulative_used_kwh": total_used_kwh,
                            "cumulative_flat_kwh": total_flat_kwh,
                            "cumulative_hill_kwh": total_hill_kwh,
                            "cumulative_reefer_kwh": total_reefer_kwh,
                            "cumulative_aux_kwh": total_aux_kwh, "elevation_m": elevation_m})
            elapsed += dt_hours
    return results


# Terminal colours (ANSI codes). Turned off automatically if output is redirected to a file.
GREEN = "\033[32m"
YELLOW = "\033[33m"
RED = "\033[31m"
RESET = "\033[0m"
if os.name == "nt":
    os.system("")            # lets older Windows consoles show ANSI colours


def solar_percent(solar_kwh, item_kwh):
    """Text like '94.5%': how much of this item the solar energy covers.

    Green at 100% or more, yellow from 80% to just under 100%, red below 80%. Items that are zero or negative
    (such as net energy gained on downhills) have no meaningful percentage.
    """
    if item_kwh <= 0:
        return "n/a"
    percent = solar_kwh / item_kwh * 100
    text = f"{percent:.1f}%"
    if not sys.stdout.isatty():
        return text
    color = GREEN if percent >= 100 else YELLOW if percent >= 80 else RED
    return color + text + RESET


# ==================== 4. PRINT AND SAVE USEFUL RESULTS ====================
def show_results(coordinates, schedule, results, hill_profile):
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

    last = results[-1]
    used_kwh = last["cumulative_used_kwh"]
    trip_hours = driving_hours + parked_hours

    def row(label, kwh, note=""):
        print(f"{label:<28}{kwh:>9.1f} kWh   solar covers {solar_percent(total_kwh, kwh)}{note}")

    print("\nTRUCK ENERGY USE (battery side)")
    print(f"Total climb / descent:   {hill_profile['climb_m'] * 3.28084:,.0f} ft / "
          f"{hill_profile['descent_m'] * 3.28084:,.0f} ft")
    row(f"Flat-road driving ({KWH_PER_MILE_FLAT}/mi):", last["cumulative_flat_kwh"])
    row("Hill effect (net):", last["cumulative_hill_kwh"])
    row("Reefer:", last["cumulative_reefer_kwh"],
        f"   (average {last['cumulative_reefer_kwh'] / trip_hours:.2f} kW)")
    row("HVAC, electronics, etc.:", last["cumulative_aux_kwh"])
    row("TOTAL ENERGY USED:", used_kwh, f"   ({used_kwh / total_miles:.3f} kWh/mile)")
    print(f"(Each percentage compares all {total_kwh:.1f} kWh of solar with that one line.)")

    print()
    if used_kwh > 0:
        print(f"Solar covers {solar_percent(total_kwh, used_kwh)} of the truck's total energy use")
    else:
        print("Solar share of energy use: not meaningful (net energy used is not positive)")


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
    return fig


# ==================== 6. ENERGY USE GRAPH ====================
def plot_usage(results, hill_profile, stops, stop_styles, output_file):
    """Cumulative energy used against route mile.

    Gray area (right axis): elevation profile. Dashed gray line: the same trip
    (reefer and other loads included) on a flat road. Returns the figure.
    """
    miles = np.array([0.0] + [r["end_mile"] for r in results])
    used = np.array([0.0] + [r["cumulative_used_kwh"] for r in results])
    hill = np.array([0.0] + [r["cumulative_hill_kwh"] for r in results])
    flat = used - hill           # the same trip with the hill effect taken out

    fig, ax = plt.subplots(figsize=(10, 6.5), constrained_layout=True)
    line_color = "#c0392b"
    ax.plot(miles, flat, color="gray", linewidth=1.6, linestyle="--")
    ax.plot(miles, used, color=line_color, linewidth=2.4)

    # Elevation profile behind the graph, on its own axis (feet).
    ax_elev = ax.twinx()
    ax_elev.fill_between(hill_profile["miles"], hill_profile["elevation_m"] * 3.28084,
                         color="#888888", alpha=0.18, lw=0)
    ax_elev.set_ylim(bottom=0)
    ax_elev.set_ylabel("Elevation (ft)")
    ax.set_zorder(ax_elev.get_zorder() + 1)
    ax.patch.set_visible(False)

    used_kinds = []
    for stop in stops:
        style = stop_styles[stop["kind"]]
        if stop["kind"] not in used_kinds:
            used_kinds.append(stop["kind"])
        y = float(np.interp(stop["mile"], miles, used))
        ax.scatter([stop["mile"]], [y], s=90, c=style["color"], marker=style["marker"],
                   edgecolors="black", linewidths=0.9, zorder=6)
        ax.annotate(str(stop["number"]), (stop["mile"], y), textcoords="offset points",
                    xytext=(-4, 8), fontsize=8, fontweight="bold")

    total = used[-1]
    ax.annotate(f"{total:.1f} kWh", (miles[-1], total), textcoords="offset points",
                xytext=(-8, -16), ha="right", fontsize=10, fontweight="bold")

    ax.set_title("Cumulative energy used vs. distance")
    ax.set_xlabel("Route mile")
    ax.set_ylabel("Cumulative energy used (kWh, battery)")
    ax.grid(True, alpha=0.3)
    ax.set_xlim(left=0)

    handles = [plt.Line2D([], [], color=line_color, linewidth=2.4, label="Energy used (with hills and regen)"),
               plt.Line2D([], [], color="gray", linewidth=1.6, linestyle="--",
                          label="Same trip on a flat road (no hills)"),
               plt.Rectangle((0, 0), 1, 1, color="#888888", alpha=0.18, label="Elevation (right axis)")]
    for kind in used_kinds:
        style = stop_styles[kind]
        handles.append(plt.Line2D([], [], marker=style["marker"], color="w", markerfacecolor=style["color"],
                                  markeredgecolor="black", markersize=9, label=style["label"]))
    ax.legend(handles=handles, loc="upper left", fontsize=9, framealpha=0.95)

    fig.suptitle(f"Energy used over {miles[-1]:,.0f} miles: {total:.0f} kWh "
                 f"({total / miles[-1]:.2f} kWh/mile; hills {hill[-1]:+.0f} kWh)",
                 fontsize=14, fontweight="bold")
    fig.savefig(output_file, dpi=200, bbox_inches="tight")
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
