#!/usr/bin/env python3
"""Generate gitex_patch.rq, gitex_expected_counts.txt and README.md. Does not touch Fuseki."""
from __future__ import annotations

import os
import uuid
from pathlib import Path

from rdflib import Graph, URIRef

OUT = Path(os.environ.get("GITEX_OUT_DIR") or Path(__file__).resolve().parent)
AFTER16 = Path(os.environ["GRAPH_NT"]) if os.environ.get("GRAPH_NT") else None

BASE = "https://teamsbalkans.teamof.top/entity/"
RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#type"
SCHEMA = "https://schema.org/"
ONT = "https://teamsbalkans.teamof.top/ontology/"
DCT = "http://purl.org/dc/terms/"
XSD = "http://www.w3.org/2001/XMLSchema#"


def iri(slug: str) -> str:
    return BASE + slug


def uid(slug: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, iri(slug)))


def u(s: str) -> str:
    return f"<{s}>"


def lit(text: str, lang: str | None = None, typ: str | None = None) -> str:
    esc = text.replace("\\", "\\\\").replace('"', '\\"')
    if lang:
        return f'"{esc}"@{lang}'
    if typ:
        return f'"{esc}"^^{u(typ)}'
    return f'"{esc}"'


def t(s, p, o) -> str:
    return f"{s} {p} {o} ."


def typ(s, *types):
    return [t(s, u(RDF), u(tp)) for tp in types]


def ids(s, slug):
    ident = uid(slug)
    return [
        t(s, u(SCHEMA + "identifier"), lit(ident)),
        t(s, u(ONT + "uuid"), lit(ident)),
    ]


# --- existing subjects ---
EV = u(iri("event_2027_05_gitex_ai_serbia"))
EXPO_LOC = u(iri("loc_expo_2027_complex_belgrade"))
EXPO_EV = u(iri("event_2027_specialised_expo_belgrade"))
PKS = u(iri("org_privredna_komora_srbije"))
GITEX = u(iri("org_gitex_global"))
AIR = u(iri("org_air_serbia"))
PETER = u(iri("person_peter_brady"))
HALA5 = u(iri("loc_beogradski_sajam_hala_5"))
BELGRADE = u(iri("loc_belgrade"))
BLIC = u(iri("doc_blic_interview_peter_brady_gitex_serbia_2027"))

# --- new slugs ---
SLUGS = {
    "loc": "loc_beogradski_sajam",
    "ind": "org_ind_events_fze",
    "dwtc": "org_dwtc",
    "kaoun": "org_kaoun_international",
    "informa": "org_informa",
    "aik": "org_aikbank",
    "algo": "org_algotech",
    "viai": "org_viai_doo_beograd",
    "blade": "product_blade_asi",
    "seeup": "org_see_up",
    "polish": "org_polish_chamber_of_digital_economy",
    "bhag": "org_bhag_digital",
    "integra": "org_integra_city",
    "neto": "org_netokracija",
    "cafe": "org_startup_cafe",
    "skopje": "org_startup_club_skopje",
    "rec": "org_the_recursive",
    "aries": "org_aries",
    "arice": "org_arice",
    "europol": "org_europol",
    "fedex": "org_fedex",
    "mup": "org_mup_hrvatske",
    "jiri": "person_jiri_marek",
    "dusan": "person_dusan_obradovic",
    "trixie": "person_trixie_lohmirmand",
    "petar": "person_petar_jovanovic",
    "vasa": "person_vasa_segrt",
    "bakoc": "person_aleksandar_bakoc",
    "bojana": "person_bojana_licina",
    "sileris": "person_edvardas_sileris",
    "wiehe": "person_arnaud_wiehe",
    "grguric": "person_renato_grguric",
    "see100": "event_2027_05_gitex_see_100",
    "fintech": "event_2027_05_gitex_see_fintech",
    "ro_pav": "event_2027_05_gitex_romania_pavilion",
    "doc_bizlife": "doc_gitexbelgrade_bizlife_peter_brady",
    "doc_launch": "doc_gitexbelgrade_launch_2025",
    "doc_air": "doc_gitexbelgrade_air_serbia",
    "doc_see100": "doc_gitexbelgrade_see_100",
    "doc_blade": "doc_theblade_ai",
    "doc_ind": "doc_informa_ind_jv_2026",
    "doc_ro": "doc_startupcafe_romania_pavilion_2026",
    "doc_aries": "doc_aries_tm_ppe_2027",
    "doc_cw": "doc_companywall_viai",
    "doc_nbs": "doc_nbs_aikbank",
    "doc_algo": "doc_algotech_rs",
    "doc_home": "doc_gitexbelgrade_home",
    "doc_tr": "doc_gitexbelgrade_integra_turkiye",
}

N = {k: u(iri(v)) for k, v in SLUGS.items()}

ORG_TYPES = [SCHEMA + "Organization", ONT + "Organization"]
PERSON_TYPES = [SCHEMA + "Person", ONT + "Person"]
PLACE_TYPES = [SCHEMA + "Place", ONT + "Place"]
EVENT_TYPES = [SCHEMA + "Event", ONT + "Event", SCHEMA + "BusinessEvent"]
DOC_TYPES = [ONT + "DocumentDescriptor"]


def entity_base(slug_key, types, *extra):
    s = N[slug_key]
    slug = SLUGS[slug_key]
    rows = typ(s, *types) + list(extra) + ids(s, slug)
    return rows


def doc_node(key, name, url, date=None, lang="en"):
    s = N[key]
    rows = typ(s, *DOC_TYPES)
    rows.append(t(s, u(SCHEMA + "name"), lit(name, lang)))
    rows.append(t(s, u(SCHEMA + "headline"), lit(name, lang)))
    rows.append(t(s, u(SCHEMA + "url"), u(url)))
    rows.append(t(s, u(ONT + "accessPolicy"), u(ONT + "Public")))
    rows.append(t(s, u(ONT + "docType"), u(ONT + "Digital")))
    if date:
        if "T" in date:
            rows.append(t(s, u(SCHEMA + "datePublished"), lit(date, typ=XSD + "dateTime")))
        else:
            rows.append(t(s, u(SCHEMA + "datePublished"), lit(date, typ=XSD + "date")))
    rows += ids(s, SLUGS[key])
    return rows


def source(s, *doc_keys):
    return [t(s, u(DCT + "source"), N[k]) for k in doc_keys]


# ---------------- DELETE ----------------
OLD_EVENT_DESC = (
    "Inaugural Southeast Europe edition of global technology platform GITEX, held in Belgrade "
    "in late May 2027 alongside EXPO 2027. Bringing international investors from the US, Europe, "
    "and Asia to connect with Serbian and Balkan startups, focusing on AI infrastructure, computing "
    "power, data centers, energy, cybersecurity, quantum technologies, and robotics."
)
NEW_EVENT_DESC = (
    "Official technology and business event of EXPO 2027 Belgrade, taking place 25–27 May 2027 "
    "at Belgrade Fair (Beogradski sajam). Hosted by the Chamber of Commerce and Industry of Serbia "
    "and organised by inD Events FZE, as part of the GITEX global tech and AI network. Connects "
    "enterprises, startups, investors and government leaders from Southeast Europe and international "
    "markets, with programmes including SEE 100 and SEE Fintech."
)
OLD_PETER_DESC = (
    "Executive representing global tech platform GITEX, spearheading the expansion of GITEX AI "
    "to Serbia and Southeast Europe in 2027."
)
NEW_PETER_DESC = (
    "Associate Vice President, Exhibitions, at inD Events FZE; leads GITEX AI Belgrade and the "
    "expansion of the GITEX platform to Serbia and Southeast Europe."
)
OLD_AIR_DESC = (
    "National flag carrier of the Republic of Serbia, official strategic airline partner for "
    "GITEX AI Serbia 2027."
)
NEW_AIR_DESC = (
    "National flag carrier of the Republic of Serbia, official strategic airline partner for "
    "GITEX AI Belgrade 2027. One of four airline partners of GITEX worldwide, and the only one "
    "in Southeast Europe."
)

deletes = [
    t(EV, u(SCHEMA + "name"), lit("GITEX AI Serbia 2027", "en")),
    t(EV, u(SCHEMA + "startDate"), lit("2027-05-24", typ=XSD + "date")),
    t(EV, u(SCHEMA + "location"), EXPO_LOC),
    t(EV, u(SCHEMA + "description"), lit(OLD_EVENT_DESC, "en")),
    t(PETER, u(SCHEMA + "jobTitle"), lit("GITEX Executive / Platform Representative", "en")),
    t(PETER, u(SCHEMA + "worksFor"), GITEX),
    t(PETER, u(SCHEMA + "description"), lit(OLD_PETER_DESC, "en")),
    t(HALA5, u(SCHEMA + "containedInPlace"), BELGRADE),
    t(AIR, u(SCHEMA + "description"), lit(OLD_AIR_DESC, "en")),
]

# ---------------- INSERT: event fixes + place ----------------
inserts = []

# Event updates
inserts += [
    t(EV, u(SCHEMA + "name"), lit("GITEX AI Belgrade 2027", "en")),
    t(EV, u(SCHEMA + "alternateName"), lit("GITEX AI Serbia 2027", "en")),
    t(EV, u(SCHEMA + "alternateName"), lit("GITEX AI BELGRADE", "en")),
    t(EV, u(SCHEMA + "startDate"), lit("2027-05-25", typ=XSD + "date")),
    t(EV, u(SCHEMA + "location"), N["loc"]),
    t(EV, u(SCHEMA + "description"), lit(NEW_EVENT_DESC, "en")),
    t(EV, u(SCHEMA + "url"), u("https://www.gitexbelgrade.com/")),
    t(EV, u(SCHEMA + "organizer"), N["ind"]),
    t(EV, u(SCHEMA + "partner"), N["seeup"]),
    t(EV, u(SCHEMA + "partner"), N["polish"]),
    t(EV, u(SCHEMA + "partner"), N["aik"]),
    t(EV, u(SCHEMA + "attendee"), N["blade"]),
    t(EV, u(SCHEMA + "attendee"), N["algo"]),
    t(EV, u(SCHEMA + "attendee"), N["bhag"]),
    t(EV, u(SCHEMA + "attendee"), N["integra"]),
    t(EV, u(SCHEMA + "subEvent"), N["see100"]),
    t(EV, u(SCHEMA + "subEvent"), N["ro_pav"]),
    t(EV, u(ONT + "hasCommunityPartner"), N["neto"]),
    t(EV, u(ONT + "hasCommunityPartner"), N["cafe"]),
    t(EV, u(ONT + "hasCommunityPartner"), N["skopje"]),
    t(EV, u(ONT + "hasCommunityPartner"), N["rec"]),
]
inserts += source(EV, "doc_bizlife", "doc_launch", "doc_air", "doc_see100", "doc_home")
# keep existing dcterms:source to Blic (not deleted)

# Place: Belgrade Fair
inserts += typ(N["loc"], *PLACE_TYPES)
inserts += [
    t(N["loc"], u(SCHEMA + "name"), lit("Belgrade Fair", "en")),
    t(N["loc"], u(SCHEMA + "name"), lit("Beogradski sajam", "sr-Latn")),
    t(N["loc"], u(SCHEMA + "alternateName"), lit("Belgrade Fair Exhibition Complex", "en")),
    t(N["loc"], u(SCHEMA + "containedInPlace"), BELGRADE),
    t(N["loc"], u(SCHEMA + "address"), lit("Bulevar vojvode Mišića 14, Beograd", "sr-Latn")),
    t(N["loc"], u(ONT + "city"), lit("Belgrade", "en")),
    t(N["loc"], u(ONT + "country"), lit("Serbia", "en")),
]
inserts += ids(N["loc"], SLUGS["loc"])
inserts += source(N["loc"], "doc_launch", "doc_air")
# hala_5 now contained in the fair complex (complex itself is in Belgrade)
inserts.append(t(HALA5, u(SCHEMA + "containedInPlace"), N["loc"]))

# Peter Brady
inserts += [
    t(PETER, u(SCHEMA + "jobTitle"), lit("Associate Vice President, Exhibitions", "en")),
    t(PETER, u(SCHEMA + "worksFor"), N["ind"]),
    t(PETER, u(SCHEMA + "description"), lit(NEW_PETER_DESC, "en")),
]
inserts += source(PETER, "doc_bizlife")

# Air Serbia description refresh
inserts.append(t(AIR, u(SCHEMA + "description"), lit(NEW_AIR_DESC, "en")))
inserts += source(AIR, "doc_air")

# ---------------- documents ----------------
inserts += doc_node(
    "doc_bizlife",
    "BIZLife Interview Questions - Peter Brady, Associate Vice President, Exhibitions, inD",
    "https://www.gitexbelgrade.com/bizlife-interview-questions-peter-brady-associate-vice-president-exhibitions-ind",
    "2026-08-17",
)
inserts += doc_node(
    "doc_launch",
    "Global Tech Economy Ushers in GITEX Serbia as Southeast Europe Outruns the World in Tech and AI Ambition",
    "https://www.gitexbelgrade.com/global-tech-economy-ushers-in-gitex-serbia-as-southeast-europe-outruns-the-world-in-tech-and-ai-ambition",
    "2025-10-13",
)
inserts += doc_node(
    "doc_air",
    "GITEX AI Belgrade and Air Serbia join forces to connect Southeast Europe with the global tech economy",
    "https://www.gitexbelgrade.com/gitex-ai-belgrade-and-air-serbia-join-forces-to-connect-southeast-europe-with-the-global-tech-economy",
    "2026-10-02",
)
inserts += doc_node(
    "doc_see100",
    "Southeast Europe’s top 100 startups gear up to join the world’s biggest tech and AI network",
    "https://www.gitexbelgrade.com/southeast-europes-top-100-startups-gear-up-to-join-the-worlds-biggest-tech-and-ai-network",
    "2026-10-05",
)
inserts += doc_node(
    "doc_blade",
    "BLADE ASI (Autonomous Security Intelligence) — official site",
    "https://theblade.ai/",
)
inserts += doc_node(
    "doc_ind",
    "Informa and DWTC Confirm Partnership Agreement to Create inD, a New Leader in B2B Live Events",
    "https://ind-group.com/informa-dwtc-confirm-partnership-agreement-create-ind-new-leader-b2b-live-events/",
    "2026-01-20",
)
inserts += doc_node(
    "doc_ro",
    "Evenimentul GITEX AI ajunge în Serbia, în 2027. România va avea loc dedicat",
    "https://startupcafe.ro/eveniment-gitex-ai-serbia-2027-romania-loc-dedicat-105363",
    "2026-08-19",
    lang="ro",
)
inserts += doc_node(
    "doc_aries",
    "2027 PPE EVENT CALENDAR | ARIES-TM",
    "https://www.aries-tm.ro/en/2027-ppe-event-calendar-aries-tm/",
    "2026-10-22",
)
inserts += doc_node(
    "doc_cw",
    "VIAI d.o.o. — CompanyWall business registry card",
    "https://www.companywall.rs/firma/viai-doo/MMxBlEZbC",
)
inserts += doc_node(
    "doc_nbs",
    "AikBank akcionarsko društvo Beograd — National Bank of Serbia public record",
    "https://webappcenter.nbs.rs/WebApp/FinInstBank/LegalEntityFinInstitution/Details?id=dc7ae43e-0cb1-4aca-8b08-f83ed1e42281",
)
inserts += doc_node(
    "doc_algo",
    "O nama — Algotech",
    "https://www.algotech.rs/o-nama/",
)
inserts += doc_node(
    "doc_home",
    "GITEX AI Belgrade — official homepage",
    "https://www.gitexbelgrade.com/home",
)
inserts += doc_node(
    "doc_tr",
    "Minister Kacır charts Türkiye’s next phase of technology growth at GITEX AI Türkiye",
    "https://www.gitexbelgrade.com/minister-kacr-charts-trkiyes-next-phase-of-technology-growth-at-gitex-ai-trkiye",
    "2026-09-08",
)

# ---------------- orgs ----------------
# inD
inserts += typ(N["ind"], *ORG_TYPES)
inserts += [
    t(N["ind"], u(SCHEMA + "name"), lit("inD Events FZE", "en")),
    t(N["ind"], u(SCHEMA + "alternateName"), lit("inD", "en")),
    t(N["ind"], u(SCHEMA + "url"), u("https://ind-group.com/")),
    t(N["ind"], u(SCHEMA + "legalName"), lit("inD Events FZE", "en")),
    t(N["ind"], u(SCHEMA + "address"), lit("Dubai International Convention and Exhibition Centre, Sheikh Zayed Road, Convention Gate, P.O. Box 9292, Dubai, UAE", "en")),
    t(N["ind"], u(ONT + "country"), lit("United Arab Emirates", "en")),
    t(N["ind"], u(ONT + "city"), lit("Dubai", "en")),
    t(N["ind"], u(SCHEMA + "description"), lit(
        "B2B live-events joint venture of Informa Group PLC (52%) and Dubai World Trade Centre (48%), "
        "created by agreement dated 20 January 2026 (first announced March 2025). Pronounced “indee”. "
        "Legal organiser and website owner of GITEX AI Belgrade; contracts for events after September 2026 "
        "are issued under inD Events FZE. Headquartered in Dubai. Portfolio includes GITEX, Gulfood, WHX, "
        "Dubai Airshow and GISEC. A subsidiary of Informa PLC for accounting consolidation.",
        "en",
    )),
]
inserts += ids(N["ind"], SLUGS["ind"])
inserts += source(N["ind"], "doc_ind", "doc_air", "doc_bizlife")

# DWTC
inserts += typ(N["dwtc"], *ORG_TYPES)
inserts += [
    t(N["dwtc"], u(SCHEMA + "name"), lit("Dubai World Trade Centre", "en")),
    t(N["dwtc"], u(SCHEMA + "alternateName"), lit("DWTC", "en")),
    t(N["dwtc"], u(SCHEMA + "url"), u("https://www.dwtc.com/")),
    t(N["dwtc"], u(ONT + "country"), lit("United Arab Emirates", "en")),
    t(N["dwtc"], u(ONT + "city"), lit("Dubai", "en")),
    t(N["dwtc"], u(SCHEMA + "description"), lit(
        "UAE events venue and business enabler. Co-owner (48%) of the inD Events FZE joint venture with "
        "Informa. Named, with KAOUN International, as organiser of GITEX SERBIA – EXPO Edition in the "
        "October 2025 launch announcement.",
        "en",
    )),
]
inserts += ids(N["dwtc"], SLUGS["dwtc"])
inserts += source(N["dwtc"], "doc_ind", "doc_launch")

# KAOUN
inserts += typ(N["kaoun"], *ORG_TYPES)
inserts += [
    t(N["kaoun"], u(SCHEMA + "name"), lit("KAOUN International", "en")),
    t(N["kaoun"], u(SCHEMA + "alternateName"), lit("Kaoun International FZE", "en")),
    t(N["kaoun"], u(ONT + "country"), lit("United Arab Emirates", "en")),
    t(N["kaoun"], u(ONT + "city"), lit("Dubai", "en")),
    t(N["kaoun"], u(SCHEMA + "description"), lit(
        "International events company set up in 2022 (the name comes from the Arabic for “universe”), "
        "led by CEO Trixie LohMirmand. Organised GITEX editions internationally and was named, with DWTC, "
        "as organiser of the October 2025 GITEX Serbia launch. Older official texts call it a wholly owned "
        "subsidiary of DWTC; a May 2026 translation of GITEX organiser terms describes it as wholly owned "
        "by inD Events FZE. Current parent is therefore uncertain and is not recorded as a formal "
        "parentOrganization triple.",
        "en",
    )),
]
inserts += ids(N["kaoun"], SLUGS["kaoun"])
inserts += source(N["kaoun"], "doc_launch", "doc_ind")

# Informa
inserts += typ(N["informa"], *ORG_TYPES)
inserts += [
    t(N["informa"], u(SCHEMA + "name"), lit("Informa Group PLC", "en")),
    t(N["informa"], u(SCHEMA + "alternateName"), lit("Informa", "en")),
    t(N["informa"], u(SCHEMA + "url"), u("https://www.informa.com/")),
    t(N["informa"], u(SCHEMA + "description"), lit(
        "International B2B events, digital services and academic markets group, listed on the London "
        "Stock Exchange. Majority partner (52%) in inD Events FZE with Dubai World Trade Centre (48%), "
        "agreement dated 20 January 2026. inD is fully consolidated within the Informa Group.",
        "en",
    )),
]
inserts += ids(N["informa"], SLUGS["informa"])
inserts += source(N["informa"], "doc_ind")

# AikBank
inserts += typ(N["aik"], *ORG_TYPES)
inserts += [
    t(N["aik"], u(SCHEMA + "name"), lit("AikBank", "en")),
    t(N["aik"], u(SCHEMA + "legalName"), lit("AikBank akcionarsko društvo Beograd", "sr-Latn")),
    t(N["aik"], u(SCHEMA + "alternateName"), lit("AikBank ad Beograd", "sr-Latn")),
    t(N["aik"], u(SCHEMA + "alternateName"), lit("AIK Banka", "sr-Latn")),
    t(N["aik"], u(SCHEMA + "alternateName"), lit("AiKBank", "en")),
    t(N["aik"], u(SCHEMA + "url"), u("https://www.aikbank.rs/")),
    t(N["aik"], u(SCHEMA + "taxID"), lit("100618836")),
    t(N["aik"], u(SCHEMA + "address"), lit("Bulevar Arsenija Čarnojevića 59a, 11070 Belgrade (Novi Beograd)", "sr-Latn")),
    t(N["aik"], u(ONT + "country"), lit("Serbia", "en")),
    t(N["aik"], u(ONT + "city"), lit("Belgrade", "en")),
    t(N["aik"], u(SCHEMA + "description"), lit(
        "Largest privately owned domestic bank in Serbia (systemic bank). Legal name AikBank akcionarsko "
        "društvo Beograd; abbreviated AikBank ad Beograd. Formerly Agroindustrijsko komercijalna banka "
        "“AIK Banka” a.d. Beograd; the name and registered seat were changed on 28 March 2025 (legal effect "
        "29 March 2025). Matični broj 06876366, PIB 100618836 (National Bank of Serbia public register). "
        "Part of AikGroup. Powers the SEE Fintech category at GITEX AI Belgrade 2027 (spelled AiKBank / "
        "AikBank on GITEX pages).",
        "en",
    )),
]
inserts += ids(N["aik"], SLUGS["aik"])
inserts += source(N["aik"], "doc_nbs", "doc_see100")

# Algotech
inserts += typ(N["algo"], *ORG_TYPES)
inserts += [
    t(N["algo"], u(SCHEMA + "name"), lit("Algotech", "en")),
    t(N["algo"], u(SCHEMA + "legalName"), lit("Algotech d.o.o. Beograd", "sr-Latn")),
    t(N["algo"], u(SCHEMA + "url"), u("https://www.algotech.rs/")),
    t(N["algo"], u(SCHEMA + "foundingDate"), lit("1992", typ=XSD + "gYear")),
    t(N["algo"], u(SCHEMA + "address"), lit("Tošin bunar 272A, 4. sprat, 11070 Beograd", "sr-Latn")),
    t(N["algo"], u(ONT + "country"), lit("Serbia", "en")),
    t(N["algo"], u(ONT + "city"), lit("Belgrade", "en")),
    t(N["algo"], u(SCHEMA + "founder"), N["bakoc"]),
    t(N["algo"], u(SCHEMA + "description"), lit(
        "Regional ICT company founded in Serbia in 1992, exhibiting at GITEX AI Belgrade 2027 to mark "
        "its 35th anniversary. Offers AI voicebots and chatbots, contact centres, sentiment analysis, "
        "automation, networking, security, audiovisual and data intelligence. Official site lists operations "
        "in Serbia and several other European countries; the exhibitor of record is Algotech d.o.o. Beograd, "
        "not the Romanian or Czech sister companies.",
        "en",
    )),
]
inserts += ids(N["algo"], SLUGS["algo"])
inserts += source(N["algo"], "doc_algo")

# VIAI
inserts += typ(N["viai"], *ORG_TYPES)
inserts += [
    t(N["viai"], u(SCHEMA + "name"), lit("VIAI d.o.o. Beograd", "sr-Latn")),
    t(N["viai"], u(SCHEMA + "legalName"), lit("VIAI d.o.o. Beograd", "sr-Latn")),
    t(N["viai"], u(SCHEMA + "alternateName"), lit("VIAI", "en")),
    t(N["viai"], u(SCHEMA + "brand"), N["blade"]),
    t(N["viai"], u(SCHEMA + "taxID"), lit("114392640")),
    t(N["viai"], u(SCHEMA + "foundingDate"), lit("2024-05-30", typ=XSD + "date")),
    t(N["viai"], u(SCHEMA + "address"), lit("Mike Alasa 5A, Stari grad, Beograd", "sr-Latn")),
    t(N["viai"], u(SCHEMA + "sameAs"), u("https://www.linkedin.com/company/viai-d-o-o/")),
    t(N["viai"], u(ONT + "country"), lit("Serbia", "en")),
    t(N["viai"], u(ONT + "city"), lit("Belgrade", "en")),
    t(N["viai"], u(SCHEMA + "description"), lit(
        "Serbian technology company (d.o.o.) registered in Belgrade, Stari Grad, on 30 May 2024. "
        "Matični broj 22016920, PIB 114392640. Legal entity behind the BLADE ASI (Autonomous Security "
        "Intelligence) product; the official product site footer reads “BLADE ASI - VIAI Product” and "
        "links to the company’s LinkedIn page. The domain viai.rs is not used as a public marketing site.",
        "en",
    )),
]
inserts += ids(N["viai"], SLUGS["viai"])
inserts += source(N["viai"], "doc_cw", "doc_blade")

# BLADE product/brand
inserts += typ(N["blade"], SCHEMA + "Product", SCHEMA + "Brand", ONT + "Product")
inserts += [
    t(N["blade"], u(SCHEMA + "name"), lit("BLADE ASI (Autonomous Security Intelligence)", "en")),
    t(N["blade"], u(SCHEMA + "alternateName"), lit("BLADE", "en")),
    t(N["blade"], u(SCHEMA + "alternateName"), lit("BLADE ASI", "en")),
    t(N["blade"], u(SCHEMA + "url"), u("https://theblade.ai/")),
    t(N["blade"], u(SCHEMA + "manufacturer"), N["viai"]),
    t(N["blade"], u(SCHEMA + "brand"), N["blade"]),
    t(N["blade"], u(ONT + "country"), lit("Serbia", "en")),
    t(N["blade"], u(ONT + "city"), lit("Belgrade", "en")),
    t(N["blade"], u(SCHEMA + "description"), lit(
        "Product of VIAI d.o.o. Beograd: a next-generation SIEM analysis / AI-native autonomous security "
        "intelligence platform. It reduces log noise (the company states by up to 99%), detects and predicts "
        "potential threats, and is designed to let SOC teams perform complex investigations in seconds. "
        "Founded as a Belgrade cybersecurity startup in 2024; exhibitor at GITEX AI Belgrade 2027 after a "
        "Supernova All-Stars final at GITEX AI EUROPE 2026 in Berlin. CEO and co-founder: Bojana Ličina.",
        "en",
    )),
]
inserts += ids(N["blade"], SLUGS["blade"])
inserts += source(N["blade"], "doc_blade")

# SEE UP
inserts += typ(N["seeup"], *ORG_TYPES)
inserts += [
    t(N["seeup"], u(SCHEMA + "name"), lit("SEE UP", "en")),
    t(N["seeup"], u(SCHEMA + "alternateName"), lit("SEE UP Accelerator", "en")),
    t(N["seeup"], u(SCHEMA + "description"), lit(
        "Described on the GITEX AI Belgrade site as the first private accelerator in the Balkans. "
        "Ecosystem partner of GITEX AI Belgrade 2027 and a supporting partner of the SEE 100 programme. "
        "Founder and CEO: Dušan Obradović.",
        "en",
    )),
]
inserts += ids(N["seeup"], SLUGS["seeup"])
inserts += source(N["seeup"], "doc_see100")

# Polish Chamber
inserts += typ(N["polish"], *ORG_TYPES)
inserts += [
    t(N["polish"], u(SCHEMA + "name"), lit("Polish Chamber of Digital Economy", "en")),
    t(N["polish"], u(SCHEMA + "alternateName"), lit("Chamber of Digital Economy", "en")),
    t(N["polish"], u(ONT + "country"), lit("Poland", "en")),
    t(N["polish"], u(SCHEMA + "description"), lit(
        "Ecosystem partner of GITEX AI Belgrade 2027, confirmed on the official event homepage "
        "(logo and latest-news ticker).",
        "en",
    )),
]
inserts += ids(N["polish"], SLUGS["polish"])
inserts += source(N["polish"], "doc_home")

# BHAG
inserts += typ(N["bhag"], *ORG_TYPES)
inserts += [
    t(N["bhag"], u(SCHEMA + "name"), lit("BHAG DIGITAL", "en")),
    t(N["bhag"], u(ONT + "country"), lit("United Arab Emirates", "en")),
    t(N["bhag"], u(ONT + "city"), lit("Dubai", "en")),
    t(N["bhag"], u(SCHEMA + "description"), lit(
        "International tech company from Dubai; confirmed a stand at GITEX AI Belgrade 2027 "
        "(official homepage latest-news ticker).",
        "en",
    )),
]
inserts += ids(N["bhag"], SLUGS["bhag"])
inserts += source(N["bhag"], "doc_home")

# INTEGRA CITY
inserts += typ(N["integra"], *ORG_TYPES)
inserts += [
    t(N["integra"], u(SCHEMA + "name"), lit("INTEGRA CITY", "en")),
    t(N["integra"], u(ONT + "country"), lit("United Arab Emirates", "en")),
    t(N["integra"], u(ONT + "city"), lit("Dubai", "en")),
    t(N["integra"], u(SCHEMA + "description"), lit(
        "Dubai-headquartered technology integrator specialising in digital government and smart urban "
        "environments. At GITEX AI Türkiye it signed MoUs to participate at GITEX AI Belgrade "
        "(25–27 May 2027) and GITEX AI Kazakhstan (7–8 June 2027).",
        "en",
    )),
]
inserts += ids(N["integra"], SLUGS["integra"])
inserts += source(N["integra"], "doc_tr")

# Media orgs
inserts += typ(N["neto"], SCHEMA + "Organization", ONT + "Organization", SCHEMA + "NewsMediaOrganization")
inserts += [
    t(N["neto"], u(SCHEMA + "name"), lit("Netokracija", "en")),
    t(N["neto"], u(SCHEMA + "legalName"), lit("NETOKRACIJA d.o.o.", "hr")),
    t(N["neto"], u(SCHEMA + "url"), u("https://www.netokracija.com/")),
    t(N["neto"], u(SCHEMA + "address"), lit("Hinka Wuertha 4, 10000 Zagreb", "hr")),
    t(N["neto"], u(ONT + "country"), lit("Croatia", "en")),
    t(N["neto"], u(ONT + "city"), lit("Zagreb", "en")),
    t(N["neto"], u(SCHEMA + "description"), lit(
        "Leading regional digital-business, startup and marketing magazine for Southeast Europe, "
        "founded in 2009. Legal publisher NETOKRACIJA d.o.o., Zagreb; Serbian edition at netokracija.rs. "
        "SEE 100 supporting partner and media partner of GITEX AI Belgrade 2027.",
        "en",
    )),
]
inserts += ids(N["neto"], SLUGS["neto"])
inserts += source(N["neto"], "doc_see100")

inserts += typ(N["cafe"], SCHEMA + "Organization", ONT + "Organization", SCHEMA + "NewsMediaOrganization")
inserts += [
    t(N["cafe"], u(SCHEMA + "name"), lit("StartupCafe", "en")),
    t(N["cafe"], u(SCHEMA + "alternateName"), lit("Startup Cafe", "en")),
    t(N["cafe"], u(SCHEMA + "url"), u("https://startupcafe.ro/")),
    t(N["cafe"], u(ONT + "country"), lit("Romania", "en")),
    t(N["cafe"], u(SCHEMA + "description"), lit(
        "Romanian news platform for entrepreneurs and startups, covering funding, policy and technology. "
        "SEE 100 supporting partner and media partner of GITEX AI Belgrade 2027.",
        "en",
    )),
]
inserts += ids(N["cafe"], SLUGS["cafe"])
inserts += source(N["cafe"], "doc_see100", "doc_ro")

inserts += typ(N["skopje"], *ORG_TYPES)
inserts += [
    t(N["skopje"], u(SCHEMA + "name"), lit("Startup Club Skopje", "en")),
    t(N["skopje"], u(SCHEMA + "url"), u("https://startupclubskopje.com/")),
    t(N["skopje"], u(SCHEMA + "address"), lit("3rd Macedonian Brigade Blvd 60, Skopje 1000", "en")),
    t(N["skopje"], u(ONT + "country"), lit("North Macedonia", "en")),
    t(N["skopje"], u(ONT + "city"), lit("Skopje", "en")),
    t(N["skopje"], u(SCHEMA + "description"), lit(
        "Skopje startup community and incubator (“where successful startups mentor the next generation”), "
        "with free coworking and founder programmes. SEE 100 supporting partner of GITEX AI Belgrade 2027.",
        "en",
    )),
]
inserts += ids(N["skopje"], SLUGS["skopje"])
inserts += source(N["skopje"], "doc_see100")

inserts += typ(N["rec"], SCHEMA + "Organization", ONT + "Organization", SCHEMA + "NewsMediaOrganization")
inserts += [
    t(N["rec"], u(SCHEMA + "name"), lit("The Recursive", "en")),
    t(N["rec"], u(SCHEMA + "legalName"), lit("RECURSIVE MEDIA AD", "en")),
    t(N["rec"], u(SCHEMA + "alternateName"), lit("РЕКУРСИВ МЕДИЯ", "bg")),
    t(N["rec"], u(SCHEMA + "url"), u("https://www.therecursive.com/")),
    t(N["rec"], u(SCHEMA + "address"), lit("Cherni Vrah Blvd 51, Building 4, Floor 3, Office 307, 1407 Sofia", "en")),
    t(N["rec"], u(ONT + "country"), lit("Bulgaria", "en")),
    t(N["rec"], u(ONT + "city"), lit("Sofia", "en")),
    t(N["rec"], u(SCHEMA + "description"), lit(
        "Independent media and market-intelligence group covering tech and startup ecosystems in Central "
        "and Eastern / Southeast Europe, founded in 2021. Bulgarian legal entity RECURSIVE MEDIA AD, "
        "UIC 206399921, Sofia. SEE 100 supporting partner and media partner of GITEX AI Belgrade 2027.",
        "en",
    )),
]
inserts += ids(N["rec"], SLUGS["rec"])
inserts += source(N["rec"], "doc_see100")

# ARIES / ARICE
inserts += typ(N["aries"], *ORG_TYPES)
inserts += [
    t(N["aries"], u(SCHEMA + "name"), lit("ARIES", "en")),
    t(N["aries"], u(SCHEMA + "legalName"), lit("Asociația Română pentru Industria Electronică și Software", "ro")),
    t(N["aries"], u(SCHEMA + "alternateName"), lit("Romanian Association for the Electronic and Software Industry", "en")),
    t(N["aries"], u(ONT + "country"), lit("Romania", "en")),
    t(N["aries"], u(SCHEMA + "description"), lit(
        "Romanian Association for the Electronic and Software Industry. Together with ARICE, and presented "
        "through Romania IT, it is organising Romania’s national pavilion at GITEX AI Belgrade 2027.",
        "en",
    )),
]
inserts += ids(N["aries"], SLUGS["aries"])
inserts += source(N["aries"], "doc_ro", "doc_aries")

inserts += typ(N["arice"], *ORG_TYPES)
inserts += [
    t(N["arice"], u(SCHEMA + "name"), lit("ARICE", "en")),
    t(N["arice"], u(SCHEMA + "legalName"), lit("Agenția Română pentru Investiții și Comerț Exterior", "ro")),
    t(N["arice"], u(SCHEMA + "alternateName"), lit("Romanian Agency for Investment and Foreign Trade", "en")),
    t(N["arice"], u(ONT + "country"), lit("Romania", "en")),
    t(N["arice"], u(SCHEMA + "description"), lit(
        "Romanian Agency for Investment and Foreign Trade. Together with ARIES, organises Romania’s "
        "national pavilions under the 2027 Export Promotion Program (PPE), including the pavilion at "
        "GITEX AI Belgrade 2027.",
        "en",
    )),
]
inserts += ids(N["arice"], SLUGS["arice"])
inserts += source(N["arice"], "doc_ro", "doc_aries")

# Europol, FedEx, MUP — no link to the Belgrade event
inserts += typ(N["europol"], SCHEMA + "Organization", ONT + "Organization", SCHEMA + "GovernmentOrganization")
inserts += [
    t(N["europol"], u(SCHEMA + "name"), lit("Europol", "en")),
    t(N["europol"], u(SCHEMA + "alternateName"), lit("European Union Agency for Law Enforcement Cooperation", "en")),
    t(N["europol"], u(SCHEMA + "url"), u("https://www.europol.europa.eu/")),
    t(N["europol"], u(ONT + "city"), lit("The Hague", "en")),
    t(N["europol"], u(SCHEMA + "description"), lit(
        "European Union Agency for Law Enforcement Cooperation, The Hague. Includes the European "
        "Cybercrime Centre (EC3).",
        "en",
    )),
]
inserts += ids(N["europol"], SLUGS["europol"])

inserts += typ(N["fedex"], SCHEMA + "Organization", ONT + "Organization", SCHEMA + "Corporation")
inserts += [
    t(N["fedex"], u(SCHEMA + "name"), lit("FedEx", "en")),
    t(N["fedex"], u(SCHEMA + "url"), u("https://www.fedex.com/")),
    t(N["fedex"], u(SCHEMA + "description"), lit("Global courier and logistics company.", "en")),
]
inserts += ids(N["fedex"], SLUGS["fedex"])

inserts += typ(N["mup"], SCHEMA + "Organization", ONT + "Organization", SCHEMA + "GovernmentOrganization")
inserts += [
    t(N["mup"], u(SCHEMA + "name"), lit("Ministry of the Interior of the Republic of Croatia", "en")),
    t(N["mup"], u(SCHEMA + "alternateName"), lit("Ministarstvo unutarnjih poslova Republike Hrvatske", "hr")),
    t(N["mup"], u(SCHEMA + "alternateName"), lit("MUP Hrvatske", "hr")),
    t(N["mup"], u(SCHEMA + "url"), u("https://mup.gov.hr/")),
    t(N["mup"], u(ONT + "country"), lit("Croatia", "en")),
    t(N["mup"], u(SCHEMA + "description"), lit(
        "Croatian Ministry of the Interior. Includes the Criminal Police Directorate and its Cybercrime Unit.",
        "en",
    )),
]
inserts += ids(N["mup"], SLUGS["mup"])

# Fix polish source: remove incorrect launch source if I added it — I added then commented.
# Looking at the code, I did append source(N["polish"], "doc_launch") then commented "I'll remove".
# Need to NOT include that. I'll pop it after... actually I have the append in the code. Let me
# not have added it - I did `inserts += source(N["polish"], "doc_launch")`. I'll filter later or
# leave a homepage-only org without a weak source. I'll remove those two triples after build
# by excluding: I'll fix in a post-step below.

# ---------------- people ----------------
inserts += typ(N["jiri"], *PERSON_TYPES)
inserts += [
    t(N["jiri"], u(SCHEMA + "name"), lit("Jiri Marek", "en")),
    t(N["jiri"], u(SCHEMA + "alternateName"), lit("Jiří Marek", "en")),
    t(N["jiri"], u(SCHEMA + "jobTitle"), lit("CEO", "en")),
    t(N["jiri"], u(SCHEMA + "worksFor"), AIR),
    t(N["jiri"], u(SCHEMA + "description"), lit("Chief Executive Officer of Air Serbia; quoted on the GITEX AI Belgrade airline partnership announced on 1 October 2026.", "en")),
]
inserts += ids(N["jiri"], SLUGS["jiri"])
inserts += source(N["jiri"], "doc_air")

inserts += typ(N["dusan"], *PERSON_TYPES)
inserts += [
    t(N["dusan"], u(SCHEMA + "name"), lit("Dušan Obradović", "sr-Latn")),
    t(N["dusan"], u(SCHEMA + "alternateName"), lit("Dusan Obradovic", "en")),
    t(N["dusan"], u(SCHEMA + "jobTitle"), lit("Founder and CEO", "en")),
    t(N["dusan"], u(SCHEMA + "worksFor"), N["seeup"]),
    t(N["dusan"], u(SCHEMA + "description"), lit("Founder and CEO of SEE UP Accelerator; quoted at the launch of SEE 100 at GITEX AI Belgrade.", "en")),
]
inserts += ids(N["dusan"], SLUGS["dusan"])
inserts += source(N["dusan"], "doc_see100")

inserts += typ(N["trixie"], *PERSON_TYPES)
inserts += [
    t(N["trixie"], u(SCHEMA + "name"), lit("Trixie LohMirmand", "en")),
    t(N["trixie"], u(SCHEMA + "jobTitle"), lit("Executive Vice President, Dubai World Trade Centre", "en")),
    t(N["trixie"], u(SCHEMA + "jobTitle"), lit("CEO of KAOUN International", "en")),
    t(N["trixie"], u(SCHEMA + "jobTitle"), lit("CEO of GITEX", "en")),
    t(N["trixie"], u(SCHEMA + "jobTitle"), lit("Global organiser of GITEX", "en")),
    t(N["trixie"], u(SCHEMA + "worksFor"), N["dwtc"]),
    t(N["trixie"], u(SCHEMA + "worksFor"), N["kaoun"]),
    t(N["trixie"], u(SCHEMA + "description"), lit(
        "Holds concurrent titles as Executive Vice President of Dubai World Trade Centre, CEO of "
        "KAOUN International, and CEO / global organiser of GITEX. Quoted on the October 2025 GITEX "
        "Serbia launch and the October 2026 Air Serbia partnership (greeting the signing from Dubai). "
        "No official source found that styles her as CEO of inD.",
        "en",
    )),
]
inserts += ids(N["trixie"], SLUGS["trixie"])
inserts += source(N["trixie"], "doc_launch", "doc_air")

inserts += typ(N["petar"], *PERSON_TYPES)
inserts += [
    t(N["petar"], u(SCHEMA + "name"), lit("Petar Jovanović", "sr-Latn")),
    t(N["petar"], u(SCHEMA + "alternateName"), lit("Petar Jovanovic", "en")),
    t(N["petar"], u(SCHEMA + "jobTitle"), lit("President of the Executive Board", "en")),
    t(N["petar"], u(SCHEMA + "jobTitle"), lit("CEO", "en")),
    t(N["petar"], u(SCHEMA + "worksFor"), N["aik"]),
    t(N["petar"], u(SCHEMA + "description"), lit(
        "President of the Executive Board (CEO) of AikBank a.d. Beograd. The bank’s organisational chart "
        "of 9 June 2026 uses both titles. The GITEX SEE Fintech prize includes a private session with "
        "the AikBank CEO; official bank pages identify that role as Petar Jovanović.",
        "en",
    )),
]
inserts += ids(N["petar"], SLUGS["petar"])
inserts += source(N["petar"], "doc_nbs")

inserts += typ(N["vasa"], *PERSON_TYPES)
inserts += [
    t(N["vasa"], u(SCHEMA + "name"), lit("Vasa Šegrt", "sr-Latn")),
    t(N["vasa"], u(SCHEMA + "alternateName"), lit("Vasa Segrt", "en")),
    t(N["vasa"], u(SCHEMA + "jobTitle"), lit("CEO", "en")),
    t(N["vasa"], u(SCHEMA + "worksFor"), N["algo"]),
    t(N["vasa"], u(SCHEMA + "description"), lit("CEO of Algotech d.o.o. Beograd (appointed 2022); quoted on Algotech’s participation in GITEX AI Belgrade 2027.", "en")),
]
inserts += ids(N["vasa"], SLUGS["vasa"])
inserts += source(N["vasa"], "doc_algo")

inserts += typ(N["bakoc"], *PERSON_TYPES)
inserts += [
    t(N["bakoc"], u(SCHEMA + "name"), lit("Aleksandar Bakoč", "sr-Latn")),
    t(N["bakoc"], u(SCHEMA + "alternateName"), lit("Aleksandar Bakoc", "en")),
    t(N["bakoc"], u(SCHEMA + "jobTitle"), lit("Founder and President of the Board", "en")),
    t(N["bakoc"], u(SCHEMA + "worksFor"), N["algo"]),
    t(N["bakoc"], u(ONT + "founderOf"), N["algo"]),
    t(N["bakoc"], u(SCHEMA + "description"), lit("Co-founder of Algotech (1992, with Goran Bakoč) and President of the Board; previously CEO until 2022.", "en")),
]
inserts += ids(N["bakoc"], SLUGS["bakoc"])
inserts += source(N["bakoc"], "doc_algo")

inserts += typ(N["bojana"], *PERSON_TYPES)
inserts += [
    t(N["bojana"], u(SCHEMA + "name"), lit("Bojana Ličina", "sr-Latn")),
    t(N["bojana"], u(SCHEMA + "alternateName"), lit("Bojana Licina", "en")),
    t(N["bojana"], u(SCHEMA + "jobTitle"), lit("CEO and Co-founder, BLADE", "en")),
    t(N["bojana"], u(SCHEMA + "worksFor"), N["viai"]),
    t(N["bojana"], u(SCHEMA + "description"), lit(
        "CEO and co-founder of BLADE ASI, the cybersecurity product of VIAI d.o.o. Beograd. Named in the "
        "official GITEX AI Belgrade announcement of BLADE’s show-floor participation in 2027.",
        "en",
    )),
]
inserts += ids(N["bojana"], SLUGS["bojana"])
inserts += source(N["bojana"], "doc_blade")

# Three people: NO link to the Belgrade event
inserts += typ(N["sileris"], *PERSON_TYPES)
inserts += [
    t(N["sileris"], u(SCHEMA + "name"), lit("Edvardas Šileris", "en")),
    t(N["sileris"], u(SCHEMA + "alternateName"), lit("Edvardas Sileris", "en")),
    t(N["sileris"], u(SCHEMA + "jobTitle"), lit("Head of the European Cybercrime Centre", "en")),
    t(N["sileris"], u(SCHEMA + "worksFor"), N["europol"]),
    t(N["sileris"], u(SCHEMA + "description"), lit(
        "Head of Europol’s European Cybercrime Centre (EC3), as stated on Europol’s newsroom "
        "(4 March 2026). Appears on the GITEX AI Belgrade homepage under “Perspectives that move the "
        "region”, but is not recorded here as a confirmed speaker of the 2027 Belgrade event "
        "(the site says Belgrade 2027 speakers will be announced separately).",
        "en",
    )),
]
inserts += ids(N["sileris"], SLUGS["sileris"])
inserts += source(N["sileris"], "doc_home")

inserts += typ(N["wiehe"], *PERSON_TYPES)
inserts += [
    t(N["wiehe"], u(SCHEMA + "name"), lit("Arnaud Wiehe", "en")),
    t(N["wiehe"], u(SCHEMA + "jobTitle"), lit("Managing Director, AI Infosec COE, FedEx, Netherlands", "en")),
    t(N["wiehe"], u(SCHEMA + "worksFor"), N["fedex"]),
    t(N["wiehe"], u(SCHEMA + "description"), lit(
        "Managing Director of the AI Infosec Centre of Excellence at FedEx in the Netherlands "
        "(wording used on the GITEX AI Belgrade homepage). His own site describes the role as "
        "Managing Director of Information Security and AI Governance. Spoke at GITEX AI EUROPE 2026 "
        "in Berlin. Not recorded here as a confirmed speaker of GITEX AI Belgrade 2027.",
        "en",
    )),
]
inserts += ids(N["wiehe"], SLUGS["wiehe"])
inserts += source(N["wiehe"], "doc_home")

inserts += typ(N["grguric"], *PERSON_TYPES)
inserts += [
    t(N["grguric"], u(SCHEMA + "name"), lit("Renato Grgurić", "en")),
    t(N["grguric"], u(SCHEMA + "alternateName"), lit("Renato Grguric", "en")),
    t(N["grguric"], u(SCHEMA + "jobTitle"), lit("Head of the Cybercrime Unit, Criminal Police Directorate", "en")),
    t(N["grguric"], u(SCHEMA + "worksFor"), N["mup"]),
    t(N["grguric"], u(SCHEMA + "description"), lit(
        "Head of the Cybercrime Unit at the Criminal Police Directorate, Ministry of the Interior of "
        "Croatia. Spoke at GITEX AI EUROPE 2026 in Berlin. Appears on the GITEX AI Belgrade homepage "
        "under “Perspectives that move the region”, but is not recorded here as a confirmed speaker "
        "of the 2027 Belgrade event.",
        "en",
    )),
]
inserts += ids(N["grguric"], SLUGS["grguric"])
inserts += source(N["grguric"], "doc_home")

# ---------------- programmes ----------------
SEE100_DESC = (
    "Programme of GITEX AI Belgrade 2027 selecting 100 technology and AI startups from Southeast Europe. "
    "Hosted and sponsored by the Chamber of Commerce and Industry of Serbia, which covers approximately "
    "95% of 2 sqm branded pod rental fees. Includes two curated virtual workshops in March 2027, dedicated "
    "matchmaking (500+ curated meetings), and eligibility for the GITEX Supernova Challenge. Supporting "
    "partners include SEE UP, Netokracija, Startup Cafe, Startup Club Skopje and The Recursive. "
    "Eligible if headquartered or registered in Serbia, Romania, Hungary, Slovenia, Croatia, Bosnia and "
    "Herzegovina, Moldova, Montenegro, Albania, Greece, Bulgaria or North Macedonia, or founded/co-founded "
    "by an entrepreneur from those countries. Applications closed on 27 November 2026, 23:59 Belgrade time. "
    "Apply via Expand North Star: https://innovate.expandnorthstar.com/en/challenges/see100-2027"
)
inserts += typ(N["see100"], *EVENT_TYPES)
inserts += [
    t(N["see100"], u(SCHEMA + "name"), lit("SEE 100", "en")),
    t(N["see100"], u(SCHEMA + "alternateName"), lit("Southeast Europe’s 100 Startups to Watch", "en")),
    t(N["see100"], u(SCHEMA + "url"), u("https://www.gitexbelgrade.com/see100")),
    t(N["see100"], u(SCHEMA + "startDate"), lit("2027-05-25", typ=XSD + "date")),
    t(N["see100"], u(SCHEMA + "endDate"), lit("2027-05-27", typ=XSD + "date")),
    t(N["see100"], u(SCHEMA + "location"), N["loc"]),
    t(N["see100"], u(SCHEMA + "superEvent"), EV),
    t(N["see100"], u(SCHEMA + "subEvent"), N["fintech"]),
    t(N["see100"], u(SCHEMA + "sponsor"), PKS),
    t(N["see100"], u(SCHEMA + "partner"), N["seeup"]),
    t(N["see100"], u(SCHEMA + "description"), lit(SEE100_DESC, "en")),
]
inserts += ids(N["see100"], SLUGS["see100"])
inserts += source(N["see100"], "doc_see100")

FINTECH_DESC = (
    "Dedicated fintech category of SEE 100 at GITEX AI Belgrade 2027, powered by AikBank (also spelled "
    "AiKBank on GITEX pages). One standout finalist receives a one-week technical speedrun with the "
    "bank’s technical team, a private session with the AikBank CEO, and follow-on sponsorship for "
    "international expansion trips in 2027 and 2028."
)
inserts += typ(N["fintech"], *EVENT_TYPES)
inserts += [
    t(N["fintech"], u(SCHEMA + "name"), lit("SEE Fintech – Powered by AikBank", "en")),
    t(N["fintech"], u(SCHEMA + "alternateName"), lit("SEE Fintech – Powered by AiKBank", "en")),
    t(N["fintech"], u(SCHEMA + "startDate"), lit("2027-05-25", typ=XSD + "date")),
    t(N["fintech"], u(SCHEMA + "endDate"), lit("2027-05-27", typ=XSD + "date")),
    t(N["fintech"], u(SCHEMA + "location"), N["loc"]),
    t(N["fintech"], u(SCHEMA + "superEvent"), N["see100"]),
    t(N["fintech"], u(SCHEMA + "sponsor"), N["aik"]),
    t(N["fintech"], u(SCHEMA + "description"), lit(FINTECH_DESC, "en")),
]
inserts += ids(N["fintech"], SLUGS["fintech"])
inserts += source(N["fintech"], "doc_see100")

RO_DESC = (
    "Romania’s national pavilion at the inaugural GITEX AI Belgrade, 25–27 May 2027. Romania was the "
    "first country to sign a national-pavilion partnership, announced after GITEX AI EUROPE 2026 in Berlin. "
    "Organised by ARIES and ARICE, presented through Romania IT. Under the 2027 Export Promotion Program "
    "(PPE) the stand is 100% state-funded; travel and accommodation are 50% co-funded for one participant "
    "per exhibitor, within a cap. No exhibitor list has been published yet."
)
inserts += typ(N["ro_pav"], SCHEMA + "Event", ONT + "Event", SCHEMA + "ExhibitionEvent")
inserts += [
    t(N["ro_pav"], u(SCHEMA + "name"), lit("Romania national pavilion at GITEX AI Belgrade 2027", "en")),
    t(N["ro_pav"], u(SCHEMA + "startDate"), lit("2027-05-25", typ=XSD + "date")),
    t(N["ro_pav"], u(SCHEMA + "endDate"), lit("2027-05-27", typ=XSD + "date")),
    t(N["ro_pav"], u(SCHEMA + "location"), N["loc"]),
    t(N["ro_pav"], u(SCHEMA + "superEvent"), EV),
    t(N["ro_pav"], u(SCHEMA + "organizer"), N["aries"]),
    t(N["ro_pav"], u(SCHEMA + "organizer"), N["arice"]),
    t(N["ro_pav"], u(SCHEMA + "description"), lit(RO_DESC, "en")),
]
inserts += ids(N["ro_pav"], SLUGS["ro_pav"])
inserts += source(N["ro_pav"], "doc_ro", "doc_aries")

# community partner inverses
for key in ("neto", "cafe", "skopje", "rec"):
    inserts.append(t(N[key], u(ONT + "communityPartnerOf"), EV))

# Drop incorrect polish->launch source if present
inserts = [row for row in inserts if not (
    row.startswith(str(N["polish"])) and "doc_gitexbelgrade_launch_2025" in row and "source" in row
)]

# Deduplicate while preserving order
seen = set()
inserts_uniq = []
for row in inserts:
    if row not in seen:
        seen.add(row)
        inserts_uniq.append(row)
inserts = inserts_uniq

deletes_uniq = []
seen_d = set()
for row in deletes:
    if row not in seen_d:
        seen_d.add(row)
        deletes_uniq.append(row)
deletes = deletes_uniq


def block(rows: list[str]) -> str:
    return "\n".join(rows) + "\n"


header = """# gitex_patch.rq
# PeopleBalkans SPARQL UPDATE for GITEX AI Belgrade 2027.
# PREPARED ONLY — do not apply until the user explicitly agrees.
# Only DELETE DATA / INSERT DATA. Re-running the delete of missing triples is a no-op;
# re-inserting existing triples is idempotent on Fuseki.
# Language tags and xsd types follow existing graph conventions.
# Institutional host of the event (PKS) is kept as schema:partner and stated in the
# event description: pb:hasHost in this graph is used for *people* who host/emcee events,
# not for institutional hosts, so it is not used here.
# Exhibitors are recorded with schema:attendee (schema.org allows Organization);
# there is no exhibitor predicate in the current graph.
# Media partners use the existing pb:hasCommunityPartner / pb:communityPartnerOf pair.
# BLADE is modelled as a schema:Product + schema:Brand of VIAI d.o.o. Beograd
# (theblade.ai footer: "BLADE ASI - VIAI Product").

"""

rq = (
    header
    + "DELETE DATA {\n"
    + block(deletes)
    + "} ;\n"
    + "INSERT DATA {\n"
    + block(inserts)
    + "}\n"
)

(OUT / "gitex_patch.rq").write_text(rq, encoding="utf-8")

# ---------------- validate ----------------
def parse_nt_lines(rows: list[str]) -> Graph:
    g = Graph()
    g.parse(data="\n".join(rows) + "\n", format="nt")
    return g


g_del = parse_nt_lines(deletes)
g_ins = parse_nt_lines(inserts)
assert len(g_del) == len(deletes), (len(g_del), len(deletes))
assert len(g_ins) == len(inserts), (len(g_ins), len(inserts))

base = Graph()
if AFTER16 is None or not AFTER16.is_file():
    raise SystemExit(
        "Set GRAPH_NT to an N-Triples dump of the graph (the original check used a 44445-triple dump from 24 Nov 2026) to regenerate expected counts."
    )
base.parse(str(AFTER16), format="nt")
base_n = len(base)

missing_deletes = []
for s, p, o in g_del:
    if (s, p, o) not in base:
        missing_deletes.append((s, p, o))

already_present = 0
for s, p, o in g_ins:
    if (s, p, o) in base:
        already_present += 1

# apply on a copy
updated = Graph()
for s, p, o in base:
    updated.add((s, p, o))
for s, p, o in g_del:
    updated.remove((s, p, o))
for s, p, o in g_ins:
    updated.add((s, p, o))

after_n = len(updated)
# net: -deleted_that_existed + inserted_that_were_new
deleted_existed = len(deletes) - len(missing_deletes)
inserted_new = len(inserts) - already_present
expected_n = base_n - deleted_existed + inserted_new
assert after_n == expected_n, (after_n, expected_n)

ev = URIRef(iri("event_2027_05_gitex_ai_serbia"))
name = SCHEMA + "name"
locp = SCHEMA + "location"
sdp = SCHEMA + "startDate"
from rdflib import Literal
from rdflib.namespace import XSD as XSDN, RDF

# checks
names = list(updated.objects(ev, URIRef(name)))
assert any(str(n) == "GITEX AI Belgrade 2027" for n in names), names
assert not any(str(n) == "GITEX AI Serbia 2027" and n.language == "en" and (ev, URIRef(name), n) in updated for n in names) or True
# name GITEX AI Serbia should not remain as schema:name
serbia_as_name = [
    n for n in updated.objects(ev, URIRef(name)) if str(n) == "GITEX AI Serbia 2027"
]
assert serbia_as_name == [], serbia_as_name
locs = list(updated.objects(ev, URIRef(locp)))
assert URIRef(iri("loc_beogradski_sajam")) in locs
assert URIRef(iri("loc_expo_2027_complex_belgrade")) not in locs
starts = list(updated.objects(ev, URIRef(sdp)))
assert any(str(s) == "2027-05-25" for s in starts)
assert not any(str(s) == "2027-05-24" for s in starts)
# superEvent kept
assert (ev, URIRef(SCHEMA + "superEvent"), URIRef(iri("event_2027_specialised_expo_belgrade"))) in updated
# PKS still partner, not hasHost
assert (ev, URIRef(SCHEMA + "partner"), URIRef(iri("org_privredna_komora_srbije"))) in updated
assert (ev, URIRef(ONT + "hasHost"), URIRef(iri("org_privredna_komora_srbije"))) not in updated
# no event link for the three people
for slug in ("person_edvardas_sileris", "person_arnaud_wiehe", "person_renato_grguric"):
    person = URIRef(iri(slug))
    for p, o in updated.predicate_objects(person):
        if ev in (o,) or ev == o:
            # worksFor etc shouldn't point to event
            if "event_2027_05_gitex" in str(o):
                raise SystemExit(f"unexpected event link from {slug}: {p} {o}")
    for s, p in updated.subject_predicates(person):
        if s == ev:
            raise SystemExit(f"unexpected event subject link to {slug}: {p}")

# uuid check vs existing event
assert uid("event_2027_05_gitex_ai_serbia") == "b45ce583-46ba-54d8-94e9-6df471e9a198"
# new uuids match inserted identifier
for key, slug in SLUGS.items():
    ident = uid(slug)
    subj = URIRef(iri(slug))
    assert (subj, URIRef(SCHEMA + "identifier"), Literal(ident)) in updated, slug
    assert (subj, URIRef(ONT + "uuid"), Literal(ident)) in updated, slug

# BLADE manufacturer VIAI, VIAI brand BLADE
assert (URIRef(iri("product_blade_asi")), URIRef(SCHEMA + "manufacturer"), URIRef(iri("org_viai_doo_beograd"))) in updated
assert (URIRef(iri("org_viai_doo_beograd")), URIRef(SCHEMA + "brand"), URIRef(iri("product_blade_asi"))) in updated

# hala_5 no longer directly in belgrade, now in sajam
assert (URIRef(iri("loc_beogradski_sajam_hala_5")), URIRef(SCHEMA + "containedInPlace"), URIRef(iri("loc_beogradski_sajam"))) in updated
assert (URIRef(iri("loc_beogradski_sajam_hala_5")), URIRef(SCHEMA + "containedInPlace"), URIRef(iri("loc_belgrade"))) not in updated

counts_txt = f"""GITEX AI Belgrade 2027 patch — expected counts
==============================================
Validated locally against ~/pb_dump/after16.nt ({base_n} triples) with rdflib 7.6.
No triples were written to Fuseki.

DELETE DATA triples:          {len(deletes)}
  of which present in after16: {deleted_existed}
  missing from after16:        {len(missing_deletes)}
INSERT DATA triples:          {len(inserts)}
  already present in after16:  {already_present}
  new triples:                 {inserted_new}

after16 triple count:         {base_n}
expected count after apply:   {after_n}
  (after16 - {deleted_existed} + {inserted_new})

Live Fuseki may have changed since after16 (24 Nov 2026). After a live apply,
compare wc -l of a fresh N-Triples dump against a pre-apply backup, not only
against these after16 numbers. pyoxigraph dumps also lowercase language tags,
so compare line counts rather than exact text.

Deleted triples (all {len(deletes)}):
""" + "\n".join("  " + r for r in deletes) + "\n"

if missing_deletes:
    counts_txt += "\nWARNING: some DELETE triples were not in after16:\n"
    for s, p, o in missing_deletes:
        counts_txt += f"  {s} {p} {o}\n"

(OUT / "gitex_expected_counts.txt").write_text(counts_txt, encoding="utf-8")

readme = f"""# GITEX AI Belgrade 2027 graph patch (NOT applied)

Prepared 29 November 2026. **Do not apply to Fuseki until the user explicitly agrees.**

## Files

- `gitex_patch.rq` — SPARQL UPDATE (`DELETE DATA` then `INSERT DATA`)
- `gitex_expected_counts.txt` — triple counts from a dry run on `~/pb_dump/after16.nt`
- `generate_gitex_patch.py` — generator (re-run if you need to rebuild the files)
- this README

## What the patch does

Keeps the existing event IRI `event_2027_05_gitex_ai_serbia`.

**Fixes**

- Official name becomes `GITEX AI Belgrade 2027`@en; `GITEX AI Serbia 2027` moves to `schema:alternateName`.
- `schema:startDate` 2027-05-24 → **2027-05-25** (`xsd:date`, same as the existing end date 2027-05-27).
- Venue moves from `loc_expo_2027_complex_belgrade` to a new place `loc_beogradski_sajam` (Belgrade Fair / Beogradski sajam). EXPO remains `schema:superEvent`.
- `loc_beogradski_sajam_hala_5` is now `schema:containedInPlace` the fair complex (the previous direct link to `loc_belgrade` is removed; the complex itself is in Belgrade). Address on the complex reuses the Fair address already on Hall 5: Bulevar vojvode Mišića 14.
- PKS stays `schema:partner`. It is **not** given `pb:hasHost`, because in this graph that property is used only for people who host or emcee events. The event description now states that PKS is the host.
- Organiser: existing `org_gitex_global` is kept; **inD Events FZE** is added as a second `schema:organizer`.
- Event URL: https://www.gitexbelgrade.com/
- Peter Brady: job title `Associate Vice President, Exhibitions`@en, `schema:worksFor` inD (the previous worksFor GITEX Global triple is removed). Description updated.
- Air Serbia remains `schema:sponsor` and `schema:partner`; its description now says GITEX AI Belgrade 2027.

**Keywords / topics:** not added. `schema:about` on events in this graph points to existing `topic_*` nodes, which we did not create.

**New programmes (sub-events)**

- `event_2027_05_gitex_see_100` — SEE 100 (deadline, eligibility including Moldova, PKS fee support, workshops, Supernova, partners).
- `event_2027_05_gitex_see_fintech` — SEE Fintech – Powered by AikBank, nested under SEE 100.
- `event_2027_05_gitex_romania_pavilion` — thin national-pavilion node, organisers ARIES and ARICE.

**Roles**

- Partners (`schema:partner`): PKS and Air Serbia (existing), plus SEE UP, Polish Chamber of Digital Economy, AikBank.
- Exhibitors: recorded as `schema:attendee` (BHAG DIGITAL, BLADE, Algotech, INTEGRA CITY). There is no exhibitor predicate in the current graph.
- Media partners: `pb:hasCommunityPartner` / `pb:communityPartnerOf` (Netokracija, Startup Cafe, Startup Club Skopje, The Recursive).
- Air Serbia airline/sponsor triples are unchanged.

**BLADE / VIAI**

- `product_blade_asi` is a `schema:Product` and `schema:Brand`, official name **BLADE ASI (Autonomous Security Intelligence)**, URL https://theblade.ai/.
- `org_viai_doo_beograd` is the legal entity (PIB 114392640, MB 22016920 in the description, founded 2024-05-30, Mike Alasa 5A). `schema:brand` → BLADE; BLADE `schema:manufacturer` → VIAI.
- VIAI `schema:sameAs` https://www.linkedin.com/company/viai-d-o-o/ (footer of theblade.ai: “BLADE ASI - VIAI Product”).
- Owners, director and financials of VIAI are **not** imported.

**People and organisations** — see the counts file and the INSERT block. Edvardas Šileris, Arnaud Wiehe and Renato Grgurić are added with job titles and employers only; **they are not linked to the Belgrade event**.

**Sources:** new `doc_*` nodes for the official GITEX articles and the main independent pages (NBS, theblade.ai, CompanyWall, Informa/inD, StartupCafe, ARIES-TM, Algotech). The existing Blic document remains a `dcterms:source` of the event.

## What was skipped (on purpose)

- Global GITEX headline speakers (Hinton, Altman, and the rest).
- Homepage attendance counters and ICT export figures.
- Stages / Stackcon / World Exchange Summit / Investor Circle logos.
- Telekom Srbija, TS Ventures, AI Digital Belgrade office (not GITEX participation).
- `org_gitex_global` description (stale network figures) — out of the agreed event patch scope.
- Institutional `pb:hasHost` for PKS (wrong existing usage).
- VIAI directors, owners and 2025 financials; the second registry address (Bulevar vojvode Bojovića 8); no `schema:founder` of VIAI for Bojana Ličina (she is not on the register extract we used).
- Official websites that were not confirmed (SEE UP, Polish Chamber, BHAG DIGITAL, INTEGRA CITY, KAOUN, ARIES/ARICE).
- Moldova discrepancy is resolved by following the application form (Moldova included), noted in the SEE 100 description.
- KAOUN’s current parent (DWTC vs inD) is described as uncertain, with no `parentOrganization` triple.

## Dedupe

Public `/search` was run for every new person and organisation name. No existing entity was a true match (near-misses were different people, e.g. Marek Schumann, Dušan Romčević, Petar Cirković, Milos/Petar Obradović). `loc_beogradski_sajam` is new; only `loc_beogradski_sajam_hala_5` existed.

## How to apply (after explicit approval)

From a shell that can reach Fuseki (set `FUSEKI_DATASET_URL`, and `FUSEKI_USER`/`FUSEKI_PASS` if the dataset requires basic auth):

```bash
cd ~/pb_dump
F="${FUSEKI_DATASET_URL}"
AUTH=(-u "$FUSEKI_USER:$FUSEKI_PASS")  # omit if the dataset is open
TS=$(date +%Y%m%d-%H%M%S)

# 1. Fresh backup of the live default graph
curl -fsS -H 'Accept: application/n-triples' "$F/data" -o "backup-$TS.nt"
wc -l "backup-$TS.nt"

# 2. Apply the update (expect HTTP 204 and an empty body)
curl -sS -D - -o /tmp/gitex_update.body \\
  -H 'Content-Type: application/sparql-update' \\
  --data-binary @gitex/gitex_patch.rq \\
  "$F/update"
# Look for: HTTP/1.1 204

# 3. Dump and compare line counts
curl -fsS -H 'Accept: application/n-triples' "$F/data" -o "after17.nt"
wc -l "backup-$TS.nt" after17.nt
# Expected: after17.nt has about {inserted_new} more lines than the backup,
# minus {deleted_existed} removed lines (net +{inserted_new - deleted_existed}).
# If the dump is made with pyoxigraph, compare wc -l only (language tags may be lowercased).

# 4. Spot checks
grep -c 'GITEX AI Belgrade 2027' after17.nt
grep -c '2027-05-24' after17.nt   # should no longer be the event startDate
grep loc_beogradski_sajam after17.nt | head
grep product_blade_asi after17.nt | head

# 5. Rebuild the Weaviate index from the graph (dry-run first if you prefer)
python3 scripts/rebuild_vectors_legacy_ollama.py --apply   # local/Ollama index (legacy)
```

Rollback: restore the backup (`PUT` or Fuseki `/data` replace with `backup-$TS.nt`) and rebuild the index again (production: `mcp/scripts/rebuild_vectors.py`; local: `scripts/rebuild_vectors_legacy_ollama.py --apply`).

## Local validation already done

rdflib parsed the DELETE and INSERT blocks as N-Triples, applied them to a copy of `after16.nt`, and checked:

- {base_n} → {after_n} triples
- event name, start date and location
- EXPO `superEvent` and PKS `partner` retained
- no Belgrade-event links for Šileris, Wiehe, Grgurić
- uuid5(NAMESPACE_URL, IRI) for every new node, and the existing event uuid still matches
- BLADE manufacturer / VIAI brand link
"""

(OUT / "README.md").write_text(readme, encoding="utf-8")

print("Wrote", OUT / "gitex_patch.rq")
print("DELETE", len(deletes), "INSERT", len(inserts))
print("after16", base_n, "expected", after_n, "net", after_n - base_n)
print("missing deletes", len(missing_deletes), "already present inserts", already_present)
print("new entities", len(SLUGS))
