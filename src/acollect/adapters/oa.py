"""오픈 액세스(OA) 논문 본문 — 키 없는 길(단일 transport.request()만 사용).

- 모든 OA 조회·후보 PDF·Zenodo·Europe PMC 요청이 transport.request()를 거친다(프록시 무시·IP 고정·deny_hosts·max_bytes·truncated 전달).
- 401·402·403·407·429 거절(RefusedStop)이나 policy.Denied 발생 시 후속 후보를 두드리지 않고 즉시 중단한다.
- provenance(oa_url 포함)는 netguard.sanitize_payload()로 정제한다.
"""
from __future__ import annotations

import json
import os
import re
import xml.etree.ElementTree as ET
from urllib.parse import quote, unquote

from .. import netguard, policy, transport, verdict
from . import Blocked, FetchResult, NotApplicable, RefusedStop, Unavailable, register

UA = "acollect/0.1 (personal research tool; open-access lookup)"
DEFAULT_EMAIL = "acollect-tool@example.org"


def doi_of(url: str):
    p = netguard.parse_http_url(url)
    if p is None:
        return None
    host = p.host
    path = unquote(p.path)
    if host in ("doi.org", "dx.doi.org") and re.match(r"/10\.\d{4,9}/\S+", path):
        return path[1:]
    return None


def pdf_candidates(unpaywall: dict | None, openalex: dict | None) -> list[str]:
    repo, pub = [], []
    for loc in (unpaywall or {}).get("oa_locations") or []:
        u = loc.get("url_for_pdf")
        if u:
            (repo if loc.get("host_type") == "repository" else pub).append(u)
    for loc in (openalex or {}).get("locations") or []:
        u = loc.get("pdf_url")
        if u and loc.get("is_oa"):
            src = (loc.get("source") or {}).get("type")
            (repo if src == "repository" else pub).append(u)
    seen, out = set(), []
    for u in repo + pub:
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def landing_repos(unpaywall: dict | None, openalex: dict | None) -> list[str]:
    out = []
    for loc in (unpaywall or {}).get("oa_locations") or []:
        if loc.get("host_type") == "repository" and not loc.get("url_for_pdf") and loc.get("url_for_landing_page"):
            out.append(loc["url_for_landing_page"])
    for loc in (openalex or {}).get("locations") or []:
        if loc.get("is_oa") and not loc.get("pdf_url") and loc.get("landing_page_url"):
            out.append(loc["landing_page_url"])
    return list(dict.fromkeys(out))


def zenodo_record_id(url: str):
    m = re.match(r"https?://(?:www\.)?zenodo\.org/(?:records|record)/(\d+)", url or "")
    return m.group(1) if m else None


def jats_text(xml: bytes, into: list[str] | None = None) -> str:
    root = ET.fromstring(xml)
    title = " ".join("".join(t.itertext()).split()) if (t := root.find(".//article-title")) is not None else ""
    parts = []
    body: list[str] = []
    for sec in root.iter():
        if sec.tag in ("abstract", "body"):
            for p in sec.iter():
                if p.tag in ("title", "p"):
                    txt = " ".join("".join(p.itertext()).split())
                    if txt:
                        parts.append(("## " if p.tag == "title" else "") + verdict.put(txt, body))
    if into is not None:
        into += [title, *body] if title else body  # 제목이 글의 맨 앞이다
    return (f"# {verdict.escape(title)}\n\n" if title else "") + "\n\n".join(parts)


def _get(url: str, timeout: int, max_bytes: int, deny_hosts=(), *, params=None, headers=None) -> transport.TransportResponse:
    hdrs = {"User-Agent": UA, **(headers or {})}
    return transport.request(
        url,
        backend="curl_cffi",
        timeout=timeout,
        max_bytes=max_bytes,
        deny_hosts=deny_hosts,
        params=params,
        headers=hdrs,
        allow_redirects=True,
        stop_on_refusal=True,
        engine_tag="oa_doi",
    )


def _json_or_none(resp: transport.TransportResponse):
    if resp.status != 200 or resp.truncated:
        return None
    try:
        data = json.loads(resp.body.decode("utf-8"))
        return data if isinstance(data, dict) else None
    except (UnicodeDecodeError, ValueError):
        return None


def pdf_reader_available() -> bool:
    import shutil
    return bool(shutil.which("pdftotext") or os.path.exists("/opt/homebrew/bin/pdftotext"))


def _is_pdf(resp: transport.TransportResponse) -> bool:
    return resp.status == 200 and resp.body[:5] == b"%PDF-"


def location_info(unpaywall: dict | None, openalex: dict | None) -> dict:
    info = {}
    for loc in (unpaywall or {}).get("oa_locations") or []:
        for u in (loc.get("url_for_pdf"), loc.get("url_for_landing_page")):
            if u:
                info.setdefault(u, {"license": loc.get("license"), "version": loc.get("version")})
    for loc in (openalex or {}).get("locations") or []:
        for u in (loc.get("pdf_url"), loc.get("landing_page_url")):
            if u:
                cur = info.setdefault(u, {"license": None, "version": None})
                cur["license"] = cur["license"] or loc.get("license")
                cur["version"] = cur["version"] or loc.get("version")
    return info


def _prov(source: str, url: str, info: dict, license_=None, version=None) -> dict:
    i = info.get(url) or {}
    return netguard.sanitize_payload({
        "oa_source": source,
        "oa_url": netguard.sanitize_url(url),
        "oa_license": license_ or i.get("license") or "unknown",
        "oa_version": version or i.get("version") or "unknown",
    }, preserve_keys=frozenset())


def _repo_pdfs(unpaywall, openalex) -> list[str]:
    out = []
    for loc in (unpaywall or {}).get("oa_locations") or []:
        if loc.get("url_for_pdf") and loc.get("host_type") == "repository":
            out.append(loc["url_for_pdf"])
    for loc in (openalex or {}).get("locations") or []:
        if loc.get("pdf_url") and loc.get("is_oa") and (loc.get("source") or {}).get("type") == "repository":
            out.append(loc["pdf_url"])
    return out


@register("fetch", "oa_doi")
def fetch_oa(url: str, timeout: int, max_bytes: int, deny_hosts=()) -> FetchResult:
    """순서: 저장소 공개본(OpenAlex·Unpaywall 위치, Zenodo) → Europe PMC → 출판사 공개 PDF.
    RefusedStop(401·402·403·407·429) 또는 policy.Denied 발생 시 즉시 중단(후속 호출 0건)."""
    doi = doi_of(url)
    if not doi:
        raise NotApplicable("DOI 주소 아님")
    tried = []
    meta_cap = min(max_bytes, 2_000_000)

    # 1) 공개 위치 목록: OpenAlex 먼저, Unpaywall 보충
    oa = _get(f"https://api.openalex.org/works/doi:{quote(doi)}", timeout, meta_cap, deny_hosts)
    oaj = _json_or_none(oa)
    email = os.environ.get("ACOLLECT_OA_EMAIL") or DEFAULT_EMAIL
    up = _get(f"https://api.unpaywall.org/v2/{quote(doi)}", timeout, meta_cap, deny_hosts, params={"email": email})
    upj = _json_or_none(up)
    if upj is None and oaj is None:
        raise Unavailable(f"oa_doi: openalex {oa.status}, unpaywall {up.status}")
    if not ((upj or {}).get("is_oa") or ((oaj or {}).get("open_access") or {}).get("is_oa")):
        raise Unavailable("oa_doi: 공개본 없음(OA 아님)")

    info = location_info(upj, oaj)
    pdf_ok = pdf_reader_available()
    cands = pdf_candidates(upj, oaj)
    repo_set = set(_repo_pdfs(upj, oaj))
    repo_pdfs = [u for u in cands if u in repo_set]
    pub_pdfs = [u for u in cands if u not in repo_set]

    # 2) 저장소 PDF, 3) 저장소 기록(Zenodo API)
    if pdf_ok:
        for pdf in repo_pdfs:
            x = _get(pdf, timeout, max_bytes, deny_hosts)
            if _is_pdf(x):
                return FetchResult(
                    netguard.sanitize_url(url), x.final_url, 200, x.body,
                    "application/pdf", "oa_doi", _prov("repository", pdf, info),
                    truncated=x.truncated,
                )
            tried.append(f"{(netguard.parse_http_url(pdf).host if netguard.parse_http_url(pdf) else 'bad-url')} {x.status}")
        for land in landing_repos(upj, oaj):
            rid = zenodo_record_id(land)
            if not rid:
                continue
            z = _get(f"https://zenodo.org/api/records/{rid}", timeout, meta_cap, deny_hosts,
                     headers={"Accept": "application/json"})
            zj = _json_or_none(z)
            if not zj:
                tried.append(f"zenodo {z.status}")
                continue
            lic = ((zj.get("metadata") or {}).get("license") or {}).get("id")
            for f in zj.get("files", []):
                if not f.get("key", "").lower().endswith(".pdf"):
                    continue
                self_link = (f.get("links") or {}).get("self")
                if not self_link:
                    continue
                x = _get(self_link, timeout, max_bytes, deny_hosts)
                if _is_pdf(x):
                    return FetchResult(
                        netguard.sanitize_url(url), netguard.sanitize_url(land), 200, x.body,
                        "application/pdf", "oa_doi",
                        _prov("zenodo", self_link, info, license_=lic, version=(info.get(land) or {}).get("version")),
                        truncated=x.truncated,
                    )
                tried.append(f"zenodo file {x.status}")

    # 4) Europe PMC: 공개 PMC 본문(XML → 글)
    r = _get("https://www.ebi.ac.uk/europepmc/webservices/rest/search", timeout, meta_cap, deny_hosts,
             params={"query": f'DOI:"{doi}"', "format": "json", "resultType": "core"})
    rj = _json_or_none(r)
    if rj:
        for hit in (rj.get("resultList") or {}).get("result") or []:
            pmcid = hit.get("pmcid")
            if pmcid and hit.get("isOpenAccess") == "Y":
                src = f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pmcid}/fullTextXML"
                x = _get(src, timeout, max_bytes, deny_hosts)
                if x.status == 200 and not x.truncated and x.body.lstrip()[:1] == b"<":
                    inserted: list[str] = []
                    text = jats_text(x.body, inserted)
                    if text:
                        enc = text.encode("utf-8")
                        trunc = len(enc) > max_bytes
                        if trunc:
                            enc = verdict.cut_text(text, len(enc[:max_bytes].decode("utf-8", "ignore"))).encode("utf-8")
                        return FetchResult(
                            netguard.sanitize_url(url), f"https://europepmc.org/article/PMC/{pmcid}", 200,
                            enc, "text/plain; charset=utf-8",
                            "oa_doi", _prov("europepmc", src, info, license_=hit.get("license")),
                            truncated=trunc, inserted=() if trunc else tuple(inserted),  # 자른 글은 cut_text가 앞부분임을 지킨다
                        )
                tried.append(f"pmc {x.status}")
    else:
        tried.append(f"europepmc {r.status}")

    # 5) 출판사 공개 PDF
    if pdf_ok:
        for pdf in pub_pdfs:
            x = _get(pdf, timeout, max_bytes, deny_hosts)
            if _is_pdf(x):
                return FetchResult(
                    netguard.sanitize_url(url), x.final_url, 200, x.body,
                    "application/pdf", "oa_doi", _prov("publisher", pdf, info),
                    truncated=x.truncated,
                )
            tried.append(f"{(netguard.parse_http_url(pdf).host if netguard.parse_http_url(pdf) else 'bad-url')} {x.status}")
    elif cands or landing_repos(upj, oaj):
        tried.append("PDF 읽기 부품 없음")

    raise Blocked("oa_doi: 공개 위치 모두 실패(" + ", ".join(tried[:6]) + ")")
