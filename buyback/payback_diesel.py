"""Payback period: replace a DIESEL reefer engine with solar panels + a battery.

Version 1 of 2: a DIESEL tractor pulling the refrigerated trailer.
(payback_ev.py is the same idea for an electric tractor and industrial
electricity prices.)

HOW TO RUN
  1. Run main.py for your route (MONTHLY_RUNS = True, USE_TEMPERATURE = True).
  2. Change the settings below (at minimum TRIPS_PER_YEAR).
  3. python payback_diesel.py

WHAT IT MODELS (details at the top of payback_common.py)
  Every trip is a cycle: loading at the depot -> the route -> unloading at the
  receiver -> parked until the next trip. The reefer runs in the first three
  and its power follows the outside temperature. The panels generate the
  whole time, including while parked, so the battery is refilled by the sun
  first and the grid only tops up the rest.
  Baseline: a diesel TRU engine does the same cooling on dyed (untaxed) diesel.
  Upgrade:  the engine is removed. If the battery runs empty with nothing to
            plug into, the reefer is unpowered; the script warns you and prices
            those hours as diesel.
"""
import payback_common as pc

# ============================ SETTINGS TO CHANGE ============================
TRIPS_PER_YEAR = 40                 # times the truck runs this route per year
TRIPS_BY_MONTH = None               # or 12 numbers Jan..Dec, e.g. [2,2,3,3,4,4,4,4,4,3,3,2]
YEARS = 12                          # analysis period
EIA_API_KEY = ""                    # optional: fetch the latest EIA prices (free key)

# Time off the route (reefer ON while dwelling, OFF while parked between trips)
ORIGIN_DWELL_HOURS = 4              # loading / pre-cooling at the depot before departure
ORIGIN_PLUGGED_IN = True            # depot has a plug for the trailer
DESTINATION_DWELL_HOURS = 3         # unloading / waiting at the receiver
DESTINATION_PLUGGED_IN = False
# Return trip (needs RETURN_TRIP = True in main.py). TRIPS_PER_YEAR then counts round trips.
RETURN_TRIP = "loaded"              # "loaded" = refrigerated backhaul, reefer on
                                    # "empty"  = drives back empty, reefer off (panels still charge)
                                    # "none"   = one way only (trailer counts as parked after unloading)
RETURN_LOADING_HOURS = 2            # loading / pre-cooling the backhaul at the receiver, reefer on
PARKED_AT = "origin"                # one way only: where the trailer waits, "origin" or "destination"
PARKED_PLUGGED_IN = True            # plugged in while parked (grid tops up only at the end,
                                    # so the sun gets the first chance to recharge the battery)
DEPOT_PLUG_KW = 10.0                # charging power of the depot / dock plug
EXPORT_SPARE_SOLAR = False          # True = spare solar while plugged in (battery full) is used
                                    # by the depot and credited at the depot electricity price
BASELINE_STANDBY_WHEN_PLUGGED = False  # True = the old diesel unit has electric standby and
                                       # runs on the plug at docks instead of diesel

# Reefer load from outside temperature (needs USE_TEMPERATURE = True in main.py)
USE_TEMPERATURE = True
SETPOINT_C = -18.0                    # 2 = chilled (produce, dairy); -20 = frozen
TRAILER_UA_W_PER_K = 80             # heat leak of a 53 ft trailer, W per degree (worn trailers: 100-120)
INTERNAL_GAINS_W = 300             # air leaks, defrost, product heat (multi-stop delivery: 800+)
FAN_KW = 0.6                        # evaporator + condenser fans
CARNOT_FRACTION = 0.30              # real cooling efficiency as a share of the ideal
EVAPORATOR_APPROACH_K = 8           # evaporator runs this much colder than the setpoint
CONDENSER_APPROACH_K = 12           # condenser runs this much hotter than outside
# Defaults fit a sealed long-haul chilled trailer: ~1.2 kW at 15 C, ~2.1 kW at 30 C,
# ~2.5 kW at 35 C (matches field averages of 2.25-2.3 kW and AEM's 2,400-mile run).
# For multi-stop delivery or an old trailer use UA 100-120, gains 800, fans 1.0, 0.25.

# Fallback load (no temperatures) and the diesel link
REEFER_AVG_KW = 2.6                 # average electric reefer draw (field data 2.3-2.9 kW)
REEFER_MONTHLY_FACTOR = [0.94, 0.95, 0.97, 1.00, 1.03, 1.05, 1.06, 1.05, 1.03, 1.00, 0.97, 0.95]
DIESEL_TRU_GAL_PER_HOUR = 0.75      # diesel TRU burn at REEFER_AVG_KW (NACFE average)
DIESEL_FIXED_SHARE = 0.8            # share of that burn that does not change with load (Carrier:
                                    # 1.9 L/h summer vs 1.7 L/h winter, so fuel varies little)
REEFER_FUEL_TAX_DISCOUNT = 0.599    # $/gal: dyed diesel has no 24.4c federal + ~35.5c state tax
DIESEL_TRU_MAINT_PER_HOUR = 1.50    # $ per engine hour
ELECTRIC_MAINT_FRACTION = 0.5       # electric reefer maintenance as a share of diesel

# Battery
BATTERY_KWH = 100
BATTERY_USABLE_FRACTION = 0.90
ROUND_TRIP_EFFICIENCY = 0.92
DEPARTURE_TARGET_FRACTION = 1.0     # plugs at the depot charge the battery to this before a trip

# Charging on the road (diesel truck: shore power at truck stops - rare)
PLUG_IN_WHEN_PARKED = False
ROUTE_PLUG_KW = 10.0
ROUTE_PLUG_ADDER_PER_KWH = 0.15     # shore-power markup over the industrial price
PLUG_IN_TARGET_FRACTION = 0.8
DEPOT_PRICE_PER_KWH = None          # None = EIA industrial price in the depot's state

# Trip files from main.py
USE_MONTHLY = True
MONTHLY_FOLDER = "monthly_solar"
RESULT_FILES = ["solar_trip_results.csv"]   # only used without the monthly folder
COORDINATES_FILE = "route_coordinates.csv"
CITIES_FILE = "us_cities.csv"
TRIP_FOLDER = None
SOLAR_ANNUAL_ADJUSTMENT = 1.0

# Upfront cost (replace with vendor quotes)
SOLAR_KW = None                     # None = SYSTEM_SIZE_KW from solar_route_simple.py
SOLAR_COST_PER_W = 2.50
BATTERY_COST_PER_KWH = 400
ELECTRIC_TRU_PREMIUM = 15000        # electric-drive reefer + inverter/charger vs a diesel unit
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
DIESEL_SENSITIVITY = [3.65, 4.50, 5.50]   # also report payback at these US-average $/gal
ELECTRICITY_SENSITIVITY = []
OUTPUT_PREFIX = "payback_diesel"
# ===========================================================================

if __name__ == "__main__":
    settings = {k: v for k, v in globals().items() if k.isupper()}
    settings["__file__"] = __file__
    try:
        pc.run_model(settings, "diesel_truck",
                     f"Reefer solar + {BATTERY_KWH} kWh battery on a diesel truck", OUTPUT_PREFIX)
        import matplotlib.pyplot as plt
        plt.show()
    except (ValueError, KeyError) as error:
        print("Could not finish:", error)
