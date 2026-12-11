"""Trailer battery experiment: a battery on the trailer of a DIESEL truck.

The battery starts full. The solar panels charge it. The battery runs the cab
HVAC and the lights/electronics all the time, driving or parked. It runs the
reefer only while the diesel engine is off (every parked period: fuel stops and
overnight rests); while driving, the engine runs the reefer. The battery powers
nothing else.

Used by trailer_main.py. Run trailer_main.py, not this file.
Solar data is PVWatts typical-year weather, NOT a forecast for the trip date.
"""
import math
from datetime import timedelta, timezone

import matplotlib.pyplot as plt
import numpy as np

import reefer
import solar_route_simple as solar
import temperature


# ----------------------- SETTINGS TO CHANGE -----------------------
BATTERY_KWH = 100                  # battery size
START_CHARGE_PERCENT = 100         # charge at departure
ROUND_TRIP_EFFICIENCY = 0.92       # energy put into and taken out of the battery loses
                                   # the square root of this each way (92% round trip)
HVAC_KW = 2.71 * 0.50              # cab HVAC compressor: power when on x duty cycle
LIGHTS_ELECTRONICS_KW = 0.5        # lights and baseline electronics
HVAC_LIGHTS_WHILE_DRIVING = True   # True: the battery runs HVAC and lights the whole trip.
                                   # False: only while parked (HVAC at the stops listed below)
HVAC_STOP_KINDS = ("rest", "charge_rest")   # used only when the setting above is False
# The reefer's power comes from reefer.py (and the temperature along the route).


# ==================== 1. BATTERY SIMULATION ====================
def simulate_battery(coordinates, solar_data, temperature_data, schedule):
    """Step through the trip and track the battery's stored energy.

    In each step, solar first runs the loads directly. Extra solar charges the
    battery (energy that does not fit is wasted); if solar is not enough, the
    battery covers the rest (anything it cannot cover is counted as unmet).
    Returns the percentage history and the totals.
    """
    if BATTERY_KWH <= 0:
        raise ValueError("BATTERY_KWH must be positive.")
    if not 0 <= START_CHARGE_PERCENT <= 100:
        raise ValueError("START_CHARGE_PERCENT must be between 0 and 100.")
    one_way = math.sqrt(ROUND_TRIP_EFFICIENCY)
    stored = BATTERY_KWH * START_CHARGE_PERCENT / 100
    totals = {"solar": 0.0, "load": 0.0, "wasted": 0.0, "unmet": 0.0}
    hours_list = [0.0]
    percent_list = [stored / BATTERY_KWH * 100]

    station = 0
    trip_start = schedule[0]["start_utc"]
    for period in schedule:
        elapsed = 0
        while elapsed < period["hours"] - 0.000000001:
            # Same stepping as the solar model: short steps that also end at every
            # weather-hour boundary, so one step never spans two hourly power values.
            dt_hours = min(solar.TIME_STEP_MINUTES / 60, period["hours"] - elapsed)
            interval_start = period["start_utc"] + timedelta(hours=elapsed)
            for location_data in solar_data:
                offset = timezone(timedelta(hours=location_data["utc_offset"]))
                local_time = interval_start.astimezone(offset)
                next_hour = local_time.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
                dt_hours = min(dt_hours, (next_hour - local_time).total_seconds() / 3600)
            midpoint = elapsed + dt_hours / 2
            time_utc = period["start_utc"] + timedelta(hours=midpoint)
            mile = period["start_mile"] + period["speed"] * midpoint

            # Solar power: blend the two sampling locations around the truck.
            while station < len(coordinates) - 2 and mile > coordinates[station + 1]["mile"]:
                station += 1
            left_mile = coordinates[station]["mile"]
            right_mile = coordinates[station + 1]["mile"]
            fraction = (mile - left_mile) / (right_mile - left_mile)
            left_kw = solar.power_at_time(solar_data[station], time_utc)
            right_kw = solar.power_at_time(solar_data[station + 1], time_utc)
            solar_kw = (1 - fraction) * left_kw + fraction * right_kw
            if period["status"] == "Parked":
                solar_kw *= solar.PARKED_FACTOR
            solar_kwh = solar_kw * dt_hours
            totals["solar"] += solar_kwh

            # Battery load. The reefer only while the engine is off (parked). HVAC and
            # lights all the time if HVAC_LIGHTS_WHILE_DRIVING is on, otherwise only parked.
            engine_off = period["status"] == "Parked"
            load_kw = 0.0
            if engine_off:
                if temperature_data is None:
                    reefer_kw = reefer.no_temperature_kw(time_utc.month)
                else:
                    left_c = temperature.temperature_at_time(
                        temperature_data[station], time_utc, solar_data[station]["utc_offset"])
                    right_c = temperature.temperature_at_time(
                        temperature_data[station + 1], time_utc, solar_data[station + 1]["utc_offset"])
                    reefer_kw = reefer.reefer_kw((1 - fraction) * left_c + fraction * right_c)
                load_kw += reefer_kw / reefer.EPTO_EFFICIENCY
            if engine_off or HVAC_LIGHTS_WHILE_DRIVING:
                load_kw += LIGHTS_ELECTRONICS_KW
                if HVAC_LIGHTS_WHILE_DRIVING or period.get("kind") in HVAC_STOP_KINDS:
                    load_kw += HVAC_KW
            load_kwh = load_kw * dt_hours
            totals["load"] += load_kwh

            # Solar runs the loads directly first; then the battery takes the surplus
            # or covers the shortfall.
            direct_kwh = min(solar_kwh, load_kwh)
            surplus_kwh = solar_kwh - direct_kwh
            shortfall_kwh = load_kwh - direct_kwh
            if surplus_kwh > 0:
                room = BATTERY_KWH - stored
                accepted = min(surplus_kwh * one_way, room)
                stored += accepted
                totals["wasted"] += surplus_kwh - accepted / one_way
            if shortfall_kwh > 0:
                needed = shortfall_kwh / one_way
                if needed <= stored:
                    stored -= needed
                else:
                    totals["unmet"] += shortfall_kwh - stored * one_way
                    stored = 0.0

            hours_list.append((period["start_utc"] - trip_start).total_seconds() / 3600
                              + elapsed + dt_hours)
            percent_list.append(stored / BATTERY_KWH * 100)
            elapsed += dt_hours
    return {"hours": np.array(hours_list), "percent": np.array(percent_list),
            "stored_kwh": stored, "totals": totals}


# ==================== 2. PRINT RESULTS ====================
def show_results(battery):
    totals = battery["totals"]
    stored = battery["stored_kwh"]
    print("\nTRAILER BATTERY RESULTS (typical-year weather)")
    print(f"Battery size:            {BATTERY_KWH:g} kWh")
    print(f"Total solar generation:  {totals['solar']:.2f} kWh")
    print(f"Battery left:            {stored:.2f} kWh ({stored / BATTERY_KWH * 100:.1f}%)")
    print()
    print(f"Reefer, HVAC, lights:    {totals['load']:.2f} kWh used from the battery system")
    print(f"Solar wasted:            {totals['wasted']:.2f} kWh (battery was full)")
    print(f"Load not covered:        {totals['unmet']:.2f} kWh (battery was empty)")


# ==================== 3. BATTERY GRAPH ====================
def plot_battery(battery, stops, stop_styles, output_file):
    """Battery percentage against time. Shaded bands are the parked periods,
    when the engine is off and the battery powers the loads. Returns the figure."""
    hours, percent = battery["hours"], battery["percent"]
    fig, ax = plt.subplots(figsize=(12, 6), constrained_layout=True)
    line_color = "#1f5fbf"
    ax.plot(hours, percent, color=line_color, linewidth=2.4)

    used_kinds = []
    for stop in stops:
        style = stop_styles[stop["kind"]]
        if stop["kind"] not in used_kinds:
            used_kinds.append(stop["kind"])
        ax.axvspan(stop["elapsed_hours"], stop["elapsed_hours"] + stop["hours"],
                   color=style["color"], alpha=0.18, lw=0)

    ax.annotate(f"{percent[-1]:.1f}%", (hours[-1], percent[-1]), textcoords="offset points",
                xytext=(-8, 10), ha="right", fontsize=10, fontweight="bold")
    ax.set_ylim(0, 105)
    ax.set_xlim(0, hours[-1])
    ax.set_xlabel("Hours since departure")
    ax.set_ylabel("Battery charge (%)")
    ax.set_title(f"Trailer battery charge ({BATTERY_KWH:g} kWh battery)", fontsize=14, fontweight="bold")
    ax.grid(True, alpha=0.3)

    handles = [plt.Line2D([], [], color=line_color, linewidth=2.4, label="Battery charge")]
    for kind in used_kinds:
        style = stop_styles[kind]
        handles.append(plt.Rectangle((0, 0), 1, 1, color=style["color"], alpha=0.18,
                                     label=f"{style['label']} (engine off)"))
    ax.legend(handles=handles, loc="lower left", fontsize=9, framealpha=0.95)
    fig.savefig(output_file, dpi=200, bbox_inches="tight")
    return fig


if __name__ == "__main__":
    print("This file is a helper module. Run trailer_main.py instead.")
