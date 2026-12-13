"""Resolve a public identifier in the worker, without sending any library data."""
import asyncio
import re

from .. import aggregator, config
from ..http import Fetcher
from ..providers import build_providers

ARXIV = re.compile(r"(?:arxiv:)?(\d{4}\.\d{4,5}(?:v\d+)?)", re.I)

# Path suffixes that are clearly an HTML landing/abstract page, not a file.
_HTML_SUFFIX = re.compile(r"\.(?:html?|xhtml|php|aspx)(?:$|[?#].*)", re.I)


def _clearly_not_pdf(url):
    """True only when the URL path plainly names an HTML page.

    Providers sometimes return a landing page as ``pdf_url`` (W2 live
    evidence: PMC / NeurIPS Abstract.html / JSS view URLs). Detecting that
    here lets the job fail with a distinct, honest error before any
    download, instead of the generic "Invalid source or document".
    URLs without a clear page suffix are left to the downloader + ingest
    signature check, which remains authoritative.
    """
    if not isinstance(url, str):
        return True
    return bool(_HTML_SUFFIX.search(url.split("#", 1)[0].split("?", 1)[0]))


async def _lookup(identifier, sources):
    try:
        key = config.get_api_key()
    except ValueError:
        key = None
    fetcher = Fetcher(cache=None)
    try:
        result = await aggregator.get_paper(
            build_providers(fetcher, {"api_key": key}), identifier, sources or None
        )
    finally:
        await fetcher.close()
    paper = result.get("paper")
    if not paper:
        if result.get("errors"):
            raise RuntimeError("Provider lookup failed")
        raise ValueError("Paper not found")
    return paper


def resolve(item):
    identifier = item["identifier"].strip()
    arxiv = ARXIV.fullmatch(identifier)
    if arxiv:
        return dict(url=f"https://arxiv.org/pdf/{arxiv[1]}", alias=item["alias"],
                    metadata={"eprint": arxiv[1]})
    if not aggregator._looks_like_doi(identifier):
        raise ValueError("Expected DOI or arXiv identifier")
    try:
        paper = asyncio.run(asyncio.wait_for(_lookup(identifier, item.get("sources")), 60))
    except asyncio.TimeoutError as exc:
        raise RuntimeError("Provider timeout") from exc
    url = paper.get("pdf_url")
    if paper.get("is_open_access") is False or not url:
        raise ValueError("No open PDF available")
    if _clearly_not_pdf(url):
        raise ValueError("Provider gave an HTML page, not a PDF")
    metadata = {k: paper[k] for k in ("doi", "title", "year", "authors", "venue") if paper.get(k)}
    return dict(url=url, alias=item["alias"], metadata=metadata)
