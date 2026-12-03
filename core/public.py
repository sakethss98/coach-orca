"""The address phones reach (config/public.yaml): the Mac's Cloudflare quick tunnel today, the AWS host later.
Read on every use, so a new tunnel URL is a one-line edit with no restart."""
import yaml

from core.config import ROOT

INGEST_PATH = "/ingest/apple"


def settings() -> dict:
    return yaml.safe_load((ROOT / "config" / "public.yaml").read_text()) or {}


def base_url() -> str | None:
    return (settings().get("base_url") or "").strip().rstrip("/") or None


def ingest_url() -> str | None:
    base = base_url()
    return base + INGEST_PATH if base else None


def guide_url() -> str | None:
    """The tester guide's link, only where the address serves it (not through the Mac's ingest-only tunnel)."""
    from connectors.apple import settings as apple_settings
    base = base_url()
    return base + apple_settings()["guide_path"] if base and settings().get("serves") == "all" else None


def ingest_only_port() -> int:
    return int(settings().get("ingest_only_port") or 8081)
