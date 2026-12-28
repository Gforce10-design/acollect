"""자료(공급자) 중개 층: discover → inspect → run. 공급자 하나 = providers/ 아래 파일 하나.

공급자 파일은 PROVIDER 사전(계약)과 run(options) 함수를 둔다.
계약 칸: id, category, title, description, inputs{이름:{type,required,description}}, outputs(설명),
         source(원천 URL 또는 로컬 경로), cost("free"|"paid"|"login"), local(bool).
키가 필요한 공급자는 키를 환경 변수에서만 읽고 계약에 이름만 적는다.
"""
from __future__ import annotations

import importlib
import pkgutil

from . import providers as _pkg


class ProviderError(Exception):
    pass


class _Entry:
    """공급자 하나(PROVIDER+run 또는 PROVIDERS 목록의 한 칸)."""
    def __init__(self, spec, runner, example=None):
        self.PROVIDER, self.run, self.EXAMPLE = spec, runner, example


def _load() -> dict[str, _Entry]:
    found = {}
    for info in pkgutil.walk_packages(_pkg.__path__, _pkg.__name__ + "."):
        mod = importlib.import_module(info.name)
        spec = getattr(mod, "PROVIDER", None)
        if isinstance(spec, dict) and callable(getattr(mod, "run", None)):
            found[spec["id"]] = _Entry(spec, mod.run, getattr(mod, "EXAMPLE", None))
        for item in getattr(mod, "PROVIDERS", []) or []:
            spec = {k: v for k, v in item.items() if k not in ("run", "example")}
            found[spec["id"]] = _Entry(spec, item["run"], item.get("example"))
    return found


REQUIRED = ("id", "category", "title", "description", "inputs", "outputs", "source", "cost")


def discover(query: str = "", category: str | None = None) -> list[dict]:
    q = query.lower().split()
    out = []
    for pid, mod in sorted(_load().items()):
        s = mod.PROVIDER
        text = " ".join(str(s.get(k, "")) for k in ("id", "title", "description", "category")).lower()
        if category and s["category"] != category:
            continue
        if all(w in text for w in q):
            out.append({k: s[k] for k in ("id", "category", "title", "description", "cost")}
                       | {"local": bool(s.get("local"))})
    # 로컬 자료를 읽는 공급자를 더했으면 그것부터
    return sorted(out, key=lambda s: (not s["local"], s["id"]))


def inspect(provider_id: str) -> dict:
    mod = _load().get(provider_id)
    if not mod:
        raise ProviderError(f"없는 공급자: {provider_id}")
    spec = dict(mod.PROVIDER)
    missing = [k for k in REQUIRED if k not in spec]
    if missing:
        raise ProviderError(f"계약 칸 누락 {missing}: {provider_id}")
    spec["example"] = getattr(mod, "EXAMPLE", None)
    return spec


def run(provider_id: str, options: dict) -> dict:
    spec = inspect(provider_id)
    for name, rule in spec["inputs"].items():
        if rule.get("required") and name not in options:
            raise ProviderError(f"필수 입력 없음: {name}")
    unknown = set(options) - set(spec["inputs"])
    if unknown:
        raise ProviderError(f"모르는 입력: {sorted(unknown)}")
    if spec["cost"] != "free":
        raise ProviderError(f"{spec['cost']} 공급자는 실행하지 않습니다(무료 공급자만 실행): {provider_id}")
    from .providers._http import ProviderHTTPError
    try:
        result = _load()[provider_id].run(options)
    except ProviderHTTPError as e:  # 통신 실패와 «결과 0건»을 섞지 않는다: 실패는 종류를 달아 올린다
        err = ProviderError(f"{provider_id} 호출 실패 — {e} (시도 {e.attempts}회)")
        err.kind, err.status, err.retry_after = e.kind, e.status, e.retry_after
        raise err from None
    from . import netguard
    return netguard.sanitize_payload(
        {"provider": provider_id, "source": spec["source"], "data": result},
        preserve_keys=frozenset(),
    )
