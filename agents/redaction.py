"""
Private data redaction: secrets and personal data in a prompt are replaced with placeholders ([EMAIL_1],
[API_KEY_1], ...) before any of it leaves this machine, and put back in what comes back. Local, no LLM call.

What's found (findPrivate):
- Secrets, by regex (SECRET_PATTERNS): private key blocks, Anthropic / OpenAI / AWS / GitHub / Slack / Stripe / Google
  keys, JWTs, bearer tokens, the password in a connection string, and a value assigned to password / api_key /
  secret / token that looks like a credential.
- Personal data: REDACT_ENTITIES, by default emails (by regex) and, by Microsoft Presidio (presidio-analyzer, on the
  en_core_web_sm model the Auditor already uses), phone numbers, card numbers, IBANs, IP addresses and US SSNs.
  Names (PERSON) are opt-in: on the eval set, the small model tagged "Format", "Convert", "Django" and "Java" as
  people, and masking a verb changes the request. Without Presidio (or its model), emails are still found.

Where it applies:
- runPipeline opens a session over the prompt and the person's answers (session()). Every Claude request inside it
  goes through llm_calls.createMessage, which sends maskRequest(request) and restores the reply (unmaskResponse),
  so the Optimizer's edits and the Validator's verdict come back with the real values and every local step (edits,
  lock check, savings) works on the real text.
- Claude token counts (tokens.countTokensWithSource) send the masked text to count_tokens and adjust for the
  placeholders locally.
- The lock check (locks.findBrokenLocks) refuses a rewrite that drops or changes a private value, or leaves a
  placeholder in, so a value can't be lost on the way through the model.

On by default; REDACT_PRIVATE_DATA=false turns it off. The same value always gets the same placeholder within a run,
so the Validator sees the same [EMAIL_1] in both prompts and the Optimizer's cached conversation is sent the same
way on every turn.
"""
import contextlib
import copy
import logging
import os
import re
import threading
from collections.abc import Iterable
from contextvars import ContextVar
from dataclasses import dataclass
from functools import lru_cache

logger = logging.getLogger(__name__)

#Presidio entities found by default, and the placeholder label each one gets. REDACT_ENTITIES (comma-separated
#Presidio names) replaces the default list, e.g. to add PERSON
DEFAULT_ENTITIES = ("EMAIL_ADDRESS", "PHONE_NUMBER", "CREDIT_CARD", "IBAN_CODE", "IP_ADDRESS", "US_SSN")
ENTITY_LABELS = {"EMAIL_ADDRESS": "EMAIL", "PHONE_NUMBER": "PHONE", "CREDIT_CARD": "CARD", "IBAN_CODE": "IBAN",
                 "IP_ADDRESS": "IP", "US_SSN": "SSN", "PERSON": "NAME", "LOCATION": "LOCATION",
                 "US_BANK_NUMBER": "BANK_ACCOUNT", "US_PASSPORT": "PASSPORT", "US_DRIVER_LICENSE": "LICENSE",
                 "UK_NHS": "NHS", "MEDICAL_LICENSE": "LICENSE", "CRYPTO": "CRYPTO_WALLET"}
#Presidio's confidence below which a finding is ignored. 0.4 is a phone number the phonenumbers library validated
#with no context word ("phone", "tel") near it; on the eval set nothing else scores under 0.6
MIN_SCORE = 0.4
SPACY_MODEL = "en_core_web_sm"

#A credential-looking value: 8+ characters with a letter and a digit, so "password: required" isn't one
CREDENTIAL = r"(?=[^\s\"'`,;]*\d)(?=[^\s\"'`,;]*[A-Za-z])[^\s\"'`,;]{8,}"
#(label, pattern, group): group is the part of the match that's secret (0 = all of it)
SECRET_PATTERNS = [
    ("PRIVATE_KEY", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]+?-----END [A-Z ]*PRIVATE KEY-----"), 0),
    ("API_KEY", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}"), 0),
    ("API_KEY", re.compile(r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}"), 0),
    ("API_KEY", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), 0),
    ("API_KEY", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{50,})"), 0),
    ("API_KEY", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"), 0),
    ("API_KEY", re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}"), 0),
    ("API_KEY", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), 0),
    ("TOKEN", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), 0),
    ("TOKEN", re.compile(r"\b[Bb]earer\s+([A-Za-z0-9._~+/-]{20,}=*)"), 1),
    #scheme://user:PASSWORD@host
    ("PASSWORD", re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s:/@]+:([^\s@/]+)@"), 1),
    ("PASSWORD", re.compile(r"(?i)\b(?:password|passwd|pwd|secret|client[_-]?secret|api[_-]?key|access[_-]?token"
                            r"|auth[_-]?token|private[_-]?key)\b[\"']?\s*[:=]\s*[\"']?(" + CREDENTIAL + ")"), 1),
]
#Used for emails when Presidio isn't available
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")

#What the model is told when a request has placeholders (added to the system prompt, after any cached part)
NOTE = ("Some values in this request were replaced with placeholders such as [EMAIL_1] or [API_KEY_1] before it was "
        "sent to you, to keep personal data and secrets private. Each placeholder stands for its value: keep every "
        "placeholder exactly as written, never drop, change or merge one, and treat the same placeholder in two "
        "texts as the same value.")


def enabled() -> bool:
    return os.getenv("REDACT_PRIVATE_DATA", "true").strip().lower() not in ("0", "false", "no", "off")


def entities() -> tuple[str, ...]:
    configured = os.getenv("REDACT_ENTITIES", "").strip()
    return tuple(part.strip().upper() for part in configured.split(",") if part.strip()) if configured \
        else DEFAULT_ENTITIES


def label(entity: str) -> str:
    return ENTITY_LABELS.get(entity, entity)


#Every label a placeholder can have, so the lock check can spot a placeholder left in a rewrite
ALL_LABELS = sorted({label for label, _, _ in SECRET_PATTERNS} | set(ENTITY_LABELS.values()), key=len, reverse=True)
PLACEHOLDER_RE = re.compile(r"\[(?:" + "|".join(ALL_LABELS) + r")_\d+\]")


@dataclass(frozen=True)
class Finding:
    label: str
    start: int
    end: int
    value: str


_lock = threading.Lock()
_analyzer = None
_analyzerFailed = False


"""
* @brief The Presidio analyzer, built once on first use, or None when Presidio or the spaCy model is missing.
* @post
* 1. It runs on SPACY_MODEL, the model the Auditor loads, so no larger model is downloaded.
* 2. A missing package or model is logged once; emails and secrets are still found (they're regex).
"""
def analyzer():
    global _analyzer, _analyzerFailed  # pylint: disable=global-statement
    with _lock:
        if _analyzer is None and not _analyzerFailed:
            try:
                #Imported here: loading Presidio and its spaCy model takes a moment and isn't needed until a request
                from presidio_analyzer import AnalyzerEngine  # pylint: disable=import-outside-toplevel
                from presidio_analyzer.nlp_engine import NlpEngineProvider  # pylint: disable=import-outside-toplevel
                nlpEngine = NlpEngineProvider(nlp_configuration={
                    "nlp_engine_name": "spacy", "models": [{"lang_code": "en", "model_name": SPACY_MODEL}],
                }).create_engine()
                _analyzer = AnalyzerEngine(nlp_engine=nlpEngine, supported_languages=["en"])
            except Exception as error:  # pylint: disable=broad-except
                _analyzerFailed = True
                logger.warning("Presidio isn't available (%s): personal data other than emails won't be redacted. "
                               "Install presidio-analyzer and %s", error, SPACY_MODEL)
        return _analyzer


def _secretFindings(text: str) -> list[Finding]:
    found = []
    for name, pattern, group in SECRET_PATTERNS:
        for match in pattern.finditer(text):
            start, end = match.span(group)
            if end > start:
                found.append(Finding(name, start, end, text[start:end]))
    return found


#Emails by EMAIL_RE, everything else by Presidio. Presidio's email recognizer is left out: it misses an email in a URL
#path ("/api?user=ana@x.com"), runs one into the path before it ("x.io/api?user=ana@x.com"), and validates domains
#with tldextract, which downloads the public suffix list on first use
def _personalFindings(text: str, entityTypes: tuple[str, ...]) -> list[Finding]:
    found = [Finding("EMAIL", match.start(), match.end(), match.group(0)) for match in EMAIL_RE.finditer(text)] \
        if "EMAIL_ADDRESS" in entityTypes else []
    presidioTypes = [entity for entity in entityTypes if entity != "EMAIL_ADDRESS"]
    engine = analyzer() if presidioTypes else None
    if engine is not None:
        results = engine.analyze(text=text, language="en", entities=presidioTypes, score_threshold=MIN_SCORE)
        found += [Finding(label(result.entity_type), result.start, result.end, text[result.start:result.end])
                  for result in results]
    return found


"""
* @brief The secrets and personal data in a text, as non-overlapping findings in text order.
* @post
* 1. Where two findings overlap, a secret wins over personal data, then the longer one, so an API key isn't split
*    into an "IP" and the rest.
* 2. Surrounding whitespace and punctuation aren't part of a value, nor is a query-string key before an email.
* 3. Cached by text (and the entity list): the lock check and each request ask about the same few texts.
"""
def findPrivate(text: str) -> tuple[Finding, ...]:
    return _findPrivate(text, entities()) if text else ()


@lru_cache(maxsize=1024)
def _findPrivate(text: str, entityTypes: tuple[str, ...]) -> tuple[Finding, ...]:
    candidates = [(0, finding) for finding in _secretFindings(text)]
    candidates += [(1, finding) for finding in _personalFindings(text, entityTypes)]
    candidates.sort(key=lambda item: (item[0], -(item[1].end - item[1].start), item[1].start))
    kept: list[Finding] = []
    for _, finding in candidates:
        value = finding.value.strip().strip(".,;:!?)(\"'")
        #Presidio's email match takes in a query-string key ("user=ana@x.com"); the key isn't private
        if finding.label == "EMAIL" and "=" in value.split("@")[0]:
            value = value[value.rindex("=", 0, value.index("@")) + 1:]
        if len(value) < 3:
            continue
        start = finding.start + finding.value.index(value)
        finding = Finding(finding.label, start, start + len(value), value)
        if all(finding.end <= other.start or finding.start >= other.end for other in kept):
            kept.append(finding)
    return tuple(sorted(kept, key=lambda finding: finding.start))


#The distinct private values in a text, in order (empty when redaction is off)
def privateValues(text: str) -> list[str]:
    if not enabled():
        return []
    return list(dict.fromkeys(finding.value for finding in findPrivate(text)))


#A regex matching any of the values as a whole token: "Al" isn't matched inside "Also"
def _valuesRegex(values: Iterable[str]) -> re.Pattern | None:
    parts = []
    for value in sorted(values, key=len, reverse=True):
        before = r"(?<!\w)" if re.match(r"\w", value) else ""
        after = r"(?!\w)" if re.search(r"\w$", value) else ""
        parts.append(before + re.escape(value) + after)
    return re.compile("|".join(parts)) if parts else None


class Redactor:
    """The placeholders for one run's private values, and the masking and restoring that uses them."""

    def __init__(self, texts: Iterable[str]):
        self.texts = [text for text in texts if text]
        self.toPlaceholder: dict[str, str] = {}
        self.toValue: dict[str, str] = {}
        self._built = False
        self._valueRe: re.Pattern | None = None
        self._placeholderRe: re.Pattern | None = None

    #Detection runs on first use, so a run that never calls the API (the free pass) never pays for it
    def _build(self):
        if self._built:
            return
        self._built = True
        counts: dict[str, int] = {}
        joined = "\n".join(self.texts)
        for text in self.texts:
            for finding in findPrivate(text):
                if finding.value in self.toPlaceholder:
                    continue
                while True:
                    counts[finding.label] = counts.get(finding.label, 0) + 1
                    placeholder = f"[{finding.label}_{counts[finding.label]}]"
                    #A prompt may already use "[EMAIL_1]" as a template slot of its own
                    if placeholder not in joined:
                        break
                self.toPlaceholder[finding.value] = placeholder
                self.toValue[placeholder] = finding.value
        self._valueRe = _valuesRegex(self.toPlaceholder)
        self._placeholderRe = re.compile("|".join(map(re.escape, self.toValue))) if self.toValue else None

    @property
    def active(self) -> bool:
        self._build()
        return bool(self.toPlaceholder)

    def mask(self, text: str) -> str:
        self._build()
        if not self._valueRe or not isinstance(text, str):
            return text
        return self._valueRe.sub(lambda match: self.toPlaceholder[match.group(0)], text)

    def unmask(self, text: str) -> str:
        self._build()
        if not self._placeholderRe or not isinstance(text, str):
            return text
        return self._placeholderRe.sub(lambda match: self.toValue[match.group(0)], text)

    #Every string in a JSON-like value (a tool call's input), masked or restored
    def _deep(self, value, convert):
        if isinstance(value, str):
            return convert(value)
        if isinstance(value, list):
            return [self._deep(item, convert) for item in value]
        if isinstance(value, dict):
            return {key: self._deep(item, convert) for key, item in value.items()}
        return value

    def _maskBlock(self, block):
        get = block.get if isinstance(block, dict) else lambda key, default=None: getattr(block, key, default)
        kind = get("type")
        if kind == "text":
            masked = dict(block) if isinstance(block, dict) else {"type": "text"}
            masked["text"] = self.mask(get("text"))
            return masked
        if kind == "tool_use":
            masked = dict(block) if isinstance(block, dict) else {"type": "tool_use", "id": get("id"), "name": get("name")}
            masked["input"] = self._deep(get("input"), self.mask)
            return masked
        if kind == "tool_result":
            masked = dict(block)
            content = get("content")
            masked["content"] = self.mask(content) if isinstance(content, str) else \
                [self._maskBlock(part) for part in content or []]
            return masked
        #Thinking blocks are signed by the API and must go back unchanged; they hold placeholders already
        return block

    """
    * @brief The request to send: every message's text, tool call and tool result masked, and NOTE added to the
    *        system prompt. The request passed in isn't changed.
    * @post
    * 1. With no private values, the request is returned as is.
    * 2. The system prompt isn't masked (it's ours), and NOTE goes after it, so a cached system prompt stays cached.
    * 3. Masking is deterministic, so the Optimizer's conversation is sent the same way every turn and its cache holds.
    """
    def maskRequest(self, request: dict) -> dict:
        if not self.active:
            return request
        sent = dict(request)
        sent["messages"] = [
            {**message, "content": self.mask(message["content"]) if isinstance(message.get("content"), str)
             else [self._maskBlock(block) for block in message.get("content") or []]}
            for message in request.get("messages") or []
        ]
        system = request.get("system")
        if not system:
            sent["system"] = NOTE
        elif isinstance(system, str):
            sent["system"] = [{"type": "text", "text": system}, {"type": "text", "text": NOTE}]
        else:
            sent["system"] = [*copy.copy(system), {"type": "text", "text": NOTE}]
        return sent

    #Puts the values back in a reply's text and tool calls, in place. Thinking is left as the model wrote it
    def unmaskResponse(self, response):
        if not self.active:
            return response
        for block in getattr(response, "content", None) or []:
            kind = getattr(block, "type", None)
            if kind == "text":
                block.text = self.unmask(block.text)
            elif kind == "tool_use":
                block.input = self._deep(block.input, self.unmask)
        return response


_session: ContextVar[Redactor | None] = ContextVar("redactionSession", default=None)


"""
* @brief Redacts every Claude request made inside it (llm_calls.createMessage) using the values found in texts:
*        the prompt and the person's answers.
* @post
* 1. With redaction off, nothing is set and requests go out as is.
* 2. Nothing is detected until the first request, so the free pass costs nothing extra.
"""
@contextlib.contextmanager
def session(*texts: str):
    if not enabled():
        yield None
        return
    token = _session.set(Redactor(texts))
    try:
        yield _session.get()
    finally:
        _session.reset(token)


def current() -> Redactor | None:
    return _session.get()


#A text with its private values masked, for sending outside a session (Claude token counts)
def maskText(text: str) -> str:
    if not enabled() or not text:
        return text
    return Redactor([text]).mask(text)


#Placeholders in a rewrite that its original doesn't have: left in by the model, they'd reach the person as "[EMAIL_1]"
def strayPlaceholders(original: str, rewrite: str) -> list[str]:
    return [placeholder for placeholder in dict.fromkeys(PLACEHOLDER_RE.findall(rewrite))
            if placeholder not in original]
