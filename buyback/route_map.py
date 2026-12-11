"""Route, stop planning and map drawing for the solar truck trip.

This file does four jobs:
  1. Turns a city name or "latitude, longitude" into a location.
  2. Gets the exact truck route from openrouteservice.
  3. Plans the stops: charging stops every 400-500 miles in major towns,
     plus a rest period every 12 hours.
  4. Draws the route and stops on a map of the continental US.

It is called by main.py. Run main.py, not this file.
"""
import csv
import json
import math
import os
import warnings
from bisect import bisect_right

import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import numpy as np
import requests

# Use the operating system's certificates if truststore is installed. This fixes
# CERTIFICATE_VERIFY_FAILED errors on some networks. Harmless if it is missing.
try:
    import truststore
    truststore.inject_into_ssl()
except ImportError:
    pass

warnings.filterwarnings("ignore", message="Downloading")


# ----------------------- SETTINGS -----------------------
CITY_SEARCH_RADIUS_KM = 50   # how far from a rest stop to look for the nearest town
# Charging towns are chosen from the biggest group that has any town in the window:
# first 100,000+ people, then 50,000+, then anything in the cities CSV file.
POPULATION_TIERS_K = (100, 50, 0)

# Continental US view: [west, east, south, north] in degrees.
US_EXTENT = [-125.0, -66.5, 24.0, 50.0]

# The old api.openrouteservice.org address is deprecated; this is the new one.
API_BASE = "https://api.heigit.org"

# openrouteservice has a daily quota, so every answer (geocoding, reverse
# geocoding for stop names, and the route itself) is saved in CACHE_FILE and
# reused when the same question is asked again. Rerunning main.py for the same
# start and destination then makes no openrouteservice calls at all.
# Delete the file (or set USE_API_CACHE = False) to force fresh answers.
USE_API_CACHE = True
CACHE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ors_cache.json")
API_CALLS = {"geocoding": 0, "routing": 0, "from_cache": 0}
_cache = None


def _cache_key(kind, payload):
    return json.dumps([kind, payload], sort_keys=True)


def _cache_get(key):
    global _cache
    if not USE_API_CACHE:
        return None
    if _cache is None:
        try:
            with open(CACHE_FILE, encoding="utf-8") as file:
                _cache = json.load(file)
        except (FileNotFoundError, ValueError):
            _cache = {}
    if key in _cache:
        API_CALLS["from_cache"] += 1
        return _cache[key]
    return None


def _cache_put(key, value):
    global _cache
    if not USE_API_CACHE:
        return
    if _cache is None:
        _cache_get(key)  # loads the file
    _cache[key] = value
    try:
        with open(CACHE_FILE, "w", encoding="utf-8") as file:
            json.dump(_cache, file)
    except OSError as error:
        print("Could not save the API cache:", error)


def api_usage_text():
    return (f"openrouteservice calls this run: {API_CALLS['routing']} routing, "
            f"{API_CALLS['geocoding']} geocoding; {API_CALLS['from_cache']} answered from "
            f"{os.path.basename(CACHE_FILE)}")

# How each kind of stop is drawn (the energy graph uses these too).
STOP_STYLES = {
    "charge": {"marker": "^", "color": "#f0a020", "label": "Charging stop"},
    "rest": {"marker": "s", "color": "#d03030", "label": "Rest period"},
    "charge_rest": {"marker": "D", "color": "#8e44ad", "label": "Charging + rest"},
}
STOP_NAMES = {"charge": "Charging", "rest": "Rest", "charge_rest": "Charge + rest"}


# ==================== 1. LOCATIONS: COORDINATES OR CITY NAMES ====================
def short_label(label):
    return label.replace(", USA", "")


def pelias_get(path, params, api_key):
    """Call the openrouteservice geocoding service (search or reverse), with caching."""
    key = _cache_key("pelias/" + path, params)
    cached = _cache_get(key)
    if cached is not None:
        return cached
    url = f"{API_BASE}/pelias/v1/{path}"
    API_CALLS["geocoding"] += 1
    response = requests.get(url, params=params, headers={"Authorization": api_key}, timeout=30)
    if response.status_code in (401, 403):
        # Some setups want the key as a query parameter instead of a header.
        API_CALLS["geocoding"] += 1
        response = requests.get(url, params={**params, "api_key": api_key}, timeout=30)
    if response.status_code != 200:
        raise requests.HTTPError(f"Geocoding API error {response.status_code}. "
                                 "Check your key, the inputs, and your daily quota.")
    data = response.json()
    _cache_put(key, data)
    return data


def geocode_city(text, api_key):
    """City name -> ([longitude, latitude], label)."""
    data = pelias_get("search", {"text": text, "boundary.country": "US", "size": 1}, api_key)
    features = data.get("features", [])
    if not features:
        raise ValueError(f"Could not find '{text}'. Try adding the state, like 'Boise, ID'.")
    longitude, latitude = features[0]["geometry"]["coordinates"]
    return [longitude, latitude], short_label(features[0]["properties"]["label"])


def nearest_city(longitude, latitude, api_key):
    """Latitude/longitude -> nearest town, or 'Unknown' if nothing is found."""
    try:
        data = pelias_get("reverse", {"point.lon": longitude, "point.lat": latitude,
                                      "layers": "locality", "size": 1,
                                      "boundary.circle.radius": CITY_SEARCH_RADIUS_KM}, api_key)
        features = data.get("features", [])
        if features:
            return short_label(features[0]["properties"]["label"])
    except (requests.RequestException, KeyError, ValueError):
        pass
    return "Unknown"


def parse_coordinates(text):
    """'47.6, -122.3' -> (47.6, -122.3). Returns None if the text is not two numbers."""
    parts = [part.strip() for part in text.split(",")]
    if len(parts) != 2:
        return None
    try:
        return float(parts[0]), float(parts[1])
    except ValueError:
        return None


def get_location(name, api_key):
    """Ask for 'latitude, longitude' or a city name. Returns ([lon, lat], label)."""
    while True:
        text = input(f"Enter {name} as 'latitude, longitude' or a city name ").strip()
        if not text:
            continue
        try:
            coordinates = parse_coordinates(text)
            if coordinates is not None:
                latitude, longitude = coordinates
                if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
                    raise ValueError("Latitude must be -90 to 90; longitude must be -180 to 180.")
                label = nearest_city(longitude, latitude, api_key)
                if label == "Unknown":
                    label = f"{latitude:.4f}, {longitude:.4f}"
                point = [longitude, latitude]  # the routing API expects longitude first
            else:
                point, label = geocode_city(text, api_key)
            print(f"  Using: {label} ({point[1]:.4f}, {point[0]:.4f})")
            return point, label
        except ValueError as error:
            print(f"  {error} Please try again.")


# ==================== 2. ROUTE ====================
def distance_miles(point1, point2):
    """Haversine distance between two nearby road points."""
    lon1, lat1 = math.radians(point1[0]), math.radians(point1[1])
    lon2, lat2 = math.radians(point2[0]), math.radians(point2[1])
    a = math.sin((lat2 - lat1) / 2) ** 2
    a += math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 3958.7613 * 2 * math.asin(math.sqrt(min(1, max(0, a))))


def distance_miles_np(lat1, lon1, lats, lons):
    """Distance in miles from one point to many points (numpy arrays)."""
    phi1 = math.radians(lat1)
    phi2 = np.radians(lats)
    a = np.sin((phi2 - phi1) / 2) ** 2
    a += math.cos(phi1) * np.cos(phi2) * np.sin(np.radians(lons - lon1) / 2) ** 2
    return 3958.7613 * 2 * np.arcsin(np.sqrt(np.clip(a, 0, 1)))


def get_route(api_key, start_location, destination):
    """Return every point of the road geometry, plus the cumulative mile of each point."""
    url = f"{API_BASE}/openrouteservice/v2/directions/driving-hgv/geojson"
    body = {"coordinates": [start_location, destination], "instructions": False, "units": "m",
            "options": {"vehicle_type": "hgv", "avoid_features": ["ferries"]}}
    key = _cache_key("route", body)
    route = _cache_get(key)
    if route is None:
        API_CALLS["routing"] += 1
        response = requests.post(url, json=body, headers={"Authorization": api_key}, timeout=90)
        if response.status_code != 200:
            raise ValueError(f"Routing API error {response.status_code}. Check key, locations, and service limits.")
        feature = response.json()["features"][0]
        # Keep only what this program uses, so the cache file stays small.
        route = {"geometry": {"coordinates": feature["geometry"]["coordinates"]},
                 "properties": {"summary": {"distance": feature["properties"]["summary"]["distance"]}}}
        _cache_put(key, route)
    else:
        print("  Using the saved route (no routing API call).")
    road_points = route["geometry"]["coordinates"]

    road_miles = [0.0]
    for i in range(1, len(road_points)):
        road_miles.append(road_miles[-1] + distance_miles(road_points[i - 1], road_points[i]))
    if road_miles[-1] <= 0:
        raise ValueError("The routing API returned an empty route.")

    # Scale so the last point equals the length the API reports for the route.
    total_miles = route["properties"]["summary"]["distance"] / 1609.344
    correction = total_miles / road_miles[-1]
    road_miles = [m * correction for m in road_miles]
    return road_points, road_miles, total_miles


def point_at_mile(mile, road_points, road_miles):
    """Find the longitude/latitude that is `mile` miles along the road."""
    i = bisect_right(road_miles, mile) - 1
    i = max(0, min(i, len(road_points) - 2))
    length = road_miles[i + 1] - road_miles[i]
    fraction = 0 if length <= 0 else min(1, max(0, (mile - road_miles[i]) / length))
    a, b = road_points[i], road_points[i + 1]
    return a[0] + fraction * (b[0] - a[0]), a[1] + fraction * (b[1] - a[1])


# ==================== 3. STOP PLANNING ====================
def load_cities(path):
    """Read the towns used for charging stops from a CSV file.

    Required columns (any order, any capitalization): name, state, latitude,
    longitude, population_thousands. Extra columns are ignored and blank rows are
    skipped. Returns a list of (name, state, latitude, longitude, population_k).
    """
    required = ["name", "state", "latitude", "longitude", "population_thousands"]
    try:
        file = open(path, newline="", encoding="utf-8-sig")  # utf-8-sig also accepts Excel files
    except FileNotFoundError:
        raise ValueError(f"Cities file not found: {path}") from None
    with file:
        reader = csv.DictReader(file)
        if reader.fieldnames is None:
            raise ValueError(f"{path} is empty.")
        columns = {(name or "").strip().lower(): name for name in reader.fieldnames}
        missing = [name for name in required if name not in columns]
        if missing:
            raise ValueError(f"{path} is missing column(s): {', '.join(missing)}. "
                             f"It needs: {', '.join(required)}.")
        cities = []
        for row_number, row in enumerate(reader, start=2):  # row 1 is the header
            values = {name: (row.get(columns[name]) or "").strip() for name in required}
            if not any(values.values()):
                continue
            if not values["name"]:
                raise ValueError(f"{path}, row {row_number}: the name is blank.")
            try:
                latitude = float(values["latitude"])
                longitude = float(values["longitude"])
                population = float(values["population_thousands"])
            except ValueError:
                raise ValueError(f"{path}, row {row_number} ({values['name']}): latitude, "
                                 "longitude and population_thousands must be numbers.") from None
            if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
                raise ValueError(f"{path}, row {row_number} ({values['name']}): latitude must be "
                                 "-90 to 90 and longitude -180 to 180.")
            cities.append((values["name"], values["state"], latitude, longitude, population))
    if not cities:
        raise ValueError(f"{path} has no towns in it.")
    return cities


def find_candidate_towns(road_points, road_miles, max_detour_miles, cities):
    """Towns from the cities list that sit within max_detour_miles of the route.

    Each one is pinned to the nearest point on the route, and that point's
    route mile is what the charging plan uses.
    """
    lons = np.array([p[0] for p in road_points])
    lats = np.array([p[1] for p in road_points])
    miles = np.array(road_miles)
    margin = max_detour_miles / 40 + 0.2  # degrees; a cheap box filter before the exact check
    candidates = []
    for name, state, lat, lon, population in cities:
        if not (lats.min() - margin <= lat <= lats.max() + margin
                and lons.min() - margin <= lon <= lons.max() + margin):
            continue
        distances = distance_miles_np(lat, lon, lats, lons)
        i = int(np.argmin(distances))
        if distances[i] <= max_detour_miles:
            candidates.append({"city": f"{name}, {state}", "pop": population,
                               "mile": float(miles[i]), "lon": float(lons[i]),
                               "lat": float(lats[i]), "detour": float(distances[i])})
    return sorted(candidates, key=lambda c: c["mile"])


def plan_charging(candidates, total_miles, min_miles, max_miles, charge_hours):
    """Pick a charging town every min_miles-max_miles. Biggest town in the window wins."""
    relaxed_min = min_miles * 0.75   # used only if the strict window has no town at all
    stops = []
    last_mile = 0.0
    while total_miles - last_mile > max_miles:
        chosen = None
        for window_start in (min_miles, relaxed_min):
            for min_population in POPULATION_TIERS_K:
                pool = [c for c in candidates
                        if last_mile + window_start <= c["mile"] <= last_mile + max_miles
                        and c["pop"] >= min_population]
                if pool:
                    chosen = max(pool, key=lambda c: c["pop"])
                    break
            if chosen:
                if window_start != min_miles:
                    print(f"  Note: no town {min_miles:.0f}-{max_miles:.0f} miles after the last charge; "
                          f"using {chosen['city']}, {chosen['mile'] - last_mile:.0f} miles after it.")
                break
        if chosen is None:
            mile = last_mile + (min_miles + max_miles) / 2
            print(f"  No town in the cities file near mile {mile:.0f}; "
                  "placing a charging stop there anyway.")
            stop = {"kind": "charge", "mile": mile, "hours": charge_hours, "city": None}
        else:
            stop = {"kind": "charge", "mile": chosen["mile"], "hours": charge_hours,
                    "city": chosen["city"], "lat": chosen["lat"], "lon": chosen["lon"]}
        stops.append(stop)
        last_mile = stop["mile"]
    return stops


def add_rest_periods(charging_stops, total_miles, speed_mph, charge_hours,
                     rest_every_hours, rest_hours):
    """Walk down the route and add a rest every `rest_every_hours` hours.

    The 12-hour clock starts at departure and restarts after each rest. Charging
    stops count toward it. If a rest comes due while the truck is at a charging
    stop, the two are combined into one longer stop (charging during the rest).
    """
    stops = []
    mile = 0.0
    clock = 0.0                      # hours since the last rest ended
    queue = sorted(charging_stops, key=lambda s: s["mile"])
    next_index = 0
    while True:
        next_charge = queue[next_index]["mile"] if next_index < len(queue) else None
        rest_mile = mile + (rest_every_hours - clock) * speed_mph
        if next_charge is not None and next_charge <= rest_mile:
            clock += (next_charge - mile) / speed_mph
            mile = next_charge
            stop = dict(queue[next_index])
            next_index += 1
            if clock + charge_hours >= rest_every_hours:
                stop["kind"] = "charge_rest"
                stop["hours"] = max(rest_hours, charge_hours)
                clock = 0.0
            else:
                clock += charge_hours
            stops.append(stop)
        elif rest_mile < total_miles - 1e-6:
            mile = rest_mile
            stops.append({"kind": "rest", "mile": rest_mile, "hours": rest_hours, "city": None})
            clock = 0.0
        else:
            break
    return stops


def plan_stops(road_points, road_miles, total_miles, api_key, *, cities, speed_mph,
               charge_min_miles, charge_max_miles, charge_hours,
               rest_every_hours, rest_hours, max_detour_miles):
    """Return the full ordered stop list, each with a number, position and town.

    `cities` is the list returned by load_cities().
    """
    candidates = find_candidate_towns(road_points, road_miles, max_detour_miles, cities)
    charging = plan_charging(candidates, total_miles, charge_min_miles,
                             charge_max_miles, charge_hours)
    stops = add_rest_periods(charging, total_miles, speed_mph, charge_hours,
                             rest_every_hours, rest_hours)
    for number, stop in enumerate(stops, start=1):
        stop["number"] = number
        if "lon" not in stop:
            stop["lon"], stop["lat"] = point_at_mile(stop["mile"], road_points, road_miles)
        if not stop.get("city"):
            stop["city"] = nearest_city(stop["lon"], stop["lat"], api_key)
    return stops


# ==================== 4. MAP ====================
def draw_map(road_points, stops, total_miles, output_file, start_label, end_label):
    """Draw the route and stops. Returns the figure (main.py shows it)."""
    route_lons = np.array([p[0] for p in road_points])
    route_lats = np.array([p[1] for p in road_points])

    try:
        import cartopy.crs as ccrs
        import cartopy.feature as cfeature
        import cartopy.io.shapereader as shpreader
        # Download the map files now, so a failure falls back instead of crashing later.
        for category, name in [("physical", "land"), ("physical", "ocean"),
                               ("physical", "lakes"), ("physical", "coastline"),
                               ("cultural", "admin_1_states_provinces_lakes"),
                               ("cultural", "admin_0_boundary_lines_land")]:
            shpreader.natural_earth(resolution="50m", category=category, name=name)
        have_cartopy = True
    except Exception as error:
        have_cartopy = False
        print("Could not set up cartopy map data:", error)
        print("Falling back to a plain latitude/longitude map.")

    if have_cartopy:
        # Lambert Conformal is the standard projection for a continental US map.
        projection = ccrs.LambertConformal(central_longitude=-96, central_latitude=39,
                                           standard_parallels=(33, 45))
        fig, ax = plt.subplots(figsize=(15, 9), subplot_kw={"projection": projection})
        ax.set_extent(US_EXTENT, crs=ccrs.PlateCarree())
        ax.add_feature(cfeature.OCEAN.with_scale("50m"), facecolor="#cfe3f1", zorder=0)
        ax.add_feature(cfeature.LAND.with_scale("50m"), facecolor="#f4f1ea", zorder=0)
        ax.add_feature(cfeature.LAKES.with_scale("50m"), facecolor="#cfe3f1",
                       edgecolor="#8aa9bf", linewidth=0.4, zorder=1)
        ax.add_feature(cfeature.STATES.with_scale("50m"), edgecolor="#9a9a9a",
                       facecolor="none", linewidth=0.6, zorder=2)
        ax.add_feature(cfeature.BORDERS.with_scale("50m"), edgecolor="#555555",
                       linewidth=1.0, zorder=2)
        ax.add_feature(cfeature.COASTLINE.with_scale("50m"), edgecolor="#555555",
                       linewidth=0.8, zorder=2)

        def project(lons, lats):
            points = projection.transform_points(ccrs.Geodetic(), np.atleast_1d(lons),
                                                 np.atleast_1d(lats))
            return points[:, 0], points[:, 1]
    else:
        fig, ax = plt.subplots(figsize=(15, 9))
        ax.set_xlim(US_EXTENT[0], US_EXTENT[1])
        ax.set_ylim(US_EXTENT[2], US_EXTENT[3])
        ax.set_aspect(1 / math.cos(math.radians(38)))  # keep east-west distances realistic
        ax.set_facecolor("#f4f1ea")
        ax.grid(True, alpha=0.3)
        ax.set_xlabel("Longitude")
        ax.set_ylabel("Latitude")

        def project(lons, lats):
            return np.atleast_1d(lons), np.atleast_1d(lats)

    label_style = dict(fontsize=9, fontweight="bold", zorder=10,
                       path_effects=[pe.withStroke(linewidth=3, foreground="white")])

    # The exact road geometry, with a white outline so it stands out on the map.
    route_x, route_y = project(route_lons, route_lats)
    ax.plot(route_x, route_y, color="white", linewidth=5.5, solid_capstyle="round", zorder=4)
    ax.plot(route_x, route_y, color="#1f5fbf", linewidth=2.8, solid_capstyle="round",
            zorder=5, label=f"Truck route ({total_miles:,.0f} mi)")

    # Start and end.
    sx, sy = project(route_lons[0], route_lats[0])
    ex, ey = project(route_lons[-1], route_lats[-1])
    ax.scatter(sx, sy, s=140, c="#2e9e44", edgecolors="black", linewidths=1.2,
               zorder=8, label="Start")
    ax.scatter(ex, ey, s=260, c="black", marker="*", edgecolors="white", linewidths=0.8,
               zorder=8, label="Destination")
    ax.annotate(start_label, (sx[0], sy[0]), textcoords="offset points", xytext=(8, -14), **label_style)
    ax.annotate(end_label, (ex[0], ey[0]), textcoords="offset points", xytext=(8, -14), **label_style)

    # Stops: numbered and labeled with the town, one marker style per kind.
    for kind, style in STOP_STYLES.items():
        group = [s for s in stops if s["kind"] == kind]
        if not group:
            continue
        gx, gy = project([s["lon"] for s in group], [s["lat"] for s in group])
        ax.scatter(gx, gy, s=130, c=style["color"], marker=style["marker"], edgecolors="black",
                   linewidths=1.0, zorder=9, label=style["label"])
        for s, x, y in zip(group, gx, gy):
            text = str(s["number"]) if s["city"] == "Unknown" else f"{s['number']}: {s['city']}"
            ax.annotate(text, (x, y), textcoords="offset points", xytext=(7, 7),
                        **dict(label_style, fontsize=8))

    charging_count = sum(s["kind"] in ("charge", "charge_rest") for s in stops)
    rest_count = sum(s["kind"] in ("rest", "charge_rest") for s in stops)
    ax.set_title(f"{start_label} to {end_label}: {total_miles:,.0f} miles, "
                 f"{charging_count} charging stops, {rest_count} rest periods",
                 fontsize=14, fontweight="bold")
    ax.legend(loc="lower left", fontsize=10, framealpha=0.95)
    fig.savefig(output_file, dpi=200, bbox_inches="tight")
    print("Saved:", output_file)
    return fig


if __name__ == "__main__":
    print("This file is a helper module. Run main.py instead.")
