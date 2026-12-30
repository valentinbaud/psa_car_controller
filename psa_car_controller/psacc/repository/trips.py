import json
import logging
from typing import Dict

from geojson import FeatureCollection

from psa_car_controller.common.mylogger import CustomLogger
from psa_car_controller.psacc.application.trip_parser import TripParser

from psa_car_controller.psacc.model.trip import Trip
from psa_car_controller.psacc.model.car import Cars
from psa_car_controller.psacc.repository.db import Database

logger = CustomLogger.getLogger(__name__)

MAX_SPEED = 150


class Trips(list):
    def __init__(self, *args):
        list.__init__(self, *args)
        self.trip_num = 1

    def to_geo_json(self):
        feature_collection = FeatureCollection(self)
        return feature_collection

    def get_trips_as_dict(self):
        return [trip.get_info() for trip in self]

    def get_distance(self):
        return self[-1].mileage - self[0].mileage

    def check_and_append(self, trip: Trip):
        if trip.consumption_km <= trip.car.max_elec_consumption and \
                trip.consumption_fuel_km <= trip.car.max_fuel_consumption and \
                trip.speed_average < MAX_SPEED:
            trip.id = self.trip_num
            self.trip_num += 1
            self.append(trip)
            return True
        logger.debugv("trip discarded")
        return False

    @staticmethod
    def get_speed_average(distance, duration):
        try:
            speed_average = distance / duration
        except ZeroDivisionError:
            speed_average = 0
        return speed_average

    @staticmethod
    def get_trips(vehicles_list: Cars, include_imported: bool = True) -> Dict[str, "Trips"]:  # noqa: MC0001
        # pylint: disable=too-many-locals,too-many-statements,too-many-nested-blocks,too-many-branches
        conn = Database.get_db()
        vehicles = conn.execute("SELECT DISTINCT vin FROM position;").fetchall()
        vins = {row[0] for row in vehicles}
        if include_imported:
            for car in vehicles_list:
                vins.add(car.vin)
        trips_by_vin = {}
        for vin in vins:
            trips = Trips()
            res = conn.execute(
                'SELECT Timestamp, VIN, longitude, latitude, mileage, level, moving, temperature, '
                'level_fuel, altitude FROM position WHERE VIN=? '
                'AND mileage IS NOT NULL AND Timestamp IS NOT NULL ORDER BY Timestamp', (vin,)).fetchall()
            car = vehicles_list.get_car_by_vin(vin)
            if car is None:
                logger.warning("Car with vin %s not found in vehicles list", vin)
                continue
            if len(res) > 1:
                trip_parser = TripParser(car)
                start = res[0]
                end = res[1]
                trip = Trip()
                # for debugging use this line res = list(map(dict,res))
                for x in range(0, len(res) - 2):
                    if logger.isEnabledFor(logging.DEBUG):  # reduce execution time if debug disabled
                        logger.debugv("%s mileage:%.1f level:%s level_fuel:%s",
                                      res[x]['Timestamp'], res[x]['mileage'], res[x]['level'], res[x]['level_fuel'])
                    next_point = res[x + 2]
                    distance = 0
                    try:
                        distance = end["mileage"] - start["mileage"]
                    except TypeError:
                        logger.debug("Bad mileage value in DB")
                    duration = (end["Timestamp"] - start["Timestamp"]).total_seconds() / 3600
                    speed_average = Trips.get_speed_average(distance, duration)

                    if TripParser.is_low_speed(speed_average, duration) or trip_parser.is_refuel(start, end, distance):
                        start = end
                        trip = Trip()
                        logger.debugv("restart trip at {0[Timestamp]} mileage:{0[mileage]:.1f} level:{0[level]}"
                                      " level_fuel:{0[level_fuel]}", start, style='{')
                    else:
                        distance = next_point["mileage"] - end["mileage"]  # km
                        duration = (next_point["Timestamp"] - end["Timestamp"]).total_seconds() / 3600
                        speed_average = Trips.get_speed_average(distance, duration)
                        end_trip = False
                        if trip_parser.is_refuel(end, next_point, distance) or \
                                TripParser.is_low_speed(speed_average, duration):
                            end_trip = True
                        elif duration > 2:
                            end_trip = True
                            logger.debugv("too much time detected")
                        elif x == len(res) - 3:  # last record detected
                            # think if add point is needed
                            end = next_point
                            end_trip = True
                            logger.debugv("last position found")
                        if end_trip:
                            logger.debugv("stop trip at {0[Timestamp]} mileage:{0[mileage]:.1f} level:{0[level]}"
                                          " level_fuel:{0[level_fuel]}", end, style='{')
                            trip.distance = end["mileage"] - start["mileage"]  # km
                            if trip.distance > 0:
                                trip.start_at = start["Timestamp"]
                                trip.end_at = end["Timestamp"]
                                trip.add_points(end["latitude"], end["longitude"])
                                if end["temperature"] is not None and start["temperature"] is not None:
                                    trip.add_temperature(end["temperature"])
                                trip.duration = (end["Timestamp"] - start["Timestamp"]).total_seconds() / 3600
                                trip.speed_average = Trips.get_speed_average(trip.distance, trip.duration)
                                diff_level, diff_level_fuel = trip_parser.get_level_consumption(start, end)
                                trip.set_altitude_diff(start["altitude"], end["altitude"])
                                trip.car = car
                                if diff_level != 0:
                                    trip.set_consumption(diff_level)  # kw
                                if diff_level_fuel != 0:
                                    trip.set_fuel_consumption(diff_level_fuel)
                                trip.mileage = end["mileage"]
                                logger.debugv("Trip: {0.start_at} -> {0.end_at} {0.distance:.1f}km {0.duration:.2f}h "
                                              "{0.speed_average:.0f}km/h {0.consumption:.2f}kWh "
                                              "{0.consumption_km:.2f}kWh/100km {0.consumption_fuel:.2f}L "
                                              "{0.consumption_fuel_km:.2f}L/100km {0.mileage:.1f}km", trip, style="{")
                                # filter bad value
                                trips.check_and_append(trip)
                            start = next_point
                            trip = Trip()
                        else:
                            trip.add_points(end["latitude"], end["longitude"])
                    end = next_point
            if include_imported:
                reconciliations = Database.get_fuel_reconciliations(vin)
                for live_trip in trips:
                    if live_trip.start_at in reconciliations:
                        rec_fuel_km, rec_fuel = reconciliations[live_trip.start_at]
                        live_trip.consumption_fuel_km = rec_fuel_km
                        live_trip.consumption_fuel = rec_fuel
                imported_rows = Database.get_imported_trips(vin)
                for imp in imported_rows:
                    imp_trip = Trip()
                    imp_trip.car = car
                    imp_trip.start_at = imp["start_at"]
                    imp_trip.end_at = imp["end_at"]
                    imp_trip.distance = imp["distance"]
                    imp_trip.duration = imp["duration"]
                    imp_trip.mileage = imp["mileage"]
                    imp_trip.speed_average = Trips.get_speed_average(imp_trip.distance, imp_trip.duration)
                    imp_trip.consumption_fuel_km = imp["consumption_fuel_km"] or 0
                    imp_trip.consumption_fuel = imp["consumption_fuel"] or 0
                    if imp["positions_json"]:
                        try:
                            pos = json.loads(imp["positions_json"])
                            for lat, lon in zip(pos.get("lat", []), pos.get("long", [])):
                                imp_trip.add_points(lat, lon)
                        except (ValueError, TypeError):
                            pass
                    trips.check_and_append(imp_trip)
                if imported_rows:
                    trips.sort(key=lambda t: t.start_at)
                    for idx, t in enumerate(trips, start=1):
                        t.id = idx
            if len(trips) > 0:
                trips_by_vin[vin] = trips
        return trips_by_vin
