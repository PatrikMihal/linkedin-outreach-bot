"""Message templates: {first_name}-style variables plus {Hi|Hey|Hello} spintax."""
import random
import re

VARIABLES = ["first_name", "last_name", "name", "company", "at_company", "sk_at_company", "headline", "location", "job_title", "job_url", "sector", "sk_sector"]

_SPIN = re.compile(r"\{([^{}]*\|[^{}]*)\}")
_VAR = re.compile(r"\{(\w+)\}")
_SLUG = re.compile(r"linkedin\.com/in/([^/?#\s]+)", re.I)


def profile_slug(url: str) -> str | None:
    m = _SLUG.search(url or "")
    return m.group(1).strip().lower() if m else None


def normalize_profile_url(url: str) -> str | None:
    slug = profile_slug(url)
    return f"https://www.linkedin.com/in/{slug}/" if slug else None


_ROLE_WORDS = re.compile(
    r"\b(recruit\w*|talent|acquisition|partner|specialist|hr|people|manager|lead|head|senior|junior|"
    r"advisor|consultant|business|professional|executive|expert|sourcer|hiring|employer|branding|emea|europe|"
    r"global|it|tech|team|operations|region|cee|international)\b", re.I)


def company_from_headline(headline: str) -> str:
    """Best-effort current employer from a headline such as 'Talent Partner @ Globex',
    'Sales Lead at Initech' or 'Marketing Manager - Umbrella Software'. Returns ''
    when unsure, so templates can leave the company out instead of guessing."""
    h = re.sub(r"[^\w\s@&|.,()'+/-]+", " | ", headline or "")   # emoji end a company name
    h = re.sub(r"\s+", " ", h).strip()
    m = (re.search(r"(?:\bat\b|@)\s*([^|,()/]+)", h, re.I)
         or re.search(r"\s[-–]\s([^|,()/]+)$", h))
    if not m:
        return ""
    c = m.group(1)
    c = re.split(r"\s(?:specializing|specialised|specialized|for|in|and|where|helping|connecting|"
                 r"focus\w*|hiring|building|we|is|v|ve|pro|práce|prace)\b|\.\s|\s[-–]\s", c, flags=re.I)[0]
    c = c.strip(" -&+")
    words = c.split()
    if not words or len(words) > 5 or len(c) < 2:
        return ""
    if all(_ROLE_WORDS.fullmatch(w) for w in words):           # "@ Company", "at Talent Partner"
        return ""
    if c.lower() in {"company", "the company", "a company", "startup", "a startup"}:
        return ""
    if re.search(r"\bstealth\b", c, re.I):                      # "Stealth AI Startup" is not a name
        return ""
    return c


_SCHOOL = re.compile(r"univerzit|universit|školy|skola|school|college|academy|akademi|fakult|faculty|\bSTU\b|\bVUT\b|"
                     r"ČVUT|CVUT|gymn|institut|polytechn|hochschule", re.I)
_LEGAL = r"(s\.?\s?r\.?\s?o\.?|a\.?\s?s\.?|spol\.?|inc\.?|ltd\.?|limited|gmbh|ag|se|llc|s\.?a\.?|b\.?v\.?|plc|oy|ab|as|corp\.?|co\.?|group|holding)"
_REGION = r"(slovakia|slovensko|slovenska republika|czech republic|czechia|cz|sk|cee|europe|emea|international|global|hq)"


def _top_card_company(profile_text: str) -> str:
    """The current employer LinkedIn shows under "Contact info" on the profile header
    (schools in that spot are skipped)."""
    lines = [x.strip() for x in (profile_text or "").split("\n") if x.strip()]
    if "Contact info" not in lines:
        return ""
    i = lines.index("Contact info")
    for x in lines[i + 1:i + 3]:
        x = re.sub(r"\s*\+\s*\d+\s+more$", "", x)
        if re.search(r"connections?$|followers$|mutual|^Message$|^Connect$|^Follow$|^Save in|^\d+\+?$", x):
            return ""
        if not _SCHOOL.search(x):
            return x
    return ""


def company_key(name: str) -> str:
    """'Initech Slovakia', 'INITECH s.r.o.' -> 'initech': for telling whether two leads work at the same company."""
    import unicodedata
    c = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    c = re.sub(r"[^\w\s&.]", " ", c)
    for _ in range(3):
        c = re.sub(rf"\s+{_LEGAL}\s*$", "", c.strip())
        c = re.sub(rf"\s+{_REGION}\s*$", "", c.strip())
    c = re.sub(r"\.(com|io|ai|sk|cz|eu|co)$", "", c.strip())
    c = re.sub(r"\s+", " ", c).strip(" .&")
    if len(c) < 2 or re.search(r"\bstealth\b|self.?employed|freelanc", c):
        return ""
    return c


def lead_company(lead: dict) -> str:
    """Best guess of the lead's company as a comparable key ('' when unknown): the job posting,
    then the profile header, then the headline."""
    for c in (lead.get("job_company"), _top_card_company(lead.get("profile_text", "")),
              company_from_headline(lead.get("headline", ""))):
        k = company_key(c or "")
        if k:
            return k
    return ""


def mutual_count(profile_text: str) -> int | None:
    """Mutual connections from the profile header: 'Jane, John and 37 other mutual connections' -> 39.
    None when the header doesn't say (not visited yet, or LinkedIn changed the wording)."""
    t = profile_text or ""
    m = re.search(r"and (\d+) other mutual connections?", t, re.I)
    if m:
        return int(m.group(1)) + 2
    if re.search(r"\band\b[^\n]{1,60}\bare mutual connections\b", t, re.I):
        return 2
    if re.search(r"is a mutual connection", t, re.I):
        return 1
    if re.search(r"\b\d+\+? connections\b|\bfollowers\b", t, re.I):
        return 0
    return None


def lead_vars(lead: dict) -> dict:
    name = (lead.get("name") or "").strip()
    # Drop credentials such as "Jane Doe, PhD" or "John Smith (He/Him)".
    clean = re.split(r"[,(|]", name)[0]
    clean = re.sub(r"[^\w\s.'-]", "", clean).strip()  # "✨Jane Doe" -> "Jane Doe"
    parts = clean.split()
    headline = lead.get("headline") or ""
    company = (lead.get("job_company") or "").strip() or company_from_headline(headline)
    return {
        "first_name": parts[0] if parts else "there",
        "last_name": parts[-1] if len(parts) > 1 else "",
        "name": clean or "there",
        "company": company or "your company",
        "at_company": f" at {company}" if company else "",
        "sk_at_company": f" v spoločnosti {company}" if company else "",
        "headline": headline,
        "location": lead.get("location") or "",
        "job_title": tidy_job_title(lead.get("job_title") or "") or "open",
        "job_url": lead.get("job_url") or "",
        **_sector_vars(lead),
    }


# How the area reads in a Slovak sentence after "sales": "sales v SaaS", "sales vo fintechu".
_SK_SECTOR = {"cybersecurity": "v kyberbezpečnosti", "fintech": "vo fintechu", "AI": "v AI", "SaaS": "v SaaS",
              "cloud": "v cloude", "data": "v dátach", "telco": "v telekomunikáciách", "software": "v softvéri",
              "tech": "v IT"}


def _sector_vars(lead: dict) -> dict:
    from .targeting import sector
    label = sector(lead.get("headline") or "", lead.get("profile_text") or "", lead.get("job_title") or "")
    return {"sector": label, "sk_sector": _SK_SECTOR.get(label, "v IT")}


def tidy_job_title(title: str) -> str:
    """"BUSINESS DEVELOPMENT MANAGER" -> "Business Development Manager"; drop tails such as
    " - Bratislava (m/f/d)" so the title reads naturally inside a sentence."""
    t = re.split(r"\s+[-–|(]\s*|\s*\((?:m|f|w|d)[/,]", title.strip())[0].strip()
    if t.isupper():
        t = " ".join(w if len(w) <= 3 and w in {"SDR", "BDR", "AE", "GTM", "B2B", "SAAS", "IT"} else w.capitalize()
                     for w in t.split())
    return t[:60]


_LANG_HEADER = re.compile(r"^[ \t]*===[ \t]*([a-z]{2})[ \t]*===[ \t]*$", re.M)
_SK_CZ_LETTERS = set("áäčďéěíĺľňóôŕřšťúůýž")
_SK_CZ_ENDINGS = re.compile(r"(ová|ova|ská|ský|cká|cký|ák|ík|ek|ec|ič|čík|ka|ko)$", re.I)
_SK_CZ_FIRST = set("""adam adriana alena alexandra andrea anna barbora branislav dana daniel daniela dávid david denisa
dominik dominika dušan eva filip gabriela hana igor ivan ivana jakub jan ján jana jaroslav jiří jitka jozef juraj kamil
karin karina katarína kateřina klára kristína kristýna ladislav lenka lucia lucie lukáš marek marián marta martin martina
matej matúš michal michaela milan miroslav monika natália nikola ondřej pavel pavol peter petr petra radka radek richard
roman samuel silvia silvie simona stanislav šimon tomáš tereza terézia veronika viktória vladimír vojtěch zdeněk zuzana
žofia""".split())


def _fold(word: str) -> str:
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFKD", word) if not unicodedata.combining(c))


_SK_CZ_FIRST_FOLDED = {_fold(n) for n in _SK_CZ_FIRST}


# Countries and cities that mean "lives in Slovakia or Czechia" (accents folded).
# "Slovenia" deliberately does not match.
_SK_CZ_PLACE = re.compile(
    r"\b(slovakia|slovensko|slovenska republika|slovak republic|czechia|czech republic|cesko|ceska republika"
    r"|bratislava|kosice|zilina|nitra|trnava|banska bystrica|presov|trencin|poprad|martin, zilina"
    r"|prague|praha|brno|ostrava|plzen|pilsen|olomouc|zlin|liberec|hradec kralove|ceske budejovice|pardubice)\b")


def location_language(location: str) -> str:
    """From the profile's location: "sk" in Slovakia or Czechia, "en" anywhere else, "" when unknown."""
    loc = _fold((location or "").lower()).strip()
    if not loc:
        return ""
    return "sk" if _SK_CZ_PLACE.search(loc) else "en"


def lead_language(lead: dict) -> str:
    """"sk" for people whose profile says they live in Slovakia or Czechia; when the
    location is unknown, a guess from the name (Slovak/Czech letters, endings, first names)."""
    by_place = location_language(lead.get("location") or "")
    if by_place:
        return by_place
    parts = re.sub(r"[^\w\s-]", " ", re.split(r"[,(|]", lead.get("name") or "")[0]).lower().split()
    if not parts:
        return "en"
    if _SK_CZ_LETTERS & set("".join(parts)) or _fold(parts[0]) in _SK_CZ_FIRST_FOLDED:
        return "sk"
    return "sk" if len(parts) > 1 and _SK_CZ_ENDINGS.search(parts[-1]) else "en"


def sent_language(template: str, lang: str) -> str:
    """The language a lead actually receives: theirs if the template has that section, else English."""
    return lang if any(m.group(1) == lang for m in _LANG_HEADER.finditer(template or "")) else "en"


def has_language_sections(template: str) -> bool:
    return bool(_LANG_HEADER.search(template or ""))


# Short Slovak/Czech words that English messages don't contain.
_SK_CZ_WORDS = re.compile(
    r"(?<!\w)(ahoj|čau|som|sa|si|ako|alebo|aby|že|ale|aj|už|pre|vďaka|ďakujem|dakujem|prácu|práci|hľadám|hladam"
    r"|hledám|jsem|děkuji|rád|rada|mám|máš|tvoj|váš|vás|dobrý|deň|pozíciu|pozici|tím|tímu)(?!\w)", re.I)


def text_language(text: str) -> str:
    """"sk" when a written message is in Slovak or Czech, else "en". Used for texts with no
    language sections (hand-written notes), where the section can't tell."""
    return "sk" if len(set(w.lower() for w in _SK_CZ_WORDS.findall(text or ""))) >= 2 else "en"


def thread_language(template: str, lang: str, text: str) -> str:
    """The language a message really went out in: the section picked from the template,
    or for a plain text, the language it's written in."""
    return sent_language(template, lang) if has_language_sections(template) else text_language(text)


def pick_language(template: str, lang: str) -> str:
    """Templates may hold "=== en ===" / "=== sk ===" sections; pick the lead's language,
    falling back to English, then to the first section."""
    heads = list(_LANG_HEADER.finditer(template or ""))
    if not heads:
        return template
    sections = {m.group(1): template[m.end():(heads[i + 1].start() if i + 1 < len(heads) else len(template))].strip()
                for i, m in enumerate(heads)}
    return sections.get(lang) or sections.get("en") or next(iter(sections.values()))


_VARIANT_SPLIT = re.compile(r"\n[ \t]*---[ \t]*\n")


def variants(template: str) -> list[str]:
    """A template can hold several versions separated by a line with just ---."""
    return [v.strip() for v in _VARIANT_SPLIT.split(template or "") if v.strip()] or [template or ""]


def pick_variant(template: str, lead_id: int) -> str:
    """A/B testing: each lead always gets the same version, and consecutive leads
    alternate, so every version reaches a comparable share of people."""
    vs = variants(template)
    return vs[(lead_id or 0) % len(vs)]


def render(template: str, lead: dict, rng: random.Random | None = None) -> str:
    rng = rng or random
    text = template
    while True:  # innermost spintax first, so nesting works
        new = _SPIN.sub(lambda m: rng.choice(m.group(1).split("|")), text)
        if new == text:
            break
        text = new
    values = lead_vars(lead)
    text = _VAR.sub(lambda m: values.get(m.group(1), m.group(0)), text)
    return re.sub(r"[ \t]+", " ", text).strip()


def fit_length(text: str, max_chars: int) -> str:
    """Trim to max_chars, preferring a sentence boundary."""
    text = text.strip()
    if len(text) <= max_chars:
        return text
    cut = text[:max_chars]
    for sep in (". ", "! ", "? ", "\n"):
        i = cut.rfind(sep)
        if i > max_chars * 0.6:
            return cut[: i + 1].strip()
    i = cut.rfind(" ")
    return cut[: i if i > 0 else max_chars].rstrip(" ,;:-")


def _name_words(name: str) -> list[str]:
    import unicodedata
    clean = re.split(r"[,|]", name or "")[0]
    clean = re.sub(r"\([^)]*\)", " ", clean)                 # "Ewa (Malá) Żółwińska"
    clean = unicodedata.normalize("NFC", clean)
    return [w for w in re.sub(r"[^\w\s'-]", " ", clean).lower().split() if w]


def same_name(a: str, b: str) -> bool:
    """Same first and last word, ignoring emoji, maiden names and credentials."""
    x, y = _name_words(a), _name_words(b)
    return bool(x) and bool(y) and x[0] == y[0] and (len(x) < 2 or len(y) < 2 or x[-1] == y[-1])
