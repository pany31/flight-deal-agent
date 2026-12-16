"""Pure-Python affiliate-ready booking deep-link builder.

The LLM NEVER generates URLs. All partner URLs are constructed deterministically from
(destination_city, start_date, end_date) and append affiliate tracking parameters ONLY when
configured in .env (falling back to clean, standard URLs otherwise).
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import quote, urlencode

from app.config import Settings
from app.schemas import BookingLink, BookingLinkGroups


@dataclass(frozen=True)
class PartnerConfig:
    """Central table mapping each partner to its Settings field and affiliate query param.

    Adjust `affiliate_param` here if an affiliate network (CJ, Awin, Impact, Partnerize)
    uses a different parameter name for a given partner.
    """

    provider: str
    label: str
    group: str  # "book_direct" | "more_stays" | "trains_and_tours"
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
    # Trains, Tours & Essentials
    PartnerConfig("omio", "Omio Trains", "trains_and_tours", "affiliate_omio_id", "aff_id"),
    PartnerConfig("viator", "Viator Tours", "trains_and_tours", "affiliate_viator_id", "pid"),
    PartnerConfig("airalo", "Airalo eSIM", "trains_and_tours", "affiliate_airalo_id", "ref"),
)


def _slugify(text: str) -> str:
    cleaned = "".join(ch.lower() if ch.isalnum() else "-" for ch in text.strip())
    return "-".join(part for part in cleaned.split("-") if part) or "travel"


def _build_partner_url(
    partner: PartnerConfig,
    *,
    city: str,
    start_date: str,
    end_date: str,
    affiliate_id: str,
) -> str:
    """Build a pre-filled partner URL and attach the affiliate parameter if configured."""
    city_clean = city.strip()
    params: dict[str, str] = {}

    if partner.provider == "marriott":
        base = "https://www.marriott.com/search/findHotels.mi"
        params = {
            "destinationAddress.destination": city_clean,
            "fromDate": start_date,
            "toDate": end_date,
        }
    elif partner.provider == "hilton":
        base = "https://www.hilton.com/en/search/"
        params = {
            "query": city_clean,
            "arrivalDate": start_date,
            "departureDate": end_date,
        }
    elif partner.provider == "ihg":
        base = "https://www.ihg.com/hotels/us/en/find-hotels/select-roomrate"
        params = {
            "qDest": city_clean,
            "qCiD": start_date,
            "qCoD": end_date,
        }
    elif partner.provider == "booking":
        base = "https://www.booking.com/searchresults.html"
        params = {
            "ss": city_clean,
            "checkin": start_date,
            "checkout": end_date,
        }
    elif partner.provider == "vrbo":
        base = "https://www.vrbo.com/search"
        params = {
            "destination": city_clean,
            "startDate": start_date,
            "endDate": end_date,
        }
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

    if affiliate_id:
        params[partner.affiliate_param] = affiliate_id

    query = urlencode(params)
    return f"{base}?{query}" if query else base


def build_booking_links(
    *,
    destination_city: str,
    start_date: str,
    end_date: str,
    settings: Settings,
) -> BookingLinkGroups:
    """Build all grouped, pre-filled booking deep links for a destination and date range."""
    buckets: dict[str, list[BookingLink]] = {
        "book_direct": [],
        "more_stays": [],
        "trains_and_tours": [],
    }

    for partner in PARTNERS:
        aff_id = str(getattr(settings, partner.settings_attr, "") or "").strip()
        url = _build_partner_url(
            partner,
            city=destination_city,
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
        trains_and_tours=buckets["trains_and_tours"],
    )
