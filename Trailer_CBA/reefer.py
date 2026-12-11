"""Electric reefer (refrigerated trailer) power, from the outside temperature.

Used by solar_route_simple.py. All temperatures are in degrees C; power is in kW.

    Heat entering the trailer (W):  Q = UA * (T_out - T_set) + Q_gains
    Evaporator temperature (K):     T_evap = T_set - 8 + 273.15
    Condenser temperature (K):      T_cond = T_out + 12 + 273.15
    Cooling efficiency (COP):       COP = 0.30 * T_evap / max(T_cond - T_evap, 5)
    Cooling (Q > 0):                P = P_fans + Q / COP / 1000
    Heating (Q < 0), electric heat: P = P_fans + |Q| / 1000
"""
import math

# ----------------------- SETTINGS TO CHANGE -----------------------
SETPOINT_C = 2               # box temperature: 2 for chilled, -20 for frozen
UA_W_PER_C = 80              # heat leak through the trailer walls (W per degree C)
Q_GAINS_W = 300              # air leaks, defrost, product heat (W)
P_FANS_KW = 0.6              # evaporator and condenser fans
COP_FACTOR = 0.30            # realism factor on the Carnot efficiency
EVAP_BELOW_SETPOINT_C = 8    # evaporator coil runs this much colder than the box
COND_ABOVE_OUTSIDE_C = 12    # condenser coil runs this much hotter than outside
MIN_LIFT_K = 5               # keeps COP from blowing up when inside and outside are close
EPTO_EFFICIENCY = 0.95       # the reefer draws power / this from the truck battery
NO_TEMPERATURE_KW = 2.6      # used only if temperature data is switched off


def reefer_kw(outside_c, setpoint_c=None):
    """Electrical power the reefer unit uses at this outside temperature."""
    if setpoint_c is None:
        setpoint_c = SETPOINT_C
    heat_w = UA_W_PER_C * (outside_c - setpoint_c) + Q_GAINS_W
    if heat_w < 0:
        return P_FANS_KW + abs(heat_w) / 1000          # electric heating, COP = 1
    evaporator_k = setpoint_c - EVAP_BELOW_SETPOINT_C + 273.15
    condenser_k = outside_c + COND_ABOVE_OUTSIDE_C + 273.15
    cop = COP_FACTOR * evaporator_k / max(condenser_k - evaporator_k, MIN_LIFT_K)
    return P_FANS_KW + heat_w / cop / 1000


def no_temperature_kw(month):
    """2.6 kW times a monthly factor: 0.94 in January up to 1.06 in July.

    Only January and July come from the method description; the months in
    between are a smooth curve through those two values.
    """
    return NO_TEMPERATURE_KW * (1.0 + 0.06 * math.cos(2 * math.pi * (month - 7) / 12))
