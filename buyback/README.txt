SOLAR-ASSISTED ELECTRIC TRUCK ROUTE MODEL

Files
- main.py: run this file; prompts for start and destination.
- route_map.py: route lookup (cached), stop planning, and route-map plotting.
- temperature.py: typical temperatures along the route (Open-Meteo, cached).
- solar_route_simple.py: PVWatts solar model and energy plots.
- us_cities.csv: city list used to place route stops.

New truck-energy model
- main.py uses TESLA_SEMI_KWH_PER_MILE = 1.7 as the user-provided energy-use assumption.
- The new cumulative truck-energy graph shows traction energy consumed against elapsed time and route distance.
- Energy increases while driving and stays flat during parked periods.
- The graph is saved as cumulative_truck_energy_consumption.png.

Monthly solar runs (MONTHLY_RUNS = True in main.py)
- After the main trip, the same route and stops are re-run for a departure on the
  same day in each of the 12 months, reusing the PVWatts data already downloaded
  (no extra API calls). Results go to monthly_solar/ and are used by the payback scripts.

Return trip (RETURN_TRIP = True in main.py)
- The trip back uses the same road in reverse, with its own charging stops and
  rest periods. It leaves RETURN_GAP_HOURS (default 13: about 3 h unloading plus
  the driver's 10 hours off duty) after arriving.
- No extra routing, PVWatts or Open-Meteo calls: the return reuses the outbound
  road, solar and temperature data. Only names of new rest-stop towns are looked up.
- Saved as monthly_solar/return_trip_results_MM.csv and return_route_coordinates.csv.

Temperatures (USE_TEMPERATURE = True in main.py; code in temperature.py)
- For every solar sampling site, main.py downloads daily high/low air temperature
  for the last 5 full years from the Open-Meteo Historical Weather API
  (https://archive-api.open-meteo.com/v1/archive, ERA5 data, no key needed) and
  averages each calendar day across the years. Each 5-minute step of every trip
  gets an "ambient_c" column; the payback scripts use it for the reefer load.
- The free Open-Meteo API is for NON-COMMERCIAL use only (limits 10,000 calls/day,
  5,000/hour, 600/minute; long requests count as several calls). Commercial use
  needs an Open-Meteo subscription.
- Results are cached in temperature_cache.json, so the same route costs no calls
  the second time. The first run for a new route makes one request per 5 sites,
  15 seconds apart.

API quota (openrouteservice)
- route_map.py saves every geocoding, stop-name and route answer in ors_cache.json
  beside the code. Rerunning the same start and destination makes no
  openrouteservice calls. Each run prints how many calls it made.
- Delete ors_cache.json (or set USE_API_CACHE = False in route_map.py) to force fresh answers.

Graphs saved beside main.py after a successful run
- truck_route_map.png
- cumulative_solar_energy.png
- cumulative_truck_energy_consumption.png

Setup
1. Install dependencies: python -m pip install requests matplotlib numpy cartopy
   (Cartopy is optional; route_map.py falls back to a basic map if unavailable.)
2. Add your OpenRouteService key and PVWatts key near the top of main.py,
   or set ORS_API_KEY and PVWATTS_API_KEY as environment variables.
3. Run: python main.py

Important modeling note
The 1.7 kWh/mile value is treated as a constant traction-energy rate supplied
for this analysis. The model does not currently account for grade, payload,
weather, speed changes, regenerative braking, battery charging efficiency,
or auxiliary loads. Parked periods are modeled as zero traction consumption;
auxiliary loads while parked are not included in this truck-energy graph.
