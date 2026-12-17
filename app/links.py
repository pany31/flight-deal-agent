"""Pure-Python affiliate-ready booking deep-link builder with exact partner date formats.

The LLM NEVER generates URLs. All partner URLs are constructed deterministically from
(destination_city, destination_airport, start_date, end_date) using each partner's real
check-in/check-out date parameter format, appending affiliate tracking IDs ONLY when
configured in .env (falling back to clean standard URLs otherwise).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Literal
from urllib.parse import quote, urlencode

from app.config import Settings
from app.schemas import BookingLink, BookingLinkGroups

GroundTransportMode = Literal["transit_and_rail", "car_rental", "mixed"]


@dataclass(frozen=True)
class PartnerConfig:
    """Central table mapping each partner to its Settings field and affiliate query param.

    Adjust `affiliate_param` here if an affiliate network (CJ, Awin, Impact, Partnerize)
    uses a different parameter name for a given partner.
    """

    provider: str
    label: str
    group: str  # "book_direct" | "more_stays" | "getting_around_and_tours"
    settings_attr: str
    affiliate_param: str


PARTNERS: tuple[PartnerConfig, ...] = (
    # Book Direct (Hotels)
    PartnerConfig("marriott", "Marriott", "book_direct", "affiliate_marriott_id", "aff"),
    PartnerConfig("hilton", "Hilton", "book_direct", "affiliate_hilton_id", "WT.mc_id"),
    PartnerConfig("ihg", "IHG Hotels", "book_direct", "affiliate_ihg_id", "cm_mmc"),
    # Boutique & Vacation Rentals
    PartnerConfig("booking", "Booking.com", "more_stays", "affiliate_booking_aid", "aid"),
    PartnerConfig("vrbo", "Vrbo", "more_stays", "affiliate_vrbo_id", "affcid"),
    # Getting Around, Tours & Essentials
    PartnerConfig("kayak_cars", "Car Rentals (Kayak)", "getting_around_and_tours", "", ""),
    PartnerConfig("omio", "Omio Trains", "getting_around_and_tours", "affiliate_omio_id", "aff_id"),
    PartnerConfig(
        "viator", "Viator Tours", "getting_around_and_tours", "affiliate_viator_id", "pid"
    ),
    PartnerConfig(
        "airalo", "Airalo eSIM", "getting_around_and_tours", "affiliate_airalo_id", "ref"
    ),
)


def _slugify(text: str) -> str:
    cleaned = "".join(ch.lower() if ch.isalnum() else "-" for ch in text.strip())
    return "-".join(part for part in cleaned.split("-") if part) or "travel"


def _parse_iso(date_str: str) -> date:
    return date.fromisoformat(date_str.strip())


def _ihg_month_year(dt: date) -> str:
    """IHG uses 0-indexed 2-digit month + 4-digit year (Jan=00, Apr=03, Dec=11)."""
    return f"{dt.month - 1:02d}{dt.year}"


def _build_partner_url(
    partner: PartnerConfig,
    *,
    city: str,
    airport: str,
    start_date: str,
    end_date: str,
    affiliate_id: str,
) -> str:
    """Build a pre-filled partner URL with exact check-in/check-out date formatting."""
    city_clean = city.strip()
    airport_clean = airport.upper().strip()
    start_dt = _parse_iso(start_date)
    end_dt = _parse_iso(end_date)
    params: dict[str, str] = {}

    if partner.provider == "marriott":
        # Marriott /search/findHotels.mi requires MM/DD/YYYY for fromDate & toDate
        base = "https://www.marriott.com/search/findHotels.mi"
        params = {
            "destinationAddress.destination": city_clean,
            "fromDate": start_dt.strftime("%m/%d/%Y"),
            "toDate": end_dt.strftime("%m/%d/%Y"),
            "roomCount": "1",
            "numAdultsPerRoom": "2",
        }
    elif partner.provider == "hilton":
        base = "https://www.hilton.com/en/search/"
        params = {
            "query": city_clean,
            "arrivalDate": start_date,
            "departureDate": end_date,
            "room1NumAdults": "2",
        }
    elif partner.provider == "ihg":
        # IHG uses split day + 0-indexed MMYYYY params (qCiD, qCiMy, qCoD, qCoMy)
        base = "https://www.ihg.com/hotels/us/en/find-hotels/hotel-search"
        params = {
            "qDest": city_clean,
            "qCiD": str(start_dt.day),
            "qCiMy": _ihg_month_year(start_dt),
            "qCoD": str(end_dt.day),
            "qCoMy": _ihg_month_year(end_dt),
            "qAdlt": "2",
            "qRms": "1",
        }
    elif partner.provider == "booking":
        base = "https://www.booking.com/searchresults.html"
        params = {
            "ss": city_clean,
            "checkin": start_date,
            "checkout": end_date,
            "group_adults": "2",
            "no_rooms": "1",
        }
    elif partner.provider == "vrbo":
        # Pass both startDate/endDate and d1/d2 so Vrbo preserves exact dates across redirects
        base = "https://www.vrbo.com/search"
        params = {
            "destination": city_clean,
            "startDate": start_date,
            "endDate": end_date,
            "d1": start_date,
            "d2": end_date,
            "adults": "2",
        }
    elif partner.provider == "kayak_cars":
        target = airport_clean if len(airport_clean) == 3 else _slugify(city_clean)
        base = f"https://www.kayak.com/cars/{quote(target)}/{start_date}/{end_date}"
    elif partner.provider == "omio":
        base = f"https://www.omio.com/trains/{quote(_slugify(city_clean))}"
        params = {"departure_date": start_date}
    elif partner.provider == "viator":
        base = "https://www.viator.com/searchResults/all"
        params = {"text": city_clean}
    elif partner.provider == "airalo":
        base = "https://www.airalo.com/search"
        params = {"query": city_clean}
    else:
        base = "https://www.google.com/travel"
        params = {"q": city_clean}

    if affiliate_id and partner.affiliate_param:
        params[partner.affiliate_param] = affiliate_id

    query = urlencode(params)
    return f"{base}?{query}" if query else base


def build_booking_links(
    *,
    destination_city: str,
    start_date: str,
    end_date: str,
    settings: Settings,
    destination_airport: str = "",
    ground_transport: GroundTransportMode = "mixed",
) -> BookingLinkGroups:
    """Build grouped booking links tailored to the destination's practical ground transport."""
    buckets: dict[str, list[BookingLink]] = {
        "book_direct": [],
        "more_stays": [],
        "getting_around_and_tours": [],
    }

    for partner in PARTNERS:
        # Tailor ground-transport buttons to the actual city (no Omio Trains for Las Vegas!)
        if partner.provider == "omio" and ground_transport == "car_rental":
            continue
        if partner.provider == "kayak_cars" and ground_transport == "transit_and_rail":
            continue

        aff_id = (
            str(getattr(settings, partner.settings_attr, "") or "").strip()
            if partner.settings_attr
            else ""
        )
        url = _build_partner_url(
            partner,
            city=destination_city,
            airport=destination_airport,
            start_date=start_date,
            end_date=end_date,
            affiliate_id=aff_id,
        )
        buckets[partner.group].append(
            BookingLink(
                provider=partner.provider,
                label=partner.label,
                url=url,
                has_affiliate=bool(aff_id),
            )
        )

    return BookingLinkGroups(
        book_direct=buckets["book_direct"],
        more_stays=buckets["more_stays"],
        getting_around_and_tours=buckets["getting_around_and_tours"],
    )
