"""What a reply means for you: the outcomes shown in the Leads table, and a first guess from
the wording (English, Slovak, Czech). The guess looks for sales replies (price, demo, "not
interested"); change the word lists below if you reach out for another reason."""
import re
import unicodedata

# key -> label, in the order shown in the dashboard
OUTCOMES = {
    "potential": "Potential",   # a next step: call, demo, price, "send me more"
    "later": "Not now",         # interested or friendly, but not at the moment
    "rejected": "Rejected",     # a plain no
    "other": "Other reply",     # thanks, thumbs up, small talk
}

_REJECTED = (r"not interested|no need|(?:do not|don.?t) need|no,? thanks|no budget|unfortunately|unsubscribe|stop messaging|"
             r"bohuzial|bohuzel|nepotrebuj|nem(?:am|ame) (?:zaujem|zajem)|nezaujima|nezajima|"
             r"nie,? (?:dakujem|vdaka)|ne,? (?:dekuji|diky)|neposielajte|neposilejte")
_LATER = (r"let you know|keep you in mind|get back to you|once this changes|in the future|not (?:now|right now)|later|"
          r"next (?:month|quarter|year)|after the holidays|busy|"
          r"ozvem|ozvu|ozvite sa|ozvete se|teraz nie|ted ne|momentalne ni?e|neskor|pozdeji|do buducna|"
          r"v pripade,? (?:ked|ze)|dam (?:ti|vam) vediet|po (?:sviatkoch|svatcich|novom roku|novem roce)")
_POTENTIAL = (r"\bcall\b|demo|meeting|pric(?:e|es|ing)\b|how much|more info|tell me more|interested|try it|send (?:me|us|it|over)|"
              r"\bhovor|zavola|stretn|schuzk|ukazk|kolko stoj|kolik stoj|\bcen[au]\b|cennik|cenik|zaujima ma|zajima me|"
              r"posl(?:i|ite|ete) mi|vi[ac]c info|ako to funguje|jak to funguje|vyskusam|vyzkousim")


def _plain(text: str) -> str:
    t = unicodedata.normalize("NFD", text or "")
    return re.sub(r"\s+", " ", "".join(c for c in t if unicodedata.category(c) != "Mn")).lower().strip()


def guess(text: str) -> str:
    """Outcome key for a reply, or '' when the wording doesn't say. A 'no' with a promise to
    write later counts as 'later'; a 'no' beats words like 'call' in the same message."""
    t = _plain(text)
    if not t:
        return ""
    if re.search(_REJECTED, t):
        return "later" if re.search(_LATER, t) else "rejected"
    if re.search(_POTENTIAL, t):
        return "potential"
    if re.search(_LATER, t):
        return "later"
    return ""
