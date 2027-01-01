"""Read-only horizon and explanation for the energy centre."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from .checks import numeric, validate_day
from .setup_checks import source_id


def prices_for_preview(hass):
    """Reuse the price inputs of the simulation without enabling a pricing mode."""

    def state(entity):
        s = hass.states.get(entity)
        return (
            s
            if s
            and not s.attributes.get("restored")
            and s.state not in ("unknown", "unavailable")
            else None
        )

    flag = state("input_boolean.omni_tools_config_confirmed")
    confirmed = bool(flag and flag.state == "on")
    source = "sensor.omnibattery_inkoopprijs" if confirmed else source_id(hass, "price")
    adjustment = state("input_number.omni_allin_opslag")
    extra = 0 if confirmed else numeric(adjustment.state if adjustment else None)
    price = state(source)
    data = price.attributes if price else {}
    if (
        data.get("unit_of_measurement") not in ("EUR/kWh", "€/kWh")
        or data.get("price_in_cents") is True
        or (
            not confirmed
            and (
                source != "sensor.omnibattery_nl_uurprijs_incl_btw"
                or extra is None
                or not 0 < extra <= 1
            )
        )
    ):
        data = {}
    return confirmed, data, extra


def complete_tomorrow(hass, tomorrow):
    _, data, _ = prices_for_preview(hass)
    return validate_day(
        data.get("raw_tomorrow"), tomorrow, ZoneInfo(hass.config.time_zone)
    )["complete"]


def forecast_info(controller, timeline):
    """Report only the solar energy actually present in a contiguous local day."""
    from ..solar_forecast import _state_kwh, get_configured_solar_forecast_sensor

    hass = controller.hass
    zone = ZoneInfo(hass.config.time_zone)
    day = date.fromisoformat(timeline["local_date"]) + timedelta(days=1)
    start = datetime.combine(day, datetime.min.time(), tzinfo=zone)
    stop = (start + timedelta(days=1)).timestamp()
    cursor = start.timestamp()
    sources = timeline.get("sources") or {}
    source = sources.get("solar_forecast")
    sensor = None
    for kind in ("remaining", "today"):
        key = get_configured_solar_forecast_sensor(controller, kind)
        s = hass.states.get(key) if key else None
        if s and _state_kwh(s) is not None and not s.attributes.get("restored"):
            sensor = key
            break
    active = source not in (None, "unavailable", "none", "zero_fallback")
    total = 0.0 if active else None
    stale = timeline.get("stale") or not timeline.get("timeline_available")
    for row in () if stale else timeline.get("extended_projection") or ():
        t, u = (datetime.fromisoformat(row[k]) for k in ("start", "end"))
        if (
            t.tzinfo is None
            or u.tzinfo is None
            or t.timestamp() != cursor
            or u.timestamp() != cursor + 900
            or u.timestamp() > stop
        ):
            break
        kwh = numeric(row.get("solar_kwh"))
        total = (
            total + kwh if total is not None and kwh is not None and kwh >= 0 else None
        )
        cursor = u.timestamp()
    if stale:
        message = "De tijdlijn is verouderd of niet beschikbaar."
    elif sources.get("operation_plan") in ("manual_mode", "realtime_runtime_only"):
        message = "Deze regelmodus publiceert geen vooruitplanning."
    elif cursor == stop:
        message = "De prognose loopt tot het einde van morgen."
    elif not complete_tomorrow(hass, day):
        message = "De inkoopprijzen van morgen zijn nog niet compleet. Zonder langer plan stopt de basisprognose om 12.00 uur."
    else:
        message = "De prijzen zijn compleet. De tijdlijn bevat nog geen aaneengesloten prognose tot middernacht."
    return {
        "until": datetime.fromtimestamp(cursor, zone).isoformat()
        if cursor > start.timestamp()
        else None,
        "message": message,
        "solar_sensor": sensor,
        "solar_tomorrow_kwh": round(total, 3)
        if total is not None and cursor == stop
        else None,
    }
