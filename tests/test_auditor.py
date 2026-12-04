"""
Offline unit tests for first agent
"""
import json
import re
from pathlib import Path
import pytest
import yaml
from agents.audit import auditor
from agents.llm import tokens
from agents.llm import calls as llm_calls
from agents.audit.auditor import runRuleCheck, AuditResult
from agents.analysis.prompt_types import CHECK_TOKEN_RATIO, CHECK_READABILITY, CHECK_ADVERBS

EVAL_SET = Path(__file__).resolve().parent.parent / "evals" / "prompts.jsonl"

#Token counting returns a positive count for text and zero for empty input
def test_countTokens_counts_nonempty_text():
    assert auditor.countTokens("Hello, world") > 0
    assert auditor.countTokens("") == 0

#Cost is proportional to token count, at config/prices.yaml's prompt token price unless the person set a rate
def test_estimateCost_scales_with_tokens():
    assert auditor.estimateCost(0) == 0
    assert auditor.estimateCost(1_000_000) == pytest.approx(llm_calls.promptTokenPrice() * 1_000_000)
    assert auditor.estimateCost(2_000, rate_per_1k=0.5) == pytest.approx(1.0)

#The cost is at the picked model's input price when the price file lists it, else at the default price; the
#person's own rate still wins
def test_estimateCost_prices_the_picked_model():
    from agents.llm.tokens import countingFor
    with countingFor("claude-haiku-5-5"):
        assert auditor.estimateCost(1_000_000) == pytest.approx(0.10)
        assert auditor.estimateCost(2_000, rate_per_1k=0.5) == pytest.approx(1.0)
    with countingFor("claude-opus-5-5"):
        assert auditor.estimateCost(1_000_000) == pytest.approx(4.00)
    with countingFor("gpt-5"):
        assert auditor.estimateCost(1_000_000) == pytest.approx(llm_calls.promptTokenPrice() * 1_000_000)

#prices.yaml's prompt token price is its saved_token_model's input price, the one the eval values saved tokens at
def test_promptTokenPrice_reads_the_saved_token_model():
    config = yaml.safe_load(llm_calls.PRICES_FILE.read_text(encoding="utf-8"))
    assert llm_calls.promptTokenPrice() == config["models"][config["saved_token_model"]]["input"] / 1_000_000

#The audit's cost is at the person's own rate when given, so what's saved matches what the extension shows
def test_auditPrompt_uses_the_persons_rate():
    prompt = "Write a short poem about the sea."
    tokens = auditor.countTokens(prompt)
    assert auditor.auditPrompt(prompt, inputTokenRate=1.0).estimatedCost == pytest.approx(tokens / 1000)
    assert auditor.auditPrompt(prompt).estimatedCost == pytest.approx(tokens * llm_calls.promptTokenPrice())

#Filler words and runs of blank lines are reported as issues
def test_runRuleCheck_flags_filler_words_and_blank_lines():
    text = "please just really help me\n\n\nthanks"
    issues = auditor.runRuleCheck(text)
    assert any("filler" in issue.lower() for issue in issues)
    assert any("blank lines" in issue.lower() for issue in issues)

#Severity rates what the cuttable findings could save, not how long the prompt is or how many notes it got
def test_determineSeverity_thresholds():
    """Severity follows the removable-token thresholds."""
    #Nothing cuttable is Low, however long the prompt
    assert auditor.determineSeverity(0, 2000, cuttable=False) == "Low"
    #A cuttable finding with a small or no estimate is Medium
    assert auditor.determineSeverity(0, 50, cuttable=True) == "Medium"
    assert auditor.determineSeverity(auditor.MIN_REMOVABLE_TOKENS, 200, cuttable=True) == "Medium"
    #High at HIGH_REMOVABLE_TOKENS, or at HIGH_REMOVABLE_SHARE with at least MIN_REMOVABLE_TOKENS
    assert auditor.determineSeverity(auditor.HIGH_REMOVABLE_TOKENS, 1000, cuttable=True) == "High"
    assert auditor.determineSeverity(auditor.MIN_REMOVABLE_TOKENS, 20, cuttable=True) == "High"
    assert auditor.determineSeverity(auditor.MIN_REMOVABLE_TOKENS - 1, 8, cuttable=True) == "Medium"

#Style notes alone leave a long prompt Low, where the old count-based rule called it High
def test_auditPrompt_severity_from_removable_tokens(monkeypatch):
    notes = [auditor.styleFinding(auditor.FINDING_LONG_SENTENCES, "Long sentences"),
             auditor.styleFinding(auditor.FINDING_ADVERBS, "Lots of adverbs"),
             auditor.styleFinding(auditor.FINDING_DENSE_WORDING, "Dense, complex wording")]
    monkeypatch.setattr(auditor, "auditFindings", lambda text, skipChecks: notes)
    result = auditor.auditPrompt("Summarize the report. " * 200)
    assert (result.severity, result.removableTokens) == ("Low", 0)

    filler = auditor.AuditFinding(auditor.FINDING_FILLER, "filler", True, "filler", tokens=30)
    monkeypatch.setattr(auditor, "auditFindings", lambda text, skipChecks: notes + [filler])
    result = auditor.auditPrompt("Summarize the report. " * 200)
    assert (result.severity, result.removableTokens) == ("High", 30)

#The removable estimate never exceeds the prompt, even when two findings cover the same words
def test_auditPrompt_removable_tokens_capped(monkeypatch):
    overlap = [auditor.AuditFinding(auditor.FINDING_FILLER, "a", True, "a", tokens=50),
               auditor.AuditFinding(auditor.FINDING_REPEATED_SENTENCES, "b", True, "b", tokens=50)]
    monkeypatch.setattr(auditor, "auditFindings", lambda text, skipChecks: overlap)
    result = auditor.auditPrompt("Thanks! Thanks!")
    assert result.removableTokens == result.localTokenCount

#Uses regex for test inpt with different num of lines
def test_flags_excessive_blank_lines():
    twoBlankLines = "Some text.\n\nMore text."
    threeBlankLines = "Some text.\n\n\nMore text."

    #regex used to verify the test input itself is shaped correctly
    assert re.search(r"\n{2}", twoBlankLines)
    assert re.search(r"\n{3,}", threeBlankLines)

    issuesTwo = runRuleCheck(twoBlankLines)
    issuesThree = runRuleCheck(threeBlankLines)

    assert not any("blank lines" in issue.lower() for issue in issuesTwo)
    assert any("blank lines" in issue.lower() for issue in issuesThree)

#safe prompt no filler/excess should pass????"""
def test_runRuleCheck_clean_prompt_has_no_issues():
    clean = "Write a short story about a dragon."
    issues = auditor.runRuleCheck(clean)
    assert issues == []

needsSpacyModel = pytest.mark.skipif(auditor.loadNlp() is None, reason="spaCy model en_core_web_sm is not installed")

#One run-on sentence well past MAX_WORDS_PER_SENTENCE is flagged as long
def test_runReadabilityCheck_flags_long_sentences():
    runOn = ("I would like you to write a story about a dragon that lives in a cave near a village "
             "and protects the people there from bandits while also learning to make friends with the children")
    issues = auditor.runReadabilityCheck(runOn)
    assert any("long sentences" in issue.lower() for issue in issues)

#Short prompts and prompts with code blocks are skipped, readability formulas are for prose
def test_runReadabilityCheck_skips_short_text_and_code():
    assert auditor.runReadabilityCheck("Summarize this article in three bullet points.") == []
    code = "Fix this:\n```python\n" + "result = compute_everything(argument_one, argument_two) " * 10 + "\n```"
    assert auditor.runReadabilityCheck(code) == []

#A sentence that says the same thing again is counted as a repeat
@needsSpacyModel
def test_runSpacyCheck_flags_repeated_sentences():
    text = "Write a short poem about the ocean. Keep the poem short. Write a short poem about the ocean."
    issues = auditor.runSpacyCheck(text)
    assert any("repeat" in issue.lower() for issue in issues)

#Adverb-heavy prompts are flagged, a plain prompt isn't
@needsSpacyModel
def test_runSpacyCheck_flags_adverb_heavy_text():
    padded = ("Could you very quickly and really carefully write a fairly short summary that actually "
              "covers basically all of the extremely important points really clearly?")
    plain = "Write a short summary of the article that covers the main points and the conclusion in plain language."
    assert any("adverbs" in issue.lower() for issue in auditor.runSpacyCheck(padded))
    assert not any("adverbs" in issue.lower() for issue in auditor.runSpacyCheck(plain))

#Without the spaCy model the spaCy checks are skipped and the rest of the audit still runs
def test_runSpacyCheck_without_model_returns_no_issues(monkeypatch):
    monkeypatch.setattr(auditor, "loadNlp", lambda: None)
    assert auditor.runSpacyCheck("Write a poem. Write a poem. Write a poem.") == []
    text = "please just really help me\n\n\nthanks"
    assert any("filler" in issue.lower() for issue in auditor.runRuleCheck(text))
#"maybe" / "possibly" that make a request optional aren't filler, the same words as hedging still are
@needsSpacyModel
def test_runRuleCheck_option_words_are_not_filler():
    options = "Write the parser. Maybe add tests. Maybe add docs. Possibly add a README."
    assert not any("filler" in issue.lower() for issue in auditor.runRuleCheck(options))
    hedging = "I was just wondering if you could maybe possibly help me write the parser, please."
    assert any("filler" in issue.lower() for issue in auditor.runRuleCheck(hedging))

#Checks a prompt type skips aren't run (code skips the token ratio, readability and adverbs)
def test_runRuleCheck_skips_checks(monkeypatch):
    calls = {}
    def fakeReadability(text):
        calls["readability"] = True
        return [auditor.styleFinding(auditor.FINDING_LONG_SENTENCES, "readability issue")]
    def fakeSpacy(text, checkAdverbs=True, index=None):
        calls["adverbs"] = checkAdverbs
        return []
    monkeypatch.setattr(auditor, "readabilityFindings", fakeReadability)
    monkeypatch.setattr(auditor, "spacyFindings", fakeSpacy)

    #"x" at 5 tokens per word trips the ratio check
    monkeypatch.setattr(auditor, "localTokenCount", lambda text: 5)
    everything = runRuleCheck("x")
    assert any("token to word" in issue for issue in everything)
    assert "readability issue" in everything and calls["adverbs"] is True

    calls.clear()
    skipped = runRuleCheck("x", frozenset({CHECK_TOKEN_RATIO, CHECK_READABILITY, CHECK_ADVERBS}))
    assert skipped == []
    assert "readability" not in calls and calls["adverbs"] is False

DRAGON = "Please, could you kindly help me write a short story about a dragon? Thank you so much!"

#Politeness phrases count as whole spans, so a prompt with few filler words but lots of politeness is flagged
def test_findRemovableFiller_flags_politeness_phrases():
    removable, total, spans = auditor.estimateRemovableTokens(DRAGON)
    assert spans == ["Please", "could you kindly help me", "Thank you so much!"]
    assert removable > total / 3
    issue = auditor.findRemovableFiller(DRAGON)
    assert issue.startswith(f"About {removable} of {total} tokens")
    assert "'could you kindly help me'" in issue
    assert any(issue == found for found in runRuleCheck(DRAGON))

#A cut of a token or two isn't worth a rewrite, however short the prompt
@pytest.mark.parametrize("prompt", ["Please explain the difference between TCP and UDP.",
                                    "Can you explain how DNS works?",
                                    "Write a short story about a dragon."])
def test_findRemovableFiller_ignores_small_cuts(prompt):
    assert auditor.findRemovableFiller(prompt) is None

#A 3-token politeness phrase at 10% of the prompt isn't flagged (MIN_REMOVABLE_SHARE), even though a
#multi-translate prompt like this one is otherwise worth a rewrite: 3 repeated live runs showed nothing
#else in the sentence is safely cuttable, so the Optimizer could never clear the orchestrator's own
#MIN_TOKENS_SAVED=5 floor on it and flagging it only paid for a guaranteed failure (evals/results/phase3-repeat.jsonl)
def test_findRemovableFiller_ignores_share_the_optimizer_cant_use():
    prompt = ("Could you please translate this sentence into French and also explain the grammar of the "
              "verb tense you used? 'I would have gone if I had known.'")
    assert auditor.findRemovableFiller(prompt) is None

#Code blocks are the user's material: politeness inside them isn't counted
def test_estimateRemovableTokens_skips_code_blocks():
    prompt = "Fix this:\n```python\n# thanks, please just work\ndef add(a, b): return a - b\n```"
    assert auditor.estimateRemovableTokens(prompt)[0] == 0

#Politeness the prompt asks to be written is content, not filler: only the wrapper aimed at the model counts
@pytest.mark.parametrize("prompt, spans", [
    ("Please could you kindly help me write an email. Add please in the beginning and thank you in the end",
     ["Please", "could you kindly help me"]),
    ("Write a reply and end it with thanks and kind regards.", []),
    ("Start the message with the word please.", []),
    ("Could you write a thank you note for my aunt?", ["Could you"]),
    ("Tell me a joke, thanks!", ["thanks!"]),
])
def test_estimateRemovableTokens_keeps_requested_politeness(prompt, spans):
    assert auditor.estimateRemovableTokens(prompt)[2] == spans

#Overlapping matches ("could you please" and "please") count once
def test_estimateRemovableTokens_merges_overlaps():
    assert auditor.estimateRemovableTokens("Could you please list three fruits?")[2] == ["Could you please"]

#Hedge words that make a request optional aren't removable
@needsSpacyModel
def test_estimateRemovableTokens_keeps_options():
    assert auditor.estimateRemovableTokens("Write the parser. Maybe add tests. Possibly add a README.")[0] == 0

#auditPrompt makes no LLM call of its own (removed 11/4/2026: folded into the Optimizer's own first look,
#see orchestrator.MIN_TOKENS_TO_LET_OPTIMIZER_LOOK) -- its issues are exactly runRuleCheck's, nothing added
def test_auditPrompt_has_no_llm_call(monkeypatch):
    finding = auditor.AuditFinding(auditor.FINDING_FILLER, "an issue", True, "an issue")
    monkeypatch.setattr(auditor, "auditFindings", lambda text, skipChecks: [finding])
    assert auditor.auditPrompt("Write a long report." * 50).issues == ["an issue"]

#A tone, wording or length asked for in two sentences, in different words, is one requirement repeated
#(dup-tone, duplicates-bash-jpeg and duplicates-binary-search-log in evals/prompts.jsonl, which never reached the
#Optimizer before), and the issue counts as cuttable, so the prompt gets the Optimizer's look
@needsSpacyModel
@pytest.mark.parametrize("prompt, words", [
    ("Write a cover letter for a marketing role. Keep the tone professional. Make sure it sounds polished and "
     "businesslike. Don't be too casual.", "professional / polished / businesslike"),
    ("Write a bash script to rename every .jpeg file in the current folder to .jpg. Keep it brief. Don't make it "
     "too long either.", "brief / not long"),
    ("Explain the time complexity of binary search and why it's O(log n). Make it easy to follow. It should be "
     "clear and easy to understand.", "easy / clear"),
])
def test_findRepeatedRequirements_flags_a_requirement_asked_twice(prompt, words):
    issue = auditor.findRepeatedRequirements(prompt)
    assert issue is not None and words in issue and "asked 2 times" in issue
    assert issue in auditor.cuttableIssues(runRuleCheck(prompt))

#Different requirements, or one asked once, aren't a repeat
@needsSpacyModel
@pytest.mark.parametrize("prompt", [
    "Write a short intro. Make the conclusion detailed.",
    "Write a short intro and a detailed conclusion.",
    "Write a short story about a dragon.",
    "Write a friendly but professional email to my landlord.",
    "Keep the tone professional. Use bullet points.",
])
def test_findRepeatedRequirements_ignores_different_or_single_requirements(prompt):
    assert auditor.findRepeatedRequirements(prompt) is None

#Sentences that repeat the same length word via different lemmas (e.g. "reverses" and "reverse") are
#caught by the lower REPEAT_SIMILARITY bar (0.7), tuned from a real near-miss at 0.75 overlap
def test_runSpacyCheck_flags_close_but_not_identical_repeat():
    text = ("Write a function that reverses a string in Go. The function should reverse a string. Make sure "
            "it reverses the string correctly, and handle Unicode characters properly so multi-byte "
            "characters are reversed correctly too.")
    assert any("repeat" in issue.lower() for issue in auditor.runSpacyCheck(text))


#Wordy phrases are flagged once shortening them saves MIN_REMOVABLE_TOKENS, the same bar as filler
def test_findWordyPhrases_flags_enough_savings():
    issue = auditor.findWordyPhrases("Due to the fact that the API is able to time out, add retries prior to the release.")
    assert issue is not None and "'Due to the fact that' -> 'because'" in issue
    assert auditor.findWordyPhrases("Add retries in order to handle timeouts.") is None

#A phrase inside quoted text is the person's material, not their wording
def test_findWordyPhrases_skips_quoted_text():
    assert auditor.findWordyPhraseMatches('Translate "due to the fact that" and "in the event that" into French.') == []

#Claude counts run ~1.48x higher than the local o200k_base count every threshold was set on. A Claude prompt is shown
#its own count but audited like the same prompt for ChatGPT: on the Claude count, this ordinary sentence (1.13 local
#tokens per word, 1.68 counted as Claude) tripped the 1.6 token ratio check
def test_auditPrompt_decides_on_the_local_count_whatever_the_target(monkeypatch):
    monkeypatch.setattr(tokens, "countClaudeTokens", lambda text, model=None: round(tokens.localTokenCount(text) * 1.48))
    prompt = "Write a short guide to watering tomato plants in hot weather for a first-time gardener."
    chatgpt, claude = auditor.auditPrompt(prompt, "chatgpt"), auditor.auditPrompt(prompt, "claude")
    assert claude.token_count > chatgpt.token_count
    assert claude.localTokenCount == chatgpt.localTokenCount == chatgpt.token_count
    assert not any("token to word" in issue for issue in claude.issues)
    assert (claude.issues, claude.severity) == (chatgpt.issues, chatgpt.severity)

#Only issues naming words a rewrite can cut send a prompt to the Optimizer; the style checks' issues don't
def test_cuttableIssues_drops_style_issues(monkeypatch):
    monkeypatch.setattr(auditor, "localTokenCount", lambda text: 5)
    style = runRuleCheck("x")
    assert style and auditor.cuttableIssues(style) == []
    filler = "Hi there! Could you please just really help me write a poem about the sea? Thanks so much!"
    issues = runRuleCheck(filler)
    assert any("politeness" in issue for issue in auditor.cuttableIssues(issues))
    assert auditor.cuttableIssues(["a new kind of issue"]) == ["a new kind of issue"]

#maskProtected is cached by text, and gives the same answer as before
@needsSpacyModel
def test_maskProtected_is_cached():
    auditor.maskProtected.cache_clear()
    text = "Please write the parser. Maybe add tests."
    first = auditor.maskProtected(text)
    assert auditor.maskProtected(text) == first and "Maybe" not in first
    assert auditor.maskProtected.cache_info().hits == 1

#Spans are placed on the sentence numbers the Optimizer's message uses (edits.numberSentences), and a span merged
#across sentences names each of them
@needsSpacyModel
def test_auditFindings_place_spans_on_sentence_numbers():
    prompt = ("Hi there! I hope you're doing well. I was wondering if you could explain how DNS works. "
              "Keep the tone professional. Make sure it sounds polished and businesslike. Thanks so much!")
    findings = {finding.kind: finding for finding in auditor.auditFindings(prompt)}
    filler = findings[auditor.FINDING_FILLER]
    assert [(span.text, span.sentences) for span in filler.spans] == [
        ("Hi there! I hope you're doing well.", (1, 2)), ("I was wondering if you could", (3,)), ("Thanks so much!", (6,))]
    assert filler.cuttable and filler.tokens > 0
    repeated = findings[auditor.FINDING_REPEATED_REQUIREMENTS]
    assert [span.sentences for span in repeated.spans] == [(4, 5)]
    assert repeated.spans[0].text.startswith("tone: professional")

def test_auditFindings_wordy_phrases_carry_their_short_form():
    prompt = ("Summarize the report in order to brief the board. Prior to the meeting, list the risks due to the fact "
              "that the board asked. Each and every risk needs an owner.")
    finding = next(f for f in auditor.auditFindings(prompt) if f.kind == auditor.FINDING_WORDY_PHRASES)
    assert [(span.text, span.sentences, span.replaceWith) for span in finding.spans] == [
        ("in order to", (1,), "to"), ("Prior to", (2,), "before"), ("due to the fact that", (2,), "because"),
        ("Each and every", (3,), "every")]

@needsSpacyModel
def test_auditFindings_place_repeated_sentences():
    prompt = "Write a short poem about the ocean. Keep the poem short. Write a short poem about the ocean."
    finding = next(f for f in auditor.auditFindings(prompt) if f.kind == auditor.FINDING_REPEATED_SENTENCES)
    assert [(span.text, span.sentences) for span in finding.spans] == [("Write a short poem about the ocean.", (3,))]
    assert finding.tokens == auditor.localTokenCount("Write a short poem about the ocean.")

#Without locate the prompt isn't split, and spans carry no sentence numbers
def test_auditFindings_without_locate(monkeypatch):
    def noSplit(*args):
        raise AssertionError("split")
    monkeypatch.setattr(auditor.SentenceIndex, "at", noSplit)
    findings = auditor.auditFindings("Hi there! Could you please just really help me write a poem? Thanks!", locate=False)
    assert findings and all(span.sentences == () for finding in findings for span in finding.spans)

#Across the eval set the findings say exactly what runRuleCheck says, and their cuttable flag is cuttableIssues' split,
#so the backend, the extension and the gate see no change
@needsSpacyModel
def test_auditFindings_match_runRuleCheck_on_the_eval_set():
    cases = [json.loads(line) for line in EVAL_SET.read_text(encoding="utf-8").splitlines() if line.strip()][::10]
    for case in cases:
        findings = auditor.auditFindings(case["prompt"])
        issues = runRuleCheck(case["prompt"])
        assert [finding.message for finding in findings] == issues, case["id"]
        assert [finding.message for finding in findings if finding.cuttable] == auditor.cuttableIssues(issues), case["id"]
        for finding in findings:
            assert finding.message.startswith(finding.summary), case["id"]
            assert finding.cuttable or not finding.spans, case["id"]

def test_auditPrompt_returns_findings():
    result = auditor.auditPrompt(DRAGON)
    assert result.issues == [finding.message for finding in result.findings]
    assert result.removableTokens == sum(finding.tokens for finding in result.findings if finding.cuttable)

#The same text is parsed once and the Doc reused by every check that reads it
@needsSpacyModel
def test_parse_is_shared_across_checks(monkeypatch):
    from agents.text import nlp
    nlp.parse.cache_clear()
    text = "Write a short poem about the ocean. Keep the poem short. Write a short poem about the ocean."
    assert nlp.parse(text) is nlp.parse(text)
    before = nlp.parse.cache_info().misses
    auditor.runSpacyCheck(text)
    assert nlp.parse.cache_info().misses == before

#A Claude count (an API call) runs while the rule checks do, and the audit still has it; a ChatGPT one is local
@pytest.mark.parametrize("target", [tokens.CLAUDE, tokens.CHATGPT])
def test_auditPrompt_counts_alongside_the_checks(monkeypatch, target):
    import threading
    threads = []
    def count(text, countTarget):
        threads.append(threading.current_thread() is threading.main_thread())
        return 42
    monkeypatch.setattr(auditor, "countTokens", count)
    result = auditor.auditPrompt("Please could you kindly write me a poem? Thanks so much!", target)
    assert result.token_count == 42 and result.issues
    assert threads == [target == tokens.CHATGPT]
