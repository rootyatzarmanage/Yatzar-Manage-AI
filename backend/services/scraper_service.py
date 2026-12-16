"""
Multi-Source Web Scraping and Viewpoint Harvesting Pipeline (Retrieval V2).

Features:
  1. Canonical ProductIdentity and QueryPlanner integration.
  2. Single-lifecycle Playwright browser session with concurrent query execution.
  3. Pre-download URL normalization and deduplication (URLDeduplicator).
  4. Source-aware official page retrieval (extracting gallery images, technical drawings, spare parts).
  5. Staged retrieval budget (Pass 1 -> Pass 2 -> Pass 3 -> Stop if sufficient).
  6. Candidate pre-filter and DINOv2 intra-pool deduplication (< 0.95 cosine).
  7. Candidate metadata and query provenance retention.
  8. Zero product contamination and structured boundary logging.
"""

import os
import io
import re
import time
import json
import uuid
import hashlib
import logging
import urllib.parse
from urllib.parse import urljoin, urlparse, parse_qs, urlencode
from pathlib import Path
from typing import List, Dict, Any, Optional, Union, Tuple, Set
from concurrent.futures import ThreadPoolExecutor
from PIL import Image

import requests

from services.dinov2_service import DinoV2Engine, get_dinov2_engine
from services.identifier_policy import (
    ProductIdentity,
    CanonicalProductIdentity,
    normalize_product_identity,
    sanitize_query_against_internal_leakage,
)
from services.query_planner import QueryPlanner, PlannedQuery, QueryFamily, TargetEvidence
from services.candidate_prefilter import prefilter_candidate_batch
from services.candidate_analyzer_service import evaluate_candidates_batch, CandidateEvaluation, ProductMatch, CandidateType, Viewpoint, EvidenceValue
from services.variant_policy import resolve_target_variant
from services.reference_pool_service import ReferencePoolCurationService
from services.vlm_viewpoint_service import VLMViewpointClassifier
from services.ai_provider_client import ExternalServiceBudget
from services.reconstruction_eligibility import evaluate_reconstruction_eligibility
from services.multiview_readiness import resolve_viewpoint_pose_record, validate_multiview_set
from services.url_utils import build_asset_url, resolve_approved_image_path
from services.network_security import (
    safe_http_get_bytes,
    validate_remote_url,
    attach_ssrf_route_guard,
    get_hardened_chromium_launch_args,
    SSRFGuardingProxy,
    UnsafeRemoteURLError,
    MAX_HTML_DOWNLOAD_BYTES,
    MAX_IMAGE_DOWNLOAD_BYTES,
)

logger = logging.getLogger(__name__)

CACHE_DIR = Path(__file__).resolve().parent.parent / "cache" / "candidates"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
)
MIN_IMAGE_DIMENSION = 80
INTRA_POOL_DEDUP_THRESHOLD = 0.95


# ============================================================================
# STEP 8: URL-LEVEL NORMALIZATION AND DEDUPLICATION
# ============================================================================
class URLDeduplicator:
    """
    Normalizes candidate image and source URLs before downloading to eliminate
    redundant network transfers and duplicate tracking variations.
    """

    # Tracking query parameters to strip
    STRIP_PARAMS: Set[str] = {
        "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
        "fbclid", "gclid", "msclkid", "ref", "ref_", "sessionId", "_ga", "_gl",
        "ncid", "sr_share", "spm"
    }

    @classmethod
    def normalize_url(cls, url: str, base_url: Optional[str] = None) -> str:
        """
        Cleans and canonicalizes a URL string.
        """
        if not url or not isinstance(url, str):
            return ""

        url = url.strip()
        if base_url and not url.startswith(("http://", "https://", "data:")):
            url = urljoin(base_url, url)

        if url.startswith("data:"):
            return url

        try:
            parsed = urlparse(url)
            scheme = parsed.scheme.lower() or "https"
            netloc = parsed.netloc.lower()
            if netloc.startswith("www."):
                netloc = netloc[4:]

            path = parsed.path
            # Remove trailing slash normalization for file extensions
            if path.endswith("/") and len(path) > 1:
                path = path[:-1]

            # Filter query parameters
            query_dict = parse_qs(parsed.query)
            cleaned_params = {
                k: v for k, v in query_dict.items()
                if k.lower() not in cls.STRIP_PARAMS
            }

            # Normalize image resize query params if present (e.g. keeping standard dimensions)
            new_query = urlencode(cleaned_params, doseq=True)
            normalized = urllib.parse.urlunparse((scheme, netloc, path, parsed.params, new_query, ""))
            return normalized
        except Exception:
            return url

    @classmethod
    def is_valid_image_url(cls, url: str) -> bool:
        """Checks if URL is a plausible candidate image URL."""
        if not url or not isinstance(url, str):
            return False
        clean = url.lower()
        if clean.startswith("data:image"):
            return True
        if not clean.startswith(("http://", "https://")):
            return False
        # Reject non-image assets
        if any(clean.endswith(ext) for ext in [".svg", ".ico", ".css", ".js", ".html", ".htm"]):
            return False
        return True


# ============================================================================
# STEP 9: SOURCE-AWARE OFFICIAL PRODUCT PAGE EXTRACTION
# ============================================================================
# STEP 9: SOURCE-AWARE OFFICIAL PRODUCT PAGE EXTRACTION (HTTP FIRST)
# ============================================================================
def extract_best_url_from_srcset(srcset_str: str) -> Optional[str]:
    """Extracts highest resolution URL from a srcset string."""
    if not srcset_str or not isinstance(srcset_str, str):
        return None
    candidates = []
    for part in srcset_str.split(","):
        tokens = part.strip().split()
        if not tokens:
            continue
        url_part = tokens[0].strip()
        width = 0
        if len(tokens) > 1:
            m = re.search(r"(\d+)[wx]", tokens[1])
            if m:
                width = int(m.group(1))
        candidates.append((width, url_part))
    if candidates:
        candidates.sort(key=lambda x: x[0], reverse=True)
        return candidates[0][1]
    return None


def detect_and_sample_360_sequences(
    candidates_list: List[Dict[str, Any]],
    max_samples: int = 12
) -> List[Dict[str, Any]]:
    """
    Detects whether candidate images form a sequential multi-angle/360 frame series.
    If >= 8 sequential frames exist, samples 8-12 representative frames evenly spaced,
    tagging them as 360_SPIN.
    """
    seq_regex = re.compile(r'^(.*[_\-\/]|.*frame[_\-]?|.*_)(\d{1,4})(\.[a-zA-Z]{3,4}(?:\?.*)?)$', re.IGNORECASE)
    groups: Dict[str, List[Tuple[int, Dict[str, Any]]]] = {}
    non_sequence: List[Dict[str, Any]] = []

    for c in candidates_list:
        u = c.get("url", "")
        m = seq_regex.match(u)
        if m:
            prefix, seq_str, suffix = m.group(1), m.group(2), m.group(3)
            key = f"{prefix}___{suffix}"
            seq_num = int(seq_str)
            if key not in groups:
                groups[key] = []
            groups[key].append((seq_num, c))
        else:
            non_sequence.append(c)

    sampled_result: List[Dict[str, Any]] = list(non_sequence)

    for key, items in groups.items():
        if len(items) >= 8:
            # Genuine 360 spin sequence detected
            items.sort(key=lambda x: x[0])
            total_frames = len(items)
            n_samples = min(max_samples, max(8, total_frames))
            step = total_frames / n_samples
            sampled_indices = [int(i * step) for i in range(n_samples)]

            for s_idx in sampled_indices:
                frame_seq, cand_obj = items[s_idx]
                c_copy = dict(cand_obj)
                c_copy["source_type"] = "360_SPIN"
                c_copy["is_360_sequence"] = True
                c_copy["is_gallery"] = True
                c_copy["sequence_frame_index"] = frame_seq
                c_copy["sequence_total_frames"] = total_frames
                c_copy["provenance"] = f"360_sequence_frame_{frame_seq}_of_{total_frames}"
                sampled_result.append(c_copy)
        else:
            # Under 8 frames: retain as regular gallery images
            for _, cand_obj in items:
                c_copy = dict(cand_obj)
                c_copy["is_gallery"] = True
                sampled_result.append(c_copy)

    return sampled_result


def scrape_official_source_page_with_diagnostics(
    source_url: str,
    canonical_identity: Optional[CanonicalProductIdentity] = None,
    timeout_ms: int = 8000,
) -> Dict[str, Any]:
    """
    CR1-072 / CR1-075 / CR1-087:
    Extracts high-value product assets from an authoritative product page and
    returns explicit outcome classification alongside assets:
      - OFFICIAL_SUCCESS
      - OFFICIAL_PARTIAL
      - OFFICIAL_NO_MATCHES
      - OFFICIAL_BLOCKED
      - OFFICIAL_NETWORK_FAILURE
      - OFFICIAL_BROWSER_FAILURE
    Ensures deterministic cleanup of Playwright page, context, browser, and proxy.
    """
    if not source_url or not source_url.startswith("http"):
        return {
            "assets": [],
            "status": "OFFICIAL_BLOCKED",
            "error": "Official source URL must use HTTP or HTTPS.",
        }
    try:
        validate_remote_url(source_url, allow_localhost=False)
    except UnsafeRemoteURLError as ssrf_err:
        logger.warning(f"[SCRAPER SSRF GUARD] Blocked disallowed official source URL '{source_url}': {ssrf_err}")
        return {
            "assets": [],
            "status": "OFFICIAL_BLOCKED",
            "error": f"SSRF guard blocked URL: {ssrf_err}",
        }

    logger.info(f"[SCRAPER] Executing rich gallery & source-aware retrieval on: {source_url}")
    raw_discovered: List[Dict[str, Any]] = []
    seen_urls: Set[str] = set()

    parsed_domain = urlparse(source_url).netloc.lower()
    if parsed_domain.startswith("www."):
        parsed_domain = parsed_domain[4:]

    is_mfr = bool(canonical_identity and canonical_identity.canonical_brand and canonical_identity.canonical_brand.lower() in parsed_domain)
    default_source_type = "MANUFACTURER" if is_mfr else "RETAILER"

    def add_candidate(raw_u: str, alt_hint: str = "", query_tag: str = ""):
        norm_u = URLDeduplicator.normalize_url(raw_u, base_url=source_url)
        if not norm_u or not URLDeduplicator.is_valid_image_url(norm_u) or norm_u in seen_urls:
            return
        seen_urls.add(norm_u)

        alt_text = (alt_hint or "").lower()
        src_lower = norm_u.lower()

        target_ev = TargetEvidence.EXACT_MATCH.value
        angle = "Isometric Angle"
        if any(k in src_lower or k in alt_text for k in ["drawing", "masszeichnung", "dimension", "cad", "tech", "scale", "schematic"]):
            target_ev = TargetEvidence.TECHNICAL_DRAWING.value
            angle = "Front Reference"
        elif any(k in src_lower or k in alt_text for k in ["spare", "parts", "ersatzteil", "explosion", "component", "waste"]):
            target_ev = TargetEvidence.SPARE_PARTS.value
            angle = "Isometric Angle"
        elif any(k in src_lower or k in alt_text for k in ["front", "elevation"]):
            target_ev = TargetEvidence.FRONT.value
            angle = "Front Reference"
        elif any(k in src_lower or k in alt_text for k in ["side", "profile", "left", "right"]):
            target_ev = TargetEvidence.SIDE.value
            angle = "Side Profile"
        elif any(k in src_lower or k in alt_text for k in ["rear", "back"]):
            target_ev = TargetEvidence.REAR.value
            angle = "Rear View"
        elif any(k in src_lower or k in alt_text for k in ["top", "planar"]):
            target_ev = TargetEvidence.TOP.value
            angle = "Front Reference"
        elif any(k in src_lower or k in alt_text for k in ["bottom", "underside", "under"]):
            target_ev = TargetEvidence.BOTTOM.value
            angle = "Rear View"

        title = alt_text.title() if alt_text else f"Official Portal Photo ({target_ev})"

        raw_discovered.append({
            "url": norm_u,
            "source_page_url": source_url,
            "source_domain": parsed_domain,
            "source_engine": "official_source",
            "source_tier": "Official Page Resource",
            "source_type": default_source_type,
            "priority": 1.00,
            "target_evidence": target_ev,
            "branch_angle": angle,
            "title": title,
            "query": f"site:{parsed_domain}",
            "is_gallery": True,
            "is_360_sequence": False
        })

    # 1. Fast HTTP + BeautifulSoup extraction (< 300ms) (SSRF/size guarded)
    http_error_msg: Optional[str] = None
    http_blocked = False
    try:
        html_bytes, _, _ = safe_http_get_bytes(
            source_url,
            headers={"User-Agent": DEFAULT_USER_AGENT},
            timeout=(2.5, 5.0),
            max_bytes=MAX_HTML_DOWNLOAD_BYTES,
            allowed_content_prefixes=("text/html", "application/xhtml+xml", "text/plain"),
            allow_localhost=False,
        )
        if html_bytes:
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(html_bytes.decode("utf-8", errors="replace"), "html.parser")

            # A. DOM Image Elements (img, picture, source)
            for img_tag in soup.find_all(["img", "source"]):
                # Check srcset for highest resolution candidate first
                srcset_val = img_tag.get("srcset")
                if srcset_val:
                    best_u = extract_best_url_from_srcset(srcset_val)
                    if best_u:
                        add_candidate(best_u, alt_hint=img_tag.get("alt") or "")

                # Standard and high-res image attributes
                for attr in ["data-zoom-image", "data-large-img", "data-large", "data-high-res", "src", "data-src", "data-desktop-src"]:
                    val = img_tag.get(attr)
                    if val:
                        add_candidate(val, alt_hint=img_tag.get("alt") or "")

            # B. JSON-LD Schema.org Structured Data
            for script in soup.find_all("script", type="application/ld+json"):
                try:
                    s_content = script.string or ""
                    if not s_content.strip():
                        continue
                    ld_data = json.loads(s_content)
                    items = ld_data if isinstance(ld_data, list) else [ld_data]
                    for it in items:
                        if isinstance(it, dict):
                            img_field = it.get("image")
                            if isinstance(img_field, str):
                                add_candidate(img_field, alt_hint=it.get("name") or "Product Image")
                            elif isinstance(img_field, list):
                                for u in img_field:
                                    if isinstance(u, str):
                                        add_candidate(u, alt_hint=it.get("name") or "Product Gallery Image")
                                    elif isinstance(u, dict) and u.get("url"):
                                        add_candidate(u["url"], alt_hint=it.get("name") or "Product Gallery Image")
                except Exception:
                    pass

            # C. Embedded JSON / Script Media Arrays
            for script in soup.find_all("script"):
                s_txt = script.string or ""
                if not s_txt or len(s_txt) < 30:
                    continue
                if any(k in s_txt for k in ["gallery", "media", "images", "360", "spin"]):
                    matches = re.findall(r'["\'](https?://[^"\'\s]+\.(?:jpg|jpeg|png|webp)(?:\?[^"\'\s]*)?)["\']', s_txt, re.IGNORECASE)
                    for m_url in matches:
                        add_candidate(m_url, alt_hint="Embedded Gallery Asset")
    except UnsafeRemoteURLError as e:
        http_error_msg = str(e)
        msg_l = http_error_msg.lower()
        http_blocked = any(tok in msg_l for tok in ["403", "401", "429", "ssrf", "blocked", "forbidden"])
        logger.warning(f"HTTP official page extraction blocked/unsafe for {source_url}: {e}")
    except Exception as e:
        http_error_msg = str(e)
        logger.warning(f"HTTP official page extraction failed for {source_url}: {e}")

    # 2. Playwright Headless Fallback only if HTTP returned insufficient assets (SPA / dynamic JS)
    pw_error_msg: Optional[str] = None
    if len(raw_discovered) < 2 and not (http_blocked and "ssrf" in (http_error_msg or "").lower()):
        browser = None
        context = None
        page = None
        proxy_srv: Optional[SSRFGuardingProxy] = None
        try:
            from playwright.sync_api import sync_playwright
            launch_kwargs: Dict[str, Any] = {
                "headless": True,
                "args": get_hardened_chromium_launch_args(),
            }
            try:
                proxy_srv = SSRFGuardingProxy(allow_localhost=False, cancellation_check=cancellation_check)
                proxy_url = proxy_srv.start()
                if proxy_url:
                    launch_kwargs["proxy"] = {"server": proxy_url}
            except Exception:
                proxy_srv = None

            with sync_playwright() as p:
                browser = p.chromium.launch(**launch_kwargs)
                context = browser.new_context(
                    user_agent=DEFAULT_USER_AGENT,
                    viewport={"width": 1920, "height": 1080},
                    service_workers="block",
                )
                attach_ssrf_route_guard(context, allow_localhost=False)
                page = context.new_page()
                page.goto(source_url, wait_until="domcontentloaded", timeout=timeout_ms)
                page.wait_for_timeout(400)
                page.evaluate("window.scrollBy(0, 1000)")
                page.wait_for_timeout(300)

                # Look for spare parts or media tabs if present (e.g. Hansgrohe #spareparts)
                try:
                    spare_tab = page.locator("a[href*='spareparts'], a[href*='ersatzteile'], button:has-text('Spare parts'), button:has-text('Technical data')")
                    if spare_tab.count() > 0:
                        spare_tab.first.click(timeout=800)
                        page.wait_for_timeout(300)
                except Exception:
                    pass

                for img in page.locator("img, picture source").all():
                    srcset_val = img.get_attribute("srcset")
                    if srcset_val:
                        best_u = extract_best_url_from_srcset(srcset_val)
                        if best_u:
                            add_candidate(best_u, alt_hint=img.get_attribute("alt") or "")

                    for attr in ["data-zoom-image", "data-large-img", "data-large", "data-high-res", "src", "data-src", "data-desktop-src"]:
                        val = img.get_attribute(attr)
                        if val:
                            add_candidate(val, alt_hint=img.get_attribute("alt") or "")
        except Exception as e:
            pw_error_msg = str(e)
            logger.warning(f"Playwright official page scrape failed for {source_url}: {e}")
        finally:
            if page is not None:
                try:
                    page.close()
                except Exception:
                    pass
            if context is not None:
                try:
                    context.close()
                except Exception:
                    pass
            if browser is not None:
                try:
                    browser.close()
                except Exception:
                    pass
            if proxy_srv is not None:
                try:
                    proxy_srv.close()
                except Exception:
                    pass

    # 3. Detect and sample 360/spin sequences
    final_candidates = detect_and_sample_360_sequences(raw_discovered, max_samples=12)
    has_360 = any(c.get("is_360_sequence") for c in final_candidates)
    logger.info(f"[SCRAPER] Extracted {len(final_candidates)} assets from {source_url} (has_360={has_360}, has_gallery={len(final_candidates) > 1})")

    combined_err = pw_error_msg or http_error_msg
    if final_candidates:
        status = "OFFICIAL_PARTIAL" if (http_error_msg or pw_error_msg) else "OFFICIAL_SUCCESS"
    elif http_blocked or (pw_error_msg and any(t in pw_error_msg.lower() for t in ["403", "401", "blocked"])):
        status = "OFFICIAL_BLOCKED"
    elif pw_error_msg:
        status = "OFFICIAL_BROWSER_FAILURE"
    elif http_error_msg:
        status = "OFFICIAL_NETWORK_FAILURE"
    else:
        status = "OFFICIAL_NO_MATCHES"

    return {
        "assets": final_candidates,
        "status": status,
        "error": combined_err,
        "http_error": http_error_msg,
        "playwright_error": pw_error_msg,
    }


# ============================================================================
# STEP 7: PARALLEL SEARCH HARVESTER WITH PLAYWRIGHT FALLBACK
# ============================================================================
class PlaywrightSearchEngine:
    """
    Search engine that utilizes Playwright to extract genuine image results
    from Bing Image search containers while strictly filtering out sidebars,
    trending carousels, and arbitrary page scripts.
    Guarantees bounded completion times, query provenance, and leak-free resource disposal.
    """

    @classmethod
    def should_attempt_unquoted_retry(cls, query: str, results_count: int) -> Tuple[bool, Optional[str]]:
        """
        Determines if a strict quoted query with zero valid results qualifies for
        one controlled unquoted retry.
        Rules:
        - Only retry when strict query produced 0 valid results.
        - Query must contain quotes ('"' in query).
        - Unquoted query must be non-empty and different from the original query.
        """
        if results_count > 0:
            return False, None
        if '"' not in query:
            return False, None
        unquoted = re.sub(r'"+', '', query).strip()
        unquoted = re.sub(r'\s+', ' ', unquoted)
        if not unquoted or unquoted == query.strip():
            return False, None
        return True, unquoted

    @classmethod
    def extract_records_from_html(cls, html_content: str) -> List[Dict[str, Any]]:
        """
        Strictly extracts genuine Bing image result records from HTML.
        Only accepts records residing inside genuine result containers (.imgpt, .iuscp, [data-idx], .dgControl).
        Rejects any murls originating from trending, sidebar, carousel, or arbitrary page scripts.
        """
        if not html_content:
            return []
        try:
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(html_content, "html.parser")
            records = []
            excluded_pattern = re.compile(r"sidebar|carousel|trending|irh|related|b_ans|b_explore|slide", re.I)
            container_pattern = re.compile(r"imgpt|iuscp|dgControl", re.I)

            anchors = soup.find_all("a", class_="iusc")
            for a in anchors:
                # Exclude trending / sidebar / carousel
                if a.find_parent(class_=excluded_pattern) or a.find_parent(id=re.compile(r"b_side|irh", re.I)):
                    continue
                # Require genuine result container
                if not (a.find_parent(class_=container_pattern) or a.find_parent(attrs={"data-idx": True})):
                    continue

                m_attr = a.get("m")
                if not m_attr:
                    continue
                try:
                    data = json.loads(m_attr)
                    murl = data.get("murl")
                    if not murl or not murl.startswith("http"):
                        continue
                    if not URLDeduplicator.is_valid_image_url(murl):
                        continue
                    records.append({
                        "murl": murl,
                        "turl": data.get("turl", ""),
                        "purl": data.get("purl", ""),
                        "title": data.get("t", ""),
                        "desc": data.get("desc", "")
                    })
                except Exception:
                    continue
            return records
        except Exception as e:
            logger.debug(f"[SCRAPER] extract_records_from_html error: {e}")
            return []

    @classmethod
    def _execute_bing_query(
        cls,
        page: Any,
        query_str: str,
        max_results: int,
        timeout_ms: int = 6000
    ) -> List[Dict[str, Any]]:
        b_url = f"https://www.bing.com/images/search?q={urllib.parse.quote(query_str)}&form=HDRSC2&first=1"
        try:
            page.goto(b_url, wait_until="domcontentloaded", timeout=timeout_ms)
        except Exception as nav_err:
            logger.debug(f"[SCRAPER] Bing navigation timeout/error for '{query_str}': {nav_err}")
            raise RuntimeError(f"Navigation failed for Bing query '{query_str}': {nav_err}") from nav_err

        try:
            page.wait_for_selector("a.iusc, div.imgpt", timeout=min(3000, timeout_ms))
        except Exception:
            pass

        # In-browser DOM extraction targeting genuine containers and excluding trending/sidebars/no-result carousels
        raw_items = page.evaluate("""() => {
            const noResBanner = document.querySelector('#b_results .b_no, .noResults, [class*="noRes"], .dgNoRes');
            const bodyText = (document.body && document.body.innerText ? document.body.innerText : '').toLowerCase();
            if (noResBanner || bodyText.includes('there are no results for') || bodyText.includes('no results found for')) {
                return [];
            }
            const items = [];
            const anchors = document.querySelectorAll(
                'div.imgpt a.iusc, div.iuscp a.iusc, ul.dgControl_list a.iusc, [data-idx] a.iusc, a.iusc'
            );
            anchors.forEach((a) => {
                // Strictly exclude non-search elements (sidebars, trending carousel, explore, visual search widgets, ads)
                if (a.closest('#b_side, .carousel, .trending, #irh, .irh, .b_ans, .related, .sidebar, .b_explore, .slide, .b_vList, .b_rich, .b_ad, .ads, .visualSearch, .b_top, #b_header, [data-tag="trending"]')) {
                    return;
                }
                // Strictly require a valid search result card ancestor
                if (!a.closest('.imgpt, .iuscp, [data-idx], .dgControl, .dgControl_list')) {
                    return;
                }
                const m = a.getAttribute('m');
                if (!m) return;
                try {
                    const data = JSON.parse(m);
                    if (data && data.murl && data.murl.startsWith('http')) {
                        items.push({
                            murl: data.murl,
                            turl: data.turl || '',
                            purl: data.purl || '',
                            title: data.t || '',
                            desc: data.desc || ''
                        });
                    }
                } catch (e) {}
            });
            return items;
        }""")

        valid_items: List[Dict[str, Any]] = []
        for it in raw_items:
            murl = it.get("murl")
            if not murl:
                continue
            if URLDeduplicator.is_valid_image_url(murl):
                parsed_u = urlparse(murl)
                netloc = parsed_u.netloc.lower()
                # Exclude internal search engines / redirect links
                if not any(blocked in netloc for blocked in ["bing.com", "bing.net", "microsoft.com", "duckduckgo.com"]):
                    valid_items.append(it)
                elif "th?id=" in murl:
                    # Bing thumbnail image URL
                    valid_items.append(it)

            if len(valid_items) >= max_results * 2:
                break

        return valid_items

    @classmethod
    def search_queries_batch(
        cls,
        queries: List[PlannedQuery],
        max_results_per_query: int = 6,
        max_concurrency: int = 1,
        timeout_ms: int = 6000,
        cancellation_check: Optional[Any] = None,
        query_log_out: Optional[List[Dict[str, Any]]] = None
    ) -> List[Dict[str, Any]]:
        """
        Executes a batch of planned search queries SEQUENTIALLY within a single hardened
        Playwright browser session (`max_concurrency` is retained only for signature compatibility;
        browser search always runs sequentially to keep workstation memory safe, CR1-073).
        """
        if not queries:
            return []

        if max_concurrency and int(max_concurrency) > 1:
            logger.debug(f"[SCRAPER] Running Playwright browser queries sequentially (single context; ignoring legacy max_concurrency={max_concurrency}).")

        clean_queries = [q for q in queries if q.query and q.query.strip()]
        if not clean_queries:
            return []

        harvested_results: List[Dict[str, Any]] = []
        existing_urls: Set[str] = set()

        if cancellation_check and cancellation_check():
            return []

        browser = None
        context = None
        page = None
        proxy_srv: Optional[SSRFGuardingProxy] = None
        try:
            from playwright.sync_api import sync_playwright
            launch_kwargs: Dict[str, Any] = {
                "headless": True,
                "args": get_hardened_chromium_launch_args(),
            }
            try:
                proxy_srv = SSRFGuardingProxy(allow_localhost=False, cancellation_check=cancellation_check)
                proxy_url = proxy_srv.start()
                if proxy_url:
                    launch_kwargs["proxy"] = {"server": proxy_url}
            except Exception:
                proxy_srv = None

            with sync_playwright() as p:
                browser = p.chromium.launch(**launch_kwargs)
                context = browser.new_context(
                    user_agent=DEFAULT_USER_AGENT,
                    viewport={"width": 1280, "height": 800},
                    service_workers="block",
                )
                attach_ssrf_route_guard(context, allow_localhost=False)
                page = context.new_page()

                for pq in clean_queries:
                    if cancellation_check and cancellation_check():
                        break

                    q_start = time.time()
                    current_q = pq.query.strip()
                    q_error_msg: Optional[str] = None
                    try:
                        records = cls._execute_bing_query(
                            page=page,
                            query_str=current_q,
                            max_results=max_results_per_query,
                            timeout_ms=timeout_ms
                        )
                    except Exception as q_exc:
                        records = []
                        q_error_msg = str(q_exc)

                    is_retry = False
                    retry_q_str = None

                    # Strict quoted query -> unquoted retry if zero valid containers found
                    if not q_error_msg and not (cancellation_check and cancellation_check()):
                        should_retry, unquoted = cls.should_attempt_unquoted_retry(current_q, len(records))
                        if should_retry and unquoted:
                            logger.info(
                                f"[RETRIEVAL] Strict query '{current_q}' yielded 0 valid containers. "
                                f"Executing controlled unquoted retry: '{unquoted}'"
                            )
                            try:
                                retry_records = cls._execute_bing_query(
                                    page=page,
                                    query_str=unquoted,
                                    max_results=max_results_per_query,
                                    timeout_ms=timeout_ms
                                )
                            except Exception as rq_exc:
                                retry_records = []
                                q_error_msg = str(rq_exc)
                            if retry_records:
                                records = retry_records
                                is_retry = True
                                retry_q_str = unquoted
                                current_q = unquoted

                    added_for_q = 0
                    for rank, rec in enumerate(records[:max_results_per_query], start=1):
                        murl = rec["murl"]
                        norm_u = URLDeduplicator.normalize_url(murl)
                        if norm_u in existing_urls or not URLDeduplicator.is_valid_image_url(norm_u):
                            continue
                        existing_urls.add(norm_u)

                        purl = rec.get("purl", "")
                        domain = urlparse(purl).netloc.lower() if purl else "bing.com"
                        if domain.startswith("www."):
                            domain = domain[4:]

                        title = rec.get("title") or f"{pq.angle_tag} Photo"
                        turl = rec.get("turl", "")
                        added_for_q += 1

                        harvested_results.append({
                            "url": norm_u,
                            "original_image_url": murl,
                            "thumbnail_url": turl,
                            "source_page_url": purl,
                            "source_domain": domain,
                            "source_engine": "bing_playwright",
                            "source_tier": f"Pass {pq.pass_stage} ({pq.query_family.value})",
                            "priority": pq.priority,
                            "pass_stage": pq.pass_stage,
                            "target_evidence": pq.target_evidence,
                            "branch_angle": pq.angle_tag,
                            "title": title,
                            "snippet": rec.get("desc", ""),
                            "alt_text": rec.get("alt", ""),
                            "query": current_q,
                            "original_query": pq.query,
                            "retry_query": retry_q_str,
                            "is_unquoted_retry": is_retry,
                            "rank": rank,
                            "query_family": pq.query_family.value,
                            "expected_information": pq.expected_information
                        })

                    if query_log_out is not None:
                        query_log_out.append({
                            "query": current_q,
                            "original_query": pq.query,
                            "retry_query": retry_q_str,
                            "is_unquoted_retry": is_retry,
                            "pass_stage": pq.pass_stage,
                            "query_family": pq.query_family.value,
                            "target_evidence": pq.target_evidence,
                            "raw_results_found": len(records[:max_results_per_query]),
                            "unique_added": added_for_q,
                            "duration_ms": int((time.time() - q_start) * 1000),
                            "status": "error" if q_error_msg else ("ok" if records else "empty"),
                            "error": q_error_msg
                        })
        except Exception as e:
            logger.error(f"[SCRAPER] Playwright search engine exception: {e}")
            if query_log_out is not None:
                query_log_out.append({
                    "query": clean_queries[0].query if clean_queries else "",
                    "pass_stage": clean_queries[0].pass_stage if clean_queries else 0,
                    "query_family": clean_queries[0].query_family.value if clean_queries else "",
                    "raw_results_found": 0,
                    "unique_added": 0,
                    "duration_ms": 0,
                    "status": "error",
                    "error": str(e)
                })
        finally:
            if page:
                try:
                    page.close()
                except Exception:
                    pass
            if context:
                try:
                    context.close()
                except Exception:
                    pass
            if browser:
                try:
                    browser.close()
                except Exception:
                    pass
            if proxy_srv is not None:
                try:
                    proxy_srv.close()
                except Exception:
                    pass

        return harvested_results


# ============================================================================
# MAIN SCRAPING PIPELINE MANAGER (RETRIEVAL V2)
# ============================================================================
class ScrapingPipelineManager:
    """
    Orchestrates the Retrieval V2 staged retrieval pipeline:
      Pass 1: Exact product + Source domain + Official page extraction
      Pass 2: Product viewpoints
      Pass 3: Technical & components
      Pass 4: Category / fallback
    """

    def __init__(self, engine: Optional[DinoV2Engine] = None):
        self.dinov2_engine = engine or get_dinov2_engine()

    def _fetch_image_in_memory(self, url: str, timeout: int = 4) -> Optional[Tuple[Image.Image, bytes]]:
        """Downloads an image safely and verifies minimum dimensions in RAM."""
        approved_local = resolve_approved_image_path(url)
        if approved_local is not None:
            try:
                raw = approved_local.read_bytes()
                img = Image.open(io.BytesIO(raw)).convert("RGB")
                if img.width >= MIN_IMAGE_DIMENSION and img.height >= MIN_IMAGE_DIMENSION:
                    return img, raw
            except Exception:
                return None

        try:
            raw, _, _ = safe_http_get_bytes(
                url,
                headers={"User-Agent": DEFAULT_USER_AGENT},
                timeout=(2.0, float(timeout)),
                max_bytes=MAX_IMAGE_DOWNLOAD_BYTES,
                allowed_content_prefixes=("image/", "application/octet-stream"),
                allow_localhost=False,
            )
            if len(raw) > 1024:
                img = Image.open(io.BytesIO(raw)).convert("RGB")
                if img.width >= MIN_IMAGE_DIMENSION and img.height >= MIN_IMAGE_DIMENSION:
                    return img, raw
        except Exception:
            pass
        return None

    def execute_pipeline(
        self,
        seed_image: Optional[Union[str, Path, Image.Image]] = None,
        target_queries: Optional[List[str]] = None,
        max_candidates: int = 12,
        similarity_threshold: float = 0.55,
        dynamic_urls: Optional[List[str]] = None,
        product_title: str = "",
        product_sku: str = "",
        product_id: str = "",
        model_number: str = "",
        article_number: str = "",
        part_number: str = "",
        brand: str = "",
        category: str = "",
        user_prompt: str = "",
        cancellation_check: Optional[Any] = None,
        progress_callback: Optional[Any] = None
    ) -> Dict[str, Any]:
        """
        Executes the Retrieval V2 multi-stage discovery and filtering pipeline.
        Supports cooperative cancellation tokens and real-time progress callbacks.
        """
        t_pipeline_start = time.time()
        telemetry_timing = {}

        if cancellation_check and cancellation_check():
            return {"cancelled": True, "candidates": []}

        if progress_callback:
            progress_callback("Normalizing Product Identity", 0.15)

        # -------------------------------------------------------------
        # STEP 2 & 3: BUILD CANONICAL PRODUCT IDENTITY
        # -------------------------------------------------------------
        t0 = time.time()
        raw_identity = ProductIdentity(
            internal_id=product_id or None,
            brand=brand or None,
            product_name=product_title or "",
            model_number=model_number or product_sku or None,
            article_number=article_number or None,
            part_number=part_number or None,
            sku=product_sku or None,
            category=category or None,
            source_urls=dynamic_urls or [],
            user_prompt=user_prompt or None
        )
        canonical_identity = normalize_product_identity(raw_identity)
        telemetry_timing["identity_normalization_ms"] = int((time.time() - t0) * 1000)

        logger.info(
            f"[PRODUCT IDENTITY] Canonical Brand='{canonical_identity.canonical_brand}', "
            f"Name='{canonical_identity.canonical_product_name}', Model='{canonical_identity.canonical_model}', "
            f"Category='{canonical_identity.canonical_category}', Attributes={canonical_identity.canonical_attributes}"
        )

        if cancellation_check and cancellation_check():
            return {"cancelled": True, "candidates": []}

        # -------------------------------------------------------------
        # STEP 4 & 5: STAGED QUERY PLANNING
        # -------------------------------------------------------------
        if progress_callback:
            progress_callback("Planning Staged Queries", 0.25)

        t0 = time.time()
        planned_queries = QueryPlanner.plan(canonical_identity)
        if target_queries:
            seen_q_texts = {q.query.strip().lower() for q in planned_queries if q.query}
            user_planned: List[PlannedQuery] = []
            for raw_tq in target_queries:
                clean_tq = sanitize_query_against_internal_leakage(str(raw_tq or "").strip(), canonical_identity)
                if not clean_tq or clean_tq.lower() in seen_q_texts:
                    continue
                seen_q_texts.add(clean_tq.lower())
                user_planned.append(
                    PlannedQuery(
                        query=clean_tq,
                        query_family=QueryFamily.EXACT_PRODUCT,
                        priority=1.0,
                        pass_stage=1,
                        target_evidence=TargetEvidence.EXACT_MATCH.value,
                        expected_information="User-approved search query",
                        angle_tag="Front Reference",
                    )
                )
            if user_planned:
                planned_queries = user_planned + planned_queries
                logger.info(f"[QUERY PLANNER] Prepended {len(user_planned)} user-approved target_queries into Pass 1")
        telemetry_timing["query_planning_ms"] = int((time.time() - t0) * 1000)

        logger.info(f"[QUERY PLANNER] Generated {len(planned_queries)} structured queries across 4 passes")

        if cancellation_check and cancellation_check():
            return {"cancelled": True, "candidates": []}

        # -------------------------------------------------------------
        # STEP 6 & 7: STAGED RETRIEVAL EXECUTION (Pass 1 -> Pass 2 -> Pass 3)
        # -------------------------------------------------------------
        import inspect
        _cb_accepts_meta = False
        if progress_callback:
            try:
                sig = inspect.signature(progress_callback)
                _cb_accepts_meta = len(sig.parameters) >= 3 or any(
                    p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values()
                )
            except Exception:
                _cb_accepts_meta = False

        def emit_progress(phase_txt: str, pct: float, meta: Optional[Dict[str, Any]] = None):
            if not progress_callback:
                return
            if _cb_accepts_meta:
                progress_callback(phase_txt, pct, meta or {})
            else:
                progress_callback(phase_txt, pct)

        emit_progress("Harvesting Multi-Source Candidates", 0.40)

        all_raw_candidates: List[Dict[str, Any]] = []
        discovered_sources: List[Dict[str, Any]] = []
        query_log: List[Dict[str, Any]] = []
        t0 = time.time()

        # Step 6a: Official Source Page Extraction (High Priority)
        official_source_outcomes: List[Dict[str, Any]] = []
        if canonical_identity.source_urls:
            for s_url in canonical_identity.source_urls:
                if cancellation_check and cancellation_check():
                    return {"cancelled": True, "candidates": []}
                s_start = time.time()
                diag = scrape_official_source_page_with_diagnostics(s_url, canonical_identity)
                source_assets = diag.get("assets") or []
                off_status = diag.get("status", "OFFICIAL_NO_MATCHES")
                off_error = diag.get("error")
                official_source_outcomes.append({
                    "url": s_url,
                    "status": off_status,
                    "error": off_error,
                    "media_count": len(source_assets),
                })
                for a in source_assets:
                    a.setdefault("original_image_url", a.get("url", ""))
                all_raw_candidates.extend(source_assets)

                parsed_d = urlparse(s_url).netloc.lower()
                if parsed_d.startswith("www."):
                    parsed_d = parsed_d[4:]
                is_mfr = bool(canonical_identity.canonical_brand and canonical_identity.canonical_brand.lower() in parsed_d)
                has_360 = any(a.get("is_360_sequence") for a in source_assets)
                has_gal = len(source_assets) > 1

                discovered_sources.append({
                    "url": s_url,
                    "source_type": "MANUFACTURER" if is_mfr else "RETAILER",
                    "identity_confidence": 0.99 if is_mfr else 0.88,
                    "media_count": len(source_assets),
                    "has_gallery": has_gal,
                    "has_360": has_360,
                    "official_status": off_status,
                    "error": off_error,
                })
                is_off_err = off_status in ("OFFICIAL_BLOCKED", "OFFICIAL_NETWORK_FAILURE", "OFFICIAL_BROWSER_FAILURE", "OFFICIAL_PARTIAL")
                query_log.append({
                    "query": s_url,
                    "original_query": s_url,
                    "retry_query": None,
                    "is_unquoted_retry": False,
                    "pass_stage": 0,
                    "query_family": "OFFICIAL_SOURCE_URL",
                    "target_evidence": "OFFICIAL_PORTAL",
                    "raw_results_found": len(source_assets),
                    "unique_added": len(source_assets),
                    "duration_ms": int((time.time() - s_start) * 1000),
                    "status": "error" if (is_off_err and not source_assets) else ("ok" if source_assets else "empty"),
                    "official_status": off_status,
                    "error": off_error
                })

        # Step 6b: Pass 1 Search Execution (Exact Identity + Source Domain)
        pass_1_queries = [q for q in planned_queries if q.pass_stage == 1]
        logger.info(f"[SCRAPER] Executing Pass 1 ({len(pass_1_queries)} exact & domain queries)")
        pass_1_results = PlaywrightSearchEngine.search_queries_batch(
            pass_1_queries, max_results_per_query=6, cancellation_check=cancellation_check, query_log_out=query_log
        )
        all_raw_candidates.extend(pass_1_results)

        if cancellation_check and cancellation_check():
            return {"cancelled": True, "candidates": []}

        # Step 6c: Pass 2 Search Execution (Viewpoints)
        pass_2_queries = [q for q in planned_queries if q.pass_stage == 2]
        logger.info(f"[SCRAPER] Executing Pass 2 ({len(pass_2_queries)} viewpoint queries)")
        pass_2_results = PlaywrightSearchEngine.search_queries_batch(
            pass_2_queries, max_results_per_query=5, cancellation_check=cancellation_check, query_log_out=query_log
        )
        all_raw_candidates.extend(pass_2_results)

        if cancellation_check and cancellation_check():
            return {"cancelled": True, "candidates": []}

        # Step 6d: Pass 3 Search Execution (Technical & Components)
        if cancellation_check and cancellation_check():
            return {"cancelled": True, "candidates": []}
        pass_3_results = []
        if len(all_raw_candidates) < max_candidates * 4:
            pass_3_queries = [q for q in planned_queries if q.pass_stage == 3]
            logger.info(f"[SCRAPER] Executing Pass 3 ({len(pass_3_queries)} technical queries)")
            pass_3_results = PlaywrightSearchEngine.search_queries_batch(
                pass_3_queries, max_results_per_query=4, cancellation_check=cancellation_check, query_log_out=query_log
            )
            all_raw_candidates.extend(pass_3_results)

        # Step 6e: Pass 4 Search Execution (Category pass if needed)
        if cancellation_check and cancellation_check():
            return {"cancelled": True, "candidates": []}
        pass_4_results = []
        if len(all_raw_candidates) < max_candidates * 2:
            pass_4_queries = [q for q in planned_queries if q.pass_stage == 4]
            if pass_4_queries:
                logger.info(f"[SCRAPER] Executing Pass 4 ({len(pass_4_queries)} queries)")
                pass_4_results = PlaywrightSearchEngine.search_queries_batch(
                    pass_4_queries, max_results_per_query=4, cancellation_check=cancellation_check, query_log_out=query_log
                )
                all_raw_candidates.extend(pass_4_results)

        search_media_count = len(pass_1_results) + len(pass_2_results) + len(pass_3_results) + len(pass_4_results)
        if search_media_count > 0:
            discovered_sources.append({
                "url": "https://www.bing.com/images",
                "source_type": "IMAGE_SEARCH",
                "identity_confidence": 0.85,
                "media_count": search_media_count,
                "has_gallery": False,
                "has_360": False
            })

        telemetry_timing["search_and_harvest_ms"] = int((time.time() - t0) * 1000)

        if cancellation_check and cancellation_check():
            return {"cancelled": True, "candidates": []}

        # -------------------------------------------------------------
        # STEP 8: PRE-DOWNLOAD URL NORMALIZATION, DISCOVERY LOG & DEDUP
        # -------------------------------------------------------------
        def _build_partial_snapshot(
            phase_label: str,
            raw_list: List[Dict[str, Any]],
            ver_list: Optional[List[Dict[str, Any]]] = None,
            unc_list: Optional[List[Dict[str, Any]]] = None,
            rej_list: Optional[List[Dict[str, Any]]] = None,
            dup_list: Optional[List[Dict[str, Any]]] = None,
        ) -> Dict[str, Any]:
            ver_l = ver_list or []
            unc_l = unc_list or []
            rej_l = rej_list or []
            dup_l = dup_list or []
            return {
                "success": True,
                "partial": True,
                "current_phase": phase_label,
                "verified_candidates": ver_l,
                "candidates": ver_l,
                "uncertain_candidates": unc_l,
                "rejected_candidates": rej_l,
                "duplicate_candidates": dup_l,
                "raw_discoveries": raw_list,
                "query_log": list(query_log),
                "sources": list(discovered_sources),
                "elapsed_time_sec": round(time.time() - t_pipeline_start, 2),
                "validation_status_info": VLMViewpointClassifier.get_service_status(),
                "research_summary": {
                    "partial": True,
                    "raw_discovered": len(raw_list),
                    "verified": len(ver_l),
                    "uncertain": len(unc_l),
                    "rejected": len(rej_l),
                    "duplicates": len(dup_l),
                    "queries_executed": len(query_log),
                },
            }

        emit_progress(
            "Deduplicating & Downloading Candidates",
            0.60,
            {
                "query_log": query_log,
                "partial_results": _build_partial_snapshot(
                    "Deduplicating & Downloading Candidates",
                    all_raw_candidates,
                ),
            },
        )

        raw_discoveries: List[Dict[str, Any]] = []
        raw_disc_by_id: Dict[str, Dict[str, Any]] = {}
        duplicate_cards: List[Dict[str, Any]] = []
        invalid_url_count = 0
        url_dup_count = 0

        t0 = time.time()
        deduped_candidates: List[Dict[str, Any]] = []
        seen_image_keys: Dict[str, str] = {}

        def _register_raw_discovery(src_item: Dict[str, Any], is_fb: bool = False) -> Dict[str, Any]:
            cid = str(src_item.get("id") or f"img-{uuid.uuid4().hex[:8]}")
            orig_u = src_item.get("original_image_url") or src_item.get("url") or ""
            rec = {
                "id": cid,
                "url": orig_u,
                "original_image_url": orig_u,
                "thumbnail_url": src_item.get("thumbnail_url", ""),
                "source_page_url": src_item.get("source_page_url", ""),
                "source_domain": src_item.get("source_domain", ""),
                "source_engine": src_item.get("source_engine", "bing_playwright"),
                "title": src_item.get("title", "Product View"),
                "query": src_item.get("query", ""),
                "original_query": src_item.get("original_query", src_item.get("query", "")),
                "retry_query": src_item.get("retry_query"),
                "is_unquoted_retry": bool(src_item.get("is_unquoted_retry", False)),
                "query_family": src_item.get("query_family", ""),
                "pass_stage": src_item.get("pass_stage", 1),
                "rank": src_item.get("rank", 1),
                "image_dimensions": src_item.get("image_dimensions"),
                "discovery_status": "discovered",
                "is_fallback": is_fb,
                "duplicate_of": None,
                "duplicate_type": None
            }
            raw_discoveries.append(rec)
            raw_disc_by_id[cid] = rec
            return rec

        for cand in all_raw_candidates:
            disc = _register_raw_discovery(cand, is_fb=False)
            cid = disc["id"]
            raw_u = cand.get("url", "")
            norm_u = URLDeduplicator.normalize_url(raw_u)
            if not URLDeduplicator.is_valid_image_url(norm_u):
                disc["discovery_status"] = "invalid_url"
                invalid_url_count += 1
                continue

            if norm_u in seen_image_keys:
                canonical_cid = seen_image_keys[norm_u]
                disc["discovery_status"] = "url_duplicate"
                disc["duplicate_of"] = canonical_cid
                disc["duplicate_type"] = "url_duplicate"
                url_dup_count += 1
                duplicate_cards.append({
                    "id": cid,
                    "url": norm_u,
                    "original_image_url": disc["original_image_url"],
                    "source_url": norm_u,
                    "thumbnail_url": cand.get("thumbnail_url", ""),
                    "source_page_url": cand.get("source_page_url", ""),
                    "source_domain": cand.get("source_domain", ""),
                    "title": cand.get("title", "Product View"),
                    "source": cand.get("source_tier", "Duplicate URL"),
                    "source_type": cand.get("source_type", "IMAGE_SEARCH"),
                    "source_engine": cand.get("source_engine", "bing_playwright"),
                    "query": cand.get("query", ""),
                    "retrieval_query": cand.get("query", ""),
                    "original_query": cand.get("original_query", cand.get("query", "")),
                    "retry_query": cand.get("retry_query"),
                    "is_unquoted_retry": bool(cand.get("is_unquoted_retry", False)),
                    "rank": cand.get("rank", 1),
                    "query_family": cand.get("query_family", ""),
                    "validation_status": "DUPLICATE",
                    "verification_status": "DUPLICATE",
                    "status": "DUPLICATE",
                    "selected": False,
                    "is_best_reference": False,
                    "ai_recommended": False,
                    "recommendation_reason": None,
                    "duplicate_of": canonical_cid,
                    "duplicate_type": "url_duplicate",
                    "duplicate_similarity": 1.0,
                    "suppression_reason": "EXACT_DUPLICATE_URL",
                    "rejection_reason": None,
                    "uncertainty_reason": None,
                    "visual_sim_to_seed": None,
                    "prefilter_status": "skipped_duplicate",
                    "technical_usable": False,
                    "technical_unusable_reason": "Skipped URL duplicate (not downloaded)",
                    "is_fallback": False
                })
                continue

            seen_image_keys[norm_u] = cid
            cand_copy = dict(cand)
            cand_copy["id"] = cid
            cand_copy["original_image_url"] = disc["original_image_url"]
            cand_copy["url"] = norm_u
            cand_copy["is_fallback"] = False
            deduped_candidates.append(cand_copy)

        # Round-robin interleave across queries so viewpoints/technical queries aren't starved before download
        by_query_buckets: Dict[str, List[Dict[str, Any]]] = {}
        for dc in deduped_candidates:
            q_key = f"{dc.get('pass_stage', 1)}::{dc.get('query', '')}"
            by_query_buckets.setdefault(q_key, []).append(dc)

        interleaved_deduped: List[Dict[str, Any]] = []
        bucket_lists = list(by_query_buckets.values())
        idx_pos = 0
        while len(interleaved_deduped) < len(deduped_candidates):
            added_this_round = False
            for bl in bucket_lists:
                if idx_pos < len(bl):
                    interleaved_deduped.append(bl[idx_pos])
                    added_this_round = True
            if not added_this_round:
                break
            idx_pos += 1

        download_budget = 48
        download_targets = interleaved_deduped[:download_budget]
        download_skipped_items = interleaved_deduped[download_budget:]
        download_skipped_count = len(download_skipped_items)
        for skipped_c in download_skipped_items:
            if skipped_c["id"] in raw_disc_by_id:
                raw_disc_by_id[skipped_c["id"]]["discovery_status"] = "download_budget_skipped"

        telemetry_timing["url_deduplication_ms"] = int((time.time() - t0) * 1000)
        logger.info(
            f"[CANDIDATE] URL Deduplication: {len(all_raw_candidates)} harvested -> "
            f"{len(deduped_candidates)} unique URLs ({len(download_targets)} queued for download)"
        )

        if cancellation_check and cancellation_check():
            return {"cancelled": True, "candidates": []}

        # -------------------------------------------------------------
        # DOWNLOAD IMAGES IN RAM PARALLEL
        # -------------------------------------------------------------
        t0 = time.time()
        def fetch_worker(item: Dict[str, Any]):
            if cancellation_check and cancellation_check():
                return ("failed", item, None, None)
            res = self._fetch_image_in_memory(item["url"], timeout=4)
            return ("ok", item, res[0], res[1]) if res else ("failed", item, None, None)

        fetched: List[Tuple[Dict[str, Any], Image.Image, bytes]] = []
        download_failed_count = 0
        with ThreadPoolExecutor(max_workers=4) as ex:
            for status_tag, item_obj, pil_obj, raw_obj in ex.map(fetch_worker, download_targets):
                if status_tag == "ok" and pil_obj is not None:
                    fetched.append((item_obj, pil_obj, raw_obj))
                    if item_obj["id"] in raw_disc_by_id:
                        raw_disc_by_id[item_obj["id"]]["image_dimensions"] = {"width": pil_obj.width, "height": pil_obj.height}
                else:
                    download_failed_count += 1
                    if item_obj["id"] in raw_disc_by_id:
                        raw_disc_by_id[item_obj["id"]]["discovery_status"] = "download_failed"

        telemetry_timing["download_ms"] = int((time.time() - t0) * 1000)
        logger.info(f"[CANDIDATE] Downloaded {len(fetched)} images into RAM in {telemetry_timing['download_ms']}ms ({download_failed_count} failed)")

        if cancellation_check and cancellation_check():
            return {"cancelled": True, "candidates": []}

        # -------------------------------------------------------------
        # CANDIDATE PRE-FILTER (Deterministic Sanity Checks)
        # -------------------------------------------------------------
        emit_progress("Visual Feature Extraction (DINOv2)", 0.75)

        t0 = time.time()
        prefilter_accepted, prefilter_rejected, rejection_counts = prefilter_candidate_batch(fetched)
        telemetry_timing["prefilter_ms"] = int((time.time() - t0) * 1000)

        logger.info(
            f"[CANDIDATE] Pre-Filter: {len(prefilter_accepted)} accepted, "
            f"{len(prefilter_rejected)} rejected ({rejection_counts}) in {telemetry_timing['prefilter_ms']}ms"
        )

        def _cache_bytes(raw_b: Optional[bytes], prefix: str = "verified") -> Optional[Tuple[str, str]]:
            if not raw_b:
                return None
            h = hashlib.md5(raw_b).hexdigest()[:12]
            dest = CACHE_DIR / f"{prefix}_{h}.jpg"
            if not dest.exists():
                tmp_dest = CACHE_DIR / f".staging_{prefix}_{h}.{uuid.uuid4().hex[:8]}.tmp"
                try:
                    with open(tmp_dest, "wb") as f:
                        f.write(raw_b)
                    os.replace(tmp_dest, dest)
                finally:
                    try:
                        if tmp_dest.exists():
                            tmp_dest.unlink(missing_ok=True)
                    except Exception:
                        pass
            return str(dest), build_asset_url(f"/cache/candidates/{prefix}_{h}.jpg")

        rejected_cards: List[Dict[str, Any]] = []
        for pre_rej in prefilter_rejected:
            rid = str(pre_rej.get("id") or f"img-pre-{uuid.uuid4().hex[:6]}")
            if rid in raw_disc_by_id:
                raw_disc_by_id[rid]["discovery_status"] = "prefilter_rejected"
            pf = pre_rej.get("prefilter") or {}
            rej_code = pf.get("rejection_reason") or "prefilter_rejected"
            rejected_cards.append({
                "id": rid,
                "url": pre_rej.get("url", ""),
                "original_image_url": pre_rej.get("original_image_url") or pre_rej.get("url", ""),
                "source_url": pre_rej.get("url", ""),
                "thumbnail_url": pre_rej.get("thumbnail_url", ""),
                "local_path": "",
                "source_page_url": pre_rej.get("source_page_url", ""),
                "source_domain": pre_rej.get("source_domain", ""),
                "title": pre_rej.get("title", "Product View"),
                "source": pre_rej.get("source_tier") or pre_rej.get("source", "Web Search"),
                "source_type": pre_rej.get("source_type", "IMAGE_SEARCH"),
                "source_engine": pre_rej.get("source_engine", "bing_playwright"),
                "query": pre_rej.get("query", ""),
                "retrieval_query": pre_rej.get("query", ""),
                "original_query": pre_rej.get("original_query", pre_rej.get("query", "")),
                "retry_query": pre_rej.get("retry_query"),
                "is_unquoted_retry": bool(pre_rej.get("is_unquoted_retry", False)),
                "rank": pre_rej.get("rank", 1),
                "query_family": pre_rej.get("query_family", ""),
                "image_dimensions": {"width": pf.get("width", 0), "height": pf.get("height", 0)},
                "prefilter_status": "rejected",
                "prefilter": pf,
                "validation_status": "REJECTED",
                "verification_status": "REJECTED",
                "status": "REJECTED",
                "selected": False,
                "is_best_reference": False,
                "ai_recommended": False,
                "recommendation_reason": None,
                "visual_sim_to_seed": None,
                "dino_similarity": None,
                "product_match": "DIFFERENT_PRODUCT",
                "candidate_type": "IRRELEVANT",
                "verified_viewpoint": "UNKNOWN",
                "is_product_photo": False,
                "reconstruction_evidence": False,
                "rejection_reason": f"PREFILTER_REJECTED: {rej_code}",
                "technical_usable": False,
                "technical_unusable_reason": f"Failed technical pre-filter: {rej_code}",
                "uncertainty_reason": None,
                "explanation": f"Rejected by image quality pre-filter: {rej_code}.",
                "duplicate_of": None,
                "duplicate_type": None,
                "duplicate_similarity": None,
                "is_fallback": bool(pre_rej.get("is_fallback", False)),
                "validation_degraded": False
            })

        if cancellation_check and cancellation_check():
            return {"cancelled": True, "candidates": []}

        # -------------------------------------------------------------
        # STEP 11: DINOv2 FEATURE EXTRACTION & SEED DUPLICATE DETECTION
        # -------------------------------------------------------------
        t0 = time.time()
        seed_cls_vec = None
        if seed_image:
            try:
                seed_cls_vec = self.dinov2_engine.extract_cls_token(seed_image)
            except Exception as e:
                logger.debug(f"Could not extract seed features: {e}")

        evaluated_candidates: List[Dict[str, Any]] = []
        seed_dup_count = 0

        if prefilter_accepted:
            pil_images = [item["pil_image"] for item in prefilter_accepted]
            try:
                batch_vectors = self.dinov2_engine.extract_cls_tokens_batch(pil_images)
            except Exception as e:
                logger.debug(f"Batch extraction failed, falling back to per-image: {e}")
                batch_vectors = [self.dinov2_engine.extract_cls_token(img) for img in pil_images]

            for item, c_vec in zip(prefilter_accepted, batch_vectors):
                raw = item["raw_bytes"]
                cid = str(item.get("id") or f"img-{uuid.uuid4().hex[:8]}")
                pf = item.get("prefilter") or {}
                dims_dict = {"width": pf.get("width", 0), "height": pf.get("height", 0)}
                try:
                    visual_sim = 0.0
                    if seed_cls_vec is not None:
                        visual_sim = DinoV2Engine.cosine_similarity(seed_cls_vec, c_vec)
                        if visual_sim >= 0.995:
                            seed_dup_count += 1
                            cached = _cache_bytes(raw, "verified")
                            if cid in raw_disc_by_id:
                                raw_disc_by_id[cid]["discovery_status"] = "seed_duplicate"
                                raw_disc_by_id[cid]["duplicate_of"] = "seed_image"
                                raw_disc_by_id[cid]["duplicate_type"] = "seed_visual_duplicate"
                            duplicate_cards.append({
                                "id": cid,
                                "url": cached[1] if cached else item["url"],
                                "original_image_url": item.get("original_image_url") or item["url"],
                                "source_url": cached[1] if cached else item["url"],
                                "local_path": cached[0] if cached else "",
                                "thumbnail_url": item.get("thumbnail_url", ""),
                                "source_page_url": item.get("source_page_url", ""),
                                "source_domain": item.get("source_domain", ""),
                                "title": item.get("title", "Product View"),
                                "source": item.get("source_tier", "Duplicate of Seed"),
                                "source_type": item.get("source_type", "IMAGE_SEARCH"),
                                "source_engine": item.get("source_engine", "bing_playwright"),
                                "query": item.get("query", ""),
                                "retrieval_query": item.get("query", ""),
                                "original_query": item.get("original_query", item.get("query", "")),
                                "retry_query": item.get("retry_query"),
                                "is_unquoted_retry": bool(item.get("is_unquoted_retry", False)),
                                "rank": item.get("rank", 1),
                                "query_family": item.get("query_family", ""),
                                "image_dimensions": dims_dict,
                                "prefilter_status": "uncertain_elongated" if pf.get("uncertain") else "accepted",
                                "validation_status": "DUPLICATE",
                                "verification_status": "DUPLICATE",
                                "status": "DUPLICATE",
                                "selected": False,
                                "is_best_reference": False,
                                "ai_recommended": False,
                                "recommendation_reason": None,
                                "visual_sim_to_seed": round(visual_sim, 3),
                                "dino_similarity": round(visual_sim, 3),
                                "duplicate_of": "seed_image",
                                "duplicate_type": "seed_visual_duplicate",
                                "duplicate_similarity": round(visual_sim, 3),
                                "suppression_reason": f"SEED_VISUAL_DUPLICATE_{visual_sim:.3f}",
                                "rejection_reason": None,
                                "uncertainty_reason": None,
                                "explanation": f"Visual duplicate of uploaded seed reference (DINOv2 cosine={visual_sim:.3f}).",
                                "is_fallback": bool(item.get("is_fallback", False))
                            })
                            continue

                    if cid in raw_disc_by_id:
                        raw_disc_by_id[cid]["discovery_status"] = "evaluated"
                    evaluated_candidates.append({
                        "id": cid,
                        "url": item["url"],
                        "original_image_url": item.get("original_image_url") or item["url"],
                        "thumbnail_url": item.get("thumbnail_url", ""),
                        "source_page_url": item.get("source_page_url", ""),
                        "source_domain": item.get("source_domain", ""),
                        "title": item.get("title", "Product View"),
                        "snippet": item.get("snippet", ""),
                        "alt_text": item.get("alt_text", ""),
                        "branch_angle": item.get("branch_angle", "Isometric Angle"),
                        "priority": item.get("priority", 0.8),
                        "pass_stage": item.get("pass_stage", 1),
                        "target_evidence": item.get("target_evidence", "EXACT_MATCH"),
                        "source_engine": item.get("source_engine", "bing_playwright"),
                        "source": item.get("source_tier", "Verified Source"),
                        "query": item.get("query", ""),
                        "original_query": item.get("original_query", item.get("query", "")),
                        "retry_query": item.get("retry_query"),
                        "is_unquoted_retry": item.get("is_unquoted_retry", False),
                        "rank": item.get("rank", 1),
                        "query_family": item.get("query_family", "EXACT_PRODUCT"),
                        "score": round(visual_sim, 3) if seed_cls_vec is not None else None,
                        "dino_similarity": round(visual_sim, 3) if seed_cls_vec is not None else None,
                        "visual_sim_to_seed": round(visual_sim, 3) if seed_cls_vec is not None else None,
                        "image_dimensions": (dims_dict["width"], dims_dict["height"]),
                        "cls_vector": c_vec,
                        "raw_bytes": raw,
                        "prefilter": item.get("prefilter"),
                        "source_type": item.get("source_type", "IMAGE_SEARCH"),
                        "is_360_sequence": item.get("is_360_sequence", False),
                        "is_gallery": item.get("is_gallery", False),
                        "sequence_frame_index": item.get("sequence_frame_index"),
                        "sequence_total_frames": item.get("sequence_total_frames"),
                        "is_fallback": bool(item.get("is_fallback", False))
                    })
                except Exception as e:
                    logger.debug(f"Candidate packaging error: {e}")

        telemetry_timing["dinov2_extraction_ms"] = int((time.time() - t0) * 1000)

        if cancellation_check and cancellation_check():
            return {"cancelled": True, "candidates": []}

        # -------------------------------------------------------------
        # STEP 9B: COMPOSITE MULTI-VIEW DETECTION & SPLITTING
        # -------------------------------------------------------------
        if cancellation_check and cancellation_check():
            return {"cancelled": True, "candidates": []}
        from services.composite_view_service import CompositeViewService
        pre_split_count = len(evaluated_candidates)
        evaluated_candidates = CompositeViewService.process_candidate_composites(
            candidates=evaluated_candidates,
            identity=canonical_identity,
            dinov2_engine=self.dinov2_engine
        )
        composite_children_added = max(0, len(evaluated_candidates) - pre_split_count)

        # -------------------------------------------------------------
        # STEP 10: SEMANTIC & VIEWPOINT VERIFICATION ON ALL CANDIDATES
        # -------------------------------------------------------------
        if cancellation_check and cancellation_check():
            return {"cancelled": True, "candidates": []}

        # Build interim preview cards from DINOv2-scored & prefiltered sets before slow VLM verification
        _interim_uncertain = []
        for ec in evaluated_candidates:
            ec_dims = ec.get("image_dimensions")
            dims_obj = (
                {"width": int(ec_dims[0]), "height": int(ec_dims[1])}
                if isinstance(ec_dims, (tuple, list)) and len(ec_dims) == 2
                else (ec_dims if isinstance(ec_dims, dict) else {"width": 0, "height": 0})
            )
            _interim_uncertain.append({
                "id": ec.get("id"),
                "url": ec.get("url", ""),
                "original_image_url": ec.get("original_image_url") or ec.get("url", ""),
                "source_url": ec.get("original_image_url") or ec.get("url", ""),
                "thumbnail_url": ec.get("thumbnail_url", ""),
                "source_page_url": ec.get("source_page_url", ""),
                "source_domain": ec.get("source_domain", ""),
                "title": ec.get("title", "Product View"),
                "source": ec.get("source", "Web Search"),
                "source_type": ec.get("source_type", "IMAGE_SEARCH"),
                "query": ec.get("query", ""),
                "image_dimensions": dims_obj,
                "validation_status": "PENDING_VLM",
                "verification_status": "PENDING_VLM",
                "status": "UNCERTAIN",
                "visual_sim_to_seed": ec.get("visual_sim_to_seed"),
                "dino_similarity": ec.get("dino_similarity"),
                "explanation": "Downloaded and DINOv2-scored; awaiting semantic VLM verification...",
            })
        emit_progress(
            "Semantic & Identity Verification",
            0.85,
            {
                "partial_results": _build_partial_snapshot(
                    "Semantic & Identity Verification",
                    raw_discoveries,
                    unc_list=_interim_uncertain,
                    rej_list=rejected_cards,
                    dup_list=duplicate_cards,
                )
            },
        )

        t_sem_start = time.time()
        external_budget = ExternalServiceBudget()
        semantic_evaluations = evaluate_candidates_batch(
            evaluated_candidates,
            identity=canonical_identity,
            budget=external_budget,
            cancellation_check=cancellation_check,
        )
        telemetry_timing["semantic_verification_ms"] = int((time.time() - t_sem_start) * 1000)

        if cancellation_check and cancellation_check():
            return {"cancelled": True, "candidates": []}

        # -------------------------------------------------------------
        # STEP 10B: VISUAL IMAGE CROSS-VERIFICATION AGAINST SEED IMAGE
        # -------------------------------------------------------------
        if seed_cls_vec is not None:
            for c, sem_eval in zip(evaluated_candidates, semantic_evaluations):
                v_sim = c.get("visual_sim_to_seed") or 0.0
                c["visual_sim_to_seed"] = v_sim

                if sem_eval.candidate_type in [
                    CandidateType.TUTORIAL_SCREENSHOT,
                    CandidateType.INFOGRAPHIC,
                    CandidateType.LOGO_BANNER,
                    CandidateType.PACKAGING,
                    CandidateType.MANUAL_DOCUMENT,
                    CandidateType.ACCESSORY,
                    CandidateType.IRRELEVANT
                ] or not sem_eval.is_product_photo:
                    continue

                is_exact_id = (
                    getattr(sem_eval, "exact_id_match", False)
                    or sem_eval.product_match == ProductMatch.EXACT_ID_MATCH
                    or "model_or_article_number" in sem_eval.evidence_sources
                )

                if is_exact_id:
                    continue

                if "official_domain" in sem_eval.evidence_sources and sem_eval.product_match == ProductMatch.TARGET_PRODUCT:
                    continue

                is_tech_drawing = (
                    sem_eval.candidate_type == CandidateType.TECHNICAL_DRAWING
                    or sem_eval.verified_viewpoint == Viewpoint.TECHNICAL
                )
                if is_tech_drawing:
                    if sem_eval.product_match == ProductMatch.TARGET_PRODUCT or any(s in sem_eval.evidence_sources for s in ["product_title_tokens", "brand_metadata"]):
                        if v_sim >= 0.20:
                            continue

                if sem_eval.product_match == ProductMatch.TARGET_PRODUCT and sem_eval.category_compatible and not sem_eval.is_fallback:
                    if v_sim >= 0.28:
                        sem_eval.reconstruction_evidence = True
                        sem_eval.rejection_reason = None
                        continue

                if v_sim < 0.45:
                    sem_eval.product_match = ProductMatch.DIFFERENT_PRODUCT
                    sem_eval.reconstruction_evidence = False
                    sem_eval.rejection_reason = "LOW_VISUAL_SIMILARITY"
                    sem_eval.explanation = f"Rejected candidate: Visual similarity ({v_sim:.2f}) indicates an uncorroborated product."

        if cancellation_check and cancellation_check():
            return {"cancelled": True, "candidates": []}

        # -------------------------------------------------------------
        # STEP 11: REFERENCE POOL CURATION & DIVERSITY SELECTION (POST-VERIFICATION)
        # -------------------------------------------------------------
        emit_progress("Curating Reference Pool", 0.90)

        t_cur_start = time.time()
        target_variant = resolve_target_variant(canonical_identity)
        curated_pool = ReferencePoolCurationService.curate_pool(
            candidates=evaluated_candidates,
            evaluations=semantic_evaluations,
            max_candidates=max_candidates,
            seed_vector=seed_cls_vec,
            target_variant=target_variant,
            require_product_photo=True
        )
        telemetry_timing["reference_pool_curation_ms"] = int((time.time() - t_cur_start) * 1000)

        selected_id_set = {str(r.get("id")) for r in curated_pool.selected_references}
        dup_lineage_map: Dict[str, Dict[str, Any]] = {}
        for d_item in curated_pool.suppressed_duplicates:
            dup_lineage_map[str(d_item.get("id"))] = d_item
        redundant_verified_map: Dict[str, Dict[str, Any]] = {}
        for r_item in curated_pool.suppressed_redundant_candidates:
            rid_str = str(r_item.get("id"))
            if r_item.get("duplicate_of"):
                dup_lineage_map[rid_str] = r_item
            else:
                redundant_verified_map[rid_str] = r_item

        # Cache candidate images locally while preserving original_image_url
        for c in evaluated_candidates:
            c.setdefault("original_image_url", c.get("url", ""))
            if c.get("raw_bytes"):
                cached = _cache_bytes(c["raw_bytes"], "verified")
                if cached:
                    c["local_path"] = cached[0]
                    c["url"] = cached[1]

        # 2D PCA coordinate projection across all evaluated candidates
        t_pca_start = time.time()
        vector_pool = []
        if seed_cls_vec is not None:
            vector_pool.append(seed_cls_vec)
        vector_pool.extend([c["cls_vector"] for c in evaluated_candidates])

        all_coords = DinoV2Engine.compute_2d_scatter_coordinates(vector_pool)
        if seed_cls_vec is not None and all_coords:
            seed_coord = all_coords[0]
            cand_coords = all_coords[1:]
        else:
            seed_coord = {"x": 0.0, "y": 0.0}
            cand_coords = all_coords

        telemetry_timing["pca_projection_ms"] = int((time.time() - t_pca_start) * 1000)

        # -------------------------------------------------------------
        # STEP 12: ASSEMBLE MUTUALLY EXCLUSIVE CANDIDATE BUCKETS
        # -------------------------------------------------------------
        final_cards: List[Dict[str, Any]] = []
        verified_cards: List[Dict[str, Any]] = []
        uncertain_cards: List[Dict[str, Any]] = []
        semantic_audit_log: List[Dict[str, Any]] = []

        best_ref_candidate = None
        best_ref_score = -float("inf")
        rank_scores_by_id: Dict[str, float] = {}

        def _build_card(
            c_item: Dict[str, Any],
            sem_eval_obj: CandidateEvaluation,
            coord_obj: Dict[str, float],
            is_sel: bool,
            ver_status: str,
            dup_meta: Optional[Dict[str, Any]] = None,
            is_redund_verified: bool = False
        ) -> Dict[str, Any]:
            cid_str = str(c_item.get("id"))
            var_ev_obj = sem_eval_obj.variant_evidence
            c_is_photo = getattr(sem_eval_obj, "is_product_photo", True)
            c_same_prod = getattr(sem_eval_obj, "same_product", True)
            c_prod_conf = getattr(sem_eval_obj, "product_confidence", sem_eval_obj.product_match_confidence)
            c_view = getattr(sem_eval_obj, "view", sem_eval_obj.verified_viewpoint.value)
            c_view_conf = getattr(sem_eval_obj, "view_confidence", sem_eval_obj.viewpoint_confidence)
            c_surfaces = getattr(sem_eval_obj, "visible_surfaces", [])
            c_ambig = getattr(sem_eval_obj, "ambiguous", False)
            c_src_type = c_item.get("source_type") or ("MANUFACTURER" if "official" in str(c_item.get("source", "")).lower() else "IMAGE_SEARCH")
            pf_obj = c_item.get("prefilter") or {}
            dims_pair = c_item.get("image_dimensions") or (pf_obj.get("width", 0), pf_obj.get("height", 0))
            dims_out = (
                {"width": int(dims_pair[0]), "height": int(dims_pair[1])}
                if isinstance(dims_pair, (tuple, list)) and len(dims_pair) == 2
                else (dims_pair if isinstance(dims_pair, dict) else {"width": 0, "height": 0})
            )
            rej_text = None
            unc_text = None
            sup_reason = None
            if ver_status == "REJECTED":
                if not c_is_photo and not sem_eval_obj.rejection_reason:
                    rej_text = f"Non-product asset ({sem_eval_obj.candidate_type.value}): excluded from 3D photo reconstruction"
                else:
                    rej_text = sem_eval_obj.rejection_reason or sem_eval_obj.explanation
            elif ver_status == "UNCERTAIN":
                unc_text = sem_eval_obj.uncertainty_reason or sem_eval_obj.rejection_reason or sem_eval_obj.explanation
            elif ver_status == "DUPLICATE" and dup_meta:
                sup_reason = dup_meta.get("suppression_reason")
            elif is_redund_verified:
                sup_reason = f"REDUNDANT_VIEW_{sem_eval_obj.verified_viewpoint.value}"

            return {
                "id": cid_str,
                "path": c_item.get("local_path", ""),
                "url": c_item.get("url", ""),
                "original_image_url": c_item.get("original_image_url") or c_item.get("url", ""),
                "source_url": c_item.get("original_image_url") or c_item.get("url", ""),
                "thumbnail_url": c_item.get("thumbnail_url", ""),
                "local_path": c_item.get("local_path", ""),
                "source_page_url": c_item.get("source_page_url", ""),
                "source_domain": c_item.get("source_domain", ""),
                "title": c_item.get("title", "Product View"),
                "source": c_item.get("source") or c_item.get("source_tier", "Verified Source"),
                "source_type": c_src_type,
                "source_engine": c_item.get("source_engine", "bing_playwright"),
                "query": c_item.get("query", ""),
                "retrieval_query": c_item.get("query") or c_item.get("original_query", ""),
                "original_query": c_item.get("original_query", c_item.get("query", "")),
                "retry_query": c_item.get("retry_query"),
                "is_unquoted_retry": c_item.get("is_unquoted_retry", False),
                "rank": c_item.get("rank", 1),
                "query_family": c_item.get("query_family", ""),
                "target_evidence": c_item.get("target_evidence", ""),
                "image_dimensions": dims_out,
                "selected": is_sel,
                "is_best_reference": False,
                "ai_recommended": False,
                "recommendation_reason": None,
                "validation_status": ver_status,
                "verification_status": ver_status,
                "status": ver_status,
                "coordinates": coord_obj,
                "angle": f"{sem_eval_obj.verified_viewpoint.value.title()} View",
                "prefilter_status": getattr(sem_eval_obj, "prefilter_status", "accepted"),
                "visual_sim_to_seed": c_item.get("visual_sim_to_seed"),
                "dino_similarity": c_item.get("visual_sim_to_seed"),
                "same_product": c_same_prod,
                "product_confidence": c_prod_conf,
                "is_product_photo": c_is_photo,
                "view": c_view,
                "view_confidence": c_view_conf,
                "visible_surfaces": c_surfaces,
                "ambiguous": c_ambig,
                "product_match": sem_eval_obj.product_match.value,
                "product_match_confidence": sem_eval_obj.product_match_confidence,
                "candidate_type": sem_eval_obj.candidate_type.value,
                "verified_viewpoint": sem_eval_obj.verified_viewpoint.value,
                "viewpoint_confidence": sem_eval_obj.viewpoint_confidence,
                "variant_state": var_ev_obj.evidence_state.value,
                "variant_color": var_ev_obj.color_raw,
                "variant_finish": var_ev_obj.finish_raw,
                "variant_material": var_ev_obj.material_raw,
                "variant_model": var_ev_obj.model_variant,
                "variant_configuration": var_ev_obj.configuration,
                "variant_confidence": var_ev_obj.confidence,
                "variant_source": var_ev_obj.evidence_source.value,
                "variant_evidence": var_ev_obj.model_dump(),
                "visible_attributes": sem_eval_obj.visible_attributes,
                "reconstruction_evidence": sem_eval_obj.reconstruction_evidence,
                "evidence_value": sem_eval_obj.evidence_value.value,
                "rejection_reason": rej_text,
                "uncertainty_reason": unc_text,
                "suppression_reason": sup_reason,
                "technical_usable": (
                    not (bool(c_item.get("is_composite", False)) and not bool(c_item.get("derived_from_composite", False)))
                    and (pf_obj.get("accepted", True) is not False)
                    and bool(c_item.get("local_path") or c_item.get("url"))
                    and (
                        int(dims_out.get("width", 0)) == 0
                        or (
                            int(dims_out.get("width", 0)) >= MIN_IMAGE_DIMENSION
                            and int(dims_out.get("height", 0)) >= MIN_IMAGE_DIMENSION
                            and (
                                max(int(dims_out.get("width", 1)), int(dims_out.get("height", 1)))
                                / max(1, min(int(dims_out.get("width", 1)), int(dims_out.get("height", 1))))
                            ) < 6.0
                        )
                    )
                ),
                "technical_unusable_reason": (
                    "Unsplit composite multi-view grid; requires crop or split before 3D use"
                    if (bool(c_item.get("is_composite", False)) and not bool(c_item.get("derived_from_composite", False)))
                    else (
                        f"Failed technical pre-filter: {pf_obj.get('rejection_reason')}"
                        if pf_obj.get("accepted", True) is False
                        else (
                            f"Dimensions {dims_out.get('width', 0)}x{dims_out.get('height', 0)} px below {MIN_IMAGE_DIMENSION}px or invalid aspect ratio"
                            if (
                                int(dims_out.get("width", 0)) > 0
                                and (
                                    int(dims_out.get("width", 0)) < MIN_IMAGE_DIMENSION
                                    or int(dims_out.get("height", 0)) < MIN_IMAGE_DIMENSION
                                    or (
                                        max(int(dims_out.get("width", 1)), int(dims_out.get("height", 1)))
                                        / max(1, min(int(dims_out.get("width", 1)), int(dims_out.get("height", 1))))
                                    ) >= 6.0
                                )
                            )
                            else None
                        )
                    )
                ),
                "explanation": sem_eval_obj.explanation,
                "analyzer_source": sem_eval_obj.analyzer_source,
                "selection_reason": curated_pool.curation_telemetry.selection_reasons.get(cid_str),
                "validation_degraded": sem_eval_obj.validation_degraded,
                "degraded_reason": sem_eval_obj.degraded_reason,
                "vlm_available": sem_eval_obj.vlm_available,
                "is_fallback": sem_eval_obj.is_fallback,
                "duplicate_of": dup_meta.get("duplicate_of") if dup_meta else None,
                "duplicate_type": dup_meta.get("duplicate_type") if dup_meta else None,
                "duplicate_similarity": dup_meta.get("duplicate_similarity") if dup_meta else None
            }

        for i, (c, sem_eval) in enumerate(zip(evaluated_candidates, semantic_evaluations)):
            cand_id = str(c["id"])
            eval_dict = sem_eval.model_dump()
            is_selected = cand_id in selected_id_set
            dup_meta = dup_lineage_map.get(cand_id)
            is_redund_verified = cand_id in redundant_verified_map

            # Mutually exclusive classification
            if dup_meta is not None:
                ver_status = "DUPLICATE"
            elif sem_eval.reconstruction_evidence and (is_selected or is_redund_verified) and not sem_eval.is_fallback:
                ver_status = "VERIFIED"
            elif sem_eval.reconstruction_evidence and is_selected and sem_eval.is_fallback and sem_eval.product_match == ProductMatch.EXACT_ID_MATCH:
                ver_status = "VERIFIED"
            elif (
                sem_eval.product_match == ProductMatch.UNCERTAIN
                and sem_eval.is_product_photo
                and sem_eval.candidate_type in [CandidateType.TARGET_PRODUCT, CandidateType.UNCERTAIN]
                and not (bool(c.get("is_composite", False)) and not bool(c.get("derived_from_composite", False)))
            ):
                ver_status = "UNCERTAIN"
            elif sem_eval.is_fallback and sem_eval.product_match != ProductMatch.EXACT_ID_MATCH and sem_eval.is_product_photo and sem_eval.candidate_type not in [
                CandidateType.DIFFERENT_PRODUCT, CandidateType.TUTORIAL_SCREENSHOT, CandidateType.INFOGRAPHIC,
                CandidateType.LOGO_BANNER, CandidateType.PACKAGING, CandidateType.MANUAL_DOCUMENT,
                CandidateType.ACCESSORY, CandidateType.IRRELEVANT
            ]:
                ver_status = "UNCERTAIN"
            else:
                ver_status = "REJECTED"
                semantic_audit_log.append(eval_dict)

            coord = cand_coords[i] if i < len(cand_coords) else {"x": 0.0, "y": 0.0}
            card = _build_card(
                c_item=c,
                sem_eval_obj=sem_eval,
                coord_obj=coord,
                is_sel=is_selected and ver_status == "VERIFIED",
                ver_status=ver_status,
                dup_meta=dup_meta,
                is_redund_verified=is_redund_verified
            )

            # Reference ranking among VERIFIED items ONLY
            if ver_status == "VERIFIED":
                verified_cards.append(card)
                var_ev = sem_eval.variant_evidence
                is_exact_id = (
                    getattr(sem_eval, "exact_id_match", False)
                    or sem_eval.product_match == ProductMatch.EXACT_ID_MATCH
                    or "model_or_article_number" in sem_eval.evidence_sources
                )
                is_official = "official_domain" in sem_eval.evidence_sources
                card_is_photo = getattr(sem_eval, "is_product_photo", True)

                ref_rank_score = 10.0
                if is_exact_id:
                    ref_rank_score += 25.0
                elif is_official and sem_eval.product_match in [ProductMatch.TARGET_PRODUCT, ProductMatch.EXACT_ID_MATCH]:
                    ref_rank_score += 12.0
                elif sem_eval.product_match in [ProductMatch.TARGET_PRODUCT, ProductMatch.EXACT_ID_MATCH]:
                    ref_rank_score += 6.0

                if sem_eval.evidence_value == EvidenceValue.HIGH:
                    ref_rank_score += 5.0
                if var_ev.evidence_state.value == "MATCH":
                    ref_rank_score += 3.0
                elif var_ev.evidence_state.value == "COMPATIBLE":
                    ref_rank_score += 1.5
                if c.get("visual_sim_to_seed") is not None:
                    ref_rank_score += c["visual_sim_to_seed"] * 4.0
                if sem_eval.candidate_type == CandidateType.TARGET_PRODUCT:
                    ref_rank_score += 2.0
                if sem_eval.verified_viewpoint.value in ["FRONT", "ISOMETRIC", "THREE_QUARTER"]:
                    ref_rank_score += 3.0

                is_technical_drawing = (
                    c.get("target_evidence") == "TECHNICAL_DRAWING"
                    or sem_eval.verified_viewpoint.value == "TECHNICAL"
                    or not card_is_photo
                    or "technical drawing" in str(c.get("query", "")).lower()
                )
                if is_technical_drawing:
                    ref_rank_score -= 20.0

                is_trustworthy_reference = (
                    sem_eval.reconstruction_evidence
                    and card_is_photo
                    and card.get("reconstruction_eligible", True) is True
                    and (
                        is_exact_id
                        or (is_official and sem_eval.category_compatible)
                        or (sem_eval.product_match in [ProductMatch.TARGET_PRODUCT, ProductMatch.EXACT_ID_MATCH] and sem_eval.category_compatible and "product_title_tokens" in sem_eval.evidence_sources)
                    )
                )
                recon_boost = float(card.get("reconstruction_quality_score", 0.0)) * 12.0 if card.get("reconstruction_eligible", True) else -50.0
                rank_scores_by_id[cand_id] = ref_rank_score + recon_boost + (
                    min(4.0, (int(card.get("image_dimensions", {}).get("width", 0)) * int(card.get("image_dimensions", {}).get("height", 0))) / 250000.0)
                )
                if is_trustworthy_reference and ref_rank_score > best_ref_score:
                    best_ref_score = ref_rank_score
                    best_ref_candidate = cand_id
            elif ver_status == "DUPLICATE":
                duplicate_cards.append(card)
            elif ver_status == "UNCERTAIN":
                uncertain_cards.append(card)
            else:
                rejected_cards.append(card)

            final_cards.append(card)

        # Mark primary & AI-recommended references with honest, evidence-based explanations
        best_ref_obj = None
        recommendations: List[Dict[str, Any]] = []
        verified_photo_cards = [
            card for card in verified_cards
            if card.get("is_product_photo", True)
            and card.get("reconstruction_eligible", True) is True
            and card.get("target_evidence") != "TECHNICAL_DRAWING"
            and card.get("verified_viewpoint") != "TECHNICAL"
            and card.get("technical_usable", True) is not False
        ]
        if best_ref_candidate:
            for card in verified_cards:
                if card["id"] == best_ref_candidate:
                    card["is_best_reference"] = True
                    best_ref_obj = card
                    break
        if best_ref_obj is None and verified_photo_cards:
            best_ref_obj = max(
                verified_photo_cards,
                key=lambda x: rank_scores_by_id.get(x["id"], 0.0)
            )
            best_ref_obj["is_best_reference"] = True

        def _build_rec_reason(card: Dict[str, Any], is_primary: bool) -> str:
            parts: List[str] = []
            pm = card.get("product_match")
            if pm == "EXACT_ID_MATCH":
                parts.append("exact model/article match")
            elif pm == "TARGET_PRODUCT":
                parts.append("target product title/brand match")
            if "official_domain" in (card.get("evidence_sources") or []):
                parts.append("official manufacturer source")
            dims = card.get("image_dimensions") or {}
            if dims.get("width") and dims.get("height"):
                parts.append(f"{dims['width']}x{dims['height']} px clarity")
            vp = card.get("verified_viewpoint") or "UNKNOWN"
            parts.append(f"viewpoint={vp}")
            if card.get("visual_sim_to_seed") is not None:
                parts.append(f"DINOv2 sim={float(card['visual_sim_to_seed']):.3f}")
            prefix = "Primary AI recommendation" if is_primary else "Supporting diverse-view recommendation"
            sel_r = card.get("selection_reason")
            core = ", ".join(parts)
            return f"{prefix}: {core}." + (f" ({sel_r})" if sel_r else "")

        slot_priority_map = {
            "FRONT_0": 0,
            "RIGHT_90": 1,
            "BACK_180": 2,
            "LEFT_270": 3,
            "OBLIQUE_45": 4,
            "OBLIQUE_315": 5,
            "TOP_ELEV": 6,
            "BOTTOM_ELEV": 7,
        }
        rec_pool = sorted(
            verified_photo_cards,
            key=lambda c: (
                1 if (best_ref_obj and c["id"] == best_ref_obj["id"]) else 0,
                1 if resolve_viewpoint_pose_record(c).get("canonical_slot") in slot_priority_map else 0,
                -slot_priority_map.get(resolve_viewpoint_pose_record(c).get("canonical_slot"), 99),
                rank_scores_by_id.get(c["id"], 0.0),
            ),
            reverse=True
        )
        seen_rec_slots = set()
        for card in rec_pool:
            is_prim = bool(best_ref_obj and card["id"] == best_ref_obj["id"])
            pose_c = resolve_viewpoint_pose_record(card)
            c_slot = pose_c.get("canonical_slot")
            vp_val = card.get("verified_viewpoint") or "UNKNOWN"
            if not is_prim:
                if len(recommendations) >= 4:
                    continue
                if not c_slot or c_slot in seen_rec_slots:
                    continue
            if c_slot:
                seen_rec_slots.add(c_slot)
            card["ai_recommended"] = True
            card["is_primary_recommendation"] = is_prim
            reason_txt = _build_rec_reason(card, is_prim)
            card["recommendation_reason"] = reason_txt
            recommendations.append({
                "id": card["id"],
                "url": card["url"],
                "title": card["title"],
                "view": card.get("view", "UNKNOWN"),
                "verified_viewpoint": vp_val,
                "canonical_slot": c_slot,
                "image_dimensions": card.get("image_dimensions"),
                "visual_sim_to_seed": card.get("visual_sim_to_seed"),
                "is_primary": is_prim,
                "reason": reason_txt
            })

        mv_readiness = validate_multiview_set(recommendations, allow_generated_views=False, strict_eligibility=True)
        if mv_readiness.get("ready") and mv_readiness.get("ordered_views"):
            ordered_ids = {str(v.get("id")) for v in mv_readiness["ordered_views"] if v.get("id")}
            selected_views = [c for c in verified_photo_cards if str(c.get("id")) in ordered_ids]
        elif recommendations:
            rec_id_set = {str(r.get("id")) for r in recommendations if r.get("id")}
            selected_views = [c for c in verified_photo_cards if str(c.get("id")) in rec_id_set]
        ai_recommendation_summary = {
            "primary_id": best_ref_obj["id"] if best_ref_obj else (recommendations[0]["id"] if recommendations else None),
            "recommended_ids": [r["id"] for r in recommendations],
            "single_view_ids": [best_ref_obj["id"]] if best_ref_obj else ([recommendations[0]["id"]] if recommendations else []),
            "multi_view_ids": [r["id"] for r in mv_readiness["ordered_views"]] if mv_readiness["ready"] else [r["id"] for r in recommendations],
            "multi_view_eligible": bool(mv_readiness["ready"]),
            "multi_view_readiness": mv_readiness,
            "verified_photo_count": len(verified_photo_cards),
            "verified_total_count": len(verified_cards),
            "explanations_by_id": {r["id"]: r["reason"] for r in recommendations},
            "selection_factors": [
                "Product identity match (model/SKU & title tokens)",
                "Q1 reconstruction suitability (isolated object vs catalog/table/diagram)",
                "Photographic resolution clarity & foreground occupancy",
                "Viewpoint certainty & canonical pose compatibility",
                "Near-duplicate suppression"
            ],
            "summary_reason": (
                recommendations[0]["reason"]
                if recommendations
                else (
                    "Verified research references were found, but none passed Q1 3D reconstruction suitability (e.g. brochure/table/diagram only)."
                    if verified_cards
                    else "No verified photographic candidates met strict product identity and usability criteria."
                )
            )
        }

        curated_cards = [card for card in verified_cards if card.get("selected")] or list(verified_cards)
        selected_views: List[str] = [
            card.get("local_path") or card.get("path") or card.get("url", "")
            for card in curated_cards
            if (card.get("local_path") or card.get("path") or card.get("url"))
        ]

        # -------------------------------------------------------------
        # STEP 13: CONTROLLED ZERO-RESULT FALLBACK (NEVER PROMOTES UNVERIFIED TO VERIFIED)
        # -------------------------------------------------------------
        fallback_attempted = False
        failure_mode = None
        failure_explanation = None
        fb_raw_count = 0

        if len(verified_cards) == 0:
            if len(all_raw_candidates) == 0:
                failure_mode = "ZERO_CANDIDATES_HARVESTED"
                failure_explanation = "Search cascade yielded zero candidate image URLs. Query formulation may be overly constrained or search engine is unavailable."
            elif len(prefilter_accepted) == 0 and len(prefilter_rejected) > 0:
                all_dim_rejects = (rejection_counts.get("dimensions_below_minimum", 0) == len(prefilter_rejected))
                if all_dim_rejects:
                    failure_mode = "LOW_RESOLUTION_ONLY"
                    failure_explanation = f"Found {len(prefilter_rejected)} images but all were rejected due to insufficient resolution (<{MIN_IMAGE_DIMENSION}px)."
                else:
                    failure_mode = "ALL_PREFILTER_REJECTED"
                    failure_explanation = f"All {len(prefilter_rejected)} harvested candidates were rejected by pre-filter ({rejection_counts})."
            elif len(evaluated_candidates) > 0 and len(verified_cards) == 0:
                failure_mode = "ALL_SEMANTIC_REJECTED"
                failure_explanation = f"Found {len(evaluated_candidates)} candidate images but none met strict verified product identity criteria."
            else:
                failure_mode = "SEARCH_NETWORK_FAILURE"
                failure_explanation = "Retrieval failed to yield verified references due to search/network limitations."

            can_fallback = (
                bool(canonical_identity.canonical_brand or canonical_identity.canonical_product_name)
                and not (cancellation_check and cancellation_check())
            )
            if can_fallback:
                fallback_attempted = True
                logger.info(f"[FALLBACK PATHWAY] Primary research yielded 0 verified references ({failure_mode}). Executing controlled fallback (unverified results held in UNCERTAIN review)...")

                fallback_queries: List[PlannedQuery] = []
                c_brand = canonical_identity.canonical_brand or ""
                c_name = canonical_identity.canonical_product_name or ""
                c_cat = canonical_identity.canonical_category or ""
                clean_name = re.sub(r"[#\/\-_0-9A-Z]{4,}", "", c_name).strip() or (c_name.split()[0] if c_name else "")

                if c_brand and clean_name:
                    fallback_queries.append(PlannedQuery(
                        query=f'"{c_brand}" {clean_name} product photo',
                        query_family=QueryFamily.EXACT_PRODUCT,
                        pass_stage=4,
                        priority=0.85,
                        target_evidence="exact_match",
                        angle_tag="Front Reference",
                        expected_information="Broader brand + product search (manual review)"
                    ))
                elif c_brand and c_cat:
                    fallback_queries.append(PlannedQuery(
                        query=f'"{c_brand}" {c_cat} official photo',
                        query_family=QueryFamily.CATEGORY_ATTRIBUTE,
                        pass_stage=4,
                        priority=0.75,
                        target_evidence="exact_match",
                        angle_tag="Front Reference",
                        expected_information="Brand + category fallback (manual review)"
                    ))
                elif clean_name:
                    fallback_queries.append(PlannedQuery(
                        query=f'{clean_name} product photo',
                        query_family=QueryFamily.CATEGORY_ATTRIBUTE,
                        pass_stage=4,
                        priority=0.70,
                        target_evidence="exact_match",
                        angle_tag="Front Reference",
                        expected_information="Generic name search (manual review)"
                    ))

                if fallback_queries:
                    fb_raw = PlaywrightSearchEngine.search_queries_batch(
                        fallback_queries, max_results_per_query=4, cancellation_check=cancellation_check, query_log_out=query_log
                    )
                    fb_raw_count = len(fb_raw)
                    if fb_raw:
                        fb_deduped = []
                        for cand in fb_raw:
                            cand["is_fallback"] = True
                            disc = _register_raw_discovery(cand, is_fb=True)
                            cid = disc["id"]
                            norm_u = URLDeduplicator.normalize_url(cand.get("url", ""))
                            if not URLDeduplicator.is_valid_image_url(norm_u):
                                disc["discovery_status"] = "invalid_url"
                                invalid_url_count += 1
                                continue
                            if norm_u in seen_image_keys:
                                canonical_cid = seen_image_keys[norm_u]
                                disc["discovery_status"] = "url_duplicate"
                                disc["duplicate_of"] = canonical_cid
                                disc["duplicate_type"] = "url_duplicate"
                                url_dup_count += 1
                                duplicate_cards.append({
                                    "id": cid,
                                    "url": norm_u,
                                    "original_image_url": disc["original_image_url"],
                                    "source_url": norm_u,
                                    "source_page_url": cand.get("source_page_url", ""),
                                    "source_domain": cand.get("source_domain", ""),
                                    "title": cand.get("title", "Fallback Duplicate"),
                                    "source": "Fallback Recovery",
                                    "source_engine": cand.get("source_engine", "fallback"),
                                    "query": cand.get("query", ""),
                                    "query_family": "FALLBACK_RECOVERY",
                                    "validation_status": "DUPLICATE",
                                    "verification_status": "DUPLICATE",
                                    "status": "DUPLICATE",
                                    "selected": False,
                                    "is_best_reference": False,
                                    "duplicate_of": canonical_cid,
                                    "duplicate_type": "url_duplicate",
                                    "duplicate_similarity": 1.0,
                                    "suppression_reason": "EXACT_DUPLICATE_URL",
                                    "is_fallback": True
                                })
                                continue

                            seen_image_keys[norm_u] = cid
                            cand_copy = dict(cand)
                            cand_copy["id"] = cid
                            cand_copy["url"] = norm_u
                            cand_copy["original_image_url"] = disc["original_image_url"]
                            cand_copy["source_tier"] = "Fallback Recovery"
                            cand_copy["is_fallback"] = True
                            fb_deduped.append(cand_copy)

                        if fb_deduped:
                            fb_targets = fb_deduped[:16]
                            for sk in fb_deduped[16:]:
                                download_skipped_count += 1
                                if sk["id"] in raw_disc_by_id:
                                    raw_disc_by_id[sk["id"]]["discovery_status"] = "download_budget_skipped"

                            fb_fetched = []
                            with ThreadPoolExecutor(max_workers=4) as ex:
                                for st_tag, it_obj, p_obj, r_obj in ex.map(fetch_worker, fb_targets):
                                    if st_tag == "ok" and p_obj is not None:
                                        fb_fetched.append((it_obj, p_obj, r_obj))
                                    else:
                                        download_failed_count += 1
                                        if it_obj["id"] in raw_disc_by_id:
                                            raw_disc_by_id[it_obj["id"]]["discovery_status"] = "download_failed"

                            fb_pre_acc, fb_pre_rej, _ = prefilter_candidate_batch(fb_fetched)
                            for pf_r in fb_pre_rej:
                                rid = str(pf_r.get("id"))
                                if rid in raw_disc_by_id:
                                    raw_disc_by_id[rid]["discovery_status"] = "prefilter_rejected"
                                pf_d = pf_r.get("prefilter") or {}
                                rejected_cards.append({
                                    "id": rid,
                                    "url": pf_r.get("url", ""),
                                    "original_image_url": pf_r.get("original_image_url") or pf_r.get("url", ""),
                                    "source_page_url": pf_r.get("source_page_url", ""),
                                    "source_domain": pf_r.get("source_domain", ""),
                                    "title": pf_r.get("title", "Fallback Candidate"),
                                    "source": "Fallback Recovery",
                                    "query": pf_r.get("query", ""),
                                    "query_family": "FALLBACK_RECOVERY",
                                    "validation_status": "REJECTED",
                                    "verification_status": "REJECTED",
                                    "status": "REJECTED",
                                    "selected": False,
                                    "is_best_reference": False,
                                    "prefilter_status": "rejected",
                                    "technical_usable": False,
                                    "technical_unusable_reason": f"Failed technical pre-filter: {pf_d.get('rejection_reason', 'invalid')}",
                                    "rejection_reason": f"PREFILTER_REJECTED: {pf_d.get('rejection_reason', 'invalid')}",
                                    "is_fallback": True
                                })

                            if fb_pre_acc:
                                fb_pil = [item["pil_image"] for item in fb_pre_acc]
                                try:
                                    fb_vecs = self.dinov2_engine.extract_cls_tokens_batch(fb_pil)
                                except Exception:
                                    fb_vecs = [self.dinov2_engine.extract_cls_token(img) for img in fb_pil]

                                fb_evaluated = []
                                for item, c_vec in zip(fb_pre_acc, fb_vecs):
                                    raw = item["raw_bytes"]
                                    cid = item["id"]
                                    v_sim = DinoV2Engine.cosine_similarity(seed_cls_vec, c_vec) if seed_cls_vec is not None else 0.0
                                    if cid in raw_disc_by_id:
                                        raw_disc_by_id[cid]["discovery_status"] = "evaluated"
                                    fb_evaluated.append({
                                        "id": cid,
                                        "url": item["url"],
                                        "original_image_url": item.get("original_image_url") or item["url"],
                                        "source_page_url": item.get("source_page_url", ""),
                                        "source_domain": item.get("source_domain", ""),
                                        "title": item.get("title", "Fallback Product View"),
                                        "snippet": item.get("snippet", ""),
                                        "alt_text": item.get("alt_text", ""),
                                        "branch_angle": item.get("branch_angle", "Isometric Angle"),
                                        "priority": 0.55,
                                        "target_evidence": item.get("target_evidence", "EXACT_MATCH"),
                                        "source_engine": item.get("source_engine", "fallback"),
                                        "source": "Fallback Recovery",
                                        "query": item.get("query", ""),
                                        "query_family": "FALLBACK_RECOVERY",
                                        "score": 0.55,
                                        "visual_sim_to_seed": round(v_sim, 3) if seed_cls_vec is not None else None,
                                        "cls_vector": c_vec,
                                        "raw_bytes": raw,
                                        "prefilter": item.get("prefilter"),
                                        "provenance": "FALLBACK_RECOVERY",
                                        "is_fallback": True
                                    })

                                fb_pre_split = len(fb_evaluated)
                                fb_evaluated = CompositeViewService.process_candidate_composites(
                                    candidates=fb_evaluated,
                                    identity=canonical_identity,
                                    dinov2_engine=self.dinov2_engine
                                )
                                composite_children_added += max(0, len(fb_evaluated) - fb_pre_split)
                                fb_sem_evals = evaluate_candidates_batch(
                                    fb_evaluated,
                                    identity=canonical_identity,
                                    budget=external_budget,
                                    cancellation_check=cancellation_check,
                                )

                                for c, sem_eval in zip(fb_evaluated, fb_sem_evals):
                                    cached = _cache_bytes(c.get("raw_bytes"), "verified")
                                    if cached:
                                        c["local_path"] = cached[0]
                                        c["url"] = cached[1]
                                    # Fallback items without exact ID match NEVER promote automatically to VERIFIED
                                    is_non_product_or_diff = (
                                        sem_eval.product_match == ProductMatch.DIFFERENT_PRODUCT
                                        or not sem_eval.is_product_photo
                                        or sem_eval.candidate_type in [
                                            CandidateType.DIFFERENT_PRODUCT,
                                            CandidateType.TUTORIAL_SCREENSHOT,
                                            CandidateType.INFOGRAPHIC,
                                            CandidateType.LOGO_BANNER,
                                            CandidateType.PACKAGING,
                                            CandidateType.MANUAL_DOCUMENT,
                                            CandidateType.ACCESSORY,
                                            CandidateType.IRRELEVANT
                                        ]
                                        or (bool(c.get("is_composite", False)) and not bool(c.get("derived_from_composite", False)))
                                    )
                                    fb_status = "REJECTED" if is_non_product_or_diff else "UNCERTAIN"
                                    if fb_status == "UNCERTAIN":
                                        sem_eval.uncertainty_reason = sem_eval.uncertainty_reason or "Recovered via broad fallback search without verified exact model match; requires manual review."
                                    c_card = _build_card(
                                        c_item=c,
                                        sem_eval_obj=sem_eval,
                                        coord_obj={"x": 0.0, "y": 0.0},
                                        is_sel=False,
                                        ver_status=fb_status
                                    )
                                    if fb_status == "UNCERTAIN":
                                        uncertain_cards.append(c_card)
                                    else:
                                        rejected_cards.append(c_card)
                                    final_cards.append(c_card)

                                logger.info(
                                    f"[FALLBACK PATHWAY] Broad fallback produced {sum(1 for x in uncertain_cards if x.get('is_fallback'))} "
                                    f"UNCERTAIN candidates held for manual review (0 auto-promoted to VERIFIED)."
                                )

        # Compute VLM / validation degradation telemetry
        vlm_status = VLMViewpointClassifier.get_service_status()
        any_eval_degraded = any(getattr(e, "validation_degraded", False) for e in semantic_evaluations)
        validation_degraded = bool(vlm_status.get("degraded", False)) or any_eval_degraded
        degraded_reason = vlm_status.get("degraded_reason")
        if not degraded_reason and any_eval_degraded:
            degraded_reason = next((e.degraded_reason for e in semantic_evaluations if e.degraded_reason), "VLM validation degraded to heuristic checks.")

        # Reconcile all candidate counts
        total_discovered_count = len(raw_discoveries)
        verified_count = len(verified_cards)
        rejected_count_final = len(rejected_cards)
        uncertain_count = len(uncertain_cards)
        duplicates_count = len(duplicate_cards)
        non_downloadable_count = invalid_url_count + download_skipped_count + download_failed_count
        accounted_total = verified_count + rejected_count_final + uncertain_count + duplicates_count + non_downloadable_count
        expected_total = total_discovered_count + composite_children_added
        reconciliation_delta = expected_total - accounted_total

        candidate_counts = {
            "total_discovered": total_discovered_count,
            "composite_children_added": composite_children_added,
            "expected_reconciled_total": expected_total,
            "verified": verified_count,
            "rejected": rejected_count_final,
            "uncertain": uncertain_count,
            "duplicates": duplicates_count,
            "url_duplicates": url_dup_count,
            "seed_duplicates": seed_dup_count,
            "near_or_byte_duplicates": max(0, duplicates_count - url_dup_count - seed_dup_count),
            "invalid_urls": invalid_url_count,
            "download_failed": download_failed_count,
            "download_budget_skipped": download_skipped_count,
            "prefilter_rejected": len(prefilter_rejected),
            "semantic_rejected": max(0, rejected_count_final - len(prefilter_rejected)),
            "selected_references": len(curated_cards),
            "accounted_total": accounted_total,
            "reconciliation_delta": reconciliation_delta
        }

        all_gallery_cards = verified_cards + uncertain_cards + rejected_cards + duplicate_cards

        total_elapsed_ms = int((time.time() - t_pipeline_start) * 1000)
        research_duration_sec = round(total_elapsed_ms / 1000.0, 2)
        telemetry_timing["total_pipeline_ms"] = total_elapsed_ms
        telemetry_timing["research_duration_sec"] = research_duration_sec

        logger.info(
            f"[RESEARCH RESPONSE] Pipeline complete in {research_duration_sec}s: "
            f"discovered={total_discovered_count}, verified={verified_count}, uncertain={uncertain_count}, "
            f"rejected={rejected_count_final}, duplicates={duplicates_count}, delta={reconciliation_delta} "
            f"(Best Reference: {best_ref_candidate})"
        )

        prod_identifier = (
            product_id
            or product_sku
            or canonical_identity.canonical_model
            or canonical_identity.canonical_product_name
            or canonical_identity.raw_identity.product_name
            or "UNKNOWN_PRODUCT"
        )

        error_queries = [q for q in query_log if q.get("status") == "error"]
        search_queries_only = [q for q in query_log if q.get("pass_stage", 0) >= 1]
        official_failures = [
            o for o in official_source_outcomes
            if o.get("status") in ("OFFICIAL_BLOCKED", "OFFICIAL_NETWORK_FAILURE", "OFFICIAL_BROWSER_FAILURE")
        ]
        all_search_errored = (
            bool(search_queries_only)
            and len([q for q in search_queries_only if q.get("status") == "error"]) >= len(search_queries_only)
            and total_discovered_count == 0
        ) or (
            bool(official_source_outcomes)
            and not search_queries_only
            and len(official_failures) >= len(official_source_outcomes)
            and total_discovered_count == 0
        )
        search_available = len(error_queries) == 0

        if all_search_errored:
            failure_mode = (
                official_failures[0]["status"]
                if official_failures and not search_queries_only
                else "RESEARCH_INFRASTRUCTURE_FAILURE"
            )
            failure_explanation = (
                f"Research source/search requests failed with infrastructure/network errors "
                f"({error_queries[0].get('error') or 'Search engine unavailable'})."
            )
            research_outcome = "OPERATIONAL_FAILURE"
        elif validation_degraded or error_queries or official_failures:
            research_outcome = "DEGRADED_PARTIAL"
        elif verified_count == 0 and len(uncertain_cards) == 0:
            research_outcome = "SUCCESS_NO_MATCHES"
        else:
            research_outcome = "SUCCESS"

        validation_status_info = {
            "vlm_available": bool(vlm_status.get("vlm_available", False)),
            "vlm_provider": vlm_status.get("provider", "heuristic_offline"),
            "validation_degraded": validation_degraded,
            "degraded_reason": degraded_reason if validation_degraded else None,
            "dino_available": bool(self.dinov2_engine is not None),
            "search_available": search_available,
            "query_error_count": len(error_queries),
            "official_source_outcomes": official_source_outcomes,
            "research_outcome": research_outcome,
        }

        return {
            "product_id": prod_identifier,
            "research_outcome": research_outcome,
            "search_error": error_queries[0].get("error") if all_search_errored else None,
            "sources": discovered_sources,
            "candidates": all_gallery_cards,
            "raw_discoveries": raw_discoveries,
            "verified_candidates": verified_cards,
            "curated_candidates": curated_cards,
            "rejected_candidates": rejected_cards,
            "uncertain_candidates": uncertain_cards,
            "duplicate_candidates": duplicate_cards,
            "all_candidates": all_gallery_cards,
            "selected_views": selected_views,
            "recommendations": recommendations,
            "ai_recommendation_summary": ai_recommendation_summary,
            "seed_coordinates": seed_coord,
            "candidate_counts": candidate_counts,
            "total_queries_planned": len(planned_queries),
            "total_queries_executed": len(query_log),
            "query_log": query_log,
            "total_harvested": total_discovered_count,
            "total_discovered": total_discovered_count,
            "total_deduped_urls": len(deduped_candidates),
            "total_downloaded": len(fetched),
            "total_prefilter_accepted": len(prefilter_accepted),
            "total_prefilter_rejected": len(prefilter_rejected),
            "prefilter_rejections": rejection_counts,
            "prefilter_audit_log": prefilter_rejected,
            "total_evaluated": len(evaluated_candidates),
            "total_accepted": verified_count,
            "research_duration_sec": research_duration_sec,
            "fallback_attempted": fallback_attempted,
            "failure_mode": failure_mode,
            "failure_explanation": failure_explanation,
            "validation_status_info": validation_status_info,
            "research_summary": {
                "product_queried": canonical_identity.canonical_product_name or canonical_identity.raw_identity.product_name,
                "total_retrieved": total_discovered_count,
                "total_discovered": total_discovered_count,
                "duplicates_removed": duplicates_count,
                "rejected_as_irrelevant": rejected_count_final,
                "uncertain_count": uncertain_count,
                "verified_count": verified_count,
                "selected_reference": 1 if bool(best_ref_obj) else 0,
                "has_best_reference": bool(best_ref_obj),
                "fallback_attempted": fallback_attempted,
                "failure_mode": failure_mode,
                "failure_explanation": failure_explanation,
                "validation_degraded": validation_degraded,
                "degraded_reason": degraded_reason if validation_degraded else None,
                "reconciliation_delta": reconciliation_delta,
                "research_duration_sec": research_duration_sec
            },
            "best_reference": best_ref_obj,
            "semantic_audit_log": semantic_audit_log,
            "telemetry_timing": telemetry_timing,
            "evidence_matrix": curated_pool.evidence_matrix.model_dump(),
            "curation_telemetry": curated_pool.curation_telemetry.model_dump(),
            "planned_queries": [q.model_dump() for q in planned_queries]
        }



# ============================================================================
# CONVENIENCE EXPORTS & BACKWARD COMPATIBILITY
# ============================================================================
def harvest_and_filter(
    seed_image: Optional[Union[str, Path, Image.Image]] = None,
    target_queries: Optional[List[str]] = None,
    max_candidates: int = 12,
    similarity_threshold: float = 0.55,
    dynamic_urls: Optional[List[str]] = None,
    product_title: str = "",
    product_sku: str = "",
    product_id: str = "",
    model_number: str = "",
    article_number: str = "",
    part_number: str = "",
    brand: str = "",
    category: str = "",
    user_prompt: str = ""
) -> Dict[str, Any]:
    return ScrapingPipelineManager().execute_pipeline(
        seed_image=seed_image,
        target_queries=target_queries,
        max_candidates=max_candidates,
        similarity_threshold=similarity_threshold,
        dynamic_urls=dynamic_urls,
        product_title=product_title,
        product_sku=product_sku,
        product_id=product_id,
        model_number=model_number,
        article_number=article_number,
        part_number=part_number,
        brand=brand,
        category=category,
        user_prompt=user_prompt
    )
