#!/usr/bin/env python
import json
from typing import Any, Optional, List, Union

from mcp.server.fastmcp import FastMCP
from airports import get_airports_for_region, get_all_regions
import logic

# Initialize FastMCP server
mcp = FastMCP("SkyOdyssey-MCP")

# --- MCP Tools ---

@mcp.tool()
async def get_flights_on_date(
    origin: str,
    destination: str,
    date: str,
    adults: int = 1,
    seat_type: str = "economy"
) -> str:
    """Fetches available one-way flights for a specific date between two airports."""
    # Validation is handled by Pydantic inside the function if needed, 
    # but FastMCP uses function signatures.
    raw_flights = await logic._fetch_raw_flights(origin.upper(), destination.upper(), date, adults, seat_type)
    filtered = logic.apply_filters(raw_flights)
    
    if not filtered:
        return json.dumps({"message": f"No flights found for {origin}->{destination} on {date}."}, indent=2)
        
    return json.dumps({"flights": filtered}, indent=2)

@mcp.tool()
async def get_cheapest_destinations(
    origin: str,
    date: str,
    region: str = "Europe",
    limit: int = 15,
    adults: int = 1,
    seat_type: str = "economy",
    excluded_countries: Optional[List[str]] = None,
    excluded_airports: Optional[List[str]] = None,
    direct_only: bool = False,
    include_airlines: Optional[List[str]] = None,
    exclude_airlines: Optional[List[str]] = None,
    max_budget: Optional[float] = None
) -> str:
    """Explores multiple destinations in a region to find the cheapest flights from an origin."""
    result = await logic.get_cheapest_destinations_logic(
        origin, date, region, limit, adults, seat_type,
        excluded_countries, excluded_airports,
        direct_only=direct_only,
        include_airlines=include_airlines,
        exclude_airlines=exclude_airlines,
        max_budget=max_budget,
    )
    return json.dumps(result, indent=2)

@mcp.tool()
async def find_cheapest_two_city_itinerary(
    origin: Union[str, List[str]],
    start_date: str,
    stay_days_1: Union[int, List[int]] = 2,
    stay_days_2: Union[int, List[int]] = 2,
    region: str = "Europe",
    limit_per_leg: int = 10,
    excluded_countries: Optional[List[str]] = None,
    excluded_airports: Optional[List[str]] = None,
    max_itineraries: int = 20,
    force_different_countries: bool = False,
    return_origin: Optional[str] = None,
    include_airlines: Optional[List[str]] = None,
    exclude_airlines: Optional[List[str]] = None,
    max_budget: Optional[float] = None,
    direct_only: bool = False
) -> str:
    """Finds the cheapest 3-leg loop itinerary (Origin -> A -> B -> Origin).
    Ideal for finding cheap multi-city trips in a specific region.
    """
    result = await logic.find_cheapest_two_city_itinerary_logic(
        origin, start_date, stay_days_1, stay_days_2, region, 
        limit_per_leg=limit_per_leg,
        excluded_countries=excluded_countries,
        excluded_airports=excluded_airports,
        max_itineraries=max_itineraries,
        force_different_countries=force_different_countries,
        return_origin=return_origin,
        include_airlines=include_airlines,
        exclude_airlines=exclude_airlines,
        max_budget=max_budget,
        direct_only=direct_only
    )
    return json.dumps(result, indent=2)

# --- MCP Resources ---

@mcp.resource("airports://regions")
def get_regions_resource() -> str:
    """Returns available regions for exploratory search."""
    return "\n".join(get_all_regions())

@mcp.resource("airports://{region}")
def get_region_airports_resource(region: str) -> str:
    """Returns airport codes for a specific region."""
    airports = get_airports_for_region(region)
    return ", ".join(airports) if airports else "Region not found"

if __name__ == "__main__":
    mcp.run(transport='stdio')
