"""Payback period: reefer solar + battery on an ELECTRIC long-haul truck.

Version 2 of 2: an electric tractor (Tesla Semi assumed) pulling the
refrigerated trailer, with electricity priced at EIA INDUSTRIAL rates for the
state where it is used.

HOW TO RUN
  1. Run main.py for your route (MONTHLY_RUNS = True, USE_TEMPERATURE = True).
  2. Change the settings below (at minimum TRIPS_PER_YEAR).
  3. python payback_ev.py

WHAT IT MODELS (details at the top of payback_common.py)
  Every trip is a cycle: loading at the depot -> the route -> unloading ->
  parked until the next trip. The reefer's power follows the outside
  temperature; the panels generate the whole time, including while parked.
  Baseline (BASELINE):
    "diesel_tru"   - the trailer still has a diesel TRU engine (common today
                     even behind an electric tractor).
    "electric_tru" - the reefer is already electric and runs off the Semi's
                     battery through its ePTO outlet (or the dock plug).
  Upgrade (SHARED_BATTERY = True, the default): the reefer becomes electric and
  runs off the Semi's own 822 kWh pack through the ePTO; the trailer's solar
  panels charge that same pack. Every step the pack supplies the motors
  (1.7 kWh/mile) and the reefer, and is recharged at the route's charging stops,
  near the receiver and at the depot. The upgrade only buys the panels (and the
  electric reefer unit if the baseline is diesel) - no extra battery.
  With SHARED_BATTERY = False the older model is used instead: a separate
  100 kWh reefer battery, with the Semi as backup.

Industrial rates are energy-only averages; truck charging usually also pays
demand charges or a network markup - use CHARGING_ADDER_PER_KWH for those.
"""
import payback_common as pc

# ============================ SETTINGS TO CHANGE ============================
TRIPS_PER_YEAR = 40
TRIPS_BY_MONTH = None               # or 12 numbers Jan..Dec
YEARS = 12
EIA_API_KEY = ""
BASELINE = "diesel_tru"             # "diesel_tru" or "electric_tru"

# Time off the route (reefer ON while dwelling, OFF while parked between trips)
ORIGIN_DWELL_HOURS = 4
ORIGIN_PLUGGED_IN = True
DESTINATION_DWELL_HOURS = 3
DESTINATION_PLUGGED_IN = False      # the Semi's ePTO covers the reefer there instead
# Return trip (needs RETURN_TRIP = True in main.py). TRIPS_PER_YEAR then counts round trips.
RETURN_TRIP = "loaded"              # "loaded" = refrigerated backhaul, reefer on
                                    # "empty"  = drives back empty, reefer off (panels still charge)
                                    # "none"   = one way only (trailer counts as parked after unloading)
RETURN_LOADING_HOURS = 2            # loading / pre-cooling the backhaul at the receiver, reefer on
PARKED_AT = "origin"                # one way only: "origin" or "destination"
PARKED_PLUGGED_IN = True
DEPOT_PLUG_KW = 10.0
EXPORT_SPARE_SOLAR = False
BASELINE_STANDBY_WHEN_PLUGGED = False

# Reefer load from outside temperature
USE_TEMPERATURE = True
SETPOINT_C = 2.0                    # 2 = chilled; -20 = frozen
TRAILER_UA_W_PER_K = 80
INTERNAL_GAINS_W = 300              # multi-stop delivery: 800+
FAN_KW = 0.6
CARNOT_FRACTION = 0.30
EVAPORATOR_APPROACH_K = 8
CONDENSER_APPROACH_K = 12

# Fallback load and the diesel link
REEFER_AVG_KW = 2.6
REEFER_MONTHLY_FACTOR = [0.94, 0.95, 0.97, 1.00, 1.03, 1.05, 1.06, 1.05, 1.03, 1.00, 0.97, 0.95]
DIESEL_TRU_GAL_PER_HOUR = 0.75      # used when BASELINE = "diesel_tru"
DIESEL_FIXED_SHARE = 0.8            # see payback_diesel.py
REEFER_FUEL_TAX_DISCOUNT = 0.599
DIESEL_TRU_MAINT_PER_HOUR = 1.50
ELECTRIC_MAINT_FRACTION = 0.5

# Shared Semi battery: the reefer runs off the truck's own pack (through the
# ePTO) and the trailer's panels charge that pack. No separate reefer battery.
SHARED_BATTERY = True
SEMI_BATTERY_KWH = 922              # the Semi's pack, shared by the motors and the reefer
SEMI_USABLE_FRACTION = 1         # reserve kept unused at the bottom
SEMI_CHARGE_TARGET_FRACTION = 1   # chargers fill the usable range to this (fast charging slows near full)
ROUTE_CHARGER_KW = 750              # Megacharger power at the route's charging stops
DEPOT_CHARGER_KW = 120              # depot charger power during loading
SEMI_CHARGE_AT_RESTS = False        # True = also charge during the 10-hour rests
RECEIVER_CHARGING = True            # charge up near the receiver before the trip back
TRACTOR_ATTACHED_WHILE_PARKED = True  # trailer panels can charge the Semi while parked at the depot

# Separate reefer battery (only used if SHARED_BATTERY = False)
BATTERY_KWH = 100
BATTERY_USABLE_FRACTION = 0.90
ROUND_TRIP_EFFICIENCY = 0.92
DEPARTURE_TARGET_FRACTION = 1.0

# Electric tractor and charging
TESLA_SEMI_KWH_PER_MILE = 1.7       # same as main.py; shows reefer energy as Semi range
EPTO_AVAILABLE = True               # the reefer can draw from the Semi while hooked up
EPTO_EFFICIENCY = 0.95
PLUG_IN_WHEN_PARKED = False         # True = also charge the reefer battery at route stops
ROUTE_PLUG_KW = 20.0
PLUG_IN_TARGET_FRACTION = 0.8
CHARGING_ADDER_PER_KWH = 0.0        # demand charges / network markup on top of industrial price
DEPOT_PRICE_PER_KWH = None          # None = industrial price in the depot's state

# Trip files from main.py
USE_MONTHLY = True
MONTHLY_FOLDER = "monthly_solar"
RESULT_FILES = ["solar_trip_results.csv"]
COORDINATES_FILE = "route_coordinates.csv"
CITIES_FILE = "us_cities.csv"
TRIP_FOLDER = None
SOLAR_ANNUAL_ADJUSTMENT = 1.0

# Upfront cost (replace with vendor quotes)
SOLAR_KW = None
SOLAR_COST_PER_W = 2.50
BATTERY_COST_PER_KWH = 400
ELECTRIC_TRU_PREMIUM = 15000        # only counted when BASELINE = "diesel_tru"
INSTALLATION_COST = 5000
INCENTIVES = 0
DIESEL_TRU_RESALE = 0

# Finance
DISCOUNT_RATE = 0.08
DIESEL_ESCALATION = 0.02
ELECTRICITY_ESCALATION = 0.02
SOLAR_DEGRADATION = 0.005
BATTERY_REPLACEMENT_YEAR = 10
BATTERY_REPLACEMENT_FRACTION = 0.6
DIESEL_SENSITIVITY = [3.65, 4.50, 5.50]
ELECTRICITY_SENSITIVITY = [0.75, 1.5, 2.0]
OUTPUT_PREFIX = "payback_ev"
# ===========================================================================

if __name__ == "__main__":
    settings = {k: v for k, v in globals().items() if k.isupper()}
    settings["__file__"] = __file__
    try:
        title = (f"Reefer solar on an electric truck, shared {(SEMI_BATTERY_KWH-100):g} kWh Semi pack "
                 f"(baseline {BASELINE})" if SHARED_BATTERY else
                 f"Reefer solar + {BATTERY_KWH} kWh battery on an electric truck (baseline {BASELINE})")
        pc.run_model(settings, "ev", title, OUTPUT_PREFIX)
        import matplotlib.pyplot as plt
        plt.show()
    except (ValueError, KeyError) as error:
        print("Could not finish:", error)
