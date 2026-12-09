"""Reference data with explicit provenance. Values in km / degrees.

Sources: NASA NSSDCA planetary fact sheets (public domain, US Government work).
"""
from __future__ import annotations

from pathlib import Path

from immersive_studio.core.external_assets import ExternalAsset
from immersive_studio.core.model import FactualClaim, ReferenceSource

SOURCES = [
    ReferenceSource(id="nssdc-saturn", title="Saturn Fact Sheet", publisher="NASA NSSDCA",
                    url="https://nssdc.gsfc.nasa.gov/planetary/factsheet/saturnfact.html", license="Public domain"),
    ReferenceSource(id="nssdc-saturn-rings", title="Saturnian Rings Fact Sheet", publisher="NASA NSSDCA",
                    url="https://nssdc.gsfc.nasa.gov/planetary/factsheet/satringfact.html", license="Public domain"),
    ReferenceSource(id="nssdc-saturn-moons", title="Saturnian Satellite Fact Sheet", publisher="NASA NSSDCA",
                    url="https://nssdc.gsfc.nasa.gov/planetary/factsheet/saturniansatfact.html",
                    license="Public domain"),
    ReferenceSource(id="nasa-enceladus", title="Enceladus", publisher="NASA Science",
                    url="https://science.nasa.gov/saturn/moons/enceladus/", license="Public domain"),
]

BODIES = {
    "saturn": {
        "equatorial_radius_km": 60268.0,
        "polar_radius_km": 54364.0,
        "flattening": 0.09796,
        "obliquity_deg": 26.73,
        "rotation_period_h": 10.656,
        "semi_major_axis_km": 1.432041e9,
        "bands": ["#c9b48a", "#e3d3a8", "#b89b6a", "#d9c59a", "#a88f63"],
        "rings": [  # name, inner, outer, colour, opacity (opacity is an artistic proxy of optical depth)
            ("D", 66900.0, 74510.0, "#6f6558", 0.04),
            ("C", 74658.0, 92000.0, "#8a7c68", 0.22),
            ("B", 92000.0, 117580.0, "#d8c7a4", 0.92),
            ("Cassini Division", 117580.0, 122170.0, "#5b5246", 0.06),
            ("A", 122170.0, 136775.0, "#c4b393", 0.62),
        ],
        "moons": {
            "mimas": {"radius_km": 198.2, "a_km": 185540.0, "period_d": 0.942, "color": "#bdbdbd"},
            "enceladus": {"radius_km": 252.1, "a_km": 238040.0, "period_d": 1.370, "color": "#f2f6fa"},
            "titan": {"radius_km": 2574.7, "a_km": 1221870.0, "period_d": 15.945, "color": "#d9a85b"},
        },
    }
}

CLAIMS = [
    FactualClaim(id="saturn.equatorial_radius", statement="Saturn's equatorial radius is about 60,268 km.",
                 value=60268.0, unit="km", source_ids=["nssdc-saturn"], verified=True),
    FactualClaim(id="saturn.polar_radius", statement="Saturn's polar radius is about 54,364 km.",
                 value=54364.0, unit="km", source_ids=["nssdc-saturn"], verified=True),
    FactualClaim(id="saturn.obliquity", statement="Saturn's axis is tilted about 26.7 degrees.",
                 value=26.73, unit="deg", source_ids=["nssdc-saturn"], verified=True),
    FactualClaim(id="saturn.rotation", statement="A day on Saturn lasts about 10.7 hours.",
                 value=10.656, unit="h", source_ids=["nssdc-saturn"], verified=True),
    FactualClaim(id="saturn.main_rings_extent", statement="The main rings extend to about 136,775 km from the centre.",
                 value=136775.0, unit="km", source_ids=["nssdc-saturn-rings"], verified=True),
    FactualClaim(id="saturn.cassini_division", statement="The Cassini Division separates the A and B rings.",
                 source_ids=["nssdc-saturn-rings"], verified=True),
    FactualClaim(id="saturn.enceladus_radius", statement="Enceladus' mean radius is about 252 km.",
                 value=252.1, unit="km", source_ids=["nssdc-saturn-moons"], verified=True),
    FactualClaim(id="saturn.enceladus_jets",
                 statement="Jets of water vapour and icy particles escape from fractures in Enceladus' crust, "
                           "fed by a global ocean beneath the ice.", source_ids=["nasa-enceladus"], verified=True),
    FactualClaim(id="saturn.titan_radius", statement="Titan's radius is about 2,575 km.",
                 value=2574.7, unit="km", source_ids=["nssdc-saturn-moons"], verified=True),
]


# --------------------------------------------------------------------------- reference textures
# Image maps used instead of procedural looks when available. Every entry carries an explicit
# licence and credit (rendered in the end credits); the pipeline refuses unlicensed images.
# Solar System Scope maps are CC BY 4.0 and derived from NASA mission imagery (Cassini for Saturn).
_SSS = "https://www.solarsystemscope.com/textures/download/"
_SSS_PAGE = "https://www.solarsystemscope.com/textures/"
_SSS_CREDIT = "Solar System Scope (INOVE), based on NASA/JPL mission imagery"

# Verified copies are mirrored into ./assets (CC BY 4.0 allows redistribution with attribution) by
# `ias assets mirror` and pinned here; upstream files have been seen to change between downloads.
_ASSETS = Path(__file__).parent / "assets"
_PJ = "https://assets.science.nasa.gov/content/dam/science/psd/photojournal/pia"
_JPL_POLICY = "JPL Image Use Policy (any purpose, with credit)"
_CASSINI_CREDIT = "NASA/JPL-Caltech/Space Science Institute (Cassini ISS)"
_PINNED = {  # mirrored by the mirror-assets workflow, run 48036473373 (2026-12-08)
    "2k_saturn.jpg": "54a900ca9bf7ab62e70f862852759abdf342e6d6436a95a2fe9ebdb6bcd3bbac",  # 2048x1024
    "8k_saturn.jpg": "0d39a4a490c87c3edabe00a3881a29bb3418364178c79c534fe0986e97e09853",  # 4096x2048 as served
    "2k_saturn_ring_alpha.png": "4b0644b2f3ef259fd0bfaedd9dc52f9e7d9738f65f50363e8c4dd19f650d7334",  # 2048x125 RGBA
    # mirror-assets runs 48242762332, 48242915168 (2026-12-09); NASA maps downscaled to 4096 px wide on mirror
    "mimas_pia14926.jpg": "ba5ab17bb090ade93bdf05d33c5b56b2ad087a0c1ece5f5e99cc045e803a693c",  # 4096x2048
    "enceladus_pia14937_unannotated.jpg": "854485e124c52555c211cc1bd7d8579c148b0ee69880ffac74732a41e516a8a7",  # 4096x2048
    "8k_stars_milky_way.jpg": "1fd005ddd6d53364cc5106e0121b83fd3bca236b1503f6b51f5501d9d51eafaf",  # 8192x4096
}

TEXTURES = {
    "saturn": {
        "globe": {res: ExternalAsset(id=f"saturn-globe-{res}", url=f"{_SSS}{res}_saturn.jpg", license="CC BY 4.0",
                                     credit=_SSS_CREDIT, source_url=_SSS_PAGE,
                                     notes="equirectangular colour map", sha256=_PINNED.get(f"{res}_saturn.jpg", ""),
                                     mirror_path=str(_ASSETS / f"{res}_saturn.jpg"))
                  for res in ("2k", "8k")},
        "rings": ExternalAsset(id="saturn-rings", url=f"{_SSS}2k_saturn_ring_alpha.png", license="CC BY 4.0",
                               credit=_SSS_CREDIT, source_url=_SSS_PAGE,
                               notes="radial colour + opacity strip; mapped C-ring inner edge to A-ring outer edge",
                               sha256=_PINNED.get("2k_saturn_ring_alpha.png", ""),
                               mirror_path=str(_ASSETS / "2k_saturn_ring_alpha.png")),
        # radial extent the ring strip is mapped to (km): C-ring inner edge -> A-ring outer edge
        "rings_extent_km": (74658.0, 136775.0),
    },
    # Cassini ISS global mosaics (simple cylindrical), downscaled on mirror. JPL image use policy:
    # any purpose, credit required, no implied endorsement.
    "mimas": {"globe": {"2k": ExternalAsset(
        id="mimas-globe", url=f"{_PJ}/pia14/pia14926/PIA14926.jpg", license=_JPL_POLICY, credit=_CASSINI_CREDIT,
        source_url="https://science.nasa.gov/resource/map-of-mimas-june-2012-unannotated",
        notes="Cassini ISS global map of Mimas (PIA14926), equidistant projection", max_width=4096,
        sha256=_PINNED.get("mimas_pia14926.jpg", ""), mirror_path=str(_ASSETS / "mimas_pia14926.jpg"))}},
    "enceladus": {"globe": {"2k": ExternalAsset(
        id="enceladus-globe", url="https://assets.science.nasa.gov/content/dam/science/psd/solar/2023/09/i/IMG004782-2.jpg",
        license=_JPL_POLICY, credit=_CASSINI_CREDIT,
        source_url="https://science.nasa.gov/resource/map-of-enceladus-december-2011-unannotated",
        notes="Cassini ISS global map of Enceladus (PIA14937), equidistant projection", max_width=4096,
        sha256=_PINNED.get("enceladus_pia14937_unannotated.jpg", ""), mirror_path=str(_ASSETS / "enceladus_pia14937_unannotated.jpg"))}},
}

# Background sky: the whole celestial sphere (stars + Milky Way) as an equirect map.
SKY = ExternalAsset(id="stars-milky-way", url=f"{_SSS}8k_stars_milky_way.jpg", license="CC BY 4.0",
                    credit=_SSS_CREDIT, source_url=_SSS_PAGE, notes="equirect celestial sphere, stars and Milky Way",
                    sha256=_PINNED.get("8k_stars_milky_way.jpg", ""), mirror_path=str(_ASSETS / "8k_stars_milky_way.jpg"))
