import csv
import io
import logging
from datetime import datetime, timedelta
from typing import Dict, List, Optional

import pytz

from psa_car_controller.psacc.model.car import Car, Cars
from psa_car_controller.psacc.repository.db import Database
from psa_car_controller.psacc.repository.trips import Trips

logger = logging.getLogger(__name__)

TIME_OVERLAP_MARGIN_SEC = 15 * 60  # 15 minutes tolerance for matching trips
MILEAGE_MATCH_KM = 2.0
MILEAGE_TIME_MARGIN_SEC = 90 * 60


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


def parse_peugeot_csv(csv_text: str) -> List[dict]:
    """Parse a MyPeugeot CSV export (French or English headers, ';' or ',' delimiter)."""
    text = csv_text.lstrip("\ufeff")
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) < 2:
        return []

    delimiter = ";" if lines[0].count(";") >= lines[0].count(",") else ","
    reader = csv.reader(io.StringIO("\n".join(lines)), delimiter=delimiter)
    raw_headers = next(reader)
    header_map = {_normalize_header(h): i for i, h in enumerate(raw_headers) if h.strip()}

    idx_date = _find_col(header_map, ["date"])
    idx_start = _find_col(header_map, ["heure de départ", "heure de depart", "start time", "departure"])
    idx_end = _find_col(header_map, ["heure d'arrivée", "heure d'arrivee", "end time", "arrival"])
    idx_duration = _find_col(header_map, ["durée", "duree", "duration"])
    idx_start_addr = _find_col(header_map, ["adresse de départ", "adresse de depart", "start address"])
    idx_end_addr = _find_col(header_map, ["adresse d'arrivée", "adresse d'arrivee", "end address"])
    idx_distance = _find_col(header_map, ["distance"])
    idx_mileage = _find_col(header_map, ["kilométrage", "kilometrage", "mileage", "odometer"])
    idx_fuel = _find_col(header_map, ["consommation moyenne", "average consumption", "consumption"])

    if idx_date is None or idx_start is None or idx_distance is None or idx_mileage is None:
        raise ValueError(
            "CSV header not recognized. Expected MyPeugeot export columns "
            "(date, heure de départ, distance, Kilométrage au compteur)."
        )

    local_tz = datetime.now().astimezone().tzinfo
    parsed_rows = []

    for row_num, row in enumerate(reader, start=2):
        if not row or len(row) <= max(idx_date, idx_start, idx_distance, idx_mileage):
            continue
        try:
            base_date = _parse_date(row[idx_date])
            sh, sm = _parse_time_parts(row[idx_start])
            start_local = base_date.replace(hour=sh, minute=sm, tzinfo=local_tz)

            if idx_end is not None and idx_end < len(row) and row[idx_end].strip():
                eh, em = _parse_time_parts(row[idx_end])
                end_local = base_date.replace(hour=eh, minute=em, tzinfo=local_tz)
                if end_local < start_local:
                    end_local += timedelta(days=1)
            elif idx_duration is not None and idx_duration < len(row) and row[idx_duration].strip():
                dh, dm = _parse_time_parts(row[idx_duration])
                end_local = start_local + timedelta(hours=dh, minutes=dm)
            else:
                end_local = start_local

            duration_hours = (end_local - start_local).total_seconds() / 3600.0
            if duration_hours <= 0 and idx_duration is not None and idx_duration < len(row):
                dh, dm = _parse_time_parts(row[idx_duration])
                duration_hours = dh + dm / 60.0
                end_local = start_local + timedelta(hours=duration_hours)

            start_utc = start_local.astimezone(pytz.UTC)
            end_utc = end_local.astimezone(pytz.UTC)
            distance = _parse_float(row[idx_distance])
            mileage = _parse_float(row[idx_mileage])
            fuel_km = _parse_float(row[idx_fuel]) if idx_fuel is not None and idx_fuel < len(row) else 0.0
            start_addr = row[idx_start_addr].strip() if idx_start_addr is not None and idx_start_addr < len(row) else ""
            end_addr = row[idx_end_addr].strip() if idx_end_addr is not None and idx_end_addr < len(row) else ""

            parsed_rows.append({
                "row_num": row_num,
                "start_at": start_utc,
                "end_at": end_utc,
                "distance": distance,
                "duration": duration_hours,
                "mileage": mileage,
                "consumption_fuel_km": fuel_km,
                "start_address": start_addr,
                "end_address": end_addr,
            })
        except Exception as exc:  # pylint: disable=broad-except
            logger.warning("Skipping invalid CSV row %s: %s", row_num, exc)
            parsed_rows.append({"row_num": row_num, "error": str(exc)})

    return parsed_rows


def _to_utc_ts(dt: datetime) -> float:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=pytz.UTC)
    return dt.timestamp()


def _trips_match(csv_start: datetime, csv_end: datetime, csv_mileage: float,
                 other_start: datetime, other_end: datetime, other_mileage: Optional[float]) -> bool:
    s1, e1 = _to_utc_ts(csv_start), _to_utc_ts(csv_end)
    s2, e2 = _to_utc_ts(other_start), _to_utc_ts(other_end)
    # Direct time overlap or close start/end times
    if s1 <= e2 + TIME_OVERLAP_MARGIN_SEC and s2 <= e1 + TIME_OVERLAP_MARGIN_SEC:
        return True
    # Mileage match within a wider time window (handles timezone / clock drift)
    if other_mileage is not None and abs(csv_mileage - other_mileage) <= MILEAGE_MATCH_KM:
        if abs(s1 - s2) <= MILEAGE_TIME_MARGIN_SEC:
            return True
    return False


def import_peugeot_csv(csv_text: str, car: Car) -> dict:
    """Import missing trips from a MyPeugeot CSV export and reconcile fuel data on existing trips."""
    rows = parse_peugeot_csv(csv_text)
    live_trips_by_vin = Trips.get_trips(Cars([car]), include_imported=False)
    live_trips = live_trips_by_vin.get(car.vin, [])
    existing_imported = Database.get_imported_trips(car.vin)
    existing_reconciliations = Database.get_fuel_reconciliations(car.vin)

    imported_count = 0
    reconciled_count = 0
    skipped_count = 0
    ignored_count = 0
    errors = []
    imported_samples = []

    for row in rows:
        if "error" in row:
            errors.append(f"Row {row['row_num']}: {row['error']}")
            ignored_count += 1
            continue

        distance = row["distance"]
        duration = row["duration"]
        if distance <= 0 or duration <= 0:
            ignored_count += 1
            continue

        fuel_km = row["consumption_fuel_km"]
        if fuel_km < 0 or (car.max_fuel_consumption and fuel_km > car.max_fuel_consumption):
            # Ignore abnormal 1-minute onboard spikes while still keeping the trip
            fuel_km = 0.0
        fuel_liters = round(fuel_km * distance / 100.0, 2)

        # 1. Check against live trips from PSA telemetry
        matched_live = None
        for live in live_trips:
            if _trips_match(row["start_at"], row["end_at"], row["mileage"],
                            live.start_at, live.end_at, live.mileage):
                matched_live = live
                break

        if matched_live is not None:
            # Reconcile fuel consumption on existing live trip using onboard CSV data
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
            if should_reconcile:
                reconciled_liters = round(fuel_km * matched_live.distance / 100.0, 2)
                Database.save_fuel_reconciliation(car.vin, matched_live.start_at, fuel_km, reconciled_liters)
                existing_reconciliations[matched_live.start_at] = (fuel_km, reconciled_liters)
                reconciled_count += 1
            else:
                skipped_count += 1
            continue

        # 2. Check against already-imported CSV trips
        already_imported = any(
            _trips_match(row["start_at"], row["end_at"], row["mileage"],
                         imp["start_at"], imp["end_at"], imp["mileage"])
            for imp in existing_imported
        )
        if already_imported:
            skipped_count += 1
            continue

        # 3. Insert missing trip
        inserted = Database.save_imported_trip(
            vin=car.vin,
            start_at=row["start_at"],
            end_at=row["end_at"],
            distance=distance,
            duration=duration,
            mileage=row["mileage"],
            consumption_fuel_km=fuel_km,
            consumption_fuel=fuel_liters,
            start_address=row["start_address"],
            end_address=row["end_address"],
        )
        if inserted:
            imported_count += 1
            existing_imported.append(row)
            if len(imported_samples) < 10:
                imported_samples.append({
                    "date": row["start_at"].astimezone().strftime("%d/%m/%Y %H:%M"),
                    "distance": distance,
                    "mileage": row["mileage"],
                    "fuel_km": fuel_km,
                    "route": f"{row['start_address']} → {row['end_address']}" if row["start_address"] else "",
                })
        else:
            skipped_count += 1

    return {
        "total_rows": len(rows),
        "imported": imported_count,
        "reconciled": reconciled_count,
        "skipped": skipped_count,
        "ignored": ignored_count,
        "errors": errors[:10],
        "imported_samples": imported_samples,
    }
