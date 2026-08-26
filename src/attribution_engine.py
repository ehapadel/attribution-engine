"""
Strict Hierarchical Attribution Engine
======================================

Reverse attribution for teams whose click-to-deal tracking is broken.

Instead of following a visitor forward (click -> visit -> form -> deal), this
engine starts from the deals that actually closed and searches for each of them
inside every acquisition source. The link is identity, not tagging, so it needs
no integration between ad platforms and internal systems.

Every match carries an explicit confidence score, and the engine stops at the
first layer that succeeds so certainty is never blended with likelihood.

Matching layers, tested in order:

    1. phone          confidence 100   exact, last 9 digits
    2. email          confidence 100   exact, normalised
    3. company_domain confidence  95   public mailbox domains excluded
    4. company_name   confidence  85   >= N shared meaningful tokens

Author: Ehap Adel  ·  https://www.ehaplil.com
License: MIT
"""

from __future__ import annotations

import argparse
import logging
import re
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

import pandas as pd
import yaml

LOG = logging.getLogger("attribution")

DIGITS = re.compile(r"\D+")


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #
@dataclass
class SourceConfig:
    """One acquisition source (an ad platform export, a mailing database, ...)."""

    name: str
    path: str
    kind: str = "csv"                # csv | excel | parquet | gsheet
    sheet: str | None = None         # gsheet tab or excel sheet name
    phone_col: str | None = None
    email_col: str | None = None
    name_col: str | None = None


@dataclass
class EngineConfig:
    targets_path: str                # the closed deals (source of truth)
    targets_kind: str = "excel"
    targets_header_probe: str | None = None   # text used to find the header row
    target_phone_col: str = "phone"
    target_email_col: str = "email"
    target_name_col: str = "company_name"
    output_path: str = "output/attribution.xlsx"
    phone_tail: int = 9
    name_min_tokens: int = 3
    name_min_token_len: int = 3
    public_domains: set[str] = field(default_factory=set)
    stopwords: set[str] = field(default_factory=set)
    sources: list[SourceConfig] = field(default_factory=list)

    @classmethod
    def load(cls, path: str | Path) -> "EngineConfig":
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        sources = [SourceConfig(**s) for s in raw.pop("sources", [])]
        raw["public_domains"] = set(raw.get("public_domains") or [])
        raw["stopwords"] = set(raw.get("stopwords") or [])
        return cls(sources=sources, **raw)


# --------------------------------------------------------------------------- #
# Normalisation
# --------------------------------------------------------------------------- #
class Normalizer:
    """Turns messy CRM/ad-platform fields into comparable identity keys."""

    def __init__(self, cfg: EngineConfig) -> None:
        self.cfg = cfg

    def phone(self, value) -> str | None:
        """Keep the last N digits: survives country codes, spaces and (0) prefixes."""
        if pd.isna(value):
            return None
        digits = DIGITS.sub("", str(value))
        tail = self.cfg.phone_tail
        return digits[-tail:] if len(digits) >= tail else None

    def email(self, value) -> str | None:
        if pd.isna(value):
            return None
        cleaned = str(value).strip().lower()
        return cleaned or None

    def domain(self, email: str | None) -> str | None:
        """Corporate domain only. Public mailboxes would link unrelated companies."""
        if not email or "@" not in email:
            return None
        domain = email.rsplit("@", 1)[1]
        if not domain or domain in self.cfg.public_domains:
            return None
        return domain

    def name_tokens(self, value) -> frozenset[str]:
        """
        Drop legal-form and generic trade words before comparing.
        Without this step almost every company name matches almost every other.
        """
        if pd.isna(value):
            return frozenset()
        words = re.split(r"[\s\-_/\\,،.]+", str(value).strip().lower())
        min_len = self.cfg.name_min_token_len
        return frozenset(
            w for w in words if w and len(w) > min_len and w not in self.cfg.stopwords
        )


# --------------------------------------------------------------------------- #
# One source, indexed for O(1) lookups
# --------------------------------------------------------------------------- #
class SourceIndex:
    """
    Builds the lookup structures once per source.

    The name index is inverted (token -> row ids) so a name test costs
    "number of tokens in the target" instead of "number of rows in the source".
    That is what turned a multi-hour run into a few minutes.
    """

    def __init__(self, name: str) -> None:
        self.name = name
        self.phones: set[str] = set()
        self.emails: set[str] = set()
        self.domains: set[str] = set()
        self.token_index: dict[str, set[int]] = defaultdict(set)
        self.row_token_count: dict[int, int] = {}

    @classmethod
    def build(cls, name: str, frame: pd.DataFrame, norm: Normalizer,
              phone_col: str | None, email_col: str | None,
              name_col: str | None) -> "SourceIndex":
        index = cls(name)

        if phone_col and phone_col in frame:
            index.phones = {p for p in frame[phone_col].map(norm.phone).dropna() if p}

        if email_col and email_col in frame:
            emails = frame[email_col].map(norm.email).dropna()
            index.emails = set(emails)
            index.domains = {d for d in emails.map(norm.domain) if d}

        if name_col and name_col in frame:
            for row_id, tokens in enumerate(frame[name_col].map(norm.name_tokens)):
                if not tokens:
                    continue
                index.row_token_count[row_id] = len(tokens)
                for token in tokens:
                    index.token_index[token].add(row_id)

        return index

    # -- layer tests ------------------------------------------------------- #
    def has_phone(self, phone: str | None) -> bool:
        return bool(phone) and phone in self.phones

    def has_email(self, email: str | None) -> bool:
        return bool(email) and email in self.emails

    def has_domain(self, domain: str | None) -> bool:
        return bool(domain) and domain in self.domains

    def has_name(self, tokens: Iterable[str], min_shared: int) -> bool:
        """A candidate needs at least `min_shared` meaningful tokens in common."""
        tokens = list(tokens)
        if len(tokens) < min_shared:
            return False
        hits: dict[int, int] = defaultdict(int)
        for token in tokens:
            for row_id in self.token_index.get(token, ()):
                hits[row_id] += 1
                if hits[row_id] >= min_shared:
                    return True
        return False


# --------------------------------------------------------------------------- #
# The engine
# --------------------------------------------------------------------------- #
LAYERS = (
    ("phone", 100),
    ("email", 100),
    ("company_domain", 95),
    ("company_name", 85),
)


class AttributionEngine:
    def __init__(self, cfg: EngineConfig) -> None:
        self.cfg = cfg
        self.norm = Normalizer(cfg)
        self.indexes: list[SourceIndex] = []

    # -- io ---------------------------------------------------------------- #
    @staticmethod
    def _read(path: str, kind: str, sheet: str | None = None) -> pd.DataFrame:
        if kind == "parquet":
            return pd.read_parquet(path)
        if kind == "excel":
            return pd.read_excel(path, sheet_name=sheet or 0)
        if kind == "gsheet":
            # `path` is the spreadsheet id; the tab must be publicly readable
            url = (f"https://docs.google.com/spreadsheets/d/{path}"
                   f"/gviz/tq?tqx=out:csv&sheet={sheet}")
            return pd.read_csv(url)
        return pd.read_csv(path)

    def _read_targets(self) -> pd.DataFrame:
        """Exported BI reports often carry title rows above the real header."""
        cfg = self.cfg
        if cfg.targets_kind == "excel" and cfg.targets_header_probe:
            raw = pd.read_excel(cfg.targets_path, header=None)
            header_row = next(
                (i for i in range(min(15, len(raw)))
                 if raw.iloc[i].astype(str).str.contains(cfg.targets_header_probe).any()),
                None,
            )
            if header_row is None:
                raise ValueError(
                    f"header probe {cfg.targets_header_probe!r} not found in "
                    f"{cfg.targets_path}"
                )
            frame = raw.iloc[header_row + 1:].copy()
            frame.columns = raw.iloc[header_row]
            return frame.reset_index(drop=True)
        return self._read(cfg.targets_path, cfg.targets_kind)

    # -- pipeline ---------------------------------------------------------- #
    def build_indexes(self) -> None:
        for src in self.cfg.sources:
            try:
                frame = self._read(src.path, src.kind, src.sheet)
                frame.columns = [str(c).strip() for c in frame.columns]
                self.indexes.append(
                    SourceIndex.build(src.name, frame, self.norm,
                                      src.phone_col, src.email_col, src.name_col)
                )
                LOG.info("indexed %-12s %8d rows", src.name, len(frame))
            except Exception as exc:                      # noqa: BLE001
                LOG.warning("skipped %-12s -> %s", src.name, exc)

    def run(self) -> pd.DataFrame:
        cfg = self.cfg
        targets = self._read_targets()
        targets.columns = [str(c).strip() for c in targets.columns]
        LOG.info("targets (closed deals): %d rows", len(targets))

        phones = targets[cfg.target_phone_col].map(self.norm.phone)
        emails = targets[cfg.target_email_col].map(self.norm.email)
        domains = emails.map(self.norm.domain)
        tokens = targets[cfg.target_name_col].map(self.norm.name_tokens)

        detailed, clean, confidence = [], [], []

        for phone, email, domain, name_tokens in zip(phones, emails, domains, tokens):
            hits_detailed, hits_clean, best = [], [], 0

            for index in self.indexes:
                layer = None
                if index.has_phone(phone):
                    layer, score = "phone", 100
                elif index.has_email(email):
                    layer, score = "email", 100
                elif index.has_domain(domain):
                    layer, score = "company_domain", 95
                elif index.has_name(name_tokens, cfg.name_min_tokens):
                    layer, score = "company_name", 85

                if layer:
                    hits_detailed.append(f"{index.name}:{layer}")
                    hits_clean.append(index.name)
                    best = max(best, score)

            detailed.append(",".join(hits_detailed) or "unattributed")
            clean.append(",".join(hits_clean) or "unattributed")
            confidence.append(best)

        targets["sources_detailed"] = detailed
        targets["sources"] = clean
        targets["confidence"] = confidence
        targets["touch_type"] = [
            "unattributed" if s == "unattributed"
            else "single_touch" if "," not in s
            else "multi_touch"
            for s in clean
        ]
        return targets

    def save(self, frame: pd.DataFrame) -> Path:
        out = Path(self.cfg.output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        if out.suffix == ".csv":
            frame.to_csv(out, index=False, encoding="utf-8-sig")
        else:
            frame.to_excel(out, index=False)
        return out


# --------------------------------------------------------------------------- #
def summarise(frame: pd.DataFrame) -> str:
    total = len(frame)
    counts = frame["touch_type"].value_counts()
    lines = [f"deals: {total}"]
    for key in ("multi_touch", "single_touch", "unattributed"):
        n = int(counts.get(key, 0))
        lines.append(f"{key:>14}: {n:>6}  ({n / total:.1%})" if total else key)
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Strict hierarchical attribution engine")
    parser.add_argument("-c", "--config", default="config/config.yaml")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s  %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
    )

    started = time.perf_counter()
    cfg = EngineConfig.load(args.config)
    engine = AttributionEngine(cfg)
    engine.build_indexes()
    result = engine.run()
    path = engine.save(result)

    LOG.info("written -> %s", path)
    LOG.info("\n%s", summarise(result))
    LOG.info("elapsed: %.2fs", time.perf_counter() - started)
    return 0


if __name__ == "__main__":
    sys.exit(main())
