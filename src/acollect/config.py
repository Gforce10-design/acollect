"""설정 한 곳. 내장값 위에 사용자 설정 파일(--config 또는 ACOLLECT_CONFIG)을 덮는다. 브라우저는 쓰지 않는다."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11
    tomllib = None

DEFAULT_TOML = """
[store]
root = "~/acollect-store"

[engines]
# 일반 쪽은 urllib 하나로만 읽는다. 앞의 셋은 정해진 주소(Elsevier, DOI, PubMed)에만 쓴다.
fetch = ["elsevier_api", "oa_doi", "pubmed_epmc", "urllib"]
extract = ["trafilatura", "markdownify", "html_text"]
search = ["searxng"]

[searxng]
url = "http://127.0.0.1:8888"
min_interval_seconds = 1.5

[limits]
timeout_seconds = 30
max_bytes = 20000000
# 훑기 한 번의 최대. 부르는 쪽이 더 크게 달라고 해도 여기까지만 한다.
crawl_max_pages = 200
crawl_max_depth = 10
crawl_max_seconds = 900
crawl_max_total_bytes = 100000000
crawl_min_interval_seconds = 1.0

[quality]
min_chars = 200

[deny]
# 금융 로그인 사이트는 이 도구로 수집하지 않는다.
hosts = [
  "fnguide.com", "comp.fnguide.com", "interactivebrokers.com", "ibkr.com",
  "kiwoom.com", "samsungpop.com", "miraeasset.com", "kbsec.com",
  "shinhansec.com", "nhqv.com", "truefriend.com", "koreainvestment.com",
]
"""


@dataclass
class Config:
    store_root: Path
    fetch_engines: list[str]
    extract_engines: list[str]
    search_engines: list[str]
    searxng_url: str
    timeout: int
    max_bytes: int
    deny_hosts: list[str] = field(default_factory=list)
    min_chars: int = 200
    search_min_interval: float = 1.5
    crawl_max_pages: int = 200
    crawl_max_depth: int = 10
    crawl_max_seconds: int = 900
    crawl_max_total_bytes: int = 100_000_000
    crawl_min_interval: float = 1.0


def _parse(text: str) -> dict:
    if tomllib is None:
        raise RuntimeError("Python 3.11 이상이 필요합니다(tomllib).")
    return tomllib.loads(text)


def load(path: str | os.PathLike | None = None) -> Config:
    data = _parse(DEFAULT_TOML)
    path = path or os.environ.get("ACOLLECT_CONFIG")
    if path:
        user = _parse(Path(path).expanduser().read_text(encoding="utf-8"))
        for section, values in user.items():
            data.setdefault(section, {}).update(values)
    e = data["engines"]
    return Config(
        store_root=Path(data["store"]["root"]).expanduser(),
        fetch_engines=list(e["fetch"]),
        extract_engines=list(e["extract"]),
        search_engines=list(e["search"]),
        searxng_url=data["searxng"]["url"].rstrip("/"),
        timeout=int(data["limits"]["timeout_seconds"]),
        max_bytes=int(data["limits"]["max_bytes"]),
        deny_hosts=[h.lower() for h in data["deny"]["hosts"]],
        min_chars=int(data.get("quality", {}).get("min_chars", 200)),
        search_min_interval=float(data.get("searxng", {}).get("min_interval_seconds", 1.5)),
        crawl_max_pages=int(data["limits"]["crawl_max_pages"]),
        crawl_max_depth=int(data["limits"]["crawl_max_depth"]),
        crawl_max_seconds=int(data["limits"]["crawl_max_seconds"]),
        crawl_max_total_bytes=int(data["limits"]["crawl_max_total_bytes"]),
        crawl_min_interval=max(1.0, float(data["limits"]["crawl_min_interval_seconds"])),  # 1초보다 촘촘하게는 묻지 않는다
    )
