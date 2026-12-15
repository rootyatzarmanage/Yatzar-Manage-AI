"""
Identifier Normalization and Validation Policy Layer.

Enforces field provenance and prevents internal database keys, UUIDs,
synthetic slug IDs, and unverified tokens from leaking into search queries.
Distinguishes between internal identifiers (never searched) and validated
manufacturer identifiers (suitable for Tier 1 public search).
"""

import re
import urllib.parse
from enum import Enum
from typing import Optional, Dict, Any, List, Set, Tuple
from pydantic import BaseModel, Field


# Patterns matching internal database keys, UUIDs, hashes, and synthetic slugs
UUID_PATTERN = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
HEX_HASH_PATTERN = re.compile(r"^[0-9a-fA-F]{12,64}$")
INTERNAL_PREFIX_PATTERN = re.compile(
    r"^(PROD|INTERNAL|ITEM|ASSET|DB|SYS|TEMP|DRAFT|RECORD|ID|OBJECT|KEY|ROW)[-_:]",
    re.IGNORECASE,
)
INTERNAL_SLUG_PATTERN = re.compile(
    r"^(prod|internal|item|asset|db|sys|temp|draft|record|id|slug|custom|test|fixture|mock)[-_][0-9a-zA-Z_-]+$",
    re.IGNORECASE,
)
# Matches kebab-case phrase slugs of 3 or more lowercase words with no digits
WORD_SLUG_PATTERN = re.compile(r"^[a-z]+(-[a-z]+){2,}$")
# Matches small pure integers that look like autoincrement primary keys (1 to 5 digits)
SMALL_INTEGER_PATTERN = re.compile(r"^\d{1,5}$")
# Obvious sequential / repeating numeric placeholders that are unsafe even with OEM field provenance
PLACEHOLDER_NUMERIC_IDS: Set[str] = {
    "000", "0000", "00000",
    "111", "1111", "11111",
    "123", "1234", "12345",
    "999", "9999", "99999",
}
MANUFACTURER_OEM_FIELDS: Set[str] = {
    "article_number",
    "model_number",
    "part_number",
    "manufacturer_confirmed",
}


class IdentifierProvenance(str, Enum):
    """Explicit verification & origin tier for product identifiers (CR2-002)."""
    MANUFACTURER_CONFIRMED = "manufacturer_confirmed"
    USER_SUPPLIED = "user_supplied"
    INFERRED = "inferred"
    CONFLICTING = "conflicting"
    UNVERIFIED = "unverified"
    REJECTED_INTERNAL = "rejected_internal"


class IdentifierResolution(BaseModel):
    """Structured result separating syntactic validity from provenance verification."""
    identifier: Optional[str] = None
    syntactically_valid: bool = False
    verified: bool = False
    provenance: IdentifierProvenance = IdentifierProvenance.UNVERIFIED
    source_field: Optional[str] = None
    strict_provenance: bool = True
    corroborating_signals: List[str] = Field(default_factory=list)
    conflicts: List[str] = Field(default_factory=list)
    reason: str = ""

# Blacklisted generic placeholder terms
GENERIC_PLACEHOLDERS: Set[str] = {
    "N/A",
    "NA",
    "NONE",
    "NULL",
    "CUSTOM",
    "UNKNOWN",
    "DEFAULT",
    "UNTITLED",
    "TBD",
    "SAMPLE",
    "TEST",
    "PLACEHOLDER",
    "GENERIC",
    "PROD-GEN-01",
    "SKU-01",
    "SKU-001",
    "MODEL-01",
    "PRODUCT ASSET",
    "CUSTOM PRODUCT ASSET",
    "PRODUCT",
    "UPLOADED PRODUCT ASSET",
}


class ProductIdentity(BaseModel):
    """
    Structured product identity model with explicit field provenance.
    Distinguishes internal database primary keys from verified manufacturer identifiers.
    """
    internal_id: Optional[str] = Field(
        default=None,
        description="Internal database primary key, UUID, or internal catalog ID (PROVENANCE: INTERNAL - NEVER SEARCHED)"
    )
    brand: Optional[str] = Field(
        default=None,
        description="Brand name (e.g. Hansgrohe, Apple, Alfa Laval, ViewSonic)"
    )
    manufacturer: Optional[str] = Field(
        default=None,
        description="Manufacturer name (synonym or parent brand)"
    )
    product_name: str = Field(
        default="",
        description="Commercial product name or title (e.g. C51 Sink Combi 660 Select, iPhone 15 Pro)"
    )
    model_number: Optional[str] = Field(
        default=None,
        description="Manufacturer model or article number (e.g. 43218000, A3102, LS740HD, EOB8S39Z)"
    )
    article_number: Optional[str] = Field(
        default=None,
        description="Manufacturer article / catalog number (e.g. 43218000)"
    )
    sku: Optional[str] = Field(
        default=None,
        description="Stock keeping unit (only used if verified manufacturer SKU)"
    )
    part_number: Optional[str] = Field(
        default=None,
        description="Manufacturer part number / MPN (e.g. AL-HEX-9000, MAXIMUS-MPX)"
    )
    category: Optional[str] = Field(
        default=None,
        description="Product taxonomy or category (e.g. Sanitary Ware, Kitchen Sink, Industrial Equipment)"
    )
    subcategory: Optional[str] = Field(
        default=None,
        description="Product subcategory or classification"
    )
    description: Optional[str] = Field(
        default=None,
        description="Product description or specification text"
    )
    source_urls: List[str] = Field(
        default_factory=list,
        description="Official source or product documentation URLs"
    )
    seed_image: Optional[str] = Field(
        default=None,
        description="Seed image path or URL"
    )
    dimensions: Optional[Dict[str, float]] = Field(
        default=None,
        description="Product dimensions (width, height, depth in mm or inches)"
    )
    color: Optional[str] = Field(
        default=None,
        description="Product color or finish (e.g. Black, Chrome, Blue)"
    )
    material: Optional[str] = Field(
        default=None,
        description="Product material (e.g. Granite, Stainless Steel, Vitreous China)"
    )
    user_prompt: Optional[str] = Field(
        default=None,
        description="Raw user-supplied prompt or search notes"
    )


class CanonicalProductIdentity(BaseModel):
    """
    Normalized canonical product identity representation for retrieval planning.
    """
    canonical_brand: Optional[str] = None
    canonical_product_name: str = ""
    canonical_model: Optional[str] = None
    canonical_model_provenance: str = IdentifierProvenance.UNVERIFIED.value
    canonical_model_verified: bool = False
    identifier_resolution: Optional[Dict[str, Any]] = None
    canonical_category: Optional[str] = None
    canonical_attributes: Dict[str, Any] = Field(default_factory=dict)
    source_domains: List[str] = Field(default_factory=list)
    source_urls: List[str] = Field(default_factory=list)
    raw_identity: ProductIdentity = Field(default_factory=ProductIdentity)


def is_safe_manufacturer_identifier(
    token: Optional[str],
    field_provenance: Optional[str] = None,
    has_corroboration: bool = False,
) -> bool:
    """
    Evaluates whether an identifier string is a genuine, safe manufacturer identifier
    for public search engine queries (Tier 1).

    CR2-001:
    - Rejects internal keys, UUIDs, hex hashes, placeholders, internal prefixes/slugs.
    - Pure numeric tokens of 1-5 digits remain rejected by default (to block DB primary keys
      and placeholders such as "12345" or "42").
    - Legitimate 3-5 digit non-placeholder manufacturer codes (e.g. "10294") ARE accepted
      only when supplied in an explicit OEM field (`article_number`, `model_number`, `part_number`,
      or `manufacturer_confirmed`) AND backed by corroborating evidence (`has_corroboration=True`).
    """
    if not token or not isinstance(token, str):
        return False

    cleaned = token.strip().strip('"').strip("'")
    if len(cleaned) < 2 or len(cleaned) > 60:
        return False

    # Check generic placeholders
    if cleaned.upper() in GENERIC_PLACEHOLDERS:
        return False

    # Check UUID pattern
    if UUID_PATTERN.match(cleaned):
        return False

    # Check hex hash patterns (12 to 64 hex characters)
    if HEX_HASH_PATTERN.match(cleaned):
        return False

    # Check internal database prefixes
    if INTERNAL_PREFIX_PATTERN.match(cleaned):
        return False

    # Check internal slug patterns
    if INTERNAL_SLUG_PATTERN.match(cleaned):
        return False

    # Check multi-word phrase slug pattern (e.g. "viewsonic-laser-projector")
    if WORD_SLUG_PATTERN.match(cleaned):
        return False

    # Pure small integer handling (1-5 digits)
    if SMALL_INTEGER_PATTERN.match(cleaned):
        if len(cleaned) < 3 or cleaned in PLACEHOLDER_NUMERIC_IDS:
            return False
        prov = (field_provenance or "").strip().lower()
        # Reject repeated identical digits like "222", "7777", sequential "23456"
        if len(set(cleaned)) == 1 or cleaned in "0123456789":
            return False
        if prov in MANUFACTURER_OEM_FIELDS and has_corroboration:
            return True
        return False

    # Must contain at least one alphanumeric character
    if not any(c.isalnum() for c in cleaned):
        return False

    return True


def _normalize_id_cmp(token: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (token or "").lower())


def resolve_manufacturer_identifier(
    model_number: Optional[str] = None,
    part_number: Optional[str] = None,
    article_number: Optional[str] = None,
    sku: Optional[str] = None,
    product_id: Optional[str] = None,
    brand: Optional[str] = None,
    manufacturer: Optional[str] = None,
    product_name: Optional[str] = None,
    source_urls: Optional[List[str]] = None,
    strict_provenance: bool = True,
) -> IdentifierResolution:
    """
    Resolves and classifies a product's manufacturer identifier while separating syntactic
    validity from provenance certainty (CR2-001, CR2-002, CR2-003).

    Provenance tiers:
    - MANUFACTURER_CONFIRMED: Safe OEM identifier backed by official source URL/domain + brand/title.
    - USER_SUPPLIED: Safe explicit OEM identifier (`article_number`/`model_number`/`part_number`, or
      corroborated alphanumeric `sku`).
    - INFERRED: Heuristic candidate extracted from `product_name` when no explicit OEM field passes
      (only emitted when `strict_provenance=False`; never treated as verified).
    - CONFLICTING: Explicit OEM fields contradict each other (e.g. conflicting article vs model).
    - REJECTED_INTERNAL: Identifier exists only as an internal DB key (`product_id`) or unsafe token.
    - UNVERIFIED: Syntactically valid or short numeric token lacking required provenance/corroboration.
    """
    corroborators: List[str] = []
    if brand and brand.strip() and brand.strip().upper() not in GENERIC_PLACEHOLDERS:
        corroborators.append("brand")
    if manufacturer and manufacturer.strip() and manufacturer.strip().upper() not in GENERIC_PLACEHOLDERS:
        corroborators.append("manufacturer")
    clean_pname = (product_name or "").strip()
    pname_non_generic = [
        t for t in re.split(r"[\s_-]+", clean_pname.lower())
        if len(t) >= 2 and t not in {
            "generic", "test", "asset", "sample", "temp", "mock",
            "demo", "custom", "item", "product", "untitled", "uploaded",
        }
    ]
    if clean_pname and clean_pname.upper() not in GENERIC_PLACEHOLDERS and pname_non_generic:
        corroborators.append("product_name")
    valid_urls = [u for u in (source_urls or []) if isinstance(u, str) and u.strip().startswith("http")]
    if valid_urls:
        corroborators.append("official_source_url")

    has_strong_brand_or_url = bool({"brand", "manufacturer", "official_source_url"} & set(corroborators))
    has_brand_or_name_corroboration = bool(
        {"brand", "manufacturer", "product_name", "official_source_url"} & set(corroborators)
    )
    has_official_source = "official_source_url" in corroborators and (
        "brand" in corroborators or "manufacturer" in corroborators or "product_name" in corroborators
    )

    # Check ordered candidate fields
    candidates: List[Tuple[str, Optional[str]]] = [
        ("article_number", article_number),
        ("model_number", model_number),
        ("part_number", part_number),
        ("sku", sku),
    ]

    syntactically_valid_entries: List[Tuple[str, str, bool]] = []
    rejected_internal_fields: List[str] = []
    product_id_norm = _normalize_id_cmp(product_id or "")

    for field_name, raw_val in candidates:
        if not raw_val or not isinstance(raw_val, str) or not raw_val.strip():
            continue
        cleaned = raw_val.strip().strip('"').strip("'")
        is_short_numeric = bool(SMALL_INTEGER_PATTERN.match(cleaned))
        equals_internal_id = bool(product_id_norm and _normalize_id_cmp(cleaned) == product_id_norm)
        # A 1-5 digit integer matching `product_id` without brand/manufacturer/URL confirmation is treated as an echoed DB key.
        short_num_corroborated = has_brand_or_name_corroboration and not (
            equals_internal_id and not has_strong_brand_or_url
        )
        safe_with_prov = is_safe_manufacturer_identifier(
            cleaned,
            field_provenance=field_name,
            has_corroboration=(short_num_corroborated if is_short_numeric else (has_brand_or_name_corroboration or not strict_provenance)),
        )
        if safe_with_prov:
            syntactically_valid_entries.append((field_name, cleaned, is_short_numeric))
        elif is_short_numeric or INTERNAL_PREFIX_PATTERN.match(cleaned) or UUID_PATTERN.match(cleaned):
            rejected_internal_fields.append(f"{field_name}:{cleaned}")

    # Conflict detection among explicit OEM fields (article, model, part)
    conflicts: List[str] = []
    oem_norms: List[Tuple[str, str, str]] = [
        (fn, val, _normalize_id_cmp(val))
        for fn, val, _ in syntactically_valid_entries
        if fn in {"article_number", "model_number", "part_number"}
    ]
    if len(oem_norms) >= 2:
        base_fn, base_val, base_norm = oem_norms[0]
        for other_fn, other_val, other_norm in oem_norms[1:]:
            if not base_norm or not other_norm:
                continue
            if base_norm != other_norm and base_norm not in other_norm and other_norm not in base_norm:
                conflicts.append(f"{base_fn}='{base_val}' conflicts with {other_fn}='{other_val}'")

    if conflicts:
        primary_val = oem_norms[0][1]
        return IdentifierResolution(
            identifier=None if strict_provenance else primary_val,
            syntactically_valid=True,
            verified=False,
            provenance=IdentifierProvenance.CONFLICTING,
            source_field=oem_norms[0][0],
            strict_provenance=strict_provenance,
            corroborating_signals=corroborators,
            conflicts=conflicts,
            reason="; ".join(conflicts),
        )

    # Evaluate selected candidate under provenance strictness
    for field_name, cleaned, is_short_numeric in syntactically_valid_entries:
        # Strict provenance rules:
        # 1. `sku` is retailer/catalog-side unless corroborated by OEM context or contains non-internal alphanumeric code
        if field_name == "sku":
            sku_pure_numeric = bool(re.match(r"^\d+$", cleaned))
            sku_equals_internal = bool(product_id_norm and _normalize_id_cmp(cleaned) == product_id_norm and not has_brand_or_name_corroboration)
            if strict_provenance and ((sku_pure_numeric and not has_brand_or_name_corroboration) or sku_equals_internal):
                continue

        # 2. Short 3-5 digit OEM numbers require explicit corroboration in strict mode
        if is_short_numeric and strict_provenance and not has_brand_or_name_corroboration:
            continue

        provenance = (
            IdentifierProvenance.MANUFACTURER_CONFIRMED
            if has_official_source
            else IdentifierProvenance.USER_SUPPLIED
        )
        # An uncorroborated `sku` allowed under strict_provenance=False remains UNVERIFIED rather than USER_SUPPLIED verified OEM
        verified_flag = not (is_short_numeric and not has_brand_or_name_corroboration) and not (
            field_name == "sku" and re.match(r"^\d+$", cleaned) and not has_brand_or_name_corroboration
        )
        return IdentifierResolution(
            identifier=cleaned,
            syntactically_valid=True,
            verified=verified_flag,
            provenance=provenance if verified_flag else IdentifierProvenance.UNVERIFIED,
            source_field=field_name,
            strict_provenance=strict_provenance,
            corroborating_signals=corroborators,
            conflicts=[],
            reason=(
                f"Resolved from '{field_name}' with provenance '{provenance.value}'"
                if verified_flag
                else f"Relaxed provenance accepted '{field_name}' without full corroboration"
            ),
        )

    # Check if caller provided an uncorroborated syntactic match rejected by strict_provenance
    for field_name, raw_val in candidates:
        if not raw_val or not isinstance(raw_val, str) or not raw_val.strip():
            continue
        cleaned = raw_val.strip().strip('"').strip("'")
        if field_name in MANUFACTURER_OEM_FIELDS and SMALL_INTEGER_PATTERN.match(cleaned):
            if is_safe_manufacturer_identifier(cleaned, field_provenance=field_name, has_corroboration=True):
                # Syntactically valid short numeric OEM identifier, but rejected under strict_provenance for lack of corroboration
                return IdentifierResolution(
                    identifier=None,
                    syntactically_valid=True,
                    verified=False,
                    provenance=IdentifierProvenance.UNVERIFIED,
                    source_field=field_name,
                    strict_provenance=strict_provenance,
                    corroborating_signals=corroborators,
                    reason=f"Short numeric identifier '{cleaned}' in '{field_name}' requires corroborating brand/product context under strict_provenance",
                )

    # Non-strict mode: allow cautious inference of alphanumeric model code from product_name (tagged INFERRED, verified=False)
    if not strict_provenance and clean_pname:
        inferred_matches = re.findall(r"\b([A-Za-z]{1,6}[-_]?\d{2,6}[A-Za-z0-9-]*)\b", clean_pname)
        for cand_tok in inferred_matches:
            if is_safe_manufacturer_identifier(cand_tok):
                return IdentifierResolution(
                    identifier=cand_tok,
                    syntactically_valid=True,
                    verified=False,
                    provenance=IdentifierProvenance.INFERRED,
                    source_field="product_name",
                    strict_provenance=False,
                    corroborating_signals=corroborators,
                    reason=f"Inferred candidate model token '{cand_tok}' from product_name (strict_provenance=False; unverified)",
                )

    # Check if only product_id / rejected internal token existed
    if product_id and str(product_id).strip() and not any(v and str(v).strip() for _, v in candidates):
        return IdentifierResolution(
            identifier=None,
            syntactically_valid=False,
            verified=False,
            provenance=IdentifierProvenance.REJECTED_INTERNAL,
            source_field="product_id",
            strict_provenance=strict_provenance,
            corroborating_signals=corroborators,
            reason="Only internal product_id supplied; internal identifiers are never promoted to manufacturer identifiers",
        )

    return IdentifierResolution(
        identifier=None,
        syntactically_valid=False,
        verified=False,
        provenance=IdentifierProvenance.REJECTED_INTERNAL if rejected_internal_fields else IdentifierProvenance.UNVERIFIED,
        strict_provenance=strict_provenance,
        corroborating_signals=corroborators,
        reason="No valid manufacturer identifier resolved under current provenance policy",
    )


def extract_brand_or_manufacturer(
    product_name: str = "",
    brand: Optional[str] = None,
    manufacturer: Optional[str] = None,
    category: str = ""
) -> Optional[str]:
    """
    Extracts or normalizes the brand name from explicit brand/manufacturer field or product title.
    """
    if brand and brand.strip() and brand.upper() not in GENERIC_PLACEHOLDERS:
        return brand.strip()

    if manufacturer and manufacturer.strip() and manufacturer.upper() not in GENERIC_PLACEHOLDERS:
        return manufacturer.strip()

    if not product_name:
        return None

    # Common known multi-word or single-word brand prefixes
    known_brands = [
        "Hansgrohe",
        "Grohe",
        "Alfa Laval",
        "Apple",
        "Sony",
        "Samsung",
        "Electrolux",
        "Nordpeis",
        "ViewSonic",
        "Videotec",
        "CEA Estintori",
        "Roca",
        "Logitech",
        "Bosch",
        "Siemens",
        "Philips",
        "Dell",
        "HP",
        "Lenovo",
        "Dyson",
        "Canon",
        "Nikon",
        "Bose",
        "Sennheiser",
        "Milwaukee",
        "DeWalt",
        "Makita",
        "Kohler",
        "Duravit",
        "Villeroy & Boch",
        "Franke",
        "Blanco",
        "Jaguar",
        "Herman Miller",
        "Steelcase",
        "Haworth",
        "Mahr",
        "Mitutoyo",
        "Zeiss"
    ]

    p_clean = product_name.replace("_", " ").strip()
    for b in known_brands:
        # Match whole word boundary at beginning of product name or within title
        if re.search(r'\b' + re.escape(b) + r'\b', p_clean, re.IGNORECASE):
            return b

    return None


def extract_attributes_from_text(text: str) -> Dict[str, Any]:
    """
    Extracts descriptive attributes (colors, materials, features) from product text/prompts.
    """
    attributes: Dict[str, Any] = {}
    if not text:
        return attributes

    text_lower = text.lower()

    # Colors
    colors = ["black", "white", "chrome", "stainless", "silver", "gold", "bronze", "grey", "gray", "matt black", "matte black", "graphite", "titanium", "blue", "red"]
    for c in colors:
        if re.search(rf'\b{re.escape(c)}\b', text_lower):
            attributes["color"] = c.title()
            break

    # Materials
    materials = ["silicatec", "granite", "stainless steel", "ceramic", "vitreous china", "aluminum", "brass", "copper", "glass", "wood", "plastic", "composite"]
    for m in materials:
        if re.search(rf'\b{re.escape(m)}\b', text_lower):
            attributes["material"] = m.title()
            break

    # Dimensions regex (e.g. 660, 660mm, 594x594)
    dim_match = re.search(r'(\d{2,4})\s*(?:mm|cm)?\s*(?:x\s*(\d{2,4}))?', text_lower)
    if dim_match:
        attributes["dimension_spec"] = dim_match.group(0).strip()

    return attributes


def normalize_product_identity(identity: ProductIdentity) -> CanonicalProductIdentity:
    """
    Builds a normalized CanonicalProductIdentity from structured input metadata,
    extracting clean brand, product title, verified manufacturer identifier,
    attributes, and source domains.
    """
    # 1. Brand Extraction
    brand = extract_brand_or_manufacturer(
        product_name=identity.product_name,
        brand=identity.brand,
        manufacturer=identity.manufacturer,
        category=identity.category or ""
    )

    # 2. Manufacturer Identifier Resolution with Explicit Provenance (CR2-001/002/003)
    id_res = resolve_manufacturer_identifier(
        model_number=identity.model_number,
        part_number=identity.part_number,
        article_number=identity.article_number,
        sku=identity.sku,
        product_id=identity.internal_id,
        brand=brand,
        manufacturer=identity.manufacturer,
        product_name=identity.product_name,
        source_urls=identity.source_urls,
        strict_provenance=True,
    )
    mfr_id = id_res.identifier

    # 3. Product Name Normalization
    raw_name = (identity.product_name or "").strip()
    if raw_name.upper() in GENERIC_PLACEHOLDERS or raw_name.lower() in ["product asset", "custom product asset", "untitled", "product"]:
        clean_name = ""
    else:
        clean_name = raw_name.replace("_", " ").strip()

    # 4. Category Normalization
    raw_cat = (identity.category or "").strip()
    clean_cat = raw_cat if raw_cat.upper() not in GENERIC_PLACEHOLDERS else None

    # 5. Extract Attributes from User Prompt, Description, and explicit fields
    combined_desc = f"{identity.user_prompt or ''} {identity.description or ''} {clean_name}"
    extracted_attrs = extract_attributes_from_text(combined_desc)
    if identity.color:
        extracted_attrs["color"] = identity.color
    if identity.material:
        extracted_attrs["material"] = identity.material
    if identity.dimensions:
        extracted_attrs["dimensions"] = identity.dimensions

    # 6. Parse Source Domains
    source_domains = []
    for u in identity.source_urls:
        if u and u.startswith("http"):
            try:
                parsed = urllib.parse.urlparse(u)
                if parsed.netloc:
                    domain = parsed.netloc.lower()
                    if domain.startswith("www."):
                        domain = domain[4:]
                    if domain not in source_domains:
                        source_domains.append(domain)
            except Exception:
                pass

    return CanonicalProductIdentity(
        canonical_brand=brand,
        canonical_product_name=clean_name,
        canonical_model=mfr_id,
        canonical_model_provenance=id_res.provenance.value,
        canonical_model_verified=id_res.verified,
        identifier_resolution=id_res.model_dump(),
        canonical_category=clean_cat,
        canonical_attributes=extracted_attrs,
        source_domains=source_domains,
        source_urls=identity.source_urls,
        raw_identity=identity
    )


def sanitize_query_against_internal_leakage(
    query_str: str,
    internal_ids: List[Optional[str]],
    preserved_tokens: Optional[List[str]] = None
) -> str:
    """
    Ensures no internal ID or internal database token leaks into any generated query.
    If the entire query is an internal ID, returns empty string.
    Tokens in `preserved_tokens` (e.g. verified manufacturer identifiers) are preserved.
    """
    cleaned = query_str.strip()
    preserved_set = {
        p.strip().lower() for p in (preserved_tokens or [])
        if p and isinstance(p, str) and p.strip()
    }
    for i_id in internal_ids:
        if not i_id or not isinstance(i_id, str):
            continue
        raw_id = i_id.strip()
        if not raw_id:
            continue
        # Never sanitize tokens that are verified manufacturer identifiers
        if raw_id.lower() in preserved_set:
            continue

        # If query is exactly the quoted or unquoted internal ID
        if cleaned == raw_id or cleaned == f'"{raw_id}"' or cleaned == f"'{raw_id}'":
            return ""

        # Remove internal ID token if it appears inside the query
        escaped = re.escape(raw_id)
        cleaned = re.sub(rf'\b{escaped}\b', '', cleaned, flags=re.IGNORECASE).strip()
        cleaned = re.sub(rf'"{escaped}"', '', cleaned, flags=re.IGNORECASE).strip()

    # Clean up double quotes and multi-spaces resulting from removal
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()
    if cleaned in ['""', "''", '"" ""', '']:
        return ""
    return cleaned


# ============================================================================
# IDENTIFIER & CATEGORY CORROBORATION HELPERS
# ============================================================================

def is_exact_identifier_match(target_id: Optional[str], text: str) -> bool:
    """
    Checks whether target_id explicitly occurs in candidate text using strict boundary matching.
    Supports standard hyphen/dot/space normalization (e.g. 43218000 matches 43218-000 or 43218.000).
    Rejects prefix/suffix expansions (e.g. 43218000 does NOT match 432180001 or 143218000).
    """
    if not target_id or not text:
        return False
    t_clean = target_id.strip().lower()
    if len(t_clean) < 3 or t_clean.upper() in GENERIC_PLACEHOLDERS:
        return False

    text_lower = text.lower()

    # Generate canonical variants (e.g. 43218000, 43218-000, 43218.000, 43218 000, wh1000xm5/b -> wh1000xm5, wh-1000xm5)
    variants = {t_clean}
    if "/" in t_clean:
        base_part = t_clean.split("/")[0].strip()
        if len(base_part) >= 3:
            variants.add(base_part)
            if re.search(r"[a-z]+\d+", base_part):
                # Insert hyphen between alpha and digits (e.g. wh1000xm5 -> wh-1000xm5)
                m = re.match(r"^([a-z]+)(\d+.*)$", base_part)
                if m:
                    variants.add(f"{m.group(1)}-{m.group(2)}")
    if re.match(r"^\d{8}$", t_clean):
        variants.add(f"{t_clean[:5]}-{t_clean[5:]}")
        variants.add(f"{t_clean[:5]}.{t_clean[5:]}")
        variants.add(f"{t_clean[:5]} {t_clean[5:]}")
    elif re.match(r"^\d{7}$", t_clean):
        variants.add(f"{t_clean[:4]}-{t_clean[4:]}")
        variants.add(f"{t_clean[:4]}.{t_clean[4:]}")
        variants.add(f"{t_clean[:4]} {t_clean[4:]}")
    elif "-" in t_clean:
        variants.add(t_clean.replace("-", ""))
        variants.add(t_clean.replace("-", " "))
        variants.add(t_clean.replace("-", "."))
    elif "." in t_clean:
        variants.add(t_clean.replace(".", ""))
        variants.add(t_clean.replace(".", "-"))
        variants.add(t_clean.replace(".", " "))

    # Space & letter-digit boundary normalization (e.g. "PS 10" <-> "PS10", "C 51" <-> "C51")
    if " " in t_clean:
        # e.g. "marsurf ps 10" -> "marsurfps10", "marsurf ps10"
        no_spaces = t_clean.replace(" ", "")
        if len(no_spaces) >= 3:
            variants.add(no_spaces)
        # Collapse spaces between letters and digits specifically: "ps 10" -> "ps10"
        collapsed_ld = re.sub(r'([a-z]+)\s+(\d+)', r'\1\2', t_clean)
        if len(collapsed_ld) >= 3:
            variants.add(collapsed_ld)
        # Also extract trailing model token: e.g. "marsurf ps 10" -> "ps 10", "ps10"
        sub_model = re.search(r'\b([a-z]+\s*\d+)\b', t_clean)
        if sub_model and len(sub_model.group(1)) >= 3 and sub_model.group(1) != t_clean:
            sm = sub_model.group(1).strip()
            variants.add(sm)
            variants.add(sm.replace(" ", ""))
    else:
        # e.g. "ps10" -> "ps 10", "ps-10", "c51" -> "c 51"
        if re.search(r'[a-z]+\d+', t_clean):
            spaced_ld = re.sub(r'([a-z]+)(\d+)', r'\1 \2', t_clean)
            hyphen_ld = re.sub(r'([a-z]+)(\d+)', r'\1-\2', t_clean)
            dot_ld = re.sub(r'([a-z]+)(\d+)', r'\1.\2', t_clean)
            variants.add(spaced_ld)
            variants.add(hyphen_ld)
            variants.add(dot_ld)

    for v in variants:
        # Match with strict alphanumeric boundary lookaround to prevent substring false positives
        pattern = rf"(?<![a-zA-Z0-9]){re.escape(v)}(?![a-zA-Z0-9])"
        if re.search(pattern, text_lower):
            return True

    return False


CATEGORY_ANCHORS: Dict[str, Dict[str, List[str]]] = {
    "sink": {
        "keywords": ["sink", "kitchen sink", "washbasin", "lavello", "chiuveta", "mosogato", "spuelen", "spüle", "evier", "fregadero"],
        "conflicts": ["faucet", "tap", "mixer", "armatur", "miscelatore", "baterie", "csaptelep", "shower", "dusche", "brause", "showerpipe", "drain", "drainer", "toilet", "urinal", "bathtub", "badewanne", "soap dispenser"]
    },
    "surface_tester": {
        "keywords": ["roughness", "surface roughness", "profilometer", "rugosimetro", "surftest", "marsurf", "measuring instrument", "metrology", "gauge", "tester", "gage"],
        "conflicts": ["speaker", "headphone", "keyboard", "synthesizer", "piano", "audio", "clothing", "dress", "kurta", "temple", "wallpaper", "shoe", "sneaker", "faucet", "sink"]
    },
    "faucet": {
        "keywords": ["faucet", "tap", "mixer", "armatur", "miscelatore", "baterie", "csaptelep", "basin mixer", "kitchen tap"],
        "conflicts": ["sink", "toilet", "urinal", "bathtub", "shower drain"]
    },
    "shower": {
        "keywords": ["shower", "dusche", "brause", "showerpipe", "hand shower", "showerhead", "shower set"],
        "conflicts": ["sink", "faucet", "tap", "toilet", "urinal", "bathtub"]
    },
    "drain": {
        "keywords": ["drain", "shower drain", "point drain", "linear drain", "ablauf", "bodenablauf"],
        "conflicts": ["sink", "faucet", "tap", "toilet", "bathtub"]
    },
    "toilet": {
        "keywords": ["toilet", "wc", "bidet", "urinal", "closet"],
        "conflicts": ["sink", "faucet", "shower", "bathtub"]
    },
    "bathtub": {
        "keywords": ["bathtub", "bath tub", "badewanne", "baignoire"],
        "conflicts": ["sink", "toilet", "urinal"]
    },
    "headphone": {
        "keywords": ["headphone", "headphones", "earphone", "earphones", "earbud", "earbuds", "headset", "kopfhoerer"],
        "conflicts": ["speaker", "soundbar", "microphone", "headphone stand", "ear cushions", "ear pads", "cable adapter"]
    },
    "speaker": {
        "keywords": ["speaker", "soundbar", "lautsprecher", "subwoofer"],
        "conflicts": ["headphone", "earphone", "headset", "display", "monitor"]
    },
    "monitor": {
        "keywords": ["monitor", "display", "screen", "projector", "beamer", "television", "tv"],
        "conflicts": ["keyboard", "mouse", "mousepad", "headphone"]
    },
    "keyboard": {
        "keywords": ["keyboard", "tastatur", "clavier"],
        "conflicts": ["mouse", "mousepad", "monitor", "headphone"]
    },
    "mouse": {
        "keywords": ["mouse", "gaming mouse", "maus"],
        "conflicts": ["keyboard", "monitor", "headphone"]
    },
    "chair": {
        "keywords": ["chair", "office chair", "stool", "seating", "armchair", "stuhl", "sessel"],
        "conflicts": ["table", "desk", "bed", "cabinet", "shelf"]
    },
    "table": {
        "keywords": ["table", "desk", "dining table", "coffee table", "tisch", "schreibtisch"],
        "conflicts": ["chair", "stool", "sofa", "bed"]
    },
    "heat_exchanger": {
        "keywords": ["heat exchanger", "plate heat exchanger", "waermetauscher", "wärmetauscher"],
        "conflicts": ["pump", "compressor", "boiler", "cooling tower", "gasket kit"]
    },
    "plc": {
        "keywords": ["plc", "programmable logic controller", "simatic", "cpu 1214", "cpu 1212", "cpu 151", "controller module"],
        "conflicts": ["power supply", "inverter", "frequency drive", "servo motor"]
    }
}


def extract_primary_category(product_name: str = "", category: Optional[str] = None) -> Optional[str]:
    """
    Extracts the normalized primary product category key from product name or explicit category field.
    """
    combined = f"{product_name} {category or ''}".lower()
    for cat_key, entry in CATEGORY_ANCHORS.items():
        for kw in entry["keywords"]:
            if re.search(r'\b' + re.escape(kw) + r'\b', combined):
                return cat_key
    return None


def detect_category_conflict(
    target_category_key: Optional[str],
    candidate_text: str
) -> Tuple[bool, Optional[str], Optional[str]]:
    """
    Detects if candidate text contains a contradictory category noun that conflicts with target product.
    Returns (is_conflict, target_category_key, conflicting_noun_found).
    """
    if not target_category_key or target_category_key not in CATEGORY_ANCHORS or not candidate_text:
        return False, None, None

    entry = CATEGORY_ANCHORS[target_category_key]
    conflicts = entry.get("conflicts", [])
    target_kws = entry.get("keywords", [])
    cand_lower = candidate_text.lower()

    # Check if candidate mentions any target keywords
    has_target_keyword = any(re.search(r'\b' + re.escape(kw) + r'\b', cand_lower) for kw in target_kws)

    # Check conflicting terms
    for term in conflicts:
        if re.search(r'\b' + re.escape(term) + r'\b', cand_lower):
            # If target keyword is completely absent or candidate is explicitly focused on the conflicting term
            if not has_target_keyword:
                return True, target_category_key, term

    return False, None, None


