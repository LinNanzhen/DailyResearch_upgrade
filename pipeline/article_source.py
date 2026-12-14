"""Bounded retrieval of openly reusable article evidence and one original figure."""
from __future__ import annotations

import json
import re
from urllib.parse import quote, urlsplit
from xml.etree import ElementTree as ET

import requests

BUCKET = "https://pmc-oa-opendata.s3.amazonaws.com/"
IDCONV = "https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/"
XLINK = "{http://www.w3.org/1999/xlink}href"
LICENSES = {"CC BY", "CC0"}
IMAGE = re.compile(r"^[\w.-]+\.(?:jpe?g|png|gif|webp)$", re.I)


def _get(url: str, *, limit: int = 1_500_000, params=None) -> bytes:
    with requests.get(url, params=params, timeout=(6, 8), stream=True,
                      headers={"User-Agent": "DailyResearch-digest/2.1"}, allow_redirects=False) as r:
        r.raise_for_status()
        if r.status_code != 200:
            raise ValueError("unexpected status")
        payload = bytearray()
        for chunk in r.iter_content(65536):
            payload.extend(chunk)
            if len(payload) > limit:
                raise ValueError("source exceeds size limit")
        return bytes(payload)


def _versions(pmcid: str) -> list[str]:
    result = ET.fromstring(_get(BUCKET, params={"list-type": "2", "delimiter": "/", "prefix": pmcid + "."}, limit=100_000))
    result = sorted({p.text[:-1] for p in result.findall(".//{*}CommonPrefixes/{*}Prefix")
                     if p.text and re.fullmatch(pmcid + r"\.\d+/", p.text)},
                    key=lambda v: int(v.split(".")[1]), reverse=True)
    return result[:3]


def _metadata(version: str) -> dict:
    return json.loads(_get(f"{BUCKET}{version}/{version}.json", limit=90_000))


def _text(node) -> str:
    return " ".join("".join(node.itertext()).split()) if node is not None else ""


def _norm_doi(value) -> str:
    return str(value or "").strip().lower().removeprefix("https://doi.org/")


def _license_link(root, code) -> str:
    # Prefer a version stated in the license, not a guessed default.
    permissions = root.find("./front/article-meta/permissions")
    text = ET.tostring(permissions, encoding="unicode") if permissions is not None else ""
    path = r"licenses/by/\d\.\d/" if code == "CC BY" else r"publicdomain/zero/1\.0/"
    hit = re.search(r"https?://creativecommons\.org/" + path, text, flags=re.I)
    if hit:
        return "https://" + hit.group(0).split("://", 1)[1]
    if code == "CC BY":
        version = re.search(r"Attribution(?: \(CC BY\))?\s+(\d\.\d)", text, re.I)
        if version:
            return f"https://creativecommons.org/licenses/by/{version[1]}/"
    return ""


def _sections(root) -> str:
    body = root.find("./body")
    if body is None:
        return ""
    found = {}
    for sec in body.findall("./sec"):
        title = _text(sec.find("./title"))
        marker = (sec.get("sec-type", "") + " " + title).lower()
        if any(t in marker for t in ("result", "finding")):
            label, limit = "Results", 4800
        elif any(t in marker for t in ("method", "material", "study design")):
            label, limit = "Methods", 1700
        elif any(t in marker for t in ("discussion", "conclusion", "limitation")):
            label, limit = "Discussion / limitations", 1100
        else:
            continue
        paras = " ".join(_text(p) for p in sec.findall(".//p"))
        if paras:
            found[label] = (found.get(label, "") + " " + paras).strip()[:limit]
    # If results do not have a recognizable heading, don't imply full-text verification.
    if "Results" not in found:
        return ""
    return "\n".join(f"{k}: {found[k]}" for k in ("Results", "Methods", "Discussion / limitations") if k in found)


def _original_figure(root, doc, version: str) -> dict:
    license_url = _license_link(root, doc["license_code"])
    if not license_url or not doc.get("citation"):
        return {}
    names = []
    for author in root.findall("./front/article-meta/contrib-group/contrib"):
        if author.get("contrib-type") != "author":
            continue
        name = author.find("name")
        if name is not None and _text(name.find("surname")):
            names.append(" ".join(filter(None, (_text(name.find("given-names")), _text(name.find("surname"))))))
    credit = doc["citation"]
    if names:
        credit = names[0] + (" 等. " if len(names) > 1 else ". ") + credit
    media = {}
    prefix = "/" + version + "/"
    for entry in doc.get("media_urls", []):
        u = urlsplit(entry)
        name = u.path.removeprefix(prefix)
        if u.scheme == "s3" and u.netloc == "pmc-oa-opendata" and u.path.startswith(prefix) and IMAGE.fullmatch(name):
            media[name] = BUCKET + version + "/" + quote(name)
    candidates = []
    for fig in root.findall(".//fig"):
        caption = _text(fig.find("caption"))
        label = _text(fig.find("label"))
        fig_text = ET.tostring(fig, encoding="unicode")
        # Skip figures with separate rights/credit notices and sensitive clinical photos.
        if not caption or not label or re.search(r"(?i)reproduc|adapted from|courtesy|permission|copyright|<attrib|<permissions|third.party|clinical photograph|patient (?:image|photo|face)", fig_text):
            continue
        graphic = fig.find("graphic")
        if graphic is None:
            continue
        href = graphic.get(XLINK, "")
        if href not in media:
            continue
        obj = {"url": media[href], "source": f"https://pmc.ncbi.nlm.nih.gov/articles/{doc['pmcid']}/",
               "label": label, "license": doc["license_code"], "license_url": license_url,
               "credit": credit}
        candidates.append((bool(re.search(r"(?i)flow (?:chart|diagram)|PRISMA|selection process", caption)), obj))
    # Prefer a results figure to a study selection diagram.
    return min(candidates, key=lambda item: item[0])[1] if candidates else {}


def lookup(paper: dict) -> dict:
    try:
        pmcid = str(paper.get("pmcid") or "").upper()
        pmid = str(paper.get("pmid") or "").strip()
        doi = _norm_doi(paper.get("doi"))
        if not pmcid and (doi or pmid):
            record = json.loads(_get(IDCONV, params={"ids": pmid or doi, "format": "json"}, limit=40_000))
            pmcid = str(next(iter(record.get("records", [])), {}).get("pmcid") or "").upper()
        if not re.fullmatch(r"PMC[0-9]+", pmcid):
            return {}
        for version in _versions(pmcid):
            doc = _metadata(version)
            if doc.get("is_retracted"):
                return {}
            if doc.get("pmcid") != pmcid or not doc.get("is_pmc_openaccess") or doc.get("is_manuscript") or doc.get("license_code") not in LICENSES:
                continue
            if (doi and doi != _norm_doi(doc.get("doi"))) or (pmid and pmid != str(doc.get("pmid") or "")):
                continue
            root = ET.fromstring(_get(f"{BUCKET}{version}/{version}.xml"))
            return {"pmcid": pmcid, "evidence": _sections(root), "figure": _original_figure(root, doc, version)}
    except (requests.RequestException, ValueError, TypeError, AttributeError, KeyError, ET.ParseError):
        # A missing/deposited-later article must not delay or break an edition.
        pass
    return {}


def safe_figure(paper: dict) -> dict:
    f = paper.get("figure") or {}
    if (re.fullmatch(r"https://pmc-oa-opendata\.s3\.amazonaws\.com/PMC\d+\.\d+/[\w.-]+\.(?:jpe?g|png|gif|webp)", str(f.get("url", "")), re.I)
            and re.fullmatch(r"https://pmc\.ncbi\.nlm\.nih\.gov/articles/PMC\d+/", str(f.get("source", "")))
            and re.fullmatch(r"https://creativecommons\.org/(?:licenses/by/[\d.]+|publicdomain/zero/1\.0)/", str(f.get("license_url", "")))):
        return f
    return {}
