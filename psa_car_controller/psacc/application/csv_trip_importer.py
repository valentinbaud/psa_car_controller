import csv
import io
import json
import logging
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

import pytz
import requests

from psa_car_controller import __version__
from psa_car_controller.psacc.model.car import Car, Cars
from psa_car_controller.psacc.repository.db import Database
from psa_car_controller.psacc.repository.trips import Trips

logger = logging.getLogger(__name__)

TIME_OVERLAP_MARGIN_SEC = 15 * 60  # 15 minutes tolerance for matching trips
MILEAGE_MATCH_KM = 2.0
MILEAGE_TIME_MARGIN_SEC = 90 * 60
GEO_USER_AGENT = f"psa_car_controller/{__version__} (+https://github.com/valentinbaud/psa_car_controller)"


def _parse_float(value: Optional[str]) -> float:
    if value is None:
        return 0.0
    cleaned = value.strip().replace("\u00a0", "").replace(" ", "").replace(",", ".")
    if not cleaned or cleaned == "-":
        return 0.0
    try:
        return float(cleaned)
    except ValueError:
        return 0.0


def _parse_date(date_str: str) -> datetime:
    cleaned = date_str.strip()
    for fmt in ("%d/%m/%y", "%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(cleaned, fmt)
        except ValueError:
            continue
    raise ValueError(f"Unsupported date format: {date_str!r}")


def _parse_time_parts(time_str: str):
    parts = time_str.strip().split(":")
    if len(parts) < 2:
        raise ValueError(f"Unsupported time format: {time_str!r}")
    return int(parts[0]), int(parts[1])


def _normalize_header(name: str) -> str:
    return name.strip().lstrip("\ufeff").lower()


def _find_col(header_map: Dict[str, int], candidates: List[str]) -> Optional[int]:
    for cand in candidates:
        for col_name, idx in header_map.items():
            if cand in col_name:
                return idx
    return None


def _resolve_columns(raw_headers: List[str]) -> Dict[str, Optional[int]]:
    header_map = {_normalize_header(h): i for i, h in enumerate(raw_headers) if h.strip()}
    cols = {
        "date": _find_col(header_map, ["date"]),
        "start": _find_col(header_map, ["heure de départ", "heure de depart", "start time", "departure"]),
        "end": _find_col(header_map, ["heure d'arrivée", "heure d'arrivee", "end time", "arrival"]),
        "duration": _find_col(header_map, ["durée", "duree", "duration"]),
        "start_addr": _find_col(header_map, ["adresse de départ", "adresse de depart", "start address"]),
        "end_addr": _find_col(header_map, ["adresse d'arrivée", "adresse d'arrivee", "end address"]),
        "distance": _find_col(header_map, ["distance"]),
        "mileage": _find_col(header_map, ["kilométrage", "kilometrage", "mileage", "odometer"]),
        "fuel": _find_col(header_map, ["consommation moyenne", "average consumption", "consumption"]),
    }
    if any(cols[k] is None for k in ("date", "start", "distance", "mileage")):
        raise ValueError(
            "CSV header not recognized. Expected MyPeugeot export columns "
            "(date, heure de départ, distance, Kilométrage au compteur)."
        )
    return cols


def _cell(row: List[str], idx: Optional[int]) -> str:
    if idx is None or idx >= len(row):
        return ""
    return row[idx].strip()


def _compute_end_and_duration(base_date: datetime, start_local: datetime, end_text: str, dur_text: str):
    if end_text:
        eh, em = _parse_time_parts(end_text)
        end_local = base_date.replace(hour=eh, minute=em, tzinfo=start_local.tzinfo)
        if end_local < start_local:
            end_local += timedelta(days=1)
    elif dur_text:
        dh, dm = _parse_time_parts(dur_text)
        end_local = start_local + timedelta(hours=dh, minutes=dm)
    else:
        end_local = start_local

    duration_hours = (end_local - start_local).total_seconds() / 3600.0
    if duration_hours <= 0 and dur_text:
        dh, dm = _parse_time_parts(dur_text)
        duration_hours = dh + dm / 60.0
        end_local = start_local + timedelta(hours=duration_hours)
    return end_local, duration_hours


def _parse_csv_row(row_num: int, row: List[str], cols: Dict[str, Optional[int]], local_tz) -> dict:
    base_date = _parse_date(row[cols["date"]])
    sh, sm = _parse_time_parts(row[cols["start"]])
    start_local = base_date.replace(hour=sh, minute=sm, tzinfo=local_tz)
    end_local, duration_hours = _compute_end_and_duration(
        base_date, start_local, _cell(row, cols["end"]), _cell(row, cols["duration"])
    )

    return {
        "row_num": row_num,
        "start_at": start_local.astimezone(pytz.UTC),
        "end_at": end_local.astimezone(pytz.UTC),
        "distance": _parse_float(row[cols["distance"]]),
        "duration": duration_hours,
        "mileage": _parse_float(row[cols["mileage"]]),
        "consumption_fuel_km": _parse_float(_cell(row, cols["fuel"])),
        "start_address": _cell(row, cols["start_addr"]),
        "end_address": _cell(row, cols["end_addr"]),
    }


def parse_peugeot_csv(csv_text: str) -> List[dict]:
    """Parse a MyPeugeot CSV export (French or English headers, ';' or ',' delimiter)."""
    text = csv_text.lstrip("\ufeff")
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) < 2:
        return []

    delimiter = ";" if lines[0].count(";") >= lines[0].count(",") else ","
    reader = csv.reader(io.StringIO("\n".join(lines)), delimiter=delimiter)
    cols = _resolve_columns(next(reader))
    min_len = max(cols["date"], cols["start"], cols["distance"], cols["mileage"])
    local_tz = datetime.now().astimezone().tzinfo
    parsed_rows = []

    for row_num, row in enumerate(reader, start=2):
        if not row or len(row) <= min_len:
            continue
        try:
            parsed_rows.append(_parse_csv_row(row_num, row, cols, local_tz))
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning("Skipping invalid CSV row %s: %s", row_num, exc)
            parsed_rows.append({"row_num": row_num, "error": str(exc)})

    return parsed_rows


def _to_utc_ts(dt: datetime) -> float:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=pytz.UTC)
    return dt.timestamp()


def _trips_match(csv_row: dict, other_start: datetime, other_end: datetime,
                 other_mileage: Optional[float]) -> bool:
    s1, e1 = _to_utc_ts(csv_row["start_at"]), _to_utc_ts(csv_row["end_at"])
    s2, e2 = _to_utc_ts(other_start), _to_utc_ts(other_end)
    if s1 <= e2 + TIME_OVERLAP_MARGIN_SEC and s2 <= e1 + TIME_OVERLAP_MARGIN_SEC:
        return True
    if other_mileage is not None and abs(csv_row["mileage"] - other_mileage) <= MILEAGE_MATCH_KM:
        if abs(s1 - s2) <= MILEAGE_TIME_MARGIN_SEC:
            return True
    return False


def _reconcile_live_trip(car: Car, matched_live, fuel_km: float, existing_reconciliations: dict) -> bool:
    prev_rec = existing_reconciliations.get(matched_live.start_at)
    should_reconcile = (
        car.has_fuel()
        and fuel_km > 0
        and (
            matched_live.consumption_fuel_km == 0
            or abs(matched_live.consumption_fuel_km - fuel_km) > 0.2
        )
        and (prev_rec is None or abs(prev_rec[0] - fuel_km) > 0.01)
    )
    if not should_reconcile:
        return False
    reconciled_liters = round(fuel_km * matched_live.distance / 100.0, 2)
    Database.save_fuel_reconciliation(car.vin, matched_live.start_at, fuel_km, reconciled_liters)
    existing_reconciliations[matched_live.start_at] = (fuel_km, reconciled_liters)
    return True


def _build_sample(row: dict, fuel_km: float) -> dict:
    route = f"{row['start_address']} → {row['end_address']}" if row["start_address"] else ""
    return {
        "date": row["start_at"].astimezone().strftime("%d/%m/%Y %H:%M"),
        "distance": row["distance"],
        "mileage": row["mileage"],
        "fuel_km": fuel_km,
        "route": route,
    }


def _geocode_address(address: str, cache: Dict[str, Optional[Tuple[float, float]]]) -> Optional[Tuple[float, float]]:
    query = " ".join(address.split())
    if not query:
        return None
    if query in cache:
        return cache[query]

    coord = None
    try:
        resp = requests.get(
            "https://api-adresse.data.gouv.fr/search/",
            params={"q": query, "limit": 1},
            timeout=5,
        )
        if resp.ok:
            features = resp.json().get("features", [])
            if features:
                lon, lat = features[0]["geometry"]["coordinates"]
                coord = (float(lat), float(lon))
    except (requests.RequestException, KeyError, ValueError):
        pass

    if coord is None:
        try:
            resp = requests.get(
                "https://nominatim.openstreetmap.org/search",
                params={"q": query, "format": "json", "limit": 1},
                headers={"User-Agent": GEO_USER_AGENT},
                timeout=5,
            )
            if resp.ok and resp.json():
                item = resp.json()[0]
                coord = (float(item["lat"]), float(item["lon"]))
        except (requests.RequestException, KeyError, ValueError):
            pass

    cache[query] = coord
    return coord


def _resolve_route_json(start_addr: str, end_addr: str, caches: dict) -> Optional[str]:
    start_pt = _geocode_address(start_addr, caches["geo"])
    end_pt = _geocode_address(end_addr, caches["geo"])
    if not start_pt or not end_pt:
        return None

    route_key = (round(start_pt[0], 4), round(start_pt[1], 4), round(end_pt[0], 4), round(end_pt[1], 4))
    if route_key in caches["route"]:
        return caches["route"][route_key]

    positions = {"lat": [start_pt[0], end_pt[0]], "long": [start_pt[1], end_pt[1]]}
    try:
        url = (
            f"https://router.project-osrm.org/route/v1/driving/"
            f"{start_pt[1]},{start_pt[0]};{end_pt[1]},{end_pt[0]}"
        )
        resp = requests.get(url, params={"overview": "simplified", "geometries": "geojson"}, timeout=6)
        if resp.ok:
            routes = resp.json().get("routes", [])
            if routes:
                coords = routes[0]["geometry"]["coordinates"]
                positions = {"lat": [c[1] for c in coords], "long": [c[0] for c in coords]}
    except (requests.RequestException, KeyError, ValueError):
        pass

    result = json.dumps(positions)
    caches["route"][route_key] = result
    return result


def _save_or_backfill_imported(car: Car, row: dict, fuel_km: float, existing_imported: list, caches: dict) -> str:
    matched_imp = next(
        (imp for imp in existing_imported if _trips_match(row, imp["start_at"], imp["end_at"], imp["mileage"])),
        None
    )
    if matched_imp is not None:
        if not matched_imp["positions_json"]:
            pos_json = _resolve_route_json(row["start_address"], row["end_address"], caches)
            if pos_json:
                Database.update_imported_trip_positions(car.vin, matched_imp["start_at"], pos_json)
                return "reconciled"
        return "skipped"

    pos_json = _resolve_route_json(row["start_address"], row["end_address"], caches)
    inserted = Database.save_imported_trip(
        vin=car.vin,
        start_at=row["start_at"],
        end_at=row["end_at"],
        distance=row["distance"],
        duration=row["duration"],
        mileage=row["mileage"],
        consumption_fuel_km=fuel_km,
        consumption_fuel=round(fuel_km * row["distance"] / 100.0, 2),
        start_address=row["start_address"],
        end_address=row["end_address"],
        positions_json=pos_json,
    )
    if inserted:
        row["positions_json"] = pos_json
        existing_imported.append(row)
        return "imported"
    return "skipped"


def import_peugeot_csv(csv_text: str, car: Car) -> dict:
    """Import missing trips from a MyPeugeot CSV export and reconcile fuel data on existing trips."""
    rows = parse_peugeot_csv(csv_text)
    live_trips = Trips.get_trips(Cars([car]), include_imported=False).get(car.vin, [])
    existing_imported = list(Database.get_imported_trips(car.vin))
    existing_reconciliations = Database.get_fuel_reconciliations(car.vin)
    caches: Dict[str, dict] = {"geo": {}, "route": {}}
    stats = {"total_rows": len(rows), "imported": 0, "reconciled": 0, "skipped": 0, "ignored": 0}
    errors: List[str] = []
    imported_samples: List[dict] = []

    for row in rows:
        if "error" in row:
            errors.append(f"Row {row['row_num']}: {row['error']}")
            stats["ignored"] += 1
            continue
        if row["distance"] <= 0 or row["duration"] <= 0:
            stats["ignored"] += 1
            continue

        fuel_km = row["consumption_fuel_km"]
        if fuel_km < 0 or (car.max_fuel_consumption and fuel_km > car.max_fuel_consumption):
            fuel_km = 0.0

        matched_live = next(
            (live for live in live_trips if _trips_match(row, live.start_at, live.end_at, live.mileage)),
            None
        )
        if matched_live is not None:
            reconciled = _reconcile_live_trip(car, matched_live, fuel_km, existing_reconciliations)
            outcome = "reconciled" if reconciled else "skipped"
        else:
            outcome = _save_or_backfill_imported(car, row, fuel_km, existing_imported, caches)

        stats[outcome] += 1
        if outcome == "imported" and len(imported_samples) < 10:
            imported_samples.append(_build_sample(row, fuel_km))

    stats["errors"] = errors[:10]
    stats["imported_samples"] = imported_samples
    return stats
