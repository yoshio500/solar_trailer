REEFER SOLAR + BATTERY PAYBACK MODELS

What is paid back
  The trailer's diesel refrigeration engine (TRU) is replaced by an electric
  reefer that runs on roof solar plus a 100 kWh battery. The scripts compare
  the cost of the diesel engine (fuel + maintenance) with the electricity the
  upgrade still has to buy (+ electric maintenance), and work out the payback.

Files (all in the same folder as main.py)
  payback_common.py  - shared engine: prices, reefer load, battery simulation,
                       cash flow, report and chart
  payback_diesel.py  - version 1: diesel tractor
  payback_ev.py      - version 2: electric tractor (Tesla Semi). By default the reefer
                       runs off the Semi's own 822 kWh pack (SHARED_BATTERY = True) and
                       the trailer's panels charge that pack; electricity at EIA
                       industrial rates. No separate reefer battery.
  temperature.py     - used by main.py to get typical temperatures (Open-Meteo)

How to run
  1. python main.py   (keep MONTHLY_RUNS = True and USE_TEMPERATURE = True)
     -> writes monthly_solar/ : one trip per month with temperatures, plus hourly
        solar and temperature at the depot and the receiver
  2. Edit the settings at the top of payback_diesel.py or payback_ev.py
     (at minimum TRIPS_PER_YEAR, ORIGIN/DESTINATION_DWELL_HOURS, SETPOINT_C).
  3. python payback_diesel.py    or    python payback_ev.py

Outputs (beside the scripts)
  payback_*.png          battery charge over one full trip cycle for the sunniest and
                         darkest month, solar power underneath, and cumulative cash flow
  payback_*_cashflow.csv year-by-year table

One trip cycle (repeats TRIPS_PER_YEAR times)
  1. depot dwell     loading / pre-cooling, reefer ON, plugged in if ORIGIN_PLUGGED_IN
  2. the route       reefer ON, solar from main.py, with its charging stops and rests
  3. receiver dwell  unloading, reefer ON, plugged in if DESTINATION_PLUGGED_IN
  With a return trip (RETURN_TRIP = "loaded" or "empty"; needs RETURN_TRIP = True in main.py):
  4. turnaround      the driver's 10 hours off at the receiver, reefer OFF
  5. return loading  loading the backhaul, reefer ON (loaded return only)
  6. return route    the same road in reverse with its own stops and rests;
                     reefer ON if loaded, OFF if empty
  7. parked          at the depot until the next trip, reefer OFF
  One way only (RETURN_TRIP = "none"): after unloading the trailer counts as
  parked at PARKED_AT until the next trip.
  With a return trip, TRIPS_PER_YEAR counts round trips.
  The panels generate in all four. Spare solar charges the battery, including
  while parked, so the sun refills the battery first. If PARKED_PLUGGED_IN, the
  grid only tops up what the sun has not put back, right before the next trip.
  Spare solar once the battery is full is wasted unless EXPORT_SPARE_SOLAR = True
  (the depot uses it and it is credited at the depot electricity price).
  The battery's charge carries over from one cycle to the next.

EV version: one shared Semi battery (SHARED_BATTERY = True)
  Every 5-minute step the 822 kWh pack supplies the motors (1.7 kWh/mile) and the
  reefer, and the trailer's panels charge it. It recharges at the route's charging
  stops (ROUTE_CHARGER_KW), near the receiver before the trip back, and at the
  depot. The baseline is the same truck with either a diesel reefer
  (BASELINE = "diesel_tru") or an electric reefer and no panels ("electric_tru").
  The upfront cost is the panels (+ the electric reefer unit for a diesel
  baseline) - no battery to buy or replace. The printout shows how many miles of
  range the reefer uses and the sun gives back, and warns if the pack would run
  empty between chargers. Between chargers the pack holds about 413 miles of
  driving (822 kWh x 95% usable x 90% charge / 1.7 kWh/mile), so for EV runs set
  CHARGE_MAX_MILES in main.py to about 370 and CHARGE_MIN_MILES to about 280.

Reefer load from temperature
  main.py gets a typical daily high and low for every sampling site (Open-Meteo
  Historical Weather API: average of the last 5 years for each calendar day) and
  turns it into an hourly temperature. Reefer power each step =
      fans + (heat through the walls + internal gains) / cooling efficiency
  where the efficiency drops as the gap between outside and setpoint grows, and
  the unit heats when it is colder outside than the setpoint. The diesel TRU's
  fuel burn follows the same load. The defaults describe a sealed long-haul
  chilled trailer: about 1.2 kW at 15 C, 2.1 kW at 30 C and 2.5 kW at 35 C,
  in line with field averages of 2.25-2.3 kW and AEM's 2,400-mile Phoenix-Orlando
  run on a similar 100 kWh solar system. Multi-stop delivery or an old trailer
  draws more (use UA 100-120, gains 800, fans 1.0, efficiency 0.25). Calibrate
  with your own reefer data if you have it.

Price data
  Diesel: EIA weekly retail on-highway diesel by PADD region (built-in: week of
          2026-11-09), minus road taxes because reefer fuel is dyed diesel.
  Electricity: EIA Electric Power Monthly Table 5.6.A, industrial price by state
          (built-in: August 2026).
  Set EIA_API_KEY (free: https://www.eia.gov/opendata/register.php) to pull
  the latest values automatically.

Things to know
  - The upfront costs are placeholders. Replace them with vendor quotes.
  - Diesel prices in late 2026 are far above their long-run level; check the
    sensitivity table the script prints.
  - A month with "Unmet h" above zero means the battery ran empty with nothing to
    plug into: the cargo would warm up. Add a plug, more battery or more panels.
  - API use: the payback scripts make no API calls. main.py caches routing answers
    in ors_cache.json and temperatures in temperature_cache.json, so rerunning the
    same route uses no routing or Open-Meteo quota (PVWatts is still called).
