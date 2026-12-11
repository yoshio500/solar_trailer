"""Shared engine for the reefer solar + battery payback models.

Used by payback_diesel.py and payback_ev.py. Run one of those, not this file.

What is being paid back
-----------------------
A refrigerated trailer normally carries a second diesel engine (the transport
refrigeration unit, TRU, or "reefer") that runs whenever cargo is loaded. The
upgrade replaces that engine with an electric reefer powered by roof solar
panels and a battery (100 kWh by default). The payback compares
    baseline = diesel the TRU engine would burn + its maintenance
    upgrade  = electricity bought to cover what the solar cannot + electric maintenance

One trip cycle
--------------
Each trip is modeled as a full cycle that repeats TRIPS_PER_YEAR times:
    1. dwell at the depot (loading / pre-cooling), reefer ON, plugged in or not
    2. the route itself, reefer ON (5-minute solar steps from main.py)
    3. dwell at the receiver (unloading / waiting), reefer ON, plugged in or not
    4. parked until the next trip, reefer OFF
The panels generate in every part of the cycle. Spare solar charges the battery,
including while the trailer is parked between trips, so less has to be bought
from the grid before the next trip. When plugged in, the grid only tops up what
the sun has not already put back. The battery's charge is carried from one
cycle to the next until it settles (steady state).

Reefer load
-----------
With temperatures from main.py (Open-Meteo), the electric reefer's power is
worked out every step from the outside air temperature and the setpoint:
heat leaking through the trailer walls plus internal gains, divided by the
cooling efficiency (which falls as the temperature lift grows), plus fans;
below the setpoint it heats instead. A diesel TRU's fuel burn follows the same
load. Without temperatures it falls back to a fixed load by month.

Inputs (written by main.py)
    monthly_solar/solar_trip_results_MM.csv  - one trip per month (5-minute steps,
                                               with ambient_c when temperatures are on)
    monthly_solar/route_coordinates.csv      - the sampling sites
    monthly_solar/endpoints_hourly.csv       - hourly solar and temperature at the
                                               depot and the receiver
    us_cities.csv                            - to work out which state each step is in

Price data
    Diesel:      EIA weekly retail on-highway diesel price, by PADD region.
    Electricity: EIA Electric Power Monthly Table 5.6.A, industrial price by state.
    A snapshot of both is built in below. With an EIA API key (free at
    https://www.eia.gov/opendata/register.php) the latest values are fetched.
"""
import csv
import math
import os
from datetime import datetime, timedelta, timezone

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
MONTH_NAMES = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()

# ======================= BUILT-IN PRICE SNAPSHOT =======================
# EIA weekly retail on-highway diesel, $/gal including taxes, survey of 2026-11-09.
# EIA publishes PADD 5 with California split out; "PADD5" here is the whole
# West Coast average and is used for the non-California PADD 5 states.
DIESEL_SNAPSHOT_DATE = "2026-11-09"
DIESEL_SNAPSHOT = {"US": 6.127, "PADD1": 5.920, "PADD2": 6.201, "PADD3": 5.741,
                   "PADD4": 6.206, "PADD5": 7.110, "CA": 7.897}

# EIA's PADD regions (California is its own sub-region of PADD 5).
PADD_STATES = {
    "PADD1": "CT ME MA NH RI VT DE DC MD NJ NY PA FL GA NC SC VA WV",
    "PADD2": "IL IN IA KS KY MI MN MO NE ND OH OK SD TN WI",
    "PADD3": "AL AR LA MS NM TX",
    "PADD4": "CO ID MT UT WY",
    "PADD5": "AK AZ HI NV OR WA",
    "CA": "CA",
}
STATE_TO_PADD = {s: region for region, states in PADD_STATES.items() for s in states.split()}

# EIA Electric Power Monthly Table 5.6.A, industrial sector, cents/kWh,
# August 2026 (preliminary).
ELECTRICITY_SNAPSHOT_DATE = "2026-08"
INDUSTRIAL_CENTS_SNAPSHOT = {
    "AL": 8.11, "AK": 23.13, "AZ": 9.73, "AR": 7.85, "CA": 24.12, "CO": 9.98,
    "CT": 16.18, "DE": 10.40, "DC": 18.53, "FL": 8.93, "GA": 13.05, "HI": 39.33,
    "ID": 9.71, "IL": 11.33, "IN": 9.28, "IA": 9.31, "KS": 8.49, "KY": 7.37,
    "LA": 6.10, "ME": 14.24, "MD": 12.19, "MA": 20.03, "MI": 8.99, "MN": 9.96,
    "MS": 7.57, "MO": 9.89, "MT": 7.97, "NE": 8.37, "NV": 10.20, "NH": 17.26,
    "NJ": 16.24, "NM": 5.08, "NY": 10.54, "NC": 8.23, "ND": 8.12, "OH": 9.75,
    "OK": 8.16, "OR": 8.75, "PA": 10.47, "RI": 19.87, "SC": 7.88, "SD": 9.43,
    "TN": 6.92, "TX": 7.21, "UT": 8.56, "VT": 12.72, "VA": 9.98, "WA": 7.43,
    "WV": 8.34, "WI": 10.88, "WY": 8.80, "US": 9.64,
}


def load_prices(eia_api_key=""):
    """Return {"diesel": {region: $/gal}, "elec": {state: $/kWh}, "source": text}.

    Uses the EIA API when a key is given, and falls back to the snapshot above
    if the key is blank or the request fails.
    """
    diesel = dict(DIESEL_SNAPSHOT)
    elec = {s: c / 100 for s, c in INDUSTRIAL_CENTS_SNAPSHOT.items()}
    source = (f"built-in EIA snapshot (diesel week of {DIESEL_SNAPSHOT_DATE}, "
              f"industrial electricity {ELECTRICITY_SNAPSHOT_DATE})")
    key = (eia_api_key or os.environ.get("EIA_API_KEY", "")).strip()
    if not key:
        return {"diesel": diesel, "elec": elec, "source": source}
    try:
        import requests
        base = "https://api.eia.gov/v2"
        areas = {"NUS": "US", "R10": "PADD1", "R20": "PADD2", "R30": "PADD3",
                 "R40": "PADD4", "R50": "PADD5", "SCA": "CA"}
        params = [("api_key", key), ("frequency", "weekly"), ("data[0]", "value"),
                  ("facets[product][]", "EPD2D"), ("sort[0][column]", "period"),
                  ("sort[0][direction]", "desc"), ("length", "100")]
        params += [("facets[duoarea][]", a) for a in areas]
        response = requests.get(f"{base}/petroleum/pri/gnd/data/", params=params, timeout=30)
        response.raise_for_status()
        diesel_date = None
        found = {}
        for row in response.json()["response"]["data"]:
            region = areas.get(row.get("duoarea"))
            if region and region not in found and row.get("value") not in (None, ""):
                found[region] = float(row["value"])
                diesel_date = diesel_date or row.get("period")
        diesel.update(found)

        params = [("api_key", key), ("frequency", "monthly"), ("data[0]", "price"),
                  ("facets[sectorid][]", "IND"), ("sort[0][column]", "period"),
                  ("sort[0][direction]", "desc"), ("length", "300")]
        response = requests.get(f"{base}/electricity/retail-sales/data/", params=params, timeout=30)
        response.raise_for_status()
        elec_date = None
        found = {}
        for row in response.json()["response"]["data"]:
            state = row.get("stateid")
            if state and state not in found and row.get("price") not in (None, ""):
                found[state] = float(row["price"]) / 100
                elec_date = elec_date or row.get("period")
        elec.update(found)
        source = (f"EIA API (diesel week of {diesel_date}, industrial electricity {elec_date}); "
                  "snapshot values fill any gaps")
    except Exception as error:  # network, key or format problem: keep the snapshot
        print(f"Could not fetch live EIA prices ({error}); using the built-in snapshot.")
    return {"diesel": diesel, "elec": elec, "source": source}


def diesel_price_for_state(prices, state):
    return prices["diesel"].get(STATE_TO_PADD.get(state, ""), prices["diesel"]["US"])


def elec_price_for_state(prices, state):
    return prices["elec"].get(state, prices["elec"]["US"])


def scale_diesel(prices, us_average):
    """Copy of prices with every diesel region scaled so the US average = us_average."""
    factor = us_average / prices["diesel"]["US"]
    scaled = dict(prices)
    scaled["diesel"] = {k: v * factor for k, v in prices["diesel"].items()}
    return scaled


def scale_elec(prices, factor):
    scaled = dict(prices)
    scaled["elec"] = {k: v * factor for k, v in prices["elec"].items()}
    return scaled


# ======================= LOAD THE TRIP FILES FROM main.py =======================
def find_file(name, folder=None):
    """Look for a file in the given folder, beside this script, then the current folder."""
    if os.path.isabs(name):
        return name
    for directory in [folder, HERE, os.getcwd()]:
        if directory and os.path.exists(os.path.join(directory, name)):
            return os.path.join(directory, name)
    raise ValueError(f"Could not find {name}. Run main.py first, then run this script "
                     "from the same folder (or set TRIP_FOLDER).")


def _read_csv(path):
    with open(path, newline="", encoding="utf-8-sig") as file:
        return list(csv.DictReader(file))


def _float_or_nan(text):
    try:
        return float(text)
    except (TypeError, ValueError):
        return float("nan")


def _load_cities(path):
    rows = _read_csv(path)
    states = [r["state"].strip() for r in rows]
    lats = np.array([float(r["latitude"]) for r in rows])
    lons = np.array([float(r["longitude"]) for r in rows])
    return states, lats, lons


def _nearest_state(lats, lons, city_states, city_lats, city_lons):
    """State of the nearest town in us_cities.csv for each point (approximate near borders)."""
    phi1 = np.radians(lats)[:, None]
    phi2 = np.radians(city_lats)[None, :]
    dlon = np.radians(city_lons[None, :] - lons[:, None])
    a = np.sin((phi2 - phi1) / 2) ** 2 + np.cos(phi1) * np.cos(phi2) * np.sin(dlon / 2) ** 2
    return [city_states[i] for i in np.argmin(a, axis=1)]


def load_trip(results_file, coords_file="route_coordinates.csv",
              cities_file="us_cities.csv", folder=None):
    """Read one trip's solar results and tag every 5-minute step with its state."""
    results = _read_csv(find_file(results_file, folder))
    coords = _read_csv(find_file(coords_file, folder))
    if not results or not coords:
        raise ValueError("The trip CSV files are empty.")
    dt = np.array([float(r["duration_hours"]) for r in results])
    mile = np.array([float(r["route_mile"]) for r in results])
    coord_miles = np.array([float(c["mile"]) for c in coords])
    coord_lats = np.array([float(c["latitude"]) for c in coords])
    coord_lons = np.array([float(c["longitude"]) for c in coords])
    lats = np.interp(mile, coord_miles, coord_lats)
    lons = np.interp(mile, coord_miles, coord_lons)
    city_states, city_lats, city_lons = _load_cities(find_file(cities_file, folder))
    block = np.round(mile / 10).astype(int)      # look up each 10-mile block once
    unique_blocks, first_index = np.unique(block, return_index=True)
    block_states = _nearest_state(lats[first_index], lons[first_index],
                                  city_states, city_lats, city_lons)
    state_of_block = dict(zip(unique_blocks, block_states))
    ends = _nearest_state(coord_lats[[0, -1]], coord_lons[[0, -1]], city_states, city_lats, city_lons)
    first_mid = datetime.fromisoformat(results[0]["midpoint_utc"])
    end_mile = np.array([float(r["end_mile"]) for r in results])
    step_miles = np.diff(np.concatenate([[0.0], end_mile]))
    return {"dt": dt,
            "step_miles": np.maximum(step_miles, 0.0),
            "stop_kind": [r.get("stop_kind", "") or "" for r in results],
            "solar_kwh": np.array([float(r["energy_kwh"]) for r in results]),
            "mile": mile,
            "parked": np.array([r["status"] == "Parked" for r in results]),
            "ambient": np.array([_float_or_nan(r.get("ambient_c")) for r in results]),
            "states": [state_of_block[b] for b in block],
            "start_state": ends[0], "end_state": ends[1],
            "departure_utc": first_mid - timedelta(hours=dt[0] / 2),
            "total_miles": float(coord_miles[-1]), "trip_hours": float(dt.sum()),
            "name": os.path.basename(results_file), "month": first_mid.month}


def load_endpoints(folder):
    """Hourly solar/temperature at the depot and receiver (endpoints_hourly.csv), or None."""
    try:
        rows = _read_csv(find_file("endpoints_hourly.csv", folder))
    except ValueError:
        return None
    get = lambda key: np.array([_float_or_nan(r[key]) for r in rows])
    return {"origin_kw": get("origin_kw"), "destination_kw": get("destination_kw"),
            "origin_temp": get("origin_temp_c"), "destination_temp": get("destination_temp_c"),
            "origin_offset": float(rows[0]["origin_utc_offset"]),
            "destination_offset": float(rows[0]["destination_utc_offset"])}


def load_trips(cfg):
    """Load the 12 monthly trips written by main.py, or the single-date file(s).

    Returns (trips, endpoints, description).
    """
    if cfg["USE_MONTHLY"]:
        for base in [cfg["TRIP_FOLDER"], HERE, os.getcwd()]:
            folder = os.path.join(base, cfg["MONTHLY_FOLDER"]) if base else None
            if folder and os.path.isdir(folder):
                files = sorted(f for f in os.listdir(folder)
                               if f.startswith("solar_trip_results_") and f.endswith(".csv"))
                if files:
                    trips = [load_trip(f, "route_coordinates.csv", cfg["CITIES_FILE"], folder)
                             for f in files]
                    mode = cfg.get("RETURN_TRIP", "none")
                    if mode not in ("loaded", "empty", "none"):
                        raise ValueError('RETURN_TRIP must be "loaded", "empty" or "none".')
                    if mode != "none":
                        for trip, name in zip(trips, files):
                            return_name = name.replace("solar_trip_results_", "return_trip_results_")
                            if not os.path.exists(os.path.join(folder, return_name)):
                                raise ValueError(
                                    f"RETURN_TRIP = \"{mode}\" but {return_name} is missing. Rerun "
                                    "main.py with RETURN_TRIP = True, or set RETURN_TRIP = \"none\".")
                            trip["return"] = load_trip(return_name, "return_route_coordinates.csv",
                                                       cfg["CITIES_FILE"], folder)
                    info = ""
                    info_path = os.path.join(folder, "run_info.txt")
                    if os.path.exists(info_path):
                        with open(info_path, encoding="utf-8") as file:
                            info = " | ".join(line.strip() for line in file if line.strip())
                    months = ", ".join(MONTH_NAMES[t["month"] - 1] for t in trips)
                    return trips, load_endpoints(folder), f"{len(trips)} monthly trips ({months})\n  {info}"
        print(f"No '{cfg['MONTHLY_FOLDER']}' folder found; set MONTHLY_RUNS = True in main.py "
              "and run it to model all 12 months. Using the single-date file(s) instead.")
    trips = [load_trip(f, cfg["COORDINATES_FILE"], cfg["CITIES_FILE"], cfg["TRIP_FOLDER"])
             for f in cfg["RESULT_FILES"]]
    if cfg.get("RETURN_TRIP", "none") != "none":
        print("The return trip is only available with the monthly files; modelling one way only.")
    months = ", ".join(MONTH_NAMES[t["month"] - 1] for t in trips)
    return trips, load_endpoints(cfg["TRIP_FOLDER"]), (
        f"{', '.join(t['name'] for t in trips)} ({months}) - WARNING: not a full year")


def trips_per_file(trips, cfg):
    """Trips per year that each trip file stands for (TRIPS_PER_YEAR or TRIPS_BY_MONTH)."""
    by_month = cfg["TRIPS_BY_MONTH"]
    if by_month is None:
        return [cfg["TRIPS_PER_YEAR"] / len(trips)] * len(trips)
    if len(by_month) != 12:
        raise ValueError("TRIPS_BY_MONTH needs 12 numbers, January to December.")
    count = {}
    for trip in trips:
        count[trip["month"]] = count.get(trip["month"], 0) + 1
    missing = [MONTH_NAMES[m - 1] for m in range(1, 13) if by_month[m - 1] > 0 and m not in count]
    if missing:
        raise ValueError(f"TRIPS_BY_MONTH has trips in {', '.join(missing)} but there is no trip "
                         "file for those months. Run main.py with MONTHLY_RUNS = True.")
    return [by_month[t["month"] - 1] / count[t["month"]] for t in trips]


def cycle_hours_for(trip, trips_per_year_equivalent, cfg):
    """Hours from one departure to the next for this trip file."""
    by_month = cfg["TRIPS_BY_MONTH"]
    if by_month is None:
        return 8760 / cfg["TRIPS_PER_YEAR"]
    days = [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][trip["month"] - 1]
    trips_in_month = by_month[trip["month"] - 1]
    return days * 24 / trips_in_month if trips_in_month else days * 24


# ======================= REEFER LOAD FROM TEMPERATURE =======================
def reefer_kw(ambient_c, month, cfg):
    """Electric reefer power (kW) at each outside temperature.

    heat in (W) = UA x (outside - setpoint) + internal gains (doors, defrost, product)
    cooling efficiency (COP) = CARNOT_FRACTION x Carnot COP between the evaporator
    (setpoint - approach) and the condenser (outside + approach)
    power = fans + heat / COP; when the trailer would get too cold it heats (COP 1).
    Steps without a temperature (or USE_TEMPERATURE = False) use
    REEFER_AVG_KW x REEFER_MONTHLY_FACTOR for that month.
    """
    ambient = np.asarray(ambient_c, dtype=float)
    out = np.full(ambient.shape, cfg["REEFER_AVG_KW"] * cfg["REEFER_MONTHLY_FACTOR"][month - 1])
    if not cfg["USE_TEMPERATURE"]:
        return out
    ok = np.isfinite(ambient)
    outside = ambient[ok]
    setpoint = cfg["SETPOINT_C"]
    heat_w = cfg["TRAILER_UA_W_PER_K"] * (outside - setpoint) + cfg["INTERNAL_GAINS_W"]
    t_evap = setpoint - cfg["EVAPORATOR_APPROACH_K"] + 273.15
    t_cond = outside + cfg["CONDENSER_APPROACH_K"] + 273.15
    cop = cfg["CARNOT_FRACTION"] * t_evap / np.maximum(t_cond - t_evap, 5.0)
    out[ok] = cfg["FAN_KW"] + (np.maximum(heat_w, 0) / cop + np.maximum(-heat_w, 0)) / 1000
    return out


def diesel_gph(kw, cfg):
    """Diesel TRU fuel burn that goes with an electric load of kw.

    DIESEL_TRU_GAL_PER_HOUR is the burn at REEFER_AVG_KW; DIESEL_FIXED_SHARE of it
    does not change with load (engine running at idle speed).
    """
    share = cfg["DIESEL_FIXED_SHARE"]
    return cfg["DIESEL_TRU_GAL_PER_HOUR"] * (share + (1 - share) * np.asarray(kw) / cfg["REEFER_AVG_KW"])


# ======================= BUILD ONE TRIP CYCLE =======================
def _hour_index(time_utc, offset_hours):
    local = time_utc.astimezone(timezone(timedelta(hours=offset_hours)))
    month, day = local.month, local.day
    if month == 2 and day == 29:
        day = 28
    return ((datetime(2001, month, day) - datetime(2001, 1, 1)).days * 24 + local.hour) % 8760


def _site_segment(endpoints, site, start_utc, hours, step_hours, phase, reefer_on, plugged, state):
    """Steps spent at the depot ("origin") or receiver ("destination")."""
    n = int(math.ceil(hours / step_hours - 1e-9)) if hours > 0 else 0
    seg = {k: [] for k in ("dt", "solar", "ambient")}
    for i in range(n):
        dt = min(step_hours, hours - i * step_hours)
        middle = start_utc + timedelta(hours=i * step_hours + dt / 2)
        if endpoints is None:
            kw, temp = 0.0, float("nan")
        else:
            index = _hour_index(middle, endpoints[f"{site}_offset"])
            kw, temp = endpoints[f"{site}_kw"][index], endpoints[f"{site}_temp"][index]
        seg["dt"].append(dt)
        seg["solar"].append(kw * dt)
        seg["ambient"].append(temp)
    seg.update({"reefer_on": [reefer_on] * n, "plugged": [plugged] * n,
                "phase": [phase] * n, "site": [site] * n, "state": [state] * n,
                "route_parked": [False] * n, "miles": [0.0] * n, "stop_kind": [""] * n})
    return seg


def _route_segment(trip, reefer_on, cfg, phase):
    """The 5-minute steps of a trip from main.py (outbound or return)."""
    n = len(trip["dt"])
    plug_ok = bool(cfg["PLUG_IN_WHEN_PARKED"]) and reefer_on
    return {"dt": list(trip["dt"]), "solar": list(trip["solar_kwh"]), "ambient": list(trip["ambient"]),
            "reefer_on": [reefer_on] * n, "plugged": list(trip["parked"] & plug_ok),
            "phase": [phase] * n, "site": ["route"] * n, "state": list(trip["states"]),
            "route_parked": list(trip["parked"]), "miles": list(trip["step_miles"]),
            "stop_kind": list(trip["stop_kind"])}


def build_cycle(trip, endpoints, cycle_hours, cfg):
    """All the steps of one trip cycle (see the top of this file).

    One way:    depot dwell -> route -> receiver dwell -> parked until the next trip
    Round trip: depot dwell -> route -> receiver dwell -> turnaround at the receiver
                (driver's rest, reefer off) -> [loading the backhaul, reefer on] ->
                return route (reefer on if loaded) -> parked at the depot
    """
    d_origin, d_dest = cfg["ORIGIN_DWELL_HOURS"], cfg["DESTINATION_DWELL_HOURS"]
    ret = trip.get("return") if cfg.get("RETURN_TRIP", "none") != "none" else None
    dep = trip["departure_utc"]
    arrive = dep + timedelta(hours=trip["trip_hours"])
    month = MONTH_NAMES[trip["month"] - 1]
    segments = [
        _site_segment(endpoints, "origin", dep - timedelta(hours=d_origin), d_origin, 0.25,
                      "depot dwell", True, cfg["ORIGIN_PLUGGED_IN"], trip["start_state"]),
        _route_segment(trip, True, cfg, "route"),
        _site_segment(endpoints, "destination", arrive, d_dest, 0.25,
                      "receiver dwell", True, cfg["DESTINATION_PLUGGED_IN"], trip["end_state"]),
    ]
    if ret:
        loaded = cfg["RETURN_TRIP"] == "loaded"
        loading = cfg["RETURN_LOADING_HOURS"] if loaded else 0.0
        gap = (ret["departure_utc"] - arrive).total_seconds() / 3600
        turnaround = gap - d_dest - loading
        if turnaround < -0.01:
            raise ValueError(
                f"DESTINATION_DWELL_HOURS + RETURN_LOADING_HOURS ({d_dest + loading:g} h) is longer "
                f"than the {gap:.0f} h main.py left between arriving and leaving again "
                "(RETURN_GAP_HOURS in main.py). Lower one, or raise RETURN_GAP_HOURS and rerun main.py.")
        turnaround = max(0.0, turnaround)
        segments += [
            _site_segment(endpoints, "destination", arrive + timedelta(hours=d_dest), turnaround, 1.0,
                          "turnaround", False, cfg["DESTINATION_PLUGGED_IN"], trip["end_state"]),
            _site_segment(endpoints, "destination", ret["departure_utc"] - timedelta(hours=loading),
                          loading, 0.25, "return loading", True, cfg["DESTINATION_PLUGGED_IN"],
                          trip["end_state"]),
            _route_segment(ret, loaded, cfg, "return"),
        ]
        used = d_origin + trip["trip_hours"] + gap + ret["trip_hours"]
        idle_start = ret["departure_utc"] + timedelta(hours=ret["trip_hours"])
        parked_site, parked_state = "origin", trip["start_state"]
    else:
        used = d_origin + trip["trip_hours"] + d_dest
        idle_start = arrive + timedelta(hours=d_dest)
        parked_site = cfg["PARKED_AT"]
        parked_state = trip["start_state"] if parked_site == "origin" else trip["end_state"]
    idle = cycle_hours - used
    if idle < 0:
        raise ValueError(
            f"{month}: one {'round trip' if ret else 'trip'} takes {used:.0f} h (dwells + driving"
            f"{' both ways' if ret else ''}) but there are only {cycle_hours:.0f} h between departures. "
            "Lower TRIPS_PER_YEAR / TRIPS_BY_MONTH or the dwell hours.")
    segments.append(_site_segment(endpoints, parked_site, idle_start, idle, 1.0,
                                  "parked", False, False, parked_state))
    steps = {key: sum((seg[key] for seg in segments), []) for key in segments[0]}
    steps = {k: (np.array(v) if k not in ("phase", "site", "state", "stop_kind") else v)
             for k, v in steps.items()}
    n = len(steps["dt"])
    steps["topup"] = np.zeros(n, bool)
    parked_idx = [i for i, p in enumerate(steps["phase"]) if p == "parked"]
    if parked_idx and cfg["PARKED_PLUGGED_IN"]:
        steps["topup"][parked_idx[-1]] = True        # grid tops up just before the next trip
        steps["plugged"][parked_idx[-1]] = True
    steps["export_ok"] = steps["plugged"].copy()
    if cfg["PARKED_PLUGGED_IN"]:
        for i in parked_idx:
            steps["export_ok"][i] = True
    on_route = [site == "route" for site in steps["site"]]
    steps["target"] = np.where(on_route, cfg["PLUG_IN_TARGET_FRACTION"], cfg["DEPARTURE_TARGET_FRACTION"])
    steps["plug_kw"] = np.where(on_route, cfg["ROUTE_PLUG_KW"], cfg["DEPOT_PLUG_KW"])
    steps["start_h"] = np.concatenate([[0.0], np.cumsum(steps["dt"])[:-1]])
    steps["month"] = trip["month"]
    return steps


# ======================= BATTERY SIMULATION =======================
def _run_cycle(steps, load_kw, cfg, backup_ok, solar_scale, start_soc):
    eff = math.sqrt(cfg["ROUND_TRIP_EFFICIENCY"])
    max_soc = cfg["BATTERY_KWH"]
    min_soc = max_soc * (1 - cfg["BATTERY_USABLE_FRACTION"])
    span = max_soc - min_soc
    soc = start_soc
    n = len(steps["dt"])
    out = {k: np.zeros(n) for k in ("soc", "load", "solar", "curtailed", "grid", "backup", "unmet")}
    dt_all, solar_all = steps["dt"], steps["solar"] * solar_scale
    for i in range(n):
        dt = dt_all[i]
        load = load_kw[i] * dt
        solar = solar_all[i]
        direct = min(solar, load)
        surplus = solar - direct
        deficit = load - direct
        stored = min(surplus * eff, max_soc - soc)          # spare solar into the battery
        soc += stored
        grid = 0.0
        if steps["plugged"][i]:
            grid = deficit                                   # the plug runs the reefer
            deficit = 0.0
            target = min_soc + span * steps["target"][i]
            headroom = max(0.0, target - soc)
            charge = headroom if steps["topup"][i] else min(headroom, steps["plug_kw"][i] * dt * eff)
            soc += charge
            grid += charge / eff
        else:
            drawn = min(deficit, max(0.0, soc - min_soc) * eff)
            soc -= drawn / eff
            deficit -= drawn
        out["soc"][i] = soc
        out["load"][i] = load
        out["solar"][i] = solar
        out["curtailed"][i] = surplus - stored / eff
        out["grid"][i] = grid
        if deficit > 1e-12:
            if backup_ok[i]:
                out["backup"][i] = deficit
            else:
                out["unmet"][i] = deficit
    return out, soc


def simulate_cycle(steps, load_kw, cfg, backup_ok, solar_scale, start_soc=None):
    """Repeat the cycle until the battery's charge at the start of the cycle settles."""
    max_soc = cfg["BATTERY_KWH"]
    min_soc = max_soc * (1 - cfg["BATTERY_USABLE_FRACTION"])
    soc0 = max_soc if start_soc is None else start_soc
    for _ in range(60):
        out, soc_end = _run_cycle(steps, load_kw, cfg, backup_ok, solar_scale, soc0)
        if abs(soc_end - soc0) < 0.05:
            break
        soc0 = soc_end
    out.update({"start_soc": soc0, "battery_kwh": max_soc, "min_soc": min_soc})
    return out


def usable_percent(sim, soc):
    """Charge as a share of the usable range: 0% = empty (reserve reached), 100% = full."""
    return (soc - sim["min_soc"]) / (sim["battery_kwh"] - sim["min_soc"]) * 100


# ======================= COSTS OF ONE CYCLE =======================
def cycle_costs(trip, steps, prices, solar_scale, year, cfg, mode, start_soc=None):
    """Baseline and upgrade cost of one trip cycle. mode = "diesel_truck" or "ev"."""
    ev = mode == "ev"
    baseline = cfg.get("BASELINE", "diesel_tru")
    on = steps["reefer_on"]
    kw = np.where(on, reefer_kw(steps["ambient"], steps["month"], cfg), 0.0)
    backup_ok = on & bool(ev and cfg.get("EPTO_AVAILABLE", False))
    sim = simulate_cycle(steps, kw, cfg, backup_ok, solar_scale, start_soc)

    d_esc = (1 + cfg["DIESEL_ESCALATION"]) ** (year - 1)
    e_esc = (1 + cfg["ELECTRICITY_ESCALATION"]) ** (year - 1)
    adder = cfg.get("CHARGING_ADDER_PER_KWH", 0.0) if ev else 0.0
    depot = cfg["DEPOT_PRICE_PER_KWH"]
    elec = []
    for site, state, plugged in zip(steps["site"], steps["state"], steps["plugged"]):
        price = depot if (site == "origin" and depot is not None) else elec_price_for_state(prices, state)
        if site == "route" and plugged and not ev:
            price += cfg.get("ROUTE_PLUG_ADDER_PER_KWH", 0.0)
        elec.append(price + adder)
    elec = np.array(elec) * e_esc
    dyed = np.array([max(0.0, diesel_price_for_state(prices, s) - cfg["REEFER_FUEL_TAX_DISCOUNT"])
                     for s in steps["state"]]) * d_esc
    dt = steps["dt"]
    on_hours = float(dt[on].sum())
    gph = np.where(on, diesel_gph(kw, cfg), 0.0)
    diesel_maint = cfg["DIESEL_TRU_MAINT_PER_HOUR"] * on_hours
    electric_maint = diesel_maint * cfg["ELECTRIC_MAINT_FRACTION"]
    epto = cfg.get("EPTO_EFFICIENCY", 1.0)

    # ---- baseline: what the reefer costs without the upgrade
    if baseline == "diesel_tru":
        standby = steps["plugged"] & on & bool(cfg["BASELINE_STANDBY_WHEN_PLUGGED"]) \
            & np.array([site != "route" for site in steps["site"]])
        baseline_energy = float(np.sum(np.where(standby, kw * dt * elec, gph * dt * dyed)))
        baseline_gal = float(np.sum(np.where(standby, 0.0, gph * dt)))
        baseline_maint = diesel_maint
    elif baseline == "electric_tru":
        loss = np.where(steps["plugged"], 1.0, epto)
        baseline_energy = float(np.sum(kw * dt / loss * elec))
        baseline_gal = 0.0
        baseline_maint = electric_maint
    else:
        raise ValueError('BASELINE must be "diesel_tru" or "electric_tru".')

    # ---- upgrade: grid bought, Semi (ePTO) energy, unmet load, exported spare solar
    grid_cost = float(np.sum(sim["grid"] * elec))
    semi_kwh = float(sim["backup"].sum()) / epto
    semi_cost = float(np.sum(sim["backup"] / epto * elec))
    unmet_hours = float(np.sum(np.where(kw > 0, sim["unmet"] / np.where(kw > 0, kw, 1), 0)))
    # Unmet load is priced as if a backup supplied it the baseline way.
    if baseline == "diesel_tru":
        unmet_cost = float(np.sum(np.where(kw > 0, sim["unmet"] / np.where(kw > 0, kw, 1), 0) * gph * dyed))
    else:
        unmet_cost = float(np.sum(sim["unmet"] / epto * elec))
    export_kwh = float(np.sum(sim["curtailed"] * steps["export_ok"])) if cfg["EXPORT_SPARE_SOLAR"] else 0.0
    export_credit = float(np.sum(sim["curtailed"] * steps["export_ok"] * elec)) if cfg["EXPORT_SPARE_SOLAR"] else 0.0
    upgrade_energy = grid_cost + semi_cost + unmet_cost - export_credit

    route = np.array([site == "route" for site in steps["site"]])
    off = ~on                                    # reefer off: turnaround, empty return, parked
    is_return = np.array([p == "return" for p in steps["phase"]])
    baseline_cost = baseline_energy + baseline_maint
    upgrade_cost = upgrade_energy + electric_maint
    return {
        "saving": baseline_cost - upgrade_cost, "sim": sim, "steps": steps, "trip": trip,
        "on_hours": on_hours, "route_hours": float(dt[route & on].sum()),
        "return_hours": float(dt[is_return].sum()),
        "parked_hours": float(dt[off].sum()),
        "air_c": float(np.nansum(steps["ambient"] * dt * on) / max(1e-9, np.sum(dt * on * np.isfinite(steps["ambient"]))))
        if np.any(np.isfinite(steps["ambient"])) else float("nan"),
        "avg_kw": float(np.sum(kw * dt) / on_hours) if on_hours else 0.0,
        "load_kwh": float(sim["load"].sum()),
        "solar_kwh": float(sim["solar"].sum()),
        "solar_route_kwh": float(sim["solar"][route & on].sum()),
        "solar_parked_kwh": float(sim["solar"][off].sum()),
        "curtailed_kwh": float(sim["curtailed"].sum()) - export_kwh,
        "export_kwh": export_kwh,
        "grid_kwh": float(sim["grid"].sum()),
        "semi_kwh": semi_kwh, "unmet_kwh": float(sim["unmet"].sum()), "unmet_hours": unmet_hours,
        "baseline_gal": baseline_gal, "baseline_energy": baseline_energy,
        "baseline_maint": baseline_maint, "baseline_cost": baseline_cost,
        "grid_cost": grid_cost, "semi_cost": semi_cost, "unmet_cost": unmet_cost,
        "export_credit": export_credit, "electric_maint": electric_maint,
        "upgrade_cost": upgrade_cost, "start_soc": sim["start_soc"],
    }


# ======================= EV: ONE SHARED SEMI BATTERY =======================
# With SHARED_BATTERY = True (payback_ev.py) there is no separate reefer battery:
# the reefer (through the ePTO) and the truck's motors share the Semi's pack, and
# the trailer's panels charge that pack. The pack recharges at the route's
# charging stops, near the receiver before the return, and at the depot.

def _shared_charging(steps, cfg):
    """Where the Semi charges: (charger kW per step, steps that top up fully)."""
    n = len(steps["dt"])
    charge_kw = np.zeros(n)
    topup = steps["topup"].copy()                       # last parked step at the depot
    kinds = ("charge", "charge_rest", "rest") if cfg.get("SEMI_CHARGE_AT_RESTS") else ("charge", "charge_rest")
    for i, (site, kind, phase) in enumerate(zip(steps["site"], steps["stop_kind"], steps["phase"])):
        if site == "route" and kind in kinds:
            charge_kw[i] = cfg["ROUTE_CHARGER_KW"]
        elif phase == "depot dwell" and cfg["ORIGIN_PLUGGED_IN"]:
            charge_kw[i] = cfg["DEPOT_CHARGER_KW"]
    if cfg.get("RECEIVER_CHARGING", True):
        # Charge up near the receiver before heading back (or before parking there).
        for phase in ("turnaround", "receiver dwell"):
            idx = [i for i, p in enumerate(steps["phase"]) if p == phase]
            if idx:
                topup[idx[-1]] = True
                break
    return charge_kw, topup


def _run_shared(steps, demand, solar, cfg, start_soc, charge_kw, topup):
    eff = math.sqrt(cfg["ROUND_TRIP_EFFICIENCY"])
    cap = cfg["SEMI_BATTERY_KWH"]
    floor = cap * (1 - cfg["SEMI_USABLE_FRACTION"])
    target = floor + (cap - floor) * cfg["SEMI_CHARGE_TARGET_FRACTION"]
    soc = start_soc
    n = len(demand)
    out = {k: np.zeros(n) for k in ("soc", "grid", "short", "curtailed")}
    dts = steps["dt"]
    for i in range(n):
        load, sun = demand[i], solar[i]
        direct = min(sun, load)
        surplus, deficit = sun - direct, load - direct
        stored = min(surplus * eff, max(0.0, cap - soc))
        soc += stored
        drawn = min(deficit, max(0.0, soc - floor) * eff)
        soc -= drawn / eff
        deficit -= drawn
        grid = 0.0
        charging = charge_kw[i] > 0 or topup[i]
        if charging:
            grid, deficit = deficit, 0.0                   # the charger covers the load
            headroom = max(0.0, target - soc)
            add = headroom if topup[i] else min(headroom, charge_kw[i] * dts[i] * eff)
            soc += add
            grid += add / eff
        out["soc"][i] = soc
        out["grid"][i] = grid
        out["short"][i] = deficit        # pack empty: the truck would need an extra charge
        out["curtailed"][i] = surplus - stored / eff
    return out, soc


def simulate_shared(steps, demand, solar, cfg, charge_kw, topup, start_soc=None):
    cap = cfg["SEMI_BATTERY_KWH"]
    floor = cap * (1 - cfg["SEMI_USABLE_FRACTION"])
    soc0 = floor + (cap - floor) * cfg["SEMI_CHARGE_TARGET_FRACTION"] if start_soc is None else start_soc
    for _ in range(60):
        out, soc_end = _run_shared(steps, demand, solar, cfg, soc0, charge_kw, topup)
        if abs(soc_end - soc0) < 0.05:
            break
        soc0 = soc_end
    out.update({"start_soc": soc0, "battery_kwh": cap, "min_soc": floor})
    return out


def cycle_costs_shared(trip, steps, prices, solar_scale, year, cfg, start_soc=None):
    """EV with one shared pack. Compares the baseline and the upgrade on the same pack."""
    baseline = cfg.get("BASELINE", "diesel_tru")
    if baseline not in ("diesel_tru", "electric_tru"):
        raise ValueError('BASELINE must be "diesel_tru" or "electric_tru".')
    on = steps["reefer_on"]
    dt = steps["dt"]
    kw = np.where(on, reefer_kw(steps["ambient"], steps["month"], cfg), 0.0)
    traction = steps["miles"] * cfg["TESLA_SEMI_KWH_PER_MILE"]
    reefer = kw * dt / cfg["EPTO_EFFICIENCY"]
    parked = np.array([p == "parked" for p in steps["phase"]])
    sun_ok = ~parked | bool(cfg.get("TRACTOR_ATTACHED_WHILE_PARKED", True))
    solar = steps["solar"] * solar_scale * sun_ok
    charge_kw, topup = _shared_charging(steps, cfg)
    up_start, base_start = start_soc if start_soc else (None, None)
    up = simulate_shared(steps, traction + reefer, solar, cfg, charge_kw, topup, up_start)
    up["solar"] = solar
    base_reefer = reefer if baseline == "electric_tru" else np.zeros_like(reefer)
    base = simulate_shared(steps, traction + base_reefer, np.zeros_like(solar), cfg,
                           charge_kw, topup, base_start)

    d_esc = (1 + cfg["DIESEL_ESCALATION"]) ** (year - 1)
    e_esc = (1 + cfg["ELECTRICITY_ESCALATION"]) ** (year - 1)
    depot = cfg["DEPOT_PRICE_PER_KWH"]
    elec = np.array([(depot if (site == "origin" and depot is not None) else elec_price_for_state(prices, st))
                     + cfg.get("CHARGING_ADDER_PER_KWH", 0.0)
                     for site, st in zip(steps["site"], steps["state"])]) * e_esc
    dyed = np.array([max(0.0, diesel_price_for_state(prices, st) - cfg["REEFER_FUEL_TAX_DISCOUNT"])
                     for st in steps["state"]]) * d_esc
    on_hours = float(dt[on].sum())
    diesel_maint = cfg["DIESEL_TRU_MAINT_PER_HOUR"] * on_hours
    electric_maint = diesel_maint * cfg["ELECTRIC_MAINT_FRACTION"]

    base_elec = float(np.sum((base["grid"] + base["short"]) * elec))
    up_elec = float(np.sum((up["grid"] + up["short"]) * elec))
    export_kwh = float(np.sum(up["curtailed"] * steps["export_ok"])) if cfg["EXPORT_SPARE_SOLAR"] else 0.0
    export_credit = float(np.sum(up["curtailed"] * steps["export_ok"] * elec)) if cfg["EXPORT_SPARE_SOLAR"] else 0.0
    if baseline == "diesel_tru":
        gph = np.where(on, diesel_gph(kw, cfg), 0.0)
        baseline_gal = float(np.sum(gph * dt))
        baseline_cost = base_elec + float(np.sum(gph * dt * dyed)) + diesel_maint
        baseline_maint = diesel_maint
    else:
        baseline_gal = 0.0
        baseline_cost = base_elec + electric_maint
        baseline_maint = electric_maint
    upgrade_cost = up_elec - export_credit + electric_maint

    route = np.array([site == "route" for site in steps["site"]])
    off = ~on
    is_return = np.array([p == "return" for p in steps["phase"]])
    per_mile = cfg["TESLA_SEMI_KWH_PER_MILE"]
    return {
        "saving": baseline_cost - upgrade_cost, "sim": up, "steps": steps, "trip": trip,
        "on_hours": on_hours, "route_hours": float(dt[route & on].sum()),
        "return_hours": float(dt[is_return].sum()), "parked_hours": float(dt[off].sum()),
        "air_c": float(np.nansum(steps["ambient"] * dt * on) / max(1e-9, np.sum(dt * on * np.isfinite(steps["ambient"]))))
        if np.any(np.isfinite(steps["ambient"])) else float("nan"),
        "avg_kw": float(np.sum(kw * dt) / on_hours) if on_hours else 0.0,
        "load_kwh": float(np.sum(kw * dt)),
        "solar_kwh": float(solar.sum()),
        "solar_route_kwh": float(solar[route & on].sum()),
        "solar_parked_kwh": float(solar[off].sum()),
        "curtailed_kwh": float(up["curtailed"].sum()) - export_kwh, "export_kwh": export_kwh,
        "grid_kwh": float(up["grid"].sum()), "semi_kwh": float(reefer.sum()),
        "unmet_kwh": float(up["short"].sum()),
        "unmet_hours": float(dt[up["short"] > 1e-9].sum()),
        "base_short_kwh": float(base["short"].sum()), "base_grid_kwh": float(base["grid"].sum()),
        "traction_kwh": float(traction.sum()),
        "reefer_miles": float(reefer.sum()) / per_mile,
        "solar_miles": float(solar.sum() - up["curtailed"].sum()) / per_mile,
        "baseline_gal": baseline_gal, "baseline_energy": baseline_cost - baseline_maint,
        "baseline_maint": baseline_maint, "baseline_cost": baseline_cost,
        "upgrade_energy": up_elec - export_credit, "electric_maint": electric_maint,
        "upgrade_cost": upgrade_cost, "start_soc": (up["start_soc"], base["start_soc"]),
    }


# ======================= YEARS, CASH FLOW =======================
def shared_pack(cfg, mode):
    return mode == "ev" and bool(cfg.get("SHARED_BATTERY", False))


def upfront_cost(cfg, solar_kw, mode="diesel_truck"):
    diesel_baseline = cfg.get("BASELINE", "diesel_tru") == "diesel_tru"
    battery = 0.0 if shared_pack(cfg, mode) else cfg["BATTERY_KWH"] * cfg["BATTERY_COST_PER_KWH"]
    return (solar_kw * 1000 * cfg["SOLAR_COST_PER_W"] + battery
            + (cfg["ELECTRIC_TRU_PREMIUM"] if diesel_baseline else 0) + cfg["INSTALLATION_COST"]
            - cfg["INCENTIVES"] - (cfg["DIESEL_TRU_RESALE"] if diesel_baseline else 0))


def evaluate(cfg, mode, prices, trips, cycles, weights, solar_kw):
    """Annual savings for every year, year-1 details, cash-flow table and payback."""
    savings, year1, starts = [], None, [None] * len(trips)
    for year in range(1, cfg["YEARS"] + 1):
        scale = cfg["SOLAR_ANNUAL_ADJUSTMENT"] * (1 - cfg["SOLAR_DEGRADATION"]) ** (year - 1)
        if shared_pack(cfg, mode):
            details = [cycle_costs_shared(t, c, prices, scale, year, cfg, s)
                       for t, c, s in zip(trips, cycles, starts)]
        else:
            details = [cycle_costs(t, c, prices, scale, year, cfg, mode, s)
                       for t, c, s in zip(trips, cycles, starts)]
        starts = [d["start_soc"] for d in details]          # warm start for next year
        if year1 is None:
            year1 = details
        savings.append(float(sum(w * d["saving"] for w, d in zip(weights, details))))
    capital = upfront_cost(cfg, solar_kw, mode)
    extra = {}
    if (not shared_pack(cfg, mode) and cfg["BATTERY_REPLACEMENT_YEAR"]
            and cfg["BATTERY_REPLACEMENT_YEAR"] <= cfg["YEARS"]):
        extra[cfg["BATTERY_REPLACEMENT_YEAR"]] = (cfg["BATTERY_KWH"] * cfg["BATTERY_COST_PER_KWH"]
                                                  * cfg["BATTERY_REPLACEMENT_FRACTION"])
    rows, simple_pb, disc_pb, npv = payback_table(capital, savings, cfg["DISCOUNT_RATE"], extra)
    return {"capital": capital, "savings": savings, "year1": year1, "rows": rows,
            "simple": simple_pb, "discounted": disc_pb, "npv": npv}


def payback_table(capital, annual_savings, discount_rate, extra_costs):
    rows = []
    cumulative = discounted = -capital
    rows.append({"year": 0, "savings": 0.0, "costs": capital, "net": -capital,
                 "cumulative": cumulative, "discounted_cumulative": discounted})
    for year, saving in enumerate(annual_savings, start=1):
        cost = extra_costs.get(year, 0.0)
        net = saving - cost
        cumulative += net
        discounted += net / (1 + discount_rate) ** year
        rows.append({"year": year, "savings": saving, "costs": cost, "net": net,
                     "cumulative": cumulative, "discounted_cumulative": discounted})
    return rows, _crossing(rows, "cumulative"), _crossing(rows, "discounted_cumulative"), discounted


def _crossing(rows, key):
    """First year (fractional) at which rows[key] reaches zero; None if never."""
    for previous, row in zip(rows, rows[1:]):
        if previous[key] < 0 <= row[key]:
            step = row[key] - previous[key]
            return previous["year"] + (-previous[key] / step if step else 0)
    return None


def irr(capital, annual_net):
    def npv(rate):
        return -capital + sum(v / (1 + rate) ** (y + 1) for y, v in enumerate(annual_net))
    low, high = -0.99, 1.0
    if npv(low) * npv(high) > 0:
        return None
    for _ in range(100):
        mid = (low + high) / 2
        if npv(low) * npv(mid) <= 0:
            high = mid
        else:
            low = mid
    return (low + high) / 2


def fmt_years(value):
    return "never (within the analysis period)" if value is None else f"{value:.1f} years"


def average(details, key, weights):
    values = [d[key] for d in details]
    if not values:
        return 0.0
    if sum(weights) == 0:
        return float(np.mean(values))
    return float(np.average(values, weights=weights))


def write_rows(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


# ======================= REPORT =======================
def RETURN_TEXT(trip):
    """When the return leaves, relative to arriving at the receiver."""
    ret = trip["return"]
    arrive = trip["departure_utc"] + timedelta(hours=trip["trip_hours"])
    return f"{(ret['departure_utc'] - arrive).total_seconds() / 3600:.0f} h after arriving"


def solar_size(cfg):
    if cfg.get("SOLAR_KW") is not None:
        return cfg["SOLAR_KW"]
    try:
        import solar_route_simple
        return solar_route_simple.SYSTEM_SIZE_KW
    except Exception:
        return 7.04


def check_settings(cfg):
    if cfg["TRIPS_PER_YEAR"] <= 0 or cfg["BATTERY_KWH"] <= 0 or cfg["REEFER_AVG_KW"] <= 0:
        raise ValueError("TRIPS_PER_YEAR, BATTERY_KWH and REEFER_AVG_KW must be positive.")
    if len(cfg["REEFER_MONTHLY_FACTOR"]) != 12:
        raise ValueError("REEFER_MONTHLY_FACTOR needs 12 numbers, January to December.")
    if cfg["PARKED_AT"] not in ("origin", "destination"):
        raise ValueError('PARKED_AT must be "origin" or "destination".')


def run_model(cfg, mode, title, output_prefix):
    """Load everything, run the model, print the report, save the table and chart."""
    check_settings(cfg)
    prices = load_prices(cfg["EIA_API_KEY"])
    trips, endpoints, trip_note = load_trips(cfg)
    weights = trips_per_file(trips, cfg)
    cycles = [build_cycle(t, endpoints, cycle_hours_for(t, w, cfg), cfg) for t, w in zip(trips, weights)]
    kw_solar = solar_size(cfg)
    result = evaluate(cfg, mode, prices, trips, cycles, weights, kw_solar)
    y1 = result["year1"]
    a = lambda key: average(y1, key, weights)
    has_temp = any(np.any(np.isfinite(t["ambient"])) for t in trips)

    print(f"\n{title}")
    print(f"Prices: {prices['source']}")
    print(f"Trips: {trip_note}")
    print(f"Route: {trips[0]['total_miles']:,.0f} miles, {trips[0]['start_state']} to "
          f"{trips[0]['end_state']}, {sum(weights):g} trips/year")
    if not cfg["USE_TEMPERATURE"]:
        print("Reefer load: fixed by month (USE_TEMPERATURE = False).")
    elif has_temp:
        print(f"Reefer load: from typical outside temperature, setpoint {cfg['SETPOINT_C']} C")
    else:
        print("Reefer load: no temperatures in the trip files (rerun main.py with "
              "USE_TEMPERATURE = True); using the fixed monthly load instead.")
    if endpoints is None:
        print("WARNING: endpoints_hourly.csv not found - no solar is counted at the depot, the "
              "receiver or while parked. Rerun main.py with MONTHLY_RUNS = True.")
    return_mode = cfg.get("RETURN_TRIP", "none") if "return" in trips[0] else "none"
    if return_mode == "loaded":
        print(f"Round trip: refrigerated load both ways (return {a('return_hours'):.1f} h, "
              f"leaving {RETURN_TEXT(trips[0])}); TRIPS_PER_YEAR counts round trips")
    elif return_mode == "empty":
        print(f"Round trip: return runs empty with the reefer off ({a('return_hours'):.1f} h, "
              f"leaving {RETURN_TEXT(trips[0])}); the panels keep charging the battery")
    else:
        print("One way only: the trailer counts as parked from unloading until the next trip "
              "(set RETURN_TRIP to model the trip back)")
    print(f"Reefer runs {a('on_hours'):.1f} h per cycle ({a('route_hours'):.1f} h on the road, "
          f"{a('on_hours') - a('route_hours'):.1f} h at docks) = "
          f"{sum(w * d['on_hours'] for w, d in zip(weights, y1)):,.0f} h/year; "
          f"reefer off {a('parked_hours'):.0f} h per cycle")

    print("\nBy month (year 1, per trip cycle):")
    print(f"  {'Month':<5} {'Trips':>5} {'Air C':>6} {'Reefer kW':>9} {'Reefer kWh':>10} "
          f"{'Solar kWh':>9} {'(reefer off)':>12} {'Bought kWh':>10} {'Lowest':>7} {'Unmet h':>7} {'Saving $':>9}")
    for d, w in zip(y1, weights):
        lowest = usable_percent(d["sim"], d["sim"]["soc"].min())
        bought = d["grid_kwh"] if shared_pack(cfg, mode) else d["grid_kwh"] + d["semi_kwh"]
        print(f"  {MONTH_NAMES[d['trip']['month'] - 1]:<5} {w:>5.1f} {d['air_c']:>6.1f} {d['avg_kw']:>9.2f} "
              f"{d['load_kwh']:>10.1f} {d['solar_kwh']:>9.1f} {d['solar_parked_kwh']:>12.1f} "
              f"{bought:>10.1f} {lowest:>6.0f}% {d['unmet_hours']:>7.1f} {d['saving']:>9.2f}")
    if shared_pack(cfg, mode):
        print("  (Reefer kWh = reefer energy; Bought = all charging for truck + reefer; Lowest = lowest "
              "usable charge of the Semi pack, 0% = empty; Unmet h = hours the pack is empty.)")
    else:
        print("  (Lowest = lowest usable battery charge in the cycle; 0% = empty. "
              "Bought = grid" + (" + Semi ePTO" if mode == "ev" else "") + ".)")

    if shared_pack(cfg, mode):
        per_mile = cfg["TESLA_SEMI_KWH_PER_MILE"]
        print(f"\nAverage trip cycle (year 1) - one shared {cfg['SEMI_BATTERY_KWH']:g} kWh Semi pack:")
        print(f"  Driving energy            {a('traction_kwh'):8.0f} kWh")
        print(f"  Reefer energy (via ePTO)  {a('semi_kwh'):8.1f} kWh  = {a('reefer_miles'):.0f} miles of range "
              f"(average {a('avg_kw'):.2f} kW while on)")
        print(f"  Solar into the pack       {a('solar_kwh') - a('curtailed_kwh') - a('export_kwh'):8.1f} kWh  = "
              f"{a('solar_miles'):.0f} miles of range  (generated {a('solar_kwh'):.1f}, "
              f"wasted with pack full {max(0.0, a('curtailed_kwh')):.1f})")
        print(f"  Charging bought, upgrade  {a('grid_kwh'):8.0f} kWh  (baseline {a('base_grid_kwh'):.0f} kWh)")
        if cfg.get("BASELINE", "diesel_tru") == "diesel_tru":
            print(f"  Diesel no longer burned   {a('baseline_gal'):8.1f} gal")
        print(f"  Baseline cost (energy + maint)  ${a('baseline_cost'):9,.2f}")
        print(f"  Upgrade cost  (energy + maint)  ${a('upgrade_cost'):9,.2f}")
        print(f"  Net saving per trip cycle       ${a('saving'):9,.2f}")
        range_miles = (cfg["SEMI_BATTERY_KWH"] * cfg["SEMI_USABLE_FRACTION"]
                       * cfg["SEMI_CHARGE_TARGET_FRACTION"] / per_mile)
        short = [d for d in y1 if d["unmet_kwh"] > 0.01 or d["base_short_kwh"] > 0.01]
        if short:
            months = ", ".join(f"{MONTH_NAMES[d['trip']['month'] - 1]} {d['unmet_kwh']:.0f} kWh" for d in short)
            print(f"\n  WARNING: the Semi pack runs empty between chargers ({months} per cycle with the "
                  "upgrade). The truck would need extra charging stops. Between chargers the pack "
                  f"holds about {range_miles:.0f} miles of driving with nothing else running, but "
                  "main.py allows up to CHARGE_MAX_MILES between charging stops. Set CHARGE_MAX_MILES "
                  f"to about {int(range_miles * 0.9 / 10) * 10} (and CHARGE_MIN_MILES lower) in main.py "
                  "and rerun it. The missing energy is priced as if bought.")
            if any(d["base_short_kwh"] > 0.01 for d in y1):
                print("  (This also happens in the baseline, so it comes from the charging-stop spacing, "
                      "not from the reefer alone.)")
    else:
        print("\nAverage trip cycle (year 1):")
        print(f"  Reefer energy             {a('load_kwh'):8.1f} kWh  (average {a('avg_kw'):.2f} kW while on)")
        print(f"  Solar generated           {a('solar_kwh'):8.1f} kWh  ({a('solar_route_kwh'):.1f} on the route, "
              f"{a('solar_parked_kwh'):.1f} with the reefer off)")
        print(f"  Solar wasted (battery full) {a('curtailed_kwh'):6.1f} kWh"
              + (f"; exported to depot {a('export_kwh'):.1f} kWh" if cfg["EXPORT_SPARE_SOLAR"] else ""))
        print(f"  Bought from the grid      {a('grid_kwh'):8.1f} kWh")
        if mode == "ev":
            semi = a("semi_kwh")
            print(f"  Drawn from Semi (ePTO)    {semi:8.1f} kWh  = "
                  f"{semi / cfg['TESLA_SEMI_KWH_PER_MILE']:.0f} miles of Semi range")
        if cfg.get("BASELINE", "diesel_tru") == "diesel_tru":
            print(f"  Diesel no longer burned   {a('baseline_gal'):8.1f} gal")
        print(f"  Baseline cost (energy + maint)  ${a('baseline_cost'):9,.2f}")
        print(f"  Upgrade cost  (energy + maint)  ${a('upgrade_cost'):9,.2f}")
        print(f"  Net saving per trip cycle       ${a('saving'):9,.2f}")
        short = [d for d in y1 if d["unmet_kwh"] > 0.01]
        if short:
            months = ", ".join(f"{MONTH_NAMES[d['trip']['month'] - 1]} {d['unmet_hours']:.1f} h" for d in short)
            print(f"\n  WARNING: the battery runs empty with nothing to plug into ({months} per trip). "
                  "The reefer would lose power unless there is shore power, a bigger battery or a "
                  "backup. Those hours are priced as the baseline.")

    capital, savings, rows = result["capital"], result["savings"], result["rows"]
    if shared_pack(cfg, mode):
        print(f"\nUpfront cost: ${capital:,.0f}  ({kw_solar:.2f} kW solar; reefer runs off the Semi's own pack)")
    else:
        print(f"\nUpfront cost: ${capital:,.0f}  ({kw_solar:.2f} kW solar, {cfg['BATTERY_KWH']} kWh battery)")
    print(f"Year-1 saving: ${savings[0]:,.0f}")
    print(f"Simple payback:      {fmt_years(result['simple'])}")
    print(f"Discounted payback:  {fmt_years(result['discounted'])}  (at {cfg['DISCOUNT_RATE']:.0%})")
    print(f"NPV over {cfg['YEARS']} years: ${result['npv']:,.0f}")
    rate = irr(capital, [r["net"] for r in rows[1:]])
    print(f"IRR: {'n/a' if rate is None else f'{rate:.1%}'}")

    if cfg.get("BASELINE", "diesel_tru") == "diesel_tru":
        print("\nDiesel price sensitivity (US average $/gal -> simple payback):")
        for us_price in list(cfg["DIESEL_SENSITIVITY"]) + [prices["diesel"]["US"]]:
            other = evaluate(cfg, mode, scale_diesel(prices, us_price), trips, cycles, weights, kw_solar)
            label = "  (current)" if us_price == prices["diesel"]["US"] else ""
            print(f"  ${us_price:5.2f}: {fmt_years(other['simple'])}{label}")
    if cfg.get("ELECTRICITY_SENSITIVITY"):
        print("\nElectricity price sensitivity (x industrial price -> simple payback):")
        for factor in list(cfg["ELECTRICITY_SENSITIVITY"]) + [1.0]:
            other = evaluate(cfg, mode, scale_elec(prices, factor), trips, cycles, weights, kw_solar)
            label = "  (current)" if factor == 1.0 else ""
            print(f"  x{factor:4.2f}: {fmt_years(other['simple'])}{label}")

    folder = os.path.dirname(os.path.abspath(cfg["__file__"]))
    table_path = os.path.join(folder, f"{output_prefix}_cashflow.csv")
    write_rows(table_path, rows)
    print("Saved:", table_path)
    plot_payback(best_and_worst(y1), rows, result["simple"],
                 f"{title}: payback {fmt_years(result['simple'])}",
                 os.path.join(folder, f"{output_prefix}.png"), shared=shared_pack(cfg, mode))
    return result


# ======================= FIGURE =======================
BLUE, ORANGE = "#2a78d6", "#eb6834"
INK, MUTED, GRID, IDLE = "#1f1f1e", "#6b6a64", "#e4e3dd", "#f3f2ee"


def best_and_worst(details):
    """The cycles with the most and least solar (e.g. June and December)."""
    if len(details) == 1:
        return [details[0]]
    ordered = sorted(details, key=lambda d: d["solar_kwh"])
    return [ordered[-1], ordered[0]]


def plot_payback(soc_details, rows, simple_pb, title, output_file, shared=False):
    """Left: battery charge over one trip cycle, with solar power underneath on the
    same time axis (so night-time drops line up with zero solar).
    Right: cumulative cash flow."""
    import matplotlib.pyplot as plt

    fig = plt.figure(figsize=(15, 7), constrained_layout=True)
    grid = fig.add_gridspec(2, 2, height_ratios=[3, 1], width_ratios=[1.15, 1])
    ax_soc = fig.add_subplot(grid[0, 0])
    ax_sun = fig.add_subplot(grid[1, 0], sharex=ax_soc)
    ax_cash = fig.add_subplot(grid[:, 1])

    steps = soc_details[0]["steps"]
    starts, dts = steps["start_h"], steps["dt"]
    for ax in (ax_soc, ax_sun):
        for i, (site, parked, on) in enumerate(zip(steps["site"], steps["route_parked"],
                                                   steps["reefer_on"])):
            if site != "route" or parked:                # stopped somewhere
                ax.axvspan(starts[i], starts[i] + dts[i], color=GRID if on else IDLE, lw=0, zorder=0)
    return_steps = [i for i, p in enumerate(steps["phase"]) if p == "return"]
    if return_steps:
        x = starts[return_steps[0]]
        for ax in (ax_soc, ax_sun):
            ax.axvline(x, color=MUTED, linewidth=1, linestyle="--")
        ax_soc.annotate("return trip leaves", (x, 103), xytext=(4, 0), textcoords="offset points",
                        fontsize=9, color=MUTED, va="center")
    for detail, color in zip(soc_details, (BLUE, ORANGE)):
        sim, st = detail["sim"], detail["steps"]
        hours = np.concatenate([[0.0], st["start_h"] + st["dt"]])
        soc_pct = usable_percent(sim, np.concatenate([[sim["start_soc"]], sim["soc"]]))
        label = f"{MONTH_NAMES[st['month'] - 1]} ({detail['solar_kwh']:.0f} kWh solar per cycle)"
        ax_soc.plot(hours, soc_pct, color=color, linewidth=2, label=label)
        ax_sun.step(st["start_h"], sim["solar"] / st["dt"], where="post", color=color, linewidth=1.4)
    ax_soc.set_title("Battery over one trip cycle  (dark band = stopped, reefer on; "
                     "light band = stopped, reefer off)", color=INK, fontsize=11)
    ax_soc.set_ylabel("Usable battery charge (%; 0 = empty)", color=MUTED)
    ax_soc.set_ylim(0, 105)
    ax_soc.set_xlim(0, hours[-1])
    ax_soc.legend(loc="lower right", frameon=True, facecolor="white", edgecolor=GRID)
    plt.setp(ax_soc.get_xticklabels(), visible=False)
    ax_sun.set_ylabel("Solar kW", color=MUTED)
    ax_sun.set_ylim(bottom=0)
    ax_sun.set_xlabel("Hours from the start of loading at the depot" + (
        " (the Semi pack drains while driving and refills at charging stops)" if shared else
        " (battery falls fastest at night, when solar is zero)"), color=MUTED)

    years = [r["year"] for r in rows]
    ax_cash.axhline(0, color=MUTED, linewidth=1)
    ax_cash.plot(years, [r["cumulative"] for r in rows], color=BLUE, linewidth=2,
                 marker="o", markersize=5, label="Cumulative cash flow")
    ax_cash.plot(years, [r["discounted_cumulative"] for r in rows], color=ORANGE,
                 linewidth=2, marker="o", markersize=5, label="Discounted cumulative")
    if simple_pb is not None:
        ax_cash.scatter([simple_pb], [0], s=80, color=INK, zorder=5)
        ax_cash.annotate(f"Payback {simple_pb:.1f} yr", (simple_pb, 0),
                         textcoords="offset points", xytext=(10, -18), color=INK, fontsize=10)
    ax_cash.set_title("Cumulative cash flow", color=INK)
    ax_cash.set_xlabel("Year", color=MUTED)
    ax_cash.set_ylabel("US dollars", color=MUTED)
    ax_cash.yaxis.set_major_formatter(plt.FuncFormatter(lambda v, _: f"${v:,.0f}"))
    ax_cash.legend(loc="upper left", frameon=False)

    for ax in (ax_soc, ax_sun, ax_cash):
        ax.grid(True, color=GRID, linewidth=0.8)
        ax.set_axisbelow(True)
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)
        for side in ("left", "bottom"):
            ax.spines[side].set_color(GRID)
        ax.tick_params(colors=MUTED)
    fig.suptitle(title, fontsize=13, fontweight="bold", color=INK)
    fig.savefig(output_file, dpi=160)
    print("Saved:", output_file)
    return fig
