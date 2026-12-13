"""W4 fake DOI provider for the spawned queue worker (python -I).

Installed by run_e2e.sh as sitecustomize.py in a private provider venv.
Patches acquisition.resolve to return a fixture.invalid URL and
__main__._download to copy the synthetic PDF named by
W4_FAKE_PROVIDER_PDF (written uniquely per test before the Save click).
No network. Accepts any DOI under 10.5555/w4save<...> so each viewport
can use a unique DOI and the paper count grows per viewport.
"""
import os
import re
import sys

_pdf = os.environ.get("W4_FAKE_PROVIDER_PDF", "")
if _pdf:
    from josc.library import acquisition

    def _resolve(item):
        import shutil

        identifier = item["identifier"]
        assert identifier.startswith("10.5555/w4save"), identifier

        def download(url, path):
            assert url == "https://fixture.invalid/test.pdf"
            shutil.copyfile(_pdf, path)

        sys.modules["__main__"]._download = download
        # Unique title per identifier (the alphanumerics after the DOI
        # prefix). Ingest suppresses a paper whose provided title_norm
        # matches an existing one (status review, no chunks), so a shared
        # title would make every later Save in the same root unsearchable.
        suffix = re.sub(r"[^0-9A-Za-z]", "", identifier.partition("w4save")[2])
        return dict(
            url="https://fixture.invalid/test.pdf",
            alias=item["alias"],
            metadata=dict(doi=identifier,
                          title=f"Save library fixture {suffix}"),
        )

    acquisition.resolve = _resolve
