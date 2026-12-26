"""Is this lead in IT / tech? Only used when the setting targeting.it_only is on (off by default).
Keyword based, so it explains itself: every verdict comes with the words that decided it.
The two company lists are short examples; add the companies you care about."""
from __future__ import annotations

import re

# Employers that are clearly not the IT field, even when the profile mentions tech.
NOT_IT_COMPANIES = [
    "lidl", "tesco", "ikea", "bosch", "volkswagen", "nestle", "nestlé", "unilever", "coca-cola", "pfizer", "mcdonald",
]
# Whole industries that aren't IT; a strong tech signal on the profile still wins.
NOT_IT_WORDS = [
    "retail", "supermarket", "grocery", "fmcg", "consumer goods", "pharma", "pharmaceutical", "biotech",
    "bioscience", "life science", "medicine", "hospital", "clinic", "real estate", "properties", "construction",
    "architecture", "civil engineering", "electrical", "energy", "solar", "oil & gas", "automotive", "car dealer",
    "manufacturing", "factory", "production plant", "logistics", "warehouse", "freight", "food", "restaurant",
    "hotel", "hospitality", "tourism", "wellness", "fitness", "fashion", "apparel", "clothing", "beauty",
    "cosmetics", "insurance", "banking", "accounting", "audit", "tax advis", "law firm", "legal", "notary",
    "community operations", "blue collar", "forex", "casino", "betting",
]
# Signals of the IT field. "IT" and "AI" only count in capitals.
TECH_WORDS = [
    "software", "saas", "paas", "cloud", "devops", "developer", "developers", "programmer", "data platform",
    "data analytics", "data engineering", "machine learning", "artificial intelligence", "ai-powered",
    "ai-driven", "ai platform", "llm", "cyber", "cybersecurity", "infosec", "information security",
    "endpoint security", "it services", "it consulting", "it solutions", "it hardware", "information technology",
    "ict", "tech recruit", "technical recruit", "tech hiring", "tech talent", "technical talent", "deep tech",
    "fintech", "insurtech", "proptech", "edtech", "martech", "adtech", "hrtech", "hr tech", "healthtech",
    "legaltech", "regtech", "traveltech", "travel-tech", "tech startup", "tech company", "b2b tech",
    "plm", "erp", "crm software", "api", "platform for", "app for", "mobile app", "web app", "gpu",
    "blockchain", "web3", "quantum", "cryptography", "telco", "telecom", "network infrastructure",
    "solution architect", "solutions architect", "it sales", "tech sales", "saas sales", "software sales",
    "digital product", "product-led", "plg", "arr", "e-commerce platform", "ecommerce platform",
]
# Companies known to be in IT.
IT_COMPANIES = [
    "microsoft", "google", "amazon web services", "aws", "salesforce", "oracle", "sap", "ibm", "dell", "cisco",
    "spotify", "stripe", "jetbrains", "red hat",
]

_EDU_LINE = re.compile(r"universit|univerzit|college|institut|škola|skola|school|academy|akadémia|fakult|faculty", re.I)
_DOMAIN = re.compile(r"\b\w[\w-]*\.(io|ai|dev|app|tech|cloud|so)\b", re.I)
_CAPS = re.compile(r"\b(IT|AI|ICT|SaaS|B2B SaaS)\b")


def _words_re(words: list[str]) -> re.Pattern:
    return re.compile(r"(?<![\w])(" + "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True)) + r")(?![\w])",
                      re.I)


_NOT_IT_CO, _NOT_IT_W, _TECH_W, _IT_CO = map(_words_re, (NOT_IT_COMPANIES, NOT_IT_WORDS, TECH_WORDS, IT_COMPANIES))


def _clean(text: str) -> str:
    """Drops school lines ("Example University of Technology" says nothing about the job)."""
    return "\n".join(line for line in (text or "").splitlines() if not _EDU_LINE.search(line))


def _top(profile_text: str) -> str:
    """The profile header only (current job and company), not About: About mentions past
    employers and words like "legally" that say nothing about where they work now."""
    t = profile_text or ""
    m = re.search(r"\n\s*About\s*\n", t)
    return t[:m.start()] if m else t[:1200]


def classify(headline: str = "", profile_text: str = "", job_title: str = "", job_company: str = "") -> tuple[str, str]:
    """("it" | "not_it" | "unknown", reason). The current job decides first; tech words
    anywhere on the profile count as a sign of IT."""
    now = _clean("\n".join([headline or "", job_title or "", job_company or "", _top(profile_text)]))
    everything = _clean("\n".join([now, profile_text or ""]))
    if m := _NOT_IT_CO.search(now):
        return "not_it", f"works at {m.group(1)}"
    hits = [m.group(1) for m in _TECH_W.finditer(everything)] + [m.group(1) for m in _IT_CO.finditer(everything)] \
        + [m.group(0) for m in _DOMAIN.finditer(everything)] + [m.group(1) for m in _CAPS.finditer(everything)]
    if hits:
        return "it", "tech: " + ", ".join(dict.fromkeys(h.lower() for h in hits[:4]))
    if m := _NOT_IT_W.search(now):
        return "not_it", f"industry: {m.group(1).lower()}"
    return "unknown", "no sign of IT/tech on the profile"


_SECTORS = [  # (signal, how it reads in a message)
    (re.compile(r"cyber|infosec|information security|endpoint security", re.I), "cybersecurity"),
    (re.compile(r"fintech|payments?\b|banking software", re.I), "fintech"),
    (re.compile(r"\bAI\b|artificial intelligence|machine learning|llm|\.ai\b|ai-powered|ai-driven", re.I), "AI"),
    (re.compile(r"\bsaas\b|\bplg\b|\barr\b|product-led", re.I), "SaaS"),
    (re.compile(r"\bcloud\b|devops", re.I), "cloud"),
    (re.compile(r"\bdata\b", re.I), "data"),
    (re.compile(r"telco|telecom", re.I), "telco"),
    (re.compile(r"software|developer|\bapp\b|platform", re.I), "software"),
]


def sector(headline: str = "", profile_text: str = "", job_title: str = "") -> str:
    """The most specific tech area the profile mentions, else "tech"."""
    text = _clean("\n".join([headline or "", job_title or "", profile_text or ""]))
    for rx, label in _SECTORS:
        if rx.search(text):
            return label
    return "tech"
