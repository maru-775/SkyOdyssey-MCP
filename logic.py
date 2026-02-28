import asyncio
import json
import datetime
import sys
import re
import sqlite3
import time
from contextlib import contextmanager
from urllib.parse import urlencode
from typing import Any, Optional, Dict, List, Callable, Tuple
from pydantic import BaseModel, Field

# --- Dependency Management ---
try:
    from fast_flights import FlightData, Passengers, get_flights
except ImportError:
    print("Error: 'fast-flights' library not found. Install it via 'pip install fast-flights'.", file=sys.stderr)
    sys.exit(1)

from airports import get_airports_excluding, AIRPORT_TO_COUNTRY, get_airport_hub

# --- Models ---

class FlightOption(BaseModel):
    origin: str
    destination: str
    date: str
    price: str
    numeric_price: float
    stops: int
    carrier: Optional[str] = None
    departure: Optional[str] = None
    arrival: Optional[str] = None
    duration: Optional[str] = None
    buy_link: Optional[str] = None

class ItineraryLeg(BaseModel):
    origin: str
    destination: str
    date: str
    price: str
    stops: int
    carrier: Optional[str] = None
    departure: Optional[str] = None
    arrival: Optional[str] = None
    duration: Optional[str] = None
    buy_link: Optional[str] = None

class ItineraryModel(BaseModel):
    total_price: float
    origin: str
    return_destination: str
    legs: List[ItineraryLeg]
    cached: bool = False
    warning: Optional[str] = None

# --- Cache Management ---

CACHE_FILE = "flights_cache.db"
CACHE_TTL = 6 * 3600  # 6 hours
MAX_DESTINATION_LIMIT = 50
MAX_LIMIT_PER_LEG = 30
MAX_ORIGINS = 5
MAX_STAY_RANGE_WIDTH = 14
MAX_ITINERARIES = 100

@contextmanager
def get_db():
    conn = sqlite3.connect(CACHE_FILE)
    try:
        yield conn
    finally:
        conn.close()

def init_cache():
    """Initializes the SQLite database for flight caching."""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute('''CREATE TABLE IF NOT EXISTS flights
                     (key TEXT PRIMARY KEY, price_str TEXT, numeric_price REAL, flight_json TEXT, timestamp REAL)''')
        cursor.execute("DELETE FROM flights WHERE numeric_price IS NULL OR numeric_price <= 0")
        conn.commit()

init_cache()

def get_cached_flight(key: str) -> Optional[Dict[str, Any]]:
    """Retrieves a flight from cache if valid."""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT price_str, numeric_price, flight_json, timestamp FROM flights WHERE key=?", (key,))
        row = cursor.fetchone()
        if row:
            price_str, numeric_price, flight_json, timestamp = row
            if time.time() - timestamp < CACHE_TTL:
                return {
                    "price": price_str,
                    "numeric_price": numeric_price,
                    "flight": json.loads(flight_json),
                    "cached": True
                }
    return None

def set_cached_flight(key: str, price_str: str, numeric_price: float, flight_data: Dict[str, Any]):
    """Stores a flight result in the cache."""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.execute("INSERT OR REPLACE INTO flights VALUES (?, ?, ?, ?, ?)",
                  (key, price_str, numeric_price, json.dumps(flight_data), time.time()))
        conn.commit()

# --- Utilities ---

def normalize_stops(stops_value: Any) -> int:
    if isinstance(stops_value, int):
        return stops_value
    if isinstance(stops_value, str):
        digits = "".join(ch for ch in stops_value if ch.isdigit())
        return int(digits) if digits else 1
    return 1

def build_google_flights_link(origin: str, destination: str, date: str) -> str:
    query = urlencode({
        "hl": "en",
        "curr": "EUR",
        "gl": "fr",
        "q": f"Flights from {origin} to {destination} on {date}",
    })
    return f"https://www.google.com/travel/flights?{query}"

def flight_to_dict(flight: Any) -> Dict[str, Any]:
    return {
        "is_best": getattr(flight, 'is_best', None),
        "name": getattr(flight, 'name', None),
        "departure": getattr(flight, 'departure', None),
        "arrival": getattr(flight, 'arrival', None),
        "duration": getattr(flight, 'duration', None),
        "stops": normalize_stops(getattr(flight, 'stops', None)),
        "price": getattr(flight, 'price', None),
        "airline": getattr(flight, 'name', None),
    }

def parse_price(price_str: Optional[str]) -> float:
    if not price_str or not isinstance(price_str, str):
        return float('inf')
    try:
        clean_str = "".join(c for c in price_str if c.isdigit() or c == '.')
        return float(clean_str) if clean_str else float('inf')
    except ValueError:
        return float('inf')

def parse_clock_minutes(value: Optional[str]) -> Optional[int]:
    if not value or not isinstance(value, str):
        return None
    match = re.search(r"(\d{1,2}:\d{2}\s*[AP]M)", value, flags=re.IGNORECASE)
    if not match: return None
    clock = match.group(1).upper().replace(" ", "")
    try:
        dt = datetime.datetime.strptime(clock, "%I:%M%p")
        return dt.hour * 60 + dt.minute
    except ValueError:
        return None

def parse_duration_minutes(value: Optional[str]) -> int:
    if not value or not isinstance(value, str):
        return 10**9
    total = 0
    hour_match = re.search(r"(\d+)\s*hr", value, flags=re.IGNORECASE)
    min_match = re.search(r"(\d+)\s*min", value, flags=re.IGNORECASE)
    if hour_match: total += int(hour_match.group(1)) * 60
    if min_match: total += int(min_match.group(1))
    return total if total > 0 else 10**9

def expand_dates(date_str: str, flex: int = 0) -> List[str]:
    if flex <= 0: return [date_str]
    base = datetime.datetime.strptime(date_str, "%Y-%m-%d")
    return [(base + datetime.timedelta(days=d)).strftime("%Y-%m-%d") for d in range(-flex, flex + 1)]

# --- Core Fetching Logic ---

async def _fetch_raw_flights(origin: str, dest: str, date: str, adults: int, seat_type: str) -> List[Dict[str, Any]]:
    """Internal low-level fetcher."""
    try:
        flight_data = [FlightData(date=date, from_airport=origin, to_airport=dest)]
        res = await asyncio.to_thread(
            get_flights,
            flight_data=flight_data,
            trip="one-way",
            seat=seat_type,
            passengers=Passengers(adults=adults),
            fetch_mode="local",
        )
        if not res or not res.flights:
            return []
        return [flight_to_dict(f) for f in res.flights]
    except Exception as e:
        print(f"Fetch error {origin}->{dest} on {date}: {e}", file=sys.stderr)
        return []

def apply_filters(
    flights: List[Dict[str, Any]],
    direct_only: bool = False,
    include_airlines: Optional[List[str]] = None,
    exclude_airlines: Optional[List[str]] = None,
    max_budget: Optional[float] = None
) -> List[Dict[str, Any]]:
    filtered = []
    for f in flights:
        price = parse_price(f.get("price"))
        if price == float('inf') or price <= 0: continue
        if max_budget and price > max_budget: continue
        if direct_only and f.get("stops") != 0: continue
        if include_airlines and f.get("airline") not in include_airlines: continue
        if exclude_airlines and f.get("airline") in exclude_airlines: continue
        
        f["numeric_price"] = price
        filtered.append(f)
    return sorted(filtered, key=lambda x: x["numeric_price"])

async def get_best_flight(
    origin: str, dest: str, date: str, 
    semaphore: asyncio.Semaphore,
    adults: int = 1, seat_type: str = "economy",
    direct_only: bool = False, include_airlines: list = None, exclude_airlines: list = None,
    max_budget: Optional[float] = None,
    inflight_requests: Optional[Dict[str, asyncio.Task]] = None
) -> Optional[Dict[str, Any]]:
    """Fetches the single cheapest flight for a route with caching."""
    cache_key = f"{origin}:{dest}:{date}:{adults}:{seat_type}:{direct_only}:{include_airlines}:{exclude_airlines}"
    
    cached = get_cached_flight(cache_key)
    if cached:
        cached.update({"origin": origin, "destination": dest, "date": date})
        return cached

    async def do_fetch():
        async with semaphore:
            raw = await _fetch_raw_flights(origin, dest, date, adults, seat_type)
            filtered = apply_filters(raw, direct_only, include_airlines, exclude_airlines, max_budget=max_budget)
            if not filtered: return None
            
            best = filtered[0]
            result = {
                "origin": origin, "destination": dest, "date": date,
                "price": best["price"], "numeric_price": best["numeric_price"],
                "flight": best, "cached": False
            }
            result["flight"]["buy_link"] = build_google_flights_link(origin, dest, date)
            set_cached_flight(cache_key, best["price"], best["numeric_price"], result["flight"])
            return result

    if inflight_requests is not None:
        if cache_key in inflight_requests:
            return await inflight_requests[cache_key]
        task = asyncio.create_task(do_fetch())
        inflight_requests[cache_key] = task
        try:
            return await task
        finally:
            inflight_requests.pop(cache_key, None)
            
    return await do_fetch()

# --- Public API Logic ---

async def get_cheapest_destinations_logic(
    origin: str, date: str, region: str = "Europe", limit: int = 15,
    adults: int = 1, seat_type: str = "economy",
    excluded_countries: list = None, excluded_airports: list = None,
    direct_only: bool = False,
    include_airlines: Optional[List[str]] = None,
    exclude_airlines: Optional[List[str]] = None,
    max_budget: Optional[float] = None,
):
    if limit < 1:
        return {"error": "limit must be >= 1."}
    limit = min(limit, MAX_DESTINATION_LIMIT)

    origin = origin.upper()
    destinations = get_airports_excluding(region, excluded_countries, excluded_airports)
    destinations = [d for d in destinations if d != origin][:limit]
    
    semaphore = asyncio.Semaphore(min(4, (len(destinations) // 2) + 1))
    tasks = [
        get_best_flight(
            origin,
            d,
            date,
            semaphore,
            adults,
            seat_type,
            direct_only,
            include_airlines,
            exclude_airlines,
            max_budget=max_budget,
        )
        for d in destinations
    ]
    results = await asyncio.gather(*tasks)
    
    valid_results = sorted([r for r in results if r], key=lambda x: x["numeric_price"])
    return {"origin": origin, "date": date, "cheapest_options": valid_results}

async def find_cheapest_two_city_itinerary_logic(
    origin: Any, start_date: str, stay_days_1: Any = 2, stay_days_2: Any = 2,
    region: str = "Europe", limit_per_leg: int = 15,
    excluded_countries: list = None, excluded_airports: list = None,
    max_itineraries: int = 30, force_different_countries: bool = False,
    direct_only: bool = False, return_origin: Optional[str] = None,
    include_airlines: Optional[List[str]] = None,
    exclude_airlines: Optional[List[str]] = None,
    max_budget: Optional[float] = None
):
    def _stay_range(value: Any) -> range:
        if isinstance(value, list):
            if len(value) != 2:
                raise ValueError("stay range must have exactly two values")
            start = int(value[0])
            end = int(value[1])
        else:
            start = int(value)
            end = int(value)
        if start < 0 or end < 0 or end < start:
            raise ValueError("stay values must be non-negative and ordered")
        if (end - start) > MAX_STAY_RANGE_WIDTH:
            raise ValueError("stay range is too wide")
        return range(start, end + 1)

    try:
        dt_start = datetime.datetime.strptime(start_date, '%Y-%m-%d')
        stay1_range = _stay_range(stay_days_1)
        stay2_range = _stay_range(stay_days_2)
        origins = [o.upper() for o in ([origin] if isinstance(origin, str) else list(origin))]
        ret_hub_target = return_origin.upper() if return_origin else None
    except (ValueError, TypeError):
        return {"error": "Invalid input formats."}

    if not origins:
        return {"error": "At least one origin is required."}
    if len(origins) > MAX_ORIGINS:
        return {"error": f"Too many origins. Maximum allowed is {MAX_ORIGINS}."}
    if any(len(code) != 3 or not code.isalpha() for code in origins):
        return {"error": "Origins must be valid 3-letter IATA codes."}

    if limit_per_leg < 1:
        return {"error": "limit_per_leg must be >= 1."}
    limit_per_leg = min(limit_per_leg, MAX_LIMIT_PER_LEG)
    max_itineraries = min(max(1, int(max_itineraries)), MAX_ITINERARIES)

    inflight = {}
    
    # Step 1: Leg 1 (Origin -> City A)
    all_cand_a = []
    for o in origins:
        res = await get_cheapest_destinations_logic(
            o,
            start_date,
            region,
            limit_per_leg,
            excluded_countries=excluded_countries,
            excluded_airports=excluded_airports,
            direct_only=direct_only,
            include_airlines=include_airlines,
            exclude_airlines=exclude_airlines,
        )
        for opt in res.get("cheapest_options", []):
            opt["search_origin"] = o
            all_cand_a.append(opt)
    
    all_cand_a.sort(key=lambda x: x["numeric_price"])
    candidates_a = all_cand_a[:limit_per_leg]

    itineraries = []
    semaphore = asyncio.Semaphore(4)

    # Step 2 & 3: Leg 2 (A -> B) and Leg 3 (B -> Origin)
    for cand_a in candidates_a:
        city_a = cand_a["destination"]
        for s1 in stay1_range:
            date_2 = (dt_start + datetime.timedelta(days=s1)).strftime('%Y-%m-%d')
            res_b = await get_cheapest_destinations_logic(
                city_a,
                date_2,
                region,
                limit_per_leg,
                excluded_countries=excluded_countries,
                excluded_airports=excluded_airports,
                direct_only=direct_only,
                include_airlines=include_airlines,
                exclude_airlines=exclude_airlines,
            )
            
            for cand_b in res_b.get("cheapest_options", []):
                city_b = cand_b["destination"]
                if city_b in origins or city_b == city_a: continue
                if force_different_countries:
                    country_a = AIRPORT_TO_COUNTRY.get(city_a)
                    country_b = AIRPORT_TO_COUNTRY.get(city_b)
                    if country_a and country_b and country_a == country_b:
                        continue
                
                orig = cand_a["search_origin"]
                target = ret_hub_target if ret_hub_target else orig
                
                for s2 in stay2_range:
                    date_3 = (dt_start + datetime.timedelta(days=s1+s2)).strftime('%Y-%m-%d')
                    res_ret = await get_best_flight(
                        city_b,
                        target,
                        date_3,
                        semaphore,
                        direct_only=direct_only,
                        include_airlines=include_airlines,
                        exclude_airlines=exclude_airlines,
                        max_budget=max_budget,
                        inflight_requests=inflight,
                    )
                    
                    if res_ret:
                        total = cand_a["numeric_price"] + cand_b["numeric_price"] + res_ret["numeric_price"]
                        if max_budget and total > max_budget: continue
                        
                        itineraries.append(ItineraryModel(
                            total_price=total, origin=orig, return_destination=target,
                            legs=[
                                ItineraryLeg(origin=orig, destination=city_a, date=cand_a["date"], price=cand_a["price"], stops=cand_a["flight"]["stops"], carrier=cand_a["flight"]["airline"]),
                                ItineraryLeg(origin=city_a, destination=city_b, date=cand_b["date"], price=cand_b["price"], stops=cand_b["flight"]["stops"], carrier=cand_b["flight"]["airline"]),
                                ItineraryLeg(origin=city_b, destination=target, date=res_ret["date"], price=res_ret["price"], stops=res_ret["flight"]["stops"], carrier=res_ret["flight"]["airline"])
                            ],
                            cached=any([cand_a.get("cached"), cand_b.get("cached"), res_ret.get("cached")])
                        ).model_dump())

    itineraries.sort(key=lambda x: x["total_price"])
    return {"itineraries": itineraries[:max_itineraries]}
